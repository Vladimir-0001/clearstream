"""Keep library Play off the slow downloads disk.

The production library sits on a busy 2 TB spinning disk mounted as NTFS through FUSE. Measured live: the first
ffprobe of a film nobody had played took 8 s, and its first HLS segments 12 s, while the same film played again
started in about 2 s. Two remedies:

- ``probe_library``: probe every library video once in the background (one at a time, with a pause between files)
  so ``playback-info`` is answered from the persisted plan (``transcode.probe(..., db=...)``).
- ``index_library``: build the keyframe index of every film whose video is copied for the iPhone's native player
  (``vod.index_ahead``), only while nobody is watching. Without it the first Play of a long film waited for that
  index (over 20 s cold for 2.5 h) or, after ``vod.PLAY_INDEX_SECONDS``, converted video it could have copied.
- ``credits_library``: find where each episode's closing credits start (``credits.credits_start``), only while
  nobody is watching, so the player's next-episode card appears when the credits begin (docs/CREDITS.md).
- ``warm_file``: when a title page shows a library copy, read the first ``HEAD_BYTES`` and last ``TAIL_BYTES`` of
  the file into the page cache, so Play's first reads come from memory. One read at a time, at most ``WARM_QUEUE``
  waiting; another warm of the same file within ``WARM_TTL`` is skipped, whatever its resume point.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from pathlib import Path
from typing import Any

from app import jobs

log = logging.getLogger("clearstream.warmup")

PROBE_INTERVAL = 1800.0
PROBE_PAUSE = 2.0  # between files, so the background pass never competes hard with someone watching
HEAD_BYTES = 32 * 1024 * 1024
TAIL_BYTES = 4 * 1024 * 1024
WARM_TTL = 600.0
CHUNK = 1024 * 1024

# Warm reads queued behind the one running; past that a request is dropped (round-5 security review: a member
# stepping through media ids queued a 36 MB read per file).
WARM_QUEUE = 4

_warm_locks: tuple[asyncio.AbstractEventLoop, asyncio.Lock] | None = None
_waiting = 0
_warmed: dict[str, float] = {}


def _warm_lock() -> asyncio.Lock:
    """One lock per event loop (the app has one; tests start a new loop each time)."""
    global _warm_locks
    loop = asyncio.get_running_loop()
    if _warm_locks is None or _warm_locks[0] is not loop:
        _warm_locks = (loop, asyncio.Lock())
    return _warm_locks[1]


RESUME_HEAD_BYTES = 4 * 1024 * 1024  # a resume reads only the container header from the start ...
RESUME_LEAD_BYTES = 2 * 1024 * 1024  # ... and HEAD_BYTES from a little before the resume point's estimated byte


def _read_span(f: Any, start: int, length: int) -> None:
    f.seek(max(0, start))
    left = length
    while left > 0 and f.read(min(CHUNK, left)):
        left -= CHUNK


def _read_ends(path: Path, fraction: float = 0.0) -> None:
    """``fraction``: where Play will start, as a share of the file's duration (0 = the beginning). The byte there is
    estimated from the average bitrate, which is close enough for a 32 MB read (round-2 audit: a resume used to
    warm the start of the file, which the resumed session never reads)."""
    with path.open("rb") as f:
        size = f.seek(0, 2)
        if fraction > 0:
            _read_span(f, 0, min(size, RESUME_HEAD_BYTES))
            _read_span(f, int(size * fraction) - RESUME_LEAD_BYTES, HEAD_BYTES)
        else:
            _read_span(f, 0, min(size, HEAD_BYTES))
        if size > HEAD_BYTES + TAIL_BYTES:  # an MP4 index often sits at the end
            _read_span(f, size - TAIL_BYTES, TAIL_BYTES)


async def warm_file(path: Path, fraction: float = 0.0) -> None:
    """At most one warm per file per WARM_TTL, whatever ``fraction`` (round-5 security review: keyed by the resume
    point to 0.001, each new ``at`` was another 36 MB read of the same film). A resume point that moves within the TTL
    was just played, so playback left it in the page cache anyway."""
    global _waiting
    fraction = min(max(fraction, 0.0), 1.0)
    key = str(path)
    if _warmed.get(key, 0) > time.monotonic() or _waiting >= WARM_QUEUE:
        return
    _warmed[key] = time.monotonic() + WARM_TTL
    if len(_warmed) > 1024:
        _warmed.clear()
    lock = _warm_lock()
    _waiting += 1
    try:
        await lock.acquire()
    finally:
        _waiting -= 1
    try:
        with contextlib.suppress(OSError):
            await (jobs.run(_read_ends, path, fraction) if fraction else jobs.run(_read_ends, path))
    finally:
        lock.release()


def _video_rows(state: Any, columns: str) -> list[dict[str, Any]]:
    """Library videos, newest first. Blocking (SQLite on the NAS disk): run it in a thread."""
    with state.db.connect() as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT {columns} FROM media WHERE kind='video' ORDER BY id DESC")]  # noqa: S608 - fixed column lists


async def probe_library(state: Any) -> int:
    """Probe library videos that have no stored plan yet. Returns how many were probed."""
    from app import health, transcode
    from app.routers.media import _resolve
    from app.watch import finished_files, unfinished_local

    rows = await asyncio.to_thread(_video_rows, state, "id, root_index, rel_path, mime, size, mtime")
    torrents: list[dict[str, Any]] = []
    with contextlib.suppress(Exception):
        torrents = await state.qbit.torrents()
    # A file complete in a pack that fetches another is probed like any library file (round 5, GET-AND-PLAY.md).
    finished: set[str] = set()
    with contextlib.suppress(Exception):
        finished = await finished_files(state, torrents, {r["rel_path"] for r in rows if r["root_index"] == 0})
    done = 0
    for row in rows:
        if unfinished_local(row, torrents, state.settings.qbit_save_path, finished):
            continue  # still downloading: probed through the partial-file gate when played
        stamp = (int(row["size"]), float(row["mtime"]))
        for hevc in (False, True):
            with contextlib.suppress(Exception):
                path, _ = await asyncio.to_thread(_resolve, state, int(row["id"]))
                if await asyncio.to_thread(health.not_downloaded, path):
                    break  # mostly holes (docs/CREDITS.md "Holey files the downloads list doesn't know")
                key = (str(path), stamp[0], stamp[1], str(row["mime"]), hevc)
                if await asyncio.to_thread(transcode._load_plan, state.db, key) is not None:
                    continue
                await transcode.probe(path, str(row["mime"]), hevc=hevc, stamp=stamp, db=state.db)
                done += 1
                await asyncio.sleep(PROBE_PAUSE)
    return done


async def index_library(state: Any) -> int:
    """Store the native-player keyframe index of copyable library films. Stops while someone watches (the reads
    seek all over the library disk). Returns how many films were indexed."""
    from app import health, transcode, vod
    from app.routers.media import _resolve

    rows = await asyncio.to_thread(_video_rows, state, "id, rel_path, mime, size, mtime")
    done = 0
    for row in rows:
        stamp = (int(row["size"]), float(row["mtime"]))
        with contextlib.suppress(Exception):
            path, _ = await asyncio.to_thread(_resolve, state, int(row["id"]))
            if await asyncio.to_thread(health.not_downloaded, path):
                continue  # mostly holes: its keyframes read as zeros
            for hevc in (False, True):
                plan = await asyncio.to_thread(transcode._load_plan, state.db,
                                               (str(path), stamp[0], stamp[1], str(row["mime"]), hevc))
                if not plan or not plan.get("copy_video"):
                    continue
                if await asyncio.to_thread(health.busy, state):
                    return done
                if await vod.index_ahead(path, plan, stamp, health._low_priority(), int(row["id"])):
                    done += 1
                    await asyncio.sleep(PROBE_PAUSE)
                break  # both plans share one index
    return done


async def credits_library(state: Any) -> int:
    """Detect the closing credits of library episodes ahead of Play. Stops while someone watches (it reads the
    last minutes of each file). Returns how many episodes were looked at.

    Never an episode still downloading (docs/CREDITS.md "Unfinished downloads in the background pass"): its tail is
    not written yet, and "no credits" kept under its indexed stamp was answered after it finished. While
    qBittorrent doesn't answer, nothing on the downloads drive is looked at (unlike ``probe_library``, which then
    probes everything): any of it may be downloading."""
    from app import credits, health, transcode
    from app.routers.library import file_identity
    from app.routers.media import _resolve
    from app.watch import finished_files, unfinished_local

    rows = await asyncio.to_thread(_video_rows, state, "id, root_index, rel_path, kind, mime, size, mtime")
    torrents: list[dict[str, Any]] | None = None
    with contextlib.suppress(Exception):
        torrents = await state.qbit.torrents()
    finished: set[str] = set()
    if torrents:
        with contextlib.suppress(Exception):  # unknown: a pack's finished episode waits for the next pass
            finished = await finished_files(state, torrents, {r["rel_path"] for r in rows if r["root_index"] == 0})
    done = 0
    for row in rows:
        if int(row["size"]) <= 0 or file_identity(row)[0] != "series":
            continue
        if row["root_index"] == 0 and (
                torrents is None or unfinished_local(row, torrents, state.settings.qbit_save_path, finished)):
            continue  # downloading, or can't tell: the next pass, or the player's own ask once it has finished
        stamp = (int(row["size"]), float(row["mtime"]))
        with contextlib.suppress(Exception):
            path, _ = await asyncio.to_thread(_resolve, state, int(row["id"]))
            if await asyncio.to_thread(health.not_downloaded, path):
                continue  # mostly holes the downloads list doesn't know of: its end reads as zeros
            if await asyncio.to_thread(credits.looked_at, state.db, path, stamp):
                continue
            plan = await asyncio.to_thread(transcode._load_plan, state.db,
                                           (str(path), stamp[0], stamp[1], str(row["mime"]), False))
            duration = transcode._float((plan or {}).get("duration"))
            if duration is None:
                continue  # probe_library has not reached it yet; the next pass will
            if await asyncio.to_thread(health.busy, state):
                return done
            await credits.credits_start(state.db, path, duration, stamp, health._low_priority(),
                                        video=(plan or {}).get("video"))
            done += 1
            await asyncio.sleep(PROBE_PAUSE)
    return done


async def run_forever(state: Any) -> None:
    from app import vod

    vod.use_db(state.db)
    await asyncio.sleep(60)  # after startup and the first library scan
    while True:
        try:
            probed = await probe_library(state)
            if probed:
                log.info("library probed ahead", extra={"probed": probed})
            indexed = await index_library(state)
            if indexed:
                log.info("library keyframes indexed ahead", extra={"indexed": indexed})
            found = await credits_library(state)
            if found:
                log.info("episode credits detected ahead", extra={"episodes": found})
        except Exception:  # keep the background loop alive
            log.exception("library probe pass failed")
        await asyncio.sleep(PROBE_INTERVAL)
