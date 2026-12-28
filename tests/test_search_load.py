"""Search load limits (docs/LOCAL-INDEX.md "Load limits", round 3): a typed search that outlived the local index's
budget answers the next identical search from its landed answer; "Check again" can't turn every click into a public
fan-out; hover prefetch is capped per user, server-wide, and while the local index is busy."""

from __future__ import annotations

import time

import httpx
import pytest

from app.providers.catalog import LOCAL_INDEX_ID
from app.routers import entertainment
from tests.test_local_index import PUBLIC, RICH, THIN, URL, _titles, make_net
from tests.test_releases import _meta


@pytest.fixture
def net(make_client, settings, upstream):
    return make_net(make_client, settings, upstream)


def _state(n):
    return n.client.app.state.cs


def test_a_late_local_answer_answers_the_same_typed_search_again(net):
    """Cold Bitmagnet queries took 2.4-6.9 s live: the first search falls back, the local answer lands later. It used
    to be thrown away (typed search bypassed the local answer cache), so the same search went cold and slow again."""
    net.local_mode, net.local_delay = "slow", 1.0
    first = net.client.get("/api/search", params={"q": "Inception"}).json()
    assert first["scope"] == "all" and PUBLIC[0] in {r["title"] for r in first["results"]}
    time.sleep(1.0)  # the local answer lands in the background
    started = time.monotonic()
    again = net.client.get("/api/search", params={"q": "Inception"}).json()
    assert time.monotonic() - started < 0.4  # not another budget's wait
    assert again["scope"] == "local" and {r["title"] for r in again["results"]} == {t for t, _, c in RICH if c != "6000"}
    assert len(net.asked("local")) == 1  # Bitmagnet was asked once for both


def test_typed_search_and_release_lookups_share_one_answer_per_query_only(net):
    """The cache is per exact query: a typed search never answers a release lookup or another page."""
    net.client.get("/api/search", params={"q": "Inception"})
    net.client.get("/api/search", params={"q": "Inception", "page": 2})
    net.client.get(URL, params={"wait": 5})
    assert [p.get("t") for p in net.asked("local")] == ["search", "search", "movie"]


def test_check_again_on_a_thin_answer_is_not_a_public_fan_out_per_click(net):
    net.local = list(THIN)  # thin: every new lookup tops it up from the public sources
    net.client.get(URL, params={"wait": 5})
    per_lookup = len(net.asked("pub"))
    assert per_lookup >= 1
    for _ in range(7):
        data = net.client.get(URL, params={"wait": 5, "refresh": "true"}).json()
        assert data["complete"] and PUBLIC[0] in _titles(data)  # a refused refresh still answers, from the cache
    assert len(net.asked("pub")) == per_lookup * (1 + entertainment.REFRESH_PER_TITLE)
    assert len(net.asked("local")) == 1  # and the local index answered every one from its 5-minute answer


def test_check_again_is_capped_per_user_across_titles(net, monkeypatch):
    monkeypatch.setattr(entertainment, "REFRESH_PER_TITLE", 100)
    monkeypatch.setattr(entertainment, "REFRESH_PER_USER", 2)
    net.local = list(THIN)
    net.client.get(URL, params={"wait": 5})
    per_lookup = len(net.asked("pub"))
    for _ in range(4):
        net.client.get(URL, params={"wait": 5, "refresh": "true", "more": "true"})
    assert len(net.asked("pub")) == per_lookup * 3


def test_hover_prefetch_is_capped_per_user_and_server_wide(net, monkeypatch):
    monkeypatch.setattr(entertainment, "PREFETCH_PER_USER", 3)
    answers = [net.client.get(URL, params={"wait": 0, "prefetch": "true"}).json() for _ in range(5)]
    assert [a.get("prefetch") for a in answers] == [None, None, None, "skipped", "skipped"]
    assert answers[3]["retry_after"] >= 1 and answers[3]["complete"] is False
    real = net.client.get(URL, params={"wait": 5}).json()  # the real lookup is never refused
    assert real["complete"] and real["choices"]
    # Server-wide: every user's prefetches share one budget.
    monkeypatch.setattr(entertainment, "PREFETCH_PER_USER", 100)
    monkeypatch.setattr(entertainment, "PREFETCH_PER_SERVER", 6)  # 3 already spent above
    for expected in (None, None, None, "skipped"):
        assert net.client.get(URL, params={"wait": 0, "prefetch": "true"}).json().get("prefetch") == expected
    assert entertainment.prefetch_refused(_state(net), "someone-else") > 0


def _wait(check, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not check() and time.monotonic() < deadline:
        time.sleep(0.05)


def test_no_prefetch_starts_while_the_local_index_is_busy(net, upstream):
    eps = [{"season": s, "episode": 1, "title": "E1", "released": "2011-01-01T00:00:00.000Z"} for s in (1, 2, 3)]
    upstream.routes["v3-cinemeta.strem.io/meta/series/tt8100006.json"] = lambda r: httpx.Response(
        200, json=_meta("tt8100006", "Crown of Embers", "series", "2011–2019", videos=eps)
    )
    net.local = [*RICH, *((f"Crown.of.Embers.S0{s}E01.1080p.BluRay.x264-GRP", 30, "5000") for s in (1, 2, 3))]
    net.local_mode, net.local_delay = "slow", 1.5
    local = _state(net).registry.providers[LOCAL_INDEX_ID]
    assert local.busy() == 0
    for season in (1, 2, 3):  # three real lookups keep Bitmagnet busy
        net.client.get("/api/entertainment/releases/series/tt8100006", params={"wait": 0, "season": season,
                                                                                "episode": 1})
    _wait(lambda: local.busy() >= entertainment.PREFETCH_BUSY, 2.0)
    assert local.busy() >= entertainment.PREFETCH_BUSY  # #159: an episode asks season+ep beside the season
    asked = len(net.asked("local"))
    busy = net.client.get(URL, params={"wait": 0, "prefetch": "true"}).json()
    assert busy == {"prefetch": "skipped", "retry_after": 1, "complete": False}
    assert len(net.asked("local")) == asked  # nothing new reached Bitmagnet
    _wait(lambda: local.busy() == 0)
    assert local.busy() == 0
    assert net.client.get(URL, params={"wait": 5, "prefetch": "true"}).json()["complete"] is True


@pytest.mark.parametrize("flag", ["prefetch", "refresh"])
def test_load_limits_never_skip_the_local_index_or_its_cache(net, flag):
    """Neither path sends a lookup straight to the public sources: a good local answer stays the answer."""
    net.client.get(URL, params={"wait": 5})
    data = net.client.get(URL, params={"wait": 5, flag: "true"}).json()
    assert data["complete"] and data["more"] == "available"
    assert net.asked("pub") == [] and len(net.asked("local")) == 1
