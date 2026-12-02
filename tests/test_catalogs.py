"""Catalog metadata tests; no real indexers or download clients are contacted."""

import httpx

from app.providers.catalog import SEARCH_SECONDS
from tests.conftest import login, make_torrent

MAGNET = "magnet:?xt=urn:btih:" + "ab" * 20 + "&dn=Example+Linux"


def test_list_persists_and_can_download(authed, settings, make_client, fake_qbit):
    body = {"id": "catalog_test", "name": "My list", "magnets": [MAGNET, MAGNET]}
    assert authed.put("/api/catalogs", json=body).status_code == 204
    results = authed.get("/api/search", params={"provider": "catalog_test", "q": "Linux"}).json()
    assert results["total"] == 1
    assert results["results"][0]["discovery_only"] is False
    assert results["results"][0]["magnet_url"] == MAGNET
    blocked = authed.post(
        "/api/torrents/from-result",
        json={
            "provider": "catalog_test",
            "magnet_url": MAGNET,
            "attest_rights": True,
        },
    )
    assert blocked.status_code == 201
    assert len(fake_qbit.added) == 1
    fresh = make_client(settings)
    login(fresh)
    assert fresh.get("/api/catalogs").json()[0]["items"] == 1
    assert fresh.delete("/api/catalogs/catalog_test").status_code == 204
    assert fresh.get("/api/search", params={"provider": "catalog_test"}).status_code == 404


def test_torznab_metadata_only(authed, upstream, fake_qbit):
    requests = []

    def feed(request):
        requests.append(request)
        return httpx.Response(
            200,
            text="""<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>
        <torznab:response offset="0" total="1"/><item><title>Example</title><guid>123</guid>
        <enclosure url="http://index.example/download?apikey=private"/>
        <torznab:attr name="seeders" value="7"/><torznab:attr name="size" value="1024"/>
        </item></channel></rss>""",
        )

    upstream.routes["index.example/api"] = feed
    body = {"id": "catalog_index", "name": "Indexer", "url": "http://index.example/api", "api_key": "private"}
    assert authed.put("/api/catalogs", json=body).status_code == 204
    assert "private" not in authed.get("/api/catalogs").text
    response = authed.get("/api/search", params={"provider": "catalog_index", "q": "example", "media_type": "video"})
    result = response.json()["results"][0]
    assert result["seeders"] == 7
    assert result["torrent_url"].startswith("catalog:")
    assert "private" not in response.text
    assert requests[0].url.params["t"] == "search"
    assert requests[0].url.params["cat"] == "2000,5000"
    assert len(requests) == 1
    assert fake_qbit.added == []


def test_catalog_auth_validation(authed, client):
    assert client.get("/api/catalogs").status_code == 200  # same logged-in fixture client
    assert (
        authed.put("/api/catalogs", json={"id": "catalog_bad", "name": "Bad", "magnets": ["invalid"]}).status_code
        == 422
    )
    authed.headers.pop("X-CSRF-Token")
    assert authed.put("/api/catalogs", json={"id": "catalog_test", "name": "Test"}).status_code == 403


def test_indexer_download_uses_only_observed_links(authed, upstream, fake_qbit):
    upstream.routes["index.example/api"] = lambda request: httpx.Response(
        200,
        text="""<rss><channel><item>
      <title>Example Linux</title><enclosure url="http://index.example/download?apikey=private"/>
      </item></channel></rss>""",
    )
    upstream.routes["index.example/download"] = lambda request: httpx.Response(200, content=make_torrent())
    authed.put("/api/catalogs", json={"id": "catalog_index", "name": "Index", "url": "http://index.example/api"})
    result = authed.get("/api/search", params={"provider": "catalog_index"}).json()["results"][0]
    assert fake_qbit.added == []
    rejected = authed.post(
        "/api/torrents/from-result",
        json={"provider": "catalog_index", "torrent_url": "http://index.example/other", "attest_rights": True},
    )
    assert rejected.status_code == 502
    accepted = authed.post(
        "/api/torrents/from-result",
        json={"provider": "catalog_index", "torrent_url": result["torrent_url"], "attest_rights": True},
    )
    assert accepted.status_code == 201
    assert len(fake_qbit.added) == 1
    assert "private" not in authed.get("/api/torrents/submissions").text


def test_indexer_magnet_redirect_is_validated_without_following(authed, upstream, fake_qbit):
    upstream.routes["index.example/api"] = lambda request: httpx.Response(
        200, text='<rss><channel><item><title>Linux</title>'
        '<enclosure url="http://index.example/download"/></item></channel></rss>',
    )
    authed.put("/api/catalogs", json={"id": "catalog_index", "name": "Index", "url": "http://index.example/api"})
    result = authed.get("/api/search", params={"provider": "catalog_index"}).json()["results"][0]
    body = {"provider": "catalog_index", "torrent_url": result["torrent_url"], "attest_rights": True}
    for location in ["http://index.example/other", "https://other.example/private", "magnet:?xt=invalid", "", "x" * 8193]:
        upstream.routes["index.example/download"] = lambda request, value=location: httpx.Response(
            302, headers={"location": value},
        )
        assert authed.post("/api/torrents/from-result", json=body).status_code == 502
        assert fake_qbit.added == []
    upstream.routes["index.example/download"] = lambda request: httpx.Response(302, headers={"location": MAGNET})
    response = authed.post("/api/torrents/from-result", json=body)
    assert response.status_code == 201
    assert response.json()["info_hash"] == "ab" * 20
    assert len(fake_qbit.added) == 1


def test_catalog_specific_timeout_covers_search_and_download(authed, upstream):
    seen = []

    def response(request):
        seen.append(request.extensions["timeout"]["read"])
        if request.url.path == "/api":
            return httpx.Response(200, text='<rss><channel><item><title>Linux</title>'
                                  '<enclosure url="http://index.example/download"/></item></channel></rss>')
        return httpx.Response(302, headers={"location": MAGNET})

    upstream.routes["index.example/api"] = response
    upstream.routes["index.example/download"] = response
    config = {"id": "catalog_index", "name": "Index", "url": "http://index.example/api", "timeout_seconds": 130}
    assert authed.put("/api/catalogs", json=config).status_code == 204
    result = authed.get("/api/search", params={"provider": "catalog_index"}).json()["results"][0]
    assert authed.post("/api/torrents/from-result", json={
        "provider": "catalog_index", "torrent_url": result["torrent_url"], "attest_rights": True,
    }).status_code == 201
    # A typed search stops waiting at SEARCH_SECONDS (it waited 130 s: audit 2026-11-17); the download keeps the
    # source's budget. Other sources' results are shown either way.
    assert seen == [SEARCH_SECONDS, 130]
    config["timeout_seconds"] = 5
    assert authed.put("/api/catalogs", json=config).status_code == 204
    seen.clear()
    authed.get("/api/search", params={"provider": "catalog_index"})
    assert seen == [5]  # a shorter budget still applies
    config["timeout_seconds"] = 181
    assert authed.put("/api/catalogs", json=config).status_code == 422


def test_catalog_budget_overrides_short_structured_query_deadline():
    import asyncio

    from app.providers.catalog import CatalogConfig, CatalogProvider

    seen = []

    def response(request):
        seen.append(request.extensions["timeout"]["read"])
        return httpx.Response(200, text="<rss><channel/></rss>")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(response), timeout=12) as http:
            for budget in [None, 130]:
                provider = CatalogProvider(http, CatalogConfig(
                    id="catalog_index", name="Index", url="http://index.example/api", timeout_seconds=budget,
                ))
                assert await provider.find({"t": "movie"}, timeout=30) == []
    asyncio.run(run())
    assert seen == [30, 130]


def test_sources_report_health_and_removal_is_logged_by_name(authed, upstream):
    upstream.routes["index.example/api"] = lambda request: httpx.Response(200, text="<rss><channel></channel></rss>")
    authed.put("/api/catalogs", json={"id": "catalog_index", "name": "Index", "url": "http://index.example/api"})
    authed.put("/api/catalogs", json={"id": "catalog_list", "name": "List", "magnets": [MAGNET]})
    health = {c["id"]: c["health"] for c in authed.get("/api/catalogs").json()}
    never = health["catalog_index"]  # never searched since this server started
    assert (never["checked_at"], never["ok"], never["status"], never["failing"]) == (None, None, "unknown", [])
    assert never["started_at"] > 0
    assert health["catalog_list"]["ok"] is True

    def index_health():
        return next(c for c in authed.get("/api/catalogs").json() if c["id"] == "catalog_index")["health"]

    authed.get("/api/search", params={"provider": "catalog_index", "q": "x"})
    assert index_health()["ok"] is True and index_health()["checked_at"]
    upstream.routes["index.example/api"] = lambda request: httpx.Response(500)
    authed.get("/api/search", params={"provider": "catalog_index", "q": "x"})
    # One failure is "failing", not an outage (round-2 audit: one bad search flapped the badge red).
    assert index_health()["status"] == "failing" and index_health()["ok"] is True
    for _ in range(2):
        authed.get("/api/search", params={"provider": "catalog_index", "q": "x"})
    assert index_health()["ok"] is False and "HTTP 500" in index_health()["error"]
    assert authed.delete("/api/catalogs/catalog_index").status_code == 204
    event = authed.get("/api/admin/activity").json()[0]
    assert (event["action"], event["target"], event["title"]) == ("remove-source", "Index", "Index")
