"""Day 24, the server: the save journal in production (docs/STREAMING.md "Day 24: the save journal in production").

After day 23's deploy the journal (``/cache/saves.journal``) was on the drive qBittorrent downloads to, which is NTFS
through FUSE (``fuseblk``). Under download writeback its appends landed 1-30 s late, so 31 of 634 saves waited out
``saves.ANSWER_WAIT`` (502-508 ms, one 1,526 ms) against a 2.5 ms median, and its mode was 0777: NTFS ignores chmod.

1. The journal lives in DATA_DIR, with the database (root SSD, ext4).
2. A folder whose chmod doesn't stick gets no line: the journal is refused and each save waits for its database write.
3. A point in the earlier release's journal (``CACHE_DIR``) is replayed after the deploy, and that file is removed once
   it is written.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import saves
from tests.helpers import wait_until
from tests.test_d23_server import _Hold, _emptied, _journal, held_saves  # noqa: F401 - fixture


def _old_journal(settings: Any) -> Path:
    """Where day 23 kept the journal: CACHE_DIR (production's /cache), or DATA_DIR/cache without one."""
    return (settings.cache_dir or settings.data_dir / "cache") / saves.JOURNAL_NAME


def _until(check: Any, wait: float = 2.0) -> bool:
    return wait_until(check, wait)


@pytest.fixture
def held_downloads_drive(monkeypatch: pytest.MonkeyPatch, settings: Any):
    """Every ``write()`` to a file under day 23's journal folder waits while ``hold`` is set: production's /cache,
    the downloads' drive, under qBittorrent's writeback (07:10-07:13 and 07:35 UTC on 11-26). Other writes go
    through, so the database (DATA_DIR) answers at once."""
    folder = str(_old_journal(settings).parent)
    hold = _Hold()
    hold.blocked: list[str] = []  # type: ignore[attr-defined]
    real = os.write

    def write(fd: int, data: bytes, /) -> int:  # os.write's signature
        try:
            target = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            target = ""
        if target.startswith(folder + os.sep) and hold.is_set():
            hold.blocked.append(target)  # type: ignore[attr-defined]
            hold.wait_clear()
        return real(fd, data)

    monkeypatch.setattr(os, "write", write)
    hold.set()
    yield hold
    hold.clear()


@pytest.fixture
def chmod_doesnt_stick(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """A folder on a fake NTFS (ntfs-3g, ``fuseblk``): every file in it reads 0777 whatever chmod says, and chmod
    succeeds doing nothing. Returns the folder."""
    folder = tmp_path / "ntfs"
    folder.mkdir()
    real_open, real_fchmod, real_chmod = os.open, os.fchmod, os.chmod

    def inside(path: Any) -> bool:
        return os.path.abspath(os.fspath(path)).startswith(str(folder) + os.sep)

    def fake_open(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:  # os.open's
        fd = real_open(path, flags, mode, dir_fd=dir_fd)
        if inside(path):
            real_fchmod(fd, 0o777)
        return fd

    def fake_fchmod(fd: int, mode: int) -> None:  # os.fchmod's signature
        if not inside(os.readlink(f"/proc/self/fd/{fd}")):
            real_fchmod(fd, mode)

    def fake_chmod(path: Any, mode: int, *, dir_fd: int | None = None, follow_symlinks: bool = True) -> None:
        if not inside(path):
            real_chmod(path, mode, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(os, "open", fake_open)
    monkeypatch.setattr(os, "fchmod", fake_fchmod)
    monkeypatch.setattr(os, "chmod", fake_chmod)
    return folder


# ----- 1. the journal's home


def test_the_journal_lives_in_the_data_dir_with_the_database(authed: TestClient, settings: Any) -> None:
    """Before: CACHE_DIR, production's NTFS downloads drive."""
    assert _journal(authed) == settings.data_dir / saves.JOURNAL_NAME


def test_a_save_answers_at_once_while_the_downloads_drive_holds_its_writes(authed: TestClient,
                                                                          held_downloads_drive) -> None:
    """Production 07:10-07:13 UTC: the journal's append was held on the downloads' drive while the database answered
    in a few milliseconds, so each save answered at the 0.5 s cap. Before: 0.50 s each."""
    from tests.test_d22_server import _stored, _video

    path, mid = _video(authed)
    for position in (10, 15, 20):
        answer = authed.put(path, json={"position": position, "duration": 3600})
        assert answer.status_code == 204
    assert held_downloads_drive.is_set() and not held_downloads_drive.blocked, "no save ever wrote to the held drive"
    assert authed.app.state.cs._saves._appending == 0, "journal appends finished cleanly on DATA_DIR (no late stall)"
    assert _stored(authed, mid)["position"] == 20


# ----- 2. fail closed on privacy


def test_a_folder_whose_chmod_doesnt_stick_gets_no_line_and_saves_wait_for_the_database(
        authed: TestClient, chmod_doesnt_stick: Path, held_saves,  # noqa: F811
        caplog: pytest.LogCaptureFixture) -> None:
    """NTFS keeps every file 0777: a line there (account, file, session hash) is readable by any local user. The
    journal is refused, so no save answers early: inside a database stall it waits for its write, as a save whose
    append failed does (day 23). Before: the line was written to the 0777 file and the save answered at 0.5 s."""
    from tests.test_d22_server import _stored, _video

    path, mid = _video(authed)
    writer = authed.app.state.cs._saves
    writer.journal = chmod_doesnt_stick / saves.JOURNAL_NAME
    held_saves.set()
    done = threading.Event()
    result: list[Any] = []

    def save_first() -> None:
        result.append(authed.put(path, json={"position": 300, "duration": 3600}))
        done.set()

    with caplog.at_level(logging.WARNING, logger="app.saves"):
        t = threading.Thread(target=save_first, daemon=True)
        t.start()
        try:
            # Past saves.ANSWER_WAIT (0.5 s): with the journal refused, the save must still wait on the held DB write.
            assert not done.wait(1.0), "answered early despite refused journal"
        finally:
            held_saves.clear()
        assert done.wait(10.0), "save never completed after stall ended"
        assert result[0].status_code == 204
        assert _stored(authed, mid)["position"] == 300
        assert writer.journal.read_bytes() == b""  # no line ever reached the wide file
        appends_before = writer._appended
        answer = authed.put(path, json={"position": 305, "duration": 3600})
        assert answer.status_code == 204
        assert writer._refused and writer._appended == appends_before, "refused journal is skipped (no journal wait)"
        assert _stored(authed, mid)["position"] == 305
    refused = [r for r in caplog.records if r.getMessage().startswith("resume point journal refused")]
    assert len(refused) == 1, [r.getMessage() for r in caplog.records]
    assert "777" in refused[0].why  # type: ignore[attr-defined]
    assert writer.journal.read_bytes() == b""


def test_a_folder_that_keeps_its_modes_is_journaled_at_journal_mode(tmp_path: Path) -> None:
    """The guard: on a folder whose chmod sticks, ``_private`` passes and the line lands at 0600."""
    from tests.test_d23_review_server import _Db

    writer = saves.Saves(_Db(), lambda account: None, lambda exc: False, journal=tmp_path / saves.JOURNAL_NAME)
    point = saves.Point(10.0, 3600.0, time.time(), lambda conn: None)
    writer.submit(("admin", 1), point, {"key": ["admin", 1]})
    assert point.journaled and not writer._refused
    assert (writer.journal.stat().st_mode & 0o777) == saves.JOURNAL_MODE


# ----- 3. the deploy that moves it


def _line(username: str, mid: int, position: float, at: float) -> str:
    params = [username, mid, position, 3600, at, 0, None, username, 1, username]
    return json.dumps({"key": [username, mid], "position": position, "duration": 3600, "updated_at": at,
                       "params": params})


def test_a_point_in_the_earlier_releases_journal_is_replayed_and_that_file_removed(authed: TestClient,
                                                                                    settings: Any) -> None:
    """The deploy itself may come inside a stall: day 23's process answered a save from its /cache journal. The new
    release reads that journal back, writes its point, then removes the file (a line left there would be replayed
    again at every start, and bring back a point the family removed). Before: it was the journal, emptied in place."""
    from app.routers import playback
    from tests.test_d22_server import _stored, _video

    path, mid = _video(authed)
    state = authed.app.state.cs
    old = _old_journal(settings)
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text(_line("admin", mid, 70, time.time()) + "\n")
    assert playback.replay_saves(state) == 1
    assert state._saves.settle(("admin", mid), 5)
    assert _stored(authed, mid)["position"] == 70
    assert authed.get(path).json()["position"] == 70
    assert _until(lambda: not old.exists()), "the earlier release's journal is still there"


def test_an_empty_journal_left_by_the_earlier_release_is_removed(authed: TestClient, settings: Any) -> None:
    """Production's /cache/saves.journal is 0 bytes and 0777 now: the first start of this release removes it."""
    from app.routers import playback

    old = _old_journal(settings)
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text("")
    assert playback.replay_saves(authed.app.state.cs) == 0
    assert _until(lambda: not old.exists())


# ----- 4. one journal per instance (the nightly beta has its own data dir)


def test_each_instance_journals_in_its_own_data_dir_unless_told_where(make_client, settings: Any,
                                                                      tmp_path: Path) -> None:
    """Production and the nightly beta never share a journal file: by default each keeps it in its own DATA_DIR, and
    ``CLEARSTREAM_SAVES_JOURNAL_DIR`` (a host tmpfs, the day-24 proposal) moves it. Before: no such setting."""
    from app.config import Settings

    beta = settings.model_copy(update={"data_dir": tmp_path / "beta-data"})
    production, nightly = make_client(settings), make_client(beta)
    assert _journal(production) == settings.data_dir / saves.JOURNAL_NAME
    assert _journal(nightly) == beta.data_dir / saves.JOURNAL_NAME
    assert Settings(saves_journal_dir=str(tmp_path / "shm")).saves_journal_dir == tmp_path / "shm"
    assert Settings(saves_journal_dir=" ").saves_journal_dir is None  # blank in .env is the default
    moved = settings.model_copy(update={"saves_journal_dir": tmp_path / "shm"})
    assert _journal(make_client(moved)) == tmp_path / "shm" / saves.JOURNAL_NAME
