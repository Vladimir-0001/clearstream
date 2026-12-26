"""Day 27, the merge desk's review of the slow catalog change (docs/GET-AND-PLAY.md "Day 27: the sheet never waits on a
slow catalog", "Review round").

- M3: under a slow catalog a film's release lookup ran on the title index's title (no country, runtime or popularity)
  and was kept CACHE_SECONDS (600 s). A French film's French copy then counted as "not understood" and an English one
  led. The lookup is now provisional: kept FAILED_CACHE_SECONDS at most, it takes the catalog's title when it lands
  (``ReleaseFinder.landed``), and a lookup that has the catalog's title never gets its answer.
- m5: a failed catalog read left nothing behind, so every poll after it asked the catalog again and waited KNOWN_WAIT.
- n1: the reads still out were not dropped at sign-out or deletion: a name made again joined the old account's read.
- Ready-ahead off: no sentence, and the disk is not read."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import httpx

from app import readyahead
from app.routers import entertainment as routes
from tests.helpers import AppRequests, on_app_loop, wait_until
from tests.helpers import until as async_until
from tests.test_accounts import create, member
from tests.test_d27_slow_catalog_sheet import AVAIL, ID, KNOWN_S, META, SEARCH, _search
from tests.test_local_index import URL, net  # noqa: F401 - the local-index fixture
from tests.test_releases import _meta

FRENCH = ("Inception.2010.1080p.BluRay.x264.FRENCH-GRP", 40, "2000")
ENGLISH = ("Inception.2010.1080p.BluRay.x264-GRP", 12, "2000")  # >= WEAK_SEEDERS: no healthy-copy swap (day 27 speed)


def _french_meta(answered: list[bool], delay: float, gate: threading.Event | None = None) -> Any:
    """Cinemeta's title, a French film (its country decides which copies are understood), after ``delay`` s, or once
    ``gate`` is set."""
    body = _meta(ID, "Inception", "movie", "2010")
    body["meta"]["country"] = "France"

    async def later() -> httpx.Response:
        if gate is not None:
            await asyncio.to_thread(gate.wait, 30)
        else:
            await asyncio.sleep(delay)
        answered.append(True)
        return httpx.Response(200, json=body)

    return lambda request: later()


def _lead(data: dict[str, Any]) -> str:
    return str(data["choices"][0]["release"]["title"])


def test_a_lookup_started_on_the_index_s_title_takes_the_film_s_country_when_it_lands(net, upstream, monkeypatch):  # noqa: F811
    monkeypatch.setattr(routes, "KNOWN_WAIT", KNOWN_S, raising=False)
    net.local = [FRENCH, ENGLISH]
    answered: list[bool] = []
    # Day 37 (flake team; CI 5339): the catalog answered after a fixed 2.0 s, and a loaded worker's first answer took
    # longer, so the title had landed before it. The catalog now answers once the first answer is in: the lookup
    # starts on the index's title every time.
    lands = threading.Event()
    upstream.routes[META] = _french_meta(answered, 0.0, lands)
    _search(net.client, upstream)
    try:
        first = net.client.get(URL, params={"wait": 3, "play": "true"}).json()
        early = list(answered)  # read before the catalog may answer (the desk's review of #523: after the set, the
    finally:  # app's loop can append before the assert)
        lands.set()
    assert first["choices"] and not early
    # Without the film's country only English counts as understood: the 12-seeder English copy leads for now.
    assert _lead(first) == ENGLISH[0], first["choices"]
    finder = net.client.app.state.cs.releases
    key = ("admin", "movie", ID, None, None)
    assert wait_until(lambda: answered, 15)
    # Before: the provisional answer was kept 600 s, so the English copy still led. Now the French film's own copy
    # (40 sharing, its original language) leads, and the lookup that says so is the catalog title's own.
    assert wait_until(lambda: _lead(net.client.get(URL, params={"wait": 3, "play": "true"}).json()) == FRENCH[0], 10)
    final = finder._inflight.get(key) or finder._cache[key]
    assert final.title.country == "France"


def test_a_failed_catalog_read_answers_the_next_polls_without_asking_again(net, upstream, monkeypatch):  # noqa: F811
    monkeypatch.setattr(routes, "KNOWN_WAIT", KNOWN_S, raising=False)
    asked: list[bool] = []

    async def hangs_then_fails() -> httpx.Response:
        asked.append(True)
        await asyncio.sleep(1.0)
        return httpx.Response(502)

    upstream.routes[META] = lambda request: hangs_then_fails()
    _search(net.client, upstream)
    assert net.client.get(AVAIL, params={"library": "true"}).status_code == 200
    reads = net.client.app.state.cs._title_reads
    assert wait_until(lambda: all(job.done() for _, job in reads.values()), 10)
    # Before: the failed read was dropped, so each poll asked the catalog again (and waited KNOWN_WAIT on it).
    for _ in range(3):
        assert net.client.get(AVAIL).status_code == 200
    assert len(asked) == 1, "the failed read stood for the next polls"


async def _read_out(req: AppRequests, harness: Any, upstream: Any, who: Any, name: str, answered: list[bool]) -> None:
    """``name``'s account, signed in, with a title read still out (the catalog slow, its own search known),
    running on the app's single event loop so catalog refresh tasks never outlive or cross event loops."""
    upstream.routes[SEARCH] = lambda r: httpx.Response(200, json={"metas": [
        {"id": ID, "imdb_id": ID, "type": "movie", "name": "Inception", "releaseInfo": "2010"}]})
    found = await req.get("/api/entertainment/catalog", params={"kind": "movie", "q": "Inception"}, as_=who)
    assert found.status_code == 200 and [i["id"] for i in found.json()["items"]] == [ID], found.text
    avail = await req.get(AVAIL, params={"library": "true"}, as_=who)
    assert avail.status_code == 200 and not answered
    assert any(k[0] == name for k in harness.client.app.state.cs._title_reads)


def test_deleting_or_signing_out_an_account_drops_its_reads_still_out(net, upstream, monkeypatch):  # noqa: F811
    # Run all accounts' requests on net.client's single event loop via on_app_loop (matching production) so
    # EntertainmentCatalog._refreshes / _writes never attach to separate Screen event loops during app teardown.
    monkeypatch.setattr(routes, "KNOWN_WAIT", KNOWN_S, raising=False)
    answered: list[bool] = []
    upstream.routes[META] = _french_meta(answered, 3.0)
    create(net.client, "rowan")
    rowan = member(net.client, "rowan")
    create(net.client, "sister")
    sister = member(net.client, "sister")
    entertainment = net.client.app.state.cs.entertainment

    async def scenario(req: AppRequests) -> None:
        await _read_out(req, net, upstream, rowan, "rowan", answered)
        reads = net.client.app.state.cs._title_reads
        assert (await req.request("DELETE", "/api/admin/accounts/rowan")).status_code == 204
        # Before: the read stayed under the account's name until the catalog answered, for a name made again to join.
        assert not any(k[0] == "rowan" for k in reads)
        await _read_out(req, net, upstream, sister, "sister", answered)
        assert (await req.post("/api/auth/logout", as_=sister)).status_code in (200, 204)
        assert not any(k[0] == "sister" for k in reads)
        await async_until(
            lambda: len(answered) == 2 and not entertainment._refreshes and not entertainment._writes,
            timeout=15,
        )

    on_app_loop(net.client, scenario)


def test_ready_ahead_off_says_nothing_and_never_reads_the_disk(authed, monkeypatch):
    asked: list[int] = []
    monkeypatch.setattr(readyahead, "has_free_space", lambda path, need: asked.append(need) or False)
    assert authed.get("/api/ready-ahead").json()["note"] == ""
    assert asked == []  # before: "Getting your list ready…" or the pause, after a disk read, for a setting that's off
