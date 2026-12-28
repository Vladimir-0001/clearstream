"""Day 7, stall team (docs/PERFORMANCE.md "Day 7: sign-in during a disk stall").

1. A sign-in during a disk stall answers honestly. The root SSD stalls writes for up to 29 s; whoever holds SQLite's
   write lock then holds it for the stall, and a sign-in that waited the full 20 s for it answered 500 ("database is
   locked", reproduced on cue with the sandbox's disk-stall shim). Now the session write waits
   ``security.SESSION_WRITE_WAIT_MS`` (27 s), and past that the sign-in answers 503 with ``Retry-After`` and words
   that say what is happening, with nothing written and the old session untouched.
2. ``subtitles._convert`` left a killed child's stdout paused with its buffer full (the size cap): the pipe never
   saw its end, so its transport outlived the event loop, holding the pipe's file descriptor, and its ``__del__``
   raised "Event loop is closed" in whichever later test collected it.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import logging
import os
import re
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import security, subtitles, transcode
from app.routers import auth as auth_router
from tests.conftest import ADMIN_PASSWORD, login

ADMIN = {"username": "admin", "password": ADMIN_PASSWORD}
REPO = Path(__file__).resolve().parents[1]


def hold_write_lock(client: TestClient, seconds: float) -> threading.Thread:
    """Another writer holds the write lock for ``seconds``, as one stuck on the stalled disk does."""
    path = client.app.state.cs.db.path
    taken = threading.Event()

    def run() -> None:
        conn = sqlite3.connect(path, isolation_level=None, timeout=5)
        try:
            conn.execute("BEGIN IMMEDIATE")
            taken.set()
            time.sleep(seconds)
            conn.execute("COMMIT")
        finally:
            conn.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert taken.wait(5)
    return thread


def sessions(client: TestClient) -> int:
    with client.app.state.cs.db.connect() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0])


# ----- 1. sign-in during a disk stall


def test_a_sign_in_whose_session_write_runs_out_of_time_says_the_disk_is_busy(
        client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    login(client)
    cookie = client.app.state.cs.settings.cookie_name
    old = client.cookies.get(cookie)
    assert old
    before = sessions(client)
    heard: list[set[str] | None] = []
    client.app.state.cs.auth.revoke_listeners.append(heard.append)
    monkeypatch.setattr(security, "SESSION_WRITE_WAIT_MS", 300, raising=False)  # on d5f98e5: a fixed 20 s wait
    holder = hold_write_lock(client, 1.5)
    caplog.set_level(logging.WARNING)
    started = time.monotonic()
    resp = client.post("/api/auth/login", json=ADMIN)
    took = time.monotonic() - started
    holder.join()
    # Was: 500 "Internal Server Error" (sqlite3.OperationalError: database is locked, out of create_session).
    assert resp.status_code == 503, resp.text
    assert resp.headers["Retry-After"] == "5"
    body = resp.json()
    assert body["detail"] == "Your library is busy writing to its disk. Try again in a moment."
    assert body["reason"] == "disk" and body["retry_after"] == 5
    assert 0.25 < took < 1.4, took  # it waited the session write's budget, not the holder's whole 1.5 s
    # Nothing half-made: no new session, no new cookie, and the old session was not ended (its playback tokens
    # neither): the rotation rolled back with the rest of the write.
    assert sessions(client) == before
    assert client.cookies.get(cookie) == old
    assert client.app.state.cs.auth.get_session(old) is not None
    assert heard == []
    warned = [r for r in caplog.records if r.getMessage() == "sign-in not saved: the database stayed busy"]
    assert len(warned) == 1 and warned[0].levelno == logging.WARNING
    assert ADMIN_PASSWORD not in caplog.text and old not in caplog.text
    # Once the disk catches up the same password signs in, and the old session is rotated as before.
    resp = client.post("/api/auth/login", json=ADMIN)
    assert resp.status_code == 200, resp.text
    assert client.app.state.cs.auth.get_session(old) is None
    assert heard == [{security._token_digest(old)}]


def test_a_sign_in_waits_out_a_lock_held_for_less_than_the_session_write_budget(
        client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The lock is still held when the session write asks for it, and let go 1 s later; the write waits it out.

    Bugfinder #77: this timed the whole request (0.8 < took < 3.5) from when the lock was taken. Under load the
    password check alone ran past 3.5 s (4.43 s at load 14), and by then the lock was long free, so the write had
    waited for nothing. Now the holder lets go only after the write has asked for the lock, and the test reads the
    write's own wait. The upper bound is SQLite's: past SESSION_WRITE_WAIT_MS it fails the BEGIN, and the answer is
    503, not 200."""
    monkeypatch.setattr(security, "SESSION_WRITE_WAIT_MS", 4000)
    db = client.app.state.cs.db
    connect = db.connect
    asked, events = threading.Event(), {}

    @contextlib.contextmanager
    def traced() -> Any:
        with connect() as conn:
            marks: list[str] = []

            def trace(sql: str) -> None:
                if sql == "PRAGMA busy_timeout=4000":
                    marks.append("session write")
                elif marks == ["session write"] and sql == "BEGIN IMMEDIATE":
                    marks.append("begin")
                    events["asked"] = time.monotonic()
                    asked.set()
                elif marks == ["session write", "begin"]:
                    marks.append("got it")
                    events["got"] = time.monotonic()  # the next statement runs once BEGIN has the lock

            conn.set_trace_callback(trace)
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)

    monkeypatch.setattr(db, "connect", traced)
    taken = threading.Event()

    def hold() -> None:
        conn = sqlite3.connect(db.path, isolation_level=None, timeout=5)
        try:
            conn.execute("BEGIN IMMEDIATE")
            taken.set()
            asked.wait()  # the session write has asked for the lock (or the test is over: see finally)
            time.sleep(1.0)
            events["released"] = time.monotonic()
            conn.execute("COMMIT")
        finally:
            conn.close()

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    try:
        assert taken.wait(5)
        resp = client.post("/api/auth/login", json=ADMIN)
    finally:
        asked.set()
        holder.join()
    assert resp.status_code == 200, resp.text
    assert events["asked"] < events["released"] <= events["got"], events  # it asked while held, got it after
    assert events["got"] - events["asked"] >= 1.0, events  # and waited out the rest of the hold


def test_another_database_error_is_not_called_a_busy_disk() -> None:
    """Only "database is locked" is the stalled disk; a different failure is still a server error, not a 503 that
    tells the family to wait for a disk that isn't the problem."""
    assert security._busy(sqlite3.OperationalError("database is locked"))
    assert not security._busy(sqlite3.OperationalError("disk I/O error"))
    busy = sqlite3.OperationalError("whatever the words")
    busy.sqlite_errorcode = 5 | (3 << 8)  # type: ignore[attr-defined]  # SQLITE_BUSY_TIMEOUT (3.11+ sets the code)
    assert security._busy(busy)


def test_the_session_write_budget_outlasts_a_25s_stall_inside_the_roku_request_limit() -> None:
    """The decision (docs/PERFORMANCE.md): 27 s. Five sign-ins in a measured 25 s stall all got through with it; at
    20 s four of five answered 500. The Roku app gives up on a request after 30 s, and the password check before the
    write takes up to about a second on the loaded host, so the budget stays 2-3 s under that."""
    assert security.SESSION_WRITE_WAIT_MS == 27_000
    roku = (REPO / "apps/roku/source/Http.brs").read_text()
    limit = int(re.search(r"timeoutMs = (\d+)", roku).group(1))  # type: ignore[union-attr]
    assert limit >= security.SESSION_WRITE_WAIT_MS + 2000
    # Day 7 review: a right password on an old-cost hash (production's family accounts) also rewrites the hash before
    # the session write, and that write's own lock wait came first (the default 5 s: ~33 s in a 29 s stall). Its wait
    # plus the two derivations (check, new hash; ~0.5 s each at 2^16) and a second to spare stay inside the limit.
    rehash_wait = getattr(security, "REHASH_WAIT_MS", 5000)  # before the review: the pool's default wait
    assert limit >= security.SESSION_WRITE_WAIT_MS + rehash_wait + 2 * 500 + 1000
    assert auth_router.DISK_BUSY_RETRY_SECONDS <= 10


# ----- 2. a killed conversion leaves no pipe behind


def _open_fds() -> dict[str, str]:
    out = {}
    for fd in os.listdir("/proc/self/fd"):
        with contextlib.suppress(OSError):  # closed since the listing (another thread's)
            out[fd] = os.readlink(f"/proc/self/fd/{fd}")
    return out


def _pidfd_of(fd: str) -> int | None:
    with contextlib.suppress(OSError):
        for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines():
            if line.startswith("Pid:"):
                return int(line.split()[1])
    return None


def _track_spawns(monkeypatch: pytest.MonkeyPatch) -> tuple[list[Any], list[tuple[Any, str]]]:
    """Each child _convert starts, and its stdout pipe with the name /proc gives that pipe."""
    spawn, procs, pipes = asyncio.create_subprocess_exec, [], []

    async def tracked(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        procs.append(await spawn(*args, **kwargs))
        pipe = procs[-1]._transport.get_pipe_transport(1).get_extra_info("pipe")  # type: ignore[attr-defined]
        pipes.append((pipe, f"pipe:[{os.fstat(pipe.fileno()).st_ino}]"))
        return procs[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", tracked)
    return procs, pipes


def _left_open(before: dict[str, str], procs: list[Any], pipes: list[tuple[Any, str]]) -> dict[str, str]:
    """Bugfinder #34 (CI 5688): the whole process's descriptors once differed by fd 12 in a parallel run, opened by
    another thread of that worker (the conversion alone left none in 100 runs on 3.12, under load). So only the
    conversion's own count: its pipe (any copy of it) and the pidfd watching its child."""
    names, pids = {name for _, name in pipes}, {proc.pid for proc in procs}
    new = {fd: what for fd, what in _open_fds().items() if before.get(fd) != what}
    return {fd: what for fd, what in new.items() if what in names or _pidfd_of(fd) in pids}


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="needs /proc")
def test_a_conversion_stopped_at_the_cap_closes_its_pipe_inside_the_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test-side reading of the dead child's pipe (tests/test_pentest_limits.py had to): _convert ends it."""
    monkeypatch.setattr(subtitles, "MAX_VTT_BYTES", 1 << 20)
    endless = [sys.executable, "-c", "import sys\nwhile True: sys.stdout.buffer.write(b'WEBVTT ' * 8192)"]
    procs, pipes = _track_spawns(monkeypatch)
    unraisable: list[Any] = []
    monkeypatch.setattr(sys, "unraisablehook", unraisable.append)
    gc.collect()
    before = _open_fds()
    with pytest.raises(transcode.TranscodeUnavailable, match="too large"):
        asyncio.run(asyncio.wait_for(subtitles._convert(endless), 20))
    left = _left_open(before, procs, pipes)  # before any garbage collection: what the loop's end left open
    assert len(procs) == 1 and procs[0].returncode is not None  # the endless child was killed
    assert pipes[0][0].closed  # the transport closed the child's stdout inside the loop, not a later __del__
    assert left == {}, f"the conversion left descriptors open after the loop: {left}"
    procs.clear()
    gc.collect()
    assert unraisable == []  # no "Event loop is closed" (or unclosed-transport) from a late __del__


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="needs /proc")
def test_a_pipe_a_grandchild_still_holds_is_closed_after_the_drain_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """The killed child's pipe can't end while something it started still has it open: closed after the drain."""
    monkeypatch.setattr(subtitles, "MAX_VTT_BYTES", 1 << 20)
    monkeypatch.setattr(subtitles, "PIPE_DRAIN_SECONDS", 0.3)
    endless = ["sh", "-c", f"sleep 3 & exec {sys.executable} -c \"import sys\nwhile True: sys.stdout.buffer.write(b'WEBVTT ' * 8192)\""]
    procs, pipes = _track_spawns(monkeypatch)
    unraisable: list[Any] = []
    monkeypatch.setattr(sys, "unraisablehook", unraisable.append)
    gc.collect()
    before = _open_fds()
    started = time.monotonic()
    with pytest.raises(transcode.TranscodeUnavailable, match="too large"):
        asyncio.run(asyncio.wait_for(subtitles._convert(endless), 20))
    assert time.monotonic() - started < 2.5  # the drain time, not the grandchild's 3 s
    assert pipes[0][0].closed and _left_open(before, procs, pipes) == {}
    gc.collect()
    assert unraisable == []


def test_a_conversion_that_finishes_still_returns_its_output() -> None:
    script = "import sys\nsys.stdout.buffer.write(b'WEBVTT\\n\\n00:00:01.000 --> 00:00:02.000\\nHello\\n')"
    out = asyncio.run(subtitles._convert([sys.executable, "-c", script]))
    assert out.startswith(b"WEBVTT") and b"Hello" in out
