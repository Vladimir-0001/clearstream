"""The glow colours of a poster (day 34; docs/UI.md "Day 34: the card glow").

The card you are on lights a soft glow behind it in the poster's own edge colours. The browser can't read a poster's
pixels (cards load it straight from the catalog's image host, so a canvas would be tainted), and a read per card while
scrolling is exactly the work a phone shouldn't do. So the server reads each poster once, in the background, and every
title it sends carries ``tint``: four hex colours, ``"tl-tr-bl-br"`` (each ``rrggbb``), the poster's four corners, ready
to bloom as a soft gradient behind a dark page (already clamped to what looks right there: never white, never neon,
never black).

**Who asks.** ``Title.tint`` (a computed field) calls ``lookup`` as a title is serialized. A known poster answers
at once; an unknown one answers ``""`` (that card simply has no glow yet) and is queued. One worker (``Tints.run``)
downloads each queued poster through the artwork cache's own download (allowlisted hosts, size cap, redirect checks, its
concurrency slots), has ffmpeg shrink it to 8x12 pixels and keeps the answer in ``tints.json`` beside the art cache.
A poster is a poster for every member, and a colour says nothing a member is not shown anyway (the picture itself), so
the table is household state, keyed by the poster's URL.
"""

from __future__ import annotations

import asyncio
import colorsys
import contextlib
import functools
import json
import logging
import math
import os
import shutil
import subprocess
import threading
import time
from collections import OrderedDict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from app import artwork, entertainment, jobs

log = logging.getLogger("clearstream.arttint")

FILE_NAME = "tints.json"
FILE_VERSION = 1
MISSING_PREFIX = "none:"  # poster URL confirmed 404/410 upstream: "none:<expiry_epoch>" (bounded TTL)
MISSING_TTL = 7 * 86400  # re-probe missing poster URLs after 7 days (matches LASTING_RETRY)


def _missing_until(value: str) -> float | None:
    """Expiry epoch for a TTL-bounded missing marker, or None if ``value`` is not a missing marker."""
    if not value.startswith(MISSING_PREFIX):
        return None
    try:
        until = float(value[len(MISSING_PREFIX):])
    except ValueError:
        return None
    return until if math.isfinite(until) else None
COLS, ROWS = 8, 12  # the poster, shrunk to this many pixels: its edge cells are its edge colours
MAX_KEPT = 8000  # urls kept (about 100 B each), the oldest made dropped first
MAX_QUEUED = 400  # urls waiting for the worker: the page being shown goes in front, the oldest drops when full
GAP = 0.1  # seconds between two posters: the glow is never worth a busy NAS (the worker is niced, one at a time)
RETRY = 600  # a poster that failed (network, 5xx) is tried again after this
LASTING_RETRY = 7 * 86400  # one that isn't an image, or is too large, is the same every time
UNREADABLE_RETRY = 1800  # ffmpeg gave nothing (a timeout on a busy NAS is the usual reason): tried again after this
BATCH_GAP = 0.5  # lookups closer together than this are one response's posters, kept in the order the page shows them
MAX_RETRY = 2000  # urls whose retry time is remembered; the oldest forgotten first
SAVE_EVERY = 25  # new colours between writes of the file
FFMPEG_TIMEOUT = 15


def _shrink(data: bytes, fmt: str) -> bytes | None:
    """The image as 8x12 raw RGB (288 bytes), by ffmpeg's area filter, which averages instead of picking."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    args = [*jobs.low_priority(), ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-threads", "1",
            "-max_pixels", str(artwork.MAX_PIXELS), "-protocol_whitelist", "pipe", "-f", fmt, "-i", "pipe:0",
            "-vf", f"scale={COLS}:{ROWS}:flags=area", "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
    try:
        done = subprocess.run(args, input=data, capture_output=True, timeout=FFMPEG_TIMEOUT, check=False)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 and len(done.stdout) == COLS * ROWS * 3 else None


def glow(rgb: tuple[float, float, float]) -> str:
    """An edge's average colour (0-255 each) as the colour that glows behind a dark page.

    Its hue is the poster's. How strong the hue is comes from how colourful the edge is (HSV saturation: a cream poster
    is nearly grey, a navy one is clearly blue) and how light the glow is from how light the edge is, inside a band that
    reads as light on the dark ground, not as a lamp: lightness 0.2-0.56, saturation at most 0.75. A dark but coloured
    edge (navy, plum, deep green) still blooms in its own colour; a dark *grey* one does not (a muddy halo), and a pale
    grey or white one blooms light, not grey."""
    r, g, b = (c / 255 for c in rgb)
    hue, sat, val = colorsys.rgb_to_hsv(r, g, b)
    # A grey or cream edge has a hue only by accident (JPEG noise): its colour grows from nothing at saturation 0.03.
    colour = min(1.0, max(0.0, (sat - 0.03) / 0.45)) * min(1.0, val / 0.12)  # and near-black has none to give
    lightness = (0.2 + 0.36 * val**0.5) * (0.62 + 0.38 * max(colour, val**2))
    saturation = 0.75 * colour * min(1.0, max(0.7, val / 0.2))
    out = colorsys.hls_to_rgb(hue, lightness, saturation)
    return "".join(f"{round(c * 255):02x}" for c in out)


NEUTRAL = (0x8C, 0x85, 0x7D)  # a faint warm white: the bloom of a poster with no colour of its own to give


@functools.lru_cache(maxsize=4096)
def calm(tint: str) -> str:
    """The tint as the card shows it: a corner too dark and too grey to light anything (a Casino or a Schindler's List
    glowed at 16% lightness, which on the dark page reads as no glow at all) becomes the faint warm white above, more of
    it the darker and the greyer it is; a coloured corner, however dark, keeps its own hue. Idempotent."""
    out = []
    for part in tint.split("-"):
        rgb = [int(part[i:i + 2], 16) for i in (0, 2, 4)]
        _h, light, sat = colorsys.rgb_to_hls(*(c / 255 for c in rgb))
        w = min(1.0, max(0.0, (0.36 - light) / 0.14)) * min(1.0, max(0.0, 1 - (sat - 0.08) / 0.14))  # dark, and grey
        out.append("".join(f"{round(c + (n - c) * w):02x}" for c, n in zip(rgb, NEUTRAL, strict=True)))
    return "-".join(out)


def tint_from_pixels(pixels: bytes) -> str | None:
    """``"tl-tr-bl-br"`` from 8x12 RGB: the edge cells of each quarter of the poster (a poster's top is its sky or its
    hero, its bottom its title block, its sides often a different light, and they rarely agree)."""
    if len(pixels) != COLS * ROWS * 3:
        return None
    quarters: list[list[int]] = [[0, 0, 0, 0] for _ in range(4)]  # r, g, b, cells
    for y in range(ROWS):
        for x in range(COLS):
            if x not in (0, COLS - 1) and y not in (0, ROWS - 1):
                continue
            at = (y * COLS + x) * 3
            quarter = quarters[(2 if y >= ROWS // 2 else 0) + (1 if x >= COLS // 2 else 0)]
            for i in range(3):
                quarter[i] += pixels[at + i]
            quarter[3] += 1
    return "-".join(glow((q[0] / q[3], q[1] / q[3], q[2] / q[3])) for q in quarters)


def tint_from_image(data: bytes, fmt: str | None = None) -> str | None:
    """The tint of an image's bytes (``fmt``: the artwork module's input format, found from the bytes if omitted)."""
    fmt = fmt or artwork.input_format(data)
    pixels = _shrink(data, fmt) if fmt else None
    return tint_from_pixels(pixels) if pixels else None


class Tints:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self._by: OrderedDict[str, str] = OrderedDict()  # canonical poster url -> tint ("" = no usable colour)
        self._want: OrderedDict[str, None] = OrderedDict()
        self._retry: dict[str, float] = {}  # url -> when it may be tried again (monotonic s)
        self._wake: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._unsaved = 0
        self._lock = threading.Lock()  # guards _by, _want, _retry, _unsaved across request threads and the worker
        self._save_lock = threading.Lock()  # serializes atomic .part writes so concurrent saves never race
        self._seen = 0.0  # when lookup last queued a poster, and where in the queue this response's posters go
        self._head = 0

    def load(self) -> None:
        if self.path is None:
            return
        try:
            body = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return
        if isinstance(body, dict) and body.get("v") == FILE_VERSION and isinstance(body.get("tints"), dict):
            now = time.time()
            with self._lock:
                for url, tint in list(body["tints"].items())[-MAX_KEPT:]:
                    if not (isinstance(url, str) and isinstance(tint, str)):
                        continue
                    until = _missing_until(tint)
                    if until is not None:
                        if until > now:
                            self._by[url] = tint
                    elif not tint or entertainment.TINT.fullmatch(tint):
                        self._by[url] = tint

    def save(self) -> None:
        if self.path is None:
            return
        part = self.path.with_name(f".{self.path.name}.part")
        with self._save_lock:
            with self._lock:
                snapshot = dict(self._by)
                self._unsaved = 0
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                part.write_text(json.dumps({"v": FILE_VERSION, "tints": snapshot}, separators=(",", ":")))
                os.replace(part, self.path)
            except OSError:
                log.debug("tints not saved", exc_info=True)

    def lookup(self, url: str | None) -> str:
        """The poster's tint, or "" (then the poster is queued for the worker). Never blocks, safe from any thread."""
        if not url:
            return ""
        key = artwork.canonical(url)
        with self._lock:
            found = self._by.get(key)
            if found is not None:
                until = _missing_until(found)
                if until is not None:
                    if until > time.time():
                        return ""
                    self._by.pop(key, None)
                else:
                    return calm(found) if found else ""
        now = time.monotonic()
        if key not in self._want and artwork.allowed(url) and self._retry.get(key, 0) <= now:
            with self._lock:
                # The posters of the page being shown go first, in its order, ahead of what an older page left behind;
                # a full queue drops its oldest, not the page in front of the person.
                if now - self._seen > BATCH_GAP:
                    self._head = 0
                self._seen = now
                order = list(self._want)
                order.insert(self._head, key)
                self._head += 1
                self._want = OrderedDict.fromkeys(order[:MAX_QUEUED])
            if self._loop is not None and self._wake is not None:
                with contextlib.suppress(RuntimeError):  # the loop is closing
                    self._loop.call_soon_threadsafe(self._wake.set)
        return ""

    async def run(self, cache: artwork.ArtCache) -> None:
        """Make the queued posters' tints, one at a time, forever."""
        self._loop, self._wake = asyncio.get_running_loop(), asyncio.Event()
        while True:
            try:
                key = next(iter(list(self._want)))  # a snapshot: lookup adds to it from request threads
            except StopIteration:
                if self._unsaved:
                    await asyncio.to_thread(self.save)
                self._wake.clear()
                if not self._want:
                    await self._wake.wait()
                continue
            try:
                await self.make(cache, key)
            except Exception:  # noqa: BLE001 - the worker never dies: a glow never matters more than the NAS
                log.debug("tint worker step failed", exc_info=True)
                self._later(key, RETRY)
            with self._lock:
                self._want.pop(key, None)
            await asyncio.sleep(GAP)

    def _later(self, key: str, seconds: float) -> None:
        """Don't ask for this poster again for ``seconds`` (the table is bounded, the oldest dropped first)."""
        with self._lock:
            self._retry.pop(key, None)  # a repeated failure goes to the end, the newest, not to its old place
            self._retry[key] = time.monotonic() + seconds
            while len(self._retry) > MAX_RETRY:
                self._retry.pop(next(iter(self._retry)))

    async def make(self, cache: artwork.ArtCache, key: str) -> None:
        try:
            async with cache._slots:
                data = await cache._download(key)
            fmt = artwork.input_format(data)
            if fmt is None:
                raise artwork.ArtUnavailable("Not an image", lasting=True)
            tint = await asyncio.to_thread(tint_from_image, data, fmt)
        except artwork.ArtUnavailable as exc:
            if exc.missing:
                with self._lock:
                    self._by[key] = f"{MISSING_PREFIX}{int(time.time() + MISSING_TTL)}"
                    self._by.move_to_end(key)
                    while len(self._by) > MAX_KEPT:
                        self._by.popitem(last=False)
                    self._unsaved += 1
                    flush = self._unsaved >= SAVE_EVERY
                if flush:
                    await asyncio.to_thread(self.save)
                return
            self._later(key, LASTING_RETRY if exc.lasting else RETRY)
            return
        except Exception:  # noqa: BLE001 - a glow never matters more than the NAS
            log.debug("tint failed", exc_info=True)
            self._later(key, RETRY)
            return
        if tint is None:  # ffmpeg gave nothing: not "no colour", but not worth a download an hour either
            self._later(key, UNREADABLE_RETRY)
            return
        with self._lock:
            self._by[key] = tint
            self._by.move_to_end(key)
            while len(self._by) > MAX_KEPT:
                self._by.popitem(last=False)
            self._unsaved += 1
            flush = self._unsaved >= SAVE_EVERY
        if flush:
            await asyncio.to_thread(self.save)

    def is_missing(self, url: str | None) -> bool:
        """Whether this poster URL recently returned 404/410 upstream (bounded by MISSING_TTL)."""
        if not url:
            return False
        key = artwork.canonical(url)
        with self._lock:
            val = self._by.get(key)
            if not val:
                return False
            until = _missing_until(val)
            if until is None:
                return False
            if until <= time.time():
                self._by.pop(key, None)
                return False
            return True

    def forget_missing(self, urls: Iterable[str] = (), identity: str | None = None) -> bool:
        """Clear TTL-bounded missing markers and retry backoff for ``urls`` (and any missing entry matching
        ``identity``), e.g. when an admin clicks 'Show the poster again'."""
        keys = {artwork.canonical(u) for u in urls if u}
        needle = f"/{identity}/" if identity else None
        with self._lock:
            for k, v in list(self._by.items()):
                if _missing_until(v) is not None and (k in keys or (needle and needle in k)):
                    keys.add(k)
            changed = False
            for k in keys:
                val = self._by.get(k)
                if val is not None and _missing_until(val) is not None:
                    self._by.pop(k, None)
                    changed = True
                self._retry.pop(k, None)
            if changed:
                self._unsaved += 1
        if changed:
            self.save()
        return changed


def of(state: Any) -> Tints:
    """The app's tints (one per AppState), read by every ``Title`` as it is serialized."""
    found: Tints | None = getattr(state, "_tints", None)
    if found is None:
        found = Tints(artwork.directory(state.settings) / FILE_NAME)
        found.load()
        state._tints = found
        entertainment.tint_of = found.lookup
        entertainment.poster_missing = found.is_missing
    return found


async def run_forever(state: Any) -> None:
    await of(state).run(artwork.cache(state))
