"""Day 11 review fixes, server team (docs/STREAMING.md "Day 11: one account's share" and "Day 11: native-VOD runs by
size", "Review fixes").

1. ``transcode._share_victim`` offers a native VOD ``low`` only when the encode limit is what is short: a ``low`` holds
   no event-HLS place, so when the place count (``MAX_HLS_SESSIONS``) is hit, stopping it freed nothing there, and the
   dry run stopped every ``low`` of the over-share account before the event re-encode that frees the place (or 503).
2. ``vod._run_bytes`` counts what a run really keeps on /hls: the fragment asked for, RUN_AHEAD + 1 after it, the
   START_BACK ones a run started early keeps, and what the encoder writes before the pacer's next look (measured here
   with the real pacer and an encoder process it pauses).
3. Five screens starting together with production's RUN_KEEP_SECONDS (10 s; the runs fixture uses 0): every start
   finishes in bounded time, no run is taken before it delivered, and the budget holds throughout.
4. A session ended while ``_start_run`` waited leaves no run folder on the RAM disk.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from app import transcode, vod
from tests.test_d8_server import _held, nvenc  # noqa: F401 - shared fixtures
from tests.test_d11_share import _low
from tests.test_d11_vod_runs import COPY_4K, PRODUCTION_BUDGET, FakeConversion, FakeProc, _session, runs  # noqa: F401

pytestmark = pytest.mark.usefixtures("fresh_playback")


# ----- 1. a low frees an encode slot, not an event-HLS place


def _places_full(starting: str = "gran-desk") -> None:
    """Event HLS one place short of MAX_HLS_SESSIONS with copies being watched, and one start under way: the place
    count is hit (``live + starting``), while the room check's own ``full`` (live alone) is not."""
    for n in range(transcode.MAX_HLS_SESSIONS - 1 - len(transcode._hls)):
        _held("dad", f"copy{n}", encoding=False)
    transcode._starting[starting] = False  # a copy starting
    transcode._starting_by[starting] = ("gran", "desk")
    assert len(transcode._hls) + len(transcode._starting) == transcode.MAX_HLS_SESSIONS


def test_a_place_short_stops_an_event_re_encode_not_a_low(tmp_path: Path, nvenc) -> None:  # noqa: F811
    phone = _low(tmp_path, "mallory", "phone")
    _held("mallory", "tv"), _held("mallory", "laptop")  # mallory: 3 against a share of 2
    _places_full()
    assert transcode.encodes_in_use() == 3 < transcode.max_hls_encodes(), "the encode limit is not what is short"
    gone = transcode._room_check("ellis", "tv", encode=True)  # 186e090: TranscodeBusy (her low taken, then within share)
    assert gone in ({"mallory-tv"}, {"mallory-laptop"}), gone
    assert phone.id not in gone, "its film plays on: stopping it frees no place"


def test_both_limits_short_one_event_re_encode_frees_both(tmp_path: Path, nvenc) -> None:  # noqa: F811
    lows = {_low(tmp_path, "mallory", o).id for o in ("phone", "tablet")}
    _held("mallory", "tv"), _held("mallory", "laptop")  # 4 of 4 encode slots, mallory's
    _places_full()
    assert transcode.encodes_in_use() == transcode.max_hls_encodes()
    gone = transcode._room_check("ellis", "tv", encode=True)  # 186e090: both lows taken, then TranscodeBusy
    assert gone in ({"mallory-tv"}, {"mallory-laptop"}) and not gone & lows, gone


@pytest.mark.anyio
async def test_make_room_on_a_place_short_keeps_the_watched_lows(anyio_backend, tmp_path: Path,
                                                                 nvenc) -> None:  # noqa: F811
    phone, tablet = _low(tmp_path, "mallory", "phone"), _low(tmp_path, "mallory", "tablet")
    _held("mallory", "tv")  # 3 encodes: under the limit
    _places_full()
    await transcode._make_room(encode=True, account="ellis", signin="tv")
    assert {phone.id, tablet.id} <= set(vod._sessions), "186e090: both stopped for nothing, then 503"
    assert "mallory-tv" not in transcode._hls and transcode.stopped_headers("mallory-tv") == {
        "X-Clearstream-Stopped": "share"}


def test_only_the_encode_limit_short_still_takes_the_low_first(tmp_path: Path, nvenc) -> None:  # noqa: F811
    phone = _low(tmp_path, "mallory", "phone")  # PT-37 as before: a place is free, the encode slots are not
    _held("mallory", "tv"), _held("mallory", "laptop"), _held("dad", "tv")
    assert transcode._room_check("ellis", "tv", encode=True) == {phone.id}


# ----- 2. a run's estimate against what the pacer lets it keep

ENC = """
import pathlib, sys, time
a = sys.argv
d = pathlib.Path(a[-1]).parent
n = int(a[a.index("-start_number") + 1]) if "-start_number" in a else 0
(d / "init.mp4").write_bytes(b"init")
every = float(a[a.index("-every") + 1])
for i in range(n, n + 60):
    (d / f"seg{i:05d}.m4s").write_bytes(b"media")
    time.sleep(every)
time.sleep(60)
"""


def test_the_estimate_counts_what_a_run_keeps(tmp_path: Path) -> None:
    assert vod.RUN_FRAGMENTS == 1 + vod.RUN_AHEAD + 1 + vod.RUN_KEPT == 12, "186e090: RUN_AHEAD + 1 = 9"
    s = _session(tmp_path, "ellis", "tv")  # 12-28: every run counts RUN_KEPT; one that keeps three (START_BACK) its third
    assert vod._run_bytes(s) == vod._run_bytes(s, vod.RUN_KEPT) < vod._run_bytes(s, vod.START_BACK)
    copy = _session(tmp_path, "dad", "tv", copy=True)
    assert vod._run_bytes(copy) == COPY_4K == 590_000_000, "186e090: 405 MB"
    assert 3 * vod._run_bytes(copy) > PRODUCTION_BUDGET, "three 60 Mbit/s copies keep ~1.75 GB: they don't fit"


@pytest.mark.anyio
@pytest.mark.parametrize("every", [0.25, 0.6])  # a 4K copy from the HDD (~180 MB/s of 45 MB pieces); NVENC converting
async def test_measured_a_paused_run_keeps_at_most_its_estimate(anyio_backend, tmp_path: Path, monkeypatch,
                                                                every: float) -> None:
    """The real pacer and an encoder process it pauses (SIGSTOP), started START_BACK early with its player waiting for
    the asked fragment: the fragments on disk at most, against RUN_FRAGMENTS and the overshoot allowance."""
    def fake_args(path, info, start, audio, directory, **_k):
        return [sys.executable, "-c", ENC, "-every", str(every), "-f", "hls", "-hls_time", "6",
                "-hls_segment_filename", "x", str(directory / "index.m3u8")]
    monkeypatch.setattr(transcode, "hls_args", fake_args)
    monkeypatch.setattr(vod, "RUN_BUDGET_BYTES", PRODUCTION_BUDGET, raising=False)
    s = _session(tmp_path, "ellis", "tv")
    s.wanted = vod.START_BACK  # Apple's player asked for the resume fragment first; the START_BACK before it are kept
    peak, began = 0, time.monotonic()
    run = await vod._start_run(s, 0, vod.START_BACK)
    try:
        while time.monotonic() - began < every * (vod.RUN_FRAGMENTS + 2) + 1.0:
            peak = max(peak, len(list(run.directory.glob("seg*.m4s"))))
            await asyncio.sleep(0.02)
        assert run.paused, "the pacer paused it"
        overshoot = 1  # what an encoder writes in one 0.25 s look at these speeds (``_run_bytes``' allowance)
        own = vod.RUN_FRAGMENTS + vod.START_BACK - vod.RUN_KEPT  # 12-28: this run keeps START_BACK; its estimate too
        assert vod._run_bytes(s, vod.START_BACK) > vod._run_bytes(s)
        assert own <= peak <= own + overshoot, \
            f"peak {peak} fragments on disk (186e090 counted {vod.RUN_AHEAD + 1})"
    finally:
        await vod.stop(s.id)


# ----- 3. five screens at once with production's keep


@pytest.mark.anyio
@pytest.mark.parametrize("deliver", [True, False])
async def test_five_screens_start_together_with_the_production_keep(anyio_backend, tmp_path: Path,
                                                                    runs, monkeypatch,  # noqa: F811
                                                                    deliver: bool) -> None:
    """``deliver``: each run's first fragment is made 0.3 s after it starts; else never, and each run is aged past
    RUN_KEEP_SECONDS instead (the bound itself, without a 10 s wait per round)."""
    monkeypatch.setattr(vod, "RUN_KEEP_SECONDS", 10.0)  # production's
    FakeConversion.delay = 0.2
    screens = [_session(tmp_path, a, "tv", copy=True) for a in ("mallory", "ellis", "dad", "gran", "aunt")]
    taken_early: list[str] = []
    real_stop = vod._stop_run

    async def stop_run(session: vod.VodSession) -> None:
        run = session.run
        if (run is not None and not session.closed and run.high < session.wanted
                and time.monotonic() - run.began < vod.RUN_KEEP_SECONDS):
            taken_early.append(session.id)
        await real_stop(session)
    monkeypatch.setattr(vod, "_stop_run", stop_run)
    peak = 0

    async def players() -> None:
        nonlocal peak
        while True:
            peak = max(peak, sum(vod._runs.values()))
            for s in screens:
                run = s.run
                if run is not None and run.high < s.wanted and time.monotonic() - run.began > 0.3:
                    if deliver:
                        run.high = s.wanted  # its fragment is made: it may be taken now
                    else:
                        run.began -= vod.RUN_KEEP_SECONDS
            await asyncio.sleep(0.01)
    watcher = asyncio.create_task(players())
    waits: list[float] = []

    async def start(s: vod.VodSession) -> None:
        began = time.monotonic()
        await vod._start_run(s, 0)
        waits.append(time.monotonic() - began)
    try:
        await asyncio.wait_for(asyncio.gather(*(start(s) for s in screens)), 8)
        # Bounded well under RUN_KEEP_SECONDS (10 s); 4 s was too tight under full-suite load (4.25 s on day 14).
        assert len(waits) == 5 and max(waits) < 6, f"waits {[round(w, 2) for w in waits]}"
        assert taken_early == [], "no run taken while its player still waited for it"
        assert peak <= PRODUCTION_BUDGET and sum(vod._runs.values()) <= PRODUCTION_BUDGET
        assert len([s for s in screens if s.run is not None]) == 2, "two 60 Mbit/s copies fit"
    finally:
        watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watcher
        for s in screens:
            await vod.stop(s.id)


# ----- 4. no run folder left behind


class _SlowStop(FakeProc):
    """An encoder whose exit is awaited until ``exited`` is set (``_stop_run`` waits on it)."""

    def __init__(self) -> None:
        super().__init__()
        self.exited = asyncio.Event()

    async def wait(self) -> int | None:
        await self.exited.wait()
        return self.returncode


@pytest.mark.anyio
async def test_a_session_ended_while_its_run_waits_leaves_no_folder(anyio_backend, tmp_path: Path,
                                                                    runs) -> None:  # noqa: F811
    s = _session(tmp_path, "ellis", "tv")
    old = tmp_path / s.id / "run00000"
    old.mkdir(parents=True)
    proc = _SlowStop()
    s.run = vod._Run(0, old, proc)  # type: ignore[arg-type]
    start = asyncio.create_task(vod._start_run(s, 30))  # a seek: it stops the old run first and waits for it
    await asyncio.sleep(0.05)
    await vod.stop(s.id)  # her player left meanwhile: _end removes the session's folder
    assert not (tmp_path / s.id).exists()
    proc.exited.set()
    with pytest.raises(transcode.HlsSessionNotFound):
        await start
    assert not (tmp_path / s.id).exists(), "186e090: run00030 made again, empty, after _end's rmtree"
    assert s.id not in vod._runs and FakeConversion.procs == []


@pytest.mark.anyio
async def test_a_session_ended_during_the_mkdir_leaves_no_folder(anyio_backend, tmp_path: Path, runs,  # noqa: F811
                                                                 monkeypatch) -> None:
    s = _session(tmp_path, "ellis", "tv")
    real = Path.mkdir

    def mkdir(self: Path, *a: Any, **k: Any) -> None:
        if self.name == "run00030":  # _end (closed, its rmtree done) slipped in just before this mkdir
            s.closed = True
        real(self, *a, **k)
    monkeypatch.setattr(Path, "mkdir", mkdir)
    with pytest.raises(transcode.HlsSessionNotFound):
        await vod._start_run(s, 30)
    assert not (tmp_path / s.id).exists() and s.id not in vod._runs and FakeConversion.procs == []


@pytest.mark.anyio
async def test_a_revived_session_s_files_are_kept(anyio_backend, tmp_path: Path, runs,  # noqa: F811
                                                  monkeypatch) -> None:
    """That tidy removes empty folders only: a session revived meanwhile (``vod.revive``: same id, same folder) may be
    writing a run of its own there."""
    s = _session(tmp_path, "ellis", "tv")
    theirs = tmp_path / s.id / "run00040" / "seg00040.m4s"
    real = Path.mkdir

    def mkdir(self: Path, *a: Any, **k: Any) -> None:
        real(self, *a, **k)
        if self.name == "run00030":
            s.closed = True  # parked and revived while this mkdir ran: the revived one's run is writing
            real(theirs.parent, parents=True, exist_ok=True)
            theirs.write_bytes(b"media")
    monkeypatch.setattr(Path, "mkdir", mkdir)
    with pytest.raises(transcode.HlsSessionNotFound):
        await vod._start_run(s, 30)
    assert theirs.exists() and not (tmp_path / s.id / "run00030").exists()
