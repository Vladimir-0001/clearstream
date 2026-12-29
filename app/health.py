"""Library health: verify every library file cheaply, so damage is found before someone is mid-film.

``check(path)`` runs a handful of bounded ffprobe/ffmpeg reads at low priority, never a full decode:

- the container opens and has a duration and the streams its kind needs;
- the file is not implausibly small for its duration;
- every audio and video stream reaches the end: packet headers in the last ``END_SECONDS`` are read, and a
  stream missing there is located with a coarse probe at several points, then a binary search with short
  reads. Ending within the last ``TAIL_SECONDS`` is fine; within the last ``CREDITS_FRACTION`` is a warning
  (some encodes drop the sound of the end credits); earlier is bad;
- at 10/50/90 % every stream has packets (no gap) and a short decode sample (``SAMPLE_SECONDS``)
  produces no decoder errors.

Results live in ``media_health`` with the file's path, size and mtime and the check ``VERSION``, so a
changed file or changed logic is checked again. ``HealthMonitor`` checks new and changed files soon
after the indexer records them and sweeps the rest slowly, one file at a time, while nobody is watching.
See docs/LIBRARY-HEALTH.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import threading
import time
from collections.abc import Awaitable, Callable, Collection, Iterator
from pathlib import Path
from typing import Any, Literal, NamedTuple

from app import jobs, legalhold
from app.security import display_client

log = logging.getLogger("clearstream.health")

VERSION = 1  # bump when the checks change, so every file is checked again
TAIL_SECONDS = 60.0
END_SECONDS = 10.0  # the end read: 4K remuxes carry ~75 MB per 10 s, so this stays short
WINDOW_SECONDS = 4.0  # one search probe reads this much of the file
CREDITS_FRACTION = 0.05
COARSE_POINTS = 8
SAMPLE_POINTS = (0.1, 0.5, 0.9)
SAMPLE_SECONDS = 2.0
PROBE_TIMEOUT = 30.0  # generous: a cold read of a 4K file on the busy library disk took over 20 s
SAMPLE_TIMEOUT = 45.0
# Large remuxes read slower cold: limits grow with size (up to 4x at 20 GB) so a 4K file gets a verdict.
TIMEOUT_GB_PER_STEP = 5
MIN_KBPS = {"video": 50, "audio": 8}  # below this average bitrate a file is almost certainly incomplete
BAD_DECODE_ERRORS = 10
IMAGE_CODECS = {"mjpeg", "png", "bmp", "gif", "webp"}  # cover art stored as a video stream

STARTUP_DELAY = 120.0
SWEEP_INTERVAL = 3600.0
PAUSE_SECONDS = 5.0  # between files
BUSY_WAIT = 60.0
WATCHING_SECONDS = 60.0  # the player saves progress every 15 s
SETTLE_SECONDS = 300.0  # a file written this recently may still be changing
RETRY_DOWNLOADING = 300.0
RETRY_FAILED = 6 * 3600.0
RECHECK_AGAIN = 180.0  # day 41 (subtitle_recheck): the next sweep while version-3 checks are left
# Not downloaded yet (day 31, the merge desk's caretaker fix): qBittorrent creates every file of a download at its full
# size and writes pieces as they come, so a file of a season pack nobody asked for (Get & play fetches one episode), or
# of a download that stopped, is sparse: gigabytes long with little or nothing on disk. Production had 18 (Kinfall:
# 20 GB, 242 MB written). Library health's verdict on one is right about the data (nothing to play) but it isn't a
# damaged copy: never "fetch another" or "set it aside". A finished video file has at least its size in blocks (video
# doesn't compress, so even a compressing filesystem keeps it well above 90%); under 90% it can't be whole. Small files
# (under NOT_DOWNLOADED_MIN) are left out: their block rounding says nothing.
NOT_DOWNLOADED_SHARE = 0.9
NOT_DOWNLOADED_MIN = 8 * 1024 * 1024
PROBLEMS_MAX = 500


class CheckFailed(RuntimeError):
    """The check could not run (tool missing, file gone, timeout): no verdict about the file."""


class Settling(LookupError):
    """#951 review: the file changed after the last scan and was written less than ``SETTLE_SECONDS`` ago (maybe
    still being written): the background pass checks it later, ``RETRY_DOWNLOADING``."""


def clock(seconds: float) -> str:
    """8:14, or 1:02:03 from an hour on."""
    total = max(0, round(seconds))
    hours, rest = divmod(total, 3600)
    return f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"{rest // 60}:{rest % 60:02d}"


@functools.cache
def _low_priority() -> tuple[str, ...]:
    prefix: list[str] = []
    if nice := shutil.which("nice"):
        prefix += [nice, "-n", "19"]
    if ionice := shutil.which("ionice"):
        prefix += [ionice, "-c", "2", "-n", "7"]  # lowest best-effort; the idle class can starve a check forever
    return tuple(prefix)



def _io_failure(stderr: str | None) -> bool:
    from app.transcode import IO_FAILURES  # at call time, as this module's other transcode reads

    return any(word.decode() in (stderr or "") for word in IO_FAILURES)

def _run(args: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    exe = shutil.which(args[0])
    if exe is None:
        raise CheckFailed(f"{args[0]} is not installed")
    try:
        return subprocess.run([*_low_priority(), exe, *args[1:]], capture_output=True, text=True,  # noqa: S603
                              timeout=timeout, check=False, errors="replace")
    except subprocess.TimeoutExpired as exc:
        raise CheckFailed(f"{args[0]} timed out") from exc
    except OSError as exc:
        raise CheckFailed(str(exc)) from exc


def _timeout(path: Path, base: float) -> float:
    try:
        size_gb = path.stat().st_size / 1024**3
    except OSError:
        return base
    return base * max(1.0, min(4.0, size_gb / TIMEOUT_GB_PER_STEP))


def _number(value: object) -> float | None:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _packets(path: Path, start: float, length: float) -> dict[int, float]:
    """Latest packet end per stream index, reading only packet headers from ``start`` to ``start + length``.
    The read begins where the seek lands (a keyframe or cluster before ``start``), so the end is given as an
    absolute time: ffprobe's ``%+length`` would count from the landing point."""
    run = _run(["ffprobe", "-v", "error", "-protocol_whitelist", "file",
                "-read_intervals", f"{max(0.0, start):.3f}%{start + length:.3f}",
                "-show_entries", "packet=stream_index,pts_time,dts_time,duration_time", "-of", "csv=p=0",
                "--", str(path)], _timeout(path, PROBE_TIMEOUT))
    latest: dict[int, float] = {}
    for line in run.stdout.splitlines():
        parts = line.split(",")
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        at = _number(parts[1]) if parts[1] not in ("", "N/A") else _number(parts[2])
        if at is None:
            continue
        end = at + ((_number(parts[3]) or 0.0) if len(parts) > 3 else 0.0)
        index = int(parts[0])
        latest[index] = max(latest.get(index, end), end)
    return latest


def _last_packet(path: Path, index: int, origin: float, before: float, points: list[float],
                 coarse: dict[float, dict[int, float]]) -> float:
    """Where stream ``index`` ends (seconds from the start), given it has no packets from ``before`` on.
    ``points`` (all earlier than ``before``) are probed first; ``coarse`` caches probes across streams."""
    window = min(WINDOW_SECONDS, max(0.5, before / 4))

    def present(at: float) -> bool:
        if at not in coarse:
            coarse[at] = _packets(path, origin + at, window)
        return coarse[at].get(index, -math.inf) >= origin + at

    found = [p for p in points if present(p)]
    if not found:
        return 0.0
    lo = found[-1]
    hi = next((p for p in points if p > lo), before)
    while hi - lo > window:
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if present(mid) else (lo, mid)
    ends = _packets(path, origin + lo, hi - lo + window)
    return max(lo, ends.get(index, origin + lo) - origin)


# Day 45 (docs/PICTURE.md "Dolby Vision without HDR10"): a picture that is Dolby Vision only (profile 5, no HDR10
# base layer) shows green and purple on every screen we serve, so it counts as no picture: Play refuses it and the
# caretaker replaces it (caretaker.LOST). VERSION stays: files checked before are judged again by "Check again" (or
# when they change); Play itself refuses them anyway (transcode.wrong_colours).
WRONG_COLOURS_WORDS = "The colours would look wrong: Dolby Vision only, with no HDR10 picture to show"


def _wrong_colours(stream: dict[str, Any]) -> bool:
    from app import transcode

    return transcode.raw_wrong_colours({"streams": [stream]})


def _issue(code: str, severity: str, message: str, at: float | None = None) -> dict[str, Any]:
    issue: dict[str, Any] = {"code": code, "severity": severity, "message": message}
    if at is not None:
        issue["at_seconds"] = round(at, 1)
    return issue


def _result(issues: list[dict[str, Any]], *, unreadable: bool = False, **extra: Any) -> dict[str, Any]:
    severities = {i["severity"] for i in issues}
    status = "unreadable" if unreadable else "bad" if "bad" in severities else "warning" if severities else "ok"
    return {"status": status, "issues": issues, "checked_at": time.time(), "version": VERSION, **extra}


def not_downloaded(path: Path) -> bool:
    """Is this file mostly never written (sparse: allocated under NOT_DOWNLOADED_SHARE of its size)? False when it
    can't be read, so the I/O rules decide (the caller must not treat "unknown" as whole where it acts)."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    return sparse(st)


def sparse(st: os.stat_result) -> bool:
    """The same allocation check when a library review already has the file's stat."""
    return (stat.S_ISREG(st.st_mode) and st.st_size >= NOT_DOWNLOADED_MIN
            and st.st_blocks * 512 < NOT_DOWNLOADED_SHARE * st.st_size)


NOT_DOWNLOADED_WORDS = "Not downloaded yet: most of this file was never fetched"


def _label(stream: dict[str, Any], position: int, count: int) -> str:
    if stream.get("codec_type") == "video":
        return "Video"
    if count == 1:
        return "Audio"
    tags = stream.get("tags") or {}
    name = str(tags.get("title") or tags.get("language") or "").strip()[:40]
    return f"Audio track {position + 1}" + (f" ({name})" if name and name != "und" else "")


def _size(size: int) -> str:
    return f"{size / 1024**3:.1f} GB" if size >= 1024**3 else f"{max(1, round(size / 1024**2))} MB"


def subtitle_facts(path: Path, streams: list[dict[str, Any]], media_root: Path | None = None) -> dict[str, Any]:
    """Day 28 (owner: "subtitles are not available on a number of films … that should be added to library health";
    docs/LIBRARY-HEALTH.md "Day 28: subtitles"): the languages this file has full subtitles in (embedded text tracks,
    files beside it, ones found for it), those it has only forced ones in, how many text tracks name no language, and
    how many picture tracks (PGS, VobSub) it has, which the players can't show. Reads the folder only; ``streams`` come
    from the check's own ffprobe or a stored plan."""
    from app import subfinder, subtitles

    text, pictures = subtitles._embedded_tracks(streams)
    found = [(t["language"], t["forced"]) for t in text]
    with contextlib.suppress(OSError):
        found += [subtitles._sidecar_language(side, path)[:2] for side in subtitles._sidecars(path, media_root)]
    found += [(side.stem, False) for side in subfinder.fetched(path)]  # found for it (app/subfinder.py)
    full = sorted({lang for lang, forced in found if lang and not forced})
    return {"languages": full, "forced": sorted({lang for lang, forced in found if lang and forced} - set(full)),
            "unknown": sum(1 for lang, _forced in found if not lang), "pictures": len(pictures)}


_PICTURE_ID = re.compile(r"i\d+")


def facts_from_tracks(tracks: list[dict[str, Any]]) -> dict[str, Any]:
    """Same shape as ``subtitle_facts``, derived directly from the player's track list (``subtitles.tracks``)
    so the title sheet and player never disagree on which subtitle languages exist."""
    playable = [t for t in tracks if not t.get("unavailable") and not t.get("action")]
    full = sorted({str(t["language"]) for t in playable if t.get("language") and not t.get("forced")})
    forced = sorted({str(t["language"]) for t in playable if t.get("language") and t.get("forced")} - set(full))
    unknown = sum(1 for t in playable if not t.get("language"))
    pictures = sum(1 for t in tracks if t.get("unavailable") and _PICTURE_ID.fullmatch(str(t.get("id", ""))))
    return {"languages": full, "forced": forced, "unknown": unknown, "pictures": pictures}


def update_subtitles(db: Any, media_id: int, facts: dict[str, Any],
                     stamp: tuple[str, int, float] | None = None) -> bool:
    """Persist reconciled live subtitle facts back to the current ``media_health`` row.
    Guarded by ``(rel_path, size, mtime)`` so a replaced file's newer row is never overwritten, and bounded by
    ``REPORT_WRITE_WAIT_MS`` so a busy DB never stalls or 500s a GET request."""
    try:
        with db.connect() as conn:
            conn.execute(f"PRAGMA busy_timeout={REPORT_WRITE_WAIT_MS}")
            if stamp is not None:
                cur = conn.execute(
                    "UPDATE media_health SET result = json_set(result, '$.subtitles', json(?)) "
                    "WHERE media_id = ? AND rel_path = ? AND size = ? AND mtime = ? "
                    "AND json_extract(result, '$.subtitles') IS NOT NULL",
                    (json.dumps(facts), media_id, stamp[0], stamp[1], stamp[2]))
            else:
                cur = conn.execute(
                    "UPDATE media_health SET result = json_set(result, '$.subtitles', json(?)) "
                    "WHERE media_id = ? AND json_extract(result, '$.subtitles') IS NOT NULL",
                    (json.dumps(facts), media_id))
            return cur.rowcount > 0
    except sqlite3.OperationalError:
        log.debug("subtitle health reconciliation skipped (db busy)", exc_info=True)
        return False


def check(path: Path, kind: str | None = None, media_root: Path | None = None) -> dict[str, Any]:
    """Check one file. ``kind`` is the library's "video"/"audio" (inferred from the streams when None).
    Raises CheckFailed when no verdict could be reached. Day 28: a video's result carries ``subtitles``
    (``subtitle_facts``; ``media_root`` as for the player's list). Day 31: a bad verdict on a file that was never
    downloaded (``not_downloaded``) says so (``not_downloaded: true``, its words first). Its status stays, so Play
    still goes straight to Get & play (``wont_start``); Library health's list leaves it out and the caretaker never
    acts on it. Only a bad verdict is marked: a filesystem that reports no blocks can't make a whole file "missing"."""
    result = _check(path, kind, media_root)
    if result["status"] in ("unreadable", "bad") and not_downloaded(path):
        result = {**result, "not_downloaded": True,
                  "issues": [_issue("not_downloaded", "bad", NOT_DOWNLOADED_WORDS), *result["issues"]]}
    return result


def _check(path: Path, kind: str | None, media_root: Path | None) -> dict[str, Any]:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise CheckFailed("file is missing") from exc
    if size == 0:
        return _result([_issue("empty", "bad", "The file is empty (0 bytes)")], unreadable=True)
    run = _run(["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-print_format", "json",
                "-show_format", "-show_streams",
                "--", str(path)], _timeout(path, PROBE_TIMEOUT))
    try:
        raw = json.loads(run.stdout or "{}")
    except ValueError:
        raw = {}
    fmt, streams = raw.get("format") or {}, raw.get("streams") or []
    if run.returncode < 0 or (run.returncode != 0 and _io_failure(run.stderr)):
        # The disk or share failed ffprobe (killed, an I/O error), not the data: no verdict (the merge desk's review of
        # the Play P0: since then an "unreadable" verdict sends every account's Play to Get & play).
        raise CheckFailed("the disk didn't answer")
    if run.returncode != 0 or not fmt or not streams:
        return _result([_issue("unreadable", "bad", "The file cannot be opened as video or audio. "
                               "It is damaged, incomplete, or not a media file")], unreadable=True)

    videos = [s for s in streams if s.get("codec_type") == "video" and s.get("codec_name") not in IMAGE_CODECS
              and not (s.get("disposition") or {}).get("attached_pic")]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    kind = kind or ("video" if videos else "audio")
    origin = _number(fmt.get("start_time")) or 0.0
    duration = _number(fmt.get("duration")) or 0.0
    if duration <= 0:  # some containers only give stream durations
        duration = max([_number(s.get("duration")) or 0.0 for s in videos + audios], default=0.0)
    issues: list[dict[str, Any]] = []
    if kind == "video" and not videos:
        issues.append(_issue("no_video", "bad", "There is no picture in this video file"))
    elif kind == "video" and _wrong_colours(videos[0]):
        issues.append(_issue("wrong_colours", "bad", WRONG_COLOURS_WORDS))
    if not audios and (kind == "audio" or not videos):
        issues.append(_issue("no_audio", "bad", "There is no sound in this file"))
    elif not audios:
        issues.append(_issue("no_audio", "warning", "This video has no sound track"))
    if duration <= 0:
        issues.append(_issue("no_duration", "bad", "The file does not say how long it is; it is probably incomplete"))
        return _result(issues, duration=None, size=size)

    total = clock(duration)
    kbps = size * 8 / duration / 1000
    if kbps < MIN_KBPS["video" if videos else "audio"]:
        issues.append(_issue("too_small", "bad", f"The file is only {_size(size)} for {total}; "
                             "it is probably incomplete"))

    expected = (videos if kind == "video" else []) + audios
    main_audio = next((s for s in audios if (s.get("disposition") or {}).get("default")), audios[0] if audios else None)

    def name(stream: dict[str, Any]) -> str:
        return _label(stream, audios.index(stream) if stream in audios else 0, len(audios))

    def severity(stream: dict[str, Any], broken: set[int]) -> str:
        # Another language or a commentary track is a warning while the main audio is fine.
        secondary = main_audio is not None and stream in audios and stream is not main_audio
        return "warning" if secondary and int(main_audio["index"]) not in broken else "bad"  # type: ignore[index]

    tail = min(TAIL_SECONDS, duration / 4)
    before = duration - min(END_SECONDS, tail)
    ends = _packets(path, origin + before, duration - before + WINDOW_SECONDS)
    missing = [s for s in expected if ends.get(int(s["index"]), -math.inf) < origin + before]
    stops: dict[int, float] = {}
    if missing:
        coarse: dict[float, dict[int, float]] = {}
        points = sorted(({before * i / COARSE_POINTS for i in range(COARSE_POINTS)} | {duration - tail}) - {before})
        stops = {int(s["index"]): _last_packet(path, int(s["index"]), origin, before, points, coarse) for s in missing}
        early = {i: at for i, at in stops.items() if at < duration - tail}  # the last minute may be silent
        missing = [s for s in missing if int(s["index"]) in early]
        if missing and len(missing) == len(expected):
            at = max(early.values())
            issues.append(_issue("truncated", "bad", f"The file stops at {clock(at)} of {total}; "
                                 "the rest is missing", at))
        else:
            for s in missing:
                at = early[int(s["index"])]
                code = "audio_ends" if s in audios else "video_ends"
                message = f"{name(s)} stops at {clock(at)} of {total}"
                if at >= duration * (1 - CREDITS_FRACTION):
                    issues.append(_issue(code, "warning", f"{message}, near the end (the credits may be silent)"
                                         if s in audios else f"{message}, near the end", at))
                else:
                    issues.append(_issue(code, severity(s, set(early)), message, at))

    errors: list[float] = []
    count = 0
    gaps: dict[int, list[float]] = {}
    for fraction in SAMPLE_POINTS:
        at = min(duration * fraction, max(0.0, duration - SAMPLE_SECONDS))
        # Decode only the streams that have packets here: FFmpeg would otherwise read on to the end of
        # the file looking for one that stopped. An expected stream with nothing here is a gap.
        here = _packets(path, origin + at, SAMPLE_SECONDS)
        present = [s for s in expected if here.get(int(s["index"]), -math.inf) >= origin + at]
        for s in expected:
            if s not in present and stops.get(int(s["index"]), math.inf) > at:
                gaps.setdefault(int(s["index"]), []).append(at)
        maps = [arg for s in present if s in audios or s is videos[0] for arg in ("-map", f"0:{s['index']}")]
        if not maps:
            continue
        sample = _run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-ss", f"{at:.3f}",
                       "-t", f"{SAMPLE_SECONDS}", "-protocol_whitelist", "file", "-i", str(path), *maps,
                       "-f", "null", "-"],
                      _timeout(path, SAMPLE_TIMEOUT))
        # The null muxer's own timestamp complaints after a seek are not decoder errors.
        lines = [line for line in sample.stderr.splitlines() if line.strip() and not line.startswith("[null @")]
        if lines or sample.returncode != 0:
            count += max(1, len(lines))
            errors.append(at)
    for s in expected:
        if absent := gaps.get(int(s["index"])):
            code = "audio_gap" if s in audios else "video_gap"
            issues.append(_issue(code, severity(s, set(stops) | set(gaps)), f"{name(s)} is missing around "
                                 f"{', '.join(clock(p) for p in absent)} of {total}", absent[0]))
    if errors:
        where = ", ".join(clock(at) for at in errors)
        plural = "s" if count != 1 else ""
        bad = count >= BAD_DECODE_ERRORS or len(errors) == len(SAMPLE_POINTS)
        issues.append(_issue("decode_errors", "bad" if bad else "warning", f"{count} decoding error{plural} in "
                             f"short samples at {where}; the picture or sound may glitch there", errors[0]))
    extra = {"subtitles": subtitle_facts(path, streams, media_root)} if kind == "video" else {}
    return _result(issues, duration=round(duration, 3), size=size, **extra)


# ----- persistence


def stored_with_stamp(db: Any, media_id: int,
                      viewer: str | None = None) -> tuple[dict[str, Any], tuple[str, int, float] | None]:
    """Like ``stored``, also returning ``(rel_path, size, mtime)`` when a current ``media_health`` row exists."""
    with db.connect() as conn:
        row = conn.execute(
            "SELECT h.*, m.rel_path AS m_rel, m.size AS m_size, m.mtime AS m_mtime FROM media m "
            "LEFT JOIN media_health h ON h.media_id = m.id WHERE m.id = ?", (media_id,)).fetchone()
        spots = _played_spots(conn, media_id, viewer).get(media_id, []) if row is not None else []
    if row is None:
        raise LookupError(media_id)
    if row["result"] is None:
        return with_played({"status": "unchecked"}, spots), None
    if (row["rel_path"], row["size"], row["mtime"]) != (row["m_rel"], row["m_size"], row["m_mtime"]):
        return with_played({"status": "unchecked", "changed": True}, spots), None
    result: dict[str, Any] = json.loads(row["result"])
    result["stale"] = row["version"] != VERSION
    return with_played(result, spots), (str(row["rel_path"]), int(row["size"]), float(row["mtime"]))


def stored(db: Any, media_id: int, viewer: str | None = None) -> dict[str, Any]:
    """The last result for a media row, ``{"status": "unchecked"}`` when there is none or the file has
    changed since; ``stale`` marks a result from an older ``VERSION``. Spots a player couldn't play through
    (``report_played``) are added as a ``played_damage`` warning, an unchecked file's too: those ``viewer`` may see
    (``_played_spots``; None: all, the administrator)."""
    result, _stamp = stored_with_stamp(db, media_id, viewer)
    return result


def store(db: Any, media_id: int, rel_path: str, size: int, mtime: float, result: dict[str, Any]) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO media_health(media_id, rel_path, size, mtime, version, status, result, checked_at) "
            "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(media_id) DO UPDATE SET rel_path=excluded.rel_path, "
            "size=excluded.size, mtime=excluded.mtime, version=excluded.version, status=excluded.status, "
            "result=excluded.result, checked_at=excluded.checked_at",
            (media_id, rel_path, size, mtime, result["version"], result["status"], json.dumps(result),
             result["checked_at"]))


def restamp(db: Any, media_id: int, old: tuple[str, int, float], new: tuple[str, int, float]) -> bool:
    """Move a current result from the index's old ``(rel_path, size, mtime)`` to ``new``: the file the check read
    (bugfinder #134). False when the stored row is no longer ``old`` or is from an older VERSION."""
    with db.connect() as conn:
        return conn.execute(
            "UPDATE media_health SET rel_path=?, size=?, mtime=? "
            "WHERE media_id=? AND rel_path=? AND size=? AND mtime=? AND version=?",
            (*new, media_id, *old, VERSION)).rowcount == 1


_CURRENT = "h.media_id IS NOT NULL AND h.rel_path = m.rel_path AND h.size = m.size AND h.mtime = m.mtime"


def summary_rows(db: Any, viewer: str | None = None, hidden: Collection[str] = (), roots: Collection[Path] = (),
                 visible: Collection[int] | None = None) -> tuple[dict[str, int], list[dict[str, Any]], int]:
    """Counts by status (files never checked or changed since count as unchecked), the problem rows, each with
    its ``health`` result, and how many files have a current check. A file a player couldn't play through counts as
    a warning when its check found nothing worse, checked or not, as its row says (day 6, U5-6: an unchecked one
    stayed counted as unchecked, so the summary said "none damaged" with no warning above a warning row), and is
    listed whatever its check said. Counted over every file, not only the listed ones. Spots: those ``viewer`` may
    see (``_played_spots``; None: all). ``hidden`` (day 7, PT-16): library paths (root 0) of downloads the viewer
    can't reach (``routers/media.media_access``), left out of the rows and every count. ``visible`` (day 37 audit,
    docs/PARENTAL.md): when given, the only media ids listed or counted (a person with a ratings level)."""
    since, skip = time.time() - PLAYED_KEEP_SECONDS, json.dumps(sorted(hidden))
    reachable = "NOT (m.root_index = 0 AND m.rel_path IN (SELECT value FROM json_each(?)))"
    only: tuple[str, ...] = ()
    if visible is not None:
        reachable += " AND m.id IN (SELECT value FROM json_each(?))"
        only = (json.dumps(sorted(int(i) for i in visible)),)
    with db.connect() as conn:
        counts, checked = {}, 0
        for r in conn.execute(
                f"SELECT CASE WHEN (NOT ({_CURRENT}) OR h.status = 'ok') AND EXISTS "  # noqa: S608
                f"(SELECT 1 FROM media_damage d WHERE {_PLAYED_CURRENT} AND {_PLAYED_VISIBLE}) THEN 'warning' "
                f"WHEN {_CURRENT} THEN h.status ELSE 'unchecked' END AS status, COUNT(*) AS n, "
                f"SUM(CASE WHEN {_CURRENT} THEN 1 ELSE 0 END) AS checked "
                f"FROM media m LEFT JOIN media_health h ON h.media_id = m.id WHERE {reachable} GROUP BY 1",
                (since, viewer, viewer, skip, *only)):
            counts[r["status"]], checked = r["n"], checked + int(r["checked"] or 0)
        spots = _played_spots(conn, viewer=viewer)
        problems = conn.execute(
            f"SELECT m.*, CASE WHEN {_CURRENT} THEN h.status END AS health_status, "  # noqa: S608
            f"CASE WHEN {_CURRENT} THEN h.result END AS health_result FROM media m "
            f"LEFT JOIN media_health h ON h.media_id = m.id WHERE (({_CURRENT} AND h.status != 'ok') "
            f"OR EXISTS (SELECT 1 FROM media_damage d WHERE {_PLAYED_CURRENT} AND {_PLAYED_VISIBLE})) AND {reachable} "
            "ORDER BY CASE health_status WHEN 'unreadable' THEN 0 WHEN 'bad' THEN 1 ELSE 2 END, m.title LIMIT ?",
            (since, viewer, viewer, skip, *only, PROBLEMS_MAX)).fetchall()
    rows, roots, away = [], list(roots), 0
    for row in problems:
        result = json.loads(row["health_result"]) if row["health_result"] else {"status": "unchecked"}
        # Day 31: a file never downloaded isn't a file to look at (its own flag, or, for a verdict stored before the
        # flag existed, the file on disk now). It counts as "not_downloaded", not as unreadable or bad.
        if row["health_status"] in ("unreadable", "bad") and (result.get("not_downloaded") or (
                int(row["root_index"]) < len(roots)
                and not_downloaded(Path(roots[int(row["root_index"])]) / str(row["rel_path"])))):
            counts[row["health_status"]] = max(0, counts.get(row["health_status"], 0) - 1)
            away += 1
            continue
        rows.append({**dict(row), "health": with_played(result, spots.get(row["id"], []))})
    out = {s: counts.get(s, 0) for s in ("ok", "warning", "bad", "unreadable", "unchecked")}
    return out | {"not_downloaded": away}, rows, checked


# ----- what players saw (docs/LIBRARY-HEALTH.md "Day 4: spots a player couldn't play through")
# The checks sample a film at three points; a viewer's player sees all of it. When the player's repair of a damaged
# spot failed, or it skipped past one (docs/IOS-PLAYBACK.md "Day 4"), it reports where (the diagnostic's
# ``damaged_at``), and the title page and the health list say "This copy may glitch around 47:09" before anyone
# presses Play again. Kept with the file's path, size and mtime, so a replaced file starts clean.

PLAYED_MERGE_SECONDS = 30  # reports this close are one spot (where a player stopped can be a buffer early)
PLAYED_SPOTS_MAX = 5  # per file: bounds what one account can add, and five spots already say "replace it"
PLAYED_START_SECONDS = 2  # a "couldn't start" report steers Play only this close to the start (wont_start)
PLAYED_KEEP_SECONDS = 90 * 86400  # a spot nobody reports again is forgotten
# A report of the file as it is now, recent enough (its one parameter: the oldest report time kept).
_PLAYED_CURRENT = ("d.media_id = m.id AND d.rel_path = m.rel_path AND d.size = m.size AND d.mtime = m.mtime "
                   "AND d.reported_at >= ?")
# Day-4 review: one account's player (a bad network, a device the frozen-picture rule misreads, or on purpose) could
# warn everyone off a healthy film. A spot is shown to everyone once two accounts reported it, or the administrator
# did (``confirmed``); before that only to the accounts that reported it and to the administrator. Its two
# parameters: the viewer's username twice (NULL: the administrator, who sees all).
_PLAYED_VISIBLE = ("(? IS NULL OR d.confirmed = 1 OR EXISTS (SELECT 1 FROM json_each(d.reporters) r "
                   "WHERE r.value = ?))")
PLAYED_REPORTERS_MAX = 8  # usernames kept per spot (two already confirm it)
# Day 5: one account's unconfirmed spots are capped, so it cannot fill a file's PLAYED_SPOTS_MAX (which would refuse
# everyone else's new spots there) or mark much of the library. Past a cap its new spot is not kept; past the total
# cap its report on another account's spot counts as a report but does not confirm it. The administrator is exempt.
PLAYED_ACCOUNT_FILE_MAX = 3  # unconfirmed spots one account holds in one file
PLAYED_ACCOUNT_MAX = 20  # unconfirmed spots one account reported across the library in PLAYED_ACCOUNT_WINDOW
PLAYED_ACCOUNT_WINDOW = 30 * 86400


def _unconfirmed_of(conn: Any, username: str, since: float, media_id: int | None = None) -> int:
    """How many current, unconfirmed spots ``username`` reported since ``since`` (in one file, or anywhere)."""
    return int(conn.execute(
        f"SELECT COUNT(*) FROM media_damage d JOIN media m ON {_PLAYED_CURRENT} "  # noqa: S608
        "WHERE d.confirmed = 0 AND (? IS NULL OR d.media_id = ?) "
        "AND EXISTS (SELECT 1 FROM json_each(d.reporters) r WHERE r.value = ?)",
        (since, media_id, media_id, username)).fetchone()[0])


def report_played(db: Any, media_id: int, at: float, username: str = "", admin: bool = False, *,
                  sound: bool = False, start: bool = False, server: bool = False) -> bool:
    """Record that ``username``'s player couldn't play through ``at`` seconds of this file (``admin``: the
    administrator's, which confirms the spot at once). A report within PLAYED_MERGE_SECONDS of a known spot counts
    towards it (the earlier time is kept). False when the spot is not kept: the file already has PLAYED_SPOTS_MAX
    spots, or the account is past its own caps (PLAYED_ACCOUNT_FILE_MAX, PLAYED_ACCOUNT_MAX). Raises LookupError for
    an unknown media id. ``sound`` (day 7): the player lost the sound there (the diagnostic's ``trigger: "sound"``);
    a spot stays the sound's only while every report of it says so (one about the picture makes it a glitch).
    ``server`` (day 32): the "couldn't start" came from the server's own check (playback-info's press on a finished,
    unreadable file), not a player's word: the caretaker's fix pass trusts one account's report only then."""
    spot, now = max(0, round(at)), time.time()
    with db.connect() as conn:
        media = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id = ?", (media_id,)).fetchone()
        if media is None:
            raise LookupError(media_id)
        identity = (media["rel_path"], media["size"], media["mtime"])
        conn.execute("DELETE FROM media_damage WHERE media_id = ? AND (rel_path != ? OR size != ? OR mtime != ? "
                     "OR reported_at < ?)", (media_id, *identity, now - PLAYED_KEEP_SECONDS))
        known = [int(r[0]) for r in conn.execute("SELECT at_seconds FROM media_damage WHERE media_id = ?",
                                                 (media_id,))]
        capped = bool(username) and not admin  # whose reports the per-account caps apply to
        flooding = capped and _unconfirmed_of(conn, username, now - PLAYED_ACCOUNT_WINDOW) >= PLAYED_ACCOUNT_MAX
        near = min(known, key=lambda s: abs(s - spot), default=None)
        if near is not None and abs(near - spot) <= PLAYED_MERGE_SECONDS:
            was = conn.execute("SELECT reporters, confirmed, sound, start, server_start FROM media_damage "
                               "WHERE media_id = ? AND at_seconds = ?", (media_id, near)).fetchone()
            reporters = sorted({*_reporters(was["reporters"]), *([username] if username else [])})
            confirmed = bool(was["confirmed"]) or admin or (len(reporters) >= 2 and not flooding)
            conn.execute("UPDATE media_damage SET at_seconds = ?, reports = reports + 1, reported_at = ?, "
                         "reporters = ?, confirmed = ?, sound = ?, start = ?, server_start = ? WHERE media_id = ? "
                         "AND at_seconds = ?",
                         (min(near, spot), now, json.dumps(reporters[:PLAYED_REPORTERS_MAX]), int(confirmed),
                          int(bool(was["sound"]) and sound), int(bool(was["start"]) or start),
                          int(bool(was["server_start"]) or server), media_id, near))
            return True
        if len(known) >= PLAYED_SPOTS_MAX:
            return False
        if capped and (flooding or _unconfirmed_of(conn, username, now - PLAYED_KEEP_SECONDS, media_id)
                       >= PLAYED_ACCOUNT_FILE_MAX):
            return False  # not kept: nobody, not even the reporter, is warned on this account's word past its caps
        conn.execute("INSERT INTO media_damage(media_id, at_seconds, rel_path, size, mtime, reported_at, reporters, "
                     "confirmed, sound, start, server_start) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                     (media_id, spot, *identity, now, json.dumps([username] if username else []), int(admin),
                      int(sound), int(start), int(server)))
    return True


def _reporters(raw: object) -> list[str]:
    try:
        names = json.loads(str(raw or "[]"))
    except ValueError:
        return []
    return [str(n) for n in names] if isinstance(names, list) else []


def clear_played(db: Any, media_id: int, at: int | None = None) -> int:
    """Forget the spots players reported for this file, or only the one at ``at`` seconds (the administrator's
    action, day-4 review; one spot: day 5); how many."""
    with db.connect() as conn:
        return int(conn.execute("DELETE FROM media_damage WHERE media_id = ? AND (? IS NULL OR at_seconds = ?)",
                                (media_id, at, at)).rowcount)


def confirm_played(db: Any, media_id: int, at: int) -> bool:
    """The administrator confirms a spot, so everyone is warned (day 5). False when the file has no current spot
    there (it changed, or the spot was forgotten)."""
    with db.connect() as conn:
        return bool(conn.execute(
            "UPDATE media_damage AS d SET confirmed = 1 WHERE d.media_id = ? AND d.at_seconds = ? AND EXISTS "  # noqa: S608
            f"(SELECT 1 FROM media m WHERE {_PLAYED_CURRENT})",
            (media_id, at, time.time() - PLAYED_KEEP_SECONDS)).rowcount)


def played_details(db: Any, media_ids: list[int]) -> dict[int, list[dict[str, Any]]]:
    """For the administrator's list (day 5): each current spot of these files, earliest first, with how many accounts
    reported it (not who), how many reports, whether everyone is shown it, and the latest report's time."""
    if not media_ids:
        return {}
    out: dict[int, list[dict[str, Any]]] = {}
    with db.connect() as conn:
        rows = conn.execute(
            f"SELECT d.* FROM media_damage d JOIN media m ON {_PLAYED_CURRENT} "  # noqa: S608
            f"WHERE d.media_id IN ({','.join('?' * len(media_ids))}) ORDER BY d.media_id, d.at_seconds",
            (time.time() - PLAYED_KEEP_SECONDS, *media_ids)).fetchall()
    for row in rows:
        out.setdefault(int(row["media_id"]), []).append({
            "at_seconds": int(row["at_seconds"]), "reporters": len(_reporters(row["reporters"])),
            "reports": int(row["reports"]), "confirmed": bool(row["confirmed"]), "reported_at": row["reported_at"],
            "sound": bool(row["sound"])})
    return out


def _played_spots(conn: Any, media_id: int | None = None,
                  viewer: str | None = None) -> dict[int, list[tuple[int, bool]]]:
    """Current spots by media id, earliest first, as (seconds, the sound's only): the file unchanged since the
    report, reported recently enough, and shown to ``viewer`` (``_PLAYED_VISIBLE``; None: every spot)."""
    rows = conn.execute(
        f"SELECT d.media_id, d.at_seconds, d.sound FROM media_damage d JOIN media m ON {_PLAYED_CURRENT} "  # noqa: S608
        f"WHERE (? IS NULL OR d.media_id = ?) AND {_PLAYED_VISIBLE} ORDER BY d.media_id, d.at_seconds",
        (time.time() - PLAYED_KEEP_SECONDS, media_id, media_id, viewer, viewer)).fetchall()
    spots: dict[int, list[tuple[int, bool]]] = {}
    for row in rows:
        spots.setdefault(int(row[0]), []).append((int(row[1]), bool(row[2])))
    return spots


def with_played(result: dict[str, Any], spots: list[tuple[int, bool]] | list[int]) -> dict[str, Any]:
    """``result`` with a ``played_damage`` warning for these spots: an ok or unchecked file becomes a warning (with
    ``unchecked: true`` when no check has run), a worse verdict stays. The title page shows the message. Day 7: spots
    only the sound was reported at (``(seconds, True)``) are a ``played_sound`` warning of their own ("The sound may
    drop out around 0:59"), so the title page doesn't promise a glitch in the picture."""
    if not spots:
        return result
    marked = [spot if isinstance(spot, tuple) else (int(spot), False) for spot in spots]
    issues = []
    for code, chosen in (("played_damage", [at for at, sound in marked if not sound]),
                         ("played_sound", [at for at, sound in marked if sound])):
        if not chosen:
            continue
        where, them = ", ".join(clock(at) for at in chosen), "it" if len(chosen) == 1 else "them"
        # Day 31: a spot at 0:00 alone is a copy that wouldn't start (playback-info's unreadable press), not a glitch
        words = (f"The sound may drop out around {where} (a player lost the sound there)" if code == "played_sound"
                 else "A player couldn’t start this copy" if chosen == [0]
                 else f"This copy may glitch around {where} (a player couldn’t play through {them})")
        issues.append(_issue(code, "warning", words, chosen[0]))
    status = result["status"]
    return {**result, "status": "warning" if status in ("ok", "unchecked") else status,
            "issues": [*result.get("issues", []), *issues], **({"unchecked": True} if status == "unchecked" else {})}


# ----- copies that can't start (docs/PLAY-NOW.md "Day 31: a copy that can't play")
# P0, day 31. Play on a copy the server already knows can't start goes straight to Get & play for that episode or
# film: no player opens on it, nothing waits for its failure.

START_SECONDS = 30  # damage this close to the start: the copy can't start (a spot within PLAYED_MERGE_SECONDS of 0)
WONT_START = ("empty", "unreadable", "no_video", "not_downloaded", "wrong_colours")  # nothing to play (right)


# Day 42 follow-up (docs/STREAMING.md "Day 42: Play from the Library card"): the narrower rule playback-info refuses by.
# Only Library health's own scan of the file as it is now, and only nothing to play: unreadable, empty, no picture, or
# stopping within SCAN_START_SECONDS (beta's never-fetched episode: truncated at 0.6 s). Never a player's report (one
# account's unconfirmed "couldn't start" is kept 90 days) and never a generic bad spot further in (wont_start's 30 s).
SCAN_START_SECONDS = 2.0
SCAN_CANT_START = ("empty", "unreadable", "no_video", "wrong_colours")  # day 45: never shown with wrong colours
# playback-info's row lookup joins this (no extra connection): the current scan's verdict, only when it is bad
SCAN_JOIN = (f"LEFT JOIN media_health h ON h.media_id = m.id AND {_CURRENT} AND h.status IN ('unreadable', 'bad')")


def scan_cant_start(status: str | None, result: str | None) -> bool:
    """Whether a current scan verdict (``SCAN_JOIN``'s status and result) says the file has nothing to start."""
    if status == "unreadable":
        return True
    if status != "bad":
        return False
    try:
        issues = json.loads(result or "{}").get("issues") or []
    except (ValueError, AttributeError):
        return False
    return any(i.get("severity") == "bad" and (i.get("code") in SCAN_CANT_START or (
        i.get("code") == "truncated" and isinstance(i.get("at_seconds"), int | float)
        and i["at_seconds"] <= SCAN_START_SECONDS)) for i in issues if isinstance(i, dict))


# Day 47 follow-up, the lead's Play rule (docs/PLAY-NOW.md "Day 47: Play decides from the disk"). Few allocated blocks
# (``not_downloaded``) is only a suspicion: a network share, FUSE/mergerfs or a compressing or deduplicating disk can
# report few or 0 blocks for a whole file. A copy counts as never finished only with a second proof, a real read of
# this same file (Library health's current verdict) that failed: unreadable or bad.
READ_FAILED = ("unreadable", "bad")
DIDNT_FINISH_WORDS = "This copy didn’t finish downloading."
# The safety net: a recheck that would mark more than this many files and this share of the library at once marks none
RECHECK_CAP_FILES = 20
RECHECK_CAP_SHARE = 0.05


def didnt_finish(db: Any, media_id: int, path: Path) -> bool:
    """Is this file mostly unwritten on disk now (a stat) and did Library health's current read of it fail (one indexed
    read, only when the blocks are few)? Blocking. Either proof missing, or no answer: False (it plays)."""
    if not not_downloaded(path):
        return False
    try:
        with db.connect() as conn:
            hit = conn.execute(
                f"SELECT 1 FROM media m JOIN media_health h ON h.media_id = m.id "  # noqa: S608
                f"WHERE m.id = ? AND {_CURRENT} AND h.status IN ('unreadable', 'bad')", (int(media_id),)).fetchone()
    except sqlite3.Error:
        return False
    return hit is not None


_NET_SAID = [-1e9]  # unfinished(): when the safety net last logged
# Round 2 of #1053: the failed read must itself show content missing or unreadable. ``too_small`` alone (a size low for
# the length) is a complete low-bitrate film too, and one on a share reporting few blocks would be hidden by it.
MISSING_CODES = ("empty", "unreadable", "no_duration", "truncated", "decode_errors", "audio_gap", "video_gap",
                 "audio_ends", "video_ends")
_UNFINISHED_SQL = (
    "h.status IN ('unreadable', 'bad') AND json_extract(h.result, '$.not_downloaded') = 1 "  # noqa: S608 - constants
    "AND (h.status = 'unreadable' "
    "OR EXISTS (SELECT 1 FROM json_each(h.result, '$.issues') j WHERE json_extract(j.value, '$.severity') = 'bad' "
    f"AND json_extract(j.value, '$.code') IN ({', '.join(repr(c) for c in MISSING_CODES)})))")


def unfinished(conn: Any, media_ids: Collection[int] | None = None) -> set[int]:
    """Day 47 PR B (docs/PLAY-NOW.md "Day 47: an unfinished copy isn't yours yet"): which of these files (all, without
    ``media_ids``) never finished downloading, so the Library, the title page and every "already have it" check stop
    counting them as owned. Both proofs come from Library health's current verdict: its read failed (unreadable or
    bad) and that same check found the file mostly unwritten (the day-31 ``not_downloaded`` mark). One indexed read,
    never a stat. The safety net: more than RECHECK_CAP_FILES such files that are also over RECHECK_CAP_SHARE of the
    library's videos is a disk reporting few blocks for everything, so none count (logged). ``conn``: the caller's."""
    ids = None if media_ids is None else sorted({int(i) for i in media_ids})
    if ids == []:
        return set()
    marked = (f"FROM media m JOIN media_health h ON h.media_id = m.id WHERE {_CURRENT} AND m.kind = 'video' "
              f"AND {_UNFINISHED_SQL}")
    try:
        if ids is None:
            got = {int(r[0]) for r in conn.execute(f"SELECT m.id {marked}")}
        else:
            got = set()
            for at in range(0, len(ids), 900):  # SQLite's bound-variable limit
                part = ids[at:at + 900]
                got |= {int(r[0]) for r in conn.execute(
                    f"SELECT m.id {marked} AND m.id IN ({','.join('?' * len(part))})", part)}
        if not got:
            return got
        total = len(got) if ids is None else int(conn.execute(f"SELECT COUNT(*) {marked}").fetchone()[0])
        if total > RECHECK_CAP_FILES:
            videos = int(conn.execute("SELECT COUNT(*) FROM media WHERE kind = 'video'").fetchone()[0])
            if total > RECHECK_CAP_SHARE * videos:
                if time.monotonic() - _NET_SAID[0] > 600:  # once in 10 minutes, not on every page
                    _NET_SAID[0] = time.monotonic()
                    log.warning("unfinished copies not hidden", extra={"files": total, "videos": videos})
                return set()
    except sqlite3.Error:
        return set()  # no answer: it counts as owned, as before
    return got


def unflagged(result: str | None) -> bool:
    """A failed verdict stored without the day-31 ``not_downloaded`` mark (checked before it existed or while whole)."""
    try:
        return not json.loads(result or "{}").get("not_downloaded")
    except (ValueError, AttributeError):
        return True


def recheck_unflagged(state: Any) -> int:
    """Once per start: failed verdicts with no ``not_downloaded`` mark whose file is mostly unwritten now are checked
    again (their ``version`` set back, so ``candidates`` takes them), and that check marks them, so ``wont_start`` and
    the title sheet pass them over. A stat per failed video verdict, in the background, never on a page load. The
    safety net: more than RECHECK_CAP_FILES files that are also over RECHECK_CAP_SHARE of the library's videos mark
    nothing and log one line (a disk that reports few blocks for everything). Blocking. Returns how many it set back."""
    with state.db.connect() as conn:
        rows = conn.execute(
            f"SELECT m.id, m.root_index, m.rel_path, h.result FROM media m "  # noqa: S608
            f"JOIN media_health h ON h.media_id = m.id WHERE {_CURRENT} AND m.kind = 'video' "
            "AND h.status IN ('unreadable', 'bad') AND h.version = ?", (VERSION,)).fetchall()
        videos = int(conn.execute("SELECT COUNT(*) FROM media WHERE kind = 'video'").fetchone()[0])
    hits = [int(r["id"]) for r in rows if unflagged(r["result"]) and (root := _root_of(state, r)) is not None
            and not_downloaded(root / str(r["rel_path"]))]
    if len(hits) > RECHECK_CAP_FILES and len(hits) > RECHECK_CAP_SHARE * videos:
        log.warning("never-downloaded recheck skipped", extra={"files": len(hits), "videos": videos})
        return 0
    if hits:
        with state.db.connect() as conn:
            marks = ",".join("?" * len(hits))
            conn.execute(f"UPDATE media_health SET version = 0 WHERE media_id IN ({marks})", hits)  # noqa: S608
        log.info("never-downloaded recheck", extra={"files": len(hits)})
    return len(hits)


def recheck_hidden(state: Any) -> int:
    """Round 2 of #1053, the way back without a scan: a hidden copy (``unfinished``) repaired in place keeps its size
    and mtime, so no scan sees a change and its verdict stays current. Each sweep (hourly, and on every poke) stats the
    hidden copies (never more than the safety net lets through); one whose blocks are whole on disk now has its
    ``version`` set back, so ``candidates`` reads it first and a fine read lists it again. A file that can't be stat'ed
    (a share away) is left as it is: UNFINISHED_RECHECK_SECONDS still reads it again. Blocking. Returns how many."""
    with state.db.connect() as conn:
        hidden = unfinished(conn)
        rows = conn.execute(
            f"SELECT id, root_index, rel_path FROM media WHERE id IN ({','.join('?' * len(hidden))})",  # noqa: S608
            sorted(hidden)).fetchall() if hidden else []
    whole = []
    for r in rows:
        root = _root_of(state, r)
        try:
            st = os.stat(root / str(r["rel_path"])) if root is not None else None
        except OSError:
            st = None
        if st is not None and stat.S_ISREG(st.st_mode) and not sparse(st):
            whole.append(int(r["id"]))
    if whole:
        with state.db.connect() as conn:
            marks = ",".join("?" * len(whole))
            conn.execute(f"UPDATE media_health SET version = 0 WHERE media_id IN ({marks})", whole)  # noqa: S608
        log.info("hidden unfinished copies whole on disk again: read again", extra={"media_ids": whole})
    return len(whole)


def scan_why(status: str | None, result: str | None) -> str | None:
    """#156 1b-ii: "wrong_colours" when a current scan verdict says the picture is Dolby Vision only (the player then
    offers Switch copy or Get another copy without such copies); None for any other verdict."""
    if status != "bad":
        return None
    try:
        issues = json.loads(result or "{}").get("issues") or []
    except (ValueError, AttributeError):
        return None
    bad = {i.get("code") for i in issues if isinstance(i, dict) and i.get("severity") == "bad"}
    return "wrong_colours" if "wrong_colours" in bad else None

def wont_start(conn: Any, media_ids: Collection[int], viewer: str | None = None) -> set[int]:
    """Which of these files can't start, as far as the server knows: Library health's current verdict is unreadable,
    an empty file or no picture, or a bad issue within START_SECONDS of the start, or a player couldn't play through
    a spot that close (``report_played``, shown to ``viewer`` as Library health shows it: ``_PLAYED_VISIBLE``, so one
    account's unconfirmed report steers only that account's Play). ``conn``: an open connection (the caller's)."""
    ids = sorted({int(i) for i in media_ids})
    if not ids:
        return set()
    marks = ",".join("?" * len(ids))
    out: set[int] = set()
    for row in conn.execute(
            f"SELECT m.id, h.status, h.result FROM media m JOIN media_health h ON h.media_id = m.id "  # noqa: S608
            f"WHERE m.id IN ({marks}) AND {_CURRENT} AND h.status IN ('unreadable', 'bad')", ids):
        try:
            issues = json.loads(row["result"]).get("issues") or []
        except (ValueError, AttributeError):
            issues = []
        if row["status"] == "unreadable" or any(
                i.get("severity") == "bad" and (i.get("code") in WONT_START or (i.get("at_seconds") is not None
                                                                              and i["at_seconds"] <= START_SECONDS))
                for i in issues if isinstance(i, dict)):
            out.add(int(row["id"]))
    # Only a "couldn't start" report steers Play (the merge desk's review): ``start`` set (the press's own, or the
    # player's "unplayable" at the start) and within PLAYED_START_SECONDS. A skipped glitch at 0:12, and every spot
    # reported before the column existed, stay Library health's alone.
    out.update(int(r[0]) for r in conn.execute(
        f"SELECT DISTINCT d.media_id FROM media_damage d JOIN media m ON {_PLAYED_CURRENT} "  # noqa: S608
        f"WHERE d.media_id IN ({marks}) AND d.start = 1 AND d.at_seconds <= ? AND d.sound = 0 AND {_PLAYED_VISIBLE}",
        (time.time() - PLAYED_KEEP_SECONDS, *ids, PLAYED_START_SECONDS, viewer, viewer)))
    return out


# Day 47 PR B, the way back: a hidden copy (unfinished()) whose bytes never change gets no new check from the rule
# above, so a share that comes back or a read that only failed for a while would keep it hidden for good. Its verdict
# is read again once it is this old; a fresh ok (or a verdict without the mark) lists it again on the next page.
UNFINISHED_RECHECK_SECONDS = 6 * 3600.0


def candidates(db: Any, limit: int) -> list[Any]:
    """Rows to check: never checked or changed since (newest first), then results from an older VERSION, then copies
    hidden as unfinished whose verdict is over UNFINISHED_RECHECK_SECONDS old (oldest first)."""
    with db.connect() as conn:
        rows: list[Any] = conn.execute(
            f"SELECT m.id, m.root_index, m.rel_path, m.kind, m.size, m.mtime FROM media m "  # noqa: S608
            f"LEFT JOIN media_health h ON h.media_id = m.id WHERE NOT ({_CURRENT}) OR h.version != ? "
            f"ORDER BY CASE WHEN {_CURRENT} THEN 1 ELSE 0 END, m.indexed_at DESC, m.id DESC LIMIT ?",
            (VERSION, limit)).fetchall()
        if len(rows) < limit and unfinished(conn):  # only what the page hides: never the safety net's whole disk
            rows += conn.execute(
                f"SELECT m.id, m.root_index, m.rel_path, m.kind, m.size, m.mtime FROM media m "  # noqa: S608
                f"JOIN media_health h ON h.media_id = m.id WHERE {_CURRENT} AND h.version = ? AND m.kind = 'video' "
                f"AND {_UNFINISHED_SQL} AND h.checked_at < ? ORDER BY h.checked_at, m.id LIMIT ?",
                (VERSION, time.time() - UNFINISHED_RECHECK_SECONDS, limit - len(rows))).fetchall()
    return rows


# ----- Day 28: subtitles (docs/LIBRARY-HEALTH.md "Day 28: subtitles")
# Results stored before day 28 have no ``subtitles``. Rather than check the whole library again (VERSION: a decode
# sample of every file), the sweep adds them with a look at the subtitle streams alone (a stored playback plan's, else
# an ffprobe of the file's header at low priority) and a listing of its folder.

SUBTITLE_PROBE_TIMEOUT = 30.0


def subtitle_candidates(db: Any, limit: int) -> list[Any]:
    """Videos with a current result that has no ``subtitles`` yet."""
    with db.connect() as conn:
        return list(conn.execute(
            f"SELECT m.id, m.root_index, m.rel_path, m.kind, m.size, m.mtime, m.mime FROM media m "  # noqa: S608
            f"JOIN media_health h ON h.media_id = m.id WHERE {_CURRENT} AND m.kind = 'video' "
            "AND h.status != 'unreadable' AND json_extract(h.result, '$.subtitles') IS NULL ORDER BY m.id LIMIT ?",
            (limit,)).fetchall())


def _subtitle_streams(path: Path) -> list[dict[str, Any]]:
    run = _run(["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-print_format", "json", "-select_streams",
                "s", "-show_streams", "--", str(path)], _timeout(path, SUBTITLE_PROBE_TIMEOUT))
    if run.returncode != 0:
        raise CheckFailed("the subtitle streams could not be read")
    try:
        streams: list[dict[str, Any]] = json.loads(run.stdout or "{}").get("streams") or []
    except ValueError as exc:
        raise CheckFailed("the subtitle streams could not be read") from exc
    return streams


def add_subtitles(db: Any, row: Any, path: Path, media_root: Path | None) -> dict[str, Any]:
    """Fill in a current result's ``subtitles`` (blocking). The stored plan's streams when there is one."""
    from app import subfinder, transcode

    stamp = (int(row["size"]), float(row["mtime"]))
    subfinder.forget_replaced(path, stamp[0])  # found for an earlier copy at this path: their timing fitted that one
    streams = transcode.subtitle_streams(path, stamp, str(row["mime"]), db)
    facts = subtitle_facts(path, streams if streams is not None else _subtitle_streams(path), media_root)
    with db.connect() as conn:
        conn.execute("UPDATE media_health SET result = json_set(result, '$.subtitles', json(?)) WHERE media_id = ? "
                     "AND rel_path = ? AND size = ? AND mtime = ?",
                     (json.dumps(facts), int(row["id"]), str(row["rel_path"]), int(row["size"]), float(row["mtime"])))
    return facts


def subtitle_gaps(db: Any, languages: Collection[str], hidden: Collection[str] = ()) -> dict[str, Any]:
    """The files without full subtitles in one of ``languages`` (the members' own, app/language.py): how many there
    are, per language missing (never which account wants it), how many have only picture subtitles the players can't
    show, how many were looked at, and the files themselves (``PROBLEMS_MAX``). ``hidden``: as ``summary_rows``'s."""
    skip = json.dumps(sorted(hidden))
    with db.connect() as conn:
        rows = conn.execute(
            f"SELECT m.*, json_extract(h.result, '$.subtitles') AS subs FROM media m JOIN media_health h "  # noqa: S608
            f"ON h.media_id = m.id WHERE {_CURRENT} AND m.kind = 'video' AND json_extract(h.result, '$.subtitles') "
            "IS NOT NULL AND NOT (m.root_index = 0 AND m.rel_path IN (SELECT value FROM json_each(?))) "
            "ORDER BY m.title",
            (skip,)).fetchall()
    wanted = sorted(set(languages))
    by_language = dict.fromkeys(wanted, 0)
    items, pictures, files = [], 0, 0
    for row in rows:
        facts = json.loads(row["subs"])
        missing = [code for code in wanted if code not in facts.get("languages", [])]
        if not missing:
            continue
        files += 1
        for code in missing:
            by_language[code] += 1
        only_pictures = bool(facts.get("pictures")) and not facts.get("languages")
        pictures += only_pictures
        if len(items) < PROBLEMS_MAX:
            items.append({**{k: row[k] for k in row.keys() if k != "subs"}, "missing": missing,  # noqa: SIM118 - a Row
                          "pictures": int(facts.get("pictures", 0)), "unknown": int(facts.get("unknown", 0))})
    return {"missing": files, "languages": by_language,
            "pictures_only": pictures, "looked_at": len(rows), "items": items}


# ----- scheduling

_direct_streams: dict[int, int] = {}
_direct_lock = threading.Lock()
_play_waiters: dict[asyncio.AbstractEventLoop, set[asyncio.Event]] = {}
_play_waiters_lock = threading.Lock()


def direct_stream_start(media_id: int) -> None:
    """Record an active direct-play /stream reader and wake background jobs so they yield promptly."""
    with _direct_lock:
        _direct_streams[media_id] = _direct_streams.get(media_id, 0) + 1
    notify_play()


def direct_stream_end(media_id: int) -> None:
    """Release an active direct-play /stream reader."""
    with _direct_lock:
        left = _direct_streams.get(media_id, 0) - 1
        if left <= 0:
            _direct_streams.pop(media_id, None)
        else:
            _direct_streams[media_id] = left


def direct_stream_active(media_id: int | None = None) -> bool:
    """True while a direct-play /stream reader is open (for ``media_id`` or any video when None)."""
    with _direct_lock:
        if media_id is not None:
            return _direct_streams.get(media_id, 0) > 0
        return bool(_direct_streams)


@contextlib.contextmanager
def watch_play() -> Iterator[asyncio.Event]:
    """Register an asyncio.Event woken immediately whenever Play starts on any playback path."""
    loop = asyncio.get_running_loop()
    event = asyncio.Event()
    with _play_waiters_lock:
        _play_waiters.setdefault(loop, set()).add(event)
    try:
        yield event
    finally:
        with _play_waiters_lock:
            waiters = _play_waiters.get(loop)
            if waiters is not None:
                waiters.discard(event)
                if not waiters:
                    _play_waiters.pop(loop, None)


def notify_play() -> None:
    """Wake every registered background job immediately when playback begins. Safe from any thread."""
    with _play_waiters_lock:
        targets = [(loop, tuple(events)) for loop, events in _play_waiters.items() if not loop.is_closed()]
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    for loop, events in targets:
        if loop is running:
            for event in events:
                event.set()
        else:
            for event in events:
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(event.set)


# Bug #3 (docs/SUBTITLE-LIVE-FIT.md): the watchdog a fit made during playback pauses for. Each way of playing reports
# how long a viewer waited for the disk or the encoder (``note_wait``); one wait past its path's threshold pauses every
# fit for SLOW_HOLD seconds (``play_lagging``). Start and seek waits count too: a pause costs only the fit's time, a
# stall costs the viewer's.
SLOW_WAITS = {
    "direct": 0.25,  # one 256 KiB read of the file itself (direct play, ``routers.media._iter_file``)
    "remux": 2.0,  # a fragment the player asked for and waited on (``vod.file``)
    "transcode": 2.0,  # a segment the player asked for and waited on (``transcode.hls_file``)
}
SLOW_HOLD = 30.0
_slow_at = -SLOW_HOLD  # monotonic time of the last slow wait


def note_wait(kind: str, seconds: float) -> None:
    """A viewer waited ``seconds`` on the ``kind`` path. Any thread; one comparison, no I/O."""
    global _slow_at
    if seconds >= SLOW_WAITS[kind]:
        _slow_at = time.monotonic()
        log.debug("playback waited", extra={"path": kind, "seconds": round(seconds, 2)})


def play_lagging() -> bool:
    """True while a viewer waited too long within the last SLOW_HOLD seconds (a fit pauses)."""
    return time.monotonic() - _slow_at < SLOW_HOLD


def watched_media() -> set[int]:
    """The media ids someone is playing right now, on any path (no I/O): their fits go first (``fit_soon``)."""
    from app import transcode, vod

    cutoff = time.monotonic() - transcode.HLS_ACTIVE_SECONDS
    ids = {s.media_id for s in list(transcode._hls.values()) if s.last_access > cutoff}
    ids |= {s.media_id for s in list(vod._sessions.values()) if s.last_access > cutoff and s.media_id is not None}
    with _direct_lock:
        ids |= set(_direct_streams)
    return ids


def busy(state: Any = None) -> str | None:
    """Why the library disk should be left alone right now, or None.

    When ``state`` is None, checks in-process active streams only (no database or filesystem I/O).
    """
    from app import transcode, vod

    if state is not None and state.indexer.running:
        return "library scan"
    now = time.monotonic()
    cutoff = now - transcode.HLS_ACTIVE_SECONDS
    hls_active = any(
        s.last_access > cutoff and not (callable(getattr(s, "parked", None)) and s.parked(now))
        for s in list(transcode._hls.values())
    )
    vod_active = any(s.last_access > cutoff for s in list(vod._sessions.values()))
    if hls_active or vod_active:
        return "someone is watching"
    if direct_stream_active():
        return "someone is watching"
    if getattr(transcode._sessions, "_value", transcode.MAX_SESSIONS) < transcode.MAX_SESSIONS:
        return "a conversion is running"
    if state is not None:
        with state.db.connect() as conn:
            if conn.execute("SELECT 1 FROM user_playback WHERE updated_at > ? LIMIT 1",
                            (time.time() - WATCHING_SECONDS,)).fetchone():
                return "someone is watching"
    return None


# ----- Day 8 (docs/LIBRARY-HEALTH.md "Day 8: server"): results stored from files that were still downloading
#
# Before day 7 (PT-16) a check on demand ran on an unfinished file, and its missing parts were stored as damage
# ("34770 decoding errors") until the file next changed. Since then a check refuses such a file, except while
# qBittorrent can't be reached. ``unfinished_checks`` finds the stored problem results (bad, unreadable, warning) of
# files that are still current but whose download wasn't complete when they were checked: the download holding the
# file is still unfinished, or qBittorrent's ``completion_on`` is after ``checked_at``. Those results are removed, so
# the file reads "unchecked" and the background pass checks it again once it is complete. Nothing else is touched: an
# ``ok`` result, a file in no download qBittorrent lists (its history is unknown: kept), a library root other than the
# downloads folder, the spots players reported. It ran at every start (idempotent: a removed result is not found
# again, and a result stored after the download completed is never removed); since the review, once (below).


def _problem_rows(db: Any) -> list[dict[str, Any]]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT h.media_id, h.checked_at, h.status, m.rel_path, m.root_index FROM media_health h "  # noqa: S608
            f"JOIN media m ON m.id = h.media_id WHERE h.status != 'ok' AND m.root_index = 0 AND {_CURRENT}")]


#
# Day-8 review (docs/LIBRARY-HEALTH.md "Day 8 review fixes (server A)"): the rule judged completion per download, so a
# complete episode in a pack still downloading (or a dead download at 99.99%) lost its true result, and was read from
# the film drive again, at every start. Now a file qBittorrent reports complete (``watch.finished_files``) is kept, only
# results stored before PT-16 (``PT16_SINCE``, the day-7 deploy) are looked at, and the cleanup runs once: when it has
# run with qBittorrent answering, ``CLEARED_KEY`` in the settings table says so and later starts skip it.
PT16_SINCE = 1795338300.0  # 2026-11-22 09:05 UTC, merge ae38a2b (docs/days/DAY-07.md): checks refuse unfinished files
CLEARED_KEY = "health:unfinished_cleared"


def unfinished_checks(rows: list[dict[str, Any]], torrents: list[dict[str, Any]], save_root: str,
                      finished: Collection[str] = ()) -> list[int]:
    """The media ids of these stored problem results (``_problem_rows``) that were checked before their download was
    complete (above). ``finished``: library paths qBittorrent reports complete inside an unfinished download
    (``watch.finished_files``), never removed. Pure, for the tests."""
    from app.watch import _relative

    found = []
    for row in rows:
        rel_path = str(row["rel_path"])
        if rel_path in finished or float(row["checked_at"]) >= PT16_SINCE:
            continue  # complete now and unchanged since its check (the result is current): a true result
        for raw in torrents:
            rel = _relative(str(raw.get("content_path") or ""), save_root, str(raw.get("name", ""))).rstrip("/")
            if not rel or not (rel_path == rel or rel_path.startswith(rel + "/")):
                continue
            done = float(raw.get("progress", 0) or 0) >= 1
            completed = float(raw.get("completion_on", 0) or 0)  # qBittorrent: -1 or 0 while unfinished
            # A finished download without a completion time says nothing: kept.
            if not done or completed > float(row["checked_at"]):
                found.append(int(row["media_id"]))
            break
    return found


def clear_results(db: Any, rows: list[dict[str, Any]], media_ids: Collection[int]) -> int:
    """Remove these results, each only as it was read (``checked_at``): a result stored meanwhile stays."""
    when = {int(r["media_id"]): float(r["checked_at"]) for r in rows}
    with db.connect() as conn:
        return sum(conn.execute("DELETE FROM media_health WHERE media_id = ? AND checked_at = ?",
                                (media_id, when[media_id])).rowcount for media_id in media_ids)


# ----- Day 8 (docs/LIBRARY-HEALTH.md "Day 8: server"): the players' left_reload and refused pip, per device
#
# Day 7 made the players report a reload after leaving the app (``left_reload``) and Picture in Picture's steps
# (``pip``), to the log only. The administrator's health page now counts them per account and device (the sign-in's
# name in the devices list, "Safari on iPhone"), so a device that keeps reloading, or refuses Picture in Picture, shows
# without reading logs. A count is a convenience: its write waits REPORT_WRITE_WAIT_MS for the lock and is dropped in a
# disk stall (the log line has it all the same).
REPORT_EVENTS = ("left_reload", "pip_refused")
REPORT_WRITE_WAIT_MS = 250
REPORTS_SHOWN = 20
DEVICE_MAX = 64


def count_report(db: Any, username: str, device: str, event: str, now: float | None = None) -> bool:
    """Count one report; False when the database stayed busy (nothing counted)."""
    import sqlite3

    if event not in REPORT_EVENTS:
        raise ValueError(event)
    now = time.time() if now is None else now
    try:
        with db.connect() as conn:
            conn.execute(f"PRAGMA busy_timeout={REPORT_WRITE_WAIT_MS}")
            conn.execute(
                "INSERT INTO player_reports(username, device, event, count, first_at, last_at) VALUES(?,?,?,1,?,?) "
                "ON CONFLICT(username, device, event) DO UPDATE SET count = count + 1, last_at = excluded.last_at",
                (username, (device or "Unknown device")[:DEVICE_MAX], event, now, now))
    except sqlite3.OperationalError as exc:
        if "locked" not in str(exc) and "busy" not in str(exc):
            raise
        return False
    return True


def player_reports(db: Any, limit: int = REPORTS_SHOWN, per_account: int = 5) -> list[dict[str, Any]]:
    """Per account and device, newest first: how many left_reload and refused pip reports, the first and the last.

    Day 9 follow-up, PT-27 (docs/SECURITY.md "Day 9: PT-24 to PT-27"): a member who signed in from 20 made-up browsers
    filled the whole list, and every other account's devices dropped off it. Now at most ``per_account`` devices
    (the newest) of each account, and within ``limit`` every account's newest device before any account's second.
    ``hidden``: how many more devices of that account aren't listed (the page says so)."""
    with db.connect() as conn:
        rows = conn.execute(
            "WITH devices AS (SELECT username, device, "
            "SUM(CASE WHEN event = 'left_reload' THEN count ELSE 0 END) AS left_reload, "
            "SUM(CASE WHEN event = 'pip_refused' THEN count ELSE 0 END) AS pip_refused, MIN(first_at) AS first_at, "
            "MAX(last_at) AS last_at FROM player_reports GROUP BY username, device), "
            "ranked AS (SELECT *, ROW_NUMBER() OVER (PARTITION BY username ORDER BY last_at DESC, device) AS n, "
            "COUNT(*) OVER (PARTITION BY username) AS devices FROM devices) "
            "SELECT * FROM ranked WHERE n <= ? ORDER BY n, last_at DESC LIMIT ?",
            (per_account, limit)).fetchall()
    shown: dict[str, int] = {}
    for r in rows:
        shown[r["username"]] = shown.get(r["username"], 0) + 1
    rows = sorted(rows, key=lambda r: r["last_at"], reverse=True)
    return [{"account": r["username"], "device": display_client(r["device"]), "left_reload": int(r["left_reload"]),
             "pip_refused": int(r["pip_refused"]), "first_at": r["first_at"], "last_at": r["last_at"],
             "hidden": int(r["devices"]) - shown[r["username"]]} for r in rows]


# ----- Day 14 (docs/STREAMING.md "Day 14: server", item 4): the players' start timings, per device
#
# Day 13 gave the web player's "start" report its timings as fields (routers/media.py PlaybackDiagnostic: ask ->
# answer, answer -> first fragment, first -> second, ask -> first frame), to the log only, so reading an iPhone start
# meant reading logs. Each report with a timing is now kept for START_DAYS, and the administrator's health page gets
# per account and device (the sign-in's name, "Safari on iPhone", as ``player_reports``) the median of each over those
# days, with how many starts it is of. A row is a convenience, as a count is: its write waits REPORT_WRITE_WAIT_MS for
# the lock and is dropped in a disk stall (the log line has it all the same). Each write removes rows past START_DAYS
# and an account's rows past START_ROWS_PER_ACCOUNT (a member's made-up browsers can't grow it: PT-27). Day 14
# follow-up: the table (``player_starts``) is in app/db.py's schema with the others, so
# ``security.delete_user`` and the sandbox scrub clear its account and device names; it was made here on first use.
# Day 24 (docs/STREAMING.md "Day 24: adaptive quality, first step"): and the link the start measured, in kbit/s
# (``start_kbps``), with its median; each row also names its film (``media_id``), for the administrator's own reading.
START_TIMINGS = ("start_answer_ms", "start_first_ms", "start_second_ms", "start_playing_ms", "start_kbps")
START_DAYS = 7
START_ROWS_PER_ACCOUNT = 500


def record_start(db: Any, username: str, device: str, timings: dict[str, int | None],
                 now: float | None = None, media_id: int | None = None) -> bool:
    """Keep one start's timings (``START_TIMINGS``, None where the player had none) and its film; False when the
    database stayed busy (nothing kept). A report with no timing at all keeps nothing (True)."""
    import sqlite3

    values = [timings.get(name) for name in START_TIMINGS]
    if all(v is None for v in values):
        return True
    now = time.time() if now is None else now
    try:
        with db.connect() as conn:
            conn.execute(f"PRAGMA busy_timeout={REPORT_WRITE_WAIT_MS}")
            conn.execute(f"INSERT INTO player_starts(username, device, at, media_id, {', '.join(START_TIMINGS)}) "
                         f"VALUES(?,?,?,?,{','.join('?' * len(START_TIMINGS))})",
                         (username, (device or "Unknown device")[:DEVICE_MAX], now, media_id, *values))
            if not legalhold.active():  # docs/SECURITY.md "Legal hold mode": readers bound by ``at`` already
                conn.execute("DELETE FROM player_starts WHERE at < ? OR rowid IN (SELECT rowid FROM player_starts "
                             "WHERE username = ? ORDER BY at DESC LIMIT -1 OFFSET ?)",
                             (now - START_DAYS * 86400, username, START_ROWS_PER_ACCOUNT))
    except sqlite3.OperationalError as exc:
        if "locked" not in str(exc) and "busy" not in str(exc):
            raise
        return False
    return True


def start_medians(db: Any, limit: int = REPORTS_SHOWN, per_account: int = 5,
                  now: float | None = None) -> list[dict[str, Any]]:
    """Per account and device, the newest first (at most ``per_account`` devices of each, as ``player_reports``): the
    median of each start timing over the last START_DAYS days (None where no start had it), ``starts`` (how many
    reports) and ``last_at``. Empty before the first start is kept."""
    import statistics

    now = time.time() if now is None else now
    with db.connect() as conn:
        rows = conn.execute(f"SELECT username, device, at, {', '.join(START_TIMINGS)} "  # noqa: S608
                            "FROM player_starts WHERE at >= ?", (now - START_DAYS * 86400,)).fetchall()
    devices: dict[tuple[str, str], list[Any]] = {}
    for r in rows:
        devices.setdefault((r["username"], r["device"]), []).append(r)
    found = []
    for (account, device), starts in devices.items():
        entry: dict[str, Any] = {"account": account, "device": display_client(device), "starts": len(starts),
                                 "last_at": max(r["at"] for r in starts)}
        for name in START_TIMINGS:
            values = [r[name] for r in starts if r[name] is not None]
            entry[name] = round(statistics.median(values)) if values else None
        found.append(entry)
    found.sort(key=lambda e: e["last_at"], reverse=True)
    shown: dict[str, int] = {}
    listed = []
    for entry in found:
        if shown.get(entry["account"], 0) < per_account:
            shown[entry["account"]] = shown.get(entry["account"], 0) + 1
            listed.append(entry)
    return listed[:limit]



class EpisodeCaptions(NamedTuple):
    """Optional background work wired at startup, as for the idle recheck pass."""
    offer: Callable[..., None]
    foreground: Callable[[], None]
    status: Callable[..., Awaitable[dict[int, Any]]]
    availability: Callable[[str, dict[int, dict[str, Any]], str, set[str]], Awaitable[dict[int, Any]]]
    find_ahead: Callable[[int, str, int, str], Awaitable[list[str]]]
    find_ready: Callable[[int, str, str | None, tuple[int, int]], None] | None = None


FitOutcome = Literal["fitted", "failed", "skipped", "deferred"]


def subtitle_search_slot(state: Any) -> asyncio.Lock:
    """One background lookup per app, shared even by a separately scheduled health sweep."""
    return service(state).search_lock


class HealthMonitor:
    def __init__(self, state: Any) -> None:
        self.state = state
        self._lock = asyncio.Lock()  # one check at a time, background or requested
        self.search_lock = asyncio.Lock()  # one background provider lookup, including ready-ahead
        self.fit_lock = asyncio.Lock()  # one background soundtrack read, including a warm next episode
        self._poke = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._retry: dict[int, float] = {}  # media id -> monotonic time before which it is skipped
        # media id -> (identity stored, file identity read): checked before a scan recorded the file's change
        self._unscanned: dict[int, tuple[tuple[str, int, float], tuple[str, int, float]]] = {}
        self.recheck_pass: Callable[[], Awaitable[int]] | None = None
        self.recheck_again = False  # day 41: a recheck batch was cut short; sweep again in RECHECK_AGAIN
        self.captions: EpisodeCaptions | None = None
        self.intros: Any = None
        self.warm_fit: Callable[[int, Path, tuple[int, int, int], Callable[[], bool]], bool | None] | None = None
        self._fit_retry: dict[Path, tuple[float, tuple[int, int, int] | None]] = {}
        self.current: int | None = None
        self.cleared: int | None = None  # results of unfinished files removed at this start (None: not run yet)
        # Bug #3: media ids whose found subtitles are fitted now, during playback too (``fit_soon``), in order
        self._soon: dict[int, None] = {}
        self._soon_task: asyncio.Task[None] | None = None

    async def clear_unfinished(self) -> int | None:
        """Day 8: remove the stored problem results of files checked before their download was complete
        (``unfinished_checks``). None when qBittorrent can't be reached (asked again before the next pass). Once it has
        run, ``CLEARED_KEY`` is set and later starts answer 0 without asking (day-8 review)."""
        from app.watch import finished_files

        if await asyncio.to_thread(self.state.db.get_setting, CLEARED_KEY):
            self.cleared = 0
            return 0
        torrents = await self._downloading()
        if torrents is None:
            return None
        rows = await asyncio.to_thread(_problem_rows, self.state.db)
        save_root = self.state.settings.qbit_save_path
        done = await finished_files(self.state, torrents, {str(r["rel_path"]) for r in rows}) if rows else set()
        ids = unfinished_checks(rows, torrents, save_root, done)
        self.cleared = await asyncio.to_thread(clear_results, self.state.db, rows, ids) if ids else 0
        await asyncio.to_thread(self.state.db.set_setting, CLEARED_KEY, str(time.time()))
        if self.cleared:
            log.info("removed health results stored while the file was still downloading",
                     extra={"count": self.cleared, "media_ids": ids[:50]})
        return self.cleared

    def poke(self) -> None:
        """New or changed library files: check them soon. Safe from any thread."""
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._poke.set)

    async def check_media(self, media_id: int, *, settle: bool = False) -> dict[str, Any]:
        """Check one media row now and store the result. Raises LookupError (no such row or file) or
        CheckFailed; with ``settle`` (the background pass), Settling for a file changed since the scan and written
        less than ``SETTLE_SECONDS`` ago."""
        from fastapi import HTTPException

        from app.routers.media import _resolve

        try:
            path, row = await asyncio.to_thread(_resolve, self.state, media_id)
        except HTTPException as exc:
            raise LookupError(str(exc.detail)) from exc
        stamp = (str(row["rel_path"]), int(row["size"]), float(row["mtime"]))
        async with self._lock:
            self.current = media_id
            try:
                st = await asyncio.to_thread(path.stat)
                read = (stamp[0], int(st.st_size), float(st.st_mtime))
                # #951 review: the settle wait is the file's own, not the row's: a file changed since the scan and
                # written just now may be half-written.
                young = read != stamp and time.time() - st.st_mtime < SETTLE_SECONDS
                if young and settle:
                    raise Settling(f"media {media_id} was written less than {SETTLE_SECONDS:.0f} s ago")
                result = await jobs.run(check, path, str(row["kind"]), _root_of(self.state, row))
            finally:
                self.current = None
        # Stored under the index row's identity, the one candidates() compares: the file's own stat made a file that
        # finished between scans a candidate again every few seconds until the next scan (bugfinder #134). A young
        # changed file's result (a requested check) keeps the identity read, as before #134: never current for the
        # row, so a half-written file's verdict can't refuse Play (playback-info) before the next scan.
        await asyncio.to_thread(store, self.state.db, media_id, *(read if young else stamp), result)
        if read != stamp and not young:  # the next scan records what was read; run_once moves the result
            self._unscanned[media_id] = (stamp, read)
        else:
            self._unscanned.pop(media_id, None)
        if result["status"] != "ok":
            log.warning("library file has problems", extra={"media_id": media_id, "status": result["status"],
                                                           "issues": [i["code"] for i in result["issues"]]})
        return result

    async def _downloading(self) -> list[dict[str, Any]] | None:
        try:
            return list(await self.state.qbit.torrents())
        except Exception:  # noqa: BLE001 - unknown download state: leave the downloads folder alone
            return None

    async def run_once(self) -> int:
        """Check candidates one at a time until none is left. Returns how many were checked."""
        from app.watch import finished_files, unfinished_local

        checked = 0
        torrents: list[dict[str, Any]] | None = None
        torrents_at: float | None = None  # not 0.0: monotonic() counts from boot, so a host up under 60 s would skip it
        while True:
            now = time.monotonic()
            self._retry = {k: v for k, v in self._retry.items() if v > now}
            rows = await asyncio.to_thread(candidates, self.state.db, len(self._retry) + 20)
            row = next((r for r in rows if int(r["id"]) not in self._retry), None)
            if row is None:
                return checked + await self.subtitle_pass()
            media_id = int(row["id"])
            if (seen := self._unscanned.pop(media_id, None)) is not None and seen[1] == (
                    str(row["rel_path"]), int(row["size"]), float(row["mtime"])) and await asyncio.to_thread(
                    restamp, self.state.db, media_id, *seen):
                continue  # the scan caught up with the version already checked
            if time.time() - float(row["mtime"]) < SETTLE_SECONDS:
                self._retry[media_id] = now + RETRY_DOWNLOADING
                continue
            if int(row["root_index"]) == 0:
                if torrents_at is None or now - torrents_at > 60:
                    torrents, torrents_at = await self._downloading(), now
                save_root = self.state.settings.qbit_save_path
                # A file complete in a pack that fetches another is a library file (round 5, GET-AND-PLAY.md).
                # finished_files asks qBittorrent only when the file lies inside an unfinished download.
                if torrents is None or unfinished_local(
                        row, torrents, save_root, await finished_files(self.state, torrents, {row["rel_path"]})):
                    self._retry[media_id] = now + RETRY_DOWNLOADING
                    continue
            while (reason := await asyncio.to_thread(busy, self.state)) is not None:
                log.debug("health check waiting", extra={"reason": reason})
                await asyncio.sleep(BUSY_WAIT)
            try:
                result = await self.check_media(media_id, settle=True)
                checked += 1
                # Only fresh completed downloads. Never turn the health backlog into an opening sweep.
                if (self.intros and row["root_index"] == 0 and row["kind"] == "video"
                        and 0 <= time.time() - row["mtime"] < 86400 and result["status"] == "ok"):
                    self.intros.offer(media_id)
            except Settling:
                self._retry[media_id] = time.monotonic() + RETRY_DOWNLOADING
                continue
            except (LookupError, CheckFailed) as exc:
                log.info("health check skipped", extra={"media_id": media_id, "reason": str(exc)})
                self._retry[media_id] = time.monotonic() + RETRY_FAILED
            await asyncio.sleep(PAUSE_SECONDS)

    async def subtitle_pass(self) -> int:
        """Day 28: ``subtitles`` for the results stored without them, one file at a time while nobody watches; then,
        with a subtitle provider set up, the missing ones fetched (``find_pass``). Returns the files it looked at."""
        from fastapi import HTTPException

        from app.routers.media import _resolve

        done = 0
        while True:
            now = time.monotonic()
            rows = await asyncio.to_thread(subtitle_candidates, self.state.db, len(self._retry) + 20)
            row = next((r for r in rows if int(r["id"]) not in self._retry), None)
            if row is None:
                break
            while (reason := await asyncio.to_thread(busy, self.state)) is not None:
                log.debug("health check waiting", extra={"reason": reason})
                await asyncio.sleep(BUSY_WAIT)
            try:
                path, _row = await asyncio.to_thread(_resolve, self.state, int(row["id"]))
                await jobs.run(add_subtitles, self.state.db, row, path, _root_of(self.state, row))
                done += 1
            except (HTTPException, CheckFailed, OSError) as exc:
                log.info("subtitle look skipped", extra={"media_id": int(row["id"]), "reason": str(exc)})
                self._retry[int(row["id"])] = now + RETRY_FAILED
            await asyncio.sleep(PAUSE_SECONDS)
        await self.find_pass()
        async with self.fit_lock:
            if not await self.fit_pass() and not self.soon_waiting() and self.recheck_pass is not None:
                await self.recheck_pass()
        return done

    def soon_waiting(self) -> bool:
        """Bug #3: a found subtitle waits to be fitted now (``fit_soon``): the sweep's fits and rechecks yield to it.
        Any thread."""
        return bool(self._soon)

    def fit_soon(self, media_id: int) -> None:
        """Bug #3 (docs/SUBTITLE-LIVE-FIT.md): fit this file's found subtitles now, during playback too
        (``subsync.speech``: paced, paused while a viewer waits), not at the next idle sweep. One fit at a time
        (``fit_lock``), a watched file's first. Safe from any thread; before the monitor runs, the sweep fits it
        (``fit_pass``)."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        def queue() -> None:
            self._soon[media_id] = None
            if self._soon_task is None or self._soon_task.done():
                self._soon_task = loop.create_task(self._fit_soon())

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            queue()
        else:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(queue)

    def _hold(self) -> bool:
        """A fit made during playback pauses while this says so: a viewer waited too long lately (``play_lagging``,
        each path's own signal) or the library is being scanned. Asked every ``subsync.TICK`` from the fit's thread."""
        return play_lagging() or bool(getattr(self.state.indexer, "running", False))

    async def _fit_soon(self) -> None:
        from app.routers import media

        try:
            async with self.fit_lock:
                while self._soon:
                    watched = await asyncio.to_thread(watched_media)
                    media_id = next((m for m in self._soon if m in watched), next(iter(self._soon)))
                    del self._soon[media_id]
                    now = time.monotonic()
                    self._fit_retry = {p: retry for p, retry in self._fit_retry.items() if retry[0] > now}
                    try:
                        found = await asyncio.to_thread(fit_candidates, self.state)
                    except Exception:  # the sweep tries again (fit_pass)
                        log.exception("subtitle fit list failed")
                        continue
                    for mid, srt in found:
                        if mid == media_id and await self._fit_one(mid, srt, None, self._hold) == "deferred":
                            break  # the app is stopping, or held for hours: the sweep fits it
                    media._subtitle_tracks.clear()
        finally:
            # However this ends (cancelled, or a step above failed), nothing is left waiting: ``soon_waiting`` must
            # never keep the sweep's fits and rechecks yielding to a task that is gone. The sweep fits what was left.
            self._soon.clear()

    async def _fit_one(self, media_id: int, srt: Path, stop: Callable[[], bool] | None,
                       hold: Callable[[], bool] | None = None) -> FitOutcome:
        """Fit one found subtitle (``subsync.align``) with ``fit_pass``'s backoff and failure records: "fitted",
        "failed" (recorded as tried), "skipped" (nothing to do, or replaced meanwhile) or "deferred" (stop there).
        Without ``hold`` (the sweep) it waits while anyone watches and yields to ``fit_soon``."""
        from app import subfinder, subsync
        from app.routers import media

        # Capture the attempted identity before even the first fallible record read.
        # An exception must not charge a replacement for its predecessor's failure.
        identity = None
        try:
            identity = await asyncio.to_thread(subsync.identity, srt)
            if srt in self._fit_retry:
                if identity == self._fit_retry[srt][1]:
                    return "skipped"
                del self._fit_retry[srt]
            # Keep metadata I/O inside the per-track backoff. A failed read is never permission
            # to overwrite an exact match or to scan its soundtrack.
            needs = await asyncio.to_thread(subsync.needs_fit, srt)
            # #867 review M1: the walk is the sweep's alone (docs/SECURITY.md); a Find's fit (``hold``) never walks.
            if not needs and (hold is not None or not await self._walks(media_id, srt)):
                return "skipped"
            while hold is None and (reason := await asyncio.to_thread(busy, self.state)) is not None:
                if self.soon_waiting():
                    raise subsync.Deferred("a found subtitle is fitted first")
                log.debug("health check waiting", extra={"reason": reason})
                await asyncio.sleep(BUSY_WAIT)
            path, row = await asyncio.to_thread(media._resolve, self.state, media_id)
            if needs:
                # Its own thread (``jobs.fit``): a paced fit may take hours and must not hold a shared job thread.
                await jobs.fit(subsync.align, path, srt, None, stop, identity, *(() if hold is None else (hold,)))
            if hold is None and await self._walks(media_id, srt):
                await self._another(media_id, srt, path, row, stop, hold)  # #50: the fit says it may be off
            return "fitted"
        except subfinder.OutOfDownloads:
            return "fitted"  # #50: the walk waits for tomorrow's downloads; the kept subtitle and its fit stand
        except subsync.Deferred as exc:
            log.info("subtitle fit deferred", extra={"media_id": media_id, "reason": str(exc)})
            return "deferred"
        except subsync.Changed:
            return "skipped"  # a new Find replaced it: the next pass fits that one
        except Exception as exc:  # noqa: BLE001 - round 4: any failure is recorded, never read again each pass
            log.info("subtitle fit skipped", extra={"media_id": media_id, "reason": type(exc).__name__})
            try:
                if isinstance(exc, OSError) or identity is None:
                    raise
                await asyncio.to_thread(subsync.failed, srt, type(exc).__name__, identity)
            except subsync.Changed:
                return "skipped"
            except OSError:
                # A failed publication cannot reliably mark itself tried on the same disk.
                if isinstance(exc, subsync.RecordError):
                    identity = exc.installed
                self._fit_retry[srt] = (time.monotonic() + RETRY_FAILED, identity)
                log.warning("subtitle fit storage error, retry deferred",
                            extra={"media_id": media_id, "retry_seconds": RETRY_FAILED})
            return "failed"

    async def _walks(self, media_id: int, srt: Path) -> bool:
        """#50: the kept fit is poor, its timing was never confirmed (#867 review S1: ``_timing_confirmed``; asked
        without writing, so the confirmation stands) and its walk may run now (``subsync.wants_another``,
        ``_may_walk``). Deciding never fails the fit: a check that can't be answered means no walk this pass."""
        from app import subsync

        try:
            return (await asyncio.to_thread(subsync.wants_another, srt)
                    and not await asyncio.to_thread(_timing_confirmed, self.state, media_id, srt)
                    and await self._may_walk())
        except Exception as exc:  # noqa: BLE001 - the fit stands; the next pass asks again
            log.info("another subtitle not checked", extra={"reason": type(exc).__name__})
            return False

    async def _may_walk(self) -> bool:
        """#50: the walk may download now: a provider is set up, not paused after a refusal, and today's downloads
        beyond ``PRESS_RESERVE`` are left (else the next pass walks, with no marker)."""
        from app import connectors, subfinder

        state = self.state
        return (subfinder.provider_from(state.settings, connectors.peek(state)) is not None
                and not await asyncio.to_thread(subfinder.paused_for, state.db)
                and await asyncio.to_thread(subfinder.remaining, state.db) > subfinder.PRESS_RESERVE)

    async def _another(self, media_id: int, srt: Path, path: Path, row: Any, stop: Callable[[], bool] | None,
                       hold: Callable[[], bool] | None) -> None:
        """#50 (docs/SUBTITLE-LIVE-FIT.md "Another subtitle"): the kept subtitle fits poorly (``subsync.poor``), so
        walk down the provider's list: download the next answers (at most ``subfinder.ANOTHER``, never today's
        ``PRESS_RESERVE``), fit each to the speech read once (``subsync.hear``), and swap in the first whose fit
        stands out, keeping the replaced one for "Use the earlier subtitle". Once a walk ends (``another_at``) it never
        runs again for that file. Raises Deferred (someone started watching: what it downloaded stays tried) and
        Changed; any other failure ends the walk, never marking the kept subtitle's fit as failed."""
        from app import subfinder, subsync, titlepick

        state = self.state
        hold_args = () if hold is None else (hold,)
        identity = await asyncio.to_thread(subsync.identity, srt)
        try:
            if stop is not None and await asyncio.to_thread(stop):  # #867 review N1: a deferred walk asks nobody
                raise subsync.Deferred("someone is watching")
            facts = await jobs.probe(subsync.probe, path)
            pick = titlepick.of(row)
            provider, ask, results = await _answers(state, row, path, srt.stem, facts)
            tried, releases = await asyncio.to_thread(_so_far, srt, results, ask)
            await asyncio.to_thread(subsync.tried, srt, tried, releases, identity)
            current = await asyncio.to_thread(_bodies, srt)
            _refs, sums = await asyncio.to_thread(_withheld, srt)
            was = await asyncio.to_thread(_as_downloaded, srt)
            heard = None
            for _ in range(subfinder.ANOTHER):
                best = subfinder.pick(results, srt.stem, ask, tried, releases)
                if best is None:
                    break
                if stop is not None and await asyncio.to_thread(stop):
                    raise subsync.Deferred("someone is watching")
                body = await subfinder.fetch(state.db, provider, best, ask, subfinder.PRESS_RESERVE)
                tried.add(best.ref)
                releases |= {k for k in (subfinder.release_key(best.release),) if k}
                await asyncio.to_thread(subsync.tried, srt, tried, releases, identity)
                if not _usable(body, current, sums):
                    continue
                if heard is None and (heard := await jobs.fit(subsync.hear, path, srt, facts, stop, *hold_args)
                                      ) is None:
                    break  # no soundtrack to fit against
                _facts, steps, cpu = heard
                if not await jobs.fit(subsync.stands_out, body, steps, facts.get("fps"), was):
                    continue
                kept = {"exact": False, "fps": best.fps, "fps_fit": subfinder.fps_fit(best.fps, facts.get("fps")),
                        "status": "unverified", "ref": best.ref, "tried": sorted(tried),
                        "releases": sorted(releases), "another_at": time.time()}
                await asyncio.to_thread(functools.partial(
                    subsync.swap, srt, body, kept, keep_previous=True, expected=identity,  # #867 N4: undo = this one
                    still=lambda: titlepick.of(row) == pick))
                log.info("another subtitle kept", extra={"media_id": media_id, "tried": len(tried)})
                fresh = await asyncio.to_thread(subsync.identity, srt)
                await jobs.fit(functools.partial(subsync.align, heard=(steps, cpu)), path, srt, facts, stop, fresh,
                               *hold_args)
                return
            await asyncio.to_thread(subsync.tried, srt, tried, releases, identity, True)
        except (subsync.Deferred, subsync.Changed, subfinder.OutOfDownloads):
            raise
        except subfinder.ProviderError as exc:
            if await asyncio.to_thread(subfinder.pause, state.db, exc) is None:
                await asyncio.to_thread(subsync.tried, srt, set(), set(), identity, True)
        except Exception as exc:  # noqa: BLE001 - the walk ends; the kept subtitle and its fit stay as they are
            log.info("another subtitle skipped", extra={"media_id": media_id, "reason": type(exc).__name__})
            with contextlib.suppress(Exception):
                await asyncio.to_thread(subsync.tried, srt, set(), set(), identity, True)

    async def fit_pass(self) -> int:
        """Day 30 (owner: "opensub isn't syncing properly"): each found subtitle made for another copy is fitted to
        its file's speech once (app/subsync.py: a whole-file read of one soundtrack at the health check's priority,
        while nobody watches), then the players' track lists are dropped so the next ask gets it. Returns how many it
        fitted. A file that can't be read is recorded as tried, never read again every pass."""
        from app.routers import media

        done = 0
        now = time.monotonic()
        self._fit_retry = {p: retry for p, retry in self._fit_retry.items() if retry[0] > now}
        for media_id, srt in await asyncio.to_thread(fit_candidates, self.state):
            if self.soon_waiting():
                break  # bug #3: a found subtitle is fitted first (``fit_soon``); the next pass goes on
            # Round 4 (the desk): a read stops when someone starts watching, as the health checks wait
            outcome = await self._fit_one(
                media_id, srt, lambda: busy(self.state) is not None or self.soon_waiting())
            if outcome == "deferred":
                break  # the next pass, once nobody watches
            if outcome == "skipped":
                continue
            done += outcome == "fitted"
            media._subtitle_tracks.clear()
            await asyncio.sleep(PAUSE_SECONDS)
        return done

    async def find_pass(self) -> int:
        """Day 28: with a subtitle provider set up (app/subfinder.py), fetch the subtitles files lack in the members'
        languages, as many as today's downloads allow. From this sweep only, never from a member's playing (docs/
        SECURITY.md "Day 28: finding subtitles"). Returns how many languages it kept."""
        from app import connectors, subfinder, titlepick

        provider = subfinder.provider_from(self.state.settings, connectors.peek(self.state))
        if provider is None:
            return 0
        db = self.state.db
        kept = 0
        gaps = await asyncio.to_thread(subtitle_gaps, db, member_languages(self.state))
        # Day 29 P0: the files whose only subtitles are pictures first (a member has none to pick), then by title.
        for item in sorted(gaps["items"], key=lambda i: not i.get("pictures")):
            media_id = int(item["id"])
            if self._retry.get(-media_id, 0.0) > time.monotonic():
                continue  # looked for lately and not found
            # Day 29 P0: kept in settings, so a restart doesn't search all of them again (47 at once on 12-02), and
            # a refusal (429, 5xx, a bad key) stops the sweep for the provider's time, not just this file.
            if await asyncio.to_thread(subfinder.paused_for, db):
                break
            if await asyncio.to_thread(subfinder.searched_lately, db, media_id):
                continue
            # Share the ahead jobs' provider slot through download and publication.
            # A busy sweep leaves no negative cache entry for an unsearched file.
            slot = subtitle_search_slot(self.state)
            if slot.locked():
                break
            titles = titlepick.generation()
            await slot.acquire()
            try:
                if await asyncio.to_thread(subfinder.paused_for, db):
                    break
                kept += len(await find_for(self.state, media_id, provider, reserve=subfinder.PRESS_RESERVE))
            except subfinder.OutOfDownloads:
                break
            except subfinder.NothingFound as exc:
                log.info("subtitles not found", extra={"media_id": media_id, "languages": str(exc)})
            except subfinder.ProviderError as exc:
                wait = await asyncio.to_thread(subfinder.pause, db, exc)
                log.warning("subtitle search failed", extra={"media_id": media_id, "error": "ProviderError",
                                                             "status": exc.status, "detail": str(exc),
                                                             "pause_seconds": wait})
                if wait is not None:
                    continue  # round 2 (desk): the provider refused, not this file: asked first once the pause ends
            except Exception as exc:  # noqa: BLE001 - a provider's failure never stops the sweep
                log.info("subtitle search failed", extra={"media_id": media_id, "error": type(exc).__name__})
            finally:
                slot.release()
            if titlepick.generation() != titles:
                continue  # it may have been searched under a title just corrected
            await asyncio.to_thread(subfinder.mark_searched, db, media_id)
            self._retry[-media_id] = time.monotonic() + RETRY_FAILED * 4
            await asyncio.sleep(PAUSE_SECONDS)
        return kept

    async def run_forever(self) -> None:
        self._loop = asyncio.get_running_loop()
        try:
            await self._run_forever()
        finally:
            task, self._soon_task = self._soon_task, None
            if task is not None and not task.done():  # bug #3: the fit under way ends with the app (subsync.close)
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def _run_forever(self) -> None:
        await asyncio.sleep(STARTUP_DELAY)
        rechecked = False
        while True:
            self._poke.clear()
            try:
                if self.cleared is None:  # once for good (CLEARED_KEY), when qBittorrent answers (day-8 review)
                    await self.clear_unfinished()
                if not rechecked:  # day 47 follow-up: old failed verdicts without the never-downloaded mark, once
                    rechecked = True
                    await asyncio.to_thread(recheck_unflagged, self.state)
                await asyncio.to_thread(recheck_hidden, self.state)  # round 2 of #1053: repaired in place
                checked = await self.run_once()
                if checked:
                    log.info("library health pass", extra={"checked": checked})
            except Exception:  # keep the background loop alive
                log.exception("library health pass failed")
            now = time.monotonic()
            wait = min([SWEEP_INTERVAL, *(until - now for until in self._retry.values()),
                        *([RECHECK_AGAIN] if self.recheck_again else [])])
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._poke.wait(), max(30.0, wait))
            await asyncio.sleep(PAUSE_SECONDS)


def _root_of(state: Any, row: Any) -> Path | None:
    try:
        return Path(state.settings.media_roots[int(row["root_index"])])
    except (IndexError, KeyError, TypeError):
        return None


def member_languages(state: Any) -> set[str]:
    """The languages of every account (members and the administrator), app/language.py. Blocking (SQLite)."""
    from app import language

    with state.db.connect() as conn:
        names = [str(r["username"]) for r in conn.execute("SELECT username FROM users")]
    return language.members(state.db, [state.settings.admin_username, *names], state.settings.household_language)


async def find_for(state: Any, media_id: int, provider: Any | None = None, reserve: int = 0, *,
                   only: str | None = None, episode: tuple[int, int] | None = None,
                   authorized: Callable[[], bool] | None = None) -> list[str]:
    """Day 28: fetch the subtitles this file lacks in the members' languages (app/subfinder.py), store them beside it
    (the app's own folder), and drop its cached track list so the players see them. Returns the languages kept.
    ``reserve``: today's downloads it leaves alone (the sweep's ``subfinder.PRESS_RESERVE``; a press uses them all)."""
    from app import connectors, display, subfinder, subsync, titlepick
    from app.routers import media
    from app.routers.library import cached_titles

    path, row = await asyncio.to_thread(media._resolve, state, media_id)
    pick = titlepick.of(row)
    provider = provider or subfinder.provider_from(state.settings, connectors.peek(state))
    if provider is None:
        raise subfinder.NotConfigured("Finding subtitles isn’t set up yet")
    if authorized and not await jobs.run(authorized):
        return []
    # An ahead job never occupies the request or foreground probe pools.
    run = jobs.run if authorized else asyncio.to_thread
    facts = await run(add_subtitles, state.db, row, path, _root_of(state, row))
    wanted = sorted(({only} if only else member_languages(state)) - set(facts["languages"]))
    if not wanted:
        return []
    name = await display.describe(state, row, await asyncio.to_thread(cached_titles, state))
    if episode is not None and (name.get("season"), name.get("episode")) != episode:
        return []  # the actual provider request must describe the exact Next target
    size = int((await asyncio.to_thread(path.stat)).st_size)
    # Day 30: the file's frame rate and length choose among the answers (subfinder.rank); never sent
    try:
        if authorized and not await jobs.run(authorized):
            return []
        timing = await (jobs.run if authorized else jobs.probe)(subsync.probe, path)
    except CheckFailed:
        timing = {}
    ask = subfinder.Wanted(moviehash=await jobs.run(subfinder.moviehash, path), size=size,
                           imdb_id=name.get("title_id") if str(name.get("title_id") or "").startswith("tt") else None,
                           season=name.get("season"), episode=name.get("episode"), languages=tuple(wanted),
                           fps=timing.get("fps"), duration=timing.get("duration"), name=path.name)
    kept = await subfinder.find(state.db, provider, path, ask, reserve, authorized=authorized,
                                still=lambda: titlepick.of(row) == pick)
    if kept:
        await asyncio.to_thread(_mark_folder, path, media_id)
        media._subtitle_tracks.clear()  # the players' track lists, cached 10 min
        await run(add_subtitles, state.db, row, path, _root_of(state, row))
        service(state).poke()  # day 30: one found for another copy is fitted to the speech by the sweep (fit_pass)
        service(state).fit_soon(media_id)  # bug #3: now, while it is watched (paced, paused while a viewer waits)
    return kept


def title_changed(state: Any, media_ids: Collection[int]) -> None:
    """Somebody corrected these files' title: the subtitles found under the old one are looked for again. A track
    somebody picked stays, and so does one matched by the file itself. Blocking."""
    from app import subfinder
    from app.paths import UnsafePathError, safe_join
    from app.routers import media

    ids = set(media_ids)
    with state.db.connect() as conn:
        rows = [row for row in conn.execute("SELECT * FROM media WHERE kind = 'video'") if row["id"] in ids]
        picked: dict[int, set[str]] = {}
        for said in conn.execute("SELECT media_id, subtitle FROM user_tracks WHERE subtitle IS NOT NULL"):
            with contextlib.suppress(ValueError, TypeError, AttributeError):
                track = str(json.loads(said["subtitle"]).get("id") or "")
                if track.startswith("f"):
                    picked.setdefault(int(said["media_id"]), set()).add(track[1:])
    subfinder.forget_searched(state.db, ids)
    for row in rows:
        service(state)._retry.pop(-int(row["id"]), None)
        root = _root_of(state, row)
        try:
            path = safe_join(root, str(row["rel_path"])) if root else None
            if path and subfinder.forget_guessed(path, picked.get(int(row["id"]), set())):
                add_subtitles(state.db, row, path, root)
        except (UnsafePathError, OSError, CheckFailed, sqlite3.Error) as exc:
            log.warning("subtitles of a corrected title not dropped",
                        extra={"media_id": row["id"], "error": type(exc).__name__})
    media._subtitle_tracks.clear()
    service(state).poke()


async def _answers(state: Any, row: Any, path: Path, language: str, facts: dict[str, Any]) -> tuple[Any, Any, list]:
    """#50: the provider's answers for one language of this file, asked as Find asks (``find_for``)."""
    from app import connectors, display, subfinder
    from app.routers.library import cached_titles

    provider = subfinder.provider_from(state.settings, connectors.peek(state))
    if provider is None:
        raise subfinder.NotConfigured("Finding subtitles isn’t set up yet")
    name = await display.describe(state, row, await asyncio.to_thread(cached_titles, state))
    size = int((await asyncio.to_thread(path.stat)).st_size)
    ask = subfinder.Wanted(moviehash=await jobs.run(subfinder.moviehash, path), size=size,
                           imdb_id=name.get("title_id") if str(name.get("title_id") or "").startswith("tt") else None,
                           season=name.get("season"), episode=name.get("episode"), languages=(language,),
                           fps=facts.get("fps"), duration=facts.get("duration"), name=path.name)
    return provider, ask, await provider.search(ask)


def _so_far(srt: Path, results: list, ask: Any) -> tuple[set[str], set[str]]:
    """#50: the answers already downloaded for ``srt`` and their releases. A subtitle kept before records named its
    answer is taken to be the one Find downloads first (``subfinder.first_pick``). Blocking."""
    from app import subfinder, subsync

    kept = subsync.record(srt)
    tried, releases = set(subsync._strings(kept.get("tried"))), set(subsync._strings(kept.get("releases")))
    ref = kept.get("ref")
    first = (next((f for f in results if f.ref == ref), None) if isinstance(ref, str)
             else subfinder.first_pick(results, srt.stem, ask))
    if isinstance(ref, str):
        tried.add(ref)
    if first is not None:
        tried.add(first.ref)
        releases |= {k for k in (subfinder.release_key(first.release),) if k}
    tried |= set(_withheld(srt)[0])  # #910 M1: an answer the audio check withheld is never downloaded again
    return tried, releases


def _withheld(srt: Path) -> tuple[frozenset[str], frozenset[str]]:
    """#910 M1 (the desk): the answers and bodies the audio check withheld for this language (``subsync.withhold``),
    as Find skips them: provider ids, and sha256 for the same bytes under another id. Blocking."""
    from app import subsync

    seen = subsync.rejected(srt) if subsync.ONSET else {}
    return frozenset(seen.get("refs", ())), frozenset(seen.get("sha256", ()))


def _usable(body: bytes | None, current: set[bytes], sums: frozenset[str]) -> bool:
    """#50/#910 M1: a downloaded answer worth trying: neither the kept subtitle nor one the audio check withheld."""
    return body is not None and body not in current and hashlib.sha256(body).hexdigest() not in sums


def _timing_confirmed(state: Any, media_id: int, srt: Path) -> bool:
    """#867 review S1 (the lead): the speech check confirmed the kept subtitle's timing (the menu shows no "may be
    out of sync"), so the walk never replaces it. Blocking."""
    from app import subtitles
    from app.routers import media

    path, _row = media._resolve(state, media_id)
    return subtitles._confirmed(srt, path.stat(), state.db, media_id)


def _as_downloaded(srt: Path) -> bytes:
    """#867 review S1: the kept subtitle as downloaded (before its fit), the body a swap's fit must clearly beat."""
    try:
        return srt.with_name(f"{srt.stem}.orig.srt").read_bytes()
    except FileNotFoundError:
        return srt.read_bytes()


def _bodies(srt: Path) -> set[bytes]:
    """#50: the kept subtitle as served and as downloaded: an answer with either body is no other subtitle."""
    out = {srt.read_bytes()}
    with contextlib.suppress(FileNotFoundError):
        out.add(srt.with_name(f"{srt.stem}.orig.srt").read_bytes())
    return out


async def another_for(state: Any, media_id: int, language: str) -> str:
    """#50, the press "Try another subtitle": swap the kept ``language`` subtitle for the provider's next answer
    (``subfinder.pick``), keeping the replaced one for "Use the earlier subtitle" (``subsync.undo``). Its timing is
    fitted next (``fit_soon``), as for a Find. Spends up to ``subfinder.TRIES`` of today's downloads (all of them, as
    a press may). Raises NothingFound (fitting=True) when no other answer could be used, subsync.Changed when the kept
    subtitle or the title changed meanwhile, and what Find raises."""
    from app import subfinder, subsync
    from app.routers import media

    path, row = await asyncio.to_thread(media._resolve, state, media_id)
    where = subfinder.folder(path)
    srt = where / f"{language}{subfinder.SUFFIX}" if where is not None else None
    if srt is None or not await asyncio.to_thread(lambda: subfinder.plain(where) and srt.is_file()):
        raise subfinder.NothingFound([language])
    try:
        return await _next_answer(state, media_id, row, path, srt, language)
    except FileNotFoundError as exc:  # it was there above: the title was corrected meanwhile (``forget_guessed``)
        raise subsync.Changed(srt.name) from exc


async def _next_answer(state: Any, media_id: int, row: Any, path: Path, srt: Path, language: str) -> str:
    """``another_for``'s search and swap. Raises subsync.Changed when the title was corrected during the search: the
    answers are for the old one."""
    from app import subfinder, subsync, titlepick
    from app.routers import media

    try:
        facts = await jobs.probe(subsync.probe, path)
    except CheckFailed:
        facts = {}
    pick = titlepick.of(row)
    provider, ask, results = await _answers(state, row, path, language, facts)
    if titlepick.of(row) != pick:
        raise subsync.Changed(srt.name)
    tried, releases = await asyncio.to_thread(_so_far, srt, results, ask)
    identity = await asyncio.to_thread(subsync.identity, srt)
    current = await asyncio.to_thread(_bodies, srt)
    _refs, sums = await asyncio.to_thread(_withheld, srt)
    for _ in range(subfinder.TRIES):
        best = subfinder.pick(results, language, ask, tried, releases)
        if best is None:
            break
        body = await subfinder.fetch(state.db, provider, best, ask)
        tried.add(best.ref)
        releases |= {k for k in (subfinder.release_key(best.release),) if k}
        if not _usable(body, current, sums):
            continue
        kept = {"exact": best.exact, "fps": best.fps, "fps_fit": subfinder.fps_fit(best.fps, facts.get("fps")),
                "status": "exact" if best.exact else "unverified", "ref": best.ref, "tried": sorted(tried),
                "releases": sorted(releases), "another_at": time.time()}
        await asyncio.to_thread(functools.partial(
            subsync.swap, srt, body, kept, keep_previous=True, expected=identity,
            still=None if best.exact else lambda: titlepick.of(row) == pick))
        log.info("another subtitle chosen", extra={"media_id": media_id, "tried": len(tried)})
        media._subtitle_tracks.clear()
        service(state).fit_soon(media_id)
        return language
    await asyncio.to_thread(subsync.tried, srt, tried, releases, identity)
    raise subfinder.NothingFound([language], fitting=True)


MEDIA_MARK = ".media"  # day 30: in a found-subtitles folder, the media id it was found for (fit_pass reads it)


def _mark_folder(path: Path, media_id: int) -> None:
    from app import subfinder

    where = subfinder.folder(path)
    if where is not None and subfinder.plain(where):
        with subfinder.pinned(where) as fd:
            subfinder.replace_bytes(fd, MEDIA_MARK, str(media_id).encode())


def fit_candidates(state: Any) -> list[tuple[int, Path]]:
    """Found subtitles and their media ids. The monitor checks eligibility after applying storage backoff.
    Read from the app's own folder (``MEDIA_MARK``), never the library disk. A folder from before day 30 has no mark:
    the video rows are matched to folders by path once (``safe_join``, as ``media._resolve``) and the marks written.
    Blocking."""
    from app import subfinder
    from app.paths import UnsafePathError, safe_join

    root = subfinder._ROOT
    if root is None or root.is_symlink() or not root.is_dir():
        return []
    folders = [d for d in root.iterdir() if subfinder.plain(d)]
    unmarked = {d.name for d in folders if not (d / MEDIA_MARK).exists()}
    if unmarked:
        roots = state.settings.media_roots
        with state.db.connect() as conn:
            rows = conn.execute("SELECT id, root_index, rel_path FROM media WHERE kind = 'video'").fetchall()
        for row in rows:
            try:
                where = subfinder.folder(safe_join(roots[int(row["root_index"])], str(row["rel_path"])))
            except (IndexError, UnsafePathError, OSError):
                continue
            if where is not None and where.name in unmarked:
                try:
                    with subfinder.pinned(where) as fd:
                        subfinder.replace_bytes(fd, MEDIA_MARK, str(row["id"]).encode())
                except OSError:
                    continue
                unmarked.discard(where.name)
    out = []
    for d in folders:
        try:
            media_id = int((d / MEDIA_MARK).read_text())
        except (OSError, ValueError):
            continue
        out += [(media_id, srt) for srt in sorted(d.glob("??.srt"))]
    return out


def service(state: Any) -> HealthMonitor:
    """The app's health monitor (one per AppState)."""
    svc = getattr(state, "_health", None)
    if svc is None:
        svc = HealthMonitor(state)
        state._health = svc
    return svc
