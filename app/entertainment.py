"""Movie and television metadata, independent of torrent discovery and playback."""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import functools
import html
import itertools
import json
import logging
import math
import re
import sqlite3
import threading
import time
import unicodedata
from collections import Counter, OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, unquote, urlsplit

import httpx
from pydantic import BaseModel, Field, SerializationInfo, computed_field, field_serializer

from app.db import Database
from app.providers.base import ProviderError, fetch_failure

log = logging.getLogger("clearstream.entertainment")

TitleKind = Literal["movie", "series"]
# Day 34 (app/arttint.py sets it): poster url -> the card glow's colours, "" if not known yet. Read as a title is
# serialized.
tint_of: Callable[[str], str] | None = None
poster_missing: Callable[[str], bool] | None = None
# Day 36 (app/ratings.py sets it): imdb id -> (certification, descriptors) when a board's rating is known, else None.
# Read as a title is serialized; the serialized sheets are dropped when a rating changes (``Ratings.changed``).
cert_of: Callable[[str], tuple[str, list[str]] | None] | None = None
TINT = re.compile(r"[0-9a-f]{6}(-[0-9a-f]{6}){3}")  # the only shape a tint may have: the client splices it into a style

ART_HOSTS = {
    "live.metahub.space",
    "images.metahub.space",
    "image.tmdb.org",
    "m.media-amazon.com",
    "images-na.ssl-images-amazon.com",
    "assets.fanart.tv",  # day 29: Fanart.tv's logos and backdrops (app/artsource.py)
}
BASE_URL = "https://v3-cinemeta.strem.io"
# Day 25 (docs/CATALOG.md "Day 25: newer films answered 502"): Cinemeta 307s newer titles to cinemeta-live; _fetch
# follows one redirect, to these hosts and the same path only.
CINEMETA_HOSTS = frozenset({"v3-cinemeta.strem.io", "cinemeta-live.strem.io"})
REDIRECTS = frozenset({301, 302, 307, 308})
# Cinemeta's catalogs (popular lists, per genre) moved here; v3-cinemeta only redirects to it.
CATALOGS_URL = "https://cinemeta-catalogs.strem.io/top"
# Editorial selections, not a claim of live trending or local playback availability.
MOVIES = [
    "tt0816692",
    "tt1375666",
    "tt1160419",
    "tt15239678",
    "tt0133093",
    "tt0110912",
    "tt0111161",
    "tt0468569",
    "tt0120737",
    "tt0109830",
    "tt0114369",
    "tt6751668",
    "tt2582802",
    "tt1853728",
    "tt1392190",
    "tt0993846",
    "tt0910970",
    "tt0245429",
    "tt4633694",
    "tt9362722",
    "tt0361748",
    "tt2543164",
    "tt0470752",
    "tt0407887",
    "tt0118715",
    "tt0119217",
    "tt0266697",
    "tt0266543",
    "tt1049413",
    "tt0088763",
    "tt0080684",
    "tt0078748",
    "tt0103064",
    "tt0482571",
    "tt2380307",
    "tt4154796",
    "tt3783958",
    "tt5726616",
    "tt2278388",
    "tt6710474",
]
SERIES = [
    "tt0903747",
    "tt0944947",
    "tt4574334",
    "tt8111088",
    "tt7366338",
    "tt2356777",
    "tt1475582",
    "tt0773262",
    "tt0108778",
    "tt0386676",
    "tt0388629",
    "tt2560140",
    "tt14452776",
    "tt11280740",
    "tt3581920",
    "tt1190634",
    "tt3032476",
    "tt5753856",
    "tt0411008",
    "tt1856010",
]
GENRES = [
    "Action",
    "Adventure",
    "Animation",
    "Comedy",
    "Crime",
    "Documentary",
    "Drama",
    "Family",
    "Fantasy",
    "Horror",
    "Mystery",
    "Romance",
    "Sci-Fi",
    "Thriller",
    "War",
    "Western",
]
DETAIL_TTL = 86400
# Parsed titles kept in memory. Browse alone needs every catalog title at once (32 here dropped films on every
# request: live audit round 2), so the count sits well above the catalog; episodes bound the memory instead
# (one show's metadata is up to 1.4 MB of JSON, nearly all of it episodes).
DETAILS_KEPT = 1024
EPISODES_KEPT = 40000
DISAMBIGUATE_LOOKUPS = 12  # same-name search results whose full metadata is looked up
DISAMBIGUATE_SECONDS = 2.5
# How long a search waits on the other kind's search (usually in flight already: web asks both at once) to learn
# which names a film and a show share. Past it the labels go without those namesakes.
NAMESAKE_SECONDS = 1.5
MATCH_ORDER = {"exact": 0, "prefix": 1, None: 2}
# Spelling fallback (day 1, docs/CATALOG.md "Day 1"): Cinemeta finds nothing for "teh office". A search with no
# result named like what was typed is retried once with each unknown word replaced by the commonest known word one
# edit away (a swapped, dropped, added or changed letter). Known words: these, and the names of the titles already
# in memory (Browse pages, title sheets) and in the first answer.
_COMMON_TEXT = (
    "the a an and of in on to for with from at by my your our his her their me you we us it is be was are not no "
    "all one two three new last first man men woman women girl girls boy boys love life night day days world house "
    "home king queen war wars star stars story dead dark black white red blue big little good bad great old young "
    "time family friends school city town office show game games movie christmas summer winter murder secret "
    "lost blood death mother father brother sister son daughter wild return rise part season"
)
COMMON_WORDS = frozenset(_COMMON_TEXT.split())
SPELLING_WORDS = 8  # words of a query considered for a fix
# Browse is Cinemeta's popular lists (per genre), 50 titles a page (docs/CATALOG.md "Round 4"). A page is answered
# from the cache at any age; one older than BROWSE_TTL is refetched in the background (stale-while-revalidate), so
# Browse waits on Cinemeta only for a page it has never seen. The editorial MOVIES/SERIES lists are the fallback when
# the first page can't be had at all.
BROWSE_PAGE = 50
BROWSE_TTL = 6 * 3600
BROWSE_MAX_SKIP = 500  # the catalog route's own limit on skip
BROWSE_LIMIT = BROWSE_MAX_SKIP + 24  # titles Browse pages through
BROWSE_PAGES_KEPT = 120  # parsed upstream pages kept in memory (about 6,000 titles without episodes)
BROWSE_RETRY = 60  # a failed background refetch of one page is retried at most once a minute
# A page never fetched that Cinemeta failed to send is not asked for again for BROWSE_RETRY either: while Cinemeta is
# down, Browse answers from the editorial fallback at once instead of waiting out the provider timeout on every
# request (review of round 4).
# Startup warm-up (warm(), round 5): page 0 of popular films and shows is filled or refreshed in the background a few
# seconds after start, one fetch at a time, so the first Browse after a deploy doesn't wait on Cinemeta.
WARM_DELAY = 3.0
# The editorial fallback (Cinemeta's lists down) fetches its titles' details. A title Cinemeta failed to send is not
# asked for again for BROWSE_RETRY, and the fallback answers with what it has EDITORIAL_SECONDS after its first lookup
# ends (cold cache during an outage: 40 lookups through 6 connections, each up to the 12 s provider timeout, were
# over a minute). Counted from the first lookup, not the start: a healthy cold fill on this loaded host can stall on
# the database for seconds before its first answer and then finish all 40 at once (0.03-1.8 s measured, and over 5 s
# under test load). No lookup ended by EDITORIAL_FIRST (the provider timeout): it answers with nothing (the 502).
EDITORIAL_SECONDS = 4.0
EDITORIAL_FIRST = 12.0
CACHE_ROWS_META = 1000  # newest /meta/ rows kept in entertainment_cache (titles: search, Library, My List, slates)
CACHE_ROWS_OTHER = 600  # newest other rows (Browse pages, searches): their own budget, so they never evict titles
# Cache writes and the write lock (round 5b, docs/PERFORMANCE.md "Write-lock holders"). On a cold page cache the old
# trim (one DELETE that sorted every row by age, read from the table) held the write lock for up to 13.7 s, and a
# 1.4 MB show row for seconds: everyone else's writes (playback saves, sign-in bookkeeping) waited and failed.
# A request waits at most CACHE_WRITE_WAIT for its cache write; the write goes on in the background, and a failed
# write is logged, never an error for the request (it was a 500 after 10-11 s). The trim counts rows on indexes and
# deletes only when a budget is exceeded, TRIM_BATCH rows per short transaction.
CACHE_WRITE_WAIT = 1.0
TRIM_BATCH = 10
# Upstream fields nothing reads (normalize() is the only reader of cached payloads), dropped before caching: every byte
# of a row is read, freed and rewritten under the write lock. On production's cache they were about half the bytes.
UNUSED_META = ("links", "behaviorHints", "trailerStreams", "popularities")
EPISODE_FIELDS = ("season", "episode", "title", "name", "released", "overview")  # what normalize() reads of a video
SORT_POOL = 200  # Browse sorted by rating/year/title ranks the 200 most popular titles (no total sort upstream)
# PT-88 (day 26, docs/SECURITY.md "Day 26: PT-88"): a shared cache told one member what another searched or opened,
# by its answer time and by the work the next reader was spared. Every cache a member's request uses is that member's
# own: its rows (``member_key``), their freshness, its parsed titles and (routers/entertainment.py) its serialized title
# sheets. Only household titles every member is shown (the title index: library and Browse) read the shared rows.
# Each member's own budgets, so one member's lookups never evict another's: rows, parsed titles, episodes held.
MEMBER_ROWS = 300
MEMBER_DETAILS = 128
MEMBER_EPISODES = 6000
MEMBERS_KEPT = 16  # members with parsed titles in memory, the latest to ask (a family is about 6)
ART_SETTING = "artwork_overrides"  # settings row: {imdb id: {"poster": bool, "backdrop": bool, "by", "at"}}
ART_FIELDS = ("poster", "backdrop")


class Episode(BaseModel):
    season: int
    episode: int
    title: str
    released: str = ""
    overview: str = ""
    still: str | None = None  # day 29: TMDB's picture of the episode (app/artsource.py), where a connector found one


class Title(BaseModel):
    id: str = Field(pattern=r"^tt\d{5,12}$")
    kind: TitleKind
    title: str
    year: str = ""
    description: str = ""
    poster: str | None = None
    backdrop: str | None = None
    logo: str | None = None  # day 29: the title's logo, shown over the backdrop (app/artsource.py)
    rating: str = ""
    runtime: str = ""
    genres: list[str] = Field(default_factory=list)
    cast: list[str] = Field(default_factory=list)
    directors: list[str] = Field(default_factory=list)
    trailer: str | None = None
    country: str = ""
    popularity: float | None = None
    adult: bool = False  # never listed in Browse, search or recommendations (family app)
    episodes: list[Episode] = Field(default_factory=list)

    @field_serializer("poster")
    def _serialize_poster(self, value: str | None, info: SerializationInfo) -> str | None:
        if info.context and info.context.get("raw_poster"):
            return value
        if value and poster_missing and poster_missing(value):
            return None
        return value

    @computed_field  # type: ignore[prop-decorator]
    @property
    def tint(self) -> str:
        """Day 34 (app/arttint.py): the card glow's four corner colours, "tl-tr-bl-br" (rrggbb each), read from the
        poster once in the background; "" until then (the card has no glow yet) and for a title with no poster."""
        found = tint_of(self.poster) if tint_of and self.poster else ""
        return found if TINT.fullmatch(found) else ""

    @computed_field  # type: ignore[prop-decorator]
    @property
    def certification(self) -> str:
        """Day 36 (docs/PARENTAL.md): the official age rating in the household's country ("PG-13", "TV-MA"), or "" when
        no board rated the title or it isn't known yet. The client shows a badge only for a non-empty one."""
        found = cert_of(self.id) if cert_of else None
        return found[0] if found else ""

    @computed_field  # type: ignore[prop-decorator]
    @property
    def descriptors(self) -> list[str]:
        """Why, in the board's own words ("language", "violence"), when TMDB says; [] otherwise, never guessed."""
        found = cert_of(self.id) if cert_of else None
        return list(found[1]) if found else []


def artwork(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme != "https" or parsed.hostname not in ART_HOSTS or parsed.username:
            return None
        return value
    except ValueError:  # day 26, PT-87: "https://[" was a 500 on /art, and a poster like it failed the title index
        return None


def text(value: Any, limit: int) -> str:
    """Cinemeta passes some names through HTML-escaped ("O&apos;Dea"); show them as written."""
    return html.unescape(str(value))[:limit]


# Upstream posters known to show a different title, at every size (metahub). The card then shows its own title
# placeholder instead of another film's art. The BBC's nature series is served an unrelated documentary (reported
# 2026-11-20; docs/CATALOG.md "Wrong upstream artwork"). Since round 4 these are the seed entries of the admin "Wrong
# artwork" overrides (EntertainmentCatalog.set_art), which an admin may also clear.
WRONG_UPSTREAM_POSTERS = frozenset({"tt0795176"})
SEED_HIDDEN: dict[str, frozenset[str]] = {identity: frozenset({"poster"}) for identity in WRONG_UPSTREAM_POSTERS}


def hidden_art(stored: dict[str, Any]) -> dict[str, frozenset[str]]:
    """The images to drop per title: the seed entries, then the stored overrides, where an explicit false clears a
    seed and true hides an image."""
    hidden = {identity: set(fields) for identity, fields in SEED_HIDDEN.items()}
    for identity, entry in stored.items():
        if not isinstance(entry, dict):
            continue
        fields = hidden.setdefault(identity, set())
        for field in ART_FIELDS:
            if entry.get(field) is True:
                fields.add(field)
            elif entry.get(field) is False:
                fields.discard(field)
    return {identity: frozenset(fields) for identity, fields in hidden.items() if fields}


def normalize(raw: dict[str, Any], kind: TitleKind) -> Title | None:
    """One Cinemeta meta as a Title, without the seed entries' wrong posters (the catalog's own parses also apply
    the admin overrides: EntertainmentCatalog._normal)."""
    identity = raw.get("imdb_id") or raw.get("id")
    if not isinstance(identity, str) or not re.fullmatch(r"tt\d{5,12}", identity) or not raw.get("name"):
        return None
    trailer = next(
        (
            t.get("source")
            for t in (raw.get("trailers") or [])
            if isinstance(t, dict) and re.fullmatch(r"[\w-]{11}", str(t.get("source", "")))
        ),
        None,
    )
    episodes = []
    for video in (raw.get("videos") or [])[:1500]:
        if (
            not isinstance(video, dict)
            or not isinstance(video.get("season"), int)
            or not isinstance(video.get("episode"), int)
        ):
            continue
        episodes.append(
            Episode(
                season=video["season"],
                episode=video["episode"],
                title=text(video.get("title") or video.get("name") or "Episode", 300),
                released=str(video.get("released") or "")[:30],
                overview=text(video.get("overview") or "", 2000),
            )
        )

    def strings(value: Any) -> list[str]:
        return [text(v, 200) for v in value[:20] if isinstance(v, str)] if isinstance(value, list) else []

    return Title(
        id=identity,
        kind=kind,
        title=text(raw["name"], 300),
        year=str(raw.get("releaseInfo") or raw.get("year") or "")[:30],
        description=text(raw.get("description") or "", 6000),
        poster=None if identity in WRONG_UPSTREAM_POSTERS else artwork(raw.get("poster")),
        backdrop=artwork(raw.get("background")),
        rating=str(raw.get("imdbRating") or "")[:10],
        runtime=str(raw.get("runtime") or "")[:40],
        genres=strings(raw.get("genres") or raw.get("genre")),
        cast=strings(raw.get("cast")),
        directors=strings(raw.get("director")),
        trailer=f"https://www.youtube.com/watch?v={trailer}" if trailer else None,
        country=text(raw["country"], 200) if isinstance(raw.get("country"), str) else "",
        popularity=(
            float(raw["popularity"])
            if isinstance(raw.get("popularity"), int | float) and math.isfinite(raw["popularity"])
            else None
        ),
        adult=is_adult(raw),
        episodes=episodes,
    )


# Family safety: a "... XXX parody" showed up in a member's search (round-2 audit). Cinemeta rarely sets an adult
# flag, so flags, genres and a few unambiguous words in the name or description decide. Kept narrow on purpose:
# "erotic thriller" in a description is a mainstream film, not an adult title.
ADULT_GENRES = {"adult", "erotica", "erotic", "porn", "pornography", "hentai"}
# "XXX" only in capitals: the "xXx" spy films are not adult titles.
_ADULT_NAME = re.compile(r"\bXXX\b|(?i:\b(?:porn\w*|hentai|sex\s*tape|xxx\s+parody)\b)")
_ADULT_TEXT = re.compile(r"\bXXX\b|(?i:\b(?:porn(?:o|ographic)?\s+(?:film|movie|parody|star)|adult\s+(?:film|movie)"
                         r"\s+star|hardcore\s+sex|xxx\s+parody)\b)")


def is_adult(raw: dict[str, Any]) -> bool:
    if raw.get("adult") is True or raw.get("isAdult") is True:
        return True
    genres = raw.get("genres") or raw.get("genre") or []
    if isinstance(genres, list) and any(isinstance(g, str) and g.strip().casefold() in ADULT_GENRES for g in genres):
        return True
    return bool(_ADULT_NAME.search(str(raw.get("name") or ""))
                or _ADULT_TEXT.search(str(raw.get("description") or "")[:2000]))


def known_genre(value: str) -> str | None:
    """One of GENRES, whatever the case ("sci-fi" is "Sci-Fi"); "" for no genre; None for anything else."""
    if not value:
        return ""
    return next((g for g in GENRES if g.casefold() == value.casefold()), None)


_FIRST_PAGE = re.compile(r"/catalog/(?:movie|series)/top(?:/genre=([^/&]+))?\.json")


def lean_meta(raw: dict[str, Any], episodes: bool = True) -> dict[str, Any]:
    """One upstream meta without what nothing reads (UNUSED_META; of each episode, only EPISODE_FIELDS), so cached
    rows are about half the size. ``episodes`` False drops the episode list (Browse pages never show it)."""
    lean = {k: v for k, v in raw.items() if k not in UNUSED_META and (episodes or k != "videos")}
    if isinstance(lean.get("videos"), list):
        lean["videos"] = [{k: v[k] for k in EPISODE_FIELDS if k in v} if isinstance(v, dict) else v
                          for v in lean["videos"]]
    return lean


def browse_first_page(path: str) -> bool:
    """The first page of Cinemeta's popular list, overall or for one of GENRES: it always has titles."""
    found = _FIRST_PAGE.fullmatch(path)
    return found is not None and (found.group(1) is None or unquote(found.group(1)) in GENRES)


class TitleNotFound(ProviderError):
    """Cinemeta has no such title: a 404, not a server error (main.py's handler; principle 3, plain words)."""


class Unusable(ProviderError):
    """Cinemeta answered 200 with something the app can't use; ``why`` is its word in the failed-fetch log line."""

    def __init__(self, message: str, why: str) -> None:
        super().__init__(message)
        self.why = why


def path_kind(path: str) -> str:
    """A Cinemeta path's kind for the log: ``search``, ``title`` or ``list``, never the words or the id it holds."""
    if path.startswith("/meta/"):
        return "title"
    if path.startswith("/catalog/"):
        return "search" if "search=" in path else "list"
    return "other"


def cinemeta_redirect(url: httpx.URL, location: str) -> httpx.URL:
    """The one redirect _fetch follows: https to one of CINEMETA_HOSTS, the same path, no query, credentials or port.
    Anything else is refused, so a redirect never sends the server anywhere else (no open redirect)."""
    target = url.join(location) if location else url
    if (target == url or target.scheme != "https" or target.host not in CINEMETA_HOSTS or target.userinfo
            or target.port is not None or target.path != url.path or target.query or target.fragment):
        raise ProviderError("Movie catalog redirected somewhere unexpected")
    return target


def fold(value: str) -> str:
    """Casefolded, without accents: "Shōgun" is "shogun", as people type it (day 1, docs/CATALOG.md)."""
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def same_name(value: str) -> str:
    """Names compared for "these look the same": case, accents, punctuation, spacing and a leading article ignored."""
    return re.sub(r"^(the|a|an)\s+", "", " ".join(re.sub(r"[^\w\s]", "", fold(value)).split()))


def match(title: Title, query: str) -> Literal["exact", "prefix"] | None:
    """How a search result's name matches what was typed, compared like same_name(): "exact" (Planet Earth),
    "prefix" (whole words: Planet Earth II, Planet Earth: The Future) or None (Escape from Planet Earth). A year
    typed at the end ("planet earth 2006") counts when the title's year agrees."""
    name, typed = same_name(title.title), same_name(query)
    wanted = [typed]
    if (dated := re.fullmatch(r"(.+) ((?:19|20)\d\d)", typed)) and title.year.startswith(dated[2]):
        wanted.append(dated[1])
    if not typed:
        return None
    if name in wanted:
        return "exact"
    return "prefix" if any(name.startswith(w + " ") for w in wanted) else None


def named_like(names: set[str], query: str) -> bool:
    """Whether one of ``names`` (same_name forms) is named like ``query`` as match() has it: exactly, or the typed words
    then more ("Planet Earth II"). Day 30, review of #355: the other kind's namesakes stop a respell only then."""
    typed = same_name(query)
    wanted = [typed]
    if dated := re.fullmatch(r"(.+) ((?:19|20)\d\d)", typed):  # (the desk: "bluey 2018", as match() reads a year)
        wanted.append(dated[1])
    return bool(typed) and any(n == w or n.startswith(w + " ") for n in names for w in wanted)


# Round 13 (docs/PLAY-NOW.md "Round 13: a typo still finds the library copy"): a name read as the catalog's search reads
# it, a letter off, its article left out or an accent missing. 0.85: "matrx" is 0.91 alike "matrix", "breaking bda"
# 0.92 alike "breaking bad"; "harry" is 0.8 alike "larkspur", so it doesn't find Larkspur.
NEAR_NAME = 0.85


def name_has(query: str, name: str) -> bool:
    """Whether ``name`` holds what was typed, compared like same_name(): "shogun" finds "Shōgun", "matrix" finds
    "The Matrix"."""
    typed = same_name(query)
    return bool(typed) and typed in same_name(name)


def near_name(query: str, name: str) -> bool:
    """Whether ``name`` is what was typed give or take a typo (round 13): name_has(), else typo_of()."""
    return name_has(query, name) or typo_of(query, name)


def typo_of(query: str, name: str) -> bool:
    """Whether what was typed is ``name`` with a typo (round 13): word by word a letter off, or at least NEAR_NAME
    alike as a whole or as its start (a name typed part way, with a letter off). Four letters at least: a shorter
    word is too near too many."""
    typed, plain = same_name(query), same_name(name)
    if len(typed) < 4:
        return False
    # Word by word, each a letter off at most (two letters swapped count as one: "matirx"), the last maybe part way.
    # Only a word of five letters or more, from its first letter: "harry" isn't "larkspur", "lost" isn't "last".
    said, have = typed.split(), plain.split()
    if len(said) <= len(have) and all(
        t == h or (len(h) > 4 and t[:1] == h[:1] and _one_off(t, h)) or (i == len(said) - 1 and h.startswith(t))
        for i, (t, h) in enumerate(zip(said, have, strict=False))
    ):
        return True
    return max(difflib.SequenceMatcher(None, typed, plain).ratio(),
               difflib.SequenceMatcher(None, typed, plain[: len(typed)]).ratio()) >= NEAR_NAME


# #130 (docs/PLAY-NOW.md "#130: a name spelled as it sounds"): a name typed the way it sounds, "blooey" for Bluey, "fone
# booth" for Phone Booth, "2 fast" for Two Fast. Each word is read aloud the rough English way (_sound) and the words
# must sound the same, or nearly (SOUND_NEAR, from the same first sound): "harry" still isn't "larkspur", "lost" isn't
# "last". Numbers are said as words, so "seven" finds "7" and "2" finds "Two".
_SPELLED = (("igh", "i"), ("ph", "f"), ("ck", "k"), ("qu", "kw"), ("q", "k"), ("x", "ks"), ("wh", "w"), ("dg", "j"))
_VOWELS = (("oo", "u"), ("ou", "u"), ("ew", "u"), ("ue", "u"), ("u", "u"), ("ee", "i"), ("ea", "i"), ("ie", "i"),
           ("ey", "i"), ("i", "i"), ("y", "i"), ("ai", "a"), ("ay", "a"), ("a", "a"), ("oa", "o"), ("ow", "o"),
           ("o", "o"), ("e", "e"))
SOUND_NEAR = 0.85
_ONES = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
         "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen")
_TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")


def _said(n: int) -> str:
    """A number in words, a year as people say it: 1984 "nineteen eighty four", 2001 "two thousand one"."""
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + (f" {_ONES[n % 10]}" if n % 10 else "")
    if n < 1000:
        return f"{_ONES[n // 100]} hundred" + (f" {_said(n % 100)}" if n % 100 else "")
    if n < 10000:
        if 1100 <= n < 2000 or n >= 2100:
            return f"{_said(n // 100)} " + (_said(n % 100) if n % 100 else "hundred")
        return f"{_ONES[n // 1000]} thousand" + (f" {_said(n % 1000)}" if n % 1000 else "")
    return str(n)


def _sound(word: str) -> str:
    """A word as it roughly sounds: "blooey" and "bluey" are both "blu", "fone" and "phone" both "fon". A word with a
    letter outside a-z left after folding ("łódź", "ørsted") has none (""), like a non-Latin one: read without that
    letter it would sound like another word ("odds")."""
    if re.search(r"[^\x00-\x7f]", word):
        return ""
    w = re.sub(r"[^a-z]", "", word)
    for spelled, said in _SPELLED:
        w = w.replace(spelled, said)
    w = re.sub(r"c(?=[eiy])", "s", w).replace("c", "k").replace("z", "s")
    # A silent first letter ("knight", "wrong") and doubled consonants; vowel pairs stay for the runs below.
    w = re.sub(r"([^aeiouy])\1+", r"\1", re.sub(r"^(?:kn|wr|gn)", lambda m: m[0][1], w))
    w = re.sub(r"(?<=..[^aeiouy])e$", "", w)  # a silent last "e": "fone" is "phone", "nite" is "night"
    # Each run of vowels by how it starts ("y" after a letter is one): "oo"/"ou"/"ue" all "u", "ee"/"ea"/"ey" all "i".
    out = re.sub(r"(?<=.)[aeiouy]+|^[aeiou][aeiouy]*", lambda m: next(s for v, s in _VOWELS if m[0].startswith(v)), w)
    return re.sub(r"(.)\1+", r"\1", out)


def _aloud(text: str) -> tuple[tuple[str, str], ...]:
    """``text``'s words as said (numbers in words), each with its sound."""
    said = same_name(re.sub(r"\d+", lambda m: f" {_said(int(m[0]))} ", fold(text))).split()
    return tuple((w, _sound(w)) for w in said)


@functools.lru_cache(maxsize=1 << 17)
def _title_aloud(name: str) -> tuple[tuple[str, str], ...]:
    """A library title's words as said, read once per title. Titles only: a search is never kept (privacy_manifest).
    Every title is read on each search, so the cache holds a whole library: one smaller than it misses every time."""
    return _aloud(name)


def _sounds_near(typed: tuple[str, str], have: tuple[str, str], near: bool) -> bool:
    (t, a), (h, b) = typed, have
    # A word with no Latin letters has no sound (""): only its own spelling matches it, never another such word.
    return t == h or (len(t) >= 3 and a != "" and (a == b or (near and a[:1] == b[:1] and len(b) >= 4
                                                  and difflib.SequenceMatcher(None, a, b).ratio() >= SOUND_NEAR)))


def hearing(query: str) -> Callable[[str], bool]:
    """Whether a title's name sounds like what was typed, word for word (four letters typed at least), the search read
    once for all titles and kept nowhere. A one-word name must sound the same: "nearly" one word matched 7 of 5,073
    ordinary searches that meant something else (#130)."""
    said = _aloud(query) if len(same_name(query)) >= 4 else ()

    def sounds(name: str) -> bool:
        have = _title_aloud(name)
        return bool(said) and len(said) == len(have) and all(
            _sounds_near(t, h, len(have) > 1) for t, h in zip(said, have, strict=True))
    return sounds


def sounds_like(query: str, name: str) -> bool:
    """``hearing`` for one title."""
    return hearing(query)(name)


def _one_off(a: str, b: str) -> bool:
    """Whether ``a`` is ``b`` with one letter changed, added, dropped, or two neighbours swapped."""
    if abs(len(a) - len(b)) > 1:
        return False
    i = next((k for k, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), min(len(a), len(b)))
    if len(a) == len(b):
        return a[i + 1:] == b[i + 1:] or (a[i + 2:] == b[i + 2:] and a[i:i + 2] == b[i:i + 2][::-1])
    return a[i:] == b[i + 1:] if len(a) < len(b) else a[i + 1:] == b[i:]


def by_standing(titles: list[Title], matches: dict[str, str | None]) -> list[Title]:
    """Same-name titles that matched the search alike, most popular first, within the places they already held:
    the 2024 "Shōgun" (Cinemeta popularity 1.1, 8.6 on IMDb) ahead of the 1980 "Shogun" (0.002) and any obscure
    namesake, whatever order the search sent. Only full metadata (_disambiguate's lookups) carries a popularity; a
    title without one keeps its order behind those with one. Nothing moves across names or match kinds."""
    groups: dict[tuple[str, str | None], list[int]] = {}
    for i, t in enumerate(titles):
        groups.setdefault((same_name(t.title), matches.get(t.id)), []).append(i)
    ordered = list(titles)
    for places in groups.values():
        if len(places) > 1:
            members = sorted((titles[i] for i in places), key=lambda t: (t.popularity is None, -(t.popularity or 0)))
            for place, t in zip(places, members, strict=True):
                ordered[place] = t
    return ordered


# Bugfinder #108 (docs/KNOWN-TITLES.md): well-known films Cinemeta's search can't find by their exact name ("A Trip to
# the Moon", "Big Buck Bunny", "M"), though its meta-by-id has them. Built by hand with scripts/known_titles.py; read
# once, matched in memory, never fetched at runtime.
KNOWN_TITLES = Path(__file__).with_name("known_titles.json")


@functools.cache
def known_titles() -> dict[str, tuple[dict[str, Any], ...]]:
    """The bundled titles by name and other names (same_name()), each as a Cinemeta search preview."""
    try:
        rows = json.loads(KNOWN_TITLES.read_text(encoding="utf-8"))["titles"]
    except (OSError, ValueError, KeyError, TypeError):
        log.warning("Known titles unreadable: %s", KNOWN_TITLES.name)
        return {}
    names: dict[str, list[dict[str, Any]]] = {}
    for row in rows if isinstance(rows, list) else []:
        if not (isinstance(row, list) and len(row) == 5 and isinstance(row[1], str) and isinstance(row[4], list)):
            continue
        identity, name, year, poster, aliases = row
        raw = {"id": identity, "imdb_id": identity, "name": name, "releaseInfo": year, "poster": poster}
        for key in {same_name(n) for n in [name, *aliases] if isinstance(n, str)} - {""}:
            names.setdefault(key, []).append(raw)
    return {key: tuple(found) for key, found in names.items()}


def known_named(query: str) -> list[dict[str, Any]]:
    """The bundled titles named exactly what was typed (or one of their other names), as match() reads a name: a year
    typed at the end ("m 1931") must agree."""
    typed, known = same_name(query), known_titles()
    found = list(known.get(typed, ()))
    if dated := re.fullmatch(r"(.+) ((?:19|20)\d\d)", typed):
        found += [raw for raw in known.get(dated[1], ()) if str(raw["releaseInfo"]).startswith(dated[2])]
    return found


def words(value: str) -> list[str]:
    """A name's words as same_name() compares them (folded, no punctuation)."""
    return re.sub(r"[^\w\s]", "", fold(value)).split()


def _one_edit(word: str) -> set[str]:
    """Every string one swap of neighbours, deleted, added or changed letter away from ``word`` (a-z)."""
    letters = "abcdefghijklmnopqrstuvwxyz"
    splits = [(word[:i], word[i:]) for i in range(len(word) + 1)]
    return (
        {a + b[1] + b[0] + b[2:] for a, b in splits if len(b) > 1}
        | {a + b[1:] for a, b in splits if b}
        | {a + c + b[1:] for a, b in splits if b for c in letters}
        | {a + c + b for a, b in splits for c in letters}
    )


def respelled(query: str, known: Counter[str], *, keep_last: bool = False) -> str | None:
    """``query`` with each word that isn't ``known`` (letters only, three or more) replaced by the most frequent known
    word one edit away ("teh office" is "the office"), or None when no word changes. Other words stay as typed.
    ``keep_last``: the last word is still being typed (a result has a word starting with it), so it stays too."""
    out, changed = [], False
    tokens = query.split()
    for n, token in enumerate(tokens):
        core = "".join(words(token))
        fix = None
        typing = keep_last and n == len(tokens) - 1
        if (not typing and len(out) < SPELLING_WORDS and len(core) >= 3 and core.isascii() and core.isalpha()
                and core not in known):
            near = [w for w in _one_edit(core) if w in known]
            fix = max(near, key=lambda w: (known[w], w), default=None)
        if fix:
            out.append(fix.capitalize() if token[:1].isupper() else fix)
            changed = True
        else:
            out.append(token)
    return " ".join(out) if changed else None


def disambiguator(title: Title) -> str:
    """Short plain words that tell same-name titles apart: "2006 · Documentary series · United Kingdom"."""
    noun = "series" if title.kind == "series" else "film"
    what = f"{title.genres[0]} {noun}" if title.genres else noun.capitalize()
    parts = [title.year[:4], what, title.country.split(",")[0].strip()]
    if not title.genres and not title.country and title.description:
        parts.append(title.description.split(". ")[0][:60])
    return " · ".join(p for p in parts if p)


MEMBER_PREFIX = "@"  # member rows: "@" + account + "\x1f" + the upstream path (no username holds \x1f)


def member_key(account: str, path: str) -> str:
    """The cache row of one member's own copy of ``path`` (PT-88)."""
    return f"{MEMBER_PREFIX}{account}\x1f{path}"


def upstream_path(key: str) -> str:
    """The upstream path a cache row holds, a member's row or a shared one."""
    return key.split("\x1f", 1)[1] if key.startswith(MEMBER_PREFIX) else key


def unique_titles(index: dict[str, Title], account: str | None = None) -> list[Title]:
    """One title per (kind, id) from cache rows by key: the shared rows, and ``account``'s own (no other member's,
    PT-88b), the shared row's copy first."""
    found: dict[tuple[str, str], Title] = {}
    mine = member_key(account, "") if account is not None else None
    for key, title in index.items():
        if not key.startswith(MEMBER_PREFIX):
            found[(title.kind, title.id)] = title
        elif mine is not None and key.startswith(mine):
            found.setdefault((title.kind, title.id), title)
    return list(found.values())


class Member:
    """One member's parsed titles (event loop only): path -> (the row it came from, that row's stamp, the title),
    least recently read first, within its own MEMBER_DETAILS and MEMBER_EPISODES."""

    def __init__(self) -> None:
        self.details: OrderedDict[str, tuple[str, float, Title]] = OrderedDict()
        self.episodes = 0

    def remember(self, path: str, entry: tuple[str, float, Title]) -> None:
        previous = self.details.pop(path, None)
        if previous is not None:
            self.episodes -= len(previous[2].episodes)
        self.details[path] = entry
        self.episodes += len(entry[2].episodes)
        while len(self.details) > 1 and (len(self.details) > MEMBER_DETAILS or self.episodes > MEMBER_EPISODES):
            _, (_, _, evicted) = self.details.popitem(last=False)
            self.episodes -= len(evicted.episodes)

    def forget(self, path: str) -> None:
        entry = self.details.pop(path, None)
        if entry is not None:
            self.episodes -= len(entry[2].episodes)


class EntertainmentCatalog:
    def __init__(self, http: httpx.AsyncClient, db: Database) -> None:
        self.http, self.db = http, db
        # Day 39 (app/demo.py): the demo's popular lists hold the free films alone, so a genre's first page may be
        # empty there; True keeps that empty page instead of reading it as Cinemeta failing.
        self.lists_may_be_empty = False
        self._limit = asyncio.Semaphore(6)
        self._refreshes: dict[str, asyncio.Task[dict[str, Any]]] = {}
        # Parsed metadata. Re-parsing the cache cost 0.5 s per Library load and up to 1.4 MB of JSON per
        # title-sheet request (audit 2026-11-17), so titles are parsed once and dropped when their row changes.
        self._details: OrderedDict[str, tuple[float, Title]] = OrderedDict()  # event loop only
        self._detail_episodes = 0  # episodes held by _details
        # Browse's last good answer per title, so one failed lookup never changes totals or pages.
        self._browsed: dict[str, Title] = {}
        self._index_lock = threading.Lock()  # cached_titles() runs in worker threads
        self._index: dict[str, Title] | None = None  # every cached /meta/ title by cache key; None: not built
        self._stale: set[str] = set()  # /meta/ keys written or trimmed since the index was built
        # Browse's upstream pages, parsed without episodes: path -> (fetched_at, titles, metas upstream sent).
        self._pages: OrderedDict[str, tuple[float, list[Title], int]] = OrderedDict()  # event loop only
        self._page_retry: dict[str, float] = {}  # path -> earliest next background refetch
        self._page_failed: dict[str, float] = {}  # never-fetched path -> until when its failure is answered at once
        self._revalidating: dict[str, asyncio.Task[None]] = {}  # path -> its background refetch
        # Editorial fallback: title path -> until when its failed lookup is not retried; paths whose lookup outlived
        # an earlier fallback's deadline (answered from what is cached until it ends); those lookups themselves.
        self._detail_failed: dict[str, float] = {}
        self._editorial_late: set[str] = set()
        self._editorial_jobs: set[asyncio.Task[Title | None]] = set()
        # Admin "Wrong artwork" overrides over the seed entries (hidden_art). Read from the settings table once, by
        # the first cache read (a worker thread: the table doesn't exist yet when the catalog is built).
        self._hidden: dict[str, frozenset[str]] = dict(SEED_HIDDEN)
        self._art_stored: dict[str, Any] | None = None
        self._art_lock = threading.Lock()  # the first load only: reads take no lock once it is in
        self._art_write = threading.Lock()  # one writer at a time: two admins' marks never lose each other
        self._writes: set[asyncio.Future[None]] = set()  # cache writes that outlived CACHE_WRITE_WAIT
        self._members: OrderedDict[str, Member] = OrderedDict()  # account -> its parsed titles (PT-88)
        self._members_lock = threading.Lock()  # forget_account() runs in sign-out's worker thread
        # How often each account (and every account at once) was forgotten: a member's fetch still in flight then
        # never writes its row back (_write_cache), so a name made again meanwhile inherits nothing.
        self._generation: dict[str, int] = {}
        self._epoch = 0
        self._generation_lock = threading.Lock()
        # (kind, imdb id) -> a household title: in the title index, shown to every member (app/titleindex.py).
        self.household: Callable[[str, str], bool] | None = None
        # Day 29: imdb id -> the artwork connectors' picks for a household title (app/artsource.py ArtSources.get).
        self.art_picks: Callable[[str], dict[str, Any] | None] | None = None

    async def aclose(self) -> None:
        tasks = [*self._refreshes.values(), *self._revalidating.values(), *self._editorial_jobs]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._writes:  # worker threads can't be cancelled: let them land (each waits 5 s for the lock at most)
            await asyncio.wait(set(self._writes), timeout=10)

    def _refresh(self, path: str, row: Any, key: str | None = None) -> asyncio.Task[dict[str, Any]]:
        """Fetch ``path`` into the row ``key`` (default: the shared row), one fetch per row at a time."""
        key = key or path
        if key not in self._refreshes:
            task = asyncio.create_task(self._fetch(path, row, key))
            self._refreshes[key] = task
            def done(completed: asyncio.Task[dict[str, Any]]) -> None:
                self._refreshes.pop(key, None)
                if not completed.cancelled():
                    completed.exception()  # retrieve background failures
            task.add_done_callback(done)
        return self._refreshes[key]

    def _load_art(self, strict: bool = False) -> dict[str, Any]:
        """The stored artwork overrides (blocking), read once; every parse follows a _read_cache, which calls this.
        Once loaded, no lock: set_art replaces the dict whole. ``strict``: a database error is raised, not taken
        for "no overrides"."""
        loaded = self._art_stored
        if loaded is not None:
            return loaded
        with self._art_lock:
            if self._art_stored is None:
                try:
                    stored = json.loads(self.db.get_setting(ART_SETTING) or "{}")
                except ValueError:
                    stored = {}
                except sqlite3.Error:
                    if strict:
                        raise
                    return {}  # no settings table yet (a catalog used before the database is set up): seeds only
                stored = stored if isinstance(stored, dict) else {}
                self._hidden = hidden_art(stored)
                self._art_stored = stored
            return self._art_stored

    def art_state(self, identity: str) -> dict[str, Any]:
        """What the admin control shows for one title (blocking)."""
        entry = self._load_art().get(identity) or {}
        hidden = self._hidden.get(identity, frozenset())
        return {"id": identity, **{field: field in hidden for field in ART_FIELDS},
                "seeded": sorted(SEED_HIDDEN.get(identity, ())), "by": entry.get("by"), "at": entry.get("at")}

    def set_art(self, identity: str, changes: dict[str, bool], username: str) -> dict[str, Any]:
        """Mark a title's poster and/or backdrop wrong (True) or right again (False), for everyone (blocking).

        The override is stored in the settings table; parsed copies of the title are dropped, so the next answer is
        parsed again with it (the caller also drops the title sheet's serialized body)."""
        with self._art_write:  # readers never wait on it
            # Strict: overrides that couldn't be read must not be overwritten with this one mark alone.
            stored = dict(self._load_art(strict=True))
            entry = {k: v for k, v in (stored.get(identity) or {}).items() if k in ART_FIELDS}
            for field, wrong in changes.items():
                seeded = field in SEED_HIDDEN.get(identity, ())
                if wrong == seeded:
                    entry.pop(field, None)  # back to the default: nothing to store
                else:
                    entry[field] = wrong
            if entry:
                stored[identity] = {**entry, "by": username, "at": time.time()}
            else:
                stored.pop(identity, None)
            self.db.set_setting(ART_SETTING, json.dumps(stored, sort_keys=True))
            self._hidden = hidden_art(stored)
            self._art_stored = stored
        with self._index_lock:
            self._stale |= {f"/meta/{kind}/{identity}.json" for kind in ("movie", "series")}
        return self.art_state(identity)

    def poster_urls(self, identity: str) -> list[str]:
        """Any known poster URLs for ``identity`` across caches, artwork picks and Metahub defaults."""
        urls: set[str] = {
            f"https://images.metahub.space/poster/{size}/{identity}/img"
            for size in ("small", "medium", "large")
        }
        picks = self.art_picks(identity) if self.art_picks else None
        if picks and isinstance(picks.get("poster"), str):
            urls.add(picks["poster"])
        for kind in ("movie", "series"):
            path = f"/meta/{kind}/{identity}.json"
            detail = self._details.get(path)
            if detail and detail[1].poster:
                urls.add(detail[1].poster)
            browsed = self._browsed.get(path)
            if browsed and browsed.poster:
                urls.add(browsed.poster)
        with self._members_lock:
            members = list(self._members.values())
        for member in members:
            for kind in ("movie", "series"):
                path = f"/meta/{kind}/{identity}.json"
                entry = member.details.get(path)
                if entry and entry[2].poster:
                    urls.add(entry[2].poster)
        return sorted(urls)

    def forget_parsed(self, identity: str) -> None:
        """Drop every parsed copy of one title after its artwork override changed (event loop)."""
        for kind in ("movie", "series"):
            path = f"/meta/{kind}/{identity}.json"
            entry = self._details.pop(path, None)
            if entry is not None:
                self._detail_episodes -= len(entry[1].episodes)
            self._browsed.pop(path, None)
            with self._members_lock:
                members = list(self._members.values())
            for member in members:  # every member's own parsed copy too (PT-88)
                member.forget(path)
        # Browse pages are read from the cache again on their next request (one parse each).
        self._pages.clear()

    def scrub(self, value: Any) -> Any:
        """Stored title payloads (My List, recommendation slates) with the current overrides applied: they were
        saved before an image was marked wrong. Walks JSON-like data; a dict with a title ``id`` and ``kind``
        loses its hidden images."""
        if isinstance(value, list):
            return [self.scrub(v) for v in value]
        if not isinstance(value, dict):
            return value
        out = {k: self.scrub(v) if isinstance(v, dict | list) else v for k, v in value.items()}
        identity = out.get("id")
        # Day 29: and with the artwork connectors' picks (saved titles keep the images of the day they were saved).
        picks = self.art_picks(identity) if self.art_picks and isinstance(identity, str) and "kind" in out else None
        for field in ("poster", "backdrop", "logo"):
            if picks and artwork(picks.get(field)) and (field if field != "logo" else "backdrop") in out:
                out[field] = picks[field]
        if picks and picks.get("overview") and "description" in out and not str(out["description"] or "").strip():
            out["description"] = text(picks["overview"], 6000)  # bugfinder #266: TMDB's, where Cinemeta had none
        hidden = self._hidden.get(identity) if isinstance(identity, str) and "kind" in out else None
        for field in hidden or ():
            if field in out:
                out[field] = None
        if isinstance(out.get("poster"), str) and poster_missing and poster_missing(out["poster"]):
            out["poster"] = None
        return out

    def _normal(self, raw: dict[str, Any], kind: TitleKind) -> Title | None:
        """normalize() with the admin "Wrong artwork" overrides: a hidden image is dropped, and a seed entry an
        admin cleared gets its upstream image back. Day 29: the artwork connectors' picks (``art_picks``) replace
        Cinemeta's images where there are some; a mark still hides the image shown."""
        title = normalize(raw, kind)
        if title is None:
            return title
        # getattr: the sandbox kit's catalog patch (scripts/sandbox/sbx_serve.py) calls this on a stand-in catalog.
        picks = (getattr(self, "art_picks", None) or (lambda _identity: None))(title.id)
        if picks:
            title = self._picked(title, picks)
        if title.id not in self._hidden and title.id not in SEED_HIDDEN:
            return title
        hidden, picked = self._hidden.get(title.id, frozenset()), picks or {}
        return title.model_copy(update={
            "poster": None if "poster" in hidden else picked.get("poster") or artwork(raw.get("poster")),
            "backdrop": None if "backdrop" in hidden else picked.get("backdrop") or artwork(raw.get("background")),
        })

    @staticmethod
    def _picked(title: Title, picks: dict[str, Any]) -> Title:
        from app.artsource import still_url

        stills = picks.get("stills") or {}
        update: dict[str, Any] = {k: artwork(picks.get(k)) or getattr(title, k) for k in ("poster", "backdrop", "logo")}
        if not title.description.strip() and isinstance(picks.get("overview"), str) and picks["overview"].strip():
            update["description"] = text(picks["overview"], 6000)  # bugfinder #266: TMDB's, where Cinemeta had none
        if stills and title.episodes:
            update["episodes"] = [ep.model_copy(update={"still": still_url(stills[f"{ep.season}:{ep.episode}"])})
                                  if f"{ep.season}:{ep.episode}" in stills else ep for ep in title.episodes]
        return title.model_copy(update=update)

    def _read_cache(self, path: str) -> Any:
        self._load_art()
        with self.db.connect() as conn:
            return conn.execute("SELECT payload, fetched_at FROM entertainment_cache WHERE key=?", (path,)).fetchone()

    def _read_stamp(self, path: str) -> float | None:
        with self.db.connect() as conn:
            row = conn.execute("SELECT fetched_at FROM entertainment_cache WHERE key=?", (path,)).fetchone()
        return None if row is None else float(row[0])

    def _member(self, account: str) -> Member:
        """That member's parsed titles (made on first use; the latest MEMBERS_KEPT kept)."""
        with self._members_lock:
            member = self._members.pop(account, None) or Member()
            self._members[account] = member
            while len(self._members) > MEMBERS_KEPT:
                self._members.popitem(last=False)
            return member

    def _household(self, path: str) -> bool:
        """``path`` is a household title: in the title index, shown to every member (library and Browse), whose shared
        row every member reads, refreshes and fills as before PT-88. Searches never are. PT-88b: no other shared row
        is read for a member: the rest were written by lookups made for one member (Follow, ready-ahead, Get & play
        namesakes, the library resolver), so finding one told another member what they touched."""
        if not path.startswith("/meta/") or self.household is None:
            return False
        return self.household(path.split("/")[2], path.rsplit("/", 1)[-1].removesuffix(".json"))

    def _my_list(self, account: str, kind: TitleKind, identity: str) -> Title | None:
        """The title as ``account`` saved it to My List (blocking), or None: its outage answer (PT-88b), its own."""
        try:
            with self.db.connect() as conn:
                row = conn.execute("SELECT payload FROM user_watchlist WHERE username=? AND kind=? AND title_id=?",
                                   (account, kind, identity)).fetchone()
            return None if row is None else Title.model_validate(self.scrub(json.loads(row[0])))
        except (sqlite3.Error, ValueError):
            return None

    def forget_account(self, account: str | None = None) -> None:
        """That account signed out or was removed (None: every account's sessions ended): its parsed titles and its
        rows go (blocking: sign-out's worker thread), so a name made again inherits nothing (titleindex.forget)."""
        with self._generation_lock:  # first: a fetch in flight now never writes its row (_write_cache)
            if account is None:
                self._epoch += 1
            else:
                self._generation[account] = self._generation.get(account, 0) + 1
        with self._members_lock:
            if account is None:
                self._members.clear()
            else:
                self._members.pop(account, None)
        low, high = ((MEMBER_PREFIX, chr(ord(MEMBER_PREFIX) + 1)) if account is None
                     else (member_key(account, ""), f"{MEMBER_PREFIX}{account}\x20"))
        try:
            with self.db.connect() as conn:
                keys = [r[0] for r in conn.execute("SELECT key FROM entertainment_cache WHERE key >= ? AND key < ?",
                                                   (low, high))]
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM entertainment_cache WHERE key >= ? AND key < ?", (low, high))
                conn.execute("COMMIT")
        except sqlite3.Error as exc:
            log.warning("member catalog rows not removed", extra={"error": str(exc)[:200]})
            return
        with self._index_lock:
            self._stale |= {k for k in keys if upstream_path(k).startswith("/meta/")}

    async def _member_row(self, account: str, path: str, ttl: int) -> tuple[str, float | None, dict[str, Any]]:
        """A member's read of ``path`` (PT-88): the row it came from, that row's stamp (None: its write is still
        landing) and the payload. Its own row first, served at any age and refreshed into itself past ``ttl``; then,
        for a household title, the shared row (``_household``); else its own fetch into its own row, which fails as a
        cold read fails. Nothing another member's request reads is written, refreshed or reordered, except the
        household titles' shared rows, as before PT-88."""
        own = member_key(account, path)
        row = await asyncio.to_thread(self._read_cache, own)
        if row is not None:
            if row["fetched_at"] <= time.time() - ttl:
                self._refresh(path, row, own)
            return own, float(row["fetched_at"]), dict(json.loads(row["payload"]))
        if self._household(path):
            row = await asyncio.to_thread(self._read_cache, path)
            if row is not None:
                if row["fetched_at"] <= time.time() - ttl:
                    self._refresh(path, row)
                return path, float(row["fetched_at"]), dict(json.loads(row["payload"]))
            payload = await asyncio.shield(self._refresh(path, None))
            return path, await asyncio.to_thread(self._read_stamp, path), payload
        payload = await asyncio.shield(self._refresh(path, None, own))
        return own, await asyncio.to_thread(self._read_stamp, own), payload

    async def _get(self, path: str, ttl: int, account: str | None = None) -> dict[str, Any]:
        if account is not None:
            return (await self._member_row(account, path, ttl))[2]
        row = await asyncio.to_thread(self._read_cache, path)
        if row is not None and row["fetched_at"] > time.time() - ttl:
            return dict(json.loads(row["payload"]))
        if row is not None:
            self._refresh(path, row)
            return dict(json.loads(row["payload"]))
        return await asyncio.shield(self._refresh(path, row))

    async def _fetch(self, path: str, row: Any, key: str | None = None) -> dict[str, Any]:
        """``path`` from upstream, stored in the row ``key`` (default: the shared row); on failure ``row``'s payload."""
        generation = self._member_generation(key or path)  # before the wait: forgotten meanwhile, nothing is written
        base = CATALOGS_URL if path.startswith("/catalog/") and "search=" not in path else BASE_URL
        started, status = time.monotonic(), None
        try:
            url, content = httpx.URL(base + path), bytearray()
            async with self._limit:
                for hop in (0, 1):
                    async with self.http.stream("GET", url, follow_redirects=False) as response:
                        status = response.status_code
                        if hop == 0 and response.status_code in REDIRECTS:
                            url = cinemeta_redirect(url, response.headers.get("location", ""))
                            continue
                        if path.startswith("/meta/") and (response.status_code == 404 or (
                                # Cinemeta's answer for no such title: cinemeta-live bounces to /movie/<id>.json.
                                response.status_code in REDIRECTS
                                and url.join(response.headers.get("location", "")).path == path[len("/meta"):])):
                            raise TitleNotFound("Static’s catalog has no details for this title yet.")
                        if response.status_code != 200:
                            raise ProviderError("Movie catalog is temporarily unavailable")
                        async for chunk in response.aiter_bytes():
                            content.extend(chunk)
                            if len(content) > 4 * 1024 * 1024:
                                raise Unusable("Movie catalog response exceeded the size limit", "too_large")
                    break
            payload = json.loads(content)
            if not isinstance(payload, dict):
                raise Unusable("Movie catalog returned an invalid response", "invalid")
            if browse_first_page(path) and not payload.get("metas") and not self.lists_may_be_empty:
                # The first page of a popular list is never empty (a 200 with nothing in it is Cinemeta failing):
                # never kept for BROWSE_TTL as an empty Browse.
                raise Unusable("Movie catalog returned an empty list", "empty")
            if path.startswith("/catalog/") and isinstance(payload.get("metas"), list):
                # A page of popular shows carries every episode (600 KB per 50 shows); no list ever shows them.
                payload["metas"] = [lean_meta(m, episodes=False) if isinstance(m, dict) else m
                                    for m in payload["metas"]]
            elif isinstance(payload.get("meta"), dict):
                payload["meta"] = lean_meta(payload["meta"])
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, ProviderError) as exc:
            if not isinstance(exc, TitleNotFound):  # "no such title" is Cinemeta's answer, not a failure
                # Day 28 (docs/SECURITY.md "Day 28: why a fetch failed"): why, from where, for which kind of path and
                # after how long; never the path itself, which holds the search words or the title's id.
                why = exc.why if isinstance(exc, Unusable) else "invalid" if isinstance(exc, ValueError) else (
                    fetch_failure(exc, status))
                log.warning("catalog fetch failed", extra={
                    "provider": urlsplit(base).hostname, "path_kind": path_kind(path), "error_type": why,
                    "status": status, "elapsed_ms": round((time.monotonic() - started) * 1000),
                    "stored": row is not None})
            if row is not None:
                return dict(json.loads(row["payload"]))
            if isinstance(exc, TitleNotFound):
                raise
            raise ProviderError("Movie catalog is unavailable. Your watchlist and local library still work.") from exc
        # The fetched data is the answer whatever happens to the cache write: waited for briefly (so the next read
        # usually finds the row), then left to finish in the background.
        write = asyncio.ensure_future(asyncio.to_thread(self._write_cache, key or path, payload, generation))
        self._writes.add(write)
        write.add_done_callback(self._write_done)
        with contextlib.suppress(asyncio.TimeoutError, sqlite3.Error):  # a failure is logged by _write_done
            await asyncio.wait_for(asyncio.shield(write), CACHE_WRITE_WAIT)
        return payload

    def _write_done(self, write: asyncio.Future[None]) -> None:
        self._writes.discard(write)
        if not write.cancelled() and (exc := write.exception()) is not None:
            log.warning("metadata cache write skipped", extra={"error": str(exc)[:200]})

    def _member_generation(self, key: str) -> tuple[int, int] | None:
        """For a member's row, how often its account (and every account) has been forgotten; None for a shared row."""
        if not key.startswith(MEMBER_PREFIX):
            return None
        return self._epoch, self._generation.get(key[len(MEMBER_PREFIX):].split("\x1f", 1)[0], 0)

    def _write_cache(self, path: str, payload: dict[str, Any], generation: tuple[int, int] | None = None) -> None:
        """Store one upstream answer (blocking), then trim. The write is its own short transaction: BEGIN IMMEDIATE
        waits for the lock (busy timeout), so the lock is held only for the upsert itself. ``generation``: the
        member row's when its fetch began; if the account was forgotten since, nothing is written (PT-88 round 3).
        The check and the upsert hold the generation lock, which forget_account takes before it deletes."""
        body = json.dumps(payload, separators=(",", ":"))
        with self._generation_lock if generation is not None else contextlib.nullcontext():
            if generation is not None and self._member_generation(path) != generation:
                return
            with self.db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT INTO entertainment_cache(key,payload,fetched_at) VALUES(?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET payload=excluded.payload,fetched_at=excluded.fetched_at",
                    (path, body, time.time()),
                )
                conn.execute("COMMIT")
        if upstream_path(path).startswith("/meta/"):
            with self._index_lock:
                self._stale.add(path)
        try:
            self._trim(path)
        except sqlite3.Error as exc:  # the row is stored; the next write trims
            log.warning("metadata cache trim skipped", extra={"error": str(exc)[:200]})

    def _trim(self, written: str = "") -> None:
        """Keep each budget's newest rows (blocking). Browse pages and searches (many keys) trim only among
        themselves, titles among titles, and each member's own rows (``written``'s member) among its own (PT-88: one
        member's lookups never evict another's). The counts and the oldest rows come from indexes (no table reads,
        no lock); nothing is locked unless a budget is exceeded, and then only TRIM_BATCH deletes at a time."""
        meta_range = "key >= '/meta/' AND key < '/meta0'"  # LIKE '/meta/%' on the primary-key index
        members = f"key >= '{MEMBER_PREFIX}' AND key < '{chr(ord(MEMBER_PREFIX) + 1)}'"
        with self.db.connect() as conn:
            victims: list[tuple[str, float]] = []
            if written.startswith(MEMBER_PREFIX):
                low = written.split("\x1f", 1)[0] + "\x1f"
                high = low[:-1] + "\x20"
                own = "key >= ? AND key < ?"
                over = conn.execute(f"SELECT count(*) FROM entertainment_cache WHERE {own}",  # noqa: S608
                                    (low, high)).fetchone()[0] - MEMBER_ROWS
                if over > 0:
                    victims += [(r[0], r[1]) for r in conn.execute(
                        f"SELECT key, fetched_at FROM entertainment_cache WHERE {own} "  # noqa: S608
                        "ORDER BY fetched_at LIMIT ?", (low, high, over))]
            shared = f"SELECT count(*) FROM entertainment_cache WHERE NOT ({members})"  # noqa: S608
            total = conn.execute(shared).fetchone()[0]
            metas = conn.execute(f"SELECT count(*) FROM entertainment_cache WHERE {meta_range}").fetchone()[0]  # noqa: S608
            for meta, over in ((1, metas - CACHE_ROWS_META), (0, total - metas - CACHE_ROWS_OTHER)):
                if over > 0:
                    victims += [(r[0], r[1]) for r in conn.execute(
                        f"SELECT key, fetched_at FROM entertainment_cache WHERE ({meta_range}) = ? "  # noqa: S608
                        f"AND NOT ({members}) ORDER BY fetched_at LIMIT ?", (meta, over))]
            for start in range(0, len(victims), TRIM_BATCH):
                conn.execute("BEGIN IMMEDIATE")
                # fetched_at too: a row rewritten since it was picked is the newest now, and stays.
                conn.executemany("DELETE FROM entertainment_cache WHERE key=? AND fetched_at=?",
                                 victims[start:start + TRIM_BATCH])
                conn.execute("COMMIT")
        gone = {key for key, _ in victims if upstream_path(key).startswith("/meta/")}
        if gone:
            with self._index_lock:
                self._stale |= gone

    def cached_titles(self, account: str | None = None) -> list[Title]:
        """Every title in the metadata cache (blocking), once each: the shared rows, and ``account``'s own rows when
        given (the answer is for that member: its Continue watching, Downloads, recommendations). Never another
        member's (PT-88b: what one member opened changed another's library matches and download names). The first
        call parses the whole cache; later calls re-read only the rows _write_cache changed since."""
        self._load_art()
        with self._index_lock:
            if self._index is not None and not self._stale:
                return unique_titles(self._index, account)
            keys = sorted(self._stale) if self._index is not None else None
            with self.db.connect() as conn:
                if keys is None:
                    every = ("SELECT key,payload FROM entertainment_cache WHERE key LIKE '/meta/%' OR (key >= ? "
                             "AND key < ? AND instr(key, ?) > 0)")
                    rows = conn.execute(every, (MEMBER_PREFIX, chr(ord(MEMBER_PREFIX) + 1), "\x1f/meta/")).fetchall()
                else:
                    one = "SELECT key,payload FROM entertainment_cache WHERE key=?"
                    rows = [row for key in keys if (row := conn.execute(one, (key,)).fetchone()) is not None]
            index = {} if self._index is None else self._index
            for key in keys or []:
                index.pop(key, None)
            for row in rows:
                kind: TitleKind = "series" if upstream_path(row["key"]).startswith("/meta/series/") else "movie"
                try:
                    raw = json.loads(row["payload"]).get("meta")
                    if isinstance(raw, dict) and (title := self._normal(raw, kind)):
                        index[row["key"]] = title
                except (ValueError, TypeError, AttributeError):
                    continue
            # Writes mark keys only after they commit, and wait for this lock: none is lost in between.
            self._index, self._stale = index, set()
            return unique_titles(index, account)

    @staticmethod
    def _page_path(kind: TitleKind, genre: str, index: int) -> str:
        """Cinemeta's popular list (``top``), page ``index``; the same cache key popular() uses for a genre."""
        extras = "&".join(p for p in (genre and "genre=" + quote(genre, safe=""),
                                      index and f"skip={index * BROWSE_PAGE}") if p)
        return f"/catalog/{kind}/top{'/' + extras if extras else ''}.json"

    def _parse_page(self, kind: TitleKind, payload: Any) -> tuple[list[Title], int]:
        """A popular page's titles without episodes, and how many metas upstream sent (blocking: a worker thread)."""
        if isinstance(payload, str | bytes):
            payload = json.loads(payload)
        metas = payload.get("metas") if isinstance(payload, dict) else None
        metas = metas if isinstance(metas, list) else []
        lean = ({k: v for k, v in m.items() if k != "videos"} for m in metas[:BROWSE_PAGE * 2] if isinstance(m, dict))
        titles = [t for raw in lean if (t := self._normal(raw, kind)) is not None]
        return titles, len(metas)

    async def _catalog_page(self, kind: TitleKind, genre: str, index: int) -> tuple[list[Title], int]:
        """One popular page. Only a page never fetched waits on Cinemeta; a page past BROWSE_TTL is answered as it
        is and refetched in the background. Raises ProviderError when a never-fetched page can't be had."""
        path = self._page_path(kind, genre, index)
        kept = self._pages.get(path)
        if kept is None:
            row = await asyncio.to_thread(self._read_cache, path)
            if row is None:
                if self._page_failed.get(path, 0) > time.time():
                    raise ProviderError("Movie catalog is unavailable. Your watchlist and local library still work.")
                try:
                    payload: Any = await asyncio.shield(self._refresh(path, None))
                except ProviderError:
                    now = time.time()
                    self._page_failed = {p: t for p, t in self._page_failed.items() if t > now}
                    self._page_failed[path] = now + BROWSE_RETRY
                    raise
                self._page_failed.pop(path, None)
                fetched = time.time()
            else:
                payload, fetched = row["payload"], float(row["fetched_at"])
            titles, count = await asyncio.to_thread(self._parse_page, kind, payload)
            kept = (fetched, titles, count)
            self._keep_page(path, kept)
        else:
            self._pages.move_to_end(path)
        if kept[0] <= time.time() - BROWSE_TTL:
            self._revalidate(kind, path)
        return kept[1], kept[2]

    def _keep_page(self, path: str, entry: tuple[float, list[Title], int]) -> None:
        self._pages[path] = entry
        self._pages.move_to_end(path)
        while len(self._pages) > BROWSE_PAGES_KEPT:
            self._pages.popitem(last=False)

    def _revalidate(self, kind: TitleKind, path: str) -> None:
        """Refetch a stale page in the background; while Cinemeta fails, at most once per BROWSE_RETRY."""
        now = time.time()
        if path in self._refreshes or path in self._revalidating or self._page_retry.get(path, 0) > now:
            return
        self._page_retry[path] = now + BROWSE_RETRY
        if len(self._page_retry) > 4 * BROWSE_PAGES_KEPT:
            self._page_retry = {p: t for p, t in self._page_retry.items() if t > now}

        async def run() -> None:
            row = await asyncio.to_thread(self._read_cache, path)
            payload = await self._refresh(path, row)  # on failure: the old payload, and the row keeps its age
            stamp = await asyncio.to_thread(self._read_stamp, path)
            if stamp is not None and stamp > time.time() - BROWSE_TTL:
                self._keep_page(path, (stamp, *await asyncio.to_thread(self._parse_page, kind, payload)))

        def done(task: asyncio.Task[None]) -> None:
            if self._revalidating.get(path) is task:
                del self._revalidating[path]
            if not task.cancelled():
                task.exception()  # retrieve background failures

        task = asyncio.create_task(run())
        self._revalidating[path] = task
        task.add_done_callback(done)

    async def warm(self) -> None:
        """Startup (a background task, so readiness never waits on it): page 0 of popular films and shows, the
        default Browse, filled if never fetched and refetched if past BROWSE_TTL, one fetch at a time. A cached
        fresh page is only parsed into memory. Cinemeta failing ends the warm-up there; the failure is remembered
        as usual (_page_failed / BROWSE_RETRY), so Browse doesn't wait on it either."""
        await asyncio.sleep(WARM_DELAY)
        kinds: tuple[TitleKind, ...] = ("movie", "series")
        for kind in kinds:
            path = self._page_path(kind, "", 0)
            try:
                started = time.monotonic()
                await self._catalog_page(kind, "", 0)  # fills a never-fetched page; starts a stale page's refetch
                task = self._revalidating.get(path)
                if task is not None:
                    await task  # the stale page's refetch: wait for it before the next kind's
                    stamp = await asyncio.to_thread(self._read_stamp, path)
                    if stamp is None or stamp <= time.time() - BROWSE_TTL:
                        raise ProviderError("Movie catalog is unavailable")  # the refetch failed: still stale
                log.info("browse warmed", extra={"kind": kind, "seconds": round(time.monotonic() - started, 2)})
            except Exception as exc:  # noqa: BLE001 - a warm-up only logs; cancellation (shutdown) still propagates
                log.info("browse warm-up stopped: movie catalog unavailable", extra={"kind": kind, "error": str(exc)})
                return

    async def _popular_titles(self, kind: TitleKind, genre: str, need: int) -> tuple[list[Title], bool, list[str]]:
        """At least ``need`` popular titles in Cinemeta's order when it has them (adult titles and repeated ids left
        out), whether more remain upstream, and errors. The pages a request needs are asked for together."""
        seen: set[str] = set()
        titles: list[Title] = []
        errors: list[str] = []
        last_page = math.ceil(BROWSE_LIMIT / BROWSE_PAGE)
        index, ended = 0, False
        batch = max(1, math.ceil(need / BROWSE_PAGE))
        while len(titles) < need and not ended and index < last_page:
            upto = min(last_page, index + batch)
            pages = await asyncio.gather(*(self._catalog_page(kind, genre, i) for i in range(index, upto)),
                                         return_exceptions=True)
            for offset, page in enumerate(pages):
                if isinstance(page, BaseException):
                    if index + offset == 0:  # nothing at all: browse() falls back to the editorial list
                        if isinstance(page, ProviderError | asyncio.CancelledError):
                            raise page
                        raise ProviderError("Movie catalog returned an invalid response") from page
                    errors.append("More titles couldn’t be loaded. Try again shortly.")
                    ended = True
                    break
                found, count = page
                for t in found:
                    if not t.adult and t.id not in seen:
                        seen.add(t.id)
                        titles.append(t)
                if count < BROWSE_PAGE // 2:
                    # Cinemeta's list ends here. Not at any short page: pages in the middle hold 48 (live, 2026-11-21).
                    ended = True
                    break
            index, batch = upto, 1  # fewer than hoped (adult titles, repeats): one more page at a time
        return titles, not ended and index < last_page, errors

    async def popular(self, kind: TitleKind, genre: str, skip: int = 0) -> list[Title]:
        """Cinemeta's popular titles in one genre (full metadata), cached for a day."""
        extras = "genre=" + quote(genre, safe="") + (f"&skip={skip}" if skip else "")
        payload = await self._get(f"/catalog/{kind}/top/{extras}.json", 86400)
        return [
            t
            for raw in payload.get("metas", [])[:200]
            if isinstance(raw, dict) and (t := self._normal(raw, kind)) is not None
        ]

    async def detail(self, kind: TitleKind, identity: str, account: str | None = None) -> Title:
        """One title, cached for a day like _get(). A title sheet asks for the same show up to three times;
        the parsed title is reused for as long as its cache row is unchanged (same fetched_at). ``account``: the
        asking member's, answered from its own caches only (PT-88, ``_member_detail``)."""
        if account is not None:
            return await self._member_detail(kind, identity, account)
        path = f"/meta/{kind}/{identity}.json"
        known = self._details.get(path)
        if known is not None:
            # Fresh and unchanged: skip copying the payload out of SQLite as well.
            stamp = await asyncio.to_thread(self._read_stamp, path)
            if stamp == known[0] and stamp > time.time() - DETAIL_TTL:
                # Other lookups ran during the await and may have evicted this entry: put it back, never
                # move_to_end() a key that is gone (that KeyError dropped Browse titles).
                self._remember(path, known)
                return known[1]
        row = await asyncio.to_thread(self._read_cache, path)
        if row is None:
            return self._parse_detail(kind, identity, await asyncio.shield(self._refresh(path, row)))
        if row["fetched_at"] <= time.time() - DETAIL_TTL:
            self._refresh(path, row)  # answer from the cache now; the refresh replaces the row
        known = self._details.get(path)
        if known is not None and known[0] == row["fetched_at"]:
            self._remember(path, known)
            return known[1]
        title = self._parse_detail(kind, identity, json.loads(row["payload"]))
        self._remember(path, (row["fetched_at"], title))
        return title

    async def _member_detail(self, kind: TitleKind, identity: str, account: str) -> Title:
        """One title for one member (PT-88): from its own parsed titles while the row they came from is unchanged and
        fresh, else from ``_member_row``, parsed and kept in its own ``Member``. Another member's asks never change
        what this one parses, keeps or evicts."""
        path = f"/meta/{kind}/{identity}.json"
        member = self._member(account)
        known = member.details.get(path)
        if known is not None:
            stamp = await asyncio.to_thread(self._read_stamp, known[0])
            if stamp == known[1] and stamp > time.time() - DETAIL_TTL:
                member.remember(path, known)
                return known[2]
        try:
            key, stamp, payload = await self._member_row(account, path, DETAIL_TTL)
        except TitleNotFound:
            raise
        except ProviderError:
            # Cinemeta down and no row of its own: a title it saved to My List answers as it saved it (PT-88b).
            if (saved := await asyncio.to_thread(self._my_list, account, kind, identity)) is not None:
                return saved
            raise
        known = member.details.get(path)  # another ask of the same sheet may have kept it meanwhile
        if known is not None and stamp is not None and (known[0], known[1]) == (key, stamp):
            member.remember(path, known)
            return known[2]
        title = self._parse_detail(kind, identity, payload)
        if stamp is not None:
            member.remember(path, (key, stamp, title))
        return title

    def _remember(self, path: str, entry: tuple[float, Title]) -> None:
        """Insert or refresh one parsed title as most recent, then evict by count and by episodes held.
        Synchronous, so no other lookup can interleave with the bookkeeping."""
        previous = self._details.pop(path, None)
        if previous is not None:
            self._detail_episodes -= len(previous[1].episodes)
        self._details[path] = entry
        self._detail_episodes += len(entry[1].episodes)
        while len(self._details) > 1 and (
            len(self._details) > DETAILS_KEPT or self._detail_episodes > EPISODES_KEPT
        ):
            _, (_, evicted) = self._details.popitem(last=False)
            self._detail_episodes -= len(evicted.episodes)

    async def _browse_title(self, kind: TitleKind, identity: str, fetch: bool = True) -> Title | None:
        """One Browse title. On any failure fall back to its cached row (whatever its age), then to the last good
        answer, so totals and pages stay the same from one request to the next. A failed lookup is not tried again
        for BROWSE_RETRY (round 5); ``fetch`` False answers from what is cached only."""
        path = f"/meta/{kind}/{identity}.json"
        title = None
        if fetch and self._detail_failed.get(path, 0) <= time.time():
            try:
                title = await self.detail(kind, identity)
                self._detail_failed.pop(path, None)
            except Exception:  # noqa: BLE001 - every failure has the same fallback; cancellation still propagates
                now = time.time()
                if len(self._detail_failed) > 4 * len(MOVIES + SERIES):
                    self._detail_failed = {p: t for p, t in self._detail_failed.items() if t > now}
                self._detail_failed[path] = now + BROWSE_RETRY
        if title is None:
            with contextlib.suppress(Exception):
                row = await asyncio.to_thread(self._read_cache, path)
                if row is not None:
                    title = self._parse_detail(kind, identity, json.loads(row["payload"]))
            title = title or self._browsed.get(path)
        if title is not None:
            # Browse never sends episodes; keeping them here would pin every show's episode list in memory.
            self._browsed[path] = title if not title.episodes else title.model_copy(update={"episodes": []})
        return title

    async def _namesakes(self, search: asyncio.Future[dict[str, Any]] | None, kind: TitleKind) -> set[str]:
        """Names (same_name) in the ``kind`` results of the same search, or nothing if they aren't in by
        NAMESAKE_SECONDS: the 1974 film "Planet Earth" is alone among films, yet the BBC series shares its name."""
        if search is None:
            return set()
        await asyncio.wait({search}, timeout=NAMESAKE_SECONDS)
        if not search.done() or search.cancelled() or search.exception() is not None:
            return set()
        return {
            same_name(t.title)
            for raw in search.result().get("metas", [])[:500]
            if isinstance(raw, dict) and (t := self._normal(raw, kind)) is not None and not t.adult
        }

    async def _disambiguate(
        self, kind: TitleKind, titles: list[Title], elsewhere: set[str] | None = None, query: str = "",
        account: str | None = None, bundled: set[str] | None = None,
    ) -> tuple[list[Title], dict[str, str]]:
        """Full metadata for search results that share a name, with each other or with a result of the other kind
        (``elsewhere``; search previews carry no genres or description), bounded to DISAMBIGUATE_LOOKUPS titles
        and DISAMBIGUATE_SECONDS; stubs move behind real titles. With the ``query``, a result whose full name
        matches it less well than its preview's moves back among the matches of its name's kind (match()).
        ``bundled`` (#108, browse()'s _known() films) are never looked up and twin nothing: the bundled data has
        their year, so they're told apart by it (disambiguator()) and "saw" costs Saw (2004) no lookup either."""
        bundled = bundled or set()
        groups: dict[str, list[Title]] = {}
        for t in titles:
            if t.id not in bundled:
                groups.setdefault(same_name(t.title), []).append(t)

        def twinned(name: str) -> bool:
            return len(groups.get(name, ())) > 1 or name in (elsewhere or ())

        shared = [t for name, group in groups.items() if twinned(name) for t in group][:DISAMBIGUATE_LOOKUPS]
        if not shared:
            return titles, {}
        jobs = [asyncio.ensure_future(self.detail(kind, t.id, account)) for t in shared]
        for job in jobs:
            job.add_done_callback(lambda j: j.cancelled() or j.exception())  # retrieve late failures
        await asyncio.wait(jobs, timeout=DISAMBIGUATE_SECONDS)  # unfinished lookups carry on and fill the cache
        full = {
            t.id: job.result() for t, job in zip(shared, jobs, strict=True)
            if job.done() and not job.cancelled() and job.exception() is None
        }
        merged = [full.get(t.id, t) for t in titles]
        merged = [t for t in merged if not t.adult]

        def stub(t: Title) -> bool:
            return t.id in full and not (t.description or t.genres or t.rating)

        # The preview "The Office Party" (1976) is "Julefrokosten" in full: ranked as a prefix match of "the office", it
        # was the third film shown for "teh office" (day 2, F7). Stable: match order and relevance otherwise kept.
        merged.sort(key=lambda t: (stub(t), MATCH_ORDER[match(t, query)] if query else 0))
        # A detail's name can differ from its search preview's, so a name that isn't a group key has no twin.
        return merged, {t.id: disambiguator(t) for t in merged if t.id not in bundled and twinned(same_name(t.title))}

    def _parse_detail(self, kind: TitleKind, identity: str, payload: Any) -> Title:
        raw = payload.get("meta") if isinstance(payload, dict) else None
        title = self._normal(raw, kind) if isinstance(raw, dict) else None
        if title is None or title.id != identity:
            raise TitleNotFound("Static’s catalog has no details for this title yet.")
        return title

    async def browse(
        self, kind: TitleKind, query: str, genre: str, skip: int, sort: str = "default", disambiguate: bool = False,
        respell: bool = True, account: str | None = None, preferred: str | None = None,
    ) -> dict[str, Any]:
        """One page of Browse or catalog search. ``disambiguate`` (the API's callers) looks up the full metadata of
        same-name results, sends those with no description, genres or rating (stubs) after the real ones, and gives
        each a ``disambiguator`` ("Planet Earth" matched a dozen titles nobody could tell apart: owner report).
        ``respell`` false (suggestions while typing): never retry a respelled query (_respell). ``account``: the
        searching member's, whose searches and titles come from its own caches (PT-88, ``_member_row``)."""
        errors: list[str] = []
        upstream_more = False  # Browse: Cinemeta's popular list goes on past the titles read so far
        corrected = ""  # the respelled query these results are for, when the typed one found nothing (_respell)
        wanted_genre = genre
        other: asyncio.Future[dict[str, Any]] | None = None
        twin: TitleKind = "series" if kind == "movie" else "movie"
        bundled: set[str] = set()  # #108: the ids _known() added, which the search itself didn't return
        if query:
            extras = "search=" + quote(query, safe="")
            if disambiguate:
                # The other kind's results, for namesakes across kinds; shared with web's own request for them.
                other = asyncio.ensure_future(self._get(f"/catalog/{twin}/top/{extras}.json", 1800, account))
                other.add_done_callback(lambda j: j.cancelled() or j.exception())  # retrieve failures
            # Cinemeta search returns a small relevance-ranked result set. Paginate locally.
            payload = await self._get(f"/catalog/{kind}/top/{extras}.json", 1800, account)
            titles = [
                t
                for raw in payload.get("metas", [])[:500]
                if isinstance(raw, dict) and (t := self._normal(raw, kind)) is not None
            ]
            # #108: the bundled films its search leaves out, from memory (never a wait); after its own, which win.
            known = self._known(kind, query, titles, disambiguate)
            titles += known
            bundled.update(t.id for t in known)
            # Review of #355 (docs/PLAY-NOW.md "Day 30: clean suggestions"): not while the other kind found a title
            # named like what was typed (a show with no films: Movies respelled "pondly" as "pond" and the page
            # headlined that above TV Shows' exact show). Its other titles don't count: "the ofice" finds ice titles
            # in both kinds and is still "the office" (round 3). The same wait as its namesakes' below
            # (NAMESAKE_SECONDS), asked only when a respell may follow.
            if respell and not known and not any(match(t, query) for t in titles if not t.adult) and not named_like(
                    await self._namesakes(other, twin), query) and (
                    retry := await self._respell(kind, query, titles, account, preferred)) is not None:
                query, titles = retry
                known = self._known(kind, query, titles, disambiguate)
                titles += known
                bundled.update(t.id for t in known)
                corrected = query
                if disambiguate:
                    extras = "search=" + quote(query, safe="")
                    other = asyncio.ensure_future(self._get(f"/catalog/{twin}/top/{extras}.json", 1800, account))
                    other.add_done_callback(lambda j: j.cancelled() or j.exception())
        else:
            try:
                # Popular titles, paged from Cinemeta (round 4). A sorted Browse ranks a fixed pool, so its pages
                # never overlap; the default order needs only the titles up to this page (and one more for has_more).
                need = SORT_POOL if sort != "default" else skip + 25
                titles, upstream_more, errors = await self._popular_titles(kind, genre, need)
                if sort != "default":
                    titles, upstream_more = titles[:SORT_POOL], False
                wanted_genre = ""  # Cinemeta's list for that genre: no local genre filter below
            except ProviderError:
                titles, upstream_more = await self._editorial(kind, errors), False
        if query and (genre or sort == "rating"):
            # Search previews don't always carry genre/rating metadata.
            enriched = await asyncio.gather(*(self.detail(kind, t.id, account) for t in titles[:50]),
                                            return_exceptions=True)
            # A failed enrichment keeps the search preview rather than dropping the result.
            titles = [e if isinstance(e, Title) else t for t, e in zip(titles[:50], enriched, strict=True)]
        # Family safety and duplicate cards (round-2 audit): no adult titles, one card per IMDb id.
        unique: dict[str, Title] = {}
        for t in titles:
            if not t.adult:
                unique.setdefault(t.id, t)
        titles = list(unique.values())
        matches: dict[str, str | None] = {}
        if query:
            # Exact names first, then names that start with the query, then the rest; Cinemeta's relevance order
            # within each (QA 2026-11-21: "Escape from Planet Earth" ranked above the film "Planet Earth").
            matches = {t.id: match(t, query) for t in titles}
            titles.sort(key=lambda t: MATCH_ORDER[matches[t.id]])
        labels: dict[str, str] = {}
        if disambiguate and query:
            titles, labels = await self._disambiguate(kind, titles, await self._namesakes(other, twin), query,
                                                       account, bundled)
            matches = {t.id: match(t, query) for t in titles}  # the names shown, after any full-metadata rename
            titles = by_standing(titles, matches)
        if wanted_genre:
            titles = [t for t in titles if wanted_genre.casefold() in {g.casefold() for g in t.genres}]
        if sort == "title":
            titles.sort(key=lambda t: t.title.casefold())
        elif sort == "year":
            titles.sort(key=lambda t: t.year[:4], reverse=True)
        elif sort == "rating":

            def rating(title: Title) -> float:
                try:
                    return float(title.rating)
                except ValueError:
                    return 0

            titles.sort(key=rating, reverse=True)
        return {
            "items": [
                {**t.model_dump(exclude={"episodes"}), "episodes": [], "disambiguator": labels.get(t.id),
                 "match": matches.get(t.id)}
                for t in titles[skip : skip + 24]
            ],
            "has_more": (upstream_more or len(titles) > skip + 24) and skip + 24 <= BROWSE_MAX_SKIP,
            # Popular lists are open-ended: total then counts the titles read so far, and total_exact is false.
            "total": len(titles),
            "total_exact": not upstream_more,
            "errors": errors,
            "corrected": corrected or None,
        }

    def _known(self, kind: TitleKind, query: str, found: list[Title], namesakes: bool) -> list[Title]:
        """#108: the bundled films named ``query`` (known_named()), as previews with the admin's artwork marks, for
        browse() to add after the search's own. Left out when the search ``found`` the film itself: its id, or its
        name and year under another id. With ``namesakes`` (the search page, which tells same-name titles apart) a
        namesake of another year joins too: Cinemeta's search answers "A Trip to the Moon" with three films of that
        name (2017, 2021, 2021) and never the 1902 one (lead, #919). Without it (the library's and the player's
        name resolvers, which want the one film of a name) it doesn't: a yearless "Saw.mkv" stays Saw (2004), never
        two "Saw" films and no answer (review of #919)."""
        if kind != "movie":
            return []
        own = {t.id for t in found} | {(same_name(t.title), t.year[:4]) for t in found}
        names = {same_name(t.title) for t in found if not t.adult}
        return [t for raw in known_named(query) if (t := self._normal(raw, kind)) is not None
                and t.id not in own and (same_name(t.title), t.year[:4]) not in own
                and (namesakes or same_name(t.title) not in names)]

    async def _respell(self, kind: TitleKind, query: str, titles: list[Title],
                       account: str | None = None, preferred: str | None = None) -> tuple[str, list[Title]] | None:
        """The results of ``query`` respelled (respelled()), when none of ``titles`` is named like what was typed
        and the respelled search finds a title named like the fix (or anything, where the typed one found nothing).
        One more Cinemeta search at most, cached like any other; a failed one keeps the typed results."""
        found = [t for t in titles if not t.adult]
        if any(match(t, query) for t in found):
            return None
        known: Counter[str] = Counter({w: 50 for w in COMMON_WORDS})
        pages = [page for _, page, _ in self._pages.values()]
        # A member's own title sheets only (PT-88): another's would respell a search into what they opened.
        sheets = ((t for _, _, t in self._member(account).details.values()) if account is not None
                  else (t for _, t in self._details.values()))
        for t in itertools.chain(found, *pages, sheets, self._browsed.values()):
            known.update(set(words(t.title)))
        # A word still being typed ("brea" for Breaking Bad, "lass" for Ted Lasso) is not a misspelling: when a result
        # has a word starting with the last one typed, that word stays (day-1 review: "lass" became "last" and
        # swapped Ted Lasso for The Last of Us).
        last = "".join(words(query.split()[-1])) if query.split() else ""
        keep_last = bool(last) and any(w.startswith(last) for t in found for w in words(t.title))
        # A whole title this member saw outweighs the most common isolated word. This
        # uses the same single retry and the same literal, namesake and prefix guards.
        if keep_last:
            preferred = None
        fixed = preferred or respelled(query, known, keep_last=keep_last)
        if fixed is None:
            return None
        try:
            payload = await self._get(f"/catalog/{kind}/top/search={quote(fixed, safe='')}.json", 1800, account)
        except ProviderError:
            return None
        again = [t for raw in payload.get("metas", [])[:500]
                 if isinstance(raw, dict) and (t := self._normal(raw, kind)) is not None]
        if preferred:
            return (fixed, again) if any(match(t, fixed) == "exact" for t in again if not t.adult) else None
        if any(match(t, fixed) for t in again if not t.adult) or (again and not found):
            return fixed, again
        return None

    async def _editorial(self, kind: TitleKind, errors: list[str]) -> list[Title]:
        """The fixed editorial list, for when Cinemeta's popular list can't be had at all (offline fallback).

        Answers with what it has EDITORIAL_SECONDS after its first lookup ends (round 5). Lookups still running
        then carry on in the background and fill the cache; until each ends, later fallbacks answer that title from
        what is cached instead of waiting on it again. A failed lookup is not retried for BROWSE_RETRY
        (_browse_title)."""
        identities = MOVIES if kind == "movie" else SERIES
        paths = [f"/meta/{kind}/{identity}.json" for identity in identities]
        jobs = [asyncio.create_task(self._browse_title(kind, identity, fetch=path not in self._editorial_late))
                for identity, path in zip(identities, paths, strict=True)]
        try:
            done, pending = await asyncio.wait(jobs, timeout=EDITORIAL_FIRST, return_when=asyncio.FIRST_COMPLETED)
            if done and pending:
                await asyncio.wait(pending, timeout=EDITORIAL_SECONDS)
        except asyncio.CancelledError:
            for job in jobs:
                job.cancel()
            raise

        def ended(path: str, job: asyncio.Task[Title | None]) -> None:
            self._editorial_late.discard(path)
            self._editorial_jobs.discard(job)
            if not job.cancelled():
                job.exception()  # retrieve background failures

        titles: list[Title] = []
        for path, job in zip(paths, jobs, strict=True):
            if job.done():
                title = None if job.cancelled() or job.exception() is not None else job.result()
            else:
                title = self._browsed.get(path)  # its last good answer, without waiting
                self._editorial_late.add(path)
                self._editorial_jobs.add(job)
                job.add_done_callback(functools.partial(ended, path))
            if title is not None:
                titles.append(title)
        if len(titles) < len(identities):
            errors.append("Some titles could not be loaded. Try again shortly.")
        if not titles:
            raise ProviderError("Movie catalog is unavailable. Your watchlist and local library still work.")
        return titles
