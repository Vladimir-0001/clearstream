"""Torrent submission and management via qBittorrent."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
import time
import weakref
from collections.abc import AsyncIterator, Callable, Collection, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Annotated, Any
from urllib.parse import unquote, urlsplit

import httpx
from fastapi import APIRouter, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from fastapi import Path as PathParam
from pydantic import BaseModel, Field, field_validator

from app import diskguard, fakes, family, greedy, indexfiles, legalhold, partial, race, ratings
from app.attribution import record, record_done, shown_owner
from app.deps import CsrfDep, SessionDep, StateDep
from app.display import (
    catalog_names,
    download_poster,
    download_title,
    download_titles,
    library_files,
    named_title,
    titled,
)
from app.indexer import set_aside_download
from app.providers import host_allowed
from app.providers.base import ProviderError
from app.providers.catalog import ASKING
from app.qbit import ACCOUNT, QbitError, QbitReadOnly
from app.ratelimit import RateLimiter
from app.storage import has_free_space
from app.torrentfile import (
    MAX_CANONICAL_NAME,
    InvalidTorrentError,
    TorrentMeta,
    canonical_magnet,
    magnet_params,
    validate_magnet,
    validate_torrent,
)
from app.watch import (
    FORCED_TAG,
    STAGES,
    _relative,
    another_copy_on,
    forcing,
    keep_both_copies,
    library_episodes,
    note_add_steps,
    note_asked_again,
    note_paused,
    note_play_add,
    note_play_candidates,
    play_released,
    play_resumed,
    play_waiting,
)

router = APIRouter(prefix="/api/torrents", tags=["torrents"])
log = logging.getLogger(__name__)

HASH_PATTERN = r"^[0-9a-fA-F]{40}$|^[0-9a-fA-F]{64}$"
ATTEST_ERROR = "Confirm you have the right to download and share this content"


class EpisodeRetry(BaseModel):
    kind: str = "series"
    id: str
    title: str
    season: int
    episode: int


# Bugfinder #322: a name that says a season ("S01", "Season 1", "S01-S03") is a pack, never a film, even unmatched.
SEASON_NAME = re.compile(r"(?i)\bS\d{1,2}(?!\d)|\bseasons?\b")


class TitleLink(BaseModel):
    """Bugfinder #322 (docs/DOWNLOADS.md "Day 51: Play in the row"): the title a row's name opens (``openTitle``)."""
    kind: str
    id: str
    title: str
    year: str = ""
    poster: str | None = None  # the row's own poster (``download_poster``): the sheet opens with it, not blank


class Torrent(BaseModel):
    retry: EpisodeRetry | None = None
    page: TitleLink | None = None  # bugfinder #322: a tap on the row's name opens this title's page
    # Bugfinder #322: still downloading, and its opening is here (``partial.stream_option``'s ``ready``, what the title
    # sheet's row reads): the library file Play plays now. Never for a pack, a stuck or a failed copy.
    ready_id: int | None = None
    hash: str
    name: str
    state: str
    progress: float = Field(ge=0, le=1)
    size: int
    downloaded: int
    uploaded: int
    dlspeed: int
    upspeed: int
    eta: int | None
    ratio: float
    num_seeds: int
    num_leechs: int
    added_on: int
    save_path: str | None  # administrator only
    paused: bool
    added_by: str | None = None  # admin: the account ("Removed account" once deleted); members: "you" or null
    can_manage: bool = False  # this viewer may pause, resume and remove it (see may_manage)
    title: str = ""  # what the library would call it ("Nosferatu (1922)"), not the release name
    # Round 13 (docs/DOWNLOADS.md "Round 13: one row per title"): the title it belongs to, without its episode or season
    # ("Larkspur" for "Larkspur · S1 E2"): Downloads lays copies of one title out as one row.
    group: str = ""
    media_id: int | None = None  # finished, one library video: Downloads offers Play
    files: int = 0  # finished: library videos it became (a pack has several)
    stuck: bool = False  # is_stuck: nobody is sharing this copy right now
    label: str | None = None  # day 26: the chip's words when its state's would mislead (STUCK_LABEL, READY_LABEL)
    poster: str | None = None  # cached catalog poster URL for Downloads rows/groups


class TransferInfo(BaseModel):
    dl_info_speed: int = 0
    up_info_speed: int = 0
    connection_status: str = "unknown"


class RemovedDownload(BaseModel):
    """PT-71: a magnet of this viewer's removed because it never found its details (NEVER_FOUND)."""
    title: str
    removed_at: float
    message: str


class TorrentList(BaseModel):
    torrents: list[Torrent]
    transfer: TransferInfo
    removed: list[RemovedDownload] = []  # PT-71: the viewer's own, for REMOVED_SHOWN (additive)


class MagnetRequest(BaseModel):
    # Day 32 (user team): no min_length (a short "hello world" was a list-shaped 422 the page shows as "Some details
    # aren't valid"), and room above 8192 so ``validate_magnet`` says "too long" in words; the body limit is the cap.
    magnet: str = Field(max_length=32768)
    attest_rights: bool = False


class FromResultRequest(BaseModel):
    provider: str = Field(max_length=64)
    torrent_url: str | None = Field(default=None, max_length=2048)
    magnet_url: str | None = Field(default=None, max_length=8192)
    title: str = Field(default="", max_length=300)
    license_name: str = Field(default="", max_length=200)
    attest_rights: bool = False
    # Day 27b: Get & play's own add (app.js ``pressPlay``), never a chooser Download: force-started in the add itself
    play: bool = False
    # Bugfinder #87 (docs/ANOTHER-COPY.md): another copy of this library file's title, kept beside it; its size is
    # checked against the drive's room before the download starts
    another_of: int | None = Field(default=None, ge=1, le=2**62)
    size_bytes: int | None = Field(default=None, ge=0, le=2**50)


class Submitted(BaseModel):
    ok: bool = True
    info_hash: str | None
    name: str | None
    joined: bool = False  # it was already in qBittorrent (someone's download, or a library file): not this request's

    @field_validator("name")
    @classmethod
    def _shown_short(cls, value: str | None) -> str | None:
        """Day 32 (user team): the toast shows the name as sent; a 3000-character ``dn`` ran off the phone's screen."""
        return value[:MAX_CANONICAL_NAME].rstrip() if value else value


class Submission(BaseModel):
    id: int
    created_at: float
    kind: str
    source: str | None  # the magnet, URL or file name: administrator only
    info_hash: str | None  # administrator only
    name: str | None
    provider: str | None
    license: str | None
    username: str | None = None


PAUSED_STATES = {"pausedDL", "pausedUP", "stoppedDL", "stoppedUP"}


def _to_torrent(raw: dict[str, Any]) -> Torrent:
    eta = int(raw.get("eta", 0))
    state = str(raw.get("state", "unknown"))
    return Torrent(
        hash=str(raw.get("hash", "")),
        name=str(raw.get("name", "")),
        state=state,
        progress=min(1.0, max(0.0, float(raw.get("progress", 0)))),
        size=int(raw.get("size", raw.get("total_size", 0))),
        downloaded=int(raw.get("downloaded", 0)),
        uploaded=int(raw.get("uploaded", 0)),
        dlspeed=int(raw.get("dlspeed", 0)),
        upspeed=int(raw.get("upspeed", 0)),
        eta=None if eta >= 8640000 else eta,  # qBittorrent uses 8640000 for "infinite"
        ratio=round(float(raw.get("ratio", 0)), 3),
        num_seeds=int(raw.get("num_seeds", 0)),
        num_leechs=int(raw.get("num_leechs", 0)),
        added_on=int(raw.get("added_on", 0)),
        save_path=str(raw.get("save_path", "")),
        paused=state in PAUSED_STATES,
    )


def _require_attestation(attest: bool) -> None:
    if not attest:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, ATTEST_ERROR)


ADULT_REFUSED = ("Static doesn’t add adult releases. An administrator can allow them for themselves under "
                 "Connections → “Show adult results”; members never can.")


async def _family_safe(state: Any, username: str, names: Iterable[str | None]) -> None:
    """docs/FAMILY-SAFE.md: a pasted link, a .torrent or a result whose name marks it adult is refused, unless an
    administrator turned "Show adult results" on. By name only (what an add carries); a count is logged, never it."""
    if any(family.adult_name(n) for n in names) and not await asyncio.to_thread(family.allowed, state, username):
        family.counted("add", 1)
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, ADULT_REFUSED)


def _require_space(state: StateDep, extra_bytes: int = 0) -> None:
    s = state.settings
    if not has_free_space(s.downloads_dir, s.min_free_bytes + max(0, extra_bytes)):
        raise HTTPException(
            status.HTTP_507_INSUFFICIENT_STORAGE,
            "Not enough free space on the downloads volume (see CLEARSTREAM_MIN_FREE_BYTES)",
        )


def _audit(state: StateDep, request: Request, username: str, kind: str, source: str, info_hash: str | None,
           name: str | None, provider: str | None = None, license_name: str | None = None) -> None:
    record_submission(state, username, kind, source, info_hash, name, provider, license_name,
                      getattr(request.state, "request_id", None))


def record_submission(state: Any, username: str, kind: str, source: str, info_hash: str | None, name: str | None,
                      provider: str | None = None, license_name: str | None = None,
                      request_id: str | None = None) -> None:
    """Audit a download that qBittorrent has already accepted. It must never fail the request: a 500 here
    (seen under multi-viewer load: "database is locked") made the player believe the add failed, so it neither
    tracked nor cancelled the copy, which kept downloading."""
    try:
        _insert_submission(state, username, kind, source, info_hash, name, provider, license_name, request_id)
    except sqlite3.OperationalError:
        log.exception("could not record a download; it was added", extra={"info_hash": info_hash})
    log.info("torrent submitted", extra={"kind": kind, "info_hash": info_hash, "provider": provider})


def _insert_submission(state: Any, username: str, kind: str, source: str, info_hash: str | None, name: str | None,
                       provider: str | None, license_name: str | None, request_id: str | None) -> None:
    with state.db.connect() as conn:
        conn.execute("PRAGMA busy_timeout=20000")
        conn.execute(
            "INSERT INTO submissions(created_at, kind, source, info_hash, name, provider, license, request_id, "
            "username) VALUES(?,?,?,?,?,?,?,?,?)",
            (time.time(), kind, source[:2048], info_hash, name, provider, license_name, request_id, username),
        )
    invalidate_downloads_view()


STUCK_AFTER = 180.0  # seconds without file details or a single source before a download is called stuck
# Day 26 (docs/DOWNLOADS.md "Day 26: a download nobody is sharing"): a partly downloaded copy is stuck once nothing has
# moved and nobody was connected for one full round of asking every tracker (libtorrent's 1800 s announce interval).
NO_SOURCE_AFTER = 1800.0
STARTED = time.time()  # last_activity predates a restart of this app (and the NAS's reboot): its clock starts here
READY_LABEL = "Ready to play"  # a primed ready-ahead opening: the title sheet's words (watch.py availability)
# Day 30 (docs/DOWNLOADS.md "Day 30: Downloads in family words"): a finished download's chip, READY_LABEL once its
# library files are found (Play is beside it), this until then; never on an errored one, whose state says what is wrong.
ADDING_LABEL = "Adding to your library"
ERROR_STATES = {"error", "missingFiles"}
STUCK_LABEL = "Not available"  # a stuck row's chip (its panel says why: "No one is sharing this copy right now.")
_resumed: dict[str, float] = {}  # hash -> when /resume restarted it: its old last_activity says nothing about now


def note_resumed(info_hash: str, now: float | None = None) -> None:
    """A resume starts NO_SOURCE_AFTER's clock afresh: /resume and Follow's claim of a primed opening (review)."""
    now = time.time() if now is None else now
    for digest in [d for d, at in _resumed.items() if now - at > NO_SOURCE_AFTER]:
        del _resumed[digest]  # past NO_SOURCE_AFTER, last_activity decides again
    _resumed[info_hash.lower()] = now


METADATA_STATES = {"metaDL", "forcedMetaDL"}
VIEW_TTL = 10.0  # the Downloads page polls every 3 s per viewer; its database reads are shared for this long
_OPAQUE_KEY = secrets.token_bytes(16)


@dataclass
class DownloadsView:
    """What /api/torrents needs from the database, read once per VIEW_TTL for every viewer (round-2 audit:
    each 3 s poll scanned all media and all submissions three times, 12 to 45 s under load)."""
    adds: dict[str, dict[str, Any]]  # latest real add per hash (latest_adds)
    joins: set[tuple[str, str]]  # (username, hash): Play joined someone else's download
    removed: set[str]  # deleted accounts (attribution.removed_accounts)
    at: float = 0.0
    db: Any = None  # whose database this is (tests run several apps in one process)
    gone: list[dict[str, Any]] = field(default_factory=list)  # PT-71: recent EXPIRED_MAGNET rows, with their names
    primed: set[tuple[str, str]] = field(default_factory=set)  # (username, hash): a ready-ahead opening, paused by us
    hidden: set[tuple[str, str]] = field(default_factory=set)  # (username, hash): off their Downloads
    series: set[str] = field(default_factory=set)


_view: DownloadsView | None = None
_files: tuple[Any, float, frozenset[str], dict[str, list[int]]] | None = None


def invalidate_downloads_view() -> None:
    """Forget the cached view: a download was added or removed, or an account deleted."""
    global _view, _files
    _view = _files = None


def _load_view(state: Any) -> DownloadsView:
    from app.attribution import removed_accounts

    with state.db.connect() as conn:
        rows = conn.execute(
            "SELECT lower(info_hash) AS hash, username, created_at, kind FROM submissions "
            "WHERE info_hash IS NOT NULL ORDER BY created_at, id").fetchall()
        removed = removed_accounts(conn)
        gone = [dict(r) for r in conn.execute(
            "SELECT a.created_at, a.username, (SELECT s.name FROM submissions s WHERE lower(s.info_hash) = a.target "
            "AND s.username = a.username "  # day 22, PT-78: the adder's own name for it, never another account's
            "AND s.name IS NOT NULL ORDER BY s.id DESC LIMIT 1) AS name FROM audit a WHERE a.action = ? "
            "AND a.created_at > ? ORDER BY a.created_at DESC LIMIT 200", (EXPIRED_MAGNET, time.time() - REMOVED_SHOWN))]
        series = {r[0] for r in conn.execute(
            "SELECT lower(info_hash) FROM ready_ahead WHERE kind='series' AND info_hash IS NOT NULL")}
        primed = {(r["username"], r["hash"]) for r in conn.execute(
            "SELECT username, lower(info_hash) AS hash FROM ready_ahead "
            "WHERE state = 'primed' AND info_hash IS NOT NULL")}
        marks = ",".join("?" * len(HIDE_ACTIONS))  # (placeholders only: the actions are bound)
        hides = conn.execute(
            f"SELECT username, lower(detail) AS hash, MAX(created_at) AS at, (SELECT MAX(e.created_at) "  # noqa: S608
            "FROM audit e WHERE e.action = ? AND e.username = a.username AND lower(e.detail) = lower(a.detail)) AS "
            f"ended FROM audit a WHERE action IN ({marks}) AND detail IS NOT NULL "
            "GROUP BY username, lower(detail)", (HIDE_ENDED, *HIDE_ACTIONS)).fetchall()
    adds = {r["hash"]: {"hash": r["hash"], "username": r["username"], "created_at": r["created_at"]}
            for r in rows if r["kind"] != "joined"}  # oldest first, so the latest add wins
    joins = {(r["username"], r["hash"]) for r in rows if r["kind"] == "joined" and r["username"]}
    # A hide lasts until the member adds or joins the copy again, or anyone adds it anew (rows are oldest first).
    latest = {(r["username"], r["hash"]): float(r["created_at"] or 0) for r in rows}
    hidden = {(h["username"], h["hash"]) for h in hides
              if float(h["at"]) >= max(latest.get((h["username"], h["hash"]), 0.0),
                                       float((adds.get(h["hash"]) or {}).get("created_at") or 0))
              and float(h["at"]) > float(h["ended"] or 0)}  # day 28: a pending pause's hold ended (``sweep_hidden``)
    return DownloadsView(adds, joins, removed, time.monotonic(), state.db, gone, primed, hidden, series)


def downloads_view(state: Any) -> DownloadsView:
    global _view
    view = _view
    if view is None or view.db is not state.db or view.at < time.monotonic() - VIEW_TTL:
        view = _view = _load_view(state)
    return view


def cached_library_files(state: Any, paths: set[str]) -> dict[str, list[int]]:
    """``library_files`` for the Downloads page, reused while the set of finished downloads is unchanged."""
    global _files
    key, hit = frozenset(paths), _files
    if hit and hit[0] is state.db and hit[2] == key and hit[1] > time.monotonic() - VIEW_TTL:
        return hit[3]
    found = library_files(state.db, set(paths))
    _files = (state.db, time.monotonic(), key, found)
    return found


def opaque_id(info_hash: str) -> str:
    """A stable row key for a download the viewer may not change, which is not its info hash."""
    return "r" + hmac.new(_OPAQUE_KEY, info_hash.lower().encode(), hashlib.sha256).hexdigest()[:23]


def is_stuck(raw: dict[str, Any], now: float) -> bool:
    """Still without file details, or without a single source and nothing downloaded, STUCK_AFTER after it was
    added (round-2 audit: "Getting file details · Waiting for sources" for 10 minutes with no guidance). Partly
    downloaded: nobody connected or counted for NO_SOURCE_AFTER since anything last moved (day 26). Paused is never
    stuck: a paused download has no peers because it is paused."""
    state = str(raw.get("state", ""))
    if float(raw.get("progress", 0) or 0) >= 1 or state in PAUSED_STATES:
        return False
    added = float(raw.get("added_on", 0) or 0)
    if state in METADATA_STATES or (state == "stalledDL" and not int(raw.get("downloaded", 0) or 0)):
        return now - added > STUCK_AFTER
    # Day 26: partly here, and qBittorrent says nothing moves (stalledDL), nobody is connected and no tracker counts a
    # seed (num_complete; seeds it counts but can't reach are the network's problem, not "nobody sharing").
    if state != "stalledDL" or int(raw.get("num_seeds", 0) or 0) + int(raw.get("num_leechs", 0) or 0) \
            or int(raw.get("num_complete", 0) or 0) > 0:
        return False
    since = max(float(raw.get("last_activity", 0) or 0), added, STARTED,
                _resumed.get(str(raw.get("hash", "")).lower(), 0.0))
    return now - since > NO_SOURCE_AFTER


def _shown(view: DownloadsView, me: str, admin: bool, digest: str, done: bool) -> bool:
    """Whether the viewer's Downloads lists this download: the administrator every one; a member their own, those
    Play joined, and the finished ones, never one hidden from them (``_hide``)."""
    if admin:
        return True
    mine = (view.adds.get(digest) or {}).get("username") == me
    if not mine and not done and (me, digest) not in view.joins:
        return False  # someone else's download in progress: theirs to watch, not the family's
    return (me, digest) not in view.hidden  # day 27 round 2: paused or removed here while others held it


async def active_count(state: Any, username: str) -> int:
    """How many downloads the viewer's Downloads would count as under way (not finished, not paused): the header
    badge on every page (day 29 P0, docs/DOWNLOADS.md "Day 29: the badge on every page"), by the list's own rule."""
    raw = await state.qbit.torrents()
    view, admin = await asyncio.to_thread(downloads_view, state), is_admin(state, username)
    return sum(
        1 for t in raw
        if float(t.get("progress", 0) or 0) < 1 and str(t.get("state", "")) not in PAUSED_STATES
        and _shown(view, username, admin, str(t.get("hash", "")).lower(), False)
    )


READY_SECONDS = 12.0  # #1194 r1: a row's answer is reused this long (the page polls every 3 s)
READY_LOOKS = 6  # new looks one poll starts; the rest start on the next polls
READY_WAIT = 0.5  # the list waits this long for its looks; a slower one lands on a later poll, never stalls it


async def _opening_here(state: Any, raw: dict[str, Any], film: bool) -> int | None:
    """Bugfinder #322 (docs/DOWNLOADS.md "Day 51: Play in the row"): the library id the title sheet's Play would
    stream for this download still coming in, when its opening is here, else None. The sheet's own pieces read only
    (``partial.stream_option``'s file, ``partial.readiness`` with its full-cache rule, and ``watch._film_rate``'s
    wrong-colour drop), without its writes: no library insert for a file it hasn't seen, no warm-up, no opening
    history. A ready opening is never ``held`` (that is only said of one still waiting)."""
    from app import transcode

    digest = str(raw.get("hash", "")).lower()
    files = sorted(await state.qbit.files(digest), key=lambda f: int(f.get("index", 0)))
    choice = partial.pick_file(files, film=film)
    if choice is None or float(choice.get("progress", 0) or 0) >= 1:
        return None
    downloads = Path(state.settings.downloads_dir)
    path = partial._container_path(str(raw.get("save_path") or ""), str(choice.get("name") or ""),
                                   state.settings.qbit_save_path, downloads)
    if path is None:
        return None
    rel = path.relative_to(downloads).as_posix()

    def lookup() -> Any:
        with state.db.connect() as conn:
            return conn.execute("SELECT id FROM media WHERE root_index = 0 AND rel_path = ?", (rel,)).fetchone()

    row = await asyncio.to_thread(lookup)
    if row is None:  # not in the library yet: the sheet's look adds it; a list's GET writes nothing
        return None
    pf = await partial._find(state, path, [raw])
    if pf is None:
        return None
    pieces = await partial.gate_for(state).pieces.get(pf.info_hash, pf.piece(0))
    found = await asyncio.to_thread(partial.readiness, pf, pieces, full_cache=True)
    if not found["ready"] or transcode.raw_wrong_colours(transcode.partial_raw(pf.key)):
        return None  # Day 45: a picture whose colours would look wrong is dead on the sheet: no Play here either
    return int(row["id"])


async def _ready_openings(state: Any, openings: list[tuple[Torrent, dict[str, Any], bool]]) -> None:
    """``ready_id`` for each row still downloading whose opening is here (``_opening_here``). Each copy's answer is
    kept READY_SECONDS; at most READY_LOOKS new looks start per poll, and the list waits READY_WAIT for them, so a
    slow qBittorrent costs a row's Play a poll or two, never the page's answer. One failing copy costs only its own."""
    if getattr(state, "_row_openings", None) is None:
        state._row_openings = {}
        state._row_looks = {}
    seen: dict[tuple[str, bool], tuple[float, int | None]] = state._row_openings
    running: dict[tuple[str, bool], asyncio.Task[None]] = state._row_looks
    loop, now = asyncio.get_running_loop(), time.monotonic()
    for key in [k for k, (at, _) in seen.items() if now - at > 4 * READY_SECONDS]:
        del seen[key]

    async def look(key: tuple[str, bool], raw: dict[str, Any]) -> None:
        try:
            seen[key] = (time.monotonic(), await _opening_here(state, raw, key[1]))
        except QbitError:
            seen[key] = (time.monotonic(), None)  # qBittorrent didn't answer: no Play this time, quietly
        except Exception:  # noqa: BLE001 - the list answers without this row's Play, never with an error
            if key not in seen:  # once per copy, not on every poll
                log.warning("could not tell whether a download's opening is here", exc_info=True)
            seen[key] = (time.monotonic(), None)
        finally:
            running.pop(key, None)

    started = 0
    waits = []
    for _, raw, film in openings:
        key = (str(raw.get("hash", "")).lower(), film)
        kept = seen.get(key)
        if kept is not None and now - kept[0] <= READY_SECONDS:
            continue
        task = running.get(key)
        if task is None or task.get_loop() is not loop:
            if started >= READY_LOOKS:
                continue
            started += 1
            task = running[key] = loop.create_task(look(key, raw))
        waits.append(task)
    if waits:
        await asyncio.wait(waits, timeout=READY_WAIT)
    for t, raw, film in openings:
        kept = seen.get((str(raw.get("hash", "")).lower(), film))
        t.ready_id = kept[1] if kept else None


def _within_level(keep: Callable[[str | None], bool], title: Any, own_unnamed: bool) -> bool:
    """Day 36 review M3: may a person with a level see this download's row? Its catalog title within the level; a
    name the catalog can't match is hidden (fail closed), but for the person's own download still coming in (what
    they added was a copy of an allowed title: ``ratings.require_grant``)."""
    return keep(title.id) if title is not None else own_unnamed


@router.get("", response_model=TorrentList)
async def list_torrents(state: StateDep, session: SessionDep) -> TorrentList:
    """Every download for the administrator. A member sees their own (added or joined through Play) and the
    finished ones (library files with Play), never others' in-progress internals; for rows they may not change
    there is no info hash, no account name and no save path (CONTRACTS.md "Members' view of downloads")."""
    raw, info = await asyncio.gather(state.qbit.torrents(), state.qbit.transfer_info())
    raw = [t for t in raw if not set_aside_download(t)]
    last_scan = state.indexer.last_run or 0
    if any(float(t.get("progress", 0) or 0) >= 1 and float(t.get("completion_on", 0) or 0) > last_scan for t in raw):
        # Finished since the last library scan: make it playable now, not at the next interval.
        state.indexer.scan_soon()
        invalidate_downloads_view()
    save_root = state.settings.qbit_save_path
    paths = {str(t.get("hash", "")).lower(): str(t.get("content_path") or "") for t in raw}
    finished = {
        str(t.get("hash", "")).lower(): _relative(str(t.get("content_path") or ""), save_root, str(t.get("name", "")))
        for t in raw
        if float(t.get("progress", 0) or 0) >= 1
    }
    files = await asyncio.to_thread(cached_library_files, state, set(finished.values())) if finished else {}
    view = await asyncio.to_thread(downloads_view, state)
    # Catalog titles for names (day 1): the shared rows and the viewer's own (PT-88b).
    catalog = await asyncio.to_thread(catalog_names, state, session.username) if raw else {}
    me, admin = session.username, is_admin(state, session.username)
    now = time.time()
    stuck = {str(t.get("hash", "")).lower() for t in raw if is_stuck(t, now)}
    # Day 36 review M3 (docs/PARENTAL.md): a person with a level sees no download whose title is above it, or unknown
    keep = ratings.keeper(state, me) if ratings.restricted(state, me) else None
    torrents = []
    by_hash = {str(t.get("hash", "")).lower(): t for t in raw}
    openings: list[tuple[Torrent, dict[str, Any], bool]] = []
    for t in sorted((_to_torrent(t) for t in raw), key=lambda t: t.added_on, reverse=True):
        digest = t.hash.lower()
        owner = (view.adds.get(digest) or {}).get("username")
        mine = owner == me
        done = digest in finished
        if not _shown(view, me, admin, digest, done):
            continue
        ids = files.get(finished.get(digest, ""), [])
        # a corrected file's title, else what the name says
        titles = download_titles(t.name, ids, catalog, _relative(paths.get(digest, ""), save_root, t.name))
        if keep is not None and not all(_within_level(keep, title, mine and not done) for title in titles):
            continue
        match = titles[0] if len(titles) == 1 else None
        t.can_manage = admin or mine
        t.title = titled(t.name, match)
        t.poster = download_poster(t.name, match)
        t.group = t.title.split(" · ")[0]
        if match and not match.adult:
            t.page = TitleLink(kind=match.kind, id=match.id, title=match.title, year=match.year, poster=t.poster)
        t.stuck = digest in stuck
        if t.stuck:
            t.label = STUCK_LABEL
            if match and match.kind == "series" and not match.adult:
                season, episodes = library_episodes(t.name)
                if season and len(episodes) == 1 and min(episodes) > 0:
                    t.retry = EpisodeRetry(id=match.id, title=match.title, season=season, episode=min(episodes))
        # Day 26: ready-ahead paused this opening itself, so "Paused" claimed a press nobody made. A member sees the
        # words only on their own opening (rule 13), the administrator on everyone's, as the title sheet says it.
        if t.paused and ((me, digest) in view.primed or (admin and any(h == digest for _, h in view.primed))):
            t.label = "Opening downloaded" if digest in view.series else READY_LABEL
        t.files, t.media_id = len(ids), ids[0] if len(ids) == 1 else None
        if not done and not t.stuck and t.state not in ERROR_STATES:
            # Bugfinder #322: one film, or one episode (a pack keeps its "Downloading", as the sheet's chooser does)
            season, episodes = library_episodes(t.name)
            film = match.kind == "movie" if match else season is None and not SEASON_NAME.search(t.name)
            if film or len(episodes) == 1:
                openings.append((t, by_hash[digest], film))
        if done and t.state not in ERROR_STATES:
            series = (digest in view.series or t.files > 1 or library_episodes(t.name)[0] is not None
                      or (match and match.kind == "series"))
            t.label = ("Downloaded" if series else READY_LABEL) if t.files else ADDING_LABEL
        if admin:
            t.added_by = shown_owner(owner, view.removed)
        else:
            t.added_by = "you" if mine else None
            t.hash = t.hash if mine else opaque_id(digest)
            t.name, t.save_path = t.title, None
            t.num_seeds = t.num_leechs = t.uploaded = t.upspeed = 0
            t.ratio = 0.0
        torrents.append(t)
    await _ready_openings(state, openings)
    removed = [RemovedDownload(title=download_title(g["name"], catalog) if g["name"] else "A download",
                               removed_at=g["created_at"], message=NEVER_FOUND)
               for g in view.gone if g["username"] == me
               and (keep is None or _within_level(keep, named_title(g["name"] or "", catalog), False))]
    # Day 30 (privacy rule 9): the NAS's speeds are everyone's downloads at once, so a member's answer has none. Their
    # page never showed them; the answer still said, to the second, when someone else's download moved.
    return TorrentList(
        torrents=torrents,
        removed=removed,
        transfer=TransferInfo(
            dl_info_speed=int(info.get("dl_info_speed", 0)),
            up_info_speed=int(info.get("up_info_speed", 0)),
            connection_status=str(info.get("connection_status", "unknown")),
        ) if admin else TransferInfo(),
    )


@router.get("/submissions", response_model=list[Submission])
def submissions(state: StateDep, session: SessionDep, limit: int = Query(50, ge=1, le=500)) -> list[Submission]:
    """Download history. The administrator sees everyone's. A member sees only their own, without the magnet
    links, URLs and hashes (audit 2026-11-17: members could read every account's history, magnets included)."""
    admin = is_admin(state, session.username)
    with state.db.connect() as conn:
        rows = conn.execute(
            "SELECT id, created_at, kind, source, info_hash, name, provider, license, username "
            "FROM submissions WHERE ? OR username=? ORDER BY id DESC LIMIT ?",
            (admin, session.username, limit),
        ).fetchall()
    if not admin and ratings.restricted(state, session.username):
        # Round 3 (docs/PARENTAL.md): a person with a level sees their add history within it; a name the catalog
        # can't match is hidden, failing closed (an add from before the level was set could name anything).
        keep, catalog = ratings.keeper(state, session.username), catalog_names(state, session.username)
        shown = [r for r in rows if _within_level(keep, named_title(r["name"] or "", catalog), False)]
        ratings.counted("submissions", len(rows) - len(shown))
        rows = shown
    return [Submission(**(dict(r) if admin else {**dict(r), "source": None, "info_hash": None})) for r in rows]


CLAIM_WINDOW = 60.0  # seconds: another account's add this recent may not be listed by qBittorrent yet


def _claimed(state: Any, username: str, info_hash: str) -> bool:
    """Did another account add this download moments ago? qBittorrent lists a new magnet a moment after it
    accepts it, so a re-add in that gap must not take the download over (pentest PT-1)."""
    last = latest_adds(state, info_hash).get(info_hash.lower())
    return bool(last and last["username"] != username and last["created_at"] > time.time() - CLAIM_WINDOW)


async def _joins(state: Any, username: str, info_hash: str) -> bool:
    """A pasted magnet or uploaded .torrent of a download that is already here joins it, like Play's add does:
    it is recorded as "joined", which never makes it this account's to pause, cancel or delete (pentest PT-1:
    any member took over someone's download, or a library file's, by pasting its magnet)."""
    return await _present(state, info_hash) or await asyncio.to_thread(_claimed, state, username, info_hash)


@router.post("/magnet", response_model=Submitted, status_code=201)
async def add_magnet(body: MagnetRequest, request: Request, state: StateDep, session: CsrfDep) -> Submitted:
    ratings.refuse_adding(state, session.username)  # day 36: a pasted link names no title to rate
    try:  # day 32 (user team): first whether it is a magnet link at all, then the rights box
        meta = validate_magnet(body.magnet)
    except InvalidTorrentError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    _require_attestation(body.attest_rights)
    await _family_safe(state, session.username, (meta.name,))
    await _warmed(state, meta.info_hash, adopt=False)  # day 27: a warm of it goes first (a pasted link isn't Play)
    joined = await _joins(state, session.username, meta.info_hash)
    member = not joined and not is_admin(state, session.username)
    async with placing(state):  # day 37 round 4: the check and the add, one placement at a time
        if member and await _magnet_lands_on_existing(state, body.magnet, meta.info_hash):
            raise HTTPException(status.HTTP_409_CONFLICT, ALREADY_ON_DISK)  # PT-60: as a .torrent upload is refused
        if not joined:
            await asyncio.to_thread(_require_space, state)
            s = state.settings
            if member:
                _guard_room(state, session.username)  # PT-68
            try:
                with placement(state, meta.info_hash, _magnet_names(body.magnet)):
                    await state.qbit.add_magnet(body.magnet.strip(), save_path=s.qbit_save_path,
                                                category=s.qbit_category)
                if member:
                    guard_metadata(state, meta.info_hash, session.username)
            finally:
                if member:
                    _added(state, session.username)
    await asyncio.to_thread(fakes.hand_added, state.db, meta.info_hash, None, (meta.name,))  # #997: never refused
    await asyncio.to_thread(_audit, state, request, session.username, "joined" if joined else "magnet",
                            body.magnet.strip(), meta.info_hash, meta.name)
    return Submitted(info_hash=meta.info_hash, name=meta.name, joined=joined)


@router.post("/file", response_model=Submitted, status_code=201)
async def add_torrent_file(
    request: Request,
    state: StateDep,
    session: CsrfDep,
    file: UploadFile = File(..., description=".torrent file"),
    attest_rights: bool = Form(False),
) -> Submitted:
    ratings.refuse_adding(state, session.username)  # day 36: an uploaded file names no title to rate
    _require_attestation(attest_rights)
    s = state.settings
    filename = (file.filename or "upload.torrent").replace("\\", "/").split("/")[-1]
    if not filename.lower().endswith(".torrent"):
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Only .torrent files are accepted")
    content = await file.read(s.max_torrent_file_bytes + 1)
    if len(content) > s.max_torrent_file_bytes:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Torrent file is too large")
    meta = _validate(content, s.max_torrent_file_bytes)
    await _family_safe(state, session.username, (meta.name, filename))
    safe_name = re.sub(r"[^A-Za-z0-9._ -]", "_", filename)[:200]
    await _warmed(state, meta.info_hash, adopt=False)  # day 27: a warm of it goes first
    joined = await _joins(state, session.username, meta.info_hash)
    if not joined:
        async with placing(state):  # day 37 round 4: the check and the add, one placement at a time
            if not is_admin(state, session.username) and await _lands_on_existing(state, content, meta.info_hash):
                # A new info hash naming files already on disk (pentest PT-1): qBittorrent would check, overwrite or
                # delete the library's (or someone's download's) files as this torrent's own.
                raise HTTPException(status.HTTP_409_CONFLICT, ALREADY_ON_DISK)
            await asyncio.to_thread(_require_space, state, meta.total_size)
            with placement(state, meta.info_hash, _listed_names(content)):
                await state.qbit.add_torrent_file(safe_name, content, save_path=s.qbit_save_path,
                                                  category=s.qbit_category)
    await asyncio.to_thread(_hand_added, state, meta.info_hash, content, meta.name)  # #997: never refused
    await asyncio.to_thread(_audit, state, request, session.username, "joined" if joined else "file", safe_name,
                            meta.info_hash, meta.name)
    return Submitted(info_hash=meta.info_hash, name=meta.name, joined=joined)


def _row_keys(body: Any) -> dict[str, Any]:
    """The press's row keys, as the race's lookup matches them (``race._same_row``)."""
    return body.model_dump(include={"provider", "title", "torrent_url", "magnet_url"})


ON_DISK_REASON = "already-on-disk"  # #380: the refusal's reason on its log lines (``_add_from_result``)
ALREADY_ON_DISK = ("Files with these names are already in the downloads folder. Only an administrator can add a "
                   "torrent over them.")
# Day 28 round 2: the administrator's press is refused too, and "only an administrator can" isn't true for them: their
# way over the files is a paste or an upload in Downloads (still unchecked).
ADMIN_ON_DISK = ("Files with these names are already in the downloads folder. To add this copy over them anyway, paste "
                 "its magnet link or upload its .torrent file in Downloads.")


def _listed_names(content: bytes) -> set[str]:
    """The names qBittorrent's list will show this .torrent under (``name``, and the ``name.utf-8`` libtorrent
    prefers): what ``placed`` holds until it is listed. Not its files' first folders (``_top_names``): a listed copy
    counts by its name and top folder only, so a record of every file's would refuse another pack's ``E01.mkv``."""
    from app.torrentfile import bdecode

    info = bdecode(content).get(b"info")  # type: ignore[union-attr]  # validated: a dict with an info dict
    return {n.decode("utf-8", "replace") for n in (info.get(b"name"), info.get(b"name.utf-8")) if isinstance(n, bytes)}


def _top_names(content: bytes) -> set[str]:
    """Every first path component a .torrent may write in the save path: its name (and the ``name.utf-8`` libtorrent
    prefers), and each file's first folder, which is where its files land without a root folder."""
    from app.torrentfile import bdecode

    info = bdecode(content).get(b"info")  # type: ignore[union-attr]  # validated: a dict with an info dict
    found: list[object] = [info.get(b"name"), info.get(b"name.utf-8")]
    for f in info.get(b"files") or []:
        for key in (b"path", b"path.utf-8"):
            if isinstance(f, dict) and isinstance(f.get(key), list) and f[key]:
                found.append(f[key][0])
    if isinstance(info.get(b"file tree"), dict):
        found.extend(info[b"file tree"])
    return {n.decode("utf-8", "replace") for n in found if isinstance(n, bytes)}


async def _lands_on_existing(state: Any, content: bytes, info_hash: str) -> bool:
    """A member's upload: a name it writes is taken (``_names_taken``: on disk, or another download's in qBittorrent's
    list), or any path element is named like FUSE's hidden copy of a deleted file (day 37 round 2: such a file left in
    a folder makes the folder read as an empty leftover, ``_vacant``, so a torrent naming one is never added)."""
    elements = _elements(content)
    if elements is None or any(_fuse_like(e) for e in elements):
        return True
    return await _names_taken(state, _top_names(content), info_hash)


def _elements(content: bytes) -> set[str] | None:
    """Every path element a .torrent may write, at any depth: ``_torrent_paths``' elements, and a v2 file tree's keys
    (day 37: ``_torrent_paths`` gives only a v2-only tree's top-level names). None: too many to read (refused)."""
    from app.torrentfile import bdecode

    found = {e for parts in _torrent_paths(content) for e in parts}
    info = bdecode(content).get(b"info")  # type: ignore[union-attr]  # validated: a dict with an info dict
    tree, seen = [info.get(b"file tree")], 0
    while tree:  # (no recursion; ``_validate`` already capped the nesting, and VACANT_WALK caps the walk)
        node = tree.pop()
        if not isinstance(node, dict):
            continue
        for key, sub in node.items():
            seen += 1
            if seen > VACANT_WALK * 10:
                return None
            if key:  # (b"": a file's own entry)
                found.add(key.decode("utf-8", "replace"))
                tree.append(sub)
    return found


def _torrent_files(content: bytes) -> dict[tuple[str, ...], int] | None:
    """Every file path a .torrent may write in the save path, as path elements, with its length: under its name (and
    ``name.utf-8``), and without a root folder, as ``_top_names`` reads its layouts; a single file also as "Create
    subfolder" writes it, in a folder named after it without its extension (round 3, the desk's MINOR). None for a
    v2-only file tree, whose file list isn't read here."""
    from app.torrentfile import bdecode

    info = bdecode(content).get(b"info")  # type: ignore[union-attr]  # validated: a dict with an info dict
    roots = [n for n in (info.get(b"name"), info.get(b"name.utf-8")) if isinstance(n, bytes)]
    found: list[tuple[list[bytes], int]] = []
    for f in info.get(b"files") or []:
        for key in (b"path", b"path.utf-8"):
            if isinstance(f, dict) and isinstance(f.get(key), list) and f[key]:
                parts = [e if isinstance(e, bytes) else b"" for e in f[key]]  # b"": can't be told, refused
                size = f.get(b"length") if isinstance(f.get(b"length"), int) else 0
                found += [([r, *parts], size) for r in roots] + [(parts, size)]
    if not info.get(b"files"):
        if isinstance(info.get(b"file tree"), dict):
            return None
        size = info.get(b"length") if isinstance(info.get(b"length"), int) else 0
        found = [([r], size) for r in roots] + [([r.rsplit(b".", 1)[0], r], size) for r in roots if b"." in r[1:]]
    return {tuple(e.decode("utf-8", "replace") for e in p): size for p, size in found}


def _torrent_paths(content: bytes) -> set[tuple[str, ...]]:
    """``_torrent_files``' paths; a v2-only file tree gives its top-level names."""
    files = _torrent_files(content)
    return set(files) if files is not None else {(n,) for n in _top_names(content)}


def _files_hit(state: Any, content: bytes) -> set[str] | None:
    """Day 28 round 2 (the desk's review): a source's .torrent is compared file by file, not by its top-level name
    (the upload's ``_lands_on_existing``), so an episode nested in "Show/Season 01/" beside episodes already there
    lands. The top-level names under which a file it writes already exists (or something sits where one of its
    folders goes), each element as libtorrent may write it (PT-62); None when an element can't be told (refuse)."""
    root, hits = state.settings.downloads_dir, set()
    seen: dict[Any, str | None] = {}  # round 3 (the desk's MINOR): each path stat'ed once, however many files share it

    def kind(p: Any) -> str | None:
        if p not in seen:
            seen[p] = None
            with contextlib.suppress(OSError):  # as _names_land: a name too long as given
                seen[p] = "dir" if p.is_dir() else "file" if p.exists() else None
        return seen[p]

    for parts in _torrent_paths(content):
        level = [root]
        for i, part in enumerate(parts):
            written = _written_names(part)
            if written is None:
                return None
            deeper = []
            for base in level:
                for n in written | {w.strip() for w in written}:
                    found = kind(base / n)
                    if i < len(parts) - 1 and found == "dir":
                        deeper.append(base / n)
                    elif found:
                        hits.add((base / n).relative_to(root).parts[0])
            level = deeper
    return hits


async def _own_leftovers(state: Any, info_hash: str, tops: set[str], files: dict[tuple[str, ...], int] | None) -> bool:
    """Every name in ``tops`` holds only this hash's own leftovers (``_left_by``), and no other download in
    qBittorrent sits there now. Not knowing qBittorrent's list, or this torrent's file list (``files``: a magnet
    before its metadata), counts as not its own."""
    if not files:
        return False
    others = await _taken_by_others(state, info_hash)
    if others is None or any(t in others for t in tops):
        return False

    def proven() -> bool:
        with state.db.connect() as conn:  # round 3 (the desk's MINOR): one read per press, one row per hash and name
            claims = conn.execute("SELECT lower(info_hash) AS digest, name, MIN(created_at) AS first FROM submissions "
                                  "WHERE name IS NOT NULL AND kind != 'joined' GROUP BY lower(info_hash), name"
                                  ).fetchall()
        return all(_left_by(state, info_hash, t, files, claims) for t in tops)

    return await asyncio.to_thread(proven)


def _names_land(state: Any, names: Iterable[str], *, vacant_ok: bool = False) -> bool:
    """Something is on disk at a name these would be written as. ``vacant_ok`` (day 37: only ``_names_taken``, which
    has checked qBittorrent's list): an empty leftover folder (``_vacant``) is not in the way."""
    root, passed = state.settings.downloads_dir, False
    for name in names:
        written = _written_names(name)
        if written is None:
            return True  # not a name qBittorrent would keep as given: can't be told apart, refuse
        for n in written | {n.strip() for n in written}:
            # each on its own: the name as given may be too long for the disk (OSError) where the one written fits
            # (lexists: a dangling symlink is something there too)
            with contextlib.suppress(OSError):
                if os.path.lexists(root / n):
                    if not (vacant_ok and _vacant(root / n)):
                        return True
                    passed = True
    if passed:
        log.info("taken-name check: an empty leftover folder is not in the way")  # one line per press
    return False


async def _names_taken(state: Any, names: Iterable[str], info_hash: str) -> bool:
    """Day 37 round 2 (the desk's MAJOR): a name is taken when something is on disk there (``_names_land``) or another
    download in qBittorrent's list has that name or top folder (``_taken_by_others``). An empty leftover folder is
    passed over only when the list is known and names no other download there: a download whose files are not
    written yet, or were all deleted, still owns its folder though nothing is in it. Every member add path asks
    this: a magnet (``_magnet_lands_on_existing``), an upload (``_lands_on_existing``), a warm's move
    (``greedy._taken``)."""
    names = set(names)
    others = await _taken_by_others(state, info_hash)
    if await asyncio.to_thread(_names_land, state, names, vacant_ok=others is not None):
        return True
    return bool(others) and any(w in others or w.strip() in others for n in names for w in _written_names(n) or {n})


# Day 37 (docs/GET-AND-PLAY.md "Day 37: an empty leftover folder never refuses a press"): the 2026-12-09 re-measure's
# top copy was refused (409) over an EMPTY folder at its name, and Play fell to a slow copy (29.9 s instead of ~6 s).
# The downloads disk is NTFS through FUSE (ntfs-3g): a file deleted while still open (Play's reader, the encoder) is
# renamed to ``.fuse_hidden<hex>`` in its folder until it is closed, so the engine's delete fails its last step
# ("Directory not empty") and, once the reader closes, leaves the folder empty. Any cancel or Back during playback can
# do it, a family member's too. A real folder holding nothing a torrent's file could land on (only folders, and FUSE's
# hidden copies of already-deleted files) is not in the way: qBittorrent writing there can take nothing as its own.
# Anything else still refuses: a file anywhere, any symlink, a folder that is itself a link, a tree it can't read or
# that holds more than VACANT_WALK entries. Nothing is deleted here. Round 2 (the desk's MAJOR): only after
# qBittorrent's list is read and names no other download there (``_names_taken``), on every member add path; a torrent
# naming a ``.fuse_hidden`` element is refused (``_written_names``, ``_lands_on_existing``).
VACANT_WALK = 1_000
_FUSE_HIDDEN = re.compile(r"\.fuse_hidden[0-9a-fA-F]+")


def _vacant(path: Any) -> bool:
    """Is ``path`` a real folder (not a symlink) holding, at any depth, only folders and FUSE's hidden copies of
    deleted files? False whenever it can't be told."""
    import stat

    try:
        if not stat.S_ISDIR(os.lstat(path).st_mode):
            return False
        folders, seen = [os.fspath(path)], 0
        while folders:  # (not os.walk: it lists a whole folder before any cap applies)
            with os.scandir(folders.pop()) as listing:
                for item in listing:
                    seen += 1
                    if seen > VACANT_WALK:
                        return False
                    mode = item.stat(follow_symlinks=False).st_mode
                    if stat.S_ISDIR(mode):
                        folders.append(item.path)  # a real folder (a symlink to one is not S_ISDIR here)
                    elif not (stat.S_ISREG(mode) and _FUSE_HIDDEN.fullmatch(item.name)):
                        return False  # a file, a symlink, a fifo, a socket, a device
    except OSError:
        return False  # it can't be read: not provably empty
    return True


# Day 28 round 2 (docs/SECURITY.md "Day 28: a press over a name already there", round 2): Downloads' Remove keeps a
# download's files by default, so the next Get & play of the same copy found its own folder taken and fell to a worse
# copy, where before it re-added over its data and played in seconds. A name is the hash's own leftovers only when:
# - the submissions audit has an add of this info hash recording that name (as libtorrent writes it, PT-62);
# - no add of any other info hash records it (no other Clearstream add wrote there);
# - every file under it was written since this hash's first add of it (LEFT_SLACK before: the audit row is written
#   just after qBittorrent's add). An older file was someone else's (``shares_files``' library rule, read from disk).
# Round 3 (the desk's MAJOR: a newer file time proves nothing; an add that never wrote keeps its claim, and a later
# cp, rsync or remux at that name read as "its own", so qBittorrent's recheck wrote over library data):
# - every file under the name is one of THIS torrent's files (its path, each element as libtorrent writes it), at no
#   more than its length, and nothing else is there: no other file, no symlink (the name's own folder included), no
#   file with a second hard link. A magnet before its metadata has no file list: never provable, so refused.
# A name match alone is never enough; anything that can't be read counts as not its own.
LEFT_SLACK = CLAIM_WINDOW
LEFT_WALK = 10_000  # files read under one name at most; past it, not provably its own


def _left_by(state: Any, info_hash: str, top: str, files: dict[tuple[str, ...], int], claims: list[Any]) -> bool:
    """Does ``top`` (a name in the downloads folder) hold only what ``info_hash`` itself wrote, all of it among
    ``files`` (this torrent's paths and lengths)? ``claims``: the audit's (hash, name, first add) rows. (Rules
    above.)"""
    import os
    import stat

    def names(name: str) -> set[str]:
        written = _written_names(name) or {name}
        return written | {n.strip() for n in written}

    digest = info_hash.lower()
    mine = [r for r in claims if top in names(str(r["name"]))]
    if not mine or any(r["digest"] != digest for r in mine):
        return False
    since = min(float(r["first"]) for r in mine) - LEFT_SLACK
    sizes: dict[tuple[str, ...], int] = {}  # each of its paths as written on disk -> its length
    for parts, size in files.items():
        options: list[tuple[str, ...]] = [()]
        for part in parts:
            options = [(*o, n) for o in options for n in names(part)][:64]  # (more than 64 ways: not matched)
        for o in options:
            sizes[o] = max(size, sizes.get(o, 0))

    def own_file(rel: tuple[str, ...], info: os.stat_result) -> bool:
        return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and rel in sizes and info.st_size <= sizes[rel]
                and info.st_mtime >= since)

    root = state.settings.downloads_dir
    try:
        info = os.lstat(root / top)  # lstat: a symlinked folder is never followed (round 3)
        if not stat.S_ISDIR(info.st_mode):
            return own_file((top,), info)

        def unread(exc: OSError) -> None:
            raise exc  # a folder it can't read: not provably its own (os.walk skips it otherwise)

        seen = 0
        for folder, dirs, names_ in os.walk(root / top, onerror=unread):  # followlinks=False
            for d in dirs:
                if stat.S_ISLNK(os.lstat(os.path.join(folder, d)).st_mode):
                    return False  # a symlinked folder inside: what it holds can't be told
            for f in names_:
                seen += 1
                path = os.path.join(folder, f)
                if seen > LEFT_WALK or not own_file(tuple(os.path.relpath(path, root).split(os.sep)), os.lstat(path)):
                    return False
        return True
    except OSError:
        return False


# Pentest PT-62 (day 19, docs/SECURITY.md "Day 19: security"): libtorrent writes a name's path element its own way,
# so "<pack folder>" + U+200E passed the check above as a new name and landed in the pack's folder. Measured on
# production's qBittorrent 5.1.0 (libtorrent 1.2.20): U+200E, U+200F and U+202A-U+202E are dropped, a code point
# below 32 and invalid UTF-8 become "_"; libtorrent 2.x also drops U+200B and U+FEFF. A name is checked as each of
# those would write it, and with every other format character dropped too (a later libtorrent may drop more, e.g.
# the U+2066-U+2069 isolates); a name only a different libtorrent writes the same way is refused, never a name
# because it holds such a character. Invalid UTF-8 (U+FFFD after decoding) is refused: how many "_" it becomes
# can't be told from the decoded text.
_LT_DROPPED = frozenset(map(chr, (0x200E, 0x200F, *range(0x202A, 0x202F))))  # libtorrent 1.2
_LT2_DROPPED = _LT_DROPPED | {chr(0x200B), chr(0xFEFF)}  # libtorrent 2.x
_UNDECODED = chr(0xFFFD)  # what invalid UTF-8 decodes to here (``errors="replace"``)


def _variants(name: str) -> set[str]:
    """``name`` as libtorrent may write it: control characters as "_", the format characters it drops dropped."""
    import unicodedata

    named = "".join("_" if ord(c) < 32 else c for c in name)
    return {name, named, *("".join(c for c in named if c not in drop) for drop in (_LT_DROPPED, _LT2_DROPPED)),
            "".join(c for c in named if unicodedata.category(c) != "Cf")}


def _fuse_like(element: str) -> bool:
    """Day 37: a path element libtorrent may write as FUSE's ``.fuse_hidden<hex>`` (a look-alike with a dropped
    character too). A file of that name left in a folder would make it read as an empty leftover (``_vacant``)."""
    return any(_FUSE_HIDDEN.fullmatch(n.strip()) for n in _variants(element))


def _written_names(name: str) -> set[str] | None:
    """The names libtorrent may give this path element on disk, or None when it can't be told (refuse)."""
    if not name.strip(" .") or "/" in name or "\\" in name or "\0" in name or _UNDECODED in name:
        return None
    written = _variants(name)
    if not all(n.strip(" .") for n in written) or _fuse_like(name):
        return None  # day 37 round 2: a name like FUSE's hidden copy of a deleted file can't be told from one (_vacant)
    return written


# Pentest PT-60 (day 18, docs/SECURITY.md "Day 18"): a member's magnet named (``dn=``) like another account's pack
# folder still downloading was added (the .torrent upload was refused: ``_lands_on_existing``). qBittorrent showed it
# in that folder until its metadata came, so it "held" the pack's episodes and opened them to the member (fixed in
# ``media._lists_file`` too). A member's magnet whose name names something in the downloads folder, or another
# download in qBittorrent (which may have no folder yet), is now refused the same way; its files, once its metadata
# names them, are checked by ``guard_metadata``. Cycle 32 (PT-96, round 2): what qBittorrent is sent is the rebuilt
# magnet (``canonical_magnet``), so the name checked is the one in it: the first ``dn`` as ``validate_magnet`` reads
# it (read as libtorrent reads them, ``magnet_params``: one after a "#" too), cut to 200 characters. A ``dn`` the
# rebuild drops (one with a control character) is no name at all, so the magnet is "named by its metadata only" and
# ``guard_metadata`` watches it, which a name taken from the raw text did not allow.
def _magnet_names(uri: str) -> set[str]:
    names = set()
    with contextlib.suppress(InvalidTorrentError):
        for key, value in magnet_params(canonical_magnet(uri)):
            if key == "dn":
                names.add(unquote(value))
    return names


async def _magnet_lands_on_existing(state: Any, uri: str, info_hash: str) -> bool:
    """Round 3: no exception for its own leftovers. A magnet has no file list before its metadata, so they can't be
    proven its own (``_left_by``); a magnet naming nothing is judged by ``guard_metadata`` once its list is in."""
    names = _magnet_names(uri)
    if not names:
        return False  # named by its metadata only: guard_metadata
    return await _names_taken(state, names, info_hash)


async def _taken_by_others(state: Any, info_hash: str) -> set[str] | None:
    """Every other download's name and top folder in qBittorrent's list (the opening engine's copies in it), and every
    warm's, each as libtorrent may write it; None when qBittorrent can't list them."""
    try:
        # Day 37 round 3 (the desk's review of #512 r2, MUST), narrowed in round 4 (the desk's security review of r3,
        # Major 1): an adoption's qBittorrent row moving into the save path or moved there but still tagged
        # (``greedy.warm_rows``: ``torrents()`` leaves tagged rows out), and every copy placed in the last moments
        # (``placed``: an add qBittorrent doesn't list yet, a move it hasn't started). Never a warm at rest in its own
        # ``.cs-warm/<n>`` folder: it shares no folder, and a 409 over it told WHAT another account had open.
        warms = await greedy.warm_rows(state)
        torrents = await state.qbit.torrents()
    except QbitError:
        return None
    save_root = state.settings.qbit_save_path
    taken = set()
    mine = info_hash.lower()
    for raw in [*torrents, *warms]:
        if str(raw.get("hash", "")).lower() != mine:
            rel = _relative(str(raw.get("content_path") or ""), save_root, str(raw.get("name", ""))).strip("/")
            parts = rel.split("/")
            if parts[0] == greedy.FOLDER and len(parts) > 2:
                parts = parts[2:]  # (a warm moving out of ``.cs-warm/<n>/``: the name its move takes in the save path)
            taken |= {parts[0], str(raw.get("name", ""))}
    taken |= _recently_placed(state, mine, {str(raw.get("hash", "")).lower() for raw in [*torrents, *warms]})
    # Day 19 (docs/STREAMING.md "Day 19: server 2"): both sides as libtorrent may write them (``_written_names``,
    # PT-62). Raw names let "<a download still without a folder>" + U+200E through, which lands in its folder anyway.
    # An other download's name that can't be told is compared as given; the magnet's own was refused above.
    written = set()
    for name in taken:
        written |= _written_names(name) or {name}
    return written


# Day 37 round 4 (the desk's security review of #512 r3; docs/GET-AND-PLAY.md "Day 37", round 4): one placement at a
# time. Every add into the save path and every warm's adoption (qBittorrent's ``setLocation``, the engine's
# ``adopt_warm``) checks its names and places its copy under this one lock, after a fresh read of the lists, and
# records what it placed (``placed``) before letting go: qBittorrent lists a new magnet a moment after it accepts it,
# and a moved warm's row reads at rest until its move starts. So two copies of one name, whatever their hashes, are
# never both placed in one folder (before: both checked, then both added).
# Seconds a placed copy's names count while no list shows it yet: longer than the router lets a Play add the engine
# took go unlisted (app/engine.py PENDING_WAIT, 20 s). Most go at once: a list shows them, or Downloads' Remove.
PLACED_HOLD = 30.0


class _Placement:
    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self.lock = asyncio.Lock()
        self.placed: dict[str, tuple[frozenset[str], float]] = {}  # hash -> (top names, until)
        self.added: dict[str, float] = {}  # hash -> when its add here answered (``_added_meanwhile``)


def _placement(state: Any) -> _Placement:
    got = getattr(state, "_placement", None)
    if got is None:
        got = state._placement = _Placement()
    return got


@contextlib.asynccontextmanager
async def placing(state: Any) -> AsyncIterator[None]:
    """The placement lock, the lists read afresh inside it (never the 1 s shared read from before another's add)."""
    record = _placement(state)
    loop = asyncio.get_running_loop()
    if record.loop is not loop:  # (one lock per event loop: the app's, a test's portal)
        record.loop, record.lock = loop, asyncio.Lock()
    async with record.lock:
        for client in {id(c): c for c in (state.qbit, getattr(state.qbit, "qbittorrent", None),
                                          getattr(state.qbit, "opening", None)) if c is not None}.values():
            forget = getattr(client, "forget_reads", None)
            if callable(forget):
                forget()
        yield


def placed(state: Any, info_hash: str, names: Iterable[str]) -> None:
    """Under ``placing``: this copy is placed (or about to be) under these top names."""
    names = frozenset(n for n in names if n)
    if names:
        _placement(state).placed[info_hash.lower()] = (names, time.monotonic() + PLACED_HOLD)


def unplaced(state: Any, info_hash: str) -> None:
    """Removed (every Clearstream removal), or its add refused for sure (``placement``): its record goes too, or its
    names stayed taken for PLACED_HOLD."""
    record = _placement(state)
    record.placed.pop(info_hash.lower(), None)
    record.added.pop(info_hash.lower(), None)


def _just_added(state: Any, info_hash: str) -> None:
    """Under ``placing``, once the add is answered: when (``_added_meanwhile``)."""
    record, now = _placement(state), time.monotonic()
    for key in [k for k, at in record.added.items() if now - at > PLACED_HOLD]:
        record.added.pop(key)
    record.added[info_hash.lower()] = now


async def _added_meanwhile(state: Any, info_hash: str, since: float | None) -> bool:
    """#1285 r1 (the desk's blocker 4, older than #380): under ``placing``, was this very copy added since this press
    read the list (``since``, before its ``_present``)? Two overlapping presses of one copy both read it as absent,
    then each added it: two adds, two races. Now the later one joins the first one's add, as a press after it does.
    Only an add answered after this press began counts: a press after it reads the list as ever (a copy removed
    meanwhile is added again, the day 28 leftover cases)."""
    at = _placement(state).added.get(info_hash.lower())
    return (at is not None and since is not None and at >= since) or await _present(state, info_hash)


def _abandoned(state: Any) -> Collection[str]:
    """The engine router's abandoned Play adds (none without the router)."""
    return getattr(getattr(state, "qbit", None), "_abandoned", None) or ()


@contextlib.contextmanager
def placement(state: Any, info_hash: str, names: Iterable[str]) -> Iterator[None]:
    """Under ``placing``, around one add or move: recorded before it is sent (an answer lost may still have placed
    it), dropped when it is refused for sure (``greedy.refused_for_sure``: nothing was placed), and stamped again once
    it is answered, so its PLACED_HOLD runs from then (round 5, the desk's Minor 1 and 2). Round 6: a refusal puts back
    the record it found (a same-hash add's: qBittorrent's "Fails." also means "already added", Minor A), and keeps its
    own when this press made the engine router abandon the hash (``_abandoned``: the engine missed ADD_WAIT and
    qBittorrent refused the fall-back, so the engine may still take a late copy, Minor B). Round 7: never on a
    read-only refusal (never sent: a read-only account's paste of a fallen-back hash held its name for everyone), and a
    record changed while the add was out (one of Clearstream's removals cleared it) is neither put back nor stamped."""
    key, names, record = info_hash.lower(), frozenset(names), _placement(state).placed
    before, abandoned = record.get(key), key in _abandoned(state)
    placed(state, info_hash, names)
    mine = record.get(key)
    try:
        yield
    except QbitError as exc:
        caused = not abandoned and key in _abandoned(state) and not isinstance(exc, QbitReadOnly)
        if greedy.refused_for_sure(exc) and not caused and record.get(key) is mine:
            if before is None:
                unplaced(state, info_hash)
            else:
                record[key] = before
        raise
    if record.get(key) is mine:
        placed(state, info_hash, names)


def _recently_placed(state: Any, mine: str, listed: set[str]) -> set[str]:
    """The names other copies were placed under moments ago that no list shows yet (``placed``)."""
    record, now, names = _placement(state).placed, time.monotonic(), set()
    for digest, (tops, until) in list(record.items()):
        if until <= now or digest in listed:
            record.pop(digest, None)  # (listed: the list says it from here)
        elif digest != mine:
            names |= tops
    return names


METADATA_WAIT = 1800.0  # seconds a member's magnet is watched for its metadata (over DHT it can take many minutes)
METADATA_POLL = 2.0
_guarding: set[asyncio.Task[None]] = set()  # running _guard_metadata tasks, kept so they aren't collected


def guard_metadata(state: Any, info_hash: str, username: str, restarted: bool = False) -> None:
    """PT-60: a member's magnet names its files only once its metadata arrives. If they land on another download's
    folder or files, or on library files older than it (``shares_files``, the delete check's rule), it is removed at
    once with its files kept, as a .torrent upload naming them is refused, and the activity log says so. Day 19: kept
    over a restart (``GUARD_KEY``, ``rewatch_metadata``). Either way such a download opens nothing: a file two
    downloads list belongs only to the one added first (``media._owning``, PT-63, docs/SECURITY.md "Day 19:
    security"); ``media._lists_file`` alone opened a file to any download that listed it. ``restarted``: started
    again after a restart (``rewatch_metadata``, RESTART_GONE)."""
    task = asyncio.get_running_loop().create_task(_guard_metadata(state, info_hash, username, restarted))
    _guarding.add(task)
    _waiting[task] = (id(state), username)  # PT-68: counted against GUARD_CAP until it ends
    task.add_done_callback(_guarding.discard)
    task.add_done_callback(_waiting.pop)


# Pentest PT-68 (day 20, docs/SECURITY.md "Day 20: PT-68"): a member's magnets that never get their details each kept a
# guard, and 394 of them (pasted in 3.5 min) pegged the app's CPU for 30 min (/api/torrents 4 ms -> 671-798 ms): every
# guard read and parsed qBittorrent's whole list every 2 s, and asked for its own file list too. Now a member has at
# most GUARD_CAP magnets waiting for their details (a pasted magnet's, or a Get & play magnet their page sent: both
# get a guard); one more is 429. Get & play from a .torrent link has no guard and no cap (day 28: a link whose source
# answers with a magnet naming nothing gets both, ``_add_result``).
# Day 20 review (docs/STREAMING.md "Day 20: review fixes"): 10 -> 30. Get missing episodes adds a season's magnets one
# row after another within seconds, each waiting for its details at once: a 13-episode season met the 429 at row 11.
# 30 holds a 24-episode season; the sheet waits out the Retry-After past it. The flood stays bounded (30, not 394).
GUARD_CAP = 30
# Keyed by the app (``id(state)``) and member: the app has one state; tests run several apps in one process.
_waiting: dict[asyncio.Task[None], tuple[int, str]] = {}  # running guards: their app and member
_adding: dict[tuple[int, str], int] = {}  # magnet adds past the cap check, not yet guarded (qBittorrent's add awaits)


def _guard_room(state: Any, username: str) -> None:
    """429 when ``username`` already has GUARD_CAP magnets waiting for their details; else holds a place for one more
    (``_added`` gives it back). No await between the count and the hold, so a burst of adds can't all pass it."""
    for gone in [t for t in _waiting if t.get_loop().is_closed()]:
        _waiting.pop(gone, None)  # an app stopped without ending its guards (its loop closed)
    key = (id(state), username)
    count = sum(1 for k in _waiting.values() if k == key) + _adding.get(key, 0)
    if count >= GUARD_CAP:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            f"You have {count} downloads still looking for their details. Try again once one has "
                            "started.", headers={"Retry-After": "60"})
    _adding[key] = _adding.get(key, 0) + 1


def _added(state: Any, username: str) -> None:
    key = (id(state), username)
    if _adding.get(key, 0) > 1:
        _adding[key] -= 1
    else:
        _adding.pop(key, None)


# PT-68: every guard's list, read once per METADATA_POLL for all of them (``_GuardLists``), by hash. qBittorrent's file
# list is asked for only once a magnet's list entry says its details are in (``_has_metadata``).
_NO_METADATA = {"metaDL", "forcedMetaDL"}


def _has_metadata(raw: dict[str, Any]) -> bool:
    return raw.get("has_metadata") is not False and raw.get("state") not in _NO_METADATA


class _GuardLists:
    """One qBittorrent list per METADATA_POLL, shared by every guard waiting on this client. Each guard awaits
    ``next()``: the list read after it asked (as its own sleep and read were), or the error that read raised."""

    def __init__(self) -> None:
        self.waiters: list[asyncio.Future[tuple[Any, Any, Exception | None]]] = []
        self.task: asyncio.Task[None] | None = None

    async def next(self, state: Any) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], Exception | None]:
        loop = asyncio.get_running_loop()
        if self.task is None or self.task.done():
            self.task = loop.create_task(self._run(state))
        waiter = loop.create_future()
        self.waiters.append(waiter)
        return await waiter

    async def _run(self, state: Any) -> None:
        waiters: list[asyncio.Future[tuple[Any, Any, Exception | None]]] = []
        try:
            while self.waiters:
                await asyncio.sleep(METADATA_POLL)
                waiters, self.waiters = self.waiters, []
                try:
                    torrents = await state.qbit.torrents()
                    answer = (torrents, {str(t.get("hash", "")).lower(): t for t in torrents}, None)
                except (QbitError, RuntimeError, ValueError) as exc:  # each guard decides, as with its own read
                    # (QbitError: no answer; RuntimeError: the app is stopping; a list that isn't JSON ends it)
                    answer = ([], {}, exc)
                for waiter in waiters:
                    if not waiter.done():
                        waiter.set_result(answer)
        finally:
            for waiter in waiters + self.waiters:
                waiter.cancel()  # the app is stopping (a done one stays as it is): its guards stop, their rows kept
            if self.task is asyncio.current_task():
                self.task = None  # nothing waits: no task kept (it would keep its loop, this dict's key, alive)


# Per event loop and client: the app has one of each; tests run several apps, and clients on their own loops.
_guard_lists: weakref.WeakKeyDictionary[Any, weakref.WeakKeyDictionary[Any, _GuardLists]] = weakref.WeakKeyDictionary()


def _lists(state: Any) -> _GuardLists:
    per_loop = _guard_lists.setdefault(asyncio.get_running_loop(), weakref.WeakKeyDictionary())
    lists = per_loop.get(state.qbit)
    if lists is None:
        lists = per_loop[state.qbit] = _GuardLists()
    return lists


# Day 19 (docs/STREAMING.md "Day 19: server", item 4): a guard lived in the app's memory only, so a restart while a
# member's magnet waited for its metadata (over DHT, many minutes) skipped the check for good. Each guard now keeps a
# row in ``settings`` (GUARD_KEY + its hash: the member) from its start until it has checked, removed, or lost the
# download, or its METADATA_WAIT ran out; ``rewatch_metadata`` (at startup) starts a guard again for each row left. A
# stop of the app (its qBittorrent client closed, or the task cancelled) leaves the row. Only magnets that had a guard
# get one: Get & play's own adds (a provider's .torrent or link) are unchanged.
GUARD_KEY = "metadata_guard:"


def _guard_rows(state: Any) -> dict[str, str]:
    with state.db.connect() as conn:
        rows = conn.execute("SELECT key, value FROM settings WHERE key LIKE ?", (GUARD_KEY + "%",)).fetchall()
    return {str(r["key"])[len(GUARD_KEY):]: str(r["value"]) for r in rows}


def _keep_guard(state: Any, info_hash: str, username: str | None) -> None:
    """The guard's row: written (``username``) or removed (None)."""
    with state.db.connect() as conn:
        if username is None:
            conn.execute("DELETE FROM settings WHERE key = ?", (GUARD_KEY + info_hash.lower(),))
        else:
            conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)",
                         (GUARD_KEY + info_hash.lower(), username))


async def rewatch_metadata(state: Any) -> None:
    """Day 19: at startup, a guard again for every member magnet whose guard a restart stopped (``GUARD_KEY`` rows).
    One no longer in qBittorrent ends at its first look, as before."""
    try:
        rows = await asyncio.to_thread(_guard_rows, state)
    except sqlite3.Error as exc:
        log.warning("metadata guards unreadable at startup", extra={"error": repr(exc)[:200]})
        return
    for info_hash, username in rows.items():
        guard_metadata(state, info_hash, username, restarted=True)
    if rows:
        log.info("metadata guards started again after a restart", extra={"count": len(rows)})


async def _guard_metadata(state: Any, info_hash: str, username: str, restarted: bool = False) -> None:
    with contextlib.suppress(sqlite3.Error):
        await asyncio.to_thread(_keep_guard, state, info_hash, username)
    if await _guard_until_checked(state, info_hash, username, restarted):
        with contextlib.suppress(sqlite3.Error):
            await asyncio.to_thread(_keep_guard, state, info_hash, None)


# Day-19 review (docs/SECURITY.md "Day 19: review fixes", item 2): a guard started again after a restart had a fresh
# add's LIST_WAIT (10 s); after a host reboot qBittorrent may answer its list before it has loaded every torrent, so
# the guard saw the magnet "gone", ended and dropped its row: the gap ``rewatch_metadata`` closes. Such a guard counts a
# magnet it has never seen as gone only after RESTART_GONE: that many lists without it, over at least that many seconds.
RESTART_GONE = (3, 60.0)


async def _guard_until_checked(state: Any, info_hash: str, username: str, restarted: bool = False) -> bool:
    """``_guard_metadata``'s watch. False: the app is stopping, so the guard's row stays for the next start."""
    listed, start, absent, waiting, seeking = False, time.monotonic(), 0, False, False
    answers, wait = RESTART_GONE if restarted else (1, LIST_WAIT)
    polls, sought, limit = 0, 0, int(METADATA_WAIT / METADATA_POLL)
    while True:
        # Day-21 review (docs/SECURITY.md "Day 21: review fixes"): only lists that show the magnet fetching its details
        # (``seeking``) count toward its wait. A magnet queued behind others, or paused, has fetched nothing yet: at
        # the wait's end its guard watches on (still counted in GUARD_CAP, so PT-71's bound holds).
        if waiting and seeking and sought >= limit:
            ended = await _expire(state, info_hash, username, sought)  # PT-71: still no details, nothing was written
            if isinstance(ended, bool):
                return ended
            sought = ended  # day 22, PT-74: another member's claim: watched on, still in the cap (review: not forever)
        if polls >= limit and not waiting:
            return True  # METADATA_WAIT ran out
        polls += 1
        try:
            torrents, by_hash, error = await _lists(state).next(state)  # PT-68: one list for every guard
            if error is not None:
                raise error
            mine = by_hash.get(info_hash.lower())
            waiting = mine is not None and not _has_metadata(mine)  # PT-71: the last list's word, for the end
            seeking = waiting and mine is not None and mine.get("state") in METADATA_STATES
            sought += seeking
            absent = absent + 1 if mine is None else 0
            if mine is None and (listed or (time.monotonic() - start > wait and absent >= answers)):
                return True  # cancelled or removed meanwhile
            listed = mine is not None
            if mine is None:
                continue  # qBittorrent lists a new magnet a moment after it accepts it
            if not _has_metadata(mine):
                continue  # PT-68: still no details, so no file list to ask for
            named = await state.qbit.files(info_hash)
            if not named:
                continue  # no metadata yet
            rel = _relative(str(mine.get("content_path") or ""), state.settings.qbit_save_path,
                            str(mine.get("name", ""))).strip("/")
            # Its first path component, not its last: with "Create subfolder" a single file's content path is
            # "<name>/<file>", and a list naming "<name>/..." never matched the file's name (day-18 review).
            if rel != "." and rel.split("/")[0] not in {str(f.get("name") or "").split("/")[0] for f in named}:
                continue  # the (one-second cached) list still shows where it was before its metadata
            files = await root_files(state, mine)
            # Day 37 (the desk's r2 minor 2): a file named like FUSE's hidden copy of a deleted file (``_fuse_like``)
            # is refused as a magnet's name or an upload's element is; its files, once named, are only known here.
            fuse = any(_fuse_like(e) for f in named for e in str(f.get("name") or "").split("/"))
            if not fuse and not await asyncio.to_thread(shares_files, state, mine, torrents, library=True,
                                                        files=files):
                return True
            listed = {tuple(str(f.get("name") or "").split("/")): int(f.get("size") or 0) for f in named}
            if not fuse and rel not in ("", ".") and await _own_leftovers(state, info_hash, {rel.split("/")[0]},
                                                                          listed):
                return True  # day 28 round 2: its own files, left by its earlier add (``_left_by``): a re-add, kept
            if not state.settings.qbit_automation:  # beta: only production removes (it opens nothing: PT-63)
                log.warning("member magnet kept: automation off", extra={"info_hash": info_hash})
                return True
            await state.qbit.delete([info_hash], delete_files=False)
            unplaced(state, info_hash)  # day 37 round 4: gone, its name free at once
        except QbitError:
            continue
        except RuntimeError:
            return False  # the app is stopping: its qBittorrent client is closed
        log.warning("member magnet removed: its files land on someone else's", extra={"info_hash": info_hash})
        with contextlib.suppress(sqlite3.Error):
            await asyncio.to_thread(record, state.db, username, "refuse-magnet", info_hash, ALREADY_ON_DISK)
        return True


# Pentest PT-71 (day 21, docs/SECURITY.md "Day 21: PT-71"): GUARD_CAP counted the magnets *waiting*, not the ones
# *held*. When a guard's METADATA_WAIT ran out, its magnet stayed in qBittorrent unchecked and left the count, so a
# member could hold 30 more every 30 min (1,440 a day); 1,200 held made every account's Library 13 ms -> 1.1 s. Now a
# member's magnet still without its details at the end of the wait is removed (files kept: there are none, nothing was
# written), the activity log records it (EXPIRED_MAGNET) and the member's Downloads says so for a day (``TorrentList
# .removed``, NEVER_FOUND). Kept when another account added or joined it since (it is theirs too). An administrator's
# magnets get no guard and are never removed: theirs to keep or remove on Downloads, which marks them stuck.
EXPIRED_MAGNET = "expire-magnet"
NEVER_FOUND = "No one was sharing this copy, so it was removed."  # day 22 (U22-6): a removed magnet's words
EXPIRE_TRIES = 3  # qBittorrent not answering the removal: tried again each METADATA_POLL, then left for the next start
REMOVED_SHOWN = 86400.0  # seconds the member's Downloads names a magnet removed this way


def _wanted_by_others(state: Any, info_hash: str, username: str) -> tuple[set[str], float]:
    """The other accounts that added or joined this download since ``username``'s latest real add of it, and the
    newest of their claims (wall time; 0 for none). Day 22, PT-73: since the add the guard watches (``kind !=
    'joined'``). The adder's own later join (a re-paste, Play of it again) is newer than the others' joins and erased
    their claim. The account, not the session: a guard started from the administrator's TV keeps that request's
    MEMBER_VIEW. Day 23, PT-81 (docs/SECURITY.md "Day 23: security"): an account's claim dates from its first join
    since that add, so re-pasting doesn't renew it (a joiner re-pasting each half second held dead magnets for good).
    Day 27 round 2: read through ``ownership``."""
    others = ownership(state, username, info_hash).others
    return set(others), max(others.values(), default=0.0)


# Day-22 review (SHOULD-2, docs/SECURITY.md "Day 22: security", review fixes): PT-74 kept a dead magnet another member
# had joined for as long as the guard watched, and every wait's end started another, so it was never removed and took
# one of the adder's GUARD_CAP places for good (two accounts: 429 for the adder once the cap filled). Another member's
# claim now lasts one METADATA_WAIT of seeking from the newest join: the polls since it are at most the seconds since
# it over METADATA_POLL, so the guard counts on from there, and at that wait's end, with no newer join, the magnet is
# removed for everyone, each claimant's Downloads saying NEVER_FOUND. The administrator's claim still keeps it.


async def _expire(state: Any, info_hash: str, username: str, sought: int = 0) -> bool | int:
    """PT-71: remove a member's magnet whose METADATA_WAIT ran out without its details (``sought``: the polls it has
    been seeking for). False (the guard's row stays, so the next start watches and removes it): the app is stopping,
    qBittorrent didn't answer EXPIRE_TRIES times, or the database couldn't say whether another account wants it
    (never removed on a guess). True: removed, or kept for the administrator (theirs too; their magnets are uncapped).
    Day 22, PT-74: an int, kept for another member who joined less than a METADATA_WAIT of seeking ago: the guard
    watches on with that many polls counted, still in this member's GUARD_CAP (a second account's join ended it and
    freed the cap, so two accounts held dead magnets without bound)."""
    if not state.settings.qbit_automation:  # beta: its database is a nightly copy, so only production removes
        log.info("member magnet kept at its wait's end: automation off", extra={"info_hash": info_hash})
        return True
    try:
        others, newest = await asyncio.to_thread(_wanted_by_others, state, info_hash, username)
    except sqlite3.Error:
        return False
    if state.settings.admin_username in others:
        return True
    if others:
        since = min(sought, int(max(time.time() - newest, 0.0) / METADATA_POLL))
        if since < int(METADATA_WAIT / METADATA_POLL):
            return since
    for attempt in range(EXPIRE_TRIES):
        try:
            await state.qbit.delete([info_hash], delete_files=False)
            unplaced(state, info_hash)  # day 37 round 4: gone, its name free at once
            break
        except QbitError:
            if attempt == EXPIRE_TRIES - 1:
                return False
            await asyncio.sleep(METADATA_POLL)
        except RuntimeError:
            return False  # the app is stopping: its qBittorrent client is closed
    invalidate_downloads_view()
    log.info("member magnet removed: no details within the wait", extra={"info_hash": info_hash,
                                                                          "claimants": len(others) + 1})
    for account in (username, *sorted(others)):  # each claimant's Downloads says so (day-22 review)
        with contextlib.suppress(sqlite3.Error):
            await asyncio.to_thread(record, state.db, account, EXPIRED_MAGNET, info_hash.lower(), NEVER_FOUND)
    return True


def _validate(content: bytes, limit: int) -> TorrentMeta:
    try:
        return validate_torrent(content, limit)
    except InvalidTorrentError as exc:
        log.info("invalid torrent file", extra={"reason": str(exc)})
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "This isn’t a valid .torrent file.") from exc


MAX_REDIRECTS = 5


async def fetch_remote_torrent(http: httpx.AsyncClient, url: str, allowed: set[str], limit: int) -> bytes:
    """Download a .torrent from an authorized host only; every redirect hop is re-checked (anti-SSRF)."""
    for _hop in range(MAX_REDIRECTS + 1):
        parts = urlsplit(url)
        if parts.scheme != "https" or not host_allowed(parts.hostname, allowed):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Torrent URL host is not an authorized source")
        try:
            async with http.stream("GET", url, follow_redirects=False) as resp:
                if resp.is_redirect and "location" in resp.headers:
                    url = str(resp.url.join(resp.headers["location"]))
                    continue
                if resp.status_code != 200:
                    raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"Source returned HTTP {resp.status_code}")
                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.aiter_bytes():
                    total += len(chunk)
                    if total > limit:
                        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Remote torrent is too large")
                    chunks.append(chunk)
                return b"".join(chunks)
        except httpx.HTTPError as exc:
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY, f"Could not fetch torrent: {exc.__class__.__name__}"
            ) from exc
    raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Too many redirects fetching torrent")


@dataclass
class AddSteps:
    """Day 30, Riptide round 5 (docs/GET-AND-PLAY.md "Day 30: Riptide round 5"): where one ``/from-result``'s seconds
    go. Round 4's one 13.4 s add (and day 29's 14.4 s and 6.0 s) had no step to blame; each step's seconds now go on
    a ``play add steps`` line (hash prefix only, never a name) and on the press's stages line (``add_steps``)."""

    at: float = field(default_factory=time.monotonic)
    began: float = field(default_factory=time.monotonic)
    took: dict[str, float] = field(default_factory=dict)
    digest: str = ""
    joined: bool = False  # already there: nothing of its own was added
    reason: str = ""  # #380: a planned refusal's reason (ON_DISK_REASON), on its line and on the access line

    def __call__(self, name: str) -> None:
        now = time.monotonic()
        self.took[name] = round(self.took.get(name, 0.0) + now - self.at, 3)
        self.at = now


_ADD_STEPS: contextvars.ContextVar[AddSteps | None] = contextvars.ContextVar("add_steps", default=None)


def _step(name: str) -> None:
    """The seconds since the last step of this ``/from-result``, as ``name`` (ready-ahead's and Follow's adds: none)."""
    if (steps := _ADD_STEPS.get()) is not None:
        steps(name)


def _step_digest(info_hash: str) -> None:
    """The copy this ``/from-result`` is about, once known (before its checks: a 409's line says it too)."""
    if (steps := _ADD_STEPS.get()) is not None:
        steps.digest = info_hash.lower()


# #380 (docs/notes/get-and-play/repeat-press.md "Measuring the on-disk refusals"): each on-disk refusal of a Play press
# is logged with whether this same copy was added here before, its place in the account's play order, and its
# quality and size class; the copy the press then took has a second line. No names. A week of these lines decides
# whether a pack partly on disk should ever pass (the day 28 rule stays until then).
ON_DISK_WAIT = 60.0  # s a refusal waits for the copy the same account's press takes next
SIZE_CLASSES = ((1, "<1GB"), (3, "1-3GB"), (8, "3-8GB"), (20, "8-20GB"))


def _size_class(size: Any) -> str | None:
    gb = (size or 0) / 2**30
    if not gb:
        return None
    return next((label for top, label in SIZE_CLASSES if gb < top), ">20GB")


def _placed_in_order(state: Any, username: str, body: dict[str, Any]) -> dict[str, Any]:
    """The pressed copy's place in this account's own play order (PT-88b, as the race's ``_find``), quality and size
    class; ``rank`` None when no lookup of this account offered it."""
    found = race._find(state, username, body)
    if found is None:
        return {"rank": None, "tier": None, "size": None}
    order, row, _key = found
    return {"rank": order.index(row), "tier": row.get("tier"), "size": _size_class(row.get("size_bytes"))}


def _added_before(state: Any, digest: str) -> bool:
    with state.db.connect() as conn:
        return conn.execute("SELECT 1 FROM submissions WHERE lower(info_hash) = ? AND kind != 'joined' LIMIT 1",
                            (digest,)).fetchone() is not None


async def _note_on_disk(state: Any, username: str, digest: str, body: dict[str, Any]) -> None:
    """One refusal's line, kept for the copy this account's press takes next (``_note_taken``)."""
    try:
        refused = {"hash": digest[:8], "same_copy": bool(digest) and await asyncio.to_thread(_added_before, state,
                                                                                               digest),
                   **_placed_in_order(state, username, body)}
        log.info("play refused on disk", extra=refused)
        kept: dict[str, list[dict[str, Any]]] = getattr(state, "_on_disk_refused", None) or {}
        state._on_disk_refused = kept
        now = time.monotonic()
        mine = [r for r in kept.get(username, []) if now - r["at"] <= ON_DISK_WAIT]
        kept[username] = [*mine, {**refused, "at": now}][-3:]  # (Play tries 3 copies at most)
    except Exception:  # noqa: BLE001 - a log line never fails the press
        log.debug("on-disk refusal not noted", exc_info=True)


def _note_taken(state: Any, username: str, joined: bool, body: dict[str, Any]) -> None:
    """The copy this account's press took after on-disk refusals: one line per refusal, the two copies side by side.
    #1285 r1 (the desk's blocker 5): no download id on it, since the persisted log drops the refusal's ``hash``."""
    try:
        kept: dict[str, list[dict[str, Any]]] = getattr(state, "_on_disk_refused", None) or {}
        now = time.monotonic()
        refused = [r for r in kept.pop(username, []) if now - r["at"] <= ON_DISK_WAIT]
        if not refused:
            return
        taken = _placed_in_order(state, username, body)
        for r in refused:
            log.info("play took instead", extra={
                "same_copy": r["same_copy"], "refused_rank": r["rank"],
                "refused_tier": r["tier"], "refused_size": r["size"], "rank": taken["rank"], "tier": taken["tier"],
                "size": taken["size"], "joined": joined, "after_s": round(now - r["at"], 1)})
    except Exception:  # noqa: BLE001 - a log line never fails the press
        log.debug("on-disk refusal's next copy not noted", exc_info=True)


@contextlib.contextmanager
def _timed_add(state: Any) -> Iterator[AddSteps]:
    steps, outcome = AddSteps(), ""
    token = _ADD_STEPS.set(steps)
    try:
        yield steps
        outcome = "joined" if steps.joined else "added"
    except HTTPException as exc:
        outcome = str(exc.status_code)
        raise
    except BaseException:
        outcome = "failed"
        raise
    finally:
        _ADD_STEPS.reset(token)
        total = round(time.monotonic() - steps.began, 3)
        log.info("play add steps", extra={"hash": steps.digest[:8], "outcome": outcome, "total_s": total,
                                          "steps": steps.took, **({"reason": steps.reason} if steps.reason else {})})
        if not steps.joined:  # the desk's review of #364: a join's ~0 s steps never replace the add's own
            note_add_steps(state, steps.digest, steps.took)


@router.post("/from-result", response_model=Submitted, status_code=201)
async def add_from_result(body: FromResultRequest, request: Request, state: StateDep, session: CsrfDep) -> Submitted:
    """Add a search result: prefer the official .torrent from the provider's own host, else its magnet."""
    with _timed_add(state) as steps:
        return await _add_from_result(body, request, state, session, steps)


async def _add_from_result(body: FromResultRequest, request: Request, state: Any, session: Any,
                           steps: AddSteps) -> Submitted:
    ratings.require_grant(state, session.username, body.torrent_url, body.magnet_url)  # day 36: a person's level
    _require_attestation(body.attest_rights)
    magnet_name = None
    with contextlib.suppress(InvalidTorrentError):
        magnet_name = validate_magnet(body.magnet_url).name if body.magnet_url else None
    await _family_safe(state, session.username, (body.title, magnet_name))
    # What someone asked for never queues behind fetch-ahead: a new add starts at the front of the queue (``top``),
    # and topPrio moves a download that was already there (joined). For a new magnet topPrio alone could miss: it
    # ignores a hash qBittorrent doesn't list yet, and magnets are added asynchronously.
    # A member's magnet_url is guarded as a pasted one is (day-18 review of PT-60); since day 28 every new add here,
    # the administrator's and a torrent_url's too, is refused over a name already there (``add_result``).
    member = None if is_admin(state, session.username) else session.username
    another = body.another_of if another_copy_on(state) else None
    if another is not None:
        settings = state.settings
        if not await asyncio.to_thread(has_free_space, settings.downloads_dir,
                                       settings.min_free_bytes + (body.size_bytes or 0)):
            raise HTTPException(status.HTTP_507_INSUFFICIENT_STORAGE,
                                "There isn't room on the server for another copy. Nothing was downloaded.")
    # #336: a Play press whose own link isn't in hand yet: a fitting partner whose link is starts EARLY_AFTER after
    # the click (app/race.py ``early_arm``); the pressed add below never waits for it
    early = (race.early_arm(state, session.username,
                            body.model_dump(include={"provider", "title", "torrent_url", "magnet_url"}))
             if body.play and race.enabled(state) else None)
    ASKING.set(session.username)  # #378 part 2: the add reads this member's index list (this request's context only)
    try:
        added = await add_result(state, body.provider, body.torrent_url, body.magnet_url, body.title, top=True,
                                 member=member, forced=body.play)
    except HTTPException as exc:
        race.early_drop(state, early)  # no press, no race: its early copy goes
        if exc.status_code == status.HTTP_409_CONFLICT and exc.detail == ALREADY_ON_DISK:
            # #380: Play's planned move to its next copy, not a fault: said on both lines so triage can pass it by
            steps.reason = request.state.refusal = ON_DISK_REASON
            # any press: the TV's Get & play sends no ``play`` flag
            await _note_on_disk(state, session.username, steps.digest, _row_keys(body))
        if member is None and exc.status_code == status.HTTP_409_CONFLICT and exc.detail == ALREADY_ON_DISK:
            raise HTTPException(status.HTTP_409_CONFLICT, ADMIN_ON_DISK) from exc  # round 2: their own words
        raise
    except BaseException:
        race.early_drop(state, early)
        raise
    finally:
        if early is not None:
            early.returned()
    steps.digest = added.info_hash.lower()
    if another is not None:  # before the download finishes: the caretaker leaves both copies (survives a restart)
        try:  # the download runs whatever happens here: a busy database never turns the add into an error
            await asyncio.to_thread(keep_both_copies, state.db, another)
        except Exception as exc:  # noqa: BLE001 - logged; the caretaker's own partway rule still holds
            log.warning("another copy: keep-both not recorded", extra={"media_id": another, "error": repr(exc)[:200]})
    if race.enabled(state):  # day 27, CLEARSTREAM_RACE (app/race.py; docs/GET-AND-PLAY.md)
        if added.joined and await race.hand_over(state, session.username, added.info_hash.lower()):
            added.joined = False  # a copy this account's race added for this press: the page's own add now
            race.early_drop(state, early)  # that race is the press's: no second one
        elif not added.joined:  # raced from the press if its Play wait asks about it
            race.note_add(state, session.username, added.info_hash.lower(),
                          body.model_dump(include={"provider", "title", "torrent_url", "magnet_url"}), early=early)
        else:
            race.early_drop(state, early)  # a join is never raced
            # #380: unless it is the copy this person's page just let go: the same race, by the first press's clock
            race.rejoin(state, session.username, added.info_hash.lower(), entry=_row_keys(body))
        steps("race")
    if not added.joined:
        # Day 22: its stages are logged from the wait's availability asks; day 27b: forced in the add (``forced``)
        note_play_add(state, added.info_hash, forced=added.forced)
        if body.play:  # day 29: the copies it was chosen from, on its stages line
            note_play_candidates(state, session.username, added.info_hash, body.model_dump())
        steps("note")
    await state.qbit.top_priority([added.info_hash])
    steps("top")
    # A join is recorded as "joined", so it never counts as this account having added the download.
    # Off the event loop: the audit write may wait up to 20 s for a stalled writer.
    await asyncio.to_thread(_audit, state, request, session.username, "joined" if added.joined else added.kind,
                            added.source, added.info_hash, added.name, added.provider, body.license_name or None)
    steps("audit")
    _note_taken(state, session.username, added.joined, _row_keys(body))  # #380's measure
    steps.joined = added.joined
    return Submitted(info_hash=added.info_hash, name=added.name, joined=added.joined)


@dataclass
class Added:
    info_hash: str
    name: str | None
    kind: str  # audit kind: provider | provider-magnet
    source: str
    provider: str
    joined: bool = False  # already present: never this request's to cancel or delete
    forced: bool = False  # day 27b: added force-started and tagged watch.FORCED_TAG (``add_result``'s ``forced``)
    # Desk review (greedy flag on only): this account's own warm taken over, nothing added. It was never added forced,
    # so the first Play ask force-starts it, and its held state (from the warm) is its own: not forgotten.
    adopted: bool = False


LIST_WAIT = 10.0  # seconds a just-added magnet may take to appear in qBittorrent's list (it adds them async)
LIST_POLL = 0.5
_selecting: set[asyncio.Task[None]] = set()  # running _select_when_listed tasks, kept so they aren't collected


def select_files(state: Any, added: Added) -> None:
    """For ready-ahead and Follow, after the add or join of ``added`` is in the submission audit: a Get & play
    link asking for one episode of a season pack has that episode's file selected as soon as qBittorrent has the
    pack's file list (``watch.start_selection``). Nobody polls availability for what they add, so the pack would
    otherwise download from episode 1 until someone opens the title (docs/DOWNLOADS.md "Season packs").

    Called after the audit row, not inside ``add_result``: the selection reads the asked episodes from the audit,
    and for a join (a second episode out of a pack already there) it would otherwise find the pack's earlier
    selection already applied and stop before the new episode was recorded. Not for Play's own adds: its page
    polls availability every 2 s, which selects, and a second selector racing it could switch "first and last
    pieces first" back off (qBittorrent only offers a toggle)."""
    from app.watch import marked_episode

    if marked_episode(added.source) is None:
        return  # an ordinary link: nothing to select, no task
    task = asyncio.get_running_loop().create_task(_select_when_listed(state, added.info_hash, added.source))
    _selecting.add(task)
    task.add_done_callback(_selecting.discard)


async def _select_when_listed(state: Any, info_hash: str, link: str) -> None:
    # select_when_ready takes a torrent missing from the list for one removed meanwhile, so wait until
    # qBittorrent lists the new magnet (a moment after torrents/add answers) before starting it.
    from app.watch import start_selection

    for _ in range(int(LIST_WAIT / LIST_POLL)):
        try:
            if await _present(state, info_hash):
                break
        except HTTPException:  # set aside since the add
            return
        await asyncio.sleep(LIST_POLL)
    start_selection(state, info_hash, link)


async def add_result(state: Any, provider_id: str, torrent_url: str | None, magnet_url: str | None,
                     title: str = "", *, top: bool = False, member: str | None = None,
                     forced: bool = False) -> Added:
    """Add a search result to qBittorrent (sequential, first/last piece first). Shared by Play, ready-ahead and
    Follow. Each caller records the add or join (``record_submission``); ready-ahead and Follow then call
    ``select_files``.

    A magnet that names no tracker (every local-index link) gets public trackers (``qbit.with_trackers``), so its
    file details and peers don't hang on qBittorrent's DHT alone; the recorded ``source`` stays the link as found.
    ``top``: someone is waiting for it (Play, a chosen version), so it starts at the front of qBittorrent's queue;
    ready-ahead and Follow fetch ahead and keep their place (docs/PLAY-NOW.md).
    ``member``: the account (not the administrator) whose client sent ``magnet_url`` (``/from-result``). A magnet
    the client sends is only the client's word, so it gets a pasted magnet's guard (PT-60, ``add_magnet``):
    ``guard_metadata`` once added, in PT-68's cap. A ``torrent_url`` is fetched from the provider itself (a registered
    token or an allowed host), so it and what it resolves to are the provider's.

    Day 28 (docs/SECURITY.md "Day 28: a press over a name already there"): every new add here, whoever pressed and
    whatever the link, is refused (409 ``ALREADY_ON_DISK``) when its names land on something there (``_names_land``,
    PT-60/62). qBittorrent 5.1 takes a same-named file as the torrent's own, so a later removal with files deleted a
    library film. The administrator's override is their paste and upload only, never a press."""
    added = await _add_result(state, provider_id, torrent_url, magnet_url, title, top=top, member=member,
                              tag=FORCED_TAG if forced and forcing(state) else None)
    if not added.joined and not added.adopted:
        partial.forget(state, added.info_hash)  # day 27b: a hash added again starts with no held or stuck state
    return added


def _hand_added(state: Any, info_hash: str, content: bytes, name: str | None) -> None:
    """#997 round 1: an uploaded .torrent is the household's say-so, fake-shaped or listed: un-list it (``fakes``)."""
    fakes.hand_added(state.db, info_hash, fakes.torrent_files(content), (name,))


async def _refuse_fake(
    state: Any, info_hash: str, content: bytes | None = None, names: tuple[str | None, ...] = ()
) -> None:
    """P0 #167 (``app/fakes.py``): a listed fake, or a .torrent whose file list shows one, is refused before Static's
    own add; 409, so Play, the race, Follow and "Get another copy" take their next candidate. Never a hand add
    (#997)."""
    files = await asyncio.to_thread(fakes.torrent_files, content) if content is not None else None
    if files is None:
        # #378 part 2 (docs/notes/get-and-play/real-copy.md): a magnet's list from the local index, when it has one
        # (usually already read by the release lookup). Only a refusal is taken from it: a list the index cut short
        # never says "only in an archive" (indexfiles.unsafe), and an unknown list adds as before
        index = indexfiles.local_index(getattr(state, "registry", None))
        # as the member who pressed (``ASKING``, set by /from-result and the race): their release lookup has usually
        # just read it, so a press costs one index call at most (PT-88b)
        listed = (await indexfiles.lookup(index, [info_hash])).get(info_hash.lower())
        if indexfiles.unsafe(listed):
            files = listed.files if listed is not None else None
    if await asyncio.to_thread(fakes.refuse, state.db, info_hash, files, names):
        raise HTTPException(status.HTTP_409_CONFLICT, fakes.REFUSED)


async def _add_result(state: Any, provider_id: str, torrent_url: str | None, magnet_url: str | None, title: str, *,
                      top: bool, member: str | None, tag: str | None) -> Added:
    since = time.monotonic()  # #1285 r1: before this press reads the list (``_added_meanwhile``)
    provider = state.registry.get_enabled(provider_id)
    if provider is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Provider is not enabled")
    if getattr(provider, "discovery_only", False):
        raise HTTPException(403, "This catalog is browse-only; downloads are disabled")
    s = state.settings
    if not torrent_url:
        if not magnet_url:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "torrent_url or magnet_url is required")
        if not provider.allows_magnets:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "This source does not publish magnet links")
        try:
            magnet = validate_magnet(magnet_url)
        except InvalidTorrentError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
        await _refuse_fake(state, magnet.info_hash, names=(magnet.name, title))
        _step("link")
        adopted = await _warmed(state, magnet.info_hash)
        _step("warm")
        joined = not adopted and await _present(state, magnet.info_hash)
        _step("listed")
        if not joined and not adopted:
            joined = not await _add_magnet(state, magnet_url.strip(), magnet.info_hash, top=top, tag=tag,
                                           guard=member, since=since)
        return Added(magnet.info_hash, magnet.name or title or None, "provider-magnet", magnet_url.strip(), provider.id,
                     joined, bool(tag) and not joined and not adopted, adopted)
    from app.providers.catalog import CatalogProvider

    if isinstance(provider, CatalogProvider):
        content = await provider.fetch_torrent(torrent_url, s.max_remote_torrent_bytes)
        _step("link")  # the catalog's .torrent or magnet (round 4's suspect for the 13.4 s add)
        if isinstance(content, str):
            magnet = validate_magnet(content)
            await _refuse_fake(state, magnet.info_hash, names=(magnet.name, title))
            adopted = await _warmed(state, magnet.info_hash)
            _step("warm")
            joined = not adopted and await _present(state, magnet.info_hash)
            _step("listed")
            if not joined and not adopted:
                # Day 28: a source's magnet with no name says its names only with its metadata, so a member's gets the
                # guard (and PT-68's cap) a page-sent one gets; a named one is checked by its name before the add.
                guard = member if member and not _magnet_names(content) else None
                joined = not await _add_magnet(state, content, magnet.info_hash, top=top, tag=tag, guard=guard,
                                               since=since)
            return Added(magnet.info_hash, magnet.name or title or None, "provider-magnet", content, provider.id,
                         joined, bool(tag) and not joined and not adopted, adopted)
    else:
        content = await fetch_remote_torrent(
            state.http, torrent_url, provider.allowed_torrent_hosts, s.max_remote_torrent_bytes
        )
        _step("link")
    meta = _validate(content, s.max_remote_torrent_bytes)
    await _refuse_fake(state, meta.info_hash, content, (meta.name, title))
    adopted = await _warmed(state, meta.info_hash)
    _step("warm")
    joined = not adopted and await _present(state, meta.info_hash)
    _step("listed")
    _step_digest(meta.info_hash)  # #380: a refusal's line names its copy too
    if not joined and not adopted:
        async with placing(state):  # day 37 round 4: the checks and the add, one placement at a time
            joined = await _added_meanwhile(state, meta.info_hash, since)  # #1285 r1: an overlapping press's add
            if not joined:
                # Day 28, any account: file by file (round 2), and its own leftovers don't count
                # (``_own_leftovers``, proven by its own file list, round 3)
                hits = await asyncio.to_thread(_files_hit, state, content)
                listed = await asyncio.to_thread(_torrent_files, content) if hits else None
                if hits is None or (hits and not await _own_leftovers(state, meta.info_hash, hits, listed)):
                    raise HTTPException(status.HTTP_409_CONFLICT, ALREADY_ON_DISK)
                # Day 37 (pre-existing, the desk's r2 review): the file-by-file check reads the disk only, so a copy
                # named like another listed download whose files aren't written yet was added beside it.
                # qBittorrent's list now refuses it, as a magnet's and an upload's names are (``_taken_by_others``;
                # not knowing the list: the add fails next).
                others = await _taken_by_others(state, meta.info_hash)
                if others and any(w in others or w.strip() in others
                                  for n in _top_names(content) for w in _written_names(n) or {n}):
                    raise HTTPException(status.HTTP_409_CONFLICT, ALREADY_ON_DISK)
                _step("names")
                await asyncio.to_thread(_require_space, state, meta.total_size)
                _step("space")
                filename = re.sub(r"[^A-Za-z0-9._-]", "_", meta.name)[:150] + ".torrent"
                with placement(state, meta.info_hash, _listed_names(content)):
                    await state.qbit.add_torrent_file(filename, content, save_path=s.qbit_save_path,
                                                      category=s.qbit_category, top=top, forced=tag)
                _just_added(state, meta.info_hash)
                _step("add")
    return Added(meta.info_hash, meta.name, "provider", torrent_url, provider.id, joined,
                 bool(tag) and not joined and not adopted, adopted)


async def _add_magnet(state: Any, uri: str, info_hash: str, *, top: bool, tag: str | None,
                      guard: str | None, since: float | None = None) -> bool:
    """A result's new magnet: refused when a name it gives lands on something there (``_magnet_lands_on_existing``,
    any account, day 28), else added; ``guard``: the member whose ``guard_metadata`` watches it, in PT-68's cap.
    False: an overlapping press added it meanwhile, so this one joins it (``_added_meanwhile``)."""
    _step_digest(info_hash)  # #380: a refusal's line names its copy too
    async with placing(state):  # day 37 round 4: the check and the add, one placement at a time
        if await _added_meanwhile(state, info_hash, since):
            return False
        if await _magnet_lands_on_existing(state, uri, info_hash):
            raise HTTPException(status.HTTP_409_CONFLICT, ALREADY_ON_DISK)
        _step("names")
        s = state.settings
        await asyncio.to_thread(_require_space, state)
        _step("space")
        if guard:
            _guard_room(state, guard)  # PT-68: a guarded magnet counts
        try:
            with placement(state, info_hash, _magnet_names(uri)):
                await state.qbit.add_magnet(uri, save_path=s.qbit_save_path, category=s.qbit_category, trackers=True,
                                            top=top, forced=tag)
            _just_added(state, info_hash)
            _step("add")
            if guard:
                guard_metadata(state, info_hash, guard)
        finally:
            if guard:
                _added(state, guard)
    return True


async def _warmed(state: Any, info_hash: str, *, adopt: bool = True) -> bool:
    """Day 27 (app/greedy.py): True when this request's account had warmed this copy before the press, and it is now
    that account's add (nothing more to add). Anyone else's warm of it is removed first. Flag off: False, no work."""
    layer = greedy.of(state)
    return False if layer is None else await layer.claim(ACCOUNT.get(), info_hash, adopt=adopt)


async def _present(state: Any, info_hash: str) -> bool:
    """Already in qBittorrent (fetched ahead, or added earlier)? Then Play joins it: qBittorrent refuses
    duplicates, and that refusal ended a live Play of a title ready-ahead had already fetched."""
    try:
        torrent = await _find(state, info_hash)
    except QbitError:
        return False
    if torrent and set_aside_download(torrent):
        # False would ask qBittorrent to add the same hash again. Play tries another copy on 409.
        raise HTTPException(status.HTTP_409_CONFLICT, "This copy is unavailable. Try another copy.")
    return torrent is not None


class WarmRequest(BaseModel):
    provider: str = Field(max_length=64)
    torrent_url: str = Field(max_length=2048)


@router.post("/warm", status_code=202, response_class=Response)
async def warm_result(body: WarmRequest, state: StateDep, session: CsrfDep) -> Response:
    """Resolve a search result's download link before Play is pressed. Adds nothing to qBittorrent."""
    from app.providers.catalog import CatalogProvider

    ratings.require_grant(state, session.username, body.torrent_url)  # day 36: only a copy of an allowed title

    provider = state.registry.get_enabled(body.provider)
    if not isinstance(provider, CatalogProvider) or getattr(provider, "discovery_only", False):
        return Response(status_code=202)
    with contextlib.suppress(ProviderError):
        await provider.warm_torrent(body.torrent_url, state.settings.max_remote_torrent_bytes)
    return Response(status_code=202)


def deleting_snapshot(state: Any) -> tuple[frozenset[str], frozenset[str]]:
    """Snapshot of root-0 paths currently being deleted with their files (``deleting_files``): ``(exact, prefixes)``.
    Capture AFTER reading ``state.qbit.torrents()`` and BEFORE querying ``local_matches`` so a concurrent
    ``qbit.delete(..., delete_files=True)`` + ``forget_files`` never exposes a doomed partial download as a finished
    library file."""
    active: dict[object, tuple[frozenset[str], str | None]] = getattr(state, "_deleting_files", None) or {}
    if not active:
        return frozenset(), frozenset()
    exact = frozenset().union(*(paths for paths, _prefix in active.values()))
    prefixes = frozenset(prefix for _paths, prefix in active.values() if prefix)
    return exact, prefixes


def is_deleting(row: Any, deleting: tuple[frozenset[str], frozenset[str]]) -> bool:
    """True when ``row`` names a root-0 file currently inside ``deleting_files``."""
    exact, prefixes = deleting
    if (not exact and not prefixes) or row["root_index"] != 0:
        return False
    rel = str(row["rel_path"])
    return rel in exact or any(rel == prefix or rel.startswith(prefix + "/") for prefix in prefixes)


@contextlib.asynccontextmanager
async def deleting_files(state: Any, torrent: dict[str, Any] | None, *, files: bool) -> AsyncIterator[list[str] | None]:
    """Guard ``state.qbit.delete(..., delete_files=True)`` through ``forget_files``.

    Reads ``own_files`` BEFORE the torrent disappears from qBittorrent/opening-engine (so multi-file torrents drop
    their own ``media`` rows even while libtorrent unlinks files asynchronously on disk), and holds the target paths in
    ``state._deleting_files`` until ``forget_files`` commits (or exits without dropping DB rows if ``delete`` fails).
    """
    if not files or not torrent:
        yield None
        return
    gone = await own_files(state, torrent)
    rel = _relative(
        str(torrent.get("content_path") or ""), state.settings.qbit_save_path, str(torrent.get("name", ""))
    ).rstrip("/")
    if gone:
        exact: frozenset[str] = frozenset(p for p in gone if p)
        prefix: str | None = None
    elif rel and rel not in {".", "/"}:
        exact = frozenset({rel})
        prefix = rel
    else:
        exact, prefix = frozenset(), None
    active: dict[object, tuple[frozenset[str], str | None]] | None = getattr(state, "_deleting_files", None)
    if active is None:
        active = state._deleting_files = {}
    token = object()
    if exact or prefix:
        active[token] = (exact, prefix)
    try:
        yield gone
    finally:
        active.pop(token, None)


def forget_files(state: Any, torrent: dict[str, Any], files: list[str] | None = None) -> None:
    """Drop library rows for a deleted download's files now, not at the next scan. Otherwise the title's
    availability lists the vanished file as playable (seen live when Play dropped a losing copy).

    Day 28 round 3 (the desk's BLOCKER 1): only this download's own files, never everything under its folder. An
    episode added into "Family.Show/" beside episodes already there (round 2's file-by-file check, or any
    administrator add on production) made its removal drop every row of the show, and the cascade every member's
    positions and watched marks with them, while qBittorrent removed one episode's file. ``files``: its own library
    paths (``own_files``, read before the delete). Without them, a row under its folder goes only once its file is
    gone from the disk; a file still there stays until the next scan finds it gone."""
    import os

    from app.routers import media as media_router
    from app.watch import _relative

    rel = _relative(str(torrent.get("content_path") or ""), state.settings.qbit_save_path, str(torrent.get("name", "")))
    if not rel or rel in {".", "/"}:
        return
    root = state.settings.downloads_dir
    if not root.is_dir():
        return  # the desk's review: the downloads disk isn't there (unmounted, dropped): its rows wait for a scan

    def missing(path: str) -> bool:
        # The desk's review: only "no such file" is gone. ``os.path.lexists`` is False on any OSError (EIO, ESTALE,
        # a dropped mount), which made a disk error drop the show's rows, and the cascade every member's positions.
        try:
            os.lstat(root / path)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return False

    prefix = rel.rstrip("/") + "/"
    with state.db.connect() as conn:
        under = [r["rel_path"] for r in conn.execute(
            "SELECT rel_path FROM media WHERE root_index=0 AND (rel_path=? OR substr(rel_path, 1, ?)=?)",
            (rel, len(prefix), prefix))]
        own = set(files or ())
        gone = [p for p in under if p in own or p == rel or missing(p)]
        conn.executemany("DELETE FROM media WHERE root_index=0 AND rel_path=?", [(p,) for p in gone])
    if gone:
        media_router.forget_resolved(root, gone)


async def own_files(state: Any, torrent: dict[str, Any] | None) -> list[str] | None:
    """A download's own files as library paths (from qBittorrent's file list, read before it is deleted), for
    ``forget_files``; None when qBittorrent can't list them."""
    if not torrent or not torrent.get("hash"):
        return None
    try:
        listed = await state.qbit.files(str(torrent["hash"]))
    except QbitError:
        return None
    save = PurePosixPath(str(torrent.get("save_path") or state.settings.qbit_save_path))
    return [_relative(str(save / str(f.get("name") or "")), state.settings.qbit_save_path, str(f.get("name") or ""))
            for f in listed]


HashPath = Annotated[str, PathParam(pattern=HASH_PATTERN, description="40/64 hex-char info-hash")]


NOT_YOURS = "Only the person who added this download, or an administrator, can change it."


def is_admin(state: Any, username: str) -> bool:
    return bool(state.auth.is_admin(username))


def latest_adds(state: Any, info_hash: str | None = None) -> dict[str, dict[str, Any]]:
    """Who added each download: the latest real add (not a join), so a download deleted earlier and added
    again belongs to the re-adder. Downloads from before accounts were recorded belong to no one."""
    key = info_hash.lower() if info_hash else None
    with state.db.connect() as conn:
        rows = conn.execute(
            "SELECT lower(info_hash) AS hash, username, created_at FROM submissions WHERE kind != 'joined' "
            "AND info_hash IS NOT NULL AND (? IS NULL OR lower(info_hash)=?) ORDER BY created_at, id",
            (key, key)).fetchall()
    return {r["hash"]: dict(r) for r in rows}  # oldest first, so the latest add wins


@dataclass(frozen=True)
class Ownership:
    """Who holds one download, as seen by ``username`` (``ownership``)."""

    owner: str | None  # the latest real add's account (never a join); None: nobody's, or from before accounts
    owner_at: float  # when that add was made (0 for none)
    others: dict[str, float]  # other accounts with a row since ``username``'s latest real add: each one's first
    others_last: float = 0.0  # the newest of those accounts' rows since (day 28: what times a hold, ``held_until``)

    @property
    def shared(self) -> bool:
        return bool(self.others)


def ownership(state: Any, username: str, info_hash: str) -> Ownership:
    """Day 27 round 2 (docs/SECURITY.md "Day 27: one ownership rule"): the one reading of ``submissions`` behind
    ``may_manage``, ``cancellable``, ``_others_took_part``, ``_wanted_by_others`` and ``race._ours``. Each kept its own
    query before, and they drifted: the race counted any other account's row ever, so an add removed and made again
    still read as shared; the keep and cancel counted none of them (the day-27 P0).

    ``others``: every other account that added or joined the download since ``username``'s latest real add (all of
    them if it has none). PT-81's rule: each from its first row since, so a re-paste never renews a claim. A join up
    to CLAIM_WINDOW before that add counts too, because the add is in qBittorrent, and can be joined, a moment before
    its row is written. Older rows belong to an earlier copy that was removed."""
    key = info_hash.lower()
    with state.db.connect() as conn:
        last = conn.execute(
            "SELECT username, created_at FROM submissions WHERE kind != 'joined' AND lower(info_hash) = ? "
            "ORDER BY created_at DESC, id DESC LIMIT 1", (key,)).fetchone()
        rows = conn.execute(
            "SELECT username, MIN(created_at), MAX(created_at) FROM submissions WHERE lower(info_hash) = ? "
            "AND username IS NOT NULL AND username != ? AND created_at >= COALESCE((SELECT MAX(created_at) "
            "FROM submissions WHERE lower(info_hash) = ? AND username = ? AND kind != 'joined'), 0) "
            "- (CASE WHEN kind = 'joined' THEN ? ELSE 0 END) GROUP BY username",
            (key, username, key, username, CLAIM_WINDOW)).fetchall()
    return Ownership(last["username"] if last else None, float(last["created_at"] or 0) if last else 0.0,
                     {str(r[0]): float(r[1] or 0) for r in rows}, max((float(r[2] or 0) for r in rows), default=0.0))


def may_manage(state: Any, username: str, info_hash: str, adds: dict[str, dict[str, Any]] | None = None) -> bool:
    """Pause, resume or remove a download: the account that added it, or the administrator (audit 2026-11-17:
    any member could pause or delete anyone's). Joining it (Play on someone else's download) doesn't count."""
    if is_admin(state, username):
        return True
    if adds is None:
        return ownership(state, username, info_hash).owner == username
    last = adds.get(info_hash.lower())
    return bool(last and last["username"] == username)


async def _find(state: Any, info_hash: str) -> dict[str, Any] | None:
    return next((t for t in await state.qbit.torrents() if str(t.get("hash", "")).lower() == info_hash.lower()), None)


def _finished(torrent: dict[str, Any] | None) -> bool:
    return float((torrent or {}).get("progress", 0) or 0) >= 1


def _overlaps(a: str, b: str) -> bool:
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


async def root_files(state: Any, torrent: dict[str, Any] | None) -> list[str] | None:
    """The file paths of a download with no folder of its own (a multi-file torrent saved straight into the downloads
    folder: its content path is that folder), for ``shares_files``; None for any other download, or when qBittorrent
    can't list them."""
    if not torrent:
        return None
    root = _relative(str(torrent.get("content_path") or ""), state.settings.qbit_save_path,
                     str(torrent.get("name", "")))
    if root.strip("/") != ".":
        return None
    try:
        return [str(f.get("name") or "") for f in await state.qbit.files(str(torrent.get("hash", "")))]
    except QbitError:
        return None


def shares_files(state: Any, torrent: dict[str, Any], torrents: list[dict[str, Any]], *, library: bool,
                 files: list[str] | None = None) -> bool:
    """Are this download's files on disk also someone else's? Its folder (or file) is, contains or is inside
    another download's in qBittorrent, or (``library``) holds a library file that was already there when it was
    added. Deleting it "with its files" would delete those too (pentest PT-1: a member's crafted torrent named a
    finished film's path, sat at 0 % because the bytes failed its piece hashes, and its "partial data" was the film).

    Files qBittorrent wrote for this download are newer than its ``added_on``; a library row older than that was
    someone else's. Not knowing where its files are, or when it was added, counts as shared.

    A download with no folder of its own (content path "."; day-1 review: its partial data stayed on disk for good) is
    judged by its own file paths, ``files`` (``root_files``); without them it counts as shared. Next to another such
    download, whose files are not known here, it counts as shared too."""
    save_root = state.settings.qbit_save_path

    def rel(raw: dict[str, Any]) -> str:
        return _relative(str(raw.get("content_path") or ""), save_root, str(raw.get("name", ""))).strip("/")

    mine, digest = rel(torrent), str(torrent.get("hash", "")).lower()
    paths = [f.strip("/") for f in files] if mine == "." and files else [mine]
    if any(not p or p == "." or ".." in p.split("/") or PurePosixPath(p).is_absolute() for p in paths):
        return True
    others = [o for t in torrents if str(t.get("hash", "")).lower() != digest and (o := rel(t))]
    if mine == "." and "." in others:
        return True
    if any(_overlaps(p, o) for p in paths for o in others):
        return True
    if not library:
        return False
    added = float(torrent.get("added_on", 0) or 0)
    with state.db.connect() as conn:
        older = any(conn.execute(
            "SELECT 1 FROM media WHERE root_index=0 AND (rel_path=? OR substr(rel_path, 1, ?)=?) AND (? OR mtime < ?) "
            "LIMIT 1", (p, len(p) + 1, p + "/", added <= 0, added)).fetchone() for p in paths)
    return older or any(_older_on_disk(state, p, added) for p in paths)


def _older_on_disk(state: Any, rel: str, added: float) -> bool:
    """Day 28 round 3 (the desk's BLOCKER 2): the library rule read from the disk itself, so a file the library hasn't
    indexed counts too. A same-copy re-add over its own leftovers (``_own_leftovers``) rechecks from 0 %, so it is an
    unfinished copy a cancel may delete, and its leftovers are older than its add: they stay, whoever cancels. A file
    older than ``added``, a symlink, a second hard link or a folder that can't be read (or more than LEFT_WALK files)
    counts as someone else's; nothing there at all counts as nothing."""
    import os
    import stat

    path = state.settings.downloads_dir / rel

    def other(info: os.stat_result) -> bool:
        return (not stat.S_ISREG(info.st_mode) or info.st_nlink > 1 or added <= 0 or info.st_mtime < added)

    try:
        info = os.lstat(path)
    except OSError:
        return False  # nothing there (or a name the disk can't take): nothing to keep
    if not stat.S_ISDIR(info.st_mode):
        return other(info)

    def unread(exc: OSError) -> None:
        raise exc

    try:
        seen = 0
        for folder, dirs, files in os.walk(path, onerror=unread):
            for name in [*dirs, *files]:
                found = os.lstat(os.path.join(folder, name))
                if stat.S_ISDIR(found.st_mode):
                    continue
                seen += 1
                if seen > LEFT_WALK or other(found):
                    return True
    except OSError:
        return True
    return False


async def cleanup_keeps_files(state: Any, torrent: dict[str, Any], torrents: list[dict[str, Any]]) -> bool:
    """Must an automatic clean-up remove this download WITHOUT its files? The one rule for every clean-up that may
    delete files: Play's cancel, the race's removals, the keep sweep, Follow's stalled copy, ready-ahead's opening and
    a member's pending removal. Yes when another download or the library shares them (``shares_files``, the library
    on), whoever pressed: a member's own unfinished download still goes with its files.

    Day 28 (docs/SECURITY.md "Day 28: a press over a name already there", "Clean-ups"): qBittorrent 5.1 takes a
    same-named file already in the save folder as the torrent's own. A copy that landed on a library film before the
    press check "owned" the film, and the administrator's clean-ups (each turned the library off for the
    administrator), Follow's and ready-ahead's then deleted it. The administrator's own Downloads delete is theirs to
    choose, and never asks this."""
    return await asyncio.to_thread(shares_files, state, torrent, torrents, library=True,
                                   files=await root_files(state, torrent))


SHARED_FILES = ("These files are also in the library or in another download, so only an administrator can delete "
                "them. Remove the download and keep its files instead.")


# audit: a member's Downloads pause of a copy others hold (``_hide``): ends with the hold
HIDDEN = "hide-pause-download"
# Desk review: day 27's (#191) one hide row, written for a pause and a removal alike, so its intent is unknown. Such a
# copy stays hidden as on day 27, and the sweep never ends it nor carries anything out (a removal must not reappear,
# a pause must not become a removal); it leaves with the member's next add or join, or anyone's new add.
HIDE_LEGACY = "hide-download"
HIDE_REMOVE = "hide-remove-download"  # ... their removal of it: pending, carried out by ``sweep_hidden``
HIDE_DELETE = "hide-delete-download"  # ... their removal with its files: the same
HIDE_ACTIONS = (HIDDEN, HIDE_REMOVE, HIDE_DELETE, HIDE_LEGACY)
HIDE_ENDED = "hide-ended"  # a pending pause whose hold ended: the copy is back on the member's Downloads
HIDE_LOG_KEEP = 30 * 86400.0  # a hide row that hides nothing any more stays in the activity log this long


async def _held_for_others(state: Any, username: str, info_hash: str, raw: dict[str, Any] | None) -> bool:
    """Day 27 round 2 (the lead's decision; docs/SECURITY.md "Day 27: one ownership rule"): a member's Downloads pause
    or removal of their own add that another account added, joined or plays since (``_others_took_part``, the rule
    Back follows) never pauses or removes it: their Play waits on it. The administrator's still act on anything.
    Day 28: only while that hold lasts (``held_until``: HOLD after the others' last part, to the next UTC midnight)."""
    # history=False (desk review): a pause or a hidden removal deletes nothing, so as for Back only a position saved
    # since this account's add counts; an old one would tell A who watched that folder, and skip A's own delete.
    return not is_admin(state, username) and time.time() < await asyncio.to_thread(
        held_until, state, username, raw or {"hash": info_hash})


async def _hide(state: Any, username: str, info_hash: str, raw: dict[str, Any] | None,
                action: str = HIDDEN) -> Response:
    """Instead of the pause or removal: the copy leaves this member's own Downloads (``DownloadsView.hidden``, until
    their next add or join of it, or anyone's new add), the activity log says so (``action``: what they asked, which
    ``sweep_hidden`` carries out when the hold ends), and the answer is the 204 a pause or removal gives."""
    # record_done (desk review): a locked database never turns this 204 into a 500 (the lone pause writes no row)
    await asyncio.to_thread(record_done, state.db, username, action, str((raw or {}).get("name") or info_hash),
                            info_hash.lower())
    invalidate_downloads_view()
    race.let_go(state, username, info_hash.lower())  # as the removal does: their own race no longer has it
    return Response(status_code=204)


@router.post("/{info_hash}/pause", status_code=204, response_class=Response)
async def pause(info_hash: HashPath, state: StateDep, session: CsrfDep) -> Response:
    if not await asyncio.to_thread(may_manage, state, session.username, info_hash):
        raise HTTPException(status.HTTP_403_FORBIDDEN, NOT_YOURS)
    if not is_admin(state, session.username):
        raw = await _find(state, info_hash)
        if await _held_for_others(state, session.username, info_hash, raw):
            return await _hide(state, session.username, info_hash, raw)
    # #399 S1: the person's pause wins over the disk guard's resume; #1064 r1: sent in turn with it (``pausing``)
    async with diskguard.service(state).pausing(info_hash):
        await state.qbit.pause([info_hash])
    await asyncio.to_thread(note_paused, state, [info_hash], True)  # day 38: never the resting sweep's to start
    await asyncio.to_thread(_audit_others, state, session.username, "paused-download", info_hash)
    return Response(status_code=204)


def _audit_others(state: Any, username: str, action: str, info_hash: str, raw: dict[str, Any] | None = None) -> None:
    """Day 27 (PT-94, docs/SECURITY.md "Day 27: PT-92 and PT-94"): the administrator's pause, resume or move to the
    front of a download another account added goes in the activity log, as a removal does (name, then hash). A
    member's own, and anyone's of their own download, don't: that is managing what is yours. Never fails the answer
    (``record_done``): Play resumes and fronts through these routes."""
    if not is_admin(state, username):
        return
    try:  # review: after the action, so a failed read is logged, never the answer's 500
        last = latest_adds(state, info_hash).get(info_hash.lower())
    except sqlite3.Error:
        log.exception("could not read who added a download for the activity log")
        return
    if last and last["username"] and last["username"] != username:
        record_done(state.db, username, action, str((raw or {}).get("name") or info_hash), info_hash.lower())


OPAQUE_PATTERN = r"^r[0-9a-f]{23}$"  # opaque_id()
DownloadPath = Annotated[str, PathParam(pattern=f"{HASH_PATTERN}|{OPAQUE_PATTERN}",
                                        description="40/64 hex-char info-hash, or the opaque id a member was shown")]


NO_RESUME = "There’s no download here you can resume."


@router.post("/{download_id}/resume", status_code=204, response_class=Response)
async def resume(download_id: DownloadPath, state: StateDep, session: CsrfDep) -> Response:
    """Whoever added a download (or the administrator) may resume it. Anyone may resume an unfinished one: Play
    on a title that a paused download is fetching resumes it before the player opens, so the rest arrives while
    it plays. (Requiring an earlier Play join or playback save broke that, because Play resumes first; review of
    the round-2 batch.) Resuming a finished one only shares it again, which stays with whoever added it.

    Takes the info hash or the opaque id (``opaque_id``) that members see for downloads they didn't add, so a
    member's availability answer needs no real hash for Play to resume someone's paused or fetched-ahead copy.

    Absent and not this account's to resume answer the same 404 (round-5 security review: 404 against 403 told a
    member which ids name a download).

    By raw info hash (day 4, PT-9's membership rule): only an account that added or joined it (``took_part``), or the
    administrator; any other hash is the same 404, not even looked up in qBittorrent (204 against 404 said whether a
    given hash was downloading here, and whether it had finished). Play is unaffected: a member's availability answer
    carries the real hash only of downloads that member added or joined (``watch.member_view``), and the opaque id
    otherwise, which stays open to anyone for an unfinished download."""
    raw: dict[str, Any] | None = None
    if re.fullmatch(OPAQUE_PATTERN, download_id):
        raw = next((t for t in await state.qbit.torrents() if opaque_id(str(t.get("hash", ""))) == download_id), None)
        if raw is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, NO_RESUME)
    elif not await asyncio.to_thread(took_part, state, session.username, download_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, NO_RESUME)
    info_hash = str(raw["hash"]).lower() if raw else download_id
    owner = await asyncio.to_thread(may_manage, state, session.username, info_hash)
    if not owner:
        raw = raw or await _find(state, info_hash)
        if raw is None or _finished(raw):
            raise HTTPException(status.HTTP_404_NOT_FOUND, NO_RESUME)
    await restart(state, session.username, info_hash)
    await asyncio.to_thread(_audit_others, state, session.username, "resumed-download", info_hash, raw)
    return Response(status_code=204)


async def restart(state: Any, username: str, info_hash: str) -> None:
    """``resume``'s work, and a player's (``resume_watched``)."""
    from app.readyahead import service

    # A ready-ahead opening becomes an ordinary download only for the account it was fetched for: someone
    # else's Play leaves the owner's opening theirs. Claimed before the resume (day 26), so ready-ahead's pause
    # between the two can't stop a Play that has just started.
    await asyncio.to_thread(service(state).played, info_hash, username)
    await service(state).unthrottle(info_hash)  # day 38: binge-ahead's whole episode at full speed for this Play
    await _restart_claimed(state, info_hash)


async def _restart_claimed(state: Any, info_hash: str) -> None:
    """``restart`` after its claim (``resume_watched`` claims first itself, review m1)."""
    await state.qbit.resume([info_hash])
    await asyncio.to_thread(note_paused, state, [info_hash], False)  # day 38: a person's pause has ended
    # Review B1 of #574: a fresh ask ends Back's keep. Play's own wait never wakes a kept copy (``watch.kept_held``),
    # so only a press, Downloads or a player gets here with one.
    await asyncio.to_thread(note_asked_again, state, info_hash)
    note_resumed(info_hash)
    play_resumed(state, info_hash)  # day 27 P0: an earlier Back no longer pauses it at the next force-on
    await state.qbit.top_priority([info_hash])


async def resume_watched(state: Any, username: str, info_hash: str) -> bool:
    """Day 27 (docs/DOWNLOADS.md "Day 27: every Play resumes"): a player of this account is streaming this paused
    download's file, so it is resumed, whichever press opened the player (Continue watching, the next episode, a link,
    the Android app). Before, only the title page's Play resumed it (``resume``); the others played to the edge and
    said "Still downloading" of a download that was paused. Only a download this account took part in (added, joined,
    its own ready-ahead opening: ``took_part``), as the TV's ``resume`` hash (``library.download_label``): one only
    handed to the account plays on as it is, and is looked at only after that check, so whether someone else's copy is
    paused changes nothing this account's ask does (rule 9). True when it was resumed.

    Review m1: this account's ready-ahead opening is claimed (``played``) whether it is paused or still fetching, as
    ``/resume`` always claimed it: a player streaming an opening ready-ahead is still fetching would otherwise have it
    paused under it at ``_prime``'s next check (native VOD and ``/transcode`` don't ask again)."""
    from app.readyahead import service

    if not await asyncio.to_thread(took_part, state, username, info_hash):
        return False
    await asyncio.to_thread(service(state).played, info_hash, username)
    await service(state).unthrottle(info_hash)  # day 38: a player streaming binge-ahead's whole episode
    raw = await _find(state, info_hash)
    if raw is None or _finished(raw) or str(raw.get("state", "")) not in PAUSED_STATES:
        return False
    await _restart_claimed(state, info_hash)  # claimed above, before the resume (#159's order)
    # Desk (PT-94, docs/SECURITY.md): the administrator's player resuming another account's download is logged, as
    # their /resume press is
    await asyncio.to_thread(_audit_others, state, username, "resumed-download", info_hash, raw)
    return True


CANCEL_WINDOW = 6 * 3600.0  # Play/ready-ahead may cancel only what they started this recently


def cancellable(state: Any, username: str, info_hash: str, torrent: dict[str, Any] | None, *,
                cut: bool = False) -> bool:
    """May an automatic cleanup (Play's race, ready-ahead) delete this download with its files?

    Only when this account itself added it (the latest add of the hash, not a join), recently, and it
    has not finished. Seen in continuity tests: Play "joined" the torrent a library film came from, and its
    race cleanup deleted the owner's file."""
    if _finished(torrent) and not cut:
        return False  # finished: a library file now (an unlisted, just-added download is checked below)
    held = ownership(state, username, info_hash)
    return held.owner == username and held.owner_at > time.time() - CANCEL_WINDOW


async def _cut_down(state: Any, torrent: dict[str, Any] | None) -> bool:
    """Day 27 (docs/GET-AND-PLAY.md "Day 27: Get & play speed", cause 6): a finished season pack that a Get &
    play cut down to its asked episodes (a file at priority 0). It reads 100 % once that episode is in, so Play's cancel
    answered 409 and a losing copy that finished could never be dropped (the measurement team, 2026-11-27)."""
    if not _finished(torrent):
        return False
    try:
        return any(int(f.get("priority", 1) or 0) == 0 for f in await state.qbit.files(str(torrent["hash"])))
    except QbitError:
        return False


def claimed_since(state: Any, info_hash: str, username: str | None, since: float) -> bool:
    """Anyone added or joined this download since ``since`` (wall time), the remover ``username`` too: the opening
    engine's router asks it before a removal made during a hand-over follows the copy into qBittorrent
    (app/engine.py ``EngineRouter.claimed``, TORRENT-ENGINES.md "Round 3").

    Not ``ownership()`` (merge desk review): that asks who holds a copy against its adder (each other account from
    its first row since the latest add, PT-81). This asks whether anyone wanted it after a removal: the remover's own
    new press (a join, which no add pops) and an account that had a row before and a new one after both count."""
    with state.db.connect() as conn:
        return conn.execute("SELECT 1 FROM submissions WHERE lower(info_hash) = ? AND username IS NOT NULL "
                            "AND created_at >= ? LIMIT 1", (info_hash.lower(), since)).fetchone() is not None


def _others_took_part(state: Any, username: str, torrent: dict[str, Any], *, history: bool = True) -> bool:
    """Another account added or joined this download since ``username``'s latest real add of it (``ownership``: a
    copy removed and added again is the re-adder's), or has a playback position on one of its files. ``history``
    False (``keep``, a pause that deletes nothing; desk review of the day 27 P0): only a position saved since that add
    counts, so a Back never tells this account who watched that folder weeks ago."""
    digest = str(torrent.get("hash", "")).lower()
    if ownership(state, username, digest).shared:
        return True
    return _others_watched(state, username, torrent, history=history) > 0


def _others_watched(state: Any, username: str, torrent: dict[str, Any], *, history: bool) -> float:
    """When another account last saved a playback position on one of this download's files (0: never). ``history``
    False: only one saved since ``username``'s latest real add."""
    from app.watch import _relative

    digest = str(torrent.get("hash", "")).lower()
    rel = _relative(str(torrent.get("content_path") or ""), state.settings.qbit_save_path,
                    str(torrent.get("name", ""))).strip("/")
    if not rel or rel == ".":
        return 0.0
    with state.db.connect() as conn:
        row = None if history else conn.execute(
            "SELECT COALESCE(MAX(created_at), 0) FROM submissions WHERE lower(info_hash) = ? AND username = ? "
            "AND kind != 'joined'", (digest, username)).fetchone()
        since = float(row[0] or 0) if row else 0.0
        last = conn.execute(
            "SELECT MAX(p.updated_at) FROM user_playback p JOIN media m ON m.id = p.media_id WHERE p.username != ? "
            "AND m.root_index = 0 AND (m.rel_path = ? OR substr(m.rel_path, 1, ?) = ?) AND p.updated_at >= ?",
            (username, rel, len(rel) + 1, rel + "/", 0.0 if history else since)).fetchone()
    return float(last[0] or 0) if last else 0.0


HOLD = 7 * 86400.0  # the lead (day 28): another account's add, join, wait or watch holds a copy this long
DAY = 86400.0


def held_until(state: Any, username: str, torrent: dict[str, Any]) -> float:
    """Day 28 (docs/SECURITY.md "Day 28: a hold ends"): when another account's hold on ``username``'s copy ends, as wall
    time; 0 when nobody holds it. A hold is the newest add or join since ``username``'s add (``ownership``, a Play press
    joins, so a wait counts from its press) or watch position saved since then, plus HOLD. It ends at the next UTC
    midnight after that. Holds end together, once a day, so the moment one ends says which day, never the hour."""
    last = max(ownership(state, username, str(torrent.get("hash", ""))).others_last,
               _others_watched(state, username, torrent, history=False))
    return 0.0 if last <= 0 else -(-(last + HOLD) // DAY) * DAY


@router.post("/{info_hash}/cancel", status_code=204, response_class=Response)
async def cancel(info_hash: HashPath, state: StateDep, session: CsrfDep) -> Response:
    """Cancel a download this account just started (Play closed early, a slower racing copy). Deletes its
    partial data. Refuses anything else: other people's downloads, joined ones and finished library files."""
    torrents = await state.qbit.torrents()
    raw = next((t for t in torrents if str(t.get("hash", "")).lower() == info_hash.lower()), None)
    cut = await _cut_down(state, raw)
    if not await asyncio.to_thread(cancellable, state, session.username, info_hash, raw, cut=cut):
        raise HTTPException(status.HTTP_409_CONFLICT, "Not a download this account just started")
    # Files it shares with another download or the library stay: the download is removed without them, which still
    # stops it (pentest PT-1). Racing copies of one release can share a folder too. Day 28: the administrator's too.
    files = not (raw and await cleanup_keeps_files(state, raw, torrents))
    if await asyncio.to_thread(_others_took_part, state, session.username, raw or {"hash": info_hash}):
        # Another account added, joined (Play on the same copy) or plays it: nothing is touched, with the same answer
        # (rule 9). A finished episode's files and seeding stay (review m5, SECURITY.md "Day 27: a cut-down pack's
        # cancel"); day 27 P0 (SECURITY.md "Day 27: Back on a shared copy"): an unfinished one goes on downloading
        # for the joiner, whose Play waits on it. Only this account's own race lets it go.
        race.let_go(state, session.username, info_hash.lower(), back=True)
        return Response(status_code=204)
    play_released(state, info_hash)
    async with deleting_files(state, raw, files=bool(raw and files)) as gone:
        await state.qbit.delete([info_hash], delete_files=files)
        unplaced(state, info_hash)  # day 37 round 4: gone, its name free at once
        invalidate_downloads_view()
        race.let_go(state, session.username, info_hash.lower(), back=True)  # day 27: no longer raced (Play closed/gave
        # it up); day 28: Back after a win reaches the winner
        if raw and files:
            await asyncio.to_thread(forget_files, state, raw, gone)
    await asyncio.to_thread(record, state.db, session.username, "cancel-download" if files else "remove-download",
                            str((raw or {}).get("name") or info_hash), info_hash)
    return Response(status_code=204)


@router.delete("/{info_hash}", status_code=204, response_class=Response)
async def delete(
    info_hash: HashPath,
    request: Request,
    state: StateDep,
    session: CsrfDep,
    delete_files: bool = Query(False, description="Also delete downloaded data from disk"),
) -> Response:
    """The account that added a download, or the administrator, may remove it. A finished download's files are
    the shared library's, so only the administrator may delete them, after confirming their password
    (CONTRACTS.md "Step-up re-authentication"); whoever added an unfinished one may delete its partial data,
    as Play's cancel does, unless those files are also the library's or another download's (``shares_files``)."""
    if not await asyncio.to_thread(may_manage, state, session.username, info_hash):
        raise HTTPException(status.HTTP_403_FORBIDDEN, NOT_YOURS)
    if delete_files and is_admin(state, session.username):
        from app.stepup import require_recent_auth

        require_recent_auth(request, state, session)
    torrents = await state.qbit.torrents()
    raw = next((t for t in torrents if str(t.get("hash", "")).lower() == info_hash.lower()), None) or {}
    if delete_files and _finished(raw) and not is_admin(state, session.username):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only an administrator can delete a finished download’s files.")
    if delete_files and raw and not is_admin(state, session.username) and await asyncio.to_thread(
            shares_files, state, raw, torrents, library=True, files=await root_files(state, raw)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, SHARED_FILES)  # pentest PT-1
    if await _held_for_others(state, session.username, info_hash, raw):
        return await _hide(state, session.username, info_hash, raw, HIDE_DELETE if delete_files else HIDE_REMOVE)
    name = str(raw.get("name", ""))
    async with deleting_files(state, raw or None, files=bool(delete_files and raw)) as gone:
        await state.qbit.delete([info_hash], delete_files=delete_files)
        unplaced(state, info_hash)  # day 37 round 4
        invalidate_downloads_view()
        race.let_go(state, session.username, info_hash.lower())  # day 27: removed in Downloads: no longer raced
        from app.readyahead import service

        # Day 26: its ready-ahead row goes with it, or a Get & play re-adding the same release within ready-ahead's
        # 120 s missing-grace was tended (and paused) as the old opening
        await asyncio.to_thread(service(state).played, info_hash)
        if delete_files and raw:
            await asyncio.to_thread(forget_files, state, raw, gone)
    await asyncio.to_thread(record, state.db, session.username,
                            "delete-download" if delete_files else "remove-download", name or info_hash, info_hash)
    log.info("torrent deleted", extra={"info_hash": info_hash, "delete_files": delete_files})
    return Response(status_code=204)


def _hides(db: Any) -> list[dict[str, Any]]:
    """Every member's latest hide of each copy, with what it asked (``action``), and whether it still hides: no add or
    join of theirs since, no newer add by anyone, no HIDE_ENDED since (the rule ``_load_view`` applies)."""
    marks = ",".join("?" * len(HIDE_ACTIONS))
    with db.connect() as conn:
        rows = [dict(r) for r in conn.execute(
            f"SELECT a.id, a.username, lower(a.detail) AS hash, a.action, a.created_at AS at FROM audit a "  # noqa: S608
            f"WHERE a.action IN ({marks}) AND a.detail IS NOT NULL AND a.id = (SELECT MAX(b.id) FROM audit b "
            f"WHERE b.action IN ({marks}) AND b.username = a.username AND lower(b.detail) = lower(a.detail))",
            (*HIDE_ACTIONS, *HIDE_ACTIONS))]
        for r in rows:
            mine, add, ended = conn.execute(
                "SELECT (SELECT MAX(created_at) FROM submissions WHERE lower(info_hash) = ? AND username = ?), "
                "(SELECT MAX(created_at) FROM submissions WHERE lower(info_hash) = ? AND kind != 'joined'), "
                "(SELECT MAX(created_at) FROM audit WHERE action = ? AND username = ? AND lower(detail) = ?)",
                (r["hash"], r["username"], r["hash"], HIDE_ENDED, r["username"], r["hash"])).fetchone()
            r["live"] = r["at"] >= max(float(mine or 0), float(add or 0)) and r["at"] > float(ended or 0)
    return rows


async def sweep_hidden(state: Any, now: float | None = None) -> list[str]:
    """Day 28, the lead's decision (docs/SECURITY.md "Day 28: a hold ends"): carry out what a member asked of a copy
    another account held (``_hide``), once that hold has ended (``held_until``), in ``watch.keep_sweeper``'s rounds.
    A pending removal goes, with its files when the member asked for that, the files are still partial and nothing
    else shares them (the DELETE route's rules; a finished copy's files are the library's and stay). The activity log
    then has the member's own removal row. A pending pause just ends: the copy goes on (it is complete, or finishes),
    back on their Downloads (HIDE_ENDED). Hide rows that hide nothing any more go after HIDE_LOG_KEEP. Returns the
    hashes acted on.

    Every hide is checked the same way each round, and its hold ends at a UTC midnight (``held_until``), so what the
    member can see change says which day the others' last part was at least HOLD before, never who or what else
    (rule 9, presence level)."""
    from app.readyahead import service

    now = time.time() if now is None else now
    hides = await asyncio.to_thread(_hides, state.db)
    if not hides:
        return []
    listed = await state.qbit.torrents()
    by_hash = {str(t.get("hash", "")).lower(): t for t in listed}
    done: list[str] = []
    for h in [h for h in hides if h["live"] and h["hash"] in by_hash]:
        user, digest, raw = h["username"], h["hash"], by_hash[h["hash"]]
        if h["action"] == HIDE_LEGACY:
            continue  # day 27's row: a pause or a removal, unknown; hidden as then (desk review)
        if float(raw.get("added_on") or 0) > float(h["at"]):
            continue  # desk review: a copy added again after the hide (outside Clearstream): not the one asked about
        if (await asyncio.to_thread(ownership, state, user, digest)).owner != user:
            continue  # someone else's add now (a hide ends with it anyway)
        if now < await asyncio.to_thread(held_until, state, user, raw):
            continue  # still held
        name = str(raw.get("name") or digest)
        if h["action"] == HIDDEN:
            await asyncio.to_thread(record_done, state.db, user, HIDE_ENDED, name, digest)
        elif not state.settings.qbit_automation:
            continue  # beta: Clearstream removes nothing on its own
        else:
            files = h["action"] == HIDE_DELETE and not _finished(raw) and not await cleanup_keeps_files(
                state, raw, listed)  # (as asked)
            async with deleting_files(state, raw, files=files) as gone:
                await state.qbit.delete([digest], delete_files=files)
                unplaced(state, digest)  # day 37 round 4: gone, its name free at once
                await asyncio.to_thread(service(state).played, digest)
                if files:
                    await asyncio.to_thread(forget_files, state, raw, gone)
            await asyncio.to_thread(record_done, state.db, user, "delete-download" if files else "remove-download",
                                    name, digest)
            log.info("pending removal carried out", extra={"info_hash": digest, "delete_files": files})
        done.append(digest)
    if done:
        invalidate_downloads_view()
    if listed:  # desk review: an empty list (qBittorrent just restarted) never prunes a live hold's rows
        stale = [h["id"] for h in hides if not (h["live"] and h["hash"] in by_hash and h["hash"] not in done)]
        await asyncio.to_thread(_prune_hides, state.db, now - HIDE_LOG_KEEP, stale)
    return done


def _prune_hides(db: Any, before: float, stale: list[int]) -> None:
    """Drop hide and HIDE_ENDED rows older than ``before``, except each still-live hide's latest row (``sweep_hidden``:
    ``stale`` lists the latest rows that hide nothing any more). Never under the legal hold: the audit rows stay."""
    if legalhold.active():
        return
    marks = ",".join("?" * len(HIDE_ACTIONS))
    latest = f"SELECT MAX(id) FROM audit WHERE action IN ({marks}) GROUP BY username, lower(detail)"  # noqa: S608
    with db.connect() as conn:
        conn.execute(
            f"DELETE FROM audit WHERE action IN ({marks},?) AND created_at < ? AND (id NOT IN ({latest}) "  # noqa: S608
            f"OR id IN ({','.join('?' * len(stale)) or 'NULL'}))", (*HIDE_ACTIONS, HIDE_ENDED, before, *HIDE_ACTIONS,
                                                                   *stale))


# ---------------------------------------------------------------- Play's stuck, queued and closed copies
# docs/PLAY-NOW.md "Stuck, queued and slow copies".

KEEP_SECONDS = 1800.0  # a kept copy paused since (not by the keep: day 29) and idle this long is removed unplayed
KEPT = "kept-download"  # audit action of a kept copy; KEEP_EXPIRED when the sweep removed it unplayed
KEEP_EXPIRED = "expire-download"


@router.post("/{info_hash}/keep", status_code=204, response_class=Response)
async def keep(info_hash: HashPath, state: StateDep, session: CsrfDep) -> Response:
    """Play closed before the picture, on a copy this account just started that already has data: keep it, instead
    of cancelling it with its data (production 2026-11-21: Nightdesk pressed at 13:07, 13:19 and 13:21, each from
    zero). Same rule as ``cancel``: only this account's own recent, unfinished add. Day 27 P0 (SECURITY.md "Day 27:
    Back on a shared copy"): one another account added, joined or plays since is left as it is (rule 9).

    Day 29 owner P0 (GET-AND-PLAY.md "Day 29: leaving the wait keeps downloading"): the copy goes on downloading as an
    ordinary download. Its force start goes (``play_released``), so it waits in qBittorrent's queue like any other.
    Before, it was paused here: the family saw "Downloading", left, came back to "Paused" and took it for broken, and
    ``watch.sweep_kept`` deleted 10 of 17 such copies unplayed. That sweep now only meets a kept copy someone paused
    since. Pressing Play again finds it (``kept``) and waits on it as its own.

    #1285 r1 (the desk's blocker 2a): a repeat press of this copy answered while this keep ran is the person's newer
    wait: its race is not let go (``race.let_go``'s ``since``)."""
    since = race.clock()
    raw = await _find(state, info_hash)
    if raw is None or not await asyncio.to_thread(cancellable, state, session.username, info_hash, raw):
        # Day 28: the press's own copy may be gone because its race removed it as a loser; Back still reaches the
        # race's winner (``race.let_go``: only this account's own race of this press)
        race.let_go(state, session.username, info_hash.lower(), back=True, since=since)
        raise HTTPException(status.HTTP_409_CONFLICT, "Not a download this account just started")
    if not await asyncio.to_thread(_others_took_part, state, session.username, raw, history=False):
        play_released(state, info_hash)  # its force start goes (``sweep_forced``); another's wait keeps theirs
    invalidate_downloads_view()
    # Day 27: Play closed: its race's copies go
    race.let_go(state, session.username, info_hash.lower(), back=True, since=since)
    await asyncio.to_thread(record, state.db, session.username, KEPT, str(raw.get("name") or info_hash),
                            info_hash.lower())
    return Response(status_code=204)


NO_FRONT = "There’s no download here waiting to start."
FRONT_PER_MINUTE = 3  # a member's moves of someone else's queued download (PT-12); Play makes one per copy it waits on


def front_limiter(state: Any) -> RateLimiter:
    """``front``'s own bucket, apart from the shared sign-in and request limiter (as ``lookup_limiter``)."""
    limiter: RateLimiter | None = getattr(state, "_front_limiter", None)
    if limiter is None:
        limiter = state._front_limiter = RateLimiter(max_keys=1024)
    return limiter


def took_part(state: Any, username: str, info_hash: str) -> bool:
    """This account added or joined the download (any ``submissions`` row of its own), or is the administrator."""
    if is_admin(state, username):
        return True
    with state.db.connect() as conn:
        return conn.execute("SELECT 1 FROM submissions WHERE username = ? AND lower(info_hash) = ? LIMIT 1",
                            (username, info_hash.lower())).fetchone() is not None


@router.post("/{download_id}/front", status_code=204, response_class=Response)
async def front(download_id: DownloadPath, state: StateDep, session: CsrfDep) -> Response:
    """Play is waiting on this unfinished download, which sits in qBittorrent's queue: move it to the front, as
    Play's add already does for a download it joins (``add_from_result``). Before, Play on a queued download
    (someone's, or a chooser Download) waited behind the 3 active ones with nothing done. Nothing else about the
    download changes. Takes the info hash or the opaque id members see (``resume``).

    By info hash: only an account that added or joined it (Play's add of someone's download is recorded as a join),
    or the administrator. Anything else answers the same 404 as no download at all (pentest PT-9: any member could
    front anyone's download, and 204 against 404 said whether a given info hash was downloading here).

    By opaque id: Play on a title someone else's queued download covers waits on it without joining it, and sends the
    opaque id its answer gave (day-2 review: requiring a join there left Play at "Waiting to start", day 1's rescue
    undone). A member may do that only for a download their own Play is waiting on (``watch.play_waiting``: a Play
    ask for the title listed it within the last 30 s), only while qBittorrent has it queued, and at most
    FRONT_PER_MINUTE times a minute (pentest PT-12: any member could promote any household download whose title they
    could name, again and again, pushing a healthy one out of the 3 active slots). Anything else is the same 404, so
    a finished, active or unknown download reads alike. The administrator may front any download."""
    raw: dict[str, Any] | None = None
    if re.fullmatch(OPAQUE_PATTERN, download_id):
        raw = next((t for t in await state.qbit.torrents() if opaque_id(str(t.get("hash", ""))) == download_id), None)
        if raw is not None and not is_admin(state, session.username):
            if not play_waiting(state, session.username, download_id) or STAGES.get(str(raw.get("state"))) != "queued":
                raise HTTPException(status.HTTP_404_NOT_FOUND, NO_FRONT)
            allowed, retry = front_limiter(state).hit(f"front:{session.username}", FRONT_PER_MINUTE)
            if not allowed:
                raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many queue moves. Try again in a minute.",
                                    headers={"Retry-After": str(retry)})
    elif await asyncio.to_thread(took_part, state, session.username, download_id):
        raw = await _find(state, download_id)  # a hash not this account's is not even looked up
    if raw is None or _finished(raw):
        raise HTTPException(status.HTTP_404_NOT_FOUND, NO_FRONT)
    await state.qbit.top_priority([str(raw["hash"]).lower()])
    await asyncio.to_thread(_audit_others, state, session.username, "moved-up-download", str(raw["hash"]), raw)
    return Response(status_code=204)
