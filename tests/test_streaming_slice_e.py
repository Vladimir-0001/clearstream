"""Streaming Slice E regression tests: background contention (readyahead, subtitles, trickplay) & GPU startup polish.

Covers audit items P1-5, P1-10, P1-11, and P1-12 with deterministic synthetic fixtures and mocks (zero copyrighted
downloads, zero sub-1 s sleeps or timeouts).
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import gpu, health, partial, readyahead, subtitles, transcode, trickplay, vod
from app.routers import media as media_router
from app.routers import torrents as torrent_routes

HASH_A = "aa" * 20
HASH_B = "bb" * 20


# --------------------------------------------------------------------------- P1-5: readyahead


def test_playback_save_pokes_readyahead_past_halfway_and_not_at_6s(authed: Any) -> None:
    state = authed.app.state.cs
    state.indexer.scan()
    item = next(m for m in authed.get("/api/media").json()["items"] if m["kind"] == "video")
    svc = readyahead.service(state)
    svc._poke.clear()

    # Early playback (10 s of 1800 s): neither >= 50% nor <= 10 min remaining -> no poke.
    assert authed.put(f"/api/playback/{item['id']}", json={"position": 10.0, "duration": 1800.0}).status_code == 204
    assert not svc._poke.is_set()

    # Past 50% (950 s of 1800 s): pokes ReadyAhead immediately.
    assert authed.put(f"/api/playback/{item['id']}", json={"position": 950.0, "duration": 1800.0}).status_code == 204
    assert svc._poke.is_set()

    # Duplicate save on the same episode is throttled within INTERVAL.
    svc._poke.clear()
    assert authed.put(f"/api/playback/{item['id']}", json={"position": 960.0, "duration": 1800.0}).status_code == 204
    assert not svc._poke.is_set()

    # Remaining <= 10 min on a long episode (3100 s of 3600 s, after clearing throttle) also pokes.
    svc._progress_poked.clear()
    assert authed.put(f"/api/playback/{item['id']}", json={"position": 3100.0, "duration": 3600.0}).status_code == 204
    assert svc._poke.is_set()

    # _past_halfway rejects a 6 s accidental click and never triggers at 0-6 s on short <= 10 min episodes.
    assert not readyahead._past_halfway(0.0, 480.0)
    assert not readyahead._past_halfway(6.0, 480.0)
    assert readyahead._past_halfway(240.0, 480.0)
    assert not readyahead._past_halfway(6.0, 2400.0)
    assert readyahead._past_halfway(1200.0, 2400.0)
    assert readyahead._past_halfway(3100.0, 3600.0)


def test_playback_save_pokes_readyahead_only_after_sqlite_commit(
    authed: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = authed.app.state.cs
    state.indexer.scan()
    item = next(m for m in authed.get("/api/media").json()["items"] if m["kind"] == "video")
    svc = readyahead.service(state)
    seen_in_db: list[float | None] = []
    real_progress = svc.progress

    def spy_progress(username: str, media_id: int, position: float, duration: float) -> None:
        with state.db.connect() as conn:
            row = conn.execute(
                "SELECT position FROM user_playback WHERE username=? AND media_id=?", (username, media_id)
            ).fetchone()
        seen_in_db.append(float(row["position"]) if row is not None else None)
        real_progress(username, media_id, position, duration)

    monkeypatch.setattr(svc, "progress", spy_progress)
    assert authed.put(f"/api/playback/{item['id']}", json={"position": 950.0, "duration": 1800.0}).status_code == 204
    assert seen_in_db == [950.0], "ReadyAhead.progress must run only after the >=50% position is committed to SQLite"


def test_readyahead_fill_yields_during_active_gate_reading_and_play_waits(
    authed: Any, fake_qbit: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_readyahead import enable, listed, release

    state = authed.app.state.cs
    svc = readyahead.service(state)
    movie = SimpleNamespace(kind="movie", id="tt0063350", episodes=[])
    added: list[str] = []

    async def candidates(username: str) -> list[Any]:
        return [(movie, None, None)]

    async def find(title: Any, season: Any, episode: Any, **_: Any) -> dict[str, Any]:
        return {"choices": [release("best", "fast", recommended=True)]}

    async def add_result(
        st: Any, provider: str, torrent_url: Any, magnet_url: Any, title: str = "", *,
        top: bool = False, member: Any = None, forced: bool = False,
    ) -> Any:
        added.append(str(torrent_url))
        fake_qbit.torrents[HASH_A] = {"hash": HASH_A, "name": title, "progress": 0.01, "state": "downloading"}
        return torrent_routes.Added(HASH_A, title, "provider", str(torrent_url), provider)

    async def have(*_: Any) -> bool:
        return False

    monkeypatch.setattr(svc, "candidates", candidates)
    monkeypatch.setattr(svc, "_have", have)
    monkeypatch.setattr(state.releases, "find", find)
    monkeypatch.setattr(torrent_routes, "add_result", add_result)
    monkeypatch.setattr(readyahead, "has_free_space", lambda *_: True)
    listed(state, movie.id)
    enable(authed)

    # 1. Active Gate._reading -> _fill yields completely.
    gate = partial.gate_for(state)
    gate._reading[f"{HASH_B}:0"] = 1
    try:
        authed.portal.call(svc.run_once)
        assert added == [] and svc._fill_deferred is True
    finally:
        gate._reading.pop(f"{HASH_B}:0", None)

    # 2. Active Get & play wait -> _fill yields completely.
    state._play_waits = {"admin": {HASH_B: time.monotonic() + 30.0}}
    try:
        authed.portal.call(svc.run_once)
        assert added == [] and svc._fill_deferred is True
    finally:
        state._play_waits.clear()

    # 3. Playback starting during a slow releases.find() aborts before _add_free().
    async def slow_find(title: Any, season: Any, episode: Any, **_: Any) -> dict[str, Any]:
        gate._reading[f"{HASH_B}:0"] = 1
        return {"choices": [release("best", "fast", recommended=True)]}

    monkeypatch.setattr(state.releases, "find", slow_find)
    try:
        authed.portal.call(svc.run_once)
        assert added == [] and svc._fill_deferred is True
    finally:
        gate._reading.pop(f"{HASH_B}:0", None)

    # 4. Quiet tunnel -> _fill proceeds normally.
    monkeypatch.setattr(state.releases, "find", find)
    authed.portal.call(svc.run_once)
    assert added == ["tok-best"] and svc._fill_deferred is False


def test_readyahead_skips_episode_already_warming_in_greedy(authed: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    state = authed.app.state.cs
    svc = readyahead.service(state)
    show = SimpleNamespace(kind="series", id="tt8100006", episodes=[])

    # Another account warming the episode never suppresses admin's ready-ahead (privacy isolation).
    other_warm = SimpleNamespace(key=("series", "tt8100006", 1, 2))
    monkeypatch.setattr(state, "_greedy", SimpleNamespace(_warms={"rowan": other_warm}, _starting={}), raising=False)
    assert not svc._greedy_warming("admin", "series", "tt8100006", 1, 2)

    # Admin's own active warm or in-flight starting token suppresses duplicate ready-ahead download.
    admin_warm = SimpleNamespace(key=("series", "tt8100006", 1, 2))
    monkeypatch.setattr(state, "_greedy", SimpleNamespace(_warms={"admin": admin_warm}, _starting={}), raising=False)
    assert svc._greedy_warming("admin", "series", "tt8100006", 1, 2)
    assert asyncio.run(svc._have("admin", show, 1, 2, {})) is True

    token = SimpleNamespace(key=("series", "tt8100006", 1, 3))
    monkeypatch.setattr(state, "_greedy", SimpleNamespace(_warms={}, _starting={"admin": token}), raising=False)
    assert svc._greedy_warming("admin", "series", "tt8100006", 1, 3)


def test_readyahead_cut_down_season_pack_episode_check_in_have_and_tend(
    authed: Any, fake_qbit: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import watch

    state = authed.app.state.cs
    svc = readyahead.service(state)
    show = SimpleNamespace(kind="series", id="tt8100006", title="Show", episodes=[])
    pack_files = [
        {"index": 0, "name": "Show.S01/Show.S01E01.mkv", "size": 2_000_000_000, "priority": 1, "progress": 1.0},
        {"index": 1, "name": "Show.S01/Show.S01E02.mkv", "size": 2_000_000_000, "priority": 0, "progress": 0.0},
    ]
    fake_qbit.torrents[HASH_A] = {"hash": HASH_A, "name": "Show.S01.1080p", "progress": 1.0, "state": "stoppedUP"}

    async def fake_files(info_hash: str) -> list[dict[str, Any]]:
        return pack_files if info_hash == HASH_A else []

    monkeypatch.setattr(state.qbit, "files", fake_files)

    async def fake_availability(st: Any, title: Any, hashes: Any, username: str, **_: Any) -> dict[str, Any]:
        return {
            "local": [],
            "downloads": [{"hash": HASH_A, "seasons": [1], "episodes": [], "phase": "ready"}],
        }

    monkeypatch.setattr(watch, "availability", fake_availability)
    torrents = {HASH_A: fake_qbit.torrents[HASH_A]}
    assert authed.portal.call(svc._have, "admin", show, 1, 1, torrents) is True
    assert authed.portal.call(svc._have, "admin", show, 1, 2, torrents) is False, \
        "cut-down season pack with Ep2 at priority 0 must not count as already having Ep2"

    # In _entry_stream/_tend, a series entry targeting (1, 2) resolves Ep2's file via watch.file_stream, not Ep1.
    picked: list[str] = []

    async def fake_file_stream(st: Any, torrent: Any, f: dict[str, Any], username: str, **_: Any) -> dict[str, Any]:
        picked.append(str(f["name"]))
        return {"ready": False, "fraction": 0.05, "media": {"id": 99, "size": int(f["size"])}}

    monkeypatch.setattr(watch, "file_stream", fake_file_stream)
    entry = {"username": "admin", "kind": "series", "title_id": "tt8100006", "season": 1, "episode": 2,
             "info_hash": HASH_A, "state": "fetching", "created_at": time.time()}
    stream = authed.portal.call(svc._entry_stream, entry, fake_qbit.torrents[HASH_A])
    assert stream is not None and picked == ["Show.S01/Show.S01E02.mkv"]


def test_readyahead_have_resolves_opaque_id_for_non_admin_season_pack(
    authed: Any, fake_qbit: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import watch

    state = authed.app.state.cs
    svc = readyahead.service(state)
    show = SimpleNamespace(kind="series", id="tt8100006", title="Show", episodes=[])
    pack_files = [
        {"index": 0, "name": "Show.S01/Show.S01E01.mkv", "size": 2_000_000_000, "priority": 1, "progress": 0.4},
        {"index": 1, "name": "Show.S01/Show.S01E02.mkv", "size": 2_000_000_000, "priority": 0, "progress": 0.0},
    ]
    fake_qbit.torrents[HASH_A] = {"hash": HASH_A, "name": "Show.S01.1080p", "progress": 0.4, "state": "downloading"}

    async def fake_files(info_hash: str) -> list[dict[str, Any]]:
        return pack_files if info_hash == HASH_A else []

    async def member_availability(st: Any, title: Any, hashes: Any, username: str, **_: Any) -> dict[str, Any]:
        # member_view() replaces real hash with opaque_id("r...") for downloads owned by another account.
        return {
            "local": [],
            "downloads": [{"hash": torrent_routes.opaque_id(HASH_A), "seasons": [1], "episodes": [],
                           "phase": "downloading"}],
        }

    monkeypatch.setattr(state.qbit, "files", fake_files)
    monkeypatch.setattr(watch, "availability", member_availability)
    torrents = {HASH_A: fake_qbit.torrents[HASH_A]}
    assert authed.portal.call(svc._have, "rowan", show, 1, 1, torrents) is True, \
        "non-admin must recognize an actively downloading episode via opaque_id"
    assert authed.portal.call(svc._have, "rowan", show, 1, 2, torrents) is False, \
        "non-admin must still see that Ep2 is priority 0 in the cut-down pack"


def test_readyahead_watched_checks_vod_sessions_seats_and_direct_streams(
    authed: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = readyahead.service(authed.app.state.cs)
    since = time.time() + 100.0  # no DB row after this

    assert not svc._watched(401, since)
    monkeypatch.setitem(vod._sessions, "vod-1", SimpleNamespace(media_id=401))
    assert svc._watched(401, since)

    assert not svc._watched(402, since)
    seat = SimpleNamespace(media_id=402)
    monkeypatch.setattr(transcode, "_seats", [seat])
    assert svc._watched(402, since)

    assert not svc._watched(403, since)
    health.direct_stream_start(403)
    try:
        assert svc._watched(403, since)
    finally:
        health.direct_stream_end(403)
    assert not svc._watched(403, since)


def test_readyahead_prime_claims_db_before_pause_never_pausing_claimed_torrent(
    authed: Any, fake_qbit: Any
) -> None:
    from tests.test_readyahead import enable

    state = authed.app.state.cs
    svc = readyahead.service(state)
    enable(authed)
    svc._upsert("admin", "movie", "tt0063350", None, None, HASH_A, "fetching")
    fake_qbit.torrents[HASH_A] = {"hash": HASH_A, "name": "Film", "progress": 0.2, "state": "downloading"}

    # Play claims the download before _prime() runs.
    svc.played(HASH_A, "admin")
    fake_qbit.calls.clear()
    primed = authed.portal.call(svc._prime, ("admin", "movie", "tt0063350"), HASH_A)
    assert primed is False
    assert not any(c.endswith(("/pause", "/stop")) for c in fake_qbit.calls), \
        "must never pause a torrent Play already claimed (avoids 60 s peer-drop stall)"


def test_readyahead_db_calls_run_off_event_loop(authed: Any, fake_qbit: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_readyahead import enable

    state = authed.app.state.cs
    svc = readyahead.service(state)
    enable(authed)
    svc._upsert("admin", "movie", "tt0063350", None, None, HASH_A, "fetching")
    fake_qbit.torrents[HASH_A] = {"hash": HASH_A, "name": "Film", "progress": 0.01, "state": "downloading"}

    on_loop: list[bool] = []
    real_connect = state.db.connect

    def guarded_connect() -> Any:
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return real_connect()

    async def no_stream(*_: Any, **__: Any) -> None:
        return None

    async def no_candidates(*_: Any) -> list[Any]:
        return []

    monkeypatch.setattr(state.db, "connect", guarded_connect)
    monkeypatch.setattr(partial, "stream_option", no_stream)
    monkeypatch.setattr(svc, "candidates", no_candidates)
    authed.portal.call(svc.run_once, True)
    authed.portal.call(svc.forget, "admin", "movie", "tt0063350")
    assert on_loop and all(not hit for hit in on_loop), "every DB connect inside async readyahead must run off-loop"


# --------------------------------------------------------------------------- P1-10: subtitles


def test_subtitles_start_whole_and_warm_defer_when_health_busy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "film.mkv"
    src.write_bytes(b"\0" * 1024)
    cache = tmp_path / "cache"
    extracted: list[Path] = []

    monkeypatch.setattr(subtitles, "tracks", lambda path, *_, **__: [{"id": "e0"}])
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")

    async def fake_window(exe: str, path: Any, number: int, window: Any, low: bool) -> None:
        window.raw += b"WEBVTT\n\n00:01:40.500 --> 00:01:42.000\nLine\n\n"
        window.read_to = window.end
        window.done = True
        window.notify()

    async def fake_extract(exe: str, path: Path, st: Any, cache_root: Path, numbers: list[int]) -> None:
        extracted.append(path)

    monkeypatch.setattr(subtitles, "_read_window", fake_window)
    monkeypatch.setattr(subtitles, "_extract_all", fake_extract)

    # While playback is active (direct stream active -> health.busy() truthy):
    health.direct_stream_start(777)
    try:
        async def run_busy() -> bytes:
            body = await subtitles.vtt(src, "e0", cache, at=100.0)
            await subtitles.warm(src, cache)
            if subtitles._inflight:
                await asyncio.gather(*list(subtitles._inflight.values()))
            return body

        body = asyncio.run(run_busy())
        assert b"Line" in body
        assert extracted == [], "start_whole and warm must defer full-file extraction while health.busy() is active"
    finally:
        health.direct_stream_end(777)

    # Once playback stops (idle): warm() extracts normally.
    asyncio.run(subtitles.warm(src, cache))
    assert extracted == [src]


def test_subtitles_growing_mkv_without_at_uses_gate_and_never_caches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "growing.mkv"
    src.write_bytes(b"\0" * 2048)
    cache = tmp_path / "cache"
    seen_paths: list[Any] = []
    whole_runs: list[Path] = []

    monkeypatch.setattr(subtitles, "tracks", lambda path, *_, **__: [{"id": "e0"}])
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")

    async def fake_window(exe: str, path: Any, number: int, window: Any, low: bool) -> None:
        seen_paths.append(path)
        window.raw += b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nOpening\n\n"
        window.read_to = window.end
        window.done = True
        window.notify()

    async def fake_extract(exe: str, path: Path, st: Any, cache_root: Path, numbers: list[int]) -> None:
        whole_runs.append(path)

    monkeypatch.setattr(subtitles, "_read_window", fake_window)
    monkeypatch.setattr(subtitles, "_extract_all", fake_extract)

    gate_url = "http://127.0.0.1:41234/tok.mkv"
    body = asyncio.run(subtitles.vtt(src, "e0", cache, at=None, source=gate_url))
    assert b"Opening" in body
    assert seen_paths == [gate_url], "growing MKV without ?at= must read through Gate URL, not raw sparse file"
    assert whole_runs == [], "growing MKV must never launch whole-file extraction"
    assert not list(cache.glob("*.vtt")), "growing MKV must never write a truncated VTT into the disk cache"


def test_subtitles_choosing_lock_not_held_across_embedded_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "slow-probe.mkv"
    src.write_bytes(b"\0" * 1024)
    cache = tmp_path / "cache"
    st = src.stat()
    # Pre-cache track e1 so a concurrent request for e1 can answer immediately if _choosing_lock isn't held.
    subtitles._store(cache / subtitles._cache_name(src, st, "e1"), b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nCached\n\n")

    probe_started = threading.Event()
    release_probe = threading.Event()
    lock_state_during_probe: list[bool] = []

    def slow_tracks(path: Path, *_: Any, **__: Any) -> list[dict[str, Any]]:
        probe_started.set()
        release_probe.wait(timeout=10)
        return [{"id": "e0"}, {"id": "e1"}]

    async def fake_window(exe: str, path: Any, number: int, window: Any, low: bool) -> None:
        window.raw += b"WEBVTT\n\n00:00:10.000 --> 00:00:11.000\nProbed\n\n"
        window.read_to = window.end
        window.done = True
        window.notify()

    monkeypatch.setattr(subtitles, "tracks", slow_tracks)
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    monkeypatch.setattr(subtitles, "_read_window", fake_window)

    async def run() -> tuple[bytes, bytes]:
        t1 = asyncio.create_task(subtitles.vtt(src, "e0", cache, at=10.0, ahead=True))
        await asyncio.to_thread(probe_started.wait, 10)
        lock_state_during_probe.append(subtitles._choosing_lock(str(src)).locked())
        # While t1 is blocked inside ffprobe, t2 for cached e1 completes immediately without waiting for release_probe.
        cached_body = await asyncio.wait_for(subtitles.vtt(src, "e1", cache, at=10.0, ahead=True), timeout=5)
        release_probe.set()
        probed_body = await asyncio.wait_for(t1, timeout=5)
        return cached_body, probed_body

    cached_body, probed_body = asyncio.run(run())
    assert lock_state_during_probe == [False], "_choosing_lock must not be held across _embedded() ffprobe"
    assert b"Cached" in cached_body and b"Probed" in probed_body


def test_subtitles_embedded_caller_a_cancel_does_not_break_caller_b(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "cancel-dedup.mkv"
    src.write_bytes(b"\0" * 1024)
    cache = tmp_path / "cache"
    probe_started = threading.Event()
    release_probe = threading.Event()

    def slow_tracks(path: Path, *_: Any, **__: Any) -> list[dict[str, Any]]:
        probe_started.set()
        release_probe.wait(timeout=10)
        return [{"id": "e0"}]

    async def fake_window(exe: str, path: Any, number: int, window: Any, low: bool) -> None:
        window.raw += b"WEBVTT\n\n00:00:10.000 --> 00:00:11.000\nSurvived\n\n"
        window.read_to = window.end
        window.done = True
        window.notify()

    monkeypatch.setattr(subtitles, "tracks", slow_tracks)
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    monkeypatch.setattr(subtitles, "_read_window", fake_window)

    async def run() -> bytes:
        caller_a = asyncio.create_task(subtitles.vtt(src, "e0", cache, at=10.0, ahead=True))
        await asyncio.to_thread(probe_started.wait, 10)
        caller_b = asyncio.create_task(subtitles.vtt(src, "e0", cache, at=10.0, ahead=True))
        # Let caller_b join the in-flight standalone probe task, then cancel caller_a.
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        caller_a.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller_a
        release_probe.set()
        return await asyncio.wait_for(caller_b, timeout=10)

    body = asyncio.run(run())
    assert b"Survived" in body
    assert not subtitles._embedded_inflight


def test_subtitles_read_window_now_drain_timeout_kills_and_settles_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Emits out_time_us reaching window.end (so watching finishes immediately) then hangs until SIGKILLed.
    script = tmp_path / "hung_ffmpeg.py"
    script.write_text(
        "import sys, time\n"
        "sys.stdout.buffer.write(b'WEBVTT\\n\\n00:00:01.000 --> 00:00:02.000\\nFirst\\n\\n')\n"
        "sys.stdout.buffer.flush()\n"
        "sys.stderr.buffer.write(b'out_time_us=10000000\\n')\n"
        "sys.stderr.buffer.flush()\n"
        "time.sleep(60)\n"
    )
    real_exec = asyncio.create_subprocess_exec
    recorded: list[Any] = []

    async def fake_exec(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        proc = await real_exec(sys.executable, str(script), **{k: v for k, v in kwargs.items() if k != "pass_fds"})
        recorded.append(proc)
        return proc

    monkeypatch.setattr(subtitles.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(subtitles, "WINDOW_DRAIN", 1.0)
    window = subtitles._Window(0.0, 10.0, file="k")
    ok = asyncio.run(subtitles._read_window_now("/usr/bin/ffmpeg", tmp_path / "f.mkv", 0, window, low=False))
    assert ok is True
    assert window.done is True
    assert recorded and recorded[0].returncode is not None, "hung ffmpeg must be killed and reaped on drain timeout"
    assert b"First" in bytes(window.raw)


def test_subtitles_read_window_now_drains_cleanly_without_sigkill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / "fake_ffmpeg.py"
    script.write_text(
        "import sys\n"
        "sys.stdout.buffer.write(b'WEBVTT\\n\\n00:00:01.000 --> 00:00:02.000\\nFirst\\n\\n')\n"
        "sys.stdout.buffer.flush()\n"
        "sys.stderr.buffer.write(b'out_time_us=10000000\\nprogress=end\\n')\n"
        "sys.stderr.buffer.flush()\n"
        "sys.stdout.buffer.write(b'00:00:08.000 --> 00:00:09.000\\nTrailing\\n\\n')\n"
        "sys.stdout.buffer.flush()\n"
    )
    real_exec = asyncio.create_subprocess_exec
    recorded: list[Any] = []

    async def fake_exec(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        proc = await real_exec(sys.executable, str(script), **{k: v for k, v in kwargs.items() if k != "pass_fds"})
        recorded.append(proc)
        return proc

    monkeypatch.setattr(subtitles.asyncio, "create_subprocess_exec", fake_exec)
    window = subtitles._Window(0.0, 10.0, file="k")
    ok = asyncio.run(subtitles._read_window_now("/usr/bin/ffmpeg", tmp_path / "f.mkv", 0, window, low=False))
    assert ok is True
    assert recorded and recorded[0].returncode == 0, "ffmpeg must exit cleanly rather than being SIGKILLed early"
    assert b"Trailing" in bytes(window.raw)


# --------------------------------------------------------------------------- P1-11: trickplay & health


def test_health_busy_tracks_active_direct_stream_readers(authed: Any, tmp_path: Path) -> None:
    state = authed.app.state.cs
    assert health.busy(state) is None

    sample = tmp_path / "video.mp4"
    sample.write_bytes(b"0123456789" * 100)

    async def check_active() -> tuple[str | None, str | None]:
        gen = media_router._iter_file(sample, 0, 1000, media_id=501)
        await gen.__anext__()
        during = health.busy(state)
        await gen.aclose()
        after = health.busy(state)
        return during, after

    during, after = asyncio.run(check_active())
    assert during == "someone is watching"
    assert after is None


def test_direct_stream_http_disconnect_releases_health_busy_and_closes_fd(authed: Any, tmp_path: Path) -> None:
    state = authed.app.state.cs
    assert health.busy(state) is None
    sample = tmp_path / "big.mp4"
    sample.write_bytes(b"x" * (media_router.CHUNK_SIZE * 4))

    async def run_disconnect() -> tuple[str | None, str | None]:
        first_chunk_sent = asyncio.Event()
        seen_during: list[str | None] = []
        closed_gen = [False]

        async def slow_chunks() -> Any:
            try:
                yield b"chunk-1"
                await asyncio.sleep(60)  # client disconnects while suspended here
                yield b"chunk-2"
            finally:
                closed_gen[0] = True

        resp = media_router._TrackedStreamingResponse(slow_chunks(), media_id=502, media_type="video/mp4")

        async def receive() -> dict[str, Any]:
            await first_chunk_sent.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.body" and message.get("body"):
                seen_during.append(health.busy(state))
                first_chunk_sent.set()

        await asyncio.wait_for(resp({"type": "http", "method": "GET"}, receive, send), timeout=5)
        assert closed_gen[0], "body_iterator must be closed on disconnect"
        return seen_during[0] if seen_during else None, health.busy(state)

    during, after = asyncio.run(run_disconnect())
    assert during == "someone is watching"
    assert after is None, "http.disconnect must never wedge health.busy()"

    # Even if fh.close() raises OSError inside _iter_file, direct_stream_end must still have run synchronously first.
    async def run_close_error() -> str | None:
        gen = media_router._iter_file(sample, 0, 100, media_id=503)
        await gen.__anext__()
        assert health.busy(state) == "someone is watching"
        await gen.aclose()
        return health.busy(state)

    assert asyncio.run(run_close_error()) is None


def test_trickplay_hd_bif_route_serves_during_active_playback(
    authed: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = authed.app.state.cs
    state.indexer.scan()
    film = next(m for m in authed.get("/api/media").json()["items"] if m["kind"] == "video")
    with state.db.connect() as conn:
        row = dict(conn.execute("SELECT * FROM media WHERE id = ?", (film["id"],)).fetchone())
    key = trickplay.cache_key(row)
    folder = trickplay.root(state.settings) / key
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "index.json").write_text(json.dumps({
        "version": trickplay.VERSION, "interval": 10, "width": 320, "height": 180,
        "columns": 5, "rows": 5, "count": 2, "sheets": 1, "duration": 20.0,
    }))
    fake_jpeg = b"\xff\xd8A\xff\xd9\xff\xd8B\xff\xd9"
    monkeypatch.setattr(trickplay.subprocess, "run", lambda args, **k: subprocess.CompletedProcess(args, 0, fake_jpeg, b""))
    monkeypatch.setattr(trickplay, "_low_priority", lambda: [])

    # Active playback ("someone is watching") must NOT trigger a 503 Catch-22 on Roku's hd.bif request.
    health.direct_stream_start(int(film["id"]))
    try:
        assert health.busy(state) == "someone is watching"
        resp = authed.get(f"/api/media/{film['id']}/trickplay/{key}/hd.bif")
        assert resp.status_code == 200
        assert len(trickplay.read_bif(resp.content)[1]) == 2
    finally:
        health.direct_stream_end(int(film["id"]))

    # A heavy library scan still defers an uncached build with 503 Retry-After: 30.
    (folder / "hd.bif").unlink()
    monkeypatch.setattr(state.indexer, "running", True)
    deferred = authed.get(f"/api/media/{film['id']}/trickplay/{key}/hd.bif")
    assert deferred.status_code == 503 and deferred.headers["retry-after"] == "30"


def test_trickplay_renderer_cancels_promptly_on_health_notify_play(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeper = tmp_path / "slow_ffmpeg.py"
    sleeper.write_text("import time\ntime.sleep(60)\n")
    # Set BUSY_CHECK huge so polling would take 60 s; only health.notify_play() can wake it promptly.
    monkeypatch.setattr(trickplay, "BUSY_CHECK", 60.0)
    monkeypatch.setattr(trickplay, "_low_priority", lambda: [])

    real_exec = asyncio.create_subprocess_exec
    is_busy = [False]
    renderer = trickplay.Renderer(tmp_path / "tp", "k", tmp_path / "f.mp4", {"duration": 30.0, "video": {}},
                                  cuda=False, busy=lambda: "someone is watching" if is_busy[0] else None)

    async def run() -> None:
        spawned = asyncio.Event()

        async def tracking_exec(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
            proc = await real_exec(*args, **kwargs)
            spawned.set()
            return proc

        monkeypatch.setattr(trickplay.asyncio, "create_subprocess_exec", tracking_exec)
        task = asyncio.create_task(renderer._run([sys.executable, str(sleeper)]))
        await asyncio.wait_for(spawned.wait(), timeout=10)
        # Yield once so _run enters asyncio.wait(..., play_task) after subprocess creation.
        await asyncio.sleep(0)
        is_busy[0] = True
        health.notify_play()
        with pytest.raises(trickplay.Deferred, match="someone is watching"):
            await asyncio.wait_for(task, timeout=5)

    asyncio.run(run())


def test_trickplay_build_bif_deduplicates_and_checks_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "render"
    folder.mkdir()
    sheets = 10  # with BIF_BATCH=8, requires 2 batched ffmpeg calls (not 10!)
    (folder / "index.json").write_text(json.dumps({
        "version": trickplay.VERSION, "interval": 10, "width": 320, "height": 180,
        "columns": 5, "rows": 5, "count": 4, "sheets": sheets, "duration": 40.0,
    }))
    fake_jpeg = b"\xff\xd8FRAME\xff\xd9" * 2
    first_entered = threading.Event()
    allow_finish = threading.Event()
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(args)
        if len(calls) == 1:
            first_entered.set()
            allow_finish.wait(timeout=10)
        return subprocess.CompletedProcess(args, 0, fake_jpeg, b"")

    monkeypatch.setattr(trickplay.subprocess, "run", fake_run)
    monkeypatch.setattr(trickplay, "_low_priority", lambda: [])

    results: list[Path] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            results.append(trickplay.build_bif(folder))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    t1 = threading.Thread(target=worker)
    t1.start()
    assert first_entered.wait(timeout=10)
    t2 = threading.Thread(target=worker)
    t2.start()
    allow_finish.set()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert not errors
    assert results == [folder / "hd.bif", folder / "hd.bif"]
    assert len(calls) == 2, f"expected 2 batched calls for 10 sheets (deduped across 2 threads), got {len(calls)}"

    # Busy check between batches defers cleanly without running the remaining batch.
    folder2 = tmp_path / "render2"
    folder2.mkdir()
    (folder2 / "index.json").write_text((folder / "index.json").read_text())
    calls.clear()
    allow_finish.set()
    busy_calls = [0]

    def busy_after_first() -> str | None:
        busy_calls[0] += 1
        return "someone is watching" if busy_calls[0] >= 2 else None

    with pytest.raises(trickplay.Deferred, match="someone is watching"):
        trickplay.build_bif(folder2, busy=busy_after_first)
    assert len(calls) == 1 and not (folder2 / "hd.bif").exists()


# --------------------------------------------------------------------------- P1-12: GPU startup polish & docs


def test_gpu_default_cuda_cache_path_persists_in_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CUDA_CACHE_PATH", raising=False)
    monkeypatch.setenv("CLEARSTREAM_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(gpu, "_data_dir", None)
    assert gpu.default_cuda_cache_path() == tmp_path / "cuda-cache"

    # Non-writable data_dir falls back cleanly to system tempdir instead of failing.
    monkeypatch.setattr(gpu, "_writable_dir", lambda p: False)
    assert gpu.default_cuda_cache_path(tmp_path).name == "clearstream-cuda-cache"
    monkeypatch.undo()

    monkeypatch.delenv("CUDA_CACHE_PATH", raising=False)
    monkeypatch.setenv("CLEARSTREAM_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(gpu, "_data_dir", None)
    (tmp_path / "nvidiactl").touch()
    monkeypatch.setenv("CLEARSTREAM_GPU", "auto")
    monkeypatch.setattr(gpu, "DEVICE", tmp_path / "nvidiactl")
    monkeypatch.setattr(gpu.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(gpu.subprocess, "run", lambda args, **k: subprocess.CompletedProcess(args, 0, b"", b""))
    found = gpu.detect()
    assert found.encode and found.decode
    assert Path(gpu.os.environ["CUDA_CACHE_PATH"]) == tmp_path / "cuda-cache"
    assert (tmp_path / "cuda-cache").is_dir()


def test_gpu_detect_decouples_nvdec_from_10bit_hevc_nvenc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "nvidiactl").touch()
    monkeypatch.setenv("CLEARSTREAM_GPU", "auto")
    monkeypatch.setenv("CUDA_CACHE_PATH", str(tmp_path / "cuda"))
    monkeypatch.setattr(gpu, "DEVICE", tmp_path / "nvidiactl")
    monkeypatch.setattr(gpu.shutil, "which", lambda name: f"/usr/bin/{name}")

    calls: list[list[str]] = []

    def no_hevc_nvenc(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(args)
        if "hevc_nvenc" in args:
            return subprocess.CompletedProcess(args, 1, b"", b"Unknown encoder 'hevc_nvenc'")
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(gpu.subprocess, "run", no_hevc_nvenc)
    found = gpu.detect()
    assert found.encode and found.decode, "NVDEC must still be detected when 10-bit hevc_nvenc is unavailable"
    assert any("hevc_nvenc" in c for c in calls)
    assert any("scale_cuda=w=160:h=120:format=nv12" in " ".join(c) for c in calls)


def test_gpu_decode_includes_av1_gated_on_hardware_probe_and_docs_reflect_production(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "av1" in gpu.GPU_DECODE
    assert {"yuv420p", "yuv420p10le"} <= gpu.GPU_DECODE["av1"]

    # Turing / Debian FFmpeg 5.1: AV1 sample probe fails -> decode_av1=False -> chain skips CUDA for AV1.
    (tmp_path / "nvidiactl").touch()
    monkeypatch.setenv("CLEARSTREAM_GPU", "auto")
    monkeypatch.setenv("CUDA_CACHE_PATH", str(tmp_path / "cuda"))
    monkeypatch.setattr(gpu, "DEVICE", tmp_path / "nvidiactl")
    monkeypatch.setattr(gpu.shutil, "which", lambda name: f"/usr/bin/{name}")

    def turing_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        if any(a.endswith("sample.ivf") for a in args):
            return subprocess.CompletedProcess(args, 1, b"", b"No support for codec av1")
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(gpu.subprocess, "run", turing_run)
    found = gpu.detect()
    assert found.encode and found.decode and not found.decode_av1
    av1_info = {"copy_video": False, "video": {"codec": "av1", "pix_fmt": "yuv420p10le"}}
    monkeypatch.setattr(gpu, "_status", found)
    assert asyncio.run(gpu.chain(av1_info)) == [gpu.NVENC, gpu.CPU]

    # Ampere/Ada+ with hardware AV1 NVDEC: decode_av1=True -> chain puts CUDA first for AV1.
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True, decode_av1=True))
    assert asyncio.run(gpu.chain(av1_info)) == [gpu.CUDA, gpu.NVENC, gpu.CPU]

    # Defense in depth: an AV1 codec refusal never counts toward FAILURE_LIMIT.
    gpu._failures = 0
    assert gpu.failed(gpu.CUDA, "hwaccel: No support for codec av1") is False
    assert gpu._failures == 0

    doc = (Path(__file__).resolve().parents[1] / "docs" / "GPU-ENCODING.md").read_text()
    assert "prepared, not applied" not in doc
    assert "Not deployed yet." not in doc
