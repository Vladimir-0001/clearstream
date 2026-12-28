"""Health, readiness, status and legal notice."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import platform
import time
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app import __version__, connectors, diskguard, grab, healthnotes, playeronly, qr, sourcehealth
from app.deps import AdminDep, SessionDep, StateDep
from app.logging_setup import error_tally, log_file_note
from app.qbit import QbitError
from app.storage import VolumeUsage, usage

router = APIRouter(tags=["system"])
log = logging.getLogger(__name__)

LEGAL_NOTICE = (
    "Static is your private movie and TV hub. Movie descriptions, posters and trailers are "
    "provided by Cinemeta and their respective owners. Catalog listings do not imply that a title "
    "is available in your library or connected indexes. You are responsible for copyright permissions "
    "for files you download, stream or seed."
)
# The store app and the demo (app/playeronly.py) have no indexes and no downloads to speak of.
PLAYER_NOTICE = (
    "Static is your private movie and TV hub. Movie descriptions, posters and trailers are "
    "provided by Cinemeta and their respective owners. Catalog listings do not imply that a title "
    "is in your library. You are responsible for having the right to watch the files on your server."
)


class IndexStatus(BaseModel):
    running: bool
    last_run: float | None
    items: int
    note: str | None = None  # day 31 P0: a library drive gone or many files missing, in plain words (indexer.note)
    # Day 31 (#401 review): what "Forget them" would remove (the administrator's only): the count its confirmation
    # names, and the token POST /api/library/forget must send back, so a press acts on exactly these rows
    forget: int = 0
    forget_token: str | None = None
    forget_places: int = 0  # how many of them have someone's place, for the same confirmation


class SourceHealth(BaseModel):
    checked: int  # sources that answered (or failed) a lookup in the last half hour
    failing: list[str]  # of those, the ones that aren't answering


def source_health(state: Any, window: float = 1800) -> tuple[int, list[str]]:
    """Which sources answered lately and which aren't answering, so an outage reads as "sources aren't
    answering" rather than "nothing found". Connected indexers (Connections) use their own health model,
    the one Connections shows, so the header can't say "not answering" while Connections says "Working"
    (live audit 2026-11-17: the header named one indexer behind an aggregate that otherwise worked). Other
    sources use their latest outcome across the release lookups of the last half hour."""
    from app.providers.catalog import CatalogProvider

    now = time.time()
    checked, failing = 0, []
    others: set[str] = set()
    for provider in state.registry.providers.values():
        if getattr(provider, "local", False):
            # The local index falling back to the public sources is not an outage anyone has to act on now:
            # Connections reports it to the administrator (docs/LOCAL-INDEX.md).
            continue
        if not (isinstance(provider, CatalogProvider) and provider.config.url):
            others.add(provider.name)
            continue
        health = provider.health()
        if health["checked_at"] is None or health["checked_at"] < now - window:
            continue
        checked += 1
        if health["ok"] is False:
            failing.append(provider.name)
    latest: dict[str, tuple[float, bool]] = {}
    finder = state.releases
    for search in [*finder._cache.values(), *finder._inflight.values()]:
        at = search.finished or search.started
        if at < now - window:
            continue
        for query in list(search.queries):
            name = query["provider"]
            if name in others and (name not in latest or latest[name][0] <= at):
                latest[name] = (at, bool(query["error"]))
    failing += [name for name, (_, failed) in latest.items() if failed]
    return checked + len(latest), sorted(failing)


STORAGE_TTL = 30.0  # seconds the disk figures are reused


def volume_usage(state: Any) -> list[VolumeUsage | None]:
    """Disk usage of every volume, measured at most once per STORAGE_TTL (call from a worker thread).

    ``statvfs`` on the NAS's ntfs-3g drive took p95 786 ms, and Settings polls this on every open (round-2
    audit); free space doesn't move meaningfully in 30 s."""
    now = time.monotonic()
    found = getattr(state, "_volume_usage", None)
    if found is not None and now - found[0] < STORAGE_TTL:
        return list(found[1])
    s = state.settings
    volumes = [usage("downloads", s.downloads_dir), usage("data", s.data_dir), usage("config", s.config_dir)]
    volumes += [usage(f"media{i + 1}", p) for i, p in enumerate(s.media_dirs)]
    state._volume_usage = (now, volumes)
    return list(volumes)


class SystemStatus(BaseModel):
    version: str
    qbittorrent: str
    qbittorrent_version: str | None
    storage: list[VolumeUsage]
    min_free_bytes: int
    index: IndexStatus
    sources: SourceHealth
    legal_notice: str
    # Day 19 (docs/FRONTEND-PERFORMANCE.md "Day 19: web"): the version of app.js this server serves, the `?v=` its
    # shell names. A page left open for days compares it with its own and reloads when idle (app.js watchRelease).
    release: str | None = None
    # Day 29 P0 (docs/DOWNLOADS.md "Day 29: the badge on every page"): the asker's own downloads under way, the header
    # badge's count on every page; None when qBittorrent didn't say in time (the page keeps the count it shows).
    downloading: int | None = None
    # Day 31 (docs/OPERATIONS.md "What Clearstream looks after by itself"): downloads paused because the downloads disk
    # is nearly full, in plain words (diskguard.note); Settings shows it under the storage bars instead of the floor.
    storage_note: str | None = None
    # Day 31: a connector key that stopped working (connectors.keys_note), in plain words; shown beside storage_note.
    keys_note: str | None = None
    # Day 31 (#390 re-review): downloads qBittorrent stopped (a full disk, or for the administrator an error of their
    # own), in the header's words (diskguard.stopped); qbittorrent stays "ok" while it answers, so nobody polls at 10 s
    # for a download stuck for days.
    downloads_stopped: str | None = None
    # Day 32, round 2 (#412 review S2): no VPN is set up (grab's "vpn"), so the header says downloads_stopped's words in
    # place of the download client's; any other downloads_stopped (diskguard's) never hides a client that is down.
    vpn_off: bool = False
    no_vpn: bool = False  # vpn_off, and there never was one: the page offers no Get & play (grab.never_set_up)
    # Day 32 (the desk's review of #434): the administrator is told when the persisted log file can't be written (an
    # error class such as "PermissionError"); None when it works, was switched off, or the asker isn't the admin.
    log_file_off: str | None = None


def _forget_offer(state: Any, admin: bool) -> dict[str, Any]:
    offer = state.indexer.forget_offer() if admin else None
    if not offer:
        return {}
    return {"forget": offer[0], "forget_token": offer[1], "forget_places": state.indexer.forget_places()}


@router.get("/healthz", include_in_schema=True)
def healthz() -> dict[str, str]:
    """Liveness: the process is up and serving requests."""
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(state: StateDep) -> JSONResponse:
    """Readiness: database required; qBittorrent reported but non-fatal (UI stays usable).

    Day 23, PT-82 (docs/SECURITY.md "Day 23: security"): anyone may ask, unlimited, and each ask asked qBittorrent, so
    a flood during a stall took the breaker's trial calls and kept members' downloads at 503 after it. It now shares the
    status answer's one ask (``_qbit_stage``) and asks nothing while the breaker is open."""
    db_ok = await asyncio.to_thread(state.db.ping)
    if time.monotonic() < getattr(state.qbit, "_down_until", 0.0):
        qbit = "degraded: qBittorrent is not responding"
    else:
        words, _ = await _qbit_stage(state, {}, [])
        qbit = "ok" if words == "ok" else f"degraded: {words}"
    body = {"status": "ready" if db_ok else "not_ready", "database": "ok" if db_ok else "error", "qbittorrent": qbit}
    return JSONResponse(body, status_code=200 if db_ok else 503)


@router.get("/api/system/legal")
def legal() -> dict[str, str]:
    return {"notice": PLAYER_NOTICE if playeronly.asked() else LEGAL_NOTICE}


# The iPhone app's first screen (docs/IPHONE-APP.md): it asks an address this, with no sign-in, before saving it, so a
# typo or another site reads "That's not a Clearstream server" instead of a strange page. Names the product and its
# version only: nothing about the library, the accounts or the set-up. ``player_only``: this server leaves out what the
# App Store app doesn't have (app/playeronly.py), which that app checks before it opens one.
@router.get("/api/app/hello")
def app_hello() -> dict[str, Any]:
    return {"app": "clearstream", "version": __version__, "player_only": True}


PAIR_WORDS = {
    "title": "Connect your phone",
    "steps": ["Open the Static app on your phone.", "Tap Scan QR and point the camera at this code.",
              "Sign in there with your Static account."],
    "note": "The code holds only this server's address, never a sign-in.",
}


PAIR_HERE = ("This address only works on this computer, so a phone can't open it. Open Static at its "
             "address on your home network first, then show the code there.")


def _only_here(host: str) -> bool:
    """localhost and the loopback addresses: on a phone they mean the phone itself."""
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:  # a name
        return False


@router.get("/api/app/pair")
def app_pair(request: Request, _: SessionDep, address: str = "") -> dict[str, Any]:
    """Settings → Devices → Connect your phone: a QR code of the address this page was opened at (the page sends its
    ``location.origin``), which the app's Scan QR reads. Only an address this server answers at: the Host the request
    came to, or one of PUBLIC_ORIGINS. 400 for anything else (a path, a query, a sign-in in the address)."""
    refused = HTTPException(status_code=400, detail="This page's address can't be shown as a code.")
    try:
        parts = urlsplit(address)
        named = bool(parts.hostname) and parts.port != 0  # a malformed address or port raises ValueError here
    except ValueError:
        raise refused from None
    origin = f"{parts.scheme}://{parts.netloc.lower()}"
    ours = parts.netloc.lower() == request.headers.get("host", "").lower()
    if (parts.scheme not in ("http", "https") or not named or parts.username or parts.password
            or parts.path not in ("", "/") or parts.query or parts.fragment
            or not (ours or origin in request.app.state.cs.settings.public_origins)):
        raise refused
    if _only_here((parts.hostname or "").rstrip(".")):  # Static opened on the server itself (NEWCOMER-TEST.md)
        raise HTTPException(status_code=400, detail=PAIR_HERE)
    try:
        modules = qr.rows(origin)
    except ValueError:  # longer than a version-10 code holds (a legal 253-character name): words, never a 500
        raise refused from None
    return {"address": origin, "modules": modules, **PAIR_WORDS}


def page_release(app: Any) -> str | None:
    """app.js's version in the mounted static files (app/assets.py Assets), or None without them."""
    for route in app.routes:
        if getattr(route, "name", None) == "static" and isinstance(getattr(route.app, "versions", None), dict):
            return route.app.versions.get("app.js")
    return None


@router.get("/api/system/release")
async def system_release(request: Request, _: SessionDep) -> dict[str, str | None]:
    """Day 22 (docs/STREAMING.md "Day 22: server", item 1): only the release, for a page's release check (app.js
    watchRelease). The check used /api/system/status, whose qBittorrent, disk and library stages took 8-19 s in host
    stalls (production 2026-11-25), every 10 minutes from every open tab. This asks none of them."""
    return {"release": page_release(request.app)}


# Day 22 (docs/STREAMING.md "Day 22: server", item 1): each stage of the status answer is bounded, and a slow answer
# logs its stages. Production took 8.0-19.3 s in host stalls: qBittorrent's version is asked again after a quiet minute
# (qbit.VERSION_FRESH_SECONDS) and its timeout is 10 s; the disk figures and the library count ran in one thread.
STATUS_QBIT_WAIT = 2.0  # seconds the answer waits for qBittorrent's version; the ask goes on for the next answer
STATUS_STAGE_WAIT = 1.5  # seconds it waits for the disk figures, and for the library count, once either is known
# Day 23 (U23-3, docs/BRAND.md "Day 23: web truth"): a qBittorrent slow to tell its version that answered something
# within this many seconds, with no ask failed since, is still "ok" (a host stall). It was 300 s, with no failure
# rule: frozen for 80 s, the status said "ok" for 64 s while every Downloads ask timed out.
STATUS_RECENT = 10.0
STATUS_SLOW_MS = 1000.0  # an answer slower than this logs "slow system status" with each stage's time
STATUS_SLOW_WORDS = "qBittorrent is slow to answer"
# Day 24 (PT-85, docs/SECURITY.md "Day 24: security"): a qBittorrent failing fast (a reset) was asked once per status
# or /readyz request, 1,607 asks in 5 s. A second failed ask in a row answers for this many seconds; one is a blip
# (the next request asks again, day 23's "says so at once").
STATUS_FAILED_KEEP = 2.0


def _shared(state: Any, name: str, start: Any) -> asyncio.Future[Any]:
    """The stage's ask under way (one per server, however many tabs ask), else a new one from ``start()``. Its outcome
    is always retrieved, so an ask that outlives its answer never logs "exception was never retrieved"."""
    task: asyncio.Future[Any] | None = getattr(state, name, None)
    if task is None or task.done():
        task = asyncio.ensure_future(start())
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        setattr(state, name, task)
    return task


async def _timed(stage: dict[str, float], name: str, task: asyncio.Future[Any], wait: float | None) -> Any:
    """``task``'s answer within ``wait`` seconds (None: no bound), else TimeoutError; its time goes in ``stage``."""
    started = time.monotonic()
    try:
        return await asyncio.wait_for(asyncio.shield(task), wait)
    finally:
        stage[name] = round((time.monotonic() - started) * 1000, 1)


async def _version_ask(state: Any) -> str:
    """One status ask of qBittorrent's version; failed asks in a row are counted (``STATUS_FAILED_KEEP``)."""
    try:
        found = await state.qbit.version()
    except QbitError as exc:
        state._status_failures = getattr(state, "_status_failures", 0) + 1
        if state._status_failures >= 2:
            state._status_held = (time.monotonic() + STATUS_FAILED_KEEP, str(exc))
        raise
    state._status_failures = 0
    return found


async def _qbit_stage(state: Any, stage: dict[str, float], bounded: list[str]) -> tuple[str, str | None]:
    held = getattr(state, "_status_held", None)
    if held is not None and time.monotonic() < held[0]:
        return held[1], None  # the failed answer of a moment ago, asking nothing
    try:
        found = await _timed(stage, "qbit_ms", _shared(state, "_status_qbit", lambda: _version_ask(state)),
                             STATUS_QBIT_WAIT)
        state._status_version = found
        return "ok", found
    except QbitError as exc:
        return str(exc), None
    except asyncio.TimeoutError:
        bounded.append("qbit")
        answered = getattr(state.qbit, "_answered_at", None)
        failed = getattr(state.qbit, "_failed_at", float("-inf"))
        known = getattr(state, "_status_version", None)
        if (known is not None and isinstance(answered, float) and time.monotonic() - answered < STATUS_RECENT
                and not (isinstance(failed, float) and failed > answered)):
            return "ok", known  # it answered a moment ago, and nothing failed since: slow now, not offline
        return STATUS_SLOW_WORDS, None


async def _thread_stage(state: Any, stage: dict[str, float], bounded: list[str], name: str, read: Any,
                        known: Any) -> Any:
    """``read()`` in a worker thread, within STATUS_STAGE_WAIT once there is a ``known`` answer to fall back on (the
    first answer waits for it). A read that outlives the wait goes on, and its answer is the next one's."""
    task = _shared(state, f"_status_{name}", lambda: asyncio.to_thread(read))
    try:
        return await _timed(stage, f"{name}_ms", task, None if known is None else STATUS_STAGE_WAIT)
    except asyncio.TimeoutError:
        bounded.append(name)
        return known


async def _active_stage(state: Any, stage: dict[str, float], bounded: list[str], username: str) -> int | None:
    """``torrents.active_count`` for the asker within STATUS_QBIT_WAIT; None when qBittorrent failed a moment ago
    (``_status_held``: nothing is asked), fails, or is slow."""
    from app.routers.torrents import active_count

    held = getattr(state, "_status_held", None)
    if held is not None and time.monotonic() < held[0]:
        return None
    started = time.monotonic()
    try:
        return await asyncio.wait_for(active_count(state, username), STATUS_QBIT_WAIT)  # its qBittorrent read is shared
    except QbitError:
        return None
    except asyncio.TimeoutError:
        bounded.append("active")
        return None
    finally:
        stage["active_ms"] = round((time.monotonic() - started) * 1000, 1)


def _media_count(state: Any) -> int:
    with state.db.connect() as conn:
        count = int(conn.execute("SELECT COUNT(*) FROM media").fetchone()[0])
    state._status_items = count
    return count


# The desk's review of #357: a member's free space moves in 10 GiB steps, so a download someone else is running can't be
# watched filling the disk every 30 s (STORAGE_TTL); the administrator sees the bytes. SECURITY.md, day 30.
COARSE_BYTES = 10 * 1024**3


def _coarse(v: VolumeUsage) -> VolumeUsage:
    free = v.free_bytes // COARSE_BYTES * COARSE_BYTES
    return v.model_copy(update={"free_bytes": free, "used_bytes": max(0, v.total_bytes - free)})


@router.get("/api/system/status", response_model=SystemStatus)
async def system_status(request: Request, state: StateDep, session: SessionDep) -> SystemStatus:
    s = state.settings
    started, stage, bounded = time.monotonic(), dict[str, float](), list[str]()
    known_volumes = getattr(state, "_volume_usage", None)
    (qbit, qbit_version), volumes, items, active = await asyncio.gather(
        _qbit_stage(state, stage, bounded),
        _thread_stage(state, stage, bounded, "disk", lambda: volume_usage(state),
                      None if known_volumes is None else list(known_volumes[1])),
        _thread_stage(state, stage, bounded, "count", lambda: _media_count(state),
                      getattr(state, "_status_items", None)),
        _active_stage(state, stage, bounded, session.username),
    )
    total = (time.monotonic() - started) * 1000
    if total > STATUS_SLOW_MS or bounded:
        log.warning("slow system status", extra={**stage, "total_ms": round(total, 1), "bounded": bounded})
    checked, failing = source_health(state)
    admin = bool(state.auth.is_admin(session.username))
    keys = connectors.keys_note(state) if admin else None
    # #401 re-review S-A: the library note and Forget's offer read the marked roots from SQLite while a big hold
    # lasts, so they're built in a worker thread, never on the event loop
    note, offer = await asyncio.to_thread(lambda: (state.indexer.note(), _forget_offer(state, admin)))
    vpn_off = qbit != "ok" and grab.downloads_known(state) == "vpn"  # the last reading, never an ask: PT-85's hold
    answer = SystemStatus(
        version=__version__,
        qbittorrent=qbit,
        qbittorrent_version=qbit_version,
        storage=[v if admin else _coarse(v) for v in volumes if v is not None],
        min_free_bytes=s.min_free_bytes,
        # day 31: the database's disk nearly full and (the administrator's) a dead key join the downloads disk's note
        # (app/healthnotes.py), so Settings shows all of them on its one storage line (app.js reads storage_note only)
        storage_note=healthnotes.joined(diskguard.service(state).note(admin=admin),
                                        healthnotes.data_note(volumes, s, admin=admin), keys,
                                        sourcehealth.note(state) if admin else None),
        keys_note=keys,
        # day 32, round 2: the header said "Downloads are offline" on an install with no VPN (vpn_off: app.js shows
        # these words in place of the download client's own)
        downloads_stopped=grab.VPN_OFF if vpn_off else diskguard.service(state).stopped(admin=admin),
        vpn_off=vpn_off,
        no_vpn=vpn_off and await grab.never_set_up(state),
        log_file_off=log_file_note() if admin and s.log_to_file else None,
        index=IndexStatus(running=state.indexer.running, last_run=state.indexer.last_run, items=items,
                          note=note, **offer),
        sources=SourceHealth(checked=checked, failing=failing),
        legal_notice=LEGAL_NOTICE,
        release=page_release(request.app),
        downloading=active,
    )
    if playeronly.asked():  # nothing it can't act on: no download client, sources or keys (app/playeronly.py)
        return answer.model_copy(update={
            "qbittorrent": "ok", "qbittorrent_version": None, "storage": [], "storage_note": None, "keys_note": None,
            "downloads_stopped": None, "vpn_off": False, "no_vpn": True, "downloading": None,
            "sources": SourceHealth(checked=checked, failing=[]), "legal_notice": PLAYER_NOTICE})
    return answer


# Day 39 (docs/OPERATIONS.md "Report a problem"): Settings -> About -> Report a problem copies this, with the
# browser's own details, and opens a new issue with it filled in. Only facts about the install and kinds of errors:
# never a name, title, path, address, hash, key or log message, so the administrator can paste it in public.
_BOOTED = time.time()


def _in_container() -> bool:
    return os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv")


@router.get("/api/system/report")
async def problem_report(request: Request, state: StateDep, _: AdminDep) -> dict[str, Any]:
    s = state.settings
    checked, failing = source_health(state)
    downloads = grab.downloads_known(state)
    return {
        "version": __version__,
        "release": page_release(request.app),
        "python": platform.python_version(),
        "os": platform.system(),
        "arch": platform.machine(),
        "container": _in_container(),
        "uptime_hours": round((time.time() - _BOOTED) / 3600, 1),
        "downloads": downloads if downloads in {"ok", "vpn", "down"} else "other",
        "sources_checked": checked,
        "sources_failing": len(failing),
        "media_folders": len(s.media_dirs),
        "log_file": "off" if not s.log_to_file else (log_file_note() or "ok"),
        "recent_errors": error_tally.recent(),
        "issues_url": s.issues_url or None,
    }
