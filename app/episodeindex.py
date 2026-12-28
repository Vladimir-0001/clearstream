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
  common words, counts only as the whole caption or with its season and episode; one inside other words, with no
  show and no season and episode, only when distinctive and one show's (wrong is worse than nothing). Names several
  shows share are all answered, side by side; the season and episode decide. Overview words are not used (a later
  PR).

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
FORM = 2  # what the file keeps: 2 = also episodes named only by their number (#137); an older one is built again
POPULAR_SHOWS = 1200  # Cinemeta's popular series list, the top this many (50 a page)
PAGE = 50
AT_ONCE = 2  # show details fetched at once
PAUSE = 0.4  # seconds after each fetch: about 4 shows a second at most, ~5 min for a full build
REFRESH = 7 * 86400.0
LIBRARY_EVERY = 3600.0
START_DELAY = 90.0  # after startup: the first minute is the server's own warm-ups
RETRY = 6 * 3600.0  # a build that failed (offline) is tried again after this
WATCH_WAIT = 300.0  # a full build due while someone watches is looked at again after this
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
# Words people put round a name ("the we we are season finale", "the chicanery scene"): no more than filler beside an
# episode's name, and no weight in one ("Season Finale" is not a name to find inside other words).
TALK = frozenset(("finale", "premiere", "scene", "scenes", "clip", "moment", "episode", "season", "series"))
ARTICLES = ("the", "a", "an")  # a name's first word people leave out ("tales of ba sing se")
# A name inside other words, with no show named and no season and episode, shows only when it is distinctive: two
# weighty words or more, rare together and one show's name only ("pine barrens"); or one word that is rare and long
# ("chicanery"); or one rare long word with little words beside it ("the constant"); or a name of five words or more
# ("the one with the cop"); or a weighty name that starts the caption ("stairway to heaven made me cry"). Common
# phrases elsewhere ("New York", "Lost in the Woods", "Don't Blink", "Part III") show nothing.
LOOSE_WEIGHT = 14.0
LOOSE_WORD = (10.0, 7)  # one word: at least this idf and this many letters
LOOSE_PHRASE = (9.0, 8)  # one word in a name of little words beside it: at least this idf and this many letters
LOOSE_LEAD = 11.0  # a name that starts the caption, one show's only: common words weighing at least this
LOOSE_LONG = 5  # a name of at least this many words, with one weighty word or more
_PLACEHOLDER = re.compile(
    r"^(?:episode|ep|chapter|part|folge|episodio|episodie|capitulo)?\s*#?\s*[\d.\s-]*$|^(?:tba|tbd)$")
_SE = (
    re.compile(r"\bs(?:eason|eries)?\s*(\d{1,2})\s*[^\w\s]?\s*e(?:p(?:isode)?)?\.?\s*(\d{1,3})\b"),
    re.compile(r"\b(\d{1,2})x(\d{1,3})\b"),
)
# A season or an episode given alone, or the two apart ("episode 16", "season 4", "ep 3 of season 2"): "s4" only
# with its number joined, so "it's 2" is no season.
_SEASON = re.compile(r"(?<!['’ʼ`´])\b(?:s(?=\d)|season\s*|series\s*)(\d{1,2})\b")
_EPISODE = re.compile(r"\b(?:e(?=\d)|ep\.?\s*|episode\s*)(\d{1,3})\b")
_NUMBER_WORDS = ("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
                 "seventeen eighteen nineteen / twenty thirty forty fifty sixty seventy eighty ninety")
_UNITS, _TENS = (part.split() for part in _NUMBER_WORDS.split("/"))
NUMBERS = {w: str(i + 1) for i, w in enumerate(_UNITS)} | {w: str(20 + 10 * i) for i, w in enumerate(_TENS)}
_UNIT = "|".join(sorted(_UNITS, key=len, reverse=True))
TWINS = {w: n for w, n in NUMBERS.items() if w not in STOP}  # "four" is "4"; "one" stays a word ("Trust No One")
# Numbers in words after "season" or "episode" ("season five episode sixteen", "episode twenty-one"); elsewhere a
# number word stays a word ("The One Where", "Seven Seconds").
_SPOKEN = re.compile(rf"\b(season|series|episode|ep)\s+((?:{'|'.join(_TENS)})(?:[\s-]+(?:{_UNIT}))?|{_UNIT})\b")
_NOISE = re.compile(r"https?://\S+|www\.\S+|[#@][^\s#@]+")
_TAG = re.compile(r"#([^\s#@]+)")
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


_PART_ROMAN = re.compile(r"x{0,3}(?:ix|iv|v?i{0,3})")


def _same(a: str, b: str) -> bool:
    """One caption word against one name word: equal, or a number and its Roman numeral or word ("IV" and "4",
    "four" and "4")."""
    return a == b or ROMAN.get(a) == b or ROMAN.get(b) == a or TWINS.get(a) == b or TWINS.get(b) == a


def _number(word: str) -> bool:
    """A number however written ("3", "iii", "three"): it tells parts apart, it doesn't find a name."""
    return (word.isdigit() and len(word) <= 2) or word in ROMAN or word in NUMBERS


def _light(word: str) -> bool:
    """A word that carries no weight in a name: common, episode talk, or a number."""
    return word in STOP or word in TALK or _number(word)


def _key(words: tuple[str, ...]) -> tuple[str, ...]:
    """A name as compared with other shows' names: without a leading article."""
    return words[1:] if len(words) > 1 and words[0] in ARTICLES else words


def _part(word: str) -> bool:
    """A part number at a name's end or after "Chapter": "2", "IV", "XXXIII", "four"."""
    return (word.isdigit() and 0 < int(word) <= 20) or word in NUMBERS or bool(word and _PART_ROMAN.fullmatch(word))


PART_WORDS = ("part", "pt", "chapter")
_WORD_PARTS = ("i", "x", "one")  # a part number that is also a word ("Planet X", "Hole in One", "i love it")


def _word_part(words: tuple[str, ...]) -> bool:
    """A name ending in a part number that is also a word, without "Part" before it: "Planet X", "Table for One"."""
    return words[-1] in _WORD_PARTS and not (len(words) >= 3 and words[-2] in PART_WORDS)


def _own_part(words: tuple[str, ...]) -> str:
    """The part number of a name ``_without_part`` shortens, as a number: at its end, else after its "Chapter"."""
    return _value(words[-1] if _part(words[-1]) else words[1])


def _value(word: str) -> str:
    """A part number as digits: "iv", "four" and "4" are "4"; "one" and "i" are "1"."""
    return ROMAN.get(word) or NUMBERS.get(word) or word


def _said_part(said: tuple[str, ...], start: int, end: int) -> tuple[int, int, str] | None:
    """A part number said next to a name found at ``said[start:end]``: after it, "part"/"pt"/"chapter" optional
    ("fun run 2", "fun run part 2", "the siege chapter 13"; "i", "x" or "one" only with that word or last), or before
    it with that word ("chapter 13 the siege"). (first, after the last, the number as digits), or None. A bare last
    "i", "x" or "one" stays a word, so it names no part ("trust no one" is not "Trust No 1")."""
    j = end + (end < len(said) and said[end] in PART_WORDS)
    if j < len(said) and _part(said[j]) and (j > end or said[j] not in _WORD_PARTS or j == len(said) - 1):
        return start, j + 1, _value(said[j]) if j > end or said[j] not in _WORD_PARTS else said[j]
    if start >= 2 and said[start - 2] in PART_WORDS and _part(said[start - 1]):
        return start - 2, end, _value(said[start - 1])
    return None


def _without_part(words: tuple[str, ...]) -> tuple[str, ...] | None:
    """A name as people leave it out: without its part number ("Treehouse of Horror IV", "Fun Run (1)", "Pilot Part
    2") or a leading "Part Four:"; None when the name has none, or nothing to find it by is left."""
    short = None
    if len(words) >= 2 and _part(words[-1]):
        short = words[:-2] if len(words) >= 3 and words[-2] in ("part", "pt") else words[:-1]
    elif len(words) >= 3 and words[0] in ("chapter", "part") and _part(words[1]):
        short = words[2:]
    return short if short and any(w not in STOP for w in short) else None


@dataclass(slots=True)
class Caption:
    """What was read from a caption: its words (season/episode, links and tags taken out), the S/E given and its
    hashtags run together ("#breakingbad": "breakingbad"), which may name the show."""

    words: tuple[str, ...]
    season: int | None = None
    episode: int | None = None
    tags: tuple[str, ...] = ()
    plain: tuple[str, ...] = ()  # every word, the season and episode left in ("galaxy quest episode 4")


_OF = re.compile(r"\s+of\b(?!\s+(?:the\s+)?(?:season|series)\b)")


def _spoken(m: re.Match[str]) -> str:
    if _OF.match(m.string, m.end()):
        return m[0]  # "episode one of the best ever" is no episode 1; "episode one of season two" is
    return f"{m[1]} {sum(int(NUMBERS[w]) for w in m[2].replace('-', ' ').split())}"


def read_caption(query: str) -> Caption:
    folded = fold(query[:MAX_QUERY])
    tags = tuple(t for m in _TAG.finditer(folded) if (t := _NON_WORD.sub("", _APOSTROPHE.sub("", m[1]))))
    cleaned = _NOISE.sub(" ", folded)
    raw = _SPOKEN.sub(_spoken, cleaned)
    season = episode = None
    for pattern in _SE:
        if m := pattern.search(raw):
            season, episode = int(m[1]), int(m[2])
            raw = raw[: m.start()] + " " + raw[m.end():]
            break
    else:
        if m := _SEASON.search(raw):
            season, raw = int(m[1]), raw[: m.start()] + " " + raw[m.end():]
        if m := _EPISODE.search(raw):
            episode, raw = int(m[1]), raw[: m.start()] + " " + raw[m.end():]
    return Caption(name_words(raw), season, episode, tags, name_words(cleaned))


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
    alias: list[tuple[int, tuple[str, ...]]] = field(default_factory=list)  # (episode, its name without its part)
    alias_anchor: dict[str, list[tuple[int, int]]] = field(default_factory=dict)  # rarest word -> (alias, place)
    vocab: frozenset[str] = frozenset()
    owner: dict[tuple[str, ...], int] = field(default_factory=dict)  # _key(name or alias) -> its show; -1: several
    parted: set[tuple[int, tuple[str, ...]]] = field(default_factory=set)  # (show, _key(alias)): a name with parts
    show_tag: dict[str, list[int]] = field(default_factory=dict)  # a show's name run together -> shows
    last: dict[tuple[int, int], int] = field(default_factory=dict)  # (show, season) -> its last episode
    final: dict[int, int] = field(default_factory=dict)  # show -> its last episode
    named: int = 0  # episodes with a name to find them by: the first ``named``; "Episode 6" ones follow, by number only


def _idf(built: _Built, word: str) -> float:
    return math.log((built.named + 1) / (built.df.get(word, 0) + 1))


def build_index(rows: Iterable[list[Any]]) -> _Built:
    """``rows`` as the file holds them: [id, name, year, poster, rank, [[season, episode, name], ...]].

    Fields after these, on a show row or an episode row, are read past, so a later field (a summary, for "I only
    know what happens in it") is added without a new FILE_VERSION and an older app still reads the newer file.
    """
    built, numbered = _Built(), []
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
            if season < 1:
                continue  # specials (season 0)
            if not words or _PLACEHOLDER.match(" ".join(words)):
                numbered.append((number, season, episode, title))  # "Episode 12": found by its number only (#137)
                continue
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
        show, (season, episode) = built.show_of[i], built.numbers[i]
        for key in (_key(words), _key(short) if (short := _without_part(words)) else None):
            if key is not None and built.owner.setdefault(key, show) != show:
                built.owner[key] = -1
        if (last := built.last.get((show, season))) is None or built.numbers[last][1] < episode:
            built.last[(show, season)] = i
        if (final := built.final.get(show)) is None or built.numbers[final] < (season, episode):
            built.final[show] = i
    for i, words in enumerate(built.words):
        place = min(range(len(words)), key=lambda p: (words[p] in STOP, built.df.get(words[p], 0)))
        built.anchor.setdefault(words[place], []).append((i, place))
    for i, words in enumerate(built.words):
        if short := _without_part(words):
            place = min(range(len(short)), key=lambda p: (short[p] in STOP, built.df.get(short[p], 0)))
            built.alias_anchor.setdefault(short[place], []).append((len(built.alias), place))
            built.alias.append((i, short))
            built.parted.add((built.show_of[i], _key(short)))
    for number, show in enumerate(built.shows):
        words = show.words
        place = min(range(len(words)), key=lambda p: (words[p] in STOP, built.df.get(words[p], 0)))
        built.show_anchor.setdefault(words[place], []).append((number, place))
        for tag in {"".join(words), "".join(_key(words))}:
            if len(tag) >= 5:
                built.show_tag.setdefault(tag, []).append(number)
    # Episodes named only by their number ("Episode 6"; bugfinder #137): no words, so no word run or count reads them,
    # but a show named with S/E, "season 2 premiere" or "finale" reaches them, and the file keeps them (``rows``).
    built.named = len(built.names)
    for show, season, episode, title in numbered:
        i = built.at.setdefault((show, season, episode), len(built.names))
        if i != len(built.names):
            continue  # a named episode with the same number
        built.show_of.append(show)
        built.numbers.append((season, episode))
        built.names.append(title)
        built.words.append(())
        if (last := built.last.get((show, season))) is None or built.numbers[last][1] < episode:
            built.last[(show, season)] = i
        if (final := built.final.get(show)) is None or built.numbers[final] < (season, episode):
            built.final[show] = i
    return built


def _number_in_name(built: _Built, caption: Caption, keep: Callable[[str], bool]) -> set[int]:
    """The episodes whose name, said whole with a word of weight beside the number, holds the season or episode read
    ("galaxy quest episode 4" for "Galaxy Quest Episode IV", "the episode two cathedrals" for "Two Cathedrals"): the
    caption is then words only, and those names count as named."""
    plain, kept, removed = caption.plain, caption.words, set()
    for j, w in enumerate(plain):
        if len(kept) > j - len(removed) and _same(w, kept[j - len(removed)]):
            continue
        removed.add(j)
    if not removed:
        return set()
    found = set()
    accepted = [_accepted(built, w) for w in plain]
    for number, (start, typos, skip) in _runs(built.anchor, lambda n: built.words[n], plain, accepted, True).items():
        span = range(start, start + len(built.words[number]) - skip)
        heavy = [plain[j] for j in span if not _light(plain[j])]
        if (not typos and len(span) >= 2 and removed.intersection(span) and set(span) - removed - {
                j for j in span if _light(plain[j])} and sum(_idf(built, w) for w in heavy) >= 7.0
                and keep(built.shows[built.show_of[number]].id)):
            found.add(number)
    return found


def _accepted(built: _Built, word: str) -> set[str]:
    """The name words a caption word stands for: itself, its Roman/Arabic twin, and for a word of six letters or more
    that no name holds, the name words a letter away from it (a typo: "ozymandas", "sleeptime")."""
    found = {word}
    for twins in (ROMAN, TWINS):
        if word in twins:
            found.add(twins[word])
        found.update(r for r, n in twins.items() if n == word)
    if len(word) >= 6 and word not in built.vocab and not word.isdigit():
        found.update(w for w in _one_edit(word) if w in built.vocab and w[:1] == word[:1])
    return found


def _runs(anchors: dict[str, list[tuple[int, int]]], names: Callable[[int], tuple[str, ...]],
          said: tuple[str, ...], accepted: list[set[str]], articles: bool = False) -> dict[int, tuple[int, int, int]]:
    """Every name (episode or show) whose words are a run in ``said``: number -> (start, typos, skipped), where
    ``skipped`` is 1 when the run is the name without its leading article (``articles``: "tales of ba sing se")."""
    found: dict[int, tuple[int, int, int]] = {}
    for i, choices in enumerate(accepted):
        for choice in choices:
            for number, place in anchors.get(choice, ()):
                full = names(number)
                skips = (0, 1) if articles and place > 0 and len(full) > 1 and full[0] in ARTICLES else (0,)
                for skip in skips:
                    words, start = full[skip:], i - place + skip
                    if start < 0 or start + len(words) > len(said):
                        continue
                    if all(any(_same(c, w) for c in accepted[start + j]) for j, w in enumerate(words)):
                        typos = sum(not _same(said[start + j], w) for j, w in enumerate(words))
                        if number not in found or (typos, skip) < found[number][1:]:
                            found[number] = (start, typos, skip)
    return found


class EpisodeIndex:
    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.built = _Built()
        self.ready = False  # the file was read (or the first build ended)
        self.built_at = 0.0
        self.form = FORM  # what the index holds (the file's, once read): a write keeps it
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
        vouched = set()
        if (caption.season is not None or caption.episode is not None) and (
                vouched := _number_in_name(built, caption, keep)):
            caption = Caption(caption.plain, tags=caption.tags, plain=caption.plain)

        def content(words: Iterable[str]) -> float:
            return sum(_idf(built, w) for w in words if not _light(w))

        said = caption.words
        if (not said and not caption.tags) or not built.names:
            return []
        accepted = [_accepted(built, w) for w in said]
        given = caption.season is not None or caption.episode is not None
        full = caption.season is not None and caption.episode is not None
        # A show's name in the caption ("simpsons treehouse of horror", "the office s4e13", "#breakingbad") helps;
        # alone with S/E it names an episode by number. A hashtag has no place in the words (start -1).
        shows = {n: s[:2] for n, s in _runs(built.show_anchor, lambda n: built.shows[n].words, said, accepted).items()
                 if keep(built.shows[n].id) and (s[1] == 0 or len(built.shows[n].words) > 1)}
        for tag in caption.tags:
            for n in built.show_tag.get(tag, ()):
                if keep(built.shows[n].id):
                    shows.setdefault(n, (-1, 0))
        # The caption is just a show's name ("breaking bad", "friends"): the person wants that show, not another show's
        # episode of the same name (Better Call Saul's "Breaking Bad"). Only a more watched show's episode stays.
        titled = min((built.shows[n].rank for n, (start, typos) in shows.items()
                      if start >= 0 and not typos and len(built.shows[n].words) == len(said)), default=None)
        hits: dict[int, Hit] = {}
        spans: dict[int, tuple[int, int, bool]] = {}  # episode -> its run in the caption; only S/E let it in
        loose: dict[int, bool] = {}  # episode -> let in only as a distinctive name inside other words
        said_runs: list[tuple[int, int]] = []  # every name the caption holds without a typo, let in or not

        def one(number: int, words: tuple[str, ...], start: int, typos: int, short: bool, skip: int) -> None:
            show = built.show_of[number]
            if not typos:
                said_runs.append((start, start + len(words)))
            if not keep(built.shows[show].id) or (titled is not None and not given and built.shows[show].rank > titled):
                return
            end = start + len(words)
            if short and (part := _said_part(said, start, end)):
                if part[2] != _own_part(built.words[number]):
                    return  # "treehouse of horror v", "big heist part 3": another part was named
                start, end, short = part[0], part[1], False  # "fun run part 2": that part, said whole
            elif (show, _key(words)) in built.parted and (part := _said_part(said, start, end)) and part[2] != "1":
                return  # "treehouse of horror part 4": another of the parts this name begins
            rest = [w for j, w in enumerate(said) if not (start <= j < end)]
            named = show in shows
            # Its show's name said apart from the episode's ("taken" in a sentence is not show and episode).
            apart = named and not (0 <= shows[show][0] < end and start < shows[show][0] + len(built.shows[show].words))
            if named:  # the show's own name out of what is left
                rest = [w for w in rest if w not in built.shows[show].words]
            # The whole caption, but for a few common words or episode talk ("the we we are season finale").
            season, episode = built.numbers[number]
            fits = caption.season in (None, season) and caption.episode in (None, episode)
            exact = not rest or (all(w in STOP or w in TALK for w in rest) and len(rest) <= 2 and (
                not given or fits))  # "season 2 episode 7 of my life lol" is no "My Life" S2E1
            se = full and fits
            weight = content(words)
            heavy = [w for w in words if not _light(w)]
            if typos and (weight < 9.0 or (len(words) < 2 and not exact and not named)):
                return  # a typo only in a rare name; in one word only as the whole caption or with the show named
            if short and len(words) < 2 and not se:
                return  # "Pilot (1)" as "pilot": only with its season and episode
            if short and not (exact or named or se) and _word_part(built.words[number]):
                return  # without a part that is also a word, inside other words: "hole in the wall" is no "Hole in One"
            strong = len(words) >= 2 and weight >= 7.0
            came_loose = False
            if exact or apart:  # its numbers count here: "Part Twenty", "3 on 3", "Five at Five" said whole
                alone = strong or sum(_idf(built, w) for w in words if w not in STOP) >= 3.0 or len(words) >= 4
            elif given and fits:
                alone = strong
            else:  # inside other words, nothing else to go by: only a distinctive name, one show's only
                came_loose = True
                unique = built.owner.get(_key(words), -1) == show
                alone = unique and not typos and (
                    number in vouched or (start == 0 and strong and weight >= LOOSE_LEAD)
                    or (sum(len(w) >= 3 for w in heavy) >= 2 and weight >= LOOSE_WEIGHT)
                    or (len(words) >= LOOSE_LONG and strong)
                    or (len(heavy) == 1 < len(words) and _idf(built, heavy[0]) >= LOOSE_PHRASE[0]
                        and len(heavy[0]) >= LOOSE_PHRASE[1])
                    or (list(words) == heavy and len(heavy) == 1 and start == 0
                        and _idf(built, heavy[0]) >= LOOSE_WORD[0] and len(heavy[0]) >= LOOSE_WORD[1]))
            if not (alone or se):
                return  # one word or common words, inside longer text: too near too much ("fly", "the end")
            score = 30 + 4 * len(words) + weight + (40 if exact else 0) + (20 if named else 0)
            score += 25 if se else 10 if given and fits else 0
            score -= (20 if given and not fits else 0) + 8 * typos + built.shows[show].rank / 200
            score -= 10 if short and not se else 0  # without its part number: under a name said whole, but for S/E
            score -= 10 * skip  # without its "The": under the name said whole ("midterms" is "Midterms", not "The …")
            if number not in hits or score > hits[number].score:
                hits[number] = Hit(number, score, exact and not short, se, typos)
                spans[number] = (start, end, not alone)
                loose[number] = came_loose

        for number, (start, typos, skip) in _runs(built.anchor, lambda n: built.words[n], said, accepted,
                                                  True).items():
            one(number, built.words[number][skip:], start, typos, False, skip)
        for alias, (start, typos, skip) in _runs(built.alias_anchor, lambda n: built.alias[n][1], said, accepted,
                                                 True).items():
            one(built.alias[alias][0], built.alias[alias][1][skip:], start, typos, True, skip)
        # A name inside a longer name the caption holds, let in only as distinctive, is that longer name's words
        # ("here we go again …" is no "Here We Go", "till death do us part …" no "Till Death Do Us").
        for number in [n for n, came in loose.items() if came and n in hits]:
            start, end, _only_se = spans[number]
            if any(s <= start and end <= e and e - s > end - start for s, e in said_runs):
                del hits[number]
        # A one-word name inside a longer name the caption holds, let in only by S/E, is that longer name's word
        # ("Homer's Barbershop Quartet" with the wrong S/E is not another show's "Quartet").
        for number, (start, end, only_se) in spans.items():
            if only_se and any(s <= start and end <= e and e - s > end - start for s, e, _ in spans.values()):
                del hits[number]
        # Words that are a show's name are that show, not another show's episode of that name ("breaking bad is the
        # best show", "the office") but for its season and episode.
        for number, (start, end, _only_se) in list(spans.items()):
            if number in hits and not hits[number].se and not hits[number].exact and any(
                    0 <= s <= start and end <= s + len(built.shows[n].words) and n != built.show_of[number]
                    for n, (s, _typos) in shows.items()):
                del hits[number]
        if full:  # a show named with S/E: that episode, whatever its name
            for show in shows:
                number = built.at.get((show, caption.season or 0, caption.episode or 0))
                if number is not None and number not in hits:
                    weight = content(built.shows[show].words)
                    hits[number] = Hit(number, 60 + weight - built.shows[show].rank / 200, False, True)
        elif caption.episode is None and ({"finale", "premiere"} & set(said)):
            # A show named with "season 1 finale", "season 3 premiere" or "series finale": that episode.
            for show in shows:
                if caption.season is not None:
                    number = built.last.get((show, caption.season)) if "finale" in said else built.at.get(
                        (show, caption.season, 1))
                else:
                    number = built.final.get(show) if "finale" in said and "series" in said else None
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
        self.form = body.get("form") if isinstance(body.get("form"), int) else 1
        # A file from before FORM (#137: it had left out every "Episode 6") answers as it is, but is due at once: the
        # next pass builds it again, after START_DELAY and while nobody watches, instead of up to REFRESH later.
        self.built_at = float(body.get("built") or 0) if self.form >= FORM else 0.0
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
            json.dump({"v": FILE_VERSION, "form": self.form, "built": built_at, "shows": rows}, handle,
                      separators=(",", ":"))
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
        while True:
            try:
                wait = await self.one_pass(state)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - never ends the task; tried again later
                log.warning("episode index pass failed", extra={"error": repr(exc)[:200]})
                wait = LIBRARY_EVERY
            await asyncio.sleep(wait)

    async def one_pass(self, state: Any) -> float:
        """A full build when due (REFRESH, or a file from before FORM), else the library shows missing; the seconds
        until the next pass. A full build (~1,200 show fetches, about 5 minutes) waits while someone watches; the index
        it has answers meanwhile."""
        http = state.entertainment.http
        library = _library_shows(state)
        if time.time() - self.built_at >= REFRESH:
            if await asyncio.to_thread(_watching, state):
                return WATCH_WAIT
            if not await self.build(http, library):
                return RETRY
        elif missing := self.library_shows(library):
            await self.add(http, missing)
        return LIBRARY_EVERY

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
        self.form = FORM  # rows straight from Cinemeta: every episode with a name, "Episode 6" too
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


def _watching(state: Any) -> bool:
    """Someone is watching right now (presence only). Unknown counts as nobody: a build is never held for good."""
    from app import hosthealth

    try:
        return hosthealth.watching_now(state) > 0
    except Exception as exc:  # noqa: BLE001 - no database yet, a test state
        log.debug("episode index: watching unknown", extra={"error_type": type(exc).__name__})
        return False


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
