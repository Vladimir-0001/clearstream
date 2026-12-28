"""Static Play on: hand playback between the open Static screens of one signed-in member (docs/SCREENS-API.md).

Every open page (web, TV web app, app) makes its own private ``screen`` id (32 random lowercase hex) and long-polls
``POST /api/screens {"action": "listen"}``; while it listens it is listed to the member's other screens under a
public id the server derives from it. Another screen of the same member can then ``open`` a title on an idle screen
or ``pause``/``resume``/``back``/``forward`` the player that screen reports. The server relays one command to the
listener that is there now and waits ~6 s for its ``ack``; nothing is stored, queued or replayed after that.

All of it lives in memory (``ScreenRelay`` at ``state._screens``), bounded, and is scoped to the member's account and
its generation: no one sees or reaches another member's screens, the administrator included."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import itertools
import logging
import secrets
import time
from dataclasses import dataclass, field
from ipaddress import IPv4Address, ip_address, ip_network
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

from app.deps import CsrfDep, StateDep
from app.middleware import DOOR_KEY, LISTENER_KEY, allowed_networks, lan_ip, note_held
from app.routers.playback import screen_name
from app.security import Session, client_name

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/screens", tags=["screens"])

# Seconds. Module-level so tests can shorten them; read at call time.
LISTEN_IDLE = 12.0  # an idle screen's listen is answered {} after this
LISTEN_PLAYING = 4.0  # a screen with a player (``play`` set) re-reports its position this often
ACK_TIMEOUT = 6.0  # a command not acked by its target within this answers the sender 504 and is forgotten
LIVE_GRACE = 5.0  # a screen stays listed this long after its last listen ended (the gap between two polls)
MAX_PER_MEMBER = 12  # a member's 13th open screen drops the one heard from least recently
MAX_SCREENS = 512  # every member together; past it a new screen is refused 503 until some go quiet
# #245, "near": the home's own public IPv4, so a phone at home that comes in through the public address (the tunnel)
# counts as home. Asked of Cloudflare only while a signed-in member's request is coming in by the Cloudflare door (the
# household goes through Cloudflare anyway): a server nobody reaches through Cloudflare never makes this call. In the
# background from the app's own way out, never while a request waits; a failure only means no one-tap chip.
HOME_TRACE = "https://1.1.1.1/cdn-cgi/trace"
HOME_EVERY = 3 * 3600.0  # at most one read this often, answered or not
HOME_KEEP = 6 * 3600.0  # an older answer (every read since failed) counts for nothing: no chip rather than a wrong one

Hex32 = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Position = Annotated[float, Field(ge=0, le=1e7, allow_inf_nan=False, strict=True)]
Media = Annotated[StrictInt, Field(ge=1, le=2**53)]
COMMANDS = ("pause", "resume", "back", "forward")


class ScreensBody(BaseModel):
    """One request. Which fields each action needs is checked below; others are ignored."""

    model_config = ConfigDict(extra="ignore")

    screen: Hex32
    action: Literal["listen", "list", "open", "pause", "resume", "back", "forward", "ack"]
    tv: StrictBool | None = None
    media: Media | None = None
    position: Position | None = None
    paused: StrictBool | None = None
    play: Hex32 | None = None
    target: Hex32 | None = None
    receipt: Hex32 | None = None
    ok: StrictBool | None = None

    @model_validator(mode="after")
    def _fields_for_action(self) -> ScreensBody:
        need: tuple[str, ...] = {
            "listen": ("tv", "position", "paused"),
            "list": (),
            "open": ("target", "media", "position"),
            "ack": ("receipt", "ok", "position"),
        }.get(self.action, ("target", "media", "play"))
        missing = [name for name in need if getattr(self, name) is None]
        if missing:
            raise ValueError(f"{self.action} needs {', '.join(missing)}")
        if self.action == "listen" and self.play is not None and self.media is None:
            raise ValueError("a listen with a player needs its media")
        if self.action == "open" and self.play is not None:
            raise ValueError("open goes to an idle screen: play must be null")
        return self


@dataclass(eq=False)
class _Command:
    receipt: str
    target: _Screen
    payload: dict[str, Any]
    done: asyncio.Future[dict[str, Any] | None]
    delivered: bool = False


@dataclass(eq=False)
class _Screen:
    secret: str = field(repr=False)
    id: str
    username: str
    generation: int
    digest: str = field(repr=False)
    name: str
    order: int
    tv: bool = False
    media: int | None = None
    position: float = 0.0
    paused: bool = True
    play: str | None = None
    seen: float = 0.0  # monotonic: when a listen last started or ended
    place: str | None = None  # #245: where its last listen came from (_place); None when the server couldn't tell
    waiter: asyncio.Future[dict[str, Any]] | None = None
    pending: _Command | None = None

    def member(self) -> tuple[str, int]:
        return self.username, self.generation

    def live(self, now: float) -> bool:
        return (self.waiter is not None and not self.waiter.done()) or now - self.seen <= LIVE_GRACE


def _settle(fut: asyncio.Future[Any], value: Any) -> None:
    """Answer ``fut`` once, from whichever loop we are on (production has one; this stays right with two)."""
    if fut.done():
        return
    try:
        here = asyncio.get_running_loop()
    except RuntimeError:
        here = None
    loop = fut.get_loop()
    if here is loop:
        fut.set_result(value)
    else:
        loop.call_soon_threadsafe(lambda: fut.done() or fut.set_result(value))


class ScreenRelay:
    """The open screens of every member, per app (``state._screens``). In memory only: a restart forgets them all and
    each page simply listens again (its public id changes with the relay's key)."""

    def __init__(self) -> None:
        self._key = secrets.token_bytes(32)
        self.screens: dict[str, _Screen] = {}  # private screen id -> screen
        self.receipts: dict[str, _Command] = {}  # receipt -> the one command in flight to its target
        self._order = itertools.count()
        self.home_ip: str | None = None  # #245: the home's public IPv4 (HOME_TRACE), when last read
        self.home_at = float("-inf")
        self.home_tried = float("-inf")
        self._home_task: asyncio.Task[None] | None = None

    # ----- identity

    def public_id(self, secret: str) -> str:
        return hmac.new(self._key, b"static-screen:" + secret.encode(), hashlib.sha256).hexdigest()[:32]

    def bound(self, secret: str, session: Session) -> _Screen | None:
        """The screen ``secret`` names, if any; 409 when it was made by another sign-in (the page makes a new id)."""
        screen = self.screens.get(secret)
        if screen is not None and (screen.username, screen.generation, screen.digest) != (
                session.username, session.generation, session.digest):
            raise HTTPException(status.HTTP_409_CONFLICT, "screen_taken")
        return screen

    def of_member(self, member: tuple[str, int], now: float) -> list[_Screen]:
        return sorted((s for s in self.screens.values() if s.member() == member and s.live(now)),
                      key=lambda s: s.order)

    # ----- bounds

    def prune(self, now: float) -> None:
        for secret, screen in list(self.screens.items()):
            if not screen.live(now) and (screen.pending is None or screen.pending.done.done()):
                self._drop(secret)
        for receipt, cmd in list(self.receipts.items()):
            if cmd.done.done():
                del self.receipts[receipt]

    def _drop(self, secret: str) -> None:
        screen = self.screens.pop(secret, None)
        if screen is None:
            return
        if screen.waiter is not None:
            _settle(screen.waiter, {})
        if screen.pending is not None:
            _settle(screen.pending.done, None)  # its sender: 404, the screen went
            self.receipts.pop(screen.pending.receipt, None)
        screen.waiter = screen.pending = None

    def make_room(self, member: tuple[str, int], now: float) -> None:
        mine = [s for s in self.screens.values() if s.member() == member]
        while len(mine) >= MAX_PER_MEMBER:
            quietest = min(mine, key=lambda s: (s.waiter is not None and not s.waiter.done(), s.seen))
            self._drop(quietest.secret)
            mine.remove(quietest)
        if len(self.screens) >= MAX_SCREENS:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "too_many_screens")

    # ----- the home's public address (#245)

    def home(self, http: Any, now: float) -> str | None:
        """The home's public IPv4 if read within HOME_KEEP, else None. Called only for a request that came in by the
        Cloudflare door (``_place``). An answer older than HOME_EVERY starts a read in the background (one at a time,
        at most one every HOME_EVERY); the caller never waits for it."""
        if (http is not None and now - self.home_tried >= HOME_EVERY
                and (self._home_task is None or self._home_task.done())):
            self.home_tried = now
            self._home_task = asyncio.get_running_loop().create_task(self._read_home(http))
        return self.home_ip if now - self.home_at <= HOME_KEEP else None

    async def _read_home(self, http: Any) -> None:
        try:
            response = await http.get(HOME_TRACE, timeout=2.0)
            response.raise_for_status()
            found = next((line[3:].strip() for line in response.text.splitlines() if line.startswith("ip=")), "")
            address = ip_address(found)
            if not isinstance(address, IPv4Address) or not address.is_global:
                raise ValueError("not a public IPv4 address")
        except Exception as exc:  # noqa: BLE001 - no answer only means no one-tap chip
            log.debug("the home's public address couldn't be read", extra={"error": repr(exc)[:200]})
            return
        self.home_ip, self.home_at = str(address), time.monotonic()

    # ----- names

    def names(self, member: tuple[str, int], now: float) -> dict[str, str]:
        """Each live screen's name, numbered in the order they appeared when two share one ("Mac", "Mac 2"), so
        every screen of the member sees the same names."""
        seen: dict[str, int] = {}
        out: dict[str, str] = {}
        for screen in self.of_member(member, now):
            seen[screen.name] = count = seen.get(screen.name, 0) + 1
            out[screen.secret] = screen.name if count == 1 else f"{screen.name} {count}"
        return out


def relay(state: Any) -> ScreenRelay:
    found = getattr(state, "_screens", None)
    if found is None:
        found = state._screens = ScreenRelay()
    return found


async def _friendly_name(state: Any, session: Session, request: Request, tv: bool) -> str:
    """The screen in the family's words ("iPhone", "Samsung TV", "Windows PC"): from the sign-in's stored name, else
    the browser's, else generic. Never the raw sign-in name or user agent."""

    def stored() -> str | None:
        with state.db.connect() as conn:
            row = conn.execute("SELECT COALESCE(client, kind) FROM sessions WHERE token_hash=?",
                               (session.digest,)).fetchone()
        return row[0] if row else None

    try:
        signin = await asyncio.to_thread(stored) if session.digest else None
    except Exception as exc:  # noqa: BLE001 - a busy database costs only a nicer name
        log.info("the screen's sign-in name couldn't be read", extra={"error": repr(exc)[:200]})
        signin = None
    name = screen_name(signin) or screen_name(client_name(request.headers.get("user-agent")))
    if tv and "TV" not in name:
        return "TV"
    return name or "Browser"


def _place(request: Request, state: Any, hub: ScreenRelay, now: float) -> str | None:
    """#245: where a request came from, as far as the server can tell, so a phone is offered a one-tap send only to
    a TV at the same place. None when it can't tell (no chip):

    - "home": the LAN port from an allowed LAN address, or the tunnel from the home's own public IPv4 (``home``,
      the only place the server asks Cloudflare for that address);
    - "public:<address>": the tunnel from another public address (IPv6 by its /64);
    - None: the tailnet (Tailscale Serve and Funnel), the host's own probes, an untagged request, a private address."""
    listener = request.scope.get(LISTENER_KEY)
    client = request.client.host if request.client else None
    if listener == "direct":
        return "home" if lan_ip(client, allowed_networks(tuple(state.settings.direct_allow))) else None
    if listener != "proxy" or request.scope.get(DOOR_KEY) != "cloudflare":
        return None
    try:
        address = ip_address(client or "")
    except ValueError:
        return None
    if not address.is_global:
        return None
    if address.version == 6:
        return "public:" + str(ip_network(f"{address}/64", strict=False))
    return "home" if hub.home(getattr(state, "http", None), now) == str(address) else f"public:{address}"


async def _wait(fut: asyncio.Future[Any], timeout: float) -> bool:
    """Wait up to ``timeout`` for ``fut`` without cancelling it (an answer set at the deadline is still seen)."""
    started = time.monotonic()
    try:
        await asyncio.wait({fut}, timeout=timeout)
    finally:
        note_held(time.monotonic() - started)
    return fut.done() and not fut.cancelled()


# ----- the route


@router.post("")
async def screens(body: ScreensBody, request: Request, state: StateDep, session: CsrfDep) -> dict[str, Any]:
    hub = relay(state)
    now = time.monotonic()
    hub.prune(now)
    me = hub.bound(body.screen, session)
    member = (session.username, session.generation)
    if body.action == "listen":
        return await _listen(hub, body, me, member, request, state, session)
    if body.action == "list":
        names = hub.names(member, now)
        here = _place(request, state, hub, now)
        return {"self": hub.public_id(body.screen), "screens": [
            {"id": s.id, "name": names[s.secret], "media": s.media, "position": s.position, "paused": s.paused,
             "play": s.play, "tv": s.tv, "near": here is not None and s.place == here}
            for s in hub.of_member(member, now) if s.secret != body.screen]}
    if body.action == "ack":
        return _ack(hub, body, me)
    return await _command(hub, body, member, now)


async def _listen(hub: ScreenRelay, body: ScreensBody, me: _Screen | None, member: tuple[str, int],
                  request: Request, state: Any, session: Session) -> dict[str, Any]:
    if me is None:
        name = await _friendly_name(state, session, request, bool(body.tv))
        me = hub.bound(body.screen, session)  # another listen of this page may have made it meanwhile
        if me is None:
            hub.make_room(member, time.monotonic())
            me = _Screen(secret=body.screen, id=hub.public_id(body.screen), username=session.username,
                         generation=session.generation, digest=session.digest, name=name, order=next(hub._order))
            hub.screens[body.screen] = me
    me.tv, me.media, me.position, me.paused, me.play = (
        bool(body.tv), body.media, float(body.position or 0.0), bool(body.paused), body.play)
    me.seen = time.monotonic()
    me.place = _place(request, state, hub, me.seen)
    if me.waiter is not None:  # this page's older listen: answered empty, this one takes over
        _settle(me.waiter, {})
    cmd = me.pending
    if cmd is not None and not cmd.delivered and not cmd.done.done():
        cmd.delivered = True  # sent between two listens: handed to this one
        me.waiter = None
        return cmd.payload
    waiter: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
    me.waiter = waiter
    try:
        answered = await _wait(waiter, LISTEN_PLAYING if me.play is not None else LISTEN_IDLE)
    finally:
        if me.waiter is waiter:
            me.waiter = None
        me.seen = time.monotonic()
    if not answered:
        waiter.cancel()
        return {}
    return waiter.result()


async def _command(hub: ScreenRelay, body: ScreensBody, member: tuple[str, int], now: float) -> dict[str, Any]:
    target = next((s for s in hub.of_member(member, now) if s.id == body.target), None)
    if target is None:  # gone, never there, or another member's: all the same answer
        raise HTTPException(status.HTTP_404_NOT_FOUND, "screen_gone")
    if target.secret == body.screen:
        raise HTTPException(status.HTTP_409_CONFLICT, "self")
    if body.action == "open":
        if target.play is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, "busy")
        payload = {"action": "open", "media": body.media, "position": body.position, "play": None}
    else:
        if target.play is None or target.play != body.play or target.media != body.media:
            raise HTTPException(status.HTTP_409_CONFLICT, "stale")
        payload = {"action": body.action, "media": target.media, "position": target.position, "play": target.play}
    if target.pending is not None and not target.pending.done.done():
        raise HTTPException(status.HTTP_409_CONFLICT, "busy")
    receipt = secrets.token_hex(16)
    cmd = _Command(receipt=receipt, target=target, payload={"action": payload.pop("action"), "receipt": receipt,
                                                            **payload},
                   done=asyncio.get_running_loop().create_future())
    target.pending = cmd
    hub.receipts[receipt] = cmd
    if target.waiter is not None and not target.waiter.done():
        cmd.delivered = True
        _settle(target.waiter, cmd.payload)
    try:
        answered = await _wait(cmd.done, ACK_TIMEOUT)
    finally:
        hub.receipts.pop(receipt, None)
        if target.pending is cmd:
            target.pending = None
    if not answered:
        cmd.done.cancel()
        raise HTTPException(status.HTTP_504_GATEWAY_TIMEOUT, "no_answer")
    result = cmd.done.result()
    if result is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "screen_gone")
    if not result["ok"]:
        raise HTTPException(status.HTTP_409_CONFLICT, "declined")
    return {"ok": True, "position": result["position"]}


def _ack(hub: ScreenRelay, body: ScreensBody, me: _Screen | None) -> dict[str, Any]:
    cmd = hub.receipts.get(body.receipt or "")
    if cmd is None or me is None or cmd.target is not me or not cmd.delivered or cmd.done.done():
        raise HTTPException(status.HTTP_409_CONFLICT, "stale")
    hub.receipts.pop(cmd.receipt, None)
    position = float(body.position or 0.0)
    if body.ok:
        me.position = position
        if cmd.payload["action"] in ("pause", "resume"):
            me.paused = cmd.payload["action"] == "pause"
    _settle(cmd.done, {"ok": bool(body.ok), "position": position})
    return {}
