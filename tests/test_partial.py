"""Playing a file while it downloads: piece arithmetic, the waiting byte-range gate, torrent lookup."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import httpx

from app.partial import HAVE, Gate, PartialFile, Pieces, contiguous, find, readiness

PIECE = 1024


class FakePieces:
    def __init__(self, count: int) -> None:
        self.states = [0] * count

    async def piece_states(self, _hash: str) -> list[int]:
        return list(self.states)


def partial_file(path: Path, size: int, offset: int = 0) -> PartialFile:
    return PartialFile("a" * 40, 0, path, size, offset, PIECE)


def test_contiguous_counts_bytes_up_to_the_first_missing_piece(tmp_path: Path) -> None:
    # The file starts 100 bytes into piece 0 (a previous file in the torrent ends there).
    pf = partial_file(tmp_path / "f.mkv", 5000, offset=100)
    pieces = [HAVE, HAVE, 0, HAVE, HAVE, HAVE]
    assert contiguous(pf, pieces, 0, pf.size) == 2 * PIECE - 100
    assert contiguous(pf, pieces, 2 * PIECE, pf.size) == 0  # inside the missing piece
    assert contiguous(pf, pieces, 3 * PIECE - 100, 4000) == 4000 - (3 * PIECE - 100)
    assert contiguous(pf, [HAVE] * 6, 0, pf.size) == pf.size


def test_readiness_needs_the_start_and_for_mp4_its_index(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("app.partial.READY_BYTES", 2 * PIECE)
    (tmp_path / "f.mkv").write_bytes(b"X" * (10 * PIECE))
    mkv = partial_file(tmp_path / "f.mkv", 10 * PIECE)
    head_only = [HAVE, HAVE, HAVE] + [0] * 7
    assert readiness(mkv, head_only)["ready"] is True
    assert readiness(mkv, head_only)["head_fraction"] == 0.3
    assert readiness(mkv, [HAVE] + [0] * 9)["ready"] is False

    # ftyp, then the media data, then the index spanning the last two (unaligned) pieces.
    size = 10 * PIECE
    moov_at = size - PIECE - 300
    boxes = (24).to_bytes(4, "big") + b"ftyp" + b"\0" * 16
    boxes += (moov_at - 24).to_bytes(4, "big") + b"mdat"
    path = tmp_path / "f.mp4"
    path.write_bytes(boxes + b"\0" * (moov_at - len(boxes)) + (size - moov_at).to_bytes(4, "big") + b"moov"
                     + b"\0" * (size - moov_at - 8))
    mp4 = partial_file(path, size)
    assert readiness(mp4, head_only)["ready"] is False  # index not here yet
    assert readiness(mp4, head_only[:-1] + [HAVE])["ready"] is False  # its first part is in piece 8
    assert readiness(mp4, head_only[:-2] + [HAVE, HAVE])["ready"] is True


def test_gate_serves_ranges_and_waits_for_missing_pieces(tmp_path: Path) -> None:
    data = bytes(range(256)) * 40  # 10 pieces
    path = tmp_path / "film.mkv"
    path.write_bytes(data)  # on disk in full; only the piece map decides what may be read
    fake = FakePieces(10)
    fake.states[:4] = [HAVE] * 4

    async def scenario() -> None:
        gate = Gate(Pieces(fake))
        url = await gate.url(partial_file(path, len(data)))
        async with httpx.AsyncClient() as client:
            head = await client.head(url)
            assert head.headers["accept-ranges"] == "bytes" and int(head.headers["content-length"]) == len(data)
            part = await client.get(url, headers={"Range": "bytes=100-1999"})
            assert part.status_code == 206 and part.content == data[100:2000]
            assert part.headers["content-range"] == f"bytes 100-1999/{len(data)}"

            async def read_all() -> bytes:
                return (await client.get(url, timeout=30)).content

            reader = asyncio.create_task(read_all())
            await asyncio.sleep(1.5)
            assert not reader.done()  # blocked at piece 4 instead of returning zeros or ending early
            fake.states[:] = [HAVE] * 10
            assert await asyncio.wait_for(reader, 10) == data
            missing = await client.get(url.rsplit("/", 1)[0] + "/unknown.mkv")
            assert missing.status_code == 404
        await gate.close()

    asyncio.run(scenario())


def test_find_maps_a_downloading_torrent_file_to_its_offset(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    target = downloads / "Show" / "S01E02.mkv"
    torrent = {"hash": "B" * 40, "progress": 0.3, "save_path": "/downloads", "content_path": "/downloads/Show"}

    class Qbit:
        async def torrents(self) -> list[dict[str, object]]:
            return [torrent, {"hash": "C" * 40, "progress": 1.0, "content_path": "/downloads/Done"}]

        async def files(self, _hash: str) -> list[dict[str, object]]:
            return [
                {"index": 1, "name": "Show/S01E02.mkv", "size": 7000, "progress": 0.1},
                {"index": 0, "name": "Show/S01E01.mkv", "size": 5000, "progress": 1},
            ]

        async def properties(self, _hash: str) -> dict[str, object]:
            return {"piece_size": PIECE}

    state = SimpleNamespace(settings=SimpleNamespace(downloads_dir=downloads, qbit_save_path="/downloads"), qbit=Qbit())
    found = asyncio.run(find(state, target))
    assert found is not None and (found.offset, found.size, found.index) == (5000, 7000, 1)
    assert found.info_hash == "b" * 40
    assert asyncio.run(find(state, downloads / "Show" / "S01E01.mkv")) is None  # that file is complete
    assert asyncio.run(find(state, downloads / "Done" / "x.mkv")) is None


def test_a_stuck_first_piece_gets_its_torrent_restarted(monkeypatch) -> None:
    monkeypatch.setattr("app.partial.STUCK_SECONDS", 0.2)
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    calls: list[str] = []

    class Qbit:
        def __init__(self) -> None:
            self.states = [HAVE, 1, 0, HAVE]

        async def piece_states(self, _hash: str) -> list[int]:
            return list(self.states)

        async def pause(self, hashes: list[str]) -> None:
            calls.append("stop")

        async def resume(self, hashes: list[str]) -> None:
            calls.append("start")

    async def scenario() -> None:
        qbit = Qbit()
        pieces = Pieces(qbit)
        await pieces.get("h")
        assert calls == []  # just noticed
        import time as _time

        pieces._cache.clear()
        pieces._first_gap["h"] = (1, _time.monotonic() - 1)  # stuck for a second
        await pieces.get("h")
        assert calls == ["stop", "start"]
        pieces._cache.clear()
        await pieces.get("h")
        assert calls == ["stop", "start"]  # not again within a minute
        qbit.states = [HAVE, HAVE, 0, HAVE]  # gap not requested (unwanted file): never nudged
        pieces._cache.clear()
        pieces._nudged.clear()
        await pieces.get("h")
        assert calls == ["stop", "start"]

    asyncio.run(scenario())


async def _no_sleep(_seconds: float) -> None:
    return None


def test_conversion_arguments_use_real_ffmpeg_options() -> None:
    from app.transcode import hls_args

    info = {"copy_video": False, "video": {"codec": "hevc", "height": 1080}, "audio": [{"codec": "aac", "channels": 2}]}
    args = hls_args("http://127.0.0.1:1/token.mkv", info, 0, 0, Path("/tmp/x"))
    assert args[args.index("-i") + 1] == "http://127.0.0.1:1/token.mkv"
    assert "-force_key_frames" in args  # ffmpeg rejects unknown options and plays nothing
    assert all(a in {"-force_key_frames", "-c:v", "-c:a"} or not a.startswith("-force") for a in args)


def test_play_picks_the_feature_for_a_film_and_the_current_episode_for_a_pack() -> None:
    from app.partial import pick_file

    skalvan = [  # the real Skälvan release: extras and a 1968 re-edit come first in the torrent
        {"index": 0, "name": "Extras/Bibliotheque diabolique.mkv", "size": 14_338_228, "progress": 1},
        {"index": 3, "name": "Extras/Witchcraft Through the Ages (1968).mkv", "size": 887_901_449, "progress": 0.27},
        {"index": 4, "name": "Skalvan (1922) (1080p BluRay x265 10bit Reelsmith).mkv", "size": 4_387_099_013, "progress": 0.48},
        {"index": 5, "name": "Skalvan.nfo", "size": 9_000, "progress": 1},
    ]
    assert pick_file(skalvan, film=True)["index"] == 4
    season = [
        {"index": 0, "name": "S01E01.mkv", "size": 900_000_000, "progress": 1},
        {"index": 1, "name": "S01E02-sample.mkv", "size": 20_000_000, "progress": 0},
        {"index": 2, "name": "S01E02.mkv", "size": 900_000_000, "progress": 0.4},
        {"index": 3, "name": "S01E03.mkv", "size": 900_000_000, "progress": 0},
    ]
    assert pick_file(season, film=False)["index"] == 2
