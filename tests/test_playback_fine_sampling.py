"""Fine video samples for the offline playback scorer (docs/PLAYBACK-SCORE.md "Fine samples").

``play.py --fine-sample MS`` makes the page's one heartbeat timer read the playhead every MS ms and carries those
readings on the normal 1 s tick as ``fine`` rows. These tests build such traces offline and check that a 0.5-1 s
freeze between two 1 s ticks no longer passes as smooth playback, that gaps, seeks and false progress are still
refused, and that play.py's page script and flag produce the format. No browsers, downloads, sleeps or production.
"""

# ruff: noqa: S603, S607 - node runs play.py's page script on a fake page, with arguments made here

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]
KIT = REPO / "scripts" / "sandbox"
sys.path.insert(0, str(KIT))

try:
    import play  # noqa: E402
except ImportError:  # public export: private test tooling, see private_only.txt
    play = None
try:
    import playback_score as ps  # noqa: E402
except ImportError:  # public export: private test tooling, see private_only.txt
    ps = None

START = 2.0
FPS = 24


def _steady(at: float) -> float:
    return at - START


def _freeze(since: float, seconds: float) -> Callable[[float], float]:
    """Media time that plays at speed 1 but stands still for ``seconds`` from wall time ``since``."""

    def pos(at: float) -> float:
        if at < since:
            return at - START
        if at < since + seconds:
            return since - START
        return at - START - seconds

    return pos


def _frames_of(pos: Callable[[float], float]) -> Callable[[float], int]:
    return lambda at: FPS + int(pos(at) * FPS)


def _trace(
    pos: Callable[[float], float] = _steady,
    *,
    frames: Callable[[float], int | None] | None = None,
    duration_s: int = 300,
    fine_ms: int | None = 250,
    keep_fine: Callable[[float], bool] = lambda at: True,
    drop_tick: Callable[[float], bool] = lambda at: False,
    extra_events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """A play.py play.json: 1 s ticks from START, each carrying the fine rows since the tick before it."""
    frames = frames or _frames_of(pos)
    events: list[dict[str, Any]] = [
        {"at": START - 0.1, "kind": "video", "what": "playing", "time": 0.0, "ready": 4, "paused": False},
        {"at": START, "kind": "frame", "time": 0.0, "media_time": 0.0, "ready": 4, "paused": False},
    ]
    for sec in range(duration_s + 1):
        at = round(START + sec, 3)
        if drop_tick(at):
            continue
        tick: dict[str, Any] = {
            "at": at,
            "kind": "tick",
            "time": round(pos(at), 2),
            "paused": False,
            "ahead": 25.0,
            "ready": 4,
            "frames": frames(at),
        }
        if fine_ms and sec:
            rows = []
            for k in range(1000 // fine_ms - 1, 0, -1):
                f_at = round(at - k * fine_ms / 1000, 3)
                if keep_fine(f_at):
                    rows.append([-k * fine_ms, round(pos(f_at), 2), frames(f_at), 0, 4])
            if rows:
                tick["fine"] = rows
        events.append(tick)
    events.extend(extra_events or [])
    events.sort(key=lambda e: e["at"])
    return {
        "first_frame": {"at": START, "kind": "frame", "time": 0.0, "media_time": 0.0},
        "presses": [{"what": "Play", "utc": "2026-12-17T10:00:00Z", "at": 0.0}],
        **({"fine_sample_ms": fine_ms} if fine_ms else {}),
        "events": events,
    }


def _score(tmp_path: Path, data: dict[str, Any], **cfg: Any) -> dict[str, Any]:
    path = tmp_path / "play.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return ps.score_trace(ps.load_trace(path), ps.ScoreConfig(**cfg) if cfg else None)


# ----- the stall 1 s ticks cannot see


def test_a_point9_second_freeze_between_two_ticks_passes_at_1hz_but_fails_with_fine_samples(tmp_path: Path) -> None:
    # Fails before fine samples: the ticks at 102 s and 103 s both moved (0.5 s, 0.6 s), so the freeze hid.
    pos = _freeze(102.5, 0.9)
    coarse = _score(tmp_path, _trace(pos, fine_ms=None))
    assert coarse["verdict"] == "pass"
    assert coarse["evidence"]["sub_cadence_silent_stall_blindspot"] is True

    fine = _score(tmp_path, _trace(pos))
    assert fine["verdict"] == "fail"
    assert "stalls_over_threshold" in fine["failure_reasons"]
    stalls = fine["sustained_playback"]["stalls_over_threshold"]
    assert stalls["count"] == 1
    assert stalls["events"][0]["start_at_s"] == pytest.approx(102.5, abs=0.02)
    assert stalls["events"][0]["duration_s"] == pytest.approx(0.9, abs=0.03)
    assert fine["evidence"]["sub_cadence_silent_stall_blindspot"] is False
    assert fine["evidence"]["fine_sample_count"] == 900


@pytest.mark.parametrize("since", [102.6, 102.85, 103.1])
def test_a_point6_second_freeze_is_measured_whole_not_cut_to_the_sample_grid(tmp_path: Path, since: float) -> None:
    # Two 250 ms frozen steps make only 0.5 s; the playhead's lag behind the wall clock says 0.6 s.
    score = _score(tmp_path, _trace(_freeze(since, 0.6)))
    stalls = score["sustained_playback"]["stalls_over_threshold"]
    assert score["verdict"] == "fail"
    assert stalls["count"] == 1
    assert stalls["events"][0]["duration_s"] == pytest.approx(0.6, abs=0.03)
    assert stalls["events"][0]["recovered"] is True


def test_500ms_rows_cannot_see_a_point6_second_freeze_so_they_flag_the_blindspot(tmp_path: Path) -> None:
    # The lead's counterexample on d695a559: the freeze 102.7-103.3 straddles the 500 ms samples 102.5/103.0/103.5,
    # each step still moves 0.2 s, and 500 ms rows passed with no warning. The rows cannot tell this from smooth
    # playback, so the scorer must not claim a stall either; it says the cadence is too coarse instead.
    pos = _freeze(102.7, 0.6)
    half = _score(tmp_path, _trace(pos, fine_ms=500))
    assert half["verdict"] == "pass"
    assert half["sustained_playback"]["stalls_over_threshold"]["count"] == 0
    assert half["evidence"]["sub_cadence_silent_stall_blindspot"] is True
    assert half["evidence"]["median_tick_cadence_s"] == pytest.approx(0.5)

    fine = _score(tmp_path, _trace(pos, fine_ms=250))
    assert fine["verdict"] == "fail"
    stalls = fine["sustained_playback"]["stalls_over_threshold"]
    assert stalls["count"] == 1
    assert stalls["events"][0]["duration_s"] == pytest.approx(0.6, abs=0.03)
    assert fine["evidence"]["sub_cadence_silent_stall_blindspot"] is False

    coarse = _score(tmp_path, _trace(pos, fine_ms=None))
    assert coarse["verdict"] == "pass"
    assert coarse["evidence"]["sub_cadence_silent_stall_blindspot"] is True


def test_a_clean_500ms_trace_still_scores_with_the_blindspot_flagged(tmp_path: Path) -> None:
    score = _score(tmp_path, _trace(fine_ms=500))
    assert score["verdict"] == "pass", score["failure_reasons"] + score["evidence"]["incomplete_reasons"]
    assert score["sustained_playback"]["active_playing_s"] == pytest.approx(300.0)
    assert score["evidence"]["fine_sample_count"] == 300
    assert score["evidence"]["sub_cadence_silent_stall_blindspot"] is True


def test_a_relaxed_threshold_needs_only_half_its_length_in_cadence(tmp_path: Path) -> None:
    # 1 Hz ticks are fine for a 2 s threshold (2 x 1 s <= 2 s) but not for 1.5 s.
    assert _score(tmp_path, _trace(fine_ms=None), stall_ms=2000)["evidence"][
        "sub_cadence_silent_stall_blindspot"
    ] is False
    assert _score(tmp_path, _trace(fine_ms=None), stall_ms=1500)["evidence"][
        "sub_cadence_silent_stall_blindspot"
    ] is True


@pytest.mark.parametrize("seconds", [0.55, 0.6, 0.75])
@pytest.mark.parametrize("since", [102.01, 102.13, 102.37, 102.49, 102.62, 102.7, 102.88, 102.99])
def test_250ms_catches_a_freeze_just_over_the_threshold_at_any_offset(
    tmp_path: Path, since: float, seconds: float
) -> None:
    # Offsets off the 250 ms grid: any freeze over 0.5 s holds one whole 250 ms step still, and the playhead's lag
    # behind the wall clock then measures its full length.
    score = _score(tmp_path, _trace(_freeze(since, seconds)))
    stalls = score["sustained_playback"]["stalls_over_threshold"]
    assert score["verdict"] == "fail"
    assert stalls["count"] == 1
    assert stalls["events"][0]["duration_s"] == pytest.approx(seconds, abs=0.03)
    assert score["evidence"]["sub_cadence_silent_stall_blindspot"] is False


def test_a_point4_second_freeze_stays_a_micro_stall(tmp_path: Path) -> None:
    score = _score(tmp_path, _trace(_freeze(150.3, 0.4)))
    assert score["verdict"] == "pass"
    assert score["sustained_playback"]["stalls_over_threshold"]["count"] == 0
    assert score["sustained_playback"]["micro_stalls_le_threshold_count"] >= 1
    assert score["sustained_playback"]["active_playing_s"] == pytest.approx(300.0)


def test_stutter_at_quarter_speed_is_still_slow_progress_with_fine_samples(tmp_path: Path) -> None:
    def pos(at: float) -> float:  # 3 s at quarter speed from 100 s: never still for one 250 ms step
        if at < 100:
            return at - START
        if at < 103:
            return 98 + (at - 100) / 4
        return at - START - 2.25

    for fine_ms in (None, 250):
        score = _score(tmp_path, _trace(pos, fine_ms=fine_ms))
        assert score["verdict"] == "fail"
        stalls = score["sustained_playback"]["stalls_over_threshold"]
        assert {s["source"] for s in stalls["events"]} == {"slow_progress_stall"}
        assert stalls["total_stall_s"] == pytest.approx(2.25, abs=0.1)


# ----- clean runs stay clean


def test_clean_five_minutes_with_fine_samples_passes_with_the_same_numbers(tmp_path: Path) -> None:
    coarse = _score(tmp_path, _trace(fine_ms=None))
    fine = _score(tmp_path, _trace())
    assert coarse["verdict"] == fine["verdict"] == "pass"
    assert fine["sustained_playback"]["active_playing_s"] == coarse["sustained_playback"]["active_playing_s"] == 300.0
    assert fine["first_video_progress"]["at_s"] == pytest.approx(2.25)
    assert fine["evidence"]["tick_count"] == coarse["evidence"]["tick_count"] == 301
    assert fine["evidence"]["fine_sample_count"] == 900
    assert fine["evidence"]["position_sample_count"] == 1201
    assert fine["evidence"]["median_tick_cadence_s"] == pytest.approx(0.25)
    assert coarse["evidence"]["fine_sample_count"] == 0


@pytest.mark.parametrize("fine_ms", [100, 125, 200])
def test_every_allowed_period_scores_a_clean_run_clean(tmp_path: Path, fine_ms: int) -> None:
    score = _score(tmp_path, _trace(fine_ms=fine_ms))
    assert score["verdict"] == "pass", score["failure_reasons"] + score["evidence"]["incomplete_reasons"]
    assert score["sustained_playback"]["active_playing_s"] == pytest.approx(300.0)


def test_a_frame_counter_that_updates_every_half_second_is_not_a_freeze(tmp_path: Path) -> None:
    # Fails without the frame window: each flat 250 ms step read as frozen video and dropped active time.
    score = _score(tmp_path, _trace(frames=lambda at: FPS + 12 * int((at - START) * 2)))
    assert score["verdict"] == "pass"
    assert score["first_video_progress"]["frozen_frames_detected"] is False
    assert score["sustained_playback"]["active_playing_s"] == 300.0


# ----- gaps, false progress and seeks are still refused


def test_a_gap_in_both_ticks_and_fine_samples_is_still_unscored(tmp_path: Path) -> None:
    missing = lambda at: 102.2 < at < 106.8  # noqa: E731
    score = _score(tmp_path, _trace(drop_tick=missing, keep_fine=lambda at: not missing(at)))
    assert score["verdict"] == "incomplete"
    assert "missing_sample_gaps" in score["evidence"]["incomplete_reasons"]
    assert score["evidence"]["missing_sample_gaps"][0]["gap_s"] == pytest.approx(5.0)
    assert score["sustained_playback"]["active_playing_s"] == pytest.approx(295.0)


def test_fine_samples_cannot_fill_a_gap_between_ticks_that_they_do_not_reach(tmp_path: Path) -> None:
    # Malformed (out-of-window) rows are dropped and counted, never trusted to cover missing ticks.
    data = _trace(drop_tick=lambda at: 102.5 < at < 106.5)
    for e in data["events"]:
        if e.get("kind") == "tick" and e["at"] == 107.0:
            e["fine"] = [[-5500, 99.5, 2412, 0, 4], [-250, 104.75, 2538, 0, 4]]
    score = _score(tmp_path, data)
    assert score["verdict"] == "incomplete"
    assert "missing_sample_gaps" in score["evidence"]["incomplete_reasons"]
    assert score["evidence"]["fine_samples_malformed"] == 1


def test_frames_frozen_while_the_clock_moves_still_fails_at_fine_cadence(tmp_path: Path) -> None:
    score = _score(tmp_path, _trace(frames=lambda at: 24, duration_s=20))
    assert score["verdict"] == "fail"
    assert "frozen_video_frames" in score["failure_reasons"]
    assert score["first_video_progress"]["observed"] is False


def test_a_brief_frame_freeze_while_the_clock_moves_is_a_stall(tmp_path: Path) -> None:
    clock = _steady
    frames = lambda at: _frames_of(clock)(min(at, 120.0) if at < 120.8 else at)  # noqa: E731
    score = _score(tmp_path, _trace(clock, frames=frames))
    assert score["verdict"] == "fail"
    events = score["sustained_playback"]["stalls_over_threshold"]["events"]
    assert [e["source"] for e in events] == ["frozen_frames"]
    assert events[0]["duration_s"] == pytest.approx(0.75, abs=0.03)


def test_an_unrecovered_seek_still_fails_with_fine_samples(tmp_path: Path) -> None:
    pos = lambda at: at - START if at < 22.0 else 500.0  # noqa: E731
    data = _trace(pos, frames=lambda at: FPS + int(min(at, 22.0) * FPS), duration_s=30)
    data["events"] += [
        {"at": 22.0, "kind": "step", "line": "STEP seek:500"},
        {"at": 22.05, "kind": "video", "what": "seeking", "time": 500.0, "ready": 1, "paused": False},
        {"at": 22.6, "kind": "video", "what": "seeked", "time": 500.0, "ready": 2, "paused": False},
    ]
    data["events"].sort(key=lambda e: e["at"])
    score = _score(tmp_path, data, target_seconds=20.0)
    assert score["verdict"] == "fail"
    assert "unrecovered_seek" in score["failure_reasons"]


def test_a_recovered_seek_is_timed_from_fine_samples_not_only_ticks(tmp_path: Path) -> None:
    def pos(at: float) -> float:
        if at < 22.0:
            return at - START
        if at < 23.6:
            return 500.0
        return 500.0 + at - 23.6

    def frames(at: float) -> int:
        return FPS + int((at if at < 22.0 else 22.0 + max(0.0, at - 23.6)) * FPS)

    data = _trace(pos, frames=frames, duration_s=40)
    data["events"] += [
        {"at": 22.0, "kind": "step", "line": "STEP seek:500"},
        {"at": 22.05, "kind": "video", "what": "seeking", "time": 500.0, "ready": 1, "paused": False},
        {"at": 23.5, "kind": "video", "what": "seeked", "time": 500.0, "ready": 4, "paused": False},
        {"at": 23.55, "kind": "video", "what": "playing", "time": 500.0, "ready": 4, "paused": False},
    ]
    data["events"].sort(key=lambda e: e["at"])
    score = _score(tmp_path, data, target_seconds=30.0)
    assert score["seek"]["status"] == "recovered"
    assert score["seek"]["events"][0]["recovered"] is True
    assert score["verdict"] == "pass", score["failure_reasons"] + score["evidence"]["incomplete_reasons"]


def test_malformed_fine_rows_are_skipped_and_counted(tmp_path: Path) -> None:
    data = _trace(duration_s=300)
    tick = next(e for e in data["events"] if e.get("kind") == "tick" and e["at"] == 50.0)
    tick["fine"] += [[250, 48.0, 1200, 0, 4], [-100, "x", 1, 0, 4], [-100, 47.9, -1, 0, 4], [-100, 47.9, 1, 2, 4],
                     [-100, 47.9], "junk", [-1000, 47.0, 1, 0, 4]]
    other = next(e for e in data["events"] if e.get("kind") == "tick" and e["at"] == 60.0)
    other["fine"] = {"not": "a list"}
    score = _score(tmp_path, data)
    assert score["verdict"] == "pass"
    assert score["evidence"]["fine_samples_malformed"] == 8
    assert score["evidence"]["fine_sample_count"] == 897
    assert "skipped 8 malformed fine sample(s)" in score["evidence"]["notes"]


def test_a_killed_events_jsonl_keeps_its_fine_samples(tmp_path: Path) -> None:
    t0 = 1797500000.0
    rows = [{"kind": "t0", "t": t0}]
    for e in _trace(_freeze(102.5, 0.9))["events"]:
        row = {k: v for k, v in e.items() if k != "at"}
        rows.append({**row, "t": t0 + e["at"]})
    path = tmp_path / "events.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    score = ps.score_trace(ps.load_trace(path))
    assert score["evidence"]["fine_sample_count"] == 900
    assert "stalls_over_threshold" in score["failure_reasons"]


def test_text_report_names_the_fine_samples(tmp_path: Path) -> None:
    text = ps.render_text(_score(tmp_path, _trace()))
    assert "fine_samples=900" in text
    assert "fine_samples" not in ps.render_text(_score(tmp_path, _trace(fine_ms=None)))


# ----- play.py: the flag and the page script


@pytest.mark.parametrize("flags", [[], ["--fine-sample", "250"], ["--fine-sample"]])
def test_sandbox_play_forwards_the_period_with_the_other_options(flags: list[str]) -> None:
    # Run the actual option loop and capture argv at the process boundary. No Docker, login or browser.
    script = (KIT / "sandbox.sh").read_text()
    cmd = script.split("cmd_play() {", 1)[1].split("\n}\n", 1)[0]
    harness = r"""
        set -eu
        KIT=kit PY=python BASE=fixture
        need_up() { :; }
        gpu_sandbox() { return 1; }
        dir_of() { echo fixture; }
        cmd_login() { :; }
        use_base() { :; }
        die() { echo "$*" >&2; exit 2; }
        setsid() { printf '%s\n' "$@"; }
    """ + "cmd_play() {" + cmd + '\n}\ncmd_play "$@"'
    args = ["file:Test film", "--watch", "360", "--steps", "wait:10,seek:60", *flags]
    run = subprocess.run(["bash", "-c", harness, "test", "demo", *args], capture_output=True, text=True, timeout=10)
    if flags == ["--fine-sample"]:
        assert run.returncode and "needs a value" in run.stderr and not run.stdout
    else:
        assert run.returncode == 0, run.stderr
        assert run.stdout.splitlines()[-len(args):] == args


@pytest.mark.parametrize("text", ["100", "125", "200", "250"])
def test_fine_sample_flag_takes_the_allowed_periods(text: str) -> None:
    assert play.fine_sample(text) == int(text)


@pytest.mark.parametrize("text", ["500", "300", "1000", "50", "abc", "-250", "250.0", ""])
def test_fine_sample_flag_refuses_anything_else(text: str) -> None:
    # 500 is refused: a 0.6 s freeze can straddle two 500 ms samples with each step still moving.
    with pytest.raises(Exception, match="one of 100, 125, 200, 250$"):
        play.fine_sample(text)


def test_the_fine_period_and_the_heartbeat_are_one_init_script() -> None:
    assert play.instrument(None) == play.INSTRUMENT
    script = play.instrument(250)
    assert script.startswith("window.__sbxFine = 250;\n")
    assert script.endswith(play.INSTRUMENT)


def _run_page(tmp_path: Path, fine: int | None, beats: int) -> dict[str, Any]:
    runner = tmp_path / "page.cjs"
    runner.write_text(textwrap.dedent("""
        let tick = null, every = null, now = 1000000, frames = 0;
        const video = { currentTime: 12, paused: false, readyState: 4, muted: false, volume: 1,
          buffered: { length: 1, start: () => 0, end: () => 40 }, addEventListener() {},
          getVideoPlaybackQuality: () => ({ totalVideoFrames: frames }) };
        global.window = {};
        global.document = { documentElement: {},
          querySelector: (sel) => sel === '#player-dialog[open] video' ? video : null, querySelectorAll: () => [] };
        global.MutationObserver = class { observe() {} };
        global.setInterval = (fn, ms) => { tick = fn; every = ms; };
        global.queueMicrotask = (fn) => fn();
        Date.now = () => now;
        eval(require('fs').readFileSync(process.argv[2], 'utf8'));
        for (let i = 0; i < +process.argv[3]; i++) {
          now += every; video.currentTime += every / 1000; frames += 6; tick();
        }
        console.log(JSON.stringify({ every, log: window.__sbxPlay }));
    """))
    page = tmp_path / "instrument.js"
    page.write_text(play.instrument(fine))
    args = ["node", str(runner), str(page), str(beats)]
    out = subprocess.run(args, capture_output=True, text=True, timeout=30, check=True)
    return json.loads(out.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="node runs play.py's page script on a fake page")
def test_the_page_carries_fine_rows_on_its_one_second_tick(tmp_path: Path) -> None:
    out = _run_page(tmp_path, 250, 8)
    ticks = [e for e in out["log"] if e["kind"] == "tick"]
    assert out["every"] == 250
    assert len(ticks) == 2
    assert [row[0] for row in ticks[0]["fine"]] == [-750, -500, -250]
    assert [row[1] for row in ticks[0]["fine"]] == [12.25, 12.5, 12.75]
    assert [row[2:] for row in ticks[0]["fine"]] == [[6, 0, 4], [12, 0, 4], [18, 0, 4]]
    assert ticks[0]["time"] == 13.0
    assert ticks[0]["frames"] == 24
    assert [row[1] for row in ticks[1]["fine"]] == [13.25, 13.5, 13.75]


@pytest.mark.skipif(not shutil.which("node"), reason="node runs play.py's page script on a fake page")
@pytest.mark.parametrize("fine", [None, 300, 500])
def test_the_page_keeps_its_1hz_tick_without_a_valid_fine_period(tmp_path: Path, fine: int | None) -> None:
    out = _run_page(tmp_path, fine, 3)
    ticks = [e for e in out["log"] if e["kind"] == "tick"]
    assert out["every"] == 1000
    assert len(ticks) == 3
    assert all("fine" not in t for t in ticks)
