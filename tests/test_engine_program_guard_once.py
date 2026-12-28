"""Bugfinder #167 after CI 6434 (docs/OPENING-ENGINE.md "December 27: one call, read back"): a refused file is never
wanted, not even for a moment, and upload mode is lifted only once its 0s are read back.

libtorrent's ``file_priority`` and ``prioritize_files`` are jobs on the disk thread: each job, when it lands, sets
every piece's priority from its own list. The fake handle below keeps them queued until the test lands them, so a
lift that only *asked* for the 0s (or a per-file call whose in-between list still wants a program) is caught.
Stub libtorrent, a private module load: runs without libtorrent, no sockets, no sleeps.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import ModuleType
from types import SimpleNamespace as NS
from unittest.mock import patch

UPLOAD = 8
PLEN = 1024
# Two programs (files 0 and 2) around the film: pieces 0, 1 and 3 are only programs'; piece 2 is the film's.
NAMES = ["Film.Name.2026.1080p.WEB.exe", "Film.Name.2026.1080p.WEB.mkv", "Codec.Ps1"]
SIZES = [2048, 1024, 1024]
PROGS, PROGRAM_PIECES = (0, 2), (0, 1, 3)


class FilePrio:  # libtorrent's file_prio_alert: a priority job landed
    def __init__(self, handle):
        self.handle = handle


class Metadata(FilePrio):
    pass


def _alerts():
    return {name: type(name, (), {}) for name in (
        "save_resume_data_alert", "save_resume_data_failed_alert", "storage_moved_alert",
        "storage_moved_failed_alert", "torrent_finished_alert", "cache_flushed_alert", "torrent_deleted_alert",
        "torrent_delete_failed_alert", "listen_succeeded_alert")}


class GuardOnceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="clearstream-guard-once-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        lt = ModuleType("libtorrent")
        lt.torrent_flags = NS(paused=1, auto_managed=2, sequential_download=4, upload_mode=UPLOAD)
        lt.save_resume_flags_t = NS(flush_disk_cache=1)
        lt.status_flags_t = NS(query_pieces=1)
        lt.file_storage = NS(flag_pad_file=1)
        lt.move_flags_t = NS(fail_if_exist=1)
        lt.file_prio_alert, lt.metadata_received_alert = FilePrio, Metadata
        for name, cls in _alerts().items():
            setattr(lt, name, cls)
        name = "opening_engine._guard_once"
        # GUARD_ONCE_ENGINE: another engine.py (the base's, from ``git show``) to see these fail before the fix
        path = Path(os.environ.get("GUARD_ONCE_ENGINE") or Path(__file__).resolve().parents[1] / "opening_engine"
                    / "engine.py")
        spec = importlib.util.spec_from_file_location(name, path)
        self.mod = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"libtorrent": lt, name: self.mod}):
            spec.loader.exec_module(self.mod)
        self.lease = self.mod.lease
        self.h = Handle()
        e = self.engine = self.mod.Engine.__new__(self.mod.Engine)
        self.entry = self.mod.Entry(self.h, "synthetic", 0, True, save_path=str(self.root))
        e.entries = {"synthetic": self.entry}
        e.lock = threading.RLock()
        e.cfg = NS(state=self.root, downloads=str(self.root), trackers=[])
        e.ses = NS(status=lambda: NS(dht_nodes=0))
        e._save_meta = e._save_resume = lambda *a, **k: None
        e._refresh = lambda entry: None
        e._path = lambda *a: self.root / "synthetic.torrent"
        e.metainfo = lambda key: b""

    def safe(self):
        self.assertEqual(self.h.violations, [], "a refused file was wanted while upload mode was off")

    def magnet(self, warm=None):
        """A magnet added before its file list (``_guard_add``: upload mode, the guard lifts it), then its metadata."""
        self.h.flags |= UPLOAD
        self.entry.guard_lift = warm is None
        self.entry.warm = warm
        self.h.metadata = True
        self.engine._alert(Metadata(self.h))

    def test_guard_one_call_and_lift_only_on_read_back(self):
        self.magnet()
        self.safe()
        self.assertEqual(self.h.calls, [("prioritize_files", [0, 4, 0])], "one call with the whole list")
        self.assertTrue(self.h.flags & UPLOAD, "asked for, not yet in place: nothing fetched")
        self.assertTrue(self.entry.guard_lift)
        self.assertEqual([self.h.pieces[p] for p in PROGRAM_PIECES], [0, 0, 0], "their pieces at 0 at once")
        self.assertFalse(self.engine._guard(self.entry), "the tick asking again before the job lands")
        self.assertEqual(len(self.h.calls), 1, "asked once per handle")
        self.h.land()
        self.engine._alert(FilePrio(self.h))
        self.assertFalse(self.h.flags & UPLOAD, "read back: lifted")
        self.assertFalse(self.entry.guard_lift)
        self.assertEqual(self.h.applied, [0, 4, 0])
        self.assertEqual(self.h.pieces, [0, 0, 4, 0])
        self.safe()

    def test_warm_magnet_shaped_only_on_read_back(self):
        warm = self.lease.Warm(until=time.monotonic() + 600, bytes=PLEN)
        self.magnet(warm)
        self.safe()
        self.assertFalse(warm.shaped, "not shaped before the 0s are in place")
        self.assertTrue(self.h.flags & UPLOAD)
        self.h.land()
        self.engine._alert(FilePrio(self.h))
        self.assertTrue(warm.shaped)
        self.assertEqual(warm.keep, frozenset({2}), "only the film's piece")
        self.assertFalse(self.h.flags & UPLOAD)
        self.safe()

    def test_adopt_before_read_back_leaves_the_lift_to_the_guard(self):
        warm = self.lease.Warm(until=time.monotonic() + 600, bytes=PLEN)
        self.magnet(warm)
        self.assertEqual(self.engine.adopt_warm("synthetic", str(self.root)), {"ok": True, "moved": True})
        self.assertTrue(self.h.flags & UPLOAD, "adopted while the guard's job is still queued: not lifted")
        self.assertTrue(self.entry.guard_lift)
        self.assertEqual([c for c, _ in self.h.calls], ["prioritize_files", "prioritize_files"])
        self.h.land()
        self.engine._alert(FilePrio(self.h))
        self.h.land()
        self.engine._alert(FilePrio(self.h))
        self.assertFalse(self.h.flags & UPLOAD)
        self.assertEqual(self.h.applied, [0, 4, 0])
        self.safe()

    def test_set_file_priority_sends_one_list_programs_at_0(self):
        self.magnet()
        self.h.land()
        self.engine._alert(FilePrio(self.h))
        del self.h.calls[:]
        self.engine.set_file_priority("synthetic", [0, 1, 2], 1)
        self.assertEqual(self.h.calls, [("prioritize_files", [0, 4, 0])], "one call, never one per file")
        self.engine.set_file_priority("synthetic", [1], 0)
        self.h.land()
        self.h.land()
        self.assertEqual(self.h.applied, [0, 0, 0])
        self.assertEqual(self.entry.priority_intent, [0, 0, 0])
        self.safe()


class Handle:
    """libtorrent's priority jobs, held until ``land``; ``check`` after every change: with upload mode off, nothing
    of a program may be wanted: not in the list in place, not in its pieces, not in a job still to land."""

    def __init__(self):
        self.applied, self.queued, self.pieces = [4, 4, 4], [], [4, 4, 4, 4]
        self.flags, self.metadata, self.calls, self.violations = 0, False, [], []

    def check(self, where):
        if self.flags & UPLOAD:
            return
        bad = [f"file {i}" for i in PROGS if self.applied[i]]
        bad += [f"piece {p}" for p in PROGRAM_PIECES if self.pieces[p]]
        bad += [f"queued {j}" for j in self.queued if any(j[i] for i in PROGS)]
        if bad:
            self.violations.append((where, bad))

    def file_priority(self, index, priority):
        job = list(self.queued[-1] if self.queued else self.applied)
        job[index] = priority
        self.queued.append(job)
        self.calls.append(("file_priority", index, priority))
        self.check("file_priority")

    def prioritize_files(self, values):
        self.queued.append(list(values))
        self.calls.append(("prioritize_files", list(values)))
        self.check("prioritize_files")

    def land(self):
        self.applied = self.queued.pop(0)
        offsets = [sum(SIZES[:i]) for i in range(len(SIZES))]
        self.pieces = [4 if any(self.applied[i] and offsets[i] < (p + 1) * PLEN and p * PLEN < offsets[i] + SIZES[i]
                                for i in range(len(SIZES))) else 0 for p in range(len(self.pieces))]
        self.check("land")

    def prioritize_pieces(self, values):
        self.pieces = list(values)
        self.check("prioritize_pieces")

    def get_file_priorities(self):
        return list(self.applied)

    def get_piece_priorities(self):
        return list(self.pieces)

    def unset_flags(self, flags):
        self.flags &= ~flags
        self.check("unset_flags")

    def set_flags(self, flags, mask=None):
        self.flags = (self.flags & ~(flags if mask is None else mask)) | flags

    def torrent_file(self):
        if not self.metadata:
            return None
        files = NS(num_files=lambda: len(NAMES), file_flags=lambda _i: 0, file_size=lambda i: SIZES[i],
                   file_offset=lambda i: sum(SIZES[:i]), file_path=lambda i: NAMES[i])
        return NS(num_files=lambda: len(NAMES), num_pieces=lambda: len(self.pieces), piece_length=lambda: PLEN,
                  files=lambda: files, priv=lambda: False)

    def status(self, flags=0):
        return NS(has_metadata=self.metadata, flags=self.flags, is_finished=False, save_path="", download_rate=0,
                  total_wanted_done=0, num_peers=0, num_seeds=0)

    def is_valid(self):
        return True

    def info_hash(self):
        return "synthetic"

    def trackers(self):
        return []

    def __eq__(self, other):
        return self is other

    __hash__ = object.__hash__


if __name__ == "__main__":
    unittest.main()
