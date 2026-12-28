"""Day 47, bugfinder #229 (docs/STREAMING.md "Day 47: a 4K film's lower quality on the processor").

Production moved to a server without an NVIDIA card, and a 4K copy then had no lower quality at all (``no_gpu``, held
by the players for the whole viewing): a phone over the internet got the whole original or nothing. Measured there, a
4K HDR10 film's CPU ``low`` ran at 2.28x real time on about 3.2 cores. So a copy up to 4K at 30 frames/s gets the CPU
``low`` now, one such big picture at a time (another screen's says ``cpu_busy``, which players hold only briefly);
8K and 4K at 60 keep ``no_gpu``.
"""

from __future__ import annotations

import os
import time
from types import SimpleNamespace

import pytest

from app import transcode, vod
from tests.test_d8_server import fake_hls  # noqa: F401 - fixture
from tests.test_d18_server import P720, P1080, P1080_60, P2160, P2160_60, P4320, no_gpu  # noqa: F401 - fixture
from tests.test_transcode import MKV, _probe, mkv_client  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")


@pytest.fixture(autouse=True)
def quiet_8_cores(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every input of ``cpu_spare`` pinned: 8 host cores, no cgroup quota, load 0.5. ``no_gpu`` pins ``cpu_cores``
    and the load only, and ``cpu_spare`` also reads the runner's own affinity and quota and its container's CPU use:
    CI's parallel run (a ``--cpus`` container, busy with the other workers) read "too busy" for a 4K low's 4.8 cores."""
    monkeypatch.setattr(transcode, "_affinity_cores", lambda: 8.0)
    monkeypatch.setattr(transcode, "cpu_quota", lambda: None)
    monkeypatch.setattr(os, "getloadavg", lambda: (0.5, 0.5, 0.5))


def _running(key: str, info: dict) -> transcode.CpuPace:
    """A CPU low already running for a while: its cost is in the load average now (``cpu_spare`` stops adding it), so
    only the one-at-a-time rule can refuse the next."""
    pace = transcode.CpuPace(key, info, proc=None)
    transcode._cpu_runs[key] = (time.monotonic() - 2 * transcode.CPU_LOAD_LAG, transcode._cpu_runs[key][1])
    return pace


def test_a_4k_copy_gets_the_cpu_low_on_a_nas_without_a_gpu(no_gpu) -> None:  # noqa: F811
    assert P2160["copy_video"] and transcode.cpu_low_fits(P2160), "before #229: 2160p didn't fit (no_gpu)"
    assert transcode.low_refused(P2160) is None and transcode.low_refused(P2160, event=False) is None
    low = transcode.low_plan(P2160)
    assert low.get(transcode.CPU_LOW) and not low.get(transcode.GPU_ONLY)


@pytest.mark.parametrize("info", [P4320, P2160_60], ids=["4320p", "2160p60"])
def test_8k_and_4k_at_60_keep_no_gpu(no_gpu, info) -> None:  # noqa: F811
    assert not transcode.cpu_low_fits(info)
    assert transcode.low_refused(info) == transcode.low_refused(info, event=False) == transcode.LOW_NO_GPU
    assert transcode.low_plan(info).get(transcode.GPU_ONLY)


def test_big_pictures_are_above_1080p_at_30() -> None:
    assert not any(transcode.cpu_low_big(i) for i in (P720, P1080))
    assert all(transcode.cpu_low_big(i) for i in (P1080_60, P2160))


def test_a_4k_low_is_priced_at_what_production_measured(no_gpu) -> None:  # noqa: F811
    assert transcode.cpu_low_cost(P2160) >= transcode.CPU_LOW_BIG_COST, "the day-18 model said about 1.8"
    assert transcode.cpu_low_need(P2160) >= transcode.CPU_LOW_BIG_COST * transcode.CPU_LOW_HEADROOM
    assert transcode.cpu_low_cost(P1080) < 1.0, "a 1080p low keeps its own price"


def test_a_second_screen_s_4k_low_waits_for_the_first(no_gpu) -> None:  # noqa: F811
    first = _running("another-screen", P2160)
    assert transcode.cpu_free(P2160), "cores are free: only the one-at-a-time rule refuses"
    assert transcode.low_refused(P2160, account="sam", signin="phone") == transcode.LOW_CPU_BUSY
    assert transcode.low_refused(P2160, event=False, account="sam", signin="phone") == transcode.LOW_CPU_BUSY
    assert transcode.low_refused(P1080, account="sam", signin="phone") is None, "a 1080p low still runs beside it"
    first.close()
    assert not transcode._cpu_big and transcode.low_refused(P2160, account="sam", signin="phone") is None


def test_a_native_vod_run_counts_by_its_session(no_gpu) -> None:  # noqa: F811
    run = _running("vod:movie:abc", P2160)
    assert transcode.big_cpu_low_running() and not transcode.big_cpu_low_running(gone={"movie"})
    run.close()
    assert not transcode.big_cpu_low_running()


def test_a_1080p_low_running_doesn_t_hold_a_4k_back(no_gpu) -> None:  # noqa: F811
    _running("another-screen", P1080)
    assert not transcode.big_cpu_low_running() and transcode.low_refused(P2160) is None


def test_a_held_native_4k_session_between_runs_counts(no_gpu, monkeypatch) -> None:  # noqa: F811
    """A native VOD session keeps its CPU slot between runs (``CpuHold``); its next seek starts a run with no check of
    its own, so a big one held counts as running. A held 1080p doesn't."""
    monkeypatch.setitem(vod._sessions, "big", SimpleNamespace(info=P2160))
    monkeypatch.setitem(vod._sessions, "small", SimpleNamespace(info=P1080))
    small = transcode._gpu_holds["small"] = transcode.CpuHold()
    assert not transcode.big_cpu_low_running()
    big = transcode._gpu_holds["big"] = transcode.CpuHold()
    assert transcode.big_cpu_low_running()
    assert not transcode.big_cpu_low_running(gone={"big"}), "the same screen's own hold doesn't count"
    big.release()
    assert not transcode.big_cpu_low_running()
    small.release()


def test_a_hold_whose_session_isn_t_made_yet_counts(no_gpu) -> None:  # noqa: F811
    held = transcode._gpu_holds["starting"] = transcode.CpuHold()
    assert "starting" not in vod._sessions and transcode.big_cpu_low_running(), "its picture isn't known yet"
    held.release()


def test_route_a_4k_copy_steps_down_on_the_cpu(mkv_client, fake_hls, no_gpu, monkeypatch) -> None:  # noqa: F811
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _probe(MKV, height=2160) | {"streams": [
        {"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p", "width": 3840, "height": 2160}]})
    transcode._probe_cache.clear()
    info = client.get(f"/api/media/{mid}/playback-info").json()
    assert "low_code" not in info, f"before #229: no_gpu up front ({info.get('low_code')})"
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert body["quality"] == "low" and "quality_code" not in body, body
    plan = fake_hls[-1]
    assert plan.get(transcode.CPU_LOW) and not plan.get(transcode.GPU_ONLY) and plan["copy_video"] is False
