"""Health, readiness, status and legal notice."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app import __version__
from app.deps import SessionDep, StateDep
from app.qbit import QbitError
from app.storage import VolumeUsage, usage

router = APIRouter(tags=["system"])
log = logging.getLogger(__name__)

LEGAL_NOTICE = (
    "Clearstream is your private movie and TV hub. Movie descriptions, posters and trailers are "
    "provided by Cinemeta and their respective owners. Catalog listings do not imply that a title "
    "is available in your library or connected indexes. You are responsible for copyright permissions "
    "for files you download, stream or seed."
)


class IndexStatus(BaseModel):
    running: bool
    last_run: float | None
    items: int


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
    return {"notice": LEGAL_NOTICE}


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


def _media_count(state: Any) -> int:
    with state.db.connect() as conn:
        count = int(conn.execute("SELECT COUNT(*) FROM media").fetchone()[0])
    state._status_items = count
    return count


@router.get("/api/system/status", response_model=SystemStatus)
async def system_status(request: Request, state: StateDep, _: SessionDep) -> SystemStatus:
    s = state.settings
    started, stage, bounded = time.monotonic(), dict[str, float](), list[str]()
    known_volumes = getattr(state, "_volume_usage", None)
    (qbit, qbit_version), volumes, items = await asyncio.gather(
        _qbit_stage(state, stage, bounded),
        _thread_stage(state, stage, bounded, "disk", lambda: volume_usage(state),
                      None if known_volumes is None else list(known_volumes[1])),
        _thread_stage(state, stage, bounded, "count", lambda: _media_count(state),
                      getattr(state, "_status_items", None)),
    )
    total = (time.monotonic() - started) * 1000
    if total > STATUS_SLOW_MS or bounded:
        log.warning("slow system status", extra={**stage, "total_ms": round(total, 1), "bounded": bounded})
    checked, failing = source_health(state)
    return SystemStatus(
        version=__version__,
        qbittorrent=qbit,
        qbittorrent_version=qbit_version,
        storage=[v for v in volumes if v is not None],
        min_free_bytes=s.min_free_bytes,
        index=IndexStatus(running=state.indexer.running, last_run=state.indexer.last_run, items=items),
        sources=SourceHealth(checked=checked, failing=failing),
        legal_notice=LEGAL_NOTICE,
        release=page_release(request.app),
    )
