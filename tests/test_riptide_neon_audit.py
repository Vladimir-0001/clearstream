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
import math
import random
import sys
import threading
import time
from itertools import pairwise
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


def _reference_fast(readings: list[tuple[float, float | None, bool]], peak: float, film: float = 3.0) -> list[bool]:
    """The fast bar written out here, without the app's functions, for ``_check_healthy_polls`` to hold the app's
    verdict to exactly (solid tests rank 2, docs/SOLID-TESTS.md): the film's byte rate is its probed ``bit_rate`` (an
    int) over 8. The judged speed is None while the newest reading of the last 5 s is carried or none is uncarried,
    else the lower of the uncarried readings' upper median and the newest reading. Fast when it reaches 2.5x the byte
    rate, or 2x while the previous verdict was fast. A missing reading keeps the verdict."""
    rate = int(peak * 8 / film) / 8
    seen: list[tuple[float, float, bool]] = []
    out: list[bool] = []
    fast = False
    for t, dlspeed, carried in readings:
        if dlspeed is not None:
            seen = [r for r in seen if r[0] >= t - 5.0] + [(t, float(dlspeed), carried)]
            sent = sorted(r[1] for r in seen if not r[2])
            judged = None if not sent or seen[-1][2] else min(sent[len(sent) // 2], seen[-1][1])
            fast = judged is not None and judged >= rate * (2.0 if fast else 2.5)
        out.append(fast)
    return out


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
        until(_nothing_arrives(entry.handle, choked), 20, what="no payload arrives (choked)")
        until(lambda: entry.handle.status().download_rate * 4 < entry.warm_rate, 20, what="the real rate falls well below the warm's peak")
        assert entry.handle.status().num_peers > 0
        assert run.engine.adopt_warm(key, str(run.downloads))["ok"] is True
        assert entry.fresh == "", "adopted in place (peers connected)"
        # The carried peak is read here, at the adopt: the engine sets warm_speed_grace back to 0 when the carry
        # ends, and under xdist the 8 polls can outlast the carry (CI 6448 judged the tiers with a peak of 0).
        grace = entry.warm_speed_grace
        assert grace > 0, "the warm's rate is carried across the adopt"
        first_at = time.monotonic()
        info = run.engine.info(key, entry)
        real = entry.handle.status().download_rate
        assert info["dlspeed"] > real, f"the carry is still reported (moderate-tier guard): {info} real={real}"
        assert info.get("dlspeed_carried") is True, (
            f"info() reports the warm's old peak as dlspeed with nothing saying it is historical: {info}")
        assert 0 < info["payload"] <= entry.handle.status().total_payload_download, (
            f"info() carries the received-bytes counter the race's stall wake reads: {info}")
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
        assert not any(_fast_tier(tmp_path, "choked", readings, grace)), (
            f"r3 review: no poll of a choked swarm passes the fast tier: {readings}")


QUIET_S = 2.0


def _nothing_arrives(handle: Any, choked: Any, clock: Any = time.monotonic) -> Any:
    """A check for ``until``: true once every peer has choked us for QUIET_S with the payload counter standing still
    and the smoothed payload rate only falling. CI 5647: ``download_payload_rate == 0`` is no such check.
    libtorrent 2.0.11 credits the warm's own 192 KiB in its once-a-second tick about 0.5-1 s after the choke
    (196608 / 5 = 39321 B/s), then decays it x4/5 a second, and it was still nonzero (184-230 B/s) at the end of the
    observed 25 s. In 6 of 6 offline runs that read no payload byte, no seeder piece and no request (docs/CI.md). A
    real byte moves the counter, and its rate sample rises within the next tick, so either one restarts the QUIET_S.
    A sample that isn't choked clears the history: the QUIET_S starts at the next choked sample."""
    seen: list[Any] = []

    def check() -> bool:
        st = handle.status()
        now = clock()
        got, rate = int(st.total_payload_download), int(st.download_payload_rate)
        if not choked():
            seen.clear()  # no peers, a mixed swarm or an unchoke: the quiet starts at the next choked sample
            return False
        if not seen or got != seen[1] or rate > seen[2]:
            seen[:] = [now, got, rate]
            return False
        seen[2] = rate
        return now - seen[0] >= QUIET_S

    return check


def test_nothing_arrives_waits_out_a_rate_tail_and_rejects_real_bytes() -> None:
    class Handle:
        def __init__(self, rows: list[tuple[float, int, int, bool]]) -> None:
            self.rows = iter(rows)

        def status(self) -> Any:
            self.at, got, rate, self.choked = next(self.rows)
            return type("St", (), {"total_payload_download": got, "download_payload_rate": rate})()

    def run(rows: list[tuple[float, int, int, bool]]) -> list[bool]:
        handle = Handle(rows)
        check = _nothing_arrives(handle, lambda: handle.choked, lambda: handle.at)
        return [check() for _ in rows]

    tail = 196608
    # The probe's shape: the warm's bytes reach the smoothed rate after the choke, the counter stands still.
    assert run([(0.0, tail, 0, True), (0.5, tail, 39321, True), (1.5, tail, 31456, True), (2.5, tail, 25164, True),
                (3.5, tail, 20131, True)]) == [False, False, False, True, True]
    # Real traffic: a counter that moves never passes, however low the rate reads.
    assert not any(run([(t / 2, tail + 16384 * t, 0, True) for t in range(12)]))
    # Bytes credited late: the counter froze, but the rate rises again, so the quiet restarts there.
    assert run([(0.0, tail, 100, True), (1.0, tail, 90, True), (1.9, tail, 5000, True), (3.0, tail, 4000, True),
                (3.8, tail, 3200, True), (4.0, tail, 3100, True)]) == [False, False, False, False, False, True]
    # A peer that unchokes us is no choked swarm, even with nothing sent yet. The quiet starts again at the next
    # choked sample (3.0), not at the unchoked one (2.0): 4.0 is one second, 5.0 is two.
    assert run([(0.0, tail, 0, True), (1.0, tail, 0, True), (2.0, tail, 0, False), (3.0, tail, 0, True),
                (3.8, tail, 0, True), (4.0, tail, 0, True), (5.0, tail, 0, True)]) == [False] * 6 + [True]
    # The first choked sample after an unchoke only starts the clock, however long the gap before it.
    assert run([(0.0, tail, 0, True), (2.0, tail, 0, False), (4.01, tail, 0, True), (6.0, tail, 0, True),
                (6.5, tail, 0, True)]) == [False, False, False, False, True]


def _counter_paused(polls: list[dict[str, Any]], i: int) -> bool:
    row = polls[i]
    return (i > 0 and row["payload"] == polls[i - 1]["payload"]
            and row["quiet"] > carry.CARRY_STALL and not row["carried"])


def _finish_sampled(polls: list[dict[str, Any]]) -> bool:
    # CI 5440 ended one poll after progress resumed. Preserve every original observation.
    # Only a measured pause at the boundary earns extra observations, never a low speed alone.
    n = len(polls)
    return n >= 18 or (n >= 16 and not any(_counter_paused(polls, i) for i in (n - 2, n - 1)))


POLL_S = 0.3  # the team sweep's 0.3 s polls (docs/GET-AND-PLAY.md "Riptide r5")
POLL_EARLY = 0.02  # each mark this far ahead, so the sleep's own lateness can't push the 2.7 s mark past it


def _poll_mark(k: int) -> float:
    """Seconds after the adopt when the healthy test's poll ``k`` starts. CI 5658: a skip under 250 ms paced by
    ``until``'s 0.1 s step polled every ~300.5 ms, so the drift put the 10th poll at 2705 ms, past the 2.7 s deadline,
    and the deadline was judged at the 9th (2404 ms). Marks on a fixed grid don't drift, and one lands just before
    2.7 s whatever ``info()`` costs: ``test_the_healthy_poll_grid_samples_the_deadline``."""
    return k * POLL_S - POLL_EARLY if k else 0.0


# The app weighs the uncarried readings of its last STEADY_SECONDS (``partial.steady_speed``). Pinned equal in
# test_the_window_rule_follows_measured_pauses_only, but the check below counts its own way: measured pauses only.
WINDOW_MS = 5000


def _counter_floor(row: dict[str, Any]) -> float:
    """The least the counter itself allows a poll to read, from the clusters its own carry rule judged (a live row's
    ``calls``, see ``_check_honest``): after the grace, the lowest of the last two spans and the whole run; during it,
    the counter's rate. A replayed CI row has no calls: its counter cleared the fresh bar, so no floor under it. A live
    swarm starved by the load sends under the bar after a pause (288300 B/s at load 12, solid tests rank 2), and the
    engine must read that, not the bar; ``_check_honest`` holds the reading to the counter exactly."""
    calls = row.get("calls")
    if not calls:
        return math.inf
    last = calls[-1]
    if last[0] == "reading":
        return last[2] if last[2] is not None else 1
    _, _rate, (clusters, seen), _out = last
    pts = _spec_sending(clusters, seen)
    if _spec_stalled(clusters, seen) or len(pts) < 3:
        return 1  # a stall is checked above; before three clusters the rule has no counter bound
    return int(min([*_spec_spans(pts)[-2:], *_spec_spans([pts[0], pts[-1]])]))


def _counter_proof_ms(polls: list[dict[str, Any]], fresh: float) -> float:
    """The first poll at which the counter the engine judged proves the swarm at the fresh bar by the rule's own spec
    (four sending clusters, ``_spec_rate``), or 0 when no row records it (a replayed CI row). Under load the swarm
    arrives in lumps with 1 s holes and that proof can land after 2.7 s (loaded run 16: 0.47, 1.89, 2.44, 2.95 s);
    the engine must then be fast at that very poll, not on a wall clock the swarm never met."""
    for row in polls:
        last = (row.get("calls") or [None])[-1]
        if last is None:
            continue
        clusters, seen = last[4] if last[0] == "reading" else last[2]
        got = _spec_rate(clusters, seen)
        if got is not None and got >= fresh:
            return row["ms"]
    return 0


SPEED_GRACE_S = 4.0  # carry.WARM_SPEED_GRACE, pinned here: a longer grace delays Get & play's fast tier


def _grace_end_ms(polls: list[dict[str, Any]]) -> float:
    """The first poll after the grace, by the engine's own clock (the ``seen`` of the counter it judged), or 0 when the
    carry was off by 2.7 s (the bar had its chance) or no row records it. During the grace ``carry.reading`` keeps the
    warm's peak, carried, while the counter sends under half of it (``_check_honest`` holds it to that), so a swarm
    starved into lumps can't be fast before the grace ends (batch 6 green-18, load ~30: lumps of 204 KB/s, carried
    to 3880 ms, fast at 4180 ms, the first poll past 4.0 s)."""
    if any(not p["carried"] for p in polls if p["ms"] <= 2700):
        return 0
    for row in polls:
        last = (row.get("calls") or [None])[-1]
        if last is not None and (last[4] if last[0] == "reading" else last[2])[1] >= SPEED_GRACE_S:
            return row["ms"]
    return 0


STALL_CAP_MS = 2000  # the most measured standstill a healthy run may excuse; past it the run is INCONCLUSIVE


def _stall(polls: list[dict[str, Any]], due: float) -> tuple[int, int] | None:
    """(the first measured-pause poll before ``due``, the first poll moving again after the last one), or None. None
    too when an uncarried sending poll came before the pause: the bar had its chance, so the pause excuses nothing
    (CI 5429: fast was possible at 1207 ms, before its 2415 ms pause)."""
    early = [i for i in range(len(polls)) if polls[i]["ms"] < due and _counter_paused(polls, i)]
    if not early or any(not p["carried"] and (p["dlspeed"] or 0) > 0 for p in polls[:early[0]]):
        return None
    return early[0], next((i for i in range(early[-1] + 1, len(polls)) if not _counter_paused(polls, i)), len(polls))


def _stalled_ms(polls: list[dict[str, Any]], due: float) -> float:
    """How long the counter stood still before ``due``: from the last sample that moved to the poll that moved again
    (the first paused poll's own quiet counts back to that sample). 0 without a measured pause."""
    got = _stall(polls, due)
    if got is None:
        return 0.0
    first, back = got
    end = polls[back]["ms"] if back < len(polls) else polls[-1]["ms"]
    return end - polls[first]["ms"] + polls[first]["quiet"] * 1000


def _pause_outvoted_ms(polls: list[dict[str, Any]], due: float) -> float:
    """The fast deadline after a measured pause (``_counter_paused``) before ``due``. The bar judges the upper median
    of the uncarried readings of the last WINDOW_MS, so a stall's honest zeros hold the app slow until as many sending
    polls follow them. That is the engine's own promise once the swarm moves again at poll R: fast at the poll where
    the sending polls of the window equal its paused ones, and never later than R + WINDOW_MS + one poll, when every
    zero has left the window. Loaded run 19 (#917 R1, load 36): the swarm stood still 1.05-2.57 s, three polls read 0,
    and the third sending poll after them (3280 ms) was the first the bar allowed. Poll counts move the deadline,
    never speeds, so a reading under the bar still fails the exact verdict and a swarm that stays slow fails the
    deadline. A pause after an uncarried sending poll moves nothing (``_stall``). ``_stalled_ms`` over STALL_CAP_MS is the caller's INCONCLUSIVE, not this function's to excuse."""
    got = _stall(polls, due)
    if got is None:
        return due
    back = got[1]
    if back >= len(polls):
        return due
    bound = polls[back]["ms"] + WINDOW_MS + POLL_S * 1000
    for i in range(back, len(polls)):
        window = [j for j in range(i + 1) if not polls[j]["carried"] and polls[j]["ms"] >= polls[i]["ms"] - WINDOW_MS]
        paused = sum(_counter_paused(polls, j) for j in window)
        sending = sum(1 for j in window if not _counter_paused(polls, j) and (polls[j]["dlspeed"] or 0) > 0)
        if sending >= paused:
            return max(due, min(polls[i]["ms"], bound))
    return max(due, bound)


def _check_healthy_polls(polls: list[dict[str, Any]], fast: list[bool], peak: float, film: float = 3.0) -> float:
    """A sending swarm is fast by 2.7 s, later only by ``_counter_proof_ms`` (or ``_grace_end_ms`` if sooner) and ``_pause_outvoted_ms``. A measured pause (``_counter_paused``) reads 0 and is not fast, and an
    uncarried 0 needs a counter quiet over CARRY_STALL. The first poll after a pause must read, uncarried, enough for a
    fresh fast verdict on the film (``peak / film`` bytes/s at FAST_SPEED_MARGIN), even if the app still waits: CI
    5624; or, when the counter itself sent less than that, at least the counter's floor (``_counter_floor``). These hold over the whole history, before the first fast poll too (#811 R1 B). From the first fast poll on,
    where the measured pauses strictly outnumber the other uncarried polls of the last WINDOW_MS it is not fast. Every
    poll's verdict is exactly the bar's on the engine's reading (``_reference_fast``): a swarm just under the keep bar
    leaves the fast tier, as it should (CI 5845), and the reading itself is held to the counter by ``_check_honest``.
    Each row's ``payload`` and ``quiet`` are the counter sample the engine itself judged (#811 R1 A). Returns the
    measured stall it excused (``_stalled_ms``), for the live test's STALL_CAP_MS."""
    fresh = peak / film * partial.FAST_SPEED_MARGIN
    first = next((i for i, f in enumerate(fast) if f), None)
    proved = max(2700, min([ms for ms in (_counter_proof_ms(polls, fresh), _grace_end_ms(polls)) if ms] or [0]))
    due = _pause_outvoted_ms(polls, proved)
    if due > 2700:
        print(f"fast due at {due} ms: the counter proved the fresh bar, the lawful carry's grace ended, or sending "
              "polls outvoted a measured pause, only then")
    assert first is not None and polls[first]["ms"] <= due, (
        f"a sending swarm is fast by 2.7 s (or once its counter proves the bar and outvotes its pauses, {due} ms): "
        f"{polls}")
    assert len(fast) == len(polls), f"one verdict per poll: {fast}"
    for i, row in enumerate(polls):
        # CI 5429: the counter sometimes stands still even with an unchoked peer. r5 deliberately
        # reports zero after 700 ms. A smoothed rate alone must never keep the fast opening then.
        if _counter_paused(polls, i):
            assert row["dlspeed"] == 0 and not fast[i], f"stalled counter must drop fast: {row}"
            continue
        if not row["carried"] and row["dlspeed"] == 0:
            assert row["quiet"] > carry.CARRY_STALL, f"a zero reading needs the counter quiet over CARRY_STALL: {row}"
        if _counter_paused(polls, i - 1):
            need = min(fresh, _counter_floor(row))
            assert (not row["carried"] and row["payload"] != polls[i - 1]["payload"] and row["dlspeed"] is not None
                    and row["dlspeed"] >= need), f"moving again must read fast enough at once (>= {need}): {row}"
        if i < first:
            continue
        window = [j for j in range(i + 1) if not polls[j]["carried"] and polls[j]["ms"] >= row["ms"] - WINDOW_MS]
        paused = sum(_counter_paused(polls, j) for j in window)
        if paused > len(window) - paused:
            assert not fast[i], f"measured pauses outnumber the window, yet fast at poll {i}: {row}"
    bar = _reference_fast([(p.get("t", 100 + p["ms"] / 1000), p["dlspeed"], bool(p["carried"])) for p in polls],
                          peak, film)
    wrong = [i for i, (f, b) in enumerate(zip(fast, bar, strict=True)) if f != b]
    assert not wrong, f"the fast verdict is not the bar's at polls {wrong}: app {fast}, bar {bar}: {polls}"
    return _stalled_ms(polls, proved)


CI5429_PEAK = 1231438


def _ci5429_polls() -> list[dict[str, Any]]:
    # CI 5429, second attempt. Recreate the plateau with a conservative last move at the 1509 ms poll.
    times = [0, 301, 603, 905, 1207, 1509, 1811, 2112, 2415, 2719, 3020, 3322, 3624, 3925, 4227, 4529]
    rates = [CI5429_PEAK] * 4 + [1365027] * 2 + [2857798] * 2 + [0, 0, 2857798] + [1547697] * 3 + [2569508] * 2
    payloads = [7471104, 8147334, 10244486, 10244486, 12183086] + [14027020] * 5 + [
        16303274, 16303274, 18400426, 18400426, 19876180, 22076396,
    ]
    polls = []
    last = 0
    for i, (ms, rate, total) in enumerate(zip(times, rates, payloads, strict=True)):
        if not i or total != payloads[i - 1]:
            last = ms
        polls.append({"ms": ms, "payload": total, "quiet": (ms - last) / 1000, "carried": i < 4, "dlspeed": rate})
    return polls


def test_healthy_poll_check_distinguishes_stalled_stats_from_a_lost_fast_tier(tmp_path: Path) -> None:
    polls = _ci5429_polls()
    fast = _fast_tier(tmp_path, "replay", [(100 + p["ms"] / 1000, p["dlspeed"], p["carried"]) for p in polls],
                      CI5429_PEAK)
    assert fast == [False] * 4 + [True] * 4 + [False] * 2 + [True] * 6
    _check_healthy_polls(polls, fast, CI5429_PEAK)
    for i in (6, 8, 10, 15):  # early dip, false fast during the pause, missed recovery, weak finish
        bad = fast.copy()
        bad[i] = not bad[i]
        with pytest.raises(AssertionError):
            _check_healthy_polls(polls, bad, CI5429_PEAK)
    with pytest.raises(AssertionError, match="a zero reading needs the counter quiet over CARRY_STALL"):
        _check_healthy_polls([dict(p, quiet=0.0) for p in polls], fast, CI5429_PEAK)
    with pytest.raises(AssertionError, match="2.7 s"):
        _check_healthy_polls(polls, [False] * 10 + [True] * 6, CI5429_PEAK)
    assert _pause_outvoted_ms(polls, 2700) == 2700 and _stalled_ms(polls, 2700) == 0  # its pause came after its chance


def test_a_late_pause_is_judged_on_the_engines_own_quiet(tmp_path: Path) -> None:
    # CI 5440 kept only the outer polls. At 4250 ms those prove 604 ms flat, not >700: an outside quiet beside the
    # engine's 0, which the rows from the engine's own sample (#811 R1 A) no longer have.
    times = [0, 325, 628, 930, 1232, 1534, 1836, 2137, 2439, 2741, 3043, 3345, 3646, 3948, 4250, 4552]
    rates = [1117231] * 5 + [1760820, 3974420, 4226521, 4226521] + [3108596] * 3 + [3736802] * 2 + [0, 3736802]
    totals = [6520409, 8145953, 10189537, 10189537, 12236222, 13982759, 13982759, 16280167,
              16280167, 17880270, 20190316, 20190316, 22107064, 22107064, 22107064, 26410504]
    polls = [dict(ms=t, payload=total, quiet=0.0, dlspeed=rate, carried=i < 5)
             for i, (t, total, rate) in enumerate(zip(times, totals, rates, strict=True))]
    polls[14]["quiet"] = 0.604
    fast = _fast_tier(tmp_path, "late", [(100 + p["ms"] / 1000, p["dlspeed"], p["carried"]) for p in polls], rates[0])
    assert fast == [False] * 5 + [True] * 9 + [False, True]
    assert not _finish_sampled(polls[:15]) and _finish_sampled(polls)
    with pytest.raises(AssertionError, match="a zero reading needs the counter quiet over CARRY_STALL"):
        _check_healthy_polls(polls, fast, rates[0])

    # Synthetic control with an independent engine tick at 3500 ms, between two outer reads.
    polls[14]["quiet"] = 0.750
    assert not _finish_sampled(polls)
    extra = dict(polls[-1], ms=4854, payload=27500000)
    assert _finish_sampled([*polls, extra])
    _check_healthy_polls([*polls, extra], [*fast, True], rates[0])
    with pytest.raises(AssertionError, match="not the bar's at polls \\[16\\]"):
        _check_healthy_polls([*polls, extra], [*fast, False], rates[0])
    # A stalled finish cannot extend the observation window indefinitely.
    stuck = dict(polls[14], ms=4552, quiet=1.052)
    tail = [*polls[:15], stuck, dict(stuck, ms=4854, quiet=1.354)]
    assert not _finish_sampled(tail)
    tail.append(dict(stuck, ms=5156, quiet=1.656))
    assert _finish_sampled(tail)
    # A stalled finish is honest (each 0 measured) and off the fast tier; it is the verdict that must match the bar.
    _check_healthy_polls(tail, [*fast[:14], False, False, False, False], rates[0])
    with pytest.raises(AssertionError, match="stalled counter must drop fast"):
        _check_healthy_polls(tail, [*fast[:14], False, False, False, True], rates[0])


# CI 5624 (fb65d1db, full tier under load): the healthy adopt's 16 polls, timing columns only. Each row: poll ms after
# the adopt, the counter's last move then (s after the adopt; the engine's own tick noted it), libtorrent's smoothed
# rate, and the dlspeed the engine reported. The grace was 1239420.
CI5624_GRACE = 1239420
CI5624_MOVES = [(0.0, 8147343), (0.579, 10244495), (0.991, 11577813), (3.017, 14252051), (3.559, 16332819),
                (3.974, 18295013), (4.494, 20212988)]  # (s, total_payload_download): the burst, then six clusters
CI5624_POLLS = [(0, 634596, 1239420), (300, 634596, 1239420), (602, 634596, 1239420), (904, 634596, 1239420),
                (1205, 1300185, 1300185), (1506, 1300185, 1300185), (1807, 1300185, 1300185),
                (2110, 1312466, 1312466), (2412, 1312466, 1312466), (2715, 1312466, 1312466),
                (3017, 1265921, 1265921), (3320, 1265921, 1319754), (3622, 1265921, 1319754),
                (3926, 1265921, 1319754), (4228, 1782418, 2300479), (4533, 1782418, 2300479)]


def _after_grace_before_the_fix(rate: int, ticks: carry.Ticks) -> int:
    """``carry.after_grace`` as on fb65d1db: libtorrent's rate as-is before three sending clusters, stalled or not."""
    pts = ticks.sending()
    if len(pts) < 3:
        return rate
    spans = carry._spans(pts)[-2:]
    hi = 0.0 if ticks.stalled() else max(spans)
    lo = min([*spans, carry._span(pts[0], pts[-1])])
    return int(min(max(rate, lo), hi))


def _ci5624_replay(after_grace: Any = carry.after_grace,
                   moves_seen: list[tuple[float, int]] = CI5624_MOVES) -> list[dict[str, Any]]:
    """The 5624 polls through ``Engine.info()``'s carry path (engine.py, needs libtorrent, so mirrored here): each poll
    notes the counter, then during the grace ``carry.reading``; on the poll where libtorrent's own rate reaches the
    grace, the grace is cleared and ``after_grace`` applies on that same poll, with no ``reading``; after it,
    ``after_grace`` until CARRY_TRACK. The counter since the adopt is the payload past the adopt's burst. ``moves_seen``
    swaps in another counter history under the same polls."""
    base = moves_seen[0][1] - 1
    ticks = carry.Ticks()
    grace, until_at = CI5624_GRACE, carry.WARM_SPEED_GRACE
    out: list[dict[str, Any]] = []
    for ms, rate, _seen in CI5624_POLLS:
        t = ms / 1000
        moves = [m for m in moves_seen if m[0] <= t]
        for at, total in moves:  # the engine's 0.1 s tick saw each move when it landed
            ticks.note(at, total - base)
        ticks.note(t, moves[-1][1] - base)
        sent = ticks.rate()
        dlspeed, carried = rate, False
        if until_at > 0:
            if t >= until_at or rate >= grace:
                grace, until_at = 0, 0.0
            else:
                dlspeed, carried = carry.reading(grace, rate, sent, False)
        if not carried and (until_at <= 0 or dlspeed >= grace or t >= until_at) and t < carry.CARRY_TRACK:
            dlspeed = after_grace(dlspeed, ticks)
        out.append({"ms": ms, "payload": moves[-1][1], "quiet": round(t - moves[-1][0], 3), "dlspeed": dlspeed,
                    "carried": carried})
    return out


def _ci5624_fast(tmp_path: Path, tag: str, polls: list[dict[str, Any]]) -> list[bool]:
    return _fast_tier(tmp_path, tag, [(100 + p["ms"] / 1000, p["dlspeed"], p["carried"]) for p in polls], CI5624_GRACE)


def test_a_stall_after_an_early_grace_crossover_reads_zero_and_the_fast_tier_follows_the_window(
        tmp_path: Path) -> None:
    """CI 5624 (docs/CI.md "Day 45 · A stall before three sending clusters"): libtorrent's smoothed rate reached the
    grace at 1205 ms, with two sending clusters, so the engine cleared the grace and ``after_grace`` returned that rate
    as-is (it needed three sending clusters for its bounds). The counter then stood still for 1.5 s (polls 1807-2715)
    while the lagging rate kept reading fast; ``ticks.stalled()`` only zeroed it from three sending clusters on. The
    stall now reads 0 before three too. At 3017 ms the counter moves and the engine reads, uncarried, enough for a
    fresh fast verdict at once; the app stays off on that poll (four measured pauses against three other readings in
    its 5 s window) and is fast from the even split at 3320 ms on."""
    old = _ci5624_replay(_after_grace_before_the_fix)
    # The replay is the CI run up to the first poll after the stall. Later polls are clamped by spans timed from each
    # cluster's start, which the log does not carry (it has each cluster's last move), so only their tier is checked.
    assert [p["dlspeed"] for p in old[:11]] == [seen for _ms, _rate, seen in CI5624_POLLS[:11]], "the replay is 5624"
    assert [p["carried"] for p in old] == [True] * 4 + [False] * 12
    with pytest.raises(AssertionError, match="stalled counter must drop fast"):
        _check_healthy_polls(old, _ci5624_fast(tmp_path, "old", old), CI5624_GRACE)

    new = _ci5624_replay()
    stalled = {1807, 2110, 2412, 2715}
    for p, o in zip(new, old, strict=True):
        assert p["dlspeed"] == (0 if p["ms"] in stalled else o["dlspeed"]), f"only the stall changes: {p} {o}"
    assert [p["ms"] for i, p in enumerate(new) if _counter_paused(new, i)] == sorted(stalled)
    moving = new[10]
    assert moving["ms"] == 3017 and moving["carried"] is False and moving["payload"] != new[9]["payload"]
    assert moving["dlspeed"] >= CI5624_GRACE / 3 * partial.FAST_SPEED_MARGIN, "moving again reads fresh-fast at once"
    fast = _ci5624_fast(tmp_path, "new", new)
    assert fast == [False] * 4 + [True] * 2 + [False] * 5 + [True] * 5, "fast at the crossover, off through 3017, back"
    _check_healthy_polls(new, fast, CI5624_GRACE)

    # The check is two-sided at 3017 and 3320, and the moving poll must carry the recovery itself.
    for i, why in ((10, "measured pauses outnumber"), (11, r"not the bar's at polls \[11\]")):
        bad = fast.copy()
        bad[i] = not bad[i]
        with pytest.raises(AssertionError, match=why):
            _check_healthy_polls(new, bad, CI5624_GRACE)
    for change in ({"dlspeed": None}, {"dlspeed": int(CI5624_GRACE / 3 * partial.FAST_SPEED_MARGIN) - 1},
                   {"carried": True}, {"payload": new[9]["payload"]}):
        bad_polls = [*new[:10], dict(new[10], **change), *new[11:]]
        with pytest.raises(AssertionError, match="moving again must read fast enough"):
            _check_healthy_polls(bad_polls, fast, CI5624_GRACE)
    # Only a measured pause counts: zeros with a counter quiet for exactly CARRY_STALL (or less) are not one.
    unmeasured = [dict(p, quiet=carry.CARRY_STALL) if p["ms"] in stalled else p for p in new]
    assert not any(_counter_paused(unmeasured, i) for i in range(len(unmeasured)))
    with pytest.raises(AssertionError, match="a zero reading needs the counter quiet over CARRY_STALL"):
        _check_healthy_polls(unmeasured, fast, CI5624_GRACE)


# #811 R1 B: the 5624 polls over a counter that pauses across the grace crossover (the burst, one move at 0.45 s, then
# still until 1.4 s), then sends every 0.3 s. The 1205 ms poll, the first uncarried one, is a measured pause.
EARLY_PAUSE_MOVES = [(0.0, 8147343), (0.45, 10244495), *((1.4 + 0.3 * k, 11577813 + 1_000_000 * k) for k in range(11))]


def test_a_pause_and_its_recovery_before_the_first_fast_poll_are_checked(tmp_path: Path) -> None:
    """#811 R1 B: the stall and first-moving rules hold over the whole history, not only from the first fast poll.
    The engine reads the early pause as 0 and the move at 1506 ms fresh-fast; the app is fast from 1506 ms on. Two
    mutants of the engine's reading at the fresh threshold 1032850 (CI5624_GRACE / 3 * FAST_SPEED_MARGIN) passed the
    check while it started at the first fast poll: 200000 on the pause (first fast still 1506 ms) and 200000 on the
    recovery (first fast 2110 ms). Both fail now."""
    polls = _ci5624_replay(moves_seen=EARLY_PAUSE_MOVES)
    assert [i for i in range(len(polls)) if _counter_paused(polls, i)] == [4], "one measured pause, at 1205 ms"
    assert polls[4]["ms"] == 1205 and polls[4]["dlspeed"] == 0 and polls[5]["dlspeed"] == 1300185
    assert [p["carried"] for p in polls] == [True] * 4 + [False] * 12
    fast = _ci5624_fast(tmp_path, "early", polls)
    assert fast == [False] * 5 + [True] * 11
    _check_healthy_polls(polls, fast, CI5624_GRACE)
    assert int(CI5624_GRACE / 3 * partial.FAST_SPEED_MARGIN) == 1032850
    for i, first_ms, why in ((4, 1506, "stalled counter must drop fast"),
                             (5, 2110, r"moving again must read fast enough at once \(>= 1032850")):
        bad = [dict(p, dlspeed=200_000) if j == i else p for j, p in enumerate(polls)]
        bad_fast = _ci5624_fast(tmp_path, f"early{i}", bad)
        assert bad[bad_fast.index(True)]["ms"] == first_ms, "the mutant's first fast poll comes after it"
        with pytest.raises(AssertionError, match=why):
            _check_healthy_polls(bad, bad_fast, CI5624_GRACE)


def _split_read(polls: list[dict[str, Any]], i: int) -> list[dict[str, Any]]:
    """#811 R1 A: poll ``i`` as a ``status()`` read taken just before ``Engine.info()`` records it when the counter
    moves between the two: the previous counter, with the engine's own quiet and reading."""
    return [dict(p, payload=polls[i - 1]["payload"]) if j == i else p for j, p in enumerate(polls)]


def test_a_counter_read_apart_from_the_engines_own_sample_fails_a_healthy_recovery(tmp_path: Path) -> None:
    """#811 R1 A, split-read control: the healthy test once read ``status()`` before ``info()`` took its own. A
    movement between them kept the old counter in the row beside the engine's fresh reading, and the recovery check
    failed a healthy swarm: 5624's 3017 ms poll (11577813 read, 14252051 judged, 1265921 reported) and 5429's
    3020 ms poll (14027020 read, 16303274). The rows from the engine's own sample pass."""
    new = _ci5624_replay()
    assert (new[10]["ms"], new[9]["payload"], new[10]["payload"], new[10]["dlspeed"]) == (
        3017, 11577813, 14252051, 1265921)
    fast = _ci5624_fast(tmp_path, "split", new)
    _check_healthy_polls(new, fast, CI5624_GRACE)
    with pytest.raises(AssertionError, match="moving again must read fast enough"):
        _check_healthy_polls(_split_read(new, 10), fast, CI5624_GRACE)
    old = _ci5429_polls()
    old_fast = _fast_tier(tmp_path, "split5429", [(100 + p["ms"] / 1000, p["dlspeed"], p["carried"]) for p in old],
                          CI5429_PEAK)
    _check_healthy_polls(old, old_fast, CI5429_PEAK)
    assert (old[10]["ms"], old[9]["payload"], old[10]["payload"]) == (3020, 14027020, 16303274)
    assert _counter_paused(old, 9)
    with pytest.raises(AssertionError, match="moving again must read fast enough"):
        _check_healthy_polls(_split_read(old, 10), old_fast, CI5429_PEAK)


# Solid tests rank 2, loaded run 15 of 20 (load 12): the counter quiet 0.91 s, then 262242 B in that time. Clusters
# (start s, counter, last move s) as ``carry.after_grace`` judged them at 3.602 s; libtorrent's rate was 1738962.
LOADED_CLUSTERS = [[0.0029562850249931216, 1738559, 0.021582560002570972], [0.5079337340139318, 3819327, 0.601670414005639],
                   *([t, n, t] for t, n in ((1.0178259670210537, 5784883), (1.5016765900072642, 7858398),
                                            (2.0298161820101086, 9828111), (2.5350854959979188, 9962844),
                                            (3.4446998799976427, 10225086)))]
LOADED_SEEN = 3.602058135002153


LUMPY_CLUSTERS = [[0.022070184990298003, 1737038, 0.022070184990298003],
                  [0.46643070998834446, 3321714, 0.5705503420031164], [1.8928763849835377, 5735154, 1.8928763849835377],
                  [2.436991480004508, 7824747, 2.436991480004508], [2.9454272360017058, 9938705, 2.9454272360017058]]


def test_a_lumpy_loaded_swarm_is_due_fast_when_its_counter_proves_the_bar() -> None:
    """Loaded run 16 (load 31.7): the swarm sent in lumps with a 1.3 s hole, so the counter had its fourth sending
    cluster only at 2.95 s. The fast deadline is then the poll that proves the bar, not 2.7 s; a replayed row without
    the engine's clusters keeps 2.7 s, and a counter under the bar never moves the deadline."""
    peak = 1263463
    fresh = peak / 3 * partial.FAST_SPEED_MARGIN

    def row(ms: int, n: int, seen: float) -> dict[str, Any]:
        return {"ms": ms, "calls": [("reading", 0, None, False, (LUMPY_CLUSTERS[:n], seen), (peak, True))]}

    polls = [row(2407, 4, 2.4376), row(2980, 5, 3.002117152005667), row(3283, 5, 3.3)]
    assert _counter_proof_ms(polls, fresh) == 3283
    assert _counter_proof_ms(polls[:2], fresh) == 0  # three sending clusters prove nothing yet
    assert _counter_proof_ms(polls, 10 * fresh) == 0  # a swarm under the bar keeps the 2.7 s deadline
    assert _counter_proof_ms([{"ms": 3283}], fresh) == 0


def test_a_carry_held_lawfully_through_the_grace_moves_the_fast_deadline_to_the_grace_end() -> None:
    """Batch 6 green-18 (#917 R2, load ~30): the starved swarm sent lumps of about 204 KB/s, under half the warm's
    peak, so ``carry.reading`` kept the peak carried until the 4.0 s grace ended; the first poll past it read the
    counter (1431367, bounded) and went fast at 4180 ms. Fast is due then, never later; an uncarried poll by 2.7 s
    keeps 2.7 s, and the grace is the product's."""
    assert carry.WARM_SPEED_GRACE == SPEED_GRACE_S

    def row(ms: int, seen: float, carried: bool = True) -> dict[str, Any]:
        return {"ms": ms, "carried": carried, "calls": [("reading", 0, None, False, ([], seen), (1, carried))]}

    polls = [row(ms, 0.02 + ms / 1000) for ms in range(0, 4000, 300)] + [row(4200, 4.205, False), row(4500, 4.5, False)]
    assert _grace_end_ms(polls) == 4200
    assert _grace_end_ms([dict(p, carried=p["ms"] != 2700) for p in polls]) == 0  # uncarried by 2.7 s: no excuse
    assert _grace_end_ms(polls[:13]) == 0  # never past the grace: the deadline stays 2.7 s
    peak = 1150480
    run = [dict(p, t=100 + p["ms"] / 1000, quiet=0.0, payload=MiB * (1 + i),
                dlspeed=peak if p["carried"] else 1431367) for i, p in enumerate(polls)]
    fast = [not p["carried"] for p in run]
    stalled = _check_healthy_polls(run, fast, peak)
    assert stalled == 0
    with pytest.raises(AssertionError, match="fast by 2.7 s"):  # a carry held one poll past the grace
        _check_healthy_polls(run, [False] * 14 + [False, True], peak)


RUN19 = [  # loaded run 19 (#917 R1, load 36): ms, quiet, payload, dlspeed, carried
    (0, 0.0, 1654784, 1124775, True), (280, 0.173, 1728591, 1124775, True), (580, 0.0, 3716475, 1124775, True),
    (880, 0.3, 3716475, 1124775, True), (1180, 0.155, 4619077, 1124775, True), (1480, 0.455, 4619077, 1124775, True),
    (1780, 0.755, 4619077, 0, False), (2080, 1.055, 4619077, 0, False), (2380, 1.355, 4619077, 0, False),
    (2680, 0.138, 5606888, 1211754, False), (2980, 0.0, 5652046, 1211754, False), (3280, 0.218, 7872285, 1211754, False),
    (3580, 0.012, 9717362, 1817692, False)]
_R19 = [[0.027084115019533783, 1728591, 0.1346444709924981], [0.5417308740434237, 3716475, 0.6065920230466872],
        [1.0515822930028662, 4619077, 1.0515822930028662], [2.569722812040709, 5606888, 2.569722812040709]]
RUN19_TICKS = {  # ms: the rate and the counter's clusters after_grace judged at that poll (from the run's calls)
    1780: (1259863, _R19[:3], 1.8065859930356964), 2080: (1259863, _R19[:3], 2.1065820319927298),
    2380: (1259863, _R19[:3], 2.4065952080418356), 2680: (1211754, _R19, 2.7075802990002558),
    2980: (1211754, [*_R19, [3.0067203520447947, 5652046, 3.0067203520447947]], 3.0067203520447947),
    3280: (1211754, [*_R19, [3.0067203520447947, 7872285, 3.0887411900330335]], 3.306620779039804),
    3580: (1817692, [*_R19, [3.0067203520447947, 7872285, 3.0887411900330335],
                     [3.594234762014821, 9717362, 3.594234762014821]], 3.606590646028053)}


def test_a_measured_pause_moves_the_fast_deadline_only_as_far_as_the_engines_rule_promises() -> None:
    """Run 19's swarm stood still 1.05-2.57 s; its three honest zeros held the bar's median slow until the third
    sending poll, 3280 ms. That is the deadline, not 2.7 s, and it can never pass R + WINDOW_MS + one poll after the
    swarm moves again at R. The readings are replayed through the engine's real ``carry.after_grace``. Mutants: an
    engine that stays slow for good after a stall, and one reading under the bar at 3280 ms, both go red. A stall over
    STALL_CAP_MS is reported for INCONCLUSIVE, and a run without the pause keeps 2.7 s."""
    peak = 1124775

    def replay(judge: Any, rows: list[tuple[int, float, int, int, bool]] = RUN19) -> list[dict[str, Any]]:
        out = []
        for ms, q, pay, d, c in rows:
            if ms in RUN19_TICKS:
                rate, clusters, seen = RUN19_TICKS[ms]
                d = judge(rate, carry.Ticks(clusters=[list(x) for x in clusters], seen=seen))
            out.append({"ms": ms, "t": 100 + ms / 1000, "quiet": q, "payload": pay, "dlspeed": d, "carried": c,
                        "calls": []})
        return out

    def bar(p: list[dict[str, Any]]) -> list[bool]:
        return _reference_fast([(r["t"], r["dlspeed"], r["carried"]) for r in p], peak)

    run = replay(carry.after_grace)
    assert [r["dlspeed"] for r in run] == [r[3] for r in RUN19], "the engine's rule reproduces the run"
    fast = bar(run)
    assert fast.index(True) == 11 and run[11]["ms"] == 3280
    assert _pause_outvoted_ms(run, 2700) == 3280
    assert _check_healthy_polls(run, fast, peak) == 2680 - 1780 + 755 <= STALL_CAP_MS

    stalled: list[bool] = []

    def sticky(rate: float, ticks: carry.Ticks) -> int:
        """Mutant: once it has read a stall it stays under the fast bar for good."""
        got = carry.after_grace(rate, ticks)
        stalled.append(stalled[-1] if stalled else False or got == 0)
        stalled[-1] = stalled[-1] or got == 0
        return min(got, 600000) if stalled[-1] else got

    slow_for_good = replay(sticky)
    with pytest.raises(AssertionError, match="fast by 2.7 s|moving again"):
        _check_healthy_polls(slow_for_good, bar(slow_for_good), peak)
    slow = replay(lambda r, t: 900000 if t.seen > 3.2 and t.seen < 3.4 else carry.after_grace(r, t))
    with pytest.raises(AssertionError, match="fast by 2.7 s"):
        _check_healthy_polls(slow, bar(slow), peak)

    # The fixed bound: zeros that keep the median down past R + WINDOW_MS + one poll can't stretch the deadline.
    long = [dict(run[0], ms=0, carried=True, dlspeed=500)] + [
        dict(run[0], ms=100 + k * 300, quiet=0.8 + k * 0.3, carried=False, dlspeed=0) for k in range(20)] + [
        dict(run[0], ms=6100 + k * 300, payload=run[0]["payload"] + k + 1, quiet=0.1, carried=False,
             dlspeed=1211754) for k in range(25)]
    assert _pause_outvoted_ms(long, 2700) == 8500  # 9 sending polls of the window outvote its 8 zeros
    sparse = long[:22] + [dict(long[22], ms=12000)]  # moving again at 6100, the next poll only at 12000
    assert _pause_outvoted_ms(sparse, 2700) == 6100 + WINDOW_MS + 300  # never past R + WINDOW_MS + one poll
    assert _stalled_ms(long, 2700) > STALL_CAP_MS

    moving = [dict(r, quiet=0.1, payload=1000000 * k, dlspeed=r["dlspeed"] or 1211754) for k, r in enumerate(run)]
    assert _pause_outvoted_ms(moving, 2700) == 2700 and _stalled_ms(moving, 2700) == 0


def test_a_swarm_slowed_by_the_load_is_read_at_the_counters_own_speed_after_a_pause() -> None:
    """The first poll after a pause reads fresh-fast only if the counter sent that fast. In loaded run 15 the swarm
    sent 266655 and then 288300 B/s over its last two spans, under the fresh bar 893567 (peak 1072281); the engine read
    288300, exactly ``after_grace`` on those clusters. The check holds it to the counter's floor, 266655, instead."""
    peak, seen = 1072281, LOADED_SEEN
    out = carry.after_grace(1738962, carry.Ticks(clusters=[list(c) for c in LOADED_CLUSTERS], seen=seen))
    assert out == 288300
    call = ("after_grace", 1738962, ([list(c) for c in LOADED_CLUSTERS], seen), out)
    row = {"ms": 3580, "t": 103.58, "quiet": 0.157, "payload": 10225086, "dlspeed": out, "carried": False,
           "calls": [call]}
    assert _check_honest(row, peak) == "bounded"
    assert _counter_floor(row) == 266655 < peak / 3 * partial.FAST_SPEED_MARGIN
    assert _counter_floor({k: v for k, v in row.items() if k != "calls"}) == math.inf, "a replay keeps the fresh bar"
    before = [dict(row, ms=ms, t=100 + ms / 1000, quiet=q, payload=9962844, dlspeed=d, calls=[])
              for ms, q, d in ((2700, 0.165, 266655), (3280, 0.745, 0))]
    paused = [*before, row]
    assert _counter_paused(paused, 1) and not _counter_paused(paused, 2)
    low = [*before, dict(row, dlspeed=266654, calls=[(*call[:3], 266654)])]
    with pytest.raises(AssertionError, match=r"moving again must read fast enough at once \(>= 266655\)"):
        _check_healthy_polls(low, [True, False, False], peak)


def test_the_healthy_poll_grid_samples_the_deadline() -> None:
    """CI 5658: the old pacing's 10th poll came at 2705 ms. The marks don't drift and one sits ``POLL_EARLY`` before
    the 2.7 s deadline ``_check_healthy_polls`` judges, never after it."""
    marks = [round(_poll_mark(k) * 1000) for k in range(18)]
    assert marks[:11] == [0, 280, 580, 880, 1180, 1480, 1780, 2080, 2380, 2680, 2980]
    assert marks[-1] == 5080


def test_the_window_rule_follows_measured_pauses_only(tmp_path: Path) -> None:
    """The window rule is the app's 5 s of uncarried readings, counted from measured pauses only. What the app does
    with a stall-only history, or one smoothed reading after a stall followed by slow ones: no fast verdict. The check
    holds the verdict to the bar either way (a stall-only history still fails the 2.7 s rule)."""
    assert partial.STEADY_SECONDS * 1000 == WINDOW_MS
    # The 2.7 s startup deadline is unchanged: the 5624 polls shifted so the first fast lands on 2700 ms, then 2701.
    new = _ci5624_replay()
    fast = _ci5624_fast(tmp_path, "edge", new)
    _check_healthy_polls([dict(p, ms=p["ms"] + 1495) for p in new], fast, CI5624_GRACE)
    with pytest.raises(AssertionError, match="2.7 s"):
        _check_healthy_polls([dict(p, ms=p["ms"] + 1496) for p in new], fast, CI5624_GRACE)

    # A stall-only history after the grace: the counter never sent after the adopt's burst, every uncarried poll reads 0.
    stall = [*new[:4], *(dict(p, payload=new[3]["payload"], dlspeed=0) for p in new[4:])]
    stall_fast = _ci5624_fast(tmp_path, "stall", stall)
    assert not any(stall_fast), "a stall-only history is never fast"
    with pytest.raises(AssertionError, match="2.7 s"):
        _check_healthy_polls(stall, stall_fast, CI5624_GRACE)

    # One smoothed reading after the stall (the counter moved a little), then slow readings: no false fast.
    slow = 200_000
    blip = [*new[:11], *(dict(p, dlspeed=slow) for p in new[11:])]
    blip_fast = _ci5624_fast(tmp_path, "blip", blip)
    assert blip_fast == [False] * 4 + [True] * 2 + [False] * 10, "no fast verdict from one reading after a stall"
    _check_healthy_polls(blip, blip_fast, CI5624_GRACE)
    with pytest.raises(AssertionError, match=r"not the bar's at polls \[12\]"):
        _check_healthy_polls(blip, [*blip_fast[:12], True, *blip_fast[13:]], CI5624_GRACE)


# CI 5845 (log 7500, a head with every neon fix): the healthy adopt's 18 polls. Each row: poll ms, the engine's quiet
# (s), its dlspeed, carried, and the counter since the adopt plus the adopt's payload. The grace was 1221289.
CI5845_GRACE = 1221289
CI5845_POLLS = [
    (0, 0.0, 1221289, True, 1244761), (283, 0.0, 1221289, True, 1740433), (580, 0.0067, 1221289, True, 3837585),
    (880, 0.3071, 1221289, True, 3837585), (1180, 0.1975, 1578347, False, 5798153),
    (1480, 0.0, 1578347, False, 7897269), (1780, 0.2997, 2806065, False, 7897269),
    (2082, 0.0875, 2806065, False, 9204789), (2380, 0.3845, 2536247, False, 9204789),
    (2680, 0.1700, 1813812, False, 9339615), (2980, 0.4707, 1813812, False, 9339615),
    (3280, 0.7700, 0, False, 9339615), (3582, 0.0519, 1741126, False, 10121238),
    (3880, 0.3500, 766214, False, 10121238), (4185, 0.6552, 766214, False, 10121238),
    (4480, 0.9499, 0, False, 10121238), (4780, 0.2162, 1553464, False, 13914601), (5080, 0.0, 2023652, False, 14006744),
]


def test_a_swarm_under_the_keep_bar_leaves_the_fast_tier(tmp_path: Path) -> None:
    """CI 5845, the one neon red on a head with every fix (solid tests rank 2, docs/SOLID-TESTS.md): the old check
    wanted fast at every poll from the first fast one on, unless measured pauses outnumbered the window. At 3880 ms
    the engine read 766214, the window's upper median of uncarried readings was higher, but the newest reading caps
    the judged speed and 766214 is under the keep bar (2x the film's 407096 B/s = 814192): the app was right to
    leave the fast tier, and the old check failed it ("sending swarm lost fast at poll 13"). The verdict is now held
    to the bar exactly, so this run passes and every flipped verdict fails."""
    polls = [{"ms": ms, "quiet": quiet, "dlspeed": dlspeed, "carried": carried, "payload": payload}
             for ms, quiet, dlspeed, carried, payload in CI5845_POLLS]
    fast = _fast_tier(tmp_path, "5845", [(100 + p["ms"] / 1000, p["dlspeed"], p["carried"]) for p in polls],
                      CI5845_GRACE)
    assert polls[13]["dlspeed"] < 2 * int(CI5845_GRACE * 8 / 3) / 8 < polls[12]["dlspeed"], "under the keep bar"
    assert fast[12] and not fast[13], "the app leaves the fast tier on the slow reading"
    _check_healthy_polls(polls, fast, CI5845_GRACE)
    for i in range(len(fast)):
        bad = [*fast[:i], not fast[i], *fast[i + 1:]]
        with pytest.raises(AssertionError):
            _check_healthy_polls(polls, bad, CI5845_GRACE)


def test_after_grace_reads_a_stall_before_three_sending_clusters() -> None:
    """The stall rule (strictly over CARRY_STALL) now comes before the three-cluster bounds; the rest stays: no counter
    evidence or a counter not yet stalled keeps libtorrent's rate as-is, and three or more clusters keep the bounds."""
    def ticks(clusters: list[tuple[float, int]], seen: float) -> carry.Ticks:
        return carry.Ticks(clusters=[[at, got, at] for at, got in clusters], seen=seen)

    rate = 1_300_000
    assert carry.after_grace(rate, carry.Ticks(seen=5.0)) == rate, "no counter evidence: never a stall"
    two = [(0.0, 1), (0.5, 2_000_000), (1.0, 3_500_000)]  # the burst, then two sending clusters
    assert carry.after_grace(rate, ticks(two, 1.0 + 0.5)) == rate, "not yet stalled"
    assert carry.after_grace(rate, ticks(two, 1.0 + carry.CARRY_STALL)) == rate, "exactly CARRY_STALL is not a stall"
    assert carry.after_grace(rate, ticks(two, 1.0 + 0.8)) == 0, "a stall before three sending clusters"
    assert carry.after_grace(rate, ticks(two[:1], 0.0 + 0.8)) == 0, "a burst then nothing is a stall too"
    three = [*two, (1.5, 4_750_000)]  # spans 3.0 and 2.5 MB/s, whole run 2.75 MB/s
    assert carry.after_grace(2_750_000, ticks(three, 1.75)) == 2_750_000, "inside the bounds: libtorrent's rate"
    assert carry.after_grace(10**8, ticks(three, 1.75)) == 3_000_000, "the highest of the last two spans"
    assert carry.after_grace(1, ticks(three, 1.75)) == 2_500_000, "the lowest of the last two spans and the run"
    assert carry.after_grace(rate, ticks(three, 1.5 + 0.8)) == 0, "a stall from three on, as before"


# Solid tests rank 2 (docs/SOLID-TESTS.md): the counter rule of opening_engine/carry.py restated with its literal
# constants, so a reading the engine reports is checked against the clusters it judged, not against itself.
def _spec_sending(clusters: list[list[float]], seen: float) -> list[list[float]]:
    cs = clusters[1:] if clusters and clusters[0][0] < 0.25 else clusters  # the adopt's burst
    return cs[:-1] if cs and seen - cs[-1][0] < 0.1 else cs  # a cluster still arriving


def _spec_spans(pts: list[list[float]]) -> list[float]:
    return [(b[1] - a[1]) / max(b[0] - a[0], 1e-3) for a, b in pairwise(pts)]


def _spec_stalled(clusters: list[list[float]], seen: float) -> bool:
    return bool(clusters) and seen - clusters[-1][2] > 0.7


def _spec_rate(clusters: list[list[float]], seen: float) -> float | None:
    pts = _spec_sending(clusters, seen)
    if len(pts) < 4:
        return None
    return 0.0 if _spec_stalled(clusters, seen) else min([*_spec_spans(pts)[-3:], _spec_spans([pts[0], pts[-1]])[0]])


def _check_honest(row: dict[str, Any], peak: int) -> str:
    """The poll's reading is the counter's, within the rule's own bounds (solid tests rank 2, the lead's design):

    - ``carry.reading`` got ``rate()`` of the clusters noted at that read; it carries the peak only while every peer
      chokes us, no rate is known or the swarm sends under half the peak; otherwise it reports libtorrent's rate at
      or over the peak, the peak for a counter rate of 0.8-1x of it or more, or that rate. So an uncarried reading
      during the grace is within [min(sent, peak), sent / 0.8]: at most 25 % over the counter, never under it.
    - ``carry.after_grace`` reads 0 on a stall; with three sending clusters it is libtorrent's rate kept within
      [lowest of the last two spans and the whole run, highest of the last two spans] of the clusters it judged.
      Before three it has no bound (libtorrent's rate as-is): such a poll returns "unbounded", for the record.
    - The poll reports what the last of them answered.

    Returns "reading", "bounded" or "unbounded" (the poll's last carry function)."""
    calls = row["calls"]
    assert calls, f"every poll goes through a counter rule: {row}"
    kind = "reading"
    for call in calls:
        if call[0] == "reading":
            _, rate, sent, all_choked, (clusters, seen), (out, carried) = call
            want = _spec_rate(clusters, seen)
            assert sent == (None if want is None else pytest.approx(want, rel=1e-9)), f"sent is the clusters' rate: {row}"
            if rate >= peak:
                assert (out, carried) == (rate, False), f"libtorrent's own rate over the peak is current: {row}"
            elif carried:
                assert out == peak and (all_choked or sent is None or sent < peak * 0.5), f"carried without cause: {row}"
            else:
                assert sent is not None and sent >= peak * 0.5 and not all_choked, f"current without a counter: {row}"
                assert min(sent, peak) - 1 <= out <= sent / 0.8, f"the reading is not the counter's: {row}"
                assert out == (peak if sent >= peak * 0.8 else int(sent)), f"the reading rule: {row}"
        else:
            _, rate, (clusters, seen), out = call
            pts = _spec_sending(clusters, seen)
            if _spec_stalled(clusters, seen):
                assert out == 0, f"a stalled counter reads 0 after the grace: {row}"
                kind = "bounded"
            elif len(pts) < 3:
                assert out == rate, f"before three sending clusters, libtorrent's rate: {row}"
                kind = "unbounded"
            else:
                spans = _spec_spans(pts)[-2:]
                lo, hi = min([*spans, *_spec_spans([pts[0], pts[-1]])]), max(spans)
                assert int(lo) <= out <= hi and out == int(min(max(rate, lo), hi)), (
                    f"after the grace the reading is held to the counter's spans [{lo:.0f}, {hi:.0f}]: {row}")
                kind = "bounded"
    last = calls[-1]
    answer = (last[-1][0], last[-1][1]) if last[0] == "reading" else (last[-1], False)
    assert (row["dlspeed"], bool(row["carried"])) == answer, f"the poll reports the last rule's answer: {row}"
    return kind if last[0] == "after_grace" else "reading"


class _JudgedTicks(carry.Ticks):
    """#811 R1 A: ``entry.warm_ticks`` that keeps, for the polling thread only, the counter sample ``Engine.info()``
    itself judged: ``(payload since the adopt, quiet s)`` at its own ``note`` (under ``entry.lock``, with its own
    ``status()``) and again at ``carry.after_grace``, if the engine's tick noted a move in between. The engine's tick
    thread notes it too; those are not the poll's sample."""

    def __init__(self, ticks: carry.Ticks, owner: int) -> None:
        super().__init__(clusters=ticks.clusters, seen=ticks.seen)
        self.owner = owner
        self.judged: tuple[int, float] | None = None
        # Solid tests rank 2: what the poll's own info() saw, for ``_check_honest``. ``noted`` is the clusters at its
        # note (``carry.reading`` judges ``rate()`` of those), ``taken`` the ones ``carry.after_grace`` judged, ``got``
        # the counter it noted, and ``calls`` each carry function it ran with its inputs and answer.
        self.noted: tuple[list[list[float]], float] | None = None
        self.taken: tuple[list[list[float]], float] | None = None
        self.got: int | None = None
        self.calls: list[tuple[Any, ...]] = []

    def snap(self) -> tuple[list[list[float]], float]:
        return [list(c) for c in self.clusters], self.seen

    def take(self) -> None:
        if threading.get_ident() == self.owner:
            self.judged = (int(self.clusters[-1][1]) if self.clusters else 0,
                           self.seen - self.clusters[-1][2] if self.clusters else 0.0)
            self.taken = self.snap()

    def note(self, since: float, got: int) -> None:
        super().note(since, got)
        self.take()
        if threading.get_ident() == self.owner:
            self.noted, self.got = self.taken, got


def test_judged_ticks_keep_the_polling_threads_sample_only() -> None:
    """#811 R1 A: what ``_JudgedTicks`` keeps (the real path needs libtorrent): the poll's own note, never a tick's."""
    ticks = _JudgedTicks(carry.Ticks(clusters=[[0.0, 1, 0.0]], seen=0.0), threading.get_ident())
    tick = threading.Thread(target=ticks.note, args=(0.9, 2_000_000))
    tick.start()
    tick.join()
    assert ticks.judged is None, "the tick thread's note is not the poll's sample"
    ticks.note(1.7, 2_000_000)
    assert ticks.judged == (2_000_000, pytest.approx(0.8)), "the poll's note: the counter and its quiet then"
    tick = threading.Thread(target=ticks.note, args=(1.8, 3_000_000))
    tick.start()
    tick.join()
    assert ticks.judged == (2_000_000, pytest.approx(0.8)), "unchanged until the poll's thread reads again"
    ticks.take()
    assert ticks.judged == (3_000_000, 0.0), "re-taken where after_grace reads"


def test_the_honesty_check_holds_a_reading_to_the_clusters_it_judged() -> None:
    """Solid tests rank 2: ``_check_honest`` on rows made by the real carry rule passes, and fails a reading moved off
    the counter, a carry without cause, a rate that is not the clusters' and an unbounded poll's mislabel."""
    peak = 3_000_000
    ticks = carry.Ticks()
    for i, t in enumerate([0.02, 0.5, 1.0, 1.5, 2.0, 2.5]):  # the burst, then 1 MB per 0.5 s tick (2 MB/s)
        ticks.note(t, 1_000_000 * (i + 1))
    ticks.note(2.7, 6_000_000)
    snap = ([list(c) for c in ticks.clusters], ticks.seen)
    sent = ticks.rate()
    assert sent == pytest.approx(2_000_000)

    def row(calls: list[tuple[Any, ...]]) -> dict[str, Any]:
        last = calls[-1][-1]
        return {"calls": calls, "dlspeed": last[0] if calls[-1][0] == "reading" else last,
                "carried": calls[-1][0] == "reading" and last[1]}

    honest = row([("reading", 900_000, sent, False, snap, carry.reading(peak, 900_000, sent, False))])
    assert _check_honest(honest, peak) == "reading" and honest["dlspeed"] == 2_000_000
    bounded = row([("after_grace", 5_000_000, snap, carry.after_grace(5_000_000, ticks))])
    assert _check_honest(bounded, peak) == "bounded" and bounded["dlspeed"] == 2_000_000
    early = carry.Ticks(clusters=[[0.02, 1, 0.02], [0.5, 2, 0.5]], seen=0.6)
    early_snap = ([list(c) for c in early.clusters], early.seen)
    assert _check_honest(row([("after_grace", 5, early_snap, carry.after_grace(5, early))]), peak) == "unbounded"
    with pytest.raises(AssertionError, match="the reading is not the counter's"):
        _check_honest({**honest, "calls": [(*honest["calls"][0][:5], (2_600_000, False))], "dlspeed": 2_600_000}, peak)
    with pytest.raises(AssertionError, match="carried without cause"):
        _check_honest({**honest, "calls": [(*honest["calls"][0][:5], (peak, True))], "dlspeed": peak,
                       "carried": True}, peak)
    with pytest.raises(AssertionError, match="sent is the clusters' rate"):
        _check_honest({**honest, "calls": [("reading", 900_000, sent * 1.1, False, snap, (int(sent * 1.1), False))],
                       "dlspeed": int(sent * 1.1)}, peak)
    with pytest.raises(AssertionError, match="held to the counter's spans"):
        _check_honest({**bounded, "calls": [("after_grace", 5_000_000, snap, 2_300_000)], "dlspeed": 2_300_000}, peak)
    with pytest.raises(AssertionError, match="the last rule's answer"):
        _check_honest({**bounded, "dlspeed": 2_000_001}, peak)


@needs_libtorrent
def test_a_healthy_capped_warm_adopted_in_place_passes_the_fast_tier_within_three_seconds(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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
        # #811 R1 A: each row's counter and quiet are the sample info() itself judged, never a status() read of
        # our own beside it (a move between the two failed a healthy recovery: the split-read control above).
        with entry.lock:
            judged = entry.warm_ticks = _JudgedTicks(entry.warm_ticks, threading.get_ident())
        after_grace, reading = carry.after_grace, carry.reading

        def judged_after_grace(rate: int, ticks: carry.Ticks) -> int:
            if isinstance(ticks, _JudgedTicks):
                ticks.take()
            out = after_grace(rate, ticks)
            if ticks is judged and threading.get_ident() == judged.owner:
                judged.calls.append(("after_grace", rate, judged.taken, out))
            return out

        def judged_reading(peak: int, rate: int, sent: float | None, all_choked: bool) -> tuple[int, bool]:
            out = reading(peak, rate, sent, all_choked)
            if threading.get_ident() == judged.owner:
                judged.calls.append(("reading", rate, sent, all_choked, judged.noted, out))
            return out

        monkeypatch.setattr(carry, "after_grace", judged_after_grace)
        monkeypatch.setattr(carry, "reading", judged_reading)
        polls: list[dict[str, Any]] = []
        started = time.monotonic()

        def poll() -> bool:
            """A poll at once, then one on each mark of ``_poll_mark``'s grid, 16 to 18 in all."""
            if polls:
                time.sleep(max(0.0, started + _poll_mark(len(polls)) - time.monotonic()))
            t = time.monotonic()
            ms = int((t - started) * 1000)
            with entry.lock:
                judged.judged, judged.noted, judged.taken, judged.calls = None, None, None, []
            info = run.engine.info(key, entry)
            with entry.lock:
                assert entry.warm_ticks is judged and judged.judged is not None, "info() judged the counter"
                payload, quiet = judged.judged
                calls = judged.calls
            st = entry.handle.status()  # libtorrent's own columns, for the record only
            peers = entry.handle.get_peer_info()
            polls.append({
                "t": t, "ms": ms, "quiet": quiet, "dlspeed": info["dlspeed"], "grace": grace,
                "carried": info.get("dlspeed_carried"), "rate": st.download_rate,
                "payload_rate": st.download_payload_rate, "payload": payload,
                "choked": [bool(p.flags & lt.peer_info.remote_choked) for p in peers], "calls": calls,
            })
            return _finish_sampled(polls)

        until(poll, 30, every=0, what="16 to 18 polls after the adopt")
        # The counter itself, once, against two counts outside the engine (the lead's design: a wrong counter would
        # pass every check above): the bytes verified on disk before the read, at most what the engine counted, and
        # that at most what the seeder sent. The transfer stops first: libtorrent folds wire bytes into a handle's
        # totals on its own ticks, so mid-transfer the seeder's total can trail even the verified bytes on disk
        # (#917 R1: 26066944 on disk, 26034176 sent). It stops by upload mode (the downloader asks for nothing more),
        # never by a pause: a pause drops the peers, and bytes already in the seeder's socket are then never counted
        # as sent, by its torrent or its session (CI 3842: 25362432 on disk and sent, 25375478 counted; a rented probe,
        # 1 round in 12: 10076160 on disk, 9986685 sent). With the peers kept, the requests in flight land, and every
        # rented probe round read on disk = received = sent (docs/notes/tests/neon-counter-stop.md). Once nothing
        # moves, the three counts are exact; any gap left is unverified pieces. A plain wait for the seeder to catch up
        # would let a counter x1.1 pass, so none.
        before = (entry.handle.status().total_payload_download, sum(h.status().total_payload_upload for h in seeder.handles))
        entry.handle.set_flags(lt.torrent_flags.upload_mode)
        totals: list[tuple[int, int]] = []

        def settled() -> bool:
            """Two reads 1 s apart with the downloader's and the seeder's totals unchanged."""
            totals.append((entry.handle.status().total_payload_download,
                           sum(h.status().total_payload_upload for h in seeder.handles)))
            return len(totals) > 1 and totals[-1] == totals[-2]

        until(settled, 15, every=1.0, what="the stopped swarm's totals settle")
        print(f"counter totals before the stop {before}, stopped {totals}")
        on_disk = entry.handle.status().total_done
        with entry.lock:
            # Its own calls list: the last poll's row holds the list it judged, and info() on a stopped (not paused)
            # handle judges the speed again (a stalled 0), which must not land in that poll's row.
            judged.got, judged.calls = None, []
        run.engine.info(key, entry)
        with entry.lock:
            assert judged.got is not None, "info() noted the counter"
            counted = judged.got + entry.warm_resume_payload
        seeded = sum(h.status().total_payload_upload for h in seeder.handles)
        assert entry.handle.status().flags & lt.torrent_flags.upload_mode, "the stop held: nothing lifted upload mode"
        print(f"counter: on disk {on_disk}, engine {counted}, seeder sent {seeded}")
        assert on_disk <= counted <= seeded, f"the engine's counter is the swarm's: {on_disk} {counted} {seeded}"
        kinds = [_check_honest(p, grace) for p in polls]
        print("healthy adopt polls:", *polls, sep="\n  ")
        print("counter rules:", {k: kinds.count(k) for k in sorted(set(kinds))})
        assert polls[-1]["payload"] > polls[0]["payload"] + MiB, f"the swarm really sent after the adopt: {polls}"
        assert any(p["rate"] < grace for p in polls), f"libtorrent's smoothed rate lagged the carried peak: {polls}"
        fast = _fast_tier(tmp_path, "healthy", [(p["t"], p["dlspeed"], bool(p["carried"])) for p in polls], grace)
        stalled = _check_healthy_polls(polls, fast, grace)
        if stalled > STALL_CAP_MS:
            # Every check above held; only the deadline was excused, by more stall than a healthy run may have.
            pytest.skip(f"INCONCLUSIVE, not a pass: the swarm stood still {stalled:.0f} ms (> {STALL_CAP_MS} ms)")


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

    entry = SimpleNamespace(gated=False, warm_track_until=0.0, guard_lift=False)  # (bugfinder #167's field too)
    eng = SimpleNamespace(entries={"a": entry})
    assert not Engine._tracking(eng)
    entry.warm_track_until = time.monotonic() + carry.CARRY_TRACK
    assert Engine._tracking(eng)
    entry.warm_track_until, entry.gated = 0.0, True
    assert Engine._tracking(eng)
    entry.gated, entry.guard_lift = False, True  # bugfinder #167: a magnet waits on its file list's guard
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
