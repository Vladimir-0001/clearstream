"""Day 28 evening (docs/GET-AND-PLAY.md "Day 28: ready, then 422 on a fast-start MP4"): the greedy re-measure's 0083
reached "ready" on a fast-start MP4 (``ftyp``, then a 3 MB ``moov``, its opening all on disk) and ``/hls`` answered 422
"Could not read this file's format". On a seekable input (the gate's) ffmpeg's mov demuxer reads every top-level box
header until it has a ``moov`` and an ``mdat`` and the box just read ends at the file's end. When anything follows
``mdat`` (a ``free``), ffprobe seeks to ``mdat``'s end and waits there for a piece the engine was never told to
fetch: 20 s, then the 422. Readiness now waits for what that walk reads, the engine is told it, and the 422's log line
says why."""

from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from app import partial, transcode
from app.partial import HAVE, Gate, PartialFile, Pieces, readiness
from tests.test_transcode import mkv_client  # noqa: F401 - fixture

PIECE = 64 * 1024
MOOV = 4096


def _fast_start(path: Path, pieces: int, *, trailer: int, kind: bytes = b"free") -> tuple[PartialFile, int]:
    """ftyp (24 B), a moov, an mdat, then a ``kind`` box ``trailer`` pieces long to the file's end (none: the mdat runs
    to the end, as ffmpeg's ``+faststart`` writes it). Returns the file and where the mdat ends."""
    size = pieces * PIECE
    mdat_end = size - trailer * PIECE + PIECE // 3 if trailer else size
    with path.open("wb") as fh:
        fh.write((24).to_bytes(4, "big") + b"ftypisom" + b"\x00" * 12)
        fh.write(MOOV.to_bytes(4, "big") + b"moov" + b"\x01" * (MOOV - 8))
        fh.write((mdat_end - 24 - MOOV).to_bytes(4, "big") + b"mdat")
        if trailer:
            fh.seek(mdat_end)
            fh.write((size - mdat_end).to_bytes(4, "big") + kind + b"\x01" * 8)
        fh.truncate(size)
    return PartialFile("a3" * 20, 0, path, size, 0, PIECE), mdat_end


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(partial, "_ranges", {})
    monkeypatch.setattr(partial, "_segments", {})
    monkeypatch.setattr(transcode, "_partial_raw", transcode.OrderedDict())
    monkeypatch.setattr(partial, "READY_BYTES", 8 * PIECE)  # the opening: 8 pieces of a 64-piece file
    monkeypatch.setattr(partial, "MIN_START_BYTES", 8 * PIECE)
    monkeypatch.setattr(partial, "PROBE_START_BYTES", 2 * PIECE)


def test_a_box_after_a_fast_start_mdat_is_waited_for_and_asked_of_the_engine(tmp_path):
    """Fails before: "ready" with the opening alone, the index [moov], the engine told only the moov."""
    pf, mdat_end = _fast_start(tmp_path / "film.mp4", 64, trailer=3)
    pieces = [HAVE] * 25 + [0] * 39  # 0083 at ready: the whole opening on disk, the tail not
    found = readiness(pf, pieces)
    assert not found["ready"] and not found["index_ready"] and not found["probe_ready"]
    assert pf.piece(mdat_end) == 61  # 3 pieces before the end: outside the engine's 2-piece tail guess
    assert partial.focus_ranges(pf, pieces) == [(24, 24 + MOOV), (mdat_end, mdat_end + 16)]  # the header alone
    pieces[61] = HAVE  # the free box's header: ffmpeg skips its body
    assert partial.index_ranges(pf, pieces) == [(24, 24 + MOOV), (mdat_end, mdat_end + 16)]
    assert readiness(pf, pieces)["ready"]


def test_a_large_box_after_a_fast_start_mdat_still_asks_the_engine_for_its_header(monkeypatch, tmp_path):
    """The desk's review: a trailing box longer than MOOV_READ_MAX (a 300 MB second mdat or free) made ``moov_hint``
    answer None, so the engine was never asked for the header at mdat's end and "ready" waited for the download to
    reach it. Now the engine is asked for those 16 bytes alone, however long the box."""
    monkeypatch.setattr(partial, "MOOV_READ_MAX", 2 * PIECE)  # a 3-piece trailer stands for one over 64 MiB
    pf, mdat_end = _fast_start(tmp_path / "film.mp4", 64, trailer=3)
    pieces = [HAVE] * 25 + [0] * 39
    assert partial.focus_ranges(pf, pieces) == [(24, 24 + MOOV), (mdat_end, mdat_end + 16)]
    pieces[61] = HAVE
    assert readiness(pf, pieces)["ready"]


def test_guard_a_moov_at_the_end_still_asks_for_the_tail(tmp_path):
    """Guard: with the moov not yet found (written at the end), the hint is still the tail to the file's end."""
    path, size = tmp_path / "film.mp4", 64 * PIECE
    with path.open("wb") as fh:
        fh.write((24).to_bytes(4, "big") + b"ftypisom" + b"\x00" * 12)
        fh.write((size - 24 - MOOV).to_bytes(4, "big") + b"mdat")
        fh.seek(size - MOOV)
        fh.write(MOOV.to_bytes(4, "big") + b"moov" + b"\x01" * (MOOV - 8))
    pf = PartialFile("a4" * 20, 0, path, size, 0, PIECE)
    pieces = [HAVE] * 25 + [0] * 39
    assert partial.moov_hint(pf, pieces) == (size - MOOV, size)


def test_a_box_ffmpeg_reads_after_mdat_is_waited_for_whole(tmp_path):
    """A ``udta`` (or any box but free/skip/wide/mdat) past that point is parsed, so all of it is read."""
    pf, mdat_end = _fast_start(tmp_path / "film.mp4", 64, trailer=3, kind=b"udta")
    pieces = [HAVE] * 25 + [0] * 36 + [HAVE, 0, HAVE]
    assert partial.index_ranges(pf, pieces) == [(24, 24 + MOOV), (mdat_end, pf.size)]
    assert not readiness(pf, pieces)["ready"]
    pieces[62] = HAVE
    assert readiness(pf, pieces)["ready"]


def test_guard_a_fast_start_mdat_to_the_end_reads_the_moov_alone(tmp_path):
    """Guard (passes before): ffmpeg's own ``+faststart`` output (mdat last) is ready with its opening, as before."""
    pf, _ = _fast_start(tmp_path / "film.mp4", 64, trailer=0)
    pieces = [HAVE] * 25 + [0] * 39
    assert partial.index_ranges(pf, pieces) == [(24, 24 + MOOV)]
    assert readiness(pf, pieces)["ready"]
    assert partial.focus_ranges(pf, pieces) == [(24, 24 + MOOV)]


class MapPieces:
    """A piece map the test sets (``have``), with the full signature the gate calls."""

    def __init__(self, have: list[int]) -> None:
        self.have = have

    async def piece_states(self, _hash: str) -> list[int]:
        return list(self.have)

    async def pause(self, _h: str) -> None:
        pass

    async def resume(self, _h: str) -> None:
        pass


def _real_fast_start(path: Path) -> tuple[PartialFile, int]:
    """A real H.264/AAC film written with ``+faststart``, with a 3-piece ``free`` box appended after its mdat."""
    film = path.with_suffix(".src.mp4")
    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24",  # noqa: S603
                    "-f", "lavfi", "-i", "sine=sample_rate=48000", "-t", "60", "-c:v", "libx264", "-preset",
                    "ultrafast", "-g", "24", "-b:v", "400k", "-c:a", "aac", "-movflags", "+faststart", str(film)],
                   check=True, timeout=120)
    data = film.read_bytes()
    trailer = 3 * PIECE
    path.write_bytes(data + trailer.to_bytes(4, "big") + b"free" + b"\x00" * (trailer - 8))
    return PartialFile("b7" * 20, 0, path, len(data) + trailer, 0, PIECE), len(data)


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
def test_a_real_fast_start_film_that_reads_ready_probes_through_the_gate(tmp_path, monkeypatch):
    """Real ffprobe through the real gate, each time readiness says "ready". Fails before: ready with the tail missing,
    and the probe waits at the mdat's end until PROBE_TIMEOUT ("Could not read this file's format", the 422)."""
    monkeypatch.setattr(transcode, "PROBE_TIMEOUT", 5.0)
    pf, mdat_end = _real_fast_start(tmp_path / "film.mp4")
    count = -(-pf.size // PIECE)
    source = MapPieces([HAVE] * (count - 6) + [0] * 6)  # all but the last 6 pieces: the mdat's end among them
    tried: list[bool] = []

    async def scenario() -> None:
        gate = Gate(Pieces(source))
        try:
            for step in range(2):
                found = await asyncio.to_thread(readiness, pf, source.have)
                tried.append(found["ready"])
                if found["ready"]:
                    raw = await transcode.probe_partial(await gate.url(pf), f"{pf.key}:{step}")
                    assert any(s.get("codec_type") == "video" for s in raw["streams"])
                source.have[pf.piece(mdat_end)] = HAVE  # the header ffmpeg reads after the mdat arrives
        finally:
            await gate.close()

    asyncio.run(scenario())
    assert tried == [False, True]


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
def test_a_probe_that_times_out_in_the_gate_says_so_and_where_it_waited(tmp_path, monkeypatch):
    """The 422's why for the log: "timed out", and the spot the read waited at (a share of the file), never a name."""
    monkeypatch.setattr(transcode, "PROBE_TIMEOUT", 3.0)
    pf, mdat_end = _real_fast_start(tmp_path / "film.mp4")
    count = -(-pf.size // PIECE)
    source = MapPieces([HAVE] * (count - 6) + [0] * 6)

    async def scenario() -> tuple[str | None, float | None]:
        gate = Gate(Pieces(source))
        try:
            url = await gate.url(pf)
            with pytest.raises(transcode.TranscodeUnavailable) as failed:
                await asyncio.to_thread(transcode._run_ffprobe, url)
            return getattr(failed.value, "detail", None), getattr(gate, "waited_at", lambda *_: None)(pf, 60)
        finally:
            await gate.close()

    detail, waited = asyncio.run(scenario())
    assert detail == "timed out after 3 s"
    assert waited == round(mdat_end / pf.size, 4)


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
def test_the_warm_up_probes_failure_line_says_why_by_hash_never_by_name(tmp_path, monkeypatch, caplog):
    """Before: only ``file`` (the title's file name), and no reason."""
    monkeypatch.setattr(transcode, "PROBE_TIMEOUT", 3.0)
    pf, mdat_end = _real_fast_start(tmp_path / "Private.Title.2001.mp4")
    count = -(-pf.size // PIECE)
    source = MapPieces([HAVE] * (count - 6) + [0] * 6)

    async def scenario() -> None:
        gate = Gate(Pieces(source))
        try:
            task = gate.warm(pf)
            assert task is not None
            await task
        finally:
            await gate.close()

    with caplog.at_level(logging.INFO, logger="app.partial"):
        asyncio.run(scenario())
    [line] = [r for r in caplog.records if r.getMessage() == "warm-up probe of a downloading file failed"]
    shown = {k: v for k, v in vars(line).items() if k in {"file", "hash", "error", "waited_at"}}
    assert shown == {"hash": "b7b7b7b7", "error": "timed out after 3 s", "waited_at": round(mdat_end / pf.size, 4)}


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
def test_a_probe_error_carries_ffprobes_words_without_the_files_name(tmp_path):
    film = tmp_path / "Private Title (2001)" / "Private.Title.2001.mp4"
    film.parent.mkdir()
    film.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"\x07" * 4096)
    with pytest.raises(transcode.TranscodeUnavailable) as failed:
        transcode._run_ffprobe(film)
    assert str(failed.value) == "Could not read this file's format"  # what the member is told, as before
    detail = getattr(failed.value, "detail", None) or ""
    assert "Invalid data found" in detail or "moov atom not found" in detail  # ffprobe's own words
    assert "Private" not in detail and "2001" not in detail


def test_the_hls_refusal_line_says_why_ffprobe_failed(mkv_client, monkeypatch, caplog):  # noqa: F811
    client, mid = mkv_client

    def timed_out(_path: Any) -> dict[str, Any]:
        failure = transcode.TranscodeUnavailable("Could not read this file's format")
        failure.detail = "timed out after 20 s"  # what _run_ffprobe now says of a timeout
        raise failure

    monkeypatch.setattr(transcode, "_run_ffprobe", timed_out)
    transcode._probe_cache.clear()
    with caplog.at_level(logging.INFO, logger="app.routers.media"):
        answer = client.get(f"/api/media/{mid}/hls", params={"start": 0})
    assert answer.status_code == 422 and answer.json()["detail"] == "Could not read this file's format"
    refused = [r for r in caplog.records if r.getMessage() == "hls start refused"]
    assert [(getattr(r, "code", None), getattr(r, "error", None)) for r in refused] == [
        ("unplayable", "timed out after 20 s")]
