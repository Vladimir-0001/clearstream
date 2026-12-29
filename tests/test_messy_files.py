"""Selection and delivery regressions from the isolated messy-file sweep."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from app import gpu, indexer, partial, transcode, vod


@pytest.mark.parametrize("film", [True, False])
@pytest.mark.parametrize("name", ["Extras/Bonus.mkv", "Samples/s.mkv", "Behind_the_scenes/clip.mp4",
                                  "film.sample.mkv", "clip-featurette.mkv", "www.example.com.mp4"])
def test_play_now_skips_the_same_extras_as_the_library(tmp_path: Path, film: bool, name: str) -> None:
    extra = {"name": f"Pack/{name}", "size": 120 * 1024**2}
    video = {"name": "Pack/Example.S01E02.mkv", "size": 64 * 1024**2}
    path = tmp_path / "Pack" / name
    path.parent.mkdir(parents=True)
    path.touch()
    assert indexer.is_extra(path, tmp_path)
    assert partial.pick_file([extra, video], film=film) == video
    assert partial.pick_file([extra], film=film) is None
    assert partial._episode_videos([extra, video]) == [video]


def test_selection_still_respects_priority_progress_and_size() -> None:
    skipped = {"name": "Pack/larger.mkv", "priority": 0, "size": 600 * 1024**2}
    done = {"name": "Pack/Example.S01E01.mkv", "progress": 1, "size": 500 * 1024**2}
    first = {"name": "Pack/Example.S01E02.mkv", "size": 250 * 1024**2}
    second = {"name": "Pack/Example.S01E03.mkv", "size": 300 * 1024**2}
    files = [skipped, done, first, second]
    assert partial.pick_file(files, film=False) == first
    assert partial.pick_file(files, film=True) == done
    domain = {"name": "Pack/Example.com.mp4", "size": indexer.PROMO_MAX_BYTES + 1}
    assert partial.pick_file([domain], film=True) == domain


@pytest.mark.parametrize("width,height", [(255, 143), (256, 143), (255, 144)])
@pytest.mark.parametrize("encoder", [gpu.CPU, gpu.NVENC, gpu.CUDA, gpu.VAAPI])
def test_odd_conversions_fit_even_without_downscaling(width: int, height: int, encoder: str) -> None:
    info = {"video": {"width": width, "height": height, "pix_fmt": "yuv444p", "codec": "h264"}}
    args = transcode._video_args(info, encoder, 2, False)
    assert "-vf" in args
    chain = args[args.index("-vf") + 1]
    assert "w=ceil(iw/2)*2:h=ceil(ih/2)*2" in chain


@pytest.mark.anyio
@pytest.mark.usefixtures("fresh_playback")
@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe required")
async def test_odd_video_has_picture_and_sound_through_the_last_piece(tmp_path: Path) -> None:
    src = tmp_path / "odd.mkv"
    await asyncio.to_thread(subprocess.run, [
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=256x144:rate=24",
        "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000", "-t", "13",
        "-vf", "format=yuv444p,crop=255:143", "-c:v", "libx264", "-preset", "veryfast",
        "-g", "48", "-pix_fmt", "yuv444p", "-c:a", "aac", str(src),
    ], check=True, timeout=30)
    info = await transcode.probe(src, "video/x-matroska")
    assert info["video"]["width"] == 255 and info["video"]["height"] == 143
    event = tmp_path / "event"
    event.mkdir()
    await asyncio.to_thread(subprocess.run, transcode.hls_args(src, info, 0, 0, event), check=True, timeout=30)
    parts = sorted(event.glob("seg*.m4s"))
    assert len(parts) >= 6
    joined = tmp_path / "joined.mp4"
    joined.write_bytes((event / "init.mp4").read_bytes() + b"".join(part.read_bytes() for part in parts))
    raw = transcode._run_ffprobe(joined)
    assert {s["codec_type"] for s in raw["streams"]} == {"audio", "video"}
    video = transcode._first_video(raw)
    assert video and (video["width"], video["height"]) == (256, 144)
    assert float(raw["format"]["duration"]) >= 12.9
    session = await vod.start(src, info, 0, 0, tmp_path / "native")
    try:
        for i in (0, len(session.boundaries) - 2):
            joined.write_bytes(await vod.file(session, f"init{i:05d}.mp4") + await vod.file(session, f"seg{i:05d}.m4s"))
            streams = transcode._run_ffprobe(joined)["streams"]
            assert {s["codec_type"] for s in streams} == {"audio", "video"}
    finally:
        await vod.stop(session.id)
