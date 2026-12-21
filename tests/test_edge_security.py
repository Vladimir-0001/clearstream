"""Who the client is behind the proxy, sign-in and request rate limits, body limits, HSTS (docs/SECURITY.md)."""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app import middleware, ratelimit, security
from app.config import Settings
from app.ratelimit import LoginGuard
from tests.conftest import ADMIN_PASSWORD, FakeQbit, login, make_torrent
from tests.test_accounts import MEMBER_PASSWORD, create, member

GATEWAY = "172.18.0.1"  # the Docker network gateway: where Tailscale Serve's requests come from


def sign_in(app: object, address: str, password: str = ADMIN_PASSWORD, username: str = "admin", **kw: object):
    c = TestClient(app, client=(address, 40000), **kw)  # type: ignore[arg-type]
    return c, c.post("/api/auth/login", json={"username": username, "password": password})


# ----- the client address and scheme behind the proxy (uvicorn --proxy-headers, as in the Dockerfile)


def behind_proxy(make_client: Callable[[Settings], TestClient], settings: Settings, **update: object):
    app = make_client(settings.model_copy(update=update)).app
    return ProxyHeadersMiddleware(app, trusted_hosts=GATEWAY)


def test_sign_in_limits_follow_the_visitor_not_the_proxy(make_client, settings: Settings) -> None:
    # Audit 2026-11-17: every request came from the Docker gateway, so one stranger's 10 tries a minute
    # locked the whole family out of sign-in.
    app = behind_proxy(make_client, settings, rate_limit_login_per_minute=2)
    proxy = TestClient(app, client=(GATEWAY, 40000))
    stranger = {"X-Forwarded-For": "203.0.113.9", "X-Forwarded-Proto": "https"}
    family = {"X-Forwarded-For": "198.51.100.7", "X-Forwarded-Proto": "https"}
    bad = {"username": "admin", "password": "wrong-password"}
    assert [proxy.post("/api/auth/login", json=bad, headers=stranger).status_code for _ in range(3)] == [401, 401, 429]
    ok = proxy.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}, headers=family)
    assert ok.status_code == 200


def test_forwarded_headers_from_anyone_else_are_ignored(make_client, settings: Settings) -> None:
    app = behind_proxy(make_client, settings, rate_limit_login_per_minute=2)
    lan = TestClient(app, client=("192.168.1.19", 40000))
    bad = {"username": "admin", "password": "wrong-password"}
    codes = [lan.post("/api/auth/login", json=bad, headers={"X-Forwarded-For": f"203.0.113.{i}"}).status_code
             for i in range(3)]
    assert codes == [401, 401, 429], "a made-up X-Forwarded-For must not buy a fresh budget"


def test_https_through_the_proxy_gives_https_links_hsts_and_secure_cookies(make_client, settings: Settings) -> None:
    app = behind_proxy(make_client, settings)
    proxy = TestClient(app, base_url="http://clearstream.example.ts.net", client=(GATEWAY, 40000))
    https = {"X-Forwarded-For": "198.51.100.7", "X-Forwarded-Proto": "https"}
    d = proxy.post("/api/auth/device/start", json={"client": "Clearstream TV"}, headers=https).json()
    assert d["verification_uri"] == "https://clearstream.example.ts.net/#link"
    assert d["verification_uri_complete"].startswith("https://clearstream.example.ts.net/#link?code=")
    resp = proxy.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}, headers=https)
    assert "secure" in resp.headers["set-cookie"].lower()
    assert resp.headers["strict-transport-security"] == "max-age=31536000"
    # The TV is shown the address that asked, not the proxy's.
    with proxy.app.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        assert conn.execute("SELECT client_ip FROM device_codes").fetchone()[0] == "198.51.100.7"
    # The same proxy claiming https from an untrusted peer changes nothing.
    other = TestClient(app, base_url="http://192.168.1.13:8000", client=("192.168.1.19", 40000))
    d = other.post("/api/auth/device/start", json={"client": "TV"}, headers=https).json()
    # Day 20, PT-66: still plain http (a believed claim would give https://192.168.1.13:8000), so the TV shows the app's
    # HTTPS address rather than its own.
    assert d["verification_uri"] == f"{settings.public_origins[0]}/#link"


# ----- wrong passwords: per account and address, never a family-wide lockout


@pytest.fixture
def guarded(make_client, settings: Settings):
    return make_client(settings.model_copy(update={"login_failures_per_client": 3, "login_failures_per_account": 5}))


def test_wrong_passwords_lock_out_only_that_address(guarded: TestClient) -> None:
    attacker = TestClient(guarded.app, client=("203.0.113.9", 40000))
    bad = {"username": "admin", "password": "wrong-password"}
    assert [attacker.post("/api/auth/login", json=bad).status_code for _ in range(3)] == [401, 401, 401]
    refused = attacker.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert refused.status_code == 429, "after 3 wrong tries this address waits, even with the right password"
    assert 800 < int(refused.headers["Retry-After"]) <= 901  # the 15-minute window, not forever
    # The owner, anywhere else, signs straight in.
    assert sign_in(guarded.app, "198.51.100.7")[1].status_code == 200
    # Unknown names are counted the same way, so the limit doesn't reveal which accounts exist.
    ghost = {"username": "nobody", "password": "wrong-password"}
    assert [attacker.post("/api/auth/login", json=ghost).status_code for _ in range(4)] == [401, 401, 401, 429]


def test_an_account_under_attack_still_lets_the_family_in(guarded: TestClient) -> None:
    # Round 2: many addresses guessing together now meet an account-wide ceiling. Addresses that signed in
    # before are never slowed by it, so the family keeps getting in.
    assert sign_in(guarded.app, "198.51.100.7")[1].status_code == 200  # home, last week
    bad = {"username": "admin", "password": "wrong-password"}
    bots = [TestClient(guarded.app, client=(f"203.0.113.{i}", 40000)) for i in range(5)]
    codes = [bot.post("/api/auth/login", json=bad).status_code for bot in bots]
    assert codes[:4] == [401] * 4 and codes[4] == 429, "after 4 account-wide wrong passwords: progressive delay"
    newcomer = TestClient(guarded.app, client=("203.0.113.200", 40000))
    assert newcomer.post("/api/auth/login", json=bad).json()["reason"] == "account"
    assert sign_in(guarded.app, "198.51.100.7")[1].status_code == 200


def test_the_right_password_clears_that_addresss_wrong_tries(guarded: TestClient) -> None:
    home = TestClient(guarded.app, client=("198.51.100.7", 40000))
    bad = {"username": "admin", "password": "typo-password"}
    assert [home.post("/api/auth/login", json=bad).status_code for _ in range(2)] == [401, 401]
    assert home.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}).status_code == 200
    assert [home.post("/api/auth/login", json=bad).status_code for _ in range(2)] == [401, 401]


def test_login_guard_waits_end_with_the_window(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(ratelimit.time, "monotonic", lambda: now[0])
    guard = LoginGuard(per_client=2, per_account=100, window_seconds=600)
    guard.failed("admin", "a")
    now[0] += 100
    guard.failed("admin", "a")
    assert guard.retry_after("admin", "a") == 501  # until the first wrong try is 10 minutes old
    assert guard.retry_after("admin", "b") == 0
    now[0] += 500
    assert guard.retry_after("admin", "a") == 0
    now[0] += 1000  # everything aged out; hammering while refused never counted
    assert guard.retry_after("admin", "a") == 0


# ----- read and mutation budgets per session


def test_each_session_has_its_own_budget(make_client, settings: Settings) -> None:
    # Before: one 600-a-minute budget per address, shared by everyone behind the proxy, video segments included.
    base = make_client(settings.model_copy(update={"rate_limit_read_per_minute": 3}))
    login(base)
    create(base)
    rowan = member(base)  # same address ("testclient") as the administrator
    assert [base.get("/api/auth/session").status_code for _ in range(4)] == [200, 200, 200, 429]
    assert rowan.get("/api/auth/session").status_code == 200
    assert TestClient(base.app).get("/api/auth/session").status_code == 200  # signed out: the address's budget


def test_made_up_tokens_share_one_ceiling_per_address(make_client, settings: Settings,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(middleware, "ADDRESS_SESSIONS", 2)
    base = make_client(settings.model_copy(update={"rate_limit_read_per_minute": 2}))
    codes = [TestClient(base.app, cookies={"cs_session": f"made-up-{i}"}).get("/api/auth/session").status_code
             for i in range(5)]
    assert codes == [200, 200, 200, 200, 429]


# ----- request body limits


def test_oversized_bodies_are_refused_before_parsing(client: TestClient) -> None:
    big = '{"username": "admin", "password": "' + "x" * (2 * 1024**2) + '"}'
    resp = client.post("/api/auth/login", content=big, headers={"Content-Type": "application/json"})
    assert resp.status_code == 413 and resp.json()["request_id"]
    assert resp.headers["x-content-type-options"] == "nosniff"  # still wrapped by the usual headers
    # Just under the limit is parsed as usual (and rejected by validation, not by size).
    fits = '{"username": "admin", "password": "' + "x" * (60 * 1024) + '"}'
    assert client.post("/api/auth/login", content=fits, headers={"Content-Type": "application/json"}).status_code == 422


def test_a_chunked_body_is_counted_as_it_arrives(client: TestClient) -> None:
    def chunks():
        for _ in range(20):
            yield b"x" * 8192  # 160 KiB, no Content-Length

    resp = client.post("/api/auth/login", content=chunks(), headers={"Content-Type": "application/json"})
    assert resp.status_code == 413


def test_torrent_uploads_and_list_imports_get_room(make_client, settings: Settings, fake_qbit: FakeQbit) -> None:
    c = make_client(settings)
    login(c)
    torrent = make_torrent()
    ok = c.post("/api/torrents/file", files={"file": ("a.torrent", torrent)}, data={"attest_rights": "true"})
    assert ok.status_code == 201, ok.text
    # Over the 2 MiB file limit but within the body limit: the route's own message.
    over = c.post("/api/torrents/file", files={"file": ("a.torrent", b"d" + b"x" * (2 * 1024**2 + 10))},
                  data={"attest_rights": "true"})
    assert over.status_code == 413 and over.json()["detail"] == "Torrent file is too large"
    huge = c.post("/api/torrents/file", files={"file": ("a.torrent", b"x" * (4 * 1024**2))})
    assert huge.status_code == 413 and huge.json()["detail"] == "That is too large to send."
    # An administrator's magnet list of a few thousand links (about 1 MiB) is accepted.
    magnets = [f"magnet:?xt=urn:btih:{i:040x}&dn=Public.Domain.Film.{i}&tr=udp%3A%2F%2Ftracker.example%3A1337"
               for i in range(3000)]
    resp = c.put("/api/catalogs", json={"id": "catalog_list", "name": "List", "magnets": magnets})
    assert resp.status_code == 204, resp.text[:200]


# ----- HSTS only on HTTPS


def test_hsts_only_on_https(make_client, settings: Settings) -> None:
    app = make_client(settings).app
    assert "strict-transport-security" not in TestClient(app).get("/healthz").headers  # the LAN listener
    assert TestClient(app, base_url="https://nas.example").get("/").headers["strict-transport-security"] == \
        "max-age=31536000"
    off = make_client(settings.model_copy(update={"hsts_max_age_seconds": 0})).app
    assert "strict-transport-security" not in TestClient(off, base_url="https://nas.example").get("/").headers


# ----- sessions: absolute cap, password changes


IPHONE_APP = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"


def test_app_sessions_end_at_the_absolute_cap_however_often_used(client: TestClient,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    # Give AuthService._write_seen plenty of room so a loaded CI worker never skips sliding expires_at on day 60/120.
    monkeypatch.setattr(security, "SEEN_ANSWER_WAIT", 10.0)
    resp = client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD, "app": True},
                       headers={"User-Agent": IPHONE_APP})
    assert resp.json()["admin"] is True, "the owner keeps administering from the iPhone app"
    # Day 32 r3 (docs/SECURITY.md "Day 32 r3", HIGH 4): the cookie says the cap from the start and is never renewed.
    assert "Max-Age=15552000" in resp.headers["set-cookie"]
    base = time.time()
    for day in (60, 120, 170):  # used every couple of months: each use slides the expiry ...
        monkeypatch.setattr(time, "time", lambda day=day: base + day * 86400)
        assert client.get("/api/auth/session").json()["authenticated"] is True
    # ... but never past 180 days from sign-in; the cookie issued at sign-in already ends there.
    assert "set-cookie" not in client.get("/api/auth/session").headers
    monkeypatch.setattr(time, "time", lambda: base + 181 * 86400)
    assert client.get("/api/auth/session").json()["authenticated"] is False


def test_tv_sessions_have_the_same_cap(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security, "SEEN_ANSWER_WAIT", 10.0)
    auth = authed.app.state.cs.auth
    base = time.time()
    monkeypatch.setattr(time, "time", lambda: base)
    token, session = auth.create_session("admin", kind="device", client="Clearstream Roku")
    assert session.expires_at == pytest.approx(base + 90 * 86400, abs=5)
    monkeypatch.setattr(time, "time", lambda: base + 179 * 86400)
    with authed.app.state.cs.db.connect() as conn:  # a TV used daily: its expiry kept sliding
        conn.execute("UPDATE sessions SET expires_at = ?, last_seen_at = 0 WHERE kind = 'device'",
                     (base + 200 * 86400,))
    assert auth.get_session(token, bearer=True) is not None
    monkeypatch.setattr(time, "time", lambda: base + 181 * 86400)
    assert auth.get_session(token, bearer=True) is None


def test_a_changed_admin_password_signs_the_admin_out_everywhere(make_client, settings: Settings) -> None:
    from pydantic import SecretStr

    from app.security import hash_password

    first = make_client(settings)
    login(first)
    app_token, _ = first.app.state.cs.auth.create_session("admin", kind="app")
    create(first)
    rowan = member(first)
    browser_token = first.cookies.get("cs_session")

    # A restart with the same password keeps everyone signed in.
    same = make_client(settings)
    assert same.app.state.cs.auth.get_session(browser_token) is not None

    # A restart with a new CLEARSTREAM_ADMIN_PASSWORD_HASH ends every administrator session, app ones included.
    new_hash = SecretStr(hash_password("a-brand-new-password", n=2**12))
    changed = make_client(settings.model_copy(update={"admin_password_hash": new_hash}))
    auth = changed.app.state.cs.auth
    assert auth.get_session(browser_token) is None and auth.get_session(app_token) is None
    assert auth.get_session(rowan.cookies.get("cs_session")) is not None, "members are not affected"


def test_first_start_after_upgrade_keeps_admin_sessions(make_client, settings: Settings) -> None:
    first = make_client(settings)
    login(first)
    with first.app.state.cs.db.connect() as conn:  # as before this change: no record of the password yet
        conn.execute("DELETE FROM settings WHERE key = 'admin_credential_digest'")
    again = make_client(settings)
    assert again.app.state.cs.auth.get_session(first.cookies.get("cs_session")) is not None


def test_a_member_password_reset_ends_their_app_and_tv_sessions(authed: TestClient) -> None:
    create(authed)
    phone = TestClient(authed.app)
    assert phone.post("/api/auth/login", json={"username": "rowan", "password": MEMBER_PASSWORD, "app": True},
                      headers={"User-Agent": IPHONE_APP}).status_code == 200
    tv_token, _ = authed.app.state.cs.auth.create_session("rowan", kind="device", client="Clearstream Roku")
    assert authed.patch("/api/admin/accounts/rowan", json={"password": "a-new-member-password"}).status_code == 204
    assert phone.get("/api/auth/session").json()["authenticated"] is False
    assert authed.get("/api/media", headers={"Authorization": f"Bearer {tv_token}"}).status_code == 401
    assert authed.get("/api/auth/session").json()["authenticated"] is True  # the administrator who reset it stays
