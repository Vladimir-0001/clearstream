"""Riptide (a), the 4 s peer wake (docs/GET-AND-PLAY.md "The 4 s peer wake"; app/race.py ``_slow``): the press's own
copy with 0 peers AND 0 bytes 4 s after the press starts its partners then, not at the 8 s "no bytes" backstop. Its own
off switch (CLEARSTREAM_PEERLESS_WAKE=0) gives back the 8 s rule alone. Every press logs one "race first looks" line:
the own copy's peers and bytes at 3, 4 and 5 s. Offline: no engine, no swarm, nothing downloaded."""

from __future__ import annotations

import logging
import time
from types import SimpleNamespace

import pytest

from app import race
try:
    from scripts.sandbox.race_timing import MIB, simulate
except ImportError:  # public export: private test tooling, see private_only.txt
    MIB = simulate = None


def _press(peers: int, got: float, age: float) -> tuple[race.Race, race.Copy]:
    """A press at t=0 whose own copy was last sampled at ``age`` with ``peers`` and ``got`` bytes."""
    run = race.Race("acct", "film", "fixture", "own", started=0, pressed_at=0, asked=0)
    own = race.Copy("own", partner=False, added=0, noted=0)
    run.copies["own"] = own
    race._sample(own, {"downloaded": 0}, 0.5)
    race._sample(own, {"downloaded": got, "num_seeds": peers}, age)
    return run, own


@pytest.fixture(autouse=True)
def _rule_on(monkeypatch) -> None:
    monkeypatch.delenv(race.PEERLESS_ENV, raising=False)


def test_no_peers_and_no_bytes_at_4_s_wakes_then() -> None:
    assert race._slow(*_press(0, 0, 3.9), 3.9) is None, "not before 4 s"
    assert race._slow(*_press(0, 0, 4.0), 4.0) == "no peers"


@pytest.mark.parametrize("peers, got", [(1, 0), (0, 16 * 1024), (3, 512 * 1024)])
def test_a_peer_or_a_byte_keeps_the_8_s_rule(peers: int, got: int) -> None:
    """Both must be 0. A copy with a peer, or with any byte in, is left to the 8 s rule (it may yet be healthy)."""
    for age in (4.0, 6.0, 7.9):
        assert race._slow(*_press(peers, got, age), age) is None


@pytest.mark.parametrize("peers", [0, 2])
def test_the_8_s_no_bytes_backstop_is_unchanged(monkeypatch, peers: int) -> None:
    """A dead copy that HAS peers is still caught at 8 s, rule on or off; and with the rule off a peerless one too."""
    assert race._slow(*_press(peers, MIB // 2, 8.0), 8.0) == "no bytes"
    monkeypatch.setenv(race.PEERLESS_ENV, "0")
    assert race._slow(*_press(peers, MIB // 2, 8.0), 8.0) == "no bytes"


def test_off_switch_gives_back_the_8_s_rule_alone(monkeypatch) -> None:
    monkeypatch.setenv(race.PEERLESS_ENV, "0")
    assert not race.peerless_on()
    for age in (4.0, 7.9):
        assert race._slow(*_press(0, 0, age), age) is None
    assert race._slow(*_press(0, 0, 8.0), 8.0) == "no bytes"
    monkeypatch.setenv(race.PEERLESS_ENV, "1")
    assert race.peerless_on()


def test_never_before_the_copy_is_listed() -> None:
    """Round 5's guard holds: no samples (the engine router lists an add late) is no evidence of a dead copy."""
    run = race.Race("acct", "film", "fixture", "own", started=0, pressed_at=0, asked=0)
    own = race.Copy("own", partner=False, added=0, noted=0)
    run.copies["own"] = own
    assert race._slow(run, own, 6.0) is None


def test_a_byte_inside_the_sample_throttle_still_counts() -> None:
    """#1065 r1 (the desk): 0 bytes at 3.90 s, then 16 KiB at 4.01 s. ``samples`` keeps one per 0.2 s, so the 4.01 s
    look is not appended; the wake must still see its 16 KiB and leave the copy to the 8 s rule."""
    run, own = _press(0, 0, 3.9)
    race._sample(own, {"downloaded": 16 * 1024}, 4.01)
    assert own.samples[-1] == (3.9, 0), "the throttle kept the 3.90 s sample"
    assert race._slow(run, own, 4.01) is None


def test_an_empty_listing_is_no_evidence_of_nobody() -> None:
    """#1065 r1 (the desk): listed at 3.9 s with 0 peers and 0 bytes, then an answer at 4.1 s that lists nothing. The
    last look is not this answer's: no wake until a listing at 4 s or later shows the copy empty and peerless."""
    run, own = _press(0, 0, 3.9)
    assert race._slow(run, own, 4.1) is None
    race._sample(own, {"downloaded": 0}, 4.2)
    assert race._slow(run, own, 4.2) == "no peers"


def test_observe_does_not_wake_on_an_empty_listing(monkeypatch) -> None:
    """The same through ``observe``: an engine answer with no torrents at 4.1 s starts no partner; the next answer that
    lists the copy empty and peerless does."""
    spawned: list[dict] = []

    def record_spawn(coro, **kw):
        coro.close()
        spawned.append(kw)

    monkeypatch.setattr(race, "_spawn", record_spawn)
    h = "11" * 20
    live = race.Race("alice", "film", "tt0001", h)
    live.copies[h] = race.Copy(h, partner=False)
    state = SimpleNamespace(_races={h: live})
    row = [{"hash": h, "phase": "downloading", "stream": None}]
    listed = [{"hash": h, "downloaded": 0, "size": 1 << 30, "num_seeds": 0, "num_leechs": 0}]
    live.pressed_at = time.monotonic() - 3.9
    race.observe(state, "alice", "film", "tt0001", {h}, row, listed, {})
    assert live.woke is None, "not before 4 s"
    live.pressed_at -= 0.3
    race.observe(state, "alice", "film", "tt0001", {h}, row, [], {})
    assert live.woke is None and not spawned, "an empty listing woke the race on the 3.9 s look"
    race.observe(state, "alice", "film", "tt0001", {h}, row, listed, {})
    assert live.woke is not None and live.woke_why == "no peers" and len(spawned) == 1


def test_a_dead_copy_decides_4_s_sooner_and_a_healthy_one_is_untouched() -> None:
    """The offline replay (scripts/sandbox/race_timing.py), rule off vs on: the empty peerless copy wakes at 4 s, not
    8 s, and its partner's opening decides at 11 s, not 15 s, for the same bytes; every case with bytes in by 4 s
    (healthy, recovery, shared) decides at the same second with the same bytes, and starts no partner."""
    off, on = simulate("empty", 8), simulate("empty", 8, peerless=True)
    assert (off["reason"], off["wake_s"], off["simulated_decision_s"]) == ("no bytes", 8, 15)
    assert (on["reason"], on["wake_s"], on["simulated_decision_s"]) == ("no peers", 4, 11)
    assert on["winner"] == off["winner"] == "backup1" and on["total_bytes"] == off["total_bytes"]
    for case in ("healthy", "recovery", "shared"):
        assert simulate(case, 8, peerless=True) == {**simulate(case, 8)}, case


def test_first_looks_line_once_a_press_with_3_4_5_s(caplog) -> None:
    run, own = _press(0, 0, 0.6)
    for now, peers, got in [(3.1, 0, 0), (4.2, 1, 0), (5.0, 2, 2 * MIB), (6.0, 4, 9 * MIB)]:
        race._sample(own, {"downloaded": got, "num_seeds": peers}, now)
        race._mark(run, own, now)
    assert run.looks == {3.0: (0, 0), 4.0: (1, 0), 5.0: (2, 2 * MIB)}, "each mark keeps its first sample"
    caplog.set_level(logging.INFO, logger=race.log.name)
    race._looked(run, 6.0)
    race._looked(run, 7.0)
    lines = [r for r in caplog.records if r.getMessage() == "race first looks"]
    assert len(lines) == 1, "one line a press"
    line = lines[0]
    assert (line.peers_3s, line.bytes_3s, line.peers_4s, line.bytes_4s, line.peers_5s, line.bytes_5s) == \
        (0, 0, 1, 0, 2, 2 * MIB)
    assert line.hash == "own" and line.rule is True and line.woke is None and line.own_ready_s is None
    assert not hasattr(line, "title"), "no titles"


def test_first_looks_line_for_a_press_decided_before_its_marks(caplog) -> None:
    """A press ready at 2 s logs at once: the marks it never reached are None, not guessed."""
    run, own = _press(3, 4 * MIB, 2.0)
    race._mark(run, own, 2.0)
    own.ready_at = 2.0
    caplog.set_level(logging.INFO, logger=race.log.name)
    race._looked(run, 2.0)
    (line,) = [r for r in caplog.records if r.getMessage() == "race first looks"]
    assert (line.peers_3s, line.bytes_4s, line.peers_5s) == (None, None, None) and line.own_ready_s == 2.0
