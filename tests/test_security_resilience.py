"""Sessions keep working while another writer holds the database (stalled disk, long transaction)."""

from __future__ import annotations

import sqlite3
import time

from app.config import Settings
from app.db import Database
from app.security import AuthService


def test_session_lookup_survives_a_locked_database(settings: Settings) -> None:
    db = Database(settings.db_path)
    db.initialize(settings.admin_username)
    auth = AuthService(settings, db)
    token, _ = auth.create_session(settings.admin_username)
    with db.connect() as conn:  # make the last-seen write due
        conn.execute("UPDATE account_activity SET last_seen_at = 0")

    blocker = sqlite3.connect(settings.db_path, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")  # hold the write lock, as a stalled commit would
    try:
        started = time.monotonic()
        session = auth.get_session(token)
        elapsed = time.monotonic() - started
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()

    assert session is not None and session.username == settings.admin_username
    assert elapsed < 2  # the 5 s busy timeout used to elapse and then raise "database is locked"

    assert auth.get_session(token) is not None  # lock released: the deferred update goes through
    with db.connect() as conn:
        assert conn.execute("SELECT last_seen_at FROM account_activity").fetchone()[0] > 0


def test_connections_use_wal_with_normal_sync(settings: Settings) -> None:
    db = Database(settings.db_path)
    db.initialize(settings.admin_username)
    with db.connect() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
