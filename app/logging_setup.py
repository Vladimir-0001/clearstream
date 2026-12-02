"""Structured (JSON) logging with per-request correlation IDs."""

from __future__ import annotations

import atexit
import json
import logging
import logging.handlers
import queue
import sys
from contextvars import ContextVar
from datetime import datetime, timezone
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
_listener: logging.handlers.QueueListener | None = None


def configure_logging(level: str = "INFO", json_output: bool = True) -> None:
    """Log to stdout from a background thread. A synchronous write to stdout (Docker's json-file driver on a
    nearly full disk) blocked the event loop, and with it the whole site, for 8-33 s during disk stalls
    (live audit 2026-11-17)."""
    global _listener
    handler = _QueueHandler(_queue)
    handler.addFilter(RequestIdFilter())
    if json_output:
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s [%(request_id)s] %(name)s: %(message)s")
        )
    writer = logging.StreamHandler(sys.stdout)  # the record's message is the finished line
    if _listener is None:
        _listener = logging.handlers.QueueListener(_queue, writer)
        _listener.start()
    else:  # reconfigured (each create_app): one writer thread, pointed at the current stdout
        _listener.handlers = (writer,)
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    # Our middleware emits access logs with request IDs; silence the duplicate uvicorn ones.
    logging.getLogger("uvicorn.access").disabled = True
    logging.getLogger("httpx").setLevel(logging.WARNING)


def flush_logging(timeout: float = 2.0) -> bool:
    """Wait (at most ``timeout`` seconds) until every queued record is written. True when it was."""
    with _queue.all_tasks_done:
        return _queue.all_tasks_done.wait_for(lambda: not _queue.unfinished_tasks, timeout)


# The writer is a daemon thread: write what is queued before the interpreter exits.
atexit.register(flush_logging)
