"""Paired offline Riptide decisions, in simulated seconds and exact payload bytes."""

import pytest

from app import race
try:
    from scripts.sandbox import race_timing as timing
except ImportError:  # public export: private test tooling, see private_only.txt
    timing = None
try:
    from scripts.sandbox.race_timing import MIB, simulate
except ImportError:  # public export: private test tooling, see private_only.txt
    MIB = simulate = None


def test_complete_head_still_waits_for_the_last_index_piece():
    short = timing.opening(25 * MIB - 1)
    assert short["need_bytes"] == short["head_bytes"] == 24 * MIB
    assert not short["index_ready"] and not short["ready"]
    full = timing.opening(25 * MIB)
    assert full["index_ready"] and full["probe_ready"] and full["ready"]


@pytest.mark.parametrize("deadline", [8, 4])
def test_empty_original_only_advances_the_backup_schedule(deadline):
    result = simulate("empty", deadline)
    assert result["reason"] == "no bytes" and result["wake_s"] == deadline
    assert result["winner"] == "backup1" and result["simulated_decision_s"] == deadline + 7
    assert result["copies"]["original"]["first_byte_s"] is None
    assert result["copies"]["backup1"]["first_byte_s"] == deadline + 1
    assert result["copies"]["backup1"]["opening_s"] == deadline + 7
    assert result["total_bytes"] == 42 * MIB and result["losing_bytes"] == 14 * MIB


def test_recovery_spends_both_losers_bytes_for_no_gain():
    current, early = simulate("recovery", 8), simulate("recovery", 4)
    assert current["wake_s"] is None and early["wake_s"] == 4
    assert early["reason"] == "no bytes"  # actually half a MiB
    assert current["copies"]["original"] == early["copies"]["original"]
    assert early["copies"]["original"]["first_mib_s"] == 5
    assert current["simulated_decision_s"] == early["simulated_decision_s"] == 9
    assert current["winner"] == early["winner"] == "original"
    assert [p["downloaded"] for p in early["copies"].values()] == [61 * MIB // 2, 20 * MIB, 10 * MIB]
    assert early["total_bytes"] - current["total_bytes"] == early["losing_bytes"] == 30 * MIB


def test_shared_capacity_is_conserved_and_early_wake_regresses():
    for deadline, decision, lost in [(8, 9, 0), (4, 17, 52)]:
        result = simulate("shared", deadline)
        assert result["simulated_decision_s"] == decision
        assert result["total_bytes"] == MIB // 2 + (decision - 4) * 6 * MIB
        assert result["losing_bytes"] == lost * MIB
        assert all(p["opening_s"] == decision for p in result["copies"].values())


def test_judge_waits_on_a_verified_partner_below_known_bitrate(monkeypatch):
    # A burst then 0.75 MiB/s beats FALLBACK_RATE but falls short of this film's 1 MiB/s.
    def burst(case, second, count):
        if count == 1:
            return (0,)
        return (0, 16 * MIB if second == 5 else 3 * MIB // 4, 0)

    monkeypatch.setattr(timing, "increments", burst)
    result = simulate("empty", 4)
    assert result["bitrate_bytes_s"] == MIB
    assert result["copies"]["backup1"]["opening_s"] == 17
    assert result["winner"] == "backup1" and result["simulated_decision_s"] == 27


@pytest.mark.parametrize("deadline", [8, 4])
def test_healthy_never_wakes_and_silence_is_a_timeout(deadline):
    healthy = simulate("healthy", deadline)
    assert healthy["wake_s"] is None and list(healthy["copies"]) == ["original"]
    assert healthy["simulated_decision_s"] == 5 and healthy["total_bytes"] == 30 * MIB
    silent = simulate("silent", deadline)
    assert silent["timeout"] and silent["stop_s"] == 30 and silent["simulated_decision_s"] is None
    assert silent["winner"] is None and silent["total_bytes"] == 0


def test_arms_leave_the_app_unchanged():
    assert race.LAZY_BYTES_AT == 8
    baseline = simulate("empty", race.LAZY_BYTES_AT)
    simulate("empty", 4)
    assert race.LAZY_BYTES_AT == 8
    assert baseline == simulate("empty", race.LAZY_BYTES_AT)
