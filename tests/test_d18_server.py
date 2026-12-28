"""Day 18, server team (docs/STREAMING.md "Day 18: server"; docs/EPISODES.md "Day 18: the Next card during a stall").

1. U17-4: a NAS without a GPU refused every lower quality of a copied film (``no_gpu``), so on a slow link a copy had no
   step down at all. Event /hls's ``low`` of a copy whose picture is up to 1080p at 30 frames/s now runs on the CPU
   (``transcode.CPU_LOW``) while the processor has a core free; a busy one says ``cpu_busy`` (temporary), a bigger
   picture and native VOD keep ``no_gpu``. The day-10 slot rule (never the last encode slot) and the day-16/17 caps and
   ``not_lower`` hold.
2. ``media._hidden_from`` takes qBittorrent's list a caller already has (``torrents``): Continue watching's
   ``unreachable()`` asks once per read, not once per provisional point.
3. During a qBittorrent stall ``media._next_episode`` took the first copy of the next episode by path; a member's Next
   card was then left out when that copy was another account's, though their own copy was fine.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any

import pytest

from app import gpu, transcode
from app.routers import media
from tests.test_d8_server import COPY, _held, _value, fake_hls, nvenc  # noqa: F401 - shared fixtures
from tests.test_d14_server import named_afresh  # noqa: F401 - shared fixture
from tests.test_d16b_server import ADMIN_PACK, MEMBER_PACK, _episode, _own, two_packs  # noqa: F401 - fixture
from tests.test_d17_pt57 import EPISODE, _member, _point, _put, _stalled
from tests.test_d17_review_server import _cards, _kept, _lapse
from tests.test_episodes_library import net  # noqa: F401 - fixture
from tests.test_transcode import MKV, _probe, mkv_client  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

NO_GPU = gpu.Status(reason="no NVIDIA device (/dev/nvidia0 is missing)")


def _copy(width: int, height: int, fps: str | None = "24000/1001") -> dict[str, Any]:
    raw = _probe(MKV, height=height)
    raw["streams"][0] |= {"width": width} | ({"avg_frame_rate": fps} if fps else {})
    return transcode.plan(raw, "video/x-matroska")


P720, P1080, P1080_60, P2160 = _copy(1280, 720), _copy(1920, 1080), _copy(1920, 1080, "60/1"), _copy(3840, 2160)
P2160_60, P4320 = _copy(3840, 2160, "60/1"), _copy(7680, 4320)  # #229: 4K at 30 fits the CPU now; these still don't


@pytest.fixture
def no_gpu(monkeypatch: pytest.MonkeyPatch) -> None:
    """A NAS without a GPU (detection answered: none), its 8 cores quiet."""
    monkeypatch.setattr(gpu, "_status", NO_GPU)
    monkeypatch.setattr(gpu, "_active", 0)
    monkeypatch.setattr(transcode, "cpu_cores", lambda: 8.0)
    monkeypatch.setattr(os, "getloadavg", lambda: (0.5, 0.5, 0.5))


def _load(monkeypatch: pytest.MonkeyPatch, load: float) -> None:
    # The loads below are for 8 cores; pin them so a 6-core CI runner (the Jetson) reads the same host.
    monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: set(range(8)), raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    monkeypatch.setattr(os, "getloadavg", lambda: (load, load, load))


# ----- 1. a CPU lower quality for a small copy on a NAS without a GPU


@pytest.mark.parametrize("info", [P720, P1080, COPY], ids=["720p", "1080p24", "1080p-no-rate"])
def test_a_nas_without_a_gpu_gives_a_small_copy_low_on_the_cpu(no_gpu, info: dict[str, Any]) -> None:
    assert info["copy_video"] and transcode.gpu_absent()
    assert transcode.low_refused(info, account="rowan", signin="phone") is None, "before day 18: LOW_NO_GPU"
    low = transcode.low_plan(info)
    assert low.get(transcode.CPU_LOW) and not low.get(transcode.GPU_ONLY), "the CPU is in its chain"
    assert transcode.optional_low(low) and transcode.quality(low) == "low" and low["copy_video"] is False
    assert asyncio.run(transcode.encoders(low)) == [gpu.CPU]


@pytest.mark.parametrize(("info", "why"), [(P4320, "4320p"), (P2160_60, "2160p at 60 frames/s")])
def test_a_picture_the_cpu_cannot_take_keeps_no_gpu(no_gpu, info: dict[str, Any], why: str) -> None:
    assert not transcode.cpu_low_fits(info), why
    assert transcode.low_refused(info) == transcode.LOW_NO_GPU
    assert transcode.low_plan(info).get(transcode.GPU_ONLY), "never the CPU for it"


def test_native_vod_keeps_no_gpu(no_gpu) -> None:
    """Its runs restart on every seek, outside the encode slots ``low_refused`` counts (vod.py's GPU hold). Day 19
    (tests/test_d19_server.py): native VOD gets the CPU low too (a ``CpuHold``); an 8K copy still hears no_gpu (#229:
    4K at 30 frames/s fits now)."""
    assert transcode.low_refused(P720, event=False) is None
    assert transcode.low_refused(P4320, event=False) == transcode.LOW_NO_GPU


def test_a_busy_processor_says_cpu_busy_which_players_hold_only_briefly(no_gpu, monkeypatch) -> None:
    _load(monkeypatch, 7.5)  # 8 cores, half a core free
    assert not transcode.cpu_free()
    assert transcode.low_refused(P720) == transcode.LOW_CPU_BUSY
    assert transcode.LOW_CODES[transcode.LOW_CPU_BUSY] == "cpu_busy"
    assert len(transcode.LOW_CPU_BUSY) <= transcode.TEXT_MAX and "busy" in transcode.LOW_CPU_BUSY
    # The web player and the TV app hold the codes that never change for the whole viewing; cpu_busy isn't one of
    # them (an unknown code is temporary there: LOW_REFUSED_MS / the TV's own 2 minutes).
    app_js = (Path(__file__).resolve().parent.parent / "app" / "static" / "app.js").read_text()
    table = app_js[app_js.index("const LOW_REFUSED_FOR = {"):][:200].split("}")[0]
    assert "cpu_busy" not in table and "no_gpu: Infinity" in table
    _load(monkeypatch, 6.9)  # one core and a little free
    assert transcode.low_refused(P720) is None


def test_the_cores_follow_a_cgroup_quota(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: set(range(8)))
    quota = tmp_path / "cpu.max"
    monkeypatch.setattr(transcode, "CPU_MAX_FILE", quota)
    assert transcode.cpu_cores() == 8.0, "no cgroup file: the affinity"
    quota.write_text("max 100000\n")
    assert transcode.cpu_cores() == 8.0
    quota.write_text("200000 100000\n")  # docker --cpus 2
    assert transcode.cpu_cores() == 2.0
    monkeypatch.setattr(os, "getloadavg", lambda: (1.2, 1.0, 1.0))
    # Day 19 (tests/test_d19_server.py): under a quota the container's own use (its cgroup's cpu.stat) is what's busy
    stat = tmp_path / "cpu.stat"
    monkeypatch.setattr(transcode, "CPU_STAT_FILE", stat)
    monkeypatch.setattr(transcode, "_cpu_usage", type(transcode._cpu_usage)([(time.monotonic() - 5, 0)], maxlen=64))
    stat.write_text("usage_usec 6000000\n")  # 6 s of CPU in 5 s
    assert not transcode.cpu_free(), "two cores, 1.2 busy: under one free"


def test_the_cpu_low_never_takes_the_last_encode_slot(no_gpu) -> None:
    """Day 10's rule: an optional low (the copy would play) leaves a slot for a required re-encode. On the CPU the
    server has two (``max_hls_encodes``)."""
    assert transcode.max_hls_encodes() == 2
    _held("marlo", "tv")  # another account's re-encode, watched
    assert transcode.low_refused(P720, account="rowan", signin="phone") == transcode.LOW_KEPT
    transcode._hls.clear()
    _held("marlo", "tv", playing=False)  # idle: a required start takes it back
    assert transcode.low_refused(P720, account="rowan", signin="phone") is None


def test_the_cpu_low_keeps_the_day_16_and_17_rules(no_gpu, tmp_path: Path) -> None:
    # not_lower decides first, as for every copy: a 1.2 Mbit/s file's low wouldn't be smaller
    small = int(1_200_000 / 8 * float(P720["duration"]))
    assert transcode.low_refused(P720, size=small) == transcode.LOW_NOT_LOWER
    # libx264 into 854x480 at the 1 Mbit/s ceiling (or the source's cap), 2 s VBV
    args = transcode.hls_args(tmp_path / "a.mkv", transcode.low_plan(P720), 0, 0, tmp_path, encoder=gpu.CPU)
    assert _value(args, "-c:v") == "libx264" and "w=854:h=480" in _value(args, "-vf")
    assert (_value(args, "-maxrate"), _value(args, "-bufsize")) == ("1M", "2M")
    # a 640x360 copy at 300 kbit/s: the source's cap (420k) under the day-16 floor for its size (618k), as on the GPU
    rated = _copy(640, 360)
    rated = rated | {"video": rated["video"] | {"bit_rate": 300_000}}
    args = transcode.hls_args(tmp_path / "a.mkv", transcode.low_plan(rated), 0, 0, tmp_path, encoder=gpu.CPU)
    floor = transcode.cap_floor(rated | transcode.LOW)
    assert 600_000 < floor < 640_000 and _value(args, "-maxrate") == transcode._bps_arg(floor)


def test_a_nas_with_a_gpu_is_unchanged(nvenc, monkeypatch) -> None:  # noqa: F811
    low = transcode.low_plan(P720)
    assert low.get(transcode.GPU_ONLY) and not low.get(transcode.CPU_LOW)
    monkeypatch.setattr(gpu, "_active", gpu.max_sessions())
    assert transcode.low_refused(P720) == transcode.LOW_GPU_BUSY, "a busy GPU never falls to the CPU"


def test_route_a_1080p_copy_steps_down_on_the_cpu(mkv_client, fake_hls, no_gpu) -> None:  # noqa: F811
    client, mid = mkv_client
    info = client.get(f"/api/media/{mid}/playback-info").json()
    assert info["mode"] == "remux" and "low_code" not in info, "before day 18: no_gpu up front"
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    print("day 18: a 1080p copy's low on a NAS without a GPU:", body)
    assert body["quality"] == "low" and "quality_code" not in body, "before: auto with no_gpu"
    plan = fake_hls[-1]
    assert plan.get(transcode.CPU_LOW) and not plan.get(transcode.GPU_ONLY) and plan["copy_video"] is False
    assert transcode._hls[body["session"]].encoding and transcode._hls[body["session"]].quality == "low"
    # Auto is still the copy, and native VOD (Apple's own player) still hears no_gpu.
    plain = client.get(f"/api/media/{mid}/hls").json()
    assert plain["quality"] == "auto" and fake_hls[-1]["copy_video"] is True
    native = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "native_vod": "true",
                                                       "only_low": "true"}).json()
    # Day 19: native VOD no longer says no_gpu for it (its CPU low; here the running event low keeps the last slot)
    assert native.get("quality_code") != "no_gpu"


def test_route_a_busy_processor_says_cpu_busy(mkv_client, fake_hls, no_gpu, monkeypatch) -> None:  # noqa: F811
    client, mid = mkv_client
    _load(monkeypatch, 7.8)
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "only_low": "true"}).json()
    assert body == {"quality": "auto", "quality_reason": transcode.LOW_CPU_BUSY, "quality_code": "cpu_busy"}
    assert "low_code" not in client.get(f"/api/media/{mid}/playback-info").json(), "a busy processor isn't for good"
    assert not fake_hls, "nothing started"


def test_route_an_8k_copy_says_no_gpu_up_front(mkv_client, fake_hls, no_gpu, monkeypatch) -> None:  # noqa: F811
    client, mid = mkv_client  # #229: a 4K copy at 30 frames/s fits the CPU now (tests/test_d47_cpu4k_server.py)
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _probe(MKV, height=4320) | {"streams": [
        {"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p", "width": 7680, "height": 4320}]})
    transcode._probe_cache.clear()
    info = client.get(f"/api/media/{mid}/playback-info").json()
    assert (info.get("low_code"), info.get("low_reason")) == ("no_gpu", transcode.LOW_NO_GPU), info
    assert not fake_hls, "nothing started"


# ----- 2. _hidden_from takes the list its caller already has


def test_hidden_from_uses_a_given_list_and_reads_none_as_the_stall(net) -> None:  # noqa: F811
    state = net.client.app.state.cs
    calls: list[str | None] = []
    real = state.qbit.torrents

    async def torrents(category: str | None = None) -> list[dict[str, Any]]:  # QbitClient.torrents's signature
        calls.append(category)
        return await real(category)

    state.qbit.torrents = torrents
    try:
        row = {"id": 99_999, "root_index": 0, "rel_path": "Nowhere/x.mkv", "size": 1, "mtime": 1.0}
        unsure: list[int] = []
        assert asyncio.run(media._hidden_from(state, "rowan", 99_999, row, unsure=unsure, torrents=[])) is False
        assert calls == [] and unsure == [], "a given list: no ask; nothing downloading holds it"
        stalled = dict(row, id=99_998)  # (each id once: a file found in no download is remembered as finished)
        assert asyncio.run(media._hidden_from(state, "rowan", 99_998, stalled, unsure=unsure, torrents=None)) is False
        assert calls == [] and unsure == [99_998], "None: the caller's ask had no answer, the stall rule (PT-57)"
        assert asyncio.run(media._hidden_from(state, "rowan", 99_997, dict(row, id=99_997))) is False
        assert calls == [None], "not given: asked here, as before"
    finally:
        del state.qbit.torrents


def test_continue_watching_asks_qbittorrent_once_for_its_provisional_points(two_packs) -> None:  # noqa: F811
    client, state, ids, _third, member_hash = two_packs
    _own(state, member_hash, MEMBER_PACK)
    assert client.get("/api/library").status_code == 200  # attribution records where the member's download landed
    mine, theirs = ids[_episode(MEMBER_PACK, 4)], ids[_episode(ADMIN_PACK, 4)]  # both still downloading
    with _member(client) as phone, _member(client) as laptop:
        # Day-22 review (SHOULD-1): the administrator's /api/library answer is now the last one, by which the stall
        # shuts their pack still coming (PT-75); a stall since the start, as this test was written, opens it.
        state.__dict__.pop("_coming_known", None)
        with _stalled(state, "down"):  # points first saved during a stall: provisional
            assert _put(phone, theirs, 200, minutes_ago=3) == 204
            assert _put(phone, mine, 300, minutes_ago=1) == 204
        assert [_point(state, i)[3] for i in (mine, theirs)] == [1, 1], "provisional"
        calls: list[str | None] = []
        real = state.qbit.torrents

        async def torrents(category: str | None = None) -> list[dict[str, Any]]:  # QbitClient.torrents's signature
            calls.append(category)
            return await real(category)

        state.qbit.torrents = torrents
        try:
            cards = _cards(laptop)
        finally:
            del state.qbit.torrents
        print(f"day 18: Continue watching with 2 provisional points asked qBittorrent's list {len(calls)} time(s):",
              cards)
        assert cards == [(mine, 300, None)], "their own download's point lists (the hand-off card), not theirs"
        assert len(calls) == 1, "before day 18: one per provisional point"


def test_a_provisional_point_on_a_known_finished_file_asks_nothing(net, named_afresh) -> None:  # noqa: F811
    """``_hidden_from`` answers a file known finished without qBittorrent, so the read's list isn't asked for it: a
    stall's wait is never added to the hand-off card's read."""
    from tests.test_accounts import create
    from tests.test_episodes_library import CH_DIR, CH_FILES

    client = net.client
    state = client.app.state.cs
    create(client)
    film = {i["rel_path"]: i for i in client.get("/api/media", params={"page_size": 100}).json()["items"]}[
        f"{CH_DIR}/{CH_FILES[0]}"]["id"]
    with _member(client) as phone, _member(client) as laptop:
        with _stalled(state, "down"):
            assert _put(phone, film, 300, minutes_ago=2) == 204
        assert _point(state, film)[3] == 1, "provisional"
        media._finished_seen(state, media._media_row_or_none(state, film), keep=False)  # known finished (memory)
        calls: list[str | None] = []

        async def torrents(category: str | None = None) -> list[dict[str, Any]]:  # QbitClient.torrents's signature
            calls.append(category)
            return []

        state.qbit.torrents = torrents
        try:
            cards = _cards(laptop)
        finally:
            del state.qbit.torrents
        assert cards == [(film, 300, None)] and calls == [], calls


# ----- 3. the Next card during a stall prefers a copy the member reaches


def test_a_stall_keeps_the_next_card_on_the_member_s_own_copy(two_packs) -> None:  # noqa: F811
    """S1 E3 watched to the end; S1 E4 is in two downloads: the administrator's pack (first by path) and the member's
    own. During a stall the card was left out (the first copy by path is another account's); it names their own."""
    client, state, ids, third, member_hash = two_packs
    _own(state, member_hash, MEMBER_PACK)
    mine, theirs = ids[_episode(MEMBER_PACK, 4)], ids[_episode(ADMIN_PACK, 4)]
    assert _episode(ADMIN_PACK, 4).casefold() < _episode(MEMBER_PACK, 4).casefold(), "theirs is first by path"
    assert client.get("/api/library").status_code == 200  # clears the loose files; records the member's download
    with _member(client) as phone, _member(client) as laptop:
        assert _put(phone, third["loose"], EPISODE, minutes_ago=5) == 204  # S1 E3 to the end
        answering = _cards(laptop)
        _kept(state, third["loose"])
        _lapse(state)
        with _stalled(state):
            stalled = _cards(laptop)
            shown = laptop.get(f"/api/media/{third['loose']}/display").json()
        print("day 18: member's Next card, qBittorrent answering:", answering, "stalled:", stalled)
        assert [(i, at, words.split(" · ")[0]) for i, at, words in stalled] == [(mine, 0, "Next: S1 E4")], (
            "before day 18: [] (the administrator's copy was first)")
        assert (shown.get("next") or {}).get("media_id") == mine, "the title page's Next names the same copy"
        assert theirs not in {c[0] for c in stalled}
        # the hand-off from it: the phone plays their own E4 to 5:00 during the stall, the laptop resumes there
        with _stalled(state):
            assert _put(phone, mine, 300, minutes_ago=1) == 204
            assert _cards(laptop) == [(mine, 300, None)]


def test_a_stall_without_a_reachable_copy_still_lists_nothing(two_packs) -> None:  # noqa: F811
    """PT-57 holds: with neither copy cleared nor the member's, no card names either (the order changes nothing)."""
    client, state, ids, third, _member_hash = two_packs
    assert client.get("/api/library").status_code == 200
    with _member(client) as member:
        assert _put(member, third["loose"], EPISODE, minutes_ago=5) == 204
        _kept(state, third["loose"])
        _lapse(state)
        with _stalled(state):
            cards = member.get("/api/playback").json()
        assert cards == [], [(c["media"]["id"], c["media"]["rel_path"]) for c in cards]


def test_reachable_first_orders_copies_only_within_one_episode(net, monkeypatch) -> None:  # noqa: F811
    state = net.client.app.state.cs

    def row(i: int, root: int = 0) -> dict[str, Any]:
        return {"id": i, "root_index": root, "rel_path": f"p{i}", "size": 1, "mtime": 1.0}

    after = [(row(1), 1, [4]), (row(2), 1, [4]), (row(3, root=1), 1, [4]), (row(4), 1, [5]), (row(5), 1, [5])]
    monkeypatch.setattr(media, "_finished_kept", lambda _s, rows, *, any_age=False: {r["id"] for r in rows
                                                                                     if r["id"] == 5})
    monkeypatch.setattr(media, "_own_download", lambda _s, _u, rows: {r["id"] for r in rows if r["id"] == 2})
    got = asyncio.run(media._reachable_first(state, "rowan", after))
    assert [r["id"] for r, _s, _e in got] == [2, 3, 1, 5, 4], "per episode: reachable copies first, by path within"
    single = [(row(1), 1, [4]), (row(4), 1, [5])]
    assert asyncio.run(media._reachable_first(state, "rowan", single)) is single, "one copy each: nothing read"
