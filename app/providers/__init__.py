"""Provider registry: only administrator-allowlisted, rights-documented catalogs are searchable."""

from __future__ import annotations

from pathlib import Path

import httpx

from app.config import Settings
from app.providers import linux_distros
from app.providers.base import (
    Provider,
    ProviderError,
    ProviderInfo,
    RightsProvenance,
    SearchPage,
    SearchResult,
    host_allowed,
)
from app.providers.declarative import DeclarativeProvider, LoadReport, bundled_source_files, load_sources
from app.providers.linux_distros import LinuxDistroProvider
from app.public_domain import PublicDomainList

__all__ = [
    "LoadReport",
    "Provider",
    "ProviderError",
    "ProviderInfo",
    "ProviderRegistry",
    "RightsProvenance",
    "SearchPage",
    "SearchResult",
    "build_registry",
    "host_allowed",
]


class ProviderRegistry:
    def __init__(self, providers: list[Provider], enabled: list[str], report: LoadReport | None = None) -> None:
        self.providers = {p.id: p for p in providers}
        self.enabled = [pid for pid in enabled if pid in self.providers]
        self.report = report or LoadReport()

    def get_enabled(self, provider_id: str) -> Provider | None:
        return self.providers.get(provider_id) if provider_id in self.enabled else None

    def describe(self) -> list[ProviderInfo]:
        return [p.info(p.id in self.enabled) for p in self.providers.values()]

    @property
    def image_hosts(self) -> set[str]:
        return {h for pid in self.enabled for h in self.providers[pid].image_hosts}


def source_files(settings: Settings) -> list[Path]:
    """Bundled safe defaults first, then the administrator's optional ``<config>/sources.json``."""
    return [*bundled_source_files(), settings.sources_file]


def build_registry(
    settings: Settings, http: httpx.AsyncClient, public_domain: PublicDomainList | None = None
) -> ProviderRegistry:
    allowlist = settings.providers_enabled
    providers: list[Provider] = []
    builtin_ids = {LinuxDistroProvider.id}
    if LinuxDistroProvider.id in allowlist:
        providers.append(
            LinuxDistroProvider(
                http,
                sources=linux_distros.load_sources(settings.config_dir),
                timeout=settings.provider_timeout_seconds,
                cache_seconds=settings.linux_cache_seconds,
            )
        )
    configs, report = load_sources(source_files(settings), allowlist, builtin_ids)
    providers += [DeclarativeProvider(http, c, cache_max_entries=settings.source_cache_max_entries) for c in configs]
    if LinuxDistroProvider.id in allowlist:
        report.loaded.insert(0, LinuxDistroProvider.id)
    from app.providers.catalog import LOCAL_INDEX_ID, CatalogProvider, LocalIndexProvider, load_catalogs

    catalogs = [c for c in load_catalogs(settings.config_dir / "catalogs.json") if c.id != LOCAL_INDEX_ID]
    local: list[str] = []
    if public_domain is not None:
        # Beta's downloader (docs/BETA-DOWNLOADS.md): the list answers in the local index's place, nothing else does
        from app.providers.public_domain import PublicDomainIndex

        providers.append(PublicDomainIndex(http, public_domain, name=settings.local_index_name,
                                           budget=settings.local_index_budget_seconds))
        local.append(LOCAL_INDEX_ID)
    elif settings.local_index_url:
        # The NAS's own index, asked before every other source (docs/LOCAL-INDEX.md). Settings-only: not in
        # catalogs.json, so a saved source can never replace it.
        providers.append(
            LocalIndexProvider(
                http,
                settings.local_index_url,
                name=settings.local_index_name,
                budget=settings.local_index_budget_seconds,
                timeout=settings.local_index_timeout_seconds,
                mirrors=settings.local_index_mirrors,
            )
        )
        local.append(LOCAL_INDEX_ID)
    providers += [CatalogProvider(http, c) for c in catalogs]
    report.loaded.extend([*local, *(c.id for c in catalogs)])
    return ProviderRegistry(providers, [*allowlist, *local, *(c.id for c in catalogs)], report)
