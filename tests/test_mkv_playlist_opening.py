"""Get & play: a copied MKV must have the bytes that close its first HLS segment."""

import asyncio
import json
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import partial, transcode
from tests.test_d14_security import RunningProc, _ready
from tests.test_d27b_partner import _Map
from tests.test_playnow_stream_threshold import _el

MIB = 1024 * 1024


def _block(track: int, ms: int, key: bool, length: int = 12) -> bytes:
    return _el(0xA3, bytes([0x80 | track]) + ms.to_bytes(2, "big", signed=True)
               + bytes([128 if key else 0]) + bytes(length))


def _mkv(path: Path, *, codec: bytes = b"V_MPEG4/ISO/AVC", short: bool = False) -> partial.PartialFile:
    # Audio first, non-default timestamp scale, multiple clusters and a non-key video frame across the gap.
    info = _el(0x1549A966, _el(0x2AD7B1, (2_000_000).to_bytes(4, "big")))
    tracks = _el(0x1654AE6B, _el(0xAE, _el(0xD7, b"\1") + _el(0x83, b"\2"))
                 + _el(0xAE, _el(0x83, b"\1") + _el(0xD7, b"\2") + _el(0x86, codec)))
    first = _el(0x1F43B675, _el(0xE7, b"\0") + _block(2, 0, True) + _block(2, 950, True)
                + _block(1, 1000, True) + _block(2, 1000, short) + _block(2, 1500, False, 9 * MIB))
    second = _el(0x1F43B675, _el(0xE7, (2200).to_bytes(2, "big")) + _block(2, -10, True, MIB))
    body = _el(0x1A45DFA3, b"") + _el(0x18538067, info + tracks + first + second + _el(0xEC, bytes(5 * MIB)))
    path.write_bytes(body)
    return partial.PartialFile("ad" * 20, 0, path, len(body), 0, MIB)


def test_mkv_waits_for_a_video_keyframe_and_reads_only_verified_headers(tmp_path, monkeypatch):
    pf = _mkv(tmp_path / "long.mkv")
    monkeypatch.setitem(transcode._partial_raw, pf.key, {"format": {"bit_rate": "4000000"}})
    read = partial._read_at
    head = 8 * MIB

    def checked(fh, at, n):
        assert 0 <= at <= at + n <= head
        return read(fh, at, n)

    monkeypatch.setattr(partial, "_read_at", checked)
    for mib, playable in [(8, False), (10, False), (11, True)]:
        head = mib * MIB
        found = partial.readiness(pf, [2] * mib + [0] * (16 - mib), 4_000_000)
        assert found["index_ready"] and found["ready"] is playable, found
        if not playable:
            assert head < found["need_bytes"] <= 11 * MIB


def test_short_gop_and_non_avc_keep_the_normal_floor(tmp_path, monkeypatch):
    for kind, options in [("short", {"short": True}), ("vp9", {"codec": b"V_VP9"})]:
        pf = _mkv(tmp_path / f"{kind}.mkv", **options)
        monkeypatch.setitem(transcode._partial_raw, pf.key, {"format": {"bit_rate": "4000000"}})
        found = partial.readiness(pf, [2] * 8 + [0] * 8, 4_000_000)
        assert found["ready"] and found["need_bytes"] == 8 * MIB


def test_piece_boundary_inside_the_next_cluster_header(tmp_path, monkeypatch):
    pf = _mkv(tmp_path / "split.mkv")
    head = pf.path.read_bytes().rindex(bytes.fromhex("1f43b675")) + 2
    pf = replace(pf, offset=10 * MIB - head)
    monkeypatch.setitem(transcode._partial_raw, pf.key, {"format": {"bit_rate": "4000000"}})
    found = partial.readiness(pf, [2] * 10 + [0] * 7, 4_000_000)
    assert found["head_bytes"] == head
    assert not found["ready"] and found["need_bytes"] == head + MIB


def test_probed_avc_that_needs_encoding_keeps_the_normal_floor(tmp_path, monkeypatch):
    pf = _mkv(tmp_path / "high10.mkv")
    raw = {"streams": [{"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p10le"}],
           "format": {"bit_rate": "4000000"}}
    assert not transcode.plan(raw, "video/x-matroska")["copy_video"]
    monkeypatch.setitem(transcode._partial_raw, pf.key, raw)
    assert partial.readiness(pf, [2] * 8 + [0] * 8, 4_000_000)["ready"]


@pytest.mark.usefixtures("fresh_playback")
def test_first_playlist_pending_then_ready_on_the_same_session(authed, tmp_path, monkeypatch):
    monkeypatch.setattr(transcode, "HLS_START_TIMEOUT", 1.0)
    session = transcode.HlsSession("opening01", 1, tmp_path, RunningProc(), fast_start=True)
    monkeypatch.setitem(transcode._hls, session.id, session)
    pending = authed.get(session.playlist)
    assert pending.status_code == 503, pending.text
    assert pending.headers["retry-after"] == "1" and pending.headers["cache-control"] == "no-store"
    assert pending.json()["reason"] == "playlist_pending"
    assert "retry" in pending.json()["detail"].lower()
    _ready(tmp_path)
    ready = authed.get(session.playlist)
    assert ready.status_code == 200 and "#EXTINF" in ready.text


@pytest.mark.skipif(not (shutil.which("ffmpeg") and transcode.available()), reason="needs production FFmpeg")
@pytest.mark.usefixtures("fresh_playback")
@pytest.mark.anyio
@pytest.mark.parametrize(("rate", "piece", "offset"), [(4, 4 * MIB, 0), (16, 16 * MIB, 3 * 16 * MIB - 35_185_787)])
async def test_real_mkv_through_verified_gate(tmp_path, monkeypatch, rate, piece, offset):
    """20 s GOP. A film at 8 MiB and a pack episode at 35,185,787 bytes both need the next piece."""
    film = tmp_path / "generated.mkv"
    await asyncio.to_thread(subprocess.run, [
        "ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=24:d=42",
        "-f", "lavfi", "-i", "sine=f=440:r=48000:d=42", "-c:v", "libx264", "-preset", "ultrafast",
        "-g", "480", "-sc_threshold", "0", "-b:v", f"{rate}M", "-minrate", f"{rate}M", "-maxrate", f"{rate}M",
        "-bufsize", f"{rate}M",
        "-x264-params", "nal-hrd=cbr", "-c:a", "aac", str(film)], check=True, timeout=90)
    pf = partial.PartialFile("e5" * 20, 0, film, film.stat().st_size, offset, piece)
    for more in (0, 1):
        have = 2 + int(bool(offset)) + more
        pieces = [2 if p < have or p == pf.piece(pf.size - 1) else 0 for p in range(pf.piece(pf.size - 1) + 1)]
        gate = partial.gate_for(SimpleNamespace(qbit=_Map(pieces), settings=None))
        try:
            url = await gate.url(pf)
            raw = json.loads((await asyncio.to_thread(subprocess.run, [
                "ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", url],
                capture_output=True, check=True, timeout=30)).stdout)
            monkeypatch.setitem(transcode._partial_raw, pf.key, raw)
            found = partial.readiness(pf, pieces, 4_000_000)
            assert found["head_bytes"] == have * piece - offset
            if found["ready"]:
                info = transcode.plan(raw, "video/x-matroska")
                assert info["copy_video"]
                session = await transcode.start_hls(film, info, 0, 0, tmp_path / "hls", 1, source=url, fast_start=True)
                try:
                    _, path = await transcode.hls_file(session.id, "index.m3u8")
                    assert b"#EXTINF:" in path.read_bytes()
                finally:
                    await transcode.stop_hls(session.id)
            assert found["ready"] is bool(more), found
        finally:
            await gate.close()


@pytest.mark.usefixtures("fresh_playback")
def test_exited_encoder_with_io_failure_requires_a_new_session(authed, tmp_path, monkeypatch):
    proc = RunningProc()
    proc.returncode = 1
    proc.stderr_tail = "read error: Input/output error"
    session = transcode.HlsSession("exited01", 1, tmp_path, proc, fast_start=True)
    monkeypatch.setitem(transcode._hls, session.id, session)
    for _ in range(2):
        response = authed.get(session.playlist)
        assert response.status_code == 404
        assert response.headers["x-clearstream-ended"] == "encoder"
        assert "retry-after" not in response.headers
        assert "ended" in response.json()["detail"].lower()


@pytest.mark.skipif(not shutil.which("node"), reason="needs player harnesses")
@pytest.mark.usefixtures("fresh_playback")
def test_installed_players_attach_to_one_session_after_pending(authed, tmp_path, monkeypatch):
    """Pass the actual route's two answers through the shipped JS players, including Apple mode."""
    monkeypatch.setattr(transcode, "HLS_START_TIMEOUT", 1.0)
    session = transcode.HlsSession("oldclient", 1, tmp_path, RunningProc(), fast_start=True)
    monkeypatch.setitem(transcode._hls, session.id, session)
    pending = authed.get(session.playlist)
    _ready(tmp_path)
    ready = authed.get(session.playlist)
    replies = [pending.status_code, ready.status_code]
    # Fixed repository harness, passing only numeric response statuses.
    subprocess.run([shutil.which("node"), "tests/playlist_compat.js", json.dumps(replies)],  # noqa: S603
                   cwd=Path(__file__).resolve().parents[1], check=True, timeout=30)
    assert replies == [503, 200]


@pytest.mark.skipif(not (shutil.which("ffmpeg") and transcode.available()), reason="needs production FFmpeg")
@pytest.mark.usefixtures("fresh_playback")
@pytest.mark.anyio
async def test_earlier_audio_closes_the_first_segment_without_the_ninth_piece(tmp_path, monkeypatch):
    """AAC starts at zero, video at 0.521 s. The next keyframe is only 1.75 video seconds later."""
    film = tmp_path / "offset.mkv"
    await asyncio.to_thread(subprocess.run, [
        "ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=24:d=30",
        "-f", "lavfi", "-i", "sine=f=440:r=48000:d=30", "-vf", "setpts=PTS+0.5/TB",
        "-c:v", "libx264", "-preset", "ultrafast", "-g", "480", "-sc_threshold", "0",
        "-force_key_frames", "2.25", "-b:v", "4M", "-minrate", "4M", "-maxrate", "4M",
        "-bufsize", "4M", "-x264-params", "nal-hrd=cbr", "-c:a", "aac", str(film)], check=True, timeout=90)
    pf = partial.PartialFile("d2" * 20, 0, film, film.stat().st_size, 0, MIB)
    pieces = [2] * 8 + [0] * (pf.piece(pf.size - 1) - 8) + [2]
    gate = partial.gate_for(SimpleNamespace(qbit=_Map(pieces), settings=None))
    try:
        url = await gate.url(pf)
        raw = json.loads((await asyncio.to_thread(subprocess.run, [
            "ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", url],
            capture_output=True, check=True, timeout=30)).stdout)
        starts = {s["codec_type"]: float(s["start_time"]) for s in raw["streams"]}
        assert starts == pytest.approx({"audio": 0, "video": 0.521}, abs=0.002)
        monkeypatch.setitem(transcode._partial_raw, pf.key, raw)
        info = transcode.plan(raw, "video/x-matroska")
        assert info["copy_video"]
        session = await transcode.start_hls(film, info, 0, 0, tmp_path / "hls", 1, source=url, fast_start=True)
        try:
            _, path = await transcode.hls_file(session.id, "index.m3u8")
            assert b"#EXTINF:1.750" in path.read_bytes()
        finally:
            await transcode.stop_hls(session.id)
        found = partial.readiness(pf, pieces, 4_000_000)
        assert found["ready"] and found["need_bytes"] == 8 * MIB, found
    finally:
        await gate.close()
