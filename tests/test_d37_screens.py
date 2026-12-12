"""Day 37 (flake team): a second screen of a test's app runs on the app's own event loop, as production's one loop.

CI 4827 and 5343 (``test_d28_race_safety.py::test_back_after_a_win_never_releases_a_winner_b_joined``) and CI 5279
(the teardown of ``test_d27_presence.py::test_a_member_whose_changes_qbittorrent_refuses_still_removes_another_s_warm``)
failed with "got Future ... attached to a different loop". ``tests.helpers.Screen`` ran each screen's requests on an
event loop of its own (a portal thread). ``QbitClient._read`` shares one in-flight read among its askers, so a read
another loop had started was awaited from the screen's loop; and ``QbitClient.aclose`` gathered, on the app's loop,
read tasks a screen's loop had made. Production serves every request and background task on one loop (uvicorn's),
and the app's one thread-side ask (``main.py``'s scan) hands its work to that loop; the failure was the harness's.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.helpers import screen


def test_a_screen_shares_its_app_s_loop_so_a_shared_qbittorrent_read_answers_both(
        client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The app's loop starts a qBittorrent read and it is still in flight when another screen asks for the same read.
    Both get the one answer (before: the screen's own loop awaited the app loop's task, a RuntimeError)."""
    qbit = client.app.state.cs.qbit
    real, asked, release = qbit._request, threading.Event(), threading.Event()

    async def held(method: str, path: str, **kwargs: Any) -> Any:
        asked.set()
        await asyncio.to_thread(release.wait, 30)  # the read stays in flight until the other screen has asked
        return await real(method, path, **kwargs)

    monkeypatch.setattr(qbit, "_request", held)
    other = screen(client)
    try:
        first = client.portal.start_task_soon(qbit.torrents)
        assert asked.wait(30), "the app's read reached qBittorrent"
        second = other.portal.start_task_soon(qbit.torrents)
    finally:
        release.set()
    assert first.result(30) == second.result(30)
    assert len(qbit._read_tasks) == 0, "nothing left for aclose to gather from another loop"
