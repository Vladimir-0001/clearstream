"""Round 5 (docs/IOS-PLAYBACK.md, "Instant subtitles", "Round 5"): one window read pulls every embedded text track of
its stretch out at once, so switching language near the playhead needs no second read of the film.

The real-ffmpeg tests use a 10 min MKV with two SRT tracks. The per-track failure tests use a stand-in ffmpeg (a small
Python script) that writes a cue to each output pipe it is given, except the ones a test breaks.
"""

import asyncio
import shutil
import subprocess
import sys
import time

import pytest

from app import subtitles, transcode
from tests.helpers import run_settled as _run  # day 22: the loop ends after ffmpeg's transports (helpers.py 6)

needs_ffmpeg = pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")


def _stamp(seconds: float) -> str:
    hours, rest = divmod(seconds, 3600)
    return f"{int(hours):02d}:{int(rest // 60):02d}:{rest % 60:06.3f}".replace(".", ",")


@pytest.fixture(scope="module")
def two(tmp_path_factory):
    """A 10 min MKV with an English ("Alpha") and a French ("Beta") SRT track, a line every 5 s on both."""
    if not transcode.available():
        pytest.skip("real FFmpeg/ffprobe not installed")
    folder = tmp_path_factory.mktemp("two")
    inputs = []
    for name, word in (("a", "Alpha"), ("b", "Beta")):
        srt = folder / f"{name}.srt"
        srt.write_text("\n".join(f"{i + 1}\n{_stamp(i * 5 + 0.5)} --> {_stamp(i * 5 + 3)}\n{word} {i}\n"
                                 for i in range(119)))
        inputs += ["-i", str(srt)]
    out = folder / "two.mkv"
    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=4",  # noqa: S603
                    *inputs, "-t", "600", "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-preset",
                    "ultrafast", "-g", "40", "-c:s", "srt", "-metadata:s:s:0", "language=eng",
                    "-metadata:s:s:1", "language=fre", str(out)], check=True, capture_output=True)
    return out


@pytest.fixture(autouse=True)
def fresh():
    """The film is shared by the module's tests: windows, memos and back-offs of one test must not serve the next."""
    for held in (subtitles._windows, subtitles._alone, subtitles._failed, subtitles._failures, subtitles._track_memo):
        held.clear()


@pytest.fixture
def window_runs(monkeypatch):
    """Every window read ffmpeg starts (the ones with -progress), as its argument list."""
    runs = []
    real = asyncio.create_subprocess_exec

    async def counting(*args, **kwargs):
        if "-progress" in args:
            runs.append(args)
        return await real(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", counting)
    return runs


def _starts(window) -> list[float]:
    return [start for start, _block in window.blocks()]


@needs_ffmpeg
def test_one_window_read_serves_both_tracks_with_the_whole_reads_cues(two, tmp_path, window_runs):
    cache = tmp_path / "cache"

    async def run():
        st = two.stat()
        window = subtitles._window_for(shutil.which("ffmpeg"), two, st, 0, 308.0, low=False, others=[0, 1])
        await window.task
        return window, window.siblings[1]

    english, french = _run(run())
    assert len(window_runs) == 1, "one read of the stretch for both tracks"
    assert english.done and french.done and not english.failed and not french.failed
    _run(subtitles._extract_all(shutil.which("ffmpeg"), two, two.stat(), cache, [0, 1]))  # the whole read
    for window, track in ((english, "e0"), (french, "e1")):
        whole = (cache / subtitles._cache_name(two, two.stat(), track)).read_bytes()
        expected = {block for start, block in subtitles._blocks(whole, whole=True) if 300.0 <= start < 540.0}
        assert {block for start, block in window.blocks() if start >= 300.0} == expected and len(expected) == 48
        assert window.span(window.blocks()) == (308.0, 540.0)
    assert b"Alpha" in english.raw and b"Beta" not in english.raw and b"Beta" in french.raw


@needs_ffmpeg
def test_switching_language_near_the_playhead_answers_from_the_same_read(two, tmp_path, window_runs):
    """English is pressed at 5:00, then French at 5:10 before anything is cached: French's cues come from the read
    English started, at once and without a second ffmpeg run over the same stretch of the film."""
    cache = tmp_path / "cache"

    async def run():
        english = await subtitles.vtt(two, "e0", cache, at=300.0, ahead=True)  # ahead: no whole read behind it
        for task in list(subtitles._window_tasks):
            await task
        began = time.monotonic()
        french = await subtitles.vtt(two, "e1", cache, at=310.0, ahead=True)
        return english, french, time.monotonic() - began

    english, french, took = _run(run())
    assert len(window_runs) == 1, "the switch started no read of its own"
    assert b"Alpha 60" in english and b"Beta 62" in french and b"Alpha" not in french
    assert subtitles.PARTIAL_NOTE in french and b"NOTE clearstream-covers 300.000 532.000" in french
    assert took < 1.0, f"the switch waited {took:.2f} s"
    assert not any(cache.glob("*.vtt")), "ahead reads cache nothing"


@needs_ffmpeg
def test_a_run_that_one_track_breaks_is_read_again_for_the_asked_track_alone(two, tmp_path, window_runs):
    """ffmpeg stops every output when it cannot write one (here a stream the file does not have). The asked track
    is read again by itself; the broken track's window is not taken for "unreadable", and later windows of this file
    read one track each, as before round 5."""
    cache = tmp_path / "cache"

    async def run():
        st = two.stat()
        window = subtitles._window_for(shutil.which("ffmpeg"), two, st, 0, 108.0, low=False, others=[0, 7])
        broken = window.siblings[7]
        await window.task
        later = subtitles._window_for(shutil.which("ffmpeg"), two, st, 1, 400.0, low=False, others=[0, 1])
        await later.task
        body = await subtitles._around(shutil.which("ffmpeg"), two, st, cache, [0, 1], 0, 120.0, ahead=True)
        return window, broken, later, body

    window, broken, later, body = _run(run())
    assert len(window_runs) == 3, "the shared run, the asked track alone, then a later window alone"
    assert window.done and not window.failed and 120.5 in _starts(window)
    assert broken.alone and broken.failed and broken.span([]) == (108.0, 108.0)
    assert later.siblings == {} and 400.5 in _starts(later)
    assert b"Alpha 24" in body and subtitles.FAILED_NOTE.encode() not in body


@pytest.fixture
def stand_in(tmp_path, monkeypatch):
    """A stand-in ffmpeg: one cue per output pipe at the window's start, progress to its end, exit 0. FAKE_SILENT
    names a subtitle stream whose output gets nothing; FAKE_BIG one that gets about 1 KB of cues."""
    script = tmp_path / "ffmpeg"
    script.write_text(f"#!{sys.executable}\n" + '''
import os, sys
args = sys.argv[1:]
start = float(args[args.index("-ss") + 1]) if "-ss" in args else 0.0
span = float(args[args.index("-t") + 1])
silent, big = os.environ.get("FAKE_SILENT", ""), os.environ.get("FAKE_BIG", "")
stream = None
for i, arg in enumerate(args):
    if arg == "-map":
        stream = args[i + 1]
    elif arg.startswith("pipe:") and arg != "pipe:2" and stream.startswith("0:s:"):
        n = stream[4:]
        if n == silent:
            continue
        m, s = divmod(start + 1, 60)
        cue = "%02d:%06.3f --> %02d:%06.3f\\nTrack %s\\n\\n" % (m, s, m, s + 1, n)
        body = "WEBVTT\\n\\n" + cue * (60 if n == big else 1)
        os.write(int(arg[5:]), body.encode())
os.write(2, ("out_time_us=%d\\nprogress=end\\n" % (span * 1e6)).encode())
''')
    script.chmod(0o755)
    monkeypatch.delenv("FAKE_SILENT", raising=False)
    monkeypatch.delenv("FAKE_BIG", raising=False)
    film = tmp_path / "film.mkv"
    film.write_bytes(b"\0" * 1024)
    return str(script), film


def test_a_track_whose_output_fails_does_not_fail_the_others(stand_in, tmp_path, monkeypatch):
    exe, film = stand_in
    monkeypatch.setenv("FAKE_SILENT", "1")  # track 1 writes nothing, not even a header
    monkeypatch.setenv("FAKE_BIG", "2")  # track 2 writes more than a track may hold
    monkeypatch.setattr(subtitles, "MAX_VTT_BYTES", 500)

    async def run():
        st = film.stat()
        window = subtitles._window_for(exe, film, st, 0, 108.0, low=False, others=[0, 1, 2, 3])
        await asyncio.wait_for(window.task, 10)  # a track that is not read must not stall the others' pipes
        body = await subtitles._around(exe, film, st, tmp_path / "cache", [0, 1, 2, 3], 1, 120.0, ahead=True)
        return window, body

    window, silent_body = _run(run())
    silent, big, fine = window.siblings[1], window.siblings[2], window.siblings[3]
    assert not window.failed and b"Track 0" in window.raw and window.span(window.blocks()) == (108.0, 340.0)
    assert not fine.failed and b"Track 3" in fine.raw
    assert silent.failed and big.failed and big.full
    assert silent.span([]) == (108.0, 108.0) and big.span(big.blocks()) == (108.0, 108.0), "nothing known there"
    assert subtitles.FAILED_NOTE.encode() in silent_body, "the broken track says so; the others are unaffected"


def test_an_ask_reads_every_text_track_of_the_file_in_its_window(tmp_path, monkeypatch):
    src = tmp_path / "film.mkv"
    src.write_bytes(b"\0" * 1024)
    seen = []

    async def read_window(exe, path, number, window, low):
        seen.append((number, sorted(window.siblings)))
        window.read_to, window.done = window.end, True
        window.notify()

    monkeypatch.setattr(subtitles, "_read_window", read_window)
    asyncio.run(subtitles._around("/usr/bin/ffmpeg", src, src.stat(), tmp_path / "cache", [0, 1, 2], 1, 600.0,
                                  ahead=True))
    assert seen == [(1, [0, 2])]


def test_a_read_shared_by_two_tracks_stops_only_when_neither_can_be_asked_for(tmp_path, monkeypatch):
    src = tmp_path / "film.mkv"
    src.write_bytes(b"\0" * 1024)

    async def read_now(exe, path, number, window, low):
        await asyncio.sleep(10)

    monkeypatch.setattr(subtitles, "_read_window_now", read_now)

    async def run():
        st = src.stat()
        window = subtitles._window_for("ffmpeg", src, st, 0, 600.0, low=False, others=[1])
        await asyncio.sleep(0)
        subtitles._forget([window])  # English fell out of its list; French may still be asked for
        await asyncio.sleep(0.01)
        alive = not window.task.done()
        subtitles._forget([window.siblings[1]])
        await asyncio.sleep(0.01)
        return alive, window.task.cancelled()

    alive, cancelled = asyncio.run(run())
    assert alive and cancelled


def test_asks_for_two_languages_at_once_share_one_window_in_arrival_order(tmp_path, monkeypatch):
    """The arrival-order lock is per file now: English at 20:00 and French at 20:10, the English cache check being the
    slow one, still give one read of the film. Without it French picked first, its window started at 20:02, and
    English needed a second read from 19:52."""
    src = tmp_path / "film.mkv"
    src.write_bytes(b"\0" * 1024)
    monkeypatch.setattr(subtitles, "tracks", lambda path: [{"id": "e0"}, {"id": "e1"}])
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    starts, first = [], [True]

    def partial_blocks(path, st, cache_root, number):
        if first[0]:
            first[0] = False
            time.sleep(0.2)
        return []

    async def read_window(exe, path, number, window, low):
        starts.append((number, window.start, sorted(window.siblings)))
        for each in window.group:
            each.raw += f"WEBVTT\n\n00:20:00.500 --> 00:20:02.000\nTrack {each is window}\n\n".encode()
            each.read_to, each.done = each.end, True
            each.notify()

    monkeypatch.setattr(subtitles, "_partial_blocks", partial_blocks)
    monkeypatch.setattr(subtitles, "_read_window", read_window)

    async def run():
        return await asyncio.gather(subtitles.vtt(src, "e0", tmp_path / "cache", at=1200.0, ahead=True),
                                    subtitles.vtt(src, "e1", tmp_path / "cache", at=1210.0, ahead=True))

    english, french = asyncio.run(run())
    assert starts == [(0, 1192.0, [1])]
    assert b"Track True" in english and b"Track False" in french
