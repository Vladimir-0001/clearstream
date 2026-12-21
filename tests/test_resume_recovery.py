"""A stalled save may answer early only when a restart can recover the right point."""

from __future__ import annotations

import errno
import json
import os
import threading
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import saves
from app.routers import playback
from tests.test_d22_server import _stored, _video
from tests.test_d23_review_server import _line


@pytest.mark.parametrize("fault", ["short", "zero", "full"])
def test_append_survives_short_writes_and_isolates_a_failed_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str,
) -> None:
    journal = tmp_path / saves.JOURNAL_NAME
    real_write = os.write
    calls = 0

    def write(fd: int, data: bytes) -> int:
        nonlocal calls
        if not journal.exists() or not os.path.samestat(os.fstat(fd), journal.stat()):
            return real_write(fd, data)
        calls += 1
        if fault == "zero":
            return 0
        if fault == "full" and calls > 1:
            raise OSError(errno.ENOSPC, "full")
        return real_write(fd, data[:12])

    # Hold the writer so no truncate can hide what a restart would actually see.
    release = threading.Event()

    def blocked_write(_conn: object) -> None:
        assert release.wait(10)

    def point(at: int) -> saves.Point:
        return saves.Point(at, 3600, at, blocked_write)

    writer = saves.Saves(SimpleNamespace(connect=nullcontext), lambda user: None, lambda exc: False, journal)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(os, "write", write)
            first = writer.submit(("viewer", 1), point(60), {"at": 60, "duration": 3600})
        second = writer.submit(("viewer", 2), point(90), {"at": 90})
        assert second.journaled
        assert journal.read_bytes().splitlines()[-1] == b'{"at":90}'
        assert first.journaled is (fault == "short")
        if first.journaled:
            assert json.loads(journal.read_bytes().splitlines()[0]) == {"at": 60, "duration": 3600}
    finally:
        release.set()
        assert writer.flush(10)


@pytest.mark.parametrize("damage", ["conflict", "infinite", "overflow", "invalid", "binding"])
def test_replay_a_bad_record_cannot_replace_a_good_one_or_stop_startup(authed: TestClient, damage: str) -> None:
    path, mid = _video(authed)
    state = authed.app.state.cs
    writer = playback._saves(state)
    good = _line("admin", mid, 300, 100, 1)
    bad: dict[str, Any] = json.loads(_line("admin", mid, 600, 200, 1))
    if damage == "conflict":
        bad["params"][2] = 5
    elif damage == "infinite":
        bad["updated_at"] = bad["params"][4] = float("inf")
    elif damage == "overflow":
        bad["duration"] = bad["params"][3] = 10**400
    elif damage == "invalid":
        bad["position"] = bad["params"][2] = 4000
    elif damage == "binding":
        bad["params"][6] = {}
    line = json.dumps(bad)
    assert writer.journal is not None
    writer.journal.parent.mkdir(parents=True, exist_ok=True)
    writer.journal.write_text(good + "\n" + line + "\n" + _line("admin", mid, 150, 50, 1) + "\n")
    assert playback.replay_saves(state) == 1
    assert writer.flush(10)
    assert _stored(authed, mid) == {"position": 300, "hidden": 0}
    assert authed.get(path).json()["position"] == 300


def test_full_disk_during_replay_keeps_the_complete_lines(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _, mid = _video(authed)
    writer = playback._saves(authed.app.state.cs)
    journal = writer.journal
    assert journal is not None
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text(_line("admin", mid, 300, 100, 1) + '\n{"key":')
    real_write = os.write

    def full(fd: int, data: bytes) -> int:
        if os.path.samestat(os.fstat(fd), journal.stat()):
            raise OSError(errno.ENOSPC, "full")
        return real_write(fd, data)

    monkeypatch.setattr(os, "write", full)
    assert writer.replay() == 1
    assert writer.flush(10)
    assert _stored(authed, mid) == {"position": 300, "hidden": 0}
