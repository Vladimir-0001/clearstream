"""Idle second look at found subtitles that the normal first-fit queue skips.

Run the production aligner against a private copy. Its metadata-only decisions
belong to that copy. Only an actual playable replacement goes back to the library.
"""
from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from app import health, jobs, subfinder, subsync

log = logging.getLogger(__name__)


def _install(fd: int, srt: Path, body: bytes, result: dict[str, Any]) -> None:
    """Same pending intent as subsync.install, with no fixed writable staging names."""
    pending = srt.with_suffix(".sync.pending").name
    with subfinder.stage_bytes(fd, body) as part:
        generation = subsync._generation(srt.parent / part)
        intent = {"generation": generation, "record": result, "find": False}
        subfinder.replace_bytes(fd, pending, json.dumps(intent).encode())
        os.replace(part, srt.name, src_dir_fd=fd, dst_dir_fd=fd)
    try:
        subfinder.replace_bytes(fd, subsync.record_path(srt).name, json.dumps(result).encode())
        os.unlink(pending, dir_fd=fd)
    except OSError as exc:
        raise subsync.RecordError(exc, subsync.identity(srt)) from exc


def _recheck(fd: int, folder: Path, path: Path, media_stamp: subsync.Identity, srt: Path,
             expected: subsync.Identity, stamp: subsync.Identity,
             stop: Callable[[], bool]
             ) -> Literal["confirmed", "unverified"] | tuple[subsync.Identity, subsync.Identity] | None:
    """Distinguish a positive in-time check from abstention, even with identical bytes."""
    original = srt.with_suffix(".orig.srt")
    with subsync.publication:
        if (subsync.identity(srt) != expected or subsync.identity(subsync.record_path(srt)) != stamp
                or subsync.needs_fit(srt)):
            raise subsync.Changed(srt.name)
        kept = subsync.record(srt)
        live = srt.read_bytes()
        backup = original.read_bytes() if original.exists() else None

    # The source may differ only in timestamps. Never let a short prefix become the
    # only remaining original, even if v2 could repair it on its private copy.
    if backup is not None and subsync._TIME.sub(b"#", backup) != subsync._TIME.sub(b"#", live):
        return None
    # A version marker alone can mean a failed migration. Check the playable
    # itself, without giving the verifier permission to re-fit a v2 alignment.
    verify_only = kept.get("status") == "aligned" and "fit_version" in kept
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch) / srt.name
        work.write_bytes(live)
        if backup is not None and not verify_only:
            (work.parent / original.name).write_bytes(backup)
        proposal = kept.copy()
        # On the private copy only. Otherwise align preserves an older "aligned"
        # on abstention, indistinguishable from a positive check of this clock.
        for field in ("status", "exact", "fit_version", "fitted_at", "in_time", "why", "migration_error"):
            proposal.pop(field, None)
        subsync.record_path(work).write_text(json.dumps(proposal))
        if stop():
            raise subsync.Deferred("foreground activity")
        result = subsync.align(path, work, stop=stop)
        if stop():
            raise subsync.Deferred("foreground activity")
        candidate = work.read_bytes()
        with subsync.publication:
            if (subsync.identity(path) != media_stamp or not subfinder.plain(folder)
                    or not os.path.samestat(folder.lstat(), os.fstat(fd))
                    or subsync.identity(srt) != expected or subsync.identity(subsync.record_path(srt)) != stamp
                    or (original.read_bytes() if original.exists() else None) != backup):
                raise subsync.Changed(srt.name)
            if candidate == live:
                return "confirmed" if result.get("status") == "aligned" else "unverified"
            if verify_only:
                return "unverified"
            if "exact" in kept:
                result["exact"] = kept["exact"]  # provider provenance
            if backup is None:
                subfinder.replace_bytes(fd, original.name, live)
            _install(fd, srt, candidate, result)
            # Capture both identities while the publication lock still covers
            # this install. A later Find must never inherit its confirmation.
            return subsync.identity(srt), subsync.identity(subsync.record_path(srt))


def attempt(state: Any, media_id: int, srt: Path, expected: subsync.Identity,
            stop: Callable[[], bool]) -> bool | None:
    """None means skipped without decoding. Cache a no-op outside the playable folder."""
    folder = srt.parent
    if folder.parent != subfinder._ROOT or not subfinder.plain(folder):
        return None
    with subfinder.pinned(folder) as fd:
        # The aligner and record reader accept paths. Keep reads on the same opened
        # Linux directory as the directory-relative publication below.
        bound = Path(f"/proc/self/fd/{fd}") / srt.name
        return _attempt(state, media_id, fd, folder, bound, expected, stop)


def _attempt(state: Any, media_id: int, fd: int, folder: Path, srt: Path, expected: subsync.Identity,
             stop: Callable[[], bool]) -> bool | None:
    from app.routers import media

    with subsync.publication:
        if subsync.needs_fit(srt):
            return None  # fresh Find or interrupted install belongs to fit_pass
        kept = subsync.record(srt)
        legacy = "fit_version" not in kept and (kept.get("exact") or kept.get("status") in ("exact", "aligned"))
        if not legacy and kept.get("status") not in ("unverified", "aligned"):
            return None
        stamp = subsync.identity(subsync.record_path(srt))
    with state.db.connect() as conn:
        row = conn.execute("SELECT size, mtime FROM media WHERE id=?", (media_id,)).fetchone()
        if row is None:
            return None
    if stop():
        raise subsync.Deferred("foreground activity")
    path, current = media._resolve(state, media_id)
    disk = path.stat()
    if (subfinder.folder(path) != folder
            or not (row["size"] == current["size"] == disk.st_size)
            or not (row["mtime"] == current["mtime"] == disk.st_mtime)
            or (srt.parent / subfinder.SIZE).read_text().strip() != str(row["size"])):
        return None
    media_stamp = (disk.st_dev, disk.st_ino, disk.st_ctime_ns)
    generation = row["size"], row["mtime"], media_stamp
    key, confirmed, unverified = subfinder.timing_plans(media_id, srt.stem, expected, stamp, *generation)
    with state.db.connect() as conn:
        if conn.execute("SELECT 1 FROM probe_cache WHERE cache_key=? AND plan IN (?,?)",
                        (key, confirmed, unverified)).fetchone():
            return None
    outcome = _recheck(fd, folder, path, media_stamp, srt, expected, stamp, stop)
    if outcome is None:
        return None
    if isinstance(outcome, tuple):
        key, confirmed, _ = subfinder.timing_plans(media_id, srt.stem, *outcome, *generation)
    with state.db.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO probe_cache(cache_key, plan, created_at) VALUES(?,?,?)",
                     (key, unverified if outcome == "unverified" else confirmed, time.time()))
    return isinstance(outcome, tuple)


def attach(monitor: health.HealthMonitor) -> health.HealthMonitor:
    """Wire the idle worker at startup without making health depend on the caretaker."""
    monitor.recheck_pass = functools.partial(run, monitor)
    return monitor


async def run(monitor: health.HealthMonitor) -> int:
    """Use spare capacity only after the normal queue, at most one caretaker batch."""
    from app import caretaker, readyahead
    from app.routers import media

    ahead = readyahead.service(monitor.state)

    def stop() -> bool:
        return (ahead._playback_active() or health.busy(monitor.state) is not None
                or caretaker._seen_lately(monitor.state.db, time.time()))

    if await asyncio.to_thread(stop):
        return 0
    tried = changed = 0
    # Newer library additions first, independent of directory iteration order.
    tracks = await asyncio.to_thread(health.fit_candidates, monitor.state)
    for media_id, srt in sorted(tracks, reverse=True):
        identity = None
        try:
            identity = await asyncio.to_thread(subsync.identity, srt)
            retry = monitor._fit_retry.get(srt)
            if retry and retry[1] == identity and retry[0] > time.monotonic():
                continue
            result = await jobs.run(attempt, monitor.state, media_id, srt, identity, stop)
            if result is None:
                continue
            media._subtitle_tracks.clear()  # a positive no-op also changes the track label
            if result:
                changed += 1
        except subsync.Deferred:
            break
        except subsync.Changed:
            continue
        except Exception as exc:  # noqa: BLE001 - leave even the previous record intact on failure
            if isinstance(exc, subsync.RecordError):
                identity = exc.installed
                media._subtitle_tracks.clear()
            monitor._fit_retry[srt] = (time.monotonic() + health.RETRY_FAILED, identity)
            log.warning("subtitle recheck deferred", extra={"media_id": media_id, "reason": type(exc).__name__})
        tried += 1
        if tried >= caretaker.ACTIONS_PER_TICK:
            break
        await asyncio.sleep(health.PAUSE_SECONDS)
    return changed
