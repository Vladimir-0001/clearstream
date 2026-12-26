"""Day 22, server team (docs/STREAMING.md "Day 22: server").

1. The release check gets its own cheap answer (``GET /api/system/release``), and ``/api/system/status`` bounds each
   stage (qBittorrent's version, the disk figures, the library count) and logs a slow answer's stages. Production
   (2026-11-25) took 8.0-19.3 s for the status in host stalls, every 10 minutes from open tabs' release checks.
2. A resume save answers within ``saves.ANSWER_WAIT`` while a root-disk stall holds the write lock (production
   16:25-16:36 UTC: 5.8-13.0 s); the point is read back meanwhile and lands once the disk lets it.
3. playback-info waits at most ``media.PLAYBACK_QBIT_WAIT`` for qBittorrent (last known + ``download_unknown``), and
   the gate serves the last piece map without its own ask once qBittorrent is known not to answer.
4. ``watch.unfinished_local`` answers from ``library.Fetching`` (one path parse per download per list, same answers).
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import saves
from app.routers import playback, system
from tests.test_transcode import mkv_client  # noqa: F401 - fixture


def _slow_log(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == "slow system status"]


# ----- 1. the release check and the status stages


def test_the_release_answer_asks_no_qbittorrent_disk_or_library(authed: TestClient,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    status = authed.get("/api/system/status").json()
    state, asked = authed.app.state.cs, []

    async def version() -> str:
        asked.append("qbit")
        return "v5"

    def volumes(state_: Any) -> list[Any]:
        asked.append("disk")
        return []

    monkeypatch.setattr(state.qbit, "version", version)
    monkeypatch.setattr(system, "volume_usage", volumes)
    resp = authed.get("/api/system/release")
    assert resp.status_code == 200
    assert resp.json() == {"release": status["release"]} and status["release"]
    assert asked == []  # before: the release came only with the status, which asks all three


def test_the_release_answer_still_needs_a_sign_in(client: TestClient) -> None:
    assert client.get("/api/system/release").status_code == 401


def test_a_slow_qbittorrent_holds_the_status_at_most_its_bound(authed: TestClient, monkeypatch: pytest.MonkeyPatch,
                                                              caplog: pytest.LogCaptureFixture) -> None:
    """qBittorrent answered a moment ago (its version is known) and is slow now: the status says "ok" with the version
    it knows within STATUS_QBIT_WAIT, and logs the stage. Before: the whole 3 s (production: its 10 s timeout)."""
    state = authed.app.state.cs
    first = authed.get("/api/system/status").json()
    assert first["qbittorrent"] == "ok"
    done = threading.Event()

    async def version() -> str:
        import asyncio

        await asyncio.sleep(3.0)
        done.set()
        return "v-late"

    monkeypatch.setattr(state.qbit, "version", version)
    caplog.set_level(logging.WARNING)
    started = time.monotonic()
    body = authed.get("/api/system/status").json()
    took = time.monotonic() - started
    assert took < system.STATUS_QBIT_WAIT + 0.8, took
    assert body["qbittorrent"] == "ok" and body["qbittorrent_version"] == first["qbittorrent_version"]
    slow = _slow_log(caplog)
    assert len(slow) == 1 and slow[0].bounded == ["qbit"] and slow[0].qbit_ms >= system.STATUS_QBIT_WAIT * 1000 - 50
    # A second tab meanwhile shares the ask under way (one ask per server, not one per tab).
    assert authed.get("/api/system/status").json()["qbittorrent"] == "ok"
    assert done.wait(5)
    time.sleep(0.1)
    assert authed.get("/api/system/status").json()["qbittorrent_version"] == "v-late"  # the late answer counts


def test_a_qbittorrent_that_hasnt_answered_lately_is_said_slow_not_ok(authed: TestClient,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    state = authed.app.state.cs
    authed.get("/api/system/status")
    done = threading.Event()

    async def version() -> str:
        import asyncio

        await asyncio.sleep(2.5)
        done.set()
        return "v"

    monkeypatch.setattr(state.qbit, "version", version)
    monkeypatch.setattr(state.qbit, "_answered_at", time.monotonic() - system.STATUS_RECENT - 1)
    body = authed.get("/api/system/status").json()
    assert body["qbittorrent"] == system.STATUS_SLOW_WORDS and body["qbittorrent_version"] is None
    assert done.wait(5)


def test_a_stalled_disk_holds_the_status_at_most_its_bound(authed: TestClient, monkeypatch: pytest.MonkeyPatch,
                                                           caplog: pytest.LogCaptureFixture) -> None:
    """The disk figures were read once; the next read stalls (a statvfs on a stalled drive): the status answers within
    STATUS_STAGE_WAIT with the figures it has. Before: it waited the whole 3 s."""
    first = authed.get("/api/system/status").json()
    assert first["storage"]
    real, done = system.volume_usage, threading.Event()

    def stalled(state_: Any) -> list[Any]:
        time.sleep(3.0)
        done.set()
        return real(state_)

    monkeypatch.setattr(system, "volume_usage", stalled)
    caplog.set_level(logging.WARNING)
    started = time.monotonic()
    body = authed.get("/api/system/status").json()
    took = time.monotonic() - started
    assert took < system.STATUS_STAGE_WAIT + 0.8, took
    assert body["storage"] == first["storage"] and body["index"] == first["index"]
    slow = _slow_log(caplog)
    assert len(slow) == 1 and slow[0].bounded == ["disk"]
    assert done.wait(5)


def test_a_quick_status_logs_nothing(authed: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    authed.get("/api/system/status")
    authed.get("/api/system/status")
    assert _slow_log(caplog) == []


# ----- 2. a resume save never waits seconds behind a stalled write


def _video(client: TestClient) -> tuple[str, int]:
    client.app.state.cs.indexer.scan()
    mid = client.get("/api/media?kind=video").json()["items"][0]["id"]
    return f"/api/playback/{mid}", int(mid)


def _stored(client: TestClient, mid: int) -> dict[str, Any] | None:
    with client.app.state.cs.db.connect() as conn:
        row = conn.execute("SELECT position, hidden FROM user_playback WHERE media_id=?", (mid,)).fetchone()
    return None if row is None else dict(row)


def _hold_write_lock_until(client: TestClient, release: threading.Event) -> threading.Thread:
    """Another writer holds the write lock until ``release`` is set (at most 30 s): a stall that lasts as long as the
    test needs, however slowly a loaded CI host runs it (test_d7_stall's ``hold_write_lock`` holds a fixed time)."""
    path = client.app.state.cs.db.path
    taken = threading.Event()

    def run() -> None:
        conn = sqlite3.connect(path, isolation_level=None, timeout=5)
        try:
            conn.execute("BEGIN IMMEDIATE")
            taken.set()
            release.wait(30)
            conn.execute("COMMIT")
        finally:
            conn.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert taken.wait(5)
    return thread


def _steady_wall_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """The saves' wall clock never steps back. A save is stamped ``time.time()`` and an older stamp never replaces a
    newer one (docs/PERFORMANCE.md D10-2), so a host clock step back between two saves 0.4 s apart drops the second as
    older, as it should (CI 5698, docs/CI.md "December 23")."""
    last = [0.0]

    class Clock:
        def __getattr__(self, name: str) -> Any:
            return getattr(time, name)

        @staticmethod
        def time() -> float:
            last[0] = max(time.time(), last[0] + 0.001)
            return last[0]

    monkeypatch.setattr(playback, "time", Clock())
    monkeypatch.setattr(saves, "time", Clock())  # the save writer's clock too (bugfinder #40's ranks read it)


def test_saves_during_a_stall_answer_at_once_and_the_newest_lands_after_it(authed: TestClient,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """Production 16:25-16:36 UTC: a root-disk stall held the write lock 5-13 s and each save waited it out, so the NAS's
    point fell that far behind the screen. Here another writer holds the lock while the player saves every 0.4 s: each
    save answers while the lock is still held, another screen reads the newest point meanwhile, and the newest is what
    lands. Before: the first save took the whole 5 s.
    Day 25 (docs/CI.md "Day 25"): under xdist on the Jetson one save of four took 933 ms against max < 900 (CI run
    3354: 507, 512, 933, 508 ms), a pause of the loaded worker, not a wait for the disk. So in whole milliseconds: all
    but the slowest save answer within the answer wait (+400 ms, as before), the slowest within it +1,500 ms (still far
    short of the stall), and the lock is held until the test lets go, not a fixed 5 s a slow run could outlast.
    December 23 (CI 5698): the saves' order is the test's, not the host clock's (``_steady_wall_clock``)."""
    _steady_wall_clock(monkeypatch)
    path, mid = _video(authed)
    assert authed.put(path, json={"position": 100, "duration": 3600}).status_code == 204
    release = threading.Event()
    holder = _hold_write_lock_until(authed, release)
    try:
        took = []
        for position in (110, 120, 130, 140):
            started = time.monotonic()
            assert authed.put(path, json={"position": position, "duration": 3600}).status_code == 204
            took.append(round((time.monotonic() - started) * 1000))
            assert holder.is_alive(), took  # answered while the disk still held the write, not after it
            time.sleep(0.4)
        answer_ms = round(saves.ANSWER_WAIT * 1000)
        assert sorted(took)[-2] < answer_ms + 400 and max(took) < answer_ms + 1500, took
        assert authed.get(path).json()["position"] == 140  # the laptop, picking up: the newest point, not 100
        assert _stored(authed, mid)["position"] == 100  # still waiting on the disk
    finally:
        release.set()
    holder.join(5)
    assert authed.app.state.cs._saves.settle(("admin", mid), 5)
    assert _stored(authed, mid)["position"] == 140
    cards = {c["media"]["id"]: c for c in authed.get("/api/playback").json()}
    assert cards[mid]["position"] == 140  # Continue watching answered afresh once it landed


def test_a_write_stuck_in_the_kernel_doesnt_hold_the_save_up(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The other half of a stall: the save's own write is the one the disk holds (no lock wait at all)."""
    path, mid = _video(authed)
    real = playback._write_point

    def stuck(conn: Any, params: tuple[Any, ...]) -> None:
        time.sleep(2.0)
        real(conn, params)

    monkeypatch.setattr(playback, "_write_point", stuck)
    started = time.monotonic()
    assert authed.put(path, json={"position": 700, "duration": 3600}).status_code == 204
    assert time.monotonic() - started < saves.ANSWER_WAIT + 0.4
    assert authed.get(path).json()["position"] == 700
    assert authed.app.state.cs._saves.settle(("admin", mid), 5)
    assert _stored(authed, mid)["position"] == 700


def test_an_older_point_never_replaces_a_newer_one_still_waiting(authed: TestClient) -> None:
    """A slow old tab's save, stamped earlier, arriving while the newer point waits for the disk: nothing changes."""
    from tests.test_d7_stall import hold_write_lock

    path, mid = _video(authed)
    seen = authed.get(path).json()["server_time"]
    holder = hold_write_lock(authed, 1.5)
    assert authed.put(path, json={"position": 1200, "duration": 3600}).status_code == 204
    assert authed.put(path, json={"position": 600, "duration": 3600, "observed_at": seen - 5}).status_code == 204
    assert authed.get(path).json()["position"] == 1200
    holder.join()
    assert authed.app.state.cs._saves.settle(("admin", mid), 5)
    assert _stored(authed, mid)["position"] == 1200


def test_remove_from_continue_watching_after_a_waiting_save_stays_removed(authed: TestClient) -> None:
    """The save's write brings a hidden title back when the point moved over 30 s; a removal right after a save still
    waiting for the disk goes after it, so it stays removed."""
    from tests.test_d7_stall import hold_write_lock

    path, mid = _video(authed)
    assert authed.put(path, json={"position": 300, "duration": 3600}).status_code == 204
    holder = hold_write_lock(authed, 1.0)
    assert authed.put(path, json={"position": 900, "duration": 3600}).status_code == 204
    assert authed.delete(path).status_code == 204
    holder.join()
    assert _stored(authed, mid) == {"position": 900, "hidden": 1}


def test_an_error_that_isnt_a_busy_disk_still_fails_the_save(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3

    path, _mid = _video(authed)

    def broken(conn: Any, params: tuple[Any, ...]) -> None:
        raise sqlite3.IntegrityError("constraint failed")

    monkeypatch.setattr(playback, "_write_point", broken)
    client = TestClient(authed.app, raise_server_exceptions=False)
    client.cookies, client.headers = authed.cookies, authed.headers
    assert client.put(path, json={"position": 5, "duration": 3600}).status_code == 500


# ----- 3. playback-info's qBittorrent wait, and the gate's second ask in a freeze

HASH = "e" * 40
NAME = "Show.S01E01.1080p.WEB.H264-GRP.mkv"


@pytest.fixture
def slow_qbit(mkv_client, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    """test_d21_qbunknown's downloading film, with a qBittorrent that answers each ask after ``world["slow"]`` s."""
    import asyncio
    from pathlib import Path

    from app import partial, transcode

    client, mid = mkv_client
    state = client.app.state.cs  # type: ignore[attr-defined]
    size = (Path(state.settings.downloads_dir) / NAME).stat().st_size
    world: dict[str, Any] = {"progress": 0.5, "slow": 0.0, "asks": 0}

    async def answer() -> None:
        world["asks"] += 1
        await asyncio.sleep(world["slow"])

    async def torrents(category: str | None = None) -> list[dict[str, Any]]:
        await answer()
        return [{"hash": HASH, "progress": world["progress"], "dlspeed": 4096, "save_path": "/downloads",
                 "content_path": f"/downloads/{NAME}"}]

    async def files(info_hash: str) -> list[dict[str, Any]]:
        await answer()
        return [{"index": 0, "name": NAME, "size": size, "progress": world["progress"]}]

    async def properties(info_hash: str) -> dict[str, Any]:
        await answer()
        return {"piece_size": 16384}

    async def piece_states(info_hash: str) -> list[int]:
        await answer()
        return [partial.HAVE]

    real_probe = transcode.probe

    async def probe(path: Path, container_mime: str, *, hevc: bool = False, source: str | None = None,
                    key: str | None = None, stamp: tuple[int, float] | None = None, db: Any = None,
                    apple: bool = False, account: str | None = None) -> dict[str, Any]:
        return await real_probe(path, container_mime, hevc=hevc, stamp=stamp, db=db, apple=apple, account=account)

    for name, fake in (("torrents", torrents), ("files", files), ("properties", properties),
                       ("piece_states", piece_states)):
        monkeypatch.setattr(state.qbit, name, fake)
    monkeypatch.setattr(transcode, "probe", probe)

    def info() -> tuple[dict[str, Any], float]:
        started = time.monotonic()
        got = client.get(f"/api/media/{mid}/playback-info")
        assert got.status_code == 200, got.text
        return got.json(), time.monotonic() - started

    return client, mid, state, world, info


def test_playback_info_answers_a_slow_qbittorrent_within_its_wait_as_last_known(slow_qbit) -> None:
    """A host stall makes qBittorrent take seconds (production: its 10 s timeout). The answer comes within
    PLAYBACK_QBIT_WAIT, with the download as last known and ``download_unknown``. Before: the whole 4 s."""
    from app.routers import media

    _client, _mid, _state, world, info = slow_qbit
    first, _took = info()
    assert first["downloading"]["fraction"] == 1.0 and "download_unknown" not in first
    world["slow"] = 4.0
    slow, took = info()
    assert took < media.PLAYBACK_QBIT_WAIT + 1.0, took
    assert slow.get("download_unknown") is True and slow["mode"] == "remux"
    assert slow["downloading"]["fraction"] == first["downloading"]["fraction"]
    assert slow["downloading"]["speed"] is None and slow["downloading"]["arriving"] is None
    world["slow"] = 0.0
    time.sleep(4.2)  # the look that outlived the answer ends: its answer counts from now on
    again, _took = info()
    assert "download_unknown" not in again and again["downloading"]["fraction"] == 1.0


def test_playback_info_for_a_file_never_seen_answers_unknown_within_its_wait(slow_qbit) -> None:
    from app.routers import media

    _client, _mid, _state, world, info = slow_qbit
    world["slow"] = 3.0
    got, took = info()
    assert took < media.PLAYBACK_QBIT_WAIT + 1.0, took
    assert got.get("download_unknown") is True and "downloading" not in got
    time.sleep(3.2)


def test_the_gate_skips_its_own_ask_once_qbittorrent_is_known_frozen(tmp_path) -> None:
    """Day 21's limit: a new start in a freeze waited find's 10 s, then the gate's own 10 s ask. Once a look has gone
    unanswered (``partial.late``), a read the last map covers is served without asking; once qBittorrent answers
    anything (its client's ``_answered_at``), the gate asks again. Before: every read asked, and waited its timeout."""
    import asyncio
    from types import SimpleNamespace

    import httpx

    from app import partial
    from app.partial import HAVE, Gate, PartialFile, Pieces
    from app.qbit import QbitUnavailable

    class Freezing:
        def __init__(self) -> None:
            self.frozen, self.asks, self._answered_at = False, 0, time.monotonic()

        async def piece_states(self, info_hash: str) -> list[int]:
            self.asks += 1
            if self.frozen:
                await asyncio.sleep(0.6)  # production: qBittorrent's 10 s timeout
                raise QbitUnavailable("qBittorrent didn't answer")
            self._answered_at = time.monotonic()
            return [HAVE] * 4 + [0] * 4

    path = tmp_path / "Film.mkv"
    path.write_bytes(bytes(range(256)) * 32)
    pf = PartialFile("f" * 40, 0, path, 8192, 0, 1024)

    async def scenario() -> None:
        qbit = Freezing()
        gate = Gate(Pieces(qbit))
        state = SimpleNamespace(_partial_gate=gate)
        await gate.pieces.get(pf.info_hash)
        qbit.frozen, qbit.asks = True, 0
        partial.late(state, path)  # playback-info's find didn't answer (a timeout, or past its wait)
        url = await gate.url(pf)
        async with httpx.AsyncClient() as client:
            started = time.monotonic()
            r = await client.get(url, headers={"Range": "bytes=0-4095"})
            took = time.monotonic() - started
            assert (r.status_code, r.content) == (206, path.read_bytes()[:4096])
            assert qbit.asks == 0 and took < 0.5, (qbit.asks, took)  # before: one ask, its whole timeout
            qbit.frozen, qbit._answered_at = False, time.monotonic()  # qBittorrent answers something again
            await asyncio.sleep(partial.PIECES_TTL + 0.05)
            r = await client.get(url, headers={"Range": "bytes=0-1023"})
            assert r.status_code == 206 and qbit.asks == 1, "asked again once it answers"
        await gate.close()

    asyncio.run(scenario())


# ----- 4. unfinished_local answers from the Library's index of the downloads


@pytest.mark.parametrize("order", [1, -1])
def test_unfinished_local_answers_what_the_pass_over_every_download_answered(order: int) -> None:
    from app import watch
    from tests.test_d21_pt71 import CASES, PATHS

    raws = [{"hash": f"{i:040x}", "content_path": c, "name": n, "progress": p}
            for i, (c, n, p) in enumerate(CASES)][::order]
    for root in (0, 1):
        for path in PATHS:
            row = {"root_index": root, "rel_path": path}
            for done in ((), {"Pack.S01/E01.mkv"}):
                assert watch.unfinished_local(row, raws, "/downloads", done) == \
                    watch._unfinished_scan(row, raws, "/downloads", done), (path, root, done)


def test_twelve_hundred_dead_downloads_cost_one_parse_each_not_one_per_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """A caller's loop over 50 library files with 1,200 dead downloads in qBittorrent's list (PT-71's shape): before,
    60,000 path parses (1,200 per file); now 1,200 for the list, and the same answers."""
    from app import watch

    dead = [{"hash": f"{i:040x}", "content_path": f"/downloads/Dead.{i}", "name": f"Dead.{i}", "progress": 0}
            for i in range(1200)]
    torrents = [*dead, {"hash": "a" * 40, "content_path": "/downloads/Pack.S01", "name": "Pack.S01", "progress": 0.4}]
    rows = [{"root_index": 0, "rel_path": f"Pack.S01/E{i:02d}.mkv" if i % 2 else f"Film.{i}/Film.mkv"}
            for i in range(50)]
    parsed, relative = [], watch._relative
    monkeypatch.setattr(watch, "_relative", lambda *a: parsed.append(a) or relative(*a))
    answers = [watch.unfinished_local(r, torrents, "/downloads") for r in rows]
    assert answers == [bool(i % 2) for i in range(50)]
    assert len(parsed) == len(torrents), len(parsed)  # before: 60,050
    # A list that grew since (the same object, one more download) is indexed afresh.
    torrents.append({"hash": "b" * 40, "content_path": "/downloads/Film.0", "name": "Film.0", "progress": 0.1})
    assert watch.unfinished_local(rows[0], torrents, "/downloads") is True
