"""Search across enabled authorized providers."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Callable
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, SecretStr

from app import family, grab, sourcehealth
from app.attribution import record
from app.deps import AdminCsrfDep, AdminDep, SessionDep, StateDep
from app.providers import ProviderError, ProviderInfo, SearchPage, SearchResult
from app.providers.catalog import (
    ASKING,
    LOCAL_INDEX_ID,
    CatalogConfig,
    CatalogProvider,
    LocalIndexProvider,
    _info_hash,
)
from app.stepup import RecentAuthDep, require_recent_auth

router = APIRouter(prefix="/api", tags=["search"])
log = logging.getLogger(__name__)


class ProviderFailure(BaseModel):
    provider: str
    message: str


class SearchResponse(BaseModel):
    query: str
    results: list[SearchResult]
    total: int
    page: int
    page_size: int
    has_more: bool
    errors: list[ProviderFailure]
    # docs/LOCAL-INDEX.md: True when the answer came from the local index alone and the public sources can still
    # add more (ask again with ``scope=public``); ``scope`` says which sources this answer covers.
    more: bool = False
    scope: Literal["all", "local", "public"] = "all"


class SourceStatus(BaseModel):
    providers: list[ProviderInfo]
    allowlist: list[str]
    loaded: list[str]
    not_allowlisted: list[str]
    rejected: list[dict[str, str]]


@router.get("/providers", response_model=list[ProviderInfo])
def list_providers(state: StateDep, _: SessionDep) -> list[ProviderInfo]:
    return state.registry.describe()


@router.get("/sources/status", response_model=SourceStatus)
def source_status(state: StateDep, _: AdminDep) -> SourceStatus:
    """Admin view: which sources loaded, which were skipped (not allowlisted) or rejected, and why."""
    report = state.registry.report
    return SourceStatus(
        providers=state.registry.describe(),
        allowlist=state.settings.providers_enabled,
        loaded=report.loaded,
        not_allowlisted=report.not_allowlisted,
        rejected=report.rejected,
    )


@router.get("/search", response_model=SearchResponse)
async def search(
    state: StateDep,
    session: AdminDep,
    q: str = Query("", max_length=200),
    provider: str = Query("all", max_length=64),
    media_type: Literal["video", "audio", "text", "software", "image"] | None = None,
    page: int = Query(1, ge=1, le=500),
    page_size: int = Query(24, ge=1, le=60),
    scope: Literal["all", "local", "public"] = "all",
) -> SearchResponse:
    """The raw source search: Connections' "Search sources" and the version list's "Search manually", both the
    administrator's. Day 32 (docs/FAMILY-SAFE.md, lead decision): administrator only; a member gets 403. Members find
    copies through the version list and Get & play, which only offer verified matches of catalog titles."""
    # PT-88b: the local index's recent answers are this member's own (ASKING; this request's context, and the
    # local search it leaves running, only).
    ASKING.set(session.username)
    targets = _targets(state, provider)
    # docs/FAMILY-SAFE.md: adult results (and the local index's unclassified items in a search without a media type)
    # only for an administrator who turned "Show adult results" on.
    adult = await asyncio.to_thread(family.allowed, state, session.username)
    safe = _safe(adult)

    # Local index first (docs/LOCAL-INDEX.md): it answers alone when it answers within its budget with results; the
    # public sources are then a second request (scope=public). Slow, failing or empty: the public sources run too.
    local = next((p for p in targets if isinstance(p, LocalIndexProvider)), None)
    public = [p for p in targets if p is not local]
    if scope == "public":
        local = None
    elif scope == "local":
        public = []
    first: asyncio.Future[SearchPage] | None = None
    if local is not None:
        first = asyncio.ensure_future(local.search(q, media_type=media_type, page=page, page_size=page_size,
                                                   adult=adult))
        if public:
            await asyncio.wait({first}, timeout=0 if local.down() else local.budget)
        else:
            await asyncio.wait({first})
        answer = first.result() if first.done() and first.exception() is None else None
        if answer is not None and (answer.results or not public):
            return SearchResponse(
                query=q, results=safe(answer.results), total=answer.total, page=page, page_size=page_size,
                has_more=answer.page * answer.page_size < answer.total,
                errors=[ProviderFailure(provider=local.id, message=n) for n in answer.notes],
                more=bool(public), scope="local",
            )
    # The local index's mirror behind an aggregate is skipped unless the local index failed (or is down).
    index = local or next((p for p in state.registry.providers.values() if isinstance(p, LocalIndexProvider)), None)
    failed = first is not None and first.done() and first.exception() is not None
    # Still answering after its budget: it never holds the public answer up (review of #69: a slow or down local
    # index made typed search wait for it). Its mirror behind the aggregate is then asked too, so nothing is lost.
    pending = first if first is not None and not first.done() else None
    skip = index.mirrors if index is not None and not failed and not index.down() and pending is None else None
    # Split the page budget across providers so 'all' stays roughly page_size items.
    per = max(1, page_size // max(1, len(public)))

    async def ask(p: Any) -> SearchPage:
        if isinstance(p, CatalogProvider):
            return await p.search(q, media_type=media_type, page=page, page_size=per, skip=skip, adult=adult)
        return await p.search(q, media_type=media_type, page=page, page_size=per)

    targets = public
    outcomes: list[Any] = list(await asyncio.gather(*(ask(p) for p in targets), return_exceptions=True))
    if pending is not None and local is not None:
        # A last look: if it finished while the public sources answered, its results count. Otherwise it keeps
        # running in the background and fills its cache for the next search.
        await asyncio.wait({pending}, timeout=0)
        if pending.done():
            targets, outcomes = [*targets, local], [*outcomes, pending.exception() or pending.result()]
    elif failed and first is not None:
        targets, outcomes = [*targets, local], [*outcomes, first.exception()]
    results: list[SearchResult] = []
    errors: list[ProviderFailure] = []
    total = 0
    has_more = False
    for prov, outcome in zip(targets, outcomes, strict=True):
        if isinstance(outcome, SearchPage):
            results.extend(outcome.results)
            errors.extend(ProviderFailure(provider=prov.id, message=note) for note in outcome.notes)
            total += outcome.total
            has_more = has_more or outcome.page * outcome.page_size < outcome.total
        elif isinstance(outcome, ProviderError):
            errors.append(ProviderFailure(provider=prov.id, message=str(outcome)))
        elif isinstance(outcome, BaseException):
            log.exception("provider crashed", exc_info=outcome, extra={"provider": prov.id})
            errors.append(ProviderFailure(provider=prov.id, message="Unexpected provider error"))
    seen: set[str] = set()
    unique = []
    for result in safe(results):  # the same torrent from the local index and a public source is listed once
        key = _info_hash(result.magnet_url) or result.id
        if key not in seen:
            seen.add(key)
            unique.append(result)
    return SearchResponse(
        query=q, results=unique, total=total, page=page, page_size=page_size, has_more=has_more, errors=errors,
        scope=scope,
    )


def _targets(state: Any, provider: str) -> list[Any]:
    """The sources a typed search asks: every enabled one, or the one named."""
    if provider == "all":
        # Day 32: never a local index that never answered (``LocalIndexProvider.asleep``): it failed every search.
        targets = [p for pid in state.registry.enabled if (p := state.registry.get_enabled(pid))
                   and not (isinstance(p, LocalIndexProvider) and p.asleep())]
    else:
        single = state.registry.get_enabled(provider)
        if single is None:
            raise HTTPException(404, f"Provider '{provider}' is not enabled")
        targets = [single]
    if not targets:
        # Day 32: in words, and a 4xx so the page shows them (app.js friendlyError hides a 5xx's).
        raise HTTPException(409, grab.NO_SOURCE_WORDS)
    return targets


def _safe(adult: bool) -> Callable[[list[SearchResult]], list[SearchResult]]:
    def safe(found: list[SearchResult]) -> list[SearchResult]:
        """Every source's results without adult ones (the catalogs mark theirs; any other source by its name)."""
        if adult:
            return found
        kept = [r for r in found if not (r.adult or family.adult_name(r.title))]
        family.counted("typed search", len(found) - len(kept))
        return kept
    return safe


@router.get("/search/stream")
async def search_stream(
    state: StateDep,
    session: AdminDep,
    q: str = Query("", max_length=200),
    provider: str = Query("all", max_length=64),
    media_type: Literal["video", "audio", "text", "software", "image"] | None = None,
    page: int = Query(1, ge=1, le=500),
    page_size: int = Query(24, ge=1, le=60),
) -> StreamingResponse:
    """#163 (docs/SEARCH-AS-THEY-ANSWER.md): the same search as ``/api/search``, its rows sent as each source (each
    indexer behind an aggregate) answers, one JSON event per line, so the fastest source never waits for the slowest.
    ``/api/search`` stays the one-answer version for older pages and apps. Events: ``start`` (the sources asked),
    ``rows`` (one source's new rows, already without adult ones or repeats), ``note`` and ``failed`` (in words),
    ``answered`` (a source is finished) and ``done``. The page closing the request stops every query it started."""
    asking = session.username
    ASKING.set(asking)
    targets = _targets(state, provider)
    adult = await asyncio.to_thread(family.allowed, state, session.username)
    local = next((p for p in targets if isinstance(p, LocalIndexProvider)), None)
    public = [p for p in targets if p is not local]
    # The local index's mirror behind an aggregate is skipped while the local index itself is asked, and asked after
    # all when the local index fails or is still answering after its budget (docs/LOCAL-INDEX.md).
    mirrors = local.mirrors if local is not None and public and not local.down() else None
    per = max(1, page_size // max(1, len(public)))
    events = _search_events(q, media_type, page, page_size, per, adult, asking, local, public, mirrors)
    return StreamingResponse(events, media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


async def _search_events(
    q: str, media_type: str | None, page: int, page_size: int, per: int, adult: bool, asking: str,
    local: LocalIndexProvider | None, public: list[Any], mirrors: Callable[[Any], bool] | None,
) -> AsyncIterator[bytes]:
    ASKING.set(asking)  # this generator may run in its own task; the local index's answers are this member's own
    safe = _safe(adult)
    queue: asyncio.Queue[tuple[Any, Any]] = asyncio.Queue()
    pumps: list[asyncio.Task[None]] = []
    done_marker = object()

    async def pump(p: Any, size: int, **kw: Any) -> None:
        try:
            if isinstance(p, CatalogProvider):
                async with contextlib.aclosing(p.search_stream(q, media_type=media_type, page=page, page_size=size,
                                                               adult=adult, **kw)) as pages:
                    async for found in pages:
                        await queue.put((p, found))
            else:
                await queue.put((p, await p.search(q, media_type=media_type, page=page, page_size=size)))
        except ProviderError as exc:
            await queue.put((p, exc))
        except Exception as exc:
            log.exception("provider crashed", exc_info=exc, extra={"provider": p.id})
            await queue.put((p, exc))
        finally:
            queue.put_nowait((p, done_marker))

    def start(p: Any, size: int, **kw: Any) -> None:
        pumps.append(asyncio.ensure_future(pump(p, size, **kw)))

    def line(event: dict[str, Any]) -> bytes:
        return (json.dumps(event, separators=(",", ":"), ensure_ascii=False) + "\n").encode()

    loop = asyncio.get_running_loop()
    sources = ([local] if local is not None else []) + public
    yield line({"type": "start", "sources": [{"id": p.id, "name": p.name} for p in sources]})
    for p in public:
        start(p, per, skip=mirrors) if isinstance(p, CatalogProvider) else start(p, per)
    if local is not None:
        start(local, page_size)
    running = len(pumps)
    follow_by = loop.time() + local.budget if mirrors is not None and local is not None else None
    local_ok = False
    seen: set[str] = set()
    total, has_more = 0, False
    get: asyncio.Future[tuple[Any, Any]] | None = None
    def follow() -> int:
        """Ask the local index's mirror behind each aggregate after all; the number of new queries."""
        asked = [p for p in public if isinstance(p, CatalogProvider)]
        for p in asked:
            start(p, per, only=mirrors)
        return len(asked)

    try:
        while running:
            get = get or asyncio.ensure_future(queue.get())
            wait = None if follow_by is None else max(0.0, follow_by - loop.time())
            await asyncio.wait({get}, timeout=wait)
            if not get.done():  # the local index is still answering after its budget: ask its mirror too
                follow_by = None
                running += follow()
                continue
            p, item = get.result()
            get = None
            if item is done_marker:
                running -= 1
                if p is local and follow_by is not None and not local_ok:  # it failed: its mirror answers instead
                    running += follow()
                if p is local:
                    follow_by = None
                yield line({"type": "answered", "provider": p.id})
            elif isinstance(item, SearchPage):
                local_ok = local_ok or p is local
                total += item.total
                has_more = has_more or item.page * item.page_size < item.total
                fresh = []
                for result in safe(item.results):  # the same torrent from two sources is listed once
                    key = _info_hash(result.magnet_url) or result.id
                    if key not in seen:
                        seen.add(key)
                        fresh.append(result.model_dump(mode="json"))
                if fresh:
                    yield line({"type": "rows", "provider": p.id, "results": fresh})
                for note in item.notes:
                    yield line({"type": "note", "provider": p.id, "message": note})
            else:
                message = str(item) if isinstance(item, ProviderError) else "Unexpected provider error"
                yield line({"type": "failed", "provider": p.id, "message": message})
        yield line({"type": "done", "total": total, "has_more": has_more, "page": page, "page_size": page_size})
    finally:  # done, stopped, or a new search: every query this search started stops
        if get is not None:
            get.cancel()
        for task in pumps:
            task.cancel()
        await asyncio.gather(*pumps, return_exceptions=True)


@router.get("/catalogs")
def catalogs(state: StateDep, _: AdminDep) -> list[dict[str, Any]]:
    """Configured sources, each with the outcome of its last real search (``checked_at`` is null until one ran)."""
    from app.providers.catalog import CatalogProvider, load_catalogs

    def health(catalog_id: str) -> dict[str, Any]:
        provider = state.registry.providers.get(catalog_id)
        if not isinstance(provider, CatalogProvider):
            return {"checked_at": None, "ok": None, "error": None, "failing": []}
        return provider.health()  # the same model the header's status badge reads

    readings = sourcehealth.service(state)  # day 34: Rackett's own per-source word (app/sourcehealth.py)
    listed = [
        {"id": c.id, "name": c.name, "url": c.url, "items": len(c.magnets), "health": health(c.id),
         "source_health": readings.view(c.id)}
        for c in load_catalogs(state.settings.config_dir / "catalogs.json")
        if c.id != LOCAL_INDEX_ID
    ]
    local = state.registry.providers.get(LOCAL_INDEX_ID)
    if isinstance(local, LocalIndexProvider):
        # Set by CLEARSTREAM_LOCAL_INDEX_URL, not saved here: listed first, no edit or remove (docs/LOCAL-INDEX.md).
        # Day 32: one nobody set up (compose doesn't ship Bitmagnet) says so, instead of failing every search.
        listed.insert(0, {"id": local.id, "name": local.name, "url": local.config.url, "items": 0, "local": True,
                          "budget_seconds": local.budget, "health": local.health(),
                          "words": LOCAL_UNSET if local.dormant() else LOCAL_STARTING if local.never_answered()
                          else None})
    # Day 32 (docs/SOURCES.md): the bundled public-domain sources, each kept or turned off with one click.
    # Listed last (older readers index the saved ones first); Connections and the guide show them first.
    listed += [{"id": p.id, "name": p.name, "url": "", "items": 0, "health": None, "public": True,
                "on": p.id in state.registry.enabled, "words": p.description}
               for p in grab.bundled(state) if "video" in p.media_types]
    return listed


LOCAL_UNSET = ("Not set up: nothing answers at this address, so searches skip it. It's optional: run Bitmagnet to use "
               "one (docs/LOCAL-INDEX.md), or set CLEARSTREAM_LOCAL_INDEX_URL empty to hide this.")


LOCAL_STARTING = ("Starting or slow: no answer yet since Static started. Lookups don't wait long for it; your "
                  "other sources answer meanwhile.")


class PublicChoice(BaseModel):
    on: bool


@router.put("/sources/public/{provider_id}", status_code=204, response_class=Response, response_model=None)
def keep_public(provider_id: str, body: PublicChoice, state: StateDep, session: AdminCsrfDep) -> None:
    """Day 32: keep or turn off a bundled public-domain source (the guide's and Connections' one click). Only a source
    the allowlist loaded (``CLEARSTREAM_PROVIDERS_ENABLED``); the choice is kept across restarts."""
    if provider_id not in {p.id for p in grab.bundled(state)}:
        raise HTTPException(404, "That source isn’t available on this install")
    grab.set_public(state, provider_id, body.on)
    record(state.db, session.username, "keep-source" if body.on else "remove-source", provider_id, provider_id)


class IndexerTest(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    api_key: SecretStr = SecretStr("")


@router.post("/catalogs/test")
async def test_catalog(body: IndexerTest, state: StateDep, _: AdminCsrfDep) -> dict[str, Any]:
    """Day 32: the indexer form's Test button: one small search, nothing saved. ``ok`` and the words to show."""
    try:
        config = CatalogConfig(id="catalog_test", name="Test", url=body.url.strip(), api_key=body.api_key)
    except ValueError:
        raise HTTPException(422, "Enter the feed address as http://… or https://…, without anything after "
                                 "“?”.") from None
    probe = CatalogProvider(state.http, config)
    try:
        page = await probe.search("", media_type="video", page=1, page_size=5)
    except ProviderError:  # #407 N4: never the upstream's own error text
        return {"ok": False, "words": "It didn’t answer as an indexer. Check the feed address and API key, and that "
                                      "this server can reach it."}
    finally:
        await probe.close()
    return {"ok": True, "words": f"It answers. {page.total or len(page.results)} recent films and shows found."}


@router.put("/catalogs", status_code=204, response_class=Response, response_model=None)
def save_catalog(body: CatalogConfig, request: Request, state: StateDep, session: AdminCsrfDep) -> None:
    from app.providers.catalog import CatalogProvider, load_catalogs, save_catalogs

    path = state.settings.config_dir / "catalogs.json"
    if body.id == LOCAL_INDEX_ID:
        raise HTTPException(409, "The local index is set with CLEARSTREAM_LOCAL_INDEX_URL; choose another id")
    if any(c.id == body.id for c in load_catalogs(path)):
        require_recent_auth(request, state, session)  # replacing a source is as destructive as removing it
    configs = [c for c in load_catalogs(path) if c.id != body.id]
    configs.append(body)
    save_catalogs(path, configs)
    old = state.registry.providers.get(body.id)
    state.registry.providers[body.id] = CatalogProvider(state.http, body)
    if isinstance(old, CatalogProvider):
        old.cancel_typed()
    sourcehealth.service(state).forget(body.id)
    if body.id not in state.registry.enabled:
        state.registry.enabled.append(body.id)
    if body.id not in state.registry.report.loaded:
        state.registry.report.loaded.append(body.id)
    record(state.db, session.username, "save-source", body.name, body.id)


@router.delete("/catalogs/{catalog_id}", status_code=204, response_class=Response, response_model=None)
def delete_catalog(catalog_id: str, state: StateDep, session: RecentAuthDep) -> None:
    from app.providers.catalog import load_catalogs, save_catalogs

    if catalog_id == LOCAL_INDEX_ID:
        raise HTTPException(409, "The local index is set with CLEARSTREAM_LOCAL_INDEX_URL; clear that to turn it off")
    path = state.settings.config_dir / "catalogs.json"
    configs = load_catalogs(path)
    name = next((c.name for c in configs if c.id == catalog_id), catalog_id)
    save_catalogs(path, [c for c in configs if c.id != catalog_id])
    if catalog_id.startswith("catalog_"):
        old = state.registry.providers.pop(catalog_id, None)
        if isinstance(old, CatalogProvider):
            old.cancel_typed()
        sourcehealth.service(state).forget(catalog_id)
        state.registry.enabled = [pid for pid in state.registry.enabled if pid != catalog_id]
        state.registry.report.loaded = [pid for pid in state.registry.report.loaded if pid != catalog_id]
    record(state.db, session.username, "remove-source", name, catalog_id)
