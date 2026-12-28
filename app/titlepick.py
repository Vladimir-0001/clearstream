"""An administrator's "Wrong title?": the right title for a library file, over our own reading.

The choice belongs to the files on this server. It never renames one, never moves anybody's
place, and never makes two files copies of each other. How it behaves: docs/EPISODES.md.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import unicodedata
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from .formats import VIDEO_SUFFIXES
from .releases import JUNK, LANGUAGES, QUALITY_TOKENS, normalize

log = logging.getLogger(__name__)

Row = Mapping[str, Any] | sqlite3.Row
# Library folder, the show's folder, the name we read there and its year.
Key = tuple[int, str, str, str]
# What the corrected files read as: ("movie" or "series", year) -> the names (``_words``).
Names = dict[tuple[str, str], set[str]]
# A corrected name carries its title's id, so every grouping keeps it apart from a guess.
_TAG = re.compile(r"/(tt\d{5,12}|none\d*)$")
_SEASON = re.compile(r"(?i)\bs\d{1,2}\b")
_PART = re.compile(r"(?i)\b(?:part|pt|cd|dvd|dis[ck]|vol|volume)[ ._-]*(?:\d{1,2}|[ivx]{1,4})\b")
# What may follow a film's name without making it another film.
_EDITION = frozenset({
    "extended", "director", "directors", "s", "cut", "dc", "final", "edition", "version", "remaster", "remastered",
    "uncut", "imax", "theatrical", "unrated", "criterion", "proper", "repack", "internal", "multi", "dual", "complete",
    "eng", "english", "subbed", "dubbed", "subs"})
_RELEASE = (QUALITY_TOKENS - _EDITION) | {"blu", "bd", "br", "hd", "fhd", "hq"}


class PickRefused(ValueError):
    """This choice doesn't fit the file; the message is for the person."""


@dataclass(frozen=True)
class Pick:
    kind: str
    title_id: str  # "" = none of these: show the file's own name
    title: str = ""
    year: str = ""


@dataclass(frozen=True)
class _State:
    files: dict[int, Pick] = field(default_factory=dict)
    shows: dict[Key, Pick] = field(default_factory=dict)
    films: dict[str, Pick] = field(default_factory=dict)  # what counts as a copy (_copy_key) -> its title
    names: Names = field(default_factory=dict)  # of both: no other file can take a correction over
    generation: int = 0


# Read without a lock (one swap replaces it whole); written under _writing only.
_state = _State()
_writing = threading.RLock()


def generation() -> int:
    """Goes up whenever a file's title may have changed: what was worked out before is stale."""
    return _state.generation


def picked(media_id: int) -> Pick | None:
    return _state.files.get(media_id)


def tag(name: str) -> str | None:
    """The title id a corrected name carries, "" for "none of these", None for our own guess."""
    found = _TAG.search(name)
    return None if found is None else found[1] if found[1].startswith("tt") else ""


def shown(name: str) -> str:
    return _TAG.sub("", name)


def _raw(row: Row) -> tuple[str, str, str]:
    from .routers.library import identity_source

    return identity_source(row)[:3]


def _words(name: str) -> str:
    """The name to compare. ``normalize`` drops the letters it can't write in ASCII: two Japanese names read alike."""
    if name.isascii():
        return normalize(name)
    folded = "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))
    if any(c.isalnum() and not c.isascii() for c in folded):
        return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", name).casefold()))
    return normalize(name)


def _home(folder: str, name: str) -> str:
    """The folder a show lives in: a weekly release and a season pack bring their own, so it's the one around it."""
    from .routers.library import MARKER, _split_year

    home = PurePosixPath(folder)
    while home.name:
        text = re.sub(r"[._]+", " ", home.name)
        season = _SEASON.search(text)
        if not MARKER.search(text) and not (
                season and name and _words(_split_year(text[: season.start()])[0]) == name):
            break
        home = home.parent
    return str(home)


def _key(row: Row, raw: tuple[str, str, str]) -> Key:
    from .routers.library import show_folder

    root, folder = show_folder(dict(row))
    name = _words(raw[1])
    return int(root), _home(folder, name), name, raw[2]


def _apart(stem: str, year: str, own: bool) -> str:
    """What a film's file name says beyond its title, year and release: a part or an extra is no copy of the film.
    ``own`` False: its folder names the film, so the whole file name counts."""
    from .routers.library import QUALITY

    at, quality = stem.rfind(year) if year else -1, QUALITY.search(stem)
    tail = stem if not own else stem[at + 4:] if at >= 0 else stem[quality.start():] if quality else ""
    tokens, words = re.findall(r"\w+", tail.casefold()), []
    for token in tokens if own else ():
        if token in _EDITION or token in LANGUAGES:
            continue
        if token in _RELEASE or QUALITY.fullmatch(token):
            break
        words.append(token)
    words += [normalize(part) for part in _PART.findall(tail)] + [token for token in tokens if token in JUNK]
    return " ".join(dict.fromkeys(words))


def _copy_key(row: Row, raw: tuple[str, str, str]) -> str:
    """Two files with this in common are copies of one film (or of one episode that is really a film), however they
    were released. "" = nothing counts as a copy of this file."""
    from .routers.library import QUALITY, _split_year, identity_source, nameless
    from .watch import library_episodes

    if row["kind"] != "video" or nameless(*raw):
        return ""
    path = PurePosixPath(str(row["rel_path"]))
    stem = re.sub(r"[._]+", " ", path.stem)
    root, folder, name, year = _key(row, raw)
    what: list[Any]
    if not name:
        return ""
    if raw[0] == "series":
        season, numbers = library_episodes(str(path))
        quality = QUALITY.search(stem)
        which = [season, *sorted(numbers)] if season is not None and numbers else [
            _words(stem[: quality.start()] if quality else stem)]
        what = ["episode", root, folder, name, year, *which]
    else:
        said = _apart(stem, year, identity_source(dict(row))[3])
        if year:
            what = ["film", name, year, said]
        else:  # many films share a name: without a year, only what lies in the same folder
            home = path.parent
            if _words(_split_year(re.sub(r"[._]+", " ", home.name))[0]) == name:
                home = home.parent
            what = ["file", root, str(home), name, said]
    return json.dumps(what, ensure_ascii=False)


def _names(films: Iterable[str], shows: Iterable[Key]) -> tuple[Names, set[str], set[tuple[int, str]]]:
    """What a file must read as to have one of these copy or show keys, and where it must be: its path has one of the
    years in it, or lies in one of the (library folder, folder)s. Reading a name costs far more than looking there."""
    names: Names = {}
    years: set[str] = set()
    homes: set[tuple[int, str]] = set()
    for key in shows:
        names.setdefault(("series", key[3]), set()).add(key[2])
        homes.add(key[:2])
    for what, *rest in map(json.loads, films):
        if what == "film":
            names.setdefault(("movie", rest[1]), set()).add(rest[0])
            years.add(rest[1])
        else:
            names.setdefault(("series", rest[3]) if what == "episode" else ("movie", ""), set()).add(rest[2])
            homes.add((rest[0], rest[1]))
    return names, years, homes


def _reads_like(names: Names, raw: tuple[str, str, str]) -> bool:
    return (some := names.get((raw[0], raw[2]))) is not None and _words(raw[1]) in some


def _alike(rows: list[sqlite3.Row], films: Iterable[str],
           shows: Iterable[Key]) -> list[tuple[sqlite3.Row, tuple[str, str, str]]]:
    """The files that may have one of these keys. After every scan and every new file it goes through the whole library,
    so only what lies where a match can is read, and only what reads alike is left for the slow full key."""
    names, years, homes = _names(films, shows)
    if not names:
        return []
    year = re.compile("|".join(map(re.escape, sorted(years)))) if years else None

    def near(root: int, path: str) -> bool:
        if year is not None and year.search(path):
            return True
        return bool(homes) and ((root, ".") in homes or any(
            (root, path[: at.start()]) in homes for at in re.finditer("/", path)))

    return [(row, raw) for row in rows
            if near(row["root_index"], row["rel_path"]) and _reads_like(names, raw := _raw(row))]


def of(row: Row, raw: tuple[str, str, str] | None = None) -> Pick | None:
    now = _state
    if not now.files and not now.shows and not now.films:
        return None
    keys = row.keys()
    if "id" not in keys or row["id"] is None:
        return None
    if (own := now.files.get(int(row["id"]))) is not None:
        return own
    if not (now.shows or now.films) or "root_index" not in keys or row["kind"] != "video":
        return None
    return _rule(now, row, raw or _raw(row))


def _rule(now: _State, row: Row, raw: tuple[str, str, str]) -> Pick | None:
    """The correction a file nobody corrected itself takes: its other copy's, else its show's."""
    if not _reads_like(now.names, raw):
        return None
    if now.films and (pick := now.films.get(_copy_key(row, raw))) is not None:
        return pick
    return now.shows.get(_key(row, raw)) if raw[0] == "series" else None


def coming(name: str, path: str = "") -> Pick | None:
    """The correction a download's file will take once it's here, so the wrong title isn't back while it's fetched.
    ``path``: where it's saved in the downloads folder, when that is known."""
    now = _state
    if not name or not (now.shows or now.films):
        return None
    base = PurePosixPath(path if path not in ("", ".") else name)
    here = str(base) if base.suffix.lower() in VIDEO_SUFFIXES else f"{base}/{PurePosixPath(name).name}.mkv"
    paths = [here, name if PurePosixPath(name).suffix.lower() in VIDEO_SUFFIXES else f"{name}.mkv"]
    for one in dict.fromkeys(paths):
        row = {"root_index": 0, "rel_path": one, "kind": "video"}
        if (pick := _rule(now, row, _raw(row))) is not None:
            return pick
    season = _SEASON.search(re.sub(r"[._]+", " ", base.name))
    if season and now.shows:  # a season pack: its episodes' names aren't known yet
        row = {"root_index": 0, "rel_path": f"{base}/{base.name[: season.start()]}S01E01.mkv", "kind": "video"}
        raw = _raw(row)
        return now.shows.get(_key(row, raw)) if raw[0] == "series" else None
    return None


def applied(row: Row, raw: tuple[str, str, str]) -> tuple[str, str, str]:
    """What the file counts as: (kind, name, year), the name tagged when somebody corrected it."""
    pick = of(row, raw)
    if pick is None:
        return raw
    if pick.title_id:
        return pick.kind, f"{pick.title}/{pick.title_id}", pick.year[:4]
    if raw[0] == "series":
        return raw[0], f"{raw[1]}/none", raw[2]
    return raw[0], f"{PurePosixPath(str(row['rel_path'])).stem}/none{row['id']}", ""


def _videos(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT id, root_index, rel_path, kind FROM media WHERE kind='video'").fetchall()


@dataclass(frozen=True)
class Group:
    """The files one choice covers: a film's own file, or a show's episodes read alike in one folder."""

    kind: str  # what we read: "movie" or "series"
    name: str
    year: str
    folder: str
    rows: list[sqlite3.Row]
    pick: Pick | None


def groups(conn: sqlite3.Connection, media_ids: Collection[int]) -> list[Group]:
    """The groups these files are in, in library order. LookupError when one isn't in the library any more."""
    asked, videos = set(media_ids), _videos(conn)
    read = {row["id"]: (row, _raw(row)) for row in videos if row["id"] in asked}
    if missing := asked - set(read):
        raise LookupError(min(missing))
    shows = {_key(row, raw) for row, raw in read.values() if raw[0] == "series"}
    read |= {row["id"]: (row, raw) for row, raw in _alike(videos, (), shows)}
    held: dict[Any, tuple[tuple[str, str, str], list[sqlite3.Row]]] = {}
    for ident in (row["id"] for row in videos if row["id"] in read):
        row, raw = read[ident]
        held.setdefault(_key(row, raw) if raw[0] == "series" else ident, (raw, []))[1].append(row)
    out = []
    for raw, rows in held.values():
        if any(row["id"] in asked for row in rows):
            folder = PurePosixPath(rows[0]["rel_path"]).parent.as_posix()
            out.append(Group(*raw, _key(rows[0], raw)[1] if raw[0] == "series" else folder, rows, of(rows[0], raw)))
    return sorted(out, key=lambda group: (group.name.casefold(), group.year, group.folder))


_INSERT = (
    "INSERT INTO title_pick(media_id,root_index,folder,name,read_year,read_kind,"
    "kind,title_id,title,title_year,copies,passed) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)"
)


def _forget(conn: sqlite3.Connection, read_kind: str, rows: list[sqlite3.Row]) -> None:
    conn.executemany("DELETE FROM title_pick WHERE media_id=?", [(row["id"],) for row in rows])
    if read_kind == "series":
        # The show's rule outlives its episodes; it goes with the choice, not with a file.
        conn.execute(
            "DELETE FROM title_pick WHERE media_id IS NULL AND root_index=? AND folder=? AND name=? AND read_year=?",
            _key(rows[0], _raw(rows[0])),
        )


def choose(conn: sqlite3.Connection, media_ids: Collection[int], pick: Pick | None) -> list[int]:
    """Store a choice for these files' groups (None = back to our guess) and use it at once: all of them or, when it
    doesn't fit one, none. Returns the files whose title it may have changed, their copies too."""
    with _writing:
        refresh(conn)
        covered = groups(conn, media_ids)
        if pick is not None and pick.title_id and pick.kind != "series" and any(
                group.kind == "series" and len(group.rows) > 1 for group in covered):
            raise PickRefused("These are several episodes, so they can’t be one film. Pick the show instead.")
        asked = {row["id"] for group in covered for row in group.rows}
        followed: set[int] = set()
        conn.execute("BEGIN IMMEDIATE")
        try:
            for group in covered:
                mine = None if pick is None else pick if pick.title_id else Pick(group.kind, "")
                followed |= _follow(conn, group.rows, mine, asked)
                _forget(conn, group.kind, group.rows)
                if mine is not None:
                    conn.executemany(_INSERT, [_stored(row, mine) for row in group.rows])
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        refresh(conn)
        same = None if pick is None else (pick.kind, pick.title_id)
        changed = [row["id"] for group in covered for row in group.rows
                   if pick is None or not pick.title_id or group.pick is None
                   or (group.pick.kind, group.pick.title_id) != same]
        return changed + sorted(followed)


def _follow(conn: sqlite3.Connection, rows: list[sqlite3.Row], new: Pick | None, asked: Collection[int]) -> set[int]:
    """A new answer for these files is one for the copies that took theirs too. A different answer about a copy that
    took it over is about that copy only; undoing it says the title was never right, for all of them."""
    followed: set[int] = set()
    waiting = conn.execute("SELECT id, media_id FROM title_pick WHERE copies='' AND media_id IS NOT NULL").fetchall()
    alone = {row["media_id"]: row["id"] for row in waiting}
    alone_keys = {ident: _copy_key(row, _raw(row)) for row in (_videos(conn) if alone else ())
                  if (ident := alone.get(row["id"])) is not None}
    for row in rows:
        if not (copy := _copy_key(row, _raw(row))):
            continue
        conn.execute("DELETE FROM title_pick WHERE media_id IS NULL AND copies=?", (copy,))
        mine = conn.execute("SELECT kind,title_id,passed FROM title_pick WHERE media_id=?", (row["id"],)).fetchone()
        if mine is not None and not (mine["passed"] and new is not None):
            others = [other for other in conn.execute(
                "SELECT id, media_id FROM title_pick WHERE copies=? AND kind=? AND title_id=? AND (passed=1 OR ?)",
                (copy, mine["kind"], mine["title_id"], bool(mine["passed"]))) if other["media_id"] not in asked]
            if new is None:
                conn.executemany("DELETE FROM title_pick WHERE id=?", [(other["id"],) for other in others])
            else:
                conn.executemany("UPDATE title_pick SET kind=?,title_id=?,title=?,title_year=? WHERE id=?",
                                 [(new.kind, new.title_id, new.title, new.year, other["id"]) for other in others])
            followed |= {other["media_id"] for other in others}
        # The files that read alike have changed: refresh decides again who shares.
        conn.execute("UPDATE title_pick SET copies=NULL WHERE copies=?", (copy,))
        conn.executemany("UPDATE title_pick SET copies=NULL WHERE id=?",
                         [(ident,) for ident, key in alone_keys.items() if key == copy])
    return followed


def _stored(row: sqlite3.Row, pick: Pick, copies: str | None = None, passed: int = 0) -> tuple[Any, ...]:
    raw = _raw(row)
    return (row["id"], *_key(row, raw), raw[0], pick.kind, pick.title_id, pick.title, pick.year, copies, passed)


def refresh(conn: sqlite3.Connection) -> None:
    """Follow the files: a moved one keeps its title, a new copy takes the one it replaces or joins, a new episode its
    show's.

    Call it outside a transaction, after the library's rows changed.
    """
    global _state
    with _writing:
        picks = conn.execute(
            "SELECT p.*, m.rel_path AS now_path, m.root_index AS now_root, m.kind AS now_kind "
            "FROM title_pick p LEFT JOIN media m ON m.id=p.media_id ORDER BY p.id"
        ).fetchall()
        own: dict[int, Pick] = {}
        shows: dict[Key, set[Pick]] = {}
        said: dict[str, dict[tuple[str, str], Pick]] = {}  # copies -> the answers about them
        blocked: set[str] = set()
        undecided: list[tuple[int, str, Pick]] = []
        drop: list[tuple[int]] = []
        move: list[tuple[Any, ...]] = []
        copies: list[tuple[str | None, int]] = []
        resting: set[Any] = set()
        for row in picks:
            pick = Pick(row["kind"], row["title_id"], row["title"], row["title_year"])
            key: Key = (row["root_index"], row["folder"], row["name"], row["read_year"])
            read_kind = row["read_kind"]
            alone = read_kind != "series" or pick.kind != "series"  # about one film, not about a show
            if row["media_id"] is None:
                rest: Any = (row["copies"], pick.kind, pick.title_id) if alone else (key[0], _home(*key[1:3]), *key[2:])
                if rest in resting or (alone and not row["copies"]):
                    drop.append((row["id"],))
                    continue
                resting.add(rest)
                if alone:
                    said.setdefault(row["copies"], {})[pick.kind, pick.title_id] = pick
                    continue
                if rest != key:
                    key = rest
                    move.append((*key, read_kind, row["id"]))
            else:
                own[row["media_id"]] = pick
                there = {"root_index": row["now_root"], "rel_path": row["now_path"], "kind": row["now_kind"]}
                raw = _raw(there)
                if (raw[0], *_key(there, raw)) != (read_kind, *key):
                    read_kind, key = raw[0], _key(there, raw)
                    move.append((*key, read_kind, row["id"]))
                if read_kind != "series" or pick.kind != "series":
                    copy, kept = _copy_key(there, raw), row["copies"]
                    if kept is None or (kept and kept != copy):
                        undecided.append((row["id"], copy, pick))
                    elif copy and kept:
                        said.setdefault(copy, {})[pick.kind, pick.title_id] = pick
                    elif copy:
                        blocked.add(copy)
                elif row["copies"] is not None:
                    copies.append((None, row["id"]))
            if read_kind == "series":
                shows.setdefault(key, set()).add(pick)
        asked = {*said, *(copy for _, copy, _ in undecided if copy)}
        ruled = [key for key, answers in shows.items() if any(pick.kind == "series" for pick in answers)]
        free = _alike([row for row in _videos(conn) if row["id"] not in own], asked, ruled) if asked or ruled else []
        alike: dict[str, list[tuple[sqlite3.Row, tuple[str, str, str]]]] = {}
        for row, raw in free if asked else ():
            alike.setdefault(_copy_key(row, raw), []).append((row, raw))
        for ident, copy, pick in undecided:
            # Another file already reads the same and nobody corrected it: it may be the film its name says.
            if not copy or copy in alike:
                copies.append(("", ident))
                blocked.add(copy)
            else:
                copies.append((copy, ident))
                said.setdefault(copy, {})[pick.kind, pick.title_id] = pick
        # Two different answers for one name: nobody can tell which, so our guess stays.
        films = {copy: next(iter(answers.values())) for copy, answers in said.items()
                 if len(answers) == 1 and copy not in blocked}
        joined: list[tuple[Any, ...]] = []
        for copy, pick in films.items():
            for row, raw in alike.get(copy, ()):
                own[row["id"]] = pick
                joined.append(_stored(row, pick, copy, 1))
                if raw[0] == "series":
                    shows.setdefault(_key(row, raw), set()).add(pick)
        rules = {key: next(iter(answers)) for key, answers in shows.items() if len(answers) == 1}
        rules = {key: pick for key, pick in rules.items() if pick.kind == "series"}
        for row, raw in free if rules else ():
            if row["id"] in own or raw[0] != "series":
                continue
            if (inherited := rules.get(_key(row, raw))) is not None:
                own[row["id"]] = inherited
                joined.append(_stored(row, inherited))
        if (own, rules, films) != (_state.files, _state.shows, _state.films):
            _state = _State(own, rules, films, _names(films, rules)[0], _state.generation + 1)
        if drop or move or joined or copies:
            _keep(conn, drop, move, joined, copies)


def _keep(conn: sqlite3.Connection, drop: list[Any], move: list[Any], joined: list[Any], copies: list[Any]) -> None:
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executemany("DELETE FROM title_pick WHERE id=?", drop)
            conn.executemany(
                "UPDATE title_pick SET root_index=?,folder=?,name=?,read_year=?,read_kind=? WHERE id=?", move
            )
            conn.executemany("UPDATE title_pick SET copies=? WHERE id=?", copies)
            conn.executemany(_INSERT.replace("INSERT", "INSERT OR IGNORE", 1), joined)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    except sqlite3.Error:
        # The choices are in use either way; the next scan writes this down.
        log.warning("Corrected titles could not be brought up to date with the library", exc_info=True)
