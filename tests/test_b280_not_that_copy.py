"""Bugfinder #280: "Get another copy" could hand back the very release that just failed to play (TV and web).

The release lookup takes ``skip``, the library paths of the copies that couldn't play, and leaves out every release
named like one of them (``entertainment.without_copies``, the caretaker's own "not the same release" rule), so the
web's fresh copy (``freshCopy``) and the TV's Get another copy, which both pick from that answer, never take it again."""

from __future__ import annotations

from app.routers.entertainment import play_order, without_copies
from tests.test_local_index import URL, net  # noqa: F401 - the local-index fixture


def _rel(title: str, rank: int) -> dict:
    return {"title": title, "magnet_url": "magnet:?xt=urn:btih:x", "availability": {"level": "good"}, "play_rank": rank}


FOUND = {"choices": [
    {"recommended": True, "release": _rel("Film.2010.1080p.WEB-GRP", 0), "alternates": [_rel("Film.2010.720p-OTHER", 1)]},
    {"recommended": False, "release": _rel("Film 2010 2160p UHD-X", 2), "alternates": []},
], "packs": [{"release": _rel("Show.S01.1080p-PACK", 3), "alternates": []}]}


def test_the_failed_copy_is_left_out_by_its_file_or_folder_name() -> None:
    # Before #280 the lookup had no such rule: Get another copy took play_order's first, the same broken release.
    assert play_order(FOUND)[0]["title"] == "Film.2010.1080p.WEB-GRP"
    for path in ("Film.2010.1080p.WEB-GRP.mkv", "Film.2010.1080p.WEB-GRP/film.mkv", "Downloads/Film 2010 1080p WEB GRP.mp4"):
        left = without_copies(FOUND, [path])
        assert [r["title"] for r in play_order(left)] == ["Film.2010.720p-OTHER", "Film 2010 2160p UHD-X"], path
        assert left["skipped"] == 1 and left["choices"][0]["recommended"], "the choice offers its next copy"
    assert "skipped" not in FOUND and FOUND["choices"][0]["release"]["title"] == "Film.2010.1080p.WEB-GRP", "never changed"
    # A pack's episode is left out by the pack's folder; a choice with no copy left goes.
    assert without_copies(FOUND, ["Show.S01.1080p-PACK/Show.S01E02.mkv"])["packs"] == []
    gone = without_copies(FOUND, ["Film 2010 2160p UHD-X.mkv"])
    assert [c["release"]["title"] for c in gone["choices"]] == ["Film.2010.1080p.WEB-GRP"]
    # Nothing named like it, or nothing asked: the same answer.
    assert without_copies(FOUND, ["Another.Film.2011.mkv"]) is FOUND and without_copies(FOUND, None) is FOUND
    assert without_copies(FOUND, ["x" * 2000]) is FOUND, "an overlong name is ignored"


def test_a_lookup_asked_with_skip_never_offers_that_copy(net) -> None:  # noqa: F811
    data = net.client.get(URL, params={"wait": 5, "play": "true", "order": "true"}).json()
    first = data["play_order"][0]["title"]
    skip = f"Downloads/{first}/{first}.mkv"
    again = net.client.get(URL, params={"wait": 5, "play": "true", "order": "true", "skip": skip}).json()
    offered = [r["title"] for c in again["choices"] for r in (c["release"], *c.get("alternates", []))]
    assert first not in offered and first not in [r["title"] for r in again["play_order"]]
    assert again["skipped"] >= 1
    # The plain lookup (the title sheet's) still lists it: only the press that replaces it leaves it out.
    assert net.client.get(URL, params={"wait": 5, "play": "true", "order": "true"}).json()["play_order"][0]["title"] == first
