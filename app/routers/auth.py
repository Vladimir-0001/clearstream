"""Session authentication: password sign-in, device-code sign-in for TVs, and the signed-in devices list."""

from __future__ import annotations

import contextlib
import json
import logging
import re
import sqlite3
import time
from collections.abc import Callable, Collection
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import demo, language, ratings, titleindex, transcode
from app.deps import (
    ADMIN_ON_A_TV,
    CsrfDep,
    SessionDep,
    StateDep,
    administers,
    presented_as_host,
    session_credential,
    session_token,
)
from app.devicecode import DeviceCodeError, Pending, PollBusy
from app.language import LOOK as SUBTITLE_LOOK  # the field `language` below hides the module in a class body
from app.middleware import (
    HOST_PREFIX,
    direct_port,
    lan_http,
    names_this_origin,
    secure_cookies,
    session_cookie_name,
    session_cookies,
)
from app.ratelimit import address_key
from app.routers import firstrun
from app.security import (
    MAX_REMEMBERED,
    MIN_PASSWORD_LENGTH,
    DemoFull,
    DevicePlan,
    Remembered,
    Session,
    SessionWriteBusy,
    client_name,
    tv_name,
)
from app.security import _busy as busy_error
from app.security import _token_digest as token_digest

router = APIRouter(prefix="/api/auth", tags=["auth"])
log = logging.getLogger(__name__)


class AccountTile(BaseModel):
    username: str
    avatar: str | None = None
    asks: bool = False  # switching to it asks for its password (the administrator's account, by default)
    pin: bool = False  # day 36: the household PIN can answer that ask (a member's tile locked by a ratings level)


class SessionInfo(BaseModel):
    authenticated: bool
    setup_required: bool
    username: str | None = None
    csrf_token: str | None = None
    admin: bool = False
    # Day 28 (app/language.py): the language this account's players start in (a code), and Settings' choices (round 2:
    # the list lives here, not in app.js's bytes). Every authenticated identity response includes both fields:
    # clients also install setup/sign-in/switch answers directly, without another /session request.
    language: str | None = None
    languages: list[str] | None = None
    # Day 30: the account's subtitle look (app/language.py LOOK), None for the player's own.
    subtitle_look: str | None = None
    # Day 30 P0: the picture this account chose ("face:hue", one of index.html's 12 icons (0-11)); None: from its name.
    avatar: str | None = None
    # Day 31 (docs/SETUP.md "The first-run setup"): the administrator of a new install hasn't finished the first-run
    # guide (app/routers/firstrun.py), so the web app opens it. Never for an install that had its administrator before.
    firstrun: bool = False
    # The name the first account will have, so the set-up page can show it (docs/NEWCOMER-TEST.md, finding 4: another
    # device asked for a user name nobody had been told). Only while there is no account at all; never after.
    setup_user: str | None = None
    # Day 32 (docs/SECURITY.md "Day 32: remembered accounts"): the OTHER accounts this device keeps signed in, newest
    # first. Names and pictures only; the tokens ride in an HttpOnly cookie and are never in an answer.
    accounts: list[AccountTile] = Field(default_factory=list)
    # Day 36 (docs/PARENTAL.md): this account's "Ratings allowed" ("kids", "older", "teens" or "all"); the app says so
    # in Settings and when a list has nothing a person with a level may see. "all" too where there is no read.
    ratings: str = "all"


class LanguageChoice(BaseModel):
    # Day 30 (the desk's review of #354): either may be left out, None keeping the one the account has.
    language: str | None = Field(None, min_length=2, max_length=2)
    subtitle_look: str | None = Field(None, pattern=SUBTITLE_LOOK)


class AvatarChoice(BaseModel):
    # Exactly the picker's 12 icons (0-11) x 8 hues in settings.js HUES (nothing the picker can't show).
    avatar: str = Field(pattern=r"^(?:[0-9]|1[01]):(?:0|28|50|130|175|215|270|320)$")
    username: str | None = Field(default=None, max_length=128)  # only ever this account's own (else 403)


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)
    # Sent by the web app when it runs as the iPhone app or from the Home Screen: stay signed in like an app
    # (90 days, extended by use) instead of a 12 h browser session.
    app: bool = False


class DemoRequest(BaseModel):
    app: bool = False  # as LoginRequest.app


class SetupRequest(BaseModel):
    bootstrap_token: str = Field(min_length=8, max_length=256)
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=1024)


def _secure_cookie(request: Request, state: StateDep) -> bool:
    return secure_cookies(request, state.settings)  # https, or CLEARSTREAM_COOKIE_SECURE off the LAN exception


def _lan_session(request: Request, state: StateDep, signed_in_there: bool = False) -> bool:
    """Day 20, PT-65: the request came over the plain-HTTP LAN port, or its session was signed in there. Such a
    session has no administrator access (deps.require_admin), so its answers don't say ``admin``. Day 21, PT-70: the
    direct port by its listener (middleware.direct_port), also with the LAN exception off."""
    return signed_in_there or lan_http(request, state.settings) or direct_port(request)


def _no_admin_password(request: Request, state: StateDep) -> bool:
    """Day 21, PT-70: where the administrator's password is never taken: plain HTTP on the LAN port, by its listener
    (whatever the Host says, and also with the LAN exception off), or the LAN exception itself. Plain HTTP on the proxy
    port stays as it was: that port is published on 127.0.0.1 only, so nothing there crosses the network."""
    return request.url.scheme == "http" and (lan_http(request, state.settings) or direct_port(request))


# Day 20, PT-65: over the plain-HTTP LAN port the administrator signs in only with a code from a phone (device sign-in,
# approved over HTTPS): the password would cross the LAN in clear, and it opens the HTTPS address, which Funnel makes
# public. Members still sign in there with their password, for a session that works only on the LAN port.
# Why, and what to do: a new owner's only account is the administrator's, and this is their phone's first try.
ADMIN_SIGNIN_OVER_LAN = ("The administrator can't sign in with a password here: this address isn't encrypted, so "
                         "others on your Wi-Fi could read it. Sign in with another account, or add one under "
                         "Accounts on the computer that runs Static. Your HTTPS address works too, and on a TV the "
                         "code it shows.")


def _set_cookie(response: Response, state: StateDep, request: Request, token: str, expires_at: float) -> None:
    """The session cookie. Day 9 (docs/SECURITY.md "Day 9: security"): a Secure one is ``__Host-cs_session`` (Path=/
    and no Domain, as that name requires), which no other host can set (PT-20); plain http keeps ``cs_session``."""
    s = state.settings
    secure = _secure_cookie(request, state)
    response.set_cookie(
        session_cookie_name(s, secure),
        token,
        max_age=max(0, round(expires_at - time.time())),  # the cookie lives exactly as long as the session
        httponly=True,
        secure=secure,
        samesite=s.cookie_samesite,  # type: ignore[arg-type]
        path="/",
    )


def _cookie_until(session: Session) -> float:
    """Day 32 r3 (review HIGH 4): an app's sliding session gets a cookie that lives until its absolute cap, so no
    ordinary start has to renew it: a renewal answer held while another tab switched would put the parked account back
    in the jar and drop the new one. The server's own expiry still slides and decides; the cookie only lives longer."""
    return max(session.expires_at, session.cap) if session.kind == "app" and session.cap else session.expires_at


# ----- Day 32: remembered accounts (docs/SECURITY.md "Day 32: remembered accounts") A device keeps each account it
# signed in as its own server-issued session. The ACTIVE one is the usual session cookie, so every route, the rate
# limiter and the PT-20/PT-24 cookie rules read it exactly as before. The others' tokens ride in ONE more cookie,
# ``cs_accounts`` (``__Host-`` over https: no other tailnet host can set it, PT-20), HttpOnly and with the session
# cookie's SameSite: the tokens are dot-joined (a token is URL-safe base64, never a dot). Nothing is signed or
# encrypted on top: a token is a 256-bit secret the database must still know, so a made-up or stale one is dropped,
# and one an attacker already holds opens only what it already opens. No password is stored anywhere.
_TOKEN = re.compile(r"[A-Za-z0-9_-]{16,128}")
OTHERS_PATH = "/api/auth"


def _others_name(request: Request, state: StateDep) -> str:
    """Named from ``cookie_name`` as the TV's jar is (``_jar_name``: "cs_session" -> "cs_accounts"), so a sandbox with
    its own cookie name never reads or deletes production's: cookies ignore ports."""
    name = state.settings.cookie_name.removesuffix("_session") + "_accounts"
    return HOST_PREFIX + name if _secure_cookie(request, state) else name


def _others_path(request: Request, state: StateDep) -> str:
    """``__Host-`` needs Path=/. Over plain http (the LAN port) the tokens go only to the routes that read them."""
    return "/" if _secure_cookie(request, state) else OTHERS_PATH


def _held_tokens(request: Request, state: StateDep) -> list[str]:
    """The tokens of the container cookie, in order. Exactly one cookie of the name counts (two are a toss: none)."""
    values = session_cookies(request.headers, _others_name(request, state))
    if len(values) != 1:
        return []
    found = [t for t in values[0].split(".") if _TOKEN.fullmatch(t)]
    return list(dict.fromkeys(found))[:MAX_REMEMBERED]  # nobody active: all six


def _held(request: Request, state: StateDep, conn: sqlite3.Connection | None = None) -> list[Remembered]:
    """The remembered accounts that are still live sessions (one read; none when the cookie is absent). ``conn``: read
    inside a write transaction (day 32 follow-up), where another tab may just have moved one of them: either place."""
    tokens = _held_tokens(request, state)
    if not tokens:
        return []
    return state.auth.remembered(tokens, parked=None if conn is not None else True, conn=conn,
                                 lan_http=lan_http(request, state.settings))


def _set_others(response: Response, state: StateDep, request: Request, keep: list[Remembered]) -> None:
    """Write the container: these accounts, newest first; the cookie is deleted when none is left."""
    name, secure, path = _others_name(request, state), _secure_cookie(request, state), _others_path(request, state)
    if not keep:
        # Only a browser that sent the container gets its deletion: a sign-in that never had one adds no Set-Cookie
        # line (a Roku's or an Android jar's parser reads the answer's lines one by one: PT-24, test_security_d9b).
        if session_cookies(request.headers, name):
            response.delete_cookie(name, path=path, secure=secure, httponly=True)
        return
    response.set_cookie(
        name, ".".join(r.token for r in keep[:MAX_REMEMBERED]),
        max_age=max(0, round(max(r.expires_at for r in keep) - time.time())),
        httponly=True, secure=secure, samesite=state.settings.cookie_samesite,  # type: ignore[arg-type]
        path=path)


def _tiles(state: StateDep, held: list[Remembered], active: str | None,
           active_token: str | None = None) -> list[AccountTile]:
    """The other remembered accounts as the account sheet and the sign-in page show them: name, picture, and whether a
    tap asks for the password. Never a token. ``active_token``: the signed-in session's, so the tiles weigh the same
    sessions as a switch does (round 4: a tile said "no PIN" and the switch then asked)."""
    names = [r.username for r in held if r.username != active]
    if not names:
        return []
    pictures: dict[str, str] = {}
    try:
        with state.db.connect() as conn:
            marks = ",".join("?" * len(names))
            query = f"SELECT username, avatar FROM user_avatar WHERE username IN ({marks})"  # noqa: S608 - "?" only
            pictures = {r["username"]: r["avatar"] for r in conn.execute(query, names)}
    except sqlite3.Error:  # never fails an answer: the picture from the name until the next ask
        pass
    asks = state.settings.switch_admin_asks_password
    device = {r.username for r in held} | ({active} if active else set())
    pool = _stick(state, [r.token for r in held] + ([active_token] if active_token else []), device)
    tiles = []
    for n in names:
        admin = state.auth.is_admin(n)
        locked = _locked(state, n, pool)
        tiles.append(AccountTile(username=n, avatar=pictures.get(n), asks=(asks and admin) or locked,
                                 pin=locked and not admin and _pin_set(state)))
    return tiles


def _pin_set(state: StateDep) -> bool:
    try:
        return ratings.pin_set(state)
    except sqlite3.Error:
        return False


SEEN_MAX = 32  # names a session remembers having been on its device with (``sessions.seen``)


def _stick(state: StateDep, tokens: list[str], device: Collection[str], *, seen: bool = True) -> set[str]:
    """Review H1 (docs/PARENTAL.md "The lock"): while a person with a level is on this device, each session it holds
    remembers that person (``sessions.ratings_lock``), so the lock no longer depends on the child's own session lasting:
    signing the child out, revoking it or its expiry leaves the grown-ups' tiles asking. A less limited person never
    replaces a more limited one's mark.

    Round 3: the lock is the device's, not one session's. Round 4: the key given for a switch passes that one switch
    and never clears a mark, so a grown-up handing the screen back ("Someone else…") leaves their tile asking. The
    people these sessions already remember count as if they were here, so a session added later (another grown-up
    signing in after the child signed out) is marked too, and the key given for one switch doesn't open the others.
    Each session also remembers who was on the device with it (``sessions.seen``), so a level set later locks the
    devices that person was on (``ratings.lock_seen``). Returns the people the lock is decided over: the device's own
    and every one its sessions remember. ``seen=False`` (a sign-in, which stays one write when no lock changes:
    docs/SECURITY.md "slow sign-in") writes only a changed mark."""
    pool = {n for n in device if n}
    digests = list(dict.fromkeys(token_digest(t) for t in tokens if t))
    if not digests:
        return pool
    try:
        with state.db.connect() as conn:
            marks = ",".join("?" * len(digests))
            rows = conn.execute(f"SELECT token_hash, username, ratings_lock, seen FROM sessions "  # noqa: S608 - "?"
                                f"WHERE token_hash IN ({marks})", digests).fetchall()
            pool |= {r["ratings_lock"] for r in rows if r["ratings_lock"]}
            child = ratings.most_limited(state, pool)
            floor = ratings.RANK[ratings.level_of(state, child)] if child else None
            for r in rows:
                lock = r["ratings_lock"]
                if floor is not None and ratings.RANK[ratings.level_of(state, r["username"])] > floor and not (
                        lock and ratings.RANK[ratings.level_of(state, lock)] <= floor):
                    lock = child
                try:
                    known = [n for n in json.loads(r["seen"] or "[]") if isinstance(n, str)]
                except ValueError:
                    known = []
                fresh = (known + sorted(set(device) - set(known)))[-SEEN_MAX:] if seen else known
                if lock != r["ratings_lock"] or fresh != known:
                    conn.execute("UPDATE sessions SET ratings_lock = ?, seen = ? WHERE token_hash = ?",
                                 (lock, json.dumps(fresh), r["token_hash"]))
    except sqlite3.Error:
        log.warning("ratings lock not recorded (busy database)")
        pool |= {n for names in _locks(state, tokens).values() for n in names}
    return pool


def _locks(state: StateDep, tokens: list[str]) -> dict[str, set[str]]:
    """Review H1: the person each of these sessions remembers (``_stick``), by the session's account. A read that
    can't be made returns nothing, and the device's own people still decide."""
    digests = list(dict.fromkeys(token_digest(t) for t in tokens if t))
    if not digests:
        return {}
    try:
        with state.db.connect() as conn:
            marks = ",".join("?" * len(digests))
            rows = conn.execute(f"SELECT username, ratings_lock FROM sessions WHERE token_hash IN ({marks}) "  # noqa: S608
                                "AND ratings_lock IS NOT NULL", digests).fetchall()
    except sqlite3.Error:
        return {}
    found: dict[str, set[str]] = {}
    for r in rows:
        found.setdefault(r["username"], set()).add(r["ratings_lock"])
    return found


def _locked(state: StateDep, target: str, device: Collection[str]) -> bool:
    """Day 36 (docs/PARENTAL.md "The lock"): does a switch to ``target`` ask for the password or PIN, because someone
    with a level is on this device and ``target`` has fewer limits? A read that can't be made asks (fail closed)."""
    try:
        return ratings.switch_locked(state, target, device)
    except sqlite3.Error:
        return True


def _active_token(request: Request, state: StateDep) -> str | None:
    """The session cookie's token if a device may keep that session as a remembered account when another becomes
    active: one distinct session token (no Bearer or conflicting cookie), not a lone pre-switch plain cookie over
    https. No read."""
    token, bearer, legacy = session_credential(request, state.settings)
    if not token or bearer or legacy:
        return None
    name = state.settings.cookie_name
    # PT-24 settles identical copies to one credential. Never keep a different value supplied beside it.
    if set(session_cookies(request.headers, HOST_PREFIX + name) + session_cookies(request.headers, name)) != {token}:
        return None
    return token


def _active(request: Request, state: StateDep, conn: sqlite3.Connection | None = None, *,
            parked: bool | None = False) -> Remembered | None:
    """The account this request is signed in as, if a device may keep it (_active_token) and it is a browser or app
    session, never a TV's. One read; it slides nothing. ``conn``, ``parked``: as _held, in a write transaction."""
    token = _active_token(request, state)
    if token is None:
        return None
    found = state.auth.remembered([token], parked=parked, conn=conn, lan_http=lan_http(request, state.settings))
    return found[0] if found else None


def _one_each(accounts: list[Remembered]) -> list[Remembered]:
    """One session per account, the first of each in the order given: with the active account first, a duplicate of it
    (a second remembered session of the same name) is the one that goes, never the active one."""
    seen: dict[str, Remembered] = {}
    for r in accounts:
        seen.setdefault(r.username, r)
    return list(seen.values())


def _repair(request: Request, response: Response, state: StateDep,
            token: str | None) -> tuple[Session, str, list[Remembered]] | None:
    """Day 32 r3 (review HIGH 4, docs/SECURITY.md "Day 32 r3"): this jar's session cookie signs nobody in, but its
    container holds the device's usable session (a switch whose answer was lost, or landed under an older one). Make
    that one the session cookie again and file every other live session the jar names (the old cookie's too) in the
    container, as the switch's own answer would have. Authorized by the usable token alone, which already signs its
    holder in: a parked token never makes anything usable here. Idempotent: the same jar gets the same answer."""
    held_tokens = _held_tokens(request, state)
    if not held_tokens:
        return None
    lan = lan_http(request, state.settings)
    usable = state.auth.remembered(held_tokens, parked=False, lan_http=lan)
    if not usable:
        return None
    target = usable[0]
    session = state.auth.get_session(target.token, host=_secure_cookie(request, state), lan_http=lan)
    if session is None:
        return None
    others = [r for r in _one_each(state.auth.remembered(([token] if token else []) + held_tokens, parked=None,
                                                          lan_http=lan))
              if r.username != session.username][:MAX_REMEMBERED - 1]
    _set_cookie(response, state, request, target.token, _cookie_until(session))
    _set_others(response, state, request, others)
    log.info("remembered accounts repaired")
    return session, target.token, others


def _accounts_for(request: Request, state: StateDep, active: str | None) -> list[AccountTile]:
    """Filter invalid tiles without writing cookies. Even a correct snapshot can arrive after a newer switch.
    The next device mutation rebuilds the container from live sessions under the write lock."""
    held = _held(request, state)
    if not held:
        return []
    return _tiles(state, held, active, _active_token(request, state) if active else None)


# Pentest PT-18 (day 7, docs/SECURITY.md "Day 7: PT-16 to PT-19"): sign-in took a body with no Content-Type, which
# any web page can send without asking (a no-cors fetch of an untyped Blob), and nothing looked at Origin. ts.net is
# a public suffix, so every page on the tailnet is "same-site" and SameSite=Strict cookies don't tell them apart: a
# page on another port could sign a family browser into its own account, and any website could spend a family
# device's wrong-password tries. The unauthenticated sign-in routes now take only application/json (anything else
# needs a CORS preflight, which this app never answers), and refuse a browser's request from another origin.
def _same_origin(origin: str, request: Request, public: Collection[str] = ()) -> bool:
    """``origin`` names the host and port this request was sent to (the Host header, which Tailscale Serve and the
    LAN port pass on as the browser wrote it; browsers leave the default port out of both), or is one of the app's
    own published origins (``public``, settings.public_origins, normalized the same way).

    Day 7 review: Cloudflare Tunnel can rewrite Host (``httpHostHeader``), and then a browser's own Origin no longer
    names it; the configured list covers that. X-Forwarded-Host is not used: any client can send one, and on the LAN
    port nothing strips it."""
    # Day 8 (pentest cycle 8, Info): the scheme too, so http:// of this name is another origin. A TLS proxy that
    # passes no X-Forwarded-Proto makes this https origin look like http here: the published list covers that.
    # Day 9: the comparison moved to middleware.names_this_origin, which the plain-http Referer check shares.
    return names_this_origin(origin, request.url.scheme, request.headers.get("host", ""), public)


async def from_this_site(request: Request, state: StateDep) -> None:
    """Route dependency: refuse a request a page of another origin made (``Origin``, "null" included, or
    ``Sec-Fetch-Site`` naming another site). One with neither header passes: browsers send Origin on every POST, and
    the Android and Roku apps, which aren't browsers, send none. Async (day 7 review): it only reads headers, so it
    needs no worker thread."""
    origin, fetch_site = request.headers.get("origin"), request.headers.get("sec-fetch-site", "").lower()
    if fetch_site in ("same-site", "cross-site") or (
            origin is not None and not _same_origin(origin, request, state.settings.public_origins)):
        # Origin and Host only (no cookies, no body): a proxy that rewrote Host shows here at once (docs/OPERATIONS.md
        # "After a deploy: sign-in through each way in").
        log.warning("sign-in request from another site refused", extra={
            "path": request.url.path, "origin": (origin or "")[:200], "host": request.headers.get("host", "")[:200],
            "fetch_site": fetch_site[:32]})
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This request came from another site")


async def json_from_this_site(request: Request, state: StateDep) -> None:
    """``from_this_site``, and the body must be ``application/json`` (415 otherwise)."""
    await from_this_site(request, state)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Send this request as application/json")


ThisSite = Depends(from_this_site)
JsonThisSite = Depends(json_from_this_site)


@router.get("/session", response_model=SessionInfo)
def session_info(request: Request, response: Response, state: StateDep, reconcile: bool = False) -> SessionInfo:
    # A tab reconciling a switch must never overwrite the winning response, even for a sliding app cookie.
    if reconcile:
        request.scope["clearstream.reconcile"] = True
    token, bearer, legacy = session_credential(request, state.settings)
    session = state.auth.get_session(token, bearer=bearer, legacy=legacy,
                                     host=presented_as_host(request, state.settings, bearer=bearer, legacy=legacy),
                                     lan_http=lan_http(request, state.settings))  # day 20, PT-65: the TV's session
    if session is None:
        repaired = None if bearer else _repair(request, response, state, token)
        if repaired is not None:
            fixed, fixed_token, others = repaired
            return SessionInfo(
                authenticated=True, setup_required=False, username=fixed.username, csrf_token=fixed.csrf_token,
                admin=administers(request, fixed, state),
                **_choices_of(state, fixed.username, administers(request, fixed, state),
                              _tiles(state, others, fixed.username, fixed_token)))
        # Day 32: the sign-in page offers the accounts this device remembers (names and pictures, never a token).
        setup = not state.auth.is_configured()
        return SessionInfo(authenticated=False, setup_required=setup, accounts=_accounts_for(request, state, None),
                           setup_user=state.settings.admin_username if setup else None)
    # Day 32 r3: an app cookie issued since r3 already lives until the cap (_cookie_until); an older one once more.
    renew = session.kind == "app" and token and not bearer and not session.capped
    if not reconcile and legacy and token and not bearer:
        # Day 9: a session from before the switch, still in a plain cs_session over https, moves to __Host-cs_session
        # here (middleware deletes the plain one in the same answer). The web app, the TV page and the Android app ask
        # this at every start. Day 10 (PT-30): under a new token, so the old one can't be tossed at another browser.
        # Day 10 review: the old token again (the answer was lost, a second tab) gets the same new token back until
        # the new one is seen, and for MOVE_GRACE_SECONDS in any case; a session seen as __Host- never moves.
        moved = state.auth.move_to_host(token)
        if moved is None:  # seen as __Host- since, past its grace, or ended
            return SessionInfo(authenticated=False, setup_required=False)
        renew, token = moved != token, moved  # the same token back: the database was busy; the next start moves it
    if renew and not reconcile:
        # Follow the sliding session, or set the moved one.
        _set_cookie(response, state, request, token, _cookie_until(session))
        if session.kind == "app" and session.digest:
            state.auth.mark_capped(session.digest)
    return SessionInfo(
        authenticated=True, setup_required=False, username=session.username, csrf_token=session.csrf_token,
        admin=administers(request, session, state),  # day 21: not on the LAN port, nor a TV's session (PT-70, PT-72)
        **_choices_of(state, session.username, administers(request, session, state),
                      _accounts_for(request, state, session.username)),
    )


def _choices_of(state: StateDep, username: str, admin: bool = False,
                accounts: list[AccountTile] | None = None) -> dict[str, Any]:
    """The account's language, Settings' list, and (day 30) its subtitle look and picture, for every identity answer;
    day 31: ``firstrun`` when this answer administers (``administers``: not a TV, not the LAN port; the review of #394)
    and the first-run guide is pending."""
    try:
        return {"language": language.account(state.db, username, state.settings.household_language),
                "languages": list(language.CHOICES), "subtitle_look": language.look(state.db, username),
                "avatar": _avatar_of(state, username), "firstrun": admin and firstrun.pending(state.db),
                "accounts": accounts or [], "ratings": ratings.level_of(state, username)}
    except sqlite3.Error:  # a start never fails on it: the household's language until the next ask
        return {"language": state.settings.household_language, "languages": list(language.CHOICES),
                "avatar": _avatar_of(state, username), "accounts": accounts or []}


@router.put("/language", response_model=SessionInfo)
def choose_language(body: LanguageChoice, request: Request, state: StateDep, session: CsrfDep) -> SessionInfo:
    """Day 28: the signed-in account's own language (Settings' Language), which every player of it starts in, and
    (day 30) its subtitle look when sent. Only this account's: no account can read or set another's."""
    if body.language is None and body.subtitle_look is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Pick a language or a subtitle look")
    if body.language is not None and body.language not in language.CHOICES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Pick a language from the list")
    language.choose(state.db, session.username, body.language, body.subtitle_look)
    return SessionInfo(authenticated=True, setup_required=False, username=session.username,
                       csrf_token=session.csrf_token, admin=administers(request, session, state),
                       **_choices_of(state, session.username, administers(request, session, state),
                                     _accounts_for(request, state, session.username)))


def _avatar_of(state: StateDep, username: str) -> str | None:
    try:
        with state.db.connect() as conn:
            row = conn.execute("SELECT avatar FROM user_avatar WHERE username = ?", (username,)).fetchone()
    except sqlite3.Error:  # never fails a sign-in: the picture from the name until the next ask
        return None
    return str(row["avatar"]) if row else None


@router.put("/avatar", response_model=SessionInfo)
def choose_avatar(body: AvatarChoice, request: Request, state: StateDep, session: CsrfDep) -> SessionInfo:
    """Day 30 P0 (the owner: "LET ME CHANGE MY ICON"): the signed-in account's own picture, one of index.html's faces
    in a colour ("face:hue"). Only this account's: naming another account is refused, an administrator's too."""
    if body.username is not None and body.username != session.username:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You can only change your own picture")
    with state.db.connect() as conn:
        conn.execute("INSERT INTO user_avatar(username, avatar) VALUES(?, ?) ON CONFLICT(username) "
                     "DO UPDATE SET avatar = excluded.avatar", (session.username, body.avatar))
    return SessionInfo(authenticated=True, setup_required=False, username=session.username,
                       csrf_token=session.csrf_token, admin=administers(request, session, state),
                       **_choices_of(state, session.username, administers(request, session, state),
                                     _accounts_for(request, state, session.username)))


def _record_admin(state: StateDep, tasks: BackgroundTasks, username: str, action: str, target: str = "",
                  detail: str | None = None) -> None:
    """Day 27 (PT-94, docs/SECURITY.md "Day 27: PT-92 and PT-94"): the administrator's first-run setup, sign-ins and
    step-ups go in the activity log, as its other actions do; a member's don't (they aren't administration). Written
    after the answer is sent: a sign-in stays one write (day 6, "slow sign-in": the root disk stalls for seconds), and
    a failed log write never fails a sign-in. Never a password: only the action, the device's name and the kind."""
    if not state.auth.is_admin(username):
        return

    def write() -> None:
        from app.attribution import record

        try:
            record(state.db, username, action, target, detail)
        except Exception:
            log.exception("could not record an administrator sign-in", extra={"action": action})

    tasks.add_task(write)


@router.post("/setup", response_model=SessionInfo, dependencies=[JsonThisSite])  # PT-18
def setup(body: SetupRequest, request: Request, response: Response, state: StateDep,
          tasks: BackgroundTasks) -> SessionInfo | JSONResponse:
    """First-run: set the admin password using the one-time token from ``/config/bootstrap-token``."""
    try:
        configured = state.auth.complete_setup(body.bootstrap_token, body.password)
    except sqlite3.OperationalError as exc:
        if not busy_error(exc):
            raise
        # Day 7 review: the password write waited out the default lock wait. Nothing was saved and the bootstrap
        # token is still there (it is removed after the write), so the same setup works again.
        log.warning("admin setup not saved: the database stayed busy")
        return _guard_error(request, status.HTTP_503_SERVICE_UNAVAILABLE, DISK_BUSY,
                            retry_after=DISK_BUSY_RETRY_SECONDS, reason="disk")
    if not configured:
        log.warning("admin setup rejected")
        # Two different things, each with its own next step (docs/NEWCOMER-TEST.md, finding 7).
        why = (SETUP_DONE if state.auth.is_configured()
               else SETUP_LINK_OVER if state.auth.setup_link_expired(body.bootstrap_token) else SETUP_REFUSED)
        raise HTTPException(status.HTTP_403_FORBIDDEN, why)
    log.info("admin password configured via bootstrap setup")
    _record_admin(state, tasks, state.settings.admin_username, "completed-first-run-setup")
    with contextlib.suppress(sqlite3.Error):  # day 31: a new install: the first-run guide opens (docs/SETUP.md)
        state.db.set_setting(firstrun.PENDING, "1")
    try:
        token, session = state.auth.create_session(state.settings.admin_username,
                                                   client=client_name(request.headers.get("user-agent")))
    except SessionWriteBusy as exc:
        # The password is saved and the token spent, so a second setup would be refused: say to sign in instead.
        return _disk_busy(request, exc, "setup", detail=SETUP_SAVED_DISK_BUSY)
    _set_cookie(response, state, request, token, session.expires_at)
    return SessionInfo(
        authenticated=True, setup_required=False, username=session.username, csrf_token=session.csrf_token,
        admin=state.auth.is_admin(session.username),
        **_choices_of(state, session.username, administers(request, session, state)),
    )


def _guard_error(request: Request, status_code: int, detail: str, **fields: object) -> JSONResponse:
    """A sign-in refusal with the fields the sign-in form shows (CONTRACTS.md "Sign-in error fields")."""
    headers = {"Retry-After": str(fields["retry_after"])} if "retry_after" in fields else None
    return JSONResponse({"detail": detail, **fields, "request_id": getattr(request.state, "request_id", None)},
                        status_code=status_code, headers=headers)


_REFUSED = {
    "address": "Too many wrong passwords. Try again later.",
    "account": "Too many wrong passwords for this account. Try again later, or sign in on a device you have used "
               "before.",
}
# A sign-in whose session couldn't be written within security.SESSION_WRITE_WAIT_MS (a stalled disk, day 7). By then
# the disk has stalled for 27 s or more, and the longest stall seen was 29 s: a retry a few seconds on gets through.
DISK_BUSY = "Your library is busy writing to its disk. Try again in a moment."
DISK_BUSY_RETRY_SECONDS = 5
SETUP_DONE = "Static is already set up. Sign in instead."
SETUP_REFUSED = "That isn’t this server’s set-up token. Copy all of it from the file bootstrap-token and try again."
SETUP_LINK_OVER = "This set-up link has expired. For a new one, run sh install.sh --setup-link in Static's folder."
SETUP_SAVED_DISK_BUSY = "Your password is set, but your library is busy writing to its disk. Sign in in a moment."


def _disk_busy(request: Request, exc: SessionWriteBusy | PollBusy, kind: str, *,
               detail: str = DISK_BUSY) -> JSONResponse:
    """Day 7: the disk stalled longer than the session write waits. Say so (503, not a 500 "server problem"):
    nothing was written, the old session (or the TV's approved code) still stands, and the same sign-in works again
    once the disk catches up (docs/PERFORMANCE.md "Day 7: sign-in during a disk stall")."""
    log.warning("sign-in not saved: the database stayed busy", extra={"waited_s": round(exc.waited, 1), "kind": kind})
    return _guard_error(request, status.HTTP_503_SERVICE_UNAVAILABLE, detail,
                        retry_after=DISK_BUSY_RETRY_SECONDS, reason="disk")


def check_password(state: StateDep, request: Request, username: str, password: str) -> JSONResponse | None:
    """Check a password through the sign-in guard (LoginGuard): None when it is right, else the refusal to send.

    Wrong passwords are limited per account and address, so a stranger can't lock others out; an account guessed
    at from many addresses slows down and then refuses unfamiliar addresses, and the administrator is told once
    per window (activity log, "login-slowed"). The same answers for unknown names: nothing reveals an account."""
    guard = state.login_guard
    assert guard is not None
    address = request.client.host if request.client else "unknown"
    verdict = guard.check(username, address)
    if verdict.wait:
        log.warning("login refused after wrong passwords", extra={"client": address, "reason": verdict.reason})
        return _guard_error(request, status.HTTP_429_TOO_MANY_REQUESTS, _REFUSED[verdict.reason],
                            retry_after=verdict.wait, reason=verdict.reason)
    if not state.auth.check_credentials(username, password):
        tries_left, alert = guard.failed(username, address)
        log.warning("login failed", extra={"client": address})
        if alert and state.auth.account_exists(username):
            _record_slowed(state, username, guard.addresses(username))
        return _guard_error(request, status.HTTP_401_UNAUTHORIZED, "Invalid username or password",
                            tries_left=tries_left)
    guard.succeeded(username, address)
    return None


def _record_pin_slowed(state: StateDep, addresses: int) -> None:
    """Review M2: many wrong household PINs in the window: one activity-log line for the administrator (no PIN, no
    person: which tile was tried is not said)."""
    from app.attribution import record

    window = state.settings.login_failure_window_minutes
    try:
        record(state.db, "security", "ratings-pin-slowed", "",
               f"many wrong PINs within {window} min from {addresses} addresses; switching slowed")
    except Exception:  # the alert must never break a switch
        log.exception("could not record the PIN alert")
    log.warning("household PIN under guessing", extra={"addresses": addresses})


def _record_slowed(state: StateDep, username: str, addresses: int) -> None:
    from app.attribution import record  # the administrator's activity log (downloads' module)

    window = state.settings.login_failure_window_minutes
    try:
        record(state.db, "security", "login-slowed", username,
               f"many wrong passwords within {window} min from {addresses} addresses; new devices slowed")
    except Exception:  # the alert must never break sign-in
        log.exception("could not record the sign-in alert")
    log.warning("account under password guessing", extra={"addresses": addresses})


@router.post("/login", response_model=SessionInfo, dependencies=[JsonThisSite])  # PT-18
def login(body: LoginRequest, request: Request, response: Response, state: StateDep,
          tasks: BackgroundTasks) -> SessionInfo | JSONResponse:
    # PT-65: before the check, so no answer says if it was right. Day 21, PT-70: any plain HTTP of an HTTPS deployment.
    if _no_admin_password(request, state) and state.auth.is_admin(body.username):
        log.warning("administrator password sign-in over the plain-HTTP LAN port refused")
        return _guard_error(request, status.HTTP_403_FORBIDDEN, ADMIN_SIGNIN_OVER_LAN)
    refused = check_password(state, request, body.username, body.password)
    if refused is not None:
        return refused
    return _sign_in(body.username, body.app, request, response, state, tasks)


@router.post("/demo", response_model=SessionInfo, dependencies=[JsonThisSite])
def demo_login(body: DemoRequest, request: Request, response: Response, state: StateDep,
               tasks: BackgroundTasks) -> SessionInfo | JSONResponse:
    """The public demo's "Look around" (docs/APP-STORE-DEMO.md): an account of the visitor's own, with no password,
    removed by itself. A 404 on every other server, whatever the request says: ``AuthService.demo_guest`` decides, from
    the server alone."""
    if state.settings.demo and demo.resting(state.settings):
        raise HTTPException(status.HTTP_409_CONFLICT, demo.RESTING)
    try:
        username = demo.new_visitor(state, address_key(request.client.host if request.client else None))
    except DemoFull:  # not a 503: the page shows the server's words of a 4xx only
        raise HTTPException(status.HTTP_409_CONFLICT, demo.FULL) from None
    if username is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)  # the words of an address that doesn't exist
    return _sign_in(username, body.app, request, response, state, tasks)


def _sign_in(username: str, app: bool, request: Request, response: Response, state: StateDep,
             tasks: BackgroundTasks) -> SessionInfo | JSONResponse:
    """Start ``username``'s session on this device. The caller has already decided they may."""
    lan = lan_http(request, state.settings)
    kind = "app" if app else "browser"
    client = client_name(request.headers.get("user-agent"))
    if app:
        client = "Clearstream app" + (client[client.index(" on "):] if " on " in client else "")
    # Rotate: the session presented with the request ends in the same write that starts the new one (prevents
    # session fixation; one write, so one wait when the disk stalls: day 6, docs/SECURITY.md "slow sign-in").
    # Day-8 review: every session cookie sent (session_cookies, as PT-20 reads them), not Starlette's last one: with a
    # tossed second cookie, the browser's own old session was left standing. Day 9: of both names.
    name = state.settings.cookie_name
    # Day 32: the account this device was signed in as (and the ones it remembers) stay signed in: they move to the
    # container cookie, newest first, at most MAX_REMEMBERED - 1 of them beside the new active one. What falls off the
    # end, and any session of the account signing in again, ends in the same transaction as the new one starts.
    cookies = session_cookies(request.headers, HOST_PREFIX + name) + session_cookies(request.headers, name)
    # Only a browser page's sign-in (it sends an Origin; JsonThisSite) keeps accounts. A Roku's or the Android app's
    # (no Origin: its jar keeps one cookie per host and name) ends its old session as before and gets exactly one
    # Set-Cookie line (PT-24, tests/test_security_d8.py, test_security_d9b.py).
    page = "origin" in request.headers
    kept: list[Remembered] = []

    def settle(conn: sqlite3.Connection) -> DevicePlan:
        # Read once the write lock is held (day 32 follow-up): another tab's switch or sign-in that landed since this
        # request began is seen, so every session this request names that is not ending is parked, never left active.
        nonlocal kept
        held, active = _held(request, state, conn), _active(request, state, conn, parked=None)
        keep: list[Remembered] = []
        for r in ([active] if active else []) + held:
            if r.username != username and r.username not in {k.username for k in keep}:
                keep.append(r)
        kept, overflow = keep[:MAX_REMEMBERED - 1], keep[MAX_REMEMBERED - 1:]
        stays = {r.token for r in kept}
        ended = [t for t in cookies if t not in stays] + [r.token for r in held if r.username == username
                                                           or r in overflow]
        # Day 32 r3 (review MED 6): the new session joins this jar's device, and every other usable session of the
        # device (a switch from another copy of this jar that landed first) is parked with it.
        device = state.auth.device_of(conn, cookies + [r.token for r in held])
        return DevicePlan(park=[r.token for r in kept], end=list(dict.fromkeys(ended)), device=device)

    try:
        token, session = state.auth.create_session(username, kind=kind, client=client, lan_http=lan,
                                                   replaces=None if page else cookies, plan=settle if page else None)
    except SessionWriteBusy as exc:
        return _disk_busy(request, exc, kind)
    state.auth.mark_password_checked(token)  # counts as a fresh password for step-up (app/stepup.py)
    _set_cookie(response, state, request, token, _cookie_until(session))
    if page:
        _set_others(response, state, request, kept)
    # Round 3 (docs/PARENTAL.md "The lock"): the new session is marked at once, from the people this device keeps
    # and the locks their sessions carry, not at the next listing.
    _stick(state, [r.token for r in kept] + [token], {r.username for r in kept} | {session.username}, seen=False)
    log.info("login ok", extra={"kind": kind})
    _record_admin(state, tasks, session.username, "signed-in-on", client, kind)  # "admin signed in on Firefox on Linux"
    return SessionInfo(
        authenticated=True, setup_required=False, username=session.username, csrf_token=session.csrf_token,
        admin=state.auth.is_admin(session.username),
        **_choices_of(state, session.username, administers(request, session, state),
                      _tiles(state, kept, session.username, token)),
    )


def _unlock(state: StateDep, request: Request, key: str | None) -> JSONResponse | None:
    """The grown-up key for a member's locked tile (day 36): the household PIN (six to eight digits, which no password
    can be: the shortest is 12 characters), else the administrator's password, each through the sign-in guard, so
    wrong ones are counted and limited as at sign-in. None when it is right, else the refusal to send."""
    if key is None:
        return _guard_error(request, status.HTTP_403_FORBIDDEN, ratings.LOCKED, reason="password")
    if ratings.PIN_SHAPE.fullmatch(key) and ratings.pin_set(state):
        guard = state.login_guard
        assert guard is not None
        address = request.client.host if request.client else "unknown"
        verdict = guard.check(ratings.PIN_GUARD, address)
        if verdict.wait:
            return _guard_error(request, status.HTTP_429_TOO_MANY_REQUESTS,
                                "Too many wrong PINs. Try again later, or use the password.",
                                retry_after=verdict.wait, reason=verdict.reason)
        if not ratings.pin_right(state, key):
            tries_left, alert = guard.failed(ratings.PIN_GUARD, address)
            log.warning("ratings PIN wrong", extra={"client": address})
            if alert:  # review M2: the administrator hears of PIN guessing as of password guessing (no PIN in it)
                _record_pin_slowed(state, guard.addresses(ratings.PIN_GUARD))
            return _guard_error(request, status.HTTP_401_UNAUTHORIZED, "That PIN isn't right", tries_left=tries_left)
        guard.forgive(ratings.PIN_GUARD, address)  # review M2: never "familiar", so the account ceiling holds
        return None
    if _no_admin_password(request, state):
        return _guard_error(request, status.HTTP_403_FORBIDDEN, "Ask a grown-up to enter the PIN here.")
    return check_password(state, request, state.settings.admin_username, key)


def _admin_key(state: StateDep, request: Request, key: str | None) -> JSONResponse | None:
    """Review M1: the administrator's person, locked: the password only (never over plain HTTP), never the PIN."""
    if key is None:
        return _guard_error(request, status.HTTP_403_FORBIDDEN, ratings.LOCKED, reason="password")
    if _no_admin_password(request, state):
        return _guard_error(request, status.HTTP_403_FORBIDDEN, ADMIN_SIGNIN_OVER_LAN)
    return check_password(state, request, state.settings.admin_username, key)


class SwitchRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    # Only the administrator's account asks (settings.switch_admin_asks_password), and (day 36) a tile that asks for the
    # PIN or the administrator's password while someone with a ratings level is on the device (``AccountTile.asks``).
    password: str | None = Field(None, min_length=1, max_length=1024)


def _stale_switch(request: Request) -> JSONResponse:
    return _guard_error(request, status.HTTP_409_CONFLICT, "This device changed account in another tab; try again",
                        reason="stale")


@router.post("/switch", response_model=SessionInfo, dependencies=[JsonThisSite])  # PT-18, as sign-in
def switch(body: SwitchRequest, request: Request, response: Response, state: StateDep) -> SessionInfo | JSONResponse:
    """Day 32 (docs/SECURITY.md "Day 32: remembered accounts"): make another account this device remembers the active
    one, with no password: its session already exists, in this browser's own cookie. The active account stays
    remembered, so the next tap goes back. No session is created or ended. An account this device never signed in is
    404 (nothing says whether it exists). The administrator's account asks for its password through the sign-in guard
    (wrong ones count, and are limited, as at sign-in), because it is the one account whose session opens everything
    and a shared screen is one tap from it."""
    held, active = _held(request, state), _active(request, state)
    target = next((r for r in held if r.username == body.username), None)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This device doesn't remember that account")
    # Day 36 (docs/PARENTAL.md "The lock"): everyone this device holds, signed in or parked, counts: signing a child
    # out parks the child's session, it doesn't take the grown-ups' tiles out of reach.
    device = {r.username for r in held} | ({active.username} if active else set())
    # review H1, round 3: what this device holds remembers who is on it, and the lock is decided over all of it
    pool = _stick(state, [r.token for r in held] + ([active.token] if active else []), device)
    locked = _locked(state, target.username, pool)
    if state.auth.is_admin(target.username):
        if _no_admin_password(request, state):
            return _guard_error(request, status.HTTP_403_FORBIDDEN, ADMIN_SIGNIN_OVER_LAN)
        if state.settings.switch_admin_asks_password or locked:
            if body.password is None:
                return _guard_error(request, status.HTTP_403_FORBIDDEN, "Enter this account's password",
                                    reason="password")
            refused = check_password(state, request, target.username, body.password)
            if refused is not None:
                return refused
    elif locked:
        refused = _unlock(state, request, body.password)
        if refused is not None:
            return refused
    # The others stay remembered (the active one first, one session per account, at most MAX_REMEMBERED - 1 beside the
    # new active one). Every other session this request names (a duplicate of an account, what falls off the end, a
    # session cookie nothing may keep) ends in the same transaction as the swap: no session is left usable anywhere.
    # Day 32 follow-up: all of it is decided once the write lock is held, from what the sessions are THEN: a second
    # tab's switch or sign-in that landed since the reads above is seen, so no two sessions of this device are left
    # usable: every session this request names but the new one is parked or ended, and a tab whose active account has
    # since been moved on by another asks the person again (409), not switching from a picture that no longer holds.
    name = state.settings.cookie_name
    cookies = session_cookies(request.headers, HOST_PREFIX + name) + session_cookies(request.headers, name)
    held_tokens = _held_tokens(request, state)
    stale = False
    kept: list[Remembered] = []

    def settle(conn: sqlite3.Connection) -> DevicePlan | None:
        nonlocal stale, kept
        now_held = _held(request, state, conn)
        now_target = next((r for r in now_held if r.token == target.token), None)
        if now_target is None:
            return None  # revocation takes precedence over a concurrent change of active account
        # Only one switch may issue cookies from a given jar. Even a request that started reading AFTER
        # the first commit can carry the old cookies. A now-active container token also catches two
        # switches from the signed-out picker, where neither request has an active cookie to compare.
        # Day 32 r3 (review HIGH 4, MED 6): a usable session of this device that the jar doesn't name asks again only
        # while its sign-in's or switch's answer may still be on its way (SETTLE_GRACE_SECONDS); after that it is an
        # orphan (its answer was lost or overwritten) and this switch parks it, so offered tiles never 409 forever.
        # A jar whose session cookie is parked (a lost answer) keeps that account remembered, never ends it.
        named = list(dict.fromkeys(cookies + held_tokens))
        if (state.auth.remembered(held_tokens, parked=False, conn=conn, lan_http=lan_http(request, state.settings))
                or state.auth.unsettled(conn, device_id := state.auth.device_of(conn, named), named)):
            stale = True
            return None
        now_active = _active(request, state, conn, parked=None)
        rest = _one_each([r for r in ([now_active] if now_active else []) + now_held
                          if r.token != now_target.token and r.username != now_target.username])
        kept = rest[:MAX_REMEMBERED - 1]
        stays = {r.token for r in kept}
        ending = [t for t in dict.fromkeys(cookies + held_tokens) if t != now_target.token and t not in stays]
        return DevicePlan(park=[r.token for r in kept], end=ending, target=now_target.token, device=device_id)

    try:
        switched = state.auth.switch_sessions(settle)
    except SessionWriteBusy as exc:
        return _disk_busy(request, exc, "browser")
    if stale:
        return _stale_switch(request)
    if switched is None:  # ended (or already switched to) in the moment since the read
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This device doesn't remember that account")
    session = state.auth.get_session(target.token, host=_secure_cookie(request, state),
                                     lan_http=lan_http(request, state.settings))
    if session is None:
        # Another tab can park the target between COMMIT and get_session. Leave its remembered session intact.
        # Disabling or deleting an account already revokes its sessions. Only a live token merits a retry.
        if state.auth.remembered([target.token], parked=None, lan_http=lan_http(request, state.settings)):
            return _stale_switch(request)
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This device doesn't remember that account")
    if body.password is not None and state.auth.is_admin(target.username):
        state.auth.mark_password_checked(target.token)  # a fresh password counts for step-up (app/stepup.py)
    _set_cookie(response, state, request, target.token, _cookie_until(session))
    _set_others(response, state, request, kept)
    return SessionInfo(
        authenticated=True, setup_required=False, username=session.username, csrf_token=session.csrf_token,
        admin=administers(request, session, state),
        **_choices_of(state, session.username, administers(request, session, state),
                      _tiles(state, kept, session.username, target.token)),
    )


class ReauthRequest(BaseModel):
    password: str = Field(min_length=1, max_length=1024)


@router.post("/reauth", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def reauth(body: ReauthRequest, request: Request, state: StateDep, session: CsrfDep,
           tasks: BackgroundTasks) -> Response:
    """Confirm the signed-in account's password before a destructive administrator action (app/stepup.py).
    Goes through the same guard as sign-in, so it is no way around the wrong-password limits. Day 20, PT-65: never
    over the plain-HTTP LAN port (no administrator action happens there; the password would cross the LAN in clear)."""
    if _lan_session(request, state, session.lan_http):
        raise HTTPException(status.HTTP_403_FORBIDDEN, ADMIN_SIGNIN_OVER_LAN)
    if session.kind == "device":  # day 22, PT-76: a TV has nothing to step up to, so it never takes a password
        raise HTTPException(status.HTTP_403_FORBIDDEN, ADMIN_ON_A_TV)
    refused = check_password(state, request, session.username, body.password)
    if refused is not None:
        return refused
    token = session_token(request, state.settings)[0]
    assert token is not None
    state.auth.mark_password_checked(token)
    log.info("password confirmed for a protected action")
    _record_admin(state, tasks, session.username, "confirmed-password-for", "a protected action", session.kind)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# PT-18: from this site, but any Content-Type: the web app, TV page and Roku send it without a body, and its CSRF
# header already needs a preflight no other origin gets.
@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, dependencies=[ThisSite])
def logout(request: Request, response: Response, state: StateDep, session: CsrfDep) -> Response:
    # Review H1: the accounts this device keeps remember who signs out here first, so a child signing out leaves the
    # grown-ups' tiles locked.
    held = _held(request, state)
    _stick(state, [r.token for r in held], {r.username for r in held} | {session.username})
    # Day 11, PT-33: the row this request signed in to (Session.digest: a moved session's, asked with its old cookie),
    # and the token's own (destroy_session: also a move of it that landed after this request was let in).
    state.auth.end_session(session.digest)
    state.auth.destroy_session(session_token(request, state.settings)[0])
    titleindex.forget(state, session.username)  # day 24: its own searched titles leave the search box
    response.status_code = status.HTTP_204_NO_CONTENT
    response.delete_cookie(state.settings.cookie_name, path="/")
    if _secure_cookie(request, state):  # day 9: a browser refuses a __Host- cookie (its deletion too) without Secure
        response.delete_cookie(session_cookie_name(state.settings, True), path="/", secure=True, httponly=True)
    # Day 32: only THIS account signs out; the others this device remembers stay one tap away (the container is kept).
    return response


@router.post("/add", response_model=SessionInfo, dependencies=[ThisSite])
def add_account(request: Request, response: Response, state: StateDep, session: CsrfDep) -> SessionInfo:
    """Day 32: "Someone else…": the sign-in page, with this account kept signed in. The active session moves into the
    container cookie (nothing ends) and the session cookie is cleared; the page then shows every remembered account,
    this one too, and a sign-in adds another. At most MAX_REMEMBERED accounts: with six already, the sign-in page
    still opens, and a sign-in there ends the oldest (login)."""
    held_tokens = _held_tokens(request, state)
    keep: list[Remembered] = []

    def settle(conn: sqlite3.Connection) -> DevicePlan:
        # One transaction (day 32 follow-up): the active session parks and the duplicates and overflow end together,
        # decided once the write lock is held, so no step lands without the others and another tab's move is seen.
        nonlocal keep
        active, held = _active(request, state, conn, parked=None), _held(request, state, conn)
        keep = _one_each(([active] if active else []) + held)[:MAX_REMEMBERED]
        stays = {r.token for r in keep}
        return DevicePlan(
            park=[r.token for r in keep], device=state.auth.device_of(conn, [r.token for r in keep] + held_tokens),
            # a session cookie nothing may keep (a lone pre-switch cookie) signs out, as "Sign out" does
            end=[t for t in held_tokens if t not in stays],
            end_digests=[] if active is not None else [session.digest] if session.digest else [])

    try:
        state.auth.settle_device(settle)
    except SessionWriteBusy as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Try again in a moment") from exc
    name = state.settings.cookie_name
    response.delete_cookie(name, path="/")
    if _secure_cookie(request, state):
        response.delete_cookie(session_cookie_name(state.settings, True), path="/", secure=True, httponly=True)
    _set_others(response, state, request, keep)
    return SessionInfo(authenticated=False, setup_required=False, accounts=_tiles(state, keep, None))


@router.post("/logout/all", status_code=status.HTTP_204_NO_CONTENT, dependencies=[ThisSite])
def logout_all(request: Request, response: Response, state: StateDep) -> Response:
    """Day 32: sign out of every account this device remembers, the active one included: their sessions end on the
    server (not just forgotten by this browser), and both cookies are cleared. Works with nobody active (the sign-in
    page offers it too); other devices' sessions of the same accounts stand. No CSRF header (it must work signed out);
    ``ThisSite`` refuses another site's request, and the worst a forged one does is sign a device out."""
    name = state.settings.cookie_name
    cookies = session_cookies(request.headers, HOST_PREFIX + name) + session_cookies(request.headers, name)
    held = _held(request, state)
    active = _active(request, state)
    named = list(dict.fromkeys(cookies + _held_tokens(request, state)))
    # Day 32 r3 (review MED 6): every session of this device too, also a sign-in whose answer this jar never kept
    # (another copy of it signed in while this one switched). Only a token this jar holds names the device.
    state.auth.end_device(named)
    for token in named:
        state.auth.destroy_session(token)
    for username in dict.fromkeys(r.username for r in ([active] if active else []) + held):
        titleindex.forget(state, username)  # day 24: its own searched titles leave the search box
    response.status_code = status.HTTP_204_NO_CONTENT
    response.delete_cookie(name, path="/")
    if _secure_cookie(request, state):
        response.delete_cookie(session_cookie_name(state.settings, True), path="/", secure=True, httponly=True)
    _set_others(response, state, request, [])
    return response


# ----- device-code sign-in (docs/DEVICE-SIGNIN.md)


class DeviceStartRequest(BaseModel):
    client: str = Field("", max_length=200)


class DeviceStart(BaseModel):
    device_code: str
    user_code: str
    verification_uri: str
    verification_uri_complete: str
    interval: int
    expires_in: int


class DevicePollRequest(BaseModel):
    device_code: str = Field(min_length=1, max_length=128)
    # Return the session token in the body, for clients that cannot keep the cookie (Roku). Then send it as
    # ``Authorization: Bearer <token>``. Browser-based TV apps leave this off and keep the HttpOnly cookie.
    token: bool = False


class DeviceSessionInfo(SessionInfo):
    token: str | None = None
    expires_at: float | None = None


class UserCodeRequest(BaseModel):
    user_code: str = Field(min_length=1, max_length=32)


class DeviceRequest(BaseModel):
    client: str
    client_ip: str | None
    requested_at: float
    expires_in: int


class SignedInDevice(BaseModel):
    id: int
    kind: str
    client: str
    created_at: float
    last_seen_at: float
    expires_at: float
    current: bool


def _device_error(exc: DeviceCodeError) -> HTTPException:
    headers = {"Retry-After": "3"} if exc.status == 429 else None
    return HTTPException(exc.status, str(exc), headers=headers)


def _request_view(pending: Pending) -> DeviceRequest:
    return DeviceRequest(client=tv_name(pending.client), client_ip=pending.client_ip, requested_at=pending.created_at,
                         expires_in=max(0, int(pending.expires_at - time.time())))


@router.post("/device/start", response_model=DeviceStart, dependencies=[JsonThisSite])  # PT-18
def device_start(body: DeviceStartRequest, request: Request, state: StateDep) -> DeviceStart:
    """A TV asks for a code to show. Unauthenticated; rate limited like login (app/middleware.py)."""
    assert state.device_codes is not None
    try:
        started = state.device_codes.start(body.client, request.client.host if request.client else None)
    except DeviceCodeError as exc:
        raise _device_error(exc) from exc
    base = str(request.base_url).rstrip("/")
    if request.url.scheme != "https":
        # Day 20, PT-66: the TV's own address (http://192.168.1.12:8002) would have the phone type its password over plain
        # HTTP. The phone opens the app's HTTPS address instead (the first https one of CLEARSTREAM_PUBLIC_ORIGINS).
        base = next((o for o in state.settings.public_origins if o.startswith("https://")), base)
    log.info("device sign-in code issued")
    return DeviceStart(device_code=started.device_code, user_code=started.user_code,
                       verification_uri=f"{base}/#link",
                       verification_uri_complete=f"{base}/#link?code={started.user_code}",
                       interval=started.interval, expires_in=started.expires_in)


@router.post("/device/poll", response_model=DeviceSessionInfo, response_model_exclude_none=True,
             dependencies=[JsonThisSite],  # PT-18: a poll of the attacker's approved code signs a browser in too
             responses={428: {"description": "Waiting for approval"}, 403: {"description": "Declined"},
                        410: {"description": "Expired or unknown"}, 429: {"description": "Polling too fast"}})
def device_poll(body: DevicePollRequest, request: Request, response: Response, state: StateDep) -> object:
    """The TV checks whether its code was approved. Success happens once: the code is deleted as it is read."""
    assert state.device_codes is not None
    try:
        username, client = state.device_codes.poll(body.device_code)
    except DeviceCodeError as exc:
        if exc.status == 428:  # the expected answer for minutes on end: no error log, no exception noise
            return JSONResponse({"detail": str(exc), "status": "pending"}, status_code=428)
        raise _device_error(exc) from exc
    except PollBusy as exc:  # day 8: a pending code's poll in a disk stall, as the approved one's session write
        return _disk_busy(request, exc, "device-poll")
    codes = state.device_codes
    try:
        # The code is deleted in the session's own transaction (day 7 review): a session write the stalled disk
        # holds up leaves the approval for the TV's next poll, instead of spending it.
        token, session = state.auth.create_session(  # day 20, PT-65: a TV on the LAN port gets a LAN-only session
            username, kind="device", client=client, claim=lambda conn: codes.claim(conn, body.device_code, username),
            lan_http=lan_http(request, state.settings))
    except DeviceCodeError as exc:  # another poll of the same code signed in first
        raise _device_error(exc) from exc
    except SessionWriteBusy as exc:
        return _disk_busy(request, exc, "device")
    _set_cookie(response, state, request, token, session.expires_at)
    log.info("device signed in", extra={"client": client})
    return DeviceSessionInfo(
        authenticated=True, setup_required=False, username=session.username, csrf_token=session.csrf_token,
        admin=False, token=token if body.token else None,  # day 21, PT-72: a TV's session never administers
        expires_at=session.expires_at,
        **_choices_of(state, session.username),
    )


@router.post("/device/lookup", response_model=DeviceRequest)
def device_lookup(body: UserCodeRequest, state: StateDep, session: CsrfDep) -> DeviceRequest:
    """What a typed code would sign in, shown before the person approves it."""
    assert state.device_codes is not None
    try:
        return _request_view(state.device_codes.lookup(body.user_code, session.username))
    except DeviceCodeError as exc:
        raise _device_error(exc) from exc


@router.post("/device/approve", response_model=DeviceRequest)
def device_approve(body: UserCodeRequest, state: StateDep, session: CsrfDep) -> DeviceRequest:
    """Sign the waiting device in as the current account."""
    assert state.device_codes is not None
    try:
        pending = state.device_codes.decide(body.user_code, session.username, approve=True)
    except DeviceCodeError as exc:
        raise _device_error(exc) from exc
    log.info("device sign-in approved", extra={"client": pending.client})
    return _request_view(pending)


@router.post("/device/deny", response_model=DeviceRequest)
def device_deny(body: UserCodeRequest, state: StateDep, session: CsrfDep) -> DeviceRequest:
    assert state.device_codes is not None
    try:
        pending = state.device_codes.decide(body.user_code, session.username, approve=False)
    except DeviceCodeError as exc:
        raise _device_error(exc) from exc
    log.info("device sign-in declined", extra={"client": pending.client})
    return _request_view(pending)


@router.get("/devices", response_model=list[SignedInDevice])
def devices(request: Request, state: StateDep, session: SessionDep) -> list[dict[str, object]]:
    """This account's signed-in browsers and TVs."""
    rows = state.auth.list_sessions(session.username, session_token(request, state.settings)[0],
                                    digest=session.digest)  # day 11, PT-33: the row it signed in to
    return rows


@router.delete("/devices/{session_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def revoke_device(session_id: int, request: Request, state: StateDep, session: CsrfDep) -> Response:
    """Sign one of this account's browsers or TVs out."""
    held = _held(request, state)  # review H1: as Sign out, the accounts kept here remember who signs out
    _stick(state, [r.token for r in held] + _jar_tokens(request, state, _secure_cookie(request, state)),
           {r.username for r in held} | {session.username})
    if not state.auth.revoke_session(session.username, session_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That device is not signed in")
    log.info("device signed out from the devices list")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/devices/sign-out-others")
def revoke_other_devices(request: Request, state: StateDep, session: CsrfDep) -> dict[str, int]:
    """Sign this account out of every other browser and TV; the session asking stays signed in."""
    count = state.auth.revoke_other_sessions(session.username, session_token(request, state.settings)[0],
                                             digest=session.digest)  # day 11, PT-33: asked with the old cookie
    log.info("signed out everywhere else", extra={"sessions": count})
    return {"signed_out": count}


# ----- Day 20, "Who's watching?" (docs/PLAY-NOW.md "Day 20: Who's watching?")
#
# A living-room TV is shared. Each person links it once with their own phone (the code sign-in above), and the TV asks
# "Who's watching?" before it shows anyone's Continue watching or pick-up. The TV must hold several people's sessions
# without its page ever reading one, and it has one HttpOnly session cookie. So its people are kept in a second
# HttpOnly cookie, the jar: the device-session tokens of the people who linked it, "."-joined, which only these two
# routes read. Choosing a person sets the session cookie to that person's token, so every other route sees exactly
# one person's code-linked TV, as before. Only device sessions join (a password typed on the TV is never kept), each
# account once; whoever is signed out of the TV (Settings → Devices, a password reset, a disabled account, 90 days
# unused) drops out at the next list. Over plain http the jar goes only to these routes (its Path), so the tokens cross
# the LAN only when the TV lists or switches; over https it is __Host- (no other tailnet host can toss one in).
# PT-100 (docs/SECURITY.md "PT-100: the TV jar holds parked sessions"): everyone in the jar but the person the TV is on
# is parked, as a browser's remembered accounts are (day 32), so a jar value set as the session cookie opens nobody and
# the day-36 lock on /tv/switch can't be stepped round. A list parks whoever is idle; a switch swaps in one transaction.
TV_JAR = "cs_tv"  # with the default cookie_name; _jar_name follows the setting
TV_JAR_PATH = "/api/auth/tv"
TV_PEOPLE_MAX = 8  # a family; past it the person who linked the TV longest ago leaves the jar, and is signed out


def _jar_name(state: StateDep, secure: bool) -> str:
    """Day 20 review (docs/SECURITY.md "Day 20: review fixes"): named from ``cookie_name`` as the session cookie is
    ("cs_session" -> "cs_tv"). Cookies ignore ports, so a fixed name let a sandbox with its own cookie name on this
    host read or delete production's jar."""
    name = state.settings.cookie_name.removesuffix("_session") + "_tv"
    return HOST_PREFIX + name if secure else name


class TvPerson(BaseModel):
    id: int  # the session's row id, as Settings → Devices lists it (not a secret)
    name: str
    current: bool
    asks: bool = False  # day 36: switching to this person asks for the PIN or the administrator's password
    pin: bool = False  # day 36: the household PIN can answer (never for the administrator, whose password only)


class TvPeople(BaseModel):
    people: list[TvPerson]


class TvSwitchRequest(BaseModel):
    id: int
    password: str | None = Field(None, min_length=1, max_length=1024)  # day 36: the PIN or the password, when asked


def _jar_tokens(request: Request, state: StateDep, secure: bool) -> list[str]:
    """The jar's tokens, oldest link first. None when there is no jar, or more than one (PT-20: a tossed copy)."""
    sent = session_cookies(request.headers, _jar_name(state, secure))
    if len(sent) != 1:
        return []
    return list(dict.fromkeys(t for t in sent[0].split(".") if 0 < len(t) <= 128))[:TV_PEOPLE_MAX]


def _set_jar(response: Response, request: Request, state: StateDep, tokens: list[str]) -> None:
    secure = _secure_cookie(request, state)
    name, path = _jar_name(state, secure), "/" if secure else TV_JAR_PATH
    if not tokens:
        response.delete_cookie(name, path=path, secure=secure, httponly=True)
        return
    response.set_cookie(name, ".".join(tokens), max_age=state.settings.session_max_days * 86400,  # every session's cap
                        httponly=True, secure=secure, samesite=state.settings.cookie_samesite,  # type: ignore[arg-type]
                        path=path)


def _jar_people(request: Request, state: StateDep, tokens: list[str]) -> list[dict[str, object]]:
    """The jar's live device sessions, in jar order: ``token``, ``id``, ``username`` and ``parked`` (PT-100). A read
    only: listing a person is not their use of the TV, so it neither slides their session nor marks it seen
    (get_session would)."""
    if not tokens:
        return []
    now, lan = time.time(), lan_http(request, state.settings)
    digests = {token_digest(t): t for t in tokens}
    with state.auth.db.connect() as conn:
        rows = conn.execute(  # the f-string adds placeholders only
            "SELECT s.rowid AS id, s.token_hash, s.username, s.kind, s.expires_at, s.created_at, s.lan_http, "  # noqa: S608
            "s.parked "
            "FROM sessions s LEFT JOIN users u ON u.username = s.username "
            f"WHERE s.token_hash IN ({','.join('?' * len(digests))}) "
            "AND (s.username = ? OR (u.username IS NOT NULL AND u.disabled = 0))",
            (*digests, state.settings.admin_username)).fetchall()
    cap = state.settings.session_max_days * 86400.0
    # get_session's own rules: alive, under the cap, and a LAN session only over the LAN port (day 20, PT-65).
    alive = {r["token_hash"]: r for r in rows if r["kind"] == "device" and r["expires_at"] >= now
             and (r["created_at"] or 0) + cap >= now and (lan or not r["lan_http"])}
    return [{"token": t, "id": alive[d]["id"], "username": alive[d]["username"], "parked": bool(alive[d]["parked"])}
            for d, t in digests.items() if d in alive]


def _tv_busy() -> HTTPException:
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Your library is busy. Try again in a moment.",
                         headers={"Retry-After": "2"})


def _park_jar(state: StateDep, tokens: list[str], token: str | None) -> bool:
    """PT-100: park these idle jar sessions (``_park`` takes MAX_REMEMBERED at a time; a jar holds TV_PEOPLE_MAX). Under
    the write lock it first checks that the TV's own cookie, when it is one of the jar's, is still the usable one: a
    switch that committed in between parked it and made another the usable one, which this list must not park. False
    when the database stayed busy (the next list parks them)."""
    cookie = token_digest(token) if token else None

    def plan(chunk: list[str]) -> Callable[[sqlite3.Connection], DevicePlan | None]:
        def decide(conn: sqlite3.Connection) -> DevicePlan | None:
            if cookie is not None:
                row = conn.execute("SELECT parked FROM sessions WHERE token_hash = ? AND kind = 'device'",
                                   (cookie,)).fetchone()
                if row is not None and row["parked"]:
                    return None
            return DevicePlan(park=chunk)
        return decide

    try:
        for start in range(0, len(tokens), MAX_REMEMBERED):
            if state.auth.settle_device(plan(tokens[start:start + MAX_REMEMBERED])) is None:
                return False
    except SessionWriteBusy:
        log.warning("TV people not parked (busy database); the next list parks them")
        return False
    return True


def _tv_jar(request: Request, response: Response,
            state: StateDep) -> tuple[list[dict[str, object]], str | None, Session | None]:
    """The jar's people, the TV's own session token and its Session (None when signed out or Bearer). The TV's own
    session joins when it is a code sign-in not yet in the jar (the person just added, or a TV linked before day 20);
    it replaces an older link of the same account, whose session ends. The answer rewrites the jar when it changed."""
    sent = _jar_tokens(request, state, _secure_cookie(request, state))
    token, bearer, legacy = session_credential(request, state.settings)
    try:
        people = _jar_people(request, state, sent)
        own = None if bearer else state.auth.get_session(token, legacy=legacy,
                                                         lan_http=lan_http(request, state.settings))
    except sqlite3.OperationalError as exc:
        if busy_error(exc):
            raise _tv_busy() from exc
        raise
    if own is not None and own.kind == "device" and token and all(p["token"] != token for p in people):
        for old in [p for p in people if p["username"] == own.username]:
            people.remove(old)
            try:
                state.auth.end_session(token_digest(str(old["token"])))
            except sqlite3.OperationalError:
                log.warning("older TV link not ended (busy database); it ends unused")
        people = [*people, {"token": token, "id": 0, "username": own.username}]
        # Day 20 review: the person who linked the TV longest ago leaves the jar, and their TV session ends with it
        # (it stayed signed in, out of the TV's list, until its 90 days ran out).
        for old in people[:-TV_PEOPLE_MAX]:
            try:
                state.auth.end_session(token_digest(str(old["token"])))
            except sqlite3.OperationalError:
                log.warning("TV link past the jar's limit not ended (busy database); it ends unused")
        people = people[-TV_PEOPLE_MAX:]
        people = _jar_people(request, state, [str(p["token"]) for p in people])  # the new one's row id
        # Round 3: a person linked to the TV is marked as they join (the phone's link can't see the TV's jar).
        _stick(state, [str(p["token"]) for p in people], {str(p["username"]) for p in people})
        log.info("TV person added", extra={"people": len(people)})
    idle = [str(p["token"]) for p in people if p["token"] != token and not p["parked"]]
    if idle and _park_jar(state, idle, token):
        for p in people:
            p["parked"] = p["parked"] or p["token"] in idle
    kept = [str(p["token"]) for p in people]
    if kept != sent:
        _set_jar(response, request, state, kept)
    return people, token, own


@router.get("/tv/people", response_model=TvPeople)
def tv_people(request: Request, response: Response, state: StateDep) -> TvPeople:
    """Who's watching? The people who linked this TV, oldest link first (``_tv_jar``). No session needed: a TV whose
    person was signed out still lists the others."""
    people, token, own = _tv_jar(request, response, state)
    device = {str(p["username"]) for p in people} | ({own.username} if own else set())
    tokens = [str(p["token"]) for p in people]
    pool = _stick(state, tokens, device)  # review H1: the TV's people remember who was on it
    pin = _pin_set(state)
    listed = []
    for p in people:
        name = str(p["username"])
        locked = _locked(state, name, pool)
        listed.append(TvPerson(id=int(str(p["id"])), name=name, current=p["token"] == token and not p["parked"],
                               asks=locked,
                               pin=locked and pin and not state.auth.is_admin(name)))
    return TvPeople(people=listed)


@router.post("/tv/switch", response_model=SessionInfo, dependencies=[JsonThisSite])
def tv_switch(body: TvSwitchRequest, request: Request, response: Response, state: StateDep,
              tasks: BackgroundTasks) -> SessionInfo:
    """The person picked on "Who's watching?": the session cookie becomes their TV session, from the jar. The TV's own
    code sign-in stays in the jar (``_tv_jar``); a session it had that can't join (a member's password sign-in on the
    TV) ends, so nothing is left signed in unseen. PT-100: the person picked is parked like everyone in the jar but
    the one the TV is on, so the swap (unpark them, park the rest, end that password sign-in) is one transaction."""
    people, token, own = _tv_jar(request, response, state)
    person = next((p for p in people if p["id"] == body.id), None)
    if person is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That person isn't on this TV any more.")
    name, target = str(person["username"]), str(person["token"])
    # Day 36 (docs/PARENTAL.md "The lock"): the same rule as a browser's tile, over the people this TV holds. The
    # administrator's password is never taken over plain HTTP (``_unlock``); the PIN is.
    device = {str(p["username"]) for p in people} | ({own.username} if own else set())
    locked = _locked(state, name, _stick(state, [str(p["token"]) for p in people], device))
    if locked:
        # Review M1: the household PIN never opens the administrator, on a TV either: only the password.
        refused = (_admin_key(state, request, body.password) if state.auth.is_admin(name)
                   else _unlock(state, request, body.password))
        if refused is not None:
            wait = refused.headers.get("retry-after")
            raise HTTPException(refused.status_code, json.loads(bytes(refused.body))["detail"],
                                headers={"Retry-After": wait} if wait else None)
    if person["parked"] or target != token:
        # The usable one first: _park takes MAX_REMEMBERED, and the list just parked the rest.
        rest = sorted((p for p in people if p["token"] != target), key=lambda p: bool(p["parked"]))
        ended = [own.digest] if own is not None and own.kind != "device" else []
        plan = DevicePlan(park=[str(p["token"]) for p in rest][:MAX_REMEMBERED], end_digests=ended,
                          target=target if person["parked"] else None)
        try:
            if plan.target is not None:
                switched = state.auth.switch_sessions(lambda _conn: plan) is not None
            else:  # the list couldn't park them (busy): they are usable already; park the rest
                switched = state.auth.settle_device(lambda _conn: plan) is not None
        except SessionWriteBusy as exc:
            raise _tv_busy() from exc
        if not switched:  # signed out (or picked) elsewhere since the list
            raise HTTPException(status.HTTP_404_NOT_FOUND, "That person isn't on this TV any more.")
    try:
        session = state.auth.get_session(target, lan_http=lan_http(request, state.settings))
    except sqlite3.OperationalError as exc:
        if busy_error(exc):
            raise _tv_busy() from exc
        raise
    if session is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That person isn't on this TV any more.")
    _set_cookie(response, state, request, target, session.expires_at)
    # #185 (docs/STREAMING.md "#185: a TV's leftover stream"): what the others on this TV left running ends now (an app
    # that crashed mid-film never ended its own), not at the 75 s idle limit. Their TV sign-ins are this TV's alone.
    left = {(str(p["username"]), state.auth.signin_digest(str(p["token"]))) for p in people if p["token"] != target}
    if own is not None and token and token != target:
        left.add((own.username, own.digest or state.auth.signin_digest(token)))
    if left:
        tasks.add_task(transcode.end_screens, left)
    log.info("TV person chosen")
    return SessionInfo(authenticated=True, setup_required=False, username=session.username,
                       csrf_token=session.csrf_token,
                       admin=administers(request, session, state),  # day 21: a TV's session is false (PT-72)
                       **_choices_of(state, session.username, administers(request, session, state)))
