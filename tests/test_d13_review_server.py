"""Day-13 review fixes, server (docs/STREAMING.md "Day 13: server" and "Day 13: smooth fragment joins", "Review fixes";
docs/SECURITY.md "Day 13: PT-41 and PT-42", "Review fixes").

1. A GPU whose memory something else holds was never switched off after PT-42 made out-of-memory "load": every start
   paid a failing ``cuda`` and ``nvenc`` run, ``encode`` stayed true and every ``low`` failed. MEMORY_FAILURE_LIMIT
   out-of-memory failures in a row, with at most one session of ours on the GPU and no GPU run succeeding between,
   switch it off now. PT-42's huge file still can't (its start plays on ``nvenc``, which resets the count).
2. The first-playlist hold (``HLS_STARTUP_HOLD``) is bounded by the request's own wait (``HLS_START_TIMEOUT``): a slow
   encoder meeting the day-12 rule late in the wait got 503 where day 12 answered 200.
3. The HLS muxer's option for its segment muxer is asked of FFmpeg (``segment_options_flag``): ``hls_segment_options``
   when listed (5.1 and later), else ``hls_ts_options`` (4.4), for event HLS and native VOD alike.
4. The account's start budget (PT-41) logs ``account_start_limit``, not the sign-in's ``start_limit``; and a sound
   restart (``check_sound``) forgets ``startup_since``, so the new run's first playlist is held too.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from app import gpu, transcode, vod
from app.routers import media
from tests.conftest import login
from tests.test_d13_p0_server import HEVC_MKV
from tests.test_d13_server import MEDIA_LOG, _lines, _shown, hls_runs  # noqa: F401 - shared fixture
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

# ----- 1. a GPU whose memory is held elsewhere


@pytest.fixture
def gpu_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLEARSTREAM_GPU", "auto")
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True, reason="test"))
    monkeypatch.setattr(gpu, "_failures", 0)
    monkeypatch.setattr(gpu, "_active", 0)
    monkeypatch.setattr(gpu, "_recheck_at", 0.0)


# ffmpeg's words with the card's memory taken by another program: the CUDA context or NVDEC can't allocate, and NVENC's
# session open fails with the session limit's "out of memory".
CUDA_HELD = ("[AVHWDeviceContext @ 0x0] cuCtxCreate(&hwctx->cuda_ctx, desired_flags, hwctx->internal->cuda_device) "
             "failed -> CUDA_ERROR_OUT_OF_MEMORY: out of memory\nDevice creation failed: -542398533.\n"
             "Failed to set value 'cuda' for option 'hwaccel_device': Generic error in an external library\n")
NVENC_HELD = "[h264_nvenc @ 0x0] OpenEncodeSessionEx failed: out of memory (10): (no details)\n"
DECODE_OOM = ("[hevc @ 0x0] cuvidCreateDecoder(&decoder->decoder, params) failed -> CUDA_ERROR_OUT_OF_MEMORY: out of "
              "memory\n[hevc @ 0x0] Failed setup for format cuda: hwaccel initialisation returned error.\n")


def _script(code: int, stderr: str = "", write: Path | None = None) -> list[str]:
    body = f"import sys, pathlib\nsys.stderr.write({stderr!r})\n"
    if write is not None:
        body += f"pathlib.Path({str(write)!r}).write_bytes(b'x')\n"
    return [sys.executable, "-c", body + f"sys.exit({code})"]


def _start(chain: list[str], scripts: dict[str, list[str]], out: Path) -> tuple[gpu.Encoder, list[str]]:
    """One session's start over the real fallback chain (``gpu.Encoder``)."""
    tried: list[str] = []
    (out / "seg00000.m4s").unlink(missing_ok=True)

    def build(encoder: str) -> list[str]:
        tried.append(encoder)
        return scripts[encoder]

    async def run() -> gpu.Encoder:
        proc = await gpu.Encoder(chain, build, lambda: any(out.glob("*.m4s"))).start()
        await proc.wait()
        return proc

    return asyncio.run(run()), tried


def test_a_gpu_whose_memory_is_held_elsewhere_is_switched_off(gpu_on: None, tmp_path: Path) -> None:
    """2c4f780: every start paid both failing GPU runs, forever, and ``encode`` stayed true (``low`` offered, and
    failing). Now the MEMORY_FAILURE_LIMIT-th start switches it off (day 14, PT-44: one a start, at its ``nvenc`` run,
    where it was two a start, so the third did), the next goes straight to the CPU, and no GPU session is lent
    (``hold``) until the re-check."""
    seg = tmp_path / "seg00000.m4s"
    scripts = {gpu.CUDA: _script(1, CUDA_HELD), gpu.NVENC: _script(1, NVENC_HELD), gpu.CPU: _script(0, write=seg)}
    assert gpu.MEMORY_FAILURE_LIMIT == 5
    for n in range(gpu.MEMORY_FAILURE_LIMIT):
        assert gpu.status()["encode"], f"start {n + 1}"
        proc, tried = _start([gpu.CUDA, gpu.NVENC, gpu.CPU], scripts, tmp_path)
        assert tried == [gpu.CUDA, gpu.NVENC, gpu.CPU], n
        assert proc.encoder == gpu.CPU and proc.returncode == 0
    assert not gpu.status()["encode"] and "out-of-memory" in gpu.status()["reason"]
    assert gpu.hold() is None and gpu._recheck_at > time.monotonic()
    chain = asyncio.run(gpu.chain({"copy_video": False, "video": {"codec": "hevc", "pix_fmt": "yuv420p"}}))
    assert chain == [gpu.CPU], "the next start pays no failing GPU run"


def test_with_gpu_decoding_off_nvenc_s_own_out_of_memory_counts_alike(gpu_on: None, tmp_path: Path) -> None:
    """``nvenc`` only (CLEARSTREAM_GPU_DECODE=off, or a source NVDEC can't take): MEMORY_FAILURE_LIMIT starts."""
    seg = tmp_path / "seg00000.m4s"
    scripts = {gpu.NVENC: _script(1, NVENC_HELD), gpu.CPU: _script(0, write=seg)}
    for n in range(gpu.MEMORY_FAILURE_LIMIT):
        assert gpu.status()["encode"], f"start {n + 1}"
        _start([gpu.NVENC, gpu.CPU], scripts, tmp_path)
    assert not gpu.status()["encode"]


def test_our_own_load_and_a_success_between_never_switch_it_off(gpu_on: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Guards: out of memory with two sessions of ours on the GPU is our load (day 13 PT-42 rule); and any GPU run that
    succeeds between resets the count (the card had the memory then)."""
    monkeypatch.setattr(gpu, "_active", 2)
    limit = getattr(gpu, "MEMORY_FAILURE_LIMIT", 5)  # guards: pass on 2c4f780 too
    for _ in range(3 * limit):
        gpu.failed(gpu.CUDA, CUDA_HELD)
        gpu.failed(gpu.NVENC, NVENC_HELD)
    assert gpu.status()["encode"]
    monkeypatch.setattr(gpu, "_active", 0)
    for _ in range(3):
        for _ in range(limit - 1):
            gpu.failed(gpu.CUDA, CUDA_HELD)
        gpu.succeeded(gpu.NVENC)
    assert gpu.status()["encode"] and gpu._failures == 0


def test_pt42_forced_starts_of_a_huge_file_still_leave_nvenc_on(gpu_on: None, tmp_path: Path) -> None:
    """Guard (PT-42): NVDEC out of memory on the crafted 8192x8192 HEVC, on an idle GPU, ten forced starts: each plays
    on ``nvenc`` (CPU decoding), whose success resets the count. NVENC stays on for the house."""
    seg = tmp_path / "seg00000.m4s"
    scripts = {gpu.CUDA: _script(1, DECODE_OOM), gpu.NVENC: _script(0, write=seg), gpu.CPU: _script(0, write=seg)}
    for _ in range(10):
        proc, tried = _start([gpu.CUDA, gpu.NVENC, gpu.CPU], scripts, tmp_path)
        assert tried == [gpu.CUDA, gpu.NVENC] and proc.encoder == gpu.NVENC
    assert gpu.status()["encode"] and gpu._failures == 0 and gpu.hold() is not None


def test_a_new_detection_starts_from_no_out_of_memory_failures() -> None:
    assert gpu.Status(encode=True).memory_failures == 0


# ----- 2. the startup hold within the request's wait


def _session(directory: Path, start: float = 0.0, target: float = 0.0) -> transcode.HlsSession:
    return transcode.HlsSession("s", 1, directory, None, start=start, target=target)  # type: ignore[arg-type]


def _segments(directory: Path, *seconds: float) -> None:
    lines = ["#EXTM3U", '#EXT-X-MAP:URI="init.mp4"']
    for i, length in enumerate(seconds):
        (directory / f"seg{i:05d}.m4s").write_bytes(b"x")
        lines += [f"#EXTINF:{length:.6f},", f"seg{i:05d}.m4s"]
    (directory / "index.m3u8").write_text("\n".join(lines) + "\n")


def test_the_hold_is_skipped_when_it_would_run_into_the_deadline(tmp_path: Path) -> None:
    _segments(tmp_path, 2.0)  # the day-12 amount (2 s past the start), not the day-13 one (4 s)
    now = time.monotonic()
    assert not _session(tmp_path).startup_ready(now + transcode.HLS_START_TIMEOUT), "time to spare: held"
    late = _session(tmp_path)
    assert late.startup_ready(now + transcode.HLS_STARTUP_HOLD), "2c4f780: held past the deadline, then 503"
    held = _session(tmp_path)
    assert not held.startup_ready(now + transcode.HLS_START_TIMEOUT)
    assert held.startup_since is not None
    held.startup_since -= transcode.HLS_STARTUP_HOLD - 0.3  # the hold almost over: the next poll would see it end
    assert not held.startup_ready(now + transcode.HLS_START_TIMEOUT)
    assert held.startup_ready(now + 0.6), "a hold ending 0.3 s ahead with 0.6 s left: within the margin, at once"
    short = tmp_path / "short"
    short.mkdir()
    _segments(short, 1.0)
    assert not _session(short).startup_ready(now + 0.1), "less than the day-12 amount: never, deadline or not"


_LATE_HLS = """
import pathlib, sys, time
d = pathlib.Path(sys.argv[1])
time.sleep(1.5)
(d / "init.mp4").write_bytes(b"init")
(d / "seg00000.m4s").write_bytes(b"segment-0")
(d / "seg00001.m4s").write_bytes(b"segment-1")
(d / "index.m3u8.tmp").write_text("#EXTM3U\\n#EXT-X-MAP:URI=\\"init.mp4\\"\\n#EXTINF:2.0,\\nseg00000.m4s\\n")
(d / "index.m3u8.tmp").rename(d / "index.m3u8")
time.sleep(30)
"""


def test_a_slow_encoder_s_first_playlist_is_answered_not_refused(
        mkv_client, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811 - fixture
    """Over HTTP: the encoder has the day-12 amount (two segments written, one listed: 2 s) 1.5 s into a 4 s wait, and
    nothing more for long.
    With a 3 s hold, 2c4f780 held until 4.5 s and answered 503 + Retry-After; now 200 as soon as they are there."""
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "HLS_START_TIMEOUT", 4.0)
    monkeypatch.setattr(transcode, "HLS_STARTUP_HOLD", 3.0)
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, **_k: [sys.executable, "-c", _LATE_HLS, str(_a[4])])
    body = client.get(f"/api/media/{mid}/hls").json()
    try:
        first = client.get(body["playlist"])
        assert first.status_code == 200, (first.status_code, first.headers.get("Retry-After"))
        assert "seg00000.m4s" in first.text
    finally:
        client.delete(f"/api/media/hls/{body['session']}")


def test_a_sound_restart_holds_the_new_run_s_first_playlist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """2c4f780: the session kept the old run's ``startup_since``, so the restarted run's first playlist skipped the
    hold and listed one fragment."""
    async def restarted(self: transcode.Conversion, seconds: float | None) -> bool:
        return True

    monkeypatch.setattr(transcode.Conversion, "check", restarted)
    proc = transcode.Conversion([gpu.CPU], lambda encoder, stage: [], lambda: False, sound=object())  # type: ignore
    session = transcode.HlsSession("s", 1, tmp_path, proc)
    _segments(tmp_path, 2.0)
    session.startup_since = time.monotonic() - 60
    assert asyncio.run(transcode.check_sound(session)) is True
    assert session.startup_since is None
    assert not session.startup_ready(time.monotonic() + transcode.HLS_START_TIMEOUT), "held again"


# ----- 3. the segment-options flag this FFmpeg knows

HELP_44 = """Muxer hls [Apple HTTP Live Streaming]:
hls muxer AVOptions:
  -start_number      <int64>      E.......... set first number in the sequence (from 0 to I64_MAX) (default 0)
  -hls_ts_options    <dictionary> E.......... set hls mpegts list of options for the container format used for hls
  -hls_vtt_options   <string>     E.......... set hls vtt list of options for the container format used for hls
"""
HELP_51 = """Muxer hls [Apple HTTP Live Streaming]:
hls muxer AVOptions:
  -hls_ts_options    <dictionary> E.........P set hls mpegts list of options for the container format used for hls (deprecated, use hls_segment_options instead of it.)
  -hls_vtt_options   <string>     E.......... set hls vtt list of options for the container format used for hls
  -hls_segment_options <dictionary> E.......... set segments files format options of hls
"""  # FFmpeg 5.1's own lines (production's image)
HELP_7 = """Muxer hls [Apple HTTP Live Streaming]:
hls muxer AVOptions:
  -hls_vtt_options   <string>     E.......... set hls vtt list of options for the container format used for hls
  -hls_segment_options <dictionary> E.......... set segments files format options of hls
"""


@pytest.mark.parametrize(("text", "flag"), [
    (HELP_44, "-hls_ts_options"), (HELP_51, "-hls_segment_options"), (HELP_7, "-hls_segment_options"),
    ("", "-hls_ts_options")], ids=["ffmpeg-4.4", "ffmpeg-5.1", "without-ts-options", "no-answer"])
def test_the_flag_follows_this_ffmpeg_s_help(monkeypatch: pytest.MonkeyPatch, text: str, flag: str) -> None:
    asked: list[str] = []

    def help_text(muxer: str) -> str:
        asked.append(muxer)
        return text

    monkeypatch.setattr(transcode, "_muxer_help", help_text)
    monkeypatch.setattr(transcode, "_segment_options_flag", None)
    info = transcode.plan(HEVC_MKV, "video/x-matroska", hevc=True)
    args = transcode.hls_args("/films/a.mkv", info, 0.0, 0, Path("/hls/s"))
    other = {"-hls_ts_options", "-hls_segment_options"} - {flag}
    assert args[args.index(flag) + 1] == transcode.HLS_SEGMENT_OPTIONS and not other & set(args)
    transcode.hls_args("/films/a.mkv", info, 30.0, 0, Path("/hls/s"))
    assert asked == ["hls"], "asked once"


def test_native_vod_uses_the_same_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transcode, "_muxer_help", lambda muxer: HELP_51)
    monkeypatch.setattr(transcode, "_segment_options_flag", None)
    built: list[list[str]] = []

    class Recorder:  # transcode.Conversion, recording what the run builds
        def __init__(self, encoders: list[str], build: Any, produced: Any, label: str = "",
                     stages: tuple[str, ...] = (), **_options: Any) -> None:
            built.extend(build(encoders[0], stage) for stage in stages)
            self.encoder, self.returncode = encoders[0], None

        async def start(self) -> Recorder:
            return self

    monkeypatch.setattr(transcode, "Conversion", Recorder)
    info = transcode.plan(HEVC_MKV, "video/x-matroska", hevc=True) | {"copy_video": False}
    session = vod.VodSession("v", tmp_path / "a.mkv", info, 0, tmp_path, tuple(map(float, range(0, 61, 6))), 0.0,
                             tuple(map(float, range(0, 60, 6))))

    async def run() -> None:
        made = await vod._start_run(session, 3)
        made.pacer.cancel()  # type: ignore[union-attr]

    try:
        asyncio.run(run())
    finally:
        vod._runs.clear()
    assert built
    for args in built:
        assert args.count("-hls_segment_options") == 1 and "-hls_ts_options" not in args
        assert args[args.index("-hls_segment_options") + 1] == "movflags=+skip_sidx:use_editlist=0"


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg not installed")
def test_this_ffmpeg_lists_the_flag_it_gets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transcode, "_segment_options_flag", None)
    assert transcode.segment_options_flag() in transcode._muxer_help("hls")


# ----- 4. the account limiter's own log code


@pytest.mark.usefixtures("fresh_playback")
def test_the_account_s_429_is_logged_as_its_own(mkv_client, hls_runs, monkeypatch, caplog) -> None:  # noqa: F811
    """2c4f780: both 429s logged ``start_limit``. With 1 start per sign-in (the account: 2), sign-ins A and B start
    one each, A's second is its own limit, C's first is the account's."""
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    monkeypatch.setattr(media, "HLS_STARTS_PER_WINDOW", 1)
    monkeypatch.setattr(media, "HLS_START_WINDOW", 120.0)
    login(client)
    assert client.get(f"/api/media/{mid}/hls", params={"start": 10}).status_code == 200
    assert client.get(f"/api/media/{mid}/hls", params={"start": 20}).status_code == 429
    login(client)
    assert client.get(f"/api/media/{mid}/hls", params={"start": 30}).status_code == 200
    login(client)
    account = client.get(f"/api/media/{mid}/hls", params={"start": 40})
    assert account.status_code == 429 and "account's screens" in account.json()["detail"]
    refused = [_shown(r) for r in _lines(caplog, "hls start refused")]
    assert [(r["status"], r["code"], r["at"]) for r in refused] == [
        (429, "start_limit", 20), (429, "account_start_limit", 40)]
    assert refused[1]["retry_after"] == account.headers["Retry-After"]
