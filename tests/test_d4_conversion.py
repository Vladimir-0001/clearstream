"""Day 4, conversion team: conversions over damaged stretches and the "other screen was stopped" note.

User team findings (docs/IOS-PLAYBACK.md "Day 4: damaged stretches"):

U4-1. A re-encode across a damaged stretch wrote segments whose audio track had no samples (copied audio lost its
      packets with the bytes), and a forced re-encode fed no audio for 12 s wrote one 12 s sample: hls.js stalled and
      re-requested the same segments hundreds of times. A re-encoding conversion now encodes its audio through
      aresample's async mode (silence over gaps), and the muxer waits up to a minute for the other track.
U4-2. The forced re-encode stopped on damaged audio (ffmpeg 5.1: random bytes decoded as 37-channel AAC, "Rematrix is
      needed between 37 channels and stereo"): 422. A run that stops before any output tries the next audio stage
      (``coerce``: no filter rebuild on a frame's new parameters, then ``silent``), on the same encoder, before any GPU
      fallback. The same for progressive streams, whose stderr is now read to the end (a damaged file's error lines
      used to fill the pipe and block ffmpeg).
U4-3. The note can't tell two screens of one name apart, and named a screen that had stopped asking for video.

Real-ffmpeg tests make small marker films (a white flash and a 1 kHz beep at every whole second) and read the
segments' fragment boxes, as hls.js places them (tfdt, edit lists ignored).
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from app import gpu, transcode
from app.routers import media
from tests import fmp4

pytestmark = pytest.mark.usefixtures("fresh_playback")

FFMPEG, FFPROBE = shutil.which("ffmpeg") or "ffmpeg", shutil.which("ffprobe") or "ffprobe"
HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg/ffprobe not installed")

MKV = "matroska,webm"
MP4 = "mov,mp4,m4a,3gp,3g2,mj2"


def _info(vcodec: str = "hevc", fmt: str = MKV, audio: tuple[str, int] | None = ("aac", 2), video: bool = True,
          mime: str = "video/x-matroska") -> dict[str, Any]:
    streams: list[dict[str, Any]] = []
    if video:
        streams.append({"codec_type": "video", "codec_name": vcodec, "pix_fmt": "yuv420p", "width": 640, "height": 360})
    if audio:
        streams.append({"codec_type": "audio", "codec_name": audio[0], "channels": audio[1], "profile": "LC"})
    return transcode.plan({"format": {"format_name": fmt, "duration": "60"}, "streams": streams}, mime)


def _before_input(args: list[str], option: str) -> bool:
    return option in args and args.index(option) < args.index("-i")


# ----- arguments


def test_a_copied_picture_converts_exactly_as_before(tmp_path: Path) -> None:
    """Remux (copied video), also in the full-timeline VOD profile: no damage options, audio copied as before. (Day 5:
    the VOD profile's re-encoded runs are tolerant now, tests/test_d5_playback.py.)"""
    info = _info("h264")
    assert info["copy_video"]
    for args in (transcode.hls_args(tmp_path / "a.mkv", info, 30, 0, tmp_path / "s"),
                 transcode.ffmpeg_args(tmp_path / "a.mkv", info, 30, 0),
                 transcode.hls_args(tmp_path / "a.mkv", info, 30, 0, tmp_path / "s", mobile=True)):
        assert not {"-err_detect", "-max_error_rate", "-max_interleave_delta", "-af", "-reinit_filter:a"} & set(args)
        assert args[args.index("-c:a") + 1] == "copy"


@pytest.mark.parametrize("forced", [False, True])
def test_a_re_encode_tolerates_damage_and_fills_audio_gaps(tmp_path: Path, forced: bool) -> None:
    info = _info("hevc") if not forced else _info("h264") | transcode.FORCED
    for args in (transcode.hls_args(tmp_path / "a.mkv", info, 30, 0, tmp_path / "s"),
                 transcode.ffmpeg_args(tmp_path / "a.mkv", info, 30, 0)):
        assert _before_input(args, "-err_detect") and args[args.index("-err_detect") + 1] == "ignore_err"
        assert _before_input(args, "-fflags") and "+discardcorrupt" in args[args.index("-fflags") + 1]
        assert args[args.index("-max_error_rate") + 1] == "1"
        assert args[args.index("-c:a") + 1] == "aac" and args[args.index("-ac") + 1] == "2"  # never copied
        assert args[args.index("-af") + 1] == "aresample=async=1:first_pts=0"
        assert args[args.index("-max_interleave_delta") + 1] == "60000000"
        assert "-reinit_filter:a" not in args and "anullsrc" not in " ".join(args)
    assert transcode.audio_stages(info) == ("decode", "coerce", "silent")


def test_the_audio_stages(tmp_path: Path) -> None:
    assert transcode.audio_stages(_info("h264")) == ("decode",)  # a copied picture has no fallbacks
    info = _info("h264") | transcode.FORCED
    coerce = transcode.hls_args(tmp_path / "a.mp4", info, 30, 0, tmp_path / "s", audio_stage="coerce")
    assert _before_input(coerce, "-reinit_filter:a") and coerce[coerce.index("-reinit_filter:a") + 1] == "0"
    assert coerce[coerce.index("-af") + 1] == "aresample=async=1:first_pts=0"
    silent = transcode.ffmpeg_args(tmp_path / "a.mp4", info, 30, 0, audio_stage="silent")
    first, second = [i for i, a in enumerate(silent) if a == "-i"]
    assert silent[second - 2:second + 2] == ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
    assert silent[silent.index("-ss") + 1] == "30.000" and silent.index("-ss") < first  # seeks the film only
    maps = [silent[i + 1] for i, a in enumerate(silent) if a == "-map"]
    assert maps == ["0:v:0", "1:a"] and "-shortest" in silent and "-af" not in silent
    # An audio-only file has no picture to end a silent track: it stops after ``coerce``.
    assert transcode.audio_stages(_info(video=False) | transcode.FORCED) == ("decode", "coerce")


# ----- the fallback order (Conversion, progressive streams)


def _script(directory: Path, *, fail: str = "", spam: int = 0, write: bool = True) -> list[str]:
    """A stand-in for ffmpeg: optionally ``spam`` bytes on stderr, then fail with ``fail`` on stderr or write a
    segment and exit 0."""
    code = f"import sys; sys.stderr.write('x' * {spam}); sys.stderr.flush()\n"
    if fail:
        code += f"sys.stderr.write({fail!r}); sys.exit(1)\n"
    elif write:
        code += f"open({str(directory / 'seg00000.m4s')!r}, 'wb').write(b'm')\n"
    return [sys.executable, "-c", code]


@pytest.fixture
def gpu_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(gpu, "claim", lambda encoder, held=None: True)  # held: day 9's gpu.Hold
    monkeypatch.setattr(gpu, "release", lambda encoder, held=None: None)
    monkeypatch.setattr(gpu, "succeeded", lambda encoder: calls.append(("succeeded", encoder)))

    def failed(encoder: str, stderr: str) -> bool:
        calls.append(("failed", encoder))
        return True

    monkeypatch.setattr(gpu, "failed", failed)
    return calls


async def _run(tmp_path: Path, encoders: list[str], fails: dict[tuple[str, str], str]) -> tuple[transcode.Conversion,
                                                                                               list[tuple[str, str]]]:
    ran: list[tuple[str, str]] = []

    def build(encoder: str, stage: str) -> list[str]:
        ran.append((encoder, stage))
        return _script(tmp_path, fail=fails.get((encoder, stage), ""))

    proc = await transcode.Conversion(encoders, build, lambda: any(tmp_path.glob("seg*.m4s")), label="film.mp4",
                                      stages=transcode.AUDIO_STAGES).start()
    await asyncio.wait_for(proc.wait(), 30)
    return proc, ran


@pytest.mark.anyio
async def test_damaged_audio_tries_the_next_stage_on_the_same_encoder(anyio_backend, tmp_path: Path,
                                                                    gpu_calls: list[tuple[str, str]]) -> None:
    rematrix = "Rematrix is needed between 37 channels and stereo but there is not enough information to do it\n"
    proc, ran = await _run(tmp_path, [gpu.NVENC, gpu.CPU], {(gpu.NVENC, "decode"): rematrix})
    assert proc.returncode == 0 and proc.stage == "coerce" and proc.encoder == gpu.NVENC
    assert ran == [(gpu.NVENC, "decode"), (gpu.NVENC, "coerce")]
    assert ("failed", gpu.NVENC) not in gpu_calls, "an audio failure is not counted against the GPU"


@pytest.mark.anyio
async def test_a_gpu_failure_still_moves_to_the_cpu_from_the_first_stage(anyio_backend, tmp_path: Path,
                                                                        gpu_calls: list[tuple[str, str]]) -> None:
    proc, ran = await _run(tmp_path, [gpu.NVENC, gpu.CPU], {(gpu.NVENC, "decode"): "OpenEncodeSessionEx failed\n"})
    assert proc.returncode == 0 and ran == [(gpu.NVENC, "decode"), (gpu.CPU, "decode")]
    assert ("failed", gpu.NVENC) in gpu_calls


@pytest.mark.anyio
async def test_audio_that_never_decodes_ends_on_a_silent_track(anyio_backend, tmp_path: Path,
                                                              gpu_calls: list[tuple[str, str]]) -> None:
    bad = "Error while processing the decoded data for stream #0:1\n"
    # Day-4 review: the next soundtrack ("other") is tried before silence.
    proc, ran = await _run(tmp_path, [gpu.CPU], {(gpu.CPU, s): bad for s in ("decode", "coerce", "other")})
    assert proc.returncode == 0 and ran == [(gpu.CPU, s) for s in ("decode", "coerce", "other", "silent")]


@pytest.mark.anyio
async def test_a_file_that_fails_every_stage_still_fails(anyio_backend, tmp_path: Path,
                                                        gpu_calls: list[tuple[str, str]]) -> None:
    bad = "Invalid data found when processing input\n"
    proc, ran = await _run(tmp_path, [gpu.CPU], {(gpu.CPU, s): bad for s in transcode.AUDIO_STAGES})
    assert proc.returncode == 1 and len(ran) == len(transcode.AUDIO_STAGES), "the session ends, its playlist 422s"


@pytest.mark.anyio
async def test_a_stopped_conversion_starts_no_fallback(anyio_backend, tmp_path: Path,
                                                      gpu_calls: list[tuple[str, str]]) -> None:
    ran: list[str] = []

    def build(encoder: str, stage: str) -> list[str]:
        ran.append(stage)
        return [sys.executable, "-c", "import time; time.sleep(30)"]

    proc = await transcode.Conversion([gpu.CPU], build, lambda: False, stages=transcode.AUDIO_STAGES).start()
    proc.kill()
    await asyncio.wait_for(proc.wait(), 10)
    assert ran == ["decode"] and proc.returncode is not None


@pytest.mark.anyio
async def test_progressive_stream_falls_back_and_survives_error_spam(anyio_backend, tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch,
                                                                    gpu_calls: list[tuple[str, str]]) -> None:
    """A damaged film's error lines (here 300 KB) no longer block ffmpeg, and damaged audio tries the next stage."""
    stages: list[str] = []

    def fake_args(path: Any, info: Any, start: float, audio_index: int, *, encoder: str = gpu.CPU,
                  audio_stage: str = "decode") -> list[str]:
        stages.append(audio_stage)
        if audio_stage == "decode":
            return _script(tmp_path, spam=300_000, fail="Error reinitializing filters!\n")
        code = "import sys; sys.stderr.write('e' * 300000); sys.stderr.flush(); sys.stdout.buffer.write(b'film')"
        return [sys.executable, "-c", code]

    monkeypatch.setattr(transcode, "ffmpeg_args", fake_args)
    monkeypatch.setattr(gpu, "chain", _chain_cpu)

    async def read() -> bytes:
        return b"".join([chunk async for chunk in transcode.stream(tmp_path / "film.mp4", _info(), 5, 0)])

    assert await asyncio.wait_for(read(), 20) == b"film"
    assert stages == ["decode", "coerce"]


async def _chain_cpu(info: Any) -> list[str]:
    return [gpu.CPU]


# ----- real ffmpeg: marker films, damaged


def _ffmpeg(*args: str) -> None:
    subprocess.run([FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *args],  # noqa: S603
                   check=True, capture_output=True, timeout=120)


def _marker_film(path: Path, vcodec: list[str], seconds: int = 24) -> Path:
    """A white flash and a 1 kHz beep at every whole second, on black and silence."""
    _ffmpeg("-f", "lavfi", "-i", f"color=c=black:s=160x90:r=24:d={seconds},"
            "drawbox=enable='lt(mod(t\\,1)\\,0.04)':color=white:t=fill,noise=alls=40:allf=t",
            "-f", "lavfi", "-i", f"aevalsrc='if(lt(mod(t\\,1)\\,0.05)\\,0.8*sin(2*PI*1000*t)\\,0)':s=48000:d={seconds}",
            *vcodec, "-g", "48", "-c:a", "aac", "-ac", "1", "-b:a", "64k", str(path))
    return path


def _damage(path: Path, at: float = 0.4, share: float = 0.12, seed: int = 20261121) -> None:
    data = bytearray(path.read_bytes())
    start, size = int(len(data) * at), int(len(data) * share)
    data[start:start + size] = random.Random(seed).randbytes(size)  # noqa: S311 - test data
    path.write_bytes(bytes(data))


def _probe(path: Path) -> dict[str, Any]:
    argv = [FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    out = subprocess.run(argv, capture_output=True, check=True, timeout=30).stdout  # noqa: S603
    return transcode.plan(json.loads(out), "video/mp4" if path.suffix == ".mp4" else "video/x-matroska")


def _convert(src: Path, info: dict[str, Any], start: float, out: Path, stage: str = "decode") -> Path:
    out.mkdir()
    # The default stage is passed as on day 3 (no keyword), so these tests also run on the code before (on-head.sh).
    args = transcode.hls_args(src, info, start, 0, out, **({"audio_stage": stage} if stage != "decode" else {}))
    subprocess.run(args, capture_output=True, timeout=120, check=False)  # noqa: S603
    return out


def _segments(directory: Path) -> list[dict[str, tuple[float, float, int, float]]]:
    """Per segment and track ("vide", "soun"): (tfdt start s, summed duration s, samples, longest sample s)."""
    return [{kind: (span.start, span.duration, span.samples, span.longest) for kind, span in seg.items()}
            for seg in fmp4.read_dir(directory)]  # the shared reader (tests/fmp4.py, day 5)


def _check_tracks(directory: Path) -> list[str]:
    """What hls.js would trip on: a segment without samples of either track, audio that doesn't start with the
    picture, a hole or overlap in the audio, one sample covering a gap."""
    problems, end = [], None
    segments = _segments(directory)
    if not segments:
        return ["no segments"]
    for i, seg in enumerate(segments):
        video, audio = seg.get("vide"), seg.get("soun")
        if not video or not video[2] or not audio or not audio[2]:
            problems.append(f"seg{i}: video {video} audio {audio}")
            continue
        if end is None and abs(video[0] - audio[0]) > 0.1:
            problems.append(f"seg{i}: video starts at {video[0]:.3f}, audio at {audio[0]:.3f}")
        if end is not None and abs(audio[0] - end) > 0.05:
            problems.append(f"seg{i}: audio resumes at {audio[0]:.3f} after ending at {end:.3f}")
        if audio[3] > 0.1:
            problems.append(f"seg{i}: an audio sample of {audio[3]:.2f} s")
        end = audio[0] + audio[1]
    return problems


def _av_offsets(directory: Path) -> list[float]:
    """Beep minus flash, for each flash, on the segments' own timeline (edit lists ignored, as hls.js places them)."""
    joined = directory / "joined.mp4"
    joined.write_bytes((directory / "init.mp4").read_bytes()
                       + b"".join(s.read_bytes() for s in sorted(directory.glob("seg*.m4s"))))

    def events(filters: list[str], pattern: str) -> list[float]:
        argv = [FFMPEG, "-hide_banner", "-nostats", "-ignore_editlist", "1", "-i", str(joined), *filters, "-f", "null",
                "-"]
        err = subprocess.run(argv, capture_output=True, text=True, timeout=60).stderr  # noqa: S603
        return [float(x) for x in re.findall(pattern, err)]

    flashes = events(["-map", "0:v", "-vf", "blackdetect=d=0.02:pix_th=0.5"], r"black_end:([0-9.]+)")
    beeps = events(["-map", "0:a", "-af", "silencedetect=n=-30dB:d=0.3"], r"silence_end: ([0-9.]+)")
    return [round(min(beeps, key=lambda b: abs(b - f)) - f, 3) for f in flashes if beeps]


@pytest.fixture(scope="module")
def films(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    if not HAVE_FFMPEG:
        pytest.skip("ffmpeg/ffprobe not installed")
    folder = tmp_path_factory.mktemp("d4films")
    made = {
        # MPEG-4 Part 2 in MKV: re-encoded for every browser, its AAC copied before today.
        "mkv": _marker_film(folder / "film.mkv", ["-c:v", "mpeg4", "-q:v", "4"]),
        # H.264 in MP4: copied as it is; the player's forced re-encode is what crosses damage.
        "mp4": _marker_film(folder / "film.mp4", ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]),
    }
    for name in list(made):
        damaged = folder / f"damaged-{made[name].name}"
        shutil.copy(made[name], damaged)
        _damage(damaged)
        made[f"damaged-{name}"] = damaged
    return made


@needs_ffmpeg
def test_u4_1_a_re_encode_across_damage_keeps_both_tracks_in_every_segment(films: dict[str, Path],
                                                                         tmp_path: Path) -> None:
    src = films["damaged-mkv"]
    info = _probe(src)
    assert not info["copy_video"] and "copy_audio" not in info  # a plain conversion, not forced
    out = _convert(src, info, 2, tmp_path / "out")
    assert _check_tracks(out) == []
    assert len(_segments(out)) >= 10
    offsets = _av_offsets(out)
    assert len(offsets) >= 10 and max(map(abs, offsets)) <= 0.1, offsets


@needs_ffmpeg
def test_u4_1_the_forced_re_encode_across_damage_keeps_the_audio_in_place(films: dict[str, Path],
                                                                         tmp_path: Path) -> None:
    src = films["damaged-mp4"]
    out = _convert(src, _probe(src) | transcode.FORCED, 2, tmp_path / "out")
    assert _check_tracks(out) == []
    offsets = _av_offsets(out)
    assert len(offsets) >= 10 and max(map(abs, offsets)) <= 0.1, offsets


@needs_ffmpeg
@pytest.mark.parametrize("name", ["mkv", "mp4"])
def test_a_healthy_film_keeps_its_segment_timings(films: dict[str, Path], tmp_path: Path, name: str) -> None:
    """Guard: a healthy film's segments are cut as before (every 2 s, 48 frames each), the audio starts with the
    picture and stays in sync."""
    src = films[name]
    info = _probe(src) | (transcode.FORCED if name == "mp4" else {})
    out = _convert(src, info, 3, tmp_path / "out")
    segments = _segments(out)
    assert [round(s["vide"][0], 3) for s in segments] == [2.0 * i for i in range(len(segments))]
    assert all(s["vide"][2] == 48 for s in segments[:-1])
    assert _check_tracks(out) == []
    assert max(map(abs, _av_offsets(out))) <= 0.1


@needs_ffmpeg
def test_u4_2_the_silent_stage_plays_the_picture_without_reading_the_audio(films: dict[str, Path],
                                                                          tmp_path: Path) -> None:
    src = films["damaged-mp4"]
    out = _convert(src, _probe(src) | transcode.FORCED, 2, tmp_path / "out", stage="silent")
    segments = _segments(out)
    assert len(segments) >= 10 and all(s.get("soun") and s["soun"][2] for s in segments)
    assert abs(sum(s["soun"][1] for s in segments) - sum(s["vide"][1] for s in segments)) < 0.5


# ----- U4-3: the note


class _State:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.db = self
        self.conn = conn

    @contextmanager
    def connect(self):
        yield self.conn


def _signins(*rows: tuple[str, str, str, float]) -> _State:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, username TEXT, kind TEXT, client TEXT, "
                 "created_at REAL, expires_at REAL)")
    now = time.time()
    for digest, kind, client, age in rows:
        conn.execute("INSERT INTO sessions VALUES (?, 'sbx-member', ?, ?, ?, ?)",
                     (digest, kind, client, now - age, now + 86400))
    return _State(conn)


def _stopped(signin: str, started: float, idle: float) -> None:
    now = time.monotonic()
    # setdefault: the guard below also runs on the code before day 4 (on-head.sh), which has no such record.
    # Day-4 review: the record also says when it was stopped (now), and expires.
    vars(transcode).setdefault("_stopped_screens", OrderedDict())[signin] = (now - started, now - idle, now)


@pytest.mark.anyio
async def test_u4_3_two_screens_of_one_name_are_told_apart(anyio_backend) -> None:
    state = _signins(("phone", "browser", "Chrome on Android", 3 * 86400), ("tablet", "browser", "Chrome on Android", 60))
    _stopped("phone", started=12 * 60 + 5, idle=3)
    note = (await media._replaced_note(state, [("hls", "phone")]))["replaced"]
    assert note == ("Started here. Playback on your other screen (Chrome on Android, started 12 minutes ago) was "
                    "stopped: one account can play on 2 screens at once.")
    # Native VOD records no film start: the sign-in's age tells them apart.
    transcode._stopped_screens.clear()
    note = (await media._replaced_note(state, [("vod", "phone")]))["replaced"]
    assert "(Chrome on Android, signed in 3 days ago)" in note and len(note) <= transcode.TEXT_MAX


@pytest.mark.anyio
async def test_u4_3_an_idle_screen_is_not_named(anyio_backend) -> None:
    state = _signins(("phone", "browser", "Chrome on Android", 600), ("tv", "device", "Living room", 60))
    _stopped("phone", started=900, idle=3 * 60 + 20)
    note = (await media._replaced_note(state, [("hls", "phone")]))["replaced"]
    assert note == ("Started here. A film idle for 3 minutes on another of your screens was stopped: one account can "
                    "play on 2 screens at once.")
    _stopped("phone", started=900, idle=75)
    note = (await media._replaced_note(state, [("hls", "phone")]))["replaced"]
    assert "idle for over a minute" in note and "Chrome" not in note


@pytest.mark.anyio
async def test_u4_3_a_screen_of_its_own_name_is_named_as_before(anyio_backend) -> None:
    """Guard: one screen of that name, playing: day 3's note, word for word."""
    state = _signins(("tv", "device", "Living room", 600), ("phone", "browser", "Chrome on Android", 60))
    _stopped("tv", started=900, idle=2)
    note = (await media._replaced_note(state, [("hls", "tv")]))["replaced"]
    assert note == ("Started here. Playback on your other screen (Living room) was stopped: one account can play on "
                    "2 screens at once.")
    long = "Very Long Television Name " * 10
    state = _signins(("a", "device", long, 600), ("b", "device", long, 60))
    _stopped("a", started=86400 * 3, idle=1)
    assert len((await media._replaced_note(state, [("hls", "a")]))["replaced"]) <= transcode.TEXT_MAX


def test_u4_3_a_stopped_session_records_when_it_started_and_last_played(tmp_path: Path) -> None:
    session = transcode.HlsSession("s1", 1, tmp_path, None, account="sbx-member", signin="phone")  # type: ignore[arg-type]
    session.created -= 600
    session.last_fragment -= 90
    transcode._hls["s1"] = session
    transcode.stopped("s1", "account")
    began, idle = transcode.stopped_screen("phone") or (0, 0)
    assert 599 <= began <= 605 and 89 <= idle <= 95
    assert transcode.stopped_screen("nobody") is None
