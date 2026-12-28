"""Bug #3: found subtitles fitted while you watch (docs/SUBTITLE-LIVE-FIT.md).

A Get subtitles press found a file made for another copy; its fit waited for the idle sweep, so the person watched
the whole film out of time. Now it is fitted at once, during playback too: the soundtrack read is paced (``RATE``),
paused whole (SIGSTOP, never re-read) while any viewer waits on the disk or the encoder, and a stopped ffmpeg never
outlives the read, its timeout or the app. The players learn of a new timing from ``X-Subtitle-Timing``.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import health, subfinder, subsync, subtitle_recheck, subtitles, transcode, vod
from tests.same_bytes import same_bytes
from tests.test_d29_subs_p0 import Provider, _films
from tests.test_d30_subs_r3 import _srt

NAS = Path(__file__).resolve().parents[1]
MiB = 1024 * 1024
# What ffmpeg does to the file, in small steps: read it whole, a chunk and a short rest at a time (argv: path, rest),
# then print how many bytes it read (``read_speech`` below turns that into the "steps").
READER = """
import sys, time
n = 0
rest = float(sys.argv[2])
with open(sys.argv[1], "rb") as fh:
    while True:
        chunk = fh.read(32768)
        if not chunk:
            break
        n += len(chunk)
        time.sleep(rest)
print(n)
"""
AUDIO = {"index": 0, "channels": 2, "language": "eng"}


def _reader(monkeypatch: pytest.MonkeyPatch, rest: str = "0.01") -> None:
    monkeypatch.setattr(subsync, "speech_command", lambda path, audio: [sys.executable, "-c", READER, str(path), rest])
    monkeypatch.setattr(subsync, "read_speech", lambda text: int(text.strip() or 0))


def _film(tmp_path: Path, size: int = 2 * MiB) -> Path:
    film = tmp_path / "film.mkv"
    film.write_bytes(os.urandom(size))
    return film


def _state(pid: int) -> str:
    """The process's state letter (T: stopped), "" once it is gone."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return ""


def _the_read() -> int:
    with subsync._live_lock:
        return next(iter(subsync._live)).pid


def _ms(seconds: float) -> int:
    return round(seconds * 1000)


# ----- the read: paced, paused whole, never left stopped


def test_a_fit_while_people_watch_reads_at_the_paced_rate_and_reads_every_byte_once(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    film = _film(tmp_path)
    _reader(monkeypatch)
    began = time.monotonic()
    assert subsync.speech(film, AUDIO, hold=lambda: False)[0] == film.stat().st_size
    unpaced = _ms(time.monotonic() - began)

    monkeypatch.setattr(subsync, "RATE", MiB // 2)
    monkeypatch.setattr(subsync, "BURST", MiB // 4)
    seen: list[tuple[float, int]] = []
    began = time.monotonic()

    def hold() -> bool:
        read = subsync._rchar(_the_read())
        if read is not None:
            seen.append((time.monotonic() - began, read))
        return False

    assert subsync.speech(film, AUDIO, hold=hold)[0] == film.stat().st_size, "every byte, each once"
    paced = _ms(time.monotonic() - began)
    assert len(seen) >= 4 and paced >= 1500 and paced > 2 * unpaced, (paced, unpaced)
    # Its own start (~0.2 MB) and one tick's reading (TICK at the reader's ~3 MB/s) on top of the allowance.
    slack = MiB
    assert all(read <= subsync.RATE * at + subsync.BURST + slack for at, read in seen), seen


def test_a_held_fit_is_stopped_and_resumes_where_it_was_and_held_time_is_not_its_timeout(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    film = _film(tmp_path)
    _reader(monkeypatch, "0.02")
    monkeypatch.setattr(subsync, "TIMEOUT", 3.0)
    asked = 0
    states: list[str] = []

    def hold() -> bool:
        nonlocal asked
        asked += 1
        if 2 <= asked <= 16:
            states.append(_state(_the_read()))
        return asked <= 16  # ~4 s held: longer than TIMEOUT

    began = time.monotonic()
    assert subsync.speech(film, AUDIO, hold=hold)[0] == film.stat().st_size, "resumed where it was, not read again"
    assert states and set(states) == {"T"}, states
    assert _ms(time.monotonic() - began) > 3000


def test_a_stopped_paced_read_that_runs_out_of_time_is_deferred_and_reaped(tmp_path: Path,
                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """#832 round 1: a paced read of a huge file (a 75-80 GB remux while someone watches) that runs past TIMEOUT
    is done later by the sweep, unpaced; it is never a failure that marks the subtitle tried for good."""
    film = _film(tmp_path)
    _reader(monkeypatch, "0.05")
    monkeypatch.setattr(subsync, "RATE", 1)  # always ahead: stopped for good unless TIMEOUT ends it
    monkeypatch.setattr(subsync, "BURST", 0)
    monkeypatch.setattr(subsync, "TIMEOUT", 2.0)
    pids: list[int] = []

    def hold() -> bool:
        pids.append(_the_read())
        return False

    with pytest.raises(subsync.Deferred, match="out of time"):
        subsync.speech(film, AUDIO, hold=hold)
    assert pids and _state(pids[0]) == "" and not subsync._live


def test_an_unpaced_read_that_runs_out_of_time_still_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    film = _film(tmp_path)
    _reader(monkeypatch, "0.05")  # 64 chunks, ~3 s
    monkeypatch.setattr(subsync, "TIMEOUT", 1.0)
    monkeypatch.setattr(subsync, "POLL", 0.2)
    with pytest.raises(health.CheckFailed, match="TimeoutExpired"):
        subsync.speech(film, AUDIO)
    assert not subsync._live


@pytest.mark.parametrize("paced", [True, False])
def test_the_monitor_defers_a_paced_fit_that_ran_out_of_time_on_the_fit_s_own_thread(
        authed: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paced: bool) -> None:
    """The monitor's view of the two above: paced, "deferred" and nothing recorded (the sweep fits it later);
    unpaced, "failed" and recorded as tried. Either way the read runs on the fit's single thread, never one of the
    job threads Roku previews, warm-ups and credits share, and that thread ends with the app (``jobs.close_fit``)."""
    from app import jobs
    from app.routers import media

    state = authed.app.state.cs  # type: ignore[attr-defined]
    monitor = health.HealthMonitor(state)
    film = _film(tmp_path)
    srt = tmp_path / "en.srt"
    srt.write_bytes(_srt([(1, 2)]))
    _reader(monkeypatch, "0.05")
    monkeypatch.setattr(subsync, "RATE", 1)
    monkeypatch.setattr(subsync, "BURST", 0)
    monkeypatch.setattr(subsync, "TIMEOUT", 1.5)
    monkeypatch.setattr(subsync, "POLL", 0.2)
    monkeypatch.setattr(health, "busy", lambda state=None: None)
    monkeypatch.setattr(media, "_resolve", lambda state, media_id, **_: (film, None))
    threads: list[str] = []

    def align(path: Path, srt: Path, facts: Any = None, stop: Any = None, expected: Any = None,
              hold: Any = None, *, heard: Any = None) -> None:
        threads.append(threading.current_thread().name)
        subsync.speech(path, AUDIO, stop, hold)

    monkeypatch.setattr(subsync, "align", align)
    hold = (lambda: False) if paced else None
    assert asyncio.run(monitor._fit_one(1, srt, None, hold)) == ("deferred" if paced else "failed")
    assert subsync.needs_fit(srt) is paced
    assert len(threads) == 1 and threads[0].startswith("clearstream-fit"), threads
    assert asyncio.run(jobs.close_fit()) is True and jobs._fit_pool is None
    assert not [t for t in threading.enumerate() if t.name.startswith("clearstream-fit")]


def test_a_read_held_for_hours_is_deferred_and_reaped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    film = _film(tmp_path)
    _reader(monkeypatch, "0.05")
    monkeypatch.setattr(subsync, "WALL", 2.0)
    pids: list[int] = []

    def hold() -> bool:
        pids.append(_the_read())
        return True

    with pytest.raises(subsync.Deferred, match="held"):
        subsync.speech(film, AUDIO, hold=hold)
    assert pids and _state(pids[0]) == "" and not subsync._live


def test_the_app_stopping_kills_a_stopped_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    film = _film(tmp_path)
    _reader(monkeypatch, "0.05")
    stopped = threading.Event()
    pids: list[int] = []
    raised: list[BaseException] = []

    def hold() -> bool:
        pid = _the_read()
        pids.append(pid)
        if _state(pid) == "T":
            stopped.set()
        return True

    def read() -> None:
        try:
            subsync.speech(film, AUDIO, hold=hold)
        except BaseException as exc:  # noqa: BLE001 - handed to the test
            raised.append(exc)

    worker = threading.Thread(target=read)
    worker.start()
    assert stopped.wait(10), "held: stopped"
    subsync.close()
    worker.join(10)
    assert not worker.is_alive() and len(raised) == 1 and isinstance(raised[0], subsync.Deferred), raised
    assert _state(pids[0]) == "" and not subsync._live


def test_no_read_starts_once_the_app_is_stopping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def never(*a: Any, **k: Any) -> Any:
        raise AssertionError("started a read as the app stopped")

    monkeypatch.setattr(subsync.subprocess, "Popen", never)
    subsync.closing.set()
    with pytest.raises(subsync.Deferred):
        subsync.speech(tmp_path / "film.mkv", AUDIO, hold=lambda: False)


def test_every_read_starts_under_setpriv_and_without_it_no_paced_read_starts(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#832 round 1: the parent-death prefix is really on the command, and a paced read (which stops ffmpeg) never
    starts without it: the sweep fits that file later, unpaced. A read that never pauses may still start."""
    film = _film(tmp_path, 64 * 1024)
    _reader(monkeypatch, "0")
    real = subprocess.Popen
    argv: list[list[str]] = []

    def popen(args: list[str], *a: Any, **k: Any) -> Any:
        argv.append(list(args))
        return real(args, *a, **k)

    monkeypatch.setattr(subsync.subprocess, "Popen", popen)
    monkeypatch.setattr(subsync, "_parent_death", lambda: ("/usr/bin/setpriv", "--pdeathsig", "KILL"))
    if not Path("/usr/bin/setpriv").exists():
        pytest.skip("needs /usr/bin/setpriv (util-linux)")
    assert subsync.speech(film, AUDIO, hold=lambda: False)[0] == film.stat().st_size
    assert argv[-1][:3] == ["/usr/bin/setpriv", "--pdeathsig", "KILL"], argv
    monkeypatch.setattr(subsync, "_parent_death", lambda: ())
    argv.clear()
    with pytest.raises(subsync.Deferred, match="setpriv"):
        subsync.speech(film, AUDIO, hold=lambda: False)
    assert argv == [], "a paced read started without its parent-death guard"
    assert subsync.speech(film, AUDIO)[0] == film.stat().st_size, "an unpaced read never stops ffmpeg: it may start"


def test_the_image_has_setpriv_and_ci_does_too() -> None:
    """The app image fails to build without a working ``setpriv --pdeathsig`` (util-linux, Essential in Debian, so
    never removed by accident without this line noticing); the CI image runs the paced tests, so it has it too."""
    text = (NAS / "Dockerfile").read_text()
    runtime = text[text.index("AS runtime"):]
    assert "setpriv --pdeathsig KILL true" in runtime[:runtime.index("USER clearstream")]
    if os.environ.get("CI") or os.environ.get("GITEA_ACTIONS"):
        assert shutil.which("setpriv"), "the CI image lost setpriv: the paced fit tests would not run as built"
    subsync._parent_death.cache_clear()
    try:
        assert bool(subsync._parent_death()) is bool(shutil.which("setpriv"))
    finally:
        subsync._parent_death.cache_clear()


def test_without_proc_io_the_read_is_paced_by_a_duty_cycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    film = _film(tmp_path)
    _reader(monkeypatch)
    monkeypatch.setattr(subsync, "_rchar", lambda pid: None)
    monkeypatch.setattr(subsync, "_blind", False)
    assert subsync.speech(film, AUDIO, hold=lambda: False)[0] == film.stat().st_size
    assert subsync._blind, "said once, then the duty cycle"


CHILD = """
import os, sys
from pathlib import Path
from app import subsync

subsync.speech_command = lambda path, audio: [sys.executable, "-c", sys.argv[2], str(path), "0.05"]

def hold():
    with subsync._live_lock:
        pid = next(iter(subsync._live)).pid
    if Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "T":
        print(pid, flush=True)
        os._exit(0)  # the app dies without close(): no finally, no SIGKILL from it
    return True

subsync.speech(Path(sys.argv[1]), {"index": 0, "channels": 2}, hold=hold)
"""


@pytest.mark.skipif(shutil.which("setpriv") is None, reason="needs setpriv (util-linux)")
def test_a_stopped_read_dies_with_the_app(tmp_path: Path) -> None:
    film = _film(tmp_path)
    child = subprocess.run([sys.executable, "-c", CHILD, str(film), READER], cwd=NAS, capture_output=True,  # noqa: S603
                           text=True, timeout=60, check=False)
    assert child.stdout.strip().isdigit(), child.stderr
    pid = int(child.stdout)
    deadline = time.monotonic() + 10
    while _state(pid) not in ("", "Z") and time.monotonic() < deadline:
        time.sleep(1)
    assert _state(pid) in ("", "Z"), "a stopped ffmpeg outlived the app"


# ----- the watchdog: each way of playing says how long a viewer waited


@pytest.fixture
def calm(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, float]]:
    """No slow wait lately; each ``note_wait`` recorded as well as noted."""
    monkeypatch.setattr(health, "_slow_at", -1e9)
    noted: list[tuple[str, float]] = []
    real = health.note_wait

    def note(kind: str, seconds: float) -> None:
        noted.append((kind, seconds))
        real(kind, seconds)

    monkeypatch.setattr(health, "note_wait", note)
    return noted


def test_each_path_has_its_own_threshold_and_a_slow_wait_holds_fits_for_a_while(calm: Any,
                                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    for kind, threshold in health.SLOW_WAITS.items():
        monkeypatch.setattr(health, "_slow_at", -1e9)
        health.note_wait(kind, threshold * 0.9)
        assert not health.play_lagging(), kind
        health.note_wait(kind, threshold)
        assert health.play_lagging(), kind
    assert set(health.SLOW_WAITS) == {"direct", "remux", "transcode"}
    monkeypatch.setattr(health, "_slow_at", time.monotonic() - health.SLOW_HOLD - 1)
    assert not health.play_lagging(), "it ends"


def _writing(where: Path, done: threading.Event) -> threading.Thread:
    """A download landing on the same disk: 1 MiB blocks, each flushed to it."""

    def write() -> None:
        with (where / "download.part").open("wb") as fh:
            while not done.is_set():
                fh.write(os.urandom(MiB))
                fh.flush()
                os.fsync(fh.fileno())

    return threading.Thread(target=write, daemon=True)


def test_direct_play_reports_each_read_while_a_download_writes_to_the_same_disk(tmp_path: Path,
                                                                                calm: list[tuple[str, float]]) -> None:
    from app.routers import media

    film = _film(tmp_path, 3 * MiB + 5)
    done = threading.Event()
    writer = _writing(tmp_path, done)
    writer.start()

    async def play() -> bytes:
        return b"".join([chunk async for chunk in media._iter_file(film, 0, film.stat().st_size, media_id=7)])

    try:
        same_bytes(asyncio.run(play()), film)
    finally:
        done.set()
        writer.join(10)
    chunks = -(-film.stat().st_size // media.CHUNK_SIZE)
    assert [kind for kind, _ in calm] == ["direct"] * chunks


def test_a_slow_direct_read_pauses_a_fit_running_beside_a_download(tmp_path: Path, calm: Any,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import media

    film = _film(tmp_path)
    fit = tmp_path / "fit"
    fit.mkdir()
    soundtrack = _film(fit)
    _reader(monkeypatch, "0.02")
    monkeypatch.setattr(health, "SLOW_HOLD", 2.0)
    slow = health.SLOW_WAITS["direct"]
    real_open = Path.open

    class Slow:
        def __init__(self, fh: Any) -> None:
            self.fh = fh

        def read(self, n: int) -> bytes:
            time.sleep(slow)  # the disk, busy: the viewer waits this long for one read
            return self.fh.read(n)

        def __getattr__(self, name: str) -> Any:
            return getattr(self.fh, name)

    def opened(self: Path, *a: Any, **k: Any) -> Any:
        fh = real_open(self, *a, **k)
        return Slow(fh) if self == film else fh

    monkeypatch.setattr(Path, "open", opened)

    async def one_read() -> None:
        async for _chunk in media._iter_file(film, 0, media.CHUNK_SIZE, media_id=7):
            pass

    done = threading.Event()
    writer = _writing(tmp_path, done)
    writer.start()
    try:
        asyncio.run(one_read())
        assert health.play_lagging(), "a slow read is seen"
        states: list[str] = []

        def hold() -> bool:
            states.append(_state(_the_read()))
            return health.play_lagging()

        began = time.monotonic()
        assert subsync.speech(soundtrack, AUDIO, hold=hold)[0] == soundtrack.stat().st_size
    finally:
        done.set()
        writer.join(10)
    assert "T" in states and _ms(time.monotonic() - began) >= 1500, states


@pytest.mark.anyio
async def test_remux_reports_a_fragment_the_player_waited_on_and_not_one_fetched_ahead(
        tmp_path: Path, calm: list[tuple[str, float]], monkeypatch: pytest.MonkeyPatch) -> None:
    async def convert(session: Any, index: int) -> tuple[bytes, bytes]:
        result = (b"init", b"media")
        vod._remember((session.id, index), result)
        return result

    monkeypatch.setattr(vod, "_generate", convert)
    session = vod.VodSession("d42remux", tmp_path / "film.mkv", {"copy_video": False}, 0, tmp_path,
                             tuple(float(6 * i) for i in range(12)), 0.0, tuple(float(6 * i) for i in range(11)),
                             owner="ellis", account="ellis")
    mine = [key for key in vod._cache if key[0] == session.id]  # a rerun in one process must still wait once
    for key in mine:
        vod._cache.pop(key)
    vod._sessions[session.id] = session
    try:
        assert await vod.file(session, "seg00000.m4s") == b"media"
        assert [kind for kind, _ in calm] == ["remux"]
        await vod.file(session, "seg00001.m4s", ahead=True)
        await vod.file(session, "seg00000.m4s")  # kept: no wait at all
        assert [kind for kind, _ in calm] == ["remux"]
    finally:
        vod._sessions.pop(session.id, None)
        for key in [key for key in vod._cache if key[0] == session.id]:
            vod._cache.pop(key)


@pytest.mark.anyio
async def test_a_transcode_reports_a_segment_the_player_waited_on(tmp_path: Path,
                                                                 calm: list[tuple[str, float]]) -> None:
    for name in ("index.m3u8", "seg00000.m4s"):
        (tmp_path / name).write_bytes(b"x")
    event = transcode.HlsSession("d42hls", 1, tmp_path, process=type("P", (), {"returncode": None})(), requested=0)
    transcode._hls[event.id] = event
    try:
        await transcode.hls_file(event.id, "index.m3u8")
        assert calm == [], "the playlist is no segment"
        await transcode.hls_file(event.id, "seg00000.m4s")
        assert [kind for kind, _ in calm] == ["transcode"]
    finally:
        transcode._hls.pop(event.id, None)


# ----- one fit at a time, the watched file's first; the sweep yields


def test_the_watched_file_s_find_is_fitted_first_and_held_by_the_watchdog(authed: TestClient,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    state = authed.app.state.cs  # type: ignore[attr-defined]
    monitor = health.HealthMonitor(state)
    found = [(1, Path("/a/en.srt")), (2, Path("/b/en.srt")), (3, Path("/c/en.srt"))]
    monkeypatch.setattr(health, "fit_candidates", lambda state: found)
    monkeypatch.setattr(health, "watched_media", lambda: {2})
    order: list[int] = []

    async def fit_one(media_id: int, srt: Path, stop: Any, hold: Any = None) -> str:
        assert monitor.fit_lock.locked() and stop is None and hold == monitor._hold
        order.append(media_id)
        return "fitted"

    monkeypatch.setattr(monitor, "_fit_one", fit_one)

    async def go() -> None:
        monitor._loop = asyncio.get_running_loop()
        for media_id in (1, 3, 2):
            monitor.fit_soon(media_id)
        assert monitor.soon_waiting()
        assert monitor._soon_task is not None
        await monitor._soon_task

    asyncio.run(go())
    assert order == [2, 1, 3] and not monitor.soon_waiting()


def test_the_sweep_s_fits_and_rechecks_yield_to_a_found_subtitle(authed: TestClient,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    state = authed.app.state.cs  # type: ignore[attr-defined]
    monitor = health.HealthMonitor(state)
    monitor._soon[9] = None

    def listed(state: Any) -> list[tuple[int, Path]]:
        return [(1, Path("/a/en.srt"))]

    async def fit_one(*a: Any, **k: Any) -> str:
        raise AssertionError("the sweep fitted before the found subtitle")

    monkeypatch.setattr(health, "fit_candidates", listed)
    monkeypatch.setattr(monitor, "_fit_one", fit_one)
    assert asyncio.run(monitor.fit_pass()) == 0
    monkeypatch.setattr(health, "fit_candidates", lambda state: pytest.fail("the recheck read the list"))
    assert asyncio.run(subtitle_recheck.run(monitor)) == 0


def test_a_sweep_fit_waiting_for_quiet_gives_way_to_a_found_subtitle(authed: TestClient, tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    state = authed.app.state.cs  # type: ignore[attr-defined]
    monitor = health.HealthMonitor(state)
    srt = tmp_path / "en.srt"
    srt.write_bytes(_srt([(1, 2)]))
    monkeypatch.setattr(health, "busy", lambda state=None: "someone is watching")
    monitor._soon[9] = None
    assert asyncio.run(monitor._fit_one(1, srt, None)) == "deferred"
    assert subsync.needs_fit(srt), "nothing recorded: fitted later"


def test_a_found_fit_that_dies_never_leaves_the_sweep_waiting(authed: TestClient,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """#832 round 1: ``soon_waiting`` makes the sweep's fits and rechecks yield; if ``_fit_soon`` dies on an
    unexpected error (or is cancelled) with files still queued, they must not yield to it for ever."""
    state = authed.app.state.cs  # type: ignore[attr-defined]
    monitor = health.HealthMonitor(state)

    def broken() -> set[int]:
        raise RuntimeError("the playback list broke")

    monkeypatch.setattr(health, "watched_media", broken)

    async def go() -> None:
        monitor._loop = asyncio.get_running_loop()
        monitor.fit_soon(1)
        monitor.fit_soon(2)
        assert monitor.soon_waiting() and monitor._soon_task is not None
        with pytest.raises(RuntimeError, match="broke"):
            await monitor._soon_task

    asyncio.run(go())
    assert not monitor.soon_waiting()


# ----- what the players are told: fitting or settled, never "synced"


def test_the_timing_says_fitting_then_settled_with_a_new_version_and_never_synced(
        authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import media

    state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, Provider())
    media_id = ids["Film.mkv"]
    path, _row = media._resolve(state, media_id)
    where = subfinder.folder(path)
    where.mkdir(parents=True)
    srt = where / "en.srt"
    srt.write_bytes(_srt([(1, 2), (3, 4)]))
    (where / health.MEDIA_MARK).write_text(str(media_id))

    async def vtt(path: Path, track: str, cache_root: Path, at: float | None = None, ahead: bool = False,
                  stored: Any = None, owner: str | None = None, media_root: Path | None = None,
                  source: str | None = None, reach: Any = None) -> bytes:
        return b"WEBVTT\n\n" + subtitles._source(path, track, media_root).read_bytes().replace(b",", b".")

    monkeypatch.setattr(subtitles, "vtt", vtt)

    def ask() -> tuple[str, bytes]:
        answer = authed.get(f"/api/media/{media_id}/subtitles/fen.vtt")
        assert answer.status_code == 200, answer.text
        timing = answer.headers["x-subtitle-timing"]
        assert answer.content.endswith(f"\n\n{subtitles.TIMING_NOTE} {timing}\n".encode()), answer.content[-80:]
        assert b"synced" not in answer.content.lower() and "synced" not in timing
        return timing, answer.content

    timing, body = ask()
    state_, before = timing.split()
    assert state_ == "fitting" and b"Line 1." in body

    subsync.note(srt, status="unverified", fitted_at=time.time())
    assert ask()[0] == f"settled {before}", "unverified: the cues and their version as they were"

    srt.with_name("en.sync.json").unlink()
    srt.write_bytes(_srt([(2, 3), (4, 5)]))  # a fit rewrote it
    subsync.note(srt, status="aligned", a=1.0, b=1.0, fitted_at=time.time())
    settled, after = ask()[0].split()
    assert settled == "settled" and after != before
    assert subtitles.timing(path, "e1") is None, "only found tracks are fitted"


# ----- real ffmpeg: MKV and both MP4 layouts read alike, from the file itself


def _boxes(path: Path) -> list[bytes]:
    names = []
    with path.open("rb") as fh:
        while head := fh.read(8):
            size, name = struct.unpack(">I4s", head)
            if size == 1:
                size = struct.unpack(">Q", fh.read(8))[0] - 8
            names.append(name)
            fh.seek(size - 8, os.SEEK_CUR)
    return names


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_mkv_and_both_mp4_layouts_are_read_alike_and_an_index_at_the_end_can_t_come_from_a_pipe(
        tmp_path: Path) -> None:
    def ffmpeg(*args: str, **kw: Any) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args],  # noqa: S603, S607
                              capture_output=True, timeout=120, check=False, **kw)

    mkv, faststart, tail = tmp_path / "a.mkv", tmp_path / "fast.mp4", tmp_path / "tail.mp4"
    made = ffmpeg("-f", "lavfi", "-i", "sine=f=1000:d=30", "-af", "volume='if(lt(mod(t,3),1.5),1,0)':eval=frame",
                  "-ac", "1", "-c:a", "aac", str(mkv))
    assert made.returncode == 0, made.stderr
    assert ffmpeg("-i", str(mkv), "-c", "copy", "-movflags", "+faststart", str(faststart)).returncode == 0
    assert ffmpeg("-i", str(mkv), "-c", "copy", str(tail)).returncode == 0
    fast_boxes, tail_boxes = _boxes(faststart), _boxes(tail)
    assert fast_boxes.index(b"moov") < fast_boxes.index(b"mdat")
    assert tail_boxes.index(b"moov") > tail_boxes.index(b"mdat"), "the index at the end"

    steps = [subsync.speech(film, {"index": 0, "channels": 1}, hold=lambda: False)[0]
             for film in (mkv, faststart, tail)]
    assert steps[0] and steps[0] == steps[1] == steps[2], [bin(s).count("1") for s in steps]

    for film, works in ((faststart, True), (tail, False)):
        with film.open("rb") as fh:
            piped = ffmpeg("-i", "pipe:0", "-f", "null", "-", stdin=fh)
        read = piped.returncode == 0 and b"Invalid data" not in piped.stderr  # 4.4 can exit 0 after it
        assert read is works, (film.name, piped.stderr[-300:])
