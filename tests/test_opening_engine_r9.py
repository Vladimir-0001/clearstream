"""Day 28, the greedy layer's round 9 (the merge desk's review of round 8, PR #211; docs/OPENING-ENGINE.md "Greedy
round 9"): on real libtorrent 2.0 (tests/engine_swarm.py's loopback swarm), a member's delete of a parked copy always
wins: against the minute retry's qBittorrent call, against a hand-over's marker; and the re-add's fallback parks on
any error and rechecks where the copy's data is."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from opening_engine import adopt
from tests import engine_swarm
from tests.engine_swarm import KiB, MiB, needs_libtorrent, until
from tests.test_opening_engine_r8 import _Refusing


def _parked(run: Any, film: Any, seeder: Any) -> str:
    """``film`` whole on disk, then parked the way production parks one: a tunnel change's re-add refused twice
    (``_swap``), its state and files kept, restored by the minute retry. The seeder paused: what the copy has is
    its own."""
    key = run.engine.add(torrent=film.torrent, magnet=None, save_path="", category="c", play=True)
    until(lambda: all(s == 2 for s in run.engine.piece_states(key) or [0]), 30, what="whole")
    until(lambda: (adopt.read_local(run.state, key).resume or {}).get(b"info-hash"), 15, what="its resume data")
    seeder.ses.pause()
    real = run.engine.ses
    run.engine.ses = _Refusing(real, 2)
    try:
        run.engine._readd_all()
    finally:
        run.engine.ses = real
    assert key in run.engine.parked and key not in run.engine.entries
    return key


def _files(run: Any, film: Any) -> bool:
    return any(p.is_file() for p in (run.downloads / film.name).rglob("*"))


@needs_libtorrent
@pytest.mark.parametrize("delete", [True, False])
def test_a_delete_during_the_minute_retry_s_qbittorrent_call_is_never_undone(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delete: bool) -> None:
    """The desk's MAJOR: the retry read the copy's state, then asked qBittorrent (milliseconds to seconds), then
    added the copy from the state it had read. A member's delete in that call forgot the copy, and the add brought
    it back (its row in the family's list, its download again). The parked record was also popped before the
    add, outside the lock. Now the record stays until the add, and the add goes ahead only while it is the same
    record. ``delete=False``: the same retry without a delete restores the copy (a real restore)."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Retry.Delete", piece=32 * KiB) as (
            run, film, seeder, _tracker):
        key = _parked(run, film, seeder)
        real_row = type(run.engine)._qbit_row

        def qbit_row(k: str) -> tuple[Any, bool]:
            if delete:
                run.engine.remove(k, delete_files=True)  # the member's delete, while qBittorrent is asked
            return real_row(run.engine, k)

        monkeypatch.setattr(run.engine, "_qbit_row", qbit_row)
        run.engine._adopt_safely(key)  # the tick's minute retry
        if delete:
            assert key not in run.engine.entries and key not in run.engine.parked, "the delete won"
            until(lambda: not run.engine.ses.get_torrents(), 10, what="nothing in the session")
            assert key not in adopt.keys(run.state), "its state gone"
            until(lambda: not _files(run, film), 15, what="its files deleted")
        else:
            assert key in run.engine.entries and key not in run.engine.parked, "restored"
            until(lambda: all(s == 2 for s in run.engine.piece_states(key) or [0]), 30, what="whole, from disk")


@needs_libtorrent
@pytest.mark.parametrize("qbit", ["unreachable", "not_listed"])
def test_a_parked_copy_with_a_stale_hand_over_marker_is_deleted_all_the_same(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qbit: str) -> None:
    """The desk's MINOR: a failed hand-over (qBittorrent down) leaves ``handover`` in the meta, and a parked copy
    with it refused every delete silently (a 200 that did nothing), and the retry could resume the deleted copy.
    Now the delete wins either way: qBittorrent not listing the hash, the copy goes with its files; qBittorrent
    unreachable (it may hold those files), the engine forgets its state and keeps the files."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Stale.Marker", piece=32 * KiB) as (
            run, film, seeder, _tracker):
        key = _parked(run, film, seeder)
        meta = run.engine._path("meta", key, "json")
        meta.write_text(json.dumps({**json.loads(meta.read_text()), "handover": "recheck"}))
        if qbit == "not_listed":
            monkeypatch.setattr(run.engine, "_qbit_row", lambda k: (None, True))
        run.engine.remove(key, delete_files=True)
        assert key not in run.engine.parked and key not in adopt.keys(run.state), "the delete won: nothing to resume"
        if qbit == "not_listed":
            until(lambda: not _files(run, film), 15, what="its files deleted")
        else:
            assert _files(run, film), "its files kept: qBittorrent may hold them"


@needs_libtorrent
def test_any_error_in_the_re_add_s_fallback_parks_the_copy_never_a_dead_handle(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's MINOR: an error other than libtorrent's RuntimeError in the fallback (a read of the .torrent, the
    trackers) went out of ``_swap`` with the old handle already removed: a dead handle again. Now it parks."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Fallback.Error", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = run.engine.add(torrent=film.torrent, magnet=None, save_path="", category="c", play=True)
        until(lambda: all(s == 2 for s in run.engine.piece_states(key) or [0]), 30, what="whole")

        def broken(*_a: Any, **_k: Any) -> Any:
            raise OSError("the state folder's disk went away")

        monkeypatch.setattr(run.engine, "_recheck_handle", broken)
        real = run.engine.ses
        run.engine.ses = _Refusing(real, 1)
        try:
            run.engine._readd_all()
        finally:
            run.engine.ses = real
        assert key not in run.engine.entries and key in run.engine.parked, "parked, no dead handle"
        assert run.engine.health()["parked"] == 1


@needs_libtorrent
def test_sigterm_s_shutdown_is_the_only_thread_popping_libtorrent_s_alerts(tmp_path: Path) -> None:
    """Found by the round-6 swap test's parallel repeat (1 run in 40): a libtorrent alert is valid only until the
    next ``pop_alerts``, and two threads popping invalidate each other's (Boost.Python.ArgumentError on
    ``alert.params``: that resume save lost). SIGTERM's ``shutdown`` (``__main__``) pumped alerts beside the
    still-running tick. Now the tick stops first, and every torrent's resume data is written."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="One.Pump", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = run.engine.add(torrent=film.torrent, magnet=None, save_path="", category="c", play=True)
        until(lambda: all(s == 2 for s in run.engine.piece_states(key) or [0]), 30, what="whole")
        resume = run.engine._path("resume", key, "resume")
        resume.unlink(missing_ok=True)
        run.engine.shutdown()
        assert not run.engine._thread.is_alive(), "the tick stopped before shutdown's own pump"
        assert resume.exists(), "its resume data written at the shutdown"


@needs_libtorrent
def test_the_re_add_s_fallback_rechecks_where_the_copy_s_data_is_after_a_late_move(tmp_path: Path) -> None:
    """The desk's MINOR: after a late move (an adopt's move that ended after its answer), the engine's recorded save
    path can still be the warm folder. The fallback rechecked there, found nothing, and downloaded from zero. Now it
    takes the resume data's save path: the copy's own data is found, whole, with no peer to send any of it."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Late.Move", piece=32 * KiB) as (
            run, film, seeder, _tracker):
        key = run.engine.add(torrent=film.torrent, magnet=None, save_path="", category="c", play=True)
        until(lambda: all(s == 2 for s in run.engine.piece_states(key) or [0]), 30, what="whole")
        seeder.ses.pause()
        entry = run.engine.entries[key]
        entry.save_path = str(run.downloads / ".cs-warm" / "0")  # (the late move: the record still names the warm)
        real = run.engine.ses
        run.engine.ses = _Refusing(real, 1)  # the resume add refused: the fallback's recheck
        try:
            run.engine._readd_all()
        finally:
            run.engine.ses = real
        assert run.engine.entries.get(key) is entry and entry.handle.is_valid()
        until(lambda: Path(entry.handle.status().save_path).resolve() == run.downloads.resolve(), 10,
              what="the recheck where the data is")
        until(lambda: all(s == 2 for s in run.engine.piece_states(key) or [0]), 30, what="whole, from its own data")
