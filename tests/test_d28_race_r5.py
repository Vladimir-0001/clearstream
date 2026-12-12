"""Day 28, the race's round 5 (docs/GET-AND-PLAY.md "Round 5"; app/race.py ``observe``): the desk's BLOCKER on round 4,
at production timings. ``LAZY_BYTES_AT`` (8 s) and ``LAZY_RATE_AT`` (12 s) are production's here, never moved: round 4's
test set the 8 s to 30 s and so never saw the race wake before its 10 s end. The press's own copy is never dropped
from its race; a copy is taken for removed only after it is listed nowhere for UNLISTED_SECONDS on end; and a press's
copy never listed yet doesn't wake the race on "no bytes". The fake swarm is tests/test_d28_race_r4.py's (one that
leaves hashes out of the list, as the engine router lists a Play add late). Nothing is downloaded."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from app import race
from tests.test_d27_race import (  # noqa: F401 - _quick (autouse): the day-27 race's flag and seconds
    MB,
    VirtualClock,
    _ask,
    _hash,
    _press,
    _quick,
    _releases,
    _until,
    install_race_clock,
)
from tests.test_d28_race_r4 import HidingQbit, _offered
from tests.test_local_index import net  # noqa: F401 - the local-index fixture

# Production's lazy rule, read before any fixture patches it (``_quick`` makes the day-27 tests' race eager).
PRODUCTION = {name: getattr(race, name) for name in ("LAZY_BYTES_AT", "LAZY_BYTES", "LAZY_RATE_AT", "LAZY_RATE_FLOOR",
                                                      "LAZY_MARGIN")}


@pytest.fixture
def fake_qbit() -> HidingQbit:
    return HidingQbit()


@pytest.fixture(autouse=True)
def _production(monkeypatch, _quick, fake_qbit) -> VirtualClock:  # noqa: F811
    for name, value in PRODUCTION.items():
        monkeypatch.setattr(race, name, value)
    return install_race_clock(monkeypatch, fake_qbit)


def _asks_for(client, own: str, seconds: float, clock: VirtualClock, *, step: float = 0.5) -> None:
    """Advance ``clock`` by ``seconds`` in ``step``-sized Play asks (under IDLE_SECONDS, past _sample's 0.2 s gap)."""
    elapsed = 0.0
    _ask(client, own)
    while elapsed < seconds:
        delta = min(step, seconds - elapsed)
        clock.advance(delta)
        elapsed += delta
        _ask(client, own)


def test_a_press_s_copy_listed_late_never_wakes_the_race_and_plays_at_its_opening(
        net, fake_qbit, _production, caplog) -> None:  # noqa: F811
    """The desk's BLOCKER, the press's copy never listed for 12 s (the router lists an engine add late, up to
    PENDING_WAIT). Before: at 8 s the copy had no samples, "no bytes" woke the race and added its partners; at 10 s the
    copy was dropped; once listed and ready its stream stayed hidden, and a partner's row stood for it. Now nothing
    wakes the race on a copy never listed, and the copy plays at its opening."""
    caplog.set_level(logging.INFO, logger="app.race")
    fake_qbit.busy(1)  # the list isn't empty meanwhile
    releases = _releases(net.client)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    for t in by_tier.values():
        fake_qbit.speed[t], fake_qbit.peers[t] = 8 * MB, 3
    fake_qbit.hide.add(by_tier["1080"])
    own = _press(net.client, fake_qbit, releases[0])
    _asks_for(net.client, own, 12.5, _production)  # past LAZY_BYTES_AT (8 s), LAZY_RATE_AT (12 s) and round 4's 10 s
    assert len(fake_qbit.added_links) == 1, "no partner for a copy the engine hasn't listed yet"
    assert not [r for r in caplog.records if r.getMessage() == "race woken"]
    fake_qbit.hide.clear()  # listed now
    assert _until(lambda: fake_qbit.torrents.get(own, {}).get("state") in {"downloading", "forcedDL"},
                  step=0.02, then=fake_qbit._settle)
    row = _until(lambda: (_production.advance(0.5), _offered(net.client, own))[1], step=0.02)
    assert row and row["stream"]["media"]["rel_path"].endswith(f"{own}.mkv"), "its own copy plays at its opening"


def test_a_woken_race_s_own_copy_missing_for_a_while_still_plays_when_it_comes_back(
        net, fake_qbit, _production, caplog) -> None:  # noqa: F811
    """The 8 s wake fires first (the copy is listed, under 1 MiB at 8 s), its partners start; then the press's own copy
    is missing from the list for 11 s (an engine hiccup) and comes back with its opening in. Before: one list without
    it dropped it at once (the 10 s counted from its add), and its stream stayed hidden for good. Now it is still the
    race's own copy, judged, and plays."""
    caplog.set_level(logging.INFO, logger="app.race")
    fake_qbit.busy(1)
    releases = _releases(net.client)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    for t in by_tier.values():
        fake_qbit.speed[t], fake_qbit.peers[t] = 0.05 * MB, 3  # partners that won't have their opening for minutes
    own = by_tier["1080"]
    fake_qbit.speed[own] = 0.1 * MB  # 0.8 MB at 8 s: "no bytes"
    assert _press(net.client, fake_qbit, releases[0]) == own
    assert _until(lambda: fake_qbit.torrents.get(own, {}).get("state") in {"downloading", "forcedDL"},
                  step=0.02, then=lambda: _ask(net.client, own))

    def _wake_step() -> None:
        _production.advance(0.5)
        _ask(net.client, own)

    assert _until(lambda: len(fake_qbit.added_links) == 3, seconds=20, step=0.02, then=_wake_step), \
        "the race wakes at 8 s and its partners start"
    woke = [r for r in caplog.records if r.getMessage() == "race woken"]
    assert woke and woke[0].why == "no bytes"
    fake_qbit.hide.add(own)
    fake_qbit.speed[own] = 8 * MB  # it gets its opening while it is listed nowhere
    _asks_for(net.client, own, 11.0, _production)
    fake_qbit.hide.clear()
    row = _until(lambda: (_production.advance(0.5), _offered(net.client, own))[1], step=0.02)
    assert row and row["stream"]["media"]["rel_path"].endswith(f"{own}.mkv"), "the press's own copy plays"


def test_a_partner_missing_from_one_list_stays_in_its_race(
        net, fake_qbit, _production, monkeypatch) -> None:  # noqa: F811
    """The desk: the unlisted time counted from the copy's add, so one list without a copy older than
    UNLISTED_SECONDS dropped it at once. It counts from when the copy went missing now, the whole time."""
    monkeypatch.setattr(race, "LAZY_BYTES_AT", 0.0)  # (woken at the first ask, so the partners are there)
    monkeypatch.setattr(race, "LAZY_BYTES", float("inf"))
    monkeypatch.setattr(race, "UNLISTED_SECONDS", 2.0)
    releases = _releases(net.client)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    for t in by_tier.values():
        fake_qbit.speed[t], fake_qbit.peers[t] = 0.05 * MB, 3
    own = _press(net.client, fake_qbit, releases[0])
    assert _until(lambda: len(fake_qbit.torrents) == 3, step=0.02, then=lambda: _ask(net.client, own))
    partner = by_tier["720"]
    _asks_for(net.client, own, 3.0, _production)  # the partner is older than UNLISTED_SECONDS now
    fake_qbit.hide.add(partner)
    _asks_for(net.client, own, 1.0, _production)  # missing from a few lists, for under UNLISTED_SECONDS
    fake_qbit.hide.clear()
    _ask(net.client, own)
    r: Any = next(r for r in net.client.app.state.cs._races.values() if r.handle == own)
    assert partner in r.copies, "still the race's"


def test_a_press_s_copy_gone_without_its_let_go_never_wakes_the_race(
        net, fake_qbit, _production, caplog) -> None:  # noqa: F811
    """The desk's review of round 5: the press's own copy is never dropped, so one removed by someone else (the
    administrator's removal reaches ``let_go`` as the administrator's, which lets nothing go) kept its last samples,
    and at 8 s "no bytes" woke the race and added partners for a press that no longer existed. Now a press copy listed
    nowhere is not judged."""
    caplog.set_level(logging.INFO, logger="app.race")
    fake_qbit.busy(1)
    releases = _releases(net.client)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    for t in by_tier.values():
        fake_qbit.speed[t], fake_qbit.peers[t] = 0.1 * MB, 3  # 0.5 MB at 5 s: under LAZY_BYTES
    own = _press(net.client, fake_qbit, releases[0])
    assert _until(lambda: fake_qbit.torrents.get(own, {}).get("state") in {"downloading", "forcedDL"},
                  step=0.02, then=lambda: _ask(net.client, own))
    _asks_for(net.client, own, 5.0, _production)
    r: Any = next(r for r in net.client.app.state.cs._races.values() if r.handle == own)
    assert r.copies[own].samples, "sampled while listed before going missing"
    fake_qbit.hide.add(own)  # gone, with no let_go
    _asks_for(net.client, own, 8.0, _production)  # past LAZY_BYTES_AT (8 s) from the press
    assert len(fake_qbit.added_links) == 1, "no partner for a press copy that is gone"
    assert not [r for r in caplog.records if r.getMessage() == "race woken"]

