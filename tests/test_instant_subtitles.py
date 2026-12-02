"""Instant subtitles (docs/IOS-PLAYBACK.md, "Instant subtitles (2026-11-20)").

The owner's iPhone waited 15-27 s for an English track after pressing Subtitles while the server read the whole
3.3 GB episode. A request that names the playhead (``at``) now gets the cues around it from a windowed read.
"""

import asyncio
import re
import shutil
import subprocess

import pytest

from app import subtitles, transcode

needs_ffmpeg = pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")


def _stamp(seconds: float) -> str:
    hours, rest = divmod(seconds, 3600)
    return f"{int(hours):02d}:{int(rest // 60):02d}:{rest % 60:06.3f}".replace(".", ",")


def _srt(starts: list[float], length: float = 2.5) -> str:
    return "\n".join(f"{i + 1}\n{_stamp(a)} --> {_stamp(a + length)}\nLine at {a:.1f}\n" for i, a in enumerate(starts))


def _mkv(folder, name: str, starts: list[float], seconds: int = 600, offset: float = 0.0):
    """A small MKV of ``seconds`` with one SRT track (a keyframe every 10 s), optionally starting at ``offset``."""
    srt = folder / f"{name}.srt"
    srt.write_text(_srt(starts))
    out = folder / f"{name}.mkv"
    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=4",  # noqa: S603
                    "-i", str(srt), "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast", "-g", "40",
                    "-c:s", "srt", *(["-output_ts_offset", str(offset)] if offset else []), str(out)],
                   check=True, capture_output=True)
    srt.unlink()
    return out


@pytest.fixture(scope="module")
def films(tmp_path_factory):
    if not transcode.available():
        pytest.skip("real FFmpeg/ffprobe not installed")
    folder = tmp_path_factory.mktemp("films")
    every5 = [i * 5 + 0.5 for i in range(119)]
    return {"plain": _mkv(folder, "plain", every5),
            "late": _mkv(folder, "late", every5, offset=1.5),  # a file whose first timestamp is not zero
            "forced": _mkv(folder, "forced", [5.0, 590.0])}  # a forced track: two lines, minutes apart


def _starts(body: bytes) -> list[float]:
    return [start for start, _block in subtitles._blocks(body, whole=True)]


def _covers(body: bytes) -> list[tuple[float, float]]:
    return [(float(a), float(b)) for a, b in re.findall(rb"^NOTE clearstream-covers ([\d.]+) ([\d.]+)$", body, re.M)]


def _run_window(path, start: float, end: float) -> subtitles._Window:
    async def run():
        window = subtitles._Window(start, end)
        await subtitles._read_window(shutil.which("ffmpeg"), path, 0, window, low=False)
        return window
    return asyncio.run(run())


@needs_ffmpeg
def test_a_window_reads_only_its_minutes_on_the_whole_tracks_clock(films):
    window = _run_window(films["plain"], 115.0, 175.0)
    assert window.done and not window.failed
    starts = [start for start, _ in window.blocks()]
    # Absolute times: the seek is undone. The line at 115.5 (just after the start) is there; nothing past the end.
    assert starts[0] <= 115.5 and 120.5 in starts and 170.5 in starts
    assert max(starts) <= 175.0, "the read stops at the window's end"
    assert window.span(window.blocks()) == (123.0, 175.0)


@needs_ffmpeg
@pytest.mark.parametrize("name", ["plain", "late"])
def test_window_cues_match_the_whole_track_exactly(films, tmp_path, name, monkeypatch):
    """The window's times are the whole-track read's times, also for a file that does not start at zero."""
    monkeypatch.setattr(subtitles, "PARTIAL_AFTER", 120.0)  # the whole track, also on a loaded host (round 5 flake)
    whole = asyncio.run(subtitles.vtt(films[name], "e0", tmp_path / "cache"))
    window = _run_window(films[name], 300.0, 360.0)
    expected = {block for start, block in subtitles._blocks(whole, whole=True) if 300.0 <= start < 360.0}
    got = {block for start, block in window.blocks() if 300.0 <= start < 360.0}
    assert got == expected and len(got) == 12


@needs_ffmpeg
def test_a_window_over_silence_stops_at_its_end_instead_of_reading_on_to_the_next_line(films):
    window = _run_window(films["forced"], 100.0, 160.0)
    assert window.done and not window.failed and window.blocks() == []
    assert window.span([]) == (108.0, 160.0), "known to hold no line there, so the player stops waiting"


@needs_ffmpeg
def test_at_answers_at_once_with_the_cues_around_the_playhead_then_the_whole_track(films, tmp_path):
    cache = tmp_path / "cache"

    async def run():
        first = await subtitles.vtt(films["plain"], "e0", cache, at=300.0)
        for task in list(subtitles._window_tasks):
            await task
        for task in list(subtitles._inflight.values()):
            await task
        return first, await subtitles.vtt(films["plain"], "e0", cache, at=300.0)

    first, whole = asyncio.run(run())
    assert subtitles.PARTIAL_NOTE in first
    assert 300.5 in _starts(first) and 295.5 in _starts(first), "a line on screen at the playhead is included"
    (low, high), = _covers(first)
    assert low == 300.0 and high >= 330.0
    assert subtitles.PARTIAL_NOTE not in whole and len(_starts(whole)) == 119, "then the whole track, cached"


def test_concurrent_and_nearby_requests_share_one_window_and_one_whole_read(tmp_path, monkeypatch):
    """The owner's iPhone sent three identical requests; nearby positions are in the same window too."""
    src = tmp_path / "film.mkv"
    src.write_bytes(b"\0" * 1024)
    monkeypatch.setattr(subtitles, "tracks", lambda path: [{"id": "e0"}])
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    windows, wholes = [], []

    async def read_window(exe, path, number, window, low):
        windows.append(window.start)
        window.raw += b"WEBVTT\n\n00:20:00.500 --> 00:20:02.000\nHere\n\n"
        window.read_to = window.end
        window.done = True
        window.notify()

    async def extract_all(exe, path, st, cache_root, numbers):
        wholes.append(numbers)
        await asyncio.sleep(1)  # a real whole read takes minutes: it is still running when the last request comes

    monkeypatch.setattr(subtitles, "_read_window", read_window)
    monkeypatch.setattr(subtitles, "_extract_all", extract_all)

    async def run():
        bodies = await asyncio.gather(*(subtitles.vtt(src, "e0", tmp_path / "cache", at=at)
                                        for at in (1200.0, 1200.0, 1200.0, 1210.0)))
        for task in list(subtitles._inflight.values()):
            await task
        return bodies

    bodies = asyncio.run(run())
    assert windows == [1192.0] and wholes == [[0]]
    assert all(b"Here" in body for body in bodies)


def test_answers_merge_every_window_with_the_whole_read_so_far_each_cue_once(tmp_path, monkeypatch):
    src = tmp_path / "film.mkv"
    src.write_bytes(b"\0" * 1024)
    st = src.stat()
    cache = tmp_path / "cache"
    work = subtitles._work_dir(src, st, cache)
    work.mkdir(parents=True)
    (work / "0.vtt").write_bytes(b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nOne\n\n00:00:03.000 --> 00:00:04.000\nTwo\n\n")
    key = subtitles._cache_name(src, st, "e0")
    near = subtitles._Window(592.0, 832.0, bytearray(b"WEBVTT\n\n10:00.500 --> 10:02.000\nSix hundred\n\n"
                                                     b"00:00:03.000 --> 00:00:04.000\nTwo\n\n10:05.000 --> 10:0"))
    near.read_to = 700.0
    subtitles._windows[key] = [near]

    async def run():
        return await subtitles._around("/usr/bin/ffmpeg", src, st, cache, [0], 0, 600.0, ahead=True)

    body = asyncio.run(run())
    assert _starts(body) == [1.0, 3.0, 600.5], "in time order, a cue in both once, the half-written one left out"
    assert _covers(body) == [(600.0, 698.0), (0.0, 3.0)]


def test_a_warm_ahead_reads_the_window_only_never_the_whole_file(tmp_path, monkeypatch):
    src = tmp_path / "film.mkv"
    src.write_bytes(b"\0" * 1024)
    monkeypatch.setattr(subtitles, "tracks", lambda path: [{"id": "e0"}])
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    lows, wholes = [], []

    async def read_window(exe, path, number, window, low):
        lows.append(low)
        window.done = True
        window.notify()

    async def extract_all(*args):
        wholes.append(args)

    monkeypatch.setattr(subtitles, "_read_window", read_window)
    monkeypatch.setattr(subtitles, "_extract_all", extract_all)
    body = asyncio.run(subtitles.vtt(src, "e0", tmp_path / "cache", at=95.0, ahead=True))
    assert body.startswith(b"WEBVTT") and subtitles.PARTIAL_NOTE in body
    assert lows == [True], "at low priority"
    assert wholes == []


def test_a_whole_read_that_failed_is_not_retried_at_once_while_windows_go_on(tmp_path, monkeypatch):
    src = tmp_path / "film.mkv"
    src.write_bytes(b"\0" * 1024)
    monkeypatch.setattr(subtitles, "tracks", lambda path: [{"id": "e0"}])
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    wholes = []

    async def read_window(exe, path, number, window, low):
        window.raw += f"WEBVTT\n\n{_stamp(window.start + 10).replace(',', '.')} --> 99:00:00.000\nLine\n\n".encode()
        window.read_to = window.end
        window.done = True
        window.notify()

    async def extract_all(*args):
        wholes.append(args)
        raise transcode.TranscodeUnavailable("These subtitles took too long to read")

    monkeypatch.setattr(subtitles, "_read_window", read_window)
    monkeypatch.setattr(subtitles, "_extract_all", extract_all)

    async def run():
        first = await subtitles.vtt(src, "e0", tmp_path / "cache", at=100.0)
        await asyncio.sleep(0.01)
        later = await subtitles.vtt(src, "e0", tmp_path / "cache", at=2000.0)
        return first, later

    first, later = asyncio.run(run())
    assert len(wholes) == 1
    assert b"Line" in first and b"Line" in later and subtitles.PARTIAL_NOTE in later


def test_without_at_the_earlier_answer_is_unchanged(tmp_path, monkeypatch):
    """Players that do not send ``at`` yet (an app still holding the old page) wait for the whole read as before."""
    src = tmp_path / "film.mkv"
    src.write_bytes(b"\0" * 1024)
    monkeypatch.setattr(subtitles, "tracks", lambda path: [{"id": "e0"}])
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    calls = []

    async def read_window(*args):
        calls.append(args)

    async def extract_all(exe, path, st, cache_root, numbers):
        cache_root.mkdir(parents=True, exist_ok=True)
        (cache_root / subtitles._cache_name(path, st, "e0")).write_bytes(b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nA\n")

    monkeypatch.setattr(subtitles, "_read_window", read_window)
    monkeypatch.setattr(subtitles, "_extract_all", extract_all)
    body = asyncio.run(subtitles.vtt(src, "e0", tmp_path / "cache"))
    assert body.endswith(b"A\n") and calls == []


@needs_ffmpeg
def test_the_route_passes_the_playhead_and_never_caches_a_partial_answer(authed, media_root):
    folder = media_root / "Long"
    folder.mkdir()
    _mkv(folder, "Long", [i * 5 + 0.5 for i in range(119)])
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    media = next(m for m in authed.get("/api/media", params={"page_size": 100}).json()["items"]
                 if m["rel_path"].endswith("Long.mkv"))
    res = authed.get(f"/api/media/{media['id']}/subtitles/e0.vtt", params={"at": 400})
    assert res.status_code == 200 and res.text.startswith("WEBVTT")
    if "clearstream-partial" in res.text:
        assert res.headers["cache-control"] == "no-store" and "NOTE clearstream-covers 400.000" in res.text
    assert "00:06:40.500 -->" in res.text or "06:40.500 -->" in res.text
    assert authed.get(f"/api/media/{media['id']}/subtitles/e0.vtt", params={"at": -1}).status_code == 422


def test_no_window_where_the_whole_track_read_has_passed_already(tmp_path, monkeypatch):
    src = tmp_path / "film.mkv"
    src.write_bytes(b"\0" * 1024)
    st = src.stat()
    cache = tmp_path / "cache"
    work = subtitles._work_dir(src, st, cache)
    work.mkdir(parents=True)
    (work / "0.vtt").write_bytes(b"WEBVTT\n\n01:40.000 --> 01:42.000\nHundred\n\n06:40.000 --> 06:42.000\nLater\n\n"
                                 b"06:50.000 --> 06:5")

    async def no_window(*args):
        raise AssertionError("no window read")

    monkeypatch.setattr(subtitles, "_read_window", no_window)
    body = asyncio.run(subtitles._around("/usr/bin/ffmpeg", src, st, cache, [0], 0, 100.0, ahead=False))
    assert _starts(body) == [100.0, 400.0] and _covers(body) == [(0.0, 400.0)]


def test_window_reads_are_capped_and_dropped_windows_stop(tmp_path, monkeypatch):
    """Scrubbing through a film starts at most WINDOW_READS reads at once, and windows that fall out of the
    per-track list stop reading (review of #69: 12 seeks gave 9 ffmpeg processes, 4 of them orphaned)."""
    src = tmp_path / "film.mkv"
    src.write_bytes(b"\0" * 1024)
    running, peak, cancelled, started = [0], [0], [], []

    async def read_now(exe, path, number, window, low):
        started.append(window.start)
        running[0] += 1
        peak[0] = max(peak[0], running[0])
        try:
            await asyncio.sleep(0.05)
            window.read_to = window.end
        except asyncio.CancelledError:
            cancelled.append(window.start)
            raise
        finally:
            running[0] -= 1
        window.done = True
        window.notify()

    monkeypatch.setattr(subtitles, "_read_window_now", read_now)

    async def run():
        st = src.stat()
        windows = [subtitles._window_for("ffmpeg", src, st, 0, at, low=False)
                   for at in range(0, 12 * 600, 600)]
        await asyncio.gather(*(w.task for w in windows), return_exceptions=True)

    asyncio.run(run())
    assert peak[0] <= subtitles.WINDOW_READS
    # The 4 oldest windows were dropped before their turn and never read; the 8 kept ones each read once.
    assert len(started) == subtitles.MAX_WINDOWS and 0.0 not in started and not cancelled


def test_a_later_request_whose_cache_check_ends_first_still_shares_the_earlier_window(tmp_path, monkeypatch):
    """CI flake on 1876466: the partial-file check runs in a thread, so a request at 1210 s could pick first and
    start its own window, and the one at 1200 s then started a second read just behind it."""
    import time as _time

    src = tmp_path / "film.mkv"
    src.write_bytes(b"\0" * 1024)
    monkeypatch.setattr(subtitles, "tracks", lambda path: [{"id": "e0"}])
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    windows = []
    first = [True]

    def partial_blocks(path, st, cache_root, number):
        if first[0]:  # the first request's check is the slow one
            first[0] = False
            _time.sleep(0.2)
        return []

    async def read_window(exe, path, number, window, low):
        windows.append(window.start)
        window.raw += b"WEBVTT\n\n00:20:00.500 --> 00:20:02.000\nHere\n\n"
        window.read_to = window.end
        window.done = True
        window.notify()

    async def extract_all(exe, path, st, cache_root, numbers):
        await asyncio.sleep(0.01)

    monkeypatch.setattr(subtitles, "_partial_blocks", partial_blocks)
    monkeypatch.setattr(subtitles, "_read_window", read_window)
    monkeypatch.setattr(subtitles, "_extract_all", extract_all)

    async def run():
        bodies = await asyncio.gather(subtitles.vtt(src, "e0", tmp_path / "cache", at=1200.0),
                                      subtitles.vtt(src, "e0", tmp_path / "cache", at=1210.0))
        for task in list(subtitles._inflight.values()):
            await task
        return bodies

    bodies = asyncio.run(run())
    assert windows == [1192.0]
    assert all(b"Here" in body for body in bodies)
