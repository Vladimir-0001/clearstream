#!/usr/bin/env python3
"""Opt-in chapter-guided window for the offline Skip Intro matcher (docs/INTRO-CHAPTERS.md).

The matcher (scripts/intro_match.py) reads each episode's first 600 s. An opening that
starts later is never seen. Some files carry a chapter titled like "Intro" or "Opening".
This tool reads that chapter (bounded) and, only for an episode whose chapter ends past the
baseline window, fingerprints a short window around it instead of the first 600 s. The
unchanged matcher then decides. A chapter never creates a marker. Chromaprint agreement
across at least three episodes does. The chapter only chooses where to listen.

Safety contract:
- Off by default. Without ``--chapter-guided`` the result is exactly ``intro_match``'s.
- Only episodes whose intro chapter ends past ``window_s`` move. Every other episode keeps
  the baseline 0..window_s read, so no file's read is widened.
- A guided read is at most ``max_span_s`` (300 s) of audio, starting at most
  ``max_chapter_start_s`` (1800 s) in, after a bounded chapter probe (20 s timeout, 1 MB
  output cap, 256 chapters, 64-character titles).
- Missing, malformed, overlapping, past-end-of-file, ambiguous, oversized or out-of-range
  chapters leave that episode on the baseline window. A ``malformed`` chapter list also vetoes
  any marker on that episode, on the baseline and fallback paths too (whole season abstains).
- Inputs must be existing local regular files. ffprobe and ffmpeg read them through the ``file``
  protocol only (``-protocol_whitelist file``), for the probe, guided and baseline reads alike.
- Quorum counts distinct files: paths that name the same file (hard link, symlink, repeat) are
  read once and the extras get no marker.
- Every marker in an opt-in answer must lie wholly inside its episode's confirmed intro chapter,
  in exact and in serialized (3-decimal) time. A guided-match marker on an episode without a
  confirmed intro chapter, or any marker outside one, makes the whole season abstain (no
  markers). Markers are never trimmed into agreement.
- Marker times are absolute (window offset added back). Chapter titles are never logged.

Standard library + ``ffmpeg``/``ffprobe`` only. Offline only: no server, worker, UI or library sweep.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import itertools
import json
import math
import os
import selectors
import shutil
import stat
import struct
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any


def _load_intro_match() -> Any:
    """Load the sibling matcher by path (no sys.path change), reusing an already loaded copy."""
    existing = sys.modules.get("intro_match")
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location("intro_match", Path(__file__).resolve().parent / "intro_match.py")
    if spec is None or spec.loader is None:
        raise ImportError("cannot load scripts/intro_match.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


intro_match = _load_intro_match()

# Exact lowercase titles accepted as "this chapter is the opening". Anything else is ignored.
INTRO_TITLES = frozenset(
    {
        "intro",
        "intro sequence",
        "opening",
        "opening credits",
        "opening titles",
        "opening theme",
        "op",
        "theme",
        "title sequence",
        "main title",
        "main titles",
    }
)


@dataclasses.dataclass(frozen=True)
class ChapterConfig:
    """Bounds for the chapter probe and the guided window."""

    pad_s: float = 30.0
    max_span_s: float = 300.0
    min_chapter_s: float = 3.0
    max_chapter_start_s: float = 1800.0
    max_chapters: int = 256
    max_title_chars: int = 64
    probe_timeout_s: float = 20.0
    max_probe_bytes: int = 1_000_000
    fingerprint_timeout_s: float = 120.0

    def __post_init__(self) -> None:
        if self.pad_s < 0:
            raise ValueError("pad_s must be non-negative")
        if self.max_span_s <= 2 * self.pad_s + self.min_chapter_s:
            raise ValueError("max_span_s must leave room for a chapter between the pads")
        if self.max_span_s > 600.0:
            raise ValueError("max_span_s may not exceed 600 s (no read longer than the baseline window)")
        if self.max_chapters < 1 or self.max_title_chars < 1 or self.max_probe_bytes < 1024:
            raise ValueError("probe caps must be positive")

    @property
    def max_chapter_s(self) -> float:
        return self.max_span_s - 2 * self.pad_s


@dataclasses.dataclass(frozen=True)
class IntroChapter:
    start_s: float
    end_s: float
    file_duration_s: float | None = None  # container duration from the same probe, when known

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s


@dataclasses.dataclass(frozen=True)
class ChapterPlan:
    """Where to listen for one episode. ``flag`` is anonymous (never a title)."""

    flag: str
    offset_s: float = 0.0
    span_s: float | None = None  # None = baseline 0..window_s
    chapter: IntroChapter | None = None

    @property
    def guided(self) -> bool:
        return self.span_s is not None


def _finite_seconds(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        try:
            out = float(value)
        except OverflowError:  # an int such as 10**400 has no float
            return None
    elif isinstance(value, str) and 0 < len(value) <= 32:
        try:
            out = float(value)
        except ValueError:
            return None
    else:
        return None
    return out if math.isfinite(out) else None


def _is_intro_title(title: Any, cfg: ChapterConfig) -> bool:
    if not isinstance(title, str) or not title or len(title) > cfg.max_title_chars:
        return False
    if not title.isascii():  # no look-alike letters (e.g. Cyrillic U+0456 for "i")
        return False
    return " ".join(title.lower().split()) in INTRO_TITLES


def select_intro_chapter(raw: Any, cfg: ChapterConfig | None = None) -> tuple[IntroChapter | None, str]:
    """Pick the one intro chapter from ffprobe's JSON object, or say why not (anonymous flag).

    ``raw`` must carry ``format.duration``: every chapter has to fit inside the file
    (0 <= start < end <= duration) and no two chapters may overlap. Any violation makes the
    whole list ``malformed``, because then no chapter boundary can be trusted.
    """
    cfg = cfg or ChapterConfig()
    if not isinstance(raw, dict):
        return None, "malformed"
    chapters = raw.get("chapters", [])
    if not isinstance(chapters, list):
        return None, "malformed"
    if not chapters:
        return None, "no_chapters"
    if len(chapters) > cfg.max_chapters:
        return None, "too_many_chapters"
    fmt = raw.get("format")
    duration = _finite_seconds(fmt.get("duration")) if isinstance(fmt, dict) else None
    if duration is None or duration <= 0:
        return None, "malformed"
    found: list[IntroChapter] = []
    spans: list[tuple[float, float]] = []
    for chapter in chapters:
        if not isinstance(chapter, dict):
            return None, "malformed"
        start = _finite_seconds(chapter.get("start_time"))
        end = _finite_seconds(chapter.get("end_time"))
        # One bad chapter makes the whole list untrustworthy: any timing in it may be wrong.
        if start is None or end is None or start < 0 or end <= start or end > duration:
            return None, "malformed"
        spans.append((start, end))
        tags = chapter.get("tags")
        title = tags.get("title") if isinstance(tags, dict) else None
        if _is_intro_title(title, cfg):
            found.append(IntroChapter(start, end, duration))
    spans.sort()
    if any(nxt[0] < prev[1] for prev, nxt in itertools.pairwise(spans)):
        return None, "malformed"  # overlapping chapters: e.g. a cold open running into the intro
    if not found:
        return None, "no_intro_title"
    if len(found) > 1:
        return None, "ambiguous_intro_title"
    chapter = found[0]
    if not cfg.min_chapter_s <= chapter.duration_s <= cfg.max_chapter_s:
        return None, "duration_out_of_range"
    if chapter.start_s > cfg.max_chapter_start_s:
        return None, "beyond_max_offset"
    return chapter, "ok"


def plan_window(chapter: IntroChapter | None, flag: str, window_s: float, cfg: ChapterConfig) -> ChapterPlan:
    """Guided read only when the chapter (plus pad) ends past the baseline window."""
    if chapter is None:
        return ChapterPlan(flag=flag)
    if chapter.end_s + cfg.pad_s <= window_s:
        return ChapterPlan(flag="inside_baseline", chapter=chapter)
    offset = max(0.0, chapter.start_s - cfg.pad_s)
    span = min(cfg.max_span_s, chapter.end_s + cfg.pad_s - offset)
    if chapter.file_duration_s is not None:
        span = min(span, chapter.file_duration_s - offset)  # never ask for audio past the end of file
    return ChapterPlan(flag="guided", offset_s=offset, span_s=span, chapter=chapter)


_MAX_FINGERPRINT_BYTES = 8_000_000  # raw Chromaprint is ~25 B/s; 600 s is ~15 kB


def _run_bounded(cmd: Sequence[str], *, timeout_s: float, max_bytes: int,
                 stdin: int = subprocess.DEVNULL) -> tuple[str, bytes]:
    """Run ``cmd`` reading at most ``max_bytes`` of stdout within ``timeout_s``.

    Returns (status, stdout): status is ``ok``, ``failed``, ``timeout`` or ``output_too_large``.
    The child is killed on timeout or overflow, so a hostile file cannot stall or flood the tool.
    """
    try:
        proc = subprocess.Popen(  # noqa: S603 - explicit argv list, no shell
            list(cmd), stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
    except OSError:
        return "failed", b""
    assert proc.stdout is not None
    deadline = time.monotonic() + timeout_s
    chunks: list[bytes] = []
    total = 0
    status = "ok"
    with selectors.DefaultSelector() as sel:
        sel.register(proc.stdout, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                status = "timeout"
                break
            if not sel.select(remaining):
                continue
            chunk = os.read(proc.stdout.fileno(), 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                status = "output_too_large"
                break
            chunks.append(chunk)
    if status != "ok":
        proc.kill()
    try:
        rc = proc.wait(timeout=max(1.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        status = "timeout" if status == "ok" else status
        rc = -1
    proc.stdout.close()
    if status == "ok" and rc != 0:
        status = "failed"
    return status, b"".join(chunks)


def _local_file_key(path: Path) -> tuple[int, int] | None:
    """(st_dev, st_ino) of an existing local regular file, else None.

    Follows symlinks, so a link and its target, or two hard links, give the same key. Anything
    that is not a plain path to a regular file (``data:``/``http:`` URLs, devices, FIFOs,
    directories, missing paths) gives None and is never handed to ffprobe or ffmpeg.
    """
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return st.st_dev, st.st_ino


def _file_input(path: Path) -> str:
    """ffmpeg/ffprobe input for a checked local file: absolute ``file:`` URL, read under a file-only whitelist."""
    return "file:" + os.path.realpath(path)


def probe_intro_chapter(
    path: Path, *, ffprobe_bin: str = "ffprobe", config: ChapterConfig | None = None
) -> tuple[IntroChapter | None, str]:
    """Read the file's chapters and duration with ffprobe (bounded) and pick its one intro chapter."""
    cfg = config or ChapterConfig()
    if _local_file_key(Path(path)) is None:
        return None, "not_local_file"
    resolved = shutil.which(ffprobe_bin) if "/" not in ffprobe_bin else ffprobe_bin
    if not resolved:
        return None, "probe_unavailable"
    cmd = [resolved, "-v", "error", "-protocol_whitelist", "file", "-print_format", "json", "-show_chapters"]
    cmd += ["-show_entries", "format=duration", "-i", _file_input(Path(path))]
    status, out = _run_bounded(cmd, timeout_s=cfg.probe_timeout_s, max_bytes=cfg.max_probe_bytes)
    if status != "ok":
        return None, f"probe_{status}"
    try:
        raw = json.loads(out.decode("utf-8", errors="strict"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None, "malformed"
    return select_intro_chapter(raw, cfg)


def _read_fingerprint(
    path: Path,
    *,
    offset_s: float,
    span_s: float,
    episode_id: str,
    match_config: Any,
    ffmpeg_bin: str,
    timeout_s: float,
) -> Any:
    """Chromaprint ``span_s`` seconds from ``offset_s`` of a local regular file (file protocol only).

    ``offset_s == 0`` omits ``-ss``, giving the same argv shape as the matcher's own baseline read.
    """
    if not (math.isfinite(offset_s) and math.isfinite(span_s)) or offset_s < 0 or span_s <= 0:
        raise ValueError("fingerprint window out of bounds")
    media_path = Path(path)
    if _local_file_key(media_path) is None:
        raise intro_match.FingerprintError(f"episode {episode_id} is not an existing local regular file")
    resolved = shutil.which(ffmpeg_bin) if "/" not in ffmpeg_bin else ffmpeg_bin
    if not resolved:
        raise intro_match.FingerprintError(f"ffmpeg binary not found: {ffmpeg_bin}")
    cmd = [resolved, "-hide_banner", "-nostdin", "-loglevel", "error"]
    if offset_s > 0:
        cmd += ["-ss", f"{offset_s:.3f}"]
    cmd += ["-protocol_whitelist", "file", "-i", _file_input(media_path), "-t", f"{span_s:.3f}"]
    cmd += ["-vn", "-sn", "-dn", "-ac", "1", "-ar", str(intro_match.CHROMAPRINT_SAMPLE_RATE)]
    cmd += ["-f", "chromaprint", "-fp_format", "raw", "-"]
    status, raw = _run_bounded(cmd, timeout_s=timeout_s, max_bytes=_MAX_FINGERPRINT_BYTES)
    if status != "ok":
        raise intro_match.FingerprintError(f"ffmpeg chromaprint {status} on episode {episode_id}")
    usable_len = len(raw) - (len(raw) % 4)
    hashes = struct.unpack(f"={usable_len // 4}I", raw[:usable_len]) if usable_len else ()
    active_mask = intro_match.compute_active_mask(
        hashes,
        static_run_frames=match_config.static_run_frames,
        static_max_adj_bits=match_config.static_max_adj_bits,
    )
    return intro_match.EpisodeFingerprint(
        episode_id=episode_id, hashes=hashes, active_mask=active_mask, window_s=span_s
    )


def fingerprint_window(
    path: Path,
    *,
    offset_s: float,
    span_s: float,
    episode_id: str,
    match_config: Any,
    ffmpeg_bin: str = "ffmpeg",
    timeout_s: float = 120.0,
) -> Any:
    """Guided read: chromaprint ``span_s`` (at most 600 s) starting at ``offset_s`` (input seek)."""
    if not (math.isfinite(offset_s) and math.isfinite(span_s)) or offset_s < 0 or not 0 < span_s <= 600.0:
        raise ValueError("guided window out of bounds")
    return _read_fingerprint(
        path,
        offset_s=offset_s,
        span_s=span_s,
        episode_id=episode_id,
        match_config=match_config,
        ffmpeg_bin=ffmpeg_bin,
        timeout_s=timeout_s,
    )


def _shift_marker(marker: Any, offset_s: float) -> Any:
    if offset_s == 0:
        return marker
    return dataclasses.replace(marker, start_s=marker.start_s + offset_s, end_s=marker.end_s + offset_s)


def _episode_ids(paths: Sequence[Path]) -> list[str]:
    names = Counter(p.name for p in paths)
    return [str(p) if names[p.name] > 1 else p.name for p in paths]


def _marker_inside(marker: Any, chapter: IntroChapter) -> bool:
    """True only if the whole marker lies inside the chapter, exactly and as serialized (3 decimals).

    No tolerance: a marker that starts in a recap or ends in the story is outside, however close.
    """
    start, end = marker.start_s, marker.end_s
    if not (math.isfinite(start) and math.isfinite(end)) or not chapter.start_s <= start < end <= chapter.end_s:
        return False
    return chapter.start_s <= round(start, 3) and round(end, 3) <= chapter.end_s


def _disagreeing(result: Any, plans: dict[str, ChapterPlan], *, require_chapter: bool) -> list[str]:
    """Marked episodes whose marker is not wholly inside their confirmed intro chapter.

    With ``require_chapter`` (a guided answer), a marked episode without a confirmed intro chapter
    also counts: its marker has no chapter evidence and may sit in a recap, cold open or story.
    A marked episode whose chapter list is ``malformed`` always counts, on every path: the file
    has chapters that cannot be trusted (e.g. an intro ending past the end of file), so no marker
    on it can be checked. Only genuinely absent chapter evidence lets a baseline marker stand.
    """
    bad = []
    for ep, marker in result.markers.items():
        plan = plans.get(ep)
        chapter = plan.chapter if plan is not None else None
        if chapter is None:
            if require_chapter or (plan is not None and plan.flag == "malformed"):
                bad.append(ep)
        elif not _marker_inside(marker, chapter):
            bad.append(ep)
    return sorted(bad)


def _abstain(result: Any, guidance: dict[str, Any], checked_mode: str, disagreeing: list[str]) -> Any:
    """Whole-season abstention: no markers at all, never trimmed ones."""
    skipped = dict(result.skipped)
    for ep in result.markers:
        skipped[ep] = "chapter_disagreement" if ep in disagreeing else "season_abstained"
    diagnostics = dict(result.diagnostics)
    diagnostics["chapter_guidance"] = {
        **guidance,
        "mode": "abstained",
        "checked_mode": checked_mode,
        "verdict": "chapter_disagreement",
        "disagreeing": disagreeing,
    }
    return dataclasses.replace(
        result,
        status="rejected",
        reason="chapter_disagreement",
        intro_duration_s=None,
        markers={},
        skipped=skipped,
        diagnostics=diagnostics,
    )


def analyze_with_chapters(
    paths: Sequence[Path],
    config: Any = None,
    chapter_config: ChapterConfig | None = None,
    *,
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
) -> Any:
    """Chapter-guided season match. Returns an ``intro_match.SeasonResult`` with absolute marker times.

    Inputs must be existing local regular files (``ValueError`` otherwise). Paths naming the same
    file count once. Diagnostics gain ``chapter_guidance`` (mode, anonymous per-episode flags,
    window offsets, verdict). Other diagnostics stay window-relative, as the matcher reports them.
    """
    cfg = config or intro_match.MatchConfig()
    ccfg = chapter_config or ChapterConfig()
    path_list = [Path(p) for p in paths]
    keys = []
    for index, path in enumerate(path_list, start=1):
        key = _local_file_key(path)
        if key is None:
            raise ValueError(f"episode input {index} is not an existing local regular file")
        keys.append(key)
    ids = _episode_ids(path_list)
    seen: set[tuple[int, int]] = set()
    distinct: list[tuple[str, Path]] = []
    duplicates: list[str] = []
    for ep_id, path, key in zip(ids, path_list, keys, strict=True):
        if key in seen:
            duplicates.append(ep_id)  # same file under another name: read once, never counted twice
        else:
            seen.add(key)
            distinct.append((ep_id, path))
    dup_skips = {ep: "duplicate_file" for ep in duplicates}

    if len(distinct) < cfg.min_episodes:
        return intro_match.SeasonResult(
            status="rejected",
            reason="insufficient_episodes",
            intro_duration_s=None,
            markers={},
            skipped={**{ep: "insufficient_episodes" for ep, _ in distinct}, **dup_skips},
            diagnostics={
                "episode_count": len(distinct),
                "min_episodes": cfg.min_episodes,
                "chapter_guidance": {
                    "episodes": dict.fromkeys(duplicates, "duplicate_file"),
                    "window_offsets_s": {},
                    "mode": "baseline",
                    "verdict": "insufficient_distinct_files",
                },
            },
        )

    plans: dict[str, ChapterPlan] = {}
    for ep_id, path in distinct:
        chapter, flag = probe_intro_chapter(path, ffprobe_bin=ffprobe_bin, config=ccfg)
        plans[ep_id] = plan_window(chapter, flag, cfg.window_s, ccfg)

    guidance: dict[str, Any] = {
        "episodes": {**{ep: plan.flag for ep, plan in plans.items()}, **dict.fromkeys(duplicates, "duplicate_file")},
        "window_offsets_s": {ep: round(plan.offset_s, 3) for ep, plan in plans.items() if plan.guided},
    }
    baseline_fps: dict[str, Any] = {}

    def baseline_fp(ep_id: str, path: Path) -> Any:
        if ep_id not in baseline_fps:
            baseline_fps[ep_id] = _read_fingerprint(
                path,
                offset_s=0.0,
                span_s=cfg.window_s,
                episode_id=ep_id,
                match_config=cfg,
                ffmpeg_bin=ffmpeg_bin,
                timeout_s=ccfg.fingerprint_timeout_s,
            )
        return baseline_fps[ep_id]

    def finish(result: Any, mode: str, verdict: str, *, require_chapter: bool) -> Any:
        if dup_skips:
            result = dataclasses.replace(result, skipped={**result.skipped, **dup_skips})
        bad = _disagreeing(result, plans, require_chapter=require_chapter)
        if bad:
            return _abstain(result, guidance, mode, bad)
        diagnostics = dict(result.diagnostics)
        diagnostics["chapter_guidance"] = {**guidance, "mode": mode, "verdict": verdict}
        return dataclasses.replace(result, diagnostics=diagnostics)

    def baseline_result(mode: str, verdict: str) -> Any:
        fps = [baseline_fp(ep, path) for ep, path in distinct]
        # A baseline marker is kept where the file has no usable chapter evidence (the matcher's own
        # answer), but an episode with a confirmed intro chapter must hold its marker inside it, and
        # a marker on an episode with a malformed chapter list makes the season abstain.
        return finish(intro_match.match_season(fps, cfg), mode, verdict, require_chapter=False)

    guided_ids = [ep for ep, _ in distinct if plans[ep].guided]
    if not guided_ids:
        return baseline_result("baseline", "no_guided_episode")

    fps = []
    for ep_id, path in distinct:
        plan = plans[ep_id]
        if plan.guided:
            assert plan.span_s is not None
            fps.append(
                fingerprint_window(
                    path,
                    offset_s=plan.offset_s,
                    span_s=plan.span_s,
                    episode_id=ep_id,
                    match_config=cfg,
                    ffmpeg_bin=ffmpeg_bin,
                    timeout_s=ccfg.fingerprint_timeout_s,
                )
            )
        else:
            fps.append(baseline_fp(ep_id, path))
    guided = intro_match.match_season(fps, cfg)
    if guided.status != "matched":
        return baseline_result("fallback_baseline", f"guided_{guided.reason}")
    if any(ep not in guided.markers for ep in guided_ids):
        return baseline_result("fallback_baseline", "guided_episode_unmarked")

    markers = {ep: _shift_marker(m, plans[ep].offset_s) for ep, m in guided.markers.items()}
    # Every marker in a guided answer, guided or not, must sit wholly inside a confirmed intro chapter.
    return finish(
        dataclasses.replace(guided, markers=markers), "guided", "audio_agrees_with_chapter", require_chapter=True
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = intro_match._build_arg_parser()  # same flags as the matcher, plus the opt-in
    parser.description = (
        "Offline Skip Intro matcher with an opt-in chapter-guided window for openings past the "
        "baseline window. Without --chapter-guided the output equals scripts/intro_match.py."
    )
    parser.add_argument(
        "--chapter-guided",
        action="store_true",
        help="Opt in: for an episode whose single intro chapter ends past --window, listen around it instead.",
    )
    parser.add_argument("--ffprobe", default="ffprobe", help="Path to ffprobe (default: ffprobe).")
    args = parser.parse_args(argv)
    try:
        cfg = intro_match.MatchConfig(
            window_s=args.window,
            min_episodes=args.min_episodes,
            min_duration_s=args.min_duration,
            max_duration_s=args.max_duration,
            short_theme_min_duration_s=args.short_min_duration,
            boundary_trim_s=args.trim,
        )
        if args.chapter_guided:
            result = analyze_with_chapters(args.episodes, cfg, ffmpeg_bin=args.ffmpeg, ffprobe_bin=args.ffprobe)
        else:
            result = intro_match.analyze_episodes(args.episodes, cfg, ffmpeg_bin=args.ffmpeg)
    except (ValueError, intro_match.FingerprintError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.as_json:
        print(json.dumps(result.to_dict(), indent=2, sort_keys=True))
    else:
        print(intro_match._format_human(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
