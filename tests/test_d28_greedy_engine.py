"""Day 28 (docs/TORRENT-ENGINES.md "Day 28: the race and the warms through the engine"; opening_engine/lease.py): with
the opening engine on and taking warms (health ``"warm": 1``), the greedy layer's warm is the ENGINE's: in no list,
only its opening fetched, gone with its files unless the layer renews its lease, and the press adopts it as its own
engine copy (with deadlines). Before: every warm was a tagged qBittorrent copy, so an adopted warm stayed out of the
engine for its press. Every day-27 privacy rule holds on the engine too; the member-A/B tests count work (both
clients' calls), with caps of 1. With the engine down, or one from before warms, warms are day 27's, on qBittorrent.

The engine is tests/engine_double.py's contract-checked ``OpeningDouble``. Nothing is downloaded."""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app import greedy
from app.main import build_state, create_app
from tests.engine_double import TOKEN, OpeningDouble
from tests.helpers import wait_until
from tests.test_accounts import create, member
from tests.test_d27_greedy import AVAIL, PLAY, URL, GreedyQbit, _press, _top, fake_qbit, film  # noqa: F401

READS = {"info", "health", "properties", "files", "pieceStates", "metainfo", "version"}


@pytest.fixture
def opening() -> OpeningDouble:
    return OpeningDouble()


@pytest.fixture
def make_client(fake_qbit: GreedyQbit, upstream: Any,  # noqa: F811
                opening: OpeningDouble) -> Iterator[Callable[[Any], TestClient]]:
    """The app with CLEARSTREAM_DEADLINE_ENGINE and CLEARSTREAM_GREEDY on: ``state.qbit`` is the router over the fake
    qBittorrent and the engine double (``build_state``, as production)."""
    clients: list[TestClient] = []

    def factory(s: Any) -> TestClient:
        on = s.model_copy(update={"deadline_engine": True, "deadline_engine_token": SecretStr(TOKEN), "greedy": True})
        state = build_state(on, qbit_transport=httpx.MockTransport(fake_qbit.handler),
                            http_transport=httpx.MockTransport(upstream.handler),
                            engine_transport=httpx.MockTransport(opening.handler))
        client = TestClient(create_app(state=state, start_background=False))
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for c in clients:
        c.__exit__(None, None, None)


def _layer(client: Any) -> greedy.Greedy:
    layer = greedy.of(client.app.state.cs)
    assert layer is not None
    return layer


def _fresh(client: Any) -> None:
    router = client.app.state.cs.qbit
    router.qbittorrent._read_cache.clear()  # both clients' reads are shared for a second
    router.opening._read_cache.clear()


def _settle(layer: greedy.Greedy) -> None:
    wait_until(lambda: not layer._tasks, 5)


def _tend(client: Any) -> None:
    layer = _layer(client)
    _fresh(client)
    client.portal.call(layer.tend)
    _settle(layer)


def _seen(viewer: Any) -> int:
    """The rows this viewer is shown: its Downloads page and the film's availability."""
    _fresh(viewer)
    return len(viewer.get("/api/torrents").json()["torrents"]) + len(viewer.get(AVAIL).json()["downloads"])


def _kid(client: Any) -> Any:
    create(client, "kid")
    return member(client, "kid")


def _work(opening: OpeningDouble, qbit: GreedyQbit, since: tuple[int, int]) -> Counter[str]:
    """Both clients' changes since ``since`` (engine calls, qBittorrent forms), reads apart, by client and call."""
    engine = Counter(f"engine {p}" for p, _b, _a in opening.calls[since[0]:] if p not in READS)
    looks = Counter("engine look" for p, _b, _a in opening.calls[since[0]:] if p == "warm")
    return engine + looks + Counter(f"qbittorrent {a}" for a, _ in qbit.forms[since[1]:])


def _mark(opening: OpeningDouble, qbit: GreedyQbit) -> tuple[int, int]:
    return len(opening.calls), len(qbit.forms)


# ------------------------------------------------------------------ the warm, in the engine


def test_with_the_engine_on_a_warm_is_the_engine_s_in_no_list_and_the_press_adopts_it_there(
        film, fake_qbit, opening) -> None:  # noqa: F811
    """The opened sheet's lookup warms the copy Play takes first IN THE ENGINE, in a dot-folder, as a warm (its lease
    and opening size on the add); qBittorrent gets nothing. Nobody's Downloads or availability lists it. The press
    adds nothing: the engine adopts the warm into the save path, and the router routes it to the engine at once, so
    the press's copy has the engine's deadlines. Before: the warm was a qBittorrent copy, and so was the press's."""
    client = film.client
    _layer(client)
    release = _top(client)
    digest = release["magnet_url"].lower().split("btih:")[1][:40]
    client.get(URL, params=PLAY)
    assert wait_until(lambda: opening.warms, 5), f"before: a qBittorrent warm ({fake_qbit.actions()['add']} adds)"
    assert set(opening.warms) == {digest} and fake_qbit.actions()["add"] == 0
    opening.torrents[digest]["name"] = fake_qbit.name  # its metadata names the film: the availability would match it
    add = next(b for p, b, _a in opening.calls if p == "add")
    assert add["savepath"].startswith("/downloads/.cs-warm/") and add["clearstream_warm"] == str(int(greedy.LEASE))
    assert int(add["clearstream_warm_bytes"]) == client.app.state.cs.settings.greedy_warm_bytes
    kid = _kid(client)
    assert _seen(client) == _seen(kid) == 0, "in no list, the administrator's included"
    pressed = _press(client, release)
    assert pressed["joined"] is False and pressed["info_hash"].lower() == digest
    assert [p for p, _b, _a in opening.calls].count("add") == 1 and fake_qbit.actions()["add"] == 0, \
        "the press adds nothing anywhere: it adopts the warm"
    assert ("adopt", {"hash": digest, "savepath": "/downloads"}) in [(p, b) for p, b, _a in opening.calls]
    router = client.app.state.cs.qbit
    assert router.engine_for(digest) is router.opening, "the press's copy is the engine's, before its next list"
    assert digest not in opening.warms and opening.torrents[digest]["save_path"] == "/downloads"
    assert _seen(client) == 2, "pressed, it is an ordinary download"
    assert not _layer(client)._warms


def test_an_engine_warm_lives_only_while_the_layer_renews_it(film, fake_qbit, opening) -> None:  # noqa: F811
    """Each round renews the engine warm's lease; without the renewals (the app stopped, or lost track of it) the
    engine removes it with its files by itself, and the layer forgets it. No stuck warm, even with nothing running
    in the app."""
    client = film.client
    layer = _layer(client)
    client.get(URL, params=PLAY)
    assert wait_until(lambda: opening.warms, 5)
    (digest,) = opening.warms
    until = opening.warms[digest].until
    opening.clock = lambda: until - 1.0  # a second before its lease ends ...
    _tend(client)  # ... a round renews it
    assert digest in opening.warms and opening.warms[digest].until == pytest.approx(until - 1.0 + greedy.LEASE)
    opening.clock = lambda: until + greedy.LEASE  # then no renewal for longer than the lease
    _tend(client)
    assert digest not in opening.warms and digest not in opening.torrents and digest not in opening.on_disk, \
        "the engine removed it with its files"
    assert not layer._warms, "and the layer forgot it"


def test_a_stale_engine_warm_goes_with_its_files(film, fake_qbit, opening, monkeypatch) -> None:  # noqa: F811
    client = film.client
    layer = _layer(client)
    client.get(URL, params=PLAY)
    assert wait_until(lambda: opening.warms, 5)
    (digest,) = opening.warms
    monkeypatch.setattr(greedy, "SHEET_TTL", 0.0)
    _tend(client)
    assert ("delete", {"hashes": digest, "deleteFiles": "true"}) in [(p, b) for p, b, _a in opening.calls]
    assert digest not in opening.torrents and digest not in opening.on_disk and not layer._warms


def test_guard_without_the_engine_s_warm_class_or_with_it_down_warms_are_day_27_s(
        film, fake_qbit, opening) -> None:  # noqa: F811
    """Guard (passes before too): an engine from before warms (no ``"warm"`` in health), then one whose VPN is down:
    the warm is a tagged qBittorrent copy, exactly as day 27's."""
    client = film.client
    layer = _layer(client)
    opening.warm_api = None
    client.get(URL, params=PLAY)
    assert wait_until(lambda: fake_qbit.warms(), 5) and not opening.warms
    assert all(not getattr(w, "engine", False) for w in layer._warms.values())
    _settle(layer)
    fake_qbit.torrents.clear()
    layer._warms.clear()
    opening.warm_api, opening.vpn = 1, "down"
    client.app.state.cs.qbit._health.clear()
    client.get(URL, params=PLAY)
    assert wait_until(lambda: fake_qbit.warms(), 5) and not opening.warms


def test_an_add_of_a_copy_an_untracked_engine_warm_holds_goes_to_qbittorrent_and_the_warm_goes() -> None:
    """A warm the app lost track of (a removal that failed) can never give its data to another add: the engine
    refuses an add of its copy, the router puts that add in qBittorrent, and its drop of the engine's copy takes the
    warm's files (a warm's files are nobody's). Its lease would end it anyway."""
    from tests.test_engine_router import NotingQbit, _adds, _magnet, _router

    qbit, opening = NotingQbit(), OpeningDouble()
    router = _router(qbit, opening)
    digest = "cd" * 20

    async def run() -> None:
        await router.opening.add_warm(_magnet(digest), save_path="/downloads/.cs-warm/1", category="c", lease=30,
                                      warm_bytes=1 << 20)
        await router.add_magnet(_magnet(digest), save_path="/downloads", category="c", top=True)
        for task in list(router._tasks):
            await task
        await router.aclose()

    asyncio.run(run())
    assert len(_adds(qbit)) == 1, "the press is qBittorrent's"
    assert digest not in opening.torrents and digest not in opening.on_disk, "the warm went, with its files"


def test_a_press_over_an_untracked_engine_warm_is_a_fresh_engine_copy_with_the_same_work(
        film, fake_qbit, opening) -> None:  # noqa: F811
    """A warm left in the engine that no warm tracks (its removal failed): a member's press of that copy removes it
    first (``claim``'s one engine look names the press's own hash), then adds its own fresh engine copy, with the same
    calls as a press with no warm anywhere (a dummy removal). Before: the engine refused the add, the press went to
    qBittorrent without deadlines, slower, which told that someone had warmed that very copy."""
    client = film.client
    layer = _layer(client)
    kid = _kid(client)
    release = _top(client)
    digest = release["magnet_url"].lower().split("btih:")[1][:40]
    router = client.app.state.cs.qbit
    client.portal.call(router.takes_warms)

    def press(untracked: bool) -> tuple[Counter[str], bool]:
        _settle(layer)
        for key in list(opening.torrents):
            opening._remove(key, files=True)
        if untracked:
            client.portal.call(lambda: router.opening.add_warm(release["magnet_url"], save_path="/downloads/.cs-warm/3",
                                                               category="c", lease=60, warm_bytes=1 << 20))
        _fresh(client)
        since = _mark(opening, fake_qbit)
        pressed = _press(kid, release)
        work = _work(opening, fake_qbit, since)
        fresh = (not pressed["joined"] and digest in opening.torrents and digest not in opening.warms
                 and opening.torrents[digest]["save_path"] == "/downloads" and fake_qbit.actions()["add"] == 0)
        return work, fresh

    with_warm, fresh = press(True)
    without, fresh_alone = press(False)
    assert fresh and fresh_alone, "the press is its own fresh engine copy either way"
    assert with_warm == without, (with_warm, without)


def test_an_engine_that_stops_answering_never_fails_or_holds_up_a_press(film, fake_qbit, opening) -> None:  # noqa: F811
    """A's warm is in the engine; then the engine stops answering. B's press still goes through at once, to
    qBittorrent (the router's own fall-back), and A's warm is forgotten by the next round. Before the bound: the
    press's ``claim`` raised the engine's error (a failed press), or waited the client's 10 s on a hung engine."""
    client = film.client
    layer = _layer(client)
    kid = _kid(client)
    release = _top(client)
    client.get(URL, params=PLAY)
    assert wait_until(lambda: "admin" in layer._warms and opening.warms, 5)
    _settle(layer)
    opening.down = True
    client.app.state.cs.qbit._health.clear()  # (past HEALTH_TTL: the next ask finds the engine gone)
    _fresh(client)
    started = time.monotonic()
    pressed = _press(kid, release)
    took_ms = round((time.monotonic() - started) * 1000)
    assert pressed["joined"] is False and fake_qbit.actions()["add"] == 1, "the press is qBittorrent's"
    assert took_ms < 9_000, f"never the engine client's 10 s timeout ({took_ms} ms)"


# ------------------------------------------------------------------ privacy: member A and member B, caps of 1


def test_b_never_meets_a_s_engine_warm_and_b_s_work_is_the_same_whatever_a_warmed(
        film, fake_qbit, opening, monkeypatch) -> None:  # noqa: F811
    """Day 27's A/B test on the engine. A opens a title (this film, or another); B then opens this film and presses
    Play. A's engine warm goes once B's Play lookup is under way; B's press adopts B's own warm, never A's and never
    a join; and B's work (both clients' changes and the engine's warm looks) is the same whichever film A warmed.
    Caps of 1: one slot folder."""
    monkeypatch.setattr(greedy, "SLOTS", 1)
    client = film.client
    layer = _layer(client)
    kid = _kid(client)
    release = _top(client)
    digest = release["magnet_url"].lower().split("btih:")[1][:40]

    def scenario(same: bool) -> tuple[Counter[str], bool]:
        _settle(layer)
        for store in (layer._warms, layer._lost, layer._watching, layer._starting, layer._claimed):
            store.clear()
        for key in list(opening.torrents):
            opening._remove(key, files=True)
        _fresh(client)
        if same:
            client.get(URL, params=PLAY)
        else:
            other = {**release, "magnet_url": "magnet:?xt=urn:btih:" + "ef" * 20, "title": "Another film's copy"}
            layer._starting["admin"] = token = object()
            client.portal.call(layer._start, "admin", ("movie", "tt0000002", None, None), "sheet", other, token)
        assert wait_until(lambda: "admin" in layer._warms and opening.warms, 5), "A's warm, in the engine"
        _settle(layer)
        since = _mark(opening, fake_qbit)
        kid.get(URL, params=PLAY)
        assert wait_until(lambda: "kid" in layer._warms and list(opening.warms) == [digest], 5), "B's own warm"
        _settle(layer)
        pressed = _press(kid, release)
        work = _work(opening, fake_qbit, since)
        met = bool(pressed["joined"]) or work["engine add"] != 1 or opening.torrents[digest]["save_path"] != "/downloads"
        return work, met

    same, met_same = scenario(True)
    other, met_other = scenario(False)
    assert not met_same and not met_other, "B's press adopts B's own warm, at the save path"
    assert same == other, (same, other)
    assert same["engine delete"] == 1 and same["engine add"] == 1 and same["engine adopt"] == 1, same
    assert not [k for k in same if k.startswith("qbittorrent ")], same


def test_a_s_press_does_the_same_engine_work_whether_or_not_b_warmed_that_copy(
        film, fake_qbit, opening) -> None:  # noqa: F811
    """G3 on the engine: A presses a copy (a chooser Download: no Play lookup of A's first). With B's engine warm of
    that very copy, it goes before A's add; without one, a dummy removal in the engine does the same calls."""
    client = film.client
    layer = _layer(client)
    kid = _kid(client)
    release = _top(client)
    digest = release["magnet_url"].lower().split("btih:")[1][:40]

    def a_press(b_warmed: bool) -> tuple[Counter[str], bool]:
        _settle(layer)
        for store in (layer._warms, layer._lost, layer._watching, layer._starting, layer._claimed):
            store.clear()
        for key in list(opening.torrents):
            opening._remove(key, files=True)
        fake_qbit.torrents.clear()
        if b_warmed:
            kid.get(URL, params=PLAY)
            assert wait_until(lambda: "kid" in layer._warms and opening.warms, 5)
            _settle(layer)
        else:
            client.portal.call(client.app.state.cs.qbit.takes_warms)  # (the engine's health read either way)
        _fresh(client)
        since = _mark(opening, fake_qbit)
        pressed = _press(client, release)
        work = _work(opening, fake_qbit, since)
        mine = opening.torrents.get(digest) or fake_qbit.torrents.get(digest) or {}
        return work, bool(pressed["joined"]) or mine.get("save_path") != "/downloads" or digest in opening.warms

    with_b, met = a_press(True)
    alone, met_alone = a_press(False)
    assert not met and not met_alone, "A's press is its own fresh add at the save path either way"
    assert with_b == alone, (with_b, alone)
    assert with_b["engine delete"] == 1 and with_b["engine add"] == 1, with_b
