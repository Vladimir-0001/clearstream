"""Piece map hand-over and removal while an HTTP read or another map lookup is in flight."""

import asyncio
import logging
import threading
from types import SimpleNamespace

import httpx
import pytest

from app import partial
from app.qbit import QbitTorrentGone
from tests.same_bytes import same_bytes
from tests.test_engine_router import FakeOpening, NotingQbit, _router

HASH = "b3" * 20


def film(tmp_path, size=2 * partial.CHUNK):
    path = tmp_path / "opening.mkv"
    path.write_bytes(b"x" * size)
    return partial.PartialFile(HASH, 0, path, size, 0, size // 2)


@pytest.mark.anyio
@pytest.mark.parametrize("handover", [False, True])
async def test_recheck_holder_after_missing_map(tmp_path, monkeypatch, caplog, handover):
    """An old 404 can race a new engine listing, including after the first chunk of the HTTP body."""
    monkeypatch.setattr(partial, "PIECES_TTL", 0)
    caplog.set_level(logging.INFO, logger="app.partial")
    pf = film(tmp_path, 2 * partial.CHUNK if handover else 4096)
    opening = FakeOpening()
    calls = []

    class Moving(NotingQbit):
        async def handler(self, request):
            if not request.url.path.endswith("/pieceStates"):
                return super().handler(request)
            calls.append("qbit")
            if handover and len(calls) == 1:
                return httpx.Response(200, json=[2, 0])
            if handover:
                opening.row(HASH)
                opening.pieces[HASH] = [2, 2]
                await router.torrents()
                assert router.engine_for(HASH) is router.opening
            elif len(calls) == 2:
                assert gate.pieces.last(HASH) is None
                return httpx.Response(200, json=[2, 2])
            return httpx.Response(404)

    router = _router(Moving(), opening)
    gate = partial.Gate(partial.Pieces(router))
    if not handover:
        gate.pieces._cache[HASH] = (float("-inf"), [2, 2])
    try:
        async with httpx.AsyncClient() as client, client.stream("GET", await gate.url(pf)) as response:
            assert response.status_code == 200
            body = bytearray()
            try:
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
            except httpx.RemoteProtocolError:
                pass  # expose the precise byte count on a truncated response
        assert len(body) == pf.size
        same_bytes(body, pf.path)
        assert calls == ["qbit", "qbit"]
        assert opening.paths().count("pieceStates") == int(handover)
        assert "torrent removed" not in caplog.text
    finally:
        await gate.close()
        await router.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("during_disk_read", [False, True])
async def test_invalidation_revokes_the_rest_of_a_contiguous_run(tmp_path, monkeypatch, during_disk_read):
    pf = film(tmp_path)
    paused = asyncio.Event()
    resume = asyncio.Event()
    release_disk = threading.Event()
    loop = asyncio.get_running_loop()
    chunks = []
    read = partial._read_at
    calls = 0

    async def piece_states(_digest):
        nonlocal calls
        calls += 1
        if calls == 1:
            return [2, 2]
        raise QbitTorrentGone("pieceStates 404")

    class Writer:
        def write(self, data):
            chunks.append(data)

        async def drain(self):
            if not during_disk_read and len(chunks) == 1:
                paused.set()
                await resume.wait()

    def delayed(fh, position, size):
        if during_disk_read and position == partial.CHUNK:
            loop.call_soon_threadsafe(paused.set)
            assert release_disk.wait(5)
        return read(fh, position, size)

    monkeypatch.setattr(partial, "_read_at", delayed)
    gate = partial.Gate(partial.Pieces(SimpleNamespace(piece_states=piece_states)))
    task = asyncio.create_task(gate._stream(pf, 0, pf.size, Writer()))
    try:
        await asyncio.wait_for(paused.wait(), 5)
        with pytest.raises(QbitTorrentGone):
            await gate.pieces.fresh(HASH, max_age=0)
        assert gate.pieces.last(HASH) is None
        with pf.path.open("r+b") as f:
            f.seek(partial.CHUNK)
            f.write(bytes(partial.CHUNK))
    finally:
        release_disk.set()
        resume.set()
        await asyncio.wait_for(task, 5)
        await gate.close()
    assert sum(map(len, chunks)) == partial.CHUNK
    assert chunks[0] == b"x" * partial.CHUNK


@pytest.mark.anyio
async def test_queued_lookup_stays_serialized_across_refresh_404():
    refreshing, release_refresh = asyncio.Event(), asyncio.Event()
    delayed, release_delayed = asyncio.Event(), asyncio.Event()
    requests = []

    async def piece_states(_digest):
        requests.append(len(requests) + 1)
        if len(requests) == 1:
            refreshing.set()
            await release_refresh.wait()
        elif len(requests) == 2:
            delayed.set()
            await release_delayed.wait()
            return [2, 2]
        raise QbitTorrentGone("pieceStates 404")

    pieces = partial.Pieces(SimpleNamespace(piece_states=piece_states))
    pieces._cache[HASH] = (float("-inf"), [2, 0])
    refresh = asyncio.create_task(pieces.fresh(HASH))
    await asyncio.wait_for(refreshing.wait(), 5)
    older = asyncio.create_task(pieces.get(HASH, max_age=0))
    await asyncio.sleep(0)  # queue behind the refresh
    release_refresh.set()
    with pytest.raises(QbitTorrentGone):
        await refresh
    await asyncio.wait_for(delayed.wait(), 5)
    newer = asyncio.create_task(pieces.get(HASH, max_age=0))
    await asyncio.sleep(0)
    overlap = len(requests) > 2
    release_delayed.set()
    assert await older == [2, 2]
    with pytest.raises(QbitTorrentGone):
        await newer
    assert (overlap, pieces.last(HASH)) == (False, None)
    with pytest.raises(QbitTorrentGone):
        await pieces.get(HASH)
    assert requests == [1, 2, 3, 4]


@pytest.mark.anyio
@pytest.mark.parametrize("refresh", [False, True])
async def test_readd_fences_a_success_in_flight(refresh):
    async def piece_states(_digest):
        partial.forget(state, HASH)  # a new add during this map request invalidates the old copy
        return [2, 2]

    pieces = partial.Pieces(SimpleNamespace(piece_states=piece_states))
    gate = partial.Gate(pieces)
    state = SimpleNamespace(_partial_gate=gate)
    try:
        with pytest.raises(QbitTorrentGone):
            await (pieces.fresh(HASH) if refresh else pieces.get(HASH))
        assert pieces.last(HASH) is None
    finally:
        await gate.close()


@pytest.mark.anyio
async def test_readded_path_stops_the_old_reader(tmp_path, monkeypatch):
    """The new map verifies the new inode, never the hole in the old file descriptor."""
    monkeypatch.setattr(partial, "PIECES_TTL", 0)
    pf = film(tmp_path)
    first = b"x" * partial.CHUNK
    pf.path.write_bytes(first + bytes(partial.CHUNK))
    replacement = tmp_path / "replacement.mkv"
    replacement.write_bytes(first * 2)
    calls = 0
    body = bytearray()

    def readd():
        replacement.replace(pf.path)
        partial.forget(state, HASH)

    async def piece_states(_digest):
        nonlocal calls
        calls += 1
        if calls == 1:
            return [2, 0]
        if calls == 2:
            asyncio.get_running_loop().call_soon(readd)  # during the 404 backoff
            raise QbitTorrentGone("pieceStates 404")
        return [2, 2]

    class Writer:
        def write(self, data):
            body.extend(data)

        async def drain(self):
            pass

    gate = partial.Gate(partial.Pieces(SimpleNamespace(piece_states=piece_states)))
    state = SimpleNamespace(_partial_gate=gate)
    try:
        await gate._stream(pf, 0, pf.size, Writer())
    finally:
        await gate.close()
    assert calls == 3
    assert not replacement.exists()
    zeros = body.count(0)
    assert zeros == 0
    assert body == first
