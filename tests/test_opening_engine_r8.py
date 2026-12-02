"""Day 28, the greedy layer's round 8 (the merge desk's review of round 7, PR #211; docs/OPENING-ENGINE.md "Greedy
round 8"): on real libtorrent 2.0 (tests/engine_swarm.py's loopback swarm), a tunnel change's re-add that libtorrent
refuses after the old handle is out, a press's add of the same hash while a delete forgets a copy's state, and round
7's test file loading without libtorrent."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from opening_engine import adopt
from tests import engine_swarm
from tests.engine_swarm import KiB, MiB, needs_libtorrent, until
from tests.test_opening_engine_r6 import _call


class _Refusing:
    """The engine's libtorrent session, with its next ``refuse`` adds refused as libtorrent refuses one (a
    RuntimeError) after the old handle is already out: everything else is the real session's."""

    def __init__(self, ses: Any, refuse: int) -> None:
        self._ses, self.refuse = ses, refuse

    def add_torrent(self, atp: Any) -> Any:
        if self.refuse > 0:
            self.refuse -= 1
            raise RuntimeError("add refused")
        return self._ses.add_torrent(atp)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ses, name)


@needs_libtorrent
@pytest.mark.parametrize("refused", [1, 2])
def test_a_tunnel_change_s_failed_re_add_never_leaves_a_dead_handle(tmp_path: Path, refused: int) -> None:
    """The desk's MAJOR: ``_readd``'s ``add_torrent`` raised after ``remove_torrent`` had taken the old handle out,
    and the copy stayed with that dead handle: its calls answered 500, the 5 s loops aborted every tick, and a
    member's delete never reached libtorrent, its files left on disk. Now ``_fresh``'s fallback is shared
    (``_swap``): refused once, it is added again from its metadata, its data checked; refused twice, it is parked,
    its state and files kept, and a member's delete of it removes its files and state (no retry brings it back)."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Refused.Readd", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = run.engine.add(torrent=film.torrent, magnet=None, save_path="", category="c", play=True)
        until(lambda: all(s == 2 for s in run.engine.piece_states(key) or [0]), 30, what="whole")
        real = run.engine.ses
        run.engine.ses = _Refusing(real, refused)
        try:
            run.engine._readd_all()
        finally:
            run.engine.ses = real
        on_disk = run.downloads / film.name
        if refused == 1:
            entry = run.engine.entries[key]
            assert entry.handle.is_valid(), "a live handle, not the dead one"
            assert _call(run.socket, "GET", f"/api/v2/torrents/files?hash={key}") == 200
            run.engine._announce_all()  # (the 5 s loops: no RuntimeError from a dead handle)
            run.engine._remember_peers()
        else:
            assert key not in run.engine.entries and key in run.engine.parked, "parked, no dead handle"
            assert (run.state / "meta" / f"{key}.json").exists(), "its state kept"
            assert run.engine.health()["parked"] == 1
        assert _call(run.socket, "POST", "/api/v2/torrents/delete", f"hashes={key}&deleteFiles=true", form=True) == 200
        until(lambda: not any(p.is_file() for p in on_disk.rglob("*")), 15, what="its files deleted")
        assert key not in adopt.keys(run.state), "its state gone: no restart or retry brings it back"
        assert key not in run.engine.parked and key not in run.engine.entries
        run.engine._adopt_safely(key)  # a minute's retry, if one were left
        assert key not in run.engine.entries


@needs_libtorrent
def test_a_press_adding_the_same_hash_while_a_delete_forgets_its_state_keeps_its_state(tmp_path: Path,
                                                                                      monkeypatch) -> None:
    """The desk's MINOR: ``remove`` forgot a copy's state (meta, .torrent, resume data) after the engine's lock was
    released, so a press adding the same hash in between had its new meta and .torrent deleted: after a restart it
    had no category and no Play flag. Now the forget is under the lock ``add`` writes under, so the press's add comes
    after it and keeps its state. Driven by a press that starts the moment the delete reaches its forget."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Forget.Race", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = run.engine.add(torrent=film.torrent, magnet=None, save_path="", category="c", play=True)
        until(lambda: run.engine._path("meta", key, "json").exists(), 10, what="its state")
        real = type(run.engine)._forget
        press = threading.Thread(target=lambda: run.engine.add(torrent=film.torrent, magnet=None, save_path="",
                                                               category="press", play=True), daemon=True)

        def forget(key_: str) -> None:
            press.start()
            press.join(1.5)  # (round 7: the press's add finished here, then its state was deleted)
            real(run.engine, key_)

        monkeypatch.setattr(run.engine, "_forget", forget)
        run.engine.remove(key, delete_files=False)
        press.join(15)
        assert key in run.engine.entries, "the press's copy"
        assert run.engine._path("meta", key, "json").exists(), "its meta kept"
        assert run.engine._path("torrents", key, "torrent").exists(), "its .torrent kept"
        assert adopt.read_local(run.state, key).meta.get("category") == "press"


def test_round_7_s_test_file_loads_without_libtorrent() -> None:
    """The desk's MINOR: ``tests/test_opening_engine_r7.py`` imported ``opening_engine.engine`` (libtorrent) at module
    level, so collecting it failed where libtorrent isn't installed (the app image) instead of skipping its tests."""
    code = ("import sys; sys.modules['libtorrent'] = None; import tests.test_opening_engine_r7 as m; "
            "print(len([n for n in dir(m) if n.startswith('test_')]))")
    env = {k: v for k, v in os.environ.items() if k != "CLEARSTREAM_LIBTORRENT"}  # (a run that requires it: not here)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,  # noqa: S603
                         cwd=Path(__file__).resolve().parent.parent, env=env)
    assert out.returncode == 0, out.stderr[-2000:]
    assert int(out.stdout.strip()) >= 5
