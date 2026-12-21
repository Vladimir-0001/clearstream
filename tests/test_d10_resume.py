"""Day 10, show-resume team (docs/EPISODES.md "Day 10: resuming a show").

1. U10-4: after S2 E1 of a show was watched to 0:43 (3-minute episodes; S2 E2, S2 E3 and S1 E3 watched to the end
   before), Continue watching had no card for the show, and Play offered another episode. A 43 s point was a "peek"
   (under ``CONTINUE_AFTER``, 120 s) whatever the runtime. Now a file under 20 minutes counts from 10 % of it, and
   Continue watching lists one card per show: the episode played last, while it is unfinished.
2. U10-8: "Your other screen (Chrome on Linux) took this screen's place" when two other screens of the account are
   both Chrome on Linux. The card now says what the one that took over plays, else when it signed in.
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app import vod
from app.routers.playback import CONTINUE_AFTER, continuing_at
from tests.test_accounts import create
from tests.test_d7_screens import CHROME, SAFARI, _screen
from tests.test_transcode import mkv_client  # noqa: F401 - fixture

EPISODE = 180.0  # the sandbox's Mr Halfway season 2: 3-minute episodes


# ----- 1. U10-4: Continue watching and a short episode


def test_a_short_file_counts_from_a_tenth_of_its_runtime() -> None:
    assert continuing_at(43, EPISODE), "0:43 of 3:00 is watched, not a peek"
    assert not continuing_at(10, EPISODE), "10 s of 3:00 is still a peek"
    assert not continuing_at(171, EPISODE), "past 95 %: finished"
    # From 20 minutes up nothing changes: two minutes, as before.
    assert not continuing_at(CONTINUE_AFTER - 1, 1200) and continuing_at(CONTINUE_AFTER, 1200)
    assert not continuing_at(43, 1500) and not continuing_at(CONTINUE_AFTER - 1, 5400)


def _show(client: TestClient, media_root) -> dict[str, int]:
    ids = {}
    for season, episode in ((1, 2), (1, 3), (2, 1), (2, 2), (2, 3)):
        path = media_root / "Resume Show" / f"Season {season:02d}" / f"Resume Show S{season:02d}E{episode:02d}.mkv"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    film = media_root / "Resume Film (2020)" / "Resume Film (2020).mkv"
    film.parent.mkdir(parents=True, exist_ok=True)
    film.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    client.app.state.cs.indexer.scan()
    for item in client.get("/api/media", params={"q": "Resume", "page_size": 50}).json()["items"]:
        name = item["rel_path"].rsplit("/", 1)[-1]
        ids[name.removesuffix(".mkv").replace("Resume Show ", "")] = item["id"]
    return ids


def _watch(client: TestClient, media_id: int, position: float, minutes_ago: float, duration: float = EPISODE) -> None:
    resp = client.put(f"/api/playback/{media_id}", json={
        "position": position, "duration": duration, "observed_at": time.time() - minutes_ago * 60})
    assert resp.status_code == 204, resp.text


def _cards(client: TestClient) -> list[str]:
    return [r["media"]["rel_path"].rsplit("/", 1)[-1] for r in client.get("/api/playback").json()]


def test_continue_watching_has_the_shows_episode_watched_last(authed: TestClient, media_root) -> None:
    ids = _show(authed, media_root)
    _watch(authed, ids["S01E02"], 100, 60)  # an old half-watched episode, left behind
    _watch(authed, ids["S01E03"], EPISODE, 50)  # the user team's order: S1 E3, S2 E2, S2 E3 to the end
    _watch(authed, ids["S02E02"], 175, 40)
    _watch(authed, ids["S02E03"], 176, 30)
    _watch(authed, ids["Resume Film (2020)"], 600, 20, duration=5400)
    _watch(authed, ids["S02E01"], 43, 10)  # then S2 E1 to 0:43
    # Was ["Resume Film (2020).mkv", "Resume Show S01E02.mkv"]: no S2 E1 (a "peek"), and the episode left behind.
    assert _cards(authed) == ["Resume Show S02E01.mkv", "Resume Film (2020).mkv"]


def test_a_show_watched_to_the_end_of_its_latest_episode_has_no_card(authed: TestClient, media_root) -> None:
    ids = _show(authed, media_root)
    # 25-minute episodes, so the two-minute rule alone would list S2 E1.
    _watch(authed, ids["S02E01"], 600, 30, duration=1500)
    _watch(authed, ids["S02E02"], 1500, 20, duration=1500)  # watched on to the end of the next one: Play offers S2 E3
    _watch(authed, ids["Resume Film (2020)"], 600, 10, duration=5400)
    # Day 16 (docs/EPISODES.md "Day 16: the next episode in Continue watching"): the show's card is its next episode,
    # S2 E3 at 0:00, ordered by S2 E2's finish; S2 E1 stays out.
    assert _cards(authed) == ["Resume Film (2020).mkv", "Resume Show S02E03.mkv"], (
        "S2 E1 was listed although S2 E2 was watched after it")
    # Replaying S2 E1 makes it the episode played last again: its card comes back.
    _watch(authed, ids["S02E01"], 700, 5, duration=1500)
    assert _cards(authed) == ["Resume Show S02E01.mkv", "Resume Film (2020).mkv"]


def test_hiding_the_shows_card_takes_the_show_away(authed: TestClient, media_root) -> None:
    ids = _show(authed, media_root)
    _watch(authed, ids["S01E02"], 600, 30, duration=1500)
    _watch(authed, ids["S02E01"], 600, 10, duration=1500)
    assert _cards(authed) == ["Resume Show S02E01.mkv"], "one card per show (was both)"
    assert authed.delete(f"/api/playback/{ids['S02E01']}").status_code == 204
    # Day 41 (user team P1, docs/EPISODES.md "Day 41: Hide takes the whole show away"): was ["Resume Show
    # S01E02.mkv"], the show back one episode earlier ("like the show was following me around the house").
    assert _cards(authed) == []


# ----- 2. U10-8: two other screens named alike


@pytest.mark.usefixtures("fresh_playback")
def test_the_card_tells_two_screens_of_one_name_apart(mkv_client) -> None:  # noqa: F811
    authed, mid = mkv_client
    create(authed)
    phone, desk_b, desk_c = _screen(authed, SAFARI), _screen(authed, CHROME), _screen(authed, CHROME)
    url = f"/api/media/{mid}/hls?native_vod=true&force=true"
    try:
        p = phone.get(url).json()["session"]
        assert desk_c.get(url).status_code == 200
        vod._sessions[p].last_fragment -= vod.PLAYING_SECONDS + 1  # the phone paused
        b = desk_b.get(url).json()["session"]  # desk B takes the phone's place
        assert phone.get(url).status_code == 409
        taken = phone.get("/api/media/screens/taken").json()
        # Was "Your other screen (Chrome on Linux) took ...": desk B or desk C?
        assert taken["text"].startswith("Your other screen (Chrome on Linux, playing Show S1 · E1) took this "
                                        "screen's place just now: "), taken["text"]
        # Desk B has stopped since: what it played is gone, so when it signed in tells it apart.
        vod._sessions.pop(b)
        text = phone.get("/api/media/screens/taken").json()["text"]
        assert text.startswith("Your other screen (Chrome on Linux, signed in "), text
        assert "It has stopped since." in text
        assert authed.get("/api/media/screens/taken").json() == {"text": None}, "another account learns nothing"
    finally:
        vod._sessions.clear()
        vod._reaper = None

