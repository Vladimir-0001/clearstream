"""Password hashing, server-side sessions, CSRF tokens and the bootstrap flow.

Password hashes use stdlib scrypt (memory-hard, no native dependency):
``scrypt$<n>$<r>$<p>$<salt-b64>$<hash-b64>``.
"""

from __future__ import annotations

import base64
import contextlib
import contextvars
import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field

from app import legalhold
from app.config import Settings
from app.db import Database

log = logging.getLogger(__name__)

# Day 22, PT-76 (docs/SECURITY.md "Day 22: security"): the administrator's username while the request acts for that
# account as a member: its session doesn't administer (``deps.administers``: a TV's session, the LAN port). Set per
# request by ``deps.session_for``; work the request starts (``to_thread``, tasks) copies it; work started outside a
# request never has it. One mark instead of ~35 ``is_admin`` call sites: PT-72 had fixed one of them.
MEMBER_VIEW: ContextVar[str | None] = ContextVar("member_view", default=None)

# 2^16 (64 MiB, ~0.5 s per check on the server; round 2 measured 2^15/2^16/2^17 under 4 concurrent sign-ins,
# docs/SECURITY.md). Older hashes are upgraded at their next right password (AuthService._rehash).
SCRYPT_N = 2**16
SCRYPT_MAXMEM = 256 * 1024**2  # room to verify hashes up to 2^17
# At most this many password checks at once: each holds 64 MiB, and the thread pool has 40 threads.
_HASHING = threading.BoundedSemaphore(4)
SCRYPT_R = 8
SCRYPT_P = 1
MIN_PASSWORD_LENGTH = 12
_ADMIN_HASH_KEY = "admin_password_hash"
# SHA-256 of the administrator's password hash the sessions were signed in under (see sync_admin_credential).
_ADMIN_CREDENTIAL_KEY = "admin_credential_digest"
# Day 9 (docs/SECURITY.md "Day 9: security"): when this server first signed a session in under the __Host- cookie (a
# time.time() value, recorded once: at start-up since day 10, else by the first create_session). A plain cs_session
# over https is taken only for a session signed in before it (get_session ``legacy``).
_HOST_COOKIE_SINCE_KEY = "host_cookie_since"
# Day 10, PT-30 (docs/SECURITY.md "Day 10: PT-28 to PT-32"): the switch is marked at start-up
# (record_host_cookie_switch), a lone plain cs_session over https counts for at most this many days after it (whatever
# the session's own life), and a session that moves to __Host- gets a new token (move_to_host).
# Day 10 review (docs/SECURITY.md "Day 10 review fixes"): the new token is derived from the old one with a server key
# (settings row _HOST_MOVE_KEY_KEY), so the old one, presented again, finds the moved session and gets the same new
# token back: until the new one is first seen as __Host- (an answer lost on the way), and for MOVE_GRACE_SECONDS after
# the move in any case (a second tab, requests already under way). A session seen as __Host- over https is marked
# (sessions.host_seen_at), and a marked or moved session's own token is never again taken from a plain cookie.
LEGACY_COOKIE_DAYS = 30
MOVE_GRACE_SECONDS = 60.0
# Day 11, PT-35 (docs/SECURITY.md "Day 11: PT-33 to PT-36"): the lost-answer resend has a hard end, this many days
# after the move, however long the new token goes unseen (a member who moves his own session with a script and never
# presents the new token kept the old one tossable for the window's whole 30 days). And the window closes early, once
# no session from before the switch is left that a plain cookie could still name (AuthService._legacy_open); an "open"
# answer is reused for LEGACY_RECHECK_SECONDS (the Roku sends every request with its plain cookie).
MOVE_RESEND_DAYS = 7
LEGACY_RECHECK_SECONDS = 10.0
_HOST_MOVE_KEY_KEY = "host_move_key"
SEEN_INTERVAL = 60.0  # seconds between last-seen writes for one account
SEEN_WAIT_MS = 250  # the last-seen write is bookkeeping: it waits this long for the write lock, then is skipped
SEEN_ANSWER_WAIT = SEEN_WAIT_MS / 1000 + 0.15  # day 23: a request waits for it this long in all (a held commit)
# Sessions that last device_session_days and are extended by use: TVs, and the iPhone/Home Screen app,
# where a 12 h browser session signed people out in the middle of an episode (2026-11-17).
SLIDING = ("device", "app")
# Tokens that resolved to a live session lately, remembered in memory for the rate limiter's choice of budget
# (app/middleware.py): only a token seen valid gets a per-session bucket. Bookkeeping only, never authorization.
VALID_TOKEN_SECONDS = 60.0
VALID_TOKEN_MAX = 4096
# How long a new session's write waits for SQLite's write lock (day 7, docs/PERFORMANCE.md "Day 7: sign-in during a
# disk stall"). The root SSD stalls writes for up to 29 s, and whoever holds the lock then holds it for the stall.
# 20 s failed the 2nd-5th of five sign-ins in a 25 s stall at 20.2 s; 27 s lets them through when the stall ends,
# and still answers inside the Roku app's 30 s request limit (apps/roku/source/Http.brs) with the password check.
SESSION_WRITE_WAIT_MS = 27_000
# A sign-in ends at most this many of the session cookies its request carried (day-8 review: a browser holds one;
# PT-20's toss makes two; a page that sets hundreds gets only these deletes inside the write lock).
MAX_REPLACED = 8
# Day 9 follow-up, PT-24 (docs/SECURITY.md "Day 9: PT-24 to PT-27"): a request with several session cookies ends the
# sessions they name (settle_cookies), waiting this long for the write lock; in a disk stall the request is still
# signed out and the next one tries again. Tokens known to be dead, and each sign-in's leftovers (the cookies its
# request carried, which it ended), are remembered in memory, at most this many.
SETTLE_WAIT_MS = 1000
SETTLE_MEMORY = 4096
# A right password on an old-cost hash rewrites it (AuthService._rehash) before the session write: that write waits
# only this long for the lock, then is skipped, so a sign-in in a stall still answers inside the Roku limit (review).
REHASH_WAIT_MS = 250


class SessionWriteBusy(Exception):
    """A new session couldn't be written: another writer held the database for all of ``SESSION_WRITE_WAIT_MS``
    (a stalled disk). Nothing was written, and the session the request came with is untouched."""

    def __init__(self, waited: float) -> None:
        super().__init__(f"the session write waited {waited:.1f} s for the database")
        self.waited = waited


def _busy(exc: sqlite3.OperationalError) -> bool:
    """SQLITE_BUSY ("database is locked"): another connection held the lock past the wait. Python 3.11+ names the
    code; 3.10 (the host's test runs) only says it in the message."""
    code = getattr(exc, "sqlite_errorcode", None)
    return (code & 0xFF) == 5 if isinstance(code, int) else "database is locked" in str(exc)


def hash_password(password: str, *, n: int = SCRYPT_N, r: int = SCRYPT_R, p: int = SCRYPT_P) -> str:
    salt = os.urandom(16)
    with _HASHING:
        digest = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=SCRYPT_MAXMEM, dklen=32)
    return "$".join(
        ["scrypt", str(n), str(r), str(p), base64.b64encode(salt).decode(), base64.b64encode(digest).decode()]
    )


# Pentest PT-17 (day 7, docs/SECURITY.md "Day 7: PT-16 to PT-19"): a random salt and a random digest, made at import,
# so no first unknown name after a start pays a second scrypt. Checking a password against it costs one derivation at
# today's cost like any hash; nothing matches a random 256-bit digest.
_DUMMY_HASH = "$".join(["scrypt", str(SCRYPT_N), str(SCRYPT_R), str(SCRYPT_P),
                        base64.b64encode(os.urandom(16)).decode(), base64.b64encode(os.urandom(32)).decode()])
# Every password check costs at least one derivation at this N (``_verify_at_full_cost``). tests/conftest.py lowers it
# to the test administrator's 2^12 hash, so the suite's thousand sign-ins stay fast; test_security_d7 uses today's.
PAD_N = SCRYPT_N


def _dummy_hash() -> str:
    """A hash nobody can match, at the current cost: what an unknown username is checked against."""
    return _DUMMY_HASH


def _verify_at_full_cost(password: str, encoded: str) -> bool:
    """``verify_password``, padded so every check costs one derivation at today's cost (PT-17): a stored hash at a
    lower N (production's three accounts were 2^15 on day 7) also runs throwaway derivations for the difference, and
    one that can't be read is checked against the dummy instead, so neither answers faster than an unknown name."""
    try:
        scheme, n_text, *_ = encoded.split("$")
        n = int(n_text) if scheme == "scrypt" else None
    except ValueError:
        n = None
    if n is None:  # not a hash verify_password can match (never stored: hash_password writes every one)
        verify_password(password, _DUMMY_HASH)
        return False
    valid = verify_password(password, encoded)
    rest = PAD_N - n  # scrypt's work and memory are linear in N: pad with powers of two summing to the rest
    while rest >= 2:
        part = 1 << (rest.bit_length() - 1)
        with _HASHING:
            hashlib.scrypt(b"", salt=b"pt-17-padding", n=part, r=SCRYPT_R, p=SCRYPT_P, maxmem=SCRYPT_MAXMEM, dklen=32)
        rest -= part
    return valid


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, hash_b64 = encoded.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        with _HASHING:
            digest = hashlib.scrypt(
                password.encode(), salt=salt, n=int(n), r=int(r), p=int(p), maxmem=SCRYPT_MAXMEM, dklen=len(expected)
            )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, expected)


def needs_rehash(encoded: str) -> bool:
    """A valid scrypt hash made with a lower cost than today's (r and p are unchanged)."""
    try:
        scheme, n, *_ = encoded.split("$")
        return scheme == "scrypt" and int(n) < SCRYPT_N
    except ValueError:
        return False


def _check_password(password: str) -> None:
    if not MIN_PASSWORD_LENGTH <= len(password) <= 1024:
        raise ValueError(f"Password must be between {MIN_PASSWORD_LENGTH} and 1024 characters")


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _legacy_window(since: float, now: float) -> bool:
    """Day 10, PT-30: may a lone plain cs_session over https still count, with the __Host- switch at ``since``?"""
    return now < since + LEGACY_COOKIE_DAYS * 86400.0


def _resendable(row: sqlite3.Row, now: float) -> bool:
    """Day 10 review: may the old token of this moved session still be answered with its new one? Until the new token
    is first seen as __Host- (the move's answer may have been lost), and within MOVE_GRACE_SECONDS of the move.
    Day 11, PT-35: the first for at most MOVE_RESEND_DAYS after the move."""
    moved = row["moved_at"] or 0
    return now < moved + MOVE_GRACE_SECONDS or (row["host_seen_at"] is None
                                                and now < moved + MOVE_RESEND_DAYS * 86400.0)


def _remember(memory: OrderedDict, key: str, value: object) -> None:
    """PT-24's bookkeeping (AuthService._dead, _leftovers): newest last, at most SETTLE_MEMORY. Caller holds a lock."""
    memory[key] = value
    memory.move_to_end(key)
    while len(memory) > SETTLE_MEMORY:
        memory.popitem(last=False)


@dataclass(frozen=True)
class Session:
    username: str
    csrf_token: str
    expires_at: float
    kind: str = "browser"  # browser | app (iPhone/Home Screen app) | device (TV sign-in, docs/DEVICE-SIGNIN.md)
    bearer: bool = False  # presented as ``Authorization: Bearer``: not CSRF-prone, so no CSRF header needed
    # Day 11, PT-33/PT-34: the token digest of the row get_session resolved: a moved session's own (its new token's)
    # when the old plain cookie came, never a re-hash of the cookie as sent. Empty for a Session not from get_session.
    digest: str = field(default="", repr=False)
    # Day 20, PT-65: signed in over the plain-HTTP LAN port (sessions.lan_http): never an administrator's session.
    lan_http: bool = False


@dataclass(frozen=True)
class Remembered:
    """Day 32: a session this device keeps beside the active one (AuthService.remembered). ``token`` is the secret
    the device's own cookie holds: it never leaves the server in an answer."""

    token: str = field(repr=False)
    username: str
    kind: str
    expires_at: float


# Day 32: accounts one device remembers, the active one included. The cookie holds at most one fewer.
MAX_REMEMBERED = 6


@dataclass(frozen=True)
class DevicePlan:
    """What a write transaction settling a device's accounts decides once it holds the write lock (day 32 follow-up:
    the routes used to read the device's sessions before the lock, so two tabs settled the same stale picture).
    ``park``: tokens that stay, parked; ``end``: tokens whose sessions end; ``end_digests``: sessions ended by digest
    (the row a request resolved, Session.digest); ``target``: the parked session a switch makes the usable one."""

    park: Sequence[str] = ()
    end: Sequence[str] = ()
    end_digests: Sequence[str] = ()
    target: str | None = None


DevicePlanner = Callable[[sqlite3.Connection], "DevicePlan | None"]


def client_name(user_agent: str | None) -> str:
    """'Chrome on Windows' from a User-Agent, for the signed-in devices list (display only)."""
    ua = user_agent or ""
    browser = next((name for marker, name in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"),
                                              ("CriOS/", "Chrome"), ("Chrome/", "Chrome"), ("Safari/", "Safari"))
                    if marker in ua), "Browser")
    system = next((name for marker, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"),
                                             ("Windows", "Windows"), ("Mac OS X", "Mac"), ("CrOS", "ChromeOS"),
                                             ("Linux", "Linux"))
                   if marker in ua), "")
    # Day 10: the Android app says it runs on a TV with a "; TV" item in its details ("Clearstream-Android/0.1.0
    # (Android 15; BRAVIA; TV)", apps/android ApiClient.agentFor), so its sign-in is "Clearstream app on Android TV".
    if system == "Android" and ("; TV)" in ua or "; TV;" in ua):
        system = "Android TV"
    return f"{browser} on {system}" if system else browser


def _forget_resume_points(conn: sqlite3.Connection, username: str) -> None:
    """Day 32 review: a set-aside copy's action keeps each account's resume point in its stamp (``resume``: username,
    position, ...) so Undo can give it back. Deleting the account removes those entries with its ``user_playback`` rows,
    so a name created again never inherits them. A stamp that can't be read is left alone (one bad row never stops an
    account's deletion). Here and not in the caretaker: the caretaker imports most of the app."""
    for row in conn.execute("SELECT id, stamp FROM caretaker_actions WHERE stamp LIKE '%\"resume\"%'").fetchall():
        try:
            stamp = json.loads(row[1] or "{}")
            points = stamp.get("resume") or []
            kept = [p for p in points if not (isinstance(p, list) and p and p[0] == username)]
        except (ValueError, AttributeError, TypeError):
            continue
        if len(kept) != len(points):
            stamp["resume"] = kept
            conn.execute("UPDATE caretaker_actions SET stamp = ? WHERE id = ?", (json.dumps(stamp), row[0]))


def _forget_reports(conn: sqlite3.Connection, username: str) -> None:
    """Day 32 review (N-B): the account is removed from the spots it reported (``media_damage.reporters``), so its word
    stops steering anything, the caretaker's fix pass included. A spot left with no reporter goes, unless it was
    confirmed (only the administrator, whose confirmation adds no name, or two accounts could have: it stays
    confirmed, with the names left). A spot nobody named (the server's own) stays as it was. The list is read in Python:
    a row whose JSON can't be read is left alone, and never stops an account's deletion."""
    for row in conn.execute("SELECT media_id, at_seconds, reporters, confirmed FROM media_damage "
                            "WHERE instr(reporters, ?) > 0", (json.dumps(username),)).fetchall():
        try:
            names = json.loads(row[2])
            if not isinstance(names, list) or username not in names:
                continue
            names = [n for n in names if n != username]
        except (ValueError, TypeError):
            continue
        key = (row[0], row[1])
        if not names and not row[3]:
            conn.execute("DELETE FROM media_damage WHERE media_id = ? AND at_seconds = ?", key)
        else:
            conn.execute("UPDATE media_damage SET reporters = ? WHERE media_id = ? AND at_seconds = ?",
                         (json.dumps(names), *key))


class AuthService:
    """Administrator and member authentication backed by server-side sessions in SQLite."""

    def __init__(self, settings: Settings, db: Database) -> None:
        self.settings = settings
        self.db = db
        self.revoke_listeners = []
        # Day 32 follow-up: told the digests of sessions just parked (a parked session is no session, but it lives on):
        # media registers what a stream trusts for HLS_AUTH_TTL.
        self.park_listeners: list[Callable[[set[str]], None]] = []
        self._valid: OrderedDict[str, float] = OrderedDict()
        # Session token digest -> when its person last typed the password (in memory: a restart asks again).
        self._checked: OrderedDict[str, float] = OrderedDict()
        self._valid_lock = threading.Lock()
        # Session token digest -> the stale stamps a request is replacing. Opening a title sends ~8 requests at once;
        # each read the same stale stamp and tried the write, so a held lock made all 8 wait 250 ms and log "skipped
        # last-seen update" (production, 2026-11-21 13:07:15). Now one request per session and stamp writes.
        self._seen_claims: dict[str, tuple[float | None, float | None]] = {}
        self._host_cookie_since_recorded = False
        # PT-24 (settle_cookies): digests of tokens known to name no session (a dead token never comes back), and
        # leftover digest -> the digest of the session signed in by a request that carried it (and ended it).
        self._dead: OrderedDict[str, None] = OrderedDict()
        self._leftovers: OrderedDict[str, str] = OrderedDict()
        # Day 10 review (move_to_host): the key the moved sessions' new tokens are derived with, once read.
        self._move_key: bytes | None = None
        # Day 11, PT-34: old token digest -> the moved session's digest, for code that has only the token
        # (signin_digest; media._signin). And PT-35's early close of the plain window: the switch mark it closed for
        # (it stays closed: rows only ever get marked, move or end), and until when an "open" answer is reused.
        self._followed: OrderedDict[str, str] = OrderedDict()
        self._legacy_closed: float | None = None
        self._legacy_open_until: tuple[float, float] = (0.0, 0.0)

    def recently_valid(self, token: str) -> bool:
        """Whether this token resolved to a live session in the last minute (no database read)."""
        digest = _token_digest(token)
        with self._valid_lock:
            until = self._valid.get(digest)
            return until is not None and until > time.monotonic()

    def _remember_valid(self, token: str) -> None:
        digest = _token_digest(token)
        with self._valid_lock:
            self._valid[digest] = time.monotonic() + VALID_TOKEN_SECONDS
            self._valid.move_to_end(digest)
            while len(self._valid) > VALID_TOKEN_MAX:
                self._valid.popitem(last=False)

    def _claim_seen(self, digest: str, stamps: tuple[float | None, float | None]) -> bool:
        """Whether this request writes the session's last-seen stamp: no other request already claimed replacing the
        same stale stamps. Once the write lands the stamps differ, so the next due write is claimed again; a failed
        write drops its claim, so a later request retries."""
        with self._valid_lock:
            if self._seen_claims.get(digest) == stamps:
                return False
            if len(self._seen_claims) >= VALID_TOKEN_MAX:
                self._seen_claims.clear()  # bookkeeping only: at worst one burst writes twice
            self._seen_claims[digest] = stamps
            return True

    def _write_seen(self, username: str, digest: str, now: float, expires_at: float, mark: bool) -> bool:
        """Write a session's last-seen stamps (with a sliding session's new expiry and the __Host- mark) on a thread of
        its own, waited for at most SEEN_ANSWER_WAIT in all: whether it was written by then. Day 23 (docs/STREAMING.md
        "Day 23: server", item 1): the busy timeout bounded only the wait for the lock, so a commit the disk held in a
        host stall held the request too. A busy lock's skip is known before the answer, as before; a held commit lands
        later and keeps its claim until then."""
        done, written = threading.Event(), [False]

        def write() -> None:
            try:
                with self.db.connect() as conn:
                    try:
                        # Both rows in one short transaction: one wait for the lock instead of two.
                        conn.execute(f"PRAGMA busy_timeout={SEEN_WAIT_MS}")
                        conn.execute("BEGIN IMMEDIATE")
                        conn.execute(
                            "INSERT INTO account_activity(username, created_at, last_seen_at) VALUES(?, ?, ?) "
                            "ON CONFLICT(username) DO UPDATE SET last_seen_at = excluded.last_seen_at",
                            (username, now, now),
                        )
                        conn.execute("UPDATE sessions SET last_seen_at = ?, expires_at = ?, "
                                     "host_seen_at = COALESCE(host_seen_at, ?) WHERE token_hash = ?",
                                     (now, expires_at, now if mark else None, digest))
                        conn.execute("COMMIT")
                        written[0] = True
                    except sqlite3.OperationalError:
                        if conn.in_transaction:
                            conn.execute("ROLLBACK")
                        raise
            except Exception as exc:  # noqa: BLE001 - bookkeeping: the request has its session either way
                with self._valid_lock:
                    self._seen_claims.pop(digest, None)  # the session's next request tries again
                log.warning("skipped last-seen update", extra={"error": str(exc)})
            finally:
                done.set()

        threading.Thread(target=contextvars.copy_context().run, args=(write,), name="last-seen", daemon=True).start()
        return done.wait(SEEN_ANSWER_WAIT) and written[0]

    def _forget_valid(self) -> None:
        with self._valid_lock:
            self._valid.clear()

    # --- credential management ---
    def admin_hash(self) -> str | None:
        if self.settings.admin_password_hash is not None:
            value = self.settings.admin_password_hash.get_secret_value().strip()
            if value:
                return value
        return self.db.get_setting(_ADMIN_HASH_KEY)

    def is_configured(self) -> bool:
        return self.admin_hash() is not None

    def ensure_bootstrap_token(self) -> str | None:
        """Create a one-time setup token file when no admin password exists yet."""
        if self.is_configured():
            self._remove_bootstrap_token()
            return None
        path = self.settings.bootstrap_token_path
        if path.exists():
            return path.read_text().strip()
        path.parent.mkdir(parents=True, exist_ok=True)
        token = secrets.token_urlsafe(24)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(token + "\n")
        log.warning("admin password not configured; setup token written", extra={"token_file": str(path)})
        announce_setup(token)
        return token

    def _remove_bootstrap_token(self) -> None:
        self.settings.bootstrap_token_path.unlink(missing_ok=True)

    def complete_setup(self, bootstrap_token: str, password: str) -> bool:
        if self.is_configured():
            return False
        path = self.settings.bootstrap_token_path
        if not path.exists():
            return False
        expected = path.read_text().strip()
        if not hmac.compare_digest(expected.encode(), bootstrap_token.strip().encode()):
            return False
        self.db.set_setting(_ADMIN_HASH_KEY, hash_password(password))
        self._remove_bootstrap_token()
        self.sync_admin_credential()
        return True

    def sync_admin_credential(self) -> int:
        """Sign the administrator out everywhere when their password changed since the last start.

        The administrator's password is set outside the app (CLEARSTREAM_ADMIN_PASSWORD_HASH, read at start), so
        a change is noticed here, at start-up: a different hash ends every administrator session, including app
        and TV sessions, which would otherwise live on for months. Returns how many sessions ended."""
        encoded = self.admin_hash()
        if encoded is None:
            return 0
        digest = hashlib.sha256(encoded.encode()).hexdigest()
        previous = self.db.get_setting(_ADMIN_CREDENTIAL_KEY)
        ended = 0
        if previous is not None and not hmac.compare_digest(previous, digest):
            ended = self.destroy_user_sessions(self.settings.admin_username)
            log.warning("administrator password changed; signed out everywhere", extra={"sessions": ended})
            # Day 27 (PT-94): in the activity log too, not only the container log, which rotates. Never the hashes.
            try:
                from app.attribution import record

                record(self.db, "security", "admin-password-changed",
                       f"at start-up; {ended} administrator session{'' if ended == 1 else 's'} ended", str(ended))
            except Exception:  # start-up must never fail on the log
                log.exception("could not record the administrator password change")
        if previous != digest:
            self.db.set_setting(_ADMIN_CREDENTIAL_KEY, digest)
        return ended

    def create_user(self, username: str, password: str) -> None:
        if not username or len(username) > 128 or username != username.strip():
            raise ValueError("Invalid username")
        if username == self.settings.admin_username:
            raise ValueError("The administrator username is reserved")
        _check_password(password)
        with self.db.connect() as conn:
            if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
                raise ValueError("That username is already taken")
            conn.execute("INSERT INTO users(username, password_hash) VALUES(?, ?)",
                         (username, hash_password(password)))
            conn.execute(
                "INSERT INTO account_activity(username, created_at) VALUES(?, ?) "
                "ON CONFLICT(username) DO UPDATE SET created_at = excluded.created_at, "
                "last_login_at = NULL, last_seen_at = NULL, login_count = 0",
                (username, time.time()),
            )

    def is_admin(self, username: str) -> bool:
        """Day 22, PT-76: False for the administrator's account while this request acts for it as a member
        (``MEMBER_VIEW``: a TV's session, or the LAN port), so every view and right follows ``deps.administers``."""
        return username == self.settings.admin_username and MEMBER_VIEW.get() != username

    def account_exists(self, username: str) -> bool:
        """For the administrator's alerts only; never let it change what a sign-in answers."""
        if self.is_admin(username):
            return True
        with self.db.connect() as conn:
            return conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone() is not None

    # --- step-up re-authentication (app/stepup.py) ---
    def mark_password_checked(self, token: str) -> None:
        """This session's person just typed the account's password (sign-in or re-authentication)."""
        with self._valid_lock:
            self._checked[_token_digest(token)] = time.monotonic()
            self._checked.move_to_end(_token_digest(token))
            while len(self._checked) > VALID_TOKEN_MAX:
                self._checked.popitem(last=False)

    def password_checked_within(self, token: str | None, seconds: float) -> bool:
        if not token:
            return False
        with self._valid_lock:
            at = self._checked.get(_token_digest(token))
        return at is not None and time.monotonic() - at <= seconds

    def _member(self, username: str) -> sqlite3.Row:
        with self.db.connect() as conn:
            row = conn.execute("SELECT username, disabled FROM users WHERE username = ?", (username,)).fetchone()
        if row is None:
            raise LookupError("No such account")
        return row

    def set_password(self, username: str, password: str) -> None:
        """Replace a member's password and sign out all of their sessions (browser, app and TV). Only the
        administrator sets a member's password, from their own session, so none of the member's stay."""
        _check_password(password)
        self._member(username)
        with self.db.connect() as conn:
            conn.execute("UPDATE users SET password_hash = ? WHERE username = ?", (hash_password(password), username))
        self.destroy_user_sessions(username)

    def set_disabled(self, username: str, disabled: bool) -> None:
        self._member(username)
        with self.db.connect() as conn:
            conn.execute("UPDATE users SET disabled = ? WHERE username = ?", (int(disabled), username))
        if disabled:
            self.destroy_user_sessions(username)

    def delete_user(self, username: str) -> None:
        """Remove a member and their personal data. Download attribution is kept for the record."""
        self._member(username)
        self.destroy_user_sessions(username)  # first, through _ended: playback tokens end with them
        with self.db.connect() as conn:
            conn.execute("BEGIN")
            # Personal settings too (round-2 review): a re-created name must not inherit ready-ahead (and its
            # rights attestation), followed shows or a pending TV code. Download records are retired, not deleted
            # (attribution.retire_owner, follow_grabs/ready_ahead: see docs/SECURITY.md). Day-8 review: the player
            # reports per account and device (health.player_reports) too. Day 14 follow-up: and the start timings
            # per device (health.record_start's player_starts).
            for table in ("sessions", "user_watchlist", "user_playback", "recommendation_feedback",
                          "recommendation_slates", "account_activity", "user_ready_ahead", "user_language",
                          "user_avatar", "user_ratings", "user_tracks", "user_follows", "user_smart", "smart_accounts",
                          "smart_grabs", "device_codes", "player_reports", "player_starts", "users"):
                conn.execute(f"DELETE FROM {table} WHERE username = ?", (username,))  # noqa: S608 - fixed names
            _forget_resume_points(conn, username)  # day 32: the points kept in a set-aside's stamp for Undo go too
            _forget_reports(conn, username)  # and its reports of unplayable spots
            conn.execute("COMMIT")
        from app import language  # day 28: its remembered choice goes with its row

        language.forget(username)

    def check_credentials(self, username: str, password: str) -> bool:
        disabled = False
        if username == self.settings.admin_username:
            encoded = self.admin_hash()
        else:
            with self.db.connect() as conn:
                row = conn.execute(
                    "SELECT password_hash, disabled FROM users WHERE username = ?", (username,)
                ).fetchone()
            encoded = row["password_hash"] if row else None
            disabled = bool(row and row["disabled"])
        # An unknown name is checked against a dummy hash at today's cost, and a hash at an older, cheaper cost (the
        # family's accounts, the admin's environment hash) is padded up to it, so no answer's timing says whether
        # the name exists (PT-17). A right password on an old-cost hash then also pays _rehash below.
        valid = _verify_at_full_cost(password, encoded or _dummy_hash())
        ok = encoded is not None and valid and not disabled
        if ok and encoded is not None and needs_rehash(encoded):
            self._rehash(username, password, encoded)
        return ok

    def _rehash(self, username: str, password: str, old: str) -> None:
        """Store a hash at today's cost after a right password (round 2: N 2^15 -> 2^16). The administrator's
        hash is rewritten only when it lives in the database; one from CLEARSTREAM_ADMIN_PASSWORD_HASH stays
        as configured (regenerate it with `python -m app.cli hash-password`)."""
        admin = username == self.settings.admin_username
        env_hash = self.settings.admin_password_hash
        if admin and ((env_hash is not None and env_hash.get_secret_value().strip())
                      or self.db.get_setting(_ADMIN_HASH_KEY) != old):
            return
        new = hash_password(password)
        try:
            with self.db.connect() as conn:
                # Day 7 review: this runs before the sign-in's session write, and waited the default 5 s for the
                # lock in a stall, on top of the session's 27 s: past the Roku app's 30 s. Bookkeeping, so it waits
                # REHASH_WAIT_MS and is skipped; the next right password tries again.
                conn.execute(f"PRAGMA busy_timeout={REHASH_WAIT_MS}")
                if admin:
                    # One transaction: the new hash and its digest, so the next start doesn't sign the admin out
                    # everywhere (same password).
                    conn.execute("BEGIN IMMEDIATE")
                    for key, value in ((_ADMIN_HASH_KEY, new),
                                       (_ADMIN_CREDENTIAL_KEY, hashlib.sha256(new.encode()).hexdigest())):
                        conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) "
                                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
                    conn.execute("COMMIT")
                else:
                    conn.execute("UPDATE users SET password_hash = ? WHERE username = ? AND password_hash = ?",
                                 (new, username, old))
        except sqlite3.OperationalError as exc:  # bookkeeping: the next sign-in tries again
            log.warning("skipped password rehash", extra={"error": str(exc)})

    # --- sessions ---
    def session_ttl(self, kind: str) -> float:
        if kind in SLIDING:
            return self.settings.device_session_days * 86400.0
        return self.settings.session_ttl_hours * 3600.0

    def expiry(self, kind: str, created_at: float, now: float) -> float:
        """When a session used at ``now`` expires: its lifetime from now, but never later than the absolute cap
        from sign-in (session_max_days), so a session in daily use still asks for the password again."""
        return min(now + self.session_ttl(kind), created_at + self.settings.session_max_days * 86400.0)

    def create_session(self, username: str, *, kind: str = "browser", client: str | None = None,
                       replaces: str | Sequence[str] | None = None,
                       claim: Callable[[sqlite3.Connection], None] | None = None,
                       lan_http: bool = False, park: Sequence[str] = (),
                       plan: DevicePlanner | None = None) -> tuple[str, Session]:
        """A new session. ``replaces``: the session token the request came with (or each of them, day-8 review: up
        to MAX_REPLACED), ended in the same transaction (sign-in rotates it, against session fixation). ``claim``:
        run in the same transaction before the session is written (a TV's approved code is deleted there, day 7
        review); whatever it raises rolls the whole transaction back and is raised here. ``lan_http``: signed in over
        the plain-HTTP LAN port (middleware.lan_http): get_session then takes it only there (day 20, PT-65). ``park``
        (day 32): the sessions this device keeps beside the new one (the account that was active): parked in the same
        transaction, so no moment has two usable sessions of a device's accounts and no token is usable once parked.
        ``plan`` (day 32 follow-up): the same decision, made once the write lock is held (it reads the device's
        sessions then, so another tab's move is seen): its ``park`` and ``end`` add to ``park`` and ``replaces``.

        Raises SessionWriteBusy when the write lock stays taken for SESSION_WRITE_WAIT_MS: the transaction is
        rolled back whole, so there is no new session and the replaced one still stands."""
        token = secrets.token_urlsafe(32)
        now = time.time()
        session = Session(username, secrets.token_urlsafe(32), self.expiry(kind, now, now), kind, lan_http=lan_http)
        ended: set[str] = set()
        with self.db.connect() as conn:
            # Signing in must not fail with "database is locked" (seen live while the disk stalled): wait out
            # another writer, and take the write lock once for all the writes, not once each. Day 6: the old
            # session's delete was a write of its own before this one, with only the default 5 s wait, so a
            # writer stuck on the stalled disk turned a slow sign-in into a failed one (docs/SECURITY.md).
            conn.execute(f"PRAGMA busy_timeout={SESSION_WRITE_WAIT_MS}")
            started = time.monotonic()
            try:
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                # Only the lock wait can run out here: with the lock held, the writes below wait on the disk
                # itself, however long it takes (SQLite has no timeout for that).
                if _busy(exc):
                    raise SessionWriteBusy(time.monotonic() - started) from exc
                raise
            if claim is not None:
                claim(conn)
            # Day-8 review: every session cookie the request carried (a tossed second one beside the browser's own,
            # PT-20), not just the last of them.
            replaced = [t for t in ([replaces] if isinstance(replaces, str) else replaces or ()) if t][:MAX_REPLACED]
            planned = plan(conn) if plan is not None else None
            if planned is not None:
                replaced = list(dict.fromkeys([*replaced, *(t for t in planned.end if t)]))
                park = [*park, *planned.park]
            for old in replaced:
                rows = conn.execute("DELETE FROM sessions WHERE token_hash = ? RETURNING token_hash",
                                    (_token_digest(old),)).fetchall()
                ended |= {row[0] for row in rows}
            if not legalhold.active():  # legal hold: expired rows stay; every read checks expires_at
                conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
            parked = self._park(conn, park)
            if not self._host_cookie_since_recorded:
                # Day 9: the first session this code signs in marks the __Host- switch (kept if already there): every
                # session from here on was handed out under the name https now uses. Same transaction, no extra wait.
                conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)",
                             (_HOST_COOKIE_SINCE_KEY, repr(now)))
            conn.execute(
                "INSERT INTO sessions(token_hash, csrf_token, username, created_at, expires_at, kind, client, "
                "last_seen_at, lan_http) VALUES(?,?,?,?,?,?,?,?,?)",
                (_token_digest(token), session.csrf_token, username, now, session.expires_at, kind, client, now,
                 int(lan_http)),
            )
            conn.execute(
                "INSERT INTO account_activity(username, created_at, last_login_at, last_seen_at, login_count) "
                "VALUES(?, ?, ?, ?, 1) ON CONFLICT(username) DO UPDATE SET last_login_at = excluded.last_login_at, "
                "last_seen_at = excluded.last_seen_at, login_count = login_count + 1",
                (username, now, now, now),
            )
            conn.execute("COMMIT")
        self._host_cookie_since_recorded = True
        self._parked(parked)
        if replaced:
            self._ended(ended)  # as destroy_session: its playback tokens end with it
            # PT-24: whatever cookie this browser can't be rid of comes back beside the new one as a dead leftover of
            # this very sign-in, so settle_cookies can tell it from a fresh toss.
            new = _token_digest(token)
            with self._valid_lock:
                for old in replaced:
                    digest = _token_digest(old)
                    if digest != new:
                        _remember(self._dead, digest, None)
                        _remember(self._leftovers, digest, new)
        self._remember_valid(token)
        return token, session

    def _park(self, conn: sqlite3.Connection, tokens: Sequence[str]) -> list[str]:
        """Mark these sessions parked (inside the caller's transaction); their digests, for ``_parked`` after COMMIT."""
        digests = list(dict.fromkeys(_token_digest(t) for t in tokens if t and len(t) <= 128))[:MAX_REMEMBERED]
        if digests:
            marks = ",".join("?" * len(digests))
            conn.execute(f"UPDATE sessions SET parked = 1 WHERE token_hash IN ({marks})", digests)  # noqa: S608 - "?" only
        return digests

    def _parked(self, digests: Sequence[str]) -> None:
        """These sessions are parked now (the transaction committed): no memory may keep taking them in. The
        recently-valid memory forgets them, and so does what a stream trusts for HLS_AUTH_TTL (park_listeners):
        a just-parked token is no session for any file from this moment, not 30 s on."""
        if not digests:
            return
        with self._valid_lock:
            for digest in digests:
                self._valid.pop(digest, None)
        for listener in list(self.park_listeners):
            try:
                listener(set(digests))
            except Exception:  # a listener must never fail a switch
                log.exception("session park listener failed")

    def settle_device(self, plan: DevicePlanner) -> DevicePlan | None:
        """Day 32 follow-up: ``plan`` decides inside ONE write transaction (it reads the device's sessions after the
        lock is held, so another tab's move is seen, not overwritten) which sessions this device keeps parked and which
        end; both are done before COMMIT. None from ``plan``: nothing changed. Raises SessionWriteBusy like
        create_session. Returns what was done."""
        done: DevicePlan | None = None
        parked: list[str] = []
        ended: set[str] = set()

        def apply(conn: sqlite3.Connection) -> None:
            nonlocal done
            done = plan(conn)
            if done is None:
                return
            parked.extend(self._park(conn, done.park))
            ended.update(self._end_in(conn, done.end, done.end_digests))

        self._write(apply)
        self._after_settle(parked, ended)
        return done

    def _end_in(self, conn: sqlite3.Connection, tokens: Sequence[str], digests: Sequence[str] = ()) -> set[str]:
        found: set[str] = set()
        every = dict.fromkeys([*(_token_digest(t) for t in tokens if t and len(t) <= 128), *digests])
        for digest in every:
            found.update(r[0] for r in conn.execute(
                "DELETE FROM sessions WHERE token_hash = ? RETURNING token_hash", (digest,)))
        return found

    def _after_settle(self, parked: Sequence[str], ended: set[str]) -> None:
        self._parked(parked)
        if ended:
            with self._valid_lock:
                for digest in ended:
                    self._valid.pop(digest, None)
                    _remember(self._dead, digest, None)
            self._ended(ended)

    def switch_sessions(self, plan: DevicePlanner) -> str | None:
        """Day 32 (docs/SECURITY.md "Day 32: remembered accounts"): in ONE transaction, make the parked session
        ``plan(conn).target`` the usable one, park ``park`` (the account that was active, and the other remembered
        ones), and end ``end`` (duplicates, overflow, a cookie nothing may keep). ``plan`` runs once the write lock is
        held. The target's token, or None, nothing changed, when the plan has none or it is no longer a live parked
        session. Raises SessionWriteBusy like create_session."""
        parked: list[str] = []
        ended: set[str] = set()
        switched: str | None = None

        def swap(conn: sqlite3.Connection) -> None:
            nonlocal switched
            planned = plan(conn)
            if planned is None or planned.target is None:
                return
            digest = _token_digest(planned.target)
            row = conn.execute("SELECT 1 FROM sessions WHERE token_hash = ? AND parked = 1 AND expires_at >= ?",
                               (digest, time.time())).fetchone()
            if row is None:
                return
            conn.execute("UPDATE sessions SET parked = 0 WHERE token_hash = ?", (digest,))
            parked.extend(self._park(conn, [t for t in planned.park if t != planned.target]))
            ended.update(self._end_in(conn, [t for t in planned.end if t != planned.target],
                                      [d for d in planned.end_digests if d != digest]))
            switched = planned.target

        self._write(swap)
        self._after_settle(parked, ended)
        return switched

    def _write(self, fn: Callable[[sqlite3.Connection], None]) -> None:
        """One write transaction, waiting out another writer as create_session does (SessionWriteBusy when it stays)."""
        with self.db.connect() as conn:
            conn.execute(f"PRAGMA busy_timeout={SESSION_WRITE_WAIT_MS}")
            started = time.monotonic()
            try:
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if _busy(exc):
                    raise SessionWriteBusy(time.monotonic() - started) from exc
                raise
            try:
                fn(conn)
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    def get_session(self, token: str | None, *, bearer: bool = False, legacy: bool = False,
                    host: bool = False, lan_http: bool = False) -> Session | None:
        """The live session for a token. ``bearer``: the token came in an Authorization header, which only device
        sessions accept (browser sessions live in an HttpOnly cookie and are never handed to scripts). ``legacy``: it
        came as a lone plain ``cs_session`` over https, which only a session signed in before the __Host- switch
        accepts (day 9): any other could be a cookie another tailnet host tossed to a signed-out browser (PT-20 S5).
        Day 10 review: nor one seen as __Host- or moved to it. ``host``: it came as ``__Host-cs_session`` over https,
        which marks the session seen as __Host- (once: sessions.host_seen_at). ``lan_http``: the request came over the
        plain-HTTP LAN port (middleware.lan_http), the only place a session signed in there is taken (day 20, PT-65:
        its token crossed the LAN in clear, so it must not open the HTTPS address, which Funnel makes public)."""
        if not token or len(token) > 128:
            return None
        now = time.time()
        digest = _token_digest(token)
        with self.db.connect() as conn:
            # Members' sessions end with the account (deleted or disabled), not only on expiry.
            def read(key: str) -> list[sqlite3.Row]:
                return conn.execute(
                    "SELECT s.username, s.csrf_token, s.expires_at, s.kind, s.created_at, "
                    "s.last_seen_at AS session_seen, s.moved_at, s.host_seen_at, s.lan_http, a.last_seen_at "
                    "FROM sessions s "
                    "LEFT JOIN users u ON u.username = s.username "
                    "LEFT JOIN account_activity a ON a.username = s.username "
                    # day 32: a parked (remembered) session is no session until it is switched to
                    "WHERE s.token_hash = ? AND s.parked = 0 "
                    "AND (s.username = ? OR (u.username IS NOT NULL AND u.disabled = 0))",
                    (key, self.settings.admin_username),
                ).fetchall()  # finished, not fetchone(): a pending SELECT keeps its snapshot, and the last-seen write
                # below then fails at once (SQLITE_BUSY_SNAPSHOT) whenever anyone committed since

            rows = read(digest)
            moved = False
            if not rows and legacy:
                # PT-30 and the day-10 review: the old token of a moved session (its answer lost, a second tab, a
                # request already under way) finds it while _resendable.
                new = self._moved_to(conn, token)
                if new is not None and (rows := read(new)):
                    digest, moved = new, True
            row = rows[0] if rows else None
            if row is None or row["expires_at"] < now or (bearer and row["kind"] != "device"):
                return None
            if row["created_at"] + self.settings.session_max_days * 86400.0 < now:
                return None  # past the absolute cap (also for a row written before the cap existed)
            if row["lan_http"] and not lan_http:
                log.warning("session signed in over the plain-HTTP LAN port refused off it",
                            extra={"kind": row["kind"]})
                return None
            if legacy and moved and not _resendable(row, now):
                log.warning("plain session cookie of a session moved to the __Host- cookie refused")
                return None
            if legacy and not moved and (row["moved_at"] is not None or row["host_seen_at"] is not None):
                # Day 10 review (P1): this token is (or became) a __Host- cookie of its browser; as a plain cookie it
                # is a copy tossed at another browser.
                log.warning("plain session cookie of a session seen under the __Host- cookie refused")
                return None
            if legacy:
                since = conn.execute("SELECT value FROM settings WHERE key = ?", (_HOST_COOKIE_SINCE_KEY,)).fetchall()
                if since and (row["created_at"] or 0) >= float(since[0][0]):
                    log.warning("plain session cookie of a session signed in after the __Host- switch refused")
                    return None
                if since and not self._legacy_open(conn, float(since[0][0]), now):
                    log.warning("plain session cookie refused: the move to the __Host- cookie has ended")
                    return None
            expires_at = row["expires_at"]
            stale = now - SEEN_INTERVAL
            mark = host and not bearer and row["host_seen_at"] is None  # day 10 review: written once, with last-seen
            if mark or (row["last_seen_at"] or 0) < stale or (row["session_seen"] or 0) < stale:
                # Bookkeeping only: when the disk stalls and another writer holds the lock, the
                # request (often a video segment) must still succeed. The next request retries.
                # App and TV sessions slide: each use (at most once a minute) pushes the expiry out again.
                if row["kind"] in SLIDING:
                    expires_at = self.expiry(row["kind"], row["created_at"] or now, now)
                if not self._claim_seen(digest, (row["session_seen"], row["last_seen_at"])):
                    expires_at = row["expires_at"]  # another request of this session is writing it right now
                elif not self._write_seen(row["username"], digest, now, expires_at, mark):
                    expires_at = row["expires_at"]  # not written (yet): the expiry as stored
        self._remember_valid(token)
        if moved:
            with self._valid_lock:
                _remember(self._followed, _token_digest(token), digest)
        return Session(row["username"], row["csrf_token"], expires_at, row["kind"], bearer, digest,
                       lan_http=bool(row["lan_http"]))

    # ----- Day 10, PT-30: the move to __Host- (docs/SECURITY.md "Day 10: PT-28 to PT-32")
    #
    # Day 9 moved a session from before the switch to __Host-cs_session under the same token, so that token stayed good
    # as a lone plain cookie for the session's whole life (up to 180 days): a member who held a pre-switch token of
    # their own could toss it, as a plain cookie with Domain=, at a signed-out family browser (S5 again). Now the move
    # gives the session a new token in one write (same row: account, kind, expiry, CSRF token), so the old value names
    # nothing; the window has an end (LEGACY_COOKIE_DAYS after the switch); and the switch is marked at start-up.

    def record_host_cookie_switch(self) -> None:
        """Mark the __Host- switch now, unless it is marked already (start-up: the deploy of this code, not the first
        sign-in after it). If the database is busy, the first sign-in marks it as before."""
        try:
            with self.db.connect() as conn:
                conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)",
                             (_HOST_COOKIE_SINCE_KEY, repr(time.time())))
        except sqlite3.OperationalError as exc:
            log.warning("__Host- cookie switch not marked at start-up", extra={"error": str(exc)})
            return
        self._host_cookie_since_recorded = True

    def _legacy_open(self, conn: sqlite3.Connection, since: float, now: float) -> bool:
        """Day 11, PT-35: may a lone plain cs_session over https still count at all, with the switch marked at
        ``since``? Within LEGACY_COOKIE_DAYS of it (``_legacy_window``), and only while some live session from before
        the switch is one a plain cookie could still name: never moved nor seen as __Host-, or moved and still
        ``_resendable``. Once none is left, the window is closed for this mark and stays closed (a row only ever gets
        marked, moves or ends; a new mark, as after OPERATIONS.md's roll-forward past day 9, is checked afresh). Every
        row is still checked on its own as before; this ends the plain path as a whole, with one log line."""
        if not _legacy_window(since, now) or self._legacy_closed == since:
            return False
        if self._legacy_open_until[0] == since and time.monotonic() < self._legacy_open_until[1]:
            return True
        cap = self.settings.session_max_days * 86400.0
        rows = conn.execute("SELECT moved_at, host_seen_at FROM sessions WHERE COALESCE(created_at, 0) < ? "
                            "AND COALESCE(created_at, 0) + ? >= ? AND expires_at >= ?",
                            (since, cap, now, now)).fetchall()  # finished: see get_session's read
        if any((r["moved_at"] is None and r["host_seen_at"] is None) or (r["moved_at"] is not None
                                                                         and _resendable(r, now)) for r in rows):
            self._legacy_open_until = (since, time.monotonic() + LEGACY_RECHECK_SECONDS)
            return True
        self._legacy_closed = since
        log.warning("plain session cookie window closed early: no session from before the __Host- switch is left "
                    "to move")
        return False

    def _moved_token(self, conn: sqlite3.Connection, token: str, *, create: bool = False) -> str | None:
        """Day 10 review: the new token a move gives the session of this old one (HMAC-SHA256 with the server's move
        key, 43 characters like secrets.token_urlsafe(32)): the same every time, so a lost answer or a second tab gets
        the same cookie, and only the new token's digest is stored (as for any session). Neither the old token alone
        nor the key alone gives the new one. None when there is no key yet (nothing was ever moved) and ``create``
        is false."""
        key = self._move_key
        if key is None:
            found = conn.execute("SELECT value FROM settings WHERE key = ?", (_HOST_MOVE_KEY_KEY,)).fetchall()
            if not found and create:
                conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)",
                             (_HOST_MOVE_KEY_KEY, secrets.token_hex(32)))
                found = conn.execute("SELECT value FROM settings WHERE key = ?", (_HOST_MOVE_KEY_KEY,)).fetchall()
            if not found:
                return None
            key = self._move_key = bytes.fromhex(str(found[0][0]))
        mac = hmac.new(key, b"clearstream host move\0" + token.encode(), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()

    def _moved_to(self, conn: sqlite3.Connection, token: str) -> str | None:
        """The digest the session moved from this token would have now (whether it exists is the caller's read)."""
        fresh = self._moved_token(conn, token)
        return None if fresh is None else _token_digest(fresh)

    def signin_digest(self, token: str) -> str:
        """Day 11, PT-34: the digest of the session row this token signs in to, for code that has the token but not
        the Session (media._signin: a film's owner, the screen records): the moved session's own for an old token
        that get_session followed (or that move_to_host moved), else the token's. Before, a film started with the old
        cookie was owned by sha256(old), so no sign-out's revoke named it. From memory: get_session fills it on the
        same request, before any route runs, also after a restart."""
        digest = _token_digest(token)
        with self._valid_lock:
            return self._followed.get(digest, digest)

    def move_to_host(self, token: str) -> str | None:
        """Give the session of this plain-cookie token a new token, for its new ``__Host-`` cookie; the old one then
        names nothing by itself (its playback tokens end, as at a sign-out; the session's own sliding expiry and CSRF
        token stay). Returns the new token; the same one again for the old token of a session already moved while
        _resendable (its answer lost, a second tab: day 10 review); ``token`` itself when the database stayed busy
        (nothing moved: the caller sets no cookie, and the next start tries again); None when it names no session
        that may move (seen as __Host- already, or ended)."""
        if not token or len(token) > 128:
            return None
        old, now = _token_digest(token), time.time()
        try:
            with self.db.connect() as conn:
                conn.execute(f"PRAGMA busy_timeout={SETTLE_WAIT_MS}")
                fresh = self._moved_token(conn, token, create=True) or secrets.token_urlsafe(32)  # (always a key)
                new = _token_digest(fresh)
                # Only a session whose token was never a __Host- cookie moves (P1); the same row keeps everything.
                rows = conn.execute("UPDATE sessions SET token_hash = ?, moved_at = ? WHERE token_hash = ? "
                                    "AND moved_at IS NULL AND host_seen_at IS NULL RETURNING token_hash",
                                    (new, now, old)).fetchall()
                again = [] if rows else conn.execute(
                    "SELECT moved_at, host_seen_at FROM sessions WHERE token_hash = ? AND expires_at >= ?",
                    (new, now)).fetchall()
        except sqlite3.OperationalError as exc:
            if not _busy(exc):
                raise
            log.warning("session not moved to the __Host- cookie: database busy")
            return token
        if not rows:
            if again and again[0]["moved_at"] is not None and _resendable(again[0], now):
                log.info("moved session's new token sent again for its old token")
                self._remember_valid(fresh)
                return fresh
            return None
        with self._valid_lock:
            _remember(self._dead, old, None)
            _remember(self._followed, old, new)  # day 11: a request of the old token already let in (signin_digest)
            checked = self._checked.pop(old, None)
            if checked is not None:
                self._checked[new] = checked  # the password typed lately stays typed (step-up)
            for leftover, winner in list(self._leftovers.items()):
                if winner == old:
                    self._leftovers[leftover] = new
        self._ended({old})
        self._remember_valid(fresh)
        log.info("session moved to the __Host- cookie under a new token")
        return fresh

    def list_sessions(self, username: str, current: str | None, *,
                      digest: str | None = None) -> list[dict[str, object]]:
        """An account's signed-in browsers and devices: the current one, then by most recent use. ``id`` is the
        row id (for revoking); token digests never leave the server. ``digest``: the asking Session's (day 11, PT-33:
        a moved session asked with its old cookie is "this one" too), else the hash of ``current``."""
        current_hash = digest or (_token_digest(current) if current else "")
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT rowid AS id, token_hash, kind, client, created_at, expires_at, last_seen_at FROM sessions "
                "WHERE username = ? AND expires_at >= ? ORDER BY COALESCE(last_seen_at, created_at) DESC",
                (username, time.time()),
            ).fetchall()
        fallback = {"device": "TV", "app": "Clearstream app", "browser": "Browser"}
        found = [{"id": r["id"], "kind": r["kind"], "client": r["client"] or fallback.get(r["kind"], "Browser"),
                  "created_at": r["created_at"], "last_seen_at": r["last_seen_at"] or r["created_at"],
                  "expires_at": r["expires_at"], "current": r["token_hash"] == current_hash} for r in rows]
        return sorted(found, key=lambda r: not r["current"])  # stable: the rest stay newest first

    # Every way a session ends goes through _ended, so what was handed out under it ends too: listeners get the
    # ended sessions' token digests (sha256 hex), or None for "all of them". Streaming registers one so that
    # signing out also revokes that session's playback tokens (audit round 2: they lived 6 h after sign-out).
    revoke_listeners: list[Callable[[set[str] | None], None]]

    def _ended(self, digests: set[str] | None) -> None:
        self._forget_valid()
        with self._valid_lock:
            for digest in digests if digests is not None else list(self._checked):
                self._checked.pop(digest, None)
        if digests == set():
            return
        for listener in list(getattr(self, "revoke_listeners", ())):
            try:
                listener(digests)
            except Exception:  # a listener must never stop a sign-out
                log.exception("session revoke listener failed")

    def _delete_sessions(self, where: str, args: tuple[object, ...]) -> set[str]:
        with self.db.connect() as conn:
            rows = conn.execute(f"DELETE FROM sessions WHERE {where} RETURNING token_hash", args).fetchall()  # noqa: S608
        ended = {row[0] for row in rows}
        self._ended(ended)
        return ended

    def revoke_session(self, username: str, session_id: int) -> bool:
        return bool(self._delete_sessions("rowid = ? AND username = ?", (session_id, username)))

    def revoke_other_sessions(self, username: str, current: str | None, *, digest: str | None = None) -> int:
        """Sign an account out everywhere except the session making the request; returns how many ended.
        ``digest``: the asking Session's (day 11, PT-33: asked with the old cookie of a moved session, the hash of
        the cookie named no row, so the asking device was signed out too), else the hash of ``current``."""
        keep = digest or (_token_digest(current) if current else "")
        return len(self._delete_sessions("username = ? AND token_hash != ?", (username, keep)))

    def end_session(self, digest: str) -> None:
        """Day 11, PT-33: sign out the session row a request resolved (Session.digest), as a sign-out does."""
        if digest:
            self._delete_sessions("token_hash = ?", (digest,))

    def destroy_session(self, token: str | None) -> None:
        """Sign out the session of this token. Day 11 (docs/SECURITY.md "Day 11: server"): also the session moved from
        it to ``__Host-`` (``move_to_host``) while the old token still finds that session (``_resendable``: its new
        token not yet seen as ``__Host-``, or within MOVE_GRACE_SECONDS of the move), as ``get_session`` lets it in.
        It deleted only the old digest, which names nothing after the move, so the sign-out ended nothing and the
        browser that holds the new cookie stayed signed in. Past the grace the old token signs nobody out, as it signs
        nobody in (a tossed old cookie must not end its owner's session)."""
        if not token or len(token) > 128:
            return
        now = time.time()
        with self.db.connect() as conn:
            moved = self._moved_to(conn, token)
        if moved is None:
            self._delete_sessions("token_hash = ?", (_token_digest(token),))
            return
        # Day 11, PT-35: the same rule as _resendable, with its hard end.
        self._delete_sessions("token_hash = ? OR (token_hash = ? AND moved_at IS NOT NULL "
                              "AND (? < moved_at + ? OR (host_seen_at IS NULL AND ? < moved_at + ?)))",
                              (_token_digest(token), moved, now, MOVE_GRACE_SECONDS, now,
                               MOVE_RESEND_DAYS * 86400.0))

    def destroy_user_sessions(self, username: str) -> int:
        return len(self._delete_sessions("username = ?", (username,)))

    def destroy_all_sessions(self) -> None:
        with self.db.connect() as conn:
            conn.execute("DELETE FROM sessions")
        self._ended(None)

    # ----- Day 9 follow-up, PT-24: several session cookies on one request (docs/SECURITY.md "Day 9: PT-24 to PT-27")
    #
    # A page elsewhere on the tailnet's site can give a browser a session cookie no deletion reaches (a nameless
    # "=cs_session=<token>", or a Partitioned one; both arrive as cs_session=<token>). Day 8 signed such a request out
    # and its deletions removed the browser's own cookie and kept the page's: the next request was the page's account
    # (a swap), and every sign-in after that was signed out again (a loop). Now every live session such a request
    # names ends, so whatever survives names nobody. And when exactly one is live and every other is a leftover of that
    # session's own sign-in, it is the request's session, which ends the loop. A fresh toss is nobody's leftover.

    def settle_cookies(self, tokens: Sequence[str], *, legacy: bool = False) -> str | None:
        """The session token of a request that carried these cookie values (of one name), or None.

        Exactly one live, and every other value a leftover of its sign-in (create_session ended it; that sign-in's
        request carried it): that one. Otherwise None, and every live session among the first MAX_REPLACED values
        ends. ``legacy``: plain cookies over https, where only a session from before the __Host- switch counts
        (get_session); a later one is a toss (PT-20's S5) and ends too."""
        values = list(dict.fromkeys(t for t in tokens if t))
        if len(values) <= 1:
            return values[0] if values else None
        examined = {_token_digest(t): t for t in values[:MAX_REPLACED] if len(t) <= 128}
        now = time.monotonic()
        with self._valid_lock:
            unknown = [d for d in examined if d not in self._dead]
            seen = not legacy and all(self._valid.get(d, 0.0) > now for d in unknown)
        # Each request of a browser holding a leftover comes here: from memory once it is known, no database read.
        live = dict.fromkeys(unknown, True) if seen else self._live(unknown, legacy=legacy)
        eligible = [d for d, ok in live.items() if ok]
        if len(values) <= MAX_REPLACED and len(live) == 1 and len(eligible) == 1:
            winner = eligible[0]
            with self._valid_lock:
                proven = all(self._leftovers.get(d) == winner for d in examined if d != winner)
            if proven:
                return examined[winner]
        with self._valid_lock:
            for digest in unknown:
                if digest not in live:
                    _remember(self._dead, digest, None)
        self._end(list(live))
        return None

    def end_cookie_sessions(self, tokens: Sequence[str]) -> None:
        """End the sessions these cookie values name (the plain ones beside a ``__Host-`` one, which wins: tossed, or
        this browser's own from before the switch). At most MAX_REPLACED; nothing to do for values known dead."""
        digests = list(dict.fromkeys(_token_digest(t) for t in tokens if t and len(t) <= 128))[:MAX_REPLACED]
        with self._valid_lock:
            digests = [d for d in digests if d not in self._dead]
        self._end(digests)

    def _live(self, digests: Sequence[str], *, legacy: bool) -> dict[str, bool]:
        """Of these token digests, the live sessions' (as get_session finds them), each with whether it counts for a
        plain cookie over https when ``legacy`` (signed in before the __Host- switch, and, day 10 review, never seen as
        nor moved to __Host-). One read, no write."""
        if not digests:
            return {}
        now = time.time()
        marks = ",".join("?" * len(digests))
        with self.db.connect() as conn:
            # Only "?" placeholders are joined in, never a value.
            query = ("SELECT s.token_hash, s.created_at, s.moved_at, s.host_seen_at FROM sessions s "  # noqa: S608
                     "LEFT JOIN users u ON u.username = s.username "
                     f"WHERE s.token_hash IN ({marks}) AND s.expires_at >= ? "
                     "AND (s.username = ? OR (u.username IS NOT NULL AND u.disabled = 0))")
            rows = conn.execute(query, (*digests, now, self.settings.admin_username)).fetchall()
            since = None
            if legacy and rows:
                found = conn.execute("SELECT value FROM settings WHERE key = ?", (_HOST_COOKIE_SINCE_KEY,)).fetchall()
                since = float(found[0][0]) if found else None
            window = since is not None and self._legacy_open(conn, since, now)  # day 11: also its early close
        cap = self.settings.session_max_days * 86400.0
        return {r["token_hash"]: not legacy or (r["moved_at"] is None and r["host_seen_at"] is None and (
                    since is None or ((r["created_at"] or 0) < since and window)))
                for r in rows if (r["created_at"] or 0) + cap >= now}

    def remembered(self, tokens: Sequence[str], *, parked: bool | None, lan_http: bool = False,
                   conn: sqlite3.Connection | None = None) -> list[Remembered]:
        """Day 32 (docs/SECURITY.md "Day 32: remembered accounts"): of these session tokens, the ones a device may
        keep as another account to switch to, in the order given, one per account. A token counts as ``get_session``
        would let it in (live, inside the absolute cap, its account not disabled, a LAN-port session only on the LAN
        port) and is a browser or app session, never a TV's (``device``). ``parked``: the sessions kept beside the
        active one (the container cookie's), or, False, the one in the session cookie: a token only counts in its own
        place, so a parked token is never "the active account" and an active one is never a tile. One read, no write:
        it neither slides nor marks anything; ``get_session`` does that when the account is switched to. ``parked``
        None: either place (a write transaction settling a device's accounts takes every session the request names, as
        another tab may have just moved one); ``conn``: read inside that caller's transaction, not on a connection of
        its own (day 32 follow-up: what the transaction decides on is what it commits over)."""
        unique = list(dict.fromkeys(t for t in tokens if t and len(t) <= 128))[:MAX_REPLACED]
        if not unique:
            return []
        now = time.time()
        marks = ",".join("?" * len(unique))
        # Only "?" placeholders are joined in, never a value.
        query = ("SELECT s.token_hash, s.username, s.kind, s.created_at, s.expires_at, s.lan_http "  # noqa: S608
                 "FROM sessions s LEFT JOIN users u ON u.username = s.username "
                 f"WHERE s.token_hash IN ({marks}) AND s.expires_at >= ? AND s.kind != 'device' "
                 f"{'' if parked is None else 'AND s.parked = ' + str(int(parked))} "
                 "AND (s.username = ? OR (u.username IS NOT NULL AND u.disabled = 0))")
        args = (*(_token_digest(t) for t in unique), now, self.settings.admin_username)
        if conn is not None:
            found = {r["token_hash"]: r for r in conn.execute(query, args).fetchall()}
        else:
            with self.db.connect() as own:
                found = {r["token_hash"]: r for r in own.execute(query, args).fetchall()}
        cap = self.settings.session_max_days * 86400.0
        out: list[Remembered] = []
        names: set[str] = set()
        for token in unique:
            row = found.get(_token_digest(token))
            if (row is None or (row["created_at"] or 0) + cap < now or (row["lan_http"] and not lan_http)
                    or row["username"] in names):
                continue
            names.add(row["username"])
            out.append(Remembered(token, row["username"], row["kind"], row["expires_at"]))
        return out

    def _end(self, digests: Sequence[str]) -> None:
        if not digests:
            return
        marks = ",".join("?" * len(digests))
        try:
            with self.db.connect() as conn:
                conn.execute(f"PRAGMA busy_timeout={SETTLE_WAIT_MS}")
                rows = conn.execute(f"DELETE FROM sessions WHERE token_hash IN ({marks}) RETURNING token_hash",  # noqa: S608
                                    tuple(digests)).fetchall()
        except sqlite3.OperationalError as exc:
            if not _busy(exc):
                raise
            # The request is signed out all the same, and its next request tries again (nothing remembered dead).
            log.warning("sessions of a request with several session cookies not ended: database busy")
            return
        with self._valid_lock:
            for digest in digests:
                _remember(self._dead, digest, None)
        ended = {row[0] for row in rows}
        if ended:
            log.warning("sessions named by a request with several session cookies ended", extra={"count": len(ended)})
            self._ended(ended)


def announce_setup(token: str) -> None:
    """Day 31 (docs/SECURITY.md "Day 31: the set-up link in the log"; the lead's decision): the set-up link, its token
    in the URL's fragment (a browser never sends it, so no access log keeps it), printed once to the container's own
    log, beside the file, when a new install writes its token: Portainer, Synology and Unraid show `docker logs` with no
    terminal. Never again: only the start that creates the file prints it, and the file goes once the administrator
    exists. Whoever can read the container's log can read its config folder too, so nobody new learns it. Printed, not
    logged: the app's log never carries a secret (its JSON lines are kept and shipped)."""
    # The address: the compose file publishes the app on the NAS itself only (127.0.0.1) by default, so a printed
    # "http://<this NAS>:8000" wouldn't open from another device (the review of #395, N4). A closed or broken stderr
    # never stops a start: the file has the token (N3).
    with contextlib.suppress(OSError, ValueError):  # ValueError: a closed stream
        print(f"Clearstream: to set it up, open Clearstream's address followed by /#/setup?token={token} (with the "
              "compose file's defaults that is http://127.0.0.1:8000, on the NAS itself; from another device, the "
              f"address you gave it, such as Tailscale's), or paste this token on the set-up page: {token}. It works "
              "once.", file=sys.stderr, flush=True)
