"""Day 13, the owner's P0 on the server (docs/STREAMING.md "Day 13: smooth fragment joins (owner P0)").

1. U13-3: copied HEVC (the iPhone's stream) had a 43 ms hole in WebKit's buffer at every 2 s fragment join, which
   hls.js stalled on and skipped (13 times in 72 s). FFmpeg's HLS fMP4 muxer rewrote the first sample of each fragment
   to show at the previous fragment's end: an open-GOP keyframe showed 3 frames early, 1 ms before another frame.
   ``movflags=+skip_sidx`` on the HLS muxer's mp4 muxer (``transcode.HLS_SEGMENT_OPTIONS``) keeps every sample's time.
2. U13-1/U13-2: a new stream's first playlist listed one 2 s fragment; the player waits for two, and hls.js reloads
   the playlist only 2 s later, so the first frame froze 2-10 s. The first playlist now waits (at most
   ``HLS_STARTUP_HOLD`` longer) until it lists ``HLS_STARTUP_AHEAD`` past the starting point.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
import time
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import transcode, vod
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

HEVC_MKV = {"format": {"format_name": "matroska,webm", "duration": "60"},
            "streams": [{"codec_type": "video", "codec_name": "hevc", "pix_fmt": "yuv420p10le", "width": 640,
                         "height": 360},
                        {"codec_type": "audio", "codec_name": "aac", "channels": 2, "profile": "LC"}]}


# ----- 1. fragment joins


def _muxer_options(args: list[str]) -> str:
    flag = transcode.segment_options_flag()  # day-13 review: this FFmpeg's name for it
    assert args.count(flag) == 1, "one dictionary: a second -hls_ts_options replaces the first"
    at = args.index(flag)
    assert at < len(args) - 1 - args[::-1].index("-f"), "an option of the HLS output, before its -f hls"
    return args[at + 1]


@pytest.mark.parametrize("hevc", [True, False], ids=["hevc-copy", "converted"])
def test_every_hls_output_keeps_its_fragments_own_start_times(hevc: bool) -> None:
    info = transcode.plan(HEVC_MKV, "video/x-matroska", hevc=hevc)
    assert info["copy_video"] is hevc
    args = transcode.hls_args("/films/a.mkv", info, 30.0, 0, Path("/hls/s"))
    assert "movflags=+skip_sidx" in _muxer_options(args).split(":")
    assert args[args.index("-hls_segment_type") + 1] == "fmp4"


def test_a_native_vod_run_adds_its_option_to_the_same_dictionary(tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[list[str]] = []

    class Recorder:  # transcode.Conversion, recording what the run builds
        def __init__(self, encoders: list[str], build: Any, produced: Any, label: str = "",
                     stages: tuple[str, ...] = (), **_options: Any) -> None:
            built.extend(build(encoders[0], stage) for stage in stages)
            self.encoder, self.returncode = encoders[0], None

        async def start(self) -> Recorder:
            return self

    monkeypatch.setattr(transcode, "Conversion", Recorder)
    for copy in (True, False):
        info = transcode.plan(HEVC_MKV, "video/x-matroska", hevc=True) | {"copy_video": copy}
        session = vod.VodSession(f"v{copy}", tmp_path / "a.mkv", info, 0, tmp_path,
                                 tuple(map(float, range(0, 61, 6))), 0.0, tuple(map(float, range(0, 60, 6))))

        async def run(session: vod.VodSession = session) -> None:
            made = await vod._start_run(session, 3)
            made.pacer.cancel()  # type: ignore[union-attr]

        asyncio.run(run())
        vod._runs.clear()
    assert built and all(_muxer_options(args) == "movflags=+skip_sidx:use_editlist=0" for args in built)


def _boxes(data: bytes, start: int = 0, end: int | None = None):
    end = len(data) if end is None else end
    while start + 8 <= end:
        size, kind = int.from_bytes(data[start:start + 4], "big"), data[start + 4:start + 8]
        yield kind, start + 8, start + size
        start += size


def _child(data: bytes, parent: tuple[bytes, int, int], kind: bytes) -> tuple[bytes, int, int]:
    return next(box for box in _boxes(data, parent[1], parent[2]) if box[0] == kind)


def _video_times(directory: Path) -> list[list[tuple[int, int]]]:
    """Per fragment, the video samples' (presentation time, duration) in timescale units, from tfdt and trun."""
    init = (directory / "init.mp4").read_bytes()
    moov = next(box for box in _boxes(init) if box[0] == b"moov")
    track = next(t for t in _boxes(init, moov[1], moov[2]) if t[0] == b"trak"
                 and init[_child(init, _child(init, t, b"mdia"), b"hdlr")[1] + 8:][:4] == b"vide")
    tkhd = _child(init, track, b"tkhd")
    video = int.from_bytes(init[tkhd[1] + (20 if init[tkhd[1]] == 1 else 12):][:4], "big")
    fragments = []
    for segment in sorted(directory.glob("seg*.m4s")):
        data = segment.read_bytes()
        for moof in (box for box in _boxes(data) if box[0] == b"moof"):
            for traf in (box for box in _boxes(data, moof[1], moof[2]) if box[0] == b"traf"):
                tfhd = _child(data, traf, b"tfhd")
                if int.from_bytes(data[tfhd[1] + 4:tfhd[1] + 8], "big") != video:
                    continue
                flags = int.from_bytes(data[tfhd[1] + 1:tfhd[1] + 4], "big")
                at = tfhd[1] + 8 + (8 if flags & 1 else 0) + (4 if flags & 2 else 0)
                default = int.from_bytes(data[at:at + 4], "big") if flags & 8 else 0
                tfdt = _child(data, traf, b"tfdt")
                width = 8 if data[tfdt[1]] == 1 else 4
                decode = int.from_bytes(data[tfdt[1] + 4:tfdt[1] + 4 + width], "big")
                trun = _child(data, traf, b"trun")
                version, run_flags = data[trun[1]], int.from_bytes(data[trun[1] + 1:trun[1] + 4], "big")
                count = int.from_bytes(data[trun[1] + 4:trun[1] + 8], "big")
                at = trun[1] + 8 + (4 if run_flags & 1 else 0) + (4 if run_flags & 4 else 0)
                samples = []
                for _ in range(count):
                    duration, offset = default, 0
                    if run_flags & 0x100:
                        duration, at = int.from_bytes(data[at:at + 4], "big"), at + 4
                    at += 4 * bool(run_flags & 0x200) + 4 * bool(run_flags & 0x400)
                    if run_flags & 0x800:
                        offset, at = int.from_bytes(data[at:at + 4], "big", signed=version == 1), at + 4
                    samples.append((decode + offset, duration))
                    decode += duration
                fragments.append(samples)
    return fragments


def _encoders() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        return ""
    return subprocess.run([exe, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout  # noqa: S603


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
@pytest.mark.parametrize("codec", ["hevc", "h264"])
def test_copied_open_gop_fragments_join_exactly(tmp_path: Path, codec: str) -> None:
    """A source like the family's (MKV, millisecond times, open GOPs: x265's default) copied to event HLS: each
    fragment starts where the one before ends, and no frame is shown 1 ms before another (the WebKit hole)."""
    encoder = {"hevc": "libx265", "h264": "libx264"}[codec]
    if encoder not in _encoders():
        pytest.skip(f"FFmpeg without {encoder}")
    source = tmp_path / f"open-gop-{codec}.mkv"
    gop = "keyint=48:min-keyint=48:scenecut=0:open-gop=1:bframes=3"
    params = ["-x265-params", f"log-level=error:{gop}"] if codec == "hevc" else ["-x264-params", gop]
    argv = [shutil.which("ffmpeg") or "ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
            "testsrc2=size=320x180:rate=24:duration=9", "-c:v", encoder, "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            *params, str(source)]
    subprocess.run(argv, check=True, timeout=120)  # noqa: S603 - fixed argv, test fixture
    info = transcode.plan(transcode._run_ffprobe(source), "video/x-matroska", hevc=True)
    assert info["copy_video"] and info["video"]["codec"] == codec
    out = tmp_path / "hls"
    out.mkdir()
    subprocess.run(transcode.hls_args(source, info, 0.0, 0, out), check=True, timeout=120)  # noqa: S603
    fragments = _video_times(out)
    assert len(fragments) >= 4
    frame = round(min(d for samples in fragments for _, d in samples))  # about 1/24 s in timescale units
    for before, after in pairwise(fragments):
        end = max(pts + duration for pts, duration in before)
        first = min(pts for pts, _ in after)
        assert first == end, f"a join that overlaps or leaves a hole: {first - end} units"
    for samples in fragments:
        shown = sorted(pts for pts, _ in samples)
        assert min(b - a for a, b in pairwise(shown)) > frame // 2, "two frames shown at nearly the same time"


# ----- 2. the first playlist lists what the player waits for


def _session(directory: Path, start: float = 0.0, target: float = 0.0) -> transcode.HlsSession:
    return transcode.HlsSession("s", 1, directory, None, start=start, target=target)  # type: ignore[arg-type]


def _segments(directory: Path, *seconds: float) -> None:
    lines = ["#EXTM3U", '#EXT-X-MAP:URI="init.mp4"']
    for i, length in enumerate(seconds):
        (directory / f"seg{i:05d}.m4s").write_bytes(b"x")
        lines += [f"#EXTINF:{length:.6f},", f"seg{i:05d}.m4s"]
    (directory / "index.m3u8").write_text("\n".join(lines) + "\n")


def test_one_segment_is_held_briefly_for_the_second(tmp_path: Path) -> None:
    session = _session(tmp_path)
    _segments(tmp_path, 2.0)
    assert not session.startup_ready(), "one 2 s segment: the player would wait for the next reload"
    assert session.startup_since is not None
    session.startup_since -= transcode.HLS_STARTUP_HOLD - 0.2
    assert not session.startup_ready()
    session.startup_since -= 0.2
    assert session.startup_ready(), "bounded: a slow encoder still starts HLS_STARTUP_HOLD later"
    _segments(tmp_path, 2.0, 2.0)
    assert _session(tmp_path).startup_ready(), "two: at once"


def test_what_counts_is_media_past_the_starting_point(tmp_path: Path) -> None:
    _segments(tmp_path, 10.0, 10.0)  # long copied GOPs: 16 s past a resume 4 s into the first
    assert _session(tmp_path, start=80.0, target=84.0).startup_ready()
    _segments(tmp_path, 10.0)  # day 24 (tests/test_d24_stall_server.py): one alone is held for the next, then started
    resumed = _session(tmp_path, start=80.0, target=87.0)  # 3 s past it: held, then started
    assert not resumed.startup_ready()
    resumed.startup_since = time.monotonic() - transcode.HLS_STARTUP_HOLD
    assert resumed.startup_ready()
    _segments(tmp_path, 1.0, 1.0, 1.0)  # three whole segments, however short
    assert _session(tmp_path).startup_ready()
    short = tmp_path / "short"
    short.mkdir()
    _segments(short, 1.0)  # less than the day-12 amount: not even after the hold
    early = _session(short)
    early.startup_since = time.monotonic() - 60
    assert not early.startup_ready()


_TWO_STEP_HLS = """
import pathlib, sys, time
d = pathlib.Path(sys.argv[1])
(d / "init.mp4").write_bytes(b"init")
head = "#EXTM3U\\n#EXT-X-TARGETDURATION:2\\n#EXT-X-MAP:URI=\\"init.mp4\\"\\n"
(d / "seg00000.m4s").write_bytes(b"segment-0")
(d / "index.m3u8").write_text(head + "#EXTINF:2.0,\\nseg00000.m4s\\n")
time.sleep(0.4)
(d / "seg00001.m4s").write_bytes(b"segment-1")
(d / "index.m3u8").write_text(head + "#EXTINF:2.0,\\nseg00000.m4s\\n#EXTINF:2.0,\\nseg00001.m4s\\n")
time.sleep(30)
"""


def test_the_first_playlist_lists_two_fragments_when_the_second_is_a_moment_away(
        mkv_client: tuple[TestClient, int], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811 - fixture
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, **_k: [sys.executable, "-c", _TWO_STEP_HLS, str(_a[-1])])
    body = client.get(f"/api/media/{mid}/hls").json()
    try:
        asked = time.monotonic()
        first = client.get(body["playlist"])
        assert first.status_code == 200
        assert "seg00001.m4s" in first.text, "the player waits for two: the first playlist lists both"
        assert time.monotonic() - asked < transcode.HLS_STARTUP_HOLD + 1.5
    finally:
        client.delete(f"/api/media/hls/{body['session']}")
