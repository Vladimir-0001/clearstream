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
import tempfile
from pathlib import Path

from app import jobs, transcode

MAX_CACHE_BYTES = 64 * 1024 * 1024
RENDER_TIMEOUT = 20
_render_slots = asyncio.Semaphore(1)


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


async def render(path: Path, mime: str, directory: Path, *, clip: bool = False) -> Path:
    if not transcode.available():
        raise PreviewUnavailable("Video previews require ffmpeg on the server")
    stat = await asyncio.to_thread(path.stat)
    key = hashlib.sha256(f"{path}:{stat.st_size}:{stat.st_mtime_ns}:v1".encode()).hexdigest()
    destination = directory / f"preview-{key}.{'mp4' if clip else 'jpg'}"
    # Published previews need no encoder slot; an unrelated cache miss may be rendering.
    if await asyncio.to_thread(destination.is_file):
        return destination
    # One encoder at a time, with a second cache check to coalesce concurrent requests.
    async with _render_slots:
        if await asyncio.to_thread(destination.is_file):
            return destination
        try:
            info = await transcode.probe(path, mime)
        except transcode.TranscodeUnavailable as exc:
            raise PreviewUnavailable("This video is not ready for a preview yet") from exc
        if not info.get("video"):
            raise PreviewUnavailable("This file has no readable video track")
        duration = float(info.get("duration") or 0)
        start = min(30.0, duration * 0.1)
        output = await asyncio.to_thread(_temporary, directory, destination.suffix)
        args = [
            *jobs.low_priority(), shutil.which("ffmpeg") or "ffmpeg",
            "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
            "-threads", "1", "-ss", f"{start:.3f}", "-protocol_whitelist", "file", "-i", str(path),
            "-map", "0:v:0", "-an", "-sn", "-dn", "-filter_threads", "1",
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
            if await asyncio.wait_for(process.wait(), RENDER_TIMEOUT) != 0:
                raise PreviewUnavailable("This video is not ready for a preview yet")
            if not await asyncio.to_thread(_publish, output, destination):
                raise PreviewUnavailable("This video is not ready for a preview yet")
        except (asyncio.TimeoutError, OSError) as exc:
            raise PreviewUnavailable("The video preview could not be prepared") from exc
        finally:
            if process is not None and process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
            await asyncio.to_thread(output.unlink, missing_ok=True)
        return destination
