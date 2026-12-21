"""Day 21 security (docs/SECURITY.md "Day 21: security").

PT-70: the LAN port is LAN HTTP by its listener, whatever name the TV wrote in Host. PT-69: device codes are capped
per address, the internet's share leaves room for the home, and a code nobody polls ends soon. PT-72: a TV's (code
sign-in) session never administers. And a revoked session's HLS trust ends with it, not HLS_AUTH_TTL later."""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app import devicecode, serve
from app.config import Settings
from app.middleware import lan_http
from app.routers import media
from tests.conftest import ADMIN_PASSWORD

PUBLIC = "https://nas.example.ts.net"
TV_ADDRESS = "192.168.1.22"  # the Samsung TV
# pragma: allowlist nextline secret
MEMBER, MEMBER_PASSWORD = "rowan", "member-password-123"
PROXY_PORT = 8000  # production's PORT: only the host's HTTPS proxies connect to it


@pytest.fixture
def app(make_client: Callable[[Settings], TestClient], settings: Settings):
    """Production's LAN settings (docs/OPERATIONS.md "Direct LAN sign-in")."""
    client = make_client(settings.model_copy(update={
        "cookie_secure": True, "allow_http_lan_login": True, "direct_allow": ["192.168.1.0/24"]}))
    client.app.state.cs.auth.create_user(MEMBER, MEMBER_PASSWORD)
    return client.app


def served(app) -> serve.ProxyPortOnly:
    """The app as app/serve.py runs it: forwarded headers on the proxy port, the allow-list on the direct port."""
    return serve.ProxyPortOnly(app, trusted=["127.0.0.1"], proxy_port=PROXY_PORT, allow=["192.168.1.0/24"])


def lan_port(app, host: str = "nas.local:8002", address: str = TV_ADDRESS) -> TestClient:
    """The direct port (8002 published), reached by whatever name the TV or the router's DNS gives it."""
    return TestClient(served(app), base_url=f"http://{host}", client=(address, 40000))


def https(app, address: str = "100.64.1.2") -> TestClient:
    return TestClient(app, base_url=PUBLIC, client=(address, 40000))


def cookie(resp, name: str) -> str:
    value = resp.cookies.get(name)
    assert value, resp.headers.get("set-cookie")
    return value


def phone_signed_in(app, username: str = "admin", password: str = ADMIN_PASSWORD) -> TestClient:
    phone = https(app)
    resp = phone.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    phone.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    return phone


def link(phone: TestClient, tv: TestClient, *, token: bool = False) -> dict:
    d = tv.post("/api/auth/device/start", json={"client": "Clearstream TV (Tizen)"}).json()
    assert phone.post("/api/auth/device/approve", json={"user_code": d["user_code"]}).status_code == 200
    polled = tv.post("/api/auth/device/poll", json={"device_code": d["device_code"], "token": token})
    assert polled.status_code == 200, polled.text
    return polled.json()


# ----- PT-70: the listener decides, not Host


@pytest.mark.parametrize("host", ["nas.local:8002", "nas:8002", "192.168.1.12:8002"])
def test_pt70_the_administrators_password_is_refused_on_the_lan_port_by_any_name(app, host: str) -> None:
    tv = lan_port(app, host)
    resp = tv.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert resp.status_code == 403 and "code" in resp.json()["detail"]
    assert "set-cookie" not in resp.headers
    with app.state.cs.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0


def test_pt70_a_member_signed_in_by_hostname_gets_a_lan_only_session(app) -> None:
    tv = lan_port(app)
    resp = tv.post("/api/auth/login", json={"username": MEMBER, "password": MEMBER_PASSWORD})
    assert resp.status_code == 200 and resp.json()["admin"] is False
    token = cookie(resp, "cs_session")  # the plain LAN cookie, not __Host- (which a browser can't keep over http)
    assert "secure" not in resp.headers["set-cookie"].lower()
    assert tv.get("/api/auth/session").json()["authenticated"] is True
    assert tv.get("/api/media").status_code == 200
    with app.state.cs.db.connect() as conn:
        assert conn.execute("SELECT lan_http FROM sessions").fetchall()[0][0] == 1
    stolen = https(app, "203.0.113.50")  # read off the LAN, sent through Funnel
    stolen.headers["Cookie"] = f"__Host-cs_session={token}"
    assert stolen.get("/api/auth/session").json()["authenticated"] is False
    assert stolen.get("/api/media").status_code == 401


def test_pt70_no_administrator_access_on_the_lan_port_by_hostname(app) -> None:
    phone = phone_signed_in(app)
    token = phone.cookies.get("__Host-cs_session")
    assert token and phone.get("/api/admin/accounts").status_code == 200
    for name in ("cs_session", "__Host-cs_session"):
        carried = lan_port(app)
        carried.headers["Cookie"] = f"{name}={token}"
        carried.headers["X-CSRF-Token"] = phone.headers["X-CSRF-Token"]
        assert carried.get("/api/auth/session").json()["admin"] is False
        assert carried.get("/api/admin/accounts").status_code in (401, 403)
        assert carried.post("/api/auth/reauth", json={"password": ADMIN_PASSWORD}).status_code in (401, 403)
    assert phone.get("/api/admin/accounts").status_code == 200


def test_pt70_the_samsung_tv_at_its_address_is_unchanged(app) -> None:
    # http://192.168.1.12:8002: a member's password sign-in and the code sign-in both work there, LAN-only, as on day 20.
    tv = lan_port(app, "192.168.1.12:8002")
    resp = tv.post("/api/auth/login", json={"username": MEMBER, "password": MEMBER_PASSWORD})
    assert resp.status_code == 200
    cookie(resp, "cs_session")
    assert tv.get("/api/media").status_code == 200
    phone = phone_signed_in(app)
    linked = link(phone, lan_port(app, "192.168.1.12:8002"), token=True)
    bearer = lan_port(app, "192.168.1.12:8002")
    bearer.headers["Authorization"] = f"Bearer {linked['token']}"
    assert bearer.get("/api/media").status_code == 200
    # And by name: the same TV, the same session.
    by_name = lan_port(app, "nas.local:8002")
    by_name.headers["Authorization"] = f"Bearer {linked['token']}"
    assert by_name.get("/api/media").status_code == 200


def test_pt70_the_proxy_port_is_never_the_lan_exception(app) -> None:
    # The proxy port is the HTTPS proxies' (published on 127.0.0.1): a LAN address in its Host header makes nothing
    # LAN HTTP there, and the administrator signs in through it as ever.
    host = TestClient(served(app), base_url=f"http://192.168.1.12:{PROXY_PORT}", client=("192.168.1.15", 50000))
    resp = host.post("/api/auth/login", json={"username": MEMBER, "password": MEMBER_PASSWORD})
    assert resp.status_code == 200 and "__Host-cs_session" in resp.headers["set-cookie"]
    with app.state.cs.db.connect() as conn:
        assert conn.execute("SELECT lan_http FROM sessions").fetchall()[0][0] == 0
    proxied = TestClient(served(app), base_url=f"http://127.0.0.1:{PROXY_PORT}", client=("127.0.0.1", 50000),
                         headers={"x-forwarded-proto": "https", "x-forwarded-for": "100.64.1.2",
                                  "host": "nas.example.ts.net"})
    assert proxied.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}).status_code == 200


def test_pt70_the_direct_port_never_administers_even_with_the_lan_exception_off(
        make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    app = make_client(settings.model_copy(update={"cookie_secure": True, "allow_http_lan_login": False})).app
    phone = phone_signed_in(app)
    token = phone.cookies.get("__Host-cs_session")
    tv = TestClient(serve.ProxyPortOnly(app, trusted=["127.0.0.1"], proxy_port=PROXY_PORT),
                    base_url="http://nas.local:8001", client=(TV_ADDRESS, 40000))
    assert tv.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}).status_code == 403
    tv.headers["Cookie"] = f"__Host-cs_session={token}"  # what a non-browser sends there with the exception off
    tv.headers["X-CSRF-Token"] = phone.headers["X-CSRF-Token"]
    assert tv.get("/api/auth/session").json()["admin"] is False
    assert tv.get("/api/admin/accounts").status_code == 403
    assert tv.post("/api/auth/reauth", json={"password": ADMIN_PASSWORD}).status_code == 403


def _request(scope_extra: dict, host: str, client: str = TV_ADDRESS) -> Request:
    return Request({"type": "http", "scheme": "http", "method": "GET", "path": "/", "query_string": b"",
                    "headers": [(b"host", host.encode())], "client": (client, 1), "server": (host, 8002),
                    **scope_extra})


def test_pt70_lan_http_follows_the_listener_tag(settings: Settings) -> None:
    s = settings.model_copy(update={"allow_http_lan_login": True, "direct_allow": ["192.168.1.0/24"]})
    direct, proxy = {serve.LISTENER_KEY: "direct"}, {serve.LISTENER_KEY: "proxy"}
    assert lan_http(_request(direct, "nas.local:8002"), s)
    assert lan_http(_request(direct, "192.168.1.12:8002"), s)
    assert not lan_http(_request(proxy, "192.168.1.12:8002"), s)  # the proxy port: never the LAN exception
    assert not lan_http(_request({}, "nas.local:8002"), s)  # no listener (tests, uvicorn by hand): Host
    assert lan_http(_request({}, "192.168.1.12:8002"), s)
    off = s.model_copy(update={"allow_http_lan_login": False})
    assert not lan_http(_request(direct, "nas.local:8002"), off)


# ----- PT-72: a TV session never administers


def test_pt72_a_tv_linked_to_the_administrator_over_https_does_not_administer(app) -> None:
    phone = phone_signed_in(app)
    tv = https(app, "100.64.1.9")  # an LG TV on the tailnet: HTTPS, so not LAN HTTP
    linked = link(phone, tv, token=True)
    assert linked["admin"] is False
    session = tv.get("/api/auth/session").json()
    assert session["authenticated"] is True and session["admin"] is False
    tv.headers["X-CSRF-Token"] = session["csrf_token"]
    refused = tv.get("/api/admin/accounts")
    assert refused.status_code == 403
    assert tv.get("/api/admin/activity").status_code == 403
    # pragma: allowlist nextline secret
    assert tv.post("/api/admin/accounts", json={"username": "x-tv", "password": "member-password-123"}).status_code == 403
    # Bearer (Roku, Android TV) the same.
    bearer = https(app, "100.64.1.9")
    bearer.headers["Authorization"] = f"Bearer {linked['token']}"
    assert bearer.get("/api/admin/accounts").status_code == 403
    # What the TV apps use still answers (apps/tv-web, apps/roku: library, playback, media, people).
    for path in ("/api/media", "/api/library", "/api/playback", "/api/playback/next-up", "/api/auth/tv/people"):
        assert tv.get(path).status_code == 200, path
    # "Who's watching?" picking the administrator answers admin: false too.
    me = tv.get("/api/auth/tv/people").json()["people"][0]
    switched = tv.post("/api/auth/tv/switch", json={"id": me["id"]})
    assert switched.status_code == 200 and switched.json()["admin"] is False
    # The phone that approved it is untouched.
    assert phone.get("/api/auth/session").json()["admin"] is True
    assert phone.get("/api/admin/accounts").status_code == 200


# ----- PT-69: device codes per address


def _tv(app, address: str) -> TestClient:
    return TestClient(app, base_url=PUBLIC, client=(address, 40000))


def _start(app, address: str) -> tuple[int, dict]:
    resp = _tv(app, address).post("/api/auth/device/start", json={"client": "Clearstream TV (Tizen)"})
    return resp.status_code, resp.json()


def _waiting(app) -> int:
    with app.state.cs.db.connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM device_codes").fetchone()[0]


def test_pt69_one_address_holds_at_most_a_few_codes_and_its_newest_works(app) -> None:
    codes = []
    for _ in range(devicecode.MAX_PENDING_PER_ADDRESS + 3):
        status_code, d = _start(app, "203.0.113.7")
        assert status_code == 200  # never 429 for the address's own repeats: its oldest code makes room
        codes.append(d)
    assert _waiting(app) == devicecode.MAX_PENDING_PER_ADDRESS
    tv = _tv(app, "203.0.113.7")
    assert tv.post("/api/auth/device/poll", json={"device_code": codes[0]["device_code"]}).status_code == 410
    assert tv.post("/api/auth/device/poll", json={"device_code": codes[-1]["device_code"]}).status_code == 428
    # An IPv6 /64 is one address (ratelimit.address_key), as for the sign-in limits.
    for i in range(devicecode.MAX_PENDING_PER_ADDRESS + 2):
        assert _start(app, f"2001:db8:1:2::{i + 1}")[0] == 200
    assert _waiting(app) == 2 * devicecode.MAX_PENDING_PER_ADDRESS


def test_pt69_the_internet_cannot_fill_the_pool_for_the_home(app) -> None:
    statuses = [_start(app, f"198.51.100.{i}")[0] for i in range(1, 60)]
    assert statuses.count(200) == devicecode.MAX_PENDING_PUBLIC and set(statuses) == {200, 429}
    # The living-room TV (LAN), an LG TV on the tailnet, and a tailnet IPv6 node still get their codes.
    for address in (TV_ADDRESS, "100.64.1.9", "fd7a:115c:a1e0:ab12:4843:cd96:6258:b240"):
        assert _start(app, address)[0] == 200, address
    refused = _tv(app, "198.51.100.200").post("/api/auth/device/start", json={"client": "x"})
    assert refused.status_code == 429 and "few minutes" in refused.json()["detail"]


def test_pt69_a_code_nobody_polls_ends_soon(app, monkeypatch: pytest.MonkeyPatch) -> None:
    _, idle = _start(app, "198.51.100.1")
    _, real = _start(app, "198.51.100.2")
    tv = _tv(app, "198.51.100.2")
    assert tv.post("/api/auth/device/poll", json={"device_code": real["device_code"]}).status_code == 428
    later = time.time() + devicecode.UNPOLLED_TTL + 1
    monkeypatch.setattr(devicecode.time, "time", lambda: later)
    assert _start(app, "198.51.100.3")[0] == 200  # its sweep ends the idle code
    assert _waiting(app) == 2
    assert _tv(app, "198.51.100.1").post("/api/auth/device/poll",
                                          json={"device_code": idle["device_code"]}).status_code == 410
    # The polled one waits its ten minutes as ever.
    assert tv.post("/api/auth/device/poll", json={"device_code": real["device_code"]}).status_code == 428


# ----- Revoked sessions end their HLS trust at once


def test_a_revoked_session_loses_its_hls_trust_at_once(app, monkeypatch: pytest.MonkeyPatch) -> None:
    phone = phone_signed_in(app)
    tv = https(app, "100.64.1.9")
    linked = link(phone, tv)
    calls: list[str] = []
    monkeypatch.setattr(media, "_callers", lambda session_id, request, state, username: calls.append(username))
    media._hls_authorized.clear()
    req = Request({"type": "http", "scheme": "https", "method": "GET", "path": "/api/media/hls/s0/index.m3u8",
                   "query_string": b"", "client": ("100.64.1.9", 1), "server": ("nas", 443),
                   "headers": [(b"host", b"nas.example.ts.net"),
                               (b"cookie", f"__Host-cs_session={tv.cookies.get('__Host-cs_session')}".encode())]})
    state = app.state.cs
    assert media._hls_access("s0", req, state) == "admin"
    assert media._hls_authorized  # trusted for HLS_AUTH_TTL
    # Settings -> Devices on the phone removes the TV.
    row = next(d for d in phone.get("/api/auth/devices").json() if d.get("kind") == "device")
    assert phone.delete(f"/api/auth/devices/{row['id']}").status_code == 204
    assert not media._hls_authorized
    with pytest.raises(Exception) as refused:
        media._hls_access("s0", req, state)
    assert getattr(refused.value, "status_code", None) == 401
    assert linked["username"] == "admin"
