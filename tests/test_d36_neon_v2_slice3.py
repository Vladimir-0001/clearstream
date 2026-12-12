"""Riptide Neon v2 Slice 3: Event-HLS First-Picture Pipeline (docs/STREAMING.md).

Verifies:
1. Event-HLS transcode with explicit ``FAST_START`` opt-in emits ``-hls_init_time 1`` with aligned opening keyframes
   (``0, 1, 3, 5, ...``) for CPU, NVENC, CUDA, ``auto`` and ``low``, while classic clients (no ``FAST_START``),
   Copy-HLS, progressive streams, and Native VOD (6 s grid) stay untouched.
2. ``HlsSession.startup_ready`` with ``fast_start=True`` releases ``index.m3u8`` immediately on segment 0
   (``init.mp4`` + ``seg00000.m4s`` with at least ``HLS_STARTUP_MIN_SECONDS`` past ``target``), while guarding
   copy-resume slivers and preserving classic Day 13 / Day 24 behavior when ``fast_start=False``.
3. ``HLS_STARTUP_POLL`` is tightened into the 25-40 ms band without busy-spinning.
4. Fast startup probe flags (``-probesize`` / ``-analyzeduration``) are opt-in via ``FAST_PROBE`` ONLY from
   ``start_hls()`` (which wires ``on_full_probe`` retry) on verified headered containers — never injected into
   Native VOD (``vod._start_run()``) or progressive ``ffmpeg_args()`` — and retry once with full FFmpeg defaults on
   any pre-output non-GPU failure.
5. Day 5 U5-2 unreadable-soundtrack detection (B1): releasing at 1.0 s (``< HLS_STARTUP_SECONDS``) never prematurely
   latches ``sound_checked``; the next playlist reload once >= 2.0 s are listed catches rejected audio and switches to
   ``other`` / ``silent`` even after ``seg00000.m4s`` was already fetched (``session.requested == 0``).
6. ``GET /api/media/{id}/hls?fast_start=1`` opts into ``fast_start`` while omitting it keeps classic RFC 8216 mode.
7. Real FFmpeg Event-HLS transcode with ``FAST_START`` cuts segment 0 at ~1 s followed by ~2 s segments.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import gpu, transcode
from tests import helpers
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")
HAVE_FFMPEG = transcode.available()
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="real FFmpeg/ffprobe not installed")

COMPLETE_INFO: dict[str, Any] = {
    "mode": "remux",
    "copy_video": True,
    "copy_audio": False,
    "video": {"codec": "h264", "pix_fmt": "yuv420p", "width": 1920, "height": 1080, "fps": 24.0},
    "audio": [{"codec": "ac3", "channels": 6, "default": True, "language": "eng", "stream": 1}],
    "duration": 600.0,
}


def _value(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


def _write_hls(directory: Path, *durations: float, init: bool = True, endlist: bool = False) -> None:
    if init:
        (directory / "init.mp4").write_bytes(b"init")
    lines = ["#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-PLAYLIST-TYPE:EVENT", '#EXT-X-MAP:URI="init.mp4"']
    for idx, dur in enumerate(durations):
        (directory / f"seg{idx:05d}.m4s").write_bytes(b"seg")
        lines += [f"#EXTINF:{dur:.6f},", f"seg{idx:05d}.m4s"]
    if endlist:
        lines.append("#EXT-X-ENDLIST")
    (directory / "index.m3u8").write_text("\n".join(lines) + "\n")


def _session(directory: Path, start: float = 0.0, target: float = 0.0, *,
             fast_start: bool = True) -> transcode.HlsSession:
    return transcode.HlsSession("s3", 1, directory, None, start=start, target=target,  # type: ignore[arg-type]
                                fast_start=fast_start)


# ----- 1. Short opening transcode segment (-hls_init_time 1 + aligned opening keyframes)


@pytest.mark.parametrize("encoder", [gpu.CPU, gpu.NVENC, gpu.CUDA])
def test_fast_start_event_hls_transcode_uses_short_opening_segment_and_aligned_keyframes(
    tmp_path: Path, encoder: str,
) -> None:
    fast = {transcode.FAST_START: True}
    auto = transcode.hls_args(tmp_path / "clip.mkv", COMPLETE_INFO | transcode.FORCED | fast, 0.0, 0, tmp_path,
                              encoder=encoder)
    low = transcode.hls_args(tmp_path / "clip.mkv", COMPLETE_INFO | transcode.LOW | fast, 0.0, 0, tmp_path,
                             encoder=encoder)
    expected_kf = transcode.keyframe_expr(transcode.HLS_SEGMENT_SECONDS, transcode.HLS_INIT_SECONDS)
    assert expected_kf == "expr:if(eq(n_forced,0),1,gte(t,1+(n_forced-1)*2))"
    for args in (auto, low):
        assert _value(args, "-hls_init_time") == str(transcode.HLS_INIT_SECONDS)
        assert _value(args, "-hls_time") == str(transcode.HLS_SEGMENT_SECONDS)
        assert _value(args, "-force_key_frames") == expected_kf


def test_classic_clients_copy_hls_progressive_and_native_vod_keep_standard_keyframes(tmp_path: Path) -> None:
    # Without FAST_START opt-in (classic RFC 8216 clients): no -hls_init_time, standard 2 s keyframes.
    classic = transcode.hls_args(tmp_path / "clip.mkv", COMPLETE_INFO | transcode.FORCED, 0.0, 0, tmp_path)
    assert "-hls_init_time" not in classic
    assert _value(classic, "-force_key_frames") == "expr:gte(t,n_forced*2)"

    copy = transcode.hls_args(tmp_path / "clip.mkv", COMPLETE_INFO | {transcode.FAST_START: True}, 0.0, 0, tmp_path)
    assert "-hls_init_time" not in copy and "-force_key_frames" not in copy

    vod = transcode.hls_args(tmp_path / "clip.mkv", COMPLETE_INFO | transcode.FORCED | {transcode.FAST_START: True},
                             0.0, 0, tmp_path, keyframes=6, mobile=True)
    assert "-hls_init_time" not in vod
    assert _value(vod, "-force_key_frames") == "expr:gte(t,n_forced*6)"

    prog = transcode.ffmpeg_args(tmp_path / "clip.mkv", COMPLETE_INFO | transcode.FORCED, 0.0, 0)
    assert "-hls_init_time" not in prog
    assert _value(prog, "-force_key_frames") == "expr:gte(t,n_forced*2)"


# ----- 2. Segment-0 playlist release (opt-in) & classic fallback


def test_startup_ready_releases_immediately_on_segment_0_only_with_fast_start(tmp_path: Path) -> None:
    assert not _session(tmp_path, fast_start=True).startup_ready(), "nothing written yet"

    _write_hls(tmp_path, 1.0, init=False)
    assert not _session(tmp_path, fast_start=True).startup_ready(), "init.mp4 must exist before releasing index.m3u8"

    _write_hls(tmp_path, 1.0, init=True)
    assert _session(tmp_path, fast_start=True).startup_ready(), "1 s opening transcode segment releases immediately"
    assert not _session(tmp_path, fast_start=False).startup_ready(), "classic RFC 8216 client still holds at 1 s"

    long_gop = tmp_path / "long_gop"
    long_gop.mkdir()
    _write_hls(long_gop, 10.01, init=True)
    assert _session(long_gop, fast_start=True).startup_ready(), "fast_start releases 10 s seg 0 (client refreshes early)"
    assert not _session(long_gop, fast_start=False).startup_ready(), "classic client holds 10 s seg 0 for seg 1"

    short_end = tmp_path / "short_end"
    short_end.mkdir()
    _write_hls(short_end, 0.3, init=True, endlist=True)
    assert _session(short_end, fast_start=True).startup_ready(), "finished short clip with ENDLIST releases immediately"


def test_startup_ready_guards_copy_resume_slivers_and_deadlines(tmp_path: Path) -> None:
    _write_hls(tmp_path, 5.0, init=True)
    assert _session(tmp_path, start=80.0, target=83.82, fast_start=True).startup_ready()

    past = tmp_path / "past"
    past.mkdir()
    _write_hls(past, 3.0, init=True)
    assert not _session(past, start=80.0, target=83.82, fast_start=True).startup_ready()
    _write_hls(past, 3.0, 3.0, init=True)
    assert _session(past, start=80.0, target=83.82, fast_start=True).startup_ready()

    sliver = tmp_path / "sliver"
    sliver.mkdir()
    _write_hls(sliver, 4.0, init=True)  # 0.18 s after target=83.82
    now = time.monotonic()
    s = _session(sliver, start=80.0, target=83.82, fast_start=True)
    assert not s.startup_ready(now + transcode.HLS_START_TIMEOUT)
    assert s.startup_since is not None
    assert _session(sliver, start=80.0, target=83.82, fast_start=True).startup_ready(now + transcode.HLS_STARTUP_HOLD)
    s.startup_since -= transcode.HLS_STARTUP_HOLD
    assert s.startup_ready(), "bounded by HLS_STARTUP_HOLD"


def test_startup_poll_tick_is_tightened_without_busy_spin() -> None:
    assert 0.025 <= transcode.HLS_STARTUP_POLL <= 0.04


# ----- 3. B3: Fast startup probe flags opt-in ONLY from start_hls() (never Native VOD or progressive)


def test_fast_startup_probe_flags_opt_in_only_and_excluded_from_vod_and_progressive(tmp_path: Path) -> None:
    # B3 regression: plain hls_args (used by app/vod.py) and ffmpeg_args (progressive /transcode) NEVER inject
    # -probesize / -analyzeduration because neither wires on_full_probe retry.
    assert "-probesize" not in transcode.hls_args(tmp_path / "4k.mkv", COMPLETE_INFO, 0.0, 0, tmp_path)
    assert "-probesize" not in transcode.hls_args(tmp_path / "4k.mkv", COMPLETE_INFO, 0.0, 0, tmp_path,
                                                  keyframes=6, mobile=True)
    assert "-probesize" not in transcode.ffmpeg_args(tmp_path / "4k.mkv", COMPLETE_INFO, 0.0, 0)

    # With explicit FAST_PROBE opt-in (passed by start_hls()), verified headered containers get fast probe flags.
    fast_info = COMPLETE_INFO | {transcode.FAST_PROBE: True}
    for ext in (".mkv", ".webm", ".mp4", ".m4v", ".mov"):
        args = transcode.hls_args(tmp_path / f"film{ext}", fast_info, 0.0, 0, tmp_path)
        assert _value(args, "-probesize") == transcode.FAST_PROBESIZE
        assert _value(args, "-analyzeduration") == transcode.FAST_ANALYZEDURATION
        assert args.index("-probesize") < args.index("-i")

    # Non-headered containers keep full FFmpeg defaults even with FAST_PROBE.
    for ext in (".ts", ".m2ts", ".avi"):
        args = transcode.hls_args(tmp_path / f"film{ext}", fast_info, 0.0, 0, tmp_path)
        assert "-probesize" not in args and "-analyzeduration" not in args

    # Missing video/audio metadata keeps full defaults.
    assert "-probesize" not in transcode.hls_args(tmp_path / "a.mkv", fast_info | {"video": {"codec": "h264"}},
                                                  0.0, 0, tmp_path)
    assert "-probesize" not in transcode.hls_args(tmp_path / "a.mkv", fast_info | {"audio": [{"channels": 2}]},
                                                  0.0, 0, tmp_path)
    assert "-probesize" not in transcode.hls_args(tmp_path / "a.mkv", fast_info, 0.0, 5, tmp_path)

    # Later audio stages, multi-audio mux, and FULL_PROBE retry mark keep full defaults.
    forced = fast_info | transcode.FORCED
    assert "-probesize" not in transcode.hls_args(tmp_path / "a.mkv", forced, 0.0, 0, tmp_path, audio_stage="coerce")
    assert "-probesize" not in transcode.hls_args(tmp_path / "a.mkv", forced | {transcode.FULL_PROBE: True},
                                                  0.0, 0, tmp_path)
    two_audio = fast_info | {
        "video": COMPLETE_INFO["video"] | {"bit_rate": 8_000_000},
        "audio": [
            {"codec": "aac", "channels": 2, "stream": 1},
            {"codec": "aac", "channels": 2, "stream": 2},
        ],
    }
    assert "-probesize" not in transcode.hls_args(tmp_path / "a.mkv", two_audio, 0.0, 0, tmp_path, all_audio=True)


@pytest.mark.anyio
async def test_conversion_retries_once_with_full_probe_on_pre_output_failure(tmp_path: Path) -> None:
    attempts: list[tuple[str, str, bool]] = []
    state = {"full": False}
    out = tmp_path / "seg00000.m4s"

    def build(encoder: str, stage: str) -> list[str]:
        attempts.append((encoder, stage, not state["full"]))
        if not state["full"]:
            return [sys.executable, "-c", "import sys; sys.stderr.write('stream not found\\n'); sys.exit(1)"]
        return [sys.executable, "-c", f"import pathlib; pathlib.Path({str(out)!r}).write_bytes(b'ok')"]

    def retry_full() -> bool:
        if state["full"]:
            return False
        state["full"] = True
        return True

    conv = await transcode.Conversion(
        [gpu.CPU], build, lambda: out.is_file(), label="exotic.mkv", stages=("decode", "coerce"),
        on_full_probe=retry_full,
    ).start()
    code = await asyncio.wait_for(conv.wait(), 10)
    assert code == 0 and out.is_file()
    assert attempts == [(gpu.CPU, "decode", True), (gpu.CPU, "decode", False)], (
        "fast-probe failure retries once on the same encoder & decode stage with full probe before advancing stages"
    )


# ----- 4. B1: Day 5 U5-2 unreadable-soundtrack detection survives 1 s fast_start release


@pytest.mark.anyio
async def test_unreadable_soundtrack_is_still_caught_after_1s_fast_start_release(tmp_path: Path) -> None:
    """B1 regression: at 1.0 s (< HLS_STARTUP_SECONDS) sound_checked must NOT latch; once >= 2.0 s are listed,
    check_sound catches the bad track and switches. Audit item 3 (2026-12-09): a library file's first playlist waits
    for that check, so the killed run's init.mp4 and segment 0 are never served (hls.js would keep them)."""
    info = COMPLETE_INFO | transcode.FORCED
    out = tmp_path / "hls"
    out.mkdir()
    sound = transcode.SoundCheck(str(tmp_path / "bad.mkv"), info, 0, 0.0, out)
    elsewhere_calls = 0

    async def fake_elsewhere(stage: str) -> bool:
        nonlocal elsewhere_calls
        elsewhere_calls += 1
        return True

    sound.elsewhere = fake_elsewhere  # type: ignore[method-assign]

    # Stage 1 ("decode"): rejects 100% of AC3 audio packets (as ffmpeg does, before the output they belong to), then
    # writes a 1 s seg0 (the test writes the 2 s seg1).
    # Stage 2 ("silent"): writes a clean 1 s seg0 + init.mp4 on switch.
    bad_script = """
import pathlib, sys, time
d = pathlib.Path(sys.argv[1])
for _ in range(120):
    sys.stderr.write("Error while decoding stream #0:1: Invalid data found\\n")
sys.stderr.flush()
(d / "init.mp4").write_bytes(b"init")
(d / "seg00000.m4s").write_bytes(b"s0")
(d / "index.m3u8").write_text('#EXTM3U\\n#EXT-X-MAP:URI="init.mp4"\\n#EXTINF:1.000000,\\nseg00000.m4s\\n')
time.sleep(30)
"""
    good_script = """
import pathlib, sys, time
d = pathlib.Path(sys.argv[1])
(d / "init.mp4").write_bytes(b"init")
(d / "seg00000.m4s").write_bytes(b"silent-s0")
(d / "index.m3u8").write_text('#EXTM3U\\n#EXT-X-MAP:URI="init.mp4"\\n#EXTINF:1.000000,\\nseg00000.m4s\\n')
time.sleep(30)
"""

    def build(encoder: str, stage: str) -> list[str]:
        return [sys.executable, "-c", good_script if stage == "silent" else bad_script, str(out)]

    conv = await transcode.Conversion(
        [gpu.CPU], build, lambda: any(out.glob("seg*.m4s")), label="bad.mkv",
        stages=("decode", "silent"), sound=sound,
    ).start()
    session = transcode.HlsSession("b1", 1, out, conv, encoding=True, fast_start=True)
    transcode._hls[session.id] = session
    try:
        # 1. At 1.0 s listed the first playlist is held (audit item 3, 2026-12-09): this library file's sound check
        #    can still restart the run under the same names (round 2, review M2: the decoder is rejecting its
        #    packets), so no init.mp4 or segment 0 of it reaches the player.
        def listed_after_errors() -> bool:
            return (out / "index.m3u8").is_file() and conv._errors_now() >= 100

        await helpers.until(listed_after_errors, timeout=helpers.PATIENT)
        assert (out / "index.m3u8").is_file(), "the bad run never listed segment 0"
        assert conv._errors_now() >= 100, "the rejected packets were read before segment 0's playlist"
        assert conv.sound_may_restart
        assert not session.startup_ready(), "audit item 3: held while the sound check can restart the run"
        assert not conv.sound_checked, "B1: the check is not latched before >= 2.0 s are listed"
        assert elsewhere_calls == 0

        # 2. seg1 lands (total 3.0 s >= HLS_STARTUP_SECONDS).
        (out / "seg00001.m4s").write_bytes(b"s1")
        (out / "index.m3u8").write_text(
            '#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:1.000000,\nseg00000.m4s\n#EXTINF:2.000000,\nseg00001.m4s\n'
        )

        # 3. The first playlist served checks sound first, catches the rejected soundtrack, and switches to "silent":
        #    the player's first init.mp4 and segment 0 are the new run's.
        await transcode.hls_file(session.id, "index.m3u8")
        assert elsewhere_calls == 1
        assert conv.stage == "silent", "unreadable soundtrack must switch to silent once >= 2.0 s are listed"
        assert session.requested < 0, "nothing of the killed run was fetched"
        assert (out / "seg00000.m4s").read_bytes() == b"silent-s0"
        assert not conv.sound_may_restart, "the silent run has no later stage: 1 s fast_start release again"
    finally:
        await transcode.stop_hls(session.id)


# ----- 5. P2 #4: /api/media/{id}/hls?fast_start=1 route opt-in


def test_hls_route_opts_into_fast_start_only_when_query_param_is_set(
    mkv_client: tuple[TestClient, int], monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    client, mid = mkv_client
    seen_fast_start: list[bool] = []
    real_hls_args = transcode.hls_args

    def spy_args(path: Path | str, info: dict[str, Any], start: float, audio_index: int, directory: Path, **kw: Any) -> list[str]:
        seen_fast_start.append(bool(info.get(transcode.FAST_START)))
        assert bool(info.get(transcode.FAST_PROBE)), "start_hls() opts into FAST_PROBE"
        _ = real_hls_args(path, info, start, audio_index, directory, **kw)
        return [sys.executable, "-c", "import time; time.sleep(30)"]

    monkeypatch.setattr(transcode, "hls_args", spy_args)
    classic = client.get(f"/api/media/{mid}/hls").json()
    try:
        assert transcode._hls[classic["session"]].fast_start is False
        assert seen_fast_start == [False]
    finally:
        client.delete(f"/api/media/hls/{classic['session']}")

    fast = client.get(f"/api/media/{mid}/hls?fast_start=1").json()
    try:
        assert transcode._hls[fast["session"]].fast_start is True
        assert seen_fast_start == [False, True]
    finally:
        client.delete(f"/api/media/hls/{fast['session']}")


# ----- 6. Real FFmpeg Event-HLS verification


@needs_ffmpeg
def test_real_ffmpeg_event_hls_transcode_cuts_1s_init_segment_then_2s_segments(tmp_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    src = tmp_path / "synthetic.mkv"
    subprocess.run(  # noqa: S603 - fixed synthetic ffmpeg command
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24:duration=7",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=7",
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "48", "-pix_fmt", "yuv420p",
            "-c:a", "ac3", "-b:a", "192k", str(src),
        ],
        check=True, timeout=60,
    )
    raw = transcode._run_ffprobe(src)
    info = transcode.plan(raw, "video/x-matroska") | transcode.FORCED | {
        transcode.FAST_START: True,
        transcode.FAST_PROBE: True,
    }
    out = tmp_path / "hls"
    out.mkdir()
    args = transcode.hls_args(src, info, 0.0, 0, out, encoder=gpu.CPU)
    assert _value(args, "-hls_init_time") == "1"
    assert _value(args, "-probesize") == transcode.FAST_PROBESIZE
    subprocess.run(args, check=True, timeout=60)  # noqa: S603

    assert (out / "init.mp4").is_file()
    assert (out / "seg00000.m4s").is_file()
    durations = [float(m) for m in transcode._EXTINF_RE.findall((out / "index.m3u8").read_bytes())]
    assert len(durations) >= 4, durations
    assert 0.85 <= durations[0] <= 1.20, f"segment 0 should close near 1 s: {durations}"
    assert 1.80 <= durations[1] <= 2.25, f"segment 1 should return to ~2 s: {durations}"
    assert 1.80 <= durations[2] <= 2.25, f"segment 2 should stay at ~2 s: {durations}"
