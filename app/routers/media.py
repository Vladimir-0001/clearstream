"""Indexed media library and HTTP Range streaming for in-browser playback."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import logging
import math
import mimetypes
import os
import re
import time
from collections.abc import AsyncIterator, Collection, Iterable
from contextvars import ContextVar
from email.utils import formatdate
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, ValidationInfo, field_validator, model_validator

from app import (
    channels,
    credits,
    diskguard,
    display,
    gpu,
    grab,
    greedy,
    health,
    jobs,
    language,
    partial,
    playeronly,
    previews,
    ratings,
    subtitles,
    titlepick,
    transcode,
    trickplay,
    vod,
    warmup,
)
from app.attribution import record_done
from app.deps import AdminCsrfDep, CsrfDep, SessionDep, StateDep, administers, require_session, session_token
from app.middleware import direct_port, lan_http
from app.paths import RangeNotSatisfiable, UnsafePathError, parse_range, safe_join
from app.qbit import ACCOUNT, QbitError, QbitUnavailable
from app.ratelimit import RateLimiter
from app.security import MEMBER_VIEW, display_client

router = APIRouter(prefix="/api/media", tags=["media"])
log = logging.getLogger(__name__)

CHUNK_SIZE = 256 * 1024
BROWSER_PLAYABLE = {"video/mp4", "video/webm", "video/ogg", "audio/mpeg", "audio/mp4", "audio/aac",
                    "audio/flac", "audio/ogg", "audio/wav"}
# Day 38 follow-up to #543: types no browser plays as a file (MPEG-TS needs remux). Without FFmpeg they can't play at
# all; other types still answer "direct" then (Chrome plays many MKVs as they are).
NEVER_DIRECT = {"video/mp2t"}
NO_FFMPEG_WORDS = "This server can’t play this file without FFmpeg. Ask the person who runs it to install FFmpeg."


class MediaItem(BaseModel):
    id: int
    title: str
    kind: str
    mime: str
    size: int
    mtime: float
    rel_path: str
    has_poster: bool
    browser_playable: bool


class MediaPage(BaseModel):
    items: list[MediaItem]
    total: int
    page: int
    page_size: int


def _item(row: object) -> MediaItem:
    r = dict(row)  # type: ignore[call-overload]
    return MediaItem(
        id=r["id"], title=r["title"], kind=r["kind"], mime=r["mime"], size=r["size"], mtime=r["mtime"],
        rel_path=r["rel_path"], has_poster=r["poster_rel_path"] is not None,
        browser_playable=r["mime"] in BROWSER_PLAYABLE,
    )


async def _downloading_for_others(state: StateDep, torrents: list[dict[str, Any]] | None = None) -> list[str]:
    """Library paths (root 0) of files still downloading (``watch.unfinished_local``): a member's media list leaves
    them out, as the Library page does (round-5 security review: the list showed everyone's in-progress downloads,
    with their release paths). An episode complete in a pack that fetches another stays, as there. Day 19:
    ``torrents``, qBittorrent's list a caller already has (``health._unreachable``); asked here when not given.
    Day 22, PT-75: without an answer, what was coming at qBittorrent's last one (``_coming_in_stall``; was nothing)."""
    from app.watch import finished_files, unfinished_local

    if torrents is None:
        try:
            torrents = await state.qbit.torrents()
        except QbitError:
            return await asyncio.to_thread(_coming_in_stall, state)
    save_root = state.settings.qbit_save_path
    prefixes = [rel.rstrip("/") for _digest, rel in _coming(state, torrents)]
    if not prefixes:
        return []

    def candidates() -> set[str]:
        found: set[str] = set()
        with state.db.connect() as conn:
            for rel in prefixes:
                found.update(r[0] for r in conn.execute(
                    "SELECT rel_path FROM media WHERE root_index = 0 AND (rel_path = ? OR substr(rel_path, 1, ?) = ?)",
                    (rel, len(rel) + 1, rel + "/")))
        return found

    paths = await asyncio.to_thread(candidates)
    done = await finished_files(state, torrents, paths)
    return sorted(p for p in paths if unfinished_local({"root_index": 0, "rel_path": p}, torrents, save_root, done))


@router.get("", response_model=MediaPage)
async def list_media(
    state: StateDep,
    session: SessionDep,
    q: str = Query("", max_length=200),
    kind: Literal["video", "audio"] | None = None,
    sort: Literal["recent", "title", "size"] = "recent",
    page: int = Query(1, ge=1, le=10_000),
    page_size: int = Query(24, ge=1, le=100),
) -> MediaPage:
    where, params = ["1=1"], []
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append("(title LIKE ? ESCAPE '\\' OR rel_path LIKE ? ESCAPE '\\')")
        params += [f"%{escaped}%", f"%{escaped}%"]
    if kind:
        where.append("kind = ?")
        params.append(kind)
    if not state.auth.is_admin(session.username) and (hidden := await _downloading_for_others(state)):
        where.append(f"NOT (root_index = 0 AND rel_path IN ({', '.join('?' * len(hidden))}))")
        params += hidden
    order = {"recent": "mtime DESC", "title": "title COLLATE NOCASE ASC", "size": "size DESC"}[sort]
    if ratings.restricted(state, session.username):
        where.append("kind = 'video'")  # review M3: music has no rating, so it is hidden as unrated (within_level)
        clause = " AND ".join(where)
        return await _level_page(state, session.username, clause, params, order, page, page_size)
    clause = " AND ".join(where)

    def read() -> tuple[int, list[Any]]:
        with state.db.connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM media WHERE {clause}", params).fetchone()[0]  # noqa: S608
            rows = conn.execute(
                f"SELECT * FROM media WHERE {clause} ORDER BY {order} LIMIT ? OFFSET ?",  # noqa: S608
                [*params, page_size, (page - 1) * page_size],
            ).fetchall()
        return total, rows

    total, rows = await asyncio.to_thread(read)
    return MediaPage(items=[_item(r) for r in rows], total=total, page=page, page_size=page_size)


LEVEL_SCAN_MAX = 5000  # files a person with a ratings level has checked per list; past it, files are left out
LEVEL_DESCRIBES = 8  # title matches at once for that check (``display.describe``: cached, local first)
LEVEL_TITLE_SECONDS = display.CACHE_SECONDS  # a file's matched title, as long as describe trusts its own (round 4)
# Round 3: each file's matched title, by (row id, path, mtime), kept as long as describe's own answer: a child's
# Library or TV page is a lookup per file, not a describe per file (``display.describe``'s own cache keeps 2,000 rows,
# fewer than the scan). Twice the scan, so a whole scan always fits.
_level_titles: dict[tuple[int, str, float], tuple[float, str | None]] = {}
_level_corrected = 0  # the corrected titles (``titlepick.generation``) _level_titles was made with


async def _level_page(state: Any, username: str, clause: str, params: list[Any], order: str, page: int,
                      page_size: int) -> MediaPage:
    """Day 36 review M3 (docs/PARENTAL.md): the catalog of files for a person with a ratings level (``level_rows``).
    The page and total are counted after that, so neither says what was left out."""
    kept = await level_rows(state, username, clause, params, order, "media")
    start = (page - 1) * page_size
    return MediaPage(items=[_item(r) for r in kept[start:start + page_size]], total=len(kept), page=page,
                     page_size=page_size)


async def level_rows(state: Any, username: str, clause: str, params: list[Any], order: str,
                     where: str) -> list[Any]:
    """The library rows matching ``clause`` that a person with a ratings level may see: each file's title matched
    (``display.describe``, as the player names it) and kept only within the level; unmatched is unrated, so hidden
    (fail closed). Only the newest ``LEVEL_SCAN_MAX`` files of the order are checked; files past it are left out (fail
    closed). Day 37 audit: the file catalog and Library health (``where``: the count's name) share it."""
    global _level_corrected
    from app.routers.library import cached_titles

    def read() -> list[Any]:
        with state.db.connect() as conn:
            return conn.execute(f"SELECT * FROM media WHERE {clause} ORDER BY {order} LIMIT ?",  # noqa: S608
                                [*params, LEVEL_SCAN_MAX]).fetchall()

    corrected = titlepick.generation()
    if _level_corrected != corrected:
        _level_titles.clear()
        _level_corrected = corrected
    rows = await asyncio.to_thread(read)
    now = time.monotonic()
    keys = [(int(r["id"]), str(r["rel_path"]), float(r["mtime"])) for r in rows]
    titles: dict[tuple[int, str, float], str | None] = {}
    misses = []
    for key, row in zip(keys, rows, strict=True):
        hit = _level_titles.get(key)
        if hit is not None and hit[0] > now - LEVEL_TITLE_SECONDS:
            titles[key] = hit[1]
        else:
            misses.append((key, row))
    found: list[tuple[str | None, float]] = []
    if misses:
        cached = await asyncio.to_thread(cached_titles, state)
        gate = asyncio.Semaphore(LEVEL_DESCRIBES)

        async def named(row: Any) -> tuple[str | None, float]:
            async with gate:
                title_id = (await display.describe(state, row, cached)).get("title_id")
            # Round 4 review: a describe-cache hit is up to CACHE_SECONDS old; the copy ages from describe's own stamp,
            # so a match is never trusted past ten minutes in all (docs/PARENTAL.md), not twenty.
            return title_id, min(now, display.described_at(row) or now)

        found = await asyncio.gather(*(named(row) for _key, row in misses))
    # A title was corrected meanwhile, during the read alone too: the level goes by the new one.
    if titlepick.generation() != corrected:
        return await level_rows(state, username, clause, params, order, where)
    for (key, _row), (title_id, stamp) in zip(misses, found, strict=True):
        titles[key] = title_id
        _level_titles[key] = (stamp, title_id)
    for stale in list(_level_titles)[:max(0, len(_level_titles) - 2 * LEVEL_SCAN_MAX)]:
        _level_titles.pop(stale, None)
    keep = ratings.keeper(state, username)
    kept = [r for key, r in zip(keys, rows, strict=True) if keep(titles[key])]
    ratings.counted(where, len(rows) - len(kept))
    return kept


@router.post("/reindex", status_code=status.HTTP_202_ACCEPTED)
async def reindex(state: StateDep, session: AdminCsrfDep) -> dict[str, str]:
    """A full library scan is server maintenance: administrator only (members' downloads are picked up on their own).
    Day 27 (PT-94): logged in the activity log (one that was already running isn't a new scan)."""
    if state.indexer.running:
        return {"status": "already_running"}
    task = asyncio.create_task(asyncio.to_thread(state.indexer.scan))
    _background.add(task)  # keep a strong reference until done
    task.add_done_callback(_finish)
    # After the scan is under way: no await between the check above and starting it
    await asyncio.to_thread(record_done, state.db, session.username, "started-a-library-scan", "")
    return {"status": "started"}


_background: set[asyncio.Task[object]] = set()
_caption_tasks: set[asyncio.Task[None]] = set()


BACKGROUND_DRAIN = 2.0  # seconds the shutdown gives this module's background work before cancelling it


async def drain_background(wait: float = BACKGROUND_DRAIN) -> None:
    """Shutdown (day 27 review n1; ``main.lifespan``, before qBittorrent and the database close): this module's
    background work (a player's resume, a file warm-up, a scan's wait) gets up to ``wait`` s to end, then is cancelled.
    Before, a resume left running could reach a closed qBittorrent client and log a failure for nothing."""
    pending = list(_background)
    if pending:
        _done, left = await asyncio.wait(pending, timeout=wait)
        for task in left:
            task.cancel()
        await asyncio.gather(*left, return_exceptions=True)
    # Drain producers first. A late find can offer a new probe while the regular
    # tasks above are finishing. Cancel the outer jobs so their children reap ffprobe.
    for jobs_left in (_ahead_tasks.values(), _caption_tasks):
        active = [t for t in jobs_left if t.get_loop() is asyncio.get_running_loop()]
        for job in active:
            job.cancel()
        await asyncio.gather(*active, return_exceptions=True)


def _finish(task: asyncio.Task[object]) -> None:
    _background.discard(task)
    if not task.cancelled():
        task.exception()  # consume; failures are already logged by the indexer


# Resolving a library path walks every component on the NAS disk (realpath, then is_file); on the NTFS downloads
# mount that took 1.9 s. Each Play makes several requests for the same file, so keep the answer briefly.
RESOLVE_TTL = 60.0
_resolved: dict[tuple[str, str], tuple[float, Path]] = {}


def forget_resolved(root: Path, rel_paths: Iterable[str]) -> None:
    """Evict deleted download paths from ``_resolved`` so ``_resolve`` never serves a stale path to ffprobe."""
    base = str(root)
    for rel in rel_paths:
        _resolved.pop((base, rel), None)


def _missing_on_live_root(path: Path, root: Path) -> bool:
    """True only when ``path`` is genuinely absent on a healthy, answering root (never on a dropped drive / EIO)."""
    try:
        if path.is_file():
            return False
    except OSError:
        return False
    return _root_answers(root)



def _root_answers(root: Path) -> bool:
    """A media root that is there and lists something: an unmounted drive leaves an empty folder (or none, or an I/O
    error), the library's own sign of a drive that dropped (app/indexer.py)."""
    try:
        with os.scandir(root) as entries:
            return next(entries, None) is not None
    except OSError:
        return False

def _resolve(state: StateDep, media_id: int, *, poster: bool = False, scan: bool = False,
             ) -> tuple[Path, dict[str, object]]:
    """``scan``: the row also carries ``scan_status``/``scan_result``, Library health's current bad verdict, if any
    (``health.SCAN_JOIN``, day 42 follow-up), read in the same query."""
    with state.db.connect() as conn:
        row = conn.execute(
            f"SELECT m.*, h.status AS scan_status, h.result AS scan_result FROM media m {health.SCAN_JOIN} "  # noqa: S608
            "WHERE m.id = ?" if scan else "SELECT * FROM media WHERE id = ?", (media_id,)).fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Media not found")
    r = dict(row)
    roots = state.settings.media_roots
    if r["root_index"] >= len(roots):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Media root no longer configured")
    rel = r["poster_rel_path"] if poster else r["rel_path"]
    if rel is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No poster for this item")
    key = (str(roots[r["root_index"]]), str(rel))
    hit = _resolved.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1], r
    try:
        path = safe_join(roots[r["root_index"]], rel)
    except UnsafePathError as exc:
        log.warning("unsafe media path rejected", extra={"media_id": media_id, "reason": str(exc)})
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Media not found") from exc
    try:
        there = path.is_file()
    except OSError:  # a dead mount (ENOTCONN, EIO)
        there = False
    if not there:
        _resolved.pop(key, None)
        if not _root_answers(roots[r["root_index"]]):
            # Day 31 (the merge desk's review of the Play P0): a drive that dropped is not a missing file. A 404
            # sent the web player to fetch a fresh copy of something still on the NAS; a 503 says try again.
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                                "Your library drive isn’t answering. Try again soon.", headers={"Retry-After": "30"})
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File is missing; try re-indexing")
    if len(_resolved) > 4096:
        _resolved.clear()
    _resolved[key] = (time.monotonic() + RESOLVE_TTL, path)
    return path, r


# Pentest PT-13 (day 4, docs/SECURITY.md "Day 4: PT-13"): every per-id route answered for any file, so a member could
# read the release path, follow the progress of, and stream another account's download in progress, which their media
# list and availability hide. A member now reaches a file still downloading (``watch.unfinished_local``, the Library
# page's rule) only when they added or joined that download (a ``submissions`` row, as ``took_part``), when their own
# availability answer handed them its id (``hand_media``: Play on a title someone else is fetching streams that
# download without joining it), or when they have a resume point on it (Continue watching). Anything else answers the
# same 404 as an id that names nothing. Finished library files and the administrator are unchanged.
HANDED_SECONDS = 6 * 3600.0  # a handed id stays open this long after its last use (a long film, paused, resumed)
HANDED_IDS = 256  # per account (a season pack's answer hands one id per episode)


def hand_media(state: Any, username: str, ids: Iterable[int]) -> None:
    """This member's availability answer carried these media ids (the files Play streams)."""
    handed: dict[str, dict[int, float]] | None = getattr(state, "_handed_media", None)
    if handed is None:
        handed = state._handed_media = {}
    now = time.monotonic()
    mine = {i: until for i, until in handed.get(username, {}).items() if until > now}
    mine.update(dict.fromkeys((int(i) for i in ids), now + HANDED_SECONDS))
    handed[username] = dict(sorted(mine.items(), key=lambda kv: kv[1])[-HANDED_IDS:])


def _handed(state: Any, username: str, media_id: int) -> bool:
    mine = (getattr(state, "_handed_media", None) or {}).get(username, {})
    if mine.get(media_id, 0.0) <= time.monotonic():
        return False
    mine[media_id] = time.monotonic() + HANDED_SECONDS  # in use: kept while it is played
    return True


def _member_of(state: Any, username: str, media_id: int, hashes: list[str]) -> bool:
    """The account added or joined one of these downloads, or has a resume point on the file.

    Pentest PT-57 (day 17, docs/SECURITY.md "PT-57"): not a point first saved while qBittorrent didn't answer
    (``provisional``, ``playback.save``: the check opened every file then), nor Hide's 0:00 placeholder (duration 0,
    ``playback.dismiss``: it keeps a card away and never needed to open anything). Either kept another account's
    download open for good."""
    marks = ", ".join("?" * len(hashes))
    with state.db.connect() as conn:
        return conn.execute(
            f"SELECT 1 FROM submissions WHERE username = ? AND lower(info_hash) IN ({marks}) "  # noqa: S608
            "UNION ALL SELECT 1 FROM user_playback WHERE username = ? AND media_id = ? AND duration > 0 "
            "AND provisional = 0 LIMIT 1",
            (username, *hashes, username, media_id)).fetchone() is not None


# Day-4 review: every per-id route (each segment, each /stream range) waited on qBittorrent here. A hung one now costs
# at most QBIT_WAIT_SECONDS (then open, as when it is down), and a file found in no unfinished download is not asked
# about again for FINISHED_MEDIA_SECONDS while its indexed size and mtime stay the same (a download writing it again
# changes them at the next scan).
QBIT_WAIT_SECONDS = 0.5
# Day 23: when this request's access check began asking qBittorrent; playback-info's PLAYBACK_QBIT_WAIT counts from it.
ACCESS_ASKED: ContextVar[float | None] = ContextVar("access_asked", default=None)
FINISHED_MEDIA_SECONDS = 300.0
FINISHED_MEDIA_IDS = 4096


def _known_finished(state: Any, row: dict[str, object]) -> bool:
    kept = (getattr(state, "_finished_media", None) or {}).get(int(row["id"]))  # type: ignore[call-overload]
    return kept is not None and kept[1] > time.monotonic() and kept[0] == (row["size"], row["mtime"])


def _engine_quiet(state: Any) -> bool:
    """The opening engine's list hasn't answered (``EngineRouter.engine_answered``; a bare qBittorrent: never)."""
    return not getattr(getattr(state, "qbit", None), "engine_answered", True)


def _engine_unsure(state: Any, row: dict[str, object] | None = None, path: Path | None = None) -> bool:
    """Day 47 (docs/STREAMING.md "Day 47: a download the engine stops listing"): the opening engine's list hasn't
    answered (since this app started, or lately) and this library file has few blocks on disk (``health
    .not_downloaded``): no download listing it then says nothing about it being finished. After an app restart with
    the engine down or slow, its downloads were in no list, and a half-written film was marked finished (in memory and
    in ``media_finished`` for 30 days). Round 3: few blocks is only a suspicion (a share, FUSE or a compressing disk
    can report them for a whole file), so this only holds back a new mark and makes playback-info say "not known yet"
    while the engine is silent; it never drops or refuses a kept one (``_unwritten``). Blocking (a stat), and only
    while the engine is unanswered."""
    if not _engine_quiet(state):
        return False
    if path is None:
        return row is not None and _few_blocks(state, row)
    return health.not_downloaded(path)


def _few_blocks(state: Any, row: dict[str, object]) -> bool:
    """This downloads-folder (root 0) library file has few blocks allocated on disk (``health.not_downloaded``): a
    suspicion only. False for another root or a path that can't be read. Blocking (a stat)."""
    if row.get("root_index") != 0:
        return False
    try:
        path = Path(state.settings.media_roots[0]) / str(row["rel_path"])
    except (AttributeError, IndexError, KeyError, TypeError):
        return False
    return health.not_downloaded(path)


UNWRITTEN_PROOF = ("unreadable", "bad")  # health's never-downloaded rule (app/health.py: a real read failed + sparse)


def _unwritten(state: Any, row: dict[str, object]) -> bool:
    """Day 47, round 2: this downloads-folder library file is mostly never written, whatever any download list says:
    it is never marked finished, and a kept mark goes (a mark never wins over an unwritten file). Round 3: few blocks
    (``_few_blocks``) is only a suspicion, since a network share, FUSE/mergerfs or a compressing or deduplicating disk
    can report few or 0 blocks for a whole file. It also needs a second proof, health's never-downloaded rule: a real
    read of this same file (``media_health``, same id and path) came back unreadable or bad. Without one the file
    counts as whole, as before day 47. Blocking (a stat, then one indexed read only when the blocks are few)."""
    if row.get("id") is None or not _few_blocks(state, row):
        return False
    try:
        with state.db.connect() as conn:
            hit = conn.execute("SELECT status FROM media_health WHERE media_id = ? AND rel_path = ?",
                               (int(row["id"]), str(row["rel_path"]))).fetchone()  # type: ignore[call-overload]
    except Exception:  # noqa: BLE001 - no proof read: whole, as before day 47
        return False
    return hit is not None and hit["status"] in UNWRITTEN_PROOF


def _drop_finished(state: Any, media_id: int, *, kick: bool = True) -> None:
    """Day 47, round 2: a live "still downloading" answer (a download listing this file unfinished) or an unwritten
    file: this one id's finished marks go, the memory now and its own ``media_finished`` row in the background (one
    targeted delete, never a bulk one). Once per mark: an id dropped already this run and not written since asks no
    second delete. Thread-safe enough to call from a worker thread (outside the loop the delete runs there)."""
    (getattr(state, "_finished_media", None) or {}).pop(media_id, None)
    (getattr(state, "_finished_pending", None) or {}).pop(media_id, None)
    written = getattr(state, "_finished_written", None) or {}
    dropped: set[int] | None = getattr(state, "_finished_dropped", None)
    if dropped is None:
        dropped = state._finished_dropped = set()
    if media_id in dropped and written.pop(media_id, None) is None:
        return
    written.pop(media_id, None)
    if len(dropped) >= 16 * FINISHED_MEDIA_IDS:
        dropped.clear()
    dropped.add(media_id)
    drops: set[int] | None = getattr(state, "_finished_drops", None)
    if drops is None:
        drops = state._finished_drops = set()
    drops.add(media_id)
    if kick:  # (the writer itself, already draining: no nested run)
        _kick_writer(state)


def _finished_seen(state: Any, row: dict[str, object], *, keep: bool = True) -> None:
    """qBittorrent found this library file in no unfinished download: kept in memory, and (``keep``) in the
    database. ``keep`` False for a sighting read back from the database, whose age must not be renewed."""
    kept: dict[int, tuple[tuple[object, object], float]] | None = getattr(state, "_finished_media", None)
    if kept is None:
        kept = state._finished_media = {}
    if len(kept) >= FINISHED_MEDIA_IDS:
        kept.clear()
    kept[int(row["id"])] = ((row["size"], row["mtime"]), time.monotonic() + FINISHED_MEDIA_SECONDS)  # type: ignore[call-overload]
    if keep:
        _keep_finished(state, [row])


# Day-17 review (docs/SECURITY.md "PT-57"): during a stall PT-57 kept a member's file open, listed or "sure" only while
# the 5-minute memory above knew it finished, so one slow answer after five quiet minutes, or any outage over five
# minutes, dropped every member's "Next: S2 E4" card and made a first point on a long-finished film provisional. A
# finished sighting is now kept in the database too (``media_finished``: the file's id, path, size and mtime as
# qBittorrent last cleared it), written at most once a day a file, in the background, batched, never at a request's
# cost. Only a stall reads it (``_finished_kept``), for FINISHED_KEPT_SECONDS, and only while the indexed file is the
# one cleared: a download writing it again changes its size and mtime at the next scan, and removing a download
# deletes its rows (ON DELETE CASCADE).
FINISHED_KEPT_SECONDS = 30 * 86400.0
FINISHED_REWRITE_SECONDS = 86400.0
FINISHED_WRITE_ROWS = 500  # rows per write transaction (the Library records a whole downloads folder at once)


def _keep_finished(state: Any, rows: Iterable[dict[str, object]]) -> None:
    """Queue these finished sightings (root-0 library rows) for ``media_finished``; skips one written lately."""
    written: dict[int, tuple[tuple[str, int, float], float]] | None = getattr(state, "_finished_written", None)
    if written is None:
        written = state._finished_written = {}
    pending: dict[int, tuple[str, int, float, float]] | None = getattr(state, "_finished_pending", None)
    if pending is None:
        pending = state._finished_pending = {}
    now = time.time()
    for row in rows:
        stamp = (str(row["rel_path"]), int(row["size"]), float(row["mtime"]))  # type: ignore[call-overload]
        hit = written.get(media_id := int(row["id"]))  # type: ignore[call-overload]
        if hit is not None and hit[0] == stamp and now - hit[1] < FINISHED_REWRITE_SECONDS:
            continue
        if len(written) >= 16 * FINISHED_MEDIA_IDS:
            written.clear()
        written[media_id] = (stamp, now)
        pending[media_id] = (*stamp, now)
        (getattr(state, "_finished_drops", None) or set()).discard(media_id)
        (getattr(state, "_finished_dropped", None) or set()).discard(media_id)
    if pending:
        _kick_writer(state)


def _kick_writer(state: Any) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:  # outside the event loop (a thread, a test): written now
        _write_finished(state)
        return
    writer: asyncio.Future[Any] | None = getattr(state, "_finished_writer", None)
    if writer is None or writer.done():
        _start_writer(state, loop)


def _start_writer(state: Any, loop: asyncio.AbstractEventLoop) -> None:
    task = loop.create_task(asyncio.to_thread(_write_finished, state))
    # a sighting queued as the thread finished its last batch: written by the next one
    task.add_done_callback(lambda _done: _start_writer(state, loop)
                           if getattr(state, "_finished_pending", None) or getattr(state, "_finished_drops", None)
                           else None)
    state._finished_writer = task


def _write_finished(state: Any) -> None:
    """Drain the queued sightings into ``media_finished``. A busy database drops a batch (logged): its files are
    queued again at their next sighting, and the 5-minute memory still holds them. Day 47, round 2: a sighting of a
    file mostly never written on disk (``_unwritten``: every writer, the Library's whole-folder record and playback's
    later check too) is not written; its id's row is deleted instead (``_drop_finished``), as are queued drops."""
    pending: dict[int, tuple[str, int, float, float]] = getattr(state, "_finished_pending", None) or {}
    while pending or getattr(state, "_finished_drops", None):
        _delete_finished(state)
        batch = []
        while pending and len(batch) < FINISHED_WRITE_ROWS:
            media_id, (rel_path, size, mtime, seen_at) = pending.popitem()
            sighting = {"id": media_id, "root_index": 0, "rel_path": rel_path}
            if _unwritten(state, sighting):
                _drop_finished(state, media_id, kick=False)
                continue
            if _engine_unsure(state, sighting):  # round 3: a suspicion holds back a new row (requeued)
                (getattr(state, "_finished_written", None) or {}).pop(media_id, None)
                continue
            batch.append((rel_path, size, mtime, seen_at, media_id))
        if not batch:
            continue
        try:
            with state.db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.executemany(  # a row the index removed meanwhile is skipped (no media row: nothing inserted)
                    "INSERT INTO media_finished(media_id, rel_path, size, mtime, seen_at) "
                    "SELECT id, ?, ?, ?, ? FROM media WHERE id = ? ON CONFLICT(media_id) DO UPDATE SET "
                    "rel_path=excluded.rel_path, size=excluded.size, mtime=excluded.mtime, seen_at=excluded.seen_at",
                    batch)
                conn.execute("COMMIT")
        except Exception as exc:  # noqa: BLE001 - a busy disk: never a request's error
            written = getattr(state, "_finished_written", None) or {}
            for *_stamp, media_id in batch:
                written.pop(media_id, None)
            log.info("finished sightings not kept", extra={"rows": len(batch), "error": repr(exc)[:200]})


def _delete_finished(state: Any) -> None:
    """The queued ``_drop_finished`` ids' own ``media_finished`` rows, deleted by id (never a bulk delete). A busy
    database keeps them queued for the writer's next run."""
    drops: set[int] = getattr(state, "_finished_drops", None) or set()
    ids = []
    while drops and len(ids) < FINISHED_WRITE_ROWS:
        ids.append(drops.pop())
    if not ids:
        return
    try:
        with state.db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany("DELETE FROM media_finished WHERE media_id = ?", [(i,) for i in ids])
            conn.execute("COMMIT")
    except Exception as exc:  # noqa: BLE001 - a busy disk: never a request's error; the next sighting asks again
        dropped = getattr(state, "_finished_dropped", None) or set()
        for media_id in ids:
            dropped.discard(media_id)
        log.info("finished marks not dropped", extra={"rows": len(ids), "error": repr(exc)[:200]})


def _finished_kept(state: Any, rows: Iterable[dict[str, object]], *, any_age: bool = False) -> set[int]:
    """The ids among these library rows that qBittorrent cleared as finished within FINISHED_KEPT_SECONDS (with
    ``any_age``, ever: a stall with no answer since the start), while their indexed path, size and mtime are still
    the ones cleared (blocking: call it in a thread)."""
    found = {int(r["id"]): (str(r["rel_path"]), int(r["size"]), float(r["mtime"]))  # type: ignore[call-overload]
             for r in rows if r["root_index"] == 0}
    if not found:
        return set()
    marks = ",".join("?" * len(found))
    with state.db.connect() as conn:
        kept = conn.execute(f"SELECT media_id, rel_path, size, mtime FROM media_finished WHERE seen_at >= ? "  # noqa: S608
                            f"AND media_id IN ({marks})",
                            (0.0 if any_age else time.time() - FINISHED_KEPT_SECONDS, *found)).fetchall()
    matched = {int(k["media_id"]) for k in kept
               if found.get(int(k["media_id"])) == (str(k["rel_path"]), int(k["size"]), float(k["mtime"]))}
    # Day 47, round 2: a kept mark never wins over a file mostly never written (one already kept for 30 days too):
    # not finished, and its own row goes (``_drop_finished``)
    unwritten = {i for i in matched if _unwritten(state, {"id": i, "root_index": 0, "rel_path": found[i][0]})}
    for media_id in unwritten:
        _drop_finished(state, media_id)
    return matched - unwritten


def _own_download(state: Any, username: str, rows: Iterable[dict[str, object]]) -> set[int]:
    """Day-17 review: the ids among these library rows inside a download this account added or joined, by where
    qBittorrent said that download landed (``submissions.rel_path``, recorded by ``attribution``), since qBittorrent
    isn't there to say which download holds a file (``_member_of`` asks by hash). Not by the submission's name: a
    magnet's name is the member's to choose. Blocking. For lists during a stall only, which open every file anyway;
    never for whether a point is provisional."""
    found = {int(r["id"]): str(r["rel_path"]) for r in rows if r["root_index"] == 0}
    if not found:
        return set()
    with state.db.connect() as conn:
        paths = [str(p[0]).rstrip("/") for p in conn.execute(
            "SELECT DISTINCT rel_path FROM submissions WHERE username = ? AND rel_path IS NOT NULL", (username,))]
    return {i for i, rel in found.items() if any(p and (rel == p or rel.startswith(p + "/")) for p in paths)}


# Pentest PT-14 (day 5, docs/SECURITY.md "Day 5: PT-14"): the two 404s were byte-identical but not time-identical.
# An id that names nothing stopped after the row lookup, a hidden download went on to qBittorrent and a second query
# (about 0.7 ms more over localhost), so a member could count hidden ids by timing. A missing id now takes every step
# a hidden one does, in the same order: it is checked as a file in the first download still coming (most releases
# are folders, so the finished-files check asks about that download as it would for a hidden file of it), then the
# hand-out and the membership query on that download's hash, and the same 404 at the end. With nothing downloading
# there is nothing hidden to tell apart; the query then runs on a hash nothing has (the same rows are read).
NO_HASH = "-"


# Pentest PT-60 (day 18, docs/SECURITY.md "Day 18"): a download's folder isn't proof that a file is that download's.
# A member's magnet named (``dn=``) like another account's pack folder sat in qBittorrent with that folder as its
# content path, so it "held" every episode still coming in the pack and opened them all to the member, for good once
# they saved a resume point. A download now opens a file to the account that added or joined it only when
# qBittorrent's file list for that download names the file (a single-file download: its content path is the file).
# The list is kept per download while its progress, state and folder read the same, for at most FILES_SECONDS
# (``watch._finished_in``'s rule; the qBittorrent read itself is shared with it for a second), each account's own
# (day 27).
FILES_SECONDS = 30.0
FILES_KEPT = 256  # downloads


async def _lists_file(state: Any, raw: dict[str, Any], rel_path: str, save_root: str) -> bool | None:
    """Whether this download's own files include this library path; None when qBittorrent can't say."""
    from app.watch import _file_rel, _relative, keep_look

    if _relative(str(raw.get("content_path") or ""), save_root, str(raw.get("name", ""))).rstrip("/") == rel_path:
        return True
    digest = str(raw.get("hash", "")).lower()
    key = (ACCOUNT.get(), digest)  # this account's own looks (day 27, watch.keep_look)
    stamp = (float(raw.get("progress", 0) or 0), str(raw.get("state") or ""), str(raw.get("save_path") or ""))
    kept: dict[tuple[str | None, str], tuple[float, tuple[float, str, str], frozenset[str]]] | None = getattr(
        state, "_files_cache", None)
    if kept is None:
        kept = state._files_cache = {}
    entry = kept.get(key)
    if entry is None or entry[1] != stamp or time.monotonic() - entry[0] >= FILES_SECONDS:
        try:
            files = await state.qbit.files(digest)
        except QbitError:
            return None
        entry = (time.monotonic(), stamp, frozenset(r for f in files if (r := _file_rel(raw, f, save_root))))
        keep_look(kept, key, entry, FILES_KEPT)
    return rel_path in entry[2]


async def _owning(state: Any, torrents: list[dict[str, Any]], holders: list[str], rel_path: str) -> list[str]:
    """The holders (downloads whose folder holds this path) whose own files include it (PT-60). One qBittorrent
    can't list counts only while it is the only holder: no other download then shares the folder.

    Day 19 (PT-62/PT-63, docs/SECURITY.md "Day 19: security"): two downloads can list the same file (a crafted one
    named like another's pack, landed by a name libtorrent rewrites or after a restart dropped its metadata check).
    Only the first added (qBittorrent's ``added_on``) owns it: a later one writes over files that were already
    someone's. One that can't say and was added no later than the first that lists it leaves the file nobody's."""
    save_root = state.settings.qbit_save_path
    by_hash = {str(raw.get("hash", "")).lower(): raw for raw in torrents}
    found = await asyncio.gather(*(_lists_file(state, by_hash[d], rel_path, save_root) for d in holders))
    if len(holders) == 1:
        return [d for d, yes in zip(holders, found, strict=True) if yes is not False]

    listing = [(d, yes, float(by_hash[d].get("added_on", 0) or 0)) for d, yes in zip(holders, found, strict=True)
               if yes is not False]
    first = min((at for *_, at in listing), default=0.0)
    earliest = [(d, yes) for d, yes, at in listing if at == first]  # added in the same second: each as first
    return [d for d, _ in earliest] if all(yes for _, yes in earliest) else []


async def _cleared(state: Any, row: dict[str, object], *, any_age: bool = False) -> bool:
    """``_finished_kept`` for one row, off the event loop; False when the database can't say."""
    try:
        return bool(await asyncio.to_thread(_finished_kept, state, [row], any_age=any_age))
    except Exception as exc:  # noqa: BLE001 - a busy database: not known finished (fail closed)
        log.info("finished sightings unreadable", extra={"media_id": row["id"], "error": repr(exc)[:200]})
        return False


def _media_row_or_none(state: Any, media_id: int) -> dict[str, object] | None:
    with state.db.connect() as conn:
        row = conn.execute("SELECT * FROM media WHERE id = ?", (media_id,)).fetchone()
    return None if row is None else dict(row)


# Day 22, PT-75 (docs/SECURITY.md "Day 22: security"): during a qBittorrent stall PT-13 failed open. A member's list
# named another account's hidden download, and its playback-info and /stream bytes answered, for as long as qBittorrent
# took longer than QBIT_WAIT_SECONDS (a host disk stall: up to 29 s). Now a stall decides by qBittorrent's last answer
# (``_coming``): pieces only arrive and nothing is added or removed while it doesn't answer, so a file still coming
# then is taken as still coming until qBittorrent says otherwise, however long that takes. With no answer since the
# start, a file inside any recorded download's folder (``submissions.rel_path``) is taken as coming (fail closed).
# Either way a file qBittorrent lately cleared as finished (``_cleared``), handed to this member, theirs, or with
# their resume point stays open, as with an answer.
# Day-22 review (SHOULD-1/SHOULD-3): the last answer is kept from every full list the qBittorrent client receives
# (``remember_coming``, its ``on_torrents``), the administrator's and the background services' included; was only a
# member's request path, so after a restart a finished film another account added through Get & play was shut until
# a member's request happened to ask. And never from a caller's list (a partial one would overwrite what's coming).
# With nothing known, a finished sighting of any age whose (path, size, mtime) still match keeps a file open: a file
# written since (a new download in the same place) has a new mtime.


def _coming(state: Any, torrents: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """(info hash, library path) of each unfinished download in this answer."""
    from app.watch import _relative, parked

    save_root = state.settings.qbit_save_path
    # A magnet still fetching its details has written nothing, so it holds no file (and PT-71's 1,200 cost no parse).
    return [(str(raw.get("hash", "")).lower(), rel) for raw in torrents
            if (float(raw.get("progress", 0) or 0) < 1 or parked(raw))
            and raw.get("state") not in ("metaDL", "forcedMetaDL")
            and (rel := _relative(str(raw.get("content_path") or ""), save_root, str(raw.get("name", ""))))
            and rel != "."]


def remember_coming(state: Any, torrents: list[dict[str, Any]]) -> None:
    """``QbitClient.on_torrents``: qBittorrent's full answer, kept as the last one for a stall (PT-75)."""
    state._coming_known = _coming(state, torrents)


def _inside(rel_path: str, folder: str) -> bool:
    return rel_path == folder or rel_path.startswith(folder.rstrip("/") + "/")


def _recorded_folders(conn: Any) -> list[tuple[str, str | None]]:
    """Every recorded download's folders, with its account: where qBittorrent said it landed (``submissions.rel_path``)
    and its name (where it may land; the adder's to choose)."""
    rows = conn.execute("SELECT DISTINCT rel_path, name, username FROM submissions").fetchall()
    return [(str(folder), r["username"]) for r in rows for folder in (r["rel_path"], r["name"])
            if folder and str(folder).strip("/.")]


def _stall_holders(state: Any, username: str, rel_path: str) -> tuple[list[str], bool, bool]:
    """Without an answer: (hashes of the downloads holding ``rel_path`` at qBittorrent's last answer, whether it is
    ``username``'s own download, whether it may be coming). With an answer since the start, coming only inside what
    was coming then. With none, a file inside any recorded download (where it landed, or its name) may be (fail
    closed); a file in none stays open (a finished film played in an outage, day 17). It is theirs when their
    recorded downloads hold it and no other account's does: a name is the adder's to choose (PT-60). Blocking."""
    known: list[tuple[str, str]] | None = getattr(state, "_coming_known", None)
    if known is not None:
        holders = [digest for digest, rel in known if _inside(rel_path, rel)]
        return holders, False, bool(holders)
    with state.db.connect() as conn:
        around = {account for folder, account in _recorded_folders(conn)
                  if _inside(rel_path, str(folder).rstrip("/"))}
    return [], around == {username}, bool(around)


def _coming_in_stall(state: Any) -> list[str]:
    """``_downloading_for_others`` without an answer (PT-75): the library paths inside what was coming at
    qBittorrent's last answer (with none since the start, inside any recorded download), less the files it lately
    cleared as finished (``_finished_kept``'s rule). Blocking."""
    known: list[tuple[str, str]] | None = getattr(state, "_coming_known", None)
    with state.db.connect() as conn:
        folders = {rel.rstrip("/") for _digest, rel in known} if known is not None else {
            folder.rstrip("/") for folder, _account in _recorded_folders(conn)}
        rows = [dict(r) for rel in folders if rel for r in conn.execute(
            "SELECT id, root_index, rel_path, size, mtime FROM media WHERE root_index = 0 "
            "AND (rel_path = ? OR substr(rel_path, 1, ?) = ?)", (rel, len(rel) + 1, rel + "/"))]
    cleared = _finished_kept(state, rows, any_age=known is None)
    return sorted({str(r["rel_path"]) for r in rows if int(r["id"]) not in cleared})


async def _hidden_in_stall(state: Any, username: str, media_id: int, row: dict[str, object] | None,
                           unsure: list[int] | None) -> bool:
    """``_hidden_from`` when qBittorrent didn't answer (PT-75). An open file's id goes to ``unsure`` as before (PT-57:
    a resume point first saved now is provisional), unless it was handed or cleared as finished (day-17 review)."""
    if row is None:
        return True
    if _handed(state, username, media_id):
        return False
    if await _cleared(state, row, any_age=getattr(state, "_coming_known", None) is None):
        _finished_seen(state, row, keep=False)
        return False
    try:
        holders, own, coming = await asyncio.to_thread(_stall_holders, state, username, str(row["rel_path"]))
        if coming:  # theirs: their recorded download holds it, or they added or joined a holder, or a resume point
            coming = not own and not await asyncio.to_thread(
                _member_of, state, username, media_id, holders or [NO_HASH])
    except Exception as exc:  # noqa: BLE001 - a busy database: not known as theirs (fail closed)
        log.info("stall check unreadable", extra={"media_id": media_id, "error": repr(exc)[:200]})
        coming = True
    if coming:
        return True
    if unsure is not None:
        unsure.append(media_id)
    return False


async def _hidden_from(state: Any, username: str, media_id: int, row: dict[str, object] | None, *,
                       unsure: list[int] | None = None, torrents: Any = ..., late: float | None = None) -> bool:
    """Whether this member may not reach this id: a library file still downloading that isn't theirs, or (``row``
    None) an id that names nothing, found by the same steps (PT-14). A file open only because qBittorrent didn't
    answer has its id added to ``unsure`` (PT-57). Day 18: ``torrents``, qBittorrent's list a caller already has
    (None: it didn't answer), so a list of points asks once (``playback._continue_watching``); asked here when not
    given, with the same wait. Day 22, PT-75: without an answer, by qBittorrent's last one (``_hidden_in_stall``).
    ``late``: seconds in all the file lists get when the list answered and the stall rule would shut the id (the
    per-id route's, ``media_access``; a list of ids keeps QBIT_WAIT_SECONDS)."""
    if row is not None and (row["root_index"] != 0 or _known_finished(state, row)):
        return False
    asked = torrents is ...
    started = time.monotonic()
    look = None
    try:
        if asked:
            torrents = await asyncio.wait_for(state.qbit.torrents(), QBIT_WAIT_SECONDS)
        if torrents is None:  # day 18: the caller's ask had no answer: the same stall as one here
            raise asyncio.TimeoutError
        # Day 23 (docs/STREAMING.md "Day 23: server", item 1): the file lists share the list's QBIT_WAIT_SECONDS. They
        # were unbounded: a member's save and playback-info took 3-4 s in a host stall (production, 2026-11-26).
        look = asyncio.ensure_future(_hidden_by(state, username, media_id, row, torrents))
        return bool(await _within(look, started + QBIT_WAIT_SECONDS - time.monotonic()))
    except (QbitError, asyncio.TimeoutError):  # TimeoutError on 3.11+, distinct on the 3.10 test host
        if not await _hidden_in_stall(state, username, media_id, row, unsure):
            return False
    # Day-23 review (SHOULD-4): the stall rule decides by folder, so with only a file list late, an episode complete
    # in another account's pack still coming was "Media not found" on the first press. The look gets until ``late``.
    if look is None or late is None:
        return True
    try:
        return bool(await _within(look, started + late - time.monotonic()))
    except (QbitError, asyncio.TimeoutError):
        return True


async def _hidden_by(state: Any, username: str, media_id: int, row: dict[str, object] | None,
                     torrents: list[dict[str, Any]]) -> bool:
    """``_hidden_from`` with qBittorrent's answer ``torrents``: its file lists asked as needed (PT-60, round 5)."""
    from app.watch import finished_files

    coming = _coming(state, torrents)
    # a missing id: a file in the first download still coming, which no library row is (PT-14)
    rel_path = str(row["rel_path"]) if row is not None else f"{coming[0][1].rstrip('/')}/{NO_HASH}" if coming else ""
    holders = [digest for digest, rel in coming if rel_path == rel or rel_path.startswith(rel.rstrip("/") + "/")]
    if row is not None and not holders:
        # day 47, round 2: never a mark on a file mostly never written, whether the engine answered or not; round 3:
        # few blocks with the engine silent only holds the mark back (a suspicion), a proven unwritten file drops it
        if await asyncio.to_thread(_unwritten, state, row):
            _drop_finished(state, media_id)
        elif not await asyncio.to_thread(_engine_unsure, state, row):
            _finished_seen(state, row)
        return False
    if _handed(state, username, media_id) and row is not None:
        return False
    if rel_path in await finished_files(state, torrents, {rel_path}) and row is not None:
        _keep_finished(state, [row])  # for a stall (day-17 review); the memory asks again, as before
        return False  # an episode complete in a pack that fetches another is a library file
    if row is not None:  # day 47, round 2: a live "still downloading" answer: no finished mark stays
        _drop_finished(state, media_id)
    # PT-60: only a download whose own files include it. A missing id asks the same (PT-14) and keeps its holder for
    # the membership query, which reads the same rows as a hidden file's.
    owning = await _owning(state, torrents, holders, rel_path)
    member = await asyncio.to_thread(_member_of, state, username, media_id,
                                     (owning if row is not None else holders) or [NO_HASH])
    return row is None or not member


async def media_access(media_id: int, state: StateDep, session: SessionDep) -> bool:
    """Route dependency of every per-id media route (PT-13). An id that names nothing is the same 404 here, before
    the route's own checks (a CSRF refusal, the diagnostic's 204), so the two cannot be told apart, and it takes the
    same steps as a hidden download's (PT-14), so they cannot be timed apart either. True, or False when the file is
    open only because qBittorrent didn't answer (PT-57: ``playback.save`` then stores a new point as provisional)."""
    if state.auth.is_admin(session.username):
        return True
    row = await asyncio.to_thread(_media_row_or_none, state, media_id)
    unsure: list[int] = []
    ACCESS_ASKED.set(time.monotonic())  # an async dependency: set in the request's own context, as MEMBER_VIEW
    if await _hidden_from(state, session.username, media_id, row, unsure=unsure, late=PLAYBACK_QBIT_WAIT):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Media not found")
    if row is not None and ratings.restricted(state, session.username):
        await within_level(state, session.username, row)
    return not unsure


async def within_level(state: Any, username: str, row: dict[str, object]) -> None:
    """Day 36 (docs/PARENTAL.md): a person with a ratings level may not open a file whose title is above it, or whose
    title can't be matched (no rating: fail closed). One 403 in plain words, the same for the stream, the playback
    information, a start and a resume point, so no screen shows a player that then fails. Music has no age rating, so
    it is refused as unrated (review low: the lists hide it too, ``_level_page`` and the Library)."""
    named = await display.describe(state, row)
    ratings.require(state, username, named.get("title_id"))


MemberMedia = Depends(media_access)


async def _within(aw: Any, wait: float | None) -> Any:
    """``aw``'s answer within ``wait`` seconds (None: no bound), else TimeoutError. The work goes on in the background
    for whoever asks next (qBittorrent's shared reads, the piece map, the file memory), its outcome always retrieved."""
    if wait is None:
        return await aw
    task = asyncio.ensure_future(aw)
    task.add_done_callback(lambda t: t.cancelled() or t.exception())
    return await asyncio.wait_for(asyncio.shield(task), max(wait, 0.05))


async def _partial_source(state: StateDep, path: Path, row: dict[str, object],
                          *, playing: bool = True) -> tuple[str | None, str | None, partial.PartialFile | None]:
    """For a file that is still downloading: (gate URL for ffmpeg, probe cache key, the file)."""
    if row["root_index"] != 0 or row["kind"] != "video":
        return None, None, None
    if row.get("id") is not None and _known_finished(state, row) and partial.recall(state, path) is None:
        return None, None, None
    try:
        pf = await partial.find(state, path)
    except QbitError:
        # Day 21 (docs/STREAMING.md "Day 21: a qBittorrent timeout"): qBittorrent didn't answer (a host freeze: its
        # 10 s timeout). A file it last listed as downloading is still that (``partial.recall``): read through the
        # gate on /hls, /transcode and playback-info, never from disk as a finished film (its missing pieces as zeros).
        pf = partial.recall(state, path)
    if pf is None and _engine_quiet(state) and await asyncio.to_thread(_engine_unsure, state, None, path):
        # Day 47: no list holds it, but the engine (whose downloads those may be) hasn't answered: unanswered, as for a
        # qBittorrent that didn't answer, so playback-info says "not known yet" and the player keeps asking.
        partial.late(state, path, gate=False)
        pf = partial.recall(state, path)
    if pf is None:
        return None, None, None
    if row.get("id") is not None:  # a download writes it: no finished mark stays (day 47, round 2: nor its row)
        _drop_finished(state, int(row["id"]))  # type: ignore[call-overload]
    return await partial.gate_for(state).url(pf, playing=playing), pf.key, pf


def _resume_watched(state: StateDep, username: str, pf: partial.PartialFile | None) -> None:
    """Day 27 (docs/DOWNLOADS.md "Day 27: every Play resumes"): a player streams this file still downloading
    (a session ``/hls`` started, a ``/transcode`` with its seat, or a player's ``play`` playback-info whose start
    isn't there yet), so its paused download is resumed
    if this account may (``torrents.resume_watched``). In the background: the start doesn't wait on qBittorrent."""
    if pf is None:
        return
    from app.routers.torrents import resume_watched

    task = asyncio.create_task(resume_watched(state, username, pf.info_hash))
    _background.add(task)  # keep a strong reference until done
    task.add_done_callback(_resume_done)


def _resume_done(task: asyncio.Task[object]) -> None:
    _background.discard(task)
    if not task.cancelled() and (exc := task.exception()) is not None:
        log.warning("resume for a player failed", extra={"error": type(exc).__name__})


GPU_ANSWER_WAIT = 1.0  # seconds playback_info waits for a GPU detection still running (none once it has run)


async def _gpu_absent() -> bool:
    """``transcode.gpu_absent`` once the GPU detection has answered (day-12 review). ``transcode.probe`` only starts
    the detection in the background, so two asks a moment apart after start-up answered differently: the hand-off
    plan's (the first, detection still running) without ``low_code``, the player's own ``playback-info`` with it
    (tests/test_d6_handoff.py failed in the full run). Waits at most GPU_ANSWER_WAIT, and only while detection runs."""
    await gpu.ready(GPU_ANSWER_WAIT)
    return transcode.gpu_absent()


async def _still_downloading(state: StateDep, path: Path, row: dict[str, object]) -> bool | None:
    """Whether a download is still writing this file (``_partial_source`` found none): False when the download
    client says not, or the file isn't in the downloads folder; None when the client didn't answer."""
    if row["root_index"] != 0 or row["kind"] != "video":
        return False
    try:
        return await partial.find(state, path) is not None
    except QbitError:
        return None


@router.get("/{media_id}", response_model=MediaItem, dependencies=[MemberMedia])
async def get_media(media_id: int, state: StateDep, session: SessionDep) -> MediaItem:
    """A member reads the catalog name as ``title`` and ``rel_path``, never the release path (PT-13, as
    ``watch.member_view``); no client reads this item's path (web, TV, Android: the title is a fallback only)."""
    _path, row = await asyncio.to_thread(_resolve, state, media_id)
    item = _item(row)
    if state.auth.is_admin(session.username):
        return item
    name = await _member_name(state, row, session.username)
    return item.model_copy(update={"title": name, "rel_path": name})


async def _member_name(state: StateDep, row: dict[str, object], username: str | None = None) -> str:
    """What a member reads for a file: its catalog name ("The Matrix (1999)", "Show · S2 · E3 · Title").
    With ``username``, the title named is itself held to their level: ``media_access`` judged the one before, and it
    may have been corrected since."""
    shown = await display.describe(state, row)
    if username is not None:
        ratings.require(state, username, shown.get("title_id"))
    title, subtitle = str(shown.get("title") or row["title"]), str(shown.get("subtitle") or "")
    movie = shown.get("kind") == "movie" and subtitle
    return f"{title} ({subtitle})" if movie else " · ".join(filter(None, (title, subtitle)))


@router.get("/{media_id}/display", dependencies=[MemberMedia])
async def display_info(media_id: int, state: StateDep, session: SessionDep,
                       subtitles: str | None = None) -> dict[str, object]:
    """The catalog title (and episode) to show for this file instead of its file name.

    Day 8 (docs/EPISODES.md "Day 8: server"): ``next`` names the show's next episode on the NAS (matched by the
    catalog or not), as ``{media_id, season, episode, last, title, subtitle}``, or None. A file still downloading is
    never next (as on the library page); without qBittorrent nothing is known to be downloading.

    Day-8 review: ``next`` gets ``NEXT_WAIT_SECONDS``, then is None. Its lookups (the catalog, the next file's own
    ``describe``) could take ~28 s in a catalog outage or a disk stall, and every client waits for this answer to show
    the heading and the lock-screen title.

    Day 14 (docs/STREAMING.md "Day 14: server", item 2; D13-15): ``next_status`` says where the episode right after this
    one is (``_next_status``): on the NAS, downloading (with its progress) or missing, so every app can say "on its
    way" without the title page. ``next`` is unchanged (the next one on the NAS, which may be a later episode). Within
    the same wait; None when nothing is known to come after this one.

    Day 15 (docs/STREAMING.md "Day 15: server", item 3): ``subtitle`` says "S1 E3 · Title", the form every screen shows
    (was "S1 · E3 · Title"); ``next`` adds ``episode_title`` and keeps its ``subtitle`` in the day-8 form."""
    if subtitles is not None and subtitles != "off" and subtitles not in language.CHOICES:
        raise HTTPException(422, "Unknown subtitle language")
    _path, row = await asyncio.to_thread(_resolve, state, media_id)
    corrected = titlepick.generation()
    named = await display.describe(state, row)
    ratings.require(state, session.username, named.get("title_id"))  # it may be corrected since ``media_access``
    captions: dict[int, CaptionSource] = {}
    try:
        upcoming, coming = await asyncio.wait_for(
            _next_episode(state, row, named, session.username, captions=captions), NEXT_WAIT_SECONDS)
    except asyncio.TimeoutError:
        log.debug("next episode lookup took too long", extra={"media_id": media_id, "seconds": NEXT_WAIT_SECONDS})
        upcoming = coming = None
    # Outside the Next timeout. No probe or fit can make a playable Next disappear.
    if coming and captions and (worker := health.service(state).captions):
        mid = next(iter(captions))
        prior, verified = captions[mid]
        worker.offer(mid, session.username, prior, subtitles, named.get("title_id"), verified=verified)
        answer = await worker.status(session.username, {mid: prior}, subtitles)
        coming.update(answer.get(mid, {}))
    if coming and playeronly.asked():
        coming = playeronly.settled(coming)
    elif ((coming or {}).get("state") == "missing" and named.get("title_id")
            and (layer := greedy.of(state)) is not None):
        # Day 27 (app/greedy.py): its progress saves warm the next episode's opening near this one's end.
        layer.watching(session.username, media_id, str(named["title_id"]), int(coming["season"]),  # type: ignore[index]
                       int(coming["episode"]))  # type: ignore[index]
    if (coming or {}).get("state") == "missing" and await grab.cannot_fetch(state):
        # docs/NEWCOMER-TEST.md, finding 3: the players offer no Get & play for it. An install that ever had a VPN
        # never gets the key.
        coming["no_vpn"] = grab.off_words()  # type: ignore[index]
    if titlepick.generation() != corrected and ratings.restricted(state, session.username):
        return await display_info(media_id, state, session, subtitles)  # this title or the next one was corrected
    # day 36: the play-start card's rating
    known = ratings.badge(state, str(named["title_id"]) if named.get("title_id") else None)
    return {**named, "next": upcoming, "next_status": coming,
            "certification": known["cert"] if known else "", "descriptors": known["notes"] if known else []}


NEXT_WAIT_SECONDS = 2.5


CaptionSource = tuple[int | None, tuple[int, str, int, float]]


def _caption_stamp(row: dict[str, Any]) -> tuple[int, str, int, float]:
    return row["root_index"], row["rel_path"], row["size"], row["mtime"]


async def _next_episode(state: StateDep, row: dict[str, object], named: dict[str, Any], username: str = "", *,
                        groups: display.SeriesGroups | None = None, torrents: list[dict[str, Any]] | None = None,
                        title: Any = ..., captions: dict[int, CaptionSource] | None = None,
                        ) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    """(``next``, ``next_status``) of ``display_info``. Day-16 review: Continue watching looks up to 12 shows per read
    and passes what they share, asked once: ``groups`` (``display.series_groups``), ``torrents`` (qBittorrent's list,
    ``[]`` without an answer) and ``title`` (``_catalog_title``); each is asked here when not given."""
    from app.watch import finished_files, parked_local, unfinished_local

    after = await display.episodes_after(state, row, named, groups)
    if title is ...:
        title = await _catalog_title(state, named)
    if not after and title is None:
        return None, None
    answered = True
    if torrents is None:
        try:
            torrents = await asyncio.wait_for(state.qbit.torrents(), QBIT_WAIT_SECONDS)
        except (QbitError, asyncio.TimeoutError):
            torrents = []
            answered = False
    if not torrents and username and not state.auth.is_admin(username):
        after = await _reachable_first(state, username, after)
    after = await _healthy_first(state, after, username)
    uncertain: set[str] = set()
    paths = {str(r["rel_path"]) for r, _s, _e in after}
    done = await finished_files(state, torrents, paths, uncertain) if torrents else set()
    unfinished = {int(r["id"]) for r, _s, _e in after
                  if unfinished_local(r, torrents, state.settings.qbit_save_path, done)}
    # Day 29: of those, the episodes a pack cut down to others never fetched: not on the NAS, not on their way
    unfetched = {int(r["id"]) for r, _s, _e in after
                 if int(r["id"]) in unfinished and parked_local(r, torrents, state.settings.qbit_save_path, done)}
    upcoming = None
    for other, season, episodes in after:
        if int(other["id"]) in unfinished:
            continue
        heading = await display.describe(state, other)
        # Day 15 (item 3): ``subtitle`` keeps the day-8 "S1 · E4 · Name" here, the installed Android and Roku apps'
        # cut for the name (``display.day8_label``); every app shows it in the one form (their episodeText). New
        # clients read ``episode_title``, the name alone ("" without one).
        said = str(heading.get("subtitle") or "")
        upcoming = {"media_id": int(other["id"]), "season": season, "episode": episodes[0], "last": episodes[-1],
                    "title": heading.get("title"), "subtitle": display.day8_label(said),
                    "episode_title": display.episode_name(said)}
        break
    coming = await _next_status(state, named, after, unfinished, title, torrents, username, unfetched)
    if username and coming and coming.get("media_id"):
        mid = int(str(coming["media_id"]))
        coming["subtitle_ready"] = False
        # Carry a selection only across an actual catalog edge. A similar name or
        # the next file left on disk after a gap is not evidence of that edge.
        if (captions is not None and coming["state"] == "ready" and answered
                and (verified := next((r for r, _, eps in after if r["id"] == mid and len(eps) == 1
                                       and r["rel_path"] not in uncertain), None))
                and ratings.allowed(state, username, named.get("title_id"))):
            prior = int(str(row["id"])) if (title and title.episodes and title.id == named.get("title_id")
                                       and upcoming and upcoming["media_id"] == mid
                                       and heading.get("title_id") == title.id
                                       and any((ep.season, ep.episode) == (named.get("season"), named.get("episode"))
                                               for ep in title.episodes)) else None
            if prior or (coming["season"] == named.get("season")
                         and coming["episode"] == int(named["episode"]) + 1):
                captions[mid] = prior, _caption_stamp(verified)
    return upcoming, coming


async def _reachable_first(state: StateDep, username: str, after: list[tuple[dict[str, Any], int, list[int]]],
                           ) -> list[tuple[dict[str, Any], int, list[int]]]:
    """Day 18 (docs/EPISODES.md "Day 18"): ``_next_episode``'s files with, among the copies of one episode, those this
    member reaches without qBittorrent first: another library root's, one known finished (``_known_finished``), one
    qBittorrent cleared lately (``_finished_kept``, the durable ``media_finished``) or one inside the member's own
    download (``_own_download``). With no answer (``torrents`` empty: nothing is known to be downloading) the first copy
    by path was ``next`` and ``next_status.media_id``, and Continue watching then left the card out when that copy was
    another account's (``playback._next_cards``' PT-57 rule) though another copy was fine. An empty list from an
    answering qBittorrent finds every file finished; the order then only prefers such copies. Read only when an
    episode has several copies; a busy database keeps the order (logged)."""
    episodes = [(s, e[0]) for _r, s, e in after]
    if len(set(episodes)) == len(episodes):
        return after
    rows = [r for r, _s, _e in after if r["root_index"] == 0 and not _known_finished(state, r)]

    def kept() -> set[int]:
        return _finished_kept(state, rows) | _own_download(state, username, rows)

    try:
        fine = await asyncio.to_thread(kept) if rows else set()
    except Exception as exc:  # noqa: BLE001 - a busy database: the order by path, as before
        log.info("next episode copies unreadable", extra={"error": repr(exc)[:200]})
        return after
    unsure = {int(r["id"]) for r in rows} - fine
    return sorted(after, key=lambda f: (f[1], f[2][0], int(f[0]["id"]) in unsure))  # stable: by path within


async def _healthy_first(state: StateDep, after: list[tuple[dict[str, Any], int, list[int]]],
                         username: str | None = None) -> list[tuple[dict[str, Any], int, list[int]]]:
    """Bugfinder #156 (docs/LIBRARY-HEALTH.md "Healthy copies first"): among the copies of one episode, those whose
    check found them bad, or this account passed over (Switch copy), come last when a healthy copy of the same title may
    take their place (``watch.behind``). Read only when an episode has several copies; a busy database keeps the order
    (logged)."""
    from app.watch import bad_copies, behind

    episodes = [(s, e[0]) for _r, s, e in after]
    if len(set(episodes)) == len(episodes):
        return after

    def read() -> set[int]:
        with state.db.connect() as conn:
            ids = [int(r["id"]) for r, _s, _e in after]
            return behind([r for r, _s, _e in after], bad_copies(conn, ids, username))

    try:
        bad = await asyncio.to_thread(read)
    except Exception as exc:  # noqa: BLE001 - a busy database: the order as it was
        log.info("next episode checks unreadable", extra={"error": repr(exc)[:200]})
        return after
    return sorted(after, key=lambda f: (f[1], f[2][0], int(f[0]["id"]) in bad)) if bad else after


async def _catalog_title(state: StateDep, named: dict[str, Any]) -> Any:
    """The catalog's show of this episode (``named``: its ``describe``) with its episode list, or None (not matched,
    or the catalog doesn't answer within NEXT_LOOKUP_SECONDS: the outer NEXT_WAIT_SECONDS bounds it anyway)."""
    from app.providers import ProviderError
    from app.routers.library import cached_titles

    title_id = named.get("title_id")
    if named.get("kind") != "series" or not title_id:
        return None
    cached = await asyncio.to_thread(cached_titles, state)
    title = next((t for t in cached if t.id == title_id and t.episodes), None)
    if title is not None:
        return title
    try:
        return await asyncio.wait_for(state.entertainment.detail("series", title_id), display.NEXT_LOOKUP_SECONDS)
    except (ProviderError, asyncio.TimeoutError):
        return None


def next_regular(title: Any, current: tuple[int, int],
                 local: Iterable[tuple[int, int]]) -> tuple[tuple[int, int] | None, Any]:
    """The next regular episode for Continue and library review. The catalog can name a missing episode."""
    if title is not None and title.episodes:
        episode = min((e for e in title.episodes
                       if e.season > 0 and e.episode > 0 and (e.season, e.episode) > current),
                      key=lambda e: (e.season, e.episode), default=None)
        return ((episode.season, episode.episode), episode) if episode else (None, None)
    # display.episodes_after and the review supply local files in watch order.
    return next((pair for pair in local if pair[0] > 0 and pair > current), None), None


async def _next_status(state: StateDep, named: dict[str, Any], after: list[tuple[dict[str, Any], int, list[int]]],
                       unfinished: set[int], title: Any, torrents: list[dict[str, Any]],
                       username: str, unfetched: Collection[int] = ()) -> dict[str, object] | None:
    """Day 14 (D13-15): the episode right after this one, as ``{season, episode, title, state, media_id, progress,
    released}``. Which one: the catalog's next regular episode (a later season's first after a season's last), else,
    for a show the catalog doesn't know, the library's next file (``after``, every file, downloading or not).
    ``state``:
    - "ready": a library file of it has finished (``media_id``);
    - "downloading": a library file of it is still coming (``media_id``: the first copy this account may play now,
      PT-13's rule, ``_hidden_from``; else None. Day 16, D16b-2), or, catalog shows only, a download matches it with
      no file indexed yet (``media_id`` None), except a visible abandoned zero-byte start.
      ``progress``: 0-1, the file's own in a pack (qBittorrent's file list),
      else the download's;
    - "missing" (aired, nowhere on the NAS), "upcoming" (airs later: ``released``) or "unknown" (no air date), as the
      title page's episode list (``library.episode_inventory``).
    None when nothing is known to come after this one (the show's last episode, or an unmatched show's last file).
    Day 29 (owner P0): ``unfetched``, files of a pack cut down to other episodes (``watch.parked_local``), count as no
    file: such an episode is "missing" (an unmatched show's too), never "ready" (Next played 7 s of Brannock S1 E2 and
    stopped) nor "downloading"."""
    from app.releases import Match, match_release
    from app.routers.library import released_episode
    from app.watch import target_for

    season, last = named.get("season"), named.get("episode")
    if not season or last is None:
        return None
    wanted, episode = next_regular(title, (season, last), ((s, eps[0]) for _, s, eps in after))
    if wanted is None:
        return None
    status: dict[str, object] = {"season": wanted[0], "episode": wanted[1], "title": episode.title if episode else "",
                                 "state": "unknown", "media_id": None, "progress": None,
                                 "released": episode.released if episode else ""}
    named_files = [r for r, s, eps in after if s == wanted[0] and wanted[1] in eps]
    files = [r for r in named_files if int(r["id"]) not in unfetched]
    ready = [r for r in files if int(r["id"]) not in unfinished]
    if ready:
        return status | {"state": "ready", "media_id": int(ready[0]["id"]), "progress": 1.0}
    if named_files and not files and episode is None:
        return status | {"state": "missing"}  # an unmatched show's: words alone (the player's waitingNext)
    if files:
        # Day 16 (D16b-2, docs/PLAY-NOW.md "Day 16: Android follow-ups"): with several copies on their way (one
        # account's pack, another's), ``media_id`` is the first copy this account may play now (PT-13's rule), not the
        # first by path, so the answer is the same whichever file of the show is asked, and a member's own copy isn't
        # hidden behind another account's. None when every copy is someone else's (PT-13, as before); the
        # administrator gets the first. ``progress`` is that copy's, else the first's (accepted, day-14 review P3 #8).
        mine = files[0] if state.auth.is_admin(username) else None
        for other in [] if mine is not None else files:
            # Day 19: with the list this answer was built from (these files are unfinished by it, so it answered):
            # was one more ask of qBittorrent per copy, on every Continue watching read with a Next card
            if not await _hidden_from(state, username, int(other["id"]), other, torrents=torrents):
                mine = other
                break
        shown = mine or files[0]
        return status | {"state": "downloading", "media_id": int(mine["id"]) if mine is not None else None,
                         "progress": await download_progress(state, str(shown["rel_path"]), torrents)}
    if episode is not None:
        from app.routers.torrents import _shown, downloads_view
        from app.watch import wait_facts

        target = target_for(title)
        view = None
        for raw in torrents:
            if float(raw.get("progress", 0) or 0) >= 1:
                continue
            match = match_release(str(raw.get("name", "")), target, strict=False)
            if isinstance(match, Match) and ((wanted[0] in match.seasons and wanted[1] in match.episodes)
                                             if match.episodes else (not match.seasons or wanted[0] in match.seasons)):
                # A fileless request can suppress the entire countdown. Ignore only the viewer's
                # visible, empty dead starts. Another transfer can still win, then the air date decides.
                facts = wait_facts(raw)
                if (username and facts["stage"] in {"metadata", "stalled"} and facts["stuck"]
                        and facts["age"] and not facts["connected"] and not raw.get("downloaded")
                        and not raw.get("progress") and not raw.get("dlspeed")):
                    if view is None:
                        view = await asyncio.to_thread(downloads_view, state)
                    if _shown(view, username, state.auth.is_admin(username), str(raw.get("hash", "")).lower(), False):
                        continue
                return status | {"state": "downloading", "progress": round(float(raw.get("progress", 0) or 0), 3)}
        aired = released_episode(episode)
        return status | {"state": "upcoming" if aired is False else "missing" if aired else "unknown"}
    return None


async def download_progress(state: Any, rel_path: str, torrents: list[dict[str, Any]]) -> float | None:
    """Day 14: how much of this library file (root 0) has downloaded, 0-1: its own progress in a pack (qBittorrent's
    file list, a briefly cached read, the viewer's own), else its download's; None when no unfinished download holds
    it."""
    from app.watch import _relative

    save_root = state.settings.qbit_save_path
    for raw in torrents:
        progress = float(raw.get("progress", 0) or 0)
        rel = _relative(str(raw.get("content_path") or ""), save_root, str(raw.get("name", "")))
        if progress >= 1 or not rel:
            continue
        if rel_path == rel:
            return round(progress, 3)
        if rel_path.startswith(rel.rstrip("/") + "/"):
            mine = await _pack_progress(state, raw, save_root)
            return round(mine.get(rel_path, progress), 3)
    return None


async def _pack_progress(state: Any, raw: dict[str, Any], save_root: str) -> dict[str, float]:
    """A pack's files' progress by library path, kept as ``watch._finished_in`` keeps its finished files: while the
    download's progress, state and folder read the same, for at most ``watch.FINISHED_SECONDS`` (a stalled pack is
    asked twice a minute at most, however many Library renders ask). Empty when qBittorrent doesn't answer."""
    from app.watch import FINISHED_SECONDS, _file_rel, keep_look

    digest = str(raw.get("hash", "")).lower()
    key = (ACCOUNT.get(), digest)  # this account's own looks (day 27)
    stamp = (float(raw.get("progress", 0) or 0), str(raw.get("state") or ""), str(raw.get("save_path") or ""))
    kept: dict[tuple[str | None, str], tuple[float, tuple[float, str, str], dict[str, float]]] | None = getattr(
        state, "_pack_progress_cache", None)
    if kept is None:
        kept = state._pack_progress_cache = {}
    now = time.monotonic()
    entry = kept.get(key)
    if entry and entry[1] == stamp and now - entry[0] < FINISHED_SECONDS:
        return entry[2]
    try:
        files = await state.qbit.files(digest)
    except QbitError:
        return {}
    found = {rel: float(f.get("progress", 0) or 0) for f in files if (rel := _file_rel(raw, f, save_root))}
    keep_look(kept, key, (now, stamp, found))
    return found


# The track list costs a look through the film's folder on the library disk, and an ffprobe of the file unless the
# playback probe already kept its subtitle streams (round 4); the player asks for it on every open. Keyed by the
# indexed size and mtime plus the on-disk identity. A sidecar added later shows within the TTL.
SUBTITLE_TRACKS_TTL = 600.0
_subtitle_tracks: dict[tuple[str, int, float, tuple[int, int, int]], tuple[float, list[dict[str, object]]]] = {}


def _subtitle_listing(state: StateDep, path: Path, row: dict[str, object], kept: list[list[dict[str, Any]]],
                      cached: list[dict[str, Any]] | None = None,
                      probe_ok: list[bool] | None = None,
                      generation: tuple[int, int, int] | None = None) -> list[dict[str, object]]:
    """The track list from the subtitle streams the playback probe of this file version kept (no ffprobe). A plan
    stored before they were kept (or none yet) runs ffprobe once, and the streams are added to the stored plans
    (here, in a worker thread) and to ``kept``, which the caller adds to the in-memory plans on the event loop.
    ``cached``: the in-memory plans' streams, read on the event loop (day 7: never ``_probe_cache`` from here)."""
    stamp, mime = (int(row["size"]), float(row["mtime"])), str(row["mime"])
    stored = transcode.subtitle_streams(path, stamp, mime, state.db, cached, generation)

    def keep(raw: dict[str, object]) -> None:
        if generation is not None and transcode.subtitle_generation(path) != generation:
            return
        kept.append(transcode.keep_subtitle_streams(path, stamp, mime, state.db, raw, generation))

    return subtitles.tracks(path, stored, stamp, keep, media_root=_media_root(state, row), probe_ok=probe_ok,
                            db=state.db, media_id=int(row["id"]))


def _media_root(state: StateDep, row: dict[str, object]) -> Path:
    """The library folder the file is in (``_resolve`` checked it exists): sidecars straight in it must be named
    after the video (pentest PT-4, ``subtitles._sidecars``)."""
    return state.settings.media_roots[int(row["root_index"])]  # type: ignore[call-overload]


@router.get("/{media_id}/subtitles", dependencies=[MemberMedia])
async def subtitle_tracks(media_id: int, request: Request, state: StateDep,
                          session: SessionDep) -> list[dict[str, object]]:
    """Text subtitle tracks inside the file and sidecar subtitle files next to it. Day 28: ``auto`` on the tracks that
    come on by themselves for this account (``_auto``). Day 30: the account's language first, and ``_finding``'s
    entry when the file has no full subtitles in it."""
    found = await _subtitle_list(media_id, state)
    lang = await asyncio.to_thread(language.account, state.db, session.username, state.settings.household_language)
    tracks = sorted(_auto(found, lang), key=lambda t: (bool(t.get("unavailable")), t.get("language") != lang))
    return tracks + _finding(tracks, lang, state) + await _swapping(media_id, tracks, lang, state)


FIND_TRACK = "find"  # day 30: the track id that finds subtitles when picked (subtitle_file)
ANOTHER_TRACK = "another"  # #50: the track id that swaps the found subtitle for the provider's next one
UNDO_TRACK = "undo"  # #50: the track id that brings back the subtitle the last swap replaced
PRESS_TRACKS = (FIND_TRACK, ANOTHER_TRACK, UNDO_TRACK)
_UNDO_ID = re.compile(rf"{UNDO_TRACK}(?:-[0-9a-f]{{12}})?")


def _undo(track: str | None) -> bool:
    """#910 S3: "undo", or the menu's "undo-<stamp>" (``subsync.undo_stamp``: refused once the files changed)."""
    return track is not None and _UNDO_ID.fullmatch(track) is not None
MEMBER_PRESSES = 6  # day 38: a member's "Get … subtitles" presses per day (an administrator's are not counted)
_member_presses: dict[str, list[float]] = {}  # day 38: account -> its presses' times today (memory only)
_ahead_tasks: dict[tuple[str, int, int, str], asyncio.Task[list[str]]] = {}


def _finding(tracks: list[dict[str, object]], lang: str, state: StateDep) -> list[dict[str, object]]:
    """Day 30, day 38 (owner P0: "put back get subtitles", "that shows nothing"): with a subtitle provider set up and
    no full text track in the account's language, every account's menu offers "Get English subtitles" as a track;
    picking it finds them (``subtitle_file``) and plays them, with the player's loading and failure words. Day 30 gave
    a member a greyed "No English subtitles yet" instead: a menu with nothing to press, which is what the owner saw
    (docs/SECURITY.md "Day 38: a member's Get subtitles" has why a member's press is safe now)."""
    from app import connectors, subfinder

    if any(t.get("language") == lang and not t.get("forced") and not t.get("unavailable") for t in tracks):
        return []
    if subfinder.provider_from(state.settings, connectors.peek(state)) is None:
        return []
    name = subtitles._LANGUAGES.get(lang, lang.upper())
    # Round 4 (the desk's BLOCKER): an action, not a language track: no language for a player's own rules to match
    # (a remembered "en"), and ``action`` keeps it out of automatic picks and warm-ahead (app.js)
    return [{"id": FIND_TRACK, "language": "", "forced": False, "default": False, "action": "find",
             "label": f"Get {name} subtitles"}]


async def _swapping(media_id: int, tracks: list[dict[str, object]], lang: str,
                    state: StateDep) -> list[dict[str, object]]:
    """#50 (docs/SUBTITLE-LIVE-FIT.md "Another subtitle"): with a found subtitle in the account's language on the
    menu, "Try another subtitle" when it is not an exact match for this file (the provider's hash) and a provider is
    set up, and "Use the earlier subtitle" when a swap replaced one. Actions, like ``_finding``'s: never picked by
    themselves or warmed."""
    from app import connectors, subfinder, subsync

    found = next((t for t in tracks if t.get("id") == f"f{lang}" and not t.get("unavailable")), None)
    if found is None:
        return []

    def look() -> tuple[bool, str | None]:
        path, _row = _resolve(state, media_id)
        where = subfinder.folder(path)
        if where is None or not subfinder.plain(where):
            return False, None
        srt = where / f"{lang}{subfinder.SUFFIX}"
        # #910 S3: the undo id names this pair of files, so a press from a menu read before another swap is refused
        return not subsync.record(srt).get("exact"), subsync.undo_stamp(srt)  # None with no earlier subtitle

    try:
        another, earlier = await asyncio.to_thread(look)
    except (OSError, HTTPException):
        return []
    out: list[dict[str, object]] = []
    # #867 review N2: never offered on a subtitle whose timing the speech check confirmed
    if (another and found.get("timing_unverified") is not False
            and subfinder.provider_from(state.settings, connectors.peek(state)) is not None):
        out.append({"id": ANOTHER_TRACK, "language": "", "forced": False, "default": False, "action": "another",
                    "label": "Try another subtitle"})
    if earlier:
        out.append({"id": f"{UNDO_TRACK}-{earlier}", "language": "", "forced": False, "default": False,
                    "action": "undo", "label": "Use the earlier subtitle"})
    return out


def _auto(found: list[dict[str, object]], lang: str) -> list[dict[str, object]]:
    """Copies of the list with app/language.py's picks for ``lang`` marked: ``auto: "same"`` comes on under audio in
    that language (a forced track), ``"other"`` under audio in another one, ``"any"`` under both (a forced track and no
    full one). The players only say which soundtrack plays; which track is the rule's."""
    text = [t for t in found if not t.get("unavailable")]
    same, other = language.pick_subtitle(text, lang, lang), language.pick_subtitle(text, "\0", lang)
    marks = {same: "any"} if same and same == other else {same: "same", other: "other"}
    return [dict(t, auto=marks[t["id"]]) if t.get("id") in marks else dict(t) for t in found]


async def _subtitle_list_verified(media_id: int, state: StateDep
                                  ) -> tuple[list[dict[str, object]], bool, tuple[str, int, float]]:
    """Like ``_subtitle_list``, also returning whether the embedded-stream probe succeeded (False on transient
    disk/ffprobe errors, never cached) and the media row's ``(rel_path, size, mtime)`` stamp."""
    def resolve() -> Any:
        path, row = _resolve(state, media_id)
        return path, row, transcode.subtitle_generation(path)

    for _ in range(2):
        path, row, generation = await asyncio.to_thread(resolve)
        if generation is None:
            break
        row_stamp = (str(row["rel_path"]), int(row["size"]), float(row["mtime"]))
        stamp = row_stamp[1], row_stamp[2]
        key = (str(path), *stamp, generation)
        hit = _subtitle_tracks.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1], True, row_stamp
        kept: list[list[dict[str, Any]]] = []
        probe_ok: list[bool] = []
        mime = str(row["mime"])
        cached = transcode.cached_subtitle_streams(path, stamp, mime, generation)
        try:
            found = await asyncio.to_thread(_subtitle_listing, state, path, row, kept, cached, probe_ok, generation)
        except subtitles.Busy as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc),
                                headers={"Retry-After": str(exc.retry_after)}) from exc
        after = await asyncio.to_thread(transcode.subtitle_generation, path)
        if after != generation:
            if await _growing(state, path, row, generation, after):
                # Bugfinder #44 (docs/SUBTITLE-WARMUP.md): Get & play plays a file while it downloads, and each
                # write moves its ctime. Same file (device and inode), so the list is answered, never remembered
                # (its identity moves on with the next write).
                return found, False, row_stamp
            continue  # never publish a late listing for a different file
        for streams in kept:
            transcode.remember_subtitle_streams(path, stamp, mime, streams, generation)
        return _remember_menu(key, found, probe_ok, row_stamp)
    raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Media changed", headers={"Retry-After": "1"})


async def _growing(state: StateDep, path: Path, row: dict[str, object],
                   before: tuple[int, int, int], after: tuple[int, int, int] | None) -> bool:
    """Whether only a download's writes moved the file between two looks: the same device and inode, and the
    download client says it is still writing it. A client that doesn't answer within QBIT_WAIT_SECONDS (this server
    has 5-10 s stalls) decides by what it last listed (``partial.recall``, as the credits do); a finished file or one
    it never listed downloading: no."""
    if after is None or after[:2] != before[:2]:
        return False
    try:
        still = await asyncio.wait_for(_still_downloading(state, path, row), QBIT_WAIT_SECONDS)
    except asyncio.TimeoutError:
        still = None
    return partial.recall(state, path) is not None if still is None else still is True


def _remember_menu(key: tuple[str, int, float, tuple[int, int, int]], found: list[dict[str, object]],
                   probe_ok: list[bool], row_stamp: tuple[str, int, float]
                   ) -> tuple[list[dict[str, object]], bool, tuple[str, int, float]]:
    probed = bool(probe_ok and probe_ok[0])
    # A downloaded track also depends on its sidecar and timing record.
    # Recheck those identities instead of memoizing positive timing evidence.
    if probed and not any(t.get("timing_unverified") is False for t in found):
        if len(_subtitle_tracks) > 1024:
            _subtitle_tracks.clear()
        _subtitle_tracks[key] = (time.monotonic() + SUBTITLE_TRACKS_TTL, found)
    return found, probed, row_stamp


async def _subtitle_list(media_id: int, state: StateDep) -> list[dict[str, object]]:
    found, _probed, _stamp = await _subtitle_list_verified(media_id, state)
    return found


async def _subtitle_source(state: StateDep, path: Path, row: dict[str, object]) -> str | None:
    """Day 20 (docs/STREAMING.md "Day 20: downloading films"): the partial-file gate's URL of a file still downloading,
    for ``subtitles.vtt``'s windows (None for a finished file, or when qBittorrent doesn't answer: read as before).
    ``playing=False``: a subtitle read is not the picture being played (``Gate.reading``)."""
    if row["root_index"] != 0 or row["kind"] != "video":
        return None
    try:
        pf = await partial.find(state, path)
    except QbitError:
        return None
    return None if pf is None else await partial.gate_for(state).url(pf, playing=False)


def _subtitle_reach(state: StateDep, path: Path, mime: str) -> subtitles.Reach:
    """Day 22 (docs/STREAMING.md "Day 22: player", item 4): how far a file still downloading reaches now, in seconds,
    for ``subtitles.vtt``'s cut: playback-info's ``playable_seconds`` (the film's length times the downloaded share of
    its start), from what ``partial.find`` and the gate last read (``partial.recall``, ``Pieces.last``): no qBittorrent
    ask. None while any of it isn't known (the window is then cut by the day-21 rule)."""

    def reach() -> float | None:
        pf = partial.recall(state, path)
        pieces = None if pf is None else partial.gate_for(state).pieces.last(pf.info_hash)
        if pf is None or pieces is None or not pf.size:
            return None
        # A download's plan is kept under its gate key, not the file's changing stamp (transcode.probe's cache_key).
        durations = [float(plan.get("duration") or 0) for plan in transcode.cached_plans(Path(pf.key), (0, 0.0), mime)]
        duration = max(durations, default=0.0)
        return duration * partial.contiguous(pf, pieces, 0, pf.size) / pf.size if duration > 0 else None

    return reach


@router.get("/{media_id}/subtitles/{track}.vtt", dependencies=[MemberMedia])
async def subtitle_file(media_id: int, track: str, request: Request, state: StateDep, session: SessionDep,
                        at: float | None = Query(None, ge=0, le=10_000_000, allow_inf_nan=False,
                                                 description="The playhead in seconds: answer at once with the "
                                                             "cues around it while the rest is read"),
                        ahead: bool = Query(False, description="Warm the window around `at` only (low priority)"),
                        screen: str | None = Query(None, pattern=r"^[A-Za-z0-9_-]{8,40}$",
                                                   description="A press: the page's name for its picks' order"),
                        pick: int | None = Query(None, ge=1, le=2 ** 53,
                                                 description="A press: its number in that page's subtitle picks"),
                        ) -> Response:
    order = (screen, pick) if screen and pick else None  # batch 7: playback.keep_tracks
    if track == FIND_TRACK:
        track = await _find_track(media_id, request, state, session, pressed=not ahead and at is not None, order=order)
    elif track == ANOTHER_TRACK or _undo(track):
        track = await _swap_track(media_id, track, request, state, session, pressed=not ahead and at is not None,
                                  order=order)
    path, row = await asyncio.to_thread(_resolve, state, media_id)
    root = (state.settings.cache_dir or state.settings.data_dir / "cache") / "subtitles"
    stamp = (int(row["size"]), float(row["mtime"]))
    cached = transcode.cached_subtitle_streams(path, stamp, str(row["mime"]))  # on the loop (day 7)

    def stored() -> tuple[tuple[int, float], list[dict[str, object]] | None]:
        # Asked only when the track list's memo is gone (a restart, a pruned memo): its numbers without an ffprobe.
        # Run in a worker thread (subtitles._embedded): SQLite only, the in-memory plans were read above.
        return stamp, transcode.subtitle_streams(path, stamp, str(row["mime"]), state.db, cached)

    # Always route downloading MKVs/videos through Gate even when ?at= is omitted (no raw zeros or partial cache).
    source = await _subtitle_source(state, path, row) if track.startswith("e") else None
    # Bug #3: read before the cues, so a fit landing in between is seen as a newer version on the next ask.
    timing = await asyncio.to_thread(subtitles.timing, path, track) if track.startswith("f") else None
    try:
        body = await subtitles.vtt(path, track, root, at=at, ahead=ahead, stored=stored, owner=session.username,
                                   media_root=_media_root(state, row), source=source,
                                   reach=_subtitle_reach(state, path, str(row["mime"])) if source else None)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such subtitle track") from exc
    except subtitles.Busy as exc:  # this account's whole-file reads, or the track list's ffprobes (round-5 security)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc),
                            headers={"Retry-After": str(exc.retry_after)}) from exc
    except transcode.TranscodeUnavailable as exc:
        raise HTTPException(422, str(exc)) from exc
    # A partial answer (a cold file still being read) must not be cached: the player asks again for the rest. The
    # mark follows the header, so only the start is looked at (a whole track can be megabytes).
    partial = subtitles.PARTIAL_NOTE in body[:64].lstrip(b"\xef\xbb\xbf")
    asked = request.path_params.get("track")
    pressed = asked in PRESS_TRACKS or _undo(asked)
    # The idle speech fit can replace a found track at the same URL. The disk cache keys on its mtime.
    cache = "no-store" if partial or pressed or track.startswith("f") else "private, max-age=3600"
    headers = {"Cache-Control": cache}
    if pressed:  # day 38: the player swaps the press for the found track, so the menu and the show remember English
        headers["X-Subtitle-Track"] = track
        # The first cue can precede the refreshed menu. Use the same verdict.
        try:
            listing = await _subtitle_list(media_id, state)
        except HTTPException as exc:
            if exc.status_code != status.HTTP_503_SERVICE_UNAVAILABLE:
                raise
            # A busy probe queue cannot invalidate the cues already prepared.
            listing = []
        warning = next((t.get("warning") for t in listing if t["id"] == track),
                       f"Subtitles {subtitles.OUT_OF_SYNC}.")
        if warning:
            headers["X-Subtitle-Warning"] = str(warning)
    if timing is not None:
        # Bug #3: "fitting <v>" (a fit may still replace these cues: ask again) or "settled <v>". Never "synced".
        headers["X-Subtitle-Timing"] = " ".join(timing)
        body = body.rstrip(b"\n") + f"\n\n{subtitles.TIMING_NOTE} {' '.join(timing)}\n".encode()
    if track.startswith("f") and not ahead and at is not None:
        _schedule_find_ahead(state, media_id, session.username, session.generation, track[1:])
    return Response(body, media_type="text/vtt; charset=utf-8", headers=headers)


FIND_AHEAD_MAX = 8
FIND_AHEAD_COOLDOWNS = 128
FIND_AHEAD_WAIT = 60.0  # day 38: seconds between looks for the next episode (not in the library yet, or downloading)
FIND_AHEAD_LOOKS = 150  # day 38: looks before a find-ahead gives up (2.5 h: a long episode and its next one's fetch)


def _find_deadlines(state: Any) -> dict[tuple[str, int, int, str], float]:
    """One throttle across played VTT windows of the same account generation and source file."""
    deadlines: dict[tuple[str, int, int, str], float] | None = getattr(state, "_caption_find_after", None)
    if deadlines is None:
        deadlines = state._caption_find_after = {}
    return deadlines


def _schedule_find_ahead(state: StateDep, media_id: int, username: str, generation: int, code: str) -> None:
    """Only a found track actually played can start a provider lookup. Never a display hint."""
    if health.service(state).captions is None:
        return
    key = username, generation, media_id, code
    if key in _ahead_tasks or len(_ahead_tasks) >= FIND_AHEAD_MAX or code not in language.CHOICES:
        return
    deadlines = _find_deadlines(state)
    if time.monotonic() < deadlines.get(key, 0):
        return

    def settled(_: Any) -> None:
        _ahead_tasks.pop(key, None)
        if len(deadlines) >= FIND_AHEAD_COOLDOWNS:
            deadlines.pop(next(iter(deadlines)))
        deadlines[key] = time.monotonic() + FIND_AHEAD_WAIT

    task = asyncio.create_task(_find_ahead(state, media_id, username, generation, code))
    _ahead_tasks[key] = task
    task.add_done_callback(settled)


async def _find_ahead(state: StateDep, media_id: int, username: str, generation: int, code: str) -> list[str]:
    worker = health.service(state).captions
    return await worker.find_ahead(media_id, username, generation, code) if worker else []


async def _find_track(media_id: int, request: Request, state: StateDep, session: Any, pressed: bool,
                      order: tuple[str, int] | None = None) -> str:
    """Day 30: the "Get … subtitles" track picked (``_finding``): Find subtitles, run now (``health.find_for``), and
    the id of the found track to serve in its place. Every failure is a 4xx with words the player shows as they are
    (its ``subFailed``): nothing found, used up, the service refusing. Same-site only: the session cookie is SameSite
    and a cross-site ``Sec-Fetch-Site`` is refused, so another site can't spend the day's downloads through someone's
    browser. Day 38 (owner P0): a member's press too, ``MEMBER_PRESSES`` a day, and never written to the activity
    log (docs/SECURITY.md "Day 38: a member's Get subtitles")."""
    from app import health, subfinder
    from app.routers.health import _nothing_found, _title

    # A later pick (including Off) wins even if Find finishes last: by the screen's pick numbers (``order``, batch 7:
    # this handler may start after an Off pressed later has landed), else by when this request was served
    began = time.time()

    admin = _press_allowed(request, state, session, pressed, counted=False)
    lang = await asyncio.to_thread(language.account, state.db, session.username, state.settings.household_language)
    path, _row = await asyncio.to_thread(_resolve, state, media_id)
    if lang in (await asyncio.to_thread(_found_tracks, path))[1]:
        # #935 R1: the account's language was found already and waits for its soundtrack check (``subfinder.shown``).
        # Said, never a 404, and not counted: Find has nothing to fetch, and a member's presses stay theirs.
        health.service(state).fit_soon(media_id)
        raise HTTPException(422, _checking_words(lang))
    if not admin:
        _count_press(session)
    try:
        kept = await health.find_for(state, media_id)
    except HTTPException:
        raise
    except subfinder.NothingFound as exc:
        raise HTTPException(422, await asyncio.to_thread(_nothing_found, state, media_id, exc.languages,
                                                          exc.fitting)) from exc
    except (subfinder.NotConfigured, subfinder.OutOfDownloads) as exc:
        raise HTTPException(422, str(exc)) from exc
    except subfinder.ProviderError as exc:
        log.warning("subtitle search failed", extra={"media_id": media_id, "error": "ProviderError",
                                                     "status": exc.status, "detail": str(exc)})
        raise HTTPException(422, "The subtitle service is busy. Try again in a few minutes." if exc.status == 429
                            else "The subtitle service didn’t answer. Try again later.") from exc
    except (OSError, health.CheckFailed) as exc:  # round 4: said, never a 500 the player hides
        log.warning("subtitle find failed", extra={"media_id": media_id, "error": type(exc).__name__})
        raise HTTPException(422, "The file couldn’t be read to find subtitles. Try again later.") from exc
    # #935 R1: only a track the menu offers (``subfinder.shown``) can be picked; one waiting for its check is said.
    have, waiting = await asyncio.to_thread(_found_tracks, path)
    pick = lang if lang in have else next((code for code in kept if code in have), None)
    if pick is None and (lang in waiting or any(code in waiting for code in kept)):
        raise HTTPException(422, _checking_words(lang if lang in waiting else next(c for c in kept if c in waiting)))
    if pick is None:  # all there already (another screen found them a moment ago): the account's own, else any
        pick = have[0] if have else None
    if pick is None:
        raise HTTPException(422, await asyncio.to_thread(_nothing_found, state, media_id, [lang], False))
    if admin:  # day 38: a member's press is never logged by name and title (what they opened stays theirs)
        record_done(state.db, session.username, "found-subtitles-for", _title(state, media_id),
                    ",".join(kept) or "none")
    # Round 4: the found track is kept as this account's pick for the file (the player never saves "find"), so the
    # next open, here or on another screen, picks it by its id
    from app.routers.playback import keep_tracks

    await asyncio.to_thread(keep_tracks, state.db, session.username, media_id, None,
                            json.dumps({"id": f"f{pick}", "language": pick, "forced": False}),
                            owner=(session.username == state.settings.admin_username, session.generation), before=began,
                            order=order)
    return f"f{pick}"


def _press_allowed(request: Request, state: StateDep, session: Any, pressed: bool, *, counted: bool) -> bool:
    """The guards every subtitle press shares (Get, and #50's Try another and Use the earlier): same-site only, a
    real press only, and a member's ``MEMBER_PRESSES`` a day when ``counted`` (it can spend downloads). Whether the
    session administers. docs/SECURITY.md "Day 38: a member's Get subtitles"."""
    admin = administers(request, session, state)
    if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Get subtitles from Static itself")
    if not pressed:  # round 4 (the desk's BLOCKER): a warm-ahead (``ahead``) or a fetch with no playhead isn't a press
        raise HTTPException(status.HTTP_409_CONFLICT, "Get subtitles runs only when picked")
    if not admin and counted:
        _count_press(session)
    return admin


def _count_press(session: Any) -> None:
    """A member's press, ``MEMBER_PRESSES`` a day: a 429 with words past it."""
    now = time.monotonic()
    recent = [t for t in _member_presses.get(session.username, []) if now - t < 86_400]
    if len(recent) >= MEMBER_PRESSES:
        raise HTTPException(429, "You’ve got subtitles for several files today. Try again tomorrow, "
                                 "or Library health looks for these tonight.")
    _member_presses[session.username] = [*recent, now]


def _found_tracks(path: Path) -> tuple[list[str], list[str]]:
    """The found languages the menu offers (``subfinder.shown``), and those fetched but still waiting for their
    soundtrack check (docs/PLAY-NOW.md, Day 41, "A replacement is checked")."""
    from app import subfinder

    have = [side.stem for side in subfinder.shown(path)]
    return have, [side.stem for side in subfinder.fetched(path) if side.stem not in have]


def _checking_words(lang: str) -> str:
    name = subtitles._LANGUAGES.get(lang, lang.upper())
    return f"These {name} subtitles are being checked against the soundtrack. They’ll be on the menu in a few minutes."


async def _swap_track(media_id: int, how: str, request: Request, state: StateDep, session: Any,
                      pressed: bool, order: tuple[str, int] | None = None) -> str:
    """#50: "Try another subtitle" (``health.another_for``: the provider's next answer, the replaced one kept) or "Use
    the earlier subtitle" (``subsync.undo``), for the account's language; the found track's id to serve in its place.
    The same guards as Get (``_press_allowed``); Try another counts as a member's press, undo spends nothing and is
    not counted. Never written to the activity log. Failures are 4xx with words the player shows."""
    from app import health, subfinder, subsync

    began = time.time()
    _press_allowed(request, state, session, pressed, counted=how == ANOTHER_TRACK)
    lang = await asyncio.to_thread(language.account, state.db, session.username, state.settings.household_language)
    name = subtitles._LANGUAGES.get(lang, lang.upper())
    try:
        if how == ANOTHER_TRACK:
            await health.another_for(state, media_id, lang)
        else:
            path, _row = await asyncio.to_thread(_resolve, state, media_id)
            where = subfinder.folder(path)
            if where is None or not subfinder.plain(where):
                raise FileNotFoundError(lang)
            stamp = how.removeprefix(f"{UNDO_TRACK}-") if how != UNDO_TRACK else None
            await asyncio.to_thread(subsync.undo, where / f"{lang}{subfinder.SUFFIX}", stamp)
            _subtitle_tracks.clear()
    except HTTPException:
        raise
    except subfinder.NothingFound as exc:
        raise HTTPException(422, f"No other {name} subtitles to try for this file. Try again tomorrow.") from exc
    except FileNotFoundError as exc:
        raise HTTPException(422, f"There are no earlier {name} subtitles for this file.") from exc
    except subsync.Changed as exc:
        raise HTTPException(422, "The subtitles just changed. Try again in a moment.") from exc
    except (subfinder.NotConfigured, subfinder.OutOfDownloads) as exc:
        raise HTTPException(422, str(exc)) from exc
    except subfinder.ProviderError as exc:
        log.warning("subtitle search failed", extra={"media_id": media_id, "error": "ProviderError",
                                                     "status": exc.status, "detail": str(exc)})
        raise HTTPException(422, "The subtitle service is busy. Try again in a few minutes." if exc.status == 429
                            else "The subtitle service didn’t answer. Try again later.") from exc
    except (OSError, health.CheckFailed) as exc:
        log.warning("subtitle swap failed", extra={"media_id": media_id, "error": type(exc).__name__})
        raise HTTPException(422, "The subtitles couldn’t be changed. Try again later.") from exc
    from app.routers.playback import keep_tracks

    await asyncio.to_thread(keep_tracks, state.db, session.username, media_id, None,
                            json.dumps({"id": f"f{lang}", "language": lang, "forced": False}),
                            owner=(session.username == state.settings.admin_username, session.generation), before=began,
                            order=order)
    return f"f{lang}"


@router.get("/{media_id}/poster", response_class=FileResponse, dependencies=[MemberMedia])
def poster(media_id: int, state: StateDep, _: SessionDep) -> FileResponse:
    path, _row = _resolve(state, media_id, poster=True)
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if not mime.startswith("image/"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No poster for this item")
    return FileResponse(path, media_type=mime, headers={"Cache-Control": "private, max-age=3600"})


class _TrackedStreamingResponse(StreamingResponse):
    """StreamingResponse that deterministically releases direct-play tracking on disconnect/seek/cancellation."""

    def __init__(self, *args: Any, media_id: int | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._media_id = media_id

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if self._media_id is not None:
            health.direct_stream_start(self._media_id)
        try:
            await super().__call__(scope, receive, send)
        finally:
            if self._media_id is not None:
                health.direct_stream_end(self._media_id)
            aclose = getattr(self.body_iterator, "aclose", None)
            if aclose is not None:
                with contextlib.suppress(BaseException):
                    await asyncio.shield(aclose())


async def _iter_file(path: Path, start: int, length: int, *, media_id: int | None = None) -> AsyncIterator[bytes]:
    if media_id is not None:
        health.direct_stream_start(media_id)
    fh = None
    try:
        fh = await asyncio.to_thread(path.open, "rb")
        await asyncio.to_thread(fh.seek, start)
        remaining = length
        while remaining > 0:
            began = time.monotonic()
            chunk = await asyncio.to_thread(fh.read, min(CHUNK_SIZE, remaining))
            if media_id is not None:
                health.note_wait("direct", time.monotonic() - began)  # bug #3: the fit watchdog
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
    finally:
        # Release direct-play counter synchronously FIRST so CancelledError/OSError on fh.close can never wedge busy().
        if media_id is not None:
            health.direct_stream_end(media_id)
        if fh is not None:
            with contextlib.suppress(OSError, asyncio.CancelledError):
                await asyncio.shield(asyncio.to_thread(fh.close))


async def _preview(media_id: int, state: StateDep, *, clip: bool) -> FileResponse:
    path, row = await asyncio.to_thread(_resolve, state, media_id)
    if row["kind"] != "video":
        raise HTTPException(404, "No video preview for this item")
    # Reuse the last known download folders and finished sightings; never ask qBittorrent for each image.
    if row["root_index"] == 0 and str(row["rel_path"]) in await asyncio.to_thread(_coming_in_stall, state):
        raise HTTPException(404, "Preview is available when the download finishes")
    try:
        rendered = await previews.render(path, str(row["mime"]), state.settings.data_dir / "previews", clip=clip)
    except previews.PreviewUnavailable as exc:
        raise HTTPException(422, str(exc)) from exc
    return FileResponse(
        rendered, media_type="video/mp4" if clip else "image/jpeg",
        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/{media_id}/thumbnail", response_class=FileResponse, dependencies=[MemberMedia])
async def thumbnail(media_id: int, state: StateDep, _: SessionDep) -> FileResponse:
    return await _preview(media_id, state, clip=False)


@router.get("/{media_id}/preview", response_class=FileResponse, dependencies=[MemberMedia])
async def preview(media_id: int, state: StateDep, _: SessionDep) -> FileResponse:
    return await _preview(media_id, state, clip=True)


def _media_row(state: StateDep, media_id: int) -> dict[str, object]:
    with state.db.connect() as conn:
        row = conn.execute("SELECT * FROM media WHERE id = ?", (media_id,)).fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Media not found")
    return dict(row)


@router.get("/{media_id}/credits", dependencies=[MemberMedia])
async def end_credits(media_id: int, state: StateDep, _: SessionDep) -> dict[str, object]:
    """Where the closing credits start (seconds into the file), or null when there are no black credits to
    find; the player then shows its next-episode card at the fixed time before the end (docs/CREDITS.md).
    The first ask samples the file's end (a few seconds); later asks are answered from the cache.

    Day 51 (owner P0): ``start`` is set only when nothing but credits follows them, so a client that counts down
    from ``start`` never skips a post-credits scene. ``credits`` is where they start either way (the watched mark).
    When a scene may follow, ``start`` is null and ``guess`` is set: older apps then offer no card at the credits
    and treat the answer as final, which is the safe answer for a client that does not know ``credits``."""
    path, row = await asyncio.to_thread(_resolve, state, media_id)
    if row["kind"] != "video" or await asyncio.to_thread(health.not_downloaded, path):
        return {"start": None}  # mostly holes, whatever qBittorrent says: never sampled, nothing kept
    # Never scan a still-downloading file: missing tail pieces poison probe_cache with {"start": null}.
    # Ask _still_downloading() first (mirroring _partial_source) so partial.find() clears state._partial_known
    # immediately upon completion; on qBit timeout/error (still is None), fail closed unless cleared as finished.
    if row["root_index"] == 0 and not _known_finished(state, row):
        try:
            still = await asyncio.wait_for(_still_downloading(state, path, row), QBIT_WAIT_SECONDS)
        except asyncio.TimeoutError:
            still = None
        if still is True:
            return {"start": None}
        if still is None and (
            partial.recall(state, path) is not None
            or not await _cleared(state, row, any_age=getattr(state, "_coming_known", None) is None)
        ):
            return {"start": None}
    db_size, db_mtime = int(row["size"]), float(row["mtime"])
    stamp = (db_size, db_mtime)
    if db_size <= 0 or (row["root_index"] == 0 and not _known_finished(state, row)):
        try:
            st = await asyncio.to_thread(path.stat)
        except OSError:
            return {"start": None}
        if st.st_size <= 0:
            return {"start": None}
        if st.st_size != db_size or st.st_mtime != db_mtime:
            stamp = (int(st.st_size), float(st.st_mtime))
    try:
        info = await transcode.probe(path, str(row["mime"]), stamp=stamp, db=state.db)
    except transcode.TranscodeUnavailable:
        return {"start": None}
    duration = transcode._float(info.get("duration"))
    if duration is None:
        return {"start": None}
    start, final = await credits.credits_verdict(state.db, path, duration, stamp, health._low_priority(),
                                                 video=info.get("video"))
    if start is not None:
        if final:
            return {"start": start, "duration": duration}
        # A scene may follow the credits: no card at them; warm the next episode from where they start.
        return {"start": None, "credits": start, "duration": duration, "guess": start}
    # Day 24: a verdict of no credits (not a failed read) comes with where the card may be offered instead.
    if (await asyncio.to_thread(credits.cached, state.db, path, stamp))[0]:
        return {"start": None, "duration": duration, "guess": credits.guess(duration)}
    return {"start": None, "duration": duration}


@router.get("/{media_id}/trickplay.json", responses={202: {"description": "Not rendered yet; ask again later"}},
            dependencies=[MemberMedia])
async def trickplay_index(media_id: int, state: StateDep, _: SessionDep) -> Response:
    """Scrub thumbnails: sheet URLs and layout (docs/TRICKPLAY.md). Asking for them queues the file first."""
    if not state.settings.trickplay_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Scrub thumbnails are switched off")
    row = await asyncio.to_thread(_media_row, state, media_id)
    if row["kind"] != "video":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Only videos have scrub thumbnails")
    base, key = trickplay.root(state.settings), trickplay.cache_key(row)
    data = await asyncio.to_thread(trickplay.manifest, base / key)
    if data is None:
        reason = await asyncio.to_thread(trickplay.failed_reason, base, key)
        if reason is not None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"No scrub thumbnails for this file: {reason}")
        svc = trickplay.service(state)
        svc.want(media_id)
        return JSONResponse(svc.status(media_id), status_code=status.HTTP_202_ACCEPTED,
                            headers={"Retry-After": "60", "Cache-Control": "no-store"})
    await asyncio.to_thread(trickplay.touch, base / key)
    prefix = f"/api/media/{media_id}/trickplay/{key}"
    body = {k: data[k] for k in ("version", "interval", "width", "height", "columns", "rows", "count", "duration")}
    body |= {"sheets": [f"{prefix}/{i}.jpg" for i in range(int(data["sheets"]))], "bif": f"{prefix}/hd.bif"}
    # The sheet URLs carry the file's version; the index itself must be re-read when the file changes.
    return JSONResponse(body, headers={"Cache-Control": "private, no-cache"})


@router.get("/{media_id}/trickplay/{key}/{name}", response_class=FileResponse, dependencies=[MemberMedia])
async def trickplay_file(media_id: int, key: str, name: str, state: StateDep, _: SessionDep) -> FileResponse:
    """A sprite sheet (``N.jpg``) or Roku's ``hd.bif``. Immutable: the key changes whenever the file does."""
    row = await asyncio.to_thread(_media_row, state, media_id)
    if not state.settings.trickplay_enabled or key != trickplay.cache_key(row):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Thumbnails not found")
    directory = trickplay.root(state.settings) / key
    headers = {"Cache-Control": "private, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"}
    if name == "hd.bif":
        try:
            # Roku requests hd.bif during playback, so never reject it for "someone is watching" (Catch-22);
            # _bif_lock + BIF_BATCH + nice/ionice keep it lightweight, yielding only to a heavy library scan.
            path = await jobs.run(functools.partial(
                trickplay.build_bif, directory,
                busy=lambda: "library scan" if state.indexer.running else None,
            ))
        except trickplay.Deferred as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc),
                                headers={"Retry-After": "30"}) from exc
        except trickplay.Unavailable as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        return FileResponse(path, media_type="application/octet-stream", headers=headers)
    stem, _dot, ext = name.partition(".")
    if ext != "jpg" or not stem.isdigit() or len(stem) > 5:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Thumbnails not found")
    path = directory / f"{int(stem)}.jpg"
    if not await asyncio.to_thread(path.is_file):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Thumbnails not found")
    return FileResponse(path, media_type="image/jpeg", headers=headers)


def _attachment(name: str) -> str:
    """RFC 6266 attachment header: an ASCII fallback name plus the exact UTF-8 one."""
    fallback = "".join(c if c.isascii() and c.isprintable() and c not in '"\\' else "_" for c in name)
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(name, safe='')}"


@router.api_route("/{media_id}/stream", methods=["GET", "HEAD"], response_class=StreamingResponse,
                  responses={206: {"description": "Partial content"}, 416: {"description": "Range not satisfiable"}})
async def stream(
    media_id: int, request: Request, state: StateDep, session: SessionDep,
    sure: Annotated[bool, MemberMedia],
    download: bool = Query(False, description="Save the file instead of opening it"),
) -> Response:
    """Serve media with RFC 9110 single byte-range support (seeking in the browser player).

    ``?download=1`` marks it an attachment: with ``nosniff`` set, a phone that cannot play the
    container (MKV on iOS) otherwise opens the raw bytes as a text page instead of saving it. A member's saved file
    is named by the catalog, not the release (PT-13)."""
    if worker := health.service(state).captions:
        worker.foreground()
    path, row = await asyncio.to_thread(_resolve, state, media_id)
    if row["root_index"] == 0 and row["kind"] == "video" and not (
        _known_finished(state, row) and partial.recall(state, path) is None
    ):
        asked = ACCESS_ASKED.get()
        remaining = PLAYBACK_QBIT_WAIT if asked is None else asked + PLAYBACK_QBIT_WAIT - time.monotonic()
        if not sure or remaining <= 0:
            pf = partial.recall(state, path)
            # Day 47 follow-up: few blocks needs a second proof (a failed read of this file), or a whole film on a
            # disk that reports few blocks would be refused while qBittorrent is slow (health.didnt_finish)
            if pf is None and await asyncio.to_thread(health.didnt_finish, state.db, media_id, path):
                raise HTTPException(status.HTTP_409_CONFLICT, "This file is still downloading")
        else:
            try:
                pf = await _within(partial.find(state, path), remaining)
            except (QbitError, asyncio.TimeoutError):
                pf = partial.recall(state, path)
                if pf is None and await asyncio.to_thread(health.didnt_finish, state.db, media_id, path):
                    raise HTTPException(status.HTTP_409_CONFLICT, "This file is still downloading") from None
        if pf is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, "This file is still downloading")
    st = await asyncio.to_thread(path.stat)
    size = st.st_size
    etag = f'"{size:x}-{st.st_mtime_ns:x}"'
    last_mod = formatdate(st.st_mtime, usegmt=True)
    name = path.name
    if download and not state.auth.is_admin(session.username):
        name = await _member_name(state, row, session.username) + path.suffix
    headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, no-transform",
        "Content-Disposition": _attachment(name) if download else "inline",
        "ETag": etag,
        "Last-Modified": last_mod,
    }
    mime = str(row["mime"])
    raw_range = request.headers.get("range")
    if_range = request.headers.get("if-range")
    if raw_range and if_range:
        token = if_range.strip()
        if token != etag and token != last_mod:
            raw_range = None
    try:
        byte_range = parse_range(raw_range, size)
    except RangeNotSatisfiable:
        return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
    if byte_range is None:
        start, length, code = 0, size, 200
    else:
        start, length, code = byte_range.start, byte_range.length, 206
        headers["Content-Range"] = f"bytes {byte_range.start}-{byte_range.end}/{size}"
    headers["Content-Length"] = str(length)
    if request.method == "HEAD":
        return Response(status_code=code, headers=headers, media_type=mime)
    tracked = media_id if row["kind"] == "video" and not download else None
    return _TrackedStreamingResponse(_iter_file(path, start, length), media_id=tracked, status_code=code,
                                     headers=headers, media_type=mime)


DIAGNOSTICS_PER_MINUTE = 30
# #352: a lock-screen Play whose film stopped again or never moved (remote_play's ``reason``) is a fault.
REMOTE_PLAY_FAULTS = ("paused again", "no sound")


def diagnostics_limiter(state: Any) -> RateLimiter:
    limiter: RateLimiter | None = getattr(state, "_diagnostics_limiter", None)
    if limiter is None:
        limiter = state._diagnostics_limiter = RateLimiter(max_keys=1024)
    return limiter


START_MS_MAX = 3_600_000  # an hour: a start timing past it is no start (a player left paused, a clock jump)
START_FRAGMENTS_MAX = 100_000
START_KBPS_MAX = 10_000_000  # as ``kbps``: 10 Gbit/s
START_FIELDS = ("start_answer_ms", "start_first_ms", "start_second_ms", "start_playing_ms", "start_stored",
                "start_fetched", "start_kbps")
RESUME_PAUSED_MAX = 7 * 86_400_000  # a week: a film left paused that long is a new sitting, not a resume
RESUME_FIELDS = ("resume_ms", "paused_ms", "woke_ms")


DECODE_SOURCES = ("", "element", "appends", "recovery")  # #83: PlaybackDiagnostic.source


class PlaybackDiagnostic(BaseModel):
    """What the player saw on the viewer's device (no personal data)."""

    # copy_refused (day 5): both Apple engines refused this file's copied video (transcode.refuse_copy).
    # native_failed, seek_stuck (day 5, docs/IOS-PLAYBACK.md "Day 5: iPhone seek loop"): Apple's own player failed
    # (the element's MediaError); a seek the player gave up on (logged only).
    # Day 7 (docs/SECURITY.md "Day 7: server"), logged only: left_reload, a failure while the page was out of sight or
    # just back loaded the film again instead of repairing it (docs/IOS-PLAYBACK.md "Day 6: leaving the app is not
    # damage"; ``reason`` what failed, ``trigger`` "hidden" or "back", ``waited_ms`` since the page came back); pip,
    # Picture in Picture's steps (``pip``; ``error`` a refusal's name and message).
    # Day 9 (docs/STREAMING.md "Day 9: server"), logged only: quality, the player's quality steps (``quality``; the
    # link speed it measured in ``kbps``, ``reason`` what moved it).
    # Day 27 P0 (docs/PLAY-NOW.md "Day 27: Get & play starts playing"), logged only: autoplay_refused, the browser
    # refused the start's play() (``error``: its name and message), so the player waits on its Play button.
    # Day 48 (bugfinder #246, docs/IOS-PLAYBACK.md "Day 48: a Play press that does nothing"), a fault: play_stuck,
    # a Play press whose film didn't start (``error`` the refusal's name, or ""; ``code`` the element's readyState;
    # ``reason`` what the player did; ``waited_ms`` since the press): a dead press shows in the log, not only in words.
    # #276 (docs/IOS-PLAYBACK.md "Stored read deadline (12-27)"), a fault: store_slow, a read of a fragment in the
    # device's store that missed its deadline (``code`` the feed's count of them, ``waited_ms`` the wait); the NAS
    # served it.
    # #352 (docs/IOS-PLAYBACK.md "#352: Play from the lock screen after the small window closed"): pause, a pause out
    # of sight, in the small window or after a lock-screen Play (``paused_by``; ``trigger`` hidden, pip or visible;
    # ``code`` the element's readyState; ``reason`` the seconds buffered ahead and, for the page's own, the caller),
    # logged only; woke, the page's JS came back after a sleep (``waited_ms`` its length), logged only; remote_play,
    # a Play from the lock screen, Control Centre or a headset (``resume_ms`` to moving, ``waited_ms`` moving to a
    # pause again, ``woke_ms`` the sleep the press ended, ``paused_by`` that pause's), a fault when it stopped again
    # or never moved (``reason`` "paused again" or "no sound").
    event: Literal["start", "no_audio", "audio_gap", "recovered", "still_no_audio", "greedy_failed", "damaged",
                   "copy_refused", "native_failed", "seek_stuck", "left_reload", "pip", "quality", "resume",
                   "autoplay_refused", "play_stuck", "store_slow", "pause", "woke", "remote_play"]
    # Every text field is bounded (pentest PT-8: 64 KiB ``mode``/``engine`` values rolled the container's logs).
    mode: str = Field("", max_length=32)
    native: bool = False
    engine: str = Field("", max_length=16)  # native | mse | mms (hls.js on Media Source / Managed Media Source)
    greedy: bool = False  # fragments came through the device's greedy cache
    cached_fragments: int | None = None
    position: float = 0
    audio_tracks: int | None = None
    audio_bytes: int | None = None
    video_bytes: int | None = None
    muted: bool = False
    volume: float = 1
    agent: str = Field("", max_length=512)  # the player sends 160 characters; logged cut to that
    reason: str = Field("", max_length=40)  # audio_gap: what the health check saw (docs/IOS-PLAYBACK.md)
    # audio_gap: resume, seek, repair or tick. damaged: what failed there; "sound" (day 7) is kept with the spot, so
    # the title page says the sound may drop out there (health.report_played).
    trigger: str = Field("", max_length=16)
    # damaged (day 4): where the player couldn't play this copy through (its repair failed, or it skipped past), in
    # seconds of the film. Recorded in library health (health.report_played), so the title page warns before Play.
    damaged_at: float | None = Field(None, ge=0, le=1_000_000, allow_inf_nan=False)
    # #83 (docs/IOS-PLAYBACK.md "#83: one decode error reloads at the same spot"), damaged: which decode failure
    # fired. element: the element's MediaError 3; appends: two SourceBuffer append errors; recovery: a fatal media
    # error after hls.js's own recovery. "": another cause (a frozen picture, a stall, the encoder). Logged only.
    source: Literal["", "element", "appends", "recovery"] = ""

    @field_validator("source", mode="before")
    @classmethod
    def _decode_source_kept_or_dropped(cls, value: object) -> str:
        """A word the field doesn't know becomes "", so a newer player's damage report (and its spot) is kept."""
        return value if value in DECODE_SOURCES else ""

    # Day 5: what the engine said. greedy_failed: hls.js's sourceBufferName (audio, video, audiovideo) and the
    # error's name and message; native_failed: the element's MediaError code and message; seek_stuck: how long it
    # waited. (Unknown fields are dropped by the model, so each is named here.)
    source_buffer: str = Field("", max_length=16)
    error: str = Field("", max_length=160)
    code: int | None = Field(None, ge=0, le=99)
    waited_ms: int | None = Field(None, ge=0, le=86_400_000)
    # pip (day 7): the step. requested: the viewer pressed the button; entered and left: the element's events;
    # refused: requestPictureInPicture() (or WebKit's presentation mode) said no, with ``error``.
    pip: Literal["requested", "entered", "left", "refused"] | None = None
    # quality (day 9): stepped_down (the player asked for low and got it), stepped_up (back to auto), low_failed (low
    # was asked and not played: the answer's quality_reason, or X-Clearstream-Quality: auto). ``kbps``: the link speed
    # the player measured when it stepped, in kbit/s.
    quality: Literal["stepped_down", "stepped_up", "low_failed"] | None = None
    kbps: int | None = Field(None, ge=0, le=10_000_000)
    # start (day 13, docs/STREAMING.md "Day 13: server"): the web player's start timings (docs/IOS-PLAYBACK.md "Day 12:
    # player 3"), in ms: ask → answer, answer → first fragment, first → second fragment, ask (or the viewer's Play)
    # → first frame; and the greedy feed's fragments until then from the device's store and from the network. Until
    # now dropped as unknown fields, so the player squeezed them into ``reason`` too ("a45 f227 s78 p2 c0/3").
    start_answer_ms: int | None = Field(None, ge=0, le=START_MS_MAX)
    start_first_ms: int | None = Field(None, ge=0, le=START_MS_MAX)
    start_second_ms: int | None = Field(None, ge=0, le=START_MS_MAX)
    start_playing_ms: int | None = Field(None, ge=0, le=START_MS_MAX)
    start_stored: int | None = Field(None, ge=0, le=START_FRAGMENTS_MAX)
    start_fetched: int | None = Field(None, ge=0, le=START_FRAGMENTS_MAX)
    # resume (day 24, docs/STREAMING.md "Day 24 P0: play after a long pause"): the web player's Play after a pause, in
    # ms: the press → the next frame, how long it was paused, and the decoder wake → the press (None: no wake).
    resume_ms: int | None = Field(None, ge=0, le=START_MS_MAX)
    paused_ms: int | None = Field(None, ge=0, le=RESUME_PAUSED_MAX)
    woke_ms: int | None = Field(None, ge=0, le=RESUME_PAUSED_MAX)
    # Day 24 (docs/STREAMING.md "Day 24: adaptive quality, first step"): the link the start measured, in kbit/s (the
    # start's step-down measure, else its first fragments' bytes over their time on the wire), so a slow start splits
    # into the NAS's part and the network's. None: not measured (Apple's own player, a start from the device's store).
    start_kbps: int | None = Field(None, ge=0, le=START_KBPS_MAX)
    # Riptide 25 (docs/GET-AND-PLAY.md "Pause source"): what paused the film before a resume, or during a start.
    # button: the viewer's Pause (ours or the lock screen's); hold: the page's own wait or reload; hidden: a pause
    # while the page was out of sight; system: anything else (WebKit, Apple's fullscreen controls).
    paused_by: Literal["button", "system", "hidden", "hold"] | None = None

    @field_validator("paused_by", mode="before")
    @classmethod
    def _source_kept_or_dropped(cls, value: object) -> str | None:
        """A word the field doesn't know becomes None, so a newer player's report is kept."""
        return value if value in ("button", "system", "hidden", "hold") else None

    @field_validator(*START_FIELDS, *RESUME_FIELDS, mode="before")
    @classmethod
    def _start_kept_or_dropped(cls, value: object, info: ValidationInfo) -> int | None:
        """A timing the field can't hold (negative, past its bound, not a whole number) becomes None: the report and
        its other fields are kept. Before day 13 any value was accepted (as an unknown field), so a 422 here would
        lose start reports a player sends today."""
        most = START_FRAGMENTS_MAX if info.field_name in ("start_stored", "start_fetched") else (
            RESUME_PAUSED_MAX if info.field_name in ("paused_ms", "woke_ms") else START_KBPS_MAX if (
                info.field_name == "start_kbps") else START_MS_MAX)
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
            return None
        return round(value) if 0 <= value <= most else None

    @model_validator(mode="after")
    def _damaged_names_a_spot(self) -> PlaybackDiagnostic:
        if (self.event == "damaged") != (self.damaged_at is not None):
            raise ValueError("damaged_at is given with the damaged event, and only with it")
        if (self.event == "pip") != (self.pip is not None):
            raise ValueError("pip is given with the pip event, and only with it")
        if (self.event == "quality") != (self.quality is not None):
            raise ValueError("quality is given with the quality event, and only with it")
        return self


DEVICE_FALLBACK = {"device": "TV", "app": "Clearstream app", "browser": "Browser"}


def _report_device(state: Any, request: Request) -> str:
    """The reporting sign-in's name in the devices list ("Safari on iPhone", "TV"), blocking."""
    with state.db.connect() as conn:
        row = conn.execute("SELECT kind, client FROM sessions WHERE token_hash = ?",
                           (_signin(request, state),)).fetchone()
    return (row["client"] or DEVICE_FALLBACK.get(row["kind"] or "", "Browser")) if row else "Unknown device"


def _count_report(state: Any, request: Request, username: str, event: str) -> None:
    """Count a player's report for its device: the sign-in's name in the devices list (blocking)."""
    device = _report_device(state, request)
    if not health.count_report(state.db, username, device, event):
        log.info("player report not counted: the database stayed busy", extra={"event": event})


def _keep_start(state: Any, request: Request, username: str, report: PlaybackDiagnostic, media_id: int) -> None:
    """Day 14: keep a start report's timings for the administrator's per-device medians (``health.record_start``),
    blocking. A busy database drops them (the log line has them). Day 24: with its film (``media_id``)."""
    timings = {name: getattr(report, name) for name in health.START_TIMINGS}
    if all(v is None for v in timings.values()):
        return
    if not health.record_start(state.db, username, _report_device(state, request), timings, media_id=media_id):
        log.info("player start timings not kept: the database stayed busy")


@router.post("/{media_id}/diagnostic", status_code=status.HTTP_204_NO_CONTENT, response_class=Response,
             dependencies=[MemberMedia])
async def playback_diagnostic(media_id: int, report: PlaybackDiagnostic, request: Request, state: StateDep,
                              session: CsrfDep) -> Response:
    """Players report playback faults they detect (e.g. no audio decoded) to the server log, so
    problems on phones can be seen and counted. Rate limited by the mutation limiter, and per account to
    ``DIAGNOSTICS_PER_MINUTE`` (a player sends a few per video; pentest PT-8).

    ``damaged`` (day 4) also records its ``damaged_at`` spot in library health (at most
    ``health.PLAYED_SPOTS_MAX`` per file; reports near a known spot count towards it). Unknown media: 404.

    ``copy_refused`` (day 5) from an Apple client (its own User-Agent, not the report's ``agent``) marks this file
    version as not copyable for Apple: its next Apple start re-encodes from the first session
    (``transcode.refuse_copy``; docs/IOS-PLAYBACK.md "Day 5: Apple and MP4 HEVC"). From any other client it is logged
    only: other engines play copies Apple refuses. Day 6 (PT-15, docs/SECURITY.md): only for a file whose Apple plan
    copies HEVC (else logged only), and for the reporting account's Apple devices until a second account or the
    administrator reports it."""
    allowed, retry = diagnostics_limiter(state).hit(session.username, DIAGNOSTICS_PER_MINUTE)
    if not allowed:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many playback reports",
                            headers={"Retry-After": str(retry)})
    fields = report.model_dump()
    fields["agent"] = fields["agent"][:160]
    # Day 7: a reload after leaving the app and Picture in Picture's own steps are no fault; a refused PiP is.
    # Day 9: a quality step is no fault either; a low that wasn't played is.
    quiet = (report.event in ("start", "left_reload", "resume", "pause", "woke")
             or (report.event == "remote_play" and report.reason not in REMOTE_PLAY_FAULTS)
             or (report.event == "pip" and report.pip != "refused")
             or (report.event == "quality" and report.quality != "low_failed"))
    level = logging.INFO if quiet else logging.WARNING
    log.log(level, "player diagnostic", extra={"media_id": media_id, **{f"diag_{k}": v for k, v in fields.items()}})
    counted = "left_reload" if report.event == "left_reload" else "pip_refused" if report.pip == "refused" else None
    if counted:
        # Day 8: counted per account and device for the administrator's health page (health.count_report).
        await asyncio.to_thread(_count_report, state, request, session.username, counted)
    if report.event == "start":
        # Day 14 (docs/STREAMING.md "Day 14: server", item 4): its timings, for the health page's per-device medians.
        await asyncio.to_thread(_keep_start, state, request, session.username, report, media_id)
    if report.damaged_at is not None:
        try:
            # Who reported it (day-4 review): one account's report warns only that account until a second one, or
            # the administrator, reports the spot too (health._PLAYED_VISIBLE). Day 7: whether it was the sound.
            start = report.reason == "unplayable" and report.damaged_at <= health.PLAYED_START_SECONDS
            await asyncio.to_thread(health.report_played, state.db, media_id, report.damaged_at, session.username,
                                    state.auth.is_admin(session.username), sound=report.trigger == "sound",
                                    start=start)
        except LookupError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Media not found") from exc
    if report.event == "copy_refused" and transcode.apple_client(request.headers.get("user-agent")):
        # PT-15 (day 6): the report and the User-Agent are the member's own word. Only copied HEVC is marked, for
        # this account's Apple devices; for everyone's once a second account or the administrator reports it.
        path, row = await asyncio.to_thread(_resolve, state, media_id)
        stamp, mime = (int(row["size"]), float(row["mtime"])), str(row["mime"])
        refusal = await asyncio.to_thread(transcode.refuse_copy, path, stamp, mime, state.db,
                                          account=session.username, admin=state.auth.is_admin(session.username))
        marks = refusal.marks
        # Day-6 review: each outcome says what happened (a SQLite failure read as "copies no HEVC video").
        if refusal.outcome == transcode.REFUSE_NOT_HEVC:
            log.warning("copy_refused ignored: this file's Apple plan copies no HEVC video",
                        extra={"media_id": media_id})
        elif refusal.outcome == transcode.REFUSE_NO_PLAN:
            log.warning("copy_refused ignored: no plan of this file version is stored", extra={"media_id": media_id})
        elif refusal.outcome == transcode.REFUSE_UNREADABLE:
            log.warning("copy_refused not marked: the stored plans couldn't be read",
                        extra={"media_id": media_id, "error": refusal.error})
        if marks is not None:
            transcode.remember_refused(path, stamp, mime, marks)
            if refusal.outcome == transcode.REFUSE_NOT_STORED:
                log.warning("copy_refused marked in memory only, until a restart: the stored plans couldn't be written",
                            extra={"media_id": media_id, "error": refusal.error})
            log.warning("Apple refused this file's copied video; the reporter's Apple clients (every account's when "
                        "household) re-encode it from now on",
                        extra={"media_id": media_id, "household": transcode.APPLE_REFUSED in marks,
                               "accounts": len(marks[transcode.APPLE_REFUSED_BY])})
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/{media_id}/copy-refused", status_code=status.HTTP_204_NO_CONTENT, response_class=Response,
               dependencies=[MemberMedia])  # PT-13's rule, as every per-id route
async def clear_copy_refused(media_id: int, state: StateDep, session: AdminCsrfDep) -> Response:
    """The administrator clears ``copy_refused``'s mark on this file (day-5 review): Apple clients get its copied video
    again (a mark also expires after ``transcode.APPLE_REFUSED_SECONDS``). A device's own memory of the refusal
    (the player's localStorage, 30 days) is not reached from here. 204 whether or not it was marked.

    Day 7: when the stored plans couldn't be changed (SQLite busy or failing: the root SSD's stalls), 503 with
    ``Retry-After`` and words that say so, instead of 204: this process's copy is cleared all the same (Apple devices
    get the copy until a restart), but the stored marks come back after one, so the administrator is asked to try
    again."""
    path, row = await asyncio.to_thread(_resolve, state, media_id)
    stamp, mime = (int(row["size"]), float(row["mtime"])), str(row["mime"])
    try:
        stored: bool | None = await asyncio.to_thread(transcode.clear_refused, path, stamp, mime, state.db)
        failure = None
    except transcode.PlanStoreError as exc:
        stored, failure = None, exc
    cached = transcode.forget_refused(path, stamp, mime)  # the in-memory half, whatever SQLite did
    if failure is not None:
        log.warning("copy_refused clear: the stored plans couldn't be changed; they keep their marks",
                    extra={"media_id": media_id, "stage": failure.stage, "error": str(failure), "cached": cached})
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, COPY_AGAIN_NOT_STORED,
                            headers={"Retry-After": str(COPY_AGAIN_RETRY_SECONDS)})
    log.info("copy_refused mark cleared", extra={"media_id": media_id, "stored": stored, "cached": cached})
    # Day 27 (PT-94): "admin cleared the copy refused mark of <file>"
    await asyncio.to_thread(record_done, state.db, session.username, "cleared-the-copy-refused-mark-of",
                            str(row["title"]), str(media_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


COPY_AGAIN_RETRY_SECONDS = 10
COPY_AGAIN_NOT_STORED = ("Apple devices get the copied video again for now, but the change couldn’t be saved, so the "
                         "mark comes back when the server restarts. Try again in a moment.")


@router.post("/{media_id}/warm", status_code=status.HTTP_204_NO_CONTENT, response_class=Response,
             dependencies=[MemberMedia])
async def warm(media_id: int, state: StateDep, session: CsrfDep,
               at: float = Query(0, ge=0, le=10_000_000, allow_inf_nan=False,
                                 description="Where Play will start (the resume point), in seconds")) -> Response:
    """A title page shows this file: read where Play will start (and an MP4's end) into memory first
    (app/warmup.py). ``at`` uses the stored plan's duration only. Episode caption work runs independently."""
    path, row = await asyncio.to_thread(_resolve, state, media_id)
    fraction = 0.0
    if at > 0:
        stamp = (int(row["size"]), float(row["mtime"]))
        key = (str(path), stamp[0], stamp[1], str(row["mime"]), False)
        plan = transcode._probe_cache.get(key) or await asyncio.to_thread(transcode._load_plan, state.db, key)
        duration = transcode._float((plan or {}).get("duration"))
        fraction = at / duration if duration else 0.0
    from app.watch import library_episodes

    if (row["kind"] == "video" and library_episodes(str(row["rel_path"]))[1]
            and (worker := health.service(state).captions)):
        worker.offer(media_id, session.username)
    task = asyncio.create_task(warmup.warm_file(path, fraction))
    _background.add(task)  # keep a strong reference until done
    task.add_done_callback(_finish)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


QBIT_SLOW_WORDS = "qBittorrent didn’t answer in time (it may be busy). Try again in a moment."
QBIT_SLOW_RETRY = 5  # seconds: the Retry-After of that answer


def _qbit_timed_out(exc: QbitUnavailable) -> bool:
    """A running qBittorrent that answered too slowly (a read, write or pool timeout), not one that can't be reached:
    a connection that failed or never opened (``ConnectError``/``ConnectTimeout``, the breaker's own "not responding")
    keeps the "unavailable" words of ``main.qbit_unavailable``."""
    cause = exc.__cause__
    return isinstance(cause, httpx.TimeoutException) and not isinstance(cause, httpx.ConnectTimeout)


# Day 21 (docs/STREAMING.md "Day 21: the download, shown honestly"): how a downloading film's torrent moves, for the
# player's words at the end of what has downloaded. `playable_seconds` only grows when the file's contiguous start
# does: one slow piece at the front holds it still while MB/s arrive behind it, and a download that stopped holds it
# still too. `speed` (qBittorrent's) and `arriving` (pieces landed) tell the two apart.
ARRIVING_MIN_S = 8.0  # `arriving` compares with a look at least this old (a look a moment ago says nothing)
ARRIVING_KEEP_S = 60.0  # looks kept per torrent; past this with no older look, `arriving` is None (not known)
MOTION_LIST_WAIT = 1.0  # seconds playback-info waits for qBittorrent's torrent list, for `speed` only
# Day 31 P0: said of a finished copy that can't be read once a press has listed it in Library health (report_played)
UNPLAYABLE_LISTED = " It’s now listed in Library health, so it can be replaced."
UNPLAYABLE_KNOWN = " It’s listed in Library health, so it can be replaced."  # day 42: its scan (health.scan_cant_start)
INDEX_WAIT = 0.5  # day 29 P0: seconds playback-info waits for a direct MP4's index size (`index_bytes`)
INDEX_BOXES = 16  # top-level boxes walked for it (a QuickTime file can have a few before its moov)


def _index_bytes(path: Path, size: int) -> int | None:
    """Day 29 P0 (docs/STREAMING.md "Day 29: a slow line starts through HLS"): the size of an MP4's index, its
    ``moov`` box, which a browser playing the file directly downloads whole before its first frame, at the front or
    the end. Each top-level box's 8-16 byte header is read, nothing else; None for a file that isn't boxes (WebM) or
    has no ``moov`` in its first INDEX_BOXES. Read each time, not cached: no state shared between accounts."""
    try:
        with path.open("rb") as fh:
            at = 0
            for _ in range(INDEX_BOXES):
                fh.seek(at)
                head = fh.read(16)
                if len(head) < 8:
                    return None
                length, kind = int.from_bytes(head[:4], "big"), head[4:8]
                if length == 1 and len(head) == 16:
                    length = int.from_bytes(head[8:], "big")  # a 64-bit size
                elif length == 0:
                    length = size - at  # to the file's end
                if kind == b"moov":
                    return length
                if length < 8:
                    return None
                at += length
    except OSError:
        return None
    return None
PLAYBACK_QBIT_WAIT = 1.5  # day 22: seconds playback-info waits for qBittorrent's looks in all (its own timeout is 10 s)


def _download_motion(state: StateDep, pf: partial.PartialFile, pieces: list[int],
                     torrents: list[dict[str, Any]] | None) -> dict[str, object]:
    """``speed``: the torrent's download speed now (bytes/s, qBittorrent's), None when the list didn't answer or
    doesn't have it. ``arriving``: whether pieces of the torrent landed since a look ARRIVING_MIN_S to ARRIVING_KEEP_S
    ago (this viewer's own earlier playback-info asks, day 27: another's told B that someone was playing it), None
    with no such look. On the loop, no IO."""
    raw = next((t for t in torrents or () if str(t.get("hash", "")).lower() == pf.info_hash), None)
    speed = None if raw is None or raw.get("dlspeed") is None else max(0, int(raw.get("dlspeed") or 0))
    looks: dict[tuple[str | None, str], list[tuple[float, int]]] | None = getattr(state, "_download_looks", None)
    if looks is None:
        looks = state._download_looks = {}  # type: ignore[attr-defined]
    now, landed, key = time.monotonic(), pieces.count(partial.HAVE), (ACCOUNT.get(), pf.info_hash)
    for gone in [k for k, seen in looks.items() if not seen or now - seen[-1][0] > ARRIVING_KEEP_S]:
        del looks[gone]  # torrents nobody plays any more
    mine = [(at, n) for at, n in looks.get(key, []) if now - at <= ARRIVING_KEEP_S]
    older = [n for at, n in mine if now - at >= ARRIVING_MIN_S]
    arriving = landed > older[-1] if older else None
    looks[key] = [*mine, (now, landed)][-16:]
    if raw is not None and diskguard.drive_full(state, raw):
        # Error-ends-press (docs/OPENING-ENGINE.md "A full drive ends the press"): the download stopped on a full
        # drive. A viewer plays on to what is here, then the player says "The drive is full" (app.js edgeWords); the
        # stream itself keeps waiting, so it plays on by itself once there is room. Additive.
        return {"speed": speed, "arriving": arriving, "stopped": "disk_full", "stall": "disk_full"}
    stall = _stall(raw)
    return {"speed": speed, "arriving": arriving, **({"stall": stall} if stall else {})}


# #150 (docs/STREAMING.md "A stalled download says so"): why nothing arrives, in the player's plain words (app.js
# stallCause). ``engine``: the engine is restarting (app/engine.py's stand-in rows) or checking its files again;
# ``peers``: stalled with nobody connected to share it. A stop (stoppedDL) is not said: it may be the household's pause.
STALL_ENGINE_STATES = frozenset({"checkingDL", "checkingResumeData", "moving"})


def _stall(raw: dict[str, Any] | None) -> str | None:
    if raw is None:
        return None
    if raw.get("engine_away") or raw.get("state") in STALL_ENGINE_STATES:
        return "engine"
    if raw.get("state") == "stalledDL" and not (raw.get("num_seeds") or 0) + (raw.get("num_leechs") or 0):
        return "peers"
    return None


SLOW_STEP_S = 2.0  # #65: a playback-info or /hls past it logs where its time went ("slow start step")
# #65 disk lead (docs/PLAYBACK-LATENCY.md "Slow start step"): the host's I/O stall share, read only when a slow line is
# written. The database shares the small root SSD with test sandboxes, worktrees and /tmp.
PSI_IO = Path("/proc/pressure/io")


def _io_full() -> dict[str, float] | None:
    """The host's "full" I/O pressure (percent of time every task waited on disk), avg10 and avg60; None without PSI."""
    try:
        for line in PSI_IO.read_text().splitlines():
            if line.startswith("full "):
                fields = dict(part.split("=", 1) for part in line.split()[1:])
                return {"avg10": float(fields["avg10"]), "avg60": float(fields["avg60"])}
    except (OSError, ValueError, KeyError):
        pass
    return None


class _Steps:
    """#65 (docs/PLAYBACK-LATENCY.md "Slow start step"): where one playback-info or ``/hls`` ask spent its time. An
    owner's resume took 3.8 s + 3.0 s with no line naming the step. ``mark`` closes a step; ``done`` writes one line
    when the whole ask took ``SLOW_STEP_S`` or more: access (a member's check, before the handler), resolve, qbit (the
    download's looks), probe (split since #124: probe_read the stored plan, probe_ffprobe, probe_store the wait for its
    row, and probe the rest), and ``rest`` (playback-info: the rest of the answer; /hls: the keyframe index or the
    encoder's start). ``play`` says whether a press asked (playback-info's ``play=1``; an /hls start is always a
    player's), so a warm-up's slow ask is told from a press's. Milliseconds only: no title, path or account."""

    __slots__ = ("began", "last", "spent")

    def __init__(self, began: float | None = None) -> None:
        now = time.monotonic()
        self.began = now if began is None else min(began, now)
        self.last = self.began
        self.spent: dict[str, float] = {}

    def mark(self, name: str) -> None:
        now = time.monotonic()
        self.spent[name] = self.spent.get(name, 0.0) + now - self.last
        self.last = now

    def done(self, call: str, media_id: int, rest: str, failed: bool, play: bool) -> None:
        self.mark(rest)
        total = self.last - self.began
        if total < SLOW_STEP_S:
            return
        steps = {name: round(spent * 1000) for name, spent in self.spent.items()}
        log.info("slow start step", extra={"call": call, "media_id": media_id, "total_ms": round(total * 1000),
                                           "slowest": max(steps, key=steps.__getitem__), "steps_ms": steps,
                                           "failed": failed, "play": play, "io_full": _io_full()})


START_STEPS: ContextVar[_Steps | None] = ContextVar("start_steps", default=None)


def _step(name: str) -> None:
    """#65: close the current ask's step ``name`` (``_Steps.mark``); nothing outside a timed ask."""
    if (steps := START_STEPS.get()) is not None:
        steps.mark(name)


transcode.step_hook = _step  # #124: the probe's parts (probe_read, probe_ffprobe, probe_store) in the same line


@router.get("/{media_id}/playback-info", dependencies=[MemberMedia])
async def playback_info(media_id: int, request: Request, state: StateDep, session: SessionDep,
                        hevc: bool = False, play: bool = False, channel: bool = False) -> dict[str, object]:
    """``_playback_info``'s answer. Day 19 Android fixes (D19-3, docs/PLAY-NOW.md "Day 19: Android fixes"): device QA
    froze the NAS at an Up next hand-over and this ask's qBittorrent read (the piece map) ran out of time across the
    freeze; the answer said "qBittorrent is unavailable. Check that the container is running." of a running one. A
    timeout is now said as one (busy or slow, try again; 503 with Retry-After), distinct from unreachable.

    Day 27 review (M1): ``play`` says a player asks, opened by a press (web, TV, Android's start). Only then may a file
    whose start isn't here resume its paused download (``_resume_watched``); a look (Android's prefetch, the title
    page's warm-up, Get & play's plans) leaves it paused.

    Bugfinder #257 (docs/CHANNELS.md): ``channel`` is a TV channel's look; it marks the file so this sign-in's place in
    it is not written while the channel plays it. A press (``play`` without ``channel``) clears that mark first."""
    _channel_mark(session, media_id, channel, play)
    if play and (worker := health.service(state).captions):
        worker.foreground()
    steps = _Steps(ACCESS_ASKED.get())
    steps.mark("access")
    token, failed = START_STEPS.set(steps), True
    try:
        answer = await _playback_info(media_id=media_id, request=request, state=state, session=session, hevc=hevc,
                                      play=play)
        if channel is True:
            answer["opening"] = await asyncio.to_thread(_opening, state, media_id, answer.get("duration"))
        failed = False
        return answer
    except QbitUnavailable as exc:
        if not _qbit_timed_out(exc):
            raise
        log.warning("qbittorrent slow for playback-info", extra={"media_id": media_id, "error": str(exc)})
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, QBIT_SLOW_WORDS,
                            headers={"Retry-After": str(QBIT_SLOW_RETRY)}) from exc
    finally:
        START_STEPS.reset(token)
        steps.done("playback-info", media_id, "rest", failed, play)
        if failed and channel:
            channels.refused(session.username, session.digest, media_id)


def _opening(state: StateDep, media_id: int, duration: object) -> float:
    """Batch 8 (docs/CHANNELS.md "A black opening"): where a channel's title shows its first real picture, in seconds
    (0 when it opens on a picture, or when unsure), from the sample sizes the file's own index already lists
    (``vod.opening``); no picture is read for it."""
    if not isinstance(duration, int | float) or duration <= 0:
        return 0.0
    path, _row = _resolve(state, media_id)
    return vod.opening(path, float(duration))


async def _playback_info(media_id: int, request: Request, state: StateDep, session: SessionDep,
                         hevc: bool = False, play: bool = False) -> dict[str, object]:
    """How the browser should play this file: directly, or converted on the fly by ffmpeg. The administrator's answer
    also says ``copy_refused`` (day 6): the ``copy_refused`` marks in force (``transcode.refused_marks``: when, whether
    for everyone, how many accounts' own), or None, for the title page's "Copy again for Apple"; the plan's own mark
    field is nobody else's business and is left out."""
    path, row = await asyncio.to_thread(_resolve, state, media_id, scan=True)
    _step("resolve")
    scan_status, scan_result = row.pop("scan_status"), row.pop("scan_result")
    scanned = health.scan_cant_start(scan_status, scan_result)  # type: ignore[arg-type]
    mime = str(row["mime"])
    if not transcode.available():
        if mime in NEVER_DIRECT:  # the #543 review's nit 4: "direct" would hand the browser bytes it can't play
            # still_downloading None: the player shows these words; False would fetch a fresh copy, which can't help
            return {"mode": "unreadable", "still_downloading": None, "duration": None, "audio": [], "video": None,
                    "convertible": False, "reason": NO_FFMPEG_WORDS}
        return {"mode": "direct", "reason": "ffmpeg is not installed on the server.", "duration": None,
                "audio": [], "video": None, "convertible": False,
                "trickplay": bool(state.settings.trickplay_enabled)}
    # Day 22 (docs/STREAMING.md "Day 22: server", item 3): qBittorrent's looks share one PLAYBACK_QBIT_WAIT. Past it,
    # the answer is the download as last known with `download_unknown` (day 21's frozen answer took its 10 s timeout).
    # Day 23: counted from a member's access check (ACCESS_ASKED), whose looks were the first of this answer's.
    asked = ACCESS_ASKED.get()
    deadline = min(time.monotonic(), math.inf if asked is None else asked) + PLAYBACK_QBIT_WAIT
    try:
        source, key, pf = await _within(_partial_source(state, path, row, playing=False), deadline - time.monotonic())
    except asyncio.TimeoutError:  # the look goes on; until it answers, it counts as unanswered (`partial.late`)
        partial.late(state, path)
        pf = partial.recall(state, path)
        source, key = (None, None) if pf is None else (await partial.gate_for(state).url(pf, playing=False), pf.key)
    # Day 21: qBittorrent didn't answer this look (``download_unknown``): the download's state as last known, if any.
    unknown = row["root_index"] == 0 and row["kind"] == "video" and partial.unanswered(state, path)
    downloading, motion = None, {}
    if pf is not None:
        gate = partial.gate_for(state)
        pieces = gate.pieces.last(pf.info_hash) if unknown or gate.pieces.frozen() else None
        if pieces is None:  # (no map yet: asked, and a qBittorrent still not answering within the wait is a 503)
            try:
                pieces = await _within(gate.pieces.get(pf.info_hash, pf.piece(0)), deadline - time.monotonic())
            except asyncio.TimeoutError:
                partial.late(state, path)
                log.warning("qbittorrent slow for playback-info", extra={"media_id": media_id, "error": "piece map"})
                raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, QBIT_SLOW_WORDS,
                                    headers={"Retry-After": str(QBIT_SLOW_RETRY)}) from None
        else:
            unknown = True  # the map as last read: what's arriving now isn't known
        ready = await asyncio.to_thread(partial.readiness, pf, pieces, full_cache=True)
        if not ready["ready"]:
            # Day 27: a player that can't start until the start arrives. Review M1: only a player's ask says so
            # (``play``); Android's prefetch asks this of the first Continue watching card with no press.
            if play:
                _resume_watched(state, session.username, pf)
            return {"mode": "unreadable", "reason": "The start of this file is still downloading. Try again shortly.",
                    "still_downloading": True, "duration": None, "audio": [], "video": None, "convertible": False}
        downloading = ready["head_fraction"]
    if pf is not None and unknown:
        motion = {"speed": None, "arriving": None}  # not known; an old map's count is no look (`arriving`)
    elif pf is not None:
        try:  # partial.find read the list a moment ago: qBittorrent's 1 s read cache answers. A list that takes longer
            # (a slow qBittorrent: its own timeout is 10 s) isn't waited for; the shared read goes on for others.
            listed = await asyncio.wait_for(state.qbit.torrents(), MOTION_LIST_WAIT)
        except (QbitError, asyncio.TimeoutError):
            listed = None  # the speed isn't known; the answer is still the answer
        motion = _download_motion(state, pf, pieces, listed)
    _step("qbit")
    if (pf is None and not unknown and row["kind"] == "video" and scan_status in health.READ_FAILED
            and await asyncio.to_thread(health.not_downloaded, path)):
        # Day 47 follow-up (docs/PLAY-NOW.md "Day 47: Play decides from the disk"): Play never opens a copy that can't
        # play. Decided at the press from the disk as it is now (a stat, only when the current scan's read failed),
        # never from the scan alone: mostly unwritten, no client holding it (pf, qBittorrent answered), and Library
        # health's read of this same file failed (SCAN_JOIN, no extra query). Few blocks alone is no proof (a network
        # share or a compressing disk can report 0 for a whole file). The 34004 class: a verdict from before the
        # day-31 not_downloaded mark ("bad", gaps only) passed scan_cant_start and opened a player that stalled. The
        # web player takes the next good copy (freshCopy), or Get & play; the apps show these words.
        return {"mode": "unreadable", "reason": health.DIDNT_FINISH_WORDS,
                "still_downloading": False, "duration": None, "audio": [], "video": None, "convertible": False}
    if scanned and pf is None and not unknown and row["kind"] == "video":
        # Day 42 (docs/STREAMING.md "Day 42: Play from the Library card"): a copy Library health's current scan says
        # has nothing to start (health.scan_cant_start: unreadable, empty, no picture, or stopping within 2 s), with
        # no download writing it, is answered as one, from any Play: the Library show card opened the player on a
        # never-fetched file whose first second probes fine, and it sat at 0:00 until "This copy ends early". The web
        # player fetches a fresh copy (freshCopy), as the title sheet's Play does. Review: never a player's report
        # (wont_start's, kept 90 days) nor a later bad spot. Before the probe, so a look (play=False: Android's
        # prefetch, warm-ups) stores no plan and writes nothing. A copy still downloading never gets here (pf).
        why = health.scan_why(scan_status, scan_result)  # type: ignore[arg-type]  # #156 1b-ii, as below
        return {"mode": "unreadable", "reason": f"This copy can’t be played.{UNPLAYABLE_KNOWN}",
                "still_downloading": False, "duration": None, "audio": [], "video": None, "convertible": False,
                **({"why": why} if why else {})}
    try:
        info = await transcode.probe(path, mime, hevc=hevc, source=source, key=key,
                                     stamp=(int(row["size"]), float(row["mtime"])), db=state.db,
                                     apple=transcode.apple_client(request.headers.get("user-agent")),
                                     account=session.username)
        _step("probe")
    except transcode.TranscodeUnavailable as exc:
        _step("probe")
        log.warning("media probe failed", extra={"media_id": media_id, "reason": str(exc), "error": exc.detail})
        if row["kind"] != "video":
            return {"mode": "direct", "reason": str(exc), "duration": None, "audio": [], "video": None,
                    "convertible": False}
        info = {"video": None, "why": "wrong_colours" if str(exc) == transcode.WRONG_COLOURS else None}
        if exc.transient:  # no proof the copy is bad (a timeout, an I/O error): try again; never marked, never fetched
            return {"mode": "unreadable", "still_downloading": None, "duration": None, "audio": [], "video": None,
                    "convertible": False,
                    "reason": ("Your library couldn’t read this file just now. If its drive is waking up, "
                               "try again in a moment.")}
    if row["kind"] == "video" and info["video"] is None:
        # A partially downloaded file is mostly zeros until its first pieces arrive. Only a file a download is still
        # writing gets that excuse (user team day 3, U5: a finished, damaged file said "It may still be downloading").
        # `still_downloading` tells the player which: None when the download client didn't answer.
        try:
            still = True if pf is not None else None if unknown else await _within(
                _still_downloading(state, path, row), deadline - time.monotonic())
        except asyncio.TimeoutError:
            still = None  # day 22: within playback-info's qBittorrent wait, as `unknown`
        # Day 31 P0 (docs/PLAY-NOW.md "Day 31: a copy that can't play"): a finished copy that can't be read is the
        # copy's fault. A press (``play``) records it as a spot at 0:00 in Library health, as a player's own report
        # would (``report_played``: this account's until a second one or the administrator reports it), so this
        # account's next Play goes straight to Get & play (``health.wont_start``). The caretaker's dedupe ranking sees
        # only confirmed spots (an unconfirmed one is not known to everyone); its fix pass also counts this account's
        # can't-start report (``caretaker._fix_spots``;
        # ``server=True``: this is the server's own evidence, unlike a player's "unplayable"), so the copy is fixed
        # or replaced overnight, a few a night at most. The web player fetches a fresh copy instead of showing
        # these words; an app that shows them says what is true and what happens next, never "corrupt".
        listed = False
        if still is False and play:
            with contextlib.suppress(LookupError):
                listed = await asyncio.to_thread(health.report_played, state.db, media_id, 0, session.username,
                                                 state.auth.is_admin(session.username), start=True,
                                                 server=True)
        reason = ("This file isn’t playable yet. It may still be downloading." if still
                  else f"This copy can’t be played.{UNPLAYABLE_LISTED if listed else ''}" if still is False
                  else "This copy can’t be played right now. If it is still downloading, try again in a moment.")
        # #156 1b-ii: why this copy can't play, when it is the picture itself (Dolby Vision only): the player offers
        # Switch copy or Get another copy without such copies, instead of fetching by itself. Additive.
        why = {"why": info["why"]} if info.get("why") and still is False else {}
        return {"mode": "unreadable", "reason": reason, "still_downloading": still,
                "duration": None, "audio": [], "video": None, "convertible": False, **why}
    result = {k: v for k, v in info.items() if k not in ("copy_video", transcode.APPLE_REFUSED)} | {"convertible": True}
    # Day 16 (U16-2, docs/STREAMING.md "Day 16: streaming"): the most bit/s each quality carries for this film, its
    # source-capped picture included, so a player's slow-link maths needn't assume the ceilings. Additive.
    result["rates"] = transcode.rates(info)
    # #256 (docs/GPU-ENCODING.md "Quality steps for away from home"): the same for ``quality=720`` and ``1080``.
    result["step_rates"] = transcode.step_rates(info)
    if transcode.low_not_lower(info, int(row["size"]) if source is None else None):
        # Day 11 follow-up (U11-3, docs/STREAMING.md): no lower quality is offered for this film, ever (a player can
        # leave Lower out and Auto need not step down). Additive: today's players ignore it. Day 17: a film auto
        # converts too, by ``rates`` (``low_not_lower``); a downloading file's size says nothing (as on /hls).
        result |= {"low_code": transcode.LOW_CODES[transcode.LOW_NOT_LOWER], "low_reason": transcode.LOW_NOT_LOWER}
    elif info.get("copy_video") and info.get("video") and await _gpu_absent():
        # Day 12 (docs/STREAMING.md "Day 12: server"): no GPU on this NAS for as long as it runs, so no lower quality
        # of a film the copy plays (``low_refused``'s LOW_NO_GPU) for the whole viewing. A film auto converts still
        # gets one (on the CPU). Not said for a GPU switched off for now or still being checked. Day 18: nor for a
        # picture the CPU can take (``cpu_low_fits``): event /hls gives its ``low`` on the CPU while a core is free
        # (a busy processor is said by /hls, "cpu_busy", which may change), and NVENC's sizes don't matter here. Day 19:
        # native VOD (Apple's own player) gives it too, so this answer and an Apple client's /hls agree. #229: a 4K
        # copy at up to 30 frames/s fits too (one at a time, which /hls says as "cpu_busy").
        if not transcode.cpu_low_fits(info):
            result |= {"low_code": transcode.LOW_CODES[transcode.LOW_NO_GPU], "low_reason": transcode.LOW_NO_GPU}
    elif info.get("copy_video") and info.get("video") and not transcode.gpu_sizes(info | transcode.LOW)[1]:
        # Day 13 (docs/STREAMING.md "Day 13: server"): NVENC can't take this film's picture once fitted for ``low``
        # (``low_refused``'s LOW_GPU_SIZE, in its order: after not_lower and no_gpu), which never changes for the film.
        result |= {"low_code": transcode.LOW_CODES[transcode.LOW_GPU_SIZE], "low_reason": transcode.LOW_GPU_SIZE}
    if state.auth.is_admin(session.username):
        stamp = (int(row["size"]), float(row["mtime"]))
        cached = transcode.cached_plans(path, stamp, mime)  # the cache on the event loop, only SQLite in the thread
        result["copy_refused"] = await asyncio.to_thread(transcode.refused_marks, path, stamp, mime, state.db, cached)
    # #256 (docs/STREAMING.md "Automatic quality steps"): the player's automatic 720/1080 steps, on unless the server
    # turns them off (``settings.auto_steps``). Additive: a player that knows no steps ignores it.
    result["auto_steps"] = bool(state.settings.auto_steps)
    if result["mode"] == "direct" and pf is None and not unknown and row["kind"] == "video":
        # Day 29 P0 (docs/STREAMING.md "Day 29: a slow line starts through HLS"): how big the file's index is, so a
        # player on a slow line can start through HLS instead (app.js slowLine). Additive; left out when not known.
        try:
            index = await asyncio.wait_for(asyncio.to_thread(_index_bytes, path, int(row["size"])), INDEX_WAIT)
        except asyncio.TimeoutError:
            index = None  # a slow disk: the answer goes without it
        except Exception:  # noqa: BLE001 - review: a box size past 2**63 raised ValueError at seek, and a 500 here
            index = None   # was a film that wouldn't play at all; the answer goes without it
            log.debug("index size not read", exc_info=True)
        if index is not None:
            result["index_bytes"] = index
    if downloading is not None:
        # Browsers would read the missing pieces as zeros: always go through ffmpeg and the gate.
        if result["mode"] == "direct":
            result |= {"mode": "remux"}
        duration = float(info.get("duration") or 0)
        result["downloading"] = {
            "fraction": downloading,
            "playable_seconds": duration * downloading if duration else None,
            # Day 29: what downloads it, for the player's diagnostics (5 taps on Options); additive
            "holder": "engine" if partial.engine_holds(state.qbit, pf.info_hash) else "qbittorrent",
            **motion,  # day 21: `speed`, `arriving` (_download_motion); additive
        }
    if unknown:
        # Day 21 (docs/STREAMING.md "Day 21: a qBittorrent timeout"): qBittorrent didn't answer, so this answer can't
        # say whether the download finished. `downloading` (if any) is as last known; without it, not "finished" but
        # unknown. Never hand out direct play on a file that may still be sparse on disk.
        if result["mode"] == "direct":
            result |= {"mode": "remux"}
        result["download_unknown"] = True
    result["trickplay"] = bool(state.settings.trickplay_enabled)
    return result | await _language_choice(state, session.username, result.get("audio"))


async def _language_choice(state: StateDep, username: str, audio: object) -> dict[str, object]:
    """Day 28 (app/language.py; owner: "it defaults to another language in audio and or subtitles"): the account's
    ``language``, the soundtrack its players start in (``audio_pick``), and an untagged track's language taken from
    its title (copies: the plan's own list is shared; a tag is passed on as it is, which kept picks compare with)."""
    lang = await asyncio.to_thread(language.account, state.db, username, state.settings.household_language)
    tracks = [dict(a, language=language.of(None, a.get("title")) or a.get("language"))
              if str(a.get("language") or "").lower() in subtitles.UNKNOWN_TAGS | {""} else dict(a)
              for a in audio if isinstance(a, dict)] if isinstance(audio, list) else []
    return {"language": lang, "audio": tracks, "audio_pick": language.pick_audio(tracks, lang)}


@router.get("/{media_id}/transcode", response_class=StreamingResponse, dependencies=[MemberMedia])
async def transcoded(
    media_id: int,
    request: Request,
    state: StateDep,
    session: SessionDep,
    start: float = Query(0, ge=0, le=10_000_000, allow_inf_nan=False),
    audio: int = Query(0, ge=0, le=64),
    force: bool = Query(False, description="Re-encode video even if it could be copied"),
    hevc: bool = Query(False, description="Client supports hvc1 HEVC in MP4"),
) -> StreamingResponse:
    """Fragmented MP4 converted on the fly, starting ``start`` seconds in. Seek by re-requesting."""
    path, row = await asyncio.to_thread(_resolve, state, media_id)
    if not transcode.available():
        raise HTTPException(status.HTTP_501_NOT_IMPLEMENTED, "ffmpeg is not installed on the server")
    source, key, pf = await _partial_source(state, path, row)
    try:
        info = await transcode.probe(path, str(row["mime"]), hevc=hevc, source=source, key=key,
                                     stamp=(int(row["size"]), float(row["mtime"])), db=state.db,
                                     apple=transcode.apple_client(request.headers.get("user-agent")),
                                     account=session.username)
    except transcode.TranscodeUnavailable as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    if force:
        info = info | transcode.FORCED
    if not info["copy_video"]:
        await _cuda_mark(state, path)  # day 11
    # Day 14 (PT-43): each request (a seek re-requests) is an encoder start of the account's budget (``encoder_start``):
    # 490 spawns in 10 s from one sign-in before.
    if retry := encoder_start(state, session.username):
        account_limit = HLS_ACCOUNT_FACTOR * HLS_STARTS_PER_WINDOW  # the event-HLS account 429's words
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            f"This account's screens started films {account_limit} times in a few seconds. Try again "
                            f"in {retry} seconds.", headers={"Retry-After": str(retry)})
    try:  # this account's share of the conversions (pentest PT-3)
        seat = transcode.claim_stream(session.username, _signin(request, state))
    except transcode.AccountLimit as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except transcode.TranscodeBusy as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc), headers={"Retry-After": "5"}) from exc
    seat.media_id = media_id  # type: ignore[attr-defined]  # lets readyahead._watched see active progressive streams
    health.notify_play()
    _resume_watched(state, session.username, pf)  # day 27; review m3: once it streams, never on a refusal
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    return StreamingResponse(transcode.stream(path, info, start, audio, source, seat), media_type="video/mp4",
                             headers=headers)


# Day 11 (docs/GPU-ENCODING.md "Day 11: a per-film skip-cuda mark"): how long a re-encode's start waits for its film's
# stored skip-cuda mark. One read per film per process, but on a stalled disk the start goes on without it, as on day 10
# (a cuda start that loses its picture again before nvenc takes over: well under a second).
CUDA_MARK_WAIT = 1.0


async def _cuda_mark(state: StateDep, path: Path) -> None:
    """Bring this film's stored skip-cuda mark into memory before a re-encode starts (``transcode.load_cuda_lost``)."""
    if transcode.skips_cuda(path) or str(path) in transcode._cuda_checked:
        return
    transcode.use_db(state.db)
    try:
        await asyncio.wait_for(asyncio.to_thread(transcode.load_cuda_lost, path), CUDA_MARK_WAIT)
    except asyncio.TimeoutError:
        log.warning("skip-cuda mark not read in time: the start goes on without it", extra={"path": path.name})


def _low_note(reason: str, request: Request, state: StateDep, media_id: int) -> dict[str, str]:
    """Day 11: ``quality_reason`` (the words shown, as before) and ``quality_code`` (``transcode.LOW_CODES``) for a
    refused ``low``; LOW_PARKED when this screen's own paused ``low`` of this film went to another screen
    (``screen_reason``)."""
    words = transcode.screen_reason(reason, _signin(request, state), media_id)
    code = transcode.LOW_CODES.get(words)
    return {"quality_reason": words} | ({"quality_code": code} if code else {})


_CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def _client_id(request: Request) -> str:
    """Optional per-tab/app instance id (``X-Clearstream-Client-Id``); malformed values are ignored and never logged."""
    raw = (request.headers.get("x-clearstream-client-id") or "").strip()
    return raw if _CLIENT_ID_RE.match(raw) else ""


def _channel_mark(session: Any, media_id: int, channel: bool, play: bool) -> None:
    """Bugfinder #257 (docs/CHANNELS.md): a channel's ask marks the file for this sign-in; a normal play clears it.
    A refused channel ask (404, 409, 503, or an answer that started nothing) takes the mark back unless a channel
    stream of the file already started (``channels.refused``)."""
    if channel:
        channels.mark(session.username, session.digest, media_id)
    elif play:
        channels.clear(session.username, session.digest, media_id)


_START_NUMBER_RE = re.compile(r"^[0-9]{1,16}$")


def _start_number(request: Request) -> int:
    """#185 r2: the screen's rising start number (``X-Clearstream-Start``, the TV app sends it with its client id); 0
    when absent or malformed. ``transcode.fence_start`` refuses a start older than the newest from that screen."""
    raw = (request.headers.get("x-clearstream-start") or "").strip()
    return int(raw) if _START_NUMBER_RE.match(raw) else 0


def _signin(request: Request, state: StateDep) -> str:
    """sha256 hex of the request's sign-in token: which screen asks (playback tokens, per-account shares). Day 11,
    PT-34: the digest of the session row it signed in to (AuthService.signin_digest), so a film started with a moved
    session's old cookie is that session's and ends at its sign-out (it was sha256(old), which no revoke named)."""
    token = session_token(request, state.settings)[0] or ""
    return state.auth.signin_digest(token) if token else ""


# Day 12 (pentest PT-39, docs/SECURITY.md "Day 12: PT-38 to PT-40"): a refused ``low`` from a client without
# ``only_low`` starts the copy on event HLS, and each repeat started another (the screen's own earlier one replaced): 40
# asks, 40 encoder starts in 1.76 s. The copy a refused low started is kept here by (sign-in, film, audio track, hevc,
# partial source); a repeat from the same screen with the same keys gets that session again while it plays and its
# playlist reaches the asked start (``_reaches``). Only a copy a refused low started: a screen's own playing session
# is never handed back as an answer (the day-11 web player DELETEs the session a refused low answers with).
_REFUSED_COPIES_MAX = 256
REUSE_AHEAD_SECONDS = 30.0  # a running copy writes far faster than real time: this much past its edge comes in a moment
_refused_copies: dict[tuple[str, int, int, bool, str], str] = {}


def _refused_copy(key: tuple[str, int, int, bool, str], account: str) -> transcode.HlsSession | None:
    """The copy an earlier refused ``low`` of this screen started (``_refused_copies``), still playing."""
    event = transcode._hls.get(_refused_copies.get(key, ""))
    if event is None:
        _refused_copies.pop(key, None)
        return None
    return event if event.account == account and not event.encoding and event.quality == "auto" else None


def _reaches(event: transcode.HlsSession, start: float) -> bool:
    """Blocking: does this event session's playlist hold ``start`` in a segment not pruned yet, or end at most
    REUSE_AHEAD_SECONDS before it with its encoder still writing?"""
    if start < event.start:
        return False
    try:
        listed = [float(m) for m in transcode._EXTINF_RE.findall((event.directory / "index.m3u8").read_bytes())]
    except (OSError, ValueError):
        listed = []
    at = event.start
    for index, seconds in enumerate(listed):
        if start < at + seconds:
            return index >= event.floor
        at += seconds
    return event.process.returncode is None and len(listed) >= event.floor and start < at + REUSE_AHEAD_SECONDS


# Day 12 follow-up (docs/STREAMING.md "Day 12 follow-up: server"; PT-39's remainder): each event-HLS start of a screen
# replaces its last one, so asks for far-apart starts (any quality) each started an encoder, as fast as they came. A
# sign-in now starts at most HLS_STARTS_PER_WINDOW event sessions per HLS_START_WINDOW seconds; past that the ask gets
# 429 with Retry-After (the web player's ``slowDown`` waits it and loads the newest spot). The real web player's busiest
# normal 10 s, measured in tests/player_harness.js: 11 asks for ten quick taps of → (each tap a new start on event HLS),
# 6 for "Reconnecting…" or a busy NAS (1, 1, 2, 4 s backoff), 1 for Auto's step down. The TV adds presses up into one
# seek per 0.7 s (14 in 10 s at most). A reused refused copy, an ``only_low`` refusal, native VOD and a revived parked
# session start no event session and are not counted.
HLS_START_WINDOW = 10.0
HLS_STARTS_PER_WINDOW = 20
# Day 13 (pentest PT-41, docs/SECURITY.md "Day 13: PT-41 and PT-42"): an account holds any number of sign-ins (fresh
# logins, device codes), each with its own budget above, so 10 sign-ins of one account started 200 encoders per 10 s,
# each stopping one of the account's ACCOUNT_STREAMS sessions on the shared GPU/CPU. The account as a whole now starts
# at most HLS_ACCOUNT_FACTOR times a sign-in's budget (40 per 10 s): past that each of its screens gets 429 with
# Retry-After. Its real screens' busiest normal 10 s (day 12: web 11, TV 14, Android 5) add up to 30 for three at once.
# A sign-in's own 429 comes first and isn't counted here, so one screen hammering its own limit leaves the others 20.
# Read on every ask, so the sandbox's ``--start-limit`` scales both.
HLS_ACCOUNT_FACTOR = 2


def hls_start_limiter(state: Any) -> RateLimiter:
    limiter: RateLimiter | None = getattr(state, "_hls_start_limiter", None)
    if limiter is None:
        limiter = state._hls_start_limiter = RateLimiter(HLS_START_WINDOW, max_keys=1024)
    return limiter


def hls_account_limiter(state: Any) -> RateLimiter:
    """Day 13 (PT-41): event-HLS starts per account, beside ``hls_start_limiter``'s per sign-in. Day 14 (PT-43): every
    encoder start of the account (``encoder_start``)."""
    limiter: RateLimiter | None = getattr(state, "_hls_account_limiter", None)
    if limiter is None:
        limiter = state._hls_account_limiter = RateLimiter(HLS_START_WINDOW, max_keys=1024)
    return limiter


# Day 14 (pentest PT-43, docs/SECURITY.md "Day 14: PT-43 to PT-46"): the account's budget covered event-HLS starts only.
# In 10 s one sign-in spawned 113 encoders with native-VOD starts and a probe each, 212 with seeks in one native-VOD
# session and 490 with `/transcode` re-requests, where event HLS gave 20 and then 429. Now one budget per account,
# HLS_ACCOUNT_FACTOR x HLS_STARTS_PER_WINDOW (40) encoder starts per HLS_START_WINDOW, is shared by event-HLS starts
# (``_hls_start``, 429), native-VOD run starts (``vod._start_run``: 503 with Retry-After, a fragment's answer) and
# ``/transcode`` (429). Sized from each player's busiest normal 10 s, in encoder starts: the web player 11 on event HLS
# (day 12, ten quick taps) and at most 11 on native VOD (its greedy feed downloads one fragment at a time, newest
# request first, so a seek is at most one run start), the TV 14 (native-VOD seeks after 700 ms of quiet; its event
# seeks are 5 since day 12), Android 5, Roku at most one per committed seek (the Video node's trick play). A phone, a
# TV and an Android device at their busiest at once make 30; the account plays on ACCOUNT_STREAMS (2) screens.
def encoder_start(state: Any, account: str) -> int:
    """Use one of the account's encoder starts: 0, or (none left, nothing used) the seconds until one is free."""
    allowed, retry = hls_account_limiter(state).hit(account, HLS_ACCOUNT_FACTOR * HLS_STARTS_PER_WINDOW)
    return 0 if allowed else retry


def _start_budget(state: Any, account: str) -> Any:
    """``vod.VodSession.budget`` for a native-VOD session of this account (day 14, PT-43)."""
    return lambda: encoder_start(state, account)


def _keep_refused_copy(key: tuple[str, int, int, bool, str], event: transcode.HlsSession) -> None:
    _refused_copies.pop(key, None)
    _refused_copies[key] = event.id
    while len(_refused_copies) > _REFUSED_COPIES_MAX:
        _refused_copies.pop(next(iter(_refused_copies)))


# Safari and every iOS browser refuse a progressive stream without byte ranges, so Apple clients
# play the same conversion as native HLS: one ffmpeg session per player writes segments that the
# browser fetches on its own schedule.
@router.get("/{media_id}/hls", dependencies=[MemberMedia])
async def hls_session(
    media_id: int,
    request: Request,
    state: StateDep,
    session: SessionDep,
    start: float = Query(0, ge=0, le=10_000_000, allow_inf_nan=False),
    audio: int = Query(0, ge=0, le=64),
    force: bool = Query(False, description="Re-encode video even if it could be copied"),
    hevc: bool = Query(False, description="Client supports hvc1 HEVC in MP4"),
    native_vod: bool = Query(False, description="Full-timeline native HLS for a completed movie"),
    quality: Literal["auto", "low", "720", "1080"] = Query(
        "auto", description="low: 480p at 1 Mbit/s for a slow link (day 8); 720 / 1080: a converted step for a screen "
                            "away from home (#256, docs/GPU-ENCODING.md)"),
    only_low: bool = Query(False, description="Day 12: the player already plays this film; a refused low starts "
                                              "nothing and the answer has no session"),
    warm: bool = Query(False, description="Day 14: a seamless switch; this screen's own session of this film plays on "
                                          "while this one starts, outside the account's count"),
    all_audio: bool = Query(False, description="Day 25: native VOD carries every soundtrack, in the file's order, "
                                               "when it can; the answer's audio_tracks is then \"all\""),
    keep: bool = Query(False, description="12-28: this client keeps a real pause alive itself (a keep probe or a "
                                          "paused /stats beat), so a bare playlist read keeps its event session only "
                                          "transcode.HLS_PLAYLIST_ONLY_SECONDS (the web page: X-Clearstream-Keep: 1)"),
    fast_start: bool = Query(False, description="Slice 3: client runs early startup playlist refresh; enable 1 s "
                                                "opening transcode segment and segment-0 playlist release"),
    exact_start: bool = Query(False, description="Slice 4: forward-only hls.js greedy Native VOD client; start first "
                                                 "resume encoder at the asked fragment without START_BACK pre-encode"),
    channel: bool = Query(False, description="Bugfinder #257: a TV channel's play (docs/CHANNELS.md): never written "
                                             "as a place, and never stops another screen's stream"),
    ahead: bool = Query(False, description="Batch 8 (docs/CHANNELS.md): with channel, the channel's next title, "
                                           "started before the current one ends; refused rather than stopping any "
                                           "stream, this screen's own included"),
) -> dict[str, str | float]:
    """Start an HLS conversion session beginning ``start`` seconds in; returns its playlist URL.

    Day 8 (U6-5, docs/STREAMING.md "Day 8: server"): ``quality=low`` asks for the slow-link rendition. The answer's
    ``quality`` says what the session plays; ``quality_reason`` says why, when ``low`` was asked and not given. Day 11:
    with ``quality_code`` beside it (``transcode.LOW_CODES``), and LOW_PARKED ("parked") for a screen whose paused
    ``low`` was given to another screen's re-encode (``_low_note``).

    Day 12 (docs/STREAMING.md "Day 12: server"): ``only_low`` is a ``low`` ask from a player that already plays this
    film (the web player's ask-first Lower). A refusal, before the start or at its last step, is answered as
    ``{"quality": "auto", "quality_reason", "quality_code"}`` with no ``session``: nothing was started, nothing
    stopped. Without it (every older client) a refused ``low`` still starts the copy, as before.

    Day 13 (docs/STREAMING.md "Day 13: server"): every ask is logged once, "hls start" or "hls start refused"
    (``_log_hls_ask``): the access log has no query string, so the day-12 evidence pass couldn't see a start's spot,
    quality or mode, nor why one was refused.

    Day 14 (docs/STREAMING.md "Day 14: server", item 1): ``warm`` is the web player's seamless switch. This screen's
    own session of this film is left out of the account's ACCOUNT_STREAMS while this one starts, so the start never
    stops the stream the switch plays on; that one ends at the switch, or ``transcode.WARM_KEEP_SECONDS`` later.

    Day 25 (docs/STREAMING.md "Day 25: every soundtrack in one session"): ``all_audio`` asks native VOD for every
    soundtrack in each fragment, in the file's order, so the Android app switches by track selection. Given only
    where ``transcode.every_audio`` allows it; the answer then says ``"audio_tracks": "all"``. Event HLS ignores it."""
    if worker := health.service(state).captions:
        worker.foreground()
    asked = {"at": start, "audio": audio, "force": force, "hevc": hevc, "native_vod": native_vod,
             "quality_asked": quality, "only_low": only_low, "warm": warm, "all_audio": all_audio,
             **({"fast_start": True} if fast_start else {}),
             **({"exact_start": True} if exact_start else {}),
             **({"channel": True} if channel else {})}
    ahead = ahead is True and channel is True  # called directly (tests), an unset Query is truthy
    if ahead:
        asked["ahead"] = True
    seen: dict[str, Any] = {}
    steps = _Steps(ACCESS_ASKED.get())
    steps.mark("access")
    token, failed = START_STEPS.set(steps), True
    _channel_mark(session, media_id, channel, True)
    try:
        with channels.starting_channel() if channel else contextlib.nullcontext(), \
                channels.ahead_channel() if ahead else contextlib.nullcontext():
            answer = await _hls_start(media_id, request, state, session, start, audio, force, hevc, native_vod,
                                      quality, only_low, seen, warm, all_audio, fast_start, exact_start)
        failed = False
    except HTTPException as exc:
        _log_hls_ask(media_id, request, state, asked, None, seen, exc)
        raise
    finally:
        START_STEPS.reset(token)
        steps.done("hls", media_id, "start", failed, True)
        if failed and channel:
            channels.refused(session.username, session.digest, media_id)
    _log_hls_ask(media_id, request, state, asked, answer, seen)
    if channel and isinstance(answer.get("session"), str):
        channels.started(str(answer["session"]))
        if ahead:
            channels.ahead_started(str(answer["session"]))
        channels.played(session.username, session.digest, media_id)
    elif channel:  # N4: an answer that started nothing (an ``only_low`` refusal)
        channels.refused(session.username, session.digest, media_id)
    if "session" in answer:
        # Day 27: whichever press opened the player. Review m3: only once a session started, so a 409, 422 or 429
        # (or an ``only_low`` refusal) resumes nothing and moves nothing to the front.
        _resume_watched(state, session.username, seen.get("partial"))
        health.notify_play()
        # 12-28 (#1171): `is True`, a direct call's Query(False) default is truthy; the web page says it by header.
        if keep is True or request.headers.get("x-clearstream-keep") == "1":
            transcode.hls_keeps(str(answer["session"]))
    return answer


# Day 13: the HTTP refusals of ``/hls``, by status, as the log's ``code``.
HLS_REFUSAL_CODES = {404: "not_found", 409: "account_limit", 422: "unplayable", 429: "start_limit", 501: "no_ffmpeg",
                     503: "busy"}
# Day-13 review: the account's start budget (PT-41) refuses with 429 too; its own code (``seen["code"]``) beats the
# status's, so the log tells an account over its budget from one screen over its own.
ACCOUNT_START_LIMIT = "account_start_limit"


def _refused_line(state: Any, screen: str, code: str) -> int | None:
    """Day 14 follow-up: one "hls start refused" line per screen and code per window, through the rate limiter's own
    aggregation (``middleware._refusal_line``, PT-46: its window, 60 s, and its REFUSAL_LOG_KEYS bound, the two kinds of
    key side by side). None: this window's line is written already; else the count to write as ``suppressed``."""
    from app.middleware import _refusal_line

    return _refusal_line(state, f"hls:{screen}:{code}")


def _log_hls_ask(media_id: int, request: Request, state: StateDep, asked: dict[str, Any],
                 answer: dict[str, Any] | None, seen: dict[str, Any], refusal: HTTPException | None = None) -> None:
    """Day 13: one line per ``/hls`` ask. "hls start": where it was asked (``at``) and where the session begins
    (``begins``), the quality asked and played (and ``code``, the ``quality_code``, when ``low`` was refused), ``mode``
    (copy, convert, native), ``encoder`` (event HLS: the encoder that started; native VOD starts its encoder at the
    first fragment, so None, with ``gpu_held`` for a ``low``), ``reused`` (a refused ``low``'s running copy handed back,
    PT-39). "hls start refused": ``status`` and ``code`` (``HLS_REFUSAL_CODES``, or the ``quality_code`` of an
    ``only_low`` refusal, 200, nothing started), ``retry_after`` for a 429/503. ``screen``: 8 hex characters of a hash
    of the sign-in's digest, to group one screen's asks; never a token, the digest, a playlist URL or an account.

    Day 14 follow-up (docs/STREAMING.md "Day 14 follow-up: server", item 3): "hls start refused" is written once per
    screen and ``code`` per window (``_refused_line``), with ``suppressed``: that screen's refusals of that code since
    its last line that wrote none. Was one line per refusal: the pentest's start-limit flood wrote 238 KB of its
    812 KB log through them (docs/SECURITY.md "Day 14: PT-43 to PT-46", Limits)."""
    signin = _signin(request, state)
    screen = hashlib.sha256(f"screen:{signin}".encode()).hexdigest()[:8] if signin else ""
    fields = {"media_id": media_id, "screen": screen, **asked}
    if refusal is not None:
        retry = (refusal.headers or {}).get("Retry-After")
        code = seen.get("code") or HLS_REFUSAL_CODES.get(refusal.status_code, "error")
        if (suppressed := _refused_line(state, screen, code)) is not None:
            log.info("hls start refused", extra=fields | {"status": refusal.status_code, "retry_after": retry,
                                                           "code": code, "suppressed": suppressed} | {
                k: seen[k] for k in ("error", "waited_at") if k in seen})  # day 28 evening: a 422's why
        return
    assert answer is not None
    if "session" not in answer:  # only_low refused: nothing started
        code = answer.get("quality_code", "")
        if (suppressed := _refused_line(state, screen, code)) is not None:
            log.info("hls start refused", extra=fields | {"status": 200, "code": code,
                                                           "quality": answer.get("quality"), "suppressed": suppressed})
        return
    log.info("hls start", extra=fields | {
        "session": answer["session"], "begins": seen.get("begins", answer.get("start")),
        "quality": answer.get("quality"), "code": answer.get("quality_code"), "mode": seen.get("mode"),
        "copy_video": seen.get("copy_video"), "encoder": seen.get("encoder"), "gpu_held": seen.get("gpu_held", False),
        "reused": seen.get("reused", False),
        "replaced": "replaced" in answer})  # it stopped another of the account's screens (the note's words: not logged)


async def _hls_start(media_id: int, request: Request, state: StateDep, session: Any, start: float, audio: int,
                     force: bool, hevc: bool, native_vod: bool, quality: str, only_low: bool,
                     seen: dict[str, Any], warm: bool = False, all_audio: bool = False,
                     fast_start: bool = False, exact_start: bool = False) -> dict[str, Any]:
    """``hls_session``'s work; ``seen`` gets what the answer doesn't say, for its log line (``_log_hls_ask``)."""
    path, row = await asyncio.to_thread(_resolve, state, media_id)
    _step("resolve")
    if not transcode.available():
        raise HTTPException(status.HTTP_501_NOT_IMPLEMENTED, "ffmpeg is not installed on the server")
    source, key, pf = await _partial_source(state, path, row)
    _step("qbit")
    seen["partial"] = pf  # day 27: resumed by hls_session once a session has started (``_resume_watched``)
    try:
        info = await transcode.probe(path, str(row["mime"]), hevc=hevc, source=source, key=key,
                                     stamp=(int(row["size"]), float(row["mtime"])), db=state.db,
                                     apple=transcode.apple_client(request.headers.get("user-agent")),
                                     account=session.username)
        _step("probe")
    except transcode.TranscodeUnavailable as exc:
        _step("probe")
        # Day 28 evening (docs/GET-AND-PLAY.md "Day 28: ready, then 422 on a fast-start MP4"): the refusal's log line
        # says why (ffprobe's error, or "timed out") and, through the gate, where a read waited for a piece.
        seen["error"] = exc.detail
        if pf is not None:
            seen["waited_at"] = partial.gate_for(state).waited_at(pf, 2 * transcode.PROBE_TIMEOUT)
        if exc.transient:  # the probe never judged the data (the merge desk's review): try again, never the 422 proof
            if source is None:
                root = state.settings.media_roots[int(row["root_index"])]
                if await asyncio.to_thread(_missing_on_live_root, path, root):
                    _resolved.pop((str(root), str(row["rel_path"])), None)
                    raise HTTPException(status.HTTP_404_NOT_FOUND, "File is missing; try re-indexing") from exc
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Your library couldn’t read this file just now.",
                                headers={"Retry-After": "10"}) from exc
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    if force:
        info = info | transcode.FORCED
    native = native_vod and source is None
    if channels.ahead() and (not native or quality != "auto"):
        # Batch 8: a channel's next title is prepared ahead only on native VOD, whose start stops nothing it refuses
        raise HTTPException(status.HTTP_409_CONFLICT, "This title isn't prepared ahead; it starts when it's on")
    # #256: ``720`` and ``1080`` (``stepped``) are asked, refused and played as ``low`` is, each by its own numbers.
    stepped = quality != "auto"
    if not info["copy_video"] or stepped:
        await _cuda_mark(state, path)  # day 11: a re-encode's start (``low`` of a copy is one too)
    refused, down, auto = None, None, info
    if stepped:
        if info["copy_video"]:
            await gpu.ready()  # whether NVENC works decides (low_refused); the encoder's start would wait for it anyway
            # Day 9: the GPU's failure marks are kept in SQLite too; a low ask reads this film's (one read, rare).
            transcode.use_db(state.db)
            await asyncio.to_thread(transcode.load_low_failed, path)
        # #256 r1: a 1080 that can't be given plays 720 (``down``: why), never the bigger original.
        played, why = transcode.step_refused(info, account=session.username, signin=_signin(request, state),
                                             event=not native, path=path,
                                             size=int(row["size"]) if source is None else None,  # day 11 follow-up
                                             step=quality)
        if played == "auto":
            refused = why
        else:
            down = why
            info = transcode.low_plan(info, played)  # day-8 review: GPU only for a film auto copies
    only_low = only_low and stepped
    got: dict[str, str] = {"quality": transcode.quality(info)} | (
        _low_note(refused or down, request, state, media_id) if refused or down else {})
    if only_low and refused:
        return got  # day 12: the player plays on with what it has; no copy session for it to end
    client_id = _client_id(request)
    number = _start_number(request) if client_id else 0
    if number:  # #185 r2: noted before any start step, so an older start of this screen still under way is refused
        transcode.note_start(session.username, _signin(request, state), client_id, number)
    if native:
        # The playback token ends with the sign-in that asked for it (security, round-2 audit: it lived 6 h on).
        owner = _signin(request, state)
        _listen(state)
        # PR A (F3): a link born on the plain-HTTP home door (PT-65) opens only there
        lan = bool(getattr(session, "lan_http", False)) or lan_http(request, state.settings)
        async def native_start(info: dict[str, Any]) -> vod.VodSession:
            movie = await vod.start(path, info, start, audio, state.settings.hls_cache_dir,
                                    (int(row["size"]), float(row["mtime"])), owner=owner, media_id=media_id,
                                    account=session.username, warm=warm, all_audio=all_audio,
                                    **({"client_id": client_id} if client_id else {}),
                                    **({"number": number} if number else {}),
                                    **({"exact_start": True} if exact_start else {}),
                                    **({"lan": True} if lan else {}),
                                    # 12-28 (#1211): only Apple's player goes three back at a resume (vod.START_BACK)
                                    **({"apple": True} if transcode.apple_client(request.headers.get("user-agent"))
                                       else {}))
            movie.budget = _start_budget(state, session.username)  # day 14 (PT-43): its runs use the account's starts
            return movie

        try:
            try:
                movie = await native_start(info)
            except transcode.NoFreeGpu as exc:
                # Day 9: low of a copied film found no GPU session to hold after all (another start got in first):
                # the copy, once, as on event HLS. Day 10: or only the last encode slot was left (LOW_KEPT).
                got = {"quality": "auto"} | _low_note(transcode.low_reason(exc), request, state, media_id)
                if only_low:
                    return got  # day 12: refused at the last step, still nothing started
                movie = await native_start(auto)
        except transcode.AccountLimit as exc:  # this account plays on as many other screens as it may (PT-3)
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        except transcode.TranscodeBusy as exc:
            raise HTTPException(503, str(exc), headers={"Retry-After": "5"}) from exc
        except transcode.TranscodeUnavailable as exc:
            raise HTTPException(422, str(exc)) from exc
        if stepped and got["quality"] != "auto":
            transcode.forget_parked(owner)  # day 11: low plays here again
        seen.update(mode="native", copy_video=bool(movie.info["copy_video"]), begins=movie.start,
                    gpu_held=movie.id in transcode._gpu_holds)  # day 13: its encoder starts at the first fragment
        return {"session": movie.id, "playlist": movie.playlist, "start": 0.0,
                "timeline": "vod", "duration": movie.boundaries[-1],
                "conversion": await vod.conversion(movie)} | got | (  # #334: the iPhone store's name
            {"audio_tracks": "all"} if movie.all_audio else {}) | await _replaced_note(state, movie.replaced)

    async def begin(info: dict[str, Any]) -> transcode.HlsSession:
        keyframe = None
        if info["copy_video"] and source is None:
            # The film's stored keyframe index (built for native VOD) answers where a copy starts without ffprobe.
            keyframe = await vod.keyframe_before(path, (int(row["size"]), float(row["mtime"])),
                                                 transcode._float(info.get("duration")), start)
        return await transcode.start_hls(path, info, start, audio, state.settings.hls_cache_dir, media_id, source,
                                         keyframe, account=session.username, signin=_signin(request, state), warm=warm,
                                         **({"client_id": client_id} if client_id else {}),
                                         **({"number": number} if number else {}),
                                         **({"fast_start": True} if fast_start else {}))

    # Day 12 (PT-39): a repeated refused low from this screen gets the copy its last one started, rather than another.
    signin = _signin(request, state)
    # Day-12 review: a downloading film is keyed by its torrent file (``pf.key``), never by ``source``: the gate URL
    # carries a fresh random token on every call (``partial.Gate.url``), so that key never matched and each refused
    # low of a downloading film still started its own copy (20 per 10 s, then 429s), each record a dead entry.
    copy_key = (signin, media_id, audio, hevc, pf.key if pf is not None else "") if stepped and signin \
        else None
    again = _refused_copy(copy_key, session.username) if copy_key and refused else None
    if again is not None and await asyncio.to_thread(_reaches, again, start) and again.id in transcode._hls:
        again.touch()
        seen.update(mode="copy", copy_video=True, encoder=again.process.encoder, reused=True)  # day 13
        note = transcode.audio_note(again.process)
        return {"session": again.id, "playlist": again.playlist, "start": again.start} | got | (
            {"audio": note} if note else {})  # no ``replaced``: that was said when it started
    # Day 12 follow-up: at most HLS_STARTS_PER_WINDOW event starts per sign-in in HLS_START_WINDOW seconds.
    allowed, retry = hls_start_limiter(state).hit(signin or f"account:{session.username}", HLS_STARTS_PER_WINDOW)
    if not allowed:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            f"This screen started the film {HLS_STARTS_PER_WINDOW} times in a few seconds. Try again "
                            f"in {retry} seconds.", headers={"Retry-After": str(retry)})
    # Day 13 (PT-41): and at most HLS_ACCOUNT_FACTOR times that per account, whatever its number of sign-ins. Checked
    # second, so a sign-in's own refusals never use the account's budget (one that passes its own and is refused here
    # keeps that one in its own count: only while the account is past its limit). Day 14 (PT-43): the account's budget
    # is shared with its native-VOD run starts and `/transcode` (``encoder_start``).
    account_limit = HLS_ACCOUNT_FACTOR * HLS_STARTS_PER_WINDOW
    retry = encoder_start(state, session.username)
    if retry:
        seen["code"] = ACCOUNT_START_LIMIT  # day-13 review: its log line tells it from the sign-in's own 429
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            f"This account's screens started films {account_limit} times in a few seconds. Try again "
                            f"in {retry} seconds.", headers={"Retry-After": str(retry)})
    # Day-12 review: this screen's own sessions now. ``start_hls`` may stop one to make room for the account's share
    # (ACCOUNT_STREAMS) before its last step refuses the low.
    own = {s.id for s in transcode._hls.values() if signin and s.signin == signin and s.account == session.username}
    try:
        try:
            event = await begin(info)
        except (transcode.AccountLimit, transcode.TranscodeBusy) as exc:
            if not stepped or refused is not None or not auto["copy_video"]:
                raise
            # A low re-encode the copy wouldn't have needed was refused after all (another start got in first): the
            # copy, once, so asking for less never costs the film (day 8). Day 10: LOW_KEPT when it was the last slot.
            got = {"quality": "auto"} | _low_note(transcode.low_reason(exc), request, state, media_id)
            if only_low and own <= transcode._hls.keys():
                return got  # day 12: refused at the last step, still nothing started
            # Day-12 review: unless the start stopped this screen's own session first (another screen took the last
            # GPU session meanwhile): the player's session is gone, so it gets the copy, as an older client does.
            event = await begin(auto)
    except transcode.AccountLimit as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except transcode.TranscodeBusy as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc), headers={"Retry-After": "5"}) from exc
    # ``audio``: "other"/"silent" when the conversion already plays another soundtrack or a silent one (day-4 review;
    # transcode.AUDIO_STAGES). Usually known only once the playlist is ready: its X-Clearstream-Audio says it then.
    note = transcode.audio_note(event.process)
    seen.update(mode="convert" if event.encoding else "copy", copy_video=not event.encoding,
                encoder=event.process.encoder)  # day 13: the encoder that started (a GPU fallback: the one it fell to)
    if stepped and got["quality"] != "auto":
        transcode.forget_parked(_signin(request, state))  # day 11: low plays here again
    elif copy_key and not event.encoding:
        _keep_refused_copy(copy_key, event)  # day 12 (PT-39): the copy this refused low started
    return {"session": event.id, "playlist": event.playlist, "start": event.start} | got | (
        {"audio": note} if note else {}) | await _replaced_note(state, event.replaced)


async def _replaced_note(state: StateDep, others: list[tuple[str, str]]) -> dict[str, str]:
    """``replaced``: what this start stopped on the account's other screens, for the screen that asked (day 3, user
    team U3: a third screen's start stopped the phone, and nothing said so). The screen is named as the signed-in
    devices list names it ("Safari on iPhone", "TV"), never by a token.

    Day 4 (user team U4-3): two screens of one name ("Chrome on Android" twice) are told apart by when the stopped one
    started its film (or, unknown, when it signed in), and a screen whose player had asked for no video for
    ``REPLACED_IDLE_SECONDS`` (paused for good, or a tab closed without stopping) is not named: the note says it was
    idle, and for how long, instead of naming a screen nobody was watching."""
    if not others:
        return {}

    def screens() -> list[dict[str, Any]]:
        fallback = {"device": "TV", "app": "Static app", "browser": "Browser"}
        now = time.time()
        with state.db.connect() as conn:
            # namesakes: the account's sign-ins (this screen's included) that the devices list names alike.
            rows = [conn.execute(
                "SELECT kind, client, created_at, (SELECT COUNT(*) FROM sessions o WHERE o.username = s.username "
                "AND o.expires_at >= ? AND o.kind = s.kind AND COALESCE(o.client, '') = COALESCE(s.client, '')) "
                "AS namesakes FROM sessions s WHERE token_hash = ?", (now, signin)).fetchone()
                for _pool, signin in others]
        found = []
        for row, (_pool, signin) in zip(rows, others, strict=True):
            if not row:
                continue
            r = dict(row)
            found.append({"name": display_client(r.get("client") or fallback.get(r.get("kind") or "", "Browser")),
                          "namesakes": r.get("namesakes") or 1,
                          "signed_in": now - r["created_at"] if r.get("created_at") else None,
                          "times": transcode.stopped_screen(signin)})
        return found

    # The start already happened: a busy or locked database costs only the note, never the film (review, day 3).
    try:
        named = await asyncio.to_thread(screens)
    except Exception:  # noqa: BLE001 - any failure here: no note
        log.warning("could not name the stopped screen", exc_info=True)
        return {}
    encode = all(pool == "encode" for pool, _signin in others)
    limit = (f"one account can have {transcode.account_encodes()} film"
             f"{'' if transcode.account_encodes() == 1 else 's'} converted at once" if encode
             else f"one account can play on {transcode.ACCOUNT_STREAMS} screens at once")
    where = "your other screen" if len(others) == 1 else f"{len(others)} of your other screens"
    screen = named[0] if len(others) == 1 and named else None
    times = screen["times"] if screen else None
    if times is not None and times[1] >= REPLACED_IDLE_SECONDS:
        # Day 7 (U7-5): under a minute too, in seconds: a tab closed 53 s before was "Playback ... was stopped".
        idle = f"{int(times[1])} s" if times[1] < 60 else "over a minute" if times[1] < 120 else _ago(times[1])
        return {"replaced": f"Started here. A film idle for {idle} on another of your screens was stopped: {limit}."}
    # The client name is the device's own (a sign-in's user agent, a TV's name): capped, and the whole note stays within
    # what the player shows as it is (transcode.TEXT_MAX), else it goes without the name.
    name = screen["name"] if screen else ""
    if len(name) > REPLACED_NAME_MAX:
        name = name[:REPLACED_NAME_MAX - 1].rstrip() + "…"
    if name and screen and screen["namesakes"] > 1:
        # Day 6 (U5-4): within a minute, in seconds ("started 16 s ago"): two screens of one name started in the same
        # minute both read "started under a minute ago".
        if times is not None:
            name += f", started {_since(times[0])}"
        elif screen["signed_in"] is not None:
            name += f", signed in {_since(screen['signed_in'])}"
    note = f"Started here. Playback on {where}{f' ({name})' if name else ''} was stopped: {limit}."
    if len(note) > transcode.TEXT_MAX:
        note = f"Started here. Playback on {where} was stopped: {limit}."
    return {"replaced": note}


def _ago(seconds: float) -> str:
    """A whole number of minutes, hours or days, rounded down ("12 minutes"): the note's times are relative, never
    the server's clock (its time zone need not be the viewer's)."""
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= size:
            count = int(seconds // size)
            return f"{count} {unit}{'' if count == 1 else 's'}"
    return "under a minute"


def _since(seconds: float) -> str:
    """How long ago, for telling namesake screens apart (day 6, U5-4): ``_ago``'s words from a minute on, whole seconds
    below ("16 s ago"), "just now" under a second."""
    if seconds >= 60:
        return f"{_ago(seconds)} ago"
    return f"{int(seconds)} s ago" if seconds >= 1 else "just now"


REPLACED_NAME_MAX = 60  # characters of a stopped screen's name in the note (_replaced_note)
# A playing hls.js asks for video every few seconds, and every player's heartbeat (/stats?playing=1) counts as asking
# every 10 s while its picture moves; this long without either: idle (U4-3). Day 7 (U7-5): 60 s named a tab closed
# 53 s before as a screen whose "Playback ... was stopped" while every screen anyone watched kept playing. Now the
# server's own idle mark (transcode.PLAYING_SECONDS, which it picks screens to stop by): 30 s is three heartbeats.
REPLACED_IDLE_SECONDS = transcode.PLAYING_SECONDS
# Day 11 follow-up (U11-4, docs/STREAMING.md "Day 11 follow-up: server"): a laptop closed mid-film kept its place until
# its session was parked or reaped (about 75 s), and the card called it playing all that time. Every player asks
# something at least every 10 s while its picture moves (segments, or the /stats heartbeat), so a screen that asked
# nothing for this long isn't known to play: the card says it was playing, and how long the NAS hasn't heard from it.
TAKER_QUIET_SECONDS = 20.0


def _quiet_for(by: str, account: str) -> float | None:
    """Seconds since the screen ``by`` (a sign-in digest) last asked anything of the sessions of ``account`` it holds
    (``last_access``: a playlist, a fragment, /stats), or None when it holds none, or is being answered right now (a
    native-VOD fragment still pending, a progressive stream: a waiting request is not silence, day 9)."""
    if any(s.signin == by and s.account == account for s in transcode._seats):
        return None
    movies = [s for s in vod._sessions.values() if s.owner == by and s.account == account]
    if any(s.pending for s in movies):
        return None
    heard = [s.last_access for s in transcode._hls.values() if s.signin == by and s.account == account]
    heard += [s.last_access for s in movies]
    return max(0.0, time.monotonic() - max(heard)) if heard else None


# Day 7 (user team U7-3): the web player's "Playing on too many screens" card was a dead end. These two make it a
# choice: which screen took this one's place, and when ("Play here instead" takes it back). docs/PLAY-NOW.md "Day 7:
# screens"; the rules are transcode.take_back's.
@router.get("/screens/taken")
async def screen_taken(request: Request, state: StateDep, session: SessionDep) -> dict[str, Any]:
    """For this screen: which of its account's other screens took its place (``transcode.taken_by``), as the card's
    words (``text``), and whether that screen still plays (``holds``); ``{"text": None}`` when none did within
    ``transcode.REPLACED_SECONDS``. Only this account's sign-ins are named, as the signed-in devices list names them,
    never by a token."""
    taken = transcode.taken_by(_signin(request, state))
    if taken is None:
        return {"text": None}
    by, ago = taken
    mine = _signin(request, state)
    # Day 10 (U10-8): what the taker plays, if it still does (this account's own sessions only).
    playing = next((s.media_id for s in transcode._hls.values() if s.signin == by and s.account == session.username),
                   None) or next((s.media_id for s in vod._sessions.values()
                                  if s.owner == by and s.account == session.username and s.media_id), None)

    def lookup() -> tuple[Any, int, Any]:
        with state.db.connect() as conn:
            row = conn.execute("SELECT kind, client, created_at FROM sessions WHERE token_hash = ? AND username = ?",
                               (by, session.username)).fetchone()
            # Namesakes: this account's other sign-ins (not the asking one) the devices list names alike.
            alike = conn.execute(
                "SELECT COUNT(*) FROM sessions WHERE username = ? AND expires_at >= ? AND token_hash != ? AND kind = ? "
                "AND COALESCE(client, '') = COALESCE(?, '')",
                (session.username, time.time(), mine, row["kind"], row["client"])).fetchone()[0] if row else 0
            film = conn.execute("SELECT * FROM media WHERE id = ?", (playing,)).fetchone() if playing else None
            return row, alike, film

    try:
        row, alike, film = await asyncio.to_thread(lookup)
    except Exception:  # noqa: BLE001 - a busy database costs only the name
        log.warning("could not name the screen that took this one's place", exc_info=True)
        row, alike, film = None, 0, None
    fallback = {"device": "TV", "app": "Static app", "browser": "Browser"}
    name = display_client(row["client"] or fallback.get(row["kind"] or "", "Browser")) if row else ""
    if len(name) > REPLACED_NAME_MAX:
        name = name[:REPLACED_NAME_MAX - 1].rstrip() + "…"
    holds = (any(s.signin == by and s.account == session.username for s in transcode._hls.values())
             or any(s.owner == by and s.account == session.username for s in vod._sessions.values())
             or any(s.signin == by and s.account == session.username for s in transcode._seats))
    # Day 11 follow-up (U11-4): the screen still holds its place but hasn't asked anything for TAKER_QUIET_SECONDS.
    quiet = _quiet_for(by, session.username) if holds else None
    quiet = quiet if quiet is not None and quiet >= TAKER_QUIET_SECONDS else None
    # Day 10 (U10-8, docs/EPISODES.md "Day 10: resuming a show"): two other screens named alike ("Chrome on Linux"
    # twice) read the same, so the card adds what tells them apart: the title it plays, else when it signed in. Never
    # another account's details: every lookup above is this account's.
    told = ""
    if name and alike > 1:
        if film is not None:
            try:
                shown = await asyncio.wait_for(display.describe(state, film), 1.5)  # cached from its own /display
            except Exception:  # noqa: BLE001 - a slow catalog costs only the title
                shown = {}
            if shown.get("title"):
                episode = (f" S{shown['season']} · E{shown['episode']}"
                           if shown.get("kind") == "series" and shown.get("season") and shown.get("episode") else "")
                told = f"{'was ' if quiet is not None else ''}playing {shown['title']}{episode}"
        if not told and row["created_at"]:
            told = f"signed in {_since(time.time() - row['created_at'])}"
    limit = f"one account can play on {transcode.ACCOUNT_STREAMS} screens at once"
    then = ("Play here instead to stop it there, or watch here once one of your screens stops." if holds else
            "It has stopped since. Play here instead to watch here.")
    if quiet is not None:  # day 11 follow-up (U11-4): what is known, not "playing"
        silent = f"{int(quiet)} s" if quiet < 60 else _ago(quiet)
        then = f"Your NAS hasn't heard from it for {silent}. Play here instead to watch here."

    def words(who: str) -> str:
        return f"{who} took this screen's place {_since(ago)}: {limit}. {then}"

    text = words(f"Your other screen ({name}{f', {told}' if told else ''})" if name else "Another of your screens")
    if len(text) > transcode.TEXT_MAX and told:
        text = words(f"Your other screen ({name})")
    if len(text) > transcode.TEXT_MAX:
        text = words("Another of your screens")
    return {"text": text, "holds": holds, "ago": round(ago, 1)} | (
        {"quiet": round(quiet, 1)} if quiet is not None else {})  # day 11 follow-up: seconds not heard from


@router.post("/screens/take-back", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def screen_take_back(request: Request, state: StateDep, session: CsrfDep) -> Response:
    """"Play here instead" on that card: this screen's next start (within ``transcode.TAKE_BACK_SECONDS``) takes the
    place of the screen that took its own, which then gets the card instead (``transcode.take_back``). 409 when no
    screen of this account took this one's place: a plain start decides then."""
    if not transcode.take_back(_signin(request, state)):
        raise HTTPException(status.HTTP_409_CONFLICT, "No other screen of yours took this screen's place")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# A converted stream fetches a playlist or segment about every second, and each sign-in check read SQLite on the
# stalling disk. A session checked in the last HLS_AUTH_TTL seconds is trusted for these files only, so signing
# out (or revoking a device) stops a running stream within that time.
HLS_AUTH_TTL = 30.0
# key: (trusted until, account, the sign-in's token digest). Day 21 (docs/SECURITY.md "Day 21: security"): a sign-in
# that ends (Settings -> Devices, sign-out, a TV jar's eviction, an account disabled: security's revoke_listeners)
# leaves at once (_hls_forget), so a removed TV's stream stops within a segment or two, not HLS_AUTH_TTL later.
# Day 23, PT-79: and whether that sign-in administers (deps.administers), since a trusted entry skips the sign-in.
# Day 41 round 7 (docs/SECURITY.md "Day 41 round 7"): and the sign-in endings counted before that sign-in was read
# (``AuthService.endings``) with the account's generation. A hit trusts the entry only while no sign-in ended since
# and takes the request's hold on the name (``AuthService._hold``) as a read sign-in does.
_hls_authorized: dict[str, tuple[float, str, str, bool, int, int]] = {}


def end_forbidden(state: Any, username: str) -> int:
    """PR A (F2): a new ratings level for this person ends every film of theirs it no longer allows, live or parked,
    native or converted: its link and its sign-in's stream. Checked as a start checks it (``within_level``); a title
    that can't be told is refused (fail closed). Called from the administrator's plain-``def`` route, in a worker
    thread: the title is named on the loop. How many ended."""
    import anyio.from_thread

    films = [(s.id, s.media_id, True) for s in vod.of_account(username)]
    films += [(s.id, s.media_id, False) for s in list(transcode._hls.values()) if s.account == username]
    if not films or not ratings.restricted(state, username):
        return 0
    ended: list[tuple[str, bool]] = []
    for session_id, media_id, native in films:
        try:
            row = _media_row_or_none(state, int(media_id)) if media_id is not None else None
            named = anyio.from_thread.run(display.describe, state, row) if row is not None else {}
            keep = row is not None and ratings.allowed(state, username, named.get("title_id"))
        except Exception:  # noqa: BLE001 - fail closed: a film whose title can't be named now is not this level's
            log.warning("ratings change: a film's title could not be read; it ends", exc_info=True)
            keep = False
        if not keep:
            ended.append((session_id, native))
    vod.end({sid for sid, native in ended if native})
    for sid, native in ended:
        if not native:
            anyio.from_thread.run(transcode.stop_hls, sid)
    if ended:
        log.info("ratings change ended films above the new level", extra={"sessions": len(ended)})
    return len(ended)


def _listen(state: StateDep) -> None:
    """A film's link ends with its sign-in: one that ended (revoke_listeners), one parked by a switch of account
    (park_listeners, PR A F8: decided 12-28, always), and every film of an account deleted, disabled, given a new
    password or signed out everywhere (account_listeners, PR A F1)."""
    auth = state.auth
    for listeners, listener in ((auth.revoke_listeners, vod.revoke), (auth.park_listeners, vod.revoke),
                                (getattr(auth, "account_listeners", None), vod.revoke_account)):
        if listeners is not None and listener not in listeners:
            listeners.append(listener)


def _hls_forget(digests: set[str] | None) -> None:
    """These sign-ins ended (AuthService.revoke_listeners); ``None``: every one."""
    if digests is None:
        _hls_authorized.clear()
        return
    for key in [k for k, entry in list(_hls_authorized.items()) if entry[2] in digests]:
        _hls_authorized.pop(key, None)


def _hls_access(session_id: str, request: Request, state: StateDep) -> str:
    """The account of a sign-in allowed this HLS file, or "" for the session's playback token. A plain ``def``, so
    FastAPI runs it (and its SQLite read) in a worker thread; day 9 review: ``hls_file`` revives a parked session for
    this account instead of reading the sign-in again on the event loop."""
    # AirPlay receivers do not share Safari's login cookie. A short-lived bearer
    # grants read access only to this VOD session; it grants no account/API access.
    movie = vod.get(session_id) or vod.parked(session_id)  # day 9: a parked one's token too (hls_file revives it)
    # Day 20 review (docs/SECURITY.md "Day 20: review fixes"): which door it came in by is part of the key. Keyed by the
    # token alone, a LAN-only session (PT-65) that opened /hls on the LAN port was taken through HTTPS for HLS_AUTH_TTL.
    lan = lan_http(request, state.settings)
    # PR A (docs/notes/security/link-ends.md): one token (F5), and a home-door link only on that door (F3). The site
    # guard reads the token the same way (middleware._plays_with_token), so it never admits what this then refuses.
    played = vod.one_token(request.query_params.getlist("playback_token"))
    if movie is not None and played and movie.opens(played, lan=lan):
        return ""
    token, bearer = session_token(request, state.settings)
    key = hashlib.sha256(f"{int(bearer)}:{int(lan)}:{token}".encode()).hexdigest() if token else ""
    now = time.monotonic()
    miss = (0.0, "", "", False, -1, 0)
    until, account, _, admin, noted, generation = _hls_authorized.get(key, miss) if key else miss
    # Day 41 round 7 (desk, r5 item 3): an entry is published before its own worker checks the endings (below). A
    # second worker that hit it inside that gap was trusted with neither the sign-in nor the name's hold, whatever
    # ended meanwhile. Now a hit holds the name first (a removal waits for it), then trusts the entry only while no
    # sign-in ended since it was read; anything else reads the sign-in again.
    hold = getattr(state.auth, "_hold", None)
    if until > now and not ((hold is None or hold(account, generation))
                            and getattr(state.auth, "endings", 0) == noted):
        until = 0.0
    if until <= now:
        endings = getattr(state.auth, "endings", 0)  # day 41 round 6: noted before the sign-in is read
        signin = require_session(request, state)
        account = signin.username
        admin = administers(request, signin, state)  # day 23, PT-79: the administrator's TV is a member's screen
        if key:
            if _hls_forget not in state.auth.revoke_listeners:  # day 21: a revoked sign-in leaves at once
                state.auth.revoke_listeners.append(_hls_forget)
            if _hls_forget not in state.auth.park_listeners:  # day 32 follow-up: nor does a just-parked one
                state.auth.park_listeners.append(_hls_forget)
            if len(_hls_authorized) > 4096:
                _hls_authorized.clear()
            _hls_authorized[key] = (now + HLS_AUTH_TTL, account, signin.digest, admin, endings, signin.generation)
            # Day 41 round 6 (desk P2): a sign-in that ended (or parked) after it was read above was forgotten by the
            # listener before this entry existed. Something ended since then: drop the entry and read the sign-in
            # again (401 when it was this one), so a revoked sign-in is never trusted for HLS_AUTH_TTL.
            if getattr(state.auth, "endings", 0) != endings:
                _hls_authorized.pop(key, None)
                require_session(request, state)
    # Day 10 (PT-31, docs/SECURITY.md "Day 10: server"): a sign-in reads only its own account's session files (or the
    # administrator any); another's id answers as an ended one does, without its headers. The token is checked above.
    # Day 23, PT-79: no SessionDep here, so this sets the member view session_for would (the key has no listener: the
    # LAN port never administers, whatever the entry says).
    member = account == state.settings.admin_username and not (admin and not direct_port(request))
    view = MEMBER_VIEW.set(account if member else MEMBER_VIEW.get())
    try:
        callers = _callers(session_id, request, state, account)
    finally:
        MEMBER_VIEW.reset(view)
    if callers is False:
        raise HTTPException(status.HTTP_404_NOT_FOUND, ENDED)
    return account


NOT_FOUND = "Playback session not found"  # DELETE and park: another account's id and an unknown one alike
ENDED = "Playback session has ended"  # /stats and the files: the words an unknown id gets there


def _callers(session_id: str, request: Request, state: StateDep, username: str) -> bool | None:
    """Day 10 (docs/SECURITY.md "Day 10: server"): may this caller end, park or read this playback session? Its own
    account, the holder of its playback token (native VOD, live or parked), or the administrator. None: no such
    session, live, parked or lately ended (``transcode.ended_account``). Routes answer "not theirs" and "none" with the
    same 404, so a guessed or seen id confirms nothing. Plain reads of memory, nothing awaited."""
    held = vod.get(session_id) or vod.parked(session_id) or transcode._hls.get(session_id)
    account = held.account if held is not None else transcode.ended_account(session_id)
    if account is None:
        return None
    token = request.query_params.get("playback_token", "")
    return ((bool(account) and account == username) or state.auth.is_admin(username)
            or (bool(token) and isinstance(held, vod.VodSession) and held.authorized(token)))


# Registered before hls_file, which would otherwise take "stats" for a segment name.
@router.get("/hls/{session_id}/stats")
async def hls_stats(session_id: str, request: Request, state: StateDep, session: SessionDep,
                    playing: bool = False) -> dict[str, object]:
    """The player's stats overlay: which encoder runs this session and how far ahead of the player it is.

    ``playing``: the web player asks every 10 s while its picture moves (app.js ``stoppedCheck``), which counts as
    watching for the per-account shares (review, day 3): the greedy feed's download-ahead doesn't (``vod.file``), and
    Safari sits on a full buffer, so a phone playing for minutes read as idle and a third screen stopped it rather than
    a paused TV. Only the account's own session: an id seen elsewhere can't keep another account's screen "watching".

    Day 9 (docs/STREAMING.md "Day 9: closing without saying goodbye"): any ask of the account's own session is its
    player still there: it keeps the session from being parked or ended as silent (Apple's own player sits on a full
    buffer for a minute while its page asks every 10 s), and a parked native-VOD session is revived (``vod.revive``).

    Day 10: another account's session answers 404, as an unknown id does (``_callers``).

    Day 29 review: ``streams``/``encoding`` count the whole household's playback, so only the admin gets them; the
    panel row went in the P0 (docs/PLAYBACK-STATS.md "Day 29"), but the answer still told any member."""
    if _callers(session_id, request, state, session.username) is False:
        raise HTTPException(status.HTTP_404_NOT_FOUND, ENDED)
    held = vod.get(session_id) or transcode._hls.get(session_id)
    if held is None and vod.parked(session_id) is not None:
        held = vod.revive(session_id, account=session.username)
    if held is not None and held.account == session.username:
        held.last_access = time.monotonic()
        if isinstance(held, transcode.HlsSession):
            held.heard_at = held.last_access  # 12-28: a sign of life, as a fragment (HLS_PLAYLIST_ONLY_SECONDS)
        if playing:
            held.last_fragment = held.last_access
    stats = await vod.stats_checked(session_id) or await transcode.hls_stats_checked(session_id)
    if stats is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Playback session has ended",
                            headers=transcode.stopped_headers(session_id))
    if not state.auth.is_admin(session.username):
        return stats
    (vod_open, vod_encoding), (hls_open, hls_encoding) = vod.session_count(), transcode.hls_count()
    return stats | {"streams": vod_open + hls_open, "encoding": vod_encoding + hls_encoding}


def _revived(session_id: str, request: Request, account: str) -> vod.VodSession | None:
    """Day 9: a parked native-VOD session revived for this request (``vod.revive``): by its playback token (Apple's
    player, AirPlay, hls.js and the greedy feed ask with it), else for the request's own account (the page's probe).
    ``account``: the one ``_hls_access`` checked. Day 9 review: it read the sign-in again here, a SQLite read on the
    event loop for every cookie request to a parked session, so a disk stall froze every stream."""
    if vod.parked(session_id) is None:
        return None
    # PR A: by its token only when ``_hls_access`` let the request in by it (account ""): it checked that there is one
    # token and its door (F3, F5). A request let in by its sign-in revives its own account's only.
    token = "" if account else vod.one_token(request.query_params.getlist("playback_token"))
    return vod.revive(session_id, token=token, account=account)


def warm_probe(request: Request) -> bool:
    """Day 15 (docs/STREAMING.md "Day 15: server", item 2): a native-VOD fragment ask that is the web player's
    warm-switch probe, "does the new session hold this fragment" (app.js ``holds``, day 13): exactly ``Range:
    bytes=0-0``, which the player already sends, so no client change and no new header. No player asks for a media
    fragment's first byte alone to play it (hls.js, Apple's player, ExoPlayer and the greedy feed ask for whole
    fragments, or ranges past the first byte), so it is left out of ``/stats``' ``served``, ``served_bytes``,
    ``served_seconds`` and ``last_fragment`` (``vod.file``'s ``probe``)."""
    return (request.headers.get("range") or "").replace(" ", "").lower() == "bytes=0-0"


def safari_probe(request: Request) -> bool:
    """Safari/AVFoundation sends ``Range: bytes=0-1`` before fetching a fragment to verify byte-range support;
    leave it out of ``session.served`` so it does not spend ``vod.STARTED_FRAGMENTS`` start priority prematurely."""
    return (request.headers.get("range") or "").replace(" ", "").lower() == "bytes=0-1"


class _EventHlsFileResponse(FileResponse):
    """Event-HLS ``FileResponse`` guarded against concurrent ``prune()`` / ``trim_account()`` deletion.

    If the segment is unlinked between ``transcode.hls_file()`` and Starlette's stat/open, answer 410 Gone (or 404
    when the session itself ended) instead of letting ``RuntimeError`` / ``FileNotFoundError`` turn into HTTP 500.
    """

    def __init__(self, path: Path, *, session: transcode.HlsSession, session_id: str,
                 media_type: str, headers: dict[str, str]) -> None:
        super().__init__(path, media_type=media_type, headers=headers)
        self._hls_session = session
        self._hls_session_id = session_id
        self._hls_headers = dict(headers)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        started = False

        async def tracked_send(message: Any) -> None:
            nonlocal started
            if message.get("type") == "http.response.start":
                started = True
            await send(message)

        try:
            await super().__call__(scope, receive, tracked_send)
        except (FileNotFoundError, RuntimeError) as exc:
            if started or (isinstance(exc, RuntimeError) and "does not exist" not in str(exc)):
                raise
            if transcode._hls.get(self._hls_session_id) is not self._hls_session:
                fallback = JSONResponse(
                    {"detail": "Playback session has ended"},
                    status_code=status.HTTP_404_NOT_FOUND,
                    headers=transcode.stopped_headers(self._hls_session_id),
                )
            else:
                fallback = JSONResponse(
                    {"detail": "This part of the stream is no longer kept; start a new session here"},
                    status_code=status.HTTP_410_GONE,
                    headers=self._hls_headers,
                )
            await fallback(scope, receive, send)


@router.get("/hls/{session_id}/{name}")
async def hls_file(session_id: str, name: str, request: Request, state: StateDep,
                   account: Annotated[str, Depends(_hls_access)]) -> Response:
    """Playlist, init segment or media segment of a running HLS session (day 9: or of a parked one, revived)."""
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    # Release channels: no SessionDep here, so this sets the account session_for would (a playback token's caller: the
    # session's own), for what a revival or a seek's restart starts (qbit.ACCOUNT, beta's agent refusal).
    owner = vod.get(session_id) or vod.parked(session_id)
    ACCOUNT.set(account or (owner.account if owner is not None else "") or None)
    try:
        movie = vod.get(session_id) or _revived(session_id, request, account)
        # Day 48 (bugfinder #238): any ask for the init section or a fragment, answered or not, is /stats' asked_ago.
        asked = None if name.endswith(".m3u8") else movie or transcode._hls.get(session_id)
        if asked is not None:
            asked.asked_at = time.monotonic()
        if movie is not None:
            if name == "index.m3u8":
                return Response(await vod.manifest_checked(movie), media_type="application/vnd.apple.mpegurl",
                                headers=headers)
            probe = warm_probe(request) or safari_probe(request)
            content = await vod.file(movie, name, ahead=request.headers.get("x-clearstream-ahead") == "1", probe=probe)
            # PR A (F9): its link ended while this one was made. Only ``_end_now`` sets 0.0; round 2 (desk blocker):
            # never ``expires`` passing (start + 6 h, a paused player keeps the film on) nor ``closed`` alone (a park).
            if movie.expires == 0.0:
                raise transcode.HlsSessionNotFound(session_id)
            headers["Accept-Ranges"] = "bytes"
            try:
                byte_range = parse_range(request.headers.get("range"), len(content))
            except RangeNotSatisfiable as exc:
                raise HTTPException(416, str(exc), headers={"Content-Range": f"bytes */{len(content)}"}) from exc
            if byte_range:
                headers["Content-Range"] = f"bytes {byte_range.start}-{byte_range.end}/{len(content)}"
                if not probe:  # day 15: the warm switch's one byte (or Safari's 0-1 probe) is nobody's viewing
                    movie.served_bytes += byte_range.end + 1 - byte_range.start  # day 9: /stats' served_bytes
                return Response(content[byte_range.start:byte_range.end + 1], status_code=206,
                                media_type="video/mp4", headers=headers)
            movie.served_bytes += len(content)
            return Response(content, media_type="video/mp4", headers=headers)
        session, path = await transcode.hls_file(session_id, name,
                                                 kept=request.headers.get("x-clearstream-keep") == "1")
        if name.endswith(".m3u8"):
            # ffmpeg rewrites the playlist in place as segments are added; never serve a half-written one.
            body = await transcode.read_playlist(session)
            if note := transcode.audio_note(session.process):  # the conversion's sound (day-4 review): app.js says so
                headers["X-Clearstream-Audio"] = note
            return Response(body, media_type="application/vnd.apple.mpegurl", headers=headers)
    except transcode.HlsSessionNotFound as exc:  # stopped for another screen: said in a header too (day 3)
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Playback session has ended",
                            headers=transcode.stopped_headers(session_id)) from exc
    except transcode.HlsSegmentGone as exc:  # pruned behind the player (CONTRACTS.md): start a new session there
        raise HTTPException(status.HTTP_410_GONE, "This part of the stream is no longer kept; start a new session here",
                            headers=headers) from exc
    except vod.StartLimited as exc:  # day 14 (PT-43): the account's encoder starts are used; nothing was stopped
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc),
                            headers={"Retry-After": str(exc.retry)}) from exc
    except transcode.TranscodePending as exc:
        if name == "index.m3u8":
            # The session exists, but its first complete playlist is not yet readable.
            # Keep this encoder and retry the same URL. Segment loaders have separate retry rules.
            request.state.refusal = type(exc).__name__
            return JSONResponse({"detail": str(exc), "reason": "playlist_pending",
                                 "request_id": getattr(request.state, "request_id", None)},
                                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                                headers={**headers, "Retry-After": "1"})
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc), headers={"Retry-After": "1"}) from exc
    except transcode.TranscodeUnavailable as exc:
        # Day 9: a low the GPU couldn't convert says so, and which quality to ask for instead (docs/STREAMING.md).
        hint = {transcode.QUALITY_HEADER: "auto"} if transcode.low_ended(session_id) else None
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc), headers=hint) from exc
    return _EventHlsFileResponse(path, session=session, session_id=session_id, media_type="video/mp4", headers=headers)


@router.post("/hls/{session_id}/park", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def hls_park(session_id: str, request: Request, state: StateDep, session: CsrfDep,
                   playing: bool = Query(False)) -> Response:
    """Day 9 (docs/STREAMING.md "Day 9: closing without saying goodbye"): the player left the page with its film
    paused (an iPhone's app switch, a locked phone, a page kept for Back), where it may never come back and the
    browser may never send another request. A native-VOD session of the account's own is parked at once
    (``vod.park``): its places and GPU session are free for the family, and the player's next request revives it.
    Day 34 P0: an event-HLS session (which can't be revived) is kept ``transcode.HLS_PARKED_SECONDS`` instead of being
    reaped 75 s after its page's last word; anything else (another account's id; one already gone) is left as it is.
    CSRF as every write; the page sends it with ``fetch(…, {keepalive: true})``, same-origin, as its DELETE.

    Day 10 (docs/SECURITY.md "Day 10: server"): another account's id, or one that never was, answers 404
    (``_callers``); the caller's own event session, or its own session already parked or ended, is still 204.

    Day 37 audit: ``playing=1``, an iPhone page leaving an event session with the film still playing: held the same,
    but not treated as parked while its player keeps fetching (``transcode.park_hls``)."""
    if not _callers(session_id, request, state, session.username):
        raise HTTPException(status.HTTP_404_NOT_FOUND, NOT_FOUND)
    if vod.get(session_id) is not None:
        await vod.park(session_id)
    else:
        transcode.park_hls(session_id, playing=playing)  # day 34 P0: kept 10 min for its page
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/hls/{session_id}/back", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def hls_back(session_id: str, request: Request, state: StateDep, session: CsrfDep) -> Response:
    """Day 34 P0, round 3 of #471: the page that parked an event-HLS session (``hls_park``) is visible again, so its
    hold ends and the 75 s idle rule applies again (``transcode.unpark_hls``): an app killed after its return
    goes at 75 s, not after the park's 10 min. Only this word ends a hold: no request does, because a hidden
    page still asks (hls.js reloads the playlist, the 30 s keepalive probes, requests are in flight when it
    closes). A native-VOD session needs nothing: its next request revives it. Same ownership as the park
    (``_callers``): another account's id, or one that never was, answers 404 and ends nothing. CSRF as every
    write."""
    if not _callers(session_id, request, state, session.username):
        raise HTTPException(status.HTTP_404_NOT_FOUND, NOT_FOUND)
    if transcode.unpark_hls(session_id):
        health.notify_play()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/hls/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def hls_stop(session_id: str, request: Request, state: StateDep, session: CsrfDep) -> Response:
    """End a playback session (the player's close, seek or leave; app.js sends it with ``keepalive`` from a closing
    tab). Day 10 (docs/SECURITY.md "Day 10: server"): only its own account, its playback token's holder or the
    administrator ends it; another account's id, or one that never was, answers 404 and ends nothing. The caller's
    own session that already ended (the reaper, a start that replaced it) still answers 204."""
    if not _callers(session_id, request, state, session.username):
        raise HTTPException(status.HTTP_404_NOT_FOUND, NOT_FOUND)
    await vod.stop(session_id)
    await transcode.stop_hls(session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
