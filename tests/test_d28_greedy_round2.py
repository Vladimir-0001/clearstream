"""Day 28, round 2 (GET-AND-PLAY.md "The merge desk's review (2026-11-28): before CLEARSTREAM_GREEDY goes on"): the
desk's greedy-on findings, each with a test that fails before.

- MAJOR: an adopt the engine did but whose answer was lost (the 2 s bound) made the press delete its own copy WITH its
  files. Now an unanswered adopt never removes anything: the press goes to qBittorrent as a fall-back's does, and the
  engine's copy goes without its files.
- MINOR: a hung engine added about 8-11 s to a press over the member's own warm; now one 2 s look, then the router.
- A guard: an adopt the engine refuses (409, files already in the save path) leaves the press an ordinary add.

The engine is tests/engine_double.py's ``OpeningDouble`` behind its ``async_handler`` (calls that hang)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.main import build_state, create_app
from tests.engine_double import TOKEN, OpeningDouble
from tests.helpers import wait_until
from tests.test_d27_greedy import PLAY, URL, GreedyQbit, _press, _top, fake_qbit, film  # noqa: F401
from tests.test_d28_greedy_engine import _fresh, _kid, _layer, _settle


@pytest.fixture
def opening() -> OpeningDouble:
    return OpeningDouble()


@pytest.fixture
def make_client(fake_qbit: GreedyQbit, upstream: Any,  # noqa: F811
                opening: OpeningDouble) -> Iterator[Callable[[Any], TestClient]]:
    clients: list[TestClient] = []

    def factory(s: Any) -> TestClient:
        on = s.model_copy(update={"deadline_engine": True, "deadline_engine_token": SecretStr(TOKEN), "greedy": True})
        state = build_state(on, qbit_transport=httpx.MockTransport(fake_qbit.handler),
                            http_transport=httpx.MockTransport(upstream.handler),
                            engine_transport=httpx.MockTransport(opening.async_handler))
        client = TestClient(create_app(state=state, start_background=False))
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    opening.release.set()  # every call still hanging ends before the apps close
    for c in clients:
        c.__exit__(None, None, None)


def _warmed(client: Any, opening: OpeningDouble) -> str:
    """The administrator's sheet warms the film's first copy in the engine; returns its hash."""
    release = _top(client)
    client.get(URL, params=PLAY)
    assert wait_until(lambda: opening.warms, 5), "the warm, in the engine"
    _settle(_layer(client))
    return str(release["magnet_url"]).lower().split("btih:")[1][:40]


def _deleted_with_files(opening: OpeningDouble, digest: str) -> list[dict[str, Any]]:
    return [b for p, b, _a in opening.calls if p == "delete" and digest in str(b.get("hashes", "")).split("|")
            and str(b.get("deleteFiles", "")).lower() == "true"]


def test_an_adopt_the_engine_did_but_never_answered_never_deletes_the_press_s_copy(
        film, fake_qbit, opening) -> None:  # noqa: F811
    """The desk's MAJOR. The press over the member's own warm: the engine adopts it (its files are the press's now) and
    the answer never comes back. Before: the timeout's handler removed the hash WITH its files. Now nothing deletes it
    with them: the press is qBittorrent's (a fall-back), and the engine's copy is dropped without its files."""
    client = film.client
    digest = _warmed(client, opening)
    opening.hang_after = {"adopt"}
    pressed = _press(client, _top(client))
    assert pressed["joined"] is False and pressed["info_hash"].lower() == digest
    assert not _deleted_with_files(opening, digest), "an unanswered adopt never removes the copy with its files"
    assert digest in opening.on_disk, "the files the press may own stay"
    assert fake_qbit.actions()["add"] == 1, "the press is qBittorrent's"
    router = client.app.state.cs.qbit
    assert router.engine_for(digest) is router.qbittorrent
    _fresh(client)
    client.get("/api/torrents")  # a list: the router sees the engine's copy and drops it, as a fall-back's
    assert wait_until(lambda: digest not in opening.torrents, 5), "the engine's copy goes"
    assert not _deleted_with_files(opening, digest) and digest in opening.on_disk, "without its files"


def test_after_an_unanswered_adopt_a_press_both_clients_refuse_still_keeps_the_files(
        film, fake_qbit, opening) -> None:  # noqa: F811
    """The same, and then qBittorrent refuses the press's add too (the router abandons the press). An abandoned press's
    engine copy goes WITH the files it wrote unless they are anyone's (``_discard``); after an unanswered adopt they may
    be this press's, so the copy goes WITHOUT them."""
    client = film.client
    digest = _warmed(client, opening)
    release = _top(client)
    opening.hang_after = {"adopt"}
    opening.hang = {"info"}  # the engine's list doesn't answer during the press either: nothing drops the copy early
    fake_qbit.refuse_adds = True
    resp = client.post("/api/torrents/from-result", json={"provider": release["provider"], "title": release["title"],
                                                          "magnet_url": release["magnet_url"], "attest_rights": True})
    assert resp.status_code >= 400, "both refused: the press says it failed"
    opening.hang, opening.hang_after = set(), set()
    opening.release.set()  # the calls still hanging end (a shared list read among them), so the next list is fresh
    router = client.app.state.cs.qbit

    def listed() -> bool:
        router._quiet_until = 0.0  # (past ENGINE_QUIET: the engine is listed again)
        _fresh(client)
        client.get("/api/torrents")  # a list: the router finds the abandoned press's engine copy and discards it
        return digest not in opening.torrents

    assert wait_until(listed, 10), "the engine's copy goes"
    assert not _deleted_with_files(opening, digest) and digest in opening.on_disk, "but never its files"


def test_a_hung_engine_adds_one_look_to_a_press_over_its_own_warm(film, fake_qbit, opening) -> None:  # noqa: F811
    """The desk's MINOR: the engine hangs after the warm started. The press over that warm asks the engine once
    (``claim``'s look, 2 s), then the router's health ask (2 s) sends it to qBittorrent. Before: also the adopt's renew
    and the removal (two more 2 s waits). The warm is left to its lease, and the engine takes no warms until it answers
    again. (Wall time in whole milliseconds, with seconds of room: the timing lint.)"""
    client = film.client
    _warmed(client, opening)
    opening.hung = True
    client.app.state.cs.qbit._health.clear()  # (past HEALTH_TTL: the next ask finds it hung)
    _fresh(client)
    started = time.monotonic()
    pressed = _press(client, _top(client))
    took_ms = round((time.monotonic() - started) * 1000)
    assert pressed["joined"] is False and fake_qbit.actions()["add"] == 1, "the press is qBittorrent's"
    assert took_ms < 6_000, f"one engine look and the router's health ask, not four waits ({took_ms} ms)"
    assert client.app.state.cs.qbit.opening.warms is False, "no warm goes to an engine that doesn't answer"
    assert not _layer(client)._warms, "the warm is left to its lease, never renewed again"


def test_guard_an_adopt_the_engine_refuses_leaves_an_ordinary_fresh_press(
        film, fake_qbit, opening) -> None:  # noqa: F811
    """Guard (passes before too): the engine refuses the adopt (409: files of the same names in the save path), so the
    warm, untouched, goes with its own files, and the press is an ordinary fresh engine add."""
    client = film.client
    digest = _warmed(client, opening)
    opening.taken.add(digest)
    pressed = _press(client, _top(client))
    assert pressed["joined"] is False
    assert digest not in opening.warms and digest in opening.torrents, "a fresh engine copy, not the warm"
    assert [p for p, _b, _a in opening.calls].count("add") == 2 and fake_qbit.actions()["add"] == 0


def test_b_s_press_does_the_same_work_while_the_engine_hangs_whether_or_not_a_warmed_it(
        film, fake_qbit, opening) -> None:  # noqa: F811
    """Rule 9 while the engine hangs: B's press makes no engine call beyond its one look either way (no removal of A's
    warm, no dummy), so its qBittorrent work and its time don't tell whether A had warmed this copy."""
    client = film.client
    layer = _layer(client)
    kid = _kid(client)

    def b_press(a_warmed: bool) -> tuple[dict[str, int], bool]:
        _settle(layer)
        for store in (layer._warms, layer._lost, layer._watching, layer._starting):
            store.clear()
        opening.hung = False
        for key in list(opening.torrents):
            opening._remove(key, files=True)
        fake_qbit.torrents.clear()
        fake_qbit.forms.clear()
        if a_warmed:
            _warmed(client, opening)
        else:
            client.portal.call(client.app.state.cs.qbit.takes_warms)  # (the engine's health read either way)
        opening.hung = True
        client.app.state.cs.qbit._health.clear()
        _fresh(kid)
        pressed = _press(kid, _top(kid))
        return dict(fake_qbit.actions()), bool(pressed["joined"])

    with_a, joined_a = b_press(True)
    alone, joined = b_press(False)
    assert not joined_a and not joined
    assert with_a == alone, (with_a, alone)
