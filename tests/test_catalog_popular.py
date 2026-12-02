"""Browse is Cinemeta's popular lists, paged and cached with stale-while-revalidate (docs/CATALOG.md "Round 4").

Before round 4, Browse was a fixed list of 40 films and 20 shows. These tests use a fake Cinemeta.
"""

import asyncio
import json
import time

import httpx

import app.entertainment as entertainment
from app.entertainment import BROWSE_PAGE, BROWSE_TTL, MOVIES, EntertainmentCatalog
from tests.test_entertainment import metadata

CATALOGS = "cinemeta-catalogs.strem.io"


def meta(n, kind="movie", **extra):
    identity = f"tt{1000000 + n}"
    return {"id": identity, "imdb_id": identity, "type": kind, "name": f"Popular {n}", "releaseInfo": "2024",
            "poster": f"https://images.metahub.space/poster/small/{identity}/img", "genres": ["Drama"],
            "imdbRating": str(round(5 + (n * 7 % 40) / 10, 1)), **extra}


def pages(total, kind="movie"):
    """Cinemeta's popular list of ``total`` titles, 50 a page, keyed by the request path's extras."""
    everything = [meta(n, kind) for n in range(total)]
    return {skip: everything[skip:skip + BROWSE_PAGE] for skip in range(0, total, BROWSE_PAGE)}


def database(tmp_path):
    from app.db import Database

    db = Database(tmp_path / "cache.sqlite")
    db.initialize()
    return db


class FakeCinemeta:
    def __init__(self, lists):
        self.lists = lists  # (kind, genre) -> {skip: metas}
        self.asked: list[str] = []
        self.fail = False

    def handler(self, request):
        path = request.url.path
        self.asked.append(path)
        if request.url.host != CATALOGS or self.fail:
            return httpx.Response(503)
        # /top/catalog/movie/top[/genre=X&skip=N].json
        kind = path.split("/")[3]
        extras = dict(p.split("=", 1) for p in path.removesuffix(".json").split("/top/", 2)[-1].split("&")
                      if "=" in p) if path.count("/top") > 1 else {}
        found = self.lists.get((kind, extras.get("genre", "")), {})
        return httpx.Response(200, json={"metas": found.get(int(extras.get("skip", 0)), [])})


def run(tmp_path, cinemeta, check):
    async def go():
        http = httpx.AsyncClient(transport=httpx.MockTransport(cinemeta.handler))
        catalog = EntertainmentCatalog(http, database(tmp_path))
        try:
            await check(catalog)
        finally:
            await catalog.aclose()
            await http.aclose()

    asyncio.run(go())


def test_browse_pages_through_the_popular_list_and_asks_each_page_once(tmp_path):
    lists = {("movie", ""): pages(170)}
    lists[("movie", "")][50][3] = meta(0)  # the same title again on the next page: one card
    lists[("movie", "")][50][4] = meta(999, name="Hot XXX Parody")  # never listed (family app)
    del lists[("movie", "")][100][-2:]  # a short page in the middle (Cinemeta has 48-title pages): not the end
    cinemeta = FakeCinemeta(lists)

    async def check(catalog):
        first = await catalog.browse("movie", "", "", 0)
        assert [t["id"] for t in first["items"]] == [f"tt{1000000 + n}" for n in range(24)]
        assert first["has_more"] is True and first["total_exact"] is False and not first["errors"]
        second = await catalog.browse("movie", "", "", 24)
        third = await catalog.browse("movie", "", "", 48)  # spans the first and the second page
        shown = [t["id"] for page in (first, second, third) for t in page["items"]]
        assert len(shown) == len(set(shown)) == 72
        assert "tt1000999" not in shown  # the adult title and the repeat left out, nothing else
        assert shown[50:54] == ["tt1000050", "tt1000051", "tt1000052", "tt1000055"]
        end = await catalog.browse("movie", "", "", 144)
        assert [t["id"] for t in end["items"]][-1] == "tt1000169"  # past the short page, to the list's end
        assert len(end["items"]) == 22 and end["has_more"] is False
        assert end["total"] == 166 and end["total_exact"] is True
        assert len(cinemeta.asked) == 4  # skip 0, 50, 100, 150 (20 titles: the end): each once
        assert all(path.startswith("/top/catalog/movie/top") for path in cinemeta.asked)

    run(tmp_path, cinemeta, check)


def test_browse_answers_a_stale_page_at_once_and_refreshes_it_in_the_background(tmp_path):
    db = database(tmp_path)
    old = {"metas": [meta(n) for n in range(10)]}
    with db.connect() as conn:
        conn.execute("INSERT INTO entertainment_cache(key,payload,fetched_at) VALUES(?,?,?)",
                     ("/catalog/movie/top.json", json.dumps(old), time.time() - BROWSE_TTL - 60))
    release = asyncio.Event()
    asked = []

    async def handler(request):
        asked.append(request.url.path)
        await release.wait()  # Cinemeta is slow: Browse must not wait for it
        return httpx.Response(200, json={"metas": [meta(n) for n in range(100, 105)]})

    async def go():
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        catalog = EntertainmentCatalog(http, db)
        try:
            started = time.monotonic()
            page = await asyncio.wait_for(catalog.browse("movie", "", "", 0), 2)
            assert time.monotonic() - started < 1
            assert [t["id"] for t in page["items"]] == [f"tt{1000000 + n}" for n in range(10)]
            await asyncio.sleep(0.2)  # the background refetch reaches Cinemeta and waits there
            again = await asyncio.wait_for(catalog.browse("movie", "", "", 0), 2)
            assert again["items"] == page["items"] and len(asked) == 1  # one refetch in flight, not one per request
            release.set()
            for _ in range(100):
                await asyncio.sleep(0.02)
                fresh = await catalog.browse("movie", "", "", 0)
                if fresh["items"][0]["id"] == "tt1000100":
                    break
            assert [t["id"] for t in fresh["items"]] == [f"tt{1000000 + n}" for n in range(100, 105)]
            assert len(asked) == 1
        finally:
            await catalog.aclose()
            await http.aclose()

    asyncio.run(go())


def test_a_failing_refetch_keeps_the_old_page_and_is_not_retried_on_every_request(tmp_path):
    db = database(tmp_path)
    with db.connect() as conn:
        conn.execute("INSERT INTO entertainment_cache(key,payload,fetched_at) VALUES(?,?,?)",
                     ("/catalog/series/top.json", json.dumps({"metas": [meta(1, "series")]}),
                      time.time() - BROWSE_TTL - 60))
    cinemeta = FakeCinemeta({})
    cinemeta.fail = True

    async def check(catalog):
        for _ in range(5):
            page = await catalog.browse("series", "", "", 0)
            assert [t["id"] for t in page["items"]] == ["tt1000001"] and not page["errors"]
            await asyncio.sleep(0.05)
        assert len(cinemeta.asked) == 1  # BROWSE_RETRY: once a minute while Cinemeta fails

    run(tmp_path, cinemeta, check)


def test_genre_browse_uses_cinemetas_genre_list_without_storing_episodes(tmp_path):
    shows = [meta(n, "series", genres=["Comedy"] if n % 2 else ["Sitcom"],
                  videos=[{"season": 1, "episode": e, "title": "x"} for e in range(1, 30)]) for n in range(60)]
    cinemeta = FakeCinemeta({("series", "Comedy"): {0: shows[:50], 50: shows[50:]}})

    async def check(catalog):
        page = await catalog.browse("series", "", "Comedy", 0)
        assert len(page["items"]) == 24 and page["has_more"] is True  # every title on Cinemeta's list for it
        assert cinemeta.asked == ["/top/catalog/series/top/genre=Comedy.json"]
        with catalog.db.connect() as conn:
            stored = json.loads(conn.execute("SELECT payload FROM entertainment_cache WHERE key=?",
                                             ("/catalog/series/top/genre=Comedy.json",)).fetchone()[0])
        assert len(stored["metas"]) == 50 and not any("videos" in m for m in stored["metas"])
        # recommendations' popular() shares the same cached page
        assert len(await catalog.popular("series", "Comedy")) == 50 and len(cinemeta.asked) == 1
        end = await catalog.browse("series", "", "Comedy", 48)
        assert len(end["items"]) == 12 and end["has_more"] is False and end["total"] == 60

    run(tmp_path, cinemeta, check)


def test_sorted_browse_ranks_a_fixed_pool_so_pages_never_overlap(tmp_path):
    cinemeta = FakeCinemeta({("movie", ""): pages(300)})

    async def check(catalog):
        seen = []
        for skip in range(0, 240, 24):
            page = await catalog.browse("movie", "", "", skip, "rating")
            seen += [(float(t["rating"]), t["id"]) for t in page["items"]]
        assert len({i for _, i in seen}) == 200 == len(seen)  # SORT_POOL, each once
        assert [r for r, _ in seen] == sorted((r for r, _ in seen), reverse=True)
        assert page["total"] == 200 and page["total_exact"] is True and page["has_more"] is False

    run(tmp_path, cinemeta, check)


def test_browse_falls_back_to_the_editorial_list_and_reports_a_later_page_failing(tmp_path):
    cinemeta = FakeCinemeta({("movie", ""): pages(120)})

    def handler(request):
        if request.url.host == "v3-cinemeta.strem.io":
            identity = request.url.path.rsplit("/", 1)[-1].removesuffix(".json")
            return httpx.Response(200, json=metadata(identity))
        if "skip=50" in request.url.path:
            return httpx.Response(503)
        return cinemeta.handler(request)

    async def go():
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        catalog = EntertainmentCatalog(http, database(tmp_path))
        try:
            page = await catalog.browse("movie", "", "", 48)
            assert [t["id"] for t in page["items"]] == ["tt1000048", "tt1000049"]
            assert page["has_more"] is False and page["errors"] == ["More titles couldn’t be loaded. Try again shortly."]
            cinemeta.fail = True  # nothing from the popular lists at all: the editorial picks
            editorial = await catalog.browse("series", "", "", 0)
            assert editorial["total"] == len(entertainment.SERIES) and editorial["total_exact"] is True
            (tmp_path / "fresh").mkdir()
            movies = await EntertainmentCatalog(http, database(tmp_path / "fresh")).browse("movie", "", "Drama", 0)
            assert movies["items"] and {t["id"] for t in movies["items"]} <= set(MOVIES)
        finally:
            await catalog.aclose()
            await http.aclose()

    asyncio.run(go())


def test_catalog_route_serves_popular_pages_and_caps_skip(authed, upstream):
    upstream.routes[f"{CATALOGS}/top/catalog/movie/top.json"] = lambda r: httpx.Response(
        200, json={"metas": [meta(n) for n in range(50)]})
    upstream.routes[f"{CATALOGS}/top/catalog/movie/top/skip=50.json"] = lambda r: httpx.Response(
        200, json={"metas": [meta(n) for n in range(50, 60)]})
    first = authed.get("/api/entertainment/catalog", params={"kind": "movie"}).json()
    assert len(first["items"]) == 24 and first["has_more"] and first["total_exact"] is False
    tail = authed.get("/api/entertainment/catalog", params={"kind": "movie", "skip": 48}).json()
    assert [t["id"] for t in tail["items"]] == [f"tt{1000000 + n}" for n in range(48, 60)]
    assert tail["has_more"] is False and tail["total"] == 60
    assert authed.get("/api/entertainment/catalog", params={"skip": 501}).status_code == 422


def _with_details(cinemeta):
    """Cinemeta's catalog through ``cinemeta``; title details (the editorial fallback's) always answer."""
    def handler(request):
        if request.url.host == "v3-cinemeta.strem.io":
            identity = request.url.path.rsplit("/", 1)[-1].removesuffix(".json")
            return httpx.Response(200, json=metadata(identity))
        return cinemeta.handler(request)
    return handler


def _run_with(tmp_path, handler, check):
    async def go():
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        catalog = EntertainmentCatalog(http, database(tmp_path))
        try:
            await check(catalog)
        finally:
            await catalog.aclose()
            await http.aclose()

    asyncio.run(go())


def test_a_failed_first_page_is_not_asked_for_again_on_every_browse_while_cinemeta_is_down(tmp_path, monkeypatch):
    """Review of round 4: with Cinemeta down and page 0 never fetched, every Browse waited out the provider timeout
    (12 s) before the editorial fallback. A failure is now remembered for BROWSE_RETRY."""
    cinemeta = FakeCinemeta({("movie", ""): pages(60)})
    cinemeta.fail = True
    first_page = "/top/catalog/movie/top.json"

    async def check(catalog):
        for _ in range(3):
            page = await catalog.browse("movie", "", "", 0)
            assert {t["id"] for t in page["items"]} <= set(MOVIES) and page["items"]  # the editorial picks
        assert cinemeta.asked.count(first_page) == 1  # asked once, then answered from the fallback at once
        catalog._page_failed = {p: 0.0 for p in catalog._page_failed}  # BROWSE_RETRY later, Cinemeta is back
        cinemeta.fail = False
        page = await catalog.browse("movie", "", "", 0)
        assert page["items"][0]["id"] == "tt1000000" and cinemeta.asked.count(first_page) == 2

    _run_with(tmp_path, _with_details(cinemeta), check)


def test_an_empty_first_page_is_a_failure_and_never_cached_as_an_empty_browse(tmp_path):
    """Review of round 4: a 200 with no titles for page 0 was kept for BROWSE_TTL (6 h) as an empty Browse."""
    cinemeta = FakeCinemeta({})  # every list answers 200 with no metas

    async def check(catalog):
        page = await catalog.browse("series", "", "", 0)
        assert page["items"] and {t["id"] for t in page["items"]} <= set(entertainment.SERIES)  # the fallback
        await catalog.browse("series", "", "Comedy", 0)
        with catalog.db.connect() as conn:
            kept = conn.execute("SELECT count(*) FROM entertainment_cache WHERE key LIKE '/catalog/%'").fetchone()[0]
        assert kept == 0
        assert entertainment.browse_first_page("/catalog/series/top/genre=Comedy.json")
        assert not entertainment.browse_first_page("/catalog/series/top/genre=Comedy&skip=50.json")
        assert not entertainment.browse_first_page("/catalog/series/top/search=x.json")  # a search may be empty

    _run_with(tmp_path, _with_details(cinemeta), check)


def test_browse_pages_and_searches_never_evict_cached_titles(tmp_path, monkeypatch):
    """Browse pages and searches trim among themselves (CACHE_ROWS_OTHER), titles among titles (CACHE_ROWS_META)."""
    monkeypatch.setattr(entertainment, "CACHE_ROWS_META", 5)
    monkeypatch.setattr(entertainment, "CACHE_ROWS_OTHER", 3)

    async def check(catalog):
        for n in range(5):
            await asyncio.to_thread(catalog._write_cache, f"/meta/movie/tt{1000000 + n}.json", {"meta": meta(n)})
        for n in range(10):
            await asyncio.to_thread(catalog._write_cache, f"/catalog/movie/top/skip={n * 50}.json", {"metas": []})
        with catalog.db.connect() as conn:
            keys = [r[0] for r in conn.execute("SELECT key FROM entertainment_cache")]
        assert len([k for k in keys if k.startswith("/meta/")]) == 5
        assert len([k for k in keys if k.startswith("/catalog/")]) == 3

    _run_with(tmp_path, _with_details(FakeCinemeta({})), check)


def test_catalog_route_accepts_known_genres_in_any_case_and_rejects_the_rest(authed, upstream):
    asked = []

    def comedy(request):
        asked.append(request.url.path)
        return httpx.Response(200, json={"metas": [meta(n, genres=["Sci-Fi"]) for n in range(30)]})

    upstream.routes[f"{CATALOGS}/top/catalog/movie/top/genre=Sci-Fi.json"] = comedy
    page = authed.get("/api/entertainment/catalog", params={"kind": "movie", "genre": "sci-fi"}).json()
    assert len(page["items"]) == 24 and asked == ["/top/catalog/movie/top/genre=Sci-Fi.json"]
    for bogus in ("Sitcom", "Drama&skip=50", "Sci-Fi "+"x"):
        assert authed.get("/api/entertainment/catalog", params={"genre": bogus}).status_code == 422
