"""The search box's local title index (day 24, docs/PLAY-NOW.md "Day 24: instant suggestions").

Typing waited 0.7-0.9 s for Cinemeta on every new query (docs/STREAMING.md "Day 23: server", item 2). This index
answers a prefix or word-start query from memory; the web asks it on every key and merges Cinemeta's answer in when it
comes. Two kinds of title (re-review of #116: one account's searches were offered to another, and outlived the
catalog's 30-minute cache in the file):

- shared: what every account sees anyway, Browse pages (``learn``) and the library (``library``), with ``place`` the
  position in a Browse list. Kept as one small JSON file in the cache dir, written at most every FLUSH_SECONDS: ids,
  names, kind, year, poster, popularity, place and an in-library flag. The first start without the file reads the
  cache's Browse pages once (``_seed``), never its search answers or title sheets.
- an account's own: its search answers (``Own``), suggested to that account only, in memory, at most OWN_TITLES each,
  never written and forgotten at sign-out (``forget``) or a restart.

Rank: the library first, then names exactly as typed, then the catalog's popularity, then the place. Never by what an
account did (review of #116: with a few family members, counts summed over accounts are one person's history). At
most MAX_TITLES shared (library titles are never trimmed). The library flag is the Library listing's own rule
(``routers.library.collection``: a title with a finished file); a title whose only file is a download still coming is
never one, whoever asks (PT-13)."""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import functools
import json
import logging
import os
import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.entertainment import (
    Title,
    artwork,
    fold,
    hearing,
    is_adult,
    match,
    name_has,
    same_name,
    text,
    typo_of,
    words,
)
from app.family import adult_name

log = logging.getLogger(__name__)
MAX_TITLES = 4000
FLUSH_SECONDS = 300.0
PER_GROUP = 6  # the box shows 3 a group; the rest lets the web drop one it already shows without asking again
FILE_NAME = "titles.json"
FILE_VERSION = 4  # 3: no counts or times; 4: no search answers (an older file is seeded again)
NO_PLACE = 99
OWN_TITLES = 200  # an account's own searched titles kept, the newest
OWN_ACCOUNTS = 64  # accounts with such titles kept, the latest to search
FIELDS = ("id", "kind", "title", "year", "poster", "popularity")
NEAR_TITLES = 3  # "Did you mean" names at most (nearest)
NEAR_CUTOFF = 0.75  # difflib's ratio: "harbr lights" is 0.96 alike "harbor lights"; noise like "zqxjvwpk" finds none


def _forms(name: str) -> tuple[str, ...]:
    """A name folded for matching, each form led by a space so a query matches at a word's start: punctuation dropped
    ("Spider-Man" is "spiderman") and as a space ("spider man")."""
    joined = " " + " ".join(words(name))
    spaced = " " + " ".join(re.sub(r"[^\w]+", " ", fold(name)).split())
    return (joined,) if joined == spaced else (joined, spaced)


@dataclass(slots=True)
class Entry:
    id: str
    kind: str
    title: str
    year: str = ""
    poster: str | None = None
    popularity: float | None = None
    library: bool = False
    # The best place it held in a catalog answer: search previews carry no popularity, so this stands in for
    # Cinemeta's own relevance ("The Matrix Reloaded" above "The Matrix Defence").
    place: int = NO_PLACE
    forms: tuple[str, ...] = ()
    plain: str = ""  # same_name(title): "exactly as typed" compares these

    def row(self) -> list[Any]:
        return [self.id, self.kind, self.title, self.year, self.poster, self.popularity, int(self.library), self.place]


def _entry(fields: dict[str, Any]) -> Entry:
    return Entry(**fields, forms=_forms(fields["title"]), plain=same_name(fields["title"]))


def _fields(item: Any) -> dict[str, Any] | None:
    """A catalog title (a Title or an API item dict) as the index keeps it, or None: not one (or an adult title)."""
    get = item.get if isinstance(item, Mapping) else lambda k, d=None: getattr(item, k, d)
    identity, kind, name = get("id"), get("kind"), get("title")
    if not (isinstance(identity, str) and re.fullmatch(r"tt\d{5,12}", identity) and kind in ("movie", "series")
            and isinstance(name, str) and name.strip()) or get("adult", False):
        return None
    popularity = get("popularity")
    return {"id": identity, "kind": kind, "title": name[:300], "year": str(get("year") or "")[:30],
            "poster": get("poster") if isinstance(get("poster"), str) else None,
            "popularity": float(popularity) if isinstance(popularity, int | float) else None}


def _raw_fields(raw: Any, kind: str) -> dict[str, Any] | None:
    """One cached Cinemeta meta, read lightly (no episodes, no full Title): the seed's parser."""
    if not isinstance(raw, dict) or is_adult(raw):
        return None
    identity = raw.get("imdb_id") or raw.get("id")
    popularity = raw.get("popularity")
    return _fields({"id": identity, "kind": kind, "title": text(raw.get("name") or "", 300),
                    "year": raw.get("releaseInfo") or raw.get("year") or "", "poster": artwork(raw.get("poster")),
                    "popularity": popularity if isinstance(popularity, int | float) else None})


class Own:
    """One account's searched titles, the newest OWN_TITLES, in memory only; ``place``: its own search's order."""

    def __init__(self) -> None:
        self.entries: OrderedDict[str, Entry] = OrderedDict()

    def learn(self, items: Iterable[Any]) -> None:
        for i, item in enumerate(items):
            if (fields := _fields(item)) is not None:
                self.entries.pop(fields["id"], None)
                self.entries[fields["id"]] = entry = _entry(fields)
                entry.place = i
        while len(self.entries) > OWN_TITLES:
            self.entries.popitem(last=False)

    def dropped_letter(self, query: str, kind: str, keep: Callable[[str], bool] | None = None) -> Entry | None:
        """One visible spelling among this member's recent results. Never complete a prefix."""
        prefix, _, last = " ".join(query.casefold().split()).rpartition(" ")
        if not prefix or len(last) < 3 or not last.isalpha():
            return None
        choice = None
        spelling = ""
        for entry in self.entries.values():
            if entry.kind != kind:
                continue
            start, _, word = " ".join(entry.title.casefold().split()).rpartition(" ")
            if start != prefix or len(word) != len(last) + 1 or not word.isalpha() or word.startswith(last):
                continue
            gap = next(i for i, char in enumerate(last) if char != word[i])
            if gap == 0 or word[gap + 1:] != last[gap:]:
                continue
            if keep is not None and not keep(entry.id):
                continue
            if spelling and word != spelling:
                return None
            if choice is None or entry.place < choice.place:
                choice, spelling = entry, word
        return choice


class TitleIndex:
    """Event loop only, except ``_read``/``_write``/``_seed``, which run in a worker thread on plain data."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.entries: dict[str, Entry] = {}
        # Day 34: library titles the catalog doesn't name (a film its search can't find: no id), by the Library's key
        # ("<kind>:<media id>"). Taught by every Library read, in memory only, the household's like the library flag.
        self.unmatched: dict[str, Entry] = {}
        self.accounts: OrderedDict[str, Own] = OrderedDict()  # never written
        self._accounts_lock = threading.Lock()  # forget() runs in sign-out's worker thread
        self.ready = False  # the file (or the seed) is in
        self._dirty = False
        self._flush: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self.everyone_gone: Callable[[], None] | None = None  # every member's own caches go with every session (of())

    # ----- learning

    def _put(self, fields: dict[str, Any]) -> tuple[Entry, bool]:
        """The entry for these fields, and whether that changed anything."""
        entry = self.entries.get(fields["id"])
        if entry is None:
            entry = self.entries[fields["id"]] = _entry(fields)
            return entry, True
        new = {**fields, "year": fields["year"] or entry.year, "poster": fields["poster"] or entry.poster,
               "popularity": entry.popularity if fields["popularity"] is None else fields["popularity"]}
        if all(getattr(entry, k) == new[k] for k in FIELDS):
            return entry, False
        if entry.title != new["title"]:
            entry.forms, entry.plain = _forms(new["title"]), same_name(new["title"])
        for k in FIELDS:
            setattr(entry, k, new[k])
        return entry, True

    def learn(self, items: Iterable[Any], start: int | None = 0) -> None:
        """A Browse page's titles (shared: every account sees them), ``start`` the first's place in its list; None: a
        list not in the catalog's order (a sorted Browse), which sets no place."""
        changed = False
        for i, item in enumerate(items):
            if (fields := _fields(item)) is not None:
                entry, put = self._put(fields)
                place = NO_PLACE if start is None else start + i
                changed |= put or place < entry.place
                entry.place = min(entry.place, place)
        self._changed(force=changed)

    def own(self, username: str) -> Own:
        """That account's own searched titles (made on first use; the latest OWN_ACCOUNTS kept)."""
        with self._accounts_lock:
            found = self.accounts.pop(username, None) or Own()
            self.accounts[username] = found
            while len(self.accounts) > OWN_ACCOUNTS:
                self.accounts.popitem(last=False)
            return found

    def ended(self, digests: set[str] | None) -> None:
        """A sessions-ended listener (AuthService.revoke_listeners): every session at once (None, an admin password
        change) takes every account's own, and the catalog's per-member caches (PT-88); one sign-out goes through
        forget(username) from its route."""
        if digests is None:
            self.forget()
            if self.everyone_gone is not None:
                self.everyone_gone()

    def forget(self, username: str | None = None) -> None:
        """An account signed out (None: every account's sessions ended): its searched titles go."""
        with self._accounts_lock:
            if username is None:
                self.accounts.clear()
            else:
                self.accounts.pop(username, None)

    def library(self, titles: Iterable[Any], unmatched: Iterable[tuple[str, str, str, str]] = ()) -> None:
        """The library's titles now (each with a finished file): the flag moves to exactly these. ``unmatched``: those
        the catalog has no title for, as (key, kind, name, year), which suggestions list and the respell never
        overrides (day 34, docs/PLAY-NOW.md "Day 34: find what you own"), but never a name family.adult_name flags."""
        self.unmatched = {key: Entry(id=key, kind=kind, title=name[:300], year=str(year or "")[:30], library=True,
                                     forms=_forms(name), plain=same_name(name))
                          for key, kind, name, year in unmatched
                          # no catalog entry, so no is_adult: the name rule keeps an adult name out (review of #473)
                          if kind in ("movie", "series") and name.strip() and not adult_name(name)}
        wanted, changed = set(), False
        for title in titles:
            if (fields := _fields(title)) is not None:
                entry, put = self._put(fields)
                changed |= put or not entry.library
                entry.library = True
                wanted.add(fields["id"])
        for entry in self.entries.values():
            if entry.library and entry.id not in wanted:
                entry.library, changed = False, True
        self._changed(force=changed)

    def known(self, kind: str, identity: str, username: str) -> Title | None:
        """Day 27 (docs/GET-AND-PLAY.md "Day 27: the sheet never waits on a slow catalog"): that title as ``username``
        has already been shown it, a shared entry or its own searched titles (never another account's), or None."""
        entry = self.entries.get(identity)
        if entry is None:
            with self._accounts_lock:
                own = self.accounts.get(username)
            entry = own.entries.get(identity) if own is not None else None
        if entry is None or entry.kind != kind:
            return None
        return Title(id=entry.id, kind=entry.kind, title=entry.title, year=entry.year, poster=entry.poster,
                     popularity=entry.popularity)

    def household(self, kind: str, identity: str) -> bool:
        """That title is one every member is shown, a shared entry: the library or a Browse list (the catalog's
        ``household``, PT-88). Never an account's own searched titles."""
        entry = self.entries.get(identity)
        return entry is not None and entry.kind == kind

    def _changed(self, force: bool = True) -> None:
        if not force:
            return
        if len(self.entries) > MAX_TITLES + MAX_TITLES // 20:
            self._trim()
        self._dirty = True
        if self._flush is None and self.path is not None:
            with contextlib.suppress(RuntimeError):  # no running loop (a test's direct call): saved by save()
                self._flush = asyncio.get_running_loop().call_later(FLUSH_SECONDS, self._flush_now)

    def _trim(self) -> None:
        kept = sorted(self.entries.values(), key=lambda e: (not e.library, -(e.popularity or 0), e.place))
        self.entries = {e.id: e for e in kept[:MAX_TITLES]}

    # ----- answering

    def suggest(self, query: str, own: Own | None = None, per_group: int = PER_GROUP,
                keep: Callable[[str], bool] | None = None) -> dict[str, list[Entry]]:
        """``{"library", "movie", "series"}``: names with a word starting with what is typed (the whole phrase), from
        the shared titles and ``own``, the asking account's own (a shared one wins: its library flag and place).
        ``keep`` (day 36): only titles it allows (a person's ratings level) count, before the typo fallback and group
        caps, so hidden or unmatched titles neither suppress typo fallback nor crowd out allowed titles."""
        typed = {f for f in _forms(query) if f.strip()}
        found: dict[str, list[Entry]] = {"library": [], "movie": [], "series": []}
        if not typed:
            return found
        wanted = same_name(query)
        mine = [e for e in (own.entries.values() if own else ()) if e.id not in self.entries]
        hits = [e for e in (*self.entries.values(), *mine, *self.unmatched.values())
                if (keep is None or keep(e.id)) and any(t in f for f in e.forms for t in typed)]

        def rank(e: Entry) -> tuple[bool, float, int, bool, int, str]:
            starts = any(f.startswith(t) for f in e.forms for t in typed)
            return (e.plain != wanted, -(e.popularity or 0), e.place, not starts, len(e.title), e.title)

        hits.sort(key=rank)
        # Round 13 (docs/PLAY-NOW.md "Round 13"): no library title starts as typed: the library's titles a typo away
        # (entertainment.typo_of), so "the matirx" still offers your own copy, as the catalog's search does. #130: or
        # one that sounds like it ("blooey" for Bluey), unless a title has exactly the name typed: a sound-alike of
        # yours would go above it (the box lists yours first).
        if not any(e.library for e in hits):
            like = None if any(e.plain == wanted for e in hits) else hearing(query)
            hits += sorted((e for e in (*self.entries.values(), *self.unmatched.values())
                            if e.library and (keep is None or keep(e.id))
                            and (typo_of(query, e.title) or (like is not None and like(e.title)))), key=rank)
        for e in hits:
            # An unmatched title has no catalog page to open: only the library lists it.
            for group in ("library",) if e.id in self.unmatched else ("library", e.kind) if e.library else (e.kind,):
                if len(found[group]) < per_group:
                    found[group].append(e)
        return found

    def names(self, query: str, keep: Callable[[str], bool] | None = None) -> bool:
        """#130: whether a known title (shared or unmatched) has exactly the name typed, so no sound-alike of a library
        title goes above it (the results page lists your library first). ``keep`` (a person with a ratings level, as
        ``owns``): only titles it allows count, so a title that person never sees hides nothing from them."""
        wanted = same_name(query)
        return any(e.plain == wanted and (keep is None or keep(e.id))
                   for e in (*self.entries.values(), *self.unmatched.values()))

    def owns(self, query: str, keep: Callable[[str], bool] | None = None) -> bool:
        """Day 34: a library title (matched or not) whose name holds what was typed, the way the Library's own search
        reads it. The catalog never respells a query that names one: "Sintel" is not a typo of "Intel". ``keep`` (day
        36, a person with a ratings level): only the titles it allows count, so an unmatched or hidden file's name
        changes nothing that person sees (an unmatched key has no rating: never kept)."""
        return len(same_name(query)) >= 3 and any(
            name_has(query, e.title) for e in (*self.entries.values(), *self.unmatched.values())
            if e.library and (keep is None or keep(e.id)))

    def nearest(self, query: str, own: Own | None = None, kind: str | None = None, n: int = NEAR_TITLES,
                keep: Callable[[str], bool] | None = None) -> list[str]:
        """Day 30 (docs/PLAY-NOW.md "Day 30: clean suggestions"): "Did you mean" names for a search that found
        nothing, of that kind, from the shared titles and ``own`` (the asking account's, never another's): the
        closest to what was typed, at least NEAR_CUTOFF alike (difflib). None close: none, a name is never made up.
        ``keep`` (day 36 review M3): only titles it allows (a person's ratings level) are named."""
        wanted = same_name(query)
        if len(wanted) < 3:
            return []
        names: dict[str, str] = {}
        for e in (*self.entries.values(), *(own.entries.values() if own else ())):
            if kind in (None, e.kind) and e.plain and (keep is None or keep(e.id)):
                names.setdefault(e.plain, e.title)
        return [names[p] for p in difflib.get_close_matches(wanted, list(names), n, NEAR_CUTOFF)]

    @staticmethod
    def item(entry: Entry, query: str) -> dict[str, Any]:
        """An entry as the catalog's search items are (the web's openTitle reads the same fields)."""
        title = Title(id=entry.id, kind=entry.kind, title=entry.title, year=entry.year, poster=entry.poster,
                      popularity=entry.popularity)
        return {**title.model_dump(exclude={"episodes"}), "episodes": [], "disambiguator": None,
                "match": match(title, query)}

    # ----- the file

    def start(self, db: Any) -> None:
        """Read the file (or seed from the catalog cache) in a worker thread; answers meanwhile hold what is learnt."""
        task = asyncio.create_task(self._load(db))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _load(self, db: Any) -> None:
        try:
            rows, seeded = await asyncio.to_thread(self._read)
            if rows is None:
                rows, seeded = await asyncio.to_thread(self._seed, db), True
        except Exception as exc:  # noqa: BLE001 - an unreadable file or cache: start empty, learn as usual
            log.warning("title index not loaded", extra={"error": repr(exc)[:200]})
            rows, seeded = [], False
        for row in rows:
            try:
                fields = _fields(dict(zip(FIELDS, row[:6], strict=True)))
                library, place = bool(row[6]), int(row[7])
            except (TypeError, ValueError):  # a row the file doesn't hold as written: skipped
                continue
            if fields is None:
                continue
            entry = self.entries.get(fields["id"])
            if entry is None:  # one learnt since the start keeps its newer fields and flag
                entry = self.entries[fields["id"]] = _entry(fields)
                entry.library = library
            entry.place = min(entry.place, place)
        self.ready = True
        if seeded or len(self.entries) > MAX_TITLES:
            self._changed()

    def _read(self) -> tuple[list[list[Any]] | None, bool]:
        if self.path is None:
            return [], False
        try:
            body = json.loads(self.path.read_text("utf-8"))
        except FileNotFoundError:
            return None, False
        rows = body.get("titles") if isinstance(body, dict) and body.get("v") == FILE_VERSION else None
        if not isinstance(rows, list):
            return None, False  # another version's file: seeded again
        return [r for r in rows if isinstance(r, list) and len(r) == 8], False

    @staticmethod
    def _seed(db: Any) -> list[list[Any]]:
        """The catalog cache's Browse pages (Cinemeta's popular lists), read once (the first start with no file). Not
        its search answers or title sheets (``/meta/``): those are what some account looked for."""
        found: dict[str, list[Any]] = {}
        with db.connect() as conn:
            keys = [r[0] for r in conn.execute("SELECT key FROM entertainment_cache WHERE key >= '/catalog/' "
                                               "AND key < '/catalog0' AND key NOT LIKE '%search=%'")]
            for key in keys:
                cached = conn.execute("SELECT payload FROM entertainment_cache WHERE key=?", (key,)).fetchone()
                kind = "series" if key.split("/")[2:3] == ["series"] else "movie"
                skip = int(m[1]) if (m := re.search(r"skip=(\d+)", key)) else 0
                try:
                    metas = json.loads(cached[0]).get("metas") if cached is not None else None
                except (ValueError, AttributeError):
                    continue
                for i, raw in enumerate(metas if isinstance(metas, list) else []):
                    if (fields := _raw_fields(raw, kind)) is not None:
                        seeded = found.setdefault(fields["id"], [*fields.values(), 0, NO_PLACE])
                        seeded[7] = min(seeded[7], skip + i)
        return sorted(found.values(), key=lambda r: (r[7], -(r[5] or 0)))[:MAX_TITLES]

    def _flush_now(self) -> None:
        self._flush = None
        if not self._dirty:
            return
        self._dirty = False
        rows = [e.row() for e in self.entries.values()]
        task = asyncio.create_task(asyncio.to_thread(self._write, rows))
        self._tasks.add(task)
        task.add_done_callback(self._written)

    def _written(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            log.warning("title index not saved", extra={"error": repr(exc)[:200]})
            self._changed()  # tried again later

    def save(self) -> None:
        """Write the file now (blocking): tests, and a caller that has no loop."""
        self._dirty = False
        self._write([e.row() for e in self.entries.values()])

    def _write(self, rows: list[list[Any]]) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_suffix(".part")
        part.write_text(json.dumps({"v": FILE_VERSION, "titles": rows}, separators=(",", ":")), "utf-8")
        os.replace(part, self.path)


def of(state: Any) -> TitleIndex:
    """The app's index, made and loaded on first use (a route: there is a running loop)."""
    index: TitleIndex | None = getattr(state, "_titles", None)
    if index is None:
        settings = state.settings
        index = TitleIndex((settings.cache_dir or settings.data_dir / "cache") / FILE_NAME)
        state._titles = index
        state.auth.revoke_listeners.append(index.ended)
        if (catalog := getattr(state, "entertainment", None)) is not None:
            catalog.household = index.household  # PT-88: household titles answer every member from the shared rows
        index.everyone_gone = functools.partial(_member_caches, state, None)
        index.start(state.db)
    return index


def _member_caches(state: Any, username: str | None) -> None:
    """Drop that member's (None: every member's) own caches: the catalog's rows and parsed titles, its serialized
    title sheets, the name its image files are made under and its Downloads name index (PT-88, PT-88b)."""
    from app import display

    catalog = getattr(state, "entertainment", None)
    if catalog is not None:
        catalog.forget_account(username)
    bodies = getattr(state, "_title_bodies", None)
    names: Any = getattr(state, "_art_members", None)
    for kept in (bodies, names, display._catalog):
        if kept is not None:
            if username is None:
                kept.clear()
            else:
                kept.pop(username, None)
    # Day 27 review n1: its title reads still out (routers.entertainment.title_soon), keyed (username, kind, id): a
    # name made again within the catalog's wait joined the old account's read.
    reads: dict[tuple[str, str, str], Any] | None = getattr(state, "_title_reads", None)
    if reads is not None:
        for key in [k for k in list(reads) if username is None or k[0] == username]:  # list(): one atomic copy
            reads.pop(key, None)


def forget(state: Any, username: str) -> None:
    """That account signed out: its own searched titles go (routers.auth.logout, the admin's sign-out and delete), and
    with them its own catalog caches (PT-88: a name made again inherits nothing)."""
    index: TitleIndex | None = getattr(state, "_titles", None)
    if index is not None:
        index.forget(username)
    _member_caches(state, username)
