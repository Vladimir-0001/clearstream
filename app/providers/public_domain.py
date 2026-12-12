"""Beta's only index while the public-domain downloader is on (day 32, docs/BETA-DOWNLOADS.md).

Takes the local index's place (``CLEARSTREAM_PUBLIC_DOMAIN_LIST``): the same provider id and name, the same
caching and health, but every Torznab question is answered from the bundled list, in memory, and every download is the
list's own pinned .torrent file. Nothing here touches the network, so a search on beta can find a listed film and
only a listed film; ``app/public_domain.py`` makes qBittorrent refuse everything else even if something got past this.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from app.providers.base import ProviderError, SearchResult
from app.providers.catalog import LocalIndexProvider
from app.public_domain import Entry, PublicDomainList

LINK = "public-domain:"  # a result's "download link"; ``_fetch_torrent`` answers it from the list, never the network
_WORD = re.compile(r"[a-z0-9]+")


def _words(text: str) -> list[str]:
    return _WORD.findall(text.casefold().replace("'", ""))


class PublicDomainIndex(LocalIndexProvider):
    def __init__(self, http: httpx.AsyncClient, lst: PublicDomainList, **kwargs: Any) -> None:
        super().__init__(http, "http://public-domain.invalid/", **kwargs)
        self.list = lst
        self.description = "A short list of public-domain and openly licensed films for testing downloads on beta."

    def matches(self, params: dict[str, str]) -> list[Entry]:
        """The listed films a Torznab question asks for: by IMDb id, else every query word in the title or an alias.
        Episodes and seasons never match (no listed title is a series); an empty query lists everything."""
        if params.get("t") == "tvsearch" or params.get("season") or params.get("ep"):
            return []
        imdb = params.get("imdbid", "").lower().removeprefix("tt").lstrip("0")
        if imdb:
            return [e for e in self.list.entries if e.imdb.lower().removeprefix("tt").lstrip("0") == imdb]
        wanted = _words(params.get("q", ""))
        found = []
        for e in self.list.entries:
            have = set(_words(" ".join([e.title, *e.aliases])))
            if all(w in have for w in wanted):
                found.append(e)
        return found

    def _result(self, e: Entry) -> tuple[SearchResult, str | None]:
        title = e.title if f"({e.year})" in e.title else f"{e.title} ({e.year})"
        result = self.result(
            title, e.infohash, magnet_url=e.magnet(), size_bytes=e.size, seeders=20, leechers=0,
            imdb_id=e.imdb, indexer="Public domain list", year=e.year, creator=e.creator or None,
            media_type="video", details_url=e.source,
        )
        result = result.model_copy(update={"license_name": e.license, "license_url": e.license_url,
                                           "license_caveat": "Public domain or openly licensed (beta's own list)."})
        return result, f"{LINK}{e.infohash}"

    async def _torznab_query(
        self, params: dict[str, str], limit: int, timeout: float | None, indexer: str | None, cap: float | None = None,
    ) -> tuple[list[tuple[SearchResult, str | None]], int]:
        rows = [self._result(e) for e in self.matches(params)]
        offset = int(params["offset"]) if params.get("offset", "").isdigit() else 0
        return rows[offset:offset + limit], len(rows)

    async def _fetch_torrent(self, token: str, limit: int) -> bytes | str:
        ref = self._whose(token)
        if ref is None:
            raise ProviderError("Search result expired; search again before downloading")
        infohash = ref[1].removeprefix(LINK)
        data = self.list.torrent_bytes(infohash) if ref[1].startswith(LINK) else None
        if data is None:
            raise ProviderError("That title is not on beta's public-domain list")
        return data
