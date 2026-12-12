"""Resume positions for files in the indexed local library."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
import time
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator

from app import display, ratings, saves, transcode
from app.deps import CsrfDep, SessionDep, StateDep
from app.qbit import QbitError
from app.routers.auth import DISK_BUSY, DISK_BUSY_RETRY_SECONDS
from app.routers.library import cached_titles, file_identity
from app.routers.media import (
    NEXT_WAIT_SECONDS,
    MediaItem,
    MemberMedia,
    _catalog_title,
    _item,
    _next_episode,
    media_access,
)
from app.security import MEMBER_VIEW
from app.security import _busy as busy_error

router = APIRouter(prefix="/api/playback", tags=["playback"])
log = logging.getLogger(__name__)

# A resume point matters: its write waits out a stalled disk this long for the write lock rather than fail at the
# pool's default 5 s. Past it (the root SSD stalls up to 29 s) the save answers 503, as a sign-in does (day 7), and
# every app keeps the point and sends it again (docs/PERFORMANCE.md "Day 10: a resume save during a disk stall").
SAVE_WAIT_MS = 20_000


class PlaybackPosition(BaseModel):
    position: float = Field(ge=0, le=10_000_000, allow_inf_nan=False)
    duration: float = Field(gt=0, le=10_000_000, allow_inf_nan=False)
    observed_at: float | None = Field(default=None, gt=0, le=10_000_000_000, allow_inf_nan=False)

    @model_validator(mode="after")
    def valid_position(self) -> PlaybackPosition:
        if self.position > self.duration + 5:
            raise ValueError("Position cannot exceed duration")
        return self


class TrackAudio(BaseModel):
    language: str = Field(default="", max_length=16, pattern=r"^(?:[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*)?$")
    title: str = Field(default="", max_length=200)  # round 3: a long track title was a swallowed 422
    commentary: bool = False


class TrackSubtitle(BaseModel):
    """Round 3 (the desk's MAJOR): the track itself, so "English Full" never comes back as "English Signs & Songs"."""

    id: str = Field(max_length=16, pattern=r"^[A-Za-z0-9_-]{1,16}$")
    language: str = Field(default="", max_length=16, pattern=r"^(?:[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*)?$")
    forced: bool = False
    # Day 30 (owner: "opensub isn't syncing properly"): the viewer's Earlier/Later nudge for this file, seconds the
    # lines are shown ahead of the film (negative: later), in 0.5 s steps
    shift: float = Field(default=0.0, ge=-30.0, le=30.0, multiple_of=0.5)


class TrackChoice(BaseModel):
    """Day 28 round 2: what the viewer picked in this file, either or both (``subtitle``: the track, or "off"). Kept
    apart from the resume point's journaled save, as one small write per pick."""

    audio: TrackAudio | None = None
    subtitle: TrackSubtitle | Literal["off"] | None = None


# Seconds watched before a title is listed in Continue watching, on Home and in the Library alike. Shorter
# plays (a mis-tap, a peek at the opening) keep their resume point but stay out of the row (seen in user-flow
# tests: a 10 s accidental play was listed; the Library used 5 s until 2026-11-17 and disagreed with Home).
CONTINUE_AFTER = 120
# Day 10 (U10-4, docs/EPISODES.md "Day 10: resuming a show"): a file under 20 minutes counts from this share of its
# runtime instead. A 3-minute episode watched to 0:43 (24 %) was a "peek", so neither Continue watching nor the show's
# Play knew where the viewer was. From 20 minutes up nothing changes (10 % is 120 s or more). Clients use the same
# rule: app.js isResumable, the TV's core.js showTarget.
CONTINUE_SHARE = 0.10
# Past this share of the runtime a title counts as finished (the end credits), not in progress. Day 14 follow-up
# (docs/STREAMING.md "Day 14 follow-up: server", item 1): not while its file is still downloading (``_downloading``).
FINISHED_AT = 0.95
# Day 30: a point on the Continue watching line, saved longer ago than this, is never replaced by one short of the line
# (a short play from 0:00 lost a 3:45 place; ``save``). A playing screen saves every 5-15 s, so a newer point is the
# same viewing seeking back, which replaces it as ever.
SEEK_BACK = 60.0
# Day 30 round 2 (the review: the title page's Start over, on every app, plays from 0:00 without saving first, so the
# hand-off said 40:00 for two minutes): a run of refused saves that plays on this far from its first is a start over,
# and its save is the new point. A run goes on while each save is later and at most RUN_SLACK past the time between
# them (playing, or paused), within RUN_KEEP; anything else starts a new run there.
START_OVER_RUN = 30.0
RUN_SLACK = 5.0
RUN_KEEP = 900.0
RUNS_MAX = 1024
_RUNS_LOCK = threading.Lock()
# Day 17 (U17-5; docs/EPISODES.md "Day 17: finished at the credits"): an episode also counts as finished where the
# player's Up next card appears (app.js ``upNextFrom``, the same numbers): at its closing credits (``credits.cached``,
# never a new detection) when they start CREDITS_MIN_LEFT to CREDITS_MAX_LEFT seconds before the end, else in its last
# UP_NEXT_SECONDS; episodes over UP_NEXT_MIN_RUNTIME only. ``_finish_point`` moves such a save to the FINISHED_AT line,
# so every reader of the 95 % rule (this module, the Library, the web, TV and phone apps) agrees without a change.
UP_NEXT_SECONDS = 20.0
UP_NEXT_MIN_RUNTIME = 120.0
CREDITS_MIN_LEFT = 10.0
CREDITS_MAX_LEFT = 600.0
# Day-17 review: and never before this share of the runtime. A 25-minute episode with a long black run at 15:00 (600 s
# before the end, within CREDITS_MAX_LEFT) was "finished" at 60 % and its point rewritten to 95 %: the real one lost.
FINISH_FLOOR = 0.85
# Day 16 (owner P0; docs/EPISODES.md "Day 16: the next episode in Continue watching"): a show whose episode watched last
# was watched to the end is listed with its next episode, for finishes within NEXT_UP_SECONDS, the newest
# NEXT_UP_SHOWS shows. The lookups (``media._next_episode``, as ``/display``'s ``next_status``) get NEXT_WAIT_SECONDS
# together; past it the list is answered without those cards, as before day 16. A read still running for the account
# answers ``GET /api/playback`` and ``/next-up`` both (the web asks both at once); a finished one is never reused there
# (the Library may, for WATCHING_REUSE_SECONDS), so a download finishing or a save shows at the next read
# (tests/test_d14_followup_server.py).
NEXT_UP_SECONDS = 60 * 86400.0
NEXT_UP_SHOWS = 12
WATCHING_REUSE_SECONDS = 8.0  # day-17 review: the Library's reuse of a finished read (``_watching``'s ``reuse``)


def _continue_line(duration: float) -> float:
    """Seconds watched before a point is listed in Continue watching (CONTINUE_AFTER, CONTINUE_SHARE)."""
    return min(CONTINUE_AFTER, duration * CONTINUE_SHARE)


def continuing_at(position: Any, duration: Any) -> bool:
    """Whether a resume point belongs in Continue watching."""
    return bool(duration and _continue_line(duration) <= (position or 0) < duration * FINISHED_AT)


def _kept_point(state: Any, conn: Any, username: str, media_id: int) -> tuple[float, float, float] | None:
    """(position, duration, updated_at) of this account's point in the file as ``GET /api/playback/{id}`` reads it
    back: one not written yet (``saves``), else the stored one; None without one."""
    row = conn.execute("SELECT position, duration, updated_at FROM user_playback WHERE username=? AND media_id=?",
                       (username, media_id)).fetchone()
    waiting = _saves(state).pending((username, media_id))
    if waiting is not None and (row is None or waiting.updated_at >= float(row[2])):  # GET's rule
        return waiting.position, waiting.duration, waiting.updated_at
    return (float(row[0]), float(row[1]), float(row[2])) if row else None


def _started_over(state: Any, username: str, media_id: int, position: float, at: float) -> bool:
    """Whether this refused save (``position`` seen at ``at``) ends a run that played START_OVER_RUN from its first
    refused save: a start over, whose save is then written. Kept per account and file (``state._short_runs``)."""
    with _RUNS_LOCK:
        runs: dict[tuple[str, int], tuple[float, float, float]] | None = getattr(state, "_short_runs", None)
        if runs is None:
            runs = state._short_runs = {}
        key = (username, media_id)
        run = runs.get(key)
        if run is None or not (run[2] <= at <= run[2] + RUN_KEEP and run[1] <= position <= run[1] + at - run[2]
                               + RUN_SLACK):
            if len(runs) >= RUNS_MAX:
                runs.clear()
            runs[key] = (position, position, at)
            return False
        if position - run[0] >= START_OVER_RUN:
            del runs[key]
            return True
        runs[key] = (run[0], position, at)
        return False


def _finish_point(state: Any, media_id: int, position: float, duration: float) -> float:
    """The point a save stores: ``position``, or just past the FINISHED_AT line when an episode was left where the
    player offers the next one (its credits, else its last UP_NEXT_SECONDS). The owner's flow (U17-5): S2 E3 closed in
    the Up next card at 170.7 of 180.1 s (94.8 %) stayed "Resume S2 E3 · 1 min left" instead of "Next: S2 E4". The
    moved point is still inside the credits. Looked up only for a save in an episode's last CREDITS_MAX_LEFT short of
    95 % (a stat of the file and one cache read); anything unknown keeps the point as sent (the 95 % rule alone)."""
    line = duration * FINISHED_AT
    if (position >= line or duration <= UP_NEXT_MIN_RUNTIME or duration - position > CREDITS_MAX_LEFT
            or position < duration * FINISH_FLOOR):
        return position
    from app import credits
    from app.routers.media import _resolve

    try:
        path, row = _resolve(state, media_id)
        if row["kind"] != "video" or file_identity(row)[0] != "series":
            return position
        _known, start = credits.cached(state.db, path, (int(row["size"]), float(row["mtime"])))
    except Exception as exc:  # noqa: BLE001 - a missing file or a busy cache: the point as sent
        log.info("credits unknown for a save near the end", extra={"media_id": media_id, "error": repr(exc)[:200]})
        return position
    usable = start is not None and start <= duration - CREDITS_MIN_LEFT and duration - start <= CREDITS_MAX_LEFT
    offered = start if usable else duration - UP_NEXT_SECONDS
    return min(duration, line + 0.01) if position >= offered else position


class ContinueItem(BaseModel):
    media: MediaItem
    position: float
    duration: float
    display: dict[str, Any] | None = None  # catalog title/episode and artwork (app.display)
    # Day 12 (docs/STREAMING.md "Day 12: server"): when the point was seen, in the server's clock (the save's
    # ``observed_at``, else its arrival): ``GET /api/playback/ID``'s ``updated_at``. An app compares it with its own
    # unsent or prefetched point of the file, so the card can't go back past a newer one. Additive.
    played_at: float = 0.0
    # Day 16: a show's next episode after the one watched last was watched to the end: position 0 (or the file's own
    # point, while it is in progress), ``played_at`` the finish. ``{season, episode, episode_title, state, progress,
    # released, words, status_words}``: ``/display``'s ``next_status`` and what to say ("Next: S2 E4 · Title";
    # "Still downloading: 40% so far"). None on every other card. Additive: an older app shows a playable 0:00 card.
    up_next: dict[str, Any] | None = None
    # Day 20 (docs/EPISODES.md "Day 20: Pick up here"): the screen that saved the point, for the asking sign-in:
    # ``{screen, here, ago}``: the screen in the family's words ("iPhone", "Samsung TV"; "" when the sign-in's name
    # says no more than "a browser"), whether it is the asking sign-in itself, and the seconds since the point was
    # saved, when this answer was made. None for a point saved before day 20 and for a next-episode card (nothing of
    # it was played). Additive: the web's Home and the TV's Continue row offer the pick-up from it; others ignore it.
    saved_from: dict[str, Any] | None = None


# Day 20: a sign-in's name ("Clearstream app on iPhone", "Chrome on Windows", "Clearstream TV (tizen)"; security.py
# client_name, the TV app's device sign-in) as the screen the family knows, first match wins. Approximate by nature (a
# Windows tablet is a "Windows PC"), so only what the name says: an Android sign-in is a "device", not a phone.
SCREENS = (("Android TV", "Android TV"), ("iPhone", "iPhone"), ("iPad", "iPad"), ("(tizen)", "Samsung TV"),
           ("(webos)", "LG TV"), ("Clearstream TV", "TV"), ("Android", "Android device"), ("Windows", "Windows PC"),
           ("Mac", "Mac"), ("ChromeOS", "Chromebook"), ("Linux", "Linux computer"))


def screen_name(saved_from: str | None) -> str:
    """The screen a sign-in's name stands for ("iPhone"), or "" when it doesn't say (the apps: "another screen")."""
    if saved_from == "device":  # a device sign-in without a name
        return "TV"
    return next((name for marker, name in SCREENS if marker in (saved_from or "")), "")


def _saved(row: Any) -> dict[str, Any] | None:
    """A point's saving sign-in as read (``_watching`` shares it between sign-ins): ``continuing`` answers each.
    ``name``: that sign-in's own name, compared with the asking one's there; it never leaves the server."""
    if row["saved_by"] is None and row["saved_from"] is None:
        return None
    return {"by": row["saved_by"], "screen": screen_name(row["saved_from"]), "name": row["saved_from"]}


class NextUp(BaseModel):
    """Day 16: a show's next episode that no library file plays for this account yet (``GET /api/playback/next-up``):
    ``state`` "missing" (aired, not on the NAS), "upcoming" (``released``), "unknown" (no air date) or "downloading"
    (another account's copy, or no file indexed yet). ``title``: the catalog title (the web opens its page, whose Play
    gets it); ``after_media_id``: the episode watched to the end, which Hide hides."""

    title: dict[str, Any]
    show: str
    season: int
    episode: int
    episode_title: str = ""
    state: str
    progress: float | None = None
    released: str = ""
    words: str
    status_words: str = ""
    after_media_id: int
    played_at: float
    display: dict[str, Any] | None = None


def _next_words(status: dict[str, Any], episode_title: str) -> tuple[str, str]:
    """("Next: S2 E4 · Title", what ``status`` says about where it is: "" when it is on the NAS). Never more than the
    server knows: a download names its progress, an episode not aired yet its air date."""
    label = display.episode_short(int(status["season"]), int(status["episode"]))
    words = f"Next: {label}" + (f" · {episode_title}" if episode_title else "")
    kind, progress, released = status.get("state"), status.get("progress"), str(status.get("released") or "")
    if kind == "downloading":
        said = f"Still downloading: {int(progress * 100)}% so far" if isinstance(progress, int | float) else (
            "Downloading")
    elif kind == "missing":
        said = "Not in your library yet"
    elif kind == "upcoming":
        try:
            day = date.fromisoformat(released[:10])
            said = f"Airs {day:%b} {day.day}, {day.year}"
        except ValueError:
            said = "Not aired yet"
    elif kind == "unknown":
        said = "Air date unknown"
    else:
        said = ""
    return words, said


def _episode_title(status: dict[str, Any], named: dict[str, Any] | None) -> str:
    """The next episode's own name: the catalog's, else its file's (``describe``), never a bare "Episode 4"."""
    name = str(status.get("title") or "") or display.episode_name(str((named or {}).get("subtitle") or ""))
    return "" if name.lower().startswith("episode") else name


def _torrents_once(state: Any) -> Callable[[], Awaitable[list[dict[str, Any]] | None]]:
    """Day-16 review: qBittorrent's list, asked once per Continue watching read (``_downloading`` and every show of
    ``_next_cards`` share it; was one ask each, up to 13 per read), with the PT-13 check's wait. None without an
    answer."""
    from app.routers.media import QBIT_WAIT_SECONDS

    asked: list[asyncio.Future[Any]] = []

    async def ask() -> list[dict[str, Any]] | None:
        try:
            return await asyncio.wait_for(state.qbit.torrents(), QBIT_WAIT_SECONDS)
        except (QbitError, asyncio.TimeoutError):  # TimeoutError on 3.11+, distinct on the 3.10 test host
            return None

    async def torrents() -> list[dict[str, Any]] | None:
        if not asked:
            asked.append(asyncio.ensure_future(ask()))
        return await asyncio.shield(asked[0])  # a waiter that gives up doesn't cancel it for the others

    return torrents


async def _downloading(state: Any, rows: list[Any],
                       torrents_of: Callable[[], Awaitable[list[dict[str, Any]] | None]]) -> set[int]:
    """Day 14 follow-up (docs/STREAMING.md "Day 14 follow-up: server", item 1; Android D14-2): the media ids among
    these rows whose library file is still downloading (``watch.unfinished_local``; an episode complete in a pack that
    fetches another is finished, as in the Library). A point past FINISHED_AT in such a file is not the end credits:
    the player stopped at the download's edge (a 270 s film stopped at 261.2 s, 96.7 %, while the rest came), so it
    stays in Continue watching. Was dropped there, and the downloading title's page then had no Play.

    qBittorrent is asked only for library rows (root 0) not known finished lately (``media._known_finished``, the
    PT-13 check's 5-minute memory, filled here too), with the PT-13 check's wait. Without an answer nothing is known to
    be downloading, and the 95 % rule holds as before."""
    from app.routers.media import _finished_seen, _known_finished
    from app.watch import finished_files, unfinished_local

    found = {int(r["id"]): dict(r) for r in rows if r["root_index"] == 0}
    unsure = [r for r in found.values() if not _known_finished(state, r)]
    if not unsure:
        return set()
    torrents = await torrents_of()
    if torrents is None:
        return set()
    save_root = state.settings.qbit_save_path
    held = []
    for r in unsure:
        if unfinished_local(r, torrents, save_root):
            held.append(r)
        else:
            _finished_seen(state, r)
    done = await finished_files(state, torrents, {str(r["rel_path"]) for r in held}) if held else set()
    return {int(r["id"]) for r in held if r["rel_path"] not in done}


@router.get("", response_model=list[ContinueItem])
async def continuing(state: StateDep, session: SessionDep) -> list[ContinueItem]:
    items = (await _watching(state, session.username))[0]
    return await _for_signin(state, session, items)


async def _for_signin(state: Any, session: Any, items: list[ContinueItem]) -> list[ContinueItem]:
    """Day 20 (docs/EPISODES.md "Day 20: Pick up here"): each card's ``saved_from`` as the asking sign-in sees it
    (``here``: it saved the point itself) and how long ago, now. Copies: the read is shared with other sign-ins of the
    account. One read of the asking sign-in's id, only when a card has a saving sign-in; a busy database or a sign-in
    not found answers ``here`` true (no pick-up offered: never one that isn't true).

    Day 20 review: a sign-in is not a screen. Signing out and in again on the same laptop, or "Add a person" as
    oneself on the TV, is a new sign-in of the same screen, so a point saved by a sign-in with the asking one's own
    name ("Chrome on Windows") is ``here`` too. Two screens with one name (two Windows laptops in Chrome) then offer
    each other nothing: a missed pick-up, never a false one."""
    if not any(i.saved_from for i in items):
        return items

    def mine() -> tuple[int, str | None] | None:
        with state.db.connect() as conn:
            row = conn.execute("SELECT rowid, COALESCE(client, kind) FROM sessions WHERE token_hash=?",
                               (session.digest,)).fetchone()
        return (int(row[0]), row[1]) if row else None

    try:
        me = await asyncio.to_thread(mine) if session.digest else None
    except Exception as exc:  # noqa: BLE001 - a busy database costs only the pick-up
        log.info("the asking sign-in couldn't be read for Continue watching", extra={"error": repr(exc)[:200]})
        me = None

    def here(saved: dict[str, Any]) -> bool:
        return me is None or saved["by"] == me[0] or (me[1] is not None and saved.get("name") == me[1])

    now = time.time()
    return [i.model_copy(update={"saved_from": {
        "screen": i.saved_from["screen"], "here": here(i.saved_from),
        "ago": round(max(0.0, now - i.played_at), 1)}}) if i.saved_from else i for i in items]


@router.get("/next-up", response_model=list[NextUp])
async def next_up(state: StateDep, session: SessionDep) -> list[NextUp]:
    """Day 16 (docs/EPISODES.md "Day 16: the next episode in Continue watching"): the shows whose next episode, after
    the one watched last was watched to the end, isn't a file this account plays yet (``NextUp``), newest finish first.
    ``GET /api/playback`` lists the ones it plays. A separate read because that answer is a list every installed app
    parses as cards with a ``media``."""
    return (await _watching(state, session.username))[1]


async def next_episode_points(state: Any, username: str) -> dict[int, dict[str, Any]]:
    """Day 17 (docs/EPISODES.md "Day 17: the Library's resume names the next episode"): Continue watching's next-episode
    cards (``up_next``) by the next file's id, as ``{position, duration, up_next}``. The Library's ``resume``
    (``library.resume_target``) takes them, so it names the episode Home does by the same rules (Hide, NEXT_UP_SECONDS,
    NEXT_UP_SHOWS, a download's edge, PT-13). One lookup for both: a read still running for the account is shared
    (``_watching``), and the web asks the Library and Continue watching at once."""
    items, _upcoming = await _watching(state, username, reuse=WATCHING_REUSE_SECONDS)
    return {int(i.media.id): {"position": i.position, "duration": i.duration, "up_next": i.up_next,
                              "played_at": i.played_at} for i in items if i.up_next}


def watching_known(state: Any, username: str) -> list[ContinueItem] | None:
    """Day 30 round 2: the account's last Continue watching answer (``_watching_last``, this view) while nothing has
    changed it since (no save, hide or restore: ``_forget``), at once; else None."""
    got = (getattr(state, "_watching_last", None) or {}).get((username, MEMBER_VIEW.get() == username))
    gen = (getattr(state, "_watching_gen", None) or {}).get(username, 0)
    return got[2][0] if got is not None and got[0] == gen else None  # type: ignore[no-any-return]


def _forget(state: Any, username: str) -> None:
    """A save, hide or restore of this account: its next read of Continue watching is answered afresh."""
    gens: dict[str, int] | None = getattr(state, "_watching_gen", None)
    if gens is None:
        gens = state._watching_gen = {}
    gens[username] = gens.get(username, 0) + 1


async def _watching(state: Any, username: str, reuse: float = 0.0) -> tuple[list[ContinueItem], list[NextUp]]:
    """(``continuing``, ``next_up``). A read still running on this event loop for the account is shared, unless it
    started before the account's last save, hide or restore (``_forget``).

    Day-17 review: ``reuse`` (the Library's ``next_episode_points`` only): a read that finished within that many
    seconds, since the account's last save, hide or restore, answers too. The Library waited up to
    ``LIBRARY_NEXT_WAIT_SECONDS`` for a whole rebuild on every read after a finish. ``GET /api/playback`` and
    ``/next-up`` are always answered afresh (a download finishing shows at the next read, as before)."""
    kept: dict[tuple[str, bool], tuple[int, asyncio.Task[Any]]] | None = getattr(state, "_watching_kept", None)
    if kept is None:
        kept = state._watching_kept = {}
    last: dict[tuple[str, bool], tuple[int, float, Any]] | None = getattr(state, "_watching_last", None)
    if last is None:
        last = state._watching_last = {}
    # Day 22, PT-76: shared per account and view: the administrator's TV (a member's view) never gets the phone's read
    slot = (username, MEMBER_VIEW.get() == username)
    gen = (getattr(state, "_watching_gen", None) or {}).get(username, 0)
    entry = kept.get(slot)
    loop = asyncio.get_running_loop()
    if entry is not None and entry[0] == gen and entry[1].get_loop() is loop and not entry[1].done():
        return await asyncio.shield(entry[1])
    if reuse and (got := last.get(slot)) is not None and got[0] == gen and time.monotonic() - got[1] < reuse:
        return got[2]  # type: ignore[no-any-return]
    task = loop.create_task(_continue_watching(state, username))
    kept[slot] = (gen, task)

    def done(task: asyncio.Task[Any]) -> None:
        if kept.get(slot, (0, None))[1] is task:
            kept.pop(slot, None)
        if not task.cancelled() and task.exception() is None:
            if len(last) >= 256:
                last.clear()
            last[slot] = (gen, time.monotonic(), task.result())

    task.add_done_callback(done)
    return await asyncio.shield(task)


async def _continue_watching(state: Any, username: str) -> tuple[list[ContinueItem], list[NextUp]]:
    """``_read_watching`` within the person's ratings level (day 36, docs/PARENTAL.md): a card whose title is above it,
    or unrated, is not offered: neither Continue watching, a next episode, nor the Library's resume names it."""
    items, upcoming = await _read_watching(state, username)
    if not ratings.restricted(state, username):
        return items, upcoming
    keep = ratings.keeper(state, username)
    kept = [i for i in items if keep((i.display or {}).get("title_id"))]
    coming = [n for n in upcoming if keep(n.title.get("id"))]
    ratings.counted("continue", len(items) - len(kept) + len(upcoming) - len(coming))
    return kept, coming


async def _read_watching(state: Any, username: str) -> tuple[list[ContinueItem], list[NextUp]]:
    columns = ("SELECT media.*, playback.position, playback.duration, playback.hidden, playback.provisional, "
               "playback.updated_at AS played_at, playback.saved_by, playback.saved_from ")
    since = time.time() - NEXT_UP_SECONDS

    def load() -> tuple[list[Any], list[Any], list[Any]]:
        with state.db.connect() as conn:
            rows = conn.execute(
                columns + "FROM user_playback playback JOIN media ON media.id=playback.media_id WHERE "
                "playback.username=? AND hidden=0 AND position >= MIN(?, duration * ?) AND position < duration * ? "
                "ORDER BY updated_at DESC LIMIT 50",
                (username, CONTINUE_AFTER, CONTINUE_SHARE, FINISHED_AT),
            ).fetchall()
            # Day 14 follow-up: points past FINISHED_AT and short of the end in a library file, listed only while
            # their file is still downloading (``_downloading``).
            edge = conn.execute(
                columns + "FROM user_playback playback JOIN media ON media.id=playback.media_id WHERE "
                "playback.username=? AND hidden=0 AND media.root_index=0 AND position >= duration * ? "
                "AND position < duration ORDER BY updated_at DESC LIMIT 50",
                (username, FINISHED_AT),
            ).fetchall()
            # Episodes watched to the end since the oldest of those (a later finished episode moves a show on), and
            # day 16, within NEXT_UP_SECONDS (the show's next episode is listed). Was asked only when one of those
            # existed, so after the last episode watched was finished nothing said where the viewer was.
            done = conn.execute(
                columns + "FROM user_playback playback JOIN media ON media.id=playback.media_id WHERE "
                "playback.username=? AND duration > 0 AND position >= duration * ? AND updated_at >= ? "
                "ORDER BY updated_at DESC LIMIT 500",
                (username, FINISHED_AT, min([r["played_at"] for r in (rows[-1:] + edge[-1:])] + [since])),
            ).fetchall()
        return rows, edge, done

    rows, edge, ended = await asyncio.to_thread(load)
    torrents_of = _torrents_once(state)

    async def downloading() -> set[int]:
        return await _downloading(state, edge + ended, torrents_of) if edge or ended else set()

    async def unreachable() -> set[int]:
        """Day 17 (PT-57 follow-up, docs/SECURITY.md "PT-57"): a point first saved while qBittorrent stalled
        (``provisional``) opens nothing, so it lists only while its file is open to this member by the PT-13 check
        (``media._hidden_from``). Was listed with its release path while ``/api/media/{id}`` answered 404. Asked only
        for those points (rare; the others list as ever, no qBittorrent call each), together with ``_downloading``
        (one qBittorrent read, ``QbitClient._read`` shares it). Without an answer, one on a file not known finished
        stays out. The administrator may play every file.

        Day-17 review: without an answer, one on a file qBittorrent cleared as finished lately (``_hidden_from`` reads
        ``media._finished_kept``) or inside this member's own download (``media._own_download``) lists, as it opens.
        Were dropped for the whole stall once the 5-minute memory lapsed: the hand-off card missing on the second
        screen."""
        from app.routers.media import _hidden_from, _known_finished, _own_download

        unsure = {int(r["id"]): r for r in rows + edge + ended if r["provisional"]}
        if not unsure or state.auth.is_admin(username):
            return set()
        try:
            own = await asyncio.to_thread(_own_download, state, username, [dict(r) for r in unsure.values()])
        except Exception as exc:  # noqa: BLE001 - a busy database: none known as theirs (fail closed)
            log.info("own downloads unreadable for Continue watching", extra={"error": repr(exc)[:200]})
            own = set()
        # Day 18: the read's one list (``_downloading`` shares it), not one ask per point; none when every point is on
        # a file ``_hidden_from`` answers without qBittorrent (so a stall's wait isn't added for them; ``...``: it asks
        # itself, as before, should one lapse meanwhile)
        asks = any(r["root_index"] == 0 and not _known_finished(state, dict(r)) for r in unsure.values())
        listed = await torrents_of() if asks else ...

        async def hidden(media_id: int, row: Any) -> bool:
            stalled: list[int] = []
            if await _hidden_from(state, username, media_id, dict(row), unsure=stalled, torrents=listed):
                return True
            return bool(stalled) and media_id not in own

        gone = await asyncio.gather(*(hidden(i, r) for i, r in unsure.items()))
        return {i for i, out in zip(unsure, gone, strict=True) if out}

    # Day-10 review: grouped by show (``file_identity``'s name and year, newest first), so one episode per show is
    # described below, not each of up to 500 (a catalog lookup each after a restart or display.CACHE_SECONDS).
    def by_show(got: list[Any]) -> list[list[Any]]:
        shows: dict[tuple[str, str], list[Any]] = {}
        for r in got:
            kind, name, year = file_identity(dict(r))
            if kind == "series":
                shows.setdefault((name, year), []).append(r)
        return list(shows.values())

    done = by_show(ended)
    # The shared rows only: describe keeps each file's name for every viewer (PT-88b).
    cached = await asyncio.to_thread(cached_titles, state)
    limit = asyncio.Semaphore(4)

    async def named(row: Any) -> dict[str, Any]:
        async with limit:
            return await display.describe(state, row, cached)

    async def warm() -> None:
        """Day 22 (docs/FRONTEND-PERFORMANCE.md "Day 22: speed budgets", item 3): the describes every read makes
        (each listed point, each show's newest finish) start while qBittorrent answers, not after it. Since day 16 a
        read waited for both in turn: ~13 ms of qBittorrent, then the catalog names (``display.CACHE_SECONDS``, so
        cold on most of the family's reads): ``GET /api/playback`` 9 -> 26-37 ms. Only the cache is filled here; the
        answer is built below as before (an error here is raised there, if that row is still needed)."""
        await asyncio.gather(*(named(r) for r in [*rows, *(group[0] for group in done)]), return_exceptions=True)

    coming, gone, _warmed = await asyncio.gather(downloading(), unreachable(), warm())
    if gone:
        rows, edge, ended = ([r for r in got if r["id"] not in gone] for got in (rows, edge, ended))
    if coming:
        rows = sorted(rows + [r for r in edge if r["id"] in coming], key=lambda r: r["played_at"] or 0.0,
                      reverse=True)[:50]
        ended = [r for r in ended if r["id"] not in coming]  # the download's edge is no finish either
    if gone or coming:
        done = by_show(ended)

    # Day 10 (U10-4): one card per show, the episode it was watched at last, and none when that one was watched to the
    # end (the show's Play then offers the next one; docs/EPISODES.md "Day 10: resuming a show"). Was every unfinished
    # episode, so an episode left behind stayed listed after later ones; web filtered its own row, the TV and phone
    # apps didn't. A special or a file with no episode number is its own card, as a film is.
    def show(name: dict[str, Any]) -> tuple[str, str] | None:
        if name.get("kind") != "series" or not name.get("season"):
            return None
        if name.get("title_id"):
            return ("id", str(name["title_id"]))
        return ("name", str(name.get("title", "")).casefold())

    async def latest(group: list[Any]) -> tuple[tuple[str, str], Any, dict[str, Any]] | None:
        """The show of these finished episodes (one name and year, newest first), its latest finish and that one's
        ``describe``. They resolve to one title (``display.describe`` looks it up by name and year), so the newest one
        naming a show names it for all, and one that isn't a series says so for all. Only a special or a file without
        an episode number (no show key) moves on to the next."""
        for row in group:
            name = await named(row)
            if name.get("kind") != "series":
                return None
            if (key := show(name)) is not None:
                return key, row, name
        return None

    names, ends = await asyncio.gather(asyncio.gather(*(named(row) for row in rows)),
                                       asyncio.gather(*(latest(group) for group in done)))
    finished: dict[tuple[str, str], tuple[Any, dict[str, Any]]] = {}
    for end in ends:
        if end is not None:
            key, row, name = end
            if key not in finished or (row["played_at"] or 0.0) > (finished[key][0]["played_at"] or 0.0):
                finished[key] = (row, name)
    shown: set[tuple[str, str]] = set()
    items = []
    for row, name in zip(rows, names, strict=True):
        key = show(name)
        if key is not None:
            if key in shown or (key in finished and (finished[key][0]["played_at"] or 0.0) > (row["played_at"] or 0.0)):
                continue
            shown.add(key)
        items.append(ContinueItem(media=_item(row), position=row["position"], duration=row["duration"], display=name,
                                  played_at=row["played_at"] or 0.0, saved_from=_saved(row)))
    # Day 16 (owner P0): a show whose episode watched last was watched to the end (no later point of it is listed) is
    # listed with its next episode, as ``/display``'s ``next_status`` names it (``media._next_episode``). Was nothing:
    # "you must find the show in library then find your season and remember episode". Not when that finish was
    # hidden (Hide on a next episode that isn't on the NAS hides it), nor the show's last episode (no next one).
    later = sorted((f for key, f in finished.items() if key not in shown and not f[0]["hidden"]
                    and (f[0]["played_at"] or 0.0) >= since),
                   key=lambda f: f[0]["played_at"] or 0.0, reverse=True)[:NEXT_UP_SHOWS]
    upcoming: list[NextUp] = []
    if later:
        cards, upcoming = await _next_cards(state, username, later, named, {int(r["id"]) for r in edge} & coming,
                                            torrents_of)
        items = sorted(items + cards, key=lambda i: i.played_at, reverse=True)  # stable: equal stamps keep their order
    return items, upcoming


async def _next_cards(state: Any, username: str, later: list[tuple[Any, dict[str, Any]]], named: Any,
                      edges: set[int], torrents_of: Callable[[], Awaitable[list[dict[str, Any]] | None]],
                      ) -> tuple[list[ContinueItem], list[NextUp]]:
    """Day 16: the next episode of each of these shows (their latest finish and its ``describe``, newest first). One
    this account plays now (``next_status.media_id``: "ready", or "downloading" with its own or a finished copy) is a
    ``ContinueItem`` at 0:00 (its own point while that is in progress, or at the download's edge: ``edges``, the day-14
    rule) unless that file's point is hidden (Hide on the card); one it doesn't, a ``NextUp`` (catalog shows only: its
    page is what opens).

    Day-16 review: the library is grouped by show once per read, in a thread (``display.series_groups``), and
    qBittorrent and the catalog are asked once (``torrents_of``; one ``_catalog_title`` per show). Each lookup grouped
    every video row itself, on the event loop: 5,000 rows took ~65 ms a show, ~0.8 s for 12, and no HLS segment went
    to any screen meanwhile. A show whose lookup fails is left out (logged); the list is never a 500 for it."""
    from app.routers.media import _finished_kept, _keep_finished, _known_finished, _own_download

    limit = asyncio.Semaphore(4)

    async def coming(row: Any, name: dict[str, Any], groups: display.SeriesGroups,
                     torrents: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, Any]:
        async with limit:
            try:
                title = await _catalog_title(state, name)
                _next, status_ = await _next_episode(state, dict(row), name, username, groups=groups,
                                                     torrents=torrents, title=title)
            except Exception as exc:  # noqa: BLE001 - one show's lookup never fails the family's whole list
                log.info("a next episode for Continue watching failed; that show is left out",
                         extra={"media_id": row["id"], "error": repr(exc)[:200]})
                return None, None
        return status_, (title if status_ and status_.get("media_id") is None else None)

    async def lookups() -> list[tuple[dict[str, Any] | None, Any]]:
        groups, torrents = await asyncio.gather(asyncio.to_thread(display.series_groups, state.db), torrents_of())
        return await asyncio.gather(*(coming(row, name, groups, torrents or []) for row, name in later))

    try:
        found = await asyncio.wait_for(lookups(), NEXT_WAIT_SECONDS)
    except asyncio.TimeoutError:
        log.info("next episodes for Continue watching took too long", extra={"seconds": NEXT_WAIT_SECONDS})
        return [], []
    except Exception as exc:  # noqa: BLE001 - the library's grouping (a busy database): the list without them
        log.info("next episodes for Continue watching failed", extra={"error": repr(exc)[:200]})
        return [], []
    ids = sorted({int(s["media_id"]) for s, _t in found if s and s.get("media_id") is not None})
    answered = await torrents_of() is not None
    member = not state.auth.is_admin(username)

    def files() -> tuple[dict[int, dict[str, Any]], set[int]]:
        if not ids:
            return {}, set()
        marks = ",".join("?" * len(ids))
        with state.db.connect() as conn:
            got = {int(r["id"]): dict(r) for r in conn.execute(
                "SELECT media.*, playback.position, playback.duration, playback.hidden FROM media "  # noqa: S608
                "LEFT JOIN user_playback playback ON playback.media_id=media.id AND playback.username=? "
                f"WHERE media.id IN ({marks})", (username, *ids))}
        if answered or not member:
            return got, set()
        # Day-17 review: during a stall, the files qBittorrent cleared as finished lately or inside this member's own
        # download (rule 3 below)
        return got, _finished_kept(state, got.values()) | _own_download(state, username, got.values())

    try:
        rows, cleared = await asyncio.to_thread(files)
    except Exception as exc:  # noqa: BLE001 - a busy database: no playable next cards this read, the rest stands
        log.info("next episode files for Continue watching failed", extra={"error": repr(exc)[:200]})
        rows, cleared = {}, set()
    if answered:  # day-17 review: a ready next episode is a finished sighting (a stall then keeps its card)
        _keep_finished(state, [r for s, _t in found if s and s.get("state") == "ready" and s.get("media_id")
                               is not None and (r := rows.get(int(s["media_id"]))) and r["root_index"] == 0])
    cards: list[ContinueItem] = []
    upcoming: list[NextUp] = []

    async def card(row: Any, name: dict[str, Any], status_: dict[str, Any], title: Any) -> None:
        at = row["played_at"] or 0.0
        if status_.get("media_id") is not None:
            other = rows.get(int(status_["media_id"]))
            if other is None or other["hidden"]:
                return
            if (not answered and other["root_index"] == 0 and not _known_finished(state, other) and member
                    and int(other["id"]) not in cleared):
                # Day 17 (PT-57): qBittorrent didn't answer, so nothing says this file is ready, or this member's: it
                # was listed as "Next: S1 E2" with its path while another account downloaded it. The administrator
                # may play every file, as during the stall on the Library page. Day-17 review: unless qBittorrent
                # cleared it as finished lately or it is in the member's own download (``cleared``): was the 5-minute
                # memory only, so one slow answer after five quiet minutes dropped every member's Next card.
                return
            shown = await named(other)
            kept = continuing_at(other["position"], other["duration"]) or int(other["id"]) in edges
            position = other["position"] if kept else 0.0
            duration = other["duration"] or await _runtime(state, other) or row["duration"]
            words, said = _next_words(status_, episode := _episode_title(status_, shown))
            cards.append(ContinueItem(media=_item(other), position=position, duration=duration, display=shown,
                                      played_at=at, up_next={
                                          **{k: status_.get(k) for k in ("season", "episode", "state", "progress",
                                                                         "released")},
                                          "episode_title": episode, "words": words, "status_words": said}))
        elif title is not None:
            words, said = _next_words(status_, episode := _episode_title(status_, None))
            upcoming.append(NextUp(
                title={**title.model_dump(exclude={"episodes"}), "episodes": []}, show=title.title,
                season=int(status_["season"]), episode=int(status_["episode"]), episode_title=episode,
                state=str(status_["state"]), progress=status_.get("progress"),
                released=str(status_.get("released") or ""), words=words, status_words=said,
                after_media_id=int(row["id"]), played_at=at, display=name))

    for (row, name), (status_, title) in zip(later, found, strict=True):
        if not status_:
            continue  # the show's last episode (or its lookup failed): nothing is coming
        try:
            await card(row, name, status_, title)
        except Exception as exc:  # noqa: BLE001 - one show's card never fails the list
            log.info("a next-episode card for Continue watching failed; that show is left out",
                     extra={"media_id": row["id"], "error": repr(exc)[:200]})
    return cards, upcoming


async def _runtime(state: Any, row: dict[str, Any]) -> float:
    """A file's runtime from its stored playback plan (never a probe: no film-drive read), else 0. Old apps show
    "45 min left" and a progress bar from ``duration``; a next episode not played yet has no point of its own.
    Day-16 review: 0 when it can't be read (a root removed from the settings, a busy database), never an error."""
    try:
        path = state.settings.media_roots[int(row["root_index"])] / str(row["rel_path"])
        key = (str(path), int(row["size"]), float(row["mtime"]), str(row["mime"]), False)
        plan = transcode._probe_cache.get(key) or await asyncio.to_thread(transcode._load_plan, state.db, key)
        return transcode._float((plan or {}).get("duration")) or 0.0
    except Exception as exc:  # noqa: BLE001 - the card then takes the finished episode's runtime
        log.info("a next episode's runtime could not be read", extra={"media_id": row["id"], "error": repr(exc)[:200]})
        return 0.0


@router.get("/{media_id}")
def position(media_id: int, state: StateDep, session: SessionDep) -> dict[str, Any]:
    with state.db.connect() as conn:
        row = conn.execute(
            "SELECT position,duration,updated_at FROM user_playback WHERE username=? AND media_id=?",
            (session.username, media_id),
        ).fetchone()
        try:
            picked = conn.execute("SELECT audio, subtitle FROM user_tracks WHERE username=? AND media_id=?",
                                  (session.username, media_id)).fetchone()
        except sqlite3.Error:
            picked = None  # day 28 round 2: never fails the resume point; the language rule picks instead
    result = dict(row) if row else {"position": 0, "duration": 0, "updated_at": 0}
    waiting = _saves(state).pending((session.username, media_id))  # day 22: a save not written yet (a disk stall)
    if waiting is not None and waiting.updated_at >= result["updated_at"]:
        result = {"position": waiting.position, "duration": waiting.duration, "updated_at": waiting.updated_at}
    # Day 28 round 2 (the lead: a hand-off or resume carries that playback's exact audio and subtitles, films too): what
    # this account picked in this file on any screen. The language rule is for a fresh start only.
    tracks = {"audio": json.loads(picked["audio"]) if picked["audio"] else None,
              "subtitle": _subtitle_kept(picked["subtitle"])} if picked else None
    return {**result, "server_time": time.time(), **({"tracks": tracks} if tracks else {})}


@router.put("/{media_id}/tracks", status_code=204, response_class=Response, dependencies=[MemberMedia])
def choose_tracks(media_id: int, body: TrackChoice, state: StateDep, session: CsrfDep) -> Response:
    """Day 28 round 2: the soundtrack and/or subtitles this account picked in this file, for its other screens'
    hand-off and resume. Only this account's; a field left out keeps what was kept."""
    audio = json.dumps(body.audio.model_dump()) if body.audio else None
    # Day 30: the nudge only when there is one, so a pick without reads back as it was sent
    subtitle = json.dumps(body.subtitle.model_dump(exclude=set() if body.subtitle.shift else {"shift"})) \
        if isinstance(body.subtitle, TrackSubtitle) else body.subtitle
    with state.db.connect() as conn:
        if conn.execute("SELECT id FROM media WHERE id=?", (media_id,)).fetchone() is None:
            raise HTTPException(404, "Media not found")
    keep_tracks(state.db, session.username, media_id, audio, subtitle)
    return Response(status_code=204)


def keep_tracks(db: Any, username: str, media_id: int, audio: str | None, subtitle: str | None) -> None:
    """This account's picks in this file (JSON, or "off"; None keeps what was kept). Day 30 round 4: also the found
    track after the administrator's Find from the player (``media._find_track``). Blocking."""
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO user_tracks(username, media_id, audio, subtitle, updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(username, media_id) DO UPDATE SET audio=COALESCE(excluded.audio, user_tracks.audio), "
            "subtitle=COALESCE(excluded.subtitle, user_tracks.subtitle), updated_at=excluded.updated_at",
            (username, media_id, audio, subtitle, time.time()))


def _subtitle_kept(raw: str | None) -> dict[str, Any] | str | None:
    """The stored subtitle pick: the track (``{id, language, forced}``) or "off"; a row unreadable as either, None."""
    if raw is None or raw == "off":
        return raw
    try:
        kept = json.loads(raw)
    except ValueError:
        return None
    return kept if isinstance(kept, dict) and kept.get("id") else None


# A resume point opens a file still downloading to its account (pentest PT-13, routers/media.py ``media_access``),
# so one is saved only for a file the account may reach; any other id is the same 404 as an unknown one.
# Day 17 (PT-57, docs/SECURITY.md "PT-57"): while qBittorrent doesn't answer the check opens every file, so a point
# first saved then is provisional (``sure`` False): it resumes, but opens nothing (``media._member_of``) until a save
# the check answered. A point the account already had keeps counting, so the family's own saves change nothing.
@router.put("/{media_id}", status_code=204, response_class=Response)
def save(media_id: int, sure: Annotated[bool, MemberMedia], body: PlaybackPosition, request: Request,
         state: StateDep, session: CsrfDep) -> Response:
    # Keep slow old-tab/keepalive writes from replacing newer watch points: the point is stamped with when it was
    # seen (``observed_at``, in the server's clock; clients calibrate it from GET's ``server_time``), else now, and a
    # stamp older than the saved one changes nothing. Never accept a future stamp.
    updated_at = min(body.observed_at or time.time(), time.time())
    point = _finish_point(state, media_id, body.position, body.duration)  # day 17: at the credits is finished
    with state.db.connect() as conn:
        if conn.execute("SELECT id FROM media WHERE id=?", (media_id,)).fetchone() is None:
            raise HTTPException(404, "Media not found")
        kept = None if point >= _continue_line(body.duration) else _kept_point(state, conn, session.username, media_id)
    if (kept is not None and kept[0] > point and continuing_at(kept[0], kept[1]) and kept[2] < updated_at - SEEK_BACK
            and not _started_over(state, session.username, media_id, point, updated_at)):
        # Day 30 (docs/STREAMING.md "Day 30: a short play keeps the place"): a play short of the Continue watching
        # line never replaces a point on it further on, saved over SEEK_BACK earlier (a seek back to the opening in the
        # same viewing follows a save moments before); once it has played START_OVER_RUN on, it does (a start over)
        log.info("a short play kept the earlier resume point",
                 extra={"media_id": media_id, "kept": round(kept[0], 1), "sent": round(point, 1)})
        return Response(status_code=204)
    params = (session.username, media_id, point, body.duration, updated_at, 0 if sure else 1, session.digest,
              session.username, 1 if session.username == state.settings.admin_username else 0, session.username)
    record = {"key": [session.username, media_id], "position": point, "duration": body.duration,
              "updated_at": updated_at, "params": list(params)}

    # Day 22 (docs/STREAMING.md "Day 22: server", item 2): written by the server's save writer (app/saves.py). The save
    # answers once its point is written or after saves.ANSWER_WAIT; a point still waiting (a root-disk stall held the
    # write lock: 5.8-13 s in production) is read back from memory and written as soon as the disk lets it. Was: the
    # save waited for the lock up to SAVE_WAIT_MS and then answered 503 (D10-2), and the player sent nothing newer
    # meanwhile, so the NAS's point fell seconds behind the screen.
    # Day 23 (the promise-5 gate): the early answer only for a point in the journal, which a restart replays. One that
    # couldn't be journaled waits for its write as before day 22: up to SAVE_WAIT_MS, then the 503 (the player resends).
    # Day-23 review (SHOULD-3): the journal's append counts in the same ANSWER_WAIT (it is bounded by it, ``submit``).
    if (layer := getattr(state, "_greedy", None)) is not None:  # day 27: app/greedy.py's next-episode warm
        layer.progress(session.username, media_id, point, body.duration)
    started = time.monotonic()
    saved = _saves(state).submit((session.username, media_id), _rebuilt(record), record)
    left = max(0.0, saves.ANSWER_WAIT - (time.monotonic() - started))
    if not saved.wait(left) and not saved.journaled and not saved.wait(SAVE_WAIT_MS / 1000):
        log.warning("resume point not saved yet: the database stayed busy and the journal failed",
                    extra={"media_id": media_id})
        request.state.refusal = "disk"  # day 26: the 503's access line
        return JSONResponse({"detail": DISK_BUSY, "retry_after": DISK_BUSY_RETRY_SECONDS, "reason": "disk",
                             "request_id": getattr(request.state, "request_id", None)},
                            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            headers={"Retry-After": str(DISK_BUSY_RETRY_SECONDS)})
    if saved.written.is_set() and saved.error is not None:
        raise saved.error  # not the disk being busy (that is tried again): an error, as before
    # Notify background services AFTER SQLite commit so ReadyAhead reads the committed >=50% position.
    if saved.written.is_set() and (ahead := getattr(state, "_ready_ahead", None)) is not None:
        ahead.progress(session.username, media_id, point, body.duration)
    from app import health

    health.notify_play()
    return Response(status_code=204)


def _rebuilt(record: dict[str, Any], admin_username: str | None = None) -> saves.Point:
    """A save's point from its journal record (``save``, and ``saves.Saves.replay`` at start-up). Day-23 review
    (NIT-2): a record must name one account and file throughout, and ``admin_username`` (replay's, from settings)
    decides the administrator flag, not the line."""
    params = list(record["params"])
    if len(params) != 10:
        raise ValueError("not a resume point's record")
    username = params[0]
    if not isinstance(username, str) or params[7] != username or params[9] != username or \
            list(record["key"]) != [username, params[1]]:
        raise ValueError("a resume point's record names two accounts or files")
    if admin_username is not None:
        params[8] = 1 if username == admin_username else 0
    point = tuple(params)

    def write(conn: sqlite3.Connection) -> None:
        conn.execute(f"PRAGMA busy_timeout={SAVE_WAIT_MS}")
        _write_point(conn, point)

    return saves.Point(float(record["position"]), float(record["duration"]), float(record["updated_at"]), write)


def replay_saves(state: Any) -> int:
    """Start-up: the journal's points, answered before a restart but not written then, queued again (day 23)."""
    return _saves(state).replay()


_SAVES_LOCK = threading.Lock()


def _saves(state: Any) -> saves.Saves:
    """The server's one save writer. Day-22 review (NIT-4): made under a lock, since saves are sync routes run in
    the thread pool (two first saves made two writers, and a read-back asked the one that didn't hold the point)."""
    found: saves.Saves | None = getattr(state, "_saves", None)
    if found is None:
        with _SAVES_LOCK:
            found = getattr(state, "_saves", None)
            if found is None:
                settings = state.settings
                # Day 24 (docs/STREAMING.md "Day 24: the save journal in production"): with the database (or
                # SAVES_JOURNAL_DIR), not on the downloads' NTFS drive, whose appends waited out the cap and whose
                # files stay 0777
                found = state._saves = saves.Saves(
                    state.db, lambda username: _forget(state, username), busy_error,
                    journal=(settings.saves_journal_dir or settings.data_dir) / saves.JOURNAL_NAME,
                    rebuild=lambda record: _rebuilt(record, settings.admin_username),
                    retired=((settings.cache_dir or settings.data_dir / "cache") / saves.JOURNAL_NAME,))
    return found


def _write_point(conn: sqlite3.Connection, params: tuple[Any, ...]) -> None:
    """One resume point (``save``'s), as one autocommit statement: a busy error wrote nothing, and the save writer
    tries it again. Its ``updated_at`` rule keeps a late retry (``observed_at``) from replacing a newer point
    (D10-2)."""
    # Watching again after removing it from Continue watching brings it back.
    # Day 20 (Pick up here): with the sign-in that saved it and that sign-in's name, in the same statement
    # Day-22 review (NIT-8): only for an account that still exists (the administrator has no ``users`` row): a point
    # still waiting for the disk when its account was removed wrote a row the removal had just cleared.
    conn.execute(
        "INSERT INTO user_playback(username,media_id,position,duration,updated_at,provisional,saved_by,"
        "saved_from) SELECT ?,?,?,?,?,?,s.rowid,COALESCE(s.client, s.kind) FROM (SELECT 1) "
        "LEFT JOIN sessions s ON s.token_hash=? AND s.username=? "
        "WHERE ? OR EXISTS (SELECT 1 FROM users u WHERE u.username=?) "
        "ON CONFLICT(username,media_id) DO UPDATE SET position=excluded.position, duration=excluded.duration, "
        "updated_at=excluded.updated_at, saved_by=excluded.saved_by, saved_from=excluded.saved_from, "
        "hidden=CASE WHEN abs(excluded.position-user_playback.position) > 30 "
        "THEN 0 ELSE user_playback.hidden END, "
        # Hide's 0:00 placeholder (duration 0) counted for nothing, so a save onto it is a new point (PT-57)
        "provisional=CASE WHEN excluded.provisional=0 OR (user_playback.provisional=0 AND "
        "user_playback.duration > 0) THEN 0 ELSE 1 END WHERE excluded.updated_at >= user_playback.updated_at",
        params,
    )


def _set_hidden(media_id: int, hidden: int, request: Request, state: StateDep, username: str, what: str,
                add: bool = False) -> Response:
    """Day 11 (docs/STREAMING.md "Day 11: server"): dismiss and restore wait out a stalled disk as a resume save does
    (SAVE_WAIT_MS for the write lock, not the pool's 5 s), and past it answer the save's 503 with the disk-busy words.
    Was the pool's 5 s and then a 500 with a traceback (``database is locked``) for what was a slow disk. One
    autocommit statement: a 503 means nothing changed."""
    started = time.monotonic()
    # Day 22: a save of this point still being written goes first (it would bring a hidden title back after this).
    _saves(state).settle((username, media_id), SAVE_WAIT_MS / 1000)
    # Day-22 review (NIT-5): the settle and the lock wait share one SAVE_WAIT_MS (was each its own: up to twice)
    left_ms = max(0, SAVE_WAIT_MS - int((time.monotonic() - started) * 1000))
    try:
        with state.db.connect() as conn:
            conn.execute(f"PRAGMA busy_timeout={left_ms}")
            if add:  # day 16 (``dismiss``): a hidden point at 0:00, stamped 0 so any save of the file is newer
                conn.execute("INSERT INTO user_playback(username,media_id,position,duration,updated_at,hidden) "
                             "SELECT ?, id, 0, 0, 0, 1 FROM media WHERE id=? "
                             "ON CONFLICT(username,media_id) DO UPDATE SET hidden=1", (username, media_id))
            else:
                conn.execute("UPDATE user_playback SET hidden=? WHERE username=? AND media_id=?",
                             (hidden, username, media_id))
    except sqlite3.OperationalError as exc:
        if not busy_error(exc):
            raise
        log.warning("continue-watching change not saved: the database stayed busy",
                    extra={"change": what, "waited_s": round(time.monotonic() - started, 1), "media_id": media_id})
        request.state.refusal = "disk"  # day 26: the 503's access line
        return JSONResponse({"detail": DISK_BUSY, "retry_after": DISK_BUSY_RETRY_SECONDS, "reason": "disk",
                             "request_id": getattr(request.state, "request_id", None)},
                            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            headers={"Retry-After": str(DISK_BUSY_RETRY_SECONDS)})
    _forget(state, username)
    return Response(status_code=204)


def _has_point(state: Any, username: str, media_id: int) -> bool:
    with state.db.connect() as conn:
        return conn.execute("SELECT 1 FROM user_playback WHERE username=? AND media_id=?",
                            (username, media_id)).fetchone() is not None


@router.delete("/{media_id}", status_code=204, response_class=Response)
async def dismiss(media_id: int, request: Request, state: StateDep, session: CsrfDep) -> Response:
    """Remove a title from Continue watching. The resume position is kept for the player.

    Day 16 (docs/EPISODES.md "Day 16: the next episode in Continue watching"): a show's next episode is listed at 0:00
    with no point of its own; hiding it (from any app: the installed ones send this for every card) stores a hidden
    point at 0:00, which keeps that card away until the file is watched past 30 s (``save``'s rule). Only for a file
    this account may reach (PT-13: a point opens a file still downloading to its account, ``media._member_of``); any
    other id changes nothing and answers the same 204 as before. Day 17 (PT-57): that placeholder opens nothing itself
    (``_member_of`` skips duration 0); one stored while qBittorrent stalled kept another account's download open."""
    if await asyncio.to_thread(_has_point, state, session.username, media_id):
        return await asyncio.to_thread(_set_hidden, media_id, 1, request, state, session.username, "dismiss")
    try:
        await media_access(media_id, state, session)
    except HTTPException:
        return Response(status_code=204)
    return await asyncio.to_thread(_set_hidden, media_id, 1, request, state, session.username, "dismiss", True)


@router.post("/{media_id}/restore", status_code=204, response_class=Response)
def restore(media_id: int, request: Request, state: StateDep, session: CsrfDep) -> Response:
    """Undo for dismiss(): list the title in Continue watching again."""
    return _set_hidden(media_id, 0, request, state, session.username, "restore")
