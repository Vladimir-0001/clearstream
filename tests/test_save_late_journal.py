"""CI 3850 (docs/notes/saves/late-journal.md): a save's journal line that lands after ANSWER_WAIT answers the save.

Before, ``journaled`` was read once, at ANSWER_WAIT: a line 0.1 s late sent the save to wait the whole SAVE_WAIT_MS
(20 s) for a database the disk still held, then 503, although its point was queued and in the journal by then. Each
test here holds the journal's writes until the save has passed ANSWER_WAIT (its append job is marked ``late``), so the
late path is certain on any host, then lets the line land (or fail). No answer is timed: the order is the check.
"""

from __future__ import annotations

import errno
import os
import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import saves
from app.routers import playback
from tests.helpers import PATIENT, wait_until
from tests.test_d22_server import _hold_write_lock_until, _stored, _video


@pytest.fixture
def journal_gate(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Writes to the journal wait until ``open`` is set, then fail with ENOSPC if ``fail`` is set; ``jobs``: every
    append job begun, in order (``Saves._start_append``'s ``done``, ``ok``, ``late``)."""
    gate: dict[str, Any] = {"open": threading.Event(), "fail": False, "jobs": []}
    gate["open"].set()
    real_write = os.write

    def write(fd: int, data: bytes, /) -> int:  # os.write's signature
        try:
            target = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            target = ""
        if target.endswith(saves.JOURNAL_NAME):
            gate["open"].wait(PATIENT)
            if gate["fail"]:
                raise OSError(errno.ENOSPC, "No space left on device")
        return real_write(fd, data)

    real_start = saves.Saves._start_append

    def start(self: saves.Saves, record: dict[str, Any]) -> dict[str, Any]:
        job = real_start(self, record)
        gate["jobs"].append(job)
        return job

    monkeypatch.setattr(os, "write", write)
    monkeypatch.setattr(saves.Saves, "_start_append", start)
    yield gate
    gate["open"].set()


def _land_once_late(gate: dict[str, Any], n: int, *, fail: bool = False) -> threading.Thread:
    """Once append job ``n`` (1-based) is marked late (its save went on without it), its line lands, or fails."""

    def run() -> None:
        wait_until(lambda: len(gate["jobs"]) >= n and gate["jobs"][n - 1]["late"])
        gate["fail"] = fail
        gate["open"].set()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def _late_save(authed: TestClient, gate: dict[str, Any], path: str, position: float, *, fail: bool = False) -> Any:
    """One save whose journal line lands (or fails) only after the save passed ANSWER_WAIT."""
    gate["open"].clear()
    lander = _land_once_late(gate, len(gate["jobs"]) + 1, fail=fail)
    answer = authed.put(path, json={"position": position, "duration": 3600})
    lander.join(5)
    assert gate["jobs"][-1]["late"], "the late path: the line was held past ANSWER_WAIT"
    return answer


def test_a_save_whose_journal_line_lands_late_answers_when_it_lands(authed: TestClient, journal_gate: Any) -> None:
    """Before: 503 after SAVE_WAIT_MS (CI 3850's 22.5 s), with the point queued and journaled meanwhile."""
    path, mid = _video(authed)
    assert authed.put(path, json={"position": 100, "duration": 3600}).status_code == 204
    release = threading.Event()
    holder = _hold_write_lock_until(authed, release)
    try:
        answer = _late_save(authed, journal_gate, path, 110)
        assert answer.status_code == 204, answer.text
        assert holder.is_alive(), "answered while the database still held the write: by the late line, not the write"
        assert authed.get(path).json()["position"] == 110  # another screen reads the newest point meanwhile
        assert _stored(authed, mid)["position"] == 100
    finally:
        release.set()
    holder.join(5)
    assert authed.app.state.cs._saves.settle(("admin", mid), 5)
    assert _stored(authed, mid)["position"] == 110


def test_a_late_journal_append_that_fails_still_answers_503_and_its_point_still_lands(
        authed: TestClient, journal_gate: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The 503 stays for a journal that really failed: a restart could lose that point, so the player keeps it and
    resends. The point is still queued, and lands once the disk lets it."""
    monkeypatch.setattr(playback, "SAVE_WAIT_MS", 1500)  # the wait for the database, shortened; its rule unchanged
    path, mid = _video(authed)
    assert authed.put(path, json={"position": 100, "duration": 3600}).status_code == 204
    release = threading.Event()
    holder = _hold_write_lock_until(authed, release)
    try:
        answer = _late_save(authed, journal_gate, path, 110, fail=True)
        assert answer.status_code == 503, answer.text
        assert answer.json()["reason"] == "disk" and answer.headers["Retry-After"]
        assert holder.is_alive(), "the 503 came from the held database, not from its release"
        assert not journal_gate["jobs"][-1]["ok"], "the late line failed"
    finally:
        release.set()
    holder.join(5)
    assert authed.app.state.cs._saves.settle(("admin", mid), 5)
    assert _stored(authed, mid)["position"] == 110


def test_two_saves_with_late_journal_lines_in_one_stall_keep_the_newest_point(authed: TestClient,
                                                                             journal_gate: Any) -> None:
    path, mid = _video(authed)
    assert authed.put(path, json={"position": 100, "duration": 3600}).status_code == 204
    release = threading.Event()
    holder = _hold_write_lock_until(authed, release)
    try:
        for position in (110, 120):
            answer = _late_save(authed, journal_gate, path, position)
            assert answer.status_code == 204, (position, answer.text)
            assert holder.is_alive(), position
        assert authed.get(path).json()["position"] == 120
        assert _stored(authed, mid)["position"] == 100
    finally:
        release.set()
    holder.join(5)
    assert authed.app.state.cs._saves.settle(("admin", mid), 5)
    assert _stored(authed, mid)["position"] == 120
