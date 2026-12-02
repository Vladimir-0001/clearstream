"""Forwarded headers count only on the proxy port (app/serve.py, docs/SECURITY.md "Forged client addresses")."""

from __future__ import annotations

import socket
import threading
import time

import httpx
import pytest
import uvicorn

from app import serve


async def whoami(scope, receive, send) -> None:  # type: ignore[no-untyped-def]
    if scope["type"] == "lifespan":
        while (await receive())["type"] != "lifespan.shutdown":
            await send({"type": "lifespan.startup.complete"})
        await send({"type": "lifespan.shutdown.complete"})
        return
    body = f"{scope['client'][0]} {scope['scheme']}".encode()
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": body})


def _socket() -> socket.socket:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    return sock


@pytest.fixture
def two_ports():
    proxy, direct = _socket(), _socket()
    app = serve.ProxyPortOnly(whoami, trusted=["127.0.0.1"], proxy_port=proxy.getsockname()[1])
    server = uvicorn.Server(uvicorn.Config(app, proxy_headers=False, log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [proxy, direct]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    yield proxy.getsockname()[1], direct.getsockname()[1]
    server.should_exit = True
    thread.join(5)


def test_only_the_proxy_port_believes_forwarded_headers(two_ports: tuple[int, int]) -> None:
    proxy, direct = two_ports
    forged = {"X-Forwarded-For": "203.0.113.9", "X-Forwarded-Proto": "https"}
    assert httpx.get(f"http://127.0.0.1:{proxy}/", headers=forged).text == "203.0.113.9 https"
    # The same peer address on the direct (LAN) port: a container or host process going through Docker's
    # gateway cannot claim another client address or HTTPS.
    assert httpx.get(f"http://127.0.0.1:{direct}/", headers=forged).text == "127.0.0.1 http"


def test_wildcard_trust_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "172.18.0.1, *")
    with pytest.raises(SystemExit):
        serve._trusted()
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "172.18.0.1")
    assert serve._trusted() == ["172.18.0.1"]
