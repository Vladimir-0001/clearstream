"""Owner bug #84: the engine says a piece is had only once it is in the file (docs/OPENING-ENGINE.md "Had means
written"). libtorrent 2.0 marks a piece had when its hash passed, a moment before its last block is written; the piece
stays in ``get_download_queue()`` until it is flushed. Gate serves a had piece, and a finished file, straight from
disk, so ``pieceStates``, the torrent's progress and each file's progress count only pieces out of that queue. The last
piece: when the torrent turns into a seed libtorrent drops that queue, so a piece had then is held until its bytes in
the file hash right, a flush proves it, or WRITTEN_CAP passes (opening_engine/written.py).

A fake handle stands in for libtorrent's here, so the moment is exact; tests/engine_edge_probe.py measures the real
race under load."""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.engine_swarm import needs_libtorrent

pytestmark = needs_libtorrent

KEY = "ab" * 20
PIECE = 4


class Flushed:
    """Stands in for ``lt.cache_flushed_alert`` (monkeypatched in): libtorrent's own can't be made in Python."""

    def __init__(self, handle: Any) -> None:
        self.handle = handle


class Handle:
    """libtorrent's handle, as far as the readers use it: had pieces (hash passed), the download queue, the seed state,
    and the files on disk (two files, half the pieces each) with the v1 piece hashes of ``data``."""

    def __init__(self, had: list[bool], queue: list[int], root: Path | None = None, seeding: bool = False,
                 payload: int | None = None, v1: bool = True) -> None:
        self.had, self.queue, self.error = had, queue, 0
        self.seeding, self.payload, self.v1, self.prios = seeding, payload, v1, [4, 4]
        self.root, self.flushes, self.alerts = root, 0, []
        self.finished: bool | None = None  # None: finished once every piece is had
        self.queue_reads = 0
        self.passed: set[int] = set()  # hash passed, had bit not set yet: in the byte counts only
        self.piece_prios: dict[int, int] = {}
        n = len(had)
        self.data = bytes((7 * b + 3) % 251 for b in range(n * PIECE))
        self.sizes = [PIECE * (n // 2), PIECE * (n - n // 2)]

    def status(self, flags: Any = None) -> Any:
        import libtorrent as lt

        done = sum(PIECE for i, p in enumerate(self.had) if p or i in self.passed)
        return SimpleNamespace(
            pieces=list(self.had), has_metadata=True, flags=0, total_wanted=PIECE * len(self.had),
            total_wanted_done=done, total_payload_download=done if self.payload is None else self.payload,
            download_rate=0, upload_rate=0, errc=SimpleNamespace(value=lambda: self.error),
            state=lt.torrent_status.states.downloading, num_peers=0, num_seeds=0, name="x",
            total=PIECE * len(self.had), save_path=str(self.root or "/d"), is_seeding=self.seeding,
            is_finished=all(self.had) if self.finished is None else self.finished)

    def info_hash(self) -> str:
        return KEY

    def get_download_queue(self) -> list[dict[str, int]]:
        self.queue_reads += 1
        return [{"piece_index": i} for i in self.queue]

    def have_piece(self, i: int) -> bool:
        return self.had[i]

    def piece_priority(self, i: int) -> int:
        return self.piece_prios.get(i, 4)

    def torrent_file(self) -> Any:
        sizes, n = self.sizes, len(self.had)
        offset = [0, sizes[0]]

        def map_block(i: int, start: int, size: int) -> list[Any]:
            f = 0 if i * PIECE < sizes[0] else 1
            return [SimpleNamespace(file_index=f, offset=i * PIECE - offset[f] + start, size=size)]

        return SimpleNamespace(
            piece_length=lambda: PIECE, num_pieces=lambda: n, piece_size=lambda i: PIECE, map_block=map_block,
            hash_for_piece=lambda i: hashlib.sha1(self.data[i * PIECE:(i + 1) * PIECE]).digest(),  # noqa: S324
            info_hashes=lambda: SimpleNamespace(has_v1=lambda: self.v1),
            files=lambda: SimpleNamespace(num_files=lambda: 2, file_size=lambda i: sizes[i],
                                          file_offset=lambda i: offset[i], file_path=lambda i: f"f{i}",
                                          file_flags=lambda i: 0))

    def file_progress(self, flags: int = 0) -> list[int]:
        half, n = len(self.had) // 2, len(self.had)
        got = [PIECE if self.had[i] or i in self.passed else 0 for i in range(n)]
        return [sum(got[:half]), sum(got[half:])]

    def get_file_priorities(self) -> list[int]:
        return list(self.prios)

    def flush_cache(self) -> None:
        self.flushes += 1
        self.alerts.append(Flushed(self))  # its alert pops in the next batch

    def pop_alerts(self) -> list[Any]:
        out, self.alerts = self.alerts, []
        return out

    def write(self, pieces: Any, right: bool = True) -> None:
        """Pieces' bytes into the files: right, or zeros (a block not written yet)."""
        for i in pieces:
            f = 0 if i * PIECE < self.sizes[0] else 1
            at = i * PIECE - (0 if f == 0 else self.sizes[0])
            path = self.root / f"f{f}"
            buf = bytearray(path.read_bytes() if path.exists() else b"")
            buf.extend(bytes(max(0, at + PIECE - len(buf))))
            buf[at:at + PIECE] = self.data[i * PIECE:(i + 1) * PIECE] if right else bytes(PIECE)
            path.write_bytes(bytes(buf))


def _engine(handle: Handle) -> tuple[Any, Any]:
    from opening_engine.engine import Engine, Entry

    entry = Entry(handle=handle, category="clearstream", added_on=0, play=True)
    engine = Engine.__new__(Engine)
    engine.entries, engine.lock, engine.kill = {KEY: entry}, threading.RLock(), SimpleNamespace(up=True)
    engine._pops, engine._wake = 0, threading.Event()
    engine._written_lock, engine._alerts_lock = threading.Lock(), threading.Lock()
    engine.ses = SimpleNamespace(pop_alerts=handle.pop_alerts)
    engine.entry = lambda key: entry
    engine._intended_file_prios = lambda e, h: list(handle.prios)
    engine._intended_wanted_size = lambda ti, prios: PIECE * len(handle.had)
    return engine, entry


def _states(engine: Any) -> list[int]:
    from opening_engine.engine import Engine

    return Engine.piece_states(engine, KEY)


def test_a_had_piece_still_being_written_reads_downloading_until_it_leaves_the_queue(
        caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLEARSTREAM_ENGINE_SERVE_UNWRITTEN", raising=False)
    handle = Handle(had=[True, True, True, False], queue=[1, 3])  # 1: hash passed, blocks still being written
    engine, entry = _engine(handle)
    caplog.set_level(logging.INFO, "opening_engine")
    assert _states(engine) == [2, 1, 2, 1]
    assert _states(engine) == [2, 1, 2, 1] and not caplog.records, "held, silently, while it is written"
    handle.queue = [3]  # piece 1's last block written: libtorrent's piece_flushed took it out of the queue
    assert _states(engine) == [2, 2, 2, 1]
    (line,) = [r.getMessage() for r in caplog.records]
    assert re.fullmatch(rf"piece {KEY[:8]} 1: had \d+ ms before it was written; held until then \(1 on this copy\)",
                        line), line
    assert entry.unwritten == {} and entry.unwritten_waits == 1
    assert _states(engine) == [2, 2, 2, 1] and len(caplog.records) == 1, "one line per piece that had to wait"


def test_a_queued_piece_that_is_not_had_logs_nothing_when_it_leaves(
        caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """A piece whose hash failed leaves the queue not had: no wait to count, and it reads missing again."""
    monkeypatch.delenv("CLEARSTREAM_ENGINE_SERVE_UNWRITTEN", raising=False)
    handle = Handle(had=[False, True], queue=[0, 1])
    engine, entry = _engine(handle)
    caplog.set_level(logging.INFO, "opening_engine")
    assert _states(engine) == [1, 1]
    handle.had[1], handle.queue = False, []  # piece 1 failed its hash after all
    assert _states(engine) == [0, 0] and entry.unwritten_waits == 0 and not caplog.records


def test_the_off_switch_serves_a_hashed_piece_at_once(
        caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLEARSTREAM_ENGINE_SERVE_UNWRITTEN", "1")
    engine, entry = _engine(Handle(had=[True, True, False], queue=[1, 2]))
    caplog.set_level(logging.INFO, "opening_engine")
    assert _states(engine) == [2, 2, 1] and entry.unwritten == {} and not caplog.records
    from opening_engine.engine import Engine

    reads = entry.handle.queue_reads
    assert Engine._not_whole(engine, entry, entry.handle, KEY) == set()
    assert entry.handle.queue_reads == reads  # the switch is read before the queue (#916 R1)
    assert not Engine._watch_written(engine, entry, entry.handle, entry.handle.status())


def test_the_tick_stops_reading_the_queue_once_a_copy_is_finished_with_nothing_queued() -> None:
    """#916 R1: a finished copy with only some files picked never turns seed; its tick read the queue forever."""
    from opening_engine.engine import Engine

    handle = Handle(had=[True, True, False, False], queue=[1])
    handle.prios, handle.finished = [4, 0], True  # the second file not picked: finished, not a seed
    engine, entry = _engine(handle)
    assert Engine._watch_written(engine, entry, handle, handle.status())
    assert _states(engine) == [2, 1, 0, 0]  # its last piece still on the way to the disk: keep looking
    assert Engine._watch_written(engine, entry, handle, handle.status())
    handle.queue = []
    assert _states(engine) == [2, 2, 0, 0]
    assert not Engine._watch_written(engine, entry, handle, handle.status())
    handle.finished = False  # a priority raised: downloading again, looked at again
    assert Engine._watch_written(engine, entry, handle, handle.status())


def test_a_queued_piece_counted_in_the_bytes_before_it_is_had_keeps_the_torrent_from_reading_done(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The exposure probe's wrong read at progress 1 (docs/OPENING-ENGINE.md): libtorrent's ``total_wanted_done``
    took piece 3 in while its had bit was still unset and it was still in the download queue, so ``info`` read 1.0
    and Gate read the finished file from disk two blocks short. Done needs every wanted piece had and out of the
    queue."""
    from opening_engine.engine import Engine

    monkeypatch.delenv("CLEARSTREAM_ENGINE_SERVE_UNWRITTEN", raising=False)
    handle = Handle(had=[True, True, True, False], queue=[3])
    handle.passed = {3}  # hash passed: counted in the bytes, not had yet, its blocks still on their way
    engine, entry = _engine(handle)
    info = Engine.info(engine, KEY, entry)
    assert info["progress"] < 1 and info["amount_left"] == 1 and info["state"] == "stalledDL"
    assert [f["progress"] for f in Engine.files(engine, KEY)] == [1.0, (2 * PIECE - 1) / (2 * PIECE)]
    handle.piece_prios[3] = 0  # a piece nobody wants any more never holds a finished film one byte short
    assert Engine.info(engine, KEY, entry)["progress"] == 1.0
    handle.piece_prios.clear()
    handle.had[3], handle.queue, handle.passed = True, [], set()  # written, had, out of the queue
    info = Engine.info(engine, KEY, entry)
    assert info["progress"] == 1.0 and info["state"] == "stalledUP"
    assert [f["progress"] for f in Engine.files(engine, KEY)] == [1.0, 1.0]
    handle.had[3], handle.queue, handle.passed = False, [3], {3}
    monkeypatch.setenv("CLEARSTREAM_ENGINE_SERVE_UNWRITTEN", "1")  # the off switch: as before the fix
    assert Engine.info(engine, KEY, entry)["progress"] == 1.0


def test_a_file_and_the_torrent_are_whole_only_once_every_piece_is_written(monkeypatch: pytest.MonkeyPatch) -> None:
    """Gate reads a finished torrent's file from disk without asking for pieces (app/partial.py ``_find``): progress
    1 must mean written. A file whose last piece is still being written is one byte short; the other is whole."""
    from opening_engine.engine import Engine

    monkeypatch.delenv("CLEARSTREAM_ENGINE_SERVE_UNWRITTEN", raising=False)
    handle = Handle(had=[True, True, True, True], queue=[3])
    engine, entry = _engine(handle)
    assert [f["progress"] for f in Engine.files(engine, KEY)] == [1.0, (2 * PIECE - 1) / (2 * PIECE)]
    info = Engine.info(engine, KEY, entry)
    assert info["progress"] < 1 and info["amount_left"] == 1 and info["state"] == "stalledDL"
    handle.queue = []
    assert [f["progress"] for f in Engine.files(engine, KEY)] == [1.0, 1.0]
    info = Engine.info(engine, KEY, entry)
    assert info["progress"] == 1.0 and info["state"] == "stalledUP"
    handle.queue = [3]
    monkeypatch.setenv("CLEARSTREAM_ENGINE_SERVE_UNWRITTEN", "1")
    assert [f["progress"] for f in Engine.files(engine, KEY)] == [1.0, 1.0]
    assert Engine.info(engine, KEY, entry)["progress"] == 1.0


def test_a_piece_whose_write_never_lands_is_never_had_and_says_so_once(
        caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """Disk full, a write error: the hashed piece's last block never lands, so it never leaves the queue. It stays
    downloading (never 2, so Gate never serves it), the file and the torrent are never whole, and one warning says
    why once it has waited UNWRITTEN_WARN. Then libtorrent takes the had back (``write_failed``) and, for a write
    error, puts the torrent in error: it reads ``error``, still never had."""
    from opening_engine import engine as eng

    monkeypatch.delenv("CLEARSTREAM_ENGINE_SERVE_UNWRITTEN", raising=False)
    handle = Handle(had=[True, True, True, True], queue=[1])
    engine, entry = _engine(handle)
    caplog.set_level(logging.INFO, "opening_engine")
    assert _states(engine) == [2, 1, 2, 2] and not caplog.records
    entry.unwritten[1] -= eng.UNWRITTEN_WARN  # it has waited that long, its write still not done
    for _ in range(3):
        assert _states(engine) == [2, 1, 2, 2]
    (warning,) = caplog.records
    assert warning.levelname == "WARNING" and re.fullmatch(
        rf"piece {KEY[:8]} 1: had but not written after \d+ s; still held as downloading", warning.getMessage())
    assert eng.Engine.info(engine, KEY, entry)["progress"] < 1
    assert eng.Engine.files(engine, KEY)[0]["progress"] < 1
    handle.had[1], handle.error = False, 5  # libtorrent: write_failed clears the hash pass; handle_disk_error
    assert _states(engine) == [2, 1, 2, 2]
    info = eng.Engine.info(engine, KEY, entry)
    assert info["state"] == "error" and info["progress"] < 1
    handle.queue = []  # the failed piece leaves the queue: missing again, never had, no "landed" line
    assert _states(engine) == [2, 0, 2, 2] and entry.unwritten_waits == 0 and len(caplog.records) == 1



@pytest.fixture
def lt_flushed(monkeypatch: pytest.MonkeyPatch) -> None:
    from opening_engine import engine as eng

    monkeypatch.delenv("CLEARSTREAM_ENGINE_SERVE_UNWRITTEN", raising=False)
    monkeypatch.setattr(eng.lt, "cache_flushed_alert", Flushed)


def _seed(handle: Handle) -> None:
    """The last piece's hash passed: every piece had, the torrent a seed, libtorrent's picker (and queue) gone."""
    handle.had = [True] * len(handle.had)
    handle.queue, handle.seeding = [], True


ROUND = r"pieces {k}: {n} had while seeding, proven written in \d+ ms: {h} by hash, {f} by flush; {c} released " \
        r"unproven after 5 s, {d} damaged"


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records]


def test_the_last_piece_is_held_at_the_seed_transition_until_its_bytes_hash_right(
        tmp_path: Path, caplog: pytest.LogCaptureFixture, lt_flushed: None) -> None:
    """Seeding, an empty queue, and the last piece's bytes not in the file yet: before this fix it read had (2) and
    the file whole. Held now, and read again only after a flush; released when the bytes hash right."""
    from opening_engine.engine import Engine

    handle = Handle(had=[True, True, True, False], queue=[3], root=tmp_path)
    handle.write(range(3))
    engine, entry = _engine(handle)
    caplog.set_level(logging.INFO, "opening_engine")
    assert _states(engine) == [2, 2, 2, 1]
    _seed(handle)
    handle.write([3], right=False)  # piece 3's last block is still on its way to the disk
    assert _states(engine) == [2, 2, 2, 1]
    assert Engine.info(engine, KEY, entry)["progress"] < 1
    assert [f["progress"] for f in Engine.files(engine, KEY)] == [1.0, (2 * PIECE - 1) / (2 * PIECE)]
    assert engine._wake.is_set(), "the hash thread has work"
    assert engine._hash_next() and _states(engine) == [2, 2, 2, 1], "zeros: not written yet"
    assert not engine._hash_next(), "a mismatch waits for a flush before it is read again"
    handle.write([3])
    Engine._pump(engine)  # the flush is asked at the end of the next alert batch...
    assert handle.flushes == 1 and _states(engine) == [2, 2, 2, 1]
    Engine._pump(engine)  # ...its alert pops in the one after: the piece is read again
    assert engine._hash_next() and _states(engine) == [2, 2, 2, 2]
    assert [f["progress"] for f in Engine.files(engine, KEY)] == [1.0, 1.0]
    assert Engine.info(engine, KEY, entry)["progress"] == 1.0
    (line,) = _lines(caplog)
    assert re.fullmatch(ROUND.format(k=KEY[:8], n=1, h=1, f=0, c=0, d=0), line), line


def test_bytes_already_written_at_the_transition_are_released_by_the_hash_at_once(
        tmp_path: Path, caplog: pytest.LogCaptureFixture, lt_flushed: None) -> None:
    handle = Handle(had=[True, True, True, False], queue=[3], root=tmp_path)
    handle.write(range(4))
    engine, _ = _engine(handle)
    caplog.set_level(logging.INFO, "opening_engine")
    assert _states(engine) == [2, 2, 2, 1]
    _seed(handle)
    assert _states(engine) == [2, 2, 2, 1]
    assert engine._hash_next() and _states(engine) == [2, 2, 2, 2] and handle.flushes == 0
    assert re.fullmatch(ROUND.format(k=KEY[:8], n=1, h=1, f=0, c=0, d=0), _lines(caplog)[0])


def test_a_flush_alert_from_before_the_look_proves_nothing_only_the_one_asked_after(
        tmp_path: Path, caplog: pytest.LogCaptureFixture, lt_flushed: None) -> None:
    """No hash to compute (v2-only): the flush alert decides. Alerts carry no time, so the engine drains first: an
    alert popped in the batch right after the look may have been posted before it and is ignored; the flush the
    engine asks for at the end of that batch is credited in the next."""
    from opening_engine.engine import Engine

    handle = Handle(had=[True, True, True, False], queue=[3], root=tmp_path, v1=False)
    engine, _ = _engine(handle)
    caplog.set_level(logging.INFO, "opening_engine")
    Engine._pump(engine)
    assert _states(engine) == [2, 2, 2, 1]
    handle.alerts.append(Flushed(handle))  # posted before the transition, not popped yet
    _seed(handle)
    assert _states(engine) == [2, 2, 2, 1]
    assert engine._hash_next() and _states(engine) == [2, 2, 2, 1], "no hash possible: waits for the flush"
    Engine._pump(engine)  # pops the stale alert, then asks for a flush
    assert handle.flushes == 1 and _states(engine) == [2, 2, 2, 1], "the stale alert released nothing"
    Engine._pump(engine)
    assert _states(engine) == [2, 2, 2, 2] and handle.flushes == 1
    (line,) = _lines(caplog)
    assert re.fullmatch(ROUND.format(k=KEY[:8], n=1, h=0, f=1, c=0, d=0), line), line


def test_a_piece_nothing_proves_is_released_after_five_seconds_with_one_line(
        tmp_path: Path, caplog: pytest.LogCaptureFixture, lt_flushed: None) -> None:
    """Never stuck: no hash, no flush alert. After WRITTEN_CAP it reads had as before the fix, and one line names
    the torrent, the piece and why."""
    from opening_engine import written

    handle = Handle(had=[True, True, True, False], queue=[3], root=tmp_path, v1=False)
    engine, entry = _engine(handle)
    caplog.set_level(logging.INFO, "opening_engine")
    assert _states(engine) == [2, 2, 2, 1]
    _seed(handle)
    assert _states(engine) == [2, 2, 2, 1]
    assert engine._hash_next()
    w = entry.written
    since, mark = w.pending[3]
    w.pending[3] = (since - written.WRITTEN_CAP, mark)  # it has waited that long, no flush alert came
    assert _states(engine) == [2, 2, 2, 2] and not w.pending
    cap, done = _lines(caplog)
    assert cap == f"pieces {KEY[:8]}: released after 5 s without proof they are written: 3 (no hash possible, " \
                  "no flush alert)"
    assert caplog.records[0].levelname == "WARNING"
    assert re.fullmatch(ROUND.format(k=KEY[:8], n=1, h=0, f=0, c=1, d=0), done), done


def test_twenty_pieces_unseen_at_once_are_hashed_one_at_a_time_the_readers_first(
        tmp_path: Path, caplog: pytest.LogCaptureFixture, lt_flushed: None) -> None:
    """A starved engine loop: twenty pieces went had between two looks, the torrent a seed by the second. All are
    held; the hash thread takes one per call, the one nearest ahead of the reader first, then in order. Looking
    (piece_states) never hashes."""
    from opening_engine import plan

    n = 24
    handle = Handle(had=[i < 4 for i in range(n)], queue=[], root=tmp_path)
    handle.write(range(n))
    engine, entry = _engine(handle)
    caplog.set_level(logging.INFO, "opening_engine")
    assert _states(engine) == [2] * 4 + [0] * 20
    _seed(handle)
    entry.windows[1] = plan.Focus(file=1, position=2 * PIECE)  # a reader in file 1 at piece 14
    for _ in range(2):
        assert _states(engine) == [2] * 4 + [1] * 20
    order = []
    while len(entry.written.pending):
        before = set(entry.written.pending)
        assert engine._hash_next()
        (done,) = before - set(entry.written.pending)
        order.append(done)
    assert order == list(range(14, 24)) + list(range(4, 14))
    assert not engine._hash_next() and _states(engine) == [2] * n
    assert re.fullmatch(ROUND.format(k=KEY[:8], n=20, h=20, f=0, c=0, d=0), _lines(caplog)[0])


def test_loaded_already_seeded_is_written_unless_this_run_downloaded(
        tmp_path: Path, caplog: pytest.LogCaptureFixture, lt_flushed: None) -> None:
    """A seed at the first look: written before this run if nothing came down in it; otherwise the transition was
    not seen, so every piece is proven."""
    handle = Handle(had=[True] * 4, queue=[], root=tmp_path, seeding=True, payload=0, v1=False)
    engine, _ = _engine(handle)
    assert _states(engine) == [2] * 4 and not engine._hash_next()
    handle = Handle(had=[True] * 4, queue=[], root=tmp_path, seeding=True, payload=PIECE)
    handle.write(range(4))
    engine, _ = _engine(handle)
    assert _states(engine) == [1] * 4
    for _ in range(4):
        assert engine._hash_next()
    assert _states(engine) == [2] * 4


def test_a_mismatch_after_a_flush_is_damage_released_as_had_with_its_own_line(
        tmp_path: Path, caplog: pytest.LogCaptureFixture, lt_flushed: None) -> None:
    from opening_engine.engine import Engine

    handle = Handle(had=[True, True, True, False], queue=[3], root=tmp_path)
    handle.write(range(3))
    engine, _ = _engine(handle)
    caplog.set_level(logging.INFO, "opening_engine")
    assert _states(engine) == [2, 2, 2, 1]
    _seed(handle)
    handle.write([3], right=False)
    assert _states(engine) == [2, 2, 2, 1] and engine._hash_next()
    Engine._pump(engine)
    Engine._pump(engine)
    assert engine._hash_next() and _states(engine) == [2, 2, 2, 2] and handle.flushes == 1
    damage, done = _lines(caplog)
    assert caplog.records[0].levelname == "WARNING" and damage == (
        f"piece {KEY[:8]} 3: does not match its hash after a flush; damage, not timing. Released as libtorrent has "
        "it; no recheck")
    assert re.fullmatch(ROUND.format(k=KEY[:8], n=1, h=0, f=0, c=0, d=1), done), done


def test_the_off_switch_serves_the_last_piece_at_the_seed_transition(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lt_flushed: None) -> None:
    handle = Handle(had=[True, True, True, False], queue=[3], root=tmp_path)
    engine, entry = _engine(handle)
    monkeypatch.setenv("CLEARSTREAM_ENGINE_SERVE_UNWRITTEN", "1")
    assert _states(engine) == [2, 2, 2, 1]
    _seed(handle)
    assert _states(engine) == [2, 2, 2, 2] and entry.written is None and not engine._hash_next()
