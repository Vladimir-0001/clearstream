"""#83 (docs/IOS-PLAYBACK.md "#83: one decode error reloads at the same spot"): a ``damaged`` report names which
decode failure fired (``source``: element, appends or recovery; "" for the other causes), logged as ``diag_source``,
so a "may glitch" mark shows whether the element, the SourceBuffer or hls.js's recovery saw it. A word the field
doesn't know keeps the report and its spot."""

from __future__ import annotations

import logging

import pytest

from tests.test_d24_resume import _shown
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

MEDIA_LOG = "app.routers.media"
DAMAGED = {"event": "damaged", "mode": "transcode", "engine": "mms", "greedy": True, "position": 37.27,
           "reason": "skipped", "trigger": "decode", "damaged_at": 19.0, "agent": "WebKit test"}


@pytest.mark.parametrize("source", ["element", "appends", "recovery", ""])
def test_a_damage_report_names_its_decode_source(mkv_client, caplog, source) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    assert client.post(f"/api/media/{mid}/diagnostic", json=DAMAGED | {"source": source}).status_code == 204
    [line] = _shown(caplog)
    assert (line["diag_event"], line["diag_source"], line["diag_damaged_at"]) == ("damaged", source, 19.0)


@pytest.mark.parametrize("odd", ["decoder", 3, None, ["element"], {"s": "appends"}, "x" * 5000])
def test_an_unknown_source_keeps_the_report_and_its_spot(mkv_client, caplog, odd) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    assert client.post(f"/api/media/{mid}/diagnostic", json=DAMAGED | {"source": odd}).status_code == 204
    [line] = _shown(caplog)
    assert line["diag_source"] == "" and line["diag_damaged_at"] == 19.0


def test_an_older_player_without_the_field_is_kept(mkv_client, caplog) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    assert client.post(f"/api/media/{mid}/diagnostic", json=DAMAGED).status_code == 204
    [line] = _shown(caplog)
    assert line["diag_source"] == ""
