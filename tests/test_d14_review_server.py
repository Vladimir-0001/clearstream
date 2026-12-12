"""Day-14 review fixes, server (docs/STREAMING.md "Day 14: server", "Review fixes").

1. P2 ``end_kept``: after WARM_KEEP_SECONDS only the new session's presence was checked, so a switch dropped on a
   flaky link (its DELETE lost) stopped the kept session, the one playing. Now the kept session goes only once the new
   one served a fragment, later than the kept one did (event HLS ``requested``/``last_fragment``, native VOD
   ``served``/``last_fragment``).
2. P2 ``warm_keep``: every session of the screen and film was kept outside the account's count, so a chain of warm
   starts filled the server. Now one, the one the screen fetched from last (``warm_pick``).
3. P3: a warm start on a full server stopped another account's session so this screen could keep its own old one.
4. P3: a native-VOD run restarted after ``_run_victim`` took it, or after a revival, used the account's encoder starts.
"""

from __future__ import annotations

import asyncio
import math
import time
from pathlib import Path
from typing import Any

import pytest

from app import transcode, vod
from tests.test_d8_server import _held, fake_hls  # noqa: F401 - shared fixture
from tests.test_d11_vod_runs import _session, _stop, runs  # noqa: F401 - shared fixture
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")


def _bound(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    monkeypatch.setattr(transcode, "WARM_KEEP_SECONDS", seconds)


def _until(check: Any, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return bool(check())


def _playing(client: Any, mid: int) -> tuple[str, str]:
    """This screen's event session, played (a segment fetched), and the account's TV: its two streams."""
    mine = client.get(f"/api/media/{mid}/hls").json()["session"]
    assert client.get(f"/api/media/hls/{mine}/seg00000.m4s").status_code == 200
    account = transcode._hls[mine].account
    _held(account, "the-tv", encoding=False)
    return mine, account


def _warm(client: Any, mid: int, start: int = 60) -> Any:
    return client.get(f"/api/media/{mid}/hls", params={"start": start, "warm": "true"})


# ----- 1. the kept session ends only once the new one took over


@pytest.mark.anyio
@pytest.mark.parametrize(("new", "old", "stopped"), [
    (-math.inf, 5.0, False),  # the new session never played: the switch was dropped (its DELETE lost)
    (None, 5.0, False),  # the new session is gone: dropped
    (6.0, 5.0, True),  # played after the old one: the switch came (the old one's DELETE lost)
    (6.0, 7.0, False),  # the old one fetched from after the new one: it still plays (a VOD probe, then a drop)
    (6.0, -math.inf, True),  # the old one never played
    (6.0, None, False),  # the old one ended already (the switch's DELETE)
])
async def test_end_kept_stops_the_old_session_only_once_the_new_one_took_over(
        anyio_backend, monkeypatch: pytest.MonkeyPatch, new: float | None, old: float | None, stopped: bool) -> None:
    _bound(monkeypatch, 0.05)
    heard = {"new": new, "old": old}
    ended: list[str] = []

    async def stop(session_id: str) -> None:
        ended.append(session_id)

    transcode.end_kept(["old"], "new", heard.get, stop)
    await asyncio.wait_for(transcode._warm_ends["new"], 3)  # the bound has passed
    await asyncio.sleep(0)  # its done callback
    assert "new" not in transcode._warm_ends
    # Day 15 (PT-47, tests/test_d15_security.py): when the old one stays, the bound may end the new one instead.
    assert ("old" in ended) == stopped, "before: stopped whenever the new session was still there"


def test_a_dropped_switch_whose_delete_was_lost_leaves_the_old_stream_playing(
        mkv_client, fake_hls, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    client, mid = mkv_client
    _bound(monkeypatch, 0.3)
    mine, _account = _playing(client, mid)
    new = _warm(client, mid).json()["session"]
    # The player dropped the switch (a seek during the fill); its DELETE of the new session never arrived.
    assert _until(lambda: new not in transcode._warm_ends), "the bound has passed"
    assert mine in transcode._hls, "before: the playing stream was stopped at the bound (404, then a recover)"
    assert new not in transcode._hls, "day 15 (PT-47): the bound ends the unplayed new session (was: the reaper)"


def test_an_old_stream_fetched_from_after_the_new_one_plays_on(
        mkv_client, fake_hls, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    client, mid = mkv_client
    _bound(monkeypatch, 1.0)
    mine, _account = _playing(client, mid)
    new = _warm(client, mid).json()["session"]
    assert client.get(f"/api/media/hls/{new}/seg00000.m4s").status_code == 200  # filled, then dropped
    time.sleep(0.02)
    assert client.get(f"/api/media/hls/{mine}/seg00001.m4s").status_code == 200  # the film plays on the old one
    assert _until(lambda: new not in transcode._warm_ends), "the bound has passed"
    assert mine in transcode._hls


# ----- 2. one session kept, whatever came before


def test_a_chain_of_warm_starts_keeps_one_session_outside_the_count(
        mkv_client, fake_hls, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """Six switches in a row whose new sessions were never played (each dropped for the next). Before, every one was
    kept beside the others: 8 sessions for an account of 2 streams, and the server's 12 places in about 6 s."""
    client, mid = mkv_client
    _bound(monkeypatch, 60.0)
    mine, account = _playing(client, mid)
    for n in range(6):
        r = _warm(client, mid, 60 + 10 * n)
        assert r.status_code == 200, r.text
    held = [s.id for s in transcode._hls.values() if s.account == account]
    assert len(held) == transcode.ACCOUNT_STREAMS + 1, held
    assert mine in transcode._hls and "the-tv" in {transcode._hls[sid].signin for sid in held}, "what plays stays"


def test_warm_keeps_the_session_this_screen_fetched_from_last() -> None:
    played = _held("rowan", "phone", encoding=False)
    played.media_id, played.requested = 7, 3
    unplayed = transcode.HlsSession("rowan-phone-2", 7, played.directory, played.process,  # type: ignore[arg-type]
                                    account="rowan", signin="phone")
    transcode._hls[unplayed.id] = unplayed  # a newer session (an earlier switch's), never fetched from
    assert transcode.warm_keep("rowan", "phone", 7) == {played.id}
    unplayed.requested, unplayed.last_fragment = 0, played.last_fragment + 1  # the switch came: it plays now
    assert transcode.warm_keep("rowan", "phone", 7) == {unplayed.id}


def test_a_warm_native_vod_start_keeps_one_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    playing = _session(tmp_path, "ellis", "phone")
    earlier = _session(tmp_path, "ellis", "phone-b")  # another start of this screen and film (owner set below)
    earlier.owner, earlier.id = "phone", "ellis-phone-earlier"
    vod._sessions.pop("ellis-phone-b")
    vod._sessions[earlier.id] = earlier
    playing.media_id = earlier.media_id = 7
    playing.served, playing.last_fragment = 4, time.monotonic()
    kept: list[frozenset[str]] = []

    async def fake_start(path: Path, info: dict[str, Any], start_at: float, audio: int, root: Path,
                         stamp: tuple[int, float] | None, owner: str = "", account: str = "",
                         key: int | None = None, keep: frozenset[str] = frozenset(),
                         all_audio: bool = False, *, media_id: int | None = None,
                         client_id: str = "", warm: bool = False) -> vod.VodSession:
        kept.append(keep)
        return playing

    monkeypatch.setattr(vod, "_start", fake_start)
    asyncio.run(vod.start(playing.path, playing.info, 60.0, 0, tmp_path, owner="phone", media_id=7, account="ellis",
                          warm=True))
    assert kept == [frozenset({playing.id})], "before: both sessions of this screen and film were kept"


# ----- 3. a warm start never stops another account's session


def test_a_warm_switch_on_a_full_server_never_stops_another_account_s_session(
        mkv_client, fake_hls, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "MAX_HLS_SESSIONS", 3)
    mine, account = _playing(client, mid)
    other = _held("marlo", "tv", encoding=False, playing=False)  # idle: a start may stop it for its place
    r = _warm(client, mid)
    assert r.status_code == 200, r.text
    assert other.id in transcode._hls, "before: stopped so this screen could keep its own old stream 20 s"
    assert mine not in transcode._hls and r.json()["session"] in transcode._hls, "as without warm: its own goes"
    assert "the-tv" in {s.signin for s in transcode._hls.values()}


# ----- 4. restarts the server caused use none of the account's encoder starts


def _spent(calls: list[int]) -> Any:
    def budget() -> int:  # another screen of the account has just used its 40 starts
        calls.append(1)
        return 7
    return budget


@pytest.mark.anyio
async def test_a_run_taken_for_another_screen_restarts_without_the_budget(
        anyio_backend, tmp_path: Path, runs) -> None:  # noqa: F811
    screens = [_session(tmp_path, a, "tv", copy=True) for a in ("mallory", "ellis", "dad")]
    calls: list[int] = []
    try:
        for s in screens:
            await vod._start_run(s, 0)
        playing = screens[0]
        assert playing.run is None, "its run was taken for dad's (three 4K copies don't fit)"
        playing.budget = _spent(calls)
        await vod._start_run(playing, 1)  # its player's next fragment
        assert playing.run is not None and calls == [], "before: StartLimited, the film waited up to 10 s"
        assert screens[1].resume == "evicted", "the run it took restarts free in turn"
        with pytest.raises(vod.StartLimited):  # once: a seek after that is a start like any other
            await vod._start_run(playing, 50)
        assert calls == [1]
    finally:
        await _stop(*screens)


@pytest.mark.anyio
async def test_a_revived_session_s_run_is_free_once_per_window(anyio_backend, tmp_path: Path, runs) -> None:  # noqa: F811
    s = _session(tmp_path, "ellis", "tv")
    calls: list[int] = []
    try:
        await vod._start_run(s, 0)
        s.budget = _spent(calls)
        assert await vod.park(s.id)
        revived = vod.revive(s.id, account="ellis")
        assert revived is not None
        await vod._start_run(revived, 3)
        assert revived.run is not None and calls == [], "before: the paused film's Play waited on Retry-After"
        assert await vod.park(revived.id)  # a park and revive loop: the next revival within the window is charged
        again = vod.revive(s.id, account="ellis")
        assert again is not None
        with pytest.raises(vod.StartLimited):
            await vod._start_run(again, 5)
        assert calls == [1]
    finally:
        await vod.stop(s.id)
