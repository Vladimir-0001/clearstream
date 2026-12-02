"""Official Linux distribution torrent catalog.

Scrapes only the distributions' own published download/torrent index pages for ``.torrent`` links.
The source list is configurable via ``<config_dir>/linux_sources.json`` (same shape as DEFAULT_SOURCES).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

import httpx

from app.providers.base import MediaType, Provider, ProviderError, RightsProvenance, SearchPage, SearchResult

log = logging.getLogger(__name__)

_HREF_RE = re.compile(r'href\s*=\s*["\']([^"\'<>]+)["\']', re.IGNORECASE)


@dataclass(frozen=True)
class DistroSource:
    id: str
    name: str
    homepage: str
    index_url: str
    link_pattern: str
    license_name: str = "Free and open-source software (GPL and other OSI licenses)"


DEFAULT_SOURCES: list[DistroSource] = [
    DistroSource(
        "debian", "Debian", "https://www.debian.org",
        "https://cdimage.debian.org/debian-cd/current/amd64/bt-cd/", r"debian-[\d.]+-amd64-netinst\.iso\.torrent$",
    ),
    DistroSource(
        "ubuntu", "Ubuntu", "https://ubuntu.com",
        "https://releases.ubuntu.com/24.04/", r"ubuntu-[\d.]+-(desktop|live-server)-amd64\.iso\.torrent$",
    ),
    DistroSource(
        "fedora", "Fedora", "https://fedoraproject.org",
        "https://torrent.fedoraproject.org/", r"/torrents/Fedora-[\w.-]+-x86_64-[\w.-]+\.torrent$",
    ),
    DistroSource(
        "linuxmint", "Linux Mint", "https://linuxmint.com",
        "https://linuxmint.com/torrents/", r"linuxmint-[\d.]+-[a-z]+-64bit\.iso\.torrent$",
    ),
    DistroSource(
        "archlinux", "Arch Linux", "https://archlinux.org",
        "https://archlinux.org/releng/releases/", r"/releng/releases/[\d.]+/torrent/$",
    ),
]

CAVEAT = (
    "Fetched from the distribution's official torrent index. Software is free/open source; "
    "names and logos are trademarks of their owners. Verify checksums/signatures from the official site."
)

RIGHTS = RightsProvenance(
    license_name="Free and open-source software (GPL and other OSI licenses)",
    license_url="https://opensource.org/licenses",
    statement=CAVEAT,
    evidence_url="https://www.debian.org/social_contract#guidelines",
    reviewed_by="Clearstream maintainers (bundled default)",
    reviewed_on=date(2026, 9, 30),
)


def load_sources(config_dir: Path) -> list[DistroSource]:
    path = config_dir / "linux_sources.json"
    if not path.is_file():
        return DEFAULT_SOURCES
    try:
        raw = json.loads(path.read_text())
        sources = [DistroSource(**item) for item in raw]
        for s in sources:
            if urlsplit(s.index_url).scheme != "https":
                raise ValueError(f"{s.id}: index_url must be https")
        return sources
    except (OSError, ValueError, TypeError) as exc:
        log.error("invalid linux_sources.json; using defaults", extra={"error": str(exc)})
        return DEFAULT_SOURCES


def extract_torrent_links(html: str, source: DistroSource) -> list[str]:
    pattern = re.compile(source.link_pattern)
    index_host = urlsplit(source.index_url).hostname
    links: list[str] = []
    for href in _HREF_RE.findall(html):
        url = urljoin(source.index_url, href.strip())
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname != index_host:
            continue  # only same-host, TLS links from the official index
        if pattern.search(parts.path) and url not in links:
            links.append(url)
    return links


def title_from_url(url: str, source: DistroSource) -> str:
    path = unquote(urlsplit(url).path).rstrip("/")
    if path.endswith("/torrent"):  # archlinux style: /releng/releases/<ver>/torrent
        return f"{source.name} {path.split('/')[-2]}"
    name = path.split("/")[-1]
    for suffix in (".torrent", ".iso"):
        name = name.removesuffix(suffix)
    return name


class LinuxDistroProvider(Provider):
    id = "linux_distros"
    name = "Official Linux distributions"
    description = "Installer images published as torrents by Debian, Ubuntu, Fedora, Linux Mint and Arch."
    homepage = "https://distrowatch.com"
    rights = RIGHTS

    def __init__(
        self, http: httpx.AsyncClient, *, sources: list[DistroSource], timeout: float, cache_seconds: int
    ) -> None:
        super().__init__(http)
        self.media_types: list[MediaType] = ["software"]
        self.sources = sources
        self.timeout = timeout
        self.cache_seconds = cache_seconds
        self._cache: tuple[float, list[SearchResult]] | None = None
        self._lock = asyncio.Lock()

    @property
    def allowed_torrent_hosts(self) -> set[str]:
        return {h for s in self.sources if (h := urlsplit(s.index_url).hostname)}

    async def _fetch_source(self, source: DistroSource) -> list[SearchResult]:
        try:
            resp = await self.http.get(source.index_url, timeout=self.timeout)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            log.warning("distro index fetch failed", extra={"distro": source.id, "error": exc.__class__.__name__})
            return []
        results = []
        for url in extract_torrent_links(resp.text, source):
            title = title_from_url(url, source)
            results.append(
                SearchResult(
                    id=f"{self.id}:{source.id}:{title}",
                    provider=self.id,
                    provider_name=source.name,
                    title=title,
                    description=f"Official {source.name} release image distributed via BitTorrent.",
                    media_type="software",
                    creator=source.name,
                    details_url=source.homepage,
                    torrent_url=url,
                    license_name=source.license_name,
                    license_url=None,
                    license_caveat=CAVEAT,
                )
            )
        return results

    async def catalog(self) -> list[SearchResult]:
        async with self._lock:
            now = time.monotonic()
            if self._cache and now - self._cache[0] < self.cache_seconds:
                return self._cache[1]
            batches = await asyncio.gather(*(self._fetch_source(s) for s in self.sources))
            items = [item for batch in batches for item in batch]
            if not items and self.sources:
                raise ProviderError("No official distribution index could be reached")
            self._cache = (now, items)
            return items

    async def search(self, query: str, *, media_type: str | None, page: int, page_size: int) -> SearchPage:
        if media_type and media_type != "software":
            return SearchPage(provider=self.id, results=[], total=0, page=page, page_size=page_size)
        items = await self.catalog()
        tokens = query.lower().split()
        matched = [
            r for r in items if all(t in f"{r.title} {r.provider_name}".lower() for t in tokens)
        ]
        start = (page - 1) * page_size
        return SearchPage(
            provider=self.id, results=matched[start : start + page_size], total=len(matched), page=page,
            page_size=page_size,
        )
