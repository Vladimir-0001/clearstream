"""Fitting a found subtitle's timing to the file's own speech, once per file (day 30).

Owner, 2026-12-03: "opensub isn't syncing properly". Production media 78753 had kept an OpenSubtitles file made for a
25 fps DVD (the most downloaded trusted one): each line came 52 s early at 15 min, 158 s at 58 min and 263 s at
101 min. docs/PLAY-NOW.md "Day 30: found subtitles in time".

How (no numpy in the image; everything here is ffmpeg plus Python integers):
1. ``speech``: ffmpeg reads the file's soundtrack once and prints the level of its dialogue and of the rest every
   ``RES`` seconds. With 5.1 the dialogue is the centre channel and the rest the front pair; in stereo the middle
   and the sides. A step is speech when the dialogue is loud enough (``FLOOR_PCT``) and ``LEAD_DB`` above the rest.
2. ``fit``: the subtitle's cues and the speech steps become two bitsets (Python ints); the overlap at a shift is one
   ``&`` and ``bit_count``. Every frame-rate ratio (``ratios``: 25 against 23.976, 24 against 23.976 …) is tried at
   every shift within ``MAX_SHIFT``; the best must stand out (``MIN_LIFT``, ``MARGIN``). Then each ``WINDOW`` of the
   film is fitted on its own within ``LOCAL``, and a median-of-slopes line through those shifts gives the final
   ``film = a * subtitle + b``.
3. ``shifted``: the SubRip's times rewritten. The original stays beside it (``<code>.orig.srt``) and the result is
   recorded in ``<code>.sync.json``.

Measured on 78753 (2 h, 5.1, production's ffmpeg 5.1): 27.5 s of CPU and 60 s wall (one read of the whole file),
the fit itself 0.15 s; afterwards every point checked is within 0.4 s of the film's own subtitle timing. The right
copy's subtitle fits at 1.0 and -0.1 s, inside ``IN_TIME``, and is left as found.
"""

from __future__ import annotations

import json
import logging
import re
import resource
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger("clearstream.subsync")

RES = 0.1  # seconds per step
MAX_SHIFT = 150.0  # the largest lead or lag looked for, seconds
WINDOW = 600.0  # the stretch of film each local fit uses, seconds
LOCAL = 5.0  # how far a window may move from the global fit, seconds
MIN_LIFT = 0.02  # the best fit's overlap above the median shift's, as a share of the subtitle's time on screen
MARGIN = 1.5  # ... and that many times the best of any other frame rate
FLOOR_PCT = 30  # dialogue louder than this percentile of the soundtrack's steps
LEAD_DB = 9.0  # and this much louder than the rest of the mix
IN_TIME = 0.3  # a fit closer than this (at the same rate) leaves the subtitle as found, seconds
NEAR = 0.9  # rate 1 is kept while it scores at least this share of the best rate's lift
TIMEOUT = 1800.0
POLL = 2.0  # how often a running read asks whether to stop (``speech``), seconds
# Day 31 (the fuzzer, docs/FUZZING.md): a frame rate outside this range is no film's (ffprobe reads a hostile or
# broken file's r_frame_rate as written: "1/1000000" made the 25 fps ratio 25 million, and ``_bits`` a bitset of
# gigabytes, enough to stop the app). Only rates in it are tried against 25, 24 and 23.976.
FPS_RANGE = (10.0, 121.0)
MAX_STEPS = int(48 * 3600 / RES)  # no bitset reaches past 48 h of film, whatever the cues' times or the ratio
_TIME = re.compile(rb"(\d{1,2}):(\d\d):(\d\d)[,.](\d{3})")
_CUE = re.compile(rb"(\d{1,2}:\d\d:\d\d[,.]\d{3})\s*-->\s*(\d{1,2}:\d\d:\d\d[,.]\d{3})")


@dataclass(frozen=True)
class Fit:
    a: float
    b: float
    lift: float  # the global fit's
    runner_up: float  # the best lift at any other frame rate
    windows: int  # local fits that agreed


def _seconds(m: re.Match[bytes]) -> float:
    h, mi, s, ms = (int(x) for x in m.groups())
    return h * 3600 + mi * 60 + s + ms / 1000


def cues(body: bytes) -> list[tuple[float, float]]:
    """A SubRip's cues as (start, end) seconds."""
    out = []
    for m in _CUE.finditer(body):
        s, e = (_seconds(_TIME.fullmatch(x)) for x in m.groups())  # type: ignore[arg-type]
        if e > s:
            out.append((s, e))
    return out


def shifted(body: bytes, a: float, b: float) -> bytes:
    """Every time in a SubRip moved to ``a * t + b`` (never before 0)."""
    def move(m: re.Match[bytes]) -> bytes:
        t = max(0.0, a * _seconds(m) + b)
        ms = round(t * 1000)
        return b"%02d:%02d:%02d,%03d" % (ms // 3_600_000, ms // 60_000 % 60, ms // 1000 % 60, ms % 1000)
    return _TIME.sub(move, body)


def _bits(spans: list[tuple[float, float]], a: float = 1.0, b: float = 0.0) -> int:
    n = 0
    for s, e in spans:
        i, j = (min(MAX_STEPS, max(0, int((a * t + b) / RES))) for t in (s, e))
        if j > i:
            n |= ((1 << (j - i)) - 1) << i
    return n


def _overlap(speech: int, sub: int, k: int) -> int:
    return (speech & (sub << k if k >= 0 else sub >> -k)).bit_count()


def _scan(speech: int, sub: int, reach: int) -> tuple[float, int]:
    """(lift, best shift in steps) of ``sub`` against ``speech`` within ±reach steps."""
    total = sub.bit_count()
    if not total:
        return 0.0, 0
    scores = sorted((_overlap(speech, sub, k), k) for k in range(-reach, reach + 1))
    best, median = scores[-1], scores[len(scores) // 2][0]
    return (best[0] - median) / total, best[1]


def ratios(fps: float | None) -> list[float]:
    """The frame-rate ratios a subtitle made for another copy may be off by: 1, and the film's rate against 25, 24
    and 23.976 (a PAL DVD's subtitle runs 4.3 % fast against a 23.976 Blu-ray)."""
    out = [1.0]
    if fps and FPS_RANGE[0] <= fps <= FPS_RANGE[1]:
        for other in (25.0, 24.0, 24000 / 1001):
            if abs(other - fps) / fps > 0.0005:
                out += [other / fps, fps / other]
    return out


def fit(spans: list[tuple[float, float]], speech: int, fps: float | None) -> Fit | None:
    """The timing that best lays the subtitle over the speech, or None when nothing stands out."""
    if len(spans) < 20 or not speech:
        return None
    reach = int(MAX_SHIFT / RES)
    scans = {a: _scan(speech, _bits(spans, a), reach) for a in ratios(fps)}
    a0 = max(scans, key=lambda a: scans[a][0])
    # Round 4 (the desk): rate 1 unless another clearly beats it. A near rate (24 against 23.976, 0.1 %) drifts 1.5 s
    # over an episode and scores almost as well there; a good file must never be rewritten (or doubted) for it.
    if scans[1.0][0] >= NEAR * scans[a0][0]:
        a0 = 1.0
    lift, k = scans[a0]
    runner_up = max((s[0] for a, s in scans.items() if abs(a / a0 - 1) > 0.005), default=0.0)
    if lift < MIN_LIFT or (runner_up > 0 and lift < MARGIN * runner_up):
        return None
    b0 = k * RES
    if a0 == 1.0 and abs(b0) < IN_TIME:
        return Fit(1.0, b0, lift, runner_up, 0)  # already in time: no window may tilt it (round 4)
    end = max(e for _, e in spans) * a0 + b0
    points = []
    start = 0.0
    while start < end:
        part = [(s, e) for s, e in spans if start <= a0 * s + b0 < start + WINDOW]
        if len(part) >= 15:
            w_lift, w_k = _scan(speech, _bits(part, a0, b0), int(LOCAL / RES))
            if w_lift >= MIN_LIFT:
                points.append((start + WINDOW / 2, w_k * RES))
        start += WINDOW / 2
    slope, offset = 0.0, 0.0
    if len(points) >= 3:
        slopes = sorted((y2 - y1) / (x2 - x1) for i, (x1, y1) in enumerate(points) for x2, y2 in points[i + 1:])
        slope = slopes[len(slopes) // 2]
        offset = sorted(y - slope * x for x, y in points)[len(points) // 2]
    # film = (1 + slope) * (a0 * t + b0) + offset
    return Fit((1 + slope) * a0, (1 + slope) * b0 + offset, lift, runner_up, len(points))


# ----- the file's soundtrack


def probe(path: Path) -> dict[str, Any]:
    """The file's frame rate, duration and audio streams (``index`` among the audio streams, ``channels``,
    ``language``), from one header-only ffprobe. Blocking."""
    from app import health

    run = health._run(["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-print_format", "json",
                       "-show_entries", "stream=codec_type,channels,r_frame_rate:stream_tags=language:"
                       "format=duration", "--", str(path)], 60.0)
    try:
        data = json.loads(run.stdout or "{}")
    except ValueError:
        data = {}
    fps, audio = None, []
    for stream in data.get("streams") or []:
        if stream.get("codec_type") == "video" and fps is None:
            num, _, den = str(stream.get("r_frame_rate") or "0/1").partition("/")
            try:
                fps = float(num) / float(den or 1) or None
            except (ValueError, ZeroDivisionError):
                fps = None
        elif stream.get("codec_type") == "audio":
            audio.append({"index": len(audio), "channels": int(stream.get("channels") or 0),
                          "language": str((stream.get("tags") or {}).get("language") or "").lower()})
    try:
        duration = float((data.get("format") or {}).get("duration") or 0) or None
    except ValueError:
        duration = None
    return {"fps": fps, "duration": duration, "audio": audio}


def _mix(channels: int) -> str:
    """Two channels out: the dialogue, then the rest. 5.1/7.1 (ffmpeg's order: FL FR FC …): the centre against the
    front pair; stereo: the middle against the sides; mono: the one channel against nothing."""
    if channels >= 3:
        return "pan=stereo|c0=c2|c1=0.5*c0+0.5*c1"
    if channels == 2:
        return "pan=stereo|c0=0.5*c0+0.5*c1|c1=0.5*c0-0.5*c1"
    return "pan=stereo|c0=c0|c1=0*c0"


def speech_command(path: Path, audio: dict[str, Any]) -> list[str]:
    step = int(8000 * RES)
    chain = (f"{_mix(int(audio.get('channels') or 0))},highpass=f=200,lowpass=f=3500,aresample=8000,"
             f"asetnsamples=n={step}:p=0,astats=metadata=1:reset=1:measure_overall=none:"
             "measure_perchannel=RMS_level,ametadata=print:file=-")
    return ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-i", str(path),
            "-map", f"0:a:{int(audio.get('index') or 0)}", "-vn", "-sn", "-dn", "-af", chain, "-f", "null", "-"]


def read_speech(text: str) -> int:
    """ffmpeg's ``ametadata`` print-out (a ``frame:`` line, then each channel's RMS level) as speech steps."""
    rows: list[tuple[float, float, float]] = []
    at: float | None = None
    levels: dict[str, float] = {}

    def flush() -> None:
        if at is not None:
            rows.append((at, levels.get("1", -120.0), levels.get("2", -120.0)))

    for line in text.splitlines():
        if line.startswith("frame:"):
            flush()
            levels = {}
            try:
                at = float(line.rsplit("pts_time:", 1)[1])
            except (IndexError, ValueError):
                at = None
        elif ".RMS_level=" in line:
            key, _, value = line.partition("=")
            try:
                levels[key.split(".")[2]] = float(value) if value.strip() not in ("-inf", "nan", "inf") else -120.0
            except (IndexError, ValueError):
                continue
    flush()
    loud = sorted(d for _, d, _ in rows if d > -100)
    if not loud:
        return 0
    floor = loud[int(len(loud) * FLOOR_PCT / 100)]
    n = 0
    for t, dialogue, rest in rows:
        if dialogue >= floor and dialogue - rest >= LEAD_DB:
            n |= 1 << max(0, int(t / RES))  # round 4: a step before 0 (a negative pts) is the first step
    return n


class Deferred(RuntimeError):
    """Round 4 (the desk): playback started while the soundtrack was being read; the read stopped, to be done later."""


def speech(path: Path, audio: dict[str, Any], stop: Callable[[], bool] | None = None) -> tuple[int, float]:
    """The speech steps of one soundtrack, and the CPU seconds ffmpeg took. Blocking: a whole-file read at the
    health check's priority (``health._low_priority``). ``stop`` is asked every ``POLL`` seconds; when it says so
    (someone started watching), ffmpeg is stopped and Deferred raised."""
    from app import health

    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    try:
        proc = subprocess.Popen([*health._low_priority(), *speech_command(path, audio)],  # noqa: S603
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace")
    except OSError as exc:
        raise health.CheckFailed(f"the soundtrack could not be read: {type(exc).__name__}") from exc
    deadline = time.monotonic() + TIMEOUT
    while True:
        try:
            out, _ = proc.communicate(timeout=POLL)
            break
        except subprocess.TimeoutExpired:
            stopped = bool(stop and stop())
            if stopped or time.monotonic() > deadline:
                proc.kill()
                proc.communicate()
                if stopped:
                    raise Deferred("playback started") from None
                raise health.CheckFailed("the soundtrack could not be read: TimeoutExpired") from None
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
    if proc.returncode != 0:
        raise health.CheckFailed("the soundtrack could not be read")
    return read_speech(out), cpu


def _soundtrack(audio: list[dict[str, Any]], language: str) -> dict[str, Any] | None:
    """The soundtrack in the subtitle's language (an ISO 639-2 tag starting with its two letters), else the first."""
    from app.subtitles import _code

    return next((s for s in audio if _code(s["language"]) == language), audio[0] if audio else None)


# ----- the record beside the found file


def record_path(srt: Path) -> Path:
    return srt.with_name(f"{srt.stem}.sync.json")


def record(srt: Path) -> dict[str, Any]:
    try:
        kept = json.loads(record_path(srt).read_text())
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def note(srt: Path, **fields: Any) -> dict[str, Any]:
    kept = record(srt) | fields
    part = record_path(srt).with_suffix(".part")
    part.write_text(json.dumps(kept))
    part.replace(record_path(srt))
    return kept


def needs_fit(srt: Path) -> bool:
    """Found for another copy and not yet fitted (or found before day 30, with no record at all)."""
    kept = record(srt)
    return not kept.get("exact") and "fitted_at" not in kept


def _stamp(path: Path) -> tuple[int, int]:
    st = path.stat()
    return st.st_size, st.st_mtime_ns


class Changed(RuntimeError):
    """Round 4 (the desk): the found file changed while it was being fitted (a new Find): left to the next pass."""


def align(path: Path, srt: Path, facts: dict[str, Any] | None = None,
          stop: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Fit ``srt`` (a found ``<code>.srt``) to the speech of ``path`` once, rewriting it when a fit stands out.
    Returns its record: ``status`` "aligned" (with ``a``, ``b``) or "unverified" (nothing stood out; left as found).
    Blocking; raises health.CheckFailed when the file can't be read, Deferred when ``stop`` stopped the read, and
    Changed when ``srt`` was replaced meanwhile (never overwritten with a fit of the one it replaced)."""
    began = time.monotonic()
    facts = facts or probe(path)
    original = srt.with_name(f"{srt.stem}.orig.srt")
    stamp = _stamp(srt)
    body = (original if original.exists() else srt).read_bytes()
    track = _soundtrack(facts.get("audio") or [], srt.stem)
    if track is None:
        return note(srt, status="unverified", fitted_at=time.time(), why="no soundtrack")
    steps, cpu = speech(path, track, stop)
    if _stamp(srt) != stamp:
        raise Changed(srt.name)
    begin_fit = time.process_time()
    found = fit(cues(body), steps, facts.get("fps"))
    cpu += time.process_time() - begin_fit
    if found is None:
        kept = note(srt, status="unverified", fitted_at=time.time(), cpu_s=round(cpu, 1))
    elif abs(found.a - 1) < 0.0003 and abs(found.b) < IN_TIME:
        # Already in time (the right copy's subtitle): left as found, never moved by the fit's own 0.1 s noise
        kept = note(srt, status="aligned", a=1.0, b=0.0, lift=round(found.lift, 4), windows=found.windows,
                    fitted_at=time.time(), cpu_s=round(cpu, 1), in_time=True)
    else:
        part = srt.with_suffix(".part")
        part.write_bytes(shifted(body, found.a, found.b))
        if _stamp(srt) != stamp:  # a Find replaced it in the last moment: its own file stays
            part.unlink(missing_ok=True)
            raise Changed(srt.name)
        if not original.exists():
            original.write_bytes(body)
        part.replace(srt)
        kept = note(srt, status="aligned", a=round(found.a, 6), b=round(found.b, 3), lift=round(found.lift, 4),
                    runner_up=round(found.runner_up, 4), windows=found.windows, fitted_at=time.time(),
                    cpu_s=round(cpu, 1))
    log.info("subtitle fitted", extra={"status": kept["status"], "a": kept.get("a"), "b": kept.get("b"),
                                       "cpu_s": kept.get("cpu_s"), "seconds": round(time.monotonic() - began, 1)})
    return kept
