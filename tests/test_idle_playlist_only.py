"""12-28: a frozen page's player lets go (docs/STREAMING.md "12-28: a frozen page's player lets go").

iOS froze a Home Screen app's page with its film playing; Apple's own player read the event playlist every 31 s for
14 minutes (it would have gone all night), with no fragment, no /stats and the picture still. Every read refreshed
``last_access``, so the session held the hand-over to qBittorrent, the warm-ups' yield and a slot. Now a bare playlist
read keeps a session only ``HLS_PLAYLIST_ONLY_SECONDS`` past its last sign of life (``heard_at``), when its client
said at the start that it keeps a real pause alive itself (``keep=1``); every other client (the Android TV and Roku apps,
installed older versions) gets ``HLS_PLAYLIST_ONLY_OTHER_SECONDS``.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from app import transcode
from tests.test_d13_server import gpu_on, hls_runs  # noqa: F401 - shared fixtures
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

ONLY = transcode.HLS_PLAYLIST_ONLY_SECONDS
OTHER = transcode.HLS_PLAYLIST_ONLY_OTHER_SECONDS


def _event(directory: Path, account: str = "ellis", sid: str = "e1", *, keeps: bool = True) -> transcode.HlsSession:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "index.m3u8").write_text("#EXTM3U\n#EXT-X-PLAYLIST-TYPE:EVENT\n#EXT-X-MAP:URI=\"init.mp4\"\n#EXTINF:6.0,\nseg00000.m4s\n")
    for i in range(3):
        (directory / f"seg{i:05d}.m4s").write_bytes(b"x")
    (directory / "init.mp4").write_bytes(b"x")
    proc = type("P", (), {"returncode": None, "encoder": "libx264", "stage": "decode"})()
    session = transcode.HlsSession(sid, 1, directory, proc, account=account, requested=0)
    session.keeps = keeps
    transcode._hls[session.id] = session
    return session


def _ms_ago(at: float) -> int:
    """Whole milliseconds since ``at`` (docs/CI.md "The timing lint"); negative for a time still to come."""
    return round((time.monotonic() - at) * 1000)


def _age(session: transcode.HlsSession, seconds: float) -> None:
    """``seconds`` of nothing: its last sign of life and its last request that long ago."""
    session.heard_at -= seconds
    session.last_access -= seconds


@pytest.mark.anyio
async def test_playlist_reads_alone_stop_keeping_a_session_after_the_cap(tmp_path: Path) -> None:
    session = _event(tmp_path / "e1")
    try:
        # A slow line or Apple's player between fragments: playlist reads within the cap keep it (as before).
        _age(session, ONLY - 30)
        await transcode.hls_file(session.id, "index.m3u8")
        assert _ms_ago(session.last_access) < 1000
        # The frozen page: past the cap, a playlist read keeps nothing, so every 60 s rule sees it idle and the reaper
        # ends it 75 s on.
        _age(session, 40)
        before = session.last_access
        await transcode.hls_file(session.id, "index.m3u8")
        assert session.last_access == before
        _age(session, transcode.HLS_IDLE_SECONDS + 1)
        await transcode.hls_file(session.id, "index.m3u8")
        assert _ms_ago(session.ends_at()) > 0, "the reaper ends it although its playlist is still read"
    finally:
        transcode._hls.pop(session.id, None)


@pytest.mark.anyio
@pytest.mark.parametrize("name", ["seg00001.m4s", "init.mp4"])
async def test_a_fragment_or_the_init_section_is_a_sign_of_life(tmp_path: Path, name: str) -> None:
    session = _event(tmp_path / "e1")
    try:
        _age(session, ONLY + 100)
        await transcode.hls_file(session.id, name)
        assert _ms_ago(session.heard_at) < 1000 and _ms_ago(session.last_access) < 1000
        await transcode.hls_file(session.id, "index.m3u8")  # the next playlist reads keep it again
        assert _ms_ago(session.last_access) < 1000
    finally:
        transcode._hls.pop(session.id, None)


@pytest.mark.anyio
async def test_the_pages_own_marked_read_keeps_a_real_pause_of_ten_minutes(tmp_path: Path) -> None:
    session = _event(tmp_path / "e1")
    try:
        for _ in range(20):  # 10 minutes of the paused page's 30 s probe
            _age(session, 30)
            await transcode.hls_file(session.id, "index.m3u8", kept=True)
        assert _ms_ago(session.last_access) < 1000
        assert _ms_ago(session.ends_at()) < -60_000
    finally:
        transcode._hls.pop(session.id, None)


@pytest.mark.anyio
async def test_a_park_is_a_sign_of_life_and_its_hold_still_stands(tmp_path: Path) -> None:
    session = _event(tmp_path / "e1")
    try:
        _age(session, ONLY + 100)
        assert transcode.park_hls(session.id) is True
        assert _ms_ago(session.heard_at) < 1000
        # Ten minutes of bare playlist reads under the hold: the hold, not the reads, keeps it till its end.
        _age(session, ONLY + 100)
        await transcode.hls_file(session.id, "index.m3u8")
        assert session.ends_at() >= session.hold_until and _ms_ago(session.hold_until) < 0
        transcode.unpark_hls(session.id)
        assert _ms_ago(session.heard_at) < 1000, "the page's back is a sign of life"
    finally:
        transcode._hls.pop(session.id, None)


def test_route_stats_and_the_keep_header_are_signs_of_life_a_bare_read_isnt(authed, tmp_path: Path) -> None:
    account = authed.app.state.cs.settings.admin_username
    session = _event(tmp_path / "e1", account=account)
    try:
        _age(session, ONLY + 100)
        got = authed.get("/api/media/hls/e1/index.m3u8")
        assert got.status_code == 200, got.text
        assert _ms_ago(session.last_access) > ONLY * 1000, "Apple's player's bare read keeps nothing"
        assert authed.get("/api/media/hls/e1/index.m3u8", headers={"X-Clearstream-Keep": "1"}).status_code == 200
        assert _ms_ago(session.heard_at) < 1000, "the page's marked probe"
        _age(session, ONLY + 100)
        assert authed.get("/api/media/hls/e1/stats").status_code == 200  # a paused TV's keep (no playing=1)
        assert _ms_ago(session.heard_at) < 1000 and _ms_ago(session.last_access) < 1000
    finally:
        transcode._hls.pop(session.id, None)


@pytest.mark.anyio
async def test_an_app_that_never_said_keep_keeps_a_long_pause_and_an_all_night_ghost_still_ends(tmp_path: Path) -> None:
    # The Android TV or Roku app (or an installed older version) paused on a film still converting: no /stats while
    # paused, only its player reloading the growing playlist. 20 minutes of that keep the session as before.
    session = _event(tmp_path / "e1", keeps=False)
    try:
        for _ in range(40):
            _age(session, 30)
            await transcode.hls_file(session.id, "index.m3u8")
        assert _ms_ago(session.last_access) < 1000, "a 20-minute pause keeps its session"
        _age(session, OTHER - 20 * 60 + 40)  # past the 30 minutes: the next reads keep nothing
        before = session.last_access
        await transcode.hls_file(session.id, "index.m3u8")
        assert session.last_access == before
        _age(session, transcode.HLS_IDLE_SECONDS + 1)
        assert _ms_ago(session.ends_at()) > 0, "the all-night ghost ends"
    finally:
        transcode._hls.pop(session.id, None)


def test_keep_marks_only_an_event_session(tmp_path: Path) -> None:
    session = _event(tmp_path / "e1", keeps=False)
    try:
        transcode.hls_keeps("nope")  # gone or native VOD: nothing to mark
        assert session.keeps is False
        transcode.hls_keeps(session.id)
        assert session.keeps is True
    finally:
        transcode._hls.pop(session.id, None)


def test_the_start_route_marks_a_client_that_says_keep(mkv_client, hls_runs, gpu_on) -> None:  # noqa: F811
    client, mid = mkv_client
    old = client.get(f"/api/media/{mid}/hls", params={"start": 10}).json()["session"]
    assert transcode._hls[old].keeps is False, "an app that never said keep: the 30-minute limit"
    new = client.get(f"/api/media/{mid}/hls", params={"start": 10, "keep": 1}).json()["session"]
    assert transcode._hls[new].keeps is True, "the web page and the TV web app: 4 minutes"


def test_the_web_pages_keep_header_on_its_start_says_keep_too(mkv_client, hls_runs, gpu_on) -> None:  # noqa: F811
    # The web page says keep with X-Clearstream-Keep: 1 on its asks (app.js hlsOpts), its query as before.
    client, mid = mkv_client
    old = client.get(f"/api/media/{mid}/hls", params={"start": 10}, headers={"X-Clearstream-Keep": "0"}).json()["session"]
    assert transcode._hls[old].keeps is False, "any other value says nothing"
    new = client.get(f"/api/media/{mid}/hls", params={"start": 10}, headers={"X-Clearstream-Keep": "1"}).json()["session"]
    assert transcode._hls[new].keeps is True, "the web page: 4 minutes"
