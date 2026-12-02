"""The engine's HTTP API (docs/OPENING-ENGINE.md "The engine's API"): qBittorrent's Web API v2 subset that
app/qbit.py uses, same shapes, plus /api/v2/clearstream/{focus,metainfo,release,handover,health} and (day 28,
lease.py) {warm,adopt}.

No libtorrent import: the handler talks to any object with the Engine's methods, so tests drive it with a fake.
"""

from __future__ import annotations

import contextlib
import dataclasses
import email.parser
import email.policy
import hmac
import json
import logging
import os
import socketserver
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from opening_engine import errors, lease

log = logging.getLogger("opening_engine.api")

MAX_BODY = 8 * 1024 * 1024  # a .torrent of a large pack is a few MB at most
QBIT_PRIORITIES = {0, 1, 6, 7}
SWAP_TRIES = 3  # round 6: a call that met a handle swap runs again, at most this many times in all (``_route``)
INVALID_HANDLE = "invalid torrent handle"  # libtorrent's error for a handle taken out of the session (round 7)


class Server(ThreadingHTTPServer):
    """TCP: the prototype and tests. Production serves on a Unix socket (``UnixServer``)."""

    daemon_threads = True

    def __init__(self, address: tuple[str, int], engine: Any, token: str) -> None:
        if not token:
            raise ValueError("the engine API needs a token")
        self.engine = engine
        self.token = token
        super().__init__(address, Handler)


class UnixServer(socketserver.ThreadingUnixStreamServer):
    """The production API: a Unix socket in a folder only the app and the engine mount. No network port at all, so
    gluetun's firewall needs no new input port, and nothing on the backend network or in the tunnel can reach it."""

    daemon_threads = True

    def __init__(self, path: str, engine: Any, token: str) -> None:
        if not token:
            raise ValueError("the engine API needs a token")
        self.engine = engine
        self.token = token
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)  # a socket left by the last run
        old = os.umask(0o117)  # srw-rw----: the engine's user and group (the app's PGID)
        try:
            super().__init__(path, UnixHandler)
        finally:
            os.umask(old)

    def server_bind(self) -> None:
        super().server_bind()
        self.server_name, self.server_port = "engine", 0


class Handler(BaseHTTPRequestHandler):
    server: Server
    protocol_version = "HTTP/1.1"

    def log_message(self, *args: object) -> None:
        pass

    # --- plumbing ---
    def _send(self, code: int, body: Any = "", ctype: str = "application/json", cookie: bool = False) -> None:
        if isinstance(body, bytes):
            data = body
        elif isinstance(body, str):
            data, ctype = body.encode(), "text/plain; charset=UTF-8"
        else:
            data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if cookie:
            self.send_header("Set-Cookie", f"SID={self.server.token}; HttpOnly; SameSite=Strict; path=/")
        self.end_headers()
        self.wfile.write(data)

    def _authorised(self) -> bool:
        token = self.server.token
        given = self.headers.get("X-Engine-Token") or ""
        cookies = [c.strip()[4:] for c in (self.headers.get("Cookie") or "").split(";") if c.strip().startswith("SID=")]
        return any(hmac.compare_digest(v.encode(), token.encode()) for v in [given, *cookies] if v)

    def _form(self) -> tuple[dict[str, list[str]], list[bytes]]:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ValueError("body too large")
        raw = self.rfile.read(length) if length else b""
        ctype = self.headers.get("Content-Type") or ""
        if ctype.startswith("multipart/form-data"):
            msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
                b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + raw)
            fields: dict[str, list[str]] = {}
            files: list[bytes] = []
            for part in msg.iter_parts():
                payload = part.get_payload(decode=True) or b""
                if part.get_filename():
                    files.append(payload)
                else:
                    fields.setdefault(str(part.get_param("name", header="content-disposition")), []).append(
                        payload.decode())
            return fields, files
        if ctype.startswith("application/json"):
            return {"json": [raw.decode()]}, []
        return parse_qs(raw.decode(), keep_blank_values=True), []

    def _route(self, method: str) -> None:
        url = urlsplit(self.path)
        try:
            if url.path == "/api/v2/auth/login" and method == "POST":
                form, _ = self._form()
                ok = hmac.compare_digest((form.get("password") or [""])[0].encode(), self.server.token.encode())
                self._send(200 if ok else 403, "Ok." if ok else "Fails.", cookie=ok)
                return
            if not self._authorised():
                self._send(403, "Forbidden")
                return
            query = parse_qs(url.query)
            form, files = self._form() if method != "GET" else ({}, [])

            def once() -> None:
                if method == "GET":
                    self._get(url.path, query)
                else:
                    self._post(url.path, form, files)

            engine = self.server.engine
            for attempt in range(SWAP_TRIES):
                try:
                    once()
                    break
                except RuntimeError as exc:
                    # Round 6 (the desk's MINOR): a torrent taken out and added again meanwhile (an adopt's fresh
                    # handle, a tunnel change's ``_readd_all``) left this call holding its old handle. Once that swap
                    # is done (it holds the engine's lock), the call runs again on the new handle; every call that
                    # reads a handle is a read, or sets the same state again (focus, priorities, pause; a repeated
                    # adopt answers ok). A torrent really gone answers 404 on the next try (Unknown). Round 7 (the
                    # desk's MINOR 3): only libtorrent's own "invalid torrent handle", never any other error.
                    if INVALID_HANDLE not in str(exc) or attempt == SWAP_TRIES - 1:
                        raise
                    with engine.lock:
                        pass
        except errors.Unknown:
            self._send(404, "Not Found")
        except errors.NoMetadata:
            self._send(409, {"error": "no_metadata"})
        except errors.Conflict as exc:  # day 28 round 2: an adopt over files already there
            self._send(409, {"error": "conflict", "detail": str(exc)[:200]})
        except errors.VpnDown:
            self._send(503, {"error": "vpn_down"})
        except (ValueError, KeyError) as exc:
            self._send(400, {"error": str(exc)[:200]})
        except Exception:
            log.exception("engine API error")
            self._send(500, {"error": "internal"})

    def do_GET(self) -> None:
        self._route("GET")

    def do_POST(self) -> None:
        self._route("POST")

    # --- routes ---
    def _get(self, path: str, q: dict[str, list[str]]) -> None:
        e = self.server.engine
        key = (q.get("hash") or [""])[0].lower()
        if path == "/api/v2/app/version":
            self._send(200, "v5.1.0-clearstream-engine")
        elif path == "/api/v2/app/buildInfo":
            self._send(200, {"libtorrent": e.health().get("libtorrent"), "engine": "0.1"})
        elif path == "/api/v2/torrents/info":
            hashes = {h for h in (q.get("hashes") or [""])[0].lower().split("|") if h}
            self._send(200, e.infos(hashes, (q.get("category") or [None])[0]))
        elif path == "/api/v2/torrents/files":
            self._send(200, e.files(key))
        elif path == "/api/v2/torrents/properties":
            self._send(200, e.properties(key))
        elif path == "/api/v2/torrents/pieceStates":
            self._send(200, e.piece_states(key))
        elif path == "/api/v2/clearstream/metainfo":
            self._send(200, e.metainfo(key), "application/x-bittorrent")
        elif path == "/api/v2/clearstream/health":
            self._send(200, e.health())
        else:
            self._send(404, "Not Found")

    def _post(self, path: str, form: dict[str, list[str]], files: list[bytes]) -> None:
        e = self.server.engine

        def one(name: str, default: str = "") -> str:
            return (form.get(name) or [default])[0]

        hashes = [h for h in one("hashes").lower().split("|") if h]
        if path == "/api/v2/torrents/add":
            play = one("clearstream_play") == "true"
            common: dict[str, Any] = {"save_path": one("savepath"), "category": one("category"), "play": play}
            # Day 28 (lease.py): a warm, v1-additive; one per add (each torrent of the add gets its own lease)
            asked = lease.ask(one("clearstream_warm"), one("clearstream_warm_bytes"), time.monotonic(),
                              one("clearstream_warm_file"))  # (round 4: "pick", a pack's episode: the app's file)
            if asked is not None:
                keys = [e.add(torrent=t, magnet=None, **common, warming=dataclasses.replace(asked)) for t in files]
                keys += [e.add(torrent=None, magnet=u.strip(), **common, warming=dataclasses.replace(asked))
                         for u in one("urls").split("\n") if u.strip()]
                self._send(200, "Ok." if keys else "Fails.")
                return
            keys = [e.add(torrent=t, magnet=None, **common) for t in files]
            keys += [e.add(torrent=None, magnet=u.strip(), **common) for u in one("urls").split("\n") if u.strip()]
            self._send(200, "Ok." if keys else "Fails.")
        elif path == "/api/v2/torrents/filePrio":
            priority = int(one("priority"))
            if priority not in QBIT_PRIORITIES:
                raise ValueError("priority must be 0, 1, 6 or 7")
            e.set_file_priority(one("hash").lower(), [int(i) for i in one("id").split("|") if i], priority)
            self._send(200)
        elif path in ("/api/v2/torrents/stop", "/api/v2/torrents/start"):
            # qBittorrent answers 200 and skips a hash it doesn't hold. A 404 here would also make QbitClient take
            # the engine for a qBittorrent older than 5 and retry /pause.
            for k in hashes:
                with contextlib.suppress(errors.Unknown):
                    e.pause(k, path.endswith("stop"))
            self._send(200)
        elif path == "/api/v2/torrents/delete":
            for k in hashes:  # a hash just handed over is gone: qBittorrent's delete takes it from there
                with contextlib.suppress(errors.Unknown):
                    e.remove(k, delete_files=one("deleteFiles") == "true")
            self._send(200)
        elif path in ("/api/v2/torrents/topPrio", "/api/v2/torrents/toggleFirstLastPiecePrio"):
            self._send(200)  # no queue, and the engine places the opening itself
        elif path == "/api/v2/clearstream/focus":
            body = json.loads(one("json", "{}"))
            if not isinstance(body, dict):
                raise ValueError("focus takes a JSON object")
            self._send(200, e.focus(str(body.get("hash", "")).lower(), body))
        elif path == "/api/v2/clearstream/release":
            self._send(200, e.release(one("hash").lower()))
        elif path == "/api/v2/clearstream/warm":  # day 28 (lease.py): renew warms; answers those still held
            seconds = lease.number(one("lease"), "lease", lease.LEASE_MAX)
            self._send(200, {"held": e.renew(hashes, seconds)})
        elif path == "/api/v2/clearstream/adopt":  # day 28: the press takes its member's warm
            self._send(200, e.adopt_warm(one("hash").lower(), one("savepath")))
        else:
            self._send(404, "Not Found")


class UnixHandler(Handler):
    def address_string(self) -> str:  # a Unix socket's peer has no address
        return "unix"
