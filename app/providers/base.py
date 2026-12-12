"""Provider contract: every search source is an authorized/public-domain catalog adapter."""

from __future__ import annotations

import abc
import ipaddress
import socket
import ssl
from datetime import date
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

MediaType = Literal["video", "audio", "text", "software", "image", "other"]


class RightsProvenance(BaseModel):
    """Why Clearstream may lawfully index a source. Mandatory for every source (see docs/SOURCES.md)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    license_name: str = Field(min_length=2, max_length=200, description="License/rights basis, e.g. 'GPL-2.0'")
    license_url: str | None = Field(None, max_length=500)
    statement: str = Field(min_length=20, max_length=1000, description="Rights statement shown with every result")
    evidence_url: str = Field(max_length=500, description="Public page documenting the rights basis")
    reviewed_by: str = Field(min_length=1, max_length=120, description="Administrator who approved the source")
    reviewed_on: date

    @field_validator("evidence_url", "license_url")
    @classmethod
    def _https(cls, value: str | None) -> str | None:
        if value is not None and (urlsplit(value).scheme != "https" or not urlsplit(value).hostname):
            raise ValueError("must be an https:// URL")
        return value


class SearchResult(BaseModel):
    """Normalized result schema shared by every source adapter."""

    discovery_only: bool = False
    id: str
    provider: str
    provider_name: str = Field(description="Human-readable source name")
    title: str
    description: str = ""
    media_type: MediaType = "other"
    year: int | None = None
    published: str | None = Field(None, description="Publication/release date (ISO 8601, date only)")
    creator: str | None = None
    poster_url: str | None = None
    backdrop_url: str | None = None
    details_url: str | None = None
    torrent_url: str | None = Field(None, description="Official .torrent URL published by the source")
    magnet_url: str | None = Field(None, description="Magnet URI published by the source (validated)")
    size_bytes: int | None = Field(None, ge=0)
    seeders: int | None = Field(None, ge=0)
    leechers: int | None = Field(None, ge=0)
    imdb_id: str | None = Field(None, description="IMDb ID reported by the indexer, when published")
    indexer: str | None = Field(None, max_length=120, description="Upstream indexer behind an aggregate source")
    license_name: str
    license_url: str | None = None
    license_caveat: str
    # docs/FAMILY-SAFE.md: the source says it is adult (its category or classification, or the name). Never sent to a
    # client: the source's own ``find``/``search`` and the routes leave such results out unless they are allowed.
    adult: bool = Field(False, exclude=True)
    # The local index (Bitmagnet) could not classify it ("Unknown", 8000): left out of a search without a media type
    # unless allowed (docs/FAMILY-SAFE.md), since adult releases it missed land there. Never sent to a client either.
    unclassified: bool = Field(False, exclude=True)


class SearchPage(BaseModel):
    provider: str
    results: list[SearchResult]
    total: int
    page: int
    page_size: int
    # Partial answers ("2 of 6 indexers were still searching"): shown with the results, unlike a ProviderError.
    notes: list[str] = Field(default_factory=list)


class ProviderInfo(BaseModel):
    id: str
    name: str
    description: str
    homepage: str
    media_types: list[MediaType]
    enabled: bool
    kind: str
    rights: RightsProvenance


class ProviderError(Exception):
    """Upstream provider failed or returned something unusable."""


def fetch_failure(exc: BaseException, status: int | None = None) -> str:
    """Why an upstream fetch failed, in a word for the log (day 28, docs/SECURITY.md "Day 28: why a fetch failed"):
    ``timeout``, ``dns``, ``refused``, ``tls``, ``connect``, ``dropped``, ``http_<status>`` or the exception's type.
    Read from the exception's type and its causes only, never its text, which can carry the URL (the search words)."""
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if status is not None and status != 200:
        return f"http_{status}"
    if isinstance(exc, httpx.ConnectError):
        # anyio raises "All connection attempts failed" from a group of each address's error: look in groups too.
        seen, causes = set(), [exc]
        while causes and len(seen) < 32:
            cause = causes.pop(0)
            if id(cause) in seen:
                continue
            seen.add(id(cause))
            if isinstance(cause, socket.gaierror):
                return "dns"
            if isinstance(cause, ConnectionRefusedError):
                return "refused"
            if isinstance(cause, ssl.SSLError):
                return "tls"
            causes += [c for c in (cause.__cause__, cause.__context__) if c is not None]
            causes += list(getattr(cause, "exceptions", ()))
        return "connect"
    if isinstance(exc, httpx.RemoteProtocolError | httpx.ReadError | httpx.WriteError):
        return "dropped"
    return type(exc).__name__


class Provider(abc.ABC):
    id: str
    name: str
    description: str
    homepage: str
    media_types: list[MediaType]
    rights: RightsProvenance
    kind: str = "builtin"
    allows_magnets: bool = False

    def __init__(self, http: httpx.AsyncClient) -> None:
        self.http = http

    @property
    @abc.abstractmethod
    def allowed_torrent_hosts(self) -> set[str]:
        """Hostnames (or parent domains) from which this provider's .torrent files may be fetched."""

    @property
    def image_hosts(self) -> set[str]:
        """Hosts poster/backdrop images may be loaded from (feeds the Content-Security-Policy)."""
        return set()

    @abc.abstractmethod
    async def search(self, query: str, *, media_type: str | None, page: int, page_size: int) -> SearchPage:
        ...

    def info(self, enabled: bool) -> ProviderInfo:
        return ProviderInfo(
            id=self.id,
            name=self.name,
            description=self.description,
            homepage=self.homepage,
            media_types=self.media_types,
            enabled=enabled,
            kind=self.kind,
            rights=self.rights,
        )


def host_allowed(host: str | None, allowed: set[str]) -> bool:
    if not host:
        return False
    host = host.lower().rstrip(".")
    return any(host == a or host.endswith("." + a) for a in allowed)


_INTERNAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa", ".intranet", ".corp")


_NAT64 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))
# Cycle 32 (PT-99): the IPv4-compatible ::/96 ("::127.0.0.1", "::a9fe:a9fe") and SIIT ::ffff:0:0:0/96
# ("::ffff:0:a9fe:a9fe") carry an IPv4 address too, but Python's ``is_global`` is True for them and no real host is
# reached that way (RFC 4291 deprecated the first; RFC 6145 keeps the second for translators), so they are refused.
_V4_CARRIERS = (ipaddress.ip_network("::/96"), ipaddress.ip_network("::ffff:0:0:0/96"))


def _global(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Global unicast only, with any IPv4 address carried inside an IPv6 one (mapped, NAT64, 6to4, Teredo) checked
    as itself. ``is_global`` alone is True for multicast (224.0.0.1, ff0e::1) and for NAT64's prefix."""
    if address.is_multicast or not address.is_global:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        if any(address in net for net in _V4_CARRIERS):
            return False
        inner = address.ipv4_mapped or address.sixtofour or (address.teredo[1] if address.teredo else None)
        if inner is None and any(address in net for net in _NAT64):
            inner = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
        if inner is not None:
            return _global(inner)
    return True


def public_https(url: str) -> bool:
    """Day 32 (docs/SECURITY.md "Day 32: the first nightly fuzz"): an https URL that names a public host, for a fetch
    whose address a third party chose (OpenSubtitles' download link). The host checked is the one httpx will connect to
    (``httpx.URL``), and it must be the host as written. httpx turns "169.254.169。254" (U+3002, U+FF0E, U+FF61 dots)
    into 169.254.169.254, so a URL that isn't ASCII is refused (a real link is percent-encoded). Refused: any other
    scheme, credentials, a port but 443, an address that isn't global unicast (loopback, private, link-local and the
    169.254.169.254 metadata address, CGNAT, multicast, reserved, IPv6 ULA/link-local, and an IPv4 address carried in
    IPv6: mapped, NAT64 64:ff9b::/96 and /48, 6to4, Teredo), "localhost", a one-label name, the usual internal suffixes
    and numeric forms resolvers read as addresses. Not caught: a public *name* that resolves to an internal address
    ("169.254.169.254.nip.io"), since nothing is looked up; this narrows the gap, it doesn't close it."""
    if not isinstance(url, str) or len(url) > 2048 or not url.isascii():
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
        target = httpx.URL(url)
    except (ValueError, httpx.InvalidURL):
        return False
    host = (parts.hostname or "").lower()
    if target.host.lower() != host or target.port not in (None, 443):  # what httpx dials is what was checked
        return False
    host = host.rstrip(".")
    if parts.scheme != "https" or not host or parts.username or parts.password or port not in (None, 443):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return _global(address)
    if host == "localhost" or "." not in host or host.endswith(_INTERNAL_SUFFIXES):
        return False
    # Numeric forms urlsplit leaves as names but resolvers read as addresses: "2852039166", "0xa9.0xfe.0xa9.0xfe",
    # "0251.0376.0251.0376", "169.254.43518". A public name always has a non-numeric last label.
    last = host.rsplit(".", 1)[-1]
    return not (last.isdigit() or last.startswith("0x"))
