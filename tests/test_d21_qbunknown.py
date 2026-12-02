"""Day 21, "a qBittorrent timeout is not a finished film" (docs/STREAMING.md "Day 21: a qBittorrent timeout").

At a host freeze a playback-info refresh took 11.37 s (qBittorrent's 10 s timeout) and answered as for a finished
film: ``_partial_source`` took qBittorrent's error for "not downloading". The player stopped holding at the edge,
stopped refreshing the download and called the copy damaged. Now:

1. playback-info says ``download_unknown`` when qBittorrent didn't answer, with ``downloading`` as last known for a
   file it last listed as downloading (``partial.recall``), never as finished.
2. /transcode, /hls and native VOD keep reading such a file through the gate (``_partial_source``) for
   ``partial.KNOWN_SECONDS``, never straight from disk with its missing pieces as zeros.
(The player's half is tests/d21_qbunknown.cjs.)
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from app import partial, transcode
from app.qbit import QbitUnavailable
from tests.test_transcode import mkv_client  # noqa: F401 - fixture

HASH = "e" * 40
NAME = "Show.S01E01.1080p.WEB.H264-GRP.mkv"


@pytest.fixture
def qbit(mkv_client, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    """The fixture film as a download qBittorrent lists (``world["progress"]``), or doesn't answer for
    (``world["down"]``). ``world["sources"]``: what each probe was told to read (a gate URL, or None: the disk)."""
    client, mid = mkv_client
    state = client.app.state.cs  # type: ignore[attr-defined]
    size = (Path(state.settings.downloads_dir) / NAME).stat().st_size
    world: dict[str, Any] = {"progress": 0.5, "down": False, "asks": 0, "sources": []}

    def answer() -> None:
        world["asks"] += 1
        if world["down"]:
            raise QbitUnavailable("qBittorrent didn't answer")

    async def torrents(category: str | None = None) -> list[dict[str, Any]]:
        answer()
        return [{"hash": HASH, "progress": world["progress"], "dlspeed": 4096, "save_path": "/downloads",
                 "content_path": f"/downloads/{NAME}"}]

    async def files(info_hash: str) -> list[dict[str, Any]]:
        answer()
        return [{"index": 0, "name": NAME, "size": size, "progress": world["progress"]}]

    async def properties(info_hash: str) -> dict[str, Any]:
        answer()
        return {"piece_size": 16384}

    async def piece_states(info_hash: str) -> list[int]:
        answer()
        return [partial.HAVE]

    real_probe = transcode.probe

    async def probe(path: Path, container_mime: str, *, hevc: bool = False, source: str | None = None,
                    key: str | None = None, stamp: tuple[int, float] | None = None, db: Any = None,
                    apple: bool = False, account: str | None = None) -> dict[str, Any]:
        world["sources"].append(source)
        return await real_probe(path, container_mime, hevc=hevc, stamp=stamp, db=db, apple=apple, account=account)

    for name, fake in (("torrents", torrents), ("files", files), ("properties", properties),
                       ("piece_states", piece_states)):
        monkeypatch.setattr(state.qbit, name, fake)
    monkeypatch.setattr(transcode, "probe", probe)

    def info() -> dict[str, Any]:
        got = client.get(f"/api/media/{mid}/playback-info")
        assert got.status_code == 200, got.text
        return got.json()

    return client, mid, state, world, info


def test_playback_info_while_qbittorrent_doesnt_answer_is_not_a_finished_film(qbit) -> None:
    """Fails before (the second answer had no ``downloading``, as for a finished film), passes after."""
    _client, _mid, _state, world, info = qbit
    first = info()
    assert first["downloading"]["fraction"] == 1.0 and first["mode"] == "remux" and "download_unknown" not in first
    world["down"] = True
    frozen = info()
    assert frozen.get("download_unknown") is True, "qBittorrent didn't answer: not known, not finished"
    assert frozen["mode"] == "remux", "still through ffmpeg and the gate"
    held = frozen["downloading"]
    assert held["fraction"] == first["downloading"]["fraction"], "as last known (the piece map read before)"
    assert held["playable_seconds"] == first["downloading"]["playable_seconds"]
    assert held["speed"] is None and held["arriving"] is None, "not known now"
    assert world["sources"][-1] is not None and world["sources"][-1].startswith("http://127.0.0.1:"), "the gate"
    world.update(down=False, progress=1.0)
    done = info()
    assert "downloading" not in done and "download_unknown" not in done, "an answer that knows: finished"


def test_a_file_never_seen_downloading_says_unknown_with_one_ask(qbit) -> None:
    """A server that has not yet seen the file (just started) and a qBittorrent that doesn't answer: unknown, not
    finished, and no second 10 s wait for ``still_downloading``. Fails before (no ``download_unknown``)."""
    _client, _mid, _state, world, info = qbit
    world["down"] = True
    got = info()
    assert got.get("download_unknown") is True and "downloading" not in got
    assert world["asks"] == 1, "one look at qBittorrent, not two"


def test_transcode_and_hls_keep_reading_a_downloading_file_through_the_gate(qbit, monkeypatch) -> None:
    """``_partial_source`` (/transcode, /hls, native VOD's ``source is None``): fails before (None on the error: the
    file read from disk as finished), passes after; forgotten after KNOWN_SECONDS and once qBittorrent says finished."""
    client, mid, state, world, info = qbit
    monkeypatch.setattr(transcode, "ffmpeg_args", lambda path, info, start, audio, **_k: [
        sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'fmp4')"])
    info()  # qBittorrent lists it downloading
    world["down"] = True
    world["sources"].clear()
    assert client.get(f"/api/media/{mid}/transcode").content == b"fmp4"
    assert world["sources"] and world["sources"][0] is not None, "/transcode reads the gate, not the disk"
    path = Path(state.settings.downloads_dir) / NAME
    assert partial.recall(state, path) is not None and partial.unanswered(state, path)
    # Past KNOWN_SECONDS without an answer the memory is too old to stand for the download.
    seen = state._partial_known[path]
    state._partial_known[path] = partial._Known(seen.at - partial.KNOWN_SECONDS - 1, seen.pf, True)
    assert partial.recall(state, path) is None
    # qBittorrent answers "finished": nothing is remembered, and a later failure reads the disk.
    world.update(down=False, progress=1.0)
    info()
    assert path not in state._partial_known
    world["down"] = True
    world["sources"].clear()
    client.get(f"/api/media/{mid}/transcode")
    assert world["sources"] == [None]


def test_a_finished_films_answer_is_unchanged_when_qbittorrent_is_fine(mkv_client) -> None:  # noqa: F811
    """The family's path: a film on disk (qBittorrent answers, nothing listed) has no new field."""
    client, mid = mkv_client
    body = client.get(f"/api/media/{mid}/playback-info").json()
    assert "downloading" not in body and "download_unknown" not in body and body["mode"] == "remux"

