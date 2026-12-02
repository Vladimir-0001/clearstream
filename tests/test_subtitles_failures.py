"""Subtitles round 3 (docs/IOS-PLAYBACK.md, "Instant subtitles", "Round 3"): one whole read per file, a failed
read said once and backed off, an answer that waits for the playhead on a cold seek, picture tracks listed.

ffmpeg is a small shell script here that writes one cue per output and records each run, so a test can count how
often the film would have been read whole.
"""

import asyncio
import time

import pytest

from app import subtitles, transcode

CUE = "WEBVTT\\n\\n00:00:01.000 --> 00:00:02.000\\nOne\\n\\n"


@pytest.fixture
def ffmpeg(tmp_path, monkeypatch):
    """A stand-in ffmpeg: writes CUE to every .vtt output, logs each run, fails with an error when FAKE_FAIL is set."""
    runs = tmp_path / "runs"
    script = tmp_path / "ffmpeg"
    script.write_text("#!/bin/sh\n"
                      f'echo run >> "{runs}"\n'
                      'for a in "$@"; do case "$a" in *.vtt) printf "' + CUE + '" > "$a";; esac; done\n'
                      'if [ -n "$FAKE_FAIL" ]; then echo "Error while decoding stream: Input/output error" >&2; exit 1; fi\n')
    script.chmod(0o755)
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: str(script))
    monkeypatch.setattr(subtitles, "tracks", lambda path: [{"id": "e0"}, {"id": "e1"}])
    monkeypatch.delenv("FAKE_FAIL", raising=False)
    return lambda: len(runs.read_text().splitlines()) if runs.exists() else 0


@pytest.fixture
def film(tmp_path):
    src = tmp_path / "film.mkv"
    src.write_bytes(b"\0" * 1024)
    return src


def _done_window(window, cue_at=None):
    if cue_at is not None:
        stamp = time.strftime("%H:%M:%S", time.gmtime(cue_at))
        window.raw += f"WEBVTT\n\n{stamp}.000 --> {stamp}.900\nLine\n\n".encode()
    window.read_to = window.end
    window.done = True
    window.notify()


def test_a_window_that_ends_after_the_whole_read_does_not_read_the_film_again(ffmpeg, film, tmp_path, monkeypatch):
    """Two asks race: the second one's window ends after the whole read has finished and cached every track. Its
    "fill in the rest" used to start a second whole read of the film off the library disk."""
    cache = tmp_path / "cache"

    async def run():
        late = asyncio.Event()

        async def read_window(exe, path, number, window, low):
            if window.start > 1000:
                await late.wait()  # the second ask's window: ends late
            _done_window(window, window.start + 10)

        monkeypatch.setattr(subtitles, "_read_window", read_window)
        monkeypatch.setattr(subtitles, "WINDOW_FIRST", 0.05, raising=False)
        await subtitles.vtt(film, "e0", cache, at=100.0)
        await subtitles.vtt(film, "e0", cache, at=2000.0)  # its window is still reading
        for task in list(subtitles._inflight.values()):
            await task  # the whole read finishes and caches e0 and e1
        late.set()
        for task in list(subtitles._window_tasks):
            await task
        await asyncio.sleep(0.05)
        for task in list(subtitles._inflight.values()):
            await task

    asyncio.run(run())
    st = film.stat()
    assert (cache / subtitles._cache_name(film, st, "e1")).exists()
    assert ffmpeg() == 1, "one whole read for the file"


def test_a_whole_read_that_fails_stores_nothing_says_so_and_is_not_run_again_per_ask(ffmpeg, film, tmp_path, monkeypatch):
    """ffmpeg stopped with a read error half way: the cues it wrote were cached as the whole track before (the
    subtitles then ended half way through the film for good), and every ask read the file again."""
    monkeypatch.setenv("FAKE_FAIL", "1")
    cache = tmp_path / "cache"
    with pytest.raises(transcode.TranscodeUnavailable, match="couldn’t be read"):
        asyncio.run(subtitles.vtt(film, "e0", cache))
    assert not list(cache.glob("*.vtt")), "a cut-off track is not cached as whole"
    st = film.stat()
    assert subtitles._failed[subtitles._cache_name(film, st, "all")] > time.monotonic() + 500
    with pytest.raises(transcode.TranscodeUnavailable):
        asyncio.run(subtitles.vtt(film, "e0", cache))
    assert ffmpeg() == 1, "the next ask is answered at once, without a read"


def test_each_failure_of_the_same_file_waits_longer_before_the_next_whole_read(film, tmp_path, monkeypatch):
    async def extract_all(*args):
        raise transcode.TranscodeUnavailable("These subtitles took too long to read")

    monkeypatch.setattr(subtitles, "_extract_all", extract_all)
    st = film.stat()
    key = subtitles._cache_name(film, st, "all")
    waits = []

    async def fail_once():
        with pytest.raises(transcode.TranscodeUnavailable):
            await subtitles._extraction("ffmpeg", film, st, tmp_path, [0])
        await asyncio.sleep(0)  # the done callback
        waits.append(round(subtitles._failed[key] - time.monotonic(), -2))

    for _ in range(3):
        asyncio.run(fail_once())
    assert waits == [600, 2400, 9600]
    for _ in range(4):
        asyncio.run(fail_once())
    assert waits[-1] == subtitles.FAILED_MAX


def test_a_whole_read_that_failed_while_a_window_read_is_not_started_by_that_window(ffmpeg, film, tmp_path, monkeypatch):
    cache = tmp_path / "cache"

    async def run():
        late = asyncio.Event()

        async def read_window(exe, path, number, window, low):
            await late.wait()
            _done_window(window, window.start + 10)

        monkeypatch.setattr(subtitles, "_read_window", read_window)
        monkeypatch.setattr(subtitles, "WINDOW_FIRST", 0.05, raising=False)
        await subtitles.vtt(film, "e0", cache, at=100.0)
        st = film.stat()
        subtitles._failed[subtitles._cache_name(film, st, "all")] = time.monotonic() + 600  # failed meanwhile
        late.set()
        for task in list(subtitles._window_tasks):
            await task
        await asyncio.sleep(0.05)

    asyncio.run(run())
    assert ffmpeg() == 0


def test_an_answer_says_when_the_playhead_cannot_be_read_and_when_the_whole_track_will_not_follow(film, tmp_path,
                                                                                                    monkeypatch):
    monkeypatch.setattr(subtitles, "tracks", lambda path: [{"id": "e0"}])
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")

    async def read_window(exe, path, number, window, low):
        if window.start > 1000:  # a place this file cannot be read at: ffmpeg stops before reading anything
            window.failed = window.done = True
            window.notify()
        else:
            _done_window(window, window.start + 10)

    monkeypatch.setattr(subtitles, "_read_window", read_window)
    st = film.stat()
    subtitles._failed[subtitles._cache_name(film, st, "all")] = time.monotonic() + 600
    cache = tmp_path / "cache"
    good = asyncio.run(subtitles.vtt(film, "e0", cache, at=100.0))
    bad = asyncio.run(subtitles.vtt(film, "e0", cache, at=2000.0))
    assert subtitles.WINDOWS_ONLY_NOTE.encode() in good and subtitles.FAILED_NOTE.encode() not in good
    assert f"{subtitles.FAILED_NOTE} {subtitles.WINDOW_FAILED}".encode() in bad
    assert b"Line" in bad, "the cues already read elsewhere still come"


def test_a_cold_seek_waits_for_the_playhead_instead_of_answering_empty(film, tmp_path, monkeypatch):
    """The window reaches the playhead 0.3 s in (a cold seek on the library disk): the answer holds the line there,
    where it used to come back empty after WINDOW_WAIT and the player asked again 1.5 s later."""
    monkeypatch.setattr(subtitles, "tracks", lambda path: [{"id": "e0"}])
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    monkeypatch.setattr(subtitles, "WINDOW_WAIT", 0.05)

    async def read_window(exe, path, number, window, low):
        await asyncio.sleep(0.3)
        window.raw += b"WEBVTT\n\n00:16:41.000 --> 00:16:43.000\nAt the playhead\n\n"
        window.read_to = 1010.0
        window.notify()
        await asyncio.sleep(5)  # the rest of the window takes long: the answer must not wait for it
        _done_window(window)

    monkeypatch.setattr(subtitles, "_read_window", read_window)
    monkeypatch.setattr(subtitles, "_extraction", lambda *args: None)

    async def run():
        begun = time.monotonic()
        body = await subtitles.vtt(film, "e0", tmp_path / "cache", at=1000.0, ahead=True)
        return body, time.monotonic() - begun

    body, took = asyncio.run(run())
    assert b"At the playhead" in body
    # Round 5: was < 0.55 s against a window done at 0.6 s, which a loaded CI host missed; the window now ends at 5.3 s.
    assert took < 2.5, f"answered once the playhead is held, not when the window is done ({took:.2f} s)"


def test_picture_tracks_are_listed_as_unavailable_and_the_list_spares_the_press_a_second_probe(tmp_path, monkeypatch):
    src = tmp_path / "film.mkv"
    src.write_bytes(b"\0" * 1024)
    probes = []

    def probe(path):
        probes.append(path)
        return {"streams": [
            {"codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle", "tags": {"language": "eng"},
             "disposition": {"default": 1, "forced": 1}},
            {"codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "fre"}, "disposition": {}},
        ]}

    monkeypatch.setattr(subtitles.transcode, "_run_ffprobe", probe)
    found = subtitles.tracks(src)
    assert [(t["id"], t.get("unavailable")) for t in found] == [("e1", None), ("i0", subtitles.PICTURE_NOTE)]
    picture = found[1]
    assert picture["label"] == f"English (Forced) – {subtitles.PICTURE_NOTE}"
    assert (picture["language"], picture["forced"], picture["default"]) == ("", False, False), \
        "nothing an older player could pick by itself"
    assert asyncio.run(subtitles._embedded(src, src.stat())) == [1] and len(probes) == 1, "no second ffprobe"
    with pytest.raises(LookupError):
        asyncio.run(subtitles.vtt(src, "i0", tmp_path / "cache"))

