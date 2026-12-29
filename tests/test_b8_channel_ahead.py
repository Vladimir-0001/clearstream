"""Batch 8 (docs/CHANNELS.md "The next title, ready"): a channel's next title, started on the server shortly before
the current one ends (``/hls?channel=1&ahead=1``), uses only free room. It stops no stream (this screen's own
included), takes no run's place on /hls, never holds another screen's download-ahead, and is the first stream another
screen's start stops. It stays "ahead" until a player asks it for a fragment to play; the warm-up's one-byte probe is
not such an ask."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import channels, transcode, vod
from app.routers import media


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    channels.forget()
    yield
    channels.forget()
    for sid in [sid for sid in vod._sessions if sid.startswith("b8-")]:
        vod._sessions.pop(sid, None)
        vod._runs.pop(sid, None)


def _session(root: Path, name: str) -> vod.VodSession:
    bounds = tuple(float(x) for x in range(0, 601, 6))
    session = vod.VodSession(f"b8-{name}", root / f"{name}.mkv", {"copy_video": False, "duration": bounds[-1]}, 0,
                             root, bounds, 0.0, bounds[:-1], owner=name, account="acct-a")
    vod._sessions[session.id] = session
    return session


def test_an_ahead_start_never_stops_a_stream_not_even_its_own_screens() -> None:
    held = [("phone-s", "phone", 0.0, 0.0), ("tv-s", "tv", 1.0, 1.0)]
    channels.started("tv-s")  # the screen's channel stream playing now
    with channels.starting_channel(), channels.ahead_channel(), pytest.raises(transcode.AccountLimit):
        transcode.account_room("hls", "acct-a", "tv", held, 2)
    with channels.starting_channel():
        assert transcode.account_room("hls", "acct-a", "tv", held, 2) == "tv-s", "a normal channel start: as before"
    with channels.ahead_channel():
        assert transcode.account_room("hls", "acct-a", "tv", held[:1], 2) is None, "free room: it starts"


def test_another_screens_start_stops_the_ahead_title_first() -> None:
    channels.started("tv-s")
    channels.started("tv-next")
    channels.ahead_started("tv-next")
    held = [("laptop-s", "laptop", 0.0, 0.0), ("tv-s", "tv", 0.0, 0.0), ("tv-next", "tv", 0.0, 0.0)]
    assert transcode.choose_victim(held, transcode.PLAYING_SECONDS) == "tv-next"
    channels.ahead_ended("tv-next")
    assert transcode.choose_victim(held[:2], transcode.PLAYING_SECONDS) == "tv-s", "then a channel, then a film"


@pytest.mark.anyio
async def test_ahead_ends_at_the_first_fragment_played_not_at_the_warm_up_probe(anyio_backend, tmp_path: Path) -> None:
    s = _session(tmp_path, "next")
    channels.ahead_started(s.id)
    with pytest.raises(transcode.HlsSessionNotFound):
        await vod.file(s, "bogus", probe=True)
    assert channels.is_ahead(s.id), "the one-byte warm-up is not a play"
    with pytest.raises(transcode.HlsSessionNotFound):
        await vod.file(s, "bogus")
    assert not channels.is_ahead(s.id), "a player's ask: it is the playing stream now"


def test_an_ahead_title_holds_no_ones_download_ahead(tmp_path: Path) -> None:
    other = _session(tmp_path, "phone")
    other.served = vod.STARTED_FRAGMENTS
    nxt = _session(tmp_path, "next")
    assert vod.starting(other.id), "a fresh start holds greedy downloads (day 26)"
    channels.ahead_started(nxt.id)
    assert not vod.starting(other.id), "the ahead title does not"


@pytest.mark.anyio
async def test_an_ahead_title_takes_no_runs_room(anyio_backend, tmp_path: Path, monkeypatch) -> None:
    playing = _session(tmp_path, "phone")
    nxt = _session(tmp_path, "next")
    monkeypatch.setattr(vod, "_run_budget", lambda _root: 10)
    vod._runs[playing.id] = 10
    channels.ahead_started(nxt.id)
    stopped: list[str] = []

    async def stop_run(victim: vod.VodSession) -> None:
        stopped.append(victim.id)

    monkeypatch.setattr(vod, "_stop_run", stop_run)
    with pytest.raises(transcode.TranscodePending):
        await vod._reserve_run(nxt)
    assert not stopped and vod._runs.get(playing.id) == 10 and nxt.id not in vod._runs


def test_the_ahead_run_is_the_first_stopped_for_another_accounts_run(tmp_path: Path) -> None:
    """Round-1 review: _runs {account A's ahead: 10, account B's phone: 15}, a new run for account C needs 10: the ahead goes, not the
    phone B watches (the heaviest account's, as before, once nothing is ahead)."""
    nxt, phone, laptop = _session(tmp_path, "next"), _session(tmp_path, "phone"), _session(tmp_path, "laptop")
    phone.account, laptop.account = "acct-b", "acct-c"
    old = time.monotonic() - 1000
    for s in (nxt, phone):
        s.run = SimpleNamespace(proc=SimpleNamespace(returncode=None), began=old, high=10**6)
    vod._runs[nxt.id], vod._runs[phone.id] = 10, 15
    channels.ahead_started(nxt.id)
    assert vod._run_victim(laptop, 10) is nxt
    channels.ahead_ended(nxt.id)
    assert vod._run_victim(laptop, 10) is phone, "nothing ahead: as before"


COPY = {"video": {"codec": "h264", "width": 1920, "height": 1080}, "audio": "aac", "audio_streams": [],
        "copy_video": True, "copy_audio": True, "duration": 600.0, "width": 1920, "height": 1080}


@pytest.mark.anyio
@pytest.mark.usefixtures("fresh_playback")
async def test_at_the_session_cap_another_screens_ahead_title_gives_its_place(anyio_backend, tmp_path: Path,
                                                                             monkeypatch) -> None:
    """Round-1 review: an ahead title took the last of the native sessions and another account's Play got a 503 for
    60-75 s. Now it gives its place; another ahead start never takes it, and with none ahead the cap still refuses."""
    bounds = tuple(float(i * 6) for i in range(101))

    async def index(*_a: Any, **_k: Any) -> tuple[tuple[float, ...], tuple[float, ...]]:
        return bounds, bounds[:-1]

    monkeypatch.setattr(vod, "_index", index)
    monkeypatch.setattr(transcode, "MAX_HLS_SESSIONS", 2)
    root = tmp_path / "hls"
    playing = await vod.start(tmp_path / "1.mkv", COPY, 0.0, 0, root, owner="tv", media_id=1, account="acct-a")
    with channels.ahead_channel():
        nxt = await vod.start(tmp_path / "2.mkv", COPY, 0.0, 0, root, owner="tv", media_id=2, account="acct-a")
    channels.ahead_started(nxt.id)
    with channels.ahead_channel(), pytest.raises(transcode.TranscodeBusy):
        await vod.start(tmp_path / "3.mkv", COPY, 0.0, 0, root, owner="ipad", media_id=3, account="acct-b")
    assert set(vod._sessions) == {playing.id, nxt.id}, "an ahead start never takes an ahead's place"
    phone = await vod.start(tmp_path / "4.mkv", COPY, 0.0, 0, root, owner="phone", media_id=4, account="acct-b")
    assert nxt.closed and set(vod._sessions) == {playing.id, phone.id}, "B's Play: the ahead title gave its place"
    assert not channels.is_ahead(nxt.id)
    with pytest.raises(transcode.TranscodeBusy):
        await vod.start(tmp_path / "5.mkv", COPY, 0.0, 0, root, owner="laptop", media_id=5, account="acct-c")


def test_the_cap_check_with_the_table_update_takes_another_screens_ahead_only(tmp_path: Path, monkeypatch) -> None:
    """``_spare_or_busy``, the check taken with the table update (no await between): the same rule."""
    monkeypatch.setattr(transcode, "MAX_HLS_SESSIONS", 2)
    playing, nxt = _session(tmp_path, "tv"), _session(tmp_path, "tv-next")
    nxt.owner = "tv"
    channels.ahead_started(nxt.id)
    assert vod._spare_or_busy("phone", set(), None) is nxt
    with pytest.raises(transcode.TranscodeBusy):
        vod._spare_or_busy("tv", set(), None)  # the screen's own: it lets its own next title go itself
    with channels.ahead_channel(), pytest.raises(transcode.TranscodeBusy):
        vod._spare_or_busy("phone", set(), None)
    ipad = _session(tmp_path, "ipad")  # a third: the cap is hit even with a victim out
    with pytest.raises(transcode.TranscodeBusy):
        vod._spare_or_busy("phone", set(), nxt)  # the ahead is already this start's victim: not counted twice
    vod._sessions.pop(ipad.id)
    assert vod._spare_or_busy("phone", {playing.id}, None) is None, "room: nothing taken"


def test_the_route_marks_an_ahead_start_only_with_channel(authed: TestClient, fake_qbit, monkeypatch) -> None:
    authed.app.state.cs.indexer.scan()
    mid = int(authed.get("/api/media?kind=video").json()["items"][0]["id"])
    seen: list[bool] = []

    async def start(media_id: int, *_a: Any) -> dict[str, Any]:
        seen.append(channels.ahead())
        sid = f"s{len(seen)}"
        return {"session": sid, "playlist": f"/api/media/hls/{sid}/index.m3u8", "timeline": "vod", "start": 0.0}

    monkeypatch.setattr(media, "_hls_start", start)
    assert authed.get(f"/api/media/{mid}/hls", params={"channel": 1, "ahead": 1}).status_code == 200
    assert seen == [True] and channels.is_ahead("s1") and channels.is_channel("s1")
    assert authed.get(f"/api/media/{mid}/hls", params={"ahead": 1}).status_code == 200
    assert seen == [True, False] and not channels.is_ahead("s2"), "ahead means nothing off a channel"
    assert not channels.ahead(), "the mark ends with its start"
