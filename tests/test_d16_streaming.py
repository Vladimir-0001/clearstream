"""Day 16, streaming team (docs/STREAMING.md "Day 16: streaming").

U16-2: on a 350 kbit/s link the kit's 640x360 HEVC film (685 kbit/s, sound included) went out as 1.9 Mbit/s of H.264,
2.7x the source. A converted rung's -maxrate is now the source picture's rate times its codec's factor (1.4 for
HEVC/VP9/AV1, 1.2 otherwise), never above the rung's own ceiling (``low`` 1 Mbit/s, the VOD profile 8 Mbit/s; event
/hls had none). Day-16 review: never under a floor for the picture's size (4 Mbit/s at 1080p), H.264 at 1.4, and a 4 s
VBV (``low`` keeps 2 s), so busy scenes of a low-rate rip don't block up. Plans keep the source picture's rate (``video.bit_rate``); a plan stored before today uses the file's.
playback-info says the most each quality carries (``rates``), so the player's slow-link maths sees the true number.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import gpu, transcode
from tests.test_transcode import MKV, MP4, _probe, mkv_client  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

KIT_RATE = 685_085  # the kit's One-Piece HEVC film: ffprobe's format bit_rate (no stream rates in its MKV)


def _value(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


def _raw(vcodec: str = "hevc", *, video_rate: str | None = None, bps_tag: str | None = None,
         audio_rate: str | None = None, file_rate: str | None = str(KIT_RATE), height: int = 360) -> dict[str, Any]:
    raw = _probe(MKV, vcodec=vcodec, pix="yuv420p10le" if vcodec == "hevc" else "yuv420p", height=height)
    video, audio = raw["streams"]
    video["width"] = 640 if height == 360 else 1920
    if video_rate is not None:
        video["bit_rate"] = video_rate
    if bps_tag is not None:
        video["tags"] = {"BPS": bps_tag}
    if audio_rate is not None:
        audio["bit_rate"] = audio_rate
    if file_rate is not None:
        raw["format"]["bit_rate"] = file_rate
    return raw


KIT_FILM = transcode.plan(_raw(), "video/x-matroska")


# ----- the source picture's rate in the plan


@pytest.mark.parametrize(("raw", "expected"), [
    (_raw(video_rate="555000"), 555_000),  # MP4: the stream's own
    (_raw(bps_tag="512345"), 512_345),  # MKV muxed by mkvmerge: its BPS tag
    (_raw(audio_rate="128000"), KIT_RATE - 128_000),  # the file's less the sound whose rate is known
    (_raw(), KIT_RATE),  # nothing else known: the whole file's (a little high, never low)
    (_raw(file_rate=None), None),
    (_raw(file_rate="garbage"), None),
])
def test_the_plan_keeps_the_source_picture_s_rate(raw: dict[str, Any], expected: int | None) -> None:
    assert transcode.plan(raw, "video/x-matroska")["video"]["bit_rate"] == expected


def test_an_old_stored_plan_uses_the_file_s_own_rate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A plan stored before day 16 has no ``bit_rate``: the indexed size over the duration stands in, in memory."""
    old = transcode.plan(_raw(), "video/x-matroska")
    old["video"] = {k: v for k, v in old["video"].items() if k != "bit_rate"}
    old["duration"] = 600.0

    def load(db: Any, cache_key: tuple[Any, ...]) -> dict[str, Any] | None:
        return dict(old)

    monkeypatch.setattr(transcode, "_load_plan_marked", load)
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: pytest.fail("a stored plan needs no ffprobe"))
    transcode._probe_cache.clear()
    info = asyncio.run(transcode.probe(tmp_path / "film.mkv", "video/x-matroska", stamp=(51_383_220, 1.0),
                                       db=object()))
    assert info["video"]["bit_rate"] == 685_109  # 51383220 bytes * 8 / 600 s
    assert "bit_rate" not in old["video"]  # the stored dict is never changed in place
    assert transcode._video_args(info, gpu.CPU, 2, False)[-4:] == ["-maxrate", "959k", "-bufsize", "3837k"]


# ----- the cap


def test_the_kit_film_is_capped_at_1_4x_its_rate_on_every_rung() -> None:
    cap = int(KIT_RATE * 1.4)  # 959 kbit/s, not 1.9 Mbit/s
    assert transcode.video_cap(KIT_FILM) == transcode.video_cap(KIT_FILM, True) == cap
    assert transcode.video_cap(KIT_FILM | transcode.LOW) == cap  # under low's 1 Mbit/s ceiling


@pytest.mark.parametrize(("vcodec", "rate", "mobile", "low", "expected"), [
    ("hevc", 4_000_000, False, False, 5_600_000),  # event /hls: no ceiling of its own, the source's 1.4x
    ("hevc", 9_000_000, True, False, 8_000_000),  # the VOD profile's 8 Mbit/s ceiling
    ("hevc", 2_000_000, False, True, 1_000_000),  # low's 1 Mbit/s
    ("h264", 700_000, False, False, int(700_000 * 1.4)),  # H.264 re-encoded (10-bit, past damage): 1.4x (day-16 review)
    ("mpeg4", 1_000_000, True, True, 1_000_000),
    ("mpeg4", 1_000_000, False, False, 1_200_000),  # the older codecs: 1.2x
    ("mpeg4", 300_000, False, False, 617_950),  # day-16 review: never under the floor for 640x360
    ("hevc", 50_000, True, False, 8_000_000),  # a rate too small to be true caps nothing below the ceiling
    ("hevc", None, False, False, None),  # event /hls, rate unknown: no cap, as before
    ("hevc", None, False, True, 1_000_000),
])
def test_the_cap_is_the_source_s_need_never_above_the_rung_s_ceiling(vcodec: str, rate: int | None, mobile: bool,
                                                                    low: bool, expected: int | None) -> None:
    info = transcode.plan(_raw(vcodec, video_rate=None if rate is None else str(rate), file_rate=None),
                          "video/x-matroska")
    assert transcode.video_cap(info | (transcode.LOW if low else {}), mobile) == expected


@pytest.mark.parametrize("encoder", [gpu.CPU, gpu.NVENC, gpu.CUDA])
@pytest.mark.parametrize("mobile", [False, True])
def test_every_encoder_gets_the_cap_with_a_four_second_vbv_and_low_two(tmp_path: Path, encoder: str,
                                                                       mobile: bool) -> None:
    """Day-16 review: a VBV of four seconds (a busy scene spends what the calm ones saved); ``low``, the slow-link
    rung, keeps day 8's two."""
    args = transcode.hls_args(tmp_path / "a.mkv", KIT_FILM, 0, 0, tmp_path, encoder=encoder, mobile=mobile)
    assert (_value(args, "-maxrate"), _value(args, "-bufsize")) == ("959k", "3836k")
    args = transcode.hls_args(tmp_path / "a.mkv", KIT_FILM | transcode.LOW, 0, 0, tmp_path, encoder=encoder,
                              mobile=mobile)
    assert (_value(args, "-maxrate"), _value(args, "-bufsize")) == ("959k", "1918k")
    big = transcode.plan(_raw(video_rate="20000000", height=1080), "video/x-matroska")
    low = transcode.hls_args(tmp_path / "a.mkv", big | transcode.LOW, 0, 0, tmp_path, encoder=encoder, mobile=mobile)
    assert (_value(low, "-maxrate"), _value(low, "-bufsize")) == ("1M", "2M")  # day 8's low, unchanged
    auto = transcode.hls_args(tmp_path / "a.mkv", big, 0, 0, tmp_path, encoder=encoder, mobile=mobile)
    assert (_value(auto, "-maxrate"), _value(auto, "-bufsize")) == (("8M", "32M") if mobile else ("28M", "112M"))


# ----- day-16 review: the floor by the picture's size


@pytest.mark.parametrize(("width", "height", "floor", "low_floor"), [
    (1920, 1080, 4_000_000, 1_007_742),
    (3840, 2160, 4_000_000, 1_007_742),  # sent at 1920x1080 (854x480 for low): never scaled up, nor counted so
    (1280, 720, 2_007_727, 1_007_742),
    (854, 480, 1_008_411, 1_008_411),
    (640, 360, 617_950, 617_950),
    (None, None, 4_000_000, 1_008_411),  # a size not known: the box's
])
def test_the_floor_follows_the_size_the_picture_is_sent_at(width: int | None, height: int | None, floor: int,
                                                           low_floor: int) -> None:
    info = {"video": {"codec": "hevc", "width": width, "height": height}}
    assert (transcode.cap_floor(info), transcode.cap_floor(info | transcode.LOW)) == (floor, low_floor)


def test_a_common_1080p_hevc_rip_is_not_starved() -> None:
    """The review's case: a 1080p x265 rip at 1.5 Mbit/s went out capped at 2.1 Mbit/s with a 2 s VBV (busy part
    -1.4 dB SSIM). Now 4 Mbit/s with 4 s; ``low`` stays at its 1 Mbit/s; and playback-info's ``rates`` say so."""
    rip = transcode.plan(_raw(video_rate="1500000", height=1080), "video/x-matroska")
    assert not rip["copy_video"]
    assert (transcode.video_cap(rip), transcode.video_cap(rip | transcode.LOW)) == (4_000_000, 1_000_000)
    assert transcode._video_args(rip, gpu.CPU, 2, False)[-4:] == ["-maxrate", "4M", "-bufsize", "16M"]
    assert transcode.rates(rip) == {"auto": int((4_000_000 + 192_000) * 1.04), "low": 1_173_120}
    # The kit's U16-2 film stays where the day-16 fix put it: 959k, not 1.9 Mbit/s (its floor is 618k).
    assert transcode.video_cap(KIT_FILM) == int(KIT_RATE * 1.4) > transcode.cap_floor(KIT_FILM)


def test_a_copy_is_never_capped(tmp_path: Path) -> None:
    copy = transcode.plan(_raw("h264", video_rate="9000000", height=1080), "video/x-matroska")
    assert copy["copy_video"]
    args = transcode.hls_args(tmp_path / "a.mkv", copy, 0, 0, tmp_path, mobile=True)
    assert _value(args, "-c:v") == "copy" and "-maxrate" not in args


# ----- what the player is told


def test_rates_are_the_capped_numbers_with_sound_and_boxes() -> None:
    cap = int(KIT_RATE * 1.4)
    assert transcode.rates(KIT_FILM) == {"auto": int((cap + 192_000) * 1.04), "low": int((cap + 128_000) * 1.04)}
    # A film the copy plays: auto carries the file's own rate (the player measures it); low is low's ceiling.
    copy = transcode.plan(_raw("h264", video_rate="9000000", height=1080), "video/x-matroska")
    assert transcode.rates(copy) == {"auto": None, "low": int((1_000_000 + 128_000) * 1.04)}
    assert transcode.rates(copy)["low"] == 1_173_120  # app.js LOW_MOST_BPS (1.17 Mbit/s) at the full ceiling
    unknown = transcode.plan(_raw(file_rate=None), "video/x-matroska")
    assert transcode.rates(unknown)["auto"] is None


def test_playback_info_says_the_rates(mkv_client: tuple[TestClient, int],  # noqa: F811
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _raw())
    transcode._probe_cache.clear()
    body = client.get(f"/api/media/{mid}/playback-info").json()
    assert body["mode"] == "transcode" and body["video"]["bit_rate"] == KIT_RATE
    assert body["rates"] == transcode.rates(KIT_FILM) and body["rates"]["auto"] < 1_200_000


# ----- real files (FFmpeg)


def _has_libx265() -> bool:
    if not transcode.available():
        return False
    out = subprocess.run(  # noqa: S603 - fixed arguments
        [shutil.which("ffmpeg") or "ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=30,
        check=False).stdout
    return "libx265" in out


def _kbps(path: Path) -> float:
    out = subprocess.run(  # noqa: S603 - fixed probe arguments and a temporary test file
        [shutil.which("ffprobe") or "ffprobe", "-v", "error", "-show_entries", "format=size,duration", "-of",
         "default=nw=1:nk=1", str(path)], capture_output=True, text=True, timeout=30, check=True).stdout.split()
    return float(out[1]) * 8 / float(out[0]) / 1000 if len(out) == 2 else 0.0


@pytest.mark.skipif(not _has_libx265(), reason="needs ffmpeg with libx265")
def test_a_real_low_rate_hevc_film_converts_under_its_cap(tmp_path: Path) -> None:
    """A noisy 640x360 HEVC film at 600 kbit/s (the kit film's size and rate; day-16 review: over its 618 kbit/s floor,
    so the source's need decides): ffprobe's rate goes into the plan, and libx264 at the event-HLS profile writes
    several times the cap without it; with it, within 25 % of the cap (the 4 s VBV's start-up over a 20 s clip may add
    up to 20 %, and the forced keyframes)."""
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    film = tmp_path / "film.mkv"
    subprocess.run(  # noqa: S603 - fixed encoder arguments and a temporary test file
        [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=24:d=20,noise=alls=40:allf=t", "-c:v",
         "libx265", "-preset", "ultrafast", "-b:v", "600k", "-x265-params", "log-level=error", "-pix_fmt", "yuv420p",
         str(film)], check=True, timeout=120)
    info = transcode.plan(transcode._run_ffprobe(film), "video/x-matroska")
    assert not info["copy_video"] and info["video"]["codec"] == "hevc"
    cap = transcode.video_cap(info)
    assert cap is not None and transcode.cap_floor(info) < cap < 1.3 * 600_000 * 1.4

    def encode(args: list[str], name: str) -> float:
        out = tmp_path / name
        subprocess.run(  # noqa: S603 - fixed encoder arguments and a temporary test file
            [ffmpeg, "-v", "error", "-i", str(film), *args, "-an", "-f", "mp4", str(out)], check=True, timeout=120)
        return _kbps(out)

    capped = transcode._video_args(info, gpu.CPU, 2, False)
    uncapped = capped[:capped.index("-maxrate")]
    assert encode(uncapped, "before.mp4") > 2 * cap / 1000  # the U16-2 shape: far over the source's need
    assert encode(capped, "after.mp4") < 1.25 * cap / 1000
