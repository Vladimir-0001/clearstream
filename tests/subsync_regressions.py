"""Extended release probes. Run with test_subsync_cut.py as documented in PLAY-NOW.md."""

import random
from pathlib import Path

import pytest

from app import subsync
from tests.test_d30_subs_r3 import _cues, _speech
from tests.test_subsync_cut import _check_matrix, _check_separated_music, _publish


@pytest.mark.parametrize("count", [75, 120, 200])
@pytest.mark.parametrize("real", [0, 5])
@pytest.mark.parametrize("seed", range(250))
def test_music_controls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int, real: int, seed: int) -> None:
    spans = _cues(12, 1400)
    voice = spans[:len(spans) * 2 // 3]
    rng = random.Random(seed)  # noqa: S311 - synthetic music
    music = [(t, t + rng.uniform(0.5, 3)) for t in (rng.uniform(voice[-1][1], spans[-1][1]) for _ in range(count))]
    steps = subsync._bits(voice + music + rng.sample(spans[len(voice):], real))
    kept, result = _publish(tmp_path, monkeypatch, spans, steps)
    assert result == spans, kept


@pytest.mark.parametrize("seed", [1, 12, 19, 32])
@pytest.mark.parametrize("ppm", [250, 350, 450, 500, 600, 800, 1300, 1900, 3400, 5000])
@pytest.mark.parametrize("sign", [-1, 1])
def test_centered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int, ppm: int, sign: int) -> None:
    spans = _cues(seed, 3600)
    d = sign * ppm / 1_000_000
    spoken = [(s + (s - 1800) * d, e + (e - 1800) * d) for s, e in spans]
    kept, result = _publish(tmp_path, monkeypatch, spans, _speech(spoken, noise=0))
    assert kept.get("cut") is None
    assert max(abs(s - t) for (s, _), (t, _) in zip(result, spoken, strict=True)) < 0.3, kept


@pytest.mark.parametrize("origin", [900, 1350, 1550, 2000, 2250, 2700])
@pytest.mark.parametrize("ppm", [-450, -350, -250, 250, 350, 450])
@pytest.mark.parametrize("noise", [0, 0.25])
def test_crossing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, origin: int, ppm: int, noise: float) -> None:
    spans = _cues(12, 3600)
    d = ppm / 1_000_000
    spoken = [(s + (s - origin) * d, e + (e - origin) * d) for s, e in spans]
    kept, result = _publish(tmp_path, monkeypatch, spans, _speech(spoken, seed=11, noise=noise))
    assert kept.get("cut") is None
    assert max(abs(s - t) for (s, _), (t, _) in zip(result, spoken, strict=True)) < 0.3, kept


@pytest.mark.parametrize("ppm", [0, -100, 100, -250, 250, -450, 450])
def test_step_and_drift(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ppm: int) -> None:
    spans = _cues(12, 1400)
    d = ppm / 1_000_000
    spoken = [(s * (1 + d) + b, e * (1 + d) + b) for s, e in spans for b in [(1.4 if s >= 700 else 0) - d * 700]]
    kept, result = _publish(tmp_path, monkeypatch, spans, _speech(spoken, noise=0))
    assert kept.get("cut") == 706.958
    assert max(abs(s - t) for (s, _), (t, _) in zip(result, spoken, strict=True)) < 0.2


@pytest.mark.parametrize("ppm,b", [(1700, -0.55), (-1700, 0.55), (0, 0)])
@pytest.mark.parametrize("fraction", [0, 0.1, 0.25, 0.4, 0.61, 0.75, 0.9])
def test_edit_position(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ppm: int, b: float, fraction: float) -> None:
    spans = _cues(37, 1050)
    a = 1 + ppm / 1_000_000
    index = int(len(spans) * fraction)
    spoken = [(a * s + shift, a * e + shift) for i, (s, e) in enumerate(spans)
              for shift in [b + (1.3 if index and i >= index else 0)]]
    kept, result = _publish(tmp_path, monkeypatch, spans, _speech(spoken, noise=0))
    assert kept.get("cut") == (spans[index][0] if fraction else None)
    assert max(abs(s - t) for (s, _), (t, _) in zip(result, spoken, strict=True)) < 0.1


@pytest.mark.parametrize("minutes", [5, 10, 22, 45, 60])
@pytest.mark.parametrize("ppm", [0, 450, -450, 1000, -1000, 2200, -2200])
@pytest.mark.parametrize("centred", [True, False])
@pytest.mark.parametrize("jump", [0, 1.3])
@pytest.mark.parametrize("seed", [1, 12])
@pytest.mark.parametrize("section", ["head", "middle", "tail"])
def test_music_matrix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minutes: int, ppm: int, centred: bool,
                      jump: float, seed: int, section: str) -> None:
    _check_matrix(tmp_path, monkeypatch, minutes, ppm, centred, jump, seed, section)


@pytest.mark.parametrize("seed", [1, 12, 19, 32])
@pytest.mark.parametrize("ppm", [250, 350, 450, 500, 600, 800, 1300, 1900, 3400, 5000])
@pytest.mark.parametrize("sign", [-1, 1])
def test_offset_control(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int, ppm: int, sign: int) -> None:
    spans = _cues(seed, 3600)
    a = 1 + sign * ppm / 1_000_000
    spoken = [(s * a + 1, e * a + 1) for s, e in spans]
    kept, result = _publish(tmp_path, monkeypatch, spans, _speech(spoken, noise=0))
    assert kept.get("cut") is None
    assert max(abs(s - t) for (s, _), (t, _) in zip(result, spoken, strict=True)) < 0.3, kept


@pytest.mark.parametrize("count", [19, 119, 120])
def test_count_control(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int) -> None:
    spans = _cues(12, 1400)[:count]
    spoken = [(s + d, e + d) for i, (s, e) in enumerate(spans) for d in [1 if i < count // 2 else 2.4]]
    kept, result = _publish(tmp_path, monkeypatch, spans, subsync._bits(spoken))
    if count == 19:
        assert kept["status"] == "unverified" and result == spans
    else:
        assert kept["cut"] == spans[count // 2][0]
        assert max(abs(s - t) for (s, _), (t, _) in zip(result, spoken, strict=True)) < 0.1


def test_order_control() -> None:
    spans = _cues(12, 1400)
    spoken = [(s + d, e + d) for s, e in spans for d in [1 if s < 780 else 2.4]]
    found = subsync.fit(spans[::-1], subsync._bits(spoken), None)
    assert found is None or found.cut is None
    assert subsync.fit(spans, 0, None) is None


def test_migration_control(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    subsync.record_path(tmp_path / "en.srt").write_text('{"status":"unverified","fitted_at":1}')
    _check_separated_music(tmp_path, monkeypatch, 1200, 32)
