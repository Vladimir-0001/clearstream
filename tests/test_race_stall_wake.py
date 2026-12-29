"""The stall wake (docs/GET-AND-PLAY.md "The stall wake"): a press's own copy that got some bytes and then nothing more
wakes its race once its received-bytes counter (qBittorrent's "downloaded", the opening engine's "payload") has not
grown for STALL_FOR. Never on a healthy whole-piece crawl, a trickle, a copy whose opening's bytes are in, a row without
a counter, or an engine-away stand-in; the row's lagging rate is no evidence either way."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from app import race
try:
    from scripts.sandbox.race_timing import MIB, simulate
except ImportError:  # public export: private test tooling, see private_only.txt
    MIB = simulate = None

KIB = 1024


@pytest.fixture(autouse=True)
def _rule_on(monkeypatch) -> None:
    monkeypatch.delenv(race.STALL_ENV, raising=False)
    monkeypatch.delenv(race.PEERLESS_ENV, raising=False)


def _press(rows: list[tuple[float, dict]], **stream) -> tuple[race.Race, race.Copy]:
    """A press at t=0 whose own copy was listed with each (time, raw row)."""
    run = race.Race("acct", "film", "fixture", "own", started=0, pressed_at=0, asked=0)
    own = race.Copy("own", partner=False, added=0, noted=0)
    own.row = {"stream": stream or None}
    run.copies["own"] = own
    for at, raw in rows:
        race._sample(own, {"num_seeds": 1, **raw}, at)
    return run, own


def _stalled_qbit(until: float, *, dlspeed: float = 0) -> list[tuple[float, dict]]:
    """The real press: ~2.6 MB in its first 5 s, then nothing, one sharer still connected; listed every second."""
    return [(t, {"downloaded": min(t, 5) * 520 * KIB, "dlspeed": dlspeed if t > 5 else 520 * KIB})
            for t in range(1, int(until) + 1)]


def test_a_lagging_rate_after_the_bytes_stop_still_wakes() -> None:
    """The private swarm: libtorrent's smoothed rate read 50-320 KB/s for 10 s after the sharer stopped sending."""
    assert race._slow(*_press(_stalled_qbit(9, dlspeed=320_000)), 9) == "no new bytes"


def test_bytes_then_nothing_wake_4_s_after_the_last_byte() -> None:
    assert race._slow(*_press(_stalled_qbit(8)), 8) is None, "the last byte came at 5 s"
    assert race._slow(*_press(_stalled_qbit(9)), 9) == "no new bytes"


def test_a_copy_flat_from_its_first_listing_waits_stall_for_from_that_listing() -> None:
    """An adopted warm listed with 30 MB at 0.5 s and nothing since: its earlier bytes are not growth, so the count
    starts at its first listing (never sooner than STALL_FOR after the press)."""
    rows = [(0.5 + i * 0.5, {"downloaded": 30 * MIB, "dlspeed": 0}) for i in range(8)]
    run, own = _press(rows[:7])
    assert race._slow(run, own, 3.5) is None
    run, own = _press(rows)
    assert race._slow(run, own, 4.0) is None, "only 3.5 s since its first listing"
    run, own = _press([*rows, (4.5, {"downloaded": 30 * MIB, "dlspeed": 0})])
    assert race._slow(run, own, 4.5) == "no new bytes"


def _engine(t: float, payload: float) -> dict:
    """An opening engine row: 4 MiB pieces, one in from a warm and the next verified at 16 s."""
    return {"progress": (1 + t // 16) * 4 / 320, "size": 320 * MIB, "payload": payload, "dlspeed": 256 * KIB,
            "engine": "opening"}


def test_a_healthy_engine_crawl_of_whole_pieces_never_stalls() -> None:
    """Verified pieces read flat for 16 s at 256 KiB/s; the engine's payload counter grows every listing."""
    rows = [(t, _engine(t, 4 * MIB + t * 256 * KIB)) for t in range(1, 12)]
    for n in range(2, 12):
        run, own = _press(rows[:n])
        assert race._slow(run, own, rows[n - 1][0]) is None, n


def test_an_engine_copy_whose_payload_stops_wakes() -> None:
    rows = [(t, _engine(t, 4 * MIB + min(t, 5) * 256 * KIB)) for t in range(1, 10)]
    assert race._slow(*_press(rows[:8]), 8) is None, "the last byte came at 5 s"
    assert race._slow(*_press(rows), 9) == "no new bytes"


def test_a_row_without_a_counter_never_stall_wakes() -> None:
    """An engine from before "payload": its verified progress alone can't tell a crawl from a stall."""
    rows = [(t, {k: v for k, v in _engine(t, 0).items() if k != "payload"}) for t in range(1, 11)]
    assert race._slow(*_press(rows), 10) is None


def test_a_trickle_is_not_a_stall() -> None:
    rows = [(t, {"downloaded": 2 * MIB + t * 16 * KIB, "dlspeed": 0}) for t in range(1, 11)]
    assert race._slow(*_press(rows), 10) is None


def test_the_opening_s_bytes_in_or_its_opening_ready_never_wake() -> None:
    rows = [(t, {"downloaded": 24 * MIB, "dlspeed": 0}) for t in range(1, 11)]
    assert race._slow(*_press(rows, need_bytes=20 * MIB), 10) is None, "verifying, not fetching"
    assert race._slow(*_press(rows, need_bytes=40 * MIB), 10) == "no new bytes"
    run, own = _press(rows)
    own.ready_at = 9
    assert race._slow(run, own, 10) is None, "playing"


def test_no_bytes_stays_with_the_older_rules() -> None:
    rows = [(t, {"downloaded": 0, "dlspeed": 0}) for t in range(1, 8)]
    assert race._slow(*_press(rows), 7) is None, "a peer and no bytes: the 8 s backstop"
    assert race._slow(*_press([*rows, (8, {"downloaded": 0, "dlspeed": 0})]), 8) == "no bytes"


def test_only_on_the_listing_being_judged() -> None:
    run, own = _press(_stalled_qbit(9))
    assert race._slow(run, own, 9.5) is None, "an empty listing at 9.5 s is no evidence"


def test_off_switch(monkeypatch) -> None:
    monkeypatch.setenv(race.STALL_ENV, "0")
    assert race._slow(*_press(_stalled_qbit(11)), 11) is None
    run, own = _press([(t, {"downloaded": min(t, 5) * 520 * KIB, "dlspeed": 0}) for t in range(1, 13)])
    own.bitrate = MIB
    assert race._slow(run, own, 12) == "slow", "the 12 s rate rule, as before"


def test_observe_wakes_the_race_and_starts_its_partners(monkeypatch) -> None:
    spawned: list[object] = []

    def record_spawn(coro, **kw):
        coro.close()
        spawned.append(kw)

    clock = [1000.0]

    class Timer:
        def __getattr__(self, name: str) -> object:
            return getattr(time, name)

        @staticmethod
        def monotonic() -> float:
            return clock[0]

    monkeypatch.setattr(race, "time", Timer())
    monkeypatch.setattr(race, "_spawn", record_spawn)
    h = "22" * 20
    live = race.Race("alice", "film", "tt0001", h, pressed_at=999.0, started=999.0, asked=999.0)
    live.copies[h] = race.Copy(h, partner=False)
    state = SimpleNamespace(_races={h: live})
    row = [{"hash": h, "phase": "downloading", "stream": None}]
    listed = [{"hash": h, "downloaded": 2_600_000, "dlspeed": 0, "num_seeds": 1, "num_leechs": 0}]
    for at in (1000.0, 1002.0, 1003.9):
        clock[0] = at
        race.observe(state, "alice", "film", "tt0001", {h}, row, listed, {})
        assert live.woke is None, at
    clock[0] = 1004.0  # 4 s since its first listing (5 s after the press)
    race.observe(state, "alice", "film", "tt0001", {h}, row, listed, {})
    assert live.woke_why == "no new bytes" and len(spawned) == 1


def test_offline_replay_a_stalled_press_decides_3_s_sooner_and_healthy_ones_are_untouched() -> None:
    """scripts/sandbox/race_timing.py, rule off vs on: the stalled copy wakes at 9 s, not 12 s (the rate rule), and
    its partner decides at 16 s, not 19 s, for the same bytes; every other case is the same to the second."""
    off, on = simulate("stalled", 8, peerless=True), simulate("stalled", 8, peerless=True, stall=True)
    assert (off["reason"], off["wake_s"], off["simulated_decision_s"]) == ("slow", 12, 19)
    assert (on["reason"], on["wake_s"], on["simulated_decision_s"]) == ("no new bytes", 9, 16)
    assert on["winner"] == off["winner"] == "backup1" and on["total_bytes"] == off["total_bytes"]
    for case in ("healthy", "recovery", "shared", "empty", "silent"):
        assert simulate(case, 8, peerless=True, stall=True) == simulate(case, 8, peerless=True), case


def test_engine_away_stand_ins_never_stall_wake_nor_does_the_first_real_row_after_them() -> None:
    """#1218 r1: app/engine.py's stand-ins (a 2 s HEALTH_WAIT miss, then ENGINE_QUIET; the day-47 lost rows) repeat
    the last row. A copy growing 1 MiB/s until 5 s, then stand-ins to 10 s: no wake; the count starts again at the
    first real row (11 s), so an engine that comes back with the copy still flat wakes 4 s later, at 15 s."""
    grow = [(t, _engine(t, t * MIB)) for t in range(1, 6)]
    away = [(t, {**_engine(t, 5 * MIB), "dlspeed": 0, "engine_away": True}) for t in range(6, 11)]
    back = [(t, _engine(t, 5 * MIB)) for t in range(11, 16)]
    rows = [*grow, *away, *back]
    for n in range(len(grow) + 1, len(rows)):
        run, own = _press(rows[:n])
        assert race._slow(run, own, rows[n - 1][0]) != "no new bytes", rows[n - 1][0]  # (12 s: the rate rule's)
    assert race._slow(*_press(rows), 15) == "no new bytes"


def test_a_counter_drop_starts_the_count_again() -> None:
    """An engine restart, or a hand-over from the engine to qBittorrent, reads a smaller counter: not a stall."""
    rows = [(t, _engine(t, 3 * MIB)) for t in range(1, 4)]
    rows += [(t, {"downloaded": MIB, "num_seeds": 1}) for t in range(4, 9)]
    assert race._slow(*_press(rows[:7]), 7) is None, "3 s since the drop"
    assert race._slow(*_press(rows), 8) == "no new bytes"
