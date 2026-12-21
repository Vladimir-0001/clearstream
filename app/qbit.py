"""Resilient async client for the qBittorrent Web API (v2).

Handles cookie login, transparent re-login on 403, timeouts and the v4 -> v5 rename of
pause/resume to stop/start. All failures surface as ``QbitError`` subclasses so routes can map
them to clean HTTP responses.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import weakref
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any
from urllib.parse import quote

import httpx

from app.public_domain import REFUSAL as PUBLIC_DOMAIN_REFUSAL
from app.public_domain import Refused, pin_magnet_trackers, pin_uploads, refuse_unless_listed
from app.torrentfile import InvalidTorrentError, canonical_magnet, vetted_trackers

log = logging.getLogger(__name__)

HASH_CHARS = set("0123456789abcdef")
# After qBittorrent fails to connect, calls fail at once for this long instead of each waiting out the
# connect timeout and a fresh login (a status page made several such calls per refresh).
BREAKER_SECONDS = 30.0
# Day 22 (docs/STREAMING.md "Day 22: edge truth", U22-3): while the breaker is open, one call this often goes through
# as a trial. A host freeze (a paused container) ends in a connect timeout, and qBittorrent was then taken as down for
# the whole 30 s after it answered again: playback-info said "your NAS is slow to answer" for 29 s too long.
BREAKER_TRIAL_SECONDS = 3.0
# version() answers from memory while qBittorrent has answered anything this recently.
VERSION_FRESH_SECONDS = 60.0
# Day 24 (PT-85, docs/SECURITY.md "Day 24: security"): after a refused login, logins wait 1, 2, 4 … up to this many
# seconds, failing with the refusal meanwhile (a refused login was a POST per /readyz: 1,491 in 5 s).
LOGIN_BACKOFF_MAX = 30.0
# Public trackers added to a magnet that names none (docs/PLAY-NOW.md). The local index (Bitmagnet) finds torrents on
# the DHT, so its magnets carry only xt, dn and xl: qBittorrent then needs its own DHT for the file details and for
# every peer, and production's DHT had 0 nodes (2026-11-21), so such a Play never started. Each of these answered a
# BEP 15 scrape on 2026-11-21 in 0.1-0.6 s and knew seeders for the films Play had failed on (50 for Nightdesk
# 1080p, 922 for Quiet Lodger 1080p on the first). Ordered by how many peers they knew.
PUBLIC_TRACKERS = (
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://open.demonii.com:1337/announce",
    "udp://tracker.qu.ax:6969/announce",
    "udp://tracker.ducks.party:1984/announce",
    "udp://tracker.dler.org:6969/announce",
    "udp://tracker.corpscorp.online:80/announce",
    "udp://tracker.bittor.pw:1337/announce",
    "udp://explodie.org:6969/announce",
)


def with_trackers(uri: str, trackers: tuple[str, ...] = PUBLIC_TRACKERS) -> str:
    """``uri`` with the public trackers appended when it is a magnet that names no tracker at all, else unchanged.

    Only tracker-less magnets: one that names a tracker may belong to a private tracker (its announce URL carries a
    passkey), whose torrents must never be announced elsewhere. A torrent with no tracker can only ever be found
    through the DHT, which private torrents never use. Other parameters (``x.ep``, the Get & play episode marker)
    are kept as they are."""
    if not uri.lower().startswith("magnet:?"):
        return uri
    # Cycle 32 round 2: only a tracker ``canonical_magnet`` would send counts (tr.N too). A magnet whose only trackers
    # are ws/wss (WebTorrent), unparsable or not http/https/udp reaches qBittorrent with none, so it gets the defaults.
    if vetted_trackers(uri):
        return uri
    return uri + "".join(f"&tr={quote(t, safe='')}" for t in trackers)


class QbitError(Exception):
    """Base error for qBittorrent interactions."""


class QbitUnavailable(QbitError):
    """qBittorrent could not be reached or timed out."""


class QbitAuthError(QbitError):
    """Credentials were rejected or the client IP is banned."""


class QbitRequestError(QbitError):
    """qBittorrent rejected the request."""


class QbitTorrentGone(QbitRequestError):
    """The torrent no longer has a piece map on this client."""


class QbitReadOnly(QbitRequestError):
    """A change refused by this client itself (``CLEARSTREAM_QBIT_READONLY``); qBittorrent never saw it."""


READONLY_REFUSAL = "Downloads are turned off on this server. It plays what is already in your library."
# Release channels, a lead decision (docs/ROADMAP.md): beta's agent accounts never change production's qBittorrent.
ACCOUNT_REFUSAL = ("Downloads are turned off for this account on beta. It plays what is already in your library; "
                   "only the owner's account downloads here.")
# The account this request acts for (set by ``deps.session_for``, as MEMBER_VIEW is); work the request starts copies
# it, and work started outside a request never has it.
ACCOUNT: ContextVar[str | None] = ContextVar("qbit_account", default=None)


def _copy(items: list[Any]) -> list[Any]:
    """A list of a shared answer's entries, each entry a copy: one reader adding to a torrent's dict (or sorting the
    list) changes no other reader's, as when each parsed its own. Nested values (a file's ``piece_range``) stay shared:
    nothing here reads them."""
    return [dict(item) if isinstance(item, dict) else item for item in items]


def has_tag(torrent: dict[str, Any], tag: str) -> bool:
    """Does torrents/info's ``tags`` ("a, b") name ``tag``?"""
    return tag in {t.strip() for t in str(torrent.get("tags") or "").split(",")}


def _forced(tag: str | None) -> dict[str, str]:
    """An add's fields that force-start it and give it ``tag`` (day 27b, docs/GET-AND-PLAY.md "Day 27: the partner
    copy, held state and the add's force start"): Play's own add is ``forcedDL`` from qBittorrent's first answer, never
    "queued" first. qBittorrent 5.1.0's torrents/add takes ``forced`` and ``tags``: on the Jetson's real one, such an
    add read ``forcedMetaDL`` with the tag at its first look (3 ms), where setForceStart sent 0.3 s after the add (as
    the first Play ask did) left it ``queuedDL`` until 0.69-1.1 s."""
    return {"forced": "true", "tags": tag} if tag else {}


def normalize_hashes(hashes: list[str]) -> str:
    cleaned = []
    for h in hashes:
        h = h.strip().lower()
        if len(h) not in (40, 64) or not set(h) <= HASH_CHARS:
            raise QbitRequestError(f"invalid torrent hash: {h[:80]!r}")
        cleaned.append(h)
    if not cleaned:
        raise QbitRequestError("no torrent hashes supplied")
    return "|".join(cleaned)


class QbitClient:
    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        *,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
        readonly: bool = False,
        readonly_accounts: str = "",
        allowed_hashes: frozenset[str] | None = None,
        pinned_torrent: Callable[[str], bytes | None] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.readonly = readonly  # CLEARSTREAM_QBIT_READONLY: every change refused here (``_request``)
        self.readonly_accounts = readonly_accounts  # CLEARSTREAM_QBIT_READONLY_ACCOUNTS: a name prefix (beta: beta-)
        # CLEARSTREAM_PUBLIC_DOMAIN_LIST (beta's downloader): every change must name only these info-hashes
        self.allowed_hashes = allowed_hashes
        self.pinned_torrent = pinned_torrent  # with the list: an uploaded .torrent is swapped for the list's own copy
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout, connect=min(timeout, 5.0)),
            transport=transport,
            # qBittorrent's CSRF protection checks Referer/Origin against its host.
            headers={"Referer": self.base_url, "Origin": self.base_url},
            follow_redirects=False,
        )
        self._login_lock = asyncio.Lock()
        self._logged_in = False
        self._legacy_pause_api: bool | None = None
        self._read_cache: dict[tuple, tuple[float, httpx.Response]] = {}
        self._reads: dict[tuple, asyncio.Task[httpx.Response]] = {}
        self._read_generation = 0
        self._read_tasks: set[asyncio.Task[httpx.Response]] = set()
        # PT-68 (docs/SECURITY.md "Day 20: PT-68"): each shared answer's JSON, parsed once for all its readers.
        self._parsed: weakref.WeakKeyDictionary[httpx.Response, Any] = weakref.WeakKeyDictionary()
        self._down_until = 0.0  # monotonic; while in the future, qBittorrent is treated as unreachable
        self._tried_at = 0.0  # monotonic; the breaker's trip or its last trial call (BREAKER_TRIAL_SECONDS)
        self._answered_at = -VERSION_FRESH_SECONDS  # monotonic time of the last response
        # Day 23 (U23-3, docs/BRAND.md "Day 23: web truth"): monotonic time of the last ask that failed or timed out. A
        # frozen qBittorrent fails reads without tripping the breaker; the status says so (routers/system.py).
        self._failed_at = float("-inf")
        self._version: str | None = None
        self._refusals = 0  # refused logins in a row (LOGIN_BACKOFF_MAX)
        self._refused: str | None = None  # the refusal's words
        self._login_after = 0.0  # monotonic; no login is sent before this after a refusal
        # Day-22 review (docs/SECURITY.md "Day 22: security", review fixes): told each full torrent list qBittorrent
        # answers (no category), once per answer however many read it; routers/media.py ``remember_coming``.
        self.on_torrents: Callable[[list[dict[str, Any]]], None] | None = None
        self._heard: Any = None
        # Day 27 (docs/GET-AND-PLAY.md "Day 27: the greedy layer"): torrents carrying this tag (a copy warmed before
        # the press) are left out of every ``torrents()`` answer; only ``tagged`` reads them. None (the default): none.
        self.hidden_tag: str | None = None

    def _check_breaker(self) -> bool:
        """Raise while the breaker is open, except for one trial call every BREAKER_TRIAL_SECONDS (True: this one)."""
        now = time.monotonic()
        if now < self._down_until:
            if now - self._tried_at < BREAKER_TRIAL_SECONDS:
                raise QbitUnavailable("qBittorrent is not responding; trying again shortly")
            self._tried_at = now
            return True
        return False

    def _trip(self, exc: httpx.HTTPError) -> None:
        self._failed_at = time.monotonic()
        # Only a failed connection says qBittorrent is down. A slow answer from a running one does not.
        if isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout):
            self._down_until = self._tried_at = time.monotonic()
            self._down_until += BREAKER_SECONDS
            self._version = None

    async def aclose(self) -> None:
        tasks = list(self._read_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self._client.aclose()

    def forget_reads(self) -> None:
        """The next read asks qBittorrent afresh (day 37 round 4: a placement's name check, never the shared second
        from before another's add). Reads already in flight finish for their own callers only."""
        self._read_generation += 1
        self._read_cache.clear()
        self._reads.clear()

    async def _read(self, path: str, params: dict[str, str] | None = None) -> httpx.Response:
        """One second of raw upstream data, shared before account-specific enrichment. A read of one download (a
        ``hash``: its files, its properties) is shared within the asking account only (``ACCOUNT``; day 27, as
        ``watch.keep_look``): another's within the second told B that someone was looking at that download."""
        whose = ACCOUNT.get() if params and "hash" in params else None
        key = (path, tuple(sorted((params or {}).items())), whose)
        cached = self._read_cache.get(key)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        if key not in self._reads:
            generation = self._read_generation

            async def fetch() -> httpx.Response:
                response = await self._request("GET", path, params=params)
                if generation == self._read_generation:
                    if len(self._read_cache) >= 128:
                        self._read_cache.pop(next(iter(self._read_cache)))
                    self._read_cache[key] = (time.monotonic() + 1, response)
                return response

            task = asyncio.create_task(fetch())
            self._reads[key] = task
            self._read_tasks.add(task)

            def done(completed: asyncio.Task[httpx.Response]) -> None:
                self._read_tasks.discard(completed)
                if self._reads.get(key) is completed:
                    self._reads.pop(key, None)
                if not completed.cancelled():
                    completed.exception()

            task.add_done_callback(done)
        return await asyncio.shield(self._reads[key])

    async def _read_json(self, path: str, params: dict[str, str] | None = None) -> Any:
        """``_read``'s answer as JSON, parsed once per answer however many read it within its second (pentest PT-68:
        every metadata guard re-parsed the same list). Callers get copies (``_copy``), never the shared objects."""
        response = await self._read(path, params)
        if response not in self._parsed:
            self._parsed[response] = response.json()
        return self._parsed[response]

    async def login(self, *, trial: bool = False) -> None:
        async with self._login_lock:
            if not trial:  # (a breaker's trial call logs in as its own part)
                self._check_breaker()  # callers queued behind a failed login fail fast too
            if self._refused is not None and time.monotonic() < self._login_after:
                raise QbitAuthError(self._refused)
            try:
                resp = await self._client.post(
                    "/api/v2/auth/login", data={"username": self.username, "password": self.password}
                )
            except httpx.TimeoutException as exc:
                self._trip(exc)
                raise QbitUnavailable("qBittorrent login timed out") from exc
            except httpx.HTTPError as exc:
                self._trip(exc)
                raise QbitUnavailable(f"qBittorrent unreachable: {exc.__class__.__name__}") from exc
            self._down_until, self._answered_at = 0.0, time.monotonic()
            if resp.status_code != 200 or resp.text.strip() != "Ok.":
                self._refused = ("qBittorrent banned this client IP after failed logins" if resp.status_code == 403
                                 else "qBittorrent rejected the configured credentials")
                self._login_after = time.monotonic() + min(LOGIN_BACKOFF_MAX, 2.0 ** self._refusals)
                self._refusals += 1
                raise QbitAuthError(self._refused)
            self._refusals, self._refused = 0, None
            self._logged_in = True
            log.info("qbittorrent login ok")

    async def _request(self, method: str, path: str, *, retry: bool = True, **kwargs: Any) -> httpx.Response:
        if method != "GET":  # (the login posts on its own, not through here)
            if self.readonly:
                raise QbitReadOnly(READONLY_REFUSAL)
            if self.allowed_hashes is not None:  # beta's own downloader: the list decides, for every account
                try:
                    refuse_unless_listed(path, kwargs.get("data"), kwargs.get("files"), self.allowed_hashes)
                    if self.pinned_torrent is not None and kwargs.get("files"):
                        kwargs = {**kwargs, "files": pin_uploads(kwargs["files"], self.pinned_torrent)}
                    if self.pinned_torrent is not None and (kwargs.get("data") or {}).get("urls"):
                        data = {**kwargs["data"], "urls": pin_magnet_trackers(kwargs["data"]["urls"], PUBLIC_TRACKERS)}
                        kwargs = {**kwargs, "data": data}
                except Refused as exc:
                    log.warning("qbittorrent change refused: not on the public-domain list", extra={"why": str(exc)})
                    raise QbitReadOnly(PUBLIC_DOMAIN_REFUSAL) from exc
            account = ACCOUNT.get()
            if self.readonly_accounts and account and account.startswith(self.readonly_accounts):
                raise QbitReadOnly(ACCOUNT_REFUSAL)
        trial = self._check_breaker()
        if not self._logged_in:
            await self.login(trial=trial)
        try:
            resp = await self._client.request(method, path, **kwargs)
        except httpx.TimeoutException as exc:
            self._trip(exc)
            raise QbitUnavailable(f"qBittorrent request timed out: {path}") from exc
        except httpx.HTTPError as exc:
            self._trip(exc)
            raise QbitUnavailable(f"qBittorrent unreachable: {exc.__class__.__name__}") from exc
        self._down_until, self._answered_at = 0.0, time.monotonic()
        if resp.status_code == 403 and retry:
            # Session cookie expired or qBittorrent restarted: log in again once.
            self._logged_in, self._version = False, None
            return await self._request(method, path, retry=False, **kwargs)
        if resp.status_code == 403:
            raise QbitAuthError("qBittorrent session rejected")
        if resp.status_code == 404:
            if path == "/api/v2/torrents/pieceStates":
                # EngineRouter retries a "not found" on the new holder after hand-over.
                raise QbitTorrentGone("torrent not found: pieceStates")
            raise QbitRequestError(f"endpoint not found: {path}")
        if resp.status_code == 415:
            raise QbitRequestError("qBittorrent rejected the torrent file as invalid")
        if resp.status_code >= 400:
            raise QbitRequestError(f"qBittorrent returned HTTP {resp.status_code}")
        if method != "GET":
            self._read_generation += 1
            self._read_cache.clear()
            # Old reads may finish for their existing consumers, but cannot fill the new cache.
            self._reads.clear()
        return resp

    # --- read operations ---
    async def version(self) -> str:
        """qBittorrent's version, also used as a liveness check: remembered while qBittorrent keeps
        answering other calls, asked again after a quiet minute, a re-login, a failed connection or (day 23) any ask
        that failed since the last answer."""
        # (No breaker check of its own: a trip forgets the version, so `_request` checks it, trial included.)
        if (self._version is not None and self._failed_at < self._answered_at
                and time.monotonic() - self._answered_at < VERSION_FRESH_SECONDS):
            return self._version
        self._version = (await self._request("GET", "/api/v2/app/version")).text.strip()
        return self._version

    async def torrents(self, category: str | None = None) -> list[dict[str, Any]]:
        params = {"category": category} if category else {}
        data = await self._read_json("/api/v2/torrents/info", params)
        answer = _copy(data) if isinstance(data, list) else []
        if self.hidden_tag is not None:
            answer = [t for t in answer if not (isinstance(t, dict) and has_tag(t, self.hidden_tag))]
        if not params and isinstance(data, list) and data is not self._heard and self.on_torrents is not None:
            self._heard = data
            try:
                self.on_torrents(answer)
            except Exception as exc:  # noqa: BLE001 - a listener's error is never this read's
                log.warning("torrent list listener failed", extra={"error": repr(exc)[:200]})
        return answer

    async def tagged(self, tag: str, *, fresh: bool = False) -> list[dict[str, Any]]:
        """The torrents carrying ``tag``, ``hidden_tag`` or not: the same shared read as ``torrents()``, or with
        ``fresh`` an ask of its own (a wait for a change qBittorrent makes in the background, never the 1 s cache)."""
        data = ((await self._request("GET", "/api/v2/torrents/info")).json() if fresh
                else await self._read_json("/api/v2/torrents/info", {}))
        return [dict(t) for t in data if isinstance(t, dict) and has_tag(t, tag)] if isinstance(data, list) else []

    async def files(self, info_hash: str) -> list[dict[str, Any]]:
        # Shared like torrents(): one availability check asks for the same torrent's files more than once.
        data = await self._read_json("/api/v2/torrents/files", {"hash": info_hash})
        return _copy(data) if isinstance(data, list) else []

    async def properties(self, info_hash: str) -> dict[str, Any]:
        data = await self._read_json("/api/v2/torrents/properties", {"hash": info_hash})
        return dict(data) if isinstance(data, dict) else {}

    async def piece_states(self, info_hash: str) -> list[int]:
        """Per piece: 0 not downloaded, 1 downloading, 2 downloaded."""
        data = (await self._request("GET", "/api/v2/torrents/pieceStates", params={"hash": info_hash})).json()
        return [int(x) for x in data] if isinstance(data, list) else []

    async def transfer_info(self) -> dict[str, Any]:
        data = await self._read_json("/api/v2/transfer/info")
        return dict(data) if isinstance(data, dict) else {}

    async def free_space(self) -> int | None:
        """qBittorrent's own ``free_space_on_disk`` (its save path's volume, which may not be the app's downloads
        folder): from the full sync answer, so only the disk guard asks, and only near the floor or after a new
        error (day 31, app/diskguard.py). None when it doesn't say."""
        data = await self._read_json("/api/v2/sync/maindata", {"rid": "0"})
        value = (data.get("server_state") or {}).get("free_space_on_disk") if isinstance(data, dict) else None
        return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else None

    async def preferences(self) -> dict[str, Any]:
        """qBittorrent's settings (``app/preferences``), asked fresh: only the admin command reads them."""
        data = (await self._request("GET", "/api/v2/app/preferences")).json()
        return dict(data) if isinstance(data, dict) else {}

    # --- mutations ---
    async def set_preferences(self, changes: dict[str, Any]) -> None:
        """Change only the given qBittorrent settings (``app/setPreferences``); the rest stay as they are."""
        await self._request("POST", "/api/v2/app/setPreferences", data={"json": json.dumps(changes)})

    async def add_magnet(self, uri: str, *, save_path: str, category: str, trackers: bool = False,
                         top: bool = False, forced: str | None = None) -> None:
        """``trackers``: a magnet naming no tracker gets PUBLIC_TRACKERS (``with_trackers``); for links from an index,
        not for magnets someone pasted. ``top``: start at the front of qBittorrent's queue; ``forced``: force-started
        and given this tag in the add itself (see ``_add``)."""
        await self._add({"urls": with_trackers(uri) if trackers else uri, "savepath": save_path,
                         "category": category, **_forced(forced)}, top=top)

    async def add_torrent_file(self, filename: str, content: bytes, *, save_path: str, category: str,
                               top: bool = False, forced: str | None = None) -> None:
        await self._add(
            {"savepath": save_path, "category": category, **_forced(forced)},
            files={"torrents": (filename, content, "application/x-bittorrent")},
            top=top,
        )

    async def add_tagged(self, link: str | bytes, *, tags: str, save_path: str, category: str,
                         stopped: bool = False) -> None:
        """qBittorrent's own add (not the engines' interface) carrying ``tags`` from the add itself, so no answer ever
        lists the torrent without them: the greedy layer's warm (app/greedy.py), at the queue's back. ``link``: an
        index's magnet (given PUBLIC_TRACKERS, as ``add_magnet(trackers=True)``) or a .torrent's bytes. ``stopped``:
        added stopped (5.x ``stopped``, 4.x ``paused``), so it never takes one of the queue's download slots before
        its caller force-starts it."""
        extra = {"stopped": "true", "paused": "true"} if stopped else {}
        if isinstance(link, bytes):
            await self._add({"savepath": save_path, "category": category, **extra},
                            files={"torrents": ("warm.torrent", link, "application/x-bittorrent")}, tags=tags)
        else:
            await self._add({"urls": with_trackers(link), "savepath": save_path, "category": category, **extra},
                            tags=tags)

    async def _add(self, data: dict[str, str], files: dict[str, Any] | None = None, *, top: bool = False,
                   tags: str | None = None) -> None:
        # Cycle 32, PT-96: the one place every add goes through (the API's, Get & play, ready-ahead, Follow, a warm and
        # the engine's, which is this class's subclass): a magnet is never passed on as the caller wrote it, but rebuilt
        # from the info-hash that was checked (``canonical_magnet``), so what libtorrent adds is what the app guarded.
        if "urls" in data:
            try:
                data = {**data, "urls": canonical_magnet(data["urls"])}
            except InvalidTorrentError as exc:
                raise QbitRequestError(f"refused a magnet that is not a plain info-hash link: {exc}") from exc
        # Download in order, header/index pieces first, so a file is readable from the start as it fills in.
        data = {**data, "sequentialDownload": "true", "firstLastPiecePrio": "true"}
        if tags:
            data["tags"] = tags
        if top:
            # Front of the queue in the add itself (qBittorrent 5.1's own add form sends it; unknown to a version, it
            # is ignored). topPrio sent after the add can miss: qBittorrent adds a magnet asynchronously, and topPrio
            # ignores a hash it doesn't list yet, so with queueing on and every slot taken (production: 3 active
            # downloads at most), what someone pressed Play on could wait "Waiting to start" behind fetched-ahead ones.
            data["addToTopOfQueue"] = "true"
        resp = await self._request("POST", "/api/v2/torrents/add", data=data, files=files)
        if resp.text.strip().lower().startswith("fails"):
            raise QbitRequestError("qBittorrent refused to add the torrent (duplicate or invalid)")

    async def pause(self, hashes: list[str]) -> None:
        await self._pause_resume(hashes, pause=True)

    async def resume(self, hashes: list[str]) -> None:
        await self._pause_resume(hashes, pause=False)

    async def _pause_resume(self, hashes: list[str], *, pause: bool) -> None:
        joined = normalize_hashes(hashes)
        modern, legacy = ("stop", "pause") if pause else ("start", "resume")
        if self._legacy_pause_api is not True:
            try:
                await self._request("POST", f"/api/v2/torrents/{modern}", data={"hashes": joined})
                self._legacy_pause_api = False
                return
            except QbitRequestError as exc:
                if "not found" not in str(exc):
                    raise
                self._legacy_pause_api = True  # qBittorrent < 5.0
        await self._request("POST", f"/api/v2/torrents/{legacy}", data={"hashes": joined})

    async def top_priority(self, hashes: list[str]) -> None:
        """Move to the front of qBittorrent's download queue. Best effort: qBittorrent answers 409 when
        queueing is disabled, and then nothing waits in a queue anyway."""
        with contextlib.suppress(QbitError):
            await self._request("POST", "/api/v2/torrents/topPrio", data={"hashes": normalize_hashes(hashes)})

    async def force_start(self, hashes: list[str], value: bool = True) -> None:
        """qBittorrent's per-torrent "Force start" (``forcedDL``): downloads outside the queue's active slots, so it
        neither waits for one nor takes one from another download (day 27, docs/GET-AND-PLAY.md). Not a setting."""
        await self._request("POST", "/api/v2/torrents/setForceStart",
                            data={"hashes": normalize_hashes(hashes), "value": "true" if value else "false"})

    async def add_tags(self, hashes: list[str], tags: str) -> None:
        await self._request("POST", "/api/v2/torrents/addTags",
                            data={"hashes": normalize_hashes(hashes), "tags": tags})

    async def remove_tags(self, hashes: list[str], tags: str) -> None:
        await self._request("POST", "/api/v2/torrents/removeTags",
                            data={"hashes": normalize_hashes(hashes), "tags": tags})

    async def set_location(self, hashes: list[str], location: str) -> None:
        """Move these torrents' data to ``location`` (qBittorrent moves it in the background; a rename on one disk)."""
        try:
            await self._request("POST", "/api/v2/torrents/setLocation",
                                data={"hashes": normalize_hashes(hashes), "location": location})
        except QbitUnavailable:
            # The move may have started. A pre-move read (including one still in flight) must not
            # convince immediate reconciliation that the file is staying in its old location.
            self.forget_reads()
            raise

    async def set_download_limit(self, hashes: list[str], limit: int) -> None:
        """Per-torrent download limit in bytes per second; 0 lifts it."""
        await self._request("POST", "/api/v2/torrents/setDownloadLimit",
                            data={"hashes": normalize_hashes(hashes), "limit": str(max(0, int(limit)))})

    async def set_file_priority(self, info_hash: str, file_ids: list[int], priority: int) -> None:
        """Download priority of files in one torrent: 0 skips a file, 1 normal, 6 high, 7 maximal. Get & play
        uses it to fetch one episode out of a season pack (docs/GET-AND-PLAY.md)."""
        if priority not in (0, 1, 6, 7):
            raise QbitRequestError(f"invalid file priority: {priority!r}")
        if not file_ids:
            return
        ids = "|".join(str(int(i)) for i in sorted(set(file_ids)))
        await self._request(
            "POST",
            "/api/v2/torrents/filePrio",
            data={"hash": normalize_hashes([info_hash]), "id": ids, "priority": str(priority)},
        )

    async def toggle_first_last_piece_prio(self, hashes: list[str]) -> None:
        """Flip "first and last pieces first" (torrents/info's ``f_l_piece_prio``) for these torrents."""
        await self._request(
            "POST", "/api/v2/torrents/toggleFirstLastPiecePrio", data={"hashes": normalize_hashes(hashes)}
        )

    async def focus(self, info_hash: str, *, file: int, index: list[tuple[int, int]] | None, need: int, position: int,
                    bitrate: int | None = None, playing: bool = False,
                    seek_index: list[tuple[int, int]] | None = None,
                    positions: list[int] | None = None) -> None:
        """The play-position window (app/engine.py ``TorrentEngine.focus``). qBittorrent has no piece deadlines: its
        sequential, first-and-last-pieces-first download is its only approximation, so this does nothing."""

    async def delete(self, hashes: list[str], *, delete_files: bool) -> None:
        await self._request(
            "POST",
            "/api/v2/torrents/delete",
            data={"hashes": normalize_hashes(hashes), "deleteFiles": "true" if delete_files else "false"},
        )
