"""Injected async-priority controls against actual Engine methods, not real LT validation.

A private module load avoids replacing the real engine in other tests. No engine
constructor, workers, sockets or sleeps; completion events are released explicitly.
Runnable with stdlib unittest while the shared heavy slot is occupied.
"""
from __future__ import annotations

import importlib.util
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import ModuleType
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch


class PriorityIntentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="clearstream-priority-control-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.trace = []
        self.before_swap = lambda: None
        self.delay_new = False
        self.refuse = 0
        lt = ModuleType("libtorrent")
        lt.torrent_flags = NS(paused=1, auto_managed=2, sequential_download=4, upload_mode=8)
        lt.save_resume_flags_t = NS(flush_disk_cache=1)
        lt.status_flags_t = NS(query_pieces=1)
        lt.file_storage = NS(flag_pad_file=1)
        lt.read_resume_data = lambda data: self.params()
        lt.add_torrent_params = self.params
        name = "opening_engine._priority_control"
        path = Path(__file__).resolve().parents[1] / "opening_engine" / "engine.py"
        spec = importlib.util.spec_from_file_location(name, path)
        self.mod = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"libtorrent": lt, name: self.mod}):
            spec.loader.exec_module(self.mod)
        self.engine = self.mod.Engine.__new__(self.mod.Engine)
        self.old = self.handle([4, 4])
        self.entry = self.mod.Entry(self.old, "synthetic", 0, False, save_path=str(self.root))
        self.engine.entries = {"synthetic": self.entry}
        self.engine.lock = threading.RLock()
        self.engine._stop, self.engine._stopping = threading.Event(), False  # (round 10: ``_readd`` reads both)
        self.engine._alerts_lock = threading.Lock()
        # (#84: ``_pump`` counts alert batches; ``_held`` reads the queue and keeps written.py's state)
        self.engine._pops, self.engine._wake, self.engine._written_lock = 0, threading.Event(), threading.Lock()
        self.engine.cfg = NS(state=self.root, downloads=str(self.root))
        self.engine.ses = NS(remove_torrent=self.remove, add_torrent=self.add)
        self.engine._save_meta = lambda key, entry: None
        resume = self.engine._path("resume", "synthetic", "resume")
        resume.parent.mkdir()
        resume.write_bytes(b"synthetic resume")
        real_info = self.mod._with_info

        def boundary(atp, handle):
            self.before_swap()
            real_info(atp, handle)

        self.mod._with_info = boundary

    @staticmethod
    def files():  # (bugfinder #167: the engine reads every file's name, as libtorrent's file_storage has it)
        return NS(num_files=lambda: 2, file_flags=lambda _i: 0, file_size=lambda _i: 1024,
                  file_offset=lambda i: i * 1024, file_path=lambda i: f"synthetic/part{i}.mkv")

    def params(self):
        return NS(ti=NS(num_files=lambda: 2, files=self.files), flags=0, save_path=str(self.root),
                  file_priorities=[4, 4], trackers=[])

    def handle(self, priorities, flags=0, delayed=False):
        control = self

        class Handle:
            def __init__(self):
                self.visible = [4, 4] if delayed else list(priorities)
                self.pending = list(priorities) if delayed else None
                self.flags, self.valid = flags, True
                self.metadata = True
                self.completed = threading.Event()
                self.reject_priority = False

            def file_priority(self, index, priority):
                if self.reject_priority:
                    raise RuntimeError("synthetic setter refused")
                if not 0 <= index < len(self.visible):
                    return
                if self.pending is None:
                    self.pending = list(self.visible)
                self.pending[index] = priority
                control.trace.append(("accepted", index, priority))

            def prioritize_files(self, values):
                if self.reject_priority:  # (bugfinder #167: ``set_file_priority`` sends the whole list in one call)
                    raise RuntimeError("synthetic setter refused")
                self.pending = list(values)
                control.trace.append(("accepted_vector", list(values)))

            def prioritize_pieces(self, values):
                self.piece_prios = list(values)

            def get_piece_priorities(self):
                return list(getattr(self, "piece_prios", [4, 4]))

            def get_file_priorities(self):
                return list(self.visible)

            def complete(self):
                if self.pending is not None:
                    self.visible, self.pending = self.pending, None
                self.completed.set()

            def status(self, flags=0):
                return NS(has_metadata=self.metadata, flags=self.flags, errc=NS(value=lambda: 0),
                          is_finished=False, save_path=str(control.root), download_rate=0,
                          total_wanted_done=0, total_payload_download=0, num_peers=0, pieces=[False, False],
                          is_seeding=False)

            def get_download_queue(self):  # (#84: nothing downloading)
                return []

            def is_valid(self):
                return self.valid

            def trackers(self):
                return [{"url": "http://synthetic.invalid/announce"}]

            def info_hash(self):
                return "synthetic"

            def info_hashes(self):
                return "synthetic"

            def torrent_file(self):
                return NS(num_files=lambda: 2, num_pieces=lambda: 2, piece_length=lambda: 1024,
                          files=control.files)

            def pause(self):
                self.flags |= 1

            def resume(self):
                self.flags &= ~1

            def unset_flags(self, flags):
                self.flags &= ~flags

            def set_flags(self, flags, mask=None):  # (libtorrent's: set_flags(flags[, mask]); day 30 Riptide r6's adopt)
                self.flags = (self.flags & ~(flags if mask is None else mask)) | flags

            def save_resume_data(self, flags=0):
                control.entry.finish_save()

        return Handle()

    def remove(self, handle, flags):
        self.trace.append(("removed", handle.get_file_priorities()))
        handle.valid = False

    def add(self, atp):
        self.trace.append(("add", list(atp.file_priorities)))
        if self.refuse:
            self.refuse -= 1
            raise RuntimeError("synthetic first add refused")
        return self.handle(atp.file_priorities, atp.flags, self.delay_new)

    def member(self):
        self.engine.pause("synthetic", True)
        self.engine.set_file_priority("synthetic", [1], 0)
        self.assertEqual(self.old.get_file_priorities(), [4, 4], "setter return is not completion")
        self.assertFalse(self.old.completed.is_set())

    def readd(self):
        self.engine._readd("synthetic", self.entry)

    def settle(self):
        self.old.complete()
        self.entry.handle.complete()
        self.assertTrue(self.old.completed.is_set())
        self.assertTrue(self.entry.handle.completed.is_set())

    def test_lost_write_does_not_let_an_ordinary_save_confirm_a_failed_flush(self):
        e, entry, lt = self.engine, self.entry, self.mod.lt
        for name in ("metadata_received", "save_resume_data", "save_resume_data_failed",
                     "storage_moved", "storage_moved_failed", "torrent_finished", "file_prio"):
            setattr(lt, name + "_alert", type(name, (), {"handle": entry.handle, "params": self.params()}))
        entry.handle.save_resume_data = Mock()
        lt.write_resume_data_buf = Mock(return_value=b"ok")
        ok, fail = lt.save_resume_data_alert, lt.save_resume_data_failed_alert
        e.ses.pop_alerts = Mock(side_effect=[[ok(), ok()], [fail()], [ok()]])
        fault = OSError("transient write error")
        e._write_whole = Mock(side_effect=[fault, None, None])
        for _ in range(2):
            e._save_resume("synthetic", entry)
        with self.assertRaises(OSError) as caught:
            e._pump()
        self.assertIs(caught.exception, fault)
        waiter = e._request_flush("synthetic", entry)
        e._pump()
        after_failure = waiter.is_set(), getattr(waiter, "failed", False)
        e._save_resume("synthetic", entry)
        e._pump()
        after_periodic = waiter.is_set(), getattr(waiter, "failed", False)
        self.assertEqual((after_failure, after_periodic), ((True, True), (True, True)))
        self.assertFalse(entry.saves)

    def test_pending_intent_survives_normal_swap_after_old_completion_is_delayed(self):
        self.before_swap = self.member
        self.readd()
        self.assertIsNot(self.entry.handle, self.old)
        self.assertTrue(self.entry.handle.flags & 1, "pause kept")
        self.assertIn(("add", [4, 0]), self.trace, "intent reaches replacement")
        self.settle()
        self.assertEqual(self.entry.handle.get_file_priorities(), [4, 0])

    def test_pending_intent_survives_fallback_recheck(self):
        self.refuse = 1
        self.before_swap = self.member
        self.readd()
        self.settle()
        self.assertEqual([r for r in self.trace if r[0] == "add"], [("add", [4, 0]), ("add", [4, 0])])
        self.assertTrue(self.entry.handle.flags & 1)
        self.assertEqual(self.entry.handle.get_file_priorities(), [4, 0])

    def test_new_handle_observation_lag_is_distinct_from_lost_intent(self):
        self.delay_new = True
        self.before_swap = self.member
        self.readd()
        self.assertIn(("add", [4, 0]), self.trace)
        self.assertEqual(self.entry.handle.get_file_priorities(), [4, 4], "injected lag")
        self.settle()
        self.assertEqual(self.entry.handle.get_file_priorities(), [4, 0])

    def test_completion_before_swap_also_keeps_priority(self):
        def completed():
            self.member()
            self.old.complete()
        self.before_swap = completed
        self.readd()
        self.settle()
        self.assertEqual(self.entry.handle.get_file_priorities(), [4, 0])

    def test_repeated_changes_keep_latest_intent_for_each_file(self):
        def changes():
            self.member()
            self.engine.set_file_priority("synthetic", [0], 6)
            self.engine.set_file_priority("synthetic", [1], 7)
        self.before_swap = changes
        self.readd()
        self.settle()
        self.assertEqual(self.entry.handle.get_file_priorities(), [6, 7])

    def test_no_intent_uses_current_priorities_and_preserves_unpaused_state(self):
        self.old.visible = [6, 0]
        self.readd()
        self.assertEqual(self.entry.handle.get_file_priorities(), [6, 0])
        self.assertFalse(self.entry.handle.flags & 1)

    def test_delete_and_hand_over_after_resume_still_prevent_swap(self):
        for action in ("delete", "hand_over"):
            with self.subTest(action=action):
                self.trace.clear()
                self.engine.entries["synthetic"] = self.entry
                self.entry.claim.busy = False

                def stop_swap(action=action):
                    if action == "delete":
                        self.engine.entries.pop("synthetic")
                    else:
                        self.entry.claim.busy = True

                self.before_swap = stop_swap
                self.readd()
                self.assertIs(self.entry.handle, self.old)
                self.assertTrue(self.old.is_valid())
                self.assertFalse(self.trace)

    def test_invalid_indexes_do_not_grow_intent_and_refused_setter_does_not_replace_it(self):
        self.engine.set_file_priority("synthetic", [1], 0)
        self.engine.set_file_priority("synthetic", [-1, 1000000], 7)
        self.old.reject_priority = True
        with self.assertRaisesRegex(RuntimeError, "synthetic setter refused"):
            self.engine.set_file_priority("synthetic", [1], 6)
        self.old.reject_priority = False
        self.assertEqual(self.entry.priority_intent, [4, 0], "only the two known files retained")
        self.readd()
        self.settle()
        self.assertEqual(self.entry.handle.get_file_priorities(), [4, 0])

    def test_adoption_whole_selection_replaces_earlier_intent_before_completion(self):
        self.engine.set_file_priority("synthetic", [0], 0)
        self.entry.warm = NS(pick=True, file=0)
        self.assertEqual(self.engine.adopt_warm("synthetic", str(self.root)), {"ok": True, "moved": True})
        self.assertIn(("accepted_vector", [4, 0]), self.trace)
        self.assertEqual(self.old.get_file_priorities(), [4, 4])
        self.readd()
        self.settle()
        self.assertEqual(self.entry.handle.get_file_priorities(), [4, 0], "adopt supersedes old selection")

    def test_unknown_metadata_keeps_no_unbounded_priority_vector(self):
        self.old.metadata = False
        self.engine.set_file_priority("synthetic", [1, 1000000], 0)
        self.assertIsNone(self.entry.priority_intent)
        self.assertIn(("accepted", 1, 0), self.trace, "existing setter call still made")

    def test_intent_belongs_only_to_entry_and_does_not_reach_a_new_copy(self):
        self.engine.set_file_priority("synthetic", [1], 0)
        self.engine.entries.pop("synthetic")
        replacement = self.mod.Entry(self.handle([6, 7]), "synthetic", 0, False)
        self.engine.entries["synthetic"] = replacement
        self.assertIsNone(replacement.priority_intent)
        self.engine.set_file_priority("synthetic", [0], 1)
        self.assertEqual(replacement.priority_intent, [4, 7])
        self.assertEqual(self.entry.priority_intent, [4, 0])


if __name__ == "__main__":
    unittest.main()
