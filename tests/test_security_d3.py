"""Day 3, pentest PT-11 (docs/SECURITY.md "Day 3: PT-11 and PT-12"): the availability long poll amplified load.

``GET /availability/...?wait=10&since=<version>`` re-ran the whole answer every HOLD_POLL (0.25 s, up to 41 times per
ask) but was charged once by the rate limiter, with no cap on how many one account held: 150 concurrent holds from
one member drove the sandbox to ~82 % CPU. Now at most ACCOUNT_HOLDS asks per account (SERVER_HOLDS in all) are held
(the rest are answered at once), and a held ask recomputes the whole answer only when a coming download's pieces or
qBittorrent's state of its downloads change, once a second, and at its deadline. The hand-off stays as fast."""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

from app import partial, watch
from app.partial import HAVE
from tests.helpers import wait_until
from tests.test_watch_member_view import AVAILABILITY, family  # noqa: F401 - fixture

DIGEST = "a" * 40


class _Qbit:
    """qBittorrent for ``held_availability`` alone: a torrent list, and a piece map that is complete from ``at``."""

    def __init__(self, pieces: int = 8, at: float = float("inf"), clock: Callable[[], float] = time.monotonic) -> None:
        self.pieces, self.at, self.clock = pieces, at, clock
        self.listed = [{"hash": DIGEST, "state": "downloading", "progress": 0.01, "num_seeds": 3, "priority": 1}]

    async def torrents(self) -> list[dict[str, Any]]:
        return self.listed

    async def piece_states(self, digest: str) -> list[int]:
        if self.clock() >= self.at:
            return [HAVE] * self.pieces
        return [HAVE] * 2 + [0] * (self.pieces - 2)  # the opening is two pieces short


def _stable(calls: list[float]) -> Any:
    """An answer that never changes (a title with nothing new): what the pentest replayed with ``wait=10``."""

    async def answer() -> dict[str, Any]:
        calls.append(time.monotonic())
        await asyncio.sleep(0)
        return {"local": [], "downloads": [], "downloads_error": None, "network": None, "indexing": False}

    return answer


def _streaming(state: Any, calls: list[float]) -> Any:
    """An answer whose stream turns ready once its piece map is complete, read as ``partial.opening`` reads it."""

    async def answer() -> dict[str, Any]:
        calls.append(time.monotonic())
        pieces = await partial.gate_for(state).pieces.get(DIGEST)
        ready = all(p == HAVE for p in pieces)
        row = {"hash": DIGEST, "phase": "downloading", "label": "Downloading", "media_ids": [],
               "stream": {"media": {"id": 7}, "ready": ready}, "wait": {"stage": "downloading", "connected": True}}
        return {"local": [], "downloads": [row], "downloads_error": None, "network": None, "indexing": False}

    return answer


def test_one_account_holds_at_most_three_and_150_holds_cost_a_bounded_number_of_answers() -> None:
    # The pentest's 150 concurrent holds from one member, on an answer that doesn't change (2 s instead of 10 s).
    # Day 35 (CI 4538, #479): "answered at once" used to check `waited < 0.2`, which CFS throttling on a loaded CI host
    # crossed on unheld asks. Now it reads structure: at most ACCOUNT_HOLDS open at once, all 147 refused asks finish
    # while all 3 holds are still open (before any held ask re-polls), and the 3 held asks stay open for the wait.
    state = SimpleNamespace(qbit=_Qbit())
    calls: list[float] = []
    peak = 0
    stable = _stable(calls)
    wait = 2.0

    async def answer() -> dict[str, Any]:
        nonlocal peak
        peak = max(peak, sum(watch._holds(state).values()))
        return await stable()

    async def run() -> list[tuple[dict[str, Any], int, int]]:
        version = (await watch.held_availability(state, answer, 0, ""))["version"]
        calls.clear()

        async def ask() -> tuple[dict[str, Any], int, int]:
            got = await watch.held_availability(state, answer, wait, version, (), account="rowan")
            return got, sum(watch._holds(state).values()), len(calls)

        return await asyncio.gather(*(ask() for _ in range(150)))

    results = asyncio.run(run())
    assert peak == watch.ACCOUNT_HOLDS == 3
    refused = [(g, seen_calls) for g, open_holds, seen_calls in results if open_holds == watch.ACCOUNT_HOLDS]
    held = [g for g, open_holds, _ in results if open_holds < watch.ACCOUNT_HOLDS]
    assert len(held) == 3 and len(refused) == 147
    assert all(g["waited"] >= wait - 0.05 for g in held)
    assert all(seen_calls == 150 for _, seen_calls in refused)  # answered once, before any held ask re-polled
    # Before: every hold looked 4 times a second, 150 * (2 / 0.25 + 1) = 1,350 whole answers. Now 147 answered
    # once, and each of the 3 held ones about once a second plus its deadline.
    per_hold = wait / watch.FULL_LOOK_EVERY + 2
    assert len(calls) <= 147 + 3 * per_hold, len(calls)
    assert watch._holds(state) == {}  # every hold gave its place back


def test_a_held_ask_on_an_answer_that_doesnt_move_recomputes_it_about_once_a_second() -> None:
    state = SimpleNamespace(qbit=_Qbit())
    calls: list[float] = []
    answer = _stable(calls)

    async def run() -> dict[str, Any]:
        version = (await watch.held_availability(state, answer, 0, ""))["version"]
        calls.clear()
        return await watch.held_availability(state, answer, 3.0, version, (DIGEST,), account="rowan")

    got = asyncio.run(run())
    assert got["waited"] >= 2.95
    # Was 13 (every 0.25 s); now at 0, ~1, ~2 and the deadline's (its numbers are current).
    assert 3 <= len(calls) <= 5, len(calls)


def test_other_accounts_are_still_held_and_the_server_holds_twelve_in_all() -> None:
    state = SimpleNamespace(qbit=_Qbit())
    calls: list[float] = []
    answer = _stable(calls)

    async def run() -> dict[str, list[float]]:
        version = (await watch.held_availability(state, answer, 0, ""))["version"]
        # 18 asks: member B's extra 3 are not held, then member M, member D and kid fill the server's 12; a fifth
        # account waits.
        accounts = ["rowan"] * 6 + ["ellis"] * 3 + ["dad"] * 3 + ["kid"] * 3 + ["guest"] * 3
        got = await asyncio.gather(*(watch.held_availability(state, answer, 0.6, version, (), account=a)
                                     for a in accounts))
        out: dict[str, list[float]] = {}
        for a, g in zip(accounts, got, strict=True):
            out.setdefault(a, []).append(g["waited"])
        return out

    waited = asyncio.run(run())
    held = {a: sum(w >= 0.55 for w in ws) for a, ws in waited.items()}
    assert held == {"rowan": 3, "ellis": 3, "dad": 3, "kid": 3, "guest": 0}, waited
    assert watch.SERVER_HOLDS == 12 and all(w < 0.2 for w in waited["guest"])


class _Clock:
    """A clock that moves only when the held ask sleeps: ``time`` for watch and partial, with ``monotonic`` replaced."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


class _Sleeps:
    """``asyncio`` for watch, whose ``sleep`` moves the clock by what it was asked and yields once, at once."""

    def __init__(self, clock: _Clock) -> None:
        self.clock = clock

    async def sleep(self, seconds: float) -> None:
        self.clock.now += seconds
        await asyncio.sleep(0)

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)


def test_a_normal_play_hold_answers_at_the_first_look_after_the_opening_lands(monkeypatch) -> None:
    # The day-2 hand-off: the opening lands 1.3 s into a 5 s hold, between whole answers. The cheap look sees the
    # piece map change at the next HOLD_POLL and recomputes the answer then.
    # Day 50 (TV's preflight, load 41): this read the wall clock (`< 0.3` s after the landing) and the busy PC took
    # 0.32 s. The clock is now fake and moves only by the hold's own sleeps, so the answer must come at the first look
    # after the landing (1.5 s), whatever the PC's speed; an ask that waited for its next whole answer (2.0 s) fails.
    clock = _Clock()
    monkeypatch.setattr(watch, "time", clock)
    monkeypatch.setattr(partial, "time", clock)
    monkeypatch.setattr(watch, "asyncio", _Sleeps(clock))
    state = SimpleNamespace(qbit=_Qbit(clock=clock.monotonic))
    calls: list[float] = []
    answer = _streaming(state, calls)

    async def run() -> tuple[dict[str, Any], float, float]:
        version = (await watch.held_availability(state, answer, 0, ""))["version"]
        state.qbit.at = clock.now + 1.3
        got = await watch.held_availability(state, answer, 5.0, version, (DIGEST,), account="rowan")
        return got, clock.now, state.qbit.at

    got, done, landed = asyncio.run(run())
    assert got["downloads"][0]["stream"]["ready"] is True
    assert 0 <= done - landed <= watch.HOLD_POLL, done - landed  # 0.2: the look at 1.5 s, not the answer at 2.0 s
    assert len(calls) <= 5  # 0, ~1, the landing look (and the first ask's own)


def test_a_failing_answer_gives_its_place_back() -> None:
    state = SimpleNamespace(qbit=_Qbit())
    looks = 0

    async def answer() -> dict[str, Any]:
        nonlocal looks
        looks += 1
        if looks > 1:
            raise RuntimeError("the database went away")
        return {"local": [], "downloads": [], "downloads_error": None, "network": None, "indexing": False}

    async def run() -> None:
        version = (await watch.held_availability(state, answer, 0, ""))["version"]
        with contextlib.suppress(RuntimeError):
            await watch.held_availability(state, answer, 1.0, version, (), account="rowan")

    asyncio.run(run())
    assert watch._holds(state) == {}


def test_route_one_members_extra_holds_are_answered_at_once(authed, family) -> None:  # noqa: F811
    # Day 33 (CI runs 4457, 4459 and 4461, waited [0.02, 0.02, 0.6, 1.5, 1.5, 1.5]): this used to tell an ask answered at
    # once from a held one by the clock (`waited < 0.5` after a 0.4 s sleep), and on a loaded worker one unheld answer
    # (it computes the whole title answer itself) took 0.6 s. The cap is now read where it lives, the open holds, and the
    # held asks wait so long that only the cap, never the clock, separates the two groups.
    state = authed.app.state.cs  # type: ignore[attr-defined]
    wait = 3  # s: far longer than an answer takes on a loaded worker
    version = family.get(AVAILABILITY).json()["version"]
    out: list[Any] = []
    asks = [threading.Thread(target=lambda: out.append(family.get(AVAILABILITY, params={"wait": wait, "since": version})))
            for _ in range(6)]
    for t in asks:
        t.start()
    # The three past the member's cap come back while the three under it are still held.
    assert wait_until(lambda: len(out) >= 3, 15) and sum(watch._holds(state).values()) == watch.ACCOUNT_HOLDS
    admin = authed.get(AVAILABILITY).json()["version"]
    held_admin = authed.get(AVAILABILITY, params={"wait": 1, "since": admin}).json()  # another account: held
    assert held_admin["waited"] >= 1
    for t in asks:
        t.join(30)
    assert all(r.status_code == 200 for r in out) and len(out) == 6
    ms = sorted(round(r.json()["waited"] * 1000) for r in out)
    assert all(m < wait * 500 for m in ms[:3]) and all(m >= wait * 1000 for m in ms[3:]), ms  # 3 at once, 3 held
    assert watch._holds(state) == {}
