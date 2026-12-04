"""Day 28, the greedy layer's round 7 (the merge desk's review of round 6, PR #211; docs/OPENING-ENGINE.md "Greedy
round 7"): on real libtorrent 2.0 (tests/engine_swarm.py's loopback swarm), a tunnel change's re-adds against a
delete or a hand-over landing meanwhile, a parked copy's retry against the live copy the app added again, and the
three smaller ones (the API's retry only for a swapped handle, a pause or file priority during a re-add, parked
copies counted in health)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from opening_engine import adopt, lease
from tests import engine_swarm
from tests.engine_swarm import KiB, MiB, Running, needs_libtorrent, until
from tests.test_opening_engine_r6 import _call, _refused_torrent


def _between(monkeypatch: pytest.MonkeyPatch, run: Any, key: str, act: Any) -> None:
    """``act()`` once, inside ``_readd_all``'s step for ``key``: after its resume wait, before its swap (the window a
    member's delete, a hand-over or a member's stop lands in during a tunnel change)."""
    # (imported here: the engine needs libtorrent, and this file must load without it, round 8, the desk's MINOR;
    # each test is ``needs_libtorrent``)
    from opening_engine import engine as engine_mod

    real = engine_mod._with_info
    done = {"n": 0}

    def hooked(atp: Any, handle: Any) -> None:
        if not done["n"] and str(handle.info_hash()) == key:
            done["n"] = 1
            act()
        real(atp, handle)

    monkeypatch.setattr(engine_mod, "_with_info", hooked)


def _two(run: Any, film: Any, tmp: Path) -> tuple[str, str]:
    """The film (whole, on disk) first in the engine's order, then another copy."""
    a = run.engine.add(torrent=film.torrent, magnet=None, save_path="", category="c", play=True)
    until(lambda: all(s == 2 for s in run.engine.piece_states(a) or [0]), 30, what="whole")
    other = engine_swarm.make(tmp / "other", "Other.Film", [MiB // 2], piece=32 * KiB)
    b = run.engine.add(torrent=other.torrent, magnet=None, save_path="", category="c", play=True)
    assert list(run.engine.entries) == [a, b]
    return a, b


# ------------------------------------------------------------------ MAJOR 1: a re-add of a copy being removed


@needs_libtorrent
@pytest.mark.parametrize("meanwhile", ["member_delete", "hand_over"])
def test_a_tunnel_change_never_brings_back_a_copy_removed_meanwhile_and_re_adds_every_other(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, meanwhile: str) -> None:
    """The desk's MAJOR 1: a member's delete (files and all) or a hand-over lands on a copy while a tunnel change's
    ``_readd_all`` waits for its resume data. Before, the swap met the removed handle: the tick died with a
    RuntimeError and every later copy kept its stalled handle, or a ghost handle in no entry was added back while its
    files were deleted. A hand-over in flight was swapped unpaused, beside qBittorrent. Now the swap re-checks under
    the locks and skips it; the next copy is still re-added; a deleted copy's state is gone (no restart brings it
    back) and its files are deleted."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Race.Delete", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        a, b = _two(run, film, tmp_path)
        entry_a, entry_b = run.engine.entries[a], run.engine.entries[b]
        old_a, old_b = entry_a.handle, entry_b.handle
        if meanwhile == "member_delete":
            _between(monkeypatch, run, a, lambda: run.engine.remove(a, delete_files=True))
        else:
            def claim() -> None:
                entry_a.claim.busy = True  # (the tick's hand-over claim, taken while the re-add waited)
            _between(monkeypatch, run, a, claim)
        run.engine._readd_all()
        assert entry_b.handle is not old_b and entry_b.handle.is_valid(), "the next copy was re-added all the same"
        if meanwhile == "member_delete":
            until(lambda: len(run.engine.ses.get_torrents()) == 1, 10, what="only the other copy in the session")
            assert a not in run.engine.entries
            assert a not in adopt.keys(run.state), "its state is gone: no restart brings it back"
            until(lambda: not any(p.is_file() for p in (run.downloads / film.name).rglob("*")), 15,
                  what="its files deleted")
        else:
            assert entry_a.handle is old_a and old_a.is_valid(), "a copy in its hand-over is never swapped"
            entry_a.claim.busy = False


# ------------------------------------------------------------------ MAJOR 2: a parked copy's retry over a live one


def _parked(tmp_path: Path, film: Any, run: Any, tracker: Any) -> tuple[Running, str]:
    """``film`` in a state folder whose .torrent libtorrent refuses and whose resume data holds no torrent, so the
    restart parks it; returns the restarted engine."""
    key = run.engine.add(torrent=film.torrent, magnet=None, save_path="", category="c", play=True)
    until(lambda: all(s == 2 for s in run.engine.piece_states(key) or [0]), 30, what="whole")
    run.close()
    (run.state / "torrents" / f"{key}.torrent").write_bytes(_refused_torrent(film.torrent))
    (run.state / "resume" / f"{key}.resume").write_bytes(b"d4:junki1ee")
    again = Running(tmp_path / "engine", tracker, state=run.state)
    assert key in again.engine.parked and key not in again.engine.entries
    return again, key


@needs_libtorrent
@pytest.mark.parametrize("readded", ["warm", "play"])
def test_a_parked_copy_s_retry_never_touches_the_live_copy_the_app_added_again(tmp_path: Path, readded: str) -> None:
    """The desk's MAJOR 2: a parked copy is unlisted, so a press or a warm adds it again. Before, the next minute's
    retry made a new entry over the live one (its windows, warm and claim lost); over a warm (its meta says warm), it
    removed the live warm WITH its files. Now the add drops the parked record, and a retry that finds a live entry
    drops only the record: nothing live is touched, and no retry deletes a file."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Parked.Film", piece=32 * KiB) as (
            run, film, _seeder, tracker):
        again, key = _parked(tmp_path, film, run, tracker)
        try:
            if readded == "warm":
                again.engine.add(torrent=None, magnet=film.magnet(), save_path=str(again.downloads / ".cs-warm" / "0"),
                                 category="c", play=True, warming=lease.Warm(until=1e12, bytes=64 * KiB))
                where = again.downloads / ".cs-warm" / "0" / film.name
            else:
                again.engine.add(torrent=None, magnet=film.magnet(), save_path="", category="c", play=True)
                where = again.downloads / film.name
            live = again.engine.entries[key]
            try:
                until(lambda: again.engine.files(key) and any(p.is_file() for p in where.rglob("*")), 30,
                      what="the live copy's files")
            except AssertionError as exc:  # day 30 (CI 4061): say what its announces could reach
                raise AssertionError(f"{exc}; {engine_swarm.net_facts(again.engine, key)}") from exc
            # (the live copy's own resume data on disk, as a minute later: the retry reads a usable resume then)
            until(lambda: (adopt.read_local(again.state, key).resume or {}).get(b"info-hash"), 15,
                  what="the live copy's resume data")
            again.engine.parked[key] = adopt.Decision("wait", "libtorrent refuses its .torrent and resume data")
            again.engine._adopt_safely(key)  # the tick's minute retry
            time.sleep(2.0)  # (a removal libtorrent was asked for is done by now: what follows is what stays)
            assert again.engine.entries.get(key) is live and live.handle.is_valid(), "the live entry untouched"
            assert (live.warm is not None) == (readded == "warm")
            assert any(p.is_file() for p in where.rglob("*")), "its files untouched"
            # (before, over a warm: ``_drop_warm`` ran, and with this refused .torrent it couldn't delete the files,
            # so it forgot the live warm's state instead: no restart would remove them; with a good one, it deleted
            # the live warm with its files)
            assert (again.state / "meta" / f"{key}.json").exists(), "its state untouched"
            assert key not in again.engine.parked, "only the parked record went"
            assert len(again.engine.ses.get_torrents()) == 1
        finally:
            again.close()


@needs_libtorrent
def test_an_add_of_a_parked_copy_drops_its_parked_record_and_health_counts_the_parked(tmp_path: Path) -> None:
    """The desk's MINOR 5 and MAJOR 2's second half: a parked copy is counted in health (it was invisible); an add that
    makes it a live entry drops the record, so no retry ever comes for it."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Counted.Film", piece=32 * KiB) as (
            run, film, _seeder, tracker):
        again, key = _parked(tmp_path, film, run, tracker)
        try:
            assert again.engine.health()["parked"] == 1
            again.engine.add(torrent=None, magnet=film.magnet(), save_path="", category="c", play=True)
            assert key not in again.engine.parked and again.engine.health()["parked"] == 0
        finally:
            again.close()


# ------------------------------------------------------------------ the three MINORs


@needs_libtorrent
def test_the_api_runs_a_call_again_only_for_a_swapped_handle_and_a_repeated_adopt_answers_ok(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's MINOR 3: round 6 ran any call again on any RuntimeError if any torrent had swapped meanwhile, and an
    adopt run again after it applied answered 404. Now only libtorrent's "invalid torrent handle" is run again, and the
    same adopt again answers ok."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Retry.Film", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = run.engine.add(torrent=None, magnet=film.magnet(), save_path=str(run.downloads / ".cs-warm" / "0"),
                             category="c", play=True, warming=lease.Warm(until=1e12, bytes=64 * KiB))
        until(lambda: run.engine.files(key), 30, what="the metadata")
        body = f"hash={key}&savepath={run.downloads}"
        assert _call(run.socket, "POST", "/api/v2/clearstream/adopt", body, form=True) == 200
        assert _call(run.socket, "POST", "/api/v2/clearstream/adopt", body, form=True) == 200, "the same adopt: ok"
        calls = {"n": 0}

        def broken(_key: str) -> Any:
            calls["n"] += 1
            run.engine.swaps = getattr(run.engine, "swaps", 0) + 1  # (another torrent swapped meanwhile, as round 6 read it)
            raise RuntimeError("no space left on device")

        monkeypatch.setattr(run.engine, "properties", broken)
        assert _call(run.socket, "GET", f"/api/v2/torrents/properties?hash={key}") == 500
        assert calls["n"] == 1, "run once: not a swapped handle"


@needs_libtorrent
def test_a_stop_and_a_file_priority_during_a_tunnel_change_s_re_add_are_kept(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's MINOR 4: ``_readd_all`` read the pause before its resume wait and took the file priorities from that
    resume data, so a member's stop or a filePrio in the window was undone by the re-add. Now both are read under the
    entry's lock just before the remove (and the stop and filePrio take that lock)."""
    import libtorrent as lt

    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=256 * KiB, name="Kept.State", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = run.engine.add(torrent=film.torrent, magnet=None, save_path="", category="c", play=True)
        entry = run.engine.entries[key]

        def member() -> None:
            run.engine.pause(key, True)
            run.engine.set_file_priority(key, [1], 0)

        _between(monkeypatch, run, key, member)
        old = entry.handle
        run.engine._readd_all()
        assert entry.handle is not old, "re-added"
        assert entry.handle.status().flags & lt.torrent_flags.paused, "the stop kept"
        assert list(entry.handle.get_file_priorities())[1] == 0, "the file priority kept"
