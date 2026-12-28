"""Day 37 (b): deployment/qbit-watchdog's rules run in the host helper where the VPN fixes are on (docs/SELF-HEALING.md
"qBittorrent's watchdog in the helper"; the lead's approval). The helper reads qBittorrent's network from the app's
qbit-network.json (it never holds qBittorrent's password), the VPN's new tunnels from /proc, and qBittorrent's own
egress; the timer and the helper hand off so only one acts.

The replays use docs/VPN-HEALTH.md's Gluetun tunnel restarts (UTC), sampled a minute apart as both timers do. No test
runs docker, systemctl or a network call; every path the helper writes is under tmp_path. Run in the py3.12 container.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from app import healthnotes, hosthealth
from tests.test_d30_host_helper import HELPER_PATH, Clock, helper
from tests.test_d37_vpn_storm import GluetunHost, _at

RULES = helper.load_rules(HELPER_PATH.with_name("rules.json"))
QBIT_RULES = [r for r in RULES if r["action"] == helper.QBIT_ACTION]
NAMES = ["downloads-no-network", "downloads-new-tunnel", "downloads-orphaned"]
TIMER = HELPER_PATH.parents[1] / "qbit-watchdog/qbit-watchdog.sh"


def _stamp(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


@pytest.fixture(autouse=True)
def _own_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every folder the helper touches is the test's own: the timer's state, the app's database folder, and (the desk,
    day 37) Clean up's folders, with rmtree/unlink refusing any path outside tmp_path."""
    monkeypatch.setattr(helper, "QBIT_WATCHDOG_STATE", tmp_path / "qbit-watchdog")
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(helper, "APP_DB", str(tmp_path / "data/clearstream.db"))
    monkeypatch.setattr(helper, "PROC", tmp_path / "proc")
    shm = tmp_path / "shm"
    (shm / "clearstream-sbx-1000").mkdir(parents=True)
    monkeypatch.setattr(helper, "SHM", shm)
    monkeypatch.setattr(helper, "SBX_ROOT", shm / "clearstream-sbx-1000")
    monkeypatch.setattr(helper, "KEEP_IMAGES", tmp_path / "keep-images.txt")
    monkeypatch.setattr(helper, "KEEP_DIR", tmp_path / "keep-images.d")
    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(helper.tempfile, "tempdir", str(tmp_path / "tmp"))  # the dry run's copy of the state
    real_rmtree, real_unlink = helper.shutil.rmtree, Path.unlink

    def _inside(path: Any) -> Path:
        # the folder it sits in, resolved: a link inside tmp_path is removed itself, never its target
        found = Path(path).absolute().parent.resolve() / Path(path).name
        if Path(path).name in ("", ".", "..") or not found.is_relative_to(tmp_path.resolve()):  # #541 r2 nit: no ..
            raise AssertionError(f"a test reached outside its folder: {found}")
        return found

    monkeypatch.setattr(helper.shutil, "rmtree", lambda path, *a, **k: real_rmtree(_inside(path), *a, **k))
    real_remove = helper.remove_folder_at  # day 37: Clean up removes through an open folder; the same refusal
    monkeypatch.setattr(helper, "remove_folder_at", lambda fd, name, **kw: (
        _inside(Path(os.readlink(f"/proc/self/fd/{fd}")) / name), real_remove(fd, name, **kw))[-1])
    monkeypatch.setattr(Path, "unlink", lambda self, *a, **k: real_unlink(_inside(self), *a, **k))
    monkeypatch.setenv("CLEARSTREAM_HELPER_VPN_FIXES", "1")


class QbitHost(GluetunHost):
    """Gluetun and qBittorrent as `docker inspect` and /proc show them; qBittorrent's network as the app writes it.
    ``docker restart`` of qBittorrent gives it a new start time and (``heals``) the network back."""

    def __init__(self, tmp_path: Path, clock: Clock, qbit_started: str) -> None:
        super().__init__(tmp_path / "proc")
        self.tmp, self.clock = tmp_path, clock
        self.qbit_started, self.gluetun_health = qbit_started, "healthy"
        self.wedged, self.heals = False, True
        self.egress = (0, "200")
        self.units["clearstream-qbit-watchdog.timer"] = "inactive"
        self.app_reads = True  # False: the app couldn't reach qBittorrent (no fresh dht/conn)
        self._restarts: list[list[str]] = []  # kept as they happen: a day's replay asks after every minute

    def write_network(self) -> None:
        """What app/healthnotes.py writes each minute."""
        dht, conn = (0, "firewalled") if self.wedged else (145, "connected")
        found = {"version": 1, "at": int(self.clock.now), "dht": dht if self.app_reads else None,
                 "conn": conn if self.app_reads else None}
        (self.tmp / "data" / helper.QBIT_NETWORK_FILE).write_text(json.dumps(found))

    def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
        if argv[:2] == ["docker", "restart"]:
            self._restarts.append(list(argv))
        self.inspect = (f"/clearstream-app|running|healthy|2026-11-18T23:18:30Z\n"
                        f"/clearstream-gluetun|running|{self.gluetun_health}|{self.started}\n"
                        f"/clearstream-qbittorrent|running|healthy|{self.qbit_started}\n"
                        "Error: No such object: clearstream-engine\nError: No such object: bitmagnet\n"
                        "Error: No such object: bitmagnet-postgres\nError: No such object: clearstream-beta\n")
        if argv[:2] == ["docker", "exec"]:
            self.calls.append(list(argv))
            return self.egress
        if argv[:2] == ["docker", "restart"] and argv[-1] == helper.QBIT:
            self.calls.append(list(argv))
            self.qbit_started = _stamp(self.clock.now)
            self.wedged = self.wedged and not self.heals
            return 0, ""
        return super().run(argv, timeout)

    def restarts(self) -> list[list[str]]:
        # Not a scan of self.calls: a whole day's replay records ~10,000 calls and asks after every minute, so the
        # scan made the six-a-day test quadratic (25-28 s on a loaded CI worker, bugfinder: the slow ceiling).
        return list(self._restarts)


class _DiskStore(helper.Store):
    """The real Store on disk, minus rewrites of a file with the same text: the watchdog saves its files every minute,
    and a day's replay spent half its time on ~10,000 unchanged atomic rewrites. Every change still lands in the real
    file and is read back from it, so the day cap is still the one limits.json keeps."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self._last: dict[str, str] = {}

    def _replace(self, name: str, text: str) -> None:
        if self._last.get(name) == text and (self.root / name).is_file():
            return
        super()._replace(name, text)
        self._last[name] = text


def _host(tmp_path: Path, runner: Any, clock: Clock) -> Any:
    return helper.Host(runner, _DiskStore(tmp_path / "state"), clock=clock.wall, monotonic=clock.monotonic)


def _replay(tmp_path: Path, start: str, end: str, tunnels: list[str], wedge: list[str],
            recreates: tuple[str, ...] = (), qbit_started: str = "2026-11-18T23:18:20Z",
            rules: list[dict[str, Any]] | None = None, setup: Any = None) -> tuple[QbitHost, list[str]]:
    """Both rules' minute timer from ``start`` to ``end``: a new tun0 at each ``tunnels`` time, a new Gluetun start
    at each ``recreates`` time, and qBittorrent losing the network at each ``wedge`` time (a restart heals it).
    Returns the host and the minutes the helper restarted qBittorrent."""
    clock = Clock(_at(start))
    runner = QbitHost(tmp_path, clock, qbit_started)
    runner.started = "2026-11-18T23:18:00Z"
    if setup:
        setup(runner)
    host = _host(tmp_path, runner, clock)
    due = sorted([(_at(t), "tunnel") for t in tunnels] + [(_at(t), "recreate") for t in recreates]
                 + [(_at(t), "wedge") for t in wedge])
    ifindex, restarted = 2072, []
    while clock.now <= _at(end):
        while due and due[0][0] <= clock.now:
            what = due.pop(0)[1]
            if what == "wedge":
                runner.wedged = True
                continue
            if what == "recreate":
                runner.started = _stamp(clock.now)
            ifindex += 1
            runner.tunnel(ifindex)
        runner.write_network()
        before = len(runner._restarts)
        helper.watchdog(host, QBIT_RULES if rules is None else rules)
        if len(runner._restarts) > before:
            restarted.append(time.strftime("%m-%d %H:%M", time.gmtime(clock.now)))
        clock.tick(60)
    return runner, restarted


# ----------------------------------------------------------------------------------------------- the replays
def test_11_20_22_42_a_new_tunnel_wedges_it_one_restart_a_minute_later(tmp_path: Path) -> None:
    """2026-11-20 22:42 UTC: Gluetun's new tunnel left qBittorrent with 0 DHT nodes for 15 hours. The helper restarts
    it once the tunnel is a minute old, never Gluetun, and tells the owner."""
    runner, restarted = _replay(tmp_path, "2026-11-20 22:30", "2026-11-21 02:00", ["2026-11-20 22:42"],
                                ["2026-11-20 22:42"])
    assert restarted == ["11-20 22:43"]
    assert runner.restarts() == [["docker", "restart", "--time", "20", "clearstream-qbittorrent"]]
    assert [t for t, _ in runner.notes] == ["Static: qBittorrent restarted"]
    assert "VPN reconnected" in runner.notes[0][1] and "Gluetun" not in runner.notes[0][1]
    assert [c for c in runner.calls if "clearstream-gluetun" in c and c[:3] != ["docker", "inspect", "--format"]] == []


def test_11_21_15_32_and_15_48_one_restart_per_tunnel(tmp_path: Path) -> None:
    """11-21: it wedged again, idle, after the 15:32 and 15:48 tunnel restarts: one restart each."""
    _, restarted = _replay(tmp_path, "2026-11-21 15:20", "2026-11-21 16:30",
                           ["2026-11-21 15:32", "2026-11-21 15:48"], ["2026-11-21 15:32", "2026-11-21 15:48"])
    assert restarted == ["11-21 15:33", "11-21 15:49"]


def test_a_new_tunnel_it_survives_restarts_nothing(tmp_path: Path) -> None:
    _, restarted = _replay(tmp_path, "2026-11-20 17:20", "2026-11-20 18:30",
                           ["2026-11-20 17:32", "2026-11-20 17:40"], [])
    assert restarted == []


def test_wedged_without_a_new_tunnel_restarts_after_three_checks(tmp_path: Path) -> None:
    runner, restarted = _replay(tmp_path, "2026-11-22 10:00", "2026-11-22 11:00", [], ["2026-11-22 10:10"])
    assert restarted == ["11-22 10:12"]  # 10:10, 10:11, 10:12: three bad checks over two minutes
    assert "no network for 2 minutes" in runner.notes[0][1]


def test_one_that_stays_wedged_restarts_at_most_six_times_a_day(tmp_path: Path) -> None:
    """deployment/qbit-watchdog's DAY_CAP (#390 review S1): a VPN that keeps wedging it can't restart it all day."""
    runner, restarted = _replay(tmp_path, "2026-11-22 00:00", "2026-11-22 23:59", [], ["2026-11-22 00:05"],
                                setup=lambda r: setattr(r, "heals", False))
    assert len(restarted) == 6 and restarted[0] == "11-22 00:07"
    assert [t for t, _ in runner.notes].count("Static: qBittorrent keeps losing the network") == 1


def test_the_orphaned_network_restarts_without_asking_its_egress(tmp_path: Path) -> None:
    """Day 31 (the Jetson soak's vpn-drop): Gluetun itself restarted, so qBittorrent kept the gone container's network
    and the app can't reach it. Gluetun healthy and qBittorrent up 5 min: restart it. No exec: nothing can answer."""
    runner, restarted = _replay(tmp_path, "2026-11-23 09:00", "2026-11-23 10:00", [], [],
                                recreates=("2026-11-23 09:10",),
                                setup=lambda r: setattr(r, "app_reads", False))  # unknown network all along
    assert restarted == ["11-23 09:10"]
    assert [c for c in runner.calls if c[:2] == ["docker", "exec"]] == []
    assert "VPN container restarted" in runner.notes[0][1]


def test_a_qbittorrent_started_under_five_minutes_ago_waits(tmp_path: Path) -> None:
    """Whoever restarted it (a person's Fix it, a deploy, the timer before a handoff), not again within 5 min."""
    _, restarted = _replay(tmp_path, "2026-11-23 09:00", "2026-11-23 09:20", [], [],
                           recreates=("2026-11-23 09:00",), qbit_started="2026-11-23T08:58:00Z",
                           setup=lambda r: setattr(r, "app_reads", False))
    assert restarted == ["11-23 09:03"]  # orphaned at 09:00, but up only since 08:58


# ----------------------------------------------------------------------------------------------- the guards
def test_egress_check_fails_so_no_restart(tmp_path: Path) -> None:
    """The lead: when qBittorrent's own way out fails, the VPN path is down: Gluetun's own recovery, not a restart."""
    def no_way_out(r: QbitHost) -> None:
        r.egress = (0, "000")
    runner, restarted = _replay(tmp_path, "2026-11-20 22:30", "2026-11-20 23:30", ["2026-11-20 22:42"],
                                ["2026-11-20 22:42"], setup=no_way_out)
    assert restarted == [] and runner.notes == []
    assert any(c[:3] == ["docker", "exec", "clearstream-qbittorrent"] and helper.EGRESS_URL in c for c in runner.calls)
    runner.egress = (1, "")
    clock = Clock(_at("2026-11-21 00:00"))
    runner.clock = clock
    # The previous replay stopped at 23:30. Rebuild the streak after the timer gap before testing failed egress.
    for _ in range(2):
        runner.write_network()
        out = helper.watchdog(_host(tmp_path, runner, clock), QBIT_RULES)
        assert out["downloads-no-network"] == "counting" and runner.restarts() == []
        clock.tick(60)
    runner.write_network()
    out = helper.watchdog(_host(tmp_path, runner, clock), QBIT_RULES)
    assert out["downloads-no-network"] == "waiting:qbit_egress" and runner.restarts() == []


def test_an_unhealthy_vpn_restarts_nothing(tmp_path: Path) -> None:
    _, restarted = _replay(tmp_path, "2026-11-20 22:30", "2026-11-20 23:30", ["2026-11-20 22:42"],
                           ["2026-11-20 22:42"], setup=lambda r: setattr(r, "gluetun_health", "unhealthy"))
    assert restarted == []


def _run_timer(tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """deployment/qbit-watchdog's real script, its state under tmp_path, with a `docker` that only logs and fails."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "docker").write_text("#!/bin/sh\necho \"$@\" >> \"$DOCKER_LOG\"\nexit 1\n")
    (fake_bin / "docker").chmod(0o755)
    env = {"PATH": f"{fake_bin}:/usr/bin:/bin", "HOME": str(tmp_path), "STATE_DIR": str(tmp_path),
           "DOCKER_LOG": str(tmp_path / "docker.log")}
    return subprocess.run(["/bin/bash", str(TIMER)], env=env, capture_output=True, text=True,  # noqa: S603
                          timeout=30, check=False)


def test_both_installed_so_only_one_acts(tmp_path: Path) -> None:
    """The lead: the timer and the helper on one server. The helper marks helper-owns each run; the timer, seeing it,
    marks deferred and exits before reading anything; only then does the helper act. Without deferred (the timer runs
    an old script) the helper waits, so the old timer stays the only runner."""
    def timer_on(r: QbitHost) -> None:
        r.units["clearstream-qbit-watchdog.timer"] = "active"
    runner, restarted = _replay(tmp_path, "2026-11-20 22:30", "2026-11-20 23:00", ["2026-11-20 22:42"],
                                ["2026-11-20 22:42"], setup=timer_on)
    assert restarted == [] and (tmp_path / "qbit-watchdog/helper-owns").is_file()
    # the timer's side, the real script: helper-owns is fresh, so it marks deferred and exits 0 doing nothing
    done = _run_timer(tmp_path)
    assert done.returncode == 0 and "standing aside" in done.stdout
    assert (tmp_path / "qbit-watchdog/deferred").is_file() and not (tmp_path / "docker.log").exists()
    # now the helper acts: the timer stood aside within the last 3 minutes (its deferred is real-time fresh)
    clock = Clock(time.time())
    runner.clock = clock
    runner.write_network()
    host = _host(tmp_path, runner, clock)
    for _ in range(3):
        helper.watchdog(host, QBIT_RULES)
        clock.tick(60)
        runner.write_network()
    assert len(runner.restarts()) == 1


def test_a_stale_helper_owns_lets_the_timer_run(tmp_path: Path) -> None:
    """The helper stopped (or its VPN fixes were turned off): after 3 minutes the timer runs its rules again."""
    folder = tmp_path / "qbit-watchdog"
    folder.mkdir()
    (folder / "helper-owns").write_text("0\n")
    old = time.time() - 600
    os.utime(folder / "helper-owns", (old, old))
    done = _run_timer(tmp_path)
    assert "standing aside" not in done.stdout and "containers not running" in done.stdout
    assert not (folder / "deferred").exists()


def test_production_without_vpn_fixes_is_off_and_marks_nothing(tmp_path: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """Production's helper (no CLEARSTREAM_HELPER_VPN_FIXES): its timer stays the only runner, unchanged."""
    monkeypatch.delenv("CLEARSTREAM_HELPER_VPN_FIXES")
    clock = Clock(_at("2026-11-20 22:50"))
    runner = QbitHost(tmp_path, clock, "2026-11-18T23:18:20Z")
    runner.wedged = True
    runner.write_network()
    out = helper.watchdog(_host(tmp_path, runner, clock), RULES)
    assert {out[n] for n in NAMES} == {"off:vpn_fixes_on"}
    assert not (tmp_path / "qbit-watchdog").exists() and runner.restarts() == []
    assert not [c for c in runner.calls if c[:2] == ["docker", "exec"]]
    assert helper.Host(runner, helper.Store(tmp_path / "s2")).restart(helper.QBIT_ACTION) == \
        (False, "turned off on this server")


def test_the_socket_refuses_the_watchdogs_restart(tmp_path: Path) -> None:
    assert helper.QBIT_ACTION not in helper.ACTIONS


def test_a_dry_run_stops_at_the_egress_check(tmp_path: Path) -> None:
    """`watchdog --dry-run` refuses every exec, so it reports where it would ask, and restarts nothing."""
    clock = Clock(_at("2026-11-22 10:00"))
    runner = QbitHost(tmp_path, clock, "2026-11-18T23:18:20Z")
    runner.wedged = True
    host = _host(tmp_path, runner, clock)
    for _ in range(2):  # two real bad checks; the dry run is the third
        runner.write_network()
        assert helper.watchdog(host, QBIT_RULES)["downloads-no-network"] == "counting"
        clock.tick(60)
    runner.write_network()
    out = helper.watchdog(host, QBIT_RULES, dry=True)
    assert out["downloads-no-network"] == "waiting:qbit_egress"
    assert runner.restarts() == [] and not [c for c in runner.calls if c[:2] == ["docker", "exec"]]


def test_a_stale_or_odd_network_file_reads_as_unknown(tmp_path: Path) -> None:
    clock = Clock(_at("2026-11-22 10:00"))
    runner = QbitHost(tmp_path, clock, "2026-11-18T23:18:20Z")
    host = _host(tmp_path, runner, clock)
    runner.write_network()
    assert host.qbit_network() == {"dht": 145, "conn": "connected"}
    clock.tick(151)
    assert host.qbit_network() is None  # the app stopped writing
    path = tmp_path / "data" / helper.QBIT_NETWORK_FILE
    for text in ("", "[]", "{\"at\": \"x\"}", json.dumps({"at": clock.now, "dht": True, "conn": 3})):
        path.write_text(text)
        assert host.qbit_network() in (None, {"dht": None, "conn": None})
    assert helper._qbit_no_network({"dht": None, "conn": None}) is None
    assert helper._qbit_no_network({"dht": 0, "conn": "connected"}) is False
    assert helper._qbit_no_network({"dht": 0, "conn": "disconnected"}) is True


# ----------------------------------------------------------------------------------------------- rule_errors
def _rule(**change: Any) -> dict[str, Any]:
    rule = json.loads(json.dumps(next(r for r in QBIT_RULES if r["name"] == "downloads-no-network")))
    rule.update(change)
    return rule


@pytest.mark.parametrize(("change", "says"), [
    ({"only_if": ["vpn_fixes_on"]}, "only_if vpn_fixes_on and qbit_timer_retired"),
    ({"only_if": ["qbit_timer_retired"]}, "only_if vpn_fixes_on and qbit_timer_retired"),
    ({"requires": ["vpn_healthy"]}, "requires vpn_healthy and qbit_egress"),
    ({"requires": ["qbit_egress"]}, "requires vpn_healthy and qbit_egress"),
    ({"when": [{"signal": "qbit_no_network", "op": "==", "value": True}]}, "qbit_up_s >= 300"),
    ({"when": [{"signal": "qbit_no_network", "op": "==", "value": True},
               {"signal": "qbit_up_s", "op": ">=", "value": 60}]}, "qbit_up_s >= 300"),
])
def test_a_rule_without_its_guards_is_refused(change: dict[str, Any], says: str) -> None:
    assert any(says in e for e in helper.rule_errors([_rule(**change)]))


def test_the_shipped_rules_pass_and_the_orphaned_one_needs_only_a_healthy_vpn() -> None:
    assert helper.rule_errors(RULES) == [] and [r["name"] for r in QBIT_RULES] == NAMES
    orphaned = next(r for r in QBIT_RULES if r["name"] == "downloads-orphaned")
    assert orphaned["requires"] == ["vpn_healthy"]
    assert helper.rule_errors([{**orphaned, "requires": []}])


# ----------------------------------------------------------------------------------------------- the app's side
def test_the_app_writes_what_the_helper_reads(tmp_path: Path) -> None:
    """Two fields of qBittorrent's transfer info, and nothing else (no torrent, no address), 0600 beside the database;
    the helper reads them back."""
    info = {"dht_nodes": 0, "connection_status": "firewalled", "dl_info_speed": 0, "external_ip": "203.0.113.9"}
    data = healthnotes.render_network(info, 1_800_000_000)
    assert len(data) == healthnotes.NETWORK_BYTES
    assert json.loads(data) == {"version": 1, "at": 1_800_000_000, "dht": 0, "conn": "firewalled"}
    unknown = json.loads(healthnotes.render_network(None, 1_800_000_000))
    assert unknown["dht"] is None and unknown["conn"] is None
    healthnotes.write_network(tmp_path / "data", info, now=_at("2026-11-22 10:00"))
    path = tmp_path / "data" / helper.QBIT_NETWORK_FILE
    assert path.stat().st_mode & 0o777 == 0o600 and healthnotes.NETWORK_FILE == helper.QBIT_NETWORK_FILE
    clock = Clock(_at("2026-11-22 10:01"))
    assert _host(tmp_path, QbitHost(tmp_path, clock, "2026-11-18T23:18:20Z"), clock).qbit_network() == \
        {"dht": 0, "conn": "firewalled"}


def test_health_shows_the_helpers_restart_as_restart_downloads() -> None:
    assert hosthealth._shown({"action": "restart-stuck-downloads"}) == "restart-downloads"
    assert hosthealth._shown({"action": "restart-app"}) == "restart-app"


# ----------------------------------------------------------------------------------------------- #541 review
def test_only_version_1_of_the_network_file_is_trusted(tmp_path: Path) -> None:
    """#541 review 1: a later format is not guessed at."""
    clock = Clock(_at("2026-11-22 10:00"))
    host = _host(tmp_path, QbitHost(tmp_path, clock, "2026-11-18T23:18:20Z"), clock)
    path = tmp_path / "data" / helper.QBIT_NETWORK_FILE
    for version in (2, None, "1", True):
        path.write_text(json.dumps({"version": version, "at": clock.now, "dht": 0, "conn": "firewalled"}))
        assert host.qbit_network() is None, version


def _within(seconds: float, call: Any) -> Any:
    """#541 r2 nit: ``call()``'s answer, or a test failure (not a hung run) if it takes longer than ``seconds``."""
    out: list[Any] = []
    worker = threading.Thread(target=lambda: out.append(call()), daemon=True)
    worker.start()
    worker.join(seconds)
    assert not worker.is_alive() and out, f"still reading after {seconds} s"
    return out[0]


def test_a_fifo_a_link_or_a_huge_file_reads_as_unknown_without_hanging(tmp_path: Path) -> None:
    """#541 review 2: the app's container writes that folder. A FIFO (nobody writing) or a link to /dev/zero must not
    hang a run that holds the state lock; only a regular file, at most 1024 bytes, never through a link."""
    clock = Clock(_at("2026-11-22 10:00"))
    host = _host(tmp_path, QbitHost(tmp_path, clock, "2026-11-18T23:18:20Z"), clock)
    path = tmp_path / "data" / helper.QBIT_NETWORK_FILE
    os.mkfifo(path)
    assert _within(5, host.qbit_network) is None
    path.unlink()
    real = tmp_path / "real.json"
    real.write_text(json.dumps({"version": 1, "at": clock.now, "dht": 0, "conn": "firewalled"}))
    path.symlink_to(real)
    assert host.qbit_network() is None  # even a good file, through a link
    path.unlink()
    path.symlink_to("/dev/zero")
    assert _within(5, host.qbit_network) is None
    path.unlink()
    path.write_text(json.dumps({"version": 1, "at": clock.now, "dht": 0, "conn": "x" * 2000}))
    assert host.qbit_network() is None  # cut at 1024 bytes: not JSON


@pytest.mark.parametrize("why", ["no database named", "no fresh file"])
def test_without_the_apps_file_the_helper_leaves_the_timer_running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                   why: str) -> None:
    """#541 review 3: install.sh writes CLEARSTREAM_HELPER_APP_DB empty. Then the helper can never see qBittorrent's
    network, so it must not take over: no helper-owns, and the timer keeps acting."""
    clock = Clock(_at("2026-11-22 10:00"))
    runner = QbitHost(tmp_path, clock, "2026-11-18T23:18:20Z")
    runner.wedged = True
    if why == "no database named":
        monkeypatch.setattr(helper, "APP_DB", "")
        runner.write_network()
    else:
        runner.write_network()
        clock.tick(helper.QBIT_NETWORK_FRESH + 1)
    host = _host(tmp_path, runner, clock)
    helper.watchdog(host, QBIT_RULES)
    assert not (tmp_path / "qbit-watchdog/helper-owns").exists()
    done = _run_timer(tmp_path)
    assert "standing aside" not in done.stdout


def test_the_handback_leaves_the_timer_no_stale_state(tmp_path: Path) -> None:
    """#541 review 4: while it stands aside the timer resets its bad count (a leftover 2 would restart on one bad
    reading after a handback, and Health reads it), and the helper's restart lands in the timer's last-restart and
    24 h list, so its cool-down and daily cap hold after the handback."""
    folder = tmp_path / "qbit-watchdog"
    folder.mkdir()
    (folder / "bad").write_text("2\n")
    (folder / "helper-owns").write_text("1\n")
    assert "standing aside" in _run_timer(tmp_path).stdout
    assert (folder / "bad").read_text().strip() == "0"
    _, restarted = _replay(tmp_path, "2026-11-22 10:00", "2026-11-22 10:20", [], ["2026-11-22 10:05"])
    assert restarted == ["11-22 10:07"]
    assert (folder / "last-restart").read_text().strip() == str(int(_at("2026-11-22 10:07")))
    assert (folder / "restarts").read_text().split() == [str(int(_at("2026-11-22 10:07")))]


def test_health_shows_a_helper_restart_once(tmp_path: Path) -> None:
    """#541 r2 Minor 1: the helper's restart writes the timer's last-restart; Health showed it as a second, timer
    restart. One event now; a timer restart (no helper event near it) still shows."""
    runner, restarted = _replay(tmp_path, "2026-11-22 10:00", "2026-11-22 10:20", [], ["2026-11-22 10:05"])
    assert restarted == ["11-22 10:07"]
    clock = Clock(_at("2026-11-22 10:21"))
    runner.clock = clock
    events = _host(tmp_path, runner, clock)._measure(clock.monotonic())["events"]
    assert [e["action"] for e in events if "restart" in e["action"] and "download" in e["action"]] \
        == [helper.QBIT_ACTION]
    (tmp_path / "qbit-watchdog/last-restart").write_text(f"{int(_at('2026-11-22 10:15'))}\n")  # the timer's own
    events = _host(tmp_path, runner, clock)._measure(clock.monotonic())["events"]
    assert sorted(e["action"] for e in events if "download" in e["action"]) == ["restart-downloads", helper.QBIT_ACTION]


@pytest.mark.parametrize("network", ["wedged", "fine", "no file", "no reading"])
def test_while_the_helper_owns_the_job_downloads_broken_is_its_own_reading(tmp_path: Path, network: str) -> None:
    """#541 r2 Minor 2: the timer stands aside and writes bad=0, so the Restart downloads press said "looks fine"
    during a wedge. With helper-owns fresh, the helper reads qBittorrent's network itself."""
    clock = Clock(_at("2026-11-22 10:00"))
    runner = QbitHost(tmp_path, clock, "2026-11-18T23:18:20Z")
    runner.wedged = network in ("wedged", "no reading")
    runner.app_reads = network != "no reading"  # #545 review Minor 4: qBittorrent didn't answer the app: dht/conn null
    if network != "no file":
        runner.write_network()
    host = _host(tmp_path, runner, clock)
    folder = tmp_path / "qbit-watchdog"
    folder.mkdir(exist_ok=True)
    (folder / "bad").write_text("0\n")
    (folder / "helper-owns").write_text("1\n")
    os.utime(folder / "helper-owns", (clock.now, clock.now))
    if network in ("no file", "no reading"):
        with pytest.raises(helper.CantTell):
            host.downloads_broken()
    elif network == "wedged":
        assert "no network" in (host.downloads_broken() or "")
    else:
        assert host.downloads_broken() is None


def test_the_daily_cap_counts_the_timers_restarts(tmp_path: Path) -> None:
    """#541 r2 nit: 6 restarts by the timer in the last 24 h (its list), then the helper takes over during a wedge:
    the cap holds across runners, so no seventh restart."""
    folder = tmp_path / "qbit-watchdog"
    folder.mkdir()
    base = int(_at("2026-11-22 10:00"))
    cap = helper.ACTION_PER_DAY[helper.QBIT_ACTION]
    (folder / "restarts").write_text("".join(f"{base - 3600 * (i + 2)}\n" for i in range(cap)))
    _, restarted = _replay(tmp_path, "2026-11-22 10:00", "2026-11-22 10:30", [], ["2026-11-22 10:05"])
    assert restarted == []


def test_a_stale_network_file_is_cant_tell_never_wedged(tmp_path: Path) -> None:
    """The lead (#541): the app stopped writing (or its disk is full) right after a wedged reading. The helper must
    read that as unknown: no restart however long it lasts, and the Restart downloads press can't tell."""
    clock = Clock(_at("2026-11-22 10:00"))
    runner = QbitHost(tmp_path, clock, "2026-11-18T23:18:20Z")
    runner.wedged = True
    runner.write_network()  # the last thing the app wrote: 0 DHT nodes, firewalled
    host = _host(tmp_path, runner, clock)
    clock.tick(helper.QBIT_NETWORK_FRESH + 1)
    for _ in range(60):  # an hour of minute runs, the file never rewritten
        helper.watchdog(host, QBIT_RULES)
        clock.tick(60)
    assert runner.restarts() == []
    folder = tmp_path / "qbit-watchdog"
    folder.mkdir(exist_ok=True)
    (folder / "helper-owns").write_text("1\n")
    os.utime(folder / "helper-owns", (clock.now, clock.now))
    with pytest.raises(helper.CantTell):
        host.downloads_broken()


def test_the_app_writes_the_network_file_atomically_or_not_at_all(tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """The lead (#541): never a half-written file. When the temp file can't be written (a full disk), the old file is
    left exactly as it was (it then goes stale), unlike health-notes.json's in-place fallback."""
    healthnotes.write_network(tmp_path, {"dht_nodes": 145, "connection_status": "connected"}, now=1000)
    before = (tmp_path / healthnotes.NETWORK_FILE).read_bytes()
    real_open = os.open

    def full(path: Any, flags: int, *a: Any) -> int:
        if str(path).endswith(".part"):
            raise OSError(28, "No space left on device")
        return real_open(path, flags, *a)

    monkeypatch.setattr(healthnotes.os, "open", full)
    with pytest.raises(OSError):
        healthnotes.write_network(tmp_path, {"dht_nodes": 0, "connection_status": "firewalled"}, now=1060)
    assert (tmp_path / healthnotes.NETWORK_FILE).read_bytes() == before
