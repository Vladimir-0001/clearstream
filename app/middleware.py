"""ASGI middleware: request IDs + access logs, security headers, rate limiting, request body limits.

Client addresses come from ``request.client``, which uvicorn rewrites from X-Forwarded-For only when the
connecting peer is in FORWARDED_ALLOW_IPS (the reverse proxy hop). See docs/SECURITY.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import http.cookies as http_cookies
import logging
import re
import time
import uuid
from collections.abc import Collection, Iterable
from contextvars import ContextVar
from functools import lru_cache
from ipaddress import IPv4Network, IPv6Network, ip_address, ip_network
from typing import Any
from urllib.parse import parse_qs, urlsplit

import anyio
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import Settings
from app.logging_setup import request_id_var
from app.ratelimit import address_key
from app.security import REQUEST_LEASE, RequestLease, track_threads

log = logging.getLogger("clearstream.access")
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
# Day 21 (docs/STREAMING.md "Day 21: the download, shown honestly", item 4): a request held on purpose (Play's
# availability long poll, ``watch.held_availability``, sleeps until its answer changes or its ``wait`` ends) wrote
# an access line whose ``duration_ms`` was the hold: 1.10 s per poll read as slow work in triage. The line now also
# says ``held_ms``, the part of ``duration_ms`` spent held (``note_held``), only on a request that held, so the work
# is ``duration_ms - held_ms``; ``duration_ms`` itself is unchanged for every reader. A route's "requests repeated"
# line says ``held_ms`` of its slowest request when that one held (the address overflow line, many routes, doesn't).
# The box is a list the request's tasks share (the endpoint
# runs in a copy of this context: a value set there would not come back, a list's contents do).
_held_var: ContextVar[list[float] | None] = ContextVar("access_held", default=None)


def _refusal(request: Request, response: Response) -> dict[str, str]:
    """Day 26 (docs/STREAMING.md "Day 26: the first fragment and the 503s"): a 503's access line says which refusal it
    was (the exception's class name, ``main.http_error``; "-" when none was recorded) and its Retry-After. Ten 503s of a
    fragment on 2026-11-27 said neither, so triage couldn't tell a fragment still preparing from a start limit."""
    return {"refusal": str(getattr(request.state, "refusal", None) or "-")[:64],
            "retry_after": (response.headers.get("retry-after") or "-")[:16]}


def note_held(seconds: float) -> None:
    """Count ``seconds`` of this request as held (waiting on purpose, not working) on its access line."""
    box = _held_var.get()
    if box is not None and seconds > 0:
        box[0] += seconds
# The request ids ready-ahead and Follow record for their own adds and joins (watch.AUTOMATIC_KINDS): a client's
# X-Request-ID must never pass for one, or its Play would be taken for an automatic join (watch.pack_pick).
SERVICE_REQUEST_IDS = frozenset({"follow", "ready-ahead"})

# Day 28: a trailer plays in YouTube's privacy-enhanced player, framed only after a tap (docs/SECURITY.md).
TRAILER_FRAME_SRC = "frame-src https://www.youtube-nocookie.com; "
_CSP_TEMPLATE = (
    "default-src 'self'; "
    "img-src 'self' data:{img_hosts}; "
    "media-src 'self' blob:; script-src 'self'; style-src 'self'; connect-src 'self'; "
    + TRAILER_FRAME_SRC +
    "font-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)


def build_csp(image_hosts: set[str]) -> str:
    """CSP whose img-src admits only the allowlisted image hosts of enabled sources (and subdomains)."""
    hosts = "".join(f" https://{h} https://*.{h}" for h in sorted(image_hosts))
    return _CSP_TEMPLATE.format(img_hosts=hosts)


def tv_csp(csp: str) -> str:
    """PT-89 (docs/SECURITY.md "PT-89: the TV shell's bridge answers the TV page only"): the TV page (/tv, tv-web)
    frames nothing, so it may frame nothing. The Android TV shell's bridge reaches every frame of the page it shows;
    with no frame on the one page the bridge answers, no other origin's code ever runs where it could call it."""
    return csp.replace(TRAILER_FRAME_SRC, "frame-src 'none'; ")


CSP = build_csp(set())
SKIP_LIMIT_PATHS = {"/healthz", "/readyz"}
# Day 32: "/api/auth/switch" is NOT here: a switch holds a remembered session already (a household taps it many times
# a minute, and one address's ten sign-ins a minute must not refuse a child's tap); the only password it takes, the
# administrator's, goes through check_password's own wrong-password guard.
LOGIN_PATHS = {"/api/auth/login", "/api/auth/demo", "/api/auth/setup", "/api/auth/device/start", "/api/auth/reauth"}
# One address (a household behind one router) may use this many sessions' worth of the per-session budget.
ADDRESS_SESSIONS = 5
# Request bodies: every JSON body is small. The two exceptions are a .torrent upload (multipart, with room for
# the form around the file) and an administrator's magnet-list import (up to 5,000 links).
BODY_MAX = 64 * 1024
MULTIPART_OVERHEAD = 1024**2
CATALOG_BODY_MAX = 8 * 1024**2


class RequestContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        incoming = request.headers.get("x-request-id", "")
        usable = _REQUEST_ID_RE.match(incoming) and incoming.lower() not in SERVICE_REQUEST_IDS
        request_id = incoming if usable else uuid.uuid4().hex
        token = request_id_var.set(request_id)
        request.state.request_id = request_id
        held = [0.0]
        held_token = _held_var.set(held)
        started = time.perf_counter()
        status_code = 500
        path = request.scope["path"]  # day 23, PT-80: never request.url, which a malformed Host makes raise
        try:
            response = await call_next(request)
            status_code = response.status_code
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 1)
            _held_var.reset(held_token)
            held_ms = min(duration_ms, round(held[0] * 1000, 1))
            # Day 14 (PT-46): the rate limiter's own 429s write no access line; its "rate limited" line counts them.
            # Day 15 (PT-48): past ACCESS_FOLD_AFTER a minute, a sign-in's repeats of one route and status fold into
            # one "requests repeated" line (``_access_fold``).
            if (path not in SKIP_LIMIT_PATHS or status_code >= 400) and not (
                    status_code == 429 and getattr(request.state, "rate_limited", False)) and \
                    _access_fold(request, status_code, duration_ms, held_ms):
                log.info(
                    "request",
                    extra={
                        "method": request.method[:ACCESS_FIELD_MAX],  # day 16 (PT-50, PT-51): h11 takes any length
                        "path": path[:ACCESS_FIELD_MAX],
                        "_route": _file_route(request, path),  # day 32: the persisted file's copy, never the path
                        "status": status_code,
                        "duration_ms": duration_ms,
                        **({"held_ms": held_ms} if held_ms > 0 else {}),  # day 21: of duration_ms, held on purpose
                        **(_refusal(request, response) if status_code == 503 else {}),
                        # #380: a 409's planned reason, when its route gave one (Play's "already on disk")
                        **({"refusal": str(request.state.refusal)[:64]}
                           if status_code == 409 and getattr(request.state, "refusal", None) else {}),
                        "client": request.client.host if request.client else None,
                        **({"door": request.scope[DOOR_KEY]} if DOOR_KEY in request.scope else {}),  # day 28
                        "signed_in": _signed_in(request, status_code),  # day 26, PT-90: yes/no, never the account
                    },
                )
            request_id_var.reset(token)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        # Day 9 (docs/SECURITY.md "Day 9: security"): this origin's own pages send it a Referer (and nobody else
        # one), so a browser's request on the plain-HTTP LAN listener, where no Fetch Metadata comes, can show where
        # it came from (SiteGuardMiddleware, _unproven_on_plain_http). Other origins get nothing, as with no-referrer.
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        csp = getattr(request.app.state, "csp", CSP)
        if path == "/tv" or path.startswith("/tv/"):
            csp = tv_csp(csp)
        response.headers.setdefault("Content-Security-Policy", csp)
        if request.scope.get("scheme") == "https":
            # HTTPS only: the plain-HTTP LAN listener must not tell a browser to upgrade what it can't serve.
            max_age = request.app.state.cs.settings.hsts_max_age_seconds
            if max_age:
                response.headers.setdefault("Strict-Transport-Security", f"max-age={max_age}")
        if path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response


# Day 15 (pentest PT-48, docs/SECURITY.md "Day 15: PT-47 and PT-48"): with PT-46's caps, every allowed request still
# wrote one access line: one address with 5 sign-ins at their read budgets wrote 15.9 KiB/s (99.5 % access lines) and
# rolled the container's 30 MB of logs in about 31 minutes. Now each (sign-in, method, route, status) writes its first
# ACCESS_FOLD_AFTER lines in an ACCESS_FOLD_WINDOW, as before; the rest of that window write none, and its count goes
# into one "requests repeated" line when the window has closed (with the slowest of them). Never folded: a 5xx (the
# server's own errors), and every request of another key (a new route, status, sign-in or address). The route is the
# matched template (``/api/media/{media_id}/hls``), so ids and file names don't make keys; a path no route matched is
# one key per sign-in and status. A sign-in is a token seen valid lately (as the rate limiter's), else the address.
# At most ACCESS_FOLD_KEYS keys are remembered; past that the oldest is forgotten (its count is written first).
ACCESS_FOLD_AFTER = 60
ACCESS_FOLD_WINDOW = 60.0
ACCESS_FOLD_KEYS = 4096
ACCESS_FLUSH_EVERY = 1.0  # at most one look a second for closed windows, besides the timer (as REFUSAL_FLUSH_EVERY)
_UNROUTED = "(no route)"
# Day 16 (pentest cycle 16, docs/SECURITY.md "Day 16: pentest cycle 16"):
# - PT-50: a request no route matched was keyed by its raw path unless it was a 404, so the same-site guard's 403 (and
#   a body-limit 413), which come before the router, made a key per path: 12,000-character paths with no account
#   wrote 1080 KiB/s. Now every unmatched request is ``_UNROUTED`` whatever its status (a static file too: its access
#   line keeps the path), and an access line's ``path`` and ``method`` are cut to ACCESS_FIELD_MAX characters.
# - PT-51: h11 takes any method, and each made-up one on a real route (405) was a new key: the key now says "OTHER" for
#   a method outside STANDARD_METHODS.
# - PT-52: the key was one "who|method|route|status" string split with rsplit("|", 3), so a path with "|" forged the
#   method and route of a "requests repeated" line (the GPU gate counted 15 stream starts). It is a tuple now.
# - Day-15 "Next 1": the fold was per key only, so spreading over routes and sign-ins wrote 60 lines a minute for each.
#   Now one address (``address_key``: an IPv6 /64 is one) writes at most ACCESS_ADDRESS_LINES access lines in its
#   window (the rest fold into their own key's count) and opens at most ACCESS_ADDRESS_KEYS keys (past that its new
#   keys' requests fold into one "requests repeated" line per address, route ``_OVER``, method "*", status 0). The
#   busiest family address in the saved production logs of days 13-15 wrote 184 lines and about 34 keys a minute.
# - Day-16 review: that line said only how many, so the admin lost which routes and statuses were probed for the rest of
#   the minute. It now carries ``top``: its ACCESS_OVER_TOP busiest (method, route, status) with their counts, tallied
#   over at most ACCESS_OVER_TALLY of them per address (route and method as the key has them: shaped and cut), and
#   ``others``, the rest of its count. Its route, method and status stay as they were (the GPU gate counts it all).
ACCESS_FIELD_MAX = 200
ACCESS_ADDRESS_LINES = 300  # the address's 5 sessions' worth (ADDRESS_SESSIONS x ACCESS_FOLD_AFTER)
ACCESS_ADDRESS_KEYS = 128
ACCESS_OVER_TALLY, ACCESS_OVER_TOP = 16, 5
# Day 17 (docs/SECURITY.md "Day 17: server"; pentest 16 "Next 2"): the overflow line's ``repeats`` is split by who
# asked, so the GPU gate (scripts/sandbox/gpugate.py, the tools team's) can count only what may be a stream:
# ``refused`` (a 401/403 answer: never a stream), ``signed_in`` (not refused, from a sign-in or playback token seen
# valid lately) and ``signed_out`` (the rest: not refused, no known sign-in, as a made-up method's 405 or a static
# file). They add up to ``repeats``. A line without them is from before day 17 (the gate then counts all of
# ``repeats``, as on day 16).
ACCESS_REFUSED = (401, 403)
ACCESS_OVER_SPLIT = ("refused", "signed_in", "signed_out")
STANDARD_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "CONNECT", "TRACE"})
_OVER = "(over the address's keys)"


def _route_shape(request: Request) -> str:
    """The route a request matched (its path template); else ``_UNROUTED``."""
    route = request.scope.get("route")
    template = getattr(route, "path_format", None) or getattr(route, "path", None)
    if isinstance(template, str) and template:
        return template[:ACCESS_FIELD_MAX]
    return _UNROUTED


def _file_route(request: Request, path: str) -> str:
    """What the persisted log file says in place of an access line's path (day 32, the desk's privacy review of #434):
    the route's template (``/api/titles/{title_id}``), never the ids, names, hashes or session ids a path carries. A
    request no route matched keeps its first segment only (``/probe/{…}``, ``/static/{…}``); a single segment no route
    matched is ``/{…}`` (it may be anything a client typed; the known static pages are routes with templates)."""
    route = request.scope.get("route")
    template = getattr(route, "path_format", None) or getattr(route, "path", None)
    if isinstance(template, str) and template:
        return template[:ACCESS_FIELD_MAX]
    parts = path.split("/")
    if len(parts) > 2:
        return "/" + parts[1][:48] + "/{…}"
    return "/{…}" if len(parts) == 2 and parts[1] else "/"


def _access_key(request: Request, status_code: int) -> tuple[tuple[str, str, str, int], str]:
    """((who, method, route, status), the sign-in as the "requests repeated" line names it: 8 hex characters of its
    digest, or "")."""
    state = getattr(request.app.state, "cs", None)
    credential = _credential(request, state.settings) if state is not None else None
    if credential and _known_credential(request, state, credential):
        who = hashlib.sha256(credential.encode()).hexdigest()[:32]
        shown = who[:8]
    else:
        who, shown = "address:" + address_key(request.client.host if request.client else "unknown"), ""
    method = request.method if request.method in STANDARD_METHODS else "OTHER"
    return (who, method, _route_shape(request), status_code), shown


def _signed_in(request: Request, status_code: int) -> bool | None:
    """Day 26 (pentest PT-90): whether the request carried a sign-in or an HLS playback token seen valid lately; None
    when that can't be told. ``scripts/family_requests.py`` counts all but False as the family. Its review: a cookie
    or bearer fragment is judged by its playback token too (``_credential`` picks the cookie first, and fragments
    don't refresh the sign-in's memory), and a sign-in not seen lately (a restart, a long pause) that wasn't refused
    is None, never False. Never raises."""
    try:
        state = getattr(request.app.state, "cs", None)
        if state is None:
            return None
        credential = _credential(request, state.settings)
        playback = request.query_params.get("playback_token")
        if not credential and not playback:
            return False
        if any(c and _known_credential(request, state, c) for c in (credential, playback)):
            return True
        return None if credential and credential != playback and status_code not in ACCESS_REFUSED else False
    except Exception:  # noqa: BLE001 - the access line matters more than its bit
        return None


def _access_fold(request: Request, status_code: int, duration_ms: float, held_ms: float = 0.0) -> bool:
    """Whether this request writes its access line (PT-48). Never raises: on any trouble the line is written.
    ``held_ms``: of ``duration_ms``, held on purpose (day 21), kept with a key's slowest folded request."""
    if status_code >= 500:
        return True
    try:
        store = request.app.state
        folds: dict[tuple, list] | None = getattr(store, "_access_folds", None)
        if folds is None:
            folds = store._access_folds = {}
        places: dict[str, list] | None = getattr(store, "_access_addresses", None)
        if places is None:
            places = store._access_addresses = {}
        key, shown = _access_key(request, status_code)
        client = request.client.host if request.client else None
        place = address_key(client or "unknown")
        now = time.monotonic()
        # Day 16: the address's window [window end, lines written, keys opened, folded past its keys, slowest, client,
        # the folded ones' tally by (method, route, status) (day-16 review), day 17: of those folded, refused (401/403)
        # and signed in (a known sign-in's, not refused)]
        seen = places.get(place)
        if seen is None or now >= seen[0]:
            if seen is not None:
                places.pop(place)
                if seen[3]:
                    _over_line(seen)
            seen = places[place] = [now + ACCESS_FOLD_WINDOW, 0, 0, 0, 0.0, client, {}, 0, 0]
            while len(places) > ACCESS_FOLD_KEYS:
                if (gone_place := places.pop(next(iter(places))))[3]:
                    _over_line(gone_place)
        entry = folds.get(key)  # [window end, lines written, folded, slowest folded ms, client, sign-in shown]
        if entry is not None and now >= entry[0]:
            folds.pop(key)
            if entry[2]:
                _repeats_line(key, entry)
            entry = None
        if entry is None:
            if seen[2] >= ACCESS_ADDRESS_KEYS:
                seen[3] += 1
                seen[4] = max(seen[4], duration_ms)
                _tally(seen[6], key[1:])
                if status_code in ACCESS_REFUSED:
                    seen[7] += 1
                elif not key[0].startswith("address:"):
                    seen[8] += 1
                if seen[3] == 1:
                    _arm_access_flush(store, seen[0] - now)
                return False
            seen[2] += 1
            # [window end, lines written, folded, slowest folded ms, client, sign-in shown, day 21: its held ms]
            entry = folds[key] = [now + ACCESS_FOLD_WINDOW, 0, 0, 0.0, client, shown, 0.0]
            while len(folds) > ACCESS_FOLD_KEYS:
                oldest = next(iter(folds))
                if (gone := folds.pop(oldest))[2]:
                    _repeats_line(oldest, gone)
        if now >= getattr(store, "_access_flushed_at", 0.0) + ACCESS_FLUSH_EVERY:
            _flush_access(store, now)
        if entry[1] < ACCESS_FOLD_AFTER and seen[1] < ACCESS_ADDRESS_LINES:
            entry[1] += 1
            seen[1] += 1
            return True
        entry[2] += 1
        if entry[2] == 1 or duration_ms > entry[3]:
            entry[3], entry[6] = duration_ms, held_ms
        if entry[2] == 1:
            _arm_access_flush(store, entry[0] - now)
        return False
    except Exception:  # noqa: BLE001 - the access line matters more than its fold
        return True


def _tally(tally: dict[tuple, list], mark: tuple) -> None:
    """Count one folded request of ``mark`` (method, route, status) in an address's overflow tally of at most
    ACCESS_OVER_TALLY kinds: {mark: [count, error]}. Pentest PT-56: the tally was first-come, so 16 cheap kinds early
    in the window blinded it (200 PT-13 id probes after them were only ``others``). Now it is a Space-Saving tally:
    a new kind when full takes the place of the smallest count and starts from that count + 1, carrying the count as
    ``error`` (its true count is between count - error and count). The counts still add up to all folded requests,
    and any kind above 1/ACCESS_OVER_TALLY of them is always in the tally."""
    if mark in tally:
        tally[mark][0] += 1
    elif len(tally) < ACCESS_OVER_TALLY:
        tally[mark] = [1, 0]
    elif tally:
        smallest = min(tally, key=lambda m: tally[m][0])
        floor = tally.pop(smallest)[0]
        tally[mark] = [floor + 1, floor]


def _repeats_line(key: tuple[str, str, str, int], entry: list) -> None:
    """The count of one key's folded requests in its closed window: the method, route and status, never a path's ids,
    the client's address (as the access line has it) and the sign-in cut to 8 hex characters (as PT-46's lines)."""
    _who, method, route, status = key
    held = entry[6] if len(entry) > 6 else 0.0  # day 21: how long its slowest was held (on purpose)
    _folded_line(method, route, status, entry[2], entry[3], entry[4], entry[5], {"held_ms": held} if held > 0 else None)


def _over_line(seen: list) -> None:
    """Day 16: the count of an address's requests past its ACCESS_ADDRESS_KEYS keys in its closed window; day-16 review:
    with its busiest (method, route, status) (``top``) and the rest of its count (``others``); day 17: ``repeats`` split
    by who asked, ``refused`` + ``signed_in`` + ``signed_out`` (``ACCESS_OVER_SPLIT``); pentest PT-56: also every kind
    above 1/ACCESS_OVER_TALLY of ``repeats`` (``_tally`` keeps them all), with ``error`` when its count may be high."""
    ranked = sorted(seen[6].items(), key=lambda item: -item[1][0])
    floor = int(seen[3]) / max(ACCESS_OVER_TALLY, 1)
    busiest = [item for i, item in enumerate(ranked) if i < ACCESS_OVER_TOP or item[1][0] > floor]
    top = [{"method": m, "route": r, "status": int(s), "repeats": int(n), **({"error": int(e)} if e else {})}
           for (m, r, s), (n, e) in busiest]
    _folded_line("*", _OVER, 0, seen[3], seen[4], seen[5], "",
                 {"top": top, "others": int(seen[3]) - sum(t["repeats"] for t in top), "refused": int(seen[7]),
                  "signed_in": int(seen[8]), "signed_out": int(seen[3]) - int(seen[7]) - int(seen[8])})


def _folded_line(method: str, route: str, status: int, repeats: int, slowest_ms: float, client: str | None,
                 signin: str, more: dict | None = None) -> None:
    token = request_id_var.set("-")  # written in whichever request (or timer) found the window closed: not its id
    try:
        log.info("requests repeated", extra={"method": method, "route": route, "status": int(status),
                                             "repeats": int(repeats), "slowest_ms": slowest_ms, "client": client,
                                             "signin": signin, "window_s": ACCESS_FOLD_WINDOW, **(more or {})})
    finally:
        request_id_var.reset(token)


def _flush_access(store: object, now: float | None = None, skip: tuple | None = None) -> int:
    """Write every closed window's folded count (a key's, and day 16's address overflow) and forget those keys.
    Returns how many lines it wrote."""
    folds: dict[tuple, list] = getattr(store, "_access_folds", None) or {}
    places: dict[str, list] = getattr(store, "_access_addresses", None) or {}
    now = time.monotonic() if now is None else now
    store._access_flushed_at = now  # type: ignore[attr-defined]
    written = 0
    for key, entry in list(folds.items()):
        if key != skip and now >= entry[0]:
            folds.pop(key, None)
            if entry[2]:
                _repeats_line(key, entry)
                written += 1
    for place, seen in list(places.items()):
        if now >= seen[0]:
            places.pop(place, None)
            if seen[3]:
                _over_line(seen)
                written += 1
    return written


def _arm_access_flush(store: object, delay: float) -> None:
    """One timer per app (as ``_arm_refusal_flush``): at the first window end with folded requests, write them, so a
    flood that stops still has its count in the log. Off the event loop nothing is armed (the next look writes it)."""
    if getattr(store, "_access_timer", None) is not None:
        return
    import asyncio

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    def fire() -> None:
        store._access_timer = None  # type: ignore[attr-defined]
        now = time.monotonic()
        _flush_access(store, now)
        pending = [entry[0] for entry in list(getattr(store, "_access_folds", {}).values()) if entry[2]]
        pending += [seen[0] for seen in list(getattr(store, "_access_addresses", {}).values()) if seen[3]]
        if pending:
            _arm_access_flush(store, min(pending) - now)

    store._access_timer = loop.call_later(max(delay, 0.0) + 0.05, fire)  # type: ignore[attr-defined]


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        path = request.scope["path"]  # day 23, PT-80: as RequestContextMiddleware
        if path in SKIP_LIMIT_PATHS:
            return await call_next(request)
        state = request.app.state.cs
        settings = state.settings
        if path in LOGIN_PATHS and request.method == "POST":
            bucket, limit = "login", settings.rate_limit_login_per_minute
        elif request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            bucket, limit = "mutation", settings.rate_limit_mutation_per_minute
        else:
            bucket, limit = "read", settings.rate_limit_read_per_minute
        client = request.client.host if request.client else "unknown"
        address = address_key(client)  # an IPv6 /64 is one address (app/ratelimit.py)
        credential = None if bucket == "login" else _credential(request, settings)
        if credential and _known_credential(request, state, credential):
            # Signed-in traffic is budgeted per session, so a family behind one address doesn't share one budget
            # that video segments use up; the address keeps a ceiling of ADDRESS_SESSIONS sessions' worth.
            digest = hashlib.sha256(credential.encode()).hexdigest()[:32]
            checks = [(f"{bucket}:session:{digest}", limit), (f"{bucket}:address:{address}", limit * ADDRESS_SESSIONS)]
        elif credential:
            # A token not seen valid lately (made up, expired, or the first request after a restart) gets no
            # bucket of its own, so made-up tokens neither buy budget nor grow the limiter's map: the address
            # ceiling only (audit round 2, Low).
            checks = [(f"{bucket}:address:{address}", limit * ADDRESS_SESSIONS)]
        else:
            checks = [(f"{bucket}:{address}", limit)]
        for key, cap in checks:
            allowed, retry_after = state.limiter.hit(key, cap)
            if not allowed:
                # Day 14 (PT-46): one "rate limited" line per key per window, and no access line for this 429.
                request.state.rate_limited = True
                # Day 17 (PT-55): path and method cut as the access line's, and past REFUSAL_ADDRESS_LINES lines an
                # address's further keys share one line per bucket (``over``), so many sign-ins write no more.
                line_key = _refusal_key(state, key, address, bucket)
                suppressed = _refusal_line(state, line_key)
                if suppressed is not None:
                    log.warning("rate limited", extra={
                        "bucket": bucket, "client": client, "method": request.method[:32],
                        "path": path[:ACCESS_FIELD_MAX], "suppressed": suppressed,
                        **({"over": True} if line_key != key else {})})
                return JSONResponse(
                    {"detail": "Too many requests, slow down.", "retry_after": retry_after, "reason": "rate",
                     "request_id": request_id_var.get()},
                    status_code=429,
                    headers={"Retry-After": str(retry_after)},
                )
        return await call_next(request)


# Day 14 (pentest PT-46, docs/SECURITY.md "Day 14: PT-43 to PT-46"): every refusal above wrote a "rate limited" line and
# an access line, uncapped: one client flooding a limited route wrote 60-77 KiB/s and rolled the container's 30 MB of
# logs (3 x 10 MB) in 6-8 minutes, taking the evidence of everything before it. Now a key's first refusal in a
# limiter window writes the line, with ``suppressed``: its refusals since its last line that wrote none. The rest of
# that window write nothing, and the middleware's own 429s write no access line (``request.state.rate_limited``). At
# most REFUSAL_LOG_KEYS keys are remembered; past that the oldest is forgotten (its next refusal writes a line again).
REFUSAL_LOG_KEYS = 4096
# Day-14 review (docs/SECURITY.md "Day 14: PT-43 to PT-46"): a key's count was written only with its own next line, so
# when a flood stopped, its last window's count never reached the log. Now a closed window's count is written as a
# "refusals counted" line: when any key writes a line (at most one look per REFUSAL_FLUSH_EVERY s), when the oldest key
# is forgotten, and by a timer armed at a window's first unwritten refusal (one per process, on the event loop).
REFUSAL_FLUSH_EVERY = 1.0
# Day 17 (pentest PT-55, docs/SECURITY.md "Day 17: pentest cycle 17"): a line per key per window is a line per sign-in,
# and the line kept the request's path and method uncut: 16 sign-ins x 15,000-character paths wrote 260 KB a minute
# (64 would roll the 30 MB of logs in ~29 minutes). Now the path is cut to ACCESS_FIELD_MAX and the method to 32
# characters, and one address writes at most REFUSAL_ADDRESS_LINES "rate limited" lines a window: past that, a key
# with no line open this window counts its refusals toward one ``<bucket>:over:<address>`` key (its line says
# ``"over": true``). A key already open keeps counting as its own, and a closed window's count is still written.
REFUSAL_ADDRESS_LINES = 2 * ADDRESS_SESSIONS  # the address's 5 sessions in both the read and mutation buckets


def _refusal_key(state: object, key: str, address: str, bucket: str) -> str:
    """The key a refusal of ``key`` is counted as: itself while its line is open this window or its address has lines
    left (then this one is counted toward them), else its address's overflow key for ``bucket``."""
    lines: dict[str, list[float]] = getattr(state, "_refusal_lines", None) or {}
    now = time.monotonic()
    entry = lines.get(key)
    if entry is not None and now < entry[0]:
        return key
    places: dict[str, list[float]] | None = getattr(state, "_refusal_places", None)
    if places is None:
        places = state._refusal_places = {}  # type: ignore[attr-defined]
    seen = places.get(address)  # [the window's end, lines written]
    if seen is None or now >= seen[0]:
        places.pop(address, None)
        seen = places[address] = [now + float(getattr(getattr(state, "limiter", None), "window", 60.0)), 0.0]
        while len(places) > REFUSAL_LOG_KEYS:
            places.pop(next(iter(places)))
    if seen[1] >= REFUSAL_ADDRESS_LINES:
        return f"{bucket}:over:{address}"
    seen[1] += 1
    return key


def _refusal_line(state: object, key: str) -> int | None:
    """Record one refusal of ``key``: None when its line for this window is written already, else the count of its
    refusals since its last line (the line to write now)."""
    lines: dict[str, list[float]] | None = getattr(state, "_refusal_lines", None)
    if lines is None:
        lines = state._refusal_lines = {}  # type: ignore[attr-defined]
    now = time.monotonic()
    entry = lines.get(key)  # [the window's end, refusals since the line]
    if entry is not None and now < entry[0]:
        entry[1] += 1
        if entry[1] == 1:
            _arm_refusal_flush(state, entry[0] - now)
        return None
    window = float(getattr(getattr(state, "limiter", None), "window", 60.0))
    lines.pop(key, None)
    lines[key] = [now + window, 0.0]
    while len(lines) > REFUSAL_LOG_KEYS:
        oldest = next(iter(lines))
        if forgotten := lines.pop(oldest)[1]:
            _refusal_count_line(oldest, int(forgotten))
    if now >= getattr(state, "_refusal_flushed_at", 0.0) + REFUSAL_FLUSH_EVERY:
        _flush_refusals(state, now, skip=key)
    return int(entry[1]) if entry is not None else 0


def _refusal_count_line(key: str, suppressed: int) -> None:
    """The line for refusals no line counted yet. ``key`` as the limiter keeps it, with a session's digest cut to 8
    hex characters (``read:session:1a2b3c4d``); an address key shows the address, as the "rate limited" line does."""
    kind, _, rest = key.partition(":")
    sub, _, digest = rest.partition(":")
    shown = f"{kind}:session:{digest[:8]}" if sub == "session" else key
    log.warning("refusals counted", extra={"key": shown[:120], "suppressed": suppressed, "window_closed": True})


def _flush_refusals(state: object, now: float | None = None, skip: str | None = None) -> int:
    """Write the count of every closed window's unwritten refusals and forget those keys (their next refusal writes
    a line again, with ``suppressed`` 0). Returns how many lines it wrote."""
    lines: dict[str, list[float]] = getattr(state, "_refusal_lines", None) or {}
    now = time.monotonic() if now is None else now
    state._refusal_flushed_at = now  # type: ignore[attr-defined]
    written = 0
    for key, entry in list(lines.items()):
        if key != skip and now >= entry[0]:
            lines.pop(key, None)
            if entry[1]:
                _refusal_count_line(key, int(entry[1]))
                written += 1
    return written


def _arm_refusal_flush(state: object, delay: float) -> None:
    """One timer per process: at the first window end with unwritten refusals, write them, then re-arm for the next
    such window. Off the event loop (no running loop) nothing is armed: the next line's look writes them."""
    if getattr(state, "_refusal_timer", None) is not None:
        return
    import asyncio  # middleware stays light: the event loop only for this timer

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    def fire() -> None:
        state._refusal_timer = None  # type: ignore[attr-defined]
        now = time.monotonic()
        _flush_refusals(state, now)
        pending = [end for end, count in list(getattr(state, "_refusal_lines", {}).values()) if count]
        if pending:
            _arm_refusal_flush(state, min(pending) - now)

    state._refusal_timer = loop.call_later(max(delay, 0.0) + 0.05, fire)  # type: ignore[attr-defined]


def _credential(request: Request, settings: Settings) -> str | None:
    """The session (or HLS playback) token a request carries, valid or not; only used to pick its budget."""
    header = request.headers.get("authorization")
    if header is not None:
        return header.partition(" ")[2].strip() or None
    cookie = pick_session(request.headers, settings.cookie_name, secure=False)[0]  # PT-20: two are no credential
    return cookie or request.query_params.get("playback_token") or None


def _known_credential(request: Request, state: object, credential: str) -> bool:
    """Whether a token resolved to a live session lately (AuthService remembers those in memory, so this costs
    no database read on the event loop), or is the playback token of the HLS session it asks for."""
    auth = getattr(state, "auth", None)
    if auth is not None and auth.recently_valid(credential):
        return True
    path = request.scope["path"]
    if path.startswith("/api/media/hls/") and request.query_params.getlist("playback_token") == [credential]:
        from app import vod  # streaming's in-memory session table; imported late to keep middleware light

        sid = path.split("/")[4] if path.count("/") >= 5 else ""
        movie = vod.get(sid) or vod.parked(sid)  # day 9 review: a parked one's too (its next request revives it)
        settings = getattr(state, "settings", None)
        lan = settings is not None and lan_http(request, settings)  # PR A (F3): its own door only
        return movie is not None and movie.opens(credential, lan=lan)
    return False


# ----- Pentest PT-20 and PT-22 (day 8, docs/SECURITY.md "Day 8: PT-20 to PT-23")
#
# ts.net is a public suffix, so every tailnet host, and every port of this one, is the same *site* as Clearstream, and
# SameSite=Strict doesn't keep their pages out. PT-20: such a page could set a second cs_session (Domain=<the tailnet>
# or Domain=<this host>: the HttpOnly rule doesn't stop that), and the server took the last one, so a family browser
# was quietly switched into another account. Now a request with more than one cs_session is signed out (deps and the
# rate limiter see no cookie), and its answer deletes every copy the browser could hold for it: the next sign-in
# leaves exactly one. PT-22: such a page could make a signed-in browser start re-encodes, probes and scrub-thumbnail
# jobs with cookie-carrying GETs it can't read. Now a cookie request to /api/ that the browser marks as coming from
# another site (Fetch Metadata, Sec-Fetch-Site) is refused (day 8 let a top-level navigation through; day 9's PT-26
# removed that, and PT-25 refuses a prefetch that says "none"). Day 9's PT-24 settles a request with several session
# cookies instead of only signing it out (settle_session, below).
# Apps, TVs and older browsers send no Sec-Fetch-Site; Bearer requests and HLS files fetched with their playback token
# carry a credential of their own that no page can borrow.
SITE_REFUSED = "This request came from another site"
# Day 17 (docs/SECURITY.md "Day 17: server"; pentest 16 "Next 1"): the guard's refusals per address (``address_key``) in
# the limiter's window, then a 429 with Retry-After. The guard sits outside the rate limiter, so its 403s were
# unlimited. The saved production logs of days 13-16 (22,558 lines, counts only) had 33 guard refusals in all, at most
# 4 in a minute across every address, and at most 8 refused (401/403) requests from one address in a minute: 60 is 7x
# the busiest. A refused request is refused either way; the 429 tells a client to wait and writes no access line.
GUARD_REFUSALS_PER_MINUTE = 60
SIGN_IN_PATHS = {"/api/auth/login", "/api/auth/demo", "/api/auth/setup", "/api/auth/device/poll",
                 "/api/auth/switch"}  # the answers that set a new session (day 32: or another remembered one)
_PATH_DEPTH = 12  # path segments a deletion covers (the API's deepest path has 6)
_DOMAIN_LABELS = 8
_HOST_NAME_RE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)*$")
_PATH_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._~%!$&'()*+,=:@-]+$")  # no ";": nothing can join the cookie's attributes


def session_cookies(headers: Headers, name: str) -> list[str]:
    """Every value of the cookie ``name`` the request carries, in order: a browser sends one per (domain, path) it
    holds (PT-20). Day 10 (PT-28): the name must be ``name`` byte for byte, with only ASCII spaces and tabs around it
    (``_cookie_pairs``)."""
    return [value for raw, value in _cookie_pairs(headers) if raw.strip(_COOKIE_SPACE) == name]


# ----- Day 10, PT-28 (docs/SECURITY.md "Day 10: PT-28 to PT-32")
#
# Starlette's cookie_parser str.strip()s each name, and ASGI headers are latin-1, so a raw NBSP (0xA0) or NEL (0x85)
# byte went too: "\xa0__Host-cs_session" read as __Host-cs_session. A browser counts neither byte as whitespace, so
# that name doesn't start with "__Host-" there: another tailnet host's server could set it with Domain= and swap a
# signed-out browser, or sign a signed-in one out on every visit. The session names are now read from the raw header:
# split on ";", strip only ASCII space and tab (what browsers put between pairs), and compare byte for byte, so a name
# with any other byte around or inside it (>= 0x80, a control character) is never either session name.
_COOKIE_SPACE = " \t"


def _cookie_pairs(headers: Headers) -> list[tuple[str, str]]:
    """(raw name, value) of every pair of every Cookie header, in order: the name exactly as sent (only the split on
    "=" applied), the value with ASCII spaces and tabs stripped and quotes removed as Starlette's parser removes them.
    A pair with no "=" is a nameless cookie (Starlette's reading too), whose name is empty."""
    pairs = []
    for header in headers.getlist("cookie"):
        for chunk in header.split(";"):
            raw, eq, value = chunk.partition("=")
            if not eq:
                raw, value = "", chunk
            pairs.append((raw, http_cookies._unquote(value.strip(_COOKIE_SPACE))))
    return pairs


def disguised_session_cookies(headers: Headers, name: str) -> int:
    """How many pairs only Python's wider whitespace (NBSP, NEL, other Unicode spaces and controls) made a session
    name (``name`` or ``__Host-name``): PT-28's spelling, now ignored, counted for the log."""
    names = (name, HOST_PREFIX + name)
    return sum(1 for raw, _ in _cookie_pairs(headers) if raw.strip() in names and raw.strip(_COOKIE_SPACE) not in names)


# ----- Day 9: a __Host- session cookie for https (docs/SECURITY.md "Day 9: security")
#
# A browser refuses a "__Host-" cookie that has a Domain, a Path other than "/", or no Secure, and takes one only from a
# secure origin. So no other tailnet host can set __Host-cs_session (PT-20's S1 and S5), and when the browser has one,
# a cs_session beside it is somebody else's (tossed with Domain=) or this browser's own from before the switch: either
# way it is ignored and deleted. Over plain http (the LAN listener) no browser takes a Secure cookie, so it keeps the
# plain name. Until every session from before the switch is gone, a lone cs_session over https is still taken, but only
# for a session that was signed in before the switch (AuthService.get_session ``legacy``): the page's account signs in
# after it, so a cs_session it tosses to a signed-out browser no longer signs that browser in (S5).
HOST_PREFIX = "__Host-"
_LAN_NETWORKS = tuple(ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def pick_session(headers: Headers, name: str, *, secure: bool) -> tuple[str | None, bool]:
    """The session token a request's cookies carry, and whether it came as a lone ``name`` cookie (not __Host-) on a
    secure request (``legacy``: only a session from before the switch counts). One ``__Host-name`` wins over any
    ``name`` beside it; two of either (with no __Host- one) are none at all (PT-20)."""
    hosts = session_cookies(headers, HOST_PREFIX + name)
    if hosts:
        return (hosts[0] if len(hosts) == 1 else None), False
    plain = session_cookies(headers, name)
    return (plain[0] if len(plain) == 1 else None), secure and len(plain) == 1


# ----- Day 9 follow-up, PT-24 (docs/SECURITY.md "Day 9: PT-24 to PT-27")
#
# A nameless ("=cs_session=<token>") or Partitioned cookie from another page of the site arrives as cs_session=<token>
# and escaped day 8's deletions, so the server's own answer removed the browser's cookie and kept the page's (a swap),
# then every sign-in was signed out again (a loop). Now a request carrying several session values ends every live
# session they name (AuthService.settle_cookies), its answer deletes the nameless and Partitioned variants too
# (cookie_deletions), and when exactly one value is live and the others are leftovers of its own sign-in, it is used.
# The day-9 precedence stands: one __Host- value wins over any plain one beside it, whose session ends.
SETTLED_KEY = "clearstream.session"  # the ASGI scope's settled (token, legacy, plain_winner), once per request


def settle_session(scope: Scope, settings: Settings, auth: object) -> tuple[str | None, bool, bool]:
    """The session token a request's cookies carry, whether it is ``legacy`` (pick_session), and whether it is a plain
    cookie chosen from several (its answer then keeps the host-only "/" cookie: _deleting). Ends the sessions of the
    other values (settle_cookies, end_cookie_sessions). Reads, and may write, the database: run it off the event loop.
    Settled once per request (``scope[SETTLED_KEY]``): deps and the answer's deletions agree."""
    if SETTLED_KEY in scope:
        return scope[SETTLED_KEY]
    conn = HTTPConnection(scope)
    name = settings.cookie_name
    secure = secure_cookies(conn, settings)
    hosts_sent = session_cookies(conn.headers, HOST_PREFIX + name)
    plain_sent = session_cookies(conn.headers, name)
    hosts, plain = list(dict.fromkeys(hosts_sent)), list(dict.fromkeys(plain_sent))
    if hosts:
        token = hosts[0] if len(hosts) == 1 else auth.settle_cookies(hosts)  # type: ignore[attr-defined]
        beside = [t for t in plain if t != token]
        if beside:
            auth.end_cookie_sessions(beside)  # type: ignore[attr-defined]
        settled = (token, False, False)
    elif len(plain) > 1:
        token = auth.settle_cookies(plain, legacy=secure)  # type: ignore[attr-defined]
        settled = (token, secure, token is not None)
    else:
        token = plain[0] if plain else None
        settled = (token, secure and token is not None, token is not None and len(plain_sent) > 1)
    scope[SETTLED_KEY] = settled
    return settled


def lan_ip(value: str | None, networks: Collection[IPv4Network | IPv6Network] = _LAN_NETWORKS) -> bool:
    try:
        address = ip_address(value or "")
    except ValueError:
        return False
    return any(address in network for network in networks)


@lru_cache(maxsize=8)
def allowed_networks(allow: tuple[str, ...]) -> tuple[IPv4Network | IPv6Network, ...]:
    """settings.direct_allow (CLEARSTREAM_DIRECT_ALLOW, already normalized) as networks; empty: RFC1918."""
    return tuple(ip_network(net) for net in allow) or _LAN_NETWORKS


# ----- Day 20, PT-65 and PT-67 (docs/SECURITY.md "Day 20: security")
#
# A session signed in over the plain-HTTP LAN port crossed the LAN in clear, yet opened the HTTPS address too (which
# Funnel makes public), administrator sessions and the TV's 90-day one included. Now such a session is marked
# (sessions.lan_http) and taken only by a request that is itself LAN HTTP. And the LAN exception took any RFC1918
# client, which is also every Docker network on the host (a container arrives as its bridge's gateway): with
# CLEARSTREAM_DIRECT_ALLOW set, only a client in those networks counts, and the direct port refuses the rest.
#
# Day 21, PT-70 (docs/SECURITY.md "Day 21: security"): that took the Host header, which the client writes: the LAN port
# reached by a name (nas.local:8002, the router's DNS) was none of it, so the administrator's password was
# taken there in clear, its session opened the HTTPS address, and admin pages and step-up answered over plain HTTP.
# Now the listener decides: app/serve.py tags each request with the port it came in on (LISTENER_KEY), and every
# request on the direct port is LAN HTTP, by any name. One on the proxy port never is. Without a tag (the app run
# without app/serve.py: tests, uvicorn by hand) the day-20 rule stands.
LISTENER_KEY = "clearstream.listener"  # "proxy" or "direct": set by serve.ProxyPortOnly, which a client can't reach
# Day 28 (docs/OPERATIONS.md "The ways in"): which way in a request came through, for its access line only (serve.door).
DOOR_KEY = "clearstream.door"


def lan_http(conn: HTTPConnection, settings: Settings) -> bool:
    """Whether a request is the LAN exception (CLEARSTREAM_ALLOW_HTTP_LAN_LOGIN): plain http on the direct port
    (``LISTENER_KEY``; serve.ProxyPortOnly already refused clients outside CLEARSTREAM_DIRECT_ALLOW there). Untagged:
    plain http to a literal RFC1918 address (the Host header, only a hint) from a client in CLEARSTREAM_DIRECT_ALLOW
    (RFC1918 when that is empty). Its session cookie is not ``Secure``, its session is marked lan_http, and it gets no
    administrator access (deps.require_admin)."""
    if not settings.allow_http_lan_login or conn.url.scheme != "http":
        return False
    listener = conn.scope.get(LISTENER_KEY)
    if listener is not None:
        return listener == "direct"
    return bool(lan_ip(conn.url.hostname)
                and conn.client and lan_ip(conn.client.host, allowed_networks(tuple(settings.direct_allow))))


def direct_port(conn: HTTPConnection) -> bool:
    """Day 21, PT-70: the request came in on the direct (plain-HTTP LAN) port, whatever the LAN settings say."""
    return conn.scope.get(LISTENER_KEY) == "direct"


def secure_cookies(conn: HTTPConnection, settings: Settings) -> bool:
    """Whether this request's session cookie is ``Secure`` (and so named ``__Host-``): https always; plain http to a
    LAN address from a LAN address with CLEARSTREAM_ALLOW_HTTP_LAN_LOGIN never (lan_http); otherwise
    CLEARSTREAM_COOKIE_SECURE."""
    if conn.url.scheme == "https":
        return True
    if lan_http(conn, settings):
        return False
    return settings.cookie_secure


def session_cookie_name(settings: Settings, secure: bool) -> str:
    return HOST_PREFIX + settings.cookie_name if secure else settings.cookie_name


def names_this_origin(url: str, scheme: str, host: str, public: Collection[str] = (), *, page: bool = False) -> bool:
    """``url`` (an ``Origin``, or with ``page`` a ``Referer``, whose path is then ignored) names the scheme, host and
    port a request was sent to (its Host header, which Tailscale Serve and the LAN port pass on as the browser wrote it;
    browsers leave the default port out of both), or one of the app's published origins (``public``,
    settings.public_origins, normalized the same way). PT-18 and day 8 (routers/auth.py ``_same_origin``)."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.netloc or not parts.hostname:
        return False
    if parts.netloc.lower() == host.lower() and parts.scheme == scheme:
        return True
    default = 443 if parts.scheme == "https" else 80
    name = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    normal = f"{parts.scheme}://{name}" + ("" if port in (None, default) else f":{port}")
    extra = parts.username or (not page and (parts.path or parts.query or parts.fragment))
    return not extra and normal in public


def cookie_deletions(name: str, host: str, path: str, *, secure: bool, keep_host_root: bool = False) -> list[str]:
    """``Set-Cookie`` values that delete every ``name`` cookie a browser could send with a request to ``host`` and
    ``path``: host-only, and ``Domain=`` this host and each parent domain (a browser ignores one for a public suffix
    such as ts.net), at every path that covers this one ("/", "/api", "/api/", "/api/media", ...): a cookie is only
    replaced by one of the same name, domain and path. ``keep_host_root``: the answer sets the host-only "/" cookie
    itself (a sign-in), which stays."""
    hostname = _host_name(host)
    domains: list[str | None] = [None]
    if hostname and _HOST_NAME_RE.match(hostname) and not _is_ip(hostname):
        labels = hostname.split(".")[-_DOMAIN_LABELS:]
        domains += [".".join(labels[i:]) for i in range(len(labels) - 1)]
    paths, prefix = ["/"], ""
    for segment in path.split("/")[1:_PATH_DEPTH + 1]:
        if not _PATH_SEGMENT_RE.match(segment):
            break
        prefix += "/" + segment
        paths += [prefix, prefix + "/"]
    attributes = "; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT; HttpOnly" + ("; Secure" if secure else "")
    where = [(p, f"; Domain={d}" if d else "") for d in domains for p in paths
             if not (keep_host_root and d is None and p == "/")]
    # "name=" with nothing after it: the Roku app's parser ignores a deleted cookie only when its value is empty.
    out = [f"{name}=; Path={p}{d}{attributes}" for p, d in where]
    # PT-24: the copies browsers send as "name=<token>" that the above can't reach. A nameless cookie ("=name=<token>")
    # has the empty name, so "=name=" replaces it (a cookie with an empty name *and* value is ignored by browsers);
    # Roku's and OkHttp's parsers skip a pair with no name. A Partitioned cookie (CHIPS, Chromium) is only replaced
    # by a Partitioned one, which needs Secure; a browser without CHIPS (Firefox here) reads it as an ordinary
    # deletion, so the host-only "/" one is left out with ``keep_host_root`` too. Never for a __Host- name: there
    # such a browser would delete this browser's own cookie.
    out += [f"={name}=; Path={p}{d}{attributes}" for p, d in where]
    if secure and not name.startswith(HOST_PREFIX):
        out += [f"{name}=; Path={p}{d}{attributes}; SameSite=None; Partitioned" for p, d in where]
    return out


def _host_name(host: str) -> str:
    """The lower-case name of a Host header ("[::1]:8000" -> "::1"), or "" when it has none."""
    try:
        return urlsplit("//" + host).hostname or ""
    except ValueError:
        return ""


def _is_ip(hostname: str) -> bool:
    try:
        ip_address(hostname)
    except ValueError:
        return False
    return True


def _sets_session(headers: Iterable[tuple[bytes, bytes]], name: str) -> bool:
    """Does this answer set (not delete) the session cookie?"""
    prefix = f"{name}=".encode()
    return any(key.lower() == b"set-cookie" and value.startswith(prefix)
               and value.split(b";", 1)[0][len(prefix):].strip() not in (b"", b'""') for key, value in headers)


def _from_another_site(scope: Scope, headers: Headers) -> bool:
    """PT-22: is this cookie request to /api/ one a page of another site (same-site included) made?

    Day 9 follow-up (docs/SECURITY.md "Day 9: PT-24 to PT-27"):
    - PT-25: Chromium's speculation-rules prefetch says ``Sec-Fetch-Site: none`` (as a typed address) and carries the
      Strict cookie, so a same-site page started conversions with no click. A prefetch or prerender is now refused
      unless it is this origin's own (``same-origin``); the app makes none. Without Fetch Metadata it passes, as before.
    - PT-26: no navigation exception any more. One click let a same-site page re-navigate a popup to /api/ as often as
      it liked. Nothing navigates to /api/ from another origin: the web app's downloads, the TV page and the Home
      Screen app are same-origin; Roku, Android, AirPlay and Cast send no Fetch Metadata or carry tokens. A typed
      address or bookmark (``none``) still works."""
    if "authorization" in headers:
        return False  # Bearer: deps.session_token then ignores the cookie, and no page can send one on its own
    site = headers.get("sec-fetch-site", "").strip().lower()
    if site in ("", "same-origin"):
        return False  # this origin's own requests, or a browser or app that sends no Fetch Metadata
    if site == "none" and not _speculative(headers):
        return False
    return not _plays_with_token(scope)


def _unproven_on_plain_http(scope: Scope, headers: Headers, public: Collection[str]) -> bool:
    """Day 9: a browser's cookie request on plain http that doesn't show it came from this origin.

    Browsers send Fetch Metadata only to secure origins (https, localhost), so on the plain-HTTP LAN listener PT-22's
    check sees nothing, and another port of the LAN address (the same site) could start conversions as a signed-in
    browser. There, a browser (a ``Mozilla/`` User-Agent: every browser, web view, Electron and TV browser) must send
    ``Origin`` (every POST does) or ``Referer`` naming this origin: this app's pages send their own Referer
    (``Referrer-Policy: same-origin``), and another page can only hide its own, not make one up. The Android app
    (OkHttp, ExoPlayer), Roku, Apple's media player and scripts aren't browsers and send neither: passed, as are Bearer
    requests and HLS files with their playback token. https, and localhost with Fetch Metadata, never get here; nor
    does a loopback peer (a browser on this host, at http://localhost or 127.0.0.1, sends Fetch Metadata)."""
    if scope.get("scheme") != "http" or "sec-fetch-site" in headers or "authorization" in headers:
        return False
    peer = (scope.get("client") or ("",))[0] or ""
    if not _is_ip(peer) or ip_address(peer).is_loopback:
        return False
    if not headers.get("user-agent", "").startswith("Mozilla/"):
        return False
    origin, referer = headers.get("origin"), headers.get("referer")
    host = headers.get("host", "")
    if origin is not None:
        proven = names_this_origin(origin, "http", host, public)
    else:
        proven = bool(referer) and names_this_origin(referer, "http", host, public, page=True)
    return not proven and not _plays_with_token(scope)


_SPECULATIVE_HEADERS = ("sec-purpose", "purpose", "x-purpose", "x-moz")


def _speculative(headers: Headers) -> bool:
    """Day-8 review: a prefetch or prerender, not a link followed. Chrome's speculation rules send the navigation's
    Fetch Metadata with ``Sec-Purpose: prefetch`` (``prefetch;prerender``), older browsers ``Purpose: prefetch``,
    ``X-Purpose`` or ``X-Moz: prefetch``: a same-site page could start them in the background, with nobody clicking."""
    said = " ".join(headers.get(name, "") for name in _SPECULATIVE_HEADERS).lower()
    return "prefetch" in said or "prerender" in said


def _plays_with_token(scope: Scope) -> bool:
    """An HLS file asked for with the playback token of its own session (media._hls_access checks that before the
    cookie): an AirPlay or Cast receiver, or the player itself. PR A (docs/notes/security/link-ends.md, F5): only a GET
    of a file the token opens (``vod.token_name``: not /stats, /park, /back or a DELETE), with exactly one token, read
    as ``_hls_access`` reads it, and on its own door (F3). Was any method and any path below a session, and the first
    of two tokens here but the last there: a same-site page got past the guard and then ran on the cookie."""
    if scope.get("method") != "GET":
        return False
    path = scope["path"]
    parts = path.split("/", 5)  # "", api, media, hls, sid, name (a subtitle name may hold one more "/")
    if not path.startswith("/api/media/hls/") or len(parts) != 6:
        return False
    from app import vod  # as in _known_credential

    if not vod.token_name(parts[5]):
        return False
    token = vod.one_token(parse_qs(scope.get("query_string", b"").decode("latin-1"),
                                   keep_blank_values=True).get("playback_token", []))
    if not token:
        return False
    movie = vod.get(parts[4]) or vod.parked(parts[4])  # day 9 review: a parked one's too (its next request revives it)
    return movie is not None and bool(movie.opens(token, lan=_scope_lan(scope)))


def _scope_lan(scope: Scope) -> bool:
    """``lan_http`` for a raw scope (the site guard has no Request): its door, by the app's own settings."""
    app = scope.get("app")
    settings = getattr(getattr(getattr(app, "state", None), "cs", None), "settings", None)
    if settings is None:
        return False
    return lan_http(HTTPConnection(scope), settings)


class SiteGuardMiddleware:
    """PT-20 and PT-22 (above): a request with two session cookies is settled (PT-24: settle_session) and its answer
    deletes every copy but the one it settled on;
    a cookie request to /api/ from another site's page is refused (403). Outside the rate limiter, so refused requests
    spend none of the account's budget; inside RequestContextMiddleware, so they are logged with the usual headers."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        settings = scope["app"].state.cs.settings
        name = settings.cookie_name
        hosts, cookies = session_cookies(headers, HOST_PREFIX + name), session_cookies(headers, name)
        ambiguous = len(hosts) > 1 or (not hosts and len(cookies) > 1)
        if ambiguous and _log_beside(1):
            # PT-24: a leftover that no deletion reaches comes with each request of a browser that is signed in again
            # (settle_cookies), so this is said at most once a minute too; sessions actually ended are logged there.
            log.warning("request with more than one session cookie signed out", extra={
                "path": scope["path"][:200], "cookies": len(hosts) + len(cookies),
                "host": headers.get("host", "")[:200]})
        elif hosts and cookies and _log_beside():
            # Day 9: only this origin can set the __Host- one, so the other is a tossed one (or this browser's own from
            # before the switch, deleted by the answer that set the new one): ignored, and deleted here. A copy our
            # deletions can't reach (pentest cycle 9, PT-24: nameless or Partitioned) stays and comes with every
            # request while the browser keeps working, so this is said at most once a minute.
            log.warning("session cookie beside the __Host- one ignored", extra={
                "path": scope["path"][:200], "cookies": len(cookies), "host": headers.get("host", "")[:200]})
        disguised = disguised_session_cookies(headers, name)
        if disguised and _log_beside(2):
            # Day 10, PT-28: a page's server elsewhere on the site set it (a browser can't strip the byte); ignored.
            # The browser keeps sending it while it lasts, so this is said at most once a minute.
            log.warning("cookie named like the session cookie with a non-ASCII or control byte ignored", extra={
                "path": scope["path"][:200], "cookies": disguised, "host": headers.get("host", "")[:200]})
        unwrapped = send
        if cookies:
            # A browser's sign-in clears the other variants too: a signed-out browser may hold just the tossed cookie
            # (PT-20's S5), and its new host-only one would otherwise make two, so the next request signed out again.
            # Browsers only, while the answer sets the same name: the Android app's cookie jar keeps one cookie per
            # host and name, whatever its path, so a deletion of another variant would delete the new cookie there.
            # An answer that sets __Host-cs_session (https) deletes every plain one, for every client: another name.
            # Day 9 follow-up (PT-24): several values are settled before the answer goes out (settle_session), so
            # the deletions agree with the session the request got.
            browser = "origin" in headers or "sec-fetch-site" in headers
            several = len(hosts) + len(cookies) > 1 and "authorization" not in headers
            send = _deleting(send, scope, name, headers.get("host", ""), _raw_path(scope),
                             scope.get("scheme") == "https", tossed=ambiguous or bool(hosts),
                             sign_in=browser and scope["path"] in SIGN_IN_PATHS, settle=several)
        if (hosts or cookies) and scope["path"].startswith("/api/"):
            refused = which = None
            if _from_another_site(scope, headers):
                refused, which = "cookie request from another site refused", "site"
            elif _unproven_on_plain_http(scope, headers, settings.public_origins):
                refused, which = "cookie request on plain http without this site's Origin or Referer refused", "plain"
            if refused:
                peer = (scope.get("client") or ("unknown",))[0] or "unknown"
                cs = scope["app"].state.cs
                allowed, retry_after = cs.limiter.hit(f"guard:{address_key(peer)}", GUARD_REFUSALS_PER_MINUTE)
                if not allowed:
                    # Day 17: past GUARD_REFUSALS_PER_MINUTE a 429, as the rate limiter's own: one "rate limited" line
                    # per address and window (bucket "guard", ``suppressed``) and no access line.
                    scope.setdefault("state", {})["rate_limited"] = True
                    suppressed = _refusal_line(cs, f"guard:{address_key(peer)}")
                    if suppressed is not None:
                        log.warning("rate limited", extra={
                            "bucket": "guard", "client": peer, "method": str(scope.get("method", ""))[:32],
                            "path": scope["path"][:200], "suppressed": suppressed})
                    response = JSONResponse(
                        {"detail": "Too many requests, slow down.", "retry_after": retry_after, "reason": "rate",
                         "request_id": request_id_var.get()},
                        status_code=429, headers={"Retry-After": str(retry_after)})
                    await response(scope, receive, unwrapped)
                    return
                # Day 16 (PT-50): no rate limit comes before this, so its line is written once per address and window,
                # with ``suppressed`` (PT-46's ``_refusal_line``; a closed window's count is a "refusals counted" line).
                suppressed = _refusal_line(cs, f"{which}:{address_key(peer)}")
                if suppressed is not None:
                    log.warning(refused, extra={
                        "path": scope["path"][:200], "fetch_site": headers.get("sec-fetch-site", "")[:32],
                        "fetch_mode": headers.get("sec-fetch-mode", "")[:32], "suppressed": suppressed})
                response = JSONResponse({"detail": SITE_REFUSED, "request_id": request_id_var.get()}, status_code=403)
                # PT-24: a refused request changes nothing (no deletions, no settling): the page made it.
                await response(scope, receive, unwrapped)
                return
        await self.app(scope, receive, send)


_BESIDE_LOG_SECONDS = 60.0
_beside_logged = [float("-inf")] * 3  # the beside line, the more-than-one line (PT-24), the disguised line (PT-28)


def _log_beside(which: int = 0) -> bool:
    now = time.monotonic()
    if now - _beside_logged[which] < _BESIDE_LOG_SECONDS:
        return False
    _beside_logged[which] = now
    return True


def _raw_path(scope: Scope) -> str:
    raw = scope.get("raw_path")
    return raw.decode("latin-1").split("?", 1)[0] if raw else scope["path"]


def _deleting(send: Send, scope: Scope, name: str, host: str, path: str, secure: bool, *, tossed: bool,
              sign_in: bool, settle: bool) -> Send:
    """``send``, adding deletions of every plain ``name`` cookie to the answer: always when the request's were
    ``tossed`` (two or more, or beside a __Host- one); when the answer sets ``__Host-name`` (a sign-in or the
    migration on https); and when a browser's ``sign_in`` sets ``name`` itself, whose host-only "/" cookie stays.

    PT-24 (``settle``: several values, no Bearer): the request is settled before the answer starts, if no route did
    (settle_session; not for a 429, which changes nothing). When a plain cookie was chosen, its host-only "/" copy
    stays (every sign-in sets that one; the leftovers are elsewhere or can't be reached)."""
    async def deleting(message: Message) -> None:
        if message["type"] == "http.response.start":
            # A switch conflict and its identity check can land after another tab's success. Neither
            # may delete the winner's cookies. Credential selection and PT-24 conflict checks still apply.
            if message.get("status") == 429 or scope.get("clearstream.reconcile"):
                await send(message)
                return
            settled = scope.get(SETTLED_KEY)
            if settle and settled is None:
                state = scope["app"].state.cs
                settled = await run_in_threadpool(settle_session, scope, state.settings, state.auth)
            # Day 32 r3 (review MED 5): a switch that didn't succeed (409, 404, 403, 401, 503...) can be the loser
            # of two sent from one jar: it is settled above (PT-24's conflict revocation stands) but deletes no
            # cookie, since the winner's answer may already have set the one it would erase.
            if scope["path"] == "/api/auth/switch" and not 200 <= int(message.get("status", 200)) < 300:
                await send(message)
                return
            raw = message.get("headers", [])
            sets, sets_host = _sets_session(raw, name), _sets_session(raw, HOST_PREFIX + name)
            if tossed or sets_host or (sets and sign_in):
                keep = sets or (bool(settled and settled[2]) and not sets_host)
                out = MutableHeaders(scope=message)
                for value in cookie_deletions(name, host, path, secure=secure, keep_host_root=keep):
                    out.append("set-cookie", value)
        await send(message)

    return deleting


class BodyTooLarge(HTTPException):
    def __init__(self) -> None:
        super().__init__(413, "That is too large to send.")


def body_limit(method: str, path: str, settings: Settings) -> int:
    if method == "POST" and path == "/api/torrents/file":
        return settings.max_torrent_file_bytes + MULTIPART_OVERHEAD
    if method == "PUT" and path == "/api/catalogs":
        return CATALOG_BODY_MAX
    return BODY_MAX


ACCOUNT_SCOPE_KEY = "clearstream.account"  # day 41 round 5: (member, account generation, removals) by deps.session_for


class AccountGuard:
    """Day 41 round 5 (docs/SECURITY.md "Day 41", desk P1 of round 4's re-check): a member's answer leaves only while
    the account generation its request was let in for still exists. Asked as the answer starts, after every read the
    route made: an account still that generation then was that generation all along (a generation is never given
    twice), so whatever the route read under the name (a resume point, a hidden card, a ratings level, a cache) was
    that account's own. One removed meanwhile, maybe made again under the name, answers 401 instead, the answer its
    next request gets. Was asked route by route (``playback.still_account``): two rounds of probes found reads the
    routes missed (availability's library matches and handoff plans, Continue's ratings filter).

    The database is asked only when an account was removed since the request noted the count (``AuthService.removals``,
    noted in ``deps.session_for`` before the sign-in is read): almost never, so a save answered from the journal during
    a disk stall never waits for it. The administrator (no ``users`` row, never removed), an error answer, and a request
    signed in by no session are passed as they are."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        refused = started = False
        held: list[Message] = []  # the answer's start, until its first body leaves with it

        async def refuse() -> None:
            response = JSONResponse({"detail": "Authentication required", "request_id": request_id_var.get()},
                                    status_code=401)
            # Shielded: the removal that makes ``_still_account`` say no also ends the request (``cancel``), and a
            # refusal sent inside the ended scope was itself cancelled at its first send: no answer at all ("No
            # response returned" from the middleware above).
            with anyio.CancelScope(shield=True):
                await response(scope, receive, send)

        async def guarded(message: Message) -> None:
            nonlocal refused, started
            if refused:  # the replaced answer's body: nothing of it leaves, and a stream (a transcode) stops making it
                raise _AnswerReplaced
            if message["type"] == "http.response.start" and message["status"] < 400 and \
                    not await _still_account(scope):
                refused = True
                await refuse()
                # Day 41 round 6 (desk P3): raised now, not at the next send, so a streaming answer never starts
                # making its body (its generator is never entered).
                raise _AnswerReplaced
            if message["type"] == "http.response.start":
                # Held, then sent with the first body in one shielded step: whether anything of the answer left is
                # then known exactly. Sent on at once, the start was only held by the gzip layer outside until the
                # body came, an end (``cancel``) landing on that body's send left nothing on the wire, and the guard,
                # taking the start as sent, answered nothing at all ("No response returned"; round 6's
                # /api/auth/session made-again case, 3 runs in 3).
                held.append(message)
                return
            if held:
                with anyio.CancelScope(shield=True):
                    await send(held.pop())
                    started = True
                    await send(message)
                return
            await send(message)

        # Day 41 round 6 (docs/SECURITY.md "Day 41 round 6: a name is drained before it is used again"): this request
        # holds the member names it is signed in as until it, and every thread it started, has finished
        # (``RequestLease``); removing the account ends it here (``cancel``: the route stops, 401 if nothing was sent
        # yet), and the name is made again only after.
        loop = asyncio.get_running_loop()
        track_threads(loop)
        scopes: list[anyio.CancelScope] = []

        def cancel() -> None:
            with contextlib.suppress(RuntimeError):  # the loop closed: the request is long gone
                loop.call_soon_threadsafe(lambda: [cs.cancel() for cs in scopes])

        lease = RequestLease(cancel)
        token = REQUEST_LEASE.set(lease)
        try:
            with anyio.CancelScope() as cs:
                scopes.append(cs)
                await self.app(scope, receive, guarded)
            if held and not cs.cancelled_caught:  # an answer ended with no body (not one Starlette makes)
                await send(held.pop())
            if cs.cancelled_caught and not refused:
                refused = True
                if not started:
                    await refuse()
                # a stream already under way just stops: the connection ends without the rest
        except Exception:
            if not refused:  # the route's own error, as without the guard
                raise
            # replaced by the 401 (``_AnswerReplaced``, maybe inside a stream's task group): already answered
        finally:
            REQUEST_LEASE.reset(token)
            lease.leave()


class _AnswerReplaced(Exception):
    """Raised into a route still sending an answer ``AccountGuard`` replaced with its 401."""


async def _still_account(scope: Scope) -> bool:
    """Whether the member this request was let in for (``ACCOUNT_SCOPE_KEY``) is still that account generation."""
    bound = scope.get(ACCOUNT_SCOPE_KEY)
    if bound is None:
        return True
    username, generation, removals = bound
    state = scope["app"].state.cs
    if getattr(state.auth, "removals", 0) == removals:
        return True
    return await run_in_threadpool(_account_row_exists, state, username, generation)


def _account_row_exists(state: Any, username: str, generation: int) -> bool:
    """Whether that account generation still has its ``users`` row. Blocking."""
    with state.db.connect() as conn:
        return conn.execute("SELECT 1 FROM users WHERE username=? AND generation=?",
                            (username, generation)).fetchone() is not None


class BodyLimitMiddleware:
    """Refuse a request body over its route's limit with 413 before the route parses it (audit 2026-11-17: a
    2 MiB JSON body was parsed without signing in). A declared Content-Length is checked up front; a chunked
    body is counted as it arrives, and the route reading it gets 413 once it passes the limit."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = body_limit(scope["method"], scope["path"], scope["app"].state.cs.settings)
        declared = next((value for name, value in scope["headers"] if name == b"content-length"), None)
        if declared is not None and declared.isdigit() and int(declared) > limit:
            await _too_large(scope, receive, send)
            return
        received = 0
        started = False

        async def counted() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise BodyTooLarge
            return message

        async def watched(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, counted, watched)
        except BodyTooLarge:
            if started:
                raise
            await _too_large(scope, receive, send)


async def _too_large(scope: Scope, receive: Receive, send: Send) -> None:
    response = JSONResponse({"detail": BodyTooLarge().detail, "request_id": request_id_var.get()},
                            status_code=413, headers={"Connection": "close"})
    await response(scope, receive, send)


# Compressed formats the gzip middleware passes through untouched.
ALREADY_COMPRESSED = (".woff2", ".woff", ".png", ".jpg", ".jpeg", ".webp", ".avif", ".gif", ".ico", ".mp4", ".bif")


class AppGZipMiddleware(GZipMiddleware):
    """Compress JSON without buffering or recompressing media streams.

    The shell and /static/ are pre-compressed once at start-up (app/assets.py), so they skip this. Fonts and images
    are compressed formats: gzip made the 105 KB font larger."""

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        # /sw.js (day 17) is encoded by its own ShellWorker like the shell; gzipping it again sent Vary twice (day 18).
        precompressed = path in ("/", "/sw.js") or path.startswith("/static/") or path.endswith(ALREADY_COMPRESSED)
        # #163: the streamed search sends one line per source as it answers; gzip would hold them until the end.
        unbuffered = path in ("/api/entertainment/art", "/api/search/stream")
        if precompressed or unbuffered or (path.startswith("/api/media/") and (
            path.endswith(("/stream", "/transcode", "/poster", ".jpg", ".bif")) or path.startswith("/api/media/hls/")
        )):
            await self.app(scope, receive, send)
        else:
            await super().__call__(scope, receive, send)
