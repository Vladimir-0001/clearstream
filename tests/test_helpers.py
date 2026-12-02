"""The shared test helpers (tests/helpers.py, docs/SANDBOX.md "Test helpers"): ``fresh_playback`` forgets the playback
modules' state and gives their limits back, and ``on_app_loop`` runs concurrent requests on the app's own loop."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from app import partial, transcode, vod
from tests.helpers import on_app_loop, reset_playback, until
from tests.test_accounts import create, member


def test_reset_forgets_sessions_and_records_and_gives_the_limits_back(fresh_playback):
    assert {"vod._sessions", "vod._runs", "vod._reaper", "vod._starting", "transcode._hls", "transcode._seats",
            "transcode._replaced", "transcode._starting_by", "transcode._sessions", "transcode._probe_cache",
            "transcode._hls_reaper", "partial._ranges", "media._hls_authorized"} <= set(fresh_playback)
    vod._sessions["x"] = SimpleNamespace(account="rowan")  # type: ignore[assignment]
    vod._starting, vod._cache_size = 2, 99
    transcode._hls["y"] = object()  # type: ignore[assignment]
    transcode._seats.append(object())  # type: ignore[arg-type]
    transcode._replaced[("hls", "sig")] = 1.0
    partial._ranges[("a", 1)] = [(0, 1)]
    held = transcode._sessions
    asyncio.run(_hold(held, transcode.MAX_SESSIONS))  # every conversion slot taken, as a crashed test leaves it
    patterns, constant = transcode._HLS_FILE_RE, set(transcode.DIRECT_VIDEO)

    reset_playback()
    assert not vod._sessions and not transcode._hls and not transcode._seats and not transcode._replaced
    assert not partial._ranges and vod._starting == 0 and vod._cache_size == 0 and vod._reaper is None
    assert transcode._sessions is not held and transcode._sessions._value == transcode.MAX_SESSIONS
    assert vod._index_slots._value == 2
    assert transcode._HLS_FILE_RE is patterns and constant == transcode.DIRECT_VIDEO, "constants left alone"


async def _hold(sem: asyncio.Semaphore, n: int) -> None:
    for _ in range(n):
        await sem.acquire()


def test_on_app_loop_runs_requests_together_on_the_apps_own_loop(authed, monkeypatch):
    create(authed)
    rowan = member(authed)  # its own TestClient, so its own loop: only its sign-in is used here
    state = authed.app.state.cs  # type: ignore[attr-defined]
    app_loop = authed.portal.call(asyncio.get_running_loop)  # type: ignore[union-attr]
    loops: list[Any] = []
    both: dict[str, asyncio.Event] = {}

    async def torrents(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        # The first ask waits until the second one is in: requests one after the other would never finish.
        loops.append(asyncio.get_running_loop())
        gate = both.setdefault("gate", asyncio.Event())
        if len(loops) >= 2:
            gate.set()
        await asyncio.wait_for(gate.wait(), 5)
        return []

    monkeypatch.setattr(state.qbit, "torrents", torrents)

    async def scenario(r):
        first = r.start("GET", "/api/torrents")
        await until(lambda: loops)  # the first ask is waiting inside the app
        second = await r.get("/api/torrents", as_=rowan)
        who = await r.gather(("GET", "/api/auth/session"), ("GET", "/api/auth/session", {"as_": rowan}))
        return await first, second, who

    first, second, who = on_app_loop(authed, scenario)
    assert first.status_code == 200 and second.status_code == 200, (first.text, second.text)
    assert loops == [app_loop, app_loop], "both on the loop of the client the app runs on"
    assert [w.json()["username"] for w in who] == ["admin", "rowan"]
    # A mutation carries the CSRF header of whoever it is sent as.
    out = on_app_loop(authed, lambda r: r.post("/api/auth/logout", as_=rowan))
    assert out.status_code in (200, 204), out.text
    assert rowan.get("/api/auth/session").json()["authenticated"] is False


def test_on_app_loop_needs_an_entered_client_and_until_gives_up(authed):
    from fastapi.testclient import TestClient

    with pytest.raises(RuntimeError, match="entered TestClient"):
        on_app_loop(TestClient(authed.app), lambda r: r.get("/healthz"))
    with pytest.raises(TimeoutError):
        on_app_loop(authed, lambda r: until(lambda: False, timeout=0.05))
