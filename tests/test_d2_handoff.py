"""Day 2, hand-off (docs/PLAY-NOW.md "Day 2: hand-off"): Play's availability ask held until the answer changes.

Play asked about once a second and the NAS reuses qBittorrent's answers for 1 s, so the player opened about 0.55 s
after the opening was on disk. An ask that names the answer it has (``since``, that answer's ``version``) with
``wait`` is now held until the answer changes, looking every HOLD_POLL with piece maps that fresh; ``plan=true``
adds the player's playback plan and resume point for a stream that can play."""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest

from app import partial, watch
from app.routers import entertainment, media
from app.watch import answer_version
from tests.test_watch_member_view import AVAILABILITY, THEIRS, family  # noqa: F401 - fixture

DIGEST = "a" * 40


def _row(**extra: Any) -> dict[str, Any]:
    return {"hash": DIGEST, "phase": "downloading", "label": "Downloading", "progress": 0.01, "dlspeed": 3_000_000,
            "media_ids": [], "stream": {"media": {"id": 9, "size": 2**31}, "ready": False, "fraction": 0.004},
            "wait": {"stage": "downloading", "connected": True, "peers": 4, "age": 12}, **extra}


def _answer(*rows: dict[str, Any], local: tuple[int, ...] = ()) -> dict[str, Any]:
    return {"local": [{"media": {"id": i}} for i in local], "downloads": list(rows), "downloads_error": None,
            "network": None, "indexing": False, "checked_at": time.time()}


def test_the_version_ignores_what_moves_every_second_and_follows_every_step() -> None:
    base = answer_version(_answer(_row()))
    moving = _row(progress=0.02, dlspeed=1, eta=99)
    moving["stream"] = {**moving["stream"], "fraction": 0.009}
    moving["wait"] = {**moving["wait"], "age": 13, "peers": 9}
    assert answer_version(_answer(moving)) == base  # percentages, speed and age: the deadline brings them
    ready = _row()
    ready["stream"] = {**ready["stream"], "ready": True}
    stalled = _row(wait={"stage": "stalled", "connected": False})
    changed = [
        _answer(ready), _answer(stalled), _answer(_row(phase="error", label="Nobody is sharing this copy right now")),
        _answer(_row(stream=None)), _answer(), _answer(_row(), local=(4,)), _answer(_row(), _row(hash="b" * 40)),
        _answer(_row(kept=True)), {**_answer(_row()), "network": {"status": "disconnected", "reachable": False}},
    ]
    versions = {answer_version(a) for a in changed}
    assert base not in versions and len(versions) == len(changed)
    assert len(base) == 16 and int(base, 16) >= 0


def test_an_ask_without_since_is_answered_at_once_with_its_version(authed, family, fake_qbit) -> None:  # noqa: F811
    started = time.monotonic()
    first = authed.get(AVAILABILITY, params={"wait": 5}).json()
    assert time.monotonic() - started < 1.5 and first["waited"] < 0.5  # nothing to hold on
    assert first["version"] == answer_version(first)
    old = authed.get(AVAILABILITY).json()  # an older page: same answer, two more keys it ignores
    assert old["downloads"][0]["hash"] == THEIRS and "plans" not in old


def test_an_ask_naming_the_current_answer_is_held_until_wait_runs_out(authed, family, fake_qbit) -> None:  # noqa: F811
    version = authed.get(AVAILABILITY).json()["version"]
    started = time.monotonic()
    held = authed.get(AVAILABILITY, params={"wait": 1, "since": version}).json()
    took = time.monotonic() - started
    assert 0.95 <= took < 2.5, took
    assert held["version"] == version and held["waited"] >= 0.95
    # A stale version (the page's answer is older than what is there now) is answered at once.
    started = time.monotonic()
    assert authed.get(AVAILABILITY, params={"wait": 5, "since": "0" * 16}).json()["version"] == version
    assert time.monotonic() - started < 1.5


def test_a_held_ask_ends_as_soon_as_a_step_changes(authed, family, fake_qbit) -> None:  # noqa: F811
    version = authed.get(AVAILABILITY).json()["version"]

    def stall() -> None:
        fake_qbit.torrents[THEIRS].update(state="stalledDL", num_seeds=0, dlspeed=0)

    timer = threading.Timer(0.4, stall)
    timer.start()
    started = time.monotonic()
    held = authed.get(AVAILABILITY, params={"wait": 8, "since": version}).json()
    took = time.monotonic() - started
    timer.join()
    # qBittorrent's torrent list is reused for 1 s, then the next look (every HOLD_POLL) sees the stall.
    assert took < 2.0, took
    assert held["version"] != version and held["downloads"][0]["phase"] == "stalled"


def test_while_held_no_database_connection_is_kept_and_other_asks_are_answered(authed, family, fake_qbit,  # noqa: F811
                                                                              monkeypatch) -> None:
    db = authed.app.state.cs.db  # type: ignore[attr-defined]
    borrowed: list[int] = []
    sleep = asyncio.sleep

    async def watched(delay: float, *args: Any, **kwargs: Any) -> Any:
        borrowed.append(db._borrowed)
        return await sleep(delay, *args, **kwargs)

    monkeypatch.setattr(watch.asyncio, "sleep", watched)
    version = authed.get(AVAILABILITY).json()["version"]
    out: dict[str, Any] = {}
    held = threading.Thread(target=lambda: out.update(r=authed.get(AVAILABILITY, params={"wait": 2, "since": version})))
    held.start()
    time.sleep(0.3)
    started = time.monotonic()
    assert authed.get("/api/auth/session").status_code == 200  # the event loop is free while the ask is held
    assert authed.get(AVAILABILITY).status_code == 200
    quick = time.monotonic() - started
    held.join()
    assert out["r"].status_code == 200 and out["r"].json()["waited"] >= 1.9
    assert quick < 1.0, quick
    assert len(borrowed) >= 5 and set(borrowed) == {0}, borrowed  # every look gave its connections back first


def test_wait_is_capped_and_since_is_a_version(authed, family) -> None:  # noqa: F811
    assert authed.get(AVAILABILITY, params={"wait": 11, "since": "ab"}).status_code == 422
    assert authed.get(AVAILABILITY, params={"wait": -1}).status_code == 422
    assert authed.get(AVAILABILITY, params={"since": "not-hex"}).status_code == 422
    assert authed.get(AVAILABILITY, params={"since": "a" * 17}).status_code == 422


class _Pieces:
    """``fresh`` recorded; with ``landing``, one more piece lands in the shared map at every refresh (day 3, PT-11: a
    held ask recomputes the whole answer only when a coming download's pieces change, or once a second)."""

    def __init__(self, real: Any = None) -> None:
        self.fresh_calls: list[tuple[str, float]] = []
        self.real, self.landing = real, False

    async def fresh(self, digest: str, max_age: float) -> None:
        self.fresh_calls.append((digest, max_age))
        if self.landing:
            self.real._cache[digest] = (time.monotonic(), [partial.HAVE] * len(self.fresh_calls))


@pytest.fixture
def scripted(authed, family, monkeypatch):  # noqa: F811
    """The route over scripted answers: ``answers`` are returned one per look (the last one repeats)."""
    answers: list[dict[str, Any]] = []
    looks: list[float] = []

    async def availability(state: Any, title: Any, hashes: set[str], username: str, *,
                           play: bool = False) -> dict[str, Any]:
        looks.append(time.monotonic())
        return answers.pop(0) if len(answers) > 1 else answers[0]

    monkeypatch.setattr(entertainment, "title_availability", availability)
    real = partial.gate_for(authed.app.state.cs).pieces  # type: ignore[attr-defined]
    pieces = _Pieces(real)
    monkeypatch.setattr(real, "fresh", pieces.fresh)
    return SimpleNamespace(answers=answers, looks=looks, pieces=pieces)


def test_a_stream_that_turns_ready_is_answered_within_a_look_with_fresh_piece_maps(authed, scripted) -> None:
    coming = _answer(_row())
    version = answer_version(coming)
    ready = _row()
    ready["stream"] = {**ready["stream"], "ready": True}
    scripted.answers.extend([coming, coming, coming, _answer(ready)])
    scripted.pieces.landing = True  # pieces keep landing, so every look is a whole answer
    started = time.monotonic()
    got = authed.get(AVAILABILITY, params={"wait": 5, "since": version, "hashes": DIGEST}).json()
    took = time.monotonic() - started
    assert got["downloads"][0]["stream"]["ready"] is True and got["version"] != version
    assert 3 * watch.HOLD_POLL - 0.05 <= took < 3 * watch.HOLD_POLL + 0.6, took  # the fourth look, ~0.75 s
    gaps = [b - a for a, b in zip(scripted.looks, scripted.looks[1:], strict=False)]
    assert all(watch.HOLD_POLL - 0.05 <= g < watch.HOLD_POLL + 0.3 for g in gaps), gaps
    # Every look, the first included, read piece maps at most HOLD_POLL old for the download still coming.
    assert scripted.pieces.fresh_calls.count((DIGEST, watch.HOLD_POLL)) == 4


def test_a_ready_answer_with_plan_carries_playback_info_and_the_resume_point(authed, scripted, monkeypatch) -> None:
    ready = _row()
    ready["stream"] = {**ready["stream"], "ready": True}
    scripted.answers.append(_answer(ready))
    asked: list[tuple[int, bool]] = []

    async def playback_info(media_id: int, request: Any, state: Any, session: Any, hevc: bool = False) -> dict[str, Any]:
        asked.append((media_id, hevc))
        return {"mode": "remux", "duration": 5400.0, "audio": [], "convertible": True,
                "downloading": {"fraction": 0.01, "playable_seconds": 54.0}}

    monkeypatch.setattr(media, "playback_info", playback_info)
    got = authed.get(AVAILABILITY, params={"plan": "true", "hevc": "true"}).json()
    assert asked == [(9, True)]
    plan = got["plans"]["9"]
    assert plan["info"]["mode"] == "remux" and plan["info"]["downloading"]["playable_seconds"] == 54.0
    assert plan["progress"]["position"] == 0 and plan["progress"]["server_time"] > 0  # what /api/playback/9 says
    assert "plans" not in authed.get(AVAILABILITY).json()  # only when asked (the title sheet never asks)


def test_no_plan_for_a_stream_still_coming_an_unreadable_one_or_a_slow_one(authed, scripted, monkeypatch) -> None:
    scripted.answers.append(_answer(_row()))
    calls: list[int] = []

    async def unreadable(media_id: int, request: Any, state: Any, session: Any, hevc: bool = False) -> dict[str, Any]:
        calls.append(media_id)
        return {"mode": "unreadable", "reason": "The start of this file is still downloading."}

    monkeypatch.setattr(media, "playback_info", unreadable)
    assert authed.get(AVAILABILITY, params={"plan": "true"}).json()["plans"] == {}
    assert calls == []  # not ready: not even asked
    ready = _row()
    ready["stream"] = {**ready["stream"], "ready": True}
    scripted.answers[:] = [_answer(ready)]
    assert authed.get(AVAILABILITY, params={"plan": "true"}).json()["plans"] == {}  # unreadable: the player asks
    entered, finished = threading.Event(), threading.Event()
    release = authed.portal.call(asyncio.Event)
    done: list[bool] = []

    async def slow(media_id: int, request: Any, state: Any, session: Any, hevc: bool = False) -> dict[str, Any]:
        entered.set()
        await release.wait()
        done.append(True)
        finished.set()
        return {"mode": "remux"}

    monkeypatch.setattr(media, "playback_info", slow)
    monkeypatch.setattr(entertainment, "PLAN_WAIT", 0.1)
    # The empty HTTP answer must arrive while the probe is still held, regardless of test-thread scheduling.
    # The whole-second waits only bound broken implementations; they never release the probe on a timer.
    with ThreadPoolExecutor(max_workers=1) as requests:
        answer = requests.submit(authed.get, AVAILABILITY, params={"plan": "true"})
        try:
            response = answer.result(timeout=5)
            assert response.status_code == 200 and response.json()["plans"] == {}
            assert entered.is_set() and not release.is_set() and not finished.is_set()
            assert done == [], "the response left the probe pending"
        finally:
            authed.portal.call(release.set)  # also unblock a broken handler before the request thread is joined
    assert finished.wait(5), "the probe completes after its empty HTTP answer, rather than being cancelled"
    assert done == [True]  # left running: its probe is warm when the player asks


def test_fresh_refreshes_an_old_map_only_and_leaves_the_stuck_piece_check_alone() -> None:
    calls: list[str] = []

    class Qbit:
        async def piece_states(self, digest: str) -> list[int]:
            calls.append(digest)
            return [2, 2, 1, 0]

    pieces = partial.Pieces(Qbit())

    async def run() -> None:
        await pieces.fresh(DIGEST, 0.25)
        await pieces.fresh(DIGEST, 0.25)  # under 0.25 s old: reused
        assert calls == [DIGEST]
        pieces._cache[DIGEST] = (time.monotonic() - 0.3, [0, 0, 0, 0])
        await pieces.fresh(DIGEST, 0.25)
        assert calls == [DIGEST, DIGEST] and DIGEST not in pieces._first_gap  # no stuck-piece check in fresh()
        assert await pieces.get(DIGEST) == [2, 2, 1, 0]  # the next reader gets the fresh map
        assert calls == [DIGEST, DIGEST]
        assert DIGEST in pieces._first_gap  # only get() tracks the first gap (with the reader's own first piece)

    asyncio.run(run())
