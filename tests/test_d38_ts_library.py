"""Day 38 (#517 (a), the lead's P1): an MPEG-TS film (.ts/.m2ts) is a video everywhere, from one list.

The re-press report's job 31 (582964ae, a 1.91 GiB .ts, Get & play's #1 copy) had no need for 47 s with its opening on disk:
the library's own extension list (``indexer.VIDEO_EXT``) had no .ts, so ``partial.stream_option`` found no library
row, ``index_file`` refused the file, and the download carried no ``stream`` (no ready, no need, no deadlines). Once
finished, the same copy stayed "Adding to your library" for good: the scan skipped it too. The download side
(``partial.VIDEO_SUFFIXES``) and subtitles had .ts all along; the lists had drifted. Now they come from
``app.formats``, and the drift test below fails if a list stops matching them.

Timing-lint clean: no sleeps, no float wall-clock assertions.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from app import formats, indexer, partial, subtitles, transcode

TS_HASH = "7a" * 20
needs_ffmpeg = pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")


def _film(downloads: Path, ext: str, size: int = 4096, data: bytes | None = None) -> Path:
    """A .ts film: zeros by default (a download whose opening hasn't arrived), or the bytes given."""
    path = downloads / "Probe.Film.2024.1080p.WEB" / f"Probe.Film.2024.1080p.WEB{ext}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0" * size if data is None else data)
    return path


TS_BYTES = (b"\x47\x1f\xff\x10" + b"\xff" * 184) * 2000  # 376 KB of MPEG-TS null packets: a finished copy's bytes


@pytest.mark.parametrize("ext", [".ts", ".m2ts", ".TS"])
def test_the_library_takes_an_mpeg_ts_film_as_video_mp2t(authed, ext: str) -> None:
    """``index_file`` (Play's one-file add) and ``classify`` (the scan's) take MPEG-TS, typed video/mp2t."""
    state = authed.app.state.cs
    path = _film(Path(state.settings.downloads_dir), ext)
    assert indexer.classify(path) == ("video", "video/mp2t")
    assert state.indexer.index_file(0, path) is True
    with state.db.connect() as conn:
        row = conn.execute("SELECT kind, mime FROM media WHERE rel_path = ?",
                           (path.relative_to(state.settings.downloads_dir).as_posix(),)).fetchone()
    assert (row["kind"], row["mime"]) == ("video", "video/mp2t")


def test_a_finished_ts_download_is_found_by_the_scan_so_it_turns_ready(authed) -> None:
    """Before: the scan skipped the finished .ts, so its download stayed "finishing / Adding to your library"
    (watch.py: ``ready`` only with library rows under the download's folder) for good."""
    from app.watch import torrent_files

    state = authed.app.state.cs
    downloads = Path(state.settings.downloads_dir)
    path = _film(downloads, ".ts", data=TS_BYTES)  # finished: its bytes are on disk (tests/test_d38_ts_content.py)
    state.indexer.scan()
    folder = path.parent.relative_to(downloads).as_posix()
    rows = torrent_files(state.db, folder, "admin")
    assert [r["rel_path"] for r in rows] == [path.relative_to(downloads).as_posix()]


def test_a_downloading_ts_film_gets_a_stream_so_play_has_its_need(authed, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real ``stream_option`` for a .ts download still fetching: the library step takes it, so the answer
    carries ``ready``/``need_bytes`` (before: None, Play waited blind)."""
    state = authed.app.state.cs
    downloads = Path(state.settings.downloads_dir)
    path = _film(downloads, ".ts", 1 << 16)
    name = path.relative_to(downloads).as_posix()
    torrent = {"hash": TS_HASH, "name": path.parent.name, "progress": 0.03, "dlspeed": 1 << 20, "state": "downloading",
               "save_path": state.settings.qbit_save_path, "num_seeds": 4, "num_complete": 10, "num_leechs": 2}

    async def files(info_hash: str) -> list[dict[str, Any]]:
        assert info_hash == TS_HASH
        return [{"index": 0, "name": name, "size": 2 << 30, "progress": 0.03, "priority": 1}]

    pf = partial.PartialFile(TS_HASH, 0, path, 2 << 30, 0, 2 << 20)

    async def find(_state: Any, p: Path, _torrents: Any = None) -> partial.PartialFile | None:
        return pf if p == path else None

    async def opening(_state: Any, _pf: Any, _speed: Any = None, **_kw: Any) -> dict[str, Any]:
        assert _kw["full_cache"] is True
        return {"ready": False, "head_fraction": 0.5, "need_bytes": 25 << 20, "opening": 40, "held": False}

    monkeypatch.setattr(state.qbit, "files", files)
    monkeypatch.setattr(partial, "find", find)
    monkeypatch.setattr(partial, "opening", opening)
    stream = asyncio.run(partial.stream_option(state, torrent, "admin"))
    assert stream is not None, "no stream: Play gets no readiness, need or deadlines for a .ts copy"
    assert (stream["ready"], stream["need_bytes"], stream["media"]["mime"]) == (False, 25 << 20, "video/mp2t")


def test_every_is_this_a_video_list_comes_from_one_place() -> None:
    """The drift guard. A list that leaves a format out on purpose says so in ``app/formats.py``."""
    assert set(indexer.VIDEO_EXT) == set(formats.VIDEO_MIME) == formats.VIDEO_SUFFIXES
    assert indexer.VIDEO_EXT == formats.VIDEO_MIME
    # Downloads: every library video but .ogv, which the gate's demuxer whitelist has no ogg for
    assert partial.VIDEO_SUFFIXES == formats.DOWNLOAD_SUFFIXES == formats.VIDEO_SUFFIXES - {".ogv"}
    # Subtitle names: wider on purpose (a sidecar beside any video-looking name)
    assert subtitles.VIDEO_SUFFIXES is formats.SUBTITLE_VIDEO_SUFFIXES
    wider = formats.SUBTITLE_VIDEO_SUFFIXES - formats.VIDEO_SUFFIXES
    assert wider == {".wmv", ".mpg", ".mpeg"} and formats.VIDEO_SUFFIXES <= formats.SUBTITLE_VIDEO_SUFFIXES
    # Every suffix a download can play through the gate has a demuxer the gate allows
    allowed = set(transcode.GATE_FORMATS.split(","))
    assert {formats.GATE_DEMUXER[s] for s in formats.DOWNLOAD_SUFFIXES} <= allowed
    assert set(formats.GATE_DEMUXER) == formats.DOWNLOAD_SUFFIXES


def test_mpeg_ts_never_plays_direct_in_a_browser() -> None:
    """video/mp2t is not browser-playable: the plan is remux (H.264) or transcode, never direct."""
    from app.routers.media import BROWSER_PLAYABLE

    assert "video/mp2t" not in BROWSER_PLAYABLE
    info = {"format": {"format_name": "mpegts", "duration": "5400"},
            "streams": [{"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p", "width": 1920,
                         "height": 1080},
                        {"codec_type": "audio", "codec_name": "aac", "profile": "LC", "channels": 2}]}
    assert transcode.plan(info, "video/mp2t")["mode"] == "remux"
    assert transcode.plan(info, "video/mp2t", hevc=True)["mode"] == "remux"
    assert PurePosixPath("x.ts").suffix not in transcode.MP4_SUFFIXES


AAC = {"codec": "aac", "profile": "LC", "channels": 2, "default": True, "language": "eng", "stream": 1}
MP3 = {"codec": "mp3", "channels": 2, "default": False, "language": "eng", "stream": 2}
COPY = {"mode": "remux", "copy_video": True, "duration": 600.0,
        "video": {"codec": "h264", "pix_fmt": "yuv420p", "width": 1920, "height": 1080, "fps": 24.0, "bit_rate": 8e6}}


def _bsf(args: list[str]) -> list[tuple[str, str]]:
    return [(a, args[i + 1]) for i, a in enumerate(args) if a.startswith("-bsf:a")]


@pytest.mark.parametrize("name", ["film.ts", "film.M2TS", "http://127.0.0.1:41234/tok.ts"])
def test_copied_aac_from_mpeg_ts_is_repacked_for_mp4(tmp_path: Path, name: str) -> None:
    """MPEG-TS carries AAC as ADTS; MP4 (HLS fMP4 and the progressive copy) needs its AudioSpecificConfig. Before,
    the copy wrote an init with none (hls.js: codec ``mp4a.40``, Chrome refused the SourceBuffer) and FFmpeg 5.1 died
    at its first audio packet, so every TS remux fell to a full re-encode."""
    path = name if name.startswith("http") else tmp_path / name
    info = COPY | {"audio": [AAC]}
    assert _bsf(transcode.hls_args(path, info, 0.0, 0, tmp_path)) == [("-bsf:a", "aac_adtstoasc")]
    assert _bsf(transcode.ffmpeg_args(path, info, 0.0, 0)) == [("-bsf:a", "aac_adtstoasc")]
    # every soundtrack: only the copied AAC gets it (the filter refuses MP3; HLS turns that MP3 into AAC anyway)
    every = info | {"audio": [AAC, MP3]}
    assert _bsf(transcode.ffmpeg_args(path, every, 0.0, 0)) == [("-bsf:a", "aac_adtstoasc")]  # soundtrack 0: AAC
    assert _bsf(transcode.ffmpeg_args(path, every, 0.0, 1)) == []  # soundtrack 1: the copied MP3
    assert transcode.every_audio(every, True), "the every-soundtrack branch must be the one under test"
    args = transcode._conversion_args(path, every, 0.0, 0, all_audio=True)
    assert _bsf(args) == [("-bsf:a:0", "aac_adtstoasc")]


def _without_bsf(args: list[str]) -> list[str]:
    out: list[str] = []
    skip = False
    for a in args:
        if skip:
            skip = False
        elif a.startswith("-bsf:a"):
            skip = True
        else:
            out.append(a)
    return out


@pytest.mark.parametrize(("audio", "soundtrack"), [([AAC], 0), ([AAC, MP3], 0), ([AAC, MP3], 1), ([MP3], 0),
                                                   ([AAC | {"channels": 6}], 0)],
                         ids=["aac", "aac+mp3/0", "aac+mp3/1", "mp3", "5.1"])
def test_a_ts_command_is_the_mkv_command_plus_only_the_repack(tmp_path: Path, audio: list[Any], soundtrack: int) -> None:
    """The desk review's nit 1: for the same streams, a .ts file's FFmpeg command is exactly the .mkv one with only
    ``-bsf:a* aac_adtstoasc`` added, on every builder (HLS, progressive, every soundtrack); other containers get none."""
    info = COPY | {"audio": audio}
    mkv, ts = tmp_path / "film.mkv", tmp_path / "film.ts"
    builders = [
        lambda p: transcode.hls_args(p, info, 0.0, soundtrack, tmp_path),
        lambda p: transcode.hls_args(p, info, 30.0, soundtrack, tmp_path),
        lambda p: transcode.ffmpeg_args(p, info, 0.0, soundtrack),
        lambda p: transcode._conversion_args(p, info, 0.0, soundtrack, all_audio=True),
    ]
    for build in builders:
        mkv_args, ts_args = build(mkv), build(ts)
        assert _bsf(mkv_args) == []
        assert _without_bsf(ts_args) == [str(ts) if a == str(mkv) else a for a in mkv_args]
        assert {v for _, v in _bsf(ts_args)} <= {"aac_adtstoasc"}


def test_other_containers_and_converted_audio_are_unchanged(tmp_path: Path) -> None:
    for name in ("film.mkv", "film.mp4", "film.avi"):
        assert _bsf(transcode.hls_args(tmp_path / name, COPY | {"audio": [AAC]}, 0.0, 0, tmp_path)) == []
    converted = COPY | {"audio": [AAC | {"channels": 6}]}  # 5.1 AAC is converted to stereo AAC: nothing to repack
    assert _bsf(transcode.hls_args(tmp_path / "film.ts", converted, 0.0, 0, tmp_path)) == []
    assert _bsf(transcode.hls_args(tmp_path / "film.ts", COPY | {"audio": [MP3]}, 0.0, 0, tmp_path)) == []


@needs_ffmpeg
def test_a_real_ts_remux_writes_an_hls_init_the_browser_takes(tmp_path: Path) -> None:
    """Real FFmpeg: an H.264/AAC .ts through the HLS copy command writes init.mp4 with the AAC config and segments."""
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    film = tmp_path / "Probe.Film.ts"
    subprocess.run(  # noqa: S603 - fixed arguments and a temporary test file
        [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=24:d=6", "-f", "lavfi",
         "-i", "sine=frequency=440:duration=6", "-c:v", "libx264", "-preset", "ultrafast", "-g", "24",
         "-c:a", "aac", "-f", "mpegts", str(film)], check=True, timeout=120)
    probed = json.loads(subprocess.run(  # noqa: S603 - fixed probe arguments and a temporary test file
        [shutil.which("ffprobe") or "ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
         str(film)], check=True, timeout=60, capture_output=True, text=True).stdout)
    info = transcode.plan(probed, "video/mp2t")
    assert info["mode"] == "remux" and info["copy_video"]
    out = tmp_path / "hls"
    out.mkdir()
    args = transcode.hls_args(film, info, 0.0, 0, out)
    done = subprocess.run(args, timeout=120, capture_output=True, text=True)  # noqa: S603 - the app's own command
    assert done.returncode == 0, done.stderr
    init = (out / "init.mp4").read_bytes()
    esds = init.find(b"esds")
    assert esds > 0 and b"\x05\x80\x80\x80" in init[esds:esds + 64], "init.mp4 carries no AudioSpecificConfig"
    assert len(list(out.glob("seg*.m4s"))) >= 2


def _ts_film(path: Path, seconds: int) -> None:
    subprocess.run(  # noqa: S603 - fixed arguments and a temporary test file
        [shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s=320x180:r=24:d={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}", "-c:v", "libx264",
         "-preset", "ultrafast", "-g", "48", "-c:a", "aac", "-ac", "2", "-f", "mpegts", str(path)],
        check=True, timeout=120)


@pytest.mark.anyio
@needs_ffmpeg
async def test_the_tv_s_native_vod_path_plays_a_ts_film_with_sound(tmp_path: Path, anyio_backend: Any) -> None:
    """The Samsung TV app asks ``/api/media/{id}/hls?native_vod=true`` for a finished film: real ``vod`` fragments of
    a real H.264/AAC .ts each decode with no error and have sound. Today a .ts has no fast keyframe index (MP4 stss /
    MKV Cues only) and the ffprobe fallback calls it ambiguous, so native VOD re-encodes the picture of a TS film
    (docs/STREAMING.md "Day 38"); a still-downloading TS takes the event-HLS copy that the tests above cover."""
    from app import vod

    film = tmp_path / "Probe.Film.ts"
    # 20 s: three pieces (0, 6, 12-20). At 12 s, fragment 2 was the 0.02 s sliver past 12 s, which a conversion now
    # joins to the piece before it (2a4798a42, docs/STREAMING.md "December 27: the empty last piece"): no fragment 2.
    await asyncio.to_thread(_ts_film, film, 20)
    info = await transcode.probe(film, "video/mp2t")
    assert info["mode"] == "remux" and info["copy_video"] and info["audio"][0]["codec"] == "aac"
    s = await vod.start(film, info, 0, 0, tmp_path / "hls")
    try:
        assert len(s.boundaries) - 1 == 3, s.boundaries
        for index in (0, 2):
            init, segment = await asyncio.gather(vod.file(s, f"init{index:05d}.mp4"),
                                                 vod.file(s, f"seg{index:05d}.m4s"))
            output = tmp_path / f"fragment-{index}.mp4"
            output.write_bytes(init + segment)
            data = transcode._run_ffprobe(output)
            assert {st["codec_name"] for st in data["streams"]} == {"h264", "aac"}
            ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
            decoded = await asyncio.to_thread(subprocess.run, [
                ffmpeg, "-v", "error", "-i", str(output), "-f", "null", "-"], capture_output=True, text=True, timeout=60)
            assert decoded.returncode == 0 and not decoded.stderr.strip(), decoded.stderr
            volume = await asyncio.to_thread(subprocess.run, [
                ffmpeg, "-nostats", "-i", str(output), "-map", "0:a:0", "-af", "volumedetect", "-f", "null", "-"],
                capture_output=True, text=True, timeout=60)
            mean = next(float(line.split("mean_volume:")[1].split()[0]) for line in volume.stderr.splitlines()
                        if "mean_volume:" in line)
            assert mean > -40, f"fragment {index}: silent ({mean} dB)"
    finally:
        await vod.stop(s.id)
