"""Day 23, web truth team (docs/BRAND.md "Day 23: web truth"), the server half of U23-3.

With qBittorrent frozen for 80 s (``docker pause``), ``/api/system/status`` said "ok" for 64 s: ``version()`` answered
from memory for a minute after the last answer, and a version ask that timed out still read "ok" for 5 minutes
(``STATUS_RECENT`` 300 s). Now an ask that failed or timed out since the last answer (``QbitClient._failed_at``, set
where the breaker is told) makes the status ask qBittorrent itself, and a slow answer then is "slow to answer". The
web's half (Downloads' last-known rows, the status asked again sooner) is tests/d23_web_truth.cjs.
"""

from __future__ import annotations

import asyncio
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.routers import system
from tests.conftest import FakeQbit


def _frozen_ask(authed: TestClient, fake_qbit: FakeQbit) -> None:
    """Downloads' list asks qBittorrent and the ask times out (a frozen process: the connection is taken, nothing
    answers). A read timeout doesn't trip the breaker."""
    fake_qbit.fail_with = httpx.ReadTimeout("frozen")
    assert authed.get("/api/torrents").status_code == 503
    assert authed.app.state.cs.qbit._down_until == 0.0, "the breaker stays closed"


def test_a_timed_out_ask_is_said_at_the_next_status_not_ok_from_memory(authed: TestClient, fake_qbit: FakeQbit,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    # Day 37 (flake team; CI 5389): on a stalled worker the failed version ask took longer than STATUS_QBIT_WAIT
    # (2.0 s; the answer took 3.2 s), so the status said "slow to answer" before the failure was in. This test is
    # about which words a failed ask gives, not the bound (the slow tests below are): the bound waits for the ask.
    monkeypatch.setattr(system, "STATUS_QBIT_WAIT", 30.0)
    assert authed.get("/api/system/status").json()["qbittorrent"] == "ok"
    _frozen_ask(authed, fake_qbit)
    body = authed.get("/api/system/status").json()
    # Before: "ok" with the remembered version (qBittorrent answered under a minute ago).
    assert body["qbittorrent"] != "ok" and "timed out" in body["qbittorrent"], body
    assert body["qbittorrent_version"] is None
    # It answers again: the next status says so at once (its own ask, not the memory of the failure).
    fake_qbit.fail_with = None
    body = authed.get("/api/system/status").json()
    assert body["qbittorrent"] == "ok" and body["qbittorrent_version"] == "v5.1.0"


def test_a_slow_version_after_a_failed_ask_is_slow_to_answer(authed: TestClient, fake_qbit: FakeQbit,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """qBittorrent answered a few seconds ago, then an ask timed out, and its version is slow now: "slow to answer"
    within STATUS_QBIT_WAIT. Before: "ok" (it had answered within 300 s)."""
    state = authed.app.state.cs
    assert authed.get("/api/system/status").json()["qbittorrent"] == "ok"
    _frozen_ask(authed, fake_qbit)
    fake_qbit.fail_with = None
    done = threading.Event()

    async def version() -> str:
        await asyncio.sleep(2.5)
        done.set()
        return "v-late"

    monkeypatch.setattr(state.qbit, "version", version)
    started = time.monotonic()
    body = authed.get("/api/system/status").json()
    assert time.monotonic() - started < system.STATUS_QBIT_WAIT + 0.8
    assert body["qbittorrent"] == system.STATUS_SLOW_WORDS and body["qbittorrent_version"] is None
    assert done.wait(5)


def test_slow_with_no_answer_for_half_a_minute_is_slow_not_ok(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing failed, but nothing has answered for 30 s and the version ask is slow: "slow to answer". Before: "ok"
    for 5 minutes. (Day 22's case, an answer a moment ago and a slow version now, stays "ok": test_d22_server.)"""
    state = authed.app.state.cs
    authed.get("/api/system/status")
    done = threading.Event()

    async def version() -> str:
        await asyncio.sleep(2.5)
        done.set()
        return "v"

    monkeypatch.setattr(state.qbit, "version", version)
    monkeypatch.setattr(state.qbit, "_answered_at", time.monotonic() - 30)
    assert system.STATUS_RECENT < 30
    assert authed.get("/api/system/status").json()["qbittorrent"] == system.STATUS_SLOW_WORDS
    assert done.wait(5)


def test_version_asks_again_after_a_failed_ask(authed: TestClient, fake_qbit: FakeQbit) -> None:
    """The client's own rule: its remembered version is no liveness answer once an ask failed since the last answer."""
    qbit = authed.app.state.cs.qbit
    authed.get("/api/system/status")
    asked = fake_qbit.calls.count("/api/v2/app/version")
    authed.get("/api/system/status")
    assert fake_qbit.calls.count("/api/v2/app/version") == asked, "remembered while all is well (as before)"
    _frozen_ask(authed, fake_qbit)
    assert qbit._failed_at > qbit._answered_at
    fake_qbit.fail_with = None
    authed.get("/api/system/status")
    assert fake_qbit.calls.count("/api/v2/app/version") == asked + 1, "asked, not remembered"
    assert qbit._failed_at < qbit._answered_at
