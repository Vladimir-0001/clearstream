"""#65 (docs/PLAYBACK-LATENCY.md "Slow start step"): an owner's resume waited 3.8 s for playback-info and 3.0 s for
/hls, and no line said which step took the time. A playback-info or /hls ask that takes ``SLOW_STEP_S`` (2 s) or more
writes one "slow start step" line: its steps in milliseconds, the slowest, and the host's I/O pressure; a fast one
writes nothing. No title, path or account in it. The code and these tests come from #865 (reactive-warm).
"""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest

from app import transcode
from app.logging_setup import JsonFormatter
from app.routers import media
from tests.test_d13_server import gpu_on, hls_runs  # noqa: F401 - shared fixtures
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

MEDIA_LOG = "app.routers.media"
PROBE_PARTS = ("probe_read", "probe_ffprobe", "probe_store")  # #124: the probe split into its parts


def _lines(caplog: pytest.LogCaptureFixture, message: str) -> list[dict[str, Any]]:
    return [json.loads(JsonFormatter().format(r)) for r in caplog.records
            if r.name == MEDIA_LOG and r.getMessage() == message]


def test_the_line_waits_for_two_seconds() -> None:
    """The lead (2026-12-24): only asks of 2 s or more, so a normal evening writes few lines."""
    assert media.SLOW_STEP_S == 2.0


def test_a_slow_playback_info_names_its_steps(mkv_client, caplog, monkeypatch) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    real = transcode.probe
    clock = [0.0]

    async def slow_probe(*args: Any, **kwargs: Any) -> Any:
        found = await real(*args, **kwargs)
        clock[0] += 5.0  # the probe "takes" 5 s on the step clock (after its parts: #124)
        return found

    monkeypatch.setattr(transcode, "probe", slow_probe)
    real_monotonic = media.time.monotonic
    monkeypatch.setattr(media.time, "monotonic", lambda: real_monotonic() + clock[0])
    assert client.get(f"/api/media/{mid}/playback-info").status_code == 200
    [line] = _lines(caplog, "slow start step")
    assert line["call"] == "playback-info" and line["media_id"] == mid and line["failed"] is False
    assert line["play"] is False, "a warm-up's look, told from a press"
    assert set(line["steps_ms"]) == {"access", "resolve", "qbit", "probe", "rest", *PROBE_PARTS}, "a first look"
    assert line["slowest"] == "probe" and line["steps_ms"]["probe"] >= 5000 and line["total_ms"] >= 5000
    text = JsonFormatter().format(next(r for r in caplog.records if r.getMessage() == "slow start step"))
    assert ".mkv" not in text and "admin" not in text, "no path, no title, no account"
    caplog.clear()
    assert client.get(f"/api/media/{mid}/playback-info", params={"play": 1}).status_code == 200
    [line] = _lines(caplog, "slow start step")
    assert line["play"] is True, "a press's ask"


def test_the_probe_step_names_its_slow_part(mkv_client, caplog, monkeypatch) -> None:  # noqa: F811
    """#124: bugfinder's 5,864 ms "probe" couldn't say ffprobe from the plan's store. A slow ffprobe now shows as
    probe_ffprobe (and a slow store as probe_store, a stored plan's read as probe_read)."""
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    real_ffprobe, clock = transcode._run_ffprobe, [0.0]

    def slow_ffprobe(path: Any) -> Any:
        clock[0] += 5.0  # ffprobe "takes" 5 s on the step clock
        return real_ffprobe(path)

    monkeypatch.setattr(transcode, "_run_ffprobe", slow_ffprobe)
    real_monotonic = media.time.monotonic
    monkeypatch.setattr(media.time, "monotonic", lambda: real_monotonic() + clock[0])
    assert client.get(f"/api/media/{mid}/playback-info", params={"play": 1}).status_code == 200
    [line] = _lines(caplog, "slow start step")
    assert line["slowest"] == "probe_ffprobe" and line["steps_ms"]["probe_ffprobe"] >= 5000, line["steps_ms"]
    assert line["steps_ms"]["probe_store"] < 1000 and line["steps_ms"]["probe"] < 1000, line["steps_ms"]


def test_the_step_line_carries_the_hosts_io_pressure(mkv_client, caplog, monkeypatch, tmp_path) -> None:  # noqa: F811
    """The lead's disk lead: a slow start carries the host's I/O stall share; a host without PSI says null."""
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    monkeypatch.setattr(media, "SLOW_STEP_S", 0.0)
    psi = tmp_path / "io"
    psi.write_text("some avg10=61.20 avg60=40.00 avg300=20.00 total=1\nfull avg10=48.50 avg60=24.10 avg300=18.00 total=1\n")
    monkeypatch.setattr(media, "PSI_IO", psi)
    assert client.get(f"/api/media/{mid}/playback-info").status_code == 200
    [line] = _lines(caplog, "slow start step")
    assert line["io_full"] == {"avg10": 48.5, "avg60": 24.1}
    caplog.clear()
    monkeypatch.setattr(media, "PSI_IO", tmp_path / "absent")
    assert client.get(f"/api/media/{mid}/playback-info").status_code == 200
    [line] = _lines(caplog, "slow start step")
    assert line["io_full"] is None


def test_a_fast_ask_writes_no_step_line(mkv_client, caplog) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    assert client.get(f"/api/media/{mid}/playback-info").status_code == 200
    assert client.get(f"/api/media/{mid}/playback-info").status_code == 200
    assert _lines(caplog, "slow start step") == []


def test_a_slow_hls_start_names_its_steps(mkv_client, hls_runs, gpu_on, caplog, monkeypatch) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    monkeypatch.setattr(media, "SLOW_STEP_S", 0.0)
    answer = client.get(f"/api/media/{mid}/hls", params={"start": 125.5}).json()
    assert answer["session"]
    [line] = _lines(caplog, "slow start step")
    assert line["call"] == "hls" and line["media_id"] == mid and line["failed"] is False and line["play"] is True
    assert set(line["steps_ms"]) - set(PROBE_PARTS) == {"access", "resolve", "qbit", "probe", "start"}
    assert line["slowest"] in line["steps_ms"]
    [started] = _lines(caplog, "hls start")
    assert started["session"] == answer["session"], "the ask's own line is unchanged"


def test_a_refused_hls_ask_still_names_its_steps(mkv_client, caplog, monkeypatch) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    monkeypatch.setattr(media, "SLOW_STEP_S", 0.0)
    monkeypatch.setattr(transcode, "available", lambda: False)
    assert client.get(f"/api/media/{mid}/hls").status_code == 501
    [line] = _lines(caplog, "slow start step")
    assert line["call"] == "hls" and line["failed"] is True and "resolve" in line["steps_ms"]
