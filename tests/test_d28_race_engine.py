"""Day 28 (docs/TORRENT-ENGINES.md "Day 28: the race and the warms through the engine"): with the opening engine on
and healthy, the race's partners go to the engine as the press's own add does, so they get its deadlines; the race's
reserve, pause, removal and hand-over reach it through the router (``EngineRouter``), and its rule-9 checks
(``torrents.ownership``) are the same. With the engine down, the race is exactly day 27's, on qBittorrent.

The engine is tests/engine_double.py's contract-checked ``OpeningDouble``, made a swarm here: each copy it holds
downloads at the speed and with the peers the test sets, as tests/test_d27_race.py's ``SwarmQbit`` does for
qBittorrent. Nothing is downloaded."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app import engine, partial
from app.main import build_state, create_app
from tests.engine_double import TOKEN, OpeningDouble
from tests.test_d27_race import (  # noqa: F401 - _quick (autouse) and fake_qbit: the day-27 race's fixtures
    MB,
    SIZE,
    SwarmQbit,
    _hash,
    _press,
    _quick,
    _releases,
    _until,
    fake_qbit,
)
from tests.test_local_index import net  # noqa: F401 - the local-index fixture

AVAIL = "/api/entertainment/availability/movie/tt1375666"


class SwarmDouble(OpeningDouble):
    """The engine double whose copies fetch at ``speed`` bytes/s from ``peers`` peers between list reads (a stopped
    copy fetches nothing), with the race's file size."""

    def __init__(self) -> None:
        super().__init__()
        self.speed: dict[str, float] = {}
        self.peers: dict[str, int] = {}
        self.read_at: dict[str, float] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/torrents/info" and not self.down:
            now = time.monotonic()
            for digest, row in self.torrents.items():
                last = self.read_at.get(digest, now)
                self.read_at[digest] = now
                if not row["state"].startswith("stopped"):
                    got = min(SIZE, float(row.get("downloaded", 0)) + self.speed.get(digest, 0.0) * (now - last))
                    row.update(downloaded=got, progress=got / SIZE, dlspeed=int(self.speed.get(digest, 0.0)),
                               num_seeds=self.peers.get(digest, 0), size=SIZE,
                               state="downloading" if self.speed.get(digest) else "stalledDL")
        return super().handler(request)

    def adds(self) -> list[dict[str, Any]]:
        return [body for path, body, _account in self.calls if path == "add"]


@pytest.fixture
def opening() -> SwarmDouble:
    return SwarmDouble()


@pytest.fixture
def make_client(fake_qbit: SwarmQbit, upstream: Any,  # noqa: F811
                opening: SwarmDouble) -> Iterator[Callable[[Any], TestClient]]:
    """tests/conftest.py's app factory with CLEARSTREAM_DEADLINE_ENGINE on: ``state.qbit`` is the router over the fake
    qBittorrent and the engine double (``build_state``, as production)."""
    clients: list[TestClient] = []

    def factory(s: Any) -> TestClient:
        on = s.model_copy(update={"deadline_engine": True, "deadline_engine_token": SecretStr(TOKEN)})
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


def _ask(client: TestClient, digest: str) -> dict[str, Any]:
    router = client.app.state.cs.qbit
    router.qbittorrent._read_cache.clear()  # each ask sees both swarms now (reads are shared for a second)
    router.opening._read_cache.clear()
    return client.get(AVAIL, params={"hashes": digest, "plan": "true"}).json()


def _start(net: Any, fake_qbit: SwarmQbit, opening: SwarmDouble,  # noqa: F811
           speeds: dict[str, tuple[float, int]]) -> tuple[str, dict[str, str]]:
    """Get & play of the Recommended copy, its page asking as Play does; ``speeds``: by tier, (bytes/s, peers), set
    in both swarms (the copy is wherever the router put it)."""
    releases = _releases(net.client)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    for tier, (speed, peers) in speeds.items():
        for swarm in (fake_qbit, opening):
            swarm.speed[by_tier[tier]], swarm.peers[by_tier[tier]] = speed, peers
    own = _press(net.client, fake_qbit, releases[0])
    _ask(net.client, own)
    return own, by_tier


def test_with_the_engine_up_the_partners_race_in_the_engine_and_the_race_runs_through_the_router(
        net, fake_qbit, opening) -> None:  # noqa: F811
    """Day 27's first race (a one-peer burst loses to a steady copy), with the engine on. Every copy, the partners
    included, is the engine's, as a Play add (its deadlines): nothing reaches qBittorrent. The steady 720p copy wins;
    the 2160p copy is removed from the engine with its data, the burst copy paused there as the reserve. Before: the
    partners were added to qBittorrent (``top=False``), outside the engine's deadlines."""
    own, tier = _start(net, fake_qbit, opening, {"1080": (8 * MB, 1), "720": (3 * MB, 3), "2160": (0.2 * MB, 3)})
    assert _until(lambda: len(opening.adds()) == 3, then=lambda: _ask(net.client, own)), \
        f"the partners are the engine's: engine adds {len(opening.adds())}, qBittorrent's {len(fake_qbit.added_links)}"
    assert fake_qbit.added_links == [], "nothing of the race went to qBittorrent"
    assert all(a.get("clearstream_play") == "true" for a in opening.adds()), "each with the engine's deadlines"
    router = net.client.app.state.cs.qbit
    assert all(router.engine_for(tier[t]) is router.opening for t in ("1080", "720", "2160"))

    def played() -> dict[str, Any] | None:
        row = {d["hash"]: d for d in _ask(net.client, own)["downloads"]}.get(own)
        return row if (row or {}).get("stream") and row["stream"]["ready"] else None

    row = _until(played)
    assert row is not None and row["stream"]["media"]["rel_path"].endswith(f"{tier['720']}.mkv"), "720p plays"
    assert _until(lambda: tier["2160"] not in opening.torrents), "the third copy is removed from the engine"
    deletes = [b for p, b, _a in opening.calls if p == "delete" and b.get("hashes") == tier["2160"]]
    assert deletes and deletes[0]["deleteFiles"] == "true", "with its data, as Play's cancel does"
    assert _until(lambda: opening.torrents[own]["state"] == "stoppedDL"), "the burst copy waits, paused, as reserve"
    assert ("stop", {"hashes": own}, None) in [(p, b, None) for p, b, _a in opening.calls], "paused in the engine"


def test_the_play_wait_focuses_the_partners_too(net, fake_qbit, opening, monkeypatch) -> None:  # noqa: F811
    """Play's wait tells the engine each racing copy's index and opening (``partial.opening(focus=True)``), the
    partners' as well as the press's own: on the engine's own guess, a pack partner fetched its largest file and an
    MP4 its last two pieces. Before: only the page's own copy was focused."""
    focused: dict[str, bool] = {}
    real = partial.stream_option

    async def noting(state: Any, torrent: dict[str, Any], username: str, *, film: bool = True,
                     focus: bool = False) -> dict | None:
        digest = str(torrent["hash"]).lower()
        focused[digest] = focused.get(digest, False) or focus
        return await real(state, torrent, username, film=film, focus=focus)

    monkeypatch.setattr(partial, "stream_option", noting)
    own, tier = _start(net, fake_qbit, opening, {"1080": (0.1 * MB, 3), "720": (0.1 * MB, 3), "2160": (0.1 * MB, 3)})
    assert _until(lambda: len(focused) == 3, then=lambda: _ask(net.client, own)), focused
    assert focused == {tier["1080"]: True, tier["720"]: True, tier["2160"]: True}, focused


def test_guard_with_the_engine_down_the_race_is_day_27_s_on_qbittorrent(net, fake_qbit, opening) -> None:  # noqa: F811
    """Guard (passes before too): the engine's VPN down, every copy goes to qBittorrent, the partners at the back of
    its queue and never moved up, exactly as before day 28."""
    opening.vpn = "down"
    own, _tier = _start(net, fake_qbit, opening, {"1080": (8 * MB, 1), "720": (3 * MB, 3), "2160": (0.2 * MB, 3)})
    assert _until(lambda: len(fake_qbit.added_links) == 3, then=lambda: _ask(net.client, own))
    assert opening.adds() == [], "the engine took nothing"
    partners = fake_qbit.added_links[1:]
    assert all(f.get("addToTopOfQueue") != ["true"] for f in partners), "partners never jump the family's queue"


def test_the_press_s_own_copy_ready_at_the_press_wins_at_once_even_with_one_peer() -> None:
    """Both flags in the kit (GET-AND-PLAY.md "Day 28"): the greedy layer's adopted warm was ready at the race's first
    look, with one seeder, and the race held it 7-10 s ("not sustainable") while partners that could only be slower
    started. A copy whose opening was on disk at the press wins at once; nothing of its opening can burst and drop."""
    from app import race

    r = race.Race("a", "movie", "tt1", "aa" * 20)
    r.started = 100.0
    own = r.copies["aa" * 20] = race.Copy("aa" * 20, partner=False)
    own.ready_at, own.peers = 100.0 + race.READY_AT_PRESS / 2, 1
    r.copies["bb" * 20] = race.Copy("bb" * 20, partner=True)
    assert race.judge(r, 100.5) == "aa" * 20


def test_guard_a_one_peer_copy_ready_after_the_press_still_waits_for_a_steady_one() -> None:
    """Guard (day 27's rule, passes before too): the owner's "a good burst from one peer, then he drops". A copy that
    fetched its opening after the press, from one peer, doesn't win at once."""
    from app import race

    r = race.Race("a", "movie", "tt1", "aa" * 20)
    r.started = 100.0
    own = r.copies["aa" * 20] = race.Copy("aa" * 20, partner=False)
    own.ready_at, own.peers = 100.0 + race.READY_AT_PRESS + 3.0, 1
    r.copies["bb" * 20] = race.Copy("bb" * 20, partner=True)
    assert race.judge(r, own.ready_at + 0.5) is None


def test_a_partner_kept_for_a_restart_is_made_again_at_the_queue_s_back(tmp_path) -> None:
    """The router keeps each engine Play add on disk until the engine lists it (``journal``), to make it again in
    qBittorrent after a restart (``_again``). A partner's says ``top: false``, so made again it never jumps the
    household's queue. Before: every kept add was made again at the queue's front."""
    from tests.test_engine_router import NotingQbit, _adds, _magnet, _router

    qbit, opening = NotingQbit(), OpeningDouble()
    router = _router(qbit, opening)
    router.journal = tmp_path / "engine-pending"
    digest = "ab" * 20

    async def run() -> None:
        flag = getattr(engine, "PARTNER", None)  # (before day 28: no such flag, and the add went to qBittorrent)
        partner = flag.set(True) if flag is not None else None
        try:
            await router.add_magnet(_magnet(digest), save_path="/downloads", category="c", top=False)
        finally:
            if flag is not None and partner is not None:
                flag.reset(partner)
        for task in list(router._tasks):
            await task
        assert [p for p, _b, _a in opening.calls] == ["health", "add"], "the partner went to the engine"
        press = json.loads((router.journal / f"{digest}.json").read_text())
        await engine._again(router.qbittorrent, press)()
        await router.aclose()

    asyncio.run(run())
    ((form, _account),) = _adds(qbit)
    assert form.get("addToTopOfQueue") != "true", form
