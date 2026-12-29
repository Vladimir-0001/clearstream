"""Idle second look at found subtitles that the normal first-fit queue skips.

Run the production aligner against a private copy. Its metadata-only decisions
belong to that copy. Only an actual playable replacement goes back to the library.
"""
from __future__ import annotations

import asyncio
import contextlib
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

# Day 41: the version-3 check of stored tracks (median 0.9 s CPU each) takes a bigger quiet batch, and the next sweep
# comes health.RECHECK_AGAIN later while one is cut short. Every track still re-asks the stop rule first.
V3_PER_SWEEP = 25
WATCHING_DAYS = 14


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


def _eligible(srt: Path, warm: bool) -> bool:
    """A warm worker may also verify a new Find on its private copy.
    Migrations, interrupted publication and incomplete backups stay with fit_pass.
    """
    if not subsync.needs_fit(srt):
        return True
    if not warm or subsync._pending(srt) is not None or srt.with_suffix(".orig.srt").exists():
        return False
    saved = subsync.record(srt)
    return saved.get("status") == "unverified" and "fitted_at" not in saved and "why" not in saved


def _recheck(fd: int, folder: Path, path: Path, media_stamp: subsync.Identity, srt: Path,
             expected: subsync.Identity, stamp: subsync.Identity,
             stop: Callable[[], bool], warm: bool
             ) -> (Literal["confirmed", "unverified", "differs", "withheld"]
                   | tuple[subsync.Identity, subsync.Identity] | None):
    """Distinguish a positive in-time check from abstention, even with identical bytes. "differs": a fresh fit or the
    speech check disagrees with a published fit (stored like "unverified", but never kept confirmed by ``_stood``)."""
    original = srt.with_suffix(".orig.srt")
    with subsync.publication:
        if (subsync.identity(srt) != expected or subsync.identity(subsync.record_path(srt)) != stamp
                or not _eligible(srt, warm)):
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
    # Day 41: a fit made before the onset fit (version 2) is refitted from its original once.
    older = subsync.ONSET and isinstance(kept.get("fit_version"), int) and kept["fit_version"] < 3
    verify_only = kept.get("status") == "aligned" and "fit_version" in kept and not older
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch) / srt.name
        work.write_bytes(live)
        if backup is not None and not verify_only:
            (work.parent / original.name).write_bytes(backup)
        proposal = kept.copy()
        # On the private copy only. Otherwise align preserves an older "aligned"
        # on abstention, indistinguishable from a positive check of this clock.
        for field in ("status", "exact", "fit_version", "fitted_at", "in_time", "why", "migration_error", "chosen_at"):
            proposal.pop(field, None)
        subsync.record_path(work).write_text(json.dumps(proposal))
        if stop():
            raise subsync.Deferred("foreground activity")
        result = subsync.align(path, work, stop=stop)
        if stop():
            raise subsync.Deferred("foreground activity")
        # Day 41: align moved the private copy aside when its words don't match this episode's speech.
        wrong = result.get("status") == "wrong"
        candidate = None if wrong else work.read_bytes()
        with subsync.publication:
            if (subsync.identity(path) != media_stamp or not subfinder.plain(folder)
                    or not os.path.samestat(folder.lstat(), os.fstat(fd))
                    or subsync.identity(srt) != expected or subsync.identity(subsync.record_path(srt)) != stamp
                    or (original.read_bytes() if original.exists() else None) != backup):
                raise subsync.Changed(srt.name)
            if wrong:
                # A second look never withdraws a day-41 alignment on its own, nor one put back with Undo (S-a).
                if verify_only or kept.get("chosen_at"):
                    return "differs"  # the words disagree: a real doubt, never kept confirmed by ``_stood``
                subsync.withhold(srt, (live, backup), kept | {
                    f: result[f] for f in ("status", "fitted_at", "fit_version", "cpu_s") if f in result}, fd=fd)
                return "withheld"
            if candidate == live:
                return "confirmed" if result.get("status") == "aligned" else "unverified"
            if verify_only:
                return "differs"
            for field in ("exact", "chosen_at"):  # provider provenance; the Undo marker (S-a), dropped on the copy
                if field in kept:
                    result[field] = kept[field]
            if backup is None:
                subfinder.replace_bytes(fd, original.name, live)
            _install(fd, srt, candidate, result)
            # Capture both identities while the publication lock still covers
            # this install. A later Find must never inherit its confirmation.
            return subsync.identity(srt), subsync.identity(subsync.record_path(srt))


def _stood(conn: Any, key: str, playable: subsync.Identity, generation: tuple[Any, ...]) -> bool:
    """Bug #51: a check already confirmed these very subtitle bytes on this very movie (only the record changed since,
    a metadata note). An unsure check now never relabels that fit as doubtful."""
    row = conn.execute("SELECT plan FROM probe_cache WHERE cache_key=?", (key,)).fetchone()
    try:
        plan = json.loads(row[0]) if row else None
    except ValueError:
        return False
    return (isinstance(plan, list) and len(plan) == 6 and plan[5] is True
            and plan[0] == json.loads(json.dumps(playable)) and plan[2:5] == json.loads(json.dumps(list(generation))))


def attempt(state: Any, media_id: int, srt: Path, expected: subsync.Identity,
            stop: Callable[[], bool], warm: bool = False) -> bool | None:
    """None means skipped without decoding. Cache a no-op outside the playable folder."""
    folder = srt.parent
    if folder.parent != subfinder._ROOT or not subfinder.plain(folder):
        return None
    with subfinder.pinned(folder) as fd:
        # The aligner and record reader accept paths. Keep reads on the same opened
        # Linux directory as the directory-relative publication below.
        bound = Path(f"/proc/self/fd/{fd}") / srt.name
        return _attempt(state, media_id, fd, folder, bound, expected, stop, warm)


def _attempt(state: Any, media_id: int, fd: int, folder: Path, srt: Path, expected: subsync.Identity,
             stop: Callable[[], bool], warm: bool = False) -> bool | None:
    from app.routers import media

    with subsync.publication:
        if not _eligible(srt, warm):
            return None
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
    outcome = _recheck(fd, folder, path, media_stamp, srt, expected, stamp, stop, warm)
    if outcome is None:
        return None
    if outcome == "withheld":
        # Nothing left to cache. The stored facts are recomputed (embedded tracks too) so the sweep's Find sees the gap.
        with contextlib.suppress(health.CheckFailed, OSError):
            health.add_subtitles(state.db, current, path, health._root_of(state, current))
        return True
    if isinstance(outcome, tuple):
        key, confirmed, _ = subfinder.timing_plans(media_id, srt.stem, *outcome, *generation)
    with state.db.connect() as conn:
        # Bug #51: only abstention keeps an earlier confirmation; a fresh fit that disagrees ("differs") downgrades.
        if outcome == "unverified" and _stood(conn, key, expected, generation):
            outcome = "confirmed"
        conn.execute("INSERT OR REPLACE INTO probe_cache(cache_key, plan, created_at) VALUES(?,?,?)",
                     (key, unverified if outcome in ("unverified", "differs") else confirmed, time.time()))
    return isinstance(outcome, tuple)


def _watching(db: Any) -> set[int]:
    """Files with a playback position from the last WATCHING_DAYS and the ones after them in their folder (the next
    episodes of a season). Blocking."""
    since, ids = time.time() - WATCHING_DAYS * 86400, set()
    with db.connect() as conn:
        for row in conn.execute("SELECT DISTINCT m.id, m.root_index, m.rel_path FROM user_playback u "
                                "JOIN media m ON m.id = u.media_id WHERE u.updated_at > ?", (since,)).fetchall():
            ids.add(int(row[0]))
            folder = str(row[2]).rpartition("/")[0]
            if folder:  # "/" < "0": the range is this file and the later ones in the same folder
                ids.update(int(r[0]) for r in conn.execute(
                    "SELECT id FROM media WHERE root_index = ? AND rel_path >= ? AND rel_path < ?",
                    (row[1], row[2], folder + "0")))
    return ids


def attach(monitor: health.HealthMonitor, *, warm: bool = True) -> health.HealthMonitor:
    """Wire the idle worker at startup without making health depend on the caretaker."""
    monitor.recheck_pass = functools.partial(run, monitor)
    if not warm:
        # Release channels can disable speculative NAS reads or automated writes.
        # Clear the optional callbacks even on a reused monitor.
        monitor.captions = None
        monitor.warm_fit = None
        return monitor

    from app import caretaker, subtitle_warm

    monitor.captions = health.EpisodeCaptions(
        offer=functools.partial(subtitle_warm.offer, monitor.state),
        foreground=functools.partial(subtitle_warm.foreground, monitor.state),
        status=functools.partial(subtitle_warm.status, monitor.state),
        availability=functools.partial(subtitle_warm.availability, monitor.state),
        find_ahead=functools.partial(subtitle_warm.find_ahead, monitor.state),
        find_ready=functools.partial(subtitle_warm.find_ready, monitor.state),
    )

    def warm_fit(mid: int, srt: Path, identity: subsync.Identity, stop: Callable[[], bool]) -> bool | None:
        def defer() -> bool:
            try:
                # A find while someone watches goes first (``fit_soon``): yield the soundtrack read to it.
                return monitor.soon_waiting() or stop() or caretaker._seen_lately(monitor.state.db, time.time())
            except Exception:  # noqa: BLE001 - never strand a running decoder on a failed presence read
                return True

        if defer():
            return None
        return attempt(monitor.state, mid, srt, identity, defer, True)

    monitor.warm_fit = warm_fit
    return monitor


async def run(monitor: health.HealthMonitor) -> int:
    """Use spare capacity only after the normal queue, at most one caretaker batch."""
    from app import caretaker, readyahead
    from app.routers import media

    ahead = readyahead.service(monitor.state)

    def stop() -> bool:
        return (monitor.soon_waiting() or ahead._playback_active() or health.busy(monitor.state) is not None
                or caretaker._seen_lately(monitor.state.db, time.time()))

    if await asyncio.to_thread(stop):
        return 0
    tried = changed = 0
    limit = V3_PER_SWEEP if subsync.ONSET else caretaker.ACTIONS_PER_TICK
    monitor.recheck_again = False
    # Shows being watched and their next episodes, then warmed files, then newer library additions.
    tracks = await asyncio.to_thread(health.fit_candidates, monitor.state)
    recent = getattr(getattr(monitor.state, "_subtitle_warm", None), "cache", {})
    watching = await asyncio.to_thread(_watching, monitor.state.db) if subsync.ONSET else set()
    for media_id, srt in sorted(tracks, key=lambda t: (t[0] in watching, t[0] in recent, t), reverse=True):
        identity = None
        try:
            if tried and await asyncio.to_thread(stop):
                raise subsync.Deferred("foreground activity")
            identity = await asyncio.to_thread(subsync.identity, srt)
            retry = monitor._fit_retry.get(srt)
            if retry and retry[1] == identity and retry[0] > time.monotonic():
                continue
            result = await jobs.fit(attempt, monitor.state, media_id, srt, identity, stop)
            if result is None:
                continue
            media._subtitle_tracks.clear()  # a positive no-op also changes the track label
            if result:
                changed += 1
        except subsync.Deferred:
            monitor.recheck_again = subsync.ONSET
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
        if tried >= limit:
            monitor.recheck_again = subsync.ONSET
            break
        await asyncio.sleep(health.PAUSE_SECONDS)
    if changed:
        monitor.poke()  # a withheld language is a gap now: the next sweep's Find looks for another
    return changed
