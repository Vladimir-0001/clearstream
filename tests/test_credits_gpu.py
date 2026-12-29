"""#122 part 2: the credits scan decodes on the GPU when one is free, and on the CPU otherwise or after any GPU error."""

import subprocess
import threading
import time
from pathlib import Path

import pytest

from app import credits, gpu, transcode
from tests.test_credits import _episode, _probe

HEVC10 = {"codec": "hevc", "pix_fmt": "yuv420p10le"}
H264 = {"codec": "h264", "pix_fmt": "yuv420p"}
CUDA = credits.HwDecode(gpu.CUDA, tuple(gpu.cuda_input()), "p010le")


@pytest.fixture(autouse=True)
def _gpu_not_resting(monkeypatch):
    monkeypatch.setattr(credits, "_gpu_rest_until", 0.0)


def _found(monkeypatch, vendor: str = gpu.NVIDIA, active: int = 0, **extra) -> None:
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True, reason="ok", vendor=vendor, **extra))
    monkeypatch.setattr(gpu, "_active", active)


def test_gpu_args_decode_there_and_download_only_the_picked_frames():
    cpu = credits._args(Path("a.mkv"), 10.0, credits.DENSE_STEP, True, 2)
    hw = credits._args(Path("a.mkv"), 10.0, credits.DENSE_STEP, True, 2, CUDA)
    assert hw[hw.index("-hwaccel") + 1] == "cuda" and hw.index("-hwaccel") < hw.index("-i")
    assert hw[hw.index("-vf") + 1] == ("fps=fps=1/1:start_time=0:round=up,hwdownload,format=p010le,"
                                       "scale=64:36:flags=area:out_range=full,format=gray")
    vf = cpu.index("-vf") + 1
    head, at = len(CUDA.input), cpu.index("-threads") + 2
    assert hw[:at] + hw[at + head:vf + head] + hw[vf + head + 1:] == cpu[:vf] + cpu[vf + 1:], \
        "only the GPU input and the download differ"
    assert hw[at:at + head] == list(CUDA.input)
    assert "hwdownload" not in " ".join(cpu) and "-hwaccel" not in cpu, "the CPU pass is as before"
    # The pass's skips stay: the keyframe pass reads only keyframes on the GPU too.
    keys = credits._args(Path("a.mkv"), 10.0, hw=CUDA)
    assert keys[keys.index("-skip_frame") + 1] == "nokey"


def test_nvidia_decodes_a_4k_hevc_scan_without_taking_a_slot(monkeypatch):
    _found(monkeypatch)
    hw = credits._decoder(HEVC10)
    assert hw is not None and hw.encoder == gpu.CUDA and hw.download == "p010le"
    assert list(hw.input) == gpu.cuda_input()
    assert gpu._active == 0, "a scan never counts against viewers"


def test_intel_decodes_through_its_proven_render_node(monkeypatch):
    _found(monkeypatch, gpu.INTEL, node="/dev/dri/renderD129")
    hw = credits._decoder(H264)
    assert hw is not None and hw.encoder == gpu.VAAPI and hw.download == "nv12"
    assert list(hw.input) == gpu.vaapi_input("/dev/dri/renderD129")
    assert gpu._active == 0


@pytest.mark.parametrize("case", ["no gpu", "viewer on it", "cannot decode", "no video"])
def test_the_cpu_decodes_when_the_gpu_is_not_free_for_it(monkeypatch, case):
    _found(monkeypatch, active=1 if case == "viewer on it" else 0)
    if case == "no gpu":
        monkeypatch.setattr(gpu, "_status", None)
    video = {"codec": "h264", "pix_fmt": "yuv422p10le"} if case == "cannot decode" else HEVC10
    assert credits._decoder(None if case == "no video" else video) is None
    assert gpu._active == (1 if case == "viewer on it" else 0), "no slot taken"


def _ffmpeg(monkeypatch, gpu_result):
    """The CPU's ``subprocess.run`` gives 3 frames; the GPU run gives ``gpu_result`` (frames' bytes, None for "a viewer
    took the GPU", or an error to raise)."""
    calls: list[tuple[list[str], float]] = []

    def run(args, capture_output, timeout, check):
        calls.append((args, timeout))
        return subprocess.CompletedProcess(args, 0, bytes(64 * 36 * 3), b"")

    def read_gpu(args, prefix, timeout):
        calls.append(([*prefix, *args], timeout))
        if isinstance(gpu_result, BaseException):
            raise gpu_result
        return None if gpu_result is None else credits._split(gpu_result)
    monkeypatch.setattr(credits.subprocess, "run", run)
    monkeypatch.setattr(credits, "_read_gpu", read_gpu)
    return calls


@pytest.mark.parametrize("gpu_result", [
    subprocess.CalledProcessError(1, "ffmpeg", stderr=b"Failed setup for format cuda: hwaccel initialisation"),
    FileNotFoundError(), b"", None], ids=["ffmpeg error", "no ffmpeg", "no frames", "a viewer took the gpu"])
def test_any_gpu_failure_reads_the_pass_again_on_the_cpu(monkeypatch, gpu_result):
    calls = _ffmpeg(monkeypatch, gpu_result)
    frames = credits._frames(Path("a.mkv"), 10.0, 1, True, ("nice",), hw=CUDA)
    assert len(frames) == 3
    assert ["-hwaccel" in args for args, _ in calls] == [True, False]
    assert all(args[0] == "nice" for args, _ in calls), "low priority on both"
    assert calls[1][1] <= credits.TIMEOUT, "no higher time limit: the CPU gets what is left"


def test_a_pass_that_starts_with_a_viewer_on_the_gpu_stays_on_the_cpu(monkeypatch):
    """The scan began on the GPU, a viewer came during the keyframe pass: the dense pass never goes back to it."""
    calls = _ffmpeg(monkeypatch, bytes(64 * 36 * 2))
    _found(monkeypatch, active=1)
    assert len(credits._frames(Path("a.mkv"), 10.0, 1, True, (), hw=CUDA)) == 3
    assert ["-hwaccel" in args for args, _ in calls] == [False]


def test_a_gpu_hang_is_cut_short_and_the_cpu_reads_the_pass(monkeypatch):
    """Desk r1 #2: a hung GPU pass gets GPU_TIMEOUT, not the scan's whole TIMEOUT, and the CPU still gets a verdict."""
    calls = _ffmpeg(monkeypatch, subprocess.TimeoutExpired("ffmpeg", credits.GPU_TIMEOUT))
    assert len(credits._frames(Path("a.mkv"), 10.0, 1, True, ("nice",), hw=CUDA)) == 3
    assert ["-hwaccel" in args for args, _ in calls] == [True, False]
    assert calls[0][1] == credits.GPU_TIMEOUT < credits.TIMEOUT / 4, "the GPU try is capped well below TIMEOUT"
    assert credits.TIMEOUT - credits.GPU_TIMEOUT - 5 < calls[1][1] <= credits.TIMEOUT, "the CPU gets what is left"


@pytest.mark.parametrize("gpu_result", [subprocess.TimeoutExpired("ffmpeg", 90.0), FileNotFoundError(), b""],
                         ids=["hang", "error", "no frames"])
def test_after_a_gpu_failure_scans_stay_on_the_cpu_for_a_while(monkeypatch, gpu_result):
    """Desk r1 #2: an iGPU hang tends to hang again. The next pass of the same scan (the dense one) and the next scans
    stay off the GPU for GPU_REST; after that the GPU is tried again."""
    _found(monkeypatch)
    calls = _ffmpeg(monkeypatch, gpu_result)
    credits._frames(Path("a.mkv"), 10.0, 1, False, (), hw=CUDA)  # the keyframe pass fails on the GPU
    credits._frames(Path("a.mkv"), 10.0, 1, True, (), hw=CUDA)  # the dense pass, same scan
    assert ["-hwaccel" in args for args, _ in calls] == [True, False, False]
    assert credits._decoder(HEVC10) is None, "the next scan does not pick the GPU"
    assert credits._gpu_resting()
    monkeypatch.setattr(credits, "_gpu_rest_until", time.monotonic() - 1)
    assert credits._decoder(HEVC10) is not None, "after GPU_REST the GPU is tried again"


def test_a_scan_that_gave_way_to_a_viewer_does_not_rest_the_gpu(monkeypatch):
    _ffmpeg(monkeypatch, None)
    credits._frames(Path("a.mkv"), 10.0, 1, True, (), hw=CUDA)
    assert not credits._gpu_resting()


def test_full_range_video_stays_on_the_cpu(monkeypatch):
    """Desk r1 nit 4: none of the 12 measured files was yuvj; its range through hwdownload is unproven."""
    _found(monkeypatch)
    assert credits._decoder({"codec": "h264", "pix_fmt": "yuvj420p"}) is None
    assert credits._decoder(H264) is not None


def test_gpu_frames_are_used_as_they_come(monkeypatch):
    calls = _ffmpeg(monkeypatch, bytes(64 * 36 * 2))
    assert len(credits._frames(Path("a.mkv"), 10.0, 1, True, (), hw=CUDA)) == 2
    assert len(calls) == 1


def test_the_player_scan_decodes_on_the_gpu_and_never_claims_it(authed, monkeypatch):
    mid = _episode(authed)
    _probe(monkeypatch)  # h264 yuv420p
    credits._memory.clear()
    _found(monkeypatch)
    seen = []

    def detect(path, duration, prefix=(), hw=None):
        seen.append((hw, gpu._active))
        return duration - 75.0, True
    monkeypatch.setattr(credits, "detect_ending", detect)
    assert authed.get(f"/api/media/{mid}/credits").json()["start"] == 1725.0
    assert [(hw.encoder, hw.download, active) for hw, active in seen] == [(gpu.CUDA, "nv12", 0)]
    assert gpu._active == 0


def test_two_viewers_starting_during_a_scan_both_get_the_chip(authed, monkeypatch):
    """A viewer always wins: with 2 chip slots, a running scan leaves both to viewers."""
    mid = _episode(authed)
    _probe(monkeypatch)
    credits._memory.clear()
    _found(monkeypatch)
    monkeypatch.setenv("CLEARSTREAM_GPU_MAX_SESSIONS", "2")
    viewers = []

    def detect(path, duration, prefix=(), hw=None):
        assert hw is not None, "the scan is on the GPU"
        viewers.extend([gpu.claim(gpu.CUDA), gpu.claim(gpu.CUDA)])
        return duration - 75.0, True
    monkeypatch.setattr(credits, "detect_ending", detect)
    assert authed.get(f"/api/media/{mid}/credits").json()["start"] == 1725.0
    assert viewers == [True, True]
    assert gpu._active == 2, "the scan's end gives back nothing it did not take"


def test_a_failed_gpu_scan_leaves_the_slots_alone(authed, monkeypatch):
    mid = _episode(authed)
    _probe(monkeypatch)
    credits._memory.clear()
    _found(monkeypatch)

    def broken(*_args, **_kwargs):
        raise subprocess.CalledProcessError(1, "ffmpeg")
    monkeypatch.setattr(credits, "detect_ending", broken)
    assert authed.get(f"/api/media/{mid}/credits").json()["start"] is None
    assert gpu._active == 0


def test_a_viewer_on_the_gpu_keeps_the_scan_on_the_cpu(authed, monkeypatch):
    mid = _episode(authed)
    _probe(monkeypatch)
    credits._memory.clear()
    _found(monkeypatch, active=1)
    decoders = []
    monkeypatch.setattr(credits, "detect_ending", lambda _p, d, _x=(), hw=None: decoders.append(hw) or (d - 75.0, True))
    assert authed.get(f"/api/media/{mid}/credits").json()["start"] == 1725.0
    assert gpu._active == 1
    assert decoders == [None], "a viewer on the chip: the scan decodes on the cpu"


def _slow_ffmpeg(seconds: int) -> list[str]:
    """A real ffmpeg that writes grey 64x36 frames at real-time speed (``-re``), standing in for a long GPU pass."""
    return ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-re", "-f", "lavfi", "-i",
            f"testsrc2=size=64x36:rate=10:duration={seconds}", "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"]


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg not installed")
def test_a_viewer_who_starts_stops_the_scans_gpu_ffmpeg_within_a_second(monkeypatch):
    _found(monkeypatch)
    started: list[subprocess.Popen] = []
    real_popen = subprocess.Popen

    def popen(*args, **kwargs):
        started.append(real_popen(*args, **kwargs))
        return started[-1]
    monkeypatch.setattr(credits.subprocess, "Popen", popen)
    result: list[object] = []
    scan = threading.Thread(target=lambda: result.append(credits._read_gpu(_slow_ffmpeg(60), ("nice",), 600)))
    scan.start()
    time.sleep(1.0)
    assert started and started[0].poll() is None, "the scan's ffmpeg is decoding"
    assert gpu.claim(gpu.CUDA), "the viewer gets the chip"
    took = time.monotonic()
    started[0].wait(timeout=5)
    gone_ms = round((time.monotonic() - took) * 1000)
    # It looks every YIELD_POLL (0.25 s), then kills: ~0.3 s here. 2 s leaves room for a paused CI worker.
    assert started[0].returncode is not None and gone_ms <= 2000, f"the scan's ffmpeg is gone within ~1 s ({gone_ms} ms)"
    scan.join(5)
    assert result == [None], "the pass gave way; the caller reads it on the CPU"
    gpu.release(gpu.CUDA)


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg not installed")
def test_a_hung_gpu_ffmpeg_is_killed_at_its_limit(monkeypatch):
    _found(monkeypatch)
    started: list[subprocess.Popen] = []
    real_popen = subprocess.Popen

    def popen(*args, **kwargs):
        started.append(real_popen(*args, **kwargs))
        return started[-1]
    monkeypatch.setattr(credits.subprocess, "Popen", popen)
    began = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        credits._read_gpu(_slow_ffmpeg(60), (), 1.0)
    assert time.monotonic() - began < 3 and started[0].poll() is not None, "killed, not left running"


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg not installed")
def test_with_no_viewer_the_gpu_read_gives_every_frame(monkeypatch):
    _found(monkeypatch)
    frames = credits._read_gpu(_slow_ffmpeg(1), (), 600)
    assert len(frames) == 10 and all(len(f) == 64 * 36 for f in frames)
    with pytest.raises(subprocess.CalledProcessError):
        credits._read_gpu(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "no-such-input.mkv",
                           "-f", "null", "-"], (), 600)


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg not installed")
def test_a_real_gpu_failure_gives_the_cpu_frames(tmp_path: Path):
    clip = tmp_path / "Show.S01E01.mkv"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",  # noqa: S603, S607
                    "testsrc2=size=320x180:rate=10:duration=12", "-c:v", "libx264", "-g", "10", "-pix_fmt", "yuv420p",
                    str(clip)], check=True, timeout=120)
    broken = credits.HwDecode(gpu.CUDA, ("-hwaccel", "no-such-hwaccel"), "nv12")
    cpu = credits._frames(clip, 0.0, 1, True, ())
    assert len(cpu) >= 10
    assert credits._frames(clip, 0.0, 1, True, (), hw=broken) == cpu
