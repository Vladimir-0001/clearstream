"""A delete at a libtorrent call must not cost another opening a tick."""

import os
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from opening_engine import lease, plan
from tests.engine_swarm import MiB, Running, make, needs_libtorrent, quiet_tick, until


@needs_libtorrent
@pytest.mark.parametrize("point", [
    "force_reannounce", "force_dht_announce", "connect_peer", "get_peer_info",
    "is_valid", "status", "info_hash", "torrent_file", "unset_flags", "prioritize_files",
    "get_file_priorities", "get_piece_priorities", "prioritize_pieces", "reset_piece_deadline",
    "piece_priority", "set_piece_deadline", "save_resume_data", "replace", "alert",
    "warm-resume", "warm-ticks", "redial", "tunnel", "expiration", "get_download_queue",
])
def test_removal_does_not_skip_the_next_opening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, point: str) -> None:
    run = Running(tmp_path / "engine", None)
    try:
        e = run.engine
        quiet_tick(e)
        first, second = [make(tmp_path / "seed", name, [6 * MiB], private=True) for name in ("first", "next")]

        def add(data: bytes) -> str:
            return e.add(torrent=data, magnet=None, save_path="", category="", play=True)

        key, other = add(first.torrent), add(second.torrent)
        entry, survivor = e.entry(key), e.entry(other)
        h = entry.handle
        # Exercise both a gated opening and a normal priority reset with a periodic resume save.
        entry.windows[0] = plan.Focus(file=0, need=MiB, index=[])
        if point in ("piece_priority", "save_resume_data", "prioritize_files"):
            entry.play = False
        if point == "prioritize_files":
            entry.gated = True  # the opening gate is being lifted
        elif point == "unset_flags":
            entry.warm = lease.Warm(until=time.monotonic() + 60, bytes=MiB)
        elif point == "force_dht_announce":
            e.cfg.dht = True  # exercise the call on the private torrent, with the session's DHT still off
        elif point == "connect_peer":
            e._dialled[key] = {("127.0.0.1", e.ses.listen_port())}
        elif point == "warm-resume":
            entry.warm_resume_check = time.monotonic() + 5
        elif point == "warm-ticks":
            entry.warm_track_until = time.monotonic() + 5
        elif point == "redial":
            entry.redial = True
        elif point == "expiration":
            entry.warm = lease.Warm(until=0, bytes=MiB)
        entry.deadlines.set[70] = time.monotonic()
        e._last_resume = 0
        e._peers_at = 0
        e._announce_due = [0]
        method = {"replace": "get_piece_priorities", "alert": "status", "warm-resume": "status",
                  "warm-ticks": "status", "redial": "save_resume_data", "tunnel": "save_resume_data",
                  "expiration": "is_valid"}.get(point, point)
        original = getattr(type(h), method)
        removed = False

        def intercept(handle: Any, *args: Any) -> Any:
            nonlocal removed
            if handle is not h or removed:
                return original(handle, *args)
            # Pause after the validity / priority read (the desk's repro), or just before
            # the selected call. Let libtorrent finish invalidating this exact handle.
            after = method in ("is_valid", "get_piece_priorities")
            result = original(handle, *args) if after else None
            removed = True
            e.remove(key, delete_files=False)
            until(lambda: not h.is_valid(), 5, what="the old handle was invalidated")
            if point == "replace":
                assert add(first.torrent) == key
                e.focus(key, {"file": 0, "need": MiB, "index": []})
            return result if after else original(handle, *args)

        with monkeypatch.context() as patch:
            if point == "get_download_queue":
                patch.setattr(e, "_holds", lambda item, spans, *_a, **_kw:
                              [(0, 0, spans[0], time.monotonic())] if item is entry else [])
            if point == "alert":
                import libtorrent as lt

                # A completion alert also reads the handle after checking validity.
                class Finished:
                    handle = h

                patch.setattr(lt, "torrent_finished_alert", Finished)
                patch.setattr(type(e.ses), "pop_alerts", lambda _: [Finished()])
            if point != "expiration":
                patch.setattr(type(h), method, intercept)
            if point == "tunnel":
                e._readd_all()
            survivor.windows[0] = plan.Focus(file=0, need=MiB, index=[])
            survivor.deadlines.set[25] = time.monotonic()
            e._tick()
        assert removed or point == "expiration"  # expiration itself removes the warm
        assert 0 in survivor.deadlines.set and 25 not in survivor.deadlines.set
        if point == "replace":
            replacement = e.entry(key)
            assert replacement is not entry and replacement.handle.is_valid()
            assert set(replacement.deadlines.set) == set(range(MiB // first.piece_length))
        else:
            assert key not in e.entries
    finally:
        run.close()


@needs_libtorrent
@pytest.mark.parametrize(("removed", "message"), [
    (False, "invalid torrent handle used [libtorrent:20]"),
    (True, "different failure"),
    (True, "invalid torrent handle used [libtorrent:21]"),
    (True, "wrapper failed: invalid torrent handle used [libtorrent:20]"),
])
def test_tick_keeps_unexpected_errors_visible(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                             removed: bool, message: str) -> None:
    run = Running(tmp_path / "engine", None)
    try:
        e = run.engine
        quiet_tick(e)
        film = make(tmp_path / "seed", "test", [MiB], private=True)
        key = e.add(torrent=film.torrent, magnet=None, save_path="", category="", play=True)
        error = RuntimeError(message)

        def fail(entry: Any) -> None:
            if removed:
                e.remove(key, delete_files=False)
                until(lambda: not entry.handle.is_valid(), 5)
            raise error

        monkeypatch.setattr(e, "_refresh", fail)
        with pytest.raises(RuntimeError) as caught:
            e._tick()
        assert caught.value is error
    finally:
        run.close()


@pytest.fixture
def pair(tmp_path: Path) -> Iterator[tuple[Any, str, str]]:
    run = Running(tmp_path / "engine", None)
    try:
        e = run.engine
        quiet_tick(e)
        keys = [e.add(torrent=make(tmp_path / "seed", name, [2 * MiB], private=True).torrent,
                      magnet=None, save_path="", category="", play=True) for name in ("old", "next")]
        # Drain the initial saves. A later check must see the *next* save.
        def saved() -> bool:
            e._pump()
            return all(e._path("resume", k, "resume").exists() for k in keys)

        until(saved, 5)
        for k in keys:
            e._path("resume", k, "resume").unlink()
        yield e, *keys
    finally:
        run.close()


def _saved(e: Any, key: str) -> bool:
    import libtorrent as lt

    path = e._path("resume", key, "resume")
    return path.exists() and str(lt.read_resume_data(path.read_bytes()).info_hashes.v1) == key


@needs_libtorrent
@pytest.mark.parametrize("point", ["metadata-read", "metadata-written", "tracker-save", "serialize",
                                   "rename", "resume-written", "moved", "finished", "shape"])
def test_remove_during_alert_keeps_the_next_save_and_opening(pair, point, monkeypatch) -> None:
    """A real competing delete finishes before the intercepted step returns, or waits for its critical section.
    No sleeps or timing guess: the deleting thread tries the actual engine lock and reports contention."""
    import libtorrent as lt

    e, key, other = pair
    first, second = e.entry(key), e.entry(other)
    h = first.handle
    second.windows[0] = plan.Focus(file=0, need=MiB, index=[])
    second.deadlines.set[25] = time.monotonic()
    first.trackers_pending = True
    if point == "shape":
        first.warm = lease.Warm(until=time.monotonic() + 60, bytes=MiB)
    if point == "moved":
        first.fresh = first.save_path

    class Save:
        def __init__(self, handle):
            self.handle = handle
            self.params = lt.add_torrent_params()
            self.params.info_hashes = handle.info_hashes()
            self.params.save_path = first.save_path

    class Alert:
        handle = h

    kind, obj, method, after = {
        "metadata-read": ("metadata_received", e, "metainfo", True),
        "metadata-written": ("metadata_received", Path, "write_bytes", True),
        "tracker-save": ("metadata_received", e, "_save_meta", False),
        "shape": ("metadata_received", e, "_shape", False),
        "serialize": ("save_resume_data", lt, "write_resume_data_buf", True),
        "rename": ("save_resume_data", os, "replace", False),
        "resume-written": ("save_resume_data", e, "_write_whole", True),
        "moved": ("storage_moved", type(h), "save_resume_data", False),
        "finished": ("torrent_finished", type(h), "torrent_file", False),
    }[point]
    original = getattr(obj, method)
    reached = threading.Event()

    def remove() -> None:
        if e.lock.acquire(blocking=False):
            e.lock.release()
        else:
            reached.set()  # deletion is serialized behind this step
        e.remove(key, delete_files=False)
        until(lambda: not h.is_valid(), 5)
        reached.set()

    with ThreadPoolExecutor(1) as pool:
        deletion = None
        path = e._path("resume", key, "resume")

        def hook(*args, **kwargs):
            nonlocal deletion
            if ((point == "serialize" and str(args[0].info_hashes.v1) != key)
                    or (point == "rename" and Path(args[1]) != path)
                    or (point == "resume-written" and args[0] != path)):
                return original(*args, **kwargs)
            result = original(*args, **kwargs) if after else None
            if deletion is None:
                deletion = pool.submit(remove)
                assert reached.wait(5)
            return result if after else original(*args, **kwargs)

        monkeypatch.setattr(lt, "save_resume_data_alert", Save)
        if kind != "save_resume_data":
            monkeypatch.setattr(lt, f"{kind}_alert", Alert)
        alerts = [Save(h) if kind == "save_resume_data" else Alert(), Save(second.handle)]
        monkeypatch.setattr(type(e.ses), "pop_alerts", lambda _: alerts)
        monkeypatch.setattr(obj, method, hook)
        e._tick()
        assert deletion is not None
        deletion.result(timeout=5)
    assert key not in e.entries and not _saved(e, key)
    assert not e._path("torrents", key, "torrent").exists()
    assert not e._path("meta", key, "json").exists()
    assert _saved(e, other)
    assert 0 in second.deadlines.set and 25 not in second.deadlines.set


@needs_libtorrent
@pytest.mark.parametrize("kind", ["metadata_received", "save_resume_data", "save_resume_data_failed",
                                  "storage_moved", "storage_moved_failed", "torrent_finished"])
def test_old_alert_cannot_change_a_replacement(pair, kind, monkeypatch) -> None:
    """Even if the old alert still returns the same info hash, its handle is different."""
    import libtorrent as lt

    e, key, other = pair
    old = e.entry(key).handle
    torrent = e.metainfo(key)
    e.remove(key, delete_files=False)
    until(lambda: not old.is_valid(), 5)
    assert e.add(torrent=torrent, magnet=None, save_path="", category="", play=True) == key
    new = e.entry(key)
    event = e._request_flush(key, new)
    pending = tuple(new.saves)  # includes the ordinary add save ahead of the flush
    new.trackers_pending = True
    new.fresh = new.save_path
    new.warm = lease.Warm(until=time.monotonic() + 60, bytes=MiB)
    saves = []
    monkeypatch.setattr(type(old), "save_resume_data", lambda h, *args: saves.append(h))

    class OldAlert:
        handle = old
        params = lt.add_torrent_params()

    original = type(old).info_hash
    monkeypatch.setattr(type(old), "info_hash", lambda h: key if h is old else original(h))
    monkeypatch.setattr(lt, f"{kind}_alert", OldAlert)
    monkeypatch.setattr(type(e.ses), "pop_alerts", lambda _: [OldAlert()])
    e._pump()
    assert new.trackers_pending and new.fresh and not new.warm.shaped
    assert not saves and not event.is_set() and tuple(new.saves) == pending
    assert not e._path("resume", key, "resume").exists()


@needs_libtorrent
@pytest.mark.parametrize("point", ["status", "get_file_priorities", "torrent_file", "prioritize_files",
                                   "prioritize_pieces", "save_resume_data", "after-save"])
def test_shutdown_still_flushes_the_next_torrent(pair, point, monkeypatch) -> None:
    e, key, other = pair
    entry = e.entry(key)
    h = entry.handle
    entry.gated = True
    method = "save_resume_data" if point == "after-save" else point
    original = getattr(type(h), method)

    def interrupt(handle, *args):
        if handle is not h:
            return original(handle, *args)
        if point == "after-save":
            original(handle, *args)
        e.remove(key, delete_files=False)
        until(lambda: not h.is_valid(), 5)
        if point != "after-save":
            original(handle, *args)

    monkeypatch.setattr(type(h), method, interrupt)
    e.shutdown(wait=1.0)
    assert key not in e.entries and not entry.saves
    assert _saved(e, other) and not _saved(e, key)


@needs_libtorrent
@pytest.mark.parametrize("failure", [FileNotFoundError, KeyError])
def test_alert_persistence_errors_propagate(pair, failure, monkeypatch) -> None:
    import libtorrent as lt

    e, key, _ = pair

    class Save:
        handle = e.entry(key).handle
        params = lt.add_torrent_params()

    def fail(*args):
        raise failure("storage fault")

    monkeypatch.setattr(type(e.ses), "pop_alerts", lambda _: [Save()])
    monkeypatch.setattr(lt, "save_resume_data_alert", Save)
    monkeypatch.setattr(e, "_write_whole", fail)
    with pytest.raises(failure, match="storage fault"):
        e._tick()


@needs_libtorrent
@pytest.mark.parametrize("replace", [False, True])
def test_late_metadata_save_after_removal(pair, replace) -> None:
    """A parked restore, warm move or hand-over can finish a metadata update after deletion."""
    e, key, _ = pair
    old = e.entry(key)
    data = e.metainfo(key)
    path = e._path("meta", key, "json")
    e.remove(key, delete_files=False)
    if replace:
        assert e.add(torrent=data, magnet=None, save_path="", category="new", play=True) == key
    expected = path.read_bytes() if replace else None
    e._save_meta(key, old, handover="late")
    assert (path.read_bytes() if path.exists() else None) == expected


@needs_libtorrent
def test_second_delete_cannot_forget_the_replacement(pair, monkeypatch) -> None:
    """Both deletes saw the same entry. The second gets the lock after a new add."""
    e, key, other = pair
    old = e.entry(key)
    data = e.metainfo(key)
    cancel = old.claim.cancel

    def earlier_delete(*, delete_files: bool) -> None:
        monkeypatch.setattr(old.claim, "cancel", cancel)
        e.remove(key, delete_files=False)
        until(lambda: not old.handle.is_valid(), 5)
        assert e.add(torrent=data, magnet=None, save_path="", category="new", play=True) == key

    monkeypatch.setattr(old.claim, "cancel", earlier_delete)
    e.remove(key, delete_files=False)
    e._tick()
    assert e.entry(key).category == "new" and e.metainfo(key) == data
    assert 0 in e.entry(other).deadlines.set


@needs_libtorrent
def test_cancelled_hand_over_cannot_pause_a_replacement(pair, monkeypatch) -> None:
    """Delete after the worker gets its claim, immediately before release looks up the hash."""
    import libtorrent as lt

    e, key, _ = pair
    old = e.entry(key)
    data = e.metainfo(key)
    e.cfg.qbit = object()  # a cancelled hand-over must never contact it
    assert old.claim.take()
    release = e.release
    replaced = threading.Event()

    def delayed(*args, **kwargs):
        e.remove(key, delete_files=False)
        until(lambda: not old.handle.is_valid(), 5)
        assert e.add(torrent=data, magnet=None, save_path="", category="new", play=True) == key
        replaced.set()
        return release(*args, **kwargs)

    monkeypatch.setattr(e, "release", delayed)
    with ThreadPoolExecutor(1) as pool:
        worker = pool.submit(e._hand_over_once, key, old)
        assert replaced.wait(5)

        def done():
            e._pump()
            return worker.done()

        until(done, 5)
        worker.result()
    new = e.entry(key)
    assert old.claim.cancelled and new is not old
    assert not (new.handle.status().flags & lt.torrent_flags.paused)


@needs_libtorrent
def test_shutdown_waits_for_survivors_post_pause_save(pair, monkeypatch) -> None:
    """Hold the real periodic save until shutdown, in a batch ahead of the actual flush."""
    import libtorrent as lt

    e, key, other = pair
    survivor = e.entry(other)
    survivor.play = False
    e._last_resume = 0
    e._tick()
    batch = []

    def pending():
        batch[:] = e.ses.pop_alerts()  # the next pop invalidates the previous batch
        return any(isinstance(a, lt.save_resume_data_alert) and a.handle == survivor.handle for a in batch)

    until(pending, 5)
    earlier = next(a for a in batch if isinstance(a, lt.save_resume_data_alert) and a.handle == survivor.handle)
    assert not (earlier.params.flags & lt.torrent_flags.paused)
    survivor.handle.pause()
    assert survivor.handle.status().flags & lt.torrent_flags.paused
    pop = type(e.ses).pop_alerts
    batches = [batch]
    request = e._request_flush

    def remove_after_request(k, entry):
        event = request(k, entry)
        if k == key:
            e.remove(key, delete_files=False)
        return event

    monkeypatch.setattr(e, "_request_flush", remove_after_request)
    monkeypatch.setattr(type(e.ses), "pop_alerts", lambda s: batches.pop() if batches else pop(s))
    e.shutdown(wait=2)
    assert key not in e.entries and _saved(e, other)
    saved = lt.read_resume_data(e._path("resume", other, "resume").read_bytes())
    assert saved.flags & lt.torrent_flags.paused


@needs_libtorrent
def test_failed_save_only_completes_its_own_flush(pair, monkeypatch) -> None:
    import libtorrent as lt

    e, key, _ = pair
    entry = e.entry(key)

    class Failed:
        handle = entry.handle

    with monkeypatch.context() as patch:
        patch.setattr(type(entry.handle), "save_resume_data", lambda *_: None)
        patch.setattr(lt, "save_resume_data_failed_alert", Failed)
        first = e._request_flush(key, entry)
        second = e._request_flush(key, entry)
        e._alert(Failed())
        assert first.is_set() and first.failed
        assert not second.is_set()
        e.remove(key, delete_files=False)
        assert second.is_set() and second.failed


@needs_libtorrent
def test_write_error_keeps_the_other_handles_save_and_failure_in_order(pair, monkeypatch) -> None:
    """Use real success and failure alerts. A synchronous status read fences the preceding save requests."""
    import libtorrent as lt

    e, key, other = pair
    first, survivor = e.entry(key), e.entry(other)
    write = e._write_whole
    fault = OSError("transient write error")

    def fail_first(path, data):
        if path == e._path("resume", key, "resume"):
            raise fault
        write(path, data)

    batches = []
    pop = type(e.ses).pop_alerts

    def capture(ses):
        alerts = pop(ses)
        batches.append([(str(a.handle.info_hash()), isinstance(a, lt.save_resume_data_failed_alert))
                        for a in alerts if isinstance(a, lt.save_resume_data_alert | lt.save_resume_data_failed_alert)])
        return alerts

    with monkeypatch.context() as patch:
        patch.setattr(type(e.ses), "pop_alerts", capture)
        patch.setattr(e, "_write_whole", fail_first)
        first_flush = e._request_flush(key, first)
        e._save_resume(other, survivor)
        survivor.handle.status()
        with pytest.raises(OSError) as caught:
            e._pump()
        assert caught.value is fault and first_flush.is_set() and first_flush.failed
        persisted = _saved(e, other)
        # The unchanged torrent produces a real save_resume_data_failed_alert.
        waiter = threading.Event()
        flags = lt.save_resume_flags_t.flush_disk_cache | lt.save_resume_flags_t.only_if_modified
        e._save_resume(other, survivor, flags, waiter=waiter)
        survivor.handle.status()
        e._pump()
        e._save_resume(other, survivor)
        survivor.handle.status()
        e._pump()
    assert batches == [[(key, False), (other, False)], [(other, True)], [(other, False)]]
    assert waiter.is_set() and getattr(waiter, "failed", False)
    assert persisted and not survivor.saves
