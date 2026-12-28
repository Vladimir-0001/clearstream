"""Day 23, server team (docs/STREAMING.md "Day 23: server").

1. A member's request waits at most ``media.QBIT_WAIT_SECONDS`` for the access check's qBittorrent looks, the list and
   the file lists both (PT-13/PT-60, ``media._hidden_from``), and playback-info's ``PLAYBACK_QBIT_WAIT`` counts from
   that check. Production (2026-11-26 00:26-00:34 UTC, media 78618, a member's film still downloading in a folder): a
   save took 3.9 and 3.0 s and playback-info 2.2-3.6 s, each ending with a host stall; only the list was bounded.
2. The last-seen stamp a session's request writes once a minute waits at most ``security.SEEN_ANSWER_WAIT`` in all,
   also when the disk holds its commit (its busy timeout only bounded the wait for the lock).
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import db as db_module
from app import saves, security
from tests.helpers import PATIENT, wait_until
from tests.test_d22_security import THEIRS, theirs  # noqa: F401 - a member's pack, episode 2 still coming

SLOW = 3.0  # seconds each of qBittorrent's file-list answers takes (production: 2.2-3.9 s, a host stall)


class _Hold(threading.Event):
    """``threading.Event`` with an inverse ``wait_clear()`` barrier so fixtures wait without polling sleeps."""

    def __init__(self) -> None:
        super().__init__()
        self._cleared = threading.Event()
        self._cleared.set()

    def set(self) -> None:
        self._cleared.clear()
        super().set()

    def clear(self) -> None:
        super().clear()
        self._cleared.set()

    def wait_clear(self, timeout: float = 60.0) -> bool:
        return self._cleared.wait(timeout)


@pytest.fixture
def slow_files(theirs, fake_qbit, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    """``theirs``, with a qBittorrent whose torrent list answers at once and whose file lists take ``world["slow"]``.
    ``moved()``: the pack downloads on (its progress moves), as the family's film did, so the file memories, kept per
    progress, don't answer (a download that doesn't move is answered from them). ``world["held"]`` (a threading.Event):
    the file lists answer only once it is set, however long that takes (day 30: an order, not a clock); ``answered``
    counts the file lists that answered."""
    state = theirs["state"]
    real = state.qbit.files
    world: dict[str, Any] = {"slow": 0.0, "asks": 0, "answered": 0, "held": None}

    async def files(info_hash: str) -> list[dict[str, Any]]:  # QbitClient.files's signature
        world["asks"] += 1
        if world["held"] is not None:
            await asyncio.to_thread(world["held"].wait, 60)  # (off the app's loop, as a slow qBittorrent is)
        await asyncio.sleep(world["slow"])
        found = await real(info_hash)
        world["answered"] += 1
        return found

    def moved() -> None:
        fake_qbit.torrents[THEIRS]["progress"] += 0.01
        state.qbit._read_cache.clear()  # qBittorrent's one-second read cache

    monkeypatch.setattr(state.qbit, "files", files)
    world["moved"] = moved
    return theirs, world


def _timed(call: Any) -> tuple[Any, float]:
    started = time.monotonic()
    got = call()
    return got, time.monotonic() - started


def _timed_ms(call: Any) -> tuple[Any, int]:
    """``call()`` and how long it took, in whole milliseconds (docs/CI.md "The timing lint": a rounded value is not a
    float-seconds bet on the clock). ``_timed`` (seconds) stays for tests/test_d23_review_server.py."""
    started = time.monotonic()
    got = call()
    return got, int((time.monotonic() - started) * 1000)


# Audit of #504 (test truth): the order proofs below show a request answers while qBittorrent or the commit is held, so
# each IS bounded, but not by how much. These bounds put the size back without the CI 4069 float flake: whole
# milliseconds, with a slack of a second or more for a loaded Jetson worker. The save's cap is stretched to
# STRETCHED_QBIT_WAIT so one cap shared by its two file-list looks (STRETCHED + ANSWER_WAIT + SLACK_MS = 4.0 s) and a cap
# per look (the original "~2 x SLOW" bug: 2 x STRETCHED = 5.0 s or more) are a whole second apart.
STRETCHED_QBIT_WAIT = 2.5
SLACK_MS = 1000
# The last-seen stamp is bookkeeping: whatever SEEN_ANSWER_WAIT is, a held commit may cost a request at most this long
# (today 0.4 s; raised to 10 s, the bound fails).
SEEN_BUDGET_MS = 2500


def test_a_members_save_and_playback_info_hold_their_caps_while_qbittorrents_file_lists_are_slow(
    slow_files, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The family's film (a folder download still coming): the access check asked qBittorrent for the folder's file
    list twice (``finished_files``, ``_owning``), each unbounded. Before: the save took ~2 x SLOW, playback-info too.
    Proven structurally: qBittorrent's file list answers only when ``held`` is set, so both requests answering while
    ``world["answered"] == 0`` proves both respected their caps without relying on wall-clock float bounds."""
    from app.routers import media

    pack, world = slow_files
    rowan, episode = pack["rowan"], pack["ids"][1]
    assert rowan.put(f"/api/playback/{episode}", json={"position": 60, "duration": 3600}).status_code == 204
    world["held"] = threading.Event()
    before_asks, before_answered = world["asks"], world["answered"]
    monkeypatch.setattr(media, "QBIT_WAIT_SECONDS", STRETCHED_QBIT_WAIT)
    try:
        world["moved"]()
        saved, took_ms = _timed_ms(lambda: rowan.put(f"/api/playback/{episode}", json={"position": 65, "duration": 3600}))
        assert saved.status_code == 204, saved.text
        assert world["asks"] > before_asks and world["answered"] == before_answered, world
        # One cap for both file-list looks plus the save's own ANSWER_WAIT; a cap per look takes 2 x STRETCHED_QBIT_WAIT.
        save_budget_ms = int((STRETCHED_QBIT_WAIT + saves.ANSWER_WAIT) * 1000) + SLACK_MS
        assert took_ms < save_budget_ms, (took_ms, save_budget_ms)
        assert rowan.get(f"/api/playback/{episode}").json()["position"] == 65  # the hand-off reads it at once
        info = rowan.get(f"/api/media/{episode}/playback-info")
        assert info.status_code == 200, info.text
        assert world["asks"] > before_asks and world["answered"] == before_answered, world
    finally:
        world["held"].set()
    assert wait_until(lambda: world["answered"] == world["asks"]), world


def test_a_slow_file_list_never_opens_another_accounts_download(slow_files) -> None:
    """PT-13 under the bound: past it the check decides by qBittorrent's last answer (PT-75's stall rule), so the episode
    still coming stays shut to member S, and the episode complete in the pack (seen finished once) stays open."""
    from tests.test_accounts import create, member

    pack, world = slow_files
    ids = pack["ids"]
    create(pack["admin"], "sister")
    sister = member(pack["admin"], "sister")
    assert sister.get(f"/api/media/{ids[0]}").status_code == 200  # answered: complete in the pack
    assert sister.get(f"/api/media/{ids[1]}").status_code == 404
    world["held"] = threading.Event()
    before_asks, before_answered = world["asks"], world["answered"]
    try:
        world["moved"]()
        # day-23 review (SHOULD-4): a shut file's late file list gets the rest of PLAYBACK_QBIT_WAIT (was QBIT_WAIT_SECONDS)
        shut = sister.get(f"/api/media/{ids[1]}")
        assert shut.status_code == 404 and world["asks"] > before_asks and world["answered"] == before_answered, world
        opened = sister.get(f"/api/media/{ids[0]}")
        assert opened.status_code == 200 and world["answered"] == before_answered, world
    finally:
        world["held"].set()
    assert wait_until(lambda: world["answered"] == world["asks"]), world


def test_the_look_that_outlived_the_check_still_lands_for_the_next_request(slow_files) -> None:
    """The check's looks go on past its bound (qBittorrent's shared reads, the file memories), so once qBittorrent
    answers, the next request is answered from them without asking again.

    Day 30 (CI 4069, 0.913 s against a 0.8 s bound at load 7.1): proven by order, not by the clock. qBittorrent's file
    list answers only when the test lets it, so the first answer coming back while a look is still out IS the bound
    (an unbounded check would wait for the look). Then the looks land, and the next request asks nothing."""
    pack, world = slow_files
    rowan, episode = pack["rowan"], pack["ids"][1]
    world["held"] = threading.Event()
    world["moved"]()
    first = rowan.get(f"/api/media/{episode}")
    assert first.status_code == 200
    assert world["asks"] >= 1 and world["answered"] == 0, world  # answered past its bound, the look still out
    world["held"].set()  # qBittorrent answers now
    assert wait_until(lambda: world["answered"] >= 2 and world["answered"] == world["asks"]), world  # both looks
    asks = world["asks"]
    item = rowan.get(f"/api/media/{episode}")
    assert item.status_code == 200
    assert world["asks"] == asks  # answered from what the earlier looks found


@pytest.fixture
def held_commit(monkeypatch: pytest.MonkeyPatch):
    """Every COMMIT while ``hold["on"]`` is set waits until ``hold["on"]`` is cleared, holding the write lock: the
    kernel holding the WAL ``write()`` of a commit in a root-disk stall (docs/STREAMING.md "Day 22: server")."""
    hold: dict[str, Any] = {"on": _Hold(), "entered": threading.Event(), "finished": threading.Event(), "commits": 0}
    real = db_module._Connection.execute

    def execute(self: Any, sql: str, parameters: Any = (), /) -> Any:  # _Connection.execute's signature
        if sql == "COMMIT" and hold["on"].is_set():
            hold["commits"] += 1
            hold["entered"].set()
            hold["on"].wait_clear()
            try:
                return real(self, sql, parameters)
            finally:
                hold["finished"].set()
        return real(self, sql, parameters)

    monkeypatch.setattr(db_module._Connection, "execute", execute)
    yield hold
    hold["on"].clear()


def _stale(state: Any, username: str = "admin") -> None:
    """The session's last-seen stamps an hour old: its next request writes them (once a minute at most)."""
    old = time.time() - 3600
    with state.db.connect() as conn:
        conn.execute("UPDATE sessions SET last_seen_at = ? WHERE username = ?", (old, username))
        conn.execute("UPDATE account_activity SET last_seen_at = ? WHERE username = ?", (old, username))


def _seen(state: Any, username: str = "admin") -> float:
    with state.db.connect() as conn:
        return float(conn.execute("SELECT last_seen_at FROM account_activity WHERE username = ?",
                                  (username,)).fetchone()[0])


def test_a_last_seen_commit_the_disk_holds_doesnt_hold_the_request(authed: TestClient, held_commit) -> None:
    """Before: the request waited the whole hold (the 250 ms busy timeout covers only the wait for the lock)."""
    state = authed.app.state.cs
    _stale(state)
    held_commit["on"].set()
    try:
        answer, took_ms = _timed_ms(lambda: authed.get("/api/system/release"))
        assert answer.status_code == 200
        assert held_commit["entered"].is_set() and not held_commit["finished"].is_set(), \
            "request must answer while the held COMMIT is still blocked"
        assert took_ms < SEEN_BUDGET_MS, took_ms  # SEEN_ANSWER_WAIT (0.4 s) with slack; a 10 s wait fails
        again, again_ms = _timed_ms(lambda: authed.get("/api/system/release"))  # the same session while that write is held
        assert again.status_code == 200 and not held_commit["finished"].is_set(), \
            "second request must answer immediately without waiting on or duplicating the held write"
        assert again_ms < SEEN_BUDGET_MS, again_ms
        assert held_commit["commits"] == 1
    finally:
        held_commit["on"].clear()
    assert held_commit["finished"].wait(10.0), "the held COMMIT never finished once released"
    assert _seen(state) > time.time() - 600  # the stamp landed once the disk let it


def test_a_quick_last_seen_write_is_written_before_the_answer(authed: TestClient,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """With no stall the stamp is written before the request answers, as before. The request waits for the write
    itself: under CI load a write can take longer than SEEN_ANSWER_WAIT, and the bound is the held-commit test's
    (Bugfinder #178)."""
    monkeypatch.setattr(security, "SEEN_ANSWER_WAIT", PATIENT)
    state = authed.app.state.cs
    _stale(state)
    assert authed.get("/api/system/release").status_code == 200
    assert _seen(state) > time.time() - 60


# ----- promise 5: a save answered inside a disk stall survives a restart inside it (the family-promise gate)


@pytest.fixture
def held_saves(monkeypatch: pytest.MonkeyPatch):
    """Every resume point's write waits while ``hold`` is set: the kit's stall shim holding ``write()`` on /data."""
    from app.routers import playback

    hold = _Hold()
    real = playback._write_point

    def held(conn: Any, params: tuple[Any, ...]) -> None:  # _write_point's signature
        if hold.is_set():
            hold.wait_clear()
        real(conn, params)

    monkeypatch.setattr(playback, "_write_point", held)
    monkeypatch.setattr(saves, "EXIT_FLUSH", 0.2)  # the restart comes long before the stall ends
    yield hold
    hold.clear()


def _journal(client: TestClient) -> Any:
    from app.routers import playback

    return playback._saves(client.app.state.cs).journal


def _emptied(journal: Any, wait: float = 2.0) -> None:
    """Day-23 review (SHOULD-3): the journal is emptied on its own thread, just after the points it held are written."""
    assert wait_until(lambda: journal.stat().st_size == 0, wait)
    assert journal.stat().st_size == 0


def test_a_save_answered_in_a_stall_survives_a_restart_inside_it(make_client, settings, held_saves) -> None:
    """The gate's restart-in-stall (6.7-7.3 s lost on 6b797db): the pause's save answered 204 inside the stall, and the
    restart came while the disk still held it; the restarted server read back the point before it. Now the point is in
    the journal before the answer, and the restarted server reads it back at once and writes it once the disk lets it."""
    from tests.conftest import login
    from tests.test_d22_server import _stored, _video

    first = make_client(settings)
    login(first)
    path, mid = _video(first)
    assert first.put(path, json={"position": 29.26, "duration": 3600}).status_code == 204
    held_saves.set()
    answer = first.put(path, json={"position": 36.58, "duration": 3600})
    assert answer.status_code == 204 and held_saves.is_set()
    first.__exit__(None, None, None)  # the deploy's restart, the disk still stalled
    again = make_client(settings)
    login(again)
    assert again.get(path).json()["position"] == 36.58  # was 29.26
    assert _stored(again, mid)["position"] == 29.26  # not written yet: the stall goes on
    held_saves.clear()
    assert again.app.state.cs._saves.settle(("admin", mid), 5)
    assert _stored(again, mid)["position"] == 36.58
    _emptied(_journal(again))  # emptied once nothing waits
    third = make_client(settings)  # and the same after another restart
    login(third)
    assert third.get(path).json()["position"] == 36.58


def test_the_journal_is_empty_once_its_points_are_written(authed: TestClient) -> None:
    from tests.test_d22_server import _video

    path, _mid = _video(authed)
    for position in (10, 15):
        assert authed.put(path, json={"position": position, "duration": 3600}).status_code == 204
    journal = _journal(authed)
    _emptied(journal)
    assert (journal.stat().st_mode & 0o777) == saves.JOURNAL_MODE


def test_a_replay_takes_the_newest_point_per_file_and_skips_a_line_cut_short(authed: TestClient) -> None:
    import json

    from app.routers import playback
    from tests.test_d22_server import _stored, _video

    path, mid = _video(authed)
    state = authed.app.state.cs

    def line(position: float, at: float) -> str:
        params = ["admin", mid, position, 3600, at, 0, None, "admin", 1, "admin"]
        return json.dumps({"key": ["admin", mid], "position": position, "duration": 3600, "updated_at": at,
                           "params": params})

    now = time.time()
    journal = _journal(authed)
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text("\n".join([line(50, now - 2), line(70, now - 1), line(60, now - 3)]) + "\n" + line(99, now)[:40])
    assert playback.replay_saves(state) == 1
    assert state._saves.settle(("admin", mid), 5)
    assert _stored(authed, mid)["position"] == 70
    assert authed.get(path).json()["position"] == 70
    _emptied(journal)


def test_a_save_that_cant_be_journaled_waits_for_its_write(authed: TestClient, held_saves) -> None:
    """No early 204 for a point a restart could lose: without the journal, the save waits for its write (as before day
    22: up to SAVE_WAIT_MS, then the 503 that makes the player resend)."""
    from tests.test_d22_server import _stored, _video

    path, mid = _video(authed)
    _journal(authed)
    writer = authed.app.state.cs._saves
    writer.journal.parent.mkdir(parents=True, exist_ok=True)
    blocker = writer.journal.parent / "not-a-folder"
    blocker.write_text("")
    writer.journal = blocker / saves.JOURNAL_NAME  # its folder can't be made: every append fails
    held_saves.set()
    done = threading.Event()
    result: list[Any] = []

    def do_put() -> None:
        result.append(authed.put(path, json={"position": 300, "duration": 3600}))
        done.set()

    t = threading.Thread(target=do_put, daemon=True)
    t.start()
    try:
        # Past saves.ANSWER_WAIT (0.5 s): without a journal, the save must still wait for its DB write.
        assert not done.wait(1.0), "answered early without a journal"
    finally:
        held_saves.clear()
    assert done.wait(10.0), "save never completed after stall ended"
    assert result[0].status_code == 204
    assert _stored(authed, mid)["position"] == 300
