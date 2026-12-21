"""Release checks for local speech evidence. Every row goes through align and reads the saved SRT."""

import json
import random
from pathlib import Path

import pytest

from app import subsync
from tests.test_d30_subs_r3 import FPS, _cues, _speech, _srt
from tests.test_subsync_cut import FACTS, _publish


def _bursts(seed, count, start, end):
    rng = random.Random(seed)  # noqa: S311 - reproducible audio fixtures
    return [(x, x + rng.uniform(0.5, 3)) for x in (rng.uniform(start, end) for _ in range(count))]


def _cases():
    for keep, tail in ((33, 3), (33, 6), (30, 10), (30, 14), (30, 20), (40, 20)):
        for seed in range(501, 531):
            src = _cues(53, 1400)[:keep + tail]
            voice = src[:keep]
            spans = voice + [(s + 900, e + 900) for s, e in src[keep:]]
            music = _bursts(seed, 2 * tail, voice[-1][1] + 900, spans[-1][1])
            yield "A", spans, subsync._bits(voice + music), spans
    # Family B is the 44 test_separated_music rows in test_subsync_cut.
    for cs in (53, 117):
        spans = _cues(cs, 1400)
        for third in range(3):
            lo, hi = third * len(spans) // 3, (third + 1) * len(spans) // 3
            for n in (75, 120, 200):
                for real in (0, 5):
                    keep = set(random.Random(178 + third).sample(range(lo, hi), real))  # noqa: S311
                    voice = [c for i, c in enumerate(spans) if not lo <= i < hi or i in keep]
                    music = _bursts(654 + third, n, spans[lo][0], spans[hi - 1][1])
                    yield "C", spans, subsync._bits(voice + music), spans
            truth = [(s + 1.8, e + 1.8) for s, e in spans]
            for miss in (18, 22, 26):
                for mus in (0, 8):
                    heard = truth[:lo] + truth[lo + miss:] + _bursts(900 + third, mus, 0, truth[-1][1])
                    yield "D", spans, subsync._bits(heard), truth
        for n in (12, 16, 20, 24, 30, 36, 48, 60, 120, 180):
            for ss in (713, 751, 795):
                truth = [(s + 1.8, e + 1.8) for s, e in spans[:n]]
                yield "E", spans[:n], _speech(truth, ss), truth
                yield "E0", spans[:n], _speech(spans[:n], ss), spans[:n]
        for dur in (150, 230, 300, 600, 1200, 3600, 7200):
            src = _cues(cs, dur)
            for sign in (1, -1):
                a, b = 1 + sign * 250e-6, sign * 0.2
                truth = [(a * s + b, a * e + b) for s, e in src]
                yield "G", src, _speech(truth, 347, 0), truth
        src = _cues(cs, 3600)
        for sign in (1, -1):
            for ppm in (250, 350, 450, 500, 600, 800, 1300, 1900, 3400, 5000):
                d = sign * ppm / 1e6
                for b in (-1800 * d, 1.0):
                    truth = [((1 + d) * s + b, (1 + d) * e + b) for s, e in src]
                    yield "H", src, _speech(truth, 347, 0), truth
                if ppm <= 450:
                    for cross in (900, 1350, 1550, 2000, 2250, 2700):
                        for noise in (0, 0.25):
                            truth = [((1 + d) * s - d * cross, (1 + d) * e - d * cross) for s, e in src]
                            yield "I", src, _speech(truth, 657, noise), truth
    for cs, lo, hi in ((7, 315, 433), (53, 307, 421)):
        film = _cues(cs, 7000)
        sub = [((s - 15.8) * FPS / 25, (e - 15.8) * FPS / 25) for s, e in film]
        yield "D2", sub, subsync._bits(film[:lo] + film[hi:]), film
    for cs, other in ((53, 117), (117, 53), (7, 12), (12, 7)):
        spans = _cues(cs, 3000)
        for ss in range(1, 11):
            yield "J", spans, _speech(spans, ss), spans
            if ss <= 5:
                yield "J2", spans, _speech(_cues(other, 3000), ss), spans


def _edits(fraction):
    for cs in (53, 117):
        if fraction == "K":
            spans = _cues(cs, 1400)
            truth = [(s + b, e + b) for i, (s, e) in enumerate(spans) for b in [1 if i < len(spans) // 2 else 2.4]]
            for ss in range(661, 681):
                yield spans, _speech(truth, ss), truth
        else:
            spans = _cues(cs, 1050)
            for ppm, b in ((0, 0), (1700, -0.55), (-1700, 0.55)):
                a = 1 + ppm / 1e6
                j = int(len(spans) * fraction) if fraction else len(spans)
                truth = [(a * s + delta, a * e + delta) for i, (s, e) in enumerate(spans)
                         for delta in [b + (1.3 if i >= j else 0)]]
                yield spans, _speech(truth, 347, 0), truth


def _misses(folder, monkeypatch, spans, steps, truth):
    folder.mkdir()
    kept, out = _publish(folder, monkeypatch, spans, steps)
    if spans == truth:
        assert out == subsync.cues(_srt(spans)), kept
    return sum(abs(o[0] - t[0]) > 0.300001 for o, t in zip(out, truth, strict=True))


def test_anchors(tmp_path, monkeypatch):
    counts = {}
    for i, (family, spans, steps, truth) in enumerate(_cases()):
        missed = _misses(tmp_path / str(i), monkeypatch, spans, steps, truth)
        row = counts.setdefault(family, [0, 0, 0])
        row[0] += 1
        row[1] += int(bool(missed))
        row[2] += missed
    print(counts)
    assert all(bad <= (2 if family == "E" else 0) for family, (_, bad, _) in counts.items()), counts


@pytest.mark.parametrize("fraction,limit", [
    (0, 0), (0.05, 39), (0.1, 81), (0.25, 250), (0.4, 0), (0.61, 0), (0.75, 352), (0.9, 335), (0.95, 45), ("K", 3334),
])
def test_edits(tmp_path, monkeypatch, fraction, limit):
    misses = [_misses(tmp_path / str(i), monkeypatch, *case) for i, case in enumerate(_edits(fraction))]
    print(fraction, misses)
    assert sum(misses) <= limit


def test_withheld_tail_keeps_saved_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = _cues(53, 1400)[:36]
    spans = src[:33] + [(s + 900, e + 900) for s, e in src[33:]]
    for i, music in enumerate([_bursts(505, 6, src[32][1] + 900, spans[-1][1]), []]):
        folder = tmp_path / str(i)
        folder.mkdir()
        path = folder / "en.srt"
        path.write_bytes(_srt(spans))
        subsync.record_path(path).write_text(json.dumps({"status": "unverified", "fitted_at": 1}))
        monkeypatch.setattr(subsync, "speech", lambda *args, m=music: (subsync._bits(src[:33] + m), 1))
        subsync.align(folder / "film.mkv", path, FACTS)
        assert path.read_bytes() == _srt(spans)
