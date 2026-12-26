"""Tests for the offline Skip Intro validation harness (scripts/intro_validate.py).

Everything here is SYNTHETIC: hand-written labels and predictions for the scoring rules, and
generated audio with known openings for the end-to-end blind ``predict`` then ``score`` run. No
real media, library index, network, server or UI is touched. Real-sample results live in
docs/INTRO-MATCH.md and are never produced by these tests.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

NAS = Path(__file__).resolve().parents[1]
SCRIPT_PATH = NAS / "scripts" / "intro_validate.py"
SYNTH_PATH = NAS / "tests" / "test_intro_match.py"


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


iv = _load("intro_validate_under_test", SCRIPT_PATH)


def _labels(seasons: dict[str, Any], evidence: str = "synthetic") -> dict[str, Any]:
    return iv.parse_labels({"evidence": evidence, "seasons": seasons})


def _marker(start: float, end: float) -> dict[str, float]:
    return {"start_s": start, "end_s": end}


FULL_COST = {
    "episodes_fingerprinted": 1,
    "fingerprint_failures": 0,
    "window_s": 600.0,
    "fingerprint_wall_s": {"median": 0.1, "max": 0.1},
    "fingerprint_cpu_s": {"median": 0.1, "max": 0.1},
    "match_cpu_s_total": 0.0,
}


OPENING_SEASON = {
    "expect": "opening",
    "episodes": {
        "A1": {"opening": [0.0, 30.0], "regions": []},
        "A2": {"opening": [40.0, 70.0], "regions": [["cold_open", 0.0, 40.0]]},
        "A3": {"opening": [20.0, 50.0], "regions": [["recap", 0.0, 20.0]]},
        "A4": {"opening": None, "negative": "cold_open", "regions": [["cold_open", 0.0, 90.0]]},
    },
}


# --------------------------------------------------------------------------------------------
# Scoring rules (synthetic labels and predictions)


def test_perfect_markers_score_clean() -> None:
    labels = _labels({"Season A": OPENING_SEASON})
    preds = {
        "Season A": {
            "status": "matched",
            "reason": "ok",
            "markers": {"A1": _marker(0.0, 30.0), "A2": _marker(40.0, 70.0), "A3": _marker(20.0, 50.0)},
            "skipped": {"A4": "no_match"},
        }
    }
    report = iv.score(labels, preds)
    assert report["evidence"] == "synthetic"
    assert report["denominators"] == {
        "seasons": 1,
        "seasons_expect_opening": 1,
        "seasons_expect_no_shared_opening": 0,
        "episodes": 4,
        "opening_episodes": 3,
        "negative_episodes": 1,
    }
    assert report["seasons"]["outcomes"] == {"matched": 1}
    assert report["openings"]["detected"] == 3
    assert report["openings"]["unmarked"] == 0
    assert report["openings"]["start_error"]["max_abs_s"] == 0.0
    assert report["openings"]["end_error"]["within_tolerance"] == 3
    assert report["openings"]["median_opening_covered"] == 1.0
    assert report["negatives"] == {"labelled": 1, "marked": 0, "unmarked": 1, "errors": 0}
    assert report["false_skips"]["episodes"] == 0
    a4 = next(row for row in report["episodes"] if row["episode"] == "A4")
    assert a4["outcome"] == "correct_no_marker"
    assert a4["why"] == "no_match"


def test_errors_at_both_ends_and_false_skip_attribution() -> None:
    labels = _labels({"Season A": OPENING_SEASON})
    preds = {
        "Season A": {
            "status": "matched",
            "reason": "ok",
            "markers": {
                "A1": _marker(1.5, 29.0),  # starts late (safe), ends early (safe): inside the opening
                "A2": _marker(35.0, 70.0),  # starts 5 s early: skips the end of the cold open
                "A3": _marker(20.0, 58.0),  # ends 8 s late: skips story nobody labelled
                "A4": _marker(10.0, 40.0),  # marks an episode with no opening at all
            },
            "skipped": {},
        }
    }
    report = iv.score(labels, preds, tolerance_s=1.0)
    start = report["openings"]["start_error"]
    end = report["openings"]["end_error"]
    assert start["n"] == end["n"] == 3
    assert start["early"] == 1 and start["late"] == 1 and start["within_tolerance"] == 1
    assert start["max_abs_s"] == 5.0
    assert end["late"] == 1 and end["early"] == 0 and end["within_tolerance"] == 2
    assert end["max_abs_s"] == 8.0
    assert report["negatives"]["marked"] == 1
    fs = report["false_skips"]
    assert fs["episodes"] == 3
    assert fs["seconds_total"] == pytest.approx(5.0 + 8.0 + 30.0)
    assert fs["episodes_by_region"] == {"cold_open": 2, "unlabelled": 1}
    rows = {row["episode"]: row for row in report["episodes"]}
    assert rows["A1"]["outcome"] == "detected"
    assert rows["A2"]["false_skip_over"] == {"cold_open": 5.0}
    assert rows["A3"]["false_skip_over"] == {"unlabelled": 8.0}
    assert rows["A4"]["reference"] == "negative:cold_open"


def test_small_overrun_within_tolerance_is_not_a_false_skip() -> None:
    labels = _labels({"Season A": OPENING_SEASON})
    preds = {"Season A": {"status": "matched", "markers": {"A1": _marker(0.0, 30.8)}, "skipped": {}}}
    report = iv.score(labels, preds, tolerance_s=1.0)
    assert report["false_skips"]["episodes"] == 0
    assert report["openings"]["unmarked"] == 2  # A2 and A3 had openings but no marker


def test_season_outcomes_for_abstention_rejection_and_false_match() -> None:
    def no_theme(letter: str) -> dict[str, Any]:
        episodes = {f"{letter}{i}": {"opening": None, "negative": "no_theme"} for i in range(1, 5)}
        return {"expect": "no_shared_opening", "episodes": episodes}

    labels = _labels({"Season A": OPENING_SEASON, "Season B": no_theme("B"), "Season C": no_theme("C")})
    preds = {
        "Season A": {"status": "rejected", "reason": "ambiguous_partial_segment", "markers": {}, "skipped": {}},
        "Season B": {"status": "rejected", "reason": "no_shared_segment", "markers": {}, "skipped": {}},
        "Season C": {"status": "matched", "reason": "ok", "markers": {"C1": _marker(0.0, 20.0)}, "skipped": {}},
        "Season Z": {"status": "rejected", "reason": "no_shared_segment", "markers": {}, "skipped": {}},
    }
    report = iv.score(labels, preds)
    assert report["seasons"]["outcomes"] == {"abstained": 1, "correct_rejection": 1, "false_match": 1}
    assert report["seasons"]["abstain_or_reject_reasons"] == {
        "ambiguous_partial_segment": 1,
        "no_shared_segment": 1,
    }
    assert report["openings"]["unmarked"] == 3
    assert report["negatives"] == {"labelled": 9, "marked": 1, "unmarked": 8, "errors": 0}
    assert report["false_skips"]["episodes_by_region"] == {"unlabelled": 1}
    assert report["unlabelled_prediction_seasons"] == 1


def test_missing_season_prediction_counts_without_crashing() -> None:
    labels = _labels({"Season A": OPENING_SEASON})
    report = iv.score(labels, {})
    assert report["seasons"]["outcomes"] == {"error_incomplete": 1}
    assert report["errors"] == {"episodes": 4, "seasons": 1, "by_reason": {"missing_prediction": 4}}
    assert report["openings"]["detected"] == 0 and report["openings"]["errors"] == 3
    assert report["negatives"]["errors"] == 1 and report["negatives"]["unmarked"] == 0
    assert report["openings"]["start_error"] == {"n": 0}
    assert iv.report_incomplete(report)


@pytest.mark.parametrize(
    ("doc", "needle"),
    [
        ({"seasons": {"Season A": OPENING_SEASON}}, "evidence"),
        ({"evidence": "maybe", "seasons": {"Season A": OPENING_SEASON}}, "evidence"),
        ({"evidence": "real", "seasons": {}}, "seasons"),
        ({"evidence": "real", "seasons": {"Season A": {"expect": "theme", "episodes": {"A1": {}}}}}, "expect"),
        ({"evidence": "real", "seasons": {"Season A": {"expect": "opening", "episodes": {}}}}, "needs episodes"),
        (
            {"evidence": "real", "seasons": {"Season A": {"expect": "opening", "episodes": {"A1": {"opening": None}}}}},
            "needs negative",
        ),
        (
            {
                "evidence": "real",
                "seasons": {
                    "Season A": {"expect": "opening", "episodes": {"A1": {"opening": [0, 9], "negative": "recap"}}}
                },
            },
            "cannot also be a negative",
        ),
        (
            {
                "evidence": "real",
                "seasons": {"Season A": {"expect": "opening", "episodes": {"A1": {"opening": [9, 3]}}}},
            },
            "start_s < end_s",
        ),
        (
            {
                "evidence": "real",
                "seasons": {
                    "Season A": {
                        "expect": "opening",
                        "episodes": {"A1": {"opening": [0, 9], "regions": [["song", 0, 1]]}},
                    }
                },
            },
            "region 0",
        ),
        (
            {
                "evidence": "real",
                "seasons": {"Season A": {"expect": "no_shared_opening", "episodes": {"A1": {"opening": [0, 9]}}}},
            },
            "cannot label openings",
        ),
    ],
)
def test_label_validation_rejects_bad_documents(doc: dict[str, Any], needle: str) -> None:
    with pytest.raises(iv.ValidationError, match=needle):
        iv.parse_labels(doc)


def test_markers_for_unlabelled_episodes_are_an_error() -> None:
    labels = _labels({"Season A": OPENING_SEASON})
    preds = {"Season A": {"status": "matched", "markers": {"A9": _marker(0.0, 30.0)}, "skipped": {}}}
    with pytest.raises(iv.ValidationError, match="unlabelled episodes"):
        iv.score(labels, preds)


def test_sealed_round_trip_strips_diagnostics_and_keeps_cost() -> None:
    raw = {
        "Season A": {
            "status": "matched",
            "reason": "ok",
            "intro_duration_s": 30.0,
            "markers": {"A1": _marker(0.0, 30.0)},
            "skipped": {},
            "diagnostics": {"match_mode": "standard", "pairs": [1, 2, 3]},
        }
    }
    cost = dict(FULL_COST)
    sealed = iv.sealed_predictions(raw, cost)
    assert "diagnostics" not in json.dumps(sealed)
    assert sealed["sealed_predictions"]["Season A"]["match_mode"] == "standard"
    preds, got_cost = iv.unseal_predictions(json.loads(json.dumps(sealed)))
    assert got_cost == cost
    assert preds["Season A"]["markers"]["A1"] == _marker(0.0, 30.0)
    plain, no_cost = iv.unseal_predictions(iv._strip_diagnostics(raw))
    assert no_cost is None and plain["Season A"]["status"] == "matched"
    with pytest.raises(iv.ValidationError):
        iv.unseal_predictions([1, 2])
    with pytest.raises(iv.ValidationError):
        iv.unseal_predictions({"sealed_predictions": [1], "cost": FULL_COST})
    partial = {"episodes_fingerprinted": 1, "fingerprint_failures": 0}
    with pytest.raises(iv.ValidationError, match="missing field"):
        iv.sealed_predictions(raw, partial)
    with pytest.raises(iv.ValidationError, match="missing field"):
        iv.unseal_predictions({"sealed_predictions": sealed["sealed_predictions"], "cost": partial})
    with pytest.raises(iv.ValidationError, match="missing field"):
        iv.unseal_predictions({"sealed_predictions": sealed["sealed_predictions"]})


def test_template_is_blank_and_valid(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"seasons": {"Season A": {"A1": "/x/one.mkv", "A2": "/x/two.mkv"}}}))
    out = tmp_path / "labels.json"
    assert iv.main(["template", "--manifest", str(manifest), "--evidence", "synthetic", "--out", str(out)]) == 0
    text = out.read_text()
    assert "/x/" not in text and ".mkv" not in text
    assert out.stat().st_mode & 0o777 == 0o600
    parsed = iv.parse_labels(json.loads(text))
    assert parsed["seasons"]["Season A"]["episodes"]["A1"]["negative"] == "no_theme"


def test_cli_bad_labels_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps({"seasons": {}}))
    preds = tmp_path / "preds.json"
    preds.write_text("{}")
    assert iv.main(["score", "--labels", str(labels), "--predictions", str(preds)]) == 2
    assert "evidence" in capsys.readouterr().err


# --------------------------------------------------------------------------------------------
# R2: denominators, per-edge false-skip rule and the six scorer mutations (synthetic)

OPEN_EP = {"opening": [10, 40]}
NEG_EP = {"opening": None, "negative": "cold_open"}


def _score(episodes: list[dict[str, Any]], markers: list[list[float]], tolerance: float = 1) -> dict[str, Any]:
    """The desk's helper: generated episode IDs A1.., partial costs dict, markers on the first episodes."""
    episode_docs = {f"A{i}": episode for i, episode in enumerate(episodes, 1)}
    labels = iv.parse_labels(
        {"evidence": "synthetic", "seasons": {"Season A": {"expect": "opening", "episodes": episode_docs}}}
    )
    marks = {f"A{i}": {"start_s": a, "end_s": b} for i, (a, b) in enumerate(markers, 1)}
    predictions = {"Season A": {"status": "matched", "markers": marks}}
    return iv.score(labels, predictions, tolerance_s=tolerance, costs={"window_s": 600})


def test_late_opening_is_a_known_miss_outside_the_window() -> None:
    # kills: late openings dropped from the known-overall denominator
    report = _score([OPEN_EP, OPEN_EP, OPEN_EP, {"opening": [700, 730]}, NEG_EP, NEG_EP], [[10, 40]] * 3)
    recall = report["recall"]
    assert recall["inside_window"] == {"labelled": 3, "detected": 3}
    assert recall["outside_window"] == {"labelled": 1, "detected": 0}
    assert recall["known_overall"] == {"labelled": 4, "detected": 3}
    assert recall["late_missed"] == 1
    assert recall["windows_without_opening"] == {"labelled": 3, "marked": 0}
    assert recall["window_s"] == 600 and recall["window_assumed"] is False
    summary = iv.format_summary(report)
    assert "3/3 inside the first 600 s window; 3/4 known overall (1 outside the window missed)" in summary


def test_summary_uses_labelled_denominators_and_na_for_empty() -> None:
    # kills: inside-window ratio printed over its own numerator
    report = _score([OPEN_EP, OPEN_EP, OPEN_EP], [[10, 40], [10, 40]])
    summary = iv.format_summary(report)
    assert "2/3 inside the first" in summary and "2/3 known overall" in summary
    assert "windows without an opening marked N/A (0 labelled)" in summary
    assert "Negatives marked: N/A (0 labelled)" in summary
    assert "0/0" not in summary


def test_unknown_beyond_labelled_range_is_counted_apart() -> None:
    unknown = {"opening": None, "negative": "other", "labelled_to_s": 600}
    report = _score([OPEN_EP, OPEN_EP, OPEN_EP, unknown, unknown], [[10, 40]] * 3)
    assert report["recall"]["unknown_beyond_labelled"] == 2
    assert report["recall"]["known_overall"] == {"labelled": 3, "detected": 3}
    assert "2 unknown past the labelled range" in iv.format_summary(report)


def test_edge_exactly_at_tolerance_is_not_a_false_skip() -> None:
    # kills: strict > changed to >=
    report = _score([OPEN_EP], [[9, 41]])
    assert report["false_skips"]["episodes"] == 0
    assert report["openings"]["detected"] == 1


def test_tolerance_is_per_edge_not_aggregate() -> None:
    report = _score([OPEN_EP], [[9.25, 40.75]])
    assert report["false_skips"]["episodes"] == 0
    assert report["episodes"][0]["outside_opening_s"] == 1.5
    report = _score([OPEN_EP], [[8.5, 40]])
    assert report["false_skips"]["episodes"] == 1


def test_partial_marker_lowers_median_coverage() -> None:
    # kills: median coverage forced to 100%
    report = _score([OPEN_EP], [[10, 25]])
    assert report["openings"]["median_opening_covered"] == 0.5


def test_late_error_within_tolerance_is_not_counted_late() -> None:
    # kills: late errors compared with 0 instead of the tolerance
    end = _score([OPEN_EP], [[10, 40.5]])["openings"]["end_error"]
    assert end["late"] == 0 and end["within_tolerance"] == 1 and end["early"] == 0
    start = _score([OPEN_EP], [[9.5, 40]])["openings"]["start_error"]
    assert start["early"] == 0 and start["within_tolerance"] == 1


def test_any_positive_mark_in_a_negative_window_is_a_false_skip() -> None:
    # kills: short negative marks (<= 15 s) ignored
    report = _score([NEG_EP], [[10, 10.5]])
    assert report["false_skips"]["episodes"] == 1
    assert report["negatives"]["marked"] == 1
    assert report["recall"]["windows_without_opening"] == {"labelled": 1, "marked": 1}


def test_disjoint_marker_never_earns_detection() -> None:
    report = _score([OPEN_EP], [[100, 120]])
    assert report["openings"]["detected"] == 0
    assert report["openings"]["false_skip"] == 1
    assert report["recall"]["inside_window"] == {"labelled": 1, "detected": 0}


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1.0, 31.0, True, "1"])
def test_tolerance_must_be_finite_and_bounded(bad: Any) -> None:
    with pytest.raises(iv.ValidationError):
        _score([NEG_EP], [[10, 10.5]], tolerance=bad)


def test_cli_tolerance_and_window_bounds_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for argv in (
        ["score", "--labels", "L", "--predictions", "P", "--tolerance", "nan"],
        ["score", "--labels", "L", "--predictions", "P", "--tolerance", "1e400"],
        ["predict", "--manifest", "M", "--out", "O", "--window", "99999"],
        ["predict", "--manifest", "M", "--out", "O", "--window", "nan"],
        ["predict", "--manifest", "SECRET-ARG", "--bogus"],
    ):
        with pytest.raises(SystemExit) as info:
            iv.main(argv)
        assert info.value.code == 2
        err = capsys.readouterr().err
        assert err == "error: invalid arguments (see --help)\n"


# --------------------------------------------------------------------------------------------
# R2: strict validation, sanitized errors, private outputs, bounds (synthetic)


def test_empty_or_unsafe_anonymous_ids_are_refused(tmp_path: Path) -> None:
    media = tmp_path / "synthetic-id.txt"
    media.write_text("x")
    for ep_id in ("", " ", "a/b", "x" * 33, "../e", "synthetic-id"):
        with pytest.raises(iv.ValidationError) as info:
            iv.parse_manifest({"seasons": {"Season A": {ep_id: str(media)}}})
        assert "synthetic-id.txt" not in str(info.value) and str(tmp_path) not in str(info.value)
    with pytest.raises(iv.ValidationError):
        iv.parse_manifest({"seasons": {"Season A": {"A1": ""}}})
    with pytest.raises(iv.ValidationError):
        iv.parse_manifest({"seasons": {"Season A": {"A1": "a\0b"}}})
    with pytest.raises(iv.ValidationError, match="episode IDs must be"):
        iv.parse_labels(
            {"evidence": "synthetic", "seasons": {"Season A": {"expect": "opening", "episodes": {True: NEG_EP}}}}
        )


def test_unknown_reason_codes_and_free_text_are_refused() -> None:
    labels = _labels({"Season A": {"expect": "opening", "episodes": {"A1": NEG_EP}}})
    for pred in (
        {"status": "rejected", "reason": "/home/user/show.mkv", "markers": {}, "skipped": {}},
        {"status": "matched", "markers": {}, "skipped": {"A1": "Traceback (most recent call last)"}},
        {"status": "weird", "markers": {}, "skipped": {}},
    ):
        with pytest.raises(iv.ValidationError) as info:
            iv.score(labels, {"Season A": pred})
        assert "/home/" not in str(info.value) and "Traceback" not in str(info.value)


def test_cli_errors_never_echo_paths(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    secret = tmp_path / "SYNTHETIC_SENTINEL-labels.json"
    preds = tmp_path / "SYNTHETIC_SENTINEL-preds.json"
    preds.write_text("{}")
    assert iv.main(["score", "--labels", str(secret), "--predictions", str(preds)]) == 2
    captured = capsys.readouterr()
    assert "SYNTHETIC_SENTINEL" not in captured.err + captured.out
    assert captured.err == "error: cannot read labels file: FileNotFoundError\n"
    bad = tmp_path / "SYNTHETIC_SENTINEL-bad.json"
    bad.write_text('{"evidence": "synthetic", "seasons": {"SYNTHETIC_SENTINEL/x": {}}}')
    assert iv.main(["score", "--labels", str(bad), "--predictions", str(preds)]) == 2
    captured = capsys.readouterr()
    assert "SYNTHETIC_SENTINEL" not in captured.err + captured.out


def test_template_refuses_symlink_and_existing_outputs(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"seasons": {"Season A": {"A1": "/x/one.mkv"}}}))
    target = tmp_path / "target.txt"
    target.write_text("keep me\n")
    target.chmod(0o644)
    link = tmp_path / "link.json"
    link.symlink_to(target)
    assert iv.main(["template", "--manifest", str(manifest), "--evidence", "synthetic", "--out", str(link)]) == 2
    assert target.read_text() == "keep me\n"
    assert target.stat().st_mode & 0o777 == 0o644
    dangling = tmp_path / "dangling.json"
    dangling.symlink_to(tmp_path / "nowhere.json")
    assert iv.main(["template", "--manifest", str(manifest), "--evidence", "synthetic", "--out", str(dangling)]) == 2
    assert not (tmp_path / "nowhere.json").exists()
    existing = tmp_path / "existing.json"
    existing.write_text("old\n")
    existing.chmod(0o644)
    assert iv.main(["template", "--manifest", str(manifest), "--evidence", "synthetic", "--out", str(existing)]) == 2
    assert existing.read_text() == "old\n" and existing.stat().st_mode & 0o777 == 0o644
    with pytest.raises(iv.ValidationError, match="must differ"):
        iv.check_new_outputs([tmp_path / "a.json", tmp_path / "." / "a.json"])
    with pytest.raises(iv.ValidationError, match="already exists"):
        iv.write_new(existing, b"x")
    with pytest.raises(iv.ValidationError, match="already exists"):
        iv.write_new(link, b"x")
    assert target.read_text() == "keep me\n"


def test_fingerprint_failures_fail_closed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    labels = tmp_path / "labels.json"
    labels.write_text(
        json.dumps(
            {
                "evidence": "synthetic",
                "seasons": {
                    "Season A": {
                        "expect": "no_shared_opening",
                        "episodes": {"A1": {"opening": None, "negative": "no_theme"}},
                    }
                },
            }
        )
    )
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"seasons": {"Season A": {"A1": str(tmp_path / "missing.mkv")}}}))
    assert (
        iv.main(["run", "--manifest", str(manifest), "--labels", str(labels), "--json", "--ffmpeg", "/bin/true"]) == 1
    )
    report = json.loads(capsys.readouterr().out)
    assert report["seasons"]["outcomes"] == {"error_incomplete": 1}
    assert report["errors"] == {"episodes": 1, "seasons": 1, "by_reason": {"fingerprint_failed": 1}}
    assert report["negatives"]["unmarked"] == 0 and report["negatives"]["errors"] == 1
    assert "correct_rejection" not in json.dumps(report)


def test_input_and_count_bounds(tmp_path: Path) -> None:
    big = tmp_path / "big.json"
    big.write_text(json.dumps({"pad": "x" * (iv.MAX_INPUT_BYTES + 1)}))
    with pytest.raises(iv.ValidationError, match="larger than"):
        iv._read_json(big, "labels")
    with pytest.raises(iv.ValidationError, match="not a regular file"):
        iv._read_json(tmp_path, "labels")
    too_many = {f"A{i}": NEG_EP for i in range(1, iv.MAX_EPISODES_PER_SEASON + 2)}
    with pytest.raises(iv.ValidationError, match="more than 24 episodes"):
        _labels({"Season A": {"expect": "opening", "episodes": too_many}})
    seasons = {
        f"Season {c}": {"expect": "opening", "episodes": {f"{c}{i}": NEG_EP for i in range(1, 21)}} for c in "ABCD"
    }
    with pytest.raises(iv.ValidationError, match="more than 64 episodes"):
        _labels(seasons)
    with pytest.raises(iv.ValidationError, match="more than 16 seasons"):
        _labels({f"Season {c}": {"expect": "opening", "episodes": {f"{c}1": NEG_EP}} for c in "ABCDEFGHIJKLMNOPQ"})
    with pytest.raises(iv.ValidationError, match="not valid JSON"):
        iv.parse_json_text('{"a": 1, "a": 2}', "labels")
    with pytest.raises(iv.ValidationError):
        iv.parse_json_text('{"a": NaN}', "labels")
    with pytest.raises(iv.ValidationError):
        iv.parse_json_text('{"a": ' + "9" * 400 + "}", "labels")
    with pytest.raises(iv.ValidationError, match="exceeds"):
        iv.check_budget(900.0, 64)
    iv.check_budget(600.0, 64)
    with pytest.raises(iv.ValidationError, match="output would exceed"):
        iv.serialize({"pad": "x" * iv.MAX_OUTPUT_BYTES})


def test_report_size_is_bounded_by_the_input_caps() -> None:
    # the worst legal labels (64 episodes x 8 regions) stay far below the output cap
    regions = [["story", float(i), float(i) + 0.5] for i in range(iv.MAX_REGIONS)]
    seasons = {
        f"Season {c}": {
            "expect": "opening",
            "episodes": {f"{c}{i}": {"opening": [100, 130], "regions": regions} for i in range(1, 17)},
        }
        for c in "ABCD"
    }
    labels = _labels(seasons)
    preds = {
        f"Season {c}": {
            "status": "matched",
            "markers": {f"{c}{i}": _marker(0.0, 200.0) for i in range(1, 17)},
            "skipped": {},
        }
        for c in "ABCD"
    }
    payload = iv.serialize(iv.score(labels, preds))
    assert len(payload) < iv.MAX_OUTPUT_BYTES // 8


def test_malformed_documents_give_controlled_errors() -> None:
    with pytest.raises(iv.ValidationError, match="nests deeper"):
        iv.parse_json_text("[" * 1500 + "]" * 1500, "labels")
    with pytest.raises(iv.ValidationError, match="not valid JSON"):
        iv.parse_json_text("{", "labels")
    labels = _labels({"Season A": {"expect": "opening", "episodes": {"A1": OPEN_EP}}})
    with pytest.raises(iv.ValidationError, match="missing field"):
        iv.score(labels, {"Season A": {"status": "matched", "markers": {"A1": {"start_s": 10}}, "skipped": {}}})
    with pytest.raises(iv.ValidationError, match="start_s < end_s"):
        iv.score(labels, {"Season A": {"status": "matched", "markers": {"A1": _marker(40, 10)}, "skipped": {}}})
    with pytest.raises(iv.ValidationError, match="start_s < end_s"):
        iv.score(labels, {"Season A": {"status": "matched", "markers": {"A1": _marker(10, 10)}, "skipped": {}}})
    with pytest.raises(iv.ValidationError):
        iv.score(labels, {"Season A": {"status": "matched", "markers": {"A1": _marker(10, 10**400)}, "skipped": {}}})
    with pytest.raises(iv.ValidationError, match="missing field opening"):
        _labels({"Season A": {"expect": "opening", "episodes": {"A1": {}}}})
    report = _score([OPEN_EP], [[10, 40]])
    summary = iv.format_summary(report)  # partial cost: no crash, no Cost line
    assert "Cost:" not in summary


def test_matcher_reason_codes_match_the_allow_list() -> None:
    source = (NAS / "scripts" / "intro_match.py").read_text()
    tree = ast.parse(source)
    pattern = re.compile(r"(ambiguous|inconsistent|insufficient|no|short_theme_not|conservative|silent)_[a-z_]+")
    found = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and pattern.fullmatch(node.value)
    }
    assert found
    assert found <= iv.MATCHER_REASONS


# --------------------------------------------------------------------------------------------
# R2: bounded fingerprint child (fake ffmpeg scripts, no media)


def _fake_ffmpeg(tmp_path: Path, body: str) -> str:
    script = tmp_path / "fake-ffmpeg"
    script.write_text("#!/bin/sh\n" + body + "\n")
    script.chmod(0o700)
    return str(script)


@pytest.fixture
def fake_input(tmp_path: Path) -> Path:
    path = tmp_path / "input.bin"
    path.write_bytes(b"\0" * 16)
    return path


@pytest.mark.parametrize(
    ("body", "reason", "timeout"),
    [
        ("exec sleep 30", "fingerprint_timeout", 1.0),
        ("exec head -c 4000000 /dev/zero", "fingerprint_output_too_large", 30.0),
        ("exit 3", "fingerprint_failed", 30.0),
        ("exit 0", "fingerprint_failed", 30.0),
    ],
)
def test_bounded_fingerprint_failures(tmp_path: Path, fake_input: Path, body: str, reason: str, timeout: float) -> None:
    im = iv._load_intro_match()
    cfg = im.MatchConfig(window_s=30)
    with pytest.raises(iv.FingerprintFailure) as info:
        iv.fingerprint_bounded(im, fake_input, "A1", cfg, _fake_ffmpeg(tmp_path, body), timeout_s=timeout)
    assert info.value.reason == reason


def test_bounded_fingerprint_uses_file_protocol_and_regular_files(tmp_path: Path, fake_input: Path) -> None:
    im = iv._load_intro_match()
    cfg = im.MatchConfig(window_s=30)
    argv_log = tmp_path / "argv.txt"
    ffmpeg = _fake_ffmpeg(tmp_path, f'for a in "$@"; do printf "%s\\n" "$a"; done > {argv_log}\nhead -c 4000 /dev/zero')
    fp = iv.fingerprint_bounded(im, fake_input, "A1", cfg, ffmpeg)
    assert fp.episode_id == "A1" and len(fp.hashes) == 1000
    argv = argv_log.read_text().splitlines()
    assert argv[argv.index("-i") + 1] == "file:" + str(fake_input.resolve())
    assert "-nostdin" in argv
    for bad in (tmp_path, tmp_path / "missing.bin"):
        with pytest.raises(iv.FingerprintFailure):
            iv.fingerprint_bounded(im, bad, "A1", cfg, ffmpeg)
    with pytest.raises(iv.FingerprintFailure):
        iv.fingerprint_bounded(im, fake_input, "A1", cfg, "no-such-ffmpeg-binary")


# --------------------------------------------------------------------------------------------
# End to end on synthetic audio: blind predict, then score


def _ffmpeg_has_chromaprint() -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    proc = subprocess.run(  # noqa: S603 - explicit argv
        [ffmpeg, "-hide_banner", "-muxers"], capture_output=True, text=True, check=False
    )
    return "chromaprint" in proc.stdout


@pytest.mark.skipif(not _ffmpeg_has_chromaprint(), reason="ffmpeg with the chromaprint muxer is required")
def test_blind_predict_then_score_on_synthetic_audio(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    synth = _load("intro_match_synth_helpers", SYNTH_PATH)
    media = tmp_path / "private-media"
    media.mkdir()
    theme = synth._synth_music(42, 22.0)
    colds = [None, synth._synth_music(101, 6.0), synth._synth_music(102, 16.0), synth._synth_music(103, 27.0)]
    truth = {"A1": (0.0, 22.0), "A2": (6.0, 28.0), "A3": (16.0, 38.0), "A4": (27.0, 49.0)}
    manifest: dict[str, dict[str, str]] = {"Season A": {}, "Season B": {}}
    labels: dict[str, Any] = {
        "evidence": "synthetic",
        "seasons": {
            "Season A": {"expect": "opening", "episodes": {}},
            "Season B": {"expect": "no_shared_opening", "episodes": {}},
        },
    }
    for idx, ep_id in enumerate(("A1", "A2", "A3", "A4")):
        body = synth._synth_music(201 + idx, 20.0)
        chunks = [theme, body] if colds[idx] is None else [colds[idx], theme, body]
        path = synth._write_wav(media / f"secret-show-s01e0{idx + 1}.wav", synth._concat(*chunks))
        manifest["Season A"][ep_id] = str(path)
        regions = [] if colds[idx] is None else [["cold_open", 0.0, truth[ep_id][0]]]
        labels["seasons"]["Season A"]["episodes"][ep_id] = {"opening": list(truth[ep_id]), "regions": regions}
    for idx, ep_id in enumerate(("B1", "B2", "B3", "B4")):
        path = synth._write_wav(media / f"secret-other-s02e0{idx + 1}.wav", synth._synth_music(301 + idx, 55.0))
        manifest["Season B"][ep_id] = str(path)
        labels["seasons"]["Season B"]["episodes"][ep_id] = {"opening": None, "negative": "no_theme"}

    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps({"seasons": manifest}))
    labels_path = tmp_path / "labels.json"
    labels_path.write_text(json.dumps(labels))
    sealed_path = tmp_path / "sealed.json"
    report_path = tmp_path / "report.json"

    assert iv.main(["predict", "--manifest", str(manifest_path), "--out", str(sealed_path), "--window", "120"]) == 0
    predict_out = capsys.readouterr().out
    sealed_text = sealed_path.read_text()
    assert sealed_path.stat().st_mode & 0o777 == 0o600
    for leak in (str(media), "secret-", ".wav"):
        assert leak not in sealed_text and leak not in predict_out

    assert (
        iv.main(["score", "--labels", str(labels_path), "--predictions", str(sealed_path), "--out", str(report_path)])
        == 0
    )
    summary = capsys.readouterr().out
    assert summary.startswith("Evidence: SYNTHETIC")
    assert "Cost: 8 files" in summary
    report = json.loads(report_path.read_text())
    for leak in (str(media), "secret-", ".wav"):
        assert leak not in json.dumps(report) and leak not in summary

    assert report["evidence"] == "synthetic"
    assert report["seasons"]["outcomes"] == {"correct_rejection": 1, "matched": 1}
    assert report["openings"]["detected"] == 4
    assert report["negatives"] == {"labelled": 4, "marked": 0, "unmarked": 4, "errors": 0}
    assert report["errors"]["episodes"] == 0
    assert report["false_skips"]["episodes"] == 0
    # The matcher is conservative: it may start a little late or end a little early, never the reverse.
    assert report["openings"]["start_error"]["early"] == 0
    assert report["openings"]["end_error"]["late"] == 0
    assert report["openings"]["start_error"]["max_abs_s"] <= 2.2
    assert report["openings"]["end_error"]["max_abs_s"] <= 2.2
    cost = report["cost"]
    assert cost["episodes_fingerprinted"] == 8 and cost["fingerprint_failures"] == 0
    assert cost["window_s"] == 120.0


@pytest.mark.skipif(not _ffmpeg_has_chromaprint(), reason="ffmpeg with the chromaprint muxer is required")
def test_bounded_fingerprint_matches_the_matcher(tmp_path: Path) -> None:
    synth = _load("intro_match_synth_helpers", SYNTH_PATH)
    path = synth._write_wav(tmp_path / "synthetic.wav", synth._synth_music(7, 40.0))
    im = iv._load_intro_match()
    cfg = im.MatchConfig(window_s=60)
    ours = iv.fingerprint_bounded(im, path, "A1", cfg, shutil.which("ffmpeg") or "ffmpeg")
    theirs = im.fingerprint_episode(path, window_s=60, ffmpeg_bin="ffmpeg", episode_id="A1", config=cfg)
    assert ours.hashes == theirs.hashes
    assert ours.active_mask == theirs.active_mask


# --------------------------------------------------------------------------------------------
# R2 final (2): only generated IDs ("Season A", "A1") reach any output (synthetic)

SENTINEL = "SYNTHETIC_SENTINEL"


def test_reviewer_sentinel_manifest_is_refused_before_any_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    media = tmp_path / "synthetic-id.txt"
    media.write_text("x")
    out = tmp_path / "sealed.json"
    manifest = tmp_path / "manifest.json"
    for seasons in (
        {"S": {SENTINEL: str(media)}},  # the reviewer's repro
        {"Season A": {SENTINEL: str(media)}},
        {SENTINEL: {"A1": str(media)}},
    ):
        manifest.write_text(json.dumps({"seasons": seasons}))
        assert iv.main(["predict", "--manifest", str(manifest), "--out", str(out), "--ffmpeg", "/bin/false"]) == 2
        captured = capsys.readouterr()
        assert SENTINEL not in captured.out + captured.err
        assert not out.exists()


def test_sentinel_ids_in_labels_and_predictions_are_refused_without_echo(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for seasons in (
        {SENTINEL: {"expect": "opening", "episodes": {"A1": NEG_EP}}},
        {"Season A": {"expect": "opening", "episodes": {SENTINEL: NEG_EP}}},
    ):
        with pytest.raises(iv.ValidationError) as info:
            _labels(seasons)
        assert SENTINEL not in str(info.value)
    labels = _labels({"Season A": {"expect": "opening", "episodes": {"A1": NEG_EP}}})
    bad_predictions = (
        {SENTINEL: {"status": "rejected", "markers": {}, "skipped": {}}},
        {"Season A": {"status": "rejected", "markers": {}, "skipped": {SENTINEL: "no_match"}}},
        {"Season A": {"status": "matched", "markers": {SENTINEL: _marker(0.0, 30.0)}, "skipped": {}}},
        {
            "Season A": {
                "status": "matched",
                "markers": {"A1": {**_marker(0.0, 30.0), "episode_id": SENTINEL}},
                "skipped": {},
            }
        },
    )
    for preds in bad_predictions:
        with pytest.raises(iv.ValidationError) as info:
            iv.score(labels, preds)
        assert SENTINEL not in str(info.value)
    labels_path = tmp_path / "labels.json"
    labels_path.write_text(
        json.dumps(
            {"evidence": "synthetic", "seasons": {"Season A": {"expect": "opening", "episodes": {"A1": NEG_EP}}}}
        )
    )
    preds_path = tmp_path / "preds.json"
    report_path = tmp_path / "report.json"
    for preds in bad_predictions:
        preds_path.write_text(json.dumps(iv.sealed_predictions({}, FULL_COST) | {"sealed_predictions": preds}))
        argv = ["score", "--labels", str(labels_path), "--predictions", str(preds_path), "--out", str(report_path)]
        assert iv.main(argv) == 2
        captured = capsys.readouterr()
        assert SENTINEL not in captured.out + captured.err
        assert not report_path.exists()


@pytest.mark.parametrize(
    ("season_id", "ep_id"),
    [
        ("Season A", "B1"),  # another season's letter
        ("Season A", "A0"),
        ("Season A", "A01"),
        ("Season A", "A25"),
        ("Season A", "a1"),
        ("Season A", "A1 "),
        ("Season A", "1"),
        ("Season A", 1),
        ("season a", "A1"),
        ("Season AA", "A1"),
        ("Season 1", "A1"),
        ("S", "A1"),
        ("E1", "A1"),
    ],
)
def test_only_generated_ids_are_accepted(season_id: Any, ep_id: Any) -> None:
    with pytest.raises(iv.ValidationError) as info:
        iv.parse_manifest({"seasons": {season_id: {ep_id: "/x/synthetic.mkv"}}})
    assert "synthetic.mkv" not in str(info.value)
    with pytest.raises(iv.ValidationError):
        _labels({season_id: {"expect": "opening", "episodes": {ep_id: NEG_EP}}})
    with pytest.raises(iv.ValidationError):
        iv.parse_predictions(
            {season_id: {"status": "rejected", "markers": {}, "skipped": {ep_id: "no_match"}}}, from_file=False
        )


def test_generated_id_bounds_are_accepted() -> None:
    manifest = iv.parse_manifest({"seasons": {"Season A": {"A24": "/x/one.mkv"}, "Season Z": {"Z1": "/x/two.mkv"}}})
    assert {season: list(episodes) for season, episodes in manifest.items()} == {
        "Season A": ["A24"],
        "Season Z": ["Z1"],
    }


def test_valid_multi_episode_predict_then_score_keeps_associations(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A fake ffmpeg prints steady fingerprints, so the matcher rejects every season the same way; what this
    # pins is the plumbing: each labelled episode gets its own row, under its own season, through sealing.
    ffmpeg = _fake_ffmpeg(tmp_path, "head -c 4000 /dev/zero")
    media = tmp_path / f"{SENTINEL}-media"
    media.mkdir()
    manifest: dict[str, dict[str, str]] = {}
    labels: dict[str, Any] = {"evidence": "synthetic", "seasons": {}}
    for letter in "AB":
        season = f"Season {letter}"
        manifest[season] = {}
        labels["seasons"][season] = {"expect": "no_shared_opening", "episodes": {}}
        for i in range(1, 4):
            path = media / f"{SENTINEL}-{letter}{i}.bin"
            path.write_bytes(bytes([i]) * 16)
            manifest[season][f"{letter}{i}"] = str(path)
            labels["seasons"][season]["episodes"][f"{letter}{i}"] = {"opening": None, "negative": "no_theme"}
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps({"seasons": manifest}))
    labels_path = tmp_path / "labels.json"
    labels_path.write_text(json.dumps(labels))
    sealed_path = tmp_path / "sealed.json"
    report_path = tmp_path / "report.json"

    argv = ["predict", "--manifest", str(manifest_path), "--out", str(sealed_path), "--window", "30"]
    assert iv.main([*argv, "--ffmpeg", ffmpeg]) == 0
    sealed = json.loads(sealed_path.read_text())
    assert set(sealed["sealed_predictions"]) == {"Season A", "Season B"}
    for letter in "AB":
        pred = sealed["sealed_predictions"][f"Season {letter}"]
        assert set(pred["markers"]) | set(pred["skipped"]) <= {f"{letter}{i}" for i in range(1, 4)}
    assert (
        iv.main(["score", "--labels", str(labels_path), "--predictions", str(sealed_path), "--out", str(report_path)])
        == 0
    )
    printed = capsys.readouterr()
    report_text = report_path.read_text()
    for text in (sealed_path.read_text(), report_text, printed.out, printed.err):
        assert SENTINEL not in text and str(tmp_path) not in text
    report = json.loads(report_text)
    rows = {(row["season"], row["episode"]) for row in report["episodes"]}
    assert rows == {(f"Season {c}", f"{c}{i}") for c in "AB" for i in range(1, 4)}
    assert report["cost"]["episodes_fingerprinted"] == 6 and report["errors"]["episodes"] == 0


# --------------------------------------------------------------------------------------------
# R2 final (6): one monotonic deadline for the whole run, matching included (deterministic controls)


class _FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _synthetic_manifest(tmp_path: Path, letters: str = "AB") -> dict[str, dict[str, Path]]:
    manifest: dict[str, dict[str, Path]] = {}
    for letter in letters:
        manifest[f"Season {letter}"] = {}
        for i in range(1, 4):
            path = tmp_path / f"synthetic-{letter}{i}.bin"
            path.write_bytes(b"\0" * 16)
            manifest[f"Season {letter}"][f"{letter}{i}"] = path
    return manifest


def _negative_labels(letters: str = "AB") -> dict[str, Any]:
    return _labels(
        {
            f"Season {c}": {
                "expect": "no_shared_opening",
                "episodes": {f"{c}{i}": {"opening": None, "negative": "no_theme"} for i in range(1, 4)},
            }
            for c in letters
        }
    )


class _StubMatcher:
    """Stands in for intro_match: real MatchConfig, scripted match_season, fingerprints are bare IDs."""

    def __init__(self, on_match: Any) -> None:
        self.real = iv._load_intro_match()
        self.MatchConfig = self.real.MatchConfig
        self.on_match = on_match
        self.matched: list[list[str]] = []

    def match_season(self, fps: list[Any], cfg: Any) -> Any:
        self.matched.append([fp.episode_id for fp in fps])
        result = self.on_match(fps)

        class _Result:
            def to_dict(self) -> dict[str, Any]:
                return result

        return _Result()


def _rejection(fps: list[Any]) -> dict[str, Any]:
    return {"status": "rejected", "reason": "no_shared_segment", "markers": {}, "skipped": {}}


def _assert_run_deadline(preds: dict[str, Any], letters: str) -> None:
    for c in letters:
        assert preds[f"Season {c}"]["status"] == "error"
        assert preds[f"Season {c}"]["reason"] == "run_deadline"
        assert preds[f"Season {c}"]["markers"] == {}
        assert preds[f"Season {c}"]["skipped"] == {f"{c}{i}": "run_deadline" for i in range(1, 4)}


def _assert_incomplete_never_rejection(preds: dict[str, Any], letters: str) -> None:
    report = iv.score(_negative_labels(letters), preds)
    assert report["seasons"]["outcomes"] == {"error_incomplete": len(letters)}
    assert report["errors"]["by_reason"] == {"run_deadline": 3 * len(letters)}
    assert "correct_rejection" not in json.dumps(report["seasons"])
    assert iv.report_incomplete(report)


def test_spent_deadline_starts_no_child_and_is_never_a_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_child(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("no fingerprint child may start once the deadline has passed")

    monkeypatch.setattr(iv, "fingerprint_bounded", no_child)
    manifest = _synthetic_manifest(tmp_path)
    preds, costs = iv.run_matcher(manifest, list(manifest), deadline_s=0)
    _assert_run_deadline(preds, "AB")
    assert costs["episodes_fingerprinted"] == 0 and costs["fingerprint_failures"] == 6
    _assert_incomplete_never_rejection(preds, "AB")
    with pytest.raises(iv.ValidationError):
        iv.run_matcher(manifest, list(manifest), deadline_s=-1)


def test_child_waits_are_clamped_to_the_time_left_and_checked_after_each_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _FakeClock()
    stub = _StubMatcher(_rejection)
    seen: list[tuple[str, float]] = []

    def fingerprint(_im: Any, _path: Path, ep_id: str, _cfg: Any, _ffmpeg: str, **kwargs: Any) -> Any:
        seen.append((ep_id, kwargs["timeout_s"]))
        clock.now += 5  # each child uses 5 s of the run
        return type("Fingerprint", (), {"episode_id": ep_id})()

    monkeypatch.setattr(iv, "_load_intro_match", lambda: stub)
    monkeypatch.setattr(iv, "fingerprint_bounded", fingerprint)
    manifest = _synthetic_manifest(tmp_path)
    preds, _costs = iv.run_matcher(manifest, list(manifest), deadline_s=10.25, clock=clock)
    # no 1 s floor: the third child gets exactly the quarter second left, then the run stops
    assert seen == [("A1", 10.25), ("A2", 5.25), ("A3", 0.25)]
    assert stub.matched == []  # the deadline passed during A3: no matching, no Season B child
    _assert_run_deadline(preds, "AB")
    _assert_incomplete_never_rejection(preds, "AB")


def test_deadline_reached_by_the_last_child_stops_before_matching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _FakeClock()
    stub = _StubMatcher(_rejection)

    def fingerprint(_im: Any, _path: Path, ep_id: str, _cfg: Any, _ffmpeg: str, **_kwargs: Any) -> Any:
        clock.now += 1
        return type("Fingerprint", (), {"episode_id": ep_id})()

    monkeypatch.setattr(iv, "_load_intro_match", lambda: stub)
    monkeypatch.setattr(iv, "fingerprint_bounded", fingerprint)
    manifest = _synthetic_manifest(tmp_path)
    preds, _costs = iv.run_matcher(manifest, list(manifest), deadline_s=6, clock=clock)
    # Season A fits (3 s of 6) and is matched normally; Season B's third child lands exactly on the deadline
    assert stub.matched == [["A1", "A2", "A3"]]
    assert preds["Season A"]["status"] == "rejected" and preds["Season A"]["reason"] == "no_shared_segment"
    _assert_run_deadline(preds, "B")


def test_matcher_that_returns_after_the_deadline_is_not_an_ordinary_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _FakeClock()

    def slow_match(fps: list[Any]) -> dict[str, Any]:
        clock.now += 60  # the matcher itself overruns the run deadline, then claims a match
        markers = {fp.episode_id: {"start_s": 0.0, "end_s": 30.0} for fp in fps}
        return {"status": "matched", "reason": "ok", "markers": markers, "skipped": {}}

    stub = _StubMatcher(slow_match)
    monkeypatch.setattr(iv, "_load_intro_match", lambda: stub)
    monkeypatch.setattr(
        iv, "fingerprint_bounded", lambda _im, _p, ep_id, *_a, **_k: type("Fingerprint", (), {"episode_id": ep_id})()
    )
    manifest = _synthetic_manifest(tmp_path)
    preds, _costs = iv.run_matcher(manifest, list(manifest), deadline_s=30, clock=clock)
    assert stub.matched == [["A1", "A2", "A3"]]  # Season B is never matched
    _assert_run_deadline(preds, "AB")
    _assert_incomplete_never_rejection(preds, "AB")


def test_a_runaway_matcher_is_interrupted_at_the_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if signal.getsignal(signal.SIGALRM) != signal.SIG_DFL or signal.getitimer(signal.ITIMER_REAL) != (0.0, 0.0):
        pytest.skip("SIGALRM is owned by something else in this process")

    def runaway(fps: list[Any]) -> dict[str, Any]:
        give_up = time.monotonic() + 30
        while time.monotonic() < give_up:  # only the run deadline's timer can end this early
            pass
        return {"status": "rejected", "reason": "no_shared_segment", "markers": {}, "skipped": {}}

    stub = _StubMatcher(runaway)
    monkeypatch.setattr(iv, "_load_intro_match", lambda: stub)
    monkeypatch.setattr(
        iv, "fingerprint_bounded", lambda _im, _p, ep_id, *_a, **_k: type("Fingerprint", (), {"episode_id": ep_id})()
    )
    manifest = _synthetic_manifest(tmp_path)
    preds, _costs = iv.run_matcher(manifest, list(manifest), deadline_s=1)
    _assert_run_deadline(preds, "AB")
    assert stub.matched == [["A1", "A2", "A3"]]
    assert signal.getsignal(signal.SIGALRM) == signal.SIG_DFL  # the handler and timer are put back
    assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)


def test_a_hung_ffmpeg_child_is_cut_at_the_run_deadline_and_reaped(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    ffmpeg = _fake_ffmpeg(tmp_path, f"echo $$ > {pid_file}\nexec sleep 30")
    manifest = _synthetic_manifest(tmp_path, "A")
    preds, costs = iv.run_matcher(manifest, list(manifest), ffmpeg_bin=ffmpeg, deadline_s=1)
    _assert_run_deadline(preds, "A")
    assert costs["episodes_fingerprinted"] == 1  # one child started, none after the deadline
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)
