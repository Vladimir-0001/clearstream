"""Background media indexing into SQLite.

Walks each configured media root (downloads + optional extra libraries), records playable files and
an optional sidecar poster (``<name>.jpg``, ``poster.jpg``, ``folder.jpg`` ...), and prunes entries
whose files disappeared. Symlinks are never followed out of a root.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import sqlite3
import stat
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any

from app import jobs, moved, titlepick
from app.db import Database
from app.formats import MPEG_TS_SUFFIXES, VIDEO_MIME
from app.paths import is_within

log = logging.getLogger(__name__)

VIDEO_EXT = VIDEO_MIME  # day 38: one list (app/formats.py); MPEG-TS was missing here only (#517 (a))
AUDIO_EXT = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".flac": "audio/flac",
             ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg", ".wav": "audio/wav"}
POSTER_NAMES = ("poster", "folder", "cover")
POSTER_EXT = (".jpg", ".jpeg", ".png", ".webp")
MAX_DEPTH = 12
# What Windows and Linux keep at the top of every drive. lost+found can't be read, so a scan of a whole drive would
# always count as incomplete.
DRIVE_FOLDERS = frozenset({"$recycle.bin", "system volume information", "lost+found"})
# The caretaker's set-aside copies (app/caretaker.py imports it from here): never indexed. Defined here so the indexer,
# which most of the app and the tests import, never imports the caretaker (the CI test map counted every test as
# reaching the caretaker, and every change ran the full tier).
HOLD_FOLDER = ".clearstream-removed"
FAILED_RECHECK = 7 * 86400.0  # a lost move acknowledgement can still be reconciled for this long
WARM_FOLDER = ".cs-warm"  # greedy layer scratch folder (app/greedy.py FOLDER): never indexed into the library
# Day 31 P0 (docs/LIBRARY-HEALTH.md "A missing drive never empties the library"): a scan never takes a root's rows
# away because its drive is gone. Deleting a media row cascades to every account's resume point, track choice and
# health row (db.py ON DELETE CASCADE), so a drive late at boot, whose mount point is an empty folder, would have
# wiped them all. An empty root that has rows is "unavailable" and keeps them. A scan that would remove at least
# HOLD_MIN files and HOLD_SHARE of a root's rows holds them, and removes the same files only when a scan at least
# CONFIRM_SECONDS later still misses them. The merge desk's review (B1): a drive late at boot leaves the containers'
# bind mounts on the bare mount point, where one Get & play download makes the root "not empty" and every other row
# "missing"; time alone then forgot them all. So a hold of CONFIRM_ONLY_SHARE or more of a root is never forgotten on
# time: only the administrator's "Forget them" lets it go (``forget``; the marker redesign below). CONFIRM_SECONDS
# counts on the monotonic clock (a clock set right at boot can't skip it). A hold is kept in the settings table
# (HELD_KEY), so a restart keeps its files, its base size and whose word it waits for; only its 6 h count starts again.
# Day 31 follow-up (the headless soak's F6b; lead decision 2026-12-04): a small library had no hold at all (3 rows,
# 3 missing: under HOLD_MIN, so all forgotten at once). Now losing CONFIRM_ONLY_SHARE or more of a root is held at
# any size, from SMALL_MIN missing files: one file missing of a one- or two-file root (a fresh install's first
# deletion, a file replaced) still goes at once, so a new library never gets stuck rows waiting for the administrator.
HOLD_MIN = 10
HOLD_SHARE = 0.25
CONFIRM_ONLY_SHARE = 0.5
SMALL_MIN = 2
CONFIRM_SECONDS = 6 * 3600.0
MARKER = ".clearstream-library"
# Day 31 marker redesign (the lead's review: in #388 a present marker switched the large-removal hold off, so a drive
# that was there but whose files vanished was wiped). The marker now only says WHICH folder is the real drive: once a
# root has been seen with it, a scan that finds the root without it treats the root as unavailable ("unmarked": the
# wrong drive, or the bare mount point). It never lets a removal go. Only a regular, empty file counts (never a link,
# a folder or a file with bytes in it: root 0 is qBittorrent's save path, where a download could carry the name).
# Large removals go only when the administrator says so (Settings: "These are really gone, forget them",
# ``forget``), or after CONFIRM_SECONDS in the HOLD_SHARE..CONFIRM_ONLY_SHARE band.
MARKED_KEY = "library.marked"  # settings table: the root folders seen with their marker (JSON list of paths)
# #401 review: holds survive a restart (S1), small removals can't add up past a share a day (S2), and "Forget them"
# acts at once on exactly what it showed (B1, B2).
HELD_KEY = "library.held"  # settings table: {root path: {"rows": [...], "base": n, "admin": bool}}
REMOVED_KEY = "library.removed"  # settings table: {root path: [[unix time, rows removed], ...]} of the last 24 h
DAY = 24 * 3600.0
# Seconds a Forget waits for a running scan before it says "busy": longer than a scan may look for moved files
# (moved.MATCH_SECONDS), and inside Cloudflare's ~100 s.
FORGET_WAIT = 70.0


class ForgetRefused(Exception):
    """``MediaIndexer.forget`` did nothing: ``code`` is "busy", "changed" or "unavailable", ``args[0]`` the words."""

    def __init__(self, code: str, words: str) -> None:
        super().__init__(words)
        self.code = code
# Bonus material that is not a title of its own: release samples and extras folders (Plex/Jellyfin
# conventions). Listing them gave the library films called "Sample" and "Outtakes".
EXTRAS_DIRS = {"sample", "samples", "extras", "extra", "featurettes", "featurette", "behind the scenes",
               "deleted scenes", "trailers", "outtakes", "bonus", "bonus features", "interviews"}
EXTRAS_FILE = re.compile(
    r"(?i)(?:^sample(?:$|-)|[ ._-]sample$|^outtakes?$|[ ._-]outtakes?$"
    r"|-(?:trailer|featurette|behindthescenes|deleted|deletedscene|interview|outtakes?|extra)$)"
)
# Some releases bundle a short promotional video alongside the feature.
# Match the entire filename stem so a domain embedded in a longer name
# does not qualify. The size cap protects full films named like domains.
PROMO_NAME = re.compile(
    r"(?i)^(?:www\.)?[a-z0-9][a-z0-9-]*\."
    r"(?:com|net|org|info|biz|io|co|tv|me|cc|to|ws|xyz|club|site|top|online|ru|br|in|mx|lol|vip|pro)(?:\.[a-z]{2})?$"
)
PROMO_MAX_BYTES = 200 * 1024 * 1024


def is_promo(path: Path) -> bool:
    """Identify a promo by its domain-style filename stem and size limit."""
    if not PROMO_NAME.match(path.stem.strip()):
        return False
    try:
        return path.stat().st_size <= PROMO_MAX_BYTES
    except OSError:
        return False


# Day 38 follow-up to #543 (the desk review's Minor): .ts is TypeScript's extension too, so a .ts/.m2ts file is a video
# only if its bytes are MPEG-TS: a run of TS_PACKETS_CHECKED sync bytes (0x47) 188 or 192 bytes apart (Blu-ray .m2ts;
# either size under either extension, since renamed copies exist), starting anywhere in the first TS_BLOCK bytes the
# way FFmpeg resyncs (a copy cut mid-packet still plays: the #548 review's Minor 1), and a film-sized file. Text can
# line up a 'G' every 188 or 192 bytes too (a base64 trie, fixed-width lines: the ts-resync review's M1), so one of
# the run's packet headers must look like TS: byte 1 (flags and the PID's high bits) a control byte (0x01-0x08,
# 0x0E-0x1F: any PID of 0x100 and up, null packets' 0x1F) or byte 3 0x10-0x1F (payload only, not scrambled, as nearly
# every video packet is). One raw ESC elsewhere in a bundle, or UTF-16 Cyrillic's 0x04 after each 'G\0', no longer
# counts (#553 review, Minor 3). Byte 2 (the PID's low byte) can be anything, so it says nothing.
TS_PACKET_SIZES = (188, 192)
TS_SYNC = 0x47
TS_PACKETS_CHECKED = 5
TS_BLOCK = 4096  # disks and sparse files hold bytes in blocks: a download's missing bytes are whole zero blocks
TS_MIN_BYTES = 64 * 1024  # a second of the smallest real TS is ~25 KB; every film is far past this
TS_CONTROL = bytes([*range(0x01, 0x09), *range(0x0E, 0x20)])
TS_PID_HIGH = frozenset(TS_CONTROL)  # header byte 1 of a PID 0x100 and up with no flags set, or a null packet
TS_PAYLOAD_ONLY = range(0x10, 0x20)  # header byte 3 of a payload-only, unscrambled packet
TS_ARRIVED_SYNCS = 2  # a run cut off by bytes still to come must already show this many syncs


def _ts_run_pattern(packet: int) -> re.Pattern[bytes]:
    """A run whose packet headers pass the rule above, as one regex, so the search returns the first run that passes,
    not the first run: an M2TS's timestamps can line up 0x47 a packet apart, a false run 3 bytes before the real one
    (#553 r4 review, Major). Nested, so each start walks its packets once: at each sync, either this header passes
    and the rest only need syncs, or it doesn't and the next packet is asked the same."""
    header = rb"(?:[\x01-\x08\x0e-\x1f]..|..[\x10-\x1f])"  # byte 1 or byte 3, see TS_PID_HIGH
    last = TS_PACKETS_CHECKED - 1
    rest = header  # the last packet: its header is the only one left to pass
    for k in reversed(range(last)):
        syncs = rb"(?:.{%d}G){%d}" % (packet - 1, last - k - 1)
        rest = rb"(?:%s.{%d}G%s|.{%d}G%s)" % (header, packet - 4, syncs, packet - 1, rest)
    return re.compile(b"G" + rest, re.S)


# One regex per packet size finds the run in C: ~0.02 ms on typical files, ~1.6 ms on text with a 'G' at nearly every
# offset (~2.6 ms with a zero tail, which also runs the arriving check). Loops in Python cost ~2.6 ms (every 'G', the
# ts-resync review's m3) and ~6 ms (every failed run) on such text.
TS_RUNS = tuple(_ts_run_pattern(packet) for packet in TS_PACKET_SIZES)


def mpeg_ts(path: Path) -> bool | None:
    """Whether a .ts/.m2ts file is MPEG-TS: True, False, or None when it can't tell yet. None is a download whose
    opening hasn't arrived (its first block all zeros: a sparse or preallocated file, or an empty one), a run cut off
    by bytes still to come (every missing place in the zero tail of what was read or past the end, with at least
    TS_ARRIVED_SYNCS syncs already there: a first piece that ends a few hundred bytes in, #553 review's Minor 1), or a
    whole run in a file still under the size rule. None is never cached as "not a video", so the file is looked at
    again as it grows. A read that fails raises OSError: "unreadable" is not "still arriving" (#553 review, nit 1)."""
    with path.open("rb") as f:
        head = f.read(2 * TS_BLOCK)  # a run may start anywhere in the first block and reach into the second
        size = os.fstat(f.fileno()).st_size
    if not head[:TS_BLOCK].strip(b"\0"):
        return None
    if len(head.translate(None, TS_CONTROL)) == len(head):  # no control byte anywhere: text (a quick no)
        return False
    for packet, run in zip(TS_PACKET_SIZES, TS_RUNS, strict=True):
        # starts that can finish a run, with room for the last packet's header
        if run.search(head, 0, TS_BLOCK + packet * (TS_PACKETS_CHECKED - 1) + 4):
            return size >= TS_MIN_BYTES or None
    arrived = len(head.rstrip(b"\0"))  # past this, nothing was written yet (a zero tail) or there is no file yet
    for packet in TS_PACKET_SIZES:
        # starts whose run reaches past what arrived but has TS_ARRIVED_SYNCS places in it (a bounded few hundred)
        lo = max(0, arrived - packet * (TS_PACKETS_CHECKED - 1))
        hi = max(0, min(TS_BLOCK, arrived - packet * (TS_ARRIVED_SYNCS - 1)))  # >= 0: find counts back from the end
        start = head.find(TS_SYNC, lo, hi)
        while start >= 0:
            seen = head[start:arrived:packet]
            if not seen.strip(b"G") and _ts_headers(head, start, packet, len(seen)):
                return None
            start = head.find(TS_SYNC, start + 1, hi)
    return False


def _ts_headers(head: bytes, start: int, packet: int, count: int) -> bool:
    """Whether any of a run's first ``count`` packet headers looks like TS (byte 1 or byte 3, see TS_PID_HIGH)."""
    for i in range(start, start + packet * count, packet):
        pid_high, flags = head[i + 1:i + 2], head[i + 3:i + 4]  # empty past what was read
        if (pid_high and pid_high[0] in TS_PID_HIGH) or (flags and flags[0] in TS_PAYLOAD_ONLY):
            return True
    return False


def classify(path: Path) -> tuple[str, str] | None:
    ext = path.suffix.lower()
    if ext in VIDEO_EXT:
        return "video", VIDEO_EXT[ext]
    if ext in AUDIO_EXT:
        return "audio", AUDIO_EXT[ext]
    return None


def extra_name(relative: PurePath) -> bool:
    """Shared by the library and Play Now before a download exists on disk."""
    return (any(re.sub(r"[._-]+", " ", f).strip().casefold() in EXTRAS_DIRS for f in relative.parts[:-1])
            or bool(EXTRAS_FILE.search(relative.stem.strip())))


def is_extra(path: Path, root: Path) -> bool:
    """Return whether the video is a sample, bonus feature or promo."""
    relative = path.relative_to(root) if path.is_relative_to(root) else path
    return extra_name(relative) or is_promo(path)


def pretty_title(path: Path) -> str:
    stem = re.sub(r"[._]+", " ", path.stem)
    stem = re.sub(r"\s+", " ", stem).strip()
    return stem or path.name


def find_poster(media: Path, root: Path) -> str | None:
    candidates = [media.with_suffix(ext) for ext in POSTER_EXT]
    candidates += [media.parent / f"{n}{ext}" for n in POSTER_NAMES for ext in POSTER_EXT]
    for c in candidates:
        if c.is_file() and not c.is_symlink():
            return c.relative_to(root).as_posix()
    return None


INSERT_MEDIA = """INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, poster_rel_path, indexed_at)
    VALUES(?,?,?,?,?,?,?,?,?)"""
# A single-file refresh must advance the version seen by a concurrent scan, even within
# one clock tick or when the host clock moves back. One microsecond is representable at epoch scale.
UPSERT = INSERT_MEDIA + """
    ON CONFLICT(root_index, rel_path) DO UPDATE SET
      title=excluded.title, kind=excluded.kind, mime=excluded.mime, size=excluded.size, mtime=excluded.mtime,
      poster_rel_path=excluded.poster_rel_path, indexed_at=MAX(excluded.indexed_at, media.indexed_at + 0.000001)"""


@dataclass
class IndexStats:
    scanned: int = 0
    upserted: int = 0
    removed: int = 0
    duration_ms: int = 0


def pending_prunes(conn: Any) -> set[int]:
    """The caretaker owns these rows until it snapshots progress, including a move with a lost reply."""
    return {r[0] for r in conn.execute(
        "SELECT json_extract(stamp, '$.media_id') FROM caretaker_actions WHERE kind='prune' "
        "AND state IN ('moving','failed') AND json_valid(stamp) "
        "AND (state='moving' OR (at > ? AND json_extract(stamp, '$.via')='qbit'))",
        (time.time() - FAILED_RECHECK,))}


def set_aside_download(torrent: dict[str, Any]) -> bool:
    """Undo keeps a finished torrent in qBittorrent. Its holding folder is never playable or joinable."""
    return any(HOLD_FOLDER in str(torrent.get(key) or "").split("/") for key in ("content_path", "save_path"))


class MediaIndexer:
    def __init__(self, db: Database, roots: list[Path]) -> None:
        self.db = db
        self.roots = roots
        self._lock = threading.Lock()
        self.last_run: float | None = None
        self.last_stats: IndexStats | None = None
        self.running = False
        self.unavailable: dict[int, str] = {}  # root index -> "missing" | "empty", from the last scan
        # root index -> (first missed, rel paths kept, the root's row count when the hold began, the administrator's
        # word only: a hold the rolling cap made, #401 S2); kept in HELD_KEY too, so a restart keeps it (S1)
        self.held: dict[int, tuple[float, frozenset[str], int, bool]] = {}
        # root index -> missing rel paths that may have moved, nobody can tell (app/moved.py): kept, and told
        self.unsure: dict[int, frozenset[str]] = {}
        self._tasks: set[asyncio.Task[object]] = set()
        self._loaded = False
        self._saved_held = ""
        self.walk_failed: set[int] = set()  # roots the last scan couldn't fully read: never offered to Forget (#401)
        self.empty_roots: set[int] = set()  # roots the last scan found empty with no rows: just empty for now
        # #401 N1 (revised): whether qBittorrent lists a path as a torrent's file (True/False), or None when it can't
        # be asked; app/main.py sets it. Unset (tests, a scan from the event loop): root 0 learns no new marker.
        self.marker_listed: Callable[[Path], bool | None] | None = None
        # Whether someone needs the library disk now (playing, or a download being watched); app/main.py sets it.
        self.disk_wanted: Callable[[], bool] | None = None
        self.listeners: list[Callable[[], None]] = []  # called (from any thread) after files were added or changed
        # A .ts/.m2ts file's verdict (``mpeg_ts``) by path, with the size and mtime it was read at: an unchanged file is
        # not re-read every scan; a changed one (a download's bytes arriving) is. Only True/False are kept.
        self._ts_verdicts: dict[Path, tuple[int, int, bool]] = {}

    def _changed(self) -> None:
        for listener in self.listeners:
            try:
                listener()
            except Exception:  # a listener must never fail a scan
                log.exception("index listener failed")

    def scan_soon(self) -> bool:
        """Start a background scan now (a download just finished) unless one is running or ran in
        the last 20 s. Call from the event loop. Returns whether a scan was started."""
        if self.running or (self.last_run or 0) > time.time() - 20:
            return False
        task: asyncio.Task[object] = asyncio.get_running_loop().create_task(asyncio.to_thread(self.scan))
        self._tasks.add(task)
        task.add_done_callback(lambda t: (self._tasks.discard(t), t.cancelled() or t.exception()))
        return True

    def index_file(self, root_index: int, path: Path) -> bool:
        """Add or refresh one file now (a download someone wants to play), without walking the library."""
        kind = classify(path)
        if kind is None or root_index >= len(self.roots):
            return False
        if path.suffix.lower() in MPEG_TS_SUFFIXES:
            try:
                verdict = mpeg_ts(path)
            except OSError:
                verdict = None  # Play's own add: its stream reports a read error itself
            if verdict is False:
                return False  # "can't tell yet" is added: Play opening a download whose first bytes are still coming
        root_resolved = self.roots[root_index].resolve()
        if kind[0] == "video" and is_extra(path.resolve(), root_resolved):
            return False
        try:
            st = path.stat()
            rel = path.resolve().relative_to(root_resolved).as_posix()
        except (OSError, ValueError):
            return False
        parts = rel.split("/")
        if HOLD_FOLDER in parts or WARM_FOLDER in parts:
            return False  # day 31: never caretaker's hold folder or greedy's .cs-warm scratch folder
        row = (root_index, rel, pretty_title(path), kind[0], kind[1], st.st_size, st.st_mtime,
               find_poster(path, root_resolved), time.time())
        with self.db.connect() as conn:
            conn.execute(UPSERT, row)
            titlepick.refresh(conn)
        self._changed()
        return True

    def _ts_verdict(self, path: Path, st: os.stat_result, kept: dict[Path, tuple[int, int, bool]]) -> bool | None:
        known = self._ts_verdicts.get(path)
        if known is not None and known[:2] == (st.st_size, st.st_mtime_ns):
            verdict: bool | None = known[2]
        else:
            verdict = mpeg_ts(path)
        if verdict is not None:
            kept[path] = (st.st_size, st.st_mtime_ns, verdict)
        return verdict

    def scan(self) -> IndexStats:
        if not self._lock.acquire(blocking=False):
            log.info("index scan already running; skipping")
            return self.last_stats or IndexStats()
        self.running = True
        started = time.monotonic()
        stats = IndexStats()
        try:
            self._load()
            now = time.time()
            # Snapshot before listing any directory. Play can add a file just after the walk passes
            # it. Only rows from this snapshot can go missing, and a refresh changes indexed_at.
            with self.db.connect() as conn:
                existing = {
                    (r["root_index"], r["rel_path"]): (r["id"], r["indexed_at"], r["title"], r["kind"],
                                                       r["mime"], r["size"], r["mtime"], r["poster_rel_path"])
                    for r in conn.execute("SELECT id, root_index, rel_path, title, kind, mime, size, mtime, "
                                          "poster_rel_path, indexed_at FROM media")
                }
            # Walk and stat outside any transaction: on a slow or stalled share this takes seconds
            # to minutes, and holding the write lock meanwhile failed every other writer (sessions,
            # progress saves) with "database is locked". The write below is one short transaction.
            carried = 0
            rows: list[tuple[Any, ...]] = []
            scanned_roots: list[int] = []
            unavailable: dict[int, str] = {}
            walk_failed: set[int] = set()
            unreadable: set[tuple[int, str]] = set()
            ts_verdicts: dict[Path, tuple[int, int, bool]] = {}
            arriving: set[int] = set()  # roots with a .ts the scan can't judge yet (still arriving)
            for root_index, root in enumerate(self.roots):
                try:
                    there = root.is_dir()
                except OSError:  # a dead mount (ENOTCONN, EIO) raises on Python 3.12: unavailable, like a missing one
                    there = False
                if not there:
                    # Unmounted share: keep its entries instead of wiping the library.
                    log.warning("media root unavailable", extra={"root": str(root)})
                    unavailable[root_index] = "missing"
                    continue
                marked, known = self._marked(root), self._marked_roots()
                if marked and str(root) not in known and (root_index != 0 or self._not_a_download(root)):
                    self._remember_marked(str(root), True)
                if not marked and str(root) in known:
                    # The lead (#401 re-review): "unmarked" protects removals only, never additions. The root keeps
                    # every row (it stays unavailable: no removal, no Forget, its hold kept) but its new files are
                    # still indexed, so Get & play's downloads on production's root 0 keep appearing. A download on a
                    # bare mount point becomes one row that later goes missing: a small removal.
                    log.warning("media root without its marker; keeping its entries", extra={"root": str(root)})
                    unavailable[root_index] = "unmarked"
                else:
                    scanned_roots.append(root_index)
                root_resolved = root.resolve()
                paths, failed = self._walk(root_resolved, {rel for i, rel in existing if i == root_index})
                if failed:  # a folder the walk couldn't read: its files only look deleted (the desk's review, S1)
                    log.warning("media root partly unreadable; removing nothing from it",
                                extra={"root": str(root), "folders": len(failed)})
                    walk_failed.add(root_index)
                for path in paths:
                    kind = classify(path)
                    if kind is None or (kind[0] == "video" and is_extra(path, root_resolved)):
                        continue
                    rel = path.relative_to(root_resolved).as_posix()
                    try:
                        st = path.stat()
                    except OSError:  # listed but unreadable (a bad sector): kept, not refreshed (the desk's review, S2)
                        stats.scanned += 1
                        unreadable.add((root_index, rel))
                        continue
                    if path.suffix.lower() in MPEG_TS_SUFFIXES:
                        try:
                            verdict = self._ts_verdict(path, st, ts_verdicts)
                        except OSError:  # listed but its bytes can't be read: kept like a failed stat, not arriving
                            stats.scanned += 1
                            unreadable.add((root_index, rel))
                            continue
                        if verdict is False:
                            continue  # TypeScript and the like: not a video (the #543 review's Minor)
                        if verdict is None:  # can't tell yet: a row Play added is kept as it is, and none is added
                            unreadable.add((root_index, rel))
                            if st.st_size:  # an empty file is not a download on its way (#553 review, nit 1)
                                arriving.add(root_index)
                            continue
                    stats.scanned += 1
                    rows.append((root_index, rel, pretty_title(path), kind[0], kind[1], st.st_size, st.st_mtime,
                                 find_poster(path, root_resolved), now))
            self._ts_verdicts = ts_verdicts  # only this scan's files: a gone file's verdict goes with it
            seen = {(row[0], row[1]) for row in rows} | unreadable
            # a root with a .ts still arriving is not empty (#548 review, Minor 3); files whose stat fails don't
            # count, so a dying disk still says so (the ts-resync review's m2)
            found = {row[0] for row in rows} | arriving
            had = {key[0] for key in existing}
            # #401 S6 (revised): a root with no files and no rows is just empty for now (a new downloads folder)
            self.empty_roots = {i for i in scanned_roots if i not in found and i not in had}
            for root_index in [i for i in scanned_roots if i in had and i not in found]:
                # A drive late at boot leaves its mount point an empty folder: keep the rows, as for a missing root.
                log.warning("media root empty; keeping its entries", extra={"root": str(self.roots[root_index])})
                scanned_roots.remove(root_index)
                unavailable[root_index] = "empty"
            # Only write changes. Rewriting the entire library can starve progress saves on a slow disk.
            additions, changes = [], []
            for row in rows:
                previous = existing.get((row[0], row[1]))
                if previous is None:
                    additions.append(row)
                elif previous[2:] != row[2:8]:
                    changes.append((*row[2:], *previous[:2]))
            missing: dict[int, set[str]] = {}
            for key in existing:
                if key[0] in scanned_roots and key[0] not in walk_failed and key not in seen:
                    missing.setdefault(key[0], set()).add(key[1])
            found_again = self._moved(missing, existing, rows, changes, unavailable)
            for moved_row, _ in found_again.moves + found_again.carries:
                if moved_row.root in missing:  # not missing: a renamed folder is no mass loss
                    missing[moved_row.root].discard(moved_row.rel)
                    if not missing[moved_row.root]:
                        del missing[moved_row.root]
            sizes = Counter(key[0] for key in existing)
            held_now = time.monotonic()
            removable = {(i, rel) for i, rels in missing.items()
                         for rel in self._removable(i, rels, sizes[i], held_now)}
            self.unsure, waiting = self._doubts(found_again.unsure, removable, now)
            removable -= waiting
            gone: dict[int, list[tuple[int, float]]] = {}
            for key, old in existing.items():
                if key in removable or key[0] >= len(self.roots):
                    gone.setdefault(key[0], []).append(old[:2])
            for root_index in [i for i in self.held if i not in missing and i not in walk_failed
                               and i not in unavailable]:
                del self.held[root_index]  # all back: a later loss starts its own count (an unavailable root keeps it)
            self._save_held()
            self.walk_failed = walk_failed
            self.unavailable = unavailable
            if additions or changes or gone or found_again.moves or found_again.carries:
                # Match the exact version we saw, even if a one-file update lands after the last stat.
                # A replaced file has a new id. A refreshed one keeps its id but has a new stamp.
                history = self._removed_log() if gone else {}
                fresh = {(row[0], row[1]): row for row in additions}
                with self.db.connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if found_again.moves or found_again.carries:
                        carried = self._carry(conn, found_again, fresh)
                    if additions:
                        stats.upserted = conn.executemany(
                            INSERT_MEDIA + " ON CONFLICT(root_index, rel_path) DO NOTHING", additions,
                        ).rowcount
                    if changes:
                        stats.upserted += conn.executemany(
                            "UPDATE media SET title=?, kind=?, mime=?, size=?, mtime=?, poster_rel_path=?, "
                            "indexed_at=? WHERE id=? AND indexed_at=?", changes,
                        ).rowcount
                    if gone:
                        removed: Counter[int] = Counter()
                        # A slow set-aside can land before the caretaker sees it. Its transaction owns
                        # the media deletion and Undo snapshot. Cascading here would lose the points.
                        moving = pending_prunes(conn)
                        for root_index, versions in gone.items():
                            removed[root_index] = conn.executemany(
                                "DELETE FROM media WHERE id=? AND indexed_at=?",
                                (version for version in versions if version[0] not in moving),
                            ).rowcount
                        stats.removed = sum(removed.values())
                        self._note_removed(conn, history, removed)
                    conn.execute("COMMIT")
                    titlepick.refresh(conn)
                stats.upserted += carried
                if carried:
                    log.info("library: moved files keep their places", extra={"rows": carried})
            if stats.upserted:
                self._changed()
        except Exception:
            log.exception("media index scan failed")
            raise
        finally:
            stats.duration_ms = int((time.monotonic() - started) * 1000)
            self.last_run = time.time()
            self.last_stats = stats
            self.running = False
            self._lock.release()
        log.info("media index scan complete", extra=vars(stats))
        return stats

    def _moved(self, missing: dict[int, set[str]], existing: dict[tuple[int, str], tuple[Any, ...]],
               rows: list[tuple[Any, ...]], changes: list[tuple[Any, ...]], unavailable: dict[int, str]) -> moved.Found:
        """Where the missing rows' files are now (app/moved.py): certain matches, and the doubts. A folder emptied
        in one go counts too, but only while its marker says its drive is there."""
        emptied = {i for i, why in unavailable.items() if why == "empty" and self._marked(self.roots[i])}
        lost = [key for key in existing if key[1] in missing.get(key[0], ()) or key[0] in emptied]
        if not lost:
            return moved.Found()
        olds = [moved.Row(*key, old[3], old[5], old[6], old[0], old[1]) for key in lost for old in (existing[key],)]
        wanted = {(old.kind, old.size) for old in olds}
        files = []
        for row in rows:
            if (row[3], row[5]) in wanted:
                known = existing.get((row[0], row[1]))
                files.append(moved.Row(row[0], row[1], row[3], row[5], row[6], known[0] if known else 0,
                                       known[1] if known else 0.0))
        if not files:
            return moved.Found()
        with self.db.connect() as conn:
            prints = {r["media_id"]: (r["size"], r["mtime"], r["print"])
                      for r in conn.execute("SELECT media_id, size, mtime, print FROM media_print")}
            placed = {r[0] for r in conn.execute(moved.PLACED)}
        return moved.match(olds, files, path=lambda row: self.roots[row.root].resolve() / row.rel, prints=prints,
                           placed=placed, changed={change[-2] for change in changes},
                           doubtful_roots={i for i, why in unavailable.items() if why == "unmarked"},
                           present=lambda i: i not in emptied or self._marked(self.roots[i]))

    def _doubts(self, unsure: set[tuple[int, str]], removable: set[tuple[int, str]], started: float,
                ) -> tuple[dict[int, frozenset[str]], set[tuple[int, str]]]:
        """The rows this scan keeps though they could go: ``unsure`` ones (kept until found or forgotten), and those
        whose folder changed while the scan was reading (the next scan knows)."""
        doubts: dict[int, set[str]] = {}
        for i, rel in removable & unsure:
            doubts.setdefault(i, set()).add(rel)
        waiting = {(i, rel) for i, rel in removable - unsure
                   if moved.moving_now(self.roots[i].resolve() / rel, started)}
        return {i: frozenset(rels) for i, rels in doubts.items()}, (removable & unsure) | waiting

    @staticmethod
    def _carry(conn: sqlite3.Connection, found: moved.Found, fresh: dict[tuple[int, str], tuple[Any, ...]]) -> int:
        """Write the matches, each only if its rows are still as the scan read them. A moved row keeps its id, so
        every place, track choice and check stays with it; the other copy of a deleted file takes them over."""
        done = 0
        moving = pending_prunes(conn)
        for old, new in found.moves:
            if old.id in moving:
                continue
            row = fresh[new.key]
            changed = conn.execute(
                "UPDATE media SET root_index=?, rel_path=?, title=?, kind=?, mime=?, size=?, mtime=?, "
                "poster_rel_path=?, indexed_at=? WHERE id=? AND indexed_at=? "
                "AND NOT EXISTS (SELECT 1 FROM media WHERE root_index=? AND rel_path=?)",
                (*row, old.id, old.indexed_at, *new.key)).rowcount
            if not changed:
                continue
            for table in ("media_health", "media_finished", "media_damage"):  # the same bytes, so what was found holds
                conn.execute(f"UPDATE {table} SET rel_path=?, mtime=? WHERE media_id=? AND rel_path=? AND size=? "  # noqa: S608
                             "AND mtime=?", (new.rel, new.mtime, old.id, old.rel, old.size, old.mtime))
            conn.execute("UPDATE media_print SET mtime=? WHERE media_id=? AND mtime=?", (new.mtime, old.id, old.mtime))
            done += 1
        for old, new in found.carries:
            still = "SELECT 1 FROM media WHERE id=? AND indexed_at=?"
            if (old.id in moving or not conn.execute(still, (old.id, old.indexed_at)).fetchone()
                    or not conn.execute(still, (new.id, new.indexed_at)).fetchone()
                    or any(conn.execute(f"SELECT 1 FROM {table} WHERE media_id=?", (new.id,)).fetchone()  # noqa: S608
                           for table in moved.PERSONAL)):
                continue
            for table in moved.PERSONAL:
                conn.execute(f"UPDATE {table} SET media_id=? WHERE media_id=?", (new.id, old.id))  # noqa: S608
            done += conn.execute("DELETE FROM media WHERE id=?", (old.id,)).rowcount
        return done

    def take_prints(self) -> None:
        """After a scan, outside its lock: fingerprints for files that have none yet (app/moved.py). They can wait: a
        file is only begun while nobody needs the disk (``disk_wanted``), on a thread of its own at the lowest priority
        (a thread can't be raised again, so never one of the shared ones)."""
        def take() -> None:
            jobs.lower_thread()
            try:
                moved.take_prints(self.db, self.roots, busy=self.disk_wanted)
            except Exception:
                log.exception("taking file fingerprints failed")

        reader = threading.Thread(target=take, name="clearstream-prints")
        reader.start()
        reader.join()

    def _removable(self, root_index: int, missing: set[str], size: int, now: float) -> set[str]:
        """Which of a root's missed files a scan may forget now. A few go at once (a film deleted, a pack replaced);
        a large share is held until a scan CONFIRM_SECONDS later still misses the same files (a drive that dropped
        mid-walk, a share half there); CONFIRM_ONLY_SHARE or more waits for the administrator (``forget``). The marker
        never lets anything go (the marker redesign).
        ``now``: the monotonic clock. While a hold lasts, its shares are of the root's size when it began: new files
        on a bare mount point (downloads landing while the drive is away) must not thin a hold out until it goes (the
        desk's re-review: 40 films, a download every 10 minutes, all 40 gone at the 42nd)."""
        held = self.held.get(root_index)
        if held is not None and not held[1] & missing:
            # #401 S1: none of the hold's files is missing any more (back, or forgotten): it ends, and what is missing
            # now is judged afresh, never a hold of nothing that freezes the root with no button
            del self.held[root_index]
            held = None
        if held is not None:
            size = min(size, held[2])
        most = len(missing) >= SMALL_MIN and len(missing) >= CONFIRM_ONLY_SHARE * size
        capped = False
        if len(missing) < max(HOLD_MIN, HOLD_SHARE * size) and not most:
            # #401 S2: a few at a time, but no more than HOLD_SHARE of the root (at least one) in a day without the
            # administrator: small removals scan after scan can't add up to a wipe
            if self._recent_removed(root_index) + len(missing) <= max(1, int(HOLD_SHARE * size)):
                self.held.pop(root_index, None)
                return missing
            capped = True
        first, kept, base, admin = held or (now, frozenset(missing), size, capped)
        admin = admin or capped
        if not admin and now - first >= CONFIRM_SECONDS and len(kept & missing) < CONFIRM_ONLY_SHARE * base:
            # #401 S2: a 6 h release counts too, against at most CONFIRM_ONLY_SHARE of the root in a rolling 24 h:
            # waves just under half can't add up to most of a library without the administrator
            if self._recent_removed(root_index) + len(kept & missing) <= CONFIRM_ONLY_SHARE * base:
                del self.held[root_index]
                return missing & kept
            admin = True
        self.held[root_index] = (first, kept & missing, base, admin)
        log.warning("media root missing many files; keeping them for now",
                    extra={"root": str(self.roots[root_index]), "missing": len(missing), "of": size})
        return set()

    def note(self) -> str | None:
        """The library's problem in plain words, for Settings and the Health page; None when there is none. A hold is
        told for one library folder at a time, the one the button offers (#401 N6)."""
        how = "If they're really gone, press \u201cForget them\u201d (administrators)."
        unavailable = dict(self.unavailable)
        unmarked = sorted(i for i, why in unavailable.items() if why == "unmarked")
        if unmarked:  # the lead's words (#401 re-review): which folder, and when to put it back
            name = self.roots[unmarked[0]].name or str(self.roots[unmarked[0]])
            return (f"The library marker ({MARKER}) in {name} is missing. Put it back once your files show there. "
                    "Until then its titles and everyone's places are kept, and new files still appear.")
        if unavailable:
            return ("A library drive looks disconnected or empty, so its titles and everyone's places are kept "
                    "until it's back. Check the drive is plugged in and mounted.")
        held = dict(self.held)  # a scan thread may change it meanwhile (the desk's review, N2)
        if not held and self.unsure:
            rows = self._offer_rows()
            if rows:
                n = len(rows)
                what = ("1 missing file was moved or deleted, and Static can't tell which, so it's kept" if n == 1 else
                        f"{n} missing files were moved or deleted, and Static can't tell which, so they're kept")
                places = f", with everyone's place in {'it' if n == 1 else 'them'}" if self.forget_places() else ""
                return f"{what}{places}. {how}"
        if not held:
            # #401 S6 (revised): only a downloads folder with no library rows is "empty for now"; one with rows that
            # turns up empty is the late or missing drive above
            return "The downloads folder is empty for now." if 0 in self.empty_roots else None
        offered = self._offer_rows()
        root = offered[0][0] if offered else min(held)
        if not offered and root in set(self.walk_failed):  # #401 re-review N4: no button to point at
            return (f"{len(held[root][1])} files are missing from a library folder Static couldn't read in full, "
                    "so they and everyone's places are kept. Check the drive and the folder's permissions.")
        _, kept, base, admin = held[root]
        more = " Another library folder has missing files too." if len(held) > 1 else ""
        if len(kept) >= CONFIRM_ONLY_SHARE * base and not self._forgettable(root):
            # #401 S3 (lead decision): most of a folder that was never marked may be a late or missing drive
            # #401 re-review N2: never on a bare mount point (it would be learned, then Forget the real rows)
            confirm = (f" If the files really are gone, put an empty file named {MARKER} at the top of that folder, on "
                       "the drive itself, only once you can see your other files there; then \u201cForget them\u201d "
                       "appears.")
            return (f"{len(kept)} files went missing at once, most of a library folder, so they and everyone's places "
                    f"are kept: its drive may be late or missing. Check it's plugged in and mounted.{confirm}{more}")
        if len(kept) >= CONFIRM_ONLY_SHARE * base:
            return (f"{len(kept)} files went missing at once, most of a library folder, so they and everyone's places "
                    f"are kept until you confirm. Check the drive is plugged in and mounted. {how}{more}")
        if admin:  # #401 N3: the rolling cap's own words
            return (f"{len(kept)} files went missing over the last day, more than a library folder may lose without "
                    f"you, so they and everyone's places are kept until you confirm. {how}{more}")
        hours = f"{CONFIRM_SECONDS / 3600:.0f}"
        return (f"{len(kept)} files went missing at once, so they're kept for {hours} hours in case a drive dropped. "
                f"Check the drive if that's unexpected. {how}{more}")

    def _forgettable(self, root_index: int) -> bool:
        """#401 S3: most of a folder goes by Forget only once the folder is known as the drive (marked: root 0, the
        downloads folder too, once its marker passed ``_not_a_download``). A smaller hold (the 6 h band, the rolling
        cap) needs no marker."""
        _, kept, base, _ = self.held[root_index]
        if len(kept) < CONFIRM_ONLY_SHARE * base:
            return True
        return str(self.roots[root_index]) in self._marked_roots()

    def _offer_rows(self) -> list[tuple[int, str]]:
        """The held rows "Forget them" may take, one root at a time (#401 B2: one confirmation per root): the lowest
        root the last scan read with a hold (never one missing, empty or unmarked: the late-drive case shows no
        button). The next root's are offered once these are gone."""
        held, unavailable = dict(self.held), dict(self.unavailable)  # snapshots: a scan thread may change them
        failed = set(self.walk_failed)  # #401 B1: a folder the scan couldn't read may hold the files: never offered
        roots = sorted(i for i in held if i not in unavailable and i not in failed and self._forgettable(i))
        if held:
            return sorted((roots[0], rel) for rel in held[roots[0]][1]) if roots else []
        # nothing held: the files that may have moved (app/moved.py), by the same rules
        unsure = dict(self.unsure)
        doubts = sorted(i for i in unsure if i not in unavailable and i not in failed)
        return sorted((doubts[0], rel) for rel in unsure[doubts[0]]) if doubts else []

    def forget_places(self) -> int:
        """How many of the files "Forget them" would take have someone's place."""
        rows = self._offer_rows()
        if not rows:
            return 0
        with self.db.connect() as conn:
            placed = {(r[0], r[1]) for r in conn.execute(
                f"SELECT root_index, rel_path FROM media WHERE id IN ({moved.PLACED})")}  # noqa: S608 - constant SQL
        return sum(row in placed for row in rows)

    def forget_offer(self) -> tuple[int, str] | None:
        """(count, token) for Settings' button, or None when there is nothing to forget. The token names exactly these
        rows (one root's), so a press acts on what it showed and nothing more (#401 B1)."""
        rows = self._offer_rows()
        if not rows:
            return None
        return len(rows), hashlib.sha256("\n".join(f"{i}\0{rel}" for i, rel in rows).encode()).hexdigest()[:20]

    def forget(self, token: str, count: int) -> int:
        """Settings' "Forget them" (the administrator, CSRF, after a confirmation naming ``count``; routers/library.py):
        at once, under the scan lock, removes exactly the held rows its ``token`` names, if they're still the ones held,
        their root is there, readable, not empty and still marked if it ever was, and each file is still missing.
        Anything else raises ``ForgetRefused`` and removes nothing: never pending, never "whatever is missing now"."""
        if not self._lock.acquire(timeout=FORGET_WAIT):
            raise ForgetRefused("busy", "The library is being scanned. Try again in a minute.")
        try:
            if self.forget_offer() != (count, token):
                raise ForgetRefused("changed", "The missing files changed since the page showed them. Look again.")
            rows = self._offer_rows()
            known = self._marked_roots()
            unreadable = ForgetRefused("unavailable", "That library drive isn't readable right now, so nothing was "
                                                      "forgotten. Check it's plugged in and mounted.")
            for i in sorted({i for i, _ in rows}):
                root = self.roots[i]
                try:
                    if not root.is_dir():
                        raise unreadable
                    with os.scandir(root) as entries:
                        there = any(entries)
                except OSError:
                    there = False
                if not there or (str(root) in known and not self._marked(root)):
                    raise unreadable
            for i, rel in rows:
                # #401 B1: gone means "no such file" and nothing else: a file Clearstream can't look at (a folder it may
                # not read, an I/O error) may well be there
                try:
                    os.lstat(self.roots[i].resolve() / rel)
                except (FileNotFoundError, NotADirectoryError):  # #401 re-review N5: a file where its folder was
                    continue
                except OSError:
                    raise unreadable from None
                raise ForgetRefused("changed", "Some of those files are back. Look again.")
            history = self._removed_log()
            with self.db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.executemany("DELETE FROM media WHERE root_index=? AND rel_path=?", rows)
                self._note_removed(conn, history, Counter(i for i, _ in rows))
                conn.execute("COMMIT")
            for i in {i for i, _ in rows}:
                self.held.pop(i, None)
                left = self.unsure.get(i, frozenset()) - {rel for j, rel in rows if j == i}
                self.unsure = {k: v for k, v in {**self.unsure, i: left}.items() if v}
            self._save_held()
            log.info("library: forgot missing files at the administrator's word", extra={"rows": len(rows)})
            return len(rows)
        finally:
            self._lock.release()

    # --- kept across restarts (#401 S1, S2)
    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        paths = {str(root): i for i, root in enumerate(self.roots)}
        try:
            kept = json.loads(self.db.get_setting(HELD_KEY) or "{}")
        except (ValueError, TypeError):
            kept = {}
        now = time.monotonic()  # the 6 h count starts again (the safe way); rows, base and admin are kept
        for path, entry in (kept.items() if isinstance(kept, dict) else []):
            # #401 N2: each entry checked; a bad one is dropped, never raised
            rows, base = (entry.get("rows"), entry.get("base")) if isinstance(entry, dict) else (None, None)
            if (path in paths and isinstance(rows, list) and rows and all(isinstance(r, str) for r in rows)
                    and isinstance(base, int) and not isinstance(base, bool) and base > 0):
                self.held[paths[path]] = (now, frozenset(rows), base, entry.get("admin") is True)
        self._saved_held = json.dumps(self._held_json(), sort_keys=True)

    def _held_json(self) -> dict[str, Any]:
        return {str(self.roots[i]): {"rows": sorted(e[1]), "base": e[2], "admin": e[3]}
                for i, e in list(self.held.items()) if i < len(self.roots)}

    def _save_held(self) -> None:
        data = json.dumps(self._held_json(), sort_keys=True)
        if data != self._saved_held:
            self.db.set_setting(HELD_KEY, data)
            self._saved_held = data

    def _removed_log(self) -> dict[str, list[list[float]]]:
        """{root path: [[when, rows], ...]}, each entry checked (#401 N2: a bad one is dropped, never raised) and a
        time in the future read as now (N1: a clock set back can't make removals look old)."""
        try:
            data = json.loads(self.db.get_setting(REMOVED_KEY) or "{}")
        except (ValueError, TypeError):
            return {}
        now, clean = time.time(), {}
        for path, entries in (data.items() if isinstance(data, dict) else []):
            good = [[min(float(e[0]), now), int(e[1])] for e in (entries if isinstance(entries, list) else [])
                    if isinstance(e, list) and len(e) == 2
                    and all(isinstance(x, int | float) and not isinstance(x, bool) for x in e) and e[1] >= 0]
            if good:
                clean[str(path)] = good
        if clean != data:  # kept as read: a future time becomes this moment, so it ends a day later
            with contextlib.suppress(Exception):
                self.db.set_setting(REMOVED_KEY, json.dumps(clean))
        return clean

    def _recent_removed(self, root_index: int) -> int:
        cutoff = time.time() - DAY
        entries = self._removed_log().get(str(self.roots[root_index]), [])
        return int(sum(n for at, n in entries if at >= cutoff))

    def _note_removed(self, conn: sqlite3.Connection, data: dict[str, list[list[float]]], counts: Counter[int]) -> None:
        """Charge the daily allowance in the same transaction as the deletions."""
        counts = Counter({i: n for i, n in counts.items() if n and i < len(self.roots)})
        if not counts:
            return
        now = time.time()
        for i, n in counts.items():
            path = str(self.roots[i])
            data[path] = [e for e in data.get(path, []) if e[0] >= now - DAY] + [[now, n]]
        conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (REMOVED_KEY, json.dumps(data)))

    def _not_a_download(self, root: Path) -> bool:
        """#401 N1 (revised, lead decision): root 0 is qBittorrent's save path, so a marker there counts only once
        qBittorrent says no torrent lists it as one of its files. If it can't be asked, no new mark this scan (an
        existing one is kept)."""
        ask = self.marker_listed
        verdict = ask(root / MARKER) if ask is not None else None
        if verdict is None:
            log.info("downloads folder marker not learned this scan: qBittorrent couldn't be asked")
        elif verdict:
            log.warning("downloads folder marker ignored: a torrent lists it as its own file")
        return verdict is False

    @staticmethod
    def _marked(root: Path) -> bool:
        """The marker: a regular, empty file at the root's top (lstat, so never a link; never a folder or a file with
        bytes in it, as a download named so would be)."""
        try:
            st = (root / MARKER).lstat()
        except OSError:
            return False
        return stat.S_ISREG(st.st_mode) and st.st_size == 0

    def _marked_roots(self) -> set[str]:
        try:
            raw = self.db.get_setting(MARKED_KEY)
            return {str(p) for p in json.loads(raw)} if raw else set()
        except (ValueError, TypeError, OSError):
            return set()

    def _remember_marked(self, root: str, marked: bool) -> None:
        roots = self._marked_roots()
        roots = roots | {root} if marked else roots - {root}
        self.db.set_setting(MARKED_KEY, json.dumps(sorted(roots)))

    def _waiting_for_marker(self) -> bool:
        return any(e[3] or len(e[1]) >= CONFIRM_ONLY_SHARE * e[2] for e in list(self.held.values()))

    def _walk(self, root: Path, rows: Collection[str] = ()) -> tuple[list[Path], list[str]]:
        """The files under ``root``, and the folders it couldn't read (``onerror``: before, a folder lost to a
        permission or I/O error was skipped silently and its files looked deleted).
        A drive's own folders, and the downloads or library folders on it, add nothing here: their films are listed
        once, by their own root. A file there that already has a row (``rows``: this root's) is still listed, so an
        install from before this rule keeps everybody's place, finished marks, tracks and intros."""
        found: list[Path] = []
        failed: list[str] = []
        base_depth = len(root.parts)
        # Never for the downloads folder (the first root): only its own rows know an unfinished download.
        inside = {r.resolve() for r in self.roots if root != self.roots[0].resolve()} - {root}
        aside: set[Path] = set()  # such folders with rows from before

        def add(current: Path, name: str) -> bool:
            folder = current / name
            if current not in aside and folder not in inside and name.casefold() not in DRIVE_FOLDERS:
                return True
            start = folder.relative_to(root).as_posix() + "/"
            if any(rel.startswith(start) for rel in rows):
                aside.add(folder)
                return True
            return False

        for dirpath, dirnames, filenames in os.walk(root, followlinks=False,
                                                    onerror=lambda err: failed.append(str(err.filename))):
            current = Path(dirpath)
            if len(current.parts) - base_depth >= MAX_DEPTH:
                dirnames[:] = []
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and add(current, d)]
            for name in filenames:
                if name.startswith("."):
                    continue
                path = current / name
                if current in aside and path.relative_to(root).as_posix() not in rows:
                    continue
                try:
                    link = path.is_symlink()
                except OSError:  # unreadable (an I/O error): listed, so the scan keeps its row (the desk's review, S2)
                    link = False
                if link:
                    target = path.resolve()
                    if not is_within(target, root):
                        continue
                found.append(path)
        return found, failed

    async def run_forever(self, interval: float, run_first: bool) -> None:
        if not run_first:
            await asyncio.sleep(interval)
        while True:
            # Failures are logged inside scan(); keep the background loop alive.
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self.scan)
                await asyncio.to_thread(self.take_prints)
            await asyncio.sleep(interval)
