"""Day 5, conversion team: a soundtrack the decoder can't read (user team U5-2, docs/IOS-PLAYBACK.md "Day 5:
unreadable sound").

"Sandbox Bad Sound Film" (its AAC packets corrupted with ffmpeg's ``noise`` bitstream filter) played silent and said
nothing: the tolerant ``decode`` stage didn't stop (6144 real samples in 60 s, the rest silence from ``aresample``), so
``other``/``silent`` never ran and the player was never told. Now a tolerant event conversion counts its decoder's
rejected audio packets, and before its first playlist (or earlier, when nothing has come out yet) a mostly rejected
track that is rejected at another spot of the film too starts again on the file's next soundtrack, or silence, and the
playlist says so. A healthy film runs nothing more; a damaged stretch (read fine elsewhere) keeps its sound.

Real-ffmpeg tests make small films (a 440 Hz tone) and corrupt the audio as the user team did. Host ffmpeg is 4.4;
production's 5.1 logs the same "Error while decoding stream #0:N" line for each rejected packet (checked in the image).
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from app import gpu, transcode
from tests.helpers import until

pytestmark = pytest.mark.usefixtures("fresh_playback")
# Day 7 hygiene (docs/SANDBOX.md "Day 7"): how long a wait in this file may take on a stalled host disk (the SSD
# stalls up to 29 s). Only the waits are longer; what each test checks is the same.
PATIENT = 60.0

FFMPEG, FFPROBE = shutil.which("ffmpeg") or "ffmpeg", shutil.which("ffprobe") or "ffprobe"
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                  reason="ffmpeg/ffprobe not installed")
# Day 7 hygiene: 120 s, not 40. The 40 s films converted in about 5 s, so a sound probe slowed by a stalled disk
# answered after the conversion had ended, and nothing was left to switch (U5-2 tests failed under a 6 s stall).
SECONDS = 120
START = 14.68  # where the user team's forced re-encode started


def _ffmpeg(*args: str) -> None:
    subprocess.run([FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *args],  # noqa: S603
                   check=True, capture_output=True, timeout=120)


def _probe(path: Path) -> dict[str, Any]:
    argv = [FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    raw = json.loads(subprocess.run(argv, capture_output=True, check=True, timeout=30).stdout)  # noqa: S603
    info = transcode.plan(raw, "video/x-matroska")
    assert not info["copy_video"]  # MPEG-4 Part 2: re-encoded, so the conversion is tolerant
    return info


@pytest.fixture(scope="module")
def films(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    d = tmp_path_factory.mktemp("d5audio")
    healthy = d / "healthy.mkv"
    _ffmpeg("-f", "lavfi", "-i", f"testsrc2=s=160x90:r=24:d={SECONDS}", "-f", "lavfi",
            "-i", f"sine=f=440:r=48000:d={SECONDS}", "-c:v", "mpeg4", "-q:v", "8", "-c:a", "aac", "-b:a", "96k",
            "-ac", "2", str(healthy))
    films = {"healthy": healthy}
    # As the user team made theirs: the AAC packets through the noise bitstream filter (the picture untouched).
    _ffmpeg("-i", str(healthy), "-c", "copy", "-bsf:a", "noise=amount=16", str(films.setdefault("bad", d / "bad.mkv")))
    _ffmpeg("-i", str(healthy), "-map", "0:v", "-map", "0:a", "-map", "0:a", "-c", "copy", "-bsf:a:0",
            "noise=amount=16", str(films.setdefault("two", d / "two.mkv")))  # a bad first soundtrack, a good second
    _ffmpeg("-i", str(healthy), "-map", "0:v", "-map", "0:a", "-map", "0:a", "-c", "copy", "-bsf:a",
            "noise=amount=16", str(films.setdefault("two_bad", d / "two_bad.mkv")))
    # A damaged stretch of sound only, 12 s from 0:12 (where the player's repair starts a forced re-encode): the
    # same film with its audio cut in three and the middle piece corrupted.
    pieces = []
    for n, (at, length, bsf) in enumerate(((0, 12, []), (12, 12, ["-bsf:a", "noise=amount=16"]),
                                           (24, SECONDS - 24, []))):
        piece = d / f"piece{n}.mka"
        _ffmpeg("-ss", str(at), "-t", str(length), "-i", str(healthy), "-map", "0:a", "-c", "copy", *bsf, str(piece))
        pieces.append(piece)
    listing = d / "pieces.txt"
    listing.write_text("".join(f"file '{p}'\n" for p in pieces))
    _ffmpeg("-i", str(healthy), "-f", "concat", "-safe", "0", "-i", str(listing), "-map", "0:v", "-map", "1:a",
            "-c", "copy", str(films.setdefault("stretch", d / "stretch.mkv")))
    return films


@pytest.fixture(autouse=True)
def patient_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """A sound probe slower than SOUND_PROBE_TIMEOUT (5 s) "decides nothing" (False), which a loaded host turned into
    a wrong answer here; these tests check the answer, not that timeout."""
    monkeypatch.setattr(transcode, "SOUND_PROBE_TIMEOUT", PATIENT)


@pytest.fixture
def cpu_only(monkeypatch: pytest.MonkeyPatch) -> None:
    async def chain(info: Any) -> list[str]:
        return [gpu.CPU]

    monkeypatch.setattr(gpu, "chain", chain)


@pytest.fixture
def probes(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """What each ``SoundCheck.elsewhere`` probe answered (none ran: empty)."""
    answers: list[bool] = []
    check = getattr(transcode, "SoundCheck", None)
    if check is not None:  # absent on the code before (on-head.sh): those tests then fail on their assertions
        real = check.elsewhere

        async def spy(self: Any, stage: str) -> bool:
            answers.append(await real(self, stage))
            return answers[-1]

        monkeypatch.setattr(check, "elsewhere", spy)
    return answers


async def _start(film: Path, root: Path, audio: int = 0) -> tuple[transcode.HlsSession, str | None]:
    """Start an event conversion as /hls does and ask for its playlist as the player does (again after a 503)."""
    session = await transcode.start_hls(film, _probe(film), START, audio, root, 1)
    for _ in range(10):
        try:
            await transcode.hls_file(session.id, "index.m3u8")
            break
        except transcode.TranscodePending:
            continue
    else:
        raise AssertionError("no playlist")
    return session, transcode.audio_note(session.process)  # what the playlist's X-Clearstream-Audio says


def _loudness(directory: Path) -> float:
    """Mean volume (dB) of the first segment's audio, as it plays."""
    joined = directory / "joined.mp4"
    joined.write_bytes((directory / "init.mp4").read_bytes() + (directory / "seg00000.m4s").read_bytes())
    out = subprocess.run([FFMPEG, "-hide_banner", "-nostdin", "-i", str(joined), "-map", "0:a",  # noqa: S603
                          "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True, timeout=60).stderr
    found = re.search(r"mean_volume: (-?[0-9.]+|-inf) dB", out)
    assert found, out[-500:]
    return float(found.group(1))


# ----- real ffmpeg


@needs_ffmpeg
@pytest.mark.anyio
async def test_a_healthy_film_runs_nothing_more(anyio_backend, films: dict[str, Path], tmp_path: Path,
                                               cpu_only: None, probes: list[bool]) -> None:
    session, note = await _start(films["healthy"], tmp_path)
    try:
        assert session.process.stage == "decode" and note is None
        assert not getattr(session.process, "decode_errors", {}) and probes == []  # no error, no probe
        assert _loudness(session.directory) > -30  # the tone
    finally:
        await transcode.stop_hls(session.id)


@needs_ffmpeg
@pytest.mark.anyio
async def test_u5_2_an_unreadable_soundtrack_plays_silence_and_says_so(anyio_backend, films: dict[str, Path],
                                                                      tmp_path: Path, cpu_only: None,
                                                                      probes: list[bool]) -> None:
    session, note = await _start(films["bad"], tmp_path)
    try:
        # Before: stage "decode", no note, and the player's own check passed on the few frames that decoded.
        assert note == "silent" and session.process.stage == "silent"
        assert probes == [True]  # rejected at another spot too
        assert transcode.hls_stats(session.id)["audio"] == "silent"
        assert _loudness(session.directory) < -80  # a silent track, no bursts of decoded noise
    finally:
        await transcode.stop_hls(session.id)


@needs_ffmpeg
@pytest.mark.anyio
async def test_u5_2_an_unreadable_soundtrack_plays_the_files_next_one(anyio_backend, films: dict[str, Path],
                                                                     tmp_path: Path, cpu_only: None,
                                                                     probes: list[bool]) -> None:
    session, note = await _start(films["two"], tmp_path)
    try:
        assert note == "other" and session.process.stage == "other"
        assert _loudness(session.directory) > -30  # the second soundtrack's tone, heard
    finally:
        await transcode.stop_hls(session.id)


@needs_ffmpeg
@pytest.mark.anyio
async def test_u5_2_two_unreadable_soundtracks_end_on_silence(anyio_backend, films: dict[str, Path], tmp_path: Path,
                                                             cpu_only: None, probes: list[bool]) -> None:
    session, note = await _start(films["two_bad"], tmp_path)
    try:
        assert note == "silent" and session.process.stage == "silent" and probes == [True, True]
    finally:
        await transcode.stop_hls(session.id)


@needs_ffmpeg
@pytest.mark.anyio
async def test_a_damaged_stretch_keeps_its_sound(anyio_backend, films: dict[str, Path], tmp_path: Path,
                                                cpu_only: None, probes: list[bool]) -> None:
    """Started inside 12 s of corrupted sound: rejected at first, read fine halfway round the film, so the film's own
    soundtrack stays (its sound comes back past the stretch) and nothing is said."""
    session, note = await _start(films["stretch"], tmp_path)
    try:
        assert note is None and session.process.stage == "decode"
        assert probes == [False]  # the check ran (the start was mostly rejected) and the other spot read fine
    finally:
        await transcode.stop_hls(session.id)


@needs_ffmpeg
def test_the_probe_reads_another_spot_of_that_track(films: dict[str, Path], tmp_path: Path) -> None:
    for name, stage, unreadable in (("bad", "decode", True), ("healthy", "decode", False), ("two", "decode", True),
                                    ("two", "other", False), ("stretch", "decode", False)):
        film = films[name]
        sound = transcode.SoundCheck(str(film), _probe(film), 0, START, tmp_path)
        assert asyncio.run(sound.elsewhere(stage)) is unreadable, (name, stage)
    # A downloading file (its gate may wait on pieces not downloaded) or one with no length decides nothing.
    info = _probe(films["bad"])
    assert asyncio.run(transcode.SoundCheck(str(films["bad"]), info, 0, START, tmp_path, partial=True)
                       .elsewhere("decode")) is False
    assert asyncio.run(transcode.SoundCheck(str(films["bad"]), info | {"duration": None}, 0, START, tmp_path)
                       .elsewhere("decode")) is False


# ----- the count and the rule


def test_rejected_packets_are_counted_by_stream_with_repeats() -> None:
    stderr = (b"[aac @ 0x1] invalid band type\nError while decoding stream #0:1: Invalid data found\n"
              b"Error while decoding stream #0:1: Invalid data found\n    Last message repeated 7 times\n"
              b"[h264 @ 0x2] error while decoding MB 3 4\nError while decoding stream #0:0: Invalid data found\n"
              b"[aac @ 0x1] Reserved bit set.\n    Last message repeated 2 times\n")
    assert transcode._count_errors(stderr) == {1: 9, 0: 1}


def test_mostly_rejected_means_most_of_the_packets_those_seconds_hold() -> None:
    assert transcode.sound_unreadable(int(47 * 4 * 0.95), 4.0, "aac")  # 48 kHz AAC: 47 packets a second
    assert not transcode.sound_unreadable(int(47 * 4 * 0.5), 4.0, "aac")  # half: choppy, but its own sound
    assert not transcode.sound_unreadable(1000, 1.0, "aac")  # under one segment: too little to tell
    assert transcode.sound_unreadable(int(31.25 * 4), 4.0, "ac3") and not transcode.sound_unreadable(60, 4.0, "ac3")
    assert not transcode.sound_unreadable(int(10.8 * 4), 4.0, "flac")  # an unnamed codec at 20 a second: never


def test_each_audio_track_knows_its_stream_number(tmp_path: Path) -> None:
    raw = {"format": {"format_name": "matroska,webm", "duration": "60"}, "streams": [
        {"index": 0, "codec_type": "video", "codec_name": "hevc", "pix_fmt": "yuv420p"},
        {"index": 1, "codec_type": "subtitle", "codec_name": "subrip"},
        {"index": 2, "codec_type": "audio", "codec_name": "aac", "channels": 2},
        {"index": 3, "codec_type": "audio", "codec_name": "ac3", "channels": 6}]}
    info = transcode.plan(raw, "video/x-matroska")
    assert [a["stream"] for a in info["audio"]] == [2, 3]
    sound = transcode.SoundCheck("f.mkv", info, 0, 0.0, tmp_path)
    assert (sound.stream("decode"), sound.codec("decode")) == (2, "aac")
    assert (sound.stream("other"), sound.codec("other")) == (3, "ac3")
    for a in info["audio"]:  # a plan stored before day 5: the video first, then the audio in order
        del a["stream"]
    assert (sound.stream("decode"), sound.stream("other")) == (1, 2)


# ----- the conversion (a stand-in for ffmpeg)


def _script(directory: Path, *, errors: int = 0, write: bool = True, hold: float = 0.0) -> list[str]:
    """A stand-in for ffmpeg: ``errors`` rejected packets of stream #0:1 on stderr, then (``write``) a playlist and
    a segment, then ``hold`` seconds before exiting 0."""
    code = ("import sys, time\n"
            f"sys.stderr.write('Error while decoding stream #0:1: Invalid data found when processing input\\n' * "
            f"{errors}); sys.stderr.flush()\n")
    if write:
        code += (f"open({str(directory / 'seg00000.m4s')!r}, 'wb').write(b'm')\n"
                 f"open({str(directory / 'index.m3u8')!r}, 'w').write('#EXTM3U\\n#EXTINF:2.0,\\nseg00000.m4s\\n')\n")
    code += f"time.sleep({hold})\n"
    return [sys.executable, "-c", code]


@pytest.fixture
def no_gpu_accounting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gpu, "claim", lambda encoder, held=None: True)  # held: day 9's gpu.Hold
    monkeypatch.setattr(gpu, "release", lambda encoder, held=None: None)
    monkeypatch.setattr(gpu, "succeeded", lambda encoder: None)


def _conversion(tmp_path: Path, scripts: dict[str, list[str]], ran: list[str], stages: tuple[str, ...]
                ) -> transcode.Conversion:
    info = {"audio": [{"codec": "aac", "stream": 1}], "video": {"codec": "hevc"}, "duration": 60.0}

    def build(encoder: str, stage: str) -> list[str]:
        ran.append(stage)
        return scripts[stage]

    sound = transcode.SoundCheck("film.mkv", info, 0, 10.0, tmp_path)
    return transcode.Conversion([gpu.CPU], build, lambda: any(tmp_path.glob("seg*.m4s")), label="film.mkv",
                                stages=stages, sound=sound)


@pytest.mark.anyio
async def test_a_track_that_never_decodes_is_checked_before_any_output(anyio_backend, tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch,
                                                                     no_gpu_accounting: None) -> None:
    """Measured on a five-minute film (host ffmpeg 4.4): a track that never decodes held the first segment back
    13-20 s (its output stream starts with its first decoded frame); checked when the rejected packets reach
    ``SOUND_EARLY_SECONDS`` of sound, it started silent at once (1.7-3.7 s to the first playlist)."""
    async def elsewhere(self: Any, stage: str) -> bool:
        return True

    monkeypatch.setattr(transcode.SoundCheck, "elsewhere", elsewhere)
    ran: list[str] = []
    proc = await _conversion(tmp_path, {"decode": _script(tmp_path, errors=400, write=False, hold=30),
                                        "silent": _script(tmp_path)}, ran, ("decode", "coerce", "silent")).start()
    await asyncio.wait_for(proc.wait(), PATIENT)  # a decode that is never checked holds 30 s, then fails on ``ran``
    assert ran == ["decode", "silent"] and proc.returncode == 0 and transcode.audio_note(proc) == "silent"


@pytest.mark.anyio
async def test_a_switch_removes_the_first_runs_output(anyio_backend, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                     no_gpu_accounting: None) -> None:
    async def elsewhere(self: Any, stage: str) -> bool:
        return True

    monkeypatch.setattr(transcode.SoundCheck, "elsewhere", elsewhere)
    ran: list[str] = []
    proc = await _conversion(tmp_path, {"decode": _script(tmp_path, errors=150, hold=30),
                                        "silent": [sys.executable, "-c", "import time; time.sleep(30)"]}, ran,
                             ("decode", "silent")).start()
    # Day 7 hygiene: a 60 s deadline, not 100 polls (5 s), which a stalled disk outlasts before the stand-in starts.
    await until(lambda: any(tmp_path.glob("seg*.m4s")) and proc.decode_errors.get(1) == 150, PATIENT, 0.05)
    assert await proc.check(2.0)  # 150 rejected of 2 s of AAC (~94 packets)
    assert ran == ["decode", "silent"] and not list(tmp_path.iterdir())  # the playlist waits for the new run
    assert not await proc.check(2.0)  # the silent stage reads no sound: nothing to check
    proc.kill()
    await asyncio.wait_for(proc.wait(), PATIENT)
    assert not await proc.switch("silent")  # stopped: no switch, and nothing waits for one


@pytest.mark.anyio
async def test_a_readable_start_is_checked_once_and_left_alone(anyio_backend, tmp_path: Path,
                                                              no_gpu_accounting: None) -> None:
    ran: list[str] = []
    proc = await _conversion(tmp_path, {"decode": _script(tmp_path, errors=20, hold=30)}, ran,
                             ("decode", "silent")).start()
    await until(lambda: any(tmp_path.glob("seg*.m4s")) and proc.decode_errors.get(1) == 20, PATIENT, 0.05)
    assert not await proc.check(2.0) and proc.sound_checked and ran == ["decode"]  # 20 of ~94: no probe either
    proc.kill()
    await asyncio.wait_for(proc.wait(), PATIENT)
