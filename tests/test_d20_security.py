"""Day 20 security (docs/SECURITY.md "Day 20: security"): the plain-HTTP LAN port the Samsung TV uses.

PT-65: a session signed in over the LAN port works only there, and nothing there administers. PT-66: a TV on the LAN
port shows the phone the HTTPS address. PT-67: CLEARSTREAM_DIRECT_ALLOW limits the direct port and the LAN exception
to the home LAN."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable, Iterator

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.requests import Request

from app import language, serve
from app.config import Settings
from app.middleware import lan_http, secure_cookies
from tests.conftest import ADMIN_PASSWORD

PUBLIC = "https://nas.example.ts.net"
LAN = "http://192.168.1.12:8002"  # production's direct port, as the TV writes it
TV_ADDRESS = "192.168.1.22"  # the Samsung TV
# pragma: allowlist nextline secret
MEMBER, MEMBER_PASSWORD = "rowan", "member-password-123"


@pytest.fixture
def app(make_client: Callable[[Settings], TestClient], settings: Settings):
    """Production's LAN settings (docs/OPERATIONS.md "Direct LAN sign-in"), with the day-20 allow-list."""
    client = make_client(settings.model_copy(update={
        "cookie_secure": True, "allow_http_lan_login": True, "direct_allow": ["192.168.1.0/24"],
        "public_origins": [PUBLIC]}))  # (its own published address, not the app's default: day 28 changed it)
    client.app.state.cs.auth.create_user(MEMBER, MEMBER_PASSWORD)
    return client.app


def lan(app, address: str = TV_ADDRESS) -> TestClient:
    return TestClient(app, base_url=LAN, client=(address, 40000))


def https(app, address: str = "100.64.1.2") -> TestClient:
    """A request as the app sees it through Tailscale Serve or Funnel (X-Forwarded-Proto https, its client address)."""
    return TestClient(app, base_url=PUBLIC, client=(address, 40000))


def as_host_cookie(app, token: str, address: str = "203.0.113.50") -> TestClient:
    """Someone who read ``token`` off the LAN, sending it to the HTTPS address as the __Host- cookie (pentest 20 E)."""
    c = https(app, address)
    c.headers["Cookie"] = f"__Host-cs_session={token}"
    return c


def cookie(response: httpx.Response, name: str) -> str:
    value = response.cookies.get(name)
    assert value, response.headers.get("set-cookie")
    return value


def link_tv(app, phone: TestClient, tv: TestClient) -> dict:
    """The TV's code sign-in: started and polled on the LAN port, approved from the phone over HTTPS."""
    d = tv.post("/api/auth/device/start", json={"client": "Clearstream TV (Tizen)"}).json()
    assert phone.post("/api/auth/device/approve", json={"user_code": d["user_code"]}).status_code == 200
    polled = tv.post("/api/auth/device/poll", json={"device_code": d["device_code"], "token": True})
    assert polled.status_code == 200, polled.text
    return {**polled.json(), "cookie": cookie(polled, "cs_session")}


def phone_signed_in(app, username: str = "admin", password: str = ADMIN_PASSWORD) -> TestClient:
    phone = https(app)
    resp = phone.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    phone.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    return phone


# ----- PT-65: a LAN-HTTP session stays on the LAN


def test_pt65_a_member_signed_in_over_the_lan_port_is_refused_through_https(app) -> None:
    tv = lan(app)
    resp = tv.post("/api/auth/login", json={"username": MEMBER, "password": MEMBER_PASSWORD})
    assert resp.status_code == 200 and resp.json()["admin"] is False
    token = cookie(resp, "cs_session")
    assert tv.get("/api/auth/session").json()["authenticated"] is True
    assert tv.get("/api/media").status_code == 200
    stolen = as_host_cookie(app, token)
    assert stolen.get("/api/auth/session").json()["authenticated"] is False
    assert stolen.get("/api/media").status_code == 401
    with app.state.cs.db.connect() as conn:
        assert conn.execute("SELECT lan_http FROM sessions").fetchall()[0][0] == 1
    # Not ended: the TV itself goes on as before.
    assert tv.get("/api/media").status_code == 200


def test_pt65_the_tvs_code_sign_in_keeps_working_on_the_lan_port_and_nowhere_else(app) -> None:
    phone = phone_signed_in(app)
    tv = lan(app)
    linked = link_tv(app, phone, tv)
    assert linked["expires_at"] > time.time() + 89 * 86400, "still the 90-day sliding TV session"
    # On the LAN port: the cookie (the Samsung TV's web app) and the Bearer token (Roku, Android TV).
    assert tv.get("/api/auth/session").json()["authenticated"] is True
    assert tv.get("/api/media").status_code == 200
    bearer = lan(app)
    bearer.headers["Authorization"] = f"Bearer {linked['token']}"
    assert bearer.get("/api/media").status_code == 200
    # Through the HTTPS front, from anywhere (pentest 20: a public address via Funnel): neither works.
    public = https(app, "203.0.113.9")
    public.headers["Authorization"] = f"Bearer {linked['token']}"
    assert public.get("/api/auth/session").json()["authenticated"] is False
    assert public.get("/api/media").status_code == 401
    assert public.get("/api/playback").status_code == 401
    assert as_host_cookie(app, linked["cookie"]).get("/api/media").status_code == 401
    # A TV session has no administrator access, so its answers don't say admin.
    assert linked["admin"] is False
    # Day 31: the fields this test is about, not the whole answer (a new field is no failure here).
    session, want = tv.get("/api/auth/session").json(), {
        "authenticated": True, "setup_required": False, "username": "admin", "admin": False,
        "language": "en", "languages": list(language.CHOICES),  # day 28: the account's language and Settings' list
        "subtitle_look": None,  # day 30: and its subtitle look (never chosen)
        "avatar": None,  # day 30 P0: never picked
        "firstrun": False}  # day 31: a TV never opens the first-run guide (docs/SETUP.md)
    assert {k: session.get(k) for k in want} == want
    # The phone that approved it is untouched.
    assert phone.get("/api/auth/session").json()["admin"] is True


def test_pt65_a_tv_session_from_before_the_deploy_is_not_signed_out(app) -> None:
    # Rows written before sessions.lan_http existed read 0: they keep working where they did (P1: the TV that is
    # signed in stays signed in), on the LAN port with its cookie and its Bearer token.
    token, _ = app.state.cs.auth.create_session(MEMBER, kind="device", client="Clearstream TV (Tizen)")
    with app.state.cs.db.connect() as conn:
        assert conn.execute("SELECT lan_http FROM sessions").fetchall()[0][0] == 0
    by_cookie = lan(app)
    by_cookie.headers["Cookie"] = f"cs_session={token}"
    assert by_cookie.get("/api/auth/session").json()["authenticated"] is True
    assert by_cookie.get("/api/media").status_code == 200
    by_bearer = lan(app)
    by_bearer.headers["Authorization"] = f"Bearer {token}"
    assert by_bearer.get("/api/media").status_code == 200


def test_pt65_the_administrators_password_is_refused_over_the_lan_port(app) -> None:
    tv = lan(app)
    for password in (ADMIN_PASSWORD, "wrong-password"):  # the same answer: it doesn't say which was right
        resp = tv.post("/api/auth/login", json={"username": "admin", "password": password})
        assert resp.status_code == 403 and "code" in resp.json()["detail"]
        assert "set-cookie" not in resp.headers
    with app.state.cs.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    # Over HTTPS it signs in as ever, and the refused tries above spent none of the guard's budget.
    assert https(app).post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}).status_code == 200


def test_pt65_no_administrator_access_over_the_lan_port(app) -> None:
    phone = phone_signed_in(app)
    assert phone.get("/api/admin/accounts").status_code == 200
    # A TV linked to the administrator by code: it plays, it doesn't administer.
    tv = lan(app)
    link_tv(app, phone, tv)
    tv.headers["X-CSRF-Token"] = tv.get("/api/auth/session").json()["csrf_token"]
    assert tv.get("/api/media").status_code == 200
    refused = tv.get("/api/admin/accounts")
    assert refused.status_code == 403 and "HTTPS" in refused.json()["detail"]
    assert tv.get("/api/admin/activity").status_code == 403
    # pragma: allowlist nextline secret
    assert tv.post("/api/admin/accounts", json={"username": "x-tv", "password": "member-password-123"}).status_code == 403
    # Step-up: the password would cross the LAN in clear.
    assert tv.post("/api/auth/reauth", json={"password": ADMIN_PASSWORD}).status_code == 403
    # An HTTPS session's token sent over the LAN port (pentest 20 F): no administrator access there either.
    token = phone.cookies.get("__Host-cs_session")
    assert token
    carried = lan(app)
    carried.headers["Cookie"] = f"cs_session={token}"
    assert carried.get("/api/auth/session").json()["admin"] is False
    assert carried.get("/api/admin/accounts").status_code == 403
    assert phone.get("/api/admin/accounts").status_code == 200


# ----- PT-66: the phone types its password on the HTTPS address


def test_pt66_a_tv_on_the_lan_port_sends_the_phone_to_the_https_address(app) -> None:
    d = lan(app).post("/api/auth/device/start", json={"client": "Clearstream TV (Tizen)"}).json()
    assert d["verification_uri"] == f"{PUBLIC}/#link"
    assert d["verification_uri_complete"] == f"{PUBLIC}/#link?code={d['user_code']}"
    # A TV app on the HTTPS address is shown that address, as before.
    other = TestClient(app, base_url="https://clearstream.example.ts.net", client=("100.64.1.3", 40000))
    assert other.post("/api/auth/device/start", json={"client": "TV"}).json()["verification_uri"] == (
        "https://clearstream.example.ts.net/#link")


def test_pt66_with_no_https_origin_configured_the_tvs_own_address_stays(make_client, settings: Settings) -> None:
    app = make_client(settings.model_copy(update={"public_origins": ["http://nas.local:8000"]})).app
    d = lan(app).post("/api/auth/device/start", json={"client": "TV"}).json()
    assert d["verification_uri"] == f"{LAN}/#link"


# ----- PT-67: the direct port and the LAN exception answer the home LAN only


def _conn(scheme: str, host: str, peer: str) -> Request:
    return Request({"type": "http", "scheme": scheme, "path": "/", "query_string": b"",
                    "headers": [(b"host", host.encode())], "client": (peer, 40000)})


def test_pt67_the_lan_exception_takes_only_the_configured_network(settings: Settings) -> None:
    lan_settings = settings.model_copy(update={"cookie_secure": True, "allow_http_lan_login": True})
    allowed = lan_settings.model_copy(update={"direct_allow": ["192.168.1.0/24"]})
    cases = [  # peer, (without the allow-list, with it)
        (TV_ADDRESS, True, True),
        ("192.168.1.12", True, True),  # the NAS itself, at its LAN address
        ("172.18.0.1", True, False),  # a container through the app's bridge gateway (pentest 20 t1_containers)
        ("172.17.0.1", True, False),  # the default bridge
        ("192.168.55.1", True, False),  # the USB network
        ("10.8.0.1", True, False),
        ("100.64.0.1", False, False),  # a tailnet peer
        ("203.0.113.9", False, False),
    ]
    for peer, before, after in cases:
        request = _conn("http", "192.168.1.12:8002", peer)
        assert lan_http(request, lan_settings) is before, peer
        assert lan_http(request, allowed) is after, peer
        assert secure_cookies(request, allowed) is not after, peer
    # https never is; the flag off never is.
    assert not lan_http(_conn("https", "192.168.1.12", TV_ADDRESS), allowed)
    assert not lan_http(_conn("http", "192.168.1.12", TV_ADDRESS), allowed.model_copy(update={"allow_http_lan_login": False}))


def test_pt67_a_container_on_the_lan_port_gets_no_lan_session(app) -> None:
    # Over the LAN port's address but from a Docker bridge: the session cookie is Secure (no plain-HTTP session), as
    # for any other non-LAN client. (In production ProxyPortOnly refuses it before the app: below.)
    resp = lan(app, "172.18.0.1").post("/api/auth/login", json={"username": MEMBER, "password": MEMBER_PASSWORD})
    assert resp.status_code == 200
    assert "__Host-cs_session" in resp.headers["set-cookie"] and "secure" in resp.headers["set-cookie"].lower()
    with app.state.cs.db.connect() as conn:
        assert conn.execute("SELECT lan_http FROM sessions").fetchall()[0][0] == 0


def test_pt67_the_allow_list_setting_reads_networks_and_refuses_typos(settings: Settings) -> None:
    assert Settings(**{**settings.model_dump(), "direct_allow": "192.168.1.12/24, 192.168.1.17"}).direct_allow == [
        "192.168.1.0/24", "192.168.1.17/32"]
    assert settings.direct_allow == []
    with pytest.raises(ValidationError):
        Settings(**{**settings.model_dump(), "direct_allow": "192.168.1.0/33"})
    with pytest.raises(ValidationError):
        Settings(**{**settings.model_dump(), "direct_allow": "home-lan"})


async def whoami(scope, receive, send) -> None:  # type: ignore[no-untyped-def]
    body = f"{scope['client'][0]} {scope['scheme']}".encode()
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": body})


def _socket() -> socket.socket:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    return sock


def _serve(allow: list[str]) -> Iterator[tuple[int, int]]:
    proxy, direct = _socket(), _socket()
    app = serve.ProxyPortOnly(whoami, trusted=["127.0.0.1"], proxy_port=proxy.getsockname()[1], allow=allow)
    server = uvicorn.Server(uvicorn.Config(app, proxy_headers=False, log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [proxy, direct]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    try:
        yield proxy.getsockname()[1], direct.getsockname()[1]
    finally:
        server.should_exit = True
        thread.join(5)


@pytest.fixture
def lan_only() -> Iterator[tuple[int, int]]:
    yield from _serve(["192.168.1.0/24"])


@pytest.fixture
def loopback_allowed() -> Iterator[tuple[int, int]]:
    yield from _serve(["127.0.0.0/8"])


def test_pt67_the_direct_port_refuses_clients_outside_the_allow_list(lan_only: tuple[int, int]) -> None:
    proxy, direct = lan_only
    refused = httpx.get(f"http://127.0.0.1:{direct}/api/auth/session")
    assert refused.status_code == 403 and b"local network" in refused.content
    # A forged address changes nothing there (forwarded headers never count on the direct port).
    assert httpx.get(f"http://127.0.0.1:{direct}/", headers={"X-Forwarded-For": TV_ADDRESS}).status_code == 403
    # The proxy port (Tailscale Serve, Funnel) is not the allow-list's business.
    assert httpx.get(f"http://127.0.0.1:{proxy}/", headers={"X-Forwarded-Proto": "https"}).text == "127.0.0.1 https"


def test_pt67_the_direct_port_answers_clients_in_the_allow_list(loopback_allowed: tuple[int, int]) -> None:
    _, direct = loopback_allowed
    assert httpx.get(f"http://127.0.0.1:{direct}/").text == "127.0.0.1 http"


def test_pt67_the_allow_list_is_off_until_it_is_set() -> None:
    sent: list[dict] = []

    async def send(message: dict) -> None:
        sent.append(message)

    import asyncio

    scope = {"type": "http", "server": ("172.18.0.4", 8001), "client": ("172.18.0.1", 5000), "scheme": "http",
             "path": "/", "headers": []}
    asyncio.run(serve.ProxyPortOnly(whoami, trusted=["127.0.0.1"], proxy_port=8000)(scope, None, send))
    assert sent[0]["status"] == 200
    sent.clear()
    asyncio.run(serve.ProxyPortOnly(whoami, trusted=["127.0.0.1"], proxy_port=8000, allow=["192.168.1.0/24"])(
        scope, None, send))
    assert sent[0]["status"] == 403


def test_pt67_the_entry_point_reads_the_allow_list_from_the_settings(monkeypatch: pytest.MonkeyPatch,
                                                                   settings: Settings) -> None:
    import app.config
    import app.main

    monkeypatch.setattr(app.main, "app_factory", lambda: whoami)
    monkeypatch.setattr(app.config, "get_settings",
                        lambda: settings.model_copy(update={"direct_allow": ["192.168.1.0/24"]}))
    built = serve.build()
    assert [str(n) for n in built.allow] == ["192.168.1.0/24"]
