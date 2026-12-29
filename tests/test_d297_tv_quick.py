"""#297 on the TV (docs/GET-AND-PLAY.md "December 28: the TV offers the quicker copy").

The web's slow Play wait offers the Recommended choice's ``quick_other`` (a lower copy that should start sooner) in one
press. The TV app keeps no copy of that rule: an ordered release lookup names the same copy as ``play_quick``, picked
from its own ``play_order`` so the TV can add it like any other copy."""

from __future__ import annotations

from app.routers.entertainment import play_order, play_quick


def _rel(title: str, rank: int, *, res: int = 2160) -> dict:
    return {"title": title, "provider": "p", "torrent_url": None, "magnet_url": "magnet:?xt=urn:btih:x",
            "availability": {"level": "good"}, "quality": {"resolution": res}, "size_bytes": 1,
            "compat": {"level": "direct"}, "confidence": {"year_differs": False}, "play_rank": rank}


def _found(quick: str | None, *, recommended: bool = True) -> dict:
    return {"choices": [
        {"recommended": recommended, "release": _rel("big", 0), "alternates": [_rel("big too", 1)],
         **({"quick_other": quick} if quick else {})},
        {"recommended": False, "release": _rel("small", 2, res=1080), "alternates": []},
    ]}


def test_play_quick_is_the_recommended_choices_quick_copy_from_the_play_order() -> None:
    found = _found("small")
    quick = play_quick(found)
    assert quick is not None and quick["title"] == "small"
    assert quick in play_order(found), "the same copy the TV may add: in its play order"


def test_no_quick_copy_without_one_named_or_outside_the_play_order() -> None:
    assert play_quick(_found(None)) is None, "nothing named: no offer"
    assert play_quick(_found("small", recommended=False)) is None, "only the Recommended choice's"
    assert play_quick(_found("not offered")) is None, "a name the play order lacks: no offer"
    assert play_quick({}) is None
