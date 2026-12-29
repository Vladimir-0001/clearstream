"""#336's early copy, two holes the pre-release audit found (docs/notes/get-and-play/336-early-let-go.md).

- Section 7: a press cancelled (or kept, or removed) before its page's first Play ask left the early copy
  downloading. ``race.let_go`` read only the races, and no race exists before that ask (``pressed``): the copy
  stayed held for PENDING_SECONDS after the add, then the sweep's next round, and one that finished meanwhile stayed
  in the library.
- Section 8: the gate drops a lower-tier early copy once the pressed copy has its first MiB, but ``pressed`` had
  taken that copy's row out of the race's partners (it was started already). A pressed copy that then stalled woke
  its race with nobody to start.

Same fake clock and world as ``tests/test_336_link_warm.py``: nothing is downloaded, nothing reaches a network.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app import linkwarm, race
from tests.test_336_link_warm import MIB, PAGE_ANSWER, PRESS, TICK, A, B, World


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setenv(linkwarm.LINK_WARM_ENV, "1")
    monkeypatch.setenv(race.EARLY_ENV, "1")
    monkeypatch.setenv(race.PEERLESS_ENV, "1")
    return World(monkeypatch)


def _press(w: World, rows: list[dict[str, Any]], *, ask: bool) -> Any:
    """The press on A (``rows[0]``) as ``/from-result`` runs it: the early copy armed, A's add, ``note_add``; with
    ``ask``, the page's first Play ask too (``pressed``). Returns the Early."""
    body = {"provider": w.provider.id, "torrent_url": rows[0]["torrent_url"], "magnet_url": None,
            "title": rows[0]["title"], "play": True}
    state, clock = w.state, w.clock

    async def press() -> Any:
        early = race.early_arm(state, "alice", body)
        assert early is not None, "A's link is not in hand: an early copy is armed"
        early.clicked = clock()
        try:
            added = await w.add_result(state, body["provider"], body["torrent_url"], None, body["title"])
        finally:
            early.returned()
        race.note_add(state, "alice", added.info_hash, body, early=early)
        if ask:
            race.pressed(state, "alice", "movie", "id1", {A})
        return early

    return press()


def _two(w: World) -> list[dict[str, Any]]:
    """A (1080p, its link 6.6 s) and its one partner B (720p, its link 0.6 s): B is the early copy."""
    rows = [w.row(A, "1080", 20), w.row(B, "720", 30)]
    w.delays.update({rows[0]["torrent_url"]: 6.6, rows[1]["torrent_url"]: 0.6})
    return rows


# ------------------------------------------------------------------ section 7: let go before the first ask


@pytest.mark.parametrize("back", [True, False], ids=["cancel-or-keep", "removed"])
def test_a_press_let_go_before_its_first_ask_drops_the_early_copy(world: World, back: bool) -> None:
    """Fails before: after the let go, B was still held (``_held``), not dropped, and nobody removed it."""
    w, rows = world, _two(world)
    key = w.lookup("alice", rows)

    async def main() -> Any:
        task = None
        while task is None or not task.done():
            await w.clock.advance()
            if w.clock.tick == PAGE_ANSWER:
                linkwarm.after_lookup(w.state, "alice", key, {"choices": rows})
            if w.clock.tick == PRESS:
                task = asyncio.ensure_future(_press(w, rows, ask=False))
        early = task.result()
        assert B in early.copies and B in race._held(w.state), "B started early, before A's link was in"
        race.let_go(w.state, "alice", A, back=back)  # the page's cancel / keep, or a removal, before any ask
        await w.clock.advance(5)
        return early

    early = w.run(main())
    assert early.dropped and not early.copies
    assert B in w.removed, "the early copy goes, as a left race's partners do"
    assert B not in race._held(w.state)
    assert A not in race._pending(w.state), "no race starts for a press let go"


def test_another_account_or_copy_never_drops_the_early_copy(world: World) -> None:
    w, rows = world, _two(world)
    key = w.lookup("alice", rows)

    async def main() -> Any:
        task = None
        while task is None or not task.done():
            await w.clock.advance()
            if w.clock.tick == PAGE_ANSWER:
                linkwarm.after_lookup(w.state, "alice", key, {"choices": rows})
            if w.clock.tick == PRESS:
                task = asyncio.ensure_future(_press(w, rows, ask=False))
        race.let_go(w.state, "bob", A, back=True)  # another member's cancel of the same copy
        race.let_go(w.state, "alice", "e" * 40, back=True)  # another of alice's copies
        await w.clock.advance(5)
        return task.result()

    early = w.run(main())
    assert not early.dropped and B in early.copies and B not in w.removed
    assert A in race._pending(w.state), "alice's press is still raced at its first ask"


# ------------------------------------------------------------------ section 8: the gate's drop, then a stall


def _stall_replay(w: World, rows: list[dict[str, Any]], *, until: int = 3400) -> dict[str, Any]:
    """A delivers from 7 s after the press until it has 2 MiB, then nothing more; B is a healthy swarm."""
    key = w.lookup("alice", rows)
    state, clock = w.state, w.clock
    a_tick = PRESS + round(7.0 / TICK)

    def swarm(digest: str, tick: int) -> tuple[int, int, bool]:
        at = w.added[digest]
        if digest == B:
            return max(0, tick - (at + 200)) * 12_000, 6, tick >= at + 1050
        return min(2 * MIB, max(0, tick - a_tick) * 20_000), 3, False

    async def main() -> dict[str, Any]:
        r, tasks = None, []
        while clock.tick < until:
            await clock.advance()
            if clock.tick == PAGE_ANSWER:
                linkwarm.after_lookup(state, "alice", key, {"choices": rows})
            if clock.tick == PRESS:
                tasks.append(asyncio.ensure_future(_press(w, rows, ask=True)))
            r = race._races(state).get(A)
            if r is None or clock.tick % 10:
                continue
            torrents, downloads = [], []
            for digest in w.added:
                got, peers, ready = swarm(digest, clock.tick)
                torrents.append({"hash": digest, "downloaded": got, "num_seeds": peers, "num_leechs": 0,
                                 "piece_size": 2 * MIB})
                downloads.append({"hash": digest, "phase": "downloading", "stream": {"ready": ready}})
            race.observe(state, "alice", "movie", "id1", {A}, downloads, torrents,
                         bitrates={A: 600_000, B: 300_000}, piece_sizes={d: 2 * MIB for d in w.added}, play=True)
            if r.winner is not None:
                break
        return {"race": r, "removed": list(w.removed), "after": round((clock.tick - PRESS) * TICK, 1)}

    return w.run(main())


def test_a_pressed_copy_that_stalls_after_the_gate_shut_gets_its_partner_back(world: World) -> None:
    """Fails before: the gate shut on A's first MiB and dropped B; A stalled at 2 MiB, the race woke with an empty
    partner list, and nothing played (no winner in 33 s)."""
    out = _stall_replay(world, _two(world))
    r = out["race"]
    assert r.gate == "shut" and B in out["removed"], "the gate still drops B while A delivers"
    assert r.woke is not None, f"A stalled: the race woke ({r.woke_why})"
    assert r.winner == B, "B was started again and played"


def test_an_early_copy_whose_add_failed_stays_a_partner(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit's side note: an early add that failed kept ``picked``, so ``pressed`` took its row out of the
    partners and the race's wake never tried it."""
    w, rows = world, _two(world)
    real = w.add_result

    async def add(state: Any, pid: str, token: str | None, *args: Any, **kwargs: Any) -> Any:
        if token == rows[1]["torrent_url"] and not getattr(add, "failed", False):
            add.failed = True  # type: ignore[attr-defined]
            raise OSError("disk busy")
        return await real(state, pid, token, *args, **kwargs)

    from app.routers import torrents as t

    monkeypatch.setattr(t, "add_result", add)
    key = w.lookup("alice", rows)

    async def main() -> Any:
        task = None
        while task is None or not task.done():
            await w.clock.advance()
            if w.clock.tick == PAGE_ANSWER:
                linkwarm.after_lookup(w.state, "alice", key, {"choices": rows})
            if w.clock.tick == PRESS:
                task = asyncio.ensure_future(_press(w, rows, ask=True))
        return task.result()

    early = w.run(main())
    assert early.picked is None and not early.copies
    assert [p["tier"] for p in race._races(w.state)[A].chosen] == ["720"], "B is still the race's partner"
