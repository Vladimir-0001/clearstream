"""Binge-ahead's download limit through the real engine router (``EngineRouter.set_download_limit``).

Production, 12-29 00:06Z: with the opening engine on, ``state.qbit`` is the router, which had no
``set_download_limit``. Ready-ahead's ``_yield`` raised AttributeError half way (its row already "yielded"), and a
player's resume of that episode (``resume_watched`` > ``unthrottle`` > ``_lift``) failed with it too. Every test here
fails before with that AttributeError, on both holders.

qBittorrent's copy gets the real limit. The opening engine has no per-torrent limit (its API answers 404 to
``setDownloadLimit``), so the engine's copy is skipped: nothing is sent, and the row and ``_trickled`` stay as
ready-ahead set them. The contract test at the end keeps every call the app makes on ``state.qbit`` on the router.
"""

from __future__ import annotations

import ast
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app import readyahead
from app.engine import EngineRouter
from app.main import build_state, create_app
from app.qbit import ACCOUNT
from app.routers import torrents as torrent_routes
from tests.ast_cache import parse_file, walk_nodes
from tests.test_engine_router import TOKEN, FakeOpening, NotingQbit, _form

SHOW = "tt9900381"  # a made-up show id
KEY = ("alice", "series", SHOW)


class LimitQbit(NotingQbit):
    """qBittorrent 5's answer to ``setDownloadLimit``: 200 (the base fake has no such call and answers 404)."""

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/torrents/setDownloadLimit" and self.sid in request.headers.get("cookie", ""):
            self.changes.append(("setDownloadLimit", _form(request), ACCOUNT.get()))
            return httpx.Response(200)
        return super().handler(request)


@pytest.fixture
def world(settings):
    qbit, opening = LimitQbit(), FakeOpening()
    on = settings.model_copy(update={"deadline_engine": True, "deadline_engine_token": SecretStr(TOKEN)})
    state = build_state(on, qbit_transport=httpx.MockTransport(qbit.handler),
                        engine_transport=httpx.MockTransport(opening.handler))
    assert isinstance(state.qbit, EngineRouter), "the real router, as in production with the engine on"
    with TestClient(create_app(state=state, start_background=False)) as client:  # its start makes the database
        yield SimpleNamespace(state=state, qbit=qbit, opening=opening, client=client)


def _held_by(world: Any, holder: str, state_name: str = "downloading") -> str:
    state, qbit, opening = world.state, world.qbit, world.opening
    digest = ("ab" if holder == "qbittorrent" else "cd") * 20
    row = {"hash": digest, "name": "an episode", "state": state_name, "progress": 0.4, "size": 1_000_000_000,
           "amount_left": 600_000_000, "save_path": "/downloads", "category": "clearstream"}
    if holder == "qbittorrent":
        qbit.torrents[digest] = row
    else:
        opening.row(digest, **{k: v for k, v in row.items() if k != "hash"})
        state.qbit._held.add(digest)  # the engine took this add
    assert (state.qbit.engine_for(digest) is state.qbit.opening) == (holder == "engine")
    return digest


def _row(state: Any, digest: str, row_state: str) -> None:
    with state.db.connect() as conn:
        conn.execute("INSERT INTO ready_ahead(username, kind, title_id, season, episode, info_hash, state, created_at) "
                     "VALUES (?, ?, ?, 1, 3, ?, ?, ?)", (*KEY, digest, row_state, time.time()))


def _row_state(state: Any) -> str | None:
    with state.db.connect() as conn:
        found = conn.execute("SELECT state FROM ready_ahead WHERE username=? AND kind=? AND title_id=?", KEY).fetchone()
    return found[0] if found else None


def _limits(qbit: LimitQbit, opening: FakeOpening, digest: str) -> tuple[list[str], list[str]]:
    sent = [form.get("limit", "") for action, form, _a in qbit.changes
            if action == "setDownloadLimit" and digest in form.get("hashes", "")]
    engine = [action for action, _b, _a in opening.calls if action == "setDownloadLimit"]
    return sent, engine


def _run(world: Any, coro: Any) -> Any:
    async def run() -> Any:
        return await coro

    return world.client.portal.call(run)


@pytest.mark.parametrize("holder", ["qbittorrent", "engine"])
def test_yield_then_lift_through_the_router(world, holder: str) -> None:
    """Binge-ahead's yield to a Play wait, then CALM's lift. Fails before: AttributeError in ``_yield``."""
    state, qbit, opening = world.state, world.qbit, world.opening
    digest = _held_by(world, holder)
    _row(state, digest, "whole")
    svc = readyahead.service(state)

    async def both() -> None:
        await svc._yield(KEY, digest)
        assert _row_state(state) == "yielded" and digest in svc._trickled, "the row and the record, as set"
        await svc._lift(digest)

    _run(world, both())
    assert digest not in svc._trickled
    sent, engine = _limits(qbit, opening, digest)
    if holder == "qbittorrent":
        assert sent == [str(readyahead.YIELD_RATE), "0"], "qBittorrent's copy: held to YIELD_RATE, then lifted"
    else:
        assert sent == [], "the engine's copy is never sent to qBittorrent"
    assert engine == [], "the engine has no such call: nothing is sent to it"


@pytest.mark.parametrize("holder", ["qbittorrent", "engine"])
def test_a_viewers_resume_of_a_yielded_episode_goes_through(world, holder: str) -> None:
    """A player streams the yielded episode, paused: ``resume_watched`` claims it, lifts the limit and resumes it.
    Fails before: AttributeError in ``unthrottle``, so the resume never ran."""
    state, qbit, opening = world.state, world.qbit, world.opening
    digest = _held_by(world, holder, "stoppedDL")
    _row(state, digest, "yielded")
    torrent_routes.record_submission(state, "alice", "provider", "catalog:x", digest, "an episode", "catalog_index")

    assert _run(world, torrent_routes.resume_watched(state, "alice", digest)) is True, "resumed"
    assert _row_state(state) is None, "claimed: an ordinary download now"
    svc = readyahead.service(state)
    assert digest not in svc._trickled
    sent, engine = _limits(qbit, opening, digest)
    assert sent == (["0"] if holder == "qbittorrent" else [])
    assert engine == []
    if holder == "qbittorrent":
        assert any(action == "start" and digest in form.get("hashes", "") for action, form, _a in qbit.changes)
    else:
        assert any(action == "start" and digest in body.get("hashes", "") for action, body, _a in opening.calls)


# ----- the contract: every call the app makes on ``state.qbit`` is on the router


def _state_qbit_calls() -> dict[str, list[str]]:
    """``state.qbit.NAME(...)`` (also ``self.state.qbit``, ``app_state.qbit``) anywhere under app/, by NAME."""
    def is_state(node: ast.expr) -> bool:
        return ((isinstance(node, ast.Name) and node.id in ("state", "app_state"))
                or (isinstance(node, ast.Attribute) and node.attr == "state"))

    root = Path(__file__).resolve().parents[1] / "app"
    calls: dict[str, list[str]] = {}
    for path in sorted(root.rglob("*.py")):
        for node in walk_nodes(parse_file(path)):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "qbit"
                    and is_state(node.func.value.value)):
                calls.setdefault(node.func.attr, []).append(f"{path.relative_to(root.parent)}:{node.lineno}")
    return calls


def test_every_call_the_app_makes_on_state_qbit_is_on_the_router() -> None:
    """Fails before: ``set_download_limit`` (readyahead), ``preferences`` and ``set_preferences``
    (``drives.save_on_the_drive``) were QbitClient's only, so with the engine on they raised AttributeError."""
    calls = _state_qbit_calls()
    assert len(calls) >= 20, "the scan still finds the app's calls"
    missing = {name: where for name, where in calls.items() if not hasattr(EngineRouter, name)}
    assert missing == {}, f"on QbitClient only, not the router: {missing}"
