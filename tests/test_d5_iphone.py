"""Day 5, iphone-seek team (docs/IOS-PLAYBACK.md "Day 5: iPhone seek loop"): the diagnostics the player now sends.

On 2026-11-21 the log could say only ``greedy_failed`` / ``bufferAppendError`` for the owner's iPhone, nothing for Apple's
own player failing, and nothing for the seek that restarted the session every 11-20 s. The player now posts
``native_failed`` (the element's MediaError), ``seek_stuck`` (a seek it gave up on) and, on ``greedy_failed``, hls.js's
``source_buffer`` and the error's words. The model named its fields (unknown ones were dropped silently), so each is
declared and bounded like the others.
"""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from tests.test_d4_player import film  # noqa: F401  (fixture: the sample film)


def post(client: TestClient, media_id: int, **body) -> int:
    return client.post(f"/api/media/{media_id}/diagnostic", json={"mode": "transcode", "native": True, **body}).status_code


def logged(caplog: pytest.LogCaptureFixture, event: str) -> dict:
    [record] = [r for r in caplog.records if r.getMessage() == "player diagnostic" and r.diag_event == event]
    return {k[5:]: v for k, v in vars(record).items() if k.startswith("diag_")}


def test_the_new_events_are_logged_with_their_fields(authed, film, caplog) -> None:  # noqa: F811
    caplog.set_level(logging.INFO, logger="app.routers.media")
    assert post(authed, film, event="native_failed", engine="native", reason="media error 4", code=4,
                error="Decoder failed", trigger="start", position=347) == 204
    assert post(authed, film, event="seek_stuck", engine="native", reason="start", trigger="quiet", waited_ms=15250,
                position=347) == 204
    assert post(authed, film, event="greedy_failed", mode="remux", engine="mms", reason="bufferAppendError", trigger="hls",
                source_buffer="video", error="InvalidStateError: The object is in an invalid state.") == 204
    native = logged(caplog, "native_failed")
    assert (native["code"], native["error"], native["reason"], native["position"]) == (4, "Decoder failed", "media error 4", 347)
    stuck = logged(caplog, "seek_stuck")
    assert (stuck["reason"], stuck["trigger"], stuck["waited_ms"]) == ("start", "quiet", 15250)
    greedy = logged(caplog, "greedy_failed")
    assert (greedy["source_buffer"], greedy["error"]) == ("video", "InvalidStateError: The object is in an invalid state.")
    assert all(r.levelno == logging.WARNING for r in caplog.records if r.getMessage() == "player diagnostic")


def test_the_new_fields_are_bounded(authed, film) -> None:  # noqa: F811
    assert post(authed, film, event="native_failed", error="x" * 161) == 422
    assert post(authed, film, event="greedy_failed", source_buffer="x" * 17) == 422
    assert post(authed, film, event="native_failed", code=100) == 422
    assert post(authed, film, event="seek_stuck", waited_ms=-1) == 422
    assert post(authed, film, event="seek_stuck", waited_ms=86_400_001) == 422
    assert post(authed, film, event="seek_stuck", damaged_at=3) == 422, "damaged_at only with damaged"
    assert post(authed, film, event="seek_landed") == 422, "still a closed list of events"
