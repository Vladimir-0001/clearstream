"""Day 37: the merge desk's follow-ups to #528 round 2 (docs/days/day37-pr528-r2-pr529-r2-review.md, carrier
1e38bdc0): the Connectors VPN card with the helper's VPN switch off, the dry run's allowlist of reads, rules with
unhashable values, and the dry run's lock file. Each test fails before this change."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import access
from tests.test_d30_host_helper import HELPER_PATH, Clock, FakeRunner, helper
from tests.test_d31_access_connectors import WG_A, FakeHelper

VPN_OPT_IN = ["restart-engine", "restart-downloads", "restart-vpn", "apply-vpn"]  # the helper's fixes_off, switch off
OFF_WORDS = ("Switching the VPN from here is turned off on this server, and so is the key check a WireGuard test "
             "needs. docs/CONNECTORS.md says how to turn them on.")


# ------------------------------------------------------------------------- 1. the VPN card with the switch off
@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeHelper:
    found = FakeHelper()
    monkeypatch.setattr(access, "helper", found)
    return found


def _vpn(client: TestClient) -> dict[str, Any]:
    return next(c for c in client.get("/api/admin/access").json()["cards"] if c["name"] == "vpn")


def test_with_the_switch_off_the_vpn_card_and_its_presses_say_so(authed: TestClient, fake: FakeHelper) -> None:
    """A stranger's install: a Compose file set (so the helper can act) but no VPN_FIXES opt-in. The helper's
    snapshot lists apply-vpn in fixes_off and returns no live key hash (no exec into Gluetun)."""
    running = {"clearstream-gluetun": {"status": "running", "health": "healthy"}}
    fake.answers = {"status": {"ok": True, "snapshot": {"containers": running, "fixes_off": VPN_OPT_IN}},
                    "access-status": {"compose": True, "vpn_managed": True,
                                      "live_vpn": {"provider": "your-provider", "type": "wireguard", "forwarding": False}}}
    saved = authed.put("/api/admin/access/vpn", json={"provider": "protonvpn", "type": "wireguard", "forward": True,
                                                       "fields": {"private_key": WG_A}})
    assert saved.status_code == 200, saved.text
    card = _vpn(authed)
    assert card["off"] == OFF_WORDS
    assert (card["can_test"], card["can_switch"], card["switch_ready"]) == (False, False, False)
    tested = authed.post("/api/admin/access/vpn/test")
    assert tested.status_code == 409 and tested.json()["detail"] == OFF_WORDS  # not "needs the host helper"
    switched = authed.post("/api/admin/access/vpn/apply", json={"confirm": True})
    assert switched.status_code == 409 and switched.json()["detail"] == OFF_WORDS
    assert "test-vpn" not in fake.asked and "apply-vpn" not in fake.asked

    # An OpenVPN set-up has no key to check, so it can still be tested; Switch stays off.
    saved = authed.put("/api/admin/access/vpn", json={"provider": "protonvpn", "type": "openvpn", "forward": False,
                                                       "fields": {"user": "made-up-user",
                                                                  "password": "made-up-password-123"}})
    assert saved.status_code == 200, saved.text
    card = _vpn(authed)
    assert (card["off"], card["can_test"], card["can_switch"]) == (OFF_WORDS, True, False)

    # The switch on (helper.env): no "off", and Switch follows its usual rules again.
    fake.answers["status"]["snapshot"]["fixes_off"] = []
    card = _vpn(authed)
    assert card["off"] is None and card["can_test"] is True


def test_an_outside_vpn_keeps_its_own_words_with_the_switch_off(authed: TestClient, fake: FakeHelper) -> None:
    running = {"clearstream-gluetun": {"status": "running", "health": "healthy"}}
    fake.answers = {"status": {"ok": True, "snapshot": {"containers": running, "fixes_off": VPN_OPT_IN}},
                    "access-status": {"compose": True, "vpn_managed": False}}
    authed.put("/api/admin/access/vpn", json={"provider": "protonvpn", "type": "wireguard", "forward": True,
                                              "fields": {"private_key": WG_A}})
    switched = authed.post("/api/admin/access/vpn/apply", json={"confirm": True})
    assert switched.status_code == 409 and "set up outside Clearstream" in switched.json()["detail"]
    # Desk (early review, minor 1): Test, like Switch, doesn't blame the off switch for an outside VPN.
    fake.answers["access-status"]["live_vpn"] = {"type": "wireguard"}  # its key can't be fingerprinted (switch off)
    card = _vpn(authed)
    assert card["outside"] and card["off"] == OFF_WORDS and not card["can_test"]
    tested = authed.post("/api/admin/access/vpn/test")
    assert tested.status_code == 409 and tested.json()["detail"] != OFF_WORDS


# ------------------------------------------------------------------------- 2. the dry run's allowlist of reads
@pytest.mark.parametrize("argv", [
    ["docker", "stop", "clearstream-qbittorrent"], ["docker", "kill", "clearstream-gluetun"],
    ["docker", "rm", "-f", "clearstream-app"], ["docker", "pull", "qmcgaw/gluetun"],
    ["docker", "system", "prune", "-f"], ["docker", "network", "disconnect", "x", "y"],
    ["systemctl", "--user", "reload", "clearstream-cloudflare"], ["systemctl", "--user", "kill", "x"],
    ["tailscale", "down"], ["sh", "-c", "true"], ["docker", "exec", "clearstream-gluetun", "true"],
])
def test_the_dry_runner_refuses_anything_but_a_read(argv: list[str]) -> None:
    real = FakeRunner()
    dry = helper._DryRunner(real)
    assert dry.run(argv) == (125, "dry run")
    assert real.calls == [] and dry.refused == [argv]


def test_the_dry_runner_passes_the_helpers_reads_and_only_its_reading_methods() -> None:
    real = FakeRunner()
    dry = helper._DryRunner(real)
    reads = [["docker", "inspect", "--format", "{{.State.Pid}}|{{.State.StartedAt}}", "clearstream-gluetun"],
             ["docker", "image", "inspect", "--format", "{{.Id}}", "x:1"], ["docker", "image", "ls", "--no-trunc"],
             ["docker", "ps", "-a", "-q"], ["docker", "system", "df", "--format", "x"],
             ["systemctl", "--user", "show", "clearstream-cloudflare.service", "-p", "ActiveState"],
             ["tailscale", "status", "--json"]]
    for argv in reads:
        dry.run(argv)
    assert real.calls == reads and dry.refused == []
    assert dry.get(helper.TUNNEL_METRICS) == real.metrics and dry.reachable("1.1.1.1", 443) is True
    with pytest.raises(AttributeError):
        dry.restart  # noqa: B018 - not a reading method: never passed through


def test_a_dry_run_of_every_rule_runs_no_change(tmp_path: Path) -> None:
    """The whole rules file, dry, on a host where everything is broken: only reads reach the host."""
    real = FakeRunner()
    real.metrics, real.active = None, "failed"
    real.sick("clearstream-gluetun")
    host = helper.Host(real, helper.Store(tmp_path / "state"), clock=Clock().wall, monotonic=Clock().monotonic)
    helper.watchdog(host, helper.load_rules(HELPER_PATH.with_name("rules.json")), dry=True)
    assert all(any(c[:len(r)] == r for r in helper._DryRunner.READS) for c in real.calls), real.calls
    assert real.notes == []


# ------------------------------------------------------------------------- nits
@pytest.mark.parametrize("bad", [
    {"container": ["clearstream-app"]},
    {"name": ["x"]},
    {"when": [{"signal": ["x"], "op": "<", "value": 1}]},
    {"when": [{"signal": "container_state", "op": ["=="], "value": 1, "container": ["clearstream-app"]}]},
    {"requires": [["vpn_healthy"]]},
    {"requires": "vpn_healthy"},
    {"action": ["alert"]},
])
def test_a_rule_with_a_list_where_a_name_belongs_is_an_error_not_a_crash(bad: dict[str, Any]) -> None:
    """#528 r2 review nit: ``"container": [...]`` raised TypeError (unhashable) past main's ValueError."""
    rules = json.loads(HELPER_PATH.with_name("rules.json").read_text())
    start = next(r for r in rules if r["action"] == "start-exited-container")
    errors = helper.rule_errors([{**start, **bad}])
    assert errors and all(isinstance(e, str) for e in errors)


def test_a_dry_run_makes_no_lock_file(tmp_path: Path) -> None:
    """#528 r2 review nit: Store.lock() made an empty live ``lock`` file; a dry run changes nothing in the folder."""
    store = helper.Store(tmp_path / "state")
    store.write("watchdog.json", {})
    before = sorted(p.name for p in store.root.iterdir())
    host = helper.Host(FakeRunner(), store, clock=Clock().wall, monotonic=Clock().monotonic)
    helper.watchdog(host, helper.load_rules(HELPER_PATH.with_name("rules.json")), dry=True)
    assert sorted(p.name for p in store.root.iterdir()) == before
    store.lock().close()  # the real run still makes it
    assert (store.root / "lock").exists()
