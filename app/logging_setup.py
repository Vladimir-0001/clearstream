"""Structured (JSON) logging with per-request correlation IDs."""

from __future__ import annotations

import atexit
import json
import logging
import logging.handlers
import os
import queue
import re
import sys
import time
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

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

# Day 32 round 2 (the desk's privacy review of #434): the persisted file is a longer-lived copy than ``docker logs``
# (which ends at a deploy), and an access line carries the client's address, so a path in it would make the file a
# per-device viewing history that an administrator's Forget can't erase. Only the file's copy is scrubbed; stdout is
# as it was. docs/SECURITY.md "Day 32: the persisted log".
PERSISTED_DROPPED_KEYS = frozenset({
    "path", "file", "name", "title", "identity", "username", "user", "account", "hash", "info_hash", "session", "sid",
    "query", "q",
    # Day 32 (the desk's re-check): a line logged inside a request shares its request_id with the access line (the
    # client address), so a media id there joins to a viewing history; ffmpeg's stderr often names its input file.
    "media_id", "media", "media_ids", "stderr"})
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

    def __init__(self, *args: Any, keep_days: int = FILE_KEEP_DAYS, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.keep_days = keep_days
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
        super().doRollover()
        self._day = self._next_day or datetime.now(timezone.utc).date()
        self._next_day = None
        self.prune()

    def prune(self, now: float | None = None) -> None:
        """Delete rotated files whose last line is more than ``keep_days`` days old."""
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
