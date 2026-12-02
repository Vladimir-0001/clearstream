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
from types import SimpleNamespace
from typing import Any

from app import partial, watch
from app.partial import HAVE
from tests.test_watch_member_view import AVAILABILITY, family  # noqa: F401 - fixture

DIGEST = "a" * 40


class _Qbit:
    """qBittorrent for ``held_availability`` alone: a torrent list, and a piece map that is complete from ``at``."""

    def __init__(self, pieces: int = 8, at: float = float("inf")) -> None:
        self.pieces, self.at = pieces, at
        self.listed = [{"hash": DIGEST, "state": "downloading", "progress": 0.01, "num_seeds": 3, "priority": 1}]

    async def torrents(self) -> list[dict[str, Any]]:
        return self.listed

    async def piece_states(self, digest: str) -> list[int]:
        if time.monotonic() >= self.at:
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
    state = SimpleNamespace(qbit=_Qbit())
    calls: list[float] = []
    answer = _stable(calls)
    wait = 2.0

    async def run() -> list[dict[str, Any]]:
        version = (await watch.held_availability(state, answer, 0, ""))["version"]
        calls.clear()
        peak: list[int] = []

        async def watch_holds() -> None:
            while True:
                peak.append(sum(watch._holds(state).values()))
                await asyncio.sleep(0.05)

        watcher = asyncio.ensure_future(watch_holds())
        got = await asyncio.gather(*(watch.held_availability(state, answer, wait, version, (), account="rowan")
                                     for _ in range(150)))
        watcher.cancel()
        assert max(peak) == watch.ACCOUNT_HOLDS == 3
        return got

    got = asyncio.run(run())
    held = [g for g in got if g["waited"] >= wait - 0.05]
    assert len(held) == 3 and all(g["waited"] < 0.2 for g in got if g not in held)  # the rest answered at once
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
        # 18 asks: rowan's extra 3 are not held, then ellis, dad and kid fill the server's 12; a fifth account waits.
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


def test_a_normal_play_hold_answers_within_0_3_s_of_the_opening_landing() -> None:
    # The day-2 hand-off: the opening lands 1.3 s into a 5 s hold, between whole answers. The cheap look sees the
    # piece map change at the next HOLD_POLL and recomputes the answer then.
    state = SimpleNamespace(qbit=_Qbit())
    calls: list[float] = []
    answer = _streaming(state, calls)

    async def run() -> tuple[dict[str, Any], float, float]:
        version = (await watch.held_availability(state, answer, 0, ""))["version"]
        started = time.monotonic()
        state.qbit.at = started + 1.3
        got = await watch.held_availability(state, answer, 5.0, version, (DIGEST,), account="rowan")
        return got, time.monotonic(), state.qbit.at

    got, done, landed = asyncio.run(run())
    assert got["downloads"][0]["stream"]["ready"] is True
    assert 0 <= done - landed < 0.3, done - landed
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
    version = family.get(AVAILABILITY).json()["version"]
    out: list[Any] = []
    asks = [threading.Thread(target=lambda: out.append(family.get(AVAILABILITY, params={"wait": 1.5,
                                                                                         "since": version})))
            for _ in range(6)]
    for t in asks:
        t.start()
    time.sleep(0.4)
    admin = authed.get(AVAILABILITY).json()["version"]
    started = time.monotonic()
    held_admin = authed.get(AVAILABILITY, params={"wait": 0.5, "since": admin}).json()  # another account: held
    assert held_admin["waited"] >= 0.45 and time.monotonic() - started >= 0.45
    for t in asks:
        t.join(10)
    waited = sorted(r.json()["waited"] for r in out)
    assert all(r.status_code == 200 for r in out)
    assert sum(w >= 1.45 for w in waited) == 3 and sum(w < 0.5 for w in waited) == 3, waited
    assert watch._holds(authed.app.state.cs) == {}  # type: ignore[attr-defined]
