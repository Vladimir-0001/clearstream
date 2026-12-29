"""F1 of the race audit: a copy being dropped is never offered in the answer (docs/notes/get-and-play/hide-dropping.md).

The gate, the decision and ``early_drop`` take a copy out of the race at once and remove it in the background. Its
row was still in the account's answer while that removal ran, so a page (or the TV) that took the first ready row
played a copy being deleted and let go of the better one. Same fake clock and world as ``tests/test_336_link_warm.py``:
nothing is downloaded, nothing reaches a network.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app import linkwarm, race
from tests.test_336_early_let_go import _press
from tests.test_336_link_warm import MIB, PAGE_ANSWER, PRESS, TICK, A, B, World

REMOVAL = 0.5  # s the fake removal takes (qBittorrent's list, the ownership check, the delete)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setenv(linkwarm.LINK_WARM_ENV, "1")
    monkeypatch.setenv(race.EARLY_ENV, "1")
    monkeypatch.setenv(race.PEERLESS_ENV, "1")
    return World(monkeypatch)


def _replay(w: World, monkeypatch: pytest.MonkeyPatch, *, stall: bool, fails: bool, asked: set[str],
            until: int = PRESS + 1500) -> dict[str, Any]:
    """A press on the 4K copy A (its link 6.6 s) with its early 1080p copy B (0.6 s). A delivers from 7 s, to 2 MiB
    only with ``stall`` (its opening never ready) or on to a ready opening at 11 s; B's opening is ready from 8 s. The
    removal takes REMOVAL s, then the copy is listed no more, or (``fails``) it raises and the copy stays listed.
    ``asked``: the Play ask's ``hashes`` (``plan=true`` either way). Returns every answer the page saw."""
    rows = [w.row(A, "2160", 20), w.row(B, "1080", 30)]
    w.delays.update({rows[0]["torrent_url"]: 6.6, rows[1]["torrent_url"]: 0.6})
    key = w.lookup("alice", rows)
    state, clock = w.state, w.clock
    a_tick = PRESS + round(7.0 / TICK)
    gone: set[str] = set()
    began: list[int] = []
    bob: list[tuple[int, list[dict[str, Any]]]] = []

    async def removal(state: Any, r: Any, digest: str) -> None:
        w.removed.append(digest)
        began.append(clock.tick)
        await clock.sleep(REMOVAL)
        if fails:
            raise OSError("qBittorrent busy")
        gone.add(digest)

    monkeypatch.setattr(race, "_remove", removal)

    def swarm(digest: str, tick: int) -> tuple[int, int, bool]:
        if digest == B:
            return max(0, tick - (w.added[B] + 50)) * 30_000, 6, tick >= PRESS + 800
        got = max(0, tick - a_tick) * 20_000
        return (min(2 * MIB, got), 3, False) if stall else (got, 3, tick >= a_tick + 400)

    async def main() -> list[tuple[int, list[dict[str, Any]]]]:
        answers, tasks = [], []
        bob.clear()
        while clock.tick < until:
            await clock.advance()
            if clock.tick == PAGE_ANSWER:
                linkwarm.after_lookup(state, "alice", key, {"choices": rows})
            if clock.tick == PRESS:
                tasks.append(asyncio.ensure_future(_press(w, rows, ask=True)))
            if race._races(state).get(A) is None or clock.tick % 10:
                continue
            torrents, downloads = [], []
            for digest in [d for d in w.added if d not in gone]:
                got, peers, ready = swarm(digest, clock.tick)
                torrents.append({"hash": digest, "downloaded": got, "num_seeds": peers, "num_leechs": 0,
                                 "piece_size": 2 * MIB})
                downloads.append({"hash": digest, "phase": "downloading", "stream": {"ready": ready}})
            theirs = [dict(d) for d in downloads]  # bob's answer for the same title (he joined nothing of alice's)
            race.observe(state, "alice", "movie", "id1", set(asked), downloads, torrents,
                         bitrates={A: 600_000, B: 300_000}, piece_sizes={d: 2 * MIB for d in w.added}, play=True)
            answers.append((clock.tick, downloads))
            race.observe(state, "bob", "movie", "id1", {B}, theirs, torrents, bitrates={}, play=True)
            bob.append((clock.tick, theirs))
        return answers

    answers = w.run(main())
    return {"answers": answers, "race": race._races(state)[A], "removed": list(w.removed), "began": began,
            "bob": bob}


def _ready(answer: list[dict[str, Any]], digest: str) -> bool:
    return any(d["hash"] == digest and (d.get("stream") or {}).get("ready") for d in answer)


# The TV's wait asks with its own copies' hashes (apps/tv-web/www/js/core.js), as the web's Play wait does; the web's
# reopened page asks with none yet (``observe``'s ``play``).
@pytest.mark.parametrize("asked", [{A}, set()], ids=["tv-and-web-wait", "web-reopen"])
def test_the_gate_s_dropped_1080p_is_never_offered_ready_while_the_4k_is_not(
        world: World, monkeypatch: pytest.MonkeyPatch, asked: set[str]) -> None:
    """Fails before: the gate shut on the 4K's first MiB and dropped the ready 1080p, and that same answer (and the
    ones while its removal ran) listed the 1080p as ready beside the 4K's unready row: the page played it."""
    out = _replay(world, monkeypatch, stall=True, fails=False, asked=asked)
    assert out["race"].gate == "shut" and B in out["removed"], "the gate still drops the 1080p while the 4K delivers"
    leaked = [tick for tick, answer in out["answers"] if _ready(answer, B)]
    assert not leaked, f"the 1080p being removed was offered ready at {(leaked[0] - PRESS) * TICK:.1f} s"
    assert not race._dropping(world.state), "nothing is hidden once the removal ended"


# The TV's wait asks with its own copies' hashes (apps/tv-web/www/js/core.js), as the web's Play wait does; the web's
# reopened page asks with none yet (``observe``'s ``play``).
@pytest.mark.parametrize("asked", [{A}, set()], ids=["tv-and-web-wait", "web-reopen"])
def test_a_copy_whose_removal_failed_is_offered_again(world: World, monkeypatch: pytest.MonkeyPatch,
                                                      asked: set[str]) -> None:
    """A removal that fails leaves the copy on disk (the sweep's later): it is hidden only while that removal runs,
    never for good. The 4K delivers on and plays at 11 s, so nothing adds the 1080p again."""
    out = _replay(world, monkeypatch, stall=False, fails=True, asked=asked)
    r = out["race"]
    assert r.gate == "shut" and r.winner == A and out["removed"] == [B]
    (shut,) = out["began"]
    during = [answer for tick, answer in out["answers"] if shut <= tick < shut + round(REMOVAL / TICK)]
    assert during and not any(d["hash"] == B for answer in during for d in answer), "hidden while it is removed"
    assert any(d["hash"] == B for d in out["answers"][-1][1]), "the failed removal's copy is listed again"
    assert not race._dropping(world.state)


def test_alice_s_drop_never_hides_the_copy_from_bob(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """F1 r1 (the desk): the hiding is the dropping account's alone. Before, any removal's claim (``_claim``, taken
    before it asks whether the copy is this press's alone) hid the copy from every member: bob's own copy left his
    Play wait's answer while alice's race only checked whether it could let it go."""
    out = _replay(world, monkeypatch, stall=True, fails=False, asked={A})
    (shut,) = out["began"]
    during = [answer for tick, answer in out["bob"] if shut <= tick < shut + round(REMOVAL / TICK)]
    assert during and all(_ready(answer, B) for answer in during), "bob still sees his copy while alice's goes"
    world.state._race_removals = {B: None}  # a removal claimed in flight, whoever's
    assert B not in race.dropping(world.state, "bob")


@pytest.mark.parametrize("sweep", [False, True], ids=["race-removal", "sweep"])
@pytest.mark.parametrize("fails", [False, True], ids=["deleted", "delete-failed"])
def test_a_sent_delete_hides_the_copy_from_everyone(monkeypatch: pytest.MonkeyPatch, tmp_path: Any, fails: bool,
                                                    sweep: bool) -> None:
    """F1 r2 (the lead): once alice's removal passed its ownership check, the copy is being deleted for everyone: bob's
    answer listed it ready (``deleting_files`` marks only the files, only after ``own_files``, and never for a removal
    that keeps them). The real ``_remove`` (or ``sweep_left``, alice's leftover), its delete held open; a failed delete
    shows it again."""
    import json
    import time
    from types import SimpleNamespace

    from app import attribution, watch
    from app.qbit import QbitError
    from app.routers import torrents as t

    events: dict[str, asyncio.Event] = {}
    seen: list[set[str]] = []

    async def delete(hashes: list[str], *, delete_files: bool) -> None:
        seen.append(race.dropping(state, "bob"))
        answer = [{"hash": B, "phase": "downloading", "stream": {"ready": True}}]
        race.observe(state, "bob", "movie", "id1", {B}, answer, [{"hash": B}], {}, play=True)
        seen.append({d["hash"] for d in answer})
        events["asked"].set()
        await events["gate"].wait()
        if fails:
            raise QbitError("qBittorrent busy")

    async def listed(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return [{"hash": B, "progress": 0.1, "name": "copy"}]

    async def keeps(*args: Any, **kwargs: Any) -> bool:
        return True  # (a removal that keeps the files: ``deleting_files`` marks nothing at all)

    state = SimpleNamespace(qbit=SimpleNamespace(torrents=listed, delete=delete), db=None,
                            settings=SimpleNamespace(data_dir=str(tmp_path)))
    (tmp_path / race.JOURNAL).mkdir()
    (tmp_path / race.JOURNAL / f"{B}.json").write_text(json.dumps({"hash": B, "account": "alice", "at": time.time()}))
    monkeypatch.setattr(race, "_ours", lambda *a, **k: True)
    monkeypatch.setattr(race, "_leftover", lambda *a, **k: True)
    monkeypatch.setattr(race, "_settled", lambda *a, **k: None)
    monkeypatch.setattr(watch, "play_released", lambda *a, **k: None)
    monkeypatch.setattr(t, "cleanup_keeps_files", keeps)
    monkeypatch.setattr(t, "unplaced", lambda *a, **k: None)
    monkeypatch.setattr(t, "invalidate_downloads_view", lambda *a, **k: None)
    monkeypatch.setattr(attribution, "record", lambda *a, **k: None)
    r = race.Race("alice", "movie", "id1", handle=A, copies={B: race.Copy(B, partner=True)})

    async def main() -> None:
        events.update(asked=asyncio.Event(), gate=asyncio.Event())
        task = asyncio.ensure_future(race.sweep_left(state) if sweep else race._remove(state, r, B))
        await events["asked"].wait()
        assert B in seen[0], "bob's answer never lists a copy being deleted"
        assert seen[1] == set(), "bob is told nothing is ready"
        events["gate"].set()
        await task

    asyncio.run(main())
    assert B not in race.dropping(state, "bob") and B not in race.dropping(state, "alice"), "never hidden for good"
