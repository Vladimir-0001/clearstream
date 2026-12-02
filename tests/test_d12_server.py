"""Day 12, server team (docs/STREAMING.md "Day 12: server").

1. D11-15: the partial-file gate served bytes of a downloading file that weren't on disk yet. Its buffered reader read
   up to a block past the downloaded prefix, and when the next piece landed, a read there came from that stale buffer
   (zeros): ffmpeg copied them into the event conversion (Android: "Invalid NAL length", green blocks). Reads now go
   straight to the file at their offset (``partial._read_at``: ``os.pread``).
2. Continue watching lists ``played_at`` (the point's server-clock stamp, as ``GET /api/playback/ID``'s ``updated_at``)
   on each card, so an app can tell whether its own unsent or prefetched point is newer.
3. ``only_low``: a ``low`` ask from a player that already plays the film. A refusal is answered (``quality_reason``,
   ``quality_code``) without starting the copy session the player would only end; old clients are unchanged.
4. ``no_gpu`` split: ``gpu_busy`` (every GPU session in use), ``gpu_off`` (switched off after failed starts, re-checked
   later, or still being checked) and ``no_gpu`` (this NAS has no GPU it can encode on, for as long as it runs).
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

import httpx
import pytest

from app import gpu, partial, transcode, vod
from app.partial import HAVE, Gate, PartialFile, Pieces
from tests.test_d8_server import COPY, _held, fake_hls, nvenc  # noqa: F401 - shared fixtures
from tests.test_d9_quality import vod_runs  # noqa: F401 - shared fixture
from tests.test_transcode import MKV, _probe, mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")


# ----- 1. D11-15: the gate never serves bytes past what is on disk


class _Map:
    """qBittorrent's piece map for one torrent (piece_states), set by the test as pieces land."""

    def __init__(self, count: int) -> None:
        self.states = [0] * count

    async def piece_states(self, _hash: str) -> list[int]:
        return list(self.states)


PIECE = 64 * 1024


def _land(path: Path, data: bytes, pieces: _Map, piece: int) -> None:
    """Write one piece into the sparse file, then mark it downloaded (qBittorrent's order: bytes first)."""
    with path.open("r+b") as fh:
        fh.seek(piece * PIECE)
        fh.write(data[piece * PIECE:(piece + 1) * PIECE])
    pieces.states[piece] = HAVE


def test_the_gate_serves_a_growing_file_s_new_pieces_from_disk_not_a_stale_read_ahead(tmp_path: Path) -> None:
    data = os.urandom(4 * PIECE)
    data = data.replace(b"\0", b"\1")  # no zero byte in the film, so any zero served is one that wasn't on disk
    path = tmp_path / "Film.2024.mp4"
    with path.open("wb") as fh:
        fh.truncate(len(data))  # as qBittorrent makes it: full size, sparse, zeros where nothing landed yet
    pieces = _Map(4)
    _land(path, data, pieces, 0)

    async def scenario() -> bytes:
        gate = Gate(Pieces(pieces))
        url = await gate.url(PartialFile("b" * 40, 0, path, len(data), 0, PIECE))
        got, first = bytearray(), asyncio.Event()
        # ffmpeg's reads start anywhere (a sample's offset): here 1000 bytes in, so the first read of piece 0 doesn't
        # end on a block boundary.
        try:
            async with httpx.AsyncClient() as client, client.stream(
                    "GET", url, headers={"Range": "bytes=1000-"}, timeout=30) as resp:
                assert resp.status_code == 206

                async def read() -> None:
                    async for chunk in resp.aiter_bytes():
                        got.extend(chunk)
                        if len(got) >= PIECE - 1000:
                            first.set()

                reader = asyncio.create_task(read())
                await asyncio.wait_for(first.wait(), 10)
                await asyncio.sleep(0.3)  # the gate now waits at piece 1
                assert len(got) == PIECE - 1000 and not reader.done(), "piece 0 served, then waits for piece 1"
                for piece in (1, 2, 3):  # the download goes on
                    _land(path, data, pieces, piece)
                await asyncio.wait_for(reader, 15)
        finally:
            await gate.close()
        return bytes(got)

    got = asyncio.run(scenario())
    assert len(got) == len(data) - 1000
    stale = got[PIECE - 1000:].find(b"\0")
    assert stale < 0, f"before: zeros at byte {PIECE + stale} (piece 1, read ahead while it wasn't on disk)"
    assert got == data[1000:]


def test_read_at_reads_what_is_on_disk_now_whatever_was_read_before(tmp_path: Path) -> None:
    path = tmp_path / "f.mkv"
    path.write_bytes(b"\0" * 20000)
    with path.open("rb") as fh:
        assert partial._read_at(fh, 100, 4000) == b"\0" * 4000  # a read that a buffered reader would read ahead past
        with path.open("r+b") as writer:
            writer.seek(4100)
            writer.write(b"\7" * 4000)
        assert partial._read_at(fh, 4100, 4000) == b"\7" * 4000, "before: the zeros read ahead earlier"
        assert partial._read_at(fh, 19990, 100) == b"\0" * 10, "a short read at the end, as before"


# ----- 2. played_at in Continue watching


def test_continue_watching_cards_say_when_their_point_was_played(mkv_client) -> None:  # noqa: F811
    client, mid = mkv_client
    seen = time.time() - 90  # the point as the app saw it, 90 s ago (an unsent point sent late, or a prefetch)
    resp = client.put(f"/api/playback/{mid}", json={"position": 600, "duration": 1234.5, "observed_at": seen})
    assert resp.status_code == 204, resp.text
    card = next(c for c in client.get("/api/playback").json() if c["media"]["id"] == mid)
    assert "played_at" in card, "before: no stamp, so an app couldn't tell its own point from the card's"
    assert abs(card["played_at"] - seen) < 0.01 and card["position"] == 600
    assert card["played_at"] == client.get(f"/api/playback/{mid}").json()["updated_at"], "the one stamp, both answers"


# ----- 3. only_low: a refused low starts nothing


def test_route_a_refused_only_low_ask_starts_no_session(mkv_client, fake_hls, monkeypatch, nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)
    _held("marlo", "tv"), _held("quill", "tv")
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "only_low": "true"}).json()
    assert body == {"quality": "auto", "quality_reason": transcode.LOW_BUSY, "quality_code": "busy"}, body
    assert fake_hls == [] and set(transcode._hls) == {"marlo-tv", "quill-tv"}, "before: a copy session was started"
    # An older player (no only_low) still gets the copy, as before.
    old = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert old["quality"] == "auto" and old["quality_code"] == "busy" and old["session"] in transcode._hls
    assert len(fake_hls) == 1 and fake_hls[0]["copy_video"] is True
    # only_low on a granted low plays low; on an auto ask it means nothing.
    client.delete(f"/api/media/hls/{old['session']}")
    transcode._hls.pop("marlo-tv")
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 3)
    granted = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "only_low": "true"}).json()
    assert granted["quality"] == "low" and granted["session"] in transcode._hls
    auto = client.get(f"/api/media/{mid}/hls", params={"only_low": "true"}).json()
    assert auto["quality"] == "auto" and auto["session"] in transcode._hls


def test_route_an_only_low_ask_refused_at_its_last_step_starts_nothing_either(mkv_client, fake_hls, monkeypatch,  # noqa: F811
                                                                             nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    real, starts = transcode.start_hls, []

    async def refuse_encodes(path, info, *a, **k):
        starts.append(info["copy_video"])
        if not info["copy_video"]:
            raise transcode.TranscodeBusy("The NAS is busy converting other films right now; try again in a moment")
        return await real(path, info, *a, **k)

    monkeypatch.setattr(transcode, "start_hls", refuse_encodes)
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "only_low": "true"}).json()
    assert body == {"quality": "auto", "quality_reason": transcode.LOW_BUSY, "quality_code": "busy"}, body
    assert starts == [False] and not transcode._hls, "before: the copy was started after the low start's refusal"


def test_route_native_vod_only_low_refusals_start_no_session(mkv_client, vod_runs, monkeypatch, nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    params = {"quality": "low", "native_vod": "true", "only_low": "true"}
    monkeypatch.setattr(gpu, "_active", gpu.max_sessions())  # every GPU session in use
    body = client.get(f"/api/media/{mid}/hls", params=params).json()
    assert body == {"quality": "auto", "quality_reason": transcode.LOW_GPU_BUSY, "quality_code": "gpu_busy"}, body
    assert not vod._sessions and not vod_runs, "before: a native-VOD copy session"
    monkeypatch.setattr(gpu, "_active", 0)
    monkeypatch.setattr(transcode, "hold_encode", lambda _sid: None)  # another start took it after low_refused
    body = client.get(f"/api/media/{mid}/hls", params=params).json()
    assert body == {"quality": "auto", "quality_reason": transcode.LOW_BUSY, "quality_code": "busy"}, body
    assert not vod._sessions and not vod_runs


# ----- 4. gpu_busy, gpu_off and no_gpu


def test_low_refusals_tell_a_busy_gpu_from_one_switched_off_and_from_none(monkeypatch, nvenc) -> None:  # noqa: F811
    monkeypatch.setattr(transcode, "CPU_LOW_PIXEL_RATE", 0)  # day 18: nor a CPU that takes it (test_d18_server.py)
    monkeypatch.setattr(gpu, "_active", gpu.max_sessions())
    assert transcode.low_refused(COPY) == transcode.LOW_GPU_BUSY, "before: LOW_NO_GPU, as for no GPU at all"
    assert transcode.low_refused(COPY, event=False) == transcode.LOW_GPU_BUSY
    monkeypatch.setattr(gpu, "_active", 0)
    monkeypatch.setattr(gpu, "_status", gpu.Status(reason="no NVIDIA device (/dev/nvidia0 is missing)"))
    assert transcode.gpu_absent() and transcode.low_refused(COPY) == transcode.LOW_NO_GPU
    monkeypatch.setattr(gpu, "_status", gpu.Status(reason="switched off (CLEARSTREAM_GPU=off)"))
    assert transcode.low_refused(COPY) == transcode.LOW_NO_GPU
    # Switched off after failed starts: checked again after gpu.RECHECK_SECONDS, so not for this server's life.
    monkeypatch.setattr(gpu, "_status", gpu.Status(reason="switched off after 3 failed GPU starts: test"))
    monkeypatch.setattr(gpu, "_recheck_at", time.monotonic() + gpu.RECHECK_SECONDS)
    assert not transcode.gpu_absent() and transcode.low_refused(COPY) == transcode.LOW_GPU_OFF
    monkeypatch.setattr(gpu, "_recheck_at", 0.0)
    monkeypatch.setattr(gpu, "_status", None)  # still being checked
    assert not transcode.gpu_absent() and transcode.low_refused(COPY) == transcode.LOW_GPU_OFF
    codes = {transcode.LOW_CODES[w] for w in (transcode.LOW_GPU_BUSY, transcode.LOW_GPU_OFF, transcode.LOW_NO_GPU)}
    assert codes == {"gpu_busy", "gpu_off", "no_gpu"}
    for words in (transcode.LOW_GPU_BUSY, transcode.LOW_GPU_OFF, transcode.LOW_NO_GPU):
        assert len(words) <= transcode.TEXT_MAX
    assert "none" in transcode.LOW_NO_GPU and "in use" in transcode.LOW_GPU_BUSY


def test_a_parked_screen_hears_parked_for_a_busy_gpu_but_no_gpu_decides(monkeypatch, nvenc) -> None:  # noqa: F811
    transcode.low_parked("phone", "tv", 7)
    _held("dad", "tv")  # the TV's re-encode that took the phone's GPU session
    assert transcode.screen_reason(transcode.LOW_GPU_BUSY, "phone", 7) == transcode.LOW_PARKED
    assert transcode.screen_reason(transcode.LOW_NO_GPU, "phone", 7) == transcode.LOW_NO_GPU
    assert transcode.screen_reason(transcode.LOW_GPU_OFF, "phone", 7) == transcode.LOW_GPU_OFF


def test_route_a_nas_without_a_gpu_says_no_gpu_before_and_on_the_ask(mkv_client, fake_hls, monkeypatch) -> None:  # noqa: F811
    client, mid = mkv_client
    monkeypatch.setattr(gpu, "_status", gpu.Status(reason="no NVIDIA device (/dev/nvidia0 is missing)"))
    monkeypatch.setattr(transcode, "CPU_LOW_PIXEL_RATE", 0)  # day 18: nor a CPU that takes it (test_d18_server.py)
    info = client.get(f"/api/media/{mid}/playback-info").json()
    assert (info.get("low_code"), info.get("low_reason")) == ("no_gpu", transcode.LOW_NO_GPU), "before: nothing"
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "only_low": "true"}).json()
    assert body == {"quality": "auto", "quality_reason": transcode.LOW_NO_GPU, "quality_code": "no_gpu"}, body
    # A GPU switched off for now, or one being checked, isn't for the viewing: playback-info says nothing then.
    monkeypatch.setattr(gpu, "_recheck_at", time.monotonic() + gpu.RECHECK_SECONDS)
    assert "low_code" not in client.get(f"/api/media/{mid}/playback-info").json()
    monkeypatch.setattr(gpu, "_recheck_at", 0.0)
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True, reason="test"))
    assert "low_code" not in client.get(f"/api/media/{mid}/playback-info").json()


def test_route_a_film_auto_converts_has_low_without_a_gpu_too(mkv_client, monkeypatch) -> None:  # noqa: F811
    client, mid = mkv_client
    monkeypatch.setattr(gpu, "_status", gpu.Status(reason="no NVIDIA device (/dev/nvidia0 is missing)"))
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _probe(MKV, vcodec="hevc", pix="yuv420p10le",
                                                                     height=2160))
    converted = client.get(f"/api/media/{mid}/playback-info").json()
    assert converted["mode"] == "transcode" and "low_code" not in converted, "low on the CPU: nothing to announce"
