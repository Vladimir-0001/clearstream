"""Finding subtitles a file lacks, from a subtitle provider, kept as files the player lists beside its own (day 28).
docs/PLAY-NOW.md "Day 28: finding subtitles". Library health says which files have no subtitles in a member's language
(``health.subtitle_gaps``);
``find`` asks the configured ``Provider`` for them and keeps what it gets under ``<data>/subtitles/`` (the library
folders are read-only to the app), where ``subtitles._sidecars`` lists them as the file's own sidecars.

Privacy (docs/SECURITY.md "Day 28: finding subtitles"): a lookup tells the provider what the library holds (the file's
hash and its catalog id), never who watches it. Lookups run only from the health sweep or the administrator's Find
subtitles, never from a member's playing, so their timing says nothing about anyone's viewing. The key and the
password are never logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import stat
import struct
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

log = logging.getLogger(__name__)

DAILY_DOWNLOADS = 20  # OpenSubtitles.com's free account allows 20 downloads a day
DAY_KEY = "subfinder.day"  # settings: {"day": "YYYY-MM-DD", "used": n}
# Day 29 (P0, docs/PLAY-NOW.md "Day 29: finding subtitles that work"): the sweep leaves PRESS_RESERVE of today's
# downloads to the administrator's Find subtitles, searches one file again only after SEARCH_AGAIN (kept in settings,
# so a restart doesn't search the whole list again), and stops for PAUSE_KEY's time after a refusal (429, 5xx, 401).
PRESS_RESERVE = 5
TRIES = 2  # day 30: downloads per language when the first doesn't fit this copy (``_fits_runtime``)
ANOTHER = 4  # #50: downloads the walk spends on one poorly fitting subtitle (``health._another``)
SEARCH_AGAIN = 24 * 3600.0
SEARCHED_KEY = "subfinder.searched"  # settings: sweep id or ahead generation/language -> time
PAUSE_KEY = "subfinder.pause"  # settings: {"until": unix time, "status": n}
MAX_PAUSE = 24 * 3600.0  # the longest a 429's Retry-After stops the sweep
MAX_BYTES = 2 * 1024 * 1024
SUFFIX = ".srt"
_SAFE = re.compile(r"[a-z]{2}")  # fullmatch only ("en\n" is no code)
_OURS = re.compile(r"(?:[a-z0-9-]{1,63}\.)*opensubtitles\.com")  # fullmatch: the hosts the key and the token go to
_ROOT: Path | None = None  # set by ``configure`` at start-up: the writable folder fetched subtitles live in


@dataclass(frozen=True)
class Wanted:
    """What a provider is asked: the file's OpenSubtitles hash and size, its catalog id (``tt…``) and episode, the
    languages wanted (codes). No title or file name: the hash and the id find it.

    Day 30: ``fps``, ``duration`` and ``name`` (the file's own name) stay here: they choose among the answers
    (``rank``) and are never sent."""

    moviehash: str
    size: int
    imdb_id: str | None
    season: int | None
    episode: int | None
    languages: tuple[str, ...]
    fps: float | None = None
    duration: float | None = None
    name: str = ""


@dataclass(frozen=True)
class Found:
    language: str
    ref: str  # the provider's own id for the download
    exact: bool  # matched by the file's hash, so its timing fits this copy
    score: float = 0.0
    fps: float = 0.0  # day 30: the frame rate the subtitle was timed for (0: not said)
    release: str = ""  # the release it was made for, as its uploader named it
    ocr: bool = False  # read off picture subtitles (typos), by its uploader's own words


class Provider(Protocol):
    name: str

    async def search(self, wanted: Wanted) -> list[Found]: ...

    async def download(self, found: Found) -> bytes: ...


class NotConfigured(RuntimeError):
    """No provider: the owner hasn't given an account yet (docs/PLAY-NOW.md "Day 28: finding subtitles")."""


class OutOfDownloads(RuntimeError):
    """Today's downloads are used up (DAILY_DOWNLOADS)."""


class NothingFound(RuntimeError):
    """Day 29: the provider was asked and has no subtitles in ``languages`` for this file."""

    def __init__(self, languages: list[str], fitting: bool = False) -> None:
        super().__init__(",".join(languages))
        self.languages = languages
        self.fitting = fitting  # day 30: some were found, none fitted this copy (``_fits_runtime``) or could be read


class ProviderError(RuntimeError):
    """Day 29: the provider answered with an HTTP error (``status``; ``retry_after`` seconds on 429 when it says).
    The message carries the status and the start of the answer, never the key or the token."""

    def __init__(self, status: int, detail: str = "", retry_after: float | None = None) -> None:
        super().__init__(f"HTTP {status} {detail[:120]}".strip())
        self.status, self.retry_after = status, retry_after


def configure(data_dir: Path) -> Path:
    global _ROOT
    _ROOT = data_dir / "subtitles"
    return _ROOT


def folder(path: Path) -> Path | None:
    """Where the fetched subtitles of this file live (None when not configured), keyed by its path: the player's list
    reads it with no stat of the film (a stat goes through the library disk's daemon, docs/IOS-PLAYBACK.md round 4).
    The copy they were found for is kept beside them (``SIZE``); ``forget_replaced`` drops them for another copy."""
    if _ROOT is None:
        return None
    return _ROOT / hashlib.sha256(str(path).encode()).hexdigest()[:32]


SIZE = ".size"


def plain(folder: Path) -> bool:
    """Skip an entire track directory if any entry, including a dangling part, is linked."""
    try:
        return stat.S_ISDIR(folder.lstat().st_mode) and all(
            stat.S_ISREG(item.lstat().st_mode) for item in folder.iterdir()
        )
    except OSError:
        return False


@contextlib.contextmanager
def pinned(folder: Path) -> Iterator[int]:
    """Open both components without following links. Keep the descriptor across the read."""
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    root = os.open(folder.parent, flags)
    try:
        fd = os.open(folder.name, flags, dir_fd=root)
    finally:
        os.close(root)
    try:
        if not plain(folder) or not os.path.samestat(folder.lstat(), os.fstat(fd)):
            raise OSError("subtitle folder changed")
        yield fd
    finally:
        os.close(fd)


@contextlib.contextmanager
def stage_bytes(fd: int, body: bytes) -> Iterator[str]:
    name = ".recheck-" + secrets.token_hex(16)
    part = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        with os.fdopen(part, "wb") as stream:
            stream.write(body)
        yield name
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name, dir_fd=fd)


def replace_bytes(fd: int, name: str, body: bytes) -> None:
    with stage_bytes(fd, body) as part:
        os.replace(part, name, src_dir_fd=fd, dst_dir_fd=fd)


def timing_plans(media_id: int, language: str, playable: tuple[int, ...], record: tuple[int, ...],
                 size: int, mtime: float, movie: tuple[int, ...]) -> tuple[str, str, str]:
    """Cache key and the two possible timing verdicts for this exact set of inputs.

    Older entries held only the generation. They establish neither verdict.
    """
    from app import subsync

    # Day 41: the onset fit gives every found track already looked at one more check.
    key = json.dumps(["sub-recheck-v3" if subsync.ONSET else "sub-recheck-v2", media_id, language])
    generation = [playable, record, size, mtime, movie]
    return key, json.dumps([*generation, True]), json.dumps([*generation, False])


def fetched(path: Path) -> list[Path]:
    """This file's fetched subtitles, one per language (``<code>.srt``)."""
    where = folder(path)
    try:
        return sorted(p for p in where.iterdir() if p.suffix == SUFFIX and _SAFE.fullmatch(p.stem)) if where else []
    except OSError:
        return []


def unchecked(srt: Path) -> bool:
    """12-24: a replacement for a withheld track (``find``) whose audio check has not run yet: not offered to anyone.
    The fit (``subsync.align``) stamps ``fitted_at`` whatever it decides; a "wrong" one is withheld in turn."""
    from app import subsync

    try:
        kept = subsync.record(srt)
    except OSError:
        return False
    return bool(kept.get("check_first")) and "fitted_at" not in kept


def shown(path: Path) -> list[Path]:
    """The fetched subtitles the player menu offers: ``fetched`` without the ones still waiting for their check.
    Find and the health sweep keep using ``fetched``, so a waiting one is neither fetched again nor called a gap."""
    return [p for p in fetched(path) if not unchecked(p)]


def forget_replaced(path: Path, size: int) -> None:
    """Drop the fetched subtitles of an earlier copy at this path (their timing fitted that copy). Library health calls
    it with the file's indexed size (``health.add_subtitles``)."""
    where = folder(path)
    if where is None:
        return
    try:
        kept = (where / SIZE).read_text().strip()
    except OSError:
        return
    if kept != str(size):
        shutil.rmtree(where, ignore_errors=True)


def moviehash(path: Path) -> str:
    """OpenSubtitles' hash: the size plus the 64-bit little-endian sums of the first and last 64 KiB (128 KiB read)."""
    size = path.stat().st_size
    chunk = 65536
    total = size
    with path.open("rb") as f:
        for at in (0, max(0, size - chunk)):
            f.seek(at)
            data = f.read(chunk).ljust(chunk, b"\0")
            total += sum(struct.unpack(f"<{chunk // 8}Q", data))
    return f"{total & 0xFFFFFFFFFFFFFFFF:016x}"


def _today() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def remaining(db: Any) -> int:
    raw = db.get_setting(DAY_KEY)
    try:
        kept = json.loads(raw) if raw else {}
    except ValueError:
        kept = {}
    return DAILY_DOWNLOADS - int(kept.get("used", 0)) if kept.get("day") == _today() else DAILY_DOWNLOADS


_spending = threading.Lock()


def _spend(db: Any, reserve: int = 0) -> bool:
    """Take one of today's downloads: False when no more than ``reserve`` are left (the sweep's PRESS_RESERVE). One
    lock around the read and the write (round 2: two finds at once could both read 1 left and both download)."""
    with _spending:
        left = remaining(db)
        if left <= reserve:
            return False
        db.set_setting(DAY_KEY, json.dumps({"day": _today(), "used": DAILY_DOWNLOADS - left + 1}))
        return True


def _used_up(db: Any) -> None:
    """The provider says today's downloads are gone (406): count them all used."""
    with _spending:
        db.set_setting(DAY_KEY, json.dumps({"day": _today(), "used": DAILY_DOWNLOADS}))


def _read(db: Any, key: str) -> dict[str, Any]:
    raw = db.get_setting(key)
    try:
        kept = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return kept if isinstance(kept, dict) else {}


def searched_lately(db: Any, media_id: int | str, now: float | None = None) -> bool:
    """Day 29: the sweep searched this file less than SEARCH_AGAIN ago (found or not). Survives a restart."""
    at = _read(db, SEARCHED_KEY).get(str(media_id))
    return isinstance(at, int | float) and (now or time.time()) - at < SEARCH_AGAIN


_marking = threading.Lock()


def mark_searched(db: Any, media_id: int | str, now: float | None = None) -> None:
    """Remember this file's search; entries older than SEARCH_AGAIN are dropped as the map is written."""
    now = now or time.time()
    with _marking:
        kept = {k: v for k, v in _read(db, SEARCHED_KEY).items()
                if isinstance(v, int | float) and now - v < SEARCH_AGAIN}
        kept[str(media_id)] = now
        db.set_setting(SEARCHED_KEY, json.dumps(kept))


def forget_searched(db: Any, media_ids: set[int]) -> None:
    """These files count as another title now: search again (their own marks and the find-ahead's)."""
    def about(key: str) -> bool:
        try:
            said = json.loads(key)
        except ValueError:
            return False
        return (said[1] if isinstance(said, list) and len(said) > 1 else said) in media_ids

    with _marking:
        marks = _read(db, SEARCHED_KEY)
        if any(about(key) for key in marks):
            db.set_setting(SEARCHED_KEY, json.dumps({k: v for k, v in marks.items() if not about(k)}))


def _guessed(srt: Path) -> bool:
    """Not matched by the file itself. An unreadable record says nothing: found again if it is needed. Blocking."""
    from app import subsync

    try:
        return not subsync.record(srt).get("exact")
    except OSError:
        return True


def forget_guessed(path: Path, keep: set[str]) -> int:
    """Drop the subtitles found for this file under a title it no longer counts as. Those matched by the file itself
    (``exact``) fit whatever it is called, and ``keep`` are the languages somebody picked. Blocking."""
    from app import subsync

    dropped = 0
    with subsync.publication:
        where = folder(path)
        if where is None or not plain(where):
            return 0
        for srt in fetched(path):
            if srt.stem in keep:
                continue
            if not _guessed(srt):
                earlier = subsync.previous(srt)  # "Use the earlier subtitle" must not bring back one of the old title
                if earlier.is_file() and _guessed(earlier):
                    subsync.forget(earlier)
                continue
            subsync.forget(srt)
            dropped += 1
    return dropped


def paused_for(db: Any, now: float | None = None) -> float:
    """Seconds the sweep still waits after the provider's last refusal (0 when it may ask)."""
    until = _read(db, PAUSE_KEY).get("until")
    return max(0.0, float(until) - (now or time.time())) if isinstance(until, int | float) else 0.0


def pause(db: Any, error: ProviderError, now: float | None = None) -> float | None:
    """After a refusal, how long the sweep stops asking (and keep it in settings), or None when the error is about
    this file alone and the sweep may go on: 429 waits what the provider says (at least a minute, an hour when it
    says nothing), 5xx and network trouble 30 min, 401/403 (the key or the account) 6 h."""
    if error.status == 429:
        # Round 2 (desk): at most MAX_PAUSE, whatever the header says (a reset time read as seconds is decades).
        wait = min(MAX_PAUSE, max(60.0, error.retry_after)) if error.retry_after else 3600.0
    elif error.status in (401, 403):
        wait = 6 * 3600.0
    elif error.status >= 500 or error.status == 0:
        wait = 1800.0
    else:
        return None
    db.set_setting(PAUSE_KEY, json.dumps({"until": (now or time.time()) + wait, "status": error.status}))
    return wait


def _subrip(body: bytes) -> bool:
    """A SubRip file, by its first cue's timing line (round 2: never keep a page or another format as subtitles)."""
    return b"-->" in body[:4096]


# Day 30: the editions and sources a release name says, by the words uploaders use. A file and a subtitle saying the
# same one were most likely cut and timed alike ("RM4K" and "REMASTERED" are one remaster).
EDITIONS = {
    "remaster": ("remastered", "remaster", "rm4k", "4kremaster"), "criterion": ("criterion",),
    "extended": ("extended",), "directors": ("directors", "dc"), "theatrical": ("theatrical",),
    "unrated": ("unrated",), "uhd": ("2160p", "uhd"), "bluray": ("bluray", "bdrip", "brrip", "bdremux", "remux"),
    "dvd": ("dvdrip", "dvd", "dvdscr"), "web": ("webrip", "webdl", "web"), "hdtv": ("hdtv",),
}
_WORDS = re.compile(r"[a-z0-9]+")


def editions(name: str) -> set[str]:
    words = set(_WORDS.findall(name.lower().replace("web-dl", "webdl").replace("blu-ray", "bluray")))
    return {edition for edition, said in EDITIONS.items() if words & set(said)}


def fps_fit(subtitle: float, film: float | None) -> int:
    """3: timed for this frame rate (23.976 and 23.98 are one); 2: not said; 1: within 1 % (24 against 23.976,
    which still drifts seconds over a film); 0: further (25 against 23.976: 4.3 %, minutes by the end)."""
    if not subtitle or not film:
        return 2
    off = abs(subtitle - film) / film
    return 3 if off <= 0.0005 else 1 if off <= 0.01 else 0


def rank(found: Found, wanted: Wanted | None = None) -> tuple[Any, ...]:
    """Day 30 (owner: "opensub isn't syncing properly"; 78753 had kept a 25 fps DVD's because it was trusted and
    downloaded most): the hash match first, then the frame rate, then the same edition and source, then not read off
    pictures, then trust and downloads."""
    fps = wanted.fps if wanted else None
    same = len(editions(found.release) & editions(wanted.name)) if wanted and wanted.name else 0
    return (found.exact, fps_fit(found.fps, fps), same, not found.ocr, found.score)


def _best(found: list[Found], language: str, wanted: Wanted | None = None, skip: frozenset[str] = frozenset(),
          ) -> Found | None:
    mine = [f for f in found if f.language == language and f.ref not in skip]
    return max(mine, key=lambda f: rank(f, wanted)) if mine else None


def _fits_runtime(body: bytes, wanted: Wanted) -> bool:
    """Day 30: a subtitle whose last line ends past the film's end (by more than 1 %) was made for a longer cut."""
    if not wanted.duration:
        return True
    from app import subsync

    spans = subsync.cues(body)
    return not spans or max(e for _, e in spans) <= wanted.duration * 1.01


def release_key(name: str) -> str | None:
    """#50: two answers for one release usually share its timing. Records keep only this short hash, never the
    uploader's release name."""
    name = " ".join(name.lower().split())
    return hashlib.sha256(name.encode()).hexdigest()[:16] if name else None


def pick(found: list[Found], language: str, wanted: Wanted | None, tried: set[str] | frozenset[str],
         releases: set[str] | frozenset[str]) -> Found | None:
    """#50: the best answer not downloaded yet, preferring a release not tried (its timing may differ)."""
    mine = [f for f in found if f.language == language and f.ref not in tried]
    if not mine:
        return None

    def order(f: Found) -> tuple[Any, ...]:
        key = release_key(f.release)
        return (key is None or key not in releases, *rank(f, wanted))

    return max(mine, key=order)


def first_pick(found: list[Found], language: str, wanted: Wanted | None) -> Found | None:
    """#50: a subtitle kept before records said which answer it was: the one Find downloads first."""
    return _best(found, language, wanted)


async def _download(db: Any, provider: Provider, found: Found, wanted: Wanted) -> bytes | None:
    """One download already counted (``_spend``): the body, or None when it is no usable SubRip for this copy."""
    try:
        body = await provider.download(found)
    except ProviderError as exc:
        if exc.status != 406:  # OpenSubtitles' "allowed downloads reached"
            raise
        await asyncio.to_thread(_used_up, db)
        raise OutOfDownloads("Today’s subtitle downloads are used up. More tomorrow.") from exc
    if not body or len(body) > MAX_BYTES or not _subrip(body) or not _fits_runtime(body, wanted):
        return None
    return body


async def fetch(db: Any, provider: Provider, found: Found, wanted: Wanted, reserve: int = 0) -> bytes | None:
    """#50: one more download within today's cap (``reserve`` left alone), else OutOfDownloads."""
    if not await asyncio.to_thread(_spend, db, reserve):
        raise OutOfDownloads("Today’s subtitle downloads are used up. More tomorrow.")
    return await _download(db, provider, found, wanted)


async def find(db: Any, provider: Provider | None, path: Path, wanted: Wanted, reserve: int = 0, *,
               authorized: Callable[[], bool] | None = None,
               still: Callable[[], bool] | None = None) -> list[str]:
    """Fetch the wanted languages this file has no fetched subtitles in yet, one download each, and keep them.
    Returns the languages kept. Raises NotConfigured or OutOfDownloads (before any download; ``reserve``: downloads
    left alone, the sweep's PRESS_RESERVE), day 29: NothingFound when the provider has none of them, ProviderError on
    its HTTP error. Advertisements are dropped when served (``subtitles.vtt``), as for every other track.
    ``still``: the file still counts as the title asked for. After that only an exact match is kept."""
    if provider is None:
        raise NotConfigured("Finding subtitles isn’t set up yet")
    where = folder(path)
    if where is None:
        raise NotConfigured("Finding subtitles isn’t set up yet")
    if authorized:
        if not await asyncio.to_thread(authorized):
            return []
    else:
        await asyncio.to_thread(forget_replaced, path, wanted.size)
    have = {p.stem for p in await asyncio.to_thread(fetched, path)}
    languages = [code for code in wanted.languages if code not in have and _SAFE.fullmatch(code)]
    if not languages:
        return []
    if await asyncio.to_thread(remaining, db) <= reserve:
        raise OutOfDownloads("Today’s subtitle downloads are used up. More tomorrow.")
    if authorized and not await asyncio.to_thread(authorized):
        return []
    results = await provider.search(Wanted(**{**wanted.__dict__, "languages": tuple(languages)}))
    kept: list[str] = []
    spent = False
    from app import subsync

    for code in languages:
        tried: set[str] = set()
        # Day 41: downloads the audio check withheld (another episode or language) are never offered again.
        seen = await asyncio.to_thread(subsync.rejected, where / f"{code}{SUFFIX}") if subsync.ONSET else {}
        if seen and subsync.resting(seen):
            continue  # three withheld in a row: this language rests for days (subsync.REST)
        refs, sums = frozenset(seen.get("refs", ())), frozenset(seen.get("sha256", ()))
        while not spent and len(tried) < TRIES and (best := _best(results, code, wanted, frozenset(tried) | refs)):
            tried.add(best.ref)
            if authorized and not await asyncio.to_thread(authorized):
                return kept
            if still and not best.exact and not still():
                return kept
            if not await asyncio.to_thread(_spend, db, reserve):
                spent = True
                break
            body = await _download(db, provider, best, wanted)
            if body is None or hashlib.sha256(body).hexdigest() in sums:
                continue
            # Day 30: how it was chosen, for the timing fit (app/subsync.py) and the track's label. #50: which
            # answers were downloaded, so another subtitle (``health._another``) starts below them.
            fit = fps_fit(best.fps, wanted.fps)
            if authorized and not await asyncio.to_thread(authorized):
                return kept
            releases = {k for f in results if f.ref in tried and (k := release_key(f.release))}
            facts = {"exact": best.exact, "fps": best.fps, "fps_fit": fit,
                     "status": "exact" if best.exact else "unverified",
                     "ref": best.ref, "tried": sorted(tried), "releases": sorted(releases)}
            if seen.get("withheld"):
                # 12-24: the replacement for a track the audio check withheld. The provider's "exact" (a file-hash
                # match) was wrong for the one before, so this one is checked against the soundtrack too, and kept
                # off the menu (``shown``) until that check has run (docs/PLAY-NOW.md, "A replacement is checked").
                facts |= {"exact": False, "status": "unverified", "provider_exact": best.exact, "check_first": True}
            if not await asyncio.to_thread(_keep, where / f"{code}{SUFFIX}", body, wanted.size, facts, authorized,
                                           None if best.exact else still):
                return kept
            kept.append(code)
            break
    log.info("subtitles found", extra={"provider": provider.name, "asked": len(languages), "kept": len(kept),
                                       "exact": sum(1 for f in results if f.exact), "results": len(results)})
    if not kept and spent:
        raise OutOfDownloads("Today’s subtitle downloads are used up. More tomorrow.")
    if not kept and still and not still():
        return kept  # nothing for the title it no longer counts as says nothing about the right one
    if not kept:
        raise NothingFound(languages, fitting=any(_best(results, code) for code in languages))
    return kept


def _keep(target: Path, body: bytes, size: int, facts: dict[str, Any] | None = None,
          current: Callable[[], bool] | None = None, still: Callable[[], bool] | None = None) -> bool:
    """False when ``still`` says the title changed meanwhile (asked under the lock ``forget_guessed`` takes)."""
    from app import subsync

    with subsync.publication:
        if still and not still():
            return False
        if current:
            # Waiting for publication can outlive the requesting account, its choice or the movie.
            # Revalidate under the lock before creating even the directory or size marker.
            marker = target.parent / SIZE
            if (not current() or target.exists() or target.parent.is_symlink()
                    or (target.parent.exists() and not plain(target.parent))
                    or (marker.exists() and marker.read_text().strip() != str(size))):
                raise subsync.Changed(target.name)
        target.parent.mkdir(parents=True, exist_ok=True)
        (target.parent / SIZE).write_text(str(size))
        part = target.with_suffix(".part")
        part.write_bytes(body)
        subsync.install(target, part, facts, find=True)
    return True


class OpenSubtitles:
    """OpenSubtitles.com's REST API (v1): search by hash and catalog id, download as SRT (a signed-in token)."""

    name = "opensubtitles"
    BASE = "https://api.opensubtitles.com/api/v1"

    def __init__(self, api_key: str, username: str, password: str) -> None:
        self._key, self._user, self._password = api_key, username, password
        self._token: str | None = None
        self._base = self.BASE

    def _headers(self) -> dict[str, str]:
        out = {"Api-Key": self._key, "User-Agent": "Clearstream v1", "Accept": "application/json"}
        if self._token:
            out["Authorization"] = f"Bearer {self._token}"
        return out

    async def _client(self) -> Any:
        import httpx

        return httpx.AsyncClient(timeout=20.0, follow_redirects=False)

    async def _send(self, client: Any, method: str, url: str, **kwargs: Any) -> Any:
        """One request; a redirect is followed once and only to an OpenSubtitles host over https (httpx's own
        following would carry the Api-Key header to any host). Any other non-2xx raises ProviderError with its status
        (day 29: the logs said only "HTTPStatusError")."""
        import httpx

        try:
            answer = await client.request(method, url, headers=self._headers(), **kwargs)
            if answer.is_redirect:
                target = answer.url.join(answer.headers.get("location", ""))
                if target.scheme != "https" or not _OURS.fullmatch(target.host or ""):
                    raise ProviderError(answer.status_code, "redirect to another host")
                kwargs.pop("params", None)  # the target's own query is the canonical one
                answer = await client.request(method, str(target), headers=self._headers(), **kwargs)
        except httpx.HTTPError as exc:
            raise ProviderError(0, type(exc).__name__) from exc
        if not answer.is_success:
            retry = answer.headers.get("retry-after") or answer.headers.get("ratelimit-reset")
            try:
                retry_after = float(retry) if retry else None
            except ValueError:
                retry_after = None
            raise ProviderError(answer.status_code, answer.text.replace(self._key, "…"), retry_after)
        return answer

    async def search(self, wanted: Wanted) -> list[Found]:
        params: dict[str, str] = {"moviehash": wanted.moviehash, "languages": ",".join(sorted(wanted.languages))}
        if wanted.imdb_id and wanted.imdb_id.startswith("tt"):
            params["imdb_id"] = wanted.imdb_id[2:].lstrip("0")
        if wanted.season is not None and wanted.episode is not None:
            params |= {"season_number": str(wanted.season), "episode_number": str(wanted.episode)}
        # Day 29 P0: OpenSubtitles answers a query whose parameters aren't in alphabetical order with a 301 to the
        # sorted one, which every search since day 28 got (imdb_id, languages, moviehash: sorted, lowercase).
        params = {k: v.lower() for k, v in sorted(params.items())}
        async with await self._client() as client:
            answer = await self._send(client, "GET", f"{self._base}/subtitles", params=params)
            data = answer.json().get("data") or []
        out = []
        commentary_wanted = "commentary" in wanted.name.lower()
        for item in data:
            a = item.get("attributes") or {}
            files = a.get("files") or []
            if not files or a.get("machine_translated") or a.get("ai_translated"):
                continue
            release = str(a.get("release") or "")
            # Day 30: never a commentary's words for the film's (78753's list had three), a foreign-parts-only
            # file, or one split over several CDs (its first part is half the film)
            if ("commentary" in release.lower() and not commentary_wanted) or a.get("foreign_parts_only") \
                    or len(files) > 1 or int(a.get("nb_cd") or 1) > 1:
                continue
            try:
                fps = float(a.get("fps") or 0)
            except (TypeError, ValueError):
                fps = 0.0
            said = f"{release} {a.get('comments') or ''}".lower()
            out.append(Found(language=str(a.get("language") or "")[:2].lower(), ref=str(files[0].get("file_id")),
                             exact=bool(a.get("moviehash_match")),
                             score=float(a.get("download_count") or 0) + (1e6 if a.get("from_trusted") else 0),
                             fps=fps, release=release[:200], ocr=bool(re.search(r"\bocr", said))))
        return out

    async def _login(self, client: Any) -> None:
        answer = await self._send(client, "POST", f"{self.BASE}/login",
                                  json={"username": self._user, "password": self._password})
        body = answer.json()
        self._token = body.get("token")
        host = str(body.get("base_url") or "").strip().lower()
        # Round 2: the key and the token go only to OpenSubtitles' own hosts, whatever the answer names.
        if _OURS.fullmatch(host):
            self._base = f"https://{host}/api/v1"

    async def download(self, found: Found) -> bytes:
        async with await self._client() as client:
            if self._token is None:
                await self._login(client)
            try:
                answer = await self._send(client, "POST", f"{self._base}/download",
                                          json={"file_id": int(found.ref), "sub_format": "srt"})
            except ProviderError as exc:
                if exc.status != 401:
                    raise
                self._token = None  # the token lapsed (they last 24 h): sign in again, once
                await self._login(client)
                answer = await self._send(client, "POST", f"{self._base}/download",
                                          json={"file_id": int(found.ref), "sub_format": "srt"})
            from app.providers.base import public_https

            link = str(answer.json().get("link") or "")
            if not public_https(link):  # day 32: never an internal or metadata address, whoever wrote the answer
                log.info("subtitle download link refused: not a public https address")
                return b""
            body = bytearray()
            async with client.stream("GET", link) as got:  # round 2: read up to the cap, never a whole huge answer
                if not got.is_success:
                    raise ProviderError(got.status_code, "the download link")
                async for chunk in got.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        break
            return bytes(body[:MAX_BYTES + 1])


def provider_from(settings: Any, store: Any = None) -> Provider | None:
    """The configured provider, or None: an API key and an account. Day 29: from Settings → Connectors (``store``,
    app/connectors.py, seeded from CLEARSTREAM_OPENSUBTITLES_*), which the administrator can turn off; without a store
    (tests, tools), from the settings as before."""
    if store is not None:
        if not store.ready("opensubtitles"):
            return None
        return OpenSubtitles(store.value("opensubtitles", "api_key"), store.value("opensubtitles", "username"),
                             store.value("opensubtitles", "password"))
    key = settings.opensubtitles_api_key.get_secret_value() if settings.opensubtitles_api_key else ""
    password = settings.opensubtitles_password.get_secret_value() if settings.opensubtitles_password else ""
    if not key or not settings.opensubtitles_username or not password:
        return None
    return OpenSubtitles(key, settings.opensubtitles_username, password)
