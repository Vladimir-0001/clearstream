"""Finding subtitles a file lacks, from a subtitle provider, kept as files the player lists beside its own (day 28).

Owner, 2026-11-29: "subtitles are not available on a number of films and titles". docs/PLAY-NOW.md "Day 28: finding
subtitles". Library health says which files have no subtitles in a member's language (``health.subtitle_gaps``);
``find`` asks the configured ``Provider`` for them and keeps what it gets under ``<data>/subtitles/`` (the library
folders are read-only to the app), where ``subtitles._sidecars`` lists them as the file's own sidecars.

Privacy (docs/SECURITY.md "Day 28: finding subtitles"): a lookup tells the provider what the library holds (the file's
hash and its catalog id), never who watches it. Lookups run only from the health sweep or the administrator's Find
subtitles, never from a member's playing, so their timing says nothing about anyone's viewing. The key and the
password are never logged.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
import struct
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

log = logging.getLogger(__name__)

DAILY_DOWNLOADS = 20  # OpenSubtitles.com's free account allows 20 downloads a day
DAY_KEY = "subfinder.day"  # settings: {"day": "YYYY-MM-DD", "used": n}
MAX_BYTES = 2 * 1024 * 1024
SUFFIX = ".srt"
_SAFE = re.compile(r"[a-z]{2}")  # fullmatch only ("en\n" is no code)
_ROOT: Path | None = None  # set by ``configure`` at start-up: the writable folder fetched subtitles live in


@dataclass(frozen=True)
class Wanted:
    """What a provider is asked: the file's OpenSubtitles hash and size, its catalog id (``tt…``) and episode, the
    languages wanted (codes). No title or file name: the hash and the id find it."""

    moviehash: str
    size: int
    imdb_id: str | None
    season: int | None
    episode: int | None
    languages: tuple[str, ...]


@dataclass(frozen=True)
class Found:
    language: str
    ref: str  # the provider's own id for the download
    exact: bool  # matched by the file's hash, so its timing fits this copy
    score: float = 0.0


class Provider(Protocol):
    name: str

    async def search(self, wanted: Wanted) -> list[Found]: ...

    async def download(self, found: Found) -> bytes: ...


class NotConfigured(RuntimeError):
    """No provider: the owner hasn't given an account yet (docs/PLAY-NOW.md "Day 28: finding subtitles")."""


class OutOfDownloads(RuntimeError):
    """Today's downloads are used up (DAILY_DOWNLOADS)."""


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


def fetched(path: Path) -> list[Path]:
    """This file's fetched subtitles, one per language (``<code>.srt``)."""
    where = folder(path)
    try:
        return sorted(p for p in where.iterdir() if p.suffix == SUFFIX and _SAFE.fullmatch(p.stem)) if where else []
    except OSError:
        return []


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


def _spend(db: Any) -> bool:
    """Take one of today's downloads: False when none is left. One lock around the read and the write (round 2: two
    finds at once could both read 1 left and both download)."""
    with _spending:
        left = remaining(db)
        if left <= 0:
            return False
        db.set_setting(DAY_KEY, json.dumps({"day": _today(), "used": DAILY_DOWNLOADS - left + 1}))
        return True


def _subrip(body: bytes) -> bool:
    """A SubRip file, by its first cue's timing line (round 2: never keep a page or another format as subtitles)."""
    return b"-->" in body[:4096]


def _best(found: list[Found], language: str) -> Found | None:
    mine = [f for f in found if f.language == language]
    return max(mine, key=lambda f: (f.exact, f.score)) if mine else None


async def find(db: Any, provider: Provider | None, path: Path, wanted: Wanted) -> list[str]:
    """Fetch the wanted languages this file has no fetched subtitles in yet, one download each, and keep them.
    Returns the languages kept. Raises NotConfigured or OutOfDownloads (before any download). Advertisements are
    dropped when served (``subtitles.vtt``), as for every other track."""
    if provider is None:
        raise NotConfigured("Finding subtitles isn’t set up yet")
    where = folder(path)
    if where is None:
        raise NotConfigured("Finding subtitles isn’t set up yet")
    await asyncio.to_thread(forget_replaced, path, wanted.size)
    have = {p.stem for p in await asyncio.to_thread(fetched, path)}
    languages = [code for code in wanted.languages if code not in have and _SAFE.fullmatch(code)]
    if not languages:
        return []
    if await asyncio.to_thread(remaining, db) <= 0:
        raise OutOfDownloads("Today’s subtitle downloads are used up. More tomorrow.")
    results = await provider.search(Wanted(**{**wanted.__dict__, "languages": tuple(languages)}))
    kept: list[str] = []
    for code in languages:
        best = _best(results, code)
        if best is None:
            continue
        if not await asyncio.to_thread(_spend, db):
            break
        body = await provider.download(best)
        if not body or len(body) > MAX_BYTES or not _subrip(body):
            continue
        await asyncio.to_thread(_keep, where / f"{code}{SUFFIX}", body, wanted.size)
        kept.append(code)
    log.info("subtitles found", extra={"provider": provider.name, "asked": len(languages), "kept": len(kept),
                                       "exact": sum(1 for f in results if f.exact)})
    return kept


def _keep(target: Path, body: bytes, size: int) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    (target.parent / SIZE).write_text(str(size))  # the copy they were found for (forget_replaced)
    part = target.with_suffix(".part")
    part.write_bytes(body)
    part.replace(target)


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

    async def search(self, wanted: Wanted) -> list[Found]:
        params: dict[str, str] = {"moviehash": wanted.moviehash, "languages": ",".join(sorted(wanted.languages))}
        if wanted.imdb_id and wanted.imdb_id.startswith("tt"):
            params["imdb_id"] = wanted.imdb_id[2:].lstrip("0")
        if wanted.season is not None and wanted.episode is not None:
            params |= {"season_number": str(wanted.season), "episode_number": str(wanted.episode)}
        async with await self._client() as client:
            answer = await client.get(f"{self._base}/subtitles", params=params, headers=self._headers())
            answer.raise_for_status()
            data = answer.json().get("data") or []
        out = []
        for item in data:
            a = item.get("attributes") or {}
            files = a.get("files") or []
            if not files or a.get("machine_translated") or a.get("ai_translated"):
                continue
            out.append(Found(language=str(a.get("language") or "")[:2].lower(), ref=str(files[0].get("file_id")),
                             exact=bool(a.get("moviehash_match")),
                             score=float(a.get("download_count") or 0) + (1e6 if a.get("from_trusted") else 0)))
        return out

    async def _login(self, client: Any) -> None:
        answer = await client.post(f"{self.BASE}/login", headers=self._headers() | {"Content-Type": "application/json"},
                                   json={"username": self._user, "password": self._password})
        answer.raise_for_status()
        body = answer.json()
        self._token = body.get("token")
        host = str(body.get("base_url") or "").strip().lower()
        # Round 2: the key and the token go only to OpenSubtitles' own hosts, whatever the answer names.
        if re.fullmatch(r"(?:[a-z0-9-]{1,63}\.)*opensubtitles\.com", host):
            self._base = f"https://{host}/api/v1"

    async def download(self, found: Found) -> bytes:
        async with await self._client() as client:
            if self._token is None:
                await self._login(client)
            answer = await client.post(f"{self._base}/download", headers=self._headers(),
                                       json={"file_id": int(found.ref), "sub_format": "srt"})
            answer.raise_for_status()
            link = str(answer.json().get("link") or "")
            if not link.startswith("https://"):
                return b""
            body = bytearray()
            async with client.stream("GET", link) as got:  # round 2: read up to the cap, never a whole huge answer
                got.raise_for_status()
                async for chunk in got.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        break
            return bytes(body[:MAX_BYTES + 1])


def provider_from(settings: Any) -> Provider | None:
    """The configured provider, or None: an API key and an account (CLEARSTREAM_OPENSUBTITLES_*)."""
    key = settings.opensubtitles_api_key.get_secret_value() if settings.opensubtitles_api_key else ""
    password = settings.opensubtitles_password.get_secret_value() if settings.opensubtitles_password else ""
    if not key or not settings.opensubtitles_username or not password:
        return None
    return OpenSubtitles(key, settings.opensubtitles_username, password)
