"""Riptide Neon v2 Slice 4: Native VOD Greedy Exact-Start Resume (docs/STREAMING.md).

Verifies:
1. ``vod._start_back``:
   - Default (``exact_start=False``, Apple native Safari / AVPlayer): first encoder at a resume point starts
     ``START_BACK`` (3 since 12-28; 2 before) fragments early so AVPlayer's ``first, first-2, first-1, first,
     first+1`` pre-roll, and Safari's three-back one, cost one encoder start (Day 6 invariant untouched). A native
     VOD player that isn't Apple's (TV, Android, Roku) goes ``OTHER_BACK`` (2) back, as before 12-28.
   - Opt-in (``exact_start=True``, forward-only ``hls.js`` greedy feed): first encoder starts directly at
     ``index`` (0 back-fragments, eliminating 12 s of wasted pre-encode on resume), while ``start=0``,
     non-first fragments, and seeks also start at ``index``.
2. ``vod._run_bytes`` and ``vod.RUN_FRAGMENTS``:
   - ``RUN_FRAGMENTS`` remains ``1 + RUN_AHEAD + 1 + RUN_KEPT == 12`` and default sessions reserve unchanged bytes.
   - ``exact_start=True`` sessions (which never populate ``_Run.keep``) reserve ``RUN_FRAGMENTS - RUN_KEPT`` (10)
     fragments plus overshoot.
3. Park & revive persistence:
   - ``vod.park`` -> ``vod.revive`` preserves ``exact_start`` on both greedy (``True``) and Safari (``False``)
     sessions, even when parked before any fragment was served (``began=False``).
4. HTTP route ``GET /api/media/{id}/hls`` wiring (``app/routers/media.py``):
   - ``native_vod=true&exact_start=1`` wires ``exact_start=True`` into ``vod.start`` / ``VodSession`` and logs
     ``exact_start=True`` on ``hls start``.
   - Omitting ``exact_start`` keeps ``exact_start=False`` (Safari AVPlayer default) and omits ``exact_start`` from logs.
   - ``quality=low`` with ``NoFreeGpu`` fallback to ``auto`` still preserves ``exact_start=True`` on the fallback copy.
   - Event-HLS ignores ``exact_start=1`` cleanly; invalid values return ``422``.
5. Real FFmpeg Native VOD end-to-end resume (both copy and re-encode, skipped under ``--ci``):
   - ``exact_start=True`` greedy forward sequence (``first, first+1, first+2``) makes 1 encoder start at ``first``
     (never ``first - 2``), leaves ``_Run.keep`` empty, writes zero back-fragments on disk, and serves
     decode-contiguous fragments aligned with ``session.boundaries``.
   - ``exact_start=False`` Apple Safari sequence (``first, first-2, first-1, first, first+1``) still makes 1 encoder
     start at ``first - 2`` with exact track contiguity.
"""

from __future__ import annotations

import asyncio
import bisect
import itertools
import logging
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import transcode, vod
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture
from tests.test_vod import _track_spans, clean_vod  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")
HAVE_FFMPEG = transcode.available()
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="real FFmpeg/ffprobe not installed")

COPY_INFO: dict[str, Any] = {
    "mode": "remux",
    "copy_video": True,
    "copy_audio": False,
    "video": {"codec": "h264", "pix_fmt": "yuv420p", "width": 1920, "height": 1080, "fps": 24.0},
    "audio": [{"codec": "ac3", "channels": 6, "default": True, "language": "eng", "stream": 1}],
    "duration": 600.0,
}

CONVERT_INFO: dict[str, Any] = COPY_INFO | {"mode": "transcode", "copy_video": False}


def _session(tmp_path: Path, *, start: float = 31.0, exact_start: bool = False, copy: bool = False,
             size: int = 0) -> vod.VodSession:
    boundaries = tuple(float(t) for t in range(0, 606, vod.SEGMENT_SECONDS))
    return vod.VodSession(
        id="s4-test",
        path=tmp_path / "movie.mkv",
        info=COPY_INFO if copy else CONVERT_INFO,
        audio=0,
        root=tmp_path / "hls",
        boundaries=boundaries,
        start=start,
        seeks=boundaries[:-1],
        account="ellis",
        owner="phone",
        size=size,
        exact_start=exact_start,
    )


def _count_runs(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    starts: list[int] = []
    real = vod._start_run

    async def counted(session: vod.VodSession, index: int, *args: Any, **kwargs: Any) -> Any:
        starts.append(index)
        return await real(session, index, *args, **kwargs)

    monkeypatch.setattr(vod, "_start_run", counted)
    return starts


async def _film(tmp_path: Path, seconds: int = 60) -> Path:
    src = tmp_path / "movie.mkv"
    await asyncio.to_thread(
        subprocess.run,
        [shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-f", "lavfi", "-i",
         "testsrc2=size=320x180:rate=24000/1001", "-f", "lavfi", "-i", "sine=sample_rate=48000",
         "-t", str(seconds), "-c:v", "libx264", "-g", "48", "-c:a", "ac3", str(src)],
        check=True, capture_output=True,
    )
    return src


# ----- 1. _start_back unit tests (exact_start opt-in vs Safari AVPlayer START_BACK=2)


def test_start_back_skips_pre_encode_for_exact_start_and_preserves_safari_default(tmp_path: Path) -> None:
    safari = _session(tmp_path, start=31.0, exact_start=False)
    greedy = _session(tmp_path, start=31.0, exact_start=True)
    first = bisect.bisect_right(safari.boundaries, safari.start) - 1
    assert first == 5

    # Safari AVPlayer (Apple's media engine) MUST keep START_BACK (3 since 12-28: Safari asks three back) on first
    # resume fragment; a TV/Android/Roku native VOD player (not Apple's) keeps OTHER_BACK (2), as before 12-28.
    assert vod._start_back(safari, first) == first - vod.OTHER_BACK == 3
    safari.apple = True
    assert vod._start_back(safari, first) == first - vod.START_BACK == 2
    # hls.js greedy opt-in starts directly at the requested fragment (0 back-fragments).
    assert vod._start_back(greedy, first) == first == 5

    # Non-first asks, t=0 starts, and subsequent seeks start at index for both.
    assert vod._start_back(safari, first + 1) == first + 1
    assert vod._start_back(greedy, first + 1) == first + 1
    assert vod._start_back(_session(tmp_path, start=0.0, exact_start=True), 3) == 3
    assert vod._start_back(_session(tmp_path, start=0.0, exact_start=False), 3) == 3

    safari.began = True
    greedy.began = True
    assert vod._start_back(safari, first) == first
    assert vod._start_back(greedy, first) == first


# ----- 2. _run_bytes and RUN_FRAGMENTS invariants


def test_run_bytes_reflects_zero_kept_back_fragments_without_changing_default_contract(tmp_path: Path) -> None:
    assert vod.RUN_FRAGMENTS == 1 + vod.RUN_AHEAD + 1 + vod.RUN_KEPT == 12

    for copy, size in ((False, 0), (True, 0), (True, 450_000_000)):
        safari = _session(tmp_path, copy=copy, exact_start=False, size=size)
        greedy = _session(tmp_path, copy=copy, exact_start=True, size=size)
        default_bytes = vod._run_bytes(safari)
        exact_bytes = vod._run_bytes(greedy)
        assert exact_bytes < default_bytes, (copy, size, exact_bytes, default_bytes)
        # Difference is exactly RUN_KEPT fragments' bytes (rounding within 1 byte).
        overshoot = (vod.FILM_READ_RATE * vod.PACE_LOOK_SECONDS if copy
                     else vod.CONVERTED_RATE / 8 * vod.SEGMENT_SECONDS)
        expected_ratio = (vod.RUN_FRAGMENTS - vod.RUN_KEPT) / vod.RUN_FRAGMENTS
        assert abs((exact_bytes - overshoot) - (default_bytes - overshoot) * expected_ratio) <= 2


# ----- 3. Park & revive preserves exact_start


@pytest.mark.anyio
async def test_park_and_revive_preserves_exact_start_flag(tmp_path: Path) -> None:
    root = tmp_path / "hls"
    greedy = await vod.start(tmp_path / "g.mkv", CONVERT_INFO, 31.0, 0, root,
                             owner="phone-g", media_id=10, account="ellis", exact_start=True)
    safari = await vod.start(tmp_path / "s.mkv", CONVERT_INFO, 31.0, 0, root,
                             owner="phone-s", media_id=11, account="ellis", exact_start=False, apple=True)
    assert greedy.exact_start is True and safari.exact_start is False

    assert await vod.park(greedy.id) is True
    assert await vod.park(safari.id) is True

    revived_greedy = vod.revive(greedy.id, token=greedy.token)
    revived_safari = vod.revive(safari.id, token=safari.token)
    assert revived_greedy is not None and revived_greedy.exact_start is True
    assert revived_safari is not None and revived_safari.exact_start is False
    # Parked before any fragment ran (began=False): revived sessions still follow their exact_start flag.
    assert vod._start_back(revived_greedy, 5) == 5
    assert revived_safari.apple and vod._start_back(revived_safari, 5) == 5 - vod.START_BACK == 2

    await vod.stop(revived_greedy.id)
    await vod.stop(revived_safari.id)


# ----- 4. Route /api/media/{id}/hls wiring (opt-in vs default, low fallback, Event-HLS ignore, 422)


def test_hls_route_wires_exact_start_only_when_opted_in_and_preserves_on_low_fallback(
    mkv_client: tuple[TestClient, int],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, mid = mkv_client

    async def fake_probe(*_a: Any, **_k: Any) -> dict[str, Any]:
        return dict(CONVERT_INFO)

    monkeypatch.setattr(transcode, "available", lambda: True)
    monkeypatch.setattr(transcode, "probe", fake_probe)

    with caplog.at_level(logging.INFO, logger="app.routers.media"):
        # Default Native VOD (Safari AVPlayer): exact_start omitted -> False.
        r_safari = client.get(f"/api/media/{mid}/hls", params={"native_vod": "true", "start": 60})
        assert r_safari.status_code == 200, r_safari.text
        sid_safari = r_safari.json()["session"]
        sess_safari = vod.get(sid_safari)
        assert sess_safari is not None and sess_safari.exact_start is False
        # The test client is no Apple media engine: OTHER_BACK (12-28), as a TV's native VOD.
        assert not sess_safari.apple and vod._start_back(sess_safari, 10) == 10 - vod.OTHER_BACK == 8

        # Opt-in hls.js greedy Native VOD: exact_start=1 -> True.
        r_greedy = client.get(f"/api/media/{mid}/hls",
                              params={"native_vod": "true", "start": 60, "exact_start": "1"})
        assert r_greedy.status_code == 200, r_greedy.text
        sid_greedy = r_greedy.json()["session"]
        sess_greedy = vod.get(sid_greedy)
        assert sess_greedy is not None and sess_greedy.exact_start is True
        assert vod._start_back(sess_greedy, 10) == 10

    hls_logs = [rec for rec in caplog.records if rec.message == "hls start"]
    assert len(hls_logs) >= 2
    safari_log = next(r for r in hls_logs if getattr(r, "session", None) == sid_safari)
    greedy_log = next(r for r in hls_logs if getattr(r, "session", None) == sid_greedy)
    assert not hasattr(safari_log, "exact_start")
    assert getattr(greedy_log, "exact_start", None) is True

    # Invalid boolean query param returns 422.
    bad = client.get(f"/api/media/{mid}/hls", params={"native_vod": "true", "exact_start": "not-a-bool"})
    assert bad.status_code == 422


def test_hls_route_low_no_free_gpu_fallback_keeps_exact_start_and_event_hls_ignores_it(
    mkv_client: tuple[TestClient, int],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, mid = mkv_client

    async def fake_probe(*_a: Any, **_k: Any) -> dict[str, Any]:
        return dict(COPY_INFO)

    async def fake_index(*_a: Any, **_k: Any) -> tuple[tuple[float, ...], tuple[float, ...]]:
        bounds = tuple(float(t) for t in range(0, 606, vod.SEGMENT_SECONDS))
        return bounds, bounds[:-1]

    seen_calls: list[dict[str, Any]] = []
    real_vod_start = vod.start

    async def fail_first_low(*args: Any, **kwargs: Any) -> vod.VodSession:
        seen_calls.append({"copy_video": args[1]["copy_video"], "exact_start": kwargs.get("exact_start", False)})
        if len(seen_calls) == 1:
            raise transcode.NoFreeGpu("busy")
        return await real_vod_start(*args, **kwargs)

    monkeypatch.setattr(transcode, "available", lambda: True)
    monkeypatch.setattr(transcode, "probe", fake_probe)
    monkeypatch.setattr(transcode, "low_refused", lambda *_a, **_k: None)
    monkeypatch.setattr(vod, "_index", fake_index)
    monkeypatch.setattr(vod, "start", fail_first_low)

    r = client.get(f"/api/media/{mid}/hls",
                   params={"native_vod": "true", "start": 60, "quality": "low", "exact_start": "1"})
    assert r.status_code == 200, r.text
    assert r.json()["quality"] == "auto"
    assert len(seen_calls) == 2
    assert all(c["exact_start"] is True for c in seen_calls), "both low attempt and auto fallback keep exact_start"
    sess = vod.get(r.json()["session"])
    assert sess is not None and sess.exact_start is True

    # Event-HLS (native_vod=false) accepts and ignores exact_start=1 cleanly.
    event_called: list[dict[str, Any]] = []

    async def fake_event(*_a: Any, **kwargs: Any) -> Any:
        event_called.append(kwargs)
        return type("Evt", (), {
            "id": "ev-s4", "playlist": "/api/media/hls/ev-s4/index.m3u8", "start": 60.0,
            "encoding": False, "process": type("P", (), {"encoder": "copy", "audio_stage": None})(),
            "replaced": [],
        })()

    monkeypatch.setattr(transcode, "start_hls", fake_event)
    r_ev = client.get(f"/api/media/{mid}/hls", params={"start": 60, "exact_start": "1"})
    assert r_ev.status_code == 200, r_ev.text
    assert event_called and "exact_start" not in event_called[0]


# ----- 5. Real FFmpeg Native VOD end-to-end resume (greedy exact_start vs Safari START_BACK=2)


@pytest.mark.anyio
@needs_ffmpeg
@pytest.mark.parametrize("copy", [False, True])
async def test_real_ffmpeg_greedy_exact_start_encodes_from_resume_fragment_with_zero_back_fragments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, copy: bool,
) -> None:
    src = await _film(tmp_path)
    info = await transcode.probe(src, "video/x-matroska") | {"copy_video": copy}
    starts = _count_runs(monkeypatch)

    s = await vod.start(src, info, 31.0, 0, tmp_path / "hls", exact_start=True)
    assert s.info["copy_video"] is copy and s.exact_start is True
    first = bisect.bisect_right(s.boundaries, s.start) - 1
    assert first >= 2

    spans = {}
    for index in (first, first + 1, first + 2):  # greedy forward sequence (never asks first-2 or first-1)
        init = await vod.file(s, f"init{index:05d}.mp4")
        spans[index] = _track_spans(init, await vod.file(s, f"seg{index:05d}.m4s"))

    assert starts == [first], f"greedy exact_start must start at {first}, not {first - vod.START_BACK}: {starts}"
    assert s.run is not None and s.run.start == first and not s.run.keep
    for back in (first - 2, first - 1):
        assert not (s.run.directory / f"seg{back:05d}.m4s").exists(), f"back fragment {back} must not be written"
    for a, b in itertools.pairwise((first, first + 1, first + 2)):
        for track, (scale, _begin, end) in spans[a].items():
            assert spans[b][track][1] == end, f"{a}->{b} track {track}: {(spans[b][track][1] - end) / scale:+.4f}s"
    for index, tracks in spans.items():
        for scale, begin, _end in tracks.values():
            assert abs(begin / scale - s.boundaries[index]) < 0.1, index
    await vod.stop(s.id)


@pytest.mark.anyio
@needs_ffmpeg
@pytest.mark.parametrize("copy", [False, True])
async def test_real_ffmpeg_safari_default_still_starts_two_fragments_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, copy: bool,
) -> None:
    src = await _film(tmp_path)
    info = await transcode.probe(src, "video/x-matroska") | {"copy_video": copy}
    starts = _count_runs(monkeypatch)

    s = await vod.start(src, info, 31.0, 0, tmp_path / "hls", apple=True)  # exact_start=False (Safari AVPlayer)
    assert s.exact_start is False
    first = bisect.bisect_right(s.boundaries, s.start) - 1
    assert first >= 2

    spans = {}
    for index in (first, first - 2, first - 1, first, first + 1):
        init = await vod.file(s, f"init{index:05d}.mp4")
        spans[index] = _track_spans(init, await vod.file(s, f"seg{index:05d}.m4s"))

    assert starts == [first - vod.START_BACK], f"Safari AVPlayer must keep START_BACK: {starts}"
    # 12-28: three back; the day-5 Apple order never asks for the third, which stays kept (counted in its estimate).
    assert s.run is not None and s.run.start == first - vod.START_BACK and s.run.keep == {first - 3}
    for a, b in itertools.pairwise(range(first - 2, first + 2)):
        for track, (scale, _begin, end) in spans[a].items():
            assert spans[b][track][1] == end, f"{a}->{b} track {track}: {(spans[b][track][1] - end) / scale:+.4f}s"
    await vod.stop(s.id)
