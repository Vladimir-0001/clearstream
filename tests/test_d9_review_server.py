"""Day 9 review fixes, server (docs/STREAMING.md "Day 9 review fixes (server)").

1. A native-VOD session whose fragment is still being made (a slow encoder start, a disk stall) neither wakes the
   reaper every 50 ms nor is parked the moment that fragment arrives: the answer refreshes ``last_access``.
2. A cookie request reviving a parked session reads no sign-in from SQLite on the event loop: ``hls_file`` revives
   for the account ``_hls_access`` checked (a worker thread, or its 30 s trust).
3. A paused native-VOD ``low`` (optional: its film plays as the copy) gives its GPU session back for a re-encode
   another screen needs, instead of that screen's 503.
4. The middleware's playback-token checks (the rate limiter's budget, the same-site guard) know parked sessions too.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from pathlib import Path

import pytest
from starlette.requests import Request

from app import middleware, transcode, vod
from tests.test_transcode import mkv_client  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")
URL = "/api/media/{mid}/hls?native_vod=true&force=true"


def _session(root: Path, *, account: str = "ellis", owner: str = "phone", info: dict | None = None) -> vod.VodSession:
    session = vod.VodSession(secrets.token_hex(12), root / "film.mkv", info or {"copy_video": False}, 0, root,
                             (0.0, 6.0, 12.0, 18.0), 0.0, (0.0, 6.0, 12.0), owner=owner, account=account)
    vod._sessions[session.id] = session
    return session


def _cleanup() -> None:
    vod._sessions.clear()
    vod._parked.clear()
    vod._reaper = None


class _Hold:
    """A GPU session held (``gpu.Hold``'s shape)."""

    def __init__(self) -> None:
        self.live, self.released = True, 0

    def release(self) -> None:
        self.live, self.released = False, self.released + 1


# ----- 1. a pending fragment: no reaper spin, and not parked on arrival


@pytest.mark.anyio
async def test_a_slow_fragment_neither_spins_the_reaper_nor_parks_its_session_when_it_comes(
        anyio_backend, tmp_path: Path, monkeypatch) -> None:
    made = asyncio.Event()

    async def slow(_session, _index):
        await made.wait()  # the encoder, 80 s into a disk stall
        return b"init", b"media"

    monkeypatch.setattr(vod, "_generate", slow)
    real_sleep, sleeps = asyncio.sleep, []

    async def counting(seconds, *a, **k):
        sleeps.append(seconds)
        return await real_sleep(seconds, *a, **k)

    session = _session(tmp_path)
    ask = asyncio.create_task(vod.file(session, "seg00001.m4s"))
    await real_sleep(0)
    assert session.pending, "the fragment is being made"
    session.last_access -= vod.IDLE_SECONDS + 5  # it was asked for 80 s ago
    monkeypatch.setattr(asyncio, "sleep", counting)
    reaper = asyncio.create_task(vod._reap())
    try:
        await real_sleep(1.0)
        assert len(sleeps) <= 2, f"the reaper woke {len(sleeps)} times in 1 s (every 50 ms before)"
        made.set()  # the fragment comes: the player gets its answer
        assert await asyncio.wait_for(ask, 2) == b"media"
        await real_sleep(0.3)
        assert session.id in vod._sessions and session.id not in vod._parked, "parked under the answer it just got"
        assert time.monotonic() - session.last_access < 1, "its answer is the session being heard"
    finally:
        reaper.cancel()
        await asyncio.gather(reaper, return_exceptions=True)
        _cleanup()


@pytest.mark.anyio
async def test_a_silent_session_with_nothing_pending_is_still_parked(anyio_backend, tmp_path: Path) -> None:
    silent = _session(tmp_path)
    silent.last_access = time.monotonic() - vod.IDLE_SECONDS - 1
    reaper = asyncio.create_task(vod._reap())
    try:
        for _ in range(100):
            if silent.id in vod._parked:
                break
            await asyncio.sleep(0.02)
        assert silent.id in vod._parked and silent.id not in vod._sessions
    finally:
        reaper.cancel()
        await asyncio.gather(reaper, return_exceptions=True)
        _cleanup()


# ----- 2. reviving by cookie reads no sign-in on the event loop


def test_a_cookie_request_reviving_a_parked_session_reads_no_sign_in_on_the_event_loop(mkv_client,  # noqa: F811
                                                                                       monkeypatch) -> None:
    client, mid = mkv_client
    auth = client.app.state.cs.auth  # type: ignore[attr-defined]
    on_loop, real = [], auth.get_session

    def get_session(*a, **k):
        try:
            asyncio.get_running_loop()
            on_loop.append(1)  # a SQLite read on the loop: every stream waits for it in a disk stall
        except RuntimeError:
            pass  # a worker thread
        return real(*a, **k)

    monkeypatch.setattr(auth, "get_session", get_session)
    try:
        sid = client.get(URL.format(mid=mid)).json()["session"]
        assert client.post(f"/api/media/hls/{sid}/park").status_code == 204 and vod.get(sid) is None
        on_loop.clear()
        got = client.get(f"/api/media/hls/{sid}/index.m3u8")  # the page's probe: cookie only, no playback token
        assert got.status_code == 200, got.text
        assert vod.get(sid) is not None, "revived for its own account"
        assert on_loop == [], "the sign-in was read on the event loop"
    finally:
        _cleanup()


def test_a_cookie_request_of_another_account_still_revives_nothing(mkv_client) -> None:  # noqa: F811
    from tests.test_accounts import create, member

    client, mid = mkv_client
    create(client)
    rowan = member(client)
    try:
        sid = client.get(URL.format(mid=mid)).json()["session"]
        assert client.post(f"/api/media/hls/{sid}/park").status_code == 204
        assert rowan.get(f"/api/media/hls/{sid}/index.m3u8").status_code == 404
        assert rowan.get(f"/api/media/hls/{sid}/index.m3u8").status_code == 404, "its 30 s trust: still his account"
        assert vod.get(sid) is None and sid in vod._parked
    finally:
        _cleanup()
        rowan.__exit__(None, None, None)


# ----- 3. a paused native-VOD low gives its GPU session back for a needed re-encode


@pytest.mark.anyio
async def test_a_paused_native_low_is_parked_for_a_re_encode_another_screen_needs(anyio_backend, tmp_path: Path,
                                                                                 monkeypatch) -> None:
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)
    low = {"copy_video": True, transcode.GPU_ONLY: True}
    paused, watching = _session(tmp_path, info=low), _session(tmp_path, owner="tablet", info=low)
    holds = {paused.id: _Hold(), watching.id: _Hold()}
    transcode._gpu_holds.update(holds)
    paused.last_fragment = time.monotonic() - vod.PLAYING_SECONDS - 5  # its page's /stats keeps it heard
    try:
        sessions = transcode.MAX_HLS_SESSIONS
        monkeypatch.setattr(transcode, "MAX_HLS_SESSIONS", 0)  # no event session free: parking a low frees none
        with pytest.raises(transcode.TranscodeBusy):
            transcode._room_victim(encode=True, account="dad", signin="tv")
        monkeypatch.setattr(transcode, "MAX_HLS_SESSIONS", sessions)
        victim = transcode._room_victim(encode=True, account="dad", signin="tv")
        assert victim is not None and victim[0] is paused and victim[1] is False, "before: TranscodeBusy (503)"
        assert transcode.encode_fits("dad", "tv"), "the TV's low or conversion fits too"
        await transcode._make_room(encode=True, account="dad", signin="tv")
        assert paused.id in vod._parked and holds[paused.id].released == 1, "its GPU session is free for the TV"
        assert watching.id in vod._sessions and holds[watching.id].live, "a phone watching keeps its low"
        assert transcode._room_victim(encode=True, account="dad", signin="tv") is None
        # Every low played: nothing is parked. Day 19 (PT-64, tests/test_d19_server2.py): a watched one is stepped
        # down to the copy for the re-encode (was 503), never for another low.
        transcode._gpu_holds["other"] = _Hold()
        assert transcode._room_victim(encode=True, account="dad", signin="tv") == (watching, transcode.LOW_STEP)
        with pytest.raises(transcode.TranscodeBusy):
            transcode._room_victim(encode=True, account="dad", signin="tv", optional=True)
        assert transcode._room_victim(encode=False, account="dad", signin="tv") is None, "a copy still starts"
    finally:
        _cleanup()


# ----- 4. the middleware's token checks know parked sessions


@pytest.mark.anyio
async def test_the_middleware_token_checks_know_a_parked_session(anyio_backend, tmp_path: Path) -> None:
    session = _session(tmp_path)
    assert await vod.park(session.id) and vod.get(session.id) is None
    path = f"/api/media/hls/{session.id}/index.m3u8"
    query = f"playback_token={session.token}".encode()
    try:
        assert middleware._plays_with_token({"method": "GET", "path": path, "query_string": query}), "the same-site guard's"
        request = Request({"type": "http", "method": "GET", "path": path, "query_string": query, "headers": []})
        assert middleware._known_credential(request, object(), session.token), "the rate limiter's own budget"
        wrong = Request({"type": "http", "method": "GET", "path": path, "query_string": b"playback_token=x",
                         "headers": []})
        assert not middleware._known_credential(wrong, object(), "x")
        assert not middleware._plays_with_token({"method": "GET", "path": path,
                                                  "query_string": b"playback_token=x"})
    finally:
        _cleanup()
