"""Background media indexing into SQLite.

Walks each configured media root (downloads + optional extra libraries), records playable files and
an optional sidecar poster (``<name>.jpg``, ``poster.jpg``, ``folder.jpg`` ...), and prunes entries
whose files disappeared. Symlinks are never followed out of a root.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from app.db import Database
from app.paths import is_within

log = logging.getLogger(__name__)

VIDEO_EXT = {".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".mkv": "video/x-matroska",
             ".mov": "video/quicktime", ".ogv": "video/ogg", ".avi": "video/x-msvideo"}
AUDIO_EXT = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".flac": "audio/flac",
             ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg", ".wav": "audio/wav"}
POSTER_NAMES = ("poster", "folder", "cover")
POSTER_EXT = (".jpg", ".jpeg", ".png", ".webp")
MAX_DEPTH = 12
# Bonus material that is not a title of its own: release samples and extras folders (Plex/Jellyfin
# conventions). Listing them gave the library films called "Sample" and "Outtakes".
EXTRAS_DIRS = {"sample", "samples", "extras", "extra", "featurettes", "featurette", "behind the scenes",
               "deleted scenes", "trailers", "outtakes", "bonus", "bonus features", "interviews"}
EXTRAS_FILE = re.compile(
    r"(?i)(?:^sample(?:$|-)|[ ._-]sample$|^outtakes?$|[ ._-]outtakes?$"
    r"|-(?:trailer|featurette|behindthescenes|deleted|deletedscene|interview|outtakes?|extra)$)"
)


def classify(path: Path) -> tuple[str, str] | None:
    ext = path.suffix.lower()
    if ext in VIDEO_EXT:
        return "video", VIDEO_EXT[ext]
    if ext in AUDIO_EXT:
        return "audio", AUDIO_EXT[ext]
    return None


def is_extra(path: Path, root: Path) -> bool:
    """A sample or bonus video (``movie-sample.mkv``, ``Featurettes/...``), not a film or episode."""
    folders = path.relative_to(root).parts[:-1] if path.is_relative_to(root) else path.parts[:-1]
    if any(re.sub(r"[._-]+", " ", f).strip().casefold() in EXTRAS_DIRS for f in folders):
        return True
    return bool(EXTRAS_FILE.search(path.stem.strip()))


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


UPSERT = """INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, poster_rel_path, indexed_at)
    VALUES(?,?,?,?,?,?,?,?,?)
    ON CONFLICT(root_index, rel_path) DO UPDATE SET
      title=excluded.title, kind=excluded.kind, mime=excluded.mime, size=excluded.size, mtime=excluded.mtime,
      poster_rel_path=excluded.poster_rel_path, indexed_at=excluded.indexed_at"""


@dataclass
class IndexStats:
    scanned: int = 0
    upserted: int = 0
    removed: int = 0
    duration_ms: int = 0


class MediaIndexer:
    def __init__(self, db: Database, roots: list[Path]) -> None:
        self.db = db
        self.roots = roots
        self._lock = threading.Lock()
        self.last_run: float | None = None
        self.last_stats: IndexStats | None = None
        self.running = False
        self._tasks: set[asyncio.Task[object]] = set()
        self.listeners: list[Callable[[], None]] = []  # called (from any thread) after files were added or changed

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
        root_resolved = self.roots[root_index].resolve()
        if kind[0] == "video" and is_extra(path.resolve(), root_resolved):
            return False
        try:
            st = path.stat()
            rel = path.resolve().relative_to(root_resolved).as_posix()
        except (OSError, ValueError):
            return False
        row = (root_index, rel, pretty_title(path), kind[0], kind[1], st.st_size, st.st_mtime,
               find_poster(path, root_resolved), time.time())
        with self.db.connect() as conn:
            conn.execute(UPSERT, row)
        self._changed()
        return True

    def scan(self) -> IndexStats:
        if not self._lock.acquire(blocking=False):
            log.info("index scan already running; skipping")
            return self.last_stats or IndexStats()
        self.running = True
        started = time.monotonic()
        stats = IndexStats()
        try:
            now = time.time()
            # Walk and stat outside any transaction: on a slow or stalled share this takes seconds
            # to minutes, and holding the write lock meanwhile failed every other writer (sessions,
            # progress saves) with "database is locked". The write below is one short transaction.
            rows: list[tuple[object, ...]] = []
            scanned_roots: list[int] = []
            for root_index, root in enumerate(self.roots):
                if not root.is_dir():
                    # Unmounted share: keep its entries instead of wiping the library.
                    log.warning("media root unavailable", extra={"root": str(root)})
                    continue
                scanned_roots.append(root_index)
                root_resolved = root.resolve()
                for path in self._walk(root_resolved):
                    kind = classify(path)
                    if kind is None or (kind[0] == "video" and is_extra(path, root_resolved)):
                        continue
                    stats.scanned += 1
                    try:
                        st = path.stat()
                    except OSError:
                        continue
                    rel = path.relative_to(root_resolved).as_posix()
                    rows.append((root_index, rel, pretty_title(path), kind[0], kind[1], st.st_size, st.st_mtime,
                                 find_poster(path, root_resolved), now))
            # Write only what changed. Rewriting every row on each scan (scans run every minute or so while
            # downloads are being played) held the write lock long enough on a stalled disk to fail playback
            # saves and title checks with "database is locked" (seen in multi-viewer continuity tests).
            with self.db.connect() as conn:
                existing = {
                    (r["root_index"], r["rel_path"]): (r["id"], r["title"], r["kind"], r["mime"], r["size"],
                                                       r["mtime"], r["poster_rel_path"])
                    for r in conn.execute("SELECT id, root_index, rel_path, title, kind, mime, size, mtime, "
                                          "poster_rel_path FROM media")
                }
            seen = {(row[0], row[1]) for row in rows}
            changed = [row for row in rows if existing.get((row[0], row[1]), (None,))[1:] != tuple(row[2:8])]
            gone = [old[0] for key, old in existing.items()
                    if (key[0] in scanned_roots and key not in seen) or key[0] >= len(self.roots)]
            if changed or gone:
                with self.db.connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    conn.executemany(UPSERT, changed)
                    for i in range(0, len(gone), 500):
                        chunk = gone[i:i + 500]
                        conn.execute(f"DELETE FROM media WHERE id IN ({','.join('?' * len(chunk))})", chunk)  # noqa: S608
                    conn.execute("COMMIT")
            if changed:
                self._changed()
            stats.upserted = len(changed)
            stats.removed = len(gone)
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

    def _walk(self, root: Path) -> list[Path]:
        found: list[Path] = []
        base_depth = len(root.parts)
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            current = Path(dirpath)
            if len(current.parts) - base_depth >= MAX_DEPTH:
                dirnames[:] = []
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for name in filenames:
                if name.startswith("."):
                    continue
                path = current / name
                if path.is_symlink():
                    target = path.resolve()
                    if not is_within(target, root):
                        continue
                found.append(path)
        return found

    async def run_forever(self, interval: float, run_first: bool) -> None:
        if not run_first:
            await asyncio.sleep(interval)
        while True:
            # Failures are logged inside scan(); keep the background loop alive.
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self.scan)
            await asyncio.sleep(interval)
