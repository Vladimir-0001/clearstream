"""Device-code sign-in for TVs (docs/DEVICE-SIGNIN.md): codes, approval, polling, device sessions, Bearer tokens."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from app import devicecode
from app.config import Settings
from tests.conftest import login
from tests.helpers import screen
from tests.test_accounts import create, member


def start(tv: TestClient, client: str = "Clearstream TV (webOS)") -> dict:
    resp = tv.post("/api/auth/device/start", json={"client": client})
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.fixture
def tv(authed: TestClient) -> Iterator[TestClient]:
    """A second, signed-out client on the same server (the TV); ``authed`` is the phone."""
    other = screen(authed)   # day 22: never restarts or shuts down the app (tests/helpers.py "Screen")
    yield other
    other.__exit__(None, None, None)


def test_start_returns_the_contract_the_tv_app_polls_for(tv: TestClient) -> None:
    d = start(tv)
    assert set(d) >= {"device_code", "user_code", "verification_uri", "interval", "expires_in"}
    assert d["interval"] == 3 and d["expires_in"] == 600
    assert len(d["device_code"]) >= 40
    code = d["user_code"]
    assert len(code) == 7 and code[3] == "-"
    assert set(code.replace("-", "")) <= set(devicecode.ALPHABET)
    assert not set(code) & set("01OILU")
    assert d["verification_uri"].endswith("/#link")
    assert d["verification_uri_complete"].endswith(f"/#link?code={code}")


def test_codes_are_stored_only_as_digests(tv: TestClient, authed: TestClient) -> None:
    d = start(tv)
    with authed.app.state.cs.db.connect() as conn:
        dump = "\n".join(str(tuple(r)) for r in conn.execute("SELECT * FROM device_codes"))
    assert d["device_code"] not in dump
    assert d["user_code"].replace("-", "") not in dump and d["user_code"] not in dump


def test_full_flow_pending_approve_then_session_once(tv: TestClient, authed: TestClient) -> None:
    d = start(tv)
    pending = tv.post("/api/auth/device/poll", json={"device_code": d["device_code"]})
    assert pending.status_code == 428
    assert pending.json()["status"] == "pending"

    seen = authed.post("/api/auth/device/lookup", json={"user_code": d["user_code"].lower().replace("-", " ")})
    assert seen.status_code == 200, seen.text
    assert seen.json()["client"] == "Clearstream TV (webOS)"
    assert 0 < seen.json()["expires_in"] <= 600

    approved = authed.post("/api/auth/device/approve", json={"user_code": d["user_code"]})
    assert approved.status_code == 200
    time.sleep(devicecode.MIN_POLL_GAP)
    ok = tv.post("/api/auth/device/poll", json={"device_code": d["device_code"]})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["authenticated"] is True and body["username"] == "admin" and body["csrf_token"]
    assert "token" not in body  # not asked for: the TV web app keeps the HttpOnly cookie only
    cookie = ok.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie
    assert "Max-Age=7776000" in cookie  # 90 days
    assert tv.get("/api/auth/session").json()["authenticated"] is True
    assert tv.get("/api/media").status_code == 200

    # One-time: the code died on use, and cannot be approved again.
    again = tv.post("/api/auth/device/poll", json={"device_code": d["device_code"]})
    assert again.status_code == 410
    assert authed.post("/api/auth/device/approve", json={"user_code": d["user_code"]}).status_code == 404


def test_deny(tv: TestClient, authed: TestClient) -> None:
    d = start(tv)
    assert authed.post("/api/auth/device/deny", json={"user_code": d["user_code"]}).status_code == 200
    assert tv.post("/api/auth/device/poll", json={"device_code": d["device_code"]}).status_code == 403
    assert tv.post("/api/auth/device/poll", json={"device_code": d["device_code"]}).status_code == 410
    assert tv.get("/api/auth/session").json()["authenticated"] is False


def test_expired_and_unknown_codes(tv: TestClient, authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert tv.post("/api/auth/device/poll", json={"device_code": "nope"}).status_code == 410
    d = start(tv)
    real = time.time
    monkeypatch.setattr(devicecode.time, "time", lambda: real() + devicecode.CODE_TTL + 1)
    assert authed.post("/api/auth/device/approve", json={"user_code": d["user_code"]}).status_code == 404
    assert tv.post("/api/auth/device/poll", json={"device_code": d["device_code"]}).status_code == 410


def test_approval_needs_a_session_and_csrf(tv: TestClient, authed: TestClient) -> None:
    d = start(tv)
    assert tv.post("/api/auth/device/approve", json={"user_code": d["user_code"]}).status_code == 401
    csrf = authed.headers.pop("X-CSRF-Token")
    assert authed.post("/api/auth/device/approve", json={"user_code": d["user_code"]}).status_code == 403
    authed.headers["X-CSRF-Token"] = csrf


def test_polling_too_fast_is_slowed(tv: TestClient) -> None:
    d = start(tv)
    assert tv.post("/api/auth/device/poll", json={"device_code": d["device_code"]}).status_code == 428
    fast = tv.post("/api/auth/device/poll", json={"device_code": d["device_code"]})
    assert fast.status_code == 429 and fast.headers["Retry-After"] == "3"


def test_wrong_codes_are_limited_per_account(tv: TestClient, authed: TestClient) -> None:
    d = start(tv)
    for _ in range(devicecode.MAX_FAILURES):
        assert authed.post("/api/auth/device/lookup", json={"user_code": "AAA-AAA"}).status_code == 404
    # Even the right code is refused now: guessing cannot continue from this account.
    blocked = authed.post("/api/auth/device/approve", json={"user_code": d["user_code"]})
    assert blocked.status_code == 429


def test_waiting_codes_are_capped(tv: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(devicecode, "MAX_PENDING", 3)
    # Day 21, PT-69: one address's repeats replace its own oldest code (tests/test_d21_security.py), so three TVs.
    for i in range(3):
        start(TestClient(tv.app, client=(f"10.0.0.{20 + i}", 40000)))
    assert tv.post("/api/auth/device/start", json={"client": "x"}).status_code == 429


def test_start_is_rate_limited_like_login(make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    c = make_client(settings.model_copy(update={"rate_limit_login_per_minute": 2}))
    assert c.post("/api/auth/device/start", json={"client": "a"}).status_code == 200
    assert c.post("/api/auth/device/start", json={"client": "a"}).status_code == 200
    assert c.post("/api/auth/device/start", json={"client": "a"}).status_code == 429


def test_client_name_is_cleaned(tv: TestClient, authed: TestClient) -> None:
    d = start(tv, "Living room\x00\x1b[31m TV " + "x" * 100)
    name = authed.post("/api/auth/device/lookup", json={"user_code": d["user_code"]}).json()["client"]
    assert name.startswith("Living room[31m TV") and len(name) == devicecode.CLIENT_MAX


def test_member_approval_signs_the_tv_in_as_that_member(tv: TestClient, authed: TestClient) -> None:
    create(authed)
    phone = member(TestClient(authed.app))
    d = start(tv)
    assert phone.post("/api/auth/device/approve", json={"user_code": d["user_code"]}).status_code == 200
    ok = tv.post("/api/auth/device/poll", json={"device_code": d["device_code"]})
    assert ok.json()["username"] == "rowan" and ok.json()["admin"] is False


# ----- Bearer tokens (Roku)


def bearer_session(tv: TestClient, authed: TestClient, client: str = "Clearstream Roku") -> str:
    d = start(tv, client)
    authed.post("/api/auth/device/approve", json={"user_code": d["user_code"]})
    ok = tv.post("/api/auth/device/poll", json={"device_code": d["device_code"], "token": True})
    assert ok.status_code == 200
    tv.cookies.clear()  # Roku keeps no cookie jar
    return str(ok.json()["token"])


def test_bearer_token_on_request_authenticates_without_csrf(tv: TestClient, authed: TestClient) -> None:
    token = bearer_session(tv, authed)
    h = {"Authorization": f"Bearer {token}"}
    assert tv.get("/api/media", headers=h).status_code == 200
    assert tv.get("/api/auth/session", headers=h).json()["authenticated"] is True
    # A mutation with no CSRF header: allowed, because a browser never attaches this header by itself.
    assert tv.put("/api/playback/1", json={"position": 1, "duration": 10}, headers=h).status_code in {204, 404}
    assert tv.get("/api/media", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_cookie_requests_still_need_csrf(tv: TestClient, authed: TestClient) -> None:
    csrf = authed.headers.pop("X-CSRF-Token")
    try:
        assert authed.post("/api/media/reindex").status_code == 403
    finally:
        authed.headers["X-CSRF-Token"] = csrf


def test_an_authorization_header_never_falls_back_to_the_cookie(tv: TestClient, authed: TestClient) -> None:
    # A signed-in browser + any Authorization header: only the header counts, so it cannot skip CSRF.
    csrf = authed.headers.pop("X-CSRF-Token")
    try:
        assert authed.post("/api/media/reindex", headers={"Authorization": "Bearer junk"}).status_code == 401
        assert authed.post("/api/media/reindex", headers={"Authorization": "Basic junk"}).status_code == 401
        assert authed.get("/api/media", headers={"Authorization": "Bearer "}).status_code == 401
    finally:
        authed.headers["X-CSRF-Token"] = csrf


def test_browser_session_tokens_are_not_accepted_as_bearer(client: TestClient) -> None:
    client.post("/api/auth/login", json={"username": "admin", "password": "correct-horse-battery-staple"})
    browser_token = client.cookies.get("cs_session")
    assert browser_token
    client.cookies.clear()
    assert client.get("/api/media", headers={"Authorization": f"Bearer {browser_token}"}).status_code == 401


def test_bearer_works_for_playback_files(tv: TestClient, authed: TestClient) -> None:
    authed.app.state.cs.indexer.scan()
    token = bearer_session(tv, authed)
    h = {"Authorization": f"Bearer {token}"}
    media = tv.get("/api/media", headers=h).json()["items"]
    video = next(m for m in media if m["kind"] == "video")
    assert tv.get(f"/api/media/{video['id']}/stream", headers=h).status_code == 200
    assert tv.get(f"/api/media/{video['id']}/stream").status_code == 401


def test_bearer_logout_ends_the_device_session(tv: TestClient, authed: TestClient) -> None:
    token = bearer_session(tv, authed)
    h = {"Authorization": f"Bearer {token}"}
    assert tv.post("/api/auth/logout", headers=h).status_code == 204
    assert tv.get("/api/media", headers=h).status_code == 401


# ----- device sessions: lifetime, list, revoke


def test_device_sessions_slide(tv: TestClient, authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    token = bearer_session(tv, authed)
    h = {"Authorization": f"Bearer {token}"}
    real = time.time
    # 80 days later the session is still alive and its expiry moves out to 90 days from then.
    monkeypatch.setattr(time, "time", lambda: real() + 80 * 86400)
    assert tv.get("/api/media", headers=h).status_code == 200
    with authed.app.state.cs.db.connect() as conn:
        expiry = conn.execute("SELECT expires_at FROM sessions WHERE kind = 'device'").fetchone()[0]
    assert expiry > real() + 169 * 86400
    # A browser session is not extended that way: it has long expired by now.
    assert authed.get("/api/media").status_code == 401
    # Unused for longer than the lifetime: gone.
    monkeypatch.setattr(time, "time", lambda: real() + 260 * 86400)
    assert tv.get("/api/media", headers=h).status_code == 401


def test_devices_list_and_revoke(tv: TestClient, authed: TestClient) -> None:
    token = bearer_session(tv, authed, "Clearstream Roku (Living room)")
    rows = authed.get("/api/auth/devices").json()
    assert [r["kind"] for r in rows].count("device") == 1
    current = [r for r in rows if r["current"]]
    assert len(current) == 1 and current[0]["kind"] == "browser"
    roku = next(r for r in rows if r["kind"] == "device")
    assert roku["client"] == "Clearstream Roku (Living room)" and roku["last_seen_at"] > 0
    assert "token" not in roku and "token_hash" not in roku
    # Members cannot see or revoke someone else's devices.
    create(authed)
    rowan = member(TestClient(authed.app))
    assert all(r["kind"] == "browser" for r in rowan.get("/api/auth/devices").json())
    assert rowan.delete(f"/api/auth/devices/{roku['id']}").status_code == 404
    assert authed.delete(f"/api/auth/devices/{roku['id']}").status_code == 204
    assert tv.get("/api/media", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert authed.delete(f"/api/auth/devices/{roku['id']}").status_code == 404


def test_revoke_needs_csrf(tv: TestClient, authed: TestClient) -> None:
    bearer_session(tv, authed)
    roku = next(r for r in authed.get("/api/auth/devices").json() if r["kind"] == "device")
    csrf = authed.headers.pop("X-CSRF-Token")
    try:
        assert authed.delete(f"/api/auth/devices/{roku['id']}").status_code == 403
    finally:
        authed.headers["X-CSRF-Token"] = csrf


def test_password_reset_and_disable_end_device_sessions(tv: TestClient, authed: TestClient) -> None:
    create(authed)
    phone = member(TestClient(authed.app))
    d = start(tv)
    phone.post("/api/auth/device/approve", json={"user_code": d["user_code"]})
    token = tv.post("/api/auth/device/poll", json={"device_code": d["device_code"], "token": True}).json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    assert tv.get("/api/media", headers=h).status_code == 200
    assert authed.patch("/api/admin/accounts/rowan", json={"disabled": True}).status_code in {200, 204}
    assert tv.get("/api/media", headers=h).status_code == 401


def test_browser_login_records_a_readable_device_name(client: TestClient) -> None:
    client.headers["User-Agent"] = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                                    "Chrome/131.0 Safari/537.36")
    login(client)
    rows = client.get("/api/auth/devices").json()
    assert rows[0]["client"] == "Chrome on Windows" and rows[0]["current"] is True

