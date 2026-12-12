"""Rackett's own word on each source behind it (day 34; docs/SOURCES.md "Day 34: source health from Rackett").

Rackett (our Torznab aggregate) publishes ``GET /api/v2.0/health?apikey=<torznab key>``: per source its status,
last_success, last_failure, last_error, consecutive_failures, latency and last result count, read from memory (it asks
no source). Every POLL_SECONDS this asks it, within TIMEOUT_SECONDS, for each saved catalog whose URL is an aggregate
(``/api/v2.0/indexers/all/``), at the same host and with the key Clearstream already has: no new outbound host.

The administrator sees a small per-source table under that catalog in Connections (``/api/catalogs``'s
``source_health``), and one line in Settings while something keeps failing. ``failing`` is what alerts: an enabled
source with FAIL_STREAK failures in a row and no success for STALE_SECONDS (or none since Rackett started), or the
endpoint failing ENDPOINT_POLLS polls in a row. It becomes the Settings note ``source_failing`` (app/healthnotes.py),
which the host helper phones through its alert-only rule: once on entering, again every 6 h, and once "working again"
(deployment/host-helper/update_actions.py). An aggregate without the endpoint (Jackett, Prowlarr, an older Rackett:
HTTP 404) is "not offered", never failing. Members never see any of it. The key is never logged or kept here.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

log = logging.getLogger(__name__)
_KEY_PARAM = re.compile(r"(?i)(apikey=)[^&\s]+")

POLL_SECONDS = 300.0
TIMEOUT_SECONDS = 5.0
STARTUP_DELAY = 30.0
FAIL_STREAK = 3
STALE_SECONDS = 1800.0
ENDPOINT_POLLS = 2
HEALTH_PATH = "/api/v2.0/health"
AGGREGATE_PATH = "/api/v2.0/indexers/all/"
ERROR_CHARS = 160
MAX_BYTES = 256 * 1024
NOTE = "A search source keeps failing: Connections shows which."


def health_url(catalog_url: str) -> str | None:
    """The health endpoint beside a Rackett aggregate URL (same scheme, host and port), or None for any other."""
    parts = urlsplit(catalog_url or "")
    if AGGREGATE_PATH not in parts.path or parts.scheme not in {"http", "https"} or not parts.hostname:
        return None
    prefix = parts.path.split(AGGREGATE_PATH, 1)[0]
    return urlunsplit((parts.scheme, parts.netloc, f"{prefix}{HEALTH_PATH}", "", ""))


def _when(value: Any) -> float | None:
    """An RFC 3339 time (Rackett's, with nanoseconds) as epoch seconds; None when absent or unreadable."""
    if not isinstance(value, str) or not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    head, dot, rest = text.partition(".")
    if dot:  # Python 3.10 reads 0, 3 or 6 fractional digits before the offset
        i = 0
        while i < len(rest) and rest[i].isdigit():
            i += 1
        frac = rest[:i][:6].ljust(6, "0") if i else ""
        text = f"{head}.{frac}{rest[i:]}" if frac else f"{head}{rest[i:]}"
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def _number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def sources_from(body: Any) -> list[dict[str, Any]]:
    """Rackett's ``sources`` in the few fields Connections shows, each bounded; anything malformed is left out."""
    rows = body.get("sources") if isinstance(body, dict) else None
    found = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        error = _KEY_PARAM.sub(r"\1<redacted>", str(row["last_error"])) if row.get("last_error") else None
        found.append({
            "id": row["id"][:80],
            "name": str(row.get("name") or row["id"])[:80],
            "enabled": row.get("enabled") is not False,
            "status": str(row.get("status") or "unknown")[:20],
            "last_success": _when(row.get("last_success")),
            "last_failure": _when(row.get("last_failure")),
            "last_error": error[:ERROR_CHARS] if error else None,
            "consecutive_failures": _number(row.get("consecutive_failures")) or 0,
            "latency_ms": _number(row.get("latency_ms")),
            "median_latency_ms": _number(row.get("median_latency_ms")),
            "last_results": _number(row.get("last_results")),
        })
    return found


def source_failing(row: dict[str, Any], now: float) -> bool:
    """An enabled source that failed FAIL_STREAK times in a row with no success for STALE_SECONDS (or ever)."""
    last = row.get("last_success")
    return bool(row.get("enabled")) and row.get("consecutive_failures", 0) >= FAIL_STREAK and (
        last is None or now - last > STALE_SECONDS)


class SourceHealth:
    """The last reading of each Rackett catalog's health endpoint, by catalog id."""

    def __init__(self, state: Any) -> None:
        self.state = state
        self.readings: dict[str, dict[str, Any]] = {}

    def catalogs(self) -> list[tuple[str, str, Any]]:
        """(catalog id, health URL, provider) for each enabled catalog that is a Rackett-style aggregate."""
        from app.providers.catalog import CatalogProvider, LocalIndexProvider

        found = []
        for pid in list(self.state.registry.enabled):
            provider = self.state.registry.providers.get(pid)
            if isinstance(provider, CatalogProvider) and not isinstance(provider, LocalIndexProvider):
                url = health_url(provider.config.url)
                if url:
                    found.append((provider.id, url, provider))
        return found

    async def poll(self, now: float | None = None) -> None:
        """One reading of every Rackett catalog's endpoint (at most TIMEOUT_SECONDS each, together)."""
        listed = self.catalogs()
        await asyncio.gather(*(self._read(cid, url, provider, now) for cid, url, provider in listed))
        for gone in set(self.readings) - {cid for cid, _, _ in listed}:
            del self.readings[gone]

    async def _read(self, catalog_id: str, url: str, provider: Any, now: float | None) -> None:
        at = time.time() if now is None else now
        last = self.readings.get(catalog_id, {})
        reading: dict[str, Any] = {"checked_at": at, "offered": True, "error": None,
                                   "sources": last.get("sources", []), "misses": 0}
        try:
            async with self.state.http.stream(
                "GET", url, params={"apikey": provider.config.api_key.get_secret_value()},
                timeout=TIMEOUT_SECONDS, follow_redirects=False,
            ) as response:
                if response.status_code == 404:
                    reading.update(offered=False, sources=[])
                elif response.status_code != 200:
                    raise ValueError(f"HTTP {response.status_code}")
                else:
                    buf = bytearray()
                    async for chunk in response.aiter_bytes():
                        buf.extend(chunk)
                        if len(buf) > MAX_BYTES:
                            raise ValueError("too large")
                    reading["sources"] = sources_from(json.loads(buf))
        except (httpx.HTTPError, ValueError) as exc:  # a JSON decode error is a ValueError
            # Never the URL with its key: httpx errors name the request, so only the kind of failure is kept.
            kind = "timed out" if isinstance(exc, httpx.TimeoutException) else (
                str(exc) if isinstance(exc, ValueError) and str(exc).startswith(("HTTP ", "too large")) else
                "unreadable answer" if isinstance(exc, ValueError) else "no connection")
            reading.update(error=kind, misses=int(last.get("misses") or 0) + 1)
            log.info("source health not read", extra={"catalog": catalog_id, "error": kind})
        self.readings[catalog_id] = reading

    def forget(self, catalog_id: str) -> None:
        """Drop cached health for a catalog that was edited or removed."""
        self.readings.pop(catalog_id, None)

    def failing(self, now: float | None = None) -> bool:
        at = time.time() if now is None else now
        for reading in list(self.readings.values()):
            if reading.get("misses", 0) >= ENDPOINT_POLLS:
                return True
            if any(source_failing(row, at) for row in reading.get("sources", [])):
                return True
        return False

    def view(self, catalog_id: str, now: float | None = None) -> dict[str, Any] | None:
        """What Connections shows under one catalog: None when it isn't a Rackett aggregate or wasn't read yet."""
        reading = self.readings.get(catalog_id)
        if reading is None:
            return None
        at = time.time() if now is None else now
        return {
            "checked_at": reading["checked_at"], "offered": reading["offered"], "error": reading["error"],
            "unreachable": reading.get("misses", 0) >= ENDPOINT_POLLS,
            "sources": [dict(row, failing=source_failing(row, at)) for row in reading.get("sources", [])],
        }


def service(state: Any) -> SourceHealth:
    """The app's source-health reader (one per AppState)."""
    found = getattr(state, "_sourcehealth", None)
    if found is None:
        found = SourceHealth(state)
        state._sourcehealth = found
    return found


def note(state: Any) -> str | None:
    """Settings' line while a source keeps failing (the administrator's only); None otherwise."""
    found = getattr(state, "_sourcehealth", None)
    return NOTE if found is not None and found.failing() else None


async def run_forever(state: Any) -> None:
    await asyncio.sleep(STARTUP_DELAY)
    while True:
        try:
            await service(state).poll()
        except Exception as exc:  # noqa: BLE001 - keep the loop alive
            log.warning("source health poll failed", extra={"error": type(exc).__name__})
        await asyncio.sleep(POLL_SECONDS)
