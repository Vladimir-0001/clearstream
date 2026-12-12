"""Day 37 (docs/CI.md "Day 37: the leaked-transport guard"): name the test that leaves a subprocess transport open on
its closed event loop, and close it there.

Such a transport is freed later by garbage collection, in whichever test is running then. Its ``__del__`` calls
``loop.call_soon`` on the closed loop: pytest's unraisable "Event loop is closed", an error (pyproject's
filterwarnings) in a test that did nothing wrong (CI 5368: ``test_d15_security``'s ``[dropped]``, at setup). After
each test this closes every transport left so, without its loop, and writes one line per transport:
``LEAKED-TRANSPORT <nodeid> pid=<pid> cmd=<args>``, to stderr and to ``CS_LEAKED_TRANSPORTS`` (a file; CI's run.sh
sets it and prints it after pytest). The test is not failed (the lead, day 37): once a named leaker is fixed, this
can become a failure.

Every transport is tracked from its ``__init__`` in a WeakSet, so the check costs nothing when none is open."""
from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import weakref
from asyncio import base_subprocess
from typing import Any

_open: weakref.WeakSet[Any] = weakref.WeakSet()
_real_init = base_subprocess.BaseSubprocessTransport.__init__


def _tracked_init(self: Any, *args: Any, **kwargs: Any) -> None:
    _open.add(self)  # first: an __init__ that raises can still leave the transport (its child) behind
    _real_init(self, *args, **kwargs)


def install() -> None:
    base_subprocess.BaseSubprocessTransport.__init__ = _tracked_init  # type: ignore[method-assign]


def _close_without_loop(transport: Any) -> None:
    """``close()`` without the loop (it is closed): the pipes' files closed, the child killed if it still runs, and
    ``_closed`` set, so ``__del__`` does nothing later."""
    transport._closed = True
    for proto in (getattr(transport, "_pipes", None) or {}).values():
        pipe = getattr(proto, "pipe", None)
        raw = getattr(pipe, "_pipe", None)
        if raw is not None:
            with contextlib.suppress(OSError):
                raw.close()
            pipe._pipe = None  # its __del__ then has nothing to close
    proc = getattr(transport, "_proc", None)
    if proc is not None and proc.poll() is None:
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):  # best effort: its line names it either way
            proc.kill()
            proc.wait(timeout=5)


def leaked(nodeid: str) -> list[str]:
    """Close every tracked transport left open on a closed loop; one LEAKED-TRANSPORT line each."""
    lines = []
    for transport in list(_open):
        loop = getattr(transport, "_loop", None)
        if getattr(transport, "_closed", True) or loop is None or not loop.is_closed():
            continue
        proc = getattr(transport, "_proc", None)
        args = getattr(proc, "args", "?")
        cmd = " ".join(map(str, args)) if isinstance(args, list | tuple) else str(args)
        _close_without_loop(transport)
        _open.discard(transport)
        lines.append(f"LEAKED-TRANSPORT {nodeid} pid={getattr(proc, 'pid', '?')} cmd={cmd[:200]}")
    return lines


def report(nodeid: str) -> list[str]:
    lines = leaked(nodeid)
    if lines:
        print("\n" + "\n".join(lines), file=sys.__stderr__, flush=True)
        path = os.environ.get("CS_LEAKED_TRANSPORTS")
        if path:
            # The record must never fail the test it names (#546 review): a full disk or a gone folder loses only
            # the file's copy; the stderr lines above stay.
            with contextlib.suppress(OSError), open(path, "a", encoding="utf-8") as out:
                out.write("".join(line + "\n" for line in lines))
    return lines
