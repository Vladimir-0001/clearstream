"""Day 20 server team: downloading films start fast (docs/STREAMING.md "Day 20: downloading films").

1. An event playlist says where to start (``transcode.with_start``): the owner's iPhone pressed Play on a downloading
   film at 0:00 and Apple's player joined the "live" playlist at 0:54, on a piece still downloading.
2. Subtitles of a file still downloading are read through the partial-file gate under a key that doesn't move with
   every piece qBittorrent writes, so the next ask reuses the window and no whole-file read starts.
3. Play's availability wait is a held ask (``wait``): its access-line time is the hold, not slow work.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import partial, subtitles, transcode
from app.routers import media as media_router

# ----- 1. the event playlist's start


def _session(tmp_path: Path, start: float, target: float) -> transcode.HlsSession:
    folder = tmp_path / "s"
    folder.mkdir()
    (folder / "seg00000.m4s").write_bytes(b"x")
    (folder / "index.m3u8").write_bytes(b"#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:2\n#EXT-X-MEDIA-SEQUENCE:0\n"
                                         b"#EXT-X-PLAYLIST-TYPE:EVENT\n#EXT-X-MAP:URI=\"init.mp4\"\n#EXTINF:2.000000,\n"
                                         b"seg00000.m4s\n")
    return transcode.HlsSession("s", 1, folder, SimpleNamespace(returncode=None), start=start,  # type: ignore[arg-type]
                                target=target)


def test_an_event_playlist_starts_where_it_was_asked_not_near_its_newest_fragment(tmp_path):
    """Apple's player (and ExoPlayer) read an event playlist as live and join 3 fragments before its newest one."""
    body = asyncio.run(transcode.read_playlist(_session(tmp_path, start=0.0, target=0.0)))
    lines = body.decode().splitlines()
    assert lines[0] == "#EXTM3U" and lines[1] == "#EXT-X-START:TIME-OFFSET=0.000,PRECISE=YES"
    assert body.count(b"#EXT-X-START") == 1 and body.endswith(b"seg00000.m4s\n")


def test_a_copy_that_begins_at_the_keyframe_before_the_spot_starts_at_the_spot(tmp_path):
    """A copy begins at the keyframe before the asked point: the line counts from there (app.js's ``localStart``)."""
    body = asyncio.run(transcode.read_playlist(_session(tmp_path, start=184.184, target=185.92)))
    assert b"#EXT-X-START:TIME-OFFSET=1.736,PRECISE=YES\n" in body


def test_a_playlist_that_already_says_where_to_start_is_left_alone():
    said = b"#EXTM3U\n#EXT-X-START:TIME-OFFSET=5.000,PRECISE=YES\n#EXTINF:2.0,\nseg00000.m4s\n"
    assert transcode.with_start(said, 0.0) == said
    assert transcode.with_start(b"not a playlist", 0.0) == b"not a playlist"
    assert transcode.with_start(b"#EXTM3U\n", -3.0) == b"#EXTM3U\n#EXT-X-START:TIME-OFFSET=0.000,PRECISE=YES\n"


# ----- 2. subtitles of a file still downloading


def _growing(tmp_path: Path, monkeypatch) -> tuple[Path, list[tuple[object, float]], list[object]]:
    src = tmp_path / "film.mkv"
    src.write_bytes(b"\0" * 4096)
    def tracks(path, stored=None, stamp=None, keep=None, media_root=None, probe_ok=None, *, db=None, media_id=None):
        pytest.fail("no ffprobe: the stored streams answer")

    monkeypatch.setattr(subtitles, "tracks", tracks)
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    reads: list[tuple[object, float]] = []
    wholes: list[object] = []

    async def read_window(exe, path, number, window, low):
        reads.append((path, window.start))
        window.raw += b"WEBVTT\n\n00:02:00.500 --> 00:02:02.000\nHere\n\n"
        window.read_to = window.end
        window.done = True
        window.notify()

    async def extract_all(exe, path, st, cache_root, numbers):
        wholes.append(path)

    monkeypatch.setattr(subtitles, "_read_window", read_window)
    monkeypatch.setattr(subtitles, "_extract_all", extract_all)
    return src, reads, wholes


def _stored():
    return (1, 1.0), [{"index": 2, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "eng"}}]


def test_a_downloading_films_subtitles_are_read_once_through_the_gate_and_reused(tmp_path, monkeypatch):
    """Production 2026-11-25: every ask (each ~20 s) was a new key, because qBittorrent's writes move the file's mtime:
    a new window read of 240 s of film off the film drive each time, then a new whole-file read of the download."""
    src, reads, wholes = _growing(tmp_path, monkeypatch)
    gate = "http://127.0.0.1:9/token.mkv"

    async def run():
        first = await subtitles.vtt(src, "e0", tmp_path / "cache", at=120.0, stored=_stored, source=gate)
        os.utime(src, (time.time() + 5, time.time() + 5))  # qBittorrent wrote a piece
        later = await subtitles.vtt(src, "e0", tmp_path / "cache", at=140.0, stored=_stored, source=gate + "?2")
        await asyncio.sleep(0.01)
        return first, later, list(subtitles._inflight)

    first, later, inflight = asyncio.run(run())
    assert reads == [(gate, 112.0)], "one window, read through the gate (never the raw file's zeros)"
    assert b"Here" in first and b"Here" in later and subtitles.PARTIAL_NOTE in later
    assert wholes == [] and inflight == [], "no whole-file read of a download"
    assert not (tmp_path / "cache").exists(), "nothing of a download is cached on disk"


def test_a_gate_window_waiting_at_the_downloads_edge_answers_by_its_cues(tmp_path, monkeypatch):
    """Through the gate ffmpeg's progress line stayed at the window's start while its read waited at the download's
    edge: every ask waited WINDOW_FIRST (4.0 s in the sandbox) though the cues past the playhead were out."""
    src, _reads, _wholes = _growing(tmp_path, monkeypatch)

    async def read_window(exe, path, number, window, low):
        window.raw += b"WEBVTT\n\n00:01:01.000 --> 00:01:02.000\nNear\n\n00:01:40.000 --> 00:01:41.000\nPast\n\n\n"
        window.notify()
        await asyncio.sleep(30)  # waiting at the edge; its progress still says 52 s

    monkeypatch.setattr(subtitles, "_read_window", read_window)

    async def run():
        began = time.monotonic()
        body = await subtitles.vtt(src, "e0", tmp_path / "cache", at=60.0, stored=_stored, source="http://127.0.0.1:9/t")
        took = time.monotonic() - began
        for task in list(subtitles._window_tasks):
            task.cancel()
        return body, took

    body, took = asyncio.run(run())
    assert took < 1.0 and b"Near" in body


def test_a_finished_films_subtitles_are_unchanged(tmp_path, monkeypatch):
    """Without ``source`` (a finished file) the window reads the file itself and the whole read fills in behind it."""
    src, reads, wholes = _growing(tmp_path, monkeypatch)
    monkeypatch.setattr(
        subtitles, "tracks",
        lambda path, stored=None, stamp=None, keep=None, media_root=None, probe_ok=None, *, db=None, media_id=None: [
            {"id": "e0"}
        ],
    )

    async def run():
        body = await subtitles.vtt(src, "e0", tmp_path / "cache", at=120.0)
        for task in list(subtitles._inflight.values()):
            await task
        return body

    assert b"Here" in asyncio.run(run())
    assert reads == [(src, 112.0)] and wholes == [src]


def test_the_route_hands_a_downloading_files_gate_to_the_subtitles(authed, monkeypatch):
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    item = next(m for m in authed.get("/api/media").json()["items"] if m["rel_path"].endswith(".mp4"))
    asked: list[object] = []

    async def find(state, path, torrents=None):
        return partial.PartialFile("ab" * 20, 0, path, path.stat().st_size, 0, 1 << 20)

    async def vtt(path, track, cache_root, at=None, ahead=False, stored=None, owner=None, media_root=None,
                  source=None, reach=None):  # subtitles.vtt's full signature (day 22: ``reach``)
        asked.append(source)
        return b"WEBVTT\n\n"

    monkeypatch.setattr(media_router.partial, "find", find)
    monkeypatch.setattr(media_router.subtitles, "vtt", vtt)
    assert authed.get(f"/api/media/{item['id']}/subtitles/e0.vtt", params={"at": 60}).status_code == 200
    assert authed.get(f"/api/media/{item['id']}/subtitles/e0.vtt").status_code == 200
    assert str(asked[0]).startswith("http://127.0.0.1:") and str(asked[1]).startswith("http://127.0.0.1:"), \
        "downloading files always route embedded subtitles through the gate, even without ?at="
    gate = partial.gate_for(authed.app.state.cs)  # type: ignore[attr-defined]
    assert not gate.reading("ab" * 20), "a subtitle read is not the picture being played"


# ----- 3. Play's availability wait


def test_a_held_availability_ask_answers_a_change_within_a_look_and_otherwise_at_its_deadline(monkeypatch):
    """T20-2: the access line's 1.10 s per poll was the hold (``wait=1.1``), not work: an unchanged answer is held to
    its deadline, and a change is answered within one cheap look (HOLD_POLL)."""
    from app import watch

    turn = {"at": float("inf")}  # when a download appears (qBittorrent lists it, and the answer says so)

    class Qbit:
        async def torrents(self):
            return [{"hash": "ab" * 20}] if time.monotonic() >= turn["at"] else []

    state = SimpleNamespace(qbit=Qbit())
    monkeypatch.setattr(partial, "gate_for", lambda state: SimpleNamespace(pieces=SimpleNamespace(
        fresh=lambda *a: asyncio.sleep(0), landed=lambda d: None)))

    async def answer():
        return {"local": [], "downloads": [], "downloads_error": None, "network": None,
                "indexing": time.monotonic() >= turn["at"]}

    async def run(after: float):
        since = watch.answer_version(await answer())
        began = time.monotonic()
        turn["at"] = began + after
        result = await watch.held_availability(state, answer, 1.1, since, account="a")
        return time.monotonic() - began, result

    held, result = asyncio.run(run(after=float("inf")))
    assert 1.05 <= held < 1.6 and result["indexing"] is False
    changed, result = asyncio.run(run(after=0.3))
    assert changed < 0.3 + watch.HOLD_POLL + 0.2 and result["indexing"] is True
