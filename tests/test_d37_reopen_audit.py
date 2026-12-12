"""Day 37 audit of the ungraceful-reopen work (#494 backend, #496 web): docs/STREAMING.md "Day 37: reopen audit".

1. A parked event-HLS session whose player asks for fragments again (a lost POST …/back: the phone woke before its
   Wi-Fi) is not treated as parked: not paused, not first in line for reclaim, counted as watching.
"""

from __future__ import annotations

import asyncio
import signal
import time
from pathlib import Path

import pytest

from app import health, transcode
from tests.test_ungraceful_reopen_backend import ENCODE_INFO, _fake_conversion

pytestmark = pytest.mark.usefixtures("fresh_playback")


async def _parked_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **park: bool):
    procs = _fake_conversion(monkeypatch)
    monkeypatch.setattr(transcode, "MAX_HLS_SESSIONS", 1)
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 1)
    session = await transcode.start_hls(
        tmp_path / "a.mkv", ENCODE_INFO, 0.0, 0, tmp_path / "hls", 7, account="ellis", signin="phone"
    )
    if session.monitor is not None:  # ticks are driven by hand below
        session.monitor.cancel()
        with pytest.raises(asyncio.CancelledError):
            await session.monitor
    for i in range(3):
        (session.directory / f"seg{i:05d}.m4s").write_bytes(b"x")
    session.requested = 0
    assert transcode.park_hls(session.id, **park) is True
    return session, procs[0]


async def _one_tick(session: transcode.HlsSession, proc, monkeypatch: pytest.MonkeyPatch) -> None:
    real_sleep = asyncio.sleep

    async def stop_after_tick(_delay: float) -> None:
        proc.returncode = 0
        await real_sleep(0)

    monkeypatch.setattr(transcode.asyncio, "sleep", stop_after_tick)
    await transcode._monitor_hls(session, "a.mkv")
    monkeypatch.setattr(transcode.asyncio, "sleep", real_sleep)
    proc.returncode = None


@pytest.mark.anyio
async def test_a_parked_session_whose_player_asks_again_is_not_treated_as_parked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, proc = await _parked_session(tmp_path, monkeypatch)
    assert session.parked() and session.paused and proc.signals == [signal.SIGSTOP]
    # The phone woke before its Wi-Fi: POST …/back was lost, but the player plays on and asks for the next fragment.
    (session.directory / "seg00003.m4s").write_bytes(b"x")
    session.parked_at -= transcode.HLS_PARK_SETTLE_SECONDS + 1  # a few seconds later
    await transcode.hls_file(session.id, "seg00001.m4s")
    assert not session.parked(), "a session its player is fetching from is not parked (a lost /back left it parked)"
    assert health.busy() == "someone is watching", "a played session must count for health.busy()"
    with pytest.raises(transcode.TranscodeBusy):
        transcode._room_victim(encode=True, account="dad", signin="tv")
    await _one_tick(session, proc, monkeypatch)
    assert signal.SIGSTOP not in proc.signals[1:], "the monitor re-paused a session its player is fetching from"
    # The hold that keeps it for its page's return still stands (only POST …/back ends it).
    assert session.hold_until > time.monotonic()
    # Nothing more is asked for a while (iOS froze the page after all): parked again, the hold unchanged.
    session.live_ask -= transcode.HLS_PARK_LIVE_SECONDS + 1
    assert session.parked()


@pytest.mark.anyio
async def test_a_park_from_a_page_still_playing_out_of_sight_is_not_a_park_until_it_stops_asking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """iOS: the app goes to the background with the film playing (the client parks event sessions then, because iOS may
    freeze the page before its `pause`). The hold is taken, but the session plays on while its player asks."""
    session, proc = await _parked_session(tmp_path, monkeypatch, playing=True)
    assert session.hold_until > time.monotonic(), "the hold is taken (a frozen page still comes back to its session)"
    assert not session.parked() and not session.paused and proc.signals == []
    session.live_ask -= transcode.HLS_PARK_LIVE_SECONDS + 1  # it stopped asking: frozen after all
    assert session.parked()


@pytest.mark.anyio
async def test_a_paused_pages_buffer_ahead_right_after_its_park_keeps_it_parked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#508 review m1: a page that left paused still finishes its buffer-ahead for a moment; those fetches are not a
    player playing (they kept the session un-parked, unpaused and counted as watching for 20 s)."""
    session, proc = await _parked_session(tmp_path, monkeypatch)
    (session.directory / "seg00003.m4s").write_bytes(b"x")
    await transcode.hls_file(session.id, "seg00002.m4s")  # within HLS_PARK_SETTLE_SECONDS of the park
    assert session.parked(), "a paused page's buffer-ahead right after its park un-parked the session"
    assert health.busy() is None


# ----- also: a stale revive never retires the session actually playing (vod.revive)


@pytest.mark.anyio
async def test_a_stale_request_for_an_old_parked_session_never_retires_the_one_playing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same window parked film A's session, then plays a new one (it started over: the reopen). A late request
    for the old parked session (an old player's fragment, a probe from before) must not retire the one it plays now."""
    from app import vod
    from tests.test_ungraceful_reopen_backend import COPY_INFO, _fast_vod_index

    _fast_vod_index(monkeypatch)
    root = tmp_path / "hls"
    monkeypatch.setattr(transcode, "MAX_HLS_SESSIONS", 1)
    old = await vod.start(tmp_path / "a.mkv", COPY_INFO, 0.0, 0, root, owner="phone", media_id=10, account="ellis",
                          client_id="phone-app-1234")
    assert await vod.park(old.id) is True
    playing = await vod.start(tmp_path / "a.mkv", COPY_INFO, 300.0, 0, root, owner="phone", media_id=10,
                              account="ellis", client_id="phone-app-1234")
    playing.served, playing.last_fragment = 4, time.monotonic()  # its player has been fetching from it since
    assert vod.revive(old.id, account="ellis") is None, "a stale revive retired the session the window plays now"
    assert set(vod._sessions) == {playing.id} and not playing.closed
    await vod.stop(playing.id)
