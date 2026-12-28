"""Waiting for the last-seen write itself (Bugfinder #178).

A request waits for its last-seen write only ``security.SEEN_ANSWER_WAIT``, so on a loaded CPU it can answer before
the write lands or gives up. A test that reads ``last_seen_at`` or counts skipped writes waits for the write, never a
longer sleep."""

from __future__ import annotations

import threading
import time

from tests.helpers import PATIENT


def last_seen_writes_done(timeout: float = PATIENT) -> bool:
    """Waits for every last-seen write still running (``AuthService._write_seen`` runs each on a thread named
    "last-seen") to land or give up, and returns whether all have."""
    deadline = time.monotonic() + timeout
    for thread in [t for t in threading.enumerate() if t.name == "last-seen"]:
        thread.join(max(0.0, deadline - time.monotonic()))
    return not any(t.name == "last-seen" and t.is_alive() for t in threading.enumerate())
