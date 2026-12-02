"""Day 27, the slow catalog change merged with Get & play on the TV (review 2, m-B; docs/GET-AND-PLAY.md "Review round
2"). The TV's lookup (``order=true``) takes ``play_order``'s first copy at once when ``play_now`` says so. A provisional
answer (judged on the title index's title, without the film's country) never says so, and the catalog's title still
reaches the lookup through ``landed`` on these asks (registered before their early return)."""

from __future__ import annotations

import pytest

from app.routers import entertainment as routes
from tests.helpers import wait_until
from tests.test_accounts import create, member
from tests.test_d27_slow_catalog_sheet import ID, KNOWN_S, META, _search, _slow_meta
from tests.test_local_index import URL, net  # noqa: F401 - the local-index fixture


@pytest.mark.parametrize("who", ["admin", "rowan"])
def test_a_provisional_answer_never_lets_the_tv_take_a_copy_at_once(net, upstream, monkeypatch, who):  # noqa: F811
    # Review 3 (NIT): as a member too, whose answer PT-91 strips of its timings before the TV's early return.
    monkeypatch.setattr(routes, "KNOWN_WAIT", KNOWN_S)
    answered: list[float] = []
    upstream.routes[META] = _slow_meta(answered)
    if who != "admin":
        create(net.client, who)
    client = net.client if who == "admin" else member(net.client, who)
    _search(client, upstream)
    first = client.get(URL, params={"wait": 3, "play": "true", "order": "true"}).json()
    # Before: play_now true on the stripped title's answer, so the TV took its first copy at once.
    assert first["play_order"] and first["provisional"] is True and first["play_now"] is False, first
    timed = {"started_at", "searched_at"} & set(first)
    assert timed == ({"started_at", "searched_at"} if who == "admin" else set()), "PT-91: a member's has no timings"
    finder = net.client.app.state.cs.releases
    key = (who, "movie", ID, None, None)
    assert wait_until(lambda: answered, 20)
    # landed reached the TV's lookup: dropped, or holding the catalog's title (its popularity; the preview has none).
    assert wait_until(lambda: key not in finder._cache or finder._cache[key].title.popularity == 5.0, 10)
    again = client.get(URL, params={"wait": 3, "play": "true", "order": "true"}).json()
    assert again["provisional"] is False and again["play_now"] is True, again
    assert ({"started_at", "searched_at"} & set(again)) == timed
