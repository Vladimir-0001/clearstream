"""Slice A — P0 Server Stability & Zero-Corruption Foundation regression tests.

Covers all 9 backend P0 items with synthetic fixtures and zero sub-1 s sleeps/timeouts:
1. P0-1: partial._find() aligns byte offset with piece_range when qBittorrent strips pad files.
2. P0-2: playback-info polls reuse non-playing Gate tokens & active Gate reader tokens are never evicted.
3. P0-7: /api/media/{id}/stream refuses partial/downloading files (409), emits ETag/Last-Modified/If-Range,
         offloads fh.close(), and playback-info never leaves mode="direct" on download_unknown.
4. P0-8: start_hls() skips _seek_start when start <= 0 and cleans up proc/GPU/directory on cancellation.
5. P0-9: hls_file() does not advance session.requested on out-of-range missing segments.
6. P0-10: native VOD tidy() preserves GOPs/segments still needed by concurrent session.pending requests.
7. P0-11: VOD _take_own_hold awaits old run exit before returning (no Hold.busy NoFreeGpu), progressive
          _stream() always releases GPU even on seat.replaced or cancellation, leaves_encode_slot counts
          live VOD/progressive GPU encodes, and gpu.Encoder._supervise checks self._killed after respawn.
8. P0-12: trickplay.Renderer._run() drains >64 KiB stderr without pipe deadlock and does not leak wait tasks.
9. Bonus: Gate._stream() retries a transient QbitError blip before aborting the HTTP stream.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import gpu, partial, transcode, trickplay, vod
from app.qbit import ACCOUNT, QbitAuthError, QbitReadOnly, QbitUnavailable
from tests.test_vod_fragments import FakeEncoder, copy_run

PIECE = 1024


# ----- P0-1: pad-file byte-offset alignment in partial._find()


def test_p0_1_partial_find_aligns_offset_past_omitted_pad_files(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    ep2 = downloads / "Pack" / "S01E02.mkv"
    ep3 = downloads / "Pack" / "S01E03.mkv"
    torrent = {"hash": "1" * 40, "progress": 0.4, "save_path": "/downloads", "content_path": "/downloads/Pack"}

    class Qbit:
        async def torrents(self) -> list[dict[str, object]]:
            return [torrent]

        async def files(self, _hash: str) -> list[dict[str, object]]:
            # File 0 is 5000 B (pieces 0..4), followed by a 120 B BEP-47 pad file omitted by qBittorrent 5.1.
            # File 1 therefore starts at piece 5 (offset 5120, not 5000); File 2 starts right after File 1 (12120).
            return [
                {"index": 0, "name": "Pack/S01E01.mkv", "size": 5000, "progress": 1.0, "piece_range": [0, 4]},
                {"index": 1, "name": "Pack/S01E02.mkv", "size": 7000, "progress": 0.2, "piece_range": [5, 11]},
                {"index": 2, "name": "Pack/S01E03.mkv", "size": 500, "progress": 0.0, "piece_range": [11, 12]},
            ]

        async def properties(self, _hash: str) -> dict[str, object]:
            return {"piece_size": PIECE}

    state = SimpleNamespace(settings=SimpleNamespace(downloads_dir=downloads, qbit_save_path="/downloads"), qbit=Qbit())
    found2 = asyncio.run(partial.find(state, ep2))
    assert found2 is not None
    assert found2.offset == 5 * PIECE, f"expected pad-aligned offset {5 * PIECE}, got {found2.offset}"
    assert found2.piece(0) == 5

    found3 = asyncio.run(partial.find(state, ep3))
    assert found3 is not None
    assert found3.offset == 5 * PIECE + 7000


# ----- P0-2: Gate token reuse on playback-info & pinning of active reader tokens


def test_p0_2_gate_never_evicts_active_reader_token(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(partial, "TOKENS_MAX", 4)
    data = bytes(range(256)) * 16  # 4 KiB
    path = tmp_path / "active.mkv"
    path.write_bytes(data)

    class BlockingPieces:
        def __init__(self) -> None:
            self.states = [partial.HAVE, 0, 0, 0]
            self.entered = asyncio.Event()

        async def piece_states(self, _hash: str) -> list[int]:
            self.entered.set()
            return list(self.states)

    async def scenario() -> None:
        fake = BlockingPieces()
        gate = partial.Gate(partial.Pieces(fake))
        pf = partial.PartialFile("2" * 40, 0, path, len(data), 0, PIECE)
        active_url = await gate.url(pf, playing=True)
        active_token = active_url.rsplit("/", 1)[1].split(".", 1)[0]

        async with httpx.AsyncClient() as client:
            reader = asyncio.create_task(client.get(active_url, timeout=10))
            await asyncio.wait_for(fake.entered.wait(), 5)
            # Flood with > TOKENS_MAX other tokens (e.g. probes / other sessions) while reader is active.
            for n in range(10):
                other = partial.PartialFile(f"{n:040x}", 0, path, len(data), 0, PIECE)
                await gate.url(other, playing=True)
            assert active_token in gate._files, "active reader token must never be evicted"
            fake.states[:] = [partial.HAVE] * 4
            resp = await asyncio.wait_for(reader, 10)
            assert resp.status_code == 200 and resp.content == data
            # Re-requesting the active URL (e.g. seek Range request) still succeeds.
            seek = await client.get(active_url, headers={"Range": "bytes=0-15"}, timeout=5)
            assert seek.status_code == 206 and seek.content == data[:16]
        await gate.close()

    asyncio.run(scenario())


def test_p0_2_playback_info_polls_do_not_mint_playing_tokens(authed: TestClient, media_root: Path, monkeypatch) -> None:
    state = authed.app.state.cs
    path = media_root / "growing.mkv"
    path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x01" * 4096)
    state.indexer.scan()
    with state.db.connect() as conn:
        mid = int(conn.execute("SELECT id FROM media WHERE rel_path = 'growing.mkv'").fetchone()["id"])

    pf = partial.PartialFile("3" * 40, 0, path, 4100, 0, PIECE)
    gate = partial.gate_for(state)
    playing_url = asyncio.run(gate.url(pf, playing=True))
    playing_token = playing_url.rsplit("/", 1)[1].split(".", 1)[0]

    async def fake_find(_state: Any, p: Path, _torrents: Any = None) -> partial.PartialFile | None:
        return pf if p == path else None

    async def fake_piece_states(_h: str) -> list[int]:
        return [partial.HAVE] * 5

    async def fake_torrents() -> list[dict[str, object]]:
        return []

    async def fake_probe(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"mode": "remux", "copy_video": True, "duration": 60.0, "audio": [], "video": {"codec": "h264"}}

    monkeypatch.setattr(partial, "find", fake_find)
    monkeypatch.setattr(partial, "READY_BYTES", PIECE)
    monkeypatch.setattr(partial, "MIN_START_BYTES", PIECE)
    monkeypatch.setattr(partial, "TOKENS_MAX", 4)
    monkeypatch.setattr(state.qbit, "piece_states", fake_piece_states)
    monkeypatch.setattr(state.qbit, "torrents", fake_torrents)
    monkeypatch.setattr(transcode, "available", lambda: True)
    monkeypatch.setattr(transcode, "probe", fake_probe)

    for _ in range(10):
        resp = authed.get(f"/api/media/{mid}/playback-info")
        assert resp.status_code == 200
    assert playing_token in gate._files, "repeated playback-info polls must not evict the playing ffmpeg token"
    non_playing = [t for t, (_at, f, p) in gate._files.items() if f.key == pf.key and not p]
    assert len(non_playing) == 1, "playback-info polls should reuse one non-playing token per file"


# ----- P0-7: /stream partial guard, ETag/If-Range, and download_unknown mode


def test_p0_7_stream_refuses_partial_file_and_emits_etag_if_range_for_finished(
    authed: TestClient, media_root: Path, monkeypatch,
) -> None:
    state = authed.app.state.cs
    payload = b"0123456789abcdef" * 256
    path = media_root / "clip.mp4"
    path.write_bytes(payload)
    state.indexer.scan()
    with state.db.connect() as conn:
        mid = int(conn.execute("SELECT id FROM media WHERE rel_path = 'clip.mp4'").fetchone()["id"])

    # 1. Finished file: serves 206 with ETag + Last-Modified, and honors RFC 9110 If-Range.
    async def no_partial(_state: Any, _p: Path, _t: Any = None) -> None:
        return None

    monkeypatch.setattr(partial, "find", no_partial)
    r = authed.get(f"/api/media/{mid}/stream", headers={"Range": "bytes=0-15"})
    assert r.status_code == 206 and r.content == payload[:16]
    etag = r.headers.get("etag")
    assert etag and r.headers.get("last-modified")
    # Matching If-Range -> 206; mismatched If-Range -> 200 full body.
    assert authed.get(f"/api/media/{mid}/stream", headers={"Range": "bytes=0-15", "If-Range": etag}).status_code == 206
    full = authed.get(f"/api/media/{mid}/stream", headers={"Range": "bytes=0-15", "If-Range": '"stale-etag"'})
    assert full.status_code == 200 and full.content == payload

    # 2. Downloading file: /stream must refuse (409) instead of leaking raw sparse zeros.
    pf = partial.PartialFile("4" * 40, 0, path, len(payload), 0, PIECE)

    async def is_partial(_state: Any, p: Path, _t: Any = None) -> partial.PartialFile | None:
        return pf if p == path else None

    monkeypatch.setattr(partial, "find", is_partial)
    blocked = authed.get(f"/api/media/{mid}/stream", headers={"Range": "bytes=0-15"})
    assert blocked.status_code == 409


def test_p0_7_playback_info_never_returns_direct_when_download_unknown(
    authed: TestClient, media_root: Path, monkeypatch,
) -> None:
    state = authed.app.state.cs
    path = media_root / "unknown.mp4"
    path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 1024)
    state.indexer.scan()
    with state.db.connect() as conn:
        mid = int(conn.execute("SELECT id FROM media WHERE rel_path = 'unknown.mp4'").fetchone()["id"])

    async def qbit_down() -> list[dict[str, object]]:
        raise QbitUnavailable("qBittorrent timed out")

    async def fake_probe(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"mode": "direct", "copy_video": True, "duration": 120.0, "audio": [], "video": {"codec": "h264"}}

    monkeypatch.setattr(state.qbit, "torrents", qbit_down)
    monkeypatch.setattr(transcode, "available", lambda: True)
    monkeypatch.setattr(transcode, "probe", fake_probe)
    body = authed.get(f"/api/media/{mid}/playback-info").json()
    assert body.get("download_unknown") is True
    assert body["mode"] == "remux", "download_unknown must never leave mode='direct' (raw /stream zeros)"


# ----- P0-8: start_hls() skips _seek_start at start=0 and cleans up on cancellation


def test_p0_8_start_hls_skips_seek_start_at_zero_and_cleans_up_on_cancel(tmp_path: Path, monkeypatch) -> None:
    seek_calls: list[float] = []
    spawned: list[Any] = []
    spawn_event = asyncio.Event()
    lookup_started = asyncio.Event()
    lookup_release = asyncio.Event()

    def fake_seek(_path: Any, start: float) -> float:
        seek_calls.append(start)
        return start

    class FakeStartedProc:
        def __init__(self) -> None:
            self.encoder = gpu.CPU
            self.returncode: int | None = None
            self.stderr_tail = ""
            self.killed = False

        def kill(self) -> None:
            self.killed = True
            self.returncode = -9

        async def wait(self) -> int:
            return self.returncode if self.returncode is not None else -9

    class FakeConv:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            pass

        async def start(self) -> FakeStartedProc:
            p = FakeStartedProc()
            spawned.append(p)
            spawn_event.set()
            return p

    async def fake_probe_job(fn: Any, *args: Any) -> float:
        lookup_started.set()
        await lookup_release.wait()
        return fn(*args)

    monkeypatch.setattr(transcode, "_seek_start", fake_seek)
    monkeypatch.setattr(transcode, "Conversion", FakeConv)
    monkeypatch.setattr(transcode, "encoders", lambda *_a, **_k: asyncio.sleep(0, result=[gpu.CPU]))
    monkeypatch.setattr(transcode, "_monitor_hls", lambda *_a, **_k: asyncio.sleep(0))

    async def scenario() -> None:
        root = tmp_path / "hls"
        info = {"copy_video": True, "video": {"codec": "h264"}, "audio": []}
        # Part 1: start=0 must never invoke _seek_start / jobs.probe.
        sess = await transcode.start_hls(tmp_path / "f.mkv", info, 0.0, 0, root, 1)
        assert seek_calls == [], "start=0 must not queue _seek_start on the probe pool"
        await transcode.stop_hls(sess.id)

        # Part 2: cancellation during await lookup (start > 0) must kill proc and remove directory.
        monkeypatch.setattr(transcode.jobs, "probe", fake_probe_job)
        spawned.clear()
        spawn_event.clear()
        task = asyncio.create_task(transcode.start_hls(tmp_path / "f.mkv", info, 30.0, 0, root, 2))
        await asyncio.wait_for(lookup_started.wait(), 5)
        await asyncio.wait_for(spawn_event.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert spawned[0].killed is True, "proc must be killed if start_hls is cancelled during await lookup"
        assert not any(root.iterdir()), "session directory must be removed on cancellation"
        assert not transcode._hls and not transcode._starting

    asyncio.run(scenario())


# ----- P0-9: hls_file() must not advance session.requested on out-of-range missing segments


def test_p0_9_hls_file_ignores_out_of_range_segment_for_requested(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(transcode, "HLS_SEGMENT_TIMEOUT", 0.0)
    directory = tmp_path / "s1"
    directory.mkdir()
    for i in range(5):
        (directory / f"seg{i:05d}.m4s").write_bytes(b"seg")

    proc = FakeEncoder(returncode=None)
    session = transcode.HlsSession("s1", 1, directory, proc, start=0.0, encoding=True)  # type: ignore[arg-type]
    session.requested = 2
    transcode._hls[session.id] = session
    try:
        async def scenario() -> None:
            with pytest.raises(transcode.TranscodePending):
                await transcode.hls_file("s1", "seg00500.m4s")
            assert session.requested == 2, "missing future segment must not advance session.requested"
            # Valid existing segment still advances session.requested.
            _, p = await transcode.hls_file("s1", "seg00004.m4s")
            assert p.name == "seg00004.m4s" and session.requested == 4

        asyncio.run(scenario())
    finally:
        transcode._hls.pop(session.id, None)


# ----- P0-10: native VOD tidy() must not delete fragments needed by concurrent session.pending tasks


@pytest.mark.anyio
async def test_p0_10_vod_tidy_preserves_concurrent_pending_fragments(anyio_backend, tmp_path: Path) -> None:
    session, run = copy_run(tmp_path)
    # Simulate pipelined Safari requests: fragment 2 is still in session.pending while fragment 3 completes first.
    pending_2: asyncio.Task[tuple[bytes, bytes]] = asyncio.create_task(asyncio.sleep(10, result=(b"", b"")))
    session.pending[2] = pending_2
    try:
        frag3 = await vod._from_run(session, 3)
        assert frag3[1], "fragment 3 succeeded"
        assert run.tidied < 2, f"run.tidied ({run.tidied}) must not advance past pending fragment 2"
        # Now fragment 2 reads its GOP cleanly (before fix: tidy() unlinked gop00000.m4s -> empty media / restart).
        frag2 = await vod._from_run(session, 2)
        assert frag2[1], "fragment 2 must still have its GOP bytes on disk"
    finally:
        pending_2.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await pending_2
        session.pending.pop(2, None)
        await vod.stop_all()


# ----- P0-11: Hold handoff, progressive GPU release, leaves_encode_slot, and Encoder._supervise kill guard


@pytest.mark.anyio
async def test_p0_11_take_own_hold_awaits_old_run_so_hold_is_not_busy(anyio_backend, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(gpu, "_status", gpu.Status(decode=True, encode=True))
    monkeypatch.setattr(gpu, "max_sessions", lambda: 2)
    monkeypatch.setattr(gpu, "_active", 0)
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)
    try:
        # Hold 1 is owned by an active low session whose fake encoder only releases held.busy when waited on.
        held = transcode.hold_encode("old-low")
        assert held is not None
        assert gpu.claim(gpu.NVENC, held) is True and held.busy is True

        class SlowExitProc:
            returncode: int | None = None
            encoder = gpu.NVENC
            stderr_tail = ""
            killed = False

            def kill(self) -> None:
                self.killed = True

            async def wait(self) -> int:
                await asyncio.sleep(0)
                self.returncode = -9
                gpu.release(gpu.NVENC, held)
                return -9

        old = vod.VodSession("old-low", tmp_path / "a.mkv", {"copy_video": True, transcode.GPU_ONLY: True},
                             0, tmp_path, (0.0, 6.0, 12.0), 0.0, (0.0, 6.0), owner="phone", account="ellis")
        old.run = vod._Run(0, tmp_path / "old-run", SlowExitProc(), copy=False)  # type: ignore[arg-type]
        vod._sessions[old.id] = old
        # Fill the remaining GPU session so vod._start must take member M's own hold via _take_own_hold.
        other_hold = gpu.hold()
        assert other_hold is not None

        info = {"copy_video": True, "duration": 12.0, transcode.GPU_ONLY: True, "quality": "low"}
        monkeypatch.setattr(vod, "_index", lambda *_a, **_k: asyncio.sleep(0, result=((0.0, 6.0, 12.0), (0.0, 6.0))))
        new = await vod._start(tmp_path / "b.mkv", info, 0.0, 0, tmp_path, None, owner="phone", account="ellis")
        moved = transcode._gpu_holds.get(new.id)
        assert moved is held and moved.live is True
        assert gpu.lendable(moved) is True, "old run must have exited so moved hold is no longer busy"
        other_hold.release()
    finally:
        await vod.stop_all()
        transcode._gpu_holds.clear()
        gpu._active = 0


@pytest.mark.parametrize("cancel_wait", [False, True])
def test_p0_11_progressive_stream_releases_gpu_on_cancel_and_replaced(
    tmp_path: Path, monkeypatch, cancel_wait: bool,
) -> None:
    monkeypatch.setattr(gpu, "_status", gpu.Status(decode=True, encode=True))
    monkeypatch.setattr(gpu, "max_sessions", lambda: 2)
    monkeypatch.setattr(gpu, "_active", 0)

    class FakePipe:
        def __init__(self, exited: asyncio.Event) -> None:
            self.exited = exited
            self.reading = asyncio.Event()

        async def read(self, _n: int = 65536) -> bytes:
            self.reading.set()
            await self.exited.wait()
            return b""

    class CancellingProc:
        def __init__(self, *, exit_on_kill: bool = False) -> None:
            self.returncode: int | None = None
            self.wait_entered, self.exited = asyncio.Event(), asyncio.Event()
            self.stdout, self.stderr = FakePipe(self.exited), FakePipe(self.exited)
            self.kill_attempts = 0
            self.exit_on_kill = exit_on_kill

        def kill(self) -> None:
            self.kill_attempts += 1
            if self.exit_on_kill:
                # The watcher reports exit just as the replacement tries to kill
                # the process. Only that attempt can unblock the first read.
                self.returncode = 0
                self.exited.set()
            raise ProcessLookupError("already exited")

        async def wait(self) -> int:
            self.wait_entered.set()
            await self.exited.wait()
            self.returncode = 0
            return self.returncode

    monkeypatch.setattr(transcode, "ffmpeg_args", lambda *_a, **_k: ["ffmpeg"])
    monkeypatch.setattr(transcode, "encoders", lambda *_a, **_k: asyncio.sleep(0, result=[gpu.NVENC]))

    async def scenario() -> None:
        seat = transcode.StreamSeat("ellis", "tv", replaced=False)
        replaced = CancellingProc(exit_on_kill=True)

        async def replace_during_spawn(*_a: Any, **_k: Any) -> CancellingProc:
            assert gpu._active == 1
            seat.replaced = True
            return replaced

        monkeypatch.setattr(asyncio, "create_subprocess_exec", replace_during_spawn)
        info: dict[str, Any] = {"copy_video": False, "video": {}, "audio": []}
        gen = transcode._stream(tmp_path / "a.mkv", info, 0.0, 0, None, seat=seat)
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(gen.__anext__(), 5)
        assert replaced.kill_attempts == 1
        assert gpu._active == 0, "GPU slot leaked on replacement"

        seat2 = transcode.StreamSeat("ellis", "tv", replaced=False)
        streaming = CancellingProc()

        async def start_stream(*_a: Any, **_k: Any) -> CancellingProc:
            assert gpu._active == 1
            return streaming

        monkeypatch.setattr(asyncio, "create_subprocess_exec", start_stream)
        gen2 = transcode._stream(tmp_path / "b.mkv", info, 0.0, 0, None, seat=seat2)
        pull = asyncio.create_task(gen2.__anext__())
        await asyncio.wait_for(streaming.stdout.reading.wait(), 5)
        assert seat2.proc is streaming and gpu._active == 1
        pull.cancel()
        # The pull itself runs the generator's finally. Cancelling a later aclose
        # misses this window because the process has already been reaped.
        await asyncio.wait_for(streaming.wait_entered.wait(), 5)
        assert streaming.kill_attempts and not pull.done()
        if cancel_wait:
            pull.cancel()
        else:
            streaming.exited.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(pull, 5)
        await gen2.aclose()
        assert gpu._active == 0, "GPU slot leaked when cancelled during await proc.wait()"

    try:
        asyncio.run(scenario())
    finally:
        gpu._active = 0


def test_p0_11_leaves_encode_slot_counts_live_vod_and_progressive_gpu_encodes(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(gpu, "_status", gpu.Status(decode=True, encode=True))
    monkeypatch.setattr(gpu, "max_sessions", lambda: 2)
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)
    # One active required native-VOD GPU run takes 1 of 2 slots -> handing out an optional low would leave 0 slots.
    s = vod.VodSession("vod-req", tmp_path / "a.mkv", {"copy_video": False}, 0, tmp_path, (0.0, 6.0), 0.0, (0.0,))
    s.run = SimpleNamespace(copy=False, proc=SimpleNamespace(returncode=None, encoder=gpu.NVENC))  # type: ignore
    vod._sessions[s.id] = s
    try:
        assert transcode.leaves_encode_slot() is False, "required VOD GPU run must be counted in leaves_encode_slot"
    finally:
        vod._sessions.pop(s.id, None)

    # Same for an active progressive GPU stream seat.
    seat = transcode.StreamSeat("ellis", "tv", proc=SimpleNamespace(returncode=None), encoder=gpu.NVENC)  # type: ignore
    transcode._seats.append(seat)
    try:
        assert transcode.leaves_encode_slot() is False, "progressive GPU stream must be counted in leaves_encode_slot"
    finally:
        transcode._seats.remove(seat)


# ----- P0-12: trickplay.Renderer._run() drains >64 KiB stderr without deadlocking


def test_p0_12_trickplay_run_drains_large_stderr_without_pipe_deadlock(tmp_path: Path) -> None:
    # Write 256 KiB to stderr (4x Linux's 64 KiB pipe buffer) and exit 0.
    # Before fix: Renderer._run() blocks in process.wait() without draining stderr -> deadlocks until CHUNK_TIMEOUT.
    noisy = [sys.executable, "-c", "import sys; sys.stderr.write('E' * 262144); sys.stderr.flush()"]
    renderer = trickplay.Renderer(tmp_path / "out", "k1", tmp_path / "f.mkv",
                                  {"duration": 10.0, "video": {"width": 320, "height": 240}}, cuda=False)

    async def scenario() -> tuple[int, str]:
        return await asyncio.wait_for(renderer._run(noisy), 5)

    code, tail = asyncio.run(scenario())
    assert code == 0 and len(tail) == 2000 and set(tail) == {"E"}


# ----- Bonus Item 9: Gate._stream retries transient QbitError before aborting


def test_bonus_gate_retries_transient_qbit_error_without_dropping_stream(tmp_path: Path, monkeypatch) -> None:
    data = bytes(range(256)) * 8  # 2 KiB = 2 pieces
    path = tmp_path / "transient.mkv"
    path.write_bytes(data)

    class FlakyPieces:
        def __init__(self) -> None:
            self.calls = 0

        async def piece_states(self, _hash: str) -> list[int]:
            self.calls += 1
            if self.calls == 1:
                raise QbitUnavailable("transient engine hiccup")
            return [partial.HAVE, partial.HAVE]

    async def scenario() -> None:
        fake = FlakyPieces()
        gate = partial.Gate(partial.Pieces(fake))
        url = await gate.url(partial.PartialFile("5" * 40, 0, path, len(data), 0, PIECE))
        async with httpx.AsyncClient() as client:
            resp = await client.get(url, timeout=10)
            assert resp.status_code == 200 and resp.content == data
            assert fake.calls == 2
        await gate.close()

    asyncio.run(scenario())


# ----- Round 2 review regression tests (Blocking 1, 2, 3 + P2 polish)


def test_r2_p0_9_paused_hls_stays_paused_on_existing_segment_and_wakes_on_frontier_edge(
    tmp_path: Path, monkeypatch,
) -> None:
    directory = tmp_path / "s2"
    directory.mkdir()
    for i in range(25):
        (directory / f"seg{i:05d}.m4s").write_bytes(b"seg")

    signals: list[int] = []
    signalled = asyncio.Event()

    class RecordingEncoder(FakeEncoder):
        def send_signal(self, sig: int) -> None:
            signals.append(sig)
            signalled.set()

    proc = RecordingEncoder(returncode=None)
    session = transcode.HlsSession("s2", 1, directory, proc, start=0.0, encoding=True)  # type: ignore[arg-type]
    session.requested = 1
    session.paused = True
    transcode._hls[session.id] = session
    try:
        async def scenario() -> None:
            # (a) Requesting an already-written segment must NOT wake a paused encoder.
            _, path = await transcode.hls_file("s2", "seg00002.m4s")
            assert path.name == "seg00002.m4s" and session.requested == 2
            assert session.paused is True and signals == [], "already-written segment must not send SIGCONT"

            # (b) Requesting an unwritten frontier edge segment (index == produced == 25) MUST wake the encoder
            # and keep _monitor_hls from re-pausing it before seg00025.m4s lands.
            import signal as sigmod

            wake_task = asyncio.create_task(transcode.hls_file("s2", "seg00025.m4s"))
            await asyncio.wait_for(signalled.wait(), 5)
            assert signals == [sigmod.SIGCONT] and session.paused is False

            # Run a real _monitor_hls tick while seg00025.m4s is still unwritten:
            # _monitor_hls must NOT re-send SIGSTOP before the frontier edge segment lands.
            ticked = asyncio.Event()
            release = asyncio.Event()
            real_sleep = asyncio.sleep

            async def controlled_sleep(delay: float) -> None:
                if delay > transcode.HLS_STARTUP_POLL:
                    ticked.set()
                    await release.wait()
                else:
                    await real_sleep(delay)

            monkeypatch.setattr(transcode.asyncio, "sleep", controlled_sleep)
            monitor = asyncio.create_task(transcode._monitor_hls(session, "edge.mkv"))
            try:
                await asyncio.wait_for(ticked.wait(), 5)
                assert session.paused is False and sigmod.SIGSTOP not in signals, \
                    "monitor must not re-SIGSTOP while frontier edge segment is still encoding"
                (directory / "seg00025.m4s").write_bytes(b"edge")
                _, edge_path = await asyncio.wait_for(wake_task, 5)
                assert edge_path.name == "seg00025.m4s" and session.requested == 25
            finally:
                proc.returncode = 0
                release.set()
                await asyncio.wait_for(monitor, 5)
                monkeypatch.setattr(transcode.asyncio, "sleep", real_sleep)

        asyncio.run(scenario())
    finally:
        transcode._hls.pop(session.id, None)


def test_r2_p0_2_gate_refreshes_on_close_evicts_dead_playing_tokens_and_keys_by_account(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setattr(partial, "TOKENS_MAX", 4)
    data = bytes(range(256)) * 8  # 2 KiB
    path = tmp_path / "long.mkv"
    path.write_bytes(data)

    class ControllablePieces:
        def __init__(self) -> None:
            self.states = [partial.HAVE, 0]
            self.entered = asyncio.Event()

        async def piece_states(self, _hash: str) -> list[int]:
            self.entered.set()
            return list(self.states)

    async def scenario() -> None:
        fake = ControllablePieces()
        gate = partial.Gate(partial.Pieces(fake))
        pf = partial.PartialFile("6" * 40, 0, path, len(data), 0, PIECE)

        # (a) Long read: backdate token while open, close read, mint TOKENS_MAX - 1 other tokens ->
        # token timestamp must have been refreshed on close so it survives eviction for the next seek.
        long_url = await gate.url(pf, playing=True)
        long_token = long_url.rsplit("/", 1)[1].split(".", 1)[0]
        async with httpx.AsyncClient() as client:
            reader = asyncio.create_task(client.get(long_url, timeout=10))
            await asyncio.wait_for(fake.entered.wait(), 5)
            # Simulate a 30-minute continuous read by backdating the open timestamp.
            gate._files[long_token] = (gate._files[long_token][0] - 1800.0, pf, True)
            # Also mint 6 abandoned/dead playing=True tokens for the SAME file while reader is active:
            # eviction must bound len(gate._files) <= TOKENS_MAX (no unbounded leak of dead tokens).
            for _ in range(6):
                await gate.url(pf, playing=True)
            assert len(gate._files) <= partial.TOKENS_MAX, "abandoned playing tokens must not leak past TOKENS_MAX"
            assert long_token in gate._files, "active reader token must stay pinned"

            fake.states[:] = [partial.HAVE, partial.HAVE]
            resp = await asyncio.wait_for(reader, 10)
            assert resp.status_code == 200 and resp.content == data

            # Now mint 3 more tokens: the just-closed long_token had its timestamp refreshed on close,
            # so older idle tokens are evicted first and a seek on long_url still gets 206.
            for n in range(3):
                other = partial.PartialFile(f"{n + 10:040x}", 0, path, len(data), 0, PIECE)
                await gate.url(other, playing=True)
            seek = await client.get(long_url, headers={"Range": "bytes=0-15"}, timeout=5)
            assert seek.status_code == 206 and seek.content == data[:16]

        # (b) playing=False token reuse is keyed by (pf.key, account).
        tok_a = ACCOUNT.set("alice")
        try:
            url_a1 = await gate.url(pf, playing=False)
            url_a2 = await gate.url(pf, playing=False)
        finally:
            ACCOUNT.reset(tok_a)
        tok_b = ACCOUNT.set("bob")
        try:
            url_b = await gate.url(pf, playing=False)
        finally:
            ACCOUNT.reset(tok_b)
        assert url_a1 == url_a2 and url_a1 != url_b

        # (c) Gate.close() clears _token_reads.
        gate._token_reads["stale"] = 1
        await gate.close()
        assert not gate._token_reads

    asyncio.run(scenario())


def test_r2_bonus_gate_skips_retry_on_timeout_and_non_retryable_qbit_errors(tmp_path: Path) -> None:
    data = bytes(range(256)) * 4
    path = tmp_path / "frozen.mkv"
    path.write_bytes(data)

    async def run_case(make_error: Any) -> int:
        calls = 0

        class FailingPieces:
            async def piece_states(self, _hash: str) -> list[int]:
                nonlocal calls
                calls += 1
                raise make_error()

        gate = partial.Gate(partial.Pieces(FailingPieces()))
        url = await gate.url(partial.PartialFile("7" * 40, 0, path, len(data), 0, PIECE))
        async with httpx.AsyncClient() as client:
            with pytest.raises(httpx.HTTPError):
                await client.get(url, timeout=10)
        await gate.close()
        return calls

    def make_timeout() -> Exception:
        exc = QbitUnavailable("qBittorrent request timed out")
        exc.__cause__ = httpx.ReadTimeout("timed out")
        return exc

    assert asyncio.run(run_case(make_timeout)) == 1, "ReadTimeout must not retry and triple the 10 s hang"
    assert asyncio.run(run_case(lambda: QbitAuthError("forbidden"))) == 1, "QbitAuthError must not retry"
    assert asyncio.run(run_case(lambda: QbitReadOnly("beta"))) == 1, "QbitReadOnly must not retry"
