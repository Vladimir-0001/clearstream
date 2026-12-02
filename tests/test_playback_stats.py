"""The server's half of the player's playback stats panel (docs/PLAYBACK-STATS.md)."""

import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import transcode, vod
from tests.conftest import login
from tests.test_transcode import _FAKE_HLS, mkv_client  # noqa: F401 - shared fixture


@pytest.fixture(autouse=True)
async def clean_vod(anyio_backend):
    yield
    await vod.stop_all()


def test_event_session_reports_its_encoder_and_lead(mkv_client: tuple[TestClient, int],  # noqa: F811 - fixture
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client

    def fake_args(path: Path, info: dict[str, Any], start: float, audio: int, directory: Path, **_k: Any) -> list[str]:
        return [sys.executable, "-c", _FAKE_HLS, str(directory)]

    monkeypatch.setattr(transcode, "hls_args", fake_args)
    session = client.get(f"/api/media/{mid}/hls").json()["session"]
    try:
        assert client.get(f"/api/media/hls/{session}/index.m3u8").status_code == 200
        stats = client.get(f"/api/media/hls/{session}/stats").json()
        assert stats["timeline"] == "event" and stats["encoder"] == "copy", "the H.264 file's video is copied"
        assert stats["exit"] in (None, 0) and stats["running"] == (stats["exit"] is None)
        assert stats["produced"] == 1 and stats["requested"] == -1 and stats["ahead"] == 1
        assert stats["segment_seconds"] == transcode.HLS_SEGMENT_SECONDS
        assert stats["streams"] >= 1 and stats["encoding"] == 0
        client.cookies.clear()
        assert client.get(f"/api/media/hls/{session}/stats").status_code == 401, "signed-in viewers only"
    finally:
        login(client)
        client.delete(f"/api/media/hls/{session}")
    assert client.get(f"/api/media/hls/{session}/stats").status_code == 404


def test_vod_session_reports_fragments_without_its_token(mkv_client: tuple[TestClient, int]) -> None:  # noqa: F811
    client, mid = mkv_client
    body = client.get(f"/api/media/{mid}/hls?native_vod=true").json()
    stats = client.get(f"/api/media/hls/{body['session']}/stats").json()
    assert stats["timeline"] == "vod" and stats["encoder"] is None, "no encoder runs before the first fragment"
    assert stats["fragments"] == len(vod.get(body["session"]).boundaries) - 1 > 0
    assert stats["ahead"] == 0 and not stats["running"] and stats["exit"] is None
    assert vod.get(body["session"]).token not in str(stats)


def test_unknown_session_is_gone(mkv_client: tuple[TestClient, int]) -> None:  # noqa: F811 - fixture
    client, _mid = mkv_client
    assert client.get("/api/media/hls/nope/stats").status_code == 404
