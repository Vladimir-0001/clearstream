"""GPU (NVENC) encoding: detection, encoder choice, arguments and per-session CPU fallback.

ffmpeg is faked except in the opt-in ``CLEARSTREAM_TEST_GPU=1`` test, which needs an NVIDIA GPU and an ffmpeg
with NVENC (see docs/GPU-ENCODING.md).
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import sys
from collections import OrderedDict
from pathlib import Path
from typing import Any

import pytest

from app import gpu, transcode, vod

HEVC10_4K = {"copy_video": False, "audio": [{"codec": "ac3", "channels": 6, "profile": None}],
             "video": {"codec": "hevc", "pix_fmt": "yuv420p10le", "width": 3840, "height": 1606}}
AV1_1080 = HEVC10_4K | {"video": {"codec": "av1", "pix_fmt": "yuv420p10le", "width": 1920, "height": 800}}


@pytest.fixture
def gpu_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A detected GPU (encode and decode), without running anything."""
    monkeypatch.setenv("CLEARSTREAM_GPU", "auto")
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True, reason="test"))


def _value(args: list[str], option: str) -> str:
    return args[args.index(option) + 1]


# ----- detection


def test_detection_can_be_switched_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLEARSTREAM_GPU", "off")
    monkeypatch.setattr(gpu.subprocess, "run", lambda *_a, **_k: pytest.fail("ran ffmpeg"))
    found = gpu.detect()
    assert not found.encode and "CLEARSTREAM_GPU=off" in found.reason


def test_detection_needs_an_nvidia_device(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CLEARSTREAM_GPU", "auto")
    monkeypatch.setattr(gpu, "DEVICE", tmp_path / "nvidiactl")
    monkeypatch.setattr(gpu.subprocess, "run", lambda *_a, **_k: pytest.fail("ran ffmpeg"))
    assert not gpu.detect().encode


class FakeRun:
    """subprocess.run double: records commands, fails those matching ``fail``."""

    def __init__(self, fail: str | None = None, stderr: bytes = b"") -> None:
        self.calls: list[list[str]] = []
        self.fail, self.stderr = fail, stderr

    def __call__(self, args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        self.calls.append(args)
        code = 1 if self.fail and self.fail in " ".join(args) else 0
        return subprocess.CompletedProcess(args, code, b"", self.stderr if code else b"")


@pytest.fixture
def device(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "nvidiactl").touch()
    monkeypatch.setenv("CLEARSTREAM_GPU", "auto")
    monkeypatch.setenv("CUDA_CACHE_PATH", str(tmp_path / "cuda"))
    monkeypatch.setattr(gpu, "DEVICE", tmp_path / "nvidiactl")
    monkeypatch.setattr(gpu.shutil, "which", lambda name: f"/usr/bin/{name}")


def test_detection_runs_real_test_encodes(device: None, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeRun()
    monkeypatch.setattr(gpu.subprocess, "run", fake)
    found = gpu.detect()
    assert found.encode and found.decode and found.decode_av1
    encode, sample, pipeline, av1_probe = fake.calls
    # The NVENC test uses the session options, so an old driver fails here rather than at Play.
    assert _value(encode, "-c:v") == "h264_nvenc" and _value(encode, "-forced-idr") == "1"
    assert _value(encode, "-preset") == "p6" and _value(encode, "-bf") == "0"
    assert _value(sample, "-c:v") == "hevc_nvenc" and _value(sample, "-pix_fmt") == "p010le"
    assert pipeline[pipeline.index("-hwaccel"):pipeline.index("-i")] == gpu.cuda_input()
    assert "format=nv12" in _value(pipeline, "-vf")
    assert av1_probe[av1_probe.index("-hwaccel"):av1_probe.index("-i")] == gpu.cuda_input()


def test_failed_test_encode_means_cpu(device: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gpu.subprocess, "run", FakeRun("h264_nvenc", b"Cannot load libnvidia-encode.so.1"))
    found = gpu.detect()
    assert not found.encode and "libnvidia-encode" in found.reason


def test_failed_gpu_decode_keeps_nvenc(device: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gpu.subprocess, "run", FakeRun("scale_cuda", b"No such filter: 'scale_cuda'"))
    found = gpu.detect()
    assert found.encode and not found.decode and "scale_cuda" in found.reason


def test_gpu_decode_can_be_switched_off(device: None, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeRun()
    monkeypatch.setattr(gpu.subprocess, "run", fake)
    monkeypatch.setenv("CLEARSTREAM_GPU_DECODE", "off")
    found = gpu.detect()
    assert found.encode and not found.decode and len(fake.calls) == 1


def test_detection_runs_once_in_the_background(device: None, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeRun()
    monkeypatch.setattr(gpu.subprocess, "run", fake)

    async def run() -> tuple[list[str], list[str]]:
        first = await gpu.chain(HEVC10_4K)
        return first, await gpu.chain(HEVC10_4K)

    assert asyncio.run(run()) == ([gpu.CUDA, gpu.NVENC, gpu.CPU],) * 2
    assert len(fake.calls) == 4  # one detection (encode + sample + pipeline + av1 probe) for both sessions


# ----- encoder choice


@pytest.mark.parametrize(("info", "expected"), [
    (HEVC10_4K, [gpu.CUDA, gpu.NVENC, gpu.CPU]),
    (AV1_1080, [gpu.NVENC, gpu.CPU]),  # AV1 NVDEC gated on Status.decode_av1 (off on Turing / Debian FFmpeg 5.1)
    (HEVC10_4K | {"video": {"codec": "h264", "pix_fmt": "yuv420p10le"}}, [gpu.NVENC, gpu.CPU]),  # Hi10P
    (HEVC10_4K | {"copy_video": True}, [gpu.CPU]),  # nothing to encode
])
def test_chain_picks_encoders_per_source(gpu_on: None, info: dict[str, Any], expected: list[str]) -> None:
    assert asyncio.run(gpu.chain(info)) == expected


def test_chain_without_a_gpu_is_cpu_only() -> None:
    assert asyncio.run(gpu.chain(HEVC10_4K)) == [gpu.CPU]  # tests run with CLEARSTREAM_GPU=off


def test_sessions_beyond_the_limit_use_the_cpu(gpu_on: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLEARSTREAM_GPU_MAX_SESSIONS", "2")
    assert gpu.claim(gpu.NVENC) and gpu.claim(gpu.CUDA)
    assert not gpu.claim(gpu.NVENC) and gpu.claim(gpu.CPU)
    gpu.release(gpu.CUDA)
    assert gpu.claim(gpu.NVENC)
    assert gpu.status()["active"] == 2


# ----- ffmpeg arguments


@pytest.mark.parametrize(("keyframes", "mobile"), [(2, False), (6, True)])
def test_gpu_and_cpu_force_identical_keyframes(tmp_path: Path, keyframes: int, mobile: bool) -> None:
    """Segment boundaries come from forced keyframes; they must not depend on the encoder."""
    built = {encoder: transcode.hls_args(tmp_path / "a.mkv", HEVC10_4K, 30, 0, tmp_path, encoder=encoder,
                                         keyframes=keyframes, mobile=mobile)
             for encoder in (gpu.CPU, gpu.NVENC, gpu.CUDA)}
    expressions = {_value(args, "-force_key_frames") for args in built.values()}
    assert expressions == {f"expr:gte(t,n_forced*{keyframes})"}
    for encoder in (gpu.NVENC, gpu.CUDA):
        args = built[encoder]
        assert _value(args, "-c:v") == "h264_nvenc" and _value(args, "-forced-idr") == "1"  # IDR = muxer cut
        assert _value(args, "-bf") == "0" and "-crf" not in args and "-tune" in args
        assert _value(args, "-hls_time") == _value(built[gpu.CPU], "-hls_time")
        assert ("-maxrate" in args) is mobile and ("-maxrate" in built[gpu.CPU]) is mobile


def test_cuda_keeps_frames_on_the_gpu(tmp_path: Path) -> None:
    args = transcode.ffmpeg_args(tmp_path / "a.mkv", HEVC10_4K, 61.5, 0, encoder=gpu.CUDA)
    assert args[args.index("-hwaccel"):args.index("-hwaccel") + len(gpu.cuda_input())] == gpu.cuda_input()
    assert args.index("-hwaccel") < args.index("-ss") < args.index("-i")
    # Input (decoder) options sized to NVDEC's 32-surface pool: without them some films decode garbage or stall.
    decoder = args[:args.index("-i")]
    assert _value(decoder, "-threads") == "2" and _value(decoder, "-extra_hw_frames") == "12"
    assert _value(args, "-vf") == ("scale_cuda=w=1920:h=1080:force_original_aspect_ratio=decrease:"
                                   "force_divisible_by=2:format=nv12:passthrough=0")
    assert "-pix_fmt" not in args  # a software format conversion cannot take CUDA frames
    small = transcode.ffmpeg_args(tmp_path / "a.mkv", AV1_1080 | {"video": {"codec": "hevc", "width": 1280,
                                                                             "height": 720}}, 0, 0, encoder=gpu.CUDA)
    assert _value(small, "-vf") == "scale_cuda=format=nv12:passthrough=0"  # 10-bit to 8-bit only, never upscaled


def test_nvenc_with_cpu_decoding(tmp_path: Path) -> None:
    args = transcode.ffmpeg_args(tmp_path / "a.mkv", AV1_1080, 0, 0, encoder=gpu.NVENC)
    assert "-hwaccel" not in args and _value(args, "-pix_fmt") == "yuv420p" and "-vf" not in args
    assert _value(args, "-cq") == str(transcode.NVENC_QUALITY) and _value(args, "-level:v") == "4.1"


@pytest.mark.parametrize(("width", "height", "scaled"), [(3840, 1606, True), (2560, 1080, True), (3840, 2160, True),
                                                          (1920, 1080, False), (1440, 1080, False)])
def test_video_fits_level_41_box(tmp_path: Path, width: int, height: int, scaled: bool) -> None:
    """Scaling by height alone made wide 4K 2583x1080: out of level 4.1, and NVENC refused it."""
    info = HEVC10_4K | {"video": {"codec": "hevc", "pix_fmt": "yuv420p10le", "width": width, "height": height}}
    for encoder in (gpu.CPU, gpu.NVENC):
        args = transcode.ffmpeg_args(tmp_path / "a.mkv", info, 0, 0, encoder=encoder)
        assert ("-vf" in args) is scaled
        if scaled:
            assert _value(args, "-vf").startswith("scale=w=1920:h=1080:force_original_aspect_ratio=decrease")


def test_copied_video_never_touches_the_gpu(tmp_path: Path) -> None:
    info = HEVC10_4K | {"copy_video": True}
    args = transcode.hls_args(tmp_path / "a.mkv", info, 0, 0, tmp_path, encoder=gpu.CUDA)
    assert _value(args, "-c:v") == "copy" and "-hwaccel" not in args


def test_vod_run_uses_the_fragment_grid_with_any_encoder(gpu_on: None, tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    built: dict[str, list[str]] = {}

    class Recorder:
        def __init__(self, encoders: list[str], build: Any, produced: Any, label: str = "",
                     stages: tuple[str, ...] = (), **_kw: Any) -> None:  # day 11: picture_out (skip-cuda mark)
            built.update({encoder: build(encoder, stages[0]) for encoder in encoders})
            self.encoder, self.returncode = encoders[0], None

        async def start(self) -> Recorder:
            return self

    # Day 5: VOD runs start through transcode.Conversion (day 4's audio stages), a gpu.Encoder.
    monkeypatch.setattr(transcode, "Conversion", Recorder)
    monkeypatch.setattr(vod, "_runs", OrderedDict())
    session = vod.VodSession("s", tmp_path / "a.mkv", HEVC10_4K | {"duration": 60.0}, 0, tmp_path,
                             tuple(map(float, range(0, 61, 6))), 0.0, tuple(map(float, range(0, 60, 6))))

    async def run() -> None:
        run = await vod._start_run(session, 3)
        assert run.proc.encoder == gpu.CUDA
        run.pacer.cancel()  # type: ignore[union-attr]

    asyncio.run(run())
    assert set(built) == {gpu.CUDA, gpu.NVENC, gpu.CPU}
    for args in built.values():
        assert _value(args, "-ss") == "18.000" and _value(args, "-start_number") == "3"
        assert _value(args, "-hls_time") == "6" and _value(args, "-force_key_frames") == "expr:gte(t,n_forced*6)"
        assert _value(args, transcode.segment_options_flag()) == "movflags=+skip_sidx:use_editlist=0"  # day 13
        assert _value(args, "-maxrate") == "8M"
    assert _value(built[gpu.CPU], "-preset") == "ultrafast" and _value(built[gpu.CPU], "-crf") == "23"


# ----- fallback


def _script(code: int, stderr: str = "", write: Path | None = None) -> list[str]:
    body = f"import sys, pathlib\nsys.stderr.write({stderr!r})\n"
    if write is not None:
        body += f"pathlib.Path({str(write)!r}).write_bytes(b'x')\n"
    return [sys.executable, "-c", body + f"sys.exit({code})"]


def _encode(encoders: list[str], scripts: dict[str, list[str]], out: Path) -> tuple[gpu.Encoder, int, list[str]]:
    tried: list[str] = []

    def build(encoder: str) -> list[str]:
        tried.append(encoder)
        return scripts[encoder]

    async def run() -> tuple[gpu.Encoder, int]:
        proc = await gpu.Encoder(encoders, build, lambda: any(out.glob("*.m4s"))).start()
        return proc, await proc.wait()

    proc, code = asyncio.run(run())
    return proc, code, tried


def test_nvenc_failure_falls_back_straight_to_cpu(gpu_on: None, tmp_path: Path) -> None:
    proc, code, tried = _encode([gpu.CUDA, gpu.NVENC, gpu.CPU], {
        gpu.CUDA: _script(1, "OpenEncodeSessionEx failed: unsupported device (2)"),
        gpu.CPU: _script(0, write=tmp_path / "seg00000.m4s"),
    }, tmp_path)
    assert tried == [gpu.CUDA, gpu.CPU] and code == 0 and proc.encoder == gpu.CPU
    assert gpu.status()["active"] == 0 and gpu._failures == 1


def test_decode_failure_tries_cpu_decoding_with_nvenc(gpu_on: None, tmp_path: Path) -> None:
    proc, code, tried = _encode([gpu.CUDA, gpu.NVENC, gpu.CPU], {
        gpu.CUDA: _script(1, "Impossible to convert between the formats supported by the filter"),
        gpu.NVENC: _script(0, write=tmp_path / "seg00000.m4s"),
    }, tmp_path)
    assert tried == [gpu.CUDA, gpu.NVENC] and code == 0 and proc.encoder == gpu.NVENC
    assert gpu._failures == 0  # the GPU worked in the end


def test_session_limit_is_load_not_a_broken_gpu(gpu_on: None, tmp_path: Path) -> None:
    _proc, code, tried = _encode([gpu.NVENC, gpu.CPU], {
        gpu.NVENC: _script(1, "OpenEncodeSessionEx failed: out of memory (10)"),
        gpu.CPU: _script(0, write=tmp_path / "seg00000.m4s"),
    }, tmp_path)
    assert tried == [gpu.NVENC, gpu.CPU] and code == 0 and gpu._failures == 0


def test_failure_after_output_is_not_retried(gpu_on: None, tmp_path: Path) -> None:
    """A fallback restarting after segments exist would splice two encoders into one run."""
    proc, code, tried = _encode([gpu.NVENC, gpu.CPU], {
        gpu.NVENC: _script(1, "Error while decoding stream", write=tmp_path / "seg00000.m4s"),
    }, tmp_path)
    assert tried == [gpu.NVENC] and code == 1 and proc.returncode == 1
    assert "decoding" in proc.stderr_tail


def test_repeated_failures_switch_the_gpu_off_until_a_recheck(gpu_on: None, device: None, tmp_path: Path,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    for _ in range(gpu.FAILURE_LIMIT):
        _encode([gpu.NVENC, gpu.CPU], {gpu.NVENC: _script(1, "CUDA_ERROR_NO_DEVICE"), gpu.CPU: _script(0)}, tmp_path)
    assert not gpu.status()["encode"] and "switched off" in gpu.status()["reason"]
    assert asyncio.run(gpu.chain(HEVC10_4K)) == [gpu.CPU]
    fake = FakeRun()
    monkeypatch.setattr(gpu.subprocess, "run", fake)
    monkeypatch.setattr(gpu, "_recheck_at", 0.5)  # monotonic time long past
    asyncio.run(gpu.ready())
    assert fake.calls  # re-detected


def test_kill_during_startup_stops_the_chain(gpu_on: None, tmp_path: Path) -> None:
    tried: list[str] = []

    def build(encoder: str) -> list[str]:
        tried.append(encoder)
        return [sys.executable, "-c", "import time; time.sleep(30)"]

    async def run() -> int:
        proc = await gpu.Encoder([gpu.NVENC, gpu.CPU], build, lambda: False).start()
        assert proc.returncode is None
        proc.kill()
        return await proc.wait()

    assert asyncio.run(run()) != 0 and tried == [gpu.NVENC] and gpu.status()["active"] == 0


def test_progressive_stream_falls_back_before_its_first_byte(gpu_on: None, tmp_path: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    tried: list[str] = []

    def fake_args(*_a: Any, encoder: str = gpu.CPU) -> list[str]:
        tried.append(encoder)
        if encoder == gpu.CPU:
            return [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'fmp4')"]
        return _script(1, "InitializeEncoder failed: invalid param (8): Invalid Level.")

    monkeypatch.setattr(transcode, "ffmpeg_args", fake_args)

    async def run() -> bytes:
        return b"".join([chunk async for chunk in transcode.stream(tmp_path / "a.mkv", HEVC10_4K, 0, 0)])

    assert asyncio.run(run()) == b"fmp4" and tried == [gpu.CUDA, gpu.CPU] and gpu.status()["active"] == 0


def test_hls_session_reports_its_encoder(gpu_on: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_args(path: Any, info: Any, start: float, audio: int, directory: Path, encoder: str = gpu.CPU) -> list[str]:
        if encoder == gpu.CUDA:
            return _script(1, "Failed setup for format cuda: hwaccel initialisation returned error.")
        return [sys.executable, "-c", f"import pathlib, time; pathlib.Path({str(directory)!r}, 'seg00000.m4s')"
                ".write_bytes(b'x'); time.sleep(30)"]

    monkeypatch.setattr(transcode, "hls_args", fake_args)
    monkeypatch.setattr(transcode, "_hls_reaper", None)

    async def run() -> str:
        session = await transcode.start_hls(tmp_path / "a.mkv", HEVC10_4K, 0, 0, tmp_path / "hls", 1)
        try:
            for _ in range(100):
                if session.process.encoder == gpu.NVENC and session.process.returncode is None:
                    break
                await asyncio.sleep(0.05)
            return session.process.encoder
        finally:
            await transcode.stop_all_hls()

    assert asyncio.run(run()) == gpu.NVENC and gpu.status()["active"] == 0


# ----- real GPU (opt-in)


@pytest.mark.skipif(os.environ.get("CLEARSTREAM_TEST_GPU") != "1" or shutil.which("ffmpeg") is None,
                    reason="set CLEARSTREAM_TEST_GPU=1 on a machine with an NVIDIA GPU")
def test_real_nvenc_cuts_segments_where_libx264_does(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLEARSTREAM_GPU", "auto")
    found = gpu.detect()
    assert found.encode, found.reason
    source = tmp_path / "source.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=2560x1080:r=24000/1001:d=40",  # noqa: S603, S607
                    "-f", "lavfi", "-i", "sine=d=40", "-pix_fmt", "yuv420p10le", "-c:v", "libx265", "-x265-params",
                    "log-level=error", "-c:a", "ac3", str(source)], check=True)
    info = transcode.plan(transcode._run_ffprobe(source), "video/x-matroska")
    durations = {}
    for encoder in [gpu.CPU, gpu.NVENC] + ([gpu.CUDA] if found.decode else []):
        out = tmp_path / encoder
        out.mkdir()
        args = transcode.hls_args(source, info, 0, 0, out, encoder=encoder, keyframes=6, mobile=True)
        args[args.index("-hls_time") + 1] = "6"
        subprocess.run(args, check=True)  # noqa: S603
        durations[encoder] = re.findall(r"#EXTINF:([\d.]+)", (out / "index.m3u8").read_text())
        width = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height",  # noqa: S603, S607
                                "-of", "csv=p=0", str(out / "init.mp4")], capture_output=True, text=True, check=True)
        assert width.stdout.split()[0] == "1920,810"
    assert len(set(map(tuple, durations.values()))) == 1, durations
