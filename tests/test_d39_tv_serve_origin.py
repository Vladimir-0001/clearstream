"""Day 39: tv-web's tools/serve.py lets a browser on this machine sign in over plain HTTP, and nothing else.

The server refuses writes whose Origin is not its own. serve.py forwards the browser's Origin (the proxy's own,
http://127.0.0.1:PORT) while it rewrites Host to the upstream's, so local sign-in got 403 "This request came from
another site". serve.py now states the upstream's origin for a loopback browser on a loopback address only; a TV on
the LAN, another port, another site and a DNS name pointing at 127.0.0.1 still reach the server as sent.
"""

from __future__ import annotations

import http.client
import importlib.util
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

SERVE = Path(__file__).resolve().parent.parent / "apps" / "tv-web" / "tools" / "serve.py"
UP = urllib.parse.urlsplit("http://127.0.0.1:20008")


def _load():
    spec = importlib.util.spec_from_file_location("tv_web_serve_d39", SERVE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


serve = _load()


def test_a_local_browser_on_a_loopback_address_speaks_as_the_upstream():
    assert serve.local_origin("127.0.0.1", "127.0.0.1:20068", "http://127.0.0.1:20068",
                              "http://127.0.0.1:20068/tv/", UP) == {
        "Origin": "http://127.0.0.1:20008", "Referer": "http://127.0.0.1:20008/tv/"}
    assert serve.local_origin("::1", "localhost:20068", "http://localhost:20068", None, UP) == {
        "Origin": "http://127.0.0.1:20008"}
    assert serve.local_origin("::ffff:127.0.0.1", "[::1]:20068", "http://[::1]:20068", None, UP) == {
        "Origin": "http://127.0.0.1:20008"}
    https_up = urllib.parse.urlsplit("https://media.example")
    assert serve.local_origin("127.0.0.1", "127.0.0.1:9", "http://127.0.0.1:9", None, https_up) == {
        "Origin": "https://media.example"}


@pytest.mark.parametrize("client, host, origin", [
    ("192.168.1.22", "192.168.1.12:20068", "http://192.168.1.12:20068"),          # a TV on the LAN (--host 0.0.0.0)
    ("192.168.1.22", "127.0.0.1:20068", "http://127.0.0.1:20068"),        # non-loopback client, spoofed Host
    ("127.0.0.1", "127.0.0.1:20068", "http://127.0.0.1:9999"),          # another local port's page
    ("127.0.0.1", "127.0.0.1:20068", "http://evil.example"),            # another site
    ("127.0.0.1", "rebind.example:20068", "http://rebind.example:20068"),  # DNS rebinding to 127.0.0.1
    ("127.0.0.1", "192.168.1.12:20068", "http://192.168.1.12:20068"),           # this machine via its LAN address
    ("127.0.0.1", "127.0.0.1:20068", "https://127.0.0.1:20068"),        # scheme differs
    ("127.0.0.1", "127.0.0.1:20068", "null"),
    ("127.0.0.1", "127.0.0.1:20068", None),
    ("127.0.0.1", "", "http://127.0.0.1:20068"),
])
def test_everything_else_goes_upstream_as_sent(client, host, origin):
    assert serve.local_origin(client, host, origin, "http://127.0.0.1:20068/tv/", UP) == {}


def test_a_foreign_referer_is_left_alone_even_when_origin_is_rewritten():
    out = serve.local_origin("127.0.0.1", "127.0.0.1:20068", "http://127.0.0.1:20068", "http://evil.example/x", UP)
    assert out == {"Origin": "http://127.0.0.1:20008"}


class _Recorder(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen: ClassVar[list[dict]] = []

    def log_message(self, *a):  # quiet
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        self.seen.append({k.lower(): v for k, v in self.headers.items()})
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")


def _start(server: ThreadingHTTPServer) -> None:
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()


def test_through_the_proxy_the_upstream_sees_its_own_origin_once():
    _Recorder.seen = []
    up = ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
    _start(up)
    handler = type("H", (serve.Handler,), {"upstream": urllib.parse.urlsplit(f"http://127.0.0.1:{up.server_port}")})
    proxy = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    _start(proxy)
    try:
        own = f"127.0.0.1:{proxy.server_port}"
        for origin in (f"http://{own}", "http://evil.example"):
            conn = http.client.HTTPConnection("127.0.0.1", proxy.server_port, timeout=10)
            conn.request("POST", "/api/auth/login", body=b"{}", headers={
                "Host": own, "origin": origin, "Referer": f"http://{own}/tv/", "Content-Type": "application/json"})
            resp = conn.getresponse()
            assert (resp.status, resp.read()) == (200, b"ok")
            conn.close()
    finally:
        proxy.shutdown()
        up.shutdown()
        proxy.server_close()
        up.server_close()
    mine, foreign = _Recorder.seen
    assert mine["host"] == f"127.0.0.1:{up.server_port}"
    assert mine["origin"] == f"http://127.0.0.1:{up.server_port}"
    assert mine["referer"] == f"http://127.0.0.1:{up.server_port}/tv/"
    assert foreign["origin"] == "http://evil.example"
    assert foreign["referer"] == f"http://{own}/tv/"
