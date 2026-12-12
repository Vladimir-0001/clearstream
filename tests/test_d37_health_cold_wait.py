"""Day 37 (desk, 6 cold samples on production 12-09: median 0.70 s, 3.3 s once under load above 8): Health's status
call waits 6 s when the helper will measure afresh (no answer within its 5 s reuse), 4 s when it reuses a snapshot.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from app import hosthealth
from app.routers import hosthealth as routes


def test_the_cold_status_call_waits_longer_than_a_warm_one(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []

    async def fake(settings: Any, action: str, timeout: float, params: Any = None) -> dict[str, Any]:
        waits.append(timeout)
        return {"ok": True, "snapshot": {"at": 1}}

    monkeypatch.setattr(hosthealth, "ask_helper", fake)
    state = SimpleNamespace(settings=None)
    clock = [1000.0]
    monkeypatch.setattr(routes.time, "monotonic", lambda: clock[0])
    asyncio.run(routes._snapshot(state, False))  # cold: nothing asked yet
    clock[0] += 2
    asyncio.run(routes._snapshot(state, False))  # warm: the helper reuses its snapshot
    clock[0] += hosthealth.SNAPSHOT_REUSE + 1
    asyncio.run(routes._snapshot(state, False))  # cold again
    asyncio.run(routes._snapshot(state, True))  # Check again: its own wait
    assert waits == [hosthealth.STATUS_WAIT_COLD, hosthealth.STATUS_WAIT, hosthealth.STATUS_WAIT_COLD,
                     hosthealth.RECHECK_WAIT]
    assert hosthealth.STATUS_WAIT_COLD == 6.0 and hosthealth.STATUS_WAIT == 4.0
