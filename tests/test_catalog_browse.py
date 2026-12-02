"""Browse must return every catalog title on every request (live audit round 2, finding 1).

detail() awaited between reading its in-memory LRU and moving the entry to the end; Browse loads more titles
than the LRU kept, so concurrent evictions raised KeyError and gather(return_exceptions=True) dropped 3-9 films.
"""

import asyncio
import json
import time

import httpx

from app.entertainment import MOVIES, SERIES, EntertainmentCatalog
from tests.test_entertainment import metadata


def _seeded(tmp_path):
    from app.db import Database

    db = Database(tmp_path / "cache.sqlite")
    db.initialize()
    with db.connect() as conn:
        conn.executemany(
            "INSERT INTO entertainment_cache(key,payload,fetched_at) VALUES(?,?,?)",
            [(f"/meta/{kind}/{i}.json", json.dumps(metadata(i, f"T{i}", kind)), time.time())
             for kind, ids in (("movie", MOVIES), ("series", SERIES)) for i in ids],
        )
    return db


def test_browse_returns_every_title_on_every_request(tmp_path):
    db = _seeded(tmp_path)

    async def check():
        offline = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(503)))
        catalog = EntertainmentCatalog(offline, db)
        try:
            for _ in range(4):
                pages = await asyncio.gather(
                    catalog.browse("movie", "", "", 0), catalog.browse("movie", "", "", 24),
                    catalog.browse("series", "", "", 0),
                )
                assert [p["total"] for p in pages] == [len(MOVIES), len(MOVIES), len(SERIES)]
                assert all(not p["errors"] for p in pages)
                first, second = pages[0]["items"], pages[1]["items"]
                assert len(first) == 24 and len(second) == len(MOVIES) - 24
                assert {t["id"] for t in first} | {t["id"] for t in second} == set(MOVIES)
        finally:
            await offline.aclose()

    asyncio.run(check())


def test_detail_survives_an_eviction_during_its_await(tmp_path, monkeypatch):
    """Any caller (title sheet, My List save, recommendations) could hit the same KeyError."""
    import app.entertainment as entertainment

    monkeypatch.setattr(entertainment, "DETAILS_KEPT", 2)
    db = _seeded(tmp_path)

    async def check():
        offline = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(503)))
        catalog = EntertainmentCatalog(offline, db)
        try:
            await catalog.detail("movie", MOVIES[0])
            real_stamp = catalog._read_stamp

            def slow_stamp(path):
                if MOVIES[0] in path:
                    time.sleep(0.3)
                return real_stamp(path)

            monkeypatch.setattr(catalog, "_read_stamp", slow_stamp)
            # The first lookup awaits its stamp read while the others fill and overflow the LRU.
            titles = await asyncio.gather(*(catalog.detail("movie", i) for i in MOVIES[:8]))
            assert [t.id for t in titles] == MOVIES[:8]
        finally:
            await offline.aclose()

    asyncio.run(check())


def test_browse_falls_back_to_the_last_good_title(tmp_path, monkeypatch):
    """A title whose lookup fails still appears (from the cached row or the last good answer): stable totals."""
    db = _seeded(tmp_path)

    async def check():
        offline = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(503)))
        catalog = EntertainmentCatalog(offline, db)
        try:
            assert (await catalog.browse("movie", "", "", 0))["total"] == len(MOVIES)
            real = catalog.detail

            async def flaky(kind, identity):
                if identity in MOVIES[:5]:
                    raise RuntimeError("boom")
                return await real(kind, identity)

            monkeypatch.setattr(catalog, "detail", flaky)
            page = await catalog.browse("movie", "", "", 0)
            assert page["total"] == len(MOVIES) and not page["errors"]
            with db.connect() as conn:  # the rows are gone too: the last good answer still holds
                conn.execute("DELETE FROM entertainment_cache WHERE key LIKE '/meta/movie/%'")
            page = await catalog.browse("movie", "", "", 0)
            assert page["total"] == len(MOVIES) and not page["errors"]
        finally:
            await offline.aclose()

    asyncio.run(check())


def test_search_hides_adult_titles_and_duplicates_and_tells_namesakes_apart(authed, upstream):
    """Round-2 audit: a "... XXX parody" and duplicate cards in a family search. Owner: "Planet Earth" titles
    (a 2006 BBC series, a 1986 stub, ...) could not be told apart."""
    def meta(identity, name, year, **extra):
        return {"id": identity, "imdb_id": identity, "name": name, "releaseInfo": year, "type": "series", **extra}

    upstream.routes["v3-cinemeta.strem.io/catalog/series/top/search=planet earth.json"] = lambda r: httpx.Response(
        200, json={"metas": [
            meta("tt1640066", "Planet Earth", "1986"),
            meta("tt0795176", "Planet Earth", "2006"),
            meta("tt0795176", "Planet Earth", "2006"),  # duplicate IMDb id
            meta("tt5491994", "Planet Earth II", "2016"),
            meta("tt9999991", "Planet Earth: A XXX Parody", "2015"),
            meta("tt9999992", "Planet Girls", "2014", genres=["Adult"]),
        ]})
    full = {
        "tt0795176": meta("tt0795176", "Planet Earth", "2006", description="Emmy Award-winning series.",
                          genres=["Documentary"], country="United Kingdom", imdbRating="9.4"),
        "tt1640066": meta("tt1640066", "Planet Earth", "1986"),  # a stub: no description, genres or rating
    }
    for identity, body in full.items():
        upstream.routes[f"v3-cinemeta.strem.io/meta/series/{identity}.json"] = (
            lambda r, body=body: httpx.Response(200, json={"meta": body}))
    data = authed.get("/api/entertainment/catalog", params={"kind": "series", "q": "planet earth"}).json()
    ids = [t["id"] for t in data["items"]]
    assert ids == ["tt0795176", "tt5491994", "tt1640066"]  # adult gone, one card per id, the stub last
    labels = {t["id"]: t["disambiguator"] for t in data["items"]}
    assert labels["tt0795176"] == "2006 · Documentary series · United Kingdom"
    assert labels["tt1640066"] == "1986 · Series"
    assert labels["tt5491994"] is None  # no namesake: nothing to add


def test_adult_heuristics_stay_narrow():
    from app.entertainment import is_adult

    assert is_adult({"name": "Some Film", "adult": True})
    assert is_adult({"name": "Space Wars: A XXX Parody"})
    assert is_adult({"name": "X", "genres": ["Comedy", "Erotica"]})
    assert not is_adult({"name": "Basic Instinct", "description": "An erotic thriller about a detective."})
    assert not is_adult({"name": "Boogie Nights", "genres": ["Drama"]})
    assert not is_adult({"name": "xXx: Return of Xander Cage", "description": "xXx is back."})  # the 2002 film
