"""Day 25 (docs/STREAMING.md "Day 25: every soundtrack in one session"): a native VOD session asked for every
soundtrack (``all_audio``, the Android TV app) carries them all in each fragment, in the file's order, so the app
switches Audio by track selection instead of reopening the session. Web and iPhone players don't ask, and their
sessions stay one soundtrack. Tolerant conversions, unknown rates and films whose other soundtracks would add more than
``EVERY_AUDIO_SHARE`` to the bytes (slow links) keep one too.
"""

from __future__ import annotations

import asyncio
import itertools
import math
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from app import transcode, vod
from tests import fmp4
from tests.test_transcode import MKV, _probe, mkv_client  # noqa: F401 - fixture
from tests.test_vod import clean_vod  # noqa: F401 - shared fixture

RATE = {"bit_rate": 8_000_000}  # a 1080p film's picture: the other soundtracks are well under 10 % of it


async def _three_soundtracks(tmp_path: Path) -> Path:
    """40 s of H.264 with three soundtracks: AC-3 5.1 (converted), AAC stereo (copied), AC-3 stereo (converted)."""
    src = tmp_path / "movie.mkv"
    await asyncio.to_thread(subprocess.run, [
        shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24000/1001",
        *[a for hz in (440, 550, 660) for a in ("-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate=48000")],
        "-t", "40", "-map", "0", "-map", "1", "-map", "2", "-map", "3", "-c:v", "libx264", "-g", "48",
        "-c:a:0", "ac3", "-ac:a:0", "6", "-c:a:1", "aac", "-ac:a:1", "2", "-c:a:2", "ac3", "-ac:a:2", "2",
        "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=spa", "-metadata:s:a:2", "language=fre",
        str(src)], check=True, capture_output=True)
    return src


def _languages(init: bytes) -> list[str]:
    """Each sound track's mdhd language, in track order: the Android app picks a soundtrack by that order."""
    moov = fmp4.find(init, "moov")
    found = []
    for trak in fmp4.children(init, moov, "trak"):
        if init[fmp4.find(init, "mdia", "hdlr", parent=trak).body + 8:][:4] == b"soun":
            mdhd = fmp4.find(init, "mdia", "mdhd", parent=trak)
            packed = int.from_bytes(init[mdhd.body + (32 if init[mdhd.body] == 1 else 20):][:2], "big")
            found.append("".join(chr(((packed >> s) & 31) + 0x60) for s in (10, 5, 0)))
    return found


@pytest.mark.anyio
@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
async def test_a_session_asked_for_every_soundtrack_carries_them_all_on_one_clock(tmp_path) -> None:
    src = await _three_soundtracks(tmp_path)
    info = await transcode.probe(src, "video/x-matroska")
    info = info | {"copy_video": True, "video": info["video"] | RATE}
    s = await vod.start(src, info, 0, 1, tmp_path / "hls", all_audio=True)  # the Spanish track asked for
    assert s.all_audio and s.info["copy_video"]
    spans = []
    for index in (1, 2, 3):
        init = await vod.file(s, f"init{index:05d}.mp4")
        kinds = [t.kind for t in fmp4.init_tracks(init).values()]
        assert kinds.count("soun") == 3 and kinds.count("vide") == 1, f"before: one soundtrack per session ({kinds})"
        assert _languages(init) == ["eng", "spa", "fre"], "in the file's order, the order the app picks by"
        spans.append(fmp4.track_spans(init, await vod.file(s, f"seg{index:05d}.m4s")))
    # Every soundtrack's fragments are re-timed onto the movie clock and join exactly (one encoder, four trafs).
    for before, after in itertools.pairwise(spans):
        assert before.keys() == after.keys() and len(before) == 4
        for track, (scale, _first, end) in before.items():
            assert after[track][1] == end, f"track {track}: gap/overlap {(after[track][1] - end) / scale:+.4f}s"
    for scale, first, _end in spans[0].values():
        assert abs(first / scale - s.boundaries[1]) < 0.1
    await vod.stop(s.id)


@pytest.mark.anyio
@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
async def test_a_session_that_did_not_ask_keeps_one_soundtrack_the_one_asked(tmp_path) -> None:
    src = await _three_soundtracks(tmp_path)
    info = await transcode.probe(src, "video/x-matroska")
    info = info | {"copy_video": True, "video": info["video"] | RATE}
    s = await vod.start(src, info, 0, 2, tmp_path / "hls")  # the web player and the iPhone: no all_audio
    assert not s.all_audio
    init = await vod.file(s, "init00001.mp4")
    assert [t.kind for t in fmp4.init_tracks(init).values()].count("soun") == 1
    args = transcode.hls_args(src, s.info, 0.0, 2, tmp_path, mobile=True)
    assert args[args.index("-map", args.index("-map") + 1) + 1] == "0:a:2?" and "-c:a" in args
    await vod.stop(s.id)


def _plan(audio: int, rate: int | None, copy: bool = True) -> dict[str, Any]:
    raw = _probe(MKV, audio=[("ac3", 6)] * audio)
    if rate is not None:
        raw["streams"][0]["bit_rate"] = str(rate)
    return transcode.plan(raw, "video/x-matroska") | {"copy_video": copy}


@pytest.mark.parametrize(("audio", "rate", "copy", "every"), [
    (3, 8_000_000, True, True),  # 2 x 192k over 8.2 Mbit/s: 4.7 %
    (2, 1_500_000, True, False),  # a small x265-sized rate: 192k is 11 %, past the share
    (6, 8_000_000, True, False),  # five dubs on a 1080p film: 11.4 %
    (3, None, True, False),  # a rate nobody knows: one track, as before
    (3, 8_000_000, False, False),  # a tolerant conversion: its audio stages pick the track
    (1, 8_000_000, True, False),  # nothing to switch to
])
def test_every_soundtrack_only_where_it_costs_little_and_nothing_picks_another(audio, rate, copy, every) -> None:
    info = _plan(audio, rate, copy)
    assert transcode.every_audio(info, True) is every
    assert transcode.every_audio(info, False) is False, "only when asked"
    args = transcode.hls_args("/m.mkv", info, 0.0, 0, Path("/hls"), all_audio=True)
    assert ("0:a?" in args) is every and (f"-c:a:{audio - 1}" in args) is every


@pytest.mark.parametrize("bad", [{"codec": None}, {"channels": None}, {"channels": 0}, {"channels": 10}])
def test_a_soundtrack_ffprobe_cannot_name_keeps_one_track(bad) -> None:
    # Review of #140: every track is decoded in the one audio stage, so a dub with no known decoder or an odd
    # layout would fail the whole start of a film that plays today with one soundtrack.
    info = _plan(3, 8_000_000, True)
    assert transcode.every_audio(info, True) is True
    info["audio"][2] = {**info["audio"][2], **bad}
    assert transcode.every_audio(info, True) is False


def test_each_soundtrack_gets_its_own_codec_and_hls_never_copies_mp3() -> None:
    raw = _probe(MKV, audio=[("eac3", 6), ("aac", 2), ("mp3", 2)])
    raw["streams"][0]["bit_rate"] = "20000000"
    info = transcode.plan(raw, "video/x-matroska")
    args = transcode.hls_args("/m.mkv", info, 0.0, 1, Path("/hls"), all_audio=True)
    at = {flag: args[args.index(flag) + 1] for flag in ("-c:a:0", "-c:a:1", "-c:a:2", "-ac:a:0", "-b:a:2")}
    assert at == {"-c:a:0": "aac", "-c:a:1": "copy", "-c:a:2": "aac", "-ac:a:0": "2", "-b:a:2": "192k"}
    assert "-c:a" not in args, "no plain -c:a that would set every track at once"
    progressive = transcode.ffmpeg_args("/m.mkv", info, 0.0, 1)
    assert "0:a:1?" in progressive and "-c:a:2" not in progressive, "/transcode is unchanged"


def _boundaries(duration: float) -> tuple[tuple[float, ...], tuple[float, ...]]:
    points = (*map(float, range(0, math.ceil(duration), vod.SEGMENT_SECONDS)), duration)
    return points, points[:-1]


@pytest.fixture
def indexed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def index(path: Path, duration: float, stamp: tuple[int, float] | None, budget: float,
                    prefix: tuple[str, ...] = (), media_id: int | None = None,
                    ) -> tuple[tuple[float, ...], tuple[float, ...]] | None:
        return _boundaries(duration)

    monkeypatch.setattr(vod, "_index", index)


@pytest.mark.usefixtures("indexed")
def test_the_route_says_when_a_session_carries_every_soundtrack(mkv_client, monkeypatch) -> None:  # noqa: F811
    client, mid = mkv_client
    raw = _probe(MKV, audio=[("eac3", 6), ("aac", 2), ("ac3", 6)])
    raw["streams"][0]["bit_rate"] = "8000000"
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: raw)
    transcode._probe_cache.clear()
    try:
        asked = client.get(f"/api/media/{mid}/hls", params={"native_vod": "true", "audio": 1, "all_audio": "true"})
        assert asked.status_code == 200, asked.text
        body = asked.json()
        assert body["audio_tracks"] == "all" and vod._sessions[body["session"]].all_audio
        assert vod._sessions[body["session"]].audio == 1, "the asked track is kept (a later one-track run plays it)"
        plain = client.get(f"/api/media/{mid}/hls", params={"native_vod": "true", "audio": 1}).json()
        assert "audio_tracks" not in plain and not vod._sessions[plain["session"]].all_audio, "web and iPhone: as before"
        forced = client.get(f"/api/media/{mid}/hls",
                            params={"native_vod": "true", "all_audio": "true", "force": "true"}).json()
        assert "audio_tracks" not in forced, "a forced conversion keeps one soundtrack: the app reloads for Audio"
    finally:
        vod._sessions.clear()
        vod._reaper = None
