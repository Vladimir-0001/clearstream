"""Day 14 follow-up, server (docs/STREAMING.md "Day 14 follow-up: server").

1. A point past FINISHED_AT (95 %) in a file still downloading is the download's edge, not the end credits: it stays in
   Continue watching (Android D14-2: a 270 s film stopped at 261.2 s, 96.7 %, dropped out, and its downloading page
   then showed no Play). A complete file keeps the 95 % rule.
2. ``player_starts`` (the day-14 start timings: account and device names) is in app/db.py's schema, removed with the
   account (``security.delete_user``) and from sandbox database copies (``kit.scrub``).
3. "hls start refused" is written once per screen and code per window, with ``suppressed`` (the pentest's start-limit
   flood wrote 238 KB of its 812 KB log through it).
4. The progressive path (``transcode.stream``) counts a GPU run's first chunk as its success, as event HLS does since
   PT-44: it counted only exit code 0, and a closed stream is a kill.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import db as app_db
from app import gpu, health, transcode
from app.qbit import QbitError
from app.routers import media
from tests.conftest import login
from tests.test_accounts import create
from tests.test_d13_server import MEDIA_LOG, _lines, _shown, hls_runs  # noqa: F401 - shared fixture
try:
    from tests.test_sandbox_kit import kit, production_like
except ImportError:  # public export: private test tooling, see private_only.txt
    kit = production_like = None
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

# ----- 1. a point at the download's edge stays in Continue watching

FILM = "Edge Film (2021)/Edge.Film.2021.1080p.WEB.H264-GRP.mkv"
PACK = "Edge Show S01"
EPISODE = f"{PACK}/Edge Show S01E01.mkv"


def _file(root: Path, rel: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)


def _ids(client: TestClient) -> dict[str, int]:
    client.app.state.cs.indexer.scan()
    return {i["rel_path"]: i["id"] for i in client.get("/api/media", params={"page_size": 100}).json()["items"]}


def _downloading(client: TestClient, fake_qbit: Any, rel: str, progress: float) -> None:
    """qBittorrent lists a download of this library path (root 0), ``progress`` done."""
    save = client.app.state.cs.settings.qbit_save_path
    fake_qbit.torrents["a" * 40] = {"hash": "a" * 40, "name": rel.rsplit("/", 1)[-1], "progress": progress,
                                    "state": "downloading", "save_path": save, "content_path": f"{save}/{rel}"}
    client.app.state.cs.qbit._read_cache.clear()  # qBittorrent's reads are shared for a second


def _finished(client: TestClient, fake_qbit: Any) -> None:
    fake_qbit.torrents.clear()
    client.app.state.cs.qbit._read_cache.clear()


def _continuing(client: TestClient) -> dict[int, float]:
    r = client.get("/api/playback")
    assert r.status_code == 200, r.text
    return {c["media"]["id"]: c["position"] for c in r.json()}


def _save(client: TestClient, media_id: int, position: float, duration: float) -> None:
    r = client.put(f"/api/playback/{media_id}", json={"position": position, "duration": duration})
    assert r.status_code == 204, r.text


def test_a_point_at_the_download_s_edge_stays_in_continue_watching(authed, media_root, fake_qbit) -> None:
    _file(media_root, FILM)
    film = _ids(authed)[FILM]
    _downloading(authed, fake_qbit, FILM, 0.97)
    _save(authed, film, 261.205, 270)  # D14-2: the edge's pause, 96.7 %
    assert _continuing(authed) == {film: 261.205}, "before: dropped as finished, so the page had no Play"
    _finished(authed, fake_qbit)
    assert _continuing(authed) == {}, "the file is complete: past 95 % is the end credits again"


def test_a_complete_file_past_95_percent_is_still_finished(authed, media_root, fake_qbit) -> None:
    """Guard: the 95 % rule for complete files, and without qBittorrent's answer nothing is known to be
    downloading."""
    _file(media_root, FILM)
    film = _ids(authed)[FILM]
    _save(authed, film, 261.205, 270)
    assert _continuing(authed) == {}
    _downloading(authed, fake_qbit, FILM, 0.97)

    async def torrents(category: str | None = None) -> list[dict[str, Any]]:  # qbit.QbitClient.torrents's signature
        raise QbitError("qBittorrent is down")

    authed.app.state.cs.qbit.torrents = torrents
    assert _continuing(authed) == {}


def test_an_episode_still_coming_in_a_pack_stays_until_its_own_file_is_done(
        authed, media_root, fake_qbit, monkeypatch) -> None:
    _file(media_root, EPISODE)
    _file(media_root, f"{PACK}/Edge Show S01E02.mkv")
    episode = _ids(authed)[EPISODE]
    state = authed.app.state.cs
    done = {"progress": 0.97}

    async def files(info_hash: str) -> list[dict[str, Any]]:  # qbit.QbitClient.files's signature
        return [{"name": EPISODE, "progress": done["progress"]}, {"name": f"{PACK}/Edge Show S01E02.mkv",
                                                                  "progress": 0.1}]

    monkeypatch.setattr(state.qbit, "files", files)
    _downloading(authed, fake_qbit, PACK, 0.5)
    _save(authed, episode, 1500, 1560)  # 96.2 % of E01, its file not complete yet
    assert _continuing(authed) == {episode: 1500}, "before: E01 dropped as watched"
    done["progress"] = 1.0
    _downloading(authed, fake_qbit, PACK, 0.55)  # the pack moved on: its file list is read again
    # Day 16 (docs/EPISODES.md "Day 16: the next episode in Continue watching"): E01 is finished, so the show's next
    # episode, E02 (on its way in the pack, this account's to play), is listed at 0:00 in its place.
    second = _ids(authed)[f"{PACK}/Edge Show S01E02.mkv"]
    assert _continuing(authed) == {second: 0.0}, "E01's own file is complete: finished, though the pack downloads E02"


# ----- 2. player_starts: in the schema, and personal data


def test_player_starts_is_in_the_schema_with_the_other_tables(authed) -> None:
    assert "CREATE TABLE IF NOT EXISTS player_starts" in app_db.SCHEMA, "before: made by health.py on first use"
    with authed.app.state.cs.db.connect() as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert {"player_starts", "player_starts_user_at"} <= tables, "there before the first start"
    assert health.start_medians(authed.app.state.cs.db) == []


def test_deleting_an_account_removes_its_start_timings(authed) -> None:
    create(authed)
    state = authed.app.state.cs
    for name in ("rowan", "admin"):
        assert health.record_start(state.db, name, "Safari on iPhone", {"start_answer_ms": 120})
    state.auth.delete_user("rowan")
    with state.db.connect() as conn:
        left = [r[0] for r in conn.execute("SELECT username FROM player_starts")]
    assert left == ["admin"], "before: rowan's device names stayed for 7 days"


def test_the_sandbox_scrub_removes_or_adopts_start_timings(tmp_path: Path) -> None:
    for adopt in (None, "rowan"):
        copy = tmp_path / f"copy-{adopt}.sqlite3"
        production_like(copy)
        conn = sqlite3.connect(copy)
        conn.execute("CREATE TABLE IF NOT EXISTS player_starts (username TEXT NOT NULL, device TEXT NOT NULL, "
                     "at REAL NOT NULL, start_answer_ms INTEGER, start_first_ms INTEGER, start_second_ms INTEGER, "
                     "start_playing_ms INTEGER)")  # as production's day-14 database (made on first use)
        for name in ("rowan", "quill", "marlo", "admin"):
            conn.execute("INSERT INTO player_starts(username, device, at, start_answer_ms) VALUES(?, ?, 1, 100)",
                         (name, f"Safari on {name}'s iPhone"))
        conn.commit()
        conn.close()
        kit.scrub(copy, kit.new_credentials(tmp_path / f"creds-{adopt}"), adopt=adopt)
        conn = sqlite3.connect(copy)
        rows = conn.execute("SELECT username, device FROM player_starts").fetchall()
        conn.close()
        assert rows == ([] if adopt is None else [(kit.MEMBER, "Safari on rowan's iPhone")]), (adopt, rows)


# ----- 3. "hls start refused", capped per screen and code


def test_a_flood_of_refused_starts_writes_one_line_per_screen_and_code(
        mkv_client, hls_runs, monkeypatch, caplog) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    monkeypatch.setattr(media, "HLS_STARTS_PER_WINDOW", 1)
    monkeypatch.setattr(media, "HLS_START_WINDOW", 120.0)
    assert client.get(f"/api/media/{mid}/hls", params={"start": 10}).status_code == 200
    for n in range(30):  # one screen past its start limit
        assert client.get(f"/api/media/{mid}/hls", params={"start": 20 + n}).status_code == 429
    refused = [_shown(r) for r in _lines(caplog, "hls start refused")]
    assert len(refused) == 1, f"before: one line per refusal ({len(refused)})"
    assert (refused[0]["code"], refused[0]["at"], refused[0]["suppressed"]) == ("start_limit", 20, 0)
    monkeypatch.setattr(transcode, "available", lambda: False)  # another code: its own line
    assert client.get(f"/api/media/{mid}/hls", params={"start": 60}).status_code == 501
    login(client)  # another screen: its own line too
    assert client.get(f"/api/media/{mid}/hls", params={"start": 70}).status_code == 501
    refused = [_shown(r) for r in _lines(caplog, "hls start refused")]
    assert [(r["code"], r["at"]) for r in refused] == [("start_limit", 20), ("no_ffmpeg", 60), ("no_ffmpeg", 70)]
    assert refused[1]["screen"] != refused[2]["screen"]
    # The window passes: the first screen's next refusal of that code writes a line with the count.
    for entry in client.app.state.cs._refusal_lines.values():
        entry[0] = 0.0
    assert client.get(f"/api/media/{mid}/hls", params={"start": 80}).status_code == 501
    last = _shown(_lines(caplog, "hls start refused")[-1])
    assert (last["code"], last["at"], last["suppressed"]) == ("no_ffmpeg", 80, 0)
    assert len(_lines(caplog, "hls start")) == 1, "the one start that started"


def test_the_count_of_a_screen_s_refusals_reaches_its_next_line(mkv_client, hls_runs, monkeypatch, caplog) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    monkeypatch.setattr(media, "HLS_STARTS_PER_WINDOW", 1)
    monkeypatch.setattr(media, "HLS_START_WINDOW", 120.0)
    assert client.get(f"/api/media/{mid}/hls", params={"start": 10}).status_code == 200
    for n in range(12):
        assert client.get(f"/api/media/{mid}/hls", params={"start": 20 + n}).status_code == 429
    for entry in client.app.state.cs._refusal_lines.values():
        entry[0] = 0.0
    assert client.get(f"/api/media/{mid}/hls", params={"start": 40}).status_code == 429
    refused = [_shown(r) for r in _lines(caplog, "hls start refused")]
    assert [(r["at"], r["suppressed"]) for r in refused] == [(20, 0), (40, 11)], refused


# ----- 4. the progressive path's first chunk is its GPU success


@pytest.fixture
def gpu_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """NVENC and NVDEC detected and working (production's GPU), MEMORY_FAILURE_LIMIT - 1 out-of-memory starts in a
    row already counted."""
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True, reason="test"))
    monkeypatch.setattr(gpu, "_active", 0)
    monkeypatch.setattr(gpu, "_failures", 0)
    monkeypatch.setattr(gpu, "_recheck_at", 0.0)
    assert gpu._status is not None
    gpu._status.memory_failures = gpu.MEMORY_FAILURE_LIMIT - 1


H264_1080 = {"copy_video": False, "copy_audio": True, "video": {"codec": "h264", "pix_fmt": "yuv420p", "width": 1920,
                                                                 "height": 1080},
             "audio": [{"codec": "aac", "channels": 2}], "duration": 600.0}


def _ffmpeg(monkeypatch: pytest.MonkeyPatch, code: str) -> list[str]:
    used: list[str] = []

    def fake_args(path: Path | str, info: dict[str, Any], start: float, audio_index: int, *,
                  encoder: str = gpu.CPU, audio_stage: str = transcode.AUDIO_STAGES[0]) -> list[str]:
        used.append(encoder)
        return [sys.executable, "-c", code]

    monkeypatch.setattr(transcode, "ffmpeg_args", fake_args)
    return used


def test_a_progressive_gpu_stream_s_first_chunk_is_its_success(gpu_on: None, monkeypatch) -> None:
    """The viewer closes the stream after its first chunk (the run is killed, no exit code 0): the out-of-memory run
    is reset. HEAD: still MEMORY_FAILURE_LIMIT - 1, so the next starts could switch NVENC off on a working card."""
    used = _ffmpeg(monkeypatch, "import sys, time; sys.stdout.buffer.write(b'fmp4'); sys.stdout.flush(); "
                                "time.sleep(30)")

    async def run() -> tuple[bytes, int]:
        assert gpu._status is not None
        chunks = transcode.stream(Path("film.mkv"), H264_1080, 0.0, 0)
        first = await chunks.__anext__()
        await chunks.aclose()  # the viewer closed the stream: the run is killed
        return first, gpu._status.memory_failures

    assert asyncio.run(run()) == (b"fmp4", 0)
    assert used == [gpu.CUDA] and gpu._active == 0, "one run, its GPU session given back"


def test_a_gpu_run_that_exits_before_its_first_chunk_still_moves_on(
        gpu_on: None, monkeypatch) -> None:
    """Guard: a GPU run with no output moves on to the next encoder, whose first chunk is the success."""
    used: list[str] = []

    def fake_args(path: Path | str, info: dict[str, Any], start: float, audio_index: int, *,
                  encoder: str = gpu.CPU, audio_stage: str = transcode.AUDIO_STAGES[0]) -> list[str]:
        used.append(encoder)
        if encoder == gpu.CUDA:
            return [sys.executable, "-c", "import sys; sys.stderr.write('Invalid data found'); sys.exit(1)"]
        return [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'fmp4')"]

    monkeypatch.setattr(transcode, "ffmpeg_args", fake_args)

    async def run() -> bytes:
        return b"".join([c async for c in transcode.stream(Path("film.mkv"), H264_1080, 0.0, 0)])

    assert asyncio.run(run()) == b"fmp4"
    assert set(used) == {gpu.CUDA, gpu.NVENC} and used[-1] == gpu.NVENC, used  # cuda's audio fallbacks, then nvenc
    assert gpu._status is not None and gpu._status.memory_failures == 0
