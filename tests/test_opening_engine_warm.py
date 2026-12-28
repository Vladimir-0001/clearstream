"""Day 28 (opening_engine/lease.py; docs/OPENING-ENGINE.md "Warms"): the engine's warm class on real libtorrent 2.0
(tests/engine_swarm.py's loopback swarm), for what the contract (tests/test_engine_contract.py) can't show through
the API: a warm whose opening is in is no completion (never handed over), a warm never outlives the engine run that
held it (the next start removes it with its files), and the warm's pure parts (no libtorrent)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from opening_engine import errors, lease, plan
from tests import engine_swarm
from tests.engine_swarm import KiB, MiB, needs_libtorrent, until

Conflict = getattr(errors, "Conflict", Exception)  # (before round 2: no such refusal; the check below says so)


def test_a_warm_wants_its_file_s_opening_and_its_tail_guess_only() -> None:
    span = plan.Span(offset=0, size=10 * MiB, piece_length=MiB, num_pieces=12)
    warm = lease.Warm(until=0.0, bytes=3 * MiB)
    assert lease.wanted(span, warm) == {0, 1, 2, 8, 9}
    assert lease.priorities(4, {0, 3}) == [4, 0, 0, 4]
    assert warm.expired(0.0) and not lease.Warm(until=1.0, bytes=1).expired(0.0)


def test_an_add_s_warm_fields_are_checked() -> None:
    assert lease.ask("", "", 100.0) is None, "no clearstream_warm: an ordinary add"
    asked = lease.ask("30", "", 100.0)
    assert asked is not None and asked.until == 130.0 and asked.bytes == plan.DEFAULT_NEED
    for lease_s, size in (("0", ""), ("-1", ""), ("601", ""), ("x", ""), ("30", "0"), ("30", str(512 * MiB + 1))):
        with pytest.raises(ValueError):
            lease.ask(lease_s, size, 100.0)


@needs_libtorrent
def test_a_warm_adopted_before_its_metadata_downloads_whole(tmp_path: Path) -> None:
    """Found by the greedy slow-catalog gate (2026-11-28 10:20 UTC): the press adopted its warm 0.1 s before the
    magnet's metadata, and the adopted copy never downloaded. A warm magnet waits in upload mode until it is shaped,
    and only the shaping lifted it; adoption cleared the warm first, so nothing ever did. Adoption lifts it now."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Early.Pack", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = run.engine.add(torrent=None, magnet=film.magnet(), save_path=str(run.downloads / ".cs-warm" / "0"),
                             category="c", play=True, warming=lease.Warm(until=1e12, bytes=64 * KiB))
        early = not run.engine.entries[key].handle.status().has_metadata
        run.engine.adopt_warm(key, str(run.downloads))
        assert early, "the scenario: adopted before the metadata (the swarm answered first: re-run)"
        until(lambda: (p := run.engine.piece_states(key)) and all(s == 2 for s in p), 60, what="the whole download")
        assert run.engine.infos({key}, None), "listed, an ordinary Play copy"


def _warm(run: Any, film: Any, slot: str = "0") -> str:
    return run.engine.add(torrent=None, magnet=film.magnet(), save_path=str(run.downloads / ".cs-warm" / slot),
                          category="c", play=True, warming=lease.Warm(until=1e12, bytes=64 * KiB))


@needs_libtorrent
def test_a_pick_warm_fetches_nothing_until_its_file_is_named_then_only_that_file(tmp_path: Path) -> None:
    """Round 4, a season pack's episode, on real libtorrent: a ``pick`` warm asks for no piece before the app names its
    file (the metadata still comes); a focus naming file 1 shapes it to that file's opening and tail; adopted, only
    file 1 is wanted (the press's own selection for that episode) and it downloads whole, file 0 never touched.
    Before: every warm was shaped on the largest file (file 0 here), which for a pack is the wrong episode."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Pick.Pack", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = run.engine.add(torrent=None, magnet=film.magnet(), save_path=str(run.downloads / ".cs-warm" / "0"),
                             category="c", play=True,
                             warming=lease.Warm(until=1e12, bytes=64 * KiB, pick=True))
        until(lambda: run.engine.files(key), 30, what="the metadata")
        time.sleep(2.0)  # at 2 MiB/s the whole 1.5 MiB would be in by now, were it asking
        assert not any(s == 2 for s in run.engine.piece_states(key)), "nothing fetched before its file is named"
        run.engine.focus(key, {"file": 1, "index": [], "need": 64 * KiB, "position": 0})
        first, last = 32, 47  # file 1 (512 KiB at 1 MiB): pieces 32-47
        until(lambda: (p := run.engine.piece_states(key)) and all(p[i] == 2 for i in (first, first + 1, last - 1, last)),
              30, what="file 1's opening and tail")
        assert not any(s == 2 for s in run.engine.piece_states(key)[:first]), "file 0 untouched"
        run.engine.adopt_warm(key, str(run.downloads))
        assert list(run.engine.entries[key].handle.get_file_priorities()) == [0, 4], "only file 1 wanted"
        until(lambda: all(s == 2 for s in run.engine.piece_states(key)[first:]), 30, what="file 1 whole")
        assert not any(s == 2 for s in run.engine.piece_states(key)[:first]), "file 0 still untouched"


def _finished_warm(run: Any, film: Any) -> str:
    """A film warm whose opening (file 0's first 64 KiB and its last 2 pieces) is all in: libtorrent calls it finished."""
    key = _warm(run, film)
    until(lambda: (p := run.engine.piece_states(key)) and all(p[i] == 2 for i in (0, 1, 30, 31)), 30,
          what="the warm's opening")
    until(lambda: run.engine.entries[key].handle.status().is_finished, 10, what="finished")
    return key


@needs_libtorrent
def test_an_adopt_answers_at_once_and_the_tick_gives_the_finished_copy_a_fresh_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Round 5, the desk's M1: the adopt of a finished warm (its seeds dropped at "finished") answers without waiting
    for resume data, and the engine's own tick re-adds it from the first resume data naming the new save path, after
    which the one-seed swarm's seed is dialled again and the copy downloads whole. Before: the answer waited for resume
    data (0.5-1 s on top of the move wait) and swapped the handle inline, or gave up at 1 s with the old one."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Fresh.Film", piece=32 * KiB) as (
            run, film, seeder, _tracker):
        key = _finished_warm(run, film)
        entry = run.engine.entries[key]
        old = entry.handle
        # Exercise the dropped-seeds fallback path (num_peers == 0 when adopt_warm runs, e.g. remote seeders
        # disconnected at "finished"); the in-place keep-peers path is covered in tests/test_d36_neon_v2_slice2.py.
        seeder.ses.pause()
        until(lambda: entry.handle.status().num_peers == 0, 10, what="warm peers dropped")
        # Day 35 (#479 CI 4538 attempt 3: "answered in 0.01 s, before any fresh handle"): the live tick thread could
        # swap entry.handle right after adopt_warm requested resume data and before this thread read entry.handle.
        # Gating _fresh proves both halves structurally: adopt_warm returns without calling or waiting on _fresh
        # (entry.handle is still old), and once released the tick thread (not the caller) makes the fresh handle.
        allow_fresh = threading.Event()
        fresh_threads: list[threading.Thread] = []
        orig_fresh = run.engine._fresh

        def gated_fresh(*args: Any, **kwargs: Any) -> None:
            fresh_threads.append(threading.current_thread())
            assert allow_fresh.wait(30), "test never released _fresh"
            orig_fresh(*args, **kwargs)

        monkeypatch.setattr(run.engine, "_fresh", gated_fresh)
        try:
            answer = run.engine.adopt_warm(key, str(run.downloads))
            assert answer["moved"] is True
            assert entry.handle is old, "adopt_warm answered before any fresh handle (the tick makes it)"
        finally:
            seeder.ses.resume()
            allow_fresh.set()
        until(lambda: entry.handle is not old, 10, what="the tick's fresh handle")
        assert fresh_threads and all(t is not threading.current_thread() for t in fresh_threads), \
            "the tick thread makes the fresh handle, not adopt_warm"
        assert not entry.fresh, "once"
        until(lambda: all(s == 2 for s in run.engine.piece_states(key)), 30, what="the adopted copy whole")
        assert len(run.engine.ses.get_torrents()) == 1, "one handle: the old one is gone"
        assert run.engine.entries[key].save_path == str(run.downloads)


@needs_libtorrent
@pytest.mark.parametrize("case", ["removed", "handing_over", "invalid_handle"])
def test_a_fresh_handle_is_never_made_for_a_copy_that_is_no_longer_the_engine_s_own(tmp_path: Path, case: str) -> None:
    """Round 5, the desk's M2: the fresh handle re-checks, under the engine's and the entry's locks, that the copy is
    still the engine's own entry, outside a hand-over, with a valid handle. Else nothing is added: a copy the router
    dropped without its files (qBittorrent may take the same files next) never comes back as a ghost handle in no
    entry, writing beside qBittorrent or re-creating removed files."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Ghost.Film", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = _finished_warm(run, film)
        entry = run.engine.entries[key]
        run.engine.adopt_warm(key, str(run.downloads))
        entry.fresh = ""  # the tick's own swap, kept out: the check below drives it by hand
        resume = run.engine._path("resume", key, "resume")
        until(lambda: resume.exists(), 10, what="resume data")
        buf = resume.read_bytes()
        if case == "removed":
            run.engine.remove(key, delete_files=False)  # the router's drop of an "uncertain" copy, files kept
        elif case == "handing_over":
            entry.claim.busy = True
        else:
            run.engine.ses.remove_torrent(entry.handle, 0)
            until(lambda: not entry.handle.is_valid(), 10, what="the handle invalid")
        before = len(run.engine.ses.get_torrents())
        engine_swarm.quiet_tick(run.engine)  # (day 30: only this test's own call makes or skips the fresh handle)
        entry.fresh, entry.fresh_until = str(Path(run.downloads).resolve()), time.monotonic() + 30
        run.engine._fresh(key, entry, buf, str(run.downloads))
        assert len(run.engine.ses.get_torrents()) == before, "no torrent added"
        assert not entry.fresh, "skipped for good"
        if case == "handing_over":
            assert run.engine.entries[key] is entry and entry.handle.is_valid(), "its handle untouched"
            entry.claim.busy = False
        elif case == "invalid_handle":
            run.engine.entries.pop(key, None)  # (the scenario's dead handle, out of the engine's close)


@needs_libtorrent
def test_a_fresh_handle_s_errors_never_leave_a_dead_handle(tmp_path: Path, monkeypatch) -> None:
    """Round 5 (the desk's M2): resume data libtorrent refuses keeps the old handle, untouched; an add that fails after
    the old handle is out never leaves a dead handle (before: every read of it answered 500). Round 6: it is added
    again under the locks (its data checked), and only if that fails too is it out of the engine."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Error.Film", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = _finished_warm(run, film)
        entry = run.engine.entries[key]
        run.engine.adopt_warm(key, str(run.downloads))
        entry.fresh = ""  # (the tick's own swap, kept out)
        resume = run.engine._path("resume", key, "resume")
        until(lambda: resume.exists(), 10, what="resume data")
        target = str(Path(run.downloads).resolve())
        engine_swarm.quiet_tick(run.engine)

        old = entry.handle
        entry.fresh, entry.fresh_until = target, time.monotonic() + 30
        # Day 30 (CI 4048): a save the adopt asked for, answered now. A live tick made the fresh handle from it
        # behind the test's back (every time, with this 1 s); a quiet tick never handles it
        entry.handle.save_resume_data()
        time.sleep(1.0)
        run.engine._fresh(key, entry, b"not bencoded", str(run.downloads))
        assert entry.handle is old and old.is_valid() and run.engine.entries[key] is entry, "refused: the old handle"

        def refuse(_atp: Any, warm: bool = False) -> Any:
            raise RuntimeError("add refused")

        monkeypatch.setattr(run.engine, "_add_handle", refuse)
        entry.fresh, entry.fresh_until = target, time.monotonic() + 30
        run.engine._fresh(key, entry, resume.read_bytes(), str(run.downloads))
        # Round 6: every add refused (the fresh one and its recheck): out of the engine, its files and state kept,
        # never a dead handle (a re-add that works is tests/test_opening_engine_r6.py's)
        assert key not in run.engine.entries and not run.engine.ses.get_torrents()
        assert resume.exists() and any(p.is_file() for p in run.downloads.rglob("*")), "its state and files kept"


@needs_libtorrent
def test_a_torrent_added_again_from_its_resume_data_keeps_its_file_list(tmp_path: Path) -> None:
    """Round 5, found on real libtorrent 2.0.11: the engine's resume data has no info dictionary (no
    ``save_info_dict``), so a tunnel change's ``_readd_all`` left every copy with no file list (``files`` answered []:
    2 files before, 0 after) until peers sent the metadata again, and a restart's resume did the same. The old handle's
    metadata (a restart: its .torrent) now goes with it."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Readd.Film", piece=32 * KiB) as (
            run, film, seeder, _tracker):
        key = run.engine.add(torrent=None, magnet=film.magnet(), save_path=str(run.downloads), category="c", play=True)
        until(lambda: all(s == 2 for s in run.engine.piece_states(key) or [0]), 30, what="whole")
        until(lambda: run.engine._path("resume", key, "resume").exists(), 15, what="a resume file")
        seeder.ses.pause()  # no peer to send the metadata again: what the copy has is its own
        run.engine._readd_all()
        assert len(run.engine.files(key)) == 2, "the tunnel change kept its file list"
        # A restart's path for it: out of the session, then from its state folder (resume data and .torrent)
        run.engine.ses.remove_torrent(run.engine.entries.pop(key).handle, 0)
        until(lambda: not run.engine.ses.get_torrents(), 10, what="removed")
        run.engine._adopt(key)
        assert len(run.engine.files(key)) == 2, "a restart's resume kept it too"
        assert len(run.engine.ses.get_torrents()) == 1


@needs_libtorrent
def test_an_earlier_save_naming_the_warm_folder_makes_no_fresh_handle(tmp_path: Path) -> None:
    """Round 5: resume data from before the move (the warm folder's path) never makes the fresh handle: that would
    re-add the copy where it no longer is. The move's own save does it."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Early.Save", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = _finished_warm(run, film)
        entry = run.engine.entries[key]
        run.engine.adopt_warm(key, str(run.downloads))
        entry.fresh = ""
        resume = run.engine._path("resume", key, "resume")
        until(lambda: resume.exists(), 10, what="resume data")
        engine_swarm.quiet_tick(run.engine)  # (day 30: only this test's own calls make or skip the fresh handle)
        old = entry.handle
        entry.fresh, entry.fresh_until = str(Path(run.downloads).resolve()), time.monotonic() + 30
        run.engine._fresh(key, entry, resume.read_bytes(), str(run.downloads / ".cs-warm" / "0"))
        assert entry.handle is old and entry.fresh, "not this one: still waiting for the new path's"
        entry.fresh_until = time.monotonic() - 1
        run.engine._fresh(key, entry, resume.read_bytes(), str(run.downloads / ".cs-warm" / "0"))
        assert entry.handle is old and not entry.fresh, "past FRESH_WAIT: given up, the old handle kept"


@needs_libtorrent
def test_a_resume_file_is_written_whole_under_a_name_of_its_own(tmp_path: Path, monkeypatch) -> None:
    """Round 5 (the desk's MINOR): each write has its own temporary name (``shutdown``'s pump and the tick may write one
    torrent's at once), a failed write leaves no ``.part``, and ``_forget`` removes any left by a crash."""
    import os

    from opening_engine.engine import Engine

    path = tmp_path / ("ab" * 20 + ".resume")
    Engine._write_whole(path, b"one")
    Engine._write_whole(path, b"two")
    assert path.read_bytes() == b"two" and not list(tmp_path.glob("*.part"))

    def broken(_src: Any, _dst: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken)
    with pytest.raises(OSError):
        Engine._write_whole(path, b"three")
    monkeypatch.undo()
    assert path.read_bytes() == b"two" and not list(tmp_path.glob("*.part")), "no .part left by a failed write"
    key = "ab" * 20  # a crash's leftover goes with the torrent's state
    (tmp_path / "resume").mkdir()
    left = tmp_path / "resume" / f"{key}.x1y2.part"
    left.write_bytes(b"half")
    state = SimpleNamespace(cfg=SimpleNamespace(state=tmp_path), _path=lambda sub, k, ext: tmp_path / sub / f"{k}.{ext}")
    Engine._forget(state, key)  # type: ignore[arg-type]
    assert not left.exists()


@needs_libtorrent
def test_an_adopt_answered_too_late_leaves_the_press_s_copy_and_its_files_on_disk(tmp_path: Path, monkeypatch) -> None:
    """Round 2, the desk's MAJOR, on real libtorrent: the app's greedy layer and router against a real engine whose
    adopt is done (the copy moved into the save path, a Play copy) but answers after the app's 2 s bound. Before: the
    timeout's handler deleted the hash WITH its files. Now the app never deletes it: the router takes the hash as a
    fall-back's (the press goes to qBittorrent), and its next list drops the engine's copy WITHOUT its files, which
    stay on the disk."""
    import asyncio
    import time
    from types import SimpleNamespace

    import httpx

    from app import greedy
    from app.engine import DeadlineEngine, EngineRouter
    from app.qbit import QbitClient
    from tests.conftest import FAKE_QBIT_PASS, FAKE_QBIT_USER, FakeQbit

    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=2 * MiB, name="Late.Pack", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = _warm(run, film)
        until(lambda: (p := run.engine.piece_states(key)) and all(p[i] for i in (0, 1)), 30, what="the warm's opening")
        real = run.engine.adopt_warm

        def late(k: str, save_path: str) -> dict[str, Any]:
            answer = real(k, save_path)
            time.sleep(4.0)  # done, and the answer comes after the app's 2 s bound
            return answer

        monkeypatch.setattr(run.engine, "adopt_warm", late)
        fake = FakeQbit()
        router = EngineRouter(QbitClient("http://qbittorrent:8080", FAKE_QBIT_USER, FAKE_QBIT_PASS,
                                         transport=httpx.MockTransport(fake.handler)),
                              DeadlineEngine(engine_swarm.TOKEN, socket=run.socket))
        router.opening.warms = True
        # (day 37 round 3: the engine's adoption asks ``greedy._taken``, which reads the downloads folder, as
        # production's settings carry it)
        settings = SimpleNamespace(greedy=True, qbit_automation=True, qbit_save_path=str(run.downloads),
                                   downloads_dir=run.downloads, qbit_category="c", greedy_warm_bytes=64 * KiB)
        layer = greedy.Greedy(SimpleNamespace(settings=settings, qbit=router))
        warm = greedy.Warm("member", ("movie", "tt1", None, None), "sheet", key, 0, time.monotonic(), time.monotonic(),
                           engine=True)
        layer._warms["member"] = warm

        async def press() -> bool:
            try:
                adopted = await layer._adopt_engine(warm)
                router.opening._read_cache.clear()
                await router.torrents()  # the press's own look at the household's list: the fall-back drops it
                return adopted
            finally:
                await router.aclose()

        adopted = asyncio.run(press())
        moved = run.downloads / "Late.Pack"
        until(lambda: key not in run.engine.entries, 30, what="the engine's copy dropped")
        assert moved.is_dir() and any(p.stat().st_size for p in moved.iterdir()), "the press's files stay on the disk"
        assert adopted is False and key in router._fallen, "the press goes to qBittorrent, a fall-back"


@needs_libtorrent
def test_a_lease_ending_during_an_adopt_never_takes_the_adopted_copy(tmp_path: Path) -> None:
    """Round 2 (desk MINOR): ``_expire_warms`` checked ``entry.warm`` outside the entry's lock, so a press adopting the
    warm at the moment its lease ended lost the adopted copy with its files. Made deterministic: the test holds the
    entry's lock as an adopt in progress does, lets the lease end, and runs the expiry beside it; then does what the
    adopt does under that lock (the warm becomes a Play copy) and lets go. Before: the expiry removed it at once, lock
    or not. Now it waits for the lock, finds it adopted, and leaves it."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=512 * KiB, name="Race.Pack", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = _warm(run, film)
        entry = run.engine.entries[key]
        with entry.lock:  # an adopt in progress
            entry.warm.until = 0.0  # its lease ends now
            expiry = threading.Thread(target=run.engine._expire_warms, args=(1.0,), daemon=True)
            expiry.start()
            expiry.join(1.5)
            removed_meanwhile = key not in run.engine.entries
            entry.warm = None  # the adopt: a Play copy from here on
        expiry.join(10)
        assert not removed_meanwhile, "the expiry removed the warm while an adopt held it"
        assert key in run.engine.entries and run.engine.infos({key}, None), "the adopted copy stays, listed"


@needs_libtorrent
def test_an_adopt_never_replaces_a_file_already_in_the_save_path(tmp_path: Path) -> None:
    """Round 2 (desk MINOR): ``move_storage`` replaced files of the same names in the downloads folder (a "remove,
    keep files" leftover, another release's file). Now the adopt is refused (409: the press adds afresh), the file
    already there is untouched, and the warm stays a warm."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=512 * KiB, name="Kept.Pack", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = _warm(run, film)
        until(lambda: run.engine.files(key), 30, what="the metadata")
        theirs = run.downloads / run.engine.files(key)[0]["name"]
        theirs.parent.mkdir(parents=True, exist_ok=True)
        theirs.write_bytes(b"someone's own file" * 64)
        before = theirs.read_bytes()
        with pytest.raises(Conflict):
            run.engine.adopt_warm(key, str(run.downloads))
        assert theirs.read_bytes() == before, "the file already there is untouched"
        assert run.engine.entries[key].warm is not None and not run.engine.infos({key}, None), "still a warm"


class _Copy:
    """Day 37 round 4 (m3): another copy's handle as ``Engine._name_held`` reads it (its top name, its save path)."""

    def __init__(self, name: str, save_path: str) -> None:
        self.name, self.save_path = name, save_path

    def torrent_file(self) -> Any:
        return SimpleNamespace(files=lambda: SimpleNamespace(file_path=lambda _i: f"{self.name}/e01.mkv"))

    def status(self) -> Any:
        return SimpleNamespace(save_path=self.save_path, name=self.name)


@needs_libtorrent
@pytest.mark.parametrize("warm", [False, True])
def test_an_adopt_is_refused_over_another_copy_of_its_name_and_never_over_a_warm_at_rest(tmp_path: Path,
                                                                                       warm: bool) -> None:
    """Day 37 round 4 (the desk's security review of #512 r3, m3): the engine's own same-name refusal, on real
    libtorrent. Another copy of the warm's top name listed in the save path (its files maybe not written yet: none
    are here, so the file check passes) refuses the adopt (409: the press adds afresh), the warm stays a warm. Another
    warm of that name at rest in its own ``.cs-warm`` folder doesn't (r3 refused it: Major 1)."""
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=512 * KiB, name="Named.Pack", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        key = _warm(run, film)
        until(lambda: run.engine.files(key), 30, what="the metadata")
        top = run.engine.files(key)[0]["name"].split("/")[0]
        where = str(run.downloads / ".cs-warm" / "5") if warm else str(run.downloads)
        other = SimpleNamespace(handle=_Copy(top, where), warm=object() if warm else None, save_path=where,
                                adopted_to="", fresh="")
        with run.engine.lock:  # (the stand-in is never seen by the engine's own ticks: the lock is held throughout)
            run.engine.entries["f" * 40] = other
            try:
                if warm:
                    run.engine.adopt_warm(key, str(run.downloads))
                else:
                    with pytest.raises(Conflict, match="same name"):
                        run.engine.adopt_warm(key, str(run.downloads))
            finally:
                run.engine.entries.pop("f" * 40, None)
        assert (run.engine.entries[key].warm is None) is warm, "adopted beside a warm at rest; else still a warm"


@needs_libtorrent
def test_a_warm_lives_only_in_the_warm_folder_and_only_so_many(tmp_path: Path, monkeypatch) -> None:
    """Round 2 (desk NITs): a warm saved anywhere but ``<downloads>/.cs-warm/`` is refused, and so is one past
    WARMS_MAX."""
    monkeypatch.setattr(lease, "WARMS_MAX", 1, raising=False)
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=512 * KiB, name="Folder.Pack", piece=32 * KiB) as (
            run, film, _seeder, _tracker):
        with pytest.raises(ValueError, match=".cs-warm"):
            run.engine.add(torrent=None, magnet=film.magnet(), save_path=str(run.downloads), category="c", play=True,
                           warming=lease.Warm(until=1e12, bytes=64 * KiB))
        _warm(run, film)
        other = f"magnet:?xt=urn:btih:{'ab' * 20}&dn=other"
        with pytest.raises(ValueError, match="too many"):
            run.engine.add(torrent=None, magnet=other, save_path=str(run.downloads / ".cs-warm" / "1"), category="c",
                           play=True, warming=lease.Warm(until=1e12, bytes=64 * KiB))


@needs_libtorrent
def test_a_warm_is_never_a_completion_and_the_next_engine_start_removes_it_with_its_files(tmp_path: Path) -> None:
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=512 * KiB, name="Warm.Pack", piece=32 * KiB) as (
            run, film, _seeder, tracker):
        warm_dir = run.downloads / ".cs-warm" / "0"
        key = run.engine.add(torrent=None, magnet=film.magnet(), save_path=str(warm_dir), category="c", play=True,
                             warming=lease.Warm(until=1e12, bytes=64 * KiB))
        # Day 37 (flake team; CI 4707, 4711): the wait took a piece in libtorrent's download queue (1) as in, and
        # libtorrent 2.0.11 reports a piece as had (2) once hashed from its store buffer, before the write reaches the
        # file (Riptide's probe: piece 30 had, 20,480 of its bytes still zero). Either way Warm.Pack could be missing
        # at the check below. The wait is now for the opening's own bytes in the file.
        opening, pl = (0, 1, 30, 31), film.piece_length
        source, first = film.files[0].read_bytes(), warm_dir / "Warm.Pack" / film.files[0].name

        def opening_on_disk() -> bool:
            p = run.engine.piece_states(key)
            if not (p and all(p[i] == 2 for i in opening) and first.is_file()):
                return False
            with first.open("rb") as fh:
                return all(fh.seek(i * pl) is not None and fh.read(pl) == source[i * pl:(i + 1) * pl] for i in opening)

        until(opening_on_disk, 30, what="the warm's opening had and on disk")
        assert run.engine.entries[key].completion_on == 0, "its opening in is no completion: never handed over"
        assert (warm_dir / "Warm.Pack").is_dir() and run.engine.infos(set(), None) == []
        run.close()  # the engine stops (a redeploy); the swarm's own close later finds it closed
        again = engine_swarm.Running(run.base, tracker, state=run.state)
        try:
            assert key not in again.engine.entries and again.engine.infos(set(), None) == []
            until(lambda: not any(p.stat().st_size for p in (warm_dir / "Warm.Pack").glob("*"))
                  if (warm_dir / "Warm.Pack").is_dir() else True, 30, what="the warm's files gone")
            assert not (run.state / "meta" / f"{key}.json").exists(), "and its state"
        finally:
            again.close()
