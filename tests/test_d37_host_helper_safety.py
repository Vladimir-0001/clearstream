"""Day 37: the merge desk's review of deployment/host-helper at fbcebcbc against live production ("install after small
fixes"; docs/SELF-HEALING.md "Day 37: the desk's production review"). Each test fails on fbcebcbc and passes after.

The host is test_d30_host_helper's fake ``Runner`` (and test_d31_self_heal's disk fake): no test runs docker,
systemctl or a network call, and nothing here touches /dev/shm or a real image.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.test_d30_host_helper import (
    CONNECTOR_MODULE,
    HELPER_PATH,
    METRICS_DOWN,
    TOKEN,
    Clock,
    FakeRunner,
    ask,
    helper,
)
from tests.test_d31_self_heal import DiskRunner, _aged, _image, _made

RULES = helper.load_rules(HELPER_PATH.with_name("rules.json"))


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def runner() -> FakeRunner:
    return FakeRunner()


@pytest.fixture(autouse=True)
def _own_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "qbit-watchdog"
    folder.mkdir()
    monkeypatch.setattr(helper, "QBIT_WATCHDOG_STATE", folder)
    monkeypatch.delenv("CLEARSTREAM_HELPER_VPN_FIXES", raising=False)


@pytest.fixture
def host(tmp_path: Path, runner: FakeRunner, clock: Clock) -> Any:
    return helper.Host(runner, helper.Store(tmp_path / "state"), clock=clock.wall, monotonic=clock.monotonic)


# ----- M1: the VPN stack's Fix it is off unless the helper's unit turns it on (production never does)


def test_m1_restart_vpn_and_downloads_never_touch_gluetun_unless_turned_on(host: Any, runner: FakeRunner,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails before: a broken Gluetun and one press ran `docker restart clearstream-gluetun` on any install."""
    runner.sick("clearstream-gluetun")
    runner.sick("clearstream-qbittorrent")
    h = helper.Helper(host, TOKEN, background=False)
    for action in ("restart-vpn", "restart-downloads"):
        answer = ask(h, action)
        assert answer["ok"] is False and answer["error"] == "not_configured", action
        assert "turned off" in answer["words"]
        assert host.restart(action) == (False, "turned off on this server")  # whoever calls it
    assert runner.changes() == []
    assert [c for c in runner.calls if "clearstream-gluetun" in c and c[:2] != ["docker", "inspect"]] == []
    assert helper.Limits(host.store).refusal("restart-app", host.clock()) is None  # nothing spent
    assert host.snapshot(fresh=True)["fixes_off"] == ["restart-engine", "restart-downloads", "restart-vpn", "apply-vpn"]
    monkeypatch.setenv("CLEARSTREAM_HELPER_VPN_FIXES", "1")  # a stranger's install that turned them on
    assert ask(h, "restart-vpn")["ok"] is True
    assert runner.changes()[0] == ["docker", "restart", "--time", "20", "clearstream-gluetun"]
    assert host.snapshot(fresh=True)["fixes_off"] == []


def test_m1_the_health_page_offers_no_vpn_button_when_the_helper_has_them_off() -> None:
    """Fails before: the Downloads row offered "Restart" (restart-vpn) whatever the helper allowed."""
    from app import hosthealth

    snap = {"containers": {"clearstream-gluetun": {"status": "exited", "health": None},
                           "clearstream-qbittorrent": {"status": "running", "health": "healthy"},
                           "bitmagnet": {"status": "exited", "health": None},
                           "bitmagnet-postgres": {"status": "running", "health": None}},
            "disk": {"free": 60 * 1024**3, "total": 200 * 1024**3, "build_cache": 0},
            "fixes_off": ["restart-engine", "restart-downloads", "restart-vpn", "apply-vpn"]}
    rows = {r["id"]: r for r in hosthealth.parts(snap, {"connection_status": "connected"}, None, [], 0)}
    assert rows["downloads"]["state"] == "broken" and rows["downloads"]["fix"] is None
    assert rows["downloads"]["words"].endswith(" If it stays like this, restart the server computer. To let Clearstream"
                                               " restart it for you, run deployment/host-helper/install.sh"
                                               " --vpn-fixes=yes in Clearstream’s folder on the server.")
    assert "Restarting the VPN" not in rows["finding"]["words"]
    assert rows["app"]["fix"] == "restart-app"  # the rest as before
    on = {r["id"]: r for r in hosthealth.parts({**snap, "fixes_off": []}, {"connection_status": "connected"}, None,
                                                [], 0)}
    assert on["downloads"]["fix"] == "restart-vpn"


# ----- M3: access-status never execs into gluetun where no Compose file is named (production)


class VpnRunner(FakeRunner):
    def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
        if argv[:3] == ["docker", "inspect", "--format"] and argv[-1] == "clearstream-gluetun" \
                and argv[3].startswith("STATE="):
            self.calls.append(list(argv))
            return 0, ("STATE=running|0\nCREATED=2026-12-02T11:41:45Z\nVPN_SERVICE_PROVIDER=your-provider\n"
                       "VPN_TYPE=wireguard\n")
        if argv[:2] == ["docker", "exec"]:
            self.calls.append(list(argv))
            return 0, "0123456789abcdef\n"
        return super().run(argv, timeout)


def test_m3_access_status_never_execs_into_gluetun_without_a_compose_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails before: every access-status (each Connectors view) ran `docker exec clearstream-gluetun sh -c ...`."""
    spec = importlib.util.spec_from_file_location("connector_actions_d37",
                                                  HELPER_PATH.with_name("connector_actions.py"))
    assert spec and spec.loader
    connectors = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(connectors)
    vpn = VpnRunner()
    snap = connectors.read("access-status", vpn, compose_file="")
    assert snap["live_vpn"] == {"provider": "your-provider", "type": "wireguard", "forwarding": False}  # still described
    assert snap["live_key_hash"] == ""
    assert [c for c in vpn.calls if c[:3] == ["docker", "exec", "clearstream-gluetun"]] == []
    connectors._key_cache.clear()
    monkeypatch.setenv("CLEARSTREAM_HELPER_VPN_FIXES", "1")  # round 2 m1: the switch is needed as well
    with_compose = connectors.read("access-status", vpn, compose_file="/srv/clearstream/docker-compose.yml")
    assert with_compose["live_key_hash"] == "0123456789abcdef"  # where the connectors act, as before


# ----- M2: Clean up removes exact entries re-checked the moment before, and never an image a container uses


@pytest.fixture
def disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock) -> Any:
    shm = tmp_path / "shm"
    (shm / "clearstream-sbx-1000").mkdir(parents=True)
    monkeypatch.setattr(helper, "SHM", shm)
    monkeypatch.setattr(helper, "SBX_ROOT", shm / "clearstream-sbx-1000")
    monkeypatch.setattr(helper, "KEEP_IMAGES", tmp_path / "keep-images.txt")
    monkeypatch.setattr(helper, "KEEP_DIR", tmp_path / "keep-images.d")
    r = DiskRunner()
    h = helper.Host(r, helper.Store(tmp_path / "state"), clock=clock.wall, monotonic=clock.monotonic)
    monkeypatch.setattr(h, "_busy_paths", lambda: [])
    return shm, r, h


def test_m2_the_helper_never_lists_dev_shm_by_glob() -> None:
    """Fails before: SHM.glob("*pytest*.txt") and friends chose what to remove."""
    source = HELPER_PATH.read_text()
    assert ".glob(" not in source and "fnmatch" not in source


def test_m2_an_entry_swapped_after_the_plan_is_left_alone(disk: Any, clock: Clock, monkeypatch: pytest.MonkeyPatch,
                                                          tmp_path: Path) -> None:
    """Fails before: the press re-checked only the age, so a different folder put at the planned path (as stale)
    went too. Now the press removes only the same device and inode it planned."""
    shm, _, host = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    _aged(gate, 3, clock)
    plan = host._stale_plan
    planned = plan()
    assert [p.name for p, *_ in planned] == ["clearstream-promises-20261201T010101"]

    def swapped() -> Any:
        gate.rename(gate.with_name("moved-aside"))  # kept, so its inode can't be reused by the new folder
        _made(gate)  # someone's new gate folder at the same name
        (gate / "theirs.txt").write_text("mine")
        _aged(gate, 3, clock)
        return planned

    monkeypatch.setattr(host, "_stale_plan", swapped)
    host.clean_up()
    assert (gate / "theirs.txt").exists()


def test_m2_a_file_where_a_gate_folder_is_expected_is_not_cleaned(disk: Any, clock: Clock) -> None:
    """Fails before: a regular file named like a gate folder was planned and removed."""
    shm, _, host = disk
    odd = _made(shm / "clearstream-promises-notes", folder=False)
    _aged(odd, 5, clock)
    assert host._stale_folders() == []


def test_m2_an_image_a_container_uses_is_never_planned_whatever_df_says(disk: Any, clock: Clock) -> None:
    """Fails before: only `docker system df -v`'s Containers count was read; a 0 there planned production's image."""
    _, r, host = disk
    r.images = [_image("prod-older", "1", 20, clock), _image("team-old", "2", 20, clock)]
    r.container_images = {"c" * 64: "sha256:" + "1" * 64}  # a stopped container still on it
    assert {tuple(t) for t, _ in host._stale_images()} == {("clearstream-nas:team-old",)}


def test_m2_a_tag_moved_or_an_image_put_to_use_after_the_plan_is_kept(disk: Any, clock: Clock,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails before: the press ran `docker rmi TAG` for every planned tag without looking again."""
    _, r, host = disk
    r.images = [_image("team-old", "2", 20, clock), _image("moved", "3", 20, clock)]
    r.retag = {"clearstream-nas:moved": "sha256:" + "9" * 64}  # retagged onto a new image since the plan
    real = host._stale_images_by_id
    first = real()

    def started_meanwhile() -> Any:
        r.container_images = {"d" * 64: "sha256:" + "2" * 64}  # a container started on team-old meanwhile
        return real()

    calls = iter([first])
    monkeypatch.setattr(host, "_stale_images_by_id", lambda: next(calls, None) or started_meanwhile())
    host.clean_up()
    assert [c for c in r.calls if c[:2] == ["docker", "rmi"]] == []


# ----- caps


def test_the_hourly_cap_counts_every_action_prunes_and_clean_ups_too(host: Any, runner: FakeRunner,
                                                                     clock: Clock) -> None:
    """Fails before: prune-build-cache and clean-up skipped the 6-an-hour cap (only restarts counted)."""
    h = helper.Helper(host, TOKEN, background=False)
    for i in range(helper.RESTARTS_PER_HOUR):
        assert ask(h, ("prune-build-cache", "restart-app")[i % 2])["ok"] is True, i
        clock.tick(helper.ACTION_COOLDOWN + 1)
    answer = ask(h, "prune-build-cache")
    assert answer["error"] == "limited" and "lead" not in answer["words"]
    clock.tick(3600)
    assert ask(h, "prune-build-cache")["ok"] is True


def test_a_cloudflare_outage_all_day_restarts_the_tunnel_at_most_6_times(host: Any, runner: FakeRunner,
                                                                        clock: Clock) -> None:
    """Fails before: with the internet up and 0 connections all day, outside-access restarted ~48 times."""
    runner.metrics = METRICS_DOWN
    rules = [r for r in RULES if r["name"] == "outside-access"]
    for _ in range(24 * 60):
        helper.watchdog(host, rules)
        clock.tick(60)
    restarts = [c for c in runner.changes() if c[:3] == ["systemctl", "--user", "restart"]]
    assert len(restarts) == helper.ACTION_PER_DAY["restart-outside-access"] == 6
    stopped = [t for t, text in runner.notes if "until tomorrow" in text]
    assert len(stopped) == 1
    for _ in range(90):  # a day after the first restarts, slots come back one by one
        helper.watchdog(host, rules)
        clock.tick(60)
    assert len([c for c in runner.changes() if c[:3] == ["systemctl", "--user", "restart"]]) > 6


# ----- the watchdog's dry run


def test_dry_run_says_what_it_would_do_and_does_nothing(host: Any, runner: FakeRunner, clock: Clock) -> None:
    """Fails before: there was no dry run (`watchdog --dry-run` was a usage error)."""
    runner.metrics = METRICS_DOWN
    rules = [r for r in RULES if r["name"] in ("outside-access", "docker-disk")]
    for _ in range(2):
        helper.watchdog(host, rules)
        clock.tick(80)
    saved = host.store.read("watchdog.json")
    runner.calls.clear()
    out = helper.watchdog(host, rules, dry=True)
    assert out == {"outside-access": "would:restart-outside-access", "docker-disk": "ok"}
    assert runner.changes() == [] and runner.notes == []
    assert host.store.read("watchdog.json") == saved and host.store.events() == []
    assert helper.watchdog(host, rules)["outside-access"] == "acted"  # the real run, from the same state


def test_dry_run_from_the_command_line_prints_one_json_line_per_rule(tmp_path: Path) -> None:
    env = {**os.environ, "HOME": str(tmp_path), "CLEARSTREAM_HELPER_STATE": str(tmp_path / "state"),
           "PATH": str(tmp_path / "bin")}
    (tmp_path / "bin").mkdir()
    for tool in ("docker", "systemctl", "tailscale"):  # every command fails: nothing can act, the rules still run
        (tmp_path / "bin" / tool).write_text("#!/bin/sh\nexit 1\n")
        (tmp_path / "bin" / tool).chmod(0o755)
    done = subprocess.run([sys.executable, "-I", str(HELPER_PATH), "watchdog", "--dry-run"], env=env,  # noqa: S603 - the helper itself, no shell
                          capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stderr
    lines = [json.loads(line) for line in done.stdout.splitlines()]
    assert {line["rule"] for line in lines} == {r["name"] for r in RULES}
    assert all(isinstance(line["would_act"], bool) for line in lines)
    assert not (tmp_path / "state" / "watchdog.json").exists()


# ----- uninstall keeps the person's files


def test_uninstall_keeps_the_persons_config_files(tmp_path: Path) -> None:
    """Fails before: `rm -rf ~/.config/clearstream/host-helper` took doors.env and keep-images.txt with it."""
    conf = tmp_path / ".config/clearstream/host-helper"
    conf.mkdir(parents=True)
    for name in ("clearstream_helper.py", "rules.json", "connector_actions.py"):
        (conf / name).write_text("installed")
    for name in ("doors.env", "keep-images.txt", "helper.env"):
        (conf / name).write_text("the person's")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "systemctl").write_text("#!/bin/sh\nexit 0\n")
    (tmp_path / "bin" / "systemctl").chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path), "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin"}
    for args in ([], ["--purge"]):
        done = subprocess.run(["bash", str(HELPER_PATH.with_name("uninstall.sh")), *args], env=env,  # noqa: S603, S607
                              capture_output=True, text=True, timeout=60, check=False)
        assert done.returncode == 0, done.stderr
        assert sorted(p.name for p in conf.iterdir()) == ["doors.env", "helper.env", "keep-images.txt"]
    assert "kept your settings" in done.stdout


# ----- the engine, like qBittorrent, starts once its drive and the VPN are back


class EngineRunner(FakeRunner):
    def __init__(self) -> None:
        super().__init__()
        self.inspect = self.inspect.replace("Error: No such object: clearstream-engine\n",
                                            "/clearstream-engine|exited||0001-01-01T00:00:00Z\n")
        self.error = "cannot join network namespace of a non running container: 1234"

    def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
        if argv[:2] == ["docker", "inspect"] and argv[3].startswith("{{.State.Status}}") \
                and argv[4] == "clearstream-engine":
            self.calls.append(list(argv))
            return 0, f"exited\n{json.dumps(self.error)}\n[]\n[]\n"
        return super().run(argv, timeout)


def test_the_engine_left_exited_by_a_reboot_starts_once_the_vpn_is_healthy(tmp_path: Path, clock: Clock) -> None:
    """Fails before: STARTABLE was the app and qBittorrent only, and no rule watched the engine (production's engine
    binds the media drive and lives in Gluetun's network, so it stays Exited exactly as qBittorrent does)."""
    eng = EngineRunner()
    host = helper.Host(eng, helper.Store(tmp_path / "state"), clock=clock.wall, monotonic=clock.monotonic)
    rules = [next(r for r in RULES if r["name"] == "start-engine-after-drive")]
    eng.sick("clearstream-gluetun")  # the VPN not healthy yet: wait
    assert helper.watchdog(host, rules)["start-engine-after-drive"] == "counting"
    clock.tick(70)
    assert helper.watchdog(host, rules)["start-engine-after-drive"] == "waiting:vpn_healthy"
    assert [c for c in eng.calls if c[:2] == ["docker", "start"]] == []
    eng.inspect = eng.inspect.replace("/clearstream-gluetun|running|unhealthy|", "/clearstream-gluetun|running|healthy|")
    clock.tick(60)
    assert helper.watchdog(host, rules)["start-engine-after-drive"] == "acted"
    assert [c for c in eng.calls if c[:2] == ["docker", "start"]] == [["docker", "start", "clearstream-engine"]]
    bad = {**rules[0], "requires": []}
    assert any("vpn_healthy" in e for e in helper.rule_errors([bad]))


# ----- #528 round 2 (the desk's notes 3200e8b3 on e34793af). Each test fails on e34793af and passes after.


def test_r2_ma_restart_engine_is_a_vpn_stack_fix_too(host: Any, runner: FakeRunner,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails before: restart-engine ran `docker restart clearstream-engine`, a container in Gluetun's network,
    with the VPN fixes off."""
    runner.sick("clearstream-engine")
    h = helper.Helper(host, TOKEN, background=False)
    answer = ask(h, "restart-engine")
    assert answer["ok"] is False and answer["error"] == "not_configured"
    assert host.restart("restart-engine") == (False, "turned off on this server")
    assert runner.changes() == []
    assert "restart-engine" in host.snapshot(fresh=True)["fixes_off"]
    monkeypatch.setenv("CLEARSTREAM_HELPER_VPN_FIXES", "1")
    assert ask(h, "restart-engine")["ok"] is True
    assert runner.changes()[0] == ["docker", "restart", "--time", "20", "clearstream-engine"]


def test_r2_ma_every_restart_of_gluetun_or_its_network_is_behind_the_switch() -> None:
    """Fails before: VPN_STACK_FIXES was a hand list (restart-vpn, restart-downloads) that left restart-engine out."""
    targets = getattr(helper, "ACTION_TARGET", {})
    assert set(targets) == {a for a in helper.ACTIONS if a.startswith("restart-") and a != "restart-outside-access"}
    inside = {a for a, c in targets.items() if c == helper.GLUETUN or c in helper.IN_VPN_NETNS}
    assert inside == {"restart-engine", "restart-downloads", "restart-vpn"}
    assert inside <= set(helper.VPN_STACK_FIXES) and "apply-vpn" in helper.fixes_off()
    assert set(helper.IN_VPN_NETNS) == {"clearstream-qbittorrent", "clearstream-engine", "bitmagnet"}
    assert not hasattr(helper, "VPN_GROUP")  # one list for "in Gluetun's network"


def test_r2_ma_the_fast_starts_row_offers_no_button_when_fixes_are_off() -> None:
    """Fails before: the Fast starts row offered restart-engine whatever the helper allowed."""
    from app import hosthealth

    snap = {"containers": {"clearstream-gluetun": {"status": "running", "health": "healthy"},
                           "clearstream-qbittorrent": {"status": "running", "health": "healthy"},
                           "clearstream-engine": {"status": "running", "health": None}},
            "disk": {"free": 60 * 1024**3, "total": 200 * 1024**3, "build_cache": 0},
            "fixes_off": ["restart-engine", "restart-downloads", "restart-vpn", "apply-vpn"]}
    rows = {r["id"]: r for r in hosthealth.parts(snap, {"connection_status": "connected"}, {"vpn": "up"}, [], 0)}
    assert rows["engine"]["fix"] is None
    assert rows["engine"]["words"] == "Working"  # a Working row only loses its button
    on = {r["id"]: r for r in hosthealth.parts({**snap, "fixes_off": []}, {"connection_status": "connected"},
                                                {"vpn": "up"}, [], 0)}
    assert on["engine"]["fix"] == "restart-engine"


def test_r2_mb_the_dry_run_saves_nothing_and_fetches_nothing(tmp_path: Path, clock: Clock,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails before: the dry run's door probe fetched the first MB through both doors and wrote probe.json,
    requests.json and disk.json into the live state folder."""
    from tests.test_d31_self_heal import DoorRunner

    monkeypatch.setattr(helper, "PUBLIC_URL", "https://public.example")
    monkeypatch.setattr(helper, "TAILNET_URL", "https://tailnet.example:8451")
    doors = DoorRunner()
    state = tmp_path / "state"
    host = helper.Host(doors, helper.Store(state), clock=clock.wall, monotonic=clock.monotonic)
    rules = [r for r in RULES if r["name"] in ("outside-access-slow", "docker-disk", "outside-access")]
    helper.watchdog(host, rules)  # a real run: probe.json and the rest saved
    assert doors.probed  # the real run did probe
    clock.tick(helper.PROBE_EVERY + 60)  # the next run would probe again
    before = {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()}
    doors.probed.clear()
    doors.calls.clear()
    out = helper.watchdog(host, rules, dry=True)
    assert set(out) == {r["name"] for r in rules}
    assert doors.probed == []  # no FIRST_MB request
    assert {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()} == before  # byte-identical
    assert doors.changes() == [] and doors.notes == []


def test_r2_m1_no_exec_into_gluetun_while_vpn_fixes_are_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails before: with a Compose file named, access-status ran `docker exec clearstream-gluetun` whatever the
    VPN fixes switch said."""
    spec = importlib.util.spec_from_file_location("connector_actions_d37_r2",
                                                  HELPER_PATH.with_name("connector_actions.py"))
    assert spec and spec.loader
    connectors = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(connectors)
    vpn = VpnRunner()
    snap = connectors.read("access-status", vpn, compose_file="/srv/clearstream/docker-compose.yml")
    assert snap["live_key_hash"] == ""
    assert connectors.live_key_hash(vpn, fresh=True) == ""
    assert [c for c in vpn.calls if c[:2] == ["docker", "exec"]] == []
    ok, why = connectors.perform("apply-vpn", vpn, compose_file="/srv/clearstream/docker-compose.yml",
                                 state_dir=Path("/nonexistent"))
    assert (ok, why) == (False, "turned off on this server")
    assert [c for c in vpn.calls if "--force-recreate" in c] == []
    monkeypatch.setenv("CLEARSTREAM_HELPER_VPN_FIXES", "1")
    connectors._key_cache.clear()
    assert connectors.live_key_hash(vpn, fresh=True) == "0123456789abcdef"


@pytest.fixture
def merged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """test_d30's connectors fixture: its fake connector_actions.py merged into a copy of ACTIONS."""
    monkeypatch.setattr(helper, "ACTIONS", dict(helper.ACTIONS))
    monkeypatch.setattr(helper, "CONNECTOR", {})
    monkeypatch.setattr(helper, "CONNECTOR_READ", {})
    path = tmp_path / "connector_actions.py"
    path.write_text(CONNECTOR_MODULE)
    return helper.load_connector_actions(path)


def test_r2_m1_the_helper_refuses_switch_while_vpn_fixes_are_off(merged: list[str], host: Any, runner: FakeRunner,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails before: with a Compose file named, apply-vpn (compose up --force-recreate gluetun qbittorrent) ran
    whatever the VPN fixes switch said."""
    monkeypatch.setenv(helper.COMPOSE_FILE_ENV, "/srv/clearstream/docker-compose.yml")  # the connectors are set up
    h = helper.Helper(host, TOKEN, background=False)
    answer = ask(h, "apply-vpn")
    assert answer["ok"] is False and answer["error"] == "not_configured" and "VPN" in answer["words"]
    assert host.restart("apply-vpn") == (False, "turned off on this server")
    assert helper.CONNECTOR["apply-vpn"].__globals__["CALLS"] == []  # the module never ran
    assert runner.changes() == []
    assert "apply-vpn" in host.snapshot(fresh=True)["fixes_off"]


def test_r2_m2_the_last_lstat_compares_device_and_inode(disk: Any, clock: Clock,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails before: the final lstat before removal looked only at the kind (folder or file), so a folder swapped in
    between the re-check and the removal went."""
    shm, _, host = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    _aged(gate, 3, clock)
    real_plan, real_entry = host._stale_plan, host._stale_entry
    armed = {"on": False}

    def plan() -> Any:
        planned = real_plan()
        armed["on"] = True  # the press's re-check comes next
        return planned

    def entry(path: Path, busy: list[str], locked: Any = None, mounts: Any = None) -> Any:
        again = real_entry(path, busy, locked, mounts)
        if armed["on"] and path == gate:  # passed the re-check; now someone swaps their folder in
            armed["on"] = False
            gate.rename(gate.with_name("moved-aside"))  # kept, so its inode can't be reused
            _made(gate)
            (gate / "theirs.txt").write_text("mine")
        return again

    monkeypatch.setattr(host, "_stale_plan", plan)
    monkeypatch.setattr(host, "_stale_entry", entry)
    host.clean_up()
    assert (gate / "theirs.txt").exists()


def test_r2_m3_two_start_rules_on_one_container_are_refused() -> None:
    """Fails before: two start-exited-container rules on one container each had their own caps."""
    start = next(r for r in RULES if r["name"] == "start-app-after-drive")
    twin = {**start, "name": "start-app-again"}
    assert helper.rule_errors([start]) == []
    assert any("one start rule each" in e for e in helper.rule_errors([start, twin]))
