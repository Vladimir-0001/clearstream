"""FastAPI application factory."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import functools
import logging
import mimetypes
import weakref
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute, request_response
from starlette.exceptions import HTTPException
from starlette.routing import BaseRoute

from app import (
    __version__,
    artsource,
    arttint,
    caretaker,
    cinema,
    demo,
    diskguard,
    episodeindex,
    fakes,
    ffjail,
    follow,
    freefilms,
    gpu,
    grab,
    greedy,
    health,
    healthnotes,
    intro,
    jobs,
    playeronly,
    ratings,
    readyahead,
    saves,
    smartget,
    sourcehealth,
    subfinder,
    subsync,
    subtitle_recheck,
    transcode,
    trickplay,
    vod,
    warmup,
    watch,
)
from app.assets import Assets, FreshFiles, Shell, ShellWorker
from app.config import Settings, get_settings
from app.db import Database
from app.deps import AppState
from app.engine import DeadlineEngine, EngineRouter
from app.entertainment import EntertainmentCatalog, TitleNotFound
from app.indexer import MediaIndexer
from app.logging_setup import configure_logging, flush_logging, request_id_var
from app.middleware import (
    AccountGuard,
    AppGZipMiddleware,
    BodyLimitMiddleware,
    RateLimitMiddleware,
    RequestContextMiddleware,
    SiteGuardMiddleware,
    build_csp,
)
from app.providers import ProviderError, build_registry
from app.providers.catalog import CatalogProvider
from app.public_domain import PublicDomainList
from app.qbit import ACCOUNT as QBIT_ACCOUNT
from app.qbit import QbitAuthError, QbitClient, QbitRequestError, QbitUnavailable
from app.ratelimit import RateLimiter
from app.routers import access as access_routes
from app.routers import (
    admin,
    auth,
    drives,
    entertainment,
    firstrun,
    free,
    library,
    media,
    playback,
    search,
    system,
    torrents,
)
from app.routers import caretaker as caretaker_routes
from app.routers import follow as follow_routes
from app.routers import health as health_routes
from app.routers import hosthealth as hosthealth_routes
from app.routers import intro as intro_routes
from app.routers import readyahead as readyahead_routes
from app.routers import screens as screens_routes
from app.routers import smartget as smartget_routes
from app.routers import titles as title_routes
from app.security import AuthService, track_threads
from app.watch import ReleaseFinder

STATIC_DIR = Path(__file__).parent / "static"
# The LG/Samsung TV app (apps/tv-web): served from this origin so the session cookie, CSRF header and HLS tokens
# work as in the web app; the packaged launcher on the TV only opens SERVER/tv/.
TV_DIR = Path(__file__).parent.parent / "apps" / "tv-web" / "www"
# Slim images lack a MIME table; serve the bundled web font with its proper type.
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("application/manifest+json", ".webmanifest")  # day 17: the Home Screen app's manifest
log = logging.getLogger("clearstream")


def build_state(
    settings: Settings,
    *,
    qbit_transport: httpx.AsyncBaseTransport | None = None,
    http_transport: httpx.AsyncBaseTransport | None = None,
    engine_transport: httpx.AsyncBaseTransport | None = None,
) -> AppState:
    db = Database(settings.db_path)
    if settings.demo and settings.demo_seed_dir is not None:  # (Settings refuses the demo without its seed)
        # Day 39 (app/demo.py, docs/APP-STORE-DEMO.md): the demo's outbound requests are answered from its seed or
        # refused, and its torrent client is an empty one; whatever transports a caller passed are not used.
        http_transport = demo.SeedTransport(demo.Seed.load(settings.demo_seed_dir))
        qbit_transport = demo.EmptyQbitTransport()
    # Beta's public-domain downloader (docs/BETA-DOWNLOADS.md): qBittorrent takes only the list's info-hashes
    public_domain = PublicDomainList.load(settings.public_domain_list) if settings.public_domain_list else None
    if public_domain is not None and (bad := public_domain.verify_files()):
        # fail closed: a bundled .torrent that is not its pinned hash is what Get & play would add
        raise RuntimeError("CLEARSTREAM_PUBLIC_DOMAIN_LIST: " + "; ".join(bad))
    qbit = QbitClient(
        settings.qbit_url,
        settings.qbit_username,
        settings.qbit_password.get_secret_value(),
        timeout=settings.qbit_timeout_seconds,
        transport=qbit_transport,
        readonly=settings.qbit_readonly,
        readonly_accounts=settings.qbit_readonly_accounts,
        allowed_hashes=public_domain.hashes if public_domain else None,
        pinned_torrent=public_domain.torrent_bytes if public_domain else None,
    )
    # Day 27 (app/greedy.py): copies warmed before the press are in no answer, the flag on or off (one turned off after
    # it was on leaves its warms until start-up's sweep; beta reads production's qBittorrent and never sees them).
    qbit.hidden_tag = greedy.TAG
    # CLEARSTREAM_DEADLINE_ENGINE (docs/TORRENT-ENGINES.md): off, state.qbit is qBittorrent's client as before.
    torrents_engine: QbitClient | EngineRouter = qbit
    if settings.deadline_engine and not settings.deadline_engine_token.get_secret_value():
        # Merge desk item 4: on with no token, every engine call is refused; qBittorrent alone, said once here.
        log.error("CLEARSTREAM_DEADLINE_ENGINE is on without a token (CLEARSTREAM_DEADLINE_ENGINE_TOKEN_FILE); "
                  "Get & play uses qBittorrent alone")
    elif settings.deadline_engine and public_domain:
        log.error("CLEARSTREAM_PUBLIC_DOMAIN_LIST is on with the deadline engine; the engine is not held to the list, "
                  "so Get & play uses qBittorrent alone")
    elif settings.deadline_engine:
        torrents_engine = EngineRouter(qbit, DeadlineEngine(
            settings.deadline_engine_token.get_secret_value(),
            socket=settings.deadline_engine_socket,
            timeout=settings.qbit_timeout_seconds,
            transport=engine_transport,
            readonly=settings.qbit_readonly,
            readonly_accounts=settings.qbit_readonly_accounts,
        ))
    http = httpx.AsyncClient(
        transport=http_transport,
        timeout=settings.provider_timeout_seconds,
        headers={"User-Agent": f"ClearstreamNAS/{__version__} (+self-hosted; authorized sources only)"},
    )
    registry = build_registry(settings, http, public_domain)
    catalog = EntertainmentCatalog(http, db)
    catalog.lists_may_be_empty = settings.demo
    state = AppState(
        settings=settings,
        db=db,
        auth=AuthService(settings, db),
        qbit=torrents_engine,
        http=http,
        registry=registry,
        entertainment=catalog,
        releases=ReleaseFinder(registry, catalog),
        indexer=MediaIndexer(db, settings.media_roots),
        limiter=RateLimiter(),
    )
    if isinstance(torrents_engine, EngineRouter):
        # Round 3 (TORRENT-ENGINES.md): the router follows the app's own ownership rules for what it does on its own.
        torrents_engine.claimed = functools.partial(torrents.claimed_since, state)
        torrents_engine.journal = settings.data_dir / "engine-pending"  # round 4: Play adds kept for a restart
        torrents_engine.shares_files = lambda row, others, files: torrents.shares_files(state, row, others,
                                                                                         library=True, files=files)
    return state


# The routes that start a download someone asked for (Get & play, the chooser, Downloads' magnet and file).
ADDS = frozenset({"/api/torrents/magnet", "/api/torrents/file", "/api/torrents/from-result"})


def _error(request: Request, status_code: int, detail: object, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(
        {"detail": detail, "request_id": getattr(request.state, "request_id", request_id_var.get())},
        status_code=status_code,
        headers=headers,
    )


async def _recover_engine(state: AppState) -> None:
    """Round 4 (TORRENT-ENGINES.md): the opening engine router's safety state, rebuilt at start-up (round 5: asked
    again while qBittorrent doesn't answer, ``recover_soon``). Never stops the app: an error is logged, and the router
    runs on as it did before round 4."""
    from app import engine

    try:
        await engine.recover_soon(state)
    except Exception:  # start-up goes on; the router's own rules still hold for what happens next
        log.exception("opening engine recovery failed")


def disk_wanted(state: AppState) -> bool:
    """Whether someone needs the library disk now, so the indexer's fingerprints wait (``MediaIndexer.take_prints``):
    playing or converting (``health.busy``), a film starting, or a download being opened or watched."""
    return (vod.starting("") or readyahead.service(state)._playback_active()
            or health.busy(state) is not None)


def marker_listed(state: AppState, loop: asyncio.AbstractEventLoop, path: Path) -> bool | None:
    """#401 N1 (revised, lead decision; indexer.py ``_not_a_download``): whether qBittorrent lists ``path``, the
    downloads folder's marker, as one of a torrent's files. A single-file torrent's ``content_path`` is its file; a
    torrent laid out without a folder of its own has the save path as ``content_path``, and its file list says. Called
    from the scan's worker thread; None when qBittorrent can't be asked (or from the event loop itself)."""
    with contextlib.suppress(RuntimeError):
        asyncio.get_running_loop()
        return None  # on the loop: blocking here would deadlock it

    async def ask() -> bool:
        qbit = getattr(state.qbit, "qbittorrent", state.qbit)
        save, root = state.settings.qbit_save_path.rstrip("/"), str(path.parent).rstrip("/")

        def here(p: str) -> str:  # qBittorrent's path as the app sees it
            p = p.rstrip("/")
            return root + p[len(save):] if p == save or p.startswith(save + "/") else p
        for t in await qbit.torrents():
            content = here(str(t.get("content_path") or ""))
            if content == str(path):
                return True
            if content == root and t.get("hash") and any(
                    str(f.get("name") or "") == path.name for f in await qbit.files(str(t["hash"]))):
                return True
        return False
    try:
        return asyncio.run_coroutine_threadsafe(ask(), loop).result(timeout=20)
    except Exception:  # noqa: BLE001 - qBittorrent away, slow or refusing: it can't be asked this scan
        return None


_API_ROUTERS = (
    system.router,
    auth.router,
    admin.router,
    access_routes.router,
    firstrun.router,
    drives.router,
    entertainment.router,
    playback.router,
    search.router,
    torrents.router,
    readyahead_routes.router,
    follow_routes.router,
    smartget_routes.router,
    health_routes.router,
    caretaker_routes.router,
    title_routes.router,
    hosthealth_routes.router,  # day 30: Settings → Health
    media.router,
    intro_routes.router,
    library.router,
    free.router,  # day 32: free films (404 unless CLEARSTREAM_FREE_FILMS)
    screens_routes.router,  # Static Play on: hand playback between a member's open screens (docs/SCREENS-API.md)
)


def _router_sig() -> tuple[tuple[int, tuple[int, ...]], ...]:
    return tuple((id(r), tuple(id(rt) for rt in r.routes)) for r in _API_ROUTERS)


def _compile_api_routes() -> tuple[tuple[tuple[int, tuple[int, ...]], ...], tuple[BaseRoute, ...]]:
    """Pre-compile the static FastAPI routers once at import time (CI Turbo Slice 1).

    ``FastAPI.include_router`` re-runs ``get_dependant`` and Pydantic ``TypeAdapter`` construction
    for all ~160 routes (~760 ms on Jetson arm64) on every ``create_app()`` call. Pre-compiling once
    into an immutable constant tuple and shallow-cloning each route per app (rebinding
    ``dependency_overrides_provider`` and its request handler) cuts ``create_app()`` by ~50x while
    keeping 100% per-app isolation (zero shared mutable app/state references).
    """
    seed = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    for router in _API_ROUTERS:
        seed.include_router(router)
    routes = tuple(seed.router.routes)
    for rt in routes:
        if isinstance(rt, APIRoute):
            rt.dependency_overrides_provider = None
    return _router_sig(), routes


_COMPILED_SIG, _COMPILED_ROUTES = _compile_api_routes()
# Pre-build immutable static assets (SHA-256 versions + brotli/gzip variants) once per process when STATIC_DIR is
# unchanged; saves ~90 ms/app on Jetson without sharing any mutable request/account state.
_COMPILED_STATIC_DIR = STATIC_DIR
_COMPILED_ASSETS = Assets(STATIC_DIR)


def _pages(assets: Assets) -> Callable[[bool, bool], tuple[Shell, ShellWorker]]:
    """The page and its worker for each kind of visitor (app/playeronly.py): everybody's at start, the store app's and
    the demo's when first asked for."""
    html, worker = (STATIC_DIR / "index.html").read_text(), (STATIC_DIR / "sw.js").read_text()

    @functools.cache
    def pages(player_only: bool, demo: bool) -> tuple[Shell, ShellWorker]:
        shell = Shell(assets.version_urls(playeronly.page(html, player_only, demo)))
        return shell, ShellWorker(worker, shell, assets, playeronly.MODULES if player_only else frozenset())

    pages(False, False)
    return pages


_COMPILED_PAGES = _pages(_COMPILED_ASSETS)


def create_app(
    settings: Settings | None = None,
    state: AppState | None = None,
    *,
    start_background: bool = True,
    warm_catalog: bool = False,  # tests: only Browse's startup warm-up of the background tasks
) -> FastAPI:
    settings = settings or (state.settings if state else get_settings())
    configure_logging(settings.log_level, settings.log_json, log_file=settings.log_file_path,
                      file_max_bytes=settings.log_file_mb * 1024 * 1024, file_backups=settings.log_file_count,
                      file_keep_days=settings.log_file_days)
    app_state = state or build_state(settings)
    subfinder.configure(settings.data_dir)  # day 28: the writable folder found subtitles are kept in
    gpu.configure(settings.data_dir)  # persist CUDA_CACHE_PATH in data_dir across container recreates
    ffjail.export_policy(settings)  # these Settings' folders, not get_settings()'s (docs/SECURITY.md "ffmpeg jail")
    # Day-22 review (SHOULD-1): every full list qBittorrent answers is the last one a stall decides by (PT-75).
    app_state.qbit.on_torrents = functools.partial(media.remember_coming, weakref.proxy(app_state))  # no cycle

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        track_threads(asyncio.get_running_loop())  # day 41 round 6: a request's to_thread work counts as the request
        subsync.closing.clear()  # bug #3: soundtrack reads may start (``close`` below stops them)
        log.info(ffjail.status())
        for d in (settings.config_dir, settings.data_dir):
            d.mkdir(parents=True, exist_ok=True)
        app_state.db.initialize(owner=app_state.settings.admin_username)
        app_state.indexer.marker_listed = functools.partial(marker_listed, app_state, asyncio.get_running_loop())
        app_state.indexer.disk_wanted = functools.partial(disk_wanted, app_state)
        app_state.auth.ensure_bootstrap_token()
        app_state.auth.sync_admin_credential()  # a changed admin password signs the admin out everywhere
        app_state.auth.record_host_cookie_switch()  # day 10, PT-30: the __Host- switch is this deploy, if not marked
        transcode.clear_hls_cache(settings.hls_cache_dir)
        playback.replay_saves(app_state)  # day 23: resume points answered before a restart but not written then
        # Day 29: Settings → Connectors (seeded from the *_FILE secrets on its first start) and the artwork picks it
        # feeds the catalog (docs/CATALOG.md "Day 29: artwork connectors").
        await asyncio.to_thread(artsource.of, app_state)
        await asyncio.to_thread(arttint.of, app_state)  # day 34: every Title carries its poster's glow colours
        await asyncio.to_thread(ratings.of, app_state)  # day 36: every Title carries its age rating (docs/PARENTAL.md)
        # Day 31: the household's Get & play preferences to the copy ranking (Settings → Library caretaker)
        caretaker.apply(await asyncio.to_thread(caretaker.config, app_state.db), settings.household_language)
        # Day 32 (docs/SOURCES.md): a public-domain source the administrator turned off (#407 N1: off the event loop)
        await asyncio.to_thread(grab.apply_off, app_state)
        if settings.free_films:  # day 32: half files of a fetch a stop interrupted (docs/FREE-FILMS.md)
            await asyncio.to_thread(freefilms.sweep, settings)
        subsync.ONSET = settings.subtitle_onset_fit  # day 41 off switch (docs/PLAY-NOW.md)
        cinema.attach(app_state, settings.cinema_only)  # docs/GET-AND-PLAY.md "Still only in cinemas"
        monitor = subtitle_recheck.attach(
            health.service(app_state), warm=settings.warmup_enabled and settings.qbit_automation)
        tasks: list[asyncio.Task[None]] = []
        monitor.intros = None
        if start_background and settings.skip_intro and monitor.captions:
            monitor.intros = intro.Service(app_state)
            tasks.append(asyncio.create_task(monitor.intros.run()))
        if start_background and settings.episode_search and not settings.demo:
            # Cold search (docs/COLD-SEARCH.md): reads its file, then builds in the background; never awaited here. Not
            # on the demo: its seed answers Cinemeta, ~1,200 misses a build.
            tasks.append(episodeindex.start(app_state))
        if start_background or warm_catalog:
            # Browse's first page of films and shows, after startup (docs/CATALOG.md "Round 5"): never awaited here.
            tasks.append(asyncio.create_task(app_state.entertainment.warm()))
        if start_background:
            tasks.append(asyncio.create_task(grab.probe_local(app_state)))  # day 32: a local index that isn't there
            tasks.append(asyncio.create_task(grab.read_at_start(app_state)))  # #407: marks vpn_seen early
            if settings.films_drive:  # chosen on the set-up page, after qBittorrent's settings were first written
                tasks.append(asyncio.create_task(drives.save_on_the_drive(app_state)))
            tasks.append(
                asyncio.create_task(
                    app_state.indexer.run_forever(settings.index_interval_seconds, settings.index_on_startup)
                )
            )
            if settings.qbit_automation:
                tasks.append(asyncio.create_task(readyahead.service(app_state).run_forever()))
                tasks.append(asyncio.create_task(follow.service(app_state).run_forever()))
                tasks.append(asyncio.create_task(smartget.service(app_state).run_forever()))  # day 32
                tasks.append(asyncio.create_task(watch.keep_sweeper(app_state)))  # copies Play kept on close
                tasks.append(asyncio.create_task(fakes.run_forever(app_state)))  # P0 #167: unfinished fakes
                tasks.append(asyncio.create_task(diskguard.service(app_state).run_forever()))  # day 31: disk floor
                # Day 31: the notes up now, for the host helper's phone alerts (health-notes.json; app/healthnotes.py)
                tasks.append(asyncio.create_task(healthnotes.run_forever(app_state)))
                # Day 34: Rackett's per-source health every 5 min, for Connections and the source_failing note
                tasks.append(asyncio.create_task(sourcehealth.run_forever(app_state)))
                tasks.append(asyncio.create_task(torrents.rewatch_metadata(app_state)))  # day 19: PT-60's guards again
                # Day 27: warms left from before go at start-up whatever the flag; then, flag on, the layer's rounds
                tasks.append(asyncio.create_task(greedy.service(app_state)))
                # Day 31: fixes and tidies the library in its quiet hours (docs/LIBRARY-CARETAKER.md)
                tasks.append(asyncio.create_task(caretaker.service(app_state).run_forever()))
                if isinstance(app_state.qbit, EngineRouter):  # round 4: what the router knew before the restart
                    tasks.append(asyncio.create_task(_recover_engine(app_state)))
            else:  # beta: these change qBittorrent on their own (docs/OPERATIONS.md "Release channels")
                log.info("qbittorrent automation off: ready-ahead, follow, kept-copy sweep and guard restarts not run")
            if settings.warmup_enabled:
                tasks.append(asyncio.create_task(warmup.run_forever(app_state)))
            tasks.append(asyncio.create_task(artsource.run_forever(app_state)))  # day 29: while a connector is on
            tasks.append(asyncio.create_task(arttint.run_forever(app_state)))  # day 34: the card glow's colours
            app_state.indexer.listeners.append(monitor.poke)
            tasks.append(asyncio.create_task(monitor.run_forever()))
            if settings.trickplay_enabled:
                tasks.append(asyncio.create_task(trickplay.service(app_state).run_forever()))
        if settings.demo:  # day 39: every seeded picture made once, so the reviewer's first view is a hit
            demo.prewarm(app_state)
            tasks.append(asyncio.create_task(demo.end_visitors_forever(app_state)))
        log.info("clearstream started", extra={"version": __version__, "providers": app_state.registry.enabled})
        try:
            yield
        finally:
            subsync.close()  # bug #3: a paused soundtrack read is killed, never left stopped behind the app
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await jobs.close_fit()  # bug #3: the subtitle fit's own thread ends (its read was stopped above)
            await transcode.stop_all_hls()
            await vod.stop_all()
            await media.drain_background()  # day 27 review n1: a player's resume ends before qBittorrent closes
            await watch.drain_background()  # day 27 speed review m2: first/last-piece raises and force-start calls
            gate = getattr(app_state, "_partial_gate", None)
            if gate is not None:
                await gate.close()
            await app_state.qbit.aclose()
            await library.drain_lookups()  # the desk's review: no lookup meets the closed client and stores a miss
            for provider in list(app_state.registry.providers.values()):
                if isinstance(provider, CatalogProvider):
                    await provider.close()  # day 34 (#480 review): drain late typed-search tasks before http closes
            await app_state.entertainment.aclose()
            await app_state.http.aclose()
            # Day-22 review (NIT-4): resume points still waiting for the disk are written before the pool closes.
            writer = getattr(app_state, "_saves", None)  # (only a server that saved has one)
            if writer is not None:
                await asyncio.to_thread(writer.flush, saves.EXIT_FLUSH)
            app_state.db.close()  # last: the steps above may still write
            flush_logging()

    app = FastAPI(
        title="Static",
        version=__version__,
        description="Lawful torrent discovery, qBittorrent download management and media streaming.",
        lifespan=lifespan,
        # No public schema or API explorer (audit 2026-11-17: /openapi.json listed every route to anyone).
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
    )
    app.state.cs = app_state
    # Day 38 (docs/ARTWORK.md "Day 38"): the catalog image hosts are not in img-src; every catalog picture
    # comes through /api/entertainment/art, so a page that slipped a raw URL shows its placeholder, never contacts them.
    app.state.csp = build_csp(app_state.registry.image_hosts)

    # Order matters: the last added middleware is outermost, so request IDs wrap rate limiting, and an
    # oversized body is refused before any route reads it.
    # Day 41 round 5: innermost, so it sees each answer as the route made it (``AccountGuard``)
    app.add_middleware(AccountGuard)
    if settings.skip_intro:
        app.add_middleware(intro.YieldOnSeek)
    app.add_middleware(AppGZipMiddleware, minimum_size=1000)
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(RateLimitMiddleware)
    # PT-20/PT-22 (day 8): outside the rate limiter, so another site's refused requests spend no account's budget.
    app.add_middleware(SiteGuardMiddleware)
    if settings.demo:  # day 39 (app/demo.py): outside the rate limiter and the routes, inside the request id
        app.add_middleware(demo.DemoGuard)
    app.add_middleware(playeronly.PlayerOnlyGuard, demo=settings.demo)  # day 48: the App Store app, on every server
    app.add_middleware(RequestContextMiddleware)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        if exc.status_code == 503:  # day 26: which refusal, for the access line (middleware.refusal)
            request.state.refusal = type(exc.__cause__ or exc).__name__
        return _error(request, exc.status_code, exc.detail, dict(exc.headers or {}))

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [{"loc": e.get("loc"), "msg": e.get("msg")} for e in exc.errors()]
        return _error(request, 422, errors)

    @app.exception_handler(QbitUnavailable)
    async def qbit_unavailable(request: Request, exc: QbitUnavailable) -> JSONResponse:
        log.warning("qbittorrent unavailable", extra={"error": str(exc)})
        request.state.refusal = type(exc).__name__
        if request.method == "POST" and request.url.path in ADDS and await grab.refused(request.app.state.cs) == "vpn":
            # Day 32 (docs/SOURCES.md): a download someone asked for while there is no VPN at all, said so as a 4xx the
            # page shows (app.js friendlyError hides a 5xx's). #407 B1: only then; a client that is merely down (a
            # restart, a reconnect) keeps the 503, so Get & play tries the next copy and offers Try again.
            # #407 N6: a member can't open Connectors, so a member hears who to ask.
            account = QBIT_ACCOUNT.get()
            admin = bool(account) and request.app.state.cs.auth.is_admin(account)
            return _error(request, 424, grab.VPN_WORDS if admin else grab.VPN_MEMBER)
        if playeronly.asked():
            return _error(request, 503, playeronly.NOT_READY)
        return _error(request, 503, "qBittorrent is unavailable. Check that the container is running.")

    @app.exception_handler(QbitAuthError)
    async def qbit_auth(request: Request, exc: QbitAuthError) -> JSONResponse:
        log.error("qbittorrent auth failed", extra={"error": str(exc)})
        if playeronly.asked():
            return _error(request, 503, playeronly.NOT_READY)
        return _error(request, 502, "qBittorrent rejected Static's credentials. Check QBIT settings.")

    @app.exception_handler(QbitRequestError)
    async def qbit_request(request: Request, exc: QbitRequestError) -> JSONResponse:
        return _error(request, 422, str(exc))

    @app.exception_handler(ProviderError)
    async def provider_error(request: Request, exc: ProviderError) -> JSONResponse:
        return _error(request, 502, str(exc))

    @app.exception_handler(TitleNotFound)
    async def title_not_found(request: Request, exc: TitleNotFound) -> JSONResponse:
        return _error(request, 404, str(exc))

    @app.exception_handler(OverflowError)
    async def number_out_of_range(request: Request, exc: OverflowError) -> JSONResponse:
        # Day 31 (the fuzzer, docs/FUZZING.md): a path's number past 64 bits (/api/media/99999999999999999999/hls,
        # a device's or a download's id) overflowed SQLite's INTEGER: a 500 and a traceback on every route that
        # takes one, for any signed-in account. No row has such an id: the request's own mistake, one quiet line.
        # Only SQLite's own overflow (the merge desk's review): any other OverflowError (int(inf) from a probe, a
        # date past its range) is the server's bug and stays a 500 that someone sees.
        if "SQLite INTEGER" not in str(exc):
            raise exc
        log.info("number out of range in a request", extra={"path": request.url.path[:200]})
        return _error(request, 422, "A number in this request is out of range.")

    if _router_sig() == _COMPILED_SIG:
        for rt in _COMPILED_ROUTES:
            clone = copy.copy(rt)
            if isinstance(clone, APIRoute):
                clone.dependency_overrides_provider = app
                clone.app = request_response(clone.get_route_handler())
            app.router.routes.append(clone)
    else:
        for router in _API_ROUTERS:
            app.include_router(router)

    if STATIC_DIR == _COMPILED_STATIC_DIR:
        assets, pages = _COMPILED_ASSETS, _COMPILED_PAGES
    else:
        assets = Assets(STATIC_DIR)
        pages = _pages(assets)
    app.mount("/static", assets, name="static")

    if TV_DIR.is_dir():
        app.mount("/tv", FreshFiles(directory=TV_DIR, html=True), name="tv")

    @app.get("/", include_in_schema=False)
    async def index(request: Request) -> Response:
        # Pre-compressed once, with an ETag: a revisit gets a 304 instead of the 39 KB shell.
        return pages(playeronly.asked(), settings.demo)[0].response(request.scope)

    @app.get("/sw.js", include_in_schema=False)
    async def shell_worker(request: Request) -> Response:
        # Day 17: the app-shell service worker, at the root so its scope covers "/" (app/static/sw.js).
        return pages(playeronly.asked(), settings.demo)[1].response(request.scope)

    return app


def app_factory() -> FastAPI:
    """Entry point for ``uvicorn --factory app.main:app_factory``."""
    return create_app()
