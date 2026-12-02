"""Device-code sign-in for TVs (like Jellyfin Quick Connect, shaped after OAuth's device grant, RFC 8628).

A TV asks for a code pair: a secret ``device_code`` it polls with, and a short ``user_code`` ("K7Q-4M2") it shows
on screen. A signed-in person types the short code in the web app (or follows the link the TV shows), sees which
device asked, and approves or denies it. The TV's next poll then receives a long-lived, revocable device session.

Both codes are stored only as SHA-256 digests. The device code is 256 random bits, so it cannot be guessed. The
user code is short by design; it is protected by a ten-minute lifetime, a cap on how many codes can wait at once,
a per-account limit on wrong codes, and the fact that only a signed-in account can submit one. Design and
security reasoning: docs/DEVICE-SIGNIN.md.
"""

from __future__ import annotations

import contextlib
import hashlib
import secrets
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass
from ipaddress import ip_address, ip_network

from app.db import Database
from app.ratelimit import TAILNET_V6, address_key

# No 0/O, 1/I/L or U: nothing that reads two ways on a TV or sounds alike when read out.
ALPHABET = "ABCDEFGHJKMNPQRSTVWXYZ23456789"
USER_CODE_LENGTH = 6  # 30**6 = 729 million codes; at most MAX_PENDING are live at once
CODE_TTL = 600  # seconds a code stays usable (the TV contract: expires_in 600)
POLL_INTERVAL = 3  # seconds the TV waits between polls
MIN_POLL_GAP = 1.0  # polls faster than this get "slow down" (429)
MAX_PENDING = 50  # codes waiting at once, across all devices
# Day 21, PT-69 (docs/SECURITY.md "Day 21: security"): device/start needs no sign-in, and one address (Funnel makes the
# app public) kept all MAX_PENDING codes waiting, so every TV's sign-in and "Add a person" got 429. Now one address
# (ratelimit.address_key: an IPv6 /64 is one) keeps at most MAX_PENDING_PER_ADDRESS waiting, its oldest making room
# for its newest (a TV shows one code: the one it just asked for). Addresses off the home LAN and the tailnet keep at
# most MAX_PENDING_PUBLIC together, so the rest is always the home's. A code no TV has polled ends after UNPOLLED_TTL
# (a TV polls every POLL_INTERVAL from the start), so a fill costs a poll per code every few minutes too.
MAX_PENDING_PER_ADDRESS = 3
MAX_PENDING_PUBLIC = 20
UNPOLLED_TTL = 120.0
# The home: RFC1918, loopback and the tailnet. Listed, not ``is_private``, which also takes documentation and
# benchmarking ranges that are internet addresses here.
HOME_NETWORKS = (*(ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "::1/128",
                                           "100.64.0.0/10")), TAILNET_V6)
MAX_FAILURES = 10  # wrong codes one account may submit ...
FAILURE_WINDOW = 600.0  # ... within this many seconds
CLIENT_MAX = 64
# A poll's own write (a pending code's last poll, a spent code's delete) waits this long for the write lock (day 8): the
# TV polls every POLL_INTERVAL seconds, so a longer wait only piles its polls up behind a stalled disk.
POLL_WRITE_WAIT_MS = 1000


class DeviceCodeError(Exception):
    """A device-code request that cannot proceed; ``status`` is the HTTP status the API returns."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class PollBusy(Exception):
    """A pending code's poll couldn't take the write lock within POLL_WRITE_WAIT_MS (a stalled disk, day 8). Nothing
    was written; the code waits as it was."""

    def __init__(self, waited: float) -> None:
        super().__init__(f"the poll waited {waited:.1f} s for the database")
        self.waited = waited


def _busy(exc: sqlite3.OperationalError) -> bool:
    """SQLITE_BUSY, as ``security._busy`` reads it (3.11+ names the code; 3.10 says it in the message)."""
    code = getattr(exc, "sqlite_errorcode", None)
    return (code & 0xFF) == 5 if isinstance(code, int) else "database is locked" in str(exc)


@dataclass(frozen=True)
class Started:
    device_code: str
    user_code: str
    expires_in: int
    interval: int


@dataclass(frozen=True)
class Pending:
    client: str
    client_ip: str | None
    created_at: float
    expires_at: float


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def normalize(user_code: str) -> str:
    """Upper case with the dash and any spaces removed ("k7q 4m2" -> "K7Q4M2")."""
    return "".join(ch for ch in user_code.upper() if ch.isascii() and ch.isalnum())[:32]


def clean_client(client: str | None) -> str:
    """A printable device name of at most CLIENT_MAX characters (it is shown to the person approving)."""
    text = "".join(ch for ch in (client or "") if ch.isprintable()).strip()
    return (text or "Unnamed device")[:CLIENT_MAX]


def format_code(raw: str) -> str:
    return f"{raw[:3]}-{raw[3:]}"


def home_address(client_ip: str | None) -> bool:
    """Day 21, PT-69: the home LAN (RFC1918), the host itself, or the tailnet (100.64.0.0/10, TAILNET_V6). The client
    address is the proxy's X-Forwarded-For only from FORWARDED_ALLOW_IPS (app/serve.py), so Funnel can't claim one."""
    try:
        address = ip_address((client_ip or "").strip())
    except ValueError:
        return False
    if address.version == 6 and address.ipv4_mapped is not None:  # type: ignore[union-attr]
        address = address.ipv4_mapped  # type: ignore[union-attr]
    return any(address in net for net in HOME_NETWORKS)


class DeviceCodes:
    """Code pairs in SQLite (``device_codes``); a session is created by the caller once a poll succeeds."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._failures: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    # --- the TV ---
    def start(self, client: str | None, client_ip: str | None) -> Started:
        now = time.time()
        with self.db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM device_codes WHERE expires_at < ? OR (state = 'pending' AND last_poll IS NULL "
                         "AND created_at < ?)", (now, now - UNPOLLED_TTL))  # day 21, PT-69: never polled
            # Day 21, PT-69: this address's own waiting codes, oldest first; past its share the oldest go. At most
            # MAX_PENDING rows, so reading them all is cheap.
            pending = conn.execute("SELECT rowid, client_ip FROM device_codes WHERE state = 'pending' "
                                   "ORDER BY created_at, rowid").fetchall()
            key = address_key(client_ip)
            mine = [r["rowid"] for r in pending if address_key(r["client_ip"]) == key]
            kept = mine[max(0, len(mine) - MAX_PENDING_PER_ADDRESS + 1):]  # room for this one
            for rowid in mine[:len(mine) - len(kept)]:
                conn.execute("DELETE FROM device_codes WHERE rowid = ?", (rowid,))
            waiting = conn.execute("SELECT COUNT(*) FROM device_codes").fetchone()[0]
            public = None if home_address(client_ip) else len(kept) + sum(
                1 for r in pending if r["rowid"] not in mine and not home_address(r["client_ip"]))
            if waiting >= MAX_PENDING or (public is not None and public >= MAX_PENDING_PUBLIC):
                conn.execute("ROLLBACK")
                raise DeviceCodeError(429, "Too many sign-in codes are waiting. Try again in a few minutes.")
            device_code = secrets.token_urlsafe(32)
            for _ in range(8):  # a collision among <= 50 live codes out of 729 million is vanishingly rare
                raw = "".join(secrets.choice(ALPHABET) for _ in range(USER_CODE_LENGTH))
                try:
                    conn.execute(
                        "INSERT INTO device_codes(device_hash, user_hash, client, client_ip, created_at, expires_at) "
                        "VALUES(?,?,?,?,?,?)",
                        (_digest(device_code), _digest(raw), clean_client(client), client_ip, now, now + CODE_TTL),
                    )
                    break
                except sqlite3.IntegrityError:
                    continue
            else:  # pragma: no cover - needs eight collisions in a row
                conn.execute("ROLLBACK")
                raise DeviceCodeError(503, "Could not create a sign-in code. Try again.")
            conn.execute("COMMIT")
        return Started(device_code, format_code(raw), CODE_TTL, POLL_INTERVAL)

    def poll(self, device_code: str) -> tuple[str, str]:
        """The approved account and device name, once; raises DeviceCodeError while pending (428), when denied
        (403), expired or unknown (410), or polled too fast (429). A denied code is deleted when it is read.

        Day 7 review: an approved code is not deleted here, but by ``claim`` inside the transaction that writes the
        TV's session. It was deleted and committed first, so a session write the stalled disk held up (503) left the
        TV's next poll a 410 "expired": the approval was spent on a session that never existed."""
        if not device_code or len(device_code) > 128:
            raise DeviceCodeError(410, "This sign-in code has expired. Start again on the TV.")
        now = time.time()
        key = _digest(device_code)
        with self.db.connect() as conn:
            # A read first, without the write lock: an approved code goes straight on to the session write, so its
            # poll waits for a stalled writer once (the session's budget), not twice.
            row = conn.execute("SELECT * FROM device_codes WHERE device_hash = ?", (key,)).fetchone()
            if row is not None and row["state"] == "approved" and row["expires_at"] >= now:
                return str(row["username"]), str(row["client"])
            # Day 8 (docs/PERFORMANCE.md "Day 8: server"): the other answers waited the default 5 s for the write
            # lock, and in a longer disk stall answered 500 "database is locked". An answer the read already knows
            # (expired or unknown, denied) is given at once, its row removed when the lock comes within
            # POLL_WRITE_WAIT_MS (else by a later poll, or ``start``'s sweep). A pending poll records when it polled
            # (the "too fast" check): without the lock in POLL_WRITE_WAIT_MS it raises ``PollBusy`` (503, the disk's
            # words), the code untouched for the next poll.
            conn.execute(f"PRAGMA busy_timeout={POLL_WRITE_WAIT_MS}")
            if row is None or row["expires_at"] < now or row["state"] == "denied":
                if row is not None:
                    with contextlib.suppress(sqlite3.OperationalError):  # a stalled disk: a later poll removes it
                        conn.execute("DELETE FROM device_codes WHERE device_hash = ?", (key,))
                if row is not None and row["state"] == "denied" and row["expires_at"] >= now:
                    raise DeviceCodeError(403, "Sign-in was declined.")
                raise DeviceCodeError(410, "This sign-in code has expired. Start again on the TV.")
            started = time.monotonic()
            try:
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if not _busy(exc):
                    raise
                raise PollBusy(time.monotonic() - started) from exc
            row = conn.execute("SELECT * FROM device_codes WHERE device_hash = ?", (key,)).fetchone()
            if row is None or row["expires_at"] < now:
                conn.execute("DELETE FROM device_codes WHERE device_hash = ?", (key,))
                conn.execute("COMMIT")
                raise DeviceCodeError(410, "This sign-in code has expired. Start again on the TV.")
            if row["state"] == "pending":
                too_fast = row["last_poll"] is not None and now - row["last_poll"] < MIN_POLL_GAP
                conn.execute("UPDATE device_codes SET last_poll = ? WHERE device_hash = ?", (now, key))
                conn.execute("COMMIT")
                if too_fast:
                    raise DeviceCodeError(429, "Polling too fast; wait a few seconds between checks.")
                raise DeviceCodeError(428, "Waiting for approval.")
            if row["state"] == "denied":
                conn.execute("DELETE FROM device_codes WHERE device_hash = ?", (key,))
            conn.execute("COMMIT")
        if row["state"] == "denied":
            raise DeviceCodeError(403, "Sign-in was declined.")
        return str(row["username"]), str(row["client"])  # approved between the read and the lock

    def claim(self, conn: sqlite3.Connection, device_code: str, username: str) -> None:
        """Delete an approved code inside the transaction that writes its session (``AuthService.create_session``'s
        ``claim``), so a code signs in once and only together with its session. 410 when another poll took it
        first: that rolls this session back."""
        row = conn.execute("DELETE FROM device_codes WHERE device_hash = ? AND state = 'approved' RETURNING username",
                           (_digest(device_code),)).fetchone()
        if row is None or row["username"] != username:
            raise DeviceCodeError(410, "This sign-in code has expired. Start again on the TV.")

    # --- the person approving ---
    def _check_failures(self, username: str) -> None:
        now = time.monotonic()
        with self._lock:
            recent = self._failures.get(username)
            while recent and recent[0] <= now - FAILURE_WINDOW:
                recent.popleft()
            if recent and len(recent) >= MAX_FAILURES:
                raise DeviceCodeError(429, "Too many wrong codes. Wait ten minutes and try again.")

    def _fail(self, username: str) -> DeviceCodeError:
        with self._lock:
            if len(self._failures) > 10_000:
                self._failures.clear()
            self._failures.setdefault(username, deque()).append(time.monotonic())
        return DeviceCodeError(404, "That code isn’t valid. Check the code on your TV; codes expire after ten "
                                    "minutes.")

    def lookup(self, user_code: str, username: str) -> Pending:
        """The waiting request behind a typed code (to show what is being approved). Wrong codes count against
        the account's limit."""
        self._check_failures(username)
        raw = normalize(user_code)
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM device_codes WHERE user_hash = ? AND state = 'pending' "
                               "AND expires_at >= ?", (_digest(raw), time.time())).fetchone()
        if row is None or len(raw) != USER_CODE_LENGTH:
            raise self._fail(username)
        return Pending(str(row["client"]), row["client_ip"], float(row["created_at"]), float(row["expires_at"]))

    def decide(self, user_code: str, username: str, *, approve: bool) -> Pending:
        """Approve (bind to ``username``) or deny a waiting code. Each code can be decided once."""
        self._check_failures(username)
        raw = normalize(user_code)
        now = time.time()
        with self.db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM device_codes WHERE user_hash = ? AND state = 'pending' "
                               "AND expires_at >= ?", (_digest(raw), now)).fetchone()
            if row is None or len(raw) != USER_CODE_LENGTH:
                conn.execute("ROLLBACK")
                raise self._fail(username)
            conn.execute("UPDATE device_codes SET state = ?, username = ?, decided_at = ? WHERE device_hash = ?",
                         ("approved" if approve else "denied", username, now, row["device_hash"]))
            conn.execute("COMMIT")
        return Pending(str(row["client"]), row["client_ip"], float(row["created_at"]), float(row["expires_at"]))
