"""Graphics team, 2026-12-27 (docs/GPU-ENCODING.md "Mid-film fallback"): a GPU run that dies after it wrote output
marks its film (``transcode.mark_gpu_lost``), so the player's restart at the same place (vod's encoder-ended 404)
converts on the CPU; other films keep the GPU, and the mark ends after GPU_LOST_SECONDS."""

from __future__ import annotations

import signal
import sys
from pathlib import Path

import pytest

from app import gpu, transcode
from tests.test_d8_server import COPY, nvenc  # noqa: F401 - shared fixture
from tests.test_d10_server import _until

pytestmark = pytest.mark.usefixtures("fresh_playback")

H264 = {"copy_video": False, "video": {"codec": "h264", "pix_fmt": "yuv420p"}}

# Writes the first segment, then dies the way a GPU hang does (the message names the GPU).
_DIES = """
import pathlib, sys, time
d = pathlib.Path(sys.argv[1])
(d / "init.mp4").write_bytes(b"init")
(d / "seg00000.m4s").write_bytes(b"segment-0")
time.sleep(0.3)
sys.stderr.write("[h264_nvenc @ 0x1] OpenEncodeSessionEx failed: CUDA_ERROR_LAUNCH_FAILED\\n")
sys.exit(1)
"""


@pytest.mark.anyio
async def test_a_gpu_run_that_dies_mid_film_sends_that_film_to_the_cpu(anyio_backend, tmp_path: Path,
                                                                       nvenc) -> None:  # noqa: F811
    film = tmp_path / "film.mkv"
    assert await transcode.encoders(H264, film) == [gpu.CUDA, gpu.NVENC, gpu.CPU]
    proc = transcode.Conversion([gpu.NVENC, gpu.CPU], lambda _e, _s: [sys.executable, "-c", _DIES, str(tmp_path)],
                                lambda: any(tmp_path.glob("seg*.m4s")), label="film.mkv",
                                gpu_lost_out=lambda named: transcode.mark_gpu_lost(film, named))  # as start_hls / vod pass it
    await proc.start()
    await _until(lambda: proc.returncode is not None)
    assert proc.gpu_lost and proc.returncode == 1
    assert transcode.skips_gpu(film), "before: nothing remembered, the restart died on the GPU again"
    assert await transcode.encoders(H264, film) == [gpu.CPU], "the same place again, on the CPU"
    assert await transcode.encoders(transcode.low_plan(COPY), film) == [], "a GPU-only low: refused, the copy plays"
    assert await transcode.encoders(H264, tmp_path / "other.mkv") == [gpu.CUDA, gpu.NVENC, gpu.CPU], "only this film"
    transcode._gpu_lost[str(film)] -= transcode.GPU_LOST_SECONDS + 1
    assert await transcode.encoders(H264, film) == [gpu.CUDA, gpu.NVENC, gpu.CPU], "the mark ends"


@pytest.mark.anyio
async def test_a_killed_gpu_run_marks_nothing(anyio_backend, tmp_path: Path, nvenc) -> None:  # noqa: F811
    """A seek or a stop kills the run: not a GPU death."""
    film = tmp_path / "film.mkv"
    proc = transcode.Conversion([gpu.NVENC, gpu.CPU], lambda _e, _s: [sys.executable, "-c", _DIES, str(tmp_path)],
                                lambda: any(tmp_path.glob("seg*.m4s")), label="film.mkv",
                                gpu_lost_out=lambda named: transcode.mark_gpu_lost(film, named))
    await proc.start()
    await _until(lambda: any(tmp_path.glob("seg*.m4s")))
    proc.kill()
    await proc.wait()
    assert not proc.gpu_lost and not transcode.skips_gpu(film)


@pytest.mark.anyio
@pytest.mark.parametrize("said", ["[matroska @ 0x1] Invalid data found when processing input",  # the file's
                                  "[h264_nvenc @ 0x1] OpenEncodeSessionEx failed: out of memory"])  # load
async def test_a_death_that_doesnt_name_the_gpu_keeps_the_gpu(anyio_backend, tmp_path: Path, nvenc,  # noqa: F811
                                                               said: str) -> None:
    """Playback's review: a damaged film, a full disk or the driver's session limit is not a broken GPU; the
    restart at the same place keeps the GPU (a 4K film on libx264 may not keep up)."""
    film = tmp_path / "film.mkv"
    script = _DIES.replace("[h264_nvenc @ 0x1] OpenEncodeSessionEx failed: CUDA_ERROR_LAUNCH_FAILED", said)
    proc = transcode.Conversion([gpu.NVENC, gpu.CPU], lambda _e, _s: [sys.executable, "-c", script, str(tmp_path)],
                                lambda: any(tmp_path.glob("seg*.m4s")), label="film.mkv",
                                gpu_lost_out=lambda named: transcode.mark_gpu_lost(film, named))
    await proc.start()
    await _until(lambda: proc.returncode is not None)
    assert proc.returncode == 1 and proc.died_mid_film
    assert not proc.gpu_lost and not transcode.skips_gpu(film), "before: any death after output marked the film"
    assert await transcode.encoders(H264, film) == [gpu.CUDA, gpu.NVENC, gpu.CPU]


_SILENT = _DIES.replace('sys.stderr.write("[h264_nvenc @ 0x1] OpenEncodeSessionEx failed: CUDA_ERROR_LAUNCH_FAILED\\n")\n'
                        "sys.exit(1)", "import os, signal; os.kill(os.getpid(), signal.SIGSEGV)")


@pytest.mark.anyio
async def test_a_second_silent_death_sends_the_film_to_the_cpu_for_a_while(anyio_backend, tmp_path: Path,
                                                                           nvenc) -> None:  # noqa: F811
    """Lead, 2026-12-27: a driver crash or a signal names nothing, so the restart keeps the GPU; a second such death
    within GPU_RETRY_SECONDS converts the film on the CPU for GPU_RETRY_CPU_SECONDS (not 6 h), so it can't die at
    the same place forever."""
    assert "SIGSEGV" in _SILENT
    film = tmp_path / "film.mkv"

    async def dies() -> transcode.Conversion:
        for seg in tmp_path.glob("seg*.m4s"):
            seg.unlink()
        proc = transcode.Conversion([gpu.NVENC, gpu.CPU], lambda _e, _s: [sys.executable, "-c", _SILENT, str(tmp_path)],
                                    lambda: any(tmp_path.glob("seg*.m4s")), label="film.mkv",
                                    gpu_lost_out=lambda named: transcode.mark_gpu_lost(film, named))
        await proc.start()
        await _until(lambda: proc.returncode is not None)
        assert proc.died_mid_film and not proc.gpu_lost
        return proc

    await dies()
    assert not transcode.skips_gpu(film), "the first: the restart keeps the GPU"
    await dies()
    assert transcode.skips_gpu(film), "before: it restarted on the GPU and died at the same place again, forever"
    assert await transcode.encoders(H264, film) == [gpu.CPU]
    transcode._gpu_lost[str(film)] -= transcode.GPU_RETRY_CPU_SECONDS + 1
    assert not transcode.skips_gpu(film), "an hour, not six"
    transcode.mark_gpu_lost(film, False)
    assert not transcode.skips_gpu(film), "the count started again"


# Writes the first segment, then keeps converting until we stop it.
_LIVES = """
import pathlib, sys, time
d = pathlib.Path(sys.argv[1])
(d / "init.mp4").write_bytes(b"init")
(d / "seg00000.m4s").write_bytes(b"segment-0")
time.sleep(30)
"""


async def _stop_ours(proc: transcode.Conversion, how: str) -> None:
    """Each way the app itself ends a run after its output (vod.py and transcode.py, desk review #1106 r1)."""
    if how == "sound switch":  # ``check_sound`` -> ``Conversion.switch``: the run is started again on the next stage
        assert await proc.switch("silent")
        await _until(lambda: proc.stage == "silent")
    elif how == "paused":  # ``stop_hls``: a SIGSTOPped run killed as it is
        proc.send_signal(signal.SIGSTOP)
    elif how == "resumed":  # vod ``_stop_run`` (a seek, a quality change, a restart): SIGCONT, then the kill
        proc.send_signal(signal.SIGSTOP)
        proc.send_signal(signal.SIGCONT)
    proc.kill()  # every other stop: a seek, a stop, a quality change, a step-down, a retired run
    await proc.wait()


@pytest.mark.anyio
@pytest.mark.parametrize("how", ["kill", "paused", "resumed", "sound switch"])
async def test_our_own_stop_is_never_a_gpu_death(anyio_backend, tmp_path: Path, nvenc,  # noqa: F811
                                                 monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    """Desk review #1106 r1 (blocking): ``switch`` killed the run without saying it was ours, so a sound-track change
    after the first output counted as the GPU dying mid-film: the film's mark (a second within GPU_RETRY_SECONDS: an
    hour on the CPU) and a step towards switching the GPU off. Twice per film, so the second would mark it."""
    monkeypatch.setattr(gpu, "_deaths", 0)
    film = tmp_path / "film.mkv"
    marks: list[bool] = []
    for _ in range(2):
        for old in tmp_path.glob("seg*.m4s"):
            old.unlink()
        proc = transcode.Conversion([gpu.NVENC, gpu.CPU], lambda _e, _s: [sys.executable, "-c", _LIVES, str(tmp_path)],
                                    lambda: any(tmp_path.glob("seg*.m4s")), label="film.mkv",
                                    stages=("decode", "silent"), gpu_lost_out=lambda named: (
                                        marks.append(named), transcode.mark_gpu_lost(film, named)))
        await proc.start()
        await _until(lambda: any(tmp_path.glob("seg*.m4s")))  # its first output
        await _stop_ours(proc, how)
        assert not proc.died_mid_film and not proc.gpu_lost
    assert marks == [], "before: the sound switch's kill was a GPU death, gpu_lost_out(False) each time"
    assert not transcode.skips_gpu(film), "before: the second switch sent the film to the CPU for an hour"
    assert gpu._deaths == 0
