"""Day 16, server team: PT-53 (docs/STREAMING.md "Day 16: a warm switch never stops another screen").

A TV (one sign-in) is mid-switch: it plays its old session K1 and fills the warm start's new one N1. Seconds later the
phone (another sign-in of the same account) makes its own warm switch. Day 14's "a warm switch never stops another
account's session" was checked per account only: inside the account ``choose_victim`` picked the TV's oldest playing
session (K1, the film on its screen) over the spare N1, the phone's answer said "Playback on your other screen ... was
stopped", and the TV's restart got 409 "already playing on 2 other screens" (one screen) for up to 10 minutes.

Now (``transcode.account_room``, ``_spares``, ``warm_paired``, ``warm_spare``; ``start_hls`` and ``vod._victim_kept``):
another screen's warm pair counts as that screen's one place, the account's one place over its share; a warm start
that would stop another screen's session gives up its own old one instead when that leaves the screen alone; a spare
stopped for another screen marks nobody replaced; and the 409 counts screens, not sessions. Covers the family's
hand-off path (another screen starts while one plays: ``test_a_hand_off_while_the_tv_switches_stops_nothing_of_it``).
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from app import transcode, vod
from tests.helpers import on_app_loop
from tests.test_accounts import create
from tests.test_d7_screens import SAFARI, _screen
from tests.test_d8_server import fake_hls  # noqa: F401 - shared fixture
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")
CHROME_TV = "Mozilla/5.0 (SMART-TV; Linux; Tizen 7.0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/94.0 TV Safari/537.36"
CHROME = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"


@pytest.fixture
def screens(mkv_client, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """The admin's client (its app loop runs every request), the film, and three sign-ins of ``rowan``."""
    authed, mid = mkv_client
    monkeypatch.setattr(transcode, "WARM_KEEP_SECONDS", 60.0)  # the pairs stay pairs for the whole test
    create(authed)
    signed = [_screen(authed, agent) for agent in (CHROME_TV, SAFARI, CHROME)]
    try:
        yield authed, mid, *signed
    finally:  # each client runs its own event loop: shutting the app down must not wait on another loop's reaper
        async def stop_all(_r: Any) -> None:  # the event sessions and their bounds belong to the admin's loop
            for task in list(transcode._warm_ends.values()):
                task.cancel()
            for sid in list(transcode._hls):
                await transcode.stop_hls(sid)

        on_app_loop(authed, stop_all)
        vod._sessions.clear()
        vod._reaper = None
        for c in signed:
            c.__exit__(None, None, None)


def _played(*sessions: str) -> None:
    """These event sessions' players fetched a fragment just now (in this order), as the web player's fill does."""
    for sid in sessions:
        session = transcode._hls[sid]
        session.requested, session.last_fragment = max(session.requested, 1), time.monotonic()
        time.sleep(0.002)


def _account() -> list[transcode.HlsSession]:
    return [s for s in transcode._hls.values() if s.account == "rowan"]


async def _tv_mid_switch(r: Any, mid: int, tv: Any, phone: Any) -> tuple[str, str, str]:
    """The TV plays K1 and the phone K2 (the account's share), then the TV's warm switch: N1 beside K1."""
    k1 = (await r.get(f"/api/media/{mid}/hls", as_=tv)).json()["session"]
    k2 = (await r.get(f"/api/media/{mid}/hls", as_=phone)).json()["session"]
    _played(k1, k2)
    answer = await r.get(f"/api/media/{mid}/hls", params={"start": 60, "warm": "true"}, as_=tv)
    assert answer.status_code == 200, answer.text
    n1 = answer.json()["session"]
    assert {k1, n1, k2} <= set(transcode._hls), "the TV's warm switch keeps its own playing session"
    _played(k1, n1)  # mid-switch: hls.js plays K1, the fill fetches N1
    return k1, n1, k2


# ----- PT-53: event HLS


def test_a_warm_switch_on_the_phone_never_stops_the_tv_s_film_or_its_switch(screens, fake_hls) -> None:  # noqa: F811
    authed, mid, tv, phone, _laptop = screens

    async def scenario(r: Any) -> dict[str, Any]:
        k1, n1, k2 = await _tv_mid_switch(r, mid, tv, phone)
        warm = await r.get(f"/api/media/{mid}/hls", params={"start": 120, "warm": "true"}, as_=phone)
        assert warm.status_code == 200, warm.text
        n2 = warm.json()["session"]
        seen = {"k1": k1 in transcode._hls, "n1": n1 in transcode._hls, "k2": k2 in transcode._hls,
                "n2": n2 in transcode._hls, "body": warm.json(), "count": len(_account()),
                "k1_404": (await r.get(f"/api/media/hls/{k1}/stats", as_=tv)).status_code}
        again = await r.get(f"/api/media/{mid}/hls", params={"start": 60}, as_=tv)  # the TV's next start
        seen["tv_again"] = again.status_code, again.text[:200]
        return seen

    seen = on_app_loop(authed, scenario)
    assert seen["k1"] and seen["k1_404"] == 200, "before: the TV's playing session was stopped (404, stopped: account)"
    assert seen["n1"], "the TV's switch goes on"
    assert seen["n2"] and not seen["k2"], "the phone gave up its own old session instead"
    assert "replaced" not in seen["body"], "nothing of the TV stopped, so nothing is said"
    assert seen["count"] <= transcode.ACCOUNT_STREAMS + 1, "the account's share: at most one over, for the bound"
    assert seen["tv_again"][0] == 200, f"before: 409 'already playing on 2 other screens': {seen['tv_again']}"


def test_a_hand_off_while_the_tv_switches_stops_nothing_of_it(screens, fake_hls) -> None:  # noqa: F811
    """The family's favourite path: another screen picks the film up (a plain start, as every hand-off and the
    control of t1_seq.py) while the TV is mid-switch. Before, the TV's film stopped there too."""
    authed, mid, tv, phone, _laptop = screens

    async def scenario(r: Any) -> dict[str, Any]:
        k1, n1, k2 = await _tv_mid_switch(r, mid, tv, phone)
        plain = await r.get(f"/api/media/{mid}/hls", params={"start": 120}, as_=phone)
        seen = {"plain": plain.status_code, "k1": k1 in transcode._hls, "n1": n1 in transcode._hls,
                "k2": k2 in transcode._hls, "body": plain.json()}
        seen["again"] = (await r.get(f"/api/media/{mid}/hls", params={"start": 60, "warm": "true"},
                                     as_=tv)).status_code
        return seen

    seen = on_app_loop(authed, scenario)
    assert seen["plain"] == 200 and seen["k1"] and seen["n1"], "the TV plays on and its switch goes on"
    assert not seen["k2"] and "replaced" not in seen["body"], "the phone's own old session made the room"
    assert seen["again"] == 200, "the TV's next warm ask is not refused"


def test_a_replaced_tv_is_not_refused_while_the_phone_that_took_its_place_switches(
        screens, fake_hls) -> None:  # noqa: F811
    """PT-53 (c): the TV was replaced (a third screen took its place, and has since stopped); the phone then
    switches. Its pair is one screen, so the TV's restart plays (before: 409 "2 other screens" until the bound)."""
    authed, mid, tv, phone, laptop = screens

    async def scenario(r: Any) -> tuple[int, str, int]:
        k1 = (await r.get(f"/api/media/{mid}/hls", as_=tv)).json()["session"]
        k2 = (await r.get(f"/api/media/{mid}/hls", as_=phone)).json()["session"]
        _played(k1, k2)
        took = (await r.get(f"/api/media/{mid}/hls", as_=laptop)).json()
        assert k1 not in transcode._hls and "replaced" in took, "the laptop took the TV's place (day 3)"
        await r.request("DELETE", f"/api/media/hls/{took['session']}", as_=laptop)  # the laptop stops
        assert (await r.get(f"/api/media/{mid}/hls", params={"start": 60, "warm": "true"},
                            as_=phone)).status_code == 200
        _played(*[s.id for s in _account()])
        again = await r.get(f"/api/media/{mid}/hls", params={"start": 30}, as_=tv)
        return again.status_code, again.text[:240], len(_account())

    status, text, count = on_app_loop(authed, scenario)
    assert status == 200, text
    assert count <= transcode.ACCOUNT_STREAMS + 1


# ----- guards: the account's share still holds


def test_a_third_screen_still_stops_one_screen_and_the_share_holds(screens, fake_hls) -> None:  # noqa: F811
    authed, mid, tv, phone, laptop = screens

    async def scenario(r: Any) -> tuple[int, int, int]:
        await _tv_mid_switch(r, mid, tv, phone)
        third = await r.get(f"/api/media/{mid}/hls", as_=laptop)
        return third.status_code, len(_account()), len({s.signin for s in _account()})

    status, count, screens_left = on_app_loop(authed, scenario)
    assert status == 200
    assert screens_left <= transcode.ACCOUNT_STREAMS and count <= transcode.ACCOUNT_STREAMS + 1


def test_a_warm_start_beside_another_screen_s_pair_gives_up_its_spare_not_its_film() -> None:
    now = time.monotonic()
    held = [("k1", "tv", now - 1, now - 50), ("n1", "tv", now, now - 2)]
    transcode._warm_pairs["n1"] = frozenset({"k1"})
    transcode._warm_ends["n1"] = _Pending()  # type: ignore[assignment]
    # The phone keeps its own (warm): the TV's pair holds the account's one place over, so its spare goes first.
    assert transcode.account_room("hls", "rowan", "phone", held, 2, keeping=True) == "n1"
    # Without its own kept, the TV's pair counts as one screen: room, nobody stops.
    assert transcode.account_room("hls", "rowan", "phone", held, 2) is None
    # The switch came and its DELETE was lost: the old one, unasked for PLAYING_SECONDS, is the spare.
    stale = [("k1", "tv", now - 40, now - 90), ("n1", "tv", now, now - 35)]
    assert transcode.account_room("hls", "rowan", "phone", stale, 2, keeping=True) == "k1"
    # Past the bound it is no pair: the day-3 rule (the one that started first) as before.
    transcode._warm_ends["n1"] = _Pending(done=True)  # type: ignore[assignment]
    assert transcode.account_room("hls", "rowan", "phone", held, 2, keeping=True) == "k1"


def test_a_warm_start_still_under_way_is_one_place_of_its_screen_too() -> None:
    """Sandbox (t1_chain.py dual): both screens asked warm at once. The TV's start was still starting (``busy``)
    beside the film it keeps, and the phone's start stopped that film. Now the phone's own old session goes."""
    now = time.monotonic()
    held = [("k1", "tv", now, now - 50), ("k2", "phone", now, now - 40)]
    transcode._warm_starting["n1"] = ("tv", frozenset({"k1"}))
    assert transcode.account_room("hls", "rowan", "phone", held, 2, 1, ["tv"]) == "k2"
    assert transcode.account_room("hls", "rowan", "phone", held[:1], 2, 1, ["tv"]) is None
    # The phone keeping its own (warm): the account's one place over is taken, so the usual pick (its start then
    # gives its own up instead: ``start_hls``, ``vod._victim_kept``).
    assert transcode.account_room("hls", "rowan", "phone", held[:1], 2, 1, ["tv"], keeping=True) == "k1"


def test_the_refusal_counts_screens_not_sessions() -> None:
    now = time.monotonic()
    transcode._replaced[("hls", "tv")] = now  # the TV was replaced a moment ago
    held = [("k2", "phone", now, now - 20), ("n2", "phone", now, now - 1)]  # one screen, two sessions (no live pair)
    with pytest.raises(transcode.AccountLimit) as refused:
        transcode.account_room("hls", "rowan", "tv", held, 2)
    assert "on another screen," in str(refused.value), "before: '2 other screens' for one phone"
    two = [("a", "phone", now, now), ("b", "laptop", now, now)]
    with pytest.raises(transcode.AccountLimit) as refused:
        transcode.account_room("hls", "rowan", "tv", two, 2)
    assert "on 2 other screens," in str(refused.value)


class _Pending:
    """A stand-in for ``end_kept``'s task: only ``done()`` is read."""

    def __init__(self, done: bool = False) -> None:
        self._done = done

    def done(self) -> bool:
        return self._done


# ----- PT-53: native VOD


def test_a_warm_native_vod_switch_on_the_phone_never_stops_the_tv_s_film(screens) -> None:
    authed, mid, tv, phone, _laptop = screens
    url = f"/api/media/{mid}/hls?native_vod=true&force=true"
    k1 = tv.get(url).json()["session"]
    k2 = phone.get(url).json()["session"]
    r = tv.get(url + "&start=60&warm=true")
    assert r.status_code == 200, r.text
    n1 = r.json()["session"]
    assert {k1, n1, k2} <= set(vod._sessions)
    for sid in (k1, n1):  # mid-switch: the TV plays K1 and fills N1
        vod._sessions[sid].served, vod._sessions[sid].last_fragment = 2, time.monotonic()
        time.sleep(0.002)
    warm = phone.get(url + "&start=120&warm=true")
    assert warm.status_code == 200, warm.text
    assert k1 in vod._sessions and k1 not in transcode._stopped, "before: the TV's film was stopped"
    assert n1 in vod._sessions and k2 not in vod._sessions, "the phone's own old session made the room"
    assert "replaced" not in warm.json()
    assert len([s for s in vod._sessions.values() if s.account == "rowan"]) <= transcode.ACCOUNT_STREAMS + 1
    again = tv.get(url + "&start=30")
    assert again.status_code == 200, again.text
