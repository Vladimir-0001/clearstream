"""Background WAL checkpoints and owner-only database files (round-2 audit; docs/PERFORMANCE.md)."""

from __future__ import annotations

import os
import stat
import time
from pathlib import Path

from app import db as dbmod
from app.db import Database


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def fill(db: Database, rows: int, size: int = 4000) -> None:
    with db.connect() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS blob(id INTEGER PRIMARY KEY, body BLOB)")
        for _ in range(rows):
            conn.execute("INSERT INTO blob(body) VALUES(?)", (os.urandom(size),))  # one commit (one WAL append) each


def test_requests_never_run_the_checkpoint(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    with db.connect() as conn:
        assert conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
    wal = tmp_path / "db.sqlite3-wal"
    fill(db, 120, size=40_000)  # ~1,200 pages: with the default, the commit crossing 1,000 would checkpoint
    assert wal.stat().st_size > 1000 * 4096
    busy, frames, done = db.checkpoint("PASSIVE")
    assert busy == 0 and frames == done > 1000
    db.close()


def test_the_wal_is_truncated_once_idle(tmp_path: Path, monkeypatch) -> None:
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    fill(db, 20)
    wal = tmp_path / "db.sqlite3-wal"
    assert wal.stat().st_size > 0
    monkeypatch.setattr(dbmod, "IDLE_AFTER", 0.0)
    db.checkpoint()  # idle: TRUNCATE
    assert db.checkpoints["TRUNCATE"] == 1 and wal.stat().st_size == 0
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM blob").fetchone()[0] == 20
        monkeypatch.setattr(dbmod, "IDLE_AFTER", 3600.0)
        db.checkpoint()  # a borrower is active: PASSIVE only
    assert db.checkpoints["PASSIVE"] == 1
    db.close()


def test_the_checkpointer_thread_runs_and_stops_with_close(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    db.stop_checkpointer()
    db.start_checkpointer(interval=0.02)
    fill(db, 5)
    deadline = time.monotonic() + 5
    while sum(db.checkpoints.values()) < 2 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert sum(db.checkpoints.values()) >= 2
    thread = db._checkpointer
    db.close()
    assert thread is not None and not thread.is_alive()
    with db.connect() as conn:  # still usable after close(), with SQLite's own checkpoints again
        assert conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 1000


def test_database_files_are_owner_only(tmp_path: Path) -> None:
    old = tmp_path / "old.sqlite3"
    legacy = Database(old)
    legacy.initialize()
    fill(legacy, 5)
    legacy.close()
    for suffix in ("", "-wal", "-shm"):
        path = tmp_path / f"old.sqlite3{suffix}"
        if path.exists():
            os.chmod(path, 0o644)  # what the live NAS had
    db = Database(old)
    db.initialize()
    with db.connect() as conn:
        conn.execute("SELECT 1").fetchone()
    for suffix in ("", "-wal", "-shm"):
        path = tmp_path / f"old.sqlite3{suffix}"
        if path.exists():
            assert mode(path) == 0o600, path.name
    fresh = Database(tmp_path / "new" / "db.sqlite3")
    fresh.initialize()
    fill(fresh, 1)
    assert mode(fresh.path) == 0o600 and mode(fresh.path.with_name("db.sqlite3-wal")) == 0o600
    db.close()
    fresh.close()
