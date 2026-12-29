"""Administrator-configured Torznab indexes and magnet catalogs."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import json
import logging
import os
import re
import tempfile
import time
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import date
from email.utils import parsedate_to_datetime
from pathlib import Path
from secrets import token_urlsafe
from typing import Any
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

import httpx
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator

from app import family
from app.providers.base import Provider, ProviderError, RightsProvenance, SearchPage, SearchResult
from app.releases import _clean_name, normalize, parse_quality
from app.torrentfile import InvalidTorrentError, validate_magnet

log = logging.getLogger(__name__)

RESOLVED_TTL = 600.0  # seconds a resolved download link stays reusable
RESOLVED_MAX = 64  # the server's own (Follow, ready-ahead)
REFS_KEPT = 1000  # the server's own download tokens
# Day 27 (docs/SECURITY.md "Day 27: the manifest's debt"): a token is its searcher's (ASKING when it was made), and each
# member's tokens and their resolutions are kept in its own budget: B's searches pushed A's out, so A's Play waited for
# the indexer again, or found its result expired.
RESOLVED_MEMBER = 16
# Review: as many tokens as a member's cached lookups hold (watch.MEMBER_ENTRIES lookups of up to 300 matches: two
# IMDb pages and a name query of 100). At 400, a row of hover prefetches expired the tokens of the poster then opened
# from the cache, so its Get & play found every copy "Search result expired". About 100 bytes each.
REFS_MEMBER = 5000
# Longest wait for a typed search (/api/search). A source's own longer budget (up to 180 s, for challenge
# solving) still applies to release lookups, which answer in stages; nobody waits 130 s at a search box.
SEARCH_SECONDS = 20.0
# Day 34 (docs/STREAMING.md "Day 34: search in 2 s"): a typed search answers this long after the first indexer with
# results, instead of waiting for the slowest one (1337x took 9-20 s of every 14-20 s search). An indexer still
# answering then runs on, up to SEARCH_SECONDS, and its answer is kept LATE_SECONDS for the same search again.
SEARCH_GRACE = 2.0
# Only extend the typed-search grace while no usable match has arrived.
# The limit runs from the start of the request (docs/notes/search/typed-grace.md).
WAIT_FOR = {"1337x": 6.0}
LATE_SECONDS = 300.0
LATE_KEPT = 64  # the server's own typed searches' member answers
LATE_MEMBER = 16  # each member's own (PT-88b)
# At most this many answers outlive their search per indexer, server-wide: a burst of different searches must not
# leave one slow indexer's fetches queued at the aggregate, where each holds a permit every source needs (the lead,
# day 34, from the review of Rackett #22). One more is stopped at the grace instead, as before day 34.
LATE_PER_INDEXER = 1


class SourceTimeout(ProviderError):
    """The source or indexer did not answer within its budget: "slow" in health, not "failed"."""


class CatalogConfig(BaseModel):
    id: str = Field(pattern=r"^catalog_[a-z0-9_]{1,40}$")
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(default="", max_length=2048)
    api_key: SecretStr = SecretStr("")
    timeout_seconds: float | None = Field(default=None, ge=1, le=180)
    magnets: list[str] = Field(default_factory=list, max_length=5000)

    @model_validator(mode="after")
    def one_input(self) -> CatalogConfig:
        if bool(self.url) == bool(self.magnets):
            raise ValueError("Provide either a Torznab endpoint or a nonempty magnet list")
        return self

    @field_validator("url")
    @classmethod
    def valid_url(cls, value: str) -> str:
        if value:
            p = urlsplit(value)
            if p.scheme not in {"http", "https"} or not p.hostname or p.username or p.password or p.query or p.fragment:
                raise ValueError("Use the Torznab API endpoint without credentials, query parameters or fragment")
        return value

    @field_validator("magnets")
    @classmethod
    def valid_magnets(cls, values: list[str]) -> list[str]:
        for value in values:
            if len(value) > 8192:
                raise ValueError("Magnet link is too long")
            validate_magnet(value)
        return list(dict.fromkeys(values))


def load_catalogs(path: Path) -> list[CatalogConfig]:
    if not path.exists():
        return []
    return [CatalogConfig.model_validate(c) for c in json.loads(path.read_text())]


def save_catalogs(path: Path, configs: list[CatalogConfig]) -> None:
    # API keys stay server-side; atomic replacement preserves a working file on write failure.
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".catalogs-")
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump([dict(c.model_dump(mode="json"), api_key=c.api_key.get_secret_value()) for c in configs], stream)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@dataclass(frozen=True)
class SubIndexer:
    """One indexer behind a Jackett-style aggregate endpoint, with the Torznab modes it accepts."""

    id: str
    name: str
    modes: dict[str, set[str]] = field(default_factory=dict)  # "movie-search" -> {"q", "imdbid"}
    categories: frozenset[int] = frozenset()

    def supports(self, mode: str, *params: str) -> bool:
        allowed = self.modes.get(mode)
        return allowed is not None and all(p in allowed for p in params)

    def covers(self, group: int) -> bool:
        """Does this indexer publish anything in a Torznab top-level group (2000 movies, 5000 TV)?"""
        return not self.categories or any(c // 1000 == group // 1000 for c in self.categories)

    def anime_only(self) -> bool:
        tv = {c for c in self.categories if c // 1000 == 5}
        return bool(tv) and tv <= {5070}


INDEXERS_TTL = 900
INDEXERS_RETRY = 60
HEALTH_WINDOW = 1800.0  # outcomes this much older than a source's newest one no longer describe it
# One slow or failed search turned a source red and back 20 s later (live audit round 2). An outage now takes
# OUTAGE_STREAK bad outcomes in a row, or more than half of at least OUTAGE_SAMPLE recent ones. A timeout is
# "slow" (bad for the streak, but reported as slow, not failed); an answer slower than SLOW_SECONDS is "slow" too.
HEALTH_KEPT = 10
OUTAGE_STREAK = 3
DORMANT_RETRY = 60.0  # seconds a local index that never answered is skipped before it is tried again (day 32)
OUTAGE_SAMPLE = 4
SLOW_SECONDS = 10.0
TIMED_OUT = "Took too long to answer. Check again later."
# Day 8 (docs/PERFORMANCE.md "Day 8: server"): how long each source and each indexer behind an aggregate took to
# answer, so the 20 s caps (``SEARCH_SECONDS``, watch.PUBLIC_SECONDS) can be tuned with data. The newest TIMES_KEPT
# per key, in memory, and one "indexer answered" log line per query (the durable record, in ``docker logs``).
TIMES_KEPT = 50
_AGGREGATE = re.compile(r"(/indexers/|/torznab/)all(/|$)")


class CatalogProvider(Provider):
    kind = "catalog"
    local = False  # the NAS's own index (LocalIndexProvider): asked first, public sources only top it up
    slow_seconds = SLOW_SECONDS  # an answer slower than this is "slow" in health
    discovery_only = False
    allows_magnets = True
    media_types = ["video", "audio", "text", "software", "image", "other"]  # noqa: RUF012
    description = "Administrator catalog; downloads start only when explicitly requested."
    allowed_torrent_hosts: set[str] = set()  # noqa: RUF012

    def __init__(self, http: httpx.AsyncClient, config: CatalogConfig) -> None:
        super().__init__(http)
        # Day 34: typed searches' member queries by (ASKING, indexer, query, share) -> [asked at, job, kept]: kept, it
        # outlived its search's grace and answers the same search again (LATE_SECONDS). Per member (PT-88b).
        self._typed: OrderedDict[tuple[Any, ...], list[Any]] = OrderedDict()
        # Whose (the ASKING member; None: the server's) -> its tokens -> their indexer links, oldest first (day 27).
        self.download_refs: dict[str | None, OrderedDict[str, str]] = {}
        # Resolved downloads, so pressing Play does not wait on the indexer: whose -> token -> (fetched at, task).
        self._resolved: dict[str | None, OrderedDict[str, tuple[float, asyncio.Task[bytes | str]]]] = {}
        self.config = config
        self._indexers: tuple[float, list[SubIndexer]] | None = None
        # Health for Connections and the header badge: recent outcomes of the whole source (key "") and of each
        # indexer behind an aggregate (title lookups and typed searches query them one by one), newest last, as
        # (when, "ok" | "slow" | "failed", error). In memory: after a restart the source is "Not checked since
        # restart" (``started_at``). A magnet list has nothing to reach, so it is healthy from the start.
        self.outcomes: dict[str, deque[tuple[float, str, str | None]]] = {}
        # Answer times (day 8), per key as for ``outcomes``: (when, seconds, how it ended: "answered", "failed",
        # "timeout", or "cut" when the caller stopped waiting, at its cap; then the seconds are how long it waited).
        self.times: dict[str, deque[tuple[float, float, str]]] = {}
        self.started_at = time.time()
        self.id, self.name, self.homepage = config.id, config.name, ""
        self.rights = RightsProvenance(
            license_name="Rights not verified",
            statement="Catalog metadata does not establish download or redistribution rights.",
            evidence_url="https://en.wikipedia.org/wiki/BitTorrent",
            reviewed_by="Administrator",
            reviewed_on=date.today(),
        )

    def result(self, title: str, identity: str, **kwargs: Any) -> SearchResult:
        return SearchResult(
            id=hashlib.sha256(identity.encode()).hexdigest(),
            provider=self.id,
            provider_name=self.name,
            title=title[:500],
            license_name="Rights not verified",
            license_caveat=self.rights.statement,
            discovery_only=False,
            **kwargs,
        )

    def item_magnet(self, attrs: dict[str | None, str], item: ET.Element) -> str | None:
        candidates = [attrs.get("magneturl", ""), item.findtext("link") or ""]
        if attrs.get("infohash"):
            candidates.append("magnet:?xt=urn:btih:" + attrs["infohash"])
        for value in candidates:
            try:
                validate_magnet(value)
                return value
            except InvalidTorrentError:
                continue
        return None

    def item_torrent(self, item: ET.Element) -> str | None:
        enclosure = item.find("enclosure")
        url = enclosure.get("url", "") if enclosure is not None else item.findtext("link") or ""
        try:
            endpoint, target = urlsplit(self.config.url), urlsplit(url)
        except ValueError:  # day 32 fuzz: one item's "https://[x" ("Invalid IPv6 URL") crashed the whole search
            return None  # the item still shows by its magnet; no per-item log line (a feed can hold hundreds)
        if (target.scheme, target.netloc) != (endpoint.scheme, endpoint.netloc) or target.username:
            return None
        return url

    def register_download(self, url: str | None) -> str | None:
        """Exchange an observed same-origin indexer link for an opaque, bounded download token."""
        if not url:
            return None
        token = "catalog:" + token_urlsafe(24)
        whose = ASKING.get()
        refs = self.download_refs.setdefault(whose, OrderedDict())
        refs[token] = url
        while len(refs) > (REFS_KEPT if whose is None else REFS_MEMBER):
            refs.popitem(last=False)
        return token

    def _whose(self, token: str) -> tuple[str | None, str] | None:
        """(whose, indexer link) of a live token; None once it expired."""
        return next(((whose, refs[token]) for whose, refs in self.download_refs.items() if token in refs), None)

    async def fetch_torrent(self, token: str, limit: int) -> bytes | str:
        """The result's .torrent or magnet. Reuses a resolution started by ``warm_torrent``."""
        ref = self._whose(token)
        resolved = self._resolved.setdefault(None if ref is None else ref[0], OrderedDict())
        entry = resolved.get(token)
        if entry is None or time.monotonic() - entry[0] > RESOLVED_TTL:
            entry = (time.monotonic(), asyncio.ensure_future(self._fetch_torrent(token, limit)))
            resolved[token] = entry
            while len(resolved) > (RESOLVED_MAX if ref is None or ref[0] is None else RESOLVED_MEMBER):
                resolved.popitem(last=False)
        try:
            return await asyncio.shield(entry[1])
        except BaseException:
            if resolved.get(token) is entry and entry[1].done():
                del resolved[token]  # a failure is retried by the next request
            raise

    def link_state(self, token: str) -> str | None:
        """#336: "ready" when the result's link is resolved and reusable (an add needs no indexer wait), "pending"
        while a resolution runs, None when neither (never fetched, failed, expired). Starts nothing."""
        ref = self._whose(token)
        entry = self._resolved.get(None if ref is None else ref[0], {}).get(token)
        if entry is None or time.monotonic() - entry[0] > RESOLVED_TTL:
            return None
        task = entry[1]
        if not task.done():
            return "pending"
        return None if task.cancelled() or task.exception() is not None else "ready"

    async def warm_torrent(self, token: str, limit: int) -> None:
        """Resolve a result ahead of the request to add it. Fetches only the link, never content."""
        if self._whose(token) is None:
            raise ProviderError("Search result expired; search again before downloading")
        with contextlib.suppress(ProviderError):  # the real request reports the error
            await self.fetch_torrent(token, limit)

    async def _fetch_torrent(self, token: str, limit: int) -> bytes | str:
        ref = self._whose(token)
        if ref is None:
            raise ProviderError("Search result expired; search again before downloading")
        url = ref[1]
        # Only observed same-origin links are eligible. A magnet redirect is data;
        # never follow an HTTP redirect or request the magnet over the network.
        try:
            async with self.http.stream(
                "GET", url, follow_redirects=False, timeout=self.config.timeout_seconds or self.http.timeout
            ) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    magnet: str = response.headers.get("location", "")
                    try:
                        if len(magnet) > 8192:
                            raise InvalidTorrentError("Magnet is too long")
                        validate_magnet(magnet)
                    except InvalidTorrentError as exc:
                        raise ProviderError("Indexer returned an unsupported download redirect") from exc
                    return magnet
                if response.status_code != 200:
                    raise ProviderError(f"Indexer download returned HTTP {response.status_code}")
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > limit:
                        raise ProviderError("Torrent file is too large")
                return bytes(content)
        except httpx.HTTPError as exc:
            raise ProviderError("Could not retrieve torrent from indexer") from exc

    def indexer_url(self, indexer: str | None) -> str:
        """Endpoint for one indexer behind a Jackett-style ``/indexers/all/`` aggregate (same origin)."""
        if not indexer:
            return self.config.url
        return _AGGREGATE.sub(lambda m: f"{m.group(1)}{indexer}{m.group(2)}", self.config.url, count=1)

    async def indexers(self) -> list[SubIndexer]:
        """Indexers behind an aggregate endpoint (``t=indexers``, as Jackett and Rackett publish), cached.

        Empty for plain Torznab endpoints, so callers fall back to the single configured URL."""
        if not self.config.url or not _AGGREGATE.search(self.config.url):
            return []
        if self._indexers and self._indexers[0] > time.time():
            return self._indexers[1]
        found: list[SubIndexer] = []
        try:
            request = {"t": "indexers", "configured": "true", "apikey": self.config.api_key.get_secret_value()}
            response = await self.http.get(self.config.url, params=request, follow_redirects=False, timeout=15)
            content = response.content[: 4 * 1024 * 1024]
            # Day 31 (the fuzzer): no NUL either, as ``_torznab_query`` refuses. In UTF-16 or UTF-32 "<!DOCTYPE" has
            # NULs between its letters, so the checks below passed it and expat expanded the document's entities.
            if (
                response.status_code == 200
                and b"\x00" not in content
                and b"<!ENTITY" not in content.upper()
                and b"<!DOCTYPE" not in content.upper()
            ):
                root = ET.fromstring(content)  # noqa: S314 - DTD/entities rejected above; bounded response
                for node in root.findall("indexer") if root.tag == "indexers" else []:
                    identity = (node.get("id") or "").strip()
                    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", identity) or node.get("configured") == "false":
                        continue
                    modes = {
                        m.tag: {p.strip() for p in (m.get("supportedParams") or "").split(",") if p.strip()}
                        for m in node.findall("./caps/searching/*")
                        if m.get("available") != "no"
                    }
                    cats = {
                        int(c.get("id"))
                        for c in node.findall("./caps/categories/category")
                        if (c.get("id") or "").isdigit()
                    }
                    found.append(
                        SubIndexer(identity, (node.findtext("title") or identity)[:120], modes, frozenset(cats))
                    )
        except (httpx.HTTPError, ET.ParseError, ValueError, LookupError):
            found = []
        self._indexers = (time.time() + (INDEXERS_TTL if found else INDEXERS_RETRY), found)
        return found

    async def _torznab(
        self, params: dict[str, str], limit: int, timeout: float | None = None, indexer: str | None = None,
        cap: float | None = None,
    ) -> tuple[list[tuple[SearchResult, str | None]], int]:
        """Query the Torznab endpoint and remember how the whole source fared (one indexer behind an aggregate
        failing says nothing about the source). ``cap`` bounds the wait even below the source's own budget."""
        started = time.monotonic()
        ended = "failed"
        try:
            found = await self._torznab_query(params, limit, timeout, indexer, cap)
            ended = "answered"
        except asyncio.CancelledError:  # the caller's cap came first (the release top-up, a typed search's members)
            ended = "cut"
            raise
        except SourceTimeout as exc:
            ended = "timeout"
            self.record(indexer or "", "slow", str(exc))
            raise
        except ProviderError as exc:
            ended = "failed"
            self.record(indexer or "", "failed", str(exc))
            raise
        finally:
            self.timed(indexer or "", time.monotonic() - started, ended,
                       results=len(found[0]) if ended == "answered" else None)
        self.record(indexer or "", "slow" if time.monotonic() - started > self.slow_seconds else "ok", None)
        return found

    def timed(self, key: str, seconds: float, ended: str, *, results: int | None = None) -> None:
        """Remember (and log) how long one query of the source (key "") or of one indexer behind it took."""
        self.times.setdefault(key, deque(maxlen=TIMES_KEPT)).append((time.time(), seconds, ended))
        log.info("indexer answered", extra={"source": self.id, "indexer": key or None, "seconds": round(seconds, 2),
                                            "ended": ended, "results": results})

    def answer_times(self) -> list[dict[str, Any]]:
        """Each key's recent answer times (``times``, the newest TIMES_KEPT within HEALTH_WINDOW of its newest):
        how many queries, how many answered, their median, 90th percentile and slowest answer, and how many were
        timed out or cut at a cap (those only say "longer than it waited", ``waited_s``: the longest such wait).
        Keyed by the indexer's name ("" is the source itself), slowest median first."""
        names = {i.id: i.name for i in (self._indexers[1] if self._indexers else [])}
        rows = []
        for key, kept in list(self.times.items()):
            history = list(kept)
            if not history:
                continue
            newest = history[-1][0]
            history = [h for h in history if h[0] >= newest - HEALTH_WINDOW]
            answered = sorted(s for _, s, ended in history if ended == "answered")
            unanswered = [s for _, s, ended in history if ended in ("timeout", "cut")]

            def at(share: float, values: list[float] = answered) -> float | None:
                return round(values[min(len(values) - 1, int(share * len(values)))], 2) if values else None

            rows.append({"indexer": names.get(key, key), "queries": len(history), "answered": len(answered),
                         "median_s": at(0.5), "p90_s": at(0.9), "max_s": at(1.0),
                         "unanswered": len(unanswered), "waited_s": round(max(unanswered), 2) if unanswered else None,
                         "failed": sum(ended == "failed" for _, _, ended in history), "checked_at": newest})
        return sorted(rows, key=lambda r: -(r["median_s"] or 0))

    def record(self, key: str, outcome: str, error: str | None, at: float | None = None) -> None:
        """Remember one outcome of the whole source (key "") or of one indexer behind it."""
        self.outcomes.setdefault(key, deque(maxlen=HEALTH_KEPT)).append((at or time.time(), outcome, error))

    @staticmethod
    def _status(history: list[tuple[float, str, str | None]]) -> str:
        """"ok", "slow", "failing" (recent failures, not yet an outage) or "down" for one key's recent outcomes."""
        bad = [kind != "ok" and not (kind == "slow" and error is None) for _, kind, error in history]
        if len(bad) >= OUTAGE_STREAK and all(bad[-OUTAGE_STREAK:]):
            return "down"
        if len(bad) >= OUTAGE_SAMPLE and sum(bad) * 2 > len(bad):
            return "down"
        latest = history[-1][1]
        if latest == "slow":
            return "slow"
        return "failing" if latest == "failed" else "ok"

    def health(self) -> dict[str, Any]:
        """The one health model for this source, read by both the header badge and Connections (they disagreed:
        live audit 2026-11-17). ``status`` is "unknown" (no search since this server started: ``started_at``),
        "ok", "slow", "failing" or "down"; only "down" is an outage (``ok`` False). The source's own answers decide
        when they are the newest; otherwise it is down only when every indexer behind it is down. Indexers that are
        down or slow among working ones are named in ``failing`` / ``slow``. ``checked_at`` is the newest outcome."""
        base = {"started_at": self.started_at, "failing": [], "slow": [], "answer_times": self.answer_times()}
        if not self.config.url:
            return {**base, "checked_at": self.started_at, "ok": True, "status": "ok", "error": None}
        if not any(self.outcomes.values()):
            return {**base, "checked_at": None, "ok": None, "status": "unknown", "error": None}
        # GET /api/catalogs is a sync route (a worker thread) while searches append on the event loop: read a copy.
        outcomes = {key: list(h) for key, h in list(self.outcomes.items())}
        newest = max(h[-1][0] for h in outcomes.values() if h)
        recent = {
            key: kept for key, h in outcomes.items() if (kept := [o for o in h if o[0] >= newest - HEALTH_WINDOW])
        }
        statuses = {key: self._status(h) for key, h in recent.items()}
        names = {i.id: i.name for i in (self._indexers[1] if self._indexers else [])}
        errors = sorted((o for h in recent.values() for o in h if o[2]), key=lambda o: o[0])
        latest_error = errors[-1][2] if errors else None
        indexers = {key: s for key, s in statuses.items() if key}
        if "" in recent and recent[""][-1][0] >= newest:
            status = statuses[""]
        elif indexers and all(s == "down" for s in indexers.values()):
            status = "down"
        elif indexers and all(s in {"slow", "down"} for s in indexers.values()):
            status = "slow"
        else:
            status = "ok"
        return {
            **base,
            "checked_at": newest,
            "ok": status != "down",
            "status": status,
            "error": latest_error if status in {"down", "failing", "slow"} else None,
            "failing": [] if status == "down" else sorted(names.get(k, k) for k, s in indexers.items() if s == "down"),
            "slow": sorted(names.get(k, k) for k, s in indexers.items() if s == "slow"),
        }

    async def _torznab_query(
        self, params: dict[str, str], limit: int, timeout: float | None, indexer: str | None,
        cap: float | None = None,
    ) -> tuple[list[tuple[SearchResult, str | None]], int]:
        """Query the Torznab endpoint. Returns results with raw (untokenized) download links and the total."""
        request ={**params, "limit": str(limit), "apikey": self.config.api_key.get_secret_value()}
        try:
            # A catalog-specific budget also applies to structured searches whose default deadline is
            # shorter than browser-based challenge solving. One indexer behind an aggregate gets the
            # caller's deadline as is: a slow member reports "timed out" and the rest carry on.
            if indexer is None:
                timeout = max(timeout or 0, self.config.timeout_seconds or 0)
            if cap is not None and timeout:
                timeout = min(timeout, cap)
            async with self.http.stream(
                "GET",
                self.indexer_url(indexer),
                params=request,
                follow_redirects=False,
                timeout=timeout or self.http.timeout,
            ) as response:
                if response.status_code != 200:
                    raise ProviderError(f"Indexer returned HTTP {response.status_code}")
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > 4 * 1024 * 1024:
                        raise ProviderError("Indexer response is too large")
            if b"\x00" in content or b"<!DOCTYPE" in content.upper() or b"<!ENTITY" in content.upper():
                raise ProviderError("Indexer XML declarations are not supported")
            root = ET.fromstring(content)  # noqa: S314 - DTD/entities rejected above; bounded response
        except httpx.TimeoutException as exc:
            # Not "results found so far are shown": a typed search showed that over zero results (round-2 audit).
            raise SourceTimeout(TIMED_OUT) from exc
        # Day 31: an unknown encoding is LookupError. Day 32 cycle 32 (PT-97): a multi-byte one the feed declares (big5,
        # shift_jis, gb18030, euc-kr, utf-7) is ValueError from expat, which this skipped: every search of that indexer
        # logged "provider crashed" with a traceback and its whole answer was lost.
        except (httpx.HTTPError, ET.ParseError, ValueError, LookupError) as exc:
            raise ProviderError("Could not read indexer; check endpoint, API key and connectivity") from exc
        if root.tag == "error" or root.find("error") is not None:
            raise ProviderError("Indexer rejected search; check endpoint and API key")
        if root.tag != "rss" or root.find("channel") is None:
            raise ProviderError("Endpoint did not return a Torznab RSS feed")
        results: list[tuple[SearchResult, str | None]] = []
        skipped = 0
        items = root.findall("./channel/item")[:limit]
        for item in items:
            try:
                row = self._torznab_item(item)
            except (ValueError, TypeError):  # day 32: a stranger's item is skipped, never the whole indexer's answer
                skipped += 1
                continue
            if row is not None:
                results.append(row)
        if skipped and skipped == len(items):  # every item unreadable: the indexer looks broken, not one stranger
            log.warning("indexer items all unreadable", extra={"indexer": self.id, "skipped": skipped})
        elif skipped:  # one count per search, never a line per item
            log.info("indexer items skipped: unreadable", extra={"indexer": self.id, "skipped": skipped})
        total = len(results)
        for element in root.iter():
            if element.tag.endswith("}response") and (said := _ascii_int(element.get("total", ""))) is not None:
                total = said
                break
        return results, total

    def _torznab_item(self, item: ET.Element) -> tuple[SearchResult, str | None] | None:
        """One Torznab item as (result, its same-origin .torrent link), or None when it has no title."""
        title = item.findtext("title")
        if not title:
            return None
        attrs = {a.get("name"): a.get("value", "") for a in item if a.tag.endswith("}attr")}
        # docs/FAMILY-SAFE.md: marked here, from every source (Torznab 6000-6999, Bitmagnet's "xxx", the name), and
        # left out by ``find``/``search`` unless allowed. A typed search without a media type sends no category
        # (Bitmagnet answers nothing when the list includes 7000), so its answer carries them.
        categories = _categories(item)
        adult = family.adult(title, categories)

        def number(value: str | None) -> int | None:
            return _ascii_int((value or "").strip())

        imdb = attrs.get("imdbid") or attrs.get("imdb") or ""
        digits = "".join(ch for ch in imdb if "0" <= ch <= "9")[:12]
        return (
            self.result(
                title,
                item.findtext("guid") or title,
                magnet_url=self.item_magnet(attrs, item),
                seeders=number(attrs.get("seeders")),
                leechers=number(attrs.get("peers")),
                # Jackett publishes size as an element; other Torznab servers use the attr.
                size_bytes=number(attrs.get("size")) or number(item.findtext("size")),
                imdb_id=f"tt{int(digits):07d}" if digits and int(digits) else None,
                indexer=(item.findtext("jackettindexer") or "")[:120] or None,
                published=_published(item.findtext("pubDate")),
                adult=adult,
                unclassified=self.local and family.unclassified(categories),
            ),
            self.item_torrent(item),
        )

    async def find(
        self, params: dict[str, str], limit: int = 100, timeout: float | None = None, indexer: str | None = None
    ) -> list[tuple[SearchResult, str | None]]:
        """Structured Torznab query (``t=movie|tvsearch|search`` with ids/season/ep). Links stay untokenized
        until the caller keeps a result, so discarded mismatches never evict valid download tokens.
        ``indexer`` targets one indexer behind an aggregate so a slow source never delays the others.
        Never an adult result (docs/FAMILY-SAFE.md): release lookups are for catalog titles, which are never adult,
        so an adult copy that matches one is mislabelled, and Get & play must never take it."""
        if not self.config.url:
            return []
        results, _total = await self._torznab(params, limit, timeout, indexer)
        return _family(results, False, self.id)

    async def _search_members(
        self, members: list[SubIndexer], params: dict[str, str], page: int, page_size: int
    ) -> tuple[list[tuple[SearchResult, str | None]], int, list[str]]:
        """A typed search across the indexers behind an aggregate, each queried on its own like release lookups.
        The aggregate waits for its slowest member, so one slow indexer returned nothing at the 20 s cap (round-2
        audit); here whatever answered is merged, most seeded first, and the rest are noted.

        Day 34 (docs/STREAMING.md "Day 34: search in 2 s"): the answer comes SEARCH_GRACE after the first indexer
        with results (or when all have answered), never later than SEARCH_SECONDS. An indexer still answering then
        runs on in the background (at most LATE_PER_INDEXER per indexer) and the same search again within
        LATE_SECONDS takes its answer at once, so nothing it finds is lost and nothing changes under the person's
        finger. One typed search per person (the lead): a new one stops that person's previous one's queries.
        December 25: while no answer so far holds a copy Static would pick, an indexer in WAIT_FOR keeps the search
        open up to its seconds from the start (1337x)."""
        loop = asyncio.get_running_loop()
        started = loop.time()
        deadline = started + SEARCH_SECONDS
        asking = ASKING.get()
        per = max(1, -(-page_size // len(members)))  # each member's share of the page, so pages stay consistent
        request = {**params, "offset": str((page - 1) * per)}
        asked = tuple(sorted(request.items()))
        keys = {i.id: (asking, i.id, asked, per) for i in members}
        for key, entry in list(self._typed.items()):  # this person's previous search, still answering: stop it
            if key[0] == asking and key not in keys.values() and not entry[1].done():
                entry[1].cancel()
                del self._typed[key]
        jobs: dict[asyncio.Future[Any], SubIndexer] = {}
        for i in members:
            key = keys[i.id]
            entry = self._typed.get(key)
            fresh = entry is not None and time.monotonic() - entry[0] <= LATE_SECONDS
            if not fresh or (entry[1].done() and (entry[1].cancelled() or entry[1].exception() is not None)):
                task = asyncio.ensure_future(self._member_answer(request, per, i.id))
                task.add_done_callback(_consume)
                entry = [time.monotonic(), task, False]
                self._typed[key] = entry
                self._trim_typed(asking)
            self._typed.move_to_end(key)
            jobs[entry[1]] = i
        pending = set(jobs)
        first: float | None = None  # when the first indexer with results answered
        words = set(normalize(params.get("q", "")).split())
        good = False  # an answer so far holds a copy Static would pick

        def until() -> float:
            if first is None:
                return deadline
            end = first + SEARCH_GRACE
            if not good:
                end = max([end, *(started + WAIT_FOR.get(jobs[j].id, 0.0) for j in pending)])
            return min(deadline, end)

        try:
            while pending:
                wait = until() - loop.time()
                if wait <= 0:
                    break
                done_now, pending = await asyncio.wait(pending, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
                answered = [j.result()[0] for j in done_now if _answered(j)]
                if first is None and any(answered):
                    first = loop.time()
                good = good or any(_pickable(result, url, words) for found in answered for result, url in found)
        except asyncio.CancelledError:
            for job in pending:
                key = keys[jobs[job].id]
                entry = self._typed.get(key)
                if entry is not None and entry[1] is job and not entry[2]:
                    job.cancel()
                    del self._typed[key]
            raise
        done = set(jobs) - pending
        graced = bool(pending) and loop.time() < deadline
        late: list[SubIndexer] = []
        for job in pending:
            member = jobs[job]
            running = sum(1 for k, e in self._typed.items() if k[1] == member.id and e[2] and not e[1].done())
            entry = self._typed.get(keys[member.id])
            if graced and entry is not None and entry[1] is job and (entry[2] or running < LATE_PER_INDEXER):
                entry[2] = True  # runs on, for the same search again
                late.append(member)
                continue
            job.cancel()  # a trickling answer can outlast the per-read timeout: stop waiting at the cap
            self._typed.pop(keys[member.id], None)
            if not graced:
                self.record(member.id, "slow", TIMED_OUT)
        await asyncio.gather(*(j for j in pending if jobs[j] not in late), return_exceptions=True)
        found: list[tuple[SearchResult, str | None]] = []
        total, failures = 0, []
        for job in done:
            if job.cancelled():  # a newer search by this person stopped it
                failures.append(SourceTimeout(TIMED_OUT))
                continue
            if job.exception() is not None:
                failures.append(job.exception())
                continue
            results, reported = job.result()
            found.extend(results)
            total += reported if reported != len(results) else (page - 1) * per + len(results) + (
                1 if len(results) == per else 0
            )
        seen: set[str] = set()
        merged = []
        for result, url in sorted(found, key=lambda item: -(item[0].seeders or 0)):
            key = _info_hash(result.magnet_url) or f"{result.title.casefold()}|{result.size_bytes}"
            if key not in seen:
                seen.add(key)
                merged.append((result, url))
        stopped = len(pending) - len(late)
        slow = stopped + sum(isinstance(e, SourceTimeout) for e in failures)
        unanswered = stopped + len(failures)
        if not merged and unanswered + len(late) == len(members):
            if slow == unanswered:
                raise SourceTimeout(f"No indexer answered within {SEARCH_SECONDS:.0f} s. Try again shortly.")
            raise ProviderError(str(next(e for e in failures if not isinstance(e, SourceTimeout))))
        notes = []
        if unanswered:
            notes.append(
                f"{unanswered} of {len(members)} indexers didn’t answer in time; results from the others are shown."
            )
        if late:
            # Calm and true (docs/PRODUCT.md): no spinner, no "loading more"; what it finds waits for the next search.
            names = ", ".join(sorted(m.name for m in late))
            notes.append(f"{names} {'is' if len(late) == 1 else 'are'} slower to answer; searching again in a minute "
                         "includes what it finds.")
        return merged, total, notes

    async def _member_answer(
        self, request: dict[str, str], per: int, indexer: str
    ) -> tuple[list[tuple[SearchResult, str | None]], int]:
        """One indexer's answer to a typed search, within SEARCH_SECONDS however it trickles in."""
        try:
            return await asyncio.wait_for(self._torznab(request, per, timeout=SEARCH_SECONDS, indexer=indexer),
                                          SEARCH_SECONDS)
        except asyncio.TimeoutError:  # TimeoutError has its own class before 3.11
            self.record(indexer, "slow", TIMED_OUT)
            raise SourceTimeout(TIMED_OUT) from None

    def _trim_typed(self, asking: str | None) -> None:
        """Each member's kept member answers in its own budget (PT-88b): the oldest finished ones go first.
        Never evicts a still-running task (even when an aggregate has more than LATE_MEMBER indexers)."""
        mine = [k for k, e in self._typed.items() if k[0] == asking and e[1].done()]
        for old in mine[:max(0, len(mine) - (LATE_KEPT if asking is None else LATE_MEMBER))]:
            del self._typed[old]

    def cancel_typed(self) -> list[asyncio.Future[Any]]:
        """Cancel all running typed-search member tasks and clear the cache (safe from any thread)."""
        try:
            running_loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        cancelled: list[asyncio.Future[Any]] = []
        for _, entry in list(self._typed.items()):
            task = entry[1]
            if not task.done():
                cancelled.append(task)
                loop = task.get_loop()
                if loop is running_loop:
                    task.cancel()
                elif not loop.is_closed():
                    loop.call_soon_threadsafe(task.cancel)
        self._typed.clear()
        return cancelled

    async def close(self) -> None:
        """Cancel and drain all running typed-search member tasks before the shared HTTP client closes."""
        cancelled = self.cancel_typed()
        if cancelled:
            await asyncio.gather(*cancelled, return_exceptions=True)

    async def search(
        self, query: str, *, media_type: str | None, page: int, page_size: int,
        skip: Callable[[SubIndexer], bool] | None = None, adult: bool = False,
    ) -> SearchPage:
        """A typed search. ``skip`` leaves out indexers behind an aggregate (the local index's mirror, while the
        local index itself answers: docs/LOCAL-INDEX.md). ``adult``: keep adult results (only an administrator with
        "Show adult results" on, docs/FAMILY-SAFE.md); they are left out before any gets a download token."""
        if self.config.url:
            params = _typed_params(query, media_type, page, page_size)
            if params is None:
                return SearchPage(provider=self.id, results=[], total=0, page=page, page_size=page_size)
            members = await self._typed_members(params, skip)
            notes: list[str] = []
            if members:
                found, total, notes = await self._search_members(members, params, page, page_size)
            else:
                found, total = await self._torznab(params, page_size, cap=SEARCH_SECONDS)
                if total == len(found):
                    total = (page - 1) * page_size + len(found) + (1 if len(found) == page_size else 0)
            results, total = self._typed_kept(found, total, adult, media_type)
            return SearchPage(
                provider=self.id, results=results, total=total, page=page, page_size=page_size, notes=notes
            )
        else:
            results = []
            for magnet in self.config.magnets:
                try:
                    meta = validate_magnet(magnet)
                except InvalidTorrentError:
                    continue
                title = parse_qs(urlsplit(magnet).query).get("dn", [meta.info_hash])[0]
                if not adult and family.adult_name(title):
                    continue
                if query.casefold() in title.casefold() and media_type is None:
                    results.append(self.result(title, meta.info_hash, magnet_url=magnet))
            total = len(results)
            results = results[(page - 1) * page_size : page * page_size]
        return SearchPage(provider=self.id, results=results, total=total, page=page, page_size=page_size)

    async def _typed_members(
        self, params: dict[str, str], skip: Callable[[SubIndexer], bool] | None
    ) -> list[SubIndexer]:
        """The indexers behind an aggregate that a typed search asks (empty: a plain Torznab endpoint)."""
        groups = {int(c) for c in params.get("cat", "").split(",") if c}
        return [
            i for i in await self.indexers()
            if (not i.modes or i.supports("search", "q")) and (not groups or any(i.covers(g) for g in groups))
            and not (skip and skip(i))
        ]

    def _typed_kept(
        self, found: list[tuple[SearchResult, str | None]], total: int, adult: bool, media_type: str | None
    ) -> tuple[list[SearchResult], int]:
        """A typed search's results as shown: no adult ones unless ``adult`` (docs/FAMILY-SAFE.md), no local index
        unclassified items in a search without a media type, each kept one with its download token."""
        kept = _family(found, adult, self.id)
        if not adult and not media_type:
            # Day 32 (lead): the local index's unclassified items stay out of a search without a media type.
            unsure = [(r, url) for r, url in kept if not r.unclassified]
            family.counted("unclassified", len(kept) - len(unsure), source=self.id)
            kept = unsure
        total = max(0, total - (len(found) - len(kept)))
        return [r.model_copy(update={"torrent_url": self.register_download(url)}) for r, url in kept], total

    def _typed_launch(
        self, members: list[SubIndexer], request: dict[str, str], per: int, stop_previous: bool
    ) -> tuple[dict[asyncio.Future[Any], SubIndexer], dict[str, tuple[Any, ...]]]:
        """Each member's query for one typed search, reusing a fresh one still kept (``_search_members``' own rules:
        one typed search per person, a late answer serves the same search again). ``stop_previous``: stop this
        person's other running queries first (a new search); off for a follow-up within the same search."""
        asking = ASKING.get()
        asked = tuple(sorted(request.items()))
        keys = {i.id: (asking, i.id, asked, per) for i in members}
        for key, entry in list(self._typed.items()):
            if stop_previous and key[0] == asking and key not in keys.values() and not entry[1].done():
                entry[1].cancel()
                del self._typed[key]
        jobs: dict[asyncio.Future[Any], SubIndexer] = {}
        for i in members:
            key = keys[i.id]
            entry = self._typed.get(key)
            fresh = entry is not None and time.monotonic() - entry[0] <= LATE_SECONDS
            if not fresh or (entry[1].done() and (entry[1].cancelled() or entry[1].exception() is not None)):
                task = asyncio.ensure_future(self._member_answer(request, per, i.id))
                task.add_done_callback(_consume)
                entry = [time.monotonic(), task, False]
                self._typed[key] = entry
                self._trim_typed(asking)
            self._typed.move_to_end(key)
            jobs[entry[1]] = i
        return jobs, keys

    async def search_stream(
        self, query: str, *, media_type: str | None, page: int, page_size: int,
        skip: Callable[[SubIndexer], bool] | None = None, only: Callable[[SubIndexer], bool] | None = None,
        adult: bool = False,
    ) -> AsyncIterator[SearchPage]:
        """#163 (docs/SEARCH-AS-THEY-ANSWER.md): a typed search that hands over each indexer's answer the moment it
        comes, instead of one merged answer after the grace. No grace and no wait for any indexer: a slow one only
        holds back its own rows, up to SEARCH_SECONDS. The last page carries the notes, without results.
        ``only``: just these indexers behind an aggregate, nothing at all when none matches (the mirror follow-up).
        Closing the generator (the person stopped or searched again) stops the queries it started."""
        if not self.config.url or not await self.indexers():  # a magnet list or a plain endpoint
            if only is None:
                yield await self.search(query, media_type=media_type, page=page, page_size=page_size, skip=skip,
                                        adult=adult)
            return
        params = _typed_params(query, media_type, page, page_size)
        if params is None:
            yield SearchPage(provider=self.id, results=[], total=0, page=page, page_size=page_size)
            return
        members = [i for i in await self._typed_members(params, skip) if only is None or only(i)]
        if not members:
            if only is None:
                yield await self.search(query, media_type=media_type, page=page, page_size=page_size, skip=skip,
                                        adult=adult)
            return
        per = max(1, -(-page_size // len(members)))
        jobs, keys = self._typed_launch(members, {**params, "offset": str((page - 1) * per)}, per, only is None)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + SEARCH_SECONDS
        pending = set(jobs)
        seen: set[str] = set()
        failures: list[BaseException] = []
        shown = False
        try:
            while pending:
                wait = deadline - loop.time()
                if wait <= 0:
                    break
                done_now, pending = await asyncio.wait(pending, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
                for job in done_now:
                    if job.cancelled():  # a newer search by this person stopped it
                        failures.append(SourceTimeout(TIMED_OUT))
                        continue
                    if job.exception() is not None:
                        failures.append(job.exception())
                        continue
                    found, reported = job.result()
                    total = reported if reported != len(found) else (page - 1) * per + len(found) + (
                        1 if len(found) == per else 0
                    )
                    fresh = []
                    for result, url in found:
                        key = _info_hash(result.magnet_url) or f"{result.title.casefold()}|{result.size_bytes}"
                        if key not in seen:
                            seen.add(key)
                            fresh.append((result, url))
                    results, total = self._typed_kept(fresh, total - (len(found) - len(fresh)), adult, media_type)
                    shown = shown or bool(found)
                    yield SearchPage(provider=self.id, results=results, total=total, page=page, page_size=per)
        finally:
            for job in pending:  # the cap, a new search or a closed page: stop this search's own queries
                entry = self._typed.get(keys[jobs[job].id])
                if job.done() or entry is None or entry[1] is not job or entry[2]:
                    continue  # another search's late answer runs on for that search
                job.cancel()
                del self._typed[keys[jobs[job].id]]
                if loop.time() >= deadline:
                    self.record(jobs[job].id, "slow", TIMED_OUT)
        unanswered = len(pending) + len(failures)
        if not shown and unanswered == len(members):
            if len(pending) + sum(isinstance(e, SourceTimeout) for e in failures) == unanswered:
                raise SourceTimeout(f"No indexer answered within {SEARCH_SECONDS:.0f} s. Try again shortly.")
            raise ProviderError(str(next(e for e in failures if not isinstance(e, SourceTimeout))))
        if unanswered:
            note = f"{unanswered} of {len(members)} indexers didn’t answer in time; results from the others are shown."
            yield SearchPage(provider=self.id, results=[], total=0, page=page, page_size=per, notes=[note])


def _typed_params(query: str, media_type: str | None, page: int, page_size: int) -> dict[str, str] | None:
    """A typed search's Torznab query; None for a media type no indexer category covers (an empty answer)."""
    params = {"t": "search", "q": query, "offset": str((page - 1) * page_size)}
    categories = {"video": "2000,5000", "audio": "3000", "text": "7000", "software": "4000"}
    if media_type:
        if media_type not in categories:
            return None
        params["cat"] = categories[media_type]
    return params


LOCAL_INDEX_ID = "catalog_local_index"
LOCAL_ANSWER_SECONDS = 300.0  # one local answer is reused this long (every episode of a season asks the same query)
LOCAL_ANSWERS_KEPT = 256  # the server's own (Follow, ready-ahead)
LOCAL_ANSWERS_MEMBER = 32  # each member's own (PT-88b)
# PT-88b (docs/SECURITY.md): the member a lookup or typed search is for, so the local index's recent answers are that
# member's own: a season another member had looked up came back without the index's wait. Set only in a member's
# release lookup task (watch.Search) and its typed search (routers/search.py); None: the server's own.
ASKING: contextvars.ContextVar[str | None] = contextvars.ContextVar("clearstream_asking", default=None)


class LocalIndexProvider(CatalogProvider):
    """The NAS's own torrent index (Bitmagnet's Torznab on the Docker network), asked before any public source.

    Configured by settings (``CLEARSTREAM_LOCAL_INDEX_URL``), not in catalogs.json, so Connections shows it
    without edit or remove. An answer slower than ``budget`` seconds is "slow" in health, the same budget after
    which lookups stop waiting for it and start the public sources (docs/LOCAL-INDEX.md)."""

    local = True

    def __init__(
        self, http: httpx.AsyncClient, url: str, *, name: str = "Local index", budget: float = 2.0,
        timeout: float = 20.0, mirrors: list[str] | None = None,
    ) -> None:
        super().__init__(http, CatalogConfig(id=LOCAL_INDEX_ID, name=name, url=url, timeout_seconds=max(1.0, timeout)))
        self.budget = budget
        self.slow_seconds = budget
        self.mirror_names = [m.strip().casefold() for m in mirrors or [] if m.strip()]
        self.description = "The NAS's own torrent index, asked first; downloads start only when explicitly requested."
        # Recent answers by query, shared while in flight: (asked at, task). Failures are never kept.
        self._answers: OrderedDict[tuple[Any, ...], tuple[float, asyncio.Future[Any]]] = OrderedDict()

    def mirrors(self, indexer: SubIndexer) -> bool:
        """Is this indexer behind a connected aggregate the same index (Rackett's "Bitmagnet")?"""
        names = (indexer.id.casefold(), indexer.name.casefold())
        return any(m in n for m in self.mirror_names for n in names)

    def down(self) -> bool:
        """An outage by the shared health model (3 bad in a row, or most of the recent ones): don't wait on it."""
        return self.health()["status"] == "down"

    def dormant(self) -> bool:
        """Day 32 (docs/SOURCES.md): down (the shared health model) without one answer since the start. Most often
        nothing is there: compose doesn't ship Bitmagnet, yet ``CLEARSTREAM_LOCAL_INDEX_URL`` defaults to it. Home and
        the guide don't count it as a source, and Connections says it isn't set up."""
        kept = list(self.outcomes.get("", ()))
        # #407 N3: only refusals (nothing listening, no such host) say nobody set it up; a slow index at boot times out
        # instead, and that is "starting" (``never_answered``), not "Not set up".
        return bool(kept) and all(kind == "failed" for _, kind, _e in kept) and self.down()

    def never_answered(self) -> bool:
        """Asked since the start, and not one answer yet (refused or timed out)."""
        kept = list(self.outcomes.get("", ()))
        return bool(kept) and not any(kind == "ok" or (kind == "slow" and error is None) for _, kind, error in kept)

    def asleep(self) -> bool:
        """Dormant and tried under DORMANT_RETRY ago: lookups and searches skip it instead of failing every search on
        it; the first one after DORMANT_RETRY asks it again, and one answer makes it a source again."""
        kept = self.outcomes.get("", ())
        return bool(kept) and time.time() - kept[-1][0] < DORMANT_RETRY and self.dormant()

    async def indexers(self) -> list[SubIndexer]:
        return []  # a plain Torznab endpoint, never an aggregate

    def busy(self) -> int:
        """How many queries are being answered right now (server-wide): hover prefetch waits while it is busy."""
        return sum(not answer.done() for _, answer in self._answers.values())

    async def _torznab(
        self, params: dict[str, str], limit: int, timeout: float | None = None, indexer: str | None = None,
        cap: float | None = None,
    ) -> tuple[list[tuple[SearchResult, str | None]], int]:
        """``CatalogProvider._torznab``, answered from a recent identical query when there is one. Release lookups
        (``find``) and typed searches (``search``) both come through here, so a typed search that outlived its budget
        still answers the same search again at once when it lands (docs/LOCAL-INDEX.md). Per member (``ASKING``,
        PT-88b), each in its own budget: no member's answer is reused, joined or evicted by another's."""
        asking = ASKING.get()
        key = (asking, tuple(sorted(params.items())), limit)
        entry = self._answers.get(key)
        stale = entry is None or time.monotonic() - entry[0] > LOCAL_ANSWER_SECONDS
        if stale or (entry[1].done() and (entry[1].cancelled() or entry[1].exception() is not None)):
            entry = (time.monotonic(), asyncio.ensure_future(super()._torznab(params, limit, timeout, indexer, cap)))
            self._answers[key] = entry
            self._answers.move_to_end(key)
            mine = [k for k in self._answers if k[0] == asking]
            for old in mine[:max(0, len(mine) - (LOCAL_ANSWERS_KEPT if asking is None else LOCAL_ANSWERS_MEMBER))]:
                del self._answers[old]
        try:
            results, total = await asyncio.shield(entry[1])
        except BaseException:
            if self._answers.get(key) is entry and entry[1].done():
                del self._answers[key]  # the next lookup asks again
            raise
        return list(results), total


def _pickable(result: SearchResult, url: str | None, words: set[str]) -> bool:
    """A linked, seeded non-camera result matching every word of the typed query."""
    if not (url or result.magnet_url or result.torrent_url) or not result.seeders:
        return False
    cleaned, container = _clean_name(result.title)
    tokens = normalize(cleaned).split()
    return words <= set(tokens) and parse_quality(tokens, container, result.title).tier != "cam"


def _answered(job: asyncio.Future[Any]) -> bool:
    return job.done() and not job.cancelled() and job.exception() is None


def _consume(job: asyncio.Future[Any]) -> None:
    """Marks a detached late task's exception retrieved so asyncio never warns if nobody re-runs that search."""
    if not job.cancelled():
        job.exception()


def _categories(item: ET.Element) -> list[str]:
    """An item's categories: Torznab's ``category`` attrs and its ``<category>`` elements (numbers from Jackett and
    Prowlarr, the content type's name from Bitmagnet: "movie", "tv_show", "xxx")."""
    found = [a.get("value") or "" for a in item if a.tag.endswith("}attr") and a.get("name") == "category"]
    return found + [(c.text or "")[:40] for c in item.findall("category")]


def _family(
    found: list[tuple[SearchResult, str | None]], adult: bool, source: str
) -> list[tuple[SearchResult, str | None]]:
    """``found`` without its adult results unless ``adult`` (docs/FAMILY-SAFE.md); logs the count left out."""
    if adult:
        return list(found)
    kept = [(r, url) for r, url in found if not r.adult]
    family.counted("source", len(found) - len(kept), source=source)
    return kept


def _ascii_int(value: str) -> int | None:
    """A Torznab number: ASCII digits, at most 19 of them, else None. Day 31 (the fuzzer, docs/FUZZING.md):
    ``str.isdigit`` passes "²", which ``int`` refuses, so one item's seeders, size or IMDb id, or the total, made the
    whole indexer's answer an exception (and a 5,000-digit total passed Python's int() limit)."""
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 19 else None


def _info_hash(magnet: str | None) -> str | None:
    found = re.search(r"urn:btih:([A-Za-z0-9]{32,40})", magnet or "")
    return found.group(1).lower() if found else None


def _published(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return parsedate_to_datetime(value).date().isoformat()
    except (TypeError, ValueError, IndexError, OverflowError):  # day 31: a year past C's long overflowed
        return None
