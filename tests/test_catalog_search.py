"""Typed search (/api/search) behind an aggregate (live audit round 2, finding 10).

The aggregate endpoint answers only when its slowest indexer does, so a typed search returned 0 results at the
20 s cap and said "results found so far are shown". Each indexer is now queried on its own and whatever answered
by the cap is merged.
"""

import asyncio

import httpx

import app.providers.catalog as catalog
from app.providers.catalog import CatalogConfig, CatalogProvider, SourceTimeout

URL = "http://index.example/api/v2.0/indexers/all/results/torznab"
INDEXERS = """<indexers>
<indexer id="fast" configured="true"><title>Fast</title><caps><searching><search available="yes" supportedParams="q"/>
</searching><categories><category id="2000"/><category id="5000"/></categories></caps></indexer>
<indexer id="slow" configured="true"><title>Slow</title><caps><searching><search available="yes" supportedParams="q"/>
</searching><categories><category id="2000"/></categories></caps></indexer>
<indexer id="music" configured="true"><title>Music</title><caps><searching><search available="yes" supportedParams="q"/>
</searching><categories><category id="3000"/></categories></caps></indexer>
</indexers>"""


def feed(*items):
    body = "".join(
        f'<item><title>{name}</title><guid>{name}</guid><torznab:attr name="seeders" value="{seeders}"/>'
        f'<torznab:attr name="infohash" value="{infohash}"/></item>'
        for name, seeders, infohash in items
    )
    return ('<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>'
            f"{body}</channel></rss>")


def provider_with(handler):
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return http, CatalogProvider(http, CatalogConfig(id="catalog_agg", name="Agg", url=URL))


def test_search_merges_the_indexers_that_answered_by_the_cap(monkeypatch):
    monkeypatch.setattr(catalog, "SEARCH_SECONDS", 0.3)
    asked = []

    async def handler(request):
        if request.url.params.get("t") == "indexers":
            return httpx.Response(200, text=INDEXERS)
        member = request.url.path.split("/indexers/")[1].split("/")[0]
        asked.append((member, request.url.params.get("cat")))
        if member == "slow":
            await asyncio.sleep(5)  # the aggregate would wait for this one
        return httpx.Response(200, text=feed(("Sintel 2010 1080p", 40, "a" * 40), ("Sintel 720p", 90, "b" * 40),
                                             ("Sintel dup", 5, "A" * 40)))

    async def run():
        http, provider = provider_with(handler)
        async with http:
            page = await asyncio.wait_for(provider.search("sintel", media_type="video", page=1, page_size=24), 2)
        return page, provider

    page, provider = asyncio.run(run())
    assert [r.title for r in page.results] == ["Sintel 720p", "Sintel 2010 1080p"]  # most seeded first, deduped
    assert all(r.torrent_url is None or r.torrent_url.startswith("catalog:") for r in page.results)
    assert sorted(m for m, _ in asked) == ["fast", "slow"]  # the music-only indexer can't carry video
    assert page.notes == ["1 of 2 indexers didn’t answer in time; results from the others are shown."]
    health = provider.health()
    assert health["slow"] == ["Slow"] and health["ok"] is True  # one slow indexer is not an outage


def test_search_with_no_answer_says_so_without_promising_results(monkeypatch):
    monkeypatch.setattr(catalog, "SEARCH_SECONDS", 0.2)

    async def handler(request):
        if request.url.params.get("t") == "indexers":
            return httpx.Response(200, text=INDEXERS)
        await asyncio.sleep(5)
        return httpx.Response(200, text=feed())

    async def run():
        http, provider = provider_with(handler)
        async with http:
            try:
                await asyncio.wait_for(provider.search("sintel", media_type="video", page=1, page_size=24), 2)
            except SourceTimeout as exc:
                return str(exc)
        return None

    message = asyncio.run(run())
    assert message is not None and "so far" not in message and "No indexer answered" in message


def test_api_search_shows_partial_results_with_a_note(authed, upstream, monkeypatch):
    monkeypatch.setattr(catalog, "SEARCH_SECONDS", 0.3)

    def handler(request):
        if request.url.params.get("t") == "indexers":
            return httpx.Response(200, text=INDEXERS)
        if "/indexers/slow/" in request.url.path:
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, text=feed(("Night of the Living Dead 1968", 12, "c" * 40)))

    upstream.routes["index.example/api/v2.0/indexers/all/results/torznab"] = handler
    upstream.routes["index.example/api/v2.0/indexers/fast/results/torznab"] = handler
    upstream.routes["index.example/api/v2.0/indexers/slow/results/torznab"] = handler
    assert authed.put("/api/catalogs", json={"id": "catalog_agg", "name": "Agg", "url": URL}).status_code == 204
    data = authed.get("/api/search", params={"provider": "catalog_agg", "q": "night of the living dead 1968",
                                             "media_type": "video"}).json()
    assert [r["title"] for r in data["results"]] == ["Night of the Living Dead 1968"]
    assert [e["message"] for e in data["errors"]] == [
        "1 of 2 indexers didn’t answer in time; results from the others are shown."]
