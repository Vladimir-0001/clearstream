"""A moved or renamed file keeps everyone's place (docs/LIBRARY-HEALTH.md "A moved or renamed file").

A place belongs to a library row, and a row is a path: a renamed file used to look like one film deleted and another
added, and every account's place went with the first. The indexer keeps a fingerprint of each file (``media_print``),
so a scan that misses a row can tell whether the same file is now somewhere else.

Only a certain match counts: the old path is really gone, the size is the same, the fingerprint is the same, and one
old row fits one new file. Anything less is a doubt (``Found.unsure``): nothing is moved, and the old row is kept when
someone has a place in it. With nobody's place there is nothing to lose, and a kept row would be a copy that can't play.
Two films are never merged.
"""

from __future__ import annotations

import hashlib
import logging
import os
import stat
import time
import unicodedata
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.db import Database

log = logging.getLogger(__name__)

PIECE = 64 * 1024
PIECES = 5  # spread over the file, its first and last bytes included; a smaller file is read whole
SETTLED = 300.0  # seconds a file must have been left alone before its fingerprint is kept (a download still writing)
TAKE_SECONDS = 10.0  # how long one round of taking fingerprints reads, after a scan
MATCH_SECONDS = 60.0  # how long one scan reads to find moved files; what it didn't get to is a doubt
BATCH = 50
SPARSE_MIN = 8 * 1024 * 1024  # as health.sparse: a file mostly never written is still downloading
SPARSE_SHARE = 0.9
# A row someone has a place in, or a chosen sound or subtitle track.
PLACED = ("SELECT media_id FROM user_playback UNION SELECT media_id FROM user_tracks "
          "UNION SELECT media_id FROM playback")
PERSONAL = ("user_playback", "user_tracks", "playback")


class Changed(OSError):
    """The file isn't the one asked about any more (its size differs, or it's no regular file)."""


@dataclass(frozen=True)
class Row:
    """A file as the library has it (``id`` 0: a new file, no row yet)."""

    root: int
    rel: str
    kind: str
    size: int
    mtime: float
    id: int = 0
    indexed_at: float = 0.0

    @property
    def key(self) -> tuple[int, str]:
        return self.root, self.rel


@dataclass
class Found:
    moves: list[tuple[Row, Row]] = field(default_factory=list)  # (old row, the new file it is now)
    carries: list[tuple[Row, Row]] = field(default_factory=list)  # (old row, the row of its other copy)
    unsure: set[tuple[int, str]] = field(default_factory=set)  # rows with a place that may have moved: nobody can tell


def sparse(st: os.stat_result) -> bool:
    return st.st_size >= SPARSE_MIN and st.st_blocks * 512 < SPARSE_SHARE * st.st_size


def fingerprint(path: Path, size: int) -> str | None:
    """The file's size and pieces of its bytes as one hash; None when it can't tell two files apart (empty, still
    downloading, or a piece with nothing in it). Raises OSError when it can't be read, ``Changed`` when it's another
    size."""
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK)  # never waits on a pipe with a film's name
    with os.fdopen(fd, "rb", buffering=0) as handle:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size != size:
            raise Changed("not the file that was listed")
        if size <= 0 or sparse(st):
            return None
        digest = hashlib.sha256(str(size).encode())
        whole = size <= PIECE * PIECES
        last = size - PIECE
        starts = range(0, size, PIECE) if whole else [last * n // (PIECES - 1) for n in range(PIECES)]
        for start in starts:
            handle.seek(start)
            want = min(PIECE, size - start)
            data = b""
            while len(data) < want:
                more = handle.read(want - len(data))
                if not more:
                    raise Changed("shorter than it was")
                data += more
            if not data.strip(b"\0"):
                return None  # never written (a download's gap), or nothing to tell it by
            digest.update(data)
        return digest.hexdigest()


def gone(path: Path) -> bool:
    """Really gone: "no such file", never "couldn't look"."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def moving_now(path: Path, since: float) -> bool:
    """Whether the folder a missing file was in changed after ``since`` (the scan's start): the file may have gone to
    a folder the scan had already read, so its new place isn't known yet."""
    for folder in path.parents:
        try:
            return os.stat(folder).st_mtime >= since
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return True
    return False


def _same_name(a: str, b: str) -> bool:
    return unicodedata.normalize("NFC", a).casefold() == unicodedata.normalize("NFC", b).casefold()


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samestat(os.lstat(a), os.lstat(b))
    except OSError:
        return False


def match(olds: Iterable[Row], files: Iterable[Row], *, path: Callable[[Row], Path],
          prints: dict[int, tuple[int, float, str]], placed: Collection[int], changed: Collection[int],
          doubtful_roots: Collection[int] = (), present: Callable[[int], bool] = lambda _: True) -> Found:
    """Where ``olds`` (rows whose file the scan missed) are now among ``files`` (what it found).

    ``prints``: row id -> (size, mtime, fingerprint) as stored. ``placed``: ids of rows with someone's place.
    ``changed``: ids of rows whose file changed in this scan. ``doubtful_roots``: folders that may not be the real
    drive. ``present``: whether an old row's own drive is there."""
    found = Found()
    by_size: dict[tuple[str, int], list[Row]] = {}
    for new in files:
        by_size.setdefault((new.kind, new.size), []).append(new)
    read: dict[tuple[int, str], str | None] = {}
    deadline = time.monotonic() + MATCH_SECONDS

    def print_of(row: Row) -> str | None:
        kept = prints.get(row.id) if row.id else None
        if kept is not None and kept[:2] == (row.size, row.mtime):
            return kept[2] or None
        if row.key not in read:
            try:
                read[row.key] = fingerprint(path(row), row.size)
            except OSError:
                read[row.key] = None
        return read[row.key]

    olds = list(olds)
    claims: dict[tuple[int, str], list[tuple[Row, Row]]] = {}
    for old in sorted(olds, key=lambda r: (r.id not in placed, r.key)):  # someone's place first: the time is limited
        same_size = by_size.get((old.kind, old.size), []) if old.size > 0 else []
        if not same_size:
            continue  # nowhere to be: a missing file like any other
        if not gone(path(old)):
            # A drive that ignores upper and lower case still finds the old name of a file renamed only in its case.
            twins = [new for new in same_size if new.root == old.root and not new.id and new.mtime == old.mtime
                     and _same_name(new.rel, old.rel) and _same_file(path(new), path(old))]
            if len(twins) == 1:
                claims.setdefault(twins[0].key, []).append((old, twins[0]))
            continue  # otherwise the path is still there, only not a film's any more: as before
        if not present(old.root):
            continue
        kept = prints.get(old.id)
        if (kept is None or kept[:2] != (old.size, old.mtime) or not kept[2]
                or any(new.root in doubtful_roots for new in same_size) or time.monotonic() > deadline):
            found.unsure.add(old.key)
            continue
        theirs = [(new, print_of(new)) for new in same_size]
        if any(p is None for _, p in theirs):
            found.unsure.add(old.key)
            continue
        fits = [new for new, p in theirs if p == kept[2]]
        if not fits:
            continue  # same size, other bytes: another film
        added = [new for new in fits if not new.id]
        if old.id not in placed and len(added) != 1:
            continue  # the same film is certainly still there, and nobody has a place to carry: it just goes
        if len(added or fits) != 1:
            found.unsure.add(old.key)
            continue
        target = (added or fits)[0]
        if target.id and (target.id in changed or target.id in placed):
            found.unsure.add(old.key)  # the other copy has places of its own: never one over the other
            continue
        claims.setdefault(target.key, []).append((old, target))
    for pairs in claims.values():
        if len(pairs) > 1:  # two old rows, one file: it's the one with places, if only one has any
            named = [pair for pair in pairs if pair[0].id in placed]
            if len(named) > 1:
                found.unsure.update(old.key for old, _ in named)
                continue
            pairs = named or pairs
        (found.carries if pairs[0][1].id else found.moves).append(pairs[0])
    found.unsure &= {old.key for old in olds if old.id in placed}  # nobody's place: it goes, as any missing file
    return found


def take_prints(db: Database, roots: list[Path], seconds: float = TAKE_SECONDS,
                busy: Callable[[], bool] | None = None) -> int:
    """Fingerprint files that have none yet, or changed since: those with someone's place first, then the newest.
    Reads for at most about ``seconds``, and stops before the next file once ``busy`` says the disk is someone's; the
    next round goes on. Returns how many were kept."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT m.id, m.root_index, m.rel_path, m.size, m.mtime FROM media m "  # noqa: S608 - constant SQL
            "LEFT JOIN media_print p ON p.media_id=m.id "
            "WHERE m.size > 0 AND (p.media_id IS NULL OR p.size != m.size OR p.mtime != m.mtime) "
            f"ORDER BY m.id IN ({PLACED}) DESC, m.indexed_at DESC, m.id DESC").fetchall()
    deadline = time.monotonic() + seconds
    away: set[int] = {i for i in {r["root_index"] for r in rows} if i >= len(roots)}
    batch: list[tuple[Any, ...]] = []
    kept = 0

    def write() -> None:
        nonlocal kept
        if not batch:
            return
        with db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            # only for the row as it was read: a row changed or gone meanwhile takes nothing
            kept += conn.executemany(
                "INSERT OR REPLACE INTO media_print(media_id, size, mtime, print) "
                "SELECT id, size, mtime, ? FROM media WHERE id=? AND root_index=? AND rel_path=? AND size=? "
                "AND mtime=?", batch).rowcount
            conn.execute("COMMIT")
        batch.clear()

    for r in rows:
        if time.monotonic() > deadline or (busy is not None and busy()):
            break
        index = r["root_index"]
        if index in away:
            continue
        path = roots[index] / r["rel_path"]
        try:
            st = os.stat(path)
            if (st.st_size, st.st_mtime) != (r["size"], r["mtime"]) or 0 <= time.time() - st.st_mtime < SETTLED \
                    or sparse(st):
                continue
            value = fingerprint(path, r["size"]) or ""
        except (FileNotFoundError, NotADirectoryError, Changed):
            continue
        except OSError:
            try:
                there = roots[index].is_dir()
            except OSError:
                there = False
            if not there:
                away.add(index)
                continue
            value = ""  # its bytes can't be read: not tried again until the file changes
        batch.append((value, r["id"], index, r["rel_path"], r["size"], r["mtime"]))
        if len(batch) >= BATCH:
            write()
    write()
    return kept
