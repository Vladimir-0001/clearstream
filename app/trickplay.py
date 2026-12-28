"""Scrub thumbnails ("trickplay"): a frame every 10 s of each film, as sprite sheets plus a JSON index.

Players show the frame under the finger or pointer while scrubbing. Each file is rendered once, at low priority
and only while nobody is watching (``health.busy``): files someone opened go first, then a slow sweep of the
library, newest first. Output lives under ``CACHE_DIR/trickplay`` within a size budget (default 1 GB) with
least-recently-used eviction. Roku's BIF container is built on request from the sheets. Design, formats and
measurements: docs/TRICKPLAY.md.

Rendering decodes only keyframes (``-skip_frame nokey``), on the GPU when NVDEC works (app/gpu.py), else on the
CPU. Each output frame is the last keyframe at or before its grid time, so a frame can be up to one keyframe
interval (typically 2-5 s) early. Work is done in five-minute chunks so a viewer who starts watching stops the
render at once, and the next idle period resumes where it stopped.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import math
import os
import shutil
import struct
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app import gpu, health, transcode

log = logging.getLogger(__name__)

VERSION = 1  # bump to re-render everything after a format change
INTERVAL = 10  # seconds between frames
WIDTH, HEIGHT = 320, 180  # one tile; Roku's HD BIF size. Other aspect ratios are letterboxed into it
COLUMNS, ROWS = 5, 5  # 1600x900 sheets: 250 s of film, ~6 MB decoded, safe on TV browsers' image memory
PER_SHEET = COLUMNS * ROWS
QUALITY = 6  # mjpeg -q:v (2 best .. 31 worst): ~7 KB per tile of real film
CHUNK_FRAMES = 30  # frames per ffmpeg run (5 minutes of film)
CHUNK_TIMEOUT = 600.0
TOUCH_EVERY = 3600.0  # last-use stamps for LRU eviction are refreshed at most hourly
EST_TILE_BYTES = 9000  # budget check before a sweep render (sheets only; BIF is built on request)
STARTUP_DELAY = 180.0
SWEEP_INTERVAL = 3600.0
BUSY_WAIT = 60.0
BUSY_CHECK = 2.0  # how often a running render checks whether someone started watching
PAUSE_SECONDS = 5.0
RETRY_FAILED = 6 * 3600.0
FAILED_MARK_DAYS = 7  # a file that could not be rendered is retried after this long (or when it changes)
WORK_STALE_DAYS = 7
WANTED_MAX = 200
BIF_MAGIC = b"\x89BIF\r\n\x1a\n"
BIF_BATCH = 8  # sprite sheets untiled per ffmpeg call (cuts 36 sequential spawns on a 2.5 h film to ~5)
_bif_locks: dict[str, threading.Lock] = {}
_bif_locks_guard = threading.Lock()


def _bif_lock(directory: Path) -> threading.Lock:
    key = str(directory)
    with _bif_locks_guard:
        lock = _bif_locks.get(key)
        if lock is None:
            if len(_bif_locks) > 128:
                for old in [k for k, held in list(_bif_locks.items()) if not held.locked()]:
                    del _bif_locks[old]
            lock = _bif_locks[key] = threading.Lock()
        return lock


class Unavailable(RuntimeError):
    """No thumbnails can be made for this file (no video track, unreadable, ffmpeg missing)."""


class Deferred(RuntimeError):
    """Someone started watching: the render stopped and resumes later."""


# ----- layout on disk


def root(settings: Any) -> Path:
    return Path(settings.trickplay_dir)


def cache_key(row: Any) -> str:
    """Changes whenever the file does (size or mtime), so URLs carrying it can be cached forever."""
    raw = f"{row['root_index']}:{row['rel_path']}:{row['size']}:{float(row['mtime'])!r}:v{VERSION}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def tile_box(width: int | None, height: int | None) -> tuple[int, int]:
    """The scaled picture size inside a WIDTH x HEIGHT tile (even numbers, aspect kept)."""
    if not width or not height:
        return WIDTH, HEIGHT
    scale = min(WIDTH / width, HEIGHT / height)
    return max(2, int(width * scale) // 2 * 2), max(2, int(height * scale) // 2 * 2)


def frame_position(index: int) -> tuple[int, int, int]:
    """(sheet, x, y) of frame ``index`` in the sheets."""
    sheet, cell = divmod(index, PER_SHEET)
    return sheet, (cell % COLUMNS) * WIDTH, (cell // COLUMNS) * HEIGHT


def manifest(directory: Path) -> dict[str, Any] | None:
    try:
        data = json.loads((directory / "index.json").read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("version") == VERSION else None


def touch(directory: Path) -> None:
    """Record a use for LRU eviction (at most hourly, to spare the disk)."""
    index = directory / "index.json"
    with contextlib.suppress(OSError):
        if time.time() - index.stat().st_mtime > TOUCH_EVERY:
            os.utime(index)


def _dir_bytes(path: Path) -> int:
    total = 0
    for item in path.rglob("*"):
        with contextlib.suppress(OSError):
            if item.is_file():
                total += item.stat().st_size
    return total


def usage(base: Path) -> int:
    return _dir_bytes(base) if base.is_dir() else 0


def evict(base: Path, budget: int, *, keep: frozenset[str] | set[str] = frozenset(), need: int = 0) -> int:
    """Delete least-recently-used renders until ``need`` more bytes fit in ``budget``. Returns bytes freed."""
    if not base.is_dir():
        return 0
    entries = []
    for item in base.iterdir():
        if item.is_dir() and not item.name.endswith(".work") and item.name not in keep:
            with contextlib.suppress(OSError):
                entries.append(((item / "index.json").stat().st_mtime, item, _dir_bytes(item)))
    used = usage(base)
    freed = 0
    for _, item, size in sorted(entries, key=lambda e: e[0]):
        if used - freed + need <= budget:
            break
        shutil.rmtree(item, ignore_errors=True)
        freed += size
        log.info("trickplay evicted", extra={"key": item.name, "bytes": size})
    return freed


def clean_stale(base: Path) -> None:
    """Remove abandoned partial renders (the file changed or vanished) and expired failure marks."""
    cutoff = time.time() - WORK_STALE_DAYS * 86400
    if not base.is_dir():
        return
    for item in base.iterdir():
        with contextlib.suppress(OSError):
            if item.name.endswith(".work") and item.stat().st_mtime < cutoff:
                shutil.rmtree(item, ignore_errors=True)
    failed = base / "failed"
    if failed.is_dir():
        for mark in failed.iterdir():
            with contextlib.suppress(OSError):
                if mark.stat().st_mtime < time.time() - FAILED_MARK_DAYS * 86400:
                    mark.unlink()


def failed_reason(base: Path, key: str) -> str | None:
    mark = base / "failed" / key
    try:
        if mark.stat().st_mtime < time.time() - FAILED_MARK_DAYS * 86400:
            return None
        return mark.read_text()[:200] or "failed"
    except OSError:
        return None


def mark_failed(base: Path, key: str, reason: str) -> None:
    with contextlib.suppress(OSError):
        (base / "failed").mkdir(parents=True, exist_ok=True)
        (base / "failed" / key).write_text(reason[:200])


# ----- rendering


def _low_priority() -> list[str]:
    prefix: list[str] = []
    if nice := shutil.which("nice"):
        prefix += [nice, "-n", "19"]
    if ionice := shutil.which("ionice"):
        prefix += [ionice, "-c", "3"]  # idle class: the library disk serves viewers first
    return prefix


def chunk_args(path: Path, start: float, count: int, first: int, out: Path, info: dict[str, Any], *,
               cuda: bool) -> list[str]:
    """One ffmpeg run: ``count`` frames from ``start`` seconds, named ``first``.. in ``out``."""
    video = info.get("video") or {}
    w, h = tile_box(video.get("width"), video.get("height"))
    # round=up: grid time T gets the last keyframe at or before T (never a frame from the future).
    pick = f"fps=fps=1/{INTERVAL}:start_time=0:round=up"
    pad = f"pad={WIDTH}:{HEIGHT}:-1:-1:black"
    if cuda:
        download = "p010le" if "10" in str(video.get("pix_fmt") or "") else "nv12"
        chain = f"{pick},scale_cuda={w}:{h},hwdownload,format={download},{pad}"
        head = gpu.cuda_input()
    else:
        chain = f"{pick},scale={w}:{h}:flags=bilinear,{pad}"
        head = []
    return [
        shutil.which("ffmpeg") or "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
        "-threads", "2", *head, "-skip_frame", "nokey", "-ss", f"{start:.3f}", *transcode.input_protocols(path),
        "-i", str(path),
        "-map", "0:v:0", "-an", "-sn", "-dn", "-vf", chain, "-frames:v", str(count),
        "-q:v", str(QUALITY), "-f", "image2", "-start_number", str(first), str(out / "%06d.jpg"),
    ]


def sheet_args(frames: Path, first: int, out: Path) -> list[str]:
    return [
        shutil.which("ffmpeg") or "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
        "-framerate", "1", "-start_number", str(first), "-protocol_whitelist", "file", "-i", str(frames / "%06d.jpg"),
        "-frames:v", "1", "-vf", f"tile={COLUMNS}x{ROWS}", "-q:v", str(QUALITY), str(out),
    ]


def pack_bif(frames: list[bytes], interval: int = INTERVAL) -> bytes:
    """Roku BIF: magic, version 0, image count, timestamp multiplier (ms), zero padding to 64 bytes, an index of
    (timestamp, offset) pairs ended by (0xFFFFFFFF, end offset), then the JPEGs back to back."""
    header = BIF_MAGIC + struct.pack("<III", 0, len(frames), interval * 1000) + b"\0" * 44
    offset = len(header) + 8 * (len(frames) + 1)
    index = bytearray()
    for i, frame in enumerate(frames):
        index += struct.pack("<II", i, offset)
        offset += len(frame)
    index += struct.pack("<II", 0xFFFFFFFF, offset)
    return header + bytes(index) + b"".join(frames)


def read_bif(data: bytes) -> tuple[int, list[tuple[int, bytes]]]:
    """(multiplier ms, [(timestamp, jpeg)]) from a BIF file (tests and tools)."""
    if data[:8] != BIF_MAGIC:
        raise ValueError("not a BIF file")
    _version, count, multiplier = struct.unpack_from("<III", data, 8)
    entries = [struct.unpack_from("<II", data, 64 + 8 * i) for i in range(count + 1)]
    return multiplier or 1000, [(entries[i][0], data[entries[i][1]:entries[i + 1][1]]) for i in range(count)]


def split_jpegs(blob: bytes) -> list[bytes]:
    """Separate concatenated JPEGs (ffmpeg's image2pipe output) at their end-of-image markers."""
    frames, start = [], 0
    while start < len(blob):
        end = blob.find(b"\xff\xd9", start)
        if end < 0:
            break
        frames.append(blob[start:end + 2])
        start = end + 2
        while start < len(blob) and blob[start:start + 2] != b"\xff\xd8":
            start += 1
    return frames


def build_bif(directory: Path, *, busy: Callable[[], str | None] | None = None) -> Path:
    """Cut the sheets back into frames and pack them as ``hd.bif`` (once; blocking, deduplicated per folder).

    Processes sheets in batches of ``BIF_BATCH`` per ffmpeg invocation and checks ``busy()`` between batches
    so live playback is never contended with by a multi-dozen ffmpeg storm."""
    target = directory / "hd.bif"
    if target.is_file():
        return target
    with _bif_lock(directory):
        if target.is_file():
            return target
        data = manifest(directory)
        if data is None:
            raise Unavailable("No thumbnails for this file yet")
        sheets = int(data["sheets"])
        count = int(data["count"])
        frames: list[bytes] = []
        exe = shutil.which("ffmpeg") or "ffmpeg"
        for start in range(0, sheets, BIF_BATCH):
            if busy is not None and (reason := busy()):
                raise Deferred(reason)
            batch = min(BIF_BATCH, sheets - start)
            result = subprocess.run(  # noqa: S603 - fixed arguments, our own files
                [*_low_priority(), exe, "-hide_banner", "-nostdin", "-loglevel", "error",
                 "-framerate", "1", "-start_number", str(start), "-protocol_whitelist", "file",
                 "-i", str(directory / "%d.jpg"), "-vf", f"untile={COLUMNS}x{ROWS}",
                 "-frames:v", str(batch * PER_SHEET), "-q:v", str(QUALITY),
                 "-f", "image2pipe", "-c:v", "mjpeg", "-"],
                capture_output=True, timeout=120, check=False)
            if result.returncode != 0:
                raise Unavailable("Could not build the BIF file")
            frames += split_jpegs(result.stdout)
        frames = frames[:count]
        fd, temporary = tempfile.mkstemp(prefix="hd-", suffix=".part", dir=directory)
        temp_path = Path(temporary)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(pack_bif(frames, int(data["interval"])))
            temp_path.replace(target)
        except BaseException:
            temp_path.unlink(missing_ok=True)
            raise
        return target


class Renderer:
    """Renders one file into ``base/<key>`` through a resumable ``base/<key>.work`` folder."""

    def __init__(self, base: Path, key: str, path: Path, info: dict[str, Any], *, cuda: bool,
                 busy: Any = None) -> None:
        self.base, self.key, self.path, self.info = base, key, path, info
        self.cuda = cuda
        self.busy = busy  # callable -> reason or None, polled while ffmpeg runs
        self.duration = float(info.get("duration") or 0)
        self.count = max(1, math.ceil(self.duration / INTERVAL))
        self.work = base / f"{key}.work"
        self.frames = self.work / "frames"
        self.process: asyncio.subprocess.Process | None = None
        self.encoder = "cuda" if cuda else "cpu"

    @property
    def chunks(self) -> int:
        return math.ceil(self.count / CHUNK_FRAMES)

    def progress(self) -> float:
        done = sum(1 for c in range(self.chunks) if (self.work / f"chunk-{c}.done").exists())
        return done / self.chunks

    async def _run(self, args: list[str]) -> tuple[int, str]:
        proc = await asyncio.create_subprocess_exec(
            *_low_priority(), *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        self.process = proc
        err = proc.stderr
        started = time.monotonic()

        async def drain() -> bytes:
            assert err is not None
            tail = b""
            while chunk := await err.read(65536):
                tail = (tail + chunk)[-8192:]
            return tail

        drain_task = asyncio.create_task(drain())
        wait_task = asyncio.create_task(proc.wait())
        play_task: asyncio.Task[bool] | None = None
        try:
            with health.watch_play() as play_ev:
                while not wait_task.done():
                    if self.busy is not None and (play_task is None or play_task.done()):
                        play_task = asyncio.create_task(play_ev.wait())
                    watching: set[asyncio.Task[Any]] = {wait_task}
                    if play_task is not None:
                        watching.add(play_task)
                    done, _pending = await asyncio.wait(watching, timeout=BUSY_CHECK,
                                                        return_when=asyncio.FIRST_COMPLETED)
                    if wait_task in done:
                        break
                    if play_task is not None and play_task in done:
                        play_task = None
                        play_ev.clear()  # clear before busy() so a wakeup during busy() is never lost
                        if self.busy is not None and (reason := await asyncio.to_thread(self.busy)):
                            raise Deferred(reason) from None
                        continue
                    if time.monotonic() - started > CHUNK_TIMEOUT:
                        raise Unavailable("Rendering thumbnails took too long") from None
                    if self.busy is not None and (reason := await asyncio.to_thread(self.busy)):
                        raise Deferred(reason) from None
            stderr = (await drain_task).decode(errors="replace")
            return int(proc.returncode or 0), stderr[-2000:]
        finally:
            try:
                if proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await wait_task
            finally:
                if play_task is not None and not play_task.done():
                    play_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await play_task
                if not wait_task.done():
                    wait_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await wait_task
                if not drain_task.done():
                    drain_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await drain_task
                self.process = None

    def _clear_chunk_frames(self, first: int, count: int) -> None:
        for i in range(first, first + count):
            (self.frames / f"{i:06d}.jpg").unlink(missing_ok=True)

    def _made_frames(self, first: int, count: int) -> list[int]:
        return [i for i in range(first, first + count) if (self.frames / f"{i:06d}.jpg").is_file()]

    def _finish_chunk(self, c: int, first: int, count: int, made: list[int], code: int, stderr: str) -> None:
        if not made:
            if first and (self.frames / f"{first - 1:06d}.jpg").is_file():
                made = [first - 1]  # the very end of a file often has no keyframe: repeat the last frame
            else:
                raise Unavailable(f"ffmpeg made no frames (exit {code}): {stderr.strip()[-200:]}")
        # Missing frames (no keyframe before the end) repeat the previous one, so index = time / INTERVAL.
        last = self.frames / f"{made[0]:06d}.jpg"
        for i in range(first, first + count):
            current = self.frames / f"{i:06d}.jpg"
            if current.is_file():
                last = current
            else:
                shutil.copyfile(last, current)
        (self.work / f"chunk-{c}.done").write_text("")

    async def _chunk(self, c: int) -> None:
        first = c * CHUNK_FRAMES
        count = min(CHUNK_FRAMES, self.count - first)
        await asyncio.to_thread(self._clear_chunk_frames, first, count)
        while True:
            args = chunk_args(self.path, first * INTERVAL, count, first, self.frames, self.info, cuda=self.cuda)
            code, stderr = await self._run(args)
            made = await asyncio.to_thread(self._made_frames, first, count)
            if made or not self.cuda:
                break
            # NVDEC refused this file (or the driver failed): the CPU renders the rest of it.
            log.info("trickplay gpu decode failed; using the cpu", extra={"error": stderr[-300:]})
            self.cuda, self.encoder = False, "cpu"
        await asyncio.to_thread(self._finish_chunk, c, first, count, made, code, stderr)

    def _prepare_out(self, out: Path) -> None:
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir()

    def _finalize(self, out: Path, sheets: int) -> Path:
        (out / "index.json").write_text(json.dumps({
            "version": VERSION, "interval": INTERVAL, "width": WIDTH, "height": HEIGHT, "columns": COLUMNS,
            "rows": ROWS, "count": self.count, "sheets": sheets, "duration": self.duration,
            "encoder": self.encoder, "created_at": time.time(),
        }))
        final = self.base / self.key
        shutil.rmtree(final, ignore_errors=True)
        out.replace(final)
        shutil.rmtree(self.work, ignore_errors=True)
        return final

    async def render(self) -> Path:
        await asyncio.to_thread(self.frames.mkdir, parents=True, exist_ok=True)
        for c in range(self.chunks):
            if not await asyncio.to_thread((self.work / f"chunk-{c}.done").exists):
                await self._chunk(c)
        out = self.work / "out"
        await asyncio.to_thread(self._prepare_out, out)
        sheets = math.ceil(self.count / PER_SHEET)
        for s in range(sheets):
            code, stderr = await self._run(sheet_args(self.frames, s * PER_SHEET, out / f"{s}.jpg"))
            if code != 0 or not await asyncio.to_thread((out / f"{s}.jpg").is_file):
                raise Unavailable(f"Could not assemble thumbnail sheets: {stderr.strip()[-200:]}")
        return await asyncio.to_thread(self._finalize, out, sheets)


# ----- the service


class TrickplayService:
    def __init__(self, state: Any) -> None:
        self.state = state
        self.settings = state.settings
        self.base = root(state.settings)
        self.wanted: OrderedDict[int, float] = OrderedDict()  # media ids someone opened, newest last
        self._retry: dict[int, float] = {}
        self._poke = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = asyncio.Lock()
        self.current: tuple[int, Renderer] | None = None
        self.waiting: str | None = None  # why the queue is paused (someone is watching, ...)

    def want(self, media_id: int) -> None:
        """Someone opened this file: render it before the sweep reaches it. Safe from any thread."""
        self.wanted.pop(media_id, None)
        self.wanted[media_id] = time.time()
        while len(self.wanted) > WANTED_MAX:
            self.wanted.popitem(last=False)
        self._retry.pop(media_id, None)
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._poke.set)

    def status(self, media_id: int) -> dict[str, Any]:
        if self.current and self.current[0] == media_id:
            return {"status": "rendering", "progress": round(self.current[1].progress(), 3)}
        if self.waiting:
            return {"status": "waiting", "reason": self.waiting}
        return {"status": "queued"}

    def budget(self) -> int:
        return int(self.settings.trickplay_budget_mb) * 1024**2

    def _row(self, media_id: int) -> Any:
        with self.state.db.connect() as conn:
            return conn.execute("SELECT * FROM media WHERE id = ?", (media_id,)).fetchone()

    def _sweep_candidates(self, limit: int) -> list[Any]:
        with self.state.db.connect() as conn:
            return list(conn.execute("SELECT * FROM media WHERE kind = 'video' ORDER BY mtime DESC LIMIT ?",
                                     (limit,)).fetchall())

    def _done(self, row: Any) -> bool:
        key = cache_key(row)
        return bool((self.base / key / "index.json").is_file() or failed_reason(self.base, key) is not None)

    def _disk_ok(self) -> bool:
        try:
            self.base.mkdir(parents=True, exist_ok=True)
            return bool(shutil.disk_usage(self.base).free >= self.settings.min_free_bytes)
        except OSError:
            return False

    def _next(self) -> tuple[Any, bool] | None:
        """(row, opened) of the next file to render, or None."""
        now = time.monotonic()
        self._retry = {k: v for k, v in self._retry.items() if v > now}
        for media_id in reversed(list(self.wanted)):
            row = self._row(media_id)
            if row is None or row["kind"] != "video" or self._done(row):
                self.wanted.pop(media_id, None)
                continue
            if media_id not in self._retry:
                return row, True
        if not self.settings.trickplay_sweep:
            return None
        for row in self._sweep_candidates(len(self._retry) + 500):
            if int(row["id"]) not in self._retry and not self._done(row):
                return row, False
        return None

    async def _settled(self, row: Any) -> bool:
        """False while the file may still be downloading."""
        from app.watch import finished_files, unfinished_local

        if time.time() - float(row["mtime"]) < health.SETTLE_SECONDS:
            return False
        if int(row["root_index"]) != 0:
            return True
        try:
            torrents = list(await self.state.qbit.torrents())
        except Exception:  # noqa: BLE001 - unknown download state: leave the downloads folder alone
            return False
        # A file complete in a pack that fetches another is a library file (round 5); asked only when it lies
        # inside an unfinished download.
        finished = await finished_files(self.state, torrents, {str(row["rel_path"])})
        return not unfinished_local(row, torrents, self.settings.qbit_save_path, finished)

    async def render(self, row: Any, *, opened: bool) -> Path | None:
        """Render one file now (waits for the lock). None when it was deferred or is not wanted (budget)."""
        from fastapi import HTTPException

        from app.routers.media import _resolve

        media_id = int(row["id"])
        key = cache_key(row)
        try:
            path, _ = await asyncio.to_thread(_resolve, self.state, media_id)
        except HTTPException as exc:
            raise Unavailable(str(exc.detail)) from exc
        info = await transcode.probe(path, str(row["mime"]), stamp=(int(row["size"]), float(row["mtime"])),
                                     db=self.state.db)
        if not info.get("video") or float(info.get("duration") or 0) <= 0:
            raise Unavailable("No video track with a known length")
        estimate = math.ceil(float(info["duration"]) / INTERVAL) * EST_TILE_BYTES
        used = await asyncio.to_thread(usage, self.base)
        if used + estimate > self.budget():
            if not opened:
                return None  # the sweep only fills free space; it never evicts what people used
            await asyncio.to_thread(evict, self.base, self.budget(), keep={key}, need=estimate)
        found = await gpu.ready()
        # NVDEC only: thumbnails take no GPU slot (a playing film keeps it) and never ask an Intel host for CUDA.
        cuda = found.vendor == gpu.NVIDIA and gpu.can_decode(found, info.get("video"))
        renderer = Renderer(self.base, key, path, info, cuda=cuda, busy=lambda: health.busy(self.state))
        self.current = (media_id, renderer)
        started = time.monotonic()
        try:
            final = await renderer.render()
        finally:
            self.current = None
        size = await asyncio.to_thread(_dir_bytes, final)
        log.info("trickplay rendered", extra={"media_id": media_id, "frames": renderer.count, "bytes": size,
                                              "encoder": renderer.encoder,
                                              "seconds": round(time.monotonic() - started, 1)})
        await asyncio.to_thread(evict, self.base, self.budget(), keep={key})
        return final

    async def run_once(self) -> int:
        rendered = 0
        while (job := await asyncio.to_thread(self._next)) is not None:
            row, opened = job
            media_id = int(row["id"])
            if not await self._settled(row):
                self._retry[media_id] = time.monotonic() + health.RETRY_DOWNLOADING
                continue
            if not await asyncio.to_thread(self._disk_ok):
                self.waiting = "the disk is nearly full"
                log.warning("trickplay paused: disk nearly full")
                return rendered
            while (reason := await asyncio.to_thread(health.busy, self.state)) is not None:
                self.waiting = reason
                await self._wait(BUSY_WAIT)
            self.waiting = None
            async with self._lock:
                try:
                    if await self.render(row, opened=opened) is None:
                        return rendered  # budget full: the sweep stops until something is evicted or opened
                    rendered += 1
                    self.wanted.pop(media_id, None)
                except Deferred as exc:
                    self.waiting = str(exc)
                    log.info("trickplay paused", extra={"media_id": media_id, "reason": str(exc)})
                except (Unavailable, transcode.TranscodeUnavailable, OSError) as exc:
                    log.info("trickplay unavailable", extra={"media_id": media_id, "reason": str(exc)})
                    self._retry[media_id] = time.monotonic() + RETRY_FAILED
                    self.wanted.pop(media_id, None)
                    if not isinstance(exc, OSError):
                        await asyncio.to_thread(mark_failed, self.base, cache_key(row), str(exc))
            await asyncio.sleep(PAUSE_SECONDS)
        return rendered

    async def _wait(self, seconds: float) -> None:
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._poke.wait(), seconds)
        self._poke.clear()

    async def run_forever(self) -> None:
        self._loop = asyncio.get_running_loop()
        await asyncio.to_thread(clean_stale, self.base)
        await self._wait(STARTUP_DELAY)
        while True:
            self._poke.clear()
            try:
                count = await self.run_once()
                if count:
                    log.info("trickplay pass", extra={"rendered": count})
            except Exception:  # keep the background loop alive
                log.exception("trickplay pass failed")
            await self._wait(SWEEP_INTERVAL)


def service(state: Any) -> TrickplayService:
    """The app's trickplay service (one per AppState)."""
    svc = getattr(state, "_trickplay", None)
    if svc is None:
        svc = TrickplayService(state)
        state._trickplay = svc
    return svc
