"""Structured (JSON) logging with per-request correlation IDs."""

from __future__ import annotations

import atexit
import contextlib
import json
import logging
import logging.handlers
import os
import queue
import re
import sys
import threading
import time
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app import legalhold

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")

_RESERVED = set(vars(logging.makeLogRecord({})).keys()) | {"message", "asctime"}


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "request_id": getattr(record, "request_id", "-"),
        }
        for key, value in record.__dict__.items():
            if key not in _RESERVED and key not in payload and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


QUEUE_LIMIT = 10_000  # records waiting for stdout; beyond this a stalled log write drops them instead


class _QueueHandler(logging.handlers.QueueHandler):
    """Formats in the caller (request IDs live in its context), then hands the line to the writer thread.
    Never blocks: when stdout has been stalled long enough to fill the queue, records are dropped."""

    dropped = 0

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        record = super().prepare(record)
        record.stack_info = None  # already part of the formatted line
        return record

    def enqueue(self, record: logging.LogRecord) -> None:
        try:
            self.queue.put_nowait(record)
        except queue.Full:
            _QueueHandler.dropped += 1


_queue: queue.Queue[logging.LogRecord] = queue.Queue(QUEUE_LIMIT)
_file_queue: queue.Queue[logging.LogRecord] = queue.Queue(QUEUE_LIMIT)  # its own: a stalled disk never holds stdout
_listener: logging.handlers.QueueListener | None = None
_file_listener: logging.handlers.QueueListener | None = None
_file_handler: logging.handlers.RotatingFileHandler | None = None
_file_tap: logging.Handler | None = None
_uvicorn_tap: logging.Handler | None = None
_file_note: str | None = None  # why the log file is off ("PermissionError"), None when it is on or switched off

LOG_FILE_NAME = "app.log"
FILE_KEEP_DAYS = 7
# Cycle 32, PT-98: signed-out access lines the file takes in a UTC minute, in total (see ``_FileHandler``). The
# arithmetic is in docs/OPERATIONS.md "Persisted logs: the signed-out cap": 40 a minute is 2.9x production's busiest
# minute (14) and 25x its average (1.6), and at ~250 B a line at most 14 MB a day, so 7 days of nothing but a flood
# is ~100 MB of the file set's 200 MB and the signed-in lines, warnings and errors keep the rest.
SIGNED_OUT_LINES_PER_MINUTE = 40
# Round 2: an access line whose sign-in is *unknown* (``signed_in`` None: a bearer or cookie the server hasn't seen
# lately and didn't refuse, which a junk ``Authorization: Bearer x`` on a 404, a static file or /healthz also
# produces) can't be told from a family member's, so it is not part of the 40 (a flooder would pick it to dodge the
# cap) but has a small budget of its own: 10 a minute, so the file's worst case is 50 such access lines a minute.
# Production's last 3000 lines held 1 unknown line (and 1,244 signed-in, 221 signed-out): 10 is ample.
UNVERIFIED_LINES_PER_MINUTE = 10

# Day 32 round 2 (the desk's privacy review of #434): the persisted file is a longer-lived copy than ``docker logs``
# (which ends at a deploy), and an access line carries the client's address, so a path in it would make the file a
# per-device viewing history that an administrator's Forget can't erase. Only the file's copy is scrubbed; stdout is
# as it was. docs/SECURITY.md "Day 32: the persisted log".
PERSISTED_DROPPED_KEYS = frozenset({
    "path", "file", "name", "title", "identity", "username", "user", "account", "hash", "info_hash", "session", "sid",
    "query", "q",
    # Day 32 (the desk's re-check): a line logged inside a request shares its request_id with the access line (the
    # client address), so a media id there joins to a viewing history; ffmpeg's stderr often names its input file.
    "media_id", "media", "media_ids", "stderr",
    # Still in cinemas only (docs/GET-AND-PLAY.md "Counted, never named"): the films the rule fired for are what the
    # household searched; stdout keeps the id for `docker logs`, the file never does. The free films' lines lose it too.
    "film"})
_ID_RUN = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{24,}(?![0-9A-Za-z])")  # an info hash, an HLS session id, a token
_NOT_SCRUBBED = frozenset({"ts", "level", "logger", "request_id"})


def _scrub_text(value: Any) -> Any:
    return _ID_RUN.sub("{id}", value) if isinstance(value, str) else value


class PersistedFormatter(JsonFormatter):
    """JsonFormatter for the persisted file: an access line's raw ``path`` becomes its route template (``route``, set by
    the access middleware as ``_route``), the keys that name a person, a title or a download are left out, and any run
    of 24+ hex characters (an info hash, a session id) in a text field becomes ``{id}``."""

    def format(self, record: logging.LogRecord) -> str:
        payload = json.loads(super().format(record))
        route = getattr(record, "_route", None)
        for key in PERSISTED_DROPPED_KEYS:
            payload.pop(key, None)
        if route:
            payload["route"] = route
        for key, value in payload.items():
            if key not in _NOT_SCRUBBED:
                payload[key] = _scrub_text(value)
        return json.dumps(payload, default=str)


class _NotUvicornError(logging.Filter):
    """uvicorn.error reaches the file through its own tap; where it also propagates to the root (a test, not uvicorn's
    own logging setup) the root's copy must not write it twice."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not record.name.startswith("uvicorn.error")


class _FileQueueHandler(_QueueHandler):
    """The file's own bounded queue: when the data disk stalls it drops its lines and stdout never notices."""

    dropped = 0

    def enqueue(self, record: logging.LogRecord) -> None:
        try:
            self.queue.put_nowait(record)
        except queue.Full:
            _FileQueueHandler.dropped += 1


class _FileHandler(logging.handlers.RotatingFileHandler):
    """The persisted copy of the log (day 32): finished lines in a file that outlives the container (``docker logs``
    ends at a deploy; this is on a volume). Created 0600. It rotates when the UTC day changes (the age cap: files
    whose last line is older than ``keep_days`` are deleted) and, as a backstop, at ``maxBytes``. A failed write (a full
    disk) drops the line quietly, never one traceback per line, and never reaches the request that logged it: the
    file's own writer thread alone calls it."""

    failed = 0
    keep_days = FILE_KEEP_DAYS

    def __init__(self, *args: Any, keep_days: int = FILE_KEEP_DAYS,
                 signed_out_per_minute: int = SIGNED_OUT_LINES_PER_MINUTE,
                 unverified_per_minute: int = UNVERIFIED_LINES_PER_MINUTE, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.keep_days = keep_days
        self.signed_out_per_minute = signed_out_per_minute
        self.unverified_per_minute = unverified_per_minute
        self._minute = -1  # the UTC minute the counts below are for (``record.created`` // 60)
        self._signed_out = 0  # signed-out access lines written in it
        self._dropped = 0  # signed-out access lines it did not write
        self._unverified = 0  # unknown-sign-in access lines written in it
        self._dropped_unverified = 0  # and not written
        self._next_day = None
        try:  # a file left by an earlier day starts a new one at its first line
            st = os.stat(self.baseFilename)
            self._day = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).date() if st.st_size else None
        except OSError:
            self._day = None
        self.prune()

    def _open(self):  # 0600 from the first byte, not after a umask
        fd = os.open(self.baseFilename, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        return os.fdopen(fd, self.mode, encoding=self.encoding, errors=self.errors)

    def shouldRollover(self, record: logging.LogRecord) -> bool:
        day = datetime.fromtimestamp(record.created, tz=timezone.utc).date()
        if self._day is not None and day != self._day:
            self._next_day = day
            return True
        self._day = day
        return super().shouldRollover(record)

    def doRollover(self) -> None:
        if legalhold.active():  # docs/SECURITY.md "Legal hold mode": rename only, no backups-count deletion
            self._rollover_keeping_all()
        else:
            super().doRollover()
        self._day = self._next_day or datetime.now(timezone.utc).date()
        self._next_day = None
        self.prune()

    def _rollover_keeping_all(self) -> None:
        """``RotatingFileHandler.doRollover`` without its limit: every ``.N`` moves up one (highest first), then the
        live file becomes ``.1``. Nothing is removed or overwritten, however many files there are."""
        if self.stream:
            self.stream.close()
            self.stream = None  # type: ignore[assignment]
        base = Path(self.baseFilename)
        numbers = sorted((int(p.suffix[1:]) for p in base.parent.glob(base.name + ".*") if p.suffix[1:].isdigit()),
                         reverse=True)
        for n in numbers:
            with contextlib.suppress(OSError):
                os.rename(f"{base}.{n}", f"{base}.{n + 1}")  # highest first: the target is always free
        if base.exists():
            with contextlib.suppress(OSError):
                os.rename(base, f"{base}.1")
        if not self.delay:
            self.stream = self._open()

    def prune(self, now: float | None = None) -> None:
        """Delete rotated files whose last line is more than ``keep_days`` days old (never under the legal hold)."""
        if legalhold.active():
            return
        cutoff = (time.time() if now is None else now) - self.keep_days * 86400
        base = Path(self.baseFilename)
        for old in base.parent.glob(base.name + ".*"):
            if old.suffix[1:].isdigit():
                try:
                    if old.stat().st_mtime < cutoff:
                        old.unlink()
                except OSError:
                    pass

    def handleError(self, record: logging.LogRecord) -> None:
        _FileHandler.failed += 1

    # Cycle 32, PT-98 (docs/SECURITY.md "Day 32 cycle 32"): one signed-out address wrote ~74 KB a minute (the
    # per-address fold's 300 lines), so a few addresses (an IPv6 /64 each) rolled the 7 days' files away. Signed-out
    # access lines are now capped for the whole file, not per address: SIGNED_OUT_LINES_PER_MINUTE a UTC minute in
    # total, the rest replaced by one "signed-out lines dropped: K" line when the minute ends. This runs on the file's
    # writer thread alone (``handle``), so it needs no lock; stdout never passes through here.
    @staticmethod
    def _capped(record: logging.LogRecord) -> str | None:
        """Which cap an access line (INFO, ``clearstream.access``) counts against: ``"out"`` for a client with no known
        sign-in (a "request" line whose ``signed_in`` is False, or a "requests repeated" line of a key with no sign-in
        (``signin`` empty) whose overflow split, when it has one, counts no signed-in request), ``"unverified"`` for a
        "request" line whose ``signed_in`` is None (a credential not seen lately: it could be the family's), else
        None: warnings and errors, every other logger and every signed-in line are never capped."""
        if record.name != "clearstream.access" or record.levelno >= logging.WARNING:
            return None
        signed_in = getattr(record, "signed_in", None)
        if hasattr(record, "repeats"):  # a fold line; the overflow line's ``signed_in`` is a count, not a flag
            counted = isinstance(signed_in, int) and not isinstance(signed_in, bool) and signed_in > 0
            return "out" if not getattr(record, "signin", "") and not counted else None
        if signed_in is False:
            return "out"
        return "unverified" if signed_in is None and hasattr(record, "status") else None

    def _minute_summary(self, end: float) -> None:
        if self._dropped or self._dropped_unverified:
            total = self._dropped + self._dropped_unverified
            summary = logging.makeLogRecord({
                "name": "clearstream.logging", "levelno": logging.INFO, "levelname": "INFO", "created": end,
                "msg": json.dumps({"ts": datetime.fromtimestamp(end, tz=timezone.utc).isoformat(), "level": "INFO",
                                   "logger": "clearstream.logging", "msg": f"signed-out lines dropped: {total}",
                                   "request_id": "-", "dropped": total, "dropped_unverified": self._dropped_unverified,
                                   "window_s": 60, "cap": self.signed_out_per_minute,
                                   "cap_unverified": self.unverified_per_minute})})
            super().handle(summary)
        self._dropped = self._dropped_unverified = 0

    def handle(self, record: logging.LogRecord) -> bool:
        minute = int(record.created // 60)
        if minute > self._minute:  # a later minute (a record out of order never moves it back)
            self._minute_summary((self._minute + 1) * 60 - 0.001)
            self._minute, self._signed_out, self._unverified = minute, 0, 0
        kind = self._capped(record)
        if kind == "out":
            if self._signed_out >= self.signed_out_per_minute:
                self._dropped += 1
                return False
            self._signed_out += 1
        elif kind == "unverified":
            if self._unverified >= self.unverified_per_minute:
                self._dropped_unverified += 1
                return False
            self._unverified += 1
        return super().handle(record)

    def close(self) -> None:
        with contextlib.suppress(Exception):  # the count of a minute that never ended is still said
            self._minute_summary(max(time.time(), (self._minute + 1) * 60 - 0.001))
        super().close()


def _open_log_file(path: Path, max_bytes: int, backups: int, keep_days: int) -> _FileHandler | None:
    """The rotating file handler for ``path``, or None (one WARNING line on stdout, and ``log_file_note`` for the
    administrator's status) when the folder or the file can't be written. Its folder is made 0700, also when it
    already existed (a custom CLEARSTREAM_LOG_DIR too)."""
    global _file_note
    try:
        folder = path.parent
        folder.mkdir(parents=True, exist_ok=True)
        try:
            folder.chmod(0o700)  # also an existing folder (a custom CLEARSTREAM_LOG_DIR): it holds client addresses
        except OSError as exc:  # a folder we can write but don't own (group-writable, CIFS, NFS): log on, say it once
            print(
                json.dumps({"level": "WARNING", "logger": "clearstream.logging", "msg": "log folder not made private",
                            "error": type(exc).__name__, "errno": exc.errno}),
                file=sys.stdout, flush=True)
        handler = _FileHandler(path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8", delay=False,
                               keep_days=keep_days)
        path.chmod(0o600)
        _file_note = None
        return handler
    except OSError as exc:
        _file_note = type(exc).__name__
        print(  # the logger isn't up yet, and the site must start without its log file
            json.dumps({"level": "WARNING", "logger": "clearstream.logging", "msg": "log file off",
                        "error": type(exc).__name__, "errno": exc.errno}),
            file=sys.stdout, flush=True)
        return None


def log_file_note() -> str | None:
    """Why the log file is off (an error class such as ``PermissionError``); None when it is on or switched off."""
    return _file_note


class ErrorTally(logging.Handler):
    """Day 39 (docs/OPERATIONS.md "Report a problem"): counts of the server's recent warnings and errors, for the
    administrator's problem report. Each kind is the logger's module name, the level, the code line that logged it and
    the exception's class name; never a message, an argument, a path, a name or a title. At most ``limit`` kinds are
    kept (the least recently seen goes first), so it never grows."""

    def __init__(self, limit: int = 40) -> None:
        super().__init__(logging.WARNING)
        self.limit = limit
        self._kinds: dict[tuple[str, str, str, str], list[float]] = {}
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        exc = record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else ""
        key = (record.name, record.levelname, f"{record.module}:{record.lineno}", exc)
        with self._lock:
            seen = self._kinds.pop(key, [0, 0.0])
            seen[0] += 1
            seen[1] = record.created
            self._kinds[key] = seen
            while len(self._kinds) > self.limit:
                self._kinds.pop(next(iter(self._kinds)))

    def recent(self, window: float = 24 * 3600) -> list[dict[str, Any]]:
        """The kinds seen in the last ``window`` seconds, newest first."""
        since = time.time() - window
        with self._lock:
            kinds = [(k, list(v)) for k, v in self._kinds.items() if v[1] >= since]
        return [{"logger": k[0], "level": k[1], "where": k[2], "error": k[3] or None, "count": int(v[0]),
                 "last_seen": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(v[1]))}
                for k, v in sorted(kinds, key=lambda kv: -kv[1][1])]


error_tally = ErrorTally()


def configure_logging(level: str = "INFO", json_output: bool = True, *, log_file: Path | None = None,
                      file_max_bytes: int = 25 * 1024 * 1024, file_backups: int = 7,
                      file_keep_days: int = FILE_KEEP_DAYS) -> None:
    """Log to stdout from a background thread. A synchronous write to stdout (Docker's json-file driver on a
    nearly full disk) blocked the event loop, and with it the whole site, for 8-33 s during disk stalls
    (live audit 2026-11-17). With ``log_file`` a scrubbed copy (``PersistedFormatter``) also goes to a rotated file
    (``_FileHandler``) through its own bounded queue and writer thread: a new file each UTC day, ``file_keep_days`` days
    kept, and at most ``file_max_bytes`` x (``file_backups`` + 1) on disk."""
    global _listener, _file_listener, _file_handler, _file_tap, _uvicorn_tap, _file_note
    handler = _QueueHandler(_queue)
    handler.addFilter(RequestIdFilter())
    if json_output:
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s [%(request_id)s] %(name)s: %(message)s")
        )
    writer = logging.StreamHandler(sys.stdout)  # the record's message is the finished line
    old_file, _file_handler = _file_handler, None
    _file_note = None
    if log_file is not None:
        _file_handler = _open_log_file(log_file, file_max_bytes, file_backups, file_keep_days)
    if _listener is None:
        _listener = logging.handlers.QueueListener(_queue, writer)
        _listener.start()
    else:  # reconfigured (each create_app): one writer thread, pointed at the current stdout
        _listener.handlers = (writer,)
    if _file_handler is not None:
        if _file_listener is None:
            _file_listener = logging.handlers.QueueListener(_file_queue, _file_handler)
            _file_listener.start()
        else:
            _file_listener.handlers = (_file_handler,)
    elif _file_listener is not None:
        _file_listener.handlers = ()
    if old_file is not None:
        old_file.close()
    root = logging.getLogger()
    if _file_tap is not None:
        root.removeHandler(_file_tap)
        _file_tap = None
    # uvicorn's own errors (an unhandled exception's traceback) print as plain text on its stderr handler; the file
    # keeps them too, as JSON lines through the file's queue.
    uvicorn_errors = logging.getLogger("uvicorn.error")
    if _uvicorn_tap is not None:
        uvicorn_errors.removeHandler(_uvicorn_tap)
        _uvicorn_tap = None
    handlers: list[logging.Handler] = [handler]
    if _file_handler is not None:
        _file_tap = _FileQueueHandler(_file_queue)
        _file_tap.addFilter(RequestIdFilter())
        _file_tap.addFilter(_NotUvicornError())
        _file_tap.setFormatter(PersistedFormatter())
        handlers.append(_file_tap)
        _uvicorn_tap = _FileQueueHandler(_file_queue)
        _uvicorn_tap.setFormatter(PersistedFormatter())
        uvicorn_errors.addHandler(_uvicorn_tap)
    handlers.append(error_tally)  # day 39: the problem report's counts of recent error kinds
    root.handlers[:] = handlers
    root.setLevel(level.upper())
    # Our middleware emits access logs with request IDs; silence the duplicate uvicorn ones.
    logging.getLogger("uvicorn.access").disabled = True
    logging.getLogger("httpx").setLevel(logging.WARNING)


def flush_logging(timeout: float = 2.0) -> bool:
    """Wait (at most ``timeout`` seconds) until every queued record is written. True when it was."""
    deadline = time.monotonic() + timeout
    for q in (_queue, _file_queue):
        with q.all_tasks_done:
            if not q.all_tasks_done.wait_for(lambda q=q: not q.unfinished_tasks, max(0.0, deadline - time.monotonic())):
                return False
    return True


# The writer is a daemon thread: write what is queued before the interpreter exits.
atexit.register(flush_logging)
