"""SQLite persistence (stdlib ``sqlite3``; WAL mode; a small pool of long-lived connections).

Connections stay open between operations. With one short-lived connection per operation, every close of
the last connection checkpointed the WAL, fsynced and deleted it, and the next open rebuilt it under an
exclusive lock: on a stalled disk that turned ordinary writes into "database is locked" errors and
multi-second waits (live audit 2026-11-17). A kept-open connection keeps the WAL and its index alive, so a
commit is an append to the WAL and readers never wait for writers.

Checkpoints run in a background thread (``wal_autocheckpoint=0`` on pooled connections). With SQLite's default,
whichever commit pushed the WAL past 1,000 pages ran the checkpoint and its fsync inside the request, so saves
took 1.3-2.8 s while the disk stalled (round-2 audit). The thread runs a PASSIVE checkpoint every
CHECKPOINT_INTERVAL seconds (it never blocks readers or writers) and a TRUNCATE once the app is idle.

The database, WAL and shared-memory files are mode 0600: they hold session hashes.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import sys
import threading
import time
import weakref
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from app import titlepick

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (username TEXT PRIMARY KEY, password_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    csrf_token TEXT NOT NULL,
    username TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS media (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    root_index INTEGER NOT NULL,
    rel_path TEXT NOT NULL,
    title TEXT NOT NULL,
    kind TEXT NOT NULL,
    mime TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime REAL NOT NULL,
    poster_rel_path TEXT,
    indexed_at REAL NOT NULL,
    UNIQUE(root_index, rel_path)
);
CREATE INDEX IF NOT EXISTS media_title ON media(title);
CREATE TABLE IF NOT EXISTS entertainment_cache (
    key TEXT PRIMARY KEY, payload TEXT NOT NULL, fetched_at REAL NOT NULL
);
-- The trim after each write (entertainment._trim) reads ages and keys from this index alone. The earlier index on
-- fetched_at only made it read every row from the table: up to 13.7 s on a cold page cache (round 5b).
DROP INDEX IF EXISTS entertainment_cache_age;
CREATE INDEX IF NOT EXISTS entertainment_cache_age_key ON entertainment_cache(fetched_at, key);
CREATE TABLE IF NOT EXISTS watchlist (
    title_id TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL, added_at REAL NOT NULL,
    PRIMARY KEY(title_id, kind)
);
CREATE TABLE IF NOT EXISTS playback (
    media_id INTEGER PRIMARY KEY REFERENCES media(id) ON DELETE CASCADE,
    position REAL NOT NULL, duration REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    info_hash TEXT,
    name TEXT,
    provider TEXT,
    license TEXT,
    request_id TEXT
);
CREATE TABLE IF NOT EXISTS user_watchlist (
    username TEXT NOT NULL, title_id TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL,
    added_at REAL NOT NULL, PRIMARY KEY(username, title_id, kind)
);
CREATE TABLE IF NOT EXISTS user_playback (
    username TEXT NOT NULL,
    media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    position REAL NOT NULL, duration REAL NOT NULL, updated_at REAL NOT NULL,
    hidden INTEGER NOT NULL DEFAULT 0,  -- dismissed from Continue watching until watched again
    PRIMARY KEY(username, media_id)
);
CREATE INDEX IF NOT EXISTS user_playback_recent ON user_playback(username, updated_at);
-- Manager reads only the library's video ids, irrespective of who watched.
CREATE INDEX IF NOT EXISTS playback_by_media ON user_playback(media_id, updated_at);
CREATE INDEX IF NOT EXISTS listed_titles ON user_watchlist(kind, title_id);
CREATE TABLE IF NOT EXISTS account_activity (
    username TEXT PRIMARY KEY, created_at REAL, last_login_at REAL, last_seen_at REAL,
    login_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS user_ready_ahead (  -- app/readyahead.py: per-account opt-in
    username TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0, acknowledged_at REAL
);
CREATE TABLE IF NOT EXISTS user_language (  -- app/language.py: the language an account's players default to
    username TEXT PRIMARY KEY, language TEXT NOT NULL, subtitle_look TEXT
);
CREATE TABLE IF NOT EXISTS user_avatar (  -- day 30 P0: the picture an account chose ("face:hue"); none: from its name
    username TEXT PRIMARY KEY, avatar TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS user_ratings (  -- day 36, app/ratings.py: "Ratings allowed"; no row: everything
    username TEXT PRIMARY KEY, level TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS user_tracks (  -- day 28 round 2: the soundtrack and subtitles an account picked in a file
    username TEXT NOT NULL,
    media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    audio TEXT, subtitle TEXT, updated_at REAL NOT NULL,
    PRIMARY KEY(username, media_id)
);
CREATE TABLE IF NOT EXISTS user_awake (  -- #110, app/asleep.py: "Go back to where I fell asleep", two rows at most
    username TEXT NOT NULL, offered INTEGER NOT NULL,  -- 0: the viewing followed; 1: the offer
    media_id INTEGER REFERENCES media(id) ON DELETE CASCADE, position REAL,  -- the place of the last press
    pressed_at REAL NOT NULL, chain INTEGER NOT NULL DEFAULT 0, last_at REAL NOT NULL,
    end_media_id INTEGER REFERENCES media(id) ON DELETE CASCADE, woke_at REAL,
    asked INTEGER NOT NULL DEFAULT 0,  -- the chain reached "Still watching?" (only an unanswered one is offered)
    PRIMARY KEY(username, offered)
);
CREATE TABLE IF NOT EXISTS ready_ahead (
    username TEXT NOT NULL, kind TEXT NOT NULL, title_id TEXT NOT NULL, season INTEGER, episode INTEGER,
    info_hash TEXT, state TEXT NOT NULL, created_at REAL NOT NULL,  -- state: fetching | primed | failed
    PRIMARY KEY(username, kind, title_id)
);
CREATE TABLE IF NOT EXISTS recommendation_feedback (
    username TEXT NOT NULL, kind TEXT NOT NULL, title_id TEXT NOT NULL,
    dismissed INTEGER NOT NULL DEFAULT 0, shown_at REAL NOT NULL DEFAULT 0,
    PRIMARY KEY(username, kind, title_id)
);
CREATE TABLE IF NOT EXISTS recommendation_slates (
    username TEXT PRIMARY KEY, generation INTEGER NOT NULL, created_at REAL NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS probe_cache (  -- app/transcode.py: ffprobe plans, kept across restarts
    cache_key TEXT PRIMARY KEY, plan TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS media_intro (
    media_id INTEGER PRIMARY KEY REFERENCES media(id) ON DELETE CASCADE,
    generation TEXT NOT NULL, season TEXT NOT NULL,
    fingerprint BLOB, chapter_start REAL, chapter_end REAL, start REAL, end REAL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS media_intro_season ON media_intro(season, created_at);
CREATE TABLE IF NOT EXISTS media_health (  -- app/health.py: last check of each file, redone when it changes
    media_id INTEGER PRIMARY KEY REFERENCES media(id) ON DELETE CASCADE,
    rel_path TEXT NOT NULL, size INTEGER NOT NULL, mtime REAL NOT NULL, version INTEGER NOT NULL,
    status TEXT NOT NULL, result TEXT NOT NULL, checked_at REAL NOT NULL  -- status: ok | warning | bad | unreadable
);
-- day-17 review (docs/SECURITY.md "PT-57"), routers/media.py ``_keep_finished``: a downloads-folder file qBittorrent
-- last said was in no unfinished download, as it was then; read only while qBittorrent doesn't answer
CREATE TABLE IF NOT EXISTS media_finished (
    media_id INTEGER PRIMARY KEY REFERENCES media(id) ON DELETE CASCADE,
    rel_path TEXT NOT NULL, size INTEGER NOT NULL, mtime REAL NOT NULL, seen_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS media_damage (  -- app/health.py: spots a player couldn't play through (damaged_at)
    media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE, at_seconds INTEGER NOT NULL,
    rel_path TEXT NOT NULL, size INTEGER NOT NULL, mtime REAL NOT NULL,  -- the file as it was when reported
    reports INTEGER NOT NULL DEFAULT 1, reported_at REAL NOT NULL,
    -- reporters: JSON list of the usernames that reported it; confirmed: two did, or the administrator (day-4 review)
    reporters TEXT NOT NULL DEFAULT '[]', confirmed INTEGER NOT NULL DEFAULT 0,
    sound INTEGER NOT NULL DEFAULT 0,  -- day 7: every report of this spot was the sound's (trigger "sound")
    PRIMARY KEY(media_id, at_seconds)
);
CREATE TABLE IF NOT EXISTS media_print (  -- app/moved.py: a file's fingerprint, to know it again when it's renamed
    media_id INTEGER PRIMARY KEY REFERENCES media(id) ON DELETE CASCADE,
    size INTEGER NOT NULL, mtime REAL NOT NULL, print TEXT NOT NULL  -- print '': this file can't be told by one
);
CREATE TABLE IF NOT EXISTS user_follows (  -- app/follow.py: shows an account follows, with its quality choice
    username TEXT NOT NULL, title_id TEXT NOT NULL, title TEXT NOT NULL, poster TEXT,
    quality TEXT NOT NULL DEFAULT '1080', max_bytes INTEGER,  -- max_bytes: per episode; NULL means any size
    backfill INTEGER NOT NULL DEFAULT 0,  -- 1: also episodes that aired before the follow ("Get missing")
    created_at REAL NOT NULL, PRIMARY KEY(username, title_id)
);
CREATE TABLE IF NOT EXISTS follow_grabs (  -- one row per followed episode the service has acted on (shared library)
    title_id TEXT NOT NULL, season INTEGER NOT NULL, episode INTEGER NOT NULL,
    state TEXT NOT NULL,  -- queued | waiting | done | removed
    info_hash TEXT, release_key TEXT, release_title TEXT, username TEXT,
    attempts INTEGER NOT NULL DEFAULT 0, next_try REAL NOT NULL DEFAULT 0, skip TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY(title_id, season, episode)
);
CREATE INDEX IF NOT EXISTS follow_grabs_hash ON follow_grabs(info_hash);
CREATE TABLE IF NOT EXISTS smart_accounts (  -- app/smartget.py: an account's one yes (or "Not now") to smart Auto-get
    username TEXT PRIMARY KEY, enabled INTEGER NOT NULL,  -- 1: keeps the shows it watches ready; 0: "Not now" or off
    decided_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS user_smart (  -- app/smartget.py: an account's choice and memory per show
    username TEXT NOT NULL, title_id TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,  -- the show switch: 0 off, 1 on
    chosen INTEGER NOT NULL DEFAULT 0,  -- 1: the person set this show's switch itself (an opt-in for this show only)
    level TEXT, mark_s INTEGER, mark_e INTEGER,  -- level: into | committed; mark: furthest episode (never back)
    next_s INTEGER, next_e INTEGER, line_season INTEGER,  -- what the sheet's one line may say (checked when read)
    seen_at REAL NOT NULL DEFAULT 0, PRIMARY KEY(username, title_id)
);
CREATE TABLE IF NOT EXISTS smart_grabs (  -- what smart Auto-get fetched, for its caps and the sheet's line (30 days)
    username TEXT NOT NULL, title_id TEXT NOT NULL, season INTEGER NOT NULL, episodes INTEGER NOT NULL,
    first_episode INTEGER NOT NULL DEFAULT 0, info_hash TEXT, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS smart_grabs_recent ON smart_grabs(username, created_at);
CREATE TABLE IF NOT EXISTS device_codes (  -- app/devicecode.py: TV sign-in codes, stored as SHA-256 digests
    device_hash TEXT PRIMARY KEY, user_hash TEXT NOT NULL UNIQUE, client TEXT NOT NULL, client_ip TEXT,
    created_at REAL NOT NULL, expires_at REAL NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',  -- pending | approved | denied
    username TEXT, decided_at REAL, last_poll REAL
);
CREATE TABLE IF NOT EXISTS player_reports (  -- day 8, app/health.py: left_reload and refused pip per device
    username TEXT NOT NULL, device TEXT NOT NULL, event TEXT NOT NULL,  -- event: left_reload | pip_refused
    count INTEGER NOT NULL DEFAULT 0, first_at REAL NOT NULL, last_at REAL NOT NULL,
    PRIMARY KEY(username, device, event)
);
-- day 14, app/health.py record_start: the players' start timings per device, kept START_DAYS (7) and at most
-- START_ROWS_PER_ACCOUNT rows an account. Account and device names: security.delete_user and the sandbox scrub
-- clear it. Day 24: the film (media_id) and the link the start measured (start_kbps), so a slow start splits into the
-- NAS's part and the network's.
CREATE TABLE IF NOT EXISTS player_starts (
    username TEXT NOT NULL, device TEXT NOT NULL, at REAL NOT NULL,
    start_answer_ms INTEGER, start_first_ms INTEGER, start_second_ms INTEGER, start_playing_ms INTEGER,
    media_id INTEGER, start_kbps INTEGER
);
CREATE INDEX IF NOT EXISTS player_starts_user_at ON player_starts(username, at);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, created_at REAL NOT NULL, username TEXT NOT NULL,
    action TEXT NOT NULL, target TEXT NOT NULL, detail TEXT
);
CREATE INDEX IF NOT EXISTS audit_action_at ON audit(action, created_at);
-- day 31, app/caretaker.py: Library actions. kind: dedupe | remux | replace | prune; state: moving | held (the
-- old copy waits in the root's .clearstream-removed folder, Undo until keep_days after ``at``) | restored (put back:
-- left alone) | cleared | purged | queued | failed | skipped (can't be set aside here). hold_rel: that copy's path
-- under the root; stamp: JSON, how it moved ({"via": "rename"} or {"via": "qbit", "hash", "save_path"}) and, after a
-- remux, the size and mtime the caretaker left at rel_path ("made").
CREATE TABLE IF NOT EXISTS caretaker_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, state TEXT NOT NULL,
    root_index INTEGER NOT NULL, rel_path TEXT NOT NULL, hold_rel TEXT, size INTEGER NOT NULL DEFAULT 0,
    label TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', stamp TEXT, at REAL NOT NULL, done_at REAL
);
CREATE INDEX IF NOT EXISTS caretaker_actions_at ON caretaker_actions(at);
-- app/fakes.py (P0 #167): hashes of copies whose file list showed a fake; the add path refuses them (409).
CREATE TABLE IF NOT EXISTS fake_copies (hash TEXT PRIMARY KEY, why TEXT NOT NULL, at REAL NOT NULL);
-- #997: hashes someone added by hand after they were listed (or judged) fakes: never listed or swept again. No account.
CREATE TABLE IF NOT EXISTS fake_overrides (hash TEXT PRIMARY KEY, at REAL NOT NULL);
-- Bugfinder #87 (docs/ANOTHER-COPY.md): a title someone asked for another copy of, so both copies stay. ``key`` is the
-- caretaker's copy key (JSON); written when the download is added, before it finishes. No account is kept.
CREATE TABLE IF NOT EXISTS kept_copies (
    key TEXT PRIMARY KEY, media_id INTEGER NOT NULL, at REAL NOT NULL
);
-- docs/LIBRARY-HEALTH.md "Switch copy" (owner: "can't remove a bad copy"): a file an administrator marked not to use,
-- for the whole household. Holds while the file is the same (path, size, mtime). No account is kept.
CREATE TABLE IF NOT EXISTS unused_copies (
    media_id INTEGER PRIMARY KEY, rel_path TEXT NOT NULL, size INTEGER NOT NULL, mtime REAL NOT NULL, at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS caretaker_pending_prune ON caretaker_actions(state, at)
    WHERE kind='prune' AND state IN ('moving','failed');
CREATE INDEX IF NOT EXISTS caretaker_prune_path ON caretaker_actions(rel_path)
    WHERE kind='prune' AND root_index=0 AND state IN ('moving','failed','held','purging');
-- app/titlepick.py: the title an administrator chose for a file ("Wrong title?"); title_id '' = none of these.
-- root_index..read_kind: what we read there. A row stays when its file goes, so the show's next episode and the film's
-- next copy still take its title. copies: for a film, which files count as its copy ('' = none but this one, NULL =
-- not decided yet or a show's row); passed 1 = taken over from another copy.
CREATE TABLE IF NOT EXISTS title_pick (
    id INTEGER PRIMARY KEY, media_id INTEGER UNIQUE REFERENCES media(id) ON DELETE SET NULL,
    root_index INTEGER NOT NULL, folder TEXT NOT NULL, name TEXT NOT NULL, read_year TEXT NOT NULL,
    read_kind TEXT NOT NULL, kind TEXT NOT NULL, title_id TEXT NOT NULL, title TEXT NOT NULL, title_year TEXT NOT NULL,
    copies TEXT, passed INTEGER NOT NULL DEFAULT 0
);
"""

# Columns added after the first release; ALTER TABLE keeps existing rows.
_COLUMNS = {
    "title_pick": {"copies": "TEXT", "passed": "INTEGER NOT NULL DEFAULT 0"},
    # generation: day 41 (docs/SECURITY.md "Day 41: a queued save belongs to one account's lifetime"): each
    # created account gets a number never used before; 0 for every account made before it
    "users": {"disabled": "INTEGER NOT NULL DEFAULT 0", "generation": "INTEGER NOT NULL DEFAULT 0"},
    "submissions": {"username": "TEXT", "rel_path": "TEXT"},  # rel_path: download location, once known
    # kind: browser | device (device-code sign-in: long sliding lifetime, Bearer allowed); client: a display name
    # moved_at, host_seen_at: day 10 review (docs/SECURITY.md "Day 10 review fixes"), nullable, unread before it
    # lan_http: day 20, PT-65 (docs/SECURITY.md "Day 20: security"): signed in over the plain-HTTP LAN port; 0 for
    # every row before it, which keeps working everywhere as before
    "sessions": {"kind": "TEXT NOT NULL DEFAULT 'browser'", "client": "TEXT", "last_seen_at": "REAL",
                 "moved_at": "REAL", "host_seen_at": "REAL", "lan_http": "INTEGER NOT NULL DEFAULT 0",
                 # day 32 (docs/SECURITY.md "Day 32: remembered accounts"): 1 for a session this device keeps beside the
                 # active one: its token is in the container cookie, and get_session refuses it until /api/auth/switch
                 # makes it the active one (the administrator's asks for the password there). 0 for every row before it.
                 "parked": "INTEGER NOT NULL DEFAULT 0",
                 # day 36 review H1 (docs/PARENTAL.md "The lock"): the most limited person seen on the device that holds
                 # this session; a switch to it asks for the key while that person's level is below this one's. It rides
                 # on the row (a token move keeps it), so a child signing out, revoking or expiring can't lift it.
                 "ratings_lock": "TEXT",
                 # day 36 round 3: the people seen on that device while this session was there (a JSON list, at most
                 # 32 names), so a level set later locks the devices the person was on (ratings.lock_seen).
                 "seen": "TEXT",
                 # day 32 r3 (docs/SECURITY.md "Day 32 r3: one device, one usable session"): the device a page's
                 # sessions belong to (a random id; NULL before r3 or off a page), when a sign-in or switch last made
                 # this one usable, and whether its cookie was issued to live until the absolute cap (no renewal).
                 "device": "TEXT", "settled_at": "REAL", "capped": "INTEGER NOT NULL DEFAULT 0"},
    # day 30: the account's subtitle look (app/language.py LOOK); NULL is the player's own
    "user_language": {"subtitle_look": "TEXT"},
    # copy_kept: bugfinder #156 1b (docs/LIBRARY-HEALTH.md "Switch copy"), nullable: when this account chose this copy
    # over another of the title ("Use again"); the player then offers a switch only on fresh evidence. copy_passed
    # (docs/LIBRARY-HEALTH.md "Switch copy"): when this account switched away from this copy; Play then passes it over
    "user_tracks": {"copy_kept": "REAL", "copy_passed": "REAL"},
    # A database made by the day-4 build before its review (media_damage is new in day 4; production never had it).
    # sound: day 7, on every database before it (production's included).
    # start (day 31, the merge desk's review of the Play P0): 1 for a "couldn't start" report (the press's own, or the
    # player's "unplayable" at the start); spots reported before it are 0, so they never steer Play (health.wont_start).
    # server_start (day 32, the lead's N-A): the server's own evidence that the copy can't start (playback-info's press
    # on a finished unreadable file), not a player's word ("unplayable" at the start): only the first lets one account's
    # report drive the caretaker's fix pass
    "media_damage": {"start": "INTEGER NOT NULL DEFAULT 0", "server_start": "INTEGER NOT NULL DEFAULT 0",
                     "reporters": "TEXT NOT NULL DEFAULT '[]'", "confirmed": "INTEGER NOT NULL DEFAULT 0",
                     "sound": "INTEGER NOT NULL DEFAULT 0"},
    # provisional: day 17 (PT-57, docs/SECURITY.md): a point first saved while qBittorrent didn't answer; it resumes
    # but doesn't open a download to its account (routers/media.py ``_member_of``) until a save the check answered
    # saved_by, saved_from: day 20 (docs/EPISODES.md "Day 20: Pick up here"), nullable: the sign-in that saved the
    # point (``sessions`` rowid, the devices list's id) and its name then ("Clearstream app on iPhone")
    # clock_offset: bugfinder #40 R2 (docs/STREAMING.md "December 23: a clock step back"), nullable: the host's wall
    # minus monotonic clock when updated_at was stamped (``saves.clock_offset``); NULL ranks it as stamped
    "user_playback": {"provisional": "INTEGER NOT NULL DEFAULT 0", "saved_by": "INTEGER", "saved_from": "TEXT",
                      "clock_offset": "REAL"},
    # day 24 (docs/STREAMING.md "Day 24: adaptive quality, first step"), nullable: production's rows before it have none
    "player_starts": {"media_id": "INTEGER", "start_kbps": "INTEGER"},
    # day 38 (docs/GET-AND-PLAY.md "Binge-ahead"), nullable: binge-ahead's own opt-in, apart from openings (enabled).
    # NULL = never asked (its once-only offer may show), 0 = not now / off, 1 = Yes; binge_at: when it was said
    "user_ready_ahead": {"binge": "INTEGER", "binge_at": "REAL"},
}


BUSY_TIMEOUT_MS = 5000  # how long a statement waits for another writer's lock before "database is locked"
POOL_IDLE = 8  # idle connections kept open; a burst opens more, which close when they are handed back
WAL_LIMIT = 64 * 1024 * 1024  # the WAL now persists: truncate it back to this size after a checkpoint
CHECKPOINT_INTERVAL = 30.0  # seconds between background PASSIVE checkpoints
IDLE_AFTER = 30.0  # no connection borrowed for this long: the WAL is truncated to zero (TRUNCATE checkpoint)
FILE_MODE = 0o600  # the database files hold session hashes and account data: owner only
# Debugging aid (round 5b): log every write that holds the write lock longer than this many milliseconds, with the
# app code that ran it. 0 (the default) turns it off and costs nothing. Set CLEARSTREAM_DB_SLOW_WRITE_MS in a sandbox
# to find who makes other writers wait; tests set this module attribute. See docs/PERFORMANCE.md "Write-lock holders".
SLOW_WRITE_MS = float(os.environ.get("CLEARSTREAM_DB_SLOW_WRITE_MS") or 0)
slow_writes: deque[dict[str, Any]] = deque(maxlen=500)  # the latest ones, for tests and sandbox reports
_WRITE_VERBS = ("INSERT", "UPDATE", "DELETE", "REPLACE")
_APP_DIR = os.path.dirname(os.path.abspath(__file__))

log = logging.getLogger("clearstream.db")


def _caller() -> str:
    """The innermost app frames outside this file: who ran the write (debug only, so the stack walk is fine)."""
    frames: list[str] = []
    frame: Any = sys._getframe(1)
    while frame is not None and len(frames) < 3:
        path = frame.f_code.co_filename
        if path.startswith(_APP_DIR) and not path.endswith(os.sep + "db.py"):
            frames.append(f"{os.path.relpath(path, _APP_DIR)}:{frame.f_code.co_name}:{frame.f_lineno}")
        frame = frame.f_back
    return " < ".join(frames) or "?"


def _slow_write(held: float, started: float, sql: str, caller: str) -> None:
    entry = {"ms": round(held * 1000, 1), "started": started, "caller": caller, "sql": " ".join(sql.split())[:120]}
    slow_writes.append(entry)
    log.warning("slow write transaction", extra=entry)


def _checkpoint_loop(ref: weakref.ref[Database], stop: threading.Event, interval: float) -> None:
    """The checkpointer thread. Holds the Database only weakly, so a dropped one (tests) ends its thread."""
    while not stop.wait(interval):
        db = ref()
        if db is None:
            return
        try:
            db.checkpoint()
        except Exception as exc:  # noqa: BLE001 - the thread must outlive any one failure: requests no longer checkpoint
            log.warning("background checkpoint failed", extra={"error": str(exc)})
        del db


class _Connection(sqlite3.Connection):
    """Remembers its cursors so each borrower's statements are finished when it hands the connection
    back. An unfinished SELECT keeps a read snapshot open, so the next borrower would read stale rows and
    its writes would fail with SQLITE_BUSY_SNAPSHOT (closing the connection used to finish them)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._cursors: list[weakref.ref[sqlite3.Cursor]] = []
        self.generation = 0
        self._held: tuple[float, float, str, str] | None = None  # SLOW_WRITE_MS: open write transaction

    def cursor(self, *args: Any, **kwargs: Any) -> Any:
        cur = super().cursor(*args, **kwargs)
        if len(self._cursors) >= 64:  # a long batch (a library scan): drop the ones already garbage-collected
            self._cursors = [ref for ref in self._cursors if ref() is not None]
        self._cursors.append(weakref.ref(cur))
        return cur

    # The C shortcuts (3.11+) create their cursor without calling cursor(); route them through it.
    def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
        cur: sqlite3.Cursor = self.cursor()
        if SLOW_WRITE_MS:
            return self._timed(cur.execute, sql, parameters)
        return cur.execute(sql, parameters)

    def executemany(self, sql: str, parameters: Any, /) -> sqlite3.Cursor:
        cur: sqlite3.Cursor = self.cursor()
        if SLOW_WRITE_MS:
            return self._timed(cur.executemany, sql, parameters)
        return cur.executemany(sql, parameters)

    def _timed(self, run: Any, sql: str, parameters: Any) -> sqlite3.Cursor:
        """SLOW_WRITE_MS only: how long this connection holds the write lock. BEGIN IMMEDIATE holds it from when
        it returns (its own wait excluded) to COMMIT/ROLLBACK; a deferred BEGIN from its first write. A write in
        autocommit mode holds it for the statement, which here includes any wait for another writer."""
        head = sql.lstrip()[:24].upper()
        started, wall = time.monotonic(), time.time()
        try:
            cur: sqlite3.Cursor = run(sql, parameters)
        except sqlite3.Error:
            if self._held is not None and not self.in_transaction:
                self._end_held()
            raise
        now = time.monotonic()
        if head.startswith("BEGIN"):
            if "IMMEDIATE" in head or "EXCLUSIVE" in head:
                self._held = (now, time.time(), sql, _caller())
        elif head.startswith(_WRITE_VERBS):
            if self.in_transaction:
                if self._held is None:
                    self._held = (started, wall, sql, _caller())
            elif (now - started) * 1000 > SLOW_WRITE_MS:
                _slow_write(now - started, wall, sql, _caller())
        elif head.startswith(("COMMIT", "END", "ROLLBACK")) and self._held is not None and not self.in_transaction:
            self._end_held()
        return cur

    def _end_held(self) -> None:
        held, self._held = self._held, None
        if held is not None and (time.monotonic() - held[0]) * 1000 > SLOW_WRITE_MS:
            _slow_write(time.monotonic() - held[0], held[1], held[2], held[3])

    def executescript(self, script: str, /) -> sqlite3.Cursor:
        cur: sqlite3.Cursor = self.cursor()
        return cur.executescript(script)

    def finish(self) -> None:
        """Ready for the next borrower: statements finished, no transaction left open, default settings."""
        cursors, self._cursors = self._cursors, []
        for ref in cursors:
            cur = ref()
            if cur is not None:
                cur.close()
        if self.in_transaction:  # an explicit BEGIN that was never committed: discarded, as close() did
            self.rollback()
        if self._held is not None:
            self._end_held()
        if self.row_factory is not sqlite3.Row:
            self.row_factory = sqlite3.Row
        sqlite3.Connection.execute(self, f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")  # callers raise or lower it


class Database:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._init_lock = threading.Lock()
        self._pool_lock = threading.Lock()
        self._idle: list[_Connection] = []
        self._generation = 0  # bumped by close(): connections from before it are closed when handed back
        self._borrowed = 0
        self._last_return = time.monotonic()
        self._checkpointer: threading.Thread | None = None
        self._stop = threading.Event()
        self._checkpoint_lock = threading.Lock()
        self._checkpoint_conn: sqlite3.Connection | None = None
        self.checkpoints: dict[str, int] = {"PASSIVE": 0, "TRUNCATE": 0}  # for tests and logs

    @property
    def path(self) -> Path:
        return self._path

    @path.setter
    def path(self, value: Path) -> None:
        self.close()  # pooled connections point at the old file
        self._path = value

    def initialize(self, owner: str = "admin") -> None:
        """Create/upgrade the schema. ``owner`` inherits the watchlist and resume positions that
        predate per-account data (they were shared by every account)."""
        with self._init_lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.secure_files()
            self.start_checkpointer()
            with self.connect() as conn:
                conn.execute("PRAGMA journal_mode=WAL")
                self.secure_files()  # the -wal and -shm files exist now (SQLite gives new ones the db's mode)
                conn.executescript(SCHEMA)
                for table, columns in _COLUMNS.items():
                    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
                    for name, ddl in columns.items():
                        if name not in existing:
                            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
                # media_id is added to older player_starts tables by the migration above.
                conn.execute("CREATE INDEX IF NOT EXISTS starts_by_media ON player_starts(media_id, at)")
                if conn.execute("SELECT 1 FROM settings WHERE key='per_account_data'").fetchone() is None:
                    conn.execute("BEGIN")
                    conn.execute(
                        "INSERT OR IGNORE INTO user_watchlist(username,title_id,kind,payload,added_at) "
                        "SELECT ?,title_id,kind,payload,added_at FROM watchlist", (owner,))
                    conn.execute(
                        "INSERT OR IGNORE INTO user_playback(username,media_id,position,duration,updated_at) "
                        "SELECT ?,media_id,position,duration,updated_at FROM playback", (owner,))
                    conn.execute("INSERT INTO settings(key,value) VALUES('per_account_data','1')")
                    conn.execute("COMMIT")
                titlepick.refresh(conn)

    def _open(self) -> _Connection:
        # check_same_thread=False: a pooled connection is used by one borrower at a time, but the borrower's
        # thread varies (the event loop, asyncio.to_thread workers, the request thread pool).
        conn = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None,
                               check_same_thread=False, factory=_Connection)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        # WAL + NORMAL: commits skip the fsync (only checkpoints sync), so a stalled disk delays
        # writers far less. A power cut can lose the last commits, never corrupt the database.
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute(f"PRAGMA journal_size_limit={WAL_LIMIT}")
        if self._checkpointer is not None and self._checkpointer.is_alive():
            conn.execute("PRAGMA wal_autocheckpoint=0")  # the checkpointer thread does it, never a request
        conn._cursors.clear()
        return conn

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Borrow a connection. Autocommit: each statement commits on its own, and an explicit BEGIN must
        COMMIT. An exception (or a missing COMMIT) rolls back whatever is uncommitted. Nested or concurrent
        borrowers (threads, coroutines) each get their own connection."""
        with self._pool_lock:
            conn = self._idle.pop() if self._idle else None
            generation = self._generation
            self._borrowed += 1
        try:
            if conn is None:
                conn = self._open()
                conn.generation = generation
            yield conn
        finally:
            if conn is not None:
                self._release(conn)
            with self._pool_lock:
                self._borrowed -= 1
                self._last_return = time.monotonic()

    def _release(self, conn: _Connection) -> None:
        try:
            conn.finish()
        except sqlite3.Error:  # closed by the borrower, or broken: don't hand it to anyone else
            with suppress(sqlite3.Error):
                conn.close()
            return
        with self._pool_lock:
            if conn.generation == self._generation and len(self._idle) < POOL_IDLE:
                self._idle.append(conn)
                return
        conn.close()

    def close(self) -> None:
        """Close the pooled connections (app shutdown). Connections still borrowed close when handed back;
        the database stays usable and opens new ones on demand."""
        self.stop_checkpointer()
        with self._pool_lock:
            idle, self._idle = self._idle, []
            self._generation += 1
        for conn in idle:
            conn.close()

    def secure_files(self) -> None:
        """Create the database file owner-only and make it, its WAL and shared memory mode 0600 (they hold
        session hashes; they used to be 0644). A file owned by someone else is left alone, with a warning."""
        if not self.path.exists():
            with suppress(FileExistsError):
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, FILE_MODE))  # empty = new db
        for suffix in ("", "-wal", "-shm", "-journal"):
            path = self.path.with_name(self.path.name + suffix)
            try:
                if path.exists() and path.stat().st_mode & 0o777 != FILE_MODE:
                    os.chmod(path, FILE_MODE)
            except OSError as exc:
                log.warning("could not make a database file owner-only", extra={"file": path.name,
                                                                                 "error": exc.__class__.__name__})

    def start_checkpointer(self, interval: float = CHECKPOINT_INTERVAL) -> None:
        """Start the background checkpoint thread (initialize() does). Connections opened from now on leave
        checkpoints to it."""
        if self._checkpointer is not None and self._checkpointer.is_alive():
            return
        self._stop = threading.Event()
        self._checkpointer = threading.Thread(target=_checkpoint_loop, args=(weakref.ref(self), self._stop, interval),
                                              name="clearstream-checkpoint", daemon=True)
        self._checkpointer.start()

    def stop_checkpointer(self) -> None:
        thread, self._checkpointer = self._checkpointer, None
        self._stop.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)
        with self._checkpoint_lock:
            conn, self._checkpoint_conn = self._checkpoint_conn, None
        if conn is not None:
            with suppress(sqlite3.Error):
                conn.close()

    def checkpoint(self, mode: str | None = None) -> tuple[int, int, int]:
        """One checkpoint on the checkpointer's own connection: (busy, WAL frames, frames checkpointed).

        PASSIVE copies what it can without waiting for anyone. Once nothing has been borrowed for IDLE_AFTER
        seconds, TRUNCATE also empties the WAL file, with no busy wait: if anyone turns up it just reports
        busy and the next round tries again.

        Day 7 (docs/PERFORMANCE.md "Day 7: server"): TRUNCATE takes the write lock first and then copies the WAL
        back and syncs the database, so a root-disk stall in that sync (up to 29 s) held up every writer. The idle
        round now runs PASSIVE first, which copies and syncs without the write lock, and TRUNCATE only when that
        copied every frame and nobody borrowed a connection meanwhile: under the lock there is then only the WAL's
        truncation. A WAL already empty is left alone (no lock taken at all, where it used to be every 30 s)."""
        with self._pool_lock:
            idle = self._borrowed == 0 and time.monotonic() - self._last_return >= IDLE_AFTER
        if mode is None and idle and self._wal_size() == 0:
            return 0, 0, 0
        mode = mode or ("TRUNCATE" if idle else "PASSIVE")
        if mode not in self.checkpoints:
            raise ValueError(f"Unknown checkpoint mode {mode}")
        with self._checkpoint_lock:
            if self._checkpoint_conn is None:
                self._checkpoint_conn = sqlite3.connect(self.path, timeout=0, isolation_level=None,
                                                        check_same_thread=False)
            conn = self._checkpoint_conn
            conn.execute("PRAGMA busy_timeout=0")
            if mode == "TRUNCATE":
                began = time.monotonic()
                busy, frames, done = conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
                with self._pool_lock:  # nobody borrowed since the round began (a stalled PASSIVE outlasts IDLE_AFTER)
                    still_idle = self._borrowed == 0 and self._last_return < began
                if busy or frames != done or not still_idle:
                    # Frames left to copy (a reader's snapshot, a new write): copying them under the write lock is
                    # what this avoids. The PASSIVE round counts; the next idle round tries again.
                    self.checkpoints["PASSIVE"] += 1
                    return int(busy), int(frames), int(done)
            started, wall = time.monotonic(), time.time()
            row = conn.execute(f"PRAGMA wal_checkpoint({mode})").fetchone()
            if SLOW_WRITE_MS and (time.monotonic() - started) * 1000 > SLOW_WRITE_MS:
                # TRUNCATE holds the write lock while it truncates the WAL (and copies any frames written since the
                # PASSIVE round, then syncs); PASSIVE takes no lock.
                _slow_write(time.monotonic() - started, wall, f"PRAGMA wal_checkpoint({mode})", "db.py:checkpoint")
        self.checkpoints[mode] += 1
        return int(row[0]), int(row[1]), int(row[2])

    def _wal_size(self) -> int:
        """The WAL file's size (0 when there is none): a stat, which needs no lock and writes nothing."""
        try:
            return self.path.with_name(self.path.name + "-wal").stat().st_size
        except OSError:
            return 0

    def ping(self) -> bool:
        try:
            with self.connect() as conn:
                conn.execute("SELECT 1").fetchone()
            return True
        except sqlite3.Error:
            return False

    def get_setting(self, key: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row["value"])

    def set_setting(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def add_setting(self, key: str, value: str) -> bool:
        """Set ``key`` only if nobody has: one of several requests at the same moment gets True."""
        with self.connect() as conn:
            return conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO NOTHING",
                                (key, value)).rowcount == 1
