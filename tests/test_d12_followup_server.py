"""Day 12 follow-up, server (docs/STREAMING.md "Day 12 follow-up: server").

1. U12-3: the ``not_lower`` words said a lower quality "wouldn't load any faster", untrue on a link that carries
   270 kbit/s of a 1.1 Mbit/s film. They now say what is true: the NAS's lower quality wouldn't be much smaller.
2. The progressive path (``transcode._stream``) skips the GPU stage a picture's size rules out (``gpu_sizes``), as
   ``encoders`` does for event HLS and native VOD: a tiny file no longer pays a failed GPU start on each play.
3. A GPU-only ``low`` of a picture NVENC can't take is refused as ``LOW_GPU_SIZE`` ("gpu_size"), not with LOW_BUSY's
   "every one is in use".
4. A sign-in starts at most ``HLS_STARTS_PER_WINDOW`` event-HLS sessions per ``HLS_START_WINDOW`` seconds, any quality;
   past that 429 with Retry-After (PT-39's remainder: asks for far-apart starts each started an encoder).
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from app import gpu, transcode
from app.routers import media
from tests.conftest import login
from tests.test_transcode import MKV, mkv_client  # noqa: F401

pytestmark = pytest.mark.usefixtures("fresh_playback")

H264 = {"codec": "h264", "pix_fmt": "yuv420p"}


@pytest.fixture
def gpu_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """NVENC and NVDEC detected and working, nothing failed yet (production's GPU)."""
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True, reason="test"))
    monkeypatch.setattr(gpu, "_active", 0)
    monkeypatch.setattr(gpu, "_failures", 0)
    monkeypatch.setattr(gpu, "_recheck_at", 0.0)


# ----- 1. U12-3: the not_lower words


def test_the_not_lower_words_say_the_lower_quality_wouldnt_be_much_smaller() -> None:
    """On a slow link a lower quality *would* load faster if it were smaller; what is true is that it isn't much
    smaller (its most is over 70 % of this film's own rate, ``low_not_lower``)."""
    words = transcode.LOW_NOT_LOWER
    assert "faster" not in words, words
    assert "wouldn't be much smaller" in words and words.endswith("This one keeps the original quality.")
    assert len(words) <= 160 and len(words) <= transcode.TEXT_MAX
    assert transcode.LOW_CODES[words] == "not_lower"


# ----- 2. the progressive path's GPU sizes


def _first_encoder(monkeypatch: pytest.MonkeyPatch, info: dict[str, Any]) -> list[str]:
    """The encoders ``transcode.stream`` (the progressive path) started for ``info``, in order: each a stand-in
    ffmpeg that writes a few bytes and exits 0, so the first one is the only one."""
    used: list[str] = []

    def fake_args(path: Any, info: dict[str, Any], start: float, audio: int, **kw: Any) -> list[str]:
        used.append(kw.get("encoder", "?"))
        return [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'fmp4')"]

    monkeypatch.setattr(transcode, "ffmpeg_args", fake_args)

    async def run() -> bytes:
        return b"".join([chunk async for chunk in transcode.stream(Path("film.mkv"), info, 0.0, 0)])

    assert asyncio.run(run()) == b"fmp4"
    return used


@pytest.mark.parametrize(("size", "first"), [
    ((32, 32), gpu.CPU),  # PT-40's file: neither NVDEC nor NVENC takes it (HEAD: cuda, a failed GPU start first)
    ((4000, 100), gpu.CPU),  # fitted into 1920x1080 it is 1920x48: under NVENC's 49 lines
    ((5120, 2880), gpu.NVENC),  # past NVDEC's 4096: CPU decoding, NVENC encodes the 1080p (HEAD: cuda)
    ((1920, 1080), gpu.CUDA),  # guard: a film the GPU takes keeps the whole chain
    ((None, None), gpu.CUDA),  # guard: size unknown, tried as before
])
def test_the_progressive_path_skips_the_gpu_for_a_picture_outside_its_sizes(
        gpu_on: None, monkeypatch: pytest.MonkeyPatch, size: tuple[Any, Any], first: str) -> None:
    info = {"copy_video": False, "copy_audio": True, "video": H264 | {"width": size[0], "height": size[1]},
            "audio": [{"codec": "aac", "channels": 2}], "duration": 60.0}
    assert _first_encoder(monkeypatch, info) == [first]
    assert gpu._failures == 0 and gpu._active == 0, "no GPU session left claimed"


# ----- 3. a GPU-only low the GPU can't take by its size


def _copied(width: int, height: int) -> dict[str, Any]:
    return {"copy_video": True, "copy_audio": True, "video": H264 | {"width": width, "height": height},
            "audio": [{"codec": "aac", "channels": 2}], "duration": 600.0}


@pytest.mark.parametrize("size", [(32, 32), (120, 160), (4000, 100)])
def test_a_gpu_only_low_of_a_picture_the_gpu_cant_take_says_so(gpu_on: None, size: tuple[int, int]) -> None:
    """HEAD answered LOW_BUSY ("every one is in use on another screen"), with a GPU free and nothing in use."""
    info = _copied(*size)
    assert transcode.low_refused(info, account="rowan", signin="phone") == transcode.LOW_GPU_SIZE
    assert transcode.low_refused(info, event=False) == transcode.LOW_GPU_SIZE  # native VOD alike
    assert transcode.LOW_CODES[transcode.LOW_GPU_SIZE] == "gpu_size"
    assert len(transcode.LOW_GPU_SIZE) <= transcode.TEXT_MAX and "in use" not in transcode.LOW_GPU_SIZE
    # Not a busy reason: a parked screen's record doesn't turn it into LOW_PARKED.
    transcode.low_parked("phone", "tv", 1)
    assert transcode.screen_reason(transcode.LOW_GPU_SIZE, "phone", 1) == transcode.LOW_GPU_SIZE
    # The encoder chain agrees: none for this low.
    assert asyncio.run(transcode.encoders(transcode.low_plan(info), "tiny.mkv")) == []


def test_low_size_refusal_guards(gpu_on: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """A picture the GPU takes still gets low; a film auto converts keeps low on the CPU; a NAS without a GPU says
    so first; a small file's not_lower decides before."""
    assert transcode.low_refused(_copied(1920, 1080)) is None
    assert transcode.low_refused(_copied(160, 64)) is None  # NVENC's 145x49 least: inside
    tiny_converted = {"copy_video": False, "video": H264 | {"width": 32, "height": 32}}
    assert transcode.low_refused(tiny_converted) is None
    small = 600 * 1_000_000 // 8  # 1 Mbit/s over 600 s: under 1.67 Mbit/s
    assert transcode.low_refused(_copied(32, 32), size=small) == transcode.LOW_NOT_LOWER
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=False, decode=False, reason="test: none"))
    monkeypatch.setattr(transcode, "CPU_LOW_PIXEL_RATE", 0)  # day 18: nor a CPU that takes it (test_d18_server.py)
    assert transcode.low_refused(_copied(32, 32)) == transcode.LOW_NO_GPU


def _tiny_probe(_path: Any) -> dict[str, Any]:
    return {"format": {"format_name": MKV, "duration": "1234.5"},
            "streams": [{"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p", "width": 32, "height": 32},
                        {"codec_type": "audio", "codec_name": "aac", "channels": 2, "tags": {"language": "eng"},
                         "disposition": {"default": 1}}]}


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

    def fake_args(path: Path, info: dict[str, Any], start: float, audio: int, directory: Path, **_k: Any) -> list[str]:
        spawned.append(info)
        return [sys.executable, "-c", _LONG_HLS, str(directory)]

    monkeypatch.setattr(transcode, "hls_args", fake_args)
    return spawned


def test_route_low_of_a_tiny_copied_film_plays_the_copy_with_gpu_size(mkv_client, copies, gpu_on,  # noqa: F811
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "_run_ffprobe", _tiny_probe)
    transcode._probe_cache.clear()
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert (body["quality"], body["quality_code"], body["quality_reason"]) == ("auto", "gpu_size",
                                                                               transcode.LOW_GPU_SIZE)
    assert body["session"] and len(copies) == 1 and copies[0]["copy_video"], "the copy plays"
    only = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "only_low": "true", "start": 300}).json()
    assert only == {"quality": "auto", "quality_reason": transcode.LOW_GPU_SIZE, "quality_code": "gpu_size"}


# ----- 4. event-HLS starts per sign-in


def _ask(client: Any, mid: int, **params: Any) -> Any:
    return client.get(f"/api/media/{mid}/hls", params=params)


def test_route_event_starts_past_the_limit_answer_429_with_retry_after(mkv_client, copies,  # noqa: F811
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """The PT-39 shape for any quality: far-apart starts as fast as they come. HEAD started an encoder for each."""
    monkeypatch.setattr(media, "HLS_START_WINDOW", 120.0, raising=False)  # a slow host can't age the first ones out
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=False, decode=False, reason="test: no GPU"))
    client, mid = mkv_client
    limit = getattr(media, "HLS_STARTS_PER_WINDOW", 20)
    for n in range(limit):  # ten quick taps of → (11 asks, the busiest normal 10 s) fit with room to spare
        r = _ask(client, mid, start=n * 100)
        assert r.status_code == 200, (n, r.text)
    took = len(copies)
    refused = [_ask(client, mid, start=5000 + n * 100) for n in range(5)]
    assert [r.status_code for r in refused] == [429] * 5, [r.text for r in refused]
    assert len(copies) == took == limit, "no encoder start past the limit"
    retry = int(refused[0].headers["Retry-After"])
    assert 1 <= retry <= 121 and f"{retry} seconds" in refused[0].json()["detail"]
    low = _ask(client, mid, quality="low", start=9000)  # any quality
    assert low.status_code == 429
    # Another sign-in (another screen) has its own budget.
    login(client)
    assert _ask(client, mid, start=7000).status_code == 200 and len(copies) == limit + 1


def test_route_asks_that_start_nothing_are_not_counted(mkv_client, copies,  # noqa: F811
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """Guard: a refused low handed the screen's copy again (PT-39) and an only_low refusal start no encoder, so 40 of
    each leave the screen's budget whole."""
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=False, decode=False, reason="test: no GPU"))
    monkeypatch.setattr(transcode, "CPU_LOW_PIXEL_RATE", 0)  # day 18: nor a CPU that takes it (test_d18_server.py)
    client, mid = mkv_client
    first = _ask(client, mid, quality="low").json()
    playlist = transcode._hls[first["session"]].directory / "index.m3u8"
    for _ in range(200):
        if playlist.exists():
            break
        time.sleep(0.025)
    for n in range(40):
        again = _ask(client, mid, quality="low", start=n % 15)
        assert again.status_code == 200 and again.json()["session"] == first["session"]
        only = _ask(client, mid, quality="low", only_low="true", start=n * 100)
        assert only.status_code == 200 and "session" not in only.json()
    assert len(copies) == 1
    limit = getattr(media, "HLS_STARTS_PER_WINDOW", 20)
    assert all(_ask(client, mid, start=100 + n * 100).status_code == 200 for n in range(limit - 1))
