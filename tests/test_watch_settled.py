"""A settled answer ends "More versions may still appear" (round 4, docs/GET-AND-PLAY.md "Round 4").

An episode the local index has only in a season pack is playable from the local answer, but the answer stayed
``complete: false`` until the public top-up finished, up to QUERY_TIMEOUT (30 s) per query: the chooser spun for
about 35 s. The answer now says ``settled`` once the local result can be played, and the public top-up of an episode
a local pack covers is cut off after PACK_PUBLIC_SECONDS."""

from __future__ import annotations

import time

import pytest

from app import watch
from tests.test_local_index import net  # noqa: F401 - the local-index fixture
from tests.test_watch_pack_episode import RELEASES, _pack_choice, show  # noqa: F401 - fixtures


def test_a_pack_covered_episode_settles_at_once_and_completes_without_waiting_out_the_public_sources(
        show, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(watch, "PACK_PUBLIC_SECONDS", 2.0)
    show.public_delay = 8.0  # a public source that would hold the answer for 8 s
    started = time.monotonic()
    first = show.client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 0.5}).json()
    assert first["settled"] is True and first["complete"] is False and first["more"] == "searching"
    assert _pack_choice(first)  # playable now
    data = first
    while not data["complete"] and time.monotonic() - started < 10:
        data = show.client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 4}).json()
    assert data["complete"] is True and time.monotonic() - started < 5  # not the public source's 8 s
    assert data["errors"] == []  # members don't read "some sources didn't answer"
    assert any(q["error"] and "Not waited for" in q["error"] for q in data["queries"])  # the admin can see it


def test_a_thin_answer_is_not_settled_until_something_plays_and_more_versions_waits_for_every_source(
        show, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(watch, "PACK_PUBLIC_SECONDS", 0.5)
    show.local = []  # nothing local: the public sources are the answer
    show.public_delay = 1.5
    first = show.client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 0.5}).json()
    assert first["settled"] is False and first["complete"] is False
    # "More versions" after a pack-covered answer asks the public sources and is not cut off.
    show.local = [("Crown.of.Embers.S02.1080p.BluRay.x264-GRP", 30, "5000")]
    show.public_delay = 1.5
    started = time.monotonic()
    more = show.client.get(RELEASES, params={"season": 2, "episode": 2, "wait": 5, "more": "true"}).json()
    assert more["complete"] is True and time.monotonic() - started >= 1.4
    assert not any(q["error"] and "Not waited for" in (q["error"] or "") for q in more["queries"])


def test_more_versions_after_a_cut_off_answer_asks_the_public_sources_again_and_waits_for_them(
        show, monkeypatch) -> None:  # noqa: F811
    """Review of round 4: a cut-off answer read ``more: None`` and was cached for 10 min, so "More versions" could
    never reach the public sources the 12 s deadline cut off on that episode."""
    monkeypatch.setattr(watch, "PACK_PUBLIC_SECONDS", 0.5)
    show.public_delay = 1.5
    data = show.client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json()
    assert data["complete"] is True and data["more"] == "available"  # cut off: "More versions" is still offered
    asked = len(show.asked("pub"))
    cached = show.client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json()
    assert cached["more"] == "available" and len(show.asked("pub")) == asked  # the cached answer, nothing asked
    started = time.monotonic()
    more = show.client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5, "more": "true"}).json()
    assert more["complete"] is True and time.monotonic() - started >= 1.4  # waited for the slow public source
    assert len(show.asked("pub")) > asked and more["more"] is None
    assert not any(q["error"] and "Not waited for" in q["error"] for q in more["queries"])
    assert _pack_choice(more)  # the local pack is still offered


def test_early_play_can_use_local_hd_while_the_public_answer_is_pending(net):  # noqa: F811
    from tests.test_local_index import THIN, URL

    net.local = THIN
    net.public_delay = 0.75
    data = net.client.get(URL, params={"play": True, "early": True, "wait": 5}).json()
    assert data["settled"] and not data["complete"], (data["complete"], data["choices"])
    top = data["choices"][0]["release"]
    assert top["quality"]["resolution"] == 1080 and top["availability"]["level"] in {"fast", "good"}
    # The public top-up still finishes for the chooser. A long Play poll without
    # early must keep waiting even if the local answer is already settled.
    later = net.client.get(URL, params={"play": True, "wait": 5}).json()
    assert later["complete"] and not later["errors"]


@pytest.mark.parametrize("variant", ["720p", "2160p", "weak", "size", "language", "quality", "seeders",
                                     "more", "no_wait_bound", "ordinary", "tv"])
def test_early_play_preserves_full_search_when_the_fast_path_does_not_apply(net, monkeypatch, variant):  # noqa: F811
    from app.releases import preferences
    from tests.test_local_index import THIN, URL

    net.local = THIN
    net.public_delay = 0.2
    params = {"play": True, "early": True, "wait": 5}
    if variant in {"720p", "2160p", "weak"}:
        title, seeds, cat = THIN[0]
        net.local = [(title.replace("1080p", variant), seeds, cat)] if variant != "weak" else [(title, 1, cat)]
    elif variant == "language":
        monkeypatch.setitem(preferences, "language", "French")
    elif variant in {"quality", "size", "seeders"}:
        monkeypatch.setitem(preferences, "prefer", "smaller" if variant == "size" else variant)
    elif variant == "more":
        params["more"] = True
    elif variant == "tv":
        params["order"] = True
    elif variant == "no_wait_bound":
        del params["wait"]
    elif variant == "ordinary":
        del params["play"]
    result = net.client.get(URL, params=params).json()
    assert result["complete"] and not result["errors"]
    assert net.asked("pub")


def test_early_play_never_substitutes_an_alternate_or_uses_provisional_metadata():
    from app.routers.entertainment import _early_play

    copy = {"title": "HD", "play_rank": 1, "torrent_url": "local", "quality": {"resolution": 1080},
            "availability": {"level": "good"}}
    found = {"choices": [{"release": copy}]}
    assert _early_play(found)
    assert not _early_play({**found, "provisional": True})
    assert not _early_play({**found, "stale_sources": ["pending"]})
    for resolution in (None, 720, 2160):
        other = {**copy, "title": "First", "play_rank": 0, "quality": {"resolution": resolution}}
        assert not _early_play({"choices": [{"release": other, "alternates": [copy]}]})
