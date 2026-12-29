"""Player-only: what the App Store app gets, from any server (day 48; docs/APP-STORE-LISTING.md "The store app").

The app in the store plays what's already in a person's library. It has no Get & play, no search for copies, no
Downloads, no Add download, no Auto-get and no server administration, whichever server it opens and whoever signs in.
A person's own server can still be set up to download, in a browser; the store app never offers it.

**Who gets it.** The app says so itself: ``StaticPlayer/<version>`` in the user agent of every request it makes, fixed
when it is built. There is no setting, account or answer from the server that lifts it. The public demo (app/demo.py)
shows the same pages to every visitor. A browser, the TVs and the private app never send it and get everything.

**What it does**, in this order:

* ``PlayerOnlyGuard`` answers 404 before any route runs. Changes are allowed by name (``WRITES``), so a new one is
  refused until somebody decides; reads are refused by name (``READS_REFUSED``). tests/test_d48_player_only.py walks
  every route the app has and fails on one nobody has placed.
* The files of the pages that aren't there (``MODULES``) and the TV app are refused too: the code never arrives.
* ``page()`` cuts the marked parts out of index.html, so the page has no Downloads button to hide.
* ``asked()`` tells the routes, whose answers then never offer to get anything (app/grab.py ``cannot_fetch``).

``GET /api/app/hello`` answers ``"player_only": true``. The store app opens no server that doesn't: an older one would
show it everything.
"""

from __future__ import annotations

import logging
import posixpath
import re
from contextvars import ContextVar
from typing import Any

from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.logging_setup import request_id_var

log = logging.getLogger(__name__)

PRODUCT = b"StaticPlayer/"  # mobile/: the store app's user agent
WORDS = "This app plays what's already in your library."
NOT_HERE = "Not in your library"
NOT_READY = "Your server isn't ready right now. Try again in a moment."

# Reads (GET, HEAD) this app never gets: everything that names a copy to get, and the server's own settings.
READS_REFUSED = re.compile(
    r"/api/(admin/(access|connectors|drives|health|smart-get)|caretaker|catalogs|firstrun|follows|providers|ready-ahead"
    r"|search|smart-get|sources|torrents)(/.*)?"
    r"|/api/entertainment/releases/.*"
    r"|/api/system/report"  # the administrator's report names downloads and sources
    r"|/api/library/series/[^/]+/plan"  # the episodes "Get missing episodes" would get
    r"|/api/playback/[^/]+/copies"  # Switch copy: this app offers no other copy (its player reads none)
)
# Changes it may make: the person's sign-in, people, list and place in a film, and what the player asks for.
WRITES = re.compile(
    r"PUT /api/auth/(language|avatar)"
    r"|POST /api/auth/(setup|login|demo|switch|reauth|logout|logout/all|add|devices/sign-out-others|tv/switch)"
    r"|POST /api/auth/device/(start|poll|approve|deny|lookup)"
    r"|DELETE /api/auth/devices/[^/]+"
    r"|PUT /api/admin/(family|ratings-pin)"
    r"|POST /api/admin/accounts(/[^/]+/sign-out)?"
    r"|(PATCH|DELETE) /api/admin/accounts/[^/]+"
    r"|POST /api/entertainment/recommendations/refresh"
    r"|(PUT|DELETE) /api/entertainment/(recommendations/dismiss|watchlist)/[^/]+/[^/]+"
    r"|PUT /api/entertainment/artwork/[^/]+"
    r"|(PUT|DELETE) /api/playback/[^/]+"
    r"|PUT /api/playback/[^/]+/tracks"
    r"|POST /api/playback/[^/]+/restore"
    r"|PUT /api/title-pick"  # which title a file already here belongs to
    r"|POST /api/title-pick/undo"
    r"|POST /api/library/forget"
    r"|POST /api/media/(reindex|screens/take-back)"
    r"|POST /api/media/[^/]+/(diagnostic|warm|subtitles/find|health/check|health/played/confirm)"
    r"|DELETE /api/media/[^/]+/health/played"
    r"|DELETE /api/media/hls/[^/]+"
    r"|POST /api/media/hls/[^/]+/(back|park)"
    r"|POST /api/screens"
)
# Pages it doesn't have, as files (app/static). app.js never asks for them here; asked anyway, they aren't found.
MODULES = frozenset(f"{name}.js" for name in (
    "binge", "caretaker", "completion", "connectors", "dayone", "downloads", "firstrun", "health", "library-use",
    "smart", "sources"))

_asked: ContextVar[bool] = ContextVar("player_only", default=False)


def asked() -> bool:
    """Whether this request comes from the store app, or from anyone at the demo."""
    return _asked.get()


def settled(status: dict[str, Any]) -> dict[str, Any]:
    """An episode's state with nothing on its way: what is downloading isn't here."""
    if status.get("state") != "downloading":
        return status
    return {**status, "state": "missing", "media_id": None, "progress": None}


def is_store_app(scope: Scope) -> bool:
    return any(name == b"user-agent" and PRODUCT in value for name, value in scope.get("headers", ()))


def allowed(method: str, path: str) -> bool:
    """Whether the store app gets an answer to ``method path``."""
    if path.startswith("/api/"):
        if method in {"GET", "HEAD"}:
            return not READS_REFUSED.fullmatch(path)
        return bool(WRITES.fullmatch(f"{method} {path}"))
    real = posixpath.normpath("/" + path.lstrip("/"))  # /static/./downloads.js is the same file to StaticFiles
    if real == "/tv" or real.startswith("/tv/"):
        return False
    return not (real.startswith("/static/") and real.removeprefix("/static/") in MODULES)


def _per_app(send: Send) -> Send:
    """The same address answers the store app and a browser differently: a cache in front keeps the two apart. The
    API's other answers are ``no-store`` (app/middleware.py)."""
    async def varied(message: Message) -> None:
        if message["type"] == "http.response.start":
            MutableHeaders(scope=message).add_vary_header("User-Agent")
        await send(message)
    return varied


class PlayerOnlyGuard:
    """Outside the rate limiter and the routes, inside the request id, like ``DemoGuard``."""

    def __init__(self, app: ASGIApp, demo: bool = False) -> None:
        self.app, self.demo = app, demo

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        store = is_store_app(scope)
        method = str(scope.get("method", "")).upper()
        kept = allowed(method, scope["path"])
        if not kept or scope["path"] in {"/", "/sw.js"}:
            send = _per_app(send)
        if store and not kept:
            log.info("not in the store app", extra={"method": method[:16], "path": scope["path"][:200]})
            await JSONResponse({"detail": WORDS, "request_id": request_id_var.get()},
                               status_code=404)(scope, receive, send)
            return
        token = _asked.set(store or self.demo)
        try:
            await self.app(scope, receive, send)
        finally:
            _asked.reset(token)


# index.html's marked parts: <!--get-->…<!--/get--> is what the store app doesn't have,
# <!--demo-->…<!--/demo--> the demo's alone ("Look around"). Everybody else's page is the same bytes as with no marks
# and no demo parts at all.
_MARK = re.compile(r"<!--/?(?:get|demo)-->")


def page(html: str, player_only: bool = False, demo: bool = False) -> str:
    """index.html for one kind of visitor."""
    if player_only or demo:
        html = re.sub(r"<!--get-->.*?<!--/get-->", "", html, flags=re.S)
        html = html.replace("<html ", '<html data-player-only="" ', 1)
    if demo:
        html = html.replace("<html ", '<html data-demo="" ', 1)
    else:
        html = re.sub(r"<!--demo-->.*?<!--/demo-->", "", html, flags=re.S)
    return _MARK.sub("", html)
