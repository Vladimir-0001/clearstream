"""Day 28: the public door (docs/OPERATIONS.md "The ways in", docs/SECURITY.md "Day 28: the door").

1. The proxy port keeps an idle connection longer than cloudflared's pool (90 s), so a progress save never reuses a
   connection uvicorn is closing ("origin ... EOF", 1.8 % of the door's saves); the LAN port keeps uvicorn's 5 s.
2. An access line says which way in a request came: cloudflare, tailnet, lan (or local: the host's own probes).
3. A guard: the app's access line never carries a playback token (only the path; cloudflared's own log does).
"""

from __future__ import annotations

import logging
import socket
import threading
from collections.abc import Callable, Iterator
from typing import Any

import pytest
import uvicorn
from fastapi.testclient import TestClient

from app import serve
from app.config import Settings
from tests.helpers import wait_until

CLOUDFLARED_IDLE = 90  # cloudflared 2026.10.7 `tunnel --help`: --proxy-keepalive-timeout (default: 1m30s)
PROXY_PORT = 8000  # production's PORT


async def hello(scope, receive, send) -> None:  # type: ignore[no-untyped-def]
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"2")]})
    await send({"type": "http.response.body", "body": b"ok"})


def _socket() -> socket.socket:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    return sock


@pytest.fixture
def production_listeners(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[uvicorn.Server, int, int]]:
    """uvicorn as ``serve.main()`` configures it (its Config, both listeners), serving a stand-in app."""
    proxy, direct = _socket(), _socket()
    ports = {proxy.getsockname()[1]: proxy, direct.getsockname()[1]: direct}
    captured: dict[str, Any] = {}

    class Capture:
        def __init__(self, config: uvicorn.Config) -> None:
            captured["config"] = config

        def run(self, sockets: list[socket.socket] | None = None) -> None:
            captured["sockets"] = sockets

    with monkeypatch.context() as m:
        m.setenv("PORT", str(proxy.getsockname()[1]))
        m.setenv("CLEARSTREAM_DIRECT_PORT", str(direct.getsockname()[1]))
        m.setattr(serve, "_listen", ports.__getitem__)
        m.setattr(serve.uvicorn, "Server", Capture)
        serve.main()
    made = captured["config"]
    server = uvicorn.Server(uvicorn.Config(hello, http=made.http, timeout_keep_alive=made.timeout_keep_alive,
                                           log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": captured["sockets"]}, daemon=True)
    thread.start()
    assert wait_until(lambda: server.started)
    yield server, proxy.getsockname()[1], direct.getsockname()[1]
    server.should_exit = True
    thread.join(10)


def _idle_after_one_request(server: uvicorn.Server, port: int) -> tuple[socket.socket, Any]:
    """One keep-alive request on a fresh connection; returns it and its server side once its idle timer is set."""
    conn = socket.create_connection(("127.0.0.1", port), timeout=10)
    conn.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
    assert conn.recv(4096).startswith(b"HTTP/1.1 200")

    def idle() -> Any:
        return next((p for p in list(server.server_state.connections)
                     if p.server and p.server[1] == port and p.timeout_keep_alive_task is not None), None)

    protocol = wait_until(idle)
    assert protocol is not None, "no idle connection on that port"
    return conn, protocol


def test_the_proxy_port_keeps_an_idle_connection_longer_than_cloudflared(production_listeners) -> None:
    server, proxy, _ = production_listeners
    conn, protocol = _idle_after_one_request(server, proxy)
    with conn:
        left = round(protocol.timeout_keep_alive_task.when() - protocol.loop.time())
        # Before: 5 s, uvicorn's default, against the save's 5 s cadence: the save met a connection being closed.
        assert left > CLOUDFLARED_IDLE, f"uvicorn closes an idle connection after {left} s, cloudflared reuses one up to 90 s"


def test_the_lan_port_keeps_uvicorns_short_idle_limit(production_listeners) -> None:
    """The LAN port keeps idle connections long enough for 6 s VOD fragments and 5 s saves, well below proxy's 120 s."""
    server, _, direct = production_listeners
    conn, protocol = _idle_after_one_request(server, direct)
    with conn:
        assert protocol.timeout_keep_alive == serve.DIRECT_KEEP_ALIVE == 30


# ----- the door on the access line


@pytest.fixture
def access_lines() -> Iterator[list[logging.LogRecord]]:
    records: list[logging.LogRecord] = []

    class Keep(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if record.getMessage() == "request":
                records.append(record)

    handler, log = Keep(), logging.getLogger("clearstream.access")
    level = log.level
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    yield records
    log.removeHandler(handler)
    log.setLevel(level)


@pytest.fixture
def app(make_client: Callable[[Settings], TestClient], settings: Settings):
    return make_client(settings.model_copy(update={"direct_allow": ["192.168.1.0/24"]})).app


def _served(app) -> serve.ProxyPortOnly:
    return serve.ProxyPortOnly(app, trusted=["127.0.0.1"], proxy_port=PROXY_PORT, allow=["192.168.1.0/24"])


@pytest.mark.parametrize(("base", "client", "expected"), [
    ("https://clearstream.example.com:8000", ("127.0.0.1", 40000), "cloudflare"),
    ("http://nas.example.ts.net:8000", ("127.0.0.1", 40000), "tailnet"),
    ("http://127.0.0.1:8000", ("127.0.0.1", 40000), "local"),
    ("http://localhost:8000", ("127.0.0.1", 40000), "local"),
    ("http://192.168.1.4:8002", ("192.168.1.114", 40000), "lan"),  # the Samsung TV on the LAN port
    ("http://nas.local:8002", ("192.168.1.114", 40000), "lan"),
])
def test_an_access_line_says_which_door(app, access_lines, base: str, client: tuple[str, int], expected: str) -> None:
    door = TestClient(_served(app), base_url=base, client=client)  # not entered: the app's lifespan already ran
    assert door.get("/api/auth/session").status_code == 200
    (line,) = [r for r in access_lines if r.path == "/api/auth/session"]
    assert line.door == expected


def test_the_door_follows_the_listener_and_host_never_a_header(app, access_lines) -> None:
    """A guard: Cloudflare's headers (a client can send them on any door) and forwarded headers change nothing."""
    forged = {"Cf-Ray": "8e0c1a2b3c4d5e6f-IAD", "Cf-Connecting-Ip": "203.0.113.9", "X-Forwarded-Host": "x.ts.net"}
    lan = TestClient(_served(app), base_url="http://192.168.1.4:8002", client=("192.168.1.114", 40000))
    assert lan.get("/api/auth/session", headers=forged).status_code == 200
    tailnet = TestClient(_served(app), base_url="http://nas.example.ts.net:8000",
                         client=("127.0.0.1", 40000))
    assert tailnet.get("/api/auth/session", headers=forged).status_code == 200
    assert [r.door for r in access_lines if r.path == "/api/auth/session"] == ["lan", "tailnet"]


def test_without_serve_an_access_line_has_no_door(client: TestClient, access_lines) -> None:
    """A guard: the app run without app/serve.py (tests, uvicorn by hand) names no door rather than guessing."""
    assert client.get("/api/auth/session").status_code == 200
    (line,) = [r for r in access_lines if r.path == "/api/auth/session"]
    assert not hasattr(line, "door")


# ----- tokens


def test_an_access_line_never_carries_a_playback_token(app, access_lines) -> None:
    """A guard (it passes before): the app logs the path, never the query, so an HLS URL's ``playback_token`` stays out
    of the app's log. cloudflared logs the whole URL of a failed request (docs/SECURITY.md "Day 28: the door")."""
    secret = "f" * 32
    door = TestClient(_served(app), base_url="https://clearstream.example.com:8000", client=("127.0.0.1", 40000))
    door.get(f"/api/media/hls/{'a' * 24}/seg00012.m4s", params={"playback_token": secret})
    assert access_lines, "the request wrote an access line"
    for record in access_lines:
        assert secret not in logging.Formatter("%(message)s").format(record)
        assert all(secret not in str(v) for v in vars(record).values())
