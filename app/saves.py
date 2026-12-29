"""Resume points written behind the answer (day 22, docs/STREAMING.md "Day 22: server", item 2).

Production, 2026-11-25 16:25-16:36 UTC, during a family viewing: resume saves (``PUT /api/playback/{id}``, every 5 s
while a film plays) took 5.8-13.0 s, each inside a host-wide root-disk stall (the host's own services started then all
finished together). With WAL and ``synchronous=NORMAL`` a commit is a ``write()`` to the WAL, and in a stall the kernel
holds that write for seconds while its connection holds SQLite's write lock. Every other writer, the save included,
waits behind whichever write was under way, or is that write. The player sends its next save only after the last one
answers, so the NAS's point fell 8-13 s behind the screen, and a move to another screen then started that far back.

Now one thread per server writes the points. A save answers as soon as its point is written or after ANSWER_WAIT,
whichever comes first. A point not written yet is kept in memory, the newest per account and file (``pending``), so
``GET /api/playback/{id}`` reads it back on any screen, and it is written as soon as the disk lets it. A write that
found the database busy for its whole wait is tried again, until a newer point replaces it or KEEP_TRYING passes.
"""

from __future__ import annotations

import atexit
import contextlib
import json
import logging
import os
import stat
import threading
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

ANSWER_WAIT = 0.5  # seconds a save waits for its point to be written before it answers anyway
RETRY_AFTER = 1.0  # seconds before a write that found the database busy for its whole wait is tried again
KEEP_TRYING = 600.0  # seconds a point is tried for; then it is dropped with a warning (a playing app sends a newer one)
IDLE_EXIT = 5.0  # seconds the writer thread waits for work before it ends; the next save starts it again
EXIT_FLUSH = 5.0  # seconds the process waits at exit for points still being written (the journal keeps the rest)
JOURNAL_NAME = "saves.journal"  # day 24: under DATA_DIR (was CACHE_DIR); points answered but not yet written
JOURNAL_MODE = 0o600  # a line names the account and its session's hash, as the database does: no line goes elsewhere

Key = tuple[str, int]  # (account, media id)


def clock_offset() -> float:
    """The host's wall clock minus its monotonic one: it changes only when the wall clock steps (NTP, a VM's resume)
    or at a reboot (bugfinder #40 R2: a step back since a point was stamped is measured by it)."""
    return time.time() - time.monotonic()


# A change of the offset smaller than this is the two clocks' reads jittering, not a step: ignored, so points
# stamped together still tie (Day 41's one-stamp episodes, tests/test_d41_save_identity.py)
STEP = 0.05


def step_back(offset: float | None, now: float) -> float:
    """How far the wall clock stepped back since ``offset`` (today's is ``now``), as a negative number; 0 for none, a
    step forward, a reboot (a new monotonic clock: the offset jumps up) or no offset (from before bugfinder #40 R2)."""
    if offset is None or now - offset >= -STEP:
        return 0.0
    return now - offset


def on_today(stamp: float, offset: float | None, now: float | None = None) -> float:
    """``stamp``, taken with ``clock_offset()`` == ``offset``, on today's clock (``now`` is today's offset): a step
    back since is taken off (``step_back``)."""
    return stamp + step_back(offset, clock_offset() if now is None else now)


def sql_on_today(table: str, today: str) -> str:
    """``on_today`` in SQL for a ``user_playback`` row named ``table`` (``today``: the placeholder holding today's
    offset; a NULL ``clock_offset`` is as stamped)."""
    step = f"({today} - {table}.clock_offset)"
    return f"({table}.updated_at + CASE WHEN {step} < -{STEP!r} THEN {step} ELSE 0 END)"


@dataclass
class Point:
    """One save: the point it stores and the write that stores it (``write(conn)``)."""

    position: float
    duration: float
    updated_at: float
    write: Callable[[Any], None]
    queued: float = field(default_factory=time.monotonic)
    written: threading.Event = field(default_factory=threading.Event)
    error: BaseException | None = None  # set when the write failed for good
    journaled: bool = False  # day 23: in the journal, so a restart before its write doesn't lose it
    # Day 41 (docs/SECURITY.md "Day 41: a queued save belongs to one account's lifetime"): the account's generation
    # (users.generation, 0 for the administrator and accounts made before it). A later generation of the name always
    # stands over an earlier one's point, whatever its time; reads and waits see only their own generation's.
    generation: int = 0
    # Bugfinder #40 R2: the host's wall clock minus its monotonic one when ``updated_at`` was stamped
    # (``clock_offset``), in the journal too; None for a line from before it
    offset: float | None = None

    def stamp(self) -> float:
        """``updated_at`` on today's clock. Bugfinder #40 R2 (docs/STREAMING.md "December 23: a clock step back"): a
        step back of the host clock since stamping (the wall clock fell behind the monotonic one) is taken off, so a
        point held by the disk across a step keeps its place among the points stamped after it. A step forward, or a
        reboot (a new monotonic clock), changes nothing."""
        return on_today(self.updated_at, self.offset)

    def rank(self, now: float | None = None) -> tuple[int, float]:
        """(generation, stamp on today's clock). Bugfinder #40: against ``now``, a stamp still later than now (a line
        from before the offset, or a step across a reboot) has no rank: any point of its generation stamped since
        outranks it (else every save for that stretch was dropped as older)."""
        stamp = self.stamp()
        if now is not None and stamp > now:
            return (self.generation, float("-inf"))
        return (self.generation, stamp)

    def wait(self, timeout: float) -> bool:
        """Whether the point was written (or failed for good, ``error``) within ``timeout`` seconds."""
        return self.written.wait(timeout)

    def wait_kept(self, timeout: float) -> bool:
        """Whether, within ``timeout`` seconds, the point was written (or failed for good) or its late journal line
        landed (``journaled``, set by the append's own thread): either way a restart no longer loses it. CI 3850
        (docs/notes/saves/late-journal.md): a line just past ANSWER_WAIT held its save the whole SAVE_WAIT_MS, then
        a 503."""
        deadline = time.monotonic() + timeout
        while not self.journaled:
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            if self.written.wait(min(left, 0.05)):
                return True
        return True


class Saves:
    """The server's resume-point writer. ``on_written(account)`` runs after each point lands (Continue watching
    answers afresh); ``busy(exc)`` says whether a write's error is the database staying busy (it is tried again)."""

    def __init__(self, db: Any, on_written: Callable[[str], None], busy: Callable[[BaseException], bool],
                 journal: Path | None = None, rebuild: Callable[[dict[str, Any]], Point] | None = None,
                 retired: tuple[Path, ...] = ()) -> None:
        self.db, self.on_written, self.busy = db, on_written, busy
        self.journal, self.rebuild = journal, rebuild  # day 23: the journal file, and a record -> its Point again
        self.retired = retired  # day 24: journals of earlier releases, replayed once, then removed
        self._refused = False  # day 24: the journal's folder can't keep it JOURNAL_MODE (NTFS): nothing is journaled
        self._drop: list[Path] = []  # retired journals replay found: removed once their points are written
        self._cond = threading.Condition()
        self._queue: dict[Key, Point] = {}  # not yet taken by the writer, in arrival order
        self._newest: dict[Key, Point] = {}  # the newest point per key not written yet (queued or being written)
        self._thread: threading.Thread | None = None
        self._journal_dirty = False  # lines appended since the journal was last emptied
        self._appending = 0  # appends under way (a line may land): the journal isn't emptied meanwhile
        self._appended = 0  # appends begun, ever: an emptying that raced one leaves the journal dirty
        self._emptying = False  # an emptying thread is on its way
        self._disk = threading.Lock()  # the journal's disk work (an append, a truncate), one at a time, never ``_cond``
        _live.add(self)

    def submit(self, key: Key, point: Point, record: dict[str, Any] | None = None) -> Point:
        """Queue ``point`` for ``key``. A point not newer than one still waiting for that key changes nothing (as the
        write's own ``updated_at`` rule would) and is answered at once; a newer one replaces the waiting one.
        ``record``: the point as ``rebuild`` takes it, appended to the journal first (``Point.journaled``), for at
        most ANSWER_WAIT."""
        with self._cond:
            if self._older(key, point):
                return point
            job = None
            if record is not None and self.journal is not None and not self._refused:
                job = self._start_append(record)
        if job is not None:
            job["done"].wait(ANSWER_WAIT)
        with self._cond:
            if job is not None:
                if job["done"].is_set():
                    point.journaled = job["ok"]
                    self._appending -= 1  # (the point is queued under this same lock, before any emptying)
                else:
                    job["late"] = True  # its thread ends the append: a line that lands then is emptied later
                    job["point"] = point  # ... and marks the point journaled (``Point.wait_kept``)
            if not self._older(key, point):
                self._enqueue(key, point)
        return point

    def _older(self, key: Key, point: Point) -> bool:
        """(Under ``_cond``.) Whether ``point`` is older than the one waiting for ``key``: then answered at once."""
        newest = self._newest.get(key)
        now = time.time()  # bugfinder #40: a waiting point stamped later than now has no rank
        if newest is not None and point.rank(now) < newest.rank(now):
            point.written.set()
            return True
        return False

    def _enqueue(self, key: Key, point: Point) -> None:
        """(Under ``_cond``.) ``point`` becomes the one waiting for ``key``, and the writer runs."""
        replaced = self._queue.pop(key, None)
        if replaced is not None:
            replaced.written.set()  # never written: the newer point stands for it
        self._queue[key] = point
        self._newest[key] = point
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="clearstream-saves", daemon=True)
            self._thread.start()
        self._cond.notify()

    # Day 23 (docs/STREAMING.md "Day 23: server", the promise-5 gate): an answered point not yet written lived only in
    # memory, so a restart inside a stall longer than EXIT_FLUSH lost it (6.7-7.3 s of the film in the kit's gate).
    # Each point is now appended to a journal on CACHE_DIR (production: the second drive, off the root SSD, but the
    # one qBittorrent downloads to) before its save answers, read back at start-up (``replay``), and emptied once
    # nothing is waiting. No fsync: a process restart keeps the kernel's page cache, and a host crash also ends what
    # was playing. Day-23 review (SHOULD-3): the append runs on its own thread, outside ``_cond``, for at most
    # ANSWER_WAIT: heavy downloads can hold that drive's writes, which held every save, read-back and the writer.
    # Day 24 (docs/STREAMING.md "Day 24: the save journal in production"): they did (appends 1-30 s late, saves at the
    # 0.5 s cap), and that drive is NTFS (fuseblk), where chmod is a no-op: the journal was 0777. It now lives in
    # DATA_DIR with the database, and a file that won't keep JOURNAL_MODE gets no line (``_private``): the journal is
    # refused for the process, and each save waits for its database write instead (fail closed).

    def _start_append(self, record: dict[str, Any]) -> dict[str, Any]:
        """(Under ``_cond``.) ``record``'s append, begun on its own thread: ``done`` is set once it ended, ``ok``
        whether the line is in the journal."""
        job: dict[str, Any] = {"done": threading.Event(), "ok": False, "late": False}
        line = (json.dumps(record, separators=(",", ":")) + "\n").encode()
        self._appending += 1
        self._appended += 1
        self._journal_dirty = True  # a line may land from now on
        threading.Thread(target=self._append, args=(self.journal, line, job), name="clearstream-saves-journal",
                         daemon=True).start()
        return job

    def _append(self, journal: Path, line: bytes, job: dict[str, Any]) -> None:
        """``_start_append``'s thread: the disk's part outside ``_cond``."""
        refused = None
        try:
            with self._disk:
                journal.parent.mkdir(parents=True, exist_ok=True)
                flags = os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
                fd = os.open(journal, flags, JOURNAL_MODE)
                try:
                    refused = _private(fd)
                    if refused is None:
                        # ENOSPC can leave a prefix even without a restart. Separate it here, under
                        # _disk, so replay never needs free space to recover the preceding records.
                        size = os.fstat(fd).st_size
                        if size and os.pread(fd, 1, size - 1) != b"\n":
                            line = b"\n" + line
                        while line:
                            count = os.write(fd, line)
                            if not count:
                                raise OSError("journal write made no progress")
                            line = line[count:]
                finally:
                    os.close(fd)
            ok = refused is None
        except OSError as exc:
            log.warning("resume point not journaled", extra={"error": str(exc)})
            ok = False
        with self._cond:
            if refused is not None and not self._refused:
                self._refused = True
                log.warning("resume point journal refused: its folder can't keep it private; saves wait for the "
                            "database", extra={"journal": str(journal), "why": refused})
            job["ok"] = ok
            job["done"].set()
            if job["late"]:  # its save went on without it (the not-journaled path)
                if ok:
                    job["point"].journaled = True  # its save, still waiting for the database, answers now
                    log.info("resume point journaled after its save went on")
                self._appending -= 1
                self._empty_journal()

    def _can_empty(self) -> bool:
        """(Under ``_cond``.) Whether every line in the journal has been written or replaced: nothing is waiting."""
        return self.journal is not None and self._journal_dirty and not self._newest and not self._appending

    def _empty_journal(self) -> None:
        """(Under ``_cond``.) The journal emptied, when it can be, on its own thread: a truncate waits for the drive
        as an append does (review SHOULD-3)."""
        if self._can_empty() and not self._emptying:
            self._emptying = True
            threading.Thread(target=self._empty, name="clearstream-saves-journal", daemon=True).start()

    def _empty(self) -> None:
        """``_empty_journal``'s thread. Appends wait on ``_disk`` meanwhile, so none lands before the truncate."""
        with self._disk:
            with self._cond:
                self._emptying = False
                if not self._can_empty():
                    return
                appended = self._appended
                drop, self._drop = self._drop, []  # (nothing is appended to them, so no lock keeps them)
            try:
                fd = os.open(self.journal, os.O_WRONLY | os.O_NOFOLLOW)  # type: ignore[arg-type]
                try:
                    os.ftruncate(fd, 0)
                finally:
                    os.close(fd)
                emptied = True
            except FileNotFoundError:
                emptied = True
            except OSError as exc:
                log.warning("resume point journal not emptied", extra={"error": str(exc)})
                emptied = False
            with self._cond:
                if emptied and self._appended == appended:  # no append begun since the check
                    self._journal_dirty = False
        for path in drop:  # outside ``_disk``: on the downloads' drive an unlink can wait as an append did
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                log.warning("retired resume point journal not removed", extra={"error": str(exc)})
                with self._cond:
                    self._drop.append(path)  # tried again at the next emptying: a stale line replayed is a row back

    def replay(self) -> int:
        """Queue the journal's points again (start-up): the newest per account and file, each written as soon as the
        disk lets it and read back meanwhile (``pending``). How many. A line cut short by a crash is skipped.
        Day-23 review (NIT-1, NIT-2): the next append separates a cut line; only a plain file
        of this process's user is read (not a link), narrowed to JOURNAL_MODE.
        Day 24: the ``retired`` journals too (an earlier release's, answered before the deploy that moved it), each
        removed once nothing waits."""
        if self.journal is None or self.rebuild is None:
            return 0
        lines: list[bytes] = []
        for path in (self.journal, *self.retired):
            try:
                lines += self._read_journal(path).splitlines()
            except FileNotFoundError:
                continue
            except OSError as exc:
                log.warning("resume point journal unreadable", extra={"error": str(exc)})
                continue
            if path != self.journal:
                with self._cond:
                    self._drop.append(path)
        newest: dict[Key, tuple[dict[str, Any], Point]] = {}
        now = time.time()  # bugfinder #40: a line stamped later than now (before a clock step back) has no rank
        for line in lines:
            try:
                record = json.loads(line)
                point = self.rebuild(record)
                key = (str(record["key"][0]), int(record["key"][1]))
            except (ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError):
                continue
            if key not in newest or point.rank(now) >= newest[key][1].rank(now):
                newest[key] = (record, point)
        with self._cond:
            for key, (_record, point) in newest.items():
                waiting = self._newest.get(key)
                if waiting is None or point.rank(now) > waiting.rank(now):
                    point.journaled = True
                    self._enqueue(key, point)
            self._journal_dirty = self._journal_dirty or bool(lines) or bool(self._drop)
            self._empty_journal()  # (only when every line was unreadable, or a retired journal was empty)
        if newest:
            log.info("resume points replayed from the journal", extra={"points": len(newest)})
        return len(newest)

    @staticmethod
    def _read_journal(journal: Path) -> bytes:
        """``replay``'s read: the journal's bytes, even when the disk is full. OSError for a file it won't
        trust (a link, not a plain file, another user's)."""
        fd = os.open(journal, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
                raise OSError(f"not this server's journal (uid {st.st_uid})")
            if stat.S_IMODE(st.st_mode) != JOURNAL_MODE:
                # day 24: a retired journal on NTFS is read once and removed (appends check ``_private``)
                with contextlib.suppress(OSError):
                    os.fchmod(fd, JOURNAL_MODE)
            chunks = []
            while chunk := os.read(fd, 1 << 20):
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(fd)

    def pending_media(self) -> set[int]:
        """Files whose progress hasn't reached SQLite yet. Keep them out of a cleanup review."""
        with self._cond:
            return {mid for _, mid in self._newest}

    def pending(self, key: Key, generation: int | None = None) -> Point | None:
        """The newest point for ``key`` not written yet, or None. Day 41: with ``generation``, only that account
        generation's (another's is a removed account's of the same name: never this one's to read)."""
        with self._cond:
            point = self._newest.get(key)
        return point if point is None or generation is None or point.generation == generation else None

    def settle(self, key: Key, timeout: float, generation: int | None = None) -> bool:
        """Wait up to ``timeout`` seconds until no point for ``key`` is waiting (a change to the same row must follow
        the save it came after). Whether none is. Day 41: with ``generation``, only that generation's point counts
        (an earlier one's write commits nothing for this account: ``_write_point`` checks the generation)."""
        end = time.monotonic() + timeout
        with self._cond:
            while (waiting := self._newest.get(key)) is not None and (
                    generation is None or waiting.generation == generation):
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cond.wait(min(left, 0.05))
        return True

    def flush(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds for every waiting point to be written (process exit)."""
        end = time.monotonic() + timeout
        with self._cond:
            while self._newest:
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cond.wait(min(left, 0.05))
        return True

    def _run(self) -> None:
        while True:
            with self._cond:
                if not self._queue:
                    self._cond.wait(IDLE_EXIT)
                if not self._queue:
                    self._thread = None
                    return
                key = next(iter(self._queue))
                point = self._queue.pop(key)
            error = self._write(key, point)
            retry = error is not None and self.busy(error) and time.monotonic() - point.queued < KEEP_TRYING
            with self._cond:
                if retry and key not in self._queue:  # no newer point arrived meanwhile: this one is tried again
                    self._queue[key] = point
                else:
                    if self._newest.get(key) is point:
                        del self._newest[key]
                    if error is not None and not retry:
                        point.error = error
                        log.warning("resume point not saved: the database stayed busy" if self.busy(error)
                                    else "resume point not saved",
                                    extra={"error": str(error), "media_id": key[1],
                                           "waited_s": round(time.monotonic() - point.queued, 1)})
                    point.written.set()
                    self._empty_journal()
                self._cond.notify_all()
            if retry:
                time.sleep(RETRY_AFTER)

    def _write(self, key: Key, point: Point) -> BaseException | None:
        try:
            with self.db.connect() as conn:
                point.write(conn)
        except Exception as exc:  # noqa: BLE001 - logged, and given to the save if it is still waiting
            return exc
        took = time.monotonic() - point.queued
        if took > ANSWER_WAIT:
            log.info("resume point written after the save answered",
                     extra={"waited_s": round(took, 1), "media_id": key[1]})
        try:
            self.on_written(key[0])
        except Exception as exc:  # noqa: BLE001 - bookkeeping: the point is written
            log.warning("continue watching not refreshed after a save", extra={"error": str(exc)})
        return None


def _private(fd: int) -> str | None:
    """None when ``fd`` is a plain file of this process's user that keeps JOURNAL_MODE, else why not. Day 24: on NTFS
    or exFAT through FUSE (production's /cache, ``fuseblk``) chmod is a no-op, or refused, and every file stays 0777."""
    st = os.fstat(fd)
    if stat.S_IMODE(st.st_mode) != JOURNAL_MODE:
        try:
            os.fchmod(fd, JOURNAL_MODE)
        except OSError as exc:
            return f"chmod refused: {exc}"
        st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        return f"not this server's file (uid {st.st_uid})"
    if stat.S_IMODE(st.st_mode) != JOURNAL_MODE:
        return f"mode stays {stat.S_IMODE(st.st_mode):o} after chmod {JOURNAL_MODE:o}"
    return None


_live: weakref.WeakSet[Saves] = weakref.WeakSet()


@atexit.register
def _flush_at_exit() -> None:
    """Points still being written when the server stops get EXIT_FLUSH seconds (the writer thread is a daemon)."""
    for saves in list(_live):
        saves.flush(EXIT_FLUSH)
