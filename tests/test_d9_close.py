"""Day 9, graceful-close team (docs/STREAMING.md "Day 9: closing without saying goodbye").

The owner: "most errors come from a no graceful close". Of 381 4xx/5xx in the saved production logs nearly all were
404s for HLS sessions that no longer existed: the iPhone left the app without closing the film, its native-VOD session
was reaped after 180 s, and on coming back Apple's player asked for 24 fragments of the gone session in about 1 s.

1. A native-VOD session nobody asked anything of for ``vod.IDLE_SECONDS`` (75 s, was 180 s) is parked, not ended: its
   places (the account's screens, the server's sessions) and GPU session are freed at once, and the reaper parks it
   within a second of falling due (it slept 15 s between looks).
2. The player's next playlist, fragment or /stats request revives it under the same id: by its playback token (Apple's
   player, AirPlay) or for its own account (the page's probe). Never for another account, never by stopping another
   screen, and a ``low`` only with a GPU session free. Otherwise the 404 of an ended session, as before.
3. ``POST /api/media/hls/{id}/park``: the page says it left with the film paused (CSRF, the account's own session).
4. Any /stats ask of the account's own session counts as its player being there (not only ``?playing=1``).
5. A fragment request whose session ends under it answers 404 (it said 500 "No response returned": the two 500s of
   2026-11-21 on the owner's iPhone, init00001.mp4, each 9 ms before that player's DELETE).
"""

from __future__ import annotations

import asyncio
import secrets
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import transcode, vod
from tests.test_accounts import create, member
from tests.test_transcode import mkv_client  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")
URL = "/api/media/{mid}/hls?native_vod=true&force=true"


def _parked() -> dict:
    return vars(vod).setdefault("_parked", {})  # on-head.sh runs these on the code before day 9 too


def _session(root: Path, *, account: str = "ellis", owner: str = "phone", info: dict | None = None) -> vod.VodSession:
    session = vod.VodSession(secrets.token_hex(12), root / "film.mkv", info or {"copy_video": False}, 0, root,
                             (0.0, 6.0, 12.0, 18.0), 0.0, (0.0, 6.0, 12.0), owner=owner, account=account)
    vod._sessions[session.id] = session
    return session


def _cleanup() -> None:
    # Each TestClient runs its own event loop: shutting the app down must not wait on another loop's reaper.
    vod._sessions.clear()
    _parked().clear()
    vod._reaper = None


# ----- 1. parked after IDLE_SECONDS of silence, within a second of it


@pytest.mark.anyio
async def test_a_silent_session_is_parked_within_a_second_and_frees_its_place(anyio_backend, tmp_path: Path) -> None:
    assert vod.IDLE_SECONDS <= 90, "a silent screen holds its place and GPU session no longer than a minute and a half"
    silent = _session(tmp_path)
    silent.last_access = time.monotonic() - vod.IDLE_SECONDS - 1
    heard = _session(tmp_path, owner="tv")  # asked a moment ago: kept
    await asyncio.wait_for(_one_look(), 3)  # it used to sleep 15 s before its first look
    assert silent.id not in vod._sessions, "the silent phone no longer holds one of the account's places"
    assert silent.id in _parked(), "parked, not forgotten: its player's next request revives it"
    assert heard.id in vod._sessions
    _cleanup()


async def _one_look() -> None:
    """The reaper until it has looked once (it runs while sessions are open)."""
    silent = [s for s in vod._sessions.values() if time.monotonic() - s.last_access > vod.IDLE_SECONDS]
    task = asyncio.create_task(vod._reap())
    try:
        for _ in range(500):
            # Parked, not only out of the table or mid-teardown: day-10 PT-32 files the session into ``_parked``
            # with ``expires = _PARKING`` (-1.0) BEFORE ``await _end(session)`` and deletes it on ``CancelledError``.
            # Wait for ``expires > 0`` (``park`` finished ``_end``) before cancelling ``_reap()`` (CI Turbo Slice 1).
            if all((p := _parked().get(s.id)) is not None and p.expires > 0 for s in silent):
                break
            await asyncio.sleep(0.02)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.anyio
async def test_a_parked_low_gives_its_gpu_session_back(anyio_backend, tmp_path: Path, monkeypatch) -> None:
    released = []
    hold = type("Hold", (), {"live": True, "release": lambda self: released.append(1)})()
    low = _session(tmp_path, info={"copy_video": True, transcode.GPU_ONLY: True})
    transcode._gpu_holds[low.id] = hold
    assert await vod.park(low.id) is True
    assert released == [1] and low.id not in transcode._gpu_holds, "a family member's Lower is no longer refused"
    # Revived only with a GPU session free again (a low never runs on the CPU).
    monkeypatch.setattr(transcode, "hold_encode", lambda _sid: None)
    assert vod.revive(low.id, token=low.token) is None
    assert low.id in _parked(), "still parked: a later request may find the GPU free"
    monkeypatch.setattr(transcode, "hold_encode", lambda sid: transcode._gpu_holds.setdefault(sid, hold))
    back = vod.revive(low.id, token=low.token)
    assert back is not None and back.id == low.id and low.id in transcode._gpu_holds
    _cleanup()


@pytest.mark.anyio
async def test_revival_never_stops_another_screen_and_never_serves_another_account(anyio_backend,
                                                                                   tmp_path: Path) -> None:
    phone = _session(tmp_path, owner="phone")
    await vod.park(phone.id)
    tv, laptop = _session(tmp_path, owner="tv"), _session(tmp_path, owner="laptop")  # the account's two places
    assert vod.revive(phone.id, token=phone.token) is None, "no room without stopping the TV or the laptop"
    assert tv.id in vod._sessions and laptop.id in vod._sessions
    await vod.stop(laptop.id)
    assert vod.revive(phone.id, account="dad") is None, "another account's request revives nothing"
    assert vod.revive(phone.id, token="not-its-token") is None
    back = vod.revive(phone.id, account="ellis")
    assert back is not None and back.token == phone.token and back.start == phone.start and not back.closed
    assert vod.get(phone.id) is back and phone.id not in _parked()
    _cleanup()


@pytest.mark.anyio
async def test_a_stopped_or_signed_out_session_is_never_revived(anyio_backend, tmp_path: Path) -> None:
    gone = _session(tmp_path)
    await vod.park(gone.id)
    await vod.stop(gone.id)  # its player's DELETE: closed for good
    assert vod.revive(gone.id, account="ellis") is None
    out = _session(tmp_path, owner="tablet")
    await vod.park(out.id)
    vod.revoke({"tablet"})  # signed out
    assert vod.revive(out.id, token=out.token) is None and vod.revive(out.id, account="ellis") is None
    _cleanup()


# ----- 2-4. the routes: revived by token or account, park, /stats heard


def test_a_parked_session_is_revived_by_its_players_next_request(mkv_client) -> None:  # noqa: F811
    authed, mid = mkv_client
    try:
        body = authed.get(URL.format(mid=mid)).json()
        sid, playlist = body["session"], body["playlist"]
        assert authed.post(f"/api/media/hls/{sid}/park").status_code == 204
        assert vod.get(sid) is None, "parked: its place is free"
        # Apple's player (or an AirPlay receiver, with no sign-in) asks for its playlist again: the same session.
        receiver = TestClient(authed.app)
        got = receiver.get(playlist)
        assert got.status_code == 200, got.text
        assert vod.get(sid) is not None and b"#EXT-X-ENDLIST" in got.content
        # Parked again (silent); the page's own /stats probe, signed in, revives it too.
        assert authed.post(f"/api/media/hls/{sid}/park").status_code == 204
        assert authed.get(f"/api/media/hls/{sid}/stats").status_code == 200
        assert vod.get(sid) is not None
    finally:
        _cleanup()


def test_park_is_a_csrf_write_of_the_accounts_own_session(mkv_client) -> None:  # noqa: F811
    authed, mid = mkv_client
    create(authed)
    rowan = member(authed)
    try:
        sid = authed.get(URL.format(mid=mid)).json()["session"]
        # Day 10 (tests/test_d10_server.py): another account's id answers 404, as an unknown one.
        assert rowan.post(f"/api/media/hls/{sid}/park").status_code == 404
        assert vod.get(sid) is not None, "another account's id: left as it is"
        assert rowan.get(f"/api/media/hls/{sid}/stats").status_code == 404
        assert authed.post(f"/api/media/hls/{sid}/park", headers={"X-CSRF-Token": "x"}).status_code == 403
        assert vod.get(sid) is not None
        assert authed.post(f"/api/media/hls/{sid}/park").status_code == 204 and vod.get(sid) is None
        assert rowan.get(f"/api/media/hls/{sid}/stats").status_code == 404, "never revived for another account"
        assert rowan.get(f"/api/media/hls/{sid}/index.m3u8").status_code == 404
        assert vod.get(sid) is None
    finally:
        _cleanup()
        rowan.__exit__(None, None, None)


def test_any_stats_ask_of_the_accounts_own_session_is_its_player_being_there(mkv_client) -> None:  # noqa: F811
    authed, mid = mkv_client
    try:
        sid = authed.get(URL.format(mid=mid)).json()["session"]
        vod._sessions[sid].last_access -= 60
        assert authed.get(f"/api/media/hls/{sid}/stats").status_code == 200
        assert time.monotonic() - vod._sessions[sid].last_access < 5, "Apple's player on a full buffer: still heard"
    finally:
        _cleanup()


# ----- 5. a fragment whose session ends under it: 404, not 500


@pytest.mark.anyio
async def test_a_fragment_asked_for_while_its_session_stops_answers_404(anyio_backend, tmp_path: Path,
                                                                     monkeypatch) -> None:
    started = asyncio.Event()

    async def slow(_session, _index):
        started.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(vod, "_generate", slow)
    session = _session(tmp_path)
    ask = asyncio.create_task(vod.file(session, "init00001.mp4"))
    await asyncio.wait_for(started.wait(), 2)
    await vod.stop(session.id)  # the player's DELETE, 9 ms after it asked (the owner's iPhone, 2026-11-21)
    with pytest.raises(transcode.HlsSessionNotFound):
        await asyncio.wait_for(ask, 2)
    _cleanup()
