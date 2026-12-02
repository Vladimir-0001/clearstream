"""Day 6, U6-3: the owner's sign-in took 19.2 s in production (2026-11-22 03:19:26 UTC).

The cause was the host, not the password hash: the root SSD stalled every write for ~26 s (journald, the T3 server
and the app all waited), and the sign-in's session write waited with it (docs/SECURITY.md "Day 6: slow sign-in").
These tests pin what the investigation found and the one change it led to:

- a sign-in is one write transaction, also when the request carries an old session (it used to be two, and the
  first, the old session's delete, had only the default 5 s wait for the lock, so a stalled writer turned a slow
  sign-in into a failed one);
- the password check never runs on the event loop and does not queue behind the default thread pool, so other
  requests carry on while a sign-in waits, and a busy pool does not slow a sign-in;
- an unknown name is still checked against the dummy hash (timing equalisation).
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from app import db as dbmod
from app import security
from tests.conftest import ADMIN_PASSWORD, login
from tests.helpers import on_app_loop

ADMIN = {"username": "admin", "password": ADMIN_PASSWORD}


def hold_write_lock(client: TestClient, seconds: float) -> threading.Thread:
    """Another writer holds the database's write lock for ``seconds`` (as a write stuck on a stalled disk does)."""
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


@pytest.fixture
def short_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ordinary statements wait 0.2 s for the lock instead of 5 s, so a test can outlast them quickly."""
    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_MS", 200)


@pytest.fixture
def writes(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[dict[str, object]]]:
    """Every write transaction from here on, with who ran it (db.py's slow-write log with a zero threshold)."""
    monkeypatch.setattr(dbmod, "SLOW_WRITE_MS", 1e-9)
    dbmod.slow_writes.clear()
    yield dbmod.slow_writes  # type: ignore[misc]
    dbmod.slow_writes.clear()


def test_a_sign_in_with_an_old_session_waits_out_a_held_lock(client: TestClient, short_busy: None) -> None:
    login(client)
    old = client.cookies.get(client.app.state.cs.settings.cookie_name)
    assert old
    holder = hold_write_lock(client, 1.0)
    started = time.monotonic()
    # Before day 6 the old session's delete ran on its own, waited only BUSY_TIMEOUT_MS and raised "database is
    # locked" (a 500). Now it is part of the new session's write, which waits for the lock up to 20 s.
    resp = client.post("/api/auth/login", json=ADMIN)
    took = time.monotonic() - started
    holder.join()
    assert resp.status_code == 200, resp.text
    assert 0.8 < took < 10
    # Still rotated (session fixation): the old token no longer signs anyone in.
    assert client.app.state.cs.auth.get_session(old) is None
    new = client.cookies.get(client.app.state.cs.settings.cookie_name)
    assert new and new != old and client.app.state.cs.auth.get_session(new) is not None


def test_a_sign_in_is_one_write_transaction(client: TestClient, writes: list[dict[str, object]]) -> None:
    login(client)  # the first sign-in: no old session
    first = [w for w in writes if "routers/auth.py:login" in str(w["caller"])]
    writes.clear()
    login(client)  # again, with the first one's cookie: it ends in the same write
    second = [w for w in writes if "routers/auth.py:login" in str(w["caller"])]
    assert len(first) == 1 and len(second) == 1, (first, second)
    assert "create_session" in str(second[0]["caller"])


def test_the_old_session_ends_with_its_playback_tokens(client: TestClient) -> None:
    """The revoke listeners still hear about the replaced session (audit round 2: playback tokens end with it)."""
    login(client)
    old = client.cookies.get(client.app.state.cs.settings.cookie_name)
    heard: list[set[str] | None] = []
    client.app.state.cs.auth.revoke_listeners.append(heard.append)
    login(client)
    assert heard == [{security._token_digest(old)}]


def test_a_sign_in_without_an_old_session_ends_nothing(client: TestClient) -> None:
    heard: list[set[str] | None] = []
    client.app.state.cs.auth.revoke_listeners.append(heard.append)
    client.cookies.set(client.app.state.cs.settings.cookie_name, "made-up-token")
    login(client)
    assert heard == []  # a made-up token matched no session: no listener call


def test_the_password_check_never_runs_on_the_event_loop(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, bool]] = []
    real = security.verify_password

    def spy(password: str, encoded: str) -> bool:
        try:
            asyncio.get_running_loop()
            on_loop = True
        except RuntimeError:
            on_loop = False
        seen.append((encoded, on_loop))
        return real(password, encoded)

    monkeypatch.setattr(security, "verify_password", spy)
    login(client)
    assert client.post("/api/auth/login", json={"username": "nobody-here", "password": "x" * 12}).status_code == 401
    assert [on_loop for _, on_loop in seen] == [False, False]
    # The unknown name was checked against the dummy hash at today's cost (timing equalisation kept).
    assert seen[1][0] == security._dummy_hash()
    assert seen[1][0].split("$")[1] == str(security.SCRYPT_N)


def test_a_sign_in_stays_fast_while_the_default_thread_pool_is_busy(client: TestClient) -> None:
    """Subtitles, probes and most DB reads run in asyncio's default executor (asyncio.to_thread). With every one of
    its threads busy, a sign-in still answers at once: it runs in the request thread pool, not behind them."""
    release = threading.Event()

    async def scenario(requests: object) -> tuple[float, int]:
        loop = asyncio.get_running_loop()
        # 64 jobs: more than the default executor's threads (at most 32), so every thread is busy and some wait.
        busy = [loop.run_in_executor(None, release.wait, 30) for _ in range(64)]
        await asyncio.sleep(0.2)
        assert not any(f.done() for f in busy)
        started = time.monotonic()
        resp = await requests.post("/api/auth/login", json=ADMIN)  # type: ignore[attr-defined]
        took = time.monotonic() - started
        release.set()
        await asyncio.gather(*busy)
        return took, resp.status_code

    try:
        took, status = on_app_loop(client, scenario)
    finally:
        release.set()
    assert status == 200
    assert took < 3.0, took


def test_other_requests_carry_on_while_a_sign_in_waits(client: TestClient) -> None:
    """Production, 03:19: the sign-in waited 19 s but a request in the middle of it took 0.5 ms. A sign-in that
    waits for the disk (here: for a held lock) holds a worker thread, never the event loop."""
    holder = hold_write_lock(client, 3.0)

    async def scenario(requests: object) -> tuple[float, float, int]:
        started = time.monotonic()
        signin = requests.start("POST", "/api/auth/login", json=ADMIN)  # type: ignore[attr-defined]
        await asyncio.sleep(0.3)
        assert not signin.done()
        t = time.monotonic()
        health = await requests.get("/healthz")  # type: ignore[attr-defined]
        quick = time.monotonic() - t
        assert health.status_code == 200
        resp = await signin
        return quick, time.monotonic() - started, resp.status_code

    quick, total, status = on_app_loop(client, scenario)
    holder.join()
    assert status == 200
    assert quick < 1.5, quick  # well inside the 3 s wait (the loaded host's CI makes 0.5 s too tight)
    assert total > 2.5, total


def test_concurrent_sign_ins_are_limited_but_all_answer(make_client: Callable[..., TestClient], settings) -> None:
    """Four hashes at most at once (64 MiB each, docs/SECURITY.md); eight sign-ins at once all succeed."""
    client = make_client(settings)

    async def scenario(requests: object) -> list[int]:
        tasks = [requests.start("POST", "/api/auth/login", json=ADMIN) for _ in range(8)]  # type: ignore[attr-defined]
        return [(await t).status_code for t in tasks]

    assert on_app_loop(client, scenario) == [200] * 8
