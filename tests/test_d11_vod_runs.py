"""Day 11, VOD runs team (docs/STREAMING.md "Day 11: native-VOD runs by size").

1. Native VOD's live encoders are bounded by their estimated bytes on /hls (``vod._run_bytes`` against
   ``vod._run_budget``: the 40 % of /hls event HLS leaves), not by a count (``MAX_RUNS = 3``): four converting screens
   keep their encoders, three 60 Mbit/s 4K copies don't fit (day 11 review: four before, on a short estimate).
2. A start takes its place (``vod._reserve_run``) before its encoder starts, so screens starting together can't pass the
   budget (five simultaneous starts kept five runs for three); a failed start gives it back, and a session stopped while
   its run starts leaves no encoder behind.
3. A run to stop is taken from the account holding the most bytes of runs (the asking screen's new run counted for its
   own account), then the least recently used, not plainly the least recently used across accounts.
4. A progressive conversion on the GPU counts in its account's encode share (``StreamSeat.encoder``, read by
   ``transcode._encodes_by_account``).
Guards: three screens never lose an encoder (three 40 Mbit/s 4K copies fit production's budget); one account alone uses
the whole budget, and a run alone always starts.
"""

from __future__ import annotations

import asyncio
import shutil
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, ClassVar

import pytest

from app import gpu, transcode, vod
from tests.test_d8_server import _held, nvenc  # noqa: F401 - shared fixtures

pytestmark = pytest.mark.usefixtures("fresh_playback")

GB3 = 3 * 1024 ** 3  # production's /hls RAM disk
PRODUCTION_BUDGET = int(GB3 * (1 - transcode.HLS_BUDGET_SHARE))  # 1.29 GB: what event HLS leaves native VOD
UHD = 60_000_000  # bit/s, a 4K remux
WEB_4K = 40_000_000  # bit/s, a 4K film below a remux's rate: three such copies fit (day 11 review)
# Day 11 review (tests/test_d11_review_server.py): 12 fragments a run keeps (the asked one, RUN_AHEAD + 1 after it,
# START_BACK's) and the pacer's overshoot (a conversion: one fragment; a copy: 0.25 s at the film disk's 200 MB/s).
CONVERTED = int((8_000_000 + 192_000) / 8 * 6 * 13)  # a converted run's estimate: 6 s fragments at 8.19 Mbit/s
COPY_4K = int((UHD / 8) * 6 * 12 + 50_000_000)
COPY_WEB_4K = int((WEB_4K / 8) * 6 * 12 + 50_000_000)


class FakeProc:
    def __init__(self) -> None:
        self.encoder, self.returncode, self.stderr_tail, self.pid = gpu.CPU, None, "", 4242

    def send_signal(self, sig: int) -> None:
        pass

    def kill(self) -> None:
        if self.returncode is None:
            self.returncode = -9

    async def wait(self) -> int | None:
        return self.returncode


class FakeConversion:
    """``transcode.Conversion`` without ffmpeg: its start takes ``delay`` s and fails for a film in ``fail``."""
    delay = 0.0
    fail: ClassVar[set[str]] = set()
    procs: ClassVar[list[FakeProc]] = []

    def __init__(self, chain: list[str], build: Any, produced: Any, label: str = "", **_kw: Any) -> None:
        self.label = label

    async def start(self) -> FakeProc:
        await asyncio.sleep(FakeConversion.delay)
        if self.label in FakeConversion.fail:
            raise transcode.TranscodeUnavailable("the encoder didn't start")
        proc = FakeProc()
        FakeConversion.procs.append(proc)
        return proc


@pytest.fixture
def runs(monkeypatch) -> Counter:
    """Runs start through ``FakeConversion``, on production's /hls budget; returns encoder starts per session."""
    monkeypatch.setattr(transcode, "Conversion", FakeConversion)
    monkeypatch.setattr(FakeConversion, "delay", 0.0)
    monkeypatch.setattr(FakeConversion, "fail", set())
    monkeypatch.setattr(FakeConversion, "procs", [])
    monkeypatch.setattr(vod, "RUN_BUDGET_BYTES", PRODUCTION_BUDGET, raising=False)  # raising: 17f19d3 has none
    monkeypatch.setattr(vod, "RUN_KEEP_SECONDS", 0.0, raising=False)  # runs started here have no player waiting
    starts: Counter = Counter()
    real = vod._start_run

    async def counted(session: vod.VodSession, index: int, asked: int | None = None) -> Any:
        starts[session.id] += 1
        return await real(session, index, asked)
    monkeypatch.setattr(vod, "_start_run", counted)
    return starts


def _session(root: Path, account: str, owner: str, *, copy: bool = False, low: bool = False,
             rate: int = UHD) -> vod.VodSession:
    """A native VOD session of a 10-minute film: a 4K film copied at ``rate`` (a 60 Mbit/s remux), or converted
    (``low``: 480p)."""
    bounds = tuple(float(x) for x in range(0, 601, 6))
    info: dict[str, Any] = {"copy_video": copy, "duration": bounds[-1]} | (transcode.LOW if low else {})
    session = vod.VodSession(f"{account}-{owner}", root / f"{account}-{owner}.mkv", info, 0, root, bounds, 0.0,
                             bounds[:-1], owner=owner, account=account)
    session.size = int(rate / 8 * bounds[-1]) if copy else 0  # the film's indexed size (an attribute: 17f19d3 has none)
    vod._sessions[session.id] = session
    return session


def _live(*sessions: vod.VodSession) -> list[str]:
    return [s.id for s in sessions if s.run is not None]


def _used(*sessions: vod.VodSession) -> None:
    """These screens asked for a fragment, in this order (``_from_run`` marks its run most recently used)."""
    for s in sessions:
        if s.id in vod._runs:
            vod._runs.move_to_end(s.id)


async def _stop(*sessions: vod.VodSession) -> None:
    for s in sessions:
        await vod.stop(s.id)


# ----- 1. bytes, not a count


def test_estimates_fit_sixteen_conversions_and_two_4k_remux_copies(tmp_path: Path) -> None:
    converted, low = _session(tmp_path, "ellis", "tv"), _session(tmp_path, "ellis", "phone", low=True)
    copy = _session(tmp_path, "dad", "tv", copy=True)
    assert vod._run_bytes(converted) == CONVERTED and 75e6 < CONVERTED < 85e6, "about 80 MB (55 MB before review)"
    assert vod._run_bytes(low) < 12e6, "low: 1.13 Mbit/s"
    assert vod._run_bytes(copy) == COPY_4K and 585e6 < COPY_4K < 595e6, "about 590 MB (400 MB before review)"
    copy.size = 0  # size unknown: rated as a 4K remux
    assert vod._run_bytes(copy) == COPY_4K
    assert vod._run_bytes(_session(tmp_path, "dad", "laptop", copy=True, rate=WEB_4K)) == COPY_WEB_4K
    assert 16 * CONVERTED <= PRODUCTION_BUDGET and 2 * COPY_4K <= PRODUCTION_BUDGET < 3 * COPY_4K
    assert 3 * COPY_WEB_4K <= PRODUCTION_BUDGET, "three 4K copies fit up to about 42 Mbit/s"


def test_the_budget_is_what_event_hls_leaves_or_configured(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(vod, "RUN_BUDGET_BYTES", None)
    monkeypatch.delenv("CLEARSTREAM_VOD_RUN_BUDGET_MB", raising=False)
    total = shutil.disk_usage(tmp_path).total
    assert vod._run_budget(tmp_path) == int(total * (1 - transcode.HLS_BUDGET_SHARE))
    monkeypatch.setenv("CLEARSTREAM_VOD_RUN_BUDGET_MB", "2000")
    assert vod._run_budget(tmp_path) == 2_000_000_000
    assert vod._run_budget(tmp_path / "missing") == 2_000_000_000


@pytest.mark.anyio
async def test_four_converting_screens_keep_their_encoders(anyio_backend, tmp_path: Path, runs) -> None:
    screens = [_session(tmp_path, a, o) for a, o in (("mallory", "phone"), ("mallory", "tablet"), ("ellis", "tv"),
                                                     ("dad", "tv"), ("gran", "tv"))]
    try:
        for s in screens:
            await vod._start_run(s, 0)
            _used(*screens)  # every screen keeps asking
        assert _live(*screens) == [s.id for s in screens], "17f19d3: 3 of 5 (MAX_RUNS), the rest restarting"
        assert sum(vod._runs.values()) == 5 * CONVERTED <= PRODUCTION_BUDGET
        assert all(p.returncode is None for p in FakeConversion.procs)
    finally:
        await _stop(*screens)


@pytest.mark.anyio
async def test_three_4k_remux_copies_don_t_fit(anyio_backend, tmp_path: Path, runs) -> None:
    # Day 11 review: three 60 Mbit/s copies keep about 1.75 GB, over the 1.29 GB budget (four before).
    screens = [_session(tmp_path, a, "tv", copy=True) for a in ("mallory", "ellis", "dad")]
    try:
        for s in screens:
            await vod._start_run(s, 0)
        assert _live(*screens) == [s.id for s in screens[1:]], "the least recently used copy made room"
        assert sum(vod._runs.values()) == 2 * COPY_4K <= PRODUCTION_BUDGET
        assert FakeConversion.procs[0].returncode == -9, "its encoder was stopped"
    finally:
        await _stop(*screens)


# ----- 2. the place is taken before the encoder starts


@pytest.mark.anyio
async def test_simultaneous_starts_stay_within_the_budget(anyio_backend, tmp_path: Path, runs) -> None:
    FakeConversion.delay = 0.2  # an encoder start: every screen passes the check before the first one is running
    screens = [_session(tmp_path, a, "tv", copy=True) for a in ("mallory", "ellis", "dad", "gran", "aunt")]
    peak = 0

    async def watch() -> None:
        nonlocal peak
        while True:
            peak = max(peak, len(vod._runs))
            await asyncio.sleep(0.005)
    watcher = asyncio.create_task(watch())
    try:
        await asyncio.gather(*(vod._start_run(s, 0) for s in screens))
        live = _live(*screens)
        assert len(live) == 2 and peak == 2, f"17f19d3: {len(live)} live runs, {peak} at once (5 and 5)"
        assert sum(vod._runs.values()) == 2 * COPY_4K <= PRODUCTION_BUDGET
        assert sum(p.returncode is None for p in FakeConversion.procs) == 2, "the three over the budget were stopped"
    finally:
        watcher.cancel()
        await _stop(*screens)


@pytest.mark.anyio
async def test_a_failed_start_gives_its_place_back(anyio_backend, tmp_path: Path, runs) -> None:
    a, b, c, d = (_session(tmp_path, who, "tv", copy=True, rate=WEB_4K) for who in ("mallory", "ellis", "dad", "gran"))
    FakeConversion.fail = {c.path.name}
    try:
        await vod._start_run(a, 0)
        await vod._start_run(b, 0)
        with pytest.raises(transcode.TranscodeUnavailable):
            await vod._start_run(c, 0)
        assert list(vod._runs) == [a.id, b.id], "no place kept for the start that failed"
        await vod._start_run(d, 0)  # the third place is free: nobody is stopped for it
        assert _live(a, b, c, d) == [a.id, b.id, d.id]
    finally:
        await _stop(a, b, c, d)


@pytest.mark.anyio
async def test_a_session_stopped_while_its_run_starts_leaves_no_encoder(anyio_backend, tmp_path: Path, runs) -> None:
    FakeConversion.delay = 0.2
    s = _session(tmp_path, "ellis", "tv")
    start = asyncio.create_task(vod._start_run(s, 0))
    await asyncio.sleep(0.05)
    await vod.stop(s.id)  # her player said goodbye (DELETE) while the encoder started
    with pytest.raises(transcode.HlsSessionNotFound):
        await start  # 17f19d3: the run was filed after the stop, and its encoder ran on with nobody to stop it
    assert s.id not in vod._runs and s.run is None
    assert [p.returncode for p in FakeConversion.procs] == [-9]


# ----- 3. who gives up a run


@pytest.mark.anyio
async def test_the_account_holding_most_gives_up_a_run_first(anyio_backend, tmp_path: Path, runs, monkeypatch) -> None:
    monkeypatch.setattr(vod, "RUN_BUDGET_BYTES", 3 * CONVERTED + 1000, raising=False)  # room for three runs
    phone, tv, tablet = _session(tmp_path, "mallory", "phone"), _session(tmp_path, "ellis", "tv"), \
        _session(tmp_path, "mallory", "tablet")
    dad = _session(tmp_path, "dad", "tv")
    try:
        for s in (phone, tv, tablet):
            await vod._start_run(s, 0)
        _used(tv, phone, tablet)  # mallory's two screens ask more often: member M's run is the least recently used
        await vod._start_run(dad, 0)
        assert _live(phone, tv, tablet, dad) == [tv.id, tablet.id, dad.id], \
            "mallory holds two: her least recently used run goes (17f19d3: ellis's, the least recently used of all)"
    finally:
        await _stop(phone, tv, tablet, dad)


@pytest.mark.anyio
async def test_the_asking_screen_s_own_account_counts_its_new_run(anyio_backend, tmp_path: Path, runs,
                                                                  monkeypatch) -> None:
    monkeypatch.setattr(vod, "RUN_BUDGET_BYTES", 3 * CONVERTED + 1000, raising=False)
    tv, dad, phone = _session(tmp_path, "ellis", "tv"), _session(tmp_path, "dad", "tv"), \
        _session(tmp_path, "mallory", "phone")
    tablet = _session(tmp_path, "mallory", "tablet")
    try:
        for s in (tv, dad, phone):
            await vod._start_run(s, 0)
        _used(tv, dad, phone)
        await vod._start_run(tablet, 0)  # her second screen: she would hold two of the three
        assert _live(tv, dad, phone, tablet) == [tv.id, dad.id, tablet.id], \
            "her own phone gives way (17f19d3: ellis's TV, the least recently used)"
    finally:
        await _stop(tv, dad, phone, tablet)


@pytest.mark.anyio
async def test_a_run_its_player_waits_for_is_kept_until_it_delivers(anyio_backend, tmp_path: Path, runs,
                                                                    monkeypatch) -> None:
    """Two screens of one account over the budget take turns: each start waits for the other's fragment first. Before,
    each start stopped the other's run before its first fragment (the probe: 47-56 starts and ~45 retries each)."""
    monkeypatch.setattr(vod, "RUN_BUDGET_BYTES", CONVERTED + 1000, raising=False)  # room for one run
    monkeypatch.setattr(vod, "RUN_KEEP_SECONDS", 10.0, raising=False)
    phone, tablet = _session(tmp_path, "mallory", "phone"), _session(tmp_path, "mallory", "tablet")
    try:
        await vod._start_run(phone, 0)  # its player waits for fragment 0 (``wanted``), not made yet
        second = asyncio.create_task(vod._start_run(tablet, 0))
        await asyncio.sleep(0.3)
        assert not second.done() and _live(phone, tablet) == [phone.id], "the phone's run isn't taken mid-start"
        phone.run.high = 0  # type: ignore[union-attr]  # its fragment is made
        await asyncio.wait_for(second, 2)
        assert _live(phone, tablet) == [tablet.id]
        phone.run = None
        monkeypatch.setattr(vod, "RUN_KEEP_SECONDS", 0.0, raising=False)  # past it, a run is taken all the same
        await vod._start_run(phone, 0)
        assert _live(phone, tablet) == [phone.id]
    finally:
        await _stop(phone, tablet)


# ----- guards


@pytest.mark.anyio
async def test_three_screens_never_lose_an_encoder(anyio_backend, tmp_path: Path, runs) -> None:
    screens = [_session(tmp_path, a, o, copy=True, rate=WEB_4K) for a, o in (("mallory", "phone"),
                                                                             ("mallory", "tablet"), ("ellis", "tv"))]
    try:
        for s in screens:
            await vod._start_run(s, 0)
        for round_ in range(4):  # each seeks (a new run of its own) in turn, the others keep theirs
            for s in screens:
                others = {o.id: o.run for o in screens if o is not s}
                await vod._start_run(s, 10 * (round_ + 1))
                assert {o.id: o.run for o in screens if o is not s} == others
        assert runs == Counter({s.id: 5 for s in screens}) and len(_live(*screens)) == 3
    finally:
        await _stop(*screens)


@pytest.mark.anyio
async def test_one_account_alone_uses_the_whole_budget(anyio_backend, tmp_path: Path, runs, monkeypatch) -> None:
    screens = [_session(tmp_path, "mallory", o, copy=True, rate=WEB_4K) for o in ("phone", "tablet", "tv")]
    try:
        for s in screens:
            await vod._start_run(s, 0)
        assert len(_live(*screens)) == 3 and all(p.returncode is None for p in FakeConversion.procs)
        await _stop(*screens)
        monkeypatch.setattr(vod, "RUN_BUDGET_BYTES", COPY_4K // 4, raising=False)  # one run is larger than all of it
        alone = _session(tmp_path, "mallory", "desk", copy=True)
        await vod._start_run(alone, 0)
        assert _live(alone) == [alone.id], "a run alone always starts"
    finally:
        await _stop(*screens, *[s for s in list(vod._sessions.values()) if s.id == "mallory-desk"])


# ----- 1 again, end to end: the share team's probe shape (real vod.file, a fake encoder process)

ENC = """
import pathlib, sys, time
a = sys.argv
d = pathlib.Path(a[-1]).parent
n = int(a[a.index("-start_number") + 1]) if "-start_number" in a else 0
(d / "init.mp4").write_bytes(b"init")
time.sleep(0.05)
for i in range(n, n + 200):
    (d / f"seg{i:05d}.m4s").write_bytes(b"media")
    time.sleep(0.02)
time.sleep(60)
"""


@pytest.mark.anyio
async def test_four_converting_screens_play_on_one_encoder_each(anyio_backend, tmp_path: Path, monkeypatch) -> None:
    def fake_args(path, info, start, audio, directory, **_k):
        return [sys.executable, "-c", ENC, "-f", "hls", "-hls_time", "6", "-hls_segment_filename", "x",
                str(directory / "index.m3u8")]
    monkeypatch.setattr(transcode, "hls_args", fake_args)
    monkeypatch.setattr(vod, "_movie_timestamps", lambda init, media, offset: media)
    monkeypatch.setattr(vod, "RUN_BUDGET_BYTES", PRODUCTION_BUDGET, raising=False)
    starts: Counter = Counter()
    real = vod._start_run

    async def counted(session, index, asked=None):
        starts[session.id] += 1
        return await real(session, index, asked)
    monkeypatch.setattr(vod, "_start_run", counted)
    screens = [_session(tmp_path, a, o) for a, o in (("mallory", "phone"), ("mallory", "tablet"), ("ellis", "tv"),
                                                     ("dad", "tv"))]

    async def player(s: vod.VodSession, delay: float) -> None:
        await asyncio.sleep(delay)
        for i in range(8):
            began = time.monotonic()
            while True:
                try:
                    await vod.file(s, f"seg{i:05d}.m4s")
                    break
                except transcode.TranscodePending:
                    await asyncio.sleep(0.05)
            await asyncio.sleep(max(0.0, 0.15 - (time.monotonic() - began)))
    try:
        await asyncio.gather(*(player(s, 0.1 * n) for n, s in enumerate(screens)))
        assert starts == Counter({s.id: 1 for s in screens}), f"17f19d3: {dict(starts)} (runs evicting each other)"
    finally:
        await _stop(*screens)


# ----- 4. a progressive conversion on the GPU counts in its account's share


@pytest.mark.anyio
@pytest.mark.parametrize("encoder,counted", [(gpu.NVENC, 1), (gpu.CPU, 0)])
async def test_a_progressive_gpu_conversion_counts_in_its_account_s_share(anyio_backend, tmp_path: Path, monkeypatch,
                                                                         nvenc, encoder, counted) -> None:  # noqa: F811
    async def chain(info):
        return [encoder]
    monkeypatch.setattr(gpu, "chain", chain)
    monkeypatch.setattr(transcode, "ffmpeg_args", lambda *a, **k: [
        sys.executable, "-c", "import sys, time; sys.stdout.buffer.write(b'x' * 64); sys.stdout.flush(); "
                              "time.sleep(30)"])
    _held("mallory", "tv"), _held("mallory", "laptop"), _held("dad", "tv"), _held("dad", "laptop")
    seat = transcode.claim_stream("mallory", "phone")
    chunks = transcode.stream(tmp_path / "film.mkv", {"copy_video": False}, 0.0, 0, seat=seat)
    try:
        assert await chunks.__anext__() == b"x" * 64  # the conversion is running
        assert seat.encoder == encoder
        assert transcode._encodes_by_account() == {"mallory": 2 + counted, "dad": 2}, "17f19d3: 2 and 2"
        victim = transcode._room_victim(encode=True, account="ellis", signin="tv") if counted else None
        if counted:  # mallory is over her share: member M's TV takes one of her re-encodes (17f19d3: 503)
            assert victim is not None and victim[0].id in {"mallory-tv", "mallory-laptop"} and victim[1]
        else:
            with pytest.raises(transcode.TranscodeBusy):
                transcode._room_check("ellis", "tv", encode=True)
    finally:
        await chunks.aclose()
    assert transcode._encodes_by_account() == {"mallory": 2, "dad": 2}, "it ended: no longer counted"
