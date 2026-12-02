"""Subtitles on a cold file (docs/IOS-PLAYBACK.md, "Subtitles on a cold file (2026-11-20)").

Hollowmere's default English track took 102 s on its first play while the whole file was read, and a cold 19 GB
file could exceed the old 40 MB/s budget and lose its subtitles silently.
"""

import asyncio
import os
import stat

import pytest

from app import subtitles, transcode


@pytest.fixture
def film(tmp_path, monkeypatch):
    src = tmp_path / "Hollowmere.2019.mkv"
    src.write_bytes(b"\0" * 1024)
    monkeypatch.setattr(subtitles, "tracks", lambda path: [{"id": "e0", "language": "en", "forced": False,
                                                             "default": True, "label": "English"}])
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    return src


def test_a_cold_file_answers_with_the_cues_read_so_far_marked_partial(film, tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    release = asyncio.Event()

    async def slow_extract(exe, path, st, cache_root, numbers):
        work = subtitles._work_dir(path, st, cache_root)
        work.mkdir(parents=True, exist_ok=True)
        # ffmpeg writes WebVTT as it reads: two whole cues so far and the start of a third.
        (work / "0.vtt").write_bytes(b"WEBVTT\n\n00:00:01.000 --> 00:00:02.500\nHello\n\n"
                                     b"00:00:03.000 --> 00:00:04.000\nSecond line\n\n00:00:05.000 --> 00:0")
        await release.wait()
        st_ = path.stat()
        (cache_root / subtitles._cache_name(path, st_, "e0")).write_bytes(b"WEBVTT\n\n00:00:01.000 --> 00:00:02.500\nAll\n")

    monkeypatch.setattr(subtitles, "_extract_all", slow_extract)
    monkeypatch.setattr(subtitles, "PARTIAL_AFTER", 0.05)

    async def run():
        first = await subtitles.vtt(film, "e0", cache)
        release.set()
        await asyncio.sleep(0.01)
        return first, await subtitles.vtt(film, "e0", cache)

    first, whole = asyncio.run(run())
    assert first.startswith(b"WEBVTT") and subtitles.PARTIAL_NOTE in first
    assert b"Hello" in first and b"Second line" in first
    assert b"00:00:05.000" not in first, "a half-written cue is never sent"
    assert subtitles.PARTIAL_NOTE not in whole and b"All" in whole, "once cached, the whole track"


def test_nothing_written_yet_is_an_empty_partial_track_not_a_wait(film, tmp_path, monkeypatch):
    async def stuck(exe, path, st, cache_root, numbers):
        await asyncio.sleep(10)

    monkeypatch.setattr(subtitles, "_extract_all", stuck)
    monkeypatch.setattr(subtitles, "PARTIAL_AFTER", 0.05)

    async def run():
        body = await subtitles.vtt(film, "e0", tmp_path / "cache")
        for task in list(subtitles._inflight.values()):
            task.cancel()
        return body

    body = asyncio.run(run())
    assert body.startswith(b"WEBVTT") and subtitles.PARTIAL_NOTE in body and b"-->" not in body


def test_a_read_that_runs_out_of_time_says_so_instead_of_failing_silently(film, tmp_path, monkeypatch):
    slow = tmp_path / "fake-ffmpeg"
    slow.write_text("#!/bin/sh\nsleep 5\n")
    slow.chmod(slow.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(subtitles, "EXTRACT_TIMEOUT", 0.2)
    st = os.stat(film)
    with pytest.raises(transcode.TranscodeUnavailable, match="too long"):
        asyncio.run(subtitles._extract_all(str(slow), film, st, tmp_path / "cache", [0]))


def test_the_budget_allows_a_slow_disk_for_a_large_file():
    assert subtitles.EXTRACT_RATE <= 15e6, "19 GB at the library disk's loaded speed must fit"


def test_warm_extracts_once_ahead_and_skips_cached_tracks(film, tmp_path, monkeypatch):
    calls = []

    async def extract(exe, path, st, cache_root, numbers):
        calls.append(numbers)
        cache_root.mkdir(parents=True, exist_ok=True)
        (cache_root / subtitles._cache_name(path, st, "e0")).write_bytes(b"WEBVTT\n")

    monkeypatch.setattr(subtitles, "_extract_all", extract)
    cache = tmp_path / "cache"
    asyncio.run(subtitles.warm(film, cache))
    asyncio.run(subtitles.warm(film, cache))
    assert calls == [[0]]
