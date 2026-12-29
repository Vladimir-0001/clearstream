"""#336: links in hand before the press (docs/GET-AND-PLAY.md "#336: links in hand before the press").

- (a) ``app/linkwarm.py``: an opened page's releases answer warms the first 3 copies' links in the background.
- (b) ``linkwarm.at_press``: a Play press warms its race partners' links.
- (c)+(d) ``race.early``: a press whose own link is not in hand starts one partner whose link is, EARLY_AFTER after
  the click. A lower-quality copy may be shown only if the pressed copy has no first MiB EARLY_GATE after the click.

The replay drives the real CatalogProvider link cache, the real linkwarm and the real race on a fake clock (ticks of
10 ms). The link delays are the real slow press's (6.6 / 0.6 / 4.7 s), and the press comes 0.7 s after the page
opened. Copies are fake, nothing is downloaded, nothing reaches a network.
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
import logging
import time
from types import SimpleNamespace
from typing import Any

import pytest

from app import linkwarm, race, watch
from app.providers.base import ProviderError
from app.providers.catalog import CatalogConfig, CatalogProvider
from app.routers import entertainment
from app.routers import torrents as t

_real_sleep = asyncio.sleep
MIB = 1 << 20
TICK = 0.01  # s of the fake clock per step
ENGINE_ADD = 9 * TICK  # s the fake engine takes to add a copy
A, B, C = "a" * 40, "b" * 40, "c" * 40


class Clock:
    """Monotonic time in whole ticks; ``sleep`` waits for ``advance`` to reach its tick."""

    def __init__(self) -> None:
        self.base, self.tick, self.due, self.seq = time.monotonic(), 0, [], itertools.count()

    def __call__(self) -> float:
        return self.base + self.tick * TICK

    def at(self, tick: int) -> float:
        return self.base + tick * TICK

    async def sleep(self, seconds: float, result: Any = None) -> Any:
        n = round(seconds / TICK)
        if n <= 0:
            await _real_sleep(0)
            return result
        fut = asyncio.get_running_loop().create_future()
        heapq.heappush(self.due, (self.tick + n, next(self.seq), fut))
        await fut
        return result

    async def advance(self, ticks: int = 1) -> None:
        for _ in range(ticks):
            self.tick += 1
            while self.due and self.due[0][0] <= self.tick:
                fut = heapq.heappop(self.due)[2]
                if not fut.done():
                    fut.set_result(None)
            for _ in range(20):
                await _real_sleep(0)


class _Proxy:
    def __init__(self, real: Any, **over: Any) -> None:
        self._real, self._over = real, over

    def __getattr__(self, name: str) -> Any:
        return self._over[name] if name in self._over else getattr(self._real, name)


async def _inline(fn: Any, /, *args: Any, **kwargs: Any) -> Any:
    return fn(*args, **kwargs)


class World:
    """The fake clock, one catalog provider, the account's lookup and the race's outside calls."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, delays: dict[str, float] | None = None) -> None:
        from app.providers import catalog

        self.clock = clock = Clock()
        timer = _Proxy(time, monotonic=clock)
        for module in (race, linkwarm, catalog):
            monkeypatch.setattr(module, "time", timer)
        aio = _Proxy(asyncio, sleep=clock.sleep, to_thread=_inline)
        monkeypatch.setattr(race, "asyncio", aio)
        monkeypatch.setattr(linkwarm, "asyncio", aio)
        monkeypatch.setattr(linkwarm, "_tasks", set())
        monkeypatch.setattr(race, "_tasks", set())
        monkeypatch.setattr(race, "_loops", set())
        self.provider = CatalogProvider(SimpleNamespace(), CatalogConfig(id="catalog_test", name="Test",
                                                                         url="https://idx.example/api"))
        self.delays: dict[str, float] = {}
        self.failing: set[str] = set()
        self.fetched: list[tuple[str, int]] = []  # (token, tick) of each link fetch from the page source

        async def fetch(token: str, limit: int) -> str:
            self.fetched.append((token, clock.tick))
            await clock.sleep(self.delays.get(token, 0.5))
            if token in self.failing:
                raise ProviderError("Indexer download returned HTTP 503")
            return "magnet:?xt=urn:btih:" + self.digest.get(token, "f" * 40)

        self.provider._fetch_torrent = fetch
        self.digest: dict[str, str] = {}
        provider = self.provider

        def get_enabled(pid: str) -> Any:
            if pid != provider.id:
                raise KeyError(pid)
            return provider

        self.lookups: dict[tuple[Any, ...], Any] = {}
        self.state = SimpleNamespace(
            settings=SimpleNamespace(race=True, qbit_automation=True, max_remote_torrent_bytes=10_000_000),
            releases=SimpleNamespace(_cache=self.lookups, _inflight={}),
            registry=SimpleNamespace(get_enabled=get_enabled))
        monkeypatch.setattr(entertainment, "play_order", lambda found, anyway=False: list(found["choices"]))
        # The race's outside calls: adds answered from the fake swarm, the rest recorded or skipped
        self.added: dict[str, int] = {}  # digest -> tick its add answered
        self.removed: list[str] = []

        async def add_result(state: Any, pid: str, token: str | None, magnet: str | None, title: str, *,
                             top: bool = False, member: str | None = None, forced: bool = False) -> Any:
            await provider.fetch_torrent(str(token), state.settings.max_remote_torrent_bytes)
            await clock.sleep(ENGINE_ADD)  # the engine's add (fake clock ticks)
            digest = self.digest[str(token)]
            self.added.setdefault(digest, clock.tick)
            return SimpleNamespace(joined=False, info_hash=digest, kind="movie", source="search", name=title,
                                   provider=pid)

        async def removed(state: Any, r: Any, digest: str) -> None:
            self.removed.append(digest)

        async def nothing(*args: Any, **kwargs: Any) -> None:
            return None

        self.add_result = add_result
        monkeypatch.setattr(t, "add_result", add_result)
        monkeypatch.setattr(t, "record_submission", lambda *a, **k: None)
        monkeypatch.setattr(t, "is_admin", lambda state, account: False)
        monkeypatch.setattr(race, "_remove", removed)
        for name in ("_note", "_watch", "_shelve"):
            monkeypatch.setattr(race, name, nothing)
        monkeypatch.setattr(race, "_settled", lambda state, digest: None)
        monkeypatch.setattr(watch, "note_race_won", lambda *a, **k: None)
        if delays:
            self.delays.update(delays)

    def row(self, digest: str, tier: str, seeders: int, *, size: float = 4e9) -> dict[str, Any]:
        token = self.provider.register_download(f"https://idx.example/x/{digest[:6]}")
        assert token is not None
        self.digest[token] = digest
        return {"title": f"Copy {digest[:1].upper()} {tier}p", "provider": self.provider.id, "torrent_url": token,
                "magnet_url": None, "tier": tier, "seeders": seeders, "english": True, "size_bytes": size}

    def lookup(self, account: str, rows: list[dict[str, Any]], identity: str = "id1") -> tuple[Any, ...]:
        key = (account, "movie", identity, None, None)
        self.lookups[key] = SimpleNamespace(snapshot=lambda: {"choices": rows})
        return key

    def run(self, main: Any) -> Any:
        return asyncio.run(main)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setenv(linkwarm.LINK_WARM_ENV, "1")
    monkeypatch.setenv(race.EARLY_ENV, "1")
    monkeypatch.setenv(race.PEERLESS_ENV, "1")
    return World(monkeypatch)


# ------------------------------------------------------------------ the replay: the real slow press, old and new


PAGE_ANSWER, PRESS = 5, 70  # ticks after the page opened: its releases answer, the Play press (0.7 s)


def _replay(monkeypatch: pytest.MonkeyPatch, *, new: bool, a_from: float | None, hidden: float = 0.0) -> dict[str, Any]:
    """One press on the 1080p copy A (link 6.6 s) with partners B (720p, 0.6 s, a healthy swarm) and C (1080p, 4.7 s,
    nobody sharing). ``a_from``: s after the press A starts delivering (None: never, as on the real press).
    ``hidden``: s after its add that A is listed nowhere (the engine lists a Play add late)."""
    monkeypatch.setenv(linkwarm.LINK_WARM_ENV, "1" if new else "0")
    monkeypatch.setenv(race.EARLY_ENV, "1" if new else "0")
    monkeypatch.setenv(race.PEERLESS_ENV, "1")
    w = World(monkeypatch)
    rows = [w.row(A, "1080", 20), w.row(B, "720", 30), w.row(C, "1080", 8)]
    w.delays.update({rows[0]["torrent_url"]: 6.6, rows[1]["torrent_url"]: 0.6, rows[2]["torrent_url"]: 4.7})
    key = w.lookup("alice", rows)
    state, clock = w.state, w.clock
    a_tick = None if a_from is None else PRESS + round(a_from / TICK)

    def swarm(digest: str, tick: int) -> tuple[int, int, bool]:
        """(bytes, peers, opening ready) of a copy at ``tick``."""
        at = w.added[digest]
        if digest == B:
            return max(0, tick - (at + 200)) * 12_000, 6, tick >= at + 1050
        if digest == A and a_tick is not None:
            return max(0, tick - a_tick) * 20_000, 3 if tick >= a_tick else 1, tick >= a_tick + 400
        return 0, 1, False

    async def press() -> None:
        body = {"provider": w.provider.id, "torrent_url": rows[0]["torrent_url"], "magnet_url": None,
                "title": rows[0]["title"], "play": True}
        early = race.early_arm(state, "alice", body)
        if early is not None:
            early.clicked = clock()
        try:
            added = await w.add_result(state, body["provider"], body["torrent_url"], None, body["title"])
        finally:
            if early is not None:
                early.returned()
        race.note_add(state, "alice", added.info_hash, body, early=early)
        race.pressed(state, "alice", "movie", "id1", {A})
        r = race._races(state)[A]
        r.started = r.asked = clock()

    async def main() -> dict[str, Any]:
        tasks = []
        while clock.tick < 3400:
            await clock.advance()
            if clock.tick == PAGE_ANSWER:
                linkwarm.after_lookup(state, "alice", key, {"choices": rows})
            if clock.tick == PRESS:
                tasks.append(asyncio.ensure_future(press()))
            r = race._races(state).get(A)
            if r is None or clock.tick % 10:
                continue
            torrents, downloads = [], []
            for digest in w.added:
                if digest == A and clock.tick < w.added[A] + round(hidden / TICK):
                    continue
                got, peers, ready = swarm(digest, clock.tick)
                torrents.append({"hash": digest, "downloaded": got, "num_seeds": peers, "num_leechs": 0,
                                 "piece_size": 2 * MIB})
                downloads.append({"hash": digest, "phase": "downloading", "stream": {"ready": ready}})
            race.observe(state, "alice", "movie", "id1", {A}, downloads, torrents,
                         bitrates={A: 600_000, B: 300_000, C: 600_000},
                         piece_sizes={d: 2 * MIB for d in w.added}, play=True)
            if r.winner is not None:
                await clock.advance(5)
                return {"winner": r.winner, "after": round((clock.at(clock.tick - 5) - clock.at(PRESS)), 2),
                        "race": r, "removed": list(w.removed), "added": dict(w.added),
                        "fetched": list(w.fetched)}
        raise AssertionError("no winner")

    return asyncio.run(main())


def _dropped(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [rec for rec in caplog.records if rec.getMessage() == "race early copy dropped"]


def test_real_slow_press_old_waits_on_every_link(monkeypatch, caplog) -> None:
    """As before #336: A's link (6.6 s) inside the add, the 8 s "no bytes" wake, then B's own link and opening."""
    caplog.set_level(logging.INFO, logger="app.race")
    out = _replay(monkeypatch, new=False, a_from=None)
    assert out["winner"] == B
    assert out["after"] > 20.0, out["after"]
    assert not _dropped(caplog)


def test_real_slow_press_new_is_ready_within_12_s(monkeypatch, caplog) -> None:
    """#336: the page warmed A, B and C's links at 0.55 s; B (720p, its link in hand) started 1.2 s after the click;
    A had no first MiB at 8 s, so the gate opened and B played."""
    caplog.set_level(logging.INFO, logger="app.race")
    out = _replay(monkeypatch, new=True, a_from=None)
    assert out["winner"] == B
    assert out["after"] <= 12.0, out["after"]
    assert out["race"].gate == "open"
    assert out["added"][B] - PRESS <= 140  # started from the click, before A's link was in
    assert not _dropped(caplog)
    assert len(out["fetched"]) == 3  # each link fetched once: the page's warm; the adds reused it
    gates = [rec for rec in caplog.records if rec.getMessage() == "race early gate"]
    assert [g.gate for g in gates] == ["open"]


def test_better_copy_delivering_by_the_gate_wins_and_the_lower_goes(monkeypatch, caplog) -> None:
    """The same press, A (1080p) delivering from 7 s: the gate shuts at ~10.7 s (4 s after A's add answered), B (720p)
    is dropped with its bytes counted, and A plays, as without #336 ("Prefer best quality" stays above speed)."""
    caplog.set_level(logging.INFO, logger="app.race")
    new = _replay(monkeypatch, new=True, a_from=7.0)
    assert new["winner"] == A
    assert new["race"].gate == "shut"
    assert B in new["removed"] and B not in new["race"].copies
    (drop,) = _dropped(caplog)
    assert 8_000_000 <= drop.bytes <= 9_500_000, drop.bytes  # what the dropped early copy cost
    caplog.clear()
    old = _replay(monkeypatch, new=False, a_from=7.0)
    assert old["winner"] == A
    assert abs(new["after"] - old["after"]) <= 0.1, (new["after"], old["after"])  # A is no later for the race
    assert abs(new["after"] - 11.0) <= 0.15, new["after"]


# ------------------------------------------------------------------ (a) the page's warm


def _three_more(w: World, account: str = "alice", identity: str = "id1", n: int = 5) -> tuple[Any, list[dict]]:
    rows = [w.row(f"{i:x}" * 40 if i < 16 else "e" * 40, "1080", 20 - i) for i in range(1, n + 1)]
    rows = [{**r, "title": f"{r['title']} {account} {i}"} for i, r in enumerate(rows)]
    return w.lookup(account, rows, identity), rows


def test_a_page_warms_at_most_three_links_in_parallel_once(world: World) -> None:
    key, rows = _three_more(world)
    found = {"choices": rows}

    async def main() -> None:
        linkwarm.after_lookup(world.state, "alice", key, found)
        assert world.fetched == []  # the releases answer never waits for it
        await world.clock.advance(55)
        assert [tok for tok, _ in world.fetched] == [r["torrent_url"] for r in rows[:3]]
        (started,) = {tick for _, tick in world.fetched}  # in parallel,
        assert 50 <= started <= 51  # LOOKUP_DELAY after the answer (the task starts on the first tick)
        assert all(world.provider.link_state(r["torrent_url"]) == "pending" for r in rows[:3])
        linkwarm.after_lookup(world.state, "alice", key, found)  # the same answer again, the links in flight
        await world.clock.advance(100)
        linkwarm.after_lookup(world.state, "alice", key, found)  # and once they are cached
        await world.clock.advance(100)

    world.run(main())
    assert len(world.fetched) == 3
    assert all(world.provider.link_state(r["torrent_url"]) == "ready" for r in rows[:3])
    assert world.provider.link_state(rows[3]["torrent_url"]) is None  # never more than 3 for one page


def test_a_page_closed_within_the_delay_warms_nothing(world: World) -> None:
    key, rows = _three_more(world)

    async def main() -> None:
        linkwarm.after_lookup(world.state, "alice", key, {"choices": rows})
        await world.clock.advance(30)
        linkwarm.closed(world.state, "alice")
        await world.clock.advance(200)

    world.run(main())
    assert world.fetched == []


def test_a_failing_or_slow_link_is_quiet_and_never_holds_the_answer(world: World, caplog) -> None:
    caplog.set_level(logging.INFO)
    key, rows = _three_more(world)
    world.failing.add(rows[0]["torrent_url"])
    world.delays[rows[1]["torrent_url"]] = 30.0

    async def main() -> None:
        linkwarm.after_lookup(world.state, "alice", key, {"choices": rows})
        await world.clock.advance(3200)

    world.run(main())
    assert world.provider.link_state(rows[0]["torrent_url"]) is None  # a failure is retried by the add itself
    assert world.provider.link_state(rows[1]["torrent_url"]) == "ready"
    (line,) = [rec for rec in caplog.records if rec.getMessage() == "links warmed"]
    assert (line.why, line.links, line.failed) == ("lookup", 3, 0)
    assert not [rec for rec in caplog.records if rec.levelno >= logging.WARNING]


def test_link_warm_off_warms_nothing(world: World, monkeypatch) -> None:
    monkeypatch.setenv(linkwarm.LINK_WARM_ENV, "0")
    key, rows = _three_more(world)

    async def main() -> None:
        linkwarm.after_lookup(world.state, "alice", key, {"choices": rows})
        linkwarm.at_press(world.state, rows)
        await world.clock.advance(200)

    world.run(main())
    assert world.fetched == []


def test_link_state_and_in_hand(world: World) -> None:
    row = world.row(A, "1080", 20)
    token = row["torrent_url"]

    async def main() -> None:
        assert world.provider.link_state(token) is None
        assert not linkwarm.in_hand(world.state, row)
        task = asyncio.ensure_future(world.provider.warm_torrent(token, 1000))
        await world.clock.advance(1)
        assert world.provider.link_state(token) == "pending"
        assert not linkwarm.in_hand(world.state, row)
        await world.clock.advance(60)
        await task
        assert world.provider.link_state(token) == "ready"
        assert linkwarm.in_hand(world.state, row)
        assert world.provider.link_state("catalog:unknown") is None

    world.run(main())
    assert linkwarm.in_hand(world.state, {**row, "torrent_url": None, "magnet_url": "magnet:?xt=urn:btih:" + A})
    assert linkwarm.in_hand(world.state, {**row, "provider": "other"})  # not a catalog link: fetched as before


# ------------------------------------------------------------------ (b), (c): the press's partners, the early copy


def test_early_fits() -> None:
    lead = {"tier": "1080", "seeders": 20, "size_bytes": 4e9}
    assert race._early_fits({"tier": "720", "seeders": 1, "size_bytes": 1e9}, lead)  # one lower: the gate decides
    assert not race._early_fits({"tier": "sd", "seeders": 50}, lead)  # two lower
    assert not race._early_fits({"tier": "2160", "seeders": 50}, lead)  # better waits for the wake, as before
    assert not race._early_fits({"tier": "unknown", "seeders": 500}, lead)
    assert race._early_fits({"tier": "1080", "seeders": 10, "size_bytes": 7e9}, lead)
    assert not race._early_fits({"tier": "1080", "seeders": 10, "size_bytes": 9e9}, lead)  # another size class
    assert not race._early_fits({"tier": "1080", "seeders": 9, "size_bytes": 4e9}, lead)  # clearly worse sharing
    assert race._early_fits({"tier": "1080", "seeders": 10}, lead)  # size unknown: sharing alone
    hdr = {**lead, "quality": {"hdr": "HDR10"}}
    assert race._early_fits({"tier": "1080", "seeders": 1, "size_bytes": 9e9}, hdr)  # less HDR: lower, gated
    assert not race._early_fits({"tier": "1080", "seeders": 50, "quality": {"hdr": "Dolby Vision"}}, hdr)  # better


def test_less_hdr_at_the_same_tier_waits_for_the_gate(world: World) -> None:
    r = race.Race("alice", "movie", "id1", A, tier="1080", picture=1)
    race._join(world.state, r, B, race.Copy(B, partner=True), {"tier": "1080"})
    race._join(world.state, r, C, race.Copy(C, partner=True), {"tier": "1080", "quality": {"hdr": "HDR10"}})
    assert r.low == {B} and set(r.copies) == {B, C}


def test_a_press_warms_its_partners_and_arms_only_without_its_link(world: World, monkeypatch) -> None:
    rows = [world.row(A, "1080", 20), world.row(B, "720", 30), world.row(C, "1080", 8)]
    world.lookup("alice", rows)
    body = {"provider": world.provider.id, "torrent_url": rows[0]["torrent_url"], "title": rows[0]["title"]}

    async def main() -> None:
        early = race.early_arm(world.state, "alice", body)
        assert early is not None and [r["title"] for r in early.fits] == [rows[1]["title"]]  # C: 8 < 10 seeders
        await world.clock.advance(2)
        assert sorted(tok for tok, _ in world.fetched) == sorted([rows[1]["torrent_url"], rows[2]["torrent_url"]])
        early.returned()  # the press's own add answered at once: no early copy
        await world.clock.advance(300)
        assert early.picked is None and world.added == {}
        race.early_drop(world.state, early)
        monkeypatch.setenv(race.EARLY_ENV, "0")
        assert race.early_arm(world.state, "alice", body) is None  # (b) still runs, (c) is off

    world.run(main())


def test_an_early_copy_is_hidden_until_adopted_and_dropped_on_a_failed_add(world: World) -> None:
    early = race.Early("alice", "movie", "id1", "1080", [])
    early.copies[B], early.rows[B] = race.Copy(B, partner=True), {"tier": "720"}
    race._earlies(world.state).append(early)
    downloads = [{"hash": A, "phase": "downloading"}, {"hash": B, "phase": "downloading"}]
    race.observe(world.state, "alice", "movie", "id1", {A}, downloads, [], {})
    assert [d["hash"] for d in downloads] == [A]
    assert race.partner_hashes(world.state, "alice", "movie", "id1") == {B}

    async def main() -> None:
        race.early_drop(world.state, early)
        await world.clock.advance(1)

    world.run(main())
    assert early.dropped and not early.copies and world.removed == [B]


def test_the_page_takes_an_early_copy_as_its_own(world: World, monkeypatch) -> None:
    async def yes(state: Any, r: Any, digest: str, *, history: bool = False) -> bool:
        return True

    monkeypatch.setattr(race, "_mine", yes)
    early = race.Early("alice", "movie", "id1", "1080", [])
    early.copies[B] = race.Copy(B, partner=True)
    race._earlies(world.state).append(early)
    assert world.run(race.hand_over(world.state, "alice", B)) is True
    assert not early.copies and world.removed == []


# ------------------------------------------------------------------ rule 9: another account's press and page


def test_b_s_press_never_adopts_or_drops_a_s_early_copy(world: World, monkeypatch) -> None:
    async def yes(state: Any, r: Any, digest: str, *, history: bool = False) -> bool:
        return True

    monkeypatch.setattr(race, "_mine", yes)
    early = race.Early("alice", "movie", "id1", "1080", [])
    c = early.copies[B] = race.Copy(B, partner=True)
    race._earlies(world.state).append(early)
    race.note_add(world.state, "alice", A, {"title": "x", "provider": world.provider.id}, early=early)
    assert world.run(race.hand_over(world.state, "bob", B)) is False
    race.pressed(world.state, "bob", "movie", "id1", {A, B})
    assert race.partner_hashes(world.state, "bob", "movie", "id1") == set()
    downloads = [{"hash": B, "phase": "downloading"}]
    race.observe(world.state, "bob", "movie", "id1", set(), downloads, [], {})
    assert early.copies == {B: c} and not early.dropped and early.race is None and world.removed == []
    assert race.partner_hashes(world.state, "alice", "movie", "id1") == {B}


def test_b_s_page_never_counts_against_a_s_warm_links(world: World) -> None:
    a_key, a_rows = _three_more(world, "alice", n=3)
    b_key, b_rows = _three_more(world, "bob", n=3)

    async def main() -> None:
        linkwarm.after_lookup(world.state, "bob", b_key, {"choices": b_rows})
        linkwarm.after_lookup(world.state, "alice", a_key, {"choices": a_rows})
        await world.clock.advance(200)

    world.run(main())
    assert sorted(tok for tok, _ in world.fetched) == sorted(r["torrent_url"] for r in [*a_rows, *b_rows])


def test_b_closing_a_page_never_stops_a_s_warm(world: World) -> None:
    key, rows = _three_more(world, n=3)

    async def main() -> None:
        linkwarm.after_lookup(world.state, "alice", key, {"choices": rows})
        await world.clock.advance(20)
        linkwarm.closed(world.state, "bob")
        await world.clock.advance(200)

    world.run(main())
    assert len(world.fetched) == 3


@pytest.mark.parametrize("a_from", [8.5, 9.6])
def test_a_better_copy_slow_after_its_late_add_still_wins(monkeypatch, a_from: float) -> None:
    """#336 r1 (the desk): A's add answers at ~6.7 s; delivering from 8.5 s or 9.6 s (3 s after its add) it still had
    its first MiB by the gate, 4 s after the add, and plays as without #336. Before the fix the gate opened at 8 s
    from the click and B (720p) won at 11.8 s."""
    new = _replay(monkeypatch, new=True, a_from=a_from)
    old = _replay(monkeypatch, new=False, a_from=a_from)
    assert new["winner"] == old["winner"] == A
    assert new["race"].gate == "shut"
    assert abs(new["after"] - old["after"]) <= 0.1, (new["after"], old["after"])


@pytest.mark.parametrize("a_from", [7.0, 8.5, None])
def test_a_pressed_copy_listed_late_is_no_evidence(monkeypatch, a_from: float | None) -> None:
    """#336 r1 (the desk): A listed nowhere for 1 s after its add (the engine lists a Play add late) never opens the
    gate on its first ask: delivering, it still wins; dead, the real press is still ready within 12 s."""
    new = _replay(monkeypatch, new=True, a_from=a_from, hidden=1.0)
    if a_from is None:
        assert new["winner"] == B and new["after"] <= 12.0, new["after"]
    else:
        assert new["winner"] == A and new["race"].gate == "shut"


def test_a_race_that_never_woke_keeps_no_early_partner_as_its_reserve(world: World) -> None:
    """#336 r1 (the desk): the pressed copy wins without a wake: a same-tier early copy goes instead of being shelved
    (a press that didn't need its partners pays no more than before #336)."""
    r = race.Race("alice", "movie", "id1", A, started=world.clock(), asked=world.clock())
    r.copies[A] = race.Copy(A, partner=False)
    r.copies[A].ready_at = world.clock()
    race._join(world.state, r, C, race.Copy(C, partner=True), {"tier": "1080"})

    async def main() -> None:
        race._decide(world.state, r, A, world.clock())
        await world.clock.advance(1)

    world.run(main())
    assert r.reserve is None and world.removed == [C]


def test_a_race_without_its_lookup_takes_the_pressed_copy_s_picture_from_the_early(world: World) -> None:
    """#336 r1 nit (the desk): the lookup gone at the first ask, an SDR early copy against an HDR press is still
    lower (waits for the gate)."""
    early = race.Early("alice", "movie", "id1", "1080", [], 1)
    early.copies[B], early.rows[B] = race.Copy(B, partner=True), {"tier": "1080"}
    early.back = world.clock()
    race._earlies(world.state).append(early)
    race.note_add(world.state, "alice", A, {"title": "x", "provider": world.provider.id}, early=early)
    race.pressed(world.state, "alice", "movie", "id1", {A})
    r = race._races(world.state)[A]
    assert r.picture == 1 and r.low == {B}
