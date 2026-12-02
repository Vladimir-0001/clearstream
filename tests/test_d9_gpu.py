"""Day 9, U9-1 (docs/GPU-ENCODING.md "Day 9: CUDA decode threads (U9-1)"): a CUDA conversion of 8-bit video that
needs no resize (the kit's 640x360 H.264 on ``low``, or a 1080p H.264 forced re-encode) wrote 20 frames, then sound.

NVDEC decodes into one pool of at most 32 surfaces: the stream's references and reorder frames, 5 working surfaces, one
per decoder thread and ``-extra_hw_frames``. When ``scale_cuda`` has nothing to do (same size, already nv12) it passes
the decoder's own surfaces on (``passthrough``, on by default in FFmpeg 5.1), and NVENC's queue then holds about 16
of them. A stream with few references (Constrained Baseline, one reference: the kit's films, "Carnival of Souls" in the
library) left too few in ``gpu.cuda_input()``'s budget: "No decoder surfaces left" for every frame after the 20th.

The fix is ``passthrough=0`` on the CUDA scale (transcode.py, the server quality team's ``_video_args``; proposal P1 in
the doc): the decoder's surface is copied and freed at once, so the pool only has to hold the stream itself. The lead
landed it on day 9, so the tests that needed it are plain tests now.

The real-encode test needs an NVIDIA GPU and production's ffmpeg: ``CLEARSTREAM_TEST_GPU=1`` (as in tests/test_gpu.py).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from app import gpu, transcode

AAC = [{"index": 0, "codec": "aac", "profile": "LC", "channels": 2, "language": "und", "title": None, "default": True}]


def _plan(codec: str, pix_fmt: str, width: int, height: int) -> dict[str, Any]:
    return {"mode": "remux", "duration": 600.0, "copy_video": True, "audio": AAC,
            "video": {"codec": codec, "pix_fmt": pix_fmt, "width": width, "height": height}}


KIT_H264 = _plan("h264", "yuv420p", 640, 360)  # the kit's films: Constrained Baseline, level 3.0, one reference
CARNIVAL = _plan("h264", "yuv420p", 1920, 1080)  # library: Constrained Baseline 1080p, one reference
SALTMARROW = _plan("hevc", "yuv420p", 1920, 816)  # library: 8-bit HEVC, the 2026-11-16 case
HEVC10_4K = _plan("hevc", "yuv420p10le", 3840, 1606)  # scaled and converted: never passed through


def _value(args: list[str], option: str) -> str:
    return args[args.index(option) + 1]


def test_cuda_input_keeps_the_measured_pool_budget() -> None:
    # Two decoder threads and 12 spare surfaces (2026-11-16, docs/GPU-ENCODING.md "Decoder surfaces"). With the pass-
    # through off they fit every stream up to 13 references + reorder frames inside NVDEC's 32; day 9 re-measured them
    # clean on the kit's H.264 and HEVC films and on five library files (the doc's table).
    assert gpu.cuda_input() == ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda",
                                "-threads", "2", "-extra_hw_frames", "12"]
    assert (gpu.DECODE_THREADS, gpu.EXTRA_HW_FRAMES) == (2, 12)


@pytest.mark.parametrize(("info", "low"), [(KIT_H264, True), (KIT_H264, False), (CARNIVAL, False),
                                           (CARNIVAL, True), (SALTMARROW, False), (HEVC10_4K, False)],
                         ids=["kit-low", "kit-auto", "carnival-auto", "carnival-low", "saltmarrow-auto", "hevc10-4k"])
def test_cuda_input_goes_with_its_options_before_the_input(tmp_path: Path, info: dict[str, Any], low: bool) -> None:
    plan = transcode.low_plan(info) if low else info | transcode.FORCED
    args = transcode.hls_args(tmp_path / "a.mkv", plan, 30.0, 0, tmp_path, encoder=gpu.CUDA)
    at = args.index("-hwaccel")
    assert args[at:at + len(gpu.cuda_input())] == gpu.cuda_input()
    assert at < args.index("-ss") < args.index("-i")
    assert "scale_cuda=" in _value(args, "-vf")


@pytest.mark.parametrize(("info", "low"), [(KIT_H264, True), (KIT_H264, False), (CARNIVAL, False),
                                           (SALTMARROW, False), (HEVC10_4K, False)],
                         ids=["kit-low", "kit-auto", "carnival-auto", "saltmarrow-auto", "hevc10-4k"])
def test_cuda_scale_never_hands_decoder_surfaces_on(tmp_path: Path, info: dict[str, Any], low: bool) -> None:
    plan = transcode.low_plan(info) if low else info | transcode.FORCED
    args = transcode.hls_args(tmp_path / "a.mkv", plan, 30.0, 0, tmp_path, encoder=gpu.CUDA)
    assert re.search(r"^scale_cuda=(.*:)?passthrough=0(:|$)", _value(args, "-vf")), _value(args, "-vf")


# ----- real encodes (opt-in: an NVIDIA GPU and production's ffmpeg)

REAL = pytest.mark.skipif(os.environ.get("CLEARSTREAM_TEST_GPU") != "1" or shutil.which("ffmpeg") is None,
                          reason="needs CLEARSTREAM_TEST_GPU=1, an NVIDIA GPU and ffmpeg with NVENC")
SECONDS, FPS = 6, 24


@pytest.fixture(scope="module")
def cuda() -> None:
    found = gpu.detect()
    if not found.decode:
        pytest.skip(f"no CUDA decoding here: {found.reason}")


def _make(path: Path, video: list[str]) -> Path:
    subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y",  # noqa: S603, S607
                    "-f", "lavfi", "-i", f"testsrc2=s=640x360:r={FPS}:d={SECONDS}", "-f", "lavfi", "-i",
                    f"sine=d={SECONDS}", *video, "-c:a", "aac", "-shortest", str(path)], check=True, timeout=60)
    return path


def _video_frames(directory: Path) -> int:
    whole = directory / "whole.mp4"
    whole.write_bytes(b"".join(p.read_bytes() for p in [directory / "init.mp4", *sorted(directory.glob("seg*.m4s"))]))
    out = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0",  # noqa: S603, S607
                          "-show_entries",
                          "stream=nb_read_packets", "-of", "json", str(whole)], capture_output=True, check=True)
    streams = json.loads(out.stdout).get("streams") or [{}]
    return int(streams[0].get("nb_read_packets") or 0)


def _encode(tmp_path: Path, source: Path, plan: dict[str, Any]) -> tuple[int, str]:
    out = tmp_path / "hls"
    out.mkdir()
    args = transcode.hls_args(source, plan, 0.0, 0, out, encoder=gpu.CUDA)
    done = subprocess.run(args, capture_output=True, timeout=120, check=False)  # noqa: S603
    stderr = done.stderr.decode(errors="replace")
    assert (out / "init.mp4").exists(), stderr[-500:]
    return _video_frames(out), stderr


BASELINE = ["-c:v", "libx264", "-preset", "veryfast", "-profile:v", "baseline", "-level", "3.0", "-refs", "1",
            "-pix_fmt", "yuv420p"]
HEVC10 = ["-c:v", "hevc_nvenc", "-profile:v", "main10", "-pix_fmt", "p010le"]


@REAL
@pytest.mark.parametrize("low", [True, False], ids=["low", "auto"])
def test_real_cuda_encode_of_one_reference_h264_writes_every_frame(cuda: None, tmp_path: Path, low: bool) -> None:
    source = _make(tmp_path / "baseline.mp4", BASELINE)
    plan = transcode.low_plan(KIT_H264) if low else KIT_H264 | transcode.FORCED
    frames, stderr = _encode(tmp_path, source, plan)
    # Before the fix: 20 frames (0.83 s) of 144, and "No decoder surfaces left" once per frame after them.
    assert "No decoder surfaces left" not in stderr
    assert abs(frames - SECONDS * FPS) <= 1, stderr[-500:]


@REAL
def test_real_cuda_encode_of_10_bit_hevc_writes_every_frame(cuda: None, tmp_path: Path) -> None:
    # The 2026-11-16 cases (10-bit HEVC is converted to nv12, so its frames never pass through): must stay clean.
    source = _make(tmp_path / "hevc10.mkv", HEVC10)
    frames, stderr = _encode(tmp_path, source, _plan("hevc", "yuv420p10le", 640, 360) | transcode.FORCED)
    assert "No decoder surfaces left" not in stderr
    assert abs(frames - SECONDS * FPS) <= 1, stderr[-500:]
