"""How much of a downloading film "Play now" waits for (docs/PLAY-NOW.md, "Streaming threshold"): the bytes the
container needs (an MKV's SeekHead targets, an AVI's index, an MP4's moov) plus START_SECONDS at the film's bitrate
once the gate's warm-up probe knows it, and never a broken start while a swarm is slow or stalled."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app import partial, transcode
from app.partial import HAVE, PartialFile, readiness, start_bytes

PIECE = 1024
KEY_HASH = "c" * 40


@pytest.fixture(autouse=True)
def _fresh_probe_store(monkeypatch):
    monkeypatch.setattr(transcode, "_partial_raw", transcode.OrderedDict())
    monkeypatch.setattr(transcode, "_partial_running", {})
    monkeypatch.setattr(transcode, "_probe_cache", transcode.OrderedDict())


@pytest.fixture(autouse=True)
def _patient_probe_wait(monkeypatch):
    # Day 8 (CI 3078, docs/SANDBOX.md "Known flaky tests"): an availability poll waits PROBE_WAIT (1 s) for the warm-up
    # probe it starts. These tests check what the probe's answer does, not that second: on a loaded runner the gate's
    # first read took longer, the poll answered first, and the test saw no probe yet. asyncio.wait returns as soon as
    # the probe ends, so the longer wait costs nothing on a quick host.
    monkeypatch.setattr(partial, "PROBE_WAIT", 60.0)


def _id(value: int) -> bytes:
    return value.to_bytes((value.bit_length() + 7) // 8, "big")


def _el(element: int, body: bytes) -> bytes:
    return _id(element) + (1 << 56 | len(body)).to_bytes(8, "big") + body  # 8-byte EBML size


def _seek(target: int, position: int) -> bytes:
    return _el(0x4DBB, _el(0x53AB, _id(target)) + _el(0x53AC, position.to_bytes(8, "big")))


def mkvmerge_like(path: Path, size: int, *, tags_at_end: bool = True) -> tuple[int, int]:
    """A Matroska file laid out the way mkvmerge writes releases: SeekHead, Info, Tracks, the clusters, then Cues
    and (``tags_at_end``) Tags last. Returns where the Cues and the Tags start."""
    info, tracks = _el(0x1549A966, b"\x2a\xd7\xb1\x83\x0f\x42\x40"), _el(0x1654AE6B, b"\xae\x80")
    cues_body, tags_body = b"\x00" * 2500, b"\x00" * 200
    entries = 4 if tags_at_end else 3
    seekhead_len = len(_el(0x114D9B74, _seek(0x1549A966, 0) * entries))
    ebml = _el(0x1A45DFA3, b"\x42\x82\x88matroska")
    origin = len(ebml) + 4 + 8  # Segment ID and its 8-byte size
    tail_len = len(_el(0x1C53BB6B, cues_body)) + (len(_el(0x1254C367, tags_body)) if tags_at_end else 0)
    front_len = seekhead_len + len(info) + len(tracks)
    cluster_body = size - origin - front_len - tail_len - 4 - 8
    cues_at = front_len + 4 + 8 + cluster_body  # within the segment
    seeks = _seek(0x1549A966, seekhead_len) + _seek(0x1654AE6B, seekhead_len + len(info)) + _seek(0x1C53BB6B, cues_at)
    if tags_at_end:
        seeks += _seek(0x1254C367, cues_at + len(_el(0x1C53BB6B, cues_body)))
    front = (ebml + _id(0x18538067) + (1 << 56 | (size - origin)).to_bytes(8, "big") + _el(0x114D9B74, seeks) + info
             + tracks + _id(0x1F43B675) + (1 << 56 | cluster_body).to_bytes(8, "big"))
    tail = _el(0x1C53BB6B, cues_body) + (_el(0x1254C367, tags_body) if tags_at_end else b"")
    with path.open("wb") as fh:  # sparse: the clusters in between are never read by these tests
        fh.write(front)
        fh.seek(size - len(tail))
        fh.write(tail)
    assert path.stat().st_size == size
    return origin + cues_at, origin + cues_at + len(_el(0x1C53BB6B, cues_body))


def _pf(path: Path, size: int) -> PartialFile:
    return PartialFile(KEY_HASH, 0, path, size, 0, PIECE)


def _have(count: int, *indexes: int, head: int = 0) -> list[int]:
    pieces = [0] * count
    for i in [*range(head), *indexes]:
        pieces[i] = HAVE
    return pieces


@pytest.fixture
def small_thresholds(monkeypatch):
    monkeypatch.setattr(partial, "READY_BYTES", 24 * PIECE)
    monkeypatch.setattr(partial, "MIN_START_BYTES", 8 * PIECE)
    monkeypatch.setattr(partial, "PROBE_START_BYTES", 6 * PIECE)


def test_an_mkvmerge_release_also_needs_its_tags_at_the_end_but_not_its_cues(tmp_path: Path, small_thresholds) -> None:
    size = 100 * PIECE
    cues_at, tags_at = mkvmerge_like(tmp_path / "film.mkv", size)
    pf = _pf(tmp_path / "film.mkv", size)
    assert pf.piece(cues_at) < pf.piece(tags_at) - 1
    # Before: 24 pieces of opening were "ready", and ffprobe then waited in the gate for the Tags until it timed out
    # (20 s) and the player said the file could not be read.
    head_only = _have(100, head=30)
    found = readiness(pf, head_only)
    assert found["index_ready"] is False and found["ready"] is False
    assert readiness(pf, _have(100, *range(pf.piece(tags_at), 100), head=30))["ready"] is True  # Cues still missing
    assert partial.mkv_ranges(pf, head_only) is None  # where the Tags end is not known before their header is here
    ranges = partial.mkv_ranges(pf, _have(100, head=100))
    assert ranges[-1] == (tags_at, size) and all(not a <= cues_at < b for a, b in ranges)


def test_an_mkv_whose_seekhead_points_only_at_the_front_needs_only_its_opening(tmp_path: Path,
                                                                                 small_thresholds) -> None:
    size = 100 * PIECE
    mkvmerge_like(tmp_path / "film.mkv", size, tags_at_end=False)  # eztv-style: Info, Tracks, Cues (Carnival too)
    pf = _pf(tmp_path / "film.mkv", size)
    assert readiness(pf, _have(100, head=24))["ready"] is True
    assert readiness(pf, _have(100, head=23))["ready"] is False
    # Not even the SeekHead has arrived: nothing can be said yet.
    assert partial.mkv_ranges(pf, _have(100)) is None


def test_an_avi_waits_for_its_index_after_the_media_data(tmp_path: Path, small_thresholds) -> None:
    size = 50 * PIECE
    hdrl = b"LIST" + (4 + 100).to_bytes(4, "little") + b"hdrl" + b"\0" * 100
    idx1 = 160
    movi_size = size - 12 - len(hdrl) - 8 - (8 + idx1)
    body = hdrl + b"LIST" + movi_size.to_bytes(4, "little") + b"movi" + b"\1" * (movi_size - 4)
    body += b"idx1" + idx1.to_bytes(4, "little") + b"\2" * idx1
    (tmp_path / "old.avi").write_bytes(b"RIFF" + (4 + len(body)).to_bytes(4, "little") + b"AVI " + body)
    pf = _pf(tmp_path / "old.avi", size)
    assert readiness(pf, _have(50, head=30))["ready"] is False
    assert readiness(pf, _have(50, 49, head=30))["ready"] is True
    assert partial.avi_ranges(pf, _have(50, 49, head=30)) == [(size - 8 - idx1, size)]


def _probed(pf: PartialFile, bits_per_second: float) -> None:
    transcode._partial_raw[pf.key] = {"format": {"duration": "3600", "bit_rate": str(int(bits_per_second))},
                                      "streams": [{"codec_type": "video"}]}


def test_the_opening_is_start_seconds_of_the_film_once_its_bitrate_is_known(tmp_path: Path) -> None:
    gib = 2**30
    pf = PartialFile(KEY_HASH, 0, tmp_path / "f.mkv", 2 * gib, 0, 2 * 2**20)
    assert start_bytes(pf) == partial.READY_BYTES  # not probed yet: the old cushion
    _probed(pf, 2.2e6)  # a 2 GB two-hour web release
    assert start_bytes(pf, speed=4 * 2**20) == partial.MIN_START_BYTES  # 15 s is 4 MB: the floor, 8 MB
    _probed(pf, 9e6)  # a 1080p Blu-ray encode
    assert start_bytes(pf, speed=4 * 2**20) == int(9e6 / 8 * partial.START_SECONDS)  # about 16 MB
    _probed(pf, 60e6)  # a 4K remux: 15 s would be 107 MB
    assert start_bytes(pf, speed=20 * 2**20) == partial.READY_BYTES
    # Slower than the film plays: keep the 24 MB cushion so the first minute does not stop at once.
    _probed(pf, 9e6)
    assert start_bytes(pf, speed=9e6 / 8) == partial.READY_BYTES
    # playback-info (no speed) never asks for more than the availability answer that offered Play.
    for speed in (0, 9e6 / 8, 4 * 2**20):
        assert start_bytes(pf) <= start_bytes(pf, speed=speed)


def _gate_state() -> tuple[SimpleNamespace, list[int]]:
    states: list[int] = []

    async def piece_states(_h: str) -> list[int]:
        return list(states)

    qbit = SimpleNamespace(piece_states=piece_states, pause=None, resume=None)
    return SimpleNamespace(qbit=qbit), states


def test_the_warm_up_probe_reads_through_the_gate_once_without_counting_as_playback(tmp_path: Path, monkeypatch,
                                                                                   small_thresholds) -> None:
    size = 100 * PIECE
    mkvmerge_like(tmp_path / "film.mkv", size)
    pf = _pf(tmp_path / "film.mkv", size)
    state, states = _gate_state()
    states.extend(_have(100, *range(97, 100), head=12))
    runs: list[tuple[int, set[int]]] = []
    gate = partial.gate_for(state)
    opened: list[object] = []
    gate.opened = opened.append

    def ffprobe(url: str) -> dict:
        got = httpx.get(url, headers={"Range": "bytes=0-1023"}, timeout=10)
        runs.append((len(got.content), gate.reading(KEY_HASH)))
        return {"format": {"duration": "60", "bit_rate": "2000"}, "streams": [{"codec_type": "video"}]}

    monkeypatch.setattr(transcode, "_run_ffprobe", ffprobe)
    monkeypatch.setattr(transcode, "available", lambda: True)

    async def scenario() -> None:
        found = await partial.opening(state, pf, speed=2**20)
        # 12 pieces: the probe ran in this poll; 15 s at 250 B/s is under the 8-piece floor, so that is the opening.
        assert found["ready"] is True and found["need_bytes"] == 8 * PIECE
        assert runs == [(1024, set())] and opened == []  # read through the gate, not counted as someone playing
        await partial.opening(state, pf, speed=2**20)
        info = await transcode.probe(pf.path, "video/x-matroska", hevc=True, source=await gate.url(pf), key=pf.key)
        assert info["duration"] == 60.0 and len(runs) == 1  # Play plans from the warm-up's answer
        await gate.close()

    asyncio.run(scenario())


def test_a_stalled_swarm_stays_waiting_and_holds_no_probe(tmp_path: Path, monkeypatch, small_thresholds) -> None:
    size = 100 * PIECE
    mkvmerge_like(tmp_path / "film.mkv", size)
    pf = _pf(tmp_path / "film.mkv", size)
    state, states = _gate_state()
    states.extend(_have(100, head=3))  # three pieces in, then nothing
    monkeypatch.setattr(transcode, "available", lambda: True)
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _u: pytest.fail("no probe before the header is there"))

    async def scenario() -> None:
        for _ in range(3):
            found = await partial.opening(state, pf, speed=0)
            assert found["ready"] is False and found["probe_ready"] is False
        assert partial.gate_for(state)._probing == {}

    asyncio.run(scenario())


def test_a_probe_that_fails_falls_back_to_the_old_cushion_and_is_retried_later(tmp_path: Path, monkeypatch,
                                                                              small_thresholds) -> None:
    size = 100 * PIECE
    mkvmerge_like(tmp_path / "film.mkv", size)
    pf = _pf(tmp_path / "film.mkv", size)
    state, states = _gate_state()
    states.extend(_have(100, *range(97, 100), head=12))
    runs: list[str] = []

    def broken(url: str) -> dict:
        runs.append(url)
        raise transcode.TranscodeUnavailable("Could not read this file's format")

    monkeypatch.setattr(transcode, "_run_ffprobe", broken)
    monkeypatch.setattr(transcode, "available", lambda: True)

    async def scenario() -> None:
        found = await partial.opening(state, pf, speed=4 * PIECE)
        assert found["ready"] is False and found["need_bytes"] == 24 * PIECE  # 12 of the old 24 pieces
        await partial.opening(state, pf, speed=4 * PIECE)
        assert len(runs) == 1  # not again for PROBE_RETRY
        gate = partial.gate_for(state)
        gate._probe_failed[pf.key] -= partial.PROBE_RETRY
        await partial.opening(state, pf, speed=4 * PIECE)
        assert len(runs) == 2
        states[:] = _have(100, *range(97, 100), head=24)
        gate.pieces._cache.clear()  # the next poll's fresh map
        assert (await partial.opening(state, pf, speed=4 * PIECE))["ready"] is True  # as before this change
        await gate.close()

    asyncio.run(scenario())


def test_one_ffprobe_answers_both_codec_variants_of_a_downloading_file(monkeypatch) -> None:
    runs: list[str] = []

    def ffprobe(url: str) -> dict:
        runs.append(url)
        return {"format": {"duration": "100"}, "streams": [
            {"codec_type": "video", "codec_name": "hevc", "pix_fmt": "yuv420p", "width": 1920, "height": 1080},
            {"codec_type": "audio", "codec_name": "aac", "channels": 2}]}

    monkeypatch.setattr(transcode, "_run_ffprobe", ffprobe)

    async def scenario() -> tuple[dict, dict]:
        plain = transcode.probe(Path("/x.mkv"), "video/x-matroska", source="http://127.0.0.1:1/t1.mkv", key="h:0")
        hevc = transcode.probe(Path("/x.mkv"), "video/x-matroska", hevc=True, source="http://127.0.0.1:1/t2.mkv",
                               key="h:0")
        return await asyncio.gather(plain, hevc)

    plain, hevc = asyncio.run(scenario())
    assert len(runs) == 1  # the second joined the first run
    assert plain["copy_video"] is False and hevc["copy_video"] is True


def test_failed_warm_up_probes_are_forgotten_after_probe_retry(tmp_path: Path, monkeypatch) -> None:
    # Day-1 review: _probe_failed kept one entry per downloading file ever probed, for the life of the process.
    async def fails(url: str, key: str) -> None:
        raise RuntimeError("opening not readable yet")

    monkeypatch.setattr(transcode, "probe_partial", fails)
    monkeypatch.setattr(transcode, "available", lambda: True)

    async def scenario() -> None:
        state, _states = _gate_state()
        gate = partial.gate_for(state)

        async def url(pf: PartialFile, *, playing: bool = True) -> str:
            return "http://127.0.0.1:1/x"

        gate.url = url  # type: ignore[method-assign]
        old = partial.time.monotonic() - 2 * partial.PROBE_RETRY
        gate._probe_failed.update({f"{'e' * 40}:{n}": old for n in range(200)})
        task = gate.warm(PartialFile(KEY_HASH, 0, tmp_path / "f.mkv", 10 * PIECE, 0, PIECE))
        assert task is not None
        await task
        assert list(gate._probe_failed) == [f"{KEY_HASH}:0"], "before the fix: 201 entries"

    asyncio.run(scenario())


def test_readers_waiting_on_one_torrent_share_one_piece_map_call(tmp_path: Path) -> None:
    # Day-1 review follow-up (a): a reader waiting on a missing piece asks for a map at most WAIT_POLL old. Several
    # readers of one torrent share the gate's per-torrent cache, so qBittorrent is asked about 1/WAIT_POLL times a
    # second for the torrent, not that often per reader.
    calls: list[float] = []

    async def piece_states(_h: str) -> list[int]:
        calls.append(partial.time.monotonic())
        await asyncio.sleep(0.01)
        return [0] * 4

    async def scenario() -> None:
        pieces = partial.Pieces(SimpleNamespace(piece_states=piece_states))

        async def reader() -> None:
            for _ in range(8):  # two seconds of waiting, as _stream polls
                await pieces.get(KEY_HASH, 0, partial.WAIT_POLL)
                await asyncio.sleep(partial.WAIT_POLL)

        await asyncio.gather(*(reader() for _ in range(5)))

    asyncio.run(scenario())
    assert len(calls) <= 10, f"{len(calls)} calls for five readers over two seconds (one per reader would be 40)"


def test_a_second_seekhead_listing_every_cluster_and_the_tags_still_counts(tmp_path: Path) -> None:
    """The merge desk's review of the fuzzer's fix: mkvmerge --clusters-in-meta-seek writes a second SeekHead at the
    end listing every cluster (~42 bytes an entry here, 5,000 clusters ≈ 210 KB) and the Tags. A 64 KiB cap skipped it,
    so neither it nor the Tags it lists were in readiness, and ffprobe stalled at the gate for them."""
    size = 400 * PIECE
    info, tracks = _el(0x1549A966, b"\x2a\xd7\xb1\x83\x0f\x42\x40"), _el(0x1654AE6B, b"\xae\x80")
    tags = _el(0x1254C367, b"\x00" * 200)
    ebml = _el(0x1A45DFA3, b"\x42\x82\x88matroska")
    origin = len(ebml) + 4 + 8
    front_seek_len = len(_el(0x114D9B74, _seek(0x1549A966, 0) * 3))
    front_len = front_seek_len + len(info) + len(tracks)
    second_len = len(_el(0x114D9B74, _seek(0x1F43B675, 0) * 5000 + _seek(0x1254C367, 0)))
    assert second_len > partial.HEADER_SCAN  # the old cap's case
    tail_len = len(tags) + second_len
    cluster_body = size - origin - front_len - tail_len - 4 - 8
    tags_at = front_len + 4 + 8 + cluster_body  # within the segment
    second_at = tags_at + len(tags)
    second = _el(0x114D9B74, _seek(0x1F43B675, front_len) * 5000 + _seek(0x1254C367, tags_at))
    seeks = (_seek(0x1549A966, front_seek_len) + _seek(0x1654AE6B, front_seek_len + len(info))
             + _seek(0x114D9B74, second_at))
    front = (ebml + _id(0x18538067) + (1 << 56 | (size - origin)).to_bytes(8, "big") + _el(0x114D9B74, seeks) + info
             + tracks + _id(0x1F43B675) + (1 << 56 | cluster_body).to_bytes(8, "big"))
    path = tmp_path / "film.mkv"
    with path.open("wb") as fh:
        fh.write(front)
        fh.seek(size - tail_len)
        fh.write(tags + second)
    pf = _pf(path, size)
    ranges = partial.mkv_ranges(pf, _have(400, head=400))
    assert (origin + second_at, size) in ranges  # the second SeekHead, read whole
    assert any(a == origin + tags_at for a, _ in ranges)  # and the Tags it lists
