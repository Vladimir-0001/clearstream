"""Synthetic ground-truth tests for the offline Skip Intro prototype (scripts/intro_match.py).

Every test builds deterministic synthetic audio with known intro start/end timestamps
(no real library files, no downloads, no app/UI activation). Exercises ffmpeg's raw
Chromaprint muxer end-to-end across:
- variable-length cold opens + shared opening theme (including 0 s cold open and lossy AAC)
- partial seasons (3 matching episodes + 1 no-intro episode)
- adjacent 2-episode recap trimmed by 3-episode conservative intersection
- unrelated episode audio, single pair coincidences, and <3 episode seasons
- silence, embedded silent gaps, and sustained pure tones
- ambiguous repeats (same theme twice per episode, competing themes at varying/equal lags)
- opening window cap and CLI JSON/human/error interfaces
- short-theme recovery (~11-16 s themes the 15 s standard floor misses) and its negative
  controls: stingers, idents, unrelated audio, partial/2-episode support, repeats, competing
  short themes, short recaps, tones and silence
- short recap shared by only some episodes beside a short theme: the pair match is cut back to
  the third-episode-proven theme (before/after, 3-4 episodes, AAC), with recap negatives
- quorum recap (recap beside the theme in 3 of 4 / 4 of 5 episodes): standard-pass trim and the
  short-theme overmark check, with fail-before via standard_partial_trim=False, true long themes,
  specials, an ambiguous witness, negatives, and the cut-theme narrowing tradeoff
- shared-prefix abstention: [recap, theme] x3 + [recap only] (short and long recaps) and the
  indistinguishable [theme, extra] x3 + [theme] controls reject as ambiguous_partial_segment
"""

from __future__ import annotations

import array
import importlib.util
import json
import math
import random
import shutil
import subprocess
import sys
import wave
from pathlib import Path
from typing import Any

import pytest

NAS = Path(__file__).resolve().parents[1]
SCRIPT_PATH = NAS / "scripts" / "intro_match.py"

SR = 11025
NOTES_HZ = (
    196.00,
    220.00,
    246.94,
    261.63,
    293.66,
    329.63,
    349.23,
    392.00,
    440.00,
    493.88,
    523.25,
    587.33,
    659.25,
)


def _load_intro_match() -> Any:
    spec = importlib.util.spec_from_file_location("intro_match_mod", SCRIPT_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


intro_match = _load_intro_match()


def _ffmpeg_has_chromaprint() -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    proc = subprocess.run(  # noqa: S603 - explicit argv
        [ffmpeg, "-hide_banner", "-muxers"],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0 and "chromaprint" in proc.stdout


pytestmark = pytest.mark.skipif(
    not _ffmpeg_has_chromaprint(),
    reason="ffmpeg with chromaprint muxer is required for intro_match tests",
)


def _build_chord_cells() -> tuple[array.array, ...]:
    """Precompute 24 rich 0.35 s harmonic dyad cells once (~0.08 s) for fast synthetic tracks."""
    seg_len = int(0.35 * SR)
    two_pi_over_sr = (2.0 * math.pi) / SR
    inv_seg = math.pi / seg_len
    cells: list[array.array] = []
    for idx in range(24):
        root = NOTES_HZ[idx % len(NOTES_HZ)]
        partner = NOTES_HZ[(idx * 5 + 3) % len(NOTES_HZ)]
        w0 = root * 0.5 * two_pi_over_sr
        w1 = root * two_pi_over_sr
        w2 = partner * 1.5 * two_pi_over_sr
        w3 = root * 2.0 * two_pi_over_sr
        cell = array.array("h", [0]) * seg_len
        for i in range(seg_len):
            env = math.sin(i * inv_seg) ** 0.35
            val = (
                0.38 * math.sin(i * w0)
                + 0.32 * math.sin(i * w1)
                + 0.18 * math.sin(i * w2)
                + 0.12 * math.sin(i * w3)
            ) * env
            cell[i] = int(max(-1.0, min(1.0, val)) * 28000)
        cells.append(cell)
    return tuple(cells)


_CHORD_CELLS: tuple[array.array, ...] | None = None


def _synth_music(seed: int, duration_s: float) -> array.array:
    """Synthesize deterministic broadband chord/melody audio rich in Chromaprint chroma."""
    global _CHORD_CELLS
    if _CHORD_CELLS is None:
        _CHORD_CELLS = _build_chord_cells()
    rng = random.Random(seed)  # noqa: S311 - deterministic synthetic test audio
    total = round(duration_s * SR)
    out = array.array("h")
    while len(out) < total:
        out.extend(rng.choice(_CHORD_CELLS))
    del out[total:]
    return out


def _synth_silence(duration_s: float) -> array.array:
    return array.array("h", [0]) * round(duration_s * SR)


def _synth_pure_tone(freq_hz: float, duration_s: float) -> array.array:
    total = round(duration_s * SR)
    step = (2.0 * math.pi * freq_hz) / SR
    return array.array("h", (int(math.sin(i * step) * 20000) for i in range(total)))


def _concat(*chunks: array.array) -> array.array:
    merged = array.array("h")
    for chunk in chunks:
        merged.extend(chunk)
    return merged


def _scale_and_noise(samples: array.array, *, gain: float, noise: float = 0.0, seed: int = 999) -> array.array:
    rng = random.Random(seed)  # noqa: S311 - deterministic synthetic test audio
    n_amp = int(noise * 28000)
    if n_amp > 0:
        return array.array(
            "h",
            (max(-32767, min(32767, int(s * gain) + rng.randint(-n_amp, n_amp))) for s in samples),
        )
    return array.array("h", (max(-32767, min(32767, int(s * gain))) for s in samples))


def _write_wav(path: Path, samples: array.array) -> Path:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(samples.tobytes())
    return path


@pytest.fixture(scope="module")
def audio_bank() -> dict[str, array.array]:
    """Pre-synthesize reusable deterministic musical building blocks once per module."""
    return {
        "theme_a": _synth_music(42, 22.0),
        "theme_b": _synth_music(142, 22.0),
        "stinger": _synth_music(77, 5.0),
        "short_theme": _synth_music(512, 12.0),
        "short_theme_b": _synth_music(612, 12.0),
        "ident": _synth_music(707, 7.0),
        "recap": _synth_music(88, 12.0),
        "cold_1": _synth_music(101, 6.0),
        "cold_2": _synth_music(102, 16.0),
        "cold_3": _synth_music(103, 27.0),
        "cold_4": _synth_music(104, 11.0),
        "body_1": _synth_music(201, 20.0),
        "body_2": _synth_music(202, 20.0),
        "body_3": _synth_music(203, 20.0),
        "body_4": _synth_music(204, 20.0),
        "uniq_1": _synth_music(301, 55.0),
        "uniq_2": _synth_music(302, 55.0),
        "uniq_3": _synth_music(303, 55.0),
        "uniq_4": _synth_music(304, 55.0),
    }


def _assert_conservative_bounds(marker: Any, true_start: float, true_end: float) -> None:
    """Conservative invariant: never starts before the intro, never ends after it, yet stays tight."""
    assert marker.start_s >= true_start, f"{marker.episode_id}: start {marker.start_s:.2f}s < true {true_start:.2f}s"
    assert marker.end_s <= true_end, f"{marker.episode_id}: end {marker.end_s:.2f}s > true {true_end:.2f}s"
    assert marker.start_s <= true_start + 2.2, (
        f"{marker.episode_id}: start {marker.start_s:.2f}s drifted too far inside {true_start:.2f}s"
    )
    assert marker.end_s >= true_end - 2.2, (
        f"{marker.episode_id}: end {marker.end_s:.2f}s drifted too far inside {true_end:.2f}s"
    )


def test_variable_cold_opens_and_shared_theme(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """Four episodes with 0 s, 6 s, 16 s, and 27 s cold opens + shared 22 s theme."""
    theme = audio_bank["theme_a"]
    truth = {
        "s01e01.wav": (0.0, 22.0),
        "s01e02.wav": (6.0, 28.0),
        "s01e03.wav": (16.0, 38.0),
        "s01e04.wav": (27.0, 49.0),
    }
    paths = [
        _write_wav(tmp_path / "s01e01.wav", _concat(theme, audio_bank["body_1"])),
        _write_wav(tmp_path / "s01e02.wav", _concat(audio_bank["cold_1"], theme, audio_bank["body_2"])),
        _write_wav(tmp_path / "s01e03.wav", _concat(audio_bank["cold_2"], theme, audio_bank["body_3"])),
        _write_wav(tmp_path / "s01e04.wav", _concat(audio_bank["cold_3"], theme, audio_bank["body_4"])),
    ]

    result = intro_match.analyze_episodes(paths)
    assert result.status == "matched"
    assert result.reason == "ok"
    assert set(result.markers) == set(truth)
    assert result.skipped == {}

    for ep_name, (true_start, true_end) in truth.items():
        marker = result.markers[ep_name]
        _assert_conservative_bounds(marker, true_start, true_end)
        assert marker.support_count == 4
        assert marker.mean_bit_error <= 4.0
        assert marker.confidence >= 0.75

    # Relative inter-episode offsets should match ground truth closely.
    base = result.markers["s01e01.wav"].start_s
    for ep_name, (true_start, _true_end) in truth.items():
        offset = result.markers[ep_name].start_s - base
        assert abs(offset - true_start) <= 0.6, f"{ep_name}: offset {offset:.2f}s vs expected {true_start:.2f}s"


def test_lossy_aac_reencode_gain_and_noise(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """Matches cleanly across WAV + lossy AAC re-encodes with gain changes and light noise."""
    theme = audio_bank["theme_a"]
    e1 = _write_wav(tmp_path / "ep1.wav", _concat(audio_bank["cold_1"], theme, audio_bank["body_1"]))
    e2_wav = _write_wav(
        tmp_path / "ep2_src.wav",
        _concat(audio_bank["cold_2"], _scale_and_noise(theme, gain=0.65), audio_bank["body_2"]),
    )
    e3_wav = _write_wav(
        tmp_path / "ep3_src.wav",
        _concat(audio_bank["cold_4"], _scale_and_noise(theme, gain=0.85, noise=0.025, seed=77), audio_bank["body_3"]),
    )

    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    e2_m4a = tmp_path / "ep2.m4a"
    e3_m4a = tmp_path / "ep3.m4a"
    subprocess.run(  # noqa: S603 - explicit argv
        [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-i", str(e2_wav), "-c:a", "aac", "-b:a", "96k", str(e2_m4a)],
        check=True,
    )
    subprocess.run(  # noqa: S603 - explicit argv
        [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-i", str(e3_wav), "-c:a", "aac", "-b:a", "64k", str(e3_m4a)],
        check=True,
    )

    result = intro_match.analyze_episodes([e1, e2_m4a, e3_m4a])
    assert result.status == "matched"
    assert set(result.markers) == {"ep1.wav", "ep2.m4a", "ep3.m4a"}
    _assert_conservative_bounds(result.markers["ep1.wav"], 6.0, 28.0)
    _assert_conservative_bounds(result.markers["ep2.m4a"], 16.0, 38.0)
    _assert_conservative_bounds(result.markers["ep3.m4a"], 11.0, 33.0)


def test_partial_season_skips_episode_without_theme(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """Three episodes share the theme while a fourth special has no intro and gets no marker."""
    theme = audio_bank["theme_a"]
    paths = [
        _write_wav(tmp_path / "ep1.wav", _concat(audio_bank["cold_1"], theme, audio_bank["body_1"])),
        _write_wav(tmp_path / "ep2.wav", _concat(audio_bank["cold_2"], theme, audio_bank["body_2"])),
        _write_wav(tmp_path / "ep3.wav", _concat(audio_bank["cold_4"], theme, audio_bank["body_3"])),
        _write_wav(tmp_path / "ep4_special.wav", audio_bank["uniq_4"]),
    ]

    result = intro_match.analyze_episodes(paths)
    assert result.status == "matched"
    assert set(result.markers) == {"ep1.wav", "ep2.wav", "ep3.wav"}
    assert result.skipped == {"ep4_special.wav": "no_consensus_match"}
    _assert_conservative_bounds(result.markers["ep1.wav"], 6.0, 28.0)
    _assert_conservative_bounds(result.markers["ep2.wav"], 16.0, 38.0)
    _assert_conservative_bounds(result.markers["ep3.wav"], 11.0, 33.0)


def test_conservative_intersection_trims_two_episode_adjacent_recap(
    tmp_path: Path, audio_bank: dict[str, array.array]
) -> None:
    """Ep1 and Ep2 share a 12 s recap directly before the 22 s theme; Ep3 has only the theme."""
    recap = audio_bank["recap"]
    theme = audio_bank["theme_a"]
    paths = [
        _write_wav(tmp_path / "ep1.wav", _concat(audio_bank["cold_1"], recap, theme, audio_bank["body_1"])),
        _write_wav(tmp_path / "ep2.wav", _concat(audio_bank["cold_4"], recap, theme, audio_bank["body_2"])),
        _write_wav(tmp_path / "ep3.wav", _concat(audio_bank["cold_2"], theme, audio_bank["body_3"])),
    ]

    result = intro_match.analyze_episodes(paths)
    assert result.status == "matched"
    assert set(result.markers) == {"ep1.wav", "ep2.wav", "ep3.wav"}
    # Ep1: 6s cold + 12s recap -> theme starts at 18s, ends at 40s (recap must NOT be skipped!).
    _assert_conservative_bounds(result.markers["ep1.wav"], 18.0, 40.0)
    # Ep2: 11s cold + 12s recap -> theme starts at 23s, ends at 45s.
    _assert_conservative_bounds(result.markers["ep2.wav"], 23.0, 45.0)
    # Ep3: 16s cold -> theme starts at 16s, ends at 38s.
    _assert_conservative_bounds(result.markers["ep3.wav"], 16.0, 38.0)


def test_different_episode_audio_rejected(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """Four unrelated episodes produce zero markers."""
    paths = [
        _write_wav(tmp_path / f"ep{i}.wav", audio_bank[f"uniq_{i}"])
        for i in range(1, 5)
    ]

    result = intro_match.analyze_episodes(paths)
    assert result.status == "rejected"
    assert result.markers == {}
    assert result.intro_duration_s is None


def test_single_pair_coincidence_rejected(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """Only two episodes out of four share a 22 s segment -> rejected as a single coincidence."""
    theme = audio_bank["theme_a"]
    paths = [
        _write_wav(tmp_path / "ep1.wav", _concat(audio_bank["cold_1"], theme, audio_bank["body_1"])),
        _write_wav(tmp_path / "ep2.wav", _concat(audio_bank["cold_2"], theme, audio_bank["body_2"])),
        _write_wav(tmp_path / "ep3.wav", audio_bank["uniq_3"]),
        _write_wav(tmp_path / "ep4.wav", audio_bank["uniq_4"]),
    ]

    result = intro_match.analyze_episodes(paths)
    assert result.status == "rejected"
    assert result.reason == "no_consensus_intro"
    assert result.markers == {}


def test_fewer_than_three_episodes_rejected(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """Even an identical shared theme across only 2 episodes is rejected."""
    theme = audio_bank["theme_a"]
    paths = [
        _write_wav(tmp_path / "ep1.wav", _concat(audio_bank["cold_1"], theme, audio_bank["body_1"])),
        _write_wav(tmp_path / "ep2.wav", _concat(audio_bank["cold_2"], theme, audio_bank["body_2"])),
    ]

    result = intro_match.analyze_episodes(paths)
    assert result.status == "rejected"
    assert result.reason == "insufficient_episodes"
    assert result.markers == {}


def test_silence_and_static_tones_rejected(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """Pure silence, shared embedded silent gaps, and shared pure sine tones are all rejected."""
    # 1. Three completely silent episodes.
    sil_full = _synth_silence(45.0)
    silent_paths = [_write_wav(tmp_path / f"sil_{i}.wav", sil_full) for i in range(1, 4)]
    res_all_sil = intro_match.analyze_episodes(silent_paths)
    assert res_all_sil.status == "rejected"
    assert res_all_sil.reason == "no_audio_features"
    assert res_all_sil.markers == {}

    # 2. Three distinct episodes sharing a 25 s silent gap at different offsets.
    sil_gap = _synth_silence(25.0)
    gap_paths = [
        _write_wav(tmp_path / "gap1.wav", _concat(audio_bank["cold_1"], sil_gap, audio_bank["body_1"])),
        _write_wav(tmp_path / "gap2.wav", _concat(audio_bank["cold_2"], sil_gap, audio_bank["body_2"])),
        _write_wav(tmp_path / "gap3.wav", _concat(audio_bank["cold_4"], sil_gap, audio_bank["body_3"])),
    ]
    res_gap = intro_match.analyze_episodes(gap_paths)
    assert res_gap.status == "rejected"
    assert res_gap.markers == {}

    # 3. Three distinct episodes sharing a 25 s constant 440 Hz tone.
    tone = _synth_pure_tone(440.0, 25.0)
    tone_paths = [
        _write_wav(tmp_path / "tone1.wav", _concat(audio_bank["cold_1"], tone, audio_bank["body_1"])),
        _write_wav(tmp_path / "tone2.wav", _concat(audio_bank["cold_2"], tone, audio_bank["body_2"])),
        _write_wav(tmp_path / "tone3.wav", _concat(audio_bank["cold_4"], tone, audio_bank["body_3"])),
    ]
    res_tone = intro_match.analyze_episodes(tone_paths)
    assert res_tone.status == "rejected"
    assert res_tone.markers == {}


def test_ambiguous_repeated_theme_in_each_episode_rejected(
    tmp_path: Path, audio_bank: dict[str, array.array]
) -> None:
    """When the same 22 s theme appears twice inside every episode's opening window, reject."""
    theme = audio_bank["theme_a"]
    paths = [
        _write_wav(
            tmp_path / "dup1.wav",
            _concat(audio_bank["cold_1"], theme, audio_bank["cold_4"], theme, audio_bank["body_1"]),
        ),
        _write_wav(
            tmp_path / "dup2.wav",
            _concat(audio_bank["cold_4"], theme, audio_bank["cold_2"], theme, audio_bank["body_2"]),
        ),
        _write_wav(
            tmp_path / "dup3.wav",
            _concat(audio_bank["cold_2"], theme, audio_bank["cold_1"], theme, audio_bank["body_3"]),
        ),
    ]

    result = intro_match.analyze_episodes(paths)
    assert result.status == "rejected"
    assert result.reason == "ambiguous_repeated_in_episode"
    assert result.markers == {}


@pytest.mark.parametrize("same_spacing", [False, True])
def test_ambiguous_competing_themes_rejected(
    tmp_path: Path, audio_bank: dict[str, array.array], same_spacing: bool
) -> None:
    """Two distinct 22 s repeated themes across all 3 episodes -> rejected (varying or equal lag)."""
    a = audio_bank["theme_a"]
    b = audio_bank["theme_b"]
    if same_spacing:
        # Both themes shift by identical lags across episodes (different audio in each 6 s gap).
        gap_len = int(6.0 * SR)
        paths = [
            _write_wav(tmp_path / "eq1.wav", _concat(audio_bank["cold_1"], a, audio_bank["uniq_1"][:gap_len], b, audio_bank["body_1"])),
            _write_wav(tmp_path / "eq2.wav", _concat(audio_bank["cold_4"], a, audio_bank["uniq_2"][:gap_len], b, audio_bank["body_2"])),
            _write_wav(tmp_path / "eq3.wav", _concat(audio_bank["cold_2"], a, audio_bank["uniq_3"][:gap_len], b, audio_bank["body_3"])),
        ]
    else:
        paths = [
            _write_wav(tmp_path / "var1.wav", _concat(audio_bank["cold_1"], a, audio_bank["cold_4"], b, audio_bank["body_1"])),
            _write_wav(tmp_path / "var2.wav", _concat(audio_bank["cold_4"], a, audio_bank["cold_2"], b, audio_bank["body_2"])),
            _write_wav(tmp_path / "var3.wav", _concat(audio_bank["cold_2"], a, audio_bank["cold_1"], b, audio_bank["body_3"])),
        ]

    result = intro_match.analyze_episodes(paths)
    assert result.status == "rejected"
    assert result.reason == "ambiguous_multiple_candidates"
    assert result.markers == {}


def test_short_stinger_does_not_create_ambiguity(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """A 5 s shared studio stinger before a 22 s intro does not trigger ambiguity or false match."""
    stinger = audio_bank["stinger"]
    theme = audio_bank["theme_a"]
    paths = [
        _write_wav(tmp_path / "st1.wav", _concat(stinger, audio_bank["cold_1"], theme, audio_bank["body_1"])),
        _write_wav(tmp_path / "st2.wav", _concat(stinger, audio_bank["cold_2"], theme, audio_bank["body_2"])),
        _write_wav(tmp_path / "st3.wav", _concat(stinger, audio_bank["cold_4"], theme, audio_bank["body_3"])),
    ]

    result = intro_match.analyze_episodes(paths)
    assert result.status == "matched"
    assert set(result.markers) == {"st1.wav", "st2.wav", "st3.wav"}
    _assert_conservative_bounds(result.markers["st1.wav"], 11.0, 33.0)
    _assert_conservative_bounds(result.markers["st2.wav"], 21.0, 43.0)
    _assert_conservative_bounds(result.markers["st3.wav"], 16.0, 38.0)


def test_window_cap_limits_audio_read(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """A theme positioned beyond --window is never seen or matched."""
    theme = audio_bank["theme_a"]
    paths = [
        _write_wav(tmp_path / "late1.wav", _concat(audio_bank["uniq_1"][: int(34.0 * SR)], theme)),
        _write_wav(tmp_path / "late2.wav", _concat(audio_bank["uniq_2"][: int(38.0 * SR)], theme)),
        _write_wav(tmp_path / "late3.wav", _concat(audio_bank["uniq_3"][: int(42.0 * SR)], theme)),
    ]

    cfg = intro_match.MatchConfig(window_s=30.0)
    result = intro_match.analyze_episodes(paths, cfg)
    assert result.status == "rejected"
    assert result.markers == {}


def test_cli_json_human_and_error_exit(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """CLI runs offline end-to-end in JSON and human modes, and exits non-zero on missing files."""
    theme = audio_bank["theme_a"]
    paths = [
        _write_wav(tmp_path / "c1.wav", _concat(audio_bank["cold_1"], theme, audio_bank["body_1"])),
        _write_wav(tmp_path / "c2.wav", _concat(audio_bank["cold_2"], theme, audio_bank["body_2"])),
        _write_wav(tmp_path / "c3.wav", _concat(audio_bank["cold_4"], theme, audio_bank["body_3"])),
    ]

    json_run = subprocess.run(  # noqa: S603 - explicit argv
        [sys.executable, str(SCRIPT_PATH), "--json", *(str(p) for p in paths)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert json_run.returncode == 0, json_run.stderr
    payload = json.loads(json_run.stdout)
    assert payload["status"] == "matched"
    assert set(payload["markers"]) == {"c1.wav", "c2.wav", "c3.wav"}
    assert payload["markers"]["c1.wav"]["start_s"] >= 6.0
    assert payload["markers"]["c1.wav"]["end_s"] <= 28.0

    human_run = subprocess.run(  # noqa: S603 - explicit argv
        [sys.executable, str(SCRIPT_PATH), *(str(p) for p in paths)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert human_run.returncode == 0, human_run.stderr
    assert "Status: matched (ok)" in human_run.stdout
    assert "c1.wav:" in human_run.stdout

    missing_run = subprocess.run(  # noqa: S603 - explicit argv
        [sys.executable, str(SCRIPT_PATH), str(tmp_path / "missing1.wav"), str(tmp_path / "missing2.wav"), str(tmp_path / "missing3.wav")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing_run.returncode == 2
    assert "error:" in missing_run.stderr


def test_config_validation_and_duplicate_basenames(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """Invalid MatchConfig thresholds raise ValueError; colliding basenames stay distinct."""
    with pytest.raises(ValueError, match="min_episodes"):
        intro_match.MatchConfig(min_episodes=2)
    with pytest.raises(ValueError, match="window_s"):
        intro_match.MatchConfig(window_s=0.0)
    with pytest.raises(ValueError, match="duration bounds"):
        intro_match.MatchConfig(min_duration_s=30.0, max_duration_s=20.0)

    theme = audio_bank["theme_a"]
    dirs = [tmp_path / "ep1", tmp_path / "ep2", tmp_path / "ep3"]
    for d in dirs:
        d.mkdir()
    paths = [
        _write_wav(dirs[0] / "video.wav", _concat(audio_bank["cold_1"], theme, audio_bank["body_1"])),
        _write_wav(dirs[1] / "video.wav", _concat(audio_bank["cold_2"], theme, audio_bank["body_2"])),
        _write_wav(dirs[2] / "video.wav", _concat(audio_bank["cold_4"], theme, audio_bank["body_3"])),
    ]
    result = intro_match.analyze_episodes(paths)
    assert result.status == "matched"
    assert set(result.markers) == {str(p) for p in paths}


COLD_KEYS = ("cold_1", "cold_2", "cold_4", "cold_3")
COLD_LENGTHS = (6.0, 16.0, 11.0, 27.0)


def _short_theme_season(tmp_path: Path, bank: dict[str, array.array], count: int) -> list[Path]:
    return [
        _write_wav(
            tmp_path / f"sh{i + 1}.wav",
            _concat(bank[COLD_KEYS[i]], bank["short_theme"], bank[f"body_{i + 1}"]),
        )
        for i in range(count)
    ]


def test_short_theme_recovered_only_by_recovery_pass(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """A 12 s theme after 6-27 s cold opens: missed by the 15 s floor, recovered conservatively."""
    paths = _short_theme_season(tmp_path, audio_bank, 4)

    standard_only = intro_match.analyze_episodes(paths, intro_match.MatchConfig(short_theme_min_duration_s=0.0))
    assert standard_only.status == "rejected"
    assert standard_only.reason == "no_shared_segment"
    assert standard_only.markers == {}

    result = intro_match.analyze_episodes(paths)
    assert result.status == "matched", result.diagnostics
    assert result.diagnostics["match_mode"] == "short_theme"
    assert result.diagnostics["standard_rejection"] == "no_shared_segment"
    assert set(result.markers) == {f"sh{i}.wav" for i in range(1, 5)}
    for i, cold in enumerate(COLD_LENGTHS):
        marker = result.markers[f"sh{i + 1}.wav"]
        _assert_conservative_bounds(marker, cold, cold + 12.0)
        assert marker.support_count == 4
        assert marker.mean_bit_error <= 4.0


def test_short_theme_three_episodes_lossy_aac(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """Unanimous 3-episode short theme survives AAC re-encodes, gain changes, and light noise."""
    theme = audio_bank["short_theme"]
    e1 = _write_wav(tmp_path / "ep1.wav", _concat(audio_bank["cold_1"], theme, audio_bank["body_1"]))
    e2_wav = _write_wav(
        tmp_path / "ep2_src.wav",
        _concat(audio_bank["cold_2"], _scale_and_noise(theme, gain=0.65), audio_bank["body_2"]),
    )
    e3_wav = _write_wav(
        tmp_path / "ep3_src.wav",
        _concat(audio_bank["cold_4"], _scale_and_noise(theme, gain=0.85, noise=0.025, seed=77), audio_bank["body_3"]),
    )
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    outputs = []
    for src, bitrate in ((e2_wav, "96k"), (e3_wav, "64k")):
        dst = src.with_name(src.stem.replace("_src", "") + ".m4a")
        subprocess.run(  # noqa: S603 - explicit argv
            [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-i", str(src), "-c:a", "aac", "-b:a", bitrate, str(dst)],
            check=True,
        )
        outputs.append(dst)

    result = intro_match.analyze_episodes([e1, *outputs])
    assert result.status == "matched", result.diagnostics
    assert result.diagnostics["match_mode"] == "short_theme"
    _assert_conservative_bounds(result.markers["ep1.wav"], 6.0, 18.0)
    _assert_conservative_bounds(result.markers["ep2.m4a"], 16.0, 28.0)
    _assert_conservative_bounds(result.markers["ep3.m4a"], 11.0, 23.0)


def _negative_short_season(case: str, bank: dict[str, array.array]) -> list[array.array]:
    colds = [bank[k] for k in COLD_KEYS]
    bodies = [bank[f"body_{i}"] for i in range(1, 5)]
    uniq = [bank[f"uniq_{i}"] for i in range(1, 5)]
    short_a = bank["short_theme"]
    short_b = bank["short_theme_b"]
    gap = [u[: int(6.0 * SR)] for u in uniq]
    if case == "stinger_only":
        return [_concat(bank["stinger"], colds[i], bodies[i]) for i in range(4)]
    if case == "seven_second_ident":
        return [_concat(bank["ident"], colds[i], bodies[i]) for i in range(4)]
    if case == "unrelated":
        return uniq
    if case == "three_of_four":
        return [*(_concat(colds[i], short_a, bodies[i]) for i in range(3)), uniq[3]]
    if case == "two_of_four":
        return [*(_concat(colds[i], short_a, bodies[i]) for i in range(2)), uniq[2], uniq[3]]
    if case == "repeated_in_episode":
        return [_concat(colds[i], short_a, colds[(i + 1) % 4], short_a, bodies[i]) for i in range(3)]
    if case == "competing_varied_gap":
        return [_concat(colds[i], short_a, colds[(i + 2) % 4], short_b, bodies[i]) for i in range(3)]
    if case == "competing_equal_gap":
        return [_concat(colds[i], short_a, gap[i], short_b, bodies[i]) for i in range(3)]
    if case == "two_episode_recap":
        return [
            _concat(colds[0], bank["recap"], bodies[0]),
            _concat(colds[1], bank["recap"], bodies[1]),
            _concat(colds[2], bodies[2]),
            _concat(colds[3], bodies[3]),
        ]
    recap = bank["recap"]
    if case == "recap_theme_missing_in_third":
        return [
            _concat(colds[0], recap, short_a, bodies[0]),
            _concat(colds[2], recap, short_a, bodies[1]),
            _concat(colds[1], uniq[2]),
        ]
    if case == "recap_theme_three_of_four":
        return [
            _concat(colds[0], recap, short_a, bodies[0]),
            _concat(colds[2], recap, short_a, bodies[1]),
            _concat(colds[1], short_a, bodies[2]),
            _concat(colds[3], uniq[3]),
        ]
    if case == "recap_theme_repeated_in_third":
        return [
            _concat(colds[0], recap, short_a, bodies[0]),
            _concat(colds[2], recap, short_a, bodies[1]),
            _concat(colds[1], short_a, bodies[2], short_a, uniq[2]),
        ]
    if case == "recap_competing_theme_in_third":
        return [
            _concat(colds[0], recap, short_a, bodies[0]),
            _concat(colds[2], recap, short_a, bodies[1]),
            _concat(colds[1], short_b, bodies[2]),
        ]
    if case == "recap_ident_in_third":
        return [
            _concat(colds[0], recap, short_a, bodies[0]),
            _concat(colds[2], recap, short_a, bodies[1]),
            _concat(colds[1], bank["ident"], uniq[2]),
        ]
    if case == "pure_tone":
        return [_concat(colds[i], _synth_pure_tone(440.0, 12.0), bodies[i]) for i in range(3)]
    if case == "silence":
        return [_concat(colds[i], _synth_silence(12.0), bodies[i]) for i in range(3)]
    raise AssertionError(case)


@pytest.mark.parametrize(
    ("case", "recovery_reason"),
    [
        ("stinger_only", "no_shared_segment"),
        ("seven_second_ident", "no_shared_segment"),
        ("unrelated", "no_shared_segment"),
        ("three_of_four", "no_consensus_intro"),
        ("two_of_four", "no_consensus_intro"),
        ("repeated_in_episode", "ambiguous_repeated_in_episode"),
        ("competing_varied_gap", "ambiguous_multiple_candidates"),
        ("competing_equal_gap", "ambiguous_multiple_candidates"),
        ("two_episode_recap", "no_consensus_intro"),
        ("recap_theme_missing_in_third", "no_consensus_intro"),
        ("recap_theme_three_of_four", "no_consensus_intro"),
        ("recap_theme_repeated_in_third", "ambiguous_repeated_in_episode"),
        ("recap_competing_theme_in_third", "no_consensus_intro"),
        ("recap_ident_in_third", "no_consensus_intro"),
        ("pure_tone", "no_shared_segment"),
        ("silence", "no_shared_segment"),
    ],
)
def test_short_theme_recovery_negative_controls(
    tmp_path: Path, audio_bank: dict[str, array.array], case: str, recovery_reason: str
) -> None:
    """The stricter short pass never invents a marker from stingers, idents, partial or ambiguous audio."""
    paths = [
        _write_wav(tmp_path / f"{case}_{i}.wav", samples)
        for i, samples in enumerate(_negative_short_season(case, audio_bank), 1)
    ]
    result = intro_match.analyze_episodes(paths)
    assert result.status == "rejected"
    assert result.markers == {}
    assert result.intro_duration_s is None
    assert result.diagnostics["match_mode"] == "standard"
    assert result.diagnostics["short_theme_recovery"]["reason"] == recovery_reason


def _recap_season(tmp_path: Path, bank: dict[str, array.array], *, recap_after: bool = False) -> list[Path]:
    """rc1/rc2 share a 12 s recap next to the 12 s theme; rc3 (and rc4) have the theme alone."""
    recap, theme = bank["recap"], bank["short_theme"]
    tmp_path.mkdir(parents=True, exist_ok=True)

    def intro(with_recap: bool) -> tuple[array.array, ...]:
        if not with_recap:
            return (theme,)
        return (theme, recap) if recap_after else (recap, theme)

    return [
        _write_wav(tmp_path / "rc1.wav", _concat(bank["cold_1"], *intro(True), bank["body_1"])),
        _write_wav(tmp_path / "rc2.wav", _concat(bank["cold_4"], *intro(True), bank["body_2"])),
        _write_wav(tmp_path / "rc3.wav", _concat(bank["cold_2"], *intro(False), bank["body_3"])),
        _write_wav(tmp_path / "rc4.wav", _concat(bank["cold_3"], *intro(False), bank["body_4"])),
    ]


def test_short_recap_beside_short_theme_is_trimmed_to_theme(
    tmp_path: Path, audio_bank: dict[str, array.array]
) -> None:
    """A 12 s recap shared by 2 of 3 episodes right before a 12 s theme: mark the theme, never the recap.

    The third episode proves where the theme starts, so the long recap+theme pair match is cut back
    to that core. Without the trim (the Day 43 behaviour) the season is rejected outright.
    """
    paths = _recap_season(tmp_path, audio_bank)[:3]
    before = intro_match.analyze_episodes(paths, intro_match.MatchConfig(short_theme_partial_trim=False))
    assert before.status == "rejected"
    assert before.markers == {}

    result = intro_match.analyze_episodes(paths)
    assert result.status == "matched", result.diagnostics
    assert result.diagnostics["match_mode"] == "short_theme"
    trims = result.diagnostics["partial_trims"]
    assert [t["pair"] for t in trims] == [["rc1.wav", "rc2.wav"]]
    assert trims[0]["witnesses"] == ["rc3.wav"]
    # Recap ends at 18 s in rc1 and 23 s in rc2; the theme follows for 12 s.
    _assert_conservative_bounds(result.markers["rc1.wav"], 18.0, 30.0)
    _assert_conservative_bounds(result.markers["rc2.wav"], 23.0, 35.0)
    _assert_conservative_bounds(result.markers["rc3.wav"], 16.0, 28.0)
    for marker in result.markers.values():
        assert marker.support_count == 3
        assert marker.mean_bit_error <= 4.0


def test_short_recap_trim_four_episodes_and_recap_after_theme(
    tmp_path: Path, audio_bank: dict[str, array.array]
) -> None:
    """Two witnesses tighten the same core; a recap after the theme is cut off the end instead."""
    four = intro_match.analyze_episodes(_recap_season(tmp_path / "four", audio_bank))
    assert four.status == "matched", four.diagnostics
    assert four.diagnostics["partial_trims"][0]["witnesses"] == ["rc3.wav", "rc4.wav"]
    for ep, start in (("rc1.wav", 18.0), ("rc2.wav", 23.0), ("rc3.wav", 16.0), ("rc4.wav", 27.0)):
        _assert_conservative_bounds(four.markers[ep], start, start + 12.0)
        assert four.markers[ep].support_count == 4

    after = intro_match.analyze_episodes(_recap_season(tmp_path / "after", audio_bank, recap_after=True)[:3])
    assert after.status == "matched", after.diagnostics
    for ep, start in (("rc1.wav", 6.0), ("rc2.wav", 11.0), ("rc3.wav", 16.0)):
        _assert_conservative_bounds(after.markers[ep], start, start + 12.0)


def test_short_recap_trim_survives_lossy_aac(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """The trimmed core still validates when the recap episodes are AAC re-encoded with gain/noise."""
    recap, theme = audio_bank["recap"], audio_bank["short_theme"]
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    e1 = _write_wav(tmp_path / "rc1.wav", _concat(audio_bank["cold_1"], recap, theme, audio_bank["body_1"]))
    src = _write_wav(
        tmp_path / "rc2_src.wav",
        _concat(audio_bank["cold_4"], _scale_and_noise(_concat(recap, theme), gain=0.7, noise=0.02), audio_bank["body_2"]),
    )
    e2 = tmp_path / "rc2.m4a"
    subprocess.run(  # noqa: S603 - explicit argv
        [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-i", str(src), "-c:a", "aac", "-b:a", "64k", str(e2)],
        check=True,
    )
    e3 = _write_wav(tmp_path / "rc3.wav", _concat(audio_bank["cold_2"], theme, audio_bank["body_3"]))
    result = intro_match.analyze_episodes([e1, e2, e3])
    assert result.status == "matched", result.diagnostics
    _assert_conservative_bounds(result.markers["rc1.wav"], 18.0, 30.0)
    _assert_conservative_bounds(result.markers["rc2.m4a"], 23.0, 35.0)
    _assert_conservative_bounds(result.markers["rc3.wav"], 16.0, 28.0)


def test_long_theme_beats_short_segment_without_recovery(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """A season with a 22 s theme plus a shared 12 s cue keeps the standard long-theme marker."""
    theme = audio_bank["theme_a"]
    short = audio_bank["short_theme"]
    paths = [
        _write_wav(
            tmp_path / f"ls{i + 1}.wav",
            _concat(
                audio_bank[COLD_KEYS[i]],
                short,
                audio_bank[f"uniq_{i + 1}"][: int((4 + 3 * i) * SR)],
                theme,
                audio_bank[f"body_{i + 1}"],
            ),
        )
        for i in range(3)
    ]
    result = intro_match.analyze_episodes(paths)
    assert result.status == "matched"
    assert result.diagnostics["match_mode"] == "standard"
    assert "short_theme_recovery" not in result.diagnostics
    for i in range(3):
        theme_start = COLD_LENGTHS[i] + 12.0 + 4 + 3 * i
        _assert_conservative_bounds(result.markers[f"ls{i + 1}.wav"], theme_start, theme_start + 22.0)


def test_short_theme_cli_and_config(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """CLI reports the recovery mode, --short-min-duration 0 disables it, and bad floors raise."""
    with pytest.raises(ValueError, match="short_theme_min_duration_s"):
        intro_match.MatchConfig(short_theme_min_duration_s=-1.0)
    with pytest.raises(ValueError, match="short_theme_min_duration_s"):
        intro_match.MatchConfig(short_theme_min_duration_s=2.0)
    # A floor at or above min_duration_s is accepted and simply never runs.
    intro_match.MatchConfig(min_duration_s=6.0, short_theme_min_duration_s=8.0)

    paths = [str(p) for p in _short_theme_season(tmp_path, audio_bank, 3)]
    human = subprocess.run(  # noqa: S603 - explicit argv
        [sys.executable, str(SCRIPT_PATH), *paths], capture_output=True, text=True, check=False
    )
    assert human.returncode == 0, human.stderr
    assert "Status: matched (ok)" in human.stdout
    assert "Mode: short-theme recovery" in human.stdout

    disabled = subprocess.run(  # noqa: S603 - explicit argv
        [sys.executable, str(SCRIPT_PATH), "--json", "--short-min-duration", "0", *paths],
        capture_output=True,
        text=True,
        check=False,
    )
    assert disabled.returncode == 0, disabled.stderr
    payload = json.loads(disabled.stdout)
    assert payload["status"] == "rejected"
    assert payload["markers"] == {}


# --- Quorum recap (#739 remaining risk): a recap beside the theme in most, not all, episodes ---------

QUORUM_COLDS = (6.0, 16.0, 27.0, 11.0, 9.0)


def _quorum_season(tmp_path: Path, bank: dict[str, array.array], layouts: list[tuple[array.array, ...]]) -> list[Path]:
    """Episode i = cold_i + layout parts + body_i (cold lengths QUORUM_COLDS, 5th episode synthesized)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    colds = [bank["cold_1"], bank["cold_2"], bank["cold_3"], bank["cold_4"], _synth_music(105, 9.0)]
    bodies = [bank["body_1"], bank["body_2"], bank["body_3"], bank["body_4"], _synth_music(205, 20.0)]
    return [
        _write_wav(tmp_path / f"q{i + 1}.wav", _concat(colds[i], *parts, bodies[i])) for i, parts in enumerate(layouts)
    ]


def _overmarked(result: Any, truth: dict[str, tuple[float, float]]) -> list[str]:
    return [
        ep
        for ep, (start, end) in truth.items()
        if ep in result.markers and (result.markers[ep].start_s < start or result.markers[ep].end_s > end)
    ]


NO_QUORUM_TRIM = intro_match.MatchConfig(standard_partial_trim=False)


def test_quorum_recap_beside_long_theme_is_trimmed(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """A 20 s recap right before a 22 s theme in 3 of 4 episodes: mark the theme, never the story.

    Before the standard-pass trim the three recap episodes formed a valid quorum clique and were
    marked recap+theme (42 s) while the theme-only episode was skipped.
    """
    recap, theme = _synth_music(88, 20.0), audio_bank["theme_a"]
    paths = _quorum_season(tmp_path, audio_bank, [(recap, theme)] * 3 + [(theme,)])
    truth = {f"q{i + 1}.wav": (c + (20.0 if i < 3 else 0.0), c + (42.0 if i < 3 else 22.0)) for i, c in enumerate(QUORUM_COLDS[:4])}

    before = intro_match.analyze_episodes(paths, NO_QUORUM_TRIM)
    assert before.status == "matched"
    assert sorted(_overmarked(before, truth)) == ["q1.wav", "q2.wav", "q3.wav"]
    assert before.skipped == {"q4.wav": "no_consensus_match"}

    result = intro_match.analyze_episodes(paths)
    assert result.status == "matched", result.diagnostics
    assert result.diagnostics["match_mode"] == "standard"
    assert result.diagnostics["partial_trims"]
    assert set(result.markers) == set(truth)
    for ep, (start, end) in truth.items():
        _assert_conservative_bounds(result.markers[ep], start, end)
        assert result.markers[ep].support_count == 4


def test_quorum_recap_beside_short_theme_marks_theme_only(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """A 12 s recap + 12 s theme in 3 of 4 episodes passes the 15 s standard floor as one 24 s block.

    The overmark check reruns the stricter unanimous short pass, which proves a narrower theme in
    all four episodes, and that result replaces the recap-swallowing standard marker.
    """
    recap, theme = audio_bank["recap"], audio_bank["short_theme"]
    paths = _quorum_season(tmp_path, audio_bank, [(recap, theme)] * 3 + [(theme,)])
    truth = {f"q{i + 1}.wav": (c + (12.0 if i < 3 else 0.0), c + (24.0 if i < 3 else 12.0)) for i, c in enumerate(QUORUM_COLDS[:4])}

    before = intro_match.analyze_episodes(paths, NO_QUORUM_TRIM)
    assert before.status == "matched"
    assert sorted(_overmarked(before, truth)) == ["q1.wav", "q2.wav", "q3.wav"]

    result = intro_match.analyze_episodes(paths)
    assert result.status == "matched", result.diagnostics
    assert result.diagnostics["match_mode"] == "short_theme"
    assert result.diagnostics["standard_rejection"] == "quorum_overmark"
    assert set(result.diagnostics["standard_markers"]) == {"q1.wav", "q2.wav", "q3.wav"}
    assert set(result.markers) == set(truth)
    for ep, (start, end) in truth.items():
        _assert_conservative_bounds(result.markers[ep], start, end)
        assert result.markers[ep].mean_bit_error <= 4.0


def test_quorum_recap_four_of_five_and_two_of_four(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """One theme-only witness trims a 30 s recap shared by 4 of 5; a 2-of-4 recap no longer goes ambiguous."""
    theme = audio_bank["theme_a"]
    recap30, recap20 = _synth_music(88, 30.0), _synth_music(88, 20.0)

    five = intro_match.analyze_episodes(_quorum_season(tmp_path / "five", audio_bank, [(recap30, theme)] * 4 + [(theme,)]))
    assert five.status == "matched", five.diagnostics
    assert len(five.markers) == 5
    for i, cold in enumerate(QUORUM_COLDS):
        start = cold + (30.0 if i < 4 else 0.0)
        _assert_conservative_bounds(five.markers[f"q{i + 1}.wav"], start, start + 22.0)

    half = intro_match.analyze_episodes(
        _quorum_season(tmp_path / "half", audio_bank, [(recap20, theme)] * 2 + [(theme,)] * 2)
    )
    assert half.status == "matched", half.diagnostics
    assert len(half.markers) == 4
    for i, cold in enumerate(QUORUM_COLDS[:4]):
        start = cold + (20.0 if i < 2 else 0.0)
        _assert_conservative_bounds(half.markers[f"q{i + 1}.wav"], start, start + 22.0)


def test_quorum_trim_leaves_true_themes_alone(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """A 40 s theme in every episode keeps its full standard marker (no trim, no overmark check)."""
    long_theme = _synth_music(42, 40.0)
    full = intro_match.analyze_episodes(_quorum_season(tmp_path / "long", audio_bank, [(long_theme,)] * 4))
    assert full.status == "matched", full.diagnostics
    assert full.diagnostics["match_mode"] == "standard"
    assert not full.diagnostics.get("partial_trims")
    assert "overmark_check" not in full.diagnostics
    for i, cold in enumerate(QUORUM_COLDS[:4]):
        _assert_conservative_bounds(full.markers[f"q{i + 1}.wav"], cold, cold + 40.0)


@pytest.mark.parametrize(
    ("recap_s", "theme_key", "via_overmark_check"),
    [(20.0, "theme_a", False), (30.0, "theme_a", False), (12.0, "theme_a", True), (12.0, "short_theme", True)],
    ids=["recap20_theme22", "recap30_theme22", "recap12_theme22", "recap12_theme12"],
)
def test_quorum_recap_only_episode_abstains(
    tmp_path: Path, audio_bank: dict[str, array.array], recap_s: float, theme_key: str, via_overmark_check: bool
) -> None:
    """[recap, theme] x3 + [recap only]: the shared part is a prefix, which audio alone cannot tell
    from [theme, extra] x3 + [theme]. Abstain: never mark the recap-only episode, and never fall
    back to the merged recap+theme block. Fail-before: trim off still returns a match."""
    recap, theme = _synth_music(88, recap_s), audio_bank[theme_key]
    paths = _quorum_season(tmp_path, audio_bank, [(recap, theme)] * 3 + [(recap,)])

    old = intro_match.analyze_episodes(paths, NO_QUORUM_TRIM)
    assert old.status == "matched"

    new = intro_match.analyze_episodes(paths)
    assert new.status == "rejected", new.diagnostics
    assert new.reason == "ambiguous_partial_segment"
    assert new.markers == {}
    assert set(new.skipped.values()) == {"ambiguous_partial_segment"}
    assert new.diagnostics["ambiguous_partial_segments"]
    if via_overmark_check:
        # Recap below the 15 s floor: only the overmark check's short pass sees the prefix.
        assert new.diagnostics["overmark_check"]["verdict"] == "ambiguous"
        assert set(new.diagnostics["standard_markers"]) == {"q1.wav", "q2.wav", "q3.wav"}
    else:
        assert "overmark_check" not in new.diagnostics


@pytest.mark.parametrize(("theme_s", "extra_s"), [(22.0, 20.0), (12.0, 12.0)], ids=["theme22_extra20", "theme12_extra12"])
def test_quorum_shared_prefix_ambiguous_controls(
    tmp_path: Path, audio_bank: dict[str, array.array], theme_s: float, extra_s: float
) -> None:
    """[theme, extra] x3 + [theme] has the same shape as the recap-only season, so it abstains too.

    Documented conservative loss for the 22 s theme (trim off marked it exactly); with the 12 s
    theme the trim-off answer was the merged theme+extra block, which is not kept either.
    """
    theme, extra = _synth_music(42, theme_s), _synth_music(88, extra_s)
    paths = _quorum_season(tmp_path, audio_bank, [(theme, extra)] * 3 + [(theme,)])

    old = intro_match.analyze_episodes(paths, NO_QUORUM_TRIM)
    assert old.status == "matched"
    new = intro_match.analyze_episodes(paths)
    assert new.status == "rejected", new.diagnostics
    assert new.reason == "ambiguous_partial_segment"
    assert new.markers == {}


def test_quorum_check_leaves_short_recovery_prefix_case_unchanged(
    tmp_path: Path, audio_bank: dict[str, array.array]
) -> None:
    """Residual (#739 short recovery, documented): [recap, theme] x2 + [recap] in a 3-episode season
    still goes through the unchanged short-theme recovery; the quorum switch does not alter it."""
    recap, theme = audio_bank["recap"], audio_bank["short_theme"]
    paths = _quorum_season(tmp_path, audio_bank, [(recap, theme)] * 2 + [(recap,)])
    new, old = intro_match.analyze_episodes(paths), intro_match.analyze_episodes(paths, NO_QUORUM_TRIM)
    assert new.status == old.status
    assert new.diagnostics.get("match_mode") == old.diagnostics.get("match_mode")
    assert {ep: (round(m.start_s, 3), round(m.end_s, 3)) for ep, m in new.markers.items()} == {
        ep: (round(m.start_s, 3), round(m.end_s, 3)) for ep, m in old.markers.items()
    }


def test_quorum_recap_with_special_witness(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """A no-intro special never acts as a witness: with a theme-only episode the recap is still trimmed,
    and with only the special (no proof of where the theme starts) the result is exactly the old one."""
    theme, recap = audio_bank["theme_a"], _synth_music(88, 20.0)
    special = (_synth_music(777, 40.0),)

    with_witness = intro_match.analyze_episodes(
        _quorum_season(tmp_path / "five", audio_bank, [(recap, theme)] * 3 + [(theme,), special])
    )
    assert with_witness.status == "matched", with_witness.diagnostics
    assert with_witness.skipped == {"q5.wav": "no_consensus_match"}
    for i, cold in enumerate(QUORUM_COLDS[:4]):
        start = cold + (20.0 if i < 3 else 0.0)
        _assert_conservative_bounds(with_witness.markers[f"q{i + 1}.wav"], start, start + 22.0)

    # Residual risk (documented): no episode shows the theme without the recap, so nothing proves
    # the recap is story. The trim must not invent a boundary; it leaves the old behaviour intact.
    paths = _quorum_season(tmp_path / "nowitness", audio_bank, [(recap, theme)] * 3 + [special])
    new, old = intro_match.analyze_episodes(paths), intro_match.analyze_episodes(paths, NO_QUORUM_TRIM)
    assert new.status == old.status == "matched"
    assert new.skipped == old.skipped == {"q4.wav": "no_consensus_match"}
    assert {ep: (m.start_s, m.end_s) for ep, m in new.markers.items()} == {
        ep: (m.start_s, m.end_s) for ep, m in old.markers.items()
    }


def test_quorum_recap_ambiguous_witness_rejected(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """A witness that plays the theme twice cannot pin the core: the season is rejected, never guessed."""
    theme, recap = audio_bank["theme_a"], _synth_music(88, 20.0)
    paths = _quorum_season(
        tmp_path, audio_bank, [(recap, theme)] * 3 + [(theme, _synth_music(300, 8.0), theme)]
    )
    result = intro_match.analyze_episodes(paths)
    assert result.status == "rejected"
    assert result.reason == "ambiguous_repeated_in_episode"
    assert result.markers == {}


def test_quorum_recap_negative_controls(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """Unrelated audio stays rejected; a recap with no theme anywhere is not narrowed or invented."""
    unrelated = intro_match.analyze_episodes(
        _quorum_season(tmp_path / "none", audio_bank, [(_synth_music(900 + i, 40.0),) for i in range(4)])
    )
    assert unrelated.status == "rejected"
    assert unrelated.markers == {}

    recap = _synth_music(88, 20.0)
    paths = _quorum_season(tmp_path / "recap", audio_bank, [(recap,)] * 3 + [(_synth_music(950, 30.0),)])
    new, old = intro_match.analyze_episodes(paths), intro_match.analyze_episodes(paths, NO_QUORUM_TRIM)
    assert new.diagnostics.get("overmark_check", {}).get("verdict") != "narrowed"
    assert new.diagnostics.get("match_mode", "standard") == "standard"
    assert {ep: (m.start_s, m.end_s) for ep, m in new.markers.items()} == {
        ep: (m.start_s, m.end_s) for ep, m in old.markers.items()
    }


def test_quorum_trim_cut_theme_only_narrows(tmp_path: Path, audio_bank: dict[str, array.array]) -> None:
    """Tradeoff: an episode with only the last 16 s of a 40 s theme narrows every marker to that tail.

    Strict intersection semantics: markers may shrink (skip less), never grow past the real theme.
    """
    long_theme = _synth_music(42, 40.0)
    tail = long_theme[-16 * SR :]
    result = intro_match.analyze_episodes(_quorum_season(tmp_path, audio_bank, [(long_theme,)] * 3 + [(tail,)]))
    assert result.status == "matched", result.diagnostics
    assert len(result.markers) == 4
    for i, cold in enumerate(QUORUM_COLDS[:4]):
        marker = result.markers[f"q{i + 1}.wav"]
        end = cold + (40.0 if i < 3 else 16.0)
        assert end - 16.0 <= marker.start_s and marker.end_s <= end, (marker.episode_id, marker.start_s, marker.end_s)
        assert marker.end_s >= end - 2.2
