"""Day 27, feature team: Get & play from the TV (docs/GET-AND-PLAY.md "Day 27: Get & play on the TV").

Two small server pieces the TV app reads instead of carrying its own copy of the web's rules (its app.js and core.js
are at their byte budgets):
- ``play_order`` / ``play_now`` on a release lookup asked with ``order=true``: the copies Get & play tries, in the web's
  ``playCandidates`` order, and whether the first may be taken before every source answered (``releaseChoices``);
- ``opening`` on an availability stream: how much of the opening Play waits for is in (the web's ``prepStatus``).
Both come from the asking member's own answer; no new shared state."""

from __future__ import annotations

from app.routers.entertainment import play_order
from tests.test_local_index import URL, net  # noqa: F401 - the local-index fixture


def _rel(title: str, rank: int, *, level: str = "good", res: int = 1080, size: int | None = 1,
         external: bool = False, link: bool = True, year_differs: bool = False) -> dict:
    return {"title": title, "provider": "p", "torrent_url": None, "magnet_url": "magnet:?xt=urn:btih:x" if link else None,
            "availability": {"level": level}, "quality": {"resolution": res}, "size_bytes": size,
            "compat": {"level": "external" if external else "direct"}, "confidence": {"year_differs": year_differs},
            "play_rank": rank}


def test_play_order_is_the_webs_play_candidates() -> None:
    found = {"choices": [
        {"recommended": False, "release": _rel("4k", 4, res=2160, size=10), "alternates": [_rel("converted", 5, external=True, size=1)]},
        {"recommended": True, "release": _rel("recommended", 0, size=9), "alternates": [_rel("small", 1, size=2), _rel("big", 2, size=8)]},
        {"recommended": False, "release": _rel("nobody", 6, level="none"), "alternates": [
            _rel("no link", 7, link=False), _rel("remake", 8, year_differs=True), _rel("small", 9, size=2),
            _rel("unknown size", 3, size=None)]},
    ]}
    # Day 27b: in each copy's server-given place (``play_rank``, releases.group: tests/test_d27b_partner.py has the
    # rule), as the web's playCandidates. Never one nobody shares, without a link, naming another year, or twice by name.
    assert [r["title"] for r in play_order(found)] == ["recommended", "small", "big", "unknown size", "4k", "converted"]
    assert play_order({}) == [] and play_order({"choices": []}) == []


def test_a_release_lookup_asked_with_order_carries_the_play_order(net) -> None:  # noqa: F811
    plain = net.client.get(URL, params={"wait": 5, "play": "true"}).json()
    assert "play_order" not in plain and "play_now" not in plain, "the web's answers are unchanged"
    data = net.client.get(URL, params={"wait": 5, "play": "true", "order": "true"}).json()
    recommended = next(c["release"] for c in data["choices"] if c.get("recommended"))
    assert data["play_order"][0] == recommended
    assert data["play_order"] == play_order(data)[:3], "no more than the 3 copies a press may start"
    # Before this change the answer had no order: the TV would have needed its own copy of playCandidates.
    assert data["play_now"] is (recommended["availability"]["level"] in {"fast", "good"}
                                and (recommended.get("compat") or {}).get("level") != "external"
                                and ((recommended.get("quality") or {}).get("resolution") or 0) <= 1080)


# ``opening``'s rule is the server's own since day 28 (partial.opening_share): tests/test_d28_wait_share.py.
