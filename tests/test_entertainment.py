"""Movie discovery, persistent watchlists, cached outages, and local playback resume."""

import httpx

from app.entertainment import MOVIES, SERIES
from tests.conftest import login


def metadata(identity, name="Example Movie", kind="movie"):
    return {"meta": {"id": identity, "name": name, "type": kind, "year": "2024", "description": "A story.",
                     "poster": "https://images.metahub.space/poster/small/" + identity + "/img",
                     "background": "https://evil.example/track.jpg", "genres": ["Sci-Fi", "Drama"],
                     "imdbRating": "8.5", "cast": ["An Actor"], "director": ["A Director"],
                     "trailers": [{"source": "abcdefghijk"}],
                     "videos": [{"season": 1, "episode": 1, "title": "Pilot", "released": "2024-01-01"}]}}


def seed(upstream):
    for kind, identities in [("movie", MOVIES), ("series", SERIES)]:
        for identity in identities:
            upstream.routes[f"v3-cinemeta.strem.io/meta/{kind}/{identity}.json"] = (
                lambda request, identity=identity, kind=kind: httpx.Response(200, json=metadata(identity, kind=kind)))


def test_entertainment_catalog_and_artwork(authed, upstream, fake_qbit):
    seed(upstream)
    response = authed.get("/api/entertainment/catalog", params={"kind": "movie", "genre": "Sci-Fi"})
    assert response.status_code == 200
    data = response.json()
    assert data["has_more"] is True
    assert len(data["items"]) == 24
    assert data["items"][0]["backdrop"] is None  # arbitrary image hosts never reach the browser
    assert data["items"][0]["trailer"] == "https://www.youtube.com/watch?v=abcdefghijk"
    page2 = authed.get("/api/entertainment/catalog", params={"skip": 24}).json()
    assert not page2["has_more"] and len(page2["items"]) == len(MOVIES) - 24
    assert fake_qbit.added == []


def test_search_and_watchlist_survive_restart(authed, upstream, make_client, settings, fake_qbit):
    seed(upstream)
    upstream.routes["v3-cinemeta.strem.io/catalog/movie/top/search=example.json"] = lambda r: httpx.Response(
        200, json={"metas": [metadata(MOVIES[0])["meta"]]})
    assert authed.get("/api/entertainment/catalog", params={"q": "example"}).json()["items"][0]["id"] == MOVIES[0]
    path = f"/api/entertainment/watchlist/movie/{MOVIES[0]}"
    assert authed.put(path).status_code == 204
    assert authed.put(path).status_code == 204  # idempotent save
    assert len(authed.get("/api/entertainment/watchlist").json()) == 1
    fresh = make_client(settings)
    login(fresh)
    assert fresh.get("/api/entertainment/watchlist").json()[0]["id"] == MOVIES[0]
    assert fresh.delete(path).status_code == 204
    assert fresh.get("/api/entertainment/watchlist").json() == []
    assert fake_qbit.added == []


def test_watchlist_is_newest_first_and_undo_restores_the_place(authed, upstream):
    seed(upstream)
    for identity in MOVIES[:3]:
        assert authed.put(f"/api/entertainment/watchlist/movie/{identity}").status_code == 204
    saved = authed.get("/api/entertainment/watchlist").json()
    assert [t["id"] for t in saved] == [MOVIES[2], MOVIES[1], MOVIES[0]]
    assert saved[0]["added_at"] >= saved[1]["added_at"] >= saved[2]["added_at"] > 0
    middle = saved[1]
    path = f"/api/entertainment/watchlist/movie/{MOVIES[1]}"
    assert authed.delete(path).status_code == 204
    # Undo sends the original date back: the title returns to the middle, not the top.
    assert authed.put(path, params={"added_at": middle["added_at"]}).status_code == 204
    restored = authed.get("/api/entertainment/watchlist").json()
    assert [t["id"] for t in restored] == [MOVIES[2], MOVIES[1], MOVIES[0]]
    assert restored[1]["added_at"] == middle["added_at"]
    # A date from the future can't pin a title to the top forever.
    assert authed.delete(path).status_code == 204
    assert authed.put(path, params={"added_at": 4e10}).status_code == 204
    assert authed.get("/api/entertainment/watchlist").json()[0]["added_at"] < 4e10
    assert authed.put(path, params={"added_at": -1}).status_code == 422


def test_cached_metadata_when_catalog_offline(authed, upstream):
    seed(upstream)
    path = f"/api/entertainment/title/movie/{MOVIES[0]}"
    assert authed.get(path).status_code == 200
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE entertainment_cache SET fetched_at=0")
    upstream.routes[f"v3-cinemeta.strem.io/meta/movie/{MOVIES[0]}.json"] = lambda r: httpx.Response(503)
    assert authed.get(path).json()["title"] == "Example Movie"
    assert authed.get("/api/entertainment/title/movie/tt9999999").status_code == 404  # no such title (day 25)


def test_entertainment_auth_and_validation(client, upstream):
    assert client.get("/api/entertainment/catalog").status_code == 401
    login(client)
    assert client.get("/api/entertainment/title/movie/not-an-id").status_code == 422
    assert client.get("/api/entertainment/catalog?kind=other").status_code == 422
    assert client.get("/api/entertainment/catalog?skip=-1").status_code == 422
    client.headers.pop("X-CSRF-Token")
    assert client.put(f"/api/entertainment/watchlist/movie/{MOVIES[0]}").status_code == 403


def test_playback_resume_and_completion(authed, fake_qbit):
    authed.app.state.cs.indexer.scan()
    item = authed.get("/api/media?kind=video").json()["items"][0]
    path = f'/api/playback/{item["id"]}'
    assert authed.get(path).json()["position"] == 0
    assert authed.put(path, json={"position": 600, "duration": 3600}).status_code == 204
    continuing = authed.get("/api/playback").json()
    assert continuing[0]["media"]["id"] == item["id"] and continuing[0]["position"] == 600
    assert authed.get(path).json()["position"] == 600
    assert authed.put(path, json={"position": 3590, "duration": 3600}).status_code == 204
    assert authed.get("/api/playback").json() == []  # finished titles don't linger in Continue watching
    assert authed.put(path, json={"position": 4000, "duration": 3600}).status_code == 422
    assert authed.put("/api/playback/99999", json={"position": 10, "duration": 30}).status_code == 404
    assert fake_qbit.added == []


def test_sorting_happens_before_pagination(authed, upstream):
    seed(upstream)
    upstream.routes[f"v3-cinemeta.strem.io/meta/movie/{MOVIES[0]}.json"] = lambda r: httpx.Response(
        200, json=metadata(MOVIES[0], "Zebra"))
    upstream.routes[f"v3-cinemeta.strem.io/meta/movie/{MOVIES[-1]}.json"] = lambda r: httpx.Response(
        200, json=metadata(MOVIES[-1], "Aardvark"))
    data = authed.get("/api/entertainment/catalog?sort=title").json()
    assert data["items"][0]["title"] == "Aardvark"
    assert data["items"][0]["id"] == MOVIES[-1]
    assert data["has_more"] is True


def test_default_sources_are_the_public_domain_films_and_empty_means_none(monkeypatch):
    """Day 32 (docs/SOURCES.md): a fresh install has the Internet Archive's curated public-domain films; an explicit
    empty value (production's and beta's) still loads none (#407 B2)."""
    from app.config import Settings
    monkeypatch.delenv("CLEARSTREAM_PROVIDERS_ENABLED", raising=False)
    assert Settings().providers_enabled == ["internet_archive"]
    for empty in ("", ",", " , ,"):
        monkeypatch.setenv("CLEARSTREAM_PROVIDERS_ENABLED", empty)
        assert Settings().providers_enabled == []


def test_expired_metadata_returns_immediately_and_deduplicates_refresh(tmp_path):
    import asyncio
    import json

    from app.db import Database
    from app.entertainment import EntertainmentCatalog

    async def check():
        db = Database(tmp_path / "cache.sqlite")
        db.initialize()
        path = f"/meta/movie/{MOVIES[0]}.json"
        with db.connect() as conn:
            conn.execute("INSERT INTO entertainment_cache(key,payload,fetched_at) VALUES(?,?,0)",
                         (path, json.dumps(metadata(MOVIES[0], "Cached"))))
        started, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def upstream(request):
            calls.append(request)
            started.set()
            await release.wait()
            return httpx.Response(200, json=metadata(MOVIES[0], "Refreshed"))

        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            catalog = EntertainmentCatalog(http, db)
            try:
                first = await asyncio.wait_for(catalog.detail("movie", MOVIES[0]), .5)
                await asyncio.wait_for(started.wait(), .5)
                second = await asyncio.wait_for(catalog.detail("movie", MOVIES[0]), .5)
                assert first.title == second.title == "Cached"
                assert len(calls) == 1
                release.set()
                await asyncio.gather(*catalog._refreshes.values())
                assert (await catalog.detail("movie", MOVIES[0])).title == "Refreshed"
            finally:
                await catalog.aclose()

    asyncio.run(check())


def _catalog(tmp_path):
    from app.db import Database
    from app.entertainment import EntertainmentCatalog

    db = Database(tmp_path / "cache.sqlite")
    db.initialize()
    offline = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(503)))
    return db, EntertainmentCatalog(offline, db)


def _count_parses(monkeypatch):
    import app.entertainment as entertainment

    parsed = []
    original = entertainment.normalize

    def counting(raw, kind):
        parsed.append(raw.get("id"))
        return original(raw, kind)

    monkeypatch.setattr(entertainment, "normalize", counting)
    return parsed


def test_cached_titles_are_parsed_once_and_follow_cache_writes(tmp_path, monkeypatch):
    """The Library re-parsed the whole 4.4 MB metadata cache on every load (audit 2026-11-17)."""
    db, catalog = _catalog(tmp_path)
    parsed = _count_parses(monkeypatch)
    catalog._write_cache(f"/meta/movie/{MOVIES[0]}.json", metadata(MOVIES[0], "First"))
    catalog._write_cache(f"/meta/series/{SERIES[0]}.json", metadata(SERIES[0], "Show", "series"))
    assert sorted(t.title for t in catalog.cached_titles()) == ["First", "Show"]
    assert len(parsed) == 2
    assert len(catalog.cached_titles()) == 2 and len(parsed) == 2  # nothing changed: nothing parsed
    catalog._write_cache("/catalog/movie/top/genre=Drama.json", {"metas": []})  # not a title: index untouched
    catalog.cached_titles()
    assert len(parsed) == 2
    catalog._write_cache(f"/meta/movie/{MOVIES[0]}.json", metadata(MOVIES[0], "Renamed"))
    assert sorted(t.title for t in catalog.cached_titles()) == ["Renamed", "Show"]
    assert parsed[2:] == [MOVIES[0]]  # only the changed row
    # The trim keeps the newest 1000 titles (Browse pages have their own budget); a trimmed title leaves the index.
    with db.connect() as conn:
        conn.execute("UPDATE entertainment_cache SET fetched_at=0 WHERE key LIKE '/meta/series/%'")
        conn.executemany("INSERT INTO entertainment_cache(key,payload,fetched_at) VALUES(?,'{}',1)",
                         [(f"/meta/movie/filler{i}.json",) for i in range(1000)])
    catalog._write_cache(f"/meta/movie/{MOVIES[1]}.json", metadata(MOVIES[1], "Newest"))
    assert sorted(t.title for t in catalog.cached_titles()) == ["Newest", "Renamed"]
    import asyncio

    asyncio.run(catalog.http.aclose())


def test_a_title_sheet_parses_its_metadata_once(tmp_path, monkeypatch):
    """detail() is asked up to three times per title sheet; a 1.4 MB show was parsed each time."""
    import asyncio

    _db, catalog = _catalog(tmp_path)
    parsed = _count_parses(monkeypatch)
    catalog._write_cache(f"/meta/series/{SERIES[0]}.json", metadata(SERIES[0], "Show", "series"))

    async def check():
        assert {(await catalog.detail("series", SERIES[0])).title for _ in range(3)} == {"Show"}
        assert parsed == [SERIES[0]]
        catalog._write_cache(f"/meta/series/{SERIES[0]}.json", metadata(SERIES[0], "Show, renewed", "series"))
        assert (await catalog.detail("series", SERIES[0])).title == "Show, renewed"  # a changed row is read again
        assert parsed == [SERIES[0], SERIES[0]]
        await catalog.http.aclose()

    asyncio.run(check())


def test_escaped_names_read_as_written():
    """Cinemeta sends some names HTML-escaped: cast lists showed "O&apos;Dea" (audit 2026-11-17)."""
    from app.entertainment import normalize

    raw = metadata(MOVIES[0], "Ocean&apos;s Eleven")["meta"]
    raw.update(cast=["Jack O&apos;Dea", "Tom &amp; Jerry"], director=["Ren&eacute; Clair"],
               description="&quot;Heist&quot; film", videos=[{"season": 1, "episode": 1, "title": "Rock &amp; Roll"}])
    title = normalize(raw, "movie")
    assert title.title == "Ocean's Eleven"
    assert title.cast == ["Jack O'Dea", "Tom & Jerry"] and title.directors == ["René Clair"]
    assert title.description == '"Heist" film' and title.episodes[0].title == "Rock & Roll"


def test_cache_trim_uses_an_index():
    import sqlite3

    from app.db import SCHEMA

    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    plan = conn.execute(
        "EXPLAIN QUERY PLAN SELECT key FROM entertainment_cache ORDER BY fetched_at DESC LIMIT -1 OFFSET 1000"
    ).fetchall()
    assert any("entertainment_cache_age" in row[3] for row in plan), plan
