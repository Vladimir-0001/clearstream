"""Day 37 (desk, production 2026-12-09 20:33Z): the first app→helper status call after a helper restart took 13.0 s
(the next 0.03 s), so Health read "can't reach" after every restart. It waited on the two slow figures, the build cache
(`docker system df -v`) and Clean up's dry run (its image list). A plain status now answers from the cheap readings and
the slow figures as last saved; one background thread measures them again (docs/SELF-HEALING.md "Day 37: status answers
at once"). "Check again" (recheck) still measures everything.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from tests.test_d30_host_helper import TOKEN, Clock, FakeRunner, ask, helper

SLOW = 1.5  # seconds each slow command takes here
AT_ONCE_MS = round(SLOW * 1000 / 2)  # a status "at once": under half of one slow command (timing lint: whole ms)


class SlowRunner(FakeRunner):
    """The fake host, with the two slow readings as slow as the threads that ran them are recorded."""

    def __init__(self) -> None:
        super().__init__()
        self.slow_on: list[str] = []

    def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
        if argv[:3] == ["docker", "system", "df"] or argv[:3] == ["docker", "image", "ls"]:
            self.slow_on.append(threading.current_thread().name)
            time.sleep(SLOW)
        return super().run(argv, timeout)


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    shm = tmp_path / "shm"
    (shm / "clearstream-sbx-1000").mkdir(parents=True)
    monkeypatch.setattr(helper, "SHM", shm)
    monkeypatch.setattr(helper, "SBX_ROOT", shm / "clearstream-sbx-1000")
    monkeypatch.setattr(helper, "KEEP_IMAGES", tmp_path / "keep-images.txt")
    monkeypatch.setattr(helper, "KEEP_DIR", tmp_path / "keep-images.d")
    runner, clock = SlowRunner(), Clock()
    host = helper.Host(runner, helper.Store(tmp_path / "state"), clock=clock.wall, monotonic=clock.monotonic)
    yield host, runner, clock
    if (slow := host._slow_thread) is not None:
        slow.join(30)


def _settle(host: Any) -> None:
    if (slow := host._slow_thread) is not None:
        slow.join(30)


def test_the_first_status_after_start_answers_at_once(setup: Any) -> None:
    """Fails before: the first status ran `docker system df -v` and the dry run's image list itself (3 s here)."""
    host, runner, clock = setup
    started = time.monotonic()
    snap = ask(helper.Helper(host, TOKEN, background=False), "status")["snapshot"]
    took_ms = round((time.monotonic() - started) * 1000)
    assert took_ms < AT_ONCE_MS, f"the first status took {took_ms} ms"
    assert snap["containers"]["clearstream-app"]["status"] == "running"  # the cheap readings are live
    # nothing measured yet: said as such (#547 review Minor 2: "measuring" and None, never a failure or 0 bytes)
    assert snap["cleanup"] == {"measuring": True} and snap["disk"]["build_cache"] is None
    _settle(host)
    assert runner.slow_on and set(runner.slow_on) == {"slow-readings"}  # never on the calling thread
    clock.tick(helper.SNAPSHOT_TTL + 1)
    started = time.monotonic()
    snap = ask(helper.Helper(host, TOKEN, background=False), "status")["snapshot"]
    assert round((time.monotonic() - started) * 1000) < AT_ONCE_MS
    assert snap["disk"]["build_cache"] == 2_152_000_000 and isinstance(snap["cleanup"], dict)


def test_an_expired_reading_is_answered_as_last_saved_and_measured_again_behind(setup: Any) -> None:
    """Every 10 minutes (DISK_TTL, CLEANUP_TTL) one status used to pay the whole measurement too."""
    host, runner, clock = setup
    ask(helper.Helper(host, TOKEN, background=False), "status")
    _settle(host)
    first = len(runner.slow_on)
    clock.tick(max(helper.DISK_TTL, helper.CLEANUP_TTL) + 1)
    started = time.monotonic()
    snap = ask(helper.Helper(host, TOKEN, background=False), "status")["snapshot"]
    assert round((time.monotonic() - started) * 1000) < AT_ONCE_MS
    assert snap["disk"]["build_cache"] == 2_152_000_000 and isinstance(snap["cleanup"], dict)  # as last saved
    _settle(host)
    assert len(runner.slow_on) > first  # and measured again, behind


def test_one_background_reading_at_a_time(setup: Any) -> None:
    host, runner, _ = setup
    for _ in range(5):
        host.refresh_slow_later()
    _settle(host)
    assert runner.slow_on.count("slow-readings") <= 3  # one pass: df (build cache), image ls, df at most once more


def test_check_again_still_measures_everything(setup: Any) -> None:
    host, runner, _ = setup
    snap = ask(helper.Helper(host, TOKEN, background=False), "recheck")["snapshot"]
    assert snap["disk"]["build_cache"] == 2_152_000_000 and isinstance(snap["cleanup"], dict)
    assert threading.current_thread().name in runner.slow_on


# ------------------------------------------------------------------ #547 round 3 (the desk's review 41fab3ce)
def test_r3_check_again_right_after_a_status_measures_everything(setup: Any) -> None:
    """#547 review Minor 1. Fails before: "Check again" within 60 s of a status reused the status's quick reading (the
    saved figures, or "measuring"), so the press measured nothing."""
    host, runner, clock = setup
    quick = ask(helper.Helper(host, TOKEN, background=False), "status")["snapshot"]
    assert quick["cleanup"] == {"measuring": True}
    _settle(host)
    clock.tick(1)
    full = ask(helper.Helper(host, TOKEN, background=False), "recheck")["snapshot"]
    assert isinstance(full["cleanup"], dict) and "bytes" in full["cleanup"]
    assert full["disk"]["build_cache"] == 2_152_000_000


def test_r3_a_failing_background_dry_run_is_said_not_an_old_figure(setup: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """#547 review Minor 2. Fails before: a background dry run that failed saved nothing, so every status kept serving
    the last good figure (bytes already gone, or never there) with a Clean up button."""
    host, runner, clock = setup
    ask(helper.Helper(host, TOKEN, background=False), "recheck")
    clock.tick(helper.CLEANUP_TTL + 1)

    def vanished() -> Any:
        raise FileNotFoundError("a folder went mid-walk")

    monkeypatch.setattr(host, "_stale_images", vanished)
    first = ask(helper.Helper(host, TOKEN, background=False), "status")["snapshot"]
    assert isinstance(first["cleanup"], dict) and "bytes" in first["cleanup"]  # the last figure, while it re-measures
    _settle(host)
    clock.tick(helper.SNAPSHOT_TTL + 1)
    assert ask(helper.Helper(host, TOKEN, background=False), "status")["snapshot"]["cleanup"] is None  # can't work out


def test_r3_a_figure_too_old_is_measuring(setup: Any) -> None:
    host, runner, clock = setup
    ask(helper.Helper(host, TOKEN, background=False), "recheck")
    clock.tick(helper.CLEANUP_STALE + 1)
    host.refresh_slow_later = lambda: None  # type: ignore[method-assign]  # nothing re-measures in this test
    assert ask(helper.Helper(host, TOKEN, background=False), "status")["snapshot"]["cleanup"] == {"measuring": True}


class GateRunner(FakeRunner):
    """The first `docker system df` waits until the test lets it go (no sleeps: an event)."""

    def __init__(self) -> None:
        super().__init__()
        self.started, self.release = threading.Event(), threading.Event()

    def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
        if argv[:3] == ["docker", "system", "df"] and not self.started.is_set():
            self.started.set()
            assert self.release.wait(30)
        return super().run(argv, timeout)


def test_r3_a_background_reading_from_before_a_prune_is_not_saved(setup: Any, tmp_path: Path) -> None:
    """#547 review Minor 2. Fails before: a background pass that began before a prune (or a Clean up press) saved its
    reading after it, so Health advertised build cache and bytes already freed."""
    _, _, clock = setup
    runner = GateRunner()
    host = helper.Host(runner, helper.Store(tmp_path / "state2"), clock=clock.wall, monotonic=clock.monotonic)
    host.refresh_slow_later()
    try:
        assert runner.started.wait(30)
        host.forget_build_cache()  # the prune, while the background pass is measuring
    finally:
        runner.release.set()
        _settle(host)
    assert host.store.read("disk.json") == {} and host.store.read("cleanup.json") == {}
    host.refresh_slow_later()  # the next pass, after the prune, saves as usual
    _settle(host)
    assert host.store.read("disk.json")["build_cache"] == 2_152_000_000 and "bytes" in host.store.read("cleanup.json")


def test_r3_a_background_thread_that_never_started_never_blocks_the_next(setup: Any,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """#547 review Minor 2. Fails before: the thread was recorded before start(), so one failed start ("can't start
    new thread") left it recorded for good and the slow figures were never measured again."""
    host, runner, _ = setup
    real = threading.Thread

    class Refused(real):  # type: ignore[misc, valid-type]
        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(helper.threading, "Thread", Refused)
    with pytest.raises(RuntimeError):
        host.refresh_slow_later()
    assert host._slow_thread is None
    monkeypatch.setattr(helper.threading, "Thread", real)
    host.refresh_slow_later()
    _settle(host)
    assert "slow-readings" in runner.slow_on


def test_r3_health_says_clean_up_is_still_working_it_out() -> None:
    """#547 review Minor 2: "measuring" offers no button; on a tight Docker disk the row says it's being worked out."""
    from app import hosthealth

    def storage(free_gb: int) -> dict[str, Any]:
        snap = {"containers": {}, "disk": {"free": free_gb * 1024**3, "total": 200 * 1024**3, "build_cache": None},
                "cleanup": {"measuring": True}}
        return next(r for r in hosthealth.parts(snap, {"connection_status": "connected"}, None, [], 0)
                    if r["id"] == "storage")

    tight = storage(8)
    assert tight["fix"] is None and tight["state"] != "ok"
    assert tight["words"].endswith(" Clean up is still working out what it can free.")
    roomy = storage(120)
    assert roomy["state"] == "ok" and "working out" not in roomy["words"] and roomy["fix"] is None


def test_r3_after_a_press_the_readings_are_measured_again_and_carry_their_time(setup: Any) -> None:
    """The lead: saved readings say how old they are, and a press drops them so the next status measures afresh."""
    host, runner, clock = setup
    ask(helper.Helper(host, TOKEN, background=False), "recheck")
    clock.tick(helper.SNAPSHOT_TTL + 1)
    snap = ask(helper.Helper(host, TOKEN, background=False), "status")["snapshot"]
    assert snap["disk"]["build_cache_at"] == snap["cleanup"]["at"] == clock.now - helper.SNAPSHOT_TTL - 1
    host.forget_build_cache()  # what a press or a prune does
    host._forget("cleanup.json")
    clock.tick(helper.SNAPSHOT_TTL + 1)
    snap = ask(helper.Helper(host, TOKEN, background=False), "status")["snapshot"]
    assert snap["cleanup"] == {"measuring": True} and snap["disk"]["build_cache"] is None
    _settle(host)
    clock.tick(helper.SNAPSHOT_TTL + 1)
    snap = ask(helper.Helper(host, TOKEN, background=False), "status")["snapshot"]
    assert snap["disk"]["build_cache_at"] == snap["cleanup"]["at"] == clock.now - helper.SNAPSHOT_TTL - 1
