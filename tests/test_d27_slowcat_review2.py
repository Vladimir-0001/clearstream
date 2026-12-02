"""Day 27, the merge desk's second review of the slow catalog change (docs/GET-AND-PLAY.md "Day 27", "Review round 2").

- M-B: a provisional lookup (the title index's title: no popularity) judged every namesake with a popularity notable
  and kept that verdict a day, so the lookup redone with the catalog's title matched strictly for 24 h. A provisional
  lookup now keeps no namesake verdict.
- m-A: the routes' search caps used their own copy of the cache rule, which didn't know a provisional answer's 20 s:
  a provisional re-ask after 20 s started a search with a public fan-out that was never charged. They now ask
  ``ReleaseFinder.would_start``, the rule ``find`` itself uses.
- M-A (the browser keeping a provisional answer) is tested in tests/d27_slow_catalog.cjs; ``provisional`` is in the
  answer (here)."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app import watch
from app.routers import entertainment as routes
from tests.helpers import wait_until
from tests.test_d27_slow_catalog_sheet import ID, KNOWN_S, META
from tests.test_local_index import URL, net  # noqa: F401 - the local-index fixture
from tests.test_releases import _meta

TWIN = "tt9900001"  # an obscure film also named "Inception" (popularity 0.1 against the real one's 5.0)
SEARCH = "v3-cinemeta.strem.io/catalog/movie/top/search=Inception.json"


def _catalog(upstream: Any, answered: list[bool], delay: float) -> None:
    """Cinemeta: "Inception" finds the film and its obscure namesake at once; the film's own title answers after
    ``delay`` s (the slow catalog), the namesake's at once."""
    upstream.routes[SEARCH] = lambda r: httpx.Response(200, json={"metas": [
        {"id": ID, "imdb_id": ID, "type": "movie", "name": "Inception", "releaseInfo": "2010"},
        {"id": TWIN, "imdb_id": TWIN, "type": "movie", "name": "Inception", "releaseInfo": "2014"}]})
    upstream.routes[f"v3-cinemeta.strem.io/meta/movie/{TWIN}.json"] = lambda r: httpx.Response(
        200, json=_meta(TWIN, "Inception", "movie", "2014", popularity=0.1))

    async def later() -> httpx.Response:
        await asyncio.sleep(delay)
        answered.append(True)
        return httpx.Response(200, json=_meta(ID, "Inception", "movie", "2010"))

    upstream.routes[META] = lambda r: later()


def _searched(client: Any) -> None:
    assert client.get("/api/entertainment/catalog", params={"kind": "movie", "q": "Inception"}).status_code == 200


def test_a_provisional_lookup_keeps_no_namesake_verdict(net, upstream, monkeypatch):  # noqa: F811
    monkeypatch.setattr(routes, "KNOWN_WAIT", KNOWN_S)
    answered: list[bool] = []
    # Longer than the search's own wait on its namesakes' details (DISAMBIGUATE_SECONDS), which asks the film's too.
    _catalog(upstream, answered, 6.0)
    _searched(net.client)
    first = net.client.get(URL, params={"wait": 3, "play": "true"}).json()
    # Judged on the title index's title (no popularity), the obscure namesake counts as notable: strict, this once.
    assert first["ambiguous_title"] is True, first
    finder = net.client.app.state.cs.releases
    assert wait_until(lambda: answered, 15)
    assert wait_until(lambda: ("admin", "movie", ID, None, None) not in finder._inflight, 15)
    # The member's catalog read done in the app, not only answered by the fake (desk, CI 3534): a lookup within those
    # few ms joins it with none of its KNOWN_WAIT left (title_soon), so it is provisional, and strict, once more.
    assert wait_until(lambda: ("admin", "movie", ID) not in net.client.app.state.cs._title_reads, 15)
    # Before: that verdict was kept a day, so the lookup with the catalog's title (popularity 5.0) stayed strict.
    again = net.client.get(URL, params={"wait": 3, "play": "true"}).json()
    assert again["ambiguous_title"] is False, again
    assert first["provisional"] is True and again["provisional"] is False  # M-A: the answer says which it is


def test_a_provisional_re_ask_after_its_20_s_is_charged_as_a_new_search(net, upstream, monkeypatch):  # noqa: F811
    monkeypatch.setattr(routes, "KNOWN_WAIT", KNOWN_S)
    monkeypatch.setattr(watch, "FAILED_CACHE_SECONDS", 0.5)  # a provisional answer's keep, shrunk
    answered: list[bool] = []
    _catalog(upstream, answered, 6.0)
    _searched(net.client)
    charged: list[str] = []
    real_slot = routes.search_slot

    async def search_slot(state: Any, username: str, *, pool: str = "route", queue: bool = True,
                          patience: float = routes.SEARCH_SLOT_WAIT) -> None:
        charged.append(username)
        await real_slot(state, username, pool=pool, queue=queue, patience=patience)

    monkeypatch.setattr(routes, "search_slot", search_slot)
    finder = net.client.app.state.cs.releases
    key = ("admin", "movie", ID, None, None)
    assert net.client.get(URL, params={"wait": 3, "play": "true"}).status_code == 200
    assert wait_until(lambda: key not in finder._inflight, 10) and not answered
    assert wait_until(lambda: finder.would_start(key, provisional=True), 10)  # past the provisional answer's keep
    started = finder._cache[key]
    assert net.client.get(URL, params={"wait": 3, "play": "true"}).status_code == 200
    assert (finder._inflight.get(key) or finder._cache[key]) is not started, "find started a second search"
    # Before: the routes thought the answer good for 600 s, so the second search went uncharged.
    assert charged == ["admin", "admin"]
    assert wait_until(lambda: answered, 15)  # the catalog's read is in before the app shuts down
