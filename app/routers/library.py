"""A title-based view of local media and explicit plans to complete a series."""

from __future__ import annotations

import asyncio
import functools
import logging
import re
import time
import weakref
from collections.abc import Callable, Collection
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field

from app import family, freefilms, grab, health, playeronly, ratings, titleindex, titlepick
from app.attribution import REMOVED_ACCOUNT, Attribution
from app.deps import AdminCsrfDep, SessionDep, StateDep
from app.entertainment import Title, hearing, name_has, near_name
from app.indexer import ForgetRefused
from app.providers import ProviderError
from app.qbit import QbitError
from app.releases import GOOD_SEEDERS, Match, match_release, normalize
from app.routers.media import _hidden_from, _item, _member_name, download_progress
from app.watch import (
    _SEASON_DIR,
    availability,
    bad_copies,
    catalog_episodes,
    healthy_first,
    library_episodes,
    library_path,
    row_match,
    show_name,
    target_for,
)

router = APIRouter(prefix="/api/library", tags=["library"])
log = logging.getLogger(__name__)
# Day 30 (docs/PLAY-NOW.md "Day 30: clean suggestions"): "s02ep4" too, as watch._FILE_SE reads it; such a file was
# typed a film under its raw name ("<Show> s02ep4 · Movie" in search).
MARKER = re.compile(r"(?i)(?:\bs\d{1,2}[ ._-]*ep?\d{1,3}|\b\d{1,2}x\d{2,3}|\bseason[ ._-]*\d+)")
QUALITY = re.compile(r"(?i)\b(?:\d{3,4}p|bluray|web[ ._-]*dl|webrip|hdtv|remastered|x26[45]|h26[45])\b")
YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
PROBE_ACCOUNT = re.compile(r"(?:postdeploy-)?probe-")  # the team's measuring accounts: never in the "Added by" filter
LOOKUP_SECONDS = 15.0  # longest wait for one release lookup in a completion plan
PLAN_SECONDS = 45.0  # the whole plan; lookups not started by then are left for "check again"
NAME_SECONDS = 2.0  # a member's catalog name for another account's download (PT-93), else its parsed name
# Day 28 (docs/CATALOG.md "Day 28: your library never waits on the catalog"): one Library read waits at most this, all
# its title lookups together, for the catalog to name files it hasn't named yet. Each lookup waited up to 8 s, four at a
# time, so five unnamed films held every Library read and the search box's library results 16 s on a slow catalog.
# A lookup still out carries on (``title_lookup``) and names its files on the next read; till then they show by name.
LIBRARY_TITLE_SECONDS = 1.0
# Round 2 (the desk's review): the library's title lookups in flight at once, every read's together (one cap per event
# loop, ``_slots``). They share the catalog's 6 fetch slots with search and Get & play, so they never take more than 2.
LOOKUPS_AT_ONCE = 2
LOOKUP_WAIT = 8.0  # one catalog call of a title lookup
# Round 2: a lookup the catalog didn't answer (a timeout, a failed fetch) stores nothing and is next tried after
# RETRY_FIRST s, doubling to RETRY_MAX (``state._title_retry``, in memory); only the catalog's real "no match" stores
# the hour-long miss, and a stored title id is never overwritten by one.
RETRY_FIRST = 30.0
RETRY_MAX = 300.0
# (state, kind:name:year) -> its title lookup in flight, so the next read joins it instead of asking again. The library
# is every member's (household): the same lookups whoever reads it and whatever they type (SECURITY.md "Day 28").
_lookups: dict[tuple[int, str], asyncio.Task[Title | None]] = {}
_slots: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = weakref.WeakKeyDictionary()


def _now() -> float:  # the retry clock (a test's injected one)
    return time.monotonic()


def _split_year(name: str) -> tuple[str, str]:
    """Title and release year. The year is the last plausible year before the release tags, so a
    number that belongs to the title stays in it: "Glass Meridian 2049 2017" → ("Glass Meridian 2049",
    "2017"), "Silver Harbour 1968", "1917 2019", and "Glass Meridian 2049 1080p" (2049 is no
    release year yet)."""
    tags = QUALITY.search(name)
    head = name[: tags.start()] if tags else name
    latest = datetime.now(timezone.utc).year + 1
    years = [m for m in YEAR.finditer(head) if int(m.group()) <= latest and head[: m.start()].strip(" ([-_")]
    if years:
        return head[: years[-1].start()], years[-1].group()
    later = next((m for m in YEAR.finditer(name, len(head)) if int(m.group()) <= latest), None)
    return head, later.group() if later else ""


def adult_files(rows: Collection[dict[str, Any]]) -> bool:
    """Does any file's own name (its stem, or a folder holding it) mark itself adult? The cleaned name ends at the year,
    so "Name.2010.XXX.1080p" reads "Name"; the rule reads each part whole (round 3 of #473). Part by part, so a
    folder's name never stands before a file's "XXX" (the *xXx* films' rule reads a leading one as the title)."""
    return any(family.adult_name(part) for r in rows
               for part in (*PurePosixPath(r["rel_path"]).parts[:-1], PurePosixPath(r["rel_path"]).stem))


UNKNOWN_SHOW = "Unknown show"  # episodes whose files and folders never say which show they are
# Folders that say what kind of thing is inside, never which one: no show or film is called after them.
_SHELF = re.compile(
    r"tv|television|tv show|tv shows|tvshows|tv series|series|shows?|movies?|films?|videos?|media|downloads?|completed|"
    r"incomplete|torrents?|library|plex|jellyfin|emby|kodi|files|data|storage|new|new folder|misc|other|unsorted|share|"
    r"nas|anime|cartoons|kids|documentaries|temp|tmp|backup|recordings")
# The same for a film's folder, where "Kids Movies" is a shelf too (as a show, "Home Movies" is a real one).
_FILM_SHELF = re.compile(r"(?i)(?:.*\b(?:movies|films|videos|shows|series|tv|downloads|trailers|collection)|extras?|"
                         r"featurettes?|bonus|samples?|behind the scenes|deleted scenes|(?:season|series|s)[ ._-]*\d+)")
# A file name that says nothing. Of a film in parts only the first, so its parts never pass for copies of it.
_SAYS_NOTHING = re.compile(r"(?i)(?:the |full |main )?(?:movie|film|video|feature|title)|main|index|untitled|"
                           r"vts 01 1|title ?t?00|(?:cd|dvd|dis[ck]) ?1")
_WEBSITE = re.compile(r"(?i)^\W*www\.[\w-]+\.[a-z]{2,6}\b[\W_]*(?=\w)")  # "www.site.org - Dune 2024"


def _shelf(name: str) -> bool:
    return not name.strip(" ._-") or _SHELF.fullmatch(normalize(name)) is not None


def nameless(kind: str, name: str, year: str) -> bool:
    """A file nobody named: it is shown as it is and never looked up, so it can't get another title's name."""
    if titlepick.tag(name) == "":
        return True
    return name == UNKNOWN_SHOW if kind == "series" else not year and _SAYS_NOTHING.fullmatch(name) is not None


def _show_from(folders: list[str]) -> str:
    """The show's name from the folders that hold its season, nearest first ("Seinfeld Complete" is Seinfeld)."""
    folder = next((f for f in folders if normalize(f) not in ("complete", "complete series")), "")
    show = show_name(folder)
    return UNKNOWN_SHOW if _shelf(show) else show


def _film_from(folder: str, name: str) -> tuple[str, str] | None:
    """The folder's title and year for a film whose own file (``name``, without a year) doesn't say them: it says
    nothing ("Alien/movie.mkv"), it is the folder's title without its year ("Dune (1984)/dune.mkv"), or its initials
    ("Night Watch (1950)/nw.mp4")."""
    title, year = _split_year(re.sub(r"[._]+", " ", folder))
    title = re.sub(r"\s+", " ", re.sub(r"\[[^\]]*\]", "", title)).strip(" ()[]-_")
    if not title or (not year and (_shelf(title) or _FILM_SHELF.fullmatch(title))):
        return None
    words = normalize(title).split()
    same = normalize(name) in (" ".join(words), "".join(w[0] for w in words) if len(words) > 1 else "")
    return (title, year) if _SAYS_NOTHING.fullmatch(name) or (year and same) else None


# Every season folder the episode reader knows (watch._SEASON_DIR). One that this missed would be taken for the show:
# two shows' "Series 1/101.mkv" would both be the show "Series 1", and copies of each other.
_SEASON_FOLDER = re.compile(r"(?i)(?:season|series|s)[ ._-]*(\d+)")


def file_identity(row: dict[str, Any]) -> tuple[str, str, str]:
    """(kind, name, year) of a library file: the title an administrator chose for it, else from its name and folders.
    A chosen one's name ends in its title's id (``titlepick.tag``; ``titlepick.shown`` is the name to show)."""
    return titlepick.applied(row, identity_source(row)[:3])


def identity_source(row: dict[str, Any]) -> tuple[str, str, str, bool]:
    """``file_identity``, and whether a film's own file says it. False: its folder does, which is enough to show it but
    never to call two files copies of one film (the caretaker removes copies)."""
    path = library_path(row["rel_path"]) if row["kind"] == "video" else PurePosixPath(row["rel_path"])
    name = re.sub(r"[._]+", " ", _WEBSITE.sub("", path.stem) if row["kind"] == "video" else path.stem)
    marker = MARKER.search(name)
    season_folder = _SEASON_DIR.fullmatch(path.parent.name)
    kind = "audio" if row["kind"] == "audio" else "series" if marker or season_folder else "movie"
    name = name[: marker.start()] if marker else name
    if season_folder and not marker:
        name = ""
    if kind == "series" and _shelf(name):
        folders = [p for p in reversed(path.parts[:-1]) if not _SEASON_FOLDER.fullmatch(p)]
        show = _show_from(folders)  # "Show S01E02.mkv" in no folder that says more keeps the name it has
        name = re.sub(r"[._]+", " ", show if show != UNKNOWN_SHOW or not name.strip(" ._-") else name)
    name, year = _split_year(name)
    name = re.sub(r"\s+", " ", re.sub(r"\[[^\]]*\]", "", name).strip(" ()[]-_") or path.stem)
    if kind == "movie" and not year and (film := _film_from(path.parent.name, name)) is not None:
        return kind, *film, False
    return kind, name, year, True


def released_episode(episode: Any) -> bool | None:
    if not episode.released:
        return None
    try:
        released = datetime.fromisoformat(episode.released.replace("Z", "+00:00"))
        if released.tzinfo is None:
            released = released.replace(tzinfo=timezone.utc)
        return released <= datetime.now(timezone.utc)
    except ValueError:
        return None


def subtitle_fields(items: list[dict[str, Any]]) -> dict[str, Any]:
    """A pack or a choice among several cuts is not a single confirmed track."""
    if len(items) == 1 and "subtitle_ready" in items[0]:
        return {k: items[0][k] for k in ("subtitle_ready", "subtitle_language") if k in items[0]}
    return {"subtitle_ready": False}


def episode_inventory(
    title: Title, local: list[dict[str, Any]], downloads: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Unknown air dates and future episodes are never counted as missing."""
    result = []
    seen: set[tuple[int, int]] = set()
    for ep in sorted(title.episodes, key=lambda e: (e.season, e.episode)):
        key = (ep.season, ep.episode)
        if key in seen or ep.episode <= 0:
            continue
        seen.add(key)
        files = [m for m in local if m["season"] == ep.season and ep.episode in m["episodes"]]
        active = [
            d
            for d in downloads
            if d["phase"] != "ready"
            and (
                (d["season"] == ep.season and ep.episode in d["episodes"])
                if d["episodes"]
                else (not d["seasons"] or ep.season in d["seasons"])
            )
        ]
        aired = released_episode(ep)
        state = (
            "ready"
            if files
            else "downloading"
            if active
            else "upcoming"
            if aired is False
            else "missing"
            if aired
            else "unknown"
        )
        result.append({**ep.model_dump(), "status": state, "media_ids": [m["media"]["id"] for m in files],
                       **subtitle_fields(files), **watch_point(files)})
    return result


def watch_point(files: list[dict[str, Any]]) -> dict[str, Any]:
    """The viewer's own point in an episode for the player's list (#109), from the copy the show page's Play opens
    (``app.js`` ``localFor``): of the copies that can play, a started one first, then browser-playable, then the
    largest. Its id always goes out as ``resume_media_id`` (``media_id`` already means something in next-up answers),
    so the row's Play opens that copy, never a copy known not to play (#920 follow-up). ``position``/``duration`` come
    only from that copy once it is started with a known length; a started copy flagged unplayable gives no mark."""
    playable = [m for m in files if not m.get("unplayable")]
    if not playable:
        return {}
    best = max(playable, key=lambda m: ((m.get("position") or 0) > 0, bool(m["media"].get("browser_playable")),
                                         m["media"].get("size") or 0))
    point: dict[str, Any] = {"resume_media_id": best["media"]["id"]}
    if (best.get("position") or 0) > 0 and (best.get("duration") or 0) > 0:
        point.update(position=float(best["position"]), duration=float(best["duration"]))
    return point


def summary(episodes: list[dict[str, Any]]) -> dict[str, Any]:
    regular = [e for e in episodes if e["season"] > 0]
    counts = {
        s: sum(e["status"] == s for e in regular) for s in ("ready", "missing", "downloading", "upcoming", "unknown")
    }
    return {
        **counts,
        "total": len(regular),
        # Specials never count as episodes or missing; the sheet names them apart ("26 episodes + 1 special", F4).
        "specials_ready": sum(e["season"] == 0 and e["status"] == "ready" for e in episodes),
        "seasons": len({e["season"] for e in regular}),
        "complete": bool(regular) and counts["missing"] == counts["downloading"] == counts["unknown"] == 0,
    }


def episode_order(file: dict[str, Any]) -> tuple[int, int, int, str]:
    """A show's library file in watching order: seasons and episodes as numbered, then specials (season 0), then
    files whose name gives no episode, each by name."""
    season, episodes = file["season"], file["episodes"]
    place = 2 if season is None or not episodes else 1 if season == 0 else 0
    return (place, season or 0, episodes[0] if episodes else 0, str(file["media"]["rel_path"]).casefold())


def show_folder(row: dict[str, Any]) -> tuple[int, str]:
    """The folder that holds a show's file: its own, or the one above a "Season 2" folder ("Show/Season 02/E1.mkv"
    is in "Show"), per library root."""
    parent = PurePosixPath(str(row["rel_path"])).parent
    if _SEASON_DIR.fullmatch(parent.name):
        parent = parent.parent
    return int(row.get("root_index") or 0), parent.as_posix()


def _folder_episodes(rows: list[dict[str, Any]]) -> dict[tuple[int, str], set[tuple[int, int]]]:
    """The (season, episode) numbers each folder (``show_folder``) of these files holds, from the file names."""
    held: dict[tuple[int, str], set[tuple[int, int]]] = {}
    for row in rows:
        season, episodes = library_episodes(str(row["rel_path"]))
        if season is not None:
            held.setdefault(show_folder(row), set()).update((season, episode) for episode in episodes)
    return held


def overlapping(rows: list[dict[str, Any]]) -> bool:
    """Do two folders of these files (one name-and-year group of a show the catalog doesn't know) hold the same
    episode? Then they are two shows of one name, or two copies, and are told apart by folder (day 8). Folders that
    don't overlap (a pack per season) stay one show.

    Day-8 review: only folders of two or more episodes count. A weekly show comes one release folder per episode, and
    an episode downloaded twice put two one-episode folders on the same episode: one show with a copy, not two shows
    (it was split into a card per episode, each with no next)."""
    holder: dict[tuple[int, int], tuple[int, str]] = {}
    for folder, episodes in _folder_episodes(rows).items():
        if len(episodes) < 2:
            continue
        for episode in episodes:
            if holder.setdefault(episode, folder) != folder:
                return True
    return False


def show_parts(rows: list[dict[str, Any]]) -> list[tuple[int, str] | None] | None:
    """Which part of its name-and-year group each of these rows is in, in order, or None when the group is one show
    (not ``overlapping``). A part is a folder of two or more episodes; the one-episode folders (weekly releases beside
    the season folders) are one part together, None. A file whose name gives no episode goes with its folder."""
    if not overlapping(rows):
        return None
    held = _folder_episodes(rows)
    return [folder if len(held.get(folder, ())) >= 2 else None for folder in map(show_folder, rows)]


def split_unmatched(groups: dict[Any, dict[str, Any]]) -> dict[Any, dict[str, Any]]:
    """Day 8 (docs/EPISODES.md "Day 8: server"): unmatched shows are grouped by name and year (``collection``), so two
    different shows of one name and year, or two copies of one, merged into one card with every episode twice. A group
    whose folders overlap (``overlapping``) becomes one group per part (``show_parts``); any other group stays as it
    is."""
    split: dict[Any, dict[str, Any]] = {}
    for key, g in groups.items():
        parts = show_parts(g["rows"]) if g["title"] is None and g["kind"] == "series" else None
        if parts is None:
            split[key] = g
            continue
        for row, which in zip(g["rows"], parts, strict=True):
            part = split.setdefault((key, which), {**g, "rows": []})
            part["rows"].append(row)
    return split


OWNED_NAMES_FOR = 30.0  # day 34: owns_name's file names are read again after this many seconds


def cached_titles(state: Any, account: str | None = None) -> list[Title]:
    """Every title in the metadata cache, from the catalog's in-memory index (blocking: call from a thread): the
    shared rows, and ``account``'s own for an answer that is only that member's (PT-88b). The Library listing, which
    every member sees and which feeds the shared title index, passes none."""
    titles: list[Title] = state.entertainment.cached_titles(account)
    return titles


def cached_match(kind: str, name: str, year: str, cached: list[Title]) -> Title | None:
    """The one cached title of this kind, name and year, without asking the catalog. A film without a year has none:
    that the cache holds one film of its name doesn't say there is no other ("Night Watch"); only the catalog can."""
    if (chosen := titlepick.tag(name)) is not None:
        return next((t for t in cached if t.kind == kind and t.id == chosen), None)
    if (kind == "movie" and not year) or nameless(kind, name, year):
        return None
    exact = [
        t
        for t in cached
        if t.kind == kind and normalize(t.title) == normalize(name) and (not year or t.year.startswith(year))
    ]
    return exact[0] if len(exact) == 1 else None


def owns_name(state: Any, query: str) -> bool:
    """Day 34 (blocking: call from a thread): whether a file on the NAS is named what was typed (3 letters or more, as
    ``TitleIndex.owns``), read as the Library's own search reads a name (``name_has``), from the files alone, so a film
    the catalog can't match counts and a read before the index has learnt the library does too. The catalog's respell
    asks it (never respell a title you own). The names are read once per OWNED_NAMES_FOR seconds, not per group."""
    if len(normalize(query).replace(" ", "")) < 3:
        return False
    cached = getattr(state, "_owned_names", None)
    now = titlepick.generation()
    if cached is None or cached[0] <= time.monotonic() or cached[2] != now:
        with state.db.connect() as conn:
            rows = conn.execute("SELECT id, root_index, rel_path, kind FROM media WHERE kind != 'audio'").fetchall()
        cached = state._owned_names = (time.monotonic() + OWNED_NAMES_FOR,
                                       tuple({titlepick.shown(file_identity(r)[1]) for r in rows}), now)
    return any(name_has(query, name) for name in cached[1])


async def resolve_title(state: Any, kind: str, name: str, year: str, cached: list[Title]) -> Title | None:
    if kind == "audio" or nameless(kind, name, year):
        return None
    if (match := cached_match(kind, name, year, cached)) is not None:
        return match
    key = f"library:lookup:{kind}:{normalize(name)}:{year}"
    retry = _retries(state)
    if key in retry and retry[key][0] > _now():
        return None  # the catalog failed this lookup moments ago: not asked again yet
    if chosen := titlepick.tag(name):
        # An administrator's choice is asked by its id, never by name.
        try:
            title = await asyncio.wait_for(state.entertainment.detail(kind, chosen), LOOKUP_WAIT)
        except (ProviderError, asyncio.TimeoutError):
            failures = retry[key][1] + 1 if key in retry else 1
            retry[key] = (_now() + min(RETRY_MAX, RETRY_FIRST * 2 ** (failures - 1)), failures)
            return None
        retry.pop(key, None)
        return title
    if (film := freefilms.named(kind, name, year, getattr(state, "settings", None))) is not None:
        # Day 34: a film on the free list is known by its id, though the catalog's search can't find a short film
        # ("Sintel"): its title sheet, poster and plot are one detail lookup away, as the shelf's card already opens.
        # Only with the year on the file (review of #473): "Night of the Living Dead.mkv" may be the remake, and a
        # wrong title is stored for good; a yearless name keeps its named tile. Unanswered: the same backoff.
        try:
            title = await asyncio.wait_for(state.entertainment.detail(kind, film.imdb), LOOKUP_WAIT)
        except (ProviderError, asyncio.TimeoutError):
            failures = retry[key][1] + 1 if key in retry else 1
            retry[key] = (_now() + min(RETRY_MAX, RETRY_FIRST * 2 ** (failures - 1)), failures)
            return None
        await asyncio.to_thread(state.db.set_setting, key, title.id)
        retry.pop(key, None)
        return title
    previous = await asyncio.to_thread(state.db.get_setting, key)
    if previous and previous.startswith("miss:") and float(previous[5:]) > time.time() - 3600:
        return None
    try:
        if previous and previous.startswith("tt"):
            title = await asyncio.wait_for(state.entertainment.detail(kind, previous), LOOKUP_WAIT)
            retry.pop(key, None)
            return title
        page = await asyncio.wait_for(state.entertainment.browse(kind, name, "", 0), LOOKUP_WAIT)
        candidates = [
            t
            for t in page["items"]
            if normalize(t["title"]) == normalize(name) and (not year or t["year"].startswith(year))
        ]
        if len(candidates) == 1:
            title = await asyncio.wait_for(state.entertainment.detail(kind, candidates[0]["id"]), LOOKUP_WAIT)
            await asyncio.to_thread(state.db.set_setting, key, title.id)
            retry.pop(key, None)
            return title
    except (ProviderError, asyncio.TimeoutError):
        # Round 2: unanswered is not "no match". Nothing stored (a stored id stays), and a backoff in memory.
        failures = retry[key][1] + 1 if key in retry else 1
        retry[key] = (_now() + min(RETRY_MAX, RETRY_FIRST * 2 ** (failures - 1)), failures)
        return None
    retry.pop(key, None)  # the catalog answered, and no one title matched: the hour-long miss
    await asyncio.to_thread(state.db.set_setting, key, f"miss:{time.time()}")
    return None


def _retries(state: Any) -> dict[str, tuple[float, int]]:
    """``state``'s lookups the catalog didn't answer: key -> (next try on ``_now``'s clock, failures in a row)."""
    retry: dict[str, tuple[float, int]] | None = getattr(state, "_title_retry", None)
    if retry is None:
        retry = state._title_retry = {}
    return retry


def title_lookup(state: Any, kind: str, name: str, year: str) -> asyncio.Task[Title | None]:
    """``resolve_title`` in its own task, which outlives the read that started it; a read while it is out joins it.
    Its group already missed the title cache (``known_titles``), so the lookup doesn't match it again."""
    key = (id(state), f"{kind}:{normalize(name)}:{year}")
    loop = asyncio.get_running_loop()
    task = _lookups.get(key)
    if task is not None and task.get_loop() is loop:
        return task
    if loop not in _slots:
        _slots[loop] = asyncio.Semaphore(LOOKUPS_AT_ONCE)
    slots = _slots[loop]

    async def run() -> Title | None:
        async with slots:
            return await resolve_title(state, kind, name, year, [])

    task = loop.create_task(run())
    _lookups[key] = task

    def ended(done: asyncio.Task[Title | None]) -> None:
        if _lookups.get(key) is done:
            del _lookups[key]
        if not done.cancelled() and (exc := done.exception()) is not None:
            log.warning("library title lookup failed", extra={"error_type": type(exc).__name__})

    task.add_done_callback(ended)
    return task


def known_titles(state: Any, groups: list[dict[str, Any]], cached: list[Title]) -> list[Title | None]:
    """Each group's title from what the server already holds, asking no catalog (blocking: call from a thread): its
    one cached title of that name and year (a film without a year: none, as ``cached_match``), else the cached title
    of the id an earlier lookup stored for it. Round 2
    (the desk's MAJOR): a film whose catalog title isn't its file's name ("Amélie" from ``Amelie.2001.mkv``) is named
    even on a read whose lookups are still out, so the search box's ``q`` still finds it by its title."""
    by_name: dict[tuple[str, str], list[Title]] = {}
    for t in cached:
        by_name.setdefault((t.kind, normalize(t.title)), []).append(t)
    by_id = {t.id: t for t in cached}
    with state.db.connect() as conn:
        stored = dict(conn.execute("SELECT key, value FROM settings WHERE key LIKE 'library:lookup:%'").fetchall())
    titles: list[Title | None] = []
    for g in groups:
        kind, name, year = g["kind"], normalize(g["name"]), g["year"]
        if kind == "audio" or nameless(kind, g["name"], year):
            titles.append(None)
            continue
        if chosen := titlepick.tag(g["name"]):
            ours = by_id.get(chosen)
            titles.append(ours if ours is not None and ours.kind == kind else None)
            continue
        exact = [t for t in by_name.get((kind, name), []) if t.year.startswith(year)] if year or kind != "movie" else []
        found = exact[0] if len(exact) == 1 else None
        if found is None:
            ours = by_id.get(stored.get(f"library:lookup:{kind}:{name}:{year}") or "")
            found = ours if ours is not None and ours.kind == kind else None
        titles.append(found)
    return titles


async def library_titles(state: Any, groups: Collection[dict[str, Any]], cached: list[Title]) -> bool:
    """Set each group's ``title``: the cached one at once, else the catalog's within LIBRARY_TITLE_SECONDS for all
    of them together, else None (the files' own name) for this read. Whether every group's lookup was in."""
    groups = list(groups)
    known = await asyncio.to_thread(known_titles, state, groups, cached)  # off the loop, once a read (the desk's MINOR)
    waiting: list[tuple[dict[str, Any], asyncio.Task[Title | None]]] = []
    for g, title in zip(groups, known, strict=True):
        g["title"] = title
        if title is None and g["kind"] != "audio":
            waiting.append((g, title_lookup(state, g["kind"], g["name"], g["year"])))
    if waiting:
        await asyncio.wait([task for _, task in waiting], timeout=LIBRARY_TITLE_SECONDS)
    for g, task in waiting:
        if task.done() and not task.cancelled() and task.exception() is None:
            g["title"] = task.result()
    # The desk's review: a lookup that raised (a locked database) is not "in", so the read stays partial.
    return all(task.done() and not task.cancelled() and task.exception() is None for _, task in waiting)


async def drain_lookups(wait: float = 2.0) -> None:
    """Shutdown (``main.lifespan``, before the catalog's client closes; the desk's review): the library's title
    lookups still out are cancelled. One left running met a closed pool, read it as the catalog failing and stored an
    hour-long miss, so after a deploy its film showed by file name for an hour. A cancelled one stores nothing."""
    loop = asyncio.get_running_loop()
    tasks = [t for t in _lookups.values() if t.get_loop() is loop and not t.done()]
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.wait(tasks, timeout=wait)


async def downloading_files(state: Any, username: str, admin: bool, rows: list[dict[str, Any]], title: Title | None,
                            torrents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Day 14 (docs/STREAMING.md "Day 14: server", item 3; Android D13-2 follow-up): a title's library files still
    downloading, which ``files`` leaves out, as ``{media, season, episodes, progress, position, duration}`` in watching
    order. The NAS plays what has downloaded (Continue watching already did), so a title page can offer Play for a
    film that is partly there. ``progress``: 0-1 (``media.download_progress``). A member gets only the ones they may
    play now (PT-13's rule, ``media._hidden_from``: a download they added, joined, were handed or have a resume point
    on), so the answer names no one else's download. Day 26: ``label``, the download's words for this viewer
    (``download_label``). Day 27 (PT-93): a member reads another account's download (handed, or a resume point on
    it) by its catalog name, as ``GET /api/media/{id}`` names it, never its release name or folder."""
    if not rows:
        return []
    from app.routers.torrents import downloads_view

    view = await asyncio.to_thread(downloads_view, state)
    target = target_for(title) if title else None
    found, slow = [], False
    for row in rows:
        if not admin and await _hidden_from(state, username, int(row["id"]), row):
            continue
        label, resume = download_label(state, username, admin, str(row["rel_path"]), torrents, view)
        match = row_match(row, target) if target else None
        season = match.seasons[0] if match and match.seasons else None
        numbers = catalog_episodes(title, season, match.episodes, row["rel_path"]) if match and title else []
        if not title and file_identity(row)[0] == "series":
            parsed_season, parsed = library_episodes(row["rel_path"])
            season, numbers = (parsed_season, sorted(parsed)) if parsed_season is not None and parsed else (None, [])
        item = _item(row)
        holder = _holder(state, str(row["rel_path"]), torrents)
        if not admin and (holder is None or not _took_part(username, str(holder.get("hash", "")).lower(), view)):
            # PT-93 (day 27): another account's download (handed, or a resume point on it) is named as the catalog
            # names it, as GET /api/media/{id} does (PT-13), never by its release name or path.
            try:  # review: a slow catalog never holds the answer (day 26); one wait, then the file's own parsed name
                name = None if slow else await asyncio.wait_for(_member_name(state, row), NAME_SECONDS)
            except asyncio.TimeoutError:
                name, slow = None, True
            name = name or titlepick.shown(file_identity(row)[1])
            item = item.model_copy(update={"title": name, "rel_path": name})
        found.append({"media": item.model_dump(), "season": season, "episodes": numbers,
                      "progress": await download_progress(state, str(row["rel_path"]), torrents),
                      "position": row.get("position") or 0, "duration": row.get("duration") or 0,
                      "label": label, "resume": resume})
    found.sort(key=episode_order)
    return found


def download_label(state: Any, username: str, admin: bool, rel_path: str, torrents: list[dict[str, Any]],
                   view: Any) -> tuple[str | None, str | None]:
    """Day 26 (P0 TV; docs/DOWNLOADS.md "Day 26: the TV plays a download"): the words of the unfinished download
    holding this library file, as Downloads says them to this viewer (``torrents.list_torrents``, #153's rules):
    "Ready to play" on the viewer's own primed ready-ahead opening, "Not available" on a stuck download they added or
    joined (the title sheet's ``stuck``; the administrator's on every one), else qBittorrent's state in the title
    sheet's words (``watch.PHASES``). Another account's opening the viewer may play (joined, handed) reads "Paused",
    never whose ready-ahead it is; one only handed to them never says stuck. With it, the hash the TV's Play resumes
    first, for a paused copy the viewer added, joined or primed (else None). (None, None) when no unfinished download
    holds it."""
    from app.routers.torrents import PAUSED_STATES, READY_LABEL, STUCK_LABEL, is_stuck
    from app.watch import PHASES

    raw = _holder(state, rel_path, torrents)
    if raw is None:
        return None, None
    digest, status = str(raw.get("hash", "")).lower(), str(raw.get("state", ""))
    primed = any(h == digest and (admin or who == username) for who, h in view.primed)
    took_part = _took_part(username, digest, view)
    # Day 26 (P0 TV review): a paused copy this viewer may resume (added, joined, its own opening) is resumed by
    # the TV's Play before it plays, as the phone's is (/api/torrents/{resume}/resume); never another's hash.
    resume = digest if status in PAUSED_STATES and (admin or took_part or primed) else None
    if status in PAUSED_STATES and primed:
        return ("Opening downloaded" if digest in view.series else READY_LABEL), resume
    if (admin or took_part) and is_stuck(raw, time.time()):
        return STUCK_LABEL, resume
    return PHASES.get(status, ("downloading", "Downloading"))[1], resume


def _holder(state: Any, rel_path: str, torrents: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The first unfinished download holding this library file, or None."""
    from app.watch import _relative

    save_root = state.settings.qbit_save_path
    for raw in torrents:
        rel = _relative(str(raw.get("content_path") or ""), save_root, str(raw.get("name", "")))
        if float(raw.get("progress", 0) or 0) < 1 and rel and (
                rel_path == rel or rel_path.startswith(rel.rstrip("/") + "/")):
            return raw
    return None


def _took_part(username: str, digest: str, view: Any) -> bool:
    """The viewer added or joined this download (``torrents.downloads_view``)."""
    return bool((view.adds.get(digest) or {}).get("username") == username or (username, digest) in view.joins)


# Day 17 (docs/EPISODES.md "Day 17: the Library's resume names the next episode"): how long a Library read waits for
# Continue watching's next episodes (``playback.next_episode_points``). The web draws the Library without waiting for
# the lookup (app.js LIBRARY_NEXTS_MS, day-16 review), so a slow catalog costs the Library at most this; past it a
# show's ``resume`` is None after a finish, as before day 17, and the shelf still adds the card from /api/playback.
LIBRARY_NEXT_WAIT_SECONDS = 1.0
# #507 review m4 (docs/UI.md "Batch C", C1): Quick Play asks ``?q=`` on every typed pause, and each read was the whole
# library build (a qBittorrent read, the grouping, the naming): production answered /api/library at p50 290 ms. Its
# ``?typing=1&q=`` read reuses this account's own build for LIBRARY_Q_SECONDS, keyed by account, level and admin (never
# shared: a member's titles, played marks and level filter are in it). TV open speed (docs/notes/tv/open-one-build.md):
# a later page (``page > 1``) reuses it too. Every other read (an untyped page 1) builds afresh and refreshes it.
# Day 41 round 3 (desk P1): keyed by the account's generation and its playback changes too (``playback._forget``'s
# count: a save, Hide, Undo, or the account removed or made). Was: a name removed and made again within the window got
# the old account's build, its hidden 815 s point included, back from a typed search; and a Hide stayed unshown there.
# #248 (docs/UI.md "#248: one build for a typed name"): the search box's as-you-type list asks ``typing=1`` too, and
# its key holds the library's stock (``library_stock``), so a film added within the window shows on the next letter.
LIBRARY_Q_SECONDS = 20.0
# state attribute: account -> (when, key, build), key = (level, admin, generation, changes, stock); `changes` holds the
# title corrections' count too (``playback.watching_changes``) (privacy_manifest.py)
LIBRARY_BUILDS = "_library_builds"
# #248: state attribute: account -> (key, future) of the build running now. A typed read with the same key waits for
# it instead of starting its own: production built the whole library once a letter, and letters typed while one was
# building each started another (7 letters, 3.5-6.2 s each, overlapping). (privacy_manifest.py)
LIBRARY_BUILDING = "_library_building"


def library_stock(state: Any) -> tuple[int, int, float]:
    """#248: what's in the media table now: its count, newest id and newest ``indexed_at`` (the indexer's upsert only
    ever raises it). A typed read reuses a build only while this is unchanged: a film added, removed or refreshed
    since the build was made builds again."""
    with state.db.connect() as conn:
        row = conn.execute("SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(indexed_at), 0) FROM media").fetchone()
    return int(row[0]), int(row[1]), float(row[2])


def finished_lately(local: list[dict[str, Any]]) -> bool:
    """Whether a show's library files hold an episode watched to the end within Continue watching's window
    (``playback.NEXT_UP_SECONDS``): only then is its next episode looked up for ``resume_target``."""
    from app.routers.playback import FINISHED_AT, NEXT_UP_SECONDS

    since = time.time() - NEXT_UP_SECONDS
    return any(m["season"] and m["duration"] and m["position"] >= m["duration"] * FINISHED_AT
               and m["played_at"] >= since for m in local)


def library_next(local: list[dict[str, Any]], episodes: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Bug #61 (docs/EPISODES.md "Bug #61: the Library card and the show page agree"): the episode after the viewer's
    newest file watched to the end, with this read's ``episode_inventory`` state, in ``/display``'s ``next_status``
    shape ({media, status: {season, episode, state, released}}) so the web's ``primaryTarget`` reads it as the show
    page reads ``/display``. The card knew only the files on disk: with S1 E2 still downloading (the payload's
    ``downloading``, not ``files``), missing or not aired yet it said "Play S1 E1" while the show page said S1 E2.
    None without a finished episode or without one after it."""
    from app.routers.playback import FINISHED_AT

    done = [m for m in local if m["season"] and m["episodes"] and m["played_at"] and m["duration"]
            and m["position"] >= m["duration"] * FINISHED_AT]
    last = max(done, key=lambda m: m["played_at"], default=None)  # the first of a tie, as the web's stable sort
    if last is None:
        return None
    end = (last["season"], last["episodes"][-1])
    after = next((e for e in episodes if e["season"] > 0 and (e["season"], e["episode"]) > end), None)
    if after is None:
        return None
    return {"media": last["media"]["id"], "status": {"season": after["season"], "episode": after["episode"],
                                                     "state": after["status"], "released": after.get("released") or ""}}


def resume_target(kind: str, local: list[dict[str, Any]], coming: list[dict[str, Any]],
                  nexts: dict[int, dict[str, Any]] | None = None) -> dict[str, Any] | None:
    """Day 15 (docs/STREAMING.md "Day 15: server", item 1): a card's ``resume`` (its "watching" status, the Library's
    Continue watching shelf, a show's resume target) by Continue watching's rules (``playback.continuing``), so the
    Library, the title page and Home agree. ``local``: its library files; ``coming``: its files still downloading
    (``downloading_files``' entries with the viewer's ``hidden`` and ``played_at``).

    - A file still downloading is a resume target too, as in Continue watching, which lists it. Was left out with the
      file, so a downloading film part-watched on the TV had no "watching" status and no shelf card.
    - Past FINISHED_AT (95 %) in a file still downloading is the download's edge, not the end credits (day 14 follow-up,
      ``playback._downloading``): a 270 s film stopped at 261.2 s while the rest came is still being watched.
    - A show moves on, as its Continue watching card does: an episode left before a later one was watched to the end is
      no resume target (specials and files without an episode number stay their own, as there). The download's edge is
      no finish, so only a library file's 95 % point moves the show on.

    The newest played candidate wins (``played_at``), as before.

    Day 17 (docs/EPISODES.md "Day 17: the Library's resume names the next episode"): a show with no candidate left
    after a finish resumes at its next episode, the card Continue watching lists (``nexts``:
    ``playback.next_episode_points``, by the next file's id), with that card's position, runtime and ``up_next``
    ("Next: S2 E4 · Title"). Was None, so the Library's "watching" filter, its shelf's own cards and the installed apps'
    title pages had nothing after S2 E3 was watched to the end while Home said S2 E4. A next episode that no file plays
    for this account (missing, not aired, another account's download) has no file to name: None, as before."""
    from app.routers.playback import CONTINUE_AFTER, CONTINUE_SHARE, FINISHED_AT, continuing_at, point_rank

    def edge(m: dict[str, Any]) -> bool:
        return bool(m["duration"]) and m["duration"] * FINISHED_AT <= m["position"] < m["duration"]

    found = [m for m in local if not m["hidden"] and continuing_at(m["position"], m["duration"])]
    found += [m for m in coming if not m["hidden"] and (continuing_at(m["position"], m["duration"]) or edge(m))]
    if kind == "series":
        ended = max((m["played_at"] for m in local if m["season"] and m["duration"]
                     and m["position"] >= m["duration"] * FINISHED_AT), default=0.0)
        found = [m for m in found if not m["season"] or m["played_at"] >= ended]
        # Day 41 round 2 (docs/EPISODES.md "Day 41: Hide takes the whole show away"): Hide on the show's card hides the
        # show here too, as in Continue watching (``playback._read_watching``'s ``hidden_at``): an episode played no
        # later than its newest point hidden while unfinished is no resume target. Was: only the hidden file was left
        # out, so after hiding the latest episode the Library's "watching" filter and its Continue watching shelf
        # still showed the one before it. A hidden placeholder stamped 0 (``dismiss``) is no viewing, as there.
        veil = max((m["played_at"] for m in local + coming if m["hidden"] and m["season"] and m["played_at"]
                    and m["duration"] and min(CONTINUE_AFTER, m["duration"] * CONTINUE_SHARE) <= m["position"]
                    < m["duration"]), default=None)
        if veil is not None:
            found = [m for m in found if not m["season"] or m["played_at"] > veil]
    # Day 41 round 3 (desk P2): equal stamps go to the higher media id, as Continue watching's rows are ordered
    # (``updated_at DESC, media_id DESC``). Was the first one listed: after Undo of two episodes saved at one moment,
    # Home said E2 (media 102) and the Library E1 (101). Round 12: read from ``playback.point_rank``, the one order.
    best = max(found, key=lambda m: point_rank(m["played_at"], m["media"]["id"]), default=None)
    if best is None and kind == "series" and nexts:
        for m in local + coming:
            card = nexts.get(int(m["media"]["id"]))
            if card is not None and not m["hidden"]:
                # day-17 review: ``played_at`` the finish, as the Continue watching card (was the next file's own, 0)
                return {**m, "position": card["position"], "duration": card["duration"], "up_next": card["up_next"],
                        "played_at": card.get("played_at", m["played_at"])}
    return best


# Pentest PT-71 (day 21, docs/SECURITY.md "Day 21: PT-71"): with 1,200 downloads that never found their details in
# qBittorrent, a member's Library took 13 ms -> 1.1 s and held the event loop (another account's sign-in check 43 ->
# 237-724 ms): each library file was compared with every download (``watch.unfinished_local``, two path parses per
# download), and each catalogued title matched every download's name (``match_release``). Now the downloads are read
# once per request: ``Fetching`` answers a file's unfinished download from its path's prefixes, and only downloads
# with their details are matched by name.
class Fetching:
    """One Library read's unfinished downloads by library path: ``holder`` is ``watch.unfinished_local``'s rule (the
    first unfinished download whose path is the file's or a folder above it), from the file's own prefixes instead of
    a pass over every download. Downloads without their details count here, as there: what is playable is unchanged.
    ``known``: every download that has its details (a magnet without them names no files yet); ``coming``: those of
    them still downloading. Day 29: ``parked``, those at 100% cut down to some files (``watch.parked``), whose other
    files are not library files either."""

    def __init__(self, torrents: list[dict[str, Any]], save_root: str) -> None:
        from app.routers.torrents import _has_metadata
        from app.watch import _relative, parked

        self.exact: dict[str, tuple[int, dict[str, Any]]] = {}
        self.above: dict[str, tuple[int, dict[str, Any]]] = {}
        self.known: list[dict[str, Any]] = []
        self.coming: list[dict[str, Any]] = []
        self.parked: list[dict[str, Any]] = []
        for i, raw in enumerate(torrents):
            done = float(raw.get("progress", 0) or 0) >= 1
            if _has_metadata(raw):
                self.known.append(raw)
                if not done:
                    self.coming.append(raw)
            if done and parked(raw):
                self.parked.append(raw)
            elif done:
                continue
            rel = _relative(str(raw.get("content_path") or ""), save_root, str(raw.get("name", "")))
            if rel:
                self.exact.setdefault(rel, (i, raw))
                self.above.setdefault(rel.rstrip("/"), (i, raw))

    def holder(self, row: dict[str, Any], finished: Collection[str]) -> tuple[int, dict[str, Any]] | None:
        """The file's unfinished download and its place in qBittorrent's list, or None: a library file."""
        path = str(row["rel_path"])
        if row["root_index"] != 0 or path in finished:
            return None
        found = [self.exact.get(path)] + [self.above.get(path[:i]) for i, c in enumerate(path) if c == "/"]
        return min((f for f in found if f is not None), key=lambda f: f[0], default=None)


GET_AND_PLAY = "Search for a film and press Get & play"


def film_place(downloads: PurePosixPath) -> str:
    """Where a person puts a film of their own. With docker-compose.drive.yml it's the drive they picked, as
    install.sh named it: the folder next to docker-compose.yml isn't read then."""
    parts = downloads.parts
    if parts[1:2] == ("media-drives",) and len(parts) > 2:
        return f"on the drive {parts[2]}"
    return "in the downloads folder (volumes/downloads)"


def empty_words(admin: bool, downloads: str, free: bool = False,
                place: str = "in the downloads folder (volumes/downloads)") -> str:
    """The empty library's words (docs/SETUP.md "Play a film you already have"): a file and Scan library work with no
    VPN; Get & play only once downloads can start (app/grab.py)."""
    own = f"put a film file {place}, then press Scan library"
    if downloads == "ok":
        return f"{GET_AND_PLAY}, or {own}." if admin else f"{GET_AND_PLAY}."
    if free and downloads == "vpn":  # they come over the web: the one thing that plays now comes first
        return (f"The free films on Home play now. To add your own, {own}. {grab.VPN_OFF}." if admin
                else f"The free films on Home play now. {grab.VPN_OFF}.")
    return f"{own[0].upper()}{own[1:]}. {grab.VPN_OFF}." if admin else grab.VPN_MEMBER


@router.get("")
async def collection(
    state: StateDep,
    session: SessionDep,
    q: str = Query("", max_length=200),
    kind: Literal["series", "movie", "audio"] | None = None,
    status: Literal["all", "missing", "complete", "watching"] = "all",
    sort: Literal["recent", "title", "size"] = "recent",
    added_by: str = Query("", max_length=128, description="Only items downloaded by this account"),
    page: int = Query(1, ge=1, le=10000),
    page_size: int = Query(24, ge=1, le=100),
    typing: bool = Query(False, description="A typed search (Quick Play, the search box's list): may reuse a build "
                                            "LIBRARY_Q_SECONDS old, or wait for this account's build running now "
                                            "(as any later page does)"),
    catalog: bool = Query(False, description="The search page's library group, shown above catalog rows: no "
                                             "sound-alike when a known title has exactly the name typed (#130)"),
) -> dict[str, Any]:
    from app.routers.playback import watching_changes

    builds: dict[str, tuple[float, tuple[Any, ...], tuple[Any, ...]]] | None = getattr(state, LIBRARY_BUILDS, None)
    if builds is None:
        builds = {}
        setattr(state, LIBRARY_BUILDS, builds)
    building: dict[str, tuple[tuple[Any, ...], asyncio.Future[tuple[Any, ...] | None]]] | None = getattr(
        state, LIBRARY_BUILDING, None)
    if building is None:
        building = {}
        setattr(state, LIBRARY_BUILDING, building)
    # Day 41 round 3: read before the build's rows, so a change made while it is built makes it stale at once
    changes = watching_changes(state, session.username)
    stock = await asyncio.to_thread(library_stock, state)
    # #1268 review: `changes` counts title corrections too (``watching_changes`` adds ``titlepick.generation``), so a
    # file corrected to another title (another rating) between two reads never answers from the build before it.
    key = (ratings.level_of(state, session.username), state.auth.is_admin(session.username), session.generation,
           changes, stock)
    # #130 review: only the search page lists catalog rows below this answer, so only its request holds a sound-alike
    # back behind a title named exactly as typed; the Library tab and Quick Play show no catalog row to hold it for.
    # A person with a ratings level: only the titles they may see count (as titleindex.owns).
    said = None
    if catalog:
        index = titleindex.of(state)
        keep = ratings.keeper(state, session.username) if ratings.restricted(state, session.username) else None
        said = functools.partial(index.names, keep=keep)
    shown = {"q": q, "kind": kind, "status": status, "added_by": added_by, "sort": sort, "page": page,
             "page_size": page_size, "said": said}
    # TV open speed (docs/notes/tv/open-one-build.md): a later page of one list (the TV's whole-library load asks
    # page after page) reuses its page 1's build under the same key, as a typed read does. Was: each page built the
    # whole library again, 4 pages 1.7 s of server time at the median. Page 1 always builds afresh.
    if (typing and q) or page > 1:
        prior = builds.get(session.username)
        if prior and time.monotonic() - prior[0] < LIBRARY_Q_SECONDS and prior[1] == key:
            return _answer(*prior[2], **shown)
        running = building.get(session.username)
        if running and running[0] == key:  # #248: the letter before this one is building it now: one build, shared
            shared = await asyncio.shield(running[1])
            if shared is not None:
                return _answer(*shared, **shown)
    mine: asyncio.Future[tuple[Any, ...] | None] = asyncio.get_running_loop().create_future()
    building[session.username] = (key, mine)
    try:
        build = await _collection_build(state, session, key, builds, q=q, kind=kind, status=status, sort=sort,
                                        added_by=added_by, page=page, page_size=page_size, typing=typing,
                                        catalog=catalog)
        if not isinstance(build, dict):
            mine.set_result(build)
    finally:
        if (building.get(session.username) or (None, None))[1] is mine:
            building.pop(session.username, None)
        if not mine.done():  # failed, or a corrected title built again: whoever waited builds its own
            mine.set_result(None)
    if isinstance(build, dict):  # the corrected-title retry's own answer
        return build
    return _answer(*build, **shown)


async def _collection_build(state: Any, session: Any, reuse: tuple[Any, ...],
                            builds: dict[str, tuple[float, tuple[Any, ...], tuple[Any, ...]]], *, q: str,
                            kind: str | None, status: str, sort: str, added_by: str, page: int, page_size: int,
                            typing: bool, catalog: bool) -> tuple[Any, ...] | dict[str, Any]:
    """The whole library build behind ``collection``, kept as this account's for LIBRARY_Q_SECONDS."""
    from app.routers.playback import StaleAccount, account_is, still_account

    def read_rows() -> list[dict[str, Any]]:  # off the event loop (platform's event-loop lint)
        with state.db.connect() as conn:
            got = [
                dict(r)
                for r in conn.execute(
                    "SELECT media.*, playback.position, playback.duration, playback.hidden, "
                    "playback.updated_at AS played_at FROM media "
                    "LEFT JOIN user_playback playback ON playback.media_id=media.id AND playback.username=?",
                    (session.username,),
                )
            ]
            # Day 41 round 3: a request let in for an account since removed (and maybe made again) gets nothing
            if not account_is(conn, state, session.username, session.generation):
                raise StaleAccount()
            # healthy copies first (bugfinder #156), and the copies this account switched away from
            bad.update(bad_copies(conn, [r["id"] for r in got], session.username))
            # Day 47 PR B (docs/PLAY-NOW.md "Day 47: an unfinished copy isn't yours yet"): a copy that never finished
            # downloading and that no download still holds leaves the Library, its counts and the search box's list
            gone.update(health.unfinished(conn))
            return got

    bad: set[int] = set()
    gone: set[int] = set()

    admin = reuse[1]  # the level is in the key only: the items are filtered by it below (ratings.allowed)
    corrected = titlepick.generation()
    rows = await asyncio.to_thread(read_rows)
    cached = await asyncio.to_thread(cached_titles, state)
    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in rows:
        file_kind, name, year = file_identity(row)
        key = (file_kind, normalize(name), year)
        group = groups.setdefault(key, {"kind": file_kind, "name": name, "year": year, "rows": []})
        group["rows"].append(row)
    named = await library_titles(state, list(groups.values()), cached)  # never waits out a slow catalog (day 28)
    # Merge alternate encodes/yearless filenames only after metadata confirms the same identity.
    merged: dict[Any, dict[str, Any]] = {}
    for key, g in groups.items():
        identity = (g["kind"], g["title"].id) if g["title"] else key
        if identity in merged:
            merged[identity]["rows"].extend(g["rows"])
        else:
            merged[identity] = g
    merged = split_unmatched(merged)  # two unmatched shows of one name and year: one card each (day 8)
    errors = []
    torrents_error = False
    try:
        torrents = await state.qbit.torrents()
    except QbitError:
        torrents, torrents_error = [], True
        if grab.downloads_known(state) != "vpn":  # downloads nobody set up have no status to be missing
            errors.append("Download status is unavailable; completion counts may be out of date.")
    from app.watch import finished_files, parked, qbit_complete

    # PT-71: the downloads, read once for every title, off the event loop (a path parse each: 1,200 took ~10 ms)
    fetching = await asyncio.to_thread(Fetching, torrents, state.settings.qbit_save_path)
    owners = await asyncio.to_thread(Attribution.load, state.db, fetching.known, state.settings.qbit_save_path)

    def shown(owner: str | None) -> str | None:
        # A member sees "you" for their own files and no other account's name (pentest PT-7, as member_view): this
        # also covers the contributors list and the ?added_by= filter, which only ever match "you" for them.
        return owner if admin else "you" if owner == session.username else None

    # An episode complete in a pack still fetching another stays listed and resumable (round 5, GET-AND-PLAY.md).
    # Only the downloads holding a library file are asked, through this viewer's own per-download cache (day 27).
    uncertain: set[str] = set()
    done = await finished_files(state, [*fetching.coming, *fetching.parked],
                                {r["rel_path"] for r in rows if r["root_index"] == 0}, uncertain)
    hidden: set[int] = set()  # day 47 PR B: the copies left out, for the counts below too (round 2 of #1053)
    asked: list[dict[int, dict[str, Any]]] = []
    cleared: list[dict[str, Any]] = []

    async def next_points() -> dict[int, dict[str, Any]]:
        """Continue watching's next-episode cards (``playback.next_episode_points``), asked at most once per read and
        waited for LIBRARY_NEXT_WAIT_SECONDS; none on a timeout or an error (the Library as before day 17)."""
        from app.routers.playback import next_episode_points

        if not asked:
            try:
                asked.append(await asyncio.wait_for(next_episode_points(state, session.username),
                                                    LIBRARY_NEXT_WAIT_SECONDS))
            except StaleAccount:
                raise  # day 41 round 4: the account was replaced meanwhile: 401, never "no next episodes"
            except Exception as exc:  # noqa: BLE001 - a timeout or a busy database: no next episodes this read
                log.info("next episodes for the Library failed", extra={"error": repr(exc)[:200]})
                asked.append({})
        return asked[0]

    items = []
    for g in merged.values():
        title = g["title"]
        target = target_for(title) if title else None
        local, active, coming = [], [], []
        holders: dict[int, tuple[int, dict[str, Any]]] = {}
        unfinished = set()
        for row in g["rows"]:
            if (holder := fetching.holder(row, done)) is not None:
                if parked(holder[1]):
                    continue  # day 29: an episode its pack never fetched is neither here nor coming
                coming.append(row)  # day 14: listed apart (``downloading``), for Play on a title page
                holders[holder[0]] = holder
                continue
            # Day 47 PR B: not a library file, and nothing is fetching it; unless qBittorrent says the file is complete
            # (round 2 of #1053: its word wins over a verdict). Listed below only to hand a healthy copy its place.
            if int(row["id"]) in gone and not qbit_complete(row, torrents, state.settings.qbit_save_path,
                                                            done - uncertain):
                unfinished.add(int(row["id"]))
            elif row["root_index"] == 0 and not torrents_error:
                cleared.append(row)  # day-17 review: a finished sighting, kept for a stall (below)
            match = row_match(row, target) if target else None
            season = match.seasons[0] if match and match.seasons else None
            # A special numbered differently on disk is the catalog's special (watch.catalog_episodes).
            numbers = catalog_episodes(title, season, match.episodes, row["rel_path"]) if match and title else []
            if not title and g["kind"] == "series":
                # A show the catalog doesn't know still says which episode each file is, from its name, so its
                # files list and play in episode order (day 2, F2: "Sandbox Show" listed and played S01E03 first).
                found, parsed = library_episodes(row["rel_path"])
                season, numbers = (found, sorted(parsed)) if found is not None and parsed else (None, [])
            local.append(
                {
                    "media": _item(row).model_dump(),
                    "season": season,
                    "episodes": numbers,
                    "position": row["position"] or 0,
                    "duration": row["duration"] or 0,
                    "hidden": bool(row["hidden"]),
                    "played_at": row["played_at"] or 0,
                    "added_by": shown(owners.owner(row["root_index"], row["rel_path"])),
                }
            )
        if unfinished:
            hidden.update(unfinished)
            g = {**g, "rows": [r for r in g["rows"] if int(r["id"]) not in unfinished]}
            if not g["rows"]:
                continue  # day 47 PR B: only unfinished copies: not in the Library (Get & play fetches it again)
        if target:
            for t in fetching.coming:  # PT-71: still downloading, with its details (a dead magnet's name names none)
                match = match_release(t.get("name", ""), target, strict=False)
                if isinstance(match, Match):
                    active.append(
                        {
                            "phase": "downloading",
                            "season": match.seasons[0] if match.seasons else None,
                            "seasons": match.seasons,
                            "episodes": match.episodes,
                        }
                    )
        # Bugfinder #156 (docs/LIBRARY-HEALTH.md "Healthy copies first"): a copy whose check found it bad leaves the
        # list while a healthy copy of it is here, its place carried: the TV plays the biggest copy listed.
        local = healthy_first(local, bad | unfinished, drop=True)
        if unfinished:  # round 2 of #1053: after the hand-over above, so the healthy copy keeps the place
            local = [m for m in local if int(m["media"]["id"]) not in unfinished]
        if g["kind"] == "series":
            # Episode order (specials and unnumbered files last), not the database's row order (day 2, F2).
            local.sort(key=episode_order)
        episodes = episode_inventory(title, local, active) if title and g["kind"] == "series" else []
        info = summary(episodes)
        # Only this title's files' downloads, in qBittorrent's order: each file finds the one it did in the whole list.
        downloading = await downloading_files(state, session.username, admin, coming, title,
                                              [raw for _, (_, raw) in sorted(holders.items())])
        # The same rule and order as Home's Continue watching (playback.continuing: newest updated_at first), so the
        # two rows agree. The first match in file order picked an older episode than Home (round-2 audit). Day 15: its
        # files still downloading too, and a show moves on past a finished episode (``resume_target``).
        rows_by_id = {int(r["id"]): r for r in coming}
        candidates = [
            {**d, "hidden": bool(row["hidden"]), "played_at": row["played_at"] or 0,
             "added_by": shown(owners.owner(row["root_index"], row["rel_path"]))}
            for d in downloading if (row := rows_by_id.get(int(d["media"]["id"]))) is not None]
        resume = resume_target(g["kind"], local, candidates)
        if resume is None and g["kind"] == "series" and finished_lately(local):
            # Day 17: after a finish, the next episode Continue watching names (asked once per read, shared with it).
            resume = resume_target(g["kind"], local, candidates, await next_points())
        contributors = sorted({m["added_by"] for m in local if m["added_by"]})
        items.append(
            {
                "key": f"{g['kind']}:{title.id if title else g['rows'][0]['id']}",
                "kind": g["kind"],
                "name": title.title if title else titlepick.shown(g["name"]),
                "year": title.year if title else g["year"],
                "title": {**title.model_dump(exclude={"episodes"}), "episodes": []} if title else None,
                "files": local,
                "file_count": len(g["rows"]),
                "size": sum(r["size"] for r in g["rows"]),
                "mtime": max(r["mtime"] for r in g["rows"]),
                "summary": info,
                "seasons": [
                    {"season": s, **summary([{**e, "season": 1} for e in episodes if e["season"] == s])}
                    for s in sorted({e["season"] for e in episodes if e["season"] > 0})
                ],
                "metadata_available": bool(episodes) if g["kind"] == "series" else bool(title),
                "resume": resume,
                # Bug #61: what the card's Play offers after a finished episode, as the show page decides it.
                "next": library_next(local, episodes) if episodes else None,
                "added_by": contributors,
                "downloading": downloading,
                # Day 34 (review of #473): a name the catalog has no title for passes no catalog adult rule; the name
                # rule (family.adult_name), on the name and on every file's own name, marks it: the search index and
                # Home's row leave it out, and a member never gets it at all (below).
                "adult": not title and (family.adult_name(titlepick.shown(g["name"])) or adult_files(g["rows"])),
            }
        )
    if not torrents_error and named:
        # Day 24: the search box's local index learns the library: titles with a finished file, the same for every
        # account (a stalled qBittorrent lists files still coming as finished: not learnt from). Day 28: nor a read
        # whose lookups were still out, which would unflag the titles it couldn't name yet.
        # Day 34: nor the ones the catalog has no title for, which the box lists and the respell never overrides.
        titleindex.of(state).library([g["title"] for g in items if g["title"] and g["files"]],
                                     [(g["key"], g["kind"], g["name"], g["year"]) for g in items
                                      if not g["title"] and g["files"] and g["kind"] != "audio" and not g["adult"]])
    if not admin:  # round 3 of #473: a member gets no flagged name, on any page (FAMILY-SAFE.md: never a member)
        items = [g for g in items if not g["adult"]]
    if ratings.restricted(state, session.username):
        # Day 36 (docs/PARENTAL.md): a file whose title isn't matched has no rating: fail closed, like an unrated one
        kept = [g for g in items if g["title"] and ratings.allowed(state, session.username, g["title"]["id"])]
        ratings.counted("library", len(items) - len(kept))
        items = kept
    if cleared:
        # Day-17 review (docs/SECURITY.md "PT-57"): the downloads folder's files qBittorrent just found in no unfinished
        # download, kept for a later stall (``media._keep_finished``: at most once a day a file, in the background)
        from app.routers.media import _keep_finished

        _keep_finished(state, cleared)
    stats = {
        "series": sum(g["kind"] == "series" for g in items),
        "movies": sum(g["kind"] == "movie" for g in items),
        "episodes": sum(g["summary"]["ready"] for g in items),
        "missing": sum(g["summary"]["missing"] for g in items),
        "files": len(rows) - len(hidden),  # round 2 of #1053: the copies left out count nowhere
        "size": sum(r["size"] for r in rows if int(r["id"]) not in hidden),
        # Day 32, round 2: "Download a film or show to get started" was a dead end on an install without a VPN. #412
        # review N1: the Library's own qBittorrent read answered, so downloads work now (a VPN added since); else Home's
        # last reading. Never an ask of its own (the #412 follow-up): Home and the start reading keep it fresh.
        "empty": (empty_words(admin, "ok" if not torrents_error else grab.downloads_known(state),
                              freefilms.enabled(state), film_place(PurePosixPath(state.settings.downloads_dir)))
                  if len(rows) == len(hidden) else None),
        # Day 30 (docs/DOWNLOADS.md "Day 30: Downloads in family words"): the filter names people, not "Removed
        # account"; round 12 (UX pass 2 area 18): nor the team's measuring accounts (`probe-getplay-…`, …).
        "contributors": sorted(u for u in {u for g in items for u in g["added_by"]} - {REMOVED_ACCOUNT}
                               if not PROBE_ACCOUNT.match(u)),
    }
    # Day 41 round 4 (desk P1, docs/SECURITY.md "Day 41"): asked once more after the last per-account read (the next
    # episodes, the downloads' "you"), before anything is kept or answered. ``read_rows`` checked only the rows: an
    # account replaced while the next episodes were resolved answered 200 with the new account's 815 s point.
    await still_account(state, session.username, session.generation)
    if titlepick.generation() != corrected:
        # A title was corrected meanwhile: its old one must not decide who sees the file (docs/PARENTAL.md).
        # Pass every Query parameter (#130 review r2): one left out is FastAPI's Query object, which is truthy.
        return await collection(state, session, q=q, kind=kind, status=status, sort=sort, added_by=added_by, page=page,
                                page_size=page_size, typing=typing, catalog=catalog)
    build = (items, stats, errors, torrents_error, named)
    now = time.monotonic()  # one entry an account, each gone LIBRARY_Q_SECONDS on: no cap, so none evicts another's
    for name in [n for n, b in builds.items() if now - b[0] >= LIBRARY_Q_SECONDS]:
        builds.pop(name, None)
    builds[session.username] = (now, reuse, build)
    return build


def player_answer(result: dict[str, Any]) -> dict[str, Any]:
    """A title's availability for the store app and the demo (app/playeronly.py): what's here and nothing on its way."""
    result = {**result, "downloads": [], "downloads_error": None}
    if isinstance(result.get("episodes"), list):
        episodes = [{**e, "status": "missing"} if e.get("status") == "downloading" else e for e in result["episodes"]]
        result.update(episodes=episodes, summary=summary(episodes))
    return result


EMPTY_PLAYER = "Nothing in your library yet. Add films on your server, and they show up here."


def _files_only(items: list[dict[str, Any]], stats: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The library as the store app and the demo see it: titles with a file, in copies (the build is shared with the
    person's browser). What is downloading counts as not here."""
    def counts(s: dict[str, Any]) -> dict[str, Any]:
        return {**s, "missing": s["missing"] + s["downloading"], "downloading": 0} if s.get("downloading") else s

    def one(g: dict[str, Any]) -> dict[str, Any]:
        up = g.get("next")
        if up and up.get("status"):
            up = {**up, "status": playeronly.settled(up["status"])}
        return {**g, "downloading": [], "summary": counts(g["summary"]), "next": up,
                "seasons": [counts(s) for s in g["seasons"]]}

    mine = [one(g) for g in items if g["files"]]
    return mine, {**stats, "series": sum(g["kind"] == "series" for g in mine),
                  "movies": sum(g["kind"] == "movie" for g in mine),
                  "empty": None if mine else EMPTY_PLAYER}


def _answer(items: list[dict[str, Any]], stats: dict[str, Any], errors: list[str], torrents_error: bool, named: bool,
            *, q: str, kind: str | None, status: str, added_by: str, sort: str, page: int,
            page_size: int, said: Callable[[str], bool] | None = None) -> dict[str, Any]:
    """One page of a library build, filtered and sorted (never changes the build, which a ``q`` read reuses). ``said``:
    whether a known title has exactly the name typed (TitleIndex.names), which holds sound-alikes back; None (any page
    but the search page's library group): sound-alikes are always looked for (#130)."""
    if playeronly.asked():
        items, stats = _files_only(items, stats)
        errors, torrents_error = [], False
    def wanted(g: dict[str, Any], named: Callable[[str, str], bool]) -> bool:
        return (
            (not kind or g["kind"] == kind)
            and (not q or named(q, g["name"]))
            and (not added_by or added_by in g["added_by"])
            and (
                status == "all"
                or (status == "missing" and g["summary"]["missing"] > 0)
                or (status == "complete" and (g["summary"]["complete"] or (g["kind"] != "series" and g["files"])))
                or (status == "watching" and g["resume"])
            )
        )

    # Round 13 (docs/PLAY-NOW.md "Round 13: a typo still finds the library copy"): the name as people type it (accents,
    # the article, punctuation), and when nothing holds it, the names a typo away, as the catalog's search forgives.
    filtered = [g for g in items if wanted(g, name_has)]
    if q and not filtered:
        filtered = [g for g in items if wanted(g, near_name)]
    # #130 (docs/PLAY-NOW.md "#130: a name spelled as it sounds"): and then the names that sound like it ("blooey" is
    # Bluey), unless, on the search page, a known title has exactly the name typed: this group goes above its row.
    if q and not filtered and not (said is not None and said(q)):
        like = hearing(q)
        filtered = [g for g in items if wanted(g, lambda _q, name: like(name))]
    filtered.sort(
        key=lambda g: g["name"].casefold() if sort == "title" else -g["size"] if sort == "size" else -g["mtime"]
    )
    return {
        "items": filtered[(page - 1) * page_size : page * page_size],
        "total": len(filtered),
        "stats": stats,
        "errors": errors,
        "downloads_available": not torrents_error,
        # Round 2: some films still wait for the catalog's name, so the page doesn't keep this answer (cachedApi).
        # Not "partial": availability?library=true answers that on every read, and the page keeps it a minute.
        "naming": not named,
    }


@router.get("/series/{identity}/episodes")
async def inventory(identity: str, state: StateDep, session: SessionDep) -> dict[str, Any]:
    if not re.fullmatch(r"tt\d{5,12}", identity):
        raise HTTPException(422, "Invalid series ID")
    ratings.require(state, session.username, identity)  # day 36
    title = await state.entertainment.detail("series", identity, account=session.username)  # PT-88
    avail = await availability(state, title, set(), session.username)
    if playeronly.asked():
        avail = player_answer(avail)
    episodes = episode_inventory(title, avail["local"], avail["downloads"])
    return {
        "title": title.model_dump(),
        "episodes": episodes,
        "summary": summary(episodes),
        "downloads_error": avail["downloads_error"],
    }


def release_candidates(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [r for c in [*payload["choices"], *payload["packs"]] for r in [c["release"], *c["alternates"]]
            if not r.get("manual_only")]


TIER_RANK = {"2160": 4, "1080": 3, "720": 2, "sd": 1, "unknown": 0, "cam": -1}


async def owned_quality(state: Any, title: Title, episodes: list[dict[str, Any]]) -> dict[tuple[int, int], str]:
    """The best quality tier of each episode on disk, parsed from its file name: (season, episode) -> tier."""
    ids = {mid: (e["season"], e["episode"]) for e in episodes if e["status"] == "ready" for mid in e["media_ids"]}
    if not ids:
        return {}

    def rows() -> list[Any]:
        with state.db.connect() as conn:
            marks = ",".join("?" * len(ids))
            return conn.execute(f"SELECT id, rel_path FROM media WHERE id IN ({marks})", list(ids)).fetchall()  # noqa: S608

    target = target_for(title)
    best: dict[tuple[int, int], str] = {}
    for row in await asyncio.to_thread(rows):
        match = match_release(PurePosixPath(row["rel_path"]).name, target, strict=False)
        tier = match.quality.tier if isinstance(match, Match) else "unknown"
        key = ids[row["id"]]
        if TIER_RANK[tier] > TIER_RANK.get(best.get(key, "cam"), -1):
            best[key] = tier
    return best


def downgrades(release: dict[str, Any], owned: dict[tuple[int, int], str]) -> list[dict[str, Any]]:
    """Owned episodes this release also contains in a lower quality than the copy on disk."""
    mine = TIER_RANK.get(release.get("tier", "unknown"), 0)
    return [
        {"season": s, "episode": e, "owned": tier}
        for (s, e), tier in sorted(owned.items())
        if TIER_RANK[tier] > mine and covers(release, {"season": s, "episode": e})
    ]


def covers(release: dict[str, Any], episode: dict[str, Any]) -> bool:
    if release["kind"] in {"episode", "multi"}:
        return episode["season"] in release["seasons"] and episode["episode"] in release["episodes"]
    return (not release["seasons"] and release["kind"] == "series") or episode["season"] in release["seasons"]


@router.get("/series/{identity}/plan")
async def completion_plan(
    identity: str, state: StateDep, session: SessionDep, season: int | None = Query(None, ge=0, le=500)
) -> dict[str, Any]:
    data = await inventory(identity, state, session)
    if data["downloads_error"]:
        raise HTTPException(503, "Restore download status before planning; existing downloads cannot be checked.")
    title = Title.model_validate(data["title"])
    missing = [
        e
        for e in data["episodes"]
        if e["status"] == "missing" and (e["season"] == season if season is not None else e["season"] > 0)
    ]
    remaining = list(missing)
    selected: list[dict[str, Any]] = []
    errors: list[str] = []
    owned = await owned_quality(state, title, data["episodes"])
    # Each lookup waits a bounded time, then uses what its sources have answered so far; the searches carry
    # on in the background, so asking again shortly finds more. One overall 80 s wait used to discard partial
    # results: a slow source held the first lookup past it and the plan reported nothing found.
    deadline = time.monotonic() + PLAN_SECONDS
    incomplete = capped = False
    from app.routers.entertainment import search_slot, searching, starts_search

    async def lookup(s: int | None, ep: int | None) -> list[dict[str, Any]]:
        nonlocal incomplete, capped
        wait = min(LOOKUP_SECONDS, deadline - time.monotonic())
        if wait <= 0:
            incomplete = True  # out of time: don't start more searches
            return []
        # A lookup that starts a new search is charged like the release chooser's (pentest PT-6: up to 26 searches
        # per plan request, outside the round-5 per-account and server-wide caps). Past them it is skipped.
        key = (session.username, title.kind, title.id, s, ep)  # the member's own lookups (PT-88b)
        if starts_search(state, key, False):
            try:
                # Its own pool, so Play is never refused for it; waiting there counts against the lookup's time.
                await search_slot(state, session.username, pool="plan", patience=wait)
            except HTTPException as exc:
                if exc.status_code != 429:
                    raise
                incomplete = capped = True
                return []
            searching(state, "plan").add(key)
        # Settled: a good local-index answer is enough to plan with; public sources top it up in the background.
        result = await state.releases.find(title, s, ep, wait=wait, settled=True, account=session.username)
        incomplete = incomplete or not result.get("complete", True)
        errors.extend(e["message"] for e in result["errors"])
        return release_candidates(result)

    def pick(candidates: list[dict[str, Any]]) -> bool:
        nonlocal remaining
        viable = [
            r
            for r in candidates
            if r["availability"]["level"] != "none"
            and r.get("english", True)
            and r.get("tier") != "cam"
            and any(covers(r, ep) for ep in remaining)
        ]
        if not viable:
            return False

        # Never trade owned episodes for a lower quality when something else covers the gaps (an 82 GB 720p
        # series pack would have replaced an owned 2160p episode: round-2 audit); then cover the most gaps,
        # then prefer well-shared copies, then the existing quality ranking.
        def priority(release: dict[str, Any]) -> tuple[bool, int, int, bool, float]:
            scope = release["seasons"] or sorted({e.season for e in title.episodes if e.season > 0})
            extra = len([s for s in scope if s != season]) if season is not None else 0
            return (
                bool(downgrades(release, owned)),
                -sum(covers(release, e) for e in remaining),
                extra,
                (release.get("seeders") or 0) < GOOD_SEEDERS,
                -release.get("score", 0),
            )

        viable.sort(key=priority)
        chosen = viable[0]
        covered = [e for e in remaining if covers(chosen, e)]
        lowered = downgrades(chosen, owned)
        # Per-season packs or other qualities for the same gaps, so the plan is a choice, not one take-it pack.
        alternatives = [r for r in viable[1:] if r["key"] != chosen["key"] and any(covers(r, e) for e in covered)]
        selected.append(
            {
                "release": chosen,
                "episodes": [{"season": e["season"], "episode": e["episode"]} for e in covered],
                "alternatives": alternatives[:3],
                "downgrades": lowered,
                "warning": (
                    f"Includes {len(lowered)} episode{'s' if len(lowered) != 1 else ''} you already have in better "
                    f"quality; this copy is {chosen.get('tier_label') or 'lower quality'}."
                    if lowered else None
                ),
            }
        )
        remaining = [e for e in remaining if e not in covered]
        return True

    async def search_plan() -> None:
        nonlocal remaining
        if not remaining:
            return
        broad = await lookup(None, None)
        # A full-series pack can fill gaps across many seasons in a single download.
        if season is None:
            # ...unless it lowers the quality of episodes already owned: per-season picks below still weigh it.
            pick([r for r in broad if r["kind"] == "series" and not downgrades(r, owned)])
        seasons = sorted({e["season"] for e in remaining})
        semaphore = asyncio.Semaphore(3)

        async def limited_lookup(s: int, ep: int | None) -> list[dict[str, Any]]:
            async with semaphore:
                return await lookup(s, ep)

        outcomes = await asyncio.gather(*(limited_lookup(s, None) for s in seasons))
        if season is None and remaining:
            # The whole-show lookup has kept searching meanwhile (the public sources top up a thin local answer):
            # a series pack found since still beats per-season packs. It answers at once; nothing is re-queried.
            broad = await lookup(None, None)
            pick([r for r in broad if r["kind"] == "series" and not downgrades(r, owned)])
        for s, found in zip(seasons, outcomes, strict=True):
            if not any(e["season"] == s for e in remaining):
                continue
            candidates = [r for r in broad if r["kind"] in {"season", "series"} and s in r["seasons"]]
            pick([*candidates, *found])
        # Bound individual searches for very large shows; unresolved gaps remain visible.
        individual = list(remaining)[:24]
        outcomes = await asyncio.gather(*(limited_lookup(ep["season"], ep["episode"]) for ep in individual))
        for ep, found in zip(individual, outcomes, strict=True):
            if ep not in remaining:
                continue
            pick(found)

    await search_plan()
    # Not an error: web prefixed errors with "Some sources could not be checked:", which read as
    # "Some sources could not be checked: Some sources were still searching…" (round-2 audit).
    notes = ["Some sources were still searching; check again shortly for more."] if incomplete else []
    if capped:
        notes = ["Lots of searches are running right now, so some episodes weren’t looked up. Check again in a minute."]
    return {
        "incomplete": incomplete,
        "notes": notes,
        "title": title.title,
        "season": season,
        "missing": len(missing),
        "downloads": selected,
        "covered": len(missing) - len(remaining),
        "unresolved": remaining,
        "size": sum(x["release"].get("size_bytes") or 0 for x in selected),
        "errors": list(dict.fromkeys(errors)),
        "note": "Season and series packs may include episodes you already have. Future episodes are excluded.",
    }


class ForgetRequest(BaseModel):
    token: str = Field(min_length=1, max_length=64)
    count: int = Field(ge=1)


@router.post("/forget")
async def forget_missing(body: ForgetRequest, state: StateDep, session: AdminCsrfDep) -> dict[str, int]:
    """Day 31 (docs/LIBRARY-HEALTH.md "The marker redesign", #401 review): Settings' "Forget them", after a
    confirmation that names the count. At once and under the scan lock, it removes exactly the held rows the page
    showed (``token``, ``count``), only while their drive is there and readable; anything else answers 409 and removes
    nothing. The administrator's word only, never a file's."""
    try:
        removed = await asyncio.to_thread(state.indexer.forget, body.token, body.count)
    except ForgetRefused as exc:  # #401 S5: busy is "try again" (503); changed or unreadable is "look again" (409)
        code = status.HTTP_503_SERVICE_UNAVAILABLE if exc.code == "busy" else status.HTTP_409_CONFLICT
        raise HTTPException(code, str(exc)) from exc
    return {"forgotten": removed}
