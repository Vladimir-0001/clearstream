"""Day 35 (docs/IDLE.md "The chart"): a real regional movie chart for the idle screen's "#1 in the US".

The source is Apple's public Top Movies list for one country (the Apple TV / iTunes Store chart, refreshed hourly), read
from a fixed address with no key and no account. It is the one free chart found that is both regional and offered as a
plain data feed (docs/IDLE.md weighs TMDB, Trakt and Netflix's Top 10 against it). The administrator turns it on in
Settings → Connectors ("Apple TV movie chart"); until then, and whenever the feed is down, the idle screen says what it
always did: "#N popular film", by Cinemeta's popular list.

The chart is the same for every viewer, so it is household state: one fetch per country every few hours, whoever asks.
Its entries are only names and years; each is matched to a Cinemeta title (the catalog Clearstream plays from) by exact
name and year, and an entry that matches nothing is left out (never guessed). A title keeps its true chart rank, so
"#1" is always the chart's first place, shown only if its entry matched. Art comes from the catalog as for any title:
no new image host. The fetch is server-side, https, one fixed host, no redirects, no cookies, a size cap and a
wall-clock timeout; a failure is remembered for a few minutes so a down feed is not hammered.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

log = logging.getLogger("clearstream.charts")

HOST = "itunes.apple.com"
FEED = "https://" + HOST + "/{cc}/rss/topmovies/limit={n}/json"
DEPTH = 8  # entries read: the chart's top places; the screen shows the first few that match
TTL = 4 * 3600.0  # a chart is kept this long (it changes hourly; a TV screen never needs it fresher)
RETRY = 15 * 60.0  # a failed read is not tried again sooner
TIMEOUT = 8.0
MAX_BYTES = 262_144
DEFAULT_COUNTRY = "us"
COUNTRY = re.compile(r"^[a-z]{2}$")
# How the label names a country; one not listed is named by its code ("#2 movie on Apple TV in SE").
PLACES = {"us": "the US", "gb": "the UK", "ca": "Canada", "au": "Australia", "nz": "New Zealand", "ie": "Ireland",
          "de": "Germany", "fr": "France", "es": "Spain", "it": "Italy", "nl": "the Netherlands", "se": "Sweden",
          "no": "Norway", "dk": "Denmark", "fi": "Finland", "jp": "Japan", "mx": "Mexico", "br": "Brazil"}
# "The Wayfarer (2026)", "Alien (Director's Cut)": the catalog's name has no such tail.
AFTER = re.compile(r"\s*\([^)]*\)\s*$")
YEAR = re.compile(r"^(\d{4})")


def country(source: Any) -> str:
    """The configured country's code ("us"), or the default when it isn't two letters."""
    found = str(getattr(source, "country", DEFAULT_COUNTRY) or "").strip().lower()
    return found if COUNTRY.fullmatch(found) else DEFAULT_COUNTRY


def feed_url(cc: str, limit: int = DEPTH) -> str:
    return FEED.format(cc=cc if COUNTRY.fullmatch(cc) else DEFAULT_COUNTRY, n=max(1, min(int(limit), 25)))


def place(cc: str) -> str:
    return PLACES.get(cc, cc.upper())


def label(rank: int, cc: str) -> str:
    """What the screen says of a chart place, exactly what the source is: Apple's Top Movies for the country."""
    return f"#{rank} movie on Apple TV in {place(cc)}"


def norm(text: str) -> str:
    """A name as the matcher compares it: lower-case letters and digits only."""
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def parse(payload: Any) -> list[tuple[str, int | None]]:
    """The chart's (name, release year) in rank order, from the feed's JSON; anything malformed is skipped."""
    inner = payload.get("feed") if isinstance(payload, dict) else None
    rows = (inner.get("entry") or []) if isinstance(inner, dict) else []
    if isinstance(rows, dict):  # a one-entry feed is an object, not a list
        rows = [rows]
    out: list[tuple[str, int | None]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            out.append(("", None))
            continue
        raw = (row.get("im:name") or {}).get("label") if isinstance(row.get("im:name"), dict) else ""
        name = AFTER.sub("", str(raw or "")).strip()[:120]
        released = (row.get("im:releaseDate") or {}).get("label") if isinstance(row.get("im:releaseDate"), dict) else ""
        year = YEAR.match(str(released or ""))
        out.append((name, int(year.group(1)) if year else None))
    return out[:DEPTH]


def matches(item: dict[str, Any], name: str, year: int | None) -> bool:
    """A search result that is this chart entry: the same name, and a release year within one of Apple's."""
    if norm(str(item.get("title") or "")) != norm(name):
        return False
    found = YEAR.match(str(item.get("year") or ""))
    return year is None or not found or abs(int(found.group(1)) - year) <= 1


class Charts:
    """The charts read so far, by country: (when, [(rank, title)])."""

    def __init__(self) -> None:
        self._by: dict[str, tuple[float, list[tuple[int, dict[str, Any]]]]] = {}
        self._jobs: dict[str, asyncio.Task[list[tuple[int, dict[str, Any]]]]] = {}

    async def movies(self, state: Any, cc: str) -> list[tuple[int, dict[str, Any]]]:
        """The chart's matched titles with their true ranks, [] when it can't be had. Joins a read already running; a
        caller that gives up waiting leaves it running to fill the cache."""
        kept = self._by.get(cc)
        if kept and time.monotonic() < kept[0]:
            return kept[1]
        job = self._jobs.get(cc)
        if job is None:
            job = asyncio.ensure_future(self._read(state, cc))
            self._jobs[cc] = job
            job.add_done_callback(lambda _: self._jobs.pop(cc, None))
        return await asyncio.shield(job)

    async def _read(self, state: Any, cc: str) -> list[tuple[int, dict[str, Any]]]:
        found: list[tuple[int, dict[str, Any]]] = []
        ttl = RETRY
        try:
            entries = parse(await self._fetch(state.http, cc))
            gate = asyncio.Semaphore(3)

            async def one(rank: int, name: str, year: int | None) -> tuple[int, dict[str, Any]] | None:
                if not name:
                    return None
                async with gate:
                    page = await state.entertainment.browse("movie", name, "", 0)
                for item in page.get("items") or []:
                    if isinstance(item, dict) and matches(item, name, year):
                        return rank, item
                return None

            done = await asyncio.gather(*(one(r, n, y) for r, (n, y) in enumerate(entries, 1)), return_exceptions=True)
            found = [d for d in done if isinstance(d, tuple)]
            ttl = TTL if entries else RETRY
        except Exception as exc:  # noqa: BLE001 - a failed chart is no chart; the screen falls back
            log.info("chart not read", extra={"country": cc, "error": exc.__class__.__name__})
        self._by[cc] = (time.monotonic() + ttl, found)
        return found

    @staticmethod
    async def _fetch(http: Any, cc: str) -> Any:
        status, body = await read(http, feed_url(cc))
        if status != 200:
            raise OSError(f"status {status}")
        return json.loads(body)


async def read(http: Any, url: str) -> tuple[int, bytes]:
    """One GET of the chart's fixed address: (status, body). The one place the chart is read, for the screen and for the
    connection's Test. No redirect is followed; the body is cut off at MAX_BYTES (OSError); TIMEOUT is the whole read,
    wall clock (httpx's own timeout is per step, so a feed that trickles bytes would outlast it); and no cookie travels
    either way (the shared client has a jar; this address is public and needs none, so what it sets is dropped)."""

    async def once() -> tuple[int, bytes]:
        request = http.build_request("GET", url, timeout=TIMEOUT)
        request.headers.pop("Cookie", None)
        body = bytearray()
        try:
            answer = await http.send(request, stream=True, follow_redirects=False)
            try:
                async for chunk in answer.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise OSError("too large")
            finally:
                await answer.aclose()
            return answer.status_code, bytes(body)
        finally:
            _forget(http)

    return await asyncio.wait_for(once(), TIMEOUT)


def _forget(http: Any) -> None:
    """Drop whatever cookie the chart's host set from the shared client's jar (it would be sent back next time)."""
    jar = getattr(getattr(http, "cookies", None), "jar", None)
    if jar is None:
        return
    for cookie in list(jar):
        if cookie.domain.lstrip(".").endswith(HOST):
            jar.clear(cookie.domain, cookie.path, cookie.name)


def of(state: Any) -> Charts:
    found = getattr(state, "_charts", None)
    if found is None:
        found = state._charts = Charts()
    return found
