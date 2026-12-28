"""Day 37 (opening_engine/leftover.py; docs/GET-AND-PLAY.md "Day 37: the engine clears the folders its deletes
leave"): a delete with files whose folder still held a deleted-but-open file (``.fuse_hidden<hex>`` on the NTFS disk)
failed "Directory not empty" and left the folder, empty once the reader closed. The engine now removes that folder
with ``rmdir`` only, once it holds nothing but folders: never a file, never a folder it didn't just try to delete.

The pure parts need no libtorrent; the last tests run the real engine (tests/engine_swarm.py)."""

from __future__ import annotations

import logging
import os
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests import engine_swarm
from tests.engine_swarm import KiB, MiB, needs_libtorrent, until

try:
    from opening_engine import leftover
except ImportError:  # before day 37: no clean-up at all (each test then fails on that, and says so)
    leftover = None  # type: ignore[assignment]

HIDDEN = ".fuse_hidden0000a1b200000003"


# ---- which folder a delete may leave


def test_the_folder_of_a_copy_is_its_top_folder_inside_downloads(tmp_path: Path) -> None:
    dl = str(tmp_path)
    assert leftover.folder_of(dl, "Pack/e01.mkv", dl) == os.path.join(dl, "Pack")
    assert leftover.folder_of(dl, "Pack/Season 01/e01.mkv", dl) == os.path.join(dl, "Pack")
    warm = os.path.join(dl, ".cs-warm", "3")
    assert leftover.folder_of(warm, "Pack/e01.mkv", dl) == os.path.join(warm, "Pack")


def test_no_folder_for_a_single_file_dot_names_or_outside_downloads(tmp_path: Path) -> None:
    dl = str(tmp_path / "downloads")
    os.mkdir(dl)
    assert leftover.folder_of(dl, "Film.mkv", dl) is None, "a single file: no folder of its own"
    assert leftover.folder_of(dl, "../Pack/e01.mkv", dl) is None
    assert leftover.folder_of(dl, "./e01.mkv", dl) is None
    assert leftover.folder_of(str(tmp_path / "elsewhere"), "Pack/e01.mkv", dl) is None, "/downloads2"
    os.symlink(str(tmp_path), os.path.join(dl, "Up"))
    assert leftover.folder_of(dl, "Up/e01.mkv", dl) is None, "a symlink out of downloads"


# ---- what is in it


def _tree(root: Path, *dirs: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for d in dirs:
        (root / d).mkdir(parents=True, exist_ok=True)
    return root


def test_look_tells_empty_from_waiting_from_anything_else(tmp_path: Path, monkeypatch) -> None:
    pack = _tree(tmp_path / "Pack", "Season 01/Subs", "Extras")
    assert leftover.look(str(pack)) == leftover.EMPTY
    (pack / "Extras" / HIDDEN).mkdir()
    assert leftover.look(str(pack)) == leftover.EMPTY, "a folder named like a hidden file is a folder (removed empty)"
    (pack / "Extras" / HIDDEN).rmdir()
    (pack / "Season 01" / HIDDEN).write_bytes(b"\0")
    assert leftover.look(str(pack)) == leftover.WAITING, "a reader still holds a deleted file"
    (pack / "Extras" / "sample.mkv").write_bytes(b"\0")
    assert leftover.look(str(pack)) == leftover.OTHER, "a real file"
    assert leftover.look(str(tmp_path / "missing")) == leftover.OTHER
    (tmp_path / "file").write_bytes(b"\0")
    assert leftover.look(str(tmp_path / "file")) == leftover.OTHER, "not a folder"


@pytest.mark.parametrize("kind", ["symlink-to-file", "symlink-to-folder", "fifo", "socket", "hidden-folder",
                                  "hidden-look-alike", "symlinked-top"])
def test_look_gives_up_on_anything_that_is_not_a_plain_folder_or_hidden_file(tmp_path: Path, monkeypatch,
                                                                             kind: str) -> None:
    pack = _tree(tmp_path / "Pack", "Season 01")
    inner = pack / "Season 01"
    outside = _tree(tmp_path / "outside")
    (outside / "keep.mkv").write_bytes(b"\0")
    target = str(pack)
    if kind == "symlink-to-file":
        os.symlink(str(outside / "keep.mkv"), str(inner / "e01.mkv"))
    elif kind == "symlink-to-folder":
        os.symlink(str(outside), str(inner / "more"))
    elif kind == "fifo":
        os.mkfifo(str(inner / "pipe"))
    elif kind == "socket":
        monkeypatch.chdir(inner)
        s = socket.socket(socket.AF_UNIX)
        s.bind("sock")
        s.close()
    elif kind == "hidden-folder":
        (inner / HIDDEN).mkdir()
        (inner / HIDDEN / "e01.mkv").write_bytes(b"\0")
    elif kind == "hidden-look-alike":
        (inner / (".fuse_hidden" + "‎" + "00ab")).write_bytes(b"\0")
    else:
        os.symlink(str(outside), str(tmp_path / "Link"))
        target = str(tmp_path / "Link")
    assert leftover.look(target) == leftover.OTHER
    assert (outside / "keep.mkv").exists()


def test_look_gives_up_past_its_walk(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(leftover, "WALK", 5)
    pack = _tree(tmp_path / "Pack", *(f"d{i}" for i in range(6)))
    assert leftover.look(str(pack)) == leftover.OTHER


def test_clear_removes_only_folders_and_keeps_one_that_gained_a_file(tmp_path: Path) -> None:
    pack = _tree(tmp_path / "Pack", "Season 01/Subs", "Extras")
    assert leftover.clear(str(pack), leftover.identity(str(pack)), str(tmp_path)) and not pack.exists()
    pack = _tree(tmp_path / "Pack", "Season 01", "Extras")
    (pack / "Extras" / "new.mkv").write_bytes(b"new")  # written after the look: rmdir refuses, the file stays
    assert not leftover.clear(str(pack), leftover.identity(str(pack)), str(tmp_path))
    assert (pack / "Extras" / "new.mkv").read_bytes() == b"new"


def test_clear_never_follows_a_symlinked_folder(tmp_path: Path) -> None:
    pack = _tree(tmp_path / "Pack", "Season 01")
    outside = _tree(tmp_path / "outside", "empty")
    os.symlink(str(outside), str(pack / "Season 01" / "more"))
    assert not leftover.clear(str(pack), leftover.identity(str(pack)), str(tmp_path))
    assert (outside / "empty").is_dir() and (pack / "Season 01" / "more").is_symlink()


def test_clear_never_follows_a_folder_swapped_for_a_symlink_between_the_look_and_the_rmdirs(tmp_path: Path,
                                                                                            monkeypatch) -> None:
    """Round 2 (the desk's review of #512, minor 1): r1 walked the tree by path, then ran ``rmdir("Pack/Season
    01/Subs")``; a ``Pack`` swapped for a symlink in between made it remove ``outside/Season 01/Subs``. Now every rmdir
    goes through open folders, and the top must still be the folder that was looked at."""
    pack = _tree(tmp_path / "Pack", "Season 01/Subs")
    outside = _tree(tmp_path / "outside", "Season 01/Subs")
    was = leftover.identity(str(pack))
    real_rmdir, swapped = os.rmdir, []

    def swap_then_rmdir(path, *args, **kwargs):
        if not swapped:  # the attacker's moment: after the walk, before the first rmdir
            os.rename(str(pack), str(tmp_path / "Pack.moved"))
            os.symlink(str(outside), str(pack))
            swapped.append(True)
        return real_rmdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "rmdir", swap_then_rmdir)
    assert not leftover.clear(str(pack), was, str(tmp_path)), "the top is no longer the folder looked at"
    monkeypatch.setattr(os, "rmdir", real_rmdir)
    assert (outside / "Season 01" / "Subs").is_dir(), "nothing outside the copy's folder removed"
    assert pack.is_symlink()


def test_clear_refuses_a_top_folder_that_is_not_the_one_looked_at(tmp_path: Path) -> None:
    pack = _tree(tmp_path / "Pack", "Season 01")
    other = _tree(tmp_path / "Other", "Season 01")
    assert not leftover.clear(str(pack), leftover.identity(str(other)), str(tmp_path))
    assert not leftover.clear(str(pack), None, str(tmp_path))
    os.symlink(str(other), str(tmp_path / "Link"))
    assert not leftover.clear(str(tmp_path / "Link"), leftover.identity(str(other)), str(tmp_path)), "O_NOFOLLOW"
    assert pack.is_dir() and other.is_dir()


# ---- the flow: noted at the delete, failed, swept


def test_a_failed_delete_s_folder_waits_for_its_reader_then_goes(tmp_path: Path) -> None:
    pack = _tree(tmp_path / "Pack", "Season 01")
    hidden = pack / "Season 01" / HIDDEN
    hidden.write_bytes(b"\0")
    lo = leftover.Leftovers(str(tmp_path))
    lo.noted("k" * 40, str(pack), 0.0)
    assert lo.failed(["k" * 40], 1.0) and lo.pending() == 1
    assert lo.sweep(1.0, lambda k, f: False) == [], "waiting: a reader still holds a deleted file"
    assert lo.sweep(2.0, lambda k, f: False) == [], "not due again before RETRY_EVERY"
    hidden.unlink()  # the reader closed: FUSE drops the hidden file
    assert lo.sweep(1.0 + leftover.RETRY_EVERY, lambda k, f: True) == [], "busy: a live copy would write there"
    assert pack.exists()
    assert lo.sweep(1.0 + 2 * leftover.RETRY_EVERY, lambda k, f: False) == [("k" * 40, "removed")]
    assert not pack.exists() and lo.pending() == 0


def test_busy_is_asked_under_the_engine_s_lock_right_before_the_rmdirs(tmp_path: Path) -> None:
    """Round 2 (the desk's review of #512, minor 2): a copy added between the look and the rmdirs is seen. ``busy`` is
    asked (with the delete's key) inside ``hold``, the engine's lock that its adds take."""
    pack = _tree(tmp_path / "Pack", "Season 01")
    lo = leftover.Leftovers(str(tmp_path))
    lo.noted("k" * 40, str(pack), 0.0)
    lo.failed(["k" * 40], 0.0)
    held, asked = [], []

    class Hold:
        def __enter__(self):
            held.append(True)

        def __exit__(self, *exc):
            held.pop()

    def busy(key: str, folder: str) -> bool:
        asked.append((key, folder, bool(held)))
        return True  # re-added meanwhile

    assert lo.sweep(0.0, busy, Hold) == [] and pack.is_dir(), "kept waiting"
    assert asked == [("k" * 40, str(pack), True)]


def test_a_sweep_never_drops_a_newer_failed_delete_of_the_same_folder(tmp_path: Path, monkeypatch) -> None:
    """Round 2 NIT: a delete of the same folder that fails while a sweep looks is not dropped with the old one."""
    held = _tree(tmp_path / "Held", "Season 01")
    (held / "Season 01" / "e01.mkv").write_bytes(b"real")
    lo = leftover.Leftovers(str(tmp_path))
    lo.noted("a" * 40, str(held), 0.0)
    lo.failed(["a" * 40], 0.0)
    real_look = leftover.look

    def look_meanwhile(path: str) -> str:
        lo.noted("b" * 40, path, 1.0)
        lo.failed(["b" * 40], 1.0)  # the newer delete's record replaces the one being swept
        return real_look(path)

    monkeypatch.setattr(leftover, "look", look_meanwhile)
    assert lo.sweep(0.0, lambda k, f: False) == [("a" * 40, "left")]
    assert lo.pending() == 1, "the newer record stays"


def test_a_delete_alert_names_its_copy_by_any_of_its_hashes(tmp_path: Path) -> None:
    pack = _tree(tmp_path / "Pack", "Season 01")
    lo = leftover.Leftovers(str(tmp_path))
    lo.noted("b" * 40, str(pack), 0.0)  # the engine's key: a hybrid torrent's truncated v2
    assert lo.failed(["a" * 40, "b" * 40], 0.0) and lo.pending() == 1


def test_only_a_noted_delete_that_failed_is_ever_looked_at(tmp_path: Path) -> None:
    pack = _tree(tmp_path / "Pack", "Season 01")
    lo = leftover.Leftovers(str(tmp_path))
    assert not lo.failed(["x" * 40], 0.0), "a delete never noted (qBittorrent's, another run's): not ours"
    lo.noted("k" * 40, str(pack), 0.0)
    lo.deleted(["k" * 40])  # libtorrent deleted it all: nothing left to do
    assert not lo.failed(["k" * 40], 1.0)
    lo.noted("j" * 40, None, 0.0)  # no folder (a single file)
    assert not lo.failed(["j" * 40], 1.0)
    lo.noted("m" * 40, str(pack), 0.0)
    lo.sweep(leftover.NOTED_FOR + 1.0, lambda k, f: False)  # never answered: forgotten
    assert not lo.failed(["m" * 40], leftover.NOTED_FOR + 2.0)
    assert pack.exists() and lo.pending() == 0


def test_a_folder_with_anything_else_is_left_and_a_reader_past_give_up_too(tmp_path: Path) -> None:
    other = _tree(tmp_path / "Other", "Season 01")
    (other / "Season 01" / "e01.mkv").write_bytes(b"real")
    held = _tree(tmp_path / "Held", "Season 01")
    (held / "Season 01" / HIDDEN).write_bytes(b"\0")
    lo = leftover.Leftovers(str(tmp_path))
    for key, folder in (("o" * 40, other), ("h" * 40, held)):
        lo.noted(key, str(folder), 0.0)
        lo.failed([key], 0.0)
    assert lo.sweep(0.0, lambda k, f: False) == [("o" * 40, "left")]
    assert lo.sweep(leftover.GIVE_UP + 1.0, lambda k, f: False) == [("h" * 40, "gave up")]
    assert (other / "Season 01" / "e01.mkv").read_bytes() == b"real" and (held / "Season 01" / HIDDEN).exists()
    assert lo.pending() == 0


# ---- something vanishes while it is looked at (bugfinder #76)


def _meddle(monkeypatch, folder: Path, *, listed=None, statted=None, stat_raises=None, list_raises=None) -> None:
    """What a reader or another process does between ``look``'s steps. ``listed()`` runs right after ``folder`` is
    listed; ``statted[name]()`` right after that entry's stat; ``stat_raises[name]`` is the error that entry's stat
    raises; ``list_raises[path]`` the error listing that folder raises. Only for ``folder`` and below; until
    ``monkeypatch.undo()``."""
    real = os.scandir
    top = str(folder)

    class Entry:
        def __init__(self, item: os.DirEntry) -> None:
            self._item, self.name, self.path = item, item.name, item.path

        def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
            if stat_raises and self.name in stat_raises:
                raise stat_raises[self.name]
            got = self._item.stat(follow_symlinks=follow_symlinks)
            if statted and self.name in statted:
                statted[self.name]()
            return got

    class Listing:
        def __init__(self, items: list[Entry]) -> None:
            self._items = items

        def __enter__(self) -> Listing:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def __iter__(self):
            return iter(self._items)

    def scandir(path=None):
        where = os.fspath(path)
        if where != top and not where.startswith(top + os.sep):
            return real(path)
        if list_raises and where in list_raises:
            raise list_raises[where]
        with real(path) as listing:
            items = [Entry(item) for item in listing]
        if where == top and listed:
            listed()
        return Listing(items)

    monkeypatch.setattr(os, "scandir", scandir)


def _waiting(tmp_path: Path, pack: Path) -> leftover.Leftovers:
    lo = leftover.Leftovers(str(tmp_path))
    lo.noted("k" * 40, str(pack), 0.0)
    lo.failed(["k" * 40], 0.0)
    return lo


def test_a_hidden_file_let_go_of_mid_look_waits_for_the_next_look(tmp_path: Path, monkeypatch) -> None:
    """Bugfinder #76: the reader let go of its ``.fuse_hidden`` file after the folder was listed and before the file's
    stat. Before, the stat's FileNotFoundError made the folder "left" for good (the engine test then waited 30 s for
    a removal that never came). Now that look decides nothing: nothing is removed, and the next look does."""
    pack = _tree(tmp_path / "Pack", "Extras")
    hidden = pack / HIDDEN
    hidden.write_bytes(b"\0")
    lo = _waiting(tmp_path, pack)
    assert lo.sweep(0.0, lambda k, f: False) == [], "a reader holds it"
    _meddle(monkeypatch, pack, listed=hidden.unlink)
    assert lo.sweep(leftover.RETRY_EVERY, lambda k, f: False) == [], "vanished mid-look: waits, not left"
    assert pack.is_dir() and (pack / "Extras").is_dir() and lo.pending() == 1, "nothing removed on that look"
    monkeypatch.undo()
    assert lo.sweep(2 * leftover.RETRY_EVERY, lambda k, f: False) == [("k" * 40, "removed")]
    assert not pack.exists() and lo.pending() == 0


def test_a_subfolder_gone_before_its_listing_waits_for_the_next_look(tmp_path: Path, monkeypatch) -> None:
    """A subfolder seen as a folder and removed before it was listed: its listing's FileNotFoundError is not
    "something else" either."""
    pack = _tree(tmp_path / "Pack", "Extras", "Season 01")
    lo = _waiting(tmp_path, pack)
    _meddle(monkeypatch, pack, statted={"Extras": (pack / "Extras").rmdir})
    assert lo.sweep(0.0, lambda k, f: False) == [], "vanished mid-look: waits, not left"
    assert pack.is_dir() and (pack / "Season 01").is_dir() and lo.pending() == 1, "nothing removed on that look"
    monkeypatch.undo()
    assert lo.sweep(leftover.RETRY_EVERY, lambda k, f: False) == [("k" * 40, "removed")]
    assert not pack.exists()


def test_guard_a_real_file_still_there_is_left_even_when_something_vanished(tmp_path: Path, monkeypatch) -> None:
    pack = _tree(tmp_path / "Pack", "Extras")
    hidden = pack / HIDDEN
    hidden.write_bytes(b"\0")
    (pack / "Extras" / "e01.mkv").write_bytes(b"real")
    lo = _waiting(tmp_path, pack)
    _meddle(monkeypatch, pack, listed=hidden.unlink)
    assert lo.sweep(0.0, lambda k, f: False) == [("k" * 40, "left")]
    assert (pack / "Extras" / "e01.mkv").read_bytes() == b"real" and lo.pending() == 0


@pytest.mark.parametrize("where", ["stat", "listing"])
def test_guard_any_other_error_mid_look_is_still_left(tmp_path: Path, monkeypatch, where: str) -> None:
    """Only FileNotFoundError means "it vanished". A folder or entry it may not read (PermissionError: made up here,
    because CI runs as root) still can't be told, so the folder is left, as before."""
    pack = _tree(tmp_path / "Pack", "Extras")
    (pack / HIDDEN).write_bytes(b"\0")
    lo = _waiting(tmp_path, pack)
    denied = PermissionError(13, "Permission denied")
    if where == "stat":
        _meddle(monkeypatch, pack, stat_raises={HIDDEN: denied})
    else:
        _meddle(monkeypatch, pack, list_raises={str(pack / "Extras"): denied})
    assert lo.sweep(0.0, lambda k, f: False) == [("k" * 40, "left")]
    assert pack.is_dir() and (pack / HIDDEN).exists() and (pack / "Extras").is_dir() and lo.pending() == 0


# ---- the real engine


@needs_libtorrent
def test_the_engine_removes_the_folder_its_failed_delete_left_once_the_reader_lets_go(tmp_path: Path,
                                                                                      monkeypatch) -> None:
    """libtorrent's delete with files, with a ``.fuse_hidden`` file in the copy's folder (FUSE's stand-in for a
    deleted file Play still reads): the copy's files go, the folder stays ("Directory not empty"). Once the hidden file
    is gone, the engine's tick removes the emptied folder (before: it stayed for good)."""
    if leftover is not None:
        monkeypatch.setattr(leftover, "RETRY_EVERY", 0.2)
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=4 * MiB, name="Leftover.Pack", piece=32 * KiB) as (
            run, made, _seeder, _tracker):
        key = run.engine.add(torrent=made.torrent, magnet=None, save_path="", category="clearstream", play=True)
        until(lambda: (p := run.engine.piece_states(key)) and all(s == 2 for s in p), 60, what="the whole download")
        folder = run.downloads / "Leftover.Pack"
        (folder / "Extras").mkdir()
        hidden = folder / HIDDEN
        hidden.write_bytes(b"\0" * 1024)
        run.engine.remove(key, delete_files=True)
        until(lambda: not (folder / "part00.mkv").exists() and not (folder / "part01.mkv").exists(), 30,
              what="the copy's files deleted")
        until(lambda: getattr(run.engine, "leftovers", None) is not None and run.engine.leftovers.pending(), 30,
              what="the failed delete noted as waiting (before day 37: never)")
        assert folder.is_dir() and hidden.exists(), "still in use: kept"
        hidden.unlink()  # the reader closed
        until(lambda: not folder.exists(), 30, what="the emptied folder removed by the tick")
        assert run.downloads.is_dir()


@needs_libtorrent
def test_guard_the_engine_never_removes_a_real_file_left_in_that_folder(tmp_path: Path, monkeypatch, caplog) -> None:
    """A file that isn't a FUSE stand-in (someone's, or a new copy's): the folder is looked at once and left."""
    monkeypatch.setattr(leftover, "RETRY_EVERY", 0.2)
    caplog.set_level(logging.INFO, logger="opening_engine")
    with engine_swarm.swarm(tmp_path, [MiB, MiB // 2], rate=4 * MiB, name="Kept.Pack", piece=32 * KiB) as (
            run, made, _seeder, _tracker):
        key = run.engine.add(torrent=made.torrent, magnet=None, save_path="", category="clearstream", play=True)
        until(lambda: (p := run.engine.piece_states(key)) and all(s == 2 for s in p), 60, what="the whole download")
        folder = run.downloads / "Kept.Pack"
        (folder / "notes.txt").write_bytes(b"someone's")
        run.engine.remove(key, delete_files=True)
        until(lambda: not (folder / "part00.mkv").exists(), 30, what="the copy's files deleted")
        until(lambda: f"delete {key[:8]}: its emptied folder left" in caplog.text, 30, what="looked at and left")
        assert not run.engine.leftovers.pending()
        assert (folder / "notes.txt").read_bytes() == b"someone's"


# ---- round 2 (the desk's review of #512): the engine's busy check and the alert's keys, without a swarm


def _bare_engine(downloads: Path, entries: dict) -> object:
    import threading

    from opening_engine.engine import Engine

    engine = Engine.__new__(Engine)  # (no session: only what _live_folder and _alert_keys read)
    engine.lock = threading.RLock()
    engine.entries = entries
    engine.cfg = SimpleNamespace(downloads=str(downloads))
    return engine


def _handle(save_path: str, first: str | None, name: str = "") -> SimpleNamespace:
    ti = None if first is None else SimpleNamespace(files=lambda: SimpleNamespace(file_path=lambda i: first))
    return SimpleNamespace(torrent_file=lambda: ti, status=lambda: SimpleNamespace(save_path=save_path, name=name))


def _entry(handle: SimpleNamespace, **kw: str) -> SimpleNamespace:
    """An engine entry's fields ``_live_folder`` reads (round 3: the folders it is recorded in or moving to)."""
    return SimpleNamespace(handle=handle, **{"save_path": "", "adopted_to": "", "fresh": "", **kw})


@needs_libtorrent
def test_the_engine_counts_a_folder_busy_for_a_re_added_or_same_folder_or_nameless_copy(tmp_path: Path) -> None:
    """Minor 2: before, a magnet re-press of the deleted copy (no metadata yet) was never busy, and the check ran
    outside the lock adds take."""
    dl = tmp_path / "downloads"
    folder = str(dl / "Pack")
    Entry = _entry

    def busy(entries: dict) -> bool:
        return _bare_engine(dl, entries)._live_folder("k" * 40, folder)

    assert busy({"k" * 40: Entry(handle=_handle(str(dl), None, "x"))}), "the same copy pressed again (a magnet)"
    assert busy({"j" * 40: Entry(handle=_handle(str(dl), "Pack/e01.mkv"))}), "another copy writing there"
    assert busy({"j" * 40: Entry(handle=_handle(str(dl), None, "Pack"))}), "a magnet named so, no metadata yet"
    assert busy({"j" * 40: Entry(handle=_handle(str(dl), None, ""))}), "a magnet with no name yet"
    assert not busy({"j" * 40: Entry(handle=_handle(str(dl), "Other/e01.mkv")),
                     "m" * 40: Entry(handle=_handle(str(dl), None, "Other"))})


@needs_libtorrent
def test_a_delete_alert_is_keyed_by_the_best_hash_as_the_engine_key_is_and_by_v1(tmp_path: Path) -> None:
    """Minor 3: the alert was keyed by v1 only; the engine's key is ``handle.info_hash()``, the best hash (a hybrid
    torrent's truncated v2), so such a copy's failed delete was never matched."""
    keys = _bare_engine(tmp_path, {})._alert_keys
    hybrid = SimpleNamespace(info_hashes=SimpleNamespace(get_best=lambda: "B" * 40, v1="a" * 40))
    assert keys(hybrid) == ["b" * 40, "a" * 40]
    v2_only = SimpleNamespace(info_hashes=SimpleNamespace(get_best=lambda: "c" * 40, v1="0" * 40))
    assert keys(v2_only) == ["c" * 40], "an all-zero v1 is no key"
    assert keys(SimpleNamespace(info_hash="d" * 40)) == ["d" * 40]


# ---- round 3 (the desk's review of #512 r2)


def _clear(path: str, expect: tuple[int, int] | None, root: str) -> bool:
    """``leftover.clear``, called as the code under test takes it (r2 had no ``root``), so the base fails on what it
    does, not on its signature."""
    import inspect

    if "root" in inspect.signature(leftover.clear).parameters:
        return leftover.clear(path, expect, root)
    return leftover.clear(path, expect)  # type: ignore[call-arg]


def test_clear_never_follows_a_parent_swapped_for_a_symlink(tmp_path: Path) -> None:
    """Minor 1: r2 opened the folder's parent by path. ``.cs-warm/1`` moved outside the downloads folder (the same
    ``Pack`` inside, so its device and inode still match) and replaced by a symlink to it made r2 empty and remove the
    tree outside. Now the parent is reached from the downloads folder with O_NOFOLLOW at every element."""
    dl = tmp_path / "downloads"
    pack = _tree(dl / ".cs-warm" / "1" / "Pack", "Season 01/Subs")
    was = leftover.identity(str(pack))
    outside = tmp_path / "outside"
    outside.mkdir()
    assert leftover.look(str(pack)) == leftover.EMPTY
    os.rename(str(dl / ".cs-warm" / "1"), str(outside / "1"))  # the attacker's moment: after the look
    os.symlink(str(outside / "1"), str(dl / ".cs-warm" / "1"))
    assert not _clear(str(pack), was, str(dl)), "a symlinked parent is never followed"
    assert (outside / "1" / "Pack" / "Season 01" / "Subs").is_dir(), "nothing outside the downloads folder removed"


def test_clear_reaches_only_folders_strictly_inside_its_root(tmp_path: Path) -> None:
    dl = tmp_path / "downloads"
    outside = _tree(tmp_path / "Outside", "Season 01")
    assert not leftover.clear(str(outside), leftover.identity(str(outside)), str(dl)), "outside the downloads folder"
    assert not leftover.clear(str(dl / ".." / "Outside"), leftover.identity(str(outside)), str(dl))
    dl.mkdir()
    assert not leftover.clear(str(dl), leftover.identity(str(dl)), str(dl)), "never the downloads folder itself"
    assert not leftover.clear("Outside", leftover.identity(str(outside)), str(dl)), "only absolute paths"
    assert outside.is_dir() and dl.is_dir()


@needs_libtorrent
def test_the_engine_counts_a_folder_busy_while_a_copy_moves_into_it(tmp_path: Path) -> None:
    """Minor 2: libtorrent's save path reads ``.cs-warm/<n>`` until an adoption's move ends; r2 looked only there, so
    the folder the warm moves into looked free and a sweep could empty it under the move."""
    dl = tmp_path / "downloads"
    folder = str(dl / "Pack")
    warm_dir = str(dl / ".cs-warm" / "7")

    def busy(entry: SimpleNamespace) -> bool:
        return _bare_engine(dl, {"j" * 40: entry})._live_folder("k" * 40, folder)

    moving = _handle(warm_dir, "Pack/e01.mkv")
    assert busy(_entry(moving, save_path=warm_dir, adopted_to=str(dl))), "adopted: moving to the downloads folder"
    assert busy(_entry(moving, save_path=str(dl))), "recorded there, libtorrent not moved yet"
    assert busy(_entry(moving, fresh=str(dl))), "a fresh re-add waiting to land there"
    assert not busy(_entry(moving, save_path=warm_dir)), "a warm at rest in its own folder"


class _Lock:
    """A lock that records whether it is held, so the order the engine takes its locks in can be asserted."""

    def __init__(self, inner: object, check: object = None) -> None:
        self.inner, self.check, self.held = inner, check, 0

    def __enter__(self) -> _Lock:
        if self.check is not None:
            self.check()  # type: ignore[operator]
        self.inner.__enter__()  # type: ignore[attr-defined]
        self.held += 1
        return self

    def __exit__(self, *exc: object) -> None:
        self.held -= 1
        self.inner.__exit__(*exc)  # type: ignore[attr-defined]


@needs_libtorrent
def test_the_sweep_asks_busy_and_rmdirs_under_the_lock_adds_and_adoptions_take(tmp_path: Path) -> None:
    """The desk's ask: the lock wiring, asserted. ``_sweep_leftovers`` hands ``Leftovers.sweep`` the engine's own
    ``_live_folder`` and a hold that takes ``engine.lock``; an adoption takes ``engine.lock`` before its entry's lock
    (round 3, minor 2: r2 took the entry's alone, so a sweep could run in the middle of an adoption)."""
    import threading

    from opening_engine.errors import Unknown

    dl = tmp_path / "downloads"
    dl.mkdir()
    engine = _bare_engine(dl, {})
    engine.lock = _Lock(threading.RLock())  # type: ignore[attr-defined]
    got: dict = {}

    def sweep(now: float, busy: object, hold: object) -> list:
        got.update(busy=busy, hold=hold)
        return []

    engine.leftovers = SimpleNamespace(sweep=sweep)  # type: ignore[attr-defined]
    engine._sweep_leftovers(0.0)  # type: ignore[attr-defined]
    assert got["busy"] == engine._live_folder  # type: ignore[attr-defined]
    with got["hold"]() as held:
        assert held is engine.lock and engine.lock.held == 1  # type: ignore[attr-defined]

    order: list[int] = []
    entry_lock = _Lock(threading.Lock(), check=lambda: order.append(engine.lock.held))  # type: ignore[attr-defined]
    entry = SimpleNamespace(handle=_handle(str(dl), "Pack/e01.mkv"), lock=entry_lock, warm=None, adopted_to="",
                            save_path=str(dl))
    engine.entries = {"k" * 40: entry}  # type: ignore[attr-defined]
    with pytest.raises(Unknown):  # (no warm: the adoption stops at its first check, inside both locks)
        engine.adopt_warm("k" * 40, str(dl))  # type: ignore[attr-defined]
    assert order == [1], "the engine's lock is held when the entry's is taken"
