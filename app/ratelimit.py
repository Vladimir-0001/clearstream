"""Small in-process sliding-window rate limiter and sign-in guard (single-instance deployment, docs/SECURITY.md)."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from ipaddress import IPv6Address, ip_address, ip_network

# Day 17 (pentest PT-54, docs/SECURITY.md "Day 17: pentest cycle 17"): every tailnet node's IPv6 address sits in one /64
# of Tailscale's ULA range (fd7a:115c:a1e0:ab12:4843:cd96:<node>), so grouping by /64 made every device on the tailnet
# one address: one device past the shared read ceiling got every other device's reads (HLS fragments too) refused.
# Tailscale gives each node one address in this range, which the node can't choose, so an exact address buys no fresh
# budgets: these are kept exact, as tailnet IPv4 (100.64.0.0/10) always was.
TAILNET_V6 = ip_network("fd7a:115c:a1e0::/48")


def address_key(host: str | None) -> str:
    """The unit an address is limited as: an IPv4 address, or an IPv6 /64 (a tailnet IPv6 address exactly).

    Funnel answers over IPv6, and one subscriber line routinely gets a whole /64 (2^64 addresses), so per exact
    IPv6 address a single attacker had an unlimited supply of fresh budgets (live audit round 2). IPv4-mapped
    IPv6 (``::ffff:1.2.3.4``) counts as the IPv4 address. A tailnet node's address (``TAILNET_V6``) is its own key
    (PT-54). Anything that is not an IP (a test client's name, "unknown") is used as it is."""
    try:
        address = ip_address((host or "").strip())
    except ValueError:
        return host or "unknown"
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        if address in TAILNET_V6:
            return str(address)
        return f"{IPv6Address(int(address) >> 64 << 64)}/64"
    return str(address)


class _LRU(OrderedDict):  # type: ignore[type-arg]
    """An OrderedDict that keeps at most ``limit`` keys, dropping the least recently used: memory stays bounded
    whatever number of addresses, usernames or tokens an attacker sends."""

    def __init__(self, limit: int) -> None:
        super().__init__()
        self.limit = limit

    def touch(self, key: object, default: object) -> object:
        value = self.get(key)
        if value is None:
            value = self[key] = default
            while len(self) > self.limit:
                self.popitem(last=False)
        else:
            self.move_to_end(key)
        return value


class RateLimiter:
    def __init__(self, window_seconds: float = 60.0, max_keys: int = 10_000) -> None:
        self.window = window_seconds
        self.max_keys = max_keys
        self._hits: _LRU = _LRU(max_keys)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int) -> tuple[bool, int]:
        """Record a hit. Returns (allowed, retry_after_seconds)."""
        now = time.monotonic()
        with self._lock:
            bucket: deque[float] = self._hits.touch(key, deque())  # type: ignore[assignment]
            while bucket and bucket[0] <= now - self.window:
                bucket.popleft()
            if len(bucket) >= limit:
                return False, max(1, int(bucket[0] + self.window - now) + 1)
            bucket.append(now)
            return True, 0

    def __len__(self) -> int:
        return len(self._hits)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


@dataclass(frozen=True)
class Verdict:
    """What the guard says about one sign-in attempt. ``wait`` > 0: refuse it for that many seconds, ``reason``
    "address" (this address used its tries) or "account" (the account is paused for unfamiliar addresses).
    ``tries_left``: wrong passwords this address may still send for this name before it must wait."""

    wait: int
    tries_left: int
    reason: str = ""


class LoginGuard:
    """Wrong passwords per account, counted per client address (docs/SECURITY.md).

    A plain per-account lockout would let a stranger lock the family out by typing wrong passwords, so the
    limit is kept per (account, address): an address that got the password wrong ``per_client`` times in the
    window waits until the oldest of those ages out. Addresses are IPv4 addresses or IPv6 /64s (address_key).

    The account as a whole has a ceiling too, because an attacker with many addresses would otherwise get
    ``per_client`` guesses from each (live audit round 2: a /64 of addresses). Addresses that have signed in
    to the account before ("familiar", remembered for ``familiar_days``) are never slowed by it, so the family
    keeps signing in from home and their phones. Every other address sees:

    - a progressive delay once the account has ``delay_after`` wrong passwords in the window: each further try
      waits 2, 4, 8 ... seconds (at most ``max_delay``) after the account's last wrong password;
    - at ``per_account`` wrong passwords, a refusal until the window drains below the ceiling.

    The first time in a window that an account starts being slowed, ``failed`` reports it, so the caller can tell
    the administrator. Unknown usernames are counted exactly like real ones, so no answer reveals which exist.
    Refused attempts are neither checked nor counted, so hammering does not extend a wait. Every map is a
    bounded LRU.
    """

    def __init__(self, *, per_client: int, per_account: int, window_seconds: float, delay_after: int | None = None,
                 max_delay: float = 300.0, familiar_days: float = 60.0, max_keys: int = 10_000) -> None:
        self.per_client = per_client
        self.per_account = per_account
        self.window = window_seconds
        # One address alone is held by per_client; the delay is for many addresses guessing together.
        self.delay_after = max(per_client + 1, per_account // 2) if delay_after is None else delay_after
        self.max_delay = max_delay
        self.familiar_seconds = familiar_days * 86400.0
        self.max_keys = max_keys
        self._pairs: _LRU = _LRU(max_keys)  # (username, address key) -> wrong-password times
        self._accounts: _LRU = _LRU(max_keys)  # username -> wrong-password times, all addresses
        self._familiar: _LRU = _LRU(max_keys)  # (username, address key) -> last successful sign-in
        self._alerted: _LRU = _LRU(1024)  # username -> when the ceiling was last reported
        self._lock = threading.Lock()

    def _prune(self, hits: deque[float] | None, now: float) -> deque[float]:
        if hits is None:
            return deque()
        while hits and hits[0] <= now - self.window:
            hits.popleft()
        return hits

    def _is_familiar(self, username: str, key: str, now: float) -> bool:
        seen = self._familiar.get((username, key))
        return seen is not None and now - seen < self.familiar_seconds

    def check(self, username: str, client: str) -> Verdict:
        """May this address try a password for this account now?"""
        now = time.monotonic()
        key = address_key(client)
        with self._lock:
            pair = self._prune(self._pairs.get((username, key)), now)
            account = self._prune(self._accounts.get(username), now)
            wait, reason = 0, ""
            if len(pair) >= self.per_client:
                wait, reason = max(1, int(pair[len(pair) - self.per_client] + self.window - now) + 1), "address"
            if not self._is_familiar(username, key, now):
                failures = len(account)
                if failures >= self.per_account:
                    drain = int(account[failures - self.per_account] + self.window - now) + 1
                    if drain > wait:
                        wait, reason = max(1, drain), "account"
                elif failures >= self.delay_after:
                    delay = min(self.max_delay, 2.0 ** (failures - self.delay_after + 1))
                    pause = int(account[-1] + delay - now) + 1 if account[-1] + delay > now else 0
                    if pause > wait:
                        wait, reason = pause, "account"
            return Verdict(wait, max(0, self.per_client - len(pair)), reason)

    def retry_after(self, username: str, client: str) -> int:
        """0 when this address may try a password for this account now, else the seconds to wait."""
        return self.check(username, client).wait

    def failed(self, username: str, client: str) -> tuple[int, bool]:
        """Count a wrong password. Returns (tries left for this address, whether the account just started being
        slowed for unfamiliar addresses, the first time this window: tell the administrator)."""
        now = time.monotonic()
        key = address_key(client)
        with self._lock:
            pair: deque[float] = self._pairs.touch((username, key), deque())  # type: ignore[assignment]
            account: deque[float] = self._accounts.touch(username, deque())  # type: ignore[assignment]
            self._prune(pair, now)
            self._prune(account, now)
            pair.append(now)
            account.append(now)
            alert = False
            if len(account) >= min(self.delay_after, self.per_account):
                last = self._alerted.get(username)
                if last is None or now - last >= self.window:
                    self._alerted.touch(username, now)
                    self._alerted[username] = now
                    alert = True
            return max(0, self.per_client - len(pair)), alert

    def succeeded(self, username: str, client: str) -> None:
        """The right password clears this address's wrong tries and makes it familiar to the account; the
        account's count still runs out its window."""
        key = address_key(client)
        with self._lock:
            self._pairs.pop((username, key), None)
            self._familiar.touch((username, key), 0.0)
            self._familiar[(username, key)] = time.monotonic()

    def forgive(self, username: str, client: str) -> None:
        """Day 36 review M2: a right household PIN clears this address's wrong tries, but never makes the address
        familiar (``succeeded``): a familiar address skips the per-account ceiling, which the PIN's guessing needs."""
        with self._lock:
            self._pairs.pop((username, address_key(client)), None)

    def clear(self, username: str) -> None:
        """Day 36 round 3: forget every wrong try for this name (the household PIN's pause, when the administrator saves
        the PIN again in Settings)."""
        with self._lock:
            for pair in [p for p in self._pairs if p[0] == username]:
                self._pairs.pop(pair, None)
            self._accounts.pop(username, None)
            self._alerted.pop(username, None)

    def addresses(self, username: str) -> int:
        """How many addresses sent wrong passwords for this account in the window (for the administrator)."""
        now = time.monotonic()
        with self._lock:
            return sum(1 for (name, _), hits in self._pairs.items() if name == username and self._prune(hits, now))
