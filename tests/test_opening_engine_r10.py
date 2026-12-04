"""Day 29, the opening engine's round 10 (docs/OPENING-ENGINE.md "Round 10"): on real libtorrent 2.0 (tests/engine_swarm.py's
loopback swarm). A copy paused and resumed through the engine gets data again from its one seeder at once; a member's
delete during a hand-over a restart is finishing is never undone; shutdown never leaves a busy tick swapping handles
or restoring a copy after its pause; a parked copy's delete and retry hold under errors; a tick never starts a second
hand-over on a copy the first already let go."""

from __future__ import annotations

import contextlib
import functools
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from opening_engine import adopt
from tests import engine_swarm
from tests.engine_swarm import KiB, MiB, needs_libtorrent, until

pytestmark = needs_libtorrent


def _got(run: Any, key: str) -> int:
    return int(run.engine.entry(key).handle.status().total_wanted_done)


def _whole(run: Any, key: str) -> bool:
    return all(s == 2 for s in run.engine.piece_states(key) or [0])


# --- a resume after a pause (the P0 resume team) ---


def test_a_copy_paused_and_resumed_through_the_engine_gets_data_again_from_its_one_seeder(tmp_path: Path) -> None:
    """The P0 resume team (day 29, GET-AND-PLAY.md "Day 29: leaving the wait keeps downloading"): with production's
    flags, a Get & play copy paused through the engine and resumed (``/start``: ``handle.resume()``) got no byte in
    45 s in the kit's one-seeder swarm. Measured here (a probe, before): no data for 63 s, with a re-announce, with
    ``connect_peer`` to the seeder, with both, and with neither. Production's engine runs without the greedy settings,
    so libtorrent's ``min_reconnect_time`` is 60 s: the pause closed the seeder's connection, and libtorrent dials a
    peer it was connected to only that long after. Now the tick adds a resumed copy again from its resume data (as
    after a tunnel change), which dials at once. The pause here is short: the family's Back, then Play again.
    (Day 29 follow-up: the first connection is dialled by the test, so its setup never waits on the tracker. The
    setup once got no data in 30 s, before any pause, cause not found; the "unreachable" lines beside it are the
    engine's ``::1`` socket, one per announce in every run.)"""
    with engine_swarm.swarm(tmp_path, [24 * MiB], rate=512 * KiB, name="Paused.Resumed", piece=64 * KiB) as (
            run, film, seeder, _tracker):
        e = run.engine
        key = e.add(torrent=film.torrent, magnet=None, save_path="", category="c", play=True)
        e.entry(key).handle.connect_peer(("127.0.0.1", seeder.port))
        until(lambda: _got(run, key) >= MiB, 30, what="data from the seeder")
        until(lambda: e.entry(key).handle.status().num_peers, 10, what="the seeder connected")
        e.pause(key, True)  # Back, as the kit's leave did
        until(lambda: not e.entry(key).handle.status().num_peers, 10, what="the pause closed the seeder's connection")
        at_pause = _got(run, key)
        e.pause(key, False)  # Play again: /start
        until(lambda: _got(run, key) >= at_pause + MiB, 30, what="data again after the resume")


def test_a_start_of_a_copy_that_isn_t_paused_never_adds_it_again(tmp_path: Path) -> None:
    """Guard: only a resume from a pause re-adds the copy. The app also sends ``/start`` to running copies (a Play
    wait's force start); those keep their handle and their peers."""
    with engine_swarm.swarm(tmp_path, [8 * MiB], rate=512 * KiB, name="Running.Start", piece=64 * KiB) as (
            run, film, _seeder, _tracker):
        e = run.engine
        key = e.add(torrent=film.torrent, magnet=None, save_path="", category="c", play=True)
        until(lambda: _got(run, key) >= 256 * KiB, 30, what="data from the seeder")
        before = e.entry(key).handle
        e.pause(key, False)
        e._stop.wait(2)  # (four ticks)
        assert e.entry(key).handle == before


# --- a member's delete during a hand-over a restart is finishing (the desk's round-9 MAJOR) ---


class _HeldQbit:
    """qBittorrent for ``_finish_hand_over``: it lists the copy, and its recheck never ends (the thread waits in
    ``hand_over``). ``delete`` is the app's delete there (``app/engine.py``: every delete reaches qBittorrent too)."""

    def __init__(self, key: str) -> None:
        self.rows: dict[str, dict[str, Any]] = {key: {"state": "stoppedDL", "progress": 0.0}}
        self.calls: list[str] = []

    def login(self) -> None:
        pass

    def info(self, key: str) -> dict[str, Any] | None:
        return self.rows.get(key)

    def add(self, torrent: bytes, fields: dict[str, str]) -> None:
        self.calls.append("add")

    def form(self, path: str, fields: dict[str, str]) -> bytes:
        self.calls.append(path.rsplit("/", 1)[-1])
        key = fields.get("hashes") or fields.get("hash") or ""
        if path.endswith("recheck") and key in self.rows:
            self.rows[key]["state"] = "checkingDL"
        return b""

    def delete(self, key: str) -> None:
        self.rows.pop(key, None)


def _finishing() -> bool:
    return any(th.name.endswith("(_finish_hand_over)") for th in threading.enumerate())


def _pump(e: Any) -> None:
    """libtorrent's alerts handled on the test's thread, while the engine's tick is stopped."""
    for alert in e.ses.pop_alerts():
        e._alert(alert)


def test_a_delete_during_a_restart_s_finishing_hand_over_is_never_undone(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's round-9 MAJOR (greedy on or off). After a restart mid hand-over, the retry starts
    ``_finish_hand_over`` with no entry and no parked record. A member's delete then answered "not found", the app
    deleted the copy in qBittorrent, and the thread, waiting for qBittorrent to finish it, parked it again when its
    wait ran out (600 s; 3 s here). The next minute's retry resumed the deleted copy: back in the family's list,
    downloading again. Now the delete cancels the job and forgets the state; the thread stops and parks nothing."""
    from opening_engine import handover

    monkeypatch.setattr(handover, "hand_over", functools.partial(handover.hand_over, wait=3.0))
    with engine_swarm.swarm(tmp_path, [MiB], name="Finishing.Delete") as (run, film, _seeder, tracker):
        key = run.engine.add(torrent=film.torrent, magnet=None, save_path="", category="clearstream", play=True)
        until(lambda: _whole(run, key), 60, what="the film downloaded")
        run.close()
        meta = run.state / "meta" / f"{key}.json"
        meta.write_text(json.dumps({**json.loads(meta.read_text()), "handover": "recheck"}))
        q = _HeldQbit(key)
        again = engine_swarm.Running(tmp_path / "engine", tracker, state=run.state, qbit=q)
        try:
            e = again.engine
            until(lambda: q.calls.count("recheck"), 20, what="the finishing hand-over waits on qBittorrent's recheck")
            assert key not in e.entries and key not in e.parked
            with contextlib.suppress(Exception):  # (the API answers 200 for an unknown hash, as qBittorrent does)
                e.remove(key, delete_files=True)  # the member's delete
            q.delete(key)  # the app's delete in qBittorrent
            until(lambda: not _finishing(), 15, what="the finishing thread ended")
            assert key not in e.parked, "the delete was parked again"
            assert key not in adopt.keys(again.state), "the deleted copy's state is gone"
            e._adopt_safely(key)  # the next minute's retry
            assert key not in e.entries, "the deleted copy came back"
            assert "add" not in q.calls
        finally:
            again.close()


# --- shutdown under a busy tick (the desk's round-9 MAJOR) ---


class _Deaf(dict):  # type: ignore[type-arg]
    """``Engine._resume_waiters`` whose events no resume alert sets: each ``_readd`` waits its whole 5 s, as one
    whose disk flush is slow does (a gluetun restart's ``_readd_all`` with many copies). ``asked``: a wait began."""

    asked = threading.Event()

    def __setitem__(self, key: Any, value: Any) -> None:
        super().__setitem__(key, value)
        self.asked.set()

    def pop(self, key: Any, default: Any = None) -> Any:
        super().pop(key, None)
        return default


def test_shutdown_never_leaves_a_busy_tick_swapping_handles_after_its_pause(tmp_path: Path) -> None:
    """The desk's round-9 MAJOR (greedy on or off): shutdown stops the tick and joins it for 5 s, but a tunnel
    change's ``_readd_all`` waits up to 5 s per copy with no stop check. The join timed out, and the tick went on
    swapping handles after shutdown's pause (``_readd``'s guard didn't check ``_stopping``), beside shutdown's own
    alert pump. Now the tick stops between copies and inside the wait, and no swap follows the pause."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2, MiB // 2], rate=4 * MiB, name="Busy.Tick", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        e = run.engine
        key = e.add(torrent=film.torrent, magnet=None, save_path="", category="c", play=True)
        until(lambda: _whole(run, key), 30, what="whole")
        made = [engine_swarm.make(tmp_path / "more", f"More.{i}", [MiB // 2], seed=i + 2) for i in range(2)]
        for m in made:  # (no seeder for these: a copy waiting for peers is swapped all the same)
            e.add(torrent=m.torrent, magnet=None, save_path="", category="c", play=True)
        until(lambda: all((run.state / "resume" / f"{k}.resume").exists() for k in e.entries), 15, what="resume data")
        deaf = _Deaf()
        deaf.asked = threading.Event()
        e._resume_waiters = deaf
        real_tick = e._tick
        busy = threading.Event()

        def tick() -> None:
            if not busy.is_set():
                busy.set()
                e._readd_all()  # the tunnel came back on a new interface
                return
            real_tick()

        e._tick = tick  # type: ignore[method-assign]
        until(deaf.asked.is_set, 10, what="the tick inside the first copy's re-add")
        handles = {k: entry.handle for k, entry in e.entries.items()}
        e.shutdown(wait=2.0)
        at_exit = {k: entry.handle for k, entry in e.entries.items()}
        stopped = not e._thread.is_alive()
        e._thread.join(30)
        e._resume_waiters = {}
        assert stopped, "the tick was still running when shutdown returned"
        assert {k: entry.handle for k, entry in e.entries.items()} == at_exit == handles, "a swap after the pause"


def test_a_parked_retry_s_slow_qbittorrent_call_never_restores_the_copy_after_shutdown(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's round-9 MAJOR, its other case: the minute retry of a parked copy asks qBittorrent (up to 10 s),
    longer than shutdown's 5 s join. The retry then added the copy into the session shutdown had paused and saved,
    after the save. Now a retry acts only before shutdown begins; the copy stays parked, its state on disk, for the
    next start."""
    from tests.test_opening_engine_r9 import _parked

    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Slow.Retry", piece=32 * KiB) as (
            run, film, seeder, _tracker):
        e = run.engine
        key = _parked(run, film, seeder)
        asked = threading.Event()

        def slow_row(k: str) -> tuple[Any, bool]:
            asked.set()
            time.sleep(7)  # (qBittorrent answering slowly: longer than shutdown's join)
            return None, True

        monkeypatch.setattr(e, "_qbit_row", slow_row)
        e._parked_at = time.monotonic() - 3600  # the minute retry is due at the next tick
        until(asked.is_set, 10, what="the tick's retry asking qBittorrent")
        e.shutdown(wait=2.0)
        e._thread.join(30)
        assert key not in e.entries, "restored after shutdown's pause and save"
        assert key in e.parked and key in adopt.keys(run.state), "parked, its state kept for the next start"


# --- a parked copy's delete and retry under errors (the desk's round-9 MINORs) ---


def test_a_parked_copy_s_delete_forgets_its_state_whatever_its_resume_data_holds(tmp_path: Path) -> None:
    """The desk's MINOR: ``_remove_parked`` dropped the parked record, then decoded the resume data's save path. A
    path that isn't UTF-8 raised there, before ``_forget``: the delete answered 500, and the state left on disk
    brought the deleted copy back at the next restart. Now the state is forgotten whatever raises, and the path is
    decoded as the OS names it."""
    from tests.test_opening_engine_r9 import _parked

    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Odd.Path", piece=32 * KiB) as (
            run, film, seeder, _tracker):
        e = run.engine
        key = _parked(run, film, seeder)
        resume = run.state / "resume" / f"{key}.resume"
        data = adopt.bdecode(resume.read_bytes())
        data[b"save_path"] = os.fsencode(run.downloads) + b"/\xff"
        resume.write_bytes(engine_swarm.bencode(data))
        e.remove(key, delete_files=True)
        assert key not in e.parked and key not in adopt.keys(run.state), "the delete won: nothing to restore"


def test_a_failed_minute_retry_never_parks_again_a_copy_a_member_deleted_meanwhile(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's MINOR: ``_adopt_safely`` parked the copy again on any exception, with no lock and no identity
    check: a member's delete during a retry that then failed was parked again (self-healing a minute later, as the
    state was gone). Now it parks again only while the record is the one the retry started from."""
    from tests.test_opening_engine_r9 import _parked

    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Failed.Retry", piece=32 * KiB) as (
            run, film, seeder, _tracker):
        e = run.engine
        key = _parked(run, film, seeder)

        def failing_row(k: str) -> tuple[Any, bool]:
            e.remove(k, delete_files=True)  # the member's delete, while qBittorrent is asked
            raise ValueError("qBittorrent's answer unreadable")

        monkeypatch.setattr(e, "_qbit_row", failing_row)
        e._adopt_safely(key)
        assert key not in e.parked and key not in e.entries


def test_a_failed_restore_without_a_delete_still_waits_parked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Guard: a retry that fails with nobody deleting the copy keeps it parked (its state and files), as before."""
    from tests.test_opening_engine_r9 import _parked

    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Failed.Kept", piece=32 * KiB) as (
            run, film, seeder, _tracker):
        e = run.engine
        key = _parked(run, film, seeder)

        def failing_row(k: str) -> tuple[Any, bool]:
            raise ValueError("qBittorrent's answer unreadable")

        monkeypatch.setattr(e, "_qbit_row", failing_row)
        e._adopt_safely(key)
        assert key in e.parked and key in adopt.keys(run.state)


# --- one hand-over thread per copy (CI 3617, KNOWN-FLAKES' "handed over once") ---


def test_a_tick_never_starts_a_second_hand_over_on_a_copy_the_first_already_let_go(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CI 3617 (parallel run, arm64): ``handed_over_once`` saw two hand-over tries, the second raising "not found"
    in ``release``. The tick loops over a list of the entries taken before a hand-over thread let the copy go, and
    that thread gives its claim back only after the removal: the tick claimed it again and started a second thread on
    the dead entry. With the same hash added again meanwhile (a press of the same release), that thread's
    ``release`` paused the new copy, and nothing resumed it. Here the first hand-over ends exactly between the tick's
    list and its claim, and the hash is added again. Now the tick checks the entry is still the engine's own."""
    import libtorrent as lt

    from opening_engine.engine import Config
    from tests.test_opening_engine_lt import Qbit

    crashed: list[str] = []
    monkeypatch.setattr(threading, "excepthook", lambda a: crashed.append(f"{a.exc_type.__name__}: {a.exc_value}"))
    q = Qbit()
    with engine_swarm.swarm(tmp_path, [MiB], name="Handed.Once") as (run, film, _seeder, _tracker):
        e = run.engine
        key = e.add(torrent=film.torrent, magnet=None, save_path="", category="clearstream", play=True)
        until(lambda: e.entry(key).completion_on, 60, what="finished")
        e._stop.set()  # the test runs the tick itself from here
        e._thread.join(10)
        e.cfg = Config(**{**e.cfg.__dict__, "qbit": q})
        tries: list[str] = []
        once = e._hand_over_once

        def counted(k: str, en: Any) -> None:
            tries.append(k)
            once(k, en)

        e._hand_over_once = counted  # type: ignore[method-assign]
        entry = e.entries[key]
        real_refresh = e._refresh

        def refresh(en: Any) -> None:
            if en is entry and entry.claim.take():  # the first hand-over, run to its end inside the tick's loop
                first = threading.Thread(target=e._hand_over, args=(key, entry), name="first (_hand_over)")
                first.start()
                until(lambda: (_pump(e), not first.is_alive())[1], 30, what="the first hand-over ended")
                assert key not in e.entries
                e.add(torrent=film.torrent, magnet=None, save_path="", category="clearstream", play=True)
            real_refresh(en)

        e._refresh = refresh  # type: ignore[method-assign]
        e._last_resume = time.monotonic()  # (no periodic save in this tick: the old handle is gone)
        e._tick()
        until(lambda: (_pump(e), not any(t.name.endswith("(_hand_over)") for t in threading.enumerate()))[1], 30,
              what="every hand-over thread ended")
        assert not e.entry(key).handle.status().flags & lt.torrent_flags.paused, "the new copy was paused"
        assert tries == [key], "a second hand-over thread"
        assert [name for name, _f in q.calls].count("add") == 1
        assert crashed == []
