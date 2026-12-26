"""Authentication, sessions, bootstrap setup, CSRF and rate limiting."""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.security import hash_password, verify_password
from tests.conftest import ADMIN_PASSWORD, login

PROTECTED_GETS = ["/api/search?q=x", "/api/providers", "/api/torrents", "/api/media", "/api/system/status",
                  "/api/media/1/stream", "/api/torrents/submissions", "/api/sources/status", "/api/media/1/poster"]


def test_password_hash_roundtrip() -> None:
    encoded = hash_password("a-very-long-password", n=2**12)
    assert encoded.startswith("scrypt$4096$")
    assert verify_password("a-very-long-password", encoded)
    assert not verify_password("wrong-password", encoded)
    assert not verify_password("x", "garbage")
    assert not verify_password("x", "bcrypt$1$2$3$4$5")


def test_unauthenticated_requests_are_rejected(client: TestClient) -> None:
    for path in PROTECTED_GETS:
        resp = client.get(path)
        assert resp.status_code == 401, path
        assert resp.json()["request_id"]


def test_public_endpoints(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/api/system/legal").status_code == 200
    page = client.get("/")
    assert page.status_code == 200
    assert "Content-Security-Policy" in page.headers
    assert page.headers["X-Frame-Options"] == "DENY"


def test_session_flow(client: TestClient) -> None:
    info = client.get("/api/auth/session").json()
    # Day 31: the fields this test is about, not the whole answer (a new field is no failure here).
    want = {"authenticated": False, "setup_required": False, "username": None, "csrf_token": None,
            "admin": False, "language": None, "languages": None,  # day 28: no account, no language
            "subtitle_look": None,  # day 30: nor a subtitle look
            "avatar": None,  # day 30 P0: nor a picture
            "firstrun": False}  # day 31: nor the first-run guide (docs/SETUP.md)
    assert {k: info.get(k) for k in want} == want

    bad = client.post("/api/auth/login", json={"username": "admin", "password": "nope"})
    assert bad.status_code == 401
    wrong_user = client.post("/api/auth/login", json={"username": "root", "password": ADMIN_PASSWORD})
    assert wrong_user.status_code == 401

    resp = client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert resp.status_code == 200
    cookie = resp.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "secure" not in cookie
    csrf = resp.json()["csrf_token"]

    info = client.get("/api/auth/session").json()
    assert info["authenticated"] and info["csrf_token"] == csrf
    assert client.get("/api/providers").status_code == 200

    # Logout is a mutation and needs CSRF.
    assert client.post("/api/auth/logout").status_code == 403
    assert client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 204
    assert client.get("/api/providers").status_code == 401


def test_session_cookie_is_not_the_db_key(client: TestClient) -> None:
    login(client)
    token = client.cookies.get("cs_session")
    state = client.app.state.cs  # type: ignore[attr-defined]
    with state.db.connect() as conn:
        rows = [r["token_hash"] for r in conn.execute("SELECT token_hash FROM sessions")]
    assert token not in rows  # only a SHA-256 digest is stored at rest


def test_secure_cookie_setting(make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    client = make_client(settings.model_copy(update={"cookie_secure": True}))
    resp = client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert "secure" in resp.headers["set-cookie"].lower()


def test_bootstrap_setup_flow(make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    client = make_client(settings.model_copy(update={"admin_password_hash": None}))
    session = client.get("/api/auth/session").json()
    assert session["setup_required"] is True and session["setup_user"] == "admin", "the page says who will sign in"
    token_file = settings.bootstrap_token_path
    assert token_file.exists()
    assert oct(token_file.stat().st_mode & 0o777) == "0o600"
    token = token_file.read_text().strip()

    # Login impossible before setup; wrong token and short password rejected.
    assert client.post("/api/auth/login", json={"username": "admin", "password": "whatever"}).status_code == 401
    wrong = client.post("/api/auth/setup", json={"bootstrap_token": "wrong-token-123", "password": "x" * 12})
    assert wrong.status_code == 403 and wrong.json()["detail"].startswith("That isn’t this server’s set-up token.")
    assert client.post("/api/auth/setup", json={"bootstrap_token": token, "password": "short"}).status_code == 422

    resp = client.post("/api/auth/setup", json={"bootstrap_token": token, "password": "new-admin-password!"})
    assert resp.status_code == 200 and resp.json()["authenticated"]
    assert not token_file.exists()
    # Setup is one-shot.
    again = client.post("/api/auth/setup", json={"bootstrap_token": token, "password": "another-password!"})
    assert again.status_code == 403 and again.json()["detail"] == "Static is already set up. Sign in instead."
    client.cookies.clear()
    session = client.get("/api/auth/session").json()
    assert session["setup_required"] is False and session["setup_user"] is None, "never a name once there is an account"
    login(client, "new-admin-password!")


def test_login_rate_limit(make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    client = make_client(settings.model_copy(update={"rate_limit_login_per_minute": 3}))
    codes = [client.post("/api/auth/login", json={"username": "admin", "password": "bad"}).status_code
             for _ in range(5)]
    assert codes[:3] == [401, 401, 401]
    assert codes[3:] == [429, 429]
    limited = client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert limited.status_code == 429 and int(limited.headers["Retry-After"]) >= 1


def test_request_id_propagation(client: TestClient) -> None:
    resp = client.get("/healthz", headers={"X-Request-ID": "abc12345-trace"})
    assert resp.headers["X-Request-ID"] == "abc12345-trace"
    # Malformed IDs are replaced rather than reflected.
    resp = client.get("/healthz", headers={"X-Request-ID": "bad id\r\nx"})
    assert resp.headers["X-Request-ID"] != "bad id\r\nx" and len(resp.headers["X-Request-ID"]) == 32


def test_readiness(client: TestClient, fake_qbit: object) -> None:
    body = client.get("/readyz").json()
    assert body["status"] == "ready" and body["database"] == "ok" and body["qbittorrent"] == "ok"


def test_member_account(client: TestClient) -> None:
    import pytest
    state = client.app.state.cs
    with pytest.raises(ValueError):
        state.auth.create_user(state.settings.admin_username, "member-password-123")
    with pytest.raises(ValueError):
        state.auth.create_user("rowan", "short")
    state.auth.create_user("rowan", "member-password-123")
    assert client.post("/api/auth/login", json={"username": "rowan", "password": "incorrect"}).status_code == 401
    result = client.post("/api/auth/login", json={"username": "rowan", "password": "member-password-123"})
    assert result.status_code == 200 and result.json()["username"] == "rowan"
    csrf = {"X-CSRF-Token": result.json()["csrf_token"]}
    assert client.get("/api/media").status_code == 200
    assert client.get("/api/catalogs").status_code == 403
    assert client.delete("/api/catalogs/catalog_test", headers=csrf).status_code == 403
    assert client.post("/api/auth/logout", headers=csrf).status_code == 204
    login(client)
    assert client.get("/api/catalogs").status_code == 200


def test_opt_in_lan_login_retains_cookie_and_logout(make_client, settings: Settings) -> None:
    base = make_client(settings.model_copy(update={"cookie_secure": True, "allow_http_lan_login": True}))
    local = TestClient(base.app, base_url="http://192.168.1.13:8000", client=("192.168.1.19", 12345))
    # Day 20, PT-65: a member (the administrator's password is refused over LAN HTTP: tests/test_d20_security.py)
    base.app.state.cs.auth.create_user("rowan", "member-password-123")
    response = local.post("/api/auth/login", json={"username": "rowan", "password": "member-password-123"})
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert "secure" not in cookie and "httponly" in cookie and "samesite=strict" in cookie
    assert local.get("/api/auth/session").json()["authenticated"]
    csrf = response.json()["csrf_token"]
    assert local.post("/api/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 204
    assert not local.get("/api/auth/session").json()["authenticated"]


def test_lan_exception_is_opt_in_and_does_not_apply_to_remote_or_https(settings: Settings) -> None:
    from types import SimpleNamespace

    from starlette.requests import Request

    from app.routers.auth import _secure_cookie

    cases = [
        ("http", "192.168.1.13", "192.168.1.19", True, False),
        ("http", "192.168.1.13", "192.168.1.19", True, False),
        ("http", "192.168.1.13", "192.168.1.19", False, True),
        ("https", "192.168.1.13", "192.168.1.19", True, True),
        ("https", "example.com", "192.168.1.19", True, True),
        ("http", "example.com", "192.168.1.19", True, True),
        ("http", "192.168.1.13", "203.0.113.42", True, True),
        ("http", "192.168.1.13", "100.64.0.1", True, True),
        ("http", "192.168.1.13", "testclient", True, True),
        ("http", "203.0.113.5", "192.168.1.19", True, True),
    ]
    for scheme, host, peer, enabled, expected in cases:
        request = Request({"type": "http", "scheme": scheme, "path": "/", "query_string": b"",
                           "headers": [(b"host", host.encode())], "client": (peer, 12345)})
        state = SimpleNamespace(settings=settings.model_copy(update={
            "cookie_secure": True, "allow_http_lan_login": enabled,
        }))
        assert _secure_cookie(request, state) is expected, (scheme, host, peer, enabled)
    state.settings.cookie_secure = False
    assert _secure_cookie(Request({"type": "http", "scheme": "https", "path": "/", "headers": [(b"host", b"example.com")]}), state)


IPHONE_APP = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"


def test_the_app_stays_signed_in_while_it_is_used(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    # Seen 2026-11-17: the iPhone app's 12 h browser session ran out in the middle of an episode (401s on the
    # stream) and the next launch asked for the password again.
    resp = client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD, "app": True},
                       headers={"User-Agent": IPHONE_APP})
    assert resp.status_code == 200
    # Day 32 r3 (docs/SECURITY.md "Day 32 r3", HIGH 4): the app's cookie lives until the 180-day cap, so no ordinary
    # start has to renew it; the server's own 90-day expiry still slides and decides.
    assert "Max-Age=15552000" in resp.headers["set-cookie"], "the cookie lasts until the session's cap"
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 80 * 86400)  # well past 12 h, still in use
    session = client.get("/api/auth/session")
    assert session.json()["authenticated"] is True
    assert "set-cookie" not in session.headers, "a launch needs no renewal: a held one could undo a switch"
    rows = client.get("/api/auth/devices").json()
    assert rows[0]["kind"] == "app" and rows[0]["client"] == "Static app on iPhone"
    activity = client.get("/api/admin/activity").json()
    event = next(row for row in activity if row["action"] == "signed-in-on" and row["detail"] == "app")
    assert event["title"] == rows[0]["client"]
    assert event["target"] == "Clearstream app on iPhone"
    with client.app.state.cs.db.connect() as conn:
        assert conn.execute("SELECT client FROM sessions WHERE kind = 'app'").fetchone()[0] == event["target"]
    assert rows[0]["expires_at"] > real() + 169 * 86400
    monkeypatch.setattr(time, "time", lambda: real() + 260 * 86400)  # unused for longer than 90 days
    assert client.get("/api/auth/session").json()["authenticated"] is False


def test_a_browser_tab_still_signs_in_for_12_hours(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    resp = client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert "Max-Age=43200" in resp.headers["set-cookie"]
    assert "set-cookie" not in client.get("/api/auth/session").headers
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 13 * 3600)
    assert client.get("/api/auth/session").json()["authenticated"] is False
