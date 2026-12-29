"""Entertainment browsing, verified release lookup, watch readiness and a persistent watchlist.

Nothing in this router starts downloads."""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import json
import logging
import sqlite3
import time
from collections import OrderedDict
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Path, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from app import (
    arttint,
    artwork,
    episodeindex,
    freefilms,
    grab,
    greedy,
    idle,
    linkwarm,
    playeronly,
    race,
    ratings,
    readyahead,
    recommend,
    titleindex,
)
from app.attribution import record
from app.deps import AdminCsrfDep, AdminDep, CsrfDep, SessionDep, StateDep
from app.entertainment import BROWSE_MAX_SKIP, GENRES, MEMBERS_KEPT, Title, TitleKind, TitleNotFound, known_genre
from app.providers.base import ProviderError
from app.providers.catalog import LOCAL_INDEX_ID, LocalIndexProvider
from app.qbit import QbitError
from app.ratelimit import RateLimiter
from app.releases import normalize as release_name
from app.releases import preferences, start_cost
from app.routers import library
from app.watch import availability as title_availability
from app.watch import finished_files, owned_copies, target_for, unfinished_local

router = APIRouter(prefix="/api/entertainment", tags=["entertainment"])
log = logging.getLogger(__name__)
TitleId = Annotated[str, Path(pattern=r"^tt\d{5,12}$")]


@router.get("/catalog")
async def catalog(
    state: StateDep,
    session: SessionDep,
    kind: TitleKind = "movie",
    q: str = Query("", max_length=200),
    genre: str = Query("", max_length=40),
    skip: int = Query(0, ge=0, le=BROWSE_MAX_SKIP),
    sort: Literal["default", "rating", "year", "title"] = "default",
    suggest: bool = False,
) -> dict[str, object]:
    """``suggest``: the search box's suggestions while typing, which are never respelled (day-1 review: a word half
    typed is no misspelling, and each prefix cost another Cinemeta search)."""
    # Only the known genres (any case): anything else was a new Cinemeta request and cache row per spelling.
    wanted = known_genre(genre.strip())
    if wanted is None:
        raise HTTPException(422, "Unknown genre")
    # The account's own store is taken before Cinemeta's wait: if the account is deleted meanwhile (and its name made
    # again), the late answer lands in the old, detached store, never the new account's (merge-desk review).
    own = titleindex.of(state).own(session.username) if q.strip() else None
    # Day 34 (docs/PLAY-NOW.md "Day 34: find what you own"): never respell a name that is a title you own ("Sintel" was
    # "Intel"): the index's library titles (matched or not), and the files' own names where it hasn't learnt them yet.
    # Day 36 (docs/PARENTAL.md): for a person with a level only the titles they may see count, never a file's bare
    # name (no rating): whether a search is respelled must not tell them a hidden file is on the NAS.
    keep = ratings.keeper(state, session.username) if ratings.restricted(state, session.username) else None
    respell = not suggest and bool(q.strip()) and not (
        titleindex.of(state).owns(q, keep)
        or (keep is None and await asyncio.to_thread(library.owns_name, state, q)))
    recall = own.dropped_letter(q, kind, keep) if own and not wanted and sort == "default" else None
    page = await state.entertainment.browse(kind, q.strip(), wanted, skip, sort, disambiguate=True,
                                            respell=respell, account=session.username,
                                            preferred=recall.title.lower() if recall and respell else None)
    if suggest and recall and not skip and not any(t["match"] or t["id"] == recall.id for t in page["items"]):
        # Only the typeahead pool. Keep literal hits first and never label a near match exact.
        item = state.entertainment.scrub(titleindex.of(state).item(recall, q))
        total = page["total"] + 1
        page = {**page, "items": [item, *page["items"]][:24], "total": total, "has_more": total > 24}
    # Day 30 (docs/PLAY-NOW.md "Day 30: clean suggestions"): a search that found nothing, respelled word by word too,
    # may be answered for the title index's nearest name (_nearest_page), within NEAR_SECONDS; failed or late: the
    # typed one's empty answer.
    # A recalled spelling already had its chance. The looser nearest-name fallback
    # could repeat that request and accept unrelated results for the same spelling.
    if own is not None and not (suggest or skip or page["items"] or recall):
        with contextlib.suppress(ProviderError, asyncio.TimeoutError):
            page = await asyncio.wait_for(_nearest_page(state, session.username, own, kind, q.strip(), wanted, sort,
                                                        page), NEAR_SECONDS)
    artwork.prewarm(state, [u for t in page["items"][:12] for u in (t["backdrop"], t.get("logo"))],
                    await artwork.member(state, session.username))  # platform's pre-encode hook
    # Day 24 (re-review of #116): a Browse page every account sees feeds the box's shared index; a search's answer
    # only this account's own (in memory), so no one is offered what another searched for.
    if own is not None:
        own.learn(page["items"])
    else:
        titleindex.of(state).learn(page["items"], skip if sort == "default" else None)
    if ratings.restricted(state, session.username):  # day 36: nothing above the person's level, nothing unrated
        kept = ratings.only(state, session.username, page["items"])
        ratings.counted("catalog", len(page["items"]) - len(kept))
        page = {**page, "items": kept}
        if not kept:
            page.pop("corrected", None)  # review M3: "Showing results for" a name nothing shown is under
    return page


# Day 30 review of #355: the twin kind's search (cached: ``browse`` asked it alongside) and the nearest name's, at most
# this long; a cold Cinemeta search takes 0.7-0.9 s (STREAMING.md "Day 23: server").
NEAR_SECONDS = 1.2


async def _nearest_page(state: Any, username: str, own: titleindex.Own, kind: TitleKind, q: str, genre: str,
                        sort: str, page: dict[str, Any]) -> dict[str, Any]:
    """``page`` (an empty search) answered for the title index's nearest name of ``kind`` (one this account may be
    offered, never another's), as a respelled search ("Showing results for “<that name>”"), or ``page`` as it is: no
    name close, a library title matching what was typed, or the other kind finding a title named like it (review of
    #355: a show with no films, "Pondly", was answered in Movies as "Pond" above TV Shows' exact show)."""
    index = titleindex.of(state)
    # Day 36 review M3 (docs/PARENTAL.md): a person with a level is never offered a hidden title's name
    keep = ratings.keeper(state, username) if ratings.restricted(state, username) else None
    names = index.nearest(q, own, kind, 1, keep)
    # Day 36: filter inside suggest() so a hidden or unmatched file never hides an owned allowed title's typo fallback
    if not names or index.suggest(q, own, keep=keep)["library"]:
        return page
    twin: TitleKind = "series" if kind == "movie" else "movie"
    twins = (await state.entertainment.browse(twin, q, genre, 0, sort, respell=False, account=username))["items"]
    if any(t["match"] for t in twins):  # round 3: its unrelated titles don't count
        return page
    near = await state.entertainment.browse(kind, names[0], genre, 0, sort, disambiguate=True, respell=False,
                                            account=username)
    return {**near, "corrected": names[0]} if near["items"] else page


@router.get("/suggest")
async def suggest_titles(state: StateDep, session: SessionDep, q: str = Query("", max_length=200)) -> dict[str, object]:
    """Day 24 (docs/PLAY-NOW.md "Day 24: instant suggestions"): the search box's suggestions from the local title
    index (app/titleindex.py), in milliseconds; the catalog's own answer follows on the web. ``library``: titles with a
    finished file, shaped as /api/library's items (``ready``: no ``files`` here). The asking account's own searched
    titles join the shared ones, no one else's. Images an admin marked wrong are dropped (``scrub``)."""
    index = titleindex.of(state)
    query = q.strip()
    # Day 36 (docs/PARENTAL.md): pass ``keep`` into ``suggest`` so hidden/unmatched titles fail closed before the typo
    # fallback gate and group cap (neither suppressing typo fallback nor crowding out allowed suggestions).
    keep = ratings.keeper(state, session.username) if ratings.restricted(state, session.username) else None
    found = index.suggest(query, index.accounts.get(session.username), keep=keep)
    item = {e.id: state.entertainment.scrub(index.item(e, query)) for group in found.values() for e in group
            if e.id not in index.unmatched}

    def listed(e: titleindex.Entry) -> dict[str, object]:
        # Day 34: a title the catalog has no id for (key "<kind>:<media id>", no ``title``): the Library's own item
        # opens it (the web asks for it on the tap).
        if e.id in index.unmatched:
            return {"key": e.id, "kind": e.kind, "name": e.title, "year": e.year, "title": None, "ready": True}
        return {"key": f"{e.kind}:{e.id}", "kind": e.kind, "name": e.title, "year": e.year, "title": item[e.id],
                "ready": True}
    return {
        "movie": [item[e.id] for e in found["movie"]],
        "series": [item[e.id] for e in found["series"]],
        "library": [listed(e) for e in found["library"]],
        "ready": index.ready,
    }



@router.get("/episodes")
async def episodes(state: StateDep, session: SessionDep, q: str = Query("", max_length=200)) -> dict[str, object]:
    """Cold search (docs/COLD-SEARCH.md): the episodes a caption names ("Treehouse of Horror IV", "Dinner Party (S4
    E13)"), from the episode index in memory (app/episodeindex.py): never a call out, never waits for the index (not
    built yet: no items, ``ready`` false), and ``q`` is never logged. Shows this person may not see are dropped before
    anything is ranked or counted (docs/PARENTAL.md). Off (``episode_search`` false): always empty."""
    if not state.settings.episode_search:
        return {"items": [], "ready": False}
    index = episodeindex.of(state)
    keep = ratings.keeper(state, session.username) if ratings.restricted(state, session.username) else None
    # find and item in one call, over one index (a rebuild swapped in between would mix two: desk #902 R1).
    items = await asyncio.to_thread(index.answer, q, keep or (lambda _identity: True))
    return {"items": [state.entertainment.scrub(i) for i in items], "ready": index.ready}


HERO_WATCHING_WAIT = 0.3  # day 30: seconds the hero waits for the account's Continue watching after a change to it


def _retrieved(task: asyncio.Task[Any]) -> None:
    """A read the hero stopped waiting for: its error is logged by its own path, never left unretrieved."""
    if not task.cancelled():
        task.exception()


async def _hero_not_watching(state: Any, username: str, result: dict[str, Any]) -> dict[str, Any]:
    """Day 30 (docs/ROADMAP.md "Lead decisions"; the UX pass: a film 3 min in was Continue watching's "Resume" and the
    hero's "Play"): a slate is kept up to SLATE_TTL, so its hero could be a title pressed since. The hero is for
    something new, so a title on this account's Continue watching gives its place to the first For you pick with art.
    Round 2 (the review: up to 0.3 s on every Home answer, which the TV and Android wait for): the account's last
    Continue watching answer, while no save, hide or restore changed it (``watching_known``), answers at once. Only
    after such a change is Home's own read joined (``_watching`` shares one running for the account), for at most
    HERO_WATCHING_WAIT; past it or on an error the hero stays as it was."""
    from app.routers.playback import _watching, watching_known

    hero = result.get("hero")
    if not isinstance(hero, dict):
        return result
    items = watching_known(state, username)
    if items is None:
        read = asyncio.ensure_future(_watching(state, username))
        read.add_done_callback(_retrieved)
        try:
            items = (await asyncio.wait_for(asyncio.shield(read), HERO_WATCHING_WAIT))[0]
        except Exception as exc:  # noqa: BLE001 - a slow or failed read: the hero as it was
            log.info("Continue watching not read for the hero", extra={"error": repr(exc)[:200]})
            return result
    watching = {(i.display or {}).get("title_id") for i in items}
    if hero.get("id") not in watching:
        return result
    picks = list(result.get("for_you") or [])
    swap = next((t for t in picks if t.get("id") not in watching and (t.get("backdrop") or t.get("poster"))), None)
    return {**result, "hero": swap, "for_you": [t for t in picks if t is not swap]}


@router.get("/recommendations")
async def recommendations(state: StateDep, session: SessionDep) -> dict[str, object]:
    # Slates are stored: images marked wrong since (admin "Wrong artwork") are dropped on the way out.
    result: dict[str, Any] = state.entertainment.scrub(await recommend.recommendations(state, session.username))
    result = await _hero_not_watching(state, session.username, result)
    free = await _free_shelf(state, session.username)
    if not playeronly.asked() and (setup := grab.hero(state, state.auth.is_admin(session.username))):
        # Day 32 (docs/SOURCES.md): an install that can't grab yet never features a title it couldn't fetch.
        empty = await freefilms.library_empty(state)
        result = {**result, "hero": None, "setup": freefilms.setup_hero(setup, free, empty)}
    if free:
        # Day 32 (docs/FREE-FILMS.md): a fresh install, no films of its own: Home leads with what plays right now.
        result = {**result, "free": free}
    shown = [result.get("hero"), *list(result.get("for_you") or [])[:8]]
    artwork.prewarm(state, [t.get(k) for t in shown if isinstance(t, dict) for k in ("backdrop", "logo")],
                    await artwork.member(state, session.username))
    return result


@router.get("/idle")
async def idle_slides(state: StateDep, session: SessionDep, response: Response) -> dict[str, object]:
    """Day 34 (docs/IDLE.md): the idle screen's slides for this account, read only when a screen goes idle."""
    response.headers["Cache-Control"] = "private, no-store"
    items = await idle.slides(state, session.username)
    artwork.prewarm(state, [t.get(k) for t in items[:4] for k in ("backdrop", "logo")],
                    await artwork.member(state, session.username))
    return {"slides": items}


@router.post("/recommendations/refresh")
async def refresh_recommendations(state: StateDep, session: SessionDep, _: CsrfDep) -> dict[str, object]:
    result: dict[str, Any] = state.entertainment.scrub(
        await recommend.recommendations(state, session.username, refresh=True))
    return await _hero_not_watching(state, session.username, result)


@router.put("/recommendations/dismiss/{kind}/{identity}", status_code=204)
async def dismiss_recommendation(kind: TitleKind, identity: TitleId, state: StateDep,
                                 session: SessionDep, _: CsrfDep) -> Response:
    await recommend.feedback(state, session.username, kind, identity, dismissed=True)
    return Response(status_code=204)


@router.delete("/recommendations/dismiss/{kind}/{identity}", status_code=204)
async def undo_recommendation(kind: TitleKind, identity: TitleId, state: StateDep,
                              session: SessionDep, _: CsrfDep) -> Response:
    await recommend.feedback(state, session.username, kind, identity, dismissed=False)
    return Response(status_code=204)


@router.get("/genres")
def genres(_: SessionDep) -> list[str]:
    return GENRES


@router.get("/art", response_model=None)
async def art(
    state: StateDep,
    session: SessionDep,
    u: str = Query(..., max_length=2048),
    w: int = Query(1280),
) -> Response:
    """A catalog image resized to ``w`` px and re-encoded as WebP, cached on disk (docs/ARTWORK.md)."""
    if w not in artwork.ACCEPTED_WIDTHS:
        raise HTTPException(422, f"Width must be one of {', '.join(map(str, artwork.ACCEPTED_WIDTHS))}")
    if not artwork.allowed(u):
        raise HTTPException(400, "Not a catalog image")
    cache = artwork.cache(state)
    account = await artwork.member(state, session.username)
    try:
        # A per-session encode budget; the account's own files (PT-88).
        path = await cache.get(u, w, owner=artwork.owner_key(session), account=account)
    except artwork.ArtUnavailable:
        # Day 38 (the owner: nothing but the LAN): the original streams through the NAS as it arrives, never a 307 to
        # TMDB or metahub; the WebP is made behind it from the same fetch (a miss never waits on the encode, day 29
        # round 3). A logo's is TMDB's 500 px rendition, not its original (day 33: artwork.fallback). No picture
        # within RELAY_FIRST_BYTE is a 404, and the page shows its placeholder.
        try:
            relay = cache.relay(artwork.fallback(u), cache.key(u, account))  # before any await: the encode joins it
            media_type = await asyncio.wait_for(relay.head(), artwork.RELAY_FIRST_BYTE)
        except (artwork.ArtUnavailable, asyncio.TimeoutError):
            return Response(status_code=404, headers={"Cache-Control": "no-store"})
        # no-store: the next view gets the WebP from disk.
        return StreamingResponse(relay.body(), media_type=media_type,
                                 headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
    return FileResponse(path, media_type="image/webp",
                        headers={"Cache-Control": "private, max-age=31536000, immutable"})


TITLE_BODIES = 8  # title sheets kept serialized (and gzipped) per member, least recently opened dropped first
TITLE_GZIP_LEVEL = 6


async def title_response(state: Any, title: Title, gzipped: bool, account: str) -> Response:
    """The title's JSON, serialized (and gzipped) once per catalog version of it (platform, round-2 audit).

    A series sheet is up to 648 KB, which was serialized and gzipped at level 9 on every open. The catalog hands
    back the same ``Title`` object while its cache row is unchanged (same ``fetched_at``), so the bytes are
    reused exactly as long as the object is; a refetched title is a new object and is serialized again. Each
    member's sheets are its own, in its own TITLE_BODIES (PT-88: another member's opens never reorder or evict them,
    nor spare this one a serialize); the latest MEMBERS_KEPT members are kept."""
    members: OrderedDict[str, OrderedDict[tuple[str, str], list[Any]]] | None = getattr(state, "_title_bodies", None)
    if members is None:
        members = state._title_bodies = OrderedDict()
    bodies = members.pop(account, None) or OrderedDict()
    members[account] = bodies
    while len(members) > MEMBERS_KEPT:
        members.popitem(last=False)
    key = (title.kind, title.id)
    entry = bodies.get(key)
    if entry is None or entry[0] is not title:
        entry = [title, await asyncio.to_thread(lambda: title.model_dump_json().encode()), None]
        bodies[key] = entry
    bodies.move_to_end(key)
    while len(bodies) > TITLE_BODIES:
        bodies.popitem(last=False)
    headers = {"Vary": "Accept-Encoding"}
    if gzipped and len(entry[1]) >= 1000:  # the gzip middleware's own minimum size
        if entry[2] is None:
            entry[2] = await asyncio.to_thread(gzip.compress, entry[1], TITLE_GZIP_LEVEL)
        # Already encoded: the gzip middleware passes a response with Content-Encoding through untouched.
        return Response(entry[2], media_type="application/json", headers={**headers, "Content-Encoding": "gzip"})
    return Response(entry[1], media_type="application/json", headers=headers)


@router.get("/title/{kind}/{identity}", response_model=Title)
async def detail(kind: TitleKind, identity: TitleId, state: StateDep, session: SessionDep,
                 request: Request) -> Response:
    titleindex.of(state)  # PT-88: the household titles (shared rows) are known after a restart too
    ratings.require(state, session.username, identity)  # day 36: above this person's level, or unrated: a plain 403
    title = await state.entertainment.detail(kind, identity, account=session.username)  # its own caches (PT-88)
    # The platform's hook: returns at once, never raises.
    artwork.prewarm(state, [title.backdrop, title.logo], await artwork.member(state, session.username))
    return await title_response(state, title, "gzip" in request.headers.get("accept-encoding", ""), session.username)


KNOWN_WAIT = 1.5  # s the library answer, availability or a film's release lookup waits on the catalog's title
READ_FAILED_KEPT = 20.0  # s a member's failed title read answers its next asks with what is known (review m5)


def _read_failed(job: asyncio.Future[Title]) -> bool:
    """The catalog's read failed as an outage does (not "no such title"): what the member knows may stand in."""
    return job.done() and not job.cancelled() and isinstance(job.exception(), ProviderError) \
        and not isinstance(job.exception(), TitleNotFound)


async def title_soon(state: Any, kind: TitleKind, identity: str,
                     username: str) -> tuple[Title, asyncio.Future[Title] | None]:
    """Day 27 (docs/GET-AND-PLAY.md "Day 27: the sheet never waits on a slow catalog"): the catalog's title when it
    answers within KNOWN_WAIT. Past that, or when the catalog fails, the title as this member already knows it: its
    My List copy, else the title index's entry (a shared one, or this member's own searched titles; never another
    member's). The catalog's answer goes on and fills this member's own caches, as before. Nothing known: the
    catalog's answer is waited for, as before (and its failure raised).

    Returns the title and, when it is the title index's (no country, runtime or popularity: review M3), the catalog's
    read still out (None otherwise), so a release lookup started on it can take the real title when it lands.

    The member's read still out is joined, within what is left of its KNOWN_WAIT: Play's wait asks availability every
    second or two, and each ask waited KNOWN_WAIT again while the catalog was out (the gate's first run). A failed
    read is kept READ_FAILED_KEPT s, while something known answers instead (review m5). Kept per member
    (``(username, kind, id)``): one member's read never shortens another's wait, and sign-out drops them
    (``titleindex._member_caches``)."""
    reads: dict[tuple[str, str, str], tuple[float, asyncio.Future[Title]]] | None = getattr(state, "_title_reads", None)
    if reads is None:
        reads = state._title_reads = {}
    key = (username, kind, identity)

    async def known() -> tuple[Title | None, bool]:
        saved = await asyncio.to_thread(state.entertainment._my_list, username, kind, identity)
        return (saved, False) if saved is not None else (titleindex.of(state).known(kind, identity, username), True)

    started, job = reads.get(key) or (time.monotonic(), None)
    if job is not None and _read_failed(job):
        stand_in, provisional = await known()
        if stand_in is not None:
            return stand_in, job if provisional else None
        job = None  # nothing known: ask the catalog again, as before
    if job is None:
        started, job = time.monotonic(), asyncio.ensure_future(
            state.entertainment.detail(kind, identity, account=username))
        reads[key] = (started, job)
        loop = asyncio.get_running_loop()

        def drop(j: asyncio.Future[Title]) -> None:
            if reads.get(key, (0, None))[1] is j:
                reads.pop(key, None)

        # The failed read's drop runs on the loop that started it: the app's one loop. A loop that closes first (a test
        # client's) leaves it until that account's sign-out (_member_caches), or a read made with nothing known.
        job.add_done_callback(lambda j: loop.call_later(READ_FAILED_KEPT, drop, j) if _read_failed(j) else drop(j))
        job.add_done_callback(lambda j: j.cancelled() or j.exception())  # retrieved when no one waits on it
    await asyncio.wait({job}, timeout=max(0.0, KNOWN_WAIT - (time.monotonic() - started)))
    if job.done() and not _read_failed(job):
        return job.result(), None
    stand_in, provisional = await known()
    if stand_in is None:
        return await asyncio.shield(job), None
    return stand_in, job if provisional else None


class ArtworkMark(BaseModel):
    """Which of a title's images show another title (True) or are right after all (False); None: unchanged."""

    poster: bool | None = None
    backdrop: bool | None = None


@router.get("/artwork/{identity}")
async def artwork_override(identity: TitleId, state: StateDep, _: AdminDep) -> dict[str, Any]:
    """The admin "Wrong artwork" control's state for one title (docs/CATALOG.md "Round 4")."""
    return await asyncio.to_thread(state.entertainment.art_state, identity)


@router.put("/artwork/{identity}")
async def mark_artwork(identity: TitleId, mark: ArtworkMark, state: StateDep, session: AdminCsrfDep) -> dict[str, Any]:
    """Mark a title's poster and/or backdrop as wrong (or right again) for everyone. Admin only, with CSRF, like
    the other admin settings; no password step-up, because it is undone with the same control."""
    changes = {k: v for k, v in mark.model_dump().items() if v is not None}
    if not changes:
        raise HTTPException(422, "Choose the poster or the backdrop")

    def write() -> dict[str, Any]:
        result = state.entertainment.set_art(identity, changes, session.username)
        record(state.db, session.username, "artwork.mark", identity,
               ", ".join(f"{k} {'wrong' if v else 'right'}" for k, v in sorted(changes.items())))
        return result

    try:
        result = await asyncio.to_thread(write)
    except sqlite3.Error as exc:  # the stored marks couldn't be read: nothing was written over them
        raise HTTPException(503, "Artwork marks couldn’t be saved right now. Try again shortly.") from exc
    poster_urls = state.entertainment.poster_urls(identity) if changes.get("poster") is False else []
    state.entertainment.forget_parsed(identity)
    if changes.get("poster") is False:
        await asyncio.to_thread(arttint.of(state).forget_missing, poster_urls, identity)
    for bodies in (getattr(state, "_title_bodies", None) or {}).values():
        for kind in ("movie", "series"):
            bodies.pop((kind, identity), None)  # every member's serialized copy of the title sheet
    return result


async def _in_library(state: Any, title: Any, season: int | None, episode: int | None, username: str) -> bool:
    """Day 28 round 3: this film, or this episode, is already in the library (``owned_copies``, the availability's own
    rule), asked only with the greedy layer on. Round 3 of #1053: with qBittorrent's word, so an episode complete in a
    pack still fetching others counts; within the quick answer's wait (late: no word, as the quick answer)."""
    started = time.monotonic()
    try:
        torrents = await asyncio.wait_for(state.qbit.torrents(), LIBRARY_QBIT_WAIT)
    except (QbitError, asyncio.TimeoutError):
        torrents = []
    found, _unfinished, _hidden = await owned_copies(
        state, title, target_for(title, season, episode), username, torrents,
        wait=max(0.05, LIBRARY_QBIT_WAIT - (time.monotonic() - started)))
    return any(episode is None or episode in (m.get("episodes") or []) for m in found)


@router.get("/releases/{kind}/{identity}")
async def releases(
    kind: TitleKind,
    identity: TitleId,
    state: StateDep,
    session: SessionDep,
    season: int | None = Query(None, ge=0, le=500),
    episode: int | None = Query(None, ge=0, le=10_000),
    refresh: bool = False,
    wait: float | None = Query(None, ge=0, le=30),
    prefetch: bool = False,
    more: bool = False,
    play: bool = False,
    order: bool = False,
    early: bool = False,
    skip: Annotated[list[str] | None, Query()] = None,
) -> dict[str, object]:
    """Verified releases of this movie or episode, grouped into quality choices. Never downloads.

    ``skip`` (bugfinder #280, "Get another copy"): library paths of copies that couldn't play. A release named like one
    of them (its file or a folder above it) is left out, so the press never hands back the same broken copy;
    ``skipped`` counts what was left out.

    ``order`` (the TV app's Get & play, day 27): the answer also carries ``play_order``, the copies Play tries in its
    order, and ``play_now``, whether the first one may be taken before every source has answered (``play_order``).

    ``wait`` (seconds) returns the best results known by then, with ``complete`` and ``pending`` so the
    client can show fast sources immediately and poll for the slower ones. Omit it to wait for all.
    Local index first (docs/LOCAL-INDEX.md): ``prefetch`` asks only the local index (title sheet open, hover
    intent); ``more`` also asks the public sources after a good local answer ("More versions"), and the
    answer's ``more`` says whether they are still searching ("searching") or were not asked ("available").
    ``early``: a bounded web Play poll can wake for a verified local result before public sources finish.
    ``play``: Play's own lookup or the opened title sheet's, which someone is waiting on: never queued behind the
    server-wide cap on searches in flight (still charged to the per-user one)."""
    ratings.require(state, session.username, identity)  # day 36: no lookup (so no Get & play) above the person's level
    if kind == "series" and episode is not None and season is None:
        raise HTTPException(422, "Choose a season for this episode")
    if kind == "movie":
        season = episode = None
    if (layer := greedy.of(state)) is not None and (play or order) and not prefetch:
        # Day 27: another account's warm goes before this Play lookup can offer one (in the background: this lookup
        # never waits on it). Other lookups can't offer one; their adds are ``claim``'s (SECURITY.md "presence").
        layer.browse(session.username, key=(kind, identity, season, episode))
    if prefetch and (retry := prefetch_refused(state, session.username)):
        # Speculative work is the first to go: the real lookup (sheet open, Play) is never refused.
        return {"prefetch": "skipped", "retry_after": retry, "complete": False}
    # Day 27: a film's lookup needs only its id, name and year; an episode's needs the episode list (``listed``).
    title, real = ((await title_soon(state, kind, identity, session.username)) if kind == "movie"
                   else (await state.entertainment.detail(kind, identity, account=session.username), None))
    if not listed(title, season, episode):
        # Round-5 security: every new season/episode number was a new search with a public fan-out.
        raise HTTPException(422, "This title doesn’t list that episode")
    key = (session.username, kind, identity, season, episode)  # the member's own lookups (PT-88b, ReleaseFinder)
    # "Check again": capped per title and per member, each member's own, and server-wide (day 27).
    if refresh and not refresh_allowed(state, session.username, key[1:]):
        refresh = False  # "Check again" too often: the latest answer (in flight or cached) instead of a new fan-out
    if not prefetch and starts_search(state, key, refresh, real is not None, more):
        # Raises 429 past the per-user cap, or (not for Play) past the server-wide one.
        await search_slot(state, session.username, queue=not play)
        searching(state).add(key)
    # Preserve full ranking when choosing for size, seeders or highest quality.
    fast_poll = (early and play and wait and not (prefetch or more or order or real is not None)
                 and preferences["prefer"] == "balanced")
    found = await state.releases.find(title, season, episode, refresh=refresh, wait=wait, prefetch=prefetch,
                                      early=_early_play if fast_poll else None,
                                      more=more, account=session.username, provisional=real is not None)
    if real is not None:
        # Review M3: a lookup on the title index's title is provisional; the catalog's, once in (now or later), takes
        # its place. Added after the lookup, so a title that landed during its wait still reaches it; before the TV's
        # early return (review m-B), so every ask registers it.
        account = session.username
        real.add_done_callback(lambda j: j.cancelled() or j.exception() is not None
                               or state.releases.landed(j.result(), account))
    if not state.auth.is_admin(session.username):
        # PT-91 (day 27): when the lookup started and answered timed its namesake check, a catalog search through
        # Cinemeta's CDN, which answers a name anyone asked in the last day from its cache. No client reads them.
        found = {k: v for k, v in found.items() if k not in {"started_at", "searched_at"}}
    found = without_copies(found, skip)  # #280: before the warm below, so it never warms the broken copy either
    if (layer is not None and (play or order) and not prefetch
            and not await _in_library(state, title, season, episode, session.username)):
        # Day 27 (docs/GET-AND-PLAY.md "Day 27: the greedy layer"): the copy Play would take first, warmed now. Day 28
        # round 3: never for a film or episode already in the library, which Play plays from there (the web sheet asks
        # this before its library answer is in). ``browse`` above still ran: any Play lookup removes other accounts'
        # warms, whatever it is for, so whether a warm survived never says what someone opened.
        offer_key = (kind, identity, season, episode)
        layer.offer(session.username, offer_key, found)
        if not found.get("complete") and not skip:  # #280: a late answer could warm the copy left out
            layer.offer_inflight(
                session.username, offer_key,
                state.releases.inflight(session.username, kind, identity, season, episode),
            )
    ratings.grant(state, session.username, found)  # day 36: the copies a person with a level may then add
    if not prefetch:  # #336: the links of the copies Play would take, in the background (app/linkwarm.py)
        linkwarm.after_lookup(state, session.username, key, found)
    if not order:
        return found
    copies = play_order(found)[:PLAY_COPIES]
    # docs/GET-AND-PLAY.md "Still only in cinemas": when every copy was pushed down by that rule, Get & play takes
    # none by itself; the TV asks once ("Get & play anyway") and then tries these.
    anyway = play_order(found, anyway=True)[:PLAY_COPIES] if not copies and found.get("cinema") else []
    # Review m-B: a provisional answer (judged without the catalog's title) is never taken before every source has
    # answered: the TV would take the copy the stripped title picked at once.
    quick = play_quick(found) if copies else None
    return {**found, "play_order": copies, "play_now": _play_now(found, copies),
            **({"play_anyway": anyway} if anyway else {}), **({"play_quick": quick} if quick else {})}


SKIP_COPIES = 4  # #280: paths one ask may leave out (a press names the copy that failed; a page, a few at most)


def without_copies(found: dict[str, Any], paths: list[str] | None) -> dict[str, Any]:
    """Bugfinder #280: ``found`` without the releases named like these library copies (each copy's file name, or a
    folder above it: a pack's or a film's folder), the caretaker's own "not the same release" rule (``replace``). A
    choice whose every copy is left out goes; one whose first copy is left out offers its next. A new answer: the
    finder's cached one is shared and never changed. The names come from the asker, so nothing hidden is looked up."""
    names = {release_name(part) for p in (paths or [])[:SKIP_COPIES] if len(p) <= 1024
             for part in (*PurePosixPath(p).parent.parts, PurePosixPath(p).stem)} - {""}
    if not names:
        return found
    skipped = 0

    def keep(groups: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        nonlocal skipped
        out = []
        for c in groups or []:
            copies = [c["release"], *(c.get("alternates") or [])]
            kept = [r for r in copies if release_name(str(r.get("title") or "")) not in names]
            skipped += len(copies) - len(kept)
            if kept:
                out.append(c if len(kept) == len(copies) else {**c, "release": kept[0], "alternates": kept[1:]})
        return out

    choices, packs = keep(found.get("choices")), keep(found.get("packs"))
    return {**found, "choices": choices, "packs": packs, "skipped": skipped} if skipped else found


def _play_now(found: dict[str, Any], copies: list[dict[str, Any]]) -> bool:
    return bool(copies) and not found.get("provisional") and start_cost(copies[0]) == 0 and (
        copies[0].get("availability") or {}
    ).get("level") in readyahead.WELL_SHARED


def _early_play(found: dict[str, Any]) -> bool:
    """Only wake early for a ranked, well-shared Full HD copy. Never look past the first choice."""
    if found.get("stale_sources") or preferences["prefer"] != "balanced":
        return False
    copies = play_order(found)
    language = preferences["language"]
    return (_play_now(found, copies) and (copies[0].get("quality") or {}).get("resolution") == 1080
            and (not language or language in (copies[0].get("languages") or [])))


PLAY_COPIES = 3  # copies one Get & play press starts at most (app.js PLAY_MAX_COPIES): the answer lists no more


@router.delete("/warm", status_code=204, response_class=Response)
async def cancel_warm(state: StateDep, session: SessionDep, _: CsrfDep) -> Response:
    """Cancel this account's in-flight title-sheet warm when they close the sheet (app/greedy.py)."""
    linkwarm.closed(state, session.username)  # #336: a link warm still waiting for this page is dropped
    if (layer := greedy.of(state)) is not None:
        layer.cancel(session.username)
    return Response(status_code=204)


def play_order(found: dict[str, Any], anyway: bool = False) -> list[dict[str, Any]]:
    """The copies Get & play tries, best first: the web's ``playCandidates`` (app/static/app.js), for the TV app
    (docs/GET-AND-PLAY.md "Day 27: Get & play on the TV"), so the TV doesn't carry its own copy of the rule. The
    order is each copy's ``play_rank`` (``releases.group``, day 27b): the Recommended copy first, then well shared
    before weak, then the one that starts soonest, smaller first (``releases._play_key``). Never a copy without a
    link, one nobody shares, one naming another year (maybe a remake: only the phone's chooser picks those), or a
    second listing of a name already in the list. Only this member's own answer goes in. ``anyway``: also the
    copies held back only because the film is still only in cinemas (``releases.group``'s ``anyway``), for the one
    "Get & play anyway" press; never for Auto-get, warms or races, which call this without it."""
    copies = sorted([r for c in found.get("choices") or [] for r in (c["release"], *(c.get("alternates") or []))],
                    key=lambda r: r.get("play_rank", float("inf")))
    out: list[dict[str, Any]] = []
    seen: set[Any] = set()
    for r in copies:
        if ((r.get("torrent_url") or r.get("magnet_url")) and (r.get("availability") or {}).get("level") != "none"
                and not (r.get("confidence") or {}).get("year_differs")
                and (not r.get("manual_only") or (anyway and r.get("anyway"))) and r.get("title") not in seen):
            out.append(r)
        seen.add(r.get("title"))
    return out


def play_quick(found: dict[str, Any]) -> dict[str, Any] | None:
    """#297 on the TV (docs/GET-AND-PLAY.md "December 28: the TV offers the quicker copy"): the copy the TV's slow
    wait offers in one press ("Taking a while — try 1080p"), the Recommended choice's ``quick_other`` (the web's
    quick lower copy), when Get & play may take it (``play_order``'s rules, past its first ``PLAY_COPIES``). The TV
    starts it only on that press, never by itself. None when there is no such copy."""
    name = next((c.get("quick_other") for c in found.get("choices") or [] if c.get("recommended")), None)
    return next((r for r in play_order(found) if r.get("title") == name), None) if name else None


def listed(title: Title, season: int | None, episode: int | None) -> bool:
    """Does the title's catalog entry (cached for a day) list this season or episode? A series whose episode list
    is unknown (empty) allows any, as before."""
    if title.kind != "series" or season is None or not title.episodes:
        return True
    return any(e.season == season and (episode is None or e.episode == episode) for e in title.episodes)


# Release lookups that miss the cache (round-5 security review): each starts a Search, which asks the public sources
# when the local answer is thin. Charged per user, and only so many started here run at once for everyone; asking
# for one already in flight or cached (the chooser's polls, Play after the sheet opened) is never charged.
SEARCHES_PER_USER = 30  # a minute
SEARCHES_IN_FLIGHT = 8
SEARCH_SLOT_WAIT = 5.0  # seconds a lookup waits for one of those to finish before "busy" (Play retries once)
# A series completion plan's lookups have their own, smaller pool (day-1 review): a plan holds a slot up to 15 s per
# lookup, and a few plans filled all eight, so a Play pressed meanwhile was refused.
PLAN_SEARCHES_IN_FLIGHT = 3
POOLS = {"route": "_route_searches", "plan": "_plan_searches"}  # pool -> its set on the app state


def lookup_limiter(state: Any) -> RateLimiter:
    """The release lookups' own buckets (refresh, cache misses), apart from the sign-in and request limiter: their
    keys name titles and episodes, and in that shared 10,000-key LRU they could push sign-in buckets out."""
    limiter: RateLimiter | None = getattr(state, "_lookup_limiter", None)
    if limiter is None:
        limiter = state._lookup_limiter = RateLimiter(max_keys=4096)
    return limiter


def searching(state: Any, pool: str = "route") -> set[tuple[Any, ...]]:
    """Keys of the searches this route (or, ``pool="plan"``, a completion plan) started that are still running
    (pruned against the finder's in-flight map)."""
    attr = POOLS[pool]
    keys: set[tuple[Any, ...]] | None = getattr(state, attr, None)
    if keys is None:
        keys = set()
        setattr(state, attr, keys)
    inflight = getattr(state.releases, "_inflight", {})
    keys.intersection_update(inflight)
    return keys


def starts_search(state: Any, key: tuple[Any, ...], refresh: bool, provisional: bool = False,
                  more: bool = False) -> bool:
    """Would ``releases.find`` start a new Search for this real (not prefetch) ask, or wake a running one's public
    sources? ReleaseFinder's own rule (``would_start``); a stand-in finder without it (tests) starts one every time, as
    one with no cache did."""
    would = getattr(state.releases, "would_start", None)
    return True if would is None else bool(would(key, refresh, provisional, more=more))


async def search_slot(state: Any, username: str, *, pool: str = "route", queue: bool = True,
                      patience: float = SEARCH_SLOT_WAIT) -> None:
    """Charge a new search to ``username`` and, when ``queue``, wait up to ``patience`` (at most SEARCH_SLOT_WAIT)
    for room in ``pool``'s in-flight cap."""
    deadline = time.monotonic() + min(patience, SEARCH_SLOT_WAIT)
    cap = PLAN_SEARCHES_IN_FLIGHT if pool == "plan" else SEARCHES_IN_FLIGHT
    while queue and len(searching(state, pool)) >= cap:
        if time.monotonic() >= deadline:
            raise HTTPException(429, "Lots of searches are running right now. Try again in a few seconds.",
                                headers={"Retry-After": "5"})
        await asyncio.sleep(0.25)
    allowed, retry = lookup_limiter(state).hit(f"search:user:{username}", SEARCHES_PER_USER)
    if not allowed:
        raise HTTPException(429, f"Too many new searches. Try again in {retry} seconds.",
                            headers={"Retry-After": str(retry)})


# Hover prefetch (docs/LOCAL-INDEX.md "Load limits"): each one may cost a Bitmagnet query, so it is capped per user and
# server-wide, and none starts while the local index is already answering PREFETCH_BUSY queries.
PREFETCH_PER_USER = 30  # a minute
PREFETCH_PER_SERVER = 120  # a minute
PREFETCH_BUSY = 3
# A forced refresh ("Check again") starts a new lookup, which asks every public source when the local answer is thin
# or "More versions" was asked. It is honoured REFRESH_PER_TITLE times a minute per title and REFRESH_PER_USER times a
# minute per user, both each member's own, and REFRESH_PER_SERVER times a minute in all; past that the latest answer
# (in flight or cached) is returned. Day 27 (docs/SECURITY.md "Day 27: the manifest's debt"): the per-title bucket was
# shared, so B's first "Check again" of a title was refused after A's four. The server-wide one protects the sources
# from the whole family at once and names no title: a refusal says the household pressed it often, not who or for what.
REFRESH_PER_TITLE = 4
REFRESH_PER_USER = 10
REFRESH_PER_SERVER = 30


def prefetch_refused(state: Any, username: str) -> int:
    """0 when this prefetch may start; otherwise seconds until one may (the client then simply doesn't prefetch)."""
    local = state.registry.providers.get(LOCAL_INDEX_ID)
    if isinstance(local, LocalIndexProvider) and local.busy() >= PREFETCH_BUSY:
        return 1
    for key, cap in ((f"prefetch:user:{username}", PREFETCH_PER_USER), ("prefetch:server", PREFETCH_PER_SERVER)):
        allowed, retry = state.limiter.hit(key, cap)
        if not allowed:
            return retry
    return 0


def refresh_allowed(state: Any, username: str, key: tuple[Any, ...]) -> bool:
    title = "refresh:title:" + "/".join(str(part) for part in key) + f"@{username}"
    limiter = lookup_limiter(state)  # never the shared sign-in/request limiter (round-5 security review)
    # The member's own buckets first: a press its own caps refuse never spends the household's.
    return all(limiter.hit(k, cap)[0] for k, cap in ((title, REFRESH_PER_TITLE),
                                                     (f"refresh:user:{username}", REFRESH_PER_USER),
                                                     ("refresh:server", REFRESH_PER_SERVER)))


LIBRARY_QBIT_WAIT = 0.5  # seconds the quick answer gives qBittorrent before answering without it


async def library_answer(state: Any, title: Title, username: str) -> dict[str, object]:
    """The library half of availability: what you own, from the database, in well under a second.

    qBittorrent only serves to leave out files of downloads still in progress; when it doesn't answer
    within ``LIBRARY_QBIT_WAIT`` the answer goes without it (the full answer that follows corrects it,
    and Play always waits for the full answer before fetching anything)."""
    from app.attribution import Attribution
    from app.routers.torrents import deleting_snapshot, is_deleting

    started = time.monotonic()
    try:
        # The torrent list read is shared and cached, so giving up here doesn't cancel it for others.
        torrents = await asyncio.wait_for(state.qbit.torrents(), LIBRARY_QBIT_WAIT)
    except (QbitError, asyncio.TimeoutError):
        torrents = []
    deleting = deleting_snapshot(state)
    save = state.settings.qbit_save_path
    # day 47 PR B: the full answer's words, in the quick one too, within the same wait
    matches, unfinished, _hidden = await owned_copies(
        state, title, target_for(title), username, torrents,
        wait=max(0.05, LIBRARY_QBIT_WAIT - (time.monotonic() - started)))
    done: set[str] = set()
    with contextlib.suppress(asyncio.TimeoutError):
        # An episode already complete in a pack that fetches another stays (round 5). Within the same wait: the
        # file-list reads are cached too (each account's own), and a file whose list is late stays out until the full
        # answer.
        done = await asyncio.wait_for(
            finished_files(state, torrents, {m["media"]["rel_path"] for m in matches if m["root_index"] == 0}),
            max(0.05, LIBRARY_QBIT_WAIT - (time.monotonic() - started)),
        )

    def lookup() -> list[dict[str, Any]]:
        found = [
            m
            for m in matches
            if not is_deleting({"root_index": m["root_index"], "rel_path": m["media"]["rel_path"]}, deleting)
            and not unfinished_local({"root_index": m["root_index"], "rel_path": m["media"]["rel_path"]}, torrents,
                                     save, done)
        ]
        owners = Attribution.load(state.db, torrents, save)
        admin = state.auth.is_admin(username)
        for item in found:
            owner = owners.owner(item.pop("root_index", None), item["media"]["rel_path"])
            item["added_by"] = owner if admin else "you" if owner == username else None  # pentest PT-7
        return found

    local = await asyncio.to_thread(lookup)
    if title.kind == "series":
        for item in local:
            item["subtitle_ready"] = False  # the partial answer never checks the download
    return {
        "local": local,
        **({"unfinished": unfinished} if unfinished else {}),
        "downloads": [],
        "downloads_error": None,
        "indexing": state.indexer.running,
        "checked_at": time.time(),
        "partial": True,
    }


async def _free_shelf(state: Any, username: str) -> dict[str, Any] | None:
    """Home's shelf of free films as this account sees it (day 36: within the person's level), or None."""
    free = await freefilms.shelf(state)
    if free and playeronly.asked():  # it fetches nothing: the ones already here
        here = [f for f in free["films"] if f["state"] == "ready"]
        free = {**free, "films": here} if here else None
    if free and ratings.restricted(state, username):
        films = ratings.only(state, username, free["films"])
        free = {**free, "films": films} if films else None
    return free


async def _with_free(state: Any, title: Title, result: dict[str, Any], username: str) -> dict[str, Any]:
    """Day 32 (docs/FREE-FILMS.md): a film on the free list says so, so Play can fetch it over HTTPS (no torrent, no
    VPN, no rights question: its licence is on the card), but only while the household has no films of its own and
    nothing is downloading for it (``freefilms.offer``). Any other title's answer is as it was.

    While no VPN has ever been set up, the answer also says so (``no_vpn``): Get & play can't fetch anything, so the
    title sheet says what is missing in place of a button that would end in a refusal (docs/NEWCOMER-TEST.md, finding
    3). An install that ever had a VPN never gets the key (``grab.never_set_up``), an outage of it or its
    container being recreated included.

    The store app and the demo (app/playeronly.py) are told what's in the library and nothing else: no downloads, and
    ``no_vpn`` in its own words."""
    if playeronly.asked():
        result = library.player_answer(result)
    if title.kind == "movie" and (offer := await freefilms.offer(state, title.id, result)) is not None:
        result = {**result, "free": offer}
    if playeronly.asked():
        return {**result, "no_vpn": {"words": grab.off_words(), "admin": False, "free": False}}
    if await grab.cannot_fetch(state):
        admin = state.auth.is_admin(username)
        result = {**result, "no_vpn": {"words": grab.VPN_OFF if admin else grab.VPN_MEMBER, "admin": admin,
                                       "free": await _free_shelf(state, username) is not None}}
    return result


AVAILABILITY_WAIT_MAX = 10.0  # s an availability ask may be held (Play asks for 1.1 s, then 2 s after a minute)
PLAN_WAIT = 3.0  # s the ready answer waits for a plan; a slower one is left to the player's own ask


@router.get("/availability/{kind}/{identity}")
async def availability(
    kind: TitleKind,
    identity: TitleId,
    request: Request,
    state: StateDep,
    session: SessionDep,
    hashes: str = Query("", max_length=1400, pattern=r"^[0-9a-fA-F,]*$"),
    library: bool = False,
    wait: float = Query(0, ge=0, le=AVAILABILITY_WAIT_MAX, allow_inf_nan=False),
    since: str = Query("", max_length=16, pattern=r"^[0-9a-f]*$"),
    plan: bool = False,
    hevc: bool = False,
) -> dict[str, object]:
    """What is playable now (local library) and what is downloading for this title.

    ``library=true`` answers from the library alone (``partial: true``, no downloads, no episode
    inventory) without waiting on qBittorrent, so the title sheet can show what you own at once.

    Play's wait (docs/PLAY-NOW.md "Day 2: hand-off"): ``since`` (the ``version`` of the answer the page has) with
    ``wait`` holds the ask until the answer changes or ``wait`` s pass (``watch.held_availability``). ``plan=true``
    adds ``plans``: per stream that can play now, what ``playback-info`` (``hevc``) and the resume point say, so the
    player starts without asking for them."""
    from app.watch import held_availability, note_play_wait, own_tracked

    ratings.require(state, session.username, identity)  # day 36
    # Day 27: what you own needs only the title's name (a show's episode inventory, the full answer, its list too).
    title = ((await title_soon(state, kind, identity, session.username))[0] if library or kind == "movie"
             else await state.entertainment.detail(kind, identity, account=session.username))
    if library:
        answer = await library_answer(state, title, session.username)
        return _offer_copy(state, await _with_free(state, title, answer, session.username))
    tracked = {h.lower() for h in hashes.split(",") if len(h) in (40, 64)}
    # Filtered once here (PT-5), for the answer and for the held ask's piece maps alike: a member's held ask no longer
    # makes the NAS read the piece map of a download that isn't theirs, or of a hash qBittorrent doesn't list.
    tracked = await own_tracked(state, tracked, session.username)
    if plan and race.enabled(state):
        # Day 27 (docs/GET-AND-PLAY.md "Day 27: racing copies from the press"): Play's own ask about a copy it just
        # added starts that press's race (app/race.py, CLEARSTREAM_RACE). A chooser Download is never asked this way.
        race.pressed(state, session.username, kind, identity, tracked)

    async def answer() -> dict[str, Any]:
        result = await title_availability(state, title, tracked, session.username, play=plan)
        if kind == "series":
            from app.routers.library import episode_inventory, summary

            episodes = episode_inventory(title, result["local"], result["downloads"])
            result.update(episodes=episodes, summary=summary(episodes))
        return result

    # Held asks are capped per account and for the server (pentest PT-11, docs/SECURITY.md "Day 3").
    result = await held_availability(state, answer, wait, since, tracked, account=session.username)
    if plan or wait:
        note_play_wait(state, session.username, result)  # Play's queued rescue by opaque id (PT-12, ``front``)
    if plan:
        result["plans"] = await handoff_plans(request=request, state=state, session=session, result=result, hevc=hevc)
    return _offer_copy(state, await _with_free(state, title, result, session.username))


def _offer_copy(state: Any, result: dict[str, Any]) -> dict[str, Any]:
    """Bugfinder #87 (docs/ANOTHER-COPY.md): whether the title page offers another copy (CLEARSTREAM_ANOTHER_COPY)."""
    from app.watch import another_copy_on

    return {**result, "another_copy": another_copy_on(state) and not playeronly.asked()}


async def handoff_plans(*, request: Request, state: Any, session: Any, result: dict[str, Any],
                        hevc: bool) -> dict[str, Any]:
    """For each download whose stream can play now (two at most), ``{"info": playback-info, "progress": the resume
    point}`` by media id: the player's first two asks, answered with the ready answer (docs/PLAY-NOW.md "Day 2:
    hand-off"). A plan that fails, says "unreadable", or takes longer than PLAN_WAIT is left out (the player asks
    for it as before); a slow one keeps running, so its probe is done when the player asks.

    Day 6 (docs/PLAY-NOW.md "Day 6: hand-off plans work again"): ``request`` is this ask's own, so the plan is what
    ``/api/media/{id}/playback-info`` would tell this browser (its User-Agent picks the Apple plan, day 5), for this
    account and ``hevc``. Every argument is passed by name: day 5 added ``request`` to ``playback_info`` and the
    positional call here raised for every plan, silently. A failed plan is now logged."""
    from app.routers.media import playback_info
    from app.routers.playback import position

    ids = list(dict.fromkeys(d["stream"]["media"]["id"] for d in result["downloads"]
                             if (d.get("stream") or {}).get("ready") and d["stream"].get("media")))[:2]
    if not ids:
        return {}

    async def one(media_id: int) -> dict[str, Any]:
        info, progress = await asyncio.gather(
            playback_info(media_id=media_id, request=request, state=state, session=session, hevc=hevc),
            asyncio.to_thread(position, media_id=media_id, state=state, session=session))
        return {"info": info, "progress": progress}

    tasks = {media_id: asyncio.ensure_future(one(media_id)) for media_id in ids}
    await asyncio.wait(tasks.values(), timeout=PLAN_WAIT)
    plans: dict[str, Any] = {}
    for media_id, task in tasks.items():
        if not task.done():
            # its probe still warms the cache; a failure after the answer is logged all the same
            task.add_done_callback(lambda t, media_id=media_id: _plan_failed(media_id, t))
            continue
        if not _plan_failed(media_id, task) and task.result()["info"].get("mode") not in {"unreadable", "failed"}:
            plans[str(media_id)] = task.result()
    return plans


def _plan_failed(media_id: int, task: asyncio.Future[Any]) -> bool:
    """Whether this hand-off plan raised (or was cancelled), logging a warning for one that raised: the player still
    asks for it itself, so a broken plan only made Play slower and was invisible until day 6. Only the media id and
    the exception's type are logged (its message may name a path)."""
    if task.cancelled():
        return True
    exc = task.exception()
    if exc is not None:
        log.warning("hand-off plan failed", extra={"media_id": media_id, "error": type(exc).__name__})
    return exc is not None


class SavedTitle(Title):
    added_at: float = 0  # when it was saved: the web app keeps "Recently added" order and Undo's place with it


@router.get("/watchlist", response_model=list[SavedTitle])
def watchlist(state: StateDep, session: SessionDep) -> list[SavedTitle]:
    with state.db.connect() as conn:
        rows = conn.execute(
            "SELECT payload, added_at FROM user_watchlist WHERE username=? ORDER BY added_at DESC LIMIT 1000",
            (session.username,),
        ).fetchall()
    scrub = state.entertainment.scrub  # saved payloads predate any "Wrong artwork" mark
    saved = [SavedTitle(**scrub(json.loads(row["payload"])), added_at=row["added_at"]) for row in rows]
    kept = ratings.only(state, session.username, saved, lambda t: t.id)  # day 36: My List within the person's level
    ratings.counted("watchlist", len(saved) - len(kept))
    return kept


def watchlist_stamp(state: Any, username: str) -> float:
    with state.db.connect() as conn:
        return recommend.account_stamp(conn, username)


@router.put("/watchlist/{kind}/{identity}", status_code=204, response_class=Response)
async def save_title(kind: TitleKind, identity: TitleId, state: StateDep, session: CsrfDep,
                     added_at: Annotated[float | None, Query(ge=0)] = None) -> Response:
    """Save a title. ``added_at`` (Undo after a removal) puts it back at its original place, never in the future."""
    ratings.require(state, session.username, identity)
    stamp = await asyncio.to_thread(watchlist_stamp, state, session.username)
    title = await state.entertainment.detail(kind, identity, account=session.username)
    payload = json.dumps(title.model_dump(context={"raw_poster": True}))

    def write() -> None:  # a worker thread: BEGIN IMMEDIATE froze the whole site for 7.4 s in a disk stall
        with state.db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            recommend.assert_account(conn, session.username, stamp)
            conn.execute(
                "INSERT INTO user_watchlist(username,title_id,kind,payload,added_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(username,title_id,kind) DO UPDATE SET payload=excluded.payload",
                (session.username, identity, kind, payload,
                 time.time() if added_at is None else min(added_at, time.time())),
            )
            conn.execute("UPDATE recommendation_slates SET created_at=0 WHERE username=?", (session.username,))
            conn.execute("COMMIT")

    async with recommend.account_lock(state, session.username):
        await asyncio.to_thread(write)
    readyahead.service(state).poke()  # fetch its opening soon if this account has ready-ahead on
    return Response(status_code=204)


@router.delete("/watchlist/{kind}/{identity}", status_code=204, response_class=Response)
async def remove_title(kind: TitleKind, identity: TitleId, state: StateDep, session: CsrfDep) -> Response:
    stamp = await asyncio.to_thread(watchlist_stamp, state, session.username)

    def write() -> None:  # a worker thread, like save_title's
        with state.db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            recommend.assert_account(conn, session.username, stamp)
            conn.execute(
                "DELETE FROM user_watchlist WHERE username=? AND title_id=? AND kind=?",
                (session.username, identity, kind),
            )
            conn.execute("UPDATE recommendation_slates SET created_at=0 WHERE username=?", (session.username,))
            conn.execute("COMMIT")

    async with recommend.account_lock(state, session.username):
        await asyncio.to_thread(write)
    await readyahead.service(state).forget(session.username, kind, identity)
    return Response(status_code=204)
