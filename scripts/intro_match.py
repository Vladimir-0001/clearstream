#!/usr/bin/env python3
"""Offline Skip Intro prototype for Static (docs/ROADMAP.md section 7, docs/INTRO-MATCH.md).

Extracts raw Chromaprint audio fingerprints from the opening window of each episode via
``ffmpeg`` and finds a conservatively bounded opening segment shared by at least three
episodes of a season. Designed to reject silence, constant tones, unrelated audio, single
pair coincidences, and ambiguous repeats. Seasons whose theme is too short for the standard
pass get one stricter short-theme recovery pass (unanimous, full-clique, low bit error).

Standard library + ``ffmpeg`` (with chromaprint muxer) only; no third-party pip packages,
no server/UI activation, and no library sweeps.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
import shutil
import statistics
import struct
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

# Chromaprint (libchromaprint / ffmpeg chromaprint muxer) internal geometry:
# 11025 Hz mono, 4096-sample FFT frame with 1365-sample hop (~8.077 subfingerprints/s),
# classified over a 16-frame sliding window (~2.229 s).
CHROMAPRINT_SAMPLE_RATE = 11025
CHROMAPRINT_FRAME_SIZE = 4096
CHROMAPRINT_HOP_SAMPLES = 1365
CHROMAPRINT_WINDOW_FRAMES = 16
STEP_SECONDS = CHROMAPRINT_HOP_SAMPLES / CHROMAPRINT_SAMPLE_RATE
WINDOW_DURATION_SECONDS = (
    (CHROMAPRINT_WINDOW_FRAMES - 1) * CHROMAPRINT_HOP_SAMPLES + CHROMAPRINT_FRAME_SIZE
) / CHROMAPRINT_SAMPLE_RATE
WINDOW_CENTER_OFFSET = WINDOW_DURATION_SECONDS / 2.0

# Known Chromaprint sentinel hashes for digital silence / near-silent noise floor.
SILENCE_HASHES = frozenset({0x00000000, 0x256DF977})


@dataclasses.dataclass(frozen=True)
class MatchConfig:
    """Tuning parameters for conservative season-level intro matching."""

    window_s: float = 600.0
    min_episodes: int = 3
    min_duration_s: float = 15.0
    max_duration_s: float = 120.0
    max_frame_bit_error: int = 9
    max_mean_bit_error: float = 6.5
    edge_window_frames: int = 5
    edge_mean_bit_error: float = 5.5
    max_gap_frames: int = 12
    min_active_density: float = 0.75
    min_unique_ratio: float = 0.35
    min_temporal_variation: float = 4.0
    static_run_frames: int = 12
    static_max_adj_bits: int = 1
    boundary_trim_s: float = 0.5
    max_candidate_lags: int = 24
    lag_suppression_frames: int = 4
    min_lag_votes: int = 3
    max_bucket_entries: int = 48
    same_occurrence_iou: float = 0.5
    max_transitivity_error_s: float = 1.5
    max_duration_spread_s: float = 3.5
    # Short-theme recovery: only after the standard pass finds no intro at all. 0 disables it.
    short_theme_min_duration_s: float = 8.0
    short_theme_max_mean_bit_error: float = 4.0
    short_theme_min_active_density: float = 0.9
    # Short-theme recovery only: restrict a pair match that runs past a theme proven by a third
    # episode (e.g. a recap shared by only some episodes) to that triangle-proven core.
    short_theme_partial_trim: bool = True
    # Standard pass: the same triangle trim, so a recap next to the theme in a quorum of episodes
    # (e.g. 3 of 4) is not marked as intro when another episode proves the theme without it.
    standard_partial_trim: bool = True

    def __post_init__(self) -> None:
        if self.window_s <= 0:
            raise ValueError("window_s must be positive")
        if self.min_episodes < 3:
            raise ValueError("min_episodes must be at least 3 to reject single pair coincidences")
        if self.min_duration_s <= 0 or self.max_duration_s <= self.min_duration_s:
            raise ValueError("duration bounds must satisfy 0 < min_duration_s < max_duration_s")
        if self.boundary_trim_s < 0:
            raise ValueError("boundary_trim_s must be non-negative")
        if self.short_theme_min_duration_s < 0:
            raise ValueError("short_theme_min_duration_s must be non-negative (0 disables recovery)")
        if 0 < self.short_theme_min_duration_s < 3.0:
            raise ValueError("short_theme_min_duration_s must be 0 (disabled) or at least 3 s")


@dataclasses.dataclass(frozen=True)
class EpisodeFingerprint:
    """Raw Chromaprint subfingerprints for the opening window of one episode."""

    episode_id: str
    hashes: tuple[int, ...]
    active_mask: tuple[bool, ...]
    window_s: float

    @property
    def frame_count(self) -> int:
        return len(self.hashes)

    @property
    def active_count(self) -> int:
        return sum(1 for active in self.active_mask if active)

    @property
    def approx_duration_s(self) -> float:
        if not self.hashes:
            return 0.0
        return (len(self.hashes) - 1) * STEP_SECONDS + WINDOW_DURATION_SECONDS


@dataclasses.dataclass(frozen=True)
class PairMatch:
    """One validated shared segment between two episodes."""

    ep_a: str
    ep_b: str
    lag_frames: int
    start_idx_a: int
    end_idx_a: int
    start_idx_b: int
    end_idx_b: int
    start_a_s: float
    end_a_s: float
    start_b_s: float
    end_b_s: float
    mean_bit_error: float
    active_density: float
    score: float

    @property
    def duration_a_s(self) -> float:
        return self.end_a_s - self.start_a_s

    @property
    def duration_b_s(self) -> float:
        return self.end_b_s - self.start_b_s


@dataclasses.dataclass(frozen=True)
class IntroMarker:
    """Conservative intro marker emitted for a single confirmed episode."""

    episode_id: str
    start_s: float
    end_s: float
    duration_s: float
    support_count: int
    mean_bit_error: float
    confidence: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "episode_id": self.episode_id,
            "start_s": round(self.start_s, 3),
            "end_s": round(self.end_s, 3),
            "duration_s": round(self.duration_s, 3),
            "support_count": self.support_count,
            "mean_bit_error": round(self.mean_bit_error, 3),
            "confidence": round(self.confidence, 3),
        }


@dataclasses.dataclass(frozen=True)
class SeasonResult:
    """Outcome of matching a season's opening windows."""

    status: str  # "matched" or "rejected"
    reason: str
    intro_duration_s: float | None
    markers: dict[str, IntroMarker]
    skipped: dict[str, str]
    diagnostics: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "intro_duration_s": None if self.intro_duration_s is None else round(self.intro_duration_s, 3),
            "markers": {ep: marker.to_dict() for ep, marker in self.markers.items()},
            "skipped": dict(self.skipped),
            "diagnostics": self.diagnostics,
        }


class FingerprintError(RuntimeError):
    """Raised when ffmpeg cannot extract a Chromaprint fingerprint."""


def compute_active_mask(
    hashes: Sequence[int],
    *,
    static_run_frames: int = 12,
    static_max_adj_bits: int = 1,
) -> tuple[bool, ...]:
    """Mask out silence sentinels and static/constant-tone runs.

    Real music and speech shift continuously across Chromaprint's sliding window.
    Digital silence, low-level noise floors, and sustained pure tones produce constant
    or near-constant subfingerprints and must not contribute to matches.
    """
    n = len(hashes)
    if n == 0:
        return ()

    active = [h not in SILENCE_HASHES for h in hashes]

    # Mask any contiguous run of near-identical subfingerprints (e.g. pure sine / hum).
    run_start = 0
    for i in range(1, n + 1):
        still_static = i < n and (hashes[i] ^ hashes[i - 1]).bit_count() <= static_max_adj_bits
        if not still_static:
            if i - run_start >= static_run_frames:
                for k in range(run_start, i):
                    active[k] = False
            run_start = i

    return tuple(active)


def fingerprint_episode(
    path: Path,
    *,
    window_s: float = 600.0,
    ffmpeg_bin: str = "ffmpeg",
    episode_id: str | None = None,
    config: MatchConfig | None = None,
) -> EpisodeFingerprint:
    """Extract raw Chromaprint subfingerprints for the opening ``window_s`` of ``path``."""
    cfg = config or MatchConfig(window_s=window_s)
    effective_window = window_s if config is None else cfg.window_s
    media_path = Path(path)
    if not media_path.is_file():
        raise FingerprintError(f"Episode file does not exist: {media_path}")

    resolved_ffmpeg = shutil.which(ffmpeg_bin) if "/" not in ffmpeg_bin else ffmpeg_bin
    if not resolved_ffmpeg:
        raise FingerprintError(f"ffmpeg binary not found: {ffmpeg_bin}")

    cmd = [
        resolved_ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-i",
        str(media_path),
        "-t",
        f"{effective_window:.3f}",
        "-vn",
        "-sn",
        "-dn",
        "-ac",
        "1",
        "-ar",
        str(CHROMAPRINT_SAMPLE_RATE),
        "-f",
        "chromaprint",
        "-fp_format",
        "raw",
        "-",
    ]
    try:
        proc = subprocess.run(  # noqa: S603 - explicit argv list, no shell
            cmd,
            capture_output=True,
            check=False,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FingerprintError(f"Failed running ffmpeg on {media_path}: {exc}") from exc

    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise FingerprintError(f"ffmpeg chromaprint failed on {media_path} (rc={proc.returncode}): {stderr}")

    raw = proc.stdout
    usable_len = len(raw) - (len(raw) % 4)
    hashes = struct.unpack(f"={usable_len // 4}I", raw[:usable_len]) if usable_len else ()
    active_mask = compute_active_mask(
        hashes,
        static_run_frames=cfg.static_run_frames,
        static_max_adj_bits=cfg.static_max_adj_bits,
    )
    return EpisodeFingerprint(
        episode_id=episode_id or media_path.name,
        hashes=hashes,
        active_mask=active_mask,
        window_s=effective_window,
    )


def _frame_to_center_s(index: int) -> float:
    return index * STEP_SECONDS + WINDOW_CENTER_OFFSET


def _interval_iou(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    inter = max(0.0, min(a_end, b_end) - max(a_start, b_start))
    if inter <= 0.0:
        return 0.0
    union = max(a_end, b_end) - min(a_start, b_start)
    return inter / union if union > 0.0 else 0.0


def _segment_has_diversity(hashes: Sequence[int], start_idx: int, end_idx: int, cfg: MatchConfig) -> bool:
    """Reject low-entropy segments (e.g. repeating hum, simple alternating beeps)."""
    span = hashes[start_idx : end_idx + 1]
    length = len(span)
    if length < 16:
        return False

    unique_ratio = len(set(span)) / length
    if unique_ratio < cfg.min_unique_ratio:
        return False

    # Measure temporal variation ~1 second apart (8 frames).
    delta = 8
    diffs = [(span[k] ^ span[k + delta]).bit_count() for k in range(length - delta)]
    if not diffs:
        return False
    mean_temporal_diff = sum(diffs) / len(diffs)
    return mean_temporal_diff >= cfg.min_temporal_variation


def _build_band_index(fp: EpisodeFingerprint, max_bucket_entries: int) -> tuple[dict[int, list[int]], ...]:
    """Build three 16-bit LSH band indices over active frames for sub-ms lag discovery."""
    bands: tuple[dict[int, list[int]], dict[int, list[int]], dict[int, list[int]]] = (
        defaultdict(list),
        defaultdict(list),
        defaultdict(list),
    )
    b0, b1, b2 = bands
    for idx, (h, active) in enumerate(zip(fp.hashes, fp.active_mask, strict=True)):
        if not active:
            continue
        k0 = h >> 16
        k1 = h & 0xFFFF
        k2 = (h >> 8) & 0xFFFF
        if len(b0[k0]) <= max_bucket_entries:
            b0[k0].append(idx)
        if len(b1[k1]) <= max_bucket_entries:
            b1[k1].append(idx)
        if len(b2[k2]) <= max_bucket_entries:
            b2[k2].append(idx)

    # Drop over-saturated buckets (stop-words) to keep worst-case complexity O(N).
    for band in bands:
        oversized = [k for k, positions in band.items() if len(positions) > max_bucket_entries]
        for k in oversized:
            del band[k]
    return bands


def _candidate_lags(
    fp_a: EpisodeFingerprint,
    fp_b: EpisodeFingerprint,
    bands_b: tuple[dict[int, list[int]], ...],
    cfg: MatchConfig,
) -> list[int]:
    """Return top non-redundant candidate lags ``d = idx_b - idx_a``."""
    votes: Counter[int] = Counter()
    b0, b1, b2 = bands_b
    for idx_a, (h, active) in enumerate(zip(fp_a.hashes, fp_a.active_mask, strict=True)):
        if not active:
            continue
        for pos_b in b0.get(h >> 16, ()):
            votes[pos_b - idx_a] += 1
        for pos_b in b1.get(h & 0xFFFF, ()):
            votes[pos_b - idx_a] += 1
        for pos_b in b2.get((h >> 8) & 0xFFFF, ()):
            votes[pos_b - idx_a] += 1

    if not votes:
        return []

    smoothed: list[tuple[int, int]] = []
    for lag, count in votes.items():
        score = votes.get(lag - 1, 0) + count + votes.get(lag + 1, 0)
        if score >= cfg.min_lag_votes:
            smoothed.append((score, lag))

    smoothed.sort(key=lambda item: (-item[0], abs(item[1]), item[1]))
    chosen: list[int] = []
    for _score, lag in smoothed:
        if any(abs(lag - prev) <= cfg.lag_suppression_frames for prev in chosen):
            continue
        chosen.append(lag)
        if len(chosen) >= cfg.max_candidate_lags:
            break
    return chosen


def _tighten_run_edges(
    errors: Sequence[int | None],
    start_offset: int,
    end_offset: int,
    cfg: MatchConfig,
) -> tuple[int, int] | None:
    """Trim noisy outer fringe frames so boundaries stay conservatively inside the theme."""
    w = cfg.edge_window_frames
    if end_offset - start_offset + 1 < w * 2:
        return None

    def window_ok(pos: int) -> bool:
        slice_errs = [e for e in errors[pos : pos + w] if e is not None and e <= cfg.max_frame_bit_error]
        if len(slice_errs) < max(3, w - 1):
            return False
        return (sum(slice_errs) / len(slice_errs)) <= cfg.edge_mean_bit_error

    left = start_offset
    while left + w <= end_offset + 1 and not window_ok(left):
        left += 1

    right = end_offset
    while right - w + 1 >= left and not window_ok(right - w + 1):
        right -= 1

    if right <= left:
        return None
    return left, right


def _extract_runs_for_lag(
    fp_a: EpisodeFingerprint,
    fp_b: EpisodeFingerprint,
    lag: int,
    cfg: MatchConfig,
) -> list[PairMatch]:
    """Extract all valid, conservatively bounded runs along lag ``d = idx_b - idx_a``."""
    i_min = max(0, -lag)
    i_max = min(fp_a.frame_count, fp_b.frame_count - lag)
    span_len = i_max - i_min
    if span_len <= 0:
        return []

    hashes_a = fp_a.hashes
    hashes_b = fp_b.hashes
    act_a = fp_a.active_mask
    act_b = fp_b.active_mask

    errors: list[int | None] = [None] * span_len
    good: list[bool] = [False] * span_len
    for offset in range(span_len):
        ia = i_min + offset
        ib = ia + lag
        if act_a[ia] and act_b[ib]:
            err = (hashes_a[ia] ^ hashes_b[ib]).bit_count()
            errors[offset] = err
            if err <= cfg.max_frame_bit_error:
                good[offset] = True

    # Collect maximal runs of good frames allowing brief interior gaps.
    raw_runs: list[tuple[int, int]] = []
    run_start: int | None = None
    last_good = -1
    for offset, is_good in enumerate(good):
        if is_good:
            if run_start is None:
                run_start = offset
            last_good = offset
        elif run_start is not None and (offset - last_good) > cfg.max_gap_frames:
            raw_runs.append((run_start, last_good))
            run_start = None
    if run_start is not None:
        raw_runs.append((run_start, last_good))

    matches: list[PairMatch] = []
    for r_start, r_end in raw_runs:
        tightened = _tighten_run_edges(errors, r_start, r_end, cfg)
        if tightened is None:
            continue
        t_start, t_end = tightened
        run_len = t_end - t_start + 1

        idx_start_a = i_min + t_start
        idx_end_a = i_min + t_end
        idx_start_b = idx_start_a + lag
        idx_end_b = idx_end_a + lag

        start_a_s = _frame_to_center_s(idx_start_a) + cfg.boundary_trim_s
        end_a_s = _frame_to_center_s(idx_end_a) - cfg.boundary_trim_s
        start_b_s = _frame_to_center_s(idx_start_b) + cfg.boundary_trim_s
        end_b_s = _frame_to_center_s(idx_end_b) - cfg.boundary_trim_s
        dur_s = end_a_s - start_a_s
        if dur_s < cfg.min_duration_s or dur_s > cfg.max_duration_s:
            continue

        good_count = sum(1 for k in range(t_start, t_end + 1) if good[k])
        active_density = good_count / run_len
        if active_density < cfg.min_active_density:
            continue

        active_errs = [e for e in errors[t_start : t_end + 1] if e is not None]
        if not active_errs:
            continue
        mean_err = sum(active_errs) / len(active_errs)
        if mean_err > cfg.max_mean_bit_error:
            continue

        if not _segment_has_diversity(hashes_a, idx_start_a, idx_end_a, cfg):
            continue
        if not _segment_has_diversity(hashes_b, idx_start_b, idx_end_b, cfg):
            continue

        quality = max(0.0, 1.0 - (mean_err / 16.0))
        score = dur_s * active_density * quality
        matches.append(
            PairMatch(
                ep_a=fp_a.episode_id,
                ep_b=fp_b.episode_id,
                lag_frames=lag,
                start_idx_a=idx_start_a,
                end_idx_a=idx_end_a,
                start_idx_b=idx_start_b,
                end_idx_b=idx_end_b,
                start_a_s=start_a_s,
                end_a_s=end_a_s,
                start_b_s=start_b_s,
                end_b_s=end_b_s,
                mean_bit_error=mean_err,
                active_density=active_density,
                score=score,
            )
        )
    return matches


def find_pair_matches(
    fp_a: EpisodeFingerprint,
    fp_b: EpisodeFingerprint,
    config: MatchConfig | None = None,
    *,
    bands_b: tuple[dict[int, list[int]], ...] | None = None,
) -> list[PairMatch]:
    """Find all distinct validated shared segments between two episode fingerprints."""
    cfg = config or MatchConfig()
    if fp_a.active_count == 0 or fp_b.active_count == 0:
        return []

    index_b = bands_b if bands_b is not None else _build_band_index(fp_b, cfg.max_bucket_entries)
    peak_lags = _candidate_lags(fp_a, fp_b, index_b, cfg)
    if not peak_lags:
        return []

    raw_matches: list[PairMatch] = []
    tested_lags: set[int] = set()
    for peak in peak_lags:
        for lag in (peak - 1, peak, peak + 1):
            if lag in tested_lags:
                continue
            tested_lags.add(lag)
            raw_matches.extend(_extract_runs_for_lag(fp_a, fp_b, lag, cfg))

    if not raw_matches:
        return []

    # Deduplicate adjacent-lag echoes of the exact same physical match (keep highest score).
    raw_matches.sort(key=lambda m: (-m.score, m.mean_bit_error))
    deduped: list[PairMatch] = []
    for cand in raw_matches:
        duplicate = False
        for kept in deduped:
            iou_a = _interval_iou(cand.start_a_s, cand.end_a_s, kept.start_a_s, kept.end_a_s)
            iou_b = _interval_iou(cand.start_b_s, cand.end_b_s, kept.start_b_s, kept.end_b_s)
            if iou_a >= cfg.same_occurrence_iou and iou_b >= cfg.same_occurrence_iou:
                duplicate = True
                break
        if not duplicate:
            deduped.append(cand)
    return deduped


@dataclasses.dataclass
class _Occurrence:
    occ_id: int
    episode_id: str
    starts: list[float]
    ends: list[float]

    @property
    def rep_start(self) -> float:
        return statistics.median(self.starts)

    @property
    def rep_end(self) -> float:
        return statistics.median(self.ends)


class _UnionFind:
    def __init__(self, size: int) -> None:
        self.parent = list(range(size))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


@dataclasses.dataclass(frozen=True)
class _ValidatedCluster:
    cluster_id: int
    markers: dict[str, IntroMarker]
    ambiguous_episodes: tuple[str, ...]
    dropped_episodes: dict[str, str]
    median_duration_s: float
    mean_bit_error: float


def _match_interval_for_episode(match: PairMatch, episode_id: str) -> tuple[float, float]:
    if match.ep_a == episode_id:
        return match.start_a_s, match.end_a_s
    return match.start_b_s, match.end_b_s


def _validate_cluster(
    cluster_id: int,
    occ_ids: Sequence[int],
    occurrences: Sequence[_Occurrence],
    cluster_edges: Sequence[tuple[int, int, PairMatch]],
    cfg: MatchConfig,
    *,
    unanimous_episodes: frozenset[str] | None = None,
) -> tuple[_ValidatedCluster | None, str]:
    """Validate one occurrence cluster for clique support, transitivity, and ambiguity.

    With ``unanimous_episodes`` (short-theme recovery), every listed episode must hold exactly
    one occurrence and agree pairwise with every other one: no repeats, drops, or partial quorum.
    """
    by_episode: dict[str, list[int]] = defaultdict(list)
    for oid in occ_ids:
        by_episode[occurrences[oid].episode_id].append(oid)

    ambiguous_eps = sorted(ep for ep, oids in by_episode.items() if len(oids) > 1)
    unambiguous_eps = sorted(ep for ep, oids in by_episode.items() if len(oids) == 1)
    if unanimous_episodes is not None:
        if ambiguous_eps:
            return None, "ambiguous_repeated_in_episode"
        if set(unambiguous_eps) != unanimous_episodes:
            return None, "short_theme_not_unanimous"
    if len(unambiguous_eps) < cfg.min_episodes:
        if ambiguous_eps:
            return None, "ambiguous_repeated_in_episode"
        return None, "insufficient_support"

    # Build pairwise match table among unambiguous episodes only.
    pair_map: dict[tuple[str, str], PairMatch] = {}
    ambiguous_set = set(ambiguous_eps)
    for _oa, _ob, match in cluster_edges:
        if match.ep_a in ambiguous_set or match.ep_b in ambiguous_set:
            continue
        key = (match.ep_a, match.ep_b) if match.ep_a < match.ep_b else (match.ep_b, match.ep_a)
        if key in pair_map:
            # Two distinct matches between the same pair inside one cluster -> ambiguous.
            return None, "ambiguous_pair_multiple_matches"
        pair_map[key] = match

    # Iteratively prune episodes that lack clique quorum or fail conservative intersection.
    active_eps: set[str] = set(unambiguous_eps)
    dropped: dict[str, str] = {}
    while len(active_eps) >= cfg.min_episodes:
        changed = False
        if unanimous_episodes is not None:
            required_peers = len(active_eps) - 1
        else:
            required_peers = max(cfg.min_episodes - 1, math.ceil(0.6 * (len(active_eps) - 1)))
        for ep in sorted(active_eps):
            peers = [
                other
                for other in active_eps
                if other != ep and ((ep, other) in pair_map or (other, ep) in pair_map)
            ]
            if len(peers) < required_peers:
                active_eps.remove(ep)
                dropped[ep] = "insufficient_peer_consensus"
                changed = True
                break

            starts: list[float] = []
            ends: list[float] = []
            for other in peers:
                key = (ep, other) if ep < other else (other, ep)
                s_ep, e_ep = _match_interval_for_episode(pair_map[key], ep)
                starts.append(s_ep)
                ends.append(e_ep)
            if min(ends) - max(starts) < cfg.min_duration_s:
                active_eps.remove(ep)
                dropped[ep] = "conservative_intersection_too_short"
                changed = True
                break
        if not changed:
            break

    if len(active_eps) < cfg.min_episodes:
        return None, "insufficient_clique_consensus"
    if unanimous_episodes is not None and dropped:
        return None, "short_theme_not_unanimous"

    # Verify lag transitivity across all matched triples in active_eps.
    ordered = sorted(active_eps)
    for i in range(len(ordered)):
        for j in range(i + 1, len(ordered)):
            m_ij = pair_map.get((ordered[i], ordered[j]))
            if m_ij is None:
                continue
            s_i_ij, _ = _match_interval_for_episode(m_ij, ordered[i])
            s_j_ij, _ = _match_interval_for_episode(m_ij, ordered[j])
            lag_ij = s_j_ij - s_i_ij
            for k in range(j + 1, len(ordered)):
                m_jk = pair_map.get((ordered[j], ordered[k]))
                m_ik = pair_map.get((ordered[i], ordered[k]))
                if m_jk is None or m_ik is None:
                    continue
                s_j_jk, _ = _match_interval_for_episode(m_jk, ordered[j])
                s_k_jk, _ = _match_interval_for_episode(m_jk, ordered[k])
                s_i_ik, _ = _match_interval_for_episode(m_ik, ordered[i])
                s_k_ik, _ = _match_interval_for_episode(m_ik, ordered[k])
                lag_jk = s_k_jk - s_j_jk
                lag_ik = s_k_ik - s_i_ik
                if abs((lag_ij + lag_jk) - lag_ik) > cfg.max_transitivity_error_s:
                    return None, "inconsistent_offset_transitivity"

    # Compute final conservative boundaries for each confirmed episode via intersection.
    markers: dict[str, IntroMarker] = {}
    all_errors: list[float] = []
    for ep in ordered:
        peer_matches = [
            pair_map[(ep, other) if ep < other else (other, ep)]
            for other in ordered
            if other != ep and ((ep, other) in pair_map or (other, ep) in pair_map)
        ]
        starts = [_match_interval_for_episode(m, ep)[0] for m in peer_matches]
        ends = [_match_interval_for_episode(m, ep)[1] for m in peer_matches]
        start_s = max(starts)
        end_s = min(ends)
        dur_s = end_s - start_s
        mean_err = sum(m.mean_bit_error for m in peer_matches) / len(peer_matches)
        all_errors.append(mean_err)
        mean_density = sum(m.active_density for m in peer_matches) / len(peer_matches)
        support_ratio = len(peer_matches) / (len(ordered) - 1)
        confidence = max(0.0, min(1.0, (1.0 - mean_err / 16.0) * mean_density * support_ratio))
        markers[ep] = IntroMarker(
            episode_id=ep,
            start_s=start_s,
            end_s=end_s,
            duration_s=dur_s,
            support_count=len(peer_matches) + 1,
            mean_bit_error=mean_err,
            confidence=confidence,
        )

    durations = [m.duration_s for m in markers.values()]
    median_dur = statistics.median(durations)
    allowed_spread = max(cfg.max_duration_spread_s, 0.2 * median_dur)
    if (max(durations) - min(durations)) > allowed_spread:
        return None, "inconsistent_segment_durations"

    return (
        _ValidatedCluster(
            cluster_id=cluster_id,
            markers=markers,
            ambiguous_episodes=tuple(ambiguous_eps),
            dropped_episodes=dropped,
            median_duration_s=median_dur,
            mean_bit_error=sum(all_errors) / len(all_errors),
        ),
        "ok",
    )


def _restrict_pair_match(
    match: PairMatch,
    fp_a: EpisodeFingerprint,
    fp_b: EpisodeFingerprint,
    start_a_s: float,
    end_a_s: float,
    cfg: MatchConfig,
) -> PairMatch | None:
    """Re-validate ``match`` on the frames whose bounded A-side times fall in ``[start_a_s, end_a_s]``."""
    idx_start_a = max(
        match.start_idx_a,
        math.ceil((start_a_s - cfg.boundary_trim_s - WINDOW_CENTER_OFFSET) / STEP_SECONDS - 1e-9),
    )
    idx_end_a = min(
        match.end_idx_a,
        math.floor((end_a_s + cfg.boundary_trim_s - WINDOW_CENTER_OFFSET) / STEP_SECONDS + 1e-9),
    )
    lag = match.lag_frames
    idx_start_b, idx_end_b = idx_start_a + lag, idx_end_a + lag
    new_start_a = _frame_to_center_s(idx_start_a) + cfg.boundary_trim_s
    new_end_a = _frame_to_center_s(idx_end_a) - cfg.boundary_trim_s
    dur_s = new_end_a - new_start_a
    if dur_s < cfg.min_duration_s or dur_s > cfg.max_duration_s:
        return None

    errors: list[int] = []
    good = 0
    for ia in range(idx_start_a, idx_end_a + 1):
        ib = ia + lag
        if fp_a.active_mask[ia] and fp_b.active_mask[ib]:
            err = (fp_a.hashes[ia] ^ fp_b.hashes[ib]).bit_count()
            errors.append(err)
            if err <= cfg.max_frame_bit_error:
                good += 1
    run_len = idx_end_a - idx_start_a + 1
    active_density = good / run_len
    if not errors or active_density < cfg.min_active_density:
        return None
    mean_err = sum(errors) / len(errors)
    if mean_err > cfg.max_mean_bit_error:
        return None
    if not _segment_has_diversity(fp_a.hashes, idx_start_a, idx_end_a, cfg):
        return None
    if not _segment_has_diversity(fp_b.hashes, idx_start_b, idx_end_b, cfg):
        return None
    return dataclasses.replace(
        match,
        start_idx_a=idx_start_a,
        end_idx_a=idx_end_a,
        start_idx_b=idx_start_b,
        end_idx_b=idx_end_b,
        start_a_s=new_start_a,
        end_a_s=new_end_a,
        start_b_s=_frame_to_center_s(idx_start_b) + cfg.boundary_trim_s,
        end_b_s=_frame_to_center_s(idx_end_b) - cfg.boundary_trim_s,
        mean_bit_error=mean_err,
        active_density=active_density,
        score=dur_s * active_density * max(0.0, 1.0 - mean_err / 16.0),
    )


def _triangle_core(
    match: PairMatch,
    pair_index: dict[tuple[str, str], list[PairMatch]],
    episode_ids: Sequence[str],
    cfg: MatchConfig,
) -> tuple[float, float, list[str]] | None:
    """Return the A-side core of ``match`` that every third episode independently confirms.

    For each third episode C, the A-C and B-C matches must land on the same C occurrence and
    agree with the A-B lag within the transitivity tolerance. More than one such triangle per C
    is ambiguous, so the match is left untouched. The core is the intersection over every C.
    """
    ep_a, ep_b = match.ep_a, match.ep_b
    lag_ab = match.start_b_s - match.start_a_s
    lo, hi = match.start_a_s, match.end_a_s
    witnesses: list[str] = []
    for ep_c in episode_ids:
        if ep_c in (ep_a, ep_b):
            continue
        cands: list[tuple[float, float]] = []
        for m_ac in pair_index.get(tuple(sorted((ep_a, ep_c))), []):
            s_a, e_a = _match_interval_for_episode(m_ac, ep_a)
            s_c1, e_c1 = _match_interval_for_episode(m_ac, ep_c)
            for m_bc in pair_index.get(tuple(sorted((ep_b, ep_c))), []):
                s_b, e_b = _match_interval_for_episode(m_bc, ep_b)
                s_c2, e_c2 = _match_interval_for_episode(m_bc, ep_c)
                if _interval_iou(s_c1, e_c1, s_c2, e_c2) < cfg.same_occurrence_iou:
                    continue
                if abs(lag_ab + (s_c2 - s_b) - (s_c1 - s_a)) > cfg.max_transitivity_error_s:
                    continue
                c_lo = max(match.start_a_s, s_a, s_b - lag_ab)
                c_hi = min(match.end_a_s, e_a, e_b - lag_ab)
                if c_hi - c_lo >= cfg.min_duration_s:
                    cands.append((c_lo, c_hi))
        if len(cands) > 1:
            return None
        if cands:
            lo, hi = max(lo, cands[0][0]), min(hi, cands[0][1])
            witnesses.append(ep_c)
    if not witnesses or hi - lo < cfg.min_duration_s:
        return None
    return lo, hi, witnesses


def _core_cuts_match(match: PairMatch, lo: float, hi: float, cfg: MatchConfig, *, edge_cut: bool) -> bool:
    """True when the triangle core ``[lo, hi]`` is materially smaller than ``match`` (A side).

    Always when the core would split into a separate occurrence (IoU below the grouping cut-off).
    With ``edge_cut`` (standard pass) also when the core drops more than the transitivity
    tolerance from either end: a recap about as long as the theme keeps IoU near 0.5, and the
    untrimmed match would then sit as a second position of that episode in the theme cluster.
    """
    if _interval_iou(lo, hi, match.start_a_s, match.end_a_s) < cfg.same_occurrence_iou:
        return True
    tol = cfg.max_transitivity_error_s
    return edge_cut and (lo - match.start_a_s > tol or match.end_a_s - hi > tol)


def _trim_partial_pair_matches(
    matches: Sequence[PairMatch],
    fingerprints: Sequence[EpisodeFingerprint],
    cfg: MatchConfig,
    *,
    edge_cut: bool = False,
    suffix_only: bool = False,
) -> tuple[list[PairMatch], list[dict[str, Any]], list[dict[str, Any]]]:
    """Cut pair matches back to their third-episode-proven core.

    A recap shared by only some episodes, played right next to the theme, merges with it into one
    long A-B match that no longer overlaps the theme-only matches enough to cluster with them (or,
    in the standard pass, out-votes them). Only a match whose core is materially smaller (see
    ``_core_cuts_match``) is replaced; the replacement is re-validated against the pass's own
    thresholds (never loosened), else the match is kept as is.

    With ``suffix_only`` a core may only drop the start of a match. A core that ends more than the
    transitivity tolerance before the match end (a shared prefix: [recap, theme] x3 + [recap], or
    equally [theme, recap] x3 + [theme]) is not trimmed but returned as ambiguous: audio alone
    cannot tell which part is the theme, so the caller abstains.
    """
    fps = {fp.episode_id: fp for fp in fingerprints}
    episode_ids = [fp.episode_id for fp in fingerprints]
    pair_index: dict[tuple[str, str], list[PairMatch]] = defaultdict(list)
    for m in matches:
        pair_index[tuple(sorted((m.ep_a, m.ep_b)))].append(m)

    out: list[PairMatch] = []
    trims: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    for m in matches:
        core = _triangle_core(m, pair_index, episode_ids, cfg)
        if core is not None and suffix_only and m.end_a_s - core[1] > cfg.max_transitivity_error_s:
            out.append(m)
            ambiguous.append(
                {
                    "pair": [m.ep_a, m.ep_b],
                    "match_a_s": [round(m.start_a_s, 3), round(m.end_a_s, 3)],
                    "core_a_s": [round(core[0], 3), round(core[1], 3)],
                    "witnesses": core[2],
                }
            )
            continue
        if core is None or not _core_cuts_match(m, core[0], core[1], cfg, edge_cut=edge_cut):
            out.append(m)
            continue
        restricted = _restrict_pair_match(m, fps[m.ep_a], fps[m.ep_b], core[0], core[1], cfg)
        if restricted is None:
            out.append(m)
            continue
        out.append(restricted)
        trims.append(
            {
                "pair": [m.ep_a, m.ep_b],
                "from_a_s": [round(m.start_a_s, 3), round(m.end_a_s, 3)],
                "to_a_s": [round(restricted.start_a_s, 3), round(restricted.end_a_s, 3)],
                "witnesses": core[2],
            }
        )
    return out, trims, ambiguous


def match_season(
    fingerprints: Sequence[EpisodeFingerprint],
    config: MatchConfig | None = None,
) -> SeasonResult:
    """Match a repeated opening segment across a season's episode fingerprints."""
    cfg = config or MatchConfig()
    episode_ids = [fp.episode_id for fp in fingerprints]
    if len(set(episode_ids)) != len(episode_ids):
        raise ValueError("Episode IDs must be unique within a season")

    if len(fingerprints) < cfg.min_episodes:
        return SeasonResult(
            status="rejected",
            reason="insufficient_episodes",
            intro_duration_s=None,
            markers={},
            skipped={ep: "insufficient_episodes" for ep in episode_ids},
            diagnostics={"episode_count": len(fingerprints), "min_episodes": cfg.min_episodes},
        )

    active_episodes = [fp for fp in fingerprints if fp.active_count > 0]
    if len(active_episodes) < cfg.min_episodes:
        return SeasonResult(
            status="rejected",
            reason="no_audio_features",
            intro_duration_s=None,
            markers={},
            skipped={fp.episode_id: "silent_or_static_audio" for fp in fingerprints},
            diagnostics={
                "episode_count": len(fingerprints),
                "active_episode_count": len(active_episodes),
            },
        )

    # Pre-build LSH indices once per episode for fast all-pairs alignment.
    band_indices = [_build_band_index(fp, cfg.max_bucket_entries) for fp in fingerprints]
    primary = _season_pass(fingerprints, band_indices, cfg)
    primary.diagnostics["match_mode"] = "standard"
    short_enabled = 0 < cfg.short_theme_min_duration_s < cfg.min_duration_s
    unanimous = frozenset(fp.episode_id for fp in active_episodes)

    def short_pass(*, suffix_only: bool = False) -> SeasonResult:
        # Short-theme recovery: a lower duration floor, but only accepted when every episode with
        # audio agrees pairwise on one unique, low-error segment and nothing else looks ambiguous.
        short_cfg = dataclasses.replace(
            cfg,
            min_duration_s=cfg.short_theme_min_duration_s,
            max_mean_bit_error=min(cfg.max_mean_bit_error, cfg.short_theme_max_mean_bit_error),
            min_active_density=max(cfg.min_active_density, cfg.short_theme_min_active_density),
        )
        return _season_pass(
            fingerprints, band_indices, short_cfg, unanimous_episodes=unanimous, suffix_only=suffix_only
        )

    if primary.status == "matched":
        # Overmark check: a recap next to a short theme in a quorum of episodes (e.g. 3 of 4)
        # matches as one long segment and the theme-only episode is skipped. The standard pass
        # cannot see the theme below its floor, so ask the unanimous short pass, and take its
        # answer only when it lies inside every standard marker (it can only narrow them). A shared
        # prefix found on the way (recap-only episode) abstains rather than keep the merged block.
        if (
            short_enabled
            and cfg.standard_partial_trim
            and "no_consensus_match" in primary.skipped.values()
        ):
            short = short_pass(suffix_only=True)
            verdict = _short_result_narrows(primary, short, cfg)
            primary.diagnostics["overmark_check"] = {"short_reason": short.reason, "verdict": verdict}
            if verdict == "ambiguous":
                diagnostics = dict(primary.diagnostics)
                diagnostics["standard_markers"] = {
                    ep: [round(m.start_s, 3), round(m.end_s, 3)] for ep, m in primary.markers.items()
                }
                diagnostics["ambiguous_partial_segments"] = short.diagnostics["ambiguous_partial_segments"]
                return SeasonResult(
                    status="rejected",
                    reason="ambiguous_partial_segment",
                    intro_duration_s=None,
                    markers={},
                    skipped={ep: "ambiguous_partial_segment" for ep in episode_ids},
                    diagnostics=diagnostics,
                )
            if verdict == "narrowed":
                short.diagnostics["match_mode"] = "short_theme"
                short.diagnostics["standard_rejection"] = "quorum_overmark"
                short.diagnostics["standard_markers"] = {
                    ep: [round(m.start_s, 3), round(m.end_s, 3)] for ep, m in primary.markers.items()
                }
                return short
        return primary

    if primary.reason not in _SHORT_THEME_RECOVERABLE_REASONS or not short_enabled:
        return primary

    short = short_pass()
    if short.status == "matched":
        short.diagnostics["match_mode"] = "short_theme"
        short.diagnostics["standard_rejection"] = primary.reason
        return short
    primary.diagnostics["short_theme_recovery"] = {
        "reason": short.reason,
        "cluster_rejections": short.diagnostics.get("cluster_rejections", []),
    }
    if "partial_trims" in short.diagnostics:
        primary.diagnostics["short_theme_recovery"]["partial_trims"] = short.diagnostics["partial_trims"]
    return primary


_SHORT_THEME_RECOVERABLE_REASONS = frozenset({"no_shared_segment", "no_consensus_intro"})


def _short_result_narrows(primary: SeasonResult, short: SeasonResult, cfg: MatchConfig) -> str:
    """Decide whether a unanimous short-pass result may replace a standard match.

    Returns ``"ambiguous"`` when the short pass abstained on a shared prefix (the caller then
    abstains too) and ``"narrowed"`` only when the short pass matched, marks every episode the standard pass
    marked, keeps each of those markers strictly inside the standard marker, and is materially
    shorter (by more than the transitivity tolerance) in at least one of them. Anything else keeps
    the standard answer, so the check can never extend a marker an episode already had.
    """
    if short.reason == "ambiguous_partial_segment":
        return "ambiguous"
    if short.status != "matched":
        return "short_not_matched"
    tol = cfg.max_transitivity_error_s
    shorter = False
    for ep, std in primary.markers.items():
        cand = short.markers.get(ep)
        if cand is None:
            return "short_misses_episode"
        if cand.start_s < std.start_s or cand.end_s > std.end_s:
            return "short_outside_standard"
        if std.duration_s - cand.duration_s > tol:
            shorter = True
    return "narrowed" if shorter else "not_shorter"


def _season_pass(
    fingerprints: Sequence[EpisodeFingerprint],
    band_indices: Sequence[tuple[dict[int, list[int]], ...]],
    cfg: MatchConfig,
    *,
    unanimous_episodes: frozenset[str] | None = None,
    suffix_only: bool = False,
) -> SeasonResult:
    """Run one all-pairs alignment + clustering pass at ``cfg``'s duration floor.

    The standard pass (with ``cfg.standard_partial_trim``) always runs the trim ``suffix_only``;
    the short pass does so only when asked (the overmark check). A shared-prefix ambiguity then
    rejects the pass as ``ambiguous_partial_segment``.
    """
    episode_ids = [fp.episode_id for fp in fingerprints]
    all_pair_matches: list[PairMatch] = []
    for i in range(len(fingerprints)):
        for j in range(i + 1, len(fingerprints)):
            all_pair_matches.extend(
                find_pair_matches(fingerprints[i], fingerprints[j], cfg, bands_b=band_indices[j])
            )

    if not all_pair_matches:
        return SeasonResult(
            status="rejected",
            reason="no_shared_segment",
            intro_duration_s=None,
            markers={},
            skipped={ep: "no_match" for ep in episode_ids},
            diagnostics={"episode_count": len(fingerprints), "pair_match_count": 0},
        )

    partial_trims: list[dict[str, Any]] = []
    partial_ambiguity: list[dict[str, Any]] = []
    if unanimous_episodes is not None:
        if cfg.short_theme_partial_trim:
            all_pair_matches, partial_trims, partial_ambiguity = _trim_partial_pair_matches(
                all_pair_matches, fingerprints, cfg, suffix_only=suffix_only
            )
    elif cfg.standard_partial_trim:
        all_pair_matches, partial_trims, partial_ambiguity = _trim_partial_pair_matches(
            all_pair_matches, fingerprints, cfg, edge_cut=True, suffix_only=True
        )
    if partial_ambiguity:
        return SeasonResult(
            status="rejected",
            reason="ambiguous_partial_segment",
            intro_duration_s=None,
            markers={},
            skipped={ep: "ambiguous_partial_segment" for ep in episode_ids},
            diagnostics={
                "episode_count": len(fingerprints),
                "pair_match_count": len(all_pair_matches),
                "ambiguous_partial_segments": partial_ambiguity,
            },
        )

    # Group per-episode matched intervals into distinct occurrences (by IoU).
    occurrences: list[_Occurrence] = []
    ep_occurrences: dict[str, list[_Occurrence]] = defaultdict(list)

    def get_or_create_occurrence(episode_id: str, start_s: float, end_s: float) -> int:
        best_occ: _Occurrence | None = None
        best_iou = 0.0
        for occ in ep_occurrences[episode_id]:
            iou = _interval_iou(start_s, end_s, occ.rep_start, occ.rep_end)
            if iou >= cfg.same_occurrence_iou and iou > best_iou:
                best_iou = iou
                best_occ = occ
        if best_occ is not None:
            best_occ.starts.append(start_s)
            best_occ.ends.append(end_s)
            return best_occ.occ_id
        occ = _Occurrence(occ_id=len(occurrences), episode_id=episode_id, starts=[start_s], ends=[end_s])
        occurrences.append(occ)
        ep_occurrences[episode_id].append(occ)
        return occ.occ_id

    edges: list[tuple[int, int, PairMatch]] = []
    for match in all_pair_matches:
        oa = get_or_create_occurrence(match.ep_a, match.start_a_s, match.end_a_s)
        ob = get_or_create_occurrence(match.ep_b, match.start_b_s, match.end_b_s)
        edges.append((oa, ob, match))

    uf = _UnionFind(len(occurrences))
    for oa, ob, _match in edges:
        uf.union(oa, ob)

    comp_occs: dict[int, list[int]] = defaultdict(list)
    for occ in occurrences:
        comp_occs[uf.find(occ.occ_id)].append(occ.occ_id)

    comp_edges: dict[int, list[tuple[int, int, PairMatch]]] = defaultdict(list)
    for oa, ob, match in edges:
        comp_edges[uf.find(oa)].append((oa, ob, match))

    valid_clusters: list[_ValidatedCluster] = []
    rejection_reasons: list[str] = []
    for cid, oids in sorted(comp_occs.items()):
        cluster, reason = _validate_cluster(
            cid, oids, occurrences, comp_edges[cid], cfg, unanimous_episodes=unanimous_episodes
        )
        if cluster is not None:
            valid_clusters.append(cluster)
        else:
            rejection_reasons.append(reason)

    diagnostics: dict[str, Any] = {
        "episode_count": len(fingerprints),
        "pair_match_count": len(all_pair_matches),
        "occurrence_count": len(occurrences),
        "cluster_count": len(comp_occs),
        "valid_cluster_count": len(valid_clusters),
        "cluster_rejections": rejection_reasons,
    }
    if partial_trims:
        diagnostics["partial_trims"] = partial_trims

    if len(valid_clusters) > 1:
        return SeasonResult(
            status="rejected",
            reason="ambiguous_multiple_candidates",
            intro_duration_s=None,
            markers={},
            skipped={ep: "ambiguous_multiple_candidates" for ep in episode_ids},
            diagnostics=diagnostics,
        )

    # Short-theme recovery refuses to pick a winner while any other cluster looks ambiguous.
    strict_blockers = [
        r
        for r in rejection_reasons
        if r.startswith("ambiguous_") or r == "inconsistent_offset_transitivity"
    ]
    if unanimous_episodes is not None and valid_clusters and strict_blockers:
        return SeasonResult(
            status="rejected",
            reason=strict_blockers[0],
            intro_duration_s=None,
            markers={},
            skipped={ep: strict_blockers[0] for ep in episode_ids},
            diagnostics=diagnostics,
        )

    if len(valid_clusters) == 0:
        if any(r.startswith("ambiguous_") for r in rejection_reasons):
            final_reason = next(r for r in rejection_reasons if r.startswith("ambiguous_"))
        elif "inconsistent_offset_transitivity" in rejection_reasons:
            final_reason = "inconsistent_offset_transitivity"
        else:
            final_reason = "no_consensus_intro"
        return SeasonResult(
            status="rejected",
            reason=final_reason,
            intro_duration_s=None,
            markers={},
            skipped={ep: final_reason for ep in episode_ids},
            diagnostics=diagnostics,
        )

    winner = valid_clusters[0]
    skipped: dict[str, str] = {}
    for fp in fingerprints:
        ep = fp.episode_id
        if ep in winner.markers:
            continue
        if ep in winner.ambiguous_episodes:
            skipped[ep] = "ambiguous_multiple_positions"
        elif ep in winner.dropped_episodes:
            skipped[ep] = winner.dropped_episodes[ep]
        elif fp.active_count == 0:
            skipped[ep] = "silent_or_static_audio"
        else:
            skipped[ep] = "no_consensus_match"

    return SeasonResult(
        status="matched",
        reason="ok",
        intro_duration_s=winner.median_duration_s,
        markers=winner.markers,
        skipped=skipped,
        diagnostics=diagnostics,
    )


def analyze_episodes(
    paths: Sequence[Path],
    config: MatchConfig | None = None,
    *,
    ffmpeg_bin: str = "ffmpeg",
) -> SeasonResult:
    """Fingerprint each episode's opening window and match a shared season intro."""
    cfg = config or MatchConfig()
    if len(paths) < cfg.min_episodes:
        return SeasonResult(
            status="rejected",
            reason="insufficient_episodes",
            intro_duration_s=None,
            markers={},
            skipped={Path(p).name: "insufficient_episodes" for p in paths},
            diagnostics={"episode_count": len(paths), "min_episodes": cfg.min_episodes},
        )

    # Disambiguate episode IDs if basenames collide across directories.
    path_list = [Path(p) for p in paths]
    name_counts = Counter(p.name for p in path_list)
    fps: list[EpisodeFingerprint] = []
    for path in path_list:
        ep_id = str(path) if name_counts[path.name] > 1 else path.name
        fps.append(fingerprint_episode(path, ffmpeg_bin=ffmpeg_bin, episode_id=ep_id, config=cfg))
    return match_season(fps, cfg)


def _format_timestamp(seconds: float) -> str:
    mins, secs = divmod(seconds, 60.0)
    return f"{int(mins):02d}:{secs:05.2f}"


def _format_human(result: SeasonResult) -> str:
    lines = [f"Status: {result.status} ({result.reason})"]
    if result.diagnostics.get("match_mode") == "short_theme":
        lines.append("Mode: short-theme recovery (unanimous, stricter thresholds)")
    if result.intro_duration_s is not None:
        lines.append(f"Consensus intro duration: {result.intro_duration_s:.2f}s")
    if result.markers:
        lines.append("Markers:")
        for ep, marker in result.markers.items():
            lines.append(
                f"  {ep}: {_format_timestamp(marker.start_s)} -> {_format_timestamp(marker.end_s)} "
                f"({marker.duration_s:.2f}s, support={marker.support_count}, "
                f"bit_err={marker.mean_bit_error:.2f}, conf={marker.confidence:.2f})"
            )
    if result.skipped:
        lines.append("Skipped:")
        for ep, reason in result.skipped.items():
            lines.append(f"  {ep}: {reason}")
    return "\n".join(lines)


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Offline Skip Intro prototype: match a repeated opening audio segment across at least "
            "three episodes of a season using ffmpeg Chromaprint fingerprints."
        )
    )
    parser.add_argument(
        "episodes",
        nargs="+",
        type=Path,
        help="Paths to episode media/audio files from one season (at least --min-episodes).",
    )
    parser.add_argument(
        "--window",
        type=float,
        default=600.0,
        help="Maximum opening window in seconds to fingerprint per episode (default: 600).",
    )
    parser.add_argument(
        "--min-episodes",
        type=int,
        default=3,
        help="Minimum episodes that must agree on an intro (default: 3, minimum: 3).",
    )
    parser.add_argument(
        "--min-duration",
        type=float,
        default=15.0,
        help="Minimum conservative marker duration in seconds (default: 15).",
    )
    parser.add_argument(
        "--max-duration",
        type=float,
        default=120.0,
        help="Maximum conservative marker duration in seconds (default: 120).",
    )
    parser.add_argument(
        "--short-min-duration",
        type=float,
        default=8.0,
        help=(
            "Duration floor in seconds for the stricter short-theme recovery pass that runs only when "
            "the standard pass finds no intro; 0 disables it (default: 8)."
        ),
    )
    parser.add_argument(
        "--trim",
        type=float,
        default=0.5,
        help="Additional inward conservative trim in seconds applied to both ends (default: 0.5).",
    )
    parser.add_argument(
        "--ffmpeg",
        default="ffmpeg",
        help="Path to ffmpeg binary with chromaprint muxer support (default: ffmpeg).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Output machine-readable JSON.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    try:
        cfg = MatchConfig(
            window_s=args.window,
            min_episodes=args.min_episodes,
            min_duration_s=args.min_duration,
            max_duration_s=args.max_duration,
            short_theme_min_duration_s=args.short_min_duration,
            boundary_trim_s=args.trim,
        )
        result = analyze_episodes(args.episodes, cfg, ffmpeg_bin=args.ffmpeg)
    except (ValueError, FingerprintError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.as_json:
        print(json.dumps(result.to_dict(), indent=2, sort_keys=True))
    else:
        print(_format_human(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
