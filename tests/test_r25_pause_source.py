"""Riptide 25 (docs/GET-AND-PLAY.md "Pause source"): the web player's ``resume`` and ``start`` reports name what
paused the film (``paused_by``), logged as ``diag_paused_by`` at INFO, so a phone's pause right after a return from
the lock screen shows apart from the viewer's own Pause. A word the field doesn't know keeps the report.

The server's side of the same press: the stages line stamps its ready moment (``ready_s``, ``prev_ask_s``,
``ready_wall``)."""

from __future__ import annotations

import logging
import time
import types

import pytest

from app import partial, transcode
from tests.test_d24_resume import RESUME, _shown
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

MEDIA_LOG = "app.routers.media"


@pytest.mark.parametrize("source", ["button", "system", "hidden", "hold"])
def test_a_resume_names_what_paused_the_film(mkv_client, caplog, source) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    report = RESUME | {"resume_ms": 31, "paused_ms": 21_004, "paused_by": source}
    assert client.post(f"/api/media/{mid}/diagnostic", json=report).status_code == 204
    [line] = _shown(caplog)
    assert (line["diag_event"], line["diag_paused_by"], line["level"]) == ("resume", source, "INFO")


@pytest.mark.parametrize("odd", ["lockscreen", "", 3, ["system"], {"by": "button"}])
def test_an_unknown_source_keeps_the_report(mkv_client, caplog, odd) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    assert client.post(f"/api/media/{mid}/diagnostic", json=RESUME | {"paused_by": odd}).status_code == 204
    [line] = _shown(caplog)
    assert line["diag_paused_by"] is None and line["diag_position"] == 612.4


def test_a_start_report_carries_the_pause_source(mkv_client, caplog) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    start = {"event": "start", "mode": "remux", "engine": "mse", "position": 0.0, "agent": RESUME["agent"]}
    assert client.post(f"/api/media/{mid}/diagnostic", json=start | {"paused_by": "hold"}).status_code == 204
    assert client.post(f"/api/media/{mid}/diagnostic", json=start).status_code == 204
    held, clean = _shown(caplog)
    assert (held["diag_event"], held["diag_paused_by"]) == ("start", "hold")
    assert clean["diag_paused_by"] is None


# ------------------------------------------------------------------ the server's ready moment on the stages line


def test_the_stages_line_stamps_the_ready_moment_and_the_ask_before(tmp_path, monkeypatch):
    from tests.test_d26_play_wait import PIECE, PIECES, _in_order, _press

    # Day 26's small swarm: a 24-piece opening (its module's autouse ``_small``)
    monkeypatch.setattr(partial, "READY_BYTES", 24 * PIECE)
    monkeypatch.setattr(partial, "MIN_START_BYTES", 8 * PIECE)
    monkeypatch.setattr(partial, "PROBE_START_BYTES", 6 * PIECE)
    monkeypatch.setattr(transcode, "_partial_raw", transcode.OrderedDict())
    monkeypatch.setattr(partial, "_ranges", {})
    arrive = _in_order(0, PIECES - 1, 1.0, 8) | {PIECES - 1: 30.0}
    before_ms = round(time.time() * 1000)
    line = _press(tmp_path, arrive, 60)
    assert line is not None and line.outcome == "ready"
    assert (line.ready_s, line.prev_ask_s, line.asked_s) == (30.0, 29.0, 30.0)
    # Whole milliseconds (the timing lint): the wall stamp lands between the press and now, with a second's room.
    ready_ms, after_ms = round(line.ready_wall * 1000), round(time.time() * 1000)
    assert before_ms - 1000 <= ready_ms <= after_ms + 1000


def test_a_race_win_stamps_the_ready_moment_too(caplog, monkeypatch):
    import logging

    from app import race, watch

    # The stages line's clock is pinned: CI 6362 read the real one again 50 ms later under load and logged 5.1 s.
    now = 1000.0
    monkeypatch.setattr(watch, "time", types.SimpleNamespace(monotonic=lambda: now, time=time.time))
    caplog.set_level(logging.INFO, logger="app.watch")
    own, partner = "ab" * 20, "ef" * 20
    state = types.SimpleNamespace(settings=None)
    watch.note_play_add(state, own)
    entry = watch._play_stages(state)[own]
    entry["added"], entry["asked_s"] = now - 5.0, 2.0  # added 5 s ago, last asked at 2 s
    rc = race.Race(account="a", kind="series", identity="tt1", handle=own)
    rc.copies = {own: race.Copy(own, partner=False),
                 partner: race.Copy(partner, partner=True, ready_at=now, peers=3)}
    race._decide(state, rc, partner, now)
    [line] = [r for r in caplog.records if r.getMessage() == "get and play stages"]
    assert line.outcome == "ready" and line.ready_s == line.asked_s == 5.0 and line.prev_ask_s == 2.0
    assert isinstance(line.ready_wall, float)
