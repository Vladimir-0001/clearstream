"""Cold search: an episode's name in a caption finds its show (docs/COLD-SEARCH.md, bugfinder #100).

Someone has only a clip's caption ("Treehouse of Horror IV", "Dinner Party (S4 E13) I cant breathe") and no show
name. Cinemeta's search knows titles, not episode names, so it found 0 of 15 famous episodes. This index holds the
episode names of the popular shows and the library's shows and answers ``/api/entertainment/episodes`` from memory:

- built in the background (``run``), never by a request: Cinemeta's popular series list (POPULAR_SHOWS, ids only),
  then each show's details, AT_ONCE at a time with a PAUSE after each, outside the catalog cache (its rows are what
  the family opened; a thousand show sheets would push them out). Only list pages and show ids are sent, never
  anything typed. Adult shows are never kept. Rebuilt every REFRESH; a library show that isn't in it yet is added
  within LIBRARY_EVERY;
- kept as one small gzip file in the cache dir (names, numbers, the show's name, year and poster), read at start, so
  it works offline and survives restarts. A fresh install has none until the first build ends (``ready`` false);
- matched (``find``): an episode name as a run of whole words in the caption, a letter off in a long word, "S5 E5",
  "5x05" and "season 5 episode 5" read, hashtags, mentions, links and emoji ignored. A name of one word, or of only
  common words, counts only as the whole caption or with its season and episode. Names several shows share are all
  answered, side by side; the season and episode decide. Overview words are not used (a later PR).

The caller filters by the viewer's ratings (``keep``) before anything is ranked or counted, so a show they may not
see is never answered, counted or hinted at.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
import math
import os
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from app.entertainment import (
    BASE_URL,
    CATALOGS_URL,
    REDIRECTS,
    _one_edit,
    artwork,
    cinemeta_redirect,
    fold,
    is_adult,
    text,
)

log = logging.getLogger(__name__)

FILE_NAME = "episodes.json.gz"
FILE_VERSION = 1
POPULAR_SHOWS = 1200  # Cinemeta's popular series list, the top this many (50 a page)
PAGE = 50
AT_ONCE = 2  # show details fetched at once
PAUSE = 0.4  # seconds after each fetch: about 4 shows a second at most, ~5 min for a full build
REFRESH = 7 * 86400.0
LIBRARY_EVERY = 3600.0
START_DELAY = 90.0  # after startup: the first minute is the server's own warm-ups
RETRY = 6 * 3600.0  # a build that failed (offline) is tried again after this
MAX_BYTES = 8 * 1024 * 1024  # one show's details (The Simpsons: ~900 episodes, about 1.5 MB)
MAX_RESULTS = 6
MAX_QUERY = 300  # characters of a caption read
MIN_SHOWS = 0.5  # a build that got fewer than this share of the shows it had, or of the shows it listed, is short
GIVE_UP = 10  # failed show fetches in a row (no answer, 5xx) that end a pass; a 429 ends it at once
_ID = re.compile(r"tt\d{1,10}")

_STOP_WORDS = (
    "the a an of and in to is it on at for with his her their he she they who him from as by be are that this i im "
    "my me you your we our was were not so lol cant dont its what when where why how all one no yes or but "
    "best ever thing season episode ep part")
STOP = frozenset(_STOP_WORDS.split())
_PLACEHOLDER = re.compile(
    r"^(?:episode|ep|chapter|part|folge|episodio|episodie|capitulo)?\s*#?\s*[\d.\s-]*$|^(?:tba|tbd)$")
_SE = (
    re.compile(r"\bs(?:eason)?\s*(\d{1,2})\s*[^\w\s]?\s*e(?:p(?:isode)?)?\s*(\d{1,3})\b"),
    re.compile(r"\b(\d{1,2})x(\d{1,3})\b"),
)
_NOISE = re.compile(r"https?://\S+|www\.\S+|[#@][^\s#@]+")
_APOSTROPHE = re.compile(r"['’ʼ`´]")
_THOUSANDS = re.compile(r"(?<=\d)[,.](?=\d{3}\b)")
_NON_WORD = re.compile(r"[^a-z0-9]+")
ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9",
         "x": "10", "xi": "11", "xii": "12", "xiii": "13", "xiv": "14", "xv": "15", "xvi": "16", "xvii": "17",
         "xviii": "18", "xix": "19", "xx": "20"}


def name_words(value: str) -> tuple[str, ...]:
    """A name's or caption's words as compared here: folded, apostrophes dropped ("Carter's" is "carters"),
    "20,000" one word, other punctuation and emoji a space."""
    folded = _THOUSANDS.sub("", _APOSTROPHE.sub("", fold(value)))
    return tuple(_NON_WORD.sub(" ", folded).split())


def _same(a: str, b: str) -> bool:
    """One caption word against one name word: equal, or a Roman numeral and its number ("IV" and "4")."""
    return a == b or ROMAN.get(a) == b or ROMAN.get(b) == a


@dataclass(slots=True)
class Caption:
    """What was read from a caption: its words (season/episode, links and tags taken out) and the S/E given."""

    words: tuple[str, ...]
    season: int | None = None
    episode: int | None = None


def read_caption(query: str) -> Caption:
    raw = _NOISE.sub(" ", fold(query[:MAX_QUERY]))
    season = episode = None
    for pattern in _SE:
        if m := pattern.search(raw):
            season, episode = int(m[1]), int(m[2])
            raw = raw[: m.start()] + " " + raw[m.end():]
            break
    return Caption(name_words(raw), season, episode)


@dataclass(slots=True)
class Show:
    id: str
    name: str
    year: str
    poster: str | None
    rank: int  # its place in the popular list (a library show not in it: POPULAR_SHOWS)
    words: tuple[str, ...] = ()


@dataclass(slots=True)
class Hit:
    episode: int  # index into the episode arrays
    score: float
    exact: bool  # the caption (without S/E and the show's name) is the episode's name
    se: bool  # the season and episode given are this episode's
    typos: int = 0


@dataclass
class _Built:
    """The index's in-memory form, made in a worker thread and swapped in whole."""

    shows: list[Show] = field(default_factory=list)
    show_of: list[int] = field(default_factory=list)  # per episode: index into shows
    numbers: list[tuple[int, int]] = field(default_factory=list)  # per episode: (season, episode)
    names: list[str] = field(default_factory=list)  # per episode: its name as shown
    words: list[tuple[str, ...]] = field(default_factory=list)  # per episode: name_words(name), article kept
    anchor: dict[str, list[tuple[int, int]]] = field(default_factory=dict)  # rarest word -> (episode, its place)
    show_anchor: dict[str, list[tuple[int, int]]] = field(default_factory=dict)  # same for show names
    at: dict[tuple[int, int, int], int] = field(default_factory=dict)  # (show, season, episode) -> episode
    df: dict[str, int] = field(default_factory=dict)  # word -> how many episode names hold it
    vocab: frozenset[str] = frozenset()


def _idf(built: _Built, word: str) -> float:
    return math.log((len(built.names) + 1) / (built.df.get(word, 0) + 1))


def build_index(rows: Iterable[list[Any]]) -> _Built:
    """``rows`` as the file holds them: [id, name, year, poster, rank, [[season, episode, name], ...]].

    Fields after these, on a show row or an episode row, are read past, so a later field (a summary, for "I only
    know what happens in it") is added without a new FILE_VERSION and an older app still reads the newer file.
    """
    built = _Built()
    for row in rows:
        try:
            identity, name, year, poster, rank, episodes = row[:6]
            show = Show(str(identity), str(name), str(year or ""), artwork(poster), int(rank), name_words(str(name)))
        except (TypeError, ValueError):
            continue
        if not show.id.startswith("tt") or not show.words:
            continue
        number = len(built.shows)
        built.shows.append(show)
        for item in episodes if isinstance(episodes, list) else ():
            try:
                season, episode, title = int(item[0]), int(item[1]), str(item[2])
            except (TypeError, ValueError, IndexError):
                continue
            words = name_words(title)
            if season < 1 or not words or _PLACEHOLDER.match(" ".join(words)):
                continue  # specials (season 0) and "Episode 12" names: nothing to find them by
            built.at[(number, season, episode)] = len(built.names)
            built.show_of.append(number)
            built.numbers.append((season, episode))
            built.names.append(title)
            built.words.append(words)
    for words in built.words:
        for word in set(words):
            built.df[word] = built.df.get(word, 0) + 1
    built.vocab = frozenset(built.df)
    for i, words in enumerate(built.words):
        place = min(range(len(words)), key=lambda p: (words[p] in STOP, built.df.get(words[p], 0)))
        built.anchor.setdefault(words[place], []).append((i, place))
    for number, show in enumerate(built.shows):
        words = show.words
        place = min(range(len(words)), key=lambda p: (words[p] in STOP, built.df.get(words[p], 0)))
        built.show_anchor.setdefault(words[place], []).append((number, place))
    return built


def _accepted(built: _Built, word: str) -> set[str]:
    """The name words a caption word stands for: itself, its Roman/Arabic twin, and for a word of six letters or more
    that no name holds, the name words a letter away from it (a typo: "ozymandas", "sleeptime")."""
    found = {word}
    if word in ROMAN:
        found.add(ROMAN[word])
    found.update(r for r, n in ROMAN.items() if n == word)
    if len(word) >= 6 and word not in built.vocab and not word.isdigit():
        found.update(w for w in _one_edit(word) if w in built.vocab and w[:1] == word[:1])
    return found


def _runs(anchors: dict[str, list[tuple[int, int]]], names: Callable[[int], tuple[str, ...]],
          said: tuple[str, ...], accepted: list[set[str]]) -> dict[int, tuple[int, int]]:
    """Every name (episode or show) whose words are a run in ``said``: number -> (start, typos)."""
    found: dict[int, tuple[int, int]] = {}
    for i, choices in enumerate(accepted):
        for choice in choices:
            for number, place in anchors.get(choice, ()):
                words, start = names(number), i - place
                if start < 0 or start + len(words) > len(said):
                    continue
                if all(any(_same(c, w) for c in accepted[start + j]) for j, w in enumerate(words)):
                    typos = sum(not _same(said[start + j], w) for j, w in enumerate(words))
                    if number not in found or typos < found[number][1]:
                        found[number] = (start, typos)
    return found


class EpisodeIndex:
    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.built = _Built()
        self.ready = False  # the file was read (or the first build ended)
        self.built_at = 0.0
        self._tasks: set[asyncio.Task[Any]] = set()
        self._refused: set[str] = set()  # library show ids answered but not kept (library_shows)

    # ----- matching

    def answer(self, query: str, keep: Callable[[str], bool], limit: int = MAX_RESULTS) -> list[dict[str, Any]]:
        """``find`` and ``item`` over the one index read at the start (a worker thread): a rebuild swapped in meanwhile
        never mixes a hit's number with another index's shows (a show ``keep`` never saw, or an IndexError)."""
        built = self.built
        return [self.item(h, built) for h in self.find(query, keep, limit, built)]

    def find(self, query: str, keep: Callable[[str], bool], limit: int = MAX_RESULTS,
             built: _Built | None = None) -> list[Hit]:
        """The episodes ``query`` names, best first; shows ``keep`` refuses are left out before anything else. A hit's
        number is into ``built`` (the current index when not given): read it with ``item(hit, built)``."""
        built, caption = self.built if built is None else built, read_caption(query)

        def content(words: Iterable[str]) -> float:
            return sum(_idf(built, w) for w in words if w not in STOP)

        said = caption.words
        if not said or not built.names:
            return []
        accepted = [_accepted(built, w) for w in said]
        given = caption.season is not None
        # A show's name in the caption ("simpsons treehouse of horror", "the office s4e13") helps; alone with S/E it
        # names an episode by number.
        shows = {n: s for n, s in _runs(built.show_anchor, lambda n: built.shows[n].words, said, accepted).items()
                 if keep(built.shows[n].id) and (s[1] == 0 or len(built.shows[n].words) > 1)}
        # The caption is just a show's name ("breaking bad", "friends"): the person wants that show, not another show's
        # episode of the same name (Better Call Saul's "Breaking Bad"). Only a more watched show's episode stays.
        titled = min((built.shows[n].rank for n, (start, typos) in shows.items()
                      if not typos and len(built.shows[n].words) == len(said)), default=None)
        hits: dict[int, Hit] = {}
        runs = _runs(built.anchor, lambda n: built.words[n], said, accepted)
        for number, (start, typos) in runs.items():
            show = built.show_of[number]
            if not keep(built.shows[show].id) or (titled is not None and not given and built.shows[show].rank > titled):
                continue
            words = built.words[number]
            rest = [w for j, w in enumerate(said) if not (start <= j < start + len(words))]
            named = show in shows
            if named:  # the show's own name out of what is left
                rest = [w for w in rest if w not in built.shows[show].words]
            exact = not rest or (all(w in STOP for w in rest) and len(said) <= len(words) + 1)
            se = given and built.numbers[number] == (caption.season, caption.episode)
            weight = content(words)
            strong = len(words) >= 2 and weight >= 7.0 and sum(w not in STOP for w in words) >= 1
            if typos and (weight < 9.0 or (len(words) < 2 and not exact)):
                continue  # a typo only in a rare name, and in one word only when it is the whole caption
            if not (strong or (exact and (weight >= 3.0 or len(words) >= 4)) or se or (named and weight >= 3.0)):
                continue  # one word or common words, inside longer text: too near too much ("fly", "the end")
            score = 30 + 4 * len(words) + weight + (40 if exact else 0) + (25 if se else 0) + (20 if named else 0)
            score -= (20 if given and not se else 0) + 8 * typos + built.shows[show].rank / 200
            hits[number] = Hit(number, score, exact, se, typos)
        if given:  # a show named with S/E: that episode, whatever its name
            for show in shows:
                number = built.at.get((show, caption.season or 0, caption.episode or 0))
                if number is not None and number not in hits:
                    weight = content(built.shows[show].words)
                    hits[number] = Hit(number, 60 + weight - built.shows[show].rank / 200, False, True)
        ordered = sorted(hits.values(), key=lambda h: (-h.score, built.shows[built.show_of[h.episode]].rank,
                                                         built.numbers[h.episode]))
        return ordered[:limit]

    def item(self, hit: Hit, built: _Built | None = None) -> dict[str, Any]:
        built = self.built if built is None else built
        show = built.shows[built.show_of[hit.episode]]
        season, episode = built.numbers[hit.episode]
        return {"id": show.id, "kind": "series", "title": show.name, "year": show.year, "poster": show.poster,
                "season": season, "episode": episode, "name": built.names[hit.episode], "exact": hit.exact,
                "se": hit.se}

    def library_shows(self, ids: Iterable[str]) -> list[str]:
        """Library shows to add: not held, and not refused since the last full build (no such id, adult, no name or
        no words to find it by), so a show the index can't keep isn't fetched again every hour."""
        have = {s.id for s in self.built.shows}
        return [i for i in ids if i not in have and i not in self._refused]

    def _remember(self, ids: Iterable[str], answered: set[str]) -> None:
        """Of ``ids``, the ones Cinemeta answered (or that aren't ids) but the index didn't keep: refused until the
        next full build. One that got no answer (offline, busy) is tried again."""
        have = {s.id for s in self.built.shows}
        self._refused.update(i for i in ids if i not in have and (i in answered or not _ID.fullmatch(i)))

    # ----- the file

    def load(self) -> None:
        """Read the file (blocking: a worker thread)."""
        if self.path is None:
            return
        try:
            with gzip.open(self.path, "rt", encoding="utf-8") as handle:
                body = json.load(handle)
        except FileNotFoundError:
            return
        except (OSError, ValueError, EOFError) as exc:
            log.warning("episode index not loaded", extra={"error": repr(exc)[:200]})
            return
        if not isinstance(body, dict) or body.get("v") != FILE_VERSION or not isinstance(body.get("shows"), list):
            return
        self.built = build_index(body["shows"])
        self.built_at = float(body.get("built") or 0)
        self.ready = True

    def rows(self) -> list[list[Any]]:
        """The index as the file holds it (about 69,000 episodes: a worker thread)."""
        built, rows = self.built, []
        by_show: dict[int, list[list[Any]]] = {}
        for i, show in enumerate(built.show_of):
            by_show.setdefault(show, []).append([*built.numbers[i], built.names[i]])
        for number, show in enumerate(built.shows):
            rows.append([show.id, show.name, show.year, show.poster, show.rank, by_show.get(number, [])])
        return rows

    def write(self, rows: list[list[Any]], built_at: float) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_name(self.path.name + ".part")
        with gzip.open(part, "wt", encoding="utf-8", compresslevel=6) as handle:
            json.dump({"v": FILE_VERSION, "built": built_at, "shows": rows}, handle, separators=(",", ":"))
        os.replace(part, self.path)

    async def _swap(self, rows: list[list[Any]], built_at: float) -> None:
        built = await asyncio.to_thread(build_index, rows)
        self.built, self.built_at, self.ready = built, built_at, True
        try:
            await asyncio.to_thread(self.write, rows, built_at)
        except OSError as exc:
            log.warning("episode index not saved", extra={"error": repr(exc)[:200]})

    # ----- the build

    async def run(self, state: Any) -> None:
        """The background task (main.py lifespan): read the file, then keep it fresh, for the app's life."""
        await asyncio.to_thread(self.load)
        await asyncio.sleep(START_DELAY)
        http = state.entertainment.http
        while True:
            try:
                library = _library_shows(state)
                if time.time() - self.built_at >= REFRESH:
                    if not await self.build(http, library):
                        await asyncio.sleep(RETRY)
                        continue
                elif missing := self.library_shows(library):
                    await self.add(http, missing)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - never ends the task; tried again later
                log.warning("episode index pass failed", extra={"error": repr(exc)[:200]})
            await asyncio.sleep(LIBRARY_EVERY)

    async def build(self, http: httpx.AsyncClient, library: Iterable[str] = (),
                    popular: int = POPULAR_SHOWS) -> bool:
        """Every show again: the popular list's top ``popular`` and ``library``. False when too few came back (offline,
        Cinemeta down): the index read from the file stays."""
        started, short = time.monotonic(), False
        ids: dict[str, int] = {}
        for skip in range(0, popular, PAGE):
            status, page = await _get(http, f"{CATALOGS_URL}/catalog/series/top/skip={skip}.json")
            metas = page.get("metas") if isinstance(page, dict) else None
            if not isinstance(metas, list) or not metas:
                short = status != 200  # a page that failed, not the list's end
                break
            for raw in metas:
                if isinstance(raw, dict) and isinstance(raw.get("id"), str) and not is_adult(raw):
                    ids.setdefault(raw["id"], len(ids))
            await asyncio.sleep(PAUSE)
        library = list(library)
        for identity in filter(_ID.fullmatch, library):  # not an id: never sent, nor counted as a show that failed
            ids.setdefault(identity, popular)
        rows, answered, stopped = await self._shows(http, ids)
        # Short (a list page failed, the pass stopped on a busy Cinemeta, or under half the listed shows came back): it
        # replaces the index only when it holds more shows (a first build's partial one beats none), and its time stays
        # the old one, so it is built again after RETRY instead of being kept for REFRESH.
        short = short or stopped or len(rows) < MIN_SHOWS * len(ids)
        had = len(self.built.shows)
        if not rows or len(rows) < MIN_SHOWS * had or (short and len(rows) <= had):
            log.warning("episode index build kept the old index", extra={"shows": len(rows), "listed": len(ids)})
            return False
        await self._swap(rows, self.built_at if short else time.time())
        if not short:
            self._refused = set()
        self._remember(library, answered)
        log.info("episode index built", extra={"shows": len(rows), "episodes": len(self.built.names), "short": short,
                                               "elapsed_ms": round((time.monotonic() - started) * 1000)})
        return not short

    async def add(self, http: httpx.AsyncClient, ids: Iterable[str]) -> None:
        """Library shows the index doesn't hold yet, added to it."""
        ids = list(ids)
        rows, answered, _stopped = await self._shows(http, {i: POPULAR_SHOWS for i in ids})
        if rows:
            await self._swap(await asyncio.to_thread(self.rows) + rows, self.built_at)
        self._remember(ids, answered)

    async def _shows(self, http: httpx.AsyncClient,
                     ids: dict[str, int]) -> tuple[list[list[Any]], set[str], bool]:
        """Each show's row, AT_ONCE at a time; the ids Cinemeta answered (200 or 404); whether the pass stopped early:
        on a 429, or after GIVE_UP fetches in a row with no answer or a 5xx, the rest aren't sent."""
        limit, rows, answered = asyncio.Semaphore(AT_ONCE), [], set()
        failed, stopped = 0, False

        async def one(identity: str, rank: int) -> None:
            nonlocal failed, stopped
            async with limit:
                if stopped:
                    return
                status, body = await _get(http, f"{BASE_URL}/meta/series/{identity}.json")
                if status in (200, 404):
                    answered.add(identity)
                failed = 0 if status in (200, 404) else failed + 1
                if not stopped and (status == 429 or failed >= GIVE_UP):
                    stopped = True
                    log.warning("episode index pass stopped: Cinemeta busy",
                                extra={"status": status, "failed": failed, "shows": len(rows)})
                await asyncio.sleep(PAUSE)
            if body is not None and (row := await asyncio.to_thread(_row, body, identity, rank)) is not None:
                rows.append(row)

        await asyncio.gather(*(one(i, r) for i, r in ids.items() if _ID.fullmatch(i)))
        rows.sort(key=lambda r: r[4])
        return rows, answered, stopped


def _row(body: Any, identity: str, rank: int) -> list[Any] | None:
    meta = body.get("meta") if isinstance(body, dict) else None
    if not isinstance(meta, dict) or is_adult(meta) or not meta.get("name"):
        return None
    episodes = []
    for video in meta.get("videos") or []:
        if not isinstance(video, dict):
            continue
        name = video.get("name") or video.get("title")
        season, episode = video.get("season"), video.get("episode") or video.get("number")
        if isinstance(name, str) and name.strip() and isinstance(season, int) and isinstance(episode, int):
            episodes.append([season, episode, text(name.strip(), 160)])
    year = str(meta.get("releaseInfo") or meta.get("year") or "")[:9]
    return [identity, text(meta["name"], 200), year, artwork(meta.get("poster")), rank, episodes]


async def _get(http: httpx.AsyncClient, url: str) -> tuple[int, dict[str, Any] | None]:
    """One Cinemeta answer: its HTTP status and JSON object (None: not 200, too big or not an object); status 0 when
    there was no answer (network, a redirect elsewhere, not JSON). Its one redirect only to Cinemeta's own hosts
    (cinemeta_redirect); the URL is never logged. The JSON (up to MAX_BYTES) is read in a worker thread."""
    target = httpx.URL(url)
    try:
        for hop in (0, 1):
            async with http.stream("GET", target, follow_redirects=False) as response:
                if hop == 0 and response.status_code in REDIRECTS:
                    target = cinemeta_redirect(target, response.headers.get("location", ""))
                    continue
                if response.status_code != 200:
                    return response.status_code, None
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > MAX_BYTES:
                        return 200, None
                body = await asyncio.to_thread(json.loads, bytes(content))
                return 200, body if isinstance(body, dict) else None
    except Exception as exc:  # noqa: BLE001 - one show skipped (network, redirect, JSON)
        log.debug("episode index fetch skipped", extra={"error_type": type(exc).__name__})
    return 0, None


def _library_shows(state: Any) -> list[str]:
    from app import titleindex

    index = titleindex.of(state)
    return [e.id for e in list(index.entries.values()) if e.library and e.kind == "series"]


def of(state: Any) -> EpisodeIndex:
    """The app's index, made on first use; its file is read by ``run`` (or ``load``)."""
    index: EpisodeIndex | None = getattr(state, "_episodes", None)
    if index is None:
        settings = state.settings
        index = EpisodeIndex((settings.cache_dir or settings.data_dir / "cache") / FILE_NAME)
        state._episodes = index
    return index


def start(state: Any) -> asyncio.Task[None]:
    index = of(state)
    task = asyncio.create_task(index.run(state))
    index._tasks.add(task)
    task.add_done_callback(index._tasks.discard)
    return task
