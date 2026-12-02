"""Round-5 security review (docs/SECURITY.md, "Round 5"): release lookups that miss the cache are bounded. Before,
``season`` (0-500) and ``episode`` (0-10000) were not checked against the title, so every new number was a new
Search with a public fan-out, and nothing capped how many of those one account started; "Check again" kept its
buckets in the sign-in/request limiter's shared 10,000-key LRU."""

from __future__ import annotations

import httpx
import pytest

from app.routers import entertainment
from tests.test_local_index import make_net
from tests.test_releases import _meta

SHOW = "tt8100006"
BARE = "tt0903747"  # a series whose catalog entry lists no episodes


def _series(net, upstream):
    eps = [{"season": 1, "episode": e, "title": f"Episode {e}"} for e in range(1, 7)]
    upstream.routes[f"v3-cinemeta.strem.io/meta/series/{SHOW}.json"] = lambda r: httpx.Response(
        200, json=_meta(SHOW, "Crown of Embers", "series", "2011–2019", videos=eps))
    upstream.routes[f"v3-cinemeta.strem.io/meta/series/{BARE}.json"] = lambda r: httpx.Response(
        200, json=_meta(BARE, "Breaking Bad", "series", "2008–2013"))


@pytest.fixture
def net(make_client, settings, upstream):
    n = make_net(make_client, settings, upstream)
    _series(n, upstream)
    return n


def _url(identity=SHOW):
    return f"/api/entertainment/releases/series/{identity}"


def test_a_season_or_episode_the_title_does_not_list_is_422_and_searches_nothing(net):
    ok = net.client.get(_url(), params={"season": 1, "episode": 2, "wait": 5})
    assert ok.status_code == 200
    asked = len(net.calls)
    for params in ({"season": 1, "episode": 99}, {"season": 7}, {"season": 7, "episode": 1}, {"season": 0}):
        res = net.client.get(_url(), params={**params, "wait": 0})
        assert res.status_code == 422, params
    assert len(net.calls) == asked, "no source was asked for an episode the title doesn't list"
    assert net.client.get(_url(), params={"season": 1, "wait": 0}).status_code == 200  # a listed season (packs)
    assert net.client.get(_url(), params={"wait": 0}).status_code == 200  # the whole series
    # The episode list is unknown: any number is allowed, as before.
    assert net.client.get(_url(BARE), params={"season": 5, "episode": 50, "wait": 0}).status_code == 200


def test_cache_misses_are_charged_per_user_and_cached_answers_are_free(net, monkeypatch):
    monkeypatch.setattr(entertainment, "SEARCHES_PER_USER", 3)
    for episode in (1, 2, 3):
        assert net.client.get(_url(), params={"season": 1, "episode": episode, "wait": 5}).status_code == 200
    refused = net.client.get(_url(), params={"season": 1, "episode": 4, "wait": 5})
    assert refused.status_code == 429 and int(refused.headers["retry-after"]) >= 1
    # The chooser's polls and Play after the sheet opened ask for a lookup already made: never refused.
    for _ in range(5):
        assert net.client.get(_url(), params={"season": 1, "episode": 2, "wait": 5}).status_code == 200
    # Hover prefetch keeps its own caps (tests/test_search_load.py) and is not charged here.
    assert net.client.get(_url(), params={"season": 1, "episode": 5, "wait": 0, "prefetch": "true"}).status_code == 200


def test_new_searches_in_flight_are_capped_server_wide_and_joining_one_is_free(net, monkeypatch):
    monkeypatch.setattr(entertainment, "SEARCHES_IN_FLIGHT", 1)
    monkeypatch.setattr(entertainment, "SEARCH_SLOT_WAIT", 0.3)
    net.local_mode, net.local_delay = "slow", 3.0  # the first lookup stays in flight
    first = net.client.get(_url(), params={"season": 1, "episode": 1, "wait": 0})
    assert first.status_code == 200 and first.json()["complete"] is False
    busy = net.client.get(_url(), params={"season": 1, "episode": 2, "wait": 0})
    assert busy.status_code == 429 and busy.headers["retry-after"] == "5" and "searches" in busy.json()["detail"]
    assert net.client.get(_url(), params={"season": 1, "episode": 1, "wait": 0}).status_code == 200  # joins it
    done = net.client.get(_url(), params={"season": 1, "episode": 1, "wait": 10}).json()
    assert done["complete"]
    assert net.client.get(_url(), params={"season": 1, "episode": 2, "wait": 0}).status_code == 200  # a slot again


def test_check_again_has_its_own_limiter_not_the_sign_in_one(net):
    state = net.client.app.state.cs
    for _ in range(3):
        net.client.get("/api/entertainment/releases/movie/tt1375666", params={"wait": 5, "refresh": "true"})
    shared = [k for k in state.limiter._hits if str(k).startswith(("refresh:", "search:"))]
    assert shared == [], "title/episode keys never push sign-in or request buckets out of the shared LRU"
    own = entertainment.lookup_limiter(state)
    assert any(str(k).startswith("refresh:title:movie/tt1375666") for k in own._hits)
    assert own.max_keys < state.limiter.max_keys


def test_play_and_the_title_sheet_skip_the_server_wide_queue_but_not_the_per_user_cap(net, monkeypatch):
    # Day-1 review (docs/SECURITY.md "Day 1 review"): a Play pressed while other searches filled every slot got 429.
    monkeypatch.setattr(entertainment, "SEARCHES_IN_FLIGHT", 1)
    monkeypatch.setattr(entertainment, "SEARCH_SLOT_WAIT", 0.3)
    monkeypatch.setattr(entertainment, "SEARCHES_PER_USER", 2)
    net.local_mode, net.local_delay = "slow", 3.0
    assert net.client.get(_url(), params={"season": 1, "episode": 1, "wait": 0}).status_code == 200
    # The chooser waits for a free slot (and isn't charged when it gets none).
    assert net.client.get(_url(), params={"season": 1, "episode": 2, "wait": 0}).status_code == 429
    play = net.client.get(_url(), params={"season": 1, "episode": 3, "wait": 0, "play": "true"})
    assert play.status_code == 200, "before the fix: 429 behind the server-wide cap"
    # Still charged per user: two new searches a minute here, and Play's was the second.
    refused = net.client.get(_url(), params={"season": 1, "episode": 4, "wait": 0, "play": "true"})
    assert refused.status_code == 429 and "Too many new searches" in refused.json()["detail"]
