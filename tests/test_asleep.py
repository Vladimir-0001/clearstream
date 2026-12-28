"""#110, "Go back to where I fell asleep" (app/asleep.py; docs/EPISODES.md "#110: Go back to where I fell asleep").

Offered only when an autoplay chain ENDED with nobody: "Still watching?" came up and went unanswered. A chain that
just stopped (the TV turned off with its remote) is no sign of sleep, and a pause, a close or Back at the end means
they were awake. About 10 s before the last press, never below 0. Same account only, nothing collected beyond a time
and a place. The saves here are the TV's own (apps/tv-web/tests/goback110.test.js).
"""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from app import asleep
from tests.test_accounts import create, member

LONG = 1500.0  # 25-minute episodes: 300 s in is a Continue card


def _show(client: TestClient, media_root) -> dict[str, int]:
    for episode in (2, 3, 4):
        path = media_root / "Sleepy Show" / "Season 01" / f"Sleepy Show S01E{episode:02d}.mkv"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    film = media_root / "Sleepy Film (2020)" / "Sleepy Film (2020).mkv"
    film.parent.mkdir(parents=True, exist_ok=True)
    film.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    client.app.state.cs.indexer.scan()
    ids = {}
    for item in client.get("/api/media", params={"q": "Sleepy", "page_size": 50}).json()["items"]:
        ids[item["rel_path"].rsplit("/", 1)[-1].removesuffix(".mkv").replace("Sleepy Show ", "")] = item["id"]
    return ids


def _save(client: TestClient, media_id: int, position: float, seconds_ago: float, ago: int | None = None,
          chain: int = 0, asked: bool = False) -> None:
    body: dict = {"position": position, "duration": LONG, "observed_at": time.time() - seconds_ago}
    if ago is not None:
        body["awake"] = {"ago": ago, "chain": chain}
        if asked:
            body["awake"]["asked"] = True
    resp = client.put(f"/api/playback/{media_id}", json=body)
    assert resp.status_code == 204, resp.text


def _offer(client: TestClient) -> dict | None:
    asleep.settle()
    offers = [r["fell_asleep"] for r in client.get("/api/playback").json() if r.get("fell_asleep")]
    assert len(offers) <= 1
    return offers[0] if offers else None


def _fall_asleep(client: TestClient, ids: dict[str, int], start: float = 7200) -> None:
    """As the TV sends it: E2 with a press 30 s before its save at 600 s (place 570); E3 and E4 played on by
    themselves (the press's clock and the count go on); "Still watching?" at E4's credits, unanswered; then nothing."""
    _save(client, ids["S01E02"], 600, start, ago=30)
    _save(client, ids["S01E03"], 300, start - 1200, ago=1230, chain=1)
    _save(client, ids["S01E04"], 300, start - 2700, ago=2730, chain=2)
    _save(client, ids["S01E04"], 1200, start - 3600, ago=3630, chain=2, asked=True)


def test_a_chain_that_ended_with_nobody_offers_the_last_press(authed: TestClient, media_root) -> None:
    ids = _show(authed, media_root)
    _fall_asleep(authed, ids)
    spot = _offer(authed)
    assert spot is not None
    assert (spot["media_id"], spot["position"], spot["season"], spot["episode"]) == (ids["S01E02"], 560.0, 1, 2)
    assert abs(spot["ago"] - 7230) < 30  # the press, for the app's own clock ("9:14 PM")
    card = next(r for r in authed.get("/api/playback").json() if r.get("fell_asleep"))
    assert card["media"]["id"] == ids["S01E04"]  # on the show's card, the episode played last


def test_an_autoplay_watched_awake_then_the_tv_off_offers_nothing(authed: TestClient, media_root) -> None:
    """E2 started by hand and never pressed in, E3 played on by itself and was watched awake, then the remote turned
    the TV off mid-E3 (no press reaches the player): no "Still watching?", so no offer, now or at the next press."""
    ids = _show(authed, media_root)
    _save(authed, ids["S01E02"], 600, 7200, ago=600)
    _save(authed, ids["S01E03"], 300, 6000, ago=1800, chain=1)
    _save(authed, ids["S01E03"], 900, 5400, ago=2400, chain=1)
    assert _offer(authed) is None
    _save(authed, ids["S01E03"], 900, 600, ago=0)  # the next evening's first press
    assert _offer(authed) is None


def test_asked_but_answered_offers_nothing(authed: TestClient, media_root) -> None:
    """"Still watching?" answered at once (a press right after it): awake."""
    ids = _show(authed, media_root)
    _save(authed, ids["S01E02"], 600, 7200, ago=600)
    _save(authed, ids["S01E03"], 1200, 5700, ago=2100, chain=1, asked=True)
    _save(authed, ids["S01E03"], 1200, 5690, ago=0)
    assert _offer(authed) is None


def test_a_press_at_the_end_means_they_were_awake(authed: TestClient, media_root) -> None:
    """Both endings: Back (or close) right after the chain's last save, and a pause there at the same place."""
    ids = _show(authed, media_root)
    _fall_asleep(authed, ids)
    _save(authed, ids["S01E04"], 1210, 3590, ago=0)  # Back at the end, seconds after the last save
    assert _offer(authed) is None

    assert authed.delete("/api/playback/fell-asleep").status_code == 204
    _fall_asleep(authed, ids, start=6000)
    _save(authed, ids["S01E04"], 1200, 2395, ago=0)  # a pause at the same place
    assert _offer(authed) is None


def test_a_chain_still_playing_offers_nothing(authed: TestClient, media_root) -> None:
    ids = _show(authed, media_root)
    _save(authed, ids["S01E02"], 600, 1300, ago=30)
    _save(authed, ids["S01E03"], 300, 100, ago=1230, chain=1, asked=True)  # its last save is under QUIET old
    assert _offer(authed) is None


def test_watching_without_autoplay_offers_nothing(authed: TestClient, media_root) -> None:
    """Two or three episodes wide awake, each started by a press: no chain, no spot."""
    ids = _show(authed, media_root)
    _save(authed, ids["S01E02"], 600, 7200, ago=500)
    _save(authed, ids["S01E03"], 300, 6000, ago=300)
    assert _offer(authed) is None


def test_waking_up_keeps_the_offer_until_real_watching(authed: TestClient, media_root) -> None:
    ids = _show(authed, media_root)
    _fall_asleep(authed, ids, start=4 * 3600)
    _save(authed, ids["S01E03"], 300, 1800, ago=0)  # the morning's first press, at the end card
    assert _offer(authed)["media_id"] == ids["S01E02"]
    _save(authed, ids["S01E04"], 200, 1500, ago=200)  # watching on, pressed in
    assert _offer(authed) is not None
    _save(authed, ids["S01E04"], 500, 1200, ago=500)  # REAL_WATCH of pressed-in viewing (saves minutes apart): passed by
    assert _offer(authed) is None


def test_go_back_never_starts_below_zero_and_used_ends_it(authed: TestClient, media_root) -> None:
    ids = _show(authed, media_root)
    _save(authed, ids["S01E02"], 4, 7200, ago=0)
    _save(authed, ids["S01E03"], 300, 6000, ago=1204, chain=1, asked=True)
    assert _offer(authed)["position"] == 0
    assert authed.delete("/api/playback/fell-asleep").status_code == 204
    assert _offer(authed) is None


def test_a_film_is_never_offered(authed: TestClient, media_root) -> None:
    ids = _show(authed, media_root)
    _save(authed, ids["Sleepy Film (2020)"], 600, 7200, ago=30)
    _save(authed, ids["Sleepy Film (2020)"], 900, 6000, ago=330, chain=1, asked=True)
    assert _offer(authed) is None


def test_hiding_the_card_takes_the_offer(authed: TestClient, media_root) -> None:
    ids = _show(authed, media_root)
    _fall_asleep(authed, ids)
    assert _offer(authed) is not None
    assert authed.delete(f"/api/playback/{ids['S01E04']}").status_code == 204
    assert authed.post(f"/api/playback/{ids['S01E04']}/restore").status_code == 204
    assert _offer(authed) is None


def test_one_account_never_sees_anothers(authed: TestClient, media_root) -> None:
    ids = _show(authed, media_root)
    create(authed, "sleeper")
    other = member(authed, "sleeper")
    _fall_asleep(other, ids)
    assert _offer(other) is not None
    assert _offer(authed) is None
    _save(authed, ids["S01E03"], 310, 5990, ago=0)  # this account's press is not the other's
    assert _offer(other) is not None
    assert authed.delete("/api/playback/fell-asleep").status_code == 204
    assert _offer(other) is not None

    assert authed.delete("/api/admin/accounts/sleeper").status_code == 204
    with authed.app.state.cs.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_awake WHERE username='sleeper'").fetchone()[0] == 0


def test_the_field_is_bounded_and_optional(authed: TestClient, media_root) -> None:
    ids = _show(authed, media_root)
    path = f"/api/playback/{ids['S01E02']}"
    for awake in ({"ago": -1, "chain": 0}, {"ago": 0, "chain": asleep.MAX_CHAIN + 1}, {"ago": "x", "chain": 0},
                  {"ago": 0, "chain": 1, "asked": "yes"}):
        assert authed.put(path, json={"position": 600, "duration": LONG, "awake": awake}).status_code == 422
    assert authed.put(path, json={"position": 600, "duration": LONG}).status_code == 204
    asleep.settle()
    with authed.app.state.cs.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_awake").fetchone()[0] == 0
