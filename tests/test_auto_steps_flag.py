"""#256 (docs/STREAMING.md "Automatic quality steps"): one server setting turns the player's automatic 720/1080 steps
off. playback-info says ``auto_steps`` (true by default); CLEARSTREAM_AUTO_STEPS=false makes it false, and the player
then steps exactly as before (Lower only: tests/auto_steps.cjs "off")."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import transcode
from app.config import Settings
from tests.test_transcode import mkv_client  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")


def test_on_by_default_and_named_by_the_environment() -> None:
    assert Settings.model_fields["auto_steps"].default is True
    assert Settings.model_config["env_prefix"] == "CLEARSTREAM_"  # so CLEARSTREAM_AUTO_STEPS=false turns it off


def test_playback_info_says_whether_steps_are_on(mkv_client: tuple[TestClient, int],  # noqa: F811
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client
    transcode._probe_cache.clear()
    assert client.get(f"/api/media/{mid}/playback-info").json()["auto_steps"] is True
    monkeypatch.setattr(client.app.state.cs.settings, "auto_steps", False)
    assert client.get(f"/api/media/{mid}/playback-info").json()["auto_steps"] is False
