"""Day 5, playback team (docs/IOS-PLAYBACK.md "Day 5"): the server's half.

1. A session whose encoder stopped with an error after writing part of the film ended there: its playlist, /stats and
   anything it never wrote answer 404 with ``X-Clearstream-Ended: encoder`` (event HLS and native VOD); the segments it
   wrote are still served. Not for a session we stopped, one that wrote nothing (422 as before), one whose playlist
   was ended, nor a healthy session reaped or closed (day 3's assertions).
2. Native VOD runs that re-encode get day 4's damage tolerance and audio stages; copy runs are unchanged. Checked with
   real ffmpeg: a damaged film's fragments keep both tracks (before: one AAC sample 5.82 s long), and the audio
   timeline stays exact within a run and starts on the boundary after a restart.
3. ``gpu.failed`` counts only failures whose output names the GPU, so damaged files never switch NVENC off.
"""

from __future__ import annotations

import asyncio
import itertools
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import gpu, transcode, vod
from tests import test_d4_conversion as d4
from tests.test_gpu import gpu_on  # noqa: F401 - shared fixture
from tests.test_transcode import MKV, mkv_client  # noqa: F401 - shared fixture
from tests.test_vod import _track_spans
from tests.test_vod_fragments import FakeEncoder, copy_run

pytestmark = pytest.mark.usefixtures("fresh_playback")
ENDED = {"x-clearstream-ended": "encoder"}
HAVE_FFMPEG = transcode.available()
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="real FFmpeg/ffprobe not installed")


# ----- 1. event HLS: the encoder stopped after writing part of the film

def _fake_hls(code: int, *, write: bool = True, endlist: bool = False) -> str:
    """An "encoder" that writes init and segment 0 (or nothing), then exits with ``code``."""
    body = "import pathlib, sys\nd = pathlib.Path(sys.argv[1])\n"
    if write:
        body += ('(d / "init.mp4").write_bytes(b"init")\n(d / "seg00000.m4s").write_bytes(b"segment-0")\n'
                 f'(d / "index.m3u8").write_text("#EXTM3U\\n#EXTINF:2.0,\\nseg00000.m4s\\n{"#EXT-X-ENDLIST" if endlist else ""}\\n")\n')
    return body + f'sys.stderr.write("Error while decoding stream #0:0: Invalid data found\\n")\nsys.exit({code})\n'


def _start(client: TestClient, mid: int, monkeypatch: pytest.MonkeyPatch, script: str) -> str:
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, directory=None, **_k: [sys.executable, "-c", script,
                                                                                    str(_a[4])])
    sid = client.get(f"/api/media/{mid}/hls", params={"force": "true"}).json()["session"]
    deadline = time.monotonic() + 15
    while transcode._hls[sid].process.returncode is None:  # every audio stage tried when it wrote nothing
        assert time.monotonic() < deadline, "the fake encoder never ended"
        time.sleep(0.05)
    return sid


def test_an_encoder_that_stopped_after_output_ends_its_session_and_says_so(mkv_client: tuple[TestClient, int],  # noqa: F811
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client
    sid = _start(client, mid, monkeypatch, _fake_hls(1))
    playlist = client.get(f"/api/media/hls/{sid}/index.m3u8")
    assert playlist.status_code == 404 and playlist.headers.get("x-clearstream-ended") == "encoder"
    assert "x-clearstream-stopped" not in playlist.headers, "not the other screen's header: no client restarts at once"
    assert client.get(f"/api/media/hls/{sid}/seg00000.m4s").content == b"segment-0", "what it wrote still plays"
    never = client.get(f"/api/media/hls/{sid}/seg00001.m4s")
    assert never.status_code == 404 and never.headers.get("x-clearstream-ended") == "encoder"  # was 422
    stats = client.get(f"/api/media/hls/{sid}/stats")
    assert stats.status_code == 404 and stats.headers.get("x-clearstream-ended") == "encoder"
    # The player still sends DELETE (the session holds its place until then); afterwards it still says why.
    assert client.delete(f"/api/media/hls/{sid}").status_code == 204
    assert client.get(f"/api/media/hls/{sid}/stats").headers.get("x-clearstream-ended") == "encoder"


@pytest.mark.parametrize(("script", "playlist_status"), [(_fake_hls(1, write=False), 422),
                                                         (_fake_hls(1, endlist=True), 200), (_fake_hls(0), 200)])
def test_not_the_encoder_s_end_without_output_with_an_endlist_or_when_it_finished(
        mkv_client: tuple[TestClient, int],  # noqa: F811
        monkeypatch: pytest.MonkeyPatch, script: str, playlist_status: int) -> None:
    client, mid = mkv_client
    sid = _start(client, mid, monkeypatch, script)
    playlist = client.get(f"/api/media/hls/{sid}/index.m3u8")
    assert playlist.status_code == playlist_status and "x-clearstream-ended" not in playlist.headers
    assert transcode.stopped_headers(sid) is None


def test_a_healthy_session_reaped_or_stopped_is_not_the_encoder(mkv_client: tuple[TestClient, int],  # noqa: F811
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """The sessions team's day-3 rules: a deploy or the idle reaper ends a session with no header."""
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, **_k: [sys.executable, "-c", "import time; time.sleep(30)"])
    sid = client.get(f"/api/media/{mid}/hls").json()["session"]
    transcode._hls[sid].last_access -= transcode.HLS_IDLE_SECONDS + 1
    deadline = time.monotonic() + 15
    while sid in transcode._hls:  # the reaper (its own loop on the client's thread) stops it, killing ffmpeg
        assert time.monotonic() < deadline, "not reaped"
        time.sleep(0.05)
    gone = client.get(f"/api/media/hls/{sid}/stats")
    assert gone.status_code == 404 and "x-clearstream-ended" not in gone.headers
    assert "x-clearstream-stopped" not in gone.headers


def test_an_encoder_stop_is_no_screen_stopped_for_another() -> None:
    session = transcode.HlsSession("h", 1, Path("/nonexistent"), FakeEncoder(returncode=1), signin="phone")
    transcode._hls["h"] = session
    transcode.stopped("h", "encoder")
    assert transcode.stopped_screen("phone") is None, "the replaced-screen note must not name it"
    assert transcode.stopped_headers("h") == {"X-Clearstream-Ended": "encoder"}
    transcode.stopped("h2", "account")
    assert transcode.stopped_headers("h2") == {"X-Clearstream-Stopped": "account"}


# ----- 1. native VOD

@pytest.mark.anyio
async def test_a_vod_run_that_wrote_fragments_and_stopped_ends_the_session(anyio_backend, tmp_path: Path) -> None:
    session, run = copy_run(tmp_path, proc=FakeEncoder(7171, 1))
    vod._scan(session, run)
    assert run.high >= run.start
    served = await vod._from_run(session, run.high)  # what it wrote is still served
    assert served[1]
    assert vod.stats(session.id) is None and transcode.stopped_headers(session.id) == {"X-Clearstream-Ended": "encoder"}
    with pytest.raises(transcode.HlsSessionNotFound):
        session.manifest()
    with pytest.raises(transcode.HlsSessionNotFound):
        await vod._from_run(session, 0)  # a seek back would need a new run: the session ended
    await vod.stop(session.id)


@pytest.mark.anyio
async def test_a_vod_run_that_failed_before_any_fragment_still_answers_422(anyio_backend, tmp_path: Path) -> None:
    session, run = copy_run(tmp_path, proc=FakeEncoder(7172, 1), listed=0)
    run.gops.clear()
    for piece in run.directory.glob("gop*.m4s"):
        piece.unlink()
    with pytest.raises(transcode.TranscodeUnavailable):
        await vod._from_run(session, 2)
    assert vod.stats(session.id) is not None and transcode.stopped_headers(session.id) is None
    await vod.stop(session.id)


# ----- 2. native VOD runs that re-encode: day 4's tolerance and audio stages

HEVC10 = {"format": {"format_name": MKV, "duration": "60"},
          "streams": [{"codec_type": "video", "codec_name": "hevc", "pix_fmt": "yuv420p10le", "width": 640,
                       "height": 360},
                      {"codec_type": "audio", "codec_name": "aac", "channels": 2, "profile": "LC"},
                      {"codec_type": "audio", "codec_name": "ac3", "channels": 6}]}


def _built(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, copy: bool) -> dict[str, list[str]]:
    """The arguments a VOD run at fragment 3 builds, per audio stage (transcode.Conversion recorded)."""
    built: dict[str, list[str]] = {}
    seen: dict[str, Any] = {}

    class Recorder:
        def __init__(self, encoders: list[str], build: Any, produced: Any, label: str = "",
                     stages: tuple[str, ...] = (), **_marks: Any) -> None:
            seen["stages"] = stages
            built.update({stage: build(encoders[0], stage) for stage in stages})
            self.encoder, self.returncode = encoders[0], None

        async def start(self) -> Recorder:
            return self

    monkeypatch.setattr(transcode, "Conversion", Recorder)
    info = transcode.plan(HEVC10, "video/x-matroska") | {"copy_video": copy}
    session = vod.VodSession("v", tmp_path / "a.mkv", info, 0, tmp_path, tuple(map(float, range(0, 61, 6))), 0.0,
                             tuple(map(float, range(0, 60, 6))))

    async def run() -> None:
        made = await vod._start_run(session, 3)
        made.pacer.cancel()  # type: ignore[union-attr]

    asyncio.run(run())
    vod._runs.clear()
    built["stages"] = list(seen["stages"])
    return built


def test_a_vod_re_encode_tolerates_damage_and_has_the_audio_stages(tmp_path: Path,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    built = _built(tmp_path, monkeypatch, copy=False)
    assert built.pop("stages") == ["decode", "coerce", "other", "silent"]
    for stage, args in built.items():
        assert d4._before_input(args, "-err_detect") and args[args.index("-max_error_rate") + 1] == "1", stage
        assert args[args.index("-c:a") + 1] == "aac", stage  # never copied: lost packets can't be filled
        assert args[args.index("-max_interleave_delta") + 1] == "60000000", stage
        # The VOD profile is otherwise as it was: its grid, its muxer option on the output (after the silent stage's
        # lavfi input too), its speed and ceiling.
        out = len(args) - 1 - args[::-1].index("-f")
        assert args[out + 1] == "hls" and args[out - 2:out] == [transcode.segment_options_flag(),
                                                                "movflags=+skip_sidx:use_editlist=0"], stage  # day 13
        assert args[args.index("-start_number") + 1] == "3" and args[args.index("-hls_time") + 1] == "6"
        assert args[args.index("-maxrate") + 1] == "8M" and args[args.index("-preset") + 1] == "ultrafast"
    assert built["decode"][built["decode"].index("-af") + 1] == "aresample=async=1:first_pts=0"
    assert "-reinit_filter:a" in built["coerce"]
    assert built["other"][built["other"].index("-map", built["other"].index("-map") + 1) + 1] == "0:a:1?"
    assert "anullsrc=channel_layout=stereo:sample_rate=48000" in built["silent"]


def test_a_vod_copy_run_is_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    built = _built(tmp_path, monkeypatch, copy=True)
    assert built.pop("stages") == ["decode"]
    args = built["decode"]
    assert not {"-err_detect", "-max_error_rate", "-max_interleave_delta", "-af", "-reinit_filter:a"} & set(args)
    assert args[args.index("-c:v") + 1] == "copy" and args[args.index("-c:a") + 1] == "copy"
    assert args[1:3] == ["-copyts", "-start_at_zero"] and args[args.index("-hls_time") + 1] == "0.1"


def _stage_script(directory: Path, fail: bool) -> list[str]:
    body = ("import sys\nsys.stderr.write('Rematrix is needed between 42 channels and stereo')\nsys.exit(1)\n" if fail
            else f"import pathlib\npathlib.Path({str(directory / 'seg00003.m4s')!r}).write_bytes(b'x')\n")
    return [sys.executable, "-c", body, "-f", "hls", "-hls_time", "6", "-hls_segment_filename", "x", "out"]


@pytest.mark.anyio
async def test_a_vod_run_s_damaged_audio_tries_the_next_stage_on_the_gpu_and_never_counts_against_it(
        anyio_backend, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tried: list[tuple[str, str]] = []

    def fake_hls_args(path: Path, info: dict[str, Any], start: float, audio: int, directory: Path, *,
                      encoder: str = gpu.CPU, audio_stage: str = "decode", **_k: Any) -> list[str]:
        tried.append((encoder, audio_stage))
        return _stage_script(directory, fail=audio_stage == "decode")

    async def chain(_info: Any) -> list[str]:
        return [gpu.NVENC, gpu.CPU]

    monkeypatch.setattr(transcode, "hls_args", fake_hls_args)
    monkeypatch.setattr(gpu, "chain", chain)
    monkeypatch.setattr(gpu, "claim", lambda _e, held=None: True)  # held: day 9's gpu.Hold
    info = transcode.plan(HEVC10, "video/x-matroska")
    session = vod.VodSession("v2", tmp_path / "a.mkv", info, 0, tmp_path, tuple(map(float, range(0, 61, 6))), 0.0,
                             tuple(map(float, range(0, 60, 6))))
    run = await vod._start_run(session, 3)
    assert await run.proc.wait() == 0
    assert tried == [(gpu.NVENC, "decode"), (gpu.NVENC, "coerce")], "the next stage on the same GPU encoder"
    assert gpu._failures == 0
    await vod._stop_run(session)


# ----- 2. real ffmpeg

@needs_ffmpeg
@pytest.mark.anyio
async def test_a_damaged_film_s_vod_fragments_keep_both_tracks(anyio_backend, tmp_path: Path) -> None:
    """Day 4's marker film (MPEG-4 + AAC, re-encoded for every browser) with 12 % random bytes at 40 %. Before, the
    VOD run copied its AAC: fragment 4 held one audio sample 5.82 s long over the lost packets."""
    film = d4._marker_film(tmp_path / "film.mkv", ["-c:v", "mpeg4", "-q:v", "4"], seconds=48)
    d4._damage(film)
    info = d4._probe(film)
    assert not info["copy_video"]
    session = await vod.start(film, info, 0, 0, tmp_path / "hls")
    out = tmp_path / "out"
    out.mkdir()
    for i in range(len(session.boundaries) - 1):
        init, media = await vod.file(session, f"init{i:05d}.mp4"), await vod.file(session, f"seg{i:05d}.m4s")
        if i == 0:
            (out / "init.mp4").write_bytes(init)
        (out / f"seg{i:05d}.m4s").write_bytes(media)
    await vod.stop(session.id)
    assert d4._check_tracks(out) == []
    offsets = d4._av_offsets(out)
    assert len(offsets) >= 30 and max(map(abs, offsets)) <= 0.1, offsets


@needs_ffmpeg
@pytest.mark.anyio
async def test_the_spliced_audio_timeline_stays_exact_within_a_run_and_restarts_on_the_boundary(
        anyio_backend, tmp_path: Path) -> None:
    """Stereo AAC, the source whose audio a VOD re-encode used to copy. Measured (docs/IOS-PLAYBACK.md "Day 5"): within
    a run every track ends exactly where the next fragment starts, before and after; a run restarted at fragment 3
    starts both tracks exactly on its boundary; the seam to an earlier run's fragment is -39 ms video / -48 ms audio,
    as for every film whose audio was already encoded (AC3; before, -18 / -26 ms with copied AAC)."""
    src = tmp_path / "movie.mkv"
    await asyncio.to_thread(subprocess.run, [shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=320x180:rate=24000/1001", "-f", "lavfi", "-i", "sine=sample_rate=48000",
                            "-t", "40", "-c:v", "libx264", "-g", "48", "-c:a", "aac", "-ac", "2", str(src)],
                            check=True, capture_output=True)
    info = await transcode.probe(src, "video/x-matroska") | {"copy_video": False}
    session = await vod.start(src, info, 0, 0, tmp_path / "hls")

    async def spans(index: int) -> dict[int, tuple[int, int, int]]:
        return _track_spans(await vod.file(session, f"init{index:05d}.mp4"),
                            await vod.file(session, f"seg{index:05d}.m4s"))

    first = [await spans(i) for i in range(4)]
    for before, after in itertools.pairwise(first):
        for track, (scale, _start, end) in before.items():
            assert after[track][1] == end, f"track {track}: {(after[track][1] - end) / scale * 1000:+.1f} ms in a run"
    await vod._start_run(session, 3)
    restarted = await spans(3)
    for track, (scale, start, _end) in restarted.items():
        assert abs(start / scale - session.boundaries[3]) < 0.001, "a restarted run begins on its boundary"
        seam = (start - first[2][track][2]) / scale
        assert -0.05 <= seam <= 0, f"track {track}: seam {seam * 1000:+.1f} ms, no worse than encoded audio's"
    await vod.stop(session.id)


# ----- 3. gpu.failed: only the GPU's own failures count

@pytest.mark.parametrize("stderr", ["Error while decoding stream #0:0: Invalid data found when processing input",
                                    "Rematrix is needed between 42 channels and stereo but there is not enough "
                                    "information to do it", "Conversion failed!"])
def test_a_damaged_file_s_failure_is_never_counted_against_the_gpu(gpu_on: None, stderr: str) -> None:  # noqa: F811
    for _ in range(gpu.FAILURE_LIMIT + 2):
        assert gpu.failed(gpu.NVENC, stderr) is False, "this session still moves on to the next encoder"
    assert gpu._failures == 0 and gpu.status()["encode"]


@pytest.mark.parametrize("stderr", ["OpenEncodeSessionEx failed: unsupported device (2)", "CUDA_ERROR_NO_DEVICE",
                                    "[h264_nvenc @ 0x1] InitializeEncoder failed", "hwaccel initialisation returned "
                                    "error", "Failed setup for format cuda"])
def test_a_failure_that_names_the_gpu_still_counts(gpu_on: None, stderr: str) -> None:  # noqa: F811
    gpu.failed(gpu.NVENC, stderr)
    assert gpu._failures == 1


def test_three_damaged_starts_through_each_caller_leave_nvenc_on(gpu_on: None, tmp_path: Path,  # noqa: F811
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """gpu.Encoder and Conversion (event HLS, VOD) call gpu.failed, as progressive's _stream does: three damaged starts
    used to reach FAILURE_LIMIT."""
    damaged = [sys.executable, "-c", "import sys; sys.stderr.write('Invalid NAL unit size'); sys.exit(1)"]
    ok = [sys.executable, "-c", "import sys; sys.exit(0)"]

    async def run() -> None:
        for _ in range(gpu.FAILURE_LIMIT):
            proc = await gpu.Encoder([gpu.NVENC, gpu.CPU], lambda e: damaged if e == gpu.NVENC else ok,
                                     lambda: False).start()
            assert await proc.wait() == 0
            conv = await transcode.Conversion([gpu.NVENC, gpu.CPU], lambda e, _s: damaged if e == gpu.NVENC else ok,
                                              lambda: False).start()
            assert await conv.wait() == 0

    asyncio.run(run())
    assert gpu._failures == 0 and gpu.status()["encode"]
    assert asyncio.run(gpu.chain({"copy_video": False, "video": {"codec": "h264", "pix_fmt": "yuv420p"}})) != [gpu.CPU]
