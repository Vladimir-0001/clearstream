"""Day 6 review fixes, server (docs/SECURITY.md "Day 6 review fixes (server)").

1. ``transcode.refuse_copy`` read both stored plans, merged and wrote them back with no lock: two accounts reporting
   at once lost a mark (and the household mark), and a report racing the administrator's ``clear_refused`` wrote the
   cleared mark back. Now one lock (``transcode._rewrite_plans``) holds every read-modify-write of a stored plan.
2. A SQLite failure read as "this file's Apple plan copies no HEVC video" in the log, and a failed write left the
   mark in memory only, silently. ``refuse_copy`` now says which (``Refusal.outcome``) and the log says so.
3. ``refused_marks`` read ``_probe_cache`` from a worker thread: the cache is read on the event loop now.
4. The member's reason said "this device couldn't play the copied video" for a mark another device made.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import pytest

from app import transcode
from tests.test_d5_applehevc import CHROME_MAC, IPHONE_APP, films  # noqa: F401 - shared fixture
from tests.test_security_d6 import _info, _report, _stored, household  # noqa: F401 - shared fixture

PATH, STAMP, MIME = Path("/x/Show.S01E01.mkv"), (100, 1.0), "video/x-matroska"
COPIED_HEVC = {"copy_video": True, "video": {"codec": "hevc"}, "mode": "remux"}


class _Conn:
    """A connection whose ``execute`` runs ``hook(sql, params)`` first (an interleave, or a fault)."""

    def __init__(self, conn: sqlite3.Connection, hook: Any) -> None:
        self._conn, self._hook = conn, hook

    def execute(self, sql: str, params: Any = ()) -> Any:
        self._hook(sql, params)
        return self._conn.execute(sql, params)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


class _DB:
    """A plans-only database file (``probe_cache`` as app/db.py has it), with an optional ``hook``."""

    def __init__(self, file: Path) -> None:
        self.file, self.hook = file, (lambda sql, params: None)
        with self.connect() as conn:
            conn.execute("CREATE TABLE probe_cache(cache_key TEXT PRIMARY KEY, plan TEXT, created_at REAL)")

    @contextlib.contextmanager
    def connect(self) -> Iterator[Any]:
        conn = sqlite3.connect(self.file, isolation_level=None, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            yield _Conn(conn, lambda sql, params: self.hook(sql, params))
        finally:
            conn.close()


@pytest.fixture
def plans(tmp_path: Path) -> _DB:
    db = _DB(tmp_path / "plans.db")
    for key in transcode._stored_keys(PATH, STAMP, MIME):
        transcode._store_plan(db, key, COPIED_HEVC)
    return db


def _first_write(sql: str, params: Any) -> bool:
    """The write of the first variant: refuse_copy (and clear_refused) has read both plans by then."""
    return sql.startswith("INSERT") and params[0].endswith("false]")


def _marks(db: _DB) -> list[dict[str, Any]]:
    return [{k: v for k, v in transcode._load_plan(db, key).items() if k not in COPIED_HEVC}  # type: ignore[union-attr]
            for key in transcode._stored_keys(PATH, STAMP, MIME)]


def _run(*targets: Any) -> None:
    threads = [threading.Thread(target=t, name=f"t{i}") for i, t in enumerate(targets)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)


# ----- 1. the read-merge-write is one locked step

def test_two_accounts_reporting_at_once_both_count_and_make_it_household_wide(plans) -> None:
    """The reviewer's race (scratchpad rev6/race.py): both threads read both plans before either writes. Before: the
    last write won, with one account's mark and no household mark. Now the second waits for the first."""
    gate = threading.Barrier(2, timeout=1)

    def meet(sql: str, params: Any) -> None:
        if _first_write(sql, params):
            with contextlib.suppress(threading.BrokenBarrierError):
                gate.wait()  # without the lock both threads meet here, having read the same plans

    plans.hook = meet
    out: dict[str, transcode.Refusal] = {}
    _run(*[lambda who=who: out.__setitem__(who, transcode.refuse_copy(PATH, STAMP, MIME, plans, account=who))
           for who in ("mallory", "sister")])
    plans.hook = lambda sql, params: None
    for stored in _marks(plans):
        assert set(stored[transcode.APPLE_REFUSED_BY]) == {"mallory", "sister"}, f"a mark was lost: {stored}"
        assert transcode.APPLE_REFUSED in stored, "two accounts reported: household-wide"
    assert sorted(len(r.marks[transcode.APPLE_REFUSED_BY]) for r in out.values()) == [1, 2]  # type: ignore[index]
    assert all(r.outcome == transcode.REFUSE_MARKED for r in out.values())


def test_a_report_racing_the_administrators_clear_never_writes_the_cleared_mark_back(plans) -> None:
    """mallory's mark is on the plans; member S reports while the administrator clears it. Before: member S's report
    read mallory's mark, the clear wrote, and the report wrote mallory's mark back (household-wide too, two
    accounts)."""
    transcode.refuse_copy(PATH, STAMP, MIME, plans, account="mallory")
    gate = threading.Barrier(2, timeout=1)

    def meet(sql: str, params: Any) -> None:
        if _first_write(sql, params):
            with contextlib.suppress(threading.BrokenBarrierError):
                gate.wait()
            if threading.current_thread().name == "t0":
                time.sleep(0.3)  # the report writes last

    plans.hook = meet
    _run(lambda: transcode.refuse_copy(PATH, STAMP, MIME, plans, account="sister"),
         lambda: transcode.clear_refused(PATH, STAMP, MIME, plans))
    plans.hook = lambda sql, params: None
    for stored in _marks(plans):
        assert "mallory" not in stored.get(transcode.APPLE_REFUSED_BY, {}), f"the cleared mark came back: {stored}"
        assert transcode.APPLE_REFUSED not in stored, "one account's report after a clear is that account's only"


def test_the_lock_is_free_again_after_a_failure(plans) -> None:
    def broken(sql: str, params: Any) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    plans.hook = broken
    assert transcode.refuse_copy(PATH, STAMP, MIME, plans, account="sister").outcome == transcode.REFUSE_UNREADABLE
    plans.hook = lambda sql, params: None
    assert not transcode._plans_lock.locked()
    assert transcode.refuse_copy(PATH, STAMP, MIME, plans, account="sister").outcome == transcode.REFUSE_MARKED


def test_a_waiter_gives_up_after_plans_lock_seconds(plans, monkeypatch) -> None:
    """A stalled SQLite write (the root SSD: up to 29 s) never queues worker threads without end."""
    monkeypatch.setattr(transcode, "PLANS_LOCK_SECONDS", 0.05)
    with transcode._plans_lock:
        refusal = transcode.refuse_copy(PATH, STAMP, MIME, plans, account="sister")
    assert (refusal.outcome, refusal.marks) == (transcode.REFUSE_UNREADABLE, None)
    assert "TimeoutError" in str(refusal.error)


# ----- 2. a SQLite failure says so

def test_a_failed_read_is_not_called_not_copied_hevc(plans) -> None:
    def broken(sql: str, params: Any) -> None:
        if sql.startswith("SELECT plan"):
            raise sqlite3.OperationalError("database is locked")

    plans.hook = broken
    refusal = transcode.refuse_copy(PATH, STAMP, MIME, plans, account="sister")
    assert (refusal.outcome, refusal.marks) == (transcode.REFUSE_UNREADABLE, None)
    assert refusal.error == "OperationalError: database is locked"


def test_a_failed_write_is_reported_with_the_marks_kept_in_memory(plans) -> None:
    def broken(sql: str, params: Any) -> None:
        if sql.startswith("INSERT"):
            raise sqlite3.OperationalError("disk I/O error")

    plans.hook = broken
    refusal = transcode.refuse_copy(PATH, STAMP, MIME, plans, account="sister")
    assert refusal.outcome == transcode.REFUSE_NOT_STORED
    assert set(refusal.marks[transcode.APPLE_REFUSED_BY]) == {"sister"}  # type: ignore[index]
    plans.hook = lambda sql, params: None
    assert _marks(plans) == [{}, {}], "nothing in SQLite"


def test_no_stored_plan_and_not_copied_hevc_are_told_apart(plans) -> None:
    assert transcode.refuse_copy(PATH, (101, 1.0), MIME, plans, account="sister").outcome == transcode.REFUSE_NO_PLAN
    for key in transcode._stored_keys(PATH, STAMP, MIME):
        transcode._store_plan(plans, key, COPIED_HEVC | {"video": {"codec": "h264"}})
    assert transcode.refuse_copy(PATH, STAMP, MIME, plans, account="sister").outcome == transcode.REFUSE_NOT_HEVC


class _FaultyDB:
    """The app's database, with the stored plans' reads or writes failing."""

    def __init__(self, db: Any, fail: str) -> None:
        self._db, self._fail = db, fail

    @contextlib.contextmanager
    def connect(self) -> Iterator[Any]:
        def hook(sql: str, params: Any) -> None:
            if sql.startswith(self._fail):
                raise sqlite3.OperationalError("disk I/O error")

        with self._db.connect() as conn:
            yield _Conn(conn, hook)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._db, name)


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "app.routers.media" and "copy" in r.getMessage()]


@pytest.mark.parametrize("fail, said", [
    ("SELECT plan FROM probe_cache", "copy_refused not marked: the stored plans couldn't be read"),
    # Without ffmpeg and ffprobe (the CI runner) playback-info never probes (``transcode.available``), so no plan is
    # held in memory to keep the mark in.
    pytest.param("INSERT OR REPLACE INTO probe_cache",
                 "copy_refused marked in memory only, until a restart: the stored plans couldn't be written",
                 marks=pytest.mark.skipif(not transcode.available(), reason="needs ffmpeg and ffprobe for a plan in memory")),
])
def test_the_log_says_what_failed(household, monkeypatch, caplog, fail, said) -> None:  # noqa: F811
    _, who, ids = household
    show = ids["Mr.Halfway"]
    _info(who["sister"], show)  # the plans are in memory too, as after any Play
    state = who["admin"].app.state.cs  # type: ignore[attr-defined]
    caplog.set_level(logging.INFO, logger="app.routers.media")
    monkeypatch.setattr(state, "db", _FaultyDB(state.db, fail))
    _report(who["sister"], show)
    monkeypatch.undo()
    messages = _messages(caplog)
    assert said in messages, messages
    assert "copy_refused ignored: this file's Apple plan copies no HEVC video" not in messages, "it does copy HEVC"
    [record] = [r for r in caplog.records if r.getMessage() == said]
    assert record.levelno == logging.WARNING and record.error == "OperationalError: disk I/O error"  # type: ignore[attr-defined]
    stored = _stored(who["admin"], show)
    assert not any(transcode.APPLE_REFUSED_BY in p for p in stored), "SQLite has no mark either way"
    marked_now = _info(who["sister"], show).get("apple_reencode") == "refused"
    assert marked_now is fail.startswith("INSERT"), "in memory only when it was marked (until a restart)"


def test_a_report_on_copied_h264_still_says_it_copies_no_hevc(household, caplog) -> None:  # noqa: F811
    _, who, ids = household
    _info(who["sister"], ids["H264"])
    caplog.set_level(logging.INFO, logger="app.routers.media")
    _report(who["sister"], ids["H264"])
    assert "copy_refused ignored: this file's Apple plan copies no HEVC video" in _messages(caplog)


# ----- 3. the cache is read on the event loop only

class _LoopOnly(OrderedDict):
    """A probe cache that records every read made off the event loop."""

    off_loop: ClassVar[list[str]] = []

    def get(self, key: Any, default: Any = None) -> Any:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            self.off_loop.append(threading.current_thread().name)
        return super().get(key, default)


def test_the_administrators_playback_info_reads_the_cache_on_the_event_loop(household, monkeypatch) -> None:  # noqa: F811
    admin, who, ids = household
    show = ids["Mr.Halfway"]
    _report(who["sister"], show)
    _info(admin, show)  # in memory
    cache = _LoopOnly(transcode._probe_cache)
    _LoopOnly.off_loop = []
    monkeypatch.setattr(transcode, "_probe_cache", cache)
    info = _info(admin, show, CHROME_MAC)
    assert info["copy_refused"] is not None and info["copy_refused"]["accounts"] == 1
    assert _LoopOnly.off_loop == [], f"_probe_cache read from {_LoopOnly.off_loop}"


def test_refused_marks_counts_the_cached_plans_it_is_given(plans) -> None:
    now = time.time()
    memo = COPIED_HEVC | {transcode.APPLE_REFUSED_BY: {"sister": now}}
    assert transcode.refused_marks(PATH, STAMP, MIME, plans) is None, "SQLite has none"
    assert transcode.refused_marks(PATH, STAMP, MIME, plans, [memo]) == {"at": now, "everyone": False, "accounts": 1}


# ----- 4. the reason says whose mark it is

def test_the_reason_says_the_account_or_the_household_not_this_device() -> None:
    now = time.time()
    own = transcode.for_client(COPIED_HEVC | {transcode.APPLE_REFUSED_BY: {"sister": now}}, PATH, apple=True,
                               account="sister")
    assert own["apple_reencode"] == "refused"
    assert own["reason"] == "Converted to H.264 on the fly: an Apple device on this account couldn't play the copied video."
    everyone = transcode.for_client(COPIED_HEVC | {transcode.APPLE_REFUSED: now, transcode.APPLE_REFUSED_BY: {"a": now}},
                                    PATH, apple=True, account="cousin")
    assert everyone["reason"] == ("Converted to H.264 on the fly: an Apple device in this household couldn't play "
                                  "the copied video.")
    for reason in (own["reason"], everyone["reason"]):
        assert "this device" not in reason
