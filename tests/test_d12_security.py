"""Day 12 security fixes for pentest cycle 12 (docs/SECURITY.md "Day 12: PT-38 to PT-40").

PT-40: a file the GPU can't take by its picture size (a crafted 32x32 H.264) is the file's case: its size refusals
never count towards gpu.FAILURE_LIMIT, and its start skips the GPU stage that can't take it. The stderr below is what
the RTX 2080 SUPER printed for Clearstream's own cuda and nvenc arguments on that file (the pentest's pt12/gpu_args.py),
so these run without a GPU.
PT-38: vod._run_victim counts a heavy account's still-starting run towards it, and waits rather than stop another
account's run while that is its only surplus.
PT-39: a repeated refused ``low`` (a client without ``only_low``) gets the copy the screen's last one started, rather
than a new encoder start each time.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from app import gpu, transcode, vod
from tests.test_transcode import mkv_client  # noqa: F401

pytestmark = pytest.mark.usefixtures("fresh_playback")

CUDA_TAIL = ("[h264 @ 0x603f6fb1e680] Video width 32 not within range from 48 to 4096\n"
             "[h264 @ 0x603f6fb1e680] Failed setup for format cuda: hwaccel initialisation returned error.\n")
NVENC_TAIL = ("[h264_nvenc @ 0x5e6190abd040] InitializeEncoder failed: invalid param (8): Frame Dimension less than the "
              "minimum supported value.\nError initializing output stream 0:0 -- Error while opening encoder for output "
              "stream #0:0 - maybe incorrect parameters such as bit_rate, rate, width or height\n")
H264 = {"codec": "h264", "pix_fmt": "yuv420p"}


@pytest.fixture
def gpu_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """NVENC and NVDEC detected and working, nothing failed yet (production's GPU)."""
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True, reason="test"))
    monkeypatch.setattr(gpu, "_active", 0)
    monkeypatch.setattr(gpu, "_failures", 0)
    monkeypatch.setattr(gpu, "_recheck_at", 0.0)


# ----- PT-40: a size refusal is the file's, never the GPU's


@pytest.mark.parametrize(("encoder", "stderr", "skip_gpu"), [(gpu.CUDA, CUDA_TAIL, False), (gpu.NVENC, NVENC_TAIL, True)])
def test_a_size_refusal_is_never_counted_against_the_gpu(gpu_on: None, encoder: str, stderr: str,
                                                         skip_gpu: bool) -> None:
    for _ in range(gpu.FAILURE_LIMIT + 2):
        # NVDEC's refusal tries nvenc (CPU decoding) next; NVENC's skips the other GPU encoder, which would refuse too
        assert gpu.failed(encoder, stderr) is skip_gpu
    assert gpu._failures == 0 and gpu.status()["encode"] and gpu.hold() is not None


def test_a_real_gpu_failure_beside_it_still_counts(gpu_on: None) -> None:
    """Day 5's rule stands: the GPU's own failures (device, session, a bare init error) count."""
    for stderr in ("OpenEncodeSessionEx failed: unsupported device (2)", "CUDA_ERROR_NO_DEVICE",
                   "[h264_nvenc @ 0x1] InitializeEncoder failed: no encode device (1)"):
        gpu.failed(gpu.NVENC, stderr)
    assert gpu._failures == gpu.FAILURE_LIMIT and not gpu.status()["encode"]


def _tiny_build(out: Path):
    def build(encoder: str, stage: str = "decode") -> list[str]:
        if encoder == gpu.CPU:  # libx264 takes the 32x32 film: it writes output and keeps running
            return [sys.executable, "-c",
                    f"import pathlib,time; pathlib.Path({str(out)!r},'seg0.m4s').write_bytes(b'x'); time.sleep(5)"]
        tail = CUDA_TAIL if encoder == gpu.CUDA else NVENC_TAIL
        return [sys.executable, "-c", f"import sys; sys.stderr.write({tail!r}); sys.exit(1)"]
    return build


def test_forced_starts_of_a_tiny_file_leave_nvenc_on_for_the_house(gpu_on: None, tmp_path: Path) -> None:
    """The pentest's path (probe_t3_gpuoff): transcode.Conversion over the real chain, a probe without the picture's
    size (so the pre-check can't help). Two starts switched NVENC off for 600 s; five now leave it on."""
    info = {"copy_video": False, "video": dict(H264)}

    async def run() -> list[str]:
        ran = []
        for n in range(5):
            out = tmp_path / f"s{n}"
            out.mkdir()
            chain = await transcode.encoders(info, tmp_path / "tiny.mkv")
            conv = await transcode.Conversion(chain, _tiny_build(out), lambda o=out: any(o.glob("*.m4s")),
                                              label="tiny.mkv").start()
            # The CPU child can write its segment while _spawn is still awaiting its start, before conv.encoder
            # names it (a loaded host, issue #170): wait for both, so a lagging field can't read as a kept NVENC.
            for _ in range(200):
                if any(out.glob("*.m4s")) and conv.encoder == gpu.CPU:
                    break
                await asyncio.sleep(0.025)
            ran.append(conv.encoder)
            conv.kill()
            await conv.wait()
        return ran

    assert asyncio.run(run()) == [gpu.CPU] * 5, "each start still plays, on the CPU"
    assert gpu._failures == 0 and gpu.status()["encode"], "another account's film keeps the GPU"
    film = {"copy_video": False, "video": {"codec": "hevc", "pix_fmt": "yuv420p10le", "width": 3840, "height": 2160}}
    assert asyncio.run(transcode.encoders(film, tmp_path / "ellis.mkv")) == [gpu.CUDA, gpu.NVENC, gpu.CPU]


@pytest.mark.parametrize(("size", "chain"), [
    ((32, 32), [gpu.CPU]),  # the pentest's file: neither NVDEC (48 wide at least) nor NVENC (145x49) takes it
    ((120, 160), [gpu.CPU]),  # NVDEC takes it, NVENC's least width is 145
    ((4000, 100), [gpu.CPU]),  # fitted into 1920x1080 it is 1920x48: below NVENC's 49 lines
    ((5120, 2880), [gpu.NVENC, gpu.CPU]),  # an H.264 past NVDEC's 4096: CPU decoding, NVENC encodes the 1080p
    ((1920, 1080), [gpu.CUDA, gpu.NVENC, gpu.CPU]),
    ((160, 64), [gpu.CUDA, gpu.NVENC, gpu.CPU]),
    ((None, None), [gpu.CUDA, gpu.NVENC, gpu.CPU]),  # size unknown: tried as before
])
def test_the_gpu_is_skipped_for_a_picture_outside_its_sizes(gpu_on: None, size: tuple[Any, Any],
                                                            chain: list[str]) -> None:
    info = {"copy_video": False, "video": H264 | {"width": size[0], "height": size[1]}}
    assert asyncio.run(transcode.encoders(info, "film.mkv")) == chain


def test_a_gpu_only_low_of_a_tiny_film_has_no_encoder_and_is_refused(gpu_on: None, tmp_path: Path) -> None:
    """A GPU_ONLY ``low`` is never moved to the CPU: with no GPU stage for its size its start is refused (NoFreeGpu,
    the copy plays) without a GPU start that could fail."""
    info = transcode.low_plan({"copy_video": True, "video": H264 | {"width": 32, "height": 32}})
    chain = asyncio.run(transcode.encoders(info, tmp_path / "tiny.mkv"))
    assert chain == []

    async def start() -> None:
        await transcode.Conversion(chain, lambda e, s: ["false"], lambda: False).start()

    with pytest.raises(transcode.NoFreeGpu):
        asyncio.run(start())
    assert gpu._failures == 0 and gpu.status()["encode"]


# ----- PT-38: a starting run counts towards its account

COPY_4K = int((60_000_000 / 8) * 6 * 12 + 50_000_000)
CONVERTED = int((8_000_000 + 192_000) / 8 * 6 * 13)


class _LiveRun:
    def __init__(self) -> None:
        self.began = time.monotonic() - 60  # past RUN_KEEP_SECONDS: no longer protected
        self.high, self.start = 10, 0

        class Proc:
            returncode = None
        self.proc = Proc()


def _vod(root: Path, account: str, screen: str) -> vod.VodSession:
    bounds = tuple(float(x) for x in range(0, 6 * 200, 6))
    s = vod.VodSession(f"{account}-{screen}", root / "film.mkv", {"copy_video": False, "duration": bounds[-1]}, 0, root,
                       bounds, 0.0, bounds[:-1], owner=screen, account=account)
    vod._sessions[s.id] = s
    return s


def _live(s: vod.VodSession, size: int) -> None:
    s.run, s.wanted = _LiveRun(), 5  # type: ignore[assignment]
    vod._runs[s.id] = size


def test_a_heavy_account_s_starting_run_is_not_another_account_s_loss(tmp_path: Path,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """probe_t1d: mallory's phone's 4K copy is reserved and still starting when her tablet's start needs room. Before,
    member M's TV run was stopped; now the tablet waits, and once the phone's run is live it is the one taken."""
    monkeypatch.setattr(vod, "_run_bytes", lambda s, kept=0: COPY_4K if s.account == "mallory" else CONVERTED)
    ellis, dad = _vod(tmp_path, "ellis", "tv"), _vod(tmp_path, "dad", "tv")
    phone, tablet = _vod(tmp_path, "mallory", "phone"), _vod(tmp_path, "mallory", "tablet")
    _live(ellis, CONVERTED)
    _live(dad, CONVERTED)
    vod._runs[phone.id] = COPY_4K  # reserved by _reserve_run, Conversion.start still awaited: phone.run is None
    try:
        assert vod._run_victim(tablet, COPY_4K) is None, "waits for mallory's own start, never stops ellis's run"
        _live(phone, COPY_4K)
        assert vod._run_victim(tablet, COPY_4K) is phone
    finally:
        for s in (ellis, dad, phone):
            s.run = None


def test_a_lone_large_start_still_makes_room(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No run of its account, live or starting: waiting would never free room, so the largest live account gives
    one up, as before (a run alone always starts)."""
    monkeypatch.setattr(vod, "_run_bytes", lambda s, kept=0: COPY_4K if s.account == "mallory" else CONVERTED)
    ellis, dad, tablet = _vod(tmp_path, "ellis", "tv"), _vod(tmp_path, "dad", "tv"), _vod(tmp_path, "mallory", "tablet")
    _live(ellis, CONVERTED)
    _live(dad, CONVERTED * 2)
    starting = _vod(tmp_path, "kid", "tv")
    vod._runs[starting.id] = CONVERTED  # another, lighter account's start under way
    try:
        assert vod._run_victim(tablet, COPY_4K) is dad
    finally:
        for s in (ellis, dad):
            s.run = None


# ----- PT-39: a repeated refused low reuses the screen's copy

_LONG_HLS = """
import pathlib, sys, time
d = pathlib.Path(sys.argv[1])
(d / "init.mp4").write_bytes(b"init")
for i in range(20):
    (d / f"seg{i:05d}.m4s").write_bytes(b"segment")
lines = "".join(f"#EXTINF:6.0,\\nseg{i:05d}.m4s\\n" for i in range(20))
(d / "index.m3u8.tmp").write_text("#EXTM3U\\n#EXT-X-MAP:URI=\\"init.mp4\\"\\n" + lines)
(d / "index.m3u8.tmp").rename(d / "index.m3u8")
time.sleep(30)
"""


@pytest.fixture
def copies(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Each encoder start: a copy whose playlist lists 120 s at once (a copy runs far ahead of real time)."""
    spawned: list[dict[str, Any]] = []

    def fake_args(path: Path, info: dict[str, Any], start: float, audio: int, directory: Path, **_k: Any) -> list[str]:
        spawned.append(info)
        return [sys.executable, "-c", _LONG_HLS, str(directory)]

    monkeypatch.setattr(transcode, "hls_args", fake_args)
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=False, decode=False, reason="test: no GPU"))
    monkeypatch.setattr(gpu, "_active", 0)
    monkeypatch.setattr(transcode, "CPU_LOW_PIXEL_RATE", 0)  # day 18: nor a CPU that takes it (test_d18_server.py)
    return spawned


def _listed(session_id: str) -> None:
    playlist = transcode._hls[session_id].directory / "index.m3u8"
    for _ in range(200):
        if playlist.exists():
            return
        time.sleep(0.025)
    raise AssertionError("the fake copy wrote no playlist")


def test_a_repeated_refused_low_gets_the_screen_s_copy_again(mkv_client, copies) -> None:  # noqa: F811
    client, mid = mkv_client
    first = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert first["quality"] == "auto" and first["quality_reason"], "refused: no GPU"
    _listed(first["session"])
    took = time.monotonic()
    for n in range(1, 40):
        body = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "start": n}).json()
        assert body["session"] == first["session"] and body["quality"] == "auto" and body["quality_reason"]
        assert body["start"] == first["start"] and "replaced" not in body
    took = time.monotonic() - took
    assert len(copies) == 1, f"40 refused asks, {len(copies)} encoder starts ({took:.2f} s)"
    assert first["session"] in transcode._hls
    # A seek past what the copy holds starts a new one, as any event-HLS seek outside the buffer does.
    far = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "start": 900}).json()
    assert far["session"] != first["session"] and len(copies) == 2
    # Another audio track is another copy.
    other_track = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "start": 900, "audio": 1}).json()
    assert other_track["session"] not in (first["session"], far["session"])


def test_an_auto_ask_or_an_ended_copy_starts_as_before(mkv_client, copies) -> None:  # noqa: F811
    client, mid = mkv_client
    first = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    _listed(first["session"])
    auto = client.get(f"/api/media/{mid}/hls", params={"start": 5}).json()
    assert auto["session"] != first["session"] and len(copies) == 2, "an auto ask starts as before"
    # The day-11 web player DELETEs the session a refused low answers with: the next refused low starts a new copy.
    assert client.delete(f"/api/media/hls/{first['session']}").status_code in (200, 204)
    again = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "start": 5}).json()
    assert again["session"] not in (first["session"], auto["session"]) and len(copies) == 3


def test_a_refused_copy_is_only_handed_to_its_own_screen() -> None:
    """The record is by sign-in: another screen's key finds nothing, and a session of another account (a sign-in digest
    can't collide, but the record is checked anyway) is never handed out."""
    from app.routers import media

    class _Event:
        id, account, encoding, quality = "s1", "rowan", False, "auto"

    key, theirs = ("digest-a", 1, 0, False, ""), ("digest-b", 1, 0, False, "")
    transcode._hls["s1"] = _Event()  # type: ignore[assignment]
    try:
        media._keep_refused_copy(key, _Event())  # type: ignore[arg-type]
        assert media._refused_copy(key, "rowan") is transcode._hls["s1"]
        assert media._refused_copy(theirs, "rowan") is None and media._refused_copy(key, "mallory") is None
    finally:
        transcode._hls.pop("s1", None)
        media._refused_copies.clear()
