"""Day 7, screens team (docs/PLAY-NOW.md "Day 7: screens").

1. U7-3: the "Playing on too many screens" card was a dead end. A screen whose place another screen of its account took
   was refused for 10 minutes (``REPLACED_SECONDS``) and its "Try again" got the same 409. Now ``/screens/taken`` names
   the screen that took over and when, and "Play here instead" (``/screens/take-back``) lets this screen's next start
   take that screen's place. Only that tap does: a player's own reconnect is still refused, so two screens never take
   turns by themselves, and the account still plays on two screens at most.
2. U7-5: a takeover note said "Playback on your other screen (...) was stopped" about a tab closed 53 s before. A screen
   whose player asked for nothing for ``transcode.PLAYING_SECONDS`` is called idle, in seconds under a minute.
"""

from __future__ import annotations

import time
from collections import OrderedDict

import pytest
from fastapi.testclient import TestClient

from app import transcode, vod
from app.routers import media
from tests.helpers import screen
from tests.test_accounts import MEMBER_PASSWORD, create
from tests.test_d4_conversion import _signins, _stopped
from tests.test_transcode import mkv_client  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")
CHROME = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
SAFARI = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
          "Version/18.1 Mobile/15E148 Safari/604.1")


def _state(name: str):
    # setdefault: these run on the code before day 7 too (scripts/sandbox/on-head.sh), which has no such record.
    return vars(transcode).setdefault(name, OrderedDict())


def _held(*screens: str, idle: float = 0.0) -> list[tuple[str, str, float, float]]:
    now = time.monotonic()
    return [(f"{s}-session", s, now - idle, now - 60) for s in screens]


def _take_back(signin: str) -> bool:
    take = getattr(transcode, "take_back", None)
    assert take is not None, "no way to take a screen's place back"
    return take(signin)


# ----- 1. U7-3: the card is a choice


def test_play_here_instead_takes_the_place_of_the_screen_that_took_this_ones() -> None:
    # The phone and the TV play; the laptop starts and takes the TV's place (the TV was idle).
    transcode.replaced("hls", "tv", "laptop")
    with pytest.raises(transcode.AccountLimit):  # the TV's player reconnects on its own: refused, as before
        transcode.account_room("hls", "ellis", "tv", _held("phone", "laptop"), 2)
    assert _take_back("tv"), "the TV's viewer pressed Play here instead"
    # Its next start stops the laptop, the screen that took its place, not the phone (which started first).
    assert transcode.account_room("hls", "ellis", "tv", _held("phone", "laptop"), 2) == "laptop-session"
    transcode.replaced("hls", "laptop", "tv")  # what the start does once it has stopped the laptop
    with pytest.raises(transcode.AccountLimit):  # now the laptop is the refused one: its reconnect gets the card
        transcode.account_room("hls", "ellis", "laptop", _held("phone", "tv"), 2)
    assert transcode.taken_by("laptop")[0] == "tv"
    assert transcode.taken_by("tv") is None, "the TV plays: nothing took its place any more"
    # The tap is used up: the TV's later seek replaces its own session, and nothing lets it stop the phone.
    assert transcode.account_room("hls", "ellis", "tv", _held("phone", "tv"), 2) == "tv-session"


def test_without_a_tap_or_after_it_lapses_the_refusal_stands() -> None:
    transcode.replaced("vod", "tv", "laptop")
    assert not _take_back("phone"), "nothing took the phone's place: nothing to give back"
    assert _take_back("tv")
    _state("_taking_back")["tv"] -= transcode.TAKE_BACK_SECONDS + 1  # pressed, but no start came for a minute
    with pytest.raises(transcode.AccountLimit):
        transcode.account_room("vod", "ellis", "tv", _held("phone", "laptop"), 2, playing=vod.PLAYING_SECONDS)


def test_when_the_screen_that_took_over_has_stopped_the_usual_choice_decides() -> None:
    transcode.replaced("hls", "tv", "laptop")
    assert _take_back("tv")
    # The laptop has stopped since; the phone and a tablet hold the places now. The idle one goes, as for any start.
    held = _held("phone") + _held("tablet", idle=transcode.PLAYING_SECONDS + 5)
    assert transcode.account_room("hls", "ellis", "tv", held, 2) == "tablet-session"


def test_another_accounts_re_encode_is_never_given_back_and_records_expire() -> None:
    transcode.replaced("share", "tv", "sister-phone")
    assert transcode.taken_by("tv") is None and not _take_back("tv"), "another account's screen is never named"
    transcode.replaced("hls", "tv", "laptop")
    _state("_replaced")[("hls", "tv")] -= transcode.REPLACED_SECONDS + 1
    assert transcode.taken_by("tv") is None, "after 10 minutes a start from the TV is no longer refused"


# ----- 1. U7-3 through the routes: three sign-ins of one member


def _screen(authed: TestClient, agent: str) -> TestClient:
    other = screen(authed, headers={"User-Agent": agent})   # day 22: its exit never shuts the app down (helpers.py)
    resp = other.post("/api/auth/login", json={"username": "rowan", "password": MEMBER_PASSWORD})
    assert resp.status_code == 200, resp.text
    other.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    return other


def test_the_refused_screen_names_who_took_over_and_takes_its_place_back(mkv_client):  # noqa: F811
    authed, mid = mkv_client
    create(authed)
    phone, desk_a, desk_b = _screen(authed, SAFARI), _screen(authed, CHROME), _screen(authed, CHROME)
    url = f"/api/media/{mid}/hls?native_vod=true&force=true"
    try:
        assert phone.get(url).status_code == 200
        a = desk_a.get(url).json()["session"]
        vod._sessions[a].last_fragment -= vod.PLAYING_SECONDS + 1  # desk A paused
        assert desk_b.get(url).status_code == 200  # desk B takes desk A's place
        refused = desk_a.get(url)
        assert refused.status_code == 409, "desk A's reconnect is refused, as before"
        taken = desk_a.get("/api/media/screens/taken").json()
        assert taken["holds"] is True
        assert taken["text"] == ("Your other screen (Chrome on Linux) took this screen's place just now: one account can "
                                 "play on 2 screens at once. Play here instead to stop it there, or watch here once one "
                                 "of your screens stops.")
        assert len(taken["text"]) <= transcode.TEXT_MAX
        assert desk_a.get(url).status_code == 409, "Try again alone still gets the reason"
        assert desk_a.post("/api/media/screens/take-back").status_code == 204
        back = desk_a.get(url)
        assert back.status_code == 200, back.text
        assert "Chrome on Linux" in back.json()["replaced"], "desk A is told what it stopped"
        mine = {s.owner for s in vod._sessions.values() if s.account == "rowan"}
        assert len(mine) == 2, "still two screens at most"
        # Desk B is the stopped one now: its reconnect gets the card, naming desk A; the phone was never touched.
        assert desk_b.get(url).status_code == 409
        assert desk_b.get("/api/media/screens/taken").json()["text"].startswith(
            "Your other screen (Chrome on Linux) took this screen's place just now")
        assert phone.get("/api/media/screens/taken").json() == {"text": None}
        assert phone.post("/api/media/screens/take-back").status_code == 409, "nothing took the phone's place"
        assert authed.get("/api/media/screens/taken").json() == {"text": None}, "another account learns nothing"
        assert desk_b.post("/api/media/screens/take-back", headers={"X-CSRF-Token": "x"}).status_code == 403
    finally:  # each client runs its own event loop: shutting the app down must not wait on another loop's reaper
        vod._sessions.clear()
        vod._reaper = None


@pytest.mark.anyio
async def test_the_name_of_a_signed_out_screen_is_not_guessed(anyio_backend, monkeypatch) -> None:
    transcode.replaced("hls", "tv", "gone")
    state = _signins(("tv", "device", "Living room", 600))
    request = type("R", (), {})()
    monkeypatch.setattr(media, "_signin", lambda _r, _s: "tv")
    session = type("S", (), {"username": "sbx-member"})()
    taken = await media.screen_taken(request, state, session)  # type: ignore[arg-type]
    assert taken["holds"] is False
    assert taken["text"] == ("Another of your screens took this screen's place just now: one account can play on 2 "
                             "screens at once. It has stopped since. Play here instead to watch here.")


# ----- 2. U7-5: a tab closed a moment ago is idle, not a screen whose playback "was stopped"


@pytest.mark.anyio
@pytest.mark.parametrize(("idle", "words"), [(53, "idle for 53 s"), (31.4, "idle for 31 s"), (75, "idle for over a minute")])
async def test_u7_5_a_screen_idle_under_a_minute_is_called_idle(anyio_backend, idle: float, words: str) -> None:
    state = _signins(("old-tab", "browser", "Chrome on Linux", 300), ("desk", "browser", "Chrome on Linux", 60))
    _stopped("old-tab", started=93, idle=idle)
    note = (await media._replaced_note(state, [("hls", "old-tab")]))["replaced"]
    assert note == (f"Started here. A film {words} on another of your screens was stopped: one account can play on "
                    "2 screens at once.")


@pytest.mark.anyio
async def test_u7_5_a_playing_screen_is_still_named(anyio_backend) -> None:
    """Guard: every player asks /stats?playing=1 every 10 s while its picture moves, so 20 s is still playing."""
    state = _signins(("tv", "device", "Living room", 600), ("phone", "browser", "Chrome on Android", 60))
    _stopped("tv", started=900, idle=20)
    note = (await media._replaced_note(state, [("hls", "tv")]))["replaced"]
    assert note == ("Started here. Playback on your other screen (Living room) was stopped: one account can play on "
                    "2 screens at once.")
