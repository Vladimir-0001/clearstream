"""Get & play after an outage (docs/GET-AND-PLAY.md "Audit"): a lookup whose sources all failed was kept for ten
minutes, so "Try again" repeated "Your sources aren't answering" long after they were back; a crash inside the
lookup read as "None of your sources can supply this one"; and one download whose file couldn't be read failed
the whole availability answer that Play polls."""

from __future__ import annotations

import sqlite3
import time

import httpx

from app import partial, watch
from tests.test_local_index import URL, net  # noqa: F401 - the local-index fixture


def _fail_public(net, upstream) -> list[int]:  # noqa: F811
    asked: list[int] = []
    healthy = upstream.routes["index.example/api/v2.0/indexers/pub/results/torznab/api"]

    def broken(request: httpx.Request) -> httpx.Response:
        if dict(request.url.params).get("t") == "indexers":
            return healthy(request)
        asked.append(1)
        return httpx.Response(500)

    for who in ("all", "pub", "bm"):
        upstream.routes[f"index.example/api/v2.0/indexers/{who}/results/torznab/api"] = broken
    return asked


def test_a_failed_lookup_is_asked_again_soon_and_a_good_one_stays_cached(net, upstream, monkeypatch):  # noqa: F811
    monkeypatch.setattr(watch, "FAILED_CACHE_SECONDS", 0.3)
    net.local_mode = "down"
    healthy = dict(upstream.routes)
    asked = _fail_public(net, upstream)
    failed = net.client.get(URL, params={"wait": 5}).json()
    assert failed["complete"] is True and failed["errors"] and not failed["choices"]
    assert net.client.get(URL, params={"wait": 5}).json()["errors"]  # within the short window: the same answer
    calls = len(asked)
    # The sources are back: "Try again" a moment later finds the film instead of the outage.
    net.local_mode = "ok"
    upstream.routes.update(healthy)
    time.sleep(0.4)
    data = net.client.get(URL, params={"wait": 5}).json()
    assert data["choices"] and not data["errors"] and len(asked) == calls
    local = len(net.asked("local"))
    time.sleep(0.4)
    net.client.get(URL, params={"wait": 5})
    assert len(net.asked("local")) == local  # a good answer is still kept for CACHE_SECONDS


def test_a_lookup_that_crashes_says_so(net, monkeypatch):  # noqa: F811
    async def broken(_title):
        raise RuntimeError("boom")

    monkeypatch.setattr(net.client.app.state.cs.releases, "_sources", broken)
    monkeypatch.setattr(net.client.app.state.cs.releases, "local", lambda: None)
    data = net.client.get(URL, params={"wait": 5}).json()
    assert data["complete"] is True
    assert data["errors"] == [{"provider": "Clearstream", "message": "The search stopped unexpectedly"}]


def test_one_unreadable_download_does_not_fail_availability(authed, upstream, fake_qbit, monkeypatch):
    from tests.test_releases import _meta

    upstream.routes["v3-cinemeta.strem.io/meta/movie/tt1375666.json"] = lambda r: httpx.Response(
        200, json=_meta("tt1375666", "Inception", "movie", "2010"))
    fake_qbit.torrents["a" * 40] = {"hash": "a" * 40, "name": "Inception.2010.1080p.BluRay.x264-GRP",
                                    "state": "downloading", "progress": 0.2, "added_on": int(time.time())}

    async def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(partial, "stream_option", locked)
    resp = authed.get("/api/entertainment/availability/movie/tt1375666")
    assert resp.status_code == 200
    assert resp.json()["downloads"][0]["phase"] == "downloading" and resp.json()["downloads"][0]["stream"] is None
