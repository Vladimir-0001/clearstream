"""Day 17, server warm race: PT-58 (docs/STREAMING.md "Day 17: simultaneous warm switches").

The TV (one sign-in) has a warm spare N1 beside its film K1, still inside its bound; the phone (another sign-in of the
same account) plays K2. Then both ask for a warm switch at the same moment (pentest ``t1_race.py``: 3 of 9 runs). The
TV's start stopped its own spare N1 first; during that ``await stop_hls`` the phone's warm start got in (or finished),
and the TV's room loop then picked the next victim without the day-16 guard "a warm switch never stops another
screen": the phone's film K2 (404 ``stopped: account``, the TV told the phone's screen was stopped) or the phone's
new session N2. Now (``_make_account_room``) a warm start stops one session per pass, and ``start_hls``'s loop makes
every later pick after its dry run and the day-16 guards: the TV gives up its own film instead, as a warm start beside
another screen's pair does (day 16, item 3). Covers the family's hand-off path (the phone picks the film up with a
plain start while both are busy: ``test_a_hand_off_during_the_tv_s_room_making_stops_nothing_of_the_tv``).
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from app import transcode, vod
from tests.helpers import on_app_loop
from tests.test_d8_server import fake_hls  # noqa: F401 - shared fixture
from tests.test_d16_server import _account, _played, screens  # noqa: F401 - shared fixture
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")


async def _tv_spare(r: Any, mid: int, tv: Any, phone: Any) -> tuple[str, str, str]:
    """The TV plays K1, the phone K2; the TV's earlier warm start N1 is still inside its bound and was never played
    (``t1_race.py``: its player only read N1's playlist), so the TV's next warm start keeps K1 and gives N1 up."""
    k1 = (await r.get(f"/api/media/{mid}/hls", as_=tv)).json()["session"]
    k2 = (await r.get(f"/api/media/{mid}/hls", as_=phone)).json()["session"]
    _played(k1, k2)
    answer = await r.get(f"/api/media/{mid}/hls", params={"start": 60, "warm": "true"}, as_=tv)
    assert answer.status_code == 200, answer.text
    n1 = answer.json()["session"]
    _played(k1, k2)
    assert transcode.warm_keep("rowan", transcode._hls[k1].signin, mid) == {k1}
    return k1, n1, k2


def _slow_stop(monkeypatch: pytest.MonkeyPatch, slow: dict[str, Any]) -> None:
    """``stop_hls`` of ``slow["sid"]`` waits, once stopped, until ``slow["until"]()`` holds (as a slow kill or rmtree
    on a busy disk): the other screen's start runs during that await. ``slow["began"]`` is set when it waits.

    A start that gets in meanwhile and is seen by ``until`` waits in ``encoders`` (it registered in ``_starting_by``
    and ``_warm_starting`` just before) until that stop returns: without ffprobe (CI) it was under way for less than one 10 ms look, so "starting" was
    never seen, and on a busy disk it can take seconds anyway."""
    real, real_encoders = transcode.stop_hls, transcode.encoders
    back = asyncio.Event()

    async def stop_hls(session_id: str) -> None:
        await real(session_id)
        if session_id == slow.get("sid"):
            slow["began"].set()
            try:
                for _ in range(1000):
                    if slow["until"]():
                        return
                    await asyncio.sleep(0.01)
                raise AssertionError("the other screen's start never got in")
            finally:
                back.set()

    async def encoders(info: dict[str, Any], path: Path | str | None = None) -> list[str]:
        began = slow.get("began")
        # Only once the TV would see it ("starting", the hand-off); a start the TV waits to see done ("paired") goes on.
        if slow.get("sid") and began is not None and began.is_set() and not back.is_set() and slow["until"]():
            await asyncio.wait_for(back.wait(), 10)
        return await real_encoders(info, path)

    monkeypatch.setattr(transcode, "stop_hls", stop_hls)
    monkeypatch.setattr(transcode, "encoders", encoders)


def _phone_starting(phone_signin: str) -> bool:
    return any(who == phone_signin for who, _kept in list(transcode._warm_starting.values()))


def _phone_paired(phone_signin: str) -> bool:
    return any(s.signin == phone_signin for sid in list(transcode._warm_pairs)
               if (s := transcode._hls.get(sid)) is not None)


@pytest.mark.parametrize("phase", ["starting", "paired"])
def test_two_warm_switches_at_once_never_stop_the_other_screen(screens, fake_hls, monkeypatch,  # noqa: F811
                                                               phase) -> None:
    """PT-58: the TV's warm start stops its spare N1; meanwhile the phone's warm start is under way ("starting":
    before, the TV then stopped the phone's film K2 and said so) or done ("paired": before, the TV stopped the
    phone's new session N2, its switch). Now the TV's own film goes and the phone's pair plays on."""
    authed, mid, tv, phone, _laptop = screens
    slow: dict[str, Any] = {"began": None}
    _slow_stop(monkeypatch, slow)

    async def scenario(r: Any) -> dict[str, Any]:
        k1, n1, k2 = await _tv_spare(r, mid, tv, phone)
        phone_signin = transcode._hls[k2].signin
        slow.update(sid=n1, began=asyncio.Event(),
                    until=lambda: (_phone_starting if phase == "starting" else _phone_paired)(phone_signin))
        stopped_before = dict(transcode._stopped)

        async def tv_warm() -> Any:
            return await r.get(f"/api/media/{mid}/hls", params={"start": 90, "warm": "true"}, as_=tv)

        async def phone_warm() -> Any:
            await slow["began"].wait()  # the moment the TV's start awaits the stop of its spare
            return await r.get(f"/api/media/{mid}/hls", params={"start": 120, "warm": "true"}, as_=phone)

        tv_answer, phone_answer = await asyncio.gather(tv_warm(), phone_warm())
        assert tv_answer.status_code == 200 and phone_answer.status_code == 200, (tv_answer.text, phone_answer.text)
        n1b, n2 = tv_answer.json()["session"], phone_answer.json()["session"]
        seen = {"k1": k1 in transcode._hls, "n1": n1 in transcode._hls, "n1b": n1b in transcode._hls,
                "k2": k2 in transcode._hls, "n2": n2 in transcode._hls, "tv_body": tv_answer.json(),
                "phone_body": phone_answer.json(), "count": len(_account()),
                "stopped": {sid: why for sid, why in transcode._stopped.items() if sid not in stopped_before},
                "k2_stats": (await r.get(f"/api/media/hls/{k2}/stats", as_=phone)).status_code,
                "n2_stats": (await r.get(f"/api/media/hls/{n2}/stats", as_=phone)).status_code}
        _played(*[sid for sid in (n1b, k2) if sid in transcode._hls])
        slow["sid"] = None
        seen["phone_again"] = (await r.get(f"/api/media/{mid}/hls", params={"start": 150}, as_=phone)).status_code
        return seen

    seen = on_app_loop(authed, scenario)
    assert seen["k2"] and seen["k2_stats"] == 200, "before ('starting'): the phone's film was stopped (stopped: account)"
    assert seen["n2"] and seen["n2_stats"] == 200, "before ('paired'): the phone's switch (N2) was stopped"
    assert seen["stopped"] == {}, f"no screen of the account was stopped for another: {seen['stopped']}"
    assert "replaced" not in seen["tv_body"], "before: 'Playback on your other screen ... was stopped'"
    assert "replaced" not in seen["phone_body"]
    assert seen["n1b"] and not seen["n1"] and not seen["k1"], "the TV gave up its spare and then its own film"
    assert seen["count"] <= transcode.ACCOUNT_STREAMS + 1, "the account's share: at most one over, for the bound"
    assert seen["phone_again"] == 200, "nobody was marked replaced: the phone's next start isn't refused"


def test_a_warm_start_stopping_one_per_pass_never_frees_the_server_for_nothing(screens, fake_hls,  # noqa: F811
                                                                               monkeypatch) -> None:
    """One stop per pass: ``_make_room`` ran after the first, while the session the next pass gives up (the TV's own
    film) still counted. On a full server (4 places: the admin's paused film X, the TV's K1, the phone's K2 and N2)
    it stopped X, another account's, for a place the TV's film then left free anyway. Now the next pass comes first."""
    authed, mid, tv, phone, _laptop = screens
    monkeypatch.setattr(transcode, "MAX_HLS_SESSIONS", 4)
    slow: dict[str, Any] = {"began": None}
    _slow_stop(monkeypatch, slow)

    async def scenario(r: Any) -> dict[str, Any]:
        x = (await r.get(f"/api/media/{mid}/hls")).json()["session"]
        k1, n1, k2 = await _tv_spare(r, mid, tv, phone)
        transcode._hls[x].last_access = time.monotonic() - transcode.HLS_ACTIVE_SECONDS - 5  # paused: idle, not gone
        phone_signin = transcode._hls[k2].signin
        slow.update(sid=n1, began=asyncio.Event(), until=lambda: _phone_paired(phone_signin))

        async def phone_warm() -> Any:
            await slow["began"].wait()
            return await r.get(f"/api/media/{mid}/hls", params={"start": 120, "warm": "true"}, as_=phone)

        tv_answer, phone_answer = await asyncio.gather(
            r.get(f"/api/media/{mid}/hls", params={"start": 90, "warm": "true"}, as_=tv), phone_warm())
        assert tv_answer.status_code == 200 and phone_answer.status_code == 200, (tv_answer.text, phone_answer.text)
        return {"x": x in transcode._hls, "k2": k2 in transcode._hls, "n2": phone_answer.json()["session"] in
                transcode._hls, "k1": k1 in transcode._hls, "n1b": tv_answer.json()["session"] in transcode._hls,
                "live": len(transcode._hls)}

    seen = on_app_loop(authed, scenario)
    assert seen["x"], "before: the admin's paused film was stopped for a place nobody then needed"
    assert seen["k2"] and seen["n2"] and seen["n1b"] and not seen["k1"]
    assert seen["live"] <= 4


def test_a_hand_off_during_the_tv_s_room_making_stops_nothing_of_the_tv(screens, fake_hls, monkeypatch) -> None:  # noqa: F811
    """The family's favourite path: the phone picks the film up (a plain start, as every hand-off) while the TV's
    warm start is stopping its spare. The TV's switch and film play on; the phone's own old session made room."""
    authed, mid, tv, phone, _laptop = screens
    slow: dict[str, Any] = {"began": None}
    _slow_stop(monkeypatch, slow)

    async def scenario(r: Any) -> dict[str, Any]:
        k1, n1, k2 = await _tv_spare(r, mid, tv, phone)
        phone_signin = transcode._hls[k2].signin
        slow.update(sid=n1, began=asyncio.Event(), until=lambda: any(
            who == ("rowan", phone_signin) for who in list(transcode._starting_by.values())))

        async def hand_off() -> Any:
            await slow["began"].wait()
            return await r.get(f"/api/media/{mid}/hls", params={"start": 600}, as_=phone)

        tv_answer, plain = await asyncio.gather(
            r.get(f"/api/media/{mid}/hls", params={"start": 90, "warm": "true"}, as_=tv), hand_off())
        assert tv_answer.status_code == 200 and plain.status_code == 200, (tv_answer.text, plain.text)
        return {"k1": k1 in transcode._hls, "n1b": tv_answer.json()["session"] in transcode._hls,
                "k2": k2 in transcode._hls, "plain": plain.json(), "count": len(_account()),
                "screens": len({s.signin for s in _account()}), "tv": tv_answer.json()}

    seen = on_app_loop(authed, scenario)
    assert seen["k1"] and seen["n1b"], "the TV plays on and its switch goes on"
    assert not seen["k2"] and "replaced" not in seen["plain"], "the phone's own old session made the room"
    assert "replaced" not in seen["tv"]
    assert seen["count"] <= transcode.ACCOUNT_STREAMS + 1 and seen["screens"] <= transcode.ACCOUNT_STREAMS


def test_a_warm_start_alone_still_stops_its_own_spare_and_keeps_its_film(screens, fake_hls, monkeypatch) -> None:  # noqa: F811
    """Guard: one stop per pass changes nothing for a warm start with nobody else starting (its spare goes, its film
    plays on, its switch is seamless) nor for a start without warm that must stop two of its own."""
    authed, mid, tv, phone, _laptop = screens

    async def scenario(r: Any) -> dict[str, Any]:
        k1, n1, k2 = await _tv_spare(r, mid, tv, phone)
        warm = await r.get(f"/api/media/{mid}/hls", params={"start": 90, "warm": "true"}, as_=tv)
        n1b = warm.json()["session"]
        seen = {"warm": warm.status_code, "k1": k1 in transcode._hls, "n1": n1 in transcode._hls,
                "n1b": n1b in transcode._hls, "k2": k2 in transcode._hls, "body": warm.json()}
        for task in list(transcode._warm_ends.values()):  # the bound is past: the TV's pair is two sessions of its own
            task.cancel()
        await asyncio.sleep(0)
        _played(k1, n1b, k2)
        plain = await r.get(f"/api/media/{mid}/hls", params={"start": 30}, as_=tv)
        seen["plain"] = plain.status_code
        seen["after"] = {k1 in transcode._hls, n1b in transcode._hls}, k2 in transcode._hls, len(_account())
        return seen

    seen = on_app_loop(authed, scenario)
    assert seen["warm"] == 200 and seen["k1"] and seen["n1b"] and not seen["n1"] and seen["k2"]
    assert "replaced" not in seen["body"]
    own, k2_alive, count = seen["after"]
    assert seen["plain"] == 200 and own == {False} and k2_alive and count == transcode.ACCOUNT_STREAMS, seen


# ----- native VOD: the pick and the guard are one step (no await between): a guard


@pytest.mark.parametrize("first", ["tv", "phone"])
def test_native_vod_warm_switches_at_once_never_stop_the_other_screen(screens, first) -> None:  # noqa: F811
    authed, mid, tv, phone, _laptop = screens
    url = f"/api/media/{mid}/hls"
    plain = {"native_vod": "true", "force": "true"}

    async def scenario(r: Any) -> dict[str, Any]:
        k1 = (await r.get(url, params=plain, as_=tv)).json()["session"]
        k2 = (await r.get(url, params=plain, as_=phone)).json()["session"]
        for sid in (k1, k2):
            vod._sessions[sid].served, vod._sessions[sid].last_fragment = 2, time.monotonic()
        n1 = (await r.get(url, params=plain | {"start": 60, "warm": "true"}, as_=tv)).json()["session"]
        for sid in (k1, k2):  # K1 played last of the TV's: its next warm start keeps K1 (N1 never played)
            vod._sessions[sid].last_fragment = time.monotonic()
        stopped_before = dict(transcode._stopped)
        asks = [("GET", url, {"params": plain | {"start": 90, "warm": "true"}, "as_": tv}),
                ("GET", url, {"params": plain | {"start": 120, "warm": "true"}, "as_": phone})]
        answers = await r.gather(*(asks if first == "tv" else asks[::-1]))
        tv_answer, phone_answer = answers if first == "tv" else answers[::-1]
        assert tv_answer.status_code == 200 and phone_answer.status_code == 200, (tv_answer.text, phone_answer.text)
        mine = [s for s in vod._sessions.values() if s.account == "rowan"]
        return {"stopped": {sid: why for sid, why in transcode._stopped.items() if sid not in stopped_before},
                "bodies": (tv_answer.json(), phone_answer.json()), "count": len(mine), "n1": n1,
                "screens": {s.owner for s in mine}}

    seen = on_app_loop(authed, scenario)
    assert seen["stopped"] == {}, f"no screen of the account was stopped for another: {seen['stopped']}"
    assert all("replaced" not in body for body in seen["bodies"])
    assert seen["count"] <= transcode.ACCOUNT_STREAMS + 1 and len(seen["screens"]) == 2
