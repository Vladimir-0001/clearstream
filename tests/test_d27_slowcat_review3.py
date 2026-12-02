"""Day 27, the merge desk's third review of the slow catalog change (docs/GET-AND-PLAY.md "Review round 3").

``would_start`` (which the routes' search caps charge) didn't match ``find`` for a top-up: a hover prefetch that
deferred the public sources, then the sheet's real ask, ran the public fan-out uncharged, and so did a real ask joining
a prefetch still running (it sets ``public_wanted``). The old rule had both holes too. Charges are counted through the
routes' own ``search_slot`` (its full signature)."""

from __future__ import annotations

from typing import Any

from app.routers import entertainment as routes
from tests.helpers import wait_until
from tests.test_local_index import THIN, URL, net  # noqa: F401 - the local-index fixture

KEY = ("admin", "movie", "tt1375666", None, None)


def _charges(monkeypatch) -> list[str]:
    charged: list[str] = []
    real_slot = routes.search_slot

    async def search_slot(state: Any, username: str, *, pool: str = "route", queue: bool = True,
                          patience: float = routes.SEARCH_SLOT_WAIT) -> None:
        charged.append(username)
        await real_slot(state, username, pool=pool, queue=queue, patience=patience)

    monkeypatch.setattr(routes, "search_slot", search_slot)
    return charged


def test_a_real_ask_topping_up_a_prefetch_s_deferred_answer_is_charged(net, monkeypatch):  # noqa: F811
    net.local = list(THIN)  # one copy: the prefetch defers the public sources for the real ask
    charged = _charges(monkeypatch)
    finder = net.client.app.state.cs.releases
    assert net.client.get(URL, params={"wait": 3, "prefetch": "true"}).status_code == 200
    assert wait_until(lambda: KEY not in finder._inflight, 10)
    assert finder._cache[KEY].public == "deferred"
    assert charged == []  # a prefetch is never charged
    assert net.client.get(URL, params={"wait": 3, "play": "true"}).status_code == 200
    # Before: the cached answer looked fresh to the routes, so the top-up and its public fan-out went uncharged.
    assert charged == ["admin"]
    assert len(net.asked("pub")) >= 1, "the real ask did ask the public sources"


def test_a_real_ask_joining_a_prefetch_still_out_is_charged(net, monkeypatch):  # noqa: F811
    net.local, net.local_mode, net.local_delay = list(THIN), "slow", 3.0  # the prefetch is still out when Play asks
    charged = _charges(monkeypatch)
    finder = net.client.app.state.cs.releases
    assert net.client.get(URL, params={"wait": 0, "prefetch": "true"}).status_code == 200
    assert KEY in finder._inflight and not finder._inflight[KEY].public_wanted.is_set()
    assert net.client.get(URL, params={"wait": 0, "play": "true"}).status_code == 200
    # Before: joining an in-flight search was never charged, though it woke the public sources.
    assert charged == ["admin"]
    assert wait_until(lambda: KEY not in finder._inflight, 15)
    assert net.client.get(URL, params={"wait": 0, "play": "true"}).status_code == 200
    assert charged == ["admin"], "the answer it left is fresh: nothing new to charge"


def test_a_prefetch_asking_for_more_never_tops_up_the_public_sources(net, monkeypatch):  # noqa: F811
    # Review 4: "More versions" with prefetch=true (crafted; no client sends both) topped up the public sources, and
    # the routes charge no prefetch: a public fan-out outside SEARCHES_PER_USER and the in-flight cap.
    net.local = list(THIN)
    charged = _charges(monkeypatch)
    finder = net.client.app.state.cs.releases
    assert net.client.get(URL, params={"wait": 3, "prefetch": "true"}).status_code == 200
    assert wait_until(lambda: KEY not in finder._inflight, 10)
    assert finder._cache[KEY].public == "deferred"
    before = len(net.asked("pub"))
    assert net.client.get(URL, params={"wait": 3, "prefetch": "true", "more": "true"}).status_code == 200
    assert wait_until(lambda: KEY not in finder._inflight, 10)
    assert charged == [] and len(net.asked("pub")) == before, "before: one uncharged public ask"
