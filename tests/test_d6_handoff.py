"""Day 6, hand-off (docs/PLAY-NOW.md "Day 6: hand-off plans work again"): day 5 added ``request`` to
``playback_info``, and ``handoff_plans`` kept calling it positionally, so every hand-off plan raised and was dropped
without a word (tests/test_d2_handoff.py fakes ``playback_info`` and missed it). The plan now comes from the real
``playback_info`` with this ask's own request, so it is exactly what the player would get by asking playback-info
itself from the same browser, for the same account and ``hevc``: an iPhone gets the Apple plan (day 5's Quiet
Lodger P0). A plan that fails is logged."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import pytest

from app.routers import entertainment, media
from tests.test_d2_handoff import _answer, _row, scripted  # noqa: F401 - fixture
from tests.test_d5_applehevc import CHROME_MAC, films  # noqa: F401 - fixture
from tests.test_watch_member_view import AVAILABILITY, family  # noqa: F401 - fixture

IPHONE_SAFARI = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
                 "Version/26.5 Mobile/15E148 Safari/604.1")
CHROME_WINDOWS = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/131.0.0.0 Safari/537.36")


def _ready(media_id: int) -> dict[str, Any]:
    row = _row()
    row["stream"] = {"media": {"id": media_id, "size": 2**31}, "ready": True, "fraction": 0.004}
    return _answer(row)


@pytest.mark.parametrize("ua", [CHROME_WINDOWS, CHROME_MAC, IPHONE_SAFARI], ids=["chrome windows", "chrome mac",
                                                                              "iphone safari"])
def test_the_hand_off_plan_is_what_playback_info_tells_the_same_browser(authed, family, films, scripted,  # noqa: F811
                                                                         ua: str) -> None:
    client, ids = films
    film = ids["Quiet.Lodger"]  # HEVC in MP4: copied for Chrome, re-encoded for Apple (day 5)
    scripted.answers.append(_ready(film))
    for who in (authed, family):  # the administrator (``copy_refused`` too) and a member
        headers = {"User-Agent": ua}
        for hevc in ("true", "false"):
            got = who.get(AVAILABILITY, params={"plan": "true", "hevc": hevc}, headers=headers).json()
            direct = who.get(f"/api/media/{film}/playback-info", params={"hevc": hevc}, headers=headers).json()
            assert got["plans"][str(film)]["info"] == direct, (ua, hevc)
            assert got["plans"][str(film)]["progress"]["position"] == 0
        assert ("copy_refused" in direct) is (who is authed)
    apple = authed.get(AVAILABILITY, params={"plan": "true", "hevc": "true"},
                       headers={"User-Agent": ua}).json()["plans"][str(film)]["info"]
    if ua == IPHONE_SAFARI:
        assert (apple["mode"], apple["apple_reencode"]) == ("transcode", "hevc_mp4")
    else:
        assert apple["mode"] == "remux" and "apple_reencode" not in apple


def test_a_plan_that_raises_is_logged_with_its_media_id_and_type_only(authed, scripted, monkeypatch,  # noqa: F811
                                                                      caplog) -> None:
    caplog.set_level(logging.WARNING, logger="app.routers.entertainment")
    scripted.answers.append(_ready(9))

    async def broken(**_: Any) -> dict[str, Any]:
        raise RuntimeError("/srv/films/Secret.Name.mkv")

    monkeypatch.setattr(media, "playback_info", broken)
    assert authed.get(AVAILABILITY, params={"plan": "true"}).json()["plans"] == {}  # the player asks, as before
    [record] = [r for r in caplog.records if r.getMessage() == "hand-off plan failed"]
    assert (record.levelno, record.media_id, record.error) == (logging.WARNING, 9, "RuntimeError")
    assert "Secret" not in str(record.__dict__)

    # one that fails after the answer left without it is logged all the same
    caplog.clear()
    done: list[bool] = []

    async def slow(**_: Any) -> dict[str, Any]:
        await asyncio.sleep(0.4)
        done.append(True)
        raise KeyError("user-agent")

    monkeypatch.setattr(media, "playback_info", slow)
    monkeypatch.setattr(entertainment, "PLAN_WAIT", 0.1)
    assert authed.get(AVAILABILITY, params={"plan": "true"}).json()["plans"] == {}
    deadline = time.monotonic() + 3
    while not [r for r in caplog.records if r.getMessage() == "hand-off plan failed"] and time.monotonic() < deadline:
        time.sleep(0.05)
    assert done == [True]
    [late] = [r for r in caplog.records if r.getMessage() == "hand-off plan failed"]
    assert (late.media_id, late.error) == (9, "KeyError")
