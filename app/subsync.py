"""Fitting a found subtitle's timing to the file's own speech, once per file (day 30). Production media 78753 had kept
an OpenSubtitles file made for a 25 fps DVD (the most downloaded trusted one): each line came 52 s early at 15 min,
158 s at 58 min and 263 s at 101 min. docs/PLAY-NOW.md "Day 30: found subtitles in time".

How (no numpy in the image; everything here is ffmpeg plus Python integers):
1. ``speech``: ffmpeg reads the file's soundtrack once and prints the level of its dialogue and of the rest every
   ``RES`` seconds. With 5.1 the dialogue is the centre channel and the rest the front pair; in stereo the middle
   and the sides. A step is speech when the dialogue is loud enough (``FLOOR_PCT``) and ``LEAD_DB`` above the rest.
2. The global overlap scan proposes a frame rate and a neighbourhood. Local peaks that
   stand out against other placements of those same cues are the timing observations.
   Fit a robust line through them, allowing one edit when the observations disagree.
3. Insufficient evidence leaves the playable file alone. Keep the original beside a
   retimed track (``<code>.orig.srt``) and the result in ``<code>.sync.json``.

Day 41 (owner P0, bugs #3 and #50): ``judged`` first lines every cue's start up with the moments speech begins
(``_onset``). It also finds a steady drift (``_slope``) and tells a file from another episode or language
(``withhold``). The steps above stay the fallback. ``ONSET = False`` restores them alone.
docs/PLAY-NOW.md "Day 41: found subtitles checked against the episode".
"""

from __future__ import annotations

import hashlib
import itertools
import json
import logging
import math
import os
import re
import resource
import statistics
import subprocess
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from operator import add
from pathlib import Path
from typing import Any, Literal

log = logging.getLogger("clearstream.subsync")

RES = 0.1  # seconds per step
MAX_SHIFT = 150.0  # the largest lead or lag looked for, seconds
LOCAL = 5.0  # how far a window may move from the global fit, seconds
FLOOR_PCT = 30  # dialogue louder than this percentile of the soundtrack's steps
LEAD_DB = 9.0  # and this much louder than the rest of the mix
IN_TIME = 0.3  # near-zero shift in the initial search, in seconds. Publication checks every endpoint.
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
# Day 41: the onset fit and the wrong-episode check (``judged``). Off (settings.subtitle_onset_fit) = day 30's fit only.
ONSET = True


def version() -> int:
    """``fit_version`` of a record written now: 3 once the onset fit has looked at it."""
    return 3 if ONSET else 2


@dataclass(frozen=True)
class Fit:
    a: float
    b: float
    lift: float  # the global fit's
    runner_up: float  # the best lift at any other frame rate
    windows: int  # local fits that agreed
    cut: float | None = None  # first cue on the second clock, in original subtitle seconds
    after: float = 0.0  # absolute offset after the cut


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


def _retime(body: bytes, found: Fit) -> bytes:
    if found.cut is None:
        return shifted(body, found.a, found.b)

    def move_cue(m: re.Match[bytes]) -> bytes:
        start = _TIME.fullmatch(m[1])
        assert start is not None and found.cut is not None
        return shifted(m[0], found.a, found.after if _seconds(start) >= found.cut else found.b)

    return _CUE.sub(move_cue, body)


def _bits(spans: list[tuple[float, float]], a: float = 1.0, b: float = 0.0) -> int:
    n = 0
    for s, e in spans:
        i, j = (min(MAX_STEPS, max(0, int((a * t + b) / RES))) for t in (s, e))
        if j > i:
            n |= ((1 << (j - i)) - 1) << i
    return n


def _overlap(speech: int, sub: int, k: int) -> int:
    return (speech & (sub << k if k >= 0 else sub >> -k)).bit_count()


def _scan(speech: int, sub: int, reach: int, center: int = 0) -> tuple[float, int]:
    """(lift, best shift in steps) of ``sub`` against ``speech`` within ±reach steps."""
    total = sub.bit_count()
    if not total:
        return 0.0, 0
    scores = sorted((_overlap(speech, sub, k), k) for k in range(center - reach, center + reach + 1))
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


Span = tuple[float, float]


@dataclass(frozen=True)
class Anchor:
    t: float
    shift: float  # seconds relative to the reference frame rate
    lo: int
    hi: int


def _windows(spans: list[Span]) -> list[tuple[int, int]]:
    """Half-overlapping windows, including the last full one in each continuous passage."""
    windows: list[tuple[int, int]] = []
    start = 0
    for end in range(1, len(spans) + 1):
        if end < len(spans) and spans[end][0] - spans[end - 1][1] <= 60:
            continue
        if end - start >= 6:
            windows.extend((i, i + 12) for i in range(start, end - 12, 6))
            windows.append((max(start, end - 12), end))
        start = end
    return windows


def _measure(part: list[Span], speech: int, rate: float, centre: int, normalize: bool) -> int | None:
    """An identifiable local peak, or silence. Compare excess over the window's own null median."""
    reach = int(LOCAL / RES)
    pad = reach + int(MAX_SHIFT / RES)
    first = int(rate * part[0][0] / RES)
    sub = _bits(part, rate) >> first
    total = sub.bit_count()
    if total < 20:
        return None
    width = sub.bit_length()
    # Bound both operands to this passage even at the end of a long film.
    sound = ((speech << (pad - centre)) >> first if centre <= pad else speech >> (first + centre - pad))
    sound &= (1 << (2 * pad + width)) - 1
    if normalize:
        # In a dense dialogue passage almost every step has a caption. Subtract the overlap
        # expected from the local speech density, so a louder scene cannot win by volume.
        mask = (1 << width) - 1
        scores = [width * (sample & sub).bit_count() - total * sample.bit_count()
                  for i in range(2 * pad + 1) for sample in [(sound >> i) & mask]]
    else:
        scores = [((sound >> i) & sub).bit_count() for i in range(2 * pad + 1)]
    local = scores[pad - reach:pad + reach + 1]
    peak = max(local)
    positions = [i - reach for i, score in enumerate(local) if score == peak]
    if not peak or len(positions) > 4:
        return None
    pos = min(positions, key=abs)
    second = max(v for i, v in enumerate(local) if abs(i - reach - pos) > 5)
    null = scores[:pad - reach - 20] + scores[pad + reach + 21:]
    median = sorted(null)[len(null) // 2]
    if peak - median < 1.25 * (max(second, max(null)) - median):
        return None
    if not normalize and peak - median < 0.2 * total:
        return None
    return centre + pos


def _anchors(spans: list[Span], speech: int, windows: list[tuple[int, int]],
             ref: float, rate: float, shift: float) -> list[Anchor]:
    def measure(lo: int, hi: int, normalize: bool) -> Anchor | None:
        part = spans[lo:hi]
        t = sum(s + e for s, e in part) / (2 * len(part))
        k = _measure(part, speech, rate, round(shift / RES), normalize)
        if k is None:
            return None
        return Anchor(t, (rate - ref) * t + k * RES, lo, hi)

    points = [p for lo, hi in windows if (p := measure(lo, hi, False))]
    if len(points) * 4 >= len(windows):
        return points
    # With low dialogue contrast, accumulate four adjacent 12-cue windows as local context.
    # Never bridge a break in the sequence. The same uniqueness and null tests still apply.
    context = []
    for i, (lo, _) in enumerate(windows):
        if i + 6 < len(windows) and windows[i + 6][1] == lo + 48 and all(
            windows[j][1] == windows[j + 2][0] for j in range(i, i + 6, 2)
        ) and all(spans[j][0] - spans[j - 1][1] <= 60 for j in range(lo + 1, lo + 48)):
            p = measure(lo, lo + 48, True)
            if p is not None:
                context.append(p)
    return context if len(context) > len(points) else points


def _line(*groups: list[Anchor]) -> tuple[float, list[float]]:
    """Theil-Sen slope shared by the groups, with an independent intercept per group."""
    sampled = [group[::1 + len(group) // 240] for group in groups]
    slopes = sorted((q.shift - p.shift) / (q.t - p.t) for group in sampled
                    for i, p in enumerate(group) for q in group[i + 1:] if q.t > p.t)
    slope = slopes[len(slopes) // 2] if len(slopes) >= 3 else 0.0
    if abs(slope) * max(group[-1].t - group[0].t for group in groups) < IN_TIME:
        slope = 0.0
    return slope, [sorted(p.shift - slope * p.t for p in group)[len(group) // 2] for group in groups]


def _calibrate(spans: list[Span], speech: int, groups: list[list[Anchor]],
               rate: float, offsets: list[float]) -> tuple[float, list[float]]:
    """Resolve sub-tick rounding only inside strong anchors with clearly identifiable speech edges.

    Each observed edge says that the true start or stop lies in a 100 ms interval. Estimate
    the common slope from the centres of those intervals, separately centring each side of
    an edit. Reject a noisy calibration or any that extrapolates across a silent passage.
    """
    transitions = speech & ~(speech << 1), (speech << 1) & ~speech
    samples = []
    for group, offset in zip(groups, offsets, strict=True):
        indices = sorted({i for p in group for i in range(p.lo, p.hi)})
        rows = []
        for i in indices:
            for t, edges in zip(spans[i], transitions, strict=True):
                step = int((rate * t + offset) / RES)
                if step < 3:
                    continue
                near = (edges >> (step - 3)) & 127
                if near.bit_count() == 1:
                    rows.append((t, (step + near.bit_length() - 3.5) * RES))
        if len(rows) < len(indices):
            return rate, offsets
        samples.append(rows)
    # Remove accidental nearby music edges by trimming large residuals. The retained
    # edges must still describe a common clock to within the detector's resolution.
    for _ in range(3):
        numerator = denominator = 0.0
        for rows in samples:
            if len(rows) < 6:
                return rate, offsets
            x = sum(t for t, _ in rows) / len(rows)
            y = sum(u for _, u in rows) / len(rows)
            numerator += sum((t - x) * (u - y) for t, u in rows)
            denominator += sum((t - x) ** 2 for t, _ in rows)
        if not denominator:
            return rate, offsets
        fitted = numerator / denominator
        for i, rows in enumerate(samples):
            mid = sorted(u - fitted * t for t, u in rows)[len(rows) // 2]
            clean = [(t, u) for t, u in rows if abs(u - fitted * t - mid) <= 0.08]
            if len(clean) < 0.8 * len(rows):
                return rate, offsets
            samples[i] = clean
    # Prefer the coarsest decimal clock compatible with the measured intervals.
    for precision in range(3, 8):
        trial = round(fitted, precision)
        intercepts = []
        for rows in samples:
            residuals = sorted(u - trial * t for t, u in rows)
            trim = max(1, len(residuals) // 50)
            low, high = residuals[-1 - trim] - RES / 2, residuals[trim] + RES / 2
            if low > high + 0.001:
                if precision < 7 or low > high + RES / 5:
                    break
                low = high = (low + high) / 2
            mid = (low + high) / 2
            intercepts.append(next(round(mid, n) for n in range(5) if low - 0.001 <= round(mid, n) <= high + 0.001))
        if len(intercepts) == len(groups) and all(
            abs((trial - rate) * p.t + new - old) < IN_TIME
            for group, old, new in zip(groups, offsets, intercepts, strict=True) for p in group
        ):
            return trial, intercepts
    return rate, offsets


def _boundary(spans: list[Span], speech: int, rate: float, left: float, right: float, lo: int, hi: int) -> float | None:
    # Music can cover neighboring placements equally. Within one detector step of the
    # maximum, prefer matching speech edges (especially onsets), then overlap and gap.
    # Count each edge within one step to allow for the two clocks' rounding.
    rises = speech & ~(speech << 1)
    falls = (speech << 1) & ~speech

    def edge_gain(t: float, edges: int) -> int:
        i, j = int((rate * t + left) / RES), int((rate * t + right) / RES)
        near_left = i > 0 and bool((edges >> (i - 1)) & 7)
        near_right = j > 0 and bool((edges >> (j - 1)) & 7)
        return int(near_left) - int(near_right)

    before, after = _bits(spans, rate, left), _bits(spans, rate, right)
    choices = []
    starts = stops = 0
    end = 0.0
    for index, (start, stop) in enumerate(spans):
        gap = rate * (start - end)
        if max(1, lo) <= index <= hi and gap >= max(0.0, left - right):
            # Compare actual predicted cue times. Rounding the intercept separately
            # can move each edge to its neighbouring detector step.
            past = before & ((1 << max(0, int((rate * start + left) / RES))) - 1)
            future = after & (-1 << max(0, int((rate * start + right) / RES)))
            score = (speech & (past | future)).bit_count()
            choices.append((starts + stops, starts, score, gap, start, index))
        # Moving the boundary past this cue changes only this cue's edge evidence.
        starts += edge_gain(start, rises)
        stops += edge_gain(stop, falls)
        end = max(end, stop)
    if not choices:
        return None
    # Edge evidence can resolve the neighboring cue, never relocate a cut to a distant passage.
    _, _, peak, _, _, index = max(choices, key=lambda row: (row[2], row[3]))
    # Do not trade a perfect match for a near miss. When music masks several consecutive
    # cues completely, the middle of the tied run minimizes the worst boundary error.
    if peak == max(before.bit_count(), after.bit_count()):
        exact = [row for row in choices if row[2] == peak]
        strongest = max(exact)
        tied = [row for row in exact if row[:2] == strongest[:2]]
        if tied[-1][5] - tied[0][5] == len(tied) - 1 and len(tied) > 2:
            strongest = tied[len(tied) // 2]
    else:
        strongest = max(row for row in choices if row[2] >= peak - 1 and abs(row[5] - index) <= 1)
    _, _, score, _, cut, _ = strongest
    return cut if score else None


def _cut_fit(spans: list[Span], speech: int, points: list[Anchor], ref: float, runner: float) -> Fit | None:
    """Locate one change of intercept. Search the largest jumps in the ordered anchors."""
    best = None
    changes = sorted(range(1, len(points)), key=lambda j: abs(points[j].shift - points[j - 1].shift), reverse=True)
    for j in changes[:12]:
        if abs(points[j].shift - points[j - 1].shift) < 0.4:
            break
        left, right = points[:j], points[j:]
        slope, (b, after) = _line(left, right)
        if abs(after - b) < 0.5:
            continue
        errors = [abs(p.shift - slope * p.t - offset)
                  for group, offset in ((left, b), (right, after)) for p in group]
        support = sum(err <= 0.25 for err in errors)
        rank = (support / len(errors), -sum(min(err, 0.5) for err in errors), -abs(slope))
        if rank[0] >= 0.85 and (best is None or rank > best[0]):
            best = rank, j, slope, b, after
    if best is None:
        return None
    _, j, slope, b, after = best
    if abs(slope) > 0.01:
        return None
    rate = ref + slope
    start, end = points[j - 1].lo - 12, points[j].hi + 12
    # Resolve quantization of the offsets within the measured passages.
    if not slope:
        def refine(group: list[Anchor], offset: float) -> float:
            rows = spans[group[0].lo:group[-1].hi]
            # Average two disjoint local peaks to limit the effect of uneven dialogue density.
            half = len(rows) // 2
            local = [_scan(speech, _bits(part, rate), 2, round(offset / RES))[1] for part in (rows[:half], rows[half:])]
            return round(sum(local) / 2) * RES
        b, after = refine(points[:j], b), refine(points[j:], after)
    rate, (b, after) = _calibrate(spans, speech, [points[:j], points[j:]], rate, [b, after])
    first_shift, last_shift = round(b / RES), round(after / RES)
    cut = _boundary(spans, speech, rate, b, after, start, end)
    if cut is None:
        return None
    sides = [[row for row in spans if (row[0] < cut) == before] for before in (True, False)]
    checks = ((sides[0], first_shift, last_shift, j), (sides[1], last_shift, first_shift, len(points) - j))
    for part, preferred, other, count in checks:
        votes = [_overlap(speech, bits, preferred) - _overlap(speech, bits, other)
                 for row in part for bits in [_bits([row], rate)]]
        # A single isolated peak needs independent corroboration from individual cues.
        against = sum(v < 0 for v in votes)
        if sum(v > 0 for v in votes) < max(5, 4 * against if count == 1 else against + 1):
            return None
    bits = _bits(sides[0], rate, b) | _bits(sides[1], rate, after)
    lift, _ = _scan(speech, bits, int(MAX_SHIFT / RES))
    return Fit(rate, b, lift, runner, len(points), cut, after)


def _verdict(spans: list[Span], speech: int, fps: float | None) -> tuple[
    Literal["silent", "contradicted", "supported"], Fit | None
]:
    """Only locally measured anchors can authorize a timing change."""
    if len(spans) < 6 or not speech or len(spans) > 10000 or max(e for _, e in spans) > 6 * 3600:
        return "silent", None
    if any(t < s for (s, _), (t, _) in itertools.pairwise(spans)):
        return "contradicted", None
    scans = {a: _scan(speech, _bits(spans, a), int(MAX_SHIFT / RES)) for a in ratios(fps)}
    rate = max(scans, key=lambda a: scans[a][0])
    if scans[1.0][0] >= NEAR * scans[rate][0]:
        rate = 1.0
    lift, k = scans[rate]
    runner = max((v for a, (v, _) in scans.items() if abs(a / rate - 1) > 0.005), default=0.0)
    ref = 1.0 if abs(rate - 1) < 0.005 else rate
    windows = _windows(spans)
    points = _anchors(spans, speech, windows, ref, rate, k * RES)
    # A global maximum can be far from the middle of a drifting track. Always try its
    # rate even when the global lift is weak, then check the original clock if needed.
    if len(points) * 2 < len(windows) and (rate != 1 or k):
        alternative = _anchors(spans, speech, windows, 1.0, 1.0, 0.0)
        if len(alternative) > len(points):
            points, ref = alternative, 1.0
    # SILENT. One anchor is sufficient only for a short passage. A sparse set of chance
    # matches on a long file must never authorize a global rate or an extrapolated shift.
    minimum = max(2, len(windows) // 16) if len(windows) > 3 else 1
    if len(points) < minimum:
        return "silent", None
    if len(points) == 1 and len(spans) < 20:
        # A lone peak can cover just one side of a short edit.
        shifts = [_scan(speech, _bits(part, rate), int(LOCAL / RES), k)[1] for part in (spans[:6], spans[-6:])]
        if abs(shifts[0] - shifts[1]) > 2:
            return "contradicted", None
    slope, (b,) = _line(points)
    rate = ref + slope
    errors = [abs(p.shift - slope * p.t - b) for p in points]
    bad = sum(err > 0.25 for err in errors)
    if bad:
        cut = _cut_fit(spans, speech, points, ref, runner)
        if cut is not None:
            return "supported", cut
        if bad > max(1, int(len(points) * 0.15)):
            return "contradicted", None
    if abs(slope) > 0.01 or abs(b) > MAX_SHIFT:
        return "contradicted", None
    if not slope:
        b = round(b / RES) * RES
    rate, (b,) = _calibrate(spans, speech, [points], rate, [b])
    windows_used = 0 if rate == 1 and abs(b) < IN_TIME else len(points)
    return "supported", Fit(rate, b, lift, runner, windows_used)


def fit(spans: list[Span], speech: int, fps: float | None) -> Fit | None:
    """Keep current timing on silence or unresolved disagreement."""
    verdict, result = judged(spans, speech, fps)
    log.debug("subtitle timing evidence", extra={"verdict": verdict})
    return result


# ----- day 41: the onset fit (owner P0, bugs #3 and #50)
# 20 found tracks (19 of one series) were from 0.5 s to 8 s off, or from another episode, while marked "exact" or
# left as found. The overlap scan above abstained on them: subtitle lines last longer than the speech under them, so
# a long track's overlap barely changes within a second or two of the right place. What does change is where speech
# BEGINS. Each cue start is scored against the onset contrast at its time (speech just after minus speech just
# before). Each sixth of the track is pooled with ±1.5 s of play, so a slow drift still adds up, and the best lag is
# judged by how far it stands above all other lags (a robust z score). Measured on 75 production found tracks
# against a speech-recognition yardstick: docs/PLAY-NOW.md "Day 41".
ON_W = 6  # 0.6 s on each side of an onset
ON_REACH = 1500  # ±150 s, MAX_SHIFT in steps
ON_TOL = 15  # ±1.5 s of play per sixth
ON_PARTS = 6
ON_LOCAL = 50  # ±5 s around the global lag for one release cut
ON_MINSEG = 25  # cues on each side of a cut; a track needs twice this
ON_Z_FIT = 6.0  # the best lag stands out this far: a fit
ON_Z_NEAR = 3.3  # below Z_FIT, nothing within ±10 s even this far: another episode or language
ON_LIFT = 0.055  # ...unless the overlap scan still sees one (a sparse or partial track)
ON_STEP = 0.5  # a cut moves the clock at least this much, seconds
ON_T_MIN = 2.5  # each side prefers its own clock by this t statistic
ON_Z_SIDE = 4.0  # and its own peak stands out this far
ON_GAIN = 0.25  # a better split that fails those tests: leave it to the day-30 fit
ON_PREFER = 1.3  # another frame rate must beat rate 1 by this share
ON_BIAS = 0.2  # a cue starts about this long after speech does (median over the 54 tracks already in time)
ON_FINE = tuple(round(0.95 + 0.002 * i, 4) for i in range(55))  # the slope search: any rate from 0.95 to 1.058
ON_SLOPE_Z = 8.0  # a fine rate must stand out this far
ON_SLOPE_X = 1.5  # and this many times the best standard rate
ON_SLOPE_SPREAD = 1.5  # while its sixths agree within this many seconds


def _prefix(speech: int) -> list[int]:
    out = [0]
    for bit in bin(speech)[:1:-1]:
        out.append(out[-1] + (bit == "1"))
    return out


def _contrast(speech: int, pad: int) -> list[int]:
    """Speech in [t, t+W) minus speech in [t-W, t), with ``pad`` zeros each side."""
    c = _prefix(speech)
    n = len(c) - 1

    def at(t: int) -> int:
        return c[min(max(t, 0), n)]

    return [0] * pad + [at(t + ON_W) - 2 * at(t) + at(t - ON_W) for t in range(n)] + [0] * (pad + 1)


def _zpeak(curve: list[int], at: int, guard: int) -> float:
    rest = curve[:max(0, at - guard)] + curve[at + guard + 1:]
    if len(rest) < 20:
        return 0.0
    med = statistics.median(rest)
    mad = statistics.median([abs(x - med) for x in rest]) * 1.4826 + 1e-6
    return (curve[at] - med) / mad


def _maxfilter(v: list[int], r: int) -> list[int]:
    return [max(v[i - r:i + r + 1]) for i in range(r, len(v) - r)]


def _coarse(onsets: list[int], contrast: list[int], pad: int) -> tuple[int, float, float]:
    """(best lag in steps, its z score, the best z within ±10 s of no shift)."""
    span = ON_REACH + ON_TOL
    total = [0] * (2 * ON_REACH + 1)
    n = len(onsets)
    for p in range(ON_PARTS):
        acc = [0] * (2 * span + 1)
        for o in onsets[p * n // ON_PARTS:(p + 1) * n // ON_PARTS]:
            i = o + pad - span
            acc = list(map(add, acc, contrast[i:i + 2 * span + 1]))
        total = list(map(add, total, _maxfilter(acc, ON_TOL)))
    best = max(range(len(total)), key=total.__getitem__)
    guard = 2 * ON_TOL + 12
    near = max(range(ON_REACH - 100, ON_REACH + 101), key=total.__getitem__)
    return best - ON_REACH, _zpeak(total, best, guard), _zpeak(total, near, guard)


def _t(v: list[int]) -> float:
    if len(v) <= 2:
        return 0.0
    return sum(v) / len(v) / (statistics.pstdev(v) + 1e-6) * math.sqrt(len(v))


def _onsets(spans: list[Span], rate: float, limit: int) -> list[int]:
    return [min(max(round(rate * s / RES), 0), limit) for s, _ in spans]


def _onset(spans: list[Span], fps: float | None, contrast: list[int], pad: int, go: Callable[[], None]) -> tuple[
    Literal["wrong", "silent", "supported"], Fit | None, float
]:
    """The onset fit at the standard frame rates, with at most one release cut. Also returns the best z score."""
    limit = len(contrast) - 2 * pad - 1
    per = {}
    for a in ratios(fps):
        go()
        on = _onsets(spans, a, limit)
        per[a] = (on, *_coarse(on, contrast, pad))
    rate = 1.0
    for a, v in per.items():
        if v[2] > ON_PREFER * per[1.0][2] and v[2] > per[rate][2]:
            rate = a
    on, lag, z, near = per[rate]
    if z < ON_Z_FIT:
        return ("wrong" if near < ON_Z_NEAR else "silent"), None, z
    lo = lag - ON_LOCAL
    width = 2 * ON_LOCAL + 1
    rows = [contrast[o + pad + lo:o + pad + lo + width] for o in on]
    cum = [[0] * width]
    for row in rows:
        cum.append(list(map(add, cum[-1], row)))
    tot = cum[-1]
    one = max(range(width), key=tot.__getitem__)
    best = None
    for k in range(ON_MINSEG, len(on) - ON_MINSEG):
        left = cum[k]
        right = [x - y for x, y in zip(tot, left, strict=True)]
        score = max(left) + max(right)
        if best is None or score > best[0]:
            best = (score, k, left, right)
    if best is not None:
        score, k, left, right = best
        i, j = max(range(width), key=left.__getitem__), max(range(width), key=right.__getitem__)
        bl, br = (i + lo) * RES, (j + lo) * RES
        big = abs(bl - br) >= ON_STEP - 1e-6
        ok = (big and min(_t([r[i] - r[j] for r in rows[:k]]), _t([r[j] - r[i] for r in rows[k:]])) >= ON_T_MIN
              and min(_zpeak(left, i, 12), _zpeak(right, j, 12)) >= ON_Z_SIDE)
        if big and not ok and (score - tot[one]) / max(tot[one], 1e-6) >= ON_GAIN:
            return "silent", None, z
        if ok:
            return "supported", Fit(rate, bl - ON_BIAS, z, 0.0, ON_PARTS, spans[k][0], br - ON_BIAS), z
    return "supported", Fit(rate, (one + lo) * RES - ON_BIAS, z, 0.0, ON_PARTS), z


def _slope(spans: list[Span], contrast: list[int], pad: int, base: float, go: Callable[[], None]) -> Fit | None:
    """A steady drift no standard frame rate explains: a fine rate that stands out far above them, its sixths in
    agreement, refined by a line through the sixths' lags."""
    limit = len(contrast) - 2 * pad - 1
    best = None
    for a in ON_FINE:
        go()
        on = _onsets(spans, a, limit)
        lag, z, _ = _coarse(on, contrast, pad)
        if best is None or z > best[2]:
            best = (a, on, z, lag)
    rate, on, z, lag = best  # type: ignore[misc]
    if z < ON_SLOPE_Z or z < ON_SLOPE_X * base:
        return None
    n = len(on)
    parts = [on[p * n // ON_PARTS:(p + 1) * n // ON_PARTS] for p in range(ON_PARTS)]
    lags = []
    for part in parts:
        acc = [0] * (2 * ON_LOCAL + 1)
        for o in part:
            i = o + pad + lag - ON_LOCAL
            acc = list(map(add, acc, contrast[i:i + 2 * ON_LOCAL + 1]))
        lags.append((max(range(len(acc)), key=acc.__getitem__) - ON_LOCAL) * RES)
    if max(lags) - min(lags) > ON_SLOPE_SPREAD:
        return None
    ts = [sum(part) / max(1, len(part)) * RES for part in parts]
    mt, ml = sum(ts) / ON_PARTS, sum(lags) / ON_PARTS
    beta = sum((t - mt) * (x - ml) for t, x in zip(ts, lags, strict=True)) / max(sum((t - mt) ** 2 for t in ts), 1e-9)
    return Fit(rate * (1 + beta), lag * RES + ml - beta * mt - ON_BIAS, z, 0.0, ON_PARTS)


def _at(found: Fit, t: float) -> float:
    return found.a * t + (found.after if found.cut is not None and t >= found.cut else found.b)


def _sixths(spans: list[Span], found: Fit, contrast: list[int], pad: int) -> list[tuple[float, float]]:
    """Per sixth of the track moved by ``found``: (how far its pooled onset peak sits from where the fit puts it, net
    of ON_BIAS; that peak's z). A right fit leaves every clear peak near 0."""
    limit = len(contrast) - 2 * pad - 1
    on = [min(max(round(_at(found, s) / RES), 0), limit) for s, _ in spans]
    n, width, out = len(on), 2 * ON_LOCAL + 1, []
    for p in range(ON_PARTS):
        acc = [0] * width
        for o in on[p * n // ON_PARTS:(p + 1) * n // ON_PARTS]:
            i = o + pad - ON_LOCAL
            acc = list(map(add, acc, contrast[i:i + width]))
        j = max(range(width), key=acc.__getitem__)
        out.append(((j - ON_LOCAL) * RES - ON_BIAS, _zpeak(acc, j, 12)))
    return out


def _spread(rows: list[tuple[float, float]]) -> float:
    """How unevenly the clear sixths sit about their fit, with the one worst left out; inf below three clear."""
    clear = sorted(off for off, z in rows if z >= ON_Z_SIDE)
    return min(clear[-2] - clear[0], clear[-1] - clear[1]) if len(clear) >= 3 else math.inf


def judged(spans: list[Span], speech: int, fps: float | None, stop: Callable[[], bool] | None = None) -> tuple[
    Literal["silent", "contradicted", "supported", "wrong"], Fit | None
]:
    """Day 41: day 30's fit (``_verdict``) stays unless the onset fit (or a steady drift) holds in every sixth and
    moves some cue more than ON_STEP away from it, or day 30 abstained. "wrong": the track belongs to another episode
    or language (nothing near its own clock, nothing anywhere, and no day-30 fit). ``stop`` (the desk's M1) is asked
    between rates: the fit can take 10-19 s of CPU, so it ends with Deferred, changing nothing, once someone plays."""

    def go() -> None:
        if stop is not None and stop():
            raise Deferred("playback started")

    old = _verdict(spans, speech, fps)
    if (not ONSET or len(spans) < 2 * ON_MINSEG or not speech or len(spans) > 10000
            or max(e for _, e in spans) > 6 * 3600 or any(t < s for (s, _), (t, _) in itertools.pairwise(spans))):
        return old
    pad = ON_REACH + ON_TOL + ON_LOCAL + 10
    contrast = _contrast(speech, pad)
    verdict, found, z = _onset(spans, fps, contrast, pad, go)
    kept = old[1]

    def better(new: Fit | None) -> bool:
        if new is None:
            return False
        rows = _sixths(spans, new, contrast, pad)
        # Clear sixths more than ON_STEP off: one is forgiven (a cold open or a theme can mislead one sixth).
        if sum(z >= ON_Z_SIDE and abs(off) > ON_STEP for off, z in rows) >= 2:
            return False
        if kept is None:
            return True
        # Over day 30's fit only when it moves some cue more than ON_STEP AND lines the clear sixths up more evenly
        # (the spread, not the level: cue starts can lead speech by a steady amount, which neither fit should judge).
        return (max(abs(_at(new, s) - _at(kept, s)) for s, _ in spans) > ON_STEP
                and _spread(rows) + ON_STEP / 2 < _spread(_sixths(spans, kept, contrast, pad)))

    # A cut on another frame rate is left to day 30's anchors.
    if found is not None and found.a != 1.0 and found.cut is not None:
        verdict, found = "silent", None
    if better(found):
        return "supported", found
    if verdict != "supported" or kept is None:
        found = _slope(spans, contrast, pad, z, go)
        if better(found):
            return "supported", found
    if verdict == "wrong" and old[0] != "supported":
        lift = max(go() or _scan(speech, _bits(spans, a), int(MAX_SHIFT / RES))[0] for a in ratios(fps))
        if lift < ON_LIFT:
            return "wrong", None
    return old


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
    with publication:
        pending = _pending(srt)
        if pending is not None:
            return pending["record"] or {}
        return _read_record(srt)


def _read_record(srt: Path) -> dict[str, Any]:
    try:
        kept = json.loads(record_path(srt).read_text())
    except FileNotFoundError:
        return {}  # pre-record file
    except ValueError as exc:
        raise OSError("invalid subtitle timing record") from exc
    if not isinstance(kept, dict):
        raise OSError("invalid subtitle timing record")
    return kept


def note(srt: Path, **fields: Any) -> dict[str, Any]:
    if "fitted_at" in fields:
        fields["fit_version"] = version()  # includes failed reads recorded by the health sweep
    return _write_record(srt, record(srt) | fields)


def _write_record(srt: Path, kept: dict[str, Any]) -> dict[str, Any]:
    part = record_path(srt).with_suffix(".part")
    part.write_text(json.dumps(kept))
    part.replace(record_path(srt))
    return kept


# Find and the health worker run on different threads in the app. Serialize the short
# publication step only. Never hold this lock while probing, decoding or searching rates.
publication = threading.RLock()
Identity = tuple[int, int, int]


def identity(path: Path) -> Identity:
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_ctime_ns


class RecordError(OSError):
    """The live rename succeeded. Defer that inode if its record cannot be committed."""

    def __init__(self, cause: OSError, installed: Identity) -> None:
        super().__init__(str(cause))
        self.installed = installed


def _generation(path: Path) -> list[int]:
    # A rename changes ctime. These four fields survive the move from staging to live.
    st = path.stat()
    return [st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size]


def _pending(srt: Path) -> dict[str, Any] | None:
    try:
        intent = json.loads(srt.with_suffix(".sync.pending").read_text())
        if not isinstance(intent, dict):
            raise ValueError("bad publication")
        if not isinstance(intent["find"], bool) or not isinstance(intent["record"], dict | None):
            raise ValueError("bad publication")
        if intent["generation"] == _generation(srt):
            return intent
    except FileNotFoundError:
        pass
    except (ValueError, TypeError, KeyError) as exc:
        raise OSError("invalid pending subtitle publication") from exc
    return None


def _finish(srt: Path, intent: dict[str, Any]) -> dict[str, Any]:
    """Finish only after the playable rename. Each step can be repeated after an interruption."""
    if intent["find"]:
        srt.with_name(f"{srt.stem}.orig.srt").unlink(missing_ok=True)
    kept = intent["record"]
    if kept is None:
        record_path(srt).unlink(missing_ok=True)
    else:
        _write_record(srt, kept)
    srt.with_suffix(".sync.pending").unlink(missing_ok=True)
    return kept or {}


def install(srt: Path, part: Path, kept: dict[str, Any] | None, *, find: bool) -> dict[str, Any]:
    """Under publication, stage the intended metadata before committing the playable file.

    Until the rename, a failed Find cannot invalidate the old record or its backup. Afterwards
    the next sweep can finalize the matching metadata without another read of the soundtrack.
    """
    previous = _pending(srt)
    if previous is not None:
        _finish(srt, previous)
    intent = {"generation": _generation(part), "find": find, "record": kept}
    staged = srt.with_suffix(".sync.staging")
    staged.write_text(json.dumps(intent))
    staged.replace(srt.with_suffix(".sync.pending"))
    part.replace(srt)
    try:
        return _finish(srt, intent)
    except OSError as exc:
        raise RecordError(exc, identity(srt)) from exc


def failed(srt: Path, reason: str, expected: Identity) -> dict[str, Any]:
    """An unsuccessful retry says nothing about the previous alignment or a new Find."""
    with publication:
        if identity(srt) != expected:
            raise Changed(srt.name)
        if record(srt).get("status") == "aligned":
            return note(srt, fitted_at=time.time(), migration_error=reason)
        return note(srt, status="unverified", fitted_at=time.time(), why=reason)


def needs_fit(srt: Path) -> bool:
    """A new non-exact find, a pre-record file, or a legacy fit eligible for one cut check."""
    with publication:
        return _pending(srt) is not None or _eligible(srt, _read_record(srt))


def _eligible(srt: Path, kept: dict[str, Any]) -> bool:
    if kept.get("exact") or "fit_version" in kept:
        return False
    if "fitted_at" not in kept:
        return True
    if kept.get("why"):
        return False
    # One retry for old inconclusive scans and slight stretches that may have smeared a release cut.
    rate = kept.get("a")
    return kept.get("status") == "unverified" or (
        isinstance(rate, int | float) and 0 < abs(rate - 1) <= 0.005
        and srt.with_name(f"{srt.stem}.orig.srt").exists()
    )


class Changed(RuntimeError):
    """Round 4 (the desk): the found file changed while it was being fitted (a new Find): left to the next pass."""


# The desk's round 1: a language whose track was withheld more than REFILLS times rests for REST before Find fetches
# another (each fetch costs a download of the daily quota).
REFILLS = 2
REST = 7 * 86400.0


def rejected(srt: Path) -> dict[str, Any]:
    """Day 41: the downloads withheld for this language (``withhold``): provider ids and sha256 of their bytes, how
    many were withheld and when the last was. A list from another ``fit_version`` starts clean (M2)."""
    try:
        kept = json.loads(srt.with_name(f"{srt.stem}.rejected.json").read_text())
    except (OSError, ValueError):
        kept = {}
    if not isinstance(kept, dict) or kept.get("fit_version") != version():
        kept = {}
    out: dict[str, Any] = {k: [str(x) for x in kept.get(k) or [] if isinstance(x, str)] for k in ("refs", "sha256")}
    for k in ("withheld", "at"):
        out[k] = kept[k] if isinstance(kept.get(k), int | float) else 0
    return out


def resting(seen: dict[str, Any]) -> bool:
    """Find leaves the language alone: withheld more than REFILLS times, the last less than REST ago."""
    return seen.get("withheld", 0) > REFILLS and time.time() - seen.get("at", 0) < REST


def withhold(srt: Path, bodies: Iterable[bytes | None], kept: dict[str, Any], fd: int | None = None) -> dict[str, Any]:
    """Day 41, under publication: ``srt`` is from another episode or language. Never served again: it moves aside
    to ``<code>.wrong.<sha8>.srt``, its download is remembered so Find takes the next one, and the language becomes a
    gap the health sweep fills (or says plainly that nothing fits)."""
    from app import subfinder

    mine = fd is None
    if fd is None:
        fd = os.open(srt.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        seen = rejected(srt)
        refs = [*seen["refs"], *([str(kept["ref"])] if kept.get("ref") else [])]
        sums = [hashlib.sha256(b).hexdigest() for b in bodies if b is not None]
        listed = {"refs": sorted(set(refs)), "sha256": sorted({*seen["sha256"], *sums}), "fit_version": version(),
                  "withheld": seen["withheld"] + 1, "at": time.time()}
        subfinder.replace_bytes(fd, f"{srt.stem}.rejected.json", json.dumps(listed).encode())
        # M2: each withheld track keeps its own name (a second one in the language never overwrites the first)
        os.replace(srt.name, f"{srt.stem}.wrong.{(sums or ['0' * 8])[0][:8]}.srt", src_dir_fd=fd, dst_dir_fd=fd)
        subfinder.replace_bytes(fd, record_path(srt).name, json.dumps(kept).encode())
    finally:
        if mine:
            os.close(fd)
    log.info("subtitle withheld", extra={"refs": len(listed["refs"]), "cpu_s": kept.get("cpu_s")})
    return kept


def align(path: Path, srt: Path, facts: dict[str, Any] | None = None,
          stop: Callable[[], bool] | None = None, expected: Identity | None = None) -> dict[str, Any]:
    """Fit ``srt`` (a found ``<code>.srt``) to the speech of ``path`` once, rewriting it when a fit stands out.
    Returns its record: ``status`` "aligned" (with ``a``, ``b``) or "unverified" (nothing stood out; left as found).
    Blocking; raises health.CheckFailed when the file can't be read, Deferred when ``stop`` stopped the read, and
    Changed when ``srt`` was replaced meanwhile (never overwritten with a fit of the one it replaced)."""
    began = time.monotonic()
    with publication:
        stamp = identity(srt)
        if expected is not None and stamp != expected:
            raise Changed(srt.name)
        pending = _pending(srt)
        if pending is not None:
            return _finish(srt, pending)
        # Eligibility can change while the sweep waits for playback to stop.
        kept = _read_record(srt)
        if not _eligible(srt, kept):
            return kept
        original = srt.with_name(f"{srt.stem}.orig.srt")
        live = srt.read_bytes()
        previous = kept.get("status") == "aligned"
        backup = original.read_bytes() if original.exists() else None
    facts = facts or probe(path)
    # Before atomic backups, a crash could leave only a prefix. Timing is the only permitted
    # difference. Recover a known short copy from the intact source, never from a prior retiming.
    if backup is not None and _TIME.sub(b"#", backup) != _TIME.sub(b"#", live):
        if previous or not live.startswith(backup):
            return failed(srt, "incomplete original", stamp)
        backup = None
    body = live if backup is None else backup
    track = _soundtrack(facts.get("audio") or [], srt.stem)
    if track is None:
        return failed(srt, "no soundtrack", stamp)
    steps, cpu = speech(path, track, stop)
    if identity(srt) != stamp:
        raise Changed(srt.name)
    begin_fit = time.process_time()
    verdict, found = judged(cues(body), steps, facts.get("fps"), stop)
    if verdict == "wrong":
        cpu += time.process_time() - begin_fit
        with publication:
            if identity(srt) != stamp:
                raise Changed(srt.name)
            return withhold(srt, (live, backup), kept | {
                "status": "wrong", "fitted_at": time.time(), "fit_version": version(), "cpu_s": round(cpu, 1)})
    candidate = _retime(body, found) if found else None
    installed = candidate == live and backup is not None
    before = cues(live)
    after = cues(candidate) if candidate is not None else []
    tolerance = IN_TIME - 1e-6 if found and found.a == 1 and found.cut is None else RES + 1e-6
    in_time = found is not None and len(after) == len(before) and all(
        abs(x - y) <= tolerance for old, new in zip(before, after, strict=True) for x, y in zip(old, new, strict=True)
    )
    publish = installed or (not in_time and len(after) == len(before) and bool(after))
    cpu += time.process_time() - begin_fit
    with publication:
        # Validate even for metadata-only outcomes. Find must not interleave between
        # this check, the playable rename and the final record rename.
        if identity(srt) != stamp:
            raise Changed(srt.name)
        if not publish or found is None or candidate is None:
            if previous:
                kept = note(srt, fitted_at=time.time(), cpu_s=round(cpu, 1))
            elif in_time and found is not None:
                kept = note(srt, status="aligned", a=1.0, b=0.0, lift=round(found.lift, 4), windows=found.windows,
                            fitted_at=time.time(), cpu_s=round(cpu, 1), in_time=True)
            else:
                kept = note(srt, status="unverified", fitted_at=time.time(), cpu_s=round(cpu, 1))
        else:
            kept = kept | {
                "status": "aligned", "a": round(found.a, 6), "b": round(found.b, 3), "lift": round(found.lift, 4),
                "runner_up": round(found.runner_up, 4), "windows": found.windows, "cut": found.cut,
                "after": round(found.after, 3) if found.cut is not None else None,
                "fitted_at": time.time(), "fit_version": version(), "cpu_s": round(cpu, 1),
            }
            if installed:
                _write_record(srt, kept)
            else:
                part = srt.with_suffix(".fit.part")
                part.write_bytes(candidate)
                if backup is None:
                    staged = original.with_suffix(".part")
                    staged.write_bytes(body)
                    staged.replace(original)
                install(srt, part, kept, find=False)
    log.info("subtitle fitted", extra={"status": kept["status"], "a": kept.get("a"), "b": kept.get("b"),
                                       "cpu_s": kept.get("cpu_s"), "seconds": round(time.monotonic() - began, 1)})
    return kept
