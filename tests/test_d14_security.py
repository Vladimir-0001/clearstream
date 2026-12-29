"""Day 14 security fixes (pentest cycle 14; docs/SECURITY.md "Day 14: PT-43 to PT-46").

1. PT-43: the account's encoder-start budget (day 13, 40 per 10 s) covered event HLS only. Native-VOD run starts (a
   seek in a session, a start and its probe) and ``/transcode`` re-requests spawned encoders without a bound (212 and
   490 in 10 s from one sign-in). One budget per account is now shared by all three (``media.encoder_start``).
2. PT-44: the day-13 out-of-memory rule could be armed by killing starts before their ``nvenc`` run's first output:
   ``cuda``'s out-of-memory counted, and ``gpu.succeeded`` only ran at a GPU run's exit. An out-of-memory now counts
   only at the ``nvenc`` run (every GPU encoder of the start out of memory), and a run's first output is its success.
3. PT-45: every held first-playlist request polled on its own (0.1 s, two worker-thread calls), uncapped per session.
   One poller per session now, and at most ``transcode.HLS_STARTUP_WAITERS`` waiting requests (then 503).
4. PT-46: each of the rate limiter's 429s wrote a "rate limited" line and an access line. Now one line per key per
   window, with a count, and no access line for those 429s.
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
from app.config import Settings
from app.routers import media
from tests.conftest import login
from tests.test_d13_security import copies  # noqa: F401 - shared fixture
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

ACCESS_LOG = "clearstream.access"

# ----- 1. PT-43: one encoder-start budget per account


@pytest.fixture
def no_gpu(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=False, decode=False, reason="test: no GPU"))
    monkeypatch.setattr(media, "HLS_START_WINDOW", 120.0)  # a slow host can't age the first starts out of the window


class FakeProc:
    """A native-VOD run's encoder that stopped at once with nothing written (``_from_run`` answers 422 fast)."""

    def __init__(self) -> None:
        self.encoder, self.returncode, self.stderr_tail, self.pid = gpu.CPU, 1, "", 4242

    def send_signal(self, sig: int) -> None:
        pass

    def kill(self) -> None:
        pass

    async def wait(self) -> int:
        return 1


class FakeRunConversion:
    """``transcode.Conversion`` for native-VOD runs, without ffmpeg: counts each run's encoder start."""

    starts: list[str] = []  # noqa: RUF012 - reset by the fixture

    def __init__(self, encoders: list[str], build: Any, produced: Any, label: str = "",
                 stages: tuple[str, ...] = transcode.AUDIO_STAGES[:1], sound: Any = None, gpu_out: Any = None,
                 held: Any = None, picture_out: Any = None, gpu_lost_out: Any = None) -> None:
        self.label = label

    async def start(self) -> FakeProc:
        FakeRunConversion.starts.append(self.label)
        return FakeProc()


@pytest.fixture
def vod_runs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setattr(FakeRunConversion, "starts", [])
    return FakeRunConversion.starts


def _fake_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Native-VOD runs through ``FakeRunConversion`` from here on (event HLS before this used the real one)."""
    monkeypatch.setattr(transcode, "Conversion", FakeRunConversion)


@pytest.fixture
def progressive(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Each ``/transcode`` encoder start: a stand-in that writes a few bytes and exits."""
    spawned: list[float] = []

    def fake_ffmpeg(path: Path | str, info: dict[str, Any], start: float, audio_index: int, *,
                    encoder: str = gpu.CPU, audio_stage: str = transcode.AUDIO_STAGES[0]) -> list[str]:
        spawned.append(start)
        return [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ftyp' * 4)"]

    monkeypatch.setattr(transcode, "ffmpeg_args", fake_ffmpeg)
    return spawned


def _native(client: Any, mid: int) -> dict[str, Any]:
    r = client.get(f"/api/media/{mid}/hls", params={"native_vod": True, "force": True})
    assert r.status_code == 200 and r.json()["timeline"] == "vod", r.text
    return r.json()


def _fragment(client: Any, session: str, index: int) -> Any:
    return client.get(f"/api/media/hls/{session}/seg{index:05d}.m4s")


def _account_limit() -> int:
    return media.HLS_ACCOUNT_FACTOR * media.HLS_STARTS_PER_WINDOW


@pytest.mark.usefixtures("fresh_playback", "no_gpu")
def test_native_vod_seeks_use_the_account_s_encoder_starts(mkv_client, vod_runs, monkeypatch) -> None:  # noqa: F811
    """The pentest's seek shape: far-apart fragments of one native-VOD session, each a new run. HEAD started all 45;
    now 40, then 503 with Retry-After, starting nothing and stopping nothing."""
    client, mid = mkv_client
    assert _account_limit() == 40, "production's numbers"
    movie = _native(client, mid)
    _fake_runs(monkeypatch)
    answers = [_fragment(client, movie["session"], 4 * n) for n in range(45)]
    codes = [r.status_code for r in answers]
    assert codes == [422] * 40 + [503] * 5, codes  # 422: the stand-in run wrote nothing (a started encoder)
    assert len(vod_runs) == 40, "no encoder start past the account's budget"
    retry = int(answers[40].headers["Retry-After"])
    assert 1 <= retry <= 121 and "retry in" in answers[40].json()["detail"]
    assert vod.get(movie["session"]) is not None, "the session plays on"


@pytest.mark.usefixtures("fresh_playback", "no_gpu")
def test_transcode_re_requests_use_the_account_s_encoder_starts(mkv_client, progressive) -> None:  # noqa: F811
    """``/transcode`` seeks by re-requesting: HEAD spawned one encoder each (490 in 10 s); now 40, then 429."""
    client, mid = mkv_client
    answers = [client.get(f"/api/media/{mid}/transcode", params={"start": n * 30}) for n in range(43)]
    codes = [r.status_code for r in answers]
    assert codes == [200] * 40 + [429] * 3, codes
    assert len(progressive) == 40
    retry = int(answers[40].headers["Retry-After"])
    assert answers[40].json()["detail"] == (
        f"This account's screens started films 40 times in a few seconds. Try again in {retry} seconds.")


@pytest.mark.usefixtures("fresh_playback", "no_gpu")
def test_event_hls_native_vod_and_transcode_share_one_budget(mkv_client, copies, vod_runs, progressive,  # noqa: F811
                                                             monkeypatch) -> None:
    """15 event starts, 15 native-VOD runs and 10 progressive starts of one account: 40, all answered. Then each path
    is refused (HEAD: native VOD and ``/transcode`` never were)."""
    client, mid = mkv_client
    login(client)
    event = [client.get(f"/api/media/{mid}/hls", params={"start": n * 100}) for n in range(15)]
    assert [r.status_code for r in event] == [200] * 15
    login(client)
    movie = _native(client, mid)
    real = transcode.Conversion
    _fake_runs(monkeypatch)
    assert [_fragment(client, movie["session"], 4 * n).status_code for n in range(15)] == [422] * 15
    monkeypatch.setattr(transcode, "Conversion", real)
    # No new sign-in here: replacing this client's sign-in now ends its film (PR A, F1/F9), and the
    # budget below needs the film alive.
    assert [client.get(f"/api/media/{mid}/transcode", params={"start": n * 30}).status_code
            for n in range(10)] == [200] * 10
    assert (len(copies), len(vod_runs), len(progressive)) == (15, 15, 10)
    refused = client.get(f"/api/media/{mid}/hls", params={"start": 9000})
    assert refused.status_code == 429 and "account's screens" in refused.json()["detail"]
    _fake_runs(monkeypatch)
    assert _fragment(client, movie["session"], 150).status_code == 503
    assert client.get(f"/api/media/{mid}/transcode", params={"start": 900}).status_code == 429
    assert (len(copies), len(vod_runs), len(progressive)) == (15, 15, 10), "nothing started past the budget"


@pytest.mark.usefixtures("fresh_playback", "no_gpu")
def test_a_phone_a_tv_and_an_android_seeking_at_once_all_fit(mkv_client, copies, vod_runs,  # noqa: F811
                                                             monkeypatch) -> None:
    """Guard: each player's busiest normal 10 s in encoder starts, in one window. The web player's greedy feed on
    native VOD: 11 (one run start per seek at most, ten quick taps); the TV on native VOD: 14 (seeks after 700 ms of
    quiet); Android on event HLS: 5 (day 12). All answered, with 10 left for the account."""
    client, mid = mkv_client
    real = transcode.Conversion
    for screen, seeks in (("phone", 11), ("tv", 14)):
        login(client)
        monkeypatch.setattr(transcode, "Conversion", real)
        movie = _native(client, mid)
        _fake_runs(monkeypatch)
        codes = [_fragment(client, movie["session"], 5 + 6 * k).status_code for k in range(seeks)]
        assert codes == [422] * seeks, (screen, codes)  # every run started (the stand-in writes nothing)
    monkeypatch.setattr(transcode, "Conversion", real)
    login(client)
    android = [client.get(f"/api/media/{mid}/hls", params={"start": 2000 + 100 * k}) for k in range(5)]
    assert [r.status_code for r in android] == [200] * 5, [r.text for r in android]
    assert len(vod_runs) + len(copies) == 30 < _account_limit()


def test_a_run_start_past_the_budget_stops_nothing(tmp_path: Path) -> None:
    """``vod._start_run`` refuses before it stops the session's running encoder (the seek is refused, the film plays
    on where it was)."""
    bounds = tuple(float(x) for x in range(0, 61, 6))
    session = vod.VodSession("s", tmp_path / "f.mkv", {"copy_video": False, "duration": 60.0}, 0, tmp_path, bounds,
                             0.0, bounds[:-1], account="ellis", budget=lambda: 7)
    running = object()
    session.run = running  # type: ignore[assignment]
    with pytest.raises(vod.StartLimited) as refused:
        asyncio.run(vod._start_run(session, 5))
    assert refused.value.retry == 7 and isinstance(refused.value, transcode.TranscodePending)
    assert session.run is running


# ----- 2. PT-44: the out-of-memory rule counts only a start whose every GPU encoder ran out


@pytest.fixture
def gpu_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLEARSTREAM_GPU", "auto")
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True, reason="test"))
    monkeypatch.setattr(gpu, "_failures", 0)
    monkeypatch.setattr(gpu, "_active", 0)
    monkeypatch.setattr(gpu, "_recheck_at", 0.0)


DECODE_OOM = ("[hevc @ 0x0] cuvidCreateDecoder(&decoder->decoder, params) failed -> CUDA_ERROR_OUT_OF_MEMORY: out of "
              "memory\n[hevc @ 0x0] Failed setup for format cuda: hwaccel initialisation returned error.\n")
# NVDEC's frame pool for a huge stream took the memory NVENC then needed, in the same ``cuda`` run.
CUDA_RUN_ENCODE_OOM = "[h264_nvenc @ 0x0] InitializeEncoder failed: out of memory (10)\n"
# The card's memory held by another program (tests/test_d13_review_server.py's words).
CUDA_HELD = ("[AVHWDeviceContext @ 0x0] cuCtxCreate(&hwctx->cuda_ctx, desired_flags, hwctx->internal->cuda_device) "
             "failed -> CUDA_ERROR_OUT_OF_MEMORY: out of memory\nDevice creation failed: -542398533.\n")
NVENC_HELD = "[h264_nvenc @ 0x0] OpenEncodeSessionEx failed: out of memory (10): (no details)\n"


def _script(code: int, stderr: str = "", write: Path | None = None, sleep: float = 0.0) -> list[str]:
    body = f"import sys, time, pathlib\nsys.stderr.write({stderr!r}); sys.stderr.flush()\n"
    if write is not None:
        body += f"pathlib.Path({str(write)!r}).write_bytes(b'x')\n"
    body += f"time.sleep({sleep})\n"
    return [sys.executable, "-c", body + f"sys.exit({code})"]


async def _start(out: Path, scripts: dict[str, list[str]], kill_after: float | None = None,
                 chain: tuple[str, ...] = (gpu.CUDA, gpu.NVENC, gpu.CPU)) -> tuple[gpu.Encoder, list[str]]:
    """One session's start over the real fallback chain; ``kill_after``: killed that long after ``nvenc`` spawned
    (a DELETE, or the account's next start replacing it)."""
    tried: list[str] = []
    for f in out.glob("*.m4s"):
        f.unlink()

    def build(encoder: str) -> list[str]:
        tried.append(encoder)
        return scripts[encoder]

    proc = await gpu.Encoder(list(chain), build, lambda: any(out.glob("*.m4s"))).start()
    if kill_after is not None:
        waited = time.monotonic()
        while proc.encoder != gpu.NVENC and time.monotonic() - waited < 10:  # noqa: ASYNC110 - a probe
            await asyncio.sleep(0.02)
        await asyncio.sleep(kill_after)
        proc.kill()
    await proc.wait()
    return proc, tried


@pytest.mark.parametrize("family", [False, True], ids=["idle", "family-film-on-nvenc"])
def test_starts_killed_before_nvenc_s_output_never_switch_it_off(gpu_on: None, tmp_path: Path, family: bool) -> None:
    """The pentest's probe B/C: ``cuda`` out of memory on the crafted file, ``nvenc`` killed 0.3 s in, before its
    first segment. HEAD: one count a start, NVENC off for the house at the 5th (2 s), with or without a family film on
    NVENC. Now none counts: ``nvenc`` didn't run out of memory."""
    if family:
        assert gpu.claim(gpu.NVENC)  # a family member's film playing on nvenc
    scripts = {gpu.CUDA: _script(1, DECODE_OOM), gpu.NVENC: _script(0, sleep=30),
               gpu.CPU: _script(0, write=tmp_path / "seg00000.m4s")}

    async def run() -> None:
        for n in range(gpu.MEMORY_FAILURE_LIMIT + 1):
            _proc, tried = await _start(tmp_path, scripts, kill_after=0.3)
            assert tried == [gpu.CUDA, gpu.NVENC], (n, tried)
            assert gpu.status()["encode"], f"NVENC switched off after {n + 1} killed starts"

    asyncio.run(run())
    assert gpu._status is not None and gpu._status.memory_failures == 0


def test_a_cuda_run_s_encoder_out_of_memory_tries_nvenc_and_never_counts(gpu_on: None, tmp_path: Path) -> None:
    """A huge stream whose NVDEC pool left NVENC no memory in the ``cuda`` run. HEAD: counted, skipped ``nvenc`` and
    played on the CPU; the 5th start switched NVENC off. Now ``nvenc`` (CPU decoding) plays it, and nothing counts."""
    seg = tmp_path / "seg00000.m4s"
    scripts = {gpu.CUDA: _script(1, CUDA_RUN_ENCODE_OOM), gpu.NVENC: _script(0, write=seg),
               gpu.CPU: _script(0, write=seg)}

    async def run() -> None:
        for n in range(gpu.MEMORY_FAILURE_LIMIT + 1):
            proc, tried = await _start(tmp_path, scripts)
            assert tried == [gpu.CUDA, gpu.NVENC] and proc.encoder == gpu.NVENC, (n, tried)

    asyncio.run(run())
    assert gpu.status()["encode"] and gpu._status is not None and gpu._status.memory_failures == 0


def test_a_gpu_run_s_first_output_is_its_success(gpu_on: None, tmp_path: Path) -> None:
    """A film playing on ``nvenc`` resets the out-of-memory run at its first segment, not when it ends an hour later
    (HEAD: only at its exit)."""
    assert gpu._status is not None
    gpu._status.memory_failures = gpu.MEMORY_FAILURE_LIMIT - 1
    scripts = {gpu.NVENC: _script(0, write=tmp_path / "seg00000.m4s", sleep=30), gpu.CPU: _script(0)}

    async def run() -> int:
        proc = await gpu.Encoder([gpu.NVENC, gpu.CPU], lambda e: scripts[e], lambda: any(tmp_path.glob("*.m4s"))
                                 ).start()
        try:
            waited = time.monotonic()
            while gpu._status.memory_failures and time.monotonic() - waited < 5 * gpu.OUTPUT_POLL + 3:  # noqa: ASYNC110
                await asyncio.sleep(0.05)
            assert proc.returncode is None, "still running"
            return gpu._status.memory_failures
        finally:
            proc.kill()
            await proc.wait()

    assert asyncio.run(run()) == 0


def test_a_held_card_still_switches_off_and_the_reason_is_true(gpu_on: None, tmp_path: Path) -> None:
    """Guard and the log's reason: a card whose memory is held elsewhere fails ``cuda`` and ``nvenc`` in every start,
    so MEMORY_FAILURE_LIMIT starts (one count each) switch NVENC off, also with one family film on NVENC. The reason
    said "with the GPU otherwise idle"; it names the other session now. HEAD: off after 3 starts (two counts each)."""
    assert gpu.claim(gpu.NVENC)  # one family film on nvenc meanwhile
    scripts = {gpu.CUDA: _script(1, CUDA_HELD), gpu.NVENC: _script(1, NVENC_HELD),
               gpu.CPU: _script(0, write=tmp_path / "seg00000.m4s")}

    async def run() -> None:
        for n in range(gpu.MEMORY_FAILURE_LIMIT):
            assert gpu.status()["encode"], f"switched off before start {n + 1}"
            _proc, tried = await _start(tmp_path, scripts)
            assert tried == [gpu.CUDA, gpu.NVENC, gpu.CPU], (n, tried)

    asyncio.run(run())
    reason = gpu.status()["reason"]
    assert not gpu.status()["encode"] and "out-of-memory" in reason
    assert "otherwise idle" not in reason and "1 other GPU session(s) of ours" in reason


# ----- 3. PT-45: one poller per session's first playlist, at most HLS_STARTUP_WAITERS waiting


class RunningProc:
    """An event session's encoder still running (never ends here)."""

    def __init__(self) -> None:
        self.returncode, self.encoder, self.stderr_tail = None, gpu.CPU, ""


def _not_ready(directory: Path) -> None:
    """One 1 s segment: less than the day-12 amount, so the first playlist is held."""
    (directory / "seg00000.m4s").write_bytes(b"x")
    (directory / "index.m3u8").write_text('#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:1.000000,\nseg00000.m4s\n')


def _ready(directory: Path) -> None:
    (directory / "init.mp4").write_bytes(b"init")
    lines = ['#EXTM3U', '#EXT-X-MAP:URI="init.mp4"']
    for i in range(3):
        (directory / f"seg{i:05d}.m4s").write_bytes(b"x")
        lines += ["#EXTINF:2.000000,", f"seg{i:05d}.m4s"]
    (directory / "index.m3u8").write_text("\n".join(lines) + "\n")


@pytest.fixture
def held_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[transcode.HlsSession, list[float]]:
    """An event session whose first playlist is held, in ``transcode._hls``; returns it and each ``startup_ready``
    call's time."""
    session = transcode.HlsSession("held0001", 1, tmp_path, RunningProc())  # type: ignore[arg-type]
    _not_ready(tmp_path)
    monkeypatch.setitem(transcode._hls, session.id, session)
    calls: list[float] = []
    real = transcode.HlsSession.startup_ready

    def counted(self: transcode.HlsSession, deadline: float | None = None) -> bool:
        calls.append(time.monotonic())
        return real(self, deadline)

    monkeypatch.setattr(transcode.HlsSession, "startup_ready", counted)
    monkeypatch.setattr(transcode, "HLS_START_TIMEOUT", 1.0)
    return session, calls


async def _ask_first(session: transcode.HlsSession) -> tuple[str, float]:
    asked = time.monotonic()
    try:
        await transcode.hls_file(session.id, "index.m3u8")
    except transcode.TranscodePending:
        return "503", time.monotonic() - asked
    return "200", time.monotonic() - asked


def test_held_first_playlist_requests_share_one_poller_and_are_capped(held_session) -> None:
    """20 held requests of one session for 1 s. HEAD: all 20 waited, each polling (about 200 ``startup_ready`` calls
    in worker threads). Now 8 wait on one poller (about 10 calls), and the other 12 get 503 at once."""
    session, calls = held_session

    async def run() -> list[tuple[str, float]]:
        return list(await asyncio.gather(*(_ask_first(session) for _ in range(20))))

    answers = asyncio.run(run())
    at_once = [took for code, took in answers if code == "503" and took < 0.5]
    waited = [took for code, took in answers if code == "503" and took >= 0.9]
    assert transcode.HLS_STARTUP_WAITERS == 8
    assert (len(at_once), len(waited)) == (12, 8), answers
    assert len(calls) <= 2 * (1.0 / transcode.HLS_STARTUP_POLL) + 4, f"{len(calls)} polls for 20 requests in 1 s"
    assert session.startup_waits == [], "every request left"


def test_the_waiting_requests_all_get_the_playlist_when_it_is_ready(held_session) -> None:
    """Guard: the 8 requests waiting on the one poller are each answered (200) once the encoder has written enough,
    and a later request is answered at once."""
    session, _calls = held_session
    waiters = getattr(transcode, "HLS_STARTUP_WAITERS", 8)  # a guard: passes on b68f0df too

    async def run() -> list[tuple[str, float]]:
        asks = [asyncio.create_task(_ask_first(session)) for _ in range(waiters)]
        await asyncio.sleep(0.3)
        _ready(session.directory)
        answers = list(await asyncio.gather(*asks))
        answers.append(await _ask_first(session))
        return answers

    answers = asyncio.run(run())
    assert [code for code, _took in answers] == ["200"] * (waiters + 1), answers
    assert all(took < 0.9 for _code, took in answers), answers


# ----- 4. PT-46: the rate limiter's own 429s


def test_a_flood_of_429s_writes_one_line_per_window_and_no_access_lines(make_client, settings: Settings,
                                                                         caplog) -> None:
    """The pentest's log flood: one client past its read budget. HEAD wrote a "rate limited" line and an access line
    for each 429 (60-77 KiB/s, 30 MB of logs in 6-8 minutes). Now one line per key per window, then one with the
    count of the refusals it didn't write."""
    base = make_client(settings.model_copy(update={"rate_limit_read_per_minute": 3}))
    if caplog.handler not in logging.getLogger().handlers:  # the app's logging setup replaced the root's handlers
        logging.getLogger().addHandler(caplog.handler)
    caplog.set_level(logging.INFO, logger=ACCESS_LOG)
    codes = [base.get("/api/auth/session").status_code for _ in range(50)]
    assert codes.count(429) == 47
    limited = [r for r in caplog.records if r.name == ACCESS_LOG and r.getMessage() == "rate limited"]
    access = [r for r in caplog.records if r.name == ACCESS_LOG and r.getMessage() == "request"]
    assert len(limited) == 1 and limited[0].suppressed == 0, [r.__dict__.get("suppressed") for r in limited]
    assert limited[0].path == "/api/auth/session" and limited[0].bucket == "read"
    assert [r.status for r in access] == [c for c in codes if c != 429], "no access line for the limiter's 429s"
    for entry in base.app.state.cs._refusal_lines.values():
        entry[0] = 0.0  # the window ended
    assert base.get("/api/auth/session").status_code == 429
    limited = [r for r in caplog.records if r.name == ACCESS_LOG and r.getMessage() == "rate limited"]
    assert len(limited) == 2 and limited[1].suppressed == 46, "the refusals it didn't write, counted"


@pytest.mark.usefixtures("fresh_playback", "no_gpu")
def test_a_route_s_own_429_keeps_its_access_line(mkv_client, copies, monkeypatch, caplog) -> None:  # noqa: F811
    """Guard: only the rate limiter's 429s lose the access line; a start limit's 429 (the route's) keeps it."""
    caplog.set_level(logging.INFO, logger=ACCESS_LOG)
    monkeypatch.setattr(media, "HLS_STARTS_PER_WINDOW", 1)
    client, mid = mkv_client
    assert [client.get(f"/api/media/{mid}/hls", params={"start": n * 100}).status_code for n in range(2)] == [200, 429]
    access = [r for r in caplog.records if r.name == ACCESS_LOG and r.getMessage() == "request"
              and r.path == f"/api/media/{mid}/hls"]
    assert [r.status for r in access] == [200, 429]
