"""Day 23, the server's review fixes (docs/STREAMING.md "Day 23: server", "Review fixes").

1. SHOULD-3: the journal's append ran under the writer's lock. ``/cache`` is on the drive qBittorrent downloads to,
   so a held ``write()`` there held every save, ``pending``, ``settle`` and the writer behind it. It now runs outside
   the lock, bounded by ``saves.ANSWER_WAIT``; past it the save takes the not-journaled path.
2. SHOULD-4: a finished episode inside another account's pack 404'd on the first press when the torrent list answered
   and the file list was late: the check fell to the stall rule, which decides by folder (fail closed).
3. NIT-1: a line cut short by a crash, with no newline, swallowed the next appended save.
4. NIT-2: replay trusted the journal file: a link, another owner, a wide mode, the administrator flag in its lines.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import saves
from app.routers import media
from tests.helpers import PATIENT
from tests.test_d22_security import theirs  # noqa: F401 - fixture
from tests.test_d23_server import _journal, _timed, held_saves, slow_files  # noqa: F401 - fixtures


class _Db:
    """A database whose connections write nothing (``Saves`` asks only ``connect()``)."""

    class _Conn:
        def __enter__(self) -> _Db._Conn:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    def connect(self) -> _Db._Conn:
        return _Db._Conn()


@pytest.fixture
def held_journal(monkeypatch: pytest.MonkeyPatch):
    """Every ``write()`` to a file named ``saves.JOURNAL_NAME`` waits while ``hold`` is set: the downloads drive's
    writeback throttled by qBittorrent. Other writes go through."""
    hold = threading.Event()
    real = os.write

    def write(fd: int, data: bytes, /) -> int:  # os.write's signature
        try:
            target = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            target = ""
        while target.endswith(saves.JOURNAL_NAME) and hold.is_set():
            time.sleep(0.02)
        return real(fd, data)

    monkeypatch.setattr(os, "write", write)
    yield hold
    hold.clear()


@pytest.fixture
def held_truncate(monkeypatch: pytest.MonkeyPatch):
    """The journal's emptying (a truncate, by path or descriptor) waits while ``hold`` is set."""
    hold = threading.Event()
    real_truncate, real_ftruncate = os.truncate, os.ftruncate

    def held(target: str) -> None:
        while target.endswith(saves.JOURNAL_NAME) and hold.is_set():
            time.sleep(0.02)

    def truncate(path: Any, length: int) -> None:  # os.truncate's signature
        held(os.fspath(path) if not isinstance(path, int) else os.readlink(f"/proc/self/fd/{path}"))
        real_truncate(path, length)

    def ftruncate(fd: int, length: int, /) -> None:  # os.ftruncate's signature
        held(os.readlink(f"/proc/self/fd/{fd}"))
        real_ftruncate(fd, length)

    monkeypatch.setattr(os, "truncate", truncate)
    monkeypatch.setattr(os, "ftruncate", ftruncate)
    yield hold
    hold.clear()


def _point(at: float, written: list[float]) -> saves.Point:
    return saves.Point(at, 3600.0, at, lambda conn: written.append(at))


# ----- 1. SHOULD-3: the journal append can stall saves


def test_a_held_journal_append_doesnt_hold_the_writers_lock(tmp_path: Path, held_journal) -> None:
    """Before: ``submit`` appended under ``_cond``, so ``pending`` for another file waited the whole held write."""
    written: list[float] = []
    writer = saves.Saves(_Db(), lambda account: None, lambda exc: False, journal=tmp_path / saves.JOURNAL_NAME)
    held_journal.set()
    threading.Timer(2.0, held_journal.clear).start()
    first = threading.Thread(target=writer.submit, args=(("a", 1), _point(1.0, written), {"key": ["a", 1]}))
    first.start()
    time.sleep(0.1)  # the first save is inside its held append
    asked, took = _timed(lambda: writer.pending(("a", 2)))
    assert asked is None and took < 0.2, took  # was ~1.9 s
    second, took = _timed(lambda: writer.submit(("a", 3), _point(2.0, written)))  # a save that isn't journaled
    assert took < 0.2, took
    first.join(5)
    assert writer.settle(("a", 1), 2) and writer.settle(("a", 3), 2)
    assert sorted(written) == [1.0, 2.0]


def test_a_held_emptying_of_the_journal_doesnt_hold_the_writers_lock(tmp_path: Path, held_truncate) -> None:
    """The same drive holds the truncate that empties the journal once its points are written (was under ``_cond``,
    in the writer)."""
    written: list[float] = []
    writer = saves.Saves(_Db(), lambda account: None, lambda exc: False, journal=tmp_path / saves.JOURNAL_NAME)
    held_truncate.set()
    threading.Timer(2.0, held_truncate.clear).start()
    assert writer.submit(("a", 1), _point(1.0, written), {"key": ["a", 1]}).wait(1)
    time.sleep(0.1)  # the emptying is under way, held
    asked, took = _timed(lambda: writer.pending(("a", 2)))
    assert asked is None and took < 0.2, took  # was ~1.9 s
    assert writer.submit(("a", 2), _point(2.0, written)).wait(0.5)  # the writer writes on meanwhile
    _emptied(writer.journal, 4)


def test_a_journal_append_past_answer_wait_takes_the_not_journaled_path(tmp_path: Path, held_journal) -> None:
    written: list[float] = []
    writer = saves.Saves(_Db(), lambda account: None, lambda exc: False, journal=tmp_path / saves.JOURNAL_NAME)
    held_journal.set()
    threading.Timer(2.0, held_journal.clear).start()
    point, took = _timed(lambda: writer.submit(("a", 1), _point(1.0, written), {"key": ["a", 1]}))
    assert not point.journaled and saves.ANSWER_WAIT - 0.05 < took < saves.ANSWER_WAIT + 0.3, took  # was: 2 s
    assert point.wait(1) and written == [1.0]
    assert held_journal.is_set()  # written before the late line landed
    _emptied(writer.journal, 4)  # the late line lands, and the journal is emptied: nothing waits


def _emptied(journal: Path, wait: float) -> None:
    """The journal is emptied on its own thread (review SHOULD-3), just after the point it held is written."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and not (journal.exists() and journal.stat().st_size == 0):
        time.sleep(0.02)
    assert journal.stat().st_size == 0


class _Done(threading.Event):
    """An append job's ``done`` that records each wait's timeout. A wait without one (the whole held append) is
    recorded and returns at once, so that mutation turns the test red instead of hanging it."""

    def __init__(self, waits: list[float | None]) -> None:
        super().__init__()
        self.waits = waits

    def wait(self, timeout: float | None = None) -> bool:
        self.waits.append(timeout)
        return False if timeout is None else super().wait(timeout)


@pytest.fixture
def append_jobs(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """Every journal append job begun (``Saves._start_append``), and every timeout its save waited on it with.
    The swap is safe: the job's thread sets ``done`` by key, after its held write."""
    seen: dict[str, list[Any]] = {"jobs": [], "waits": []}
    real = saves.Saves._start_append

    def start(self: saves.Saves, record: dict[str, Any]) -> dict[str, Any]:
        job = real(self, record)
        job["done"] = _Done(seen["waits"])
        seen["jobs"].append(job)
        return job

    monkeypatch.setattr(saves.Saves, "_start_append", start)
    return seen


def test_a_save_whose_append_is_held_answers_once_its_point_is_written(authed: TestClient, held_journal,
                                                                      append_jobs) -> None:
    """The route: the journal's drive held, the database not. Before: the save waited the whole held write.
    CI 6848 (docs/notes/tests/honest-skips.md) timed this on the wall clock and went red on a loaded runner. Now the
    journal is held until the test ends, and the checks are the path: the save waited ANSWER_WAIT on its append (not
    longer), took the not-journaled path, and answered with its point written while the line was still held."""
    from tests.test_d22_server import _stored, _video

    path, mid = _video(authed)
    assert authed.put(path, json={"position": 10, "duration": 3600}).status_code == 204
    held_journal.set()
    append_jobs["waits"].clear()
    answer = authed.put(path, json={"position": 20, "duration": 3600})
    assert answer.status_code == 204, answer.text
    assert append_jobs["waits"] == [saves.ANSWER_WAIT], append_jobs["waits"]  # r1 mutation: wait(4) was green
    job = append_jobs["jobs"][-1]
    assert job["late"] and not job["done"].is_set(), "answered while its line was still held: written, not journaled"
    assert _stored(authed, mid)["position"] == 20


def test_a_save_both_drives_hold_still_waits_for_its_write(authed: TestClient, held_journal, held_saves,  # noqa: F811
                                                           append_jobs, monkeypatch: pytest.MonkeyPatch) -> None:
    """The fallback holds: not journaled in time and not written, the save waits for its write (no early 204). CI
    3880 timed this on the wall clock (2.89 s against 2.5 s). Now the order is the check: the database is released
    only once the save waits for its write (``Point.wait_kept``), and the answer comes after that release."""
    from tests.test_d22_server import _stored, _video

    order: list[str] = []
    kept = threading.Event()
    real_kept = saves.Point.wait_kept

    def wait_kept(self: saves.Point, timeout: float) -> bool:
        kept.set()
        return real_kept(self, timeout)

    monkeypatch.setattr(saves.Point, "wait_kept", wait_kept)

    def release() -> None:
        kept.wait(PATIENT)  # an early 204 never gets here; the release then comes after the answer
        order.append("released")
        held_saves.clear()

    path, mid = _video(authed)
    held_journal.set()
    held_saves.set()
    releaser = threading.Thread(target=release, daemon=True)
    releaser.start()
    answer = authed.put(path, json={"position": 300, "duration": 3600})
    order.append("answered")
    kept.set()
    releaser.join(5)
    assert answer.status_code == 204, answer.text
    assert order == ["released", "answered"], order  # no early 204 while the database held the write
    assert append_jobs["waits"] == [saves.ANSWER_WAIT], append_jobs["waits"]
    assert append_jobs["jobs"][-1]["late"]
    assert _stored(authed, mid)["position"] == 300


# ----- 2. SHOULD-4: a finished episode in another account's pack, the file list late


def test_a_finished_episode_in_another_accounts_pack_opens_on_the_first_press_with_a_late_file_list(
        slow_files) -> None:  # noqa: F811
    """Before: the file list past QBIT_WAIT_SECONDS sent the check to the stall rule, which shut the folder: 404 on
    the first press for an episode complete in member B's pack (promises 2 and 4). It now gets the rest of
    PLAYBACK_QBIT_WAIT when the stall rule would shut it; episode 2, still coming, stays shut."""
    from tests.test_accounts import create, member

    pack, world = slow_files
    ids = pack["ids"]
    create(pack["admin"], "sister")
    sister = member(pack["admin"], "sister")
    world["slow"] = 0.9  # past QBIT_WAIT_SECONDS, within PLAYBACK_QBIT_WAIT
    world["moved"]()
    opened, took = _timed(lambda: sister.get(f"/api/media/{ids[0]}"))
    assert opened.status_code == 200, opened.text  # was 404
    assert took < media.PLAYBACK_QBIT_WAIT + 0.3, took
    shut, took = _timed(lambda: sister.get(f"/api/media/{ids[1]}"))
    assert shut.status_code == 404 and took < media.PLAYBACK_QBIT_WAIT + 0.3, took


def test_a_missing_id_takes_as_long_as_a_hidden_one_with_a_late_file_list(slow_files) -> None:  # noqa: F811
    """PT-14 under the longer wait: an id naming nothing waits the same as another account's file still coming."""
    from tests.test_accounts import create, member

    pack, world = slow_files
    create(pack["admin"], "sister")
    sister = member(pack["admin"], "sister")
    world["slow"] = 3.0
    world["moved"]()
    hidden, took_hidden = _timed(lambda: sister.get(f"/api/media/{pack['ids'][1]}"))
    world["moved"]()
    missing, took_missing = _timed(lambda: sister.get("/api/media/987654"))
    assert hidden.status_code == missing.status_code == 404
    assert hidden.json()["detail"] == missing.json()["detail"]
    assert abs(took_hidden - took_missing) < 0.3, (took_hidden, took_missing)


# ----- 3 and 4. NIT-1, NIT-2: the journal as replay reads it


def _line(username: str, mid: int, position: float, at: float, admin: int) -> str:
    params = [username, mid, position, 3600, at, 0, None, username, admin, username]
    return json.dumps({"key": [username, mid], "position": position, "duration": 3600, "updated_at": at,
                       "params": params})


def test_a_line_cut_short_doesnt_swallow_the_next_save(authed: TestClient, held_saves) -> None:  # noqa: F811
    """Before: the next append joined the cut line, so a restart after it skipped both, and the save was lost."""
    from app.routers import playback
    from tests.test_d22_server import _video

    path, mid = _video(authed)
    state = authed.app.state.cs
    journal = _journal(authed)
    journal.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    journal.write_text(_line("admin", mid, 30, now - 10, 1) + "\n" + _line("admin", mid, 99, now - 5, 1)[:40])
    held_saves.set()  # the replayed point waits, so the journal keeps its lines
    assert playback.replay_saves(state) == 1
    assert authed.put(path, json={"position": 44, "duration": 3600}).status_code == 204
    replayed = saves.Saves(state.db, lambda account: None, lambda exc: False, journal=journal,
                           rebuild=playback._saves(state).rebuild)
    assert replayed.replay() == 1
    assert replayed.pending(("admin", mid)).position == 44
    held_saves.clear()


def test_replay_takes_the_administrator_flag_from_settings(authed: TestClient) -> None:
    """A line that says a member is the administrator (``params[8]``) wrote a point for an account with no users row."""
    from app.routers import playback
    from tests.test_d22_server import _video

    _path, mid = _video(authed)
    state = authed.app.state.cs
    journal = _journal(authed)
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text(_line("ghost", mid, 70, time.time(), 1) + "\n")
    assert playback.replay_saves(state) == 1
    assert state._saves.settle(("ghost", mid), 5)
    with state.db.connect() as conn:
        assert conn.execute("SELECT 1 FROM user_playback WHERE username='ghost'").fetchone() is None


def test_a_line_whose_params_name_another_account_is_skipped(authed: TestClient) -> None:
    from app.routers import playback
    from tests.test_d22_server import _video

    _path, mid = _video(authed)
    state = authed.app.state.cs
    record = json.loads(_line("admin", mid, 70, time.time(), 1))
    record["key"] = ["someone", mid]
    journal = _journal(authed)
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text(json.dumps(record) + "\n")
    assert playback.replay_saves(state) == 0


def test_replay_skips_a_journal_that_is_a_link(authed: TestClient, tmp_path: Path) -> None:
    from app.routers import playback
    from tests.test_d22_server import _video

    _path, mid = _video(authed)
    state = authed.app.state.cs
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text(_line("admin", mid, 70, time.time(), 1) + "\n")
    journal = _journal(authed)
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.unlink(missing_ok=True)
    journal.symlink_to(elsewhere)
    assert playback.replay_saves(state) == 0
    assert elsewhere.read_text().startswith("{")  # not emptied through the link


def test_replay_skips_a_journal_another_account_owns(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import playback
    from tests.test_d22_server import _video

    _path, mid = _video(authed)
    state = authed.app.state.cs
    journal = _journal(authed)
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text(_line("admin", mid, 70, time.time(), 1) + "\n")
    monkeypatch.setattr(os, "getuid", lambda: os.stat(journal).st_uid + 1)
    assert playback.replay_saves(state) == 0


def test_replay_narrows_a_wide_journal_to_its_owner(authed: TestClient) -> None:
    from app.routers import playback
    from tests.test_d22_server import _video

    _path, mid = _video(authed)
    state = authed.app.state.cs
    journal = _journal(authed)
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text(_line("admin", mid, 70, time.time(), 1) + "\n")
    journal.chmod(0o666)
    assert playback.replay_saves(state) == 1
    assert (journal.stat().st_mode & 0o777) == saves.JOURNAL_MODE
