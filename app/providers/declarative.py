"""Generic declarative JSON source adapters.

Many lawful catalogs (public-domain archives, official distribution release feeds) publish search
results as JSON with similar fields. Instead of writing code per source, an administrator describes
the source in JSON: endpoint, query/filter parameters, pagination, and a mapping from the source's
fields onto Clearstream's normalized :class:`SearchResult`.

Safety properties enforced here (see docs/SOURCES.md):

* Every source MUST carry rights/license provenance; configs without it are rejected.
* A source is only instantiated when its id is on the administrator allowlist
  (``CLEARSTREAM_PROVIDERS_ENABLED``).
* Every outbound URL (API endpoint, .torrent, poster/backdrop, details) must be HTTPS on one of the
  source's ``allowed_hosts``; anything else is dropped. IP literals and single-label hosts are refused.
* Responses are size-capped, time-limited, never follow redirects, and every mapped item is
  validated (bad items are dropped, not passed through).
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import time
from collections import OrderedDict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.providers.base import (
    MediaType,
    Provider,
    ProviderError,
    RightsProvenance,
    SearchPage,
    SearchResult,
    host_allowed,
)
from app.providers.catalog import ASKING
from app.torrentfile import InvalidTorrentError, validate_magnet

log = logging.getLogger(__name__)
# Day 27 (docs/SECURITY.md "Day 27: the manifest's debt"): each member's pages are its own (ASKING, as the local index's
# answers), in its own budget: B's search of a term A searched waited for the source, as a cold one does.
MEMBER_PAGES = 32

BUNDLED_DIR = Path(__file__).resolve().parent.parent / "sources"
MEDIA_TYPES: tuple[MediaType, ...] = ("video", "audio", "text", "software", "image", "other")
URL_FIELDS = {"torrent_url", "poster_url", "backdrop_url", "details_url", "license_url"}
_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z0-9_.]+)\}")
_HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_TAG_RE = re.compile(r"<[^>]+>")
_LUCENE_SPECIAL = re.compile(r'[+\-&|!(){}\[\]^"~*?:\\/]')
_LUCENE_OPS = re.compile(r"\b(AND|OR|NOT|TO)\b")

Transform = Literal["text", "strip_html", "int", "lower", "date", "license_from_url"]


class SourceConfigError(ValueError):
    """A source configuration is invalid and was rejected."""


# --------------------------------------------------------------------------- config schema


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FieldSpec(_Strict):
    """How to derive one normalized field from a source item.

    ``path``: dot path into the item (``a.b.0.c``). Lists are reduced to their first element.
    ``template``: string with ``{dot.path}`` placeholders (URL-encoded for URL fields). Used instead of path.
    ``values``: map raw string values to normalized ones (e.g. ``"movies": "video"``).
    ``pattern``: regex the raw value must fully match, otherwise the field is treated as missing.
    """

    path: str | None = None
    template: str | None = Field(None, max_length=1000)
    default: str | int | None = None
    values: dict[str, str] | None = None
    pattern: str | None = Field(None, max_length=300)
    transform: Transform | None = None

    @model_validator(mode="after")
    def _one_source(self) -> FieldSpec:
        if (self.path is None) == (self.template is None) and self.default is None:
            raise ValueError("field mapping needs exactly one of 'path' or 'template' (or only a 'default')")
        if self.pattern is not None:
            try:
                re.compile(self.pattern)
            except re.error as exc:
                raise ValueError(f"invalid pattern: {exc}") from exc
        return self


class FieldMappings(_Strict):
    """Mapping from normalized SearchResult fields to source fields. ``title`` is mandatory."""

    id: FieldSpec | None = None
    title: FieldSpec
    description: FieldSpec | None = None
    media_type: FieldSpec | None = None
    creator: FieldSpec | None = None
    size_bytes: FieldSpec | None = None
    seeders: FieldSpec | None = None
    leechers: FieldSpec | None = None
    torrent_url: FieldSpec | None = None
    magnet_url: FieldSpec | None = None
    poster_url: FieldSpec | None = None
    backdrop_url: FieldSpec | None = None
    details_url: FieldSpec | None = None
    published: FieldSpec | None = None
    license_name: FieldSpec | None = None
    license_url: FieldSpec | None = None

    @model_validator(mode="after")
    def _downloadable(self) -> FieldMappings:
        if self.torrent_url is None and self.magnet_url is None:
            raise ValueError("fields must map 'torrent_url' and/or 'magnet_url'")
        return self


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def _coerce_field_specs(value: object) -> object:
    # Allow the shorthand  "title": "some.path"
    if isinstance(value, dict):
        return {k: ({"path": v} if isinstance(v, str) else v) for k, v in value.items()}
    return value


class MediaTypeFilter(_Strict):
    """How a requested media type is sent upstream.

    ``values`` maps normalized media types to upstream values. Requested types missing from ``values``
    yield an empty page (the source doesn't carry them). ``any`` is used when no type is requested.
    The value is sent as query parameter ``param`` and/or substituted for ``{media_type}`` in the
    query template.
    """

    param: str | None = Field(None, max_length=64)
    values: dict[MediaType, str]
    any: str | None = Field(None, max_length=500)


class QueryConfig(_Strict):
    param: str | None = Field(None, max_length=64, description="Upstream query parameter; null = filter locally")
    template: str = Field("{query}", max_length=1000)
    empty_value: str = Field("", max_length=200, description="Substituted for {query} when the user query is empty")
    sanitize: Literal["none", "lucene"] = "none"
    max_length: int = Field(200, ge=1, le=500)


class PaginationConfig(_Strict):
    style: Literal["page", "offset", "none"] = "none"
    page_param: str | None = Field(None, max_length=64)
    size_param: str | None = Field(None, max_length=64)
    offset_param: str | None = Field(None, max_length=64)
    first_page: int = Field(1, ge=0, le=1)
    max_page_size: int = Field(50, ge=1, le=200)
    total_path: str | None = None

    @model_validator(mode="after")
    def _params(self) -> PaginationConfig:
        if self.style == "page" and not (self.page_param and self.size_param):
            raise ValueError("pagination style 'page' requires page_param and size_param")
        if self.style == "offset" and not (self.offset_param and self.size_param):
            raise ValueError("pagination style 'offset' requires offset_param and size_param")
        return self


class ItemFilter(_Strict):
    """Keep only items whose ``path`` equals ``equals`` (e.g. ``available == true``)."""

    path: str
    equals: str | int | bool


def _default_media_types() -> list[MediaType]:
    return ["other"]


class SourceConfig(_Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")
    name: str = Field(min_length=2, max_length=80)
    description: str = Field("", max_length=400)
    homepage: str
    endpoint: str
    allowed_hosts: list[str] = Field(min_length=1, max_length=20)
    rights: RightsProvenance
    media_types: list[MediaType] = Field(default_factory=_default_media_types)
    default_media_type: MediaType = "other"
    allow_magnets: bool = False
    static_params: list[tuple[str, str]] = Field(default_factory=list, max_length=50)
    query: QueryConfig = Field(default_factory=QueryConfig)
    media_type_filter: MediaTypeFilter | None = None
    pagination: PaginationConfig = Field(default_factory=PaginationConfig)
    results_path: str = ""
    item_filter: ItemFilter | None = None
    fields: FieldMappings
    timeout_seconds: float = Field(12.0, gt=0, le=60)
    cache_ttl_seconds: int = Field(300, ge=0, le=86_400)
    max_response_bytes: int = Field(2 * 1024**2, ge=1024, le=20 * 1024**2)
    max_items: int = Field(500, ge=1, le=5000)

    @model_validator(mode="before")
    @classmethod
    def _require_rights(cls, data: object) -> object:
        # Fail with an explicit, admin-friendly message instead of a generic "field required".
        if isinstance(data, dict) and not data.get("rights"):
            raise ValueError("rights/license provenance is required for every source ('rights' block missing)")
        if isinstance(data, dict) and "fields" in data:
            data = {**data, "fields": _coerce_field_specs(data["fields"])}
        return data

    @field_validator("allowed_hosts")
    @classmethod
    def _hosts(cls, hosts: list[str]) -> list[str]:
        cleaned = []
        for host in hosts:
            h = host.strip().lower().rstrip(".")
            if _is_ip_literal(h):
                raise ValueError(f"allowed host {host!r}: IP literals are not allowed")
            if not _HOST_RE.match(h) or h.endswith((".local", ".internal", ".localhost", ".lan", ".home.arpa")):
                raise ValueError(f"allowed host {host!r} must be a public DNS name (no wildcards/ports/LAN names)")
            cleaned.append(h)
        return cleaned

    @model_validator(mode="after")
    def _urls(self) -> SourceConfig:
        for label, url in (("endpoint", self.endpoint), ("homepage", self.homepage)):
            parts = urlsplit(url)
            if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
                raise ValueError(f"{label} must be an https:// URL without credentials")
        if not host_allowed(urlsplit(self.endpoint).hostname, set(self.allowed_hosts)):
            raise ValueError("endpoint host must be listed in allowed_hosts")
        if self.query.param is None and self.pagination.style != "none":
            raise ValueError("local query filtering (query.param null) requires pagination style 'none'")
        if self.fields.torrent_url is None and not self.allow_magnets:
            raise ValueError("a source without a torrent_url mapping must set allow_magnets: true")
        return self


class SourcesFile(_Strict):
    sources: list[dict[str, Any]] = Field(max_length=100)


# --------------------------------------------------------------------------- loading


class LoadReport(BaseModel):
    """Outcome of loading source configs, surfaced to admins via the API and CLI."""

    loaded: list[str] = Field(default_factory=list)
    not_allowlisted: list[str] = Field(default_factory=list)
    rejected: list[dict[str, str]] = Field(default_factory=list)


def _format_validation(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors()[:5]:
        loc = ".".join(str(p) for p in err.get("loc", ()))
        parts.append(f"{loc}: {err.get('msg')}" if loc else str(err.get("msg")))
    return "; ".join(parts)


def parse_source(raw: object) -> SourceConfig:
    """Validate a single source config; raises :class:`SourceConfigError` with a readable reason."""
    if not isinstance(raw, dict):
        raise SourceConfigError("source must be a JSON object")
    try:
        return SourceConfig.model_validate(raw)
    except ValidationError as exc:
        raise SourceConfigError(_format_validation(exc)) from exc


def read_source_files(paths: list[Path]) -> list[tuple[str, object]]:
    """Return ``(origin, raw_config)`` pairs from each existing file (``{"sources": [...]}``)."""
    entries: list[tuple[str, object]] = []
    for path in paths:
        if not path.is_file():
            continue
        try:
            doc = SourcesFile.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            entries.append((str(path), SourceConfigError(f"unreadable sources file: {exc.__class__.__name__}")))
            continue
        entries.extend((str(path), item) for item in doc.sources)
    return entries


def bundled_source_files() -> list[Path]:
    return sorted(BUNDLED_DIR.glob("*.json"))


def load_sources(
    paths: list[Path], allowlist: list[str], reserved_ids: set[str]
) -> tuple[list[SourceConfig], LoadReport]:
    """Validate all configs and keep only allowlisted ones. Never raises for bad configs."""
    report = LoadReport()
    configs: list[SourceConfig] = []
    seen = set(reserved_ids)
    for origin, raw in read_source_files(paths):
        source_id = str(raw.get("id", "?")) if isinstance(raw, dict) else "?"
        try:
            if isinstance(raw, SourceConfigError):
                raise raw
            cfg = parse_source(raw)
            if cfg.id in seen:
                raise SourceConfigError("duplicate source id (ids must be unique across all source files)")
        except SourceConfigError as exc:
            report.rejected.append({"id": source_id, "origin": origin, "reason": str(exc)})
            log.error("source config rejected", extra={"source": source_id, "origin": origin, "reason": str(exc)})
            continue
        seen.add(cfg.id)
        if cfg.id not in allowlist:
            report.not_allowlisted.append(cfg.id)
            continue
        configs.append(cfg)
        report.loaded.append(cfg.id)
    return configs, report


# --------------------------------------------------------------------------- mapping helpers


def get_path(obj: Any, path: str) -> Any:
    """Resolve ``a.b.0.c``; an empty path returns ``obj``. Missing segments yield ``None``."""
    if not path:
        return obj
    cur = obj
    for seg in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(seg)
        elif isinstance(cur, list) and seg.isdigit():
            idx = int(seg)
            cur = cur[idx] if idx < len(cur) else None
        else:
            return None
        if cur is None:
            return None
    return cur


def _scalar(value: Any) -> Any:
    if isinstance(value, list):
        return value[0] if value else None
    return value


def sanitize_lucene(query: str) -> str:
    cleaned = _LUCENE_OPS.sub(" ", _LUCENE_SPECIAL.sub(" ", query))
    return " ".join(cleaned.split())


def license_from_url(url: str | None) -> str | None:
    if not url:
        return None
    u = url.lower()
    if "publicdomain/zero" in u:
        return "CC0 1.0 (Public Domain Dedication)"
    if "publicdomain" in u:
        return "Public Domain Mark"
    match = re.search(r"creativecommons\.org/licenses/([a-z-]+)/([\d.]+)", u)
    if match:
        return f"CC {match.group(1).upper()} {match.group(2)}"
    return None


def _clean_text(value: str, limit: int) -> str:
    text = " ".join(_TAG_RE.sub(" ", value).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _parse_date(value: Any) -> str | None:
    if isinstance(value, int | float) and not isinstance(value, bool):
        if 1000 <= value <= 9999:
            return f"{int(value):04d}-01-01"
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    s = value.strip()
    if re.fullmatch(r"\d{4}", s):
        return f"{s}-01-01"
    try:
        return date.fromisoformat(s[:10]).isoformat()
    except ValueError:
        try:
            return datetime.fromisoformat(s.replace("Z", "+00:00")).date().isoformat()
        except ValueError:
            return None


def _apply_transform(value: Any, transform: Transform | None) -> Any:
    if value is None or transform is None:
        return value
    if transform in {"text", "strip_html"}:
        return value if isinstance(value, str) else str(value)
    if transform == "lower":
        return str(value).lower()
    if transform == "int":
        try:
            n = int(float(value))
        except (TypeError, ValueError, OverflowError):
            return None
        return n if n >= 0 else None
    if transform == "date":
        return _parse_date(value)
    if transform == "license_from_url":
        return license_from_url(str(value))
    return value


def resolve_field(spec: FieldSpec | None, item: Any, *, url_field: bool = False) -> Any:
    if spec is None:
        return None
    if spec.template is not None:
        missing = False

        def sub(match: re.Match[str]) -> str:
            nonlocal missing
            raw = _scalar(get_path(item, match.group(1)))
            if raw is None or isinstance(raw, dict | list) or str(raw) == "":
                missing = True
                return ""
            text = str(raw)
            return quote(text, safe="-._~") if url_field else text

        value: Any = _PLACEHOLDER_RE.sub(sub, spec.template)
        if missing:
            value = None
    elif spec.path is not None:
        value = _scalar(get_path(item, spec.path))
        if isinstance(value, dict | list):
            value = None
    else:
        value = None
    if value is not None and spec.pattern is not None and not re.fullmatch(spec.pattern, str(value)):
        value = None
    if value is not None and spec.values is not None:
        value = spec.values.get(str(value), spec.values.get("*"))
    value = _apply_transform(value, spec.transform)
    if value is None or value == "":
        value = spec.default
    return value


# --------------------------------------------------------------------------- cache


class TTLCache:
    """Tiny LRU+TTL cache for upstream pages (per source, per process)."""

    def __init__(self, ttl: float, max_entries: int = 256) -> None:
        self.ttl = ttl
        self.max_entries = max_entries
        self._data: OrderedDict[tuple[Any, ...], tuple[float, Any]] = OrderedDict()

    def get(self, key: tuple[Any, ...]) -> Any | None:
        hit = self._data.get(key)
        if hit is None:
            return None
        if time.monotonic() - hit[0] > self.ttl:
            del self._data[key]
            return None
        self._data.move_to_end(key)
        return hit[1]

    def set(self, key: tuple[Any, ...], value: Any, budget: int | None = None) -> None:
        """``budget``: the key's first part is whose it is, and only that owner's oldest entries past ``budget`` go
        (no owner's entries evict another's); None: one LRU of ``max_entries``."""
        if self.ttl <= 0:
            return
        self._data[key] = (time.monotonic(), value)
        self._data.move_to_end(key)
        if budget is not None:
            mine = [k for k in self._data if k[0] == key[0]]
            for old in mine[:max(0, len(mine) - budget)]:
                del self._data[old]
            return
        while len(self._data) > self.max_entries:
            self._data.popitem(last=False)


# --------------------------------------------------------------------------- provider


class DeclarativeProvider(Provider):
    """A :class:`Provider` fully described by a validated :class:`SourceConfig`."""

    kind = "declarative"

    def __init__(self, http: httpx.AsyncClient, config: SourceConfig, *, cache_max_entries: int = 256) -> None:
        super().__init__(http)
        self.config = config
        self.id = config.id
        self.name = config.name
        self.description = config.description
        self.homepage = config.homepage
        self.media_types = list(config.media_types)
        self.rights = config.rights
        self.allows_magnets = config.allow_magnets
        self.cache = TTLCache(config.cache_ttl_seconds, cache_max_entries)
        self._locks: dict[tuple[Any, ...], asyncio.Lock] = {}

    @property
    def allowed_torrent_hosts(self) -> set[str]:
        return set(self.config.allowed_hosts)

    @property
    def image_hosts(self) -> set[str]:
        fields = self.config.fields
        return set(self.config.allowed_hosts) if (fields.poster_url or fields.backdrop_url) else set()

    # --- request building ---
    def build_params(
        self, query: str, media_type: str | None, page: int, page_size: int
    ) -> list[tuple[str, str]] | None:
        """Return upstream query params, or ``None`` if the requested media type is unsupported."""
        cfg = self.config
        params: list[tuple[str, str]] = list(cfg.static_params)
        mt_value: str | None = None
        if cfg.media_type_filter is not None:
            if media_type:
                mt_value = next((v for k, v in cfg.media_type_filter.values.items() if k == media_type), None)
                if mt_value is None:
                    return None
            else:
                mt_value = cfg.media_type_filter.any
            if cfg.media_type_filter.param and mt_value:
                params.append((cfg.media_type_filter.param, mt_value))
        elif media_type and media_type not in cfg.media_types:
            return None
        if cfg.query.param:
            q = query[: cfg.query.max_length]
            if cfg.query.sanitize == "lucene":
                q = sanitize_lucene(q)
            q = q.strip() or cfg.query.empty_value
            # Substitute media type first so user text can never inject a placeholder.
            rendered = cfg.query.template.replace("{media_type}", mt_value or "")
            rendered = rendered.replace("{query}", q)
            if rendered.strip():
                params.append((cfg.query.param, rendered))
        pg = cfg.pagination
        size = min(page_size, pg.max_page_size)
        if pg.style == "page":
            params += [(str(pg.page_param), str(page - 1 + pg.first_page)), (str(pg.size_param), str(size))]
        elif pg.style == "offset":
            params += [(str(pg.offset_param), str((page - 1) * size)), (str(pg.size_param), str(size))]
        return params

    async def _fetch_json(self, params: list[tuple[str, str]]) -> Any:
        cfg = self.config
        try:
            async with self.http.stream(
                "GET",
                cfg.endpoint,
                params=httpx.QueryParams(tuple(params)),
                timeout=cfg.timeout_seconds,
                follow_redirects=False,
                headers={"Accept": "application/json"},
            ) as resp:
                if resp.status_code != 200:
                    raise ProviderError(f"{cfg.name} returned HTTP {resp.status_code}")
                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.aiter_bytes():
                    total += len(chunk)
                    if total > cfg.max_response_bytes:
                        raise ProviderError(f"{cfg.name} response exceeded {cfg.max_response_bytes} bytes")
                    chunks.append(chunk)
        except httpx.TimeoutException as exc:
            raise ProviderError(f"{cfg.name} timed out") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"{cfg.name} request failed: {exc.__class__.__name__}") from exc
        try:
            return json.loads(b"".join(chunks))
        except ValueError as exc:
            raise ProviderError(f"{cfg.name} returned invalid JSON") from exc

    # --- mapping/validation ---
    def _safe_url(self, value: Any) -> str | None:
        if not isinstance(value, str) or len(value) > 2048:
            return None
        try:
            parts = urlsplit(value)
        except ValueError:  # day 32 fuzz class: one item's "https://[x" crashed the whole source's search
            return None
        if parts.scheme != "https" or parts.username or parts.password:
            return None
        return value if host_allowed(parts.hostname, set(self.config.allowed_hosts)) else None

    def map_item(self, item: Any) -> SearchResult | None:
        """Normalize and validate one upstream item; ``None`` means the item is dropped."""
        if not isinstance(item, dict):
            return None
        cfg = self.config
        f = cfg.fields
        if cfg.item_filter is not None and _scalar(get_path(item, cfg.item_filter.path)) != cfg.item_filter.equals:
            return None
        title_raw = resolve_field(f.title, item)
        if not isinstance(title_raw, str | int | float) or not str(title_raw).strip():
            return None
        title = _clean_text(str(title_raw), 200)

        torrent_url = self._safe_url(resolve_field(f.torrent_url, item, url_field=True))
        magnet_url: str | None = None
        info_hash: str | None = None
        if cfg.allow_magnets:
            magnet_raw = resolve_field(f.magnet_url, item)
            if isinstance(magnet_raw, str):
                try:
                    info_hash = validate_magnet(magnet_raw).info_hash
                    magnet_url = magnet_raw.strip()
                except InvalidTorrentError:
                    magnet_url = None
        if torrent_url is None and magnet_url is None:
            return None  # nothing lawful-and-verifiable to download

        ident = resolve_field(f.id, item)
        if ident is None and f.id is not None:
            return None  # an id mapping exists but the value failed validation (e.g. pattern)
        ident = str(ident) if ident is not None else (info_hash or torrent_url or title)
        ident = re.sub(r"[^A-Za-z0-9._:-]", "_", ident)[:200]

        media_raw = resolve_field(f.media_type, item)
        media_type: MediaType = media_raw if media_raw in MEDIA_TYPES else cfg.default_media_type

        description = resolve_field(f.description, item)
        creator = resolve_field(f.creator, item)
        published = _parse_date(resolve_field(f.published, item))
        license_url = self._license_url(resolve_field(f.license_url, item, url_field=True))
        license_name = resolve_field(f.license_name, item)
        if not isinstance(license_name, str) or not license_name.strip():
            license_name = license_from_url(license_url) or cfg.rights.license_name

        return SearchResult(
            id=f"{cfg.id}:{ident}",
            provider=cfg.id,
            provider_name=cfg.name,
            title=title,
            description=_clean_text(description, 600) if isinstance(description, str) else "",
            media_type=media_type,
            year=int(published[:4]) if published else None,
            published=published,
            creator=_clean_text(str(creator), 120) if isinstance(creator, str | int) and str(creator) else None,
            poster_url=self._safe_url(resolve_field(f.poster_url, item, url_field=True)),
            backdrop_url=self._safe_url(resolve_field(f.backdrop_url, item, url_field=True)),
            details_url=self._safe_url(resolve_field(f.details_url, item, url_field=True)),
            torrent_url=torrent_url,
            magnet_url=magnet_url,
            size_bytes=_apply_transform(resolve_field(f.size_bytes, item), "int"),
            seeders=_apply_transform(resolve_field(f.seeders, item), "int"),
            leechers=_apply_transform(resolve_field(f.leechers, item), "int"),
            license_name=_clean_text(license_name, 200),
            license_url=license_url or cfg.rights.license_url,
            license_caveat=cfg.rights.statement,
        )

    @staticmethod
    def _license_url(value: Any) -> str | None:
        # License deeds live on third-party hosts (e.g. creativecommons.org); accept any http(s) URL
        # for display only. It is rendered as a link and never fetched by the server.
        if not isinstance(value, str) or len(value) > 500:
            return None
        try:
            return value if urlsplit(value).scheme in {"http", "https"} else None
        except ValueError:  # day 32: "https://[x" drops the link, never the item or the search
            return None

    # --- search ---
    async def _page(self, params: list[tuple[str, str]]) -> tuple[list[SearchResult], int | None]:
        # Whose (ASKING: a member's typed search or release lookup; None: the server's), so a member's page is never
        # answered, joined or evicted by another's (day 27).
        asking = ASKING.get()
        key = (asking, *params)
        budget = self.cache.max_entries if asking is None else MEMBER_PAGES
        cached = self.cache.get(key)
        if cached is not None:
            return cached  # type: ignore[no-any-return]
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            cached = self.cache.get(key)
            if cached is not None:
                return cached  # type: ignore[no-any-return]
            payload = await self._fetch_json(params)
            raw_items = get_path(payload, self.config.results_path)
            if not isinstance(raw_items, list):
                raise ProviderError(f"{self.config.name} returned an unexpected payload (no result list)")
            results = [r for r in (self.map_item(i) for i in raw_items[: self.config.max_items]) if r is not None]
            dropped = min(len(raw_items), self.config.max_items) - len(results)
            if dropped:
                log.info("source items dropped by validation", extra={"source": self.id, "dropped": dropped})
            total_path = self.config.pagination.total_path
            total = _apply_transform(get_path(payload, total_path), "int") if total_path else None
            value = (results, total)
            self.cache.set(key, value, budget)
            self._locks.pop(key, None)
            return value

    async def search(self, query: str, *, media_type: str | None, page: int, page_size: int) -> SearchPage:
        cfg = self.config
        size = min(page_size, cfg.pagination.max_page_size)
        params = self.build_params(query, media_type, page, page_size)
        if params is None:
            return SearchPage(provider=self.id, results=[], total=0, page=page, page_size=size)
        if cfg.pagination.style == "none":
            # Whole catalog in one response: filter and paginate locally.
            items, _ = await self._page(params)
            if cfg.query.param is None:
                tokens = query.lower().split()
                items = [r for r in items if all(t in f"{r.title} {r.description}".lower() for t in tokens)]
            if media_type:
                items = [r for r in items if r.media_type == media_type]
            start = (page - 1) * size
            return SearchPage(provider=self.id, results=items[start : start + size], total=len(items), page=page,
                              page_size=size)
        items, total = await self._page(params)
        if total is None:
            # Unknown total: advertise one more page while upstream keeps returning full pages.
            total = (page - 1) * size + len(items) + (1 if len(items) >= size else 0)
        return SearchPage(provider=self.id, results=items, total=total, page=page, page_size=size)
