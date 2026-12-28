"""What to call a library file on screen: the catalog title (and episode), not the file name.

"Skalvan (1922) Criterion (1080p BluRay x265 10bit Reelsmith).mkv" becomes "Skälvan" · "1922";
"Larkspur.S01E02.720p.WEB.mkv" becomes "Larkspur" · "S1 E2 · Part Two" (day 15). Files the catalog does
not know keep a cleaned file name (release tags removed). Results are cached per file.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Collection
from typing import Any

from app import titlepick
from app.entertainment import Title
from app.providers import ProviderError
from app.releases import normalize

CACHE_SECONDS = 600.0
YEAR_SLACK = 8  # a re-release or festival year in the catalog (Skälvan is listed as 1929)

_cache: dict[tuple[int, str], tuple[float, dict[str, Any]]] = {}
_cache_titles = 0  # the corrected titles (``titlepick.generation``) _cache was made with


def _kept() -> dict[tuple[int, str], tuple[float, dict[str, Any]]]:
    """``_cache``, emptied when somebody corrected a title: a person's ratings level is decided on it."""
    global _cache_titles
    if _cache_titles != (now := titlepick.generation()):
        _cache.clear()
        _cache_titles = now
    return _cache


def _year(text: str) -> int | None:
    found = re.search(r"(?:19|20)\d\d", text or "")
    return int(found.group()) if found else None


async def _by_name(state: Any, kind: str, name: str, year: str, cached: list[Title]) -> Title | None:
    """Exact-name match tolerant of a few years' difference; the library's resolver needs the year
    to agree exactly, which misses re-release years. A film without a year is the catalog's to settle, as there."""
    from app.routers.library import nameless

    if nameless(kind, name, year) or titlepick.tag(name) is not None:
        return None
    wanted = normalize(name)
    known = cached if year or kind != "movie" else []
    candidates: dict[str, Any] = {t.id: t for t in known if t.kind == kind and normalize(t.title) == wanted}
    if not candidates:
        try:
            page = await asyncio.wait_for(state.entertainment.browse(kind, name, "", 0), 8)
        except (ProviderError, asyncio.TimeoutError):
            return None
        candidates = {t["id"]: t for t in page["items"] if normalize(t["title"]) == wanted}
    rows = [(i, _year(t.year if isinstance(t, Title) else t["year"])) for i, t in candidates.items()]
    rows = [(i, y) for i, y in rows if y is not None]  # year-less entries are unreleased stubs
    target = _year(year)
    if target is not None:
        rows = sorted((r for r in rows if r[1] is not None and abs(r[1] - target) <= YEAR_SLACK),
                      key=lambda r: abs((r[1] or 0) - target))
    if len(rows) != 1 and not (target is not None and rows):
        return None
    found = candidates[rows[0][0]]
    if isinstance(found, Title):
        return found
    try:
        return await asyncio.wait_for(state.entertainment.detail(kind, rows[0][0]), 8)
    except (ProviderError, asyncio.TimeoutError):
        return None


def _fallback(kind: str, name: str, year: str) -> dict[str, Any]:
    return {"title": titlepick.shown(name), "subtitle": year, "kind": kind, "title_id": None, "backdrop": None,
            "poster": None, "season": None, "episode": None}


def episode_short(season: int, first: int, last: int | None = None) -> str:
    """Day 15 (docs/STREAMING.md "Day 15: server", item 3): an episode's label in the one form every screen shows,
    "S1 E3" (and an en dash to the last episode of a file holding two): the web sheet's (app.js epShort), the TV's and
    Android's. ``describe`` said "S1 · E3", which the TV and Android rewrote (their ``episodeText``) and the web player
    showed as it was."""
    return f"S{season} E{first}" + (f"–{last}" if last is not None and last > first else "")


_DAY8_EPISODE = re.compile(r"^S(\d+) E(\d+)(?=$|[ –])")


def day8_label(subtitle: str) -> str:
    """``subtitle`` with a leading "S1 E3" in the form before day 15, "S1 · E3" (anything else as it is): for
    ``/display``'s ``next.subtitle``, which the installed Android and Roku apps cut at its second " · " for the
    episode's name (Continuity.kt ``serverNext``, Api.brs ``csNextFromDisplay``, day 8). ``next.episode_title`` says
    the name alone."""
    return _DAY8_EPISODE.sub(r"S\1 · E\2", subtitle)


def episode_name(subtitle: str) -> str:
    """The episode's own name in a ``describe`` subtitle ("S1 E3 · Pilot" → "Pilot"), or "" (none, or no episode)."""
    found = re.match(r"S\d+ E\d+(?:–\d+)? · (.+)$", subtitle)
    return found.group(1) if found else ""


def described_at(row: Any) -> float | None:
    """When ``describe``'s kept answer for this row was made (time.monotonic), or None: none kept. Day 36 round 4: a
    copy of it kept elsewhere ages from then, not from when it was copied."""
    hit = _kept().get((int(row["id"]), str(row["rel_path"])))
    return hit[0] if hit else None


async def describe(state: Any, row: Any, cached: list[Title] | None = None) -> dict[str, Any]:
    """Display title, subtitle (year, or "S1 E2 · Episode title"; day 15, ``episode_short``) and catalog artwork for a
    media row."""
    row = dict(row)
    key = (int(row["id"]), str(row["rel_path"]))
    while True:
        hit = _kept().get(key)
        if hit and hit[0] > time.monotonic() - CACHE_SECONDS:
            return hit[1]
        corrected = titlepick.generation()
        result = await _describe(state, row, cached)
        if titlepick.generation() == corrected:
            break  # else a title was corrected while the catalog was asked: this may be the old one
    _kept()[key] = (time.monotonic(), result)
    if len(_cache) > 2000:
        for stale in sorted(_cache, key=lambda k: _cache[k][0])[:500]:
            _cache.pop(stale, None)
    return result


async def _describe(state: Any, row: dict[str, Any], cached: list[Title] | None) -> dict[str, Any]:
    from app.routers.library import cached_titles, file_identity, resolve_title
    from app.watch import library_episodes, row_match, target_for

    kind, name, year = file_identity(row)
    result = _fallback(kind, name, year)
    if kind == "series":
        # A show the catalog doesn't know still names the episode, from the file name (day 2, F2: the player showed
        # "Sandbox Show" and no episode). A catalog match below replaces this with its own label.
        found, parsed = library_episodes(str(row["rel_path"]))
        if found is not None and parsed:
            first, last = min(parsed), max(parsed)
            result.update(subtitle=episode_short(found, first, last), season=found, episode=last)
    if kind != "audio":
        if cached is None:
            cached = await asyncio.to_thread(cached_titles, state)
        try:
            title = await asyncio.wait_for(resolve_title(state, kind, name, year, cached), 10)
        except asyncio.TimeoutError:
            title = None
        if title is None:
            title = await _by_name(state, kind, name, year, cached)
        if title is not None:
            subtitle = year or title.year[:4]
            season = episode = None
            if title.kind == "series":
                match = row_match(row, target_for(title))
                subtitle = ""
                if match and match.seasons and match.episodes:
                    season, first = match.seasons[0], match.episodes[0]
                    label = episode_short(season, first, match.episodes[-1])
                    named = next((e.title for e in title.episodes if e.season == season and e.episode == first), "")
                    subtitle = f"{label} · {named}" if named and not named.lower().startswith("episode") else label
                    episode = match.episodes[-1]  # the player offers the episode after the file's last one
            result = {"title": title.title, "subtitle": subtitle, "kind": title.kind, "title_id": title.id,
                      "backdrop": title.backdrop, "poster": title.poster, "season": season, "episode": episode}
    return result


# ----- Day 8 (docs/EPISODES.md "Day 8: server"): the next episode on the NAS, for /display's ``next``
#
# The web player found the next library file itself (app.js findLibraryNext, day 7) and only for a show the catalog
# doesn't know; the TV and phone apps had nothing. /display now names it for any episode the library knows: the
# library file of the same show after this one in episode order (the lowest season, then first episode, past this
# file's last), never a special (season 0) or a file whose name gives no episode. "The same show": for a matched one,
# every library file the library page groups under that catalog title; for an unmatched one, the files of its name
# and year, from this file's own card when two folders hold the same episode (``library.show_parts``).
NEXT_LOOKUP_SECONDS = 10.0


def _series_rows(db: Any) -> list[dict[str, Any]]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id, rel_path, root_index, kind, title, mime, size, mtime FROM media WHERE kind = 'video'")]


SeriesGroups = dict[tuple[str, str], tuple[str, list[dict[str, Any]]]]


def series_groups(db: Any) -> SeriesGroups:
    """Every library video that names a show, grouped by (normalized name, year) as ``(name, rows)``. Blocking: a
    query and a ``file_identity`` + ``normalize`` per row (5,000 rows took ~65 ms), so callers run it in a thread.
    Day-16 review: was done on the event loop for each ``episodes_after``, up to 12 times per Continue watching read
    (``playback._next_cards``, which now groups once per read and passes the groups to each)."""
    from app.routers.library import file_identity

    groups: SeriesGroups = {}
    for other in _series_rows(db):
        kind, other_name, other_year = file_identity(other)
        if kind == "series":
            groups.setdefault((normalize(other_name), other_year), (other_name, []))[1].append(other)
    return groups


async def episodes_after(state: Any, row: Any, named: dict[str, Any],
                         groups: SeriesGroups | None = None) -> list[tuple[dict[str, Any], int, list[int]]]:
    """The show's library files after this one (``named``: its ``describe``), as (row, season, episodes), in
    watching order. Every file of the library, finished or not: the caller drops the ones still downloading.
    ``groups``: ``series_groups``, when the caller looks up several shows at once (else grouped here, in a thread)."""
    from app.routers.library import cached_titles, file_identity, resolve_title, show_parts
    from app.watch import catalog_episodes, library_episodes, row_match, target_for

    row = dict(row)
    season, last = named.get("season"), named.get("episode")
    if named.get("kind") != "series" or not season or last is None:
        return []
    if groups is None:
        groups = await asyncio.to_thread(series_groups, state.db)
    _kind, name, year = file_identity(row)
    own = (normalize(name), year)
    found: list[tuple[dict[str, Any], int, list[int]]] = []
    title_id = named.get("title_id")
    if title_id:
        cached = await asyncio.to_thread(cached_titles, state)
        title = next((t for t in cached if t.id == title_id and t.episodes), None)
        try:
            title = title or await asyncio.wait_for(state.entertainment.detail("series", title_id), 8)
        except (ProviderError, asyncio.TimeoutError):
            return []
        names = {own[0], normalize(title.title)}

        async def same_show(key: tuple[str, str]) -> bool:
            if key == own:
                return True  # describe matched this file's group already (maybe through _by_name)
            match = await resolve_title(state, "series", groups[key][0], key[1], cached)
            return match is not None and match.id == title_id

        keys = [key for key in groups if key[0] in names or titlepick.tag(groups[key][0]) == title_id]
        try:
            kept = await asyncio.wait_for(asyncio.gather(*(same_show(k) for k in keys)), NEXT_LOOKUP_SECONDS)
        except asyncio.TimeoutError:
            kept = [k == own for k in keys]
        target = target_for(title)
        for key, same in zip(keys, kept, strict=True):
            for other in groups[key][1] if same else []:
                match = row_match(other, target)
                if match and match.seasons and match.episodes:
                    numbers = catalog_episodes(title, match.seasons[0], match.episodes, other["rel_path"])
                    found.append((other, match.seasons[0], sorted(numbers)))
    else:
        members = groups.get(own, ("", []))[1]
        parts = show_parts(members)  # the library page's card of this file (day-8 review: copies stay one show)
        if parts is not None:
            mine = next((p for m, p in zip(members, parts, strict=True) if m["id"] == row["id"]), None)
            members = [m for m, p in zip(members, parts, strict=True) if p == mine]
        for other in members:
            other_season, episodes = library_episodes(other["rel_path"])
            if other_season is not None and episodes:
                found.append((other, other_season, sorted(episodes)))
    after = [(r, s, e) for r, s, e in found if r["id"] != row["id"] and s > 0
             and (s > season or (s == season and e[0] > last))]
    return sorted(after, key=lambda f: (f[1], f[2][0], str(f[0]["rel_path"]).casefold()))


# Round 13: "1x02" names too (one form for people, "S1 E2"; docs/UI.md "Round 13").
_EPISODE = re.compile(r"(?i)\bs(\d{1,2})[ -]*e(\d{1,3})|\b(\d{1,2})x(\d{2,3})\b")
_SEASONS = re.compile(r"(?i)\b(?:s|seasons?[ -]*)(\d{1,2})[ ]*[-–~][ ]*(?:s|season[ -]*)?(\d{1,2})\b")
_SEASON = re.compile(r"(?i)\b(?:s|season[ -]*)(\d{1,2})\b")
# Abbreviations whose period is part of the title ("Dr. Strangelove"), not a word separator.
_ABBREVIATION = re.compile(r"\b(Dr|Mr|Mrs|Ms|St|Jr|Sr|Vs|Vol)\.(?=[\s._]*[A-Za-z0-9])")


def _name_parts(name: str) -> tuple[str, str, str]:
    """A release or file name as (title, year, episode label), the title cleaned as display_title says."""
    from app.releases import _clean_name
    from app.routers.library import _split_year

    cleaned, _ = _clean_name(re.sub(r"(?i)\.torrent$", "", name.strip()))
    cleaned = _ABBREVIATION.sub(lambda m: f"{m.group(1)}\x00", cleaned)
    text = re.sub(r"[._]+", " ", cleaned).replace("\x00", ". ")
    text = re.sub(r"\s+", " ", text)
    label = ""
    if marker := _EPISODE.search(text):
        season, episode = (marker.group(1), marker.group(2)) if marker.group(1) else (marker.group(3), marker.group(4))
        label = f"S{int(season)} E{int(episode)}"  # round 13: the person-facing form everywhere (was "S1 · E2")
    elif (marker := _SEASONS.search(text)) and int(marker.group(2)) > int(marker.group(1)):
        label = f"Seasons {int(marker.group(1))}–{int(marker.group(2))}"
    elif marker := _SEASON.search(text):
        label = f"Season {int(marker.group(1))}"
    head, year = _split_year(text[: marker.start()] if marker else text)
    head = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", head)
    head = _STRAY_DASH.sub(" ", head)  # "the -matrix": a dash on one side of a word only ("Spider-Man" keeps its)
    return re.sub(r"\s+", " ", head).strip(" ()[]-_"), year, label


_STRAY_DASH = re.compile(r"(?:(?<=\s)|^)-+(?=\w)|(?<=\w)-+(?=\s|$)")


def display_title(name: str) -> str:
    """The one name for a release or file on screen, used by Downloads, the activity log and Account details:
    "Nosferatu (1922)", "Larkspur · S1 E2", "Larkspur · Season 1", "Larkspur · Seasons 1-4" (en dash), not the release name
    ("www.UIndex.org - Nosferatu.1922.1080p.BluRay.x264-GRP"). Uses the library's own name rules (site
    prefixes and group tags dropped, the title cut at the year or the release tags). No catalog lookup: callers
    that know the catalog use download_title, or the catalog title itself."""
    if not name:
        return name
    head, year, label = _name_parts(name)
    if not head:
        return name
    if label:
        return f"{head} · {label}"
    return f"{head} ({year})" if year else head


CATALOG_SECONDS = 60.0  # the Downloads page polls every 3 s per viewer: its name index is rebuilt at most this often
_catalog: dict[str | None, tuple[Any, float, dict[str, list[Title]]]] = {}  # viewer -> (whose catalog, at, index)


def catalog_names(state: Any, account: str | None = None) -> dict[str, list[Title]]:
    """The titles in the metadata cache by normalize()d name, for download_title (blocking: a worker thread): the
    shared rows and the viewer's (``account``) own, never another member's (PT-88b: what one member opened changed
    another's download names). No upstream lookups: a title its viewer pressed Play or Download on has had its sheet
    open, so it is cached."""
    hit = _catalog.get(account)
    if hit and hit[0] is state.entertainment and hit[1] > time.monotonic() - CATALOG_SECONDS:
        return hit[2]
    names: dict[str, list[Title]] = {}
    try:
        for t in state.entertainment.cached_titles(account):
            names.setdefault(normalize(t.title), []).append(t)
    except Exception:  # noqa: BLE001 - names fall back to the cleaned release name, never an error for the page
        return {}
    if len(_catalog) > 64:  # viewers kept: a family is about 6
        _catalog.clear()
    _catalog[account] = (state.entertainment, time.monotonic(), names)
    return names


def download_match(name: str, catalog: dict[str, list[Title]] | None = None) -> Title | None:
    """The one catalog title a download's name (and year) names, else None (``download_title``; day 36: whose
    rating a person with a level is checked against)."""
    if not name or not catalog:
        return None
    head, year, label = _name_parts(name)
    candidates = [t for t in catalog.get(normalize(head), []) if not label or t.kind == "series"]
    target = _year(year)
    if target is not None:
        dated = [(abs(y - target), t) for t in candidates if (y := _year(t.year)) is not None
                 and abs(y - target) <= YEAR_SLACK]
        best = min((d for d, _ in dated), default=None)
        candidates = [t for d, t in dated if d == best]
    return candidates[0] if len({t.id for t in candidates}) == 1 else None


def download_titles(name: str, media_ids: Collection[int], catalog: dict[str, list[Title]],
                    path: str = "") -> list[Title | None]:
    """The titles a download holds: those somebody corrected its library files to, and what its name says
    (``download_match``) for the files nobody corrected. None = no title known. Before it has library files: the
    correction they will take (``path``: where it's saved in the downloads folder)."""
    found: dict[str, Title | None] = {}
    for pick in {titlepick.picked(media_id) for media_id in media_ids} or {titlepick.coming(name, path)}:
        if pick is None:
            title = download_match(name, catalog)
        elif not pick.title_id:
            title = None
        else:
            known = [t for t in catalog.get(normalize(pick.title), []) if t.id == pick.title_id]
            title = known[0] if known else Title(id=pick.title_id, kind=pick.kind, title=pick.title, year=pick.year)
        found[title.id if title else ""] = title
    return list(found.values())


def named_title(name: str, catalog: dict[str, list[Title]]) -> Title | None:
    """The title of a download known by its name only (a removed one, an old add), corrected like its files were."""
    return download_titles(name, (), catalog)[0]


def download_title(name: str, catalog: dict[str, list[Title]] | None = None) -> str:
    """display_title, with the catalog's own title when the cache knows exactly one title by that name (and year):
    a member's "the -matrix 1999 1080p" download reads "The Matrix (1999)", as its title sheet does (day 1)."""
    return titled(name, named_title(name, catalog or {}))


def titled(name: str, title: Title | None) -> str:
    """A download's name on screen, once its title is known."""
    if title is None:
        return display_title(name)
    label = _name_parts(name)[2]
    if label:
        return f"{title.title} · {label}"
    shown = title.year[:4] if title.kind == "movie" else ""
    return f"{title.title} ({shown})" if shown else title.title


def download_poster(name: str, title: Title | None) -> str | None:
    """Cached catalog poster URL for a download row, when uniquely matched, non-adult, and allowlisted."""
    from app import family
    from app.entertainment import artwork

    if not name or family.adult(name):
        return None
    if not title or title.adult:
        return None
    return artwork(title.poster)


def library_files(db: Any, paths: set[str]) -> dict[str, list[int]]:
    """Library videos under each finished download's downloads-relative path (its file, or its folder),
    largest first. One query for the whole Downloads page."""
    found: dict[str, list[int]] = {p: [] for p in paths}
    if not paths:
        return found
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, rel_path FROM media WHERE root_index=0 AND kind='video' ORDER BY size DESC"
        ).fetchall()
    for row in rows:
        parts = str(row["rel_path"]).split("/")
        for depth in range(1, len(parts) + 1):
            prefix = "/".join(parts[:depth])
            if prefix in found:
                found[prefix].append(int(row["id"]))
                break
    return found
