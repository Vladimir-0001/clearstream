"""Day 5, review-fix team (docs/IOS-PLAYBACK.md "Day 5: review fixes"): the server's half of the two reviews of
fb5f97f..ab97500.

1. ``copy_refused`` marks expire after ``APPLE_REFUSED_SECONDS`` (30 days) and the administrator can clear one
   (``DELETE /api/media/{id}/copy-refused``); before, a mark was for ever and nothing could clear it.
2. ``apple_client`` knows Apple's media engine asking for itself on a Mac (``AppleCoreMedia/… (Macintosh; …)``).
3. Opus is taken at its highest plausible packet rate (100 a second), so a 10 ms-frame track whose decoder rejected
   under half its packets is never "unreadable".
4. An encoder's stop is recorded (``transcode._stopped``) on the event loop, never from a worker thread.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import transcode
from app.routers import media
from tests.test_accounts import create, member
from tests.test_d5_applehevc import CHROME_MAC, HEVC_MKV, IPHONE_APP, _starts, films  # noqa: F401 - shared fixture
from tests.test_d5_playback import _fake_hls, _start
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

DAY = 86400.0
REPORT = {"event": "copy_refused", "mode": "remux", "native": True, "engine": "native", "position": 264}


# ----- 1. copy_refused: an expiry, and the administrator's clear

@pytest.mark.parametrize(("mark", "refused"), [(-1 * DAY, True), (-29 * DAY, True), (-31 * DAY, False), (True, False),
                                               ("yes", False)])
def test_a_refused_mark_counts_for_30_days(mark: Any, refused: bool) -> None:
    value = time.time() + mark if isinstance(mark, float) else mark
    stored = transcode.plan(HEVC_MKV, "video/x-matroska", hevc=True) | {transcode.APPLE_REFUSED: value}
    info = transcode.for_client(stored, "Mr.Halfway.S01E01.mkv", apple=True)
    assert (info.get("apple_reencode") == "refused") is refused
    assert info["copy_video"] is not refused


def _stored(client: TestClient, mid: int) -> list[dict[str, Any]]:
    state = client.app.state.cs  # type: ignore[attr-defined]
    path, row = media._resolve(state, mid)
    stamp, mime = (int(row["size"]), float(row["mtime"])), str(row["mime"])
    return [transcode._load_plan(state.db, k) for k in transcode._stored_keys(path, stamp, mime)]


def test_the_administrator_clears_a_mark_and_apple_copies_again(films, monkeypatch) -> None:  # noqa: F811
    client, ids = films
    seen = _starts(client, monkeypatch)
    show = ids["Mr.Halfway"]
    client.get(f"/api/media/{show}/hls", headers={"User-Agent": IPHONE_APP}, params={"hevc": "true", "native_vod": "true"})
    assert client.post(f"/api/media/{show}/diagnostic", json=REPORT, headers={"User-Agent": IPHONE_APP}).status_code == 204
    marks = [p[transcode.APPLE_REFUSED] for p in _stored(client, show)]
    assert all(isinstance(m, float) and abs(m - time.time()) < 60 for m in marks), "when it was marked"
    create(client, "sister")
    sister = member(client, "sister")
    assert sister.delete(f"/api/media/{show}/copy-refused").status_code == 403, "the administrator's only"
    assert client.delete("/api/media/999999/copy-refused").status_code == 404
    assert client.delete(f"/api/media/{show}/copy-refused").status_code == 204
    assert all(transcode.APPLE_REFUSED not in p for p in _stored(client, show)), "stored plans"
    info = client.get(f"/api/media/{show}/playback-info?hevc=true", headers={"User-Agent": IPHONE_APP}).json()
    assert "apple_reencode" not in info and info["mode"] == "remux", "the cached plan too"
    client.get(f"/api/media/{show}/hls", headers={"User-Agent": IPHONE_APP}, params={"hevc": "true", "native_vod": "true"})
    assert seen == [("vod", True), ("vod", True)], "copied for Apple again"
    assert client.delete(f"/api/media/{show}/copy-refused").status_code == 204, "nothing marked: still 204"


def test_an_expired_mark_is_made_afresh_by_the_next_refusal(films, monkeypatch) -> None:  # noqa: F811
    client, ids = films
    show = ids["Mr.Halfway"]
    state = client.app.state.cs  # type: ignore[attr-defined]
    path, row = media._resolve(state, show)
    stamp, mime = (int(row["size"]), float(row["mtime"])), str(row["mime"])
    old = time.time() - 31 * DAY
    for key in transcode._stored_keys(path, stamp, mime):
        transcode._store_plan(state.db, key, transcode._load_plan(state.db, key) | {transcode.APPLE_REFUSED: old})
    transcode._probe_cache.clear()
    info = client.get(f"/api/media/{show}/playback-info?hevc=true", headers={"User-Agent": IPHONE_APP}).json()
    assert "apple_reencode" not in info, "expired: copied again"
    assert client.post(f"/api/media/{show}/diagnostic", json=REPORT, headers={"User-Agent": IPHONE_APP}).status_code == 204
    assert all(p[transcode.APPLE_REFUSED] > old + 30 * DAY for p in _stored(client, show))
    info = client.get(f"/api/media/{show}/playback-info?hevc=true", headers={"User-Agent": IPHONE_APP}).json()
    assert info["apple_reencode"] == "refused"


# ----- 2. Apple's media engine on a Mac

def test_apple_core_media_on_a_mac_is_apple() -> None:
    for ua in ("AppleCoreMedia/1.0.0.21G83 (Macintosh; U; Intel Mac OS X 12_5; en_us)",
               "AppleCoreMedia/1.0.0.22A380 (iPhone; U; CPU OS 18_0 like Mac OS X; en_us)",
               "AppleCoreMedia/1.0.0.19J346 (Apple TV; U; CPU OS 15_0 like Mac OS X; en_us)"):
        assert transcode.apple_client(ua), ua
    assert not transcode.apple_client(CHROME_MAC)


# ----- 3. Opus at its highest packet rate

def test_opus_is_counted_at_100_packets_a_second() -> None:
    assert transcode.AUDIO_PACKETS_PER_SECOND["opus"] == 100.0
    # 10 ms frames (100 a second), 45 % rejected: choppy, but its own sound (read as 90 % at 50 a second)
    assert not transcode.sound_unreadable(int(100 * 4 * 0.45), 4.0, "opus")
    assert transcode.sound_unreadable(int(100 * 4 * 0.95), 4.0, "opus")


# ----- 4. the encoder's stop is recorded on the event loop

def test_an_encoder_stop_is_recorded_on_the_event_loop(mkv_client: tuple[TestClient, int],  # noqa: F811
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client
    where: list[str] = []
    record = transcode.stopped

    def watched(session_id: str, why: str) -> None:
        try:
            asyncio.get_running_loop()
            where.append("loop")
        except RuntimeError:
            where.append("thread")
        record(session_id, why)

    monkeypatch.setattr(transcode, "stopped", watched)
    sid = _start(client, mid, monkeypatch, _fake_hls(1))
    for url in (f"/api/media/hls/{sid}/stats", f"/api/media/hls/{sid}/index.m3u8", f"/api/media/hls/{sid}/seg00001.m4s"):
        got = client.get(url)
        assert got.status_code == 404 and got.headers.get("x-clearstream-ended") == "encoder", url
    assert where == ["loop"], "recorded once, on the loop"
    assert transcode.hls_stats(sid) is None, "the blocking half answers too, and writes nothing"
