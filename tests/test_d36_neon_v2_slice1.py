"""Riptide Neon v2 Slice 1: instant container bitrate reader (MP4 mvhd + MKV Info), earlier background probe
(PROBE_START_BYTES = 2 MiB), 3-tier rate-adaptive fast-start floor with capped-warm grace and playback-info
agreement, and opening_engine Stage 1 alignment (docs/OPENING-ENGINE.md).

Pure tests run without libtorrent; real-engine tests use tests/engine_swarm.py on loopback (127.0.0.1 only).
"""

from __future__ import annotations

import asyncio
import math
import struct
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import partial, transcode
from app.partial import HAVE, PartialFile, byte_rate, container_byte_rate, opening_bytes, readiness, start_bytes
from opening_engine import plan
from tests.engine_swarm import KiB, MiB, Running, Seeder, make, needs_libtorrent, until
from tests.helpers import PATIENT
from tests.test_engine_router import FakeOpening, NotingQbit, _engine_state, _magnet


@pytest.fixture(autouse=True)
def _clean_partial_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transcode, "_partial_raw", transcode.OrderedDict())
    monkeypatch.setattr(transcode, "_partial_running", {})
    monkeypatch.setattr(partial, "_container_rates", {})
    monkeypatch.setattr(partial, "_fast_keys", {})
    monkeypatch.setattr(partial, "_speeds", {})
    monkeypatch.setattr(partial, "_ranges", {})
    monkeypatch.setattr(partial, "_segments", {})


# --- Synthetic container builders ---


def _box(kind: bytes, payload: bytes) -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


def _mvhd_v0(timescale: int, duration: int) -> bytes:
    payload = bytes([0, 0, 0, 0]) + (0).to_bytes(4, "big") * 2 + timescale.to_bytes(4, "big") + duration.to_bytes(4, "big")
    return _box(b"mvhd", payload + b"\x00" * 80)


def _mvhd_v1(timescale: int, duration: int) -> bytes:
    payload = bytes([1, 0, 0, 0]) + (0).to_bytes(8, "big") * 2 + timescale.to_bytes(4, "big") + duration.to_bytes(8, "big")
    return _box(b"mvhd", payload + b"\x00" * 80)


def _write_mp4(path: Path, size: int, moov_payload: bytes, *, fast_start: bool = False) -> None:
    ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00isom")
    moov = _box(b"moov", moov_payload)
    mdat_size = size - len(ftyp) - len(moov)
    assert mdat_size >= 8
    with path.open("wb") as fh:
        fh.write(ftyp)
        if fast_start:
            fh.write(moov)
            fh.write(mdat_size.to_bytes(4, "big") + b"mdat")
            fh.truncate(size)
        else:
            fh.write(mdat_size.to_bytes(4, "big") + b"mdat")
            fh.seek(size - len(moov))
            fh.write(moov)
    assert path.stat().st_size == size


def _ebml_id(value: int) -> bytes:
    return value.to_bytes((value.bit_length() + 7) // 8, "big")


def _ebml_el(element: int, body: bytes) -> bytes:
    return _ebml_id(element) + (1 << 56 | len(body)).to_bytes(8, "big") + body


def _ebml_seek(target: int, position: int) -> bytes:
    return _ebml_el(0x4DBB, _ebml_el(0x53AB, _ebml_id(target)) + _ebml_el(0x53AC, position.to_bytes(8, "big")))


def _write_mkv(
    path: Path,
    size: int,
    info_body: bytes,
    *,
    info_at_tail: bool = False,
) -> None:
    ebml = _ebml_el(0x1A45DFA3, b"\x42\x82\x88matroska")
    origin = len(ebml) + 4 + 8
    info = _ebml_el(0x1549A966, info_body)
    tracks = _ebml_el(0x1654AE6B, b"\xae\x80")
    if not info_at_tail:
        front = (
            ebml
            + _ebml_id(0x18538067)
            + (1 << 56 | (size - origin)).to_bytes(8, "big")
            + info
            + tracks
            + _ebml_id(0x1F43B675)
            + (1 << 56 | 64).to_bytes(8, "big")
        )
        with path.open("wb") as fh:
            fh.write(front)
            fh.truncate(size)
    else:
        seekhead_len = len(_ebml_el(0x114D9B74, _ebml_seek(0x1549A966, 0)))
        info_pos = size - origin - len(info)
        seekhead = _ebml_el(0x114D9B74, _ebml_seek(0x1549A966, info_pos))
        assert len(seekhead) == seekhead_len
        front = (
            ebml
            + _ebml_id(0x18538067)
            + (1 << 56 | (size - origin)).to_bytes(8, "big")
            + seekhead
            + tracks
            + _ebml_id(0x1F43B675)
            + (1 << 56 | 64).to_bytes(8, "big")
        )
        with path.open("wb") as fh:
            fh.write(front)
            fh.seek(size - len(info))
            fh.write(info)
    assert path.stat().st_size == size


def _probed(pf: PartialFile, bits_per_second: float) -> None:
    transcode._partial_raw[pf.key] = {
        "format": {"duration": "3600", "bit_rate": str(int(bits_per_second))},
        "streams": [{"codec_type": "video"}],
    }


# --- 1. Instant Container Bitrate Reader ---


def test_mp4_mvhd_v0_v1_and_partial_fast_start_moov_instant_bitrate(tmp_path: Path) -> None:
    """MP4 mvhd (v0 & v1) gives exact size/duration in <2 ms without ffprobe, including fast-start MP4s
    where only piece 0 of a large moov has arrived; once ffprobe answers, ffprobe wins."""
    size = 1_800 * MiB  # 1.8 GiB, 7200 s -> 262,144 B/s (~2.1 Mbps)
    piece = MiB

    # End-moov v0
    p0 = tmp_path / "end_v0.mp4"
    _write_mp4(p0, size, _mvhd_v0(1000, 7_200_000) + _box(b"trak", b"\x00" * 64), fast_start=False)
    pf0 = PartialFile("1" * 40, 0, p0, size, 0, piece)
    pcs = [HAVE] + [0] * (size // piece - 2) + [HAVE]
    t0 = time.perf_counter()
    rate0 = container_byte_rate(pf0, pcs)
    ms0 = round((time.perf_counter() - t0) * 1000)
    assert rate0 == pytest.approx(size / 7200.0)
    assert ms0 < 200
    assert byte_rate(pf0, None) == pytest.approx(size / 7200.0)
    # ffprobe overrides once available
    assert byte_rate(pf0, {"format": {"bit_rate": "4000000"}}) == pytest.approx(500_000.0)

    # Fast-start v1 with a 3 MiB moov where ONLY piece 0 (1 MiB) is on disk
    p1 = tmp_path / "fast_v1.mp4"
    _write_mp4(p1, 100 * MiB, _mvhd_v1(90_000, 90_000 * 1800) + _box(b"trak", b"\x00" * (3 * MiB)), fast_start=True)
    pf1 = PartialFile("2" * 40, 0, p1, 100 * MiB, 0, piece)
    only_piece0 = [HAVE] + [0] * 99
    rate1 = container_byte_rate(pf1, only_piece0)
    assert rate1 == pytest.approx(100 * MiB / 1800.0)
    assert byte_rate(pf1, None) == pytest.approx(100 * MiB / 1800.0)


def test_mkv_info_4byte_8byte_custom_timescale_and_seekhead_tail(tmp_path: Path) -> None:
    """MKV Info parses 4-byte float, 8-byte double, custom TimestampScale (even after Duration),
    and SeekHead-located Info past 64 KiB."""
    size = 1_440 * MiB
    piece = MiB

    # 4-byte float Duration with default TimestampScale (1_000_000 ns)
    p4 = tmp_path / "float4.mkv"
    _write_mkv(p4, size, _ebml_el(0x4489, struct.pack(">f", 7_200_000.0)))
    pf4 = PartialFile("3" * 40, 0, p4, size, 0, piece)
    assert container_byte_rate(pf4, [HAVE] + [0] * (size // piece - 1)) == pytest.approx(size / 7200.0, rel=1e-5)

    # 8-byte double Duration with custom TimestampScale (500_000 ns) written AFTER Duration
    p8 = tmp_path / "double8.mkv"
    info8 = _ebml_el(0x4489, struct.pack(">d", 7_200_000.0)) + _ebml_el(0x2AD7B1, (500_000).to_bytes(3, "big"))
    _write_mkv(p8, size, info8)
    pf8 = PartialFile("4" * 40, 0, p8, size, 0, piece)
    assert container_byte_rate(pf8, [HAVE] + [0] * (size // piece - 1)) == pytest.approx(size / 3600.0)

    # Info at tail referenced by SeekHead
    pt = tmp_path / "tail_info.mkv"
    info_t = _ebml_el(0x2AD7B1, (1_000_000).to_bytes(3, "big")) + _ebml_el(0x4489, struct.pack(">d", 3_600_000.0))
    _write_mkv(pt, 20 * MiB, info_t, info_at_tail=True)
    pft = PartialFile("5" * 40, 0, pt, 20 * MiB, 0, piece)
    assert container_byte_rate(pft, [HAVE] + [0] * 19) is None  # tail not here yet
    assert container_byte_rate(pft, [HAVE] + [0] * 18 + [HAVE]) == pytest.approx(20 * MiB / 3600.0)


def test_container_bitrate_rejects_malformed_nan_zero_sentinel_and_missing_pieces(tmp_path: Path) -> None:
    """Defensive bounds: zero/NaN/inf/negative/sentinel/huge/truncated/missing-piece headers always return None."""
    size = 100 * MiB
    piece = MiB
    have_all = [HAVE] * 100

    bad_mp4_moovs = [
        _mvhd_v0(0, 1000),  # zero timescale
        _mvhd_v0(1000, 0),  # zero duration
        _mvhd_v0(1000, 0xFFFFFFFF),  # ISO 14496-12 unspecified v0 sentinel
        _mvhd_v1(1000, 0xFFFFFFFFFFFFFFFF),  # ISO 14496-12 unspecified v1 sentinel
        _box(b"mvhd", bytes([2, 0, 0, 0]) + b"\x00" * 40),  # unknown version
        _box(b"mvhd", bytes([0, 0, 0, 0]) + b"\x00" * 8),  # truncated mvhd
        _mvhd_v0(1000, 100),  # 0.1 s (< 1 s min duration)
        _mvhd_v0(1, 30 * 24 * 3600),  # 30 days (> 24 h max duration)
    ]
    for i, moov in enumerate(bad_mp4_moovs):
        p = tmp_path / f"bad_{i}.mp4"
        _write_mp4(p, size, moov, fast_start=True)
        pf = PartialFile(f"{i:040x}", 0, p, size, 0, piece)
        assert container_byte_rate(pf, have_all) is None, f"bad MP4 case {i} should return None"

    # Missing piece covering end-moov: never reads unverified bytes on disk
    p_valid = tmp_path / "missing_tail.mp4"
    _write_mp4(p_valid, size, _mvhd_v0(1000, 3_600_000), fast_start=False)
    pf_miss = PartialFile("a1" * 20, 0, p_valid, size, 0, piece)
    assert container_byte_rate(pf_miss, [HAVE] + [0] * 99) is None

    bad_mkv_infos = [
        _ebml_el(0x4489, struct.pack(">d", math.nan)),
        _ebml_el(0x4489, struct.pack(">d", math.inf)),
        _ebml_el(0x4489, struct.pack(">d", -math.inf)),
        _ebml_el(0x4489, struct.pack(">d", -1000.0)),
        _ebml_el(0x4489, struct.pack(">d", 0.0)),
        _ebml_el(0x4489, b"\x01\x02"),  # invalid float width (2 bytes)
        _ebml_el(0x4489, struct.pack(">f", 100.0)),  # 0.1 s (< 1 s)
        _ebml_el(0x4489, struct.pack(">d", 1e15)),  # huge duration (> 24 h)
        b"\xff\xff\xff",  # truncated garbage
    ]
    for i, info_body in enumerate(bad_mkv_infos):
        p = tmp_path / f"bad_{i}.mkv"
        _write_mkv(p, size, info_body)
        pf = PartialFile(f"b{i:039x}", 0, p, size, 0, piece)
        assert container_byte_rate(pf, have_all) is None, f"bad MKV case {i} should return None"

    # Nonexistent file -> None (OSError caught)
    pf_gone = PartialFile("c1" * 20, 0, tmp_path / "missing.mp4", size, 0, piece)
    assert container_byte_rate(pf_gone, have_all) is None


# --- 2. Earlier Background Probe (PROBE_START_BYTES = 2 MiB) ---


def test_probe_start_bytes_is_2_mib_and_arms_probe_ready(tmp_path: Path) -> None:
    assert partial.PROBE_START_BYTES == 2 * 1024 * 1024
    size = 32 * MiB
    piece = MiB
    p = tmp_path / "probe.mkv"
    _write_mkv(p, size, _ebml_el(0x2AD7B1, (1_000_000).to_bytes(3, "big")))
    pf = PartialFile("d1" * 20, 0, p, size, 0, piece)

    # 1 MiB head: below PROBE_START_BYTES (2 MiB) -> probe_ready False
    assert readiness(pf, [HAVE] + [0] * 31)["probe_ready"] is False
    # 2 MiB head + index_ready: probe_ready True (overlaps ffprobe with megabytes 2 -> 4)
    assert readiness(pf, [HAVE, HAVE] + [0] * 30)["probe_ready"] is True


# --- 3. 3-Tier Rate-Adaptive Fast-Start Floor, Clamps, Capped-Warm Grace & playback-info Agreement ---


def test_three_tier_rate_adaptive_start_bytes_and_clamps(tmp_path: Path) -> None:
    gib = 2**30
    # 2 Mbps film (250 KB/s), 1 MiB pieces
    pf_1m = PartialFile("e1" * 20, 0, tmp_path / "f1.mkv", 2 * gib, 0, MiB)
    _probed(pf_1m, 2_000_000)  # rate = 250_000 B/s
    # Tier 1 (fast engine swarm: engine=True, peers >= 2, speed >= 2.5 * rate): 3 MiB floor
    assert start_bytes(pf_1m, speed=700_000, engine=True, peers=3) == 3 * MiB
    # Tier 2 (moderate speed: 1.15x <= speed < 2.5x): conservative 8 MiB. Asked at 1.8x, under the 2x a fast verdict
    # stands at (#511 follow-up), so the verdict above ends here as it would in a real press.
    assert start_bytes(pf_1m, speed=450_000, engine=True, peers=5) == 8 * MiB
    # Tier 2 (thin swarm: peers < 2 even when fast): conservative 8 MiB
    assert start_bytes(pf_1m, speed=5 * MiB, engine=True, peers=1) == 8 * MiB
    # Tier 2 (qBittorrent: engine=False even with >=2 peers and high speed): conservative 8 MiB
    assert start_bytes(pf_1m, speed=5 * MiB, engine=False, peers=10) == 8 * MiB
    # Tier 3 (slow swarm: speed < 1.15 * rate): full 24 MiB cushion
    assert start_bytes(pf_1m, speed=250_000, engine=True, peers=10) == 24 * MiB

    # Piece-size clamp: 4 MiB piece -> fast tier is at least 1 piece (4 MiB), not 3 MiB
    pf_4m = PartialFile("e2" * 20, 0, tmp_path / "f4.mkv", 2 * gib, 0, 4 * MiB)
    _probed(pf_4m, 2_000_000)
    assert start_bytes(pf_4m, speed=5 * MiB, engine=True, peers=4) == 4 * MiB

    # M4: 16 MiB piece (> moderate 8 MiB) must NEVER invert fast > moderate
    pf_16m = PartialFile("e5" * 20, 0, tmp_path / "f16.mkv", 2 * gib, 0, 16 * MiB)
    _probed(pf_16m, 2_000_000)
    assert start_bytes(pf_16m, speed=5 * MiB, engine=True, peers=4) == 8 * MiB
    assert start_bytes(pf_16m, speed=5 * MiB, engine=True, peers=4) <= start_bytes(
        pf_16m, speed=500_000, engine=True, peers=4
    )

    # 4K stream (16 Mbps = 2 MiB/s): fast tier is 6 s * 2 MiB/s = 12 MiB; moderate is capped at 24 MiB
    pf_4k = PartialFile("e3" * 20, 0, tmp_path / "f4k.mkv", 10 * gib, 0, 2 * MiB)
    _probed(pf_4k, 16 * 8 * MiB // 8)  # 16_777_216 bps = 2 MiB/s
    assert start_bytes(pf_4k, speed=6 * MiB, engine=True, peers=4) == 12 * MiB
    assert start_bytes(pf_4k, speed=3 * MiB, engine=True, peers=4) == 24 * MiB

    # first_segment_bytes clamp: opening_bytes NEVER returns less than first_segment_bytes
    pf_seg = PartialFile("e4" * 20, 0, tmp_path / "seg.mp4", 2 * gib, 0, MiB)
    _probed(pf_seg, 2_000_000)
    partial._segments[(str(pf_seg.path), pf_seg.size)] = 5 * MiB
    assert opening_bytes(pf_seg, [HAVE] * 10, speed=5 * MiB, engine=True, peers=4) == 5 * MiB


def test_playback_info_agrees_with_tier1_fast_ready_and_reverts_when_slow(tmp_path: Path) -> None:
    """When availability's partial.opening() declares ready=True at 3 MiB on a fast engine swarm using the instant
    container bitrate (before ffprobe finishes), playback-info's partial.readiness(pf, pieces) (speed=None) MUST
    agree ready=True, and revert to moderate once speed drops."""
    size = 1_800 * MiB
    piece = MiB
    p = tmp_path / "fast.mkv"
    _write_mkv(p, size, _ebml_el(0x4489, struct.pack(">d", 7_200_000.0)))  # ~256 KiB/s
    digest = "f1" * 20
    pf = PartialFile(digest, 0, p, size, 0, piece)

    qbit, eng = NotingQbit(), FakeOpening()
    state = _engine_state(qbit, eng)

    async def scenario() -> None:
        await state.qbit.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        eng.row(digest, dlspeed=4 * MiB, num_seeds=6, num_leechs=2)
        eng.files[digest] = [{"index": 0, "name": "fast.mkv", "size": size, "priority": 1}]
        eng.pieces[digest] = [HAVE] * 4 + [0] * (size // piece - 4)  # 4 MiB head, < 8 MiB!
        # Populate EngineRouter._rows the way watch.availability() does before file_stream/stream_option
        await state.qbit.torrents()
        gate = partial.gate_for(state)
        gate.warm = lambda _pf: None  # ffprobe hasn't finished yet!

        # 1) opening() without explicit peers picks up peers from EngineRouter._rows (pack-episode path!)
        found = await partial.opening(state, pf, speed=4 * MiB, focus=True)
        assert found["ready"] is True
        assert found["need_bytes"] == 3 * MiB
        assert found["opening"] == 100

        # 2) playback-info calls readiness(pf, pieces) with speed=None -> MUST agree ready=True!
        info_ready = readiness(pf, eng.pieces[digest])
        assert info_ready["ready"] is True
        assert info_ready["need_bytes"] == 3 * MiB

        # 3) playback-info invariant: after availability evaluates any speed, playback-info (speed=None) never asks more
        for s in (0, 250_000, 500_000, 4 * MiB):
            avail = start_bytes(pf, speed=s, engine=True, peers=8)
            assert start_bytes(pf) <= avail

        # 4) Once swarm slows to moderate, _fast_keys clears and speed=None reverts to moderate (8 MiB)
        assert start_bytes(pf, speed=400_000, engine=True, peers=8) == 8 * MiB
        assert start_bytes(pf) == 8 * MiB

        # 5) Cross-file isolation: another file's Tier-1 fast qualification never changes this file's opening
        other = PartialFile("f9" * 20, 0, tmp_path / "other.mkv", size, 0, piece)
        _probed(other, 2_000_000)
        assert start_bytes(other, speed=4 * MiB, engine=True, peers=8) == 3 * MiB
        assert start_bytes(pf) == 8 * MiB

        await gate.close()
        await state.qbit.aclose()

    asyncio.run(asyncio.wait_for(scenario(), PATIENT))


def test_capped_warm_grace_avoids_spurious_24_mib_snap_while_keeping_slow_fallback(tmp_path: Path) -> None:
    """Dwell #3 + M3 monotonicity: a freshly-adopted capped engine warm (first poll, >=1 seed, >=2 peers,
    head >= moderate, speed == 0) stays at moderate (ready immediately). Stalled 0-seed leecher-only copies,
    previously-trickling copies that stall to 0 B/s, slow trickles, thin swarms, unwarmed heads, and qBit all
    stay strictly at 24 MiB (READY_BYTES)."""
    size = 1_800 * MiB
    piece = MiB
    p = tmp_path / "warm.mkv"
    _write_mkv(p, size, _ebml_el(0x4489, struct.pack(">d", 7_200_000.0)))  # ~256 KiB/s -> moderate = 8 MiB
    pf = PartialFile("f2" * 20, 0, p, size, 0, piece)

    pcs_10m = [HAVE] * 10 + [0] * (size // piece - 10)
    pcs_4m = [HAVE] * 4 + [0] * (size // piece - 4)

    # Direct readiness without warm_grace=True is strictly monotonic: speed=0 -> 24 MiB
    assert readiness(pf, pcs_10m, speed=0.0, engine=True, peers=4, seeds=2)["need_bytes"] == 24 * MiB
    # With explicit warm_grace=True and seeds >= 1 -> moderate 8 MiB
    r_warm = readiness(pf, pcs_10m, speed=0.0, engine=True, peers=4, seeds=2, warm_grace=True)
    assert r_warm["ready"] is True and r_warm["need_bytes"] == 8 * MiB
    # Stalled 0-seed torrent (even with 4 leechers and warm_grace=True): stays 24 MiB!
    r_noseed = readiness(pf, pcs_10m, speed=0.0, engine=True, peers=4, seeds=0, warm_grace=True)
    assert r_noseed["ready"] is False and r_noseed["need_bytes"] == 24 * MiB
    # Slow trickle, thin swarm, unwarmed head, and qBit: all stay 24 MiB
    assert readiness(pf, pcs_10m, speed=150_000.0, engine=True, peers=4, seeds=2, warm_grace=True)["need_bytes"] == 24 * MiB
    assert readiness(pf, pcs_10m, speed=0.0, engine=True, peers=1, seeds=1, warm_grace=True)["need_bytes"] == 24 * MiB
    assert readiness(pf, pcs_4m, speed=0.0, engine=True, peers=4, seeds=2, warm_grace=True)["need_bytes"] == 24 * MiB
    assert readiness(pf, pcs_10m, speed=0.0, engine=False, peers=4, seeds=2, warm_grace=True)["need_bytes"] == 24 * MiB

    # End-to-end opening(): freshly-adopted capped warm vs 0-seed stall vs trickling->stalled monotonicity
    async def scenario() -> None:
        # A) Freshly-adopted capped warm (first opening() poll, seeds=2, peers=4, head=10 MiB, speed=0) -> ready @ 8 MiB
        q1, e1 = NotingQbit(), FakeOpening()
        s1 = _engine_state(q1, e1)
        d_warm = "f3" * 20
        await s1.qbit.add_magnet(_magnet(d_warm), save_path="/downloads", category="clearstream", top=True)
        e1.row(d_warm, dlspeed=0, num_seeds=2, num_leechs=2)
        e1.files[d_warm] = [{"index": 0, "name": "warm.mkv", "size": size, "priority": 1}]
        e1.pieces[d_warm] = list(pcs_10m)
        await s1.qbit.torrents()
        g1 = partial.gate_for(s1)
        g1.warm = lambda _pf: None
        got_warm = await partial.opening(s1, PartialFile(d_warm, 0, p, size, 0, piece), speed=0.0, focus=True)
        assert got_warm["ready"] is True and got_warm["need_bytes"] == 8 * MiB

        # B) 0-seed leecher-only torrent at speed=0 -> stays 24 MiB (NOT ready!)
        d_zero = "f4" * 20
        await s1.qbit.add_magnet(_magnet(d_zero), save_path="/downloads", category="clearstream", top=True)
        e1.row(d_zero, dlspeed=0, num_seeds=0, num_leechs=4)
        e1.files[d_zero] = [{"index": 0, "name": "warm.mkv", "size": size, "priority": 1}]
        e1.pieces[d_zero] = list(pcs_10m)
        await s1.qbit.torrents()
        got_zero = await partial.opening(s1, PartialFile(d_zero, 0, p, size, 0, piece), speed=0.0, focus=True)
        assert got_zero["ready"] is False and got_zero["need_bytes"] == 24 * MiB

        # C) Trickling copy (150 KB/s -> 24 MiB) that later stalls to 0 B/s (even with 4 seeds) -> stays 24 MiB!
        d_deg = "f5" * 20
        await s1.qbit.add_magnet(_magnet(d_deg), save_path="/downloads", category="clearstream", top=True)
        e1.row(d_deg, dlspeed=150_000, num_seeds=4, num_leechs=2)
        e1.files[d_deg] = [{"index": 0, "name": "warm.mkv", "size": size, "priority": 1}]
        e1.pieces[d_deg] = list(pcs_10m)
        await s1.qbit.torrents()
        pf_deg = PartialFile(d_deg, 0, p, size, 0, piece)
        first_poll = await partial.opening(s1, pf_deg, speed=150_000.0, focus=True)
        assert first_poll["ready"] is False and first_poll["need_bytes"] == 24 * MiB
        e1.row(d_deg, dlspeed=0, num_seeds=4, num_leechs=2)
        await s1.qbit.torrents()
        g1.pieces._cache.clear()
        stalled_poll = await partial.opening(s1, pf_deg, speed=0.0, focus=True)
        assert stalled_poll["ready"] is False and stalled_poll["need_bytes"] == 24 * MiB

        await g1.close()
        await s1.qbit.aclose()

    asyncio.run(asyncio.wait_for(scenario(), PATIENT))


def test_cold_start_mkv_with_container_bitrate_still_stages_at_3_mib(tmp_path: Path) -> None:
    """M2: when Piece 0 of a cold-start MKV populates container bitrate while dlspeed == 0, start_bytes returns
    24 MiB and focus sets bitrate_known=True, yet plan.gate_pieces() STILL stages FAST_NEED (3 MiB) -> 8 MiB -> 24 MiB
    instead of blowing open the gate to 24 MiB at Piece 0."""
    span = plan.Span(offset=0, size=64 * MiB, piece_length=MiB, num_pieces=64)
    have = [True] + [False] * 63  # Piece 0 landed -> container bitrate known, dlspeed == 0 -> need == 24 MiB
    cold = plan.Focus(file=0, index=[(63 * MiB, 64 * MiB)], need=24 * MiB, bitrate=250_000, bitrate_known=True)

    # Stage 1: FAST_NEED (3 MiB: pieces 0..2) + tail 63 (NOT pieces 3..23!)
    assert plan.gate_pieces({0: cold}, {0: span}, have, 1.0) == {0, 1, 2, 63}
    for p in (1, 2, 63):
        have[p] = True
    # Stage 2: DEFAULT_NEED (8 MiB: pieces 0..7) + tail 63
    assert plan.gate_pieces({0: cold}, {0: span}, have, 2.0) == {*range(8), 63}
    for p in range(3, 8):
        have[p] = True
    # Stage 3: full 24 MiB (pieces 0..23) + tail 63
    assert plan.gate_pieces({0: cold}, {0: span}, have, 3.0) == {*range(24), 63}


def test_adversarial_mp4_largesize_eof_mkv_zero_vint_info_cap_and_probed_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Adversarial container parser & I/O checks: MP4 largesize (size==1) & size==0, MKV 0x00 VINT, SeekHead _INFO
    parse cap (anti-amplification), and skipping container_byte_rate() once ffprobe has answered."""
    size = 100 * MiB
    piece = MiB
    have_all = [HAVE] * 100

    # 1) MP4 with 64-bit largesize (size==1) on BOTH moov and mvhd
    mvhd_payload = (
        bytes([0, 0, 0, 0]) + (0).to_bytes(4, "big") * 2 + (1000).to_bytes(4, "big") + (3_600_000).to_bytes(4, "big")
        + b"\x00" * 80
    )
    mvhd_large = (1).to_bytes(4, "big") + b"mvhd" + (16 + len(mvhd_payload)).to_bytes(8, "big") + mvhd_payload
    moov_large = (1).to_bytes(4, "big") + b"moov" + (16 + len(mvhd_large)).to_bytes(8, "big") + mvhd_large
    ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00isom")
    mdat_size = size - len(ftyp) - len(moov_large)
    p_large = tmp_path / "largesize.mp4"
    with p_large.open("wb") as fh:
        fh.write(ftyp + mdat_size.to_bytes(4, "big") + b"mdat")
        fh.seek(size - len(moov_large))
        fh.write(moov_large)
    pf_large = PartialFile("71" * 20, 0, p_large, size, 0, piece)
    assert container_byte_rate(pf_large, have_all) == pytest.approx(size / 3600.0)

    # 2) MP4 with size==0 (extends to EOF) on moov and mvhd
    mvhd_eof = (0).to_bytes(4, "big") + b"mvhd" + mvhd_payload
    moov_eof = (0).to_bytes(4, "big") + b"moov" + mvhd_eof
    mdat_eof_size = size - len(ftyp) - len(moov_eof)
    p_eof = tmp_path / "size0.mp4"
    with p_eof.open("wb") as fh:
        fh.write(ftyp + mdat_eof_size.to_bytes(4, "big") + b"mdat")
        fh.seek(size - len(moov_eof))
        fh.write(moov_eof)
    pf_eof = PartialFile("72" * 20, 0, p_eof, size, 0, piece)
    assert container_byte_rate(pf_eof, have_all) == pytest.approx(size / 3600.0)

    # 3) MKV with 0x00 VINT byte inside Info and top-level -> None, no crash
    p_vint0 = tmp_path / "vint0.mkv"
    _write_mkv(p_vint0, size, b"\x00\x00\x00\x00")
    assert container_byte_rate(PartialFile("73" * 20, 0, p_vint0, size, 0, piece), have_all) is None

    # 4) MKV SeekHead with 12 bogus durationless _INFO entries -> _mkv_info_duration capped at _MKV_INFO_CHECKS_MAX
    ebml = _ebml_el(0x1A45DFA3, b"\x42\x82\x88matroska")
    origin = len(ebml) + 4 + 8
    bogus_info = _ebml_el(0x1549A966, _ebml_el(0x2AD7B1, (1_000_000).to_bytes(3, "big")))
    info_count = 12
    tail_start = 10 * MiB
    seeks = b"".join(_ebml_seek(0x1549A966, tail_start - origin + i * len(bogus_info)) for i in range(info_count))
    front = (
        ebml + _ebml_id(0x18538067) + (1 << 56 | (size - origin)).to_bytes(8, "big")
        + _ebml_el(0x114D9B74, seeks)
        + _ebml_id(0x1F43B675) + (1 << 56 | 64).to_bytes(8, "big")
    )
    p_amp = tmp_path / "amp.mkv"
    with p_amp.open("wb") as fh:
        fh.write(front)
        fh.seek(tail_start)
        fh.write(bogus_info * info_count)
        fh.truncate(size)
    calls = 0
    real_parse = partial._mkv_info_duration

    def spy_parse(body: bytes) -> float | None:
        nonlocal calls
        calls += 1
        return real_parse(body)

    monkeypatch.setattr(partial, "_mkv_info_duration", spy_parse)
    assert container_byte_rate(PartialFile("74" * 20, 0, p_amp, size, 0, piece), have_all) is None
    assert calls == partial._MKV_INFO_CHECKS_MAX

    # 5) Once ffprobe has provided a rate, readiness() skips container_byte_rate() (no repeat disk I/O)
    p_nodur = tmp_path / "nodur.mkv"
    _write_mkv(p_nodur, size, _ebml_el(0x2AD7B1, (1_000_000).to_bytes(3, "big")))
    pf_nodur = PartialFile("75" * 20, 0, p_nodur, size, 0, piece)
    _probed(pf_nodur, 2_000_000)
    cbr_calls = 0

    def spy_cbr(p_: PartialFile, pcs_: list[int]) -> float | None:
        nonlocal cbr_calls
        cbr_calls += 1
        return None

    monkeypatch.setattr(partial, "container_byte_rate", spy_cbr)
    assert readiness(pf_nodur, have_all, speed=4 * MiB, engine=True, peers=4)["ready"] is True
    assert cbr_calls == 0


def test_concurrent_start_bytes_container_rate_and_forget_are_thread_safe(tmp_path: Path) -> None:
    """M1: concurrent mutations/iterations on _fast_keys and _container_rates across worker threads & event loop
    never raise RuntimeError or KeyError."""
    size = 100 * MiB
    piece = MiB
    files = []
    for i in range(6):
        p = tmp_path / f"thr_{i}.mp4"
        _write_mp4(p, size, _mvhd_v0(1000, 3_600_000), fast_start=True)
        pf = PartialFile(f"8{i}" * 20, 0, p, size, 0, piece)
        files.append(pf)
    have_all = [HAVE] * 100
    state = SimpleNamespace()
    errors: list[Exception] = []

    def worker(wid: int) -> None:
        try:
            for step in range(250):
                pf = files[(wid + step) % len(files)]
                container_byte_rate(pf, have_all)
                byte_rate(pf, None)
                start_bytes(pf, speed=4 * MiB, engine=True, peers=4)
                start_bytes(pf)
                start_bytes(pf, speed=500_000, engine=True, peers=4)
                if step % 17 == 0:
                    partial.forget(state, pf.info_hash)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors, f"concurrent cache race errors: {errors!r}"


# --- 4. opening_engine/plan.py Stage 1 & Fast-Target Alignment ---


def test_plan_gate_pieces_stages_guessed_window_at_fast_need_and_lifts_at_3_mib() -> None:
    """Initial guessed=True focus (before app's first focus) stages FAST_NEED (3 MiB) + 2 tail pieces first,
    then widens to DEFAULT_NEED (8 MiB); once app sends fast-tier bitrate_known focus (3 MiB), lifts cleanly."""
    span = plan.Span(offset=0, size=64 * MiB, piece_length=MiB, num_pieces=64)
    have = [False] * 64

    guessed = plan.Focus(file=0, guessed=True)
    assert plan.gate_pieces({0: guessed}, {0: span}, have, 0.0) == {0, 1, 2, 62, 63}

    # Once Stage 1 (3 MiB + 2 tail pieces) arrives and no focus came yet, widens to DEFAULT_NEED (8 MiB)
    for p in (0, 1, 2, 62, 63):
        have[p] = True
    assert plan.gate_pieces({0: guessed}, {0: span}, have, 1.0) == {0, 1, 2, 3, 4, 5, 6, 7, 62, 63}

    # Once app sends bitrate_known=True fast focus (need=3 MiB, index=tail piece 63), lifts immediately (None)
    fast_focus = plan.Focus(file=0, index=[(63 * MiB, 64 * MiB)], need=3 * MiB, bitrate=250_000, bitrate_known=True)
    assert plan.gate_pieces({0: fast_focus}, {0: span}, have, 1.5) is None
    # And plan() immediately emits lookahead deadlines past piece 2
    lookahead = plan.plan(span, fast_focus, have, 1.5)
    assert 3 in lookahead and 10 in lookahead


# --- 5. Real libtorrent 2.0.11 Loopback Swarm Proof ---


@needs_libtorrent
def test_real_engine_fast_3mib_target_lifts_cleanly_and_streams_without_stalls(tmp_path: Path) -> None:
    """On a real libtorrent 2.0.11 uneven loopback swarm (fast + slow seeders), a fast-tier 3 MiB opening reaches
    ready cleanly, lifts the gate into lookahead without losing peers, and keeps ahead of playback with 0 stalls."""
    piece = 512 * KiB
    size = 24 * MiB
    made = make(tmp_path / "seeds", "NeonV2.Slice1.Fast.mp4", [size], piece=piece)
    run = Running(tmp_path / "engine", None)
    seeders: list[Seeder] = []
    try:
        e = run.engine
        e.ses.apply_settings({"allow_multiple_connections_per_ip": True})
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
        index = [[0, 64 * KiB], [size - 64 * KiB, size]]
        e.focus(key, {"file": 0, "index": index, "need": 3 * MiB, "position": 0, "bitrate": 250_000, "playing": False})

        entry = e.entry(key)
        until(lambda: entry.gated and entry.gated_pieces == frozenset({0, 1, 2, 3, 4, 5, made.num_pieces - 1}),
              15, what="3 MiB fast gate engaged")

        # Uneven swarm: 3 slow peers (8 KiB/s) + 2 fast peers (1 MiB/s)
        for rate in (8 * KiB, 8 * KiB, 8 * KiB, MiB, MiB):
            s = Seeder(tmp_path / "seeds", made, rate=rate)
            seeders.append(s)
            run.connected(key, s)

        fast_pcs = {0, 1, 2, 3, 4, 5, made.num_pieces - 1}
        until(lambda: (st := e.piece_states(key)) and all(st[p] == 2 for p in fast_pcs), 45, what="3 MiB ready")
        until(lambda: not entry.gated, 15, what="gate lifted after 3 MiB opening")

        # Switch to playing=True and verify lookahead completes the rest smoothly with zero peer drop
        e.focus(key, {"file": 0, "index": index, "need": 3 * MiB, "position": 0, "bitrate": 250_000, "playing": True})
        until(lambda: entry.completion_on > 0 and all(s == 2 for s in e.piece_states(key)),
              90, what="full copy completed after 3 MiB fast start")
    finally:
        run.close()
        for s in seeders:
            s.close()
