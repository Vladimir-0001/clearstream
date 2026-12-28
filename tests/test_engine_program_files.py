"""Bugfinder #167 (12-25, docs/OPENING-ENGINE.md "December 25: program files"): a copy held a large Windows program
named after the film next to a short decoy video, and the engine downloaded both into the library. qBittorrent skips
such files; the engine had no list. Now a program or script file is set to priority 0 once the file list is known and
before any data is asked for, on every path: a .torrent add, a magnet, a warm and its adoption, a restart, a pack's
file choice, the hand-over. Every name here is invented and every file is random bytes from tests/engine_swarm.py:
no real program anywhere."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from opening_engine import handover, lease
from tests import engine_swarm
from tests.engine_swarm import KiB, MiB, needs_libtorrent, until

PIECE = 32 * KiB


# --- the names (no libtorrent) ---

def test_a_program_counts_by_its_last_ending_in_any_letter_case() -> None:
    from opening_engine import unsafe  # (inside: on the base this module is missing, the swarm tests still run)

    for name in ("Film.Name.2026.1080p.WEB.exe", "FILM.EXE", "film.mkv.exe", "Film.2026.MKV.Scr", "setup.msi",
                 "codec.ps1", "Play.Me.lnk", "run.bat", "x.cmd", "x.com", "x.pif", "x.vbs", "x.js", "x.jse",
                 "x.wsf", "x.hta", "x.jar", "x.apk", "x.dll", "x.reg", "film.exe.", "film.exe ", "film.exe. .",
                 "Folder/sub/Film.exe", "Folder\\Film.EXE"):
        assert unsafe.is_program(name), name
    for name in ("Film.Name.2026.1080p.WEB.mkv", "film.exe.mkv", "readme.txt", "data.json", "subs.srt", "exe",
                 "film", "Film.2026.Combo", "film.mp4", "Folder.exe/film.mkv", ""):
        assert not unsafe.is_program(name), name


def _entry(path: list[bytes], size: int, attr: bytes = b"") -> dict[bytes, Any]:
    return {b"length": size, b"path": path, **({b"attr": attr} if attr else {})}


def test_program_ids_follow_libtorrent_s_file_order() -> None:
    from opening_engine import unsafe

    v1 = engine_swarm.bencode({b"info": {b"name": b"Pack", b"piece length": 128, b"pieces": b"", b"files": [
        _entry([b"Film.mkv"], 100), _entry([b".pad", b"28"], 28, b"p"), _entry([b"Extras", b"Setup.EXE"], 100),
        _entry([b"readme.txt"], 5), _entry([b"Codec.mkv.ps1"], 5)]}})
    assert unsafe.program_ids(v1) == [2, 4], "the pad counts, as libtorrent counts it"
    one = engine_swarm.bencode({b"info": {b"name": b"Film.2026.exe", b"piece length": 128, b"pieces": b"",
                                          b"length": 100}})
    assert unsafe.program_ids(one) == [0]
    film = engine_swarm.bencode({b"info": {b"name": b"Film.2026.mkv", b"piece length": 128, b"pieces": b"",
                                           b"length": 100}})
    assert unsafe.program_ids(film) == []
    leaf = {b"": {b"length": 100, b"pieces root": b"r" * 32}}
    v2 = engine_swarm.bencode({b"info": {b"name": b"T", b"piece length": 16 * KiB, b"meta version": 2,
                                         b"file tree": {b"b.exe": leaf, b"a.mkv": leaf, b"c": {b"d.MSI": leaf}}}})
    assert unsafe.program_ids(v2) == [2, 4], "a.mkv 0 (pad 1), b.exe 2 (pad 3), c/d.MSI 4"
    assert unsafe.program_ids(b"not a torrent") == []


# --- real libtorrent on the loopback swarm ---

def _on_disk(run: Any, made: Any, i: int) -> Path:
    parts = made.files[i].parts
    return run.downloads.joinpath(*parts[parts.index(made.name):])


def _no_data(path: Path) -> bool:
    """Nothing of the file is in the library: no file, or one with only zeros (never a real byte of it)."""
    return not path.exists() or not path.read_bytes().strip(b"\0")


def _pieces(made: Any, sizes: list[int], i: int) -> range:
    start = sum(sizes[:i])
    return range(start // made.piece_length, (start + sizes[i] - 1) // made.piece_length + 1)


def _whole(run: Any, key: str, made: Any, sizes: list[int], i: int, what: str) -> None:
    until(lambda: (p := run.engine.piece_states(key)) and all(p[n] == 2 for n in _pieces(made, sizes, i)), 60,
          what=what)


def _never_fetched(run: Any, key: str, made: Any, sizes: list[int], i: int, *, shared: set[int] = frozenset()) -> None:
    """File ``i`` is priority 0 and none of its own pieces (``shared``: also a wanted file's) is in."""
    assert run.engine.files(key)[i]["priority"] == 0, f"file {i}: priority 0"
    states = run.engine.piece_states(key)
    got = [n for n in _pieces(made, sizes, i) if n not in shared and states[n] != 0]
    assert not got, f"file {i}: none of its pieces fetched, got {len(got)}"
    assert _no_data(_on_disk(run, made, i)), f"file {i}: no byte of it in the library"


SHAPE = ["Film.Name.2026.1080p.WEB.exe", "readme/readme.mkv"]  # the 12-25 shape: a big program, a short decoy
SHAPE_SIZES = [2 * MiB, 256 * KiB]


@needs_libtorrent
@pytest.mark.parametrize("how", ["torrent", "magnet"])
def test_the_12_25_shape_downloads_the_decoy_only_never_the_program(tmp_path: Path, how: str) -> None:
    """The program is the largest file (the engine's own pick before, so it came first); the decoy video downloads,
    the program never does, by .torrent (file list at the add) and by magnet (file list from peers)."""
    with engine_swarm.swarm(tmp_path, SHAPE_SIZES, name="Shape.Film", piece=PIECE, names=SHAPE) as (
            run, made, _seeder, _tracker):
        key = run.engine.add(torrent=made.torrent if how == "torrent" else None,
                             magnet=made.magnet() if how == "magnet" else None,
                             save_path=str(run.downloads), category="c", play=True)
        _whole(run, key, made, SHAPE_SIZES, 1, "the decoy video")
        time.sleep(1.5)  # at 4 MiB/s the 2 MiB program would be in by now, were it asked for
        _never_fetched(run, key, made, SHAPE_SIZES, 0)
        assert run.engine.files(key)[1]["priority"] != 0


@needs_libtorrent
def test_a_99_byte_program_beside_a_real_film_never_holds_the_film_back(tmp_path: Path) -> None:
    """The harmless case: a tiny tracker-brand program sharing the film's last piece. The film downloads whole and
    byte-for-byte; the program is never written to the library (its bytes of the shared piece stay in the part file)."""
    names, sizes = ["Film.Name.2026.1080p.WEB.mkv", "SITE_DO_NOT_MIRROR.exe"], [MiB + 1000, 99]
    with engine_swarm.swarm(tmp_path, sizes, name="Tiny.Exe", piece=PIECE, names=names) as (
            run, made, _seeder, _tracker):
        key = run.engine.add(torrent=made.torrent, magnet=None, save_path=str(run.downloads), category="c", play=True)
        _whole(run, key, made, sizes, 0, "the film")
        assert _on_disk(run, made, 0).read_bytes() == made.files[0].read_bytes(), "the film, byte for byte"
        time.sleep(1.5)  # a window for a wrong ask to show (an absence check: load only lengthens it)
        _never_fetched(run, key, made, sizes, 1, shared={len(made.files[0].read_bytes()) // PIECE})


@needs_libtorrent
def test_upper_case_and_double_endings_are_programs_too(tmp_path: Path) -> None:
    names = ["Film.2026.1080p.mkv", "Film.2026.1080p.MKV.EXE", "Codec.Ps1", "Install.Cmd"]
    sizes = [MiB, 2 * MiB, 40 * KiB, 40 * KiB]
    with engine_swarm.swarm(tmp_path, sizes, name="Case.Film", piece=PIECE, names=names) as (
            run, made, _seeder, _tracker):
        key = run.engine.add(torrent=None, magnet=made.magnet(), save_path=str(run.downloads), category="c",
                             play=True)
        _whole(run, key, made, sizes, 0, "the film")
        time.sleep(1.5)
        for i in (1, 2, 3):
            _never_fetched(run, key, made, sizes, i)


@needs_libtorrent
def test_a_pack_s_program_stays_off_whatever_is_asked(tmp_path: Path) -> None:
    """A season pack with a bundled "player": the app turning every file on, or focusing the program, never fetches
    it; the episodes download."""
    names = ["Show.S01E01.mkv", "Show.S01E02.mkv", "Bonus/Player.Setup.exe"]
    sizes = [MiB, MiB, MiB]
    with engine_swarm.swarm(tmp_path, sizes, name="Show.S01", piece=PIECE, names=names) as (
            run, made, _seeder, _tracker):
        key = run.engine.add(torrent=made.torrent, magnet=None, save_path=str(run.downloads), category="c", play=True)
        until(lambda: run.engine.files(key), 30, what="the file list")
        run.engine.set_file_priority(key, [0, 1, 2], 1)
        with pytest.raises(ValueError):
            run.engine.focus(key, {"file": 2, "index": [], "need": 64 * KiB, "position": 0})
        _whole(run, key, made, sizes, 0, "episode 1")
        _whole(run, key, made, sizes, 1, "episode 2")
        time.sleep(1.0)
        _never_fetched(run, key, made, sizes, 2)


@needs_libtorrent
def test_a_warm_never_fetches_the_program_and_neither_does_its_adoption(tmp_path: Path) -> None:
    """A warm-up (a magnet waiting in upload mode for its file list) shapes the largest file it may fetch: the decoy,
    not the bigger program. Adopted by a press, the copy downloads whole except the program."""
    with engine_swarm.swarm(tmp_path, SHAPE_SIZES, name="Warm.Film", piece=PIECE, names=SHAPE) as (
            run, made, _seeder, _tracker):
        key = run.engine.add(torrent=None, magnet=made.magnet(), save_path=str(run.downloads / ".cs-warm" / "0"),
                             category="c", play=True, warming=lease.Warm(until=1e12, bytes=64 * KiB))
        until(lambda: run.engine.files(key), 30, what="the file list")
        time.sleep(1.5)
        assert not any(s == 2 for s in run.engine.piece_states(key)[: len(_pieces(made, SHAPE_SIZES, 0))]), \
            "the warm fetched none of the program"
        run.engine.adopt_warm(key, str(run.downloads))
        _whole(run, key, made, SHAPE_SIZES, 1, "the adopted copy's video")
        time.sleep(1.5)
        _never_fetched(run, key, made, SHAPE_SIZES, 0)


@needs_libtorrent
def test_a_restart_keeps_the_program_off(tmp_path: Path) -> None:
    """Out of the session and back from its state folder (a restart's resume): the program is still priority 0 and
    still never fetched, though the resume data held the add's own choice."""
    with engine_swarm.swarm(tmp_path, SHAPE_SIZES, name="Restart.Film", piece=PIECE, names=SHAPE) as (
            run, made, _seeder, _tracker):
        key = run.engine.add(torrent=made.torrent, magnet=None, save_path=str(run.downloads), category="c", play=True)
        until(lambda: run.engine.files(key), 30, what="the file list")
        until(lambda: run.engine._path("resume", key, "resume").exists(), 15, what="a resume file")
        run.engine.ses.remove_torrent(run.engine.entries.pop(key).handle, 0)
        until(lambda: not run.engine.ses.get_torrents(), 10, what="removed")
        run.engine._adopt(key)
        _whole(run, key, made, SHAPE_SIZES, 1, "the decoy video after the restart")
        time.sleep(1.5)
        _never_fetched(run, key, made, SHAPE_SIZES, 0)


def _waiting_play_magnet(run: Any, made: Any) -> tuple[str, Any]:
    """A Play magnet with no peer yet (the swarm's seeder closed by the caller): it waits for its file list in the
    guard's upload mode, asking for nothing."""
    import libtorrent as lt

    key = run.engine.add(torrent=None, magnet=made.magnet(), save_path=str(run.downloads), category="c", play=True)
    entry = run.engine.entry(key)
    assert entry.handle.flags() & lt.torrent_flags.upload_mode, "no file list yet: the guard's upload mode"
    assert entry.guard_lift, "the guard lifts it once the file list is in"
    return key, entry


def _reseeded_film_never_the_program(run: Any, made: Any, key: str, tmp_path: Path, tracker: Any) -> None:
    """A peer at last: the file list comes, the guard masks the program, lifts the upload mode, and the decoy video
    downloads; the program never does."""
    import libtorrent as lt

    reseed = engine_swarm.Seeder(tmp_path / "seeds", made, announce=[tracker.url])
    try:
        run.connected(key, reseed)
        _whole(run, key, made, SHAPE_SIZES, 1, "the decoy video once a peer came")
        until(lambda: not run.engine.entry(key).guard_lift, 10, what="the guard saw the file list")
        assert not run.engine.entry(key).handle.flags() & lt.torrent_flags.upload_mode, "the upload mode lifted"
        time.sleep(1.5)
        _never_fetched(run, key, made, SHAPE_SIZES, 0)
    finally:
        reseed.close()


@needs_libtorrent
def test_a_restart_before_the_file_list_still_asks_once_the_list_comes(tmp_path: Path) -> None:
    """A Play magnet saved while it waited for its file list: its resume data holds the guard's upload mode. Back
    from a restart, the guard still owns that upload mode and lifts it at the file list; never a copy that comes back
    asking for nothing, for good."""
    with engine_swarm.swarm(tmp_path, SHAPE_SIZES, name="Early.Restart", piece=PIECE, names=SHAPE) as (
            run, made, seeder, tracker):
        seeder.close()
        key, entry = _waiting_play_magnet(run, made)
        resume = run.engine._path("resume", key, "resume")
        run.engine._save_resume(key, entry)
        until(resume.exists, 15, what="a resume file saved before the file list")
        run.engine.ses.remove_torrent(run.engine.entries.pop(key).handle, 0)
        until(lambda: not run.engine.ses.get_torrents(), 10, what="removed")
        run.engine._adopt(key)
        assert run.engine.entry(key).guard_lift, "restored: still the guard's upload mode to lift"
        _reseeded_film_never_the_program(run, made, key, tmp_path, tracker)


@needs_libtorrent
def test_a_swap_before_the_file_list_still_asks_once_the_list_comes(tmp_path: Path) -> None:
    """The swap path (a tunnel change's re-add, ``_readd`` → ``_swap``) of a Play magnet still waiting for its file
    list: the new handle comes from resume data in the guard's upload mode, and the guard lifts it at the list."""
    import libtorrent as lt

    with engine_swarm.swarm(tmp_path, SHAPE_SIZES, name="Early.Swap", piece=PIECE, names=SHAPE) as (
            run, made, seeder, tracker):
        seeder.close()
        key, entry = _waiting_play_magnet(run, made)
        old = entry.handle
        assert run.engine._readd(key, entry, "test swap"), "added again"
        assert run.engine.entry(key) is entry and entry.handle != old, "the same entry, a new handle"
        assert entry.handle.flags() & lt.torrent_flags.upload_mode, "still no file list: asking for nothing"
        assert entry.guard_lift, "swapped: still the guard's upload mode to lift"
        _reseeded_film_never_the_program(run, made, key, tmp_path, tracker)


@needs_libtorrent
@pytest.mark.parametrize("how", ["torrent", "magnet"])
def test_names_that_can_t_be_read_stay_shut_and_the_engine_goes_on(tmp_path: Path, how: str,
                                                                    monkeypatch: pytest.MonkeyPatch,
                                                                    caplog: pytest.LogCaptureFixture) -> None:
    """A guard that can't read a file's name keeps that file shut (never a shrug that lets it through), and no
    caller fails on it: the engine's tick goes on for every copy, and its API answers."""
    from opening_engine import engine as engine_mod

    def unreadable(_name: str) -> bool:
        raise ValueError("a name that can't be read")

    monkeypatch.setattr(engine_mod.unsafe, "is_program", unreadable)
    with engine_swarm.swarm(tmp_path, SHAPE_SIZES, name="Unreadable.Names", piece=PIECE, names=SHAPE) as (
            run, made, _seeder, _tracker):
        key = run.engine.add(torrent=made.torrent if how == "torrent" else None,
                             magnet=made.magnet() if how == "magnet" else None,
                             save_path=str(run.downloads), category="c", play=True)
        until(lambda: run.engine.files(key), 30, what="the file list")
        until(lambda: not run.engine.entry(key).guard_lift, 10, what="the guard saw the file list")
        time.sleep(2.5)  # several ticks, and at 4 MiB/s the whole copy would be in by now, were it asked for
        for i in range(len(SHAPE)):
            _never_fetched(run, key, made, SHAPE_SIZES, i)
        assert run.engine.piece_states(key) is not None, "the API still answers"
    assert "engine tick failed" not in caplog.text, "the tick never failed on a name it couldn't read"


# --- the hand-over to qBittorrent (no libtorrent) ---

class _Qbit(handover.Qbit):
    """qBittorrent as tests/test_opening_engine.py's FakeQbit: records the calls, checks in two looks."""

    def __init__(self) -> None:
        super().__init__("http://qbit", "u", "p")
        self.rows: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.checks = 2

    def info(self, key: str) -> dict[str, Any] | None:
        row = self.rows.get(key)
        if row and row["state"] == "checkingDL":
            self.checks -= 1
            if self.checks <= 0:
                row["state"] = "stoppedDL"
        return row

    def add(self, torrent: bytes, fields: dict[str, str]) -> None:
        self.calls.append(("add", fields))
        self.rows["ab" * 20] = {"state": "stalledUP" if fields["skip_checking"] == "true" else "stoppedDL",
                                "progress": 1.0}

    def form(self, path: str, fields: dict[str, str]) -> bytes:
        self.calls.append((path, fields))
        if path.endswith("recheck"):
            self.rows["ab" * 20]["state"] = "checkingDL"
        elif path.endswith("start"):
            self.rows["ab" * 20]["state"] = "stalledUP"
        return b""


def test_a_hand_over_tells_qbittorrent_to_skip_the_program_even_when_the_engine_s_list_forgot_it() -> None:
    """A copy handed over as complete ("skip", nothing unwanted) but holding a program: qBittorrent gets it stopped,
    the program's id off, and a recheck, never a skip-checking add that would fetch the program."""
    torrent = engine_swarm.bencode({b"info": {b"name": b"Pack", b"piece length": 128, b"pieces": b"", b"files": [
        _entry([b"Film.mkv"], 100), _entry([b"Film.MKV.exe"], 100)]}})
    q = _Qbit()
    job = handover.Job("ab" * 20, torrent, "/downloads", "clearstream", [], "skip")
    result = handover.hand_over(q, job, wait=5.0, sleep=lambda s: None)
    assert q.calls[0][0] == "add" and q.calls[0][1]["skip_checking"] == "false", "added stopped, checked"
    assert ("/api/v2/torrents/filePrio", {"hash": "ab" * 20, "id": "1", "priority": "0"}) in q.calls
    assert result["outcome"] == "handed_over"


def test_a_stub_left_under_the_refused_name_is_never_listed_played_or_deleted(tmp_path: Path) -> None:
    """December 27 (docs/OPENING-ENGINE.md "December 27: one call, read back"): before the fix a block could land
    under the program's own name. Such a stub, already on disk, stays at 0 in the hand-over, never reaches the
    Library, is never what Play picks, and nothing deletes it. Empty and zero-filled files only."""
    from app.db import Database
    from app.formats import SUBTITLE_VIDEO_SUFFIXES
    from app.indexer import AUDIO_EXT, MediaIndexer
    from app.partial import pick_file
    from opening_engine import unsafe

    assert not {f".{e}" for e in unsafe.PROGRAM} & (SUBTITLE_VIDEO_SUFFIXES | set(AUDIO_EXT)), "no ending is both"
    root = tmp_path / "downloads"
    folder = root / "Film.Name.2026.1080p.WEB"
    folder.mkdir(parents=True)
    stubs = ["Film.Name.2026.1080p.WEB.exe", "FILM.EXE", "film.mkv.exe", "Codec.Ps1"]
    for name in stubs:
        (folder / name).write_bytes(b"\0" * 81603)
    (folder / "Film.Name.2026.1080p.WEB.mkv").write_bytes(b"\0" * 4096)
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    MediaIndexer(db, [root]).scan()
    with db.connect() as conn:
        listed = sorted(r[0] for r in conn.execute("SELECT rel_path FROM media"))
    assert listed == ["Film.Name.2026.1080p.WEB/Film.Name.2026.1080p.WEB.mkv"], "the Library lists the film only"
    assert not MediaIndexer(db, [root]).index_file(0, folder / stubs[0]), "Play's own add refuses it too"
    files = [{"index": 0, "name": f"Film.Name.2026.1080p.WEB/{stubs[0]}", "size": 81603, "priority": 1,
              "progress": 0.5},
             {"index": 1, "name": "Film.Name.2026.1080p.WEB/Film.Name.2026.1080p.WEB.mkv", "size": 4096,
              "priority": 1, "progress": 0.0}]
    assert pick_file(files, film=True)["index"] == 1, "Play picks the film, even with the stub bigger and wanted"
    assert pick_file(files[:1], film=True) is None and pick_file(files[:1], film=False) is None

    torrent = engine_swarm.bencode({b"info": {b"name": b"Film.Name.2026.1080p.WEB", b"piece length": 128,
                                              b"pieces": b"", b"files": [_entry([stubs[0].encode()], 81603),
                                                                         _entry([b"Film.Name.2026.1080p.WEB.mkv"],
                                                                                4096)]}})
    q = _Qbit()  # its one row is "ab" * 20
    job = handover.Job("ab" * 20, torrent, str(root), "clearstream", [], "skip")
    assert handover.hand_over(q, job, wait=5.0, sleep=lambda s: None)["outcome"] == "handed_over"
    assert ("/api/v2/torrents/filePrio", {"hash": "ab" * 20, "id": "0", "priority": "0"}) in q.calls
    assert not [c for c in q.calls if "delete" in c[0]], "nothing asks qBittorrent to delete"
    assert sorted(p.name for p in folder.iterdir()) == sorted([*stubs, "Film.Name.2026.1080p.WEB.mkv"]), "kept"
