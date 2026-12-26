"""Bugfinder #40 (docs/STREAMING.md "December 23: a clock step back"): a resume point stamped before the host clock
stepped back is stamped later than now, and newest-wins (D10-2) kept it over every save after the step until the clock
caught up (an hour after a 1 h step: GET, the row and Continue watching all stayed on the old place). A stamp later
than now has no rank; D10-2 holds as before on a sane clock and again from the first save after a step."""

from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import saves
from app.routers import playback
from tests.test_d22_server import _video
from tests.test_d23_server import _emptied, _journal, held_saves  # noqa: F401 - fixture

HOUR = 3600.0


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The saves' wall clock (playback's and the save writer's), ``offset[0]`` seconds ahead of the real one: set it
    to HOUR, save, then 0 for an NTP/VM step back of an hour."""
    offset = [0.0]

    class Clock:
        def __getattr__(self, name: str) -> Any:
            return getattr(time, name)

        @staticmethod
        def time() -> float:
            return time.time() + offset[0]

    monkeypatch.setattr(playback, "time", Clock())
    monkeypatch.setattr(saves, "time", Clock())
    return offset


def _row(client: TestClient, mid: int) -> tuple[float, float]:
    with client.app.state.cs.db.connect() as conn:
        row = conn.execute("SELECT position, updated_at FROM user_playback WHERE media_id=?", (mid,)).fetchone()
    return float(row[0]), float(row[1])


def _card(client: TestClient, mid: int) -> float | None:
    cards = [c for c in client.get("/api/playback").json() if int(c["media"]["id"]) == mid]
    return cards[0]["position"] if cards else None


def _put(client: TestClient, path: str, position: float, **extra: Any) -> None:
    assert client.put(path, json={"position": position, "duration": 3600, **extra}).status_code == 204


def _settle(client: TestClient, mid: int) -> None:
    assert client.app.state.cs._saves.settle(("admin", mid), 5)


def test_the_newest_save_wins_after_a_clock_step_back(authed: TestClient, clock: list[float]) -> None:
    path, mid = _video(authed)
    clock[0] = HOUR
    _put(authed, path, 1000)
    _settle(authed, mid)
    clock[0] = 0.0  # the step back: the kept 1000 is stamped an hour from now
    for position in (1100, 1200, 1300):
        _put(authed, path, position)
        _settle(authed, mid)
    assert authed.get(path).json()["position"] == 1300  # was 1000
    position, stamped = _row(authed, mid)
    assert position == 1300 and stamped <= time.time()  # was (1000, now + 3599 s)
    assert _card(authed, mid) == 1300  # was 1000


def test_the_newest_save_wins_after_a_clock_step_back_across_a_restart(make_client, settings, held_saves,  # noqa: F811
                                                                       clock: list[float]) -> None:
    """The step lands while the disk holds the writes: the future point and the later ones are all in the journal, and
    the restarted server replays the newest."""
    from tests.conftest import login

    first = make_client(settings)
    login(first)
    path, mid = _video(first)
    held_saves.set()
    clock[0] = HOUR
    _put(first, path, 1000)
    clock[0] = 0.0
    for position in (1100, 1200, 1300):
        _put(first, path, position)
    assert first.get(path).json()["position"] == 1300  # was 1000: the later saves were dropped as older
    first.__exit__(None, None, None)  # a restart, the disk still stalled
    again = make_client(settings)
    login(again)
    assert again.get(path).json()["position"] == 1300  # was 1000
    held_saves.clear()
    _settle(again, mid)
    # The first server's writer was holding the 1000 stamped before the step; it writes after the release, in either
    # order with the restarted server's 1300 (was 1000 about one run in three: a stamp later than now replaced 1300)
    _settle(first, mid)
    assert _row(again, mid)[0] == 1300
    assert _card(again, mid) == 1300
    _emptied(_journal(again))


def test_a_save_held_by_the_disk_survives_a_small_step_back(authed: TestClient, held_saves,  # noqa: F811
                                                             clock: list[float]) -> None:
    """The desk's probe A: the app's last save (1100, as it closes) waits for a stalled disk, and NTP steps back 2 s,
    less than the save interval, before it lands. It is the newest save and stays the place (was 1000: stamped later
    than now, it lost its rank to the 1000 saved one interval earlier)."""
    path, mid = _video(authed)
    _put(authed, path, 1000)
    _settle(authed, mid)
    time.sleep(4.0)  # one save interval
    held_saves.set()
    _put(authed, path, 1100)
    clock[0] = -2.0
    assert authed.get(path).json()["position"] == 1100  # was 1000
    held_saves.clear()
    _settle(authed, mid)
    assert _row(authed, mid)[0] == 1100  # was 1000
    assert _card(authed, mid) == 1100


def test_a_save_held_by_the_disk_survives_a_small_step_back_and_a_restart(make_client, settings,
                                                                          held_saves,  # noqa: F811
                                                                          clock: list[float]) -> None:
    """Probe A with a restart before the write: the journal's line keeps when it was stamped, so the restarted server
    measures the same step and replays 1100 over the 1000 saved before it."""
    from tests.conftest import login

    first = make_client(settings)
    login(first)
    path, mid = _video(first)
    _put(first, path, 1000)
    _settle(first, mid)
    time.sleep(2.0)
    held_saves.set()
    _put(first, path, 1100)
    clock[0] = -1.5
    first.__exit__(None, None, None)  # a restart, the disk still stalled
    again = make_client(settings)
    login(again)
    assert again.get(path).json()["position"] == 1100  # was 1000
    held_saves.clear()
    _settle(again, mid)
    _settle(first, mid)
    assert _row(again, mid)[0] == 1100  # was 1000
    assert _card(again, mid) == 1100
    _emptied(_journal(again))


def test_a_held_save_beats_a_row_saved_less_than_the_step_before_it(authed: TestClient, held_saves,  # noqa: F811
                                                                     clock: list[float]) -> None:
    """R2: the step back (2 s) is longer than the time between the saves (1 s), and the disk holds 1100 until 1000's
    stamp is no longer later than now: 1100, the step taken off, is stamped before 1000 as stamped. Both on today's
    clock (each one's measured step taken off, the row's from its ``clock_offset``), 1100 is the newer and lands."""
    path, mid = _video(authed)
    _put(authed, path, 1000)
    _settle(authed, mid)
    time.sleep(1.0)
    held_saves.set()
    _put(authed, path, 1100)
    clock[0] = -2.0
    time.sleep(1.5)  # the stall outlasts the step: 1000 is now stamped in the past, 1100 still later than now
    held_saves.clear()
    _settle(authed, mid)
    assert _row(authed, mid)[0] == 1100  # was 1000
    assert authed.get(path).json()["position"] == 1100
    assert _card(authed, mid) == 1100


def test_a_step_back_between_held_saves_keeps_the_newest(authed: TestClient, held_saves,  # noqa: F811
                                                          clock: list[float]) -> None:
    """The desk's probe B: a step back between two saves held by the disk; the later one is the place."""
    path, mid = _video(authed)
    _put(authed, path, 100)
    _settle(authed, mid)
    held_saves.set()
    _put(authed, path, 130)
    clock[0] = -1.5
    _put(authed, path, 140)
    assert authed.get(path).json()["position"] == 140
    held_saves.clear()
    _settle(authed, mid)
    assert _row(authed, mid)[0] == 140


def _write_direct(client: TestClient, mid: int, position: float, updated_at: float) -> None:
    """The save writer's statement for the administrator, as a point queued earlier reaches it."""
    with client.app.state.cs.db.connect() as conn:
        playback._write_point(conn, ("admin", mid, position, 3600.0, updated_at, 0, "", "admin", 1, "admin", 0))


def test_a_point_queued_before_a_step_never_replaces_a_later_save(authed: TestClient, clock: list[float]) -> None:
    """The write side of the restart race: a point stamped before the step, written after a save stamped by the
    stepped clock, loses to it; onto Hide's 0 placeholder it is still a point."""
    path, mid = _video(authed)
    _put(authed, path, 1300)
    _settle(authed, mid)
    _write_direct(authed, mid, 1000, time.time() + HOUR)
    assert _row(authed, mid)[0] == 1300  # was 1000
    assert authed.get(path).json()["position"] == 1300
    assert _card(authed, mid) == 1300
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE user_playback SET position=0, duration=0, updated_at=0, hidden=1 WHERE media_id=?",
                     (mid,))
    _write_direct(authed, mid, 1000, time.time() + HOUR)
    assert _row(authed, mid)[0] == 1000


def test_a_waiting_point_stamped_before_a_step_never_hides_a_later_row(authed: TestClient, held_saves,  # noqa: F811
                                                                        clock: list[float]) -> None:
    """The read side of the restart race: while the disk holds a point stamped before the step, a later point written
    to the row by another server (the restarted one) is the place GET answers, and the held point never lands on it."""
    path, mid = _video(authed)
    _put(authed, path, 1200)
    _settle(authed, mid)
    held_saves.set()
    clock[0] = HOUR
    _put(authed, path, 1000)
    clock[0] = 0.0
    with authed.app.state.cs.db.connect() as conn:  # the other server's write, stamped by the stepped clock
        conn.execute("UPDATE user_playback SET position = 1300, updated_at = ? WHERE media_id = ?", (time.time(), mid))
    assert authed.get(path).json()["position"] == 1300  # was 1000
    held_saves.clear()
    _settle(authed, mid)
    assert _row(authed, mid)[0] == 1300
    assert _card(authed, mid) == 1300


def test_an_older_stamp_still_loses_on_a_sane_clock(authed: TestClient, clock: list[float]) -> None:
    """D10-2 unchanged: a late retry stamped before the saved point changes nothing."""
    path, mid = _video(authed)
    now = time.time()
    _put(authed, path, 1000, observed_at=now)
    _settle(authed, mid)
    _put(authed, path, 900, observed_at=now - 5)
    _settle(authed, mid)
    assert authed.get(path).json()["position"] == 1000
    assert _row(authed, mid)[0] == 1000
    assert _card(authed, mid) == 1000


def test_after_a_step_an_older_stamp_loses_again(authed: TestClient, clock: list[float]) -> None:
    """Only the future stamp loses its rank: the first save after the step restamps the row, and a late retry stamped
    before that save loses to it as D10-2 says."""
    path, mid = _video(authed)
    clock[0] = HOUR
    _put(authed, path, 1000)
    _settle(authed, mid)
    clock[0] = 0.0
    now = time.time()
    _put(authed, path, 1100, observed_at=now)
    _settle(authed, mid)
    _put(authed, path, 1050, observed_at=now - 2)
    _settle(authed, mid)
    assert authed.get(path).json()["position"] == 1100  # was 1000
    assert _row(authed, mid)[0] == 1100
    assert _card(authed, mid) == 1100


def test_a_short_play_after_a_step_keeps_the_place(authed: TestClient, clock: list[float]) -> None:
    """Day 30's rule (a short play keeps a place on the Continue watching line further on) treats a kept point stamped
    later than now as saved long ago; the upsert no longer drops the short play by accident, so the rule must. R2: a
    point whose clock offset places it (``saves.on_today``) is ranked by when it was really saved; this one was saved
    before a reboot (the monotonic clock started again since, so the offset can't measure the step)."""
    path, mid = _video(authed)
    clock[0] = HOUR
    _put(authed, path, 1000)
    _settle(authed, mid)
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE user_playback SET clock_offset = clock_offset - 86400 WHERE media_id=?", (mid,))
    clock[0] = 0.0
    _put(authed, path, 20)
    _settle(authed, mid)
    assert authed.get(path).json()["position"] == 1000
    assert _row(authed, mid)[0] == 1000


def test_finds_track_lands_over_a_pick_stamped_before_a_step(authed: TestClient, clock: list[float]) -> None:
    """user_tracks has the same newest-wins stamp: a pick made before Find began holds Find's track out only when it
    was stamped later than Find's start, which a step back made true of every earlier pick for an hour."""
    _path, mid = _video(authed)
    db = authed.app.state.cs.db
    clock[0] = HOUR
    playback.keep_tracks(db, "admin", mid, None, '"off"', owner=(True, 0))
    clock[0] = 0.0
    began = playback.time.time()  # Find's start, after the pick
    playback.keep_tracks(db, "admin", mid, None, '{"id": "fen"}', owner=(True, 0), before=began)
    with db.connect() as conn:
        subtitle = conn.execute("SELECT subtitle FROM user_tracks WHERE media_id=?", (mid,)).fetchone()[0]
    assert subtitle == '{"id": "fen"}'  # was "off"
    # A pick after Find began still wins over it, as before
    playback.keep_tracks(db, "admin", mid, None, '"off"', owner=(True, 0))
    playback.keep_tracks(db, "admin", mid, None, '{"id": "fen"}', owner=(True, 0), before=began)
    with db.connect() as conn:
        subtitle = conn.execute("SELECT subtitle FROM user_tracks WHERE media_id=?", (mid,)).fetchone()[0]
    assert subtitle == '"off"'


def test_a_set_aside_copys_newer_point_moves_over_one_stamped_before_a_step(authed: TestClient, media_root) -> None:
    """The caretaker's dedupe moves each point on a copy set aside to the copy kept, the newer winning: a kept copy's
    point stamped later than now no longer beats the newer one."""
    from app import caretaker

    (media_root / "Films" / "Copy").mkdir()
    (media_root / "Films" / "Copy" / "Copy.mp4").write_bytes(bytes(range(255, -1, -1)) * 40)
    authed.app.state.cs.indexer.scan()
    kept, aside = (int(i["id"]) for i in authed.get("/api/media?kind=video").json()["items"][:2])
    db = authed.app.state.cs.db
    now = time.time()
    with db.connect() as conn:
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES ('admin', ?, 1000, 3600, ?), ('admin', ?, 1300, 3600, ?)", (kept, now + HOUR, aside, now))
    caretaker._move_progress(db, aside, kept)
    assert _row(authed, kept)[0] == 1300  # was 1000
    # And on a sane clock the newer still wins either way
    with db.connect() as conn:
        conn.execute("UPDATE user_playback SET position = 900, updated_at = ? WHERE media_id = ?", (now - 10, aside))
    caretaker._move_progress(db, aside, kept)
    assert _row(authed, kept)[0] == 1300


def test_a_set_aside_copys_point_later_than_now_replaces_hides_placeholder(authed: TestClient, media_root) -> None:
    """R2 NIT 2: the caretaker's move and a save agree: a point stamped later than now has no rank against a row
    stamped since, but it does replace Hide's 0 placeholder, in both."""
    from app import caretaker

    (media_root / "Films" / "Copy").mkdir()
    (media_root / "Films" / "Copy" / "Copy.mp4").write_bytes(bytes(range(255, -1, -1)) * 40)
    authed.app.state.cs.indexer.scan()
    kept, aside = (int(i["id"]) for i in authed.get("/api/media?kind=video").json()["items"][:2])
    db = authed.app.state.cs.db
    later = time.time() + HOUR
    with db.connect() as conn:
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at, hidden) "
                     "VALUES ('admin', ?, 0, 0, 0, 1), ('admin', ?, 1300, 3600, ?, 0)", (kept, aside, later))
    caretaker._move_progress(db, aside, kept)
    assert _row(authed, kept)[0] == 1300  # was 0: ranked -1, below Hide's 0
    # The save writer agrees
    with db.connect() as conn:
        conn.execute("UPDATE user_playback SET position = 0, duration = 0, updated_at = 0 WHERE media_id = ?", (kept,))
    _write_direct(authed, kept, 1400, later)
    assert _row(authed, kept)[0] == 1400
