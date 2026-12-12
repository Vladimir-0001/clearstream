"""P0 regression tests: metaDL empty content_path / piece_size <= 0 never hides unfinished downloads from Gate/HLS.

Reproduces the live production failure where a qBittorrent ``metaDL`` torrent with ``content_path=""`` resolved to
``downloads_dir`` via ``partial._container_path()``, matched every file in ``/downloads``, hit ``piece_size == -1``,
and returned ``None`` early from ``partial._find()`` — skipping every subsequent torrent (including 100% of
``opening_engine`` torrents appended by ``EngineRouter.torrents()``) and routing 6%-downloaded sparse files directly
into ``app.vod`` without ``partial.Gate``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import partial, transcode, vod
from app.routers import media

PIECE = 262_144


def test_container_path_rejects_empty_and_save_root(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    assert partial._container_path("", "", "/downloads", downloads) is None
    assert partial._container_path("", "/downloads", "/downloads", downloads) is None
    assert partial._container_path("/downloads", "", "/downloads", downloads) is None
    assert partial._container_path("/downloads", ".", "/downloads", downloads) is None
    assert partial._container_path("/downloads", "Film.mkv", "/downloads", downloads) == downloads / "Film.mkv"
    assert (
        partial._container_path("", "/downloads/Pack/S01E03.mkv", "/downloads", downloads)
        == downloads / "Pack" / "S01E03.mkv"
    )


@pytest.mark.parametrize(
    ("rel_path", "content_path", "file_name", "files"),
    [
        (
            "SingleFilm.mkv",
            "/downloads/SingleFilm.mkv",
            "SingleFilm.mkv",
            [{"index": 0, "name": "SingleFilm.mkv", "size": 2_000_000, "progress": 0.06, "piece_range": [0, 7]}],
        ),
        (
            "ShowPack/S01E03.mkv",
            "/downloads/ShowPack",
            "ShowPack/S01E03.mkv",
            [
                {"index": 0, "name": "ShowPack/S01E01.mkv", "size": 1_048_576, "progress": 1.0, "piece_range": [0, 3]},
                {"index": 1, "name": "ShowPack/S01E03.mkv", "size": 2_097_152, "progress": 0.07, "piece_range": [4, 11]},
            ],
        ),
    ],
)
def test_partial_find_skips_metadl_before_opening_engine_torrent(
    tmp_path: Path, rel_path: str, content_path: str, file_name: str, files: list[dict[str, Any]],
) -> None:
    downloads = tmp_path / "downloads"
    target = downloads / rel_path
    meta_empty = {
        "hash": "a" * 40, "name": "a" * 40, "state": "metaDL", "progress": 0.0,
        "save_path": "/downloads", "content_path": "",
    }
    meta_root = {
        "hash": "b" * 40, "name": "b" * 40, "state": "forcedMetaDL", "progress": 0.0,
        "save_path": "/downloads", "content_path": "/downloads",
    }
    opening = {
        "hash": "c" * 40, "name": Path(content_path).name, "state": "downloading", "progress": 0.065,
        "save_path": "/downloads", "content_path": content_path, "engine": "opening",
    }

    class Qbit:
        async def torrents(self) -> list[dict[str, Any]]:
            return [meta_empty, meta_root, opening]

        async def files(self, info_hash: str) -> list[dict[str, Any]]:
            if info_hash == opening["hash"]:
                return files
            return []

        async def properties(self, info_hash: str) -> dict[str, Any]:
            if info_hash == opening["hash"]:
                return {"piece_size": PIECE}
            return {"piece_size": -1}

    state = SimpleNamespace(settings=SimpleNamespace(downloads_dir=downloads, qbit_save_path="/downloads"), qbit=Qbit())
    pf = asyncio.run(partial.find(state, target))
    assert pf is not None, "metaDL torrent earlier in list must never hide an opening_engine download"
    assert pf.info_hash == opening["hash"]
    assert pf.path == target
    assert pf.piece_size == PIECE


def test_partial_find_continues_past_zero_piece_size_same_folder_torrent(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    target = downloads / "ShowPack" / "S01E03.mkv"
    stale_dup = {
        "hash": "d" * 40, "name": "ShowPack", "state": "stalledDL", "progress": 0.0,
        "save_path": "/downloads", "content_path": "/downloads/ShowPack",
    }
    opening = {
        "hash": "e" * 40, "name": "ShowPack", "state": "downloading", "progress": 0.08,
        "save_path": "/downloads", "content_path": "/downloads/ShowPack", "engine": "opening",
    }

    class Qbit:
        async def torrents(self) -> list[dict[str, Any]]:
            return [stale_dup, opening]

        async def files(self, info_hash: str) -> list[dict[str, Any]]:
            if info_hash == opening["hash"]:
                return [{"index": 0, "name": "ShowPack/S01E03.mkv", "size": 1_048_576, "progress": 0.08}]
            return []

        async def properties(self, info_hash: str) -> dict[str, Any]:
            return {"piece_size": PIECE} if info_hash == opening["hash"] else {"piece_size": 0}

    state = SimpleNamespace(settings=SimpleNamespace(downloads_dir=downloads, qbit_save_path="/downloads"), qbit=Qbit())
    pf = asyncio.run(partial.find(state, target))
    assert pf is not None
    assert pf.info_hash == opening["hash"]


@pytest.mark.parametrize(
    ("rel_path", "content_path", "file_name"),
    [
        ("FreshSingle.mkv", "/downloads/FreshSingle.mkv", "FreshSingle.mkv"),
        ("FreshPack/Episode03.mkv", "/downloads/FreshPack", "FreshPack/Episode03.mkv"),
    ],
)
def test_hls_native_vod_never_opens_app_vod_when_metadl_precedes_opening_engine(
    authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch,
    rel_path: str, content_path: str, file_name: str,
) -> None:
    state = authed.app.state.cs
    disk_file = media_root / rel_path
    disk_file.parent.mkdir(parents=True, exist_ok=True)
    disk_file.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 4096)
    assert state.indexer.index_file(0, disk_file)
    with state.db.connect() as conn:
        media_id = int(conn.execute("SELECT id FROM media WHERE rel_path = ?", (rel_path,)).fetchone()["id"])

    meta_empty = {
        "hash": "1" * 40, "name": "1" * 40, "state": "metaDL", "progress": 0.0,
        "save_path": state.settings.qbit_save_path, "content_path": "",
    }
    opening_hash = "2" * 40
    opening_row = {
        "hash": opening_hash, "name": Path(content_path).name, "state": "downloading", "progress": 0.065,
        "save_path": state.settings.qbit_save_path,
        "content_path": f"{state.settings.qbit_save_path.rstrip('/')}/{Path(content_path).name}",
        "engine": "opening",
    }

    async def fake_torrents(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        return [meta_empty, opening_row]

    async def fake_files(info_hash: str) -> list[dict[str, Any]]:
        if info_hash.lower() == opening_hash:
            return [{"index": 0, "name": file_name, "size": disk_file.stat().st_size, "progress": 0.065}]
        return []

    async def fake_properties(info_hash: str) -> dict[str, Any]:
        return {"piece_size": PIECE} if info_hash.lower() == opening_hash else {"piece_size": -1}

    monkeypatch.setattr(state.qbit, "torrents", fake_torrents)
    monkeypatch.setattr(state.qbit, "files", fake_files)
    monkeypatch.setattr(state.qbit, "properties", fake_properties)
    monkeypatch.setattr(transcode, "available", lambda: True)

    seen_sources: list[str | None] = []

    async def fake_probe(path: Path, mime: str, **kwargs: Any) -> dict[str, Any]:
        seen_sources.append(kwargs.get("source"))
        return {
            "mode": "remux", "copy_video": True, "duration": 1300.0,
            "video": {"codec": "h264", "width": 1280, "height": 720}, "audio": [], "convertible": True,
        }

    vod_called = False

    async def forbid_vod_start(*_a: Any, **_k: Any) -> Any:
        nonlocal vod_called
        vod_called = True
        raise AssertionError("app.vod.start must NEVER open an unfinished download on disk!")

    started: dict[str, Any] = {}

    async def fake_start_hls(path: Path, info: dict[str, Any], start: float, audio: int, cache_dir: Path,
                             mid: int, source: str | None, *_a: Any, **_k: Any) -> Any:
        started["source"] = source
        return SimpleNamespace(
            id="ev-test-session",
            playlist="/api/media/hls/ev-test-session/index.m3u8",
            start=0.0,
            encoding=False,
            process=SimpleNamespace(encoder="copy", audio_stage=None),
            replaced=[],
        )

    monkeypatch.setattr(transcode, "probe", fake_probe)
    monkeypatch.setattr(vod, "start", forbid_vod_start)
    monkeypatch.setattr(transcode, "start_hls", fake_start_hls)
    monkeypatch.setattr(media, "_resume_watched", lambda *_a, **_k: None)

    resp = authed.get(f"/api/media/{media_id}/hls?native_vod=true&start=0")
    assert resp.status_code == 200, resp.text
    assert not vod_called
    body = resp.json()
    assert body.get("timeline") != "vod"
    assert started.get("source") and str(started["source"]).startswith("http://127.0.0.1:")
    assert seen_sources and seen_sources[0] == started["source"]


def test_parked_pack_unfetched_episode_stays_partial_and_not_poisoned(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    ep1 = downloads / "SeasonPack" / "S01E01.mkv"
    ep2 = downloads / "SeasonPack" / "S01E02.mkv"
    pack_hash = "3" * 40
    pack = {
        "hash": pack_hash, "name": "SeasonPack", "state": "stalledUP", "progress": 1.0,
        "size": 1_048_576, "total_size": 3_145_728,
        "save_path": "/downloads", "content_path": "/downloads/SeasonPack",
    }

    class Qbit:
        async def torrents(self) -> list[dict[str, Any]]:
            return [pack]

        async def files(self, _hash: str) -> list[dict[str, Any]]:
            return [
                {"index": 0, "name": "SeasonPack/S01E01.mkv", "size": 1_048_576, "progress": 1.0, "piece_range": [0, 3]},
                {"index": 1, "name": "SeasonPack/S01E02.mkv", "size": 2_097_152, "progress": 0.0, "piece_range": [4, 11]},
            ]

        async def properties(self, _hash: str) -> dict[str, Any]:
            return {"piece_size": PIECE}

    state = SimpleNamespace(settings=SimpleNamespace(downloads_dir=downloads, qbit_save_path="/downloads"), qbit=Qbit())
    assert (pack_hash, "SeasonPack") in media._coming(state, [pack])
    assert asyncio.run(partial.find(state, ep1)) is None
    pf2 = asyncio.run(partial.find(state, ep2))
    assert pf2 is not None, "unfetched episode of a parked season pack must resolve to a PartialFile"
    assert pf2.info_hash == pack_hash and pf2.index == 1


@pytest.mark.anyio
async def test_partial_source_overrides_stale_finished_seen_when_recalled_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloads = tmp_path / "downloads"
    target = downloads / "ShowPack" / "S01E02.mkv"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"\x00" * 1024)
    row = {"id": 99, "root_index": 0, "kind": "video", "rel_path": "ShowPack/S01E02.mkv", "size": 1024, "mtime": 55.0}
    pf = partial.PartialFile("4" * 40, 1, target, 1024, 0, PIECE)

    class Qbit:
        async def torrents(self) -> list[dict[str, Any]]:
            return [{
                "hash": pf.info_hash, "name": "ShowPack", "state": "downloading", "progress": 0.1,
                "save_path": "/downloads", "content_path": "/downloads/ShowPack",
            }]

        async def files(self, _hash: str) -> list[dict[str, Any]]:
            return [{"index": 1, "name": "ShowPack/S01E02.mkv", "size": 1024, "progress": 0.1}]

        async def properties(self, _hash: str) -> dict[str, Any]:
            return {"piece_size": PIECE}

    state = SimpleNamespace(settings=SimpleNamespace(downloads_dir=downloads, qbit_save_path="/downloads"), qbit=Qbit())
    # First seen as partial (e.g. during availability / stream_option)
    assert await partial.find(state, target) is not None
    # Suppose something poisoned _finished_media with the same (size, mtime)
    media._finished_seen(state, row, keep=False)
    assert media._known_finished(state, row)

    source, key, found = await media._partial_source(state, target, row)
    try:
        assert source is not None and source.startswith("http://127.0.0.1:")
        assert key == pf.key and found is not None
        assert not media._known_finished(state, row), "stale _finished_media entry must be evicted"
    finally:
        await partial.gate_for(state).close()
