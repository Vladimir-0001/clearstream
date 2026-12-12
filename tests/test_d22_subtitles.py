"""Day 22, the player team (docs/STREAMING.md "Day 22: player", item 4): a subtitle window read through the
partial-file gate that stalls well short of how far the download reaches (a disk read stalled past two read
timeouts) is not the download's edge. Before, any read that stopped by the read timeout was cut there and said
``NOTE clearstream-edge X``, so the player said nothing past X and didn't ask there for up to EDGE_AGAIN, while the
film was on disk (docs/STREAMING.md "Day 21: review fixes", "Not done: a disk stall")."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app import partial, subtitles, transcode
from app.partial import HAVE, Gate, PartialFile, Pieces
from app.routers import media
from tests.test_d21_subtitles import _copy, _covers, _edge, _mkv, _stall_gate, _starts, _stored

needs_ffmpeg = pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    if not transcode.available():
        pytest.skip("real FFmpeg/ffprobe not installed")
    return _mkv(tmp_path_factory.mktemp("film"))


def _ask(src: Path, folder: Path, at: float, reach):
    """One ask at ``at`` through a gate that stops serving at half the file (a stall, or the edge), the window's read
    left to end by itself; then the answer of a second ask near where it stopped."""
    limit = src.stat().st_size // 2

    async def run():
        url, server = await _stall_gate(src, limit)
        try:
            await subtitles.vtt(src, "e0", folder / "cache", at=at, stored=_stored, source=url, reach=reach)
            window = subtitles._windows[next(reversed(subtitles._windows))][-1]
            await asyncio.wait({window.task}, timeout=10)
            near = await subtitles.vtt(src, "e0", folder / "cache", at=140.0, stored=_stored, source=url, reach=reach)
            return window, near
        finally:
            for task in list(subtitles._window_tasks):
                task.cancel()
            server.close()

    return asyncio.run(run())


@needs_ffmpeg
def test_a_read_that_stalls_well_before_the_downloads_reach_is_not_its_edge(film, tmp_path):
    """The download reaches 4:50 of the 5:00 film; the gate's read stalls at about 2:30 (the disk). No cut, no edge
    note: the window ends where its read got to, and the next ask past it reads again. Before: cut at 2:30 with the
    edge note, so the player said nothing past it."""
    window, near = _ask(_copy(film, tmp_path), tmp_path, 60.0, lambda: 290.0)
    assert window.done
    assert not window.cut, f"not the download's edge: it reaches 290 s, the read stopped at {window.end:.1f} s"
    assert _edge(near) is None, "no edge note"
    assert window.end < 200, f"the window ends where its read got to ({window.end:.1f})"
    assert b"Line at 135.5" in near, "the lines it read are there"
    assert not any(b > window.end + 0.01 for _a, b in _covers(near)), f"no cover past what was read: {_covers(near)}"


@needs_ffmpeg
def test_a_read_that_stops_at_the_downloads_reach_is_still_its_edge(film, tmp_path):
    """The family's path (day 21's U21-1): the download reaches about where the read stopped (within EDGE_ROOM), so it
    is the edge as before: cut, the edge note, every line up to it. ``reach`` not known (None, or a failing look): the
    day-21 rule, also the edge."""
    for i, reach in enumerate([lambda: 155.0, lambda: None, lambda: 1 / 0]):
        folder = tmp_path / str(i)
        folder.mkdir()
        window, near = _ask(_copy(film, folder), folder, 60.0, reach)
        assert window.cut, f"reach {i}: the download's edge"
        edge = _edge(near)
        assert edge is not None and 120 < edge < 180, edge
        assert all(start <= edge for start in _starts(near))


def test_the_routes_reach_is_playback_infos_playable_seconds_from_what_was_last_read(tmp_path, monkeypatch):
    """``media._subtitle_reach``: the film's length (the download's cached plan, kept under its gate key) times the
    downloaded share of its start (the gate's last piece map). No qBittorrent ask: the map and the file are what was
    last read. None while any of them isn't known."""
    path = tmp_path / "Film.mkv"
    path.write_bytes(b"\0" * 4096)
    pf = PartialFile("d" * 40, 0, path, 4096, 0, 1024)  # 4 pieces of 1 KiB

    class Qbit:
        async def piece_states(self, info_hash):  # every ask fails the test: the reach never asks
            raise AssertionError("asked qBittorrent")

    gate = Gate(Pieces(Qbit()))
    state = type("State", (), {"_partial_gate": gate})()
    known: dict[Path, PartialFile] = {}

    def recall(_state, path):  # partial.recall's full signature
        return known.get(path)

    monkeypatch.setattr(partial, "recall", recall)
    reach = media._subtitle_reach(state, path, "video/x-matroska")
    assert reach() is None, "not listed: not known"
    known[path] = pf
    assert reach() is None, "no piece map read yet"
    gate.pieces._cache[pf.info_hash] = (0.0, [HAVE, HAVE, 0, HAVE])  # the map as last read, however old
    assert reach() is None, "no plan yet (the length isn't known)"
    # transcode.probe keeps a download's plan under (gate key, 0, 0.0, mime, hevc).
    monkeypatch.setitem(transcode._probe_cache, (pf.key, 0, 0.0, "video/x-matroska", False), {"duration": 300.0})
    assert reach() == pytest.approx(150.0), "two of four pieces from the start: half of 5:00"
    gate.pieces._cache[pf.info_hash] = (0.0, [HAVE] * 4)
    assert reach() == pytest.approx(300.0), "it follows the map as it grows"


def test_the_route_gives_the_reach_only_with_the_gate(authed, monkeypatch):
    """The route hands ``vtt`` a reach together with the gate's URL (any embedded ask of a download), never otherwise."""
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    item = next(m for m in authed.get("/api/media").json()["items"] if m["rel_path"].endswith(".mp4"))
    asked: list[tuple[object, object]] = []

    async def find(state, path, torrents=None):  # partial.find's full signature
        return partial.PartialFile("ab" * 20, 0, path, path.stat().st_size, 0, 1 << 20)

    async def vtt(path, track, cache_root, at=None, ahead=False, stored=None, owner=None, media_root=None,
                  source=None, reach=None):
        asked.append((source, reach))
        return b"WEBVTT\n\n"

    monkeypatch.setattr(media.partial, "find", find)
    monkeypatch.setattr(media.subtitles, "vtt", vtt)
    assert authed.get(f"/api/media/{item['id']}/subtitles/e0.vtt", params={"at": 60}).status_code == 200
    assert authed.get(f"/api/media/{item['id']}/subtitles/e0.vtt").status_code == 200
    assert authed.get(f"/api/media/{item['id']}/subtitles/s0.vtt").status_code == 200
    (source, reach), (no_at_source, no_at_reach), (none, no_reach) = asked
    assert source and callable(reach)
    assert no_at_source and callable(no_at_reach)
    assert none is None and no_reach is None
