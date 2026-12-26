"""Synthetic tests for the opt-in chapter-guided window (scripts/intro_chapters.py, docs/INTRO-CHAPTERS.md).

Every file is deterministic synthetic audio muxed into Matroska with synthetic chapters. No real
media, library, account, device or network. Covers:
- a ~719 s opening (704-731 s across four episodes) that the default 600 s window misses and the
  guided window marks with absolute times inside the truth (FLAC and lossy AAC mixed)
- default unchanged: without the opt-in the CLI output is byte-identical to intro_match's, and an
  early opening whose chapter sits inside the baseline window keeps the baseline result
- missing, malformed, ambiguous, oversized, out-of-range and too-many chapters stay on the baseline
- misleading chapters (wrong place for all or one episode) give no marker
- chapter-marked recaps shared only pairwise and a shared 7 s ident give no marker
- bounded probe: output cap, timeout and failure
- R1 (PR #806 review): strict whole-marker containment in exact and 3-decimal time (no tolerance),
  every emitted marker checked against its episode's intro chapter in mixed seasons, overlapping /
  past-end-of-file chapters refused, quorum counts distinct files (hard links, symlinks), only local
  regular files read through the file protocol, huge integers malformed, ASCII-only intro titles,
  and ffprobe never runs without the opt-in. These use fake probe/read/match seams on disposable
  files, so they run without ffmpeg.
- R2 final: a malformed chapter list (intro ending past the end of file) vetoes a recap marker on
  the opt-in baseline and fallback paths; padded-valid, positive and no-chapter controls.

To keep disk and CPU low, each synthetic episode holds 150 s of unique music, then digital silence,
then 40 s of unique music before the opening. The silence is masked by the matcher, so the default
window still sees only unique audio and misses the opening because of its 600 s cap.
"""

from __future__ import annotations

import array
import importlib.util
import json
import math
import os
import random
import shutil
import subprocess
import sys
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

NAS = Path(__file__).resolve().parents[1]
SCRIPT_PATH = NAS / "scripts" / "intro_chapters.py"
SR = 11025
NOTES_HZ = (196.00, 220.00, 246.94, 261.63, 293.66, 329.63, 349.23, 392.00, 440.00, 493.88, 523.25, 587.33, 659.25)


def _load_intro_chapters() -> Any:
    spec = importlib.util.spec_from_file_location("intro_chapters_mod", SCRIPT_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


intro_chapters = _load_intro_chapters()
intro_match = intro_chapters.intro_match


def _ffmpeg_ready() -> bool:
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        return False
    proc = subprocess.run(  # noqa: S603 - explicit argv
        [ffmpeg, "-hide_banner", "-muxers"], capture_output=True, text=True, check=False
    )
    return proc.returncode == 0 and "chromaprint" in proc.stdout


needs_ffmpeg = pytest.mark.skipif(not _ffmpeg_ready(), reason="ffmpeg with chromaprint muxer and ffprobe required")


# --- deterministic synthetic audio (same recipe as tests/test_intro_match.py) -------------------------------


def _build_chord_cells() -> tuple[array.array, ...]:
    seg_len = int(0.35 * SR)
    two_pi_over_sr = (2.0 * math.pi) / SR
    inv_seg = math.pi / seg_len
    cells: list[array.array] = []
    for idx in range(24):
        root = NOTES_HZ[idx % len(NOTES_HZ)]
        partner = NOTES_HZ[(idx * 5 + 3) % len(NOTES_HZ)]
        w0, w1 = root * 0.5 * two_pi_over_sr, root * two_pi_over_sr
        w2, w3 = partner * 1.5 * two_pi_over_sr, root * 2.0 * two_pi_over_sr
        cell = array.array("h", [0]) * seg_len
        for i in range(seg_len):
            env = math.sin(i * inv_seg) ** 0.35
            val = (
                0.38 * math.sin(i * w0) + 0.32 * math.sin(i * w1) + 0.18 * math.sin(i * w2) + 0.12 * math.sin(i * w3)
            ) * env
            cell[i] = int(max(-1.0, min(1.0, val)) * 28000)
        cells.append(cell)
    return tuple(cells)


_CELLS: tuple[array.array, ...] | None = None


def _music(seed: int, duration_s: float) -> array.array:
    global _CELLS
    if _CELLS is None:
        _CELLS = _build_chord_cells()
    rng = random.Random(seed)  # noqa: S311 - deterministic synthetic test audio
    total = round(duration_s * SR)
    out = array.array("h")
    while len(out) < total:
        out.extend(rng.choice(_CELLS))
    del out[total:]
    return out


def _silence(duration_s: float) -> array.array:
    return array.array("h", [0]) * round(duration_s * SR)


def _concat(*chunks: array.array) -> array.array:
    out = array.array("h")
    for chunk in chunks:
        out.extend(chunk)
    return out


def _write_wav(path: Path, samples: array.array) -> Path:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(samples.tobytes())
    return path


def _preamble(seed: int, until_s: float) -> array.array:
    """Unique music 0-150 s, digital silence, then 40 s of unique music ending at ``until_s``."""
    return _concat(_music(seed, 150.0), _silence(until_s - 190.0), _music(seed + 500, 40.0))


def _mux(
    tmp: Path,
    name: str,
    samples: array.array,
    chapters: list[tuple[float, float, str]] | None,
    *,
    codec: str = "flac",
) -> Path:
    """Write ``samples`` into ``name``.mkv with optional chapters (start_s, end_s, title)."""
    wav = _write_wav(tmp / f"{name}.wav", samples)
    out = tmp / f"{name}.mkv"
    cmd = [shutil.which("ffmpeg") or "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(wav)]
    if chapters:
        meta = tmp / f"{name}.ffmeta"
        lines = [";FFMETADATA1"]
        for start, end, title in chapters:
            lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={round(start * 1000)}", f"END={round(end * 1000)}"]
            lines.append(f"title={title}")
        meta.write_text("\n".join(lines) + "\n", encoding="utf-8")
        cmd += ["-i", str(meta), "-map_chapters", "1"]
    cmd += ["-map", "0:a"]
    cmd += ["-c:a", "aac", "-b:a", "96k"] if codec == "aac" else ["-c:a", "flac"]
    cmd.append(str(out))
    subprocess.run(cmd, check=True, capture_output=True)  # noqa: S603 - explicit argv
    wav.unlink()
    return out


THEME_LEN = 22.0
LATE_STARTS = {"e1": 719.0, "e2": 704.0, "e3": 731.0, "e4": 712.0}


def _intro_chapters(start: float, end: float, total: float) -> list[tuple[float, float, str]]:
    # An intro at 0 s has no leading chapter: a zero-length one would make the list malformed.
    lead = [(0.0, start, "Chapter 1")] if start > 0 else []
    return [*lead, (start, end, "Intro"), (end, total, "Chapter 3")]


def _late_season(
    tmp: Path,
    *,
    chapters: dict[str, list[tuple[float, float, str]] | None] | str = "truth",
    codecs: dict[str, str] | None = None,
) -> tuple[list[Path], dict[str, tuple[float, float]]]:
    """Four episodes, a shared 22 s theme at 704-731 s, then 30 s of unique audio."""
    theme = _music(42, THEME_LEN)
    paths: list[Path] = []
    truth: dict[str, tuple[float, float]] = {}
    for idx, (ep, start) in enumerate(LATE_STARTS.items()):
        end = start + THEME_LEN
        total = end + 30.0
        samples = _concat(_preamble(1000 + idx, start), theme, _music(2000 + idx, 30.0))
        if chapters == "truth":
            ep_chapters = _intro_chapters(start, end, total)
        elif chapters == "none":
            ep_chapters = None
        else:
            assert isinstance(chapters, dict)
            ep_chapters = chapters.get(ep)
        name = f"late-{ep}"
        paths.append(_mux(tmp, name, samples, ep_chapters, codec=(codecs or {}).get(ep, "flac")))
        truth[f"{name}.mkv"] = (start, end)
    return paths, truth


def _assert_inside_truth(marker: Any, true_start: float, true_end: float) -> None:
    """Absolute marker never starts before or ends after the opening, and stays within 2.2 s of it."""
    assert true_start <= marker.start_s <= true_start + 2.2, (marker.start_s, true_start)
    assert true_end - 2.2 <= marker.end_s <= true_end, (marker.end_s, true_end)


# --- pure selection / planning ---------------------------------------------------------------------------


def _ch(start: Any, end: Any, title: Any = "Intro") -> dict[str, Any]:
    return {"start_time": start, "end_time": end, "tags": {"title": title}}


@pytest.mark.parametrize(
    ("raw", "flag"),
    [
        ({"chapters": []}, "no_chapters"),
        ({}, "no_chapters"),
        ([], "malformed"),
        ({"chapters": "x"}, "malformed"),
        ({"chapters": [_ch("700.0", "722.0"), "bad"]}, "malformed"),
        ({"chapters": [_ch("nan", "722.0")]}, "malformed"),
        ({"chapters": [_ch("inf", "722.0")]}, "malformed"),
        ({"chapters": [_ch("-5", "20")]}, "malformed"),
        ({"chapters": [_ch("722.0", "700.0")]}, "malformed"),
        ({"chapters": [_ch("700.0", "700.0")]}, "malformed"),
        ({"chapters": [_ch(None, "722.0")]}, "malformed"),
        ({"chapters": [_ch("seven", "722.0")]}, "malformed"),
        ({"chapters": [_ch(True, "722.0")]}, "malformed"),
        ({"chapters": [_ch("0", "700"), _ch("x", "y", "Credits")]}, "malformed"),
        ({"chapters": [_ch(str(i), str(i + 1), "Part") for i in range(257)]}, "too_many_chapters"),
        ({"chapters": [_ch("700.0", "722.0", "Chapter 2")]}, "no_intro_title"),
        ({"chapters": [_ch("700.0", "722.0", "Intro to the case")]}, "no_intro_title"),
        ({"chapters": [_ch("700.0", "722.0", "intro" + " " * 70)]}, "no_intro_title"),
        ({"chapters": [_ch("700.0", "722.0", None)]}, "no_intro_title"),
        ({"chapters": [{"start_time": "700.0", "end_time": "722.0"}]}, "no_intro_title"),
        ({"chapters": [_ch("100", "122"), _ch("700", "722", "Opening")]}, "ambiguous_intro_title"),
        ({"chapters": [_ch("700.0", "701.0")]}, "duration_out_of_range"),
        ({"chapters": [_ch("700.0", "1000.0")]}, "duration_out_of_range"),
        ({"chapters": [_ch("1900.0", "1922.0")]}, "beyond_max_offset"),
        ({"chapters": [_ch("700.0", "722.0")]}, "ok"),
        ({"chapters": [_ch(700, 722.5, "  MAIN   Titles ")]}, "ok"),
        ({"chapters": [_ch("0", "700", "Chapter 1"), _ch("700", "722", "OP"), _ch("722", "800", "Part 2")]}, "ok"),
        # R1: chapter list must fit the file and not overlap; huge numbers are malformed, not a crash.
        ({"chapters": [_ch("0", "742", "Cold open"), _ch("731", "753")], "format": {"duration": "800"}}, "malformed"),
        ({"chapters": [_ch("731", "753"), _ch("0", "742", "Cold open")], "format": {"duration": "800"}}, "malformed"),
        ({"chapters": [_ch("731", "753"), _ch("700", "731.5", "Recap")], "format": {"duration": "800"}}, "malformed"),
        ({"chapters": [_ch("790", "812")], "format": {"duration": "764"}}, "malformed"),
        (
            {"chapters": [_ch("0", "700", "Part 1"), _ch("742", "812", "End")], "format": {"duration": "764"}},
            "malformed",
        ),
        ({"chapters": [_ch("700", "722")], "format": {"duration": "722"}}, "ok"),
        ({"chapters": [_ch("700", "722")], "format": {}}, "malformed"),
        ({"chapters": [_ch("700", "722")], "format": None}, "malformed"),
        ({"chapters": [_ch("700", "722")], "format": {"duration": "0"}}, "malformed"),
        ({"chapters": [_ch("700", "722")], "format": {"duration": "nan"}}, "malformed"),
        ({"chapters": [_ch("700", "722")], "format": {"duration": 10**400}}, "malformed"),
        ({"chapters": [_ch(10**400, 722)], "format": {"duration": "800"}}, "malformed"),
        ({"chapters": [_ch(700, 10**400)], "format": {"duration": "800"}}, "malformed"),
        ({"chapters": [_ch("700", "722", "\u0456ntro")]}, "no_intro_title"),  # Cyrillic i
        ({"chapters": [_ch("700", "722", "\u03bfpening")]}, "no_intro_title"),  # Greek o
        ({"chapters": [_ch("700", "722", "intro\u00a0sequence")]}, "no_intro_title"),  # no-break space
        ({"chapters": [_ch("700", "722", "\uff49\uff4e\uff54\uff52\uff4f")]}, "no_intro_title"),  # fullwidth
    ],
)
def test_select_intro_chapter_rules(raw: Any, flag: str) -> None:
    if isinstance(raw, dict) and raw.get("chapters") and "format" not in raw:
        raw = {**raw, "format": {"duration": "2000.0"}}  # ffprobe's format duration, long enough
    chapter, got = intro_chapters.select_intro_chapter(raw)
    assert got == flag
    assert (chapter is not None) == (flag == "ok")


def test_plan_window_moves_only_late_chapters_and_clamps_the_read() -> None:
    cfg = intro_chapters.ChapterConfig()
    ch = intro_chapters.IntroChapter
    inside = intro_chapters.plan_window(ch(60.0, 82.0), "ok", 600.0, cfg)
    assert (inside.flag, inside.guided, inside.offset_s) == ("inside_baseline", False, 0.0)
    # Ends at 590 s: 590 + 30 s pad crosses 600, so the baseline would cut it.
    edge = intro_chapters.plan_window(ch(568.0, 590.0), "ok", 600.0, cfg)
    assert edge.guided and edge.offset_s == 538.0 and edge.span_s == 82.0
    late = intro_chapters.plan_window(ch(719.0, 741.0), "ok", 600.0, cfg)
    assert late.guided and late.offset_s == 689.0 and late.span_s == 82.0
    biggest = intro_chapters.plan_window(ch(1500.0, 1500.0 + cfg.max_chapter_s), "ok", 600.0, cfg)
    assert biggest.span_s == cfg.max_span_s == 300.0
    near_zero = intro_chapters.plan_window(ch(10.0, 40.0), "ok", 30.0, cfg)
    assert near_zero.offset_s == 0.0 and near_zero.span_s == 70.0
    # The read never runs past the end of the file the probe reported.
    short = intro_chapters.plan_window(ch(719.0, 741.0, 750.0), "ok", 600.0, cfg)
    assert short.guided and short.offset_s == 689.0 and short.span_s == 61.0
    none = intro_chapters.plan_window(None, "no_chapters", 600.0, cfg)
    assert (none.flag, none.guided) == ("no_chapters", False)


@pytest.mark.parametrize(
    "kwargs",
    [{"max_span_s": 900.0}, {"max_span_s": 60.0}, {"pad_s": -1.0}, {"max_chapters": 0}, {"max_probe_bytes": 10}],
)
def test_chapter_config_refuses_unbounded_settings(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        intro_chapters.ChapterConfig(**kwargs)


def test_fingerprint_window_refuses_out_of_bounds_reads(tmp_path: Path) -> None:
    cfg = intro_match.MatchConfig()
    for offset, span in ((-1.0, 60.0), (0.0, 0.0), (0.0, 601.0), (math.nan, 60.0), (0.0, math.inf)):
        with pytest.raises(ValueError):
            intro_chapters.fingerprint_window(
                tmp_path / "x.mkv", offset_s=offset, span_s=span, episode_id="x", match_config=cfg
            )


def test_bounded_run_caps_output_time_and_failure() -> None:
    py = sys.executable
    status, out = intro_chapters._run_bounded(
        [py, "-c", "import sys; sys.stdout.write('x' * 3_000_000)"], timeout_s=20.0, max_bytes=1_000_000
    )
    assert status == "output_too_large" and len(out) <= 1_000_000
    status, _ = intro_chapters._run_bounded(
        [py, "-c", "import time; time.sleep(60)"], timeout_s=2.0, max_bytes=1_000_000
    )
    assert status == "timeout"
    status, _ = intro_chapters._run_bounded([py, "-c", "raise SystemExit(3)"], timeout_s=20.0, max_bytes=1_000_000)
    assert status == "failed"
    status, out = intro_chapters._run_bounded([py, "-c", "print('{}')"], timeout_s=20.0, max_bytes=1_000_000)
    assert (status, out.strip()) == ("ok", b"{}")


# --- real ffmpeg/ffprobe on synthetic files -------------------------------------------------------------


@needs_ffmpeg
def test_probe_reads_muxed_chapters_and_missing_ones(tmp_path: Path) -> None:
    samples = _music(5, 40.0)
    with_ch = _mux(tmp_path, "with", samples, [(0.0, 10.0, "Chapter 1"), (10.0, 32.5, "Opening"), (32.5, 40.0, "x")])
    without = _mux(tmp_path, "without", samples, None)
    chapter, flag = intro_chapters.probe_intro_chapter(with_ch)
    assert flag == "ok" and chapter is not None
    assert abs(chapter.start_s - 10.0) < 0.01 and abs(chapter.end_s - 32.5) < 0.01
    assert intro_chapters.probe_intro_chapter(without) == (None, "no_chapters")
    assert intro_chapters.probe_intro_chapter(tmp_path / "missing.mkv")[1] == "not_local_file"
    assert intro_chapters.probe_intro_chapter(tmp_path)[1] == "not_local_file"
    assert intro_chapters.probe_intro_chapter(Path("data:,x"))[1] == "not_local_file"
    assert intro_chapters.probe_intro_chapter(with_ch, ffprobe_bin="no-such-ffprobe-bin")[1] == "probe_unavailable"


@needs_ffmpeg
def test_late_opening_missed_by_default_and_marked_by_guided_window(tmp_path: Path) -> None:
    """The ~719 s opening (704-731 s) with true intro chapters; two episodes lossy AAC."""
    paths, truth = _late_season(tmp_path, codecs={"e2": "aac", "e4": "aac"})

    baseline = intro_match.analyze_episodes(paths)
    assert baseline.status == "rejected" and baseline.markers == {}

    result = intro_chapters.analyze_with_chapters(paths)
    assert result.status == "matched", result.reason
    guidance = result.diagnostics["chapter_guidance"]
    assert guidance["mode"] == "guided" and guidance["verdict"] == "audio_agrees_with_chapter"
    assert set(guidance["episodes"].values()) == {"guided"}
    assert set(result.markers) == set(truth)
    for ep, (start, end) in truth.items():
        _assert_inside_truth(result.markers[ep], start, end)
        assert guidance["window_offsets_s"][ep] == start - 30.0
        assert result.markers[ep].support_count == 4
    assert "Intro" not in json.dumps(result.to_dict())


@needs_ffmpeg
def test_guided_read_is_bounded_to_the_planned_span(tmp_path: Path) -> None:
    paths, truth = _late_season(tmp_path)
    cfg = intro_match.MatchConfig()
    for path in paths:
        chapter, flag = intro_chapters.probe_intro_chapter(path)
        plan = intro_chapters.plan_window(chapter, flag, cfg.window_s, intro_chapters.ChapterConfig())
        assert plan.guided and plan.span_s is not None and plan.span_s <= 300.0
        fp = intro_chapters.fingerprint_window(
            path, offset_s=plan.offset_s, span_s=plan.span_s, episode_id=path.name, match_config=cfg
        )
        full = intro_match.fingerprint_episode(path, episode_id=path.name, config=cfg)
        # Same Chromaprint geometry, a fraction of the frames: 82 s instead of 600 s.
        assert fp.frame_count * intro_match.STEP_SECONDS <= plan.span_s + 1
        assert fp.frame_count < full.frame_count / 5
    assert len(truth) == 4


@needs_ffmpeg
def test_default_is_unchanged_without_the_opt_in(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    paths, _truth = _late_season(tmp_path)
    args = ["--json", *map(str, paths)]
    assert intro_chapters.main(args) == 0
    ours = capsys.readouterr().out
    assert intro_match.main(args) == 0
    assert ours == capsys.readouterr().out
    assert json.loads(ours)["markers"] == {}

    assert intro_chapters.main(["--json", "--chapter-guided", *map(str, paths)]) == 0
    guided = json.loads(capsys.readouterr().out)
    assert guided["status"] == "matched" and len(guided["markers"]) == 4
    assert all(700.0 < m["start_s"] < 735.0 for m in guided["markers"].values())


@needs_ffmpeg
def test_early_opening_with_chapters_keeps_the_baseline_result(tmp_path: Path) -> None:
    theme = _music(42, THEME_LEN)
    paths = []
    for idx, start in enumerate((0.0, 6.0, 16.0, 27.0)):
        samples = _concat(_music(300 + idx, start) if start else array.array("h"), theme, _music(400 + idx, 40.0))
        total = start + THEME_LEN + 40.0
        paths.append(_mux(tmp_path, f"early-{idx}", samples, _intro_chapters(start, start + THEME_LEN, total)))
    baseline = intro_match.analyze_episodes(paths)
    guided = intro_chapters.analyze_with_chapters(paths)
    assert baseline.status == "matched"
    assert guided.diagnostics.pop("chapter_guidance")["mode"] == "baseline"
    assert guided.to_dict() == baseline.to_dict()


@needs_ffmpeg
def test_missing_chapters_stay_on_the_baseline(tmp_path: Path) -> None:
    paths, _truth = _late_season(tmp_path, chapters="none")
    result = intro_chapters.analyze_with_chapters(paths)
    assert result.status == "rejected" and result.markers == {}
    guidance = result.diagnostics["chapter_guidance"]
    assert guidance["mode"] == "baseline" and set(guidance["episodes"].values()) == {"no_chapters"}


@needs_ffmpeg
def test_unusable_chapters_stay_on_the_baseline(tmp_path: Path) -> None:
    """Ambiguous, oversized and untitled chapters: every episode keeps the 600 s read, no marker."""
    bad = {
        "e1": [(0.0, 300.0, "Intro"), (719.0, 741.0, "Opening")],  # two intro titles
        "e2": [(560.0, 726.0, "Intro")],  # usable 166 s chapter that covers the opening
        "e3": [(400.0, 753.0, "Intro")],  # 353 s, over the 240 s chapter cap
        "e4": [(712.0, 734.0, "Chapter 2")],  # not an intro title
    }
    paths, _truth = _late_season(tmp_path, chapters=bad)
    result = intro_chapters.analyze_with_chapters(paths)
    assert result.status == "rejected" and result.markers == {}
    flags = result.diagnostics["chapter_guidance"]["episodes"]
    assert flags["late-e1.mkv"] == "ambiguous_intro_title"
    assert flags["late-e3.mkv"] == "duration_out_of_range"
    assert flags["late-e4.mkv"] == "no_intro_title"
    # e2 is a usable 166 s chapter, but one guided episode cannot make a season on its own.
    assert flags["late-e2.mkv"] == "guided"


@needs_ffmpeg
def test_misleading_chapters_give_no_marker(tmp_path: Path) -> None:
    """All four chapters point 50-80 s before the opening: the guided read never hears the theme."""
    wrong = {ep: [(start - 70.0, start - 45.0, "Intro")] for ep, start in LATE_STARTS.items()}
    paths, _truth = _late_season(tmp_path, chapters=wrong)
    result = intro_chapters.analyze_with_chapters(paths)
    assert result.status == "rejected" and result.markers == {}
    assert result.diagnostics["chapter_guidance"]["mode"] == "fallback_baseline"


@needs_ffmpeg
def test_one_misleading_chapter_drops_the_whole_guided_answer(tmp_path: Path) -> None:
    """Three true chapters agree; the fourth points elsewhere. Conservative: no guided markers at all."""
    chapters: dict[str, list[tuple[float, float, str]] | None] = {
        ep: [(start, start + THEME_LEN, "Intro")] for ep, start in LATE_STARTS.items()
    }
    chapters["e3"] = [(640.0, 662.0, "Intro")]
    paths, _truth = _late_season(tmp_path, chapters=chapters)
    result = intro_chapters.analyze_with_chapters(paths)
    assert result.status == "rejected" and result.markers == {}
    assert result.diagnostics["chapter_guidance"]["verdict"] == "guided_episode_unmarked"


@needs_ffmpeg
def test_chapter_disagreement_with_the_audio_drops_the_guided_answer(tmp_path: Path) -> None:
    """Chapters 6 s late: the audio marker starts before the chapter, so the whole season abstains."""
    shifted = {ep: [(start + 6.0, start + THEME_LEN + 6.0, "Intro")] for ep, start in LATE_STARTS.items()}
    paths, _truth = _late_season(tmp_path, chapters=shifted)
    result = intro_chapters.analyze_with_chapters(paths)
    assert result.status == "rejected" and result.markers == {}
    guidance = result.diagnostics["chapter_guidance"]
    assert (guidance["mode"], guidance["checked_mode"]) == ("abstained", "guided")
    assert guidance["verdict"] == "chapter_disagreement" and guidance["disagreeing"]
    assert set(result.skipped.values()) <= {"chapter_disagreement", "season_abstained"}


@needs_ffmpeg
def test_own_baseline_read_equals_the_matchers(tmp_path: Path) -> None:
    """The opt-in baseline read (file protocol only) yields the matcher's exact fingerprint."""
    path = _mux(tmp_path, "same", _concat(_music(9, 50.0), _silence(5.0), _music(10, 20.0)), None)
    cfg = intro_match.MatchConfig(window_s=60.0)
    ours = intro_chapters._read_fingerprint(
        path, offset_s=0.0, span_s=60.0, episode_id="x", match_config=cfg, ffmpeg_bin="ffmpeg", timeout_s=120.0
    )
    theirs = intro_match.fingerprint_episode(path, episode_id="x", config=cfg)
    assert ours.hashes == theirs.hashes and len(ours.hashes) > 100
    assert ours.active_mask == theirs.active_mask and ours.window_s == theirs.window_s


def _negative_season(tmp: Path, guided_audio: dict[str, array.array]) -> list[Path]:
    """Episodes whose chapter-marked late region holds ``guided_audio[ep]`` and no shared theme."""
    paths = []
    for idx, (ep, start) in enumerate(LATE_STARTS.items()):
        region = guided_audio[ep]
        length = len(region) / SR
        samples = _concat(_preamble(1000 + idx, start), region, _music(2000 + idx, 30.0))
        total = start + length + 30.0
        paths.append(_mux(tmp, f"neg-{ep}", samples, _intro_chapters(start, start + length, total)))
    return paths


@needs_ffmpeg
def test_chapter_marked_pairwise_recaps_give_no_marker(tmp_path: Path) -> None:
    """Each "Intro" chapter holds a recap of the previous episode's new scene, then a new scene."""
    new = {ep: _music(3000 + i, 20.0) for i, ep in enumerate(LATE_STARTS)}
    eps = list(LATE_STARTS)
    region = {ep: _concat(new[eps[i - 1]] if i else _music(3999, 20.0), new[ep]) for i, ep in enumerate(eps)}
    result = intro_chapters.analyze_with_chapters(_negative_season(tmp_path, region))
    assert result.status == "rejected" and result.markers == {}
    assert set(result.diagnostics["chapter_guidance"]["episodes"].values()) == {"guided"}


@needs_ffmpeg
def test_chapter_marked_shared_ident_gives_no_marker(tmp_path: Path) -> None:
    """A 7 s ident shared by every episode inside the chapter, the rest unique: below every floor."""
    ident = _music(707, 7.0)
    region = {ep: _concat(_music(4000 + i, 9.0), ident, _music(4100 + i, 9.0)) for i, ep in enumerate(LATE_STARTS)}
    result = intro_chapters.analyze_with_chapters(_negative_season(tmp_path, region))
    assert result.status == "rejected" and result.markers == {}
    assert result.diagnostics["chapter_guidance"]["mode"] == "fallback_baseline"


# --- R1 review fixes: fake probe / read / match seams on disposable files (no ffmpeg) -----------------------
#
# probe_intro_chapter is replaced by select_intro_chapter on a per-file synthetic ffprobe dict,
# _read_fingerprint by a stub that records the window, and match_season by a stub that returns
# given ABSOLUTE markers (made window-relative here, so analyze_with_chapters shifts them back).
# The files themselves are tiny real files, so the local-file and same-file checks run for real.

INTRO_LEN = 22.0


def _intro_raw(start: float, end: float, *extra: dict[str, Any], duration: float = 2000.0) -> dict[str, Any]:
    return {"chapters": [*extra, _ch(str(start), str(end))], "format": {"duration": str(duration)}}


def _touch(tmp: Path, name: str) -> Path:
    path = tmp / name
    path.write_bytes(name.encode())  # distinct content: distinct files
    return path


def _fake_pipeline(
    monkeypatch: pytest.MonkeyPatch,
    raws: dict[str, Any],
    *,
    guided: dict[str, tuple[float, float]] | None,
    baseline: dict[str, tuple[float, float]] | None,
) -> dict[str, Any]:
    """Install the fakes; returns a call log (probed names, fingerprint windows, match calls)."""
    log: dict[str, Any] = {"probed": [], "reads": [], "matches": []}

    def probe(path: Path, *, ffprobe_bin: str = "ffprobe", config: Any = None) -> Any:
        log["probed"].append(Path(path).name)
        return intro_chapters.select_intro_chapter(raws.get(Path(path).name, {}), config)

    def read(path: Path, *, offset_s: float, span_s: float, episode_id: str, **_: Any) -> Any:
        log["reads"].append((episode_id, offset_s, span_s))
        return SimpleNamespace(episode_id=episode_id, offset=offset_s)

    def match(fps: list[Any], cfg: Any) -> Any:
        offsets = {fp.episode_id: fp.offset for fp in fps}
        log["matches"].append(sorted(offsets))
        table = guided if any(off > 0 for off in offsets.values()) else baseline
        table = {ep: span for ep, span in (table or {}).items() if ep in offsets}
        if len(table) < 3:
            return intro_match.SeasonResult("rejected", "no_shared_segment", None, {}, {}, {})
        markers = {
            ep: intro_match.IntroMarker(ep, s - offsets[ep], e - offsets[ep], e - s, len(table), 0.05, 0.9)
            for ep, (s, e) in table.items()
        }
        return intro_match.SeasonResult("matched", "ok", INTRO_LEN, markers, {}, {})

    monkeypatch.setattr(intro_chapters, "probe_intro_chapter", probe)
    monkeypatch.setattr(intro_chapters, "_read_fingerprint", read)
    monkeypatch.setattr(intro_match, "match_season", match)
    return log


def _late_four(tmp: Path) -> tuple[list[Path], dict[str, Any], dict[str, tuple[float, float]]]:
    """Four episodes with true late intro chapters and guided markers 0.5 s inside each."""
    paths = [_touch(tmp, f"{ep}.mkv") for ep in LATE_STARTS]
    raws = {f"{ep}.mkv": _intro_raw(start, start + INTRO_LEN) for ep, start in LATE_STARTS.items()}
    markers = {f"{ep}.mkv": (start + 0.5, start + INTRO_LEN - 0.5) for ep, start in LATE_STARTS.items()}
    return paths, raws, markers


def _assert_abstained(result: Any, checked_mode: str, disagreeing: list[str]) -> None:
    assert (result.status, result.reason, result.markers) == ("rejected", "chapter_disagreement", {})
    assert result.intro_duration_s is None
    guidance = result.diagnostics["chapter_guidance"]
    assert (guidance["mode"], guidance["checked_mode"]) == ("abstained", checked_mode)
    assert guidance["verdict"] == "chapter_disagreement" and guidance["disagreeing"] == disagreeing
    for ep in disagreeing:
        assert result.skipped[ep] == "chapter_disagreement"


def test_r1_positive_guided_season_still_matches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    paths, raws, markers = _late_four(tmp_path)
    _fake_pipeline(monkeypatch, raws, guided=markers, baseline=None)
    result = intro_chapters.analyze_with_chapters(paths)
    assert result.status == "matched" and result.diagnostics["chapter_guidance"]["mode"] == "guided"
    assert {ep: (m.start_s, m.end_s) for ep, m in result.markers.items()} == pytest.approx(markers)


def test_r1_marker_ending_past_the_chapter_abstains(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """End-only overrun (start inside, end 0.5 s into the story): whole season abstains, nothing trimmed."""
    paths, raws, markers = _late_four(tmp_path)
    start = LATE_STARTS["e1"]
    markers["e1.mkv"] = (start + 0.5, start + INTRO_LEN + 0.5)
    _fake_pipeline(monkeypatch, raws, guided=markers, baseline=None)
    _assert_abstained(intro_chapters.analyze_with_chapters(paths), "guided", ["e1.mkv"])


def test_r1_marker_starting_in_the_recap_abstains(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The desk's ±2 s spill: a marker that starts in the recap before the chapter and ends in act 1."""
    paths, raws, markers = _late_four(tmp_path)
    raws["e3.mkv"] = _intro_raw(721.5, 723.5 + INTRO_LEN, _ch("700", "721.5", "Recap"), duration=1500.0)
    markers["e3.mkv"] = (720.229, 725.376 + INTRO_LEN)  # starts 1.27 s before, ends 1.88 s after
    _fake_pipeline(monkeypatch, raws, guided=markers, baseline=None)
    _assert_abstained(intro_chapters.analyze_with_chapters(paths), "guided", ["e3.mkv"])


def test_r1_fractional_chapter_start_is_kept(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A 704.6 s chapter start is not truncated to 704 s: a marker at 704.3 s starts outside it."""
    chapter, flag = intro_chapters.select_intro_chapter(_intro_raw(704.6, 726.6))
    assert flag == "ok" and chapter is not None and chapter.start_s == 704.6
    paths, raws, markers = _late_four(tmp_path)
    raws["e2.mkv"] = _intro_raw(704.6, 726.6)
    markers["e2.mkv"] = (704.3, 726.0)
    _fake_pipeline(monkeypatch, raws, guided=markers, baseline=None)
    _assert_abstained(intro_chapters.analyze_with_chapters(paths), "guided", ["e2.mkv"])


def test_r1_containment_is_exact_and_as_serialized() -> None:
    chapter = intro_chapters.IntroChapter(719.0, 741.0008)
    marker = intro_match.IntroMarker
    assert intro_chapters._marker_inside(marker("e", 719.0, 741.0, 22.0, 3, 0.0, 1.0), chapter)
    # Ending exactly on 741.0008 is inside in exact time, but it is written as 741.001: outside.
    assert not intro_chapters._marker_inside(marker("e", 719.0, 741.0008, 22.0, 3, 0.0, 1.0), chapter)
    # 741.0006 is inside, but it is written as 741.001, which is past the chapter end.
    assert not intro_chapters._marker_inside(marker("e", 719.5, 741.0006, 21.5, 3, 0.0, 1.0), chapter)
    # Starting exactly on 719.0004 is inside in exact time, but it is written as 719.0: outside.
    late = intro_chapters.IntroChapter(719.0004, 741.0)
    assert not intro_chapters._marker_inside(marker("e", 719.0004, 740.0, 21.0, 3, 0.0, 1.0), late)
    assert intro_chapters._marker_inside(marker("e", 719.0006, 740.0, 21.0, 3, 0.0, 1.0), late)
    assert not intro_chapters._marker_inside(marker("e", 718.0, 740.0, 22.0, 3, 0.0, 1.0), chapter)
    assert not intro_chapters._marker_inside(marker("e", 720.0, 741.5, 21.5, 3, 0.0, 1.0), chapter)
    assert not intro_chapters._marker_inside(marker("e", math.nan, 740.0, 21.0, 3, 0.0, 1.0), chapter)


def test_r1_mixed_season_checks_unguided_episodes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Desk repro: an early-intro episode's marker sits inside its "Previously on" chapter."""
    paths, raws, markers = _late_four(tmp_path)
    paths.append(_touch(tmp_path, "e5.mkv"))
    raws["e5.mkv"] = _intro_raw(331.0, 355.0, _ch("290", "330", "Previously on"), duration=1500.0)
    markers["e5.mkv"] = (301.481, 321.776)
    log = _fake_pipeline(monkeypatch, raws, guided=markers, baseline=None)
    result = intro_chapters.analyze_with_chapters(paths)
    _assert_abstained(result, "guided", ["e5.mkv"])
    assert result.diagnostics["chapter_guidance"]["episodes"]["e5.mkv"] == "inside_baseline"
    assert all(result.skipped[f"{ep}.mkv"] == "season_abstained" for ep in LATE_STARTS)
    assert log["matches"] == [sorted(raws)]


def test_r1_mixed_season_positive_control(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    paths, raws, markers = _late_four(tmp_path)
    paths.append(_touch(tmp_path, "e5.mkv"))
    raws["e5.mkv"] = _intro_raw(331.0, 355.0, _ch("290", "330", "Previously on"), duration=1500.0)
    markers["e5.mkv"] = (331.5, 354.5)
    _fake_pipeline(monkeypatch, raws, guided=markers, baseline=None)
    result = intro_chapters.analyze_with_chapters(paths)
    assert result.status == "matched" and len(result.markers) == 5
    assert result.diagnostics["chapter_guidance"]["mode"] == "guided"


def test_r1_guided_answer_needs_chapter_evidence_for_every_marker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An episode with no chapters marked by a guided match has no evidence: whole season abstains."""
    paths, raws, markers = _late_four(tmp_path)
    paths.append(_touch(tmp_path, "e5.mkv"))
    raws["e5.mkv"] = {"chapters": [], "format": {"duration": "1500"}}
    markers["e5.mkv"] = (301.481, 321.776)
    _fake_pipeline(monkeypatch, raws, guided=markers, baseline=None)
    _assert_abstained(intro_chapters.analyze_with_chapters(paths), "guided", ["e5.mkv"])


def test_r1_baseline_markers_checked_against_confirmed_chapters(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Opt-in, no guided episode: a confirmed early intro chapter still vetoes a marker outside it."""
    paths = [_touch(tmp_path, f"b{i}.mkv") for i in range(4)]
    raws = {p.name: _intro_raw(60.0, 82.0, _ch("0", "59", "Recap")) for p in paths}
    base = {p.name: (60.5, 81.5) for p in paths}
    base["b3.mkv"] = (40.0, 62.0)
    _fake_pipeline(monkeypatch, raws, guided=None, baseline=base)
    _assert_abstained(intro_chapters.analyze_with_chapters(paths), "baseline", ["b3.mkv"])
    # Same marker on an episode without chapters: no evidence either way, the matcher's answer stands.
    raws["b3.mkv"] = {"chapters": [], "format": {"duration": "1500"}}
    result = intro_chapters.analyze_with_chapters(paths)
    assert result.status == "matched" and len(result.markers) == 4
    assert result.diagnostics["chapter_guidance"]["mode"] == "baseline"


@pytest.mark.parametrize("link", ["hard", "sym"])
def test_r1_quorum_counts_distinct_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, link: str) -> None:
    """Three names for one file plus one other file are two episodes: below quorum, nothing probed."""
    one = _touch(tmp_path, "one.mkv")
    other = _touch(tmp_path, "other.mkv")
    names = []
    for i in (2, 3):
        alias = tmp_path / f"one-{i}.mkv"
        os.link(one, alias) if link == "hard" else alias.symlink_to(one)
        names.append(alias)
    log = _fake_pipeline(monkeypatch, {}, guided=None, baseline=None)
    result = intro_chapters.analyze_with_chapters([one, *names, other])
    assert (result.status, result.reason, result.markers) == ("rejected", "insufficient_episodes", {})
    assert result.skipped == {
        "one.mkv": "insufficient_episodes",
        "other.mkv": "insufficient_episodes",
        "one-2.mkv": "duplicate_file",
        "one-3.mkv": "duplicate_file",
    }
    assert result.diagnostics["episode_count"] == 2
    assert result.diagnostics["chapter_guidance"]["verdict"] == "insufficient_distinct_files"
    assert log == {"probed": [], "reads": [], "matches": []}


def test_r1_distinct_copies_and_one_duplicate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Control: byte-identical copies are distinct files and count; a hard link to one of them does not."""
    a = _touch(tmp_path, "a.mkv")
    copies = [tmp_path / "b.mkv", tmp_path / "c.mkv"]
    for copy in copies:
        shutil.copyfile(a, copy)
    alias = tmp_path / "a-link.mkv"
    os.link(a, alias)
    base = {"a.mkv": (10.0, 32.0), "b.mkv": (10.0, 32.0), "c.mkv": (10.0, 32.0), "a-link.mkv": (10.0, 32.0)}
    log = _fake_pipeline(monkeypatch, {}, guided=None, baseline=base)
    result = intro_chapters.analyze_with_chapters([a, alias, *copies])
    assert result.status == "matched" and sorted(result.markers) == ["a.mkv", "b.mkv", "c.mkv"]
    assert all(m.support_count == 3 for m in result.markers.values())
    assert result.skipped == {"a-link.mkv": "duplicate_file"}
    assert result.diagnostics["chapter_guidance"]["episodes"]["a-link.mkv"] == "duplicate_file"
    assert sorted(log["probed"]) == ["a.mkv", "b.mkv", "c.mkv"]
    assert log["matches"] == [["a.mkv", "b.mkv", "c.mkv"]]


def test_r1_only_local_regular_files_are_read(tmp_path: Path) -> None:
    good = [_touch(tmp_path, f"g{i}.mkv") for i in range(3)]
    cfg = intro_match.MatchConfig()
    bad_inputs = [
        Path("data:,x"),
        Path("http://127.0.0.1:9/x.mkv"),
        tmp_path / "missing.mkv",
        tmp_path,
        Path(os.devnull),
    ]
    for bad in bad_inputs:
        with pytest.raises(ValueError) as caught:
            intro_chapters.analyze_with_chapters([*good, bad])
        assert str(bad) not in str(caught.value) and "episode input 4" in str(caught.value)
        assert intro_chapters.probe_intro_chapter(bad) == (None, "not_local_file")
        with pytest.raises(intro_match.FingerprintError):
            intro_chapters.fingerprint_window(bad, offset_s=600.0, span_s=60.0, episode_id="x", match_config=cfg)
        with pytest.raises(intro_match.FingerprintError):
            intro_chapters._read_fingerprint(
                bad, offset_s=0.0, span_s=60.0, episode_id="x", match_config=cfg, ffmpeg_bin="ffmpeg", timeout_s=5.0
            )
    with pytest.raises(ValueError):
        intro_chapters._read_fingerprint(
            good[0], offset_s=math.inf, span_s=60.0, episode_id="x", match_config=cfg, ffmpeg_bin="ffmpeg", timeout_s=5
        )


def test_r1_huge_integers_are_malformed_not_a_crash() -> None:
    assert intro_chapters._finite_seconds(10**400) is None
    assert intro_chapters._finite_seconds(-(10**400)) is None
    raw = json.loads('{"chapters": [{"start_time": 1' + "0" * 400 + ', "end_time": 2}], "format": {"duration": 9}}')
    assert intro_chapters.select_intro_chapter(raw) == (None, "malformed")


def _recording_ffprobe(tmp: Path) -> tuple[Path, Path]:
    record = tmp / "ffprobe-called.txt"
    fake = tmp / "fake-ffprobe"
    fake.write_text(
        f'#!/bin/sh\nprintf "%s " "$@" >> "{record}"\nprintf \'{{"chapters":[],"format":{{"duration":"100"}}}}\'\n'
    )
    fake.chmod(0o700)
    return fake, record


def test_r1_no_ffprobe_without_the_opt_in(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: Any) -> None:
    fake, record = _recording_ffprobe(tmp_path)
    files = [str(_touch(tmp_path, f"d{i}.mkv")) for i in range(3)]
    empty = intro_match.SeasonResult("rejected", "no_shared_segment", None, {}, {}, {})
    monkeypatch.setattr(intro_match, "analyze_episodes", lambda *a, **k: empty)
    assert intro_chapters.main(["--json", "--ffprobe", str(fake), *files]) == 0
    assert not record.exists()
    assert json.loads(capsys.readouterr().out)["status"] == "rejected"


def test_r1_opt_in_probes_through_the_file_protocol(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: Any
) -> None:
    """Positive control for the test above: the same fake ffprobe is called once the opt-in is given."""
    fake, record = _recording_ffprobe(tmp_path)
    files = [str(_touch(tmp_path, f"d{i}.mkv")) for i in range(3)]
    monkeypatch.setattr(intro_chapters, "_read_fingerprint", lambda path, **k: SimpleNamespace(**k))
    empty = intro_match.SeasonResult("rejected", "no_shared_segment", None, {}, {}, {})
    monkeypatch.setattr(intro_match, "match_season", lambda fps, cfg: empty)
    assert intro_chapters.main(["--chapter-guided", "--json", "--ffprobe", str(fake), *files]) == 0
    calls = record.read_text()
    assert calls.count("-protocol_whitelist file") == 3 and calls.count(f"file:{tmp_path.resolve()}/") == 3
    assert json.loads(capsys.readouterr().out)["diagnostics"]["chapter_guidance"]["mode"] == "baseline"


# R2 final: malformed chapter evidence vetoes baseline and fallback markers (desk repro, synthetic).
# late-e5 is 352.375 s long but its Intro chapter ends at 355 s, so its chapter list is malformed.
# Three chapterless episodes share an early opening at 298 / 289 / 302 s, and the baseline match
# also marks late-e5 inside its "Previously on" recap (301.481-321.776 s).

E5 = "late-e5.mkv"
E5_RECAP_MARKER = (301.481, 321.776)
EARLY = {"x1.mkv": 298.0, "x2.mkv": 289.0, "x3.mkv": 302.0}


def _e5_raw(duration: float) -> dict[str, Any]:
    return _intro_raw(331.0, 355.0, _ch("290", "330", "Previously on"), duration=duration)


def _early_season(
    tmp: Path, e5_raw: dict[str, Any], e5_marker: tuple[float, float], *, guided_unmarked: bool
) -> tuple[list[Path], dict[str, Any], dict[str, tuple[float, float]] | None, dict[str, tuple[float, float]]]:
    names = [*EARLY, E5] + (["g.mkv"] if guided_unmarked else [])
    paths = [_touch(tmp, name) for name in names]
    raws: dict[str, Any] = {name: {"chapters": [], "format": {"duration": "1500"}} for name in EARLY}
    raws[E5] = e5_raw
    base = {name: (start, start + 20.295) for name, start in EARLY.items()}
    base[E5] = e5_marker
    guided = None
    if guided_unmarked:  # a true late chapter the guided match does not mark: fallback to the baseline
        raws["g.mkv"] = _intro_raw(719.0, 741.0)
        guided = dict(base)
    return paths, raws, guided, base


@pytest.mark.parametrize(
    ("guided_unmarked", "mode", "match_calls"),
    [(False, "baseline", 1), (True, "fallback_baseline", 2)],  # no_guided_episode / guided_episode_unmarked
)
def test_r2_malformed_chapters_veto_the_baseline_marker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, guided_unmarked: bool, mode: str, match_calls: int
) -> None:
    paths, raws, guided, base = _early_season(
        tmp_path, _e5_raw(352.375), E5_RECAP_MARKER, guided_unmarked=guided_unmarked
    )
    log = _fake_pipeline(monkeypatch, raws, guided=guided, baseline=base)
    result = intro_chapters.analyze_with_chapters(paths)
    assert len(log["matches"]) == match_calls  # the baseline answer was reached on this path
    assert result.diagnostics["chapter_guidance"]["episodes"][E5] == "malformed"
    _assert_abstained(result, mode, [E5])
    assert result.to_dict()["markers"] == {}
    assert all(result.skipped[name] == "season_abstained" for name in EARLY)


@pytest.mark.parametrize("guided_unmarked", [False, True])
def test_r2_padded_control_still_rejects(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, guided_unmarked: bool
) -> None:
    """+5 s of trailing silence makes the same chapters valid: the recap marker is outside the intro."""
    paths, raws, guided, base = _early_season(
        tmp_path, _e5_raw(357.375), E5_RECAP_MARKER, guided_unmarked=guided_unmarked
    )
    _fake_pipeline(monkeypatch, raws, guided=guided, baseline=base)
    result = intro_chapters.analyze_with_chapters(paths)
    assert result.diagnostics["chapter_guidance"]["episodes"][E5] == "inside_baseline"
    _assert_abstained(result, "fallback_baseline" if guided_unmarked else "baseline", [E5])


@pytest.mark.parametrize("guided_unmarked", [False, True])
def test_r2_padded_positive_control_matches_four(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, guided_unmarked: bool
) -> None:
    paths, raws, guided, base = _early_season(
        tmp_path, _e5_raw(357.375), (331.5, 354.5), guided_unmarked=guided_unmarked
    )
    _fake_pipeline(monkeypatch, raws, guided=guided, baseline=base)
    result = intro_chapters.analyze_with_chapters(paths)
    assert result.status == "matched" and sorted(result.markers) == sorted([*EARLY, E5])
    assert result.diagnostics["chapter_guidance"]["mode"] == ("fallback_baseline" if guided_unmarked else "baseline")


@pytest.mark.parametrize("guided_unmarked", [False, True])
def test_r2_absent_chapters_keep_the_baseline_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, guided_unmarked: bool
) -> None:
    """Documented baseline behavior: no chapters at all is no evidence either way, the matcher's answer stands."""
    no_chapters = {"chapters": [], "format": {"duration": "352.375"}}
    paths, raws, guided, base = _early_season(tmp_path, no_chapters, E5_RECAP_MARKER, guided_unmarked=guided_unmarked)
    _fake_pipeline(monkeypatch, raws, guided=guided, baseline=base)
    result = intro_chapters.analyze_with_chapters(paths)
    assert result.diagnostics["chapter_guidance"]["episodes"][E5] == "no_chapters"
    assert result.status == "matched" and len(result.markers) == 4
    assert (result.markers[E5].start_s, result.markers[E5].end_s) == E5_RECAP_MARKER
