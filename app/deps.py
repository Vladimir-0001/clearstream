"""Shared application state and FastAPI dependencies (auth + CSRF)."""

from __future__ import annotations

import hmac
from dataclasses import dataclass, field
from typing import Annotated

import httpx
from fastapi import Depends, HTTPException, Request, status
from starlette.concurrency import run_in_threadpool

from app.config import Settings
from app.db import Database
from app.devicecode import DeviceCodes
from app.engine import EngineRouter
from app.entertainment import EntertainmentCatalog
from app.indexer import MediaIndexer
from app.middleware import (
    ACCOUNT_SCOPE_KEY,
    HOST_PREFIX,
    direct_port,
    lan_http,
    pick_session,
    secure_cookies,
    session_cookies,
    settle_session,
)
from app.providers import ProviderRegistry
from app.qbit import ACCOUNT, QbitClient
from app.ratelimit import LoginGuard, RateLimiter
from app.security import ACCOUNT_GENERATION, MEMBER_VIEW, AuthService, Session
from app.watch import ReleaseFinder

CSRF_HEADER = "X-CSRF-Token"


@dataclass
class AppState:
    settings: Settings
    db: Database
    auth: AuthService
    qbit: QbitClient | EngineRouter  # the router only with CLEARSTREAM_DEADLINE_ENGINE (docs/TORRENT-ENGINES.md)
    http: httpx.AsyncClient
    registry: ProviderRegistry
    indexer: MediaIndexer
    entertainment: EntertainmentCatalog
    releases: ReleaseFinder
    limiter: RateLimiter = field(default_factory=RateLimiter)
    device_codes: DeviceCodes | None = None
    login_guard: LoginGuard | None = None

    def __post_init__(self) -> None:
        if self.device_codes is None:
            self.device_codes = DeviceCodes(self.db)
        if self.login_guard is None:
            s = self.settings
            self.login_guard = LoginGuard(per_client=s.login_failures_per_client,
                                          per_account=s.login_failures_per_account,
                                          window_seconds=s.login_failure_window_minutes * 60.0)


# Day 7 (docs/PERFORMANCE.md "Day 7: server"): the dependencies that never block are async. FastAPI runs a sync
# dependency in an anyio worker thread, so every request took one just to read the app state, and with the pool busy
# (SQLite calls waiting out a root-disk stall) even routes that touch no disk waited for a thread.
# ``require_session`` reads SQLite and stays sync (a worker thread, off the event loop).
async def get_state(request: Request) -> AppState:
    state: AppState = request.app.state.cs
    return state


StateDep = Annotated[AppState, Depends(get_state)]


def session_credential(request: Request, settings: Settings) -> tuple[str | None, bool, bool]:
    """The session token, whether it came as ``Authorization: Bearer`` (device sessions, e.g. Roku), and whether it
    came as a lone plain ``cs_session`` on a secure request (``legacy``: AuthService.get_session then takes only a
    session from before the __Host- switch). When the header is present it is the only credential considered: a
    request never falls back to the cookie, so the header cannot be used to drop the CSRF requirement that cookie
    requests carry (docs/DEVICE-SIGNIN.md).

    Pentest PT-20 (day 8): a request with more than one session cookie is signed out. A page elsewhere on the
    tailnet's site could set a second one (``Domain=``), and Starlette's ``request.cookies`` keeps the last, which
    switched the browser into the page's account; middleware.SiteGuardMiddleware deletes every copy in the answer.
    Day 9: one ``__Host-cs_session`` wins over any ``cs_session`` beside it (middleware.pick_session).
    Day 9 follow-up, PT-24: several values are settled (middleware.settle_session): every live session they name ends,
    unless exactly one is live and the others are leftovers of its own sign-in, which is then the session. Once per
    request (the answer's deletions read the same result); a single cookie reads no more than before."""
    header = request.headers.get("authorization")
    if header is not None:
        scheme, _, value = header.partition(" ")
        return (value.strip() or None) if scheme.lower() == "bearer" else None, True, False
    if len(session_cookies(request.headers, HOST_PREFIX + settings.cookie_name)
           + session_cookies(request.headers, settings.cookie_name)) > 1:
        token, legacy, _ = settle_session(request.scope, settings, request.app.state.cs.auth)
        return token, False, legacy
    token, legacy = pick_session(request.headers, settings.cookie_name, secure=secure_cookies(request, settings))
    return token, False, legacy


def presented_as_host(request: Request, settings: Settings, *, bearer: bool, legacy: bool) -> bool:
    """Whether ``session_credential``'s token came as ``__Host-cs_session`` over https (AuthService.get_session
    ``host``: the session is then marked seen as __Host-, day 10 review). One __Host- value wins over plain ones."""
    return (not bearer and not legacy and secure_cookies(request, settings)
            and bool(session_cookies(request.headers, HOST_PREFIX + settings.cookie_name)))


def session_token(request: Request, settings: Settings) -> tuple[str | None, bool]:
    """``session_credential`` without ``legacy``: for a request ``require_session`` already let in."""
    token, bearer, _ = session_credential(request, settings)
    return token, bearer


def require_session(request: Request, state: StateDep) -> Session:
    token, bearer, legacy = session_credential(request, state.settings)
    session = state.auth.get_session(token, bearer=bearer, legacy=legacy,
                                     host=presented_as_host(request, state.settings, bearer=bearer, legacy=legacy),
                                     lan_http=lan_http(request, state.settings))  # day 20, PT-65
    if session is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentication required")
    return session


async def session_for(request: Request, state: StateDep) -> Session:
    """``require_session`` in a worker thread (as FastAPI ran it), then this request's ``MEMBER_VIEW``. Day 22, PT-76
    (docs/SECURITY.md "Day 22: security"): the administrator's account on a session that doesn't administer (a TV's,
    the LAN port) gets a member's view and rights in every route: ``is_admin`` answers False for it in this request.
    Async so the mark is set in the request's own context (a worker thread's changes stay in the thread)."""
    removals = getattr(state.auth, "removals", 0)  # day 41 round 5: noted before the sign-in is read (AccountGuard)
    session = await run_in_threadpool(require_session, request, state)
    owner = session.username == state.settings.admin_username
    if not owner:  # the administrator has no ``users`` row and is never removed
        request.scope[ACCOUNT_SCOPE_KEY] = (session.username, session.generation, removals)
    MEMBER_VIEW.set(session.username if owner and not _administers(request, session, state) else None)
    ACCOUNT_GENERATION.set((session.username, session.generation))  # day 41 round 3: Continue's read is bound to it
    ACCOUNT.set(session.username)  # release channels: beta refuses its agent accounts' qBittorrent changes
    return session


SessionDep = Annotated[Session, Depends(session_for)]


async def require_csrf(request: Request, session: SessionDep) -> Session:
    """Mutations must echo the per-session CSRF token in a custom header. A Bearer request is exempt: browsers
    never attach an Authorization header on their own, so a cross-site page cannot forge one."""
    if session.bearer:
        return session
    supplied = request.headers.get(CSRF_HEADER, "")
    if not supplied or not hmac.compare_digest(supplied.encode(), session.csrf_token.encode()):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Missing or invalid CSRF token")
    return session


CsrfDep = Annotated[Session, Depends(require_csrf)]


# Day 20, PT-65 (docs/SECURITY.md "Day 20: security"): no administrator access over the plain-HTTP LAN port, nor for a
# session signed in there (a TV linked to the administrator by code: it plays, it doesn't administer). Over plain HTTP
# the token and every answer cross the LAN in clear. The administrator's password never does: routers/auth.py
# ``login`` refuses it there.
ADMIN_OVER_LAN_HTTP = "Administrator access needs the HTTPS address, not the local TV address."
# Day 21, PT-72 (docs/SECURITY.md "Day 21: security", a lead decision): a TV's session (a code sign-in, kind "device",
# which is also every Bearer token) never administers, on any address. On an HTTPS TV, "Who's watching?" could pick
# the administrator and the remote reached the accounts pages. TVs are for watching (PRODUCT.md P1); the administrator
# acts from a phone or a browser. Nothing the TV apps call is administrator-only (apps/tv-web, apps/roku).
ADMIN_ON_A_TV = "Administrator access needs your phone or a browser, not a TV."


def _admin(request: Request, session: Session, state: AppState) -> Session:
    if session.username != state.settings.admin_username:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Administrator access required")
    if session.lan_http or lan_http(request, state.settings) or direct_port(request):  # day 21, PT-70: by listener
        raise HTTPException(status.HTTP_403_FORBIDDEN, ADMIN_OVER_LAN_HTTP)
    if session.kind == "device":  # day 21, PT-72
        raise HTTPException(status.HTTP_403_FORBIDDEN, ADMIN_ON_A_TV)
    return session


def administers(request: Request, session: Session, state: AppState) -> bool:
    """Whether answers to this session say ``admin``: what ``_admin`` lets through (day 20 PT-65, day 21 PT-70/72)."""
    return bool(state.auth.is_admin(session.username)) and _administers(request, session, state)


def _administers(request: Request, session: Session, state: AppState) -> bool:
    """``administers`` without the account: the session and the door allow administering (not a TV, not the LAN)."""
    return (session.kind != "device" and not session.lan_http and not lan_http(request, state.settings)
            and not direct_port(request))


async def require_admin(request: Request, session: SessionDep, state: StateDep) -> Session:
    return _admin(request, session, state)


AdminDep = Annotated[Session, Depends(require_admin)]


async def require_admin_csrf(request: Request, session: CsrfDep, state: StateDep) -> Session:
    return _admin(request, session, state)


AdminCsrfDep = Annotated[Session, Depends(require_admin_csrf)]
