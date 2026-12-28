"""Bugfinder #102: a short database lock doesn't throw away a whole caretaker pass.

Production 2026-12-24T21:44:05Z: a playback save held the write lock 9.4 s; the caretaker's presence note
(``note`` -> ``set_setting``) waited the 5 s busy timeout, raised "database is locked", and the whole tick stopped
before Undo/moves (settle), the purge and the night's passes, which waited a full TICK (300 s) for the next look.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from app import caretaker, health
from app import db as dbmod
from tests.test_d31_caretaker import (
    ARRIVAL,
    HOUR,
    add_file,
    looked,
    make_state,
    probes,
    ungated,  # noqa: F401 - its autouse fixture: the passes act at once
)

REAL_NOTE = caretaker.note


def _note_under_a_held_lock(monkeypatch: pytest.MonkeyPatch, state: Any) -> list[str]:
    """Another connection holds the write lock (BEGIN IMMEDIATE, as a long playback save does) for as long as the
    caretaker's presence note runs; it lets go right after."""
    real, met = caretaker.note, []

    def held(db: Any, present: bool, now: float | None = None) -> None:
        other = sqlite3.connect(state.db.path, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        try:
            real(db, present, now)
        except sqlite3.OperationalError as exc:
            met.append(str(exc))
            raise
        finally:
            other.execute("ROLLBACK")
            other.close()

    monkeypatch.setattr(caretaker, "note", held)
    return met


def test_a_locked_presence_note_does_not_stop_the_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_MS", 200)
    state = make_state(tmp_path)
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    small = add_file(state, "Arrival.2016.720p.mkv", 1000)
    probes(monkeypatch, ARRIVAL)
    caretaker.save(state.db, "en", {"quiet": {"start": 2, "hours": 4}, "auto_fix": False})
    looked(state)
    monkeypatch.setattr(health, "busy", lambda s: None)
    met = _note_under_a_held_lock(monkeypatch, state)
    day = int(time.time() // 86400 * 86400)
    # On the old code the tick raises here and the night's pass never runs.
    assert asyncio.run(caretaker.Caretaker(state).tick(day + 3 * HOUR)) == 1
    assert met and "locked" in met[0]  # the lock was really met
    assert not small["path"].exists()  # the rest of the pass went on: the extra copy was set aside


def test_someone_seen_while_the_note_was_locked_is_noted_with_the_next_sample(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_MS", 200)
    state = make_state(tmp_path)
    keeper = caretaker.Caretaker(state)
    noon = int(time.time() // 86400 * 86400) + 12 * HOUR
    monkeypatch.setattr(health, "busy", lambda s: "someone is watching")
    met = _note_under_a_held_lock(monkeypatch, state)
    assert asyncio.run(keeper.tick(noon)) == 0 and met  # on the old code: raises "database is locked"
    monkeypatch.setattr(caretaker, "note", REAL_NOTE)  # the lock is gone
    monkeypatch.setattr(health, "busy", lambda s: None)
    assert asyncio.run(keeper.tick(noon + 300)) == 0
    assert caretaker._quiet_state(state.db)["present"] is True


def test_a_pass_a_busy_database_stopped_looks_again_soon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A lock met elsewhere in the pass: the loop looks again after LOCKED_RETRY, not a whole TICK; other errors keep
    the usual TICK."""
    state = make_state(tmp_path)
    keeper = caretaker.Caretaker(state)
    errors = iter([sqlite3.OperationalError("database is locked"), sqlite3.OperationalError("disk I/O error"), None])

    async def tick(now: float | None = None) -> int:
        exc = next(errors)
        if exc:
            raise exc
        return 0

    pauses: list[float] = []

    class Stop(BaseException):
        pass

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)
        if len(pauses) == 4:
            raise Stop

    monkeypatch.setattr(keeper, "tick", tick)
    monkeypatch.setattr(caretaker.asyncio, "sleep", sleep)
    with pytest.raises(Stop):
        asyncio.run(keeper.run_forever())
    assert pauses[0] == caretaker.STARTUP_DELAY and pauses[2:] == [caretaker.TICK, caretaker.TICK]
    assert pauses[1] <= 60  # locked: looks again within a minute (the old code waited TICK, 300 s)


def _run_passes(monkeypatch: pytest.MonkeyPatch, keeper: Any, outcomes: list[Exception | None]) -> list[float]:
    """run_forever over these tick outcomes (an exception raised, or None for a pass that got through); the pauses
    it slept after each, the startup delay left out."""
    left = iter(outcomes)

    async def tick(now: float | None = None) -> int:
        exc = next(left)
        if exc:
            raise exc
        return 0

    pauses: list[float] = []

    class Stop(BaseException):
        pass

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)
        if len(pauses) == len(outcomes) + 1:
            raise Stop

    monkeypatch.setattr(keeper, "tick", tick)
    monkeypatch.setattr(caretaker.asyncio, "sleep", sleep)
    with pytest.raises(Stop):
        asyncio.run(keeper.run_forever())
    return pauses[1:]


def test_a_lock_that_never_clears_goes_back_to_tick_with_an_error(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """R1: a stuck lock isn't retried every 30 s for ever under a WARNING static-dev health never sees; from the
    third locked pass in a row the loop waits TICK and logs one ERROR a pass."""
    keeper = caretaker.Caretaker(make_state(tmp_path))
    lock = sqlite3.OperationalError("database is locked")
    with caplog.at_level("WARNING", logger=caretaker.log.name):
        pauses = _run_passes(monkeypatch, keeper, [lock] * 5)
    retry, tick = caretaker.LOCKED_RETRY, caretaker.TICK
    assert pauses == [retry, retry, tick, tick, tick]
    levels = [r.levelname for r in caplog.records if "database" in r.getMessage()]
    assert levels == ["WARNING", "WARNING", "ERROR", "ERROR", "ERROR"]


def test_a_pass_that_gets_through_resets_the_locked_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    keeper = caretaker.Caretaker(make_state(tmp_path))
    lock = sqlite3.OperationalError("database is locked")
    pauses = _run_passes(monkeypatch, keeper, [lock, lock, None, lock, lock, lock])
    retry, tick = caretaker.LOCKED_RETRY, caretaker.TICK
    # after the pass that got through, two more short looks before TICK again
    assert pauses == [retry, retry, tick, retry, retry, tick]
