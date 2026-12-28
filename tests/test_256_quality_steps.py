"""#256, graphics team (docs/GPU-ENCODING.md "Quality steps for away from home"): ``quality=720`` and ``quality=1080``
on the convert path, for a screen away from home (a second viewer on 1080p, a slow line on 720p).

1. Each step fits its own box under its own ceiling (1280x720 at 3 Mbit/s with 128k AAC, 1920x1080 at 6 Mbit/s with
   192k AAC), never scaled up, on the CPU (veryfast, CRF 23) and on the Intel GPU (``h264_vaapi``: QVBR/VBR cap, GPU
   or CPU decode, HDR tone mapped on the CPU between them). Without the parameter nothing changes.
2. On an Intel host the steps (and ``low``) go to VA-API first, then the CPU; ``auto`` stays on the CPU.
3. The house's upload: the steps playing away count at their most (``step_most``) against STEP_UPLINK_BPS; a 1080
   that wouldn't fit plays 720 (``uplink_busy``), a 720 plays anyway: a refused step never sends more than asked, as
   ``auto`` would (the original copied as it is). 720 plays ``auto`` only when the converters can't keep up (their own
   codes) or the copy is already about that small (``not_lower``).
4. The route takes the names, answers the step it plays, and playback-info carries ``step_rates``.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from app import gpu, transcode, vod
from tests.test_d8_server import _held, fake_hls, nvenc  # noqa: F401 - shared fixtures
from tests.test_d16_streaming import _raw
from tests.test_transcode import MKV, _probe, mkv_client  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

HEVC_4K = transcode.plan(_probe(MKV, vcodec="hevc", pix="yuv420p10le", height=2160), "video/x-matroska")
HEVC_4K["video"] = HEVC_4K["video"] | {"width": 3840}
H264_1080 = transcode.plan(_probe(MKV), "video/x-matroska")  # auto copies it
HEVC_4K_COPY = transcode.plan(_probe(MKV, vcodec="hevc", pix="yuv420p10le", height=2160), "video/x-matroska",
                              hevc=True)  # a client that takes HEVC: auto copies it
VC1_1080 = transcode.plan(_probe(MKV, vcodec="vc1"), "video/x-matroska")  # the Intel GPU doesn't decode it
PQ = {"transfer": "smpte2084"}


@pytest.fixture
def intel(monkeypatch: pytest.MonkeyPatch) -> None:
    """Production's UHD 630 as detection found it (QVBR, 10-bit HEVC decode), without running anything."""
    monkeypatch.setenv("CLEARSTREAM_GPU", "auto")
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True, reason="test", vendor=gpu.INTEL,
                                                   node="/dev/dri/renderD128", capped="QVBR"))
    monkeypatch.setattr(gpu, "_active", 0)


def _value(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


def _step(info: dict[str, Any], name: str) -> dict[str, Any]:
    return info | transcode.step_plan(name)


def _hls(tmp_path: Path, info: dict[str, Any], encoder: str) -> list[str]:
    return transcode.hls_args(tmp_path / "a.mkv", info, 0, 0, tmp_path, encoder=encoder)


# ----- 1. the steps' arguments


@pytest.mark.parametrize(("name", "box", "cap", "sound"), [("720", "w=1280:h=720", "3M", "128k"),
                                                            ("1080", "w=1920:h=1080", "6M", "192k")])
def test_a_step_fits_its_box_under_its_ceiling_on_the_cpu(tmp_path: Path, name: str, box: str, cap: str,
                                                          sound: str) -> None:
    args = _hls(tmp_path, _step(HEVC_4K, name), gpu.CPU)
    assert _value(args, "-c:v") == "libx264" and f"scale={box}:force_original_aspect_ratio=decrease" in _value(args, "-vf")
    assert (_value(args, "-preset"), _value(args, "-crf")) == ("veryfast", "23")
    assert (_value(args, "-maxrate"), _value(args, "-bufsize")) == (cap, f"{int(cap[0]) * transcode.VBV_SECONDS}M")
    assert (_value(args, "-c:a"), _value(args, "-b:a"), _value(args, "-ac")) == ("aac", sound, "2")
    auto = _hls(tmp_path, HEVC_4K, gpu.CPU)
    assert "-maxrate" not in auto and _value(auto, "-b:a") == "192k", "without the parameter nothing changes"
    assert "w=1920:h=1080" in _value(auto, "-vf") and _value(auto, "-crf") == "21"


def test_a_step_never_scales_a_smaller_picture_up(tmp_path: Path) -> None:
    args = _hls(tmp_path, _step(H264_1080, "1080"), gpu.CPU)
    assert "-vf" not in args and _value(args, "-maxrate") == "6M"
    args = _hls(tmp_path, _step(H264_1080, "720"), gpu.CPU)
    assert "w=1280:h=720" in _value(args, "-vf")


def test_a_step_on_nvenc_keeps_nvenc_s_branch(tmp_path: Path) -> None:
    args = _hls(tmp_path, _step(HEVC_4K, "1080"), gpu.CUDA)
    assert _value(args, "-c:v") == "h264_nvenc" and _value(args, "-vf").startswith("scale_cuda=w=1920:h=1080:")
    assert _value(args, "-maxrate") == "6M"


def test_a_step_on_intel_decodes_and_scales_on_the_gpu(tmp_path: Path, intel: None) -> None:
    args = _hls(tmp_path, _step(HEVC_4K, "1080"), gpu.VAAPI)
    assert _value(args, "-c:v") == "h264_vaapi" and (_value(args, "-rc_mode"), _value(args, "-maxrate")) == ("QVBR",
                                                                                                             "6000000")
    assert args.index("-hwaccel") < args.index("-i") and _value(args, "-hwaccel_output_format") == "vaapi"
    assert _value(args, "-init_hw_device") == "vaapi=va:/dev/dri/renderD128"
    assert _value(args, "-vf") == ("scale_vaapi=w=1920:h=1080:force_original_aspect_ratio=decrease:"
                                   "force_divisible_by=2:format=nv12")
    assert (_value(args, "-g"), _value(args, "-bf")) == ("9999", "0") and "-force_key_frames" in args
    assert "-pix_fmt" not in args and "-preset" not in args and "h264_nvenc" not in args


def test_a_step_on_intel_tone_maps_hdr_on_the_cpu_between_download_and_upload(tmp_path: Path, intel: None) -> None:
    info = _step(HEVC_4K, "720")
    info["video"] = info["video"] | PQ
    args = _hls(tmp_path, info, gpu.VAAPI)
    graph = _value(args, "-vf")
    assert graph.startswith("scale_vaapi=w=1280:h=720:") and ":format=p010,hwdownload,format=p010le," in graph
    assert transcode.TONEMAP in graph and graph.endswith(transcode.TONEMAP + ",format=nv12,hwupload")
    assert _value(args, "-color_trc") == "bt709"


@pytest.mark.parametrize("hdr", [False, True])
def test_a_step_on_intel_decodes_on_the_cpu_what_the_gpu_can_t(tmp_path: Path, intel: None, hdr: bool) -> None:
    info = _step(VC1_1080 if not hdr else HEVC_4K | {"video": HEVC_4K["video"] | {"codec": "vc1"} | PQ}, "720")
    args = _hls(tmp_path, info, gpu.VAAPI)
    assert "-hwaccel" not in args and _value(args, "-filter_hw_device") == "va", "frames uploaded for the encoder"
    graph = _value(args, "-vf")
    assert graph.startswith("scale=w=1280:h=720:") and graph.endswith("format=nv12,hwupload")
    assert (transcode.TONEMAP in graph) is hdr


# ----- 2. the encoder chain


def test_intel_runs_the_steps_on_va_api_and_auto_stays_on_the_cpu(intel: None) -> None:
    assert asyncio.run(gpu.chain(HEVC_4K)) == [gpu.CPU], "auto unchanged until VAAPI_WIRED"
    for name in ("720", "1080", "low"):
        assert asyncio.run(gpu.chain(_step(HEVC_4K, name))) == [gpu.VAAPI, gpu.CPU], name
    assert asyncio.run(gpu.chain(H264_1080 | {"quality": "auto"})) == [gpu.CPU]


def test_nvidia_s_chain_is_unchanged_by_a_step(nvenc: None) -> None:  # noqa: F811
    assert asyncio.run(gpu.chain(_step(HEVC_4K, "1080"))) == asyncio.run(gpu.chain(HEVC_4K)) == [gpu.CUDA, gpu.NVENC,
                                                                                                 gpu.CPU]


def test_the_cpu_prices_a_step_above_low_and_keeps_4k_steps_off_it() -> None:
    low, s720, s1080 = (transcode._cpu_model(_step(H264_1080, n)) for n in ("low", "720", "1080"))
    assert low < s720 < s1080 and transcode._cpu_model(H264_1080) == low, "auto and low priced as before"
    assert transcode.cpu_low_fits(_step(H264_1080, "1080")) and transcode.cpu_low_fits(_step(HEVC_4K, "low"))
    assert not transcode.cpu_low_fits(_step(HEVC_4K, "1080")), "4K to 1080 on the CPU: the GPU's or nothing"


# ----- 3. the house's upload


def _away(account: str, signin: str, step: str, **kw: Any) -> transcode.HlsSession:
    session = _held(account, signin, **kw)
    session.quality = step
    return session


def _mbps(info: dict[str, Any], bps: int) -> int:
    """The size in bytes of a file of ``info``'s length at ``bps``."""
    return int(bps * float(info["duration"]) / 8)


def test_the_steps_away_count_against_the_upload_and_a_1080_over_it_plays_720(monkeypatch, nvenc) -> None:  # noqa: F811
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 8)
    assert transcode.step_most("1080") == 6_439_680 and transcode.step_most("720") == 3_253_120
    for n in range(3):
        _away("sam", f"phone{n}", "1080")
    assert transcode.uplink_used() == 3 * transcode.step_most("1080")
    assert transcode.step_refused(HEVC_4K, account="kit", signin="phone", step="1080") == ("720", transcode.LOW_UPLINK)
    assert transcode.LOW_CODES[transcode.LOW_UPLINK] == "uplink_busy"
    assert transcode.step_refused(HEVC_4K, account="kit", signin="phone", step="720") == ("720", None)
    assert transcode.step_refused(HEVC_4K, account="sam", signin="phone0", step="1080") == ("1080", None), "its own"
    assert transcode.step_refused(HEVC_4K, account="kit", signin="phone", step="low") == ("low", None)
    monkeypatch.setenv("CLEARSTREAM_STEP_UPLINK_BPS", "40000000")
    assert transcode.step_refused(HEVC_4K, account="kit", signin="phone", step="1080") == ("1080", None), "a bigger line"


def test_a_finished_step_still_watched_counts_and_a_paused_one_doesn_t(monkeypatch, nvenc) -> None:  # noqa: F811
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 8)
    _held("sam", "tv"), _held("kit", "tv")  # auto at home: the upload isn't theirs
    _away("sam", "laptop", "1080", playing=False)  # paused or left open: asks for nothing
    assert transcode.uplink_used() == 0
    _away("sam", "phone", "1080", encoding=False)  # converted already: its fragments still cross the upload
    assert transcode.uplink_used() == transcode.step_most("1080")
    monkeypatch.setenv("CLEARSTREAM_STEP_UPLINK_BPS", "10000000")
    assert transcode.step_refused(HEVC_4K, account="kit", signin="phone", step="720") == ("720", None)
    assert transcode.step_refused(HEVC_4K, account="kit", signin="phone", step="1080")[0] == "720"


@pytest.mark.parametrize(("info", "file_bps"), [(H264_1080, 12_000_000), (HEVC_4K_COPY, 50_000_000),
                                               (HEVC_4K, vod.CONVERTED_RATE)],
                         ids=["h264-1080p-copy", "hevc-4k-copy", "hevc-4k-converted"])
def test_with_the_share_full_a_step_sends_less_than_auto(monkeypatch, nvenc, info, file_bps) -> None:  # noqa: F811
    """The lead's check: ``auto`` away copies the original (an ordinary 1080p H.264 at its own rate, a 4K HEVC from MKV
    for a client that takes HEVC), so with the share full the house's upload after a step ask is lower than after
    ``auto``, whichever step was asked."""
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 8)
    for n in range(4):
        _away("sam", f"phone{n}", "1080")
    assert not transcode.uplink_left("720") and not transcode.uplink_left("1080"), "the share is full"
    size = _mbps(info, file_bps)
    full = transcode.uplink_used()
    with_auto = full + (file_bps if info["copy_video"] else vod.CONVERTED_RATE)  # auto converted: the mobile ceiling
    for asked in ("720", "1080"):
        played, why = transcode.step_refused(info, account="kit", signin="phone", size=size, step=asked)
        assert played == "720", (asked, why)
        assert full + transcode.step_most(played) < with_auto


def test_720_plays_auto_only_when_the_converters_can_t_keep_up(monkeypatch, nvenc) -> None:  # noqa: F811
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)
    monkeypatch.setenv("CLEARSTREAM_STEP_UPLINK_BPS", "1000000")  # the share full too: not the reason given
    _held("sam", "tv"), _held("pat", "tv")  # both re-encodes in use, each within its share
    for asked in ("720", "1080"):
        played, why = transcode.step_refused(HEVC_4K_COPY, account="kit", signin="phone", step=asked)
        assert (played, transcode.LOW_CODES.get(why or "")) == ("auto", "busy"), asked
    # a film auto converts holds that slot anyway: its step always plays
    assert transcode.step_refused(HEVC_4K, account="kit", signin="phone", step="720") == ("720", None)


def test_a_copy_smaller_than_the_step_keeps_playing_as_it_is(monkeypatch, nvenc) -> None:  # noqa: F811
    six = _mbps(H264_1080, 6_000_000)  # a 6 Mbit/s file: 1080's 6.4 is no step down, 720's 3.25 is (LOW_MARGIN)
    assert transcode.low_refused(H264_1080, step="1080", size=six) == transcode.LOW_NOT_LOWER
    assert transcode.step_refused(H264_1080, step="1080", size=six) == ("720", transcode.LOW_STEP_DOWN)
    assert transcode.LOW_CODES[transcode.LOW_STEP_DOWN] == "step_down"
    assert transcode.step_refused(H264_1080, step="720", size=six) == ("720", None)
    four = _mbps(H264_1080, 4_000_000)  # not clearly smaller: 3.25 over 70% of 4
    assert transcode.step_refused(H264_1080, step="720", size=four) == ("auto", transcode.LOW_NOT_LOWER)
    assert transcode.step_refused(H264_1080, step="1080", size=four) == ("auto", transcode.LOW_NOT_LOWER)
    assert transcode.step_refused(H264_1080, step="1080", size=_mbps(H264_1080, 20_000_000)) == ("1080", None)


def test_a_converted_film_s_step_is_judged_by_its_rates() -> None:
    small = transcode.plan(_raw(video_rate="2000000", height=1080), "video/x-matroska")  # 2 Mbit/s HEVC
    big = transcode.plan(_raw(video_rate="20000000", height=2160), "video/x-matroska")
    assert transcode.low_not_lower(small, None, "1080") and not transcode.low_not_lower(big, None, "1080")
    assert transcode.step_rates(big) == {"720": transcode.step_most("720"), "1080": transcode.step_most("1080")}
    assert transcode.step_rates(small)["1080"] < transcode.step_most("1080"), "capped by the source's rate"


def test_native_vod_counts_a_step_at_its_own_rate() -> None:
    bounds = tuple(map(float, range(0, 61, 6)))
    sizes = {}
    for name in ("auto", "low", "720", "1080"):
        info = HEVC_4K if name == "auto" else _step(HEVC_4K, name)
        session = vod.VodSession(name, Path("/nonexistent"), info, 0, Path("/nonexistent"), bounds, 0.0, bounds[:-1])
        sizes[name] = vod._run_bytes(session)
    assert sizes["low"] < sizes["720"] < sizes["1080"] < sizes["auto"], sizes


# ----- 4. the route


def test_route_plays_the_step_asked_and_says_so(mkv_client, fake_hls, nvenc, monkeypatch) -> None:  # noqa: F811
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _raw(video_rate="20000000", height=2160))
    transcode._probe_cache.clear()
    info = client.get(f"/api/media/{mid}/playback-info").json()
    assert set(info["step_rates"]) == {"720", "1080"} and info["step_rates"]["1080"] == transcode.step_most("1080")
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "1080"}).json()
    assert body["quality"] == "1080" and "quality_code" not in body
    assert transcode.quality(fake_hls[-1]) == "1080" and transcode._hls[body["session"]].quality == "1080"
    assert client.get(f"/api/media/hls/{body['session']}/stats").json()["quality"] == "1080"
    plain = client.get(f"/api/media/{mid}/hls").json()
    assert plain["quality"] == "auto" and transcode.quality(fake_hls[-1]) == "auto"
    assert client.get(f"/api/media/{mid}/hls", params={"quality": "900"}).status_code == 422


def test_route_plays_720_for_a_1080_the_upload_can_t_carry(mkv_client, fake_hls, nvenc, monkeypatch) -> None:  # noqa: F811
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _raw(video_rate="20000000", height=2160))
    transcode._probe_cache.clear()
    monkeypatch.setenv("CLEARSTREAM_STEP_UPLINK_BPS", "5000000")
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "1080"}).json()
    assert body["quality"] == "720" and body["quality_code"] == "uplink_busy", body
    assert transcode.quality(fake_hls[-1]) == "720"
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "720"}).json()
    assert body["quality"] == "720" and "quality_code" not in body, body
