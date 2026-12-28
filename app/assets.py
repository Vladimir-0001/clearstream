"""Content fingerprints, explicit browser caching and pre-compression for the small bundled UI.

Text assets (and the HTML shell) are compressed once, when the app starts, with gzip and, when the ``brotli``
package is installed (the image has it since day 24), Brotli; each request then picks a stored body instead of
gzipping 350 KB of JavaScript again (about 140 ms of CPU per app.js request on the NAS). Fonts and images are
already compressed and are served as they are. Day 23: JS and CSS are sent without comments and indentation
(app/strip.py), so the versions, ETags and compressed bodies are all of the served bytes. See
docs/FRONTEND-PERFORMANCE.md.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import mimetypes
import os
import re
from pathlib import Path

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, QueryParams
from starlette.responses import FileResponse, Response
from starlette.staticfiles import StaticFiles

from app.strip import strip, strippable

try:  # In the image since day 24 (requirements.txt): ~19 % smaller than gzip for app.js. A venv without it: gzip.
    import brotli
except ImportError:  # pragma: no cover - depends on the installed packages
    brotli = None

COMPRESSIBLE = (".js", ".css", ".svg", ".html", ".json", ".txt")
# Day 24: level 11 cost 1.5 s of every start for 2 % less than 10 (docs/FRONTEND-PERFORMANCE.md "Day 24: Brotli").
BROTLI_QUALITY = 10
# Compressed bodies by content digest, so building the app again (tests, reloads) doesn't redo Brotli.
_ENCODED: dict[str, dict[str, bytes]] = {}
# Stripped bodies by name and source digest, for the same reason (app.js takes ~0.2 s).
_STRIPPED: dict[tuple[str, str], bytes] = {}
log = logging.getLogger("clearstream.assets")


def served(name: str, body: bytes) -> bytes:
    """What the server sends for a file: JS and CSS without comments and indentation, except vendor files (already
    minified, with their licence) and anything the lexer isn't sure of, which is sent as written."""
    if not strippable(name):
        return body
    key = (name, hashlib.sha256(body).hexdigest())
    if key not in _STRIPPED:
        out, unsure = strip(body, name)
        if unsure:
            log.warning("serving %s as written: the comment stripper isn't sure (%s)", name, unsure)
        if len(_STRIPPED) >= 64:
            _STRIPPED.pop(next(iter(_STRIPPED)))
        _STRIPPED[key] = out
    return _STRIPPED[key]


def encodings(body: bytes) -> dict[str, bytes]:
    """The body pre-compressed as {"br": …, "gzip": …}; an encoding that doesn't make it smaller is left out."""
    digest = hashlib.sha256(body).hexdigest()
    if digest not in _ENCODED:
        found = {"gzip": gzip.compress(body, 9, mtime=0)}
        if brotli is not None:
            found["br"] = brotli.compress(body, quality=BROTLI_QUALITY)
        if len(_ENCODED) >= 64:
            _ENCODED.pop(next(iter(_ENCODED)))
        _ENCODED[digest] = {name: data for name, data in found.items() if len(data) < len(body)}
    return _ENCODED[digest]


def accepted(accept_encoding: str) -> set[str]:
    """Content codings a request's Accept-Encoding allows (q=0 refuses one)."""
    allowed = set()
    for part in accept_encoding.lower().split(","):
        name, _, params = part.strip().partition(";")
        q = params.strip().removeprefix("q=") if params.strip().startswith("q=") else "1"
        try:
            if float(q) > 0:
                allowed.add(name.strip())
        except ValueError:
            continue
    return allowed


def matches(if_none_match: str, version: str) -> bool:
    """True when If-None-Match names any representation of this version ("v", "v-br", "v-gzip", W/ or *)."""
    for tag in if_none_match.split(","):
        tag = tag.strip().removeprefix("W/").strip('"')
        if tag == "*" or tag.removesuffix("-br").removesuffix("-gzip") == version:
            return True
    return False


def encoded_response(scope, body: bytes, version: str, media_type: str, variants: dict[str, bytes],
                     headers: dict[str, str]) -> Response:
    """A 304, or the smallest stored representation the client accepts, with a per-encoding strong ETag."""
    request = Headers(scope=scope)
    if matches(request.get("if-none-match", ""), version):
        return Response(status_code=304, headers={**headers, "ETag": f'"{version}"'})
    allowed = accepted(request.get("accept-encoding", ""))
    coding = next((c for c in ("br", "gzip") if c in variants and c in allowed), None)
    out = {**headers, "ETag": f'"{version}-{coding}"' if coding else f'"{version}"'}
    if variants:
        out["Vary"] = "Accept-Encoding"
    if coding:
        body = variants[coding]
        out["Content-Encoding"] = coding
    out["Content-Length"] = str(len(body))
    return Response(body if scope["method"] != "HEAD" else b"", headers=out, media_type=media_type)


class Shell:
    """The HTML shell, pre-compressed, with an ETag so a revisit revalidates with a 304 instead of 39 KB."""

    def __init__(self, html: str) -> None:
        self.body = html.encode()
        self.version = hashlib.sha256(self.body).hexdigest()[:20]
        self.variants = encodings(self.body)

    def response(self, scope) -> Response:
        return encoded_response(scope, self.body, self.version, "text/html; charset=utf-8", self.variants,
                                {"Cache-Control": "no-cache"})


# The files ``Assets`` serves versioned, compressed and (JS, CSS) stripped. Dependencies first: CSS/font and app/HLS
# URLs change with their contents too. Review of #637 (r2, P1-b): apps/tv-web/tests/strip23.test.js reads this list
# (with Python's ast, no import) to prove every stripped JS file keeps its tokens, so a new module can't be missed.
STATIC_NAMES = ["fonts/InterVariable.woff2", "fonts/InterLatin.woff2", "fonts/InterSymbols.woff2",
                "fonts/InterLatinExt.woff2", "vendor/hls.light.min.js", "favicon.svg", "apple-touch-icon.png",
                # day 30: app.js imports settings.js, so it comes first; day 31 (the review of #395, N2): and its
                # other pages in their own files, served versioned, compressed and stripped like it, not as written;
                # settings.js imports phone.js (Connect your phone), so that comes before it
                "grain.png", "base.css", "styles.css", "boot.js", "intro.js", "phone.js",
                "library-use.js", "caretaker.js", "wrongtitle.js", "settings.js", "accounts.js",
                # day 37: app.js imports system.js (Settings' page), which imports connectors.js, and completion.js
                "connectors.js", "sources.js", "link.js", "firstrun.js", "system.js", "completion.js",
                "player-stats.js", "episodes.js",
                # day 47: Downloads' rows (app.js imports it when Downloads opens)
                "downloads.js", "app.js"]


class LookupFiles(StaticFiles):
    """Day 24 (PT-84, docs/SECURITY.md "Day 24: security"): a path no file can have is not found. A NUL byte
    (``/static/x%00``) made Starlette's lookup raise ValueError: a 500 and three tracebacks (~14.7 KB of log) each."""

    def lookup_path(self, path: str) -> tuple[str, os.stat_result | None]:
        try:
            return super().lookup_path(path)
        except ValueError:  # embedded null byte; UnicodeEncodeError (a lone surrogate) is one too
            return "", None


class Assets(LookupFiles):
    def __init__(self, directory: Path) -> None:
        super().__init__(directory=directory)
        self.bodies: dict[str, bytes] = {}
        self.versions: dict[str, str] = {}
        self.variants: dict[str, dict[str, bytes]] = {}
        names = list(STATIC_NAMES)
        # Day 17: the Home Screen app's manifest and startup images, versioned like every other URL the shell names
        # (tests/test_performance.py: only current URLs are immutable).
        names += ["manifest.webmanifest", *sorted(f"launch/{p.name}" for p in (directory / "launch").glob("*.png"))]
        for name in names:
            body = served(name, (directory / name).read_bytes())
            if name.endswith((".css", ".js")):
                body = self.version_urls(body.decode()).encode()
            self.bodies[name] = body
            self.versions[name] = hashlib.sha256(body).hexdigest()[:20]
            self.variants[name] = encodings(body) if name.endswith(COMPRESSIBLE) else {}

    def version_urls(self, text: str) -> str:
        return re.sub(r'/static/([^\s"\'()<>?]+)(?:\?v=[\w.-]+)?',
                      lambda m: self.url(m[1]) if m[1] in self.versions else m[0], text)

    def url(self, name: str) -> str:
        return f"/static/{name}?v={self.versions[name]}"

    async def get_response(self, path: str, scope) -> Response:
        if path not in self.bodies or scope["method"] not in {"GET", "HEAD"}:
            response = await super().get_response(path, scope)
            response.headers["Cache-Control"] = "no-cache"
            return response
        version = self.versions[path]
        current = QueryParams(scope.get("query_string", b"").decode()).get("v") == version
        headers = {"Cache-Control": "public, max-age=31536000, immutable" if current else "no-cache"}
        return encoded_response(scope, self.bodies[path], version,
                                mimetypes.guess_type(path)[0] or "application/octet-stream",
                                self.variants[path], headers)


class ShellWorker:
    """static/sw.js, the app-shell service worker, with this build filled in: served at /sw.js so its scope is the
    whole app (day 17; docs/FRONTEND-PERFORMANCE.md "Day 17: the iPhone app's return"). Its build is the shell's
    ETag version, which changes with every bundled file (the shell names them all by content), so each deploy is a
    new worker and the browser's update check installs it. ``PRECACHE`` is what the first screen needs (install fails
    without it); the other versioned files are stored at install too, best effort, so a page of this build never
    fetches one after a newer build is live (day 17 review fixes)."""

    PRECACHE = ("base.css", "styles.css", "boot.js", "app.js", "fonts/InterLatin.woff2", "favicon.svg")

    def __init__(self, template: str, shell: Shell, assets: Assets, skip: frozenset[str] = frozenset()) -> None:
        # Not the icon, the manifest or the startup images (1.4 MB): iOS reads those when the icon is added, never
        # through the page, so the worker never answers them (day 18: the manifest was listed, against the docs).
        skip = {"apple-touch-icon.png", "manifest.webmanifest", *skip}
        urls = [assets.url(name) for name in assets.versions if name not in skip and not name.startswith("launch/")]
        body = (template.replace('"__BUILD__"', json.dumps(shell.version))
                .replace("[/*__PRECACHE__*/]", json.dumps(["/", *(assets.url(name) for name in self.PRECACHE)]))
                .replace("[/*__ASSETS__*/]", json.dumps(urls)))
        self.body = served("sw.js", body.encode())  # after the fill: the placeholders are comments
        self.version = hashlib.sha256(self.body).hexdigest()[:20]
        self.variants = encodings(self.body)

    def response(self, scope) -> Response:
        # no-cache: the browser's update check always sees the deployed worker (it also skips the HTTP cache itself).
        return encoded_response(scope, self.body, self.version, "text/javascript; charset=utf-8", self.variants,
                                {"Cache-Control": "no-cache"})


class FreshFiles(LookupFiles):
    """Static files every client revalidates (ETag), so an installed TV picks up a new UI on its next load. Day 23: the
    TV app's own JS and CSS are sent stripped like /static/'s, read again when the file changes. Day 24: every text
    file here (hls.js and index.html too) is pre-compressed like /static/'s at the same time, gzip and Brotli, with
    per-encoding ETags, so the gzip middleware passes it through instead of gzipping it on each request."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # By file: (mtime and size, served body, its version, its compressed bodies).
        self.prepared: dict[str, tuple[tuple[int, int], bytes, str, dict[str, bytes]]] = {}

    def prepare(self, path: str, file: str) -> tuple[bytes, str, dict[str, bytes]]:
        body = served(path, Path(file).read_bytes())
        return body, hashlib.sha256(body).hexdigest()[:20], encodings(body)

    async def get_response(self, path: str, scope) -> Response:
        response = await super().get_response(path, scope)
        if isinstance(response, FileResponse) and response.status_code == 200 and str(response.path).endswith(
                COMPRESSIBLE):
            stat, file = response.stat_result, str(response.path)
            seen = self.prepared.get(file)
            if seen is None or seen[0] != (stat.st_mtime_ns, stat.st_size):
                seen = self.prepared[file] = ((stat.st_mtime_ns, stat.st_size),
                                              *await run_in_threadpool(self.prepare, path, file))
            response = encoded_response(scope, seen[1], seen[2], response.media_type, seen[3], {})
            if "content-encoding" not in response.headers and "vary" in response.headers:
                del response.headers["vary"]  # the gzip middleware adds its own to a plain body; one is enough
        response.headers["Cache-Control"] = "no-cache"
        return response
