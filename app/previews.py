"""Small, cached local-video thumbnails and silent six-second previews.

Every file step (the media file's ``stat`` on the NTFS library drive, the cache check, the temporary file,
the rename and the prune) runs in a worker thread: on the NAS one of them could hold the event loop, and
with it every request, for seconds (round-2 audit #2). ffmpeg runs at low CPU priority."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from app import jobs, transcode

MAX_CACHE_BYTES = 64 * 1024 * 1024
RENDER_TIMEOUT = 20
_render_slots = asyncio.Semaphore(1)  # pictures: one at a time, each about a second (below)
_clip_slots = asyncio.Semaphore(1)  # six-second clips decode every frame; they never hold a picture up (#306)
# #306: a 4K HEVC frame at an exact time took 3.6-14.7 s on one thread (decoding from the keyframe before it), so a
# title page's eight episode pictures took 5-14 s each. Pictures and their brightness checks now decode keyframes only:
# the first keyframe at or after the point, about 0.5 s on the same file. Both use the same frame, so the picture is
# the one that was measured. A file whose keyframes can't be found this way falls back to the exact frame.
KEYFRAMES = ("-skip_frame", "nokey")
# Day 38 (docs/ARTWORK.md "Day 38: no black resume pictures"): the picture was the frame at min(30 s, 10 %), and that is
# black in many films (a studio card's fade, a black opening: Ferris Bueller's Day Off is black from 12 s to 40 s).
# 68 of production's 256 cached pictures were near black. Now a few points are measured first (a 16x9 grey frame each,
# the same measure as app/artsource.py luma) and the first one brighter than DARK_FRAME is used, else the brightest.
DARK_FRAME = 28.0  # mean luma (0-255) under which a frame reads as black on a phone
PICK_POINTS = (0.15, 0.25, 0.4, 0.55)  # of the running time, after the old point
PICK_BUDGET = 10.0  # seconds of measuring at most; a slow disk keeps the best point found so far
PROBE_TIMEOUT = 6
CACHE_VERSION = "v2"  # v1: the fixed point (old files are left alone; the cache's own size prune ages them out)


class PreviewUnavailable(RuntimeError):
    """A preview cannot currently be rendered from this file."""


def _prune(directory: Path, keep: Path) -> None:
    files = sorted(directory.glob("preview-*.*"), key=lambda p: p.stat().st_mtime, reverse=True)
    total = 0
    for path in files:
        total += path.stat().st_size
        if total > MAX_CACHE_BYTES and path != keep:
            path.unlink(missing_ok=True)


def _temporary(directory: Path, suffix: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(suffix=suffix, prefix="render-", dir=directory)
    os.close(fd)
    return Path(temporary)


def _publish(output: Path, destination: Path) -> bool:
    """Move a finished render into place and prune the cache (a worker thread). False: ffmpeg wrote nothing."""
    if output.stat().st_size == 0:
        return False
    output.replace(destination)
    _prune(destination.parent, destination)
    return True


def _frame_luma(path: Path, at: float) -> float | None:
    """Mean brightness (0-255) of the frame at ``at`` seconds (a worker thread), or None if ffmpeg can't say."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    try:
        out = subprocess.run(  # noqa: S603 - fixed arguments; the path is a resolved library file
            [*jobs.low_priority(), ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-threads", "1",
             *KEYFRAMES, "-ss", f"{at:.3f}", "-protocol_whitelist", "file", "-i", str(path), "-map", "0:v:0",
             "-frames:v", "1",
             "-vf", "scale=16:9,format=gray", "-f", "rawvideo", "pipe:1"],
            capture_output=True, timeout=PROBE_TIMEOUT, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return sum(out.stdout) / len(out.stdout) if out.returncode == 0 and out.stdout else None


async def pick_point(path: Path, duration: float,
                     measure: Callable[[Path, float], float | None] = _frame_luma) -> float:
    """Where the picture is taken: the old point (min(30 s, 10 %)) unless it is black, then the first later point
    that is not, else the brightest one measured. A file whose length is unknown keeps the old point."""
    start = min(30.0, duration * 0.1)
    if duration <= 0:
        return start
    points = [start, *(duration * f for f in PICK_POINTS)]
    best, best_luma = start, -1.0
    began = time.monotonic()
    for at in points:
        value = await asyncio.to_thread(measure, path, at)
        if value is not None and value >= DARK_FRAME:
            return at
        if value is not None and value > best_luma:
            best, best_luma = at, value
        if time.monotonic() - began > PICK_BUDGET:
            break
    return best


async def render(path: Path, mime: str, directory: Path, *, clip: bool = False) -> Path:
    if not transcode.available():
        raise PreviewUnavailable("Video previews require ffmpeg on the server")
    stat = await asyncio.to_thread(path.stat)
    key = hashlib.sha256(f"{path}:{stat.st_size}:{stat.st_mtime_ns}:{CACHE_VERSION}".encode()).hexdigest()
    destination = directory / f"preview-{key}.{'mp4' if clip else 'jpg'}"
    # Published previews need no encoder slot; an unrelated cache miss may be rendering.
    if await asyncio.to_thread(destination.is_file):
        return destination
    # One encoder of each kind at a time, with a second cache check to coalesce concurrent requests.
    async with _clip_slots if clip else _render_slots:
        if await asyncio.to_thread(destination.is_file):
            return destination
        try:
            info = await transcode.probe(path, mime)
        except transcode.TranscodeUnavailable as exc:
            raise PreviewUnavailable("This video is not ready for a preview yet") from exc
        if not info.get("video"):
            raise PreviewUnavailable("This file has no readable video track")
        duration = float(info.get("duration") or 0)
        start = await pick_point(path, duration)
        # A clip decodes every frame anyway; a picture tries keyframes first, then the exact frame.
        for keyframes in ((False,) if clip else (True, False)):
            if await _encode(path, start, destination, clip=clip, keyframes=keyframes, last=not keyframes):
                break
        return destination


async def _encode(path: Path, start: float, destination: Path, *, clip: bool, keyframes: bool, last: bool) -> bool:
    """One ffmpeg run into a temporary file, published on success. False: it failed and another try may follow
    (``last`` raises instead)."""
    output = await asyncio.to_thread(_temporary, destination.parent, destination.suffix)
    args = [
        *jobs.low_priority(), shutil.which("ffmpeg") or "ffmpeg",
        "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
        "-threads", "1", *(KEYFRAMES if keyframes else ()), "-ss", f"{start:.3f}", "-protocol_whitelist", "file",
        "-i", str(path), "-map", "0:v:0", "-an", "-sn", "-dn", "-filter_threads", "1",
    ]
    if clip:
        args += [
            "-t", "6", "-vf", "scale=480:-2,setsar=1,fps=15", "-c:v", "libx264",
            "-preset", "ultrafast", "-crf", "28", "-pix_fmt", "yuv420p", "-threads", "1",
            "-movflags", "+faststart",
        ]
    else:
        args += ["-frames:v", "1", "-vf", "scale=640:-2,setsar=1", "-q:v", "3", "-threads", "1"]
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            *args, str(output), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        if await asyncio.wait_for(process.wait(), RENDER_TIMEOUT) == 0 and await asyncio.to_thread(
                _publish, output, destination):
            return True
        if last:
            raise PreviewUnavailable("This video is not ready for a preview yet")
        return False
    except asyncio.TimeoutError as exc:
        if last:
            raise PreviewUnavailable("The video preview could not be prepared") from exc
        return False  # a keyframe try that runs out of time still gets the exact frame
    except OSError as exc:
        raise PreviewUnavailable("The video preview could not be prepared") from exc
    finally:
        if process is not None and process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
        await asyncio.to_thread(output.unlink, missing_ok=True)
