"""Riptide Neon v2 audit (2026-12-09, docs/GET-AND-PLAY.md "Riptide Neon v2 audit fixes"): the read-only audit of
#497, #498, #499, #503 and #504, one test per item that reproduced.

1. P1: a capped warm adopted in place over connected but choked peers reported its old peak ``dlspeed`` (the
   ``warm_speed_grace`` carry), and one such reading passed the fast tier (3 MiB) for a swarm that sends nothing.
2. P2: pack warms focused ``index=None``, so the engine's 2-piece tail guess (32-64 MiB on 16-32 MiB pieces) went
   before the episode's head.
3. P2: ``fast_start`` released ``init.mp4`` and segment 0 before a library file's deferred sound check, which can
   restart the run under the same names.
4. P2: the giant-piece race rule fired at metadata time for every big-piece pack (its head is always empty then).
   r3: reverted after the real re-measure; it fires at once again (test below pins that).
5. Small: ``plan.FAST_NEED``/``DEFAULT_NEED`` are hand copies of ``partial``'s floors: pinned equal here.

Timing-lint clean: no sub-1 s sleeps or timeouts, no float wall-clock asserts.
"""

from __future__ import annotations

import asyncio
import random
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app import gpu, partial, race, transcode
from app.main import build_state, create_app
from app.partial import PartialFile, start_bytes
from opening_engine import carry, lease, plan
from tests import engine_swarm
from tests.engine_double import TOKEN, OpeningDouble
from tests.engine_swarm import KiB, MiB, needs_libtorrent, until
from tests.helpers import PATIENT
from tests.test_d27_greedy import fake_qbit  # noqa: F401
from tests.test_d28_greedy_engine import _layer
from tests.test_d28_greedy_round4 import PACK, _offer, _pack_release, _torrent
from tests.test_engine_router import FakeOpening, NotingQbit, _engine_state, _fresh, _magnet
from tests.test_riptide_neon_s2_s4 import _copy


@pytest.fixture(autouse=True)
def _clean_partial_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transcode, "_partial_raw", transcode.OrderedDict())
    monkeypatch.setattr(transcode, "_partial_running", {})
    monkeypatch.setattr(partial, "_container_rates", {})
    monkeypatch.setattr(partial, "_fast_keys", {})
    monkeypatch.setattr(partial, "_speeds", {})
    monkeypatch.setattr(partial, "_ranges", {})
    monkeypatch.setattr(partial, "_segments", {})


def _probed(pf: PartialFile, bits_per_second: float) -> None:
    transcode._partial_raw[pf.key] = {
        "format": {"duration": "3600", "bit_rate": str(int(bits_per_second))},
        "streams": [{"codec_type": "video"}],
    }


def _tiers(tmp_path: Path, tag: str, readings: list[tuple[float, float, bool]], peak: float,
           film: float = 3.0) -> list[str]:
    """r3 review: each engine reading ``(monotonic time, dlspeed, dlspeed_carried)`` in order, through the app's own
    judgement as ``partial.opening`` runs it (``steady_speed``, ``current_speed``, ``start_bytes``) on 2 peers, for a
    film whose byte rate is ``peak / film`` (3: the peak passes the fast tier's 2.5x margin). Each poll's opening:
    "fast" (3 MiB), "moderate" or "slow" (24 MiB)."""
    pf = PartialFile(f"{tag:a>40}"[:40], 0, tmp_path / f"{tag}.mkv", 1_800 * MiB, 0, MiB)
    ref = PartialFile(f"{tag:b>40}"[:40], 0, tmp_path / f"{tag}-ref.mkv", 1_800 * MiB, 0, MiB)
    bits = peak * 8 / film
    _probed(pf, bits)
    _probed(ref, bits)
    try:
        sizes = {start_bytes(ref, 0.0, engine=True, peers=2): "slow",
                 start_bytes(ref, peak / film * 2, engine=True, peers=2): "moderate",
                 start_bytes(ref, 1e12, engine=True, peers=2): "fast"}  # (last: a fast verdict stands at 2x)
        assert len(sizes) == 3, f"three distinct openings: {sizes}"
        out = []
        for t, dlspeed, carried in readings:
            speed = partial.steady_speed(pf.key, float(dlspeed), now=t, carried=carried)
            fast_speed = partial.current_speed(pf.key, now=t) if speed is not None else partial.SAME_SPEED
            out.append(sizes[start_bytes(pf, speed, engine=True, peers=2, fast_speed=fast_speed)])
        return out
    finally:
        for f in (pf, ref):
            partial._speeds.pop(f.key, None)
            partial._fast_keys.pop(f.key, None)
            transcode._partial_raw.pop(f.key, None)


def _fast_tier(tmp_path: Path, tag: str, readings: list[tuple[float, float, bool]], peak: float,
               film: float = 3.0) -> list[bool]:
    """``_tiers``: True where that poll's opening is the fast one."""
    return [t == "fast" for t in _tiers(tmp_path, tag, readings, peak, film)]


# ------------------------------------------------------------------ 1. a choked warm's old peak never passes the fast tier


@needs_libtorrent
def test_a_capped_warm_adopted_over_choked_peers_marks_its_carried_speed(tmp_path: Path) -> None:
    """Real libtorrent loopback: the warm hits its cap, the seeder then chokes every peer but keeps the connection
    (``unchoke_slots_limit`` 0), and the press adopts the warm in place. ``info()`` may still carry the warm's old
    rate for WARM_SPEED_GRACE (the moderate tier's 24 MiB snap guard), but it must say the rate is carried: nothing
    arrives, and the fast tier needs a rate the swarm is sending now."""
    import libtorrent as lt

    piece = 32 * KiB
    size = 1536 * KiB
    with engine_swarm.swarm(tmp_path, [size], rate=2 * MiB, name="Choked.2026.mp4", piece=piece) as (
            run, made, seeder, _tracker):
        seeder.ses.apply_settings({"close_redundant_connections": False})
        warm_dir = run.downloads / ".cs-warm" / "0"
        warm_dir.mkdir(parents=True, exist_ok=True)
        key = run.engine.add(
            torrent=None, magnet=made.magnet(), save_path=str(warm_dir), category="c", play=False,
            warming=lease.Warm(until=time.monotonic() + 120.0, bytes=128 * KiB),
        )
        until(lambda: run.engine.entries[key].handle.status().is_finished, 30, what="warm hits cap")
        entry = run.engine.entries[key]
        assert entry.warm_rate > 0, "the warm's peak rate was noted"
        # The swarm keeps the connection and sends nothing: every peer choked by the seeder.
        # Loopback peers sit in libtorrent's local peer class, which ignores unchoke slots by default: without this
        # the seeder unchokes the warm the moment the adopt makes it interested, and the swarm really does send.
        local = seeder.ses.get_peer_class(lt.session.local_peer_class_id)
        local["ignore_unchoke_slots"] = False
        seeder.ses.set_peer_class(lt.session.local_peer_class_id, local)
        seeder.ses.apply_settings({"unchoke_slots_limit": 0, "unchoke_interval": 1})

        def choked() -> bool:
            peers = entry.handle.get_peer_info()
            return bool(peers) and all(p.flags & lt.peer_info.remote_choked for p in peers)

        until(choked, 20, what="seeder chokes the warm's peer, connection kept")
        # download_rate counts protocol bytes too (keepalives, haves), so it never reads exactly 0; the carry lasts
        # while the real rate is below the warm's peak (engine: ends once rate >= warm_speed_grace).
        payload_stopped = lambda: entry.handle.status().download_payload_rate == 0  # noqa: E731
        until(payload_stopped, 20, what="no payload arrives (choked)")
        until(lambda: entry.handle.status().download_rate * 4 < entry.warm_rate, 20, what="the real rate falls well below the warm's peak")
        assert entry.handle.status().num_peers > 0
        assert run.engine.adopt_warm(key, str(run.downloads))["ok"] is True
        assert entry.fresh == "", "adopted in place (peers connected)"
        first_at = time.monotonic()
        info = run.engine.info(key, entry)
        real = entry.handle.status().download_rate
        assert info["dlspeed"] > real, f"the carry is still reported (moderate-tier guard): {info} real={real}"
        assert info.get("dlspeed_carried") is True, (
            f"info() reports the warm's old peak as dlspeed with nothing saying it is historical: {info}")
        # Round 2 (full tier, parallel load): a choked peer still serves its allowed-fast pieces, so some KiB can
        # arrive after the adopt. That trickle is not a sending swarm: while every peer chokes us, the peak stays
        # carried. Polls are paced by ``until`` (no sub-second sleeps).
        polls: list[dict[str, Any]] = []

        def poll() -> bool:
            if polls and time.monotonic() - polls[-1]["t"] < 0.25:
                return False
            row = run.engine.info(key, entry)
            st = entry.handle.status()
            polls.append({"t": time.monotonic(), "dlspeed": row["dlspeed"], "carried": row.get("dlspeed_carried"),
                          "rate": st.download_rate, "payload": st.total_payload_download, "choked": choked()})
            return len(polls) >= 8

        until(poll, 30, what="8 polls while choked")
        for p in polls:
            if p["choked"] and p["dlspeed"] > p["rate"]:
                assert p["carried"] is True, f"a choked swarm's carried peak lost its flag: {polls}"
        readings = [(first_at, info["dlspeed"], bool(info.get("dlspeed_carried")))]
        readings += [(p["t"], p["dlspeed"], bool(p["carried"])) for p in polls]
        assert not any(_fast_tier(tmp_path, "choked", readings, entry.warm_speed_grace)), (
            f"r3 review: no poll of a choked swarm passes the fast tier: {readings}")


def _check_healthy_polls(polls: list[dict[str, Any]], fast: list[bool]) -> None:
    """The fast tier must follow a sending swarm and return as soon as the counter moves again."""
    first = next((i for i, f in enumerate(fast) if f), None)
    assert first is not None and polls[first]["ms"] <= 2700, f"a sending swarm is fast by 2.7 s: {polls}"
    assert len(fast) == len(polls) and all(fast[-2:]), f"expected a stable fast finish: {fast}"
    for i in range(first, len(polls)):
        row = polls[i]
        # CI 5429: the counter sometimes stands still even with an unchoked peer. r5 deliberately
        # reports zero after 700 ms. A smoothed rate alone must never keep the fast opening then.
        stopped = (i > 0 and row["payload"] == polls[i - 1]["payload"]
                   and row["quiet"] > carry.CARRY_STALL and not row["carried"])
        if stopped:
            assert row["dlspeed"] == 0 and not fast[i], f"stalled counter must drop fast: {row}"
        else:
            assert fast[i], f"sending swarm lost fast at poll {i}: {row}"


def test_healthy_poll_check_distinguishes_stalled_stats_from_a_lost_fast_tier(tmp_path: Path) -> None:
    # CI 5429, second attempt. Recreate the plateau with a conservative last move at the 1509 ms poll.
    times = [0, 301, 603, 905, 1207, 1509, 1811, 2112, 2415, 2719, 3020, 3322, 3624, 3925, 4227, 4529]
    rates = [1231438] * 4 + [1365027] * 2 + [2857798] * 2 + [0, 0, 2857798] + [1547697] * 3 + [2569508] * 2
    payloads = [7471104, 8147334, 10244486, 10244486, 12183086] + [14027020] * 5 + [
        16303274, 16303274, 18400426, 18400426, 19876180, 22076396,
    ]
    polls = []
    last = 0
    for i, (ms, rate, total) in enumerate(zip(times, rates, payloads, strict=True)):
        if not i or total != payloads[i - 1]:
            last = ms
        polls.append({"ms": ms, "payload": total, "quiet": (ms - last) / 1000, "carried": i < 4, "dlspeed": rate})
    fast = _fast_tier(tmp_path, "replay", [(100 + p["ms"] / 1000, p["dlspeed"], p["carried"]) for p in polls], rates[0])
    assert fast == [False] * 4 + [True] * 4 + [False] * 2 + [True] * 6
    _check_healthy_polls(polls, fast)
    for i in (6, 8, 10, 15):  # early dip, false fast during the pause, missed recovery, weak finish
        bad = fast.copy()
        bad[i] = not bad[i]
        with pytest.raises(AssertionError):
            _check_healthy_polls(polls, bad)
    with pytest.raises(AssertionError, match="sending swarm lost fast"):
        _check_healthy_polls([dict(p, quiet=0.0) for p in polls], fast)
    with pytest.raises(AssertionError, match="2.7 s"):
        _check_healthy_polls(polls, [False] * 10 + [True] * 6)


@needs_libtorrent
def test_a_healthy_capped_warm_adopted_in_place_passes_the_fast_tier_within_three_seconds(tmp_path: Path) -> None:
    """Round 2 (review M1), r3 review M1/M2: the healthy twin of the choked test. The warm hits its cap, sits through a
    sheet dwell (libtorrent's smoothed ``download_rate`` decays), then the press adopts it in place while the seeder
    keeps sending at full speed. The first readings are carried until the payload since the adopt proves the peak
    (``carry.Ticks``), but a sending swarm proves it fast: every poll goes through the app's fast-tier judgement,
    and one passes within 2.7 s of the adopt (1.5 s before r5, which waits for four sending clusters). Loopback has
    no RTT, unchoke rounds or slow start: the post-deploy re-measure covers those (docs/GET-AND-PLAY.md "Riptide r5")."""
    import libtorrent as lt

    piece = 64 * KiB
    size = 64 * MiB
    with engine_swarm.swarm(tmp_path, [size], rate=4 * MiB, name="Healthy.2026.mp4", piece=piece) as (
            run, made, seeder, _tracker):
        seeder.ses.apply_settings({"close_redundant_connections": False})
        warm_dir = run.downloads / ".cs-warm" / "0"
        warm_dir.mkdir(parents=True, exist_ok=True)
        key = run.engine.add(
            torrent=None, magnet=made.magnet(), save_path=str(warm_dir), category="c", play=False,
            warming=lease.Warm(until=time.monotonic() + 120.0, bytes=6 * MiB),
        )
        until(lambda: run.engine.entries[key].handle.status().is_finished, 30, what="warm hits cap")
        entry = run.engine.entries[key]
        assert entry.warm_rate > 0, "the warm's peak rate was noted"
        time.sleep(3.0)  # the sheet dwell: the smoothed rate decays while nothing is wanted
        assert entry.handle.status().num_peers > 0
        assert run.engine.adopt_warm(key, str(run.downloads))["ok"] is True
        assert entry.fresh == "", "adopted in place (peers connected)"
        grace = entry.warm_speed_grace
        assert grace > 0, "the warm's rate is carried across the adopt"
        polls: list[dict[str, Any]] = []
        started = time.monotonic()

        def poll() -> bool:
            """A poll at once, then one every ~250 ms (paced by ``until``'s own 0.1 s step), 16 in all."""
            t = time.monotonic()
            ms = int((t - started) * 1000)
            if polls and ms - polls[-1]["ms"] < 250:
                return False
            st = entry.handle.status()
            info = run.engine.info(key, entry)
            with entry.lock:
                ticks = entry.warm_ticks
                quiet = ticks.seen - ticks.clusters[-1][2] if ticks.clusters else 0.0
            peers = entry.handle.get_peer_info()
            polls.append({
                "t": t, "ms": ms, "quiet": quiet, "dlspeed": info["dlspeed"], "grace": grace,
                "carried": info.get("dlspeed_carried"), "rate": st.download_rate,
                "payload_rate": st.download_payload_rate, "payload": st.total_payload_download,
                "choked": [bool(p.flags & lt.peer_info.remote_choked) for p in peers],
            })
            return len(polls) >= 16

        until(poll, 30, what="16 polls after the adopt")
        print("healthy adopt polls:", *polls, sep="\n  ")
        assert polls[-1]["payload"] > polls[0]["payload"] + MiB, f"the swarm really sent after the adopt: {polls}"
        assert any(p["rate"] < grace for p in polls), f"libtorrent's smoothed rate lagged the carried peak: {polls}"
        fast = _fast_tier(tmp_path, "healthy", [(p["t"], p["dlspeed"], bool(p["carried"])) for p in polls], grace)
        _check_healthy_polls(polls, fast)


@needs_libtorrent
def test_a_mixed_swarm_of_choked_seeds_and_one_slow_peer_marks_its_carried_speed(tmp_path: Path) -> None:
    """r3 (r2 review follow-up 1): a fast seed that chokes us plus one slow peer that doesn't. Not every peer chokes
    and some payload arrives (the slow peer's ~20 kB/s, the choked seed's allowed-fast pieces), yet the swarm sends far
    less than the warm's peak. The bytes since the adopt never prove the peak (``opening_engine.carry``), so it is
    carried from the first poll on, and no poll passes the app's fast tier (r3 review M1)."""
    import libtorrent as lt

    piece = 32 * KiB
    size = 48 * MiB
    with engine_swarm.swarm(tmp_path, [size], rate=4 * MiB, name="Mixed.2026.mp4", piece=piece) as (
            run, made, seeder, _tracker):
        seeder.ses.apply_settings({"close_redundant_connections": False})
        slow = engine_swarm.Seeder(tmp_path / "seeds", made, rate=20 * KiB)
        slow.ses.apply_settings({"close_redundant_connections": False})
        try:
            warm_dir = run.downloads / ".cs-warm" / "0"
            warm_dir.mkdir(parents=True, exist_ok=True)
            key = run.engine.add(
                torrent=None, magnet=made.magnet(), save_path=str(warm_dir), category="c", play=False,
                warming=lease.Warm(until=time.monotonic() + 120.0, bytes=6 * MiB),
            )
            run.connected(key, seeder, slow)
            until(lambda: run.engine.entries[key].handle.status().is_finished, 30, what="warm hits cap")
            entry = run.engine.entries[key]
            assert entry.warm_rate > 0, "the warm's peak rate was noted"
            # The fast seed chokes us (loopback peers ignore unchoke slots unless the local class says otherwise).
            local = seeder.ses.get_peer_class(lt.session.local_peer_class_id)
            local["ignore_unchoke_slots"] = False
            seeder.ses.set_peer_class(lt.session.local_peer_class_id, local)
            seeder.ses.apply_settings({"unchoke_slots_limit": 0, "unchoke_interval": 1})
            until(lambda: entry.handle.status().download_rate * 4 < entry.warm_rate, 20,
                  what="the real rate falls well below the warm's peak")
            run.connected(key, seeder, slow)
            assert run.engine.adopt_warm(key, str(run.downloads))["ok"] is True
            assert entry.fresh == "", "adopted in place (peers connected)"
            grace = entry.warm_speed_grace
            assert grace > 0
            polls: list[dict[str, Any]] = []
            started = time.monotonic()

            def poll() -> bool:
                t = time.monotonic()
                ms = int((t - started) * 1000)
                if polls and ms - polls[-1]["ms"] < 250:
                    return False
                info = run.engine.info(key, entry)
                st = entry.handle.status()
                polls.append({
                    "t": t, "ms": ms, "dlspeed": info["dlspeed"], "carried": info.get("dlspeed_carried"),
                    "rate": st.download_rate, "payload": st.total_payload_download,
                    "choked": sorted(bool(p.flags & lt.peer_info.remote_choked) for p in entry.handle.get_peer_info()),
                })
                return ms >= 2500

            until(poll, 30, what="polls for 2.5 s after the adopt")
            print(f"mixed adopt polls (grace {grace}):", *polls, sep="\n  ")
            # r5: libtorrent may hold an extra connection to a seed (the Jetson saw [False, True, True]); what matters
            # is a swarm with a choked seed and an unchoked peer at once.
            assert any(False in p["choked"] and True in p["choked"] for p in polls), f"choked and unchoked: {polls}"
            assert polls[-1]["payload"] > entry.warm_resume_payload, f"some payload arrived after the adopt: {polls}"
            judged = [p for p in polls if p["dlspeed"] > p["rate"]]
            assert judged, f"the peak was still reported: {polls}"
            assert all(p["carried"] is True for p in judged), f"a mostly-choked swarm's peak passed as current: {polls}"
            # r3 review M1: from the very first poll (the one ~0.3 s after the adopt included), never the fast tier.
            fast = _fast_tier(tmp_path, "mixed", [(p["t"], p["dlspeed"], bool(p["carried"])) for p in polls], grace)
            assert not any(fast), f"r3 review (a): no poll of a mixed swarm passes the fast tier: {polls}"
        finally:
            slow.close()


PEAK = 1_200_000  # bytes/s: the warm's carried peak, as on the Jetson (1.1-1.2 MB/s)
GRACE = carry.WARM_SPEED_GRACE  # engine.WARM_SPEED_GRACE is this one (the engine module needs libtorrent)
FILMS = (2.6, 3.0, 4.0, 5.0, 6.0)  # the film's byte rate is PEAK / film: /2.6 passes the fast tier's 2.5x only just
BURSTS = (160 * KiB, 400 * KiB, MiB)  # the first cluster: allowed-fast pieces, in-flight blocks, a MiB piece
PHASES = (0.05, 0.25, 0.45)  # s past the adopt of libtorrent's first 0.5 s tick (the Jetson's: 0.44-0.46)


def _carry_polls(sends: float, *, lead: float = 0.0, start: int = 0, all_choked: bool = False, lag: float = 3.0,
                 gap: float = 0.3, until: float = 8.0, phase: float = 0.45) -> list[tuple[float, float, bool]]:
    """Engine readings ``(t, dlspeed, dlspeed_carried)`` at the app's polls, every ``gap`` s (0.3: the reviewer's
    model; 1.1: app.js's PLAY_POLL_MS) for ``until`` s after an in-place adopt, as measured on the Jetson (#511
    follow-up, docs/GET-AND-PLAY.md "Riptide Neon r4"): ``total_payload_download`` moves once at the adopt (the
    burst), then in a cluster every 0.5 s from ``phase`` (two updates 30 ms apart; the Jetson's came at 0.44-0.46 s
    past the adopt, so 0.45, and the tests also run 0.05 and 0.25: clusters never line up with the polls on purpose,
    a poll inside a cluster's 10-80 ms reads it a poll later); the swarm sends ``sends`` bytes/s after ``lead`` s, plus
    ``start`` bytes in the first cluster (the burst); libtorrent's smoothed rate climbs to the real one over ``lag``
    s. The engine notes the counter at every 0.1 s tick (an opening is gated) and at each poll, and reports
    ``carry.reading`` during the grace: until GRACE, or once libtorrent's rate reaches the peak; then (r5)
    ``carry.after_grace`` until CARRY_TRACK."""
    def counter(t: float) -> int:
        got = float(start)  # the adopt's own cluster, at once
        for k in range(int(t / 0.5) + 1):
            c = round(phase + k * 0.5, 6)
            if c > t + 1e-9:
                break
            full = start + sends * max(0.0, c - lead)
            got = full if t >= c + 0.03 - 1e-9 else got + 0.6 * (full - got)
        return int(got)

    ticks = carry.Ticks()
    out: list[tuple[float, float, bool]] = []
    grace_over = False
    n_tick = 0
    for n in range(int(until / gap) + 1):
        t = round(n * gap, 6)
        while round(n_tick * 0.1, 6) < t:
            ticks.note(round(n_tick * 0.1, 6), counter(round(n_tick * 0.1, 6)))
            n_tick += 1
        rate = int(sends * min(1.0, max(0.0, t - lead) / lag))
        grace_over = grace_over or t >= GRACE or rate >= PEAK
        if grace_over:
            if t < carry.CARRY_TRACK:
                ticks.note(t, counter(t))
                rate = carry.after_grace(rate, ticks)
            out.append((100.0 + t, float(rate), False))
            continue
        ticks.note(t, counter(t))
        dlspeed, carried = carry.reading(PEAK, rate, ticks.rate(), all_choked)
        out.append((100.0 + t, float(dlspeed), carried))
    return out


def _first_fast(polls: list[tuple[float, float, bool]], fast: list[bool]) -> float | None:
    return next((t - 100.0 for (t, _, _), f in zip(polls, fast, strict=True) if f), None)


MODELS = ("basic", "lump", "split", "remote", "jitter")  # r5: the counter shapes the reviewer's sweeps found


def _swept_press(rng: random.Random, model: str, sends: float, *, fall: float | None = None, low: float = 0.0,
                 tick: float = 0.1, until: float = 9.0, shape: dict[str, float] | None = None
                 ) -> list[tuple[float, float, bool]]:
    """r5 (docs/GET-AND-PLAY.md "Riptide r5"): ``_carry_polls`` with every shape drawn at random, not from a grid.
    libtorrent's counter moves in a cluster per tick, every 0.5 s from a random phase ("jitter", "remote", "lump",
    "split": 0.41-0.51 s apart), each spread over two updates 10-80 ms apart; the adopt's burst (0-1 MiB) lands at
    once. "lump": 64 KiB-1 MiB more in one of the first five clusters (a choked seed's allowed-fast pieces); "split":
    the burst split over the adopt and the first tick, or the first two ticks; "remote": a 0-1 s lead-in, and a
    first wave of 128 KiB-1 MiB arriving at 0.3-1.0 s, on the next one or two clusters (the desk harness's remote). The swarm sends ``sends`` bytes/s after its lead-in, and
    ``low`` from ``fall`` s. The engine notes the counter at its tick from a random phase (0.1 s: r5 ticks at
    TICK_GATED while an adopt is tracked, ``test_the_engine_ticks_fast_while_an_adopt_is_tracked``; at 0.5 s a read
    between a cluster's two updates splits it into two short spans), and at each poll (0.3 s or 1.1 s apart, from a random phase); libtorrent's smoothed
    rate follows the swarm over 3 s or 5 s, both ways. Readings as ``Engine.info()`` reports them; ``shape`` (if
    given) gets the draw's lead-in and poll gap."""
    phase = rng.uniform(0.0, 0.5)
    shaky = model in ("jitter", "remote", "lump", "split")
    lead = rng.uniform(0.0, 1.0) if model != "basic" else rng.choice([0.0, rng.uniform(0.0, 0.5)])
    clusters = [phase]
    while clusters[-1] < until:
        clusters.append(clusters[-1] + (rng.uniform(0.41, 0.51) if shaky else 0.5))
    burst = rng.choice([0, 160 * KiB, 400 * KiB, MiB])

    def sent(a: float, b: float) -> float:  # the swarm's bytes from a to b s
        def upto(t: float) -> float:
            t = max(t, lead)
            if fall is None or t <= fall:
                return sends * (t - lead)
            return sends * max(0.0, fall - lead) + low * (t - max(fall, lead))
        return max(0.0, upto(b) - upto(a))

    moves: list[tuple[float, float]] = []  # (time, bytes)
    if model == "split" and burst:
        u = rng.uniform(0.1, 0.9)
        at = (0.01, clusters[0]) if rng.random() < 0.5 else (clusters[0], clusters[1])
        moves += [(at[0], burst * u), (at[1], burst * (1 - u))]
    elif burst:
        moves.append((0.01, burst))
    prev = 0.0
    for c in clusters:
        moves.append((c, sent(prev, c)))
        prev = c
    if model == "lump":
        moves.append((clusters[rng.randrange(5)], rng.uniform(64, 1024) * KiB))
    if model == "remote":  # the wave comes on the first tick after it arrives, whatever the swarm's own lead-in
        k = next(i for i, c in enumerate(clusters) if c >= rng.uniform(0.3, 1.0))
        wave, n = rng.uniform(128, 1024) * KiB, rng.choice([1, 2])
        moves += [(clusters[k + i], wave / n) for i in range(n)]
    spread = []
    for t, b in moves:
        spread += [(t, 0.6 * b), (t + rng.uniform(0.01, 0.08), 0.4 * b)]

    def counter(t: float) -> int:
        return int(sum(b for at, b in spread if at <= t))

    lag = rng.choice([3.0, 5.0])

    def smoothed(t: float) -> int:
        up = sends * min(1.0, max(0.0, t - lead) / lag)
        if fall is None or t <= fall:
            return int(up)
        top = sends * min(1.0, max(0.0, fall - lead) / lag)
        return int(top + (low - top) * min(1.0, (t - fall) / lag))

    step = tick
    gap = rng.choice([0.3, 1.1])
    if shape is not None:
        shape.update(lead=lead, gap=gap)
    reads = []
    t = rng.uniform(0.0, step)
    while t < until:
        reads.append((t, False))
        t += step
    t = rng.uniform(0.0, gap)
    while t < until:
        reads.append((t, True))
        t += gap
    ticks = carry.Ticks()
    out: list[tuple[float, float, bool]] = []
    over = False
    for t, poll in sorted(reads):
        if t < carry.CARRY_TRACK:
            ticks.note(t, counter(t))
        if not poll:
            continue
        rate = smoothed(t)
        over = over or t >= GRACE or rate >= PEAK
        if over:
            out.append((100.0 + t, float(carry.after_grace(rate, ticks) if t < carry.CARRY_TRACK else rate), False))
        else:
            dlspeed, carried = carry.reading(PEAK, rate, ticks.rate(), False)
            out.append((100.0 + t, float(dlspeed), carried))
    return out


def test_no_swept_counter_shape_reads_fast_under_1_2x_the_films_bitrate(tmp_path: Path) -> None:
    """r5, #514 review M1/M2: one span after the burst was the swarm's rate, and a span at least CARRY_MATCH of the
    peak read as the peak. A lump in the second cluster (a choked seed's allowed-fast pieces, a remote first wave, a
    split burst) or spans timed by the engine's tick went fast under the film's bitrate: the desk's sweeps found a /3
    film fast at 0.3x with a 512 KiB lump, 504 remote presses fast under 1x. Swept at random (lump size and cluster,
    split, lead-in, jitter, the tick's phase and the polls', polls every 0.3 s or 1.1 s): no
    swarm under 1.2x the bitrate reads fast, on films from /2.6 to /8. The proven floors are higher (docs: 1.3x-2.0x
    by model); 1.2x is the line the lead set."""
    rng = random.Random(511)  # noqa: S311 - a fixture, not a secret
    for model in MODELS:
        for n in range(240):
            film = rng.choice((2.6, 3.0, 4.0, 5.0, 6.0, 8.0))
            mult = rng.uniform(0.2, 1.2)
            polls = _swept_press(random.Random(rng.random()), model, mult / film * PEAK)  # noqa: S311 - a fixture, not a secret
            fast = _fast_tier(tmp_path, f"floor-{model}-{n}", polls, PEAK, film)
            assert not any(fast), f"{model}: {mult:.2f}x on /{film} never fast: {polls} {fast}"


def test_a_swarm_that_falls_loses_the_fast_tier_within_a_poll(tmp_path: Path) -> None:
    """r5, #514 review minor: the fast hold read ``current_speed``, the upper median over 5 s, while the counter's rate
    froze on a stall and libtorrent's smoothed rate fell over 3-5 s: a /8 film at 4x whose swarm dropped to 0.6x (or
    stopped) kept the 3 MiB opening for seconds. Swept at random: a swarm at 4x-6x its film's bitrate that falls to 0
    or 0.6x at 1.5-7 s never keeps the fast tier 1.4 s after the fall (a cluster's span still holding pre-fall bytes,
    and one poll; the desk harness: median 0.25 s, at most 1.34 s; #514 kept it up to 5 s)."""
    rng = random.Random(514)  # noqa: S311 - a fixture, not a secret
    for n in range(400):
        film = rng.choice((4.0, 5.0, 6.0, 8.0))
        bitrate = PEAK / film
        fall = rng.uniform(1.5, 7.0)
        press = random.Random(rng.random())  # noqa: S311 - a fixture, not a secret
        polls = _swept_press(press, rng.choice(MODELS), rng.uniform(4.0, 6.0) * bitrate,
                             fall=fall, low=rng.choice([0.0, 0.6]) * bitrate)
        fast = _fast_tier(tmp_path, f"fall-{n}", polls, PEAK, film)
        late = [t - 100.0 for (t, _, _), f in zip(polls, fast, strict=True) if f and t - 100.0 > fall + 1.4]
        assert not late, f"fell at {fall:.2f} s: still fast at {late}: {polls} {fast}"


def test_a_healthy_swept_swarm_goes_fast_soon_and_stays(tmp_path: Path) -> None:
    """r5 cost: the floor must not slow a healthy press much. A swarm sending its warm's peak or 2x-4x it, on a film
    the peak passes the fast tier by (/3), any swept shape, the engine's gated tick: from the swarm's first byte, fast
    at a median of at most 2.0 s with polls every 0.3 s (2.5 s every 1.1 s), 90% by 2.5 s (3.0 s), every one by 4.2 s
    (a split burst on a 1 s lead-in at exactly the peak: proven at 0.7-0.8x of it, under CARRY_MATCH, so only
    libtorrent's catch-up shows it); and fast on every later poll. Measured: 1.7 / 2.2 / 4.0 s (0.3 s polls), 2.1 /
    2.7 / 3.2 s (1.1 s); the desk harness: first fast +0.5 s at the peak against #514, p90 +1.1 s."""
    rng = random.Random(512)  # noqa: S311 - a fixture, not a secret
    after: dict[float, list[float]] = {0.3: [], 1.1: []}
    for model in MODELS:
        for n in range(80):
            sends = rng.choice([1.0, 2.0, 4.0]) * PEAK
            shape: dict[str, float] = {}
            polls = _swept_press(random.Random(rng.random()), model, sends, shape=shape)  # noqa: S311 - a fixture, not a secret
            fast = _fast_tier(tmp_path, f"healthy-{model}-{n}", polls, PEAK, 3.0)
            first = _first_fast(polls, fast)
            what = f"{model}, sends {sends / PEAK}x the peak, {shape}"
            assert first is not None and first - shape["lead"] <= 4.2, f"{what}: fast by 4.2 s: {polls} {fast}"
            assert all(fast[fast.index(True):]), f"{what}: stays fast: {fast}"
            after[shape["gap"]].append(first - shape["lead"])
    for gap, (median, p90) in {0.3: (2.0, 2.5), 1.1: (2.5, 3.0)}.items():
        got = sorted(after[gap])
        assert got[len(got) // 2] <= median and got[int(len(got) * 0.9)] <= p90, f"polls every {gap} s: {got}"


def test_the_fast_hold_follows_the_newest_reading() -> None:
    """r5: ``current_speed`` (what the fast tier and its hold judge) is None while the newest reading is carried, and
    never above the newest reading: a swarm that falls, or a counter the engine reads as 0, drops the hold that poll."""
    key = "r5-hold"
    try:
        for n, speed in enumerate((900_000, 1_000_000, 950_000)):
            partial.steady_speed(key, speed, now=10.0 + n * 0.3)
        assert partial.current_speed(key, now=10.6) == 950_000
        partial.steady_speed(key, 0.0, now=10.9)
        assert partial.current_speed(key, now=10.9) == 0.0, "a stopped counter: no hold on the old median"
        partial.steady_speed(key, 1_200_000, now=11.2, carried=True)
        assert partial.current_speed(key, now=11.2) is None, "the newest reading carried: unproven again"
    finally:
        partial._speeds.pop(key, None)


def test_the_counter_clusters_log_as_one_compact_line() -> None:
    """r5: the press's one log line of the counter's clusters (``Engine._note_warm_ticks`` at CARRY_TRACK): times and
    KiB only, no name or title, and at most CARRY_CLUSTERS_LOGGED of them."""
    ticks = carry.Ticks()
    for n in range(40):
        ticks.note(0.01 + n * 0.5, (n + 1) * 100 * KiB)
    line = ticks.line()
    assert line.startswith("0.01:100 0.51:200 1.01:300"), line
    assert line.endswith(f" +{40 - carry.CARRY_CLUSTERS_LOGGED}"), line
    assert len(line) < 400, line


@needs_libtorrent
def test_the_engine_ticks_fast_while_an_adopt_is_tracked() -> None:
    """r5: the engine's tick is TICK_GATED (0.1 s) while an opening is gated or an adopt's counter is tracked
    (``warm_track_until``): at 0.5 s a read between a cluster's two updates splits it into two short spans, which read
    fast under the film's bitrate (``_swept_press``)."""
    from types import SimpleNamespace

    from opening_engine.engine import Engine

    entry = SimpleNamespace(gated=False, warm_track_until=0.0)
    eng = SimpleNamespace(entries={"a": entry})
    assert not Engine._tracking(eng)
    entry.warm_track_until = time.monotonic() + carry.CARRY_TRACK
    assert Engine._tracking(eng)
    entry.warm_track_until, entry.gated = 0.0, True
    assert Engine._tracking(eng)


def test_the_carry_formula_through_the_apps_fast_tier(tmp_path: Path) -> None:
    """r3 review follow-up 3, #511 follow-up: the engine's carry formula (``opening_engine.carry``, no libtorrent),
    every poll through the app's own judgement (``steady_speed`` -> ``current_speed`` -> ``start_bytes``).
    Deterministic, so it runs everywhere; the real-libtorrent twins above check the engine around it."""
    # A healthy swarm sends faster than the warm's smoothed, capped peak (loopback: 4 MiB/s against 1.1 MB/s), after a
    # lead-in (RTT, an unchoke round): fast once a cluster after the burst has landed, and fast on every later poll.
    for gap, by in ((0.3, 1.5), (1.1, 2.2)):
        for lead in (0.0, 0.3, 0.5):
            for start in (0, 400 * KiB):
                for phase in PHASES:
                    polls = _carry_polls(4 * PEAK, lead=lead, start=start, gap=gap, phase=phase)
                    fast = _fast_tier(tmp_path, f"healthy{gap}-{lead}-{start}-{phase}", polls, PEAK)
                    first = _first_fast(polls, fast)
                    what = f"healthy, poll every {gap} s, lead {lead}, burst {start}, phase {phase}"
                    assert first is not None and first <= by + 1e-9, f"{what}: fast by {by} s: {polls} {fast}"
                    assert all(fast[fast.index(True):]), f"{what}: stays fast on every later poll: {fast}"
    # Every peer choking us: the allowed-fast pieces (5 x 32 KiB) arrive, nothing else. Never fast, always carried
    # while the grace lasts.
    choked = _carry_polls(2_000, start=160 * KiB, all_choked=True)
    assert all(c for t, _, c in choked if t - 100.0 < GRACE)
    assert not any(_fast_tier(tmp_path, "choked", choked, PEAK)), f"choked: never fast: {choked}"
    # Mixed: the fast seed chokes (its allowed-fast pieces arrive), one slow peer sends 20 KiB/s. Never fast, carried.
    for start in BURSTS:
        mixed = _carry_polls(20 * KiB, start=start)
        assert all(c for t, _, c in mixed if t - 100.0 < GRACE), f"mixed, burst {start}: carried: {mixed}"
        assert not any(_fast_tier(tmp_path, f"mixed{start}", mixed, PEAK)), f"mixed: never fast: {mixed}"


def test_a_swarm_under_twice_the_films_bitrate_never_reaches_the_fast_tier(tmp_path: Path) -> None:
    """#511 follow-up M1: what the swarm really delivers, against the film's bitrate. 5f21fdba's window divided about
    1.5 s of bytes by 1 s at its 1.5 s poll, so with a 400 KiB first burst films at /4-/6 read fast at 0.54-0.76x
    their bitrate: a swarm that can't keep up started on 3 MiB and stalled. The first cluster never counts now, and a
    rate is the peak itself only when it is at least CARRY_MATCH of it. Bound: under 2x bitrate never fast (the fast
    tier wants 2.5x; the peak reported for a rate of 0.8 x peak is 1.25x that rate), for films at /2.6-/6, bursts of
    160 KiB-1 MiB, lead-ins of 0-0.5 s, a 3 s or 5 s catch-up, polls every 0.3 s or 1.1 s. From 2.6x up, fast is
    right."""
    for film in FILMS:
        for mult in (0.5, 1.0, 1.9):
            for start in BURSTS:
                for lead in (0.0, 0.5):
                    for lag in (3.0, 5.0):
                        for gap in (0.3, 1.1):
                            for phase in PHASES:
                                band = _carry_polls(mult / film * PEAK, start=start, lead=lead, lag=lag, gap=gap,
                                                    phase=phase)
                                what = (f"/{film}, {mult}x bitrate, burst {start}, lead {lead}, lag {lag}, poll {gap}, "
                                        f"phase {phase}")
                                tag = f"band{film}-{mult}-{start}-{lead}-{lag}-{gap}-{phase}"
                                assert not any(_fast_tier(tmp_path, tag, band, PEAK, film)), (
                                    f"{what}: never fast: {band}")
    for film in FILMS:
        above = _carry_polls(2.6 / film * PEAK, start=400 * KiB, lead=0.3)
        assert any(_fast_tier(tmp_path, f"above{film}", above, PEAK, film)), f"/{film}: 2.6x may be fast: {above}"


def test_a_swarm_sending_its_warm_peak_reaches_the_fast_tier_within_three_seconds_and_stays(
        tmp_path: Path) -> None:
    """r5 review MAJOR, #511 follow-up M2 and flicker: a swarm sending exactly its warm's peak after a 0.3-0.5 s
    lead-in, on a film the peak passes the fast tier by (/3.0) or only just (/2.6), with libtorrent's smoothed rate
    catching up over 3 s or a slow 5 s. Live is fast at once. 2b7f4dbc reached fast at 1.5 s with a 0.5 s lead-in on
    /2.6, then fell back to moderate on every later poll: the 8 MiB need came back, and the wait's percentage and time
    left jumped. Now it is fast by 2.7 s (polls every 0.3 s; 1.5 s on #514, whose one span after the burst read a lump
    as the swarm's rate; r5 waits for four sending clusters) and every later poll keeps the same opening, through the grace's
    end and libtorrent's catch-up, so the need (the wait's percentage and time left are head / need) holds."""
    for film in (3.0, 2.6):
        for lead in (0.3, 0.4, 0.5):
            for lag in (3.0, 5.0):
                for phase in PHASES:
                    polls = _carry_polls(PEAK, lead=lead, lag=lag, phase=phase)
                    tiers = _tiers(tmp_path, f"peak{film}-{lead}-{lag}-{phase}", polls, PEAK, film)
                    fast = [x == "fast" for x in tiers]
                    first = _first_fast(polls, fast)
                    what = f"/{film}, lead {lead}, catch-up {lag} s, phase {phase}"
                    assert first is not None and first <= 2.7 + 1e-9, f"{what}: fast by 2.7 s: {polls} {tiers}"
                    assert all(fast[fast.index(True):]), f"{what}: the same opening on every later poll: {tiers}"


def test_a_healthy_swarm_on_a_film_near_its_peak_never_asks_for_the_slow_tier(tmp_path: Path) -> None:
    """r5 review minor: on a film at 1.3x its bitrate (the slow tier's line is 1.15x), r5's low readings dragged
    ``steady_speed`` under the line and asked for the 24 MiB slow tier from about 2.4 s. A healthy swarm (its peak,
    or 4x it) never does, whatever the lead-in, burst or catch-up (docs/GET-AND-PLAY.md: moderate, never slow)."""
    for sends in (PEAK, 4 * PEAK):
        for lead in (0.0, 0.3, 0.5):
            for start in (0, 400 * KiB):
                for lag in (3.0, 5.0):
                    for phase in PHASES:
                        polls = _carry_polls(sends, lead=lead, start=start, lag=lag, phase=phase)
                        tiers = _tiers(tmp_path, f"near{sends // PEAK}-{lead}-{start}-{lag}-{phase}", polls, PEAK, 1.3)
                        assert "slow" not in tiers, f"sends {sends}, lead {lead}, phase {phase}: never slow: {tiers}"


def test_a_fast_verdict_stands_until_the_swarm_really_slows(tmp_path: Path) -> None:
    """#511 follow-up flicker: ``start_bytes`` dropped a fast verdict on any later reading under 2.5x bitrate, so a
    swarm whose readings sat around the line (libtorrent's smoothed rate catching up after an adopt) swapped the 3 MiB
    need for 8 MiB and back. A fast verdict now stands while the swarm keeps FAST_KEEP_MARGIN (2x) on enough peers,
    and goes once it really slows, has too few peers, or has no current reading."""
    pf = PartialFile("d4" * 20, 0, tmp_path / "keep.mkv", 1_800 * MiB, 0, MiB)
    _probed(pf, 2_000_000)  # 250 kB/s: fast at >= 625 kB/s, kept at >= 500 kB/s
    fast, moderate = 3 * MiB, 8 * MiB
    assert start_bytes(pf, 600_000, engine=True, peers=4) == moderate, "2.4x never earns the fast tier"
    assert start_bytes(pf, 625_000, engine=True, peers=4) == fast
    for keep in (600_000, 520_000, 500_000, 700_000, 500_000):
        assert start_bytes(pf, keep, engine=True, peers=4) == fast, f"{keep / 250_000}x keeps it"
    assert start_bytes(pf) == fast, "playback-info agrees"
    assert start_bytes(pf, 600_000, engine=True, peers=1) == moderate, "too few peers: gone"
    assert start_bytes(pf, 600_000, engine=True, peers=4) == moderate, "and 2.4x doesn't bring it back"
    assert start_bytes(pf, 625_000, engine=True, peers=4) == fast
    assert start_bytes(pf, 600_000, engine=True, peers=4, fast_speed=None) == moderate, "no current reading: gone"
    assert start_bytes(pf, 625_000, engine=True, peers=4) == fast
    assert start_bytes(pf, 499_000, engine=True, peers=4) == moderate, "under 2x: the swarm really slowed"
    assert start_bytes(pf) == moderate


def test_a_carried_speed_reading_never_passes_the_fast_tier(tmp_path: Path) -> None:
    """The app side: an engine row whose ``dlspeed`` is the warm's carried peak (``dlspeed_carried``) keeps the
    moderate opening it protects, but never the fast 3 MiB one, neither in this poll, nor in the next polls while
    that reading is in the 5 s steady window (its upper median would still be the peak), nor in playback-info
    (``_fast_keys``). A swarm that really sends fast still gets the fast tier at once."""
    size = 1_800 * MiB
    piece = MiB
    digest = "c1" * 20
    pf = PartialFile(digest, 0, tmp_path / "choked.mkv", size, 0, piece)
    _probed(pf, 2_000_000)  # 250 kB/s: fast needs >= 625 kB/s on >= 2 peers
    qbit, eng = NotingQbit(), FakeOpening()
    state = _engine_state(qbit, eng)

    async def scenario() -> None:
        await state.qbit.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        eng.files[digest] = [{"index": 0, "name": "choked.mkv", "size": size, "priority": 1}]
        eng.pieces[digest] = [partial.HAVE] * 12 + [0] * (size // piece - 12)  # 12 MiB head: ready at 8 MiB or 3
        gate = partial.gate_for(state)
        gate.warm = lambda _pf: None
        # The engine's row says its 4 MiB/s is the warm's carried peak (round 2, review m3: read from the row, as
        # watch and stream_option poll it; on the base the flag was ignored and this poll passed the 3 MiB tier).
        eng.row(digest, dlspeed=4 * MiB, dlspeed_carried=True, num_seeds=6, num_leechs=2)
        await state.qbit.torrents()

        first = await partial.opening(state, pf, speed=4 * MiB)
        assert first["need_bytes"] == 8 * MiB, f"a carried peak must not pass the fast tier: {first}"
        assert start_bytes(pf) == 8 * MiB, "playback-info must not trust a fast qualification from a carried peak"
        again = await partial.opening(state, pf, speed=4 * MiB)
        assert again["need_bytes"] == 8 * MiB
        # The swarm sends nothing: a real 0 joins two carried peaks. The window's upper median is still the peak.
        eng.row(digest, dlspeed=0, dlspeed_carried=False, num_seeds=6, num_leechs=2)
        _fresh(state.qbit)
        await state.qbit.torrents()
        stalled = await partial.opening(state, pf, speed=0.0)
        assert stalled["need_bytes"] != 3 * MiB, f"two carried peaks in the window must not pass the fast tier: {stalled}"
        assert start_bytes(pf) != 3 * MiB
        # The swarm sends fast now: the fast tier at once, on the current readings.
        eng.row(digest, dlspeed=4 * MiB, dlspeed_carried=False, num_seeds=6, num_leechs=2)
        _fresh(state.qbit)
        await state.qbit.torrents()
        fast = await partial.opening(state, pf, speed=4 * MiB)
        assert fast["need_bytes"] == 3 * MiB, f"a real fast reading still gets the fast tier: {fast}"

        await gate.close()
        await state.qbit.aclose()

    asyncio.run(asyncio.wait_for(scenario(), PATIENT))


def test_the_engines_carried_speed_flag_reaches_the_opening(tmp_path: Path) -> None:
    """``watch``/``partial.stream_option`` read the engine row's ``dlspeed_carried`` into ``opening``: an old
    engine (no field) and qBittorrent rows read False."""
    assert partial.row_carried({"dlspeed": 5, "dlspeed_carried": True}) is True
    assert partial.row_carried({"dlspeed": 5}) is False
    assert partial.row_carried(None) is False


# ------------------------------------------------------------------ 2. pack warms fetch the head first


def test_pack_warm_focus_names_no_tail_guess_so_the_head_goes_first(
    settings, upstream, fake_qbit,  # noqa: F811
) -> None:
    """``_pick_file`` and ``_adopt_engine`` focus ``index=[]``: with ``None`` the engine's 2-piece tail guess (on
    16-32 MiB pack pieces, 32-64 MiB) is ordered before the episode's head (plan.py's own comment on ``index: []``).
    The episode's real index is the app's to send at Play (``partial`` focus_ranges, moov_hint)."""
    opening = OpeningDouble()
    on = settings.model_copy(update={"deadline_engine": True, "deadline_engine_token": SecretStr(TOKEN),
                                     "greedy": True, "local_index_url": "http://local.test/api"})
    state = build_state(on, qbit_transport=httpx.MockTransport(fake_qbit.handler),
                        http_transport=httpx.MockTransport(upstream.handler),
                        engine_transport=httpx.MockTransport(opening.handler))
    with TestClient(create_app(state=state, start_background=False)) as client:
        layer = _layer(client)
        torrent, digest = _torrent("Show.S01.1080p.WEB-DL.x264-GRP", PACK)
        opening.seed(torrent)
        release = _pack_release(digest)
        _offer(client, release)
        client.portal.call(layer.pick_pending)
        assert opening.focused[digest]["index"] == [], f"pick focus: {opening.focused[digest]}"

        opening._remove(digest, files=True)
        layer._warms.clear()
        opening.focused.clear()
        _offer(client, release)
        warm = layer._warms["admin"]
        assert client.portal.call(layer._adopt_engine, warm) is True
        assert opening.focused[digest]["index"] == [], f"adopt focus: {opening.focused[digest]}"


def test_a_pack_episodes_opening_order_starts_at_its_head_with_index_empty() -> None:
    """Why ``[]``: on a 32 MiB-piece pack, ``None`` puts 64 MiB of tail before the 8 MiB head; ``[]`` is head only."""
    span = plan.Span(offset=10 * 32 * MiB, size=40 * 32 * MiB, piece_length=32 * MiB, num_pieces=200)
    head = span.pieces(0, plan.DEFAULT_NEED)[0]
    guessed = plan.opening(span, plan.Focus(file=1, index=None))
    assert guessed[0] != head  # the tail guess first: the reason for the fix
    assert plan.opening(span, plan.Focus(file=1, index=[])) == [head]


# ------------------------------------------------------------------ 3. fast_start never serves a run its sound check can restart


def _write_hls(directory: Path, *durations: float) -> None:
    (directory / "init.mp4").write_bytes(b"init")
    lines = ["#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-PLAYLIST-TYPE:EVENT", '#EXT-X-MAP:URI="init.mp4"']
    for idx, dur in enumerate(durations):
        (directory / f"seg{idx:05d}.m4s").write_bytes(b"seg")
        lines += [f"#EXTINF:{dur:.6f},", f"seg{idx:05d}.m4s"]
    (directory / "index.m3u8").write_text("\n".join(lines) + "\n")


INFO: dict[str, Any] = {
    "mode": "remux", "copy_video": True, "copy_audio": False,
    "video": {"codec": "h264", "pix_fmt": "yuv420p", "width": 1920, "height": 1080, "fps": 24.0},
    "audio": [{"codec": "ac3", "channels": 6, "default": True, "language": "eng", "stream": 1}],
    "duration": 600.0,
}


def _conversion(directory: Path, *, partial_file: bool) -> transcode.Conversion:
    sound = transcode.SoundCheck(str(directory / "film.mkv"), INFO, 0, 0.0, directory, partial=partial_file)
    return transcode.Conversion([gpu.CPU], lambda _e, _s: [sys.executable, "-c", "pass"],
                                lambda: any(directory.glob("seg*.m4s")), label="film.mkv",
                                stages=("decode", "silent"), sound=sound)


def test_fast_start_holds_segment_0_while_a_library_files_sound_check_can_restart_the_run(tmp_path: Path) -> None:
    """A library file whose sound the decoder is rejecting (its sound check can restart the run on silence, under the
    same names: hls.js would keep the old init.mp4 and segment 0) is released once HLS_STARTUP_SECONDS are listed, so
    the check runs before anything is served. A healthy transcoded library film (no rejected packet: review M2) and a
    downloading file (Get & play: ``elsewhere`` never restarts it) keep the 1 s release."""
    healthy = tmp_path / "healthy"
    healthy.mkdir()
    _write_hls(healthy, 1.0)
    fine = _conversion(healthy, partial_file=False)
    assert not fine.sound_may_restart, "no rejected packet: the check can't restart this run"
    assert transcode.HlsSession("a3h", 1, healthy, fine, fast_start=True).startup_ready(), (
        "a healthy transcoded library film keeps Slice 3's 1 s release")

    # r3 (r2 review follow-up 2): a TS rip cut mid-frame has its first AC3/AAC packet rejected, then plays fine.
    leading = tmp_path / "leading"
    leading.mkdir()
    _write_hls(leading, 1.0)
    cut = _conversion(leading, partial_file=False)
    assert cut.sound is not None
    cut.decode_errors[cut.sound.stream(cut.stage)] = 1
    assert not cut.sound_may_restart, "one rejected leading packet is no unreadable track"
    assert transcode.HlsSession("a3c", 1, leading, cut, fast_start=True).startup_ready(), (
        "a TS rip's one rejected leading packet keeps the 1 s release")
    cut.decode_errors[cut.sound.stream(cut.stage)] = transcode.SOUND_HOLD_ERRORS - 1
    assert not cut.sound_may_restart, "two rejected leading packets: still a cut-mid-frame start"
    cut.decode_errors[cut.sound.stream(cut.stage)] = transcode.SOUND_HOLD_ERRORS
    assert cut.sound_may_restart, "r3 review m1: a few rejected packets hold segment 0 (a false hold costs <= 1 s)"

    # r3 review m1: an 80-90 % bad AC3 track whose segment 0 is only 0.9 s long has logged ~21-22 errors at the
    # release, under the 80 % of a full second (23) that r3 asked for: held now.
    short = tmp_path / "short"
    short.mkdir()
    _write_hls(short, 0.9)
    bad_short = _conversion(short, partial_file=False)
    assert bad_short.sound is not None
    assert transcode.HlsSession("a3t", 1, short, bad_short, fast_start=True).startup_ready(), "0.9 s, no error: released"
    bad_short.decode_errors[bad_short.sound.stream(bad_short.stage)] = int(0.85 * 0.9 * 28.7)  # 21
    assert not transcode.HlsSession("a3s", 1, short, bad_short, fast_start=True).startup_ready(), (
        "a 0.9 s segment 0 of a mostly-rejected track is held for the sound check")

    # r3 review m1: ffmpeg folds identical lines into "Last message repeated N times"; those count too.
    repeated = tmp_path / "repeated"
    repeated.mkdir()
    _write_hls(repeated, 1.0)
    folded = _conversion(repeated, partial_file=False)
    assert folded.sound is not None
    stream = folded.sound.stream(folded.stage)
    line = f"Error while decoding stream #0:{stream}: Invalid data found when processing input".encode()
    transcode._tally(folded.decode_errors, [line, b"    Last message repeated 5 times"])
    assert folded.decode_errors[stream] == 6
    assert not transcode.HlsSession("a3r", 1, repeated, folded, fast_start=True).startup_ready(), (
        "one decode line plus 'Last message repeated 5 times' is six rejected packets: held")

    library = tmp_path / "library"
    library.mkdir()
    _write_hls(library, 1.0)
    bad = _conversion(library, partial_file=False)
    assert bad.sound is not None
    bad.decode_errors[bad.sound.stream(bad.stage)] = 30  # the decoder rejects this track's packets
    held = transcode.HlsSession("a3", 1, library, bad, fast_start=True)
    assert not held.startup_ready(), "segment 0 released while the sound check can still restart the run"
    _write_hls(library, 1.0, 2.0)
    assert held.startup_ready(), "released once the check can decide (>= HLS_STARTUP_SECONDS listed)"

    downloading = tmp_path / "downloading"
    downloading.mkdir()
    _write_hls(downloading, 1.0)
    noisy = _conversion(downloading, partial_file=True)
    assert noisy.sound is not None
    noisy.decode_errors[noisy.sound.stream(noisy.stage)] = 30
    quick = transcode.HlsSession("a3b", 1, downloading, noisy, fast_start=True)
    assert quick.startup_ready(), "Get & play's downloading file keeps the 1 s fast_start release"


# ------------------------------------------------------------------ 4. the giant-piece rule fires at once (r3 revert)


def test_the_giant_piece_rule_fires_at_metadata_time_without_waiting_for_a_rate() -> None:
    """r3 (the #509 matched re-measure, getplay-neon-v2-audit REPORT.md section 3): the rule only fired on one 32 MiB
    pack, and waiting for a measured rate moved its wake from 0.0 s to 3.3-3.4 s on all 3 presses (+2.74, +0.39,
    +0.35 s) while the partner won every time. So it fires on the condition alone again: an empty head on a giant
    piece with a smaller same-or-better partner, with no samples at all."""
    partner = _copy("Show.S04E02.1080p.WEB-DL.x264-FAST", "1080", 1.8, 30)
    r = race.Race("alice", "series", "tt5444", "aa" * 20, tier="1080")
    r.chosen = [partner]
    r.pressed_at = 100.0

    at_metadata = race.Copy("aa" * 20, partner=False, piece_size=32 * MiB)
    at_metadata.row = {"stream": {"head_bytes": 0, "ready": False}}
    assert race._slow(r, at_metadata, 100.0) == "giant piece", "the wake costs nothing to wait for: fire at once"
    assert not hasattr(race, "GIANT_RATE_SPAN"), "no rate span left to wait on"

    small = race.Copy("aa" * 20, partner=False, piece_size=4 * MiB)
    small.row = at_metadata.row
    assert race._slow(r, small, 100.0) is None, "an ordinary piece size never takes this path"


# ------------------------------------------------------------------ 5. the engine's floors are the app's


def test_the_engines_opening_floors_are_the_apps() -> None:
    """``opening_engine`` doesn't import ``app`` (its own image), so its copies are pinned here."""
    assert plan.FAST_NEED == partial.FAST_MIN_START_BYTES
    assert plan.DEFAULT_NEED == partial.MIN_START_BYTES
