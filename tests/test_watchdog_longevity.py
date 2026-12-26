"""Accelerated host-helper incidents. Every tick reopens only this test's files. See docs/SOAK.md."""

from __future__ import annotations

import errno
import json
from pathlib import Path

import pytest

from tests.test_d30_host_helper import HELPER_PATH, METRICS_DOWN, METRICS_UP, Clock, helper
from tests.test_d31_self_heal import IDLE, DoorRunner, _app_db

RULES = {r["name"]: r for r in helper.load_rules(HELPER_PATH.with_name("rules.json"))}
DOWN, SLOW = "outside-access", "outside-access-slow"
DAY = 86400


class Sensors(DoorRunner):
    total_missing = False

    def get(self, url: str, timeout: float = 2.0) -> str | None:
        return self.metrics if self.total_missing else super().get(url, timeout)

    def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
        if argv[:2] == ["docker", "exec"]:
            self.calls.append(argv)
            return 0, "200"
        return super().run(argv, timeout)


class Timer:
    def __init__(self, root: Path) -> None:
        self.root, self.clock, self.runner = root, Clock(), Sensors()
        self.store = helper.Store(root / "state")

    def check(self, *names: str, after: float = 60) -> dict[str, str]:
        self.clock.tick(after)
        host = helper.Host(self.runner, helper.Store(self.store.root), self.clock.wall, self.clock.monotonic)
        return helper.watchdog(host, [RULES[name] for name in names])


@pytest.fixture
def timer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Timer:
    t = Timer(tmp_path)
    monkeypatch.setattr(helper, "QBIT_WATCHDOG_STATE", tmp_path / "other-timer")
    monkeypatch.setattr(helper, "PUBLIC_URL", "https://public.example")
    monkeypatch.setattr(helper, "TAILNET_URL", "https://tailnet.example")
    monkeypatch.setattr(helper, "APP_DB", str(_app_db(tmp_path / "app.db", 0, t.clock.now)))
    monkeypatch.setattr(helper, "log", lambda message: None)
    return t


@pytest.mark.parametrize("jump", [120, DAY, 90 * DAY, 3652 * DAY, -365 * DAY])
def test_resume_needs_a_new_run_of_bad_readings(timer: Timer, jump: int) -> None:
    timer.runner.metrics = METRICS_DOWN
    for _ in range(3):
        assert timer.check(DOWN)[DOWN] == "counting"
    timer.clock.now += jump  # wall jump or skipped runs, then a new process after boot
    timer.clock.mono = 1000
    assert timer.check(DOWN, after=0)[DOWN] == "counting"
    assert timer.runner.changes() == []
    assert [timer.check(DOWN)[DOWN] for _ in range(3)] == ["counting", "counting", "acted"]
    assert len(timer.runner.changes()) == 1


def test_same_minute_replays_do_not_supply_check_count(timer: Timer) -> None:
    timer.runner.metrics = METRICS_DOWN
    for seconds in (60, 0, 1, 2, 3):
        timer.check(DOWN, after=seconds)
    assert timer.store.read("watchdog.json")[DOWN]["bad"] == 1


def test_one_download_report_is_not_three_checks(timer: Timer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(helper.VPN_FIXES_ENV, "1")
    timer.runner.units[helper.QBIT_TIMER] = "inactive"
    rule = "downloads-no-network"
    report = timer.root / helper.QBIT_NETWORK_FILE

    def publish() -> None:
        report.write_text(json.dumps({"version": 1, "at": timer.clock.now, "dht": 0, "conn": "firewalled"}))

    publish()
    for seconds in (0, 60, 60):
        assert timer.check(rule, after=seconds)[rule] == "counting"
    assert not timer.runner.changes()
    assert timer.check(rule)[rule] == "ok"  # report expired
    for outcome in ("counting", "counting", "acted"):
        timer.clock.tick(60)
        publish()
        assert timer.check(rule, after=0)[rule] == outcome
    assert timer.runner.changes() == [["docker", "restart", "--time", "20", helper.QBIT]]


def test_down_and_slow_cannot_restart_the_same_tunnel_twice(timer: Timer) -> None:
    timer.runner.public = 3.0
    for _ in range(12):
        timer.check(DOWN, SLOW)
    timer.runner.metrics = IDLE.replace("connections 4", "connections 0")
    for _ in range(4):
        result = timer.check(DOWN, SLOW)
    assert result[DOWN] == "acted"
    assert len(timer.runner.changes()) == 1
    assert [e["rule"] for e in timer.store.events()] == [DOWN]


def test_unknown_request_counter_cannot_certify_idle(timer: Timer) -> None:
    timer.runner.public = 3.0
    for _ in range(15):
        timer.check(SLOW)
    timer.runner.total_missing = True  # current in-flight gauge still says zero
    assert timer.check(SLOW)[SLOW] == "waiting:tunnel_quiet"
    timer.runner.total_missing = False
    for _ in range(15):
        assert timer.check(SLOW)[SLOW] == "waiting:tunnel_quiet"
    assert timer.runner.changes() == []
    assert timer.check(SLOW)[SLOW] == "acted"


@pytest.mark.parametrize("file", ["watchdog.json", "limits.json"])
def test_unreadable_budget_never_becomes_an_empty_budget(timer: Timer, file: str) -> None:
    timer.runner.metrics = METRICS_DOWN
    for _ in range(4):
        timer.check(DOWN)
    path = timer.store.root / file
    good = path.read_bytes()
    path.write_bytes(b'{"incomplete":')
    with pytest.raises(ValueError):
        timer.check(DOWN)
    assert path.read_bytes() == b'{"incomplete":'
    path.write_bytes(good)
    for _ in range(5):
        timer.check(DOWN)
    assert len(timer.runner.changes()) == 1


def test_no_space_for_receipt_defers_repair_without_accumulating_partial_files(
    timer: Timer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    timer.runner.metrics = METRICS_DOWN
    for _ in range(3):
        timer.check(DOWN)
    before = {p: p.read_bytes() for p in timer.store.root.iterdir()}
    replace = helper.os.replace

    def full(src: str, dst: Path) -> None:
        if dst.parent == timer.store.root:
            raise OSError(errno.ENOSPC, "synthetic disk full")
        replace(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(helper.os, "replace", full)
        for _ in range(4):
            with pytest.raises(OSError, match="synthetic disk full"):
                timer.check(DOWN)
        with pytest.raises(OSError, match="synthetic disk full"):
            timer.store.add_event({"at": timer.clock.now})
    assert timer.runner.changes() == []
    assert {p: p.read_bytes() for p in timer.store.root.iterdir()} == before
    assert [timer.check(DOWN)[DOWN] for _ in range(4)] == ["counting"] * 3 + ["acted"]


def test_retry_then_scheduled_sensor_return(timer: Timer) -> None:
    timer.runner.metrics = METRICS_DOWN
    timer.runner.fail.add(f"systemctl --user restart {helper.TUNNEL_UNIT}")
    start = timer.clock.now
    assert timer.check(DOWN, after=0)[DOWN] == "counting"
    for _ in range(3):
        result = timer.check(DOWN)
    assert result[DOWN] == "failed"
    timer.runner.fail.clear()
    for _ in range(15):
        result = timer.check(DOWN)
    assert result[DOWN] == "acted"
    assert [e["at"] - start for e in timer.store.events()] == [180, 1080]
    timer.runner.metrics = METRICS_UP
    assert timer.check(DOWN)[DOWN] == "ok"
    assert timer.clock.now - start == 1140 and len(timer.runner.changes()) == 2


def test_ten_years_of_monthly_outages(timer: Timer) -> None:
    """A sparse calendar, exercising file retention and independent recovery after a missed retry window."""
    import calendar

    elapsed = []
    for year in range(2028, 2038):
        for month in range(1, 13):
            start = calendar.timegm((year, month, 1, 0, 0, 0))
            timer.clock.now, timer.clock.mono = start, 1000
            timer.runner.metrics = METRICS_DOWN
            timer.runner.fail.add(f"systemctl --user restart {helper.TUNNEL_UNIT}")
            for gap in (0, 60, 60, 60):
                result = timer.check(DOWN, after=gap)
            assert result[DOWN] == "failed"
            timer.runner.fail.clear()
            # Skip to the next eligible minute. The expired streak must be rebuilt after this gap.
            for gap, expected in zip((900, 60, 60, 60), ("counting", "counting", "counting", "acted"), strict=True):
                assert timer.check(DOWN, after=gap)[DOWN] == expected
            timer.runner.metrics = METRICS_UP
            assert timer.check(DOWN)[DOWN] == "ok"
            elapsed.append(timer.clock.now - start)
            assert len(timer.store.read("limits.json")["watchdog_day"][RULES[DOWN]["action"]]) == 2
            assert len(timer.store.read("watchdog.json")[DOWN]["acted"]) == 2
    assert elapsed == [1320] * 120
    assert len(timer.runner.changes()) == len(timer.runner.notes) == 240
    events = timer.store.events()
    assert len(events) == helper.EVENTS_KEPT == 200
    assert [e["ok"] for e in events] == [False, True] * 100
    assert {p.name for p in timer.store.root.iterdir()} == {"watchdog.json", "limits.json", "events.jsonl", "lock"}


def test_clock_rollback_never_refunds_an_attempt(timer: Timer) -> None:
    timer.runner.metrics = METRICS_DOWN
    for _ in range(4):
        timer.check(DOWN)
    acted_at = timer.clock.now
    timer.clock.now -= 90 * DAY
    for _ in range(5):
        outcome = timer.check(DOWN)
    assert outcome[DOWN] == "cooldown" and len(timer.runner.changes()) == 1
    timer.clock.now = acted_at + 900
    assert [timer.check(DOWN)[DOWN] for _ in range(4)] == ["counting"] * 3 + ["acted"]


def test_disk_pressure_only_spends_a_slot_when_old_cache_can_help(timer: Timer) -> None:
    timer.runner.free_gb = 0
    disk = "docker-disk"
    for _ in range(3):
        outcome = timer.check(disk)
    assert outcome[disk] == "acted"
    for _ in range(6):
        timer.check(disk)
    assert timer.runner.changes() == [["docker", "builder", "prune", "--force", "--filter", "until=48h"]]
    assert [title for title, _ in timer.runner.notes].count(RULES[disk]["gave_up_title"]) == 1
    timer.runner.free_gb = 30
    assert timer.check(disk)[disk] == "ok"


def test_request_history_survives_neither_a_rewind_nor_a_replay_flood(timer: Timer) -> None:
    for _ in range(20):
        timer.check(SLOW)
    timer.clock.now -= 120
    timer.check(SLOW, after=0)
    assert len(timer.store.read("requests.json")["samples"]) == 1
    for _ in range(100):
        timer.check(SLOW, after=0)
    assert len(timer.store.read("requests.json")["samples"]) <= 81
    assert timer.runner.changes() == []


def test_skipped_boot_check_cannot_confirm_recovery(timer: Timer, monkeypatch: pytest.MonkeyPatch) -> None:
    verdict = timer.root / "boot.json"
    monkeypatch.setenv("CLEARSTREAM_HELPER_BOOT_HEAL", str(verdict))
    rule = "boot-heal-failed"
    for state in ("failed", "skipped", "skipped"):
        verdict.write_text(json.dumps({"state": state}))
        timer.check(rule)
    assert len(timer.runner.notes) == 1
    verdict.write_text(json.dumps({"state": "healed"}))
    for _ in range(2):
        timer.check(rule)
    assert [title for title, _ in timer.runner.notes] == [RULES[rule]["title"], RULES[rule]["recovered_title"]]


def test_absent_search_services_cannot_confirm_recovery(timer: Timer) -> None:
    rule = "bitmagnet-down"
    absent = timer.runner.inspect
    timer.runner.inspect = ("/clearstream-gluetun|running|healthy|2026-12-03Z\n/bitmagnet|exited||2026-12-03Z\n"
                            "/bitmagnet-postgres|running|healthy|2026-12-03Z\n")
    down = timer.runner.inspect
    for _ in range(16):
        timer.check(rule)
    for unknown in ("", absent):
        timer.runner.inspect = unknown
        timer.check(rule)
    assert len(timer.runner.notes) == 1
    timer.runner.inspect = down.replace("exited", "running")
    for _ in range(2):
        timer.check(rule)
    assert [title for title, _ in timer.runner.notes] == [RULES[rule]["title"], RULES[rule]["recovered_title"]]


@pytest.mark.parametrize(("name", "problem"), [
    ("drive-missing-at-start", "waiting"), ("drive-unreadable-at-start", "unreadable"),
])
def test_drive_reminder_survives_missed_ticks(timer: Timer, monkeypatch: pytest.MonkeyPatch,
                                             name: str, problem: str) -> None:
    state = problem
    monkeypatch.setitem(helper.SIGNALS, "mount_blocked", lambda r, c: state)
    for gap in [0] + [60] * 11:  # initial notice at minute five, then six more bad readings
        timer.check(name, after=gap)
    assert len(timer.runner.notes) == 1
    assert timer.check(name, after=20 * 3600 - 360)[name] == "acted"
    for _ in range(5):
        timer.check(name, after=120)
    state = "fine"
    assert timer.check(name)[name] == "ok"
    state = problem
    # A new incident cannot borrow the old reminder's exception, even with a notice timestamp on file.
    for _ in range(5):
        assert timer.check(name)[name] == "counting"
    assert timer.check(name, after=20 * 3600)[name] == "counting"
    assert [title for title, _ in timer.runner.notes] == [RULES[name]["title"]] * 2
    assert timer.runner.changes() == []


@pytest.mark.parametrize("kind", ["library_held", "downloads_stopped", "downloads_disk_low", "data_disk_low", "key_dead"])
def test_settings_reminder_without_recovery_text(timer: Timer, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    from tests.test_d34_source_health import UPDATE, _load

    name = "note-" + kind.replace("_", "-")
    rule = next(r for r in _load("longevity_notes", UPDATE).NOTE_RULES if r["name"] == name)
    monkeypatch.setitem(RULES, name, rule)
    active = True
    monkeypatch.setitem(helper.SIGNALS, "app_note", lambda r, c: active)
    results = [timer.check(name, after=gap)[name] for gap in (0, 60, 3600, 7200, 10200, 600, 120, 120)]
    assert [i for i, result in enumerate(results) if result == "acted"] == [1, 5]
    active = False
    assert timer.check(name)[name] == "ok"
    active = True
    assert timer.check(name)[name] == "counting"
    assert timer.check(name, after=21600)[name] == "counting"
    assert [title for title, _ in timer.runner.notes] == [rule["title"]] * 2
    assert timer.runner.changes() == []


@pytest.mark.parametrize(("name", "announced", "expected"), [
    ("bitmagnet-down", True, "acted"), ("bitmagnet-down", False, "counting"), (DOWN, True, "counting"),
])
def test_legacy_streak_only_carries_an_open_reminder(timer: Timer, name: str, announced: bool, expected: str) -> None:
    timer.runner.metrics = METRICS_DOWN
    timer.runner.inspect = ("/clearstream-gluetun|running|healthy|2026-12-03Z\n/bitmagnet|exited||2026-12-03Z\n"
                            "/bitmagnet-postgres|running|healthy|2026-12-03Z\n")
    last = timer.clock.now - 21600
    # Before last_bad existed, only rules with recovery text recorded an open incident.
    state = {"bad": 359, "first_bad": last + 60, "alerting": announced, "acted": [last], "last": last}
    timer.store.write("watchdog.json", {name: state})
    assert timer.check(name, after=0)[name] == expected
    timer.check(name, after=0)
    assert len(timer.runner.notes) == (1 if expected == "acted" else 0)
    assert timer.runner.changes() == []


def test_manual_action_defers_until_the_same_budget_is_readable(timer: Timer) -> None:
    from tests.test_d30_host_helper import TOKEN, ask

    host = helper.Host(timer.runner, timer.store, timer.clock.wall, timer.clock.monotonic)
    socket = helper.Helper(host, TOKEN, background=False)
    path = timer.store.root / "limits.json"
    path.write_bytes(b'{"restarts":')
    answer = ask(socket, RULES[DOWN]["action"])
    assert answer["ok"] is False and answer["error"] == "cant_tell"
    assert timer.runner.changes() == [] and path.read_bytes() == b'{"restarts":'
    timer.store.write("limits.json", {"restarts": [timer.clock.now] * helper.RESTARTS_PER_HOUR})
    assert ask(socket, RULES[DOWN]["action"])["error"] == "limited"
    assert timer.runner.changes() == []


@pytest.mark.parametrize("presence", ["watching", "unknown"])
def test_slow_tunnel_needs_positive_evidence_nobody_is_watching(
    timer: Timer, monkeypatch: pytest.MonkeyPatch, presence: str,
) -> None:
    timer.runner.public = 3.0
    for _ in range(15):
        timer.check(SLOW)
    db = timer.root / "presence.db"
    if presence == "watching":
        _app_db(db, 1, timer.clock.now + 60)
    monkeypatch.setattr(helper, "APP_DB", str(db))
    assert timer.check(SLOW)[SLOW] == "waiting:nobody_watching"
    assert timer.runner.changes() == [] and not timer.store.events()


def test_failed_repairs_exhaust_the_budget_and_stay_stopped(timer: Timer) -> None:
    timer.runner.metrics = METRICS_DOWN
    timer.runner.fail.add(f"systemctl --user restart {helper.TUNNEL_UNIT}")
    start = timer.clock.now
    for minute in range(181):
        result = timer.check(DOWN, after=60 if minute else 0)
    assert result[DOWN] == "capped"
    assert [timer.check(DOWN)[DOWN] for _ in range(3)] == ["capped", "capped", "capped-day"]
    assert [(e["at"] - start) / 60 for e in timer.store.events()] == [3, 18, 63, 78, 123, 138]
    assert not any(e["ok"] for e in timer.store.events())
    for hour in (6, 12, 23):
        timer.clock.now = start + hour * 3600
        for _ in range(4):
            result = timer.check(DOWN)
        assert result[DOWN] == "capped-day"
    assert len(timer.runner.changes()) == 6
    assert sum("until tomorrow" in text for _, text in timer.runner.notes) == 1
    timer.clock.now = start + DAY
    assert [timer.check(DOWN, after=gap)[DOWN] for gap in (0, 60, 60, 60)] == ["counting"] * 3 + ["failed"]
    assert len(timer.runner.changes()) == 7


def _interrupted_restart(root: Path) -> None:
    """Run in a separate Python process. Stop after the watchdog committed its attempt, before any event."""
    timer = Timer(root)
    timer.runner.metrics = METRICS_DOWN

    def interrupt(*args: object) -> None:
        raise SystemExit(42)

    helper.Host.restart = interrupt
    for _ in range(4):
        timer.check(DOWN)


def test_interrupted_action_stays_spent_across_process_exit(timer: Timer) -> None:
    import multiprocessing

    child = multiprocessing.get_context("spawn").Process(target=_interrupted_restart, args=(timer.root,))
    child.start()
    child.join(timeout=15)
    if child.is_alive():
        child.terminate()
        child.join(timeout=5)
        pytest.fail("synthetic interrupted attempt timed out")
    assert child.exitcode == 42
    timer.runner.metrics = METRICS_DOWN
    timer.clock.tick(240)
    assert timer.store.read("limits.json")["watchdog_day"][RULES[DOWN]["action"]] == [timer.clock.now]
    assert [timer.check(DOWN)[DOWN] for _ in range(4)] == ["counting"] * 3 + ["cooldown"]
    assert timer.runner.changes() == [] and timer.store.events() == []
