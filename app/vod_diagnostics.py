"""Bounded, identity-free native-VOD rejection events; no media or exception text is inspected."""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from app import transcode
from app.logging_setup import request_id_var

if TYPE_CHECKING:
    from app.vod import VodSession

log = logging.getLogger(__name__)
WINDOW_SECONDS = 60.0
MAX_KEYS = 128
MAX_EVENTS = 20


class Reason(Enum):
    FRAGMENT_TRUNCATED = "fragment_truncated"
    FRAGMENT_INVALID = "fragment_invalid"
    INIT_MISSING = "init_missing"
    TIMING_INVALID = "timing_invalid"
    FRAGMENT_LIMIT = "fragment_limit"
    MEDIA_EMPTY = "media_empty"
    ENCODER_FAILED = "encoder_failed"
    LOW_UNAVAILABLE = "low_unavailable"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class _Failure:
    reason: Reason
    init_bytes: int | None = None
    media_bytes: int | None = None


def unavailable(message: str, reason: Reason, *, init_bytes: int | None = None,
                media_bytes: int | None = None) -> transcode.TranscodeUnavailable:
    """Keep the exact exception class/message; metadata is private and never formats the exception."""
    exc = transcode.TranscodeUnavailable(message)
    exc._vod_failure = _Failure(reason, init_bytes, media_bytes)  # type: ignore[attr-defined]
    return exc


def sizes(exc: transcode.TranscodeUnavailable, init_bytes: int, media_bytes: int) -> None:
    failure = getattr(exc, "_vod_failure", None)
    reason = failure.reason if type(failure) is _Failure else Reason.UNKNOWN
    exc._vod_failure = _Failure(reason, init_bytes, media_bytes)  # type: ignore[attr-defined]


class _Limiter:
    """At most MAX_EVENTS in any WINDOW_SECONDS, with bounded duplicate keys even under churn.

    No counters or timers. Keys expire on the next rejection; idle storage stays bounded.
    Session IDs are private keys only. A lock covers check-and-record across concurrent callers.
    """

    def __init__(self) -> None:
        self._keys: OrderedDict[tuple[str, int, Reason], float] = OrderedDict()
        self._events: deque[float] = deque()
        self._lock = threading.Lock()

    def allow(self, session_id: str, index: int, reason: Reason) -> bool:
        with self._lock:
            now = time.monotonic()
            while self._keys and next(iter(self._keys.values())) <= now - WINDOW_SECONDS:
                self._keys.popitem(last=False)
            while self._events and self._events[0] <= now - WINDOW_SECONDS:
                self._events.popleft()
            key = (session_id, index, reason)
            if key in self._keys:
                return False
            self._keys[key] = now
            if len(self._keys) > MAX_KEYS:
                self._keys.popitem(last=False)
            if len(self._events) >= MAX_EVENTS:
                return False
            self._events.append(now)
            return True


_limiter = _Limiter()


def _number(value: object) -> int | None:
    return value if type(value) is int and -(2**63) <= value < 2**63 else None


def rejected(session: VodSession, index: int, kind: str, exc: transcode.TranscodeUnavailable) -> None:
    """Called only for terminal unavailable responses, after retries, on the requesting event loop.

    State describes the run at this boundary, not necessarily the run that originally failed.
    Absent byte counts mean unavailable without another read, not zero bytes.
    """
    failure = getattr(exc, "_vod_failure", None)
    if type(failure) is not _Failure or type(failure.reason) is not Reason:
        failure = _Failure(Reason.UNKNOWN)
    if not _limiter.allow(session.id, index, failure.reason):
        return
    run = session.run
    encoder = getattr(run.proc, "encoder", None) if run is not None else None
    # No arbitrary string/object reaches logging's default=str fallback.
    encoder = encoder if type(encoder) is str and encoder in {"copy", "cpu", "nvenc", "cuda"} else "unknown"
    fields = {
        "reason": failure.reason.value,
        "fragment": _number(index),
        "request_kind": "init" if kind == "init" else "media",
        "init_bytes": _number(failure.init_bytes),
        "media_bytes": _number(failure.media_bytes),
        "quality": transcode.quality(session.info),
        "encoder": encoder,
        "run_start": _number(run.start) if run is not None else None,
        "run_high": _number(run.high) if run is not None else None,
        "run_tidied": _number(run.tidied) if run is not None else None,
        "copy": bool(run.copy) if run is not None else bool(session.info.get("copy_video")),
        "returncode": _number(run.proc.returncode) if run is not None else None,
        "paused": bool(run.paused) if run is not None else None,
        "closed": bool(session.closed),
        "pending_count": len(session.pending),
    }
    # The shared formatter/filter normally inherits request correlation. This event has no identity fields.
    token = request_id_var.set("-")
    try:
        log.warning("native VOD rejection", extra=fields)
    finally:
        request_id_var.reset(token)
