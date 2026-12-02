"""Day 29 P0 (docs/STREAMING.md "Day 29: a slow line starts through HLS"): playback-info's ``index_bytes``.

Owner: "if he presses play and it doesn't play now he thinks it's a platform problem". On a slow phone line a direct
MP4 showed a blank player while its index (the ``moov`` box: 4.1 MB at the library's median, the speed team's
moov.txt) downloaded: 14-18 s at 2.5 Mbit/s. playback-info now says how big that index is, so the player can start
through HLS on a slow line (app.js slowLine). The first test fails before (the answer had no ``index_bytes``); the
others test the new helper and wait, so they can't run before; test_a_remux_answers_without_it is a guard that passes
before too.
"""

from __future__ import annotations

import struct
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import transcode
from app.routers import media
from tests.test_transcode import MP4, _probe, mkv_client  # noqa: F401 - fixture


def _box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(body), kind) + body


def _mp4(moov: int, *, at_end: bool = False, large_mdat: bool = False) -> bytes:
    """An MP4's top-level boxes: ftyp, then moov (``moov`` bytes in all) before or after mdat."""
    index = _box(b"moov", b"\x00" * (moov - 8))
    mdat = (struct.pack(">I4sQ", 1, b"mdat", 16 + 4096) + b"\x00" * 4096) if large_mdat else _box(b"mdat", b"\x00" * 4096)
    head = _box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2avc1mp41")
    return head + (mdat + index if at_end else index + mdat)


@pytest.fixture
def mp4_client(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Path, int]:
    root = Path(authed.app.state.cs.settings.downloads_dir)  # type: ignore[attr-defined]
    film = root / "Big.Index.Film.2014.1080p.WEB.H264-GRP.mp4"
    film.write_bytes(_mp4(4_202_323))
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    monkeypatch.setattr(transcode, "available", lambda: True)
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _probe(MP4, audio=[("aac", 2)]))
    transcode._probe_cache.clear()
    mid = authed.get("/api/media", params={"q": "Big Index"}).json()["items"][0]["id"]
    return authed, film, mid


def test_a_direct_mp4s_answer_says_how_big_its_index_is(mp4_client: tuple[TestClient, Path, int]) -> None:
    client, _film, mid = mp4_client
    body = client.get(f"/api/media/{mid}/playback-info?play=1").json()
    assert body["mode"] == "direct"
    assert body["index_bytes"] == 4_202_323, "the moov box's size: what the browser downloads before a frame"


@pytest.mark.parametrize(("at_end", "large_mdat"), [(True, False), (True, True), (False, True)])
def test_the_index_is_found_at_the_end_and_past_a_64_bit_box(tmp_path: Path, at_end: bool, large_mdat: bool) -> None:
    film = tmp_path / "f.mp4"
    film.write_bytes(_mp4(70_000, at_end=at_end, large_mdat=large_mdat))
    assert media._index_bytes(film, film.stat().st_size) == 70_000


def test_no_index_is_claimed_for_a_file_that_isnt_boxes_or_has_none(tmp_path: Path) -> None:
    # Guard (of the new helper): nothing is guessed.
    webm, bare, gone = tmp_path / "f.webm", tmp_path / "bare.mp4", tmp_path / "gone.mp4"
    webm.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    bare.write_bytes(_box(b"ftyp", b"isom") + _box(b"mdat", b"\x00" * 64))
    assert media._index_bytes(webm, webm.stat().st_size) is None
    assert media._index_bytes(bare, bare.stat().st_size) is None
    assert media._index_bytes(gone, 0) is None


def test_a_remux_answers_without_it(mkv_client: tuple[TestClient, int]) -> None:  # noqa: F811
    # Guard (passes before too): only a direct answer carries it; a remux's first part is a few seconds of film.
    client, mid = mkv_client
    body = client.get(f"/api/media/{mid}/playback-info").json()
    assert body["mode"] == "remux" and "index_bytes" not in body


def test_a_slow_disk_answers_without_it(mp4_client: tuple[TestClient, Path, int],
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    # Guard (of the new wait): a read past INDEX_WAIT leaves it out rather than holding the answer.
    client, _film, mid = mp4_client
    stalled = threading.Event()  # a disk that never answers within the wait (released at the end)
    monkeypatch.setattr(media, "_index_bytes", lambda _path, _size: stalled.wait(30))
    try:
        body = client.get(f"/api/media/{mid}/playback-info").json()
    finally:
        stalled.set()
    assert body["mode"] == "direct" and "index_bytes" not in body


def test_a_box_size_past_what_a_seek_takes_still_plays(mp4_client: tuple[TestClient, Path, int]) -> None:
    """Review (merge desk): a 64-bit box size near 2**64 raised ValueError at the seek, and playback-info answered 500:
    the film didn't play at all. Fails before."""
    client, film, mid = mp4_client
    head = _box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2avc1mp41")
    film.write_bytes(head + struct.pack(">I4sQ", 1, b"mdat", 2**64 - 1) + b"\x00" * 4096)
    r = client.get(f"/api/media/{mid}/playback-info?play=1")
    assert r.status_code == 200, r.text
    assert r.json()["mode"] == "direct" and "index_bytes" not in r.json()
