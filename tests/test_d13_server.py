"""Day 13, server team (docs/STREAMING.md "Day 13: server").

1. The web player's start timings (docs/IOS-PLAYBACK.md "Day 12: player 3") are named in ``PlaybackDiagnostic``:
   ``start_answer_ms``, ``start_first_ms``, ``start_second_ms``, ``start_playing_ms``, ``start_stored``,
   ``start_fetched``. Before, the model dropped them as unknown fields; only ``reason``'s squeezed copy reached the log.
2. Every ``/hls`` ask is logged once: "hls start" (spot, quality, mode, encoder, a reused copy) or "hls start refused"
   (status and code). The access log has no query string, so the day-12 evidence pass couldn't see any of it.
3. ``playback-info`` says ``low_code: "gpu_size"`` up front for a copied film whose picture NVENC can't take once
   fitted for ``low``, as it says ``not_lower`` and ``no_gpu``.
4. ``gpu.absent()`` is the GPU module's own "no GPU for this server's life" (``transcode.gpu_absent`` read two of its
   private names), and ``gpu.reset()`` makes its state deterministic for tests: a detection still running from
   before can no longer write its answer over the state a test set.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from app import gpu, transcode, vod
from app.logging_setup import JsonFormatter
from app.routers import media
from tests.test_d8_server import _FAKE_HLS
from tests.test_transcode import MKV, _probe, mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

MEDIA_LOG = "app.routers.media"


@pytest.fixture
def gpu_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """NVENC and NVDEC detected and working, nothing in use (production's GPU). Set by name, not with ``gpu.reset``,
    so items 1-3 fail on HEAD for their own reason (HEAD has no ``reset``)."""
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True, reason="test"))
    monkeypatch.setattr(gpu, "_active", 0)


@pytest.fixture
def hls_runs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each event-HLS encoder start (the encoder it was built for): a stand-in that writes a playlist and runs on."""
    started: list[str] = []

    def fake_args(path: Path | str, info: dict[str, Any], start: float, audio_index: int, directory: Path, *,
                  encoder: str = gpu.CPU, keyframes: int = transcode.HLS_SEGMENT_SECONDS, mobile: bool = False,
                  audio_stage: str = transcode.AUDIO_STAGES[0], all_audio: bool = False) -> list[str]:
        started.append(encoder)
        return [sys.executable, "-c", _FAKE_HLS, str(directory)]

    monkeypatch.setattr(transcode, "hls_args", fake_args)
    return started


def _lines(caplog: pytest.LogCaptureFixture, message: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == MEDIA_LOG and r.getMessage() == message]


def _shown(record: logging.LogRecord) -> dict[str, Any]:
    """The line as ``docker logs clearstream-app`` shows it (the app's JSON formatter)."""
    return json.loads(JsonFormatter().format(record))


# ----- 1. the start timings, named


START = {"event": "start", "mode": "remux", "native": False, "engine": "mms", "greedy": True, "position": 0,
         "reason": "a45 f227 s78 p2 c0/3"}
TIMINGS = {"start_answer_ms": 45, "start_first_ms": 227, "start_second_ms": 78, "start_playing_ms": 2,
           "start_stored": 0, "start_fetched": 3}


def test_the_start_timings_are_kept_and_logged_as_named_fields(mkv_client, caplog) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    assert client.post(f"/api/media/{mid}/diagnostic", json=START | TIMINGS).status_code == 204
    [record] = _lines(caplog, "player diagnostic")
    shown = _shown(record)
    assert {k: shown.get(f"diag_{k}") for k in TIMINGS} == TIMINGS, "before: dropped as unknown fields"
    assert shown["diag_reason"] == START["reason"] and shown["diag_event"] == "start" and record.levelno == logging.INFO


def test_an_old_player_and_odd_timings_keep_the_report(mkv_client, caplog) -> None:  # noqa: F811
    """A player without the fields (every app, yesterday's web player) still gets 204 with them None. A timing the
    field can't hold becomes None rather than a 422 that would lose the whole start report (before day 13 the model
    took any value, as an unknown field)."""
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    assert client.post(f"/api/media/{mid}/diagnostic", json=START).status_code == 204
    odd = {"start_answer_ms": -3, "start_first_ms": media.START_MS_MAX + 1, "start_second_ms": "78",
           "start_playing_ms": 12.6, "start_stored": True, "start_fetched": media.START_FRAGMENTS_MAX}
    assert client.post(f"/api/media/{mid}/diagnostic", json=START | odd).status_code == 204
    old, new = (_shown(r) for r in _lines(caplog, "player diagnostic"))
    assert all(old[f"diag_{k}"] is None for k in TIMINGS), "before: no such fields at all"
    assert {k: new[f"diag_{k}"] for k in TIMINGS} == {
        "start_answer_ms": None, "start_first_ms": None, "start_second_ms": None, "start_playing_ms": 13,
        "start_stored": None, "start_fetched": media.START_FRAGMENTS_MAX}
    assert new["diag_engine"] == "mms" and new["diag_greedy"] is True, "the report's other fields are kept"


# ----- 2. every /hls ask in the log


def test_each_event_start_is_logged_with_its_spot_quality_mode_and_encoder(
        mkv_client, hls_runs, gpu_on, caplog) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    copy = client.get(f"/api/media/{mid}/hls", params={"start": 125.5}).json()
    low = client.get(f"/api/media/{mid}/hls", params={"start": 300, "quality": "low"}).json()
    assert copy["quality"] == "auto" and low["quality"] == "low" and hls_runs == [gpu.CPU, gpu.CUDA]
    first, second = (_shown(r) for r in _lines(caplog, "hls start"))
    assert {k: first[k] for k in ("media_id", "session", "at", "begins", "quality_asked", "quality", "mode",
                                  "copy_video", "encoder", "reused", "code")} == {
        "media_id": mid, "session": copy["session"], "at": 125.5, "begins": copy["start"], "quality_asked": "auto",
        "quality": "auto", "mode": "copy", "copy_video": True, "encoder": gpu.CPU, "reused": False, "code": None}
    assert (second["at"], second["quality_asked"], second["quality"], second["mode"], second["encoder"]) == (
        300, "low", "low", "convert", gpu.CUDA)
    assert first["screen"] and first["screen"] == second["screen"] and len(first["screen"]) == 8, "one screen"
    # No secret in the line: not the sign-in cookie, its digest, nor a playlist URL.
    line = JsonFormatter().format(_lines(caplog, "hls start")[0])
    cookie = client.cookies.get(client.app.state.cs.settings.cookie_name)  # type: ignore[attr-defined]
    signin = client.app.state.cs.auth.signin_digest(cookie)  # type: ignore[attr-defined]
    assert cookie and cookie not in line and signin not in line and "playlist" not in line and "token" not in line


def test_a_native_start_and_a_reused_copy_are_logged_as_such(
        mkv_client, gpu_on, hls_runs, monkeypatch, caplog) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    native = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "native_vod": "true", "start": 60}).json()
    assert native["timeline"] == "vod" and native["quality"] == "low"
    [line] = (_shown(r) for r in _lines(caplog, "hls start"))
    assert (line["mode"], line["copy_video"], line["encoder"], line["gpu_held"], line["begins"]) == (
        "native", False, None, True, 60), "the encoder starts at the first fragment; its GPU session is held"
    assert "token" not in JsonFormatter().format(_lines(caplog, "hls start")[0]), vod._sessions[native["session"]]
    # A refused low (every GPU session in use) without only_low starts the copy; the same ask again gets it back.
    monkeypatch.setattr(gpu, "_active", gpu.max_sessions())
    first = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    for _ in range(200):
        if (transcode._hls[first["session"]].directory / "index.m3u8").exists():
            break
        time.sleep(0.025)
    again = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert again["session"] == first["session"] and again["quality_code"] == "gpu_busy"
    copied, reused = (_shown(r) for r in _lines(caplog, "hls start")[1:])
    assert (copied["mode"], copied["reused"], copied["code"], copied["quality"]) == ("copy", False, "gpu_busy", "auto")
    assert (reused["mode"], reused["reused"], reused["code"], reused["session"]) == (
        "copy", True, "gpu_busy", first["session"])


def test_each_refusal_is_logged_with_its_code(mkv_client, hls_runs, gpu_on, monkeypatch, caplog) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    monkeypatch.setattr(gpu, "_active", gpu.max_sessions())
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "only_low": "true"}).json()
    assert "session" not in body and body["quality_code"] == "gpu_busy"
    monkeypatch.setattr(media, "HLS_STARTS_PER_WINDOW", 1)  # read on every ask (the sandbox's --start-limit too)
    assert client.get(f"/api/media/{mid}/hls", params={"start": 10}).status_code == 200
    limited = client.get(f"/api/media/{mid}/hls", params={"start": 20})
    assert limited.status_code == 429
    monkeypatch.setattr(transcode, "available", lambda: False)
    assert client.get(f"/api/media/{mid}/hls", params={"start": 30}).status_code == 501
    refused = [_shown(r) for r in _lines(caplog, "hls start refused")]
    assert [(r["status"], r["code"], r["at"]) for r in refused] == [
        (200, "gpu_busy", 0), (429, "start_limit", 20), (501, "no_ffmpeg", 30)], "before: no such lines"
    assert refused[1]["retry_after"] == limited.headers["Retry-After"] and refused[0]["only_low"] is True
    assert len(_lines(caplog, "hls start")) == 1, "the one start that started"


# ----- 3. gpu_size up front


def _tiny(width: int = 32, height: int = 32, vcodec: str = "h264", pix: str = "yuv420p") -> dict[str, Any]:
    raw = _probe(MKV, vcodec=vcodec, pix=pix)
    raw["streams"][0] |= {"width": width, "height": height}
    return raw


@pytest.mark.parametrize("size", [(32, 32), (120, 160), (4000, 100)])
def test_playback_info_says_gpu_size_up_front_for_a_picture_the_gpu_cant_take(
        mkv_client, gpu_on, monkeypatch, size: tuple[int, int]) -> None:  # noqa: F811
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda path: _tiny(*size))
    info = client.get(f"/api/media/{mid}/playback-info").json()
    assert (info.get("low_code"), info.get("low_reason")) == ("gpu_size", transcode.LOW_GPU_SIZE), "before: nothing"
    # The ask agrees: the same reason, nothing started.
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "only_low": "true"}).json()
    assert body == {"quality": "auto", "quality_reason": transcode.LOW_GPU_SIZE, "quality_code": "gpu_size"}


def test_gpu_size_guards(mkv_client, gpu_on, monkeypatch) -> None:  # noqa: F811
    """A picture the GPU takes says nothing; a NAS without a GPU says no_gpu first (``low_refused``'s order); a film
    auto converts keeps low on the CPU."""
    client, mid = mkv_client
    for raw, code in ((_tiny(1920, 1080), None), (_tiny(160, 64), None),
                      (_tiny(32, 32, "hevc", "yuv420p10le"), None)):
        monkeypatch.setattr(transcode, "_run_ffprobe", lambda path, raw=raw: raw)
        transcode._probe_cache.clear()
        assert client.get(f"/api/media/{mid}/playback-info").json().get("low_code") == code
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda path: _tiny())
    transcode._probe_cache.clear()
    monkeypatch.setattr(gpu, "_status", gpu.Status(reason="no NVIDIA device (test)"))
    monkeypatch.setattr(transcode, "CPU_LOW_PIXEL_RATE", 0)  # day 18: nor a CPU that takes it (test_d18_server.py)
    assert client.get(f"/api/media/{mid}/playback-info").json().get("low_code") == "no_gpu"


# ----- 4. gpu.absent() and gpu.reset()


def test_absent_is_the_gpu_modules_own_answer() -> None:
    gpu.reset()
    assert not gpu.absent(), "still being checked: not for the server's life"
    gpu.reset(gpu.Status(reason="no NVIDIA device (test)"))
    assert gpu.absent() and transcode.gpu_absent()
    gpu.reset(gpu.Status(encode=True, reason="test"))
    assert not gpu.absent()
    gpu.reset(gpu.Status(reason="switched off after 3 failed GPU starts: test"))
    gpu._recheck_at = time.monotonic() + gpu.RECHECK_SECONDS
    assert not gpu.absent(), "switched off for now: checked again later"


def test_transcode_asks_the_gpu_module(monkeypatch: pytest.MonkeyPatch) -> None:
    """``transcode.gpu_absent`` follows ``gpu.absent`` (before: it read ``gpu._status``/``gpu._recheck_at`` itself)."""
    gpu.reset()

    def absent() -> bool:
        return True

    monkeypatch.setattr(gpu, "absent", absent)
    monkeypatch.setattr(transcode, "CPU_LOW_PIXEL_RATE", 0)  # day 18: nor a CPU that takes it (test_d18_server.py)
    assert transcode.gpu_absent() and transcode.low_refused(_copy()) == transcode.LOW_NO_GPU


def _copy() -> dict[str, Any]:
    return transcode.plan(_probe(MKV), "video/x-matroska")


def test_reset_forgets_everything_and_a_given_answer_needs_no_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[int] = []

    def detect() -> gpu.Status:
        ran.append(1)
        return gpu.Status(reason="detected (test)")

    monkeypatch.setattr(gpu, "detect", detect)
    gpu._active, gpu._failures, gpu._recheck_at = 2, 1, 5.0
    found = gpu.Status(encode=True, decode=True, reason="given")
    gpu.reset(found)
    assert (gpu._active, gpu._failures, gpu._recheck_at, gpu._detection) == (0, 0, 0.0, None)
    assert asyncio.run(gpu.ready(1.0)) is found and gpu.status()["encode"] and ran == [], "nothing detected"


def test_a_detection_from_before_a_reset_never_writes_over_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Before: a test's detection still running when the next test set its own state wrote its answer over it later
    (whichever finished last won), so a GPU test could read another test's machine."""
    release = threading.Event()

    def detect() -> gpu.Status:
        release.wait(5)
        return gpu.Status(reason="the earlier test's answer")

    monkeypatch.setattr(gpu, "detect", detect)

    async def run(forget: str) -> str:
        release.clear()
        gpu._status, gpu._detection, gpu._recheck_at = None, None, 0.0
        gpu.start()
        old = gpu._detection
        assert old is not None and not old.done()
        mine = gpu.Status(encode=True, decode=True, reason="this test's")
        if forget == "reset":
            gpu.reset(mine)
        else:  # as tests/conftest.py's cpu_encoding forgets it, by name
            gpu._status, gpu._detection = mine, None
        release.set()
        await old
        return gpu._status.reason if gpu._status else ""

    assert asyncio.run(run("by name")) == "this test's", "before: the earlier detection's answer won"
    assert asyncio.run(run("reset")) == "this test's"
