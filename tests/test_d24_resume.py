"""Day 24 P0, part 2 (docs/STREAMING.md "Day 24 P0: play after a long pause"): the web player's ``resume`` report,
the Play press → the next frame after a pause (``resume_ms``), the pause's length (``paused_ms``) and the decoder
wake's lead (``woke_ms``), logged as named fields at INFO, so production times the family's resumes."""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest

from app.logging_setup import JsonFormatter
from app.routers import media
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

MEDIA_LOG = "app.routers.media"
RESUME = {"event": "resume", "mode": "remux", "engine": "mse", "position": 612.4, "trigger": "woke",
          "agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:161.0) Gecko/20100101 Firefox/161.0"}


def _shown(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [json.loads(JsonFormatter().format(r)) for r in caplog.records
            if r.name == MEDIA_LOG and r.getMessage() == "player diagnostic"]


def test_a_resume_is_logged_with_its_timings_at_info(mkv_client, caplog) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    timings = {"resume_ms": 31, "paused_ms": 31_004, "woke_ms": 1_002}
    assert client.post(f"/api/media/{mid}/diagnostic", json=RESUME | timings).status_code == 204, "before: 422"
    [line] = _shown(caplog)
    assert {k: line[f"diag_{k}"] for k in timings} == timings
    assert (line["diag_event"], line["diag_trigger"], line["level"]) == ("resume", "woke", "INFO")
    assert "Firefox/161" in line["diag_agent"]


def test_odd_resume_timings_keep_the_report(mkv_client, caplog) -> None:  # noqa: F811
    """A timing the field can't hold becomes None (as the start timings): the report is kept. A week's pause is the
    bound of ``paused_ms``; a cold resume has no wake (``woke_ms`` None)."""
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    odd = {"resume_ms": -1, "paused_ms": media.RESUME_PAUSED_MAX + 1, "woke_ms": None}
    assert client.post(f"/api/media/{mid}/diagnostic", json=RESUME | odd | {"trigger": "cold"}).status_code == 204
    long = {"resume_ms": 1840.6, "paused_ms": 3 * 3_600_000, "woke_ms": "12"}
    assert client.post(f"/api/media/{mid}/diagnostic", json=RESUME | long).status_code == 204
    first, second = _shown(caplog)
    assert (first["diag_resume_ms"], first["diag_paused_ms"], first["diag_woke_ms"]) == (None, None, None)
    assert (second["diag_resume_ms"], second["diag_paused_ms"], second["diag_woke_ms"]) == (1841, 3 * 3_600_000, None)
    assert first["diag_trigger"] == "cold" and second["diag_position"] == 612.4, "the report's other fields are kept"
