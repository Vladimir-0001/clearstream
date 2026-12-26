"""Day 16, owner P0 (docs/EPISODES.md "Day 16: the next episode in Continue watching").

``GET /api/playback`` dropped a show whose episode watched last was finished (day 10, U10-4), and asked for finished
episodes only when an unfinished one was listed, so nothing said where the viewer was. Now the show's next episode is
listed: a file this account plays (ready, or downloading and theirs to play) as a 0:00 card with ``up_next``; one that
isn't on the NAS (missing, not aired yet, another account's download) in ``GET /api/playback/next-up``. Hide hides it.
"""

from __future__ import annotations

import asyncio
import threading
import time
import types
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import grab
from app.routers import playback
from tests.test_d7_screens import SAFARI, _screen
from tests.test_d14_server import _file, _status, named_afresh  # noqa: F401 - shared fixture
from tests.test_d16b_server import ADMIN_PACK, MEMBER_PACK, _episode, _own, two_packs  # noqa: F401 - fixture
from tests.test_episodes_library import (  # noqa: F401 - fixture
    CH_DIR,
    CH_FILES,
    KESTRELYN,
    _kestrelyn_meta,
    _local,
    _media,
    net,
)

pytestmark = pytest.mark.usefixtures("fresh_playback")


@pytest.fixture(autouse=True)
def _next_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """Day 37 (flake team; CI 5384): the next-episode lookups get NEXT_WAIT_SECONDS (2.5 s), then the list answers
    without them. A loaded CI worker outlasted it once on the read after E04 was scanned (``[] == [(9, 0, 'ready')]``;
    a 3 s lookup on that read gives exactly that). These tests check what the lookups find, not how fast: the bound has
    its own test (``test_next_episodes_past_the_wait_are_left_out_then_listed``)."""
    monkeypatch.setattr(playback, "NEXT_WAIT_SECONDS", 30.0)
EPISODE = 1500.0  # 25-minute episodes: the two-minute rule alone would list any of them
SHOW = "Binge Show"


def _show(client: TestClient, media_root: Any) -> dict[str, int]:
    """A show the catalog doesn't know, S1 E2 and S2 E2-E4 on the NAS, keyed "S02E03"."""
    for season, episode in ((1, 2), (2, 2), (2, 3), (2, 4)):
        _file(media_root, f"{SHOW}/Season {season:02d}/{SHOW} S{season:02d}E{episode:02d}.mkv")
    client.app.state.cs.indexer.scan()
    items = client.get("/api/media", params={"q": SHOW, "page_size": 50}).json()["items"]
    return {i["rel_path"].rsplit(" ", 1)[-1].removesuffix(".mkv"): i["id"] for i in items}


def _watch(client: TestClient, media_id: int, position: float, minutes_ago: float, duration: float = EPISODE) -> float:
    at = time.time() - minutes_ago * 60
    r = client.put(f"/api/playback/{media_id}", json={"position": position, "duration": duration, "observed_at": at})
    assert r.status_code == 204, r.text
    return at


def _cards(client: TestClient) -> list[dict[str, Any]]:
    r = client.get("/api/playback")
    assert r.status_code == 200, r.text
    return r.json()


def _next_up(client: TestClient) -> list[dict[str, Any]]:
    r = client.get("/api/playback/next-up")
    assert r.status_code == 200, r.text
    return r.json()


# ----- the owner's scenario: S2 E3 watched to the end, the player closed, the tab left


def test_the_owner_s_s2_e3_finished_lists_s2_e4_at_0_00(authed: TestClient, media_root, named_afresh) -> None:  # noqa: F811
    ids = _show(authed, media_root)
    _watch(authed, ids["S02E02"], EPISODE, 60)
    # The player's last save as it closed at the end of S2 E3 (the credits' last second), then the tab was left.
    finished = _watch(authed, ids["S02E03"], EPISODE - 0.5, 5)
    cards = _cards(authed)
    print("owner P0: Continue watching after S2 E3 ended:",
          [(c["media"]["rel_path"].rsplit("/", 1)[-1], c["position"], (c.get("up_next") or {}).get("words")) for c in cards])
    assert [c["media"]["id"] for c in cards] == [ids["S02E04"]], "before day 16: [] (the show vanished)"
    card = cards[0]
    assert card["position"] == 0 and card["display"]["subtitle"] == "S2 E4"
    assert card["up_next"]["words"] == "Next: S2 E4" and card["up_next"]["state"] == "ready"
    assert (card["up_next"]["season"], card["up_next"]["episode"], card["up_next"]["status_words"]) == (2, 4, "")
    assert card["played_at"] == pytest.approx(finished), "ordered by the finish"
    # An installed app that ignores up_next gets a playable 0:00 card whose "min left" and bar make sense: the runtime
    # comes from the episode just finished when the file was never played or probed (never 0, never a division by 0).
    assert card["duration"] == EPISODE
    assert authed.get(f"/api/playback/{ids['S02E04']}").json()["position"] == 0, "the player starts at 0:00"
    assert _next_up(authed) == [], "it is on the NAS: the playable card, not a next-up entry"


def test_one_card_per_show_and_a_newer_point_of_the_show_wins(authed: TestClient, media_root, named_afresh) -> None:  # noqa: F811
    ids = _show(authed, media_root)
    _watch(authed, ids["S01E02"], 600, 90)  # an old half-watched episode, left behind (day 10)
    _watch(authed, ids["S02E03"], EPISODE, 30)
    assert [(c["media"]["id"], c["position"]) for c in _cards(authed)] == [(ids["S02E04"], 0)]
    # The hand-off: S2 E4 played to 5:00 on the phone, then the laptop opens Continue watching. One card, at 5:00.
    _watch(authed, ids["S02E04"], 300, 1)
    cards = _cards(authed)
    assert [(c["media"]["id"], c["position"], c.get("up_next")) for c in cards] == [(ids["S02E04"], 300, None)]
    # S2 E4 watched to the end, the season's last on the NAS: the show has nothing next, so no card (as day 10).
    _watch(authed, ids["S02E04"], EPISODE, 0.5)
    assert _cards(authed) == [] and _next_up(authed) == []


def test_an_older_point_of_the_next_episode_is_kept(authed: TestClient, media_root, named_afresh) -> None:  # noqa: F811
    """S2 E4 left at 10:00, then S2 E3 watched again to the end: the next card resumes S2 E4 at 10:00, not 0:00."""
    ids = _show(authed, media_root)
    _watch(authed, ids["S02E04"], 600, 60)
    _watch(authed, ids["S02E03"], EPISODE, 10)
    cards = _cards(authed)
    assert [(c["media"]["id"], c["position"]) for c in cards] == [(ids["S02E04"], 600)]
    assert cards[0]["up_next"]["words"] == "Next: S2 E4"


# ----- hiding


def test_hiding_the_next_episode_keeps_it_away_until_it_is_watched(authed: TestClient, media_root,
                                                                   named_afresh) -> None:  # noqa: F811
    ids = _show(authed, media_root)
    _watch(authed, ids["S02E03"], EPISODE, 10)
    assert [c["media"]["id"] for c in _cards(authed)] == [ids["S02E04"]]
    # Any app's Hide sends DELETE for the card's file (the installed ones too): a hidden 0:00 point is stored.
    assert authed.delete(f"/api/playback/{ids['S02E04']}").status_code == 204
    assert _cards(authed) == [] and _next_up(authed) == []
    assert authed.get(f"/api/playback/{ids['S02E04']}").json()["position"] == 0
    assert authed.post(f"/api/playback/{ids['S02E04']}/restore").status_code == 204  # Undo
    assert [c["media"]["id"] for c in _cards(authed)] == [ids["S02E04"]]
    assert authed.delete(f"/api/playback/{ids['S02E04']}").status_code == 204
    # The hidden point is stamped 0: a save from before the hide (an app's queued point) still lands, and watching
    # past 30 s brings the episode back as its own card (save's day-1 rule).
    _watch(authed, ids["S02E04"], 200, 2)
    assert [(c["media"]["id"], c["position"], c.get("up_next")) for c in _cards(authed)] == [(ids["S02E04"], 200, None)]


# ----- a catalog show: missing, ready, upcoming, the last episode


def _kestrelyn(net: Any) -> tuple[TestClient, dict[str, int]]:  # noqa: F811
    client = net.client
    _local(client, KESTRELYN)  # the catalog knows the show: E04 and E05 aired, not on the NAS
    return client, _media(client)


def test_a_missing_next_episode_is_a_next_up_entry_then_a_card_once_it_is_here(net, media_root,  # noqa: F811
                                                                              named_afresh) -> None:  # noqa: F811
    client, ids = _kestrelyn(net)
    finished = _watch(client, ids[CH_FILES[2]], EPISODE, 5)
    assert _cards(client) == [], "no file to play: no card an older app would open"
    entries = _next_up(client)
    print("owner P0: next-up after E03 of Kestrelyn:", [(e["words"], e["status_words"]) for e in entries])
    assert len(entries) == 1
    entry = entries[0]
    assert (entry["title"]["id"], entry["show"], entry["season"], entry["episode"], entry["state"]) == (
        KESTRELYN, "Kestrelyn", 1, 4, "missing")
    assert entry["words"] == "Next: S1 E4 · The Common Good"
    assert entry["status_words"] == "Not in your library yet"
    assert entry["after_media_id"] == ids[CH_FILES[2]] and entry["played_at"] == pytest.approx(finished)
    # The same answer /display gives the player and the title page (its Play then offers Get & play S1 E4).
    assert _status(client, ids[CH_FILES[2]])["state"] == "missing"
    # E04 arrives: the entry becomes a playable 0:00 card.
    _file(media_root, f"{CH_DIR}/Kestrelyn.S01.E04.The.Common.Good.1080p.BluRay.x264-QFX.mkv")
    client.app.state.cs.indexer.scan()
    e04 = _media(client)["Kestrelyn.S01.E04.The.Common.Good.1080p.BluRay.x264-QFX.mkv"]
    cards = _cards(client)
    assert [(c["media"]["id"], c["position"], c["up_next"]["state"]) for c in cards] == [(e04, 0, "ready")]
    assert cards[0]["up_next"]["words"] == "Next: S1 E4 · The Common Good"
    assert _next_up(client) == []


@pytest.mark.parametrize(("verdict", "had_one", "said"), [
    ("vpn", False, "Downloads are off until a VPN is set up."), ("vpn", True, None), ("ok", False, None),
    ("down", False, None)])
def test_a_missing_next_episode_says_when_nothing_can_fetch_it(net, named_afresh, verdict: str, had_one: bool,  # noqa: F811
                                                               said: str | None) -> None:
    """docs/NEWCOMER-TEST.md, finding 3: the players and Home's next-up card offer no Get & play where no VPN was ever
    set up. A VPN that is out for now, or one being recreated, changes nothing, and neither does an episode that is here."""
    client, ids = _kestrelyn(net)
    state = client.app.state.cs
    if had_one:
        state.db.set_setting(grab.SEEN, "1")
    state._grab_downloads = (time.monotonic(), verdict)
    missing = _status(client, ids[CH_FILES[2]])
    assert missing is not None and missing["state"] == "missing"
    assert missing.get("no_vpn") == said and ("no_vpn" in missing) is (said is not None)
    assert "no_vpn" not in (_status(client, ids[CH_FILES[0]]) or {}), "E02 is on the NAS"
    _watch(client, ids[CH_FILES[2]], EPISODE, 5)
    assert [(e["state"], e.get("no_vpn")) for e in _next_up(client)] == [("missing", said)]


def test_next_episodes_past_the_wait_are_left_out_then_listed(net, media_root, named_afresh,  # noqa: F811
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """Day 37: the bound the tests here no longer bet on. A next-episode lookup that hasn't answered within
    NEXT_WAIT_SECONDS leaves its card out (the list never waits longer for it); the next read lists it."""
    client, ids = _kestrelyn(net)
    _watch(client, ids[CH_FILES[2]], EPISODE, 5)
    _file(media_root, f"{CH_DIR}/Kestrelyn.S01.E04.The.Common.Good.1080p.BluRay.x264-QFX.mkv")
    client.app.state.cs.indexer.scan()
    e04 = _media(client)["Kestrelyn.S01.E04.The.Common.Good.1080p.BluRay.x264-QFX.mkv"]
    release = threading.Event()
    real = playback._catalog_title

    async def held(*args: Any, **kwargs: Any) -> Any:
        await asyncio.to_thread(release.wait, 60)
        return await real(*args, **kwargs)

    monkeypatch.setattr(playback, "NEXT_WAIT_SECONDS", 1.0)
    monkeypatch.setattr(playback, "_catalog_title", held)
    try:
        assert _cards(client) == [], "a lookup past the wait: the list answers without its card"
    finally:
        release.set()
    monkeypatch.setattr(playback, "_catalog_title", real)
    assert [(c["media"]["id"], c["up_next"]["state"]) for c in _cards(client)] == [(e04, "ready")]


def test_hiding_a_missing_next_episode_hides_the_finished_one(net, named_afresh) -> None:  # noqa: F811
    client, ids = _kestrelyn(net)
    _watch(client, ids[CH_FILES[2]], EPISODE, 5)
    entry = _next_up(client)[0]
    assert client.delete(f"/api/playback/{entry['after_media_id']}").status_code == 204
    assert _next_up(client) == [] and _cards(client) == []
    assert client.post(f"/api/playback/{entry['after_media_id']}/restore").status_code == 204
    assert [e["episode"] for e in _next_up(client)] == [4]


def test_the_show_s_last_episode_has_nothing_next(net, media_root, named_afresh) -> None:  # noqa: F811
    client, _ids = _kestrelyn(net)
    for n, name in ((4, "The.Common.Good"), (5, "Last.Watch")):
        _file(media_root, f"{CH_DIR}/Kestrelyn.S01.E0{n}.{name}.1080p.BluRay.x264-QFX.mkv")
    client.app.state.cs.indexer.scan()
    ids = _media(client)
    _watch(client, ids["Kestrelyn.S01.E05.Last.Watch.1080p.BluRay.x264-QFX.mkv"], EPISODE, 5)
    assert _cards(client) == [] and _next_up(client) == []


def test_an_episode_not_aired_yet_says_when_it_airs(net, upstream, named_afresh) -> None:  # noqa: F811
    meta = _kestrelyn_meta()
    for video in meta["meta"]["videos"] if "meta" in meta else meta["videos"]:
        if video["season"] == 1 and video["episode"] >= 4:
            video["released"] = "2099-03-04T00:00:00.000Z"
    upstream.routes[f"v3-cinemeta.strem.io/meta/series/{KESTRELYN}.json"] = lambda r: httpx.Response(200, json=meta)
    # The library resolver's shared row (the net fixture's) says the same (PT-88b).
    net.client.app.state.cs.entertainment._write_cache(f"/meta/series/{KESTRELYN}.json", meta)
    client, ids = _kestrelyn(net)
    _watch(client, ids[CH_FILES[2]], EPISODE, 5)
    entries = _next_up(client)
    assert [(e["episode"], e["state"], e["status_words"], e["released"][:10]) for e in entries] == [
        (4, "upcoming", "Airs Mar 4, 2099", "2099-03-04")]
    assert _cards(client) == []


# ----- a member: another account's download, their own copy, and PT-13


def test_a_member_sees_another_account_s_download_as_next_up_and_their_own_as_a_card(two_packs) -> None:  # noqa: F811
    client, state, ids, third, member_hash = two_packs
    member = _screen(client, SAFARI)
    try:
        _watch(member, third["loose"], EPISODE, 5)
        assert _cards(member) == [], "both copies of E04 are other accounts' (PT-13): nothing to play"
        entries = _next_up(member)
        assert [(e["episode"], e["state"], e["status_words"]) for e in entries] == [
            (4, "downloading", "Still downloading: 40% so far")]
    finally:
        member.__exit__(None, None, None)
    _own(state, member_hash, MEMBER_PACK)  # the member's own copy now
    member = _screen(client, SAFARI)
    try:
        cards = _cards(member)
        assert [(c["media"]["id"], c["position"], c["up_next"]["state"]) for c in cards] == [
            (ids[_episode(MEMBER_PACK, 4)], 0, "downloading")]
        assert cards[0]["up_next"]["status_words"] == "Still downloading: 40% so far"
        assert _next_up(member) == []
    finally:
        member.__exit__(None, None, None)


def test_hiding_a_file_the_member_may_not_reach_stores_nothing(two_packs) -> None:  # noqa: F811
    """PT-13: a resume point opens a file still downloading to its account, so Hide's 0:00 point is stored only for a
    file the account may reach; for another account's download the answer is the same 204 and nothing changes."""
    client, state, ids, _third, _member_hash = two_packs
    theirs = ids[_episode(ADMIN_PACK, 4)]
    member = _screen(client, SAFARI)
    try:
        assert member.delete(f"/api/playback/{theirs}").status_code == 204
        assert member.get(f"/api/media/{theirs}/display").status_code == 404, "still hidden from the member"
        assert member.delete("/api/playback/999999").status_code == 204, "an unknown id: the same answer"
    finally:
        member.__exit__(None, None, None)
    with state.db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM user_playback WHERE username='rowan'").fetchone()[0] == 0


# ----- one read for both answers


def test_two_reads_at_once_share_one_answer_and_a_save_starts_afresh(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def continue_watching(state: Any, username: str) -> tuple[list[Any], list[Any]]:  # the real signature
        calls.append(username)
        await asyncio.sleep(0.05)
        return [], []

    monkeypatch.setattr(playback, "_continue_watching", continue_watching)
    state = types.SimpleNamespace()

    async def run() -> None:
        await asyncio.gather(playback._watching(state, "a"), playback._watching(state, "a"))
        assert calls == ["a"], "the web's two reads at once: one look-up"
        first = asyncio.ensure_future(playback._watching(state, "a"))
        await asyncio.sleep(0)
        playback._forget(state, "a")  # a save while it runs: the next read doesn't take the older answer
        await asyncio.gather(first, playback._watching(state, "a"))
        assert calls == ["a", "a", "a"]
        await playback._watching(state, "a")
        assert len(calls) == 4, "a finished read is never reused"

    asyncio.run(run())
