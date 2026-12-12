"""Day 27, presence channels (docs/SECURITY.md "Day 27: presence channels (owner-permitted, mitigated)").

The owner allows a member to learn that someone else is browsing or pressing now, never what, and asked for those
channels to be shrunk until they are noise (2026-11-27: "think how SSH sends random timing back"). Member A is the
administrator (``client``), member B is ``kid``. Every test counts work (qBittorrent's calls, adds, removals) or reads
answers, never wall-clock time; the attacker test runs the greedy layer on a clock of its own.

Also the desk's flag-on blockers of the greedy layer (docs/GET-AND-PLAY.md "Greedy: before CLEARSTREAM_GREEDY is
turned on", items 3, 4 and 6) and the race's shared budgets."""

from __future__ import annotations

import asyncio
import json
import os
import random
import threading
from collections import Counter
from types import SimpleNamespace
from typing import Any

import pytest

from app import greedy, race
from app.qbit import QbitUnavailable
from tests.helpers import wait_until
from tests.test_accounts import create, member
from tests.test_d27_greedy import PLAY, URL, _fresh, _on, _press, _seen, _top, fake_qbit, film  # noqa: F401


def _kid(client: Any) -> Any:
    create(client, "kid")
    return member(client, "kid")


def _settle(layer: greedy.Greedy) -> None:
    wait_until(lambda: not layer._tasks, 5)


def _reset(layer: greedy.Greedy, fake_qbit: Any, client: Any) -> None:
    """A fresh household (works on the layer as it was before day 27's presence work too)."""
    _settle(layer)
    for name in ("_warms", "_lost", "_browsed", "_watching", "_starting", "_claimed"):  # (day 29 P0: _claimed)
        store = getattr(layer, name, None)
        if store is not None:
            store.clear()
    fake_qbit.torrents.clear()
    fake_qbit.forms.clear()
    _fresh(client)


# ------------------------------------------------------------------ G2: another account's lookup never waits on it


def test_a_s_play_lookup_never_waits_on_the_removal_of_b_s_warm(film, fake_qbit,  # noqa: F811
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """B holds a warm. A's Play lookup removes it, but in the background: A's lookup answers while qBittorrent's removal
    is still held (before: A's lookup waited for it, so A's lookup time said that someone else had a warm)."""
    client = film.client
    layer = _on(client)
    kid = _kid(client)
    kid.get(URL, params=PLAY)
    assert wait_until(lambda: "kid" in layer._warms, 5)
    b_warm = layer._warms["kid"].info_hash
    held = threading.Event()
    real = layer.qbit.delete

    async def delete(hashes: list[str], *, delete_files: bool) -> None:
        await asyncio.to_thread(held.wait, 10)  # qBittorrent's removal held until A's lookup has answered
        await real(hashes, delete_files=delete_files)

    monkeypatch.setattr(layer.qbit, "delete", delete)
    answered: list[int] = []
    asking = threading.Thread(target=lambda: answered.append(client.get(URL, params=PLAY).status_code), daemon=True)
    asking.start()
    try:
        assert wait_until(lambda: answered, 5) == [200], "before: A's lookup waited on B's warm's removal"
    finally:
        held.set()
        asking.join(10)
    assert wait_until(lambda: "kid" not in layer._warms and not getattr(layer, "_removing", ()), 5)
    assert ("delete", {"hashes": b_warm, "deleteFiles": "true"}) in fake_qbit.forms, "B's warm went all the same"


# ------------------------------------------------------------------ G3: a press does the same work either way


def test_a_s_press_does_the_same_qbittorrent_work_whether_or_not_b_warmed_that_copy(  # noqa: F811
        film, fake_qbit) -> None:
    """A presses a copy (a chooser Download: no Play lookup of A's first). With B's warm of that very copy, it goes
    before A's add; without one, a dummy removal does the same calls (OpenSSH's dummy hash for an unknown user).
    Before: A's press removed and waited only when someone else had a warm, so A's press time told."""
    client = film.client
    layer = _on(client)
    kid = _kid(client)
    release = _top(client)

    def a_press(b_warmed: bool) -> tuple[Counter[str], int, bool]:
        _reset(layer, fake_qbit, client)
        if b_warmed:
            kid.get(URL, params=PLAY)
            assert wait_until(lambda: "kid" in layer._warms, 5)
            _settle(layer)
        _fresh(client)
        forms, calls = len(fake_qbit.forms), len(fake_qbit.calls)
        pressed = _press(client, release)
        work = Counter(a for a, _ in fake_qbit.forms[forms:])
        reads = sum(1 for c in fake_qbit.calls[calls:] if c.endswith("/torrents/info"))
        mine = fake_qbit.torrents[pressed["info_hash"]]
        return work, reads, bool(pressed["joined"]) or mine["save_path"] != "/downloads"

    with_b, with_reads, met = a_press(True)
    alone, alone_reads, met_alone = a_press(False)
    assert not met and not met_alone, "A's press is its own fresh add at the save path either way"
    assert with_b == alone and with_reads == alone_reads, (with_b, with_reads, alone, alone_reads)
    assert with_b["delete"] == 1 and with_b["add"] == 1


# ------------------------------------------------------------------ G1: the attacker


class Clock:
    def __init__(self) -> None:
        self.t = 100_000.0

    def monotonic(self) -> float:
        return self.t


def _attacker(film: Any, fake_qbit: Any, monkeypatch: pytest.MonkeyPatch, scenario: str, trials: int,
              seed: int = 27) -> dict[str, Any]:
    """B opens the film's sheet and presses Play ``tau`` s later, ``trials`` times. In half the trials (drawn at
    random) A opens titles too: Play lookups at random times, 1 every 30 s on average, from 120 s before B's sheet to
    B's press. B sees its own press's answer and work (whether it adopted a warm, which is what makes it fast, and
    the qBittorrent calls it made). The best classifier on those (the majority label of each distinct observation,
    fitted on the trials themselves, which flatters it) says whether A was browsing; 0.5 is no information."""
    from app.routers import torrents

    clock = Clock()
    monkeypatch.setattr(torrents, "GUARD_CAP", 10_000)  # PT-68's guards outlive each trial's cleared fake
    monkeypatch.setattr(greedy, "time", SimpleNamespace(monotonic=clock.monotonic))
    monkeypatch.setattr(greedy, "random", random.Random(seed), raising=False)  # (the retry's jitter, seeded)
    client = film.client
    layer = _on(client)
    kid = _kid(client)
    release = _top(client)
    rng = random.Random(seed)
    labels = [i % 2 == 1 for i in range(trials)]
    rng.shuffle(labels)
    seen: Counter[tuple[bool, Any]] = Counter()
    fast = Counter()

    def tick_to(at: float) -> None:
        while clock.t + greedy.TEND <= at:
            clock.t += greedy.TEND
            _fresh(client)
            client.portal.call(layer.tend)
            _settle(layer)
        clock.t = at

    for with_a in labels:
        tau = rng.uniform(0.5, 3.0) if scenario == "tv" else rng.uniform(5.0, 60.0)
        times, at = [], -120.0
        while with_a:
            at += rng.expovariate(1 / 30.0)
            if at >= tau:
                break
            times.append(at)
        _reset(layer, fake_qbit, client)
        clock.t += 1000.0
        base = clock.t
        for at in [t for t in times if t < 0]:
            tick_to(base + at)
            client.get(URL, params=PLAY)
            _settle(layer)
        tick_to(base)
        kid.get(URL, params=PLAY)
        _settle(layer)
        for at in [t for t in times if t >= 0]:
            tick_to(base + at)
            client.get(URL, params=PLAY)
            _settle(layer)
        tick_to(base + tau)
        _fresh(client)
        forms = len(fake_qbit.forms)
        pressed = _press(kid, release)
        work = Counter(a for a, _ in fake_qbit.forms[forms:])
        adopted = work["add"] == 0
        seen[(with_a, (adopted, tuple(sorted(work.items())), bool(pressed["joined"])))] += 1
        fast[with_a] += adopted
    observations = {obs for _, obs in seen}
    right = sum(max(seen[(True, o)], seen[(False, o)]) for o in observations)
    half = trials // 2
    return {"scenario": scenario, "trials": trials, "accuracy": right / trials,
            "fast_alone": fast[False] / (trials - half), "fast_with_a": fast[True] / half}


def _report(result: dict[str, Any]) -> None:
    print(f"presence-attacker: {json.dumps(result)}")  # (pytest -s shows it: SECURITY.md's numbers)


TRIALS = int(os.environ.get("PRESENCE_TRIALS", "16"))


def test_the_attacker_on_quick_presses_is_near_chance(  # noqa: F811
        film, fake_qbit, monkeypatch: pytest.MonkeyPatch) -> None:
    """The TV's Get & play: the press 0.5-3 s after the lookup. Before: B's press was warm only if nobody else had
    looked anything up in the 120 s before (QUIET), so the attacker was right every time (1.0). Now A's lookups
    before B's sheet change nothing for B; only one within B's own seconds does."""
    result = _attacker(film, fake_qbit, monkeypatch, "tv", TRIALS)
    _report(result)
    assert result["accuracy"] <= 0.65, result
    assert result["fast_alone"] == 1.0, result


def test_the_attacker_on_title_sheets_learns_less(  # noqa: F811
        film, fake_qbit, monkeypatch: pytest.MonkeyPatch) -> None:
    """The web's title sheet: the press 5-60 s after the lookup. A Play lookup of A's while B reads the sheet still
    removes B's warm (it must, whatever A opened: the same copy can't be warmed twice), so some information remains,
    but A's browsing before B's sheet no longer counts. Before: 1.0."""
    result = _attacker(film, fake_qbit, monkeypatch, "sheet", TRIALS)
    _report(result)
    assert result["accuracy"] <= 0.9375, result
    assert result["fast_alone"] == 1.0, result


# ------------------------------------------------------------------ the restart, the next episode


def test_b_s_warm_lost_to_a_s_lookup_starts_again_once_a_s_is_gone(film, fake_qbit,  # noqa: F811
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """A's Play lookup removes B's warm; it starts again RETRY later, once A's own warm has gone (A pressed), while B
    may still press: B's press adopts it. A start never removes another's warm, so two sheets don't take turns."""
    monkeypatch.setattr(greedy, "RETRY", (0.0, 0.0))
    client = film.client
    layer = _on(client)
    _kid(client)
    release = _top(client)
    other = {**release, "magnet_url": "magnet:?xt=urn:btih:" + "cd" * 20, "title": "Another film's copy"}
    layer._starting["kid"] = token = object()
    client.portal.call(layer._start, "kid", ("movie", "tt0000002", None, None), "sheet", other, token)
    assert "kid" in layer._warms, "B's warm of another film"
    client.get(URL, params=PLAY)
    assert wait_until(lambda: "admin" in layer._warms and "kid" not in layer._warms, 5)
    _settle(layer)
    client.portal.call(layer.tend)
    _settle(layer)
    assert "kid" not in layer._warms and "kid" in layer._lost, "A's warm is there: B's waits"
    assert _press(client, release)["joined"] is False and "admin" not in layer._warms, "A pressed: A's adopted"
    _fresh(client)
    client.portal.call(layer.tend)
    assert wait_until(lambda: "kid" in layer._warms, 5), "before: B's warm never came back"
    assert not layer._lost


def test_b_s_lookup_and_press_are_the_same_whether_or_not_a_has_a_next_warm(film, fake_qbit) -> None:  # noqa: F811
    """A plays an episode near its end, so A has a next-episode warm. B's Play lookup and press: the same answers and
    the same qBittorrent work for B's press whether A has one or not, nothing of it in B's Downloads or availability,
    and it holds no download slot (force-started). B can't tell that someone is near the end of an episode."""
    client = film.client
    layer = _on(client)
    kid = _kid(client)
    release = _top(client)
    other = {**release, "magnet_url": "magnet:?xt=urn:btih:" + "4e" * 20, "title": "The next episode's copy"}

    def b_session(a_next: bool) -> tuple[Any, ...]:
        _reset(layer, fake_qbit, client)
        if a_next:
            layer._starting["admin"] = token = object()
            client.portal.call(layer._start, "admin", ("series", "tt0000004", 1, 4), "next", other, token)
            assert fake_qbit.torrents["4e" * 20]["state"] == "forcedDL", "outside the queue: no slot"
        seen = _seen(kid)
        answer = kid.get(URL, params=PLAY).json()
        assert wait_until(lambda: "kid" in layer._warms, 5)
        _settle(layer)
        _fresh(client)
        forms = len(fake_qbit.forms)
        pressed = _press(kid, release)
        work = Counter(a for a, _ in fake_qbit.forms[forms:])
        return seen, answer, work, pressed["joined"], set(pressed) - {"info_hash"}

    assert b_session(True) == b_session(False)


# ------------------------------------------------------------------ the desk's flag-on blockers


def test_a_warm_is_added_stopped_and_force_started_so_it_holds_no_download_slot(film, fake_qbit) -> None:  # noqa: F811
    """Item 6: a warm never takes one of qBittorrent's 3 download slots from a family download. It is added stopped
    and force-started (outside the queue). Adopted, force start goes off and it takes Play's own queue place, where the
    Play wait force-starts it under its own tag."""
    client = film.client
    layer = _on(client)
    release = _top(client)
    client.get(URL, params=PLAY)
    assert wait_until(lambda: "admin" in layer._warms, 5)
    add = next(f for a, f in fake_qbit.forms if a == "add")
    assert add.get("stopped") == "true", "before: added running, in the queue"
    digest = layer._warms["admin"].info_hash
    # Day 37 (flake team; CI 4419, 5287): the warm is tracked (``_warms``) before its force start is sent
    # (greedy.py ``_start``), so the test waits for that call itself, not for the tracking.
    assert wait_until(lambda: ("setForceStart", {"hashes": digest, "value": "true"}) in fake_qbit.forms, 5)
    assert fake_qbit.torrents[digest]["state"] == "forcedDL"
    forms = len(fake_qbit.forms)
    _press(client, release)
    after = [(a, f.get("value")) for a, f in fake_qbit.forms[forms:]]
    assert ("setForceStart", "false") in after and ("topPrio", None) in after
    assert after.index(("setForceStart", "false")) < after.index(("removeTags", None))


def test_a_warm_whose_removal_failed_is_removed_again_and_never_fails_another_member_s_press(  # noqa: F811
        film, fake_qbit, monkeypatch: pytest.MonkeyPatch) -> None:
    """Item 3: B's Play lookup removes A's warm, and qBittorrent's removal fails. The warm is tagged and tracked by
    nothing. B's press of that very copy removes it first and is a fresh add (before: qBittorrent answered "Fails."
    and B's press failed, which showed what A had opened); a round of ``tend`` removes any such copy too."""
    client = film.client
    layer = _on(client)
    kid = _kid(client)
    release = _top(client)
    real = layer.qbit.delete
    failing = [True]

    async def delete(hashes: list[str], *, delete_files: bool) -> None:
        if failing and failing.pop():
            raise QbitUnavailable("qBittorrent is not responding")
        await real(hashes, delete_files=delete_files)

    client.get(URL, params=PLAY)
    assert wait_until(lambda: "admin" in layer._warms, 5)
    digest = layer._warms["admin"].info_hash
    monkeypatch.setattr(layer.qbit, "delete", delete)
    monkeypatch.setattr(greedy, "eligible", lambda found, *, packs=False: None)  # B's lookup warms nothing of its own
    kid.get(URL, params=PLAY)
    assert wait_until(lambda: not failing and "admin" not in layer._warms, 5)
    _settle(layer)
    assert digest in fake_qbit.torrents, "the failed removal left it, tracked by nothing"
    resp = kid.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "title": release["title"],
        "attest_rights": True})
    assert resp.status_code == 201, resp.text
    assert resp.json()["joined"] is False and fake_qbit.torrents[digest]["save_path"] == "/downloads"
    # another untracked one, saved as warms are (desk: a TAG outside .cs-warm/ is never removed): the next round
    fake_qbit.torrents[digest].update(tags=greedy.TAG, save_path="/downloads/.cs-warm/9")
    _fresh(client)
    client.portal.call(layer.tend)
    assert digest not in fake_qbit.torrents


def test_a_member_whose_changes_qbittorrent_refuses_still_removes_another_s_warm(film, fake_qbit) -> None:  # noqa: F811
    """Item 3: a removal runs as no account. B's account is one whose qBittorrent changes are refused (beta's
    ``readonly_accounts``); B's Play lookup still removes A's warm (before: refused, and left hidden, downloading)."""
    client = film.client
    layer = _on(client)
    kid = _kid(client)
    client.get(URL, params=PLAY)
    assert wait_until(lambda: "admin" in layer._warms, 5)
    digest = layer._warms["admin"].info_hash
    client.app.state.cs.qbit.readonly_accounts = "kid"
    kid.get(URL, params=PLAY)
    assert wait_until(lambda: digest not in fake_qbit.torrents, 5)


def test_beta_never_runs_the_greedy_layer(film) -> None:
    """Item 4: with qBittorrent automation off (beta), nothing would limit or expire a warm: no layer at all."""
    state = film.client.app.state.cs
    state.settings = state.settings.model_copy(update={"greedy": True, "qbit_automation": False})
    assert greedy.of(state) is None
    assert film.client.portal.call(greedy.sweep_left, state) == 0


# ------------------------------------------------------------------ the race's budgets


def test_b_s_presses_never_end_a_s_race_or_push_out_its_pending_add(monkeypatch: pytest.MonkeyPatch) -> None:
    """Caps at one. A's Play add is pending, then raced; B's adds and races come after. A's pending add is still raced
    and A's race still runs (before: one shared list, so B's press ended A's race: no reserve, no hand-over, its
    partners left in qBittorrent). Each account's own oldest goes past its own budget, ended properly."""
    monkeypatch.setattr(race, "PENDING_KEPT", 1)
    monkeypatch.setattr(race, "RACES_KEPT", 1)
    order = [{"title": "lead", "tier": "1080"}, {"title": "partner", "tier": "720"}]
    monkeypatch.setattr(race, "_lookup", lambda state, r, entry: (order, order[0]))
    monkeypatch.setattr(race, "partners", lambda found, lead: [order[1]])
    started: list[str] = []
    ended: list[str] = []

    async def start(state: Any, r: Any, chosen: list[dict[str, Any]]) -> None:
        started.append(r.handle)

    def end(state: Any, r: Any, drop: bool) -> None:
        r.ended = True
        ended.append(r.handle)

    monkeypatch.setattr(race, "_start", start)
    monkeypatch.setattr(race, "_end", end)
    state = SimpleNamespace(settings=SimpleNamespace(race=True, qbit_automation=True))
    a, b1, b2 = "a" * 40, "b" * 40, "c" * 40

    async def presses() -> None:
        race.note_add(state, "member-a", a, {"title": "lead"})
        race.note_add(state, "member-b", b1, {"title": "lead"})
        race.pressed(state, "member-a", "movie", "tt1", {a})
        race.pressed(state, "member-b", "movie", "tt1", {b1})
        race.note_add(state, "member-b", b2, {"title": "lead"})
        race.pressed(state, "member-b", "movie", "tt1", {b2})
        await asyncio.sleep(0)

    asyncio.run(presses())
    # Day 28 round 3: the race is lazy, so a press arms its race (in ``_races``, its partners chosen) and ``_start``
    # runs only once the press's own copy looks slow; "raced" is "armed" here.
    assert a in race._races(state) and race._races(state)[a].chosen, \
        "before: B's add pushed A's pending add out, so A's press was never raced"
    assert not race._races(state)[a].ended, "B's presses never end A's race"
    assert ended == [b1], "B's own oldest race went, ended properly, past B's budget"
    assert race.mine(state, "member-a", "movie", "tt1")
