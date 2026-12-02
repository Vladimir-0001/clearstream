"""Round-2 sign-in protection: IPv6 /64 grouping, the account-wide ceiling with progressive delay, bounded maps,
the sign-in error fields, the administrator's alert, and per-session budgets only for validated tokens
(docs/SECURITY.md)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import ratelimit
from app.config import Settings
from app.ratelimit import LoginGuard, RateLimiter, address_key
from tests.conftest import ADMIN_PASSWORD, login

BAD = {"username": "admin", "password": "wrong-password"}


def at(app: object, address: str) -> TestClient:
    return TestClient(app, client=(address, 40000))  # type: ignore[arg-type]


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [10_000.0]
    monkeypatch.setattr(ratelimit.time, "monotonic", lambda: now[0])
    return now


# ----- addresses


@pytest.mark.parametrize(("host", "key"), [
    ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
    ("2001:db8:1:2:ffff:ffff:ffff:ffff", "2001:db8:1:2::/64"),
    ("2001:db8:1:3::1", "2001:db8:1:3::/64"),
    ("::ffff:203.0.113.9", "203.0.113.9"),
    ("203.0.113.9", "203.0.113.9"),
    ("testclient", "testclient"),
    ("", "unknown"),
])
def test_ipv6_is_limited_per_64(host: str, key: str) -> None:
    assert address_key(host) == key


def test_a_64_of_addresses_is_one_address_for_wrong_passwords(make_client, settings: Settings) -> None:
    # Audit round 2: every fresh IPv6 address from one /64 got a fresh 5 tries.
    app = make_client(settings.model_copy(update={"login_failures_per_client": 3})).app
    codes = [at(app, f"2001:db8:1:2::{i:x}").post("/api/auth/login", json=BAD).status_code for i in range(1, 5)]
    assert codes == [401, 401, 401, 429]
    # The neighbouring /64 (another household) is not affected.
    assert at(app, "2001:db8:1:3::1").post("/api/auth/login", json=BAD).status_code == 401


def test_a_64_shares_one_request_budget(make_client, settings: Settings) -> None:
    app = make_client(settings.model_copy(update={"rate_limit_login_per_minute": 2})).app
    codes = [at(app, f"2001:db8:9:9::{i:x}").post("/api/auth/login", json=BAD).status_code for i in range(1, 4)]
    assert codes == [401, 401, 429]
    resp = at(app, "2001:db8:9:9::99").post("/api/auth/login", json=BAD)
    assert resp.json()["reason"] == "rate" and resp.json()["retry_after"] == int(resp.headers["Retry-After"])


# ----- the account-wide ceiling


def test_many_addresses_meet_a_progressive_delay_then_the_ceiling(clock: list[float]) -> None:
    guard = LoginGuard(per_client=5, per_account=8, window_seconds=900, delay_after=4, max_delay=60)
    for i in range(4):  # four addresses, one wrong password each: no delay yet
        assert guard.check("admin", f"203.0.113.{i}").wait == 0
        guard.failed("admin", f"203.0.113.{i}")
        clock[0] += 1
    first = guard.check("admin", "198.51.100.50")
    assert first.reason == "account" and first.wait == 2  # 2 s after the last wrong password
    clock[0] += 2
    waits = []
    for i in range(4, 8):
        verdict = guard.check("admin", f"203.0.113.{i}")
        waits.append(verdict.wait)
        clock[0] += verdict.wait
        assert guard.check("admin", f"203.0.113.{i}").wait == 0
        guard.failed("admin", f"203.0.113.{i}")
    assert waits == [0, 5, 9, 17]  # doubling (plus rounding up), capped at max_delay
    ceiling = guard.check("admin", "198.51.100.51")
    assert ceiling.reason == "account" and ceiling.wait > 800, "at the ceiling: refused until the window drains"
    clock[0] += 901
    assert guard.check("admin", "198.51.100.51").wait == 0


def test_familiar_addresses_are_never_slowed(clock: list[float]) -> None:
    guard = LoginGuard(per_client=5, per_account=4, window_seconds=900, delay_after=2)
    guard.succeeded("admin", "2001:db8:aa:1::5")  # the owner's phone, signed in before
    for i in range(6):
        guard.failed("admin", f"203.0.113.{i}")
    assert guard.check("admin", "203.0.113.200").reason == "account"
    # Another address in the same /64 as the phone is the same household: still familiar.
    assert guard.check("admin", "2001:db8:aa:1::77").wait == 0
    # Familiar for 60 days, not forever.
    clock[0] += 61 * 86400
    for i in range(6):
        guard.failed("admin", f"203.0.113.{i}")
    assert guard.check("admin", "2001:db8:aa:1::5").reason == "account"


def test_familiarity_is_per_account(clock: list[float]) -> None:
    guard = LoginGuard(per_client=5, per_account=4, window_seconds=900, delay_after=2)
    guard.succeeded("rowan", "198.51.100.7")
    for i in range(6):
        guard.failed("admin", f"203.0.113.{i}")
    assert guard.check("admin", "198.51.100.7").reason == "account"


def test_the_guard_and_the_limiter_stay_bounded() -> None:
    guard = LoginGuard(per_client=5, per_account=20, window_seconds=900, max_keys=100)
    for i in range(5000):
        guard.failed(f"user{i}", f"2001:db8:{i:x}::1")
        guard.succeeded(f"user{i}", f"2001:db8:{i:x}::2")
    assert len(guard._pairs) <= 100 and len(guard._accounts) <= 100 and len(guard._familiar) <= 100
    limiter = RateLimiter(max_keys=50)
    for i in range(1000):
        limiter.hit(f"read:{i}", 10)
    assert len(limiter) == 50
    assert limiter.hit("read:999", 1)[0] is False, "the most recent keys survive"


# ----- what the sign-in form is told


def test_wrong_passwords_say_how_many_tries_are_left(make_client, settings: Settings) -> None:
    app = make_client(settings.model_copy(update={"login_failures_per_client": 3})).app
    c = at(app, "198.51.100.9")
    left = [c.post("/api/auth/login", json=BAD).json()["tries_left"] for _ in range(3)]
    assert left == [2, 1, 0]
    refused = c.post("/api/auth/login", json=BAD)
    body = refused.json()
    assert refused.status_code == 429 and body["reason"] == "address"
    assert body["retry_after"] == int(refused.headers["Retry-After"]) and 800 < body["retry_after"] <= 901
    assert body["detail"] == "Too many wrong passwords. Try again later."


def test_unknown_names_get_the_same_answers(make_client, settings: Settings) -> None:
    app = make_client(settings.model_copy(update={"login_failures_per_client": 2})).app

    def answers(username: str, address: str) -> list[tuple[int, object, object]]:
        c = at(app, address)
        out = []
        for _ in range(3):
            body = c.post("/api/auth/login", json={"username": username, "password": "wrong-password"}).json()
            out.append((body.get("tries_left"), body.get("reason"), sorted(set(body) - {"request_id"})))
        return out

    assert answers("admin", "198.51.100.1") == answers("nobody-here", "198.51.100.2")


def test_the_administrator_is_told_once_per_window(make_client, settings: Settings) -> None:
    app = make_client(settings.model_copy(update={"login_failures_per_client": 2, "login_failures_per_account": 6})).app
    admin = at(app, "198.51.100.7")
    login(admin)  # signed in before the attack (a new address would be slowed too)
    # delay_after = max(per_client + 1, per_account // 2) = 3
    for i in range(6):
        at(app, f"203.0.113.{i}").post("/api/auth/login", json=BAD)
        at(app, f"203.0.113.{i}").post("/api/auth/login", json={"username": "ghost", "password": "x" * 12})
    rows = [r for r in admin.get("/api/admin/activity").json() if r["action"] == "login-slowed"]
    assert len(rows) == 1, "once per window, and never for a name that doesn't exist"
    assert rows[0]["username"] == "security" and rows[0]["target"] == "admin"
    assert "addresses" in rows[0]["detail"]


# ----- per-session budgets only for tokens that resolved


def test_made_up_tokens_never_get_a_bucket(make_client, settings: Settings) -> None:
    app = make_client(settings.model_copy(update={"rate_limit_read_per_minute": 3})).app
    limiter = app.state.cs.limiter
    before = len(limiter)
    for i in range(50):
        TestClient(app, cookies={"cs_session": f"made-up-{i}"}).get("/api/auth/session")
    assert len(limiter) - before <= 1, "one address bucket, not one per made-up token"


def test_a_signed_in_session_keeps_its_own_budget(make_client, settings: Settings) -> None:
    app = make_client(settings.model_copy(update={"rate_limit_read_per_minute": 3})).app
    admin = TestClient(app)
    login(admin)
    # The first request after sign-in proves the token; from then on the session has its own 3 a minute,
    # while signed-out requests from the same address keep theirs.
    codes = [admin.get("/api/auth/session").status_code for _ in range(5)]
    assert codes.count(429) <= 2 and codes[0] == 200
    assert TestClient(app).get("/api/auth/session").status_code == 200


def test_right_password_still_signs_in(client: TestClient) -> None:
    resp = client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert resp.status_code == 200 and "tries_left" not in resp.json()
