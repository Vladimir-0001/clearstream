"""The public App Store review demo (day 39, docs/APP-STORE-DEMO.md): CLEARSTREAM_DEMO=true.

**What it is.** A server App Review (and anyone who reads the review notes) can sign in to with the demo account and
watch what app/demofilms.py lists - nothing else. It runs on its own compose project with its own data
(deployment/demo/), on a Docker network with no route out; this module is the app's half of that isolation:

* ``DemoGuard``: an ASGI layer outside the rest. Reads answer except the administrator's, the sources' and the
  search's (they'd name downloads); changes answer only from ``WRITES`` (sign in and out, the watchlist, resume points,
  the player's own calls). Everything else is a 404 "not part of the demo", before any route runs.
* ``SeedTransport``: the httpx transport of the app's shared client (Cinemeta, artwork). Every answer comes from the
  seed folder that ``scripts/demo/seed.py`` builds once: each title's Cinemeta details, the popular list and the
  search made from those alone, and their artwork. Any other request raises ``httpx.ConnectError`` (logged), so no
  copyrighted title can ever reach a Home row, a Browse page, a search or a poster, and nothing leaves the box.
* ``EmptyQbitTransport``: the torrent client's transport. It answers as a qBittorrent with nothing in it (so Home and
  Downloads read "nothing downloading", not "the downloader is down") and refuses every change with a 403.

Off (the default) none of this is built: ``build_state`` and ``create_app`` add it only when ``settings.demo``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app import artwork, vod
from app.config import Settings
from app.demofilms import TITLES
from app.logging_setup import request_id_var

log = logging.getLogger(__name__)

NOT_IN_DEMO = "This isn't part of the demo. Pick a film on Home to play it."
FULL = "The demo is busy right now. Please try again in a few minutes."
RESTING = "The demo has shown all the film it can for today. Please come back tomorrow."
SLOW = "Too many people are watching right now. Please try again in a few minutes."
# Film downloads the visitors may have open together. The door (deployment/demo/door.conf media_all) stops everybody at
# 24, so two places are always the reviewer's.
VISITORS_FILMS = 22
FILM_BYTES = re.compile(r"/api/media/(?:[^/]+/(?:stream|transcode)|hls/(?P<hls>[^/]+)/(?!stats$)[^/]+)")  # as the door
# What a player asks before the first byte. Refused here it says "busy" and offers another try. Refused only at the
# bytes, it takes the file for one it can't play and asks for a conversion: the last thing a full one-CPU host needs.
FILM_START = re.compile(r"/api/media/[^/]+/(?:playback-info|hls)")
SWEEP_SECONDS = 600.0  # between two looks for visitors who left

# Reads (GET, HEAD) never answered here: the administrator's pages, the sources' and the search's (a download's
# name), and the TV and device sign-in (a person's devices).
READS_REFUSED = re.compile(
    r"/api/(admin|catalogs|caretaker|providers|search|sources|smart-get|ready-ahead)(/.*)?"
    r"|/api/entertainment/releases/.*"
    r"|/api/auth/(devices|tv/.*|device/.*)"
    r"|/api/playback/[^/]+/copies"  # Switch copy's list names library files; one copy of each free film here
)
# Changes the demo makes: signing in and out, the person's own list and resume points, the player's calls.
WRITES = re.compile(
    r"POST /api/auth/(login|demo|logout)"
    r"|PUT /api/auth/language"
    r"|(PUT|DELETE) /api/entertainment/recommendations/dismiss/[^/]+/[^/]+"
    r"|POST /api/entertainment/recommendations/refresh"
    r"|(PUT|DELETE) /api/entertainment/watchlist/[^/]+/[^/]+"
    r"|POST /api/firstrun/(again|done)"
    r"|POST /api/free/tt\d+/fetch"
    r"|DELETE /api/media/hls/[^/]+"
    r"|POST /api/media/hls/[^/]+/(back|park)"
    r"|POST /api/media/\d+/(warm|health/check|diagnostic)"  # diagnostic: the player's fault reports (logged)
    r"|(DELETE /api/media/\d+/health/played|POST /api/media/\d+/health/played/confirm)"
    r"|POST /api/media/screens/take-back"
    r"|(PUT|DELETE) /api/playback/\d+"
    r"|POST /api/playback/\d+/restore"
    r"|PUT /api/playback/\d+/tracks"
)


def allowed(method: str, path: str) -> bool:
    """Whether the demo answers ``method path`` (only /api/ is held; the page, its files and /healthz always answer)."""
    if not path.startswith("/api/"):
        return True
    if method in {"GET", "HEAD"}:
        return READS_REFUSED.fullmatch(path) is None
    return WRITES.fullmatch(f"{method} {path}") is not None


def resting(settings: Settings) -> bool:
    """Whether the day's traffic for visitors is used up: scripts/demo/host.sh leaves this file then, and takes it away
    the next day. The reviewer carries on."""
    return (settings.data_dir / "visitors-rest").exists()


class DemoGuard:
    """A 404 for every /api/ request the demo doesn't answer (``allowed``), before the rate limiter and any route. And
    a 429 for a visitor's film (its start and its bytes) when ``VISITORS_FILMS`` are running or the demo is
    ``resting``, never for the reviewer's: App Review must always be able to play."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.films = 0  # visitors' film downloads running now

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and not allowed(str(scope.get("method", "")).upper(), scope["path"]):
            log.info("not part of the demo", extra={"method": str(scope.get("method", ""))[:16],
                                                     "path": scope["path"][:200]})
            await JSONResponse({"detail": NOT_IN_DEMO, "request_id": request_id_var.get()},
                               status_code=404)(scope, receive, send)
            return
        read = scope["type"] == "http" and scope["method"] == "GET"
        film = FILM_BYTES.fullmatch(scope["path"]) if read else None
        starts = read and FILM_START.fullmatch(scope["path"]) is not None
        if not (film or starts) or await run_in_threadpool(self._reviewers, scope, film["hls"] if film else None):
            await self.app(scope, receive, send)
            return
        rest = await run_in_threadpool(resting, scope["app"].state.cs.settings)
        if rest or self.films >= VISITORS_FILMS:
            await JSONResponse({"detail": RESTING if rest else SLOW, "request_id": request_id_var.get()},
                               status_code=429, headers={"Retry-After": "5"})(scope, receive, send)
            return
        if starts:
            await self.app(scope, receive, send)
            return
        self.films += 1
        try:
            await self.app(scope, receive, send)
        finally:
            self.films -= 1

    @staticmethod
    def _reviewers(scope: Scope, hls: str | None) -> bool:
        """Whether the reviewer's own account asks for this film (one of its HLS sessions, which AirPlay may ask for
        without a sign-in, or its sign-in)."""
        from app.deps import require_session  # (app.deps imports the clients this module builds)

        state = scope["app"].state.cs
        if hls and (movie := vod.get(hls) or vod.parked(hls)) is not None:
            account = movie.account
        else:
            try:
                account = require_session(Request(scope), state).username
            except HTTPException:
                return False
        return bool(account == state.auth.demo_guest())


# --- The seed: what scripts/demo/seed.py saved, read once -------------------------------------------------------

CINEMETA = frozenset({"v3-cinemeta.strem.io", "cinemeta-live.strem.io"})
CATALOGS = "cinemeta-catalogs.strem.io"
_META_PATH = re.compile(r"/meta/(movie|series)/(tt\d+)\.json")
_CATALOG_PATH = re.compile(r"(?:/top)?/catalog/(movie|series)/top(?:/([^/]+))?\.json")


@dataclass
class Seed:
    """Each title's Cinemeta-shaped details (``metas``, in demofilms.TITLES order) and its artwork (URL -> file)."""

    root: Path
    metas: list[dict[str, Any]] = field(default_factory=list)
    art: dict[str, tuple[Path, str]] = field(default_factory=dict)

    @classmethod
    def load(cls, root: Path) -> Seed:
        seed = cls(root)
        for film in TITLES:
            path = root / "meta" / f"{film.imdb}.json"
            try:
                meta = json.loads(path.read_text(encoding="utf-8"))["meta"]
            except (OSError, ValueError, KeyError, TypeError):
                log.warning("demo seed has no details for a title", extra={"imdb": film.imdb})
                continue
            if isinstance(meta, dict) and meta.get("id") == film.imdb and _kind(meta) == film.kind:
                # The licence, and the credit it asks for, where the web, the iPhone app and a TV all show it.
                about = str(meta.get("description") or "").strip()
                free = "Free film" if film.kind == "movie" else "Free show"
                meta["description"] = f"{about} {free}: {film.licence_line}.".strip()
                seed.metas.append(meta)
        try:
            index = json.loads((root / "art" / "index.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            index = {}
        for url, entry in (index.items() if isinstance(index, dict) else ()):
            if not isinstance(entry, dict) or not isinstance(entry.get("file"), str):
                continue
            file = (root / "art" / entry["file"]).resolve()
            if file.parent == (root / "art").resolve() and file.is_file():
                seed.art[url] = (file, str(entry.get("type") or "image/jpeg"))
        log.info("demo seed loaded", extra={"titles": len(seed.metas), "images": len(seed.art)})
        return seed

    def meta(self, imdb: str) -> dict[str, Any] | None:
        return next((m for m in self.metas if m.get("id") == imdb), None)

    def catalog(self, kind: str, extras: dict[str, str]) -> list[dict[str, Any]]:
        """Cinemeta's popular list (or its search) made from the demo's own titles alone."""
        metas = [m for m in self.metas if _kind(m) == kind]
        if genre := extras.get("genre"):
            metas = [m for m in metas if genre.lower() in (g.lower() for g in _genres(m))]
        if words := extras.get("search", "").strip().lower():
            metas = [m for m in metas if all(w in str(m.get("name", "")).lower() for w in words.split())]
        try:
            skip = max(0, int(extras.get("skip", "0")))
        except ValueError:
            skip = 0
        return metas[skip:skip + 50]


def _kind(meta: dict[str, Any]) -> str:
    return "series" if meta.get("type") == "series" else "movie"


def _genres(meta: dict[str, Any]) -> Iterable[str]:
    found = meta.get("genres") or meta.get("genre") or []
    return [g for g in found if isinstance(g, str)] if isinstance(found, list) else []


def _extras(text: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in (text or "").split("&"):
        key, sep, value = part.partition("=")
        if sep:
            out[unquote(key)] = unquote(value)
    return out


class SeedTransport(httpx.AsyncBaseTransport):
    """The shared client's transport in the demo: Cinemeta and artwork from ``Seed``, every other request refused."""

    def __init__(self, seed: Seed) -> None:
        self.seed = seed
        self.refused = 0  # requests refused (tests; the log says each one)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url, host, path = str(request.url), request.url.host, request.url.path
        if request.method == "GET":
            if host in CINEMETA and (found := _META_PATH.fullmatch(path)):
                meta = self.seed.meta(found.group(2))
                known = meta is not None and _kind(meta) == found.group(1)
                return _json({"meta": meta}) if known else httpx.Response(404, request=request)
            if (host == CATALOGS or host in CINEMETA) and (found := _CATALOG_PATH.fullmatch(path)):
                return _json({"metas": self.seed.catalog(found.group(1), _extras(found.group(2)))})
            if url in self.seed.art:
                file, kind = self.seed.art[url]
                body = await asyncio.to_thread(file.read_bytes)  # off the loop (test_platform_event_loop)
                return httpx.Response(200, content=body, headers={"content-type": kind})
        self.refused += 1
        log.warning("demo refused an outbound request", extra={
            "host": (host or "")[:200], "path": path[:200], "method": request.method})
        raise httpx.ConnectError("the demo makes no outbound connections", request=request)


def prewarm(state: Any) -> bool:
    """Every seeded picture encoded once into the household folder (artwork.prewarm_household), at start-up: the
    reviewer's first Home shows WebP posters from this box, never a 307 to the picture's own site."""
    seed = getattr(getattr(state.http, "_transport", None), "seed", None)
    return isinstance(seed, Seed) and artwork.prewarm_household(state, list(seed.art))


def new_visitor(state: Any, address: str) -> str | None:
    """"Look around": an account of this visitor's own (docs/APP-STORE-DEMO.md "Everybody gets their own")."""
    from app.routers.playback import forget_name  # (the routers import this module)

    return state.auth.new_demo_visitor(partial(forget_name, state), address)


async def end_visitors_forever(state: Any) -> None:
    from app.routers.playback import forget_name

    while True:
        await asyncio.sleep(SWEEP_SECONDS)
        try:
            await asyncio.to_thread(state.auth.end_demo_visitors, partial(forget_name, state))
        except (sqlite3.Error, ValueError):  # a held disk lock: the next look, or the next visitor, removes them
            log.warning("demo visitors not swept", exc_info=True)


def _json(payload: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, content=json.dumps(payload).encode(), headers={"content-type": "application/json"})


class EmptyQbitTransport(httpx.AsyncBaseTransport):
    """A qBittorrent with nothing in it: reads answer empty, every change a 403. No socket is ever opened."""

    VERSION = "v5.0.2"

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v2/auth/login":
            return httpx.Response(200, text="Ok.", headers={"set-cookie": "SID=demo; HttpOnly; path=/"})
        if path == "/api/v2/app/version":
            return httpx.Response(200, text=self.VERSION)
        if path in {"/api/v2/torrents/info", "/api/v2/torrents/files", "/api/v2/torrents/pieceStates"}:
            return httpx.Response(200, json=[])
        if path == "/api/v2/sync/maindata":
            return httpx.Response(200, json={"rid": 1, "full_update": True, "torrents": {}, "categories": {},
                                             "tags": [], "server_state": _TRANSFER})
        if path == "/api/v2/transfer/info":
            return httpx.Response(200, json=_TRANSFER)
        return httpx.Response(403, text="Forbidden")


_TRANSFER = {"dl_info_speed": 0, "up_info_speed": 0, "dl_info_data": 0, "up_info_data": 0,
             "connection_status": "disconnected", "dht_nodes": 0}
