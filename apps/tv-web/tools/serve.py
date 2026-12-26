#!/usr/bin/env python3
"""Serve the TV app at /tv/ on the same origin as a Clearstream server (stdlib only).

    python3 -I tools/serve.py --upstream http://127.0.0.1:8000 --port 8001 [--host 0.0.0.0]

Everything under /tv/ comes from www/; every other path is forwarded to the upstream server
unchanged (cookies, Range, CSRF header, streaming bodies). The page, the API and the HLS
fragments then share one origin, so the session cookie (SameSite=Strict, HttpOnly) and the
CSRF header work exactly as in the web app. This is what the proposed server change
(README, "Server requests": mount www/ at /tv/) does inside the server; until then it lets a
TV, or the tests, use the app. /tv/ responses carry the server's CSP so the tests catch
anything the real mount would block.

The server refuses sign-in and other writes whose Origin is not its own ("This request came
from another site"). The browser's Origin is this proxy's (http://127.0.0.1:PORT), so for a
browser on this machine, and only then, the proxy states the upstream's origin instead
(local_origin below). Every other request (a TV on the LAN, another port, another site, a
name that is not a loopback address) goes upstream as sent, and the server's check stays strict.
"""

from __future__ import annotations

import argparse
import http.client
import ipaddress
import mimetypes
import posixpath
import socketserver
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WWW = Path(__file__).resolve().parent.parent / "www"
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "host", "content-length"}
CSP = ("default-src 'self'; img-src 'self' data: https://images.metahub.space https://*.metahub.space "
       "https://image.tmdb.org https://*.image.tmdb.org; media-src 'self' blob:; script-src 'self'; "
       "style-src 'self'; connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
       "frame-ancestors 'none'; form-action 'self'")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("font/woff2", ".woff2")


def _loopback(name: str) -> bool:
    if name.lower() == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(name)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return (mapped or ip).is_loopback


def local_origin(client: str, host: str, origin: str | None, referer: str | None,
                 upstream: urllib.parse.SplitResult) -> dict[str, str]:
    """Origin/Referer to send upstream in place of the browser's, or {} to send them as they are.

    Only a page this proxy served, to a browser on this machine, at a loopback address: the
    client is loopback, the Host the browser used is a loopback address or localhost (a DNS
    name pointing at 127.0.0.1 is not enough), and Origin is exactly http://<that Host>.
    """
    if not host or not origin or not _loopback(client):
        return {}
    try:
        name = urllib.parse.urlsplit("//" + host).hostname or ""
    except ValueError:
        return {}
    own = "http://" + host
    if not _loopback(name) or origin != own:
        return {}
    there = f"{upstream.scheme}://{upstream.netloc}"
    out = {"Origin": there}
    if referer and referer.startswith(own + "/"):
        out["Referer"] = there + referer[len(own):]
    return out


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    upstream: urllib.parse.SplitResult

    def log_message(self, fmt: str, *args: object) -> None:  # quiet: one line per error only
        if args and str(args[1] if len(args) > 1 else "").startswith(("4", "5")):
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def do_GET(self) -> None:
        self._dispatch()

    def do_HEAD(self) -> None:
        self._dispatch()

    def do_POST(self) -> None:
        self._dispatch()

    def do_PUT(self) -> None:
        self._dispatch()

    def do_DELETE(self) -> None:
        self._dispatch()

    def _dispatch(self) -> None:
        path = urllib.parse.urlsplit(self.path).path
        if path in ("/tv", "/tv/") or path.startswith("/tv/"):
            self._static(path)
        else:
            self._proxy()

    def _static(self, path: str) -> None:
        if path == "/tv":
            self.send_response(308)
            self.send_header("Location", "/tv/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        rel = posixpath.normpath(urllib.parse.unquote(path[len("/tv/"):]) or "index.html").lstrip("/")
        target = (WWW / rel).resolve()
        if rel.startswith("..") or WWW not in target.parents and target != WWW or not target.is_file():
            self.send_error(404)
            return
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _proxy(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        headers["Host"] = self.upstream.netloc
        swap = local_origin(self.client_address[0], self.headers.get("Host") or "", self.headers.get("Origin"),
                            self.headers.get("Referer"), self.upstream)
        for name in swap:
            for k in [k for k in headers if k.lower() == name.lower()]:
                del headers[k]
        headers.update(swap)
        conn_cls = http.client.HTTPSConnection if self.upstream.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(self.upstream.netloc, timeout=120)
        try:
            conn.request(self.command, self.path, body=body, headers=headers)
            resp = conn.getresponse()
        except OSError:
            self.send_error(502, "Clearstream server unreachable")
            return
        self.send_response(resp.status, resp.reason)
        chunked = resp.getheader("Content-Length") is None and self.command != "HEAD" and resp.status not in (204, 304)
        for k, v in resp.getheaders():
            if k.lower() not in HOP:
                self.send_header(k, v)
        if resp.getheader("Content-Length") is not None:
            self.send_header("Content-Length", resp.getheader("Content-Length"))
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            while True:
                chunk = resp.read1(256 * 1024) if self.command != "HEAD" else b""
                if not chunk:
                    break
                if chunked:
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                else:
                    self.wfile.write(chunk)
            if chunked:
                self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--upstream", required=True, help="Clearstream server, e.g. http://127.0.0.1:8000")
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to let a TV on the LAN reach it")
    args = ap.parse_args()
    Handler.upstream = urllib.parse.urlsplit(args.upstream.rstrip("/"))
    socketserver.TCPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True
    print(f"TV app on http://{args.host}:{args.port}/tv/ -> {args.upstream}", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
