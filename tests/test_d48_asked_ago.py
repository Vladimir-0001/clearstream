"""Day 48 (bugfinder #238; docs/IOS-PLAYBACK.md "Day 48"): a session's /stats says when its player last asked for the
init section or a fragment (``asked_ago``, seconds; None: never). The owner's dead Play press fetched the playlist and
never asked for anything else; app.js's press watch rebuilds such a press, and only such a press (a slow line or a slow
conversion start asked already). A playlist fetch is not an ask."""
from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest

from app import vod
from tests.test_d8_server import fake_hls, nvenc  # noqa: F401 - shared fixtures
from tests.test_d9_quality import _fragment
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")


def _token(body: dict) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(body["playlist"]).query).items()}


def test_native_vod_asked_ago_counts_the_init_and_fragments_not_the_playlist(mkv_client, nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    body = client.get(f"/api/media/{mid}/hls", params={"native_vod": "true"}).json()
    sid = body["session"]
    stats = client.get(f"/api/media/hls/{sid}/stats").json()
    assert "asked_ago" in stats, "before: no such field"
    assert stats["asked_ago"] is None, "nothing asked yet"
    client.get(f"/api/media/hls/{sid}/index.m3u8", params={"playback_token": vod._sessions[sid].token})
    assert client.get(f"/api/media/hls/{sid}/stats").json()["asked_ago"] is None, "the playlist is not an ask"
    vod._cache[(sid, 0)] = (b"i" * 100, b"m" * 1000)  # as a run would have left it: no ffmpeg (CI has none)
    assert _fragment(client, body, 0).status_code == 200
    asked = client.get(f"/api/media/hls/{sid}/stats").json()["asked_ago"]
    assert asked is not None and 0 <= asked < 5


def test_event_asked_ago_counts_a_fragment_ask_answered_or_not(mkv_client, fake_hls, nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    body = client.get(f"/api/media/{mid}/hls", params={"force": "true"}).json()
    sid = body["session"]
    assert body.get("timeline", "event") == "event"
    assert client.get(f"/api/media/hls/{sid}/stats").json()["asked_ago"] is None
    client.get(body["playlist"])
    assert client.get(f"/api/media/hls/{sid}/stats").json()["asked_ago"] is None, "the playlist is not an ask"
    client.get(f"/api/media/hls/{sid}/seg99999.m4s", params=_token(body))  # not made yet: asked all the same
    asked = client.get(f"/api/media/hls/{sid}/stats").json()["asked_ago"]
    assert asked is not None and 0 <= asked < 10, asked  # counted when asked: the route waits ~5 s for a part not made
    client.delete(f"/api/media/hls/{sid}")
