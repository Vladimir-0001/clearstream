"""Day 17, U17-5 (docs/EPISODES.md "Day 17: finished at the credits").

The user team closed S2 E3 in the player's Up next card at 170.7 of 180.1 s (94.8 %) and Home said "Resume S2 E3 ·
1 min left" instead of "Next: S2 E4": the server counted a finish only past FINISHED_AT (95 %), while the Up next card
appears at the episode's closing credits (or in its last 20 s when none are known). Production had credits on 60
episodes, one of them starting before the 95 % line. A save at or past where the card appears is now stored just past
the 95 % line (``playback._finish_point``), so Continue watching, ``GET /api/playback/ID``, the Library and every app's
own 95 % rule agree that the episode was watched to the end.
"""

from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import credits
from app.routers import playback
from app.routers.media import _resolve
from tests.test_d14_server import _file, named_afresh  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")
SHOW = "Credits Show"


@pytest.fixture(autouse=True)
def own_credits(monkeypatch: pytest.MonkeyPatch) -> None:
    """credits.cached remembers answers per path in memory: each test starts with none."""
    monkeypatch.setattr(credits, "_memory", {})


def _show(client: TestClient, media_root: Any) -> dict[str, int]:
    for season, episode in ((2, 2), (2, 3), (2, 4)):
        _file(media_root, f"{SHOW}/Season {season:02d}/{SHOW} S{season:02d}E{episode:02d}.mkv")
    _file(media_root, "Credits Film (2014).mkv")
    client.app.state.cs.indexer.scan()
    items = client.get("/api/media", params={"page_size": 50}).json()["items"]
    return {i["rel_path"].rsplit(" ", 1)[-1].removesuffix(".mkv"): i["id"] for i in items}


def _credits(client: TestClient, media_id: int, start: float | None, final: bool = True) -> None:
    """The credits detector's answer for this file, as the warm-up or the player's /credits ask stores it."""
    state = client.app.state.cs
    path, row = _resolve(state, media_id)
    credits._store(state.db, path, (int(row["size"]), float(row["mtime"])), start, final)


def _watch(client: TestClient, media_id: int, position: float, duration: float, minutes_ago: float = 1) -> None:
    r = client.put(f"/api/playback/{media_id}",
                   json={"position": position, "duration": duration, "observed_at": time.time() - minutes_ago * 60})
    assert r.status_code == 204, r.text


def _cards(client: TestClient) -> list[tuple[int, str | None]]:
    r = client.get("/api/playback")
    assert r.status_code == 200, r.text
    return [(c["media"]["id"], (c.get("up_next") or {}).get("words")) for c in r.json()]


def _point(client: TestClient, media_id: int) -> float:
    return client.get(f"/api/playback/{media_id}").json()["position"]


def test_the_owner_s_flow_s2_e3_closed_in_the_up_next_card_lists_s2_e4(authed: TestClient, media_root,
                                                                      named_afresh) -> None:  # noqa: F811
    ids = _show(authed, media_root)
    _watch(authed, ids["S02E02"], 179.5, 180.1, 60)
    _credits(authed, ids["S02E03"], 160.0)  # the card appears at 160.0 s
    _watch(authed, ids["S02E03"], 170.7, 180.1)  # the player's last save as it closed in the card
    cards = _cards(authed)
    print("U17-5: Continue watching after S2 E3 closed in the Up next card at 170.7/180.1 s:", cards)
    assert cards == [(ids["S02E04"], "Next: S2 E4")], "before day 17: [(S2 E3, None)], 'Resume S2 E3 · 1 min left'"
    assert _point(authed, ids["S02E03"]) >= 180.1 * playback.FINISHED_AT, "every app's 95 % rule agrees"
    assert _point(authed, ids["S02E03"]) <= 180.1 * playback.FINISHED_AT + 0.02, "moved no further than the line"
    # The hand-off: S2 E4 played to 1:00 on the phone, then the laptop opens Continue watching: one card, at 1:00.
    _watch(authed, ids["S02E04"], 60, 180.1, 0.5)
    assert _cards(authed) == [(ids["S02E04"], None)] and _point(authed, ids["S02E04"]) == 60


def test_no_credits_known_the_card_s_last_20_s_count(authed: TestClient, media_root, named_afresh) -> None:  # noqa: F811
    """The user team's sandbox file: no black credits found (or none looked for yet), so the card covered the last
    UP_NEXT_SECONDS (from 160.1 s); 170.7 s is inside them."""
    ids = _show(authed, media_root)
    _credits(authed, ids["S02E03"], None)
    _watch(authed, ids["S02E03"], 170.7, 180.1)
    assert _cards(authed) == [(ids["S02E04"], "Next: S2 E4")]
    # Never looked at (no cache entry at all): the same fixed card.
    _watch(authed, ids["S02E04"], 165.0, 180.1, 0.5)
    assert _point(authed, ids["S02E04"]) >= 180.1 * playback.FINISHED_AT


def test_turning_off_during_a_scene_after_the_credits_still_counts_as_watched(authed: TestClient, media_root,
                                                                            named_afresh) -> None:  # noqa: F811
    """Day 51 (owner's P0, docs/CREDITS.md "Post-credits scenes"): a scene follows the credits, so the player shows
    no card there, but the credits still mark the episode watched: closing in that scene moves the show on."""
    ids = _show(authed, media_root)
    _credits(authed, ids["S02E03"], 1300.0, final=False)  # credits at 1300 s, a scene from 1340 s to 1500 s
    _watch(authed, ids["S02E03"], 1420.0, 1500.0)  # turned off in the middle of the scene
    assert _cards(authed) == [(ids["S02E04"], "Next: S2 E4")]
    assert _point(authed, ids["S02E03"]) >= 1500.0 * playback.FINISHED_AT


def test_before_the_card_is_still_in_progress(authed: TestClient, media_root, named_afresh) -> None:  # noqa: F811
    ids = _show(authed, media_root)
    _credits(authed, ids["S02E03"], 1400.0)  # a 25-minute episode whose credits start at 93.3 %
    _watch(authed, ids["S02E03"], 1390.0, 1500.0)  # ten seconds before them
    assert _cards(authed) == [(ids["S02E03"], None)] and _point(authed, ids["S02E03"]) == 1390.0
    _watch(authed, ids["S02E03"], 1400.0, 1500.0, 0.5)  # at them: watched to the end
    assert _cards(authed) == [(ids["S02E04"], "Next: S2 E4")]


def test_the_95_percent_rule_stays_the_fallback(authed: TestClient, media_root, named_afresh) -> None:  # noqa: F811
    ids = _show(authed, media_root)
    # Credits implausibly early for the player too (upNextFrom: more than 10 min before the end): not used.
    _credits(authed, ids["S02E03"], 2000.0)
    _watch(authed, ids["S02E03"], 2100.0, 2700.0)
    assert _point(authed, ids["S02E03"]) == 2100.0
    # Credits too close to the end to count down (under 10 s): the fixed last 20 s instead.
    _credits(authed, ids["S02E02"], 1495.0)
    _watch(authed, ids["S02E02"], 1470.0, 1500.0, 2)
    assert _point(authed, ids["S02E02"]) == 1470.0, "98 % already: as sent"
    _watch(authed, ids["S02E02"], 1420.0, 1500.0, 1.5)
    assert _point(authed, ids["S02E02"]) == 1420.0, "no usable credits and 80 s left: still the 95 % rule"
    # Past 95 % a point is stored as sent, credits or not.
    _watch(authed, ids["S02E03"], 2690.0, 2700.0, 0.5)
    assert _point(authed, ids["S02E03"]) == 2690.0


def test_films_and_short_files_keep_their_point(authed: TestClient, media_root, named_afresh) -> None:  # noqa: F811
    ids = _show(authed, media_root)
    film = ids["(2014)"]
    _credits(authed, film, 160.0)
    _watch(authed, film, 170.7, 180.1)  # no Up next card for a film
    assert _point(authed, film) == 170.7
    _watch(authed, ids["S02E03"], 100.0, 110.0)  # under two minutes: the player shows no card (upNextFrom)
    assert _point(authed, ids["S02E03"]) == 100.0


def test_an_older_save_still_changes_nothing(authed: TestClient, media_root, named_afresh) -> None:  # noqa: F811
    """The stamp rule holds for a moved point: a late keepalive from before a rewind doesn't bring the finish back."""
    ids = _show(authed, media_root)
    _watch(authed, ids["S02E03"], 30.0, 180.1, 1)  # rewound to 0:30 a minute ago
    _watch(authed, ids["S02E03"], 170.7, 180.1, 3)  # the close in the card, sent late
    assert _point(authed, ids["S02E03"]) == 30.0
