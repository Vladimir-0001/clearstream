"""Day 10, server team (docs/STREAMING.md "Day 10: server", docs/GPU-ENCODING.md "Day 10: a watchdog for a lost
picture", docs/SECURITY.md "Day 10: server").

1. With more than one encode slot, an optional ``low`` (of a film ``auto`` copies) never takes the last one: a TV's
   required re-encode would then answer 503 for it. ``low_refused`` and ``hold_encode`` (native VOD) refuse it, and so
   does ``start_hls`` in the step that takes the slot; the answer plays the copy with ``LOW_KEPT``. Idle event encodes
   and paused VOD ``low`` holds count as free (a required start takes them back).
2. GPU P3: a ``cuda`` run whose decoder runs out of surfaces ("No decoder surfaces left", "hardware accelerator failed
   to decode picture") is ended. Before any output it starts again on ``nvenc``; after output the session ends (a
   GPU-only ``low``: ``X-Clearstream-Quality: auto``). The real-GPU case is opt-in (``CLEARSTREAM_TEST_GPU=1``).
3. ``DELETE /api/media/hls/{id}``, ``POST …/park`` and ``GET …/stats`` act only for the session's own account, its
   playback token's holder or the administrator; anyone else gets 404, as for an id that never was. The caller's own
   session that already ended still answers DELETE with 204.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from app import gpu, transcode, vod
from tests.test_accounts import create, member
from tests.test_d8_server import CONVERT, COPY, _held, fake_hls, nvenc  # noqa: F401 - shared fixtures
from tests.test_d9_quality import vod_runs  # noqa: F401 - shared fixture
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")


class _Hold:
    """A GPU session held (``gpu.Hold``'s shape)."""

    def __init__(self) -> None:
        self.live, self.released = True, 0

    def release(self) -> None:
        self.live, self.released = False, self.released + 1


def _vod(root: Path, *, paused: bool = False, account: str = "ellis", owner: str = "phone") -> vod.VodSession:
    """A native VOD ``low`` session holding a GPU session; ``paused``: no fragment asked for vod.PLAYING_SECONDS."""
    session = vod.VodSession(f"vod-{len(vod._sessions)}", root / "film.mkv", {"copy_video": True, transcode.GPU_ONLY: True},
                             0, root, (0.0, 6.0, 12.0), 0.0, (0.0, 6.0), owner=owner, account=account)
    if paused:
        session.last_fragment -= vod.PLAYING_SECONDS + 5
    vod._sessions[session.id] = session
    transcode._gpu_holds[session.id] = _Hold()  # type: ignore[assignment]
    return session


# ----- 1. the last encode slot is kept for a required re-encode


def test_an_optional_low_never_takes_the_last_encode_slot(monkeypatch, nvenc) -> None:  # noqa: F811
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 3)
    _held("marlo", "tv"), _held("quill", "tv")  # two re-encodes watched, one slot free
    assert transcode.encode_fits("rowan", "phone"), "it would fit: the slot is free"
    assert transcode.low_refused(COPY, account="rowan", signin="phone") == transcode.LOW_KEPT, "before: None"
    assert transcode.low_refused(COPY, account="rowan", signin="phone", event=False) == transcode.LOW_KEPT
    assert transcode.low_refused(CONVERT, account="rowan", signin="phone") is None, "required: auto converts it"
    assert transcode._room_victim(encode=True, account="rowan", signin="tv") is None, "a required start still fits"
    assert len(transcode.LOW_KEPT) <= transcode.TEXT_MAX


def test_idle_encodes_paused_lows_and_the_screen_s_own_session_count_as_free(tmp_path: Path, monkeypatch,
                                                                            nvenc) -> None:  # noqa: F811
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 3)
    _held("marlo", "tv"), _held("quill", "tv", playing=False)  # idle: a required start would stop it
    assert transcode.low_refused(COPY, account="rowan", signin="phone") is None
    _held("rowan", "phone")  # this screen's own re-encode: its new start replaces it
    assert transcode.low_refused(COPY, account="rowan", signin="phone") is None
    transcode._hls.clear()
    try:
        _, tablet = _vod(tmp_path), _vod(tmp_path, paused=True, owner="tablet")  # a watched low and a paused one
        assert transcode.low_refused(COPY, account="rowan", signin="phone", event=False) is None
        tablet.last_fragment = time.monotonic()  # the tablet plays again: the next low would take the last slot
        assert transcode.low_refused(COPY, account="rowan", signin="phone", event=False) == transcode.LOW_KEPT
    finally:
        vod._sessions.clear()


def test_a_single_slot_keeps_nothing_back(monkeypatch, nvenc) -> None:  # noqa: F811
    # Day 19 (PT-64, tests/test_d19_server2.py): a single slot is kept for a required re-encode too.
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 1)
    assert transcode.low_refused(COPY, account="rowan", signin="phone") == transcode.LOW_KEPT
    assert transcode.hold_encode("vod-a") is None and transcode.hold_refusal() == transcode.LOW_KEPT


def test_hold_encode_keeps_the_last_slot_and_says_so(monkeypatch, nvenc) -> None:  # noqa: F811
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)
    assert transcode.hold_encode("vod-a") is not None and gpu._active == 1
    assert transcode.hold_encode("vod-b") is None and gpu._active == 1, "before: the last slot was held"
    assert transcode.hold_refusal() == transcode.LOW_KEPT
    _held("marlo", "tv")  # now the cap is full: busy, not kept
    assert transcode.hold_refusal() == transcode.LOW_BUSY
    assert transcode.low_reason(transcode.NoFreeGpu(transcode.LOW_KEPT)) == transcode.LOW_KEPT
    assert transcode.low_reason(transcode.TranscodeBusy("The NAS is busy")) == transcode.LOW_BUSY


def test_route_event_low_plays_the_copy_with_low_kept(mkv_client, fake_hls, monkeypatch, nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 3)
    _held("marlo", "tv"), _held("quill", "tv")
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert body["quality"] == "auto" and body["quality_reason"] == transcode.LOW_KEPT, body
    assert fake_hls[-1]["copy_video"] is True, "the copy plays"
    # A TV's required re-encode (force) still gets the slot kept for it.
    forced = client.get(f"/api/media/{mid}/hls", params={"force": "true"})
    assert forced.status_code == 200 and fake_hls[-1]["copy_video"] is False, forced.text


def test_route_event_low_refused_in_the_step_that_takes_the_slot(mkv_client, fake_hls, monkeypatch,  # noqa: F811
                                                                nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 3)
    _held("marlo", "tv"), _held("quill", "tv")
    monkeypatch.setattr(transcode, "low_refused", lambda *_a, **_k: None)  # its check passed; then starts got in
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert body["quality"] == "auto" and body["quality_reason"] == transcode.LOW_KEPT, body
    assert [plan["copy_video"] for plan in fake_hls] == [True], "before: the low re-encode started"


def test_route_native_vod_low_plays_the_copy_with_low_kept(mkv_client, vod_runs, monkeypatch,  # noqa: F811
                                                          nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)
    params = {"quality": "low", "native_vod": "true"}
    first = client.get(f"/api/media/{mid}/hls", params=params).json()
    assert first["quality"] == "low" and gpu._active == 1
    vod._sessions[first["session"]].owner = "another-screen"  # day 19: this screen's own would hand its slot over
    monkeypatch.setattr(transcode, "low_refused", lambda *_a, **_k: None)  # the hold itself decides
    second = client.get(f"/api/media/{mid}/hls", params=params | {"start": 300}).json()
    assert second["quality"] == "auto" and second["quality_reason"] == transcode.LOW_KEPT, second
    assert gpu._active == 1 and set(transcode._gpu_holds) == {first["session"]}, "before: a second hold"
    for sid in (first["session"], second["session"]):
        client.delete(f"/api/media/hls/{sid}")


# ----- 2. GPU P3: a run whose decoder lost the picture is ended

_SURFACES = ("[h264 @ 0x55d0c0] No decoder surfaces left\\n"
             "[h264 @ 0x55d0c0] hardware accelerator failed to decode picture\\n")
# argv: directory, write a segment first ("1"), surface errors to print, then sleeps like a running encoder.
_LOSES_PICTURE = f"""
import pathlib, sys, time
d = pathlib.Path(sys.argv[1])
if sys.argv[2] == "1":
    (d / "init.mp4").write_bytes(b"init")
    (d / "seg00000.m4s").write_bytes(b"segment-0")
    (d / "seg00001.m4s").write_bytes(b"segment-1")
    (d / "index.m3u8").write_text("#EXTM3U\\n#EXT-X-MAP:URI=\\"init.mp4\\"\\n#EXTINF:2.0,\\nseg00000.m4s\\n#EXTINF:2.0,\\nseg00001.m4s\\n")
    time.sleep(0.3)
for _ in range(int(sys.argv[3])):
    sys.stderr.write("{_SURFACES}")
    sys.stderr.flush()
    time.sleep(0.002)
time.sleep(30)
"""
_PLAYS = """
import pathlib, sys, time
d = pathlib.Path(sys.argv[1])
(d / "init.mp4").write_bytes(b"init")
(d / "seg00000.m4s").write_bytes(b"segment-0")
time.sleep(30)
"""


def _conversion(tmp_path: Path, chain: list[str], *, out: bool = False, errors: int = 400,
                gpu_out: Any = None) -> tuple[transcode.Conversion, list[str]]:
    started: list[str] = []

    def build(encoder: str, _stage: str) -> list[str]:
        started.append(encoder)
        if encoder == gpu.CUDA:
            return [sys.executable, "-c", _LOSES_PICTURE, str(tmp_path), "1" if out else "0", str(errors)]
        return [sys.executable, "-c", _PLAYS, str(tmp_path)]

    return transcode.Conversion(chain, build, lambda: any(tmp_path.glob("seg*.m4s")), label="film.mkv",
                                gpu_out=gpu_out), started


async def _until(check: Any, seconds: float = 10.0) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.05)


@pytest.mark.anyio
async def test_a_cuda_run_that_loses_its_picture_before_output_starts_again_on_nvenc(anyio_backend, tmp_path: Path,
                                                                                    nvenc) -> None:  # noqa: F811
    proc, started = _conversion(tmp_path, [gpu.CUDA, gpu.NVENC, gpu.CPU])
    await proc.start()
    try:
        await _until(lambda: started == [gpu.CUDA, gpu.NVENC])  # before: the CUDA run went on, sound only
        await _until(lambda: any(tmp_path.glob("seg*.m4s")))
        assert proc.encoder == gpu.NVENC and proc.returncode is None and not proc.gpu_ended
        assert gpu._failures == 0 and gpu.status()["encode"], "the stream's pool, not the GPU: not counted"
        assert gpu._active == 1, "the CUDA run's session was given back"
    finally:
        proc.kill()
        await proc.wait()


@pytest.mark.anyio
@pytest.mark.parametrize("chain", [[gpu.CUDA, gpu.NVENC], [gpu.CUDA, gpu.NVENC, gpu.CPU]], ids=["low", "auto"])
async def test_a_cuda_run_that_loses_its_picture_after_output_ends_the_conversion(anyio_backend, tmp_path: Path,
                                                                                  chain: list[str],
                                                                                  nvenc) -> None:  # noqa: F811
    marked: list[int] = []
    proc, started = _conversion(tmp_path, chain, out=True, gpu_out=lambda: marked.append(1))
    await proc.start()
    try:
        await _until(lambda: proc.returncode is not None)  # before: it ran on (30 s), sound under a frozen picture
        assert started == [gpu.CUDA] and proc.gpu_ended is (gpu.CPU not in chain)
        assert marked == [], "the film isn't marked: its next start falls back to nvenc before output"
        assert gpu._active == 0
    finally:
        proc.kill()
        await proc.wait()


@pytest.mark.anyio
async def test_a_few_surface_errors_end_nothing(anyio_backend, tmp_path: Path, nvenc) -> None:  # noqa: F811
    proc, started = _conversion(tmp_path, [gpu.CUDA, gpu.NVENC, gpu.CPU], out=True,
                                errors=transcode.SURFACE_FAULT_LINES // 4)  # two lines each: under the limit
    await proc.start()
    try:
        await asyncio.sleep(1.5)
        assert started == [gpu.CUDA] and proc.returncode is None and not proc.picture_lost
    finally:
        proc.kill()
        await proc.wait()


def test_the_watch_counts_repeats_and_needs_them_close_together(tmp_path: Path, monkeypatch) -> None:
    proc, _ = _conversion(tmp_path, [gpu.CUDA])
    now = [100.0]
    monkeypatch.setattr(transcode.time, "monotonic", lambda: now[0])
    assert not proc._watch([b"[h264 @ 0x1] No decoder surfaces left"])
    assert proc._watch([b"    Last message repeated 60 times"]), "ffmpeg's collapsed repeats count"
    proc._surfaces.clear()
    for _ in range(transcode.SURFACE_FAULT_LINES - 1):
        assert not proc._watch([b"[h264 @ 0x1] hardware accelerator failed to decode picture"])
        now[0] += 1.0  # one a second: sporadic, spread over 49 s
    assert not proc._watch([b"[h264 @ 0x1] hardware accelerator failed to decode picture"])
    assert not proc._watch([b"Error while decoding stream #0:1: Invalid data", b"    Last message repeated 99 times"]), \
        "another error's repeats aren't surface errors"


def test_route_an_event_low_whose_picture_is_lost_tells_the_player_to_play_auto(mkv_client, monkeypatch,  # noqa: F811
                                                                                nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    started: list[str] = []

    def fake_args(path: Path, info: dict[str, Any], start: float, audio: int, directory: Path, *,
                  encoder: str = gpu.CPU, **_k: Any) -> list[str]:
        started.append(encoder)
        if encoder == gpu.CUDA:
            return [sys.executable, "-c", _LOSES_PICTURE, str(directory), "1", "400"]
        return [sys.executable, "-c", _PLAYS, str(directory)]

    monkeypatch.setattr(transcode, "hls_args", fake_args)
    for params, header in (({"quality": "low"}, ("x-clearstream-quality", "auto")),
                           ({"force": "true"}, ("x-clearstream-ended", "encoder"))):
        body = client.get(f"/api/media/{mid}/hls", params=params).json()
        sid = body["session"]
        deadline = time.monotonic() + 10
        while (stats := client.get(f"/api/media/hls/{sid}/stats")).status_code == 200:
            assert time.monotonic() < deadline, "before: the session played on, sound only"
            time.sleep(0.1)
        assert stats.status_code == 404 and stats.headers.get(header[0]) == header[1], (params, stats.headers)
        assert started[-1] == gpu.CUDA and gpu.NVENC not in started
        client.delete(f"/api/media/hls/{sid}")
        transcode._cuda_lost.clear()  # day 11: the film is marked now; the next case starts on cuda again
    assert "x-clearstream-quality" not in stats.headers, "an auto session: no quality hint"


# The real case (opt-in): a one-reference H.264 decoded with scale_cuda's pass-through on, as before P1 (U9-1, 20 of
# 144 frames). The watchdog ends the CUDA run before any output and the NVENC run writes every frame.
REAL = pytest.mark.skipif(os.environ.get("CLEARSTREAM_TEST_GPU") != "1" or shutil.which("ffmpeg") is None,
                          reason="needs CLEARSTREAM_TEST_GPU=1, an NVIDIA GPU and ffmpeg with NVENC")


@REAL
@pytest.mark.anyio
async def test_real_cuda_run_starved_of_surfaces_restarts_on_nvenc(anyio_backend, tmp_path: Path,
                                                                   monkeypatch) -> None:
    from tests.test_d9_gpu import BASELINE, KIT_H264, _video_frames

    monkeypatch.setenv("CLEARSTREAM_GPU", "auto")  # the tests run with it off (conftest)
    found = gpu.detect()
    if not found.decode:
        pytest.skip(f"no CUDA decoding here: {found.reason}")
    monkeypatch.setattr(gpu, "_status", found)
    monkeypatch.setattr(gpu, "_active", 0)
    seconds, fps = 20, 24  # long enough that the starved run can't finish before the watchdog ends it
    source = tmp_path / "baseline.mp4"
    await asyncio.to_thread(
        subprocess.run, ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                         "-f", "lavfi", "-i", f"testsrc2=s=640x360:r={fps}:d={seconds}", "-f", "lavfi", "-i",
                         f"sine=d={seconds}", *BASELINE, "-c:a", "aac", "-shortest", str(source)],
        check=True, timeout=60)
    out = tmp_path / "hls"
    out.mkdir()
    plan = KIT_H264 | transcode.FORCED
    stderr: dict[str, str] = {}
    started: list[str] = []

    def build(encoder: str, stage: str) -> list[str]:
        started.append(encoder)
        args = transcode.hls_args(source, plan, 0.0, 0, out, encoder=encoder)
        if encoder == gpu.CUDA:  # P1 undone: the decoder's own surfaces handed to NVENC
            at = args.index("-vf") + 1
            args[at] = args[at].replace(":passthrough=0", "")
        return args

    proc = transcode.Conversion([gpu.CUDA, gpu.NVENC, gpu.CPU], build, lambda: any(out.glob("seg*.m4s")),
                                label="baseline.mp4")
    await proc.start()
    began = time.monotonic()
    code = await asyncio.wait_for(proc.wait(), 120)
    stderr["tail"] = proc.stderr_tail
    assert code == 0 and started == [gpu.CUDA, gpu.NVENC] and proc.encoder == gpu.NVENC, (started, stderr)
    frames = await asyncio.to_thread(_video_frames, out)
    assert abs(frames - seconds * fps) <= 1, (frames, stderr)
    print(f"watchdog: cuda ended, nvenc wrote {frames} frames in {time.monotonic() - began:.1f} s")


# ----- 3. only the session's own account, its token's holder or the administrator ends, parks or reads it

URL = "/api/media/{mid}/hls?native_vod=true&force=true"


def _cleanup() -> None:
    vod._sessions.clear()
    vod._parked.clear()
    vod._reaper = None


def test_another_account_cannot_end_park_or_read_a_session(mkv_client) -> None:  # noqa: F811
    admin, mid = mkv_client
    create(admin)
    rowan = member(admin)
    try:
        sid = admin.get(URL.format(mid=mid)).json()["session"]
        same_site = {"Sec-Fetch-Site": "same-origin"}
        never = "0" * 24

        def asks(session_id: str) -> list[Any]:
            return [rowan.delete(f"/api/media/hls/{session_id}", headers=same_site),
                    rowan.post(f"/api/media/hls/{session_id}/park", headers=same_site),
                    rowan.get(f"/api/media/hls/{session_id}/stats"),
                    rowan.get(f"/api/media/hls/{session_id}/index.m3u8"),  # PT-31: the files by cookie too
                    rowan.get(f"/api/media/hls/{session_id}/seg00000.m4s")]

        theirs, unknown = asks(sid), asks(never)
        # before: 204, 204, 200, 200 and a fragment run
        assert [a.status_code for a in theirs] == [404] * 5, [a.status_code for a in theirs]
        assert [(a.status_code, a.json()["detail"], a.headers.get("x-clearstream-stopped")) for a in theirs] == \
            [(a.status_code, a.json()["detail"], a.headers.get("x-clearstream-stopped")) for a in unknown], \
            "the same answers as an id that never was"
        assert vod.get(sid) is not None and vod.get(sid).run is None, "nothing ended, parked or run"  # type: ignore[union-attr]
        token = vod.get(sid).token  # type: ignore[union-attr]
        assert rowan.get(f"/api/media/hls/{sid}/index.m3u8", params={"playback_token": token}).status_code == 200, \
            "the token's holder (an AirPlay receiver, a shared TV) still plays it"
        # His own session: ended by him, and his late DELETE (a closing tab's keepalive) is still 204.
        own = rowan.get(URL.format(mid=mid)).json()["session"]
        assert rowan.delete(f"/api/media/hls/{own}", headers=same_site).status_code == 204 and vod.get(own) is None
        assert rowan.delete(f"/api/media/hls/{own}", headers=same_site).status_code == 204, "already ended: still 204"
        assert admin.delete(f"/api/media/hls/{sid}").status_code == 204 and vod.get(sid) is None
    finally:
        _cleanup()
        rowan.__exit__(None, None, None)


def test_the_administrator_and_the_token_holder_may_end_it(mkv_client) -> None:  # noqa: F811
    admin, mid = mkv_client
    create(admin)
    create(admin, "sister")
    rowan, sister = member(admin), member(admin, "sister")
    try:
        sid = rowan.get(URL.format(mid=mid)).json()["session"]
        assert admin.get(f"/api/media/hls/{sid}/stats").status_code == 200, "the administrator reads it"
        assert admin.post(f"/api/media/hls/{sid}/park").status_code == 204 and vod.get(sid) is None
        assert admin.delete(f"/api/media/hls/{sid}").status_code == 204 and sid not in vod._parked
        other = rowan.get(URL.format(mid=mid)).json()["session"]
        token = vod.get(other).token  # type: ignore[union-attr]
        assert sister.delete(f"/api/media/hls/{other}", params={"playback_token": "wrong"}).status_code == 404
        assert sister.delete(f"/api/media/hls/{other}", params={"playback_token": token}).status_code == 204
        assert vod.get(other) is None
    finally:
        _cleanup()
        rowan.__exit__(None, None, None)
        sister.__exit__(None, None, None)


def test_event_sessions_are_checked_too(mkv_client, fake_hls) -> None:  # noqa: F811
    admin, mid = mkv_client
    create(admin)
    rowan = member(admin)
    try:
        sid = admin.get(f"/api/media/{mid}/hls").json()["session"]
        assert rowan.delete(f"/api/media/hls/{sid}").status_code == 404 and sid in transcode._hls
        assert rowan.get(f"/api/media/hls/{sid}/stats").status_code == 404
        assert rowan.get(f"/api/media/hls/{sid}/index.m3u8").status_code == 404
        assert admin.get(f"/api/media/hls/{sid}/index.m3u8").status_code == 200
        assert rowan.post(f"/api/media/hls/{sid}/park").status_code == 404
        assert admin.post(f"/api/media/hls/{sid}/park").status_code == 204, "own event session: left as it is"
        assert sid in transcode._hls
        assert admin.delete(f"/api/media/hls/{sid}").status_code == 204 and sid not in transcode._hls
        assert rowan.delete(f"/api/media/hls/{sid}").status_code == 404, "ended: still not his"
        assert admin.delete(f"/api/media/hls/{sid}").status_code == 204
    finally:
        rowan.__exit__(None, None, None)
