"""Browse warmed at startup and the editorial fallback's failure memory (docs/CATALOG.md "Round 5").

Before round 5 the first Browse after a deploy waited on Cinemeta for page 0, and with Cinemeta down on a cold cache
the editorial fallback looked up its 40 titles with no memory of failures and no deadline (over a minute: 6
connections, 12 s provider timeout each). These tests use a fake Cinemeta.
"""

import asyncio
import json
import threading
import time

import httpx
from fastapi.testclient import TestClient

import app.entertainment as entertainment
from app.entertainment import BROWSE_TTL, MOVIES, EntertainmentCatalog
from app.main import build_state, create_app
from tests.helpers import PATIENT, wait_until
from tests.test_catalog_popular import CATALOGS, FakeCinemeta, database, meta, pages
from tests.test_entertainment import metadata

MOVIE_PAGE = "/top/catalog/movie/top.json"
SERIES_PAGE = "/top/catalog/series/top.json"


def _stored(db, key):
    with db.connect() as conn:
        return conn.execute("SELECT payload, fetched_at FROM entertainment_cache WHERE key=?", (key,)).fetchone()


def _catalog_run(db, handler, check):
    async def go():
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        catalog = EntertainmentCatalog(http, db)
        try:
            await check(catalog)
        finally:
            await catalog.aclose()
            await http.aclose()

    asyncio.run(go())


def test_warm_fills_page_0_of_both_kinds_one_fetch_at_a_time(tmp_path, monkeypatch):
    monkeypatch.setattr(entertainment, "WARM_DELAY", 0)
    db = database(tmp_path)
    with db.connect() as conn:  # the shows' page 0 is cached but stale: refetched
        conn.execute("INSERT INTO entertainment_cache(key,payload,fetched_at) VALUES(?,?,?)",
                     ("/catalog/series/top.json", json.dumps({"metas": [meta(1, "series")]}),
                      time.time() - BROWSE_TTL - 60))
    cinemeta = FakeCinemeta({("movie", ""): pages(60), ("series", ""): pages(60, "series")})
    flight = {"now": 0, "most": 0}

    async def handler(request):
        flight["now"] += 1
        flight["most"] = max(flight["most"], flight["now"])
        await asyncio.sleep(0.05)
        flight["now"] -= 1
        return cinemeta.handler(request)

    async def check(catalog):
        await asyncio.wait_for(catalog.warm(), 5)
        assert cinemeta.asked == [MOVIE_PAGE, SERIES_PAGE] and flight["most"] == 1  # one fetch at a time
        assert len(json.loads(_stored(db, "/catalog/movie/top.json")[0])["metas"]) == 50
        shows = _stored(db, "/catalog/series/top.json")
        assert shows[1] > time.time() - 60 and len(json.loads(shows[0])["metas"]) == 50
        # The first Browse afterwards is answered from memory: no Cinemeta request
        page = await catalog.browse("series", "", "", 0)
        assert page["items"][0]["id"] == "tt1000000" and len(cinemeta.asked) == 2
        # Warming again with both pages fresh asks for nothing
        await catalog.warm()
        assert len(cinemeta.asked) == 2

    _catalog_run(db, handler, check)


def test_warm_stops_at_the_first_failure_and_browse_then_answers_from_the_fallback_at_once(tmp_path, monkeypatch):
    monkeypatch.setattr(entertainment, "WARM_DELAY", 0)
    db = database(tmp_path)
    cinemeta = FakeCinemeta({("movie", ""): pages(60)})
    cinemeta.fail = True

    def handler(request):
        if request.url.host == "v3-cinemeta.strem.io":
            identity = request.url.path.rsplit("/", 1)[-1].removesuffix(".json")
            return httpx.Response(200, json=metadata(identity))
        return cinemeta.handler(request)

    async def check(catalog):
        # Day 8 (docs/SANDBOX.md "Known flaky tests"): 5 s timed out when the host's disk stalled the cache writes.
        await asyncio.wait_for(catalog.warm(), PATIENT)
        assert cinemeta.asked == [MOVIE_PAGE]  # Cinemeta is down: the shows' page isn't asked for as well
        page = await catalog.browse("movie", "", "", 0)
        assert page["items"] and {t["id"] for t in page["items"]} <= set(MOVIES)  # the negative cache: no wait
        assert cinemeta.asked.count(MOVIE_PAGE) == 1

    _catalog_run(db, handler, check)


def test_startup_warm_up_runs_in_the_background_and_never_delays_readiness(settings, fake_qbit, monkeypatch):
    monkeypatch.setattr(entertainment, "WARM_DELAY", 0)
    release = threading.Event()
    asked: list[str] = []
    cinemeta = FakeCinemeta({("movie", ""): pages(60), ("series", ""): pages(60, "series")})

    async def handler(request):
        if request.url.host != CATALOGS:
            return httpx.Response(404)
        asked.append(request.url.path)
        await asyncio.to_thread(release.wait, 30)  # Cinemeta is slow: startup and /readyz must not wait for it
        return cinemeta.handler(request)

    state = build_state(settings, qbit_transport=httpx.MockTransport(fake_qbit.handler),
                        http_transport=httpx.MockTransport(handler))
    started = time.monotonic()
    with TestClient(create_app(state=state, start_background=False, warm_catalog=True)) as client:
        # Started and ready while Cinemeta still hangs: an awaited warm-up would block startup for the 30 s hang
        ready = client.get("/readyz")
        assert ready.status_code == 200 and ready.json()["status"] == "ready"
        # Day 8 (docs/SANDBOX.md "Known flaky tests"): under the 30 s hang, not under 10 s: start-up's own database
        # writes took 12.7 s with the disk stalled. The waits below end when the thing happens (they were 5 s each).
        assert time.monotonic() - started < 25 and not release.is_set()  # generous: this host is loaded
        wait_until(lambda: asked)
        assert asked == [MOVIE_PAGE]  # the warm-up is under way, one page at a time
        release.set()
        wait_until(lambda: _stored(state.db, "/catalog/series/top.json") is not None)
        assert asked == [MOVIE_PAGE, SERIES_PAGE]
        assert _stored(state.db, "/catalog/movie/top.json") is not None
        assert _stored(state.db, "/catalog/series/top.json") is not None


def test_create_app_without_background_tasks_does_not_warm(settings, fake_qbit, monkeypatch):
    monkeypatch.setattr(entertainment, "WARM_DELAY", 0)
    asked: list[str] = []

    def handler(request):
        asked.append(request.url.path)
        return httpx.Response(404)

    state = build_state(settings, qbit_transport=httpx.MockTransport(fake_qbit.handler),
                        http_transport=httpx.MockTransport(handler))
    with TestClient(create_app(state=state, start_background=False)) as client:
        assert client.get("/readyz").status_code == 200
        time.sleep(0.1)
    assert not [p for p in asked if "/catalog/" in p]


def test_editorial_fallback_answers_by_its_deadline_while_title_lookups_hang(tmp_path, monkeypatch):
    """Cinemeta's lists fail and its title lookups hang (outage, cold cache): Browse answers EDITORIAL_SECONDS after
    its first lookup, with the titles it has cached, and the next Browse doesn't wait on the same lookups again."""
    monkeypatch.setattr(entertainment, "EDITORIAL_SECONDS", 1.0)
    db = database(tmp_path)
    cached = MOVIES[:2]
    with db.connect() as conn:
        for identity in cached:
            conn.execute("INSERT INTO entertainment_cache(key,payload,fetched_at) VALUES(?,?,?)",
                         (f"/meta/movie/{identity}.json", json.dumps(metadata(identity)), time.time()))
    release = asyncio.Event()
    lookups: list[str] = []

    async def handler(request):
        if request.url.host != "v3-cinemeta.strem.io":
            return httpx.Response(503)  # the popular lists are down
        lookups.append(request.url.path)
        await release.wait()
        identity = request.url.path.rsplit("/", 1)[-1].removesuffix(".json")
        return httpx.Response(200, json=metadata(identity))

    async def check(catalog):
        started = time.monotonic()
        page = await asyncio.wait_for(catalog.browse("movie", "", "", 0), 5)
        assert time.monotonic() - started < 4  # EDITORIAL_SECONDS after the cached two, not until the lookups end
        assert [t["id"] for t in page["items"]] == cached
        assert page["errors"] == ["Some titles could not be loaded. Try again shortly."]
        asked = len(lookups)
        started = time.monotonic()
        again = await asyncio.wait_for(catalog.browse("movie", "", "", 0), 5)
        assert time.monotonic() - started < 0.8  # under EDITORIAL_SECONDS: the hung lookups aren't waited on again
        assert [t["id"] for t in again["items"]] == cached and len(lookups) == asked
        release.set()  # Cinemeta answers: the lookups that carried on fill the cache
        for _ in range(200):
            await asyncio.sleep(0.02)
            if not catalog._editorial_jobs:
                break
        full = await catalog.browse("movie", "", "", 0)
        assert full["total"] == len(MOVIES) and not full["errors"]

    _catalog_run(db, handler, check)


def test_editorial_fallback_remembers_failed_lookups_for_a_minute(tmp_path, monkeypatch):
    monkeypatch.setattr(entertainment, "EDITORIAL_SECONDS", 60)  # not the deadline's test: a loaded host is slow
    monkeypatch.setattr(entertainment, "CACHE_WRITE_WAIT", PATIENT)  # wait for the 3 good titles' cache writes under load
    db = database(tmp_path)
    lookups: list[str] = []

    def handler(request):
        if request.url.host == "v3-cinemeta.strem.io":
            lookups.append(request.url.path)
            identity = request.url.path.rsplit("/", 1)[-1].removesuffix(".json")
            if identity in MOVIES[:3]:
                return httpx.Response(200, json=metadata(identity))
        return httpx.Response(503)  # everything else fails at once

    async def check(catalog):
        first = await catalog.browse("movie", "", "", 0)
        assert [t["id"] for t in first["items"]] == MOVIES[:3]
        assert sorted(lookups) == sorted(f"/meta/movie/{i}.json" for i in MOVIES)  # each asked once
        # Day 35 (#479 CI): `second` still checks SQLite cache via to_thread for every failed title, which crossed a
        # 0.5 s wall-clock bound under parallel CI load. Failure memory is asserted directly: zero lookups, all failed
        # paths recorded for BROWSE_RETRY, and no lingering editorial jobs.
        second = await asyncio.wait_for(catalog.browse("movie", "", "", 0), PATIENT)
        assert [t["id"] for t in second["items"]] == MOVIES[:3]
        assert len(lookups) == len(MOVIES)  # the failures are remembered: none asked again
        assert set(catalog._detail_failed) == {f"/meta/movie/{i}.json" for i in MOVIES[3:]}
        assert entertainment.BROWSE_RETRY == 60 and not catalog._editorial_jobs
        catalog._detail_failed = {p: 0.0 for p in catalog._detail_failed}  # BROWSE_RETRY later
        await catalog.browse("movie", "", "", 0)
        assert len(lookups) == 2 * len(MOVIES) - 3  # the failed ones asked again; the cached three not

    _catalog_run(db, handler, check)
