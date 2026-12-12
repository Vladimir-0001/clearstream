"""Riptide Neon speed slice: opening focus gate, pre-probe two-stage gating, fast-opening session defaults, and
zero-priority deadline piece recovery (docs/OPENING-ENGINE.md).

Pure unit tests run without libtorrent; real-engine tests use tests/engine_swarm.py on loopback (127.0.0.1 only).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from opening_engine import plan
from tests.engine_swarm import KiB, MiB, Running, Seeder, make, needs_libtorrent, quiet_tick, until

# --- pure unit tests: plan.parse_focus & plan.gate_pieces ---


def test_parse_focus_tracks_bitrate_known() -> None:
    pre = plan.parse_focus({"file": 0, "need": 24 * MiB}, None)
    assert pre.bitrate_known is False
    assert pre.need == 24 * MiB

    zero = plan.parse_focus({"file": 0, "need": 24 * MiB, "bitrate": 0}, pre)
    assert zero.bitrate_known is False

    probed = plan.parse_focus({"file": 0, "need": 8 * MiB, "bitrate": 650_000}, pre)
    assert probed.bitrate_known is True
    assert probed.bitrate == 650_000.0

    follow = plan.parse_focus({"file": 0, "need": 8 * MiB, "playing": True}, probed)
    assert follow.bitrate_known is True

    guessed = plan.Focus(file=0, guessed=True, bitrate_known=True)
    fresh = plan.parse_focus({"file": 0, "need": 24 * MiB}, guessed)
    assert fresh.bitrate_known is False


def test_gate_pieces_stages_pre_probe_need_at_3mib_then_8mib_then_widens() -> None:
    plen = 4 * MiB
    span = plan.Span(offset=0, size=128 * MiB, piece_length=plen, num_pieces=32)
    index = [(0, 64 * KiB), (128 * MiB - 64 * KiB, 128 * MiB)]
    pre = plan.Focus(file=0, index=index, need=24 * MiB, position=0, bitrate_known=False)
    have = [False] * 32

    # Stage 1 (pre-probe): focuses FAST_NEED (3 MiB -> piece 0) + tail index (piece 31), NOT pieces 1..5
    stage1 = plan.gate_pieces({0: pre}, {0: span}, have, 100.0)
    assert stage1 == {0, 31}

    # Once Stage 1 lands without a bitrate update, widens to Stage 2 (DEFAULT_NEED 8 MiB -> pieces 0, 1) + tail (31)
    for p in (0, 31):
        have[p] = True
    stage2 = plan.gate_pieces({0: pre}, {0: span}, have, 100.5)
    assert stage2 == {0, 1, 31}

    # Once Stage 2 lands (still unprobed), widens to full 24 MiB (pieces 0..5) + tail (31)
    have[1] = True
    stage3 = plan.gate_pieces({0: pre}, {0: span}, have, 101.0)
    assert stage3 == {0, 1, 2, 3, 4, 5, 31}

    # Once bitrate is known and drops need to 8 MiB (or 3 MiB), opening is already done -> None (lift gate)
    probed = plan.Focus(file=0, index=index, need=8 * MiB, position=0, bitrate=500_000, bitrate_known=True)
    assert plan.gate_pieces({0: probed}, {0: span}, have, 102.0) is None


def test_gate_pieces_returns_none_when_playing_or_past_opening_or_complete() -> None:
    span = plan.Span(offset=0, size=32 * MiB, piece_length=MiB, num_pieces=32)
    have = [False] * 32
    assert plan.gate_pieces({}, {}, have, 0.0) is None

    playing = plan.Focus(file=0, need=8 * MiB, playing=True, bitrate_known=True)
    assert plan.gate_pieces({0: playing}, {0: span}, have, 0.0) is None

    past = plan.Focus(file=0, need=8 * MiB, position=8 * MiB, playing=False, bitrate_known=True)
    assert plan.gate_pieces({0: past}, {0: span}, have, 0.0) is None

    done_have = [True] * 32
    waiting = plan.Focus(file=0, need=8 * MiB, position=0, playing=False, bitrate_known=True)
    assert plan.gate_pieces({0: waiting}, {0: span}, done_have, 0.0) is None


def test_gate_pieces_merges_two_file_openings() -> None:
    plen = MiB
    s0 = plan.Span(offset=0, size=16 * MiB, piece_length=plen, num_pieces=32)
    s1 = plan.Span(offset=16 * MiB, size=16 * MiB, piece_length=plen, num_pieces=32)
    w0 = plan.Focus(file=0, index=[(0, 64 * KiB)], need=2 * MiB, bitrate_known=True)
    w1 = plan.Focus(file=1, index=[(0, 64 * KiB)], need=2 * MiB, bitrate_known=True)
    got = plan.gate_pieces({0: w0, 1: w1}, {0: s0, 1: s1}, [False] * 32, 0.0)
    assert got == {0, 1, 16, 17}


# --- deterministic regressions: production 7e460ea6 priority=0 recovery & staggered deadline preservation ---


def test_raise_restores_zero_priority_deadline_piece_only_for_wanted_file() -> None:
    """Production 7e460ea6 + round 2 review (#5): ``_raise`` re-issues ``set_piece_deadline`` with remaining ms when
    a wanted piece drops to priority 0, skips pieces just given a deadline in ``sets`` (never clobbers staggered
    read-ahead deadlines to 0 ms after ``_ungate``), raises prio<7 to 7, and leaves unwanted pieces at 0."""
    import importlib.util
    import sys
    from types import ModuleType
    from types import SimpleNamespace as NS
    from unittest.mock import patch

    lt_stub = ModuleType("libtorrent")
    lt_stub.torrent_flags = NS(paused=1, auto_managed=2, sequential_download=4, upload_mode=8)
    lt_stub.save_resume_flags_t = NS(flush_disk_cache=1)
    name = "opening_engine._neon_raise_test"
    path = Path(__file__).resolve().parents[1] / "opening_engine" / "engine.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"libtorrent": lt_stub, name: mod}):
        spec.loader.exec_module(mod)

    deadlines_set: list[tuple[int, int]] = []
    prios_set: list[tuple[int, int]] = []

    class FakeHandle:
        def set_piece_deadline(self, p: int, ms: int) -> None:
            deadlines_set.append((p, ms))

        def piece_priority(self, p: int, prio: int) -> None:
            prios_set.append((p, prio))

    prios = [0] * 30
    prios[24] = 4  # dropped from 7 to 4
    prios[25] = 7  # already at top priority
    have = [False] * 30
    have[26] = True  # already downloaded

    mod.Engine._raise(
        FakeHandle(),
        dead={5: 90.0, 22: 105.0, 23: 90.0, 24: 100.0, 25: 100.0, 26: 100.0, 27: 103.0},
        have=have,
        allowed={22, 23, 24, 25, 26, 27},
        prios=prios,
        now=100.0,
        skip={27},  # just given a staggered deadline in sets: must not be clobbered
    )
    assert deadlines_set == [(22, 5000), (23, 0)], "future piece keeps remaining ms; overdue gets 0; skipped untouched"
    assert prios_set == [(24, mod.TOP_PRIORITY)], "wanted piece at priority 4 raised back to 7"


# --- real libtorrent 2.0.11 tests ---


def _have(run: Running, key: str) -> list[bool]:
    return [s == 2 for s in run.engine.piece_states(key)]


@needs_libtorrent
def test_opening_focus_gate_concentrates_uneven_swarm_and_continues_after_lift(tmp_path: Path) -> None:
    """On an uneven swarm (fast + slow seeders), the opening focus gate keeps non-opening pieces at priority 0 so
    libtorrent concentrates on the opening without spraying bandwidth across later pieces, never reports false
    completion while gated, lifts cleanly once the opening lands, keeps peers connected, and downloads the rest."""
    piece = 512 * KiB
    size = 16 * MiB
    made = make(tmp_path / "seeds", "Neon.Gate.Film.mp4", [size], piece=piece)
    run = Running(tmp_path / "engine", None)
    seeders: list[Seeder] = []
    try:
        e = run.engine
        e.ses.apply_settings({"allow_multiple_connections_per_ip": True})
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
        index = [[0, 64 * KiB], [size - 64 * KiB, size]]
        e.focus(key, {"file": 0, "index": index, "need": 2 * MiB, "position": 0, "bitrate": 500_000, "playing": False})

        entry = e.entry(key)
        until(lambda: entry.gated, 15, what="opening focus gate engaged")
        info_gated = e.info(key, entry)
        assert info_gated["progress"] < 1.0
        assert info_gated["state"] not in ("stalledUP", "uploading")

        # 2 fast seeders + 4 slow seeders (connect slow first)
        for rate in (8 * KiB, 8 * KiB, 8 * KiB, 8 * KiB, MiB, MiB):
            s = Seeder(tmp_path / "seeds", made, rate=rate)
            seeders.append(s)
            run.connected(key, s)

        opening_pcs = {0, 1, 2, 3, made.num_pieces - 1}
        # Capture the piece map inside the predicate so post-lift downloads on a loaded worker never race the read.
        have_at_ready = until(
            lambda: (have := _have(run, key)) and all(have[p] for p in opening_pcs) and have,
            60,
            what="opening complete",
        )
        non_opening_at_ready = sum(1 for p, ok in enumerate(have_at_ready) if ok and p not in opening_pcs)
        assert non_opening_at_ready <= 2, f"gate leaked {non_opening_at_ready} non-opening pieces before ready"

        # Gate lifts cleanly and copy continues downloading the rest without false completion or peer drop
        until(lambda: not entry.gated, 15, what="opening focus gate lifted")
        e.focus(key, {"file": 0, "index": index, "need": 2 * MiB, "position": 0, "bitrate": 500_000, "playing": True})
        until(lambda: entry.completion_on > 0 and all(_have(run, key)), 90, what="full copy completed after lift")
    finally:
        run.close()
        for s in seeders:
            s.close()


@needs_libtorrent
def test_opening_focus_gate_preserves_pack_file_selection_after_lift(tmp_path: Path) -> None:
    """In a multi-file season pack with one episode selected, lifting the opening focus gate restores ONLY the
    selected episode to priority 4 and leaves unselected episodes at priority 0 through completion."""
    piece = 64 * KiB
    straddle = piece // 2
    sizes = [2 * MiB + straddle, 4 * MiB, 2 * MiB]
    made = make(tmp_path / "seeds", "Neon.Gate.Pack.S01", sizes, piece=piece)
    run = Running(tmp_path / "engine", None)
    seeder = None
    try:
        e = run.engine
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
        e.set_file_priority(key, [0, 2], 0)
        e.focus(key, {"file": 1, "index": [[0, 64 * KiB]], "need": MiB, "position": 0, "bitrate": 500_000,
                      "playing": False})

        entry = e.entry(key)
        until(lambda: entry.gated, 15, what="pack gate engaged")
        files_gated = e.files(key)
        assert [f["priority"] for f in files_gated] == [0, 1, 0], "files() reflects intended pack selection while gated"

        seeder = Seeder(tmp_path / "seeds", made, rate=2 * MiB)
        run.connected(key, seeder)

        first = sizes[0] // piece
        last = (sizes[0] + sizes[1] - 1) // piece
        e02_pcs = set(range(first, last + 1))

        until(lambda: not entry.gated, 30, what="pack gate lifted after opening")
        until(lambda: (have := _have(run, key)) and all(have[p] for p in e02_pcs), 60, what="selected episode complete")

        have_final = _have(run, key)
        unselected_downloaded = [p for p, ok in enumerate(have_final) if ok and p not in e02_pcs]
        assert unselected_downloaded == [], f"unselected pack pieces leaked after gate lift: {unselected_downloaded}"
        h = entry.handle
        assert list(h.get_file_priorities()) == [0, 4, 0]
    finally:
        run.close()
        if seeder is not None:
            seeder.close()


@needs_libtorrent
def test_opening_focus_gate_lifts_at_safety_cap_and_ungates_on_pause(tmp_path: Path, monkeypatch: Any) -> None:
    """An incomplete swarm where opening pieces never arrive lifts the gate at GATE_MAX_S so the rest of the copy
    isn't starved forever, and pausing a gated copy ungates it first so resume data never saves gated zeros."""
    from opening_engine import engine as engine_mod

    monkeypatch.setattr(engine_mod, "GATE_MAX_S", 2.0)
    made = make(tmp_path / "seeds", "Neon.Gate.Cap.mp4", [16 * MiB], piece=512 * KiB)
    run = Running(tmp_path / "engine", None)
    try:
        e = run.engine
        # 1) Safety cap lifts gate when no peers exist
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
        e.focus(key, {"file": 0, "index": [[0, 64 * KiB]], "need": 2 * MiB, "position": 0, "bitrate": 500_000,
                      "playing": False})
        entry = e.entry(key)
        until(lambda: entry.gated, 15, what="gate engaged")
        until(lambda: not entry.gated, 15, what="gate lifted at GATE_MAX_S safety cap")
        h = entry.handle
        until(lambda: h.piece_priority(made.num_pieces // 2) > 0, 15, what="non-opening piece restored after cap")

        # 2) Pausing a gated copy ungates immediately
        made2 = make(tmp_path / "seeds", "Neon.Gate.Pause.mp4", [16 * MiB], piece=512 * KiB, seed=2)
        monkeypatch.setattr(engine_mod, "GATE_MAX_S", 25.0)
        key2 = e.add(torrent=made2.torrent, magnet=None, save_path="", category="", play=True)
        e.focus(key2, {"file": 0, "index": [[0, 64 * KiB]], "need": 2 * MiB, "position": 0, "bitrate": 500_000,
                       "playing": False})
        entry2 = e.entry(key2)
        until(lambda: entry2.gated, 15, what="second gate engaged")
        e.pause(key2, True)
        assert not entry2.gated, "pause(stop=True) ungated immediately"
        until(lambda: entry2.handle.piece_priority(made2.num_pieces // 2) > 0, 15, what="pieces restored before pause")
    finally:
        run.close()


# --- Round 2 review regressions (Blocking #1, #2, #3A, Medium #4, #6) ---


@needs_libtorrent
def test_stale_torrent_finished_alert_after_gate_lift_never_sets_completion_on(tmp_path: Path) -> None:
    """Blocking #1: if the opening completes while gated (queueing ``torrent_finished_alert``) and ``focus(playing)``
    lifts the gate before ``_pump()`` drains alerts, ``_alert()`` verifies wanted pieces and ignores the stale alert
    instead of setting ``completion_on`` on a ~15%-downloaded copy."""
    piece = 512 * KiB
    size = 16 * MiB
    made = make(tmp_path / "seeds", "Neon.Stale.Finished.mp4", [size], piece=piece)
    run = Running(tmp_path / "engine", None)
    seeder = None
    try:
        e = run.engine
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
        index = [[0, 64 * KiB], [size - 64 * KiB, size]]
        e.focus(key, {"file": 0, "index": index, "need": 2 * MiB, "position": 0, "bitrate": 500_000, "playing": False})
        entry = e.entry(key)
        until(lambda: entry.gated, 15, what="gate engaged")

        # Pause tick so torrent_finished_alert stays queued in libtorrent while we lift the gate via focus()
        quiet_tick(e)
        seeder = Seeder(tmp_path / "seeds", made, rate=4 * MiB)
        run.connected(key, seeder)
        opening_pcs = {0, 1, 2, 3, made.num_pieces - 1}
        until(lambda: (have := _have(run, key)) and all(have[p] for p in opening_pcs), 30, what="opening downloaded")
        until(lambda: entry.handle.status().is_finished, 15, what="libtorrent queued torrent_finished_alert")

        # Lift the gate BEFORE pumping alerts (reproduces focus/pause/cap winning the race against _pump)
        e.focus(key, {"file": 0, "index": index, "need": 2 * MiB, "position": 0, "bitrate": 500_000, "playing": True})
        assert not entry.gated
        e._pump()
        assert entry.completion_on == 0, "stale torrent_finished_alert must not mark an incomplete copy complete"
    finally:
        run.close()
        if seeder is not None:
            seeder.close()


@needs_libtorrent
def test_resume_data_never_persists_gated_piece_zeros_across_restart_or_fresh(tmp_path: Path) -> None:
    """Blocking #2: ``save_resume_data_alert`` strips gated ``piece_priorities`` for non-warm copies while keeping
    intended ``file_priorities``, ``_adopt``/``_swap`` clear stale ``piece_priorities`` from disk, and ``_refresh``
    does not gate while ``entry.fresh`` is pending."""
    import libtorrent as lt

    piece = 64 * KiB
    sizes = [2 * MiB, 4 * MiB, 2 * MiB]
    made = make(tmp_path / "seeds", "Neon.Resume.Gate.Pack", sizes, piece=piece)
    run = Running(tmp_path / "engine", None)
    try:
        e = run.engine
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
        e.set_file_priority(key, [0, 2], 0)
        e.focus(key, {"file": 1, "index": [[0, 64 * KiB]], "need": MiB, "position": 0, "bitrate": 500_000,
                      "playing": False})
        entry = e.entry(key)
        until(lambda: entry.gated, 15, what="pack gate engaged")

        # 1) Explicit resume save while gated must never serialize gated piece_priorities zeros
        resume_path = run.state / "resume" / f"{key}.resume"
        resume_path.unlink(missing_ok=True)
        entry.handle.save_resume_data(lt.save_resume_flags_t.flush_disk_cache)
        until(resume_path.exists, 15, what="resume written while gated")
        atp = lt.read_resume_data(resume_path.read_bytes())
        assert list(atp.piece_priorities) == [], "resume data must not persist gated piece_priorities zeros"
        assert list(atp.file_priorities) == [0, 4, 0], "resume data must keep intended pack file_priorities"

        # 2) _refresh never gates while entry.fresh is pending
        quiet_tick(e)
        e.pause(key, True)
        entry.fresh = str(run.downloads)
        e.pause(key, False)
        e._refresh(entry)
        assert not entry.gated, "pending fresh-handle swap must not engage the opening gate"
        entry.fresh = ""

        # 3) Even if a legacy resume file on disk has gated piece_priorities=0, restart clears them on load
        atp.piece_priorities = [0] * made.num_pieces
        atp.file_priorities = [0, 4, 0]
        corrupted = lt.write_resume_data_buf(atp)
        saved_resume_path = resume_path
    finally:
        run.close()

    saved_resume_path.write_bytes(corrupted)
    run2 = Running(tmp_path / "engine", None)
    try:
        e2 = run2.engine
        entry2 = until(lambda: e2.entries.get(key), 15, what="restored after restart")
        h2 = entry2.handle
        first = sizes[0] // piece
        mid = first + 20
        until(lambda: h2.piece_priority(mid) > 0, 15, what="restored episode piece not wedged at priority 0")
        assert list(h2.get_file_priorities()) == [0, 4, 0]
    finally:
        run2.close()


@needs_libtorrent
def test_info_never_reports_false_done_across_ungate_or_inflates_pack_progress(tmp_path: Path) -> None:
    """Blocking #3A + Medium #6: ``info()`` never reports ``progress=1.0`` or ``stalledUP`` during the async window
    right after ``_ungate()`` while libtorrent's ``total_wanted`` lags, and never uses ``st.total_done`` from an
    already-downloaded episode to inflate another episode's progress while gated."""
    piece = 256 * KiB
    sizes = [4 * MiB, 4 * MiB]
    made = make(tmp_path / "seeds", "Neon.Info.Pack", sizes, piece=piece)
    run = Running(tmp_path / "engine", None)
    seeder = None
    try:
        e = run.engine
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
        e.set_file_priority(key, [1], 0)
        seeder = Seeder(tmp_path / "seeds", made, rate=4 * MiB)
        run.connected(key, seeder)
        e01_pcs = range(0, sizes[0] // piece)
        until(lambda: (have := _have(run, key)) and all(have[p] for p in e01_pcs), 30, what="file 0 complete")
        seeder.close()
        seeder = None

        # Switch to file 1 while file 0 is already 100% on disk; stop tick and focus file 1 (gated, 0 bytes of E02).
        # Rapid back-to-back calls must build on priority_intent (not stale async get_file_priorities()), and we wait
        # for libtorrent's disk thread to apply [0, 4] before focusing with the tick stopped so async file_priority(1, 4)
        # cannot overwrite the gate's piece priorities while the tick's drift-recovery loop is paused.
        quiet_tick(e)
        entry = e.entry(key)
        entry.completion_on = 0
        e.set_file_priority(key, [0], 0)
        e.set_file_priority(key, [1], 1)
        assert entry.priority_intent == [0, 4], "rapid pack episode switch must preserve both file priority updates"
        until(lambda: list(entry.handle.get_file_priorities()) == [0, 4], 15, what="pack file priorities applied")
        e.focus(key, {"file": 1, "index": [[0, 64 * KiB]], "need": MiB, "position": 0, "bitrate": 500_000,
                      "playing": False})
        assert entry.gated
        until(lambda: entry.handle.piece_priority(25) == 0, 15, what="non-opening file 1 pieces gated to 0")

        # Medium #6: file 0's 4 MiB on disk must NOT inflate file 1's progress while gated
        info_gated = e.info(key, entry)
        assert info_gated["size"] == 4 * MiB
        assert info_gated["progress"] < 0.5, f"file 0 inflated gated file 1 progress: {info_gated}"
        assert info_gated["state"] not in ("stalledUP", "uploading")

        # Blocking #3A: let file 1's 1 MiB opening finish while gated so st.total_wanted == st.total_wanted_done,
        # then simulate the exact post-_ungate lag window (entry.gated=False before libtorrent updates total_wanted)
        seeder = Seeder(tmp_path / "seeds", made, rate=4 * MiB)
        run.connected(key, seeder)
        e02_open = range(sizes[0] // piece, (sizes[0] + MiB) // piece)
        until(lambda: (have := _have(run, key)) and all(have[p] for p in e02_open), 30, what="file 1 opening complete")
        until(lambda: entry.handle.status().is_finished, 15, what="libtorrent total_wanted_done == total_wanted")
        entry.gated = False
        info_lag = e.info(key, entry)
        assert info_lag["size"] == 4 * MiB
        assert info_lag["progress"] < 1.0, f"transient false progress=1.0 across ungate: {info_lag}"
        assert info_lag["state"] not in ("stalledUP", "uploading")
    finally:
        run.close()
        if seeder is not None:
            seeder.close()


@needs_libtorrent
def test_pre_probe_stage1_transitions_to_stage2_in_place_without_bouncing(tmp_path: Path) -> None:
    """Medium #4 + Riptide Neon v2 Slice 1: when pre-probe Stage 1 (3 MiB) and Stage 2 (8 MiB) finish while gated
    and trigger ``torrent_finished_alert``, ``_alert()`` transitions directly to the next stage in place instead of
    calling ``_ungate()`` and leaking priority-4 pieces past the opening."""
    piece = 512 * KiB
    size = 16 * MiB
    made = make(tmp_path / "seeds", "Neon.Stage.Bounce.mp4", [size], piece=piece)
    run = Running(tmp_path / "engine", None)
    seeder = None
    try:
        e = run.engine
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
        # Pre-probe focus: need=10 MiB (20 pieces), no bitrate -> Stage 1 gates FAST_NEED 3 MiB (6 pieces: 0..5)
        e.focus(key, {"file": 0, "index": [[0, 64 * KiB]], "need": 10 * MiB, "position": 0, "playing": False})
        entry = e.entry(key)
        until(lambda: entry.gated and entry.gated_pieces == frozenset(range(6)), 15, what="stage 1 engaged")

        quiet_tick(e)
        seeder = Seeder(tmp_path / "seeds", made, rate=4 * MiB)
        run.connected(key, seeder)
        until(lambda: (have := _have(run, key)) and all(have[p] for p in range(6)), 30, what="stage 1 complete")
        until(lambda: entry.handle.status().is_finished, 15, what="stage 1 torrent_finished_alert queued")

        # Pumping the alert must widen directly to Stage 2 (8 MiB: pieces 0..15) while staying gated with piece 30 at 0
        e._pump()
        assert entry.gated is True, "must stay gated on Stage 1 -> Stage 2 without ungating"
        assert entry.gated_pieces == frozenset(range(16)), f"expected Stage 2 (0..15), got {entry.gated_pieces}"
        assert entry.completion_on == 0
        assert entry.handle.piece_priority(30) == 0, "pieces past 8 MiB must stay at priority 0 (no bounce leak)"

        # Stage 2 -> Stage 3 (10 MiB: pieces 0..19) also transitions in place without bouncing
        until(lambda: (have := _have(run, key)) and all(have[p] for p in range(16)), 30, what="stage 2 complete")
        until(lambda: entry.handle.status().is_finished, 15, what="stage 2 torrent_finished_alert queued")
        e._pump()
        assert entry.gated is True, "must stay gated on Stage 2 -> Stage 3 without ungating"
        assert entry.gated_pieces == frozenset(range(20)), f"expected Stage 3 (0..19), got {entry.gated_pieces}"
        assert entry.completion_on == 0
        assert entry.handle.piece_priority(30) == 0, "pieces past 10 MiB must stay at priority 0 (no bounce leak)"
    finally:
        run.close()
        if seeder is not None:
            seeder.close()
