"""Streaming Slice D (Backend): <20 ms VOD keyframe index, event-loop unblock & startup speed.

Deterministic fail-before / pass-after tests using synthetic ffmpeg-generated MP4/MKV fixtures (zero
copyrighted media) covering P1-6, P1-7, P1-8, P1-9, P1-13, and P2 VOD cache accounting + LAN keep-alive.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.requests import Request

from app import partial, serve, transcode, vod
from app.db import Database
from app.routers import media
from tests.test_transcode import MKV, _probe


def _ffprobe_only_index(path: Path, duration: float) -> tuple[tuple[float, ...], tuple[float, ...]]:
    orig = vod._fast_copy_index
    vod._fast_copy_index = lambda _p, _d: None
    try:
        return vod._copy_index(path, duration, budget=60.0)
    finally:
        vod._fast_copy_index = orig


# --------------------------------------------------------------------------- P1-8: fast MP4/MKV keyframe index


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
@pytest.mark.parametrize(("name", "ffmpeg_args"), [
    ("h264_faststart_23976.mp4",
     ["-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24000/1001", "-f", "lavfi", "-i", "sine=r=48000",
      "-t", "40", "-c:v", "libx264", "-preset", "ultrafast", "-bf", "3", "-g", "48", "-c:a", "aac",
      "-movflags", "+faststart"]),
    ("h264_moov_tail_24.mp4",
     ["-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24", "-f", "lavfi", "-i", "sine=r=48000",
      "-t", "40", "-c:v", "libx264", "-preset", "ultrafast", "-bf", "2", "-g", "48", "-c:a", "aac"]),
    ("hevc_bframes_23976.mp4",
     ["-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24000/1001", "-f", "lavfi", "-i", "sine=r=48000",
      "-t", "40", "-c:v", "libx265", "-preset", "ultrafast",
      "-x265-params", "pools=1:frame-threads=1:log-level=error", "-g", "48", "-c:a", "aac"]),
    ("h264_cues_23976.mkv",
     ["-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24000/1001", "-f", "lavfi", "-i", "sine=r=48000",
      "-t", "40", "-c:v", "libx264", "-preset", "ultrafast", "-bf", "3", "-g", "48", "-c:a", "aac"]),
    ("hevc_cues_24.mkv",
     ["-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24", "-f", "lavfi", "-i", "sine=r=48000",
      "-t", "40", "-c:v", "libx265", "-preset", "ultrafast",
      "-x265-params", "pools=1:frame-threads=1:log-level=error", "-g", "48", "-c:a", "aac"]),
])
def test_p1_8_fast_mp4_and_mkv_keyframe_index_matches_ffprobe_without_spawning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, ffmpeg_args: list[str],
) -> None:
    src = tmp_path / name
    subprocess.run(  # noqa: S603 - synthetic local test fixture
        [shutil.which("ffmpeg") or "ffmpeg", "-v", "error", *ffmpeg_args, str(src)], check=True,
    )
    duration = float(transcode._run_ffprobe(src)["format"]["duration"])
    expected = _ffprobe_only_index(src, duration)

    monkeypatch.setattr(vod.subprocess, "run", lambda *_a, **_k: pytest.fail("fast parser must not call ffprobe"))
    t0 = time.perf_counter()
    got = vod._copy_index(src, duration)
    elapsed_ms = round((time.perf_counter() - t0) * 1000)

    assert len(got[0]) == len(expected[0]) and len(got[1]) == len(expected[1])
    max_diff_ms = max(round(abs(a - b) * 1000) for a, b in zip(got[0], expected[0], strict=True))
    assert max_diff_ms <= 5, f"{name}: boundary mismatch {max_diff_ms} ms"
    assert elapsed_ms < 1_000


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
def test_p1_8_fallback_to_ffprobe_when_stss_or_cues_absent(tmp_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    # Fragmented MP4 has mvex and no stss in moov -> must fall back cleanly to ffprobe.
    fmp4 = tmp_path / "frag.mp4"
    subprocess.run([  # noqa: S603 - synthetic local test fixture
        ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24",
        "-t", "20", "-c:v", "libx264", "-preset", "ultrafast", "-g", "48",
        "-movflags", "+frag_keyframe+empty_moov", str(fmp4),
    ], check=True)
    dur_fmp4 = float(transcode._run_ffprobe(fmp4)["format"]["duration"])
    assert vod._fast_copy_index(fmp4, dur_fmp4) is None
    bounds, seeks = vod._copy_index(fmp4, dur_fmp4)
    assert bounds[0] == 0.0 and bounds[-1] == dur_fmp4 and len(seeks) == len(bounds) - 1

    # MKV with no Cues element (-cues_to_front 0 + SeekHead Cues pointer stripped) -> falls back to ffprobe.
    mkv = tmp_path / "no_cues.mkv"
    subprocess.run([  # noqa: S603 - synthetic local test fixture
        ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24",
        "-t", "20", "-c:v", "libx264", "-preset", "ultrafast", "-g", "48", str(mkv),
    ], check=True)
    raw_mkv = bytearray(mkv.read_bytes())
    cues_id = b"\x1c\x53\xbb\x6b"
    pos = raw_mkv.find(cues_id)
    assert pos != -1
    # Replace SeekHead's Cues reference and the Cues element ID with Void (0xEC) so Cues is absent.
    raw_mkv = bytearray(bytes(raw_mkv).replace(cues_id, b"\x1c\x53\xbb\x6c"))
    mkv.write_bytes(bytes(raw_mkv))
    dur_mkv = float(transcode._run_ffprobe(mkv)["format"]["duration"])
    assert vod._fast_copy_index(mkv, dur_mkv) is None
    bounds_m, seeks_m = vod._copy_index(mkv, dur_mkv)
    assert bounds_m[0] == 0.0 and bounds_m[-1] == dur_mkv and len(seeks_m) == len(bounds_m) - 1


def test_p1_8_over_7h_fallback_chunks_read_intervals_and_avoids_e2big(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """8-hour video (28,800 s): before, one 143 KiB -read_intervals arg tripped Linux E2BIG -> _NO_COPY."""
    arg_sizes: list[int] = []

    def fake_ffprobe(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        intervals = args[args.index("-read_intervals") + 1]
        arg_sizes.append(len(intervals.encode()))
        assert len(intervals.encode()) < 65_536, "must stay well under Linux MAX_ARG_STRLEN (128 KiB)"
        points = [float(item.split("%", 1)[0]) for item in intervals.split(",")]
        packets = [{"pts_time": f"{int(t // 2) * 2:.6f}", "flags": "K_"} for t in points]
        return subprocess.CompletedProcess(
            args, 0, json.dumps({"format": {"start_time": "0.0"}, "packets": packets}).encode(),
        )

    monkeypatch.setattr(vod.subprocess, "run", fake_ffprobe)
    boundaries, seeks = vod._copy_index(tmp_path / "eight_hours.mkv", 28_800.0, budget=60.0)
    assert len(arg_sizes) >= 8, "8-hour fallback must be chunked across multiple bounded invocations"
    assert boundaries[0] == 0.0 and boundaries[-1] == 28_800.0
    assert len(seeks) == len(boundaries) - 1 and len(seeks) > 4000


@pytest.mark.anyio
async def test_p1_8_live_play_has_priority_slot_over_background_index_ahead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    bg1_entered = threading.Event()
    bg_release = threading.Event()
    bg_started: list[str] = []

    def fake_copy_index(path: Path, duration: float, _budget: float, _prefix: tuple[str, ...] = ()) -> tuple[Any, Any]:
        if path.name.startswith("bg"):
            bg_started.append(path.name)
            bg1_entered.set()
            assert bg_release.wait(10), "background task leaked"
        return (0.0, 6.0, duration), (0.0, 7.0)

    monkeypatch.setattr(vod, "_copy_index", fake_copy_index)
    bg1, bg2, live = tmp_path / "bg1.mkv", tmp_path / "bg2.mkv", tmp_path / "live.mkv"
    for p in (bg1, bg2, live):
        p.write_bytes(b"fixture")
    info = transcode.plan(_probe(MKV), "video/x-matroska")

    t1 = asyncio.create_task(vod.index_ahead(bg1, info, (7, 1.0)))
    t2 = asyncio.create_task(vod.index_ahead(bg2, info, (7, 1.0)))
    try:
        assert await asyncio.to_thread(bg1_entered.wait, 5)
        await asyncio.sleep(0)
        # Only 1 background job enters _index_slots; the 2nd slot stays free for live Play!
        session = await asyncio.wait_for(vod.start(live, info, 0.0, 0, tmp_path / "hls"), timeout=5)
        assert session.info["copy_video"] is True
        assert len(bg_started) == 1, "at most 1 background index_ahead may hold an index slot at a time"
        await vod.stop(session.id)
    finally:
        bg_release.set()
        await asyncio.gather(t1, t2)


def test_p1_8_vod_index_rows_survive_probe_cache_plan_eviction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    monkeypatch.setattr(vod, "_db", db)
    monkeypatch.setattr(transcode, "PROBE_STORE_ENTRIES", 3)

    idx_key = ("/media/film.mkv", 1000, 1.0, 120.0)
    vod._store_index(idx_key, ((0.0, 6.0, 120.0), (0.0, 7.0)))
    with db.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO probe_cache(cache_key, plan, created_at) VALUES(?,?,?)",
                     (transcode._cuda_lost_key(("/media/film.mkv", 1000, 1.0)), "1", 1.0))

    # Write 6 transcode plans past PROBE_STORE_ENTRIES=3 -> only plan rows are pruned.
    for i in range(6):
        transcode._put_plan(db, (f"/media/other{i}.mkv", 500 + i, 1.0, "video/x-matroska", False), {"mode": "remux"})

    assert vod._load_index(idx_key) == ((0.0, 6.0, 120.0), (0.0, 7.0))
    with db.connect() as conn:
        cuda_row = conn.execute("SELECT 1 FROM probe_cache WHERE cache_key=?",
                                (transcode._cuda_lost_key(("/media/film.mkv", 1000, 1.0)),)).fetchone()
        plan_rows = conn.execute(
            f"SELECT COUNT(*) FROM probe_cache WHERE {transcode._PLAN_ROW_FILTER}",  # noqa: S608
        ).fetchone()[0]
    assert cuda_row is not None
    assert plan_rows == 3


# --------------------------------------------------------------------------- P1-7: eliminate double GOP read


def test_p1_7_scan_locked_skips_full_gop_reads_when_offset_known(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In _scan_locked: GOP 0 reads only the small moof header; GOPs 1..N are not opened at all."""
    # Minimal valid init.mp4 (moov -> trak -> tkhd + mdia(hdlr=vide, mdhd)) and moof+mdat GOPs.
    def box(kind: bytes, body: bytes) -> bytes:
        return (len(body) + 8).to_bytes(4, "big") + kind + body

    tkhd = box(b"tkhd", b"\x00" * 12 + (1).to_bytes(4, "big") + b"\x00" * 68)
    hdlr = box(b"hdlr", b"\x00" * 8 + b"vide" + b"\x00" * 12)
    mdhd = box(b"mdhd", b"\x00" * 12 + (1000).to_bytes(4, "big") + b"\x00" * 8)
    init = box(b"moov", box(b"trak", tkhd + box(b"mdia", hdlr + mdhd)))

    def make_gop(tfdt_ms: int, payload_bytes: int = 256 * 1024) -> bytes:
        tfhd = box(b"tfhd", b"\x00" * 4 + (1).to_bytes(4, "big"))
        tfdt = box(b"tfdt", b"\x00" * 4 + tfdt_ms.to_bytes(4, "big"))
        moof = box(b"moof", box(b"traf", tfhd + tfdt))
        mdat = box(b"mdat", b"\x00" * payload_bytes)
        return moof + mdat

    run_dir = tmp_path / "run00000"
    run_dir.mkdir()
    (run_dir / "init.mp4").write_bytes(init)
    (run_dir / "gop000000.m4s").write_bytes(make_gop(0))
    (run_dir / "gop000001.m4s").write_bytes(make_gop(3000))
    (run_dir / "gop000002.m4s").write_bytes(make_gop(6000))
    (run_dir / "index.m3u8").write_text(
        "#EXTM3U\n#EXTINF:3.0,\ngop000000.m4s\n#EXTINF:3.0,\ngop000001.m4s\n#EXTINF:3.0,\ngop000002.m4s\n",
    )

    session = vod.VodSession("s1", tmp_path / "m.mkv", {"copy_video": True}, 0, tmp_path,
                             (0.0, 6.0, 9.0), 0.0, (0.0, 7.0))
    run = vod._Run(0, run_dir, SimpleNamespace(returncode=None), copy=True)

    full_reads: list[str] = []
    real_read_bytes = Path.read_bytes

    def spy_read_bytes(self: Path) -> bytes:
        full_reads.append(self.name)
        return real_read_bytes(self)

    opened_gops: list[str] = []
    real_open = Path.open

    def spy_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name.startswith("gop"):
            opened_gops.append(self.name)
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", spy_read_bytes)
    monkeypatch.setattr(Path, "open", spy_open)

    vod._scan_locked(session, run)
    assert len(run.gops) == 3 and run.high == 1
    assert [n for n in full_reads if n.startswith("gop")] == [], "must never call read_bytes() on GOP files in scan"
    assert opened_gops == ["gop000000.m4s"], "only GOP 0 header should be opened to calibrate run.base"


# --------------------------------------------------------------------------- P1-6 & P2: event-loop unblock + cache leak


@pytest.mark.anyio
async def test_p1_6_heavy_vod_and_transcode_work_runs_off_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop_tid = threading.get_ident()
    seen_tids: dict[str, int] = {}

    # 1. ensure_segment_options_flag runs off the event loop.
    monkeypatch.setattr(transcode, "_segment_options_flag", None)

    def fake_muxer_help(_muxer: str) -> str:
        seen_tids["segment_options_flag"] = threading.get_ident()
        return "  -hls_segment_options  ...\n"

    monkeypatch.setattr(transcode, "_muxer_help", fake_muxer_help)
    assert await transcode.ensure_segment_options_flag() == "-hls_segment_options"
    assert seen_tids["segment_options_flag"] != loop_tid

    # 2. vod.ended_async runs transcode.ended_well off the event loop when status_lost is True.
    proc = SimpleNamespace(returncode=transcode.LOST_STATUS, pid=424242)
    monkeypatch.setattr(transcode, "_lost_pids", {424242})

    def fake_ended_well(_p: Any, _d: Path) -> bool:
        seen_tids["ended_well"] = threading.get_ident()
        return True

    monkeypatch.setattr(transcode, "ended_well", fake_ended_well)
    session = vod.VodSession("s-loop", tmp_path / "m.mkv", {"copy_video": False}, 0, tmp_path,
                             (0.0, 6.0), 0.0, (0.0,))
    session.run = vod._Run(0, tmp_path, proc, copy=False, high=0)
    assert await vod.ended_async(session) is False
    assert seen_tids["ended_well"] != loop_tid

    # 3. _from_run executes _read_fragment_media and _movie_timestamps off the event loop.
    run_dir = tmp_path / "run0"
    run_dir.mkdir()
    (run_dir / "seg00000.m4s").write_bytes(b"raw-media")
    session2 = vod.VodSession("s-loop2", tmp_path / "m.mkv", {"copy_video": False}, 0, tmp_path,
                              (0.0, 6.0), 0.0, (0.0,))
    run2 = vod._Run(0, run_dir, SimpleNamespace(returncode=0), copy=False, init=b"init", high=0)
    session2.run = run2

    real_read_media = vod._read_fragment_media

    def spy_read_media(*args: Any) -> tuple[bytes, bytes, float]:
        seen_tids["read_media"] = threading.get_ident()
        return real_read_media(*args)

    def spy_movie_ts(_init: bytes, media_bytes: bytes, _offset: float) -> bytes:
        seen_tids["movie_timestamps"] = threading.get_ident()
        return media_bytes

    monkeypatch.setattr(vod, "_read_fragment_media", spy_read_media)
    monkeypatch.setattr(vod, "_movie_timestamps", spy_movie_ts)
    monkeypatch.setattr(vod, "_scan", lambda _s, _r: None)
    got_init, got_media = await vod._from_run(session2, 0)
    assert (got_init, got_media) == (b"init", b"raw-media")
    assert seen_tids["read_media"] != loop_tid
    assert seen_tids["movie_timestamps"] != loop_tid

    # 4. _trim_account_to_share runs account_share inside the worker thread, not on the loop.
    def spy_account_share(_root: Path) -> int:
        seen_tids["account_share"] = threading.get_ident()
        return 1024

    monkeypatch.setattr(transcode, "account_share", spy_account_share)
    monkeypatch.setattr(transcode, "trim_account", lambda _acc, _sh: 0)
    await asyncio.to_thread(transcode._trim_account_to_share, "a", tmp_path)
    assert seen_tids["account_share"] != loop_tid


def test_p2_vod_remember_subtracts_replaced_key_size(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vod, "CACHE_BYTES", 100)
    vod._cache.clear()
    vod._cache_size = 0
    try:
        vod._remember(("s", 0), (b"i" * 10, b"m" * 40))  # 50 bytes
        vod._remember(("s", 1), (b"i" * 10, b"m" * 30))  # 40 bytes -> total 90
        # Replacing ("s", 0) with 50 bytes must NOT leak 50 bytes and evict ("s", 1)!
        for _ in range(5):
            vod._remember(("s", 0), (b"i" * 10, b"m" * 40))
        assert ("s", 0) in vod._cache and ("s", 1) in vod._cache
        actual = sum(len(a) + len(b) for a, b in vod._cache.values())
        assert vod._cache_size == actual == 90
    finally:
        vod._cache.clear()
        vod._cache_size = 0


# --------------------------------------------------------------------------- P1-13: seeks, SIGCONT, wanted, 0-1, 410


@pytest.mark.anyio
async def test_p1_13_immediate_sigcont_and_wanted_non_regression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    signals: list[int] = []

    class FakeProc:
        returncode = None

        def send_signal(self, sig: int) -> None:
            signals.append(sig)

    run_dir = tmp_path / "run0"
    run_dir.mkdir()
    (run_dir / "seg00010.m4s").write_bytes(b"seg10")
    session = vod.VodSession("s-wake", tmp_path / "m.mkv", {"copy_video": False}, 0, tmp_path,
                             tuple(float(i * 6) for i in range(60)), 0.0, tuple(float(i * 6) for i in range(59)))
    run = vod._Run(0, run_dir, FakeProc(), copy=False, init=b"init", high=10, paused=True)
    session.run = run
    session.wanted = 10

    monkeypatch.setattr(vod, "_scan", lambda _s, _r: None)
    monkeypatch.setattr(vod, "_movie_timestamps", lambda _i, m, _o: m)

    # 1. Immediate SIGCONT on _from_run when paused and within RUN_AHEAD.
    await vod._from_run(session, 10)
    assert signals == [signal.SIGCONT] and run.paused is False

    # 2. Cached older segment or out-of-order init must NOT regress session.wanted.
    vod._remember((session.id, 1), (b"init1", b"seg1"))
    session.wanted = 50
    try:
        assert await vod.file(session, "init00001.mp4") == b"init1"
        assert session.wanted == 50, "out-of-order cached init must not regress session.wanted"
        assert await vod.file(session, "seg00001.m4s") == b"seg1"
        assert session.wanted == 50, "cached older segment must not regress session.wanted"
    finally:
        vod._cache.clear()
        vod._cache_size = 0


def test_p1_13_safari_0_1_probe_does_not_spend_start_priority(authed: Any) -> None:
    """Safari's Range: bytes=0-1 must keep warm_probe False yet never increment session.served or drop start priority."""
    req_0_1 = Request({"type": "http", "method": "GET", "path": "/", "headers": [(b"range", b"bytes=0-1")]})
    assert media.warm_probe(req_0_1) is False
    assert media.safari_probe(req_0_1) is True

    session = vod.VodSession("s-safari", Path("/x.mkv"), {"copy_video": True}, 0, Path("/tmp"),
                             (0.0, 6.0, 12.0, 18.0), 0.0, (0.0, 7.0, 13.0), account="admin")
    vod._sessions[session.id] = session
    for idx in (0, 1):
        vod._remember((session.id, idx), (b"init", bytes(range(200))))
    try:
        # Two Safari 0-1 probes must NOT exhaust STARTED_FRAGMENTS=2!
        for idx in (0, 1):
            r = authed.get(f"/api/media/hls/{session.id}/seg{idx:05d}.m4s", headers={"Range": "bytes=0-1"})
            assert r.status_code == 206 and r.content == b"\x00\x01"
        assert session.served == 0
        assert vod.starting("other-session") is True, "start priority must still hold after 0-1 probes"
        # Two real fragment fetches do finish start priority.
        for idx in (0, 1):
            assert authed.get(f"/api/media/hls/{session.id}/seg{idx:05d}.m4s").status_code == 200
        assert session.served == 2
        assert vod.starting("other-session") is False
    finally:
        vod._sessions.pop(session.id, None)
        vod._cache.clear()
        vod._cache_size = 0


def test_p1_13_event_hls_file_response_returns_410_on_concurrent_prune(
    authed: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If prune() unlinks an event-HLS segment after transcode.hls_file resolves it, answer 410 instead of 500."""
    seg = tmp_path / "seg00000.m4s"
    session = transcode.HlsSession(
        "evt-prune", 1, tmp_path, SimpleNamespace(returncode=None, stderr_tail=""),
        account="admin", signin="sig",
    )
    transcode._hls[session.id] = session

    drop_session = False

    async def raced_hls_file(sid: str, _name: str, kept: bool = False) -> tuple[transcode.HlsSession, Path]:
        assert sid == session.id
        if drop_session:
            transcode._hls.pop(session.id, None)
        # Simulate prune() unlinking the file right as transcode.hls_file hands the path back.
        return session, seg

    monkeypatch.setattr(transcode, "hls_file", raced_hls_file)
    try:
        r = authed.get(f"/api/media/hls/{session.id}/seg00000.m4s")
        assert r.status_code == 410, f"expected clean 410 on concurrent prune, got {r.status_code}: {r.text}"
        # If the session itself ended between transcode.hls_file and FileResponse.__call__, answer 404 instead of 500.
        drop_session = True
        r404 = authed.get(f"/api/media/hls/{session.id}/seg00000.m4s")
        assert r404.status_code == 404
    finally:
        transcode._hls.pop(session.id, None)


# --------------------------------------------------------------------------- P1-9: probe dedup, dual plan, known_finished


@pytest.mark.anyio
async def test_p1_9_concurrent_and_dual_hevc_probes_run_single_ffprobe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"fixture")
    stamp = (src.stat().st_size, src.stat().st_mtime)

    entered = threading.Event()
    release = threading.Event()
    calls: list[Path] = []

    def slow_ffprobe(path: Path) -> dict[str, Any]:
        calls.append(path)
        entered.set()
        assert release.wait(10)
        return _probe(MKV, vcodec="hevc", pix="yuv420p10le")

    monkeypatch.setattr(transcode, "_run_ffprobe", slow_ffprobe)
    transcode._probe_cache.clear()
    transcode._probe_running.clear()

    # 3 concurrent callers (Play hevc=True, subtitles/credits hevc=False, second Play hevc=False) -> 1 ffprobe!
    t1 = asyncio.create_task(transcode.probe(src, "video/x-matroska", hevc=True, stamp=stamp, db=db))
    t2 = asyncio.create_task(transcode.probe(src, "video/x-matroska", hevc=False, stamp=stamp, db=db))
    t3 = asyncio.create_task(transcode.probe(src, "video/x-matroska", hevc=False, stamp=stamp, db=db))
    assert await asyncio.to_thread(entered.wait, 5)
    release.set()
    r1, r2, r3 = await asyncio.gather(t1, t2, t3)
    assert len(calls) == 1, f"expected 1 deduped ffprobe, saw {len(calls)}"
    assert r1["mode"] == "remux" and r2["mode"] == "transcode" and r3["mode"] == "transcode"
    assert not transcode._probe_running

    # Restart (clear memory cache): BOTH hevc=True and hevc=False are already stored in SQLite -> 0 new ffprobes!
    transcode._probe_cache.clear()
    assert (await transcode.probe(src, "video/x-matroska", hevc=True, stamp=stamp, db=db))["mode"] == "remux"
    assert (await transcode.probe(src, "video/x-matroska", hevc=False, stamp=stamp, db=db))["mode"] == "transcode"
    assert len(calls) == 1


@pytest.mark.anyio
async def test_p1_9_partial_source_skips_qbit_for_known_finished_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = SimpleNamespace()
    row = {"id": 42, "root_index": 0, "kind": "video", "rel_path": "film.mkv", "size": 1234, "mtime": 99.0}
    media._finished_seen(state, row, keep=False)

    async def fail_find(*_a: Any, **_k: Any) -> Any:
        pytest.fail("_partial_source must skip partial.find for a file already in _known_finished")

    monkeypatch.setattr(partial, "find", fail_find)
    assert await media._partial_source(state, tmp_path / "film.mkv", row) == (None, None, None)


def test_p2_direct_keep_alive_covers_vod_fragments_and_saves() -> None:
    assert serve.DIRECT_KEEP_ALIVE >= 30
    assert serve.DIRECT_KEEP_ALIVE < serve.PROXY_KEEP_ALIVE


# --------------------------------------------------------------------------- Round 2 review regression tests


@pytest.mark.anyio
async def test_r2_probe_mixed_hevc_concurrent_sqlite_hit_and_tiny_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Must-Fix #1 + Nit #6: concurrent mixed-hevc SQLite hit returns each caller's own variant without KeyError."""
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    src = tmp_path / "hevc.mkv"
    src.write_bytes(b"x" * 1000)
    stamp = (src.stat().st_size, src.stat().st_mtime)
    raw = _probe(MKV, vcodec="hevc", pix="yuv420p10le")
    # Pre-store ONLY hevc=False in SQLite (simulating an older DB with one variant and no video.bit_rate).
    plan_f = transcode.plan(raw, "video/x-matroska", hevc=False)
    plan_f = plan_f | {"video": {k: v for k, v in plan_f["video"].items() if k != "bit_rate"}}
    key_f = (str(src), stamp[0], stamp[1], "video/x-matroska", False)
    transcode._store_plan(db, key_f, plan_f)

    entered = threading.Event()
    release = threading.Event()
    real_load = transcode._load_plans_marked

    def slow_load(d: Any, ck: tuple[Any, ...]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        if ck[-1] is False:
            entered.set()
            assert release.wait(10)
        return real_load(d, ck)

    ffprobe_calls = 0

    def fake_ffprobe(_path: Path) -> dict[str, Any]:
        nonlocal ffprobe_calls
        ffprobe_calls += 1
        return raw

    monkeypatch.setattr(transcode, "_load_plans_marked", slow_load)
    monkeypatch.setattr(transcode, "_run_ffprobe", fake_ffprobe)
    monkeypatch.setattr(transcode, "PROBE_CACHE_ENTRIES", 1)
    transcode._probe_cache.clear()
    transcode._probe_running.clear()

    t_false = asyncio.create_task(transcode.probe(src, "video/x-matroska", hevc=False, stamp=stamp, db=db))
    assert await asyncio.to_thread(entered.wait, 5)
    t_true = asyncio.create_task(transcode.probe(src, "video/x-matroska", hevc=True, stamp=stamp, db=db))
    await asyncio.sleep(0)
    release.set()
    res_f, res_t = await asyncio.gather(t_false, t_true)
    assert res_f["mode"] == "transcode" and res_t["mode"] == "remux"
    assert ffprobe_calls == 1 and not transcode._probe_running
    assert "bit_rate" in res_f["video"]

    # Now BOTH variants are in SQLite (strip bit_rate from sibling too): concurrent mixed-hevc join runs 0 ffprobes.
    key_t = (str(src), stamp[0], stamp[1], "video/x-matroska", True)
    plan_t = transcode._load_plan(db, key_t)
    assert plan_t is not None
    transcode._store_plan(db, key_t, plan_t | {"video": {k: v for k, v in plan_t["video"].items() if k != "bit_rate"}})
    transcode._probe_cache.clear()
    entered.clear()
    release.clear()
    monkeypatch.setattr(transcode, "PROBE_CACHE_ENTRIES", 8)

    t_f2 = asyncio.create_task(transcode.probe(src, "video/x-matroska", hevc=False, stamp=stamp, db=db))
    assert await asyncio.to_thread(entered.wait, 5)
    t_t2 = asyncio.create_task(transcode.probe(src, "video/x-matroska", hevc=True, stamp=stamp, db=db))
    await asyncio.sleep(0)
    release.set()
    res_f2, res_t2 = await asyncio.gather(t_f2, t_t2)
    assert res_f2["mode"] == "transcode" and res_t2["mode"] == "remux"
    assert ffprobe_calls == 1, "both variants loaded from SQLite in one join with 0 new ffprobes"
    assert "bit_rate" in res_f2["video"] and "bit_rate" in res_t2["video"]


@pytest.mark.anyio
async def test_r2_vod_seek_splice_guards_scrub_back_and_far_forward_prefetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Must-Fix #2: (a) re-encode never splices on scrub-back; (a') stream-copy keeps LRU on scrub-back;
    (b) active run never serves stale forward cache entries beyond +3 (index >= active.start)."""
    bounds = tuple(float(i * 6) for i in range(20))
    seeks = bounds[:-1]
    copy_info = {"copy_video": True, "copy_audio": True, "audio": [{"codec": "aac", "channels": 2}]}
    reenc_info = {"copy_video": False, "copy_audio": False, "audio": [{"codec": "ac3", "channels": 6}]}

    generated: list[tuple[str, int]] = []

    async def fake_generate(session: vod.VodSession, index: int) -> tuple[bytes, bytes]:
        generated.append((session.id, index))
        frag = (b"init", f"fresh-{index}".encode())
        assert session.run is not None
        if vod._remember((session.id, index), frag):
            session.cached_runs[index] = session.run.token
        return frag

    monkeypatch.setattr(vod, "_generate", fake_generate)
    vod._cache.clear()
    vod._cache_size = 0
    try:
        # (a') + (b): Stream-copy session keeps distant backward cache (< active.start), but rejects stale
        # forward cache entries at ANY index >= active.start (including +4 / index 10 when start=6, high=6).
        s_copy = vod.VodSession("s-copy", tmp_path / "m.mp4", copy_info, 0, tmp_path, bounds, 0.0, seeks)
        run1 = vod._Run(0, tmp_path / "r1", SimpleNamespace(returncode=None), copy=True, high=10)
        run3 = vod._Run(6, tmp_path / "r3", SimpleNamespace(returncode=None), copy=True, high=6)
        s_copy.run = run3
        vod._remember((s_copy.id, 1), (b"init", b"old-1"))
        vod._remember((s_copy.id, 10), (b"init", b"old-10"))
        s_copy.cached_runs[1] = run1.token
        s_copy.cached_runs[10] = run1.token

        assert await vod.file(s_copy, "seg00001.m4s") == b"old-1", "stream-copy scrub-back hits LRU"
        assert generated == []
        assert await vod.file(s_copy, "seg00010.m4s") == b"fresh-10", "forward prefetch >= active.start must regenerate"
        assert generated == [(s_copy.id, 10)]

        # (a): Re-encoded session NEVER serves stale earlier-run fragments on scrub-back (prevents 21-27 ms splice).
        s_enc = vod.VodSession("s-enc", tmp_path / "m.mkv", reenc_info, 0, tmp_path, bounds, 0.0, seeks)
        run_old = vod._Run(0, tmp_path / "ro", SimpleNamespace(returncode=None), copy=False, high=2)
        run_new = vod._Run(8, tmp_path / "rn", SimpleNamespace(returncode=None), copy=False, high=8)
        s_enc.run = run_new
        vod._remember((s_enc.id, 1), (b"init", b"stale-1"))
        s_enc.cached_runs[1] = run_old.token
        assert await vod.file(s_enc, "seg00001.m4s") == b"fresh-1"
        assert (s_enc.id, 1) in generated
    finally:
        vod._cache.clear()
        vod._cache_size = 0


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
def test_r2_truncated_mkv_cues_returns_none_instead_of_partial_keyframes(tmp_path: Path) -> None:
    """Must-Fix #3: truncated/malformed Cues must return None (triggering ffprobe fallback), never partial cues."""
    mkv = tmp_path / "trunc.mkv"
    subprocess.run([  # noqa: S603 - synthetic local test fixture
        shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24",
        "-t", "30", "-c:v", "libx264", "-preset", "ultrafast", "-g", "48", str(mkv),
    ], check=True)
    raw = bytearray(mkv.read_bytes())
    cues_at = raw.rfind(b"\x1c\x53\xbb\x6b")
    assert cues_at != -1
    # Corrupt the last CuePoint's length byte inside Cues so its child overruns e_end (truncated CuePoint).
    last_cp = raw.rfind(b"\xbb", cues_at + 4)
    assert last_cp != -1 and last_cp + 1 < len(raw)
    raw[last_cp + 1] = 0xFE  # declares 126 bytes of CuePoint payload past end of Cues
    mkv.write_bytes(bytes(raw))
    with mkv.open("rb") as fh:
        assert vod._mkv_keyframes(fh, len(raw)) is None


def test_r2_unsorted_mp4_stss_with_zero_sample_rejected(tmp_path: Path) -> None:
    """Must-Fix #4: unsorted stss (5, 0) must be sorted before checking sync_samples[0] < 1."""
    import io
    import struct

    def box(kind: bytes, body: bytes) -> bytes:
        return (len(body) + 8).to_bytes(4, "big") + kind + body

    ftyp = box(b"ftyp", b"isom\x00\x00\x02\x00isom")
    mvhd = box(b"mvhd", b"\x00" * 12 + struct.pack(">I", 1000) + b"\x00" * 80)
    hdlr = box(b"hdlr", b"\x00" * 8 + b"vide" + b"\x00" * 12)
    mdhd = box(b"mdhd", b"\x00" * 12 + struct.pack(">I", 24) + b"\x00" * 8)
    stts = box(b"stts", struct.pack(">IIII", 0, 1, 100, 1))
    stss = box(b"stss", struct.pack(">IIII", 0, 2, 5, 0))  # unsorted, contains invalid sample 0
    moov = box(b"moov", mvhd + box(b"trak", box(b"mdia", hdlr + mdhd + box(b"minf", box(b"stbl", stts + stss)))))
    data = ftyp + moov
    assert vod._mp4_keyframes(io.BytesIO(data), len(data)) is None


def test_r2_keyframes_to_index_keeps_strict_half_second_preroll_guard() -> None:
    """Must-Fix #5: ambiguous dense keyframes (<0.5 s apart) must return None to fall back to ffprobe."""
    dense = [i * 0.3 for i in range(100)]
    assert vod._keyframes_to_index(dense, 30.0) is None


@pytest.mark.anyio
async def test_r2_ended_async_ignores_concurrent_close_or_seek(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Must-Fix #6: if session closes or seeks while ended_well runs off-loop, do not record false 'encoder' stop."""
    entered = threading.Event()
    release = threading.Event()

    def slow_ended_well(_p: Any, _d: Path) -> bool:
        entered.set()
        assert release.wait(10)
        return False

    monkeypatch.setattr(transcode, "ended_well", slow_ended_well)
    monkeypatch.setattr(transcode, "_lost_pids", {7771, 7772})

    # Case 1: session closes while ended_well is in flight.
    s1 = vod.VodSession("s-close-race", tmp_path / "m.mkv", {"copy_video": False}, 0, tmp_path,
                        (0.0, 6.0), 0.0, (0.0,))
    s1.run = vod._Run(0, tmp_path, SimpleNamespace(returncode=transcode.LOST_STATUS, pid=7771), copy=False, high=0)
    t1 = asyncio.create_task(vod.ended_async(s1))
    assert await asyncio.to_thread(entered.wait, 5)
    s1.closed = True
    release.set()
    assert await t1 is False
    assert transcode._stopped.get(s1.id) is None

    # Case 2: session seeks to a new run while ended_well is in flight.
    entered.clear()
    release.clear()
    s2 = vod.VodSession("s-seek-race", tmp_path / "m.mkv", {"copy_video": False}, 0, tmp_path,
                        (0.0, 6.0, 12.0), 0.0, (0.0, 6.0))
    s2.run = vod._Run(0, tmp_path, SimpleNamespace(returncode=transcode.LOST_STATUS, pid=7772), copy=False, high=0)
    t2 = asyncio.create_task(vod.ended_async(s2))
    assert await asyncio.to_thread(entered.wait, 5)
    s2.run = vod._Run(1, tmp_path, SimpleNamespace(returncode=None), copy=False, high=1)
    release.set()
    assert await t2 is False
    assert transcode._stopped.get(s2.id) is None

