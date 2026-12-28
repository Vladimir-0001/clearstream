"""Streaming Slice C regressions: Opening Engine Handover, Lookahead & Warm-Adoption Hardening.

Covers P0-3, P0-4, P0-5, P0-6, P1-1, P1-2, P1-3, and P1-4 from
streaming-lookahead-audit-20261207.md with both pure unit tests and real libtorrent 2.0.11 loopback tests.
Zero copyrighted downloads; synthetic local-loopback torrents only.
"""

from __future__ import annotations

import asyncio
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx

from app import partial
from app.engine import EngineRouter
from opening_engine import adopt, handover, lease, plan
from tests import engine_swarm
from tests.engine_swarm import KiB, MiB, Running, Seeder, make, needs_libtorrent, quiet_tick, until
from tests.test_engine_router import PATIENT, FakeOpening, NotingQbit, _engine_state, _focuses, _magnet
from tests.test_playnow_stream_threshold import mkvmerge_like


def _have(run: Running, key: str) -> list[bool]:
    return [s == 2 for s in run.engine.piece_states(key)]


# =============================================================================
# P0-3: Infinite 60 s handover pause/peer-drop loop
# =============================================================================


@needs_libtorrent
def test_p0_3_enabling_ep2_clears_completion_on_and_stops_handover_loop(tmp_path: Path) -> None:
    """Enabling Ep2 in a completed cut-down pack clears ``completion_on``, preventing _hand_over from pausing and
    redialing every 60 s; ``release()`` returning ``wanted_done=False`` (``how is None``) also clears it."""
    piece = 64 * KiB
    sizes = [1 * MiB, 1 * MiB]
    made = make(tmp_path / "seeds", "SliceC.Pack.P03", sizes, piece=piece)

    class SpyQbit(handover.Qbit):
        def __init__(self) -> None:
            super().__init__("http://qbit", "u", "p")
            self.calls: list[str] = []

        def login(self) -> None:
            self.calls.append("login")

        def info(self, key: str) -> dict[str, Any] | None:
            self.calls.append("info")
            return None

    spy = SpyQbit()
    run = Running(tmp_path / "engine", None)
    seeder = None
    try:
        e = run.engine
        e.cfg.qbit = spy
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="c", play=True)
        e.set_file_priority(key, [1], 0)
        # Keep Ep1 focused/playing so handover doesn't run before we enable Ep2.
        e.focus(key, {"file": 0, "index": [], "need": 128 * KiB, "position": 0, "playing": True})
        seeder = Seeder(tmp_path / "seeds", made, rate=4 * MiB)
        run.connected(key, seeder)
        entry = e.entry(key)
        until(lambda: entry.completion_on > 0, 30, what="Ep1 completed")
        seeder.close()
        seeder = None

        # Enable Ep2 -> must clear completion_on immediately.
        e.set_file_priority(key, [1], 1)
        assert entry.completion_on == 0, "enabling incomplete Ep2 must clear completion_on"

        # Stop playing and advance ticks: handover must NOT fire because completion_on == 0.
        e.focus(key, {"file": 0, "index": [], "need": 128 * KiB, "position": 0, "playing": False})
        entry.windows[0].position_at = time.monotonic() - handover.PAUSED_GRACE - 10
        time.sleep(1.2)
        assert spy.calls == [], f"spurious handover ran after Ep2 was enabled: {spy.calls}"

        # Also verify _hand_over_once clears completion_on when release() reports wanted_done=False (how is None).
        # Keep the tick running (so release()'s save_resume_data_alert is pumped) while claiming entry.claim so the
        # tick doesn't start a competing handover thread.
        assert entry.claim.take()
        try:
            entry.completion_on = int(time.time())
            e._hand_over_once(key, entry)
        finally:
            entry.claim.give()
        assert entry.completion_on == 0, "how is None in _hand_over_once must clear stale completion_on"
    finally:
        run.close()
        if seeder is not None:
            seeder.close()


@needs_libtorrent
def test_p0_3_queued_warm_finished_alert_after_adopt_never_sets_completion_on(tmp_path: Path, monkeypatch) -> None:
    """A warm torrent whose opening completed queues ``torrent_finished_alert``. If ``adopt_warm()`` runs before
    ``_pump()`` drains that alert, ``completion_on`` must stay 0 (never falsely mark an incomplete adopted copy done)."""
    import libtorrent as lt

    # A loopback seed can finish the whole file between adoption and the pump. Supply only
    # the four warm pieces to the real handle, so true completion is impossible.
    film = make(tmp_path / "seeds", "SliceC.Warm.P03", [2 * MiB], piece=64 * KiB)
    with closing(engine_swarm.Tracker()) as tracker, closing(Running(tmp_path / "engine", tracker)) as run:
        e = run.engine
        quiet_tick(e)
        key = e.add(torrent=film.torrent, magnet=None, save_path=str(run.downloads / ".cs-warm" / "0"),
                    category="c", play=False, warming=lease.Warm(until=1e12, bytes=128 * KiB))
        entry = e.entry(key)
        assert entry.warm is not None
        assert entry.warm.keep == {0, 1, film.num_pieces - 2, film.num_pieces - 1}
        # add_piece can be ignored during the asynchronous initial disk check.
        until(lambda: entry.handle.status().state == lt.torrent_status.states.downloading,
              15, what="handle ready to accept pieces")
        data = film.files[0].read_bytes()
        for index in sorted(entry.warm.keep):
            start = index * film.piece_length
            entry.handle.add_piece(index, data[start:start + film.piece_length], 0)
        until(lambda: entry.handle.status().is_finished and sum(_have(run, key)) == 4,
              15, what="warm finished with only the opening and tail")
        assert {i for i, have in enumerate(_have(run, key)) if have} == entry.warm.keep
        delivered = False
        original = e._alert

        def observe(alert: Any) -> None:
            nonlocal delivered
            if isinstance(alert, lt.torrent_finished_alert) and alert.handle == entry.handle:
                delivered = True
            original(alert)

        monkeypatch.setattr(e, "_alert", observe)
        entry.completion_on = 12345  # even a pre-existing stale value must be cleared on adopt_warm
        e.adopt_warm(key, str(run.downloads))
        assert entry.completion_on == 0, "adopt_warm must clear completion_on"
        e._pump()
        assert delivered, "the real queued finish alert reached the engine"
        assert entry.completion_on == 0, "queued warm torrent_finished_alert must not set completion_on after adopt"


# =============================================================================
# P0-4: Post-handover 404 kills active ffmpeg
# =============================================================================


def test_p0_4_post_handover_404_falls_back_to_qbittorrent_without_killing_gate(tmp_path: Path) -> None:
    """When opening_engine drops an entry after handover before EngineRouter.torrents() refreshes _held,
    EngineRouter._read() and set_file_priority() catch 404, drop _held, and fall back seamlessly to qBittorrent."""

    class PrioQbit(NotingQbit):
        def handler(self, request: httpx.Request) -> httpx.Response:
            resp = super().handler(request)
            if request.url.path == "/api/v2/torrents/filePrio" and resp.status_code == 404:
                return httpx.Response(200)
            return resp

    qbit, opening = PrioQbit(), FakeOpening()
    digest = "a1" * 20
    state = _engine_state(qbit, opening)
    router: EngineRouter = state.qbit
    piece = 4096
    data = bytes(range(256)) * 64  # 16 KiB = 4 pieces
    path = tmp_path / "film.mkv"
    path.write_bytes(data)
    pf = partial.PartialFile(digest, 0, path, len(data), 0, piece)

    async def scenario() -> None:
        await router.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        opening.row(digest)
        opening.files[digest] = [{"index": 0, "name": "film.mkv", "size": len(data), "priority": 1}]
        opening.pieces[digest] = [2, 2, 0, 0]
        assert router.engine_for(digest) is router.opening

        # Handover completes: opening_engine drops the entry; qBittorrent now holds all pieces.
        # Note: router.torrents() has NOT run yet, so digest is still in router._held!
        opening.torrents.pop(digest)
        qbit.torrents[digest] = {"hash": digest, "name": "film.mkv", "progress": 1.0, "state": "stalledUP"}
        qbit.pieces[digest] = [2, 2, 2, 2]

        assert digest in router._held
        # Gate._stream reading through EngineRouter must seamlessly fall back on 404 instead of crashing ffmpeg!
        gate = partial.gate_for(state)
        url = await gate.url(pf, playing=True)
        async with httpx.AsyncClient() as client:
            resp = await client.get(url, timeout=10)
        assert resp.status_code == 200 and resp.content == data
        assert digest not in router._held
        assert router.engine_for(digest) is router.qbittorrent

        # set_file_priority also falls back cleanly on post-handover 404
        router._held.add(digest)  # simulate stale _held before next torrents()
        await router.set_file_priority(digest, [0], 1)
        assert digest not in router._held
        assert any(c[0] == "filePrio" for c in qbit.changes)
        await gate.close()
        await router.aclose()

    asyncio.run(scenario())


# =============================================================================
# P0-5: Cut-down pack recheck races, TempPath safety, retire sequential, release flush
# =============================================================================


def test_p0_5_handover_use_download_path_false_checking_wait_and_no_recheck_restart(tmp_path: Path) -> None:
    """handover.hand_over sends useDownloadPath=false, waits properly for async checking transition without
    blind sleep(1.0), never restarts an already-running recheck on retry, and adopt.retire preserves sequential."""

    class AsyncRecheckQbit(handover.Qbit):
        def __init__(self) -> None:
            super().__init__("http://qbit", "u", "p")
            self.rows: dict[str, dict[str, Any]] = {}
            self.calls: list[tuple[str, dict[str, str]]] = []
            self.delay_before_checking = 3
            self.checks_left = 2

        def info(self, key: str) -> dict[str, Any] | None:
            row = self.rows.get(key)
            if row is None:
                return None
            if row.get("_recheck_asked"):
                if self.delay_before_checking > 0:
                    self.delay_before_checking -= 1
                elif row["state"] == "stoppedDL":
                    row["state"] = "checkingDL"
                elif row["state"] == "checkingDL":
                    self.checks_left -= 1
                    if self.checks_left <= 0:
                        row["state"] = "stoppedUP"
                        row["progress"] = 1.0
                        row["_recheck_asked"] = False
            return dict(row)

        def add(self, torrent: bytes, fields: dict[str, str]) -> None:
            self.calls.append(("add", dict(fields)))
            self.rows["ab" * 20] = {"state": "stoppedDL", "progress": 0.0}

        def form(self, path: str, fields: dict[str, str]) -> bytes:
            self.calls.append((path, dict(fields)))
            if path.endswith("recheck"):
                self.rows["ab" * 20]["_recheck_asked"] = True
            elif path.endswith("start"):
                self.rows["ab" * 20]["state"] = "stalledUP"
            return b""

    q = AsyncRecheckQbit()
    job = handover.Job("ab" * 20, b"t", "/downloads", "clearstream", [1], "recheck")
    sleeps: list[float] = []
    result = handover.hand_over(q, job, wait=10.0, poll=0.25, sleep=sleeps.append)
    assert result["outcome"] == "handed_over"
    add_fields = q.calls[0][1]
    assert add_fields["useDownloadPath"] == "false", "must disable TempPath on handover add"
    assert 1.0 not in sleeps, "must poll for checking transition instead of blind sleep(1.0)"
    assert q.checks_left == 0, "must have waited out the full checking phase before start"

    # Retry while qBittorrent is ALREADY checkingDL: must NOT call /recheck again!
    q2 = AsyncRecheckQbit()
    q2.rows["ab" * 20] = {"state": "checkingDL", "progress": 0.5, "_recheck_asked": True}
    q2.delay_before_checking = 0
    q2.checks_left = 2
    result2 = handover.hand_over(q2, job, wait=10.0, poll=0.25, sleep=lambda _s: None)
    assert result2["outcome"] == "handed_over"
    assert not any(p.endswith("recheck") for p, _ in q2.calls), "retry must not restart active recheck from 0%"
    assert any(p.endswith("start") for p, _ in q2.calls)

    # adopt.retire preserves sequentialDownload=true & firstLastPiecePrio=true for Play copies
    from tests.test_opening_engine_adopt import Qbit as AdoptQbit
    from tests.test_opening_engine_adopt import _state

    state, key = _state(tmp_path / "s1", meta={"category": "clearstream", "save_path": "/downloads", "play": True})
    aq = AdoptQbit()
    adopt.retire(state, aq, wait=5.0, sleep=lambda _s: None)
    add_call = next(f for p, f in aq.calls if p == "add")
    assert add_call["useDownloadPath"] == "false"
    assert add_call["sequentialDownload"] == "true" and add_call["firstLastPiecePrio"] == "true"

    state2, _key2 = _state(tmp_path / "s2", torrent=False,
                           meta={"category": "clearstream", "save_path": "/downloads", "play": True})
    aq2 = AdoptQbit()
    adopt.retire(state2, aq2, wait=5.0, sleep=lambda _s: None)
    mag_call = next(f for p, f in aq2.calls if p.endswith("/add"))
    assert mag_call["useDownloadPath"] == "false"
    assert mag_call["sequentialDownload"] == "true" and mag_call["firstLastPiecePrio"] == "true"


@needs_libtorrent
def test_p0_5_concurrent_ep2_file_prio_during_recheck_handover_forwarded_to_qbit(tmp_path: Path) -> None:
    """While handover is running qBittorrent's recheck on Ep1, a concurrent set_file_priority enabling Ep2 on the
    opening engine is forwarded to qBittorrent (with pad-skipped qBit IDs + start) before the engine drops its entry."""
    piece = 64 * KiB
    sizes = [1 * MiB, 1 * MiB]
    made = make(tmp_path / "seeds", "SliceC.Recheck.Race", sizes, piece=piece)

    in_recheck = threading.Event()
    finish_recheck = threading.Event()

    class BlockingRecheckQbit(handover.Qbit):
        def __init__(self) -> None:
            super().__init__("http://qbit", "u", "p")
            self.rows: dict[str, dict[str, Any]] = {}
            self.calls: list[tuple[str, dict[str, str]]] = []

        def login(self) -> None:
            pass

        def info(self, key: str) -> dict[str, Any] | None:
            return dict(self.rows[key]) if key in self.rows else None

        def add(self, torrent: bytes, fields: dict[str, str]) -> None:
            self.calls.append(("add", dict(fields)))
            self.rows[key] = {"state": "stoppedDL", "progress": 0.0}

        def form(self, path: str, fields: dict[str, str]) -> bytes:
            self.calls.append((path, dict(fields)))
            target = fields.get("hashes") or fields.get("hash") or key
            if path.endswith("recheck"):
                self.rows[target]["state"] = "checkingDL"
                in_recheck.set()
                assert finish_recheck.wait(15), "test timed out waiting to finish recheck"
                self.rows[target]["state"] = "stoppedUP"
                self.rows[target]["progress"] = 1.0
            elif path.endswith("start"):
                self.rows[target]["state"] = "stalledUP"
            return b""

    q = BlockingRecheckQbit()
    run = Running(tmp_path / "engine", None)
    seeder = None
    try:
        e = run.engine
        e.cfg.qbit = q
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="c", play=True)
        e.set_file_priority(key, [1], 0)
        seeder = Seeder(tmp_path / "seeds", made, rate=4 * MiB)
        run.connected(key, seeder)
        entry = e.entry(key)
        until(lambda: entry.completion_on > 0, 30, what="Ep1 done")
        # Wait until handover thread enters qBittorrent's recheck
        assert in_recheck.wait(15), "handover never entered recheck"

        # Concurrent Ep2 selection lands on the engine WHILE qBittorrent is rechecking Ep1!
        e.set_file_priority(key, [1], 1)
        finish_recheck.set()

        until(lambda: key not in e.entries, 15, what="engine dropped entry after handover")
        # Verify Ep2 priority=1 and start were forwarded to qBittorrent!
        ep2_prios = [f for p, f in q.calls if p.endswith("filePrio") and f.get("priority") == "1"]
        assert ep2_prios == [{"hash": key, "id": "1", "priority": "1"}], f"Ep2 selection dropped: {q.calls}"
        assert q.calls[-1][0].endswith("/start"), "qBittorrent must be started after enabling Ep2"
    finally:
        finish_recheck.set()
        run.close()
        if seeder is not None:
            seeder.close()


@needs_libtorrent
def test_p0_5_release_flush_timeout_defers_handover_and_locks_cancel_forget(tmp_path: Path, monkeypatch) -> None:
    """When release()'s disk flush times out (event.wait returns False), _hand_over_once defers without proceeding
    to skip_checking=true or clearing completion_on."""
    made = make(tmp_path / "seeds", "SliceC.Flush.P05", [512 * KiB], piece=64 * KiB)
    run = Running(tmp_path / "engine", None)
    seeder = None
    try:
        e = run.engine
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="c", play=True)
        seeder = Seeder(tmp_path / "seeds", made, rate=4 * MiB)
        run.connected(key, seeder)
        entry = e.entry(key)
        until(lambda: entry.completion_on > 0, 30, what="complete")
        quiet_tick(e)

        # Simulate disk flush timeout in release()
        added: list[str] = []

        class NeverAddQbit(handover.Qbit):
            def __init__(self) -> None:
                super().__init__("http://qbit", "u", "p")

            def add(self, torrent: bytes, fields: dict[str, str]) -> None:
                added.append("add")

        e.cfg.qbit = NeverAddQbit()
        real_event = threading.Event

        class TimeoutEvent:
            def wait(self, _timeout: float | None = None) -> bool:
                return False

            def set(self) -> None:
                pass

        monkeypatch.setattr("opening_engine.engine.threading.Event", TimeoutEvent)
        saved_completion = entry.completion_on
        e._hand_over_once(key, entry)
        monkeypatch.setattr("opening_engine.engine.threading.Event", real_event)
        assert added == [], "must never call q.add(skip_checking=true) when flush timed out"
        assert entry.completion_on == saved_completion, "flush timeout must keep completion_on for retry"
        assert not any(entry.saves), "timed-out waiter event must be cleaned up"
    finally:
        run.close()
        if seeder is not None:
            seeder.close()


# =============================================================================
# P0-6: Engine-side warm-adoption P0s
# =============================================================================


@needs_libtorrent
def test_p0_6_adopt_pick_warm_before_file_set_keeps_all_files_at_zero(tmp_path: Path) -> None:
    """Adopting a season-pack ``pick`` warm after metadata but before ``warm.file`` is named must keep every file
    at priority 0 (never turn on all episodes of the pack) and must never trigger false ``completion_on``."""
    with engine_swarm.swarm(tmp_path, [512 * KiB, 512 * KiB, 512 * KiB], rate=4 * MiB,
                            name="SliceC.Pick.P06", piece=32 * KiB) as (run, film, _seeder, _tracker):
        e = run.engine
        key = e.add(torrent=None, magnet=film.magnet(), save_path=str(run.downloads / ".cs-warm" / "0"),
                    category="c", play=False, warming=lease.Warm(until=1e12, bytes=64 * KiB, pick=True))
        until(lambda: e.files(key), 30, what="metadata arrived")
        entry = e.entry(key)
        assert entry.warm is not None and entry.warm.file is None

        # Adopt BEFORE greedy.tend() calls focus() to set warm.file
        e.adopt_warm(key, str(run.downloads))
        assert entry.priority_intent == [0, 0, 0], f"must keep all pack files at 0, got {entry.priority_intent}"
        until(lambda: list(entry.handle.get_file_priorities()) == [0, 0, 0], 15, what="libtorrent applied [0, 0, 0]")
        time.sleep(1.0)
        assert not any(s == 2 for s in e.piece_states(key)), "zero pieces of unselected episodes downloaded"
        assert entry.completion_on == 0, "all-zero adopted pick warm must never set completion_on"


@needs_libtorrent
def test_p0_6_fresh_clears_warm_piece_priorities_and_redials_remembered_peers(tmp_path: Path) -> None:
    """_fresh() clears stale warm piece_priorities from resume data (so an adopted film never freezes after its
    opening) and redials remembered _dialled peers on the new handle."""
    import libtorrent as lt

    with engine_swarm.swarm(tmp_path, [1 * MiB], rate=2 * MiB, name="SliceC.Fresh.P06", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        e = run.engine
        key = e.add(torrent=None, magnet=film.magnet(), save_path=str(run.downloads / ".cs-warm" / "0"),
                    category="c", play=False, warming=lease.Warm(until=1e12, bytes=64 * KiB))
        until(lambda: (p := e.piece_states(key)) and all(p[i] == 2 for i in (0, 1, len(p) - 2, len(p) - 1)),
              30, what="warm opening")
        entry = e.entry(key)
        until(lambda: entry.handle.status().is_finished, 10, what="warm finished")
        quiet_tick(e)
        e.adopt_warm(key, str(run.downloads))
        entry.fresh = ""  # drive _fresh() deterministically below

        # Craft resume data containing stale warm piece_priorities=[4,4,0,0,...,4,4]
        resume = e._path("resume", key, "resume")
        entry.handle.save_resume_data(lt.save_resume_flags_t.flush_disk_cache)
        until(lambda: (e._pump(), resume.exists())[1], 10, what="resume written")
        atp = lt.read_resume_data(resume.read_bytes())
        n_pcs = entry.handle.torrent_file().num_pieces()
        atp.piece_priorities = [4 if i in (0, 1, n_pcs - 2, n_pcs - 1) else 0 for i in range(n_pcs)]
        atp.save_path = str(run.downloads)
        warm_buf = lt.write_resume_data_buf(atp)

        # Record a dialled peer and spy on _announce
        e._dialled[key] = {("127.0.0.1", 12345)}
        announced: list[str] = []
        real_announce = e._announce

        def spy_announce(k: str, ent: Any) -> None:
            announced.append(k)
            real_announce(k, ent)

        e._announce = spy_announce  # type: ignore[method-assign]
        entry.fresh = str(Path(run.downloads).resolve())
        entry.fresh_until = time.monotonic() + 30
        e._fresh(key, entry, warm_buf, str(run.downloads))

        assert announced == [key], "_fresh() must redial remembered _dialled peers via _announce"
        mid = n_pcs // 2
        assert entry.handle.piece_priority(mid) > 0, "stale warm piece_priorities=0 must not freeze adopted copy"


# =============================================================================
# P1-1: in_opening() 4K thrash, index=[] vs index=None, unprobed need
# =============================================================================


def test_p1_1_in_opening_4k_no_thrash_and_index_none_vs_empty() -> None:
    """At 40 Mbps (5 MB/s) waiting at position=0, Focus.at(now) crosses 8 MiB at t=1.68 s (< FOCUS_EVERY=2 s),
    but in_opening() checks actual focus.position < focus.need so zero lookahead deadlines thrash."""
    span = plan.Span(offset=0, size=512 * MiB, piece_length=2 * MiB, num_pieces=256)
    have = [False] * 256
    focus = plan.Focus(
        file=0, index=[(0, 64 * KiB)], need=8 * MiB, position=0, position_at=100.0,
        bitrate=5_000_000.0, playing=True, bitrate_known=True,
    )
    now = 101.9  # 1.9 s elapsed -> Focus.at(now) == 9.5 MB > 8 MiB!
    assert focus.at(now) > focus.need
    assert plan.in_opening(span, focus, have, now) is True, "actual position=0 is still inside opening"
    wanted = plan.plan(span, focus, have, now)
    assert set(wanted) == {0, 1, 2, 3}, f"4K stream leaked lookahead deadlines during opening: {sorted(wanted)}"

    # index=None (unknown) -> 2 tail pieces; index=[] (known no tail) -> 0 tail pieces
    unknown = plan.Focus(file=0, index=None, need=4 * MiB)
    known_empty = plan.Focus(file=0, index=[], need=4 * MiB)
    assert set(plan.opening(span, unknown)) == {0, 1, 254, 255}
    assert set(plan.opening(span, known_empty)) == {0, 1}
    assert plan.parse_focus({"index": None}, known_empty).index is None
    assert plan.parse_focus({"index": []}, unknown).index == []


def test_p1_1_unprobed_opening_focuses_min_start_bytes_not_ready_bytes(tmp_path: Path, monkeypatch) -> None:
    """Before warm-up probe completes on a large file, partial.opening() keeps readiness need_bytes=READY_BYTES
    (24 MiB) while sending need=MIN_START_BYTES (8 MiB) to opening_engine so the opening gate stays tight."""
    from app import transcode
    from tests.helpers import until as async_until

    monkeypatch.setattr(partial, "_ranges", {})
    monkeypatch.setattr(transcode, "_partial_raw", transcode.OrderedDict())
    qbit, opening = NotingQbit(), FakeOpening()
    digest = "b2" * 20
    state = _engine_state(qbit, opening)
    piece = 2 * MiB
    size = 64 * MiB
    path = tmp_path / "big.mkv"
    path.write_bytes(b"\x00" * 64)  # non-EBML -> index_ranges returns []
    pf = partial.PartialFile(digest, 0, path, size, 0, piece)

    async def run() -> None:
        await state.qbit.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        opening.row(digest)
        opening.files[digest] = [{"index": 0, "name": "big.mkv", "size": size, "priority": 1}]
        opening.pieces[digest] = [2] + [0] * 31
        gate = partial.gate_for(state)
        gate.warm = lambda _pf: None
        found = await partial.opening(state, pf, 4_000_000, focus=True)
        assert found["need_bytes"] == partial.READY_BYTES
        sent = await async_until(lambda: _focuses(opening), timeout=PATIENT)
        assert sent[-1]["need"] == partial.MIN_START_BYTES, "unprobed focus must send MIN_START_BYTES (8 MiB)"
        assert sent[-1]["index"] == [], "known-empty index sends [] (no tail guess)"

        # Once probe fails, READY_BYTES is genuinely needed and sent
        gate._probe_failed[pf.key] = time.monotonic()
        gate.pieces._cache.clear()
        await partial.opening(state, pf, 4_000_000, focus=True)
        sent2 = await async_until(lambda: _focuses(opening) if len(_focuses(opening)) >= 2 else None, timeout=PATIENT)
        assert sent2[-1]["need"] == partial.READY_BYTES
        await gate.close()
        await state.qbit.aclose()

    asyncio.run(run())


# =============================================================================
# P1-2: Paused-ffmpeg dead-reckoning drift cap & Gate heartbeat
# =============================================================================


def test_p1_2_focus_at_caps_dead_reckoning_drift() -> None:
    """Focus.at(now) caps dead-reckoning at MAX_DRIFT_SECONDS (10 s) so a paused/SIGSTOPped ffmpeg never drifts
    past and drops lookahead deadlines ahead of its real read offset."""
    span = plan.Span(offset=0, size=512 * MiB, piece_length=MiB, num_pieces=512)
    have = [True] * 20 + [False] * 492
    focus = plan.Focus(
        file=0, index=[], need=8 * MiB, position=20 * MiB, position_at=100.0,
        bitrate=2 * MiB, playing=True, bitrate_known=True,
    )
    assert focus.at(105.0) == 20 * MiB + 10 * MiB
    # 120 s later without refocus: capped at +10 s = +20 MiB (position 40 MiB, NOT 260 MiB!)
    assert focus.at(220.0) == 20 * MiB + int(2 * MiB * plan.MAX_DRIFT_SECONDS)
    wanted = plan.plan(span, focus, have, now=220.0)
    assert 40 in wanted and 100 in wanted, "lookahead window stays anchored near real position while paused"
    assert 260 not in wanted


def test_p1_2_gate_heartbeat_refreshes_focus_while_reader_paused(tmp_path: Path, monkeypatch) -> None:
    """While Gate._stream is blocked (e.g. SIGSTOPped ffmpeg or waiting on piece), Gate._serve's keepalive
    sends periodic playing=True focus heartbeats so handover.PLAYING_STALE (120 s) never triggers mid-session."""
    from tests.helpers import until as async_until

    monkeypatch.setattr(partial, "HEARTBEAT_EVERY", 0.15)
    qbit, opening = NotingQbit(), FakeOpening()
    digest = "c3" * 20
    state = _engine_state(qbit, opening)
    piece = 16384
    size = 8 * piece
    path = tmp_path / "paused.mkv"
    path.write_bytes(b"\x00" * size)
    pf = partial.PartialFile(digest, 0, path, size, 0, piece)

    async def run() -> None:
        await state.qbit.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        opening.row(digest)
        opening.files[digest] = [{"index": 0, "name": "paused.mkv", "size": size, "priority": 1}]
        opening.pieces[digest] = [2, 0, 0, 0, 0, 0, 0, 0]  # blocks at piece 1 while socket stays open
        gate = partial.gate_for(state)
        url = await gate.url(pf, playing=True)
        async with httpx.AsyncClient() as client:
            reader = asyncio.create_task(client.get(url, timeout=10))
            try:
                # Wait for at least 3 playing=True focuses (initial + 2 heartbeats)
                playing_focuses = await async_until(
                    lambda: (fs := [f for f in _focuses(opening) if f["playing"]]) and len(fs) >= 3 and fs,
                    timeout=5.0,
                )
                assert len(playing_focuses) >= 3
            finally:
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
        await gate.close()
        await state.qbit.aclose()

    asyncio.run(run())


# =============================================================================
# P1-3: Mid-file seek non-competition, piece_priority 7 -> 4 reset, probe Range & multi-viewer
# =============================================================================


def test_p1_3_mid_file_seek_does_not_compete_opening_and_multi_viewer_merges() -> None:
    """Mid-file seeks (position >= need) never schedule [0, need) at 0 ms; multi-viewer positions merge cleanly."""
    span = plan.Span(offset=0, size=256 * MiB, piece_length=MiB, num_pieces=256)
    have = [False] * 256
    seek = plan.Focus(file=0, index=[(255 * MiB, 256 * MiB)], need=8 * MiB, position=100 * MiB, bitrate=MiB)
    wanted = plan.plan(span, seek, have, now=0.0)
    assert 100 in wanted and wanted[100] == 0.0
    assert 255 in wanted  # Tier-1 index stays prioritized
    assert not any(p in wanted for p in range(8)), f"mid-file seek competed [0, need) pieces: {sorted(wanted)[:10]}"

    # Two concurrent viewers on same file: both 20 MiB and 120 MiB windows get deadlines
    multi = plan.Focus(file=0, index=[], need=8 * MiB, position=20 * MiB, positions=(20 * MiB, 120 * MiB),
                       bitrate=MiB, playing=True, position_at=0.0)
    mw = plan.plan(span, multi, have, now=0.0)
    assert 20 in mw and 50 in mw and 120 in mw and 150 in mw
    assert 90 not in mw


@needs_libtorrent
def test_p1_3_reset_deadline_reverts_piece_priority_from_7_to_4(tmp_path: Path) -> None:
    """When a seek moves past earlier deadline pieces, _refresh() reverts their piece_priority from 7 back to 4."""
    piece = 64 * KiB
    size = 8 * MiB  # 128 pieces
    made = make(tmp_path / "seeds", "SliceC.PrioReset.P13", [size], piece=piece)
    run = Running(tmp_path / "engine", None)
    try:
        e = run.engine
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="c", play=True)
        entry = e.entry(key)
        # Focus playing at position=2 MiB (past 1 MiB need so gate doesn't engage): pieces 32.. get deadlines -> prio 7
        e.focus(key, {"file": 0, "index": [], "need": MiB, "position": 2 * MiB, "bitrate": 64 * KiB, "playing": True})
        until(lambda: entry.handle.piece_priority(32) == 7, 15, what="piece 32 raised to priority 7")

        # Seek forward to 6 MiB (piece 96): piece 32's deadline is reset and its priority must revert to 4!
        e.focus(key, {"file": 0, "index": [], "need": MiB, "position": 6 * MiB, "bitrate": 64 * KiB, "playing": True})
        until(lambda: entry.handle.piece_priority(32) == 4, 15, what="reset piece 32 reverted from 7 to 4")
        assert entry.handle.piece_priority(96) == 7, "new seek target piece 96 has priority 7"
    finally:
        run.close()


def test_p1_3_short_probe_range_does_not_overwrite_sequential_cursor(tmp_path: Path) -> None:
    """A tiny probe/EOF Range request (< 256 KiB) while a main sequential read is open must not displace the
    sequential playback cursor."""
    from tests.helpers import until as async_until

    qbit, opening = NotingQbit(), FakeOpening()
    digest = "d4" * 20
    state = _engine_state(qbit, opening)
    piece = 64 * KiB
    size = 16 * piece  # 1 MiB (>= PROBE_RANGE_BYTES)
    path = tmp_path / "show.mkv"
    path.write_bytes(b"\x00" * size)
    pf = partial.PartialFile(digest, 0, path, size, 0, piece)

    async def run() -> None:
        await state.qbit.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        opening.row(digest)
        opening.files[digest] = [{"index": 0, "name": "show.mkv", "size": size, "priority": 1}]
        # Piece 1 missing so main sequential read at 0 stays open; last piece available so EOF probe succeeds at once
        opening.pieces[digest] = [2, 0] + [0] * 13 + [2]
        gate = partial.gate_for(state)
        url = await gate.url(pf, playing=True)
        async with httpx.AsyncClient() as client:
            main = asyncio.create_task(client.get(url, headers={"Range": f"bytes=0-{size - 1}"}, timeout=10))
            try:
                await async_until(lambda: [f for f in _focuses(opening) if f["playing"]], timeout=PATIENT)
                # Fire a short 4 KiB EOF probe Range while main sequential read is open
                eof_start = size - 4096
                probe = await client.get(url, headers={"Range": f"bytes={eof_start}-{size - 1}"}, timeout=10)
                assert probe.status_code == 206
                await asyncio.gather(*list(gate._focusing.values()), return_exceptions=True)
                # None of the sent focuses may have jumped to eof_start!
                assert all(f["position"] < eof_start for f in _focuses(opening)), _focuses(opening)
            finally:
                main.cancel()
                await asyncio.gather(main, return_exceptions=True)
        await gate.close()
        await state.qbit.aclose()

    asyncio.run(run())


# =============================================================================
# P1-4: Two-tier MKV Cues & SeekHead hints + OSError -> None
# =============================================================================


def test_p1_4_mkv_and_avi_return_none_on_oserror(tmp_path: Path) -> None:
    """Missing/unreadable MKV and AVI files must return None (unknown), never [] (false index_ready=True)."""
    missing_mkv = partial.PartialFile("e5" * 20, 0, tmp_path / "missing.mkv", 10 * 4096, 0, 4096)
    missing_avi = partial.PartialFile("e6" * 20, 0, tmp_path / "missing.avi", 10 * 4096, 0, 4096)
    pieces = [partial.HAVE] * 10
    assert partial.mkv_ranges(missing_mkv, pieces) is None
    assert partial.avi_ranges(missing_avi, pieces) is None
    assert partial.readiness(missing_mkv, pieces)["index_ready"] is False
    assert partial.readiness(missing_avi, pieces)["index_ready"] is False


def test_p1_4_two_tier_mkv_hint_and_post_opening_cues_without_slowing_initial_play(tmp_path: Path,
                                                                                   monkeypatch) -> None:
    """mkv_hint locates tail Tags beyond the 2-piece guess; Cues stays out of required_index and opening()/gate_pieces()
    (zero slowdown to 0:00 Play) and is prioritized immediately via seek_index right after the opening completes."""
    monkeypatch.setattr(partial, "_ranges", {})
    piece = 1024
    size = 100 * piece
    path = tmp_path / "film.mkv"
    cues_at, tags_at = mkvmerge_like(path, size, tags_at_end=True)
    pf = partial.PartialFile("f7" * 20, 0, path, size, 0, piece)

    # Only piece 0 (SeekHead) on disk: Tags and Cues at tail are missing
    head_only = [partial.HAVE] + [0] * 99
    assert partial.mkv_ranges(pf, head_only) is None
    hints = partial.mkv_hint(pf, head_only)
    assert hints is not None
    assert any(a == tags_at for a, _ in hints), f"mkv_hint must include missing Tags offset {tags_at}: {hints}"
    assert all(a != cues_at for a, _ in hints), "Cues must NOT be in Tier-1 mkv_hint"
    assert partial.focus_ranges(pf, head_only) == hints

    cues = partial.seek_ranges(pf, head_only)
    assert cues and any(a == cues_at for a, _ in cues), f"seek_ranges must locate Cues at {cues_at}: {cues}"

    # Verify two-tier scheduling in opening_engine.plan:
    span = plan.Span(offset=0, size=size, piece_length=piece, num_pieces=100)
    cues_piece = pf.piece(cues_at)
    tags_piece = pf.piece(tags_at)
    assert cues_piece < tags_piece

    focus = plan.Focus(file=0, index=[(tags_at, size)], seek_index=cues, need=4 * piece,
                       position=0, bitrate=piece, bitrate_known=True)
    have = [False] * 100
    # 1) While opening is missing: Cues is NOT in opening(), gate_pieces(), or plan()!
    assert cues_piece not in plan.opening(span, focus)
    gated = plan.gate_pieces({0: focus}, {0: span}, have, 0.0)
    assert gated is not None and cues_piece not in gated and tags_piece in gated
    opening_plan = plan.plan(span, focus, have, 0.0)
    assert cues_piece not in opening_plan and tags_piece in opening_plan

    # 2) Once opening (pieces 0..3) and Tags arrive: Cues immediately gets top deadline priority!
    for p in (*range(4), *range(tags_piece, 100)):
        have[p] = True
    assert not plan.in_opening(span, focus, have, 0.0)
    post_plan = plan.plan(span, focus, have, 0.0)
    assert cues_piece in post_plan, "Cues must be prioritized right after opening completes"
    assert post_plan[cues_piece] <= 1.0, "Cues gets immediate post-opening deadline for fast seeking"


@needs_libtorrent
def test_p1_4_real_engine_fetches_mkv_cues_right_after_opening_for_fast_seeking(tmp_path: Path) -> None:
    """Real libtorrent: on a growing MKV whose Cues sit near EOF (outside the 2-piece tail), Cues is NOT fetched
    before the opening completes (zero 0:00 slowdown) and IS fetched right after opening completes via seek_index."""
    piece = 64 * KiB
    size = 8 * MiB  # 128 pieces
    made = make(tmp_path / "seeds", "SliceC.MkvCues.P14", [size], piece=piece)
    run = Running(tmp_path / "engine", None)
    seeder = None
    try:
        e = run.engine
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="c", play=True)
        # Cues at piece 120 (8 pieces before EOF), Tags at piece 127 (last piece), opening = pieces 0..7
        cues_range = [120 * piece, 121 * piece]
        tags_range = [127 * piece, size]
        e.focus(key, {
            "file": 0,
            "index": [tags_range],
            "seek_index": [cues_range],
            "need": 8 * piece,
            "position": 0,
            "bitrate": 64 * KiB,
            "playing": False,
        })
        entry = e.entry(key)
        until(lambda: entry.gated, 15, what="opening gate engaged")
        assert 120 not in entry.gated_pieces and 127 in entry.gated_pieces, "Cues stays out of opening gate"

        seeder = Seeder(tmp_path / "seeds", made, rate=2 * MiB)
        run.connected(key, seeder)
        # Opening + Tags finish, gate lifts, and Cues (piece 120) lands immediately while middle pieces are still 0
        until(lambda: (have := _have(run, key)) and all(have[p] for p in (*range(8), 127, 120)),
              30, what="opening, Tags, and post-opening Cues all downloaded")
    finally:
        run.close()
        if seeder is not None:
            seeder.close()


# =============================================================================
# Round 2 review regressions (Blocking #1, #2, #3 + minor hardening)
# =============================================================================


def test_r2_checking_resume_data_never_skips_file_prio_or_recheck() -> None:
    """Blocking #1: after q.add(stopped=true, skip_checking=false), qBittorrent often reports ``checkingResumeData``
    on the first info() poll. That must NOT match active data-checking states (checkingDL/checkingUP) and must NEVER
    skip filePrio (unwanted=0) or /recheck."""

    class ResumeDataQbit(handover.Qbit):
        def __init__(self, resume_polls: int = 2) -> None:
            super().__init__("http://qbit", "u", "p")
            self.rows: dict[str, dict[str, Any]] = {}
            self.calls: list[tuple[str, dict[str, str]]] = []
            self.resume_polls = resume_polls
            self.recheck_polls = 2

        def info(self, key: str) -> dict[str, Any] | None:
            row = self.rows.get(key)
            if row is None:
                return None
            if row["state"] == "checkingResumeData":
                if self.resume_polls > 0:
                    self.resume_polls -= 1
                else:
                    row["state"] = "stoppedDL"
            elif row["state"] == "checkingDL":
                if self.recheck_polls > 0:
                    self.recheck_polls -= 1
                else:
                    row["state"] = "stoppedUP"
                    row["progress"] = 1.0
            return dict(row)

        def add(self, torrent: bytes, fields: dict[str, str]) -> None:
            self.calls.append(("add", dict(fields)))
            self.rows["ab" * 20] = {"state": "checkingResumeData", "progress": 0.0}

        def form(self, path: str, fields: dict[str, str]) -> bytes:
            self.calls.append((path, dict(fields)))
            if path.endswith("recheck"):
                self.rows["ab" * 20]["state"] = "checkingDL"
            elif path.endswith("start"):
                self.rows["ab" * 20]["state"] = "stalledUP"
            return b""

    job = handover.Job("ab" * 20, b"t", "/downloads", "clearstream", [1, 2], "recheck")

    # 1) Fresh add: qBit reports checkingResumeData for 2 polls, then stoppedDL
    q1 = ResumeDataQbit(resume_polls=2)
    res1 = handover.hand_over(q1, job, wait=10.0, poll=0.25, sleep=lambda _s: None)
    assert res1["outcome"] == "handed_over"
    paths1 = [p for p, _ in q1.calls]
    assert paths1 == ["add", "/api/v2/torrents/filePrio", "/api/v2/torrents/recheck", "/api/v2/torrents/start"]

    # 2) Fresh add where checkingResumeData lingers past RECHECK_START_WAIT: still runs filePrio + recheck!
    q2 = ResumeDataQbit(resume_polls=999)
    res2 = handover.hand_over(q2, job, wait=10.0, poll=0.25, sleep=lambda _s: None)
    assert res2["outcome"] == "handed_over"
    paths2 = [p for p, _ in q2.calls]
    assert paths2 == ["add", "/api/v2/torrents/filePrio", "/api/v2/torrents/recheck", "/api/v2/torrents/start"]

    # 3) Retry (not fresh_add) while qBit reports checkingResumeData -> stoppedDL: must NOT skip filePrio/recheck
    q3 = ResumeDataQbit(resume_polls=1)
    q3.rows["ab" * 20] = {"state": "checkingResumeData", "progress": 0.0}
    res3 = handover.hand_over(q3, job, wait=10.0, poll=0.25, sleep=lambda _s: None)
    assert res3["outcome"] == "handed_over"
    paths3 = [p for p, _ in q3.calls]
    assert paths3 == ["/api/v2/torrents/filePrio", "/api/v2/torrents/recheck", "/api/v2/torrents/start"]


@needs_libtorrent
def test_r2_handover_toctou_aborts_cleanly_and_post_handed_over_error_prevents_split_brain(tmp_path: Path) -> None:
    """Blocking #2:
    (a) A concurrent set_file_priority(Ep2, 1) landing during metainfo() before entry.job is attached clears
        completion_on; _hand_over_once re-checks completion_on atomically under entry.lock and aborts without calling
        q.add().
    (b) If forwarding entry.handover_prios hits a transient QbitError AFTER outcome == 'handed_over', the engine
        ALWAYS drops its handle and entry so libtorrent can never resume alongside qBittorrent (zero split-brain)."""
    piece = 64 * KiB
    sizes = [512 * KiB, 512 * KiB]
    made = make(tmp_path / "seeds", "SliceC.R2.Handover", sizes, piece=piece)
    run = Running(tmp_path / "engine", None)
    seeder = None
    try:
        e = run.engine
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="c", play=True)
        e.set_file_priority(key, [1], 0)
        e.focus(key, {"file": 0, "index": [], "need": 128 * KiB, "position": 0, "playing": True})
        seeder = Seeder(tmp_path / "seeds", made, rate=4 * MiB)
        run.connected(key, seeder)
        entry = e.entry(key)
        until(lambda: entry.completion_on > 0, 30, what="Ep1 complete")
        seeder.close()
        seeder = None

        # (a) TOCTOU: inject set_file_priority([1], 1) inside metainfo() (between release() and entry.lock)
        added_calls: list[str] = []

        class NeverAddQbit(handover.Qbit):
            def __init__(self) -> None:
                super().__init__("http://qbit", "u", "p")

            def login(self) -> None:
                pass

            def info(self, k: str) -> dict[str, Any] | None:
                return None

            def add(self, torrent: bytes, fields: dict[str, str]) -> None:
                added_calls.append("add")

        e.cfg.qbit = NeverAddQbit()
        real_metainfo = e.metainfo

        def racing_metainfo(k: str) -> bytes:
            raw = real_metainfo(k)
            e.set_file_priority(k, [1], 1)  # Ep2 enabled right before job creation!
            return raw

        e.metainfo = racing_metainfo  # type: ignore[method-assign]
        assert entry.claim.take()
        try:
            e._hand_over_once(key, entry)
        finally:
            entry.claim.give()
            e.metainfo = real_metainfo  # type: ignore[method-assign]
        assert added_calls == [], "TOCTOU: concurrent Ep2 selection must abort handover before q.add()"
        assert entry.completion_on == 0 and key in e.entries and entry.handle.is_valid()

        # (b) Post-handed_over transient QbitError while forwarding handover_prios must STILL drop engine handle!
        e.set_file_priority(key, [1], 0)
        until(lambda: list(entry.handle.get_file_priorities()) == [4, 0], 15, what="Ep2 back to 0")
        entry.completion_on = int(time.time())
        in_recheck = threading.Event()
        finish_recheck = threading.Event()

        class FlakyForwardQbit(handover.Qbit):
            def __init__(self) -> None:
                super().__init__("http://qbit", "u", "p")
                self.rows: dict[str, dict[str, Any]] = {}

            def login(self) -> None:
                pass

            def info(self, k: str) -> dict[str, Any] | None:
                return dict(self.rows[k]) if k in self.rows else None

            def add(self, torrent: bytes, fields: dict[str, str]) -> None:
                self.rows[key] = {"state": "stoppedDL", "progress": 0.0}

            def form(self, path: str, fields: dict[str, str]) -> bytes:
                if path.endswith("recheck"):
                    self.rows[key]["state"] = "checkingDL"
                    in_recheck.set()
                    assert finish_recheck.wait(15)
                    self.rows[key]["state"] = "stoppedUP"
                    self.rows[key]["progress"] = 1.0
                elif path.endswith("start"):
                    self.rows[key]["state"] = "stalledUP"
                elif path.endswith("filePrio") and fields.get("priority") == "1":
                    raise handover.QbitError("transient 502 while forwarding Ep2 priority")
                return b""

        e.cfg.qbit = FlakyForwardQbit()
        assert entry.claim.take()
        worker = threading.Thread(target=lambda: (e._hand_over_once(key, entry), entry.claim.give()), daemon=True)
        worker.start()
        assert in_recheck.wait(15), "handover entered recheck"
        e.set_file_priority(key, [1], 1)  # queued into entry.handover_prios
        finish_recheck.set()
        worker.join(15)
        assert not worker.is_alive(), "the hand-over finished"
        assert key not in e.entries, "post-handed_over QbitError must still remove engine entry (no split-brain)"
        # Day 39 (KNOWN-FLAKES): ses.remove_torrent() is asynchronous: the handle turns invalid only once libtorrent's
        # session thread takes the removal, which under load came after this check (about 1 run in 8 failed with
        # is_valid() still True). The removal was asked for; wait for libtorrent to do it, as the r6 and warm tests do.
        until(lambda: not entry.handle.is_valid(), 15,
              what="engine handle removed from libtorrent once qBit owns the files")
    finally:
        run.close()
        if seeder is not None:
            seeder.close()


def test_r2_unprobed_opening_runs_first_segment_bytes_off_event_loop(tmp_path: Path, monkeypatch) -> None:
    """Blocking #3: unprobed partial.opening() runs first_segment_bytes() in asyncio.to_thread(), never on the loop."""
    from app import transcode
    from tests.helpers import until as async_until

    monkeypatch.setattr(partial, "_ranges", {})
    monkeypatch.setattr(transcode, "_partial_raw", transcode.OrderedDict())
    qbit, opening = NotingQbit(), FakeOpening()
    digest = "c8" * 20
    state = _engine_state(qbit, opening)
    piece = 2 * MiB
    size = 64 * MiB
    path = tmp_path / "big.mkv"
    path.write_bytes(b"X" * 64)
    pf = partial.PartialFile(digest, 0, path, size, 0, piece)
    seen_threads: list[int] = []
    real_fsb = partial.first_segment_bytes

    def spy_fsb(p: Any, pcs: list[int]) -> int:
        seen_threads.append(threading.get_ident())
        return real_fsb(p, pcs)

    monkeypatch.setattr(partial, "first_segment_bytes", spy_fsb)

    async def run() -> None:
        loop_tid = threading.get_ident()
        await state.qbit.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
        opening.row(digest)
        opening.files[digest] = [{"index": 0, "name": "big.mkv", "size": size, "priority": 1}]
        opening.pieces[digest] = [2] + [0] * 31
        gate = partial.gate_for(state)
        gate.warm = lambda _pf: None
        await partial.opening(state, pf, 4_000_000, focus=True)
        await async_until(lambda: _focuses(opening), timeout=PATIENT)
        assert seen_threads, "first_segment_bytes was called"
        assert all(tid != loop_tid for tid in seen_threads), "first_segment_bytes must run off the asyncio event loop"
        await gate.close()
        assert not gate._readers, "Gate.close() clears _readers"
        await state.qbit.aclose()

    asyncio.run(run())


def test_r2_minor_zero_byte_mkv_and_save_resume_failed_alert(tmp_path: Path) -> None:
    """Minor #1 & #3: 0-byte unflushed MKV returns None (not false index_ready=True), and
    save_resume_data_failed_alert marks flush failed instead of flushed=True."""
    import importlib.util
    import sys
    from types import ModuleType
    from types import SimpleNamespace as NS
    from unittest.mock import patch

    empty = tmp_path / "unflushed.mkv"
    empty.write_bytes(b"")
    pf = partial.PartialFile("d9" * 20, 0, empty, 10 * 4096, 0, 4096)
    assert partial.mkv_ranges(pf, [partial.HAVE] * 10) is None
    assert partial.readiness(pf, [partial.HAVE] * 10)["index_ready"] is False

    # Verify save_resume_data_failed_alert sets event.failed=True so release() reports flushed=False
    class FakeFailedAlert:
        def __init__(self, handle: object) -> None:
            self.handle = handle

    lt_stub = ModuleType("libtorrent")
    lt_stub.torrent_flags = NS(paused=1, auto_managed=2, sequential_download=4, upload_mode=8)
    lt_stub.save_resume_flags_t = NS(flush_disk_cache=1)
    lt_stub.status_flags_t = NS(query_pieces=1)
    lt_stub.metadata_received_alert = type("M", (), {})
    lt_stub.listen_succeeded_alert = type("L", (), {})
    lt_stub.save_resume_data_alert = type("S", (), {})
    lt_stub.save_resume_data_failed_alert = FakeFailedAlert
    lt_stub.storage_moved_alert = type("SM", (), {})
    lt_stub.storage_moved_failed_alert = type("SMF", (), {})
    lt_stub.torrent_finished_alert = type("TF", (), {})
    lt_stub.file_prio_alert = type("FP", (), {})  # (bugfinder #167: the guard reads the 0s back when a job lands)
    lt_stub.torrent_deleted_alert = type("TD", (), {})  # Day 37: _alert reads both (leftover.py)
    lt_stub.torrent_delete_failed_alert = type("TDF", (), {})
    name = "opening_engine._r2_failed_alert_test"
    path = Path(__file__).resolve().parents[1] / "opening_engine" / "engine.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"libtorrent": lt_stub, name: mod}):
        spec.loader.exec_module(mod)
        eng = mod.Engine.__new__(mod.Engine)
        eng.lock = threading.RLock()
        eng.entries = {}
        k = "aa" * 20

        class FakeHandle:
            def save_resume_data(self, _flags: int) -> None:
                eng._alert(FakeFailedAlert(self))

            def info_hash(self) -> str:
                return k

            def pause(self) -> None:
                pass

            def status(self, _flags: int = 0) -> Any:
                return NS(pieces=[True], total_wanted=100, total_wanted_done=100)

        eng.entries[k] = mod.Entry(FakeHandle(), "c", 0, True)
        res = eng.release(k)
        assert res["flushed"] is False, "save_resume_data_failed_alert must report flushed=False"
        assert not eng.entries[k].saves


@needs_libtorrent
def test_loopback_running_binds_ipv4_only_and_never_hits_unreachable_tracker_announce(
    tmp_path: Path, caplog: Any,
) -> None:
    """CI Zero-Flake Slice 2 regression: engine_swarm.Running binds strictly to IPv4 127.0.0.1:0 (never dual-stack
    'lo:0' which creates a [::1] endpoint that fails against the IPv4-only Tracker with 'unreachable' and trips
    libtorrent's 31 s backoff), waits for listening+unpaused before returning, and never logs unreachable announces."""
    import logging

    caplog.set_level(logging.WARNING, logger="opening_engine")
    with engine_swarm.swarm(tmp_path, [512 * KiB], rate=4 * MiB, name="Slice2.IPv4.Only", piece=64 * KiB) as (
            run, film, seeder, tracker):
        e = run.engine
        assert seeder.ses.is_listening() and seeder.port > 0
        assert e.kill.up and not e.ses.is_paused() and e.ses.is_listening() and e.ses.listen_port() > 0
        settings = e.ses.get_settings()
        assert settings["listen_interfaces"] == "127.0.0.1:0"
        assert settings["outgoing_interfaces"] == "127.0.0.1"
        assert settings["allow_multiple_connections_per_ip"] is True

        key = e.add(torrent=None, magnet=film.magnet(), save_path="", category="c", play=True)
        until(lambda: tracker.heard(key, run), 15, what="tracker heard IPv4 announce")
        until(lambda: (p := e.piece_states(key)) and all(s == 2 for s in p), 30, what="download completed")

        entry = e.entry(key)
        for tr in entry.handle.trackers():
            for ep in tr.get("endpoints", []):
                assert "::" not in str(ep.get("local_address", "")), f"unexpected IPv6 endpoint: {ep}"
                assert ep.get("fails", 0) == 0, f"unexpected tracker endpoint failure: {ep}"
        unreachable = [r.getMessage() for r in caplog.records if "unreachable" in r.getMessage().lower()]
        assert unreachable == [], f"unexpected unreachable tracker alert: {unreachable}"

