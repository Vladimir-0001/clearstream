"""Day 37 (docs/GET-AND-PLAY.md "Day 37: the engine clears the folders its deletes leave"): a deleted copy's emptied
folder, removed once its last reader lets go. No libtorrent import, so tests need none.

The downloads disk is NTFS through FUSE (ntfs-3g). A file deleted while still open (Play's reader, the encoder) is
renamed to ``.fuse_hidden<hex>`` in its folder until the last reader closes it, so libtorrent's delete with files fails
its last step (``torrent_delete_failed_alert`` "Directory not empty") and, once the reader closes, leaves the folder
empty. #510 made such a folder never refuse a press; this stops them piling up.

The rules (the lead's brief, the same as the app's ``_vacant``):
- only a folder this engine just tried to delete (the copy's own top folder under the downloads folder), and only
  after libtorrent said that delete failed;
- only ``os.rmdir``, which removes nothing but an empty folder: a file is never deleted here;
- only a real folder (never a symlink) whose tree holds nothing but real folders; a regular ``.fuse_hidden<hex>`` file
  means a reader still holds a deleted file: wait for it; so does an entry or subfolder that vanished while it was
  looked at (bugfinder #76: the look is not trusted, the next one decides); anything else (a file, a symlink, a fifo,
  too many entries, a tree it can't read) means something else is there now: give up and leave it;
- not while a live copy of the engine's is in, or moving to or from, that folder (asked under the engine's lock,
  the one its adds and adoptions take, right before the rmdirs); qBittorrent's copies are not looked at;
- retried every RETRY_EVERY s, given up after GIVE_UP s (a long film watched to its end); not kept over a restart;
- every rmdir goes through folder descriptors opened from the downloads folder down (``clear``), each with
  O_NOFOLLOW: a folder, or a parent, swapped for a symlink is never followed, and nothing outside it is reached.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import stat
import threading
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("opening_engine")

RETRY_EVERY = 30.0  # seconds between looks at a waiting folder
GIVE_UP = 6 * 3600.0  # a reader still holding a deleted file after this long: the folder is left as it is
NOTED_FOR = 600.0  # a delete libtorrent never answered (neither deleted nor failed) is forgotten after this long
WALK = 1_000  # entries read at most; more is not a leftover of one copy
_FUSE_HIDDEN = re.compile(r"\.fuse_hidden[0-9a-fA-F]+")

EMPTY, WAITING, OTHER = "empty", "waiting", "other"


def folder_of(save_path: str, first_file: str, downloads: str) -> str | None:
    """The folder a copy's delete may leave: ``save_path/<first element of its files' paths>`` when its files sit in
    a folder (a single file at the top has none), and only inside ``downloads`` (never the downloads folder itself)."""
    parts = [p for p in first_file.replace("\\", "/").split("/") if p]
    if len(parts) < 2 or parts[0] in (".", ".."):
        return None
    path = os.path.join(save_path, parts[0])
    real, top = os.path.realpath(path), os.path.realpath(downloads)
    if real == top or os.path.commonpath([real, top]) != top:
        return None
    return path


def look(path: str) -> str:
    """EMPTY: a real folder holding only real folders. WAITING: also regular ``.fuse_hidden<hex>`` files (a reader
    still holds a deleted file), or something in it vanished while it was looked at. OTHER: anything else, or it
    can't be told.

    Bugfinder #76: an entry listed and gone before its stat (the reader let go of its ``.fuse_hidden`` file just
    then), or a subfolder gone before its listing, raises FileNotFoundError. That is not "something else is there":
    the look is not trusted as EMPTY either, so the folder waits for the next look. Before, it was OTHER and the
    folder was left for good. Any other error is still OTHER."""
    try:
        if not stat.S_ISDIR(os.lstat(path).st_mode):
            return OTHER
        folders, seen, hidden, vanished = [path], 0, False, False
        while folders:
            try:
                listing = os.scandir(folders.pop())
            except FileNotFoundError:
                vanished = True
                continue
            with listing:
                for item in listing:
                    seen += 1
                    if seen > WALK:
                        return OTHER
                    try:
                        mode = item.stat(follow_symlinks=False).st_mode
                    except FileNotFoundError:
                        vanished = True
                        continue
                    if stat.S_ISDIR(mode):
                        folders.append(item.path)
                    elif stat.S_ISREG(mode) and _FUSE_HIDDEN.fullmatch(item.name):
                        hidden = True
                    else:
                        return OTHER
    except OSError:
        return OTHER
    return WAITING if hidden or vanished else EMPTY


def identity(path: str) -> tuple[int, int] | None:
    """``path``'s (device, inode), not following a symlink; None when it can't be read."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def _open_parent(root: str, path: str) -> tuple[int, str] | None:
    """An open descriptor of ``path``'s parent folder, reached from ``root`` one element at a time with O_NOFOLLOW
    (no element of it may be a symlink), and ``path``'s last element; None when ``path`` is not strictly inside
    ``root`` as written. Raises OSError (a symlink on the way: ELOOP or ENOTDIR)."""
    top, where = os.path.normpath(root), os.path.normpath(path)
    if not os.path.isabs(top) or not os.path.isabs(where) or os.path.commonpath([top, where]) != top or where == top:
        return None
    parts = os.path.relpath(where, top).split(os.sep)
    if any(p in ("", ".", "..") for p in parts):
        return None
    fd = os.open(top, os.O_RDONLY | os.O_DIRECTORY)  # (the downloads folder itself: the engine's configured root)
    try:
        for part in parts[:-1]:
            step = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = step
    except OSError:
        os.close(fd)
        raise
    return fd, parts[-1]


def clear(path: str, expect: tuple[int, int] | None, root: str) -> bool:
    """``rmdir`` of ``path``'s folders, deepest first; True when ``path`` is gone. Only ``rmdir``, which removes
    nothing but an empty folder and never follows a symlink it is given: a folder that gained anything meanwhile
    fails it (ENOTEMPTY) and stays, with what is in it.

    Round 2 (the desk's review of #512): the top folder is opened with O_NOFOLLOW and must be the one ``look`` saw
    (``expect``, its device and inode); its tree is walked and emptied through ``os.fwalk``'s folder descriptors.
    Before, a folder swapped for a symlink between the walk and the rmdirs made ``rmdir("Pack/Season 01")`` follow it.
    Round 3 (the desk's review of r2, minor 1): its parent is reached from ``root`` (the downloads folder) element by
    element with O_NOFOLLOW too; r2 opened it by path, so ``.cs-warm/1`` swapped for a symlink to a folder outside led
    there, and an empty tree outside the downloads folder was removed. Nothing outside ``root`` is reached now."""
    if expect is None:
        return False
    try:
        opened = _open_parent(root, path)
    except OSError:
        return False
    if opened is None:
        return False
    top_parent, name = opened
    try:
        top = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=top_parent)
        try:
            st = os.fstat(top)
            if (st.st_dev, st.st_ino) != expect:
                return False  # not the folder that was looked at
            for _folder, dirs, _files, fd in os.fwalk(".", topdown=False, dir_fd=top):  # (follow_symlinks=False)
                for d in dirs:
                    os.rmdir(d, dir_fd=fd)  # (a symlink listed among dirs: ENOTDIR, nothing removed)
        finally:
            os.close(top)
        now = os.stat(name, dir_fd=top_parent, follow_symlinks=False)
        if (now.st_dev, now.st_ino) != expect:
            return False
        os.rmdir(name, dir_fd=top_parent)
    except OSError:
        return False
    finally:
        os.close(top_parent)
    return True


@dataclass
class _Waiting:
    key: str
    since: float
    next_at: float


class Leftovers:
    """The folders of this run's deletes: ``noted`` at the delete, ``failed`` at its "Directory not empty", cleared by
    ``sweep``. Thread-safe (the API's removes, the tick's alerts and sweeps)."""

    def __init__(self, root: str) -> None:
        self.root = root  # the downloads folder: nothing outside it is ever reached (``clear``)
        self._lock = threading.Lock()
        self._noted: dict[str, tuple[str, float]] = {}  # key -> (folder, when) of a delete libtorrent hasn't answered
        self._waiting: dict[str, _Waiting] = {}  # folder -> its failed delete, waiting for its readers to let go

    def noted(self, key: str, folder: str | None, now: float) -> None:
        if folder is not None:
            with self._lock:
                self._noted[key] = (folder, now)

    def deleted(self, keys: Iterable[str]) -> None:
        """libtorrent deleted it all. ``keys``: each hash the alert may name the copy by (round 2: v1, or the
        truncated v2 a hybrid torrent's engine key is)."""
        with self._lock:
            for key in keys:
                self._noted.pop(key, None)

    def failed(self, keys: Iterable[str], now: float) -> bool:
        """libtorrent couldn't delete the copy's folder: it waits for ``sweep``. False: no folder noted for it."""
        with self._lock:
            for key in keys:
                got = self._noted.pop(key, None)
                if got is not None:
                    self._waiting[got[0]] = _Waiting(key, now, now)
                    return True
            return False

    def pending(self) -> int:
        with self._lock:
            return len(self._waiting)

    def sweep(self, now: float, busy: Callable[[str, str], bool],
              hold: Callable[[], AbstractContextManager[Any]] = contextlib.nullcontext) -> list[tuple[str, str]]:
        """Each waiting folder that is due: cleared when EMPTY, kept waiting when WAITING or ``busy(key, folder)`` (a
        live copy would write there), dropped when OTHER or past GIVE_UP. Returns (key, outcome) for the log.

        Round 2 (the desk's review of #512): ``busy`` is asked right before the rmdirs, inside ``hold`` (the engine's
        lock, the one its adds take), so a copy added meanwhile is seen, never emptied under."""
        with self._lock:
            for key, (_folder, when) in list(self._noted.items()):
                if now - when > NOTED_FOR:
                    self._noted.pop(key, None)
            due = [(folder, w) for folder, w in self._waiting.items() if now >= w.next_at]
        done: list[tuple[str, str]] = []
        for folder, w in due:
            was = identity(folder)
            seen = look(folder)
            outcome = ""
            if seen == EMPTY:
                with hold():
                    if busy(w.key, folder):
                        seen = WAITING
                    else:
                        outcome = "removed" if clear(folder, was, self.root) else "kept"
            if not outcome:
                if seen == WAITING and now - w.since <= GIVE_UP:
                    w.next_at = now + RETRY_EVERY
                    continue
                outcome = "left" if seen == OTHER else "gave up"
            with self._lock:
                if self._waiting.get(folder) is w:  # (round 2 NIT: never a newer failed delete's record)
                    del self._waiting[folder]
            done.append((w.key, outcome))
        return done
