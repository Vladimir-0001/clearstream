"""Day 37: the VPN tunnel-storm alert (SELF-HEALING.md "Still open" 2; the inventory's row 1). Alert-only: the
helper counts Gluetun's new tunnels from the host's /proc and never runs a command in or on Gluetun.

Each test fails before this change (there was no tunnel signal, rule or row). The replays use docs/VPN-HEALTH.md's
Gluetun restart times (UTC), sampled a minute apart as the watchdog timer does.
"""

from __future__ import annotations

import calendar
import time
from pathlib import Path
from typing import Any

import pytest

from tests.test_d30_host_helper import HELPER_PATH, Clock, FakeRunner, helper

RULES = helper.load_rules(HELPER_PATH.with_name("rules.json"))
STARTED = "2026-11-18T23:18:00.000000000Z"


def _at(text: str) -> float:
    return float(calendar.timegm(time.strptime(text, "%Y-%m-%d %H:%M")))


class GluetunHost(FakeRunner):
    """Gluetun's PID and start from `docker inspect`; its network namespace as /proc files under ``proc``."""

    def __init__(self, proc: Path) -> None:
        super().__init__()
        self.proc, self.pid, self.started = proc, 4242, STARTED
        self.comm = "gluetun-entrypo"
        self.inspect_rc = 0
        self.raw: str | None = None  # inspect's output as given, instead of "PID|STARTED"
        self.tunnel(2072)

    def tunnel(self, ifindex: int | None) -> None:
        net = self.proc / str(self.pid) / "net"
        net.mkdir(parents=True, exist_ok=True)
        (self.proc / str(self.pid) / "comm").write_text(f"{self.comm}\n")
        lines = "Idx\tDevice    : Count Querier\tGroup    Users Timer\tReporter\n1\tlo        :     1      V3\n"
        if ifindex is not None:
            lines += f"{ifindex}\ttun0      :     1      V3\n\t\t\t\t010000E0     1 0:00000000\t\t0\n"
        (net / "igmp").write_text(lines)

    def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
        if argv[:3] == ["docker", "inspect", "--format"] and argv[3].startswith("{{.State.Pid}}"):
            self.calls.append(list(argv))
            if self.raw is not None:
                return 0, self.raw
            return self.inspect_rc, f"{self.pid}|{self.started}\n" if self.inspect_rc == 0 else "Error\n"
        return super().run(argv, timeout)


@pytest.fixture
def gluetun(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GluetunHost:
    monkeypatch.setattr(helper, "PROC", tmp_path / "proc", raising=False)  # raising: so it fails before on behaviour
    monkeypatch.setattr(helper, "QBIT_WATCHDOG_STATE", tmp_path / "qbit-watchdog")
    return GluetunHost(tmp_path / "proc")


def _host(tmp_path: Path, runner: Any, clock: Clock) -> Any:
    return helper.Host(runner, helper.Store(tmp_path / "state"), clock=clock.wall, monotonic=clock.monotonic)


def _replay(tmp_path: Path, gluetun: GluetunHost, start: str, end: str, reconnects: list[str],
            recreates: tuple[str, ...] = ()) -> list[str]:
    """The vpn-storm rule each minute from ``start`` to ``end``; a new tun0 at each reconnect, and a new Gluetun start
    (and tun0) at each recreate. Returns the minutes it alerted."""
    clock = Clock(_at(start))
    host = _host(tmp_path, gluetun, clock)
    rule = [r for r in RULES if r["name"] == "vpn-storm"]
    due = sorted([(_at(r), False) for r in reconnects] + [(_at(r), True) for r in recreates])
    ifindex, alerted = 2072, []
    while clock.now <= _at(end):
        while due and due[0][0] <= clock.now:
            if due.pop(0)[1]:
                gluetun.started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock.now))
            ifindex += 1
            gluetun.tunnel(ifindex)
        if helper.watchdog(host, rule)["vpn-storm"] == "acted":
            alerted.append(time.strftime("%m-%d %H:%M", time.gmtime(clock.now)))
        clock.tick(60)
    return alerted


def test_the_11_21_storm_alerts_once_and_touches_nothing(tmp_path: Path, gluetun: GluetunHost) -> None:
    """4 reconnects in 44 min (15:04, 15:13, 15:32, 15:48): one alert, at the fourth."""
    alerted = _replay(tmp_path, gluetun, "2026-11-21 14:30", "2026-11-21 18:00",
                      ["2026-11-21 15:04", "2026-11-21 15:13", "2026-11-21 15:32", "2026-11-21 15:48"])
    assert alerted == ["11-21 15:48"]
    assert [t for t, _ in gluetun.notes] == ["Clearstream: the VPN keeps reconnecting"]
    words = gluetun.notes[0][1]
    assert "On Wi-Fi, a wired connection usually fixes this" in words and "Gluetun" not in words and "tun0" not in words
    assert "If it keeps happening on a wired connection, the VPN service itself may be having trouble" in words  # 11-19
    assert gluetun.changes() == []  # alert-only
    assert [c for c in gluetun.calls if c[:2] == ["docker", "exec"] or ("clearstream-gluetun" in c
            and c[:3] != ["docker", "inspect", "--format"])] == []  # never in or on Gluetun (#528 m1)


def test_single_reconnects_and_two_an_hour_stay_quiet(tmp_path: Path, gluetun: GluetunHost) -> None:
    """11-20's reconnects were at most 2 in any hour (17:32 and 17:40; 22:42 → 00:29): the qBittorrent watchdog's
    job, not an alert."""
    alerted = _replay(tmp_path, gluetun, "2026-11-20 16:00", "2026-11-21 01:30",
                      ["2026-11-20 16:39", "2026-11-20 17:32", "2026-11-20 17:40", "2026-11-20 22:42",
                       "2026-11-20 23:22", "2026-11-21 00:08", "2026-11-21 00:29"])
    assert alerted == [] and gluetun.notes == []


def test_an_outage_of_restarts_alerts_once_per_cool_down(tmp_path: Path, gluetun: GluetunHost) -> None:
    """The 11-19 outage: a new tunnel every few minutes for hours. One alert, then quiet for the 6 h cool-down."""
    every_5 = [time.strftime("%Y-%m-%d %H:%M", time.gmtime(_at("2026-11-19 06:00") + 300 * i)) for i in range(96)]
    alerted = _replay(tmp_path, gluetun, "2026-11-19 05:50", "2026-11-19 14:00", every_5)
    assert alerted == ["11-19 06:15", "11-19 12:15"]


def test_deliberate_recreates_then_a_normal_run_stay_quiet(tmp_path: Path, gluetun: GluetunHost) -> None:
    """The lead (#531 review 3): a deploy recreates Gluetun 4 times in 20 minutes (each a new start, with 2 reconnects
    of its own before the last), then a normal run with one reconnect an hour: no alert. A real storm after it still
    alerts: the count is of tunnels within one container start."""
    alerted = _replay(tmp_path, gluetun, "2026-12-01 09:50", "2026-12-01 13:00",
                      ["2026-12-01 10:03", "2026-12-01 10:12", "2026-12-01 11:00", "2026-12-01 12:00"],
                      recreates=("2026-12-01 10:00", "2026-12-01 10:05", "2026-12-01 10:10", "2026-12-01 10:15"))
    assert alerted == [] and gluetun.notes == []
    assert _replay(tmp_path, gluetun, "2026-12-01 13:01", "2026-12-01 14:00",
                   ["2026-12-01 13:10", "2026-12-01 13:20", "2026-12-01 13:30", "2026-12-01 13:40"]) == \
        ["12-01 13:40"]


def test_what_counts_as_a_new_tunnel(tmp_path: Path, gluetun: GluetunHost) -> None:
    clock = Clock(_at("2026-12-01 10:00"))
    host = _host(tmp_path, gluetun, clock)
    assert host.vpn_tunnel()["changes_1h"] == 0  # the first tunnel seen is no change
    clock.tick(60)
    gluetun.tunnel(None)  # reconnecting: no tun0
    assert host.vpn_tunnel() == {"state": "down", "at": clock.now, "changes_1h": 0, "last_change": None}
    clock.tick(60)
    gluetun.tunnel(2072)  # the same tunnel back: no change
    assert host.vpn_tunnel()["changes_1h"] == 0
    clock.tick(60)
    gluetun.started = "2026-12-01T10:03:00Z"  # Gluetun recreated (a deploy, a Switch): a new start is no change
    assert host.vpn_tunnel()["changes_1h"] == 0  # (the lead, #531 review 3)
    clock.tick(60)
    gluetun.tunnel(2073)  # a new tunnel within that start counts
    assert host.vpn_tunnel()["changes_1h"] == 1
    clock.tick(60)
    gluetun.tunnel(2072)  # the index can repeat: a different tunnel than the last counts
    assert host.vpn_tunnel()["changes_1h"] == 2
    clock.tick(3600)
    assert host.vpn_tunnel()["changes_1h"] == 0  # an hour on
    assert host.store.read("vpn-tunnel.json")["changes"] == [clock.now - 3660, clock.now - 3600]  # times only


def test_it_says_it_cant_tell_rather_than_guess(tmp_path: Path, gluetun: GluetunHost) -> None:
    clock = Clock()
    host = _host(tmp_path, gluetun, clock)
    gluetun.comm = "dockerd"  # a PID from another PID namespace (the soak's Docker-in-Docker): not Gluetun's
    gluetun.tunnel(2072)
    assert host.vpn_tunnel()["changes_1h"] is None
    gluetun.inspect_rc = 1  # no Gluetun container (no VPN set up) or Docker didn't answer
    assert host.vpn_tunnel()["changes_1h"] is None
    gluetun.inspect_rc, gluetun.pid = 0, 0  # Gluetun not running
    assert host.vpn_tunnel()["state"] == "down"
    rule = [r for r in RULES if r["name"] == "vpn-storm"]
    gluetun.inspect_rc = 1
    assert helper.watchdog(host, rule)["vpn-storm"] == "ok"  # missing counts as fine: an alert needs a reading


def test_the_snapshot_carries_the_watchdogs_last_reading_without_measuring(tmp_path: Path,
                                                                          gluetun: GluetunHost) -> None:
    clock = Clock()
    host = _host(tmp_path, gluetun, clock)
    assert host.snapshot(fresh=True)["vpn_tunnel"] is None  # the watchdog hasn't measured yet
    host.vpn_tunnel()
    gluetun.calls.clear()
    host._snapshot = None
    assert host.snapshot(fresh=True)["vpn_tunnel"]["state"] == "up"
    assert not [c for c in gluetun.calls if c[3:4] and c[3].startswith("{{.State.Pid}}")]
    clock.tick(700)
    host._snapshot = None
    assert host.snapshot(fresh=True)["vpn_tunnel"] is None  # stale: the watchdog isn't running


def test_the_health_page_has_a_calm_vpn_row_and_no_button() -> None:
    from app import hosthealth

    base = {"containers": {"clearstream-gluetun": {"status": "running", "health": "healthy"},
                           "clearstream-qbittorrent": {"status": "running", "health": "healthy"}},
            "disk": {"free": 60 * 1024**3, "total": 200 * 1024**3, "build_cache": 0}}

    def row(tun: Any, no_vpn: bool = False) -> Any:
        rows = {r["id"]: r for r in hosthealth.parts({**base, "vpn_tunnel": tun}, {"connection_status": "connected"},
                                                     None, [], 0, no_vpn=no_vpn)}
        return rows.get("vpn")

    steady = row({"state": "up", "changes_1h": 0, "last_change": None, "at": 1.0})
    assert steady["state"] == "ok" and steady["words"] == "Steady" and steady["fix"] is None
    assert row({"state": "up", "changes_1h": 2, "last_change": 5.0, "at": 1.0})["words"] == \
        "Steady (reconnected 2 times in the last hour)"
    storm = row({"state": "up", "changes_1h": 5, "last_change": 5.0, "at": 1.0})
    assert storm["state"] == "look" and storm["fix"] is None
    assert storm["words"] == ("It reconnected 5 times in the last hour, so downloads keep pausing. On Wi-Fi, a wired "
                              "connection usually fixes this. If it keeps happening on a wired connection, the VPN "
                              "service itself may be having trouble.")
    assert row({"state": "down", "changes_1h": 1, "last_change": 5.0, "at": 1.0}) is None  # Downloads says so
    assert row(None) is None and row({"state": None, "changes_1h": None}) is None
    assert row({"state": "up", "changes_1h": 0}, no_vpn=True) is None


def test_the_rule_is_alert_only_and_valid() -> None:
    rule = next(r for r in RULES if r["name"] == "vpn-storm")
    assert rule["action"] == "alert" and helper.rule_errors(RULES) == []
    assert rule["when"] == [{"signal": "vpn_tunnel_changes_1h", "op": ">", "value": 3}]


# --------------------------------------------------------------------------- #531 review follow-ups (merge desk)
def test_r531_a_dry_run_leaves_the_live_tunnel_file_alone(tmp_path: Path, gluetun: GluetunHost) -> None:
    """#531 review 4: ``watchdog --dry-run`` measures the tunnel into its throwaway copy, never the live file."""
    clock = Clock(_at("2026-12-01 10:00"))
    host = _host(tmp_path, gluetun, clock)
    host.vpn_tunnel()
    before = (tmp_path / "state" / "vpn-tunnel.json").read_bytes()
    clock.tick(60)
    said = []
    for i in range(5):  # a storm the dry run would alert on
        gluetun.tunnel(3000 + i)
        clock.tick(60)
        said.append(helper.watchdog(host, [r for r in RULES if r["name"] == "vpn-storm"], dry=True)["vpn-storm"])
    assert said == ["ok"] * 5  # each dry run starts from the live file: never more than 1 new tunnel in its copy
    assert (tmp_path / "state" / "vpn-tunnel.json").read_bytes() == before
    assert gluetun.notes == []


def test_r531_no_proc_folder_or_garbled_inspect_cant_tell(tmp_path: Path, gluetun: GluetunHost) -> None:
    """#531 review 4: Gluetun's PID with no /proc folder (it exited between the reads), and inspect output that
    isn't "PID|STARTED", read as can't tell, never as "down" or a new tunnel."""
    host = _host(tmp_path, gluetun, Clock())
    gluetun.pid = 9999  # no /proc/9999
    assert host._tunnel_generation() is None
    gluetun.pid = 4242
    for out in ("4242", "4242|", "x|2026-11-18T23:18:00Z", "-1|2026", "²|2026", "4242|a|b", ""):
        gluetun.raw = out
        assert host._tunnel_generation() is None, out
    gluetun.raw = None
    assert host._tunnel_generation() == f"{STARTED}#2072"


def test_r531_a_renamed_vpn_interface_is_read_by_its_name(tmp_path: Path, gluetun: GluetunHost,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """#531 review nit: Gluetun's VPN_INTERFACE renamed (helper.env says the same name) is read, not "down"."""
    net = gluetun.proc / str(gluetun.pid) / "net" / "igmp"
    net.write_text(net.read_text().replace("tun0      ", "wg7       "))
    host = _host(tmp_path, gluetun, Clock())
    assert host._tunnel_generation() == "down"  # tun0 isn't there
    monkeypatch.setattr(helper, "VPN_INTERFACE", "wg7", raising=False)
    assert host._tunnel_generation() == f"{STARTED}#2072"


def test_r531_a_ten_character_interface_name_is_read(tmp_path: Path, gluetun: GluetunHost,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """Desk nit: igmp pads names to 10 characters ("%-10s:"), so a 10-character name runs straight into the colon."""
    net = gluetun.proc / str(gluetun.pid) / "net" / "igmp"
    net.write_text(net.read_text().replace("tun0      :", "wireguard0:"))
    monkeypatch.setattr(helper, "VPN_INTERFACE", "wireguard0", raising=False)
    assert _host(tmp_path, gluetun, Clock())._tunnel_generation() == f"{STARTED}#2072"
    monkeypatch.setattr(helper, "VPN_INTERFACE", "wireguard", raising=False)  # a prefix of it is another interface
    assert _host(tmp_path, gluetun, Clock())._tunnel_generation() == "down"


@pytest.mark.parametrize(("raw", "name", "logged"), [
    (None, "tun0", False), ("", "tun0", False), (" wg7 ", "wg7", False), ("wireguard0", "wireguard0", False),
    ("tun 0", "tun0", True), ("tun0;rm", "tun0", True), ("a" * 16, "tun0", True), ("tün0", "tun0", True),
])
def test_r531_a_bad_interface_name_is_logged_not_silent(raw: str | None, name: str, logged: bool,
                                                        capsys: pytest.CaptureFixture[str]) -> None:
    """Desk nit: CLEARSTREAM_HELPER_VPN_INTERFACE is checked against the names Linux allows; a typo is logged."""
    assert helper.vpn_interface(raw) == name
    assert ("isn't an interface name" in capsys.readouterr().out) is logged
