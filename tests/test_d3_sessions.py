"""Day 3, sessions (docs/PLAY-NOW.md "Day 3: screens"; docs/SECURITY.md PT-3, "Day 3"): the user team's U1 and U3.

U1: re-encodes were capped at half the server's per account (``account_encodes() = max_hls_encodes() // 2``, 1 in
production), so a phone and a TV of one account could not both play a film that needs converting: the TV's start
replaced the phone's, and the phone ended on "Playing on too many screens". Now an account may use free slots up to
its two screens, and only another account that needs a slot (and has less than its half) takes one of them back.
U3: a third screen replaced the account's least recently *fetched* session, which could be the phone someone had just
started; the third screen was told nothing; the stopped screen said "Reconnecting…" before the reason. Now an idle
session goes first (else the one that started first), the start says what it stopped, and a stopped session's 404
says so in X-Clearstream-Stopped.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import transcode, vod
from tests.helpers import Screen, on_app_loop
from tests.test_accounts import MEMBER_PASSWORD, create, member
from tests.test_transcode import MKV, _probe, mkv_client  # noqa: F401 - fixture

INFO = transcode.plan(_probe(MKV), "video/x-matroska") | {"copy_video": False}
pytestmark = pytest.mark.usefixtures("fresh_playback")
IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile Safari/604.1"


@pytest.fixture
async def stopped(anyio_backend):
    yield
    await vod.stop_all()
    await transcode.stop_all_hls()


@pytest.fixture
def cpu(monkeypatch):
    """Production's numbers: two re-encodes on the server (``2 1 2`` before: server, per account, screens)."""
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, **_k: [sys.executable, "-c", "import time; time.sleep(30)"])
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)


async def _convert(tmp_path: Path, account: str, screen: str) -> transcode.HlsSession:
    return await transcode.start_hls(tmp_path / "a.mkv", INFO, 0, 0, tmp_path / "hls", 1, account=account,
                                     signin=screen)


# ----- the words


def test_every_refusal_fits_what_the_player_shows_as_it_is(monkeypatch) -> None:
    # Longer than 240 characters, the web player shows "That changed in the meantime. Refresh and try again." instead
    # (app.js friendlyError): the first day-3 sandbox run's stopped TV said that.
    for server in (1, 2, 4):
        monkeypatch.setattr(transcode, "max_hls_encodes", lambda server=server: server)
        texts = [transcode._limit_text(pool, n) for pool in ("hls", "vod", "stream", "encode") for n in (1, 2)]
        texts += [transcode._share_text(n) for n in (1, 2)]
        assert max(map(len, texts)) <= transcode.TEXT_MAX == 240, max(texts, key=len)


# ----- U1: a phone and a TV of one account both converting


def test_the_numbers_one_account_two_screens_and_a_share_of_half() -> None:
    real = transcode.max_hls_encodes
    try:
        for server, cap, share in ((1, 1, 1), (2, 2, 1), (3, 2, 1), (4, 2, 2)):
            transcode.max_hls_encodes = lambda server=server: server  # type: ignore[assignment]
            assert (transcode.account_encodes(), transcode.encode_share()) == (cap, share), server
    finally:
        transcode.max_hls_encodes = real  # type: ignore[assignment]


@pytest.mark.anyio
async def test_a_phone_and_a_tv_of_one_account_both_convert_and_another_member_still_gets_a_slot(
        tmp_path, cpu, stopped):
    phone = await _convert(tmp_path, "rowan", "phone")
    tv = await _convert(tmp_path, "rowan", "tv")
    assert {phone.id, tv.id} <= set(transcode._hls) and not transcode._replaced, "day 2: the TV replaced the phone"
    phone.last_fragment -= transcode.PLAYING_SECONDS + 1  # the phone is paused; the TV plays
    other = await _convert(tmp_path, "marlo", "laptop")  # PT-3: one account can't lock the others out
    assert transcode.hls_count() == (2, 2)
    assert set(transcode._hls) == {tv.id, other.id}, "the idle one of rowan's two went, not the one playing"
    assert transcode.stopped_headers(phone.id) == {"X-Clearstream-Stopped": "share"}
    assert other.replaced == [], "marlo's screen stopped nothing of its own account"
    # member B's phone asks again: the true reason, not "busy" (and not a war: marlo is within its share)
    with pytest.raises(transcode.AccountLimit) as refused:
        await _convert(tmp_path, "rowan", "phone")
    assert str(refused.value) == ("Your library converts 2 films at once, and another account needed one, so the film "
                                  "converting here was stopped. Your account keeps the one on its other screen. Stop "
                                  "that to watch here, or try again when another film stops converting.")
    assert set(transcode._hls) == {tv.id, other.id}
    await transcode.stop_hls(tv.id)  # the TV stops: the phone converts again, in the free slot
    assert (await _convert(tmp_path, "rowan", "phone")).id in transcode._hls


@pytest.mark.anyio
async def test_with_both_playing_another_member_takes_the_one_that_started_first(tmp_path, cpu, stopped):
    tv = await _convert(tmp_path, "rowan", "tv")
    phone = await _convert(tmp_path, "rowan", "phone")
    assert {tv.id, phone.id} <= set(transcode._hls)
    tv.last_fragment = phone.last_fragment = time.monotonic()  # both playing; the TV asked last
    await _convert(tmp_path, "marlo", "laptop")
    assert tv.id not in transcode._hls and phone.id in transcode._hls


@pytest.mark.anyio
async def test_a_member_within_its_share_keeps_it_and_the_other_waits(tmp_path, cpu, stopped):
    rowan = await _convert(tmp_path, "rowan", "tv")
    marlo = await _convert(tmp_path, "marlo", "tv")
    with pytest.raises(transcode.TranscodeBusy, match="busy converting other films"):  # 503, as before: not 409
        await _convert(tmp_path, "admin", "phone")
    with pytest.raises(transcode.TranscodeBusy):  # nor may marlo take member B's one for a second screen
        await _convert(tmp_path, "marlo", "phone")
    assert set(transcode._hls) == {rowan.id, marlo.id} and not transcode._stopped


@pytest.mark.anyio
async def test_a_copied_session_is_no_re_encode_and_three_screens_still_replace(tmp_path, cpu, stopped):
    phone = await _convert(tmp_path, "rowan", "phone")
    tv = await _convert(tmp_path, "rowan", "tv")
    laptop = await transcode.start_hls(tmp_path / "a.mkv", INFO | {"copy_video": True}, 0, 0, tmp_path / "hls", 1,
                                       account="rowan", signin="laptop")  # a third screen: past the two places
    assert phone.id not in transcode._hls and {tv.id, laptop.id} <= set(transcode._hls)
    assert laptop.replaced == [("hls", "phone")]
    assert transcode.stopped_headers(phone.id) == {"X-Clearstream-Stopped": "account"}


# ----- U3: which of the account's sessions a third screen stops


def test_an_idle_session_goes_before_one_being_watched_else_the_one_that_started_first() -> None:
    now = time.monotonic()
    # (id, sign-in, last asked for video, started): the phone started last and plays, the TV is paused
    held = [("tv", "TV", now - 45, now - 600), ("phone", "PHONE", now - 1, now - 30)]
    assert transcode.account_room("hls", "ellis", "LAPTOP", held, 2) == "tv"
    # both playing: the one that started first (day 2 took the one fetched least recently: here the phone)
    held = [("tv", "TV", now - 1, now - 600), ("phone", "PHONE", now - 3, now - 30)]
    assert transcode.account_room("hls", "ellis", "LAPTOP", held, 2) == "tv"
    # both idle: the least recently used, as on day 2
    held = [("tv", "TV", now - 40, now - 600), ("phone", "PHONE", now - 300, now - 30)]
    assert transcode.account_room("hls", "ellis", "LAPTOP", held, 2) == "phone"
    # native VOD counts 90 s as still playing (Safari sits on a full buffer)
    held = [("tv", "TV", now - 60, now - 600), ("phone", "PHONE", now - 1, now - 30)]
    assert transcode.account_room("vod", "ellis", "LAPTOP", held, 2, playing=vod.PLAYING_SECONDS) == "tv"
    assert transcode.account_room("vod", "ellis", "LAPTOP", held, 2) == "tv"  # idle by event HLS's 30 s, too


@pytest.mark.anyio
async def test_only_fragments_for_playing_count_as_playing(tmp_path, stopped):
    movie = await vod.start(tmp_path / "a.mkv", INFO, 0, 0, tmp_path / "hls", owner="phone", account="rowan")
    movie.last_fragment = 0.0
    with pytest.raises(transcode.HlsSessionNotFound):
        await vod.file(movie, "nothing.txt", ahead=True)  # the greedy player's download-ahead (also while paused)
    assert movie.last_fragment == 0.0 and movie.last_access > 0
    with pytest.raises(transcode.HlsSessionNotFound):
        await vod.file(movie, "nothing.txt")
    assert movie.last_fragment == movie.last_access

    directory = tmp_path / "event"
    directory.mkdir()
    for name in ("index.m3u8", "seg00000.m4s"):
        (directory / name).write_bytes(b"x")
    event = transcode.HlsSession("e1", 1, directory, process=type("P", (), {"returncode": None})(), requested=0)
    transcode._hls[event.id] = event
    event.last_fragment = 0.0
    await transcode.hls_file(event.id, "index.m3u8")  # hls.js reloads the playlist while paused too
    assert event.last_fragment == 0.0
    await transcode.hls_file(event.id, "seg00000.m4s")
    assert event.last_fragment == event.last_access
    transcode._hls.pop(event.id)


# ----- U3: what each screen is told, through the routes


def _signin(authed: TestClient, user_agent: str) -> TestClient:
    screen = Screen(authed.app, headers={"user-agent": user_agent}).__enter__()   # day 22: never shuts the app down
    resp = screen.post("/api/auth/login", json={"username": "rowan", "password": MEMBER_PASSWORD})
    assert resp.status_code == 200, resp.text
    screen.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    return screen


def test_route_the_third_screen_is_told_what_stopped_and_the_stopped_one_learns_why_at_once(mkv_client):  # noqa: F811
    authed, mid = mkv_client
    create(authed)
    phone, tv, laptop = _signin(authed, IPHONE), member(authed), member(authed)
    url = f"/api/media/{mid}/hls?native_vod=true&force=true"

    async def scenario(app):
        tv_start = (await app.get(url, as_=tv)).json()
        phone_start = (await app.get(url, as_=phone)).json()
        assert "replaced" not in tv_start and "replaced" not in phone_start, "two screens: nothing stopped"
        vod._sessions[phone_start["session"]].last_fragment -= vod.PLAYING_SECONDS + 1  # the phone is paused
        third = (await app.get(url, as_=laptop)).json()
        assert third["replaced"] == ("Started here. Playback on your other screen (Safari on iPhone) was stopped: "
                                     "one account can play on 2 screens at once.")
        assert tv_start["session"] in vod._sessions and phone_start["session"] not in vod._sessions
        # The phone's player: its stream answers 404 as before (every app's "session ended" path), and says why.
        for path in ("index.m3u8", "seg00001.m4s", "stats"):
            gone = await app.get(f"/api/media/hls/{phone_start['session']}/{path}", as_=phone)
            assert gone.status_code == 404 and gone.headers["x-clearstream-stopped"] == "account", path
        # It starts again at once: the reason, which says what happened here.
        again = await app.get(url, as_=phone)
        assert again.status_code == 409
        assert again.json()["detail"].startswith("Your account is already playing on 2 other screens, as many as one "
                                                 "account can at once. Playback here stopped when one of them started;")
        # A session that simply ended (closed, reaped) says nothing more.
        await app.request("DELETE", f"/api/media/hls/{third['session']}", as_=laptop)
        ended = await app.get(f"/api/media/hls/{third['session']}/stats", as_=laptop)
        assert ended.status_code == 404 and "x-clearstream-stopped" not in ended.headers
        assert (await app.get(url, as_=phone)).status_code == 200, "a place is free again: the phone plays"

    try:
        on_app_loop(authed, scenario)
    finally:  # the sessions and the reaper belong to authed's loop: the screens' own shutdown must not wait on them
        vod._sessions.clear()
        vod._reaper = None
        for screen in (phone, tv, laptop):
            screen.__exit__(None, None, None)
