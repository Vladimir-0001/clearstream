"""Same-origin title artwork: catalog backdrops fetched once, resized and served as small WebP files.

The catalog's backdrops are 1920x1080 JPEGs of 0.55-1.0 MB on images.metahub.space. A phone on a slow
connection waited about 14 s for the Home hero (live audit 2026-11-17, "Fix first" #6). This module fetches
an allowlisted image once, has ffmpeg (already in the image for playback and thumbnails) write it at a few
widths as WebP, keeps the files in the art cache directory under a size cap, and the route serves them with a
year-long immutable cache. The browser picks a width with ``srcset``. See docs/ARTWORK.md.

A miss never waits for the encode (round-2 audit #2): it runs in the background, under a global cap, at low CPU
priority, with every file step off the event loop. Day 38: the miss no longer answers 307 to the image's own host
either. The route streams the original through itself as it arrives (``Relay``), so no screen ever contacts
TMDB or metahub, and that same single fetch feeds the encode. See docs/ARTWORK.md "Day 38".
On the NAS the cache used to sit on the ntfs-3g drive, where one ``stat``/``rename`` after an encode froze
every request for about 6 s.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import shutil
import time
from collections import deque
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from app import jobs
from app.entertainment import artwork

log = logging.getLogger("clearstream.artwork")

WIDTHS = (480, 828, 1280, 1920)  # backdrops
POSTER_WIDTHS = (185, 342)  # posters (path contains /poster/): ~119 px cards at up to 3x (frontend-perf)
LOGO_WIDTHS = (400, 800)  # day 29: title logos over the hero and the title page
STILL_WIDTHS = (300,)  # day 29: TMDB's episode pictures (its w300 rendition, never upscaled)
ACCEPTED_WIDTHS = WIDTHS + POSTER_WIDTHS + LOGO_WIDTHS + STILL_WIDTHS  # each image is made only at its own set
ROLE_WIDTHS = {"poster": POSTER_WIDTHS, "backdrop": WIDTHS, "logo": LOGO_WIDTHS, "still": STILL_WIDTHS}
# Day 29: TMDB's rendition in the URL names the role (app/artsource.py fetches each role at one of these).
TMDB_ROLES = {"w500": "poster", "original": "logo", "w300": "still"}
HOUSEHOLD_MAX_BYTES = 256 * 1024 * 1024  # day 29: the sweep's pre-encoded household images (their own folder and cap)
QUALITY = 70  # libwebp -quality: a 1280 px backdrop is about 90 KB, against 0.7 MB for the original JPEG
MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 40_000_000  # refuse decompression bombs before ffmpeg allocates the frame
MAX_REDIRECTS = 3
CACHE_MAX_BYTES = 256 * 1024 * 1024  # trimmed back to TRIM_TO of this, least recently used first
TRIM_TO = 0.8
TOUCH_AFTER = 86400  # a hit refreshes the file's mtime (its LRU age) at most once a day
FAILURE_TTL = 600  # an image that failed is not retried for this long; the route sends the original meanwhile
# Day 30: a failure of the image itself (over MAX_SOURCE_BYTES, not an image, over MAX_PIXELS) fails the same way every
# time, since TMDB's file paths never change their bytes. At FAILURE_TTL, equal to the sweep's ROUND_EVERY
# (app/artsource.py), the sweep downloaded the same 8 MB+ logos every round: 69 "too large" in 7.5 h on 12-03.
LASTING_FAILURE_TTL = 86400
ENCODE_TIMEOUT = 30
# Downloads plus encodes at once, across every viewer and the pre-encoder. The ``.src`` file is written inside
# a slot, so at most this many sources (8 MB each) sit outside the cache cap (round-2 audit, security N6).
CONCURRENT = 4
PENDING_MAX = 64  # images queued or being made; past this, pre-encodes are dropped (a miss still gets the original)
SESSION_NEW_IMAGES = 60  # images one session may have made per SESSION_WINDOW; later misses just get the original
SESSION_NEW_POSTERS = 200  # posters have their own budget: one Home visit shows ~40
SESSION_WINDOW = 600
# Only these decoders ever see the bytes: a forced image demuxer means a file that is really a playlist or
# some other container can't make ffmpeg open anything else.
FORMATS = ((b"\xff\xd8\xff", "jpeg_pipe"), (b"\x89PNG\r\n\x1a\n", "png_pipe"))
MEDIA_TYPES = {"jpeg_pipe": "image/jpeg", "png_pipe": "image/png", "webp_pipe": "image/webp"}
# Day 38: the pass-through (``Relay``). The route waits at most RELAY_FIRST_BYTE for an image's first bytes, then
# streams the rest as it arrives; a whole fetch is cut at RELAY_TOTAL. At most RELAY_MAX fetches run for viewers at
# once (the encoder's own are never refused). A finished fetch stays in memory RELAY_KEEP s (RELAY_KEEP_BYTES in all)
# so the encode queued behind the viewer, or a second screen, reads it instead of fetching again. A failed one is not
# fetched again for RELAY_RETRY s, or LASTING_FAILURE_TTL when the image itself is the cause.
RELAY_FIRST_BYTE = 6.0
RELAY_TOTAL = 30.0
RELAY_MAX = 64
RELAY_KEEP = 30.0
RELAY_KEEP_BYTES = 32 * 1024 * 1024
RELAY_RETRY = 60.0
SNIFF_BYTES = 12  # enough to tell every FORMATS entry and WebP apart


class ArtUnavailable(Exception):
    """This image can't be made here (upstream failed, not an image, or ffmpeg is missing). ``lasting``: the image
    itself is the cause, so a retry fails the same way (day 30: LASTING_FAILURE_TTL)."""

    def __init__(self, message: str = "", *, lasting: bool = False, missing: bool = False) -> None:
        super().__init__(message)
        self.lasting = lasting
        self.missing = missing


def canonical(url: str) -> str:
    """The URL without its query string and fragment, host in lower case: what is fetched and cached.

    The catalog's image URLs carry no query, so ``?v=1``, ``?x=2`` ... would otherwise each be a new cache
    entry and a new upstream fetch for the same picture (round-2 audit: unbounded keys)."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, "", ""))


def role(url: str) -> str:
    """poster, backdrop, logo or still. Cinemeta's posters have /poster/ in their path; TMDB's images name their
    rendition (TMDB_ROLES); Fanart.tv's logos are PNGs and its backdrops JPEGs (app/artsource.py)."""
    parts = urlsplit(url)
    if "/poster/" in parts.path:
        return "poster"
    if parts.hostname == "image.tmdb.org" and parts.path.startswith("/t/p/"):
        return TMDB_ROLES.get(parts.path.split("/")[3], "backdrop")
    if parts.hostname == "assets.fanart.tv" and parts.path.endswith(".png"):
        return "logo"
    return "backdrop"


def fallback(url: str) -> str:
    """Where a miss sends the browser while the WebP is made (day 33): a TMDB logo's 500 px rendition, never its
    ``original`` PNG (median 133 KB, up to 1.7 MB against 33 KB, up to 97 KB); any other picture, its own URL.
    Same host, same CSP, and still the browser fetching the picture's own site as it did before."""
    parts = urlsplit(url)
    if role(url) == "logo" and parts.hostname == "image.tmdb.org" and parts.path.startswith("/t/p/original/"):
        return urlunsplit((parts.scheme, parts.netloc, "/t/p/w500/" + parts.path[len("/t/p/original/"):], parts.query,
                           parts.fragment))
    return url


def widths_for(url: str) -> tuple[int, ...]:
    """The widths this image is made at: its role's set (``role``)."""
    return ROLE_WIDTHS[role(url)]


def allowed(url: str) -> bool:
    """Only https URLs on the catalog's artwork hosts, without credentials or a port."""
    if not isinstance(url, str) or len(url) > 2048:
        return False
    # Day 26, PT-87: any URL urlsplit refuses ("https://[", "a[b]", a full-width "＃@")  # noqa: RUF003
    # is not allowed: 400.
    try:
        return artwork(url) is not None and urlsplit(url).port is None
    except ValueError:
        return False


def input_format(data: bytes) -> str | None:
    for magic, name in FORMATS:
        if data.startswith(magic):
            return name
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp_pipe"
    return None


class Relay:
    """One upstream fetch of an image that any number of readers follow while it arrives (day 38): the viewer's
    response streams it, and the background encode reads the whole of it, so a miss costs one upstream fetch."""

    def __init__(self) -> None:
        self.chunks: list[bytes] = []
        self.size = 0
        self.media_type: str | None = None
        self.error: ArtUnavailable | None = None
        self.done = False
        self._changed = asyncio.Event()

    def _wake(self) -> None:
        changed, self._changed = self._changed, asyncio.Event()
        changed.set()

    def add(self, chunk: bytes) -> None:
        self.chunks.append(chunk)
        self.size += len(chunk)
        self._wake()

    def finish(self, error: ArtUnavailable | None = None) -> None:
        self.error, self.done = error, True
        self._wake()

    async def head(self) -> str:
        """The image's media type, once its first bytes have arrived and are an image; else its failure."""
        while self.media_type is None and not self.done:
            await self._changed.wait()
        if self.media_type is None:
            raise self.error or ArtUnavailable("Upstream sent nothing")
        return self.media_type

    async def body(self) -> Any:
        """Every chunk, as it arrives; raises the fetch's failure if it fails part way."""
        sent = 0
        while True:
            while sent < len(self.chunks):
                sent += 1
                yield self.chunks[sent - 1]
            if self.done:
                if self.error is not None:
                    raise self.error
                return
            await self._changed.wait()

    async def data(self) -> bytes:
        while not self.done:
            await self._changed.wait()
        if self.error is not None:
            raise self.error
        return b"".join(self.chunks)


def encode_args(source: Path, fmt: str, outputs: list[tuple[int, Path]]) -> list[str]:
    """One ffmpeg run that writes every width: the source is decoded once and split."""
    labels = "".join(f"[s{i}]" for i in range(len(outputs)))
    chains = ";".join(
        f"[s{i}]scale='min({width},iw)':-2:flags=lanczos[o{i}]" for i, (width, _path) in enumerate(outputs)
    )
    args = [
        *jobs.low_priority(), shutil.which("ffmpeg") or "ffmpeg",
        "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-threads", "2", "-max_pixels", str(MAX_PIXELS),
        "-protocol_whitelist", "file", "-f", fmt, "-i", str(source),
        "-filter_complex", f"[0:v]split={len(outputs)}{labels};{chains}",
    ]
    for i, (_width, path) in enumerate(outputs):
        args += ["-map", f"[o{i}]", "-c:v", "libwebp", "-quality", str(QUALITY), "-frames:v", "1", str(path)]
    return args


class ArtCache:
    def __init__(self, http: httpx.AsyncClient, directory: Path, max_bytes: int = CACHE_MAX_BYTES) -> None:
        self.http, self.directory, self.max_bytes = http, directory, max_bytes
        # Day 29: the sweep's household images (app/artsource.py), apart from the members' own files: only the sweep
        # writes or trims them, and a member's read never touches one, so no member's views change what another gets.
        self.household = directory / "household"
        self._making: dict[str, asyncio.Task[None]] = {}
        self._failed: dict[str, float] = {}  # key -> when it may be tried again (monotonic s)
        self._slots = asyncio.Semaphore(CONCURRENT)
        self._household_task: asyncio.Task[None] | None = None
        self._budget: dict[str, deque[float]] = {}
        # Day 38: upstream fetches by (scope, canonical URL): running, kept a moment after (RELAY_KEEP), and failed.
        # The scope is the member's image key (PT-88), so a fetch only one member started is never another's shortcut.
        self._relays: dict[tuple[str | None, str], Relay] = {}
        self._kept: deque[tuple[tuple[str | None, str], Relay]] = deque()
        self._relay_failed: dict[tuple[str | None, str], tuple[float, ArtUnavailable]] = {}
        self.relaying = 0  # upstream fetches running now
        self.fetches = 0  # upstream downloads, for tests and logs
        self.busy = 0  # downloads + encodes running now, for tests and logs
        self.peak = 0

    @staticmethod
    def key(url: str, account: str | None = None) -> str:
        """The image's file name; with an ``account``, that account's own copy. PT-88 (day 26, docs/SECURITY.md): a
        shared file answered 200 to a member for a backdrop only another's search or title sheet had made."""
        name = canonical(url) if account is None else f"{account}\n{canonical(url)}"
        return hashlib.sha256(name.encode()).hexdigest()[:32]

    def path(self, url: str, width: int, account: str | None = None) -> Path:
        return self.directory / f"{self.key(url, account)}-{width}.webp"

    @staticmethod
    def _check(url: str, width: int) -> int:
        """The width this image is served at. Day 29: a width outside its role's set gets the nearest it is made at
        (the largest not over it, else its smallest), so a page asking a picture at one width (a plain ``src`` at
        1280, the hero's logo at 800) gets a logo at 800 px, a poster at 342 px. It was the original, every time."""
        if width not in ACCEPTED_WIDTHS or not allowed(url) or not allowed(canonical(url)):
            raise ValueError("Not an artwork URL this server fetches")
        made = widths_for(url)
        return width if width in made else max((w for w in made if w <= width), default=made[0])

    async def get(self, url: str, width: int, owner: str | None = None, account: str | None = None) -> Path:
        """The cached file: the household one the sweep made (day 29), else the member's own. On a miss this starts
        the encode in the background and raises ArtUnavailable at once, so the route streams the original through
        (``relay``, day 38) instead of holding the viewer for the fetch and encode (p50 2.8 s, p95 15 s live). Later
        requests find the file. Day 29 round 3 (the lead): this stays, whatever the page asks through `h()`;
        a miss never waits.

        ``owner`` (a per-session key) is charged one of its SESSION_NEW_IMAGES for a new image; once it has
        spent them, its misses aren't encoded (it still gets the original). ``account``: the member's own files."""
        width = self._check(url, width)
        target = self.path(url, width, account)
        shared = self.household / f"{self.key(url)}-{width}.webp"
        found = await asyncio.to_thread(self._find, shared, target)
        if found is not None:
            return found
        key = self.key(url, account)
        if key in self._making:
            raise ArtUnavailable("This image is being prepared")
        if len(self._making) >= PENDING_MAX:
            raise ArtUnavailable("Too many images are being prepared")
        if self._failed.get(key, 0) > time.monotonic():  # before the budget: a retry costs nothing
            raise ArtUnavailable("This image failed recently")
        if owner is not None and not self._spend(owner, poster=role(url) == "poster"):
            log.info("artwork budget spent for a session; serving the original")
            raise ArtUnavailable("This session has asked for too many new images")
        if self._start(url, key) is None:
            raise ArtUnavailable("This image failed recently")
        raise ArtUnavailable("This image is being prepared")

    @staticmethod
    def _find(shared: Path, target: Path) -> Path | None:
        """The household file (never touched: only the sweep orders those), else the member's own (``_hit``)."""
        if shared.is_file():
            return shared
        return target if ArtCache._hit(target) else None

    async def make(self, url: str, width: int) -> Path:
        """Like ``get``, but a miss waits for the download and encode (tests, tools)."""
        width = self._check(url, width)
        target = self.path(url, width)
        if await asyncio.to_thread(self._hit, target):
            return target
        task = self._start(url, self.key(url))
        if task is None:
            raise ArtUnavailable("This image failed recently")
        try:
            await asyncio.shield(task)
        except ArtUnavailable:
            raise
        except Exception as exc:  # anything unexpected is still just "show the original instead"
            raise ArtUnavailable(str(exc)) from exc
        if not await asyncio.to_thread(target.is_file):
            raise ArtUnavailable("ffmpeg wrote no image")
        return target

    def prewarm(self, urls: Iterable[str | None], account: str | None = None) -> int:
        """Queue background encodes of catalog images a viewer is about to see (hero, title sheet backdrop), as
        that ``account``'s own files (``get``).

        Fire and forget, safe from any coroutine: skips URLs that aren't allowlisted, are already queued, failed
        lately, or would pass PENDING_MAX. A URL already on disk costs one ``stat`` in a worker thread. Returns
        how many were queued."""
        queued = 0
        for url in urls:
            if not url or not allowed(url) or len(self._making) >= PENDING_MAX:
                continue
            key = self.key(url, account)
            if key not in self._making and self._start(url, key, check_disk=True):
                queued += 1
        return queued

    def prewarm_household(self, urls: Iterable[str]) -> bool:
        """Day 29: encode the sweep's picks into the household folder, one at a time (never more than one of the
        CONCURRENT slots), in the order given, then trim that folder to HOUSEHOLD_MAX_BYTES. Only the sweep calls
        this. False if a previous run is still going."""
        if self._household_task is not None and not self._household_task.done():
            return False
        wanted = [u for u in dict.fromkeys(urls) if u and allowed(u)]
        self._household_task = asyncio.create_task(self._household(wanted))
        return True

    async def _household(self, urls: list[str]) -> None:
        for url in urls:
            key = self.key(url)
            if self._failed.get(f"h:{key}", 0) > time.monotonic():
                continue
            if await asyncio.to_thread(self._complete, key, widths_for(url), self.household):
                continue
            task = self._start(url, f"h:{key}", folder=self.household)
            if task is not None:
                with contextlib.suppress(Exception):
                    await asyncio.shield(task)
        await asyncio.to_thread(self.trim, self.household, HOUSEHOLD_MAX_BYTES)

    def _start(self, url: str, key: str, *, check_disk: bool = False,
               folder: Path | None = None) -> asyncio.Task[None] | None:
        task = self._making.get(key)
        if task is not None:
            return task
        if self._failed.get(key, 0) > time.monotonic():
            return None
        task = asyncio.create_task(self._make(canonical(url), key, check_disk, folder))
        self._making[key] = task

        def done(t: asyncio.Task[None]) -> None:
            self._making.pop(key, None)
            if not t.cancelled():
                t.exception()  # retrieved here: a background encode's failure is logged, not "never retrieved"

        task.add_done_callback(done)
        return task

    def _spend(self, owner: str, poster: bool = False) -> bool:
        now = time.monotonic()
        spent = self._budget.setdefault(f"{owner}:poster" if poster else owner, deque())
        while spent and spent[0] < now - SESSION_WINDOW:
            spent.popleft()
        if len(spent) >= (SESSION_NEW_POSTERS if poster else SESSION_NEW_IMAGES):
            return False
        spent.append(now)
        if len(self._budget) > 1000:  # forget the oldest sessions
            self._budget.pop(next(iter(self._budget)))
        return True

    @staticmethod
    def _hit(target: Path) -> bool:
        try:
            age = time.time() - target.stat().st_mtime
        except OSError:
            return False
        if age > TOUCH_AFTER:
            with contextlib.suppress(OSError):
                os.utime(target)
        return True

    def _complete(self, key: str, widths: tuple[int, ...] = WIDTHS, folder: Path | None = None) -> bool:
        return all(((folder or self.directory) / f"{key}-{w}.webp").is_file() for w in widths)

    def _made(self, url: str, name: str, folder: Path | None) -> bool:
        """Day 33: already on disk for this prewarm: in ``folder``, or (a member's prewarm) in the household folder the
        sweep made, which every member's ``get`` serves, so a logo the sweep made is not fetched again per member."""
        widths = widths_for(url)
        if self._complete(name, widths, folder):
            return True
        return folder is None and self._complete(self.key(url), widths, self.household)

    async def _make(self, url: str, key: str, check_disk: bool = False, folder: Path | None = None) -> None:
        """Download and encode every width of the image into ``folder`` (the members' folder, or the household one,
        day 29). ``key`` names the work; its file names drop the household work's "h:"."""
        name = key.removeprefix("h:")
        try:
            async with self._slots:
                if check_disk and await asyncio.to_thread(self._made, url, name, folder):
                    return
                self.busy += 1
                self.peak = max(self.peak, self.busy)
                try:
                    data = await self._download(url, key)
                    fmt = input_format(data)
                    if fmt is None:
                        raise ArtUnavailable("Upstream did not return an image", lasting=True)
                    await self._render(data, fmt, name, widths_for(url), folder or self.directory)
                finally:
                    self.busy -= 1
        except ArtUnavailable as exc:
            self._failed[key] = time.monotonic() + (LASTING_FAILURE_TTL if exc.lasting else FAILURE_TTL)
            if len(self._failed) > 1000:
                self._failed.pop(next(iter(self._failed)))
            log.info("artwork unavailable", extra={"error": str(exc)})
            raise
        if folder is None:  # the household folder is trimmed by its own run (_household)
            await asyncio.to_thread(self.trim)

    async def _download(self, url: str, scope: str | None = None) -> bytes:
        """The image's bytes, through the same fetch a viewer's pass-through may already be reading (``relay``)."""
        return await self.relay(url, scope, capped=False).data()

    def relay(self, url: str, scope: str | None = None, *, capped: bool = True) -> Relay:
        """The fetch of this image under ``scope``: one already running or just finished, else a new one. Call it
        before any ``await`` in a route, so the encode a miss just queued finds it. ``capped``: refuse past RELAY_MAX
        (a viewer's request; the encoder and sweep are never refused). Raises ArtUnavailable for a recent failure."""
        name = (scope, canonical(url))
        found = self._relays.get(name)
        if found is not None:
            return found
        failed = self._relay_failed.get(name)
        if failed is not None:
            if failed[0] > time.monotonic():
                raise failed[1]
            del self._relay_failed[name]
        if capped and self.relaying >= RELAY_MAX:
            raise ArtUnavailable("Too many images are being fetched")
        relay = self._relays[name] = Relay()
        self.relaying += 1
        task = asyncio.create_task(self._fetch(name[1], relay))
        task.add_done_callback(lambda _t: self._settle(name, relay))
        return relay

    def _settle(self, name: tuple[str | None, str], relay: Relay) -> None:
        self.relaying -= 1
        if relay.error is not None:
            if self._relays.get(name) is relay:
                del self._relays[name]
            ttl = LASTING_FAILURE_TTL if relay.error.lasting else RELAY_RETRY
            self._relay_failed[name] = (time.monotonic() + ttl, relay.error)
            if len(self._relay_failed) > 1000:
                self._relay_failed.pop(next(iter(self._relay_failed)))
            return
        self._kept.append((name, relay))
        asyncio.get_running_loop().call_later(RELAY_KEEP, self._forget, name, relay)
        kept = sum(r.size for _n, r in self._kept)
        while kept > RELAY_KEEP_BYTES and self._kept:
            old_name, old = self._kept.popleft()
            kept -= old.size
            if self._relays.get(old_name) is old:
                del self._relays[old_name]

    def _forget(self, name: tuple[str | None, str], relay: Relay) -> None:
        if self._relays.get(name) is relay:
            del self._relays[name]
        with contextlib.suppress(ValueError):
            self._kept.remove((name, relay))

    async def _fetch(self, url: str, relay: Relay) -> None:
        try:
            await asyncio.wait_for(self._stream(url, relay), RELAY_TOTAL)
        except asyncio.TimeoutError:
            relay.finish(ArtUnavailable("Artwork host too slow"))
        except ArtUnavailable as exc:
            relay.finish(exc)
        except Exception as exc:  # noqa: BLE001 - anything else is still "no picture from here"
            relay.finish(ArtUnavailable(str(exc)))
        else:
            relay.finish()

    async def _stream(self, url: str, relay: Relay) -> None:
        """Fetch into ``relay``; every redirect hop is checked against the allowlist again (anti-SSRF), and the bytes
        must start as an image (FORMATS) before a reader sees any of them."""
        for _hop in range(MAX_REDIRECTS + 1):
            if not allowed(url):
                raise ArtUnavailable("Artwork redirected off the allowed hosts")
            try:
                async with self.http.stream("GET", url, follow_redirects=False) as response:
                    if response.is_redirect and "location" in response.headers:
                        url = str(response.url.join(response.headers["location"]))
                        continue
                    if response.status_code != 200:
                        missing = response.status_code in (404, 410)
                        raise ArtUnavailable(f"Artwork host answered HTTP {response.status_code}",
                                             lasting=missing, missing=missing)
                    head = b""
                    async for chunk in response.aiter_bytes():
                        if relay.size + len(head) + len(chunk) > MAX_SOURCE_BYTES:
                            raise ArtUnavailable("Artwork is too large", lasting=True)
                        if relay.media_type is None:
                            head += chunk
                            if len(head) < SNIFF_BYTES:
                                continue
                            self._sniff(relay, head)
                            chunk, head = head, b""
                        relay.add(chunk)
                    if relay.media_type is None:
                        self._sniff(relay, head)
                        relay.add(head)
                    self.fetches += 1
                    return
            except httpx.HTTPError as exc:
                raise ArtUnavailable(f"Artwork host unreachable: {exc.__class__.__name__}") from exc
        raise ArtUnavailable("Too many redirects")

    @staticmethod
    def _sniff(relay: Relay, head: bytes) -> None:
        fmt = input_format(head)
        if fmt is None:
            raise ArtUnavailable("Upstream did not return an image", lasting=True)
        relay.media_type = MEDIA_TYPES[fmt]

    @staticmethod
    def _prepare(source: Path, data: bytes) -> None:
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(data)

    @staticmethod
    def _publish(key: str, outputs: list[tuple[int, Path]], folder: Path) -> bool:
        """Move every width into place (a worker thread: on ntfs-3g each call can take seconds)."""
        if not all(p.is_file() and p.stat().st_size for _w, p in outputs):
            return False
        for width, part in outputs:
            os.replace(part, folder / f"{key}-{width}.webp")
        return True

    @staticmethod
    def _cleanup(paths: list[Path]) -> None:
        for path in paths:
            with contextlib.suppress(OSError):
                path.unlink()

    async def _render(self, data: bytes, fmt: str, key: str, widths: tuple[int, ...] = WIDTHS,
                      folder: Path | None = None) -> None:
        if not shutil.which("ffmpeg"):
            raise ArtUnavailable("ffmpeg is not installed")
        folder = folder or self.directory
        source = folder / f".{key}.src"
        outputs = [(w, folder / f".{key}-{w}.part.webp") for w in widths]
        try:
            await asyncio.to_thread(self._prepare, source, data)
            proc = await asyncio.create_subprocess_exec(
                *encode_args(source, fmt, outputs),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                _out, err = await asyncio.wait_for(proc.communicate(), ENCODE_TIMEOUT)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                raise ArtUnavailable("ffmpeg timed out") from None
            if proc.returncode != 0 or not await asyncio.to_thread(self._publish, key, outputs, folder):
                said = err.decode(errors="replace")
                raise ArtUnavailable(f"ffmpeg failed (exit {proc.returncode}): {said[-200:]}",
                                     lasting="max pixel count" in said)  # over MAX_PIXELS: every time
        finally:
            await asyncio.to_thread(self._cleanup, [source, *(p for _w, p in outputs)])

    def trim(self, folder: Path | None = None, cap: int | None = None) -> int:
        """Delete the least recently used files once the cache passes its cap. Returns bytes freed. The household
        folder (day 29) is a subfolder, so the members' trim never reaches it; its own trim drops the oldest made."""
        folder, cap = folder or self.directory, cap or self.max_bytes
        try:
            files = [(e.stat().st_mtime, e.stat().st_size, Path(e.path)) for e in os.scandir(folder)
                     if e.is_file() and e.name.endswith(".webp") and not e.name.startswith(".")]
        except OSError:
            return 0
        total = sum(size for _m, size, _p in files)
        if total <= cap:
            return 0
        freed = 0
        for _mtime, size, path in sorted(files):
            if total - freed <= cap * TRIM_TO:
                break
            with contextlib.suppress(OSError):
                path.unlink()
                freed += size
        return freed


def owner_key(session: Any) -> str:
    """A per-session key for the new-image budget (a digest: the CSRF token itself is never kept)."""
    return hashlib.sha256(f"art:{session.csrf_token}".encode()).hexdigest()[:16]


def directory(settings: Any) -> Path:
    """CLEARSTREAM_ART_CACHE_DIR, else ``DATA_DIR/cache/art``. Deliberately not CACHE_DIR: on the NAS that is
    the ntfs-3g drive, whose single-threaded driver stalled for seconds per file operation (round-2 audit #2)."""
    return getattr(settings, "art_cache_dir", None) or settings.data_dir / "cache" / "art"


def cache(state: Any) -> ArtCache:
    """The app's artwork cache (one per AppState)."""
    found = getattr(state, "_art_cache", None)
    if found is None:
        found = ArtCache(state.http, directory(state.settings))
        state._art_cache = found
    return found


def _created(db: Any, username: str) -> str:
    """When this account was made (blocking): ``create_user`` sets it anew and ``delete_user`` removes it, so it
    names this incarnation of the name ("" if the account has no activity row yet)."""
    with db.connect() as conn:
        row = conn.execute("SELECT created_at FROM account_activity WHERE username=?", (username,)).fetchone()
    return "" if row is None or row[0] is None else repr(float(row[0]))


async def member(state: Any, username: str) -> str:
    """The name a member's own image files are made under (``ArtCache.key``): its username and when that account was
    made, so a name deleted and made again starts with no images (PT-88b). Read once per name, in memory until it
    signs out or is removed or made again (``titleindex.forget`` drops it)."""
    known: dict[str, str] | None = getattr(state, "_art_members", None)
    if known is None:
        known = state._art_members = {}
    found = known.get(username)
    if found is None:
        found = known[username] = f"{username}\n{await asyncio.to_thread(_created, state.db, username)}"
    return found


def prewarm(state: Any, urls: Iterable[str | None], account: str | None = None) -> int:
    """Pre-encode these catalog images in the background (CONTRACTS.md "Artwork pre-encode hook"), as ``account``'s
    own (PT-88). Never raises."""
    try:
        return cache(state).prewarm(urls, account)
    except Exception:  # noqa: BLE001 - a warm-up must never fail the request that triggered it
        log.debug("artwork prewarm skipped", exc_info=True)
        return 0


def prewarm_household(state: Any, urls: Iterable[str]) -> bool:
    """Day 29: the artwork sweep's picks (app/artsource.py), made once into the household folder for every member.
    Never raises."""
    try:
        return cache(state).prewarm_household(urls)
    except Exception:  # noqa: BLE001 - the sweep goes on
        log.debug("household artwork prewarm skipped", exc_info=True)
        return False
