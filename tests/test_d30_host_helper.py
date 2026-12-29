"""Day 30: the host helper's rules and the first watchdog (deployment/host-helper/clearstream_helper.py; docs/OPERATIONS.md
"Health page: the host helper", "The first watchdog: outside access"; docs/SECURITY.md "Day 30: the host helper").

Everything on the host side is a fake ``Runner`` with the real one's signatures: no test runs docker, systemctl or a
network call. The helper is the host's own python3 script, loaded here by its path.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from tests.engine_swarm import until

HELPER_PATH = Path(__file__).resolve().parents[1] / "deployment/host-helper/clearstream_helper.py"
spec = importlib.util.spec_from_file_location("clearstream_helper", HELPER_PATH)
assert spec and spec.loader
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)

TOKEN = "t" * 43
METRICS_UP = "# HELP x\ncloudflared_tunnel_ha_connections 4\ncloudflared_tunnel_total_requests 10\n"
METRICS_DOWN = "cloudflared_tunnel_ha_connections 0\n"
INSPECT = ("/clearstream-app|running|healthy|2026-12-03T22:56:21.5Z\n/clearstream-gluetun|running|healthy|"
           "2026-12-02T11:41:45.084431074Z\n/clearstream-qbittorrent|running|healthy|2026-12-02T11:41:45Z\n"
           # what docker inspect says (on stderr, which Runner.run keeps) for a container that doesn't exist
           "Error: No such object: clearstream-engine\nError: No such object: bitmagnet\n"
           "Error: No such object: bitmagnet-postgres\nError: No such object: clearstream-beta\n")


# `docker system df -v`'s build cache records (day 37): an old unshared one the prune frees, and a shared one it can't
BUILD_CACHE = [
    {"ID": "old1", "Parent": "", "CacheType": "regular", "Size": "2.152GB", "Shared": "false", "InUse": "false",
     "CreatedAt": "2026-11-01 10:00:00.5 +0000 UTC", "LastUsedAt": "2026-11-01 10:00:00.5 +0000 UTC"},
    {"ID": "base", "Parent": "", "CacheType": "regular", "Size": "837MB", "Shared": "true", "InUse": "false",
     "CreatedAt": "2026-11-01 10:00:00.5 +0000 UTC", "LastUsedAt": "2026-11-01 10:00:00.5 +0000 UTC"},
]


class FakeRunner(helper.Runner):
    """The host, scripted: every command is recorded and never run."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.metrics: str | None = METRICS_UP
        self.online = True
        self.active = "active"
        self.active_mono_us = 1_000_000  # the tunnel's unit entered "active" 1 s after boot
        self.health = "healthy"
        self.fail: set[str] = set()
        self.notes: list[tuple[str, str]] = []
        self.free_gb = 40.0
        self.units = {"clearstream-beta-nightly.service": "inactive"}
        self.inspect = INSPECT

    def sick(self, container: str, health: str = "unhealthy") -> None:
        """That container reads unhealthy in `docker inspect` from now on."""
        self.inspect = self.inspect.replace(f"/{container}|running|healthy|", f"/{container}|running|{health}|")

    def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
        self.calls.append(list(argv))
        if argv[:2] == ["docker", "inspect"] and "{{.Name}}" in argv[3]:
            return 0, self.inspect
        if argv[:2] == ["docker", "inspect"]:
            return 0, self.health + "\n"
        if argv[:3] == ["systemctl", "--user", "show"] and argv[3] in self.units:
            return 0, f"ActiveState={self.units[argv[3]]}\n"
        if argv[:3] == ["systemctl", "--user", "show"]:
            return 0, f"ActiveState={self.active}\nActiveEnterTimestampMonotonic={self.active_mono_us}\n"
        if argv[:2] == ["tailscale", "status"]:
            return 0, json.dumps({"BackendState": "Running", "Self": {"Online": True}})
        if argv[:4] == ["docker", "system", "df", "-v"] and "{{json .BuildCache}}" in argv:
            return 0, json.dumps(BUILD_CACHE)  # day 37: what the prune can free (prunable_cache): 2.152 GB
        if argv[:3] == ["docker", "system", "df"]:
            return 0, "Images|5GB|3GB (63%)\nBuild Cache|2.989GB|2.152GB\n"
        return (1, "failed") if " ".join(argv) in self.fail else (0, "")

    def get(self, url: str, timeout: float = 2.0) -> str | None:
        assert url == helper.TUNNEL_METRICS
        return self.metrics

    def reachable(self, host: str, port: int, timeout: float = 3.0) -> bool:
        return self.online

    def disk(self, path: str) -> tuple[int, int] | None:
        return int(self.free_gb * 1024**3), 200 * 1024**3

    def notify(self, title: str, text: str) -> None:
        self.notes.append((title, text))

    def changes(self) -> list[list[str]]:
        """The commands that change something (restarts, prunes), not the measuring ones."""
        return [c for c in self.calls if c[:2] in (["docker", "restart"], ["docker", "builder"])
                or c[:3] == ["systemctl", "--user", "restart"]]


class Clock:
    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.now = start
        self.mono = 100_000.0  # seconds since boot

    def wall(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.mono

    def tick(self, seconds: float) -> None:
        self.now += seconds
        self.mono += seconds


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def runner() -> FakeRunner:
    return FakeRunner()


@pytest.fixture(autouse=True)
def qbit_watchdog_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The qBittorrent watchdog's state, the test's own (never the host's real one)."""
    folder = tmp_path / "qbit-watchdog"
    folder.mkdir()
    monkeypatch.setattr(helper, "QBIT_WATCHDOG_STATE", folder)
    return folder


@pytest.fixture(autouse=True)
def vpn_fixes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests describe restart-vpn and restart-downloads where the helper's unit turns them on (helper.env's
    CLEARSTREAM_HELPER_VPN_FIXES=1). Day 37 M1: off by default (production); tests/test_d37_host_helper_safety.py."""
    monkeypatch.setenv("CLEARSTREAM_HELPER_VPN_FIXES", "1")


@pytest.fixture
def host(tmp_path: Path, runner: FakeRunner, clock: Clock) -> Any:
    return helper.Host(runner, helper.Store(tmp_path / "state"), clock=clock.wall, monotonic=clock.monotonic)


def ask(h: Any, action: Any, token: str = TOKEN, uid: int | None = None, **extra: Any) -> dict[str, Any]:
    return h.handle(json.dumps({"token": token, "action": action, **extra}).encode(), os.getuid() if uid is None else uid)


# ----- the socket's allowlist and token


def test_an_unknown_action_is_refused_and_runs_nothing(host: Any, runner: FakeRunner) -> None:
    h = helper.Helper(host, TOKEN, background=False)
    for action in ["rm -rf /", "restart", "restart-app;reboot", "docker restart clearstream-app", None, 3, ["restart-app"]]:
        assert ask(h, action) == {"ok": False, "error": "unknown action"}
    assert runner.calls == []


def test_a_wrong_or_missing_token_or_another_user_is_refused(host: Any, runner: FakeRunner) -> None:
    h = helper.Helper(host, TOKEN, background=False)
    assert ask(h, "restart-app", token="x" * 43)["error"] == "refused"
    assert h.handle(json.dumps({"action": "restart-app"}).encode(), os.getuid())["error"] == "refused"
    assert ask(h, "restart-app", uid=os.getuid() + 1)["error"] == "refused"
    assert h.handle(b"not json", os.getuid())["error"] == "bad request"
    assert helper.Helper(host, "", background=False).handle(json.dumps({"token": "", "action": "status"}).encode(),
                                                            os.getuid())["error"] == "refused"
    assert runner.calls == []


def test_a_fix_runs_only_its_fixed_command_whatever_else_the_request_carries(host: Any, runner: FakeRunner) -> None:
    h = helper.Helper(host, TOKEN, background=False)
    for extra in [{"target": "clearstream-app; rm -rf /"}, {"args": ["--privileged"]}, {"container": "bitmagnet"}]:
        assert ask(h, "restart-outside-access", **extra) == {"ok": False, "error": "bad request"}
    assert ask(h, "restart-outside-access", params={"unit": "ssh.service"})["error"] == "bad params"
    assert runner.calls == []
    answer = ask(h, "restart-outside-access")
    assert answer["ok"] is True
    assert runner.changes() == [["systemctl", "--user", "restart", "clearstream-cloudflare.service"]]
    runner.calls.clear()
    assert ask(h, "restart-app")["ok"] is True
    assert runner.changes() == [["docker", "restart", "--time", "20", "clearstream-app"]]
    runner.calls.clear()
    assert ask(h, "prune-build-cache")["ok"] is True
    # Build cache only, 48 h old or more: never images, so every rollback tag stays.
    assert runner.changes() == [["docker", "builder", "prune", "--force", "--filter", "until=48h"]]
    assert [e["action"] for e in host.store.events()] == ["restart-outside-access", "restart-app", "prune-build-cache"]
    assert all(e["by"] == "admin" and e["ok"] for e in host.store.events())
    # Every press reaches a phone (SECURITY.md "Day 30": restarts nobody pressed can't go unnoticed).
    assert [t for t, _ in runner.notes] == ["Static: restarted outside access (Fix it)",
                                            "Static: restarted Static (Fix it)",
                                            "Static: cleared old build files (Fix it)"]


def test_restarting_the_vpn_restarts_gluetun_first_then_what_lives_in_its_network(host: Any, runner: FakeRunner) -> None:
    h = helper.Helper(host, TOKEN, background=False)
    runner.sick("clearstream-gluetun")  # B1: only when the helper itself reads the VPN as broken
    assert ask(h, "restart-vpn")["ok"] is True
    assert runner.changes() == [["docker", "restart", "--time", "20", "clearstream-gluetun"],
                                ["docker", "restart", "--time", "20", "clearstream-qbittorrent", "clearstream-engine",
                                 "bitmagnet"]]


def test_a_vpn_that_doesnt_come_back_healthy_leaves_downloads_alone(host: Any, runner: FakeRunner, clock: Clock,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    runner.health = "unhealthy"
    runner.sick("clearstream-gluetun")
    monkeypatch.setattr(helper.time, "sleep", lambda s: clock.tick(s))
    answer = ask(helper.Helper(host, TOKEN, background=False), "restart-vpn")
    assert answer["ok"] is False and "didn't come back healthy" in answer["why"]
    assert runner.changes() == [["docker", "restart", "--time", "20", "clearstream-gluetun"]]


# ----- the shape for named, parameter-checked actions (the Connectors team's, not built yet)


def test_a_declared_parameter_reaches_the_action_only_once_validated(host: Any, runner: FakeRunner, tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    secrets = tmp_path / "secrets"
    secrets.mkdir(mode=0o700)
    good = secrets / "tunnel-token"
    good.write_text("x")
    good.chmod(0o600)
    loose = secrets / "loose"
    loose.write_text("x")
    loose.chmod(0o644)
    (secrets / "link").symlink_to(good)
    (tmp_path / "outside").write_text("x")
    (tmp_path / "outside").chmod(0o600)
    seen: list[dict[str, Any]] = []
    monkeypatch.setitem(helper.ACTIONS, "connector.test.enable", ("turned the test connector on", True, False))
    monkeypatch.setitem(helper.PARAMS, "connector.test.enable",
                        {"token_file": helper.secret_file(secrets), "mode": helper.choice("on", "quiet")})
    monkeypatch.setattr(host, "restart", lambda action, params=None: (seen.append(params or {}), (True, "done"))[1])
    h = helper.Helper(host, TOKEN, background=False)
    for params in [{"token_file": str(loose), "mode": "on"},  # 0644
                   {"token_file": str(secrets / "link"), "mode": "on"},  # a symlink
                   {"token_file": str(tmp_path / "outside"), "mode": "on"},  # not in the secrets folder
                   {"token_file": str(secrets / ".." / "outside"), "mode": "on"},  # ..
                   {"token_file": str(secrets / "missing"), "mode": "on"},
                   {"token_file": str(good), "mode": "--privileged"},  # not a choice
                   {"token_file": str(good)},  # one missing
                   {"token_file": str(good), "mode": "on", "extra": 1}]:  # one undeclared
        answer = ask(h, "connector.test.enable", params=params)
        assert answer["error"] == "bad params" and str(good) not in answer["words"], params
    assert seen == []
    assert ask(h, "connector.test.enable", params={"token_file": str(good), "mode": "on"})["ok"] is True
    assert seen == [{"token_file": good, "mode": "on"}]  # a Path and a checked choice, never the raw request


# ----- connector actions (the Connectors team's connector_actions.py, merged in; a stand-in here)

CONNECTOR_MODULE = '''
ACTIONS = {
    "connect-tailscale": ("connected Tailscale", False, False),
    "apply-vpn": ("applied the VPN", True, True),
    "restart-app": ("tries to redefine a core action", False, False),
    "rm -rf": ("not a connector name", False, False),
}
READS = {"access-status": ("read the connectors", False, False), "status": ("tries to redefine status", 0, 0)}
CALLS = []
def run(action, runner, background=True):
    CALLS.append((action, background))
    runner.run(["docker", "compose", "--profile", "tailscale", "up", "-d"])
    return True, "home-nas.tail0000.ts.net"
def read(action, runner):
    if getattr(runner, "crash", False):
        raise RuntimeError("docker hung")
    return {"compose": False, "containers": {}}
'''


@pytest.fixture
def connectors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setattr(helper, "ACTIONS", dict(helper.ACTIONS))
    monkeypatch.setattr(helper, "CONNECTOR", {})
    monkeypatch.setattr(helper, "CONNECTOR_READ", {})
    monkeypatch.delenv(helper.COMPOSE_FILE_ENV, raising=False)
    path = tmp_path / "connector_actions.py"
    path.write_text(CONNECTOR_MODULE)
    return helper.load_connector_actions(path)


def test_connector_actions_merge_without_redefining_a_core_action(connectors: list[str]) -> None:
    assert connectors == ["connect-tailscale", "apply-vpn", "access-status"]  # not "status": a core name
    assert helper.ACTIONS["restart-app"] == ("restarted Static", True, True)
    assert "rm -rf" not in helper.ACTIONS
    assert helper.rule_errors([{**OUTSIDE, "action": "apply-vpn"}])  # no watchdog rule may name one


def test_connector_actions_say_not_set_up_here_without_the_compose_file(connectors: list[str], host: Any,
                                                                        runner: FakeRunner, clock: Clock) -> None:
    h = helper.Helper(host, TOKEN)
    assert ask(h, "connect-tailscale") == {"ok": False, "error": "not_configured", "words": "not set up here"}
    assert runner.calls == []
    assert helper.Limits(host.store).refusal("connect-tailscale", clock.now) is None  # it spent no cap


def test_contract_a_gated_off_connector_action_answers_the_code_not_configured(connectors: list[str], host: Any,
                                                                              runner: FakeRunner) -> None:
    """Contract with Connectors (#378): the page reads ``error == "not_configured"`` to show the by-hand command.
    Every merged connector action, gated off, answers exactly that code (the words are for people and may change)."""
    h = helper.Helper(host, TOKEN, background=False)
    for action in ("connect-tailscale", "apply-vpn"):
        answer = ask(h, action)
        assert answer["ok"] is False and answer["error"] == "not_configured", action
        assert isinstance(answer["words"], str) and answer["words"]
    assert helper.NOT_CONFIGURED == "not_configured"
    assert runner.changes() == []


def test_s_d_a_connector_action_is_accepted_at_once_and_its_outcome_polled_by_job(
        connectors: list[str], host: Any, runner: FakeRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    """Re-review S-D: a connector action can take minutes; the app's wait is seconds. Fails before: the helper answered
    only once it had run (in the foreground)."""
    monkeypatch.setenv(helper.COMPOSE_FILE_ENV, "/srv/clearstream/docker-compose.yml")
    h = helper.Helper(host, TOKEN)  # the real, background helper
    answer = ask(h, "connect-tailscale")
    assert answer["ok"] is True and answer["accepted"] is True and len(answer["job"]) == 12 and "why" not in answer
    def outcome() -> dict[str, Any] | None:
        polled = ask(h, "job-status", params={"job": answer["job"]})
        return polled if polled["job"]["state"] != "running" else None

    polled = until(outcome, timeout=10.0, what="the job's outcome")
    assert polled["ok"] is True and polled["job"]["state"] == "done" and polled["job"]["action"] == "connect-tailscale"
    assert polled["job"]["words"] == "home-nas.tail0000.ts.net"  # connect's answer, the node's name
    assert ["docker", "compose", "--profile", "tailscale", "up", "-d"] in runner.calls
    # re-review 3 S1: the module runs in this job's thread, not a second one of its own (whose "started" was the job's
    # words and whose run let a second press and restart-app through while it worked)
    assert helper.CONNECTOR["connect-tailscale"].__globals__["CALLS"] == [("connect-tailscale", False)]
    assert answer["job"] in host.snapshot(fresh=True)["jobs"]
    assert ask(h, "job-status", params={"job": "0" * 12}) == {"ok": False, "error": "unknown job"}
    assert ask(h, "job-status", params={"job": "../../etc"})["error"] == "bad params"
    assert ask(h, "connect-tailscale", params={"name": "x"})["error"] == "bad params"


def test_a_connector_read_answers_at_once_with_the_token_and_peer_check_but_no_cap(connectors: list[str], host: Any,
                                                                                 runner: FakeRunner) -> None:
    h = helper.Helper(host, TOKEN, background=False)
    assert ask(h, "access-status", token="x" * 43)["error"] == "refused"
    assert h.handle(json.dumps({"token": TOKEN, "action": "access-status"}).encode(), None)["error"] == "refused"
    with host.store.lock():  # mid-action elsewhere: a read neither waits nor counts
        for _ in range(10):
            assert ask(h, "access-status") == {"ok": True, "snapshot": {"compose": False, "containers": {}}}
    assert host.store.read("limits.json") == {} and host.store.events() == []
    assert ask(h, "access-status", params={"x": 1})["error"] == "bad params"
    runner.crash = True  # type: ignore[attr-defined]
    assert ask(h, "access-status") == {"ok": False, "error": "failed"}
    assert helper.rule_errors([{**OUTSIDE, "action": "access-status"}])  # never a watchdog rule's action


def test_the_connectors_teams_real_file_merges_and_reads_without_a_compose_file(host: Any, runner: FakeRunner,
                                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    real = Path("<private checkout>"
                "host-helper/connector_actions.py")
    path = HELPER_PATH.with_name("connector_actions.py")
    if not path.exists():
        if not real.exists():
            pytest.skip("connector_actions.py isn't in this tree yet (the Connectors team's PR)")
        path = real
    monkeypatch.setattr(helper, "ACTIONS", dict(helper.ACTIONS))
    monkeypatch.setattr(helper, "CONNECTOR", {})
    monkeypatch.setattr(helper, "CONNECTOR_READ", {})
    monkeypatch.delenv(helper.COMPOSE_FILE_ENV, raising=False)
    added = helper.load_connector_actions(path)
    assert set(added) == {"connect-cloudflare", "disconnect-cloudflare", "connect-tailscale", "disconnect-tailscale",
                          "test-vpn", "apply-vpn", "access-status"}
    h = helper.Helper(host, TOKEN, background=False)
    answer = ask(h, "access-status")
    assert answer["ok"] is True and isinstance(answer["snapshot"], dict)
    assert ask(h, "connect-cloudflare") == {"ok": False, "error": "not_configured", "words": "not set up here"}
    assert runner.changes() == []


def test_status_says_which_doors_are_set_up_outside_clearstream(host: Any, runner: FakeRunner) -> None:
    snap = host.snapshot(fresh=True)
    assert snap["tunnel"]["present"] is True and snap["tailscale"]["present"] is True
    assert snap["containers"]["clearstream-gluetun"]["status"] == "running"


# ----- the socket's caps (whatever the app asks)


def test_the_same_restart_waits_its_cooldown(host: Any, runner: FakeRunner, clock: Clock) -> None:
    h = helper.Helper(host, TOKEN, background=False)
    assert ask(h, "restart-engine")["ok"] is True
    clock.tick(helper.ACTION_COOLDOWN - 1)
    refused = ask(h, "restart-engine")
    assert refused["error"] == "limited" and "try again in" in refused["words"]
    clock.tick(2)
    assert ask(h, "restart-engine")["ok"] is True
    assert len(runner.changes()) == 2


def test_restarts_are_capped_per_hour_together(host: Any, runner: FakeRunner, clock: Clock) -> None:
    h = helper.Helper(host, TOKEN, background=False)
    runner.sick("clearstream-qbittorrent")  # restart-downloads is a broken row's fix only (B1)
    kinds = ["restart-app", "restart-engine", "restart-downloads", "restart-outside-access"]
    taken = 0
    for i in range(helper.RESTARTS_PER_HOUR + 2):
        answer = ask(h, kinds[i % len(kinds)])
        taken += bool(answer.get("ok"))
        clock.tick(helper.ACTION_COOLDOWN + 1)
    assert taken == helper.RESTARTS_PER_HOUR
    assert len(runner.changes()) == helper.RESTARTS_PER_HOUR
    clock.tick(3600)
    assert ask(h, "restart-app")["ok"] is True


def test_status_measures_without_changing_anything_and_never_asks_docker_for_secrets(host: Any, runner: FakeRunner,
                                                                                    clock: Clock) -> None:
    snap = ask(helper.Helper(host, TOKEN, background=False), "status")["snapshot"]
    assert runner.changes() == []
    # `docker inspect` asked for four named fields only: `{{json .}}` would carry Config.Env, the secrets.
    inspect = next(c for c in runner.calls if c[:2] == ["docker", "inspect"])
    assert "json" not in inspect[3] and "Env" not in inspect[3]
    assert snap["containers"]["clearstream-app"] == {"status": "running", "health": "healthy",
                                                     "since": pytest.approx(1796338581, abs=1)}
    assert snap["containers"]["bitmagnet"]["status"] == "missing"
    assert snap["tunnel"]["connections"] == 4 and snap["tunnel"]["active"] == "active"
    assert snap["tunnel"]["since"] == pytest.approx(clock.now - (clock.mono - 1.0))
    # day 37 (desk, 20:33Z): the build cache is read in the background, never while a status call waits; the next
    # status has it (tests/test_d37_status_answers_at_once.py); #547 round 3: not measured yet is None, not 0
    assert snap["disk"]["build_cache"] is None
    if (slow := host._slow_thread) is not None:
        slow.join(10)
    clock.tick(helper.SNAPSHOT_TTL + 1)
    assert ask(helper.Helper(host, TOKEN, background=False), "status")["snapshot"]["disk"]["build_cache"] == 2_152_000_000
    runner.metrics = None
    assert helper.tunnel_connections(None) is None and helper.tunnel_connections("other 1\n") == 0


def serving(path: Path) -> None:
    """Until the helper accepts connections (bind makes the file a moment before listen)."""
    def listening() -> bool:
        try:
            with socket.socket(socket.AF_UNIX) as probe:
                probe.connect(str(path))
                probe.sendall(b"\n")  # answered "bad request" at once; frees its client slot
                probe.makefile().readline()
            return True
        except OSError:
            return False

    until(listening, timeout=10.0, what="the helper listening")


@pytest.fixture
def sock_path() -> Any:
    """The helper's socket in a short folder of its own: a socket path holds at most 107 characters, and tmp_path
    under xdist with static-dev's TMPDIR (pytest-NNN/popen-gwN/...) passes that ("AF_UNIX path too long", as in
    tests/test_opening_engine.py). Removed again afterwards, that exact folder only."""
    folder = tempfile.mkdtemp(prefix="cs-hh-", dir="/tmp")
    yield Path(folder) / "run" / "helper.sock"
    shutil.rmtree(folder, ignore_errors=True)


def test_the_socket_answers_one_json_line_and_its_file_is_private(sock_path: Path, host: Any) -> None:
    path = sock_path
    threading.Thread(target=helper.serve, args=(helper.Helper(host, TOKEN), path), daemon=True).start()
    serving(path)
    assert oct(path.stat().st_mode & 0o777) == "0o600" and oct(path.parent.stat().st_mode & 0o777) == "0o700"
    with socket.socket(socket.AF_UNIX) as conn:
        conn.connect(str(path))
        conn.sendall(json.dumps({"token": TOKEN, "action": "nope"}).encode() + b"\n")
        assert json.loads(conn.makefile().readline()) == {"ok": False, "error": "unknown action"}
    with socket.socket(socket.AF_UNIX) as conn:  # too long a request is refused unread
        conn.connect(str(path))
        conn.sendall(b"x" * (helper.MAX_REQUEST + 600))
        assert json.loads(conn.makefile().readline())["error"] == "bad request"


# ----- the watchdog: the repository's own rules.json, rule "outside-access"

RULES = helper.load_rules(HELPER_PATH.with_name("rules.json"))
OUTSIDE = next(r for r in RULES if r["name"] == "outside-access")


def run_checks(host: Any, clock: Clock, n: int, every: float = 60.0, rule: str = "outside-access") -> list[str]:
    out = []
    for _ in range(n):
        out.append(helper.watchdog(host, RULES)[rule])
        clock.tick(every)
    return out


def test_a_healthy_tunnel_is_left_alone(host: Any, runner: FakeRunner, clock: Clock) -> None:
    assert run_checks(host, clock, 10) == ["ok"] * 10
    assert runner.changes() == [] and runner.notes == []


def test_a_short_blackout_never_restarts(host: Any, runner: FakeRunner, clock: Clock) -> None:
    """12-01's Wi-Fi blackouts were 5-63 s: one or two bad checks, then connected again."""
    runner.metrics = METRICS_DOWN
    assert run_checks(host, clock, 2) == ["counting", "counting"]
    runner.metrics = METRICS_UP
    assert run_checks(host, clock, 1) == ["ok"]
    runner.metrics = METRICS_DOWN
    assert run_checks(host, clock, 2) == ["counting", "counting"]  # counted again from one
    assert runner.changes() == []


def test_three_bad_checks_over_150_s_with_the_internet_up_restart_once_and_say_so(host: Any, runner: FakeRunner,
                                                                                  clock: Clock) -> None:
    runner.metrics = METRICS_DOWN
    assert run_checks(host, clock, 3, every=50) == ["counting", "counting", "counting"]  # 3 checks, only 100 s apart
    assert run_checks(host, clock, 1) == ["acted"]  # the 4th, 150 s after the first
    assert runner.changes() == [["systemctl", "--user", "restart", "clearstream-cloudflare.service"]]
    [e] = host.store.events()
    assert e["by"] == "watchdog" and e["action"] == "restart-outside-access" and e["ok"] and e["rule"] == "outside-access"
    assert e["why"] == "it had no connection for 2 min"
    [(title, _)] = runner.notes
    assert title == "Static: outside access fixed itself"


def test_metrics_that_dont_answer_count_as_no_connection(host: Any, runner: FakeRunner, clock: Clock) -> None:
    runner.metrics = None
    assert run_checks(host, clock, 4)[-1] == "acted"


def test_no_restart_while_the_internet_itself_is_down(host: Any, runner: FakeRunner, clock: Clock) -> None:
    runner.metrics, runner.online = METRICS_DOWN, False
    assert run_checks(host, clock, 6)[-3:] == ["waiting:internet_up"] * 3
    assert runner.changes() == []


def test_a_stopped_tunnel_is_not_the_watchdogs_to_start(host: Any, runner: FakeRunner, clock: Clock) -> None:
    runner.metrics, runner.active = None, "inactive"
    assert run_checks(host, clock, 6) == ["off:tunnel_active"] * 6
    assert runner.changes() == []


def test_a_tunnel_that_just_started_is_given_time_to_connect(host: Any, runner: FakeRunner, clock: Clock) -> None:
    runner.metrics = METRICS_DOWN
    runner.active_mono_us = int((clock.mono + 60) * 1e6)  # someone restarted it a minute into the checks
    assert run_checks(host, clock, 4)[-1] == "waiting:tunnel_settled"
    assert runner.changes() == []


def test_cooldown_then_hourly_cap_then_one_alert_that_it_gave_up(host: Any, runner: FakeRunner, clock: Clock) -> None:
    runner.metrics = METRICS_DOWN  # restarting doesn't help: it stays down
    seen = run_checks(host, clock, 60)  # an hour of checks, one a minute
    restarts = [i for i, s in enumerate(seen) if s == "acted"]
    assert len(restarts) == OUTSIDE["per_hour"]
    assert restarts[1] - restarts[0] >= OUTSIDE["cooldown"] / 60
    assert "cooldown" in seen and "capped" in seen
    assert [t for t, _ in runner.notes].count("Static: outside access still down") == 1
    assert len(runner.changes()) == OUTSIDE["per_hour"]


# ----- rule "docker-disk" and rule "beta-nightly"


def test_a_roomy_disk_never_walks_the_build_cache(host: Any, runner: FakeRunner, clock: Clock) -> None:
    assert run_checks(host, clock, 5, rule="docker-disk") == ["ok"] * 5
    assert not [c for c in runner.calls if c[:3] == ["docker", "system", "df"]]  # statvfs alone: cheap every minute


def test_a_full_disk_clears_old_build_cache_once_then_waits_hours(host: Any, runner: FakeRunner, clock: Clock) -> None:
    runner.free_gb = 9.0  # 12-02: 7.4 GB free; the cache stays 2.15 GB in the fake, so it stays "bad"
    seen = run_checks(host, clock, 120, rule="docker-disk")  # two hours
    assert seen[:3] == ["counting", "counting", "acted"]
    assert seen.count("acted") == 1 and set(seen[3:]) == {"counting", "cooldown"}  # counts again, then waits
    assert runner.changes() == [["docker", "builder", "prune", "--force", "--filter", "until=48h"]]
    assert host.store.events()[-1]["why"] == "the system disk was under 15 GB free"


def test_a_full_disk_with_no_build_cache_to_clear_does_nothing(host: Any, runner: FakeRunner, clock: Clock,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    runner.free_gb = 9.0
    monkeypatch.setattr(host, "build_cache", lambda: 300 * 1024**2)  # 0.3 GB: worktrees and images are the lead's
    assert run_checks(host, clock, 6, rule="docker-disk") == ["ok"] * 6
    assert runner.changes() == []


class _SameTextStore(helper.Store):
    """The real Store on disk, minus rewrites of a file with the same text. The watchdog saves after every rule, so a
    21 h replay made ~39,000 atomic rewrites, nearly all unchanged (20-26 s on a loaded CI worker, over the 25 s
    ceiling). Every change still lands in the real file and is read back from it."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self._last: dict[str, str] = {}

    def _replace(self, name: str, text: str) -> None:
        if self._last.get(name) == text and (self.root / name).is_file():
            return
        super()._replace(name, text)
        self._last[name] = text


def test_a_failed_beta_nightly_alerts_once_a_day_and_runs_nothing(tmp_path: Path, runner: FakeRunner,
                                                                  clock: Clock) -> None:
    host = helper.Host(runner, _SameTextStore(tmp_path / "state"), clock=clock.wall, monotonic=clock.monotonic)
    runner.units["clearstream-beta-nightly.service"] = "failed"
    seen = run_checks(host, clock, 60 * 21, rule="beta-nightly")  # 21 hours
    assert [i for i, s in enumerate(seen) if s == "acted"] == [0, 1200]  # at once, then after the 20 h cool-down
    assert runner.changes() == []
    assert [t for t, _ in runner.notes] == ["Static: beta nightly failed"] * 2
    runner.units["clearstream-beta-nightly.service"] = "inactive"
    assert run_checks(host, clock, 1, rule="beta-nightly") == ["ok"]


# ----- the engine: a rules file is data, checked before any rule runs


def test_a_rules_file_that_names_a_command_or_an_unknown_part_runs_nothing() -> None:
    good = dict(OUTSIDE)
    assert helper.rule_errors([good]) == []
    for bad in [{**good, "action": "docker restart clearstream-app"}, {**good, "action": "status"},
                # B1: never the VPN stack, the app or the engine, even though they are the socket's actions
                {**good, "action": "restart-vpn"}, {**good, "action": "restart-downloads"},
                {**good, "action": "restart-app"}, {**good, "action": "restart-engine"},
                {**good, "when": [{"signal": "shell", "op": "==", "value": "rm -rf /"}]},
                {**good, "when": [{"signal": "container_health", "op": "==", "value": "unhealthy",
                                   "container": "some-other-container"}]},
                {**good, "requires": ["sudo"]}, {**good, "per_hour": 60}, {**good, "cooldown": 1},
                {**good, "command": "reboot"}, {**good, "name": "Bad Name!"}]:
        assert helper.rule_errors([bad]), bad
    assert helper.rule_errors([good, dict(good)])  # names are unique
    assert helper.rule_errors([]) and helper.rule_errors({"name": "x"})


def test_one_failing_rule_never_stops_the_others(host: Any, runner: FakeRunner, clock: Clock) -> None:
    broken = {**OUTSIDE, "name": "broken", "when": [{"signal": "container_health", "op": "==", "value": "x",
                                                     "container": "clearstream-app"}]}
    runner.metrics = METRICS_DOWN
    host.containers = lambda: (_ for _ in ()).throw(RuntimeError("docker hung"))
    for _ in range(4):
        out = helper.watchdog(host, [broken, OUTSIDE])
        clock.tick(60)
    assert out == {"broken": "error", "outside-access": "acted"}


def test_snapshot_includes_the_qbittorrent_watchdogs_last_restart(host: Any, tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "qbit").mkdir()
    (tmp_path / "qbit" / "last-restart").write_text("1795753293\n")
    monkeypatch.setattr(helper, "QBIT_WATCHDOG_STATE", tmp_path / "qbit")
    [e] = host.snapshot(fresh=True)["events"]
    assert e["by"] == "watchdog" and e["action"] == "restart-downloads" and e["at"] == 1795753293.0


# ----- the desk's review of #377 (SELF-HEALING.md "Review (merge desk, 2026-12-04)"): each failed before its fix


def test_b1_the_helper_refuses_a_vpn_stack_restart_its_own_reading_calls_healthy(host: Any, runner: FakeRunner) -> None:
    """Whatever the app says: the helper reads the containers itself."""
    h = helper.Helper(host, TOKEN, background=False)
    for action in ("restart-downloads", "restart-vpn"):
        answer = ask(h, action)
        assert answer["error"] == "not broken", action
    assert runner.changes() == []
    assert helper.Limits(host.store).refusal("restart-vpn", host.clock()) is None  # a refusal spends no cap


def _bad(folder: Path, count: int, at: float) -> None:
    (folder / "bad").write_text(f"{count}\n")
    os.utime(folder / "bad", (at, at))


def test_b1_downloads_count_as_broken_when_the_qbittorrent_watchdog_saw_no_network(
        host: Any, runner: FakeRunner, qbit_watchdog_state: Path, clock: Clock) -> None:
    _bad(qbit_watchdog_state, 3, clock.now - 30)  # its own threshold, 30 s ago: 0 DHT nodes, not connected
    assert ask(helper.Helper(host, TOKEN, background=False), "restart-downloads")["ok"] is True
    assert runner.changes() == [["docker", "restart", "--time", "20", "clearstream-qbittorrent"]]


def test_s_b_one_bad_check_or_a_stale_count_is_not_downloads_broken(host: Any, runner: FakeRunner,
                                                                     qbit_watchdog_state: Path, clock: Clock) -> None:
    """Re-review S-B. Fails before: ``bad >= 1`` was enough, however old the file."""
    h = helper.Helper(host, TOKEN, background=False)
    _bad(qbit_watchdog_state, 1, clock.now - 30)  # one transient failed probe
    assert ask(h, "restart-downloads")["error"] == "not broken"
    _bad(qbit_watchdog_state, 3, clock.now - 600)  # its timer stopped 10 min ago with the count left at 3
    assert ask(h, "restart-downloads")["error"] == "cant_tell"
    assert runner.changes() == []


def test_s1_a_watchdog_run_killed_mid_action_has_still_spent_its_cooldown(host: Any, runner: FakeRunner, clock: Clock,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    runner.metrics = METRICS_DOWN
    run_checks(host, clock, 3)  # counting

    def killed(action: str, params: Any = None) -> tuple[bool, str]:
        raise SystemExit("TimeoutStartSec")  # systemd stops the run during the action

    monkeypatch.setattr(host, "restart", killed)
    with pytest.raises(SystemExit):
        helper.watchdog(host, RULES)
    monkeypatch.undo()
    st = host.store.read("watchdog.json")["outside-access"]
    assert st["last"] == clock.now and st["acted"] == [clock.now]
    clock.tick(60)
    assert helper.watchdog(host, RULES)["outside-access"] in ("counting", "cooldown")
    assert runner.changes() == []


def test_s1_the_watchdog_units_timeout_is_above_its_longest_action() -> None:
    unit = (HELPER_PATH.parent / "clearstream-watchdog.service").read_text()
    assert int(unit.split("TimeoutStartSec=")[1].split()[0]) > 600 + 60  # the prune's 600 s, plus measuring


def test_s2_a_press_while_the_watchdog_holds_the_lock_answers_busy_at_once(host: Any, runner: FakeRunner,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(helper, "LOCK_WAIT", 1.0)
    h = helper.Helper(host, TOKEN, background=False)
    with host.store.lock():  # the watchdog, mid-action
        started = time.monotonic()
        answer = ask(h, "restart-outside-access")
        waited_ms = round((time.monotonic() - started) * 1000)
    assert answer["error"] == "busy" and "Try again in a minute" in answer["words"]
    assert waited_ms < 5_000 and runner.changes() == []  # LOCK_WAIT, not the watchdog's whole run
    assert ask(h, "restart-outside-access")["ok"] is True  # and free again once the lock is


def test_s3_the_build_cache_reading_is_kept_across_watchdog_runs(tmp_path: Path, runner: FakeRunner,
                                                                 clock: Clock) -> None:
    def new_process() -> Any:  # each timer run is a new process with an empty memory
        return helper.Host(runner, helper.Store(tmp_path / "state"), clock=clock.wall, monotonic=clock.monotonic)

    runner.free_gb = 9.0  # the disk is low, so the rule reads the cache each check
    counting = {**next(r for r in RULES if r["name"] == "docker-disk"), "checks": 99}  # never acts (a prune re-reads)
    for _ in range(5):
        assert helper.watchdog(new_process(), [counting]) == {"docker-disk": "counting"}
        clock.tick(60)
    df = [c for c in runner.calls if c[:3] == ["docker", "system", "df"]]
    assert len(df) == 1  # 5 minutes: one walk of the build cache, not five


def test_s4_a_flood_of_rechecks_measures_at_most_once_a_minute(host: Any, runner: FakeRunner, clock: Clock) -> None:
    h = helper.Helper(host, TOKEN, background=False)
    threads = [threading.Thread(target=ask, args=(h, "recheck")) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    clock.tick(30)
    ask(h, "recheck")
    inspects = [c for c in runner.calls if c[:2] == ["docker", "inspect"] and "{{.Name}}" in c[3]]
    assert len(inspects) == 1
    clock.tick(31)
    ask(h, "recheck")
    assert len([c for c in runner.calls if c[:2] == ["docker", "inspect"] and "{{.Name}}" in c[3]]) == 2


def test_nit_an_unreadable_peer_is_refused(host: Any, runner: FakeRunner) -> None:
    h = helper.Helper(host, TOKEN, background=False)
    assert h.handle(json.dumps({"token": TOKEN, "action": "status"}).encode(), None)["error"] == "refused"


def test_nit_a_client_that_never_finishes_its_request_is_dropped(sock_path: Path, host: Any,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(helper, "REQUEST_DEADLINE", 2.5)
    path = sock_path
    threading.Thread(target=helper.serve, args=(helper.Helper(host, TOKEN), path), daemon=True).start()
    serving(path)
    with socket.socket(socket.AF_UNIX) as conn:
        conn.connect(str(path))
        conn.settimeout(5)
        started, closed = time.monotonic(), False
        while time.monotonic() - started < 6:  # a byte a second (each read on time), never a newline
            try:
                conn.sendall(b"{")
            except OSError:  # the helper hung up
                closed = True
                break
            time.sleep(1)
        if not closed:
            try:
                closed = conn.recv(100) == b""
            except ConnectionResetError:
                closed = True
        assert closed  # closed unanswered at the deadline, not kept open by the trickle
        assert round((time.monotonic() - started) * 1000) < 8_000  # the 2.5 s deadline, not the trickle's 6 s


def test_nit_event_ids_are_unique_within_a_second() -> None:
    assert helper.event("admin", "restart-app", True, "", 5.0)["id"] != helper.event("admin", "restart-app", True, "",
                                                                                      5.0)["id"]


def test_s_c_presses_never_use_up_the_watchdogs_slots(host: Any, runner: FakeRunner, clock: Clock) -> None:
    """Re-review S-C. Fails before: six pressed restarts in the hour left the watchdog "capped" every minute, silent."""
    host.store.write("limits.json", {"restarts": [clock.now - 60 * i for i in range(helper.RESTARTS_PER_HOUR)]})
    runner.metrics = METRICS_DOWN
    assert run_checks(host, clock, 4)[-1] == "acted"
    assert runner.changes() == [["systemctl", "--user", "restart", "clearstream-cloudflare.service"]]
    assert len(host.store.read("limits.json")["restarts"]) == helper.RESTARTS_PER_HOUR  # the presses' count untouched


def test_s_c_a_capped_watchdog_says_so_once_per_cap_window(host: Any, runner: FakeRunner, clock: Clock) -> None:
    runner.metrics = METRICS_DOWN  # restarting doesn't help: down for three hours
    run_checks(host, clock, 180)
    gave_up = [t for t, _ in runner.notes if t == "Static: outside access still down"]
    restarts = len(runner.changes())
    assert restarts >= 4 and len(gave_up) == 3  # one alert in each hour the cap held, not one a minute, not just one
    assert "paused by the hourly limit" in next(text for t, text in runner.notes if t in gave_up)


def test_a_a_docker_stall_never_restarts_a_healthy_vpn_stack(host: Any, runner: FakeRunner,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """Re-review blocker A, its exact probe: docker inspect times out (125, TimeoutExpired). Fails before: every
    container read "missing", so restart-vpn ran `docker restart --time 20 clearstream-gluetun`."""
    real = runner.run

    def stalled(argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
        if argv[:2] == ["docker", "inspect"]:
            runner.calls.append(list(argv))
            return 125, "TimeoutExpired"
        return real(argv, timeout)

    monkeypatch.setattr(runner, "run", stalled)
    h = helper.Helper(host, TOKEN, background=False)
    for action in ("restart-vpn", "restart-downloads"):
        answer = ask(h, action)
        assert answer["error"] == "cant_tell" and "try again" in answer["words"], action
    assert runner.changes() == []
    assert {c["status"] for c in host.snapshot(fresh=True)["containers"].values()} == {"unknown"}
    assert helper.Limits(host.store).refusal("restart-vpn", host.clock()) is None  # no cap spent on a guess


def test_a_only_a_positive_reading_is_broken(host: Any, runner: FakeRunner) -> None:
    h = helper.Helper(host, TOKEN, background=False)
    runner.inspect = runner.inspect.replace("/clearstream-gluetun|running|healthy|", "/clearstream-gluetun|exited||")
    assert ask(h, "restart-vpn")["ok"] is True  # exited: Docker said so
    runner.inspect = INSPECT.replace("/clearstream-gluetun|running|healthy|2026-12-02T11:41:45.084431074Z\n", "")
    assert ask(h, "restart-vpn")["error"] == "cant_tell"  # its line missing without "No such object": not read


def test_another_uid_is_refused_before_its_request_is_read(host: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Day 32, the first nightly fuzz (docs/FUZZING.md "First night"): an oversized request from another uid was
    answered "bad request", because the size check came before the uid check. No work was done and nothing leaked,
    but another uid now gets "refused" whatever it sends, before the helper reads a byte."""
    h = helper.Helper(host, TOKEN, background=False)
    monkeypatch.setattr(helper, "peer_uid", lambda conn: os.getuid() + 1)
    for raw in (b" " * (helper.MAX_REQUEST + 2), json.dumps({"token": TOKEN, "action": "nope"}).encode() + b"\n"):
        mine, theirs = socket.socketpair()
        try:
            theirs.sendall(raw)
            theirs.shutdown(socket.SHUT_WR)
            helper._answer_one(h, mine)
            assert theirs.recv(4096) == b'{"ok": false, "error": "refused"}\n'
        finally:
            mine.close()
            theirs.close()
