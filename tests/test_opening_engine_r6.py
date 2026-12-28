"""Day 28, the greedy layer's round 6 (the merge desk's review of round 5, PR #211; docs/OPENING-ENGINE.md "Greedy
round 6"): the engine on real libtorrent 2.0 (tests/engine_swarm.py's loopback swarm) where a press meets a handle
swap, where qBittorrent's file ids skip libtorrent's own pad files, and where a restart meets a .torrent libtorrent
refuses; plus the fresh handle's smaller three (a paused copy, a delete in its restore, FRESH_WAIT)."""

from __future__ import annotations

import http.client
import json
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from opening_engine import handover, lease
from tests import engine_swarm
from tests.engine_swarm import TOKEN, KiB, MiB, Running, needs_libtorrent, until


class _Unix(http.client.HTTPConnection):
    """One HTTP connection to the engine's Unix socket: the status codes as the app's client would get them."""

    def __init__(self, path: str) -> None:
        super().__init__("localhost", timeout=10)
        self._path = path

    def connect(self) -> None:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(10)
        s.connect(self._path)
        self.sock = s


def _call(sock: str, method: str, path: str, body: str = "", *, form: bool = False) -> int:
    c = _Unix(sock)
    try:
        headers = {"X-Engine-Token": TOKEN}
        if body:
            headers["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
        c.request(method, path, body=body or None, headers=headers)
        r = c.getresponse()
        r.read()
        return r.status
    finally:
        c.close()


def _finished_warm(run: Any, film: Any) -> str:
    key = run.engine.add(torrent=None, magnet=film.magnet(), save_path=str(run.downloads / ".cs-warm" / "0"),
                         category="c", play=True, warming=lease.Warm(until=1e12, bytes=64 * KiB))
    until(lambda: (p := run.engine.piece_states(key)) and all(p[i] == 2 for i in (0, 1, 30, 31)), 30,
          what="the warm's opening")
    until(lambda: run.engine.entries[key].handle.status().is_finished, 10, what="finished")
    return key


# ------------------------------------------------------------------ 1. a swap under the press's first calls


@needs_libtorrent
def test_the_press_s_calls_never_answer_500_while_its_copy_s_handle_is_swapped(tmp_path: Path) -> None:
    """The desk's MINOR 1: the fresh handle (and a tunnel change's ``_readd_all``) takes the torrent out and adds it
    again while the press's first focus and reads run on the API's threads; a call that had read the old handle
    answered 500 ("invalid torrent handle"). Now it waits the swap out and runs again on the new handle.

    Round 9 (CI 3663: it failed in the parallel run, passed alone): it no longer races re-adds against readers
    for 6 s of wall-clock and counts on load. Each call is put in the swap itself: from inside the re-add's add
    (the old handle out, the new one not yet in), once the old handle is invalid, one API call is made, and a
    reader waits there until that call has met the dead handle. So every read meets a swap, and every call must
    answer 200: files, properties, the piece map and a focus (which meet the dead handle and run again), then
    filePrio and a stop/start (which wait on the entry's lock the swap holds)."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Swap.Film", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = _finished_warm(run, film)
        run.engine.adopt_warm(key, str(run.downloads))
        until(lambda: not run.engine.entries[key].fresh, 15, what="the adopt's own fresh handle done")
        # (the engine's tick stopped: ``_readd_all`` pumps libtorrent's alerts itself, and two threads popping alerts
        # invalidate each other's, which the parallel repeat met once in 40; in production both run on the tick)
        run.engine._stop.set()
        run.engine._thread.join(5)
        focus = json.dumps({"hash": key, "file": 0, "index": [], "need": 65536, "position": 0, "playing": True})
        calls = [  # (method, path, body, the engine method it reaches, met the dead handle)
            ("GET", f"/api/v2/torrents/files?hash={key}", "", "files", True),
            ("GET", f"/api/v2/torrents/properties?hash={key}", "", "properties", True),
            ("GET", f"/api/v2/torrents/pieceStates?hash={key}", "", "piece_states", True),
            ("POST", "/api/v2/clearstream/focus", focus, "focus", True),
            # Round 7 (the desk's NIT: reads and focus only): the press's writes too, each the same again
            ("POST", "/api/v2/torrents/filePrio", f"hash={key}&id=0&priority=1", "set_file_priority", False),
            ("POST", "/api/v2/torrents/start", f"hashes={key}", "pause", False)]
        met = threading.Event()
        for name in {c[3] for c in calls if c[4]}:  # a read that met the dead handle says so, then raises as it would
            real_method = getattr(run.engine, name)

            def wrapped(*a: Any, _real: Any = real_method, **k: Any) -> Any:
                try:
                    return _real(*a, **k)
                except RuntimeError as exc:
                    if "invalid torrent handle" in str(exc):
                        met.set()
                    raise

            setattr(run.engine, name, wrapped)
        codes: list[tuple[str, int]] = []
        threads: list[threading.Thread] = []
        real_add = run.engine._add_handle
        turn = {"i": 0}

        def add_during_a_call(atp: Any, warm: bool = False) -> Any:
            if turn.get("done") == turn["i"]:
                return real_add(atp, warm=warm)  # (one call per swap: a fallback's second add is no new turn)
            turn["done"] = turn["i"]
            method, path, body, name, dead = calls[turn["i"]]
            old = run.engine.entries[key].handle  # (still the old one: the swap sets the new after this add)
            until(lambda: not old.is_valid(), 10, what="the old handle out of libtorrent")
            met.clear()
            t = threading.Thread(target=lambda: codes.append((name, _call(
                run.socket, method, path, body, form=method == "POST" and name != "focus"))), daemon=True)
            t.start()
            threads.append(t)
            if dead:
                assert met.wait(15), f"{name}: the call never met the dead handle"
            return real_add(atp, warm=warm)

        run.engine._add_handle = add_during_a_call  # (instance attribute: the swap's own add)
        for i in range(len(calls)):
            turn["i"] = i
            run.engine._readd_all()  # the same swap (``_swap``) as the fresh handle's
        for t in threads:
            t.join(15)
        assert [n for n, _c in codes] and sorted(n for n, _c in codes) == sorted(c[3] for c in calls)
        assert all(c == 200 for _n, c in codes), codes


# ------------------------------------------------------------------ 2. qBittorrent's ids: libtorrent's pad files


@needs_libtorrent
@pytest.mark.parametrize("kind", ["bitcomet", "hybrid", "v2_only", "v1_only", "nested_v2"])
def test_qbittorrent_s_file_ids_skip_exactly_the_files_libtorrent_calls_pads(tmp_path: Path, kind: str) -> None:
    """The desk's MINOR 2: round 5 read pads from BEP 47's ``attr`` only. libtorrent 2.0.11 (and so qBittorrent,
    which lists no pad file) also takes BitComet's ``_____padding_file_`` names and adds its own pads to a v2-only
    torrent, so the old 409 loop, or the wrong episode turned off, remained there. The .torrent-only reading (the
    retire command's, without libtorrent) now matches libtorrent's own flags for each kind, and the engine's jobs
    carry libtorrent's flags themselves."""
    import libtorrent as lt

    from opening_engine import engine as engine_mod

    if kind == "bitcomet":
        import hashlib

        pieces = b"".join(hashlib.sha1(b"%d" % i, usedforsecurity=False).digest() for i in range(3))
        info = {b"name": b"Pack", b"piece length": 128, b"pieces": pieces, b"files": [
            {b"length": 100, b"path": [b"E01.mkv"]},
            {b"length": 28, b"path": [b"_____padding_file_0_if you see this file, please update to BitComet____"]},
            {b"length": 100, b"path": [b"E02.mkv"]},
            {b"length": 28, b"path": [b".pad", b"28"], b"attr": b"p"},
            {b"length": 30, b"path": [b"E03.mkv"]}]}
        raw = lt.bencode({b"info": info})
    else:
        root = tmp_path / "src"
        sizes = {"E01.mkv": 100_000, "E02.mkv": 70_000, "E03.mkv": 50_000}
        if kind == "nested_v2":
            sizes = {"Extras/a.nfo": 1_000, "S01/E01.mkv": 100_000, "S01/E02.mkv": 16_384 * 4, "Z.mkv": 5}
        for name, size in sizes.items():
            path = root / "Pack" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(os.urandom(size))
        flags = {"hybrid": 0, "v2_only": lt.create_torrent.v2_only, "v1_only": lt.create_torrent.v1_only,
                 "nested_v2": lt.create_torrent.v2_only}[kind]
        fs = lt.file_storage()
        lt.add_files(fs, str(root / "Pack"))
        ct = lt.create_torrent(fs, 16384, flags=flags)
        lt.set_piece_hashes(ct, str(root))
        raw = lt.bencode(ct.generate())
    ti = lt.torrent_info(lt.bdecode(raw))
    fs = ti.files()
    flags_lt = [bool(fs.file_flags(i) & lt.file_storage.flag_pad_file) for i in range(fs.num_files())]
    real = [i for i in range(fs.num_files()) if not flags_lt[i]]
    every = list(range(fs.num_files()))
    # Every libtorrent index unwanted: qBittorrent's ids are 0..n-1 over the real files, never a pad's (before: the
    # BitComet and v2 kinds sent ids past qBittorrent's count; hybrid and v1-only were right already: guards)
    assert handover.qbit_ids(raw, every) == list(range(len(real))), (kind, flags_lt)
    pads = engine_mod._pads(ti)
    assert pads == flags_lt and handover.qbit_ids(raw, every, pads) == list(range(len(real)))
    assert handover.bencoded_pads(raw) == flags_lt, "the .torrent-only reading is libtorrent's own"


# ------------------------------------------------------------------ 3. a restart with a .torrent libtorrent refuses


def _refused_torrent(good: bytes) -> bytes:
    """``good`` with its piece hashes cut short: bencode-valid with an info dict (``adopt``'s check passes), refused
    by libtorrent ("invalid piece hashes")."""
    import libtorrent as lt

    d = lt.bdecode(good)
    d[b"info"][b"pieces"] = d[b"info"][b"pieces"][:-7]
    return lt.bencode(d)


@needs_libtorrent
@pytest.mark.parametrize("resume", ["kept", "refused"])
def test_a_restart_with_a_torrent_libtorrent_refuses_serves_every_other_copy(tmp_path: Path, resume: str) -> None:
    """The desk's MINOR 3, on real libtorrent: a .torrent in the state folder that libtorrent refuses (bencode-valid,
    so ``adopt.read_local`` keeps it). Round 5 parsed it to give a resume its metadata, and on a refused resume parsed
    it again outside any try: the engine's start raised, a crash loop serving no family copy. Now the other copy is
    served, and this one resumes from its resume data without the .torrent's metadata ("kept"), or waits, its state
    and files kept ("refused"); nothing raises."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Bad.Torrent", piece=32 * KiB) as (
            run, film, _seeder, tracker):
        key = run.engine.add(torrent=film.torrent, magnet=None, save_path="", category="c", play=True)
        until(lambda: all(s == 2 for s in run.engine.piece_states(key) or [0]), 30, what="whole")
        other_made = engine_swarm.make(tmp_path / "other", "Other.Film", [MiB // 2], piece=32 * KiB)
        other = run.engine.add(torrent=other_made.torrent, magnet=None, save_path="", category="c", play=True)
        run.close()
        state = run.state
        (state / "torrents" / f"{key}.torrent").write_bytes(_refused_torrent(film.torrent))
        if resume == "refused":
            (state / "resume" / f"{key}.resume").write_bytes(b"d4:junki1ee")  # bencode, but no torrent in it
        files_before = sorted(p.name for p in run.downloads.rglob("*") if p.is_file())
        again = Running(tmp_path / "engine", tracker, state=state)
        try:
            assert other in again.engine.entries, "every other copy served"
            if resume == "kept":
                assert key in again.engine.entries, "resumed from its resume data"
            else:
                assert key not in again.engine.entries and key in again.engine.parked, "it waits"
                assert (state / "torrents" / f"{key}.torrent").exists(), "its state kept"
            assert sorted(p.name for p in run.downloads.rglob("*") if p.is_file()) == files_before, "files kept"
            again.engine._adopt_safely(key)  # the tick's minute retry: no raise either
        finally:
            again.close()


@needs_libtorrent
def test_a_restart_never_takes_another_torrent_s_metadata_for_this_one(tmp_path: Path) -> None:
    """The desk's suggested check: the .torrent under this hash is another torrent's (a copy error, a crash's
    leftover). Its metadata never goes on this one's resume (an info-hash check): the copy resumes as itself."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Mine.Film", piece=32 * KiB) as (
            run, film, _seeder, tracker):
        key = run.engine.add(torrent=film.torrent, magnet=None, save_path="", category="c", play=True)
        until(lambda: all(s == 2 for s in run.engine.piece_states(key) or [0]), 30, what="whole")
        run.close()
        other = engine_swarm.make(tmp_path / "other", "Not.Mine", [MiB // 2], piece=32 * KiB)
        (run.state / "torrents" / f"{key}.torrent").write_bytes(other.torrent)
        again = Running(tmp_path / "engine", tracker, state=run.state)
        try:
            assert key in again.engine.entries
            h = again.engine.entries[key].handle
            assert str(h.info_hash()) == key
            until(lambda: again.engine.files(key), 30, what="its own metadata, from the swarm")
            assert [f["name"].split("/")[0] for f in again.engine.files(key)] == ["Mine.Film", "Mine.Film"]
        finally:
            again.close()


# ------------------------------------------------------------------ the fresh handle's smaller three


@needs_libtorrent
def test_a_fresh_handle_keeps_a_copy_paused_that_was_paused(tmp_path: Path) -> None:
    """The desk's smaller one: a member's pause (or the race's reserve) between the adopt and the swap. Before: the
    fresh handle cleared ``paused``, so the copy ran again unasked. Now it stays paused, as ``_readd_all`` keeps it."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Paused.Film", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = _finished_warm(run, film)
        entry = run.engine.entries[key]
        run.engine.adopt_warm(key, str(run.downloads))
        entry.fresh = ""  # (the tick's own swap, kept out: driven by hand below)
        run.engine.pause(key, True)
        until(lambda: entry.handle.status().flags & __import__("libtorrent").torrent_flags.paused, 10, what="paused")
        resume = run.engine._path("resume", key, "resume")
        until(lambda: resume.exists(), 10, what="resume data")
        old = entry.handle
        entry.fresh, entry.fresh_until = str(Path(run.downloads).resolve()), time.monotonic() + 30
        run.engine._fresh(key, entry, resume.read_bytes(), str(run.downloads))
        import libtorrent as lt

        assert entry.handle is not old, "swapped"
        assert entry.handle.status().flags & lt.torrent_flags.paused, "still paused"


@needs_libtorrent
def test_a_failed_fresh_add_never_brings_back_a_copy_a_delete_removed(tmp_path: Path, monkeypatch) -> None:
    """The desk's smaller one: the fresh handle's add fails. Round 5 dropped the entry and restored it from the
    state folder after the locks, so a member's delete landing in between answered "not found" and the restore
    brought the copy back. Now the same torrent is added again (its data checked) under the locks, with the file
    priorities it had; a delete that follows removes it for good."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Deleted.Film", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = _finished_warm(run, film)
        entry = run.engine.entries[key]
        run.engine.adopt_warm(key, str(run.downloads))
        entry.fresh = ""
        resume = run.engine._path("resume", key, "resume")
        until(lambda: resume.exists(), 10, what="resume data")
        prios = list(entry.handle.get_file_priorities())
        real_add = run.engine._add_handle
        calls = {"n": 0}

        def first_fails(atp: Any, warm: bool = False) -> Any:
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("add refused")
            return real_add(atp, warm=warm)

        def delete_in_between(k: str) -> None:  # round 5's restore ran here, after the locks
            run.engine.remove(k, delete_files=True)
            type(run.engine)._adopt(run.engine, k)

        monkeypatch.setattr(run.engine, "_add_handle", first_fails)
        monkeypatch.setattr(run.engine, "_adopt", delete_in_between)
        entry.fresh, entry.fresh_until = str(Path(run.downloads).resolve()), time.monotonic() + 30
        run.engine._fresh(key, entry, resume.read_bytes(), str(run.downloads))
        assert run.engine.entries.get(key) is entry and entry.handle.is_valid(), "the same copy, a live handle"
        assert list(entry.handle.get_file_priorities()) == prios, "the file priorities it had"
        run.engine.remove(key, delete_files=True)
        assert key not in run.engine.entries
        until(lambda: not run.engine.ses.get_torrents(), 10, what="nothing left in the session")


@needs_libtorrent
def test_past_fresh_wait_even_a_save_at_the_new_path_makes_no_fresh_handle(tmp_path: Path) -> None:
    """The desk's smaller one: FRESH_WAIT was documented as giving up, but a save naming the new path after it still
    swapped the handle, minutes into a film. Now past it, nothing is swapped whatever the save names."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Late.Save", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = _finished_warm(run, film)
        entry = run.engine.entries[key]
        run.engine.adopt_warm(key, str(run.downloads))
        entry.fresh = ""
        resume = run.engine._path("resume", key, "resume")
        until(lambda: resume.exists(), 10, what="resume data")
        old = entry.handle
        entry.fresh, entry.fresh_until = str(Path(run.downloads).resolve()), time.monotonic() - 1
        run.engine._fresh(key, entry, resume.read_bytes(), str(run.downloads))
        assert entry.handle is old and not entry.fresh


def test_bencoded_pads_reads_nothing_it_can_t_read() -> None:
    assert handover.bencoded_pads(b"not bencoded") is None
    assert handover.qbit_ids(b"not bencoded", [0, 2]) == [0, 2], "unreadable: unchanged"
    one = b"d4:infod6:lengthi5e4:name1:a12:piece lengthi16384e6:pieces20:" + b"x" * 20 + b"ee"
    assert handover.bencoded_pads(one) == [False]
    assert json.dumps(handover.qbit_ids(one, [0])) == "[0]"
