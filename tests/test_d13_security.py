"""Day 13 security fixes (pentest cycle 13; docs/SECURITY.md "Day 13: PT-41 and PT-42").

1. PT-41: the event-HLS start limit (20 per 10 s) was per sign-in, and an account may hold any number of sign-ins, so
   10 sign-ins of one account started 200 encoders per 10 s. The account now has a budget beside it
   (``media.HLS_ACCOUNT_FACTOR`` times a sign-in's, 40 per 10 s); a sign-in's own 429 is unchanged.
2. PT-42: ``gpu.failed`` counted a decode-side out-of-memory (``CUDA_ERROR_OUT_OF_MEMORY`` from NVDEC's frame pool for
   a large in-range stream) as a broken GPU, so three forced re-encodes switched NVENC off for the house. Running out
   of memory is load now (``gpu._GPU_MEMORY``), like the session limit; device, driver and session errors still count.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import pytest

from app import gpu, transcode
from app.routers import media
from tests.conftest import login
from tests.test_transcode import mkv_client  # noqa: F401

_LONG_HLS = """
import pathlib, sys, time
d = pathlib.Path(sys.argv[1])
(d / "init.mp4").write_bytes(b"init")
for i in range(3):
    (d / f"seg{i:05d}.m4s").write_bytes(b"segment")
lines = "".join(f"#EXTINF:6.0,\\nseg{i:05d}.m4s\\n" for i in range(3))
(d / "index.m3u8.tmp").write_text("#EXTM3U\\n#EXT-X-MAP:URI=\\"init.mp4\\"\\n" + lines)
(d / "index.m3u8.tmp").rename(d / "index.m3u8")
time.sleep(30)
"""


@pytest.fixture
def copies(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Each event encoder start: a stand-in that lists 18 s at once and runs on (killed when replaced)."""
    spawned: list[dict[str, Any]] = []

    def fake_args(path: Path | str, info: dict[str, Any], start: float, audio_index: int, directory: Path, *,
                  encoder: str = gpu.CPU, keyframes: int = transcode.HLS_SEGMENT_SECONDS, mobile: bool = False,
                  audio_stage: str = transcode.AUDIO_STAGES[0], all_audio: bool = False) -> list[str]:
        spawned.append(info)
        return [sys.executable, "-c", _LONG_HLS, str(directory)]

    monkeypatch.setattr(transcode, "hls_args", fake_args)
    return spawned


@pytest.fixture
def no_gpu(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=False, decode=False, reason="test: no GPU"))
    monkeypatch.setattr(media, "HLS_START_WINDOW", 120.0)  # a slow host can't age the first starts out of the window


def _ask(client: Any, mid: int, start: float) -> Any:
    return client.get(f"/api/media/{mid}/hls", params={"start": start})


def _account_limit() -> int:
    return getattr(media, "HLS_ACCOUNT_FACTOR", 2) * media.HLS_STARTS_PER_WINDOW


# ----- 1. PT-41: one account, many sign-ins


@pytest.mark.usefixtures("fresh_playback", "no_gpu")
def test_ten_sign_ins_of_one_account_share_the_account_s_budget(mkv_client, copies) -> None:  # noqa: F811
    """The pentest's shape: 10 sign-ins of one member, each asking far-apart starts. HEAD: 50 of 50 started (200 per
    10 s for 10 sign-ins); now 40, then 429 with Retry-After for every screen of that account, starting nothing."""
    client, mid = mkv_client
    assert media.HLS_STARTS_PER_WINDOW == 20 and _account_limit() == 40, "production's numbers"
    answers = []
    for signin in range(10):
        login(client)  # a fresh sign-in of the same account (another device code, another login)
        answers += [_ask(client, mid, start=signin * 1000 + n * 100) for n in range(5)]
    codes = [r.status_code for r in answers]
    assert codes == [200] * 40 + [429] * 10, codes
    assert len(copies) == 40, "no encoder start past the account's budget"
    refused = answers[40]
    retry = int(refused.headers["Retry-After"])
    assert 1 <= retry <= 121 and refused.json()["detail"] == (
        f"This account's screens started films 40 times in a few seconds. Try again in {retry} seconds.")
    running = set(transcode._hls)
    login(client)
    assert _ask(client, mid, start=99_000).status_code == 429, "a new sign-in doesn't get a fresh budget"
    assert set(transcode._hls) == running and len(copies) == 40, "a refused start stops nothing"


@pytest.mark.usefixtures("fresh_playback", "no_gpu")
def test_three_real_screens_of_one_account_at_their_busiest_never_hit_it(mkv_client, copies) -> None:  # noqa: F811
    """Guard: the day-12 measurements of each player's busiest normal 10 s (web 11 asks for ten quick → taps, TV 14,
    Android 5), all three screens of one account in the same window: every start is answered."""
    client, mid = mkv_client
    asks = {"web": 11, "tv": 14, "android": 5}
    answers = []
    for screen, n in asks.items():
        login(client)
        answers += [(screen, _ask(client, mid, start=1000 * len(answers) + 100 * k)) for k in range(n)]
    assert [s for s, r in answers if r.status_code != 200] == [], [r.text for _s, r in answers if r.status_code != 200]
    assert len(copies) == sum(asks.values()) == 30 < _account_limit()


@pytest.mark.usefixtures("fresh_playback", "no_gpu")
def test_one_sign_in_still_hits_its_own_limit_first(mkv_client, copies, monkeypatch) -> None:  # noqa: F811
    """Guard: a sign-in past its own budget gets its own 429 (the screen's words), and those refusals leave the
    account's budget for its other screens. With 5 per sign-in (the sandbox's ``--start-limit`` path; the account's
    scales with it): A 5 started + 5 refused, B still starts its 5."""
    monkeypatch.setattr(media, "HLS_STARTS_PER_WINDOW", 5)
    client, mid = mkv_client
    login(client)
    first = [_ask(client, mid, start=n * 100) for n in range(10)]
    assert [r.status_code for r in first] == [200] * 5 + [429] * 5
    retry = int(first[5].headers["Retry-After"])
    assert first[5].json()["detail"] == (
        f"This screen started the film 5 times in a few seconds. Try again in {retry} seconds.")
    login(client)
    assert [_ask(client, mid, start=5000 + n * 100).status_code for n in range(5)] == [200] * 5
    assert len(copies) == 10


# ----- 2. PT-42: the GPU out of memory is load


@pytest.fixture
def gpu_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLEARSTREAM_GPU", "auto")
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True, reason="test"))
    monkeypatch.setattr(gpu, "_failures", 0)
    monkeypatch.setattr(gpu, "_recheck_at", 0.0)


# ffmpeg's own words (ff_cuda_check: "<call> failed -> <CUDA_ERROR_*>: <text>") for NVDEC running out of memory on a
# large in-range stream, and the pentest's frame-pool line (pt13/probe_gpu.py, A1).
DECODE_OOM = ("[hevc @ 0x0] cuvidCreateDecoder(&decoder->decoder, params) failed -> CUDA_ERROR_OUT_OF_MEMORY: out of "
              "memory\n[hevc @ 0x0] Failed setup for format cuda: hwaccel initialisation returned error.\n")
FRAME_OOM = ("[hevc @ 0x0] Failed to allocate CUDA frame: CUDA_ERROR_OUT_OF_MEMORY\n"
             "[hevc @ 0x0] Failed setup for format cuda: hwaccel initialisation returned error.\n")
POOL_OOM = ("[AVHWFramesContext @ 0x0] cuMemAlloc(&data, size) failed -> CUDA_ERROR_OUT_OF_MEMORY: out of memory\n"
            "[hevc @ 0x0] Failed setup for format cuda: hwaccel initialisation returned error.\n")
ENCODE_OOM = "[h264_nvenc @ 0x0] InitializeEncoder failed: out of memory (10)\n"


def _script(code: int, stderr: str = "", write: Path | None = None) -> list[str]:
    body = f"import sys, pathlib\nsys.stderr.write({stderr!r})\n"
    if write is not None:
        body += f"pathlib.Path({str(write)!r}).write_bytes(b'x')\n"
    return [sys.executable, "-c", body + f"sys.exit({code})"]


def _encode(scripts: dict[str, list[str]], out: Path) -> tuple[gpu.Encoder, list[str]]:
    tried: list[str] = []

    def build(encoder: str) -> list[str]:
        tried.append(encoder)
        return scripts[encoder]

    async def run() -> gpu.Encoder:
        proc = await gpu.Encoder([gpu.CUDA, gpu.NVENC, gpu.CPU], build, lambda: any(out.glob("*.m4s"))).start()
        await proc.wait()
        return proc

    return asyncio.run(run()), tried


@pytest.mark.parametrize("stderr", [DECODE_OOM, FRAME_OOM, POOL_OOM], ids=["decoder", "frame", "pool"])
def test_forced_starts_of_a_huge_file_leave_nvenc_on_for_the_house(gpu_on: None, tmp_path: Path, stderr: str) -> None:
    """The pentest's path over the real fallback chain: NVDEC runs out of memory on an 8192x8192 HEVC, five times. HEAD:
    each counted (and skipped ``nvenc``), NVENC off for every account after the third. Now none counts, and each start
    plays on ``nvenc`` (CPU decoding, GPU encoding)."""
    for _ in range(gpu.FAILURE_LIMIT + 2):
        seg = tmp_path / "seg00000.m4s"
        seg.unlink(missing_ok=True)
        proc, tried = _encode({gpu.CUDA: _script(1, stderr), gpu.NVENC: _script(0, write=seg),
                               gpu.CPU: _script(0, write=seg)}, tmp_path)
        assert tried == [gpu.CUDA, gpu.NVENC] and proc.encoder == gpu.NVENC
    assert gpu._failures == 0 and gpu.status()["encode"] and gpu.hold() is not None


def test_an_out_of_memory_never_counts_and_skips_the_gpu_only_for_nvenc(gpu_on: None) -> None:
    for _ in range(gpu.FAILURE_LIMIT + 1):
        assert gpu.failed(gpu.CUDA, DECODE_OOM) is False, "the decoder's: nvenc (CPU decoding) next"
        assert gpu.failed(gpu.NVENC, ENCODE_OOM) is True, "NVENC's own: no other GPU encoder"
        assert gpu.failed(gpu.CUDA, "Video width 9000 not within range from 48 to 4096\n" + POOL_OOM) is False
        gpu.succeeded(gpu.NVENC)  # day-13 review: the start then plays on nvenc (an idle GPU's run of OOMs counts)
    assert gpu._failures == 0 and gpu.status()["encode"]


@pytest.mark.parametrize("stderr", [
    "[h264_nvenc @ 0x0] OpenEncodeSessionEx failed: unsupported device (2): (no details)\n",
    "[hevc @ 0x0] cuCtxCreate(&hwctx->cuda_ctx, desired_flags, hwctx->internal->cuda_device) failed -> "
    "CUDA_ERROR_NO_DEVICE: no CUDA-capable device is detected\n",
    DECODE_OOM + "[hevc @ 0x0] cuvidDecodePicture failed -> CUDA_ERROR_LAUNCH_FAILED: unspecified launch failure\n",
    "[h264 @ 0x0] Video width 32 not within range from 48 to 4096\n[h264 @ 0x0] CUDA_ERROR_INVALID_VALUE\n",
], ids=["device", "no-device", "oom-beside-launch-failure", "size-beside-cuda-error"])
def test_a_real_device_error_still_switches_the_gpu_off(gpu_on: None, stderr: str) -> None:
    """Guard: device, driver, session and CUDA errors (day 5), also beside an out-of-memory or a size refusal (day-12
    review), switch NVENC off after FAILURE_LIMIT."""
    for n in range(gpu.FAILURE_LIMIT):
        assert gpu.status()["encode"], n
        gpu.failed(gpu.CUDA, stderr)
    assert gpu._failures == gpu.FAILURE_LIMIT and not gpu.status()["encode"]
    assert "switched off" in gpu.status()["reason"]


def test_the_session_limit_and_a_size_refusal_are_unchanged(gpu_on: None) -> None:
    """Guard: day 5's session limit (load, skip the GPU) and PT-40's 32x32 refusal (not counted)."""
    size = ("[h264_nvenc @ 0x0] InitializeEncoder failed: invalid param (8): Frame Dimension less than the minimum "
            "supported value.\nError initializing output stream 0:0\n")
    for _ in range(gpu.FAILURE_LIMIT + 1):
        assert gpu.failed(gpu.NVENC, "OpenEncodeSessionEx failed: out of memory (10)") is True
        assert gpu.failed(gpu.NVENC, size) is True
        assert gpu.failed(gpu.CUDA, "[matroska @ 0x0] Invalid data found when processing input\n") is False
    assert gpu._failures == 0 and gpu.status()["encode"]
