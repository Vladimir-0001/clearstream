"""Title-centric release discovery and watch readiness.

``ReleaseFinder`` turns "this movie" or "this episode" into a short, verified list of quality choices
(see :mod:`app.releases` for the matching rules). ``availability`` reports what is already playable in
the local library and what is downloading for a title, so the UI only offers Watch when a file exists.
Nothing here starts a download; submission stays an explicit, attested user action.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import json
import logging
import math
import re
import sqlite3
import threading
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Collection, Coroutine
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from app import cinema, diskguard, fakes, family, grab, health, indexfiles, race, titlepick
from app.attribution import RETIRED_PREFIX
from app.entertainment import EntertainmentCatalog, Title
from app.indexer import FAILED_RECHECK, pending_prunes, set_aside_download
from app.middleware import note_held
from app.providers import ProviderError, ProviderRegistry, SearchResult
from app.providers.catalog import ASKING, CatalogProvider, SubIndexer
from app.qbit import ACCOUNT, QbitError, QbitUnavailable
from app.releases import (
    COUNTRIES,
    GOOD_SEEDERS,
    Match,
    Quality,
    Rejection,
    Target,
    build_release,
    dedupe,
    group,
    info_hash,
    learned_piece_bytes,
    match_release,
    normalize,
    note_piece_size,
    original_language,
    parse_quality,
    runtime_minutes,
)

log = logging.getLogger(__name__)
CACHE_SECONDS = 600
FAILED_CACHE_SECONDS = 20  # a lookup whose sources failed and found nothing (Search.failed)
CACHE_ENTRIES = 64  # the server's own lookups (Follow, ready-ahead): no account
# PT-88b (docs/SECURITY.md): each member's lookups are its own, in its own budget, so no member's Get & play is
# answered, joined or evicted by another's (an answer another member's lookup left came back without the sources' wait).
MEMBER_ENTRIES = 16
NAMESAKE_SECONDS = 86400  # a namesake verdict per title is kept a day (ReleaseFinder._ambiguous)
NAMESAKE_ENTRIES = 4096  # the server's own (Follow, ready-ahead)
NAMESAKE_MEMBER = 256  # each member's own (day 27): no member's checks push another's verdicts out
# Day 26 (docs/GET-AND-PLAY.md "Day 26: a slow catalog never holds Get & play"): a namesake check not in by then
# judges leniently this once, as a failed catalog search does; it goes on and keeps its verdict for the next lookup.
NAMESAKE_WAIT = 1.5
QUERY_TIMEOUT = 30.0
# An episode a local season pack already covers: the public top-up is cut off after this (Search._top_up).
PACK_PUBLIC_SECONDS = 12.0
# Every other public top-up, "More versions" included, is cut off after this (round 5, docs/PLAY-NOW.md). Public
# sources usually answer a film in 12-13 s (docs/LOCAL-INDEX.md); the rest took 25-90 s, mostly timeouts.
PUBLIC_SECONDS = 20.0
EXAMPLES = 4
# Local index first (docs/LOCAL-INDEX.md). Fewer verified local matches than this that someone is sharing (or, for
# a movie or an episode, single files) make the answer "thin", and the public sources top it up in the background.
LOCAL_ENOUGH = 3
LOCAL_LIMIT = 100  # Bitmagnet's page size
LOCAL_PAGES = 2  # a whole show's first lookup reads two pages: packs are spread among single episodes


PUBLIC_PLAY_SECONDS = 4.0  # #407 S1: how long a release lookup waits on a bundled source (archive.org's own is 12 s)


async def _capped(job: Any) -> Any:
    """A bundled source's search (the Internet Archive), waited on at most PUBLIC_PLAY_SECONDS. Past it the lookup goes
    on without it (Get & play takes what the others found, or says the sources didn't answer, with Try again); the
    search itself runs on and fills the source's own cache (``cache_ttl_seconds``), so the next press has it at once."""
    task = asyncio.ensure_future(job)
    task.add_done_callback(lambda t: t.cancelled() or t.exception())
    try:
        return await asyncio.wait_for(asyncio.shield(task), PUBLIC_PLAY_SECONDS)
    except asyncio.TimeoutError:
        raise ProviderError(f"Didn’t answer within {PUBLIC_PLAY_SECONDS:.0f} s") from None


def _named(result: SearchResult, provider: Any) -> str:
    """The name a result is judged by. Day 32 (docs/SOURCES.md): a bundled public-domain source (the Internet Archive)
    names an item "Night of the Living Dead" and gives its year apart, so the year joins the name, as a release name
    carries it; without it every such film was "No year to tell it apart". Never for an indexer's release names."""
    year = (result.published or "")[:4]
    if isinstance(provider, CatalogProvider) or not year.isdigit() or re.search(r"\b(18|19|20)\d\d\b", result.title):
        return result.title
    return f"{result.title} {year}"


def _query_name(title: str) -> str:
    # Release names are nearly always plain ASCII: "Skälvan" is published as "Skalvan".
    folded = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode() or title
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s'&-]", " ", folded)).strip()


def _country_tag(country: str) -> str | None:
    first = country.split(",")[0].strip().lower()
    return next((code.upper() for code, name in COUNTRIES.items() if name == first and len(code) == 2), None)


def episode_label(season: int, episode: int) -> str:
    return f"S{season:02d}E{episode:02d}"


# --------------------------------------------------------------------------- one episode out of a season pack
# docs/GET-AND-PLAY.md. A season pack the local index lists for the asked season is also offered as a choice for one
# of its episodes. That choice's magnet names the episode ("&x.ep=S02E03"; BitTorrent clients ignore x. parameters),
# and the submission audit keeps the link, so availability() knows, once qBittorrent has the pack's file list, to
# fetch only that episode's file and to stream it.
EPISODE_PARAM = "x.ep"
_EPISODE_MARK = re.compile(r"[?&]x\.ep=S(\d{1,3})E(\d{1,4})(?=&|$)", re.I)


def mark_episode(magnet: str, season: int, episode: int) -> str:
    """The magnet of a season pack, asking for one episode of it."""
    base = re.sub(r"&x\.ep=[^&]*", "", magnet)
    return f"{base}&{EPISODE_PARAM}={episode_label(season, episode)}"


def marked_episode(link: str | None) -> tuple[int, int] | None:
    """(season, episode) a Get & play link asked for, or None for an ordinary link."""
    found = _EPISODE_MARK.search(link or "")
    return (int(found.group(1)), int(found.group(2))) if found else None


# "S02E03", "s2e3", "s03ep22", "S02E03E04", "S02E03-E05", "S02E03-05" / "2x03", "2x03-2x04" (not "x264" or
# "1920x1080") / fansub style "S3 - 13", "S2_[06]".
_FILE_SE = re.compile(
    r"(?i)(?<![a-z0-9])s(\d{1,2})[ ._-]?ep?(\d{1,3})((?:[ ._-]?ep?\d{1,3}|-\d{1,3})*)(?!\d)")
_FILE_SE_MORE = re.compile(r"(\d{1,3})")
_FILE_X = re.compile(r"(?i)(?<!\d)(\d{1,2})x(\d{2})((?:-(?:\d{1,2}x)?\d{2})*)(?!\d)")
_FILE_X_MORE = re.compile(r"(?i)(?:\d{1,2}x)?(\d{2})")
_FILE_S_DASH = re.compile(r"(?i)(?<![a-z0-9])s(\d{1,2})[ ._]*(?:-[ ._]*|_?\[)(\d{1,3})(?=v\d|[] ._\[(]|$)()")
_SEASON_DIR = re.compile(r"(?i)(?:season|series|s)[ ._-]*(\d{1,2})")
_EPISODE_STEM = re.compile(r"(?i)(?:e(?:p(?:isode)?)?[ ._-]*)?(\d{1,3})(?:\D|$)")
# A bare episode number ("[GRP] Title - 11", "Title-09", "02.Title"), trusted only pack-wide (episode_file).
# Day 30, Riptide round 5 (docs/GET-AND-PLAY.md): also one marked as an episode with no season, "E03. Title" in a
# "Show [S01] WEB-DL 1080p" folder (production 12-03 13:57: that pack selected 0 files and the press died).
_BARE = re.compile(r"(?i)(?:^|[ ._]-[ ._]?|(?<=[a-z])-|\[|(?:^|(?<=[ ._\]]))e(?:p(?:isode)?)?[ ._]?)(\d{1,3})(?:v\d)?"
                   r"(?=$|[] ._\[(])")


# A partial library can have just E07 and E09. In that case require both an explicit episode at
# the start of the filename and a single season in its immediate, show-named folder.
_PACK_SEASON = re.compile(r"(?i)(?<![a-z0-9])(?:season|s)[ ._-]*(\d{1,2})(?![a-z0-9])")
_PACK_EPISODE = re.compile(r"(?i)^(?:s(\d{1,2})[ ._-]*)?e(?:p(?:isode)?)?[ ._-]*(\d{1,3})(?=$|[ ._\[(\]-])")


# "411" or "Seinfeld 411" in a season folder: the season's own number, then a two-digit episode.
_SEASON_AND_EPISODE = re.compile(r"(?:(.*?)[ ._-]+)?(?!(?:19|20)\d\d)(\d{1,2})(\d\d)(?=$|[ ._\[(-])")
_PACK = re.compile(r"(?i)[ ._-]+(?:s\d{1,2}|season[ ._-]*\d{1,2})(?![^\W_]).*$")
_COMPLETE = re.compile(r"(?i)[ ._-]+(?:the[ ._-]+)?complete(?:[ ._-]+series)?[ ._-]*$")


def show_name(folder: str) -> str:
    """A show's folder without what a pack adds to it: "Seinfeld Complete" and "Seinfeld.S04.1080p" are Seinfeld."""
    return _COMPLETE.sub("", _PACK.sub("", folder))


def _season_and_episode(path: PurePosixPath) -> PurePosixPath | None:
    """"Seinfeld/S4/411.mkv" reads like S04E11: only when the number starts with its folder's own season, and whatever
    stands before it is the show folder's name. So "Season 4/137.mkv" stays episode 137. Left alone too, because it may
    just as well count from the show's start: any number in a first season ("Season 1/101.mkv" in a long show kept in
    one folder), and "Show - 411", the way fansubs number."""
    season, found = _SEASON_DIR.fullmatch(path.parent.name), _SEASON_AND_EPISODE.match(path.stem)
    if not season or not found or found[3] == "00" or int(found[2]) != int(season[1])\
            or int(season[1]) == 1:
        return None
    if found[1] and (re.search(r"[ ._]-+[ ._]*$", path.stem[: found.start(2)])
                     or normalize(found[1]) != normalize(show_name(path.parent.parent.name))):
        return None
    return path.with_name(f"S{int(season[1]):02d}E{found[3]}{path.name[found.end():]}")


def library_path(name: str) -> PurePosixPath:
    """A parsing hint only. Show - Season 5 1080p/E07 Title.mp4 reads like Show S05E07 Title.mp4, and Show/S4/411.mp4
    like Show/S4/S04E11.mp4. Leave the actual path, media ID and the download picker's pack-wide evidence alone."""
    path = PurePosixPath(name)
    if (numbered := _season_and_episode(path)) is not None:
        return numbered
    episode = _PACK_EPISODE.match(path.name)
    if not episode:
        return path
    folder = path.parent.name
    season = _PACK_SEASON.search(folder)
    if not season or _PACK_SEASON.search(folder, season.end()) or _FILE_SE.search(folder):
        return path
    show = folder[:season.start()].rstrip(" ._-([")
    number = int(season[1])
    if not show or (episode[1] and int(episode[1]) != number):
        return path
    if re.match(r"(?i)\s*(?:-|to|&|,)\s*\d{1,2}(?!\d)", folder[season.end():]):
        return path
    return path.with_name(f"{show} S{number:02d}E{int(episode[2]):02d}{path.name[episode.end():]}")


def library_episodes(name: str) -> tuple[int | None, set[int]]:
    """Episode numbers for indexed media, including partial named season folders."""
    return _file_episodes(library_path(name))


def file_episodes(name: str) -> tuple[int | None, set[int]]:
    """(season, episodes) a file in a pack holds, from its name, or (None, set()) when the name doesn't say.
    Also the library layout "Season 2/E03 - Title.mkv"."""
    return _file_episodes(PurePosixPath(name))


def _file_episodes(path: PurePosixPath) -> tuple[int | None, set[int]]:
    for pattern, more in ((_FILE_SE, _FILE_SE_MORE), (_FILE_X, _FILE_X_MORE), (_FILE_S_DASH, None)):
        found = pattern.search(path.name)
        if not found:
            continue
        first, tail = int(found.group(2)), found.group(3) or ""
        rest = [int(n) for n in more.findall(tail)] if more else []
        episodes = {first, *rest}
        if rest and "-" in tail and first < max(rest) <= first + 30:
            episodes |= set(range(first, max(rest) + 1))  # a range: S02E03-05
        return int(found.group(1)), episodes
    season = _SEASON_DIR.fullmatch(path.parent.name)
    episode = _EPISODE_STEM.match(path.stem)
    if season and episode:
        return int(season.group(1)), {int(episode.group(1))}
    return None, set()


def _bare_episodes(videos: list[dict[str, Any]]) -> dict[int, int]:
    """Episode number -> file index for a pack whose episodes are numbered without a season ("Title - 11.mkv"):
    only when every number found is one per file, distinct, and they run from 1 (or 0) without gaps, so absolute
    numbering ("122 Title.avi") and production codes ("Show_2719.mkv") never pass for an episode of the season."""
    numbers: dict[int, int] = {}
    for f in videos:
        if file_episodes(str(f.get("name", "")))[0] is not None:
            return {}  # the pack names seasons: trust those names only
        found = {int(n) for n in _BARE.findall(PurePosixPath(str(f.get("name", ""))).stem)}
        if len(found) != 1:
            continue
        number = found.pop()
        if number in numbers:
            return {}
        numbers[number] = int(f["index"])
    if len(numbers) < 3 or min(numbers) > 1 or sorted(numbers) != list(range(min(numbers), max(numbers) + 1)):
        return {}
    return numbers


def episode_file(files: list[dict[str, Any]], season: int, episode: int) -> dict[str, Any] | None:
    """The video file in a torrent's file list (qBittorrent torrents/files) that is this episode: named for it,
    not a sample, the largest if several are. None when the pack doesn't have it. Only for a pack the index lists
    as this one season, which is what lets a bare episode number stand (_bare_episodes)."""
    from app.partial import SAMPLE_BYTES, VIDEO_SUFFIXES

    videos = [f for f in files if PurePosixPath(str(f.get("name", ""))).suffix.lower() in VIDEO_SUFFIXES]
    largest = max((int(f.get("size") or 0) for f in videos), default=0)
    videos = [
        f for f in videos
        if "sample" not in re.split(r"[^a-z]+", PurePosixPath(str(f.get("name", ""))).stem.lower())
        and int(f.get("size") or 0) >= min(SAMPLE_BYTES, largest)
    ]

    def holds(f: dict[str, Any]) -> bool:
        found_season, episodes = file_episodes(str(f.get("name", "")))
        return found_season == season and episode in episodes

    named = max((f for f in videos if holds(f)), key=lambda f: int(f.get("size") or 0), default=None)
    if named is not None:
        return named
    index = _bare_episodes(videos).get(episode)
    return next((f for f in videos if int(f["index"]) == index), None) if index is not None else None


def target_for(title: Title, season: int | None = None, episode: int | None = None, ambiguous: bool = False) -> Target:
    return Target(
        kind=title.kind,
        imdb_id=title.id,
        title=title.title,
        year=title.year,
        country=title.country,
        ambiguous=ambiguous,
        season=season,
        episode=episode,
    )


def torznab_queries(
    title: Title, season: int | None, episode: int | None, ambiguous: bool, indexer: SubIndexer | None = None
) -> list[dict[str, str]]:
    """Structured queries per Torznab capabilities, most specific first so it answers first.

    With a known indexer, only the single best query it supports is sent: an IMDb id where honoured,
    otherwise title + numbers. Against an aggregate, both are sent because its members differ."""
    name = _query_name(title.title)
    can = indexer.supports if indexer else (lambda _mode, *_p: True)
    if title.kind == "movie":
        year = (re.findall(r"(?:19|20)\d\d", title.year) or [""])[0]
        by_id, by_name = {"t": "movie", "imdbid": title.id}, {"t": "movie", "q": f"{name} {year}".strip()}
        if indexer is None:
            return [by_id, by_name]
        if can("movie-search", "imdbid"):
            return [by_id]
        return [by_name if can("movie-search", "q") else {"t": "search", "q": by_name["q"]}]
    tv = can("tv-search", "q", "season", "ep")
    if season is None:
        first = {"t": "tvsearch", "q": name} if can("tv-search", "q") else {"t": "search", "q": name}
        return [first, {"t": "search", "q": f"{name} complete"}]
    if episode is None:
        return [
            {"t": "tvsearch", "q": name, "season": str(season)}
            if tv
            else {"t": "search", "q": f"{name} S{season:02d}"},
            {"t": "search", "q": f"{name} S{season:02d}"},
        ]
    label = episode_label(season, episode)
    queries = [
        {"t": "tvsearch", "q": name, "season": str(season), "ep": str(episode)}
        if tv
        else {"t": "search", "q": f"{name} {label}"},
        {"t": "tvsearch", "q": name, "season": str(season)} if tv else {"t": "search", "q": f"{name} S{season:02d}"},
    ]
    if ambiguous and (tag := _country_tag(title.country)):
        queries.insert(
            1,
            {"t": "tvsearch", "q": f"{name} {tag}", "season": str(season), "ep": str(episode)}
            if tv
            else {"t": "search", "q": f"{name} {tag} {label}"},
        )
    return queries


def local_queries(title: Title, season: int | None, episode: int | None) -> list[dict[str, str]]:
    """What the local index (Bitmagnet) is asked: it classifies torrents itself and honours IMDb ids for films and
    shows, so it is asked by id. Bitmagnet v0.10's ``season`` filter alone returns only whole-season packs; a
    single-episode file answers only ``season`` + ``ep`` (#159: 11 of 33 Rackett copies were such files our own
    index held). So an episode is asked both ways at once: its own files, and the packs it can be played out of."""
    if title.kind == "movie":
        return [{"t": "movie", "imdbid": title.id}]
    if season is None:
        return [{"t": "tvsearch", "imdbid": title.id}]
    whole = {"t": "tvsearch", "imdbid": title.id, "season": str(season)}
    return [whole] if episode is None else [{**whole, "ep": str(episode)}, whole]


def local_name_query(title: Title, season: int | None) -> dict[str, str]:
    """The fallback when nothing the index linked to the IMDb id matched: an unclassified torrent has only a name."""
    name = _query_name(title.title)
    if title.kind == "movie":
        year = (re.findall(r"(?:19|20)\d\d", title.year) or [""])[0]
        return {"t": "movie", "q": f"{name} {year}".strip()}
    return {"t": "tvsearch", "q": name, **({"season": str(season)} if season is not None else {})}


def _describe(params: dict[str, str]) -> str:
    kind = {"movie": "Movie search", "tvsearch": "TV search", "search": "Search"}.get(params.get("t", ""), "Search")
    parts = [f"“{params['q']}”" if params.get("q") else "", f"IMDb {params['imdbid']}" if params.get("imdbid") else ""]
    if params.get("season"):
        parts.append(f"season {params['season']}")
    if params.get("ep"):
        parts.append(f"episode {params['ep']}")
    return f"{kind}: " + ", ".join(p for p in parts if p)


def _wanted(title: Title, indexer: SubIndexer) -> bool:
    """Skip indexers that cannot carry this title (a movie on an anime-only tracker) rather than wait on them."""
    group = 2000 if title.kind == "movie" else 5000
    if not indexer.covers(group):
        return False
    if title.kind != "movie" and indexer.anime_only():
        return any(g.casefold() in {"animation", "anime"} for g in title.genres)
    return True


@dataclass
class Source:
    """One queryable source: a provider, optionally narrowed to an indexer behind an aggregate."""

    provider: Any
    indexer: SubIndexer | None = None

    @property
    def key(self) -> str:
        return f"{self.provider.id}/{self.indexer.id if self.indexer else ''}"

    @property
    def name(self) -> str:
        return self.indexer.name if self.indexer else self.provider.name

    @property
    def local(self) -> bool:
        return bool(getattr(self.provider, "local", False))


@dataclass
class Entry:
    source: str
    provider: Any
    result: SearchResult
    verdict: Match | Rejection
    # A rejected copy's own link (a match's is in ``result``): a re-judge with the catalog's title (Search.rejudge)
    # may take it back.
    url: str | None = None


class Search:
    """One in-flight lookup. Every source is queried independently and its results land here as they
    arrive, so a snapshot at any moment shows the best verified choices found so far.

    With a local index (docs/LOCAL-INDEX.md) it is asked first, alone. Its answer is the first answer; the public
    sources run only when that answer is thin, when the index fails or takes longer than its budget, or when
    "More versions" is asked for (``more``). A prefetch (``want_public=False``) asks the local index only; a later
    real lookup tops it up when needed. ``seed``: a finished search whose answer this one tops up."""

    def __init__(
        self,
        finder: ReleaseFinder,
        title: Title,
        season: int | None,
        episode: int | None,
        previous: Search | None,
        *,
        want_public: bool = True,
        more: bool = False,
        seed: Search | None = None,
        account: str | None = None,
        provisional: bool = False,
    ) -> None:
        self.finder, self.title, self.season, self.episode = finder, title, season, episode
        self.account = account  # the member it is for (PT-88b): its namesake check reads that member's catalog
        # Day 27 review M3: started on the title index's title (no country, runtime or popularity) while the catalog
        # was slow. Kept FAILED_CACHE_SECONDS at most, never answers a lookup that has the catalog's title, keeps no
        # namesake verdict (M-B), and says so in its snapshot so the browser doesn't keep it either (M-A).
        self.provisional = provisional
        # Day 50: what its queries were asked with. Search.rejudge clears ``provisional`` only when the catalog's
        # title asks the same queries (else they can't be asked again).
        self.asked = (title.kind, title.id, title.title, title.year)
        self.rejudging = False  # a re-judge with the catalog's title was started (once per search)
        self.previous = previous
        self.ambiguous = False
        self.target = target_for(title, season, episode)
        self.entries: dict[str, Entry] = {}
        self.queries: list[dict[str, Any]] = []
        self.errors: list[dict[str, str]] = []
        # #378 part 2: matched copies the local index's file list refused, by reason (fakes.PROGRAM_FILE,
        # fakes.ARCHIVE_ONLY): never listed, counted for the snapshot's ending
        self.unsafe: dict[str, int] = {}
        self.pending: dict[str, str] = {}  # source key -> name, until that source has answered everything
        self.sources = 0
        self.started = time.time()
        self.finished: float | None = None
        self.done = asyncio.Event()
        self.judged = asyncio.Event()  # set once the namesake check decided how strict matching must be
        # Local index state: None (no local index) | "asking" | "answered" | "failed".
        self.local_state: str | None = None
        self.local_heard = asyncio.Event()  # the local index's first answer (or failure) is in, judged or not
        self.local_key: str | None = None
        self.local_name = ""
        # Public sources: None (none connected) | "skipped" (the local answer was enough; "More versions" asks them)
        # | "searching" | "done" | "cut" (the public top-up was cut off: after PACK_PUBLIC_SECONDS for a pack-covered
        # episode, else after PUBLIC_SECONDS; "More versions" asks them again).
        self.public: str | None = None
        self.public_wanted = asyncio.Event()  # a real lookup (not a prefetch) is waiting on this search
        if want_public:
            self.public_wanted.set()
        self.more = more  # "More versions": ask the public sources even after a good local answer
        # Set once there is a usable first answer: the local index found something viable, or the search is done.
        self.settled = asyncio.Event()
        self.seed = seed
        if seed is not None:
            # A top-up keeps what the local index already found and how strictly it was judged.
            self.entries = dict(seed.entries)
            # Only the local queries: a cut-off public top-up ("cut") is asked again in full, so its partial and
            # "Not waited for" rows would otherwise be listed twice.
            self.queries = [q for q in seed.queries if q["provider"] == seed.local_name]
            self.ambiguous, self.target = seed.ambiguous, seed.target
            self.local_state, self.local_key, self.local_name = seed.local_state, seed.local_key, seed.local_name
            self.judged.set()
            if seed.settled.is_set() and seed._viable():
                self.settled.set()
        # The local index's recent answers are the member's own (ASKING, PT-88b); None: the server's own lookup.
        context = contextvars.copy_context()
        context.run(ASKING.set, account)
        self.task = context.run(asyncio.create_task, self._run())  # not create_task(context=): Python 3.11+ only

    async def _check_ambiguity(self) -> None:
        check = asyncio.ensure_future(self.finder._ambiguous(self.title, self.account, keep=not self.provisional))
        going: set[asyncio.Future[bool]] = self.finder.__dict__.setdefault("_checks", set())  # held while it runs on
        going.add(check)
        check.add_done_callback(lambda c: going.discard(c) or c.cancelled() or c.exception())
        try:
            try:
                # Only a member's lookup is capped: ready-ahead's and Follow's (account None) pick a release unattended,
                # so they wait for the verdict (bounded by SEARCH_TIMEOUT; PT-88b review, after #160)
                self.ambiguous = await asyncio.wait_for(asyncio.shield(check), NAMESAKE_WAIT if self.account else None)
            except asyncio.TimeoutError:
                # The catalog's search is slow: Get & play never waits on it (day 26, NAMESAKE_WAIT).
                self.ambiguous = False
            self.target = target_for(self.title, self.season, self.episode, self.ambiguous)
        finally:
            self.judged.set()

    async def _run(self) -> None:
        try:
            # Source discovery and the namesake check overlap; results are only judged once the
            # check is in, and until sources are known the providers themselves count as pending.
            self.pending = {p.id: p.name for p in self.finder._providers()}
            check = (
                asyncio.create_task(self._check_ambiguity()) if not self.judged.is_set() else asyncio.sleep(0)
            )
            indexed = self.finder.local()
            if indexed is not None and self.seed is None:
                # The local index is asked at once: discovering the public sources (an aggregate's indexer list,
                # up to 15 s when it is slow) runs alongside and is only awaited if they are needed (review of #69).
                local = Source(indexed)
                self.local_key, self.local_name = local.key, local.name
                discovery = asyncio.create_task(self._discover())
                await asyncio.gather(self._local_first(local, discovery), check, return_exceptions=True)
                return
            sources = await self._discover()
            local = next((s for s in sources if s.local), None)
            if local is None:
                self.pending = {s.key: s.name for s in sources}
                await asyncio.gather(*(self._query_source(s) for s in sources), check, return_exceptions=True)
                return
            public = [s for s in sources if not s.local]
            self.local_key, self.local_name = local.key, local.name
            if self.seed is not None:
                self.pending = {}
                await asyncio.gather(self._top_up(local, public, None), check, return_exceptions=True)
            else:
                await asyncio.gather(self._local_first(local, public), check, return_exceptions=True)
        except Exception:
            log.exception("release lookup failed")
            # Said, not swallowed: without it the answer read "None of your sources can supply this one".
            self.errors.append({"provider": "Static", "message": "The search stopped unexpectedly"})
        finally:
            self.pending = {}
            self.finished = time.time()
            self.done.set()
            self.settled.set()

    async def _discover(self) -> list[Source]:
        sources = await self.finder._sources(self.title)
        self.sources = len({s.provider.id for s in sources})
        return sources

    async def _local_first(self, local: Source, discovery: asyncio.Task[list[Source]]) -> None:
        """Ask the local index alone; start the public sources only when its answer is thin, failed, or slower than
        its budget (and someone, not a prefetch, is waiting). Slow is not lost: its answer still lands later."""
        provider = local.provider
        # #1284 r3 (desk N1): the local index is a source asked, before the source list is in (``_discover`` counts it
        # too, and more): an answer that offers copies never says "sources: 0", so no "No sources are connected yet."
        self.sources = max(self.sources, 1)
        self.pending = {local.key: local.name}
        job = asyncio.create_task(self._query_source(local))
        budget = 0.0 if provider.down() else provider.budget  # an outage is not waited on at all
        loop = asyncio.get_running_loop()
        started = loop.time()
        while not job.done():
            if self.public_wanted.is_set():
                # The budget is for the index's answer; judging it (which waits on the namesake check) and a second
                # page get as long again once it is in.
                heard = self.local_heard.is_set()
                left = started + budget * (2 if heard else 1) - loop.time()
                if left <= 0:
                    break
                waiters = {job} if heard else {job, asyncio.ensure_future(self.local_heard.wait())}
                await asyncio.wait(waiters, timeout=left, return_when=asyncio.FIRST_COMPLETED)
                for waiter in waiters - {job}:
                    waiter.cancel()
            else:  # a prefetch waits for the local answer, unless a real lookup arrives meanwhile
                wanted = asyncio.ensure_future(self.public_wanted.wait())
                await asyncio.wait({job, wanted}, return_when=asyncio.FIRST_COMPLETED)
                wanted.cancel()
        enough = job.done() and self.local_state == "answered" and self._viable() >= LOCAL_ENOUGH
        if enough and not self.more:
            self.public = "skipped"  # (public sources exist whenever an aggregate or other provider is enabled)
            return
        try:
            public = [s for s in await discovery if not s.local]
        except Exception:
            log.exception("source discovery failed")
            public = []
        if not public:
            await job
            return
        if not self.public_wanted.is_set():
            self.public = "deferred"  # a prefetch found little: the real lookup tops it up (ReleaseFinder.find)
            return
        await self._top_up(local, public, job)

    async def _top_up(self, local: Source, public: list[Source], job: asyncio.Task[None] | None) -> None:
        """The public sources, in the background of the local answer. The local index's mirror behind an aggregate
        (Rackett's own Bitmagnet indexer) is asked only when the local index failed: never the same index twice."""
        self.public = "searching"
        provider = local.provider

        def mirror(s: Source) -> bool:
            return s.indexer is not None and provider.mirrors(s.indexer)

        failed = self.local_state == "failed" or provider.down()
        chosen = [s for s in public if failed or not mirror(s)]
        self.pending.update({s.key: s.name for s in chosen})
        loop = asyncio.get_running_loop()
        started = loop.time()
        tasks = {asyncio.create_task(self._query_source(s)): s for s in chosen}
        if job is not None:
            await asyncio.gather(job, return_exceptions=True)
            if self.local_state == "failed" and not failed:  # it failed after the others started without its mirror
                late = [s for s in public if mirror(s)]
                self.pending.update({s.key: s.name for s in late})
                tasks.update({asyncio.create_task(self._query_source(s)): s for s in late})
        slow: set[asyncio.Task[None]] = set(tasks)
        while slow:
            # A local season pack already plays this episode: the public sources get PACK_PUBLIC_SECONDS, not up to
            # QUERY_TIMEOUT per query, so the answer completes (and is kept) sooner (round 4, docs/GET-AND-PLAY.md).
            # Otherwise, "More versions" included, PUBLIC_SECONDS in all: an indexer asked two or three queries in a
            # row, each timing out at QUERY_TIMEOUT, kept the chooser spinning for 90 s (round 5, docs/PLAY-NOW.md).
            pack = not self.more and self._pack_covers()
            limit = PACK_PUBLIC_SECONDS if pack else PUBLIC_SECONDS
            _, slow = await asyncio.wait(slow, timeout=max(0.0, started + limit - loop.time()))
            if not slow or (pack and self.more):  # "More versions" asked meanwhile: the general deadline applies
                continue
            for task in slow:
                task.cancel()
            await asyncio.gather(*slow, return_exceptions=True)
            for task in slow:
                name = tasks[task].name
                if pack:  # not an error: members don't read "some sources didn't answer"
                    error = "Not waited for: a local season pack already has this episode"
                else:
                    error = f"No answer within {PUBLIC_SECONDS:.0f} s"
                    if all(e["provider"] != name for e in self.errors):
                        self.errors.append({"provider": name, "message": error})
                self.queries.append({"provider": name, "query": "Rest of the search", "results": 0, "error": error})
            self.public = "cut"
            break
        await asyncio.gather(*tasks, return_exceptions=True)
        # "cut": some public sources were not waited for, so "More versions" stays offered and asks them all.
        self.public = "cut" if self.public == "cut" else "done"

    def _pack_covers(self) -> bool:
        """The local index found a usable season pack the asked episode can be played out of."""
        return self._packs_fill() and any(
            e.source == self.local_key and self._usable(e) and self._derivable(e) for e in self.entries.values()
        )

    def _usable(self, entry: Entry) -> bool:
        """Verified, not a cam, someone is sharing it, and understood (English or the title's original language,
        like group())."""
        verdict = entry.verdict
        if not isinstance(verdict, Match) or not entry.result.seeders or verdict.quality.tier == "cam":
            return False
        release = build_release(entry.result, verdict)
        original = original_language(self.title.country)
        return bool(release["english"] or (original is not None and original in release["languages"]))

    def _derivable(self, entry: Entry) -> bool:
        """A season pack the local index listed for the asked season (the local query names it), that the asked
        episode can be played out of (docs/GET-AND-PLAY.md)."""
        verdict = entry.verdict
        return bool(
            self.episode is not None
            and self.season is not None
            and entry.source == self.local_key
            and isinstance(verdict, Match)
            and verdict.kind == "season"
            and verdict.seasons == [self.season]
            and re.fullmatch(r"[0-9a-f]{40}", info_hash(entry.result.magnet_url) or "")
        )

    def _packs_fill(self, entries: dict[str, Entry] | None = None) -> bool:
        """Local season packs stand in for an episode while fewer than LOCAL_ENOUGH single-episode copies (from
        any source) are usable: a single file needs no file selection, so it stays the first pick."""
        if self.episode is None:
            return False
        singles = sum(
            1 for e in (entries or self.entries).values()
            if isinstance(e.verdict, Match) and e.verdict.kind in {"episode", "multi"} and self._usable(e)
        )
        return singles < LOCAL_ENOUGH

    def _viable(self) -> int:
        """How many usable releases the local index found (single files when a movie or an episode was asked
        for, or a season pack an episode can be played out of). Fewer than LOCAL_ENOUGH is a thin answer: the
        public sources top it up."""
        single = self.title.kind == "movie" or self.episode is not None
        fill = self._packs_fill()
        viable = 0
        for entry in self.entries.values():
            if entry.source != self.local_key or not self._usable(entry):
                continue
            kind = entry.verdict.kind  # type: ignore[union-attr]  # _usable: a Match
            if single and kind not in {"movie", "episode", "multi"} and not (fill and self._derivable(entry)):
                continue
            viable += 1
        return viable

    def _pack_episode(self, entry: Entry) -> dict[str, Any]:
        """A local season pack as a choice for the asked episode: its magnet asks for that episode (mark_episode),
        the size is the pack's share per episode, and members read "From the season 2 pack"."""
        season, episode = self.season or 0, self.episode or 0
        verdict = entry.verdict
        assert isinstance(verdict, Match)
        size = entry.result.size_bytes
        count = len({e.episode for e in self.title.episodes if e.season == season and e.episode > 0})
        result = entry.result.model_copy(update={
            "magnet_url": mark_episode(entry.result.magnet_url or "", season, episode),
            "torrent_url": None,  # the marked magnet is what the add records, so the file selection follows it
            "size_bytes": size // count if size and count else None,
        })
        match = Match("episode", [season], [episode], verdict.confidence, verdict.reason, verdict.quality,
                      year_differs=verdict.year_differs)
        release = build_release(result, match)
        release["member_label"] = f"{release['member_label']} · From the season {season} pack"
        release["pack"] = {"season": season, "size_bytes": size}
        return release

    def failed(self) -> bool:
        """Sources failed and nothing verified was found: kept only FAILED_CACHE_SECONDS, so "Try again" asks
        again instead of repeating the outage for ten minutes."""
        return bool(self.errors) and not any(isinstance(e.verdict, Match) for e in self.entries.values())

    async def _query_local(self, source: Source) -> None:
        """The local index: by IMDb id (an episode: its files and its season's packs, side by side; a second page
        when a first is full), then by name if the id found nothing verified. Sent before the namesake check is in;
        only judging waits for it."""
        provider = source.provider
        self.local_state = "asking"
        answered = False
        try:
            cat = "2000" if self.title.kind == "movie" else "5000"

            async def pages(params: dict[str, str]) -> bool:
                heard = False
                for page in range(LOCAL_PAGES):
                    query = {**params, "cat": cat, **({"offset": str(page * LOCAL_LIMIT)} if page else {})}
                    found = await self._collect(source, _describe(query), provider.find(query, limit=LOCAL_LIMIT))
                    heard = heard or found is not None
                    if found != LOCAL_LIMIT:
                        break
                return heard

            # An episode's two queries (its files, its season's packs) run side by side: no slower than one.
            heard = await asyncio.gather(*(pages(p) for p in local_queries(self.title, self.season, self.episode)))
            answered = any(heard)
            if answered and not any(
                e.source == source.key and isinstance(e.verdict, Match) for e in self.entries.values()
            ):
                query = {**local_name_query(self.title, self.season), "cat": cat}
                await self._collect(source, _describe(query), provider.find(query, limit=LOCAL_LIMIT))
        finally:
            self.local_state = "answered" if answered else "failed"
            if answered and self._viable():
                self.settled.set()  # something usable: a plan needn't wait on the public top-up

    async def _query_source(self, source: Source) -> None:
        provider = source.provider
        try:
            if source.local:
                await self._query_local(source)
            elif isinstance(provider, CatalogProvider) and provider.config.url:
                await self.judged.wait()
                # Sequential per indexer: aggregates serialize per-indexer requests anyway, and this way
                # the most specific query (the one users are waiting on) is never queued behind a pack query.
                for params in torznab_queries(self.title, self.season, self.episode, self.ambiguous, source.indexer):
                    params = {**params, "cat": "2000" if self.title.kind == "movie" else "5000"}
                    job = provider.find(
                        params, timeout=QUERY_TIMEOUT, indexer=source.indexer.id if source.indexer else None
                    )
                    found = await self._collect(source, _describe(params), job)
                    name = _query_name(self.title.title)
                    retry = found == 0 and self.title.kind == "movie" and not self.ambiguous
                    if retry and params.get("q", name) != name:
                        # Nothing under "title year": the catalog's year may be a re-release or festival
                        # year. A name no other notable film shares is safe to search alone.
                        params = {**params, "q": name}
                        job = provider.find(
                            params, timeout=QUERY_TIMEOUT, indexer=source.indexer.id if source.indexer else None
                        )
                        await self._collect(source, _describe(params), job)
            elif "video" in provider.media_types:
                media_type = None if isinstance(provider, CatalogProvider) else "video"
                job = provider.search(self.title.title, media_type=media_type, page=1, page_size=60)
                if not isinstance(provider, CatalogProvider) and provider.id in grab.bundled_ids():
                    job = _capped(job)  # #407 S1: a bundled source never holds Get & play past PUBLIC_PLAY_SECONDS
                await self._collect(source, f"Search: “{self.title.title}”", job)
        finally:
            self.pending.pop(source.key, None)

    async def _collect(self, source: Source, description: str, job: Any) -> int | None:
        """Judge one query's results; returns how many it returned (None when the source failed)."""
        provider = source.provider
        try:
            try:
                outcome = await job
            finally:
                if source.local:
                    self.local_heard.set()
        except Exception as exc:  # noqa: BLE001 - every source failure is reported, never raised
            message = str(exc) if isinstance(exc, ProviderError) else "Unexpected source error"
            if not isinstance(exc, ProviderError):
                log.warning("release query failed", exc_info=exc, extra={"provider": provider.id})
            self.queries.append({"provider": source.name, "query": description, "results": 0, "error": message})
            if all(e["provider"] != source.name for e in self.errors):
                self.errors.append({"provider": source.name, "message": message})
            return None
        found = outcome if isinstance(outcome, list) else [(r, None) for r in outcome.results]
        self.queries.append({"provider": source.name, "query": description, "results": len(found), "error": None})
        # docs/FAMILY-SAFE.md: never an adult copy, from any source, whoever asks (a catalog title is never adult, so
        # one matching it is mislabelled): not a choice, not Get & play's pick, not a "Different titles" example.
        kept = [(r, url) for r, url in found if not (r.adult or family.adult_name(r.title))]
        family.counted("release lookup", len(found) - len(kept), source=provider.id)
        # #378 part 2 (docs/notes/get-and-play/real-copy.md): a copy whose list in the local index holds a program or
        # packs the film in an archive is never listed (bounded: indexfiles.WAIT; unknown = as before)
        lists = await indexfiles.lookup(indexfiles.local_index(self.finder.registry),
                                        (info_hash(r.magnet_url) for r, _url in kept))
        await self.judged.wait()
        for result, url in kept:
            key = f"{source.key}:{result.id}"
            if key in self.entries:
                continue
            if source.indexer and not result.indexer:
                result = result.model_copy(update={"indexer": source.indexer.name})
            verdict = match_release(_named(result, provider), self.target, imdb_id=result.imdb_id)
            if isinstance(verdict, Match):
                if not (url or result.torrent_url or result.magnet_url):
                    continue
                if why := indexfiles.unsafe(lists.get(info_hash(result.magnet_url) or "")):
                    self.unsafe[why] = self.unsafe.get(why, 0) + 1
                    continue
                if url and isinstance(provider, CatalogProvider):
                    # Tokenize once, only for verified matches, so rejects never evict valid download tokens.
                    result = result.model_copy(update={"torrent_url": provider.register_download(url)})
            kept_url = None if isinstance(verdict, Match) else url  # a rejected copy's link, for Search.rejudge
            self.entries[key] = Entry(source.key, provider, result, verdict, kept_url)
        return len(found)

    async def rejudge(self) -> None:
        """Day 50 (docs/GET-AND-PLAY.md "Day 50: a provisional answer becomes final"): the catalog's title landed while
        this film's lookup was still out. Everything judged on the title index's title is judged again with it: the
        namesakes with the real popularity, every copy (a dropped one may come back) with the full name, year and
        country, and a settled local answer. Only then is ``provisional`` cleared, so the next ask can play from it.
        Anything that can't be redone, any doubt or error, and the search stays provisional, as before day 50."""
        # The stand-in's own check is in (it can't overwrite this one afterwards), or the lookup ended without it.
        waits = [asyncio.ensure_future(self.judged.wait()), asyncio.ensure_future(self.done.wait())]
        try:
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for wait in waits:
                wait.cancel()
        if not self.judged.is_set():
            return
        ASKING.set(self.account)  # a copy that comes back is tokenized as the member's own (this task's context only)
        try:
            ambiguous, sure = await asyncio.wait_for(
                self.finder._namesake_verdict(self.title, self.account), NAMESAKE_WAIT if self.account else None
            )
        except asyncio.TimeoutError:
            return
        # From here on, no await: nothing is judged in between.
        title = self.title
        if (
            not sure
            or not self.provisional
            or self.done.is_set()
            or self.season is not None
            or self.episode is not None
            or title.kind != "movie"
            or (title.kind, title.id, title.title, title.year) != self.asked  # other queries: they can't be asked again
            or (self.previous is not None and self.previous.provisional)  # its rows stand in for slow sources
            or (self.ambiguous and not ambiguous and self._skipped_retry())
        ):
            return
        target = target_for(title, self.season, self.episode, ambiguous)
        entries: dict[str, Entry] = {}
        for key, entry in self.entries.items():
            result, provider = entry.result, entry.provider
            verdict = match_release(_named(result, provider), target, imdb_id=result.imdb_id)
            if isinstance(verdict, Match) and not isinstance(entry.verdict, Match):
                # Dropped on the stand-in, a match now: tokenized as _collect does, or left out without a link.
                if not (entry.url or result.torrent_url or result.magnet_url):
                    entries[key] = entry  # nothing to take: it stays a "Different titles" example, as it was
                    continue
                # #378 part 2: the list _collect read for it (this member's, no new ask): never listed if unsafe
                if why := indexfiles.unsafe(indexfiles.kept(info_hash(result.magnet_url) or "", self.account)[1]):
                    self.unsafe[why] = self.unsafe.get(why, 0) + 1
                    continue
                if entry.url and isinstance(provider, CatalogProvider):
                    result = result.model_copy(update={"torrent_url": provider.register_download(entry.url)})
                entries[key] = Entry(entry.source, provider, result, verdict)
            else:
                url = None if isinstance(verdict, Match) else (entry.url or None)
                entries[key] = Entry(entry.source, provider, result, verdict, url)
        before, after = self._local_match(self.entries), self._local_match(entries)
        if before and not after and self.local_state is not None:
            return  # the local index's by-name query was skipped on a stand-in match: it can't be asked again
        old = self.entries, self.ambiguous, self.target
        self.entries, self.ambiguous, self.target = entries, ambiguous, target
        viable = self._viable()
        if self.public == "skipped" and viable < LOCAL_ENOUGH:
            self.entries, self.ambiguous, self.target = old
            return  # the public sources were skipped on the stand-in's answer
        if self.local_state == "answered" and viable:
            self.settled.set()
        else:
            self.settled.clear()  # a stand-in local answer that turns out wrong: wait for the rest, as any lookup
        self.provisional = False

    def _local_match(self, entries: dict[str, Entry]) -> bool:
        return any(e.source == self.local_key and isinstance(e.verdict, Match) for e in entries.values())

    def _skipped_retry(self) -> bool:
        """A finished public query found nothing and, the stand-in looking ambiguous, its by-name retry was skipped."""
        return any(q["provider"] != self.local_name and not q["results"] and not q["error"] for q in self.queries)

    def snapshot(self) -> dict[str, Any]:
        """Best verified choices right now. While a source is still answering, its results from the previous
        search (if any) stand in, so a slow source never blanks what was known a moment ago."""
        entries = dict(self.entries)
        stale: set[str] = set()
        if self.pending and self.previous:
            for key, entry in self.previous.entries.items():
                if entry.source in self.pending and key not in entries:
                    entries[key] = entry
                    stale.add(entry.source)
        releases, excluded, examples = [], {}, {}
        for entry in entries.values():
            verdict = entry.verdict
            if isinstance(verdict, Rejection):
                excluded[verdict.category] = excluded.get(verdict.category, 0) + 1
                bucket = examples.setdefault(verdict.category, [])
                if len(bucket) < EXAMPLES and all(e["title"] != entry.result.title for e in bucket):
                    bucket.append({"title": entry.result.title, "reason": verdict.reason})
                continue
            releases.append(build_release(entry.result, verdict))
        releases = dedupe(releases)
        primary = [r for r in releases if r["kind"] in {"movie", "episode", "multi"}]
        packs = [r for r in releases if r["kind"] in {"season", "series"}]
        if self._packs_fill(entries):
            primary += dedupe(self._pack_episode(e) for e in entries.values() if self._derivable(e))
        title, season, episode = self.title, self.season, self.episode
        episode_title = next((e.title for e in title.episodes if e.season == season and e.episode == episode), "")
        film = title.id if title.kind == "movie" else None  # docs/GET-AND-PLAY.md "Still only in cinemas"
        choices = group(primary, country=title.country, runtime=title.runtime, film=film, title=title)
        # The local index failing is the administrator's business (queries, Connections) once the public sources
        # stood in for it; members would read it as "some sources didn't answer".
        stood_in = self.public in {"searching", "done", "cut"}
        errors = [e for e in self.errors if not (stood_in and e["provider"] == self.local_name)]
        # #378 part 2: every switched-on source was asked and answered. Not while one is out, failed (even the local
        # index the public sources stood in for), was cut, or was not asked: left for a later lookup ("deferred"), or
        # skipped because the local answer looked enough (the lead, #1284 r2: its copies may all be fakes at the add).
        answered = (bool(self.sources) and self.done.is_set() and not self.pending and not self.errors
                    and self.public in {None, "done"})
        cinema_note = cinema.note(choices)
        return {
            "title": {"id": title.id, "kind": title.kind, "title": title.title, "year": title.year},
            "target": {
                "season": season,
                "episode": episode,
                "label": episode_label(season, episode) if season is not None and episode is not None else None,
                "episode_title": episode_title,
            },
            "ambiguous_title": self.ambiguous,
            "provisional": self.provisional,  # day 27 review M-A: judged without the catalog's title; not to be kept
            "choices": choices,
            "packs": group(packs, max_alternates=10, country=title.country),
            "matched": len(releases),
            "seen": len(entries),
            "excluded": excluded,
            "examples": examples,
            "unsafe": dict(self.unsafe),  # #378 part 2: matched copies refused for a named safety reason
            "queries": list(self.queries),
            "errors": errors,
            "searched_at": self.finished or self.started,
            "sources": self.sources,
            "complete": self.done.is_set(),
            # The local answer is good enough to play (round 4): the chooser shows it as final while the public
            # sources may still add versions quietly ("More versions may still appear" was a 35 s spinner).
            "settled": self.settled.is_set(),
            "pending": sorted(set(self.pending.values())),
            "stale_sources": sorted({self.pending.get(k, k) for k in stale}),
            "started_at": self.started,
            # docs/LOCAL-INDEX.md: "searching" while the public sources top up the first answer ("More versions
            # may still appear"); "available" when they were not asked because the local answer was enough.
            "more": {"searching": "searching", "skipped": "available", "deferred": "available",
                     "cut": "available"}.get(self.public or ""),
            "confident": confident(choices),
            "local": self.local_state,
            "cinema": cinema_note,  # {"title", "note", "anyway"} while the film is still only in cinemas
            "answered": answered,
            "ending": search_ending(answered, bool(choices or packs), cinema_note, excluded.get("ambiguous", 0)),
        }


def confident(choices: list[dict[str, Any]]) -> bool:
    """Is the Recommended choice safe to fetch on one confirm ("Get & play", docs/LOCAL-INDEX.md)? Well shared,
    matched by IMDb id or a strong name match, in an understood language, and not naming another year."""
    rec = next((c["release"] for c in choices if c.get("recommended")), None)
    return bool(
        rec
        and (rec["seeders"] or 0) >= GOOD_SEEDERS
        and rec["confidence"]["level"] in {"id", "strong"}
        and not rec["confidence"]["year_differs"]
        and rec["english"]
        and rec["tier"] != "cam"
    )


def _logged(task: asyncio.Future[Any]) -> None:
    if (exc := task.exception()) is not None:
        log.warning("re-judge with the catalog's title failed; the answer stays provisional", exc_info=exc)


class ReleaseFinder:
    def __init__(self, registry: ProviderRegistry, catalog: EntertainmentCatalog) -> None:
        self.registry, self.catalog = registry, catalog
        self._cache: OrderedDict[tuple[Any, ...], Search] = OrderedDict()
        self._inflight: dict[tuple[Any, ...], Search] = {}
        # (account, kind, id) -> (at, verdict)
        self._namesakes: OrderedDict[tuple[str | None, str, str], tuple[float, bool]] = OrderedDict()

    async def find(
        self,
        title: Title,
        season: int | None,
        episode: int | None,
        *,
        refresh: bool = False,
        wait: float | None = None,
        prefetch: bool = False,
        more: bool = False,
        early: Callable[[dict[str, Any]], bool] | None = None,
        settled: bool = False,
        account: str | None = None,
        provisional: bool = False,
    ) -> dict[str, Any]:
        """Verified releases for a title or episode. ``account``: the asking member's, whose lookups (cached, in
        flight and their namesake checks) are its own (PT-88b); None: the server's own (Follow, ready-ahead).

        ``wait=None`` returns once every source has answered. A number bounds the wait: the best results known
        at that moment are returned (fresh ones from sources that answered, last known ones from the rest) with
        ``complete=False`` and the still-pending source names, so callers can show something now and poll.

        Local index first (docs/LOCAL-INDEX.md): ``prefetch`` (title sheet open, hover intent) asks only the local
        index; ``more`` ("More versions") also asks the public sources after a good local answer; ``settled``
        stops waiting as soon as the local answer is enough, even while public sources still top it up.

        ``provisional`` (day 27 review M3): ``title`` is the title index's, the catalog being slow
        (``routers.entertainment.title_soon``); the catalog's title reaches the search through ``landed``."""
        key = (account, title.kind, title.id, season, episode)
        cached = self._cache.get(key)
        search = self._inflight.get(key)
        if search is None and cached and not refresh and self._fresh(cached, provisional):
            if not self._tops_up(cached, prefetch, more):
                return cached.snapshot()
            # Top up the cached answer.
            search = Search(self, title, season, episode, previous=cached, seed=cached, account=account,
                            provisional=provisional or cached.provisional)
            self._track(key, search)
        if search is None:
            search = Search(self, title, season, episode, previous=cached, want_public=not prefetch, more=more,
                            account=account, provisional=provisional)
            self._track(key, search)
        elif not prefetch:
            search.more = search.more or more
            search.public_wanted.set()
        if search.provisional and not provisional:
            self._adopt(search, title)  # joined while still out: it takes the catalog's title now
        done = search.settled if settled else search.done
        if wait is None:
            if settled:
                await done.wait()
            else:
                await asyncio.shield(search.task)
        elif not done.is_set() and wait > 0:
            # A bounded Play poll can return on the first eligible local answer.
            # Never cancel the shared search or extend the original poll deadline.
            async def poll() -> dict[str, Any] | None:
                if early and not settled:
                    await search.settled.wait()
                    if not done.is_set():
                        answer = search.snapshot()
                        if early(answer):
                            return answer
                await done.wait()
                return None

            waiter = asyncio.ensure_future(poll())
            try:
                finished, _ = await asyncio.wait({waiter}, timeout=wait)
                if finished and (answer := waiter.result()) is not None:
                    return answer
            finally:
                waiter.cancel()
        return search.snapshot()

    def inflight(
        self, account: str | None, kind: str, identity: str, season: int | None, episode: int | None
    ) -> Search | None:
        """This account's own in-flight Search, if still running (PT-88b: never another account's)."""
        return self._inflight.get((account, kind, identity, season, episode))

    @staticmethod
    def _fresh(cached: Search, provisional: bool = False) -> bool:
        """Does this finished search still answer a lookup (``provisional``: one on the title index's title)?"""
        ttl = FAILED_CACHE_SECONDS if cached.failed() or cached.provisional else CACHE_SECONDS
        if cached.provisional and not provisional:
            ttl = 0  # judged without the film's country and popularity: asked again with them
        return (cached.finished or 0) > time.time() - ttl

    @staticmethod
    def _tops_up(cached: Search, prefetch: bool, more: bool) -> bool:
        """A fresh answer a lookup tops up with a new Search: "More versions" on one that skipped, deferred or cut the
        public sources, or a real lookup on one a prefetch deferred them for. Never a prefetch (review 4: with
        ``more=true`` too, which no client sends; the routes charge no prefetch, so its public fan-out went uncharged):
        a prefetch asks only the local index."""
        return not prefetch and ((more and cached.public in {"skipped", "deferred", "cut"})
                                 or cached.public == "deferred")

    def would_start(self, key: tuple[Any, ...], refresh: bool = False, provisional: bool = False, *,
                    prefetch: bool = False, more: bool = False) -> bool:
        """Would ``find`` start a Search, or wake a running one's public sources, for this ask? The routes' search caps
        charge those (day 27 review m-A: the routes' own copy of the rule didn't know a provisional answer's 20 s, nor
        that a lookup with the catalog's title never takes one; review 3: nor a top-up, nor a real ask joining a
        prefetch, which sets ``public_wanted``). Two asks at once can both be charged for one Search (limit)."""
        search = self._inflight.get(key)
        if search is not None:
            return not prefetch and (not search.public_wanted.is_set() or (more and not search.more))
        cached = self._cache.get(key)
        if refresh or cached is None or not self._fresh(cached, provisional):
            return True
        return self._tops_up(cached, prefetch, more)

    @staticmethod
    def _adopt(search: Search, title: Title) -> None:
        """A provisional search still out takes the catalog's title: its choices group by the film's country (the
        original language counts as understood) and later results match its full name. It stays provisional, as
        what it judged before (namesakes, a settled local answer) was judged without them."""
        if search.title.id == title.id and search.title.kind == title.kind:
            search.title = title
            search.target = target_for(title, search.season, search.episode, search.ambiguous)

    def landed(self, title: Title, account: str | None) -> None:
        """Day 27 review M3: the catalog's title for a film whose lookup started on the title index's
        (``routers.entertainment.title_soon``). A lookup still out takes it (``_adopt``); a finished one is dropped,
        so the next lookup asks again with the film's country and popularity. Only that member's lookups (PT-88b)."""
        key = (account, title.kind, title.id, None, None)
        search = self._inflight.get(key)
        if search is not None and search.provisional:
            self._adopt(search, title)
            if not search.rejudging and title.kind == "movie":
                # Day 50: judged again with it, so the next ask can play from this lookup (Search.rejudge)
                search.rejudging = True
                check = asyncio.ensure_future(search.rejudge())
                going: set[asyncio.Future[Any]] = self.__dict__.setdefault("_checks", set())  # held while it runs
                going.add(check)
                check.add_done_callback(lambda c: going.discard(c) or c.cancelled() or _logged(c))
        cached = self._cache.get(key)
        if cached is not None and cached.provisional:
            self._cache.pop(key)

    def _track(self, key: tuple[Any, ...], search: Search) -> None:
        self._inflight[key] = search
        search.task.add_done_callback(lambda _t, k=key, s=search: self._finish(k, s))

    def _finish(self, key: tuple[Any, ...], search: Search) -> None:
        if self._inflight.get(key) is search:
            self._inflight.pop(key)
        search.previous = None  # drop the chain so memory stays bounded
        self._cache[key] = search
        self._cache.move_to_end(key)
        # Each account's own budget (key[0]; None: the server's), oldest first: no member's lookups evict another's.
        mine = [k for k in self._cache if k[0] == key[0]]
        for old in mine[:max(0, len(mine) - (CACHE_ENTRIES if key[0] is None else MEMBER_ENTRIES))]:
            self._cache.pop(old)

    def _providers(self) -> list[Any]:
        """The enabled sources, without a local index that never answered (day 32: ``LocalIndexProvider.asleep``)."""
        return [p for pid in self.registry.enabled if (p := self.registry.get_enabled(pid)) is not None
                and not (getattr(p, "local", False) and p.asleep())]

    def local(self) -> Any | None:
        """The enabled local index (``LocalIndexProvider``), if any."""
        return next((p for p in self._providers() if getattr(p, "local", False)), None)

    async def _sources(self, title: Title) -> list[Source]:
        sources: list[Source] = []
        for provider in self._providers():
            if isinstance(provider, CatalogProvider) and provider.config.url:
                members = [i for i in await provider.indexers() if _wanted(title, i)]
                sources.extend(Source(provider, i) for i in members)
                if not members:
                    sources.append(Source(provider))
            elif "video" in provider.media_types:
                sources.append(Source(provider))
        return sources

    async def _ambiguous(self, title: Title, account: str | None = None, keep: bool = True) -> bool:
        return (await self._namesake_verdict(title, account, keep))[0]

    async def _namesake_verdict(self, title: Title, account: str | None = None, keep: bool = True) -> tuple[bool, bool]:
        """Does a *notable* catalog title share this exact name? Then a bare release name proves nothing.

        Obscure namesakes (no popularity, or under 5% of this title's) don't take the bare name away:
        release groups tag the lesser-known show with a year or country instead.

        The verdict is kept per title for NAMESAKE_SECONDS: it cost up to 1.5 s (a catalog search plus the
        namesakes' details) on every first lookup of "Hollowmere" or "Arrival" (docs/GET-AND-PLAY.md, round 4).
        A verdict a failure decided (the catalog search failing, a namesake's details failing) is never kept.
        Per ``account`` (PT-88b): a verdict another member's lookup left spared the catalog search.
        ``keep`` False (day 27 review M-B: a provisional search's title has no popularity, so every namesake looked
        notable): a kept verdict is still read, but this one is never kept."""
        key = (account, title.kind, title.id)
        # (setdefault: also for a finder built without __init__, as tests do)
        cache: OrderedDict[tuple[str | None, str, str], tuple[float, bool]] = self.__dict__.setdefault("_namesakes",
                                                                                                    OrderedDict())
        kept = cache.get(key)
        if kept is not None and kept[0] > time.time() - NAMESAKE_SECONDS:
            return kept[1], True
        verdict = await self._judge_namesakes(title, account)
        if verdict is None:
            return False, False  # the catalog search failed: lenient this once, asked again next time
        if verdict[1] and keep:
            cache[key] = (time.time(), verdict[0])
            cache.move_to_end(key)
            # Each account's own budget, oldest first (day 27), as _finish trims the lookups.
            mine = [k for k in cache if k[0] == account]
            for old in mine[:max(0, len(mine) - (NAMESAKE_ENTRIES if account is None else NAMESAKE_MEMBER))]:
                del cache[old]
        return verdict  # (ambiguous, sure): not sure when a failure decided it

    async def _judge_namesakes(self, title: Title, account: str | None = None) -> tuple[bool, bool] | None:
        """(ambiguous, keep): ``keep`` is False when a failure decided it. None when the catalog search failed.
        ``account``: the catalog lookups are that member's own (PT-88b)."""
        try:
            page = await self.catalog.browse(title.kind, title.title, "", 0, account=account)
        except ProviderError:
            return None
        mine = normalize(re.sub(r"^the\s+", "", title.title, flags=re.I))
        namesakes = [
            item["id"]
            for item in page.get("items", [])
            if item["id"] != title.id and normalize(re.sub(r"^the\s+", "", item["title"], flags=re.I)) == mine
            and item.get("year")  # a year-less stub (announced, never released) has no releases to confuse
        ][:6]
        whole = not page.get("errors")  # a page the catalog only partly loaded may miss a namesake: not kept
        if not namesakes:
            return False, whole
        details = await asyncio.gather(
            *(self.catalog.detail(title.kind, identity, account=account) for identity in namesakes),
            return_exceptions=True,
        )
        own = title.popularity or 0
        unknown = False
        for other in details:
            if isinstance(other, BaseException):
                unknown = True  # unknown namesake: stay strict, but only this once
                continue
            if other.popularity and (own <= 0 or other.popularity >= own * 0.05):
                return True, True  # a notable namesake is known: the failed ones can't change that
        return (True, False) if unknown else (False, whole)


# --------------------------------------------------------------------------- watch readiness

PHASES = {
    "metaDL": ("preparing", "Getting file details"),
    "forcedMetaDL": ("preparing", "Getting file details"),
    "queuedDL": ("queued", "Waiting to start"),
    "allocating": ("queued", "Preparing disk space"),
    "checkingDL": ("queued", "Checking files"),
    "checkingResumeData": ("queued", "Checking files"),
    "moving": ("finishing", "Moving files"),
    "stalledDL": ("stalled", "Waiting for sources"),
    "downloading": ("downloading", "Downloading"),
    "forcedDL": ("downloading", "Downloading"),
    "pausedDL": ("paused", "Paused"),
    "stoppedDL": ("paused", "Paused"),
    "error": ("error", "Download error"),
    "missingFiles": ("error", "Files are missing"),
}


# Error-ends-press (docs/OPENING-ENGINE.md "A full drive ends the press"): a copy stopped because the drive is full is
# not a broken copy. Another copy would fail the same way and start more downloads, so Play stops with these words
# (no paths or sizes) instead of trying the next one.
DRIVE_FULL = "The drive is full"


def _item(row: Any) -> Any:
    from app.routers.media import _item as media_item

    return media_item(row)


# "Kestrelyn.S01.E01.2.31.54.mkv": the release parser reads a separated "S01.E01" as a season pack, so the library
# listed none of that show's episodes (docs/EPISODES.md). Library file names only: one file is one episode.
_SPLIT_SE = re.compile(r"(?i)(?<![a-z0-9])(s\d{1,2})[ ._-]+(e\d{1,3})(?!\d)")


def _local_match(rel_path: str, target: Target) -> Match | None:
    path = library_path(rel_path)
    if target.kind == "series":
        path = path.with_name(_SPLIT_SE.sub(r"\1\2", path.name))
    candidates = [path.name, f"{path.parent.name} {path.name}"]
    if path.parent.parent.name:
        candidates.append(f"{path.parent.parent.name} {path.parent.name} {path.name}")
    for candidate in candidates:
        verdict = match_release(candidate, target, strict=False)
        if isinstance(verdict, Match) and (target.kind == "movie" or verdict.episodes):
            return verdict
    # Common library layout: Show/Season 2/E03 - Episode title.mkv.
    season = _SEASON_DIR.fullmatch(path.parent.name)
    episode = re.match(r"(?i)^(?:e(?:pisode)?[ ._-]*)?(\d{1,3})(?:\D|$)", path.stem)
    if target.kind == "series" and season and episode:
        candidate = f"{path.parent.parent.name} S{int(season.group(1)):02d}E{int(episode.group(1)):02d}"
        verdict = match_release(candidate, target, strict=False)
        if isinstance(verdict, Match):
            return verdict
    return None


def row_match(row: Any, target: Target) -> Match | None:
    """``_local_match`` for a library row: a title an administrator chose for it ("Wrong title?") decides instead of
    its name. The season and episode still come from the file."""
    pick = titlepick.of(row)
    if pick is None:
        return _local_match(row["rel_path"], target)
    if (pick.title_id, pick.kind) != (target.imdb_id, target.kind):
        return None
    reason = "Title chosen by the administrator"
    if pick.kind == "movie":
        return Match("movie", [], [], "id", reason, Quality())
    path = library_path(row["rel_path"])
    season, episodes = _file_episodes(path.with_name(_SPLIT_SE.sub(r"\1\2", path.name)))
    if season is None or not episodes:
        return Match("series", [], [], "id", reason, Quality())
    return Match("episode" if len(episodes) == 1 else "multi", [season], sorted(episodes), "id", reason, Quality())


def _key_token(title: str) -> str | None:
    tokens = [t for t in normalize(title).split() if len(t) >= 3 and t not in {"the", "and"}]
    return max(tokens, key=len) if tokens else None


_GENERIC_EPISODE = re.compile(r"^(?:episode|special|part|chapter)?\s*\d*$")


def catalog_episodes(title: Title, season: int | None, episodes: list[int], rel_path: str) -> list[int]:
    """Specials are numbered differently from one source to the next: "Mr. Halfway - S00E01 - The Visitor.mkv" is
    the catalog's S00E02 "The Visitor". A special whose file name holds exactly one listed special's title is that
    special, so the title sheet lists it as here (docs/EPISODES.md). Regular seasons keep the file's numbers."""
    if season != 0 or len(episodes) != 1:
        return episodes
    name = f" {normalize(PurePosixPath(rel_path).stem)} "
    named = {
        e.episode for e in title.episodes
        if e.season == 0 and not _GENERIC_EPISODE.match(t := normalize(e.title)) and len(t) >= 4 and f" {t} " in name
    }
    return [named.pop()] if len(named) == 1 else episodes


def _played(row: Any) -> dict[str, Any]:
    """The viewer's playback fields of a media row joined to user_playback (played_at: when it was last played, so
    the title sheet's Play follows where the viewer is, not the earliest unfinished episode)."""
    keys = row.keys()
    return {
        "position": row["position"] or 0,
        "duration": row["duration"] or 0,
        "played_at": (row["played_at"] if "played_at" in keys else None) or 0,
        "hidden": bool(row["hidden"]) if "hidden" in keys else False,
    }


def local_matches(db: Any, title: Title, target: Target, username: str, *,
                  roots: list[Path] | None = None, unfinished: list[dict[str, Any]] | None = None,
                  held: list[dict[str, Any]] | None = None, complete: Collection[int] = (),
                  ) -> list[dict[str, Any]]:
    """This account's library copies of ``title`` (``target``: one season or episode). Day 47 PR B (docs/PLAY-NOW.md
    "Day 47: an unfinished copy isn't yours yet"): a copy that never finished downloading (``health.unfinished``) is
    not one of them, so nothing counts it as owned and Get & play fetches it again; ``unfinished``, when given,
    collects where those copies were (``{"season", "episodes"}``) for the title page's words, and ``held`` their
    rows' ``id``, ``root_index`` and ``rel_path`` (``owned_copies`` asks qBittorrent about them). ``complete``: ids
    qBittorrent reports complete, never left out. Round 2 of #1053: a left-out copy still hands its place to a healthy
    copy of the same title first (``healthy_first``), as a bad copy does: the replacement kept no resume point."""
    token = _key_token(title.title)
    with db.connect() as conn:
        sql = (
            "SELECT media.*, playback.position, playback.duration, playback.hidden, "
            "playback.updated_at AS played_at FROM media "
            "LEFT JOIN user_playback playback ON playback.media_id = media.id AND playback.username = ? "
            "WHERE media.kind='video'"
        )
        rows = (
            conn.execute(sql + " AND (media.rel_path LIKE ? OR media.id IN "  # noqa: S608
                         "(SELECT media_id FROM title_pick WHERE title_id=?)) LIMIT 2000",
                         (username, f"%{token}%", target.imdb_id)).fetchall()
            if token
            else (conn.execute(sql + " LIMIT 2000", (username,)).fetchall())
        )
        matched = [(row, verdict) for row in rows if (verdict := row_match(row, target)) is not None]
        gone = health.unfinished(conn, [row["id"] for row, _ in matched]) - set(complete)
        if gone:
            if unfinished is not None:
                unfinished.extend({"season": v.seasons[0] if v.seasons else None,
                                   "episodes": catalog_episodes(title, v.seasons[0] if v.seasons else None,
                                                                v.episodes, row["rel_path"])}
                                  for row, v in matched if row["id"] in gone)
            if held is not None:
                held.extend({"id": row["id"], "root_index": row["root_index"], "rel_path": row["rel_path"]}
                            for row, _ in matched if row["id"] in gone)
        # Day 31 P0 (docs/PLAY-NOW.md "Day 31: a copy that can't play"): a copy the server knows can't start, so Play
        # fetches a fresh one instead of opening it. Spots as this account's Library health shows them.
        broken = health.wont_start(conn, [row["id"] for row, _ in matched], username)
        # healthy copies first (bugfinder #156); a left-out unfinished copy is a bad one (its read failed)
        bad = bad_copies(conn, [row["id"] for row, _ in matched], username) | gone
        unused = unused_copies(conn, [row["id"] for row, _ in matched])
        passed = passed_copies(conn, [row["id"] for row, _ in matched], username)
        pending = pending_prunes(conn) if roots and matched else set()
        chosen = kept_copies(conn) if len(matched) > 1 else set()
    found = []
    for row, verdict in matched:
        # A slow move can have landed while the row is still needed for Undo. Only stat pending copies.
        if roots and row["id"] in pending and (row["root_index"] >= len(roots)
                                                or not (roots[row["root_index"]] / row["rel_path"]).is_file()):
            continue
        season = verdict.seasons[0] if verdict.seasons else None
        found.append(
            {
                "media": _item(row).model_dump(),
                "season": season,
                "episodes": catalog_episodes(title, season, verdict.episodes, row["rel_path"]),
                **_played(row),
                "root_index": row["root_index"],
                **({"unplayable": True} if row["id"] in broken else {}),
                **({"unused": True} if row["id"] in unused else {}),  # the administrator's mark (Use again)
                **({"passed": True} if row["id"] in passed else {}),  # this account switched away (its Use again)
            }
        )
    found = healthy_first(found, bad)
    if gone:  # round 2 of #1053: after the hand-over, so a healthy copy keeps the unfinished one's place
        found = [m for m in found if m["media"]["id"] not in gone]
    if chosen:
        share_place(found, chosen)
    found.sort(key=lambda m: (m["season"] or 0, (m["episodes"] or [0])[0], bool(m.get("health_behind")),
                              -m["media"]["size"]))
    return found


def torrent_files(db: Any, rel: str, username: str) -> list[Any]:
    escaped = rel.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    with db.connect() as conn:
        return conn.execute(
            "SELECT media.*, playback.position, playback.duration, playback.hidden, "
            "playback.updated_at AS played_at FROM media "
            "LEFT JOIN user_playback playback ON playback.media_id = media.id AND playback.username = ? "
            "WHERE media.root_index=0 AND media.kind='video' "
            "AND (media.rel_path=? OR media.rel_path LIKE ? ESCAPE '\\') "
            "ORDER BY media.size DESC LIMIT 500",
            (username, rel, escaped + "/%"),
        ).fetchall()


def download_path(raw: dict[str, Any], save_root: str) -> str:
    """The same single-file path for playback, review and move reconciliation."""
    name = str(raw.get("name") or "")
    content = str(raw.get("content_path") or "")
    if not content and raw.get("save_path"):
        content = str(PurePosixPath(str(raw["save_path"])) / name)
    return _relative(content, save_root, name).strip("/")


def _available_files(state: Any, rel: str, username: str, digest: str,
                     torrents: list[dict[str, Any]]) -> tuple[list[Any], int | None]:
    """A move can land after the torrent list was read. Check again before joining by path.

    A manual prune moves only a single file. Match its hash too, so a replacement download with
    the same name stays playable. A held action belongs to its original media id, not a later
    download of the same release.
    """
    rows = torrent_files(state.db, rel, username)
    with state.db.connect() as conn:
        action = conn.execute(
            "SELECT state, json_extract(stamp, '$.media_id') FROM caretaker_actions "
            "WHERE kind='prune' AND root_index=0 AND state IN ('moving','failed','held','purging') "
            "AND rel_path=? AND json_valid(stamp) AND lower(json_extract(stamp, '$.hash'))=? "
            "AND (state!='failed' OR at>?) ORDER BY id DESC LIMIT 1", (rel, digest, time.time() - FAILED_RECHECK),
        ).fetchone()
    if not action:
        return rows, None
    status, old_id = action
    if not (state.settings.media_roots[0] / rel).is_file():
        return [], old_id
    if status in ("held", "purging"):
        # A new id at this exact path overrides the hold only when no other hash claims it.
        # Otherwise an old list entry could borrow a different download's replacement file.
        if any(str(t.get("hash", "")).lower() != digest
               and download_path(t, state.settings.qbit_save_path) == rel for t in torrents):
            return [], old_id
        # The replacement exists on disk before its first index. An empty result without a
        # removed id lets availability report finishing and request the normal background scan.
        if rows and not any(r["rel_path"] == rel and r["id"] > old_id for r in rows):
            return [], old_id
    return rows, None


def _relative(content_path: str, save_root: str, name: str) -> str:
    with contextlib.suppress(ValueError):
        return PurePosixPath(content_path).relative_to(PurePosixPath(save_root)).as_posix()
    return name


def unfinished_local(row: Any, torrents: list[dict[str, Any]], save_root: str, finished: Collection[str] = ()) -> bool:
    """Preallocated files in an unfinished torrent are not yet library episodes. ``finished``: library paths whose
    file qBittorrent already reports complete (``finished_files``), which stay: an episode done in a season pack
    that is fetching another episode is still in the library (round 4, docs/GET-AND-PLAY.md).

    Day 22 (docs/STREAMING.md "Day 22: server", item 4): answered by the Library's index of the downloads
    (``library.Fetching.holder``, the same rule), built once per list of downloads. Every caller asks it file by file
    with one list (availability, Continue watching, a member's media list, Follow, the warm-up and trickplay probes),
    and each call parsed every download's path: 1,200 dead downloads cost each file 1,200 parses (PT-71)."""
    if row["root_index"] != 0 or row["rel_path"] in finished:
        return False
    return _fetching(torrents, save_root).holder(row, finished) is not None


def parked(raw: dict[str, Any]) -> bool:
    """Day 29 (owner P0, docs/GET-AND-PLAY.md "Day 29: the next episode, without stopping"): a download that reads
    100% with files nobody asked for, a pack Get & play cut down to its episodes. qBittorrent and the engine count
    only the wanted files (``size``, of ``total_size``); the others are on disk all the same, as long as the episode
    and empty past the piece they share with a wanted one (Brannock S1 E2: 289 MB long, 1 MB written, "stops at 0:07").
    They are not library files (``unfinished_local``); its finished ones are (``finished_files``)."""
    return float(raw.get("progress", 0) or 0) >= 1 and int(raw.get("total_size") or 0) > int(raw.get("size") or 0) > 0


def parked_local(row: Any, torrents: list[dict[str, Any]], save_root: str, finished: Collection[str] = ()) -> bool:
    """``unfinished_local`` for a file of a ``parked`` download: an episode its pack never fetched, not on its way."""
    if row["root_index"] != 0 or row["rel_path"] in finished:
        return False
    holder = _fetching(torrents, save_root).holder(row, finished)
    return holder is not None and parked(holder[1])


def qbit_complete(row: Any, torrents: list[dict[str, Any]], save_root: str, done: Collection[str]) -> bool:
    """Round 2 of #1053 (docs/PLAY-NOW.md "Day 47: an unfinished copy isn't yours yet"): qBittorrent's own word that
    this library file is complete, which no health verdict overrules. A finished file of a download still fetching
    others or cut down (``done``: ``finished_files`` without its ``uncertain`` guesses), or any file of a finished
    whole download."""
    if row["root_index"] != 0:
        return False
    path = str(row["rel_path"])
    if path in done:
        return True
    for raw in torrents:
        if float(raw.get("progress", 0) or 0) < 1 or parked(raw):
            continue
        rel = _relative(str(raw.get("content_path") or ""), save_root, str(raw.get("name", ""))).rstrip("/")
        if rel and (path == rel or path.startswith(rel + "/")):
            return True
    return False


async def owned_copies(state: Any, title: Title, target: Target, username: str, torrents: list[dict[str, Any]], *,
                       roots: list[Path] | None = None, wait: float | None = None,
                       ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[int]]:
    """``local_matches`` with qBittorrent's word on the copies it would leave out (``qbit_complete``): the title's
    copies, the title page's words about the unfinished ones, and the ids left out. The title page's two answers
    (``availability``, the quick ``library_answer``) decide once with it, so a download qBittorrent reports complete
    is never also called unfinished. ``wait``: seconds for qBittorrent's file lists (late: no word, left out)."""
    unfinished: list[dict[str, Any]] = []
    held: list[dict[str, Any]] = []
    local = await asyncio.to_thread(local_matches, state.db, title, target, username, roots=roots,
                                    unfinished=unfinished, held=held)
    if not held:
        return local, unfinished, set()
    save = state.settings.qbit_save_path
    uncertain: set[str] = set()
    done: set[str] = set()
    with contextlib.suppress(asyncio.TimeoutError):
        done = await asyncio.wait_for(
            finished_files(state, torrents, {str(h["rel_path"]) for h in held if h["root_index"] == 0}, uncertain),
            wait)
    complete = {int(h["id"]) for h in held if qbit_complete(h, torrents, save, done - uncertain)}
    if complete:
        unfinished, held = [], []
        local = await asyncio.to_thread(local_matches, state.db, title, target, username, roots=roots,
                                        unfinished=unfinished, held=held, complete=complete)
    return local, unfinished, {int(h["id"]) for h in held}


_FETCHING_KEEP = 4  # lists of downloads whose index is kept (callers in worker threads may interleave a few)
_fetchings: list[tuple[list[dict[str, Any]], int, str, Any]] = []


def _fetching(torrents: list[dict[str, Any]], save_root: str) -> Any:
    """``library.Fetching`` of this very list (kept by identity and length, so a list grown since is indexed afresh)."""
    from app.routers.library import Fetching

    for kept, length, root, fetching in list(_fetchings):
        if kept is torrents and length == len(torrents) and root == save_root:
            return fetching
    fetching = Fetching(torrents, save_root)
    _fetchings[:] = [(torrents, len(torrents), save_root, fetching), *_fetchings[:_FETCHING_KEEP - 1]]
    return fetching


def _unfinished_scan(row: Any, torrents: list[dict[str, Any]], save_root: str, finished: Collection[str] = ()) -> bool:
    """``unfinished_local`` before day 22: a pass over every download. Kept for the test that the index answers the
    same."""
    if row["root_index"] != 0 or row["rel_path"] in finished:
        return False
    for raw in torrents:
        if float(raw.get("progress", 0)) >= 1 and not parked(raw):
            continue
        rel = _relative(str(raw.get("content_path") or ""), save_root, str(raw.get("name", "")))
        if rel and (row["rel_path"] == rel or row["rel_path"].startswith(rel.rstrip("/") + "/")):
            return True
    return False


def _file_rel(torrent: dict[str, Any], file: dict[str, Any], save_root: str) -> str | None:
    """A torrent file's library path (root 0), like ``partial._container_path`` relative to the downloads folder."""
    full = PurePosixPath(str(torrent.get("save_path") or save_root)) / str(file.get("name") or "")
    try:
        rel = full.relative_to(PurePosixPath(save_root))
    except ValueError:
        return None
    return None if ".." in rel.parts else rel.as_posix()


async def finished_files(state: Any, torrents: list[dict[str, Any]], paths: set[str],
                         uncertain: set[str] | None = None) -> set[str]:
    """Which of these library paths are files qBittorrent reports complete inside a torrent that is still
    downloading. A pack Get & play cut down to episode 1 reads 100% once that file is done, and unfinished again
    when Play asks it for episode 2: episode 1 must not leave the library meanwhile. Only torrents holding one of
    ``paths`` are asked for their file list (briefly cached qBittorrent reads, each account's own: ``keep_look``).
    Day 29: a ``parked`` download (100%, cut down) is asked too; one whose list doesn't come keeps its files, as
    before (it has at least one finished file, so an empty list is no answer)."""
    save_root = state.settings.qbit_save_path
    holders = []
    for raw in torrents:
        if float(raw.get("progress", 0) or 0) >= 1 and not parked(raw):
            continue
        rel = _relative(str(raw.get("content_path") or ""), save_root, str(raw.get("name", ""))).rstrip("/")
        if rel and any(p.startswith(rel + "/") for p in paths):  # a single file is finished with its torrent
            holders.append((raw, rel))

    found = await asyncio.gather(*(_finished_in(state, raw, save_root) for raw, _rel in holders))
    unknown = {p for (raw, rel), done in zip(holders, found, strict=True) if parked(raw) and not done
               for p in paths if p.startswith(rel + "/")}
    if uncertain is not None:
        uncertain.update(unknown)  # the legacy library fallback cannot certify a warmed file
    return (set().union(*found) & paths) | unknown


FINISHED_SECONDS = 30.0  # an unmoved download's finished files are read again after this long
# Day 27 (docs/SECURITY.md "Day 27: the manifest's debt"): what one account's looks at a download kept (finished files,
# file lists, a pack's progress, `arriving`) is that account's own (``qbit.ACCOUNT``; None: the server's own work), in
# its own budget: B's page found the work A's look had done, so B could tell that someone looked at that download.
LOOKS_KEPT = 512  # downloads, the server's own looks (health, warm-up, Follow's pass, trickplay)
LOOKS_MEMBER = 128  # downloads, each account's own


def keep_look(kept: dict[tuple[str | None, str], Any], key: tuple[str | None, str], entry: Any,
              server: int = LOOKS_KEPT) -> None:
    """Keep ``entry`` under ``key`` (account, download), newest last; that account's oldest past its budget go."""
    kept.pop(key, None)
    kept[key] = entry
    mine = [k for k in kept if k[0] == key[0]]
    for old in mine[:max(0, len(mine) - (server if key[0] is None else LOOKS_MEMBER))]:
        del kept[old]


async def _finished_in(state: Any, raw: dict[str, Any], save_root: str) -> set[str]:
    """The library paths of one unfinished torrent's complete files, kept per download and progress (round 5,
    docs/GET-AND-PLAY.md): the Library page, the quick library answer, Follow, health, warmup and trickplay all ask,
    and a Home or Library render asks once per followed show or title. A file can only finish (or a new one be
    turned on) when the torrent's progress moves, so a list is kept while the progress, state and folder read the
    same, for at most ``FINISHED_SECONDS``. A paused, stalled or queued pack is asked twice a minute at most; a
    moving one once per torrent read (qBittorrent's one-second read cache), however many callers ask."""
    digest = str(raw.get("hash", "")).lower()
    key = (ACCOUNT.get(), digest)  # this account's own looks (day 27)
    stamp = (float(raw.get("progress", 0) or 0), str(raw.get("state") or ""), str(raw.get("save_path") or ""))
    kept: dict[tuple[str | None, str], tuple[float, tuple[float, str, str], set[str]]] | None = getattr(
        state, "_finished_cache", None)
    if kept is None:
        kept = state._finished_cache = {}
    now = time.monotonic()
    entry = kept.get(key)
    if entry and entry[1] == stamp and now - entry[0] < FINISHED_SECONDS:
        return entry[2]
    try:
        files = await state.qbit.files(digest)
    except QbitError:
        return set()  # unknown: hidden, as before (and not kept)
    done = {rel for f in files if float(f.get("progress", 0) or 0) >= 1 and (rel := _file_rel(raw, f, save_root))}
    keep_look(kept, key, (now, stamp, done))
    return done


# --------------------------------------------------------------------------- Get & play: one episode out of a pack

TOP_PRIORITY = 7  # qBittorrent's "maximal" file priority: an asked episode in someone else's whole pack
ADD_SLACK = 120.0  # seconds: a submission this long before qBittorrent's added_on still belongs to that add
AUTOMATIC_KINDS = {"ready-ahead", "follow"}  # submission kinds nobody pressed Play for


@dataclass
class PackPick:
    """Episodes asked for out of one season pack (mark_episode links in the submission audit since it was added)."""

    season: int
    episodes: list[int]  # first ask first
    latest: dict[str, int]  # account -> the episode it asked for last: the one its Play streams
    created: bool  # a Get & play ask added the pack (not someone's download it joined)
    whole: bool  # someone also asked for the whole pack since: every file is wanted again
    # Episodes a person asked for themselves (not only ready-ahead or Follow, nor a since-deleted account): only
    # these may jump the queue of someone else's whole pack (TOP_PRIORITY).
    asked: frozenset[int] = frozenset()

    @property
    def only(self) -> bool:
        """Fetch only the asked episodes' files."""
        return self.created and not self.whole


def submissions_for(db: Any, hashes: set[str]) -> dict[str, list[dict[str, Any]]]:
    """Every audited add or join of these downloads, oldest first."""
    if not hashes:
        return {}
    marks = ",".join("?" * len(hashes))
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT lower(info_hash) AS hash, created_at, kind, source, username, request_id "  # noqa: S608
            "FROM submissions "
            f"WHERE lower(info_hash) IN ({marks}) ORDER BY created_at, id",  # placeholders only
            sorted(hashes),
        ).fetchall()
    found: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        found.setdefault(row["hash"], []).append(dict(row))
    return found


def pack_pick(raw: dict[str, Any], rows: list[dict[str, Any]]) -> PackPick | None:
    """What Get & play asked of this download since it was added, or None when nothing asked for one episode."""
    added = float(raw.get("added_on", 0) or 0)
    asks = [(row, marked_episode(row["source"])) for row in rows if float(row["created_at"]) >= added - ADD_SLACK]
    picked = [(row, mark) for row, mark in asks if mark]
    if not picked:
        return None
    season = picked[0][1][0]
    episodes: list[int] = []
    latest: dict[str, int] = {}
    asked: set[str] = set()  # accounts that pressed Get & play themselves
    pressed: set[int] = set()  # the episodes they pressed it on
    for row, (s, e) in picked:
        if s != season:
            continue
        if e not in episodes:
            episodes.append(e)
        # The account's own Play wins over what ready-ahead or Follow fetched for it meanwhile (the next episode),
        # so the episode it is waiting on keeps its stream.
        # A join by ready-ahead or Follow is kind "joined" with request_id naming the service (docs/DOWNLOADS.md).
        user, automatic = row["username"], bool(AUTOMATIC_KINDS & {row["kind"], row.get("request_id")})
        if user and not (automatic and user in asked):
            latest[user] = e
            if not automatic:
                asked.add(user)
                if not user.startswith(RETIRED_PREFIX):
                    pressed.add(e)
    first_row, first_mark = asks[0]
    return PackPick(season, episodes, latest, created=first_mark is not None and first_row["kind"] != "joined",
                    whole=any(mark is None for _, mark in asks), asked=frozenset(pressed))


def _applied(state: Any) -> dict[str, tuple[Any, ...]]:
    """Per download, the file selection last sent to qBittorrent: sent once per change, so a later manual change
    in qBittorrent stands until someone asks for another episode."""
    applied: dict[str, tuple[Any, ...]] | None = getattr(state, "_pack_selections", None)
    if applied is None:
        applied = {}
        state._pack_selections = applied
    return applied


def _selection(raw: dict[str, Any], pick: PackPick) -> tuple[Any, ...]:
    """What a sent selection is told apart by. ``added_on``: a pack removed and added again (Play cancels a copy
    that lost its race; a later Get & play adds the same pack back) is a new download in qBittorrent, every file
    wanted again, so the same ask must be sent again (pre-deploy review, docs/GET-AND-PLAY.md)."""
    return (float(raw.get("added_on", 0) or 0), pick.only, pick.created, frozenset(pick.episodes), pick.asked)


def pack_selected(state: Any, raw: dict[str, Any], pick: PackPick) -> bool:
    """True when this pick's selection was already sent for this add of the download."""
    return _applied(state).get(str(raw.get("hash", "")).lower()) == _selection(raw, pick)


def _lock(state: Any, digest: str) -> asyncio.Lock:
    """One selector per download at a time: Play's poll, ready-ahead and Follow may select the same pack at once,
    and two of them reading "first and last pieces first" off would toggle it on and back off."""
    locks: dict[str, asyncio.Lock] | None = getattr(state, "_pack_locks", None)
    if locks is None:
        locks = {}
        state._pack_locks = locks
    if digest not in locks and len(locks) >= 512:
        for key in [k for k, lock in locks.items() if not lock.locked()]:
            del locks[key]
    return locks.setdefault(digest, asyncio.Lock())


async def select_pack_files(state: Any, raw: dict[str, Any], pick: PackPick) -> dict[int, dict[str, Any] | None] | None:
    """Make qBittorrent fetch the asked episodes' files of a season pack (only those, when a Get & play ask added
    it) with their first and last pieces first, like a single-file Play. Returns each asked episode's file (None:
    the pack doesn't have it), or None until qBittorrent has the pack's file list."""
    digest = str(raw.get("hash", "")).lower()
    async with _lock(state, digest):
        return await _select_pack_files(state, digest, raw, pick)


async def _select_pack_files(state: Any, digest: str, raw: dict[str, Any],
                             pick: PackPick) -> dict[int, dict[str, Any] | None] | None:
    try:
        files = await state.qbit.files(digest)  # read after any selector before us wrote (writes clear the cache)
    except QbitError:
        return None
    if not files:
        return None  # still fetching the file list ("Getting file details")
    found = {e: episode_file(files, pick.season, e) for e in pick.episodes}
    wanted = {int(f["index"]) for f in found.values() if f}
    if (entry := _play_stages(state).get(digest)) is not None:
        # Day 30, Riptide round 5: the press's stages line says how many files its pack selected (0: the 13:57 death)
        entry["files"] = len(wanted)
    applied = _applied(state)
    signature = _selection(raw, pick)

    def priority(f: dict[str, Any]) -> int:
        return int(f.get("priority", 1) or 0)

    def unfinished(f: dict[str, Any]) -> bool:
        return float(f.get("progress", 0) or 0) < 1

    joined = not pick.only and not pick.created  # someone else's whole pack (below)
    first: set[int] = set()  # the unfinished files a person asked for themselves: these may jump its queue
    playing: set[int] = set()  # the pack's files someone plays through the gate right now
    if joined:
        from app.partial import gate_for

        playing = gate_for(state).reading(digest)
        first = {int(f["index"]) for e, f in found.items() if f and e in pick.asked and unfinished(f)}
        # A queue jump that no longer stands goes back to normal, so nothing stays at the top priority: its file
        # finished, nobody but ready-ahead or Follow asks for it, or someone plays another file of the pack.
        stale = [int(f["index"]) for f in files if priority(f) == TOP_PRIORITY
                 and (int(f["index"]) not in first or playing - {int(f["index"])})]
        if stale and await _lower(state, digest, stale, files):
            applied.pop(digest, None)  # raised again once it stands again (the playback ended)
    if applied.get(digest) == signature:
        return found

    high: list[int] = []
    busy = False  # an asked file waits because someone plays another file of this pack (below)
    if pick.only:
        on = [int(f["index"]) for f in files if int(f["index"]) in wanted and priority(f) == 0]
        off = [int(f["index"]) for f in files if int(f["index"]) not in wanted and priority(f) > 0] if wanted else []
    elif pick.created:
        on, off = [int(f["index"]) for f in files if priority(f) == 0], []  # now wanted whole: every file again
    else:
        # Someone else's whole pack is never cut down, but sequential download would fetch every earlier episode
        # before the asked one: its unfinished file goes to the top priority, whose pieces qBittorrent (libtorrent)
        # picks before the sequential order (round 4, docs/GET-AND-PLAY.md). The rest of the season still follows.
        # Not while someone plays another of its unfinished files through the gate: they would share the bandwidth
        # and stall; asked again at the next answer, once that playback has ended.
        # Only an episode a person pressed Play on, never one ready-ahead or Follow fetches ahead (review of round 4).
        busy = any(playing - {i} for i in first)
        high = [int(f["index"]) for f in files if int(f["index"]) in first and priority(f) < TOP_PRIORITY
                and not playing - {int(f["index"])}]
        on = [int(f["index"]) for f in files if int(f["index"]) in wanted and priority(f) == 0
              and int(f["index"]) not in high]
        off = []
    try:
        await state.qbit.set_file_priority(digest, off, 0)  # first, so the sequential download moves on at once
        await state.qbit.set_file_priority(digest, on, 1)
        await state.qbit.set_file_priority(digest, high, TOP_PRIORITY)
        if pick.only and not wanted:
            # Not in this pack: stop it fetching a season nobody asked for. Play moves on to the next copy and
            # cancels this one (an error phase below).
            await state.qbit.pause([digest])
            _select_paused(state).add(digest)
        elif pick.only and wanted and digest in _select_paused(state):
            # Day 30 (triage, production 12-03 00:51): this step paused the pack for an episode it lacks (S1 E0), and
            # an ask for one it has came next; nothing resumed it, so that press waited on a paused copy.
            await state.qbit.resume([digest])
            _select_paused(state).discard(digest)
        if (on or off) and not (pick.only and not wanted) and raw.get("f_l_piece_prio") is False \
                and await _first_last_off(state, digest):
            await state.qbit.toggle_first_last_piece_prio([digest])
    except QbitError as exc:
        log.warning("could not select the episode's file", extra={"hash": digest, "reason": str(exc)[:200]})
        return found  # tried again on the next answer
    if (on or off) and (pick.only or pick.created):
        # Only a pack a Get & play made: never someone else's whole pack, whose ends were theirs to set (review m4).
        _first_last_later(state, digest)
    for f in files:
        index = int(f["index"])
        if index in off:
            f["priority"] = 0
        elif index in high:
            f["priority"] = TOP_PRIORITY
        elif index in on:
            f["priority"] = 1
    from app.routers.torrents import PAUSED_STATES

    if (on or high) and str(raw.get("state", "")) in PAUSED_STATES:
        # Day 38 P0: a selection wants this file now. Stopped when its earlier episodes finished (``resting``) or
        # part-way; start_resting leaves what Clearstream or a person holds.
        await start_resting(state, digest, "selection")
    if high:
        # Remembered, so a read opening on another file of this pack lowers it at once (_read_opened).
        _raised(state).setdefault(digest, set()).update(high)
        from app.partial import gate_for

        gate = gate_for(state)
        if gate.opened is None:
            gate.opened = lambda pf: _read_opened(state, pf)
    if busy:
        return found  # not marked sent: the asked file is raised once nobody plays another file of this pack
    applied[digest] = signature
    while len(applied) > 512:
        applied.pop(next(iter(applied)))
    log.info("selected episode files", extra={"hash": digest, "files": len(wanted), "only": pick.only,
                                              "first": len(high)})
    return found


def _select_paused(state: Any) -> set[str]:
    """Day 30: the packs this process paused because they lack the asked episode (``_select_pack_files``), resumed by a
    later ask that finds its file there. Never a pause someone made in Downloads."""
    paused: set[str] | None = getattr(state, "_pack_paused", None)
    if paused is None:
        paused = set()
        state._pack_paused = paused
    while len(paused) > 512:
        paused.pop()
    return paused


# ------------------------------------------------------------------ day 38 P0: a resting download starts again
# qBittorrent stops a download once what it wants is done (share limits ratio 0, action Stop: no seeding, by design).
# A season pack cut down to some episodes stops the moment those finish; a later selection (ready-ahead's next
# episode, Follow, a Get & play) wants more of it, which made it "stoppedDL" and never started it. Production 12-09:
# the next episode sat at 0% for 95 minutes and Play's wait said "This download is paused", with no way on
# (docs/SELF-HEALING.md "Day 38: resting downloads").

REST_BEGUN = 0.02  # a wanted file past this was downloading when it stopped: paused mid-file, not resting
REST_PIECES = 2  # ... unless that is no more than the pieces it shares with its finished neighbours (big pieces)
WAKE_GAP = 10.0  # s between Play's wake-ups of one download (its wait asks every second or two)
PERSON_PAUSED = "downloads.person_paused"  # settings table: the hashes a person paused in Downloads
KEPT_ASKED = "downloads.kept_asked"  # settings table: hash -> when Play or a player asked for a copy Back had kept
PAUSE_GONE_ROUNDS = 3  # a person's pause is forgotten once that many real listings in a row lack its download
SWEEP_TRIES = 3  # the sweep's starts of one download per hour; more means someone keeps stopping it outside Clearstream
KEEP_GRACE = 30.0  # s after Back's keep: a Play poll or save then is still Back's own (a wait answers in 10 s)
REST_SHARE = 0.10  # review m-c of #574: the shared pieces count only up to this share of a small file
KEPT_LOOKBACK = 30 * 86400.0  # how far back a played file looks for its download's keep (an index-bounded read)
_waking: set[asyncio.Task[None]] = set()  # running Play wake-ups, kept so they aren't collected
_KEPT_LOCK = threading.Lock()  # review nit of #574: ``_kept_asked`` is changed from worker threads (resumes, saves)


def resting(raw: dict[str, Any], files: list[dict[str, Any]]) -> bool:
    """qBittorrent stopped this download when what it wanted finished, and a later selection wants more of it:
    stopped, some wanted file finished, every unfinished wanted file not begun (at most REST_BEGUN of it, or the
    REST_PIECES pieces it shares with its neighbours: 16 MiB pieces are 3% of a 541 MiB episode, production 12-09).
    Told by the files: qBittorrent resets ``completion_on`` once the download is unfinished again."""
    from app.routers.torrents import PAUSED_STATES

    if str(raw.get("state", "")) not in PAUSED_STATES:
        return False
    wanted = [f for f in files if int(f.get("priority", 1) or 0) > 0]
    left = [f for f in wanted if float(f.get("progress", 0) or 0) < 1]
    if not 0 < len(left) < len(wanted):
        return False
    piece = _piece_bytes(files)
    return all(float(f.get("progress", 0) or 0) * int(f.get("size", 0) or 0) <= _not_begun(files, f, piece)
               for f in left)


def _not_begun(files: list[dict[str, Any]], f: dict[str, Any], piece: float) -> float:
    """The bytes a file may have without having begun: REST_BEGUN of it, or (review m-c of #574) the pieces it shares
    with a finished neighbour, at most REST_SHARE of it: a 40 MiB file next to 16 MiB pieces is not "not begun" at
    80%. Only a neighbour that finished shares its end pieces; the files' order is qBittorrent's (the torrent's)."""
    size = int(f.get("size", 0) or 0)
    i = next((n for n, g in enumerate(files) if g is f), -1)
    near = [files[n] for n in (i - 1, i + 1) if 0 <= n < len(files) and i >= 0]
    shared = REST_PIECES * piece if any(float(g.get("progress", 0) or 0) >= 1 for g in near) else 0.0
    return max(REST_BEGUN * size, min(shared, REST_SHARE * size))


def _piece_bytes(files: list[dict[str, Any]]) -> float:
    """The pack's piece size, from its files' ``piece_range`` (the last piece is short, so a hair under): a file
    shares a piece with each neighbour, so one finished next to it gives it up to a piece at each end."""
    try:
        ends = [int(f["piece_range"][1]) for f in files]
    except (KeyError, IndexError, TypeError, ValueError):
        return 0.0  # not told: the flat REST_BEGUN alone
    return sum(int(f.get("size", 0) or 0) for f in files) / (max(ends, default=0) + 1)


def person_paused(state: Any) -> set[str]:
    """The downloads a person paused in Downloads: no sweep or selection starts them again. Play, Downloads' resume
    and a player do, and forget the pause (``note_paused``). In the settings table, so a restart remembers them."""
    paused: set[str] | None = getattr(state, "_person_paused", None)
    if paused is None:
        raw = None
        with contextlib.suppress(Exception):  # a fresh or locked database: nothing remembered
            raw = state.db.get_setting(PERSON_PAUSED)
        try:
            paused = {str(h).lower() for h in json.loads(raw)} if raw else set()
        except (TypeError, ValueError):
            paused = set()
        state._person_paused = paused
    return paused


def _kept_at(db: Any, hashes: set[str]) -> dict[str, float]:
    """``kept_hashes`` with the time of each keep."""
    if not hashes:
        return {}
    with db.connect() as conn:
        rows = conn.execute(
            f"SELECT lower(a.detail), a.created_at FROM audit a WHERE a.action='kept-download' AND lower(a.detail) IN "  # noqa: S608
            f"({','.join('?' * len(hashes))}) AND a.id = (SELECT MAX(b.id) FROM audit b WHERE lower(b.detail)="
            "lower(a.detail))", sorted(hashes)).fetchall()
    return {r[0]: float(r[1]) for r in rows}


def _kept_asked(state: Any) -> dict[str, float]:
    asked: dict[str, float] | None = getattr(state, "_kept_asked", None)
    if asked is None:
        raw = None
        with contextlib.suppress(Exception):  # a fresh or locked database: nothing remembered
            raw = state.db.get_setting(KEPT_ASKED)
        try:
            asked = {str(h).lower(): float(t) for h, t in json.loads(raw).items()} if raw else {}
        except (AttributeError, TypeError, ValueError):
            asked = {}
        state._kept_asked = asked
    return asked


def note_asked_again(state: Any, digest: str, kept_at: float | None = None) -> None:
    """A resume (Play's press, Downloads, a player: ``torrents._restart_claimed``) of a copy Back kept: a fresh ask, so
    the keep no longer holds it (``kept_held``). Remembered in the settings table; only kept copies are written.

    Day 41 round 6 (desk P2): ``kept_at``, the keep this ask ends (``note_played_again``: the saving account's own).
    The ask is then remembered as just after that keep, not as now: a newer keep of the same copy (another account's,
    or a new account's of the same name) stays held, however the two interleave."""
    digest = digest.lower()
    if not _kept_at(state.db, {digest}):
        return
    with _KEPT_LOCK:
        asked = _kept_asked(state)
        ended = math.nextafter(kept_at, math.inf) if kept_at is not None else None  # just after that keep
        asked[digest] = time.time() if ended is None else max(asked.get(digest, 0.0), ended)
        while len(asked) > 256:
            asked.pop(min(asked, key=asked.__getitem__))
        with contextlib.suppress(Exception):  # never fails the resume it follows; in the lock: last write wins in order
            state.db.set_setting(KEPT_ASKED, json.dumps(asked))


def kept_held(state: Any, digests: set[str]) -> set[str]:
    """The copies Back kept that nobody asked for again since: no sweep, selection or Play wait starts them. A new
    Play press (its /resume) or a player does, and that ends the keep (``note_asked_again``). Review B1 of #574: a
    Play wait's poll still in flight at Back restarted the copy Back had just kept."""
    kept = _kept_at(state.db, digests)
    with _KEPT_LOCK:
        asked = dict(_kept_asked(state))
    return {h for h, at in kept.items() if asked.get(h, 0.0) <= at}


def kept_lately(state: Any, digests: set[str], now: float | None = None) -> set[str]:
    """The copies Back kept less than KEEP_GRACE ago: a Play poll or a save now is still Back's own."""
    now = time.time() if now is None else now
    return {h for h, at in _kept_at(state.db, digests).items() if now - at < KEEP_GRACE}


def note_played_again(state: Any, username: str, media_id: int, at: float, generation: int | None = None) -> None:
    """Lead's M3 (review F1 of #574): a keep from Back holds until the person plays that title again. A save of a
    point (``routers/playback.save``) in a file of a download this account kept, observed KEEP_GRACE after the keep
    (Back's own last save is not playing again), ends the keep: ready-ahead's next episode in that pack may start
    it, and Play's wait may wake it. The file is the download's when it sits in its folder (the keep's ``target`` is
    the download's name; a one-file download's name is the file's). Runs in the save's thread, after its commit.

    #581 review: the file must sit at the top of the downloads folder under that name (``media.root_index`` 0, as
    ``file_stream`` maps a download's files), not under any folder of that name: a keep of a pack named like a
    generic "Season 1" ended at a save in another show's "Season 1". Most saves meet no keep at all: the indexed
    audit lookup comes first and the save is done when it finds none.

    Day 41 round 5 (desk P2): only for the account generation that saved (``generation``; None outside a request, and
    the administrator, who has no ``users`` row): a save let in before its account was removed and made again never
    ends the new account's keep. The removed account's own keeps were retired with it (``attribution.retire_owner``)."""
    with state.db.connect() as conn:
        kept = conn.execute(
            "SELECT lower(detail) AS h, target, created_at FROM audit WHERE action='kept-download' AND created_at>? "
            "AND username=? AND detail IS NOT NULL AND created_at<=?", (at - KEPT_LOOKBACK, username, at - KEEP_GRACE)
        ).fetchall()
        if not kept:
            return
        if generation is not None and username != state.settings.admin_username and conn.execute(
                "SELECT 1 FROM users WHERE username=? AND generation=?", (username, generation)).fetchone() is None:
            return
        media = conn.execute("SELECT rel_path FROM media WHERE id=? AND root_index=0", (media_id,)).fetchone()
    if media is None:
        return
    rel = str(media["rel_path"])
    for r in kept:
        target = str(r["target"] or "").strip("/")
        if target and (rel == target or rel.startswith(target + "/")) and r["h"] in kept_held(state, {r["h"]}):
            note_asked_again(state, r["h"], float(r["created_at"]))  # day 41 round 6: this keep, not a newer one


def note_paused(state: Any, digests: Collection[str], paused: bool) -> None:
    """A person paused these downloads (``paused``), or something started them again (or they are gone)."""
    kept = person_paused(state)
    changed = {d.lower() for d in digests} - kept if paused else kept & {d.lower() for d in digests}
    if not changed:
        return
    if paused:
        kept |= changed
    else:
        kept -= changed
    while len(kept) > 512:
        kept.pop()
    with contextlib.suppress(Exception):  # never fails the pause or resume it follows
        state.db.set_setting(PERSON_PAUSED, json.dumps(sorted(kept)))


async def held_by_clearstream(state: Any, digests: set[str], *, play: bool = False) -> dict[str, str]:
    """Which of these stopped downloads are held on purpose, and by what: the disk guard ("disk"), a race's reserve
    ("race"), a pack lacking the asked episode ("no-episode"), a ready-ahead opening ("ahead"), Play's kept copy
    ("kept": ``kept_held``), a person's pause ("person"). A member's hold pauses nothing (``torrents._hide``).
    ``play``: Play's own wait, which starts a ready-ahead opening and a paused copy (anyone's pause: Play is an ask to
    watch now, as its /resume always was), never a copy Back kept."""
    from app.readyahead import service as ready_ahead

    guard = diskguard.service(state)
    why = dict.fromkeys(digests & (guard.paused | guard.full | guard.engine_paused), "disk")
    for r in list(race._races(state).values()):
        for h, c in list(r.copies.items()):
            if c.paused and h in digests:
                why.setdefault(h, "race")
    for h in digests & _select_paused(state):
        why.setdefault(h, "no-episode")
    folder = race._journal(state)

    def stored() -> dict[str, str]:
        found = {h: "race" for h in digests if folder is not None and (folder / f"{h}.json").exists()}
        found.update({h: "kept" for h in kept_held(state, digests)})
        if not play:
            found.update({h: "person" for h in digests & set(person_paused(state))})
            found.update({h.lower(): "ahead" for h in ready_ahead(state).ahead_states() if h.lower() in digests})
        return found

    for h, reason in (await asyncio.to_thread(stored)).items():
        why.setdefault(h, reason)
    return why


def _said_resting(state: Any, digest: str, by: str) -> None:
    """Logged once per download in this process, with the reason."""
    said: set[str] | None = getattr(state, "_resting_said", None)
    if said is None:
        said = state._resting_said = set()
    if by == "sweep":
        _sweep_tries(state).setdefault(digest, []).append(time.monotonic())
    if digest in said:
        return
    said.add(digest)
    while len(said) > 512:
        said.pop()
    log.info("started a resting download again", extra={
        "hash": digest, "by": by, "reason": "Play waits on it" if by == "play" else
        "qBittorrent stopped it when its earlier files finished, and a later selection wants more of it"})


async def start_resting(state: Any, digest: str, by: str) -> bool:
    """Start one resting download again unless something holds it, or the disk guard says the disk is low."""
    if diskguard.service(state).low or await held_by_clearstream(state, {digest}):
        return False
    try:
        await state.qbit.resume([digest])
    except QbitError as exc:
        log.warning("could not start a resting download", extra={"hash": digest, "reason": str(exc)[:200]})
        return False
    _said_resting(state, digest, by)
    return True


async def sweep_resting(state: Any) -> list[str]:
    """``keep_sweeper``'s reconcile, at start-up and each round: every stopped download a later selection wants more
    of (``resting``) starts again, unless it is held (``held_by_clearstream``). It heals what an earlier release or a
    selection made while qBittorrent was away left stopped. Returns the hashes started."""
    from app.routers.torrents import PAUSED_STATES, _finished

    torrents = await state.qbit.torrents()
    listed = {str(r.get("hash", "")).lower(): r for r in torrents}
    if not listed:  # review M1 of #574: an empty (or unreadable) list is qBittorrent away or reloading, never "gone"
        return []
    await asyncio.to_thread(_forget_gone_pauses, state, set(listed))  # review nit of #574: its write, off the loop
    stopped = {h for h, r in listed.items() if h and str(r.get("state", "")) in PAUSED_STATES and not _finished(r)}
    if not stopped or diskguard.service(state).low:
        return []
    held = await held_by_clearstream(state, stopped)
    started: list[str] = []
    for h in sorted(stopped - set(held)):
        if not _may_try(state, h):
            continue
        try:
            files = await state.qbit.files(h)
        except QbitError:
            break  # review m3: qBittorrent is slow or away; the next round tries again
        if files and resting(listed[h], files) and await start_resting(state, h, "sweep"):
            started.append(h)
    return started


def _forget_gone_pauses(state: Any, listed: set[str]) -> None:
    """A person's pause ends with its download: forgotten once PAUSE_GONE_ROUNDS listings in a row lack it, so one
    partial list while qBittorrent reloads forgets nothing (review M1 of #574)."""
    misses: dict[str, int] | None = getattr(state, "_pause_misses", None)
    if misses is None:
        misses = state._pause_misses = {}
    paused = set(person_paused(state))
    for h in list(misses):
        if h in listed or h not in paused:
            misses.pop(h)
    gone = set()
    for h in paused - listed:
        misses[h] = misses.get(h, 0) + 1
        if misses[h] >= PAUSE_GONE_ROUNDS:
            gone.add(h)
            misses.pop(h)
    if gone:
        note_paused(state, gone, False)


def _sweep_tries(state: Any) -> dict[str, list[float]]:
    tries: dict[str, list[float]] | None = getattr(state, "_sweep_tries", None)
    if tries is None:
        tries = state._sweep_tries = {}
    while len(tries) > 512:
        tries.pop(next(iter(tries)))
    return tries


def _may_try(state: Any, digest: str) -> bool:
    """At most SWEEP_TRIES sweep starts of one download an hour (review m1 of #574): one stopped again and again
    (a pause made in qBittorrent's own page) is left alone, with one warning."""
    tries = _sweep_tries(state)
    now = time.monotonic()
    recent = [t for t in tries.get(digest, []) if now - t < 3600]
    if len(recent) >= SWEEP_TRIES:
        if len(recent) == SWEEP_TRIES:
            log.warning("a resting download keeps stopping; the sweep leaves it for an hour", extra={"hash": digest})
            recent.append(now)  # warned once for this hour
        tries[digest] = recent
        return False
    tries[digest] = recent
    return True


def wake_for_play(state: Any, username: str, digest: str, *, again: bool = False) -> None:
    """Play's wait found its own copy stopped: started again in the background, as its /resume does (``restart``:
    a member's resume of a download they joined gives them no pause or removal of it, PT-1). At most every
    WAKE_GAP per download."""
    woken: dict[str, float] | None = getattr(state, "_play_woken", None)
    if woken is None:
        woken = state._play_woken = {}
    now = time.monotonic()
    if now - woken.get(digest, float("-inf")) < WAKE_GAP:
        return
    woken[digest] = now
    while len(woken) > 256:
        woken.pop(next(iter(woken)))
    _background(_play_wake(state, username, digest, again=again), _waking)


async def _play_wake(state: Any, username: str, digest: str, *, again: bool = False) -> None:
    """Review m-a of #574: Back may come between the wait's poll and this wake, which then leaves the copy Back kept.
    ``again`` (m-b): the poll came KEEP_GRACE after the keep, a new press's wait; only a keep since then holds it."""
    from app.routers import torrents as t

    if again:
        if await asyncio.to_thread(kept_lately, state, {digest}):
            return
    elif (_play_stages(state).get(digest) or {}).get("released") or await asyncio.to_thread(
            kept_held, state, {digest}):
        return
    await t.restart(state, username, digest)
    await asyncio.to_thread(t._audit_others, state, username, "resumed-download", digest)
    _said_resting(state, digest, "play")


def _raised(state: Any) -> dict[str, set[int]]:
    """Per download, the files this process raised to TOP_PRIORITY (what a read opening elsewhere lowers)."""
    raised: dict[str, set[int]] | None = getattr(state, "_pack_raised", None)
    if raised is None:
        raised = {}
        state._pack_raised = raised
    while len(raised) > 512:
        raised.pop(next(iter(raised)))
    return raised


async def _lower(state: Any, digest: str, indexes: list[int], files: list[dict[str, Any]] | None = None) -> bool:
    """Put raised files of a download back to normal priority. False when qBittorrent refused (tried again later)."""
    try:
        await state.qbit.set_file_priority(digest, indexes, 1)
    except QbitError as exc:
        log.warning("could not lower the episode's file", extra={"hash": digest, "reason": str(exc)[:200]})
        return False
    left = _raised(state).get(digest, set())
    left.difference_update(indexes)
    if not left:
        _raised(state).pop(digest, None)
    for f in files or []:
        if int(f["index"]) in indexes:
            f["priority"] = 1
    log.info("lowered episode files", extra={"hash": digest, "files": len(indexes)})
    return True


_lowering: set[asyncio.Task[None]] = set()  # running _read_opened lowerings, kept so they aren't collected


def _read_opened(state: Any, pf: Any) -> None:
    """``partial.Gate.opened``: someone started playing a file of a torrent. A queue jump this process gave another
    file of it would share its bandwidth and stall the playback, so it goes back to normal priority now, and is
    raised again at a later answer once nobody plays another file (``_select_pack_files``)."""
    digest = pf.info_hash.lower()
    others = sorted(_raised(state).get(digest, set()) - {pf.index})
    if not others:
        return

    async def lower() -> None:
        async with _lock(state, digest):
            if await _lower(state, digest, others):
                _applied(state).pop(digest, None)

    task = asyncio.get_running_loop().create_task(lower())
    _lowering.add(task)
    task.add_done_callback(_lowering.discard)


async def _first_last_off(state: Any, digest: str) -> bool:
    """Whether "first and last pieces first" is still off now: ``raw`` may be a read from before another selector
    switched it on, and qBittorrent only offers a toggle."""
    torrent = next((t for t in await state.qbit.torrents() if str(t.get("hash", "")).lower() == digest), None)
    return torrent is not None and torrent.get("f_l_piece_prio") is False


# Day 27 (docs/GET-AND-PLAY.md "Day 27: Get & play speed", cause 1): qBittorrent 5.1.0 applies a
# filePrio change on libtorrent's disk thread, and when it lands libtorrent derives every piece's priority from the
# file priorities again. That drops the top priority "first and last pieces first" gave each file's ends, though
# torrents/info still says it is on: an episode's index (an MP4's moov, an MKV's Tags) then came last, with the whole
# file (the private swarm: 49.9 s, against 19.0 s). Switching it off and on again after the change has landed applies
# it again; switched at once, the late change still wins (48.9 s). Twice, in case qBittorrent's disk is slow.
FIRST_LAST_AGAIN = (1.0, 5.0)  # seconds after a file selection at which first and last pieces get the top priority
_first_last_tasks: set[asyncio.Task[None]] = set()


def _first_last_later(state: Any, digest: str) -> None:
    """Give the wanted files' first and last pieces the top priority again, FIRST_LAST_AGAIN after a filePrio."""
    _background(_first_last_again(state, digest), _first_last_tasks)


async def _first_last_again(state: Any, digest: str) -> None:
    waited = 0.0
    for at in FIRST_LAST_AGAIN:
        await asyncio.sleep(at - waited)
        waited = at
        async with _lock(state, digest):
            try:
                torrent = next((t for t in await state.qbit.torrents()
                                if str(t.get("hash", "")).lower() == digest), None)
                if torrent is None:
                    return  # removed
                if float(torrent.get("progress", 0) or 0) >= 1:
                    # Nothing left to fetch, or not yet: a cut-down pack can still read 100 % at 1 s, before the
                    # filePrio change that wants another episode has landed (review m3). The next try looks again.
                    continue
                if torrent.get("f_l_piece_prio") is not False:
                    await state.qbit.toggle_first_last_piece_prio([digest])  # off: the pieces get their file's
                await state.qbit.toggle_first_last_piece_prio([digest])  # on: qBittorrent raises the ends again
            except QbitError as exc:
                log.warning("could not raise the episode's first and last pieces",
                            extra={"hash": digest, "reason": str(exc)[:200]})
                return


SELECT_SECONDS = 180.0  # how long select_when_ready waits for a pack's file list


async def select_when_ready(state: Any, info_hash: str, *, timeout: float = SELECT_SECONDS,
                            interval: float = 1.0) -> bool:
    """Apply a Get & play file selection as soon as qBittorrent has the pack's file list, instead of at the next
    availability answer: ready-ahead and Follow add packs nobody is polling, and sequential download would fetch
    the pack's first episode meanwhile. Start it in the background right after a marked magnet is added
    (``marked_episode(link)``). True once the selection is applied (or there is nothing to select)."""
    loop = asyncio.get_running_loop()
    digest = info_hash.lower()
    deadline = loop.time() + timeout
    while True:
        try:
            raw = next((t for t in await state.qbit.torrents() if str(t.get("hash", "")).lower() == digest), None)
        except QbitError:
            raw = {}
        if raw is None:
            return True  # removed
        if raw:
            rows = await asyncio.to_thread(submissions_for, state.db, {digest})
            pick = pack_pick(raw, rows.get(digest, []))
            # A cut-down pack reads 100% once its wanted files are done (qBittorrent counts only those), so a
            # finished one is still selected: ready-ahead's join for the next episode turns that file on.
            if pick is None and float(raw.get("progress", 0) or 0) >= 1:
                return True  # finished, and nothing asked of it
            if pick is not None and await select_pack_files(state, raw, pick) is not None:
                return True
        if loop.time() + interval > deadline:
            return False
        await asyncio.sleep(interval)

_selections: set[asyncio.Task[bool]] = set()  # running select_when_ready tasks, kept so they aren't collected


def start_selection(state: Any, info_hash: str, link: str | None) -> None:
    """After an add of ``link``: when it asks for one episode of a pack, select that file in the background."""
    if marked_episode(link) is None:
        return
    task = asyncio.get_running_loop().create_task(select_when_ready(state, info_hash))
    _selections.add(task)
    task.add_done_callback(_selections.discard)


FILM_RATE_WAIT = 1.0  # seconds the availability answer waits for the file's details to read its probed rate


async def _film_rate(state: Any, torrent: dict[str, Any], stream: dict[str, Any] | None,
                     ) -> tuple[float | None, bool]:
    """Day 21 (docs/STREAMING.md "Day 21: the download, shown honestly"): the average bytes per second of the file
    Play would stream, from its own probe (its size over ffprobe's duration, ``partial.byte_rate``, the rule the
    opening's ``start_bytes`` uses), or None before the gate's warm-up probe has read it (or for a finished file).
    Day 45: and whether that probe shows a picture whose colours would look wrong (``transcode.raw_wrong_colours``:
    Dolby Vision with no HDR10 base layer), False until it has read it.
    The file is found again by its library path; qBittorrent's 1 s read cache answers what ``stream_option`` asked.
    A slower qBittorrent isn't waited for past FILM_RATE_WAIT (Play polls this answer): the runtime judges then."""
    from app import partial, transcode

    rel = ((stream or {}).get("media") or {}).get("rel_path")
    if not rel:
        return None, False
    try:
        pf = await asyncio.wait_for(partial.find(state, Path(state.settings.downloads_dir) / str(rel), [torrent]),
                                    FILM_RATE_WAIT)
    except Exception:  # noqa: BLE001 - not knowing the rate keeps the catalog's runtime; it never fails the answer
        return None, False
    if pf is None:
        return None, False
    if pf.piece_size > 0:
        note_piece_size(pf.info_hash, pf.piece_size)
    raw = transcode.partial_raw(pf.key)
    return partial.byte_rate(pf, raw), transcode.raw_wrong_colours(raw)


async def file_stream(
    state: Any, torrent: dict[str, Any], file: dict[str, Any], username: str, *, focus: bool = False
) -> dict[str, Any] | None:
    """``partial.stream_option`` for one chosen file of a torrent (an episode out of a season pack) rather than
    the first unfinished one. A finished file in a pack still downloading other episodes plays from disk.
    ``focus``: ``partial.opening``'s (the opening engine's deadlines go to this episode, not the pack's largest)."""
    from app import partial

    downloads = Path(state.settings.downloads_dir)
    path = partial._container_path(str(torrent.get("save_path") or ""), str(file.get("name") or ""),
                                   state.settings.qbit_save_path, downloads)
    if path is None:
        return None
    rel = path.relative_to(downloads).as_posix()

    def lookup() -> Any:
        with state.db.connect() as conn:
            return conn.execute(
                "SELECT media.*, p.position, p.duration FROM media LEFT JOIN user_playback p "
                "ON p.media_id = media.id AND p.username = ? WHERE media.root_index = 0 AND media.rel_path = ?",
                (username, rel),
            ).fetchone()

    row = await asyncio.to_thread(lookup)
    if row is None:
        if await asyncio.to_thread(state.indexer.index_file, 0, path):
            row = await asyncio.to_thread(lookup)
        if row is None:
            return None
    need, held, share = None, False, 100
    if float(file.get("progress", 0) or 0) >= 1:
        ready, fraction = True, 1.0
    else:
        pf = await partial.find(state, path, [torrent])
        if pf is None:
            return None
        if pf.piece_size > 0:
            note_piece_size(pf.info_hash, pf.piece_size)
        # A pack must fill the selected episode's own cache, just like a standalone film.
        found = await partial.opening(state, pf, float(torrent.get("dlspeed", 0) or 0), focus=focus,
                                      username=username, carried=partial.row_carried(torrent), full_cache=True)
        ready, fraction, need = found["ready"], found["head_fraction"], found.get("need_bytes")
        held, share = found.get("held", False), found.get("opening")
    stream = {
        "media": _item(row).model_dump(),
        "position": row["position"] or 0,
        "duration": row["duration"] or 0,
        "ready": ready,
        "fraction": round(fraction, 4),
        "held": held,  # day 27: Play starts another copy alongside (partial.stream_option)
        "opening": share,  # day 28: the wait's percentage (partial.opening_share)
    }
    if need:
        stream["need_bytes"] = need  # the opening Play waits for (prepStatus in app.js)
    return stream


DEAD_START_SECONDS = 20.0


def dead_start(raw: dict[str, Any], now: float | None = None) -> bool:
    """Still getting its file details DEAD_START_SECONDS after it was added, without one peer connected: nobody is
    sharing this copy (or nothing reaches its swarm). With public trackers on every index magnet (qbit.with_trackers)
    a shared copy has peers within seconds; on 2026-11-21 three Plays sat like this until the viewer gave up."""
    added = float(raw.get("added_on") or 0)
    peers = int(raw.get("num_seeds") or 0) + int(raw.get("num_leechs") or 0)
    return added > 0 and peers == 0 and (now or time.time()) - added >= DEAD_START_SECONDS


# Copies Play kept when the viewer closed it (routers/torrents.py ``keep``): paused with their data, so Play again
# resumes them, and deleted by this sweep once nobody did (docs/PLAY-NOW.md "Stuck, queued and slow copies").
KEEP_SWEEP_SECONDS = 60.0
KEEP_LOOKBACK = 7 * 86400.0  # keeps older than this are no longer this sweep's business
ACTIVITY_SLACK = 5.0  # qBittorrent's last_activity may trail the pause by a moment


def _kept(db: Any, now: float) -> list[dict[str, Any]]:
    """The latest keep of each copy, unless anyone added, kept, cancelled or removed it since, or another account joined
    it. Day 30 (triage, production 12-03 00:50): the keeper's own join (Play pressed again on its kept copy) no longer
    counts. Three paused season packs its press of a missing episode kept were joined again 8 s later by the same
    press; no keep or cancel followed a join, so they were nobody's kept copies and stayed 10 h. A join that plays
    resumes the copy, and ``sweep_kept`` leaves anything not paused or that moved since the keep."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT lower(a.detail) AS hash, a.username, a.created_at FROM audit a WHERE a.action='kept-download' "
            "AND a.detail IS NOT NULL AND a.created_at > ? AND a.id = (SELECT MAX(b.id) FROM audit b "
            "WHERE lower(b.detail)=lower(a.detail)) AND NOT EXISTS (SELECT 1 FROM submissions s "
            "WHERE lower(s.info_hash)=lower(a.detail) AND s.created_at > a.created_at "
            "AND NOT (s.username = a.username AND s.kind = 'joined'))",
            (now - KEEP_LOOKBACK,)).fetchall()
    return [dict(r) for r in rows]


def kept_hashes(db: Any, hashes: set[str]) -> set[str]:
    """Which of these downloads were last kept by Play on close (the latest audit row naming them is the keep)."""
    if not hashes:
        return set()
    with db.connect() as conn:
        rows = conn.execute(
            f"SELECT lower(a.detail) FROM audit a WHERE a.action='kept-download' AND lower(a.detail) IN "  # noqa: S608
            f"({','.join('?' * len(hashes))}) AND a.id = (SELECT MAX(b.id) FROM audit b WHERE lower(b.detail)="
            "lower(a.detail))", sorted(hashes)).fetchall()
    return {r[0] for r in rows}


async def sweep_kept(state: Any, now: float | None = None) -> list[str]:
    """Delete the copies Play kept KEEP_SECONDS ago that nobody played since: still paused, unfinished, nothing
    downloaded since the keep (qBittorrent's ``last_activity``), and still the keeper's own add. Their files go as
    ``cancel``'s do, unless another download or the library shares them (``torrents.cleanup_keeps_files``). Returns
    the hashes removed."""
    from app.attribution import record
    from app.routers import torrents as t

    now = now or time.time()
    kept = [k for k in await asyncio.to_thread(_kept, state.db, now) if k["created_at"] <= now - t.KEEP_SECONDS]
    if not kept:
        return []
    torrents = await state.qbit.torrents()
    by_hash = {str(r.get("hash", "")).lower(): r for r in torrents}
    removed: list[str] = []
    for k in kept:
        raw = by_hash.get(k["hash"])
        if k["hash"] in diskguard.service(state).paused:
            continue  # day 31: paused by the disk guard, not by the family: it resumes when the disk has room
        if (raw is None or t._finished(raw) or str(raw.get("state", "")) not in t.PAUSED_STATES
                or float(raw.get("last_activity", 0) or 0) > k["created_at"] + ACTIVITY_SLACK):
            continue  # gone, finished, resumed (Play pressed again, or Downloads), or it moved since
        last = (await asyncio.to_thread(t.latest_adds, state, k["hash"])).get(k["hash"])
        if not last or last["username"] != k["username"]:
            continue  # someone else added it again since: theirs now
        if await asyncio.to_thread(t._others_took_part, state, k["username"], raw):
            continue  # day 27 P0: another account joined or plays it (before the keep, too): theirs as well
        files = not await t.cleanup_keeps_files(state, raw, torrents)
        async with t.deleting_files(state, raw, files=files) as gone:
            await state.qbit.delete([k["hash"]], delete_files=files)
            t.unplaced(state, k["hash"])  # day 37 round 4: gone, its name free at once
            t.invalidate_downloads_view()
            if files:
                await asyncio.to_thread(t.forget_files, state, raw, gone)
        await asyncio.to_thread(record, state.db, k["username"], t.KEEP_EXPIRED, str(raw.get("name") or k["hash"]),
                                k["hash"])
        log.info("kept Play copy expired unplayed", extra={"info_hash": k["hash"], "delete_files": files})
        removed.append(k["hash"])
    return removed


async def keep_sweeper(state: Any) -> None:
    """The background loop for ``sweep_kept`` (app/main.py), and day 27's ``sweep_forced``: at start-up (a restart
    forgot every Play wait), then each round. Day 28: the race copies left behind too (``race.sweep_left``). Day 38:
    resting downloads (``sweep_resting``)."""
    first, away = True, False
    while True:
        if not first:
            await asyncio.sleep(KEEP_SWEEP_SECONDS)
        try:
            await sweep_forced(state)  # asks qBittorrent every round, so it also says whether it is back
            if away:
                log.info("the download client answers again; the background sweeps run again")
            away = False
        except QbitUnavailable as exc:
            # Day 32, round 2 of the stranger walkthrough: an install with no VPN (so no download client, by design)
            # logged this traceback every minute. Said once, plainly, until the client answers again.
            if not away:
                log.warning("the download client isn't answering (no VPN set up yet, or it is restarting); the "
                            "background sweeps wait for it", extra={"error": str(exc)})
            away = True
        except Exception:  # keep the background loop alive
            log.exception("forced-copy sweep failed")
        try:
            await race.sweep_left(state)
        except Exception:  # as above (a locked database too)
            log.exception("race leftover sweep failed")
        if not away:
            try:
                await sweep_resting(state)  # day 38 P0: at start-up too, so a deploy heals what was left stopped
            except QbitError as exc:  # review m4 of #574: a passing client failure, no traceback every minute
                log.warning("resting-download sweep skipped", extra={"reason": str(exc)[:200]})
            except Exception:  # as above
                log.exception("resting-download sweep failed")
        if first:
            first = False
            continue
        try:
            await sweep_kept(state)
        except Exception:  # keep the background loop alive (qBittorrent away, a locked database)
            log.exception("kept-copy sweep failed")
        try:
            from app.routers.torrents import sweep_hidden

            await sweep_hidden(state)  # day 28: a member's pending pause or removal, once its hold has ended
        except Exception:  # as above
            log.exception("hidden-copy sweep failed")


# qBittorrent's state in plain terms, for the page's wait (docs/PLAY-NOW.md "Honest status"). The row's `phase`
# folds "Checking files" and "Preparing disk space" into "queued", which the page read as "Connecting…".
STAGES = {
    "metaDL": "metadata", "forcedMetaDL": "metadata", "queuedDL": "queued", "allocating": "allocating",
    "checkingDL": "checking", "checkingResumeData": "checking", "moving": "moving", "stalledDL": "stalled",
    "downloading": "downloading", "forcedDL": "downloading", "pausedDL": "paused", "stoppedDL": "paused",
    "error": "error", "missingFiles": "error",
}


WRONG_COLOURS_LABEL = "This copy’s colours would look wrong"  # day 45: wait.dead "wrong_colours"
FAKE_LABEL = "That copy was a fake"  # #997: wait.dead "fake" (app/fakes.py)
# #378 part 2 (docs/notes/get-and-play/real-copy.md): wait.dead "too_short". The 12-28 still-frame copy was a
# 33-minute clip for a two-hour film. A real copy is the film's length give or take its credits and cuts.
SHORT_LABEL = "That copy is much shorter than the film"
TOO_SHORT_SHARE = 0.6  # shorter than this share of the catalog's runtime...
TOO_SHORT_GAP = 20 * 60  # ...and at least this many seconds short


# #378 part 2: a dead copy that is a named safety refusal rather than a broken download: not the film (fake: a program
# file, a film only in an archive, a listed decoy), or far too short to be it. ``wait.not_real`` says so, and when
# every copy a press tried ended so, Play says "No real copy yet." (app.js pressPlay), as it does for the add's 409.
NOT_REAL = frozenset({"fake", "too_short"})
# ``Search.snapshot()["ending"]``: the one reason a lookup with nothing to offer ends with, decided here once.
NO_REAL_COPY = "no_real_copy"


def search_ending(answered: bool, offered: bool, cinema_note: Any, unsure: int = 0) -> str | None:
    """#378 part 2 (docs/notes/get-and-play/real-copy.md "Endings"): "No real copy yet." only with proof. Every
    switched-on source answered (``answered``: at least one source, none failed, cut or still out) and nothing is
    offered: no copy at all, or every copy was hidden for a named safety reason (``Search.unsafe``). Copies set aside
    as unsure (``unsure``: the "ambiguous" ones, which may be this film) are no proof either. Otherwise None: the
    client keeps that ending's own words."""
    if not answered or offered or cinema_note or unsure:
        return None
    return NO_REAL_COPY


def too_short(seconds: float | None, minutes: float | None) -> bool:
    """#378 part 2: is a film's file (``seconds`` long, from its own probe) far shorter than the catalog's runtime?
    Never without both numbers."""
    if not seconds or not minutes:
        return False
    runtime = minutes * 60
    return seconds < runtime * TOO_SHORT_SHARE and seconds < runtime - TOO_SHORT_GAP


def wait_facts(raw: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    """What an unfinished download is doing right now, in qBittorrent's own numbers: the page's wait says only
    these. ``peers``/``seeds`` are the peers connected now (not the swarm a tracker reports); members get only
    ``connected`` (member_wait). ``dead``: why the server calls this copy dead ("no_peers": dead_start)."""
    from app.routers.torrents import is_stuck

    status = str(raw.get("state", ""))
    stage = STAGES.get(status, "downloading")
    seeds = int(raw.get("num_seeds") or 0)
    peers = seeds + int(raw.get("num_leechs") or 0)
    added = float(raw.get("added_on") or 0)
    has = raw.get("has_metadata")  # qBittorrent 4.6+; older ones only say so by leaving metaDL
    facts: dict[str, Any] = {
        "stage": stage,
        "metadata": bool(has) if has is not None else stage != "metadata",
        "connected": peers > 0,
        "peers": peers,
        "seeds": seeds,
        "age": max(0, round((now or time.time()) - added)) if added > 0 else None,
        "dead": "no_peers" if stage == "metadata" and dead_start(raw, now) else None,
        "dead_after": DEAD_START_SECONDS,
        "stuck": is_stuck(raw, now or time.time()),  # day 26: the Downloads row's rule, so the sheet says it too
    }
    if stage == "queued" and int(raw.get("priority") or 0) > 0:
        facts["queue"] = int(raw["priority"])  # its place in qBittorrent's download queue, 1 first
    return facts


def member_wait(d: dict[str, Any], own: bool = True) -> None:
    """A member's wait facts (round-3 rule, docs/GET-AND-PLAY.md: no swarm numbers): connected or not, no counts.
    ``own``: they added or joined it; on anyone else's download its queue place and age are not theirs to see either
    (day-1 review)."""
    hidden = {"peers", "seeds"} if own else {"peers", "seeds", "queue", "age", "stuck"}  # stuck: when it last moved
    if d.get("wait"):
        d["wait"] = {k: v for k, v in d["wait"].items() if k not in hidden}


async def network_facts(state: Any, downloads: list[dict[str, Any]], admin: bool = True) -> dict[str, Any] | None:
    """qBittorrent's own connection, asked only while a download has nobody connected: on 2026-11-21 it had 0 DHT
    nodes for 15 hours and every Get & play waited on nothing (docs/OPERATIONS.md, the watchdog's rule). A member
    gets only ``reachable`` (false: 0 DHT nodes and not "connected", that rule) instead of the node count."""
    if not any(d.get("wait") and not d["wait"]["connected"] and d["wait"]["stage"] in {"metadata", "stalled"}
               for d in downloads):
        return None
    try:
        info = await state.qbit.transfer_info()
    except QbitError:
        return None
    nodes = info.get("dht_nodes")
    status = str(info.get("connection_status") or "")
    if not admin:
        return {"status": status, "reachable": not (nodes is not None and int(nodes) == 0 and status != "connected")}
    return {"status": status, "dht_nodes": int(nodes) if nodes is not None else None}


def member_name(title: Title, season: int | None, seasons: list[int], episodes: list[int]) -> str:
    """What a member reads for a download: the catalog title and what it holds, never the release name."""
    if title.kind == "movie":
        year = (re.findall(r"(?:19|20)\d\d", title.year or "") or [""])[0]
        return f"{title.title} ({year})" if year else title.title
    if season is not None and episodes:
        return f"{title.title} · S{season} · E{episodes[0]}"
    if len(seasons) == 1:
        return f"{title.title} · Season {seasons[0]}"
    if seasons:
        return f"{title.title} · Seasons {min(seasons)}–{max(seasons)}"
    return title.title


async def own_tracked(state: Any, hashes: set[str], username: str) -> set[str]:
    """The page's ``hashes`` this account may track: all of them for the administrator; for a member only downloads
    they added or joined (pentest PT-5: any 40-hex value passed here came back with that download's real hash,
    progress and size, someone else's included, and fed PT-1's takeover). The held ask's piece-map refresh
    (``held_availability``) uses the same set (day-2 review)."""
    if not hashes or state.auth.is_admin(username):
        return set(hashes)
    rows = await asyncio.to_thread(submissions_for, state.db, hashes)
    return {h for h in hashes if any(r["username"] == username for r in rows.get(h, []))}


async def availability(state: Any, title: Title, hashes: set[str], username: str, *,
                       play: bool = False) -> dict[str, Any]:
    """What is playable now and what is downloading for this title. ``hashes``: downloads the caller started or
    joined for it (their names may not match). A member's answer carries no release names, and info hashes only
    of downloads that member knows or that their Play must resume (docs/GET-AND-PLAY.md). ``play``: Play's own wait
    asks this (``plan=true``): only then are its tracked copies force-started (day 27 review M2: a title sheet tracks
    its chooser Downloads and "Get missing episodes" adds too)."""
    from app.attribution import Attribution
    from app.readyahead import service as ready_ahead
    from app.routers.torrents import PAUSED_STATES, deleting_snapshot, is_deleting

    worker = health.service(state).captions
    if play and worker:
        worker.foreground()
    admin = state.auth.is_admin(username)
    hashes = await own_tracked(state, hashes, username)
    asked = set(hashes)
    racing = race.enabled(state)  # day 27, CLEARSTREAM_RACE (app/race.py): off, nothing of the race runs
    # Fetched-ahead downloads belong to this title by hash, even when their names don't match it. Day 27: so do the
    # copies this account's Get & play races for it, whose rows the race reads and then leaves out.
    hashes = hashes | await asyncio.to_thread(ready_ahead(state).title_hashes, title.kind, title.id)
    partners = race.partner_hashes(state, username, title.kind, title.id) if racing else set()
    hashes |= partners

    target = target_for(title)
    downloads: list[dict[str, Any]] = []
    downloads_error = None
    try:
        torrents = [t for t in await state.qbit.torrents() if not set_aside_download(t)]
    except QbitError:
        torrents = []
        downloads_error = "Download status is unavailable right now."
    # Read torrents first, then snapshot in-flight delete-with-files paths before local_matches so a concurrently
    # deleted partial download (e.g. an orphaned race partner) is never returned as a finished library file.
    deleting = deleting_snapshot(state)
    # day 47 PR B: copies that never finished stay out (``hidden``), named for the title page's words
    local, unfinished, hidden = await owned_copies(state, title, target, username, torrents,
                                                   roots=state.settings.media_roots)
    owners = await asyncio.to_thread(Attribution.load, state.db, torrents, state.settings.qbit_save_path)
    uncertain: set[str] = set()
    paths = {m["media"]["rel_path"] for m in local if m["root_index"] == 0}
    done = await finished_files(state, torrents, paths, uncertain)
    local = [
        m
        for m in local
        if not is_deleting({"root_index": m["root_index"], "rel_path": m["media"]["rel_path"]}, deleting)
        and not unfinished_local(
            {"root_index": m["root_index"], "rel_path": m["media"]["rel_path"]}, torrents,
            state.settings.qbit_save_path, done,
        )
    ]
    needs_index = False
    playable: list[tuple[int, dict[str, Any]]] = []  # (index in downloads, torrent) still downloading
    chosen: dict[int, dict[str, Any]] = {}  # index in downloads -> the pack file its Play streams
    mine: list[tuple[dict[str, Any], Any]] = []
    for raw in torrents:
        verdict = match_release(str(raw.get("name", "")), target, strict=False)
        if str(raw.get("hash", "")).lower() in hashes or isinstance(verdict, Match):
            mine.append((raw, verdict))
    audit = await asyncio.to_thread(submissions_for, state.db, {str(r.get("hash", "")).lower() for r, _ in mine})
    mine_asked, stopped = {h.lower() for h in asked}, {}
    for raw, verdict in mine:
        name, digest = str(raw.get("name", "")), str(raw.get("hash", "")).lower()
        tracked = digest in hashes
        progress = min(1.0, max(0.0, float(raw.get("progress", 0))))
        status = str(raw.get("state", ""))
        files: list[dict[str, Any]] = []
        if progress >= 1 or status.endswith("UP"):
            # Resolve the finished download to library files by path, not by name, so a tracked
            # download becomes playable even when its file names don't spell out the title.
            rel = download_path(raw, state.settings.qbit_save_path)
            known = {m["media"]["id"]: m for m in local}
            # Day 29: a pack cut down to some episodes (``parked``) holds only its finished files; with no file list
            # (qBittorrent didn't answer), all of them, as before
            fetched = await _finished_in(state, raw, state.settings.qbit_save_path) if parked(raw) else set()
            rows, removed = await asyncio.to_thread(_available_files, state, rel, username, digest, torrents)
            if removed is not None:
                local = [m for m in local if m["media"]["id"] != removed]
                continue  # neither a playable row nor an unindexed download waiting to finish
            ours = [row for row in rows if (pick := titlepick.of(row)) is None
                    or (pick.title_id, pick.kind) == (target.imdb_id, target.kind)]
            if rows and not ours:
                continue  # all of it is another title ("Wrong title?")
            for row in ours:
                if is_deleting({"root_index": 0, "rel_path": row["rel_path"]}, deleting):
                    continue
                if fetched and row["rel_path"] not in fetched:
                    continue
                if row["id"] in hidden:  # round 2 of #1053: the same decision as ``owned_copies``, never both
                    continue
                if row["id"] not in known:
                    parsed = row_match(row, target) or (verdict if isinstance(verdict, Match) else None)
                    known[row["id"]] = {
                        "media": _item(row).model_dump(),
                        "season": parsed.seasons[0] if parsed and parsed.seasons else None,
                        "episodes": parsed.episodes if parsed and len(parsed.seasons) <= 1 else [],
                        **_played(row),
                        "root_index": 0,
                    }
                    local.append(known[row["id"]])
                files.append(known[row["id"]])
            phase, label = ("ready", "Ready to watch") if files else ("finishing", "Adding to your library")
            needs_index = needs_index or not files
        else:
            phase, label = PHASES.get(status, ("downloading", "Downloading"))
            if phase == "preparing" and dead_start(raw):
                # Play cancels an "error" copy and starts the next one at once, instead of after PLAY_SWAP_AFTER
                # (45 s), longer than the family waited in production (12-45 s, docs/PLAY-NOW.md).
                phase, label = "error", "Nobody is sharing this copy right now"
            elif phase == "error" and diskguard.drive_full(state, raw):
                phase, label = "error", DRIVE_FULL  # not this copy's fault: Play stops instead of trying the next
        season = verdict.seasons[0] if isinstance(verdict, Match) and verdict.seasons else None
        seasons = verdict.seasons if isinstance(verdict, Match) else []
        episodes = verdict.episodes if isinstance(verdict, Match) else []
        finished = progress >= 1 or bool(files)
        lacks = False  # a pack Get & play asked one episode of that doesn't have it (``wait.dead``, below)
        pick = pack_pick(raw, audit.get(digest, []))
        # A pack cut down to one episode reads 100% once that file is done (qBittorrent counts wanted files only),
        # so Play on another episode of it is selected whatever the progress. A finished pack whose asks were all
        # sent is not asked for its file list on every poll.
        found = (await select_pack_files(state, raw, pick)
                 if pick is not None and not (finished and pack_selected(state, raw, pick)) else None)
        if finished and pick is not None:
            stands = username in pick.latest or not pick.whole
            f = (found or {}).get(pick.latest.get(username, pick.episodes[-1])) if stands else None
            if f is not None and float(f.get("progress", 0) or 0) < 1:
                # Just turned on: qBittorrent still calls the pack finished until it counts the new file.
                phase, label = "downloading", "Downloading"
            else:
                pick = None  # finished as asked: the row is the finished download, as before
        if pick is not None and (username in pick.latest or not pick.whole):
            # Get & play asked for one episode of this season pack: it stands for that episode only (the one this
            # account asked for last), and its Play streams that episode's file, never the pack's first file. A
            # pack someone wants whole stays the whole season for everyone else.
            episode = pick.latest.get(username, pick.episodes[-1])
            season, seasons, episodes = pick.season, [pick.season], [episode]
            if found is not None and found.get(episode) is None:
                phase, label, lacks = "error", "This copy doesn’t include this episode", True
            elif found is not None:
                chosen[len(downloads)] = found[episode]  # type: ignore[assignment]  # checked above
        else:
            pick = None
        if phase in {"downloading", "stalled", "queued", "paused"} and (pick is None or len(downloads) in chosen):
            playable.append((len(downloads), raw))
        if play and digest in mine_asked and status in PAUSED_STATES and phase not in {"ready", "finishing"}:
            stopped[digest] = len(downloads)  # day 38 P0: Play waits on a stopped copy of its own (below)
        eta = int(raw.get("eta", 0) or 0)
        downloads.append(
            {
                "hash": digest,
                "name": name,
                "phase": phase,
                "label": label,
                "progress": progress,
                "eta": None if eta <= 0 or eta >= 8640000 else eta,
                "dlspeed": int(raw.get("dlspeed", 0) or 0),
                "seeds": int(raw.get("num_seeds", 0) or 0),
                "size": int(raw.get("size", 0) or 0),
                "season": season,
                "seasons": seasons,
                "episodes": episodes,
                "media_ids": [m["media"]["id"] for m in files],
                "stream": None,
                "tracked": tracked,
                "added_by": owners.by_hash.get(digest),
                "wait": None if phase in {"ready", "finishing"} else wait_facts(raw),  # what Play's wait says
            }
        )
        if label == DRIVE_FULL:
            downloads[-1]["wait"]["dead"] = "disk_full"  # app.js pressPlay ends the press with these words
        if lacks:
            # Day 30, Riptide round 5 (docs/GET-AND-PLAY.md): said apart from the label, so Play doesn't count this
            # copy as one of its tries (app.js pressPlay, ``free``), as a copy nobody shares at 20 s (``no_peers``)
            downloads[-1]["wait"]["dead"] = "no_episode"
    if stopped:
        # Day 38 P0 (docs/PLAY-NOW.md "Day 38: never a dead end"): Play's wait starts its own stopped copy itself (a
        # joined copy's add only fronts it), unless the disk guard holds it, which the wait then says (``held``).
        held = await held_by_clearstream(state, set(stopped), play=True)
        stages = _play_stages(state)
        kept = {h for h in stopped if held.get(h) == "kept"}
        lately = await asyncio.to_thread(kept_lately, state, kept) if kept else set()
        for digest, index in stopped.items():
            if held.get(digest) == "disk" or diskguard.service(state).low:
                downloads[index]["wait"]["held"] = "disk"
            elif digest in kept and digest not in lately:
                # Review m-b of #574: a poll KEEP_GRACE after Back's keep is a new press's wait (Back's own poll still
                # in flight answers within AVAILABILITY_WAIT_MAX): it starts the copy and ends the keep, as the
                # press's /resume does, rather than wait on a copy held with no reason said
                wake_for_play(state, username, digest, again=True)
            elif digest not in held and not (stages.get(digest) or {}).get("released"):
                # Review B1 of #574: never from a wait Back let go of (``released``); a new press resumes itself
                wake_for_play(state, username, digest)
    # What "Play now" would play, for every unfinished download at once (each asks qBittorrent for its
    # files and piece map; one after another this added up per download).
    from app import partial

    limit = asyncio.Semaphore(4)

    async def stream_option(index: int, raw: dict[str, Any]) -> dict[str, Any] | None:
        # Day 27: Play's own wait tells the opening engine what this account's copy needs (partial.opening ``focus``);
        # a title sheet's look, or another account's download, moves nothing. Day 28: this account's race partners
        # for the press do (in the engine now: their index and opening, not the engine's guess).
        focus = play and str(raw.get("hash", "")).lower() in asked | partners
        async with limit:
            try:
                if index in chosen:
                    return await file_stream(state, raw, chosen[index], username, focus=focus)
                return await partial.stream_option(state, raw, username, film=title.kind == "movie", focus=focus)
            except QbitError:
                return None
            except Exception:  # noqa: BLE001 - one download's file (locked database, file not there yet) never
                # fails the whole answer, which Play polls every two seconds
                log.warning("could not tell whether a download can play yet", exc_info=True)
                return None

    # Day 29 P0 round 2: "1h 50min" is 110, not 1. Day 30: an implausible one ("1 min") is none: the file's own probed
    # rate then decides alone (``_film_rate``), as before its probe nothing does
    minutes = runtime_minutes(title.runtime, "movie" if title.kind == "movie" else "episode") or 0
    # #997: a listed fake is never offered (nor its file picked: ``partial`` would set the decoy's priorities)
    unfinished_hashes = {d["hash"] for d in downloads if d["phase"] not in {"ready", "finishing"}}
    listed_fakes = set(await asyncio.to_thread(fakes.listed, state.db, unfinished_hashes | asked))
    playable = [(index, raw) for index, raw in playable if downloads[index]["hash"] not in listed_fakes]
    streams = await asyncio.gather(*(stream_option(index, raw) for index, raw in playable))
    rates = await asyncio.gather(*(_film_rate(state, raw, stream) for (_, raw), stream in zip(playable, streams,
                                                                                               strict=True)))
    bitrates: dict[str, float] = {}  # by hash: what a racing copy must download faster than (app/race.py)
    for (index, raw), stream, (rate, wrong) in zip(playable, streams, rates, strict=True):
        if wrong:
            # Day 45 (docs/PICTURE.md "Dolby Vision without HDR10"): its probe shows a picture whose colours would
            # look wrong on every screen. Dead, said apart from the label as no_peers is: Play swaps to the next copy
            # at once (app.js pressPlay), and with none left says so; no Play now, so nothing streams it.
            downloads[index].update(phase="error", label=WRONG_COLOURS_LABEL)
            downloads[index]["wait"]["dead"] = "wrong_colours"
            continue
        if (title.kind == "movie" and stream and rate and downloads[index]["hash"] in unfinished_hashes
                and too_short(stream["media"]["size"] / rate, minutes)):
            # #378 part 2: its own probe says the film is far shorter than the catalog's runtime (a clip, a still
            # frame, one disc of two): dead before its first picture, so Play swaps to its next copy at once
            downloads[index].update(phase="error", label=SHORT_LABEL, stream=None)
            if downloads[index].get("wait") is not None:
                downloads[index]["wait"].update(dead="too_short", not_real=True)
            continue
        if stream and (rate or minutes):
            # Downloading slower than the film plays means pauses to buffer: say so before Play. Day 21: by the file's
            # own probed rate (``_film_rate``); the catalog's runtime only until the file is probed. The runtime made
            # a 4:30 test file of 70 MB (142 min in the catalog) always look fast enough (docs/BRAND.md "Day 20").
            bitrate = bitrates[downloads[index]["hash"]] = rate or stream["media"]["size"] / (minutes * 60)
            stream["smooth"] = int(raw.get("dlspeed", 0) or 0) >= bitrate * partial.SPEED_MARGIN
        downloads[index]["stream"] = stream
    # #997 (docs/notes/get-and-play/997-fakes.md): an unfinished copy the fake rule listed is dead the way wrong colours
    # are: no stream, so no Play and the race never picks it (``race.judge`` skips errors); Play's wait swaps to its
    # next copy at once (app.js pressPlay) and the TV reads ``fakes`` below. Finished copies are library files: kept.
    for d in downloads:
        if d["hash"] in listed_fakes and d["hash"] in unfinished_hashes:
            d.update(phase="error", label=FAKE_LABEL, stream=None)
            if d.get("wait") is not None:
                d["wait"].update(dead="fake", not_real=True)
    ahead = await asyncio.to_thread(ready_ahead(state).ahead_states)
    kept = await asyncio.to_thread(kept_hashes, state.db, {d["hash"] for d in downloads if d["added_by"] == username})
    for d in downloads:
        if d["hash"] in kept:
            d["kept"] = True  # this account's Play kept it on close: Play again treats it as its own copy again
        if d["hash"] in ahead:
            # Fetched ahead (by any account): Play claims it through /resume so it is never paused or removed
            # under the viewer. A primed one is paused with its opening on the NAS.
            d["ahead"] = True
            if ahead[d["hash"]] == "primed":
                d.update(primed=True, label="Ready to play")
    indexing = state.indexer.running
    if needs_index and not indexing:
        # A finished download isn't playable until the library sees it; scan now instead of waiting.
        indexing = state.indexer.scan_soon()
    for item in local:
        owner = owners.owner(item.pop("root_index", None), item["media"]["rel_path"])
        # member_view's rule for library files too (pentest PT-7): a member sees "you", never another account's name.
        item["added_by"] = owner if admin else "you" if owner == username else None
    if title.kind == "series":
        from app.routers.library import subtitle_fields

        indexed = {m["media"]["id"]: m for m in local}
        evidence = (await worker.availability(username, indexed, title.id, uncertain)
                    if worker and not play and not downloads_error else {})
        for item in local:
            item.update(evidence.get(item["media"]["id"], {"subtitle_ready": False}))
        for d in downloads:
            d.update(subtitle_fields([indexed[mid] for mid in d["media_ids"] if mid in indexed]))
            if d.get("primed"):
                d.update(label="Opening downloaded", subtitle_ready=False)
            elif d["phase"] == "ready" and d["subtitle_ready"] is False:
                d["label"] = "Downloaded"
    # Day 22: by info hash, before a member's answer replaces it.
    note_play_stages(state, downloads, {h.lower() for h in asked} if play else ())
    if racing:
        # Day 27: this account's races judge their copies, and the press shows as one copy (app/race.py ``rewrite``).
        # After the speed fixes' force start: a partner is never among ``asked``, so it is never force-started.
        piece_sizes: dict[str, int] = {}
        for t in torrents:
            h = str(t.get("hash", "")).lower()
            ps = int(t.get("piece_size") or 0)
            if h and ps > 0:
                piece_sizes[h] = ps
                note_piece_size(h, ps)
        race.observe(state, username, title.kind, title.id, asked, downloads, torrents, bitrates,
                     piece_sizes=piece_sizes, play=play)
    else:
        for t in torrents:
            h = str(t.get("hash", "")).lower()
            ps = int(t.get("piece_size") or 0)
            if h and ps > 0:
                note_piece_size(h, ps)
    if not admin:
        from app.routers.media import hand_media

        for d in downloads:
            member_wait(d, own=member_view(d, title, username, asked, audit.get(d["hash"], [])))
        # The files this answer offers to Play open to this member's per-id media routes (pentest PT-13): Play on a
        # title someone else is fetching streams their download without joining it.
        hand_media(state, username, (m["id"] for d in downloads if (s := d.get("stream"))
                                     for m in [s.get("media"), *(e.get("media") for e in s.get("episodes") or [])]
                                     if m))
    # P0 #167: the caller's own copies listed as fakes (the sweep may have removed them): the TV moves on at once.
    listed = sorted(listed_fakes & asked)
    return {
        "local": local,
        **({"unfinished": unfinished} if unfinished else {}),
        "downloads": downloads,
        "downloads_error": downloads_error,
        "network": await network_facts(state, downloads, admin),
        "indexing": indexing,
        "checked_at": time.time(),
        **({"fakes": listed} if listed else {}),
    }


def member_view(d: dict[str, Any], title: Title, username: str, asked: set[str], audit: list[dict[str, Any]]) -> bool:
    """A member's row of availability (round-3 security, docs/GET-AND-PLAY.md): no release name, no swarm numbers,
    no other account's name. The info hash stays only where the member knows it already (they passed it, added or
    joined it); otherwise it is the same opaque id the Downloads page uses, which Play's /resume of a paused or
    fetched-ahead download also takes (docs/DOWNLOADS.md). Returns whether the member knows it (``member_wait``)."""
    from app.routers.torrents import opaque_id

    digest = d["hash"]
    known = digest in asked or any(row["username"] == username for row in audit)
    d["name"] = member_name(title, d["season"], d["seasons"], d["episodes"])
    d["seeds"] = 0
    d["added_by"] = "you" if d["added_by"] == username else None
    if not known:
        d["hash"] = opaque_id(digest)
    # The file Play streams is named by the catalog too, never by its release path (round-5 security review). Copies:
    # a pack's episode entries share one media dict.
    stream = d.get("stream")
    if stream:
        names: dict[Any, str] = {}
        for entry in stream.get("episodes") or []:
            if entry.get("media"):
                name = member_name(title, entry["season"], [entry["season"]], [entry["episode"]])
                names.setdefault(entry["media"]["id"], name)
                entry["media"] = {**entry["media"], "title": name, "rel_path": name}
        if stream.get("media"):
            name = names.get(stream["media"]["id"], d["name"])
            stream["media"] = {**stream["media"], "title": name, "rel_path": name}
    return known


# Play's long poll (docs/PLAY-NOW.md "Day 2: hand-off"). Play asked about once a second and the NAS reuses
# qBittorrent's answers for 1 s, so the player opened ~0.55 s after the opening was on disk. An ask that names the
# answer it has (``since``, that answer's ``version``) is now held until the answer changes, or ``wait`` runs out.
HOLD_POLL = 0.25  # s between looks while held, with piece maps this fresh: partial.WAIT_POLL, a waiting reader's
_DIGEST = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


def answer_version(result: dict[str, Any]) -> str:
    """A fingerprint of what the page acts on or says in an availability answer: the library files, each download's
    phase and label, its stage and whether anyone is connected, whether its stream (or a pack episode's) can play,
    and the network verdict. What moves all the time (progress, speed, age) is left out: a held ask ends on a change
    the viewer would see as a new step, and its deadline brings the numbers up to date."""

    def stream(s: dict[str, Any] | None) -> Any:
        if not s:
            return None
        episodes = tuple((e.get("season"), e.get("episode"), bool(e.get("ready")), (e.get("media") or {}).get("id"))
                         for e in s.get("episodes") or [])
        return (s.get("media", {}).get("id"), bool(s.get("ready")), s.get("smooth"), episodes)

    def wait(w: dict[str, Any] | None) -> Any:
        return None if not w else (w.get("stage"), bool(w.get("connected")), w.get("dead"), w.get("metadata"),
                                   w.get("queue"), bool(w.get("stuck")))

    net = result.get("network") or {}
    seen = (
        tuple(sorted((m["media"]["id"], m.get("subtitle_ready"), m.get("subtitle_language"))
                     for m in result["local"])),
        tuple((d["hash"], d["phase"], d["label"], tuple(d["media_ids"]), stream(d.get("stream")), wait(d.get("wait")),
               bool(d.get("kept")), bool(d.get("ahead")), bool(d.get("primed")))
              # By hash: qBittorrent's own order of the same downloads is no change (day-2 review).
              for d in sorted(result["downloads"], key=lambda d: str(d["hash"]))),
        result.get("downloads_error"), bool(result.get("indexing")),
        (net.get("status"), net.get("reachable"), net.get("dht_nodes") == 0) if net else None,
        tuple(result.get("fakes") or ()),  # P0 #167: a held Play wait returns as soon as its copy is listed a fake
    )
    return hashlib.sha1(repr(seen).encode(), usedforsecurity=False).hexdigest()[:16]


# Held asks are capped (pentest PT-11, docs/SECURITY.md "Day 3"): one member held 150 at once, each running the whole
# answer 4 times a second while counted once by the rate limiter (~82 % of 3 cores in the sandbox). Play holds one
# ask per screen; past a cap the ask is answered at once, unheld, as an ask without ``since`` is.
ACCOUNT_HOLDS = 3  # held asks one account may have open at once (a phone and a TV need 2)
SERVER_HOLDS = 12  # all accounts together (four accounts, 3 each)
FULL_LOOK_EVERY = 1.0  # s: a held ask recomputes the whole answer at least this often (what its cheap look can't see)


def _holds(state: Any) -> dict[str, int]:
    """Open held asks per account, for this app (tests run several apps in one process)."""
    holds: dict[str, int] | None = getattr(state, "_availability_holds", None)
    if holds is None:
        holds = state._availability_holds = {}
    return holds


async def _look(state: Any, pieces: Any, coming: Collection[str], watched: Collection[str]) -> tuple[Any, ...]:
    """What a held ask checks between whole answers (PT-11): the downloaded pieces of the downloads whose opening is
    still coming (a stream turns ready only when one of them lands; the maps were just brought to HOLD_POLL old), and
    qBittorrent's state of the answer's downloads (``watched``, real hashes) plus how many it lists. No database, no
    file reads: the torrent list is qBittorrent's 1 s reused answer."""
    landed = tuple(pieces.landed(d) for d in sorted(coming))  # the shared map, as the whole answer's ``get`` reads it
    try:
        torrents = await state.qbit.torrents()
    except QbitError:
        return landed, None
    rows = tuple(sorted(
        (h, str(t.get("state", "")), float(t.get("progress", 0) or 0) >= 1, bool(t.get("has_metadata")),
         int(t.get("num_seeds") or 0) + int(t.get("num_leechs") or 0) > 0, int(t.get("priority") or 0),
         dead_start(t))
        for t in torrents if (h := str(t.get("hash", "")).lower()) in watched))
    return landed, rows, len(torrents)


async def _real_hashes(state: Any, result: dict[str, Any]) -> set[str]:
    """The info hashes behind an answer's downloads: a member's answer shows others' downloads by opaque id."""
    ids = {str(d["hash"]) for d in result["downloads"]}
    if not any(i.startswith("r") for i in ids):
        return ids
    from app.routers.torrents import opaque_id

    try:
        torrents = await state.qbit.torrents()
    except QbitError:
        return ids
    listed = {str(t.get("hash", "")).lower() for t in torrents}
    return {h for h in listed if h in ids or opaque_id(h) in ids}


async def held_availability(state: Any, answer: Callable[[], Awaitable[dict[str, Any]]], wait: float,
                            since: str, tracked: Collection[str] = (), account: str = "") -> dict[str, Any]:
    """``answer()`` at once, or, when it is still the answer the page has (``since``), held until it changes or
    ``wait`` (s) runs out. Between looks nothing is held: no database connection (each whole answer borrows its own,
    as any ask does), no lock, only a sleep on the event loop.

    Every HOLD_POLL the held ask looks cheaply (``_look``, PT-11): the piece maps of the downloads whose opening is
    still coming (and, before the first, of the page's ``tracked`` downloads, already filtered by ``own_tracked``)
    are brought to HOLD_POLL old (``Pieces.fresh``) and their downloaded pieces counted, and qBittorrent's state of
    the answer's downloads is compared. The whole answer is recomputed only when those changed, FULL_LOOK_EVERY
    after the last one (the library, the probe, fetch-ahead and the network verdict), and at ``wait``. So a stream
    that turns ready is still answered within about HOLD_POLL, and a held ask on an answer that doesn't move costs
    one whole answer a second instead of four. At most ACCOUNT_HOLDS asks per account (``account``) and SERVER_HOLDS
    in all are held; past that an ask is answered at once. The answer says ``version`` (for the next ``since``) and
    ``waited`` (s); a page that sends neither gets the answer at once, as before."""
    from app import partial

    started = time.monotonic()
    holds = _holds(state)
    holding = (wait > 0 and bool(since) and holds.get(account, 0) < ACCOUNT_HOLDS
               and sum(holds.values()) < SERVER_HOLDS)
    if not holding:
        once = await answer()
        return once | {"version": answer_version(once), "waited": round(time.monotonic() - started, 3)}
    holds[account] = holds.get(account, 0) + 1
    try:
        pieces = partial.gate_for(state).pieces
        coming: set[str] = {digest for digest in tracked if _DIGEST.match(digest)}
        # A hash qBittorrent doesn't list (yet), or one without its file details, only fails its own refresh.
        await asyncio.gather(*(pieces.fresh(digest, HOLD_POLL) for digest in coming), return_exceptions=True)
        result, whole = await answer(), time.monotonic()
        version, seen, fresh = answer_version(result), None, True
        while version == since and (left := started + wait - time.monotonic()) > 0:
            if fresh:
                coming = {d["hash"] for d in result["downloads"]
                          if d.get("stream") and not d["stream"].get("ready") and _DIGEST.match(d["hash"])}
                watched = await _real_hashes(state, result)
                seen = await _look(state, pieces, coming, watched)
            slept = time.monotonic()
            await asyncio.sleep(min(HOLD_POLL, left))
            note_held(time.monotonic() - slept)  # day 21: the access line's held_ms (the looks and answers are work)
            await asyncio.gather(*(pieces.fresh(digest, HOLD_POLL) for digest in coming), return_exceptions=True)
            # The deadline's answer is whole too, so the page's meter, speed and age are current when nothing changed.
            age, last = time.monotonic() - whole, time.monotonic() >= started + wait
            fresh = (age >= FULL_LOOK_EVERY or (last and age >= HOLD_POLL)
                     or await _look(state, pieces, coming, watched) != seen)
            if fresh:
                result, whole = await answer(), time.monotonic()
                version = answer_version(result)
    finally:
        holds[account] -= 1
        if holds[account] <= 0:
            del holds[account]
    return result | {"version": version, "waited": round(time.monotonic() - started, 3)}


# Play's queued rescue (routers/torrents.py ``front`` by opaque id) is only for a download the member is waiting on
# (pentest PT-12: any member could front any household download whose title they could name). A Play ask
# (``plan``/``wait``, docs/PLAY-NOW.md "Day 2: hand-off") notes the downloads its answer listed, by the id it showed.
PLAY_WAIT_SECONDS = 30.0  # a noted download stays "waited on" this long after the Play ask that listed it
PLAY_WAIT_IDS = 32  # ids kept per account (an answer lists a handful)


def note_play_wait(state: Any, username: str, result: dict[str, Any]) -> None:
    waits: dict[str, dict[str, float]] | None = getattr(state, "_play_waits", None)
    if waits is None:
        waits = state._play_waits = {}
    now = time.monotonic()
    mine = {i: until for i, until in waits.get(username, {}).items() if until > now}
    fresh = not mine and bool(result.get("downloads"))
    mine.update({str(d["hash"]): now + PLAY_WAIT_SECONDS for d in result.get("downloads") or []})
    waits[username] = dict(sorted(mine.items(), key=lambda kv: kv[1])[-PLAY_WAIT_IDS:])
    if fresh and getattr(ahead := getattr(state, "_ready_ahead", None), "yielding", False):
        ahead.poke()  # day 38: binge-ahead's whole episode yields to this press now, not at its next look (10 s)


def play_waiting(state: Any, username: str, download_id: str) -> bool:
    """This account's Play asked about a title within PLAY_WAIT_SECONDS, and the answer listed this download."""
    waits: dict[str, dict[str, float]] = getattr(state, "_play_waits", None) or {}
    return waits.get(username, {}).get(download_id, 0.0) > time.monotonic()


# Day 22 (docs/PLAY-NOW.md "Day 22: Get & play, measured"): the engine's stages of each Get & play, logged once from
# the availability asks of the wait, so the family's real presses say where the seconds go (file details, first
# bytes, the opening on disk) without anyone timing them. Seconds after the add answered, each accurate to one ask
# (Play asks about every 1.1 s; a held ask sees a ready opening within HOLD_POLL). The log line names no title.
PLAY_STAGES_SECONDS = 600.0  # an add whose opening never came is logged "unfinished" this long after it
PLAY_STAGES_KEPT = 64
_BOOKKEEPING = {"added", "gap_at", "gap_piece_now", "forced", "released"}  # an entry's own keys, never in its line


def _play_stages(state: Any) -> OrderedDict[str, dict[str, Any]]:
    stages: OrderedDict[str, dict[str, Any]] | None = getattr(state, "_play_stages", None)
    if stages is None:
        stages = state._play_stages = OrderedDict()
    return stages


def _log_stages(state: Any, digest: str, entry: dict[str, Any], outcome: str) -> None:
    if entry.get("forced"):
        _force(state, digest, False)  # the wait is over: back in the queue, at its front (topPrio)
    if "asked_s" not in entry:
        return  # nobody waited on it (a chooser Download, or a page that never asked): not a Get & play
    log.info("get and play stages", extra={"hash": digest, "outcome": outcome,
                                           **{k: v for k, v in entry.items() if k not in _BOOKKEEPING}})


_forcing: set[asyncio.Task[None]] = set()  # running force-start calls, kept so they aren't collected
FORCED_TAG = "cs-forced"  # qBittorrent's tag on a copy Play force-started: kept across restarts, read by sweep_forced


def _background(coro: Coroutine[Any, Any, None], tasks: set[asyncio.Task[None]], *,
                fresh: bool = False) -> asyncio.Task[None] | None:
    """Run ``coro`` in the background, kept in ``tasks`` until it ends (``drain_background`` at shutdown). ``fresh``: in
    an empty context, so no request's ``qbit.ACCOUNT`` comes along (review m1: switching force start off for A's copy
    ran as whoever's poll noticed it, and beta refused a ``beta-`` account's). Day 28: returns the task (the race's)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        coro.close()
        return None
    # Review: create_task(context=) is Python 3.11+ only (as at the namesake check above); 3.10 runs the host's tests
    task = contextvars.Context().run(loop.create_task, coro) if fresh else loop.create_task(coro)
    tasks.add(task)

    def done(finished: asyncio.Task[None]) -> None:
        tasks.discard(finished)
        if not finished.cancelled() and (exc := finished.exception()) is not None:
            log.warning("background qBittorrent call failed", extra={"error": repr(exc)[:200]})

    task.add_done_callback(done)
    return task


async def drain_background(wait: float = 2.0) -> None:
    """Shutdown (``main.lifespan``, before the gate and qBittorrent close; review m2): the first/last-piece raises and
    force-start calls in flight get up to ``wait`` s, then are cancelled."""
    loop = asyncio.get_running_loop()
    race.stop_looks()  # day 28: a race's endless look is cancelled, never waited on
    # This app's (tests run several); day 27: the race's starts, looks and removals too (app/race.py).
    pending = [t for t in (*_forcing, *_first_last_tasks, *_waking, *race._tasks) if t.get_loop() is loop]
    if not pending:
        return
    _done, left = await asyncio.wait(pending, timeout=wait)
    for task in left:
        task.cancel()
    await asyncio.gather(*left, return_exceptions=True)


def _tags(raw: dict[str, Any]) -> set[str]:
    return {t.strip() for t in str(raw.get("tags") or "").split(",") if t.strip()}


def _force(state: Any, digest: str, value: bool) -> None:
    """Day 27 (docs/GET-AND-PLAY.md "Day 27: Get & play speed", cause 4): while a Get & play waits for its opening,
    its copy is force-started (qBittorrent's per-torrent ``setForceStart``), so it neither waits for one of the 3
    download slots nor, at the front of the queue, takes one from a family download (the private swarm: with topPrio
    one of 3 active downloads was queued; forced, none). Switched off when the wait ends. Best effort, in the
    background: no answer waits on it. Switching it off runs as no account (``_background`` ``fresh``)."""
    if forcing(state):
        task = _background(force_now(state, digest, value), _forcing, fresh=not value)
        if task is not None:
            task.set_name(f"force:{digest}")  # day 28 round 3: the race's ``_shelve`` waits on its own copy's only


def forcing(state: Any) -> bool:
    """Does Play force-start its copies here (``_force``, and day 27b's add, ``torrents.add_result``'s ``forced``)?
    Not on beta (``CLEARSTREAM_QBIT_AUTOMATION`` off: Clearstream changes nothing in qBittorrent on its own), nor with
    a client that has no force start (the opening engine's router)."""
    if getattr(getattr(state, "settings", None), "qbit_automation", True) is False:
        return False
    return getattr(state.qbit, "force_start", None) is not None


async def force_now(state: Any, digest: str, value: bool) -> None:
    """Force start on or off, reading ``torrents/info`` first. qBittorrent 5.1.0's ``setForceStart`` starts a stopped
    torrent either way (the Jetson's test instance, 2026-11-27), so a stopped copy (one stopped as not in its pack, one
    someone stopped, a copy kept paused before day 29) is never touched (review M1: at 600 s the switch-off resumed a
    kept copy). On: tagged FORCED_TAG, so ``sweep_forced`` finds it after a restart (M3). Off: only a
    copy still forced, and the tag goes."""
    try:
        raw = next((t for t in await state.qbit.torrents() if str(t.get("hash", "")).lower() == digest), None)
        if raw is None:
            return
        stopped = str(raw.get("state", "")).startswith(("stopped", "paused"))
        if value:
            if stopped or raw.get("force_start") or float(raw.get("progress", 0) or 0) >= 1:
                return
            await state.qbit.add_tags([digest], FORCED_TAG)
            await state.qbit.force_start([digest], True)
            entry = _play_stages(state).get(digest)
            if entry is not None and entry.get("released"):
                # Review: Back (/keep, cancel) landed between the read and the calls: the force is undone. Day 29: not
                # paused again (a kept copy goes on downloading; a cancelled one is gone)
                await state.qbit.force_start([digest], False)
                await state.qbit.remove_tags([digest], FORCED_TAG)
            return
        if raw.get("force_start") and not stopped and FORCED_TAG in _tags(raw):  # review: never one forced by hand
            await state.qbit.force_start([digest], False)
        if FORCED_TAG in _tags(raw):
            await state.qbit.remove_tags([digest], FORCED_TAG)
    except QbitError as exc:
        log.warning("could not switch force start for Play's copy", extra={"hash": digest, "value": value,
                                                                            "reason": str(exc)[:200]})


def play_released(state: Any, info_hash: str, *, back: bool = True) -> None:
    """Play kept (``/keep``) or cancelled its copy: its wait no longer holds force start on (M1). Day 29: a kept copy
    goes on downloading, so the next ``sweep_forced`` switches its force start off and it waits in the queue as any
    download (it was paused, and so no longer forced). ``back``: by Back (keep,
    cancel), so a force-on still in flight undoes itself (``force_now``); not the sweep's, whose copy goes on."""
    entry = _play_stages(state).get(info_hash.lower())
    if entry is not None:
        entry["forced"] = False
        entry["released"] = entry.get("released") or back
    if back:  # #399: let go by Back or the race: never re-forced, still resumed in the queue (a pause calls released)
        diskguard.service(state).let_go(info_hash)


def play_resumed(state: Any, info_hash: str) -> None:
    """Day 27 P0: a copy kept by Back was resumed (Play pressed again, by its adder or by a member who joined it): its
    next force-on is the new wait's, so Back's earlier release no longer makes it pause the copy (``force_now``)."""
    entry = _play_stages(state).get(info_hash.lower())
    if entry is not None:
        entry["released"] = False


async def sweep_forced(state: Any) -> list[str]:
    """Review M3: switch force start off for every FORCED_TAG copy whose Play wait is over or unknown here (a server
    restart forgets the waits; qBittorrent keeps ``forcedDL``), at start-up and in ``keep_sweeper``'s loop. Returns the
    hashes released."""
    torrents = await state.qbit.torrents()
    now = time.monotonic()  # review: the waits read after qBittorrent's answer, so a copy tagged meanwhile is live
    live = {h for h, e in _play_stages(state).items() if e.get("forced") and now - e["added"] <= PLAY_STAGES_SECONDS}
    released = []
    for raw in torrents:
        digest = str(raw.get("hash", "")).lower()
        if FORCED_TAG in _tags(raw) and digest not in live:
            play_released(state, digest, back=False)
            await force_now(state, digest, False)
            released.append(digest)
    return released


SIZE_BUCKETS_GB = (1, 4, 8, 16)  # a download's size on its stage line, in buckets: never the exact size (no titles)


def _size_bucket(size: int) -> str | None:
    if size <= 0:
        return None
    gb = size / 1e9
    for low, high in zip((0, *SIZE_BUCKETS_GB), SIZE_BUCKETS_GB, strict=False):
        if gb < high:
            return f"<{high}" if low == 0 else f"{low}-{high}"
    return f"{SIZE_BUCKETS_GB[-1]}+"


def _note_shape(d: dict[str, Any], entry: dict[str, Any]) -> None:
    """Riptide 25 follow-up (docs/GET-AND-PLAY.md "Piece size on the stage line"): the download's piece size in
    MiB (``piece_mib``, as qBittorrent or the file reported it to ``releases.note_piece_size``) and its size bucket in
    GB (``size_gb``: "<1", "1-4", "4-8", "8-16", "16+"), so the speed of real presses can be read per piece size."""
    if "piece_mib" not in entry and (piece := learned_piece_bytes(d["hash"])):
        entry["piece_mib"] = round(piece / (1024 * 1024), 2)
    if "size_gb" not in entry and (bucket := _size_bucket(int(d.get("size", 0) or 0))):
        entry["size_gb"] = bucket


def _note_opening(state: Any, d: dict[str, Any], entry: dict[str, Any], at: float) -> None:
    """Day 26 (docs/PLAY-NOW.md "Day 26: what Get & play waits for"): which part of the opening came last. ``index_s``
    and ``head_s``: the first ask that saw the file's index (an MP4's moov, an MKV's Tags) and its first ``need_bytes``
    on disk; ``got_bytes``: what the download had; ``gap_s``: the longest one piece (``gap_piece``, from the file's
    first piece) stayed the first missing piece of the opening, as a slow peer holds one."""
    from app import partial

    seen = partial.last_opening(state, d["hash"]) if d.get("stream") else None
    entry["got_bytes"] = int(d["progress"] * d.get("size", 0))
    _note_shape(d, entry)
    if seen is None:
        return
    if seen["index"]:
        entry.setdefault("index_s", at)
    if seen["head"] >= seen["need"]:
        entry.setdefault("head_s", at)
    entry["head_bytes"] = seen["head"]
    if seen.get("why"):
        # Riptide 25 (docs/GET-AND-PLAY.md "Verified head by bitrate"): what sized the opening ("rule" or "cache") and
        # the verified head's measured rate, MB/s
        entry["need_why"] = seen["why"]
        entry["verified_mbps"] = None if seen.get("verified") is None else round(seen["verified"] / 1e6, 2)
    if seen["gap"] != entry.get("gap_piece_now"):
        entry["gap_piece_now"], entry["gap_at"] = seen["gap"], at
    if seen["gap"] is not None and at - entry["gap_at"] >= entry.get("gap_s", 0.0):
        entry["gap_s"], entry["gap_piece"] = round(at - entry["gap_at"], 1), seen["gap"]


def note_play_add(state: Any, info_hash: str, *, forced: bool = False) -> None:
    """Get & play added a new download (``/from-result``, not a join): its stages are timed from now. ``forced``: added
    force-started and tagged (day 27b, Play's own add): its first ask doesn't force it again, its wait's end releases
    it as before."""
    stages = _play_stages(state)
    if (earlier := stages.pop(info_hash.lower(), None)) is not None:
        # Day 26: Play gave this copy up at 45 s and a later press added it again (production, 11-27 01:47 and
        # 01:55); the earlier press keeps its line instead of being overwritten.
        _log_stages(state, info_hash.lower(), earlier | {"forced": False}, "unfinished")
    # Day 27: a copy still force-started for the earlier press stays so for this one, which switches it off.
    stages[info_hash.lower()] = {"added": time.monotonic(),
                                 **({"forced": True} if forced or (earlier and earlier.get("forced")) else {})}
    while len(stages) > PLAY_STAGES_KEPT:
        digest, entry = stages.popitem(last=False)
        _log_stages(state, digest, entry, "unfinished")


def note_add_steps(state: Any, info_hash: str, steps: dict[str, float]) -> None:
    """Day 30, Riptide round 5: the seconds of each step of the ``/from-result`` that added this copy (routers/torrents
    ``AddSteps``) go on its stages line too (``add_steps``), so a slow add is read beside its press."""
    if (entry := _play_stages(state).get(info_hash.lower())) is not None:
        entry["add_steps"] = dict(steps)


PLAY_CANDIDATES = 5  # copies of the press's lookup its stages line lists


def note_play_candidates(state: Any, username: str, info_hash: str, body: dict[str, Any]) -> None:
    """``_note_play_candidates``; review (day 29): it runs inside the add, before its priority and audit row, so nothing
    it meets turns a press whose torrent was added into a 500."""
    try:
        _note_play_candidates(state, username, info_hash, body)
    except Exception:  # noqa: BLE001 - a log line never fails the press
        log.debug("play candidates not read", exc_info=True)


def _note_play_candidates(state: Any, username: str, info_hash: str, body: dict[str, Any]) -> None:
    """Day 29 (docs/GET-AND-PLAY.md "Day 29: the lighter healthy copy"): Get & play's add (``note_play_add`` first)
    puts the top PLAY_CANDIDATES copies of the play order on its stages line: hash prefix, tier, GB and seeders, and
    the chosen copy's place (``chosen_rank``), and (day 29 P0) why the Recommended copy leads (``lead_why``,
    ``lead_slow``); none when no lookup offered it. No names. Only this account's own
    lookup offering that copy is read (PT-88b), as the race's ``_lookup``; the line is the server log's alone."""
    from app.releases import info_hash as hash_of
    from app.routers.entertainment import play_order

    entry = _play_stages(state).get(info_hash.lower())
    finder = getattr(state, "releases", None)
    if entry is None or finder is None:
        return
    # Review: the running lookup first, then the cached ones newest first (a press during a top-up read the old one).
    searches = [*getattr(finder, "_cache", {}).items(), *getattr(finder, "_inflight", {}).items()]
    for key, search in reversed(searches):
        if key[0] != username:
            continue
        try:
            found = search.snapshot()
            order = play_order(found)
        except Exception:  # noqa: BLE001 - a log line never fails the press
            log.debug("play candidates not read", exc_info=True)
            return
        # By its link too, as the race's ``_lookup``: a season pack is the same release in every episode's lookup.
        at = next((i for i, r in enumerate(order) if r.get("title") == body.get("title")
                   and r.get("provider") == body.get("provider")
                   and (r.get("torrent_url") or None) == (body.get("torrent_url") or None)
                   and (body.get("torrent_url") or r.get("magnet_url") == body.get("magnet_url"))), None)
        if at is None:
            continue
        entry["candidates"] = [{"h": (hash_of(r.get("magnet_url")) or "")[:8], "tier": r.get("tier"),
                                "gb": round((r.get("size_bytes") or 0) / 2**30, 2), "seeders": r.get("seeders")}
                               for r in order[:PLAY_CANDIDATES]]
        entry["chosen_rank"] = at
        # Day 29 P0: why the Recommended copy leads (``releases._lead``): "tier", or the swap's gains ("healthier",
        # "lighter", "direct"), and what made the tier lead slow ("weak", "heavy", "converted"), when it was. Day 30:
        # its Mbit/s (``lead_mbps``), and ``runtime_ignored`` when the catalog's runtime was implausible.
        rec = next((c for c in found.get("choices") or [] if c.get("recommended")), {})
        entry.update({k: rec[v] for k, v in (("lead_why", "why"), ("lead_slow", "slow"), ("lead_mbps", "mbps"),
                                              ("runtime_ignored", "runtime_ignored")) if v in rec})
        return


def _stamp_ready(entry: dict[str, Any], at: float) -> None:
    """Riptide 25: the server's ready moment on the stages line. ``ready_s``: seconds from the add to the first answer
    that offered Play; it happened after ``prev_ask_s`` (the ask before, when there was one), so the press's own
    diagnostic (press -> ready -> picture) can be read against the server's side. ``ready_wall``: the same moment on
    the server's clock, to the tenth of a second, to line up with the page's diagnostic line."""
    if "asked_s" in entry and entry["asked_s"] != at:
        entry["prev_ask_s"] = entry["asked_s"]
    entry["asked_s"] = entry["ready_s"] = at
    entry["ready_wall"] = round(time.time(), 1)


def note_race_won(state: Any, handle: str, winner: str) -> None:
    """Day 30 (docs/GET-AND-PLAY.md "Day 30: Riptide round 4"): the race decided for a partner of the press's copy
    (``handle``): the press is ready, on ``winner``'s opening. Its stages line is logged "ready" now, with ``won_by``
    (the partner's 8-hex hash prefix), and the times its own copy reached. Before, nothing logged it until
    PLAY_STAGES_SECONDS had passed, as "unfinished": about one ready press in ten counted as not ready.

    Day 30, Riptide round 5 (the desk's round-4 review): it runs inside the race's ``observe``, so inside a Play ask:
    a log line never fails the press (as ``note_play_candidates``)."""
    try:
        entry = _play_stages(state).pop(handle.lower(), None)
        if entry is None:
            return
        _stamp_ready(entry, round(time.monotonic() - entry["added"], 1))
        entry["won_by"] = winner.lower()[:8]
        _log_stages(state, handle.lower(), entry, "ready")
    except Exception:  # noqa: BLE001 - a log line never fails the press
        log.debug("race win not logged", exc_info=True)


def note_play_stages(state: Any, downloads: list[dict[str, Any]], asked: Collection[str] = ()) -> None:
    """Record what an availability answer shows of the downloads ``note_play_add`` times; log each once, when its
    opening is ready (or it finished first, or turned dead), or as "unfinished" after PLAY_STAGES_SECONDS. ``asked``:
    the downloads the asking page tracks itself (its Play's own adds and joins): those are force-started (``_force``).
    """
    stages = _play_stages(state)
    if not stages:
        return
    now = time.monotonic()
    for digest in [h for h, e in stages.items() if now - e["added"] > PLAY_STAGES_SECONDS]:
        _log_stages(state, digest, stages.pop(digest), "unfinished")
    for d in downloads:
        entry = stages.get(d["hash"])
        if entry is None:
            continue
        if "asked_s" in entry:
            entry["prev_ask_s"] = entry["asked_s"]
        at = entry["asked_s"] = round(now - entry["added"], 1)
        if d["hash"] in asked and not entry.get("forced") and d["phase"] not in {"ready", "finishing", "error"} \
                and not (entry.get("released") and d["phase"] == "paused"):
            # Review B1 of #574: a stopped copy Back let go of stays let go for a poll still in flight; a new press on
            # it sends /resume first (``play_resumed``), so its own polls get here
            entry["forced"] = True
            # Day 29: a wait asking is a new wait (``play_resumed``'s rule): Play again on a copy Back kept downloading
            # sends no /resume, and the old release would undo this force at once (``force_now``)
            entry["released"] = False
            _force(state, d["hash"], True)
        stream = d.get("stream") or {}
        if d["phase"] == "queued":
            entry["queued_s"] = at  # the last ask that saw it waiting for a download slot
        if d["phase"] not in {"preparing", "queued", "error"}:
            entry.setdefault("details_s", at)  # qBittorrent has the file list: past "Getting file details"
        if d["progress"] > 0 or stream.get("fraction"):
            entry.setdefault("bytes_s", at)
        if stream.get("need_bytes"):
            entry["need_bytes"] = stream["need_bytes"]
        _note_opening(state, d, entry, at)
        entry["speed"] = d["dlspeed"]  # the last ask's: an "unfinished" line (a copy Play gave up) has it too
        outcome = ("ready" if stream.get("ready") else "finished" if d["phase"] in {"ready", "finishing"}
                   else "dead" if d["phase"] == "error" else None)
        if outcome == "ready":
            _stamp_ready(entry, at)
        if outcome:
            _log_stages(state, d["hash"], stages.pop(d["hash"]), outcome)



# ----- healthy copies first (a bad copy no longer wins Play: bugfinder #156 PR 1a; docs/LIBRARY-HEALTH.md
# "Healthy copies first")
#
# Three copies of one episode, and Play kept opening the 4K one whose check found it bad. A copy whose current check
# (``media_health`` 'bad' or 'unreadable', the file unchanged) found it bad comes after the title's healthy copies on
# every screen, because the server orders them: the title page (``local_matches``, the web's ``localFor``), the TV's
# list (``/api/library``: the bad copy leaves it while a healthy one is here), the next episode and Continue watching
# (``healthier_copies``). Nothing is removed or written: a check that comes out ok again restores the normal order. A
# bad copy alone still plays. A play already running keeps its copy; only the next Play picks again.
#
# The person's place comes along (``carried_point``, ``carry_place``) when the healthy copy has none of its own, by
# the lengths: about 4.1-4.3 % apart is a PAL speed-up (the place is scaled); up to 10 % apart, the same second a few
# seconds early; further apart is another cut, and the healthy copy starts at its own place (or the start). A copy is
# the same title when ``same_title`` says so: the same catalog id on both, or with an id missing on either side the
# same name AND the same year (a year missing on one side: not the same, so a remake never shares), plus the same
# episodes and edition words (Extended never shares). A copy is never chosen by itself over one in another sound
# language (``may_swap``): both names must say the same language, or neither says one; otherwise the bad copy keeps
# its place; "Switch copy" (PR 1b) offers that one in plain words.
#
# Lives here, not in a module of its own (scripts/ci/testmap.py, tests/test_ci_antirot.py). Its key stands on
# ``library.file_identity`` and ``file_episodes`` only, which the live tree has too.

TITLE_ID = re.compile(r"(?i)\btt\d{7,9}\b")
_SOUND_AFTER = re.compile(r"(?i)\bs\d{1,2}[ ._-]*ep?\d{1,3}(?:[ ._-]*e?\d{1,3})*\b|\b\d{1,2}x\d{2,3}\b"
                          r"|\b(?:19|20)\d{2}\b")  # the name ends here: language words after it are the sound's


@dataclass(frozen=True)
class CopyOf:
    """Which film or episode a library video is, from its name (and on trees with title picks, the picked title)."""

    kind: str  # "movie" or "series"
    name: str  # normalized
    year: str  # "" unknown
    catalog: str  # catalog id ("tt…"), "" unknown
    season: int | None
    episodes: tuple[int, ...]
    editions: frozenset[str]
    sound: tuple[str, ...]  # sound languages the name says (sorted, "multi" for several), () unknown


def copy_of(row: Any) -> CopyOf | None:
    """``row``: a media row or dict with at least rel_path (id, root_index for picks). None when the name doesn't
    say enough to be sure (no name, or an episode without its numbers)."""
    from app.routers.library import _split_year, file_identity

    keys = row.keys()
    rel_path = str(row["rel_path"])
    probe = {k: row[k] for k in ("id", "root_index") if k in keys}
    kind, name, year = file_identity({**probe, "rel_path": rel_path, "kind": "video"})
    if kind not in ("movie", "series"):
        return None
    catalog = ""
    if "/" in name:  # a picked title: "Title/<id>" ("/none…": an administrator said it is no catalog title)
        name, picked = name.rsplit("/", 1)
        catalog = "" if picked.startswith("none") else picked.lower()
        if not catalog:
            return None
    if not catalog and (found := TITLE_ID.search(rel_path)):
        catalog = found.group(0).lower()
    if kind == "series" and not year:  # "Show (2019)/Season 1/Show.S01E01…": the show's folder says the year
        for part in reversed(PurePosixPath(rel_path).parts[:-1]):
            folder, found_year = _split_year(re.sub(r"[._]+", " ", part))
            if found_year and normalize(folder) == normalize(name):
                year = found_year
                break
    name = normalize(name)
    if not name:
        return None
    season, episodes = (None, set()) if kind == "movie" else file_episodes(rel_path)
    if kind == "series" and (season is None or not episodes):
        return None
    stem = PurePosixPath(rel_path).stem
    tail = stem[marks[-1].end():] if (marks := list(_SOUND_AFTER.finditer(stem))) else ""
    quality = parse_quality(normalize(tail).split(), None, tail) if tail else None
    sound = tuple(sorted({*(quality.languages if quality else ()), *(("multi",) if quality and
                                                                      quality.multi_audio else ())}))
    return CopyOf(kind, name, year, catalog, season, tuple(sorted(episodes)), edition_words(rel_path), sound)


def same_title(a: CopyOf | None, b: CopyOf | None) -> bool:
    """Two copies of one film or episode: the same catalog id on both; different ids never; an id missing on either
    side needs the same name and the same year, and a year missing on one side is not the same."""
    if a is None or b is None or (a.kind, a.season, a.episodes, a.editions) != (b.kind, b.season, b.episodes,
                                                                               b.editions):
        return False
    if a.catalog and b.catalog:
        return a.catalog == b.catalog
    return a.name == b.name and bool(a.year) and a.year == b.year


def may_swap(bad: CopyOf, healthy: CopyOf) -> bool:
    """A bad copy may give way to this healthy copy by itself: the same sound language on both (unknown only to
    unknown)."""
    return bad.sound == healthy.sound


def _media_of(m: Any) -> Any:
    """The media row of an item (``{"media": {...}, "root_index": …}``) with its root, or the row itself."""
    if not isinstance(m, dict) or "media" not in m:
        return m
    return {**m["media"], **({"root_index": m["root_index"]} if m.get("root_index") is not None else {})}


def behind(rows: list[Any], bad: Collection[int]) -> set[int]:
    """Of these library videos (media rows, or ``{"media": {...}}`` items), the bad ones with a healthy copy of the same
    title here that may take their place (``same_title``, ``may_swap``)."""
    if not bad:
        return set()
    seen = [(int(_media_of(r)["id"]), copy_of(_media_of(r))) for r in rows]
    well = [(i, c) for i, c in seen if i not in bad and c is not None]
    return {i for i, c in seen if i in bad and c is not None
            and any(same_title(c, w) and may_swap(c, w) for _j, w in well)}


PAL_SPEEDUP = (0.040, 0.045)  # 25 / 23.976 fps: a PAL copy runs about 4.1-4.3 % shorter
CARRY_SPREAD = 0.10  # lengths further apart than this are another cut: no place carried
CARRY_EARLY = 5.0  # seconds: an unscaled carried place starts this much early, so nothing is missed


def carry_place(position: float, source: float | None, target: float | None) -> float | None:
    """``position`` in a copy ``source`` seconds long, in a copy ``target`` seconds long: scaled for a PAL speed-up,
    the same second a few seconds early up to CARRY_SPREAD apart (or when a length isn't known), None further apart."""
    if position <= 0:
        return 0.0
    if source and target and source > 0 and target > 0:
        spread = max(source, target) / min(source, target) - 1
        if spread > CARRY_SPREAD:
            return None
        if PAL_SPEEDUP[0] <= spread <= PAL_SPEEDUP[1]:
            return round(min(position * target / source, target), 3)
    return max(0.0, position - CARRY_EARLY)


def bad_copies(conn: sqlite3.Connection, ids: Collection[int], username: str | None = None) -> set[int]:
    """Of these library files, those whose current check found them bad or unreadable, an administrator marked not to
    use (``unused_copies``), or ``username`` switched away from (``passed_copies``). Read BAD_CHUNK ids at a time
    (three binds each: SQLite's variable limit). Never fails a read."""
    wanted = sorted({int(i) for i in ids})
    found: set[int] = set()
    try:
        for at in range(0, len(wanted), BAD_CHUNK):
            part = wanted[at:at + BAD_CHUNK]
            marks = ",".join("?" * len(part))
            found.update(int(r[0]) for r in conn.execute(
                f"SELECT m.id FROM media m JOIN media_health h ON h.media_id = m.id AND {health._CURRENT} "  # noqa: S608
                f"WHERE m.id IN ({marks}) AND h.status IN ('bad', 'unreadable') "
                f"UNION SELECT m.id FROM media m JOIN unused_copies u ON {_UNUSED} WHERE m.id IN ({marks}) "
                f"UNION SELECT m.id FROM media m JOIN user_tracks t ON {_PASSED} WHERE t.username = ? "
                f"AND m.id IN ({marks})", [*part, *part, username or "", *part]))
    except sqlite3.Error as exc:
        log.warning("healthy copies first: checks unreadable", extra={"error": repr(exc)[:200]})
        return set()
    return found


BAD_CHUNK = 300  # bad_copies binds 3 per id + 1: under the 999 of an old SQLite build


def copy_length(conn: sqlite3.Connection, media_id: int) -> float | None:
    """A file's length: its check's, else the longest a player reported with any account's save; None unknown."""
    row = conn.execute("SELECT json_extract(h.result, '$.duration') FROM media m JOIN media_health h "  # noqa: S608
                       f"ON h.media_id = m.id AND {health._CURRENT} WHERE m.id=?", (media_id,)).fetchone()
    if row and row[0]:
        return float(row[0])
    row = conn.execute("SELECT MAX(duration) FROM user_playback WHERE media_id=? AND duration > 0",
                       (media_id,)).fetchone()
    return float(row[0]) if row and row[0] else None


def _bad_ones(conn: sqlite3.Connection, username: str | None = None) -> list[tuple[int, CopyOf | None]]:
    """Every library video ``bad_copies`` would name (a few in a library), with which title it is."""
    return [(int(r["id"]), copy_of(r)) for r in conn.execute(
        f"SELECT m.id, m.rel_path, m.root_index FROM media m JOIN media_health h ON h.media_id = m.id AND "  # noqa: S608
        f"{health._CURRENT} WHERE m.kind = 'video' AND h.status IN ('bad', 'unreadable') "
        f"UNION SELECT m.id, m.rel_path, m.root_index FROM media m JOIN unused_copies u ON {_UNUSED} "
        "WHERE m.kind = 'video' "
        f"UNION SELECT m.id, m.rel_path, m.root_index FROM media m JOIN user_tracks t ON {_PASSED} "
        "WHERE m.kind = 'video' AND t.username = ?", (username or "",))]


# Switch copy remembers (docs/LIBRARY-HEALTH.md "Switch copy", a copy that plays wrong kept coming back): a check can
# come out ok on a copy that still plays wrong (Dolby Vision without an HDR10 base: wrong colours). Whoever switches
# away from it passes it over from then on (``user_tracks.copy_passed``, theirs only, that file only; "Use again" on
# the title page or in the player clears it), and an administrator can mark it not to use for the household
# (``unused_copies``, while the file is unchanged). Both count as a bad copy above, so every screen this section orders
# passes it over while a healthy copy of it is here; a lone one still plays.
_UNUSED = "u.media_id = m.id AND u.rel_path = m.rel_path AND u.size = m.size AND u.mtime = m.mtime"
# set only with copy_kept NULL (playback.keep_copy); a file replaced at the same path since (the indexer keeps the row,
# a newer mtime) is not the copy passed over
_PASSED = "t.media_id = m.id AND t.copy_passed IS NOT NULL AND t.copy_passed >= m.mtime"


def mark_unused(db: Any, media_id: int) -> bool | None:
    """Stop the household using this library video. None when no such file, False when it isn't a video. Blocking."""
    with db.connect() as conn:
        row = conn.execute("SELECT rel_path, size, mtime, kind FROM media WHERE id=?", (media_id,)).fetchone()
        if row is None or row[3] != "video":
            return None if row is None else False
        conn.execute("INSERT INTO unused_copies(media_id, rel_path, size, mtime, at) VALUES (?,?,?,?,?) "
                     "ON CONFLICT(media_id) DO UPDATE SET rel_path=excluded.rel_path, size=excluded.size, "
                     "mtime=excluded.mtime, at=excluded.at", (media_id, row[0], row[1], row[2], time.time()))
    return True


def unmark_unused(db: Any, media_id: int) -> bool:
    """"Use again" for the household. True when there was a mark. Blocking."""
    with db.connect() as conn:
        return conn.execute("DELETE FROM unused_copies WHERE media_id=?", (media_id,)).rowcount > 0


def unused_copies(conn: sqlite3.Connection, ids: Collection[int]) -> set[int]:
    """Of these library files, those an administrator marked not to use (the file unchanged)."""
    wanted = sorted({int(i) for i in ids})
    if not wanted:
        return set()
    marks = ",".join("?" * len(wanted))
    return {int(r[0]) for r in conn.execute(
        f"SELECT m.id FROM media m JOIN unused_copies u ON {_UNUSED} WHERE m.id IN ({marks})", wanted)}  # noqa: S608


def passed_copies(conn: sqlite3.Connection, ids: Collection[int], username: str) -> set[int]:
    """Of these library files, those this account switched away from (the file unchanged since): its "Use again"."""
    wanted = sorted({int(i) for i in ids})
    if not wanted:
        return set()
    marks = ",".join("?" * len(wanted))
    return {int(r[0]) for r in conn.execute(
        f"SELECT m.id FROM media m JOIN user_tracks t ON {_PASSED} WHERE t.username = ? "  # noqa: S608
        f"AND m.id IN ({marks})", [username, *wanted])}


def carried_point(conn: sqlite3.Connection, username: str, media_id: int) -> tuple[float, float, float] | None:
    """For a healthy copy this account has no place in: its newest place in a bad copy of the same title that may give
    way to it (``same_title``, ``may_swap``), carried (``carry_place``), as (position, duration, updated_at). None
    otherwise; never fails a resume."""
    try:
        bad = _bad_ones(conn, username)
        if not bad:
            return None  # the common case: one cheap read
        row = conn.execute("SELECT id, rel_path, root_index, kind FROM media WHERE id=?", (media_id,)).fetchone()
        if row is None or row["kind"] != "video" or media_id in {i for i, _c in bad} or (mine := copy_of(row)) is None:
            return None
        others = [i for i, c in bad if c is not None and same_title(c, mine) and may_swap(c, mine)]
        if not others:
            return None
        marks = ",".join("?" * len(others))
        point = conn.execute(f"SELECT position, duration, updated_at FROM user_playback WHERE username=? "  # noqa: S608
                             f"AND media_id IN ({marks}) AND hidden=0 ORDER BY updated_at DESC LIMIT 1",
                             (username, *others)).fetchone()
        if point is None:
            return None
        length = copy_length(conn, media_id)
        at = carry_place(float(point[0]), float(point[1]), length)
        return None if at is None else (at, length or float(point[1]), float(point[2]))
    except sqlite3.Error as exc:
        log.warning("healthy copies first: no carried place", extra={"error": repr(exc)[:200]})
        return None


def _title_rows(conn: sqlite3.Connection, here: Any, mine: CopyOf) -> list[Any]:
    """The library videos that may be copies of ``here``: those whose path has every word of its name, or its
    catalog id (and, where title picks exist, the files picked as that title). Never the whole library; a copy whose
    path spells the name otherwise is missed, and a missed copy only keeps the order as it was."""
    words = sorted(set(mine.name.split()), key=len, reverse=True)[:6]
    where, args = [" AND ".join(["rel_path LIKE ?"] * len(words))], [f"%{w}%" for w in words]
    if mine.catalog:
        where.append("rel_path LIKE ?")
        args.append(f"%{mine.catalog}%")
        try:
            # Audit #1: a picked file deleted since leaves its pick (media_id NULL, ON DELETE SET NULL): skipped, was
            # int(None), a TypeError past ``except sqlite3.Error`` that failed Continue watching with a 500
            picked = [int(r[0]) for r in conn.execute("SELECT media_id FROM title_pick WHERE title_id=? "
                                                       "AND media_id IS NOT NULL", (mine.catalog,))]
        except sqlite3.Error:
            picked = []  # a tree without title picks
        if picked:
            where.append(f"id IN ({','.join('?' * len(picked))})")
            args.extend(picked)
    return conn.execute(f"SELECT * FROM media WHERE kind='video' AND id != ? AND ({' OR '.join(where)}) "  # noqa: S608
                        "ORDER BY size DESC LIMIT 200", (int(here["id"]), *args)).fetchall()


def healthier_copies(conn: sqlite3.Connection, username: str,
                     ids: Collection[int]) -> dict[int, tuple[Any, float, float]]:
    """Continue watching: for each of these files whose check found it bad, the title's healthy copy to list instead
    and the place carried to it, {id: (media row, position, length)}: the biggest healthy copy of the same title
    (``same_title``) it may give way to (``may_swap``) whose length allows a carry. Reads only the files that may be
    that title (``_title_rows``). A bad copy without one is left out (it stays listed, and plays)."""
    out: dict[int, tuple[Any, float, float]] = {}
    try:
        bad = bad_copies(conn, ids, username)
        for media_id in sorted(bad):
            here = conn.execute("SELECT * FROM media WHERE id=? AND kind='video'", (media_id,)).fetchone()
            if here is None or (mine := copy_of(here)) is None:
                continue
            healthy = [r for r in _title_rows(conn, here, mine)
                       if (c := copy_of(r)) is not None and same_title(mine, c) and may_swap(mine, c)]
            if not healthy:
                continue
            point = conn.execute("SELECT position, duration FROM user_playback WHERE username=? AND media_id=?",
                                 (username, media_id)).fetchone()
            fine = {int(r["id"]) for r in healthy} - bad_copies(conn, [r["id"] for r in healthy], username)
            for other in healthy:
                if int(other["id"]) not in fine:
                    continue
                length = copy_length(conn, int(other["id"]))
                at = carry_place(float(point[0]), float(point[1]), length) if point else 0.0
                if at is not None:
                    out[media_id] = (other, at, length or (float(point[1]) if point else 0.0))
                    break
    except sqlite3.Error as exc:
        log.warning("healthy copies first: Continue watching as it was", extra={"error": repr(exc)[:200]})
    return out


def healthy_first(items: list[dict[str, Any]], bad: Collection[int], *, drop: bool = False) -> list[dict[str, Any]]:
    """A title's library files (``{"media": {...}, position, duration, played_at, hidden, ...}``) with the copies in
    ``bad`` marked ``health_bad``; one with a healthy copy here it may give way to (``same_title``, ``may_swap``) is
    also marked ``health_behind`` and that copy, without a place of its own, takes the bad copy's place, carried
    (``carry_place``). ``drop``: a ``health_behind`` copy leaves the list (the TV plays the biggest copy listed). The
    caller sorts: ``health_behind`` after the episode, before the size."""
    if not bad or not any(int(m["media"]["id"]) in bad for m in items):
        return items
    copies = [(m, int(m["media"]["id"]) in bad, copy_of(_media_of(m))) for m in items]
    sick = [(m, c) for m, is_bad, c in copies if is_bad and c is not None]
    well = [(m, c) for m, is_bad, c in copies if not is_bad and c is not None]
    for m, is_bad, _c in copies:
        if is_bad:
            m["health_bad"] = True
    gone: set[int] = set()
    for m, c in well:
        donors = [s for s, sc in sick if same_title(sc, c) and may_swap(sc, c)]
        for s in donors:
            s["health_behind"] = True
            if drop:
                gone.add(id(s))
        newest = max(donors, key=lambda s: s.get("played_at") or 0, default=None)
        if newest is not None and newest.get("played_at") and not m.get("played_at"):
            at = carry_place(float(newest["position"] or 0), float(newest["duration"] or 0) or None,
                             float(m["duration"] or 0) or None)
            if at is not None:
                m.update(position=at, duration=m["duration"] or newest["duration"],
                         played_at=newest["played_at"], hidden=newest.get("hidden", False), carried_place=True)
    return [m for m in items if id(m) not in gone]



SHORT_SHARE = 0.90  # a complete copy this much shorter than the film's catalog runtime and its other copy: cut short


def switch_copies(conn: sqlite3.Connection, username: str, media_id: int,
                  position: float) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Switch copy (bugfinder #156 1b, docs/LIBRARY-HEALTH.md "Switch copy"): the other library copies of this file's
    title it may change to (``same_title``, ``may_swap``: never another sound language) whose check found them
    healthy, biggest first, each with ``position`` carried (``carry_place``; another cut, more than CARRY_SPREAD apart,
    has none and is left out), and what is known here: its own length, its check's sound and length issues, whether
    this account chose to keep this copy (``copy_kept``). The caller drops copies still downloading. Blocking."""
    known: dict[str, Any] = {"length": None, "no_sound": False, "truncated": False, "kept": False, "others": []}
    here = conn.execute("SELECT * FROM media WHERE id=? AND kind='video'", (media_id,)).fetchone()
    if here is None or (mine := copy_of(here)) is None:
        return [], known
    near = [(r, c) for r in _title_rows(conn, here, mine) if (c := copy_of(r)) is not None]
    rows = [r for r, c in near if same_title(mine, c)]
    # An episode whose name has no year (bugfinder #156, #177): the same show, season and episode by name alone is
    # offered too, but only while no second show of that name is here (another year or catalog id). Offered only:
    # nothing switches by itself on a name (healthier_copies and the list keep same_title).
    loose = {int(r["id"]) for r, c in near if not same_title(mine, c) and _same_show_by_name(mine, c, near)}
    rows += [r for r, _c in near if int(r["id"]) in loose]
    swappable = [r for r in rows if may_swap(mine, copy_of(r))]  # type: ignore[arg-type]
    bad = bad_copies(conn, [media_id, *(int(r["id"]) for r in rows)], username)
    length = copy_length(conn, media_id)
    issues = conn.execute("SELECT json_extract(h.result, '$.issues') FROM media m JOIN media_health h "  # noqa: S608
                          f"ON h.media_id = m.id AND {health._CURRENT} WHERE m.id=?", (media_id,)).fetchone()
    codes = {str(i.get("code")) for i in json.loads(issues[0] or "[]")} if issues and issues[0] else set()
    kept = conn.execute("SELECT copy_kept FROM user_tracks WHERE username=? AND media_id=?",
                        (username, media_id)).fetchone()
    known.update(length=length, no_sound="no_audio" in codes, truncated="truncated" in codes,
                 kept=bool(kept and kept[0]), others=[copy_length(conn, int(r["id"])) for r in rows])
    copies = []
    for row in swappable:
        if int(row["id"]) in bad:
            continue
        other = copy_length(conn, int(row["id"]))
        # another cut (carry_place's None) is no target, at the start too (carry_place answers 0 for any start)
        at = carry_place(position, length, other) if carry_place(1.0, length, other) is not None else None
        longer = at is None and bool(other and length and other > length)
        if longer and known["truncated"]:
            at = max(0.0, position - CARRY_EARLY)  # the same film run longer: this copy stops early, not another cut
        entry = {"media": dict(row), "position": at if at is not None else max(0.0, position - CARRY_EARLY),
                 "duration": other, "name_only": int(row["id"]) in loose}
        if at is not None:
            copies.append(entry)
        elif longer:
            # Audit #6: "cut short" (the caller's catalog runtime test) needs another copy over 1/SHORT_SHARE as long,
            # past CARRY_SPREAD, so such a copy was always left out here. Kept aside: offered once the caller finds
            # this copy cut short, the place a few seconds early as for a truncated file.
            known.setdefault("longer", []).append(entry)
    return copies, known


def _same_show_by_name(mine: CopyOf, other: CopyOf, near: list[tuple[Any, CopyOf]]) -> bool:
    """``other`` is this episode by its show's name alone (switch_copies' offer, never a switch by itself): both
    episodes, the same name, season, episodes and edition words, no two different years or catalog ids between
    them, and among the library's shows of that name (``near``) at most one year and one catalog id."""
    if mine.kind != "series" or (mine.name, mine.season, mine.episodes, mine.editions) != (
            other.name, other.season, other.episodes, other.editions) or other.kind != "series":
        return False
    shows = [c for _r, c in near if c.kind == "series" and c.name == mine.name] + [mine]
    years = {c.year for c in shows if c.year}
    catalogs = {c.catalog for c in shows if c.catalog}
    return len(years) <= 1 and len(catalogs) <= 1


__all__ =["ReleaseFinder", "availability", "local_matches", "torznab_queries"]


# ----- another copy (bugfinder #87, docs/ANOTHER-COPY.md)
#
# Someone asks for a sharper, smaller or better-subtitled copy of a film from its page. The two copies share one place:
#
# - ``keep_both_copies``: the title's copy key (``copy_key``) goes into the ``kept_copies`` table when the download is
#   added, before it finishes, so the caretaker's nightly duplicate pass never sets either copy aside.
# - ``shared_point``: a copy this account never played starts at its newest place in the title's other copy.
# - ``tidy_copy_points``: after a save on one copy, this account's older point on the title's other copies goes, so
#   Continue watching, Next and the Library list the title once, and finishing either copy finishes the title.
#
# Round 1 of the desk's review (M2): one key can name two cuts (Extended and the plain film, Part 1 and Part 2 of a
# year; a production pair ran 300 s apart). Copies share a place only when their names carry the same edition words
# (``edition_words``) and, where both lengths are known, they agree (``same_length``); ``tidy_copy_points`` removes a
# place only when both lengths are known and agree. Otherwise each copy keeps its own place, as before #87.
#
# No account is stored in ``kept_copies``. Off (``CLEARSTREAM_ANOTHER_COPY=false``): nothing is recorded, and the page
# offers nothing; copies already kept stay kept, since forgetting would let the caretaker set one aside.
#
# This lives here, not in a module of its own. The playback router and ``local_matches`` use it, so a new module would
# promote to the full suite and push the app's count past the cap (scripts/ci/testmap.py, tests/test_ci_antirot.py).


def copy_key(rel_path: str, kind: str) -> tuple[str, str, int | None, tuple[int, ...]] | None:
    """Which film or episode a library file is: ("movie", name, None, ()) with its year in the name, or ("series",
    show, season, episodes). None when the name doesn't say enough to be sure (a film without a year, a film only its
    folder names, an episode of no known show)."""
    from app.routers.library import identity_source, nameless

    sort, name, year, own = identity_source({"rel_path": rel_path, "kind": kind})
    if sort == "audio" or not own or nameless(sort, name, year):
        return None
    if sort == "movie":
        return ("movie", f"{normalize(name)} {year}", None, ()) if year else None
    season, episodes = file_episodes(rel_path)
    if season is None or not episodes:
        return None
    return ("series", normalize(name), season, tuple(sorted(episodes)))


def another_copy_on(state: Any) -> bool:
    return bool(getattr(state.settings, "another_copy", True))


def _copy_key_json(rel_path: str, kind: str) -> str | None:
    found = copy_key(rel_path, kind)
    return None if found is None else json.dumps(found)


def copy_key_of(conn: sqlite3.Connection, media_id: int) -> str | None:
    row = conn.execute("SELECT rel_path, kind FROM media WHERE id=?", (media_id,)).fetchone()
    return None if row is None or row[1] != "video" else _copy_key_json(row[0], row[1])


def keep_both_copies(db: Any, media_id: int) -> bool:
    """Keep both copies of ``media_id``'s title. False when the file's name doesn't say which title it is (the
    caretaker never pairs such a file either). Always kept whatever the new download's edition words (round 2): the
    caretaker's key ignores them, so another cut needs the mark too; sharing a place is what ``edition_words`` blocks
    (``kept_siblings``, ``share_place``, ``tidy_copy_points``). Blocking."""
    with db.connect() as conn:
        key = copy_key_of(conn, media_id)
        if key is None:
            return False
        conn.execute("INSERT INTO kept_copies(key, media_id, at) VALUES (?,?,?) ON CONFLICT(key) DO UPDATE "
                     "SET at=excluded.at", (key, media_id, time.time()))
    return True


# Words that make a different cut of one film under the same title and year (M2).
EDITION_WORDS = re.compile(r"\b(extended|directors?|unrated|uncut|theatrical|ultimate|final cut|special edition|"
                           r"imax|redux|(?:part|pt|vol|volume|chapter) ?[0-9ivx]+)\b")


def edition_words(name: str) -> frozenset[str]:
    """The edition words in a file or release name, so Extended never shares a place with the plain film."""
    words = re.sub(r"[^a-z0-9]+", " ", name.rsplit("/", 1)[-1].lower().replace("'", ""))
    return frozenset(" ".join(m.group(0).split()) for m in EDITION_WORDS.finditer(words))


def same_length(a: float | None, b: float | None) -> bool:
    """Two known lengths within 2% or 60 s of each other: one cut."""
    return bool(a and b and a > 0 and b > 0 and abs(a - b) <= max(60.0, 0.02 * max(a, b)))


def kept_copies(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT key FROM kept_copies")}


def kept_siblings(conn: sqlite3.Connection, media_id: int) -> list[int]:
    """The other library files of ``media_id``'s title, only when someone asked to keep two copies of it."""
    if conn.execute("SELECT 1 FROM kept_copies LIMIT 1").fetchone() is None:
        return []  # the common case: one cheap read per save
    key = copy_key_of(conn, media_id)
    if key is None or conn.execute("SELECT 1 FROM kept_copies WHERE key=?", (key,)).fetchone() is None:
        return []
    mine = edition_words(str(conn.execute("SELECT rel_path FROM media WHERE id=?", (media_id,)).fetchone()[0]))
    rows = conn.execute("SELECT id, rel_path, kind FROM media WHERE kind='video' AND id<>?", (media_id,))
    return [int(r[0]) for r in rows if _copy_key_json(r[1], r[2]) == key and edition_words(r[1]) == mine]


def shared_point(conn: sqlite3.Connection, username: str, media_id: int,
                 duration: float | None = None) -> tuple[float, float, float] | None:
    """This account's newest (position, duration, updated_at) on the title's other copies, for a copy it has no
    point in. ``duration`` is this copy's length (a save's), else the one a player reported (``copy_length``). A place
    on a copy of another length is never shared (M2). While this copy's length isn't known yet (nobody played it) the
    place is still offered as where to start; nothing is replaced or removed on it (``tidy_copy_points`` needs both
    lengths)."""
    try:
        others = kept_siblings(conn, media_id)
        if not others:
            return None
        mine = duration or copy_length(conn, media_id)
        marks = ",".join("?" * len(others))
        rows = conn.execute(f"SELECT position, duration, updated_at FROM user_playback WHERE username=? "  # noqa: S608
                            f"AND media_id IN ({marks}) AND hidden=0 ORDER BY updated_at DESC", (username, *others))
        for row in rows:
            if mine is None or same_length(mine, row[1]):
                return float(row[0]), float(row[1]), float(row[2])
    except sqlite3.Error as exc:  # never fails a resume
        log.warning("another copy: no shared place", extra={"error": repr(exc)[:200]})
    return None


def tidy_copy_points(conn: sqlite3.Connection, username: str, media_id: int) -> int:
    """After a save on ``media_id``: this account's points on the title's other copies that are no newer than it go,
    so the title has one place. Never fails the save it follows. Round 1 (M1, M2): only a point of the same length
    goes, and never a point on the Continue watching line (or finished) for a place short of it: a few seconds on the
    other copy (Start over, an old client, a resume that failed) never removes a long place."""
    from app.routers.playback import _continue_line

    try:
        others = kept_siblings(conn, media_id)
        if not others:
            return 0
        here = conn.execute("SELECT position, duration, updated_at FROM user_playback WHERE username=? AND media_id=?",
                            (username, media_id)).fetchone()
        if here is None:
            return 0
        short = float(here[0]) < _continue_line(float(here[1]))
        marks = ",".join("?" * len(others))
        gone = [int(r[0]) for r in conn.execute(
            f"SELECT media_id, position, duration, updated_at FROM user_playback WHERE username=? "  # noqa: S608
            f"AND media_id IN ({marks})", (username, *others))
            if float(r[3]) <= float(here[2]) and same_length(float(here[1]), float(r[2]))
            and not (short and float(r[1]) >= _continue_line(float(r[2])))]
        for other in gone:
            conn.execute("DELETE FROM user_playback WHERE username=? AND media_id=?", (username, other))
        return len(gone)
    except sqlite3.Error as exc:
        log.warning("another copy: the other copy's place stayed", extra={"error": repr(exc)[:200]})
        return 0


PARTWAY_DAYS = 90  # a place older than this no longer holds a copy back from the caretaker


def partway(conn: sqlite3.Connection, media_id: int) -> bool:
    """Whether any account is partway through ``media_id`` (the caretaker never sets such a copy aside): past the
    Continue watching line, short of finished, and played within ``PARTWAY_DAYS``. A few seconds' look, or a place
    left for months, doesn't hold a copy forever (desk round 1)."""
    from app.routers.playback import CONTINUE_AFTER, CONTINUE_SHARE, FINISHED_AT

    return conn.execute("SELECT 1 FROM user_playback WHERE media_id=? AND duration > 0 AND position < duration * ? "
                        "AND position >= MIN(?, duration * ?) AND updated_at >= ? LIMIT 1",
                        (media_id, FINISHED_AT, CONTINUE_AFTER, CONTINUE_SHARE,
                         time.time() - PARTWAY_DAYS * 86400)).fetchone() is not None


def share_place(items: list[dict[str, Any]], chosen: set[str]) -> None:
    """A title page's copies (``local_matches`` items) of a title kept in two copies all show the account's
    newest place in any of them, so Resume and the screen's pick agree whichever copy plays; each is marked
    ``kept_copy``."""
    by_key: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        key = _copy_key_json(str(item["media"]["rel_path"]), "video")
        if key in chosen:
            by_key.setdefault(key, []).append(item)
    for copies in by_key.values():
        if len(copies) < 2:
            continue
        for item in copies:
            item["kept_copy"] = True  # the page says which screen plays which (app.js localFor)
        newest = max(copies, key=lambda m: m["played_at"] or 0)
        if not newest["played_at"]:
            continue
        cut = edition_words(str(newest["media"]["rel_path"]))
        for item in copies:
            if item is not newest and edition_words(str(item["media"]["rel_path"])) == cut and (
                    not item["played_at"] or same_length(item["duration"], newest["duration"])):
                item.update(position=newest["position"], duration=newest["duration"], played_at=newest["played_at"],
                            hidden=newest["hidden"], shared_place=True)
