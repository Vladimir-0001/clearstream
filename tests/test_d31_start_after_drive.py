"""Day 31 (docs/SELF-HEALING.md "start-exited-container, its limits"; lead decision 2026-12-04): the watchdog starts the app or qBittorrent that a late media
drive kept from starting, once the drive is back; an allowlist change (docs/SECURITY.md "Day 31: start-exited-container").

The host is test_d30_host_helper's fake ``Runner``: no test runs docker.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_d30_host_helper import TOKEN, Clock, FakeRunner, ask, helper

ERROR = 'invalid mount config for type "bind": bind source path does not exist: {path}'


class DriveRunner(FakeRunner):
    """``docker inspect`` of one container's state and start error, by container; ``docker start`` recorded."""

    def __init__(self) -> None:
        super().__init__()
        self.state: dict[str, tuple[str, str]] = {}  # container -> (status, start error)
        self.binds: dict[str, list[str]] = {}  # container -> its bind sources besides the one the error names
        self.inspect_fails = False

    def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
        if argv[:2] == ["docker", "inspect"] and argv[3].startswith("{{.State.Status}}"):
            self.calls.append(list(argv))
            if self.inspect_fails:
                return 1, "Cannot connect to the Docker daemon"
            status, error = self.state.get(argv[4], ("running", ""))
            if argv[3].startswith("{{.State.Status}}|"):  # eec69b54's format (the fail-before runs)
                return 0, f"{status}|{json.dumps(error)}\n"
            named = error.rsplit(": ", 1)[-1] if "bind source" in error else None
            binds = [f"{b}:/x{i}" for i, b in enumerate(self.binds.get(argv[4], []))]
            mounts = [{"Type": "bind", "Source": named, "Target": "/downloads"}] if named else []
            return 0, f"{status}\n{json.dumps(error)}\n{json.dumps(binds)}\n{json.dumps(mounts)}\n"
        return super().run(argv, timeout)

    def starts(self) -> list[list[str]]:
        return [c for c in self.calls if c[:2] == ["docker", "start"]]


@pytest.fixture
def drive(tmp_path: Path) -> Path:
    return tmp_path / "BigDisk" / "clearstream-nas" / "downloads"


@pytest.fixture
def runner() -> DriveRunner:
    return DriveRunner()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def host(tmp_path: Path, runner: DriveRunner, clock: Clock) -> Any:
    return helper.Host(runner, helper.Store(tmp_path / "state"), clock=clock.wall, monotonic=clock.monotonic)


def _rules() -> list[dict[str, Any]]:
    return helper.load_rules(helper.RULES_FILE)


def _rule(name: str) -> dict[str, Any]:
    return next(r for r in _rules() if r["name"] == name)


def _run(host: Any, clock: Clock, times: int = 2) -> dict[str, str]:
    out: dict[str, str] = {}
    for _ in range(times):
        out = helper.watchdog(host, _rules())
        clock.tick(60)
    return out


def _late(runner: DriveRunner, drive: Path, *names: str) -> None:
    for name in names:
        runner.state[name] = ("exited", ERROR.format(path=drive))


def test_the_app_a_late_drive_kept_down_starts_once_the_drive_is_back(host: Any, runner: DriveRunner, clock: Clock,
                                                                      drive: Path) -> None:
    """Failed before: nothing ever started it (Docker's restart policy needs one successful start)."""
    _late(runner, drive, helper.APP)
    out = _run(host, clock, 6)
    assert runner.starts() == [] and out["start-app-after-drive"] == "ok"
    assert out["drive-missing-at-start"] == "acted"  # the owner hears it, once
    assert runner.notes[-1][0] == "Static: the media drive is missing"
    drive.mkdir(parents=True)
    (drive / "Films").mkdir()
    out = _run(host, clock)
    assert runner.starts() == [["docker", "start", helper.APP]]
    assert out["start-app-after-drive"] == "acted"
    assert runner.notes[-1][0] == "Static: started after the drive came back"
    events = host.store.events()
    assert events[-1]["action"] == "start-exited-container" and events[-1]["by"] == "watchdog" and events[-1]["ok"]


def test_an_empty_mount_point_is_not_the_drive_back(host: Any, runner: DriveRunner, clock: Clock, drive: Path) -> None:
    """Guard: the folder exists but is empty (the bare mount point): still waiting, nothing started."""
    _late(runner, drive, helper.APP)
    drive.mkdir(parents=True)
    _run(host, clock, 4)
    assert runner.starts() == []


def test_qbittorrent_starts_only_with_the_vpn_healthy(host: Any, runner: DriveRunner, clock: Clock,
                                                      drive: Path) -> None:
    _late(runner, drive, helper.QBIT)
    drive.mkdir(parents=True)
    (drive / "x.mkv").write_bytes(b"x")
    runner.sick(helper.GLUETUN, "starting")
    out = _run(host, clock, 3)
    assert runner.starts() == [] and out["start-downloads-after-drive"] == "waiting:vpn_healthy"
    runner.inspect = runner.inspect.replace("/clearstream-gluetun|running|starting|", "/clearstream-gluetun|running|healthy|")
    out = _run(host, clock, 2)
    assert runner.starts() == [["docker", "start", helper.QBIT]]


@pytest.mark.parametrize("error", ["", "OCI runtime create failed: exit status 1", "the owner stopped it"])
def test_a_container_stopped_for_any_other_reason_is_left_alone(host: Any, runner: DriveRunner, clock: Clock,
                                                                error: str, drive: Path) -> None:
    """Guard: stopped on purpose, or failing for another reason, is not this rule's to start."""
    drive.mkdir(parents=True)
    (drive / "x.mkv").write_bytes(b"x")
    runner.state[helper.APP] = ("exited", error)
    _run(host, clock, 4)
    assert runner.starts() == []


def test_cant_tell_starts_nothing(host: Any, runner: DriveRunner, clock: Clock, drive: Path) -> None:
    _late(runner, drive, helper.APP)
    drive.mkdir(parents=True)
    (drive / "x.mkv").write_bytes(b"x")
    runner.inspect_fails = True
    _run(host, clock, 4)
    assert runner.starts() == []


def test_at_most_three_starts_a_day(host: Any, runner: DriveRunner, clock: Clock, drive: Path) -> None:
    """The drive keeps dropping (or the start keeps failing): three tries a day, then one "still not starting"."""
    drive.mkdir(parents=True)
    (drive / "x.mkv").write_bytes(b"x")
    for _ in range(6):
        _late(runner, drive, helper.APP)  # exited again after each start
        _run(host, clock, 2)
        clock.tick(3600)  # past the cool-down and the hourly cap: only the day's cap is left
    assert len(runner.starts()) == 3
    assert [t for t, _ in runner.notes].count("Static: still not starting") == 1
    gave_up = next(text for t, text in runner.notes if t == "Static: still not starting")
    assert "3 times" not in gave_up and "limit" in gave_up  # review S2: it fires at either cap, so no count
    clock.tick(86400)
    _late(runner, drive, helper.APP)
    _run(host, clock, 2)
    assert len(runner.starts()) == 4


NETNS = "Error response from daemon: Cannot join network namespace of a non running container: 0b3f"


def test_qbittorrent_started_before_gluetun_starts_once_gluetun_is_healthy(host: Any, runner: DriveRunner,
                                                                            clock: Clock) -> None:
    """The soak's reboot-order: qBittorrent started before the VPN stayed Exited for good (20 of 20 probes). Gluetun
    still starting: nothing; Gluetun healthy: started, once."""
    runner.state[helper.QBIT] = ("exited", NETNS)
    runner.sick(helper.GLUETUN, "starting")
    out = _run(host, clock, 3)
    assert runner.starts() == [] and out["start-downloads-after-drive"] == "waiting:vpn_healthy"
    runner.inspect = runner.inspect.replace("/clearstream-gluetun|running|starting|", "/clearstream-gluetun|running|healthy|")
    _run(host, clock, 2)
    assert runner.starts() == [["docker", "start", helper.QBIT]]
    last = host.store.events()[-1]
    assert (last["action"], last["rule"], last["ok"]) == ("start-exited-container", "start-downloads-after-drive", True)


def test_gluetun_unhealthy_at_the_moment_it_acts_starts_nothing(host: Any, runner: DriveRunner) -> None:
    """The action reads Gluetun again itself, whatever the rule's guard saw a minute earlier."""
    runner.state[helper.QBIT] = ("exited", NETNS)
    runner.sick(helper.GLUETUN, "unhealthy")
    ok, why = host.start_exited(helper.QBIT)
    assert not ok and runner.starts() == [] and "wait for the VPN" in why


@pytest.mark.parametrize("name", [helper.APP, helper.GLUETUN])
def test_the_namespace_error_starts_only_qbittorrent(host: Any, runner: DriveRunner, clock: Clock, name: str) -> None:
    """Guard: the same words on the app (or Gluetun itself) are not this rule's."""
    runner.state[name] = ("exited", NETNS)
    assert host.mount_blocked(name) == "fine"
    _run(host, clock, 4)
    assert runner.starts() == []


def test_the_app_cant_press_it_and_rules_must_cap_it_per_day(host: Any, runner: DriveRunner) -> None:
    """The allowlist change stays narrow: the socket refuses it (not in ACTIONS), a rule naming it needs per_day ≤ 3,
    and its condition may only name the app, qBittorrent or (day 37) the engine (never Gluetun)."""
    h = helper.Helper(host, TOKEN, background=False)
    assert ask(h, "start-exited-container") == {"ok": False, "error": "unknown action"}
    rule = {**_rule("start-app-after-drive")}
    assert helper.rule_errors([rule]) == []
    assert helper.rule_errors([{k: v for k, v in rule.items() if k != "per_day"}])
    assert helper.rule_errors([{**rule, "per_day": 4}])
    gluetun = {**rule, "when": [{**rule["when"][0], "container": helper.GLUETUN}]}
    assert any("the app, qBittorrent or the engine" in e for e in helper.rule_errors([gluetun]))  # day 37
    assert helper.GLUETUN not in helper.STARTABLE


# ----- the merge desk's review of eec69b54


def test_s1_each_rule_starts_its_own_container_only(host: Any, runner: DriveRunner, clock: Clock, drive: Path) -> None:
    """Both late: the app's rule starts the app only, and qBittorrent's rule starts qBittorrent with its own words and
    caps (failed on eec69b54: the app's rule started both in one run)."""
    drive.mkdir(parents=True)
    (drive / "x.mkv").write_bytes(b"x")
    _late(runner, drive, helper.APP, helper.QBIT)
    _run(host, clock, 2)
    starts = {e["rule"]: e["why"] for e in host.store.events() if e["action"] == "start-exited-container"}
    assert set(starts) == {"start-app-after-drive", "start-downloads-after-drive"}
    assert sorted(c[2] for c in runner.starts()) == sorted([helper.APP, helper.QBIT])
    titles = [t for t, _ in runner.notes]
    assert "Static: started after the drive came back" in titles
    assert "Static: downloads started after the drive came back" in titles


def test_s1_a_rule_names_its_own_container(host: Any) -> None:
    rule = _rule("start-app-after-drive")
    assert helper.rule_errors([{k: v for k, v in rule.items() if k != "container"}])
    assert helper.rule_errors([{**rule, "container": helper.QBIT}])  # not its condition's container
    assert helper.rule_errors([{**rule, "container": helper.GLUETUN}])


def test_n1_every_bind_must_be_back(host: Any, runner: DriveRunner, clock: Clock, drive: Path, tmp_path: Path) -> None:
    """Docker names only the first bind it misses: with the drive back but another bind source still missing, nothing
    starts (failed on eec69b54: it started on the first one alone)."""
    drive.mkdir(parents=True)
    (drive / "x.mkv").write_bytes(b"x")
    runner.binds[helper.APP] = [str(tmp_path / "cache-drive" / "clearstream")]
    _late(runner, drive, helper.APP)
    _run(host, clock, 3)
    assert runner.starts() == []
    (tmp_path / "cache-drive" / "clearstream").mkdir(parents=True)
    _run(host, clock, 2)
    assert runner.starts() == [["docker", "start", helper.APP]]


def test_n3_a_drive_that_cant_be_read_says_so(host: Any, runner: DriveRunner, clock: Clock, drive: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """The drive is there but answers with an I/O error: no start, and the message says "can't be read", never "plug
    it in" (failed on eec69b54: it read "waiting" for good)."""
    drive.mkdir(parents=True)
    (drive / "x.mkv").write_bytes(b"x")
    real = helper.os.lstat

    def lstat(path: Any, *args: Any, **kwargs: Any) -> Any:
        if str(path) == str(drive):
            raise OSError(5, "Input/output error", str(path))
        return real(path, *args, **kwargs)
    monkeypatch.setattr(helper.os, "lstat", lstat)
    _late(runner, drive, helper.APP)
    _run(host, clock, 6)
    assert runner.starts() == []
    titles = [t for t, _ in runner.notes]
    assert "Static: the media drive can't be read" in titles
    assert "Static: the media drive is missing" not in titles


def test_f1_a_root_only_bind_the_helper_cant_read_doesnt_stop_qbittorrent(host: Any, runner: DriveRunner,
                                                                          clock: Clock, drive: Path,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's re-check (F1): qBittorrent also binds /etc/vpn's files, root-only (0700) on the host, so
    the helper's user gets EACCES on them. Docker reads them as root, so they're there: the drive back starts it.
    A drive that itself refuses (the named source) still says "can't be read". Failed on 4fd5c0fd: "unreadable"
    for good, so qBittorrent never started after a late drive and no alert said so."""
    drive.mkdir(parents=True)
    (drive / "x.mkv").write_bytes(b"x")
    vpn = "/etc/vpn/resolv.conf"
    runner.binds[helper.QBIT] = [vpn]
    real = helper.os.lstat

    def lstat(path: Any, *args: Any, **kwargs: Any) -> Any:
        if str(path) == vpn:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *args, **kwargs)
    monkeypatch.setattr(helper.os, "lstat", lstat)
    _late(runner, drive, helper.QBIT)
    _run(host, clock, 3)
    assert runner.starts() == [["docker", "start", helper.QBIT]]
    assert host.mount_blocked(helper.QBIT) == "ready"


def test_f1_the_drive_itself_refusing_still_says_it_cant_be_read(host: Any, runner: DriveRunner, clock: Clock,
                                                                 drive: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The F1 guard's other half: only binds other than the one Docker named may be unreadable. The media drive itself
    refusing (a root-only mount) still starts nothing and says "can't be read" (the re-check's test gap)."""
    drive.mkdir(parents=True)
    (drive / "x.mkv").write_bytes(b"x")
    real = helper.os.lstat

    def lstat(path: Any, *args: Any, **kwargs: Any) -> Any:
        if str(path) == str(drive):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *args, **kwargs)
    monkeypatch.setattr(helper.os, "lstat", lstat)
    _late(runner, drive, helper.APP)
    _run(host, clock, 6)
    assert runner.starts() == []
    assert "Static: the media drive can't be read" in [t for t, _ in runner.notes]


@pytest.mark.parametrize("words", [NETNS, "Error response from daemon: cannot join network of a non running container"])
def test_n5_both_dockers_wordings_of_the_namespace_error(host: Any, runner: DriveRunner, words: str) -> None:
    """Production's Docker 29.0.4 (and the soak's 29.6.2) say "...network namespace of a non running container"; older
    daemons said "...network of a non running container" (failed on eec69b54 for the older wording)."""
    runner.state[helper.QBIT] = ("exited", words)
    assert host.mount_blocked(helper.QBIT) == "ready"
