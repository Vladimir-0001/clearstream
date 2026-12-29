"""Resume positions for files in the indexed local library."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import sqlite3
import threading
import time
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool, model_validator

from app import asleep, channels, display, grab, playeronly, ratings, saves, titleindex, titlepick, transcode
from app.deps import CsrfDep, SessionDep, StateDep
from app.qbit import QbitError
from app.routers.auth import DISK_BUSY, DISK_BUSY_RETRY_SECONDS
from app.routers.library import cached_titles, file_identity
from app.routers.media import (
    NEXT_WAIT_SECONDS,
    CaptionSource,
    MediaItem,
    MemberMedia,
    _caption_stamp,
    _catalog_title,
    _item,
    _next_episode,
    media_access,
)
from app.security import ACCOUNT_GENERATION, MEMBER_VIEW
from app.security import _busy as busy_error
from app.watch import shared_point, tidy_copy_points

router = APIRouter(prefix="/api/playback", tags=["playback"])
log = logging.getLogger(__name__)

# A resume point matters: its write waits out a stalled disk this long for the write lock rather than fail at the
# pool's default 5 s. Past it (the root SSD stalls up to 29 s) the save answers 503, as a sign-in does (day 7), and
# every app keeps the point and sends it again (docs/PERFORMANCE.md "Day 10: a resume save during a disk stall").
SAVE_WAIT_MS = 20_000


class Awake(BaseModel):
    """#110 (app/asleep.py): the seconds from the last press in the player to the point, the episodes that started
    by themselves since, and whether "Still watching?" is on screen. Nothing else: a time and a place."""
    ago: int = Field(ge=0, le=asleep.MAX_AGO)
    chain: int = Field(ge=0, le=asleep.MAX_CHAIN)
    asked: StrictBool = False


class PlaybackPosition(BaseModel):
    position: float = Field(ge=0, le=10_000_000, allow_inf_nan=False)
    duration: float = Field(gt=0, le=10_000_000, allow_inf_nan=False)
    observed_at: float | None = Field(default=None, gt=0, le=10_000_000_000, allow_inf_nan=False)
    awake: Awake | None = None  # #110: optional, from the players that send it (the TV app first)
    # #284: the player's Start over press. Its save is a choice, so no guard below keeps an older place over it.
    start_over: bool = False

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
    # Day 30: the viewer's Earlier/Later nudge for this file, seconds the lines are shown ahead of the film (negative:
    # later), in 0.5 s steps
    shift: float = Field(default=0.0, ge=-30.0, le=30.0, multiple_of=0.5)


# Batch 7 (bug: Off chosen while "Get subtitles" is still finding could come back): a screen numbers each subtitle pick
# it makes, a Get/Try another/Use the earlier press too, under a random name for that page (``screen``). The server
# keeps each screen's highest number landed per account and file (``_picks``, memory only, ``PICK_MEMORY_S``): a pick
# numbered lower than one that screen already landed changes nothing, whatever order the requests are served in. The
# screen's own clock is never read. Unnumbered (an old app) and cross-screen picks keep Find's time rule (``before``).
PICK_SCREEN = r"^[A-Za-z0-9_-]{8,40}$"
PICK_MAX = 2 ** 53
PICK_MEMORY_S = 900.0
_PICKS_MAX = 4096
_PICK_SCREENS_MAX = 16


class _Picks:
    __slots__ = ("at", "last", "screens")

    def __init__(self) -> None:
        self.last: str | None = None  # the screen whose pick wrote last (None: an unnumbered one)
        self.screens: dict[str, int] = {}
        self.at = 0.0  # monotonic


_picks: dict[tuple[str, int], _Picks] = {}
_picks_lock = threading.Lock()


class TrackChoice(BaseModel):
    """Day 28 round 2: what the viewer picked in this file, either or both (``subtitle``: the track, or "off"). Kept
    apart from the resume point's journaled save, as one small write per pick."""

    audio: TrackAudio | None = None
    subtitle: TrackSubtitle | Literal["off"] | None = None
    # Batch 7: this screen's own order of its subtitle picks (``keep_tracks``'s ``order``); both or neither
    screen: str | None = Field(default=None, pattern=PICK_SCREEN)
    pick: int | None = Field(default=None, ge=1, le=PICK_MAX)

    def order(self) -> tuple[str, int] | None:
        return (self.screen, self.pick) if self.screen and self.pick else None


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
# #204 (docs/STREAMING.md "Day 47: the place through an engine restart"): a save under NEAR_START from the sign-in
# that saved a point on the Continue watching line within SEEK_BACK is the same viewing falling to the opening (an
# emptied player read 0:00 while the engine was away), not a choice: the point stays, until the play from there runs
# START_OVER_RUN on (``_started_over``, a start over). Another sign-in (a phone fresh while the TV plays): as before.
NEAR_START = 5.0
# #284 round 1: Start over's own save is at 0:00; its mark on a save past this is ignored
START_OVER_AT = 1.0
# Day 41 round 4 (desk note): ``_watching_gen`` holds this many accounts at most; past it, it starts over (``_forget``)
WATCHING_GENS_MAX = 1024
_GENS_LOCK = threading.Lock()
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


def _kept_point(state: Any, conn: Any, username: str, media_id: int,
                generation: int) -> tuple[float, float, float] | None:
    """Read the same (position, duration, updated_at) for resume and the short-play guard."""
    writer = _saves(state)
    key = (username, media_id)
    # A journaled save can answer 204 before its write. Check both sides of the SELECT, even when
    # the queue starts empty: a save can arrive, be replaced or commit and leave during the read.
    # Allow an arrival and a retirement, then one stable read. A stalled writer needs only one read.
    for _ in range(3):
        changes = watching_changes(state, username)
        before = writer.pending(key, generation)
        row = conn.execute("SELECT position, duration, updated_at FROM user_playback WHERE username=? AND media_id=?",
                           key).fetchone()
        waiting = writer.pending(key, generation)
        # Two empty samples can hide an entire save. The writer calls _forget after commit and
        # before retirement, so a changed account counter invalidates that empty pair too.
        stable = waiting is before and (waiting is not None or watching_changes(state, username) == changes)
        if stable:
            break
    # Day 41: check after the last read on this connection, including GET's tracks. A name removed
    # and made again must never return the replacement's point or weigh it against a short play.
    if not account_is(conn, state, username, generation):
        raise StaleAccount()
    if not stable:
        # Neither snapshot is safe to return or to use as permission to overwrite a resume point.
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Your place is changing. Try again in a moment.",
                            headers={"Retry-After": "1"})
    # Bugfinder #40: a stamp still later than now has no rank: the row's never outranks the waiting point, and the
    # waiting point's (on today's clock, ``Point.stamp``) outranks only Hide's 0. The row is read as stamped: this
    # single-row read stays the statement the resume-handoff races are pinned to (#839 R3), and the write
    # (``_write_point``) ranks the row's ``clock_offset`` when the point lands
    now = time.time()
    kept = None if row is None else float(row[2])
    stamp = None if waiting is None else waiting.stamp()
    if waiting is not None and (kept is None or kept > now or (stamp >= kept and (stamp <= now or kept <= 0))):
        return waiting.position, waiting.duration, stamp
    return (float(row[0]), float(row[1]), kept) if row else None


def _started_over(state: Any, username: str, media_id: int, position: float, at: float,
                  generation: int | None = None) -> bool:
    """Whether this refused save (``position`` seen at ``at``) ends a run that played START_OVER_RUN from its first
    refused save: a start over, whose save is then written. Kept per account and file (``state._short_runs``).

    Day 41 round 4 (desk P2): per account generation too. Keyed by name and file, a removed account's 0-20 s run
    and the new account's 20-40 s run joined into one 40 s run, a start over, and the new account's 2400 s place
    was replaced by 40 s."""
    with _RUNS_LOCK:
        runs: dict[tuple[str, int | None, int], tuple[float, float, float]] | None = getattr(
            state, "_short_runs", None)
        if runs is None:
            runs = state._short_runs = {}
        key = (username, generation, media_id)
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


def _fell_to_start(state: Any, username: str, generation: int, media_id: int, digest: str, point: float,
                   at: float) -> bool:
    """#204: whether this save of ``point`` (seen at ``at``) is this sign-in's viewing fallen to the opening: a save
    under NEAR_START while its newest written point (``_held_here``) is on the Continue watching line and at most
    SEEK_BACK old, or a later save of the play on from that fall (an open page from before the player kept its place
    plays on from 0:00: 0:05, 0:10, ...). A written point ends the fall (``_held_here``)."""
    key = (username, generation, media_id, digest)
    with _RUNS_LOCK:
        falls: dict[tuple[str, int, int, str], float] | None = getattr(state, "_falls", None)
        if falls is None:
            falls = state._falls = {}
        began = falls.get(key)
        if began is not None and began <= at <= began + RUN_KEEP and point <= at - began + NEAR_START + RUN_SLACK:
            return True
        if point >= NEAR_START:
            return False
        last = getattr(state, "_session_points", {}).get(key)
        if last is None or not (continuing_at(last[0], last[1]) and at - SEEK_BACK <= last[2] <= at + RUN_SLACK):
            return False
        if key not in falls and len(falls) >= RUNS_MAX:
            falls.clear()
        falls[key] = at - point  # when the play from the opening began
        return True


def _held_here(state: Any, username: str, generation: int, media_id: int, digest: str, point: float,
               duration: float, at: float) -> None:
    """#204: this sign-in's newest written point for the file, for ``_fell_to_start``; it ends a fall."""
    with _RUNS_LOCK:
        held: dict[tuple[str, int, int, str], tuple[float, float, float]] | None = getattr(
            state, "_session_points", None)
        if held is None:
            held = state._session_points = {}
        key = (username, generation, media_id, digest)
        if key not in held and len(held) >= RUNS_MAX:
            held.clear()
        held[key] = (point, duration, at)
        getattr(state, "_falls", {}).pop(key, None)


SAME_PLACE = 0.5  # s: bugfinder #237, a sign-in's save this close to its own last written point is that point again


def _passed_by(state: Any, conn: Any, session: Any, media_id: int, point: float, at: float,
               kept: tuple[float, float, float] | None) -> bool:
    """Bugfinder #237: whether this save is a sign-in's own last written point sent again (a paused player back on the
    page) after another screen saved a different, newer place. That re-send carried a fresh stamp, so it replaced the
    newer place everywhere. A move of the sign-in's own (play on, a jump back) is a different point and is written."""
    here = getattr(state, "_session_points", {}).get((session.username, session.generation, media_id, session.digest))
    if here is None or abs(point - here[0]) > SAME_PLACE:
        return False
    newest = kept or _kept_point(state, conn, session.username, media_id, session.generation)
    return newest is not None and here[2] < newest[2] <= at and abs(newest[0] - here[0]) > SAME_PLACE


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
    subtitle_ready: bool | None = None
    subtitle_language: str | None = None
    # Day 20 (docs/EPISODES.md "Day 20: Pick up here"): the screen that saved the point, for the asking sign-in:
    # ``{screen, here, ago}``: the screen in the family's words ("iPhone", "Samsung TV"; "" when the sign-in's name
    # says no more than "a browser"), whether it is the asking sign-in itself, and the seconds since the point was
    # saved, when this answer was made. None for a point saved before day 20 and for a next-episode card (nothing of
    # it was played). Additive: the web's Home and the TV's Continue row offer the pick-up from it; others ignore it.
    saved_from: dict[str, Any] | None = None
    # #110 (docs/EPISODES.md "#110: Go back to where I fell asleep"): on the show's first card only, when an autoplay
    # chain of it ended with nobody there: ``{media_id, position, ago, season, episode}``, the place of the last press
    # (RESUME_BACK earlier, never below 0) and the seconds since it. The apps say "Go back to 9:14 PM · E3" in their
    # own clock and send ``DELETE /api/playback/fell-asleep`` when it's used. Additive: older apps ignore it.
    fell_asleep: dict[str, Any] | None = None


def show_key(name: dict[str, Any]) -> tuple[str, str] | None:
    """A ``display.describe`` answer's show (one card per show, day 10), or None: a film, a special or a file without
    an episode number."""
    if name.get("kind") != "series" or not name.get("season"):
        return None
    if name.get("title_id"):
        return ("id", str(name["title_id"]))
    return ("name", str(name.get("title", "")).casefold())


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
    ``state`` "missing" (aired, not on the NAS; ``no_vpn``: why nothing can fetch it, while no VPN was ever set up),
    "upcoming" (``released``), "unknown" (no air date) or "downloading"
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
    no_vpn: str | None = None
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
                       torrents_of: Callable[[], Awaitable[list[dict[str, Any]] | None]], *,
                       remember: bool = True) -> set[int]:
    """Day 14 follow-up (docs/STREAMING.md "Day 14 follow-up: server", item 1; Android D14-2): the media ids among
    these rows whose library file is still downloading (``watch.unfinished_local``; an episode complete in a pack that
    fetches another is finished, as in the Library). A point past FINISHED_AT in such a file is not the end credits:
    the player stopped at the download's edge (a 270 s film stopped at 261.2 s, 96.7 %, while the rest came), so it
    stays in Continue watching. Was dropped there, and the downloading title's page then had no Play.

    qBittorrent is asked only for library rows (root 0) not known finished lately (``media._known_finished``, the
    PT-13 check's 5-minute memory, filled here too), with the PT-13 check's wait. Without an answer nothing is known to
    be downloading, and the 95 % rule holds as before."""
    from app.routers.media import (
        _coming_in_stall,
        _drop_finished,
        _engine_unsure,
        _finished_seen,
        _known_finished,
        _unwritten,
    )
    from app.watch import finished_files, unfinished_local

    found = {int(r["id"]): dict(r) for r in rows if r["root_index"] == 0}
    unsure = [r for r in found.values() if not _known_finished(state, r)]
    if not unsure:
        return set()
    torrents = await torrents_of()
    if torrents is None:
        # Day 47 (#194): qBittorrent didn't answer in time (a slow one). Was "nothing is downloading", so a card past
        # FINISHED_AT dropped from Continue watching mid-download. Now the stall's rule (PT-75, ``_coming_in_stall``):
        # a file inside what was coming at the last answer, not lately cleared as finished, is still downloading.
        try:
            coming = set(await asyncio.to_thread(_coming_in_stall, state))
        except Exception:  # noqa: BLE001 (the database: the card stays, as for a file still coming)
            return {int(r["id"]) for r in unsure}
        return {int(r["id"]) for r in unsure if str(r["rel_path"]) in coming}
    save_root = state.settings.qbit_save_path
    held = []
    for r in unsure:
        if unfinished_local(r, torrents, save_root):
            held.append(r)
        elif not remember:
            continue
        elif await asyncio.to_thread(_unwritten, state, r):  # day 47: never on an unwritten file (round 3: proven)
            _drop_finished(state, int(r["id"]))
        elif not await asyncio.to_thread(_engine_unsure, state, r):  # round 3: a suspicion only holds the mark back
            _finished_seen(state, r)  # (not a household review: it must not prime the cache for the whole library)
    done = await finished_files(state, torrents, {str(r["rel_path"]) for r in held}) if held else set()
    coming = {int(r["id"]) for r in held if r["rel_path"] not in done}
    for media_id in coming:  # day 47, round 2: a live "still downloading" answer: no finished mark stays
        _drop_finished(state, media_id)
    return coming


@router.get("", response_model=list[ContinueItem])
async def continuing(state: StateDep, session: SessionDep) -> list[ContinueItem]:
    items = (await _watching(state, session.username))[0]
    return await _fell_asleep(state, session.username, await _for_signin(state, session, items))


async def _fell_asleep(state: Any, username: str, items: list[ContinueItem]) -> list[ContinueItem]:
    """#110: the account's "Go back" offer (``asleep.offer``) on its show's first card. Per request and per account
    (the shared read stays as it was). Nothing when the card is already within SAME_PLACE of the place, when the show
    has no card here, or when the offer can't be read (a busy database costs only the offer)."""
    if not items:
        return items
    try:
        got = await asyncio.to_thread(asleep.offer, state, username)
        if got is None:
            return items

        def media_row() -> Any:
            with state.db.connect() as conn:
                return conn.execute("SELECT * FROM media WHERE id=?", (got["media_id"],)).fetchone()

        row = await asyncio.to_thread(media_row)
        name = await display.describe(state, row) if row is not None else None
    except Exception as exc:  # noqa: BLE001 - only the offer is lost
        log.info("the Go back offer couldn't be read", extra={"error": repr(exc)[:200]})
        return items
    if name is None or (key := show_key(name)) is None:
        return items
    for n, item in enumerate(items):
        if show_key(item.display or {}) != key:
            continue
        if item.media.id == got["media_id"] and abs(item.position - got["position"]) <= asleep.SAME_PLACE:
            return items
        spot = {"media_id": got["media_id"], "position": round(max(0.0, got["position"] - asleep.RESUME_BACK), 1),
                "ago": round(max(0.0, time.time() - got["pressed_at"]), 1),
                "season": name.get("season"), "episode": name.get("episode")}
        return [*items[:n], item.model_copy(update={"fell_asleep": spot}), *items[n + 1:]]
    return items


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


@router.delete("/fell-asleep", status_code=204, response_class=Response)
async def fell_asleep_used(state: StateDep, session: CsrfDep) -> Response:
    """#110: "Go back" was used (or put away): the account's offer and the viewing it follows are forgotten. Declared
    before ``/{media_id}`` (an int there would answer 422)."""
    await asyncio.to_thread(asleep.clear, state, session.username)
    return Response(status_code=204)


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
    changed it since (no save, hide or restore: ``_forget``), at once; else None. Day 41 round 3: only one read for
    the asking request's own account generation (``bound_generation``)."""
    got = (getattr(state, "_watching_last", None) or {}).get((username, MEMBER_VIEW.get() == username))
    gen = watching_changes(state, username)
    if got is None or got[0] != gen or got[3] != bound_generation(username):
        return None
    return got[2][0]  # type: ignore[no-any-return]


class StaleAccount(HTTPException):
    """Day 41 round 3 (docs/SECURITY.md "Day 41"): the request was let in for an account generation that no longer
    exists (the account was removed, and maybe made again, while the request ran). Its session is gone with it, so
    the answer is the one the next request gets: 401, and nothing read for the name."""

    def __init__(self) -> None:
        super().__init__(status.HTTP_401_UNAUTHORIZED, "Authentication required")


def bound_generation(username: str) -> int | None:
    """Day 41 round 3: the account generation this request was let in for (``security.ACCOUNT_GENERATION``, set by
    ``deps.session_for``) when ``username`` is its account; None for work outside a request (nothing to bind)."""
    bound = ACCOUNT_GENERATION.get()
    return bound[1] if bound is not None and bound[0] == username else None


def account_is(conn: sqlite3.Connection, state: Any, username: str, generation: int | None) -> bool:
    """Day 41 round 3: whether ``username``'s account is still the generation ``generation`` (None: unbound, always
    true). The administrator has no ``users`` row and is never removed. Asked after a read, on its connection: an
    account still this generation then was this generation all along (a generation is never given twice), so the
    rows read were its own and no replacement's."""
    if generation is None or username == state.settings.admin_username:
        return True
    return conn.execute("SELECT 1 FROM users WHERE username=? AND generation=?",
                        (username, generation)).fetchone() is not None


def _forget(state: Any, username: str) -> None:
    """A save, hide or restore of this account: its next read of Continue watching is answered afresh.

    Day 41 round 4 (desk note): each change takes the next number of one count (``state._watching_clock``: the
    count, and the number every account not listed has), so ``_watching_gen`` can start over when it holds
    WATCHING_GENS_MAX accounts: those then all have a number above any given before, and no read kept from before
    is taken for current. Was a counter per name, kept for every name ever saved under, removed accounts too."""
    with _GENS_LOCK:
        gens: dict[str, int] | None = getattr(state, "_watching_gen", None)
        if gens is None:
            gens = state._watching_gen = {}
        count, floor = getattr(state, "_watching_clock", None) or (0, 0)
        count += 1
        if len(gens) >= WATCHING_GENS_MAX and username not in gens:
            gens.clear()
            floor = count
            count += 1
        gens[username] = count
        state._watching_clock = (count, floor)


def forget_name(state: Any, username: str) -> None:
    """``create_user``'s and ``delete_user``'s ``forget`` (day 41 rounds 7 and 8): only while that call holds the name
    and has just confirmed its state (free before a create; removed by this delete), so it never runs late over an
    account of the name made meanwhile (docs/SECURITY.md "Day 41 round 8")."""
    # Day 41 review: a read of Continue watching still running (or kept for reuse) for this name was made for the
    # account just removed, or before this one was made: none is shared with the account made next (_watching shares by
    # name). Was: a name removed and made again got the old account's 700 s point from a read in flight.
    _forget(state, username)
    titleindex.forget(state, username)  # day 24: a name made again starts with no searched titles
    ratings.forget(state, username)  # day 41 round 6: nor a level a removed account's request cached


def watching_changes(state: Any, username: str) -> int:
    """The number of this account's last save, hide or restore (``_forget``): a Continue watching read kept from
    before it is no longer current. A corrected title counts too: its card changes for everyone."""
    with _GENS_LOCK:  # day 41 round 5 (desk P3): the floor and the numbers of one moment (``_forget`` starts over)
        floor = (getattr(state, "_watching_clock", None) or (0, 0))[1]
        count: int = (getattr(state, "_watching_gen", None) or {}).get(username, floor)
        return count + titlepick.generation()


async def still_account(state: Any, username: str, generation: int | None) -> None:
    """Day 41 round 4 (desk P1, docs/SECURITY.md "Day 41"): asked after a read's last per-account read, on a fresh
    connection: StaleAccount (401) when the account it was let in for was removed meanwhile. Every row, cache and
    next-episode file the read took was then this generation's (one still current at the end was current all
    along). Unbound (``generation`` None) and the administrator: nothing to ask."""
    if generation is None or username == state.settings.admin_username:
        return

    def ask() -> bool:
        with state.db.connect() as conn:
            return account_is(conn, state, username, generation)

    if not await asyncio.to_thread(ask):
        raise StaleAccount()


async def _watching(state: Any, username: str, reuse: float = 0.0) -> tuple[list[ContinueItem], list[NextUp]]:
    """(``continuing``, ``next_up``). A read still running on this event loop for the account is shared, unless it
    started before the account's last save, hide or restore (``_forget``).

    Day-17 review: ``reuse`` (the Library's ``next_episode_points`` only): a read that finished within that many
    seconds, since the account's last save, hide or restore, answers too. The Library waited up to
    ``LIBRARY_NEXT_WAIT_SECONDS`` for a whole rebuild on every read after a finish. ``GET /api/playback`` and
    ``/next-up`` are always answered afresh (a download finishing shows at the next read, as before)."""
    kept: dict[tuple[str, bool], tuple[int, int | None, asyncio.Task[Any]]] | None = getattr(
        state, "_watching_kept", None)
    if kept is None:
        kept = state._watching_kept = {}
    last: dict[tuple[str, bool], tuple[int, float, Any, int | None]] | None = getattr(state, "_watching_last", None)
    if last is None:
        last = state._watching_last = {}
    # Day 22, PT-76: shared per account and view: the administrator's TV (a member's view) never gets the phone's read
    slot = (username, MEMBER_VIEW.get() == username)
    gen = watching_changes(state, username)
    # Day 41 round 3 (desk P1): a read is shared, and reused, only within the account generation the request was let
    # in for (``bound_generation``). Was by name alone: a request let in before the account was removed and made
    # again joined the new account's read and got its 815 s point back (HTTP 200).
    account = bound_generation(username)
    entry = kept.get(slot)
    loop = asyncio.get_running_loop()
    if (entry is not None and entry[0] == gen and entry[1] == account and entry[2].get_loop() is loop
            and not entry[2].done()):
        return await asyncio.shield(entry[2])
    if (reuse and (got := last.get(slot)) is not None and got[0] == gen and got[3] == account
            and time.monotonic() - got[1] < reuse):
        return got[2]  # type: ignore[no-any-return]
    task = loop.create_task(_continue_watching(state, username))
    kept[slot] = (gen, account, task)

    def done(task: asyncio.Task[Any]) -> None:
        if kept.get(slot, (0, None, None))[2] is task:
            kept.pop(slot, None)
        if not task.cancelled() and task.exception() is None:
            if len(last) >= 256:
                last.clear()
            last[slot] = (gen, time.monotonic(), task.result(), account)

    task.add_done_callback(done)
    return await asyncio.shield(task)


async def _continue_watching(state: Any, username: str) -> tuple[list[ContinueItem], list[NextUp]]:
    """``_read_watching`` within the person's ratings level (day 36, docs/PARENTAL.md): a card whose title is above it,
    or unrated, is not offered: neither Continue watching, a next episode, nor the Library's resume names it."""
    while True:
        corrected = titlepick.generation()
        items, upcoming = await _read_watching(state, username)
        if titlepick.generation() == corrected:
            break  # else a card may still carry a title that was just corrected
    if ratings.restricted(state, username):
        keep = ratings.keeper(state, username)
        kept = [i for i in items if keep((i.display or {}).get("title_id"))]
        coming = [n for n in upcoming if keep(n.title.get("id"))]
        ratings.counted("continue", len(items) - len(kept) + len(upcoming) - len(coming))
        items, upcoming = kept, coming
    # Day 41 round 4 (desk P1): once more after the read's last per-account read (``_next_cards``' files and their
    # points, ``_hidden_from``, ``_own_download``), before the answer is shared or kept (``_watching``). ``load``
    # checked only the first rows: an account replaced while the next episode was resolved answered 200 with the
    # new account's 815 s point and 1600 s runtime on /api/playback and the Library.
    # Day 41 round 5 (desk P2): the last step, after the ratings level too, on both branches. Asked before it, an
    # account removed (its level cleared) just after the check had its restricted card answered and kept.
    await still_account(state, username, bound_generation(username))
    return items, upcoming


async def unreachable_points(state: Any, username: str, unsure: dict[int, Any],
                             torrents_of: Callable[[], Awaitable[list[dict[str, Any]] | None]]) -> set[int]:
    """Day 17 (PT-57 follow-up, docs/SECURITY.md "PT-57"): a point first saved while qBittorrent stalled
    (``provisional``) opens nothing, so it lists only while its file is open to this member by the PT-13 check
    (``media._hidden_from``). Was listed with its release path while ``/api/media/{id}`` answered 404. Asked only
    for those points (rare; the others list as ever, no qBittorrent call each), together with ``_downloading``
    (one qBittorrent read, ``QbitClient._read`` shares it). Without an answer, one on a file not known finished
    stays out. The administrator may play every file.

    Day-17 review: without an answer, one on a file qBittorrent cleared as finished lately (``_hidden_from`` reads
    ``media._finished_kept``) or inside this member's own download (``media._own_download``) lists, as it opens.
    Were dropped for the whole stall once the 5-minute memory lapsed: the hand-off card missing on the second
    screen.

    Without a VPN no download client ever answers, so each point stays provisional: while none was ever set up here
    (``grab.nothing_fetched``), one on a file that opens lists too. Was dropped: a new install's members had an empty
    Continue watching with their positions saved (docs/NEWCOMER-TEST.md, finding 10)."""
    from app.routers.media import _hidden_from, _known_finished, _own_download

    if not unsure or state.auth.is_admin(username):
        return set()
    try:
        own = await asyncio.to_thread(_own_download, state, username, [dict(r) for r in unsure.values()])
    except StaleAccount:
        raise
    except Exception as exc:  # noqa: BLE001 - a busy database: none known as theirs (fail closed)
        log.info("own downloads unreadable for Continue watching", extra={"error": repr(exc)[:200]})
        own = set()
    # Day 18: the read's one list (``_downloading`` shares it), not one ask per point; none when every point is on
    # a file ``_hidden_from`` answers without qBittorrent (so a stall's wait isn't added for them; ``...``: it asks
    # itself, as before, should one lapse meanwhile)
    asks = any(r["root_index"] == 0 and not _known_finished(state, dict(r)) for r in unsure.values())
    listed = await torrents_of() if asks else ...
    fetched_none = listed is None and await grab.nothing_fetched(state)

    async def hidden(media_id: int, row: Any) -> bool:
        stalled: list[int] = []
        if await _hidden_from(state, username, media_id, dict(row), unsure=stalled, torrents=listed):
            return True
        return bool(stalled) and media_id not in own and not fetched_none

    gone = await asyncio.gather(*(hidden(i, r) for i, r in unsure.items()))
    return {i for i, out in zip(unsure, gone, strict=True) if out}


def next_from_finish(played_at: float, hidden: bool, continuing: bool, since: float) -> bool:
    """Continue and the household review keep the same recent, visible finish behind a next card."""
    return played_at >= since and not hidden and not continuing


# Day 41 round 12 (docs/STREAMING.md "Day 41 round 12: one tie-break"): the one order of saved points, newest first,
# that Home (``_read_watching``, ``continue_window``), the Library (``library.resume_target``) and the household review
# (``library_use._episodes``) all read. Equal stamps go to the higher media id; at one stamp a point still being watched
# outranks a finish (a show moves on only by a later finish, as Home's and the Library's rules always had it). Was:
# Home moved on from the higher id of two finishes at one moment and the household review from the lowest, so Home
# recommended E3 while the review protected E2, and a stale removal pick of E3 was accepted.
NEWEST_FIRST = "ORDER BY updated_at DESC, playback.media_id DESC"


def point_rank(played_at: float | None, media_id: Any, finished: bool = False) -> tuple[float, bool, int]:
    """A saved point's place in ``NEWEST_FIRST`` (the higher ranks newer): stamp, then not finished, then media id."""
    return (played_at or 0.0, not finished, int(media_id))


WATCHING_COLUMNS = ("SELECT media.*, playback.position, playback.duration, playback.hidden, playback.provisional, "
                    "playback.updated_at AS played_at, playback.saved_by, playback.saved_from ")


def continue_candidates(conn: Any, username: str) -> tuple[list[Any], list[Any]]:
    """Read both bounded sets before checking visibility and which downloads are unfinished."""
    rows = conn.execute(
        WATCHING_COLUMNS + "FROM user_playback playback JOIN media ON media.id=playback.media_id WHERE "
        "playback.username=? AND hidden=0 AND position >= MIN(?, duration * ?) AND position < duration * ? "
        + NEWEST_FIRST + " LIMIT 50",
        (username, CONTINUE_AFTER, CONTINUE_SHARE, FINISHED_AT),
    ).fetchall()
    edge = conn.execute(
        WATCHING_COLUMNS + "FROM user_playback playback JOIN media ON media.id=playback.media_id WHERE "
        "playback.username=? AND hidden=0 AND media.root_index=0 AND position >= duration * ? "
        "AND position < duration " + NEWEST_FIRST + " LIMIT 50",
        (username, FINISHED_AT),
    ).fetchall()
    return rows, edge


def continue_window(rows: list[Any], edge: list[Any], coming: set[int], gone: set[int]) -> list[Any]:
    """Only the final 50 visible points can displace a show's next episode.

    Day 41 round 12 (desk P2): ordered by ``point_rank`` before the cut, so the last of the 50 places goes where
    Home's list and the Library's ``resume_target`` break the tie (the higher media id). Was by stamp alone (stable: an
    ordinary save ahead of a download's edge saved at the same moment), and Home sorted by media id only after the cut:
    with 49 newer films Home resumed the ordinary save (id 52), the Library the episode at the edge (53)."""
    if gone:
        rows = [r for r in rows if r["id"] not in gone]
    if not coming:
        return rows
    return sorted(rows + [r for r in edge if r["id"] in coming and r["id"] not in gone],
                  key=lambda r: point_rank(r["played_at"], r["id"]), reverse=True)[:50]


async def _read_watching(state: Any, username: str) -> tuple[list[ContinueItem], list[NextUp]]:
    from app.watch import healthier_copies, library_episodes

    since = time.time() - NEXT_UP_SECONDS
    account = bound_generation(username)

    swaps: dict[int, tuple[Any, float, float]] = {}

    def load() -> tuple[list[Any], list[Any], list[Any], list[Any]]:
        with state.db.connect() as conn:
            rows, edge = continue_candidates(conn, username)
            # Bugfinder #156 (docs/LIBRARY-HEALTH.md "Healthy copies first"): a card on a copy whose check found it
            # bad shows a healthy copy of it instead, the place carried; never fails the row.
            swaps.update(healthier_copies(conn, username, [r["id"] for r in rows]))
            # Episodes watched to the end since the oldest of those (a later finished episode moves a show on), and
            # day 16, within NEXT_UP_SECONDS (the show's next episode is listed). Was asked only when one of those
            # existed, so after the last episode watched was finished nothing said where the viewer was.
            done = conn.execute(
                WATCHING_COLUMNS + "FROM user_playback playback JOIN media ON media.id=playback.media_id WHERE "
                "playback.username=? AND duration > 0 AND position >= duration * ? AND updated_at >= ? "
                + NEWEST_FIRST + " LIMIT 500",
                (username, FINISHED_AT, min([r["played_at"] for r in (rows[-1:] + edge[-1:])] + [since])),
            ).fetchall()
            # Day 41 (user team P1, docs/EPISODES.md "Day 41: Hide takes the whole show away"): the points hidden from
            # Continue watching while unfinished, played after anything above. Hide on a show's card hides the show,
            # so an episode played before the hidden one (or a next episode after an earlier finish) never takes the
            # card's place. Was: hidden rows were left out before the one-card-per-show choice, and the show came back
            # one episode earlier. Stamped 0 (``dismiss``'s placeholder on a next episode) is no viewing: not here.
            seen = [r["played_at"] for r in (rows[-1:] + edge[-1:] + done[-1:])]
            veiled = conn.execute(
                WATCHING_COLUMNS + "FROM user_playback playback JOIN media ON media.id=playback.media_id WHERE "
                "playback.username=? AND hidden=1 AND updated_at >= ? AND updated_at > 0 AND duration > 0 "
                "AND position >= MIN(?, duration * ?) AND position < duration "
                + NEWEST_FIRST,
                (username, min(seen) if seen else time.time(), CONTINUE_AFTER, CONTINUE_SHARE),
            )
            # Day 41 round 2: shows only, chosen before any limit. A LIMIT 50 ahead of this filter let 50 newer hidden
            # films push a hidden show's point out, and the show came back one episode earlier. The rows read are
            # those hidden since the oldest point above (at most a few hundred in a family's library).
            shows = [r for r in veiled if file_identity(dict(r))[0] == "series"]
            # Day 41 round 3 (desk P1): the rows are this request's account generation's, or nothing is answered
            if not account_is(conn, state, username, account):
                raise StaleAccount()
            return rows, edge, done, shows

    rows, edge, ended, veiled = await asyncio.to_thread(load)
    torrents_of = _torrents_once(state)
    if swaps:
        # Audit #4: a healthy copy takes a bad copy's card only when this person may open it (not still downloading,
        # not another member's download, within their ratings level); otherwise the card stays on the copy as it was
        may = await _openable(state, username, [s[0] for s in swaps.values()], torrents_of)
        swaps = {k: v for k, v in swaps.items() if int(v[0]["id"]) in may}

    async def downloading() -> set[int]:
        return await _downloading(state, edge + ended, torrents_of) if edge or ended else set()

    unsure = {int(r["id"]): r for r in rows + edge + ended if r["provisional"]}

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
    # Day 41 round 3 (desk P2): the hidden points grouped by show as the finishes are, so one is described per show,
    # not each. Was a catalog lookup per hidden episode: with 400 hidden, the Library took 1.37 s (0.76 s before), made
    # 425 catalog calls (75), and its wait for the next episodes ran out, so the next-episode card was missing.
    hid = by_show(veiled)

    # Day 41 round 4 (desk P2): a special (season 0 in its file name: "S00E05", "Season 0/E03", "0x03") names no show
    # (``show`` below: no season, no key), so it is left out before its catalog lookup. Was described one by one:
    # with 60 hidden specials at 20 ms a lookup, ``latest`` walked 1.2 s, the Library's wait for the next episodes ran
    # out, and an unrelated show's next-episode card was missing. A file whose name gives no season is still asked
    # (the catalog may place it).
    def eligible(group: list[Any]) -> list[Any]:
        return [r for r in group if library_episodes(str(r["rel_path"]))[0] != 0]

    done, hid = [g for g in map(eligible, done) if g], [g for g in map(eligible, hid) if g]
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
        await asyncio.gather(*(named(r) for r in [*rows, *(group[0] for group in done + hid)]),
                             return_exceptions=True)

    coming, gone, _warmed = await asyncio.gather(
        downloading(), unreachable_points(state, username, unsure, torrents_of), warm())
    # Day 41 round 4 (desk P2): with one episode still downloading, equal stamps by media id, as the Library's
    # ``resume_target`` breaks them (was by stamp alone, so Home named E1 and the Library E2). Round 12: in
    # ``continue_window``'s ``point_rank`` order, before its cut to 50, not after.
    rows = continue_window(rows, edge, coming, gone)
    if gone or coming:
        # A download's edge is no finish either. Day 41 round 4: specials left out, as above.
        done = [g for g in map(eligible, by_show([r for r in ended if r["id"] not in gone and r["id"] not in coming]))
                if g]

    # Day 10 (U10-4): one card per show, the episode it was watched at last, and none when that one was watched to the
    # end (the show's Play then offers the next one; docs/EPISODES.md "Day 10: resuming a show"). Was every unfinished
    # episode, so an episode left behind stayed listed after later ones; web filtered its own row, the TV and phone
    # apps didn't. A special or a file with no episode number is its own card, as a film is.
    show = show_key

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

    names, ends, veils = await asyncio.gather(asyncio.gather(*(named(row) for row in rows)),
                                              asyncio.gather(*(latest(group) for group in done)),
                                              asyncio.gather(*(latest(group) for group in hid)))
    # Day 41: each show's newest hidden point. A show hidden there stays hidden until something of it is played after.
    # Round 3: ``latest`` names each group's newest point with a show key (the rows come newest first), the one the
    # per-row loop's ``max`` kept.
    hidden_at: dict[tuple[str, str], float] = {}
    for veil in veils:
        if veil is not None:
            key, row, _name = veil
            hidden_at[key] = max(hidden_at.get(key, 0.0), row["played_at"] or 0.0)
    finished: dict[tuple[str, str], tuple[Any, dict[str, Any]]] = {}
    for end in ends:
        if end is not None:
            key, row, name = end
            # Day 41 round 12: ``point_rank``, as the household review picks the finish that moves a show on
            if key not in finished or point_rank(row["played_at"], row["id"], True) > point_rank(
                    finished[key][0]["played_at"], finished[key][0]["id"], True):
                finished[key] = (row, name)
    shown: set[tuple[str, str]] = set()
    items = []
    done: set[int] = set()  # bugfinder #156: a copy already listed (its own card or a bad copy's)
    own = {int(r["id"]): r for r in rows}
    for row, name in zip(rows, names, strict=True):
        if int(row["id"]) in done:
            continue
        key = show(name)
        if key is not None:
            if key in shown or (key in finished and point_rank(finished[key][0]["played_at"], finished[key][0]["id"],
                                                               True) > point_rank(row["played_at"], row["id"])):
                continue
            # Day 41: the show's card was hidden at or after this. Round 2: at the same stamp too (``>=``), so two
            # episodes saved at one moment never bring each other back after Hide; the rows' order breaks the tie
            # (``media_id``), so Undo brings back the card that was there.
            if key in hidden_at and hidden_at[key] >= (row["played_at"] or 0.0):
                shown.add(key)
                continue
            shown.add(key)
        if (swap := swaps.get(int(row["id"]))) is not None:
            healthy = int(swap[0]["id"])
            if healthy in done:
                continue
            done.add(healthy)
            if (mine := own.get(healthy)) is not None:  # the healthy copy's own place wins; listed once
                row = mine
            else:
                items.append(ContinueItem(media=_item(swap[0]), position=swap[1], duration=swap[2] or row["duration"],
                                          display=name, played_at=row["played_at"] or 0.0, saved_from=_saved(row)))
                continue
        done.add(int(row["id"]))
        items.append(ContinueItem(media=_item(row), position=row["position"], duration=row["duration"], display=name,
                                  played_at=row["played_at"] or 0.0, saved_from=_saved(row)))
    # Day 16 (owner P0): a show whose episode watched last was watched to the end (no later point of it is listed) is
    # listed with its next episode, as ``/display``'s ``next_status`` names it (``media._next_episode``). Was nothing:
    # "you must find the show in library then find your season and remember episode". Not when that finish was
    # hidden (Hide on a next episode that isn't on the NAS hides it), nor the show's last episode (no next one).
    # Day 41: nor when the show's card was hidden at or after that finish (``hidden_at``), until something of it is
    # played after. Continue only: the household review's ``next_from_finish`` is unchanged.
    later = sorted(
        (f for key, f in finished.items() if next_from_finish(
            f[0]["played_at"] or 0.0, f[0]["hidden"], key in shown, since)
         and (key not in hidden_at or hidden_at[key] < (f[0]["played_at"] or 0.0))),
        key=lambda f: f[0]["played_at"] or 0.0, reverse=True,
    )[:NEXT_UP_SHOWS]
    upcoming: list[NextUp] = []
    if later:
        edges = {int(r["id"]) for r in edge} & (coming - gone)
        cards, upcoming = await _next_cards(state, username, later, named, edges, torrents_of)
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
    from app import health
    from app.routers.media import _finished_kept, _keep_finished, _known_finished, _own_download

    sources: dict[int, CaptionSource] = {}
    limit = asyncio.Semaphore(4)

    async def coming(row: Any, name: dict[str, Any], groups: display.SeriesGroups,
                     torrents: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, Any]:
        async with limit:
            try:
                title = await _catalog_title(state, name)
                _next, status_ = await _next_episode(state, dict(row), name, username, groups=groups,
                                                     torrents=torrents, title=title, captions=sources)
            except StaleAccount:
                raise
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
    except StaleAccount:
        raise
    except Exception as exc:  # noqa: BLE001 - the library's grouping (a busy database): the list without them
        log.info("next episodes for Continue watching failed", extra={"error": repr(exc)[:200]})
        return [], []
    if playeronly.asked():
        found = [(playeronly.settled(s) if s else s, t) for s, t in found]
    ids = sorted({int(s["media_id"]) for s, _t in found if s and s.get("media_id") is not None})
    answered = await torrents_of() is not None
    fetched_none = not answered and await grab.nothing_fetched(state)  # no VPN ever: nothing here is a download
    account = bound_generation(username)
    member = not state.auth.is_admin(username)
    off = grab.off_words() if await grab.cannot_fetch(state) else None

    def files() -> tuple[dict[int, dict[str, Any]], set[int]]:
        if not ids:
            return {}, set()
        marks = ",".join("?" * len(ids))
        with state.db.connect() as conn:
            got = {int(r["id"]): dict(r) for r in conn.execute(
                "SELECT media.*, playback.position, playback.duration, playback.hidden FROM media "  # noqa: S608
                "LEFT JOIN user_playback playback ON playback.media_id=media.id AND playback.username=? "
                f"WHERE media.id IN ({marks})", (username, *ids))}
            # Day 41 round 4 (desk P1): these points are this request's account generation's, or nothing is answered
            if not account_is(conn, state, username, account):
                raise StaleAccount()
        if answered or not member:
            return got, set()
        # Day-17 review: during a stall, the files qBittorrent cleared as finished lately or inside this member's own
        # download (rule 3 below)
        return got, _finished_kept(state, got.values()) | _own_download(state, username, got.values())

    try:
        rows, cleared = await asyncio.to_thread(files)
    except StaleAccount:
        raise  # day 41 round 4: 401, never the list without its next cards
    except Exception as exc:  # noqa: BLE001 - a busy database: no playable next cards this read, the rest stands
        log.info("next episode files for Continue watching failed", extra={"error": repr(exc)[:200]})
        rows, cleared = {}, set()
    if answered:  # day-17 review: a ready next episode is a finished sighting (a stall then keeps its card)
        _keep_finished(state, [r for s, _t in found if s and s.get("state") == "ready" and s.get("media_id")
                               is not None and (r := rows.get(int(s["media_id"]))) and r["root_index"] == 0])
    verified = {mid: prior for mid, (prior, stamp) in sources.items()
                if mid in rows and not rows[mid]["hidden"] and (answered or rows[mid]["root_index"] != 0)
                and _caption_stamp(rows[mid]) == stamp}
    worker = health.service(state).captions
    evidence = await worker.status(username, verified) if verified and worker else {}
    cards: list[ContinueItem] = []
    upcoming: list[NextUp] = []

    async def card(row: Any, name: dict[str, Any], status_: dict[str, Any], title: Any) -> None:
        at = row["played_at"] or 0.0
        if status_.get("media_id") is not None:
            other = rows.get(int(status_["media_id"]))
            if other is None or other["hidden"]:
                return
            if (not answered and other["root_index"] == 0 and not _known_finished(state, other) and member
                    and int(other["id"]) not in cleared and not fetched_none):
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
            captions = {k: status_[k] for k in ("subtitle_ready", "subtitle_language") if k in status_}
            mid = int(other["id"])
            if mid in verified and worker:
                worker.offer(mid, username, verified[mid], title_id=shown.get("title_id"), verified=sources[mid][1])
                captions.update(evidence.get(mid, {}))
            cards.append(ContinueItem(**captions, media=_item(other), position=position, duration=duration,
                                      display=shown,
                                      played_at=at, up_next={
                                          **{k: status_.get(k) for k in ("season", "episode", "state", "progress",
                                                                         "released")},
                                          **captions, "episode_title": episode, "words": words, "status_words": said}))
        elif title is not None:
            words, said = _next_words(status_, episode := _episode_title(status_, None))
            upcoming.append(NextUp(
                title={**title.model_dump(exclude={"episodes"}), "episodes": []}, show=title.title,
                season=int(status_["season"]), episode=int(status_["episode"]), episode_title=episode,
                state=str(status_["state"]), progress=status_.get("progress"),
                released=str(status_.get("released") or ""), words=words, status_words=said,
                no_vpn=off if status_["state"] == "missing" else None,
                after_media_id=int(row["id"]), played_at=at, display=name))

    for (row, name), (status_, title) in zip(later, found, strict=True):
        if not status_:
            continue  # the show's last episode (or its lookup failed): nothing is coming
        try:
            await card(row, name, status_, title)
        except StaleAccount:
            raise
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
        try:
            picked = conn.execute("SELECT audio, subtitle FROM user_tracks WHERE username=? AND media_id=?",
                                  (session.username, media_id)).fetchone()
        except sqlite3.Error:
            picked = None  # day 28 round 2: never fails the resume point; the language rule picks instead
        point = _kept_point(state, conn, session.username, media_id, session.generation)
        if point is None:  # bugfinder #87: a copy never played here starts at the title's other copy's place
            point = shared_point(conn, session.username, media_id)
        if point is None:  # bugfinder #156: a healthy copy starts at the place in a bad copy of it, carried
            from app.watch import carried_point

            point = carried_point(conn, session.username, media_id)
    position, duration, updated_at = point or (0, 0, 0)
    # Day 28 round 2 (the lead: a hand-off or resume carries that playback's exact audio and subtitles, films too): what
    # this account picked in this file on any screen. The language rule is for a fresh start only.
    tracks = {"audio": json.loads(picked["audio"]) if picked["audio"] else None,
              "subtitle": _subtitle_kept(picked["subtitle"])} if picked and (picked["audio"] or picked["subtitle"]) \
        else None  # bugfinder #156 1b: a row holding only "Use again" picked no tracks
    return {"position": position, "duration": duration, "updated_at": updated_at, "server_time": time.time(),
            **({"tracks": tracks} if tracks else {})}


@router.put("/{media_id}/tracks", status_code=204, response_class=Response, dependencies=[MemberMedia])
def choose_tracks(media_id: int, body: TrackChoice, state: StateDep, session: CsrfDep) -> Response:
    """Day 28 round 2: the soundtrack and/or subtitles this account picked in this file, for its other screens'
    hand-off and resume. Only this account's; a field left out keeps what was kept."""
    if channels.marked(session.username, session.digest, media_id):
        return Response(status_code=204)  # bugfinder #257: a channel's play keeps no picks (docs/CHANNELS.md)
    audio = json.dumps(body.audio.model_dump()) if body.audio else None
    # Day 30: the nudge only when there is one, so a pick without reads back as it was sent
    subtitle = json.dumps(body.subtitle.model_dump(exclude=set() if body.subtitle.shift else {"shift"})) \
        if isinstance(body.subtitle, TrackSubtitle) else body.subtitle
    with state.db.connect() as conn:
        if conn.execute("SELECT id FROM media WHERE id=?", (media_id,)).fetchone() is None:
            raise HTTPException(404, "Media not found")
    keep_tracks(state.db, session.username, media_id, audio, subtitle,
                owner=(session.username == state.settings.admin_username, session.generation), order=body.order())
    return Response(status_code=204)


def keep_tracks(db: Any, username: str, media_id: int, audio: str | None, subtitle: str | None, *,
                owner: tuple[bool, int], before: float | None = None, order: tuple[str, int] | None = None) -> bool:
    """This account's picks in this file (JSON, or "off"; None keeps what was kept). Day 30 round 4: also the found
    track after the administrator's Find from the player (``media._find_track``). Blocking.

    Day 41 round 4 (the class audit): ``owner`` (administrator, account generation) writes only while that
    generation's account exists, in the same statement, as a save does (``_write_point``). Was by name alone: a pick
    sent by a request let in before the account was removed landed on the account made again under its name. The
    administrator has no ``users`` row and is always written. Day 41 round 5 (desk): ``owner`` is required; a default
    that skipped the check let a new caller write by name alone.

    Batch 7: ``order`` (screen, number) is that screen's pick number (``_picks``). Lower than one the screen already
    landed, the subtitle is left as it is; when that screen wrote last, its numbers decide and ``before`` is not used.
    Whether anything was written."""
    if subtitle is None:
        return _write_tracks(db, username, media_id, audio, None, owner=owner, before=before)
    key, tick = (username, media_id), time.monotonic()
    with _picks_lock:  # the check, the write and the record together: a pick landing between can't be overwritten
        kept = _picks.get(key)
        if kept is not None and tick - kept.at >= PICK_MEMORY_S:
            kept = None
        if order is not None and kept is not None:
            if order[1] <= kept.screens.get(order[0], 0):
                # A later pick from this screen landed first: it stands
                return _write_tracks(db, username, media_id, audio, None, owner=owner) if audio else False
            if kept.last == order[0]:
                before = None
        if not _write_tracks(db, username, media_id, audio, subtitle, owner=owner, before=before):
            return False
        if kept is None:
            kept = _picks[key] = _Picks()
        kept.last, kept.at = order[0] if order else None, tick
        if order is not None:
            kept.screens.pop(order[0], None)
            kept.screens[order[0]] = order[1]
            while len(kept.screens) > _PICK_SCREENS_MAX:
                del kept.screens[next(iter(kept.screens))]
        if len(_picks) > _PICKS_MAX:
            stale = [k for k, v in _picks.items() if tick - v.at >= PICK_MEMORY_S]
            for old in stale or list(_picks)[:len(_picks) // 4]:
                _picks.pop(old, None)
        return True


def _write_tracks(db: Any, username: str, media_id: int, audio: str | None, subtitle: str | None, *,
                  owner: tuple[bool, int], before: float | None = None) -> bool:
    admin, generation = owner
    now = time.time()
    # Only Find consumes this clock. Advance it on every subtitle choice
    # (including Off again), never on an unrelated soundtrack change.
    with db.connect() as conn:
        return conn.execute(
            "INSERT INTO user_tracks(username, media_id, audio, subtitle, updated_at) SELECT ?,?,?,?,? "
            "WHERE ? OR EXISTS (SELECT 1 FROM users u WHERE u.username=? AND u.generation=?) "
            "ON CONFLICT(username, media_id) DO UPDATE SET audio=COALESCE(excluded.audio, user_tracks.audio), "
            "subtitle=COALESCE(excluded.subtitle, user_tracks.subtitle), "
            "updated_at=CASE WHEN excluded.subtitle IS NULL THEN user_tracks.updated_at ELSE excluded.updated_at END "
            # Bugfinder #40: a pick stamped later than now (before a host clock step back) doesn't hold Find's out
            "WHERE ? IS NULL OR user_tracks.updated_at < ? OR user_tracks.updated_at > ?",
            (username, media_id, audio, subtitle, now if subtitle is not None else 0,
             1 if admin else 0, username, generation, before, before, now)).rowcount > 0


@router.get("/{media_id}/copies", dependencies=[MemberMedia])
async def switch_copies(media_id: int, state: StateDep, session: SessionDep, at: float = 0.0) -> dict[str, Any]:
    """Switch copy (bugfinder #156 1b, docs/LIBRARY-HEALTH.md "Switch copy"): the other copies of this title the player
    may change to at ``at`` seconds (healthy, same sound, fully downloaded, biggest first, each with its own second
    and the library item the player opens),
    and the server's own evidence about this one: ``no_sound``, ``short`` (a complete film >10% shorter than its
    catalog runtime and than another copy; an unknown runtime is never short) and ``kept`` (this account chose it).
    The player decides from these plus what it sees itself; nothing here prompts. Never fails the player: an
    unreadable answer is no copies and no evidence."""
    from app.watch import SHORT_SHARE
    from app.watch import switch_copies as find

    empty: dict[str, Any] = {"copies": [], "reasons": [], "kept": False}
    at = min(max(float(at), 0.0), 1e6) if math.isfinite(at) else 0.0

    def read() -> tuple[list[dict[str, Any]], dict[str, Any], Any]:
        with state.db.connect() as conn:
            here = conn.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
            return (*find(conn, session.username, media_id, at), dict(here) if here else None)

    try:
        copies, known, here = await asyncio.to_thread(read)
        length, others = known["length"], [o for o in known["others"] if o]
        short = False
        if here is not None and length and others and max(others) * SHORT_SHARE > length:
            runtime = await _catalog_runtime(state, here)
            short = bool(runtime and runtime * SHORT_SHARE > length)
        if short and known.get("longer"):
            # Audit #6: the copy run longer that makes this one "cut short" is the one to offer (was always left out:
            # over 1/SHORT_SHARE as long is past carry_place's CARRY_SPREAD)
            copies = sorted(copies + known["longer"], key=lambda c: c["media"].get("size") or 0, reverse=True)
        # Review: only copies this member may open (media_access's own rules: PT-14, and audit #4 the ratings level),
        # also when qBittorrent didn't answer (``_downloading`` then drops nothing; ``_hidden_from`` keeps the stall
        # rule). A copy still downloading is never offered.
        may = await _openable(state, session.username, [c["media"] for c in copies])
        copies = [c for c in copies if int(c["media"]["id"]) in may]
    except Exception as exc:  # noqa: BLE001 - the player plays on without the offer
        log.info("switch copy: copies unreadable", extra={"media_id": media_id, "error": repr(exc)[:200]})
        return empty
    reasons = ["no_sound"] if known["no_sound"] else []
    if short or known["truncated"]:
        reasons.append("short")  # shorter than its runtime and another copy, or the check found the file cut off
    return {"copies": [{"id": int(c["media"]["id"]), "at": round(float(c["position"]), 1), "duration": c["duration"],
                        "size": c["media"].get("size"), "name_only": bool(c.get("name_only")),
                        "media": _item(c["media"]).model_dump()} for c in copies],
            "reasons": reasons, "kept": bool(known["kept"])}


async def _openable(state: Any, username: str, rows: list[dict[str, Any]],
                    torrents_of: Callable[[], Awaitable[list[dict[str, Any]] | None]] | None = None) -> set[int]:
    """The ids among these copies (media rows) this person may be handed in place of another: not still downloading
    (``_downloading``), and for a member not hidden from them (``media._hidden_from``, media_access's PT-14 rule:
    another member's unfinished download) and, with a ratings level, within it (``media.within_level``). Audit #4:
    Continue watching's healthy copy and Switch copy offered copies media_access then refused (404, 403), with their
    names and sizes."""
    from app.routers.media import _hidden_from, within_level

    if not rows:
        return set()
    once = torrents_of or _torrents_once(state)
    ok = {int(r["id"]): dict(r) for r in rows}
    busy = await _downloading(state, list(ok.values()), once)
    ok = {i: r for i, r in ok.items() if i not in busy}
    if ok and not state.auth.is_admin(username):
        listed = await once()
        shut = await asyncio.gather(*(_hidden_from(state, username, i, r, torrents=listed) for i, r in ok.items()))
        ok = {i: r for (i, r), hidden in zip(ok.items(), shut, strict=True) if not hidden}
    if ok and ratings.restricted(state, username):
        async def fits(row: dict[str, Any]) -> bool:
            try:
                await within_level(state, username, row)
            except HTTPException:
                return False
            return True

        allowed = await asyncio.gather(*(fits(r) for r in ok.values()))
        ok = {i: r for (i, r), yes in zip(ok.items(), allowed, strict=True) if yes}
    return set(ok)


async def _catalog_runtime(state: Any, row: dict[str, Any]) -> float | None:
    """A film's runtime in seconds from the catalog, else None (an episode, an unknown title, a slow catalog)."""
    from app.releases import runtime_minutes
    from app.routers.library import resolve_title

    try:
        kind, name, year = file_identity(row)
        if kind != "movie":
            return None
        title = await asyncio.wait_for(resolve_title(state, kind, name, year, cached_titles(state)), 10)
        minutes = runtime_minutes(getattr(title, "runtime", "") or "", "movie") if title else None
        return float(minutes) * 60 if minutes else None
    except Exception as exc:  # noqa: BLE001 - unknown runtime: never short
        log.info("switch copy: runtime unknown", extra={"media_id": row.get("id"), "error": repr(exc)[:200]})
        return None


class CopyKept(BaseModel):
    kept: bool = True
    passed: bool = False  # Switch copy: this account switched away from this copy (Play passes it over from now on)


@router.put("/{media_id}/copy-kept", status_code=204, response_class=Response, dependencies=[MemberMedia])
def keep_copy(media_id: int, body: CopyKept, state: StateDep, session: CsrfDep) -> Response:
    """"Use again" (bugfinder #156 1b): this account keeps this copy of the title; the player stops offering another
    unless it sees fresh evidence, and Play no longer passes it over. ``kept: false`` forgets it; with ``passed``
    (Switch copy) this account switched away from it, so its Play, Continue watching and TV list take another copy of
    the title (``watch.bad_copies``). Only this account's, with the generation guard."""
    admin, generation = session.username == state.settings.admin_username, session.generation
    with state.db.connect() as conn:
        if conn.execute("SELECT id FROM media WHERE id=?", (media_id,)).fetchone() is None:
            raise HTTPException(404, "Media not found")
        conn.execute(
            "INSERT INTO user_tracks(username, media_id, updated_at, copy_kept, copy_passed) SELECT ?,?,0,?,? "
            "WHERE ? OR EXISTS (SELECT 1 FROM users u WHERE u.username=? AND u.generation=?) "
            "ON CONFLICT(username, media_id) DO UPDATE SET copy_kept=excluded.copy_kept, "
            "copy_passed=excluded.copy_passed",
            (session.username, media_id, time.time() if body.kept else None,
             time.time() if body.passed and not body.kept else None, 1 if admin else 0, session.username, generation))
    return Response(status_code=204)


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
    if channels.marked(session.username, session.digest, media_id):
        # Bugfinder #257 (docs/CHANNELS.md): this sign-in plays this file on a TV channel, which never touches a place
        log.info("a channel's place was not written", extra={"media_id": media_id})
        return Response(status_code=204)
    now = time.time()
    offset = now - time.monotonic()  # bugfinder #40 R2: saves.clock_offset() at the stamp, with the point
    updated_at = min(body.observed_at or now, now)
    point = _finish_point(state, media_id, body.position, body.duration)  # day 17: at the credits is finished
    with state.db.connect() as conn:
        if conn.execute("SELECT id FROM media WHERE id=?", (media_id,)).fetchone() is None:
            raise HTTPException(404, "Media not found")
        if body.awake is not None:  # #110: noted in the background, whatever the point does below (app/asleep.py)
            asleep.note(state, session.username, session.generation, media_id, body.position, updated_at,
                        body.awake.ago, body.awake.chain, body.awake.asked)
        # #284 round 1: the mark counts only on a save at the start (a late or odd one further on is an ordinary save),
        # and its point is still read, for _kept_point's account check (StaleAccount) and _passed_by
        start_over = body.start_over and point <= START_OVER_AT
        kept = None if point >= _continue_line(body.duration) else _kept_point(state, conn, session.username, media_id,
                                                                            session.generation)
        if kept is None and point < _continue_line(body.duration) and not start_over:
            # Bugfinder #87 round 1 (M1): a copy never played here guards the title's shared place, so a few seconds
            # on another copy of it (Start over, an old client, a resume that failed) never replace a long place
            kept = shared_point(conn, session.username, media_id, body.duration)
        if _passed_by(state, conn, session, media_id, point, updated_at, kept):
            log.info("an unchanged place kept the newer one saved on another screen",
                     extra={"media_id": media_id, "sent": round(point, 1)})
            return Response(status_code=204)
    # Bugfinder #40: a kept point stamped later than now was saved before a host clock step back, so long ago here
    fell = False
    if (not start_over and kept is not None and kept[0] > point and continuing_at(kept[0], kept[1])
            and (kept[2] < updated_at - SEEK_BACK or kept[2] > now
                 or (fell := _fell_to_start(state, session.username, session.generation, media_id, session.digest,
                                            point, updated_at)))
            and not _started_over(state, session.username, media_id, point, updated_at, session.generation)):
        # Day 30 (docs/STREAMING.md "Day 30: a short play keeps the place"): a play short of the Continue watching
        # line never replaces a point on it further on, saved over SEEK_BACK earlier (a seek back to the opening in the
        # same viewing follows a save moments before); once it has played START_OVER_RUN on, it does (a start over).
        # #204: nor does a fall to the opening from the sign-in that saved a point on the line moments before
        log.info("a fall to the start kept the resume point" if fell else "a short play kept the earlier resume point",
                 extra={"media_id": media_id, "kept": round(kept[0], 1), "sent": round(point, 1)})
        return Response(status_code=204)
    _held_here(state, session.username, session.generation, media_id, session.digest, point, body.duration,
               updated_at)
    params = (session.username, media_id, point, body.duration, updated_at, 0 if sure else 1, session.digest,
              session.username, 1 if session.username == state.settings.admin_username else 0, session.username)
    # Day 41: the account generation beside the params (which stay ten, as an earlier image reads them): a write
    # commits only while that generation's account exists, and replay ranks a later generation's point first
    record = {"key": [session.username, media_id], "position": point, "duration": body.duration,
              "updated_at": updated_at, "params": list(params), "generation": session.generation, "offset": offset}

    # Day 22 (docs/STREAMING.md "Day 22: server", item 2): written by the server's save writer (app/saves.py). The save
    # answers once its point is written or after saves.ANSWER_WAIT; a point still waiting (a root-disk stall held the
    # write lock: 5.8-13 s in production) is read back from memory and written as soon as the disk lets it. Was: the
    # save waited for the lock up to SAVE_WAIT_MS and then answered 503 (D10-2), and the player sent nothing newer
    # meanwhile, so the NAS's point fell seconds behind the screen.
    # Day 23 (the promise-5 gate): the early answer only for a point in the journal, which a restart replays. One that
    # couldn't be journaled waits for its write as before day 22: up to SAVE_WAIT_MS, then the 503 (the player resends).
    # Day-23 review (SHOULD-3): the journal's append counts in the same ANSWER_WAIT (it is bounded by it, ``submit``).
    # CI 3850 (docs/notes/saves/late-journal.md): a line that lands after ANSWER_WAIT also answers the save
    # (``wait_kept``: written or journaled, whichever comes first). The 503 is only for a journal that really failed.
    if (layer := getattr(state, "_greedy", None)) is not None:  # day 27: app/greedy.py's next-episode warm
        layer.progress(session.username, media_id, point, body.duration)
    started = time.monotonic()
    saved = _saves(state).submit((session.username, media_id), _rebuilt(record), record)
    left = max(0.0, saves.ANSWER_WAIT - (time.monotonic() - started))
    if not saved.wait(left) and not saved.journaled and not saved.wait_kept(SAVE_WAIT_MS / 1000):
        log.warning("resume point not saved yet: the database stayed busy and the journal failed",
                    extra={"media_id": media_id})
        return _disk_busy(request)
    if saved.written.is_set() and saved.error is not None:
        raise saved.error  # not the disk being busy (that is tried again): an error, as before
    # Notify background services AFTER SQLite commit so ReadyAhead reads the committed >=50% position.
    if saved.written.is_set() and (ahead := getattr(state, "_ready_ahead", None)) is not None:
        ahead.progress(session.username, media_id, point, body.duration)
    if saved.written.is_set():
        from app.watch import note_played_again

        try:  # day 38, lead's M3: playing a title again ends Back's keep of its download (never fails the save)
            note_played_again(state, session.username, media_id, updated_at, session.generation)
        except Exception:  # noqa: BLE001
            log.warning("could not check the save against Back's keeps", exc_info=True)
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
        # Replay chooses the newest point before writing it. Reject a corrupt record here so
        # it cannot evict a good one and then write a different position or fail SQLite binding.
        media_id, provisional, digest = params[1], params[5], params[6]
        if (not username or type(media_id) is not int or not 0 < media_id < 2**63
                or type(provisional) is not int or provisional not in (0, 1)
                or (digest is not None and not isinstance(digest, str))):
            raise ValueError("invalid resume point parameters")
        username.encode()  # SQLite text bindings require valid UTF-8
        if digest is not None:
            digest.encode()
        values = [record["position"], record["duration"], record["updated_at"]]
        if params[2:5] != values or values[2] is None:
            raise ValueError("inconsistent resume point")
        PlaybackPosition.model_validate(
            {"position": values[0], "duration": values[1], "observed_at": values[2]}, strict=True,
        )
        params[8] = 1 if username == admin_username else 0
    # Day 41: the account generation the point belongs to; a record from before it has none and is generation 0, as
    # every account made before it is (so it still replays for its account)
    generation = record.get("generation", 0)
    if type(generation) is not int or not 0 <= generation < 2**63:
        raise ValueError("invalid account generation")
    point = (*params, generation)
    # Bugfinder #40 R2: the clock offset at the stamp (``saves.Point.offset``); a record from before it has none
    offset = record.get("offset")
    if offset is not None and (type(offset) not in (int, float) or not math.isfinite(offset)):
        raise ValueError("invalid clock offset")

    def write(conn: sqlite3.Connection) -> None:
        conn.execute(f"PRAGMA busy_timeout={SAVE_WAIT_MS}")
        _write_point(conn, (*point, made.offset))
        tidy_copy_points(conn, point[0], point[1])  # bugfinder #87: one place per title kept in two copies

    made = saves.Point(float(record["position"]), float(record["duration"]), float(record["updated_at"]), write,
                       generation=generation, offset=None if offset is None else float(offset))
    return made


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
    (D10-2). Bugfinder #40 (docs/STREAMING.md "December 23: a clock step back"): except a row stamped later than now,
    taken here at the write: it was stamped before the host clock stepped back, and was refusing every save until the
    clock passed it (an hour after a 1 h step). Both sides are ranked, as ``saves.Saves._older`` ranks them: a point
    stamped later than now (queued before the step, written after it) doesn't replace a row stamped by the stepped
    clock either, except Hide's 0 placeholder. R2: each stamp is ranked on today's clock (``saves.on_today``): the
    point's, already moved by its own offset (``Point.stamp``), and the row's, by ``clock_offset``, the offset it was
    stamped with, both taken here, as the statement runs (a step while the disk held the point counts). So a save held
    by the disk across a small step back still replaces the row saved before it, and a point stamped before the step
    still doesn't replace a save stamped after it. ``params``: the statement's 11 values, then the point's clock
    offset (``Point.offset``; left out or None: a journal line from before R2, as stamped)."""
    # Watching again after removing it from Continue watching brings it back.
    # Day 20 (Pick up here): with the sign-in that saved it and that sign-in's name, in the same statement
    # Day-22 review (NIT-8): only for an account that still exists (the administrator has no ``users`` row): a point
    # still waiting for the disk when its account was removed wrote a row the removal had just cleared.
    # Day 41 (docs/SECURITY.md "Day 41: a queued save belongs to one account's lifetime"): and only for the account
    # generation that saved it: a name removed and made again during the stall gets nothing of the old account's.
    params, offset = params[:11], (params[11] if len(params) > 11 else None)
    now = time.time()
    today = saves.clock_offset()
    # the point's stamp on today's clock (``Point.stamp``), and the offset it is then on: today's once a step back
    # moved it, else its own
    stamp = saves.on_today(float(params[4]), offset, today)
    kept = None if offset is None else (today if saves.step_back(offset, today) else offset)
    row = saves.sql_on_today("user_playback", "?14")
    conn.execute(
        "INSERT INTO user_playback(username,media_id,position,duration,updated_at,provisional,clock_offset,saved_by,"  # noqa: S608
        "saved_from) SELECT ?,?,?,?,?,?,?,s.rowid,COALESCE(s.client, s.kind) FROM (SELECT 1) "
        "LEFT JOIN sessions s ON s.token_hash=? AND s.username=? "
        "WHERE ? OR EXISTS (SELECT 1 FROM users u WHERE u.username=? AND u.generation=?) "
        "ON CONFLICT(username,media_id) DO UPDATE SET position=excluded.position, duration=excluded.duration, "
        "updated_at=excluded.updated_at, clock_offset=excluded.clock_offset, saved_by=excluded.saved_by, "
        "saved_from=excluded.saved_from, hidden=CASE WHEN abs(excluded.position-user_playback.position) > 30 "
        "THEN 0 ELSE user_playback.hidden END, "
        # Hide's 0:00 placeholder (duration 0) counted for nothing, so a save onto it is a new point (PT-57)
        "provisional=CASE WHEN excluded.provisional=0 OR (user_playback.provisional=0 AND "
        f"user_playback.duration > 0) THEN 0 ELSE 1 END WHERE (excluded.updated_at >= {row} OR {row} > ?13) "
        f"AND (excluded.updated_at <= ?13 OR {row} <= 0 OR {row} > ?13)",
        (*params[:4], stamp, params[5], kept, *params[6:], now, today),
    )


def _set_hidden(media_id: int, hidden: int, request: Request, state: StateDep, username: str, what: str,
                add: bool = False, *, generation: int) -> Response:
    """Day 11 (docs/STREAMING.md "Day 11: server"): dismiss and restore wait out a stalled disk as a resume save does
    (SAVE_WAIT_MS for the write lock, not the pool's 5 s), and past it answer the save's 503 with the disk-busy words.
    Was the pool's 5 s and then a 500 with a traceback (``database is locked``) for what was a slow disk. One
    autocommit statement: a 503 means nothing changed."""
    started = time.monotonic()
    # Day 22: a save of this point still being written goes first (it would bring a hidden title back after this).
    # Day 41 (docs/REVISION-2026-12-13.md finding 4): and when it hasn't landed within the wait, nothing changes: the
    # same 503 as a held lock. Was: the False was ignored, Hide answered 204 on a free database, and the save landed
    # after it with ``hidden`` 0 (a point over 30 s on), so the dismissed title came back.
    # Day 41: only this account generation's save; a removed account's of the same name writes nothing
    # (``_write_point``)
    if not _saves(state).settle((username, media_id), SAVE_WAIT_MS / 1000, generation):
        log.warning("continue-watching change not saved: a save of the point is still waiting for the disk",
                    extra={"change": what, "waited_s": round(time.monotonic() - started, 1), "media_id": media_id})
        return _disk_busy(request)
    # Day-22 review (NIT-5): the settle and the lock wait share one SAVE_WAIT_MS (was each its own: up to twice)
    left_ms = max(0, SAVE_WAIT_MS - int((time.monotonic() - started) * 1000))
    # Day 41 review: the change itself is for this account generation only, in the same statement (as
    # ``_write_point``'s). Was checked at the settle and then written by name: a request held there while the name
    # was removed and made again flipped the new account's flag, or gave it a hidden placeholder. The administrator
    # has no ``users`` row and is always written, as before. Another generation's request changes nothing (204).
    owner = (1 if username == state.settings.admin_username else 0, username, generation)
    try:
        with state.db.connect() as conn:
            conn.execute(f"PRAGMA busy_timeout={left_ms}")
            if add:  # day 16 (``dismiss``): a hidden point at 0:00, stamped 0 so any save of the file is newer
                conn.execute("INSERT INTO user_playback(username,media_id,position,duration,updated_at,hidden) "
                             "SELECT ?, id, 0, 0, 0, 1 FROM media WHERE id=? "
                             "AND (? OR EXISTS (SELECT 1 FROM users u WHERE u.username=? AND u.generation=?)) "
                             "ON CONFLICT(username,media_id) DO UPDATE SET hidden=1", (username, media_id, *owner))
            else:
                conn.execute("UPDATE user_playback SET hidden=? WHERE username=? AND media_id=? "
                             "AND (? OR EXISTS (SELECT 1 FROM users u WHERE u.username=? AND u.generation=?))",
                             (hidden, username, media_id, *owner))
    except sqlite3.OperationalError as exc:
        if not busy_error(exc):
            raise
        log.warning("continue-watching change not saved: the database stayed busy",
                    extra={"change": what, "waited_s": round(time.monotonic() - started, 1), "media_id": media_id})
        return _disk_busy(request)
    if hidden:
        try:  # #110: a hidden card takes its "Go back" with it (the rows naming this file)
            asleep.clear(state, username, media_id)
        except Exception:  # noqa: BLE001 - the hide stands
            log.info("could not clear the Go back offer of a hidden card", exc_info=True)
    _forget(state, username)
    return Response(status_code=204)


def _disk_busy(request: Request) -> JSONResponse:
    """The retryable 503 with the disk-busy words (D10-2, day 11): nothing changed, the app tries again."""
    request.state.refusal = "disk"  # day 26: the 503's access line
    return JSONResponse({"detail": DISK_BUSY, "retry_after": DISK_BUSY_RETRY_SECONDS, "reason": "disk",
                         "request_id": getattr(request.state, "request_id", None)},
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        headers={"Retry-After": str(DISK_BUSY_RETRY_SECONDS)})


def _has_point(state: Any, username: str, media_id: int, generation: int | None = None) -> bool:
    """Whether this account has a point in the file. Day 41 round 5 (the re-audit): asked for the request's account
    generation (StaleAccount, 401, once it was removed meanwhile), so Hide never picks its way by the new account's
    rows; ``_set_hidden`` writes for that generation only."""
    with state.db.connect() as conn:
        found = conn.execute("SELECT 1 FROM user_playback WHERE username=? AND media_id=?",
                             (username, media_id)).fetchone() is not None
        if not account_is(conn, state, username, generation):
            raise StaleAccount()
        return found


@router.delete("/{media_id}", status_code=204, response_class=Response)
async def dismiss(media_id: int, request: Request, state: StateDep, session: CsrfDep) -> Response:
    """Remove a title from Continue watching. The resume position is kept for the player.

    Day 16 (docs/EPISODES.md "Day 16: the next episode in Continue watching"): a show's next episode is listed at 0:00
    with no point of its own; hiding it (from any app: the installed ones send this for every card) stores a hidden
    point at 0:00, which keeps that card away until the file is watched past 30 s (``save``'s rule). Only for a file
    this account may reach (PT-13: a point opens a file still downloading to its account, ``media._member_of``); any
    other id changes nothing and answers the same 204 as before. Day 17 (PT-57): that placeholder opens nothing itself
    (``_member_of`` skips duration 0); one stored while qBittorrent stalled kept another account's download open."""
    if await asyncio.to_thread(_has_point, state, session.username, media_id, session.generation):
        return await asyncio.to_thread(_set_hidden, media_id, 1, request, state, session.username, "dismiss",
                                     generation=session.generation)
    try:
        await media_access(media_id, state, session)
    except HTTPException:
        return Response(status_code=204)
    return await asyncio.to_thread(_set_hidden, media_id, 1, request, state, session.username, "dismiss", True,
                                 generation=session.generation)


@router.post("/{media_id}/restore", status_code=204, response_class=Response)
def restore(media_id: int, request: Request, state: StateDep, session: CsrfDep) -> Response:
    """Undo for dismiss(): list the title in Continue watching again."""
    return _set_hidden(media_id, 0, request, state, session.username, "restore", generation=session.generation)
