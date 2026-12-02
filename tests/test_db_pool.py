"""Long-lived SQLite connections and an event loop that never waits on the disk (live audit 2026-11-17).

Every operation used to open and close its own connection. Closing the last one checkpointed, fsynced and
deleted the WAL, so on a stalled disk logins, resume saves and download changes failed with "database is
locked"; DB writes and log lines on the event loop froze the whole site meanwhile.
"""

from __future__ import annotations

import io
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import logging_setup
from app.config import Settings
from app.db import BUSY_TIMEOUT_MS, POOL_IDLE, Database
from app.logging_setup import configure_logging, flush_logging, request_id_var


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "db.sqlite3")
    database.initialize()
    return database


def _wal(db: Database) -> Path:
    return db.path.with_name(db.path.name + "-wal")


def test_the_connection_and_its_wal_outlive_each_operation(db: Database) -> None:
    with db.connect() as conn:
        first = conn
        conn.execute("INSERT INTO settings(key, value) VALUES('a', '1')")
    assert _wal(db).exists()  # nothing borrowed, yet the WAL stays: no checkpoint and delete per write
    with db.connect() as conn:
        assert conn is first
        assert conn.execute("SELECT value FROM settings WHERE key='a'").fetchone()[0] == "1"


def test_nested_and_concurrent_borrowers_get_their_own_connection(db: Database) -> None:
    with db.connect() as outer, db.connect() as inner:
        assert outer is not inner
        outer.execute("BEGIN IMMEDIATE")  # the inner one is not caught up in the outer transaction
        assert not inner.in_transaction
        outer.execute("COMMIT")


def test_a_burst_of_writers_in_threads_never_sees_database_is_locked(db: Database) -> None:
    errors: list[BaseException] = []
    start = threading.Barrier(24)

    def writer(n: int) -> None:
        try:
            start.wait()
            for i in range(40):  # resume saves, last-seen updates and logins arriving together
                with db.connect() as conn:
                    conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) "
                                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (f"k{n}", str(i)))
                    conn.execute("SELECT COUNT(*) FROM settings").fetchone()
        except BaseException as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(24)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM settings WHERE key LIKE 'k%'").fetchone()[0] == 24
    assert len(db._idle) <= POOL_IDLE  # the burst's extra connections closed when handed back


def test_an_exception_rolls_back_and_the_connection_is_reused(db: Database) -> None:
    with pytest.raises(RuntimeError), db.connect() as conn:
        first = conn
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT INTO settings(key, value) VALUES('lost', '1')")
        raise RuntimeError("boom")
    with db.connect() as conn:
        assert conn is first and not conn.in_transaction
        assert conn.execute("SELECT 1 FROM settings WHERE key='lost'").fetchone() is None
        conn.execute("BEGIN")  # would fail ("within a transaction") if the old one had leaked
        conn.execute("COMMIT")


def test_a_missing_commit_is_rolled_back_not_leaked(db: Database) -> None:
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT INTO settings(key, value) VALUES('half', '1')")
    other = sqlite3.connect(db.path, timeout=0)
    try:  # the write lock is free again
        other.execute("INSERT INTO settings(key, value) VALUES('other', '1')")
        other.commit()
        assert other.execute("SELECT 1 FROM settings WHERE key='half'").fetchone() is None
    finally:
        other.close()


def test_an_unfinished_select_does_not_pin_the_next_borrower_to_an_old_snapshot(db: Database) -> None:
    with db.connect() as conn:
        conn.executemany("INSERT INTO settings(key, value) VALUES(?, '0')", [(f"r{i}",) for i in range(50)])
    with db.connect() as conn:
        pooled = conn
        cursor = conn.execute("SELECT key FROM settings")
        cursor.fetchone()  # rows left unread; the caller still holds the cursor after the block
    other = sqlite3.connect(db.path, isolation_level=None)
    other.execute("INSERT INTO settings(key, value) VALUES('fresh', '1')")
    other.close()
    with db.connect() as conn:
        assert conn is pooled
        assert conn.execute("SELECT 1 FROM settings WHERE key='fresh'").fetchone() is not None
        conn.execute("UPDATE settings SET value='2' WHERE key='fresh'")  # no SQLITE_BUSY_SNAPSHOT
    assert cursor is not None


def test_a_raised_busy_timeout_does_not_stick_to_the_pooled_connection(db: Database) -> None:
    with db.connect() as conn:
        conn.execute("PRAGMA busy_timeout=20000")
        conn.row_factory = None
    with db.connect() as conn:
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == BUSY_TIMEOUT_MS
        assert conn.row_factory is sqlite3.Row


def test_close_releases_every_connection_and_the_database_stays_usable(db: Database) -> None:
    with db.connect() as conn:
        conn.execute("INSERT INTO settings(key, value) VALUES('x', '1')")
        borrowed = db.connect()
        late = borrowed.__enter__()
        db.close()
    assert db._idle == []
    borrowed.__exit__(None, None, None)
    assert db._idle == []  # borrowed before close(): closed when handed back, not pooled
    with pytest.raises(sqlite3.ProgrammingError):
        late.execute("SELECT 1")
    assert not _wal(db).exists()  # last connection closed: checkpointed and removed
    with db.connect() as conn:  # e.g. TestClient started again
        assert conn.execute("SELECT value FROM settings WHERE key='x'").fetchone()[0] == "1"


def test_a_new_path_closes_the_old_connections(db: Database, tmp_path: Path) -> None:
    with db.connect() as conn:
        old = conn
        conn.execute("INSERT INTO settings(key, value) VALUES('old', '1')")
    db.path = tmp_path / "other.sqlite3"
    with pytest.raises(sqlite3.ProgrammingError):
        old.execute("SELECT 1")
    db.initialize()
    with db.connect() as conn:
        assert conn.execute("SELECT 1 FROM settings WHERE key='old'").fetchone() is None


def test_app_shutdown_closes_the_database(make_client, settings: Settings) -> None:
    client: TestClient = make_client(settings)
    db = client.app.state.cs.db  # type: ignore[attr-defined]
    assert client.get("/readyz").status_code == 200
    assert db._idle
    client.__exit__(None, None, None)
    assert db._idle == [] and not _wal(db).exists()


def _hold_write_lock(path: Path, seconds: float) -> threading.Thread:
    ready = threading.Event()

    def hold() -> None:
        other = sqlite3.connect(path, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")  # a stalled commit elsewhere
        ready.set()
        time.sleep(seconds)
        other.execute("COMMIT")
        other.close()

    t = threading.Thread(target=hold)
    t.start()
    ready.wait()
    return t


def test_a_download_change_waiting_on_the_database_does_not_freeze_other_requests(authed: TestClient) -> None:
    db = authed.app.state.cs.db  # type: ignore[attr-defined]
    holder = _hold_write_lock(db.path, 2.5)
    result: dict[str, int] = {}
    deleting = threading.Thread(target=lambda: result.update(
        status=authed.delete(f"/api/torrents/{'ab' * 20}").status_code))
    deleting.start()
    time.sleep(0.3)  # the delete's audit write is now waiting for the lock
    t0 = time.monotonic()
    assert authed.get("/healthz").status_code == 200
    elapsed = time.monotonic() - t0
    holder.join()
    deleting.join()
    assert elapsed < 1.0  # the write used to wait on the event loop, stalling every request with it
    assert result["status"] == 204


# --- logging -------------------------------------------------------------------------------------------


class _StalledStdout(io.StringIO):
    def __init__(self) -> None:
        super().__init__()
        self.release = threading.Event()

    def write(self, s: str) -> int:
        self.release.wait(10)
        return super().write(s)


@pytest.fixture
def stalled_stdout(monkeypatch: pytest.MonkeyPatch):
    stream = _StalledStdout()
    monkeypatch.setattr("sys.stdout", stream)
    configure_logging("INFO", json_output=True)
    yield stream
    stream.release.set()
    flush_logging()
    monkeypatch.undo()
    configure_logging("WARNING", json_output=False)


def test_logging_does_not_wait_for_a_stalled_stdout(stalled_stdout: _StalledStdout) -> None:
    log = logging.getLogger("clearstream.test")
    token = request_id_var.set("req-12345678")
    try:
        t0 = time.monotonic()
        for i in range(50):
            log.info("segment %s", i, extra={"provider": "internet_archive"})
        assert time.monotonic() - t0 < 1.0  # the writes block in the writer thread, not here
    finally:
        request_id_var.reset(token)
    try:
        raise ValueError("bad")
    except ValueError:
        log.exception("failed")
    assert not flush_logging(timeout=0.2)
    stalled_stdout.release.set()
    assert flush_logging()
    lines = [json.loads(line) for line in stalled_stdout.getvalue().splitlines()]
    assert len(lines) == 51
    first = lines[0]
    assert first["msg"] == "segment 0" and first["level"] == "INFO" and first["logger"] == "clearstream.test"
    assert first["request_id"] == "req-12345678" and first["provider"] == "internet_archive"
    assert lines[-1]["msg"] == "failed" and "ValueError: bad" in lines[-1]["exc"]


def test_a_full_log_queue_drops_records_instead_of_blocking() -> None:
    import queue

    handler = logging_setup._QueueHandler(queue.Queue(1))
    record = logging.makeLogRecord({"name": "t", "levelname": "INFO", "msg": "x"})
    before = logging_setup._QueueHandler.dropped
    handler.handle(record)
    handler.handle(record)  # full: dropped, not waited for
    assert logging_setup._QueueHandler.dropped == before + 1
