#!/usr/bin/env python3
"""Offline validation harness for the Skip Intro matcher (scripts/intro_match.py, docs/INTRO-MATCH.md).

Compares the matcher's per-episode markers with independently made reference labels and reports
denominators, start and end errors, abstentions, false skips and measured cost. It never activates
anything: no server, database, UI or network, and it reads only the files a private manifest names.

Four subcommands:

``template``  Write a blank labels file (anonymous IDs only) from a private manifest, before any
              prediction exists, so labelling stays independent of the matcher.
``predict``   Fingerprint and match blind (no labels needed) and write sealed, anonymised
              predictions plus measured cost. Label first, then score; do not open the file early.
``run``       Fingerprint each listed file read-only, one at a time, match each season, measure
              wall and CPU time, and score against the labels. ``--save-predictions`` keeps the
              sealed matcher output for later re-scoring.
``score``     Score saved predictions against labels without touching any media.

Exit status: 0 complete; 1 the run finished but evidence is incomplete (a file failed to
fingerprint, a season errored or had no prediction) -- the report or sealed file is still written
and says so; 2 invalid input, arguments or output path; 3 unexpected internal failure (only the
exception class is printed).

Privacy: the manifest (anonymous ID -> local path) stays private and outside Git. Anonymous IDs
are generated labels with a fixed grammar, never free text: seasons are ``Season A`` to
``Season Z`` and episodes are that season's letter plus 1-24 without a leading zero (``A1`` to
``A24`` in ``Season A``); anything else, including a numeric key, is refused (exit 2) before any
work starts, and the error names only the position. An ID may not repeat a path component or
file name. Reports, sealed predictions, stdout and stderr carry only these IDs, fixed reason
codes and numbers; paths, file names, ffmpeg output, input text and tracebacks are never printed
or written. Every labels file must declare ``"evidence": "real"`` or ``"synthetic"`` and
the report repeats it, so synthetic controls cannot be mistaken for real measurements.

Outputs are created new (``O_EXCL | O_NOFOLLOW``, mode 0600): an existing path or symlink is
refused before any work starts, so nothing is ever truncated or re-permissioned.

Bounds: JSON inputs at most 1 MiB and 12 levels deep; at most 16 seasons, 24 episodes per season,
64 episodes, 8 regions per episode; times within 0-86400 s; ``--window`` 30-900 s and window x
files at most 38400 s; ``--tolerance`` 0-30 s; outputs at most 2 MiB; each ffmpeg child at most
120 s and a raw output cap sized to the window, killed with its process group on any exit; the
whole run, matching included, at most 3600 s (a season the deadline reaches, and every later
season, is reported as ``status: error``, ``reason: run_deadline`` with each episode skipped as
``run_deadline``; never as a matcher rejection).

Labels format (JSON)::

    {
      "evidence": "real" | "synthetic",
      "seasons": {
        "Season A": {
          "expect": "opening" | "no_shared_opening",
          "episodes": {
            "A1": {"opening": [start_s, end_s],
                   "regions": [["cold_open", 0.0, 62.0], ["recap", ...], ["ident", ...]]},
            "A2": {"opening": null, "negative": "recap" | "cold_open" | "ident" | "no_theme" | "other",
                   "labelled_to_s": 600.0,
                   "regions": [...]}
          }
        }
      }
    }

``labelled_to_s`` (episodes without an opening only, optional) says the labeller checked only up to
that time: the episode is reported as "unknown past the labelled range" rather than as a known
episode without an opening anywhere. Markers on it still count as false skips.

Manifest format (JSON, private)::

    {"seasons": {"Season A": {"A1": "/local/path/episode", "A2": "..."}}}
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import math
import os
import re
import resource
import selectors
import shutil
import signal
import stat
import statistics
import struct
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NoReturn

SCRIPT_DIR = Path(__file__).resolve().parent
EVIDENCE_KINDS = ("real", "synthetic")
SEASON_EXPECTATIONS = ("opening", "no_shared_opening")
NEGATIVE_KINDS = ("cold_open", "recap", "ident", "no_theme", "other")
REGION_KINDS = ("cold_open", "recap", "ident", "story", "credits", "other")
STATUSES = ("matched", "rejected", "error")
MATCH_MODES = ("standard", "short_theme")
DEFAULT_TOLERANCE_S = 1.0
DEFAULT_WINDOW_S = 600.0

# Bounds (see the module docstring and docs/INTRO-MATCH.md).
MAX_INPUT_BYTES = 1 << 20
MAX_JSON_DEPTH = 12
MAX_OUTPUT_BYTES = 2 << 20
MAX_SEASONS = 16
MAX_EPISODES_PER_SEASON = 24
MAX_EPISODES_TOTAL = 64
MAX_REGIONS = 8
MAX_TIME_S = 86400.0
MIN_WINDOW_S = 30.0
MAX_WINDOW_S = 900.0
MAX_TOLERANCE_S = 30.0
MAX_AUDIO_BUDGET_S = 38400.0
MAX_COST_SECONDS = 1_000_000.0
MAX_PATH_CHARS = 4096
FINGERPRINT_TIMEOUT_S = 120.0
RUN_DEADLINE_S = 3600.0

# Generated anonymous IDs: "Season A".."Season Z"; episodes are the season letter + 1..24.
SEASON_ID_RE = re.compile(r"Season ([A-Z])")
EPISODE_ID_RE = re.compile(r"([A-Z])([1-9][0-9]?)")

# Every reason / skipped code the matcher can emit (tests check this against intro_match.py).
MATCHER_REASONS = frozenset(
    {
        "ok",
        "ambiguous_multiple_candidates",
        "ambiguous_multiple_positions",
        "ambiguous_pair_multiple_matches",
        "ambiguous_partial_segment",
        "ambiguous_partial_segments",
        "ambiguous_repeated_in_episode",
        "conservative_intersection_too_short",
        "inconsistent_offset_transitivity",
        "inconsistent_segment_durations",
        "insufficient_clique_consensus",
        "insufficient_episodes",
        "insufficient_peer_consensus",
        "insufficient_support",
        "no_audio_features",
        "no_consensus_intro",
        "no_consensus_match",
        "no_match",
        "no_shared_segment",
        "short_theme_not_unanimous",
        "silent_or_static_audio",
    }
)
# Harness codes that mean "no evidence for this episode": never a correct rejection.
FAILURE_REASONS = frozenset(
    {"fingerprint_failed", "fingerprint_timeout", "fingerprint_output_too_large", "run_deadline", "missing_prediction"}
)
KNOWN_REASONS = MATCHER_REASONS | FAILURE_REASONS | {"other_matcher_reason", ""}

COST_FIELDS = {
    "episodes_fingerprinted": "count",
    "fingerprint_failures": "count",
    "window_s": "window",
    "fingerprint_wall_s": "stats",
    "fingerprint_cpu_s": "stats",
    "match_cpu_s_total": "seconds",
}


class ValidationError(ValueError):
    """Raised for malformed labels, manifests, predictions, arguments or output paths.

    Messages name positions ("season #2 episode #3") and fixed field names only, never input values.
    """


def _load_intro_match() -> Any:
    spec = importlib.util.spec_from_file_location("intro_match_for_validate", SCRIPT_DIR / "intro_match.py")
    if not spec or not spec.loader:
        raise ValidationError("cannot load intro_match.py next to this script")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


# --------------------------------------------------------------------------------------------
# Safe JSON input

_STRING_RE = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"', re.S)
_BRACKET_RE = re.compile(r"[\[\]{}]")


def _nesting_depth(text: str) -> int:
    depth = deepest = 0
    for match in _BRACKET_RE.finditer(_STRING_RE.sub('""', text)):
        if match.group() in "[{":
            depth += 1
            deepest = max(deepest, depth)
        else:
            depth -= 1
    return deepest


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _reject_constant(_name: str) -> NoReturn:
    raise ValueError("non-finite number")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite number")
    return value


def _bounded_int(text: str) -> int:
    if len(text.lstrip("-")) > 18:
        raise ValueError("integer too long")
    return int(text)


def parse_json_text(text: str, what: str) -> Any:
    """Parse bounded JSON: depth, duplicate keys and non-finite numbers are refused."""
    if _nesting_depth(text) > MAX_JSON_DEPTH:
        raise ValidationError(f"{what} file nests deeper than {MAX_JSON_DEPTH} levels")
    try:
        return json.loads(
            text,
            object_pairs_hook=_no_duplicate_keys,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
            parse_int=_bounded_int,
        )
    except (ValueError, RecursionError) as exc:
        raise ValidationError(f"{what} file is not valid JSON ({exc.__class__.__name__})") from None


def _read_json(path: Path, what: str) -> Any:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK)
    except OSError as exc:
        raise ValidationError(f"cannot read {what} file: {exc.__class__.__name__}") from None
    chunks: list[bytes] = []
    total = 0
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValidationError(f"cannot read {what} file: not a regular file")
        while total <= MAX_INPUT_BYTES:
            data = os.read(fd, min(1 << 16, MAX_INPUT_BYTES + 1 - total))
            if not data:
                break
            chunks.append(data)
            total += len(data)
    except OSError as exc:
        raise ValidationError(f"cannot read {what} file: {exc.__class__.__name__}") from None
    finally:
        os.close(fd)
    if total > MAX_INPUT_BYTES:
        raise ValidationError(f"{what} file is larger than {MAX_INPUT_BYTES} bytes")
    try:
        text = b"".join(chunks).decode("utf-8")
    except UnicodeDecodeError:
        raise ValidationError(f"{what} file is not UTF-8 JSON") from None
    return parse_json_text(text, what)


# --------------------------------------------------------------------------------------------
# Field validation


def _season_id(value: Any, where: str) -> str:
    """Accept only a generated season label; the error never repeats the value."""
    if not isinstance(value, str) or not SEASON_ID_RE.fullmatch(value):
        raise ValidationError(f"{where}: season IDs must be generated labels 'Season A' to 'Season Z'")
    return value


def _episode_id(value: Any, season_id: str, where: str) -> str:
    """Accept only ``<season letter><1-24>`` for this season; the error never repeats the value."""
    match = EPISODE_ID_RE.fullmatch(value) if isinstance(value, str) else None
    if not match or match.group(1) != season_id[-1] or int(match.group(2)) > MAX_EPISODES_PER_SEASON:
        raise ValidationError(
            f"{where}: episode IDs must be the season letter plus 1-{MAX_EPISODES_PER_SEASON} (e.g. A1 in Season A)"
        )
    return value


def _fields(obj: Any, allowed: Sequence[str], where: str, required: Sequence[str] = ()) -> Mapping[str, Any]:
    if not isinstance(obj, Mapping):
        raise ValidationError(f"{where}: expected an object")
    extra = sum(1 for key in obj if key not in allowed)
    if extra:
        raise ValidationError(f"{where}: {extra} unexpected field(s); allowed {tuple(allowed)}")
    for key in required:
        if key not in obj:
            raise ValidationError(f"{where}: missing field {key}")
    return obj


def _number(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValidationError(f"{where}: expected a number")
    try:
        out = float(value)
    except OverflowError:
        raise ValidationError(f"{where}: number out of range") from None
    if not math.isfinite(out):
        raise ValidationError(f"{where}: expected a finite number")
    return out


def _interval(value: Any, where: str) -> tuple[float, float]:
    if not isinstance(value, list | tuple) or len(value) != 2:
        raise ValidationError(f"{where}: expected [start_s, end_s]")
    start, end = _number(value[0], where), _number(value[1], where)
    if not (0.0 <= start < end <= MAX_TIME_S):
        raise ValidationError(f"{where}: need 0 <= start_s < end_s <= {MAX_TIME_S:g}")
    return start, end


def _checked_window(value: Any) -> float:
    window = _number(value, "window_s")
    if not MIN_WINDOW_S <= window <= MAX_WINDOW_S:
        raise ValidationError(f"window_s must be within {MIN_WINDOW_S:g}-{MAX_WINDOW_S:g} s")
    return window


def _checked_tolerance(value: Any) -> float:
    tolerance = _number(value, "tolerance")
    if not 0.0 <= tolerance <= MAX_TOLERANCE_S:
        raise ValidationError(f"tolerance must be within 0-{MAX_TOLERANCE_S:g} s")
    return tolerance


def _checked_reason(value: Any, where: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or value not in KNOWN_REASONS:
        raise ValidationError(f"{where}: unknown reason code")
    return value


def _sized_mapping(value: Any, limit: int, where: str, *, allow_empty: bool) -> Mapping[Any, Any]:
    if not isinstance(value, Mapping) or (not value and not allow_empty):
        raise ValidationError(
            f"{where}: expected an object" if allow_empty else f"{where}: expected a non-empty object"
        )
    if len(value) > limit:
        raise ValidationError(f"{where}: more than {limit} entries")
    return value


# --------------------------------------------------------------------------------------------
# Labels, manifest, predictions, costs


def parse_labels(raw: Any) -> dict[str, Any]:
    """Validate a labels document and return a normalised copy."""
    _fields(raw, ("evidence", "seasons"), "labels")
    evidence = raw.get("evidence")
    if not isinstance(evidence, str) or evidence not in EVIDENCE_KINDS:
        raise ValidationError('labels need "evidence": "real" or "synthetic"')
    seasons_raw = raw.get("seasons")
    if not isinstance(seasons_raw, Mapping) or not seasons_raw:
        raise ValidationError('labels need a non-empty "seasons" object')
    if len(seasons_raw) > MAX_SEASONS:
        raise ValidationError(f"labels: more than {MAX_SEASONS} seasons")
    seasons: dict[str, Any] = {}
    total = 0
    for s_idx, (season_key, season) in enumerate(seasons_raw.items(), 1):
        where_s = f"season #{s_idx}"
        season_id = _season_id(season_key, where_s)
        if season_id in seasons:
            raise ValidationError(f"{where_s}: duplicate season ID")
        _fields(season, ("expect", "episodes"), where_s)
        expect = season.get("expect")
        if not isinstance(expect, str) or expect not in SEASON_EXPECTATIONS:
            raise ValidationError(f"{where_s}: expect must be one of {SEASON_EXPECTATIONS}")
        episodes_raw = season.get("episodes")
        if not isinstance(episodes_raw, Mapping) or not episodes_raw:
            raise ValidationError(f"{where_s}: needs episodes")
        if len(episodes_raw) > MAX_EPISODES_PER_SEASON:
            raise ValidationError(f"{where_s}: more than {MAX_EPISODES_PER_SEASON} episodes")
        total += len(episodes_raw)
        if total > MAX_EPISODES_TOTAL:
            raise ValidationError(f"labels: more than {MAX_EPISODES_TOTAL} episodes")
        episodes: dict[str, Any] = {}
        for e_idx, (ep_key, ep) in enumerate(episodes_raw.items(), 1):
            where = f"{where_s} episode #{e_idx}"
            ep_id = _episode_id(ep_key, season_id, where)
            if ep_id in episodes:
                raise ValidationError(f"{where}: duplicate episode ID")
            episodes[ep_id] = _parse_label_episode(ep, where)
        if expect == "no_shared_opening" and any(ep["opening"] for ep in episodes.values()):
            raise ValidationError(f"{where_s}: a no_shared_opening season cannot label openings")
        seasons[season_id] = {"expect": expect, "episodes": episodes}
    return {"evidence": evidence, "seasons": seasons}


def _parse_label_episode(ep: Any, where: str) -> dict[str, Any]:
    _fields(ep, ("opening", "negative", "regions", "labelled_to_s"), where, required=("opening",))
    opening = None if ep["opening"] is None else _interval(ep["opening"], f"{where} opening")
    negative = ep.get("negative")
    if opening is None:
        if not isinstance(negative, str) or negative not in NEGATIVE_KINDS:
            raise ValidationError(f"{where}: an episode without an opening needs negative in {NEGATIVE_KINDS}")
    elif negative is not None:
        raise ValidationError(f"{where}: an episode with an opening cannot also be a negative")
    labelled_to = ep.get("labelled_to_s")
    if labelled_to is not None:
        if opening is not None:
            raise ValidationError(f"{where}: labelled_to_s is only for episodes without an opening")
        labelled_to = _number(labelled_to, f"{where} labelled_to_s")
        if not 0.0 < labelled_to <= MAX_TIME_S:
            raise ValidationError(f"{where}: labelled_to_s must be within (0, {MAX_TIME_S:g}]")
    regions_raw = ep.get("regions")
    if regions_raw is None:
        regions_raw = []
    if not isinstance(regions_raw, list | tuple):
        raise ValidationError(f"{where}: regions must be a list")
    if len(regions_raw) > MAX_REGIONS:
        raise ValidationError(f"{where}: more than {MAX_REGIONS} regions")
    regions = []
    for idx, region in enumerate(regions_raw):
        if (
            not isinstance(region, list | tuple)
            or len(region) != 3
            or not isinstance(region[0], str)
            or region[0] not in REGION_KINDS
        ):
            raise ValidationError(f"{where} region {idx}: expected [kind, start_s, end_s], kind in {REGION_KINDS}")
        start, end = _interval(region[1:], f"{where} region {idx}")
        regions.append((region[0], start, end))
    return {"opening": opening, "negative": negative, "labelled_to_s": labelled_to, "regions": regions}


def parse_manifest(raw: Any) -> dict[str, dict[str, Path]]:
    _fields(raw, ("seasons",), "manifest")
    seasons = raw.get("seasons")
    if not isinstance(seasons, Mapping) or not seasons:
        raise ValidationError('manifest needs a non-empty "seasons" object')
    if len(seasons) > MAX_SEASONS:
        raise ValidationError(f"manifest: more than {MAX_SEASONS} seasons")
    out: dict[str, dict[str, Path]] = {}
    total = 0
    for s_idx, (season_key, episodes) in enumerate(seasons.items(), 1):
        where_s = f"manifest season #{s_idx}"
        season_id = _season_id(season_key, where_s)
        if season_id in out:
            raise ValidationError(f"{where_s}: duplicate season ID")
        if not isinstance(episodes, Mapping) or not episodes:
            raise ValidationError(f"{where_s}: needs anonymous episode IDs")
        if len(episodes) > MAX_EPISODES_PER_SEASON:
            raise ValidationError(f"{where_s}: more than {MAX_EPISODES_PER_SEASON} episodes")
        total += len(episodes)
        if total > MAX_EPISODES_TOTAL:
            raise ValidationError(f"manifest: more than {MAX_EPISODES_TOTAL} episodes")
        files: dict[str, Path] = {}
        for e_idx, (ep_key, path) in enumerate(episodes.items(), 1):
            where = f"{where_s} episode #{e_idx}"
            ep_id = _episode_id(ep_key, season_id, where)
            if ep_id in files:
                raise ValidationError(f"{where}: duplicate episode ID")
            if not isinstance(path, str) or not path or len(path) > MAX_PATH_CHARS or "\x00" in path:
                raise ValidationError(f"{where}: path must be a non-empty string of at most {MAX_PATH_CHARS} chars")
            media = Path(path)
            names = {part.casefold() for part in media.parts} | {media.stem.casefold()}
            if ep_id.casefold() in names or season_id.casefold() in names:
                raise ValidationError(f"{where}: an anonymous ID must not repeat a file or folder name")
            files[ep_id] = media
        out[season_id] = files
    return out


_PREDICTION_FIELDS = ("status", "reason", "intro_duration_s", "markers", "skipped", "match_mode")
_MARKER_FIELDS = ("start_s", "end_s", "duration_s", "support_count", "mean_bit_error", "confidence", "episode_id")


def parse_predictions(raw: Any, *, from_file: bool) -> dict[str, Any]:
    """Validate predictions (season -> matcher result); return a normalised copy.

    In-memory matcher output may still carry ``diagnostics`` (ignored); files may not.
    """
    seasons = _sized_mapping(raw, MAX_SEASONS, "predictions", allow_empty=True)
    allowed = _PREDICTION_FIELDS if from_file else (*_PREDICTION_FIELDS, "diagnostics")
    out: dict[str, Any] = {}
    for s_idx, (season_key, pred) in enumerate(seasons.items(), 1):
        where = f"prediction season #{s_idx}"
        season_id = _season_id(season_key, where)
        if season_id in out:
            raise ValidationError(f"{where}: duplicate season ID")
        _fields(pred, allowed, where, required=("status",))
        status = pred["status"]
        if not isinstance(status, str) or status not in STATUSES:
            raise ValidationError(f"{where}: status must be one of {STATUSES}")
        reason = _checked_reason(pred.get("reason"), where)
        intro = pred.get("intro_duration_s")
        if intro is not None:
            intro = _number(intro, f"{where} intro_duration_s")
            if not 0.0 <= intro <= MAX_TIME_S:
                raise ValidationError(f"{where}: intro_duration_s out of range")
        mode = pred.get("match_mode")
        if mode is not None and (not isinstance(mode, str) or mode not in MATCH_MODES):
            raise ValidationError(f"{where}: match_mode must be one of {MATCH_MODES}")
        markers_raw = pred.get("markers")
        markers_raw = {} if markers_raw is None else markers_raw
        _sized_mapping(markers_raw, MAX_EPISODES_PER_SEASON, f"{where} markers", allow_empty=True)
        markers: dict[str, Any] = {}
        for m_idx, (ep_key, marker) in enumerate(markers_raw.items(), 1):
            m_where = f"{where} marker #{m_idx}"
            ep_id = _episode_id(ep_key, season_id, m_where)
            if ep_id in markers:
                raise ValidationError(f"{m_where}: duplicate episode ID")
            markers[ep_id] = _parse_marker(marker, ep_id, m_where)
        skipped_raw = pred.get("skipped")
        skipped_raw = {} if skipped_raw is None else skipped_raw
        _sized_mapping(skipped_raw, MAX_EPISODES_PER_SEASON, f"{where} skipped", allow_empty=True)
        skipped: dict[str, str] = {}
        for k_idx, (ep_key, why) in enumerate(skipped_raw.items(), 1):
            k_where = f"{where} skipped #{k_idx}"
            ep_id = _episode_id(ep_key, season_id, k_where)
            if ep_id in skipped:
                raise ValidationError(f"{k_where}: duplicate episode ID")
            skipped[ep_id] = _checked_reason(why, k_where) or "other_matcher_reason"
        out[season_id] = {
            "status": status,
            "reason": reason,
            "intro_duration_s": intro,
            "markers": markers,
            "skipped": skipped,
            "match_mode": mode,
        }
    return out


def _parse_marker(marker: Any, ep_id: str, where: str) -> dict[str, Any]:
    _fields(marker, _MARKER_FIELDS, where, required=("start_s", "end_s"))
    start, end = _interval([marker["start_s"], marker["end_s"]], where)
    out: dict[str, Any] = {"start_s": start, "end_s": end}
    for key in ("duration_s", "mean_bit_error", "confidence"):
        if marker.get(key) is not None:
            value = _number(marker[key], f"{where} {key}")
            if not 0.0 <= value <= MAX_TIME_S:
                raise ValidationError(f"{where}: {key} out of range")
            out[key] = value
    support = marker.get("support_count")
    if support is not None:
        if isinstance(support, bool) or not isinstance(support, int) or not 0 <= support <= MAX_EPISODES_TOTAL:
            raise ValidationError(f"{where}: support_count must be a small non-negative integer")
        out["support_count"] = support
    if "episode_id" in marker and marker["episode_id"] != ep_id:
        raise ValidationError(f"{where}: episode_id does not match its key")
    return out


def parse_costs(raw: Any, *, complete: bool) -> dict[str, Any]:
    """Validate a cost summary. Files must carry every field; the API may pass a partial dict."""
    if not isinstance(raw, Mapping):
        raise ValidationError("cost must be an object")
    _fields(raw, tuple(COST_FIELDS), "cost", required=tuple(COST_FIELDS) if complete else ())
    out: dict[str, Any] = {}
    for key, value in raw.items():
        kind = COST_FIELDS[key]
        if kind == "count":
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_EPISODES_TOTAL:
                raise ValidationError(f"cost {key}: expected a count within 0-{MAX_EPISODES_TOTAL}")
            out[key] = value
        elif kind == "window":
            out[key] = _checked_window(value)
        elif kind == "seconds":
            out[key] = _cost_seconds(value, key)
        else:
            stats = _fields(value, ("median", "max"), f"cost {key}", required=("median", "max"))
            out[key] = {
                name: None if stats[name] is None else _cost_seconds(stats[name], key) for name in ("median", "max")
            }
    return out


def _cost_seconds(value: Any, key: str) -> float:
    seconds = _number(value, f"cost {key}")
    if not 0.0 <= seconds <= MAX_COST_SECONDS:
        raise ValidationError(f"cost {key}: out of range")
    return seconds


# --------------------------------------------------------------------------------------------
# Scoring


def _overlap(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    return max(0.0, min(a_end, b_end) - max(a_start, b_start))


def _attribute(parts: Sequence[tuple[float, float]], regions: Sequence[tuple[str, float, float]]) -> dict[str, float]:
    by_kind: Counter[str] = Counter()
    for start, end in parts:
        labelled = 0.0
        for kind, r_start, r_end in regions:
            ov = _overlap(start, end, r_start, r_end)
            if ov > 0:
                by_kind[kind] += ov
                labelled += ov
        rest = (end - start) - labelled
        if rest > 1e-9:
            by_kind["unlabelled"] += rest
    return {kind: round(sec, 3) for kind, sec in sorted(by_kind.items())}


def _error_summary(values: Sequence[float], tolerance_s: float) -> dict[str, Any]:
    """within_tolerance: |e| <= tolerance; early: e < -tolerance; late: e > tolerance (they sum to n)."""
    if not values:
        return {"n": 0}
    abs_values = [abs(v) for v in values]
    return {
        "n": len(values),
        "median_abs_s": round(statistics.median(abs_values), 3),
        "max_abs_s": round(max(abs_values), 3),
        "mean_signed_s": round(statistics.fmean(values), 3),
        "within_tolerance": sum(1 for v in abs_values if v <= tolerance_s),
        "early": sum(1 for v in values if v < -tolerance_s),
        "late": sum(1 for v in values if v > tolerance_s),
    }


def judge_marker(
    marker: tuple[float, float], opening: tuple[float, float] | None, tolerance_s: float
) -> tuple[bool, list[tuple[float, float]]]:
    """Return (false_skip, parts of the marker outside the opening).

    On an episode without an opening every positive-length marker is a false skip. Otherwise the
    marker must overlap the opening, and the part before the opening and the part after it are each
    compared with the tolerance on their own (strictly greater = false skip); edges never add up.
    """
    m_start, m_end = marker
    if opening is None:
        return True, [(m_start, m_end)]
    o_start, o_end = opening
    before = max(0.0, min(m_end, o_start) - m_start)
    after = max(0.0, m_end - max(m_start, o_end))
    parts = []
    if before > 0:
        parts.append((m_start, min(m_end, o_start)))
    if after > 0:
        parts.append((max(m_start, o_end), m_end))
    disjoint = _overlap(m_start, m_end, o_start, o_end) <= 0.0
    return disjoint or before > tolerance_s or after > tolerance_s, parts


def _ratio(num: int, den: int) -> str:
    return f"{num}/{den}" if den else "N/A (0 labelled)"


def score(
    labels: Mapping[str, Any],
    predictions: Mapping[str, Any],
    *,
    tolerance_s: float = DEFAULT_TOLERANCE_S,
    costs: Mapping[str, Any] | None = None,
    window_s: float | None = None,
) -> dict[str, Any]:
    """Compare matcher predictions (season -> SeasonResult.to_dict()) with parsed labels.

    Sign conventions: ``start_error = marker start - reference start`` (negative skips content
    before the opening); ``end_error = marker end - reference end`` (positive skips story after
    it). See :func:`judge_marker` for the false-skip rule. An episode with no marker and no
    evidence (fingerprint failure, errored or missing season) is an ``error``, never a correct
    rejection. The window (for the inside/outside-window denominators) comes from ``window_s``,
    else ``costs["window_s"]``, else 600 s flagged as assumed.
    """
    tolerance = _checked_tolerance(tolerance_s)
    preds = parse_predictions(predictions, from_file=False)
    cost = None if costs is None else parse_costs(costs, complete=False)
    window_assumed = False
    if window_s is not None:
        window = _checked_window(window_s)
    elif cost is not None and "window_s" in cost:
        window = cost["window_s"]
    else:
        window, window_assumed = DEFAULT_WINDOW_S, True

    rows: list[dict[str, Any]] = []
    start_errors: list[float] = []
    end_errors: list[float] = []
    coverage: list[float] = []
    season_outcomes: Counter[str] = Counter()
    season_reasons: Counter[str] = Counter()
    error_reasons: Counter[str] = Counter()
    false_skip_kinds: Counter[str] = Counter()
    false_skip_seconds = 0.0
    c: Counter[str] = Counter()

    for s_idx, (season_id, season) in enumerate(labels["seasons"].items(), 1):
        pred = preds.get(season_id)
        if pred is None:
            pred = {"status": "error", "reason": "missing_prediction", "markers": {}, "skipped": {}}
        status, reason = pred["status"], pred["reason"]
        markers, skipped = pred["markers"], pred["skipped"]
        unknown = (set(markers) | set(skipped)) - set(season["episodes"])
        if unknown:
            raise ValidationError(f"season #{s_idx}: predictions mark unlabelled episodes ({len(unknown)})")
        expect = season["expect"]
        c[f"seasons_expect_{expect}"] += 1
        season_errored = status == "error"
        failed_eps = {ep for ep, why in skipped.items() if why in FAILURE_REASONS}
        if status == "matched":
            outcome = "matched" if expect == "opening" else "false_match"
        elif status == "rejected":
            outcome = "abstained" if expect == "opening" else "correct_rejection"
            season_reasons[reason or "unspecified"] += 1
        else:
            outcome = "error_incomplete"
            season_reasons[reason or "error"] += 1
        if season_errored or failed_eps:
            outcome = "error_incomplete"
            c["error_seasons"] += 1
        season_outcomes[outcome] += 1

        for ep_id, ep in season["episodes"].items():
            opening = ep["opening"]
            kind = "opening" if opening else "negative"
            c["episodes"] += 1
            c[f"{kind}_labelled"] += 1
            inside = opening is not None and opening[1] <= window
            no_opening_in_window = opening is None or opening[0] >= window
            if opening is not None:
                c["inside_labelled" if inside else "outside_labelled"] += 1
            if no_opening_in_window:
                c["wwo_labelled"] += 1
            if opening is None and ep["labelled_to_s"] is not None:
                c["unknown_beyond_labelled"] += 1
            row: dict[str, Any] = {
                "season": season_id,
                "episode": ep_id,
                "reference": "opening" if opening else f"negative:{ep['negative']}",
            }
            marker_raw = markers.get(ep_id)
            if marker_raw is None:
                if season_errored or ep_id in failed_eps:
                    why = skipped[ep_id] if ep_id in failed_eps else (reason or "error")
                    row.update(outcome="error", why=why)
                    c[f"{kind}_error"] += 1
                    c["error_episodes"] += 1
                    error_reasons[why] += 1
                else:
                    row.update(
                        outcome="unmarked" if opening else "correct_no_marker",
                        why=skipped.get(ep_id) or reason or status,
                    )
                    c[f"{kind}_unmarked"] += 1
                rows.append(row)
                continue

            marker = (marker_raw["start_s"], marker_raw["end_s"])
            row["marker"] = [round(marker[0], 3), round(marker[1], 3)]
            false_skip, parts = judge_marker(marker, opening, tolerance)
            outside = sum(end - start for start, end in parts)
            c[f"{kind}_marked"] += 1
            if opening:
                start_err = marker[0] - opening[0]
                end_err = marker[1] - opening[1]
                start_errors.append(start_err)
                end_errors.append(end_err)
                cov = _overlap(*marker, *opening) / (opening[1] - opening[0])
                coverage.append(cov)
                row.update(
                    start_error_s=round(start_err, 3),
                    end_error_s=round(end_err, 3),
                    opening_covered=round(cov, 3),
                )
            row["outside_opening_s"] = round(outside, 3)
            if false_skip:
                attributed = _attribute(parts, ep["regions"])
                row["outcome"] = "false_skip"
                row["false_skip_over"] = attributed
                c["false_skip_episodes"] += 1
                c[f"{kind}_false_skip"] += 1
                false_skip_seconds += outside
                for region_kind in attributed:
                    false_skip_kinds[region_kind] += 1
                if no_opening_in_window:
                    c["wwo_marked"] += 1
            else:
                row["outcome"] = "detected"
                c["opening_detected"] += 1
                c["inside_detected" if inside else "outside_detected"] += 1
            rows.append(row)

    recall = {
        "window_s": window,
        "window_assumed": window_assumed,
        "inside_window": {"labelled": c["inside_labelled"], "detected": c["inside_detected"]},
        "outside_window": {"labelled": c["outside_labelled"], "detected": c["outside_detected"]},
        "known_overall": {"labelled": c["opening_labelled"], "detected": c["opening_detected"]},
        "late_missed": c["outside_labelled"] - c["outside_detected"],
        "unknown_beyond_labelled": c["unknown_beyond_labelled"],
        "windows_without_opening": {"labelled": c["wwo_labelled"], "marked": c["wwo_marked"]},
    }
    report: dict[str, Any] = {
        "evidence": labels["evidence"],
        "tolerance_s": tolerance,
        "denominators": {
            "seasons": len(labels["seasons"]),
            "seasons_expect_opening": c["seasons_expect_opening"],
            "seasons_expect_no_shared_opening": c["seasons_expect_no_shared_opening"],
            "episodes": c["episodes"],
            "opening_episodes": c["opening_labelled"],
            "negative_episodes": c["negative_labelled"],
        },
        "seasons": {
            "outcomes": dict(sorted(season_outcomes.items())),
            "abstain_or_reject_reasons": dict(sorted(season_reasons.items())),
        },
        "recall": recall,
        "openings": {
            "labelled": c["opening_labelled"],
            "detected": c["opening_detected"],
            "false_skip": c["opening_false_skip"],
            "unmarked": c["opening_unmarked"],
            "errors": c["opening_error"],
            "start_error": _error_summary(start_errors, tolerance),
            "end_error": _error_summary(end_errors, tolerance),
            "median_opening_covered": round(statistics.median(coverage), 3) if coverage else None,
        },
        "negatives": {
            "labelled": c["negative_labelled"],
            "marked": c["negative_marked"],
            "unmarked": c["negative_unmarked"],
            "errors": c["negative_error"],
        },
        "false_skips": {
            "episodes": c["false_skip_episodes"],
            "seconds_total": round(false_skip_seconds, 3),
            "episodes_by_region": dict(sorted(false_skip_kinds.items())),
        },
        "errors": {
            "episodes": c["error_episodes"],
            "seasons": c["error_seasons"],
            "by_reason": dict(sorted(error_reasons.items())),
        },
        "episodes": rows,
    }
    unlabelled_seasons = set(preds) - set(labels["seasons"])
    if unlabelled_seasons:
        report["unlabelled_prediction_seasons"] = len(unlabelled_seasons)
    if cost is not None:
        report["cost"] = cost
    return report


def report_incomplete(report: Mapping[str, Any]) -> bool:
    return bool(report["errors"]["episodes"] or report["errors"]["seasons"])


# --------------------------------------------------------------------------------------------
# Running the matcher (read-only, one file at a time, bounded children)


class FingerprintFailure(Exception):
    """A file produced no usable fingerprint; ``reason`` is a fixed code, never path or ffmpeg text."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _child_cpu_s() -> float:
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def fingerprint_bounded(
    im: Any, path: Path, episode_id: str, cfg: Any, ffmpeg_bin: str, *, timeout_s: float = FINGERPRINT_TIMEOUT_S
) -> Any:
    """Same Chromaprint argv and decoding as ``intro_match.fingerprint_episode``, but bounded.

    The child gets no stdin and no stderr pipe, runs in its own session, and its process group is
    SIGKILLed and reaped on every exit path. Output beyond a cap sized to the window, a non-zero
    exit or the timeout raise :class:`FingerprintFailure`. The input is passed as ``file:`` + an
    absolute path so ffmpeg never treats it as a protocol URL or option. The episode ID is always
    the caller's anonymous ID (no file-name fallback).
    """
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            raise FingerprintFailure("fingerprint_failed")
    except OSError:
        raise FingerprintFailure("fingerprint_failed") from None
    resolved = shutil.which(ffmpeg_bin) if "/" not in ffmpeg_bin else ffmpeg_bin
    if not resolved:
        raise FingerprintFailure("fingerprint_failed")
    cmd = [
        resolved,
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-i",
        "file:" + os.path.abspath(path),
        "-t",
        f"{cfg.window_s:.3f}",
        "-vn",
        "-sn",
        "-dn",
        "-ac",
        "1",
        "-ar",
        str(im.CHROMAPRINT_SAMPLE_RATE),
        "-f",
        "chromaprint",
        "-fp_format",
        "raw",
        "-",
    ]
    cap = 4 * (int(cfg.window_s / im.STEP_SECONDS) + 1024)
    try:
        proc = subprocess.Popen(  # noqa: S603 - explicit argv list, no shell
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    except OSError:
        raise FingerprintFailure("fingerprint_failed") from None
    assert proc.stdout is not None
    chunks: list[bytes] = []
    total = 0
    failure = None
    deadline = time.monotonic() + timeout_s
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    failure = "fingerprint_timeout"
                    break
                if not sel.select(remaining):
                    continue
                data = os.read(proc.stdout.fileno(), 1 << 16)
                if not data:
                    break
                total += len(data)
                if total > cap:
                    failure = "fingerprint_output_too_large"
                    break
                chunks.append(data)
        if failure is None:
            try:
                if proc.wait(timeout=max(0.0, deadline - time.monotonic())) != 0:
                    failure = "fingerprint_failed"
            except subprocess.TimeoutExpired:
                failure = "fingerprint_timeout"
    finally:
        # The process group outlives the leader only while a member is alive, so its ID cannot
        # have been reused here; ProcessLookupError means nothing is left to kill.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        proc.stdout.close()
    if failure:
        raise FingerprintFailure(failure)
    raw = b"".join(chunks)
    usable_len = len(raw) - (len(raw) % 4)
    if not usable_len:  # rc 0 but nothing decoded: no evidence, never a quiet "no opening"
        raise FingerprintFailure("fingerprint_failed")
    hashes = struct.unpack(f"={usable_len // 4}I", raw[:usable_len])
    active_mask = im.compute_active_mask(
        hashes, static_run_frames=cfg.static_run_frames, static_max_adj_bits=cfg.static_max_adj_bits
    )
    return im.EpisodeFingerprint(episode_id=episode_id, hashes=hashes, active_mask=active_mask, window_s=cfg.window_s)


def check_budget(window_s: float, files: int) -> None:
    if window_s * files > MAX_AUDIO_BUDGET_S:
        raise ValidationError(
            f"window x files exceeds {MAX_AUDIO_BUDGET_S:g} s of audio; use fewer files or a shorter window"
        )


def _sanitize_result(result: Mapping[str, Any]) -> dict[str, Any]:
    """Map matcher output onto fixed codes so nothing unexpected reaches a file or report."""

    def code(value: Any) -> str:
        return value if isinstance(value, str) and value in KNOWN_REASONS and value else "other_matcher_reason"

    status = result.get("status")
    return {
        "status": status if status in ("matched", "rejected") else "error",
        "reason": code(result.get("reason")),
        "intro_duration_s": result.get("intro_duration_s"),
        "markers": dict(result.get("markers") or {}),
        "skipped": {ep: code(why) for ep, why in (result.get("skipped") or {}).items()},
        "diagnostics": {"match_mode": (result.get("diagnostics") or {}).get("match_mode")},
    }


class _RunDeadline(Exception):
    """Raised by the SIGALRM handler when the whole-run deadline passes during matching."""


def _disarm_alarm(previous: Any) -> None:
    # A late alarm may still be delivered while cancelling; retry until the timer is off and the
    # previous handler is back, so neither leaks out of the run.
    while True:
        try:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
            return
        except _RunDeadline:
            continue


def _match_within(im: Any, fps: Sequence[Any], cfg: Any, remaining_s: float) -> dict[str, Any]:
    """Run ``match_season`` interrupted by an interval timer after ``remaining_s``.

    The timer is armed only from the main thread when nothing else owns SIGALRM or the real-time
    interval timer; otherwise the matcher runs unbounded and the caller's clock check afterwards
    still turns an overrun into ``run_deadline``.
    """
    can_arm = (
        threading.current_thread() is threading.main_thread()
        and signal.getsignal(signal.SIGALRM) == signal.SIG_DFL
        and signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)
    )
    if not can_arm:
        return im.match_season(fps, cfg).to_dict()

    def expire(_signum: int, _frame: Any) -> None:
        raise _RunDeadline

    previous = signal.signal(signal.SIGALRM, expire)
    try:
        signal.setitimer(signal.ITIMER_REAL, remaining_s)
        return im.match_season(fps, cfg).to_dict()
    finally:
        _disarm_alarm(previous)


def _deadline_result(episode_ids: Sequence[str]) -> dict[str, Any]:
    return _sanitize_result(
        {
            "status": "error",
            "reason": "run_deadline",
            "markers": {},
            "skipped": {ep_id: "run_deadline" for ep_id in episode_ids},
        }
    )


def run_matcher(
    manifest: Mapping[str, Mapping[str, Path]],
    season_ids: Sequence[str],
    *,
    window_s: float = DEFAULT_WINDOW_S,
    ffmpeg_bin: str = "ffmpeg",
    fingerprint_timeout_s: float = FINGERPRINT_TIMEOUT_S,
    deadline_s: float = RUN_DEADLINE_S,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fingerprint and match each season; return (anonymised predictions, cost summary).

    ``deadline_s`` bounds the whole run, matching included, on the monotonic ``clock``: each ffmpeg
    child gets at most the time left, the clock is checked before and after every fingerprint and
    before and after matching, and the matcher is interrupted by an interval timer where one can
    be armed. A season the deadline reaches is reported as ``status: error``, ``reason:
    run_deadline`` with every episode skipped as ``run_deadline`` (never a matcher rejection or
    ordinary success), and so is every later season, without starting another child.
    """
    window = _checked_window(window_s)
    deadline = _number(deadline_s, "deadline_s")
    if deadline < 0.0:
        raise ValidationError("deadline_s must not be negative")
    for s_idx, season_id in enumerate(season_ids, 1):
        if not manifest.get(season_id):
            raise ValidationError(f"manifest has no files for labelled season #{s_idx}")
    check_budget(window, sum(len(manifest[s]) for s in season_ids))
    im = _load_intro_match()
    cfg = im.MatchConfig(window_s=window)
    run_deadline = clock() + deadline
    expired = False
    predictions: dict[str, Any] = {}
    wall: list[float] = []
    cpu: list[float] = []
    match_cpu = 0.0
    for season_id in season_ids:
        episodes = manifest[season_id]
        fps = []
        failed: dict[str, str] = {}
        for ep_id, path in episodes.items():
            remaining = run_deadline - clock()
            if expired or remaining <= 0:
                expired = True
                break
            t0, c0 = time.monotonic(), _child_cpu_s()
            try:
                fps.append(
                    fingerprint_bounded(
                        im, path, ep_id, cfg, ffmpeg_bin, timeout_s=min(fingerprint_timeout_s, remaining)
                    )
                )
            except FingerprintFailure as exc:
                failed[ep_id] = exc.reason
            wall.append(time.monotonic() - t0)
            cpu.append(_child_cpu_s() - c0)
            if clock() >= run_deadline:  # also turns a clamped child timeout into run_deadline
                expired = True
                break
        result = None
        remaining = run_deadline - clock()
        if not expired and remaining > 0:
            p0 = time.process_time()
            try:
                if len(fps) >= cfg.min_episodes:
                    raw = _match_within(im, fps, cfg, remaining)
                else:
                    raw = {
                        "status": "rejected",
                        "reason": "insufficient_episodes",
                        "markers": {},
                        "skipped": {fp.episode_id: "insufficient_episodes" for fp in fps},
                    }
            except _RunDeadline:
                raw = None
            match_cpu += time.process_time() - p0
            if raw is not None and clock() < run_deadline:
                result = _sanitize_result(raw)
                result["skipped"] = {**result["skipped"], **failed}
        if result is None:
            expired = True
            result = _deadline_result(list(episodes))
        predictions[season_id] = result
    failures = sum(1 for result in predictions.values() for why in result["skipped"].values() if why in FAILURE_REASONS)
    costs = {
        "episodes_fingerprinted": len(wall),
        "fingerprint_failures": failures,
        "window_s": window,
        "fingerprint_wall_s": {
            "median": round(statistics.median(wall), 3) if wall else None,
            "max": round(max(wall), 3) if wall else None,
        },
        "fingerprint_cpu_s": {
            "median": round(statistics.median(cpu), 3) if cpu else None,
            "max": round(max(cpu), 3) if cpu else None,
        },
        "match_cpu_s_total": round(match_cpu, 3),
    }
    return predictions, costs


def _strip_diagnostics(predictions: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only what scoring needs; diagnostics stay out of saved files."""
    keep = ("status", "reason", "intro_duration_s", "markers", "skipped")
    out: dict[str, Any] = {}
    for season_id, pred in predictions.items():
        slim = {key: pred.get(key) for key in keep}
        mode = (pred.get("diagnostics") or {}).get("match_mode")
        slim["match_mode"] = mode if mode in MATCH_MODES else None
        out[season_id] = slim
    return out


def sealed_predictions(raw_predictions: Mapping[str, Any], costs: Mapping[str, Any]) -> dict[str, Any]:
    """Blind-run output: anonymised predictions plus the complete cost, scored later against labels."""
    slim = _strip_diagnostics(raw_predictions)
    parse_predictions(slim, from_file=True)
    return {"sealed_predictions": slim, "cost": parse_costs(costs, complete=True)}


def unseal_predictions(raw: Any) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Accept either a sealed file from ``predict``/``--save-predictions`` or plain predictions."""
    if not isinstance(raw, Mapping):
        raise ValidationError("predictions must be an object keyed by season")
    if "sealed_predictions" in raw:
        _fields(raw, ("sealed_predictions", "cost"), "sealed predictions", required=("sealed_predictions", "cost"))
        if not isinstance(raw["sealed_predictions"], Mapping):
            raise ValidationError("sealed_predictions must be an object keyed by season")
        return parse_predictions(raw["sealed_predictions"], from_file=True), parse_costs(raw["cost"], complete=True)
    return parse_predictions(raw, from_file=True), None


# --------------------------------------------------------------------------------------------
# Output


def format_summary(report: Mapping[str, Any]) -> str:
    d = report["denominators"]
    o = report["openings"]
    s = report["seasons"]
    r = report["recall"]
    n = report["negatives"]
    fs = report["false_skips"]
    window = f"{r['window_s']:g} s" + (" (assumed)" if r["window_assumed"] else "")
    lines = [
        f"Evidence: {report['evidence'].upper()}   tolerance {report['tolerance_s']:g} s",
        (
            f"Seasons: {d['seasons']} ({d['seasons_expect_opening']} with an opening, "
            f"{d['seasons_expect_no_shared_opening']} without)   outcomes {s['outcomes']}"
        ),
        f"Season abstain/reject reasons: {s['abstain_or_reject_reasons'] or '-'}",
        f"Episodes: {d['episodes']} ({d['opening_episodes']} openings, {d['negative_episodes']} without an opening)",
        (
            f"Openings: {_ratio(r['inside_window']['detected'], r['inside_window']['labelled'])} inside the first "
            f"{window} window; {_ratio(r['known_overall']['detected'], r['known_overall']['labelled'])} known overall "
            f"({r['late_missed']} outside the window missed); {r['unknown_beyond_labelled']} unknown past the labelled "
            f"range; windows without an opening marked "
            f"{_ratio(r['windows_without_opening']['marked'], r['windows_without_opening']['labelled'])}"
        ),
        (
            f"Opening episodes: detected {o['detected']}, false skip {o['false_skip']}, unmarked {o['unmarked']}, "
            f"errors {o['errors']}"
        ),
    ]
    for name in ("start_error", "end_error"):
        e = o[name]
        if e.get("n"):
            lines.append(
                f"{name.replace('_', ' ').capitalize()}: median absolute error {e['median_abs_s']} s, "
                f"max absolute error {e['max_abs_s']} s, within tolerance {e['within_tolerance']}/{e['n']}, "
                f"early beyond tolerance {e['early']}, late beyond tolerance {e['late']}"
            )
    lines.append(
        f"Negatives marked: {_ratio(n['marked'], n['labelled'])}   "
        f"False skips: {fs['episodes']} episodes, {fs['seconds_total']} s {fs['episodes_by_region'] or ''}".rstrip()
    )
    errors = report["errors"]
    if report_incomplete(report):
        lines.append(
            f"INCOMPLETE: {errors['episodes']} episodes without evidence in {errors['seasons']} seasons "
            f"{errors['by_reason'] or ''}; these are errors, not rejections".replace("  ", " ")
        )
    cost = report.get("cost")
    if cost and all(key in cost for key in COST_FIELDS):
        lines.append(
            f"Cost: {cost['episodes_fingerprinted']} files, "
            f"fingerprint wall median {cost['fingerprint_wall_s']['median']} s "
            f"(max {cost['fingerprint_wall_s']['max']}), CPU median {cost['fingerprint_cpu_s']['median']} s, "
            f"matching CPU {cost['match_cpu_s_total']} s, failures {cost['fingerprint_failures']}"
        )
    return "\n".join(lines)


def serialize(data: Any) -> bytes:
    payload = (json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    if len(payload) > MAX_OUTPUT_BYTES:
        raise ValidationError(f"output would exceed {MAX_OUTPUT_BYTES} bytes")
    return payload


def check_new_outputs(paths: Sequence[Path | None]) -> None:
    """Refuse existing paths (files, symlinks, anything) and repeated outputs before any work."""
    seen: set[str] = set()
    for path in paths:
        if path is None:
            continue
        key = os.path.abspath(path)
        if key in seen:
            raise ValidationError("output paths must differ")
        seen.add(key)
        if os.path.lexists(path):
            raise ValidationError("output already exists; choose a new path")


def write_new(path: Path, payload: bytes) -> None:
    """Create ``path`` exclusively (no symlink following, mode 0600) and write ``payload``."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        raise ValidationError("output already exists; choose a new path") from None
    except OSError as exc:
        raise ValidationError(f"cannot create output file: {exc.__class__.__name__}") from None
    try:
        os.fchmod(fd, 0o600)
        view = memoryview(payload)
        while view:
            view = view[os.write(fd, view) :]
    except OSError as exc:
        os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(path)  # only the file this call just created
        raise ValidationError(f"cannot write output file: {exc.__class__.__name__}") from None
    os.close(fd)


def make_template(manifest: Mapping[str, Mapping[str, Path]], evidence: str) -> dict[str, Any]:
    return {
        "evidence": evidence,
        "seasons": {
            season_id: {
                "expect": "opening",
                "episodes": {ep_id: {"opening": None, "negative": "no_theme", "regions": []} for ep_id in episodes},
            }
            for season_id, episodes in manifest.items()
        },
    }


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:  # never echo argv (paths, IDs) back
        self.exit(2, "error: invalid arguments (see --help)\n")


def _arg_window(text: str) -> float:
    return _checked_window(float(text))


def _arg_tolerance(text: str) -> float:
    return _checked_tolerance(float(text))


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(description="Validate Skip Intro markers against independent labels.")
    sub = parser.add_subparsers(dest="command", required=True)

    tpl = sub.add_parser("template", help="write a blank labels file from a private manifest")
    tpl.add_argument("--manifest", type=Path, required=True)
    tpl.add_argument("--evidence", choices=EVIDENCE_KINDS, required=True)
    tpl.add_argument("--out", type=Path, required=True, help="new file (refused if it exists), mode 0600")

    pr = sub.add_parser("predict", help="fingerprint and match blind; write sealed predictions and cost")
    pr.add_argument("--manifest", type=Path, required=True)
    pr.add_argument("--out", type=Path, required=True, help="new file (refused if it exists), mode 0600")

    run = sub.add_parser("run", help="fingerprint, match and score")
    run.add_argument("--manifest", type=Path, required=True)
    run.add_argument("--labels", type=Path, required=True)
    run.add_argument("--save-predictions", type=Path, help="new file for the sealed predictions, mode 0600")

    for p in (pr, run):
        p.add_argument("--window", type=_arg_window, default=DEFAULT_WINDOW_S, help="seconds read per file, 30-900")
        p.add_argument("--ffmpeg", default="ffmpeg")

    sc = sub.add_parser("score", help="score saved predictions")
    sc.add_argument("--labels", type=Path, required=True)
    sc.add_argument("--predictions", type=Path, required=True)

    for p in (run, sc):
        p.add_argument("--tolerance", type=_arg_tolerance, default=DEFAULT_TOLERANCE_S, help="seconds, 0-30")
        p.add_argument("--json", action="store_true", dest="as_json", help="print the full JSON report")
        p.add_argument("--out", type=Path, help="also write the full JSON report to this new file (mode 0600)")
    return parser


def _main(args: argparse.Namespace) -> int:
    if args.command == "template":
        check_new_outputs([args.out])
        manifest = parse_manifest(_read_json(args.manifest, "manifest"))
        write_new(args.out, serialize(make_template(manifest, args.evidence)))
        print(f"wrote a blank labels template for {sum(len(e) for e in manifest.values())} episodes")
        return 0
    if args.command == "predict":
        check_new_outputs([args.out])
        manifest = parse_manifest(_read_json(args.manifest, "manifest"))
        raw_predictions, costs = run_matcher(manifest, list(manifest), window_s=args.window, ffmpeg_bin=args.ffmpeg)
        write_new(args.out, serialize(sealed_predictions(raw_predictions, costs)))
        if costs["fingerprint_failures"]:
            print(
                f"wrote sealed predictions for {len(manifest)} seasons; INCOMPLETE: "
                f"{costs['fingerprint_failures']} episodes have no evidence (exit 1)"
            )
            return 1
        print(f"wrote sealed predictions for {len(manifest)} seasons (label before scoring)")
        return 0

    save_payload = None
    if args.command == "run":
        check_new_outputs([args.out, args.save_predictions])
        labels = parse_labels(_read_json(args.labels, "labels"))
        manifest = parse_manifest(_read_json(args.manifest, "manifest"))
        mismatched = sum(
            1 for s in labels["seasons"] if set(labels["seasons"][s]["episodes"]) != set(manifest.get(s, {}))
        )
        if mismatched:
            raise ValidationError(f"labels and manifest list different episodes for {mismatched} season(s)")
        raw_predictions, costs = run_matcher(
            manifest, list(labels["seasons"]), window_s=args.window, ffmpeg_bin=args.ffmpeg
        )
        sealed = sealed_predictions(raw_predictions, costs)
        if args.save_predictions:
            save_payload = serialize(sealed)
        predictions, cost = sealed["sealed_predictions"], sealed["cost"]
    else:
        check_new_outputs([args.out])
        labels = parse_labels(_read_json(args.labels, "labels"))
        predictions, cost = unseal_predictions(_read_json(args.predictions, "predictions"))
    report = score(labels, predictions, tolerance_s=args.tolerance, costs=cost)
    report_bytes = serialize(report)
    text = report_bytes.decode("utf-8").rstrip("\n") if args.as_json else format_summary(report)
    if save_payload is not None:
        write_new(args.save_predictions, save_payload)
    if args.out:
        write_new(args.out, report_bytes)
    print(text)
    return 1 if report_incomplete(report) else 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        return _main(args)
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - sanitized: class name only, never text or traceback
        print(f"error: unexpected failure ({exc.__class__.__name__})", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
