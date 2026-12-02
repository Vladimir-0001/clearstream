"""Day 26, promise 2 (docs/GET-AND-PLAY.md "Day 26: a slow catalog never holds Get & play").

A release lookup judges no result until its namesake check (``ReleaseFinder._ambiguous``: a catalog search for the
title's name) is in. Since PT-88 a member's own search fills only that member's row, so the check, which reads the
shared row, is always a fresh Cinemeta search. With Cinemeta answering in 25 s (the kit's ``slow.json``), Get & play's
press took 28.87 s to its first frame on d8ded7e, against 5.04 s on f98dee4. The check now gets NAMESAKE_WAIT: past
it, matching is lenient this once (as when the catalog search fails), and the check's verdict is kept for later."""

from __future__ import annotations

import asyncio
import time

import httpx

from app import watch
from app.entertainment import Title
from tests.test_local_index import URL, net  # noqa: F401 - the local-index fixture

SEARCH = "v3-cinemeta.strem.io/catalog/movie/top/search=Inception.json"
SLOW_S = 5.0
INCEPTION = Title(id="tt1375666", kind="movie", title="Inception", year="2010")


def _slow_search(answered: list[float]):
    """Cinemeta's search for "Inception", answered after SLOW_S (its only result is the title itself)."""

    async def later() -> httpx.Response:
        await asyncio.sleep(SLOW_S)
        answered.append(time.monotonic())
        return httpx.Response(200, json={"metas": [{"id": INCEPTION.id, "type": "movie", "name": "Inception",
                                                    "releaseInfo": "2010"}]})

    return lambda request: later()


def _searches(upstream) -> int:
    return len([r for r in upstream.requests if "search=" in r.url.path])


def _until(check, limit: float) -> bool:
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return check()


def test_a_slow_catalog_search_never_holds_the_release_lookup(net, upstream, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(watch, "NAMESAKE_WAIT", 0.3, raising=False)
    answered: list[float] = []
    upstream.routes[SEARCH] = _slow_search(answered)
    started = time.monotonic()
    data = net.client.get(URL, params={"wait": 3, "play": "true"}).json()
    took_ms = int((time.monotonic() - started) * 1000)
    # Before: nothing was judged until the 5 s search, so the 3 s ask came back with no choice to play.
    assert data["choices"], data
    assert data["settled"] is True
    assert took_ms < 2500, took_ms  # the local answer and NAMESAKE_WAIT, not the catalog's 5 s
    assert not answered  # answered while the catalog search was still out


def test_the_slow_check_goes_on_and_its_verdict_is_kept_for_the_next_lookup(net, upstream, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(watch, "NAMESAKE_WAIT", 0.3, raising=False)
    answered: list[float] = []
    upstream.routes[SEARCH] = _slow_search(answered)
    assert net.client.get(URL, params={"wait": 3, "play": "true"}).json()["choices"]
    finder = net.client.app.state.cs.releases
    # The search answers after SLOW_S; its clean "no namesake" is then kept, so the next lookup asks nothing.
    # PT-88b: the verdict is the member's own, keyed (account, kind, id)
    def kept() -> tuple | None:
        return next((k for k in finder.__dict__.get("_namesakes", {}) if k[1:] == (INCEPTION.kind, INCEPTION.id)), None)

    assert _until(lambda: kept() is not None, SLOW_S + 15)
    key = kept()
    assert key[0] is not None, "the member's own verdict, not the server's shared one"
    assert finder._namesakes[key][1] is False
    assert _searches(upstream) == 1
    assert asyncio.run(finder._ambiguous(INCEPTION, key[0])) is False
    assert _searches(upstream) == 1  # kept: Cinemeta isn't asked again


def test_the_servers_own_lookup_waits_for_the_namesake_verdict(net, upstream, monkeypatch) -> None:  # noqa: F811
    """PT-88b's review after #160: ready-ahead and Follow (account None) pick a release unattended, so a late,
    lenient verdict could fetch a namesake's bare-name episode. They are not capped by NAMESAKE_WAIT."""
    monkeypatch.setattr(watch, "NAMESAKE_WAIT", 0.3, raising=False)
    answered: list[float] = []
    upstream.routes[SEARCH] = _slow_search(answered)
    finder = net.client.app.state.cs.releases
    asyncio.run(finder.find(INCEPTION, None, None, settled=True))
    assert answered, "the server's lookup judged before the catalog's namesake search answered"
    assert (None, INCEPTION.kind, INCEPTION.id) in finder._namesakes
