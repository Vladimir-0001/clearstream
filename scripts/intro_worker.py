"""Private single-job child. stdin is anonymous peer data, argv[1] a pinned read-only descriptor."""
from __future__ import annotations

import base64
import json
import os
import resource
import shutil
import struct
import sys
from typing import Any

import intro_chapters as chapters

matcher = chapters.intro_match
WINDOW = 600
MAX_RAW = 20_000  # 600 s yields < 4,850 uint32 frames
# Reading WINDOW seconds means reading that much of the whole file. Above 16 Mb/s on average (4K, Blu-ray remuxes)
# that is over 1.2 GB, more than a 15 s read can do without hammering the disk: such files abstain for good.
MAX_BITS_PER_S = 16_000_000


def read(fd: int, tool: str, args: list[str], limit: int) -> bytes:
    exe = shutil.which(tool)  # keep the image's PATH jail
    if not exe:
        raise RuntimeError
    # A proc fd reopens the same inode at offset zero, including after a pathname swap.
    common = ["-v", "error", "-protocol_whitelist", "file", "-format_whitelist",
              "matroska,webm,mov,mp4,m4a,3gp,3g2,mj2",
              "-threads", "1", "-i", "file:/proc/self/fd/0"]
    status, data = chapters._run_bounded([exe, *common, *args], stdin=fd, timeout_s=15, max_bytes=limit)
    if status != "ok":
        raise RuntimeError
    return data


def extract(fd: int) -> list[Any] | None:
    """[chapter_start, chapter_end, fingerprint]. The chapter is a named intro chapter or None: audio decides."""
    info = json.loads(read(fd, "ffprobe", ["-of", "json", "-show_chapters", "-select_streams", "a:0",
                                          "-show_entries", "format=duration,start_time:stream=start_time"], 1_000_000))
    # No uncertain conversion from audio time to player time: both clocks must start at zero.
    origins = [info.get("format", {}).get("start_time"), *(s.get("start_time") for s in info.get("streams", [])[:1])]
    if len(origins) < 2 or any(value is None or not abs(float(value)) <= 0.1 for value in origins):
        return None
    try:
        duration = float(info.get("format", {}).get("duration"))
    except (TypeError, ValueError):
        return None
    if not duration > 0 or os.fstat(fd).st_size * 8 / duration > MAX_BITS_PER_S:
        return None
    chapter, _ = chapters.select_intro_chapter(info)
    raw = read(fd, "ffmpeg", ["-nostdin", "-map", "0:a:0", "-t", str(WINDOW), "-vn", "-sn", "-dn",
                              "-filter_threads", "1", "-ac", "1", "-ar", "11025",
                              "-f", "chromaprint", "-fp_format", "raw", "-"], MAX_RAW)
    if not raw or len(raw) % 4:
        raise RuntimeError
    bounds = [chapter.start_s, chapter.end_s] if chapter else [None, None]
    return [*bounds, base64.b64encode(raw).decode("ascii")]


def match(entries: dict[str, list[Any]]) -> dict[str, list[float]]:
    if len(entries) < 3:
        return {}
    fps = []
    for key, (_, _, encoded) in entries.items():
        raw = base64.b64decode(encoded, validate=True)
        hashes = struct.unpack(f"={len(raw) // 4}I", raw)
        fps.append(matcher.EpisodeFingerprint(key, hashes, matcher.compute_active_mask(hashes), WINDOW))
    result = matcher.match_season(fps)
    markers = {}
    for key, marker in result.markers.items():
        start, end, _ = entries[key]
        # Audio decides. A named chapter can only veto: a shared cue in the middle of a broader chapter, or a
        # match that leaves it, means the two disagree, and then nobody in the season gets a button.
        if start is not None and (not chapters._marker_inside(marker, chapters.IntroChapter(start, end))
                                  or marker.start_s - start > 2.2 or end - marker.end_s > 2.2):
            return {}
        markers[key] = [round(marker.start_s, 3), round(marker.end_s, 3)]
    return markers if len(markers) >= 3 else {}


if __name__ == "__main__":
    os.nice(19)
    resource.setrlimit(resource.RLIMIT_AS, (1024**3, 1024**3))
    resource.setrlimit(resource.RLIMIT_CPU, (12, 12))
    peers = json.load(sys.stdin)
    entry = extract(int(sys.argv[1]))
    print(json.dumps([entry, match({**peers, "new": entry}) if entry else {}]))
