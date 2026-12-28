"""Day 19, server team (docs/STREAMING.md "Day 19: server").

1. The CPU lower quality (day 18) was offered while one core looked free by the host's 1-minute load average: blind to
   what the picture costs (decode threads included), to a processor slower than the day-18 one, to the CPU lows started
   in the last minute (the average lags), and to a container held to a cgroup quota. Now it needs the cores its picture
   costs here (``transcode.cpu_low_need``, learned from the runs' own CPU time) free by ``cpu_spare`` (the load
   average, the minute it lags, and the container's own use under a quota); and a running CPU low slower than real time
   steps down to the copy (``CpuPace``, ``cpu_step_down``: X-Clearstream-Quality: auto) and says ``cpu_busy`` a while.
2. Native VOD (Apple's own player) gets the CPU lower quality too (``transcode.CpuHold``), so an Apple client's /hls and
   playback-info agree on ``no_gpu``.
3. ``media._next_status`` and ``routers.health._unreachable`` use the qBittorrent list already fetched: a Continue
   watching read with a Next card, and a member's health page, ask qBittorrent once.
4. PT-60's metadata guard survives a restart (``torrents.GUARD_KEY`` rows, ``rewatch_metadata`` at startup).
"""

from __future__ import annotations

import asyncio
import inspect
import os
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any

import pytest

from app import gpu, main, transcode, vod
from app.routers import torrents
from tests.helpers import admin_search
from tests.test_d8_server import (  # noqa: F401 - shared fixtures
    COPY,
    _held,
    fake_hls,
)
from tests.test_d14_server import named_afresh  # noqa: F401 - fixture
from tests.test_d16b_server import ADMIN_PACK, MEMBER_PACK, _episode, _own, two_packs  # noqa: F401 - fixture
from tests.test_d17_pt57 import EPISODE, _member, _put
from tests.test_d17_review_server import _cards
from tests.test_d18_security import (  # noqa: F401 - fixture
    ADMINS,
    FILM,
    FILMS,
    MEMBERS,
    PACK,
    _asked,
    _catalog,
    _from_result,
    _magnet,
    _spy_deletes,
    _until,
    pack,
)
from tests.test_d18_security import _put as _put_torrent
from tests.test_d18_server import P720, P1080, P4320, _load, no_gpu  # noqa: F401 - fixture
from tests.test_episodes_library import net  # noqa: F401 - fixture
from tests.test_transcode import MKV, _probe, mkv_client  # noqa: F401 - fixture

CPU_CORES = transcode.cpu_cores  # the real one (``no_gpu`` says 8)
pytestmark = pytest.mark.usefixtures("fresh_playback")

IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"


@pytest.fixture(autouse=True)
def cpu_record(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Day 19's module records start empty (``reset_playback`` clears the dict, not these), and no cgroup quota
    unless a test writes one."""
    for name, value in {"_cpu_scale": 1.0, "_cpu_slow": None, "_cpu_usage": deque(maxlen=64), "_cpu_runs": {},
                        "CPU_MAX_FILE": tmp_path / "no-cpu.max", "CPU_STAT_FILE": tmp_path / "no-cpu.stat",
                        "PROC_STAT_FILE": tmp_path / "no-proc.stat"}.items():  # day-19 review: free cores unknown
        monkeypatch.setattr(transcode, name, value, raising=False)  # (not on HEAD: its tests fail, not error)


# ----- 1. the CPU lower quality judged by what it costs and how fast it really runs


def test_a_slower_processor_needs_more_than_one_free_core(no_gpu, monkeypatch) -> None:  # noqa: F811
    """Day 18 asked one free core whatever the picture and the processor. The cost (decode + libx264) is learned from
    the runs' own CPU time: on a processor three times slower a 1080p copy needs about 2.4 cores, not one."""
    assert transcode.cpu_low_need(P720) == transcode.cpu_low_need(P1080) == 1.0, "the i7's numbers: one core"
    _load(monkeypatch, 6.6)  # 1.4 of 8 cores free
    assert transcode.low_refused(P1080) is None
    cost = transcode.cpu_low_cost(P1080)
    assert 0.5 < cost < 0.6, "day 18: 1080p24 cost 0.39-0.54 core-seconds a film second"
    for _ in range(4):  # four judged windows of a run that cost three times that
        transcode.cpu_learned(P1080, 3 * cost)
    print(f"day 19: learned scale {transcode._cpu_scale:.2f}; 1080p needs {transcode.cpu_low_need(P1080):.2f} cores,"
          f" 720p {transcode.cpu_low_need(P720):.2f}")
    assert transcode.cpu_low_need(P1080) > 2.0
    assert transcode.low_refused(P1080) == transcode.LOW_CPU_BUSY, "before day 19: offered on 1.4 free cores"
    assert 1.0 < transcode.cpu_low_need(P720) < 1.4 and transcode.low_refused(P720) is None, "a 720p copy costs less"
    _load(monkeypatch, 4.0)
    assert transcode.low_refused(P1080) is None, "with the cores it needs free"


def test_a_cpu_low_just_started_counts_before_the_load_average_shows_it(no_gpu, monkeypatch) -> None:  # noqa: F811
    """The 1-minute load average rises to a new encode's load over a minute: two CPU lows started a second apart both
    found the same free cores. What the average doesn't count yet of each run is added (``_cpu_runs``)."""
    _load(monkeypatch, 6.2)  # 1.8 free by the average
    assert transcode.low_refused(P1080) is None
    first = transcode.CpuPace("a", P1080, None)
    assert transcode.low_refused(P1080) is None, "1.8 - 0.54 still leaves one core"
    second = transcode.CpuPace("b", P1080, None)
    spare = transcode.cpu_spare()
    print(f"day 19: 2 CPU lows just started, load average 6.2 of 8: {spare:.2f} cores spare")
    assert spare is not None and spare < 1.0
    assert transcode.low_refused(P1080) == transcode.LOW_CPU_BUSY, "before day 19: offered a third time"
    # A minute and more later the average counts them itself: nothing is added twice for long.
    began, cost = transcode._cpu_runs["a"]
    transcode._cpu_runs["a"] = transcode._cpu_runs["b"] = (began - 300, cost)
    assert abs(transcode.cpu_spare() - 1.8) < 0.02
    first.close(), second.close()
    assert not transcode._cpu_runs


def test_under_a_cgroup_quota_the_container_s_own_cpu_use_decides(no_gpu, monkeypatch, tmp_path: Path) -> None:  # noqa: F811
    """``docker --cpus 2`` on a quiet 8-core host: the host's load average says the cores are free while the container
    uses its own two. Its cgroup's CPU time (cpu.stat ``usage_usec``) over the last seconds decides there."""
    monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: set(range(8)))
    monkeypatch.setattr(transcode, "cpu_cores", CPU_CORES)
    quota, stat = tmp_path / "cpu.max", tmp_path / "cpu.stat"
    monkeypatch.setattr(transcode, "CPU_MAX_FILE", quota)
    monkeypatch.setattr(transcode, "CPU_STAT_FILE", stat)
    quota.write_text("200000 100000\n")
    _load(monkeypatch, 0.3)
    now = time.monotonic()
    transcode._cpu_usage.append((now - 5.0, 10_000_000))
    stat.write_text("usage_usec 18000000\nuser_usec 17000000\nsystem_usec 1000000\n")  # 8 s of CPU in 5 s: 1.6 cores
    busy = transcode.container_busy()
    assert busy is not None and 1.55 < busy < 1.65
    print(f"day 19: --cpus 2, host load 0.3, the container used {busy:.2f} cores: spare {transcode.cpu_spare():.2f}")
    assert transcode.low_refused(P720) == transcode.LOW_CPU_BUSY, "before day 19: 2 - 0.3 = 1.7 free"
    # The other way round: the host busy (load 3 of 8, other containers), this container's two cores idle. Day 18
    # set the host's load against the quota (2 - 3: "busy"); the measured run had -4.7 "spare" in a --cpus 1 container.
    _load(monkeypatch, 3.0)
    transcode._cpu_usage.clear()
    transcode._cpu_usage.append((time.monotonic() - 5.0, 17_000_000))  # 1 s of CPU in 5 s: 0.2 cores
    assert transcode.low_refused(P720) is None and 1.7 < transcode.cpu_spare() < 1.9
    quota.write_text("max 100000\n")  # no quota: the container's use is part of the host's load average
    _load(monkeypatch, 0.3)
    assert transcode.low_refused(P720) is None


def test_cpu_pace_judges_unpaused_windows_and_remembers_a_slow_picture(no_gpu, monkeypatch) -> None:  # noqa: F811
    pace = transcode.CpuPace("run", P1080, None)
    assert not pace.tick(0, False, now=100.0), "nothing written yet"
    assert not pace.tick(4, False, now=101.0)
    assert not pace.tick(60, False, now=125.0), "under CPU_LOW_JUDGE_SECONDS: not judged yet"
    assert not pace.tick(70, False, now=131.0) and pace.speed == pytest.approx(66 / 30), "2.2x: keeps real time"
    assert not pace.tick(80, True, now=140.0), "paused (far ahead of the player): the count starts again"
    assert not pace.tick(80, False, now=150.0)
    assert not pace.tick(100, False, now=170.0)
    assert pace.tick(104, False, now=180.0) and pace.speed == pytest.approx(24 / 30), "0.8x: it steps down"
    assert transcode.cpu_slow(P1080) and not transcode.cpu_slow(P720), "a smaller picture may still keep up"
    _load(monkeypatch, 0.5)
    assert transcode.low_refused(P1080) == transcode.LOW_CPU_BUSY and transcode.low_refused(P720) is None
    monkeypatch.setattr(transcode, "_cpu_slow", (transcode._cpu_slow[0], time.monotonic() - transcode.CPU_SLOW_SECONDS))
    assert transcode.low_refused(P1080) is None, "after CPU_SLOW_SECONDS"
    pace.close()


def test_a_run_s_own_cpu_time_is_read_from_proc() -> None:
    seconds = transcode._process_seconds(os.getpid())
    assert seconds is not None and seconds > 0
    assert transcode._process_seconds(None) is None and transcode._process_seconds(2**22 + 12345) is None


_STALLING_HLS = """
import pathlib, sys, time
d = pathlib.Path(sys.argv[1])
(d / "init.mp4").write_bytes(b"init")
(d / "seg00000.m4s").write_bytes(b"segment-0")
(d / "seg00001.m4s").write_bytes(b"segment-1")
(d / "index.m3u8").write_text("#EXTM3U\\n#EXT-X-MAP:URI=\\"init.mp4\\"\\n#EXTINF:2.0,\\nseg00000.m4s\\n")
time.sleep(30)
"""


def test_route_a_cpu_low_that_falls_behind_steps_down_to_the_copy(mkv_client, no_gpu, monkeypatch) -> None:  # noqa: F811
    """A CPU low that writes 4 s of film and then nothing (a processor that can't keep up) is ended: its /stats and
    its next segment answer 404 with X-Clearstream-Quality: auto (the web player goes on with the film's own quality
    at the same spot: "Your NAS stopped preparing the lower quality at …"), the next low ask says cpu_busy, and Auto
    still plays the copy."""
    client, mid = mkv_client
    seen: list[dict[str, Any]] = []

    def args(path: Path, info: dict[str, Any], start: float, audio: int, directory: Path, **_k: Any) -> list[str]:
        seen.append(info)
        return [sys.executable, "-c", _STALLING_HLS, str(directory)]

    monkeypatch.setattr(transcode, "hls_args", args)
    monkeypatch.setattr(transcode, "CPU_LOW_JUDGE_SECONDS", 1.0)
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    sid = body["session"]
    assert body["quality"] == "low" and seen[-1].get(transcode.CPU_LOW)
    assert transcode._hls[sid].pace is not None and sid in transcode._cpu_runs
    assert _until(lambda: transcode.low_ended(sid), 10), "before day 19: it ran on, the player stalled"
    assert _until(lambda: transcode._hls[sid].process.returncode is not None, 5), "its encoder stopped"
    stats = client.get(f"/api/media/hls/{sid}/stats")
    assert (stats.status_code, stats.headers.get(transcode.QUALITY_HEADER)) == (404, "auto")
    seg = client.get(f"/api/media/hls/{sid}/seg00002.m4s")
    print("day 19: a CPU low that fell behind:", seg.status_code, dict(seg.headers))
    assert seg.status_code == 404 and seg.headers.get(transcode.QUALITY_HEADER) == "auto"
    assert _until(lambda: sid not in transcode._cpu_runs), "its pace is closed"
    again = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "only_low": "true"}).json()
    assert again == {"quality": "auto", "quality_reason": transcode.LOW_CPU_BUSY, "quality_code": "cpu_busy"}
    plain = client.get(f"/api/media/{mid}/hls").json()
    assert plain["quality"] == "auto" and seen[-1]["copy_video"] is True, "the copy plays on"


# ----- 2. native VOD gets the CPU lower quality; /hls and playback-info agree for Apple clients


def test_native_vod_gets_the_cpu_low_with_a_slot_of_its_own(no_gpu) -> None:  # noqa: F811
    assert transcode.low_refused(P720, event=False) is None, "before day 19: no_gpu"
    assert transcode.low_refused(P4320, event=False) == transcode.LOW_NO_GPU, "8K still needs a graphics card"
    assert transcode.low_plan(P720).get(transcode.CPU_LOW)
    held = transcode.hold_cpu("movie")
    assert isinstance(held, transcode.CpuHold) and transcode.encodes_in_use() == 1 and gpu._active == 0
    assert not transcode.leaves_encode_slot(), "two CPU slots: the other is the required re-encode's"
    assert transcode.hold_cpu("another") is None
    assert transcode.cpu_hold_refusal() == transcode.LOW_KEPT, "a slot free, but the last one"
    transcode.drop_hold("movie")
    assert gpu._active == 0 and transcode.encodes_in_use() == 0, "a CPU hold never touches the GPU's count"


def test_route_an_apple_client_s_hls_and_playback_info_agree(mkv_client, no_gpu, monkeypatch) -> None:  # noqa: F811
    """Day 18's review note: playback-info offered an iPhone the lower quality of a 1080p copy, and its own player's
    /hls (native VOD) then said no_gpu, a code players hold for the viewing."""
    client, mid = mkv_client
    apple = {"User-Agent": IPHONE}
    info = client.get(f"/api/media/{mid}/playback-info", headers=apple).json()
    assert "low_code" not in info
    native = client.get(f"/api/media/{mid}/hls", headers=apple,
                        params={"quality": "low", "native_vod": "true"}).json()
    print("day 19: an iPhone's native VOD low of a 1080p copy on a NAS without a GPU:", native)
    assert native["quality"] == "low" and native["timeline"] == "vod", "before day 19: auto with no_gpu"
    movie = vod.get(native["session"])
    assert movie is not None and movie.info.get(transcode.CPU_LOW) and movie.info["copy_video"] is False
    assert isinstance(transcode._gpu_holds.get(movie.id), transcode.CpuHold)
    # A busy processor: playback-info still says nothing (it may change), /hls says cpu_busy, as on event HLS.
    _load(monkeypatch, 7.8)
    busy = client.get(f"/api/media/{mid}/hls", headers=apple,
                      params={"quality": "low", "native_vod": "true", "only_low": "true"}).json()
    assert busy == {"quality": "auto", "quality_reason": transcode.LOW_CPU_BUSY, "quality_code": "cpu_busy"}
    assert "low_code" not in client.get(f"/api/media/{mid}/playback-info", headers=apple).json()
    assert client.delete(f"/api/media/hls/{movie.id}").status_code in (200, 204)
    assert movie.id not in transcode._gpu_holds, "its slot goes back with it"


def test_route_an_apple_client_hears_no_gpu_for_an_8k_copy_from_both(mkv_client, no_gpu, monkeypatch) -> None:  # noqa: F811
    client, mid = mkv_client  # #229: 4K at 30 frames/s fits the CPU now
    apple = {"User-Agent": IPHONE}
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _probe(MKV, height=4320) | {"streams": [
        {"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p", "width": 7680, "height": 4320}]})
    transcode._probe_cache.clear()
    up_front = client.get(f"/api/media/{mid}/playback-info", headers=apple).json()
    asked = client.get(f"/api/media/{mid}/hls", headers=apple,
                       params={"quality": "low", "native_vod": "true", "only_low": "true"}).json()
    assert up_front.get("low_code") == asked.get("quality_code") == "no_gpu"


def test_a_native_cpu_low_run_that_falls_behind_ends_the_session_s_low(no_gpu, monkeypatch) -> None:  # noqa: F811
    """``vod._pace`` times a CPU low run as ``_monitor_hls`` does: slower than real time, its low is over (the player's
    next fragment says X-Clearstream-Quality: auto) and its slot goes back."""
    monkeypatch.setattr(transcode, "CPU_LOW_JUDGE_SECONDS", 0.6)

    class Proc:
        returncode: int | None = None

        def send_signal(self, _sig: int) -> None:
            pass

        def kill(self) -> None:
            self.returncode = -9

    async def scenario() -> None:
        info = transcode.low_plan(P720)
        session = vod.VodSession("cpu-movie", Path("/nonexistent.mkv"), info, 0, Path("/nonexistent"),
                                 (0.0, 6.0, 12.0, 18.0), 0.0, (0.0, 6.0, 12.0))
        assert transcode.hold_cpu(session.id) is not None
        run = vod._Run(0, Path("/nonexistent"), Proc(), high=1)  # type: ignore[arg-type]  # two fragments, then none
        run.pace = transcode.CpuPace(f"vod:{session.id}", info, run.proc)
        session.run = run
        monkeypatch.setattr(vod, "_scan", lambda _s, _r: None)
        await asyncio.wait_for(vod._pace(session, run), 5)
        assert run.proc.returncode == -9 and transcode.low_ended(session.id)
        assert session.id not in transcode._gpu_holds and transcode.encodes_in_use() == 0, "its slot is free"
        assert f"vod:{session.id}" not in transcode._cpu_runs

    asyncio.run(scenario())


# ----- 3. one qBittorrent ask for a Continue watching read with a Next card, and for a member's health page


def _counting(state: Any) -> list[str | None]:
    calls: list[str | None] = []
    real = state.qbit.torrents

    async def torrents(category: str | None = None) -> list[dict[str, Any]]:  # QbitClient.torrents's signature
        calls.append(category)
        return await real(category)

    state.qbit.torrents = torrents
    return calls


def test_continue_watching_with_a_next_card_asks_qbittorrent_once(two_packs) -> None:  # noqa: F811
    """S1 E3 watched to the end; S1 E4 downloading in two packs (the administrator's, the member's own). The Next
    card's ``_next_status`` checked each copy with an ask of its own (PT-13's rule): three asks per read."""
    client, state, ids, third, member_hash = two_packs
    _own(state, member_hash, MEMBER_PACK)
    mine = ids[_episode(MEMBER_PACK, 4)]
    assert client.get("/api/library").status_code == 200  # records where the member's download landed
    with _member(client) as phone, _member(client) as laptop:
        assert _put(phone, third["loose"], EPISODE, minutes_ago=5) == 204  # S1 E3 to the end
        calls = _counting(state)
        try:
            state.qbit._read_cache.clear()
            cards = _cards(laptop)
            read = len(calls)
            state.qbit._read_cache.clear()
            shown = laptop.get(f"/api/media/{third['loose']}/display").json()
        finally:
            del state.qbit.torrents
        print(f"day 19: Continue watching with a Next card asked qBittorrent's list {read} time(s);"
              f" /display {len(calls) - read}:", cards)
        assert [(i, at, words.split(" · ")[0]) for i, at, words in cards] == [(mine, 0, "Next: S1 E4")]
        assert (shown.get("next_status") or {}).get("media_id") == mine, "their own copy, as before"
        assert read == 1, "before day 19: 1 + one per copy checked"
        assert len(calls) - read == 1
        # the hand-off from it: the phone plays E4 to 5:00, the laptop resumes there
        assert _put(phone, mine, 300, minutes_ago=1) == 204
        assert _cards(laptop)[0][:2] == (mine, 300)


def test_a_member_s_health_page_asks_qbittorrent_once(two_packs) -> None:  # noqa: F811
    client, state, ids, _third, member_hash = two_packs
    _own(state, member_hash, MEMBER_PACK)
    assert client.get("/api/library").status_code == 200
    with _member(client) as laptop:
        calls = _counting(state)
        try:
            state.qbit._read_cache.clear()
            r = laptop.get("/api/health")
        finally:
            del state.qbit.torrents
        assert r.status_code == 200, r.text
        print(f"day 19: a member's /api/health asked qBittorrent's list {len(calls)} time(s)")
        assert len(calls) == 1, "before day 19: 1 + one per file still downloading"
        listed = {i["id"] for i in r.json()["items"]}
        assert ids[_episode(ADMIN_PACK, 4)] not in listed, "the administrator's download stays out (PT-16)"


# ----- 4. PT-60's metadata guard survives a restart


def _guard_rows(state: Any) -> dict[str, str]:
    return torrents._guard_rows(state)


def test_a_restart_doesn_t_skip_the_metadata_check(pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """A member's magnet waits for its metadata; the app restarts (its guard task is gone); the metadata then names
    the administrator's pack folder. At startup the guard runs again and removes it, files kept."""
    rowan, admin, state = pack["member"], pack["admin"], pack["state"]
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.02)
    deleted = _spy_deletes(state, monkeypatch)
    before = set(torrents._guarding)
    assert _magnet(rowan, MEMBERS, "Innocent.Name").status_code == 201
    guard = torrents._guarding - before
    _put_torrent(fake_qbit, MEMBERS, "Innocent.Name", state="metaDL")
    pack["listing"][MEMBERS] = []
    assert _until(lambda: _guard_rows(state) == {MEMBERS: "rowan"}), "the guard is on record while it waits"
    admin.portal.call(lambda: [t.cancel() for t in guard])  # the restart: the app stops, its tasks are cancelled
    assert _until(lambda: all(t.done() for t in guard))
    assert _guard_rows(state) == {MEMBERS: "rowan"}, "a stop leaves the record"
    fake_qbit.torrents[MEMBERS].update(name=PACK, content_path=f"/downloads/{PACK}", state="downloading")
    pack["listing"][MEMBERS] = [{"name": f"{PACK}/zz-pad.nfo", "progress": 0.0}]
    time.sleep(0.2)
    assert MEMBERS in fake_qbit.torrents, "nothing checks it now"
    admin.portal.call(torrents.rewatch_metadata, state)  # the next start (main.py's lifespan)
    assert _until(lambda: MEMBERS not in fake_qbit.torrents), "before day 19: kept for good"
    assert deleted == [([MEMBERS], False)] and ADMINS in fake_qbit.torrents
    assert _until(lambda: _guard_rows(state) == {}), "checked: the record goes"
    with state.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM audit WHERE action = 'refuse-magnet'").fetchone()[0] == 1


def test_the_app_starts_the_guards_again_at_startup() -> None:
    lifespan = inspect.getsource(main.create_app)
    assert "torrents.rewatch_metadata(app_state)" in lifespan


def test_get_and_play_from_a_search_result_leaves_no_guard_behind(pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """The family's path: a member's Get & play of a search result's magnet starts (201), is checked once its metadata
    names a folder of its own, and is kept; its guard's record goes, so a restart checks nothing again."""
    rowan, admin, state = pack["member"], pack["admin"], pack["state"]
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.02)
    asked = _asked(state, monkeypatch)
    _catalog(admin)
    magnet = admin_search(rowan, {"provider": "catalog_fam", "q": "Family"})[0][
        "magnet_url"]
    before = set(torrents._guarding)
    r = _from_result(rowan, magnet)
    assert (r.status_code, r.json()["joined"], r.json()["info_hash"]) == (201, False, FILMS)
    guard = torrents._guarding - before
    _put_torrent(fake_qbit, FILMS, FILM)
    pack["listing"][FILMS] = [{"name": f"{FILM}/{FILM}.mkv", "progress": 0.1}]
    assert _until(lambda: all(t.done() for t in guard), 30)
    assert FILMS in asked and FILMS in fake_qbit.torrents, "kept: a folder of its own"
    assert _guard_rows(state) == {}, "no record left for a restart to check again"
    # the administrator's magnets were never guarded, and still aren't
    assert _magnet(admin, "9" * 40, "Admin.Thing").status_code == 201
    assert _guard_rows(state) == {}
