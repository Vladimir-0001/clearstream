"""Day 31: Settings → Connectors, the ways in (Cloudflare Tunnel, Tailscale) and a bring-your-own VPN (app/access.py,
app/routers/access.py, deployment/host-helper/connector_actions.py; docs/CONNECTORS.md, docs/SECURITY.md "Day 31:
access and VPN connectors").

No test starts a container, a tunnel or a VPN: the host helper is a fake with ``access.helper``'s full signature, the
sidecars' health answers come from the test's mock transport, and the helper module runs against a fake Runner.
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import logging
import os
import stat
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import access
from tests.conftest import Upstream
from tests.test_accounts import create, member

# Made-up values in the real shapes: never a real token or key.
CF_TOKEN = base64.b64encode(json.dumps({"a": "0" * 32, "t": "11111111-2222-3333-4444-555555555555",
                                        "s": base64.b64encode(b"x" * 32).decode()}).encode()).decode().rstrip("=")
TS_KEY = "tskey-auth-kTEST000000CNTRL-TESTsecret0000000000000000000"
WG_A = "JSUlJSUlJSUlJSUlJSUlJSUlJSUlJSUlJSUlJSUlJSU="  # 32 bytes, base64: a WireGuard key's shape
WG_B = "SkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSkpKSko="
WG_PUB = "b29vb29vb29vb29vb29vb29vb29vb29vb29vb29vb28="
WG_PSK = "lJSUlJSUlJSUlJSUlJSUlJSUlJSUlJSUlJSUlJSUlJQ="
OVPN_PASSWORD = "made-up-openvpn-password-123"
SECRETS = (CF_TOKEN, TS_KEY, WG_A, WG_B, WG_PSK, OVPN_PASSWORD)

HELPER_DIR = Path(__file__).resolve().parents[1] / "deployment" / "host-helper"
_spec = importlib.util.spec_from_file_location("connector_actions", HELPER_DIR / "connector_actions.py")
assert _spec and _spec.loader
connector_actions = importlib.util.module_from_spec(_spec)
sys.modules["connector_actions"] = connector_actions
_spec.loader.exec_module(connector_actions)


class FakeHelper:
    """The host helper as the app sees it: answers by action name, and records every request."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.answers: dict[str, dict[str, Any] | None] = {}

    async def __call__(self, settings: Any, action: str, timeout: float = access.HELPER_WAIT,
                       params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        if action not in access.HELPER_ACTIONS and action not in ("status", "job-status"):
            raise ValueError(action)
        self.asked.append(action)
        found = self.answers.get(action, {"ok": True, "accepted": True})
        if action == "access-status" and found is not None and "snapshot" not in found and "error" not in found:
            return {"ok": True, "snapshot": found}  # the helper's shape for a read (#377); tests script the data only
        return found


@pytest.fixture(autouse=True)
def _vpn_fixes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests are of an install whose helper.env turns the VPN fixes on (#528 round 2 m1: the key check's
    `docker exec` into Gluetun and Switch need it; test_d37_host_helper_safety covers it off)."""
    monkeypatch.setenv("CLEARSTREAM_HELPER_VPN_FIXES", "1")


@pytest.fixture(autouse=True)
def fresh_doors() -> Any:
    access._seen.clear()
    yield
    access._seen.clear()


@pytest.fixture
def no_helper(monkeypatch: pytest.MonkeyPatch) -> FakeHelper:
    fake = FakeHelper()
    fake.answers = {"status": None, "access-status": None}
    for name in ("connect-cloudflare", "disconnect-cloudflare", "connect-tailscale", "disconnect-tailscale",
                 "test-vpn", "apply-vpn"):
        fake.answers[name] = None
    monkeypatch.setattr(access, "helper", fake)
    return fake


@pytest.fixture
def helper(monkeypatch: pytest.MonkeyPatch) -> FakeHelper:
    fake = FakeHelper()
    fake.answers = {"status": {"ok": True, "snapshot": {}}, "access-status": {"compose": True}}
    monkeypatch.setattr(access, "helper", fake)
    return fake


def card(answer: Any, name: str) -> dict[str, Any]:
    body = answer.json() if hasattr(answer, "json") else answer
    return next(c for c in body["cards"] if c["name"] == name)


def snapshot(**parts: Any) -> dict[str, Any]:
    """The helper's ``status`` answer is its snapshot under "snapshot" (clearstream_helper.Helper.handle)."""
    return {"ok": True, "snapshot": parts}


def files_of(client: TestClient) -> access.Access:
    return access.of(client.app.state.cs)


def assert_0600(path: Path) -> None:
    assert stat.S_IMODE(path.stat().st_mode) == 0o600, path
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700, path.parent


# --------------------------------------------------------------------------------------------- Cloudflare Tunnel
def test_cloudflare_card_off_set_connecting_connected_degraded_off(authed: TestClient, helper: FakeHelper,
                                                                    upstream: Upstream,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    assert card(authed.get("/api/admin/access"), "cloudflare") == {
        "name": "cloudflare", "state": "off", "outside": False, "words": "Off.", "address": "", "actions": ["connect"],
        "token_set": False}
    assert authed.post("/api/admin/access/cloudflare/connect").status_code == 409  # no token yet
    # The dashboard's whole install line is accepted, and only the token kept, in its own folder (#378 B1).
    saved = authed.put("/api/admin/access/cloudflare", json={"token": f"sudo cloudflared service install {CF_TOKEN}"})
    assert saved.status_code == 200, saved.text
    assert card(saved, "cloudflare")["token_set"] is True
    path = files_of(authed).path(access.CF_TOKEN)
    assert path.read_text().strip() == CF_TOKEN and path.parent.name == "cloudflare"
    assert_0600(path)
    # A helper with no Compose file here: Connect answers the command to run by hand, and writes nothing (S3, S4).
    helper.answers["connect-cloudflare"] = {"ok": False, "error": "not_configured", "words": "not set up here"}
    pressed = authed.post("/api/admin/access/cloudflare/connect")
    assert pressed.json()["manual"] == "docker compose --profile cloudflare up -d cloudflared"
    assert (pressed.json()["done"], card(pressed, "cloudflare")["state"]) == (False, "off")
    assert "cloudflare_on" not in files_of(authed).state()
    # The helper says no (its cap): 409 in its words, nothing written.
    helper.answers["connect-cloudflare"] = {"ok": False, "error": "limited", "words": "6 restarts in the last hour"}
    refused = authed.post("/api/admin/access/cloudflare/connect")
    assert refused.status_code == 409 and "6 restarts" in refused.json()["detail"]
    assert "cloudflare_on" not in files_of(authed).state()
    # Taken: Connecting…, then Connected once cloudflared's /ready answers.
    helper.answers["connect-cloudflare"] = {"ok": True, "accepted": True}
    assert card(authed.post("/api/admin/access/cloudflare/connect"), "cloudflare")["state"] == "starting"
    upstream.routes["cloudflared/ready"] = lambda r: httpx.Response(200, json={"status": 200,
                                                                              "readyConnections": 4})
    assert card(authed.get("/api/admin/access"), "cloudflare") == {
        "name": "cloudflare", "state": "connected", "outside": False, "words": "Connected. 4 links to Cloudflare.",
        "address": "", "actions": ["disconnect"], "token_set": True}
    access.saw("cloudflare", "films.example.org")
    assert card(authed.get("/api/admin/access"), "cloudflare")["address"] == "https://films.example.org"
    # B1: a replaced token while it runs is the one it runs with: the helper recreates it (connect, --force-recreate).
    asked = helper.asked.count("connect-cloudflare")
    assert authed.put("/api/admin/access/cloudflare", json={"token": CF_TOKEN}).json()["done"] is True
    assert helper.asked.count("connect-cloudflare") == asked + 1
    assert authed.put("/api/admin/access/cloudflare", json={"token": None}).status_code == 409  # Disconnect first
    # Not linked, long after Connect: not working, with Connect and Disconnect.
    upstream.routes["cloudflared/ready"] = lambda r: httpx.Response(503, json={"readyConnections": 0})
    monkeypatch.setattr(access, "STARTING", 0.0)
    broken = card(authed.get("/api/admin/access"), "cloudflare")
    assert broken["state"] == "degraded" and "token" in broken["words"]
    assert broken["actions"] == ["connect", "disconnect"]
    off = authed.post("/api/admin/access/cloudflare/disconnect")
    assert off.json()["done"] is True and files_of(authed).state()["cloudflare_on"] is False
    upstream.routes["cloudflared/ready"] = lambda r: (_ for _ in ()).throw(httpx.ConnectError("gone"))
    access._seen.clear()
    assert card(authed.get("/api/admin/access"), "cloudflare")["state"] == "off"
    assert authed.put("/api/admin/access/cloudflare", json={"token": "not a token"}).status_code == 422
    assert authed.put("/api/admin/access/cloudflare", json={"token": None}).status_code == 200
    assert not path.exists()


def test_a_slow_helper_is_progress_never_run_it_by_hand(authed: TestClient, monkeypatch: pytest.MonkeyPatch,
                                                         upstream: Upstream) -> None:
    """The lead (#377's async actions): an action may run minutes; a helper that took the request but didn't answer
    within the app's wait is "Connecting…", and the card polls access-status. Only a missing helper is "no helper"."""
    import sys
    import types

    class HelperUnavailable(RuntimeError):
        pass

    asked: list[str] = []
    mode = {"fail": "TimeoutError"}

    async def ask_helper(settings: Any, action: str, timeout: float) -> dict[str, Any]:
        asked.append(action)
        if action == "status":
            return {"ok": True, "snapshot": {}}
        if action == "access-status":
            return {"ok": True, "snapshot": {"compose": True}}
        raise HelperUnavailable(mode["fail"])

    fake = types.ModuleType("app.hosthealth")
    fake.HelperUnavailable, fake.ask_helper = HelperUnavailable, ask_helper  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "app.hosthealth", fake)
    authed.put("/api/admin/access/cloudflare", json={"token": CF_TOKEN})
    pressed = authed.post("/api/admin/access/cloudflare/connect")
    assert pressed.status_code == 200 and "manual" not in pressed.json() and pressed.json()["done"] is True
    assert (card(pressed, "cloudflare")["state"], card(pressed, "cloudflare")["words"]) == ("starting", "Connecting…")
    assert "connect-cloudflare" in asked
    # Gone entirely (refused connection): that is "no helper", and nothing is written.
    files_of(authed).note(cloudflare_on=False, cloudflare_at=0)
    mode["fail"] = "ConnectionRefusedError"
    assert authed.post("/api/admin/access/cloudflare/connect").json().get("manual")


def test_the_card_follows_the_helper_s_background_job(authed: TestClient, helper: FakeHelper,
                                                      upstream: Upstream) -> None:
    """Progress comes from the helper's own job (access-status → last_action), whoever pressed and however long it
    takes: running → "Connecting…" / "Switching…" (and the page keeps polling); failed → why; done → the real state."""
    now = time.time()
    helper.answers["access-status"] = {"compose": True, "last_action": {"action": "connect-tailscale", "running": True,
                                                                        "at": now}}
    found = card(authed.get("/api/admin/access"), "tailscale")
    assert (found["state"], found["words"], found["actions"]) == ("starting", "Connecting…", [])
    helper.answers["access-status"] = {"compose": True, "last_action": {
        "action": "connect-tailscale", "running": False, "ok": False, "words": "failed (exit 1)", "at": now}}
    found = card(authed.get("/api/admin/access"), "tailscale")
    assert (found["state"], found["words"]) == ("degraded", "Couldn’t connect: failed (exit 1).")
    assert found["actions"] == ["connect"]
    upstream.routes["tailscale/healthz"] = lambda r: httpx.Response(200, text="ok")
    helper.answers["access-status"] = {"compose": True, "last_action": {
        "action": "connect-tailscale", "running": False, "ok": True, "words": "done", "at": now}}
    assert card(authed.get("/api/admin/access"), "tailscale")["state"] == "connected"
    # An old job (past the limit) says nothing.
    helper.answers["access-status"] = {"compose": True, "last_action": {
        "action": "connect-cloudflare", "running": True, "at": now - access.STARTING - 1}}
    assert card(authed.get("/api/admin/access"), "cloudflare")["state"] == "off"
    # The VPN's switch: in progress, no Test or Switch meanwhile; then a failure says so.
    helper.answers["status"] = snapshot(containers={"clearstream-gluetun": {"status": "restarting", "health": None}})
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True,
                                       "last_action": {"action": "apply-vpn", "running": True, "at": now}}
    vpn = card(authed.get("/api/admin/access"), "vpn")
    assert vpn["state"] == "starting" and vpn["words"].startswith("Switching the VPN")
    assert (vpn["can_test"], vpn["can_switch"]) == (False, False)
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True, "last_action": {
        "action": "apply-vpn", "running": False, "ok": False, "words": "failed (exit 1)", "at": now}}
    assert card(authed.get("/api/admin/access"), "vpn")["words"].startswith("Couldn’t switch the VPN: failed (exit 1).")


def test_without_a_helper_a_door_is_unknown_and_never_offers_a_second_tunnel(authed: TestClient,
                                                                             no_helper: FakeHelper) -> None:
    """#378 S7: after a deploy or a quiet night production's visits are forgotten; without the helper the card can't
    tell "off" from "set up by hand", so it says unknown and offers no Connect (and the route refuses)."""
    authed.put("/api/admin/access/cloudflare", json={"token": CF_TOKEN})
    authed.put("/api/admin/access/tailscale", json={"authkey": TS_KEY})
    view = authed.get("/api/admin/access").json()
    for name in ("cloudflare", "tailscale"):
        assert (card(view, name)["state"], card(view, name)["actions"]) == ("unknown", []), name
        assert authed.post(f"/api/admin/access/{name}/connect").status_code == 409
    assert card(view, "vpn")["state"] == "unknown"
    assert (card(view, "vpn")["can_test"], card(view, "vpn")["can_switch"]) == (False, False)
    assert not [a for a in no_helper.asked if a not in ("status", "access-status")]
    state = files_of(authed).state()
    assert "cloudflare_on" not in state and "tailscale_on" not in state


def test_production_s_own_tunnel_shows_as_set_up_outside_and_is_never_stopped(authed: TestClient,
                                                                             helper: FakeHelper) -> None:
    """Production: cloudflared is a systemd user unit the helper's snapshot reports. The card says so, and nothing in
    Clearstream offers to stop or restart it."""
    helper.answers["status"] = snapshot(tunnel={"active": "active", "connections": 4})
    found = card(authed.get("/api/admin/access"), "cloudflare")
    assert (found["state"], found["outside"], found["words"]) == (
        "outside", True, "Connected (set up outside Clearstream).")
    assert authed.post("/api/admin/access/cloudflare/disconnect").status_code == 409
    helper.answers["status"] = snapshot(tunnel={"active": "active", "connections": 0})
    assert card(authed.get("/api/admin/access"), "cloudflare")["state"] == "degraded"
    assert not [a for a in helper.asked if a not in ("status", "access-status")]  # only reads, ever


def test_without_a_helper_a_visit_through_cloudflare_says_set_up_outside(authed: TestClient,
                                                                        no_helper: FakeHelper) -> None:
    access.saw("cloudflare", "clearstream.example.net")
    found = card(authed.get("/api/admin/access"), "cloudflare")
    assert found["state"] == "outside" and found["address"] == "https://clearstream.example.net"
    assert found["words"].startswith("Connected (set up outside Clearstream). Last visit")


def test_the_door_record_holds_no_account_or_path() -> None:
    for odd in ("a@evil.example", "evil.example/path", "x y.example", "-bad.example", "192.168.1.5"):
        access.saw("cloudflare", odd)  # only a plain host name is ever kept (the desk's nit)
    assert access._seen == {}
    access.saw("cloudflare", "Films.Example.org")
    access.saw("lan", "192.168.1.5:8001")  # not a way in from outside: never recorded
    access.saw("local", "localhost")
    assert set(access._seen) == {"cloudflare"}
    when, host = access._seen["cloudflare"]
    assert isinstance(when, float) and host == "films.example.org"
    assert access.seen("cloudflare", time.time() + access.SEEN_FRESH + 1) is None  # a stale visit says nothing


def test_the_proxy_listener_records_the_door_it_saw() -> None:
    """Fail-before: serve.ProxyPortOnly recorded no door, so an outside set-up was invisible without the helper."""
    from app.serve import ProxyPortOnly

    async def app(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    wrapped = ProxyPortOnly(app, trusted="127.0.0.1", proxy_port=8000)
    sent: list[Any] = []

    async def send(message: Any) -> None:
        sent.append(message)

    async def receive() -> Any:
        return {"type": "http.request", "body": b""}

    import asyncio

    scope = {"type": "http", "server": ("127.0.0.1", 8000), "client": ("127.0.0.1", 5000), "scheme": "http",
             "path": "/api/x", "headers": [(b"host", b"box.tail1234.ts.net:8451")], "method": "GET",
             "query_string": b""}
    asyncio.run(wrapped(scope, receive, send))
    assert access.seen("tailnet")[1] == "box.tail1234.ts.net:8451"
    assert "/api/x" not in json.dumps(access._seen)


# --------------------------------------------------------------------------------------------- Tailscale
def test_tailscale_card_key_private_by_default_funnel_connect_and_name(authed: TestClient, helper: FakeHelper,
                                                                       upstream: Upstream) -> None:
    assert card(authed.get("/api/admin/access"), "tailscale")["state"] == "off"
    assert authed.put("/api/admin/access/tailscale", json={"authkey": "hunter2"}).status_code == 422
    saved = authed.put("/api/admin/access/tailscale", json={"authkey": TS_KEY})
    assert saved.status_code == 200 and card(saved, "tailscale")["key_set"] is True
    files = files_of(authed)
    assert_0600(files.path(access.TS_KEY))
    serve = json.loads(files.path(access.TS_SERVE).read_text())
    assert serve["AllowFunnel"] == {"${TS_CERT_DOMAIN}:443": False}  # the tailnet only, unless asked
    assert serve["Web"]["${TS_CERT_DOMAIN}:443"]["Handlers"]["/"]["Proxy"] == "http://app:8000"
    pressed = authed.post("/api/admin/access/tailscale/connect")
    assert pressed.json()["done"] is True and "connect-tailscale" in helper.asked
    upstream.routes["tailscale/healthz"] = lambda r: httpx.Response(200, text="ok")
    helper.answers["access-status"] = {"compose": True, "tailscale_name": "clearstream.tail1234.ts.net"}
    found = card(authed.get("/api/admin/access"), "tailscale")
    assert (found["state"], found["address"], found["words"]) == (
        "connected", "https://clearstream.tail1234.ts.net", "Connected. Open to your tailnet only.")
    public = authed.put("/api/admin/access/tailscale", json={"public": True})
    assert card(public, "tailscale")["public"] is True
    assert json.loads(files.path(access.TS_SERVE).read_text())["AllowFunnel"] == {"${TS_CERT_DOMAIN}:443": True}
    assert "anyone with the link" in card(public, "tailscale")["words"]
    # B1: back to "Your tailnet only" is what the file in the bound folder says (the sidecar reads that folder).
    private = authed.put("/api/admin/access/tailscale", json={"public": False})
    assert card(private, "tailscale")["public"] is False
    assert json.loads(files.path(access.TS_SERVE).read_text())["AllowFunnel"] == {"${TS_CERT_DOMAIN}:443": False}
    assert files.path(access.TS_SERVE).parent == files.path(access.TS_KEY).parent == files.path("tailscale")
    helper.answers["access-status"] = {"compose": True, "tailscale_name": "evil name; rm -rf"}
    assert card(authed.get("/api/admin/access"), "tailscale")["address"] == ""  # only a tailnet name is shown
    authed.post("/api/admin/access/tailscale/disconnect")
    assert "disconnect-tailscale" in helper.asked


def test_production_s_own_tailscale_serve_shows_as_set_up_outside(authed: TestClient, helper: FakeHelper) -> None:
    helper.answers["status"] = snapshot(tailscale={"state": "Running", "online": True})
    helper.answers["access-status"] = {"compose": False, "outside_serve": "https://box.tail1234.ts.net:8451"}
    found = card(authed.get("/api/admin/access"), "tailscale")
    assert (found["state"], found["outside"], found["address"]) == ("outside", True,
                                                                     "https://box.tail1234.ts.net:8451")
    assert authed.post("/api/admin/access/tailscale/disconnect").status_code == 409
    helper.answers["status"] = snapshot(tailscale={"state": "Stopped", "online": False})
    assert card(authed.get("/api/admin/access"), "tailscale")["state"] == "degraded"


# --------------------------------------------------------------------------------------------- gluetun's env
def test_gluetun_env_for_three_providers_and_a_custom_conf_names_no_secret() -> None:
    mullvad = access.vpn_config({"provider": "mullvad", "fields": {"private_key": WG_A,
                                                                   "addresses": "10.99.1.2/32, fc00:bbbb::2/128"},
                                 "countries": "Sweden, Netherlands"})
    env, secrets = access.gluetun_env(mullvad)
    assert env == {"VPN_SERVICE_PROVIDER": "mullvad", "VPN_TYPE": "wireguard",
                   "WIREGUARD_PRIVATE_KEY_SECRETFILE": "/run/secrets/clearstream-vpn/wireguard_private_key",
                   "WIREGUARD_ADDRESSES_SECRETFILE": "/run/secrets/clearstream-vpn/wireguard_addresses",
                   "SERVER_COUNTRIES": "Sweden, Netherlands", "VPN_PORT_FORWARDING": "off"}
    assert secrets == {"wireguard_private_key": WG_A, "wireguard_addresses": "10.99.1.2/32"}  # IPv6 is off

    proton = access.vpn_config({"provider": "protonvpn", "type": "openvpn", "forward": True,
                                "fields": {"user": "someone+pmp", "password": OVPN_PASSWORD}})
    env, secrets = access.gluetun_env(proton)
    assert env == {"VPN_SERVICE_PROVIDER": "protonvpn", "VPN_TYPE": "openvpn",
                   "OPENVPN_USER_SECRETFILE": "/run/secrets/clearstream-vpn/openvpn_user",
                   "OPENVPN_PASSWORD_SECRETFILE": "/run/secrets/clearstream-vpn/openvpn_password",
                   "VPN_PORT_FORWARDING": "on", "PORT_FORWARD_ONLY": "on"}
    assert secrets == {"openvpn_user": "someone+pmp", "openvpn_password": OVPN_PASSWORD}

    air = access.vpn_config({"provider": "airvpn", "forward": True, "ports": "51234, 51235",
                             "fields": {"private_key": WG_A, "addresses": "10.128.0.9", "preshared_key": WG_PSK}})
    env, secrets = access.gluetun_env(air)
    assert env["VPN_PORT_FORWARDING"] == "off"  # AirVPN's ports are fixed in its client area, not asked for
    assert env["FIREWALL_VPN_INPUT_PORTS"] == "51234,51235"
    assert env["WIREGUARD_PRESHARED_KEY_SECRETFILE"].endswith("/wireguard_preshared_key")
    assert secrets["wireguard_addresses"] == "10.128.0.9/32"

    conf = (f"[Interface]\nPrivateKey = {WG_B}\nAddress = 10.2.0.2/32, fd00::2/128\nDNS = 10.2.0.1\n\n"
            f"[Peer]\nPublicKey = {WG_PUB}\nPresharedKey = {WG_PSK}\nAllowedIPs = 0.0.0.0/0, ::/0\n"
            "Endpoint = 185.159.157.1:51820\n")
    custom = access.vpn_config({"wireguard_conf": conf})
    env, secrets = access.gluetun_env(custom)
    assert env == {"VPN_SERVICE_PROVIDER": "custom", "VPN_TYPE": "wireguard",
                   "WIREGUARD_PRIVATE_KEY_SECRETFILE": "/run/secrets/clearstream-vpn/wireguard_private_key",
                   "WIREGUARD_ADDRESSES_SECRETFILE": "/run/secrets/clearstream-vpn/wireguard_addresses",
                   "WIREGUARD_PRESHARED_KEY_SECRETFILE": "/run/secrets/clearstream-vpn/wireguard_preshared_key",
                   "WIREGUARD_ENDPOINT_IP": "185.159.157.1", "WIREGUARD_ENDPOINT_PORT": "51820",
                   "WIREGUARD_PUBLIC_KEY": WG_PUB, "VPN_PORT_FORWARDING": "off"}
    assert secrets == {"wireguard_private_key": WG_B, "wireguard_addresses": "10.2.0.2/32",
                       "wireguard_preshared_key": WG_PSK}
    for env_ in (access.gluetun_env(c)[0] for c in (mullvad, proton, air, custom)):
        text = access.env_text(env_)
        assert not any(s in text for s in SECRETS if s != WG_PUB)


def test_a_conf_with_two_peers_takes_the_first_peer_whole() -> None:
    """The desk's nit: never one peer's key with another's endpoint or preshared key."""
    conf = (f"[Interface]\nPrivateKey = {WG_A}\nAddress = 10.2.0.2/32\n"
            f"[Peer]\nPublicKey = {WG_PUB}\nEndpoint = 185.159.157.1:51820\n"
            f"[Peer]\nPublicKey = {WG_B}\nPresharedKey = {WG_PSK}\nEndpoint = 185.159.157.2:51820\n")
    found = access.parse_wireguard_conf(conf)
    assert (found["public_key"], found["endpoint_ip"]) == (WG_PUB, "185.159.157.1") and "preshared_key" not in found


def test_every_provider_in_the_list_makes_a_valid_env() -> None:
    """Not one provider is special: each one's first type, with its fields, gives gluetun's variables."""
    for pid, spec in access.PROVIDERS.items():
        fields = ({"private_key": WG_A, "addresses": "192.168.1.2/32"} if spec.types[0] == "wireguard"
                  else {"user": "u", "password": "p"})
        env, _ = access.gluetun_env(access.vpn_config({"provider": pid, "fields": fields}))
        assert env["VPN_SERVICE_PROVIDER"] == pid and env["VPN_TYPE"] == spec.types[0]


@pytest.mark.parametrize("change, said", [
    ({"provider": "mullvad", "fields": {"private_key": WG_A + "\nVPN_SERVICE_PROVIDER=x", "addresses": "192.168.1.2"}},
     "characters"),
    ({"provider": "mullvad", "fields": {"private_key": "short", "addresses": "192.168.1.2"}}, "44 characters"),
    ({"provider": "mullvad", "type": "openvpn", "fields": {}}, "WireGuard only"),
    ({"provider": "nope"}, "Pick your VPN provider"),
    ({"provider": "airvpn", "forward": True, "fields": {"private_key": WG_A, "addresses": "192.168.1.2"}},
     "Type the port"),
    ({"provider": "mullvad", "countries": "Sweden\nFIREWALL=off", "fields": {}}, "characters"),
    ({"wireguard_conf": "[Interface]\nPrivateKey = x\n"}, "missing"),
    ({"wireguard_conf": f"[Interface]\nPrivateKey={WG_A}\nAddress=192.168.1.2/32\n[Peer]\nPublicKey={WG_PUB}\n"
                        "Endpoint=vpn.example.com:51820\n"}, "IPv4 address"),
])
def test_a_bad_vpn_set_up_is_refused_in_plain_words(change: dict[str, Any], said: str) -> None:
    with pytest.raises(access.Invalid, match=said):
        access.vpn_config(change)


# --------------------------------------------------------------------------------------------- the VPN card
def test_no_gluetun_env_and_a_refused_gluetun_say_vpn_not_configured(authed: TestClient, helper: FakeHelper) -> None:
    """Fail closed, as the page says it (the lead, day 31): the compose's guard refused gluetun, or there is none."""
    helper.answers["status"] = snapshot(containers={"clearstream-gluetun": {"status": "restarting", "health": None}})
    helper.answers["access-status"] = {"compose": True, "live_vpn": {"refused": True}}
    found = card(authed.get("/api/admin/access"), "vpn")
    assert (found["state"], found["words"]) == ("unconfigured", access.NOT_CONFIGURED)
    assert found["words"].startswith("VPN not configured")
    rows = {r["id"]: r for r in authed.get("/api/admin/access/health").json()["rows"]}
    assert rows["connector-vpn"] == {"id": "connector-vpn", "name": "VPN", "state": "look",
                                     "words": access.NOT_CONFIGURED}
    helper.answers["status"] = snapshot(containers={"clearstream-gluetun": {"status": "missing", "health": None}})
    helper.answers["access-status"] = {"compose": True}
    assert card(authed.get("/api/admin/access"), "vpn")["state"] == "unconfigured"
    # Set up outside and merely down (production's gluetun crashing): not "not configured".
    helper.answers["status"] = snapshot(containers={"clearstream-gluetun": {"status": "exited", "health": None}})
    helper.answers["access-status"] = {"compose": False, "live_vpn": {"provider": "mullvad", "type": "wireguard",
                                                                      "forwarding": False}}
    assert card(authed.get("/api/admin/access"), "vpn")["state"] == "degraded"


def test_vpn_save_test_and_apply_with_a_presence_warning(authed: TestClient, helper: FakeHelper,
                                                         tmp_path: Path) -> None:
    helper.answers["status"] = snapshot(containers={"clearstream-gluetun": {"status": "running",
                                                                            "health": "healthy"}})
    found = card(authed.get("/api/admin/access"), "vpn")
    assert (found["state"], found["outside"]) == ("outside", True)  # production's own gluetun: shown, untouched
    # The lead (day 31): say plainly what a VPN set up by hand runs, as the helper read it: Mullvad, WireGuard, no forwarding.
    helper.answers["access-status"] = {"compose": False, "live_vpn": {"provider": "mullvad", "type": "wireguard",
                                                                      "forwarding": False}}
    assert card(authed.get("/api/admin/access"), "vpn")["words"] == (
        "Connected (set up outside Clearstream). Mullvad over WireGuard, no port forwarding.")
    helper.answers["access-status"] = {"compose": True, "live_vpn": {"provider": "rm -rf", "type": "x"}}
    assert card(authed.get("/api/admin/access"), "vpn")["words"] == "Connected (set up outside Clearstream)."
    helper.answers["access-status"] = {"compose": True}
    assert authed.post("/api/admin/access/vpn/test").status_code == 409  # nothing saved yet
    saved = authed.put("/api/admin/access/vpn", json={"provider": "protonvpn", "type": "wireguard", "forward": True,
                                                       "fields": {"private_key": WG_A}})
    assert saved.status_code == 200, saved.text
    assert card(saved, "vpn")["candidate"]["label"] == "Proton VPN"
    files = files_of(authed)
    assert_0600(files.path(access.CANDIDATE, "wireguard_private_key"))
    assert_0600(files.path(access.CANDIDATE, access.GLUETUN_ENV))
    assert not files.path(access.LIVE, access.GLUETUN_ENV).exists()  # saving never changes the VPN in use
    tested = authed.post("/api/admin/access/vpn/test")
    assert tested.json()["done"] is True and helper.asked.count("test-vpn") == 1
    assert authed.post("/api/admin/access/vpn/test").json()["done"] is True  # within TEST_EVERY: not asked again
    assert helper.asked.count("test-vpn") == 1
    fp = files.state()["vpn_candidate"]["config"]
    assert fp == access.config_fingerprint(files.path(access.CANDIDATE)) == connector_actions.config_fingerprint(
        files.path(access.CANDIDATE))  # the app and the helper name a set-up the same way
    passed = {"ok": True, "country": "Switzerland", "forwarded_port": 51413, "error": None, "config": fp}
    helper.answers["access-status"] = {"compose": True, "vpn_test": passed}
    assert card(authed.get("/api/admin/access"), "vpn")["test"]["forwarded_port"] == 51413
    # #378 re-review 6: a pass of another set-up (an older Save) says nothing about this one.
    helper.answers["access-status"] = {"compose": True, "vpn_test": {**passed, "config": "0" * 16}}
    assert card(authed.get("/api/admin/access"), "vpn")["test"] is None
    helper.answers["access-status"] = {"compose": True, "vpn_test": passed}
    # #378 S1: the running VPN wasn't created from the helper's Compose file (production's: the stale checkout):
    # no Switch, a 409, and the live files stay as they were.
    outside = card(authed.get("/api/admin/access"), "vpn")
    assert (outside["state"], outside["can_switch"], outside["can_test"]) == ("outside", False, True)
    assert authed.post("/api/admin/access/vpn/apply", json={"confirm": True}).status_code == 409
    assert "apply-vpn" not in helper.asked and not files.path(access.LIVE, access.GLUETUN_ENV).exists()
    # S2: the outside VPN's own key (the helper's fingerprint of what the running gluetun reads): Test refuses.
    helper.answers["access-status"] = {"compose": True, "live_key_hash": access.key_hash(WG_A)}
    same = card(authed.get("/api/admin/access"), "vpn")
    assert (same["same_key"], same["can_test"]) == (True, False)
    assert authed.post("/api/admin/access/vpn/test").status_code == 409
    # Made from the helper's own Compose file and reading gluetun.env: Switch is ready once THIS set-up passed.
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True, "vpn_test": {**passed, "config": "1" * 16}}
    assert card(authed.get("/api/admin/access"), "vpn")["switch_ready"] is False
    refused = authed.post("/api/admin/access/vpn/apply", json={"confirm": True})
    assert refused.status_code == 409 and "Test this set-up first" in refused.json()["detail"]
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True, "vpn_test": passed}
    managed = card(authed.get("/api/admin/access"), "vpn")
    assert (managed["state"], managed["can_switch"], managed["switch_ready"], managed["words"]) == (
        "connected", True, True, "Connected.")
    # Someone is watching: Apply answers how many (never who or what) and acts only on confirm.
    state = authed.app.state.cs
    with state.db.connect() as conn:
        media_id = conn.execute("SELECT id FROM media LIMIT 1").fetchone()
        if media_id is None:
            state.indexer.scan()
            media_id = conn.execute("SELECT id FROM media LIMIT 1").fetchone()
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES('someone', ?, 10, 100, ?)", (media_id["id"], time.time()))
    asked = authed.post("/api/admin/access/vpn/apply", json={})
    assert asked.json()["confirm"].startswith("1 person is watching.")
    # What restarts, and for how long, before any press (the lead, day 31).
    for words in (asked.json()["confirm"], card(asked, "vpn")["restarts"]):
        assert all(w in words for w in ("downloads", "engine", "search index", "1–2 minutes"))
    assert "apply-vpn" not in helper.asked and not files.path(access.LIVE, access.GLUETUN_ENV).exists()
    applied = authed.post("/api/admin/access/vpn/apply", json={"confirm": True})
    assert applied.json()["done"] is True and "apply-vpn" in helper.asked
    assert_0600(files.path(access.LIVE, access.GLUETUN_ENV))
    assert files.path(access.LIVE, "wireguard_private_key").read_text().strip() == WG_A
    assert "VPN_SERVICE_PROVIDER=protonvpn" in files.path(access.LIVE, access.GLUETUN_ENV).read_text()
    # re-review 3: taken is not done. vpn_live waits for the helper's word that the switch worked.
    assert files.state()["vpn_pending"]["label"] == "Proton VPN" and not files.state().get("vpn_live")
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True, "vpn_test": passed,
                                       "live_vpn": {"provider": "protonvpn", "type": "wireguard", "forwarding": True},
                                       "last_action": {"action": "apply-vpn", "running": False, "ok": True,
                                                       "words": "done", "at": time.time()}}
    now = card(authed.get("/api/admin/access"), "vpn")
    assert (now["state"], now["outside"], now["words"]) == ("connected", False, "Connected through Proton VPN.")
    assert files.state()["vpn_live"]["label"] == "Proton VPN" and files.state()["vpn_pending"] is None
    assert not list(files.path(access.PREVIOUS).glob("*"))  # the kept set-up is gone once the switch worked
    # A gluetun.env alone never claims a connection: without the helper's word that it made the VPN, it's outside.
    files.note(vpn_switch_at=0)  # (past the switch's progress window)
    helper.answers["access-status"] = {"compose": True}
    assert card(authed.get("/api/admin/access"), "vpn")["state"] == "outside"
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True}
    # The same key as the live tunnel: Test refuses (one key used twice at once can drop the live tunnel).
    assert card(authed.get("/api/admin/access"), "vpn")["same_key"] is True
    refused = authed.post("/api/admin/access/vpn/test")
    assert refused.status_code == 409 and "drop" in refused.json()["detail"]


def test_a_failed_switch_puts_the_previous_set_up_back(authed: TestClient, helper: FakeHelper) -> None:
    """#378 re-review 3: a background switch that fails leaves neither the new files nor a "Connected through" claim:
    the set-up that worked is back for gluetun's next start, and vpn_live never names the one that failed."""
    files = files_of(authed)
    access._write(files.path(access.LIVE, access.GLUETUN_ENV), "CLEARSTREAM_VPN=1\nVPN_SERVICE_PROVIDER=mullvad\n")
    access._write(files.path(access.LIVE, "wireguard_private_key"), WG_B + "\n")
    helper.answers["status"] = snapshot(containers={"clearstream-gluetun": {"status": "running", "health": "healthy"}})
    authed.put("/api/admin/access/vpn", json={"provider": "protonvpn", "type": "wireguard",
                                              "fields": {"private_key": WG_A}})
    passed = {"ok": True, "country": "Switzerland", "forwarded_port": None, "error": None,
              "config": files.state()["vpn_candidate"]["config"]}
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True, "vpn_test": passed}
    assert authed.post("/api/admin/access/vpn/apply", json={"confirm": True}).json()["done"] is True
    assert "protonvpn" in files.path(access.LIVE, access.GLUETUN_ENV).read_text()
    # #386 B1: put back only because gluetun was created before the press (the switch never reached it).
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True, "vpn_test": passed, "last_action": {
        "action": "apply-vpn", "running": False, "ok": False, "words": "failed (exit 1)", "at": time.time()},
        "gluetun_created": files.state()["vpn_switch_at"] - 3600}
    after = card(authed.get("/api/admin/access"), "vpn")
    assert after["words"].startswith("Couldn’t switch the VPN: failed (exit 1). The set-up that worked before stays")
    assert "VPN_SERVICE_PROVIDER=mullvad" in files.path(access.LIVE, access.GLUETUN_ENV).read_text()
    assert files.path(access.LIVE, "wireguard_private_key").read_text().strip() == WG_B
    state = files.state()
    assert state["vpn_pending"] is None and not state.get("vpn_live") and state.get("vpn_switch_failed")


def test_a_test_result_is_stale_after_its_limit_and_names_its_set_up() -> None:
    """re-review 5 and 6: "Testing…" never sticks (a test still running past TEST_STALE reads as stopped), and a
    result counts only for the set-up it names."""
    candidate = {"config": "a" * 16}
    now = time.time()
    assert access.this_test({"running": True, "at": now - 10}, candidate, now) == {"running": True}
    assert access.this_test({"running": True, "at": now - access.TEST_STALE - 1}, candidate, now) == {
        "ok": False, "error": "stale"}
    assert access.this_test({"ok": True, "config": "a" * 16}, candidate, now)["ok"] is True
    assert access.this_test({"ok": True, "config": "b" * 16}, candidate, now) is None
    assert access.this_test({"ok": True}, candidate, now) is None  # an old helper's result names no set-up
    assert access.this_test({"ok": True, "config": "a" * 16}, None, now) is None


def test_a_new_set_up_leaves_no_old_secret_file_behind(authed: TestClient, no_helper: FakeHelper) -> None:
    authed.put("/api/admin/access/vpn", json={"provider": "airvpn", "fields": {
        "private_key": WG_A, "addresses": "192.168.1.2", "preshared_key": WG_PSK}})
    files = files_of(authed)
    assert files.path(access.CANDIDATE, "wireguard_preshared_key").exists()
    authed.put("/api/admin/access/vpn", json={"provider": "nordvpn", "type": "openvpn",
                                              "fields": {"user": "u", "password": OVPN_PASSWORD}})
    assert not files.path(access.CANDIDATE, "wireguard_preshared_key").exists()
    assert not files.path(access.CANDIDATE, "wireguard_private_key").exists()


# --------------------------------------------------------------------------------------------- secrets, roles
def test_secrets_never_come_back_in_answers_logs_or_the_database(authed: TestClient, helper: FakeHelper,
                                                                 caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    answers = [
        authed.put("/api/admin/access/cloudflare", json={"token": CF_TOKEN}),
        authed.put("/api/admin/access/tailscale", json={"authkey": TS_KEY}),
        authed.put("/api/admin/access/vpn", json={"provider": "windscribe", "fields": {
            "private_key": WG_B, "addresses": "10.1.1.1/32", "preshared_key": WG_PSK}}),
        authed.put("/api/admin/access/vpn", json={"provider": "privatevpn", "type": "openvpn",
                                                  "fields": {"user": "u", "password": OVPN_PASSWORD}}),
        authed.post("/api/admin/access/cloudflare/connect"),
        authed.get("/api/admin/access"),
        authed.get("/api/admin/access/health"),
    ]
    for answer in answers:
        assert answer.status_code == 200, answer.text
        assert not any(s in answer.text for s in SECRETS)
    assert not any(s in caplog.text for s in SECRETS)
    with authed.app.state.cs.db.connect() as conn:
        dumped = "\n".join(conn.iterdump())
        logged = [r[0] for r in conn.execute("SELECT action FROM audit WHERE action LIKE 'access.%'")]
    assert not any(s in dumped for s in SECRETS)
    assert {"access.cloudflare", "access.tailscale", "access.vpn", "access.connect-cloudflare"} <= set(logged)
    assert not any(s in repr(files_of(authed)) for s in SECRETS)
    for path in files_of(authed).root.rglob("*"):
        if path.is_file():
            assert_0600(path)


def test_admin_only_with_csrf_and_a_member_reaches_nothing(authed: TestClient, helper: FakeHelper) -> None:
    """Privacy rule 9: no member sees connector details. Member A/B: what a member tries changes nothing and costs no
    helper call; the administrator's answers are the same before and after."""
    authed.put("/api/admin/access/cloudflare", json={"token": CF_TOKEN})
    before = authed.get("/api/admin/access").json()
    asked = len(helper.asked)
    create(authed, "kid")
    kid = member(authed, "kid")
    calls = [("get", "/api/admin/access", None), ("get", "/api/admin/access/health", None),
             ("put", "/api/admin/access/cloudflare", {"token": None}),
             ("post", "/api/admin/access/cloudflare/connect", None),
             ("post", "/api/admin/access/cloudflare/disconnect", None),
             ("put", "/api/admin/access/tailscale", {"authkey": TS_KEY}),
             ("post", "/api/admin/access/tailscale/connect", None),
             ("post", "/api/admin/access/tailscale/disconnect", None),
             ("put", "/api/admin/access/vpn", {"provider": "mullvad", "fields": {}}),
             ("post", "/api/admin/access/vpn/test", None), ("post", "/api/admin/access/vpn/apply", {})]
    for method, path, body in calls:
        answer = getattr(kid, method)(path, **({"json": body} if body is not None else {}))
        assert answer.status_code == 403, (path, answer.status_code)
        assert "cloudflare" not in answer.text.lower() or path.endswith("cloudflare")
    assert len(helper.asked) == asked  # a member's tries never reach the helper
    after = authed.get("/api/admin/access").json()
    assert card(after, "cloudflare")["token_set"] is True and card(after, "tailscale") == card(before, "tailscale")
    # The administrator without the CSRF token: refused too.
    token = authed.headers.pop("X-CSRF-Token")
    try:
        assert authed.put("/api/admin/access/cloudflare", json={"token": None}).status_code == 403
        assert authed.post("/api/admin/access/vpn/apply", json={"confirm": True}).status_code == 403
    finally:
        authed.headers["X-CSRF-Token"] = token
    assert files_of(authed).has(access.CF_TOKEN)


def test_the_health_rows_name_each_connector_s_state(authed: TestClient, helper: FakeHelper) -> None:
    helper.answers["status"] = snapshot(tunnel={"active": "active", "connections": 2},
                                        containers={"clearstream-gluetun": {"status": "running", "health": "unhealthy"}})
    rows = authed.get("/api/admin/access/health").json()["rows"]
    assert rows == [
        {"id": "connector-cloudflare", "name": "Cloudflare Tunnel", "state": "ok",
         "words": "Connected (set up outside Clearstream)."},
        {"id": "connector-tailscale", "name": "Tailscale", "state": "off", "words": "Off."},
        {"id": "connector-vpn", "name": "VPN", "state": "broken",
         "words": "The VPN isn’t connected, so downloads are paused."}]


# --------------------------------------------------------------------------------------------- the allowlist
def test_the_app_asks_the_helper_only_for_allowlisted_names() -> None:
    import asyncio

    with pytest.raises(ValueError):
        asyncio.run(access.helper(object(), "restart-anything"))
    assert set(access.MANUAL) < set(connector_actions.ACTIONS)
    assert not {"test-vpn", "apply-vpn"} & set(access.MANUAL)  # #378 S1: never a command that recreates the VPN
    assert set(connector_actions.ACTIONS) | set(connector_actions.READS) == access.HELPER_ACTIONS
    assert connector_actions.NOT_CONFIGURED == access.NOT_CONFIGURED_CODE == "not_configured"  # S4: one code


async def _answer(found: dict[str, Any]) -> dict[str, Any]:
    return found


class FakeRunner:
    """clearstream_helper.Runner's run(), with its full signature: answers by the command's start."""

    def __init__(self, answers: dict[str, tuple[int, str]] | None = None) -> None:
        self.argvs: list[list[str]] = []
        self.answers = answers or {}

    def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
        self.argvs.append(list(argv))
        joined = " ".join(argv)
        for start, answer in self.answers.items():
            if joined.startswith(start):
                return answer
        return 0, ""


def test_the_helper_refuses_unknown_actions_and_acts_only_with_a_compose_file(tmp_path: Path) -> None:
    runner = FakeRunner()
    assert connector_actions.run("rm -rf /", runner, compose_file="/srv/cs/docker-compose.yml") == (
        False, "not an action")
    assert connector_actions.run("restart-app", runner, compose_file="/srv/cs/docker-compose.yml")[1] == \
        "not an action"
    assert connector_actions.read("connect-cloudflare", runner) == {"error": "unknown action"}
    assert runner.argvs == []
    # Production's helper names no Compose file: every action answers so, and runs nothing.
    for action in connector_actions.ACTIONS:
        assert connector_actions.run(action, runner, compose_file="", state_dir=tmp_path) == (False, "not_configured")
    assert runner.argvs == []


def test_each_helper_action_is_one_fixed_command(tmp_path: Path) -> None:
    label = "docker inspect --format {{index .Config.Labels"
    ts_status = "docker exec clearstream-tailscale tailscale status --json"
    runner = FakeRunner({
        label: (0, "/srv/cs/dc.yml\nVPN=1\nMOUNT=1\nrunning|0\n"),  # made here, reads gluetun.env
        ts_status: (0, '{"Self": {"DNSName": "nas.tail1234.ts.net."}}'),  # avoids 30 s NAME_WAIT real sleep
    })
    compose = ["docker", "compose", "-f", "/srv/cs/dc.yml", "-p", "clearstream"]
    for action, tail, expected in [
        ("connect-cloudflare", ["--profile", "cloudflare", "up", "-d", "--force-recreate",
                                "cloudflared"], "done"),  # B1: a replaced token is the one it runs with
        ("disconnect-cloudflare", ["--profile", "cloudflare", "rm", "-sf", "cloudflared"], "done"),
        ("connect-tailscale", ["--profile", "tailscale", "up", "-d", "--force-recreate",
                               "tailscale"], "nas.tail1234.ts.net"),
        ("disconnect-tailscale", ["--profile", "tailscale", "rm", "-sf", "tailscale"], "done"),
        ("apply-vpn", ["up", "-d", "--force-recreate", "gluetun", "qbittorrent"], "done"),
    ]:
        runner.argvs.clear()
        assert connector_actions.run(action, runner, compose_file="/srv/cs/dc.yml", state_dir=tmp_path,
                                     background=False) == (True, expected)
        assert [a for a in runner.argvs if a[:2] == ["docker", "compose"]] == [compose + tail]
    failing = FakeRunner({"docker compose": (1, "boom")})
    assert connector_actions.run("connect-cloudflare", failing, compose_file="/srv/cs/dc.yml", state_dir=tmp_path,
                                 background=False) == (False, "failed (exit 1)")
    # Several files (the helper's CLEARSTREAM_COMPOSE_FILE, ":"-separated): each one -f.
    assert connector_actions.compose("ps", compose_file="/a.yml:/b.yml")[:6] == ["docker", "compose", "-f", "/a.yml",
                                                                                "-f", "/b.yml"]


def test_apply_vpn_never_recreates_a_gluetun_made_from_another_file(tmp_path: Path) -> None:
    """#378 S1/S5: production's gluetun was created from the stale repository checkout. Even if the app asked, the
    helper's apply-vpn checks gluetun's compose label first and runs nothing."""
    stale = FakeRunner({"docker inspect --format {{index .Config.Labels":
                        (0, "/home/x/projects/clearstream/clearstream-nas/docker-compose.yml\n")})
    assert connector_actions.run("apply-vpn", stale, compose_file="/home/x/.config/clearstream/docker-compose.yml",
                                 state_dir=tmp_path, background=False)[0] is False
    assert not [a for a in stale.argvs if a[:2] == ["docker", "compose"]]
    assert connector_actions.vpn_managed(stale, "/home/x/.config/clearstream/docker-compose.yml") is False
    assert connector_actions.vpn_managed(stale, "") is False
    # #378 re-review 2: the right file, but gluetun defined inline there (no marker, no VPN folder): not managed.
    private = "/home/x/.config/clearstream/docker-compose.yml"
    inline = FakeRunner({"docker inspect --format {{index .Config.Labels": (0, f"{private}\n\n\nrunning|0\n")})
    assert connector_actions.vpn_managed(inline, private) is False
    assert connector_actions.run("apply-vpn", inline, compose_file=private, state_dir=tmp_path,
                                 background=False)[0] is False
    mounted_only = FakeRunner({"docker inspect --format {{index .Config.Labels": (0, f"{private}\n\nMOUNT=1\nrunning|0\n")})
    assert connector_actions.vpn_managed(mounted_only, private) is False
    reads = FakeRunner({"docker inspect --format {{index .Config.Labels": (0, f"{private}\nVPN=1\nMOUNT=1\nrunning|0\n")})
    assert connector_actions.vpn_managed(reads, private) is True
    # A new install's first Switch: the guard stopped it for want of gluetun.env, the folder is mounted: managed.
    first = FakeRunner({"docker inspect --format {{index .Config.Labels": (0, f"{private}\n\nMOUNT=1\nrestarting|78\n")})
    assert connector_actions.vpn_managed(first, private) is True


def test_switch_keeps_qbittorrent_in_a_plain_up_by_writing_the_profile_to_env(tmp_path: Path) -> None:
    """Day 32 (#409 S2): the repository's compose keeps qBittorrent in the vpn profile. After Switch, the install's
    .env says COMPOSE_PROFILES=vpn, so a later `docker compose up -d` that recreates gluetun keeps downloads on."""
    repo = HELPER_DIR.parents[1] / "docker-compose.yml"
    install = tmp_path / "cs"
    install.mkdir()
    dc = install / "docker-compose.yml"
    dc.write_text(repo.read_text())
    env = install / ".env"
    env.write_text("PUID=1000\nCOMPOSE_PROFILES=jellyfin\n")
    env.chmod(0o640)
    # Made from this file and reads Clearstream's gluetun.env (#408's vpn_managed: MANAGED_FORMAT's four lines).
    runner = FakeRunner({"docker inspect --format {{index .Config.Labels": (0, f"{dc}\nVPN=1\nMOUNT=1\nrunning|0\n")})
    assert connector_actions.run("apply-vpn", runner, compose_file=str(dc), state_dir=tmp_path / "s",
                                 background=False) == (True, "done")
    assert env.read_text() == "PUID=1000\nCOMPOSE_PROFILES=jellyfin,vpn\n" and env.stat().st_mode & 0o777 == 0o640
    connector_actions.run("apply-vpn", runner, compose_file=str(dc), state_dir=tmp_path / "s", background=False)
    assert env.read_text() == "PUID=1000\nCOMPOSE_PROFILES=jellyfin,vpn\n", "said once"
    env.unlink()
    assert connector_actions.keep_vpn_profile(str(dc))
    assert env.read_text().splitlines()[-1] == "COMPOSE_PROFILES=vpn" and env.stat().st_mode & 0o777 == 0o600
    # A compose with no such profile (an older one, production's) gets no .env line.
    old = tmp_path / "old"
    old.mkdir()
    (old / "docker-compose.yml").write_text("services:\n  qbittorrent:\n    image: q\n")
    assert connector_actions.keep_vpn_profile(str(old / "docker-compose.yml")) and not (old / ".env").exists()


def test_the_profile_edit_keeps_mode_and_symlink_and_refuses_shapes_it_could_get_wrong(tmp_path: Path) -> None:
    """#409 re-check N1, N2 (merge desk): a 0664 .env stays 0664 under umask 022; a symlinked .env is changed at its
    target (the link stays); a commented, exported or doubled COMPOSE_PROFILES is left for the person (False: Switch
    says to add it by hand). Fail-before: 0644, a regular file in the link's place, "jellyfin # media,vpn"."""
    repo = HELPER_DIR.parents[1] / "docker-compose.yml"
    install = tmp_path / "cs"
    install.mkdir()
    dc = install / "docker-compose.yml"
    dc.write_text(repo.read_text())
    real = tmp_path / "env.real"
    real.write_text("PUID=1000\n")
    real.chmod(0o664)
    (install / ".env").symlink_to(real)
    old = os.umask(0o022)
    try:
        assert connector_actions.keep_vpn_profile(str(dc))
    finally:
        os.umask(old)
    assert (install / ".env").is_symlink() and real.read_text().splitlines()[-1] == "COMPOSE_PROFILES=vpn"
    assert real.stat().st_mode & 0o777 == 0o664
    for shape in ("COMPOSE_PROFILES=jellyfin # media\n", "export COMPOSE_PROFILES=jellyfin\n",
                  "COMPOSE_PROFILES=jellyfin\nCOMPOSE_PROFILES=media\n"):
        real.write_text(shape)
        assert connector_actions.keep_vpn_profile(str(dc)) is False and real.read_text() == shape


def test_a_helper_action_answers_at_once_and_reports_its_outcome(tmp_path: Path) -> None:
    """A VPN test takes up to two minutes, past the app's wait: the helper answers "accepted" at once, runs it in a
    thread, one at a time, and access-status carries the outcome."""
    import threading

    gate = threading.Event()

    class Slow(FakeRunner):
        def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
            if argv[:2] == ["docker", "compose"]:
                gate.wait(10)
            return super().run(argv, timeout)

    runner = Slow()
    assert connector_actions.answer("connect-cloudflare", runner, compose_file="/srv/dc.yml", state_dir=tmp_path) == {
        "ok": True, "accepted": True, "words": connector_actions.ACTIONS["connect-cloudflare"][0]}
    busy = connector_actions.answer("connect-tailscale", runner, compose_file="/srv/dc.yml", state_dir=tmp_path)
    assert busy["error"] == "busy"
    assert json.loads((tmp_path / "last-action.json").read_text())["running"] is True
    gate.set()
    for thread in [t for t in threading.enumerate() if t.name == "connector-connect-cloudflare"]:
        thread.join(10)
    last = json.loads((tmp_path / "last-action.json").read_text())
    assert (last["action"], last["ok"], last["words"]) == ("connect-cloudflare", True, "done")


def test_the_contract_the_helper_s_answers_drive_the_app_s_routes(authed: TestClient, monkeypatch: pytest.MonkeyPatch,
                                                                  tmp_path: Path) -> None:
    """#378 S4: connector_actions.answer is what the helper sends; the app's routes read it. With no Compose file the
    answer is not_configured, and the app shows the command by hand (not a 409)."""
    runner = FakeRunner()

    async def through_answer(settings: Any, action: str, timeout: float = access.HELPER_WAIT,
                             params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        if action == "status":
            return {"ok": True, "snapshot": {}}
        return connector_actions.answer(action, runner, compose_file="", state_dir=tmp_path)

    monkeypatch.setattr(access, "helper", through_answer)
    assert connector_actions.answer("connect-cloudflare", runner, compose_file="") == {
        "ok": False, "error": "not_configured", "words": "not set up here"}
    authed.put("/api/admin/access/cloudflare", json={"token": CF_TOKEN})
    pressed = authed.post("/api/admin/access/cloudflare/connect")
    assert pressed.status_code == 200 and pressed.json()["manual"].startswith("docker compose --profile cloudflare")
    assert card(pressed, "cloudflare")["state"] == "off"  # nothing written (S3)
    assert not [a for a in runner.argvs if a[:2] == ["docker", "compose"]]  # and nothing ran
    assert connector_actions.answer("restart-app", runner) == {"ok": False, "error": "unknown action"}
    # A read answers as #377's helper does, its data under "snapshot", and the app reads it from there.
    read = connector_actions.answer("access-status", runner, compose_file="/srv/dc.yml", state_dir=tmp_path)
    assert set(read) == {"ok", "snapshot"} and read["ok"] is True and read["snapshot"]["compose"] is True

    async def configured(settings: Any, action: str, timeout: float = access.HELPER_WAIT,
                         params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        if action == "status":
            return {"ok": True, "snapshot": {}}
        return connector_actions.answer(action, runner, compose_file="/srv/dc.yml", state_dir=tmp_path)

    monkeypatch.setattr(access, "helper", configured)
    assert authed.get("/api/admin/access").json()["can_act"] is True  # read from .snapshot
    monkeypatch.setattr(access, "helper", lambda *a, **k: _answer({"ok": True, "compose": True}))
    assert authed.get("/api/admin/access").json()["can_act"] is False  # a spread dict is not the contract


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


GLUETUN_LOG = ("2026-12-02T11:41:48Z INFO [wireguard] Wireguard setup is complete.\n"
               "2026-12-02T11:41:54Z INFO [ip getter] Public IP address is 203.0.113.9 (Switzerland, Zurich, "
               "Zurich - source: ipinfo)\n")


def candidate(tmp_path: Path, compose_file: str, *, wireguard: bool = False, key: str = WG_A,
              warning: str = "") -> tuple[Path, dict[str, tuple[int, str]]]:
    """A saved set-up in a folder, and the compose config answer that names it (as the helper's Runner returns it:
    stdout and stderr joined, so ``warning`` comes first)."""
    folder = tmp_path / f"vpn-candidate-{len(list(tmp_path.glob('vpn-candidate-*')))}"
    folder.mkdir()
    env = "CLEARSTREAM_VPN=1\nVPN_SERVICE_PROVIDER=" + ("mullvad\nVPN_TYPE=wireguard\nWIREGUARD_PRIVATE_KEY_SECRETFILE="
                                                         "/run/secrets/clearstream-vpn/wireguard_private_key\n"
                                                         if wireguard else "privatevpn\nVPN_TYPE=openvpn\n")
    (folder / "gluetun.env").write_text(env)
    if wireguard and key:
        (folder / "wireguard_private_key").write_text(key + "\n")
    config = {"services": {"gluetun-check": {"volumes": [
        {"type": "bind", "source": str(folder), "target": "/run/secrets/clearstream-vpn"}]}}}
    return folder, {f"docker compose -f {compose_file} -p clearstream --profile vpn-check config":
                    (0, warning + json.dumps(config))}


def test_test_vpn_reads_the_country_and_forwarded_port_then_removes_the_check(tmp_path: Path) -> None:
    clock = Clock()
    folder, config = candidate(tmp_path, "/srv/cs/dc.yml")
    runner = FakeRunner({**config, "docker logs": (0, GLUETUN_LOG + "INFO [port forwarding] port forwarded is 51413\n")})
    ok, why = connector_actions.run("test-vpn", runner, compose_file="/srv/cs/dc.yml", state_dir=tmp_path,
                                    clock=clock, sleep=clock.sleep, background=False)
    assert (ok, why) == (True, "done")
    result = json.loads((tmp_path / "vpn-test.json").read_text())
    assert result | {"at": 0} == {"ok": True, "country": "Switzerland", "forwarded_port": 51413, "error": None,
                                  "at": 0, "config": connector_actions.config_fingerprint(folder)}  # names its set-up
    assert "203.0.113.9" not in json.dumps(result)  # the exit's country, never its address
    assert ["docker", "compose", "-f", "/srv/cs/dc.yml", "-p", "clearstream", "--profile", "vpn-check", "up", "-d",
            "--force-recreate", "gluetun-check"] in runner.argvs
    assert runner.argvs[-1][-3:] == ["rm", "-sf", "gluetun-check"]  # always removed
    # No forwarded port: it waits FORWARD_WAIT after the address, then says none (fewer peers, not a failure).
    clock2, runner2 = Clock(), FakeRunner({**candidate(tmp_path, "/x.yml")[1], "docker logs": (0, GLUETUN_LOG)})
    assert connector_actions.run("test-vpn", runner2, compose_file="/x.yml", state_dir=tmp_path, clock=clock2,
                                 sleep=clock2.sleep, background=False)[0] is True
    assert json.loads((tmp_path / "vpn-test.json").read_text())["forwarded_port"] is None
    assert clock2.now < connector_actions.CHECK_WAIT
    # Refused credentials: said at once, and the check is still removed.
    clock3, runner3 = Clock(), FakeRunner({**candidate(tmp_path, "/x.yml")[1],
                                           "docker logs": (0, "ERROR [openvpn] AUTH_FAILED\n")})
    assert connector_actions.run("test-vpn", runner3, compose_file="/x.yml", state_dir=tmp_path, clock=clock3,
                                 sleep=clock3.sleep, background=False) == (False, "rejected")
    assert runner3.argvs[-1][-3:] == ["rm", "-sf", "gluetun-check"]
    # Silence (a WireGuard key the server doesn't know): no answer within CHECK_WAIT.
    clock4, runner4 = Clock(), FakeRunner({**candidate(tmp_path, "/x.yml")[1],
                                           "docker logs": (0, "INFO [wireguard] Wireguard setup is complete.\n")})
    assert connector_actions.run("test-vpn", runner4, compose_file="/x.yml", state_dir=tmp_path, clock=clock4,
                                 sleep=clock4.sleep, background=False) == (False, "no_answer")


LIVE_WIREGUARD = (0, "STATE=running|0\nVPN_SERVICE_PROVIDER=mullvad\nVPN_TYPE=wireguard\n")


def test_test_vpn_refuses_the_live_key_before_starting_anything(tmp_path: Path) -> None:
    """#378 S2, on the helper's side: the candidate's key (read from the folder Compose mounts into gluetun-check) is
    the one the running gluetun reads (fingerprinted inside it): no second tunnel is ever brought up."""
    _, config = candidate(tmp_path, "/x.yml", wireguard=True)
    runner = FakeRunner({**config, "docker inspect --format STATE=": LIVE_WIREGUARD,
                         "docker exec clearstream-gluetun sh -c": (0, access.key_hash(WG_A) + "\n")})
    clock = Clock()
    assert connector_actions.run("test-vpn", runner, compose_file="/x.yml", state_dir=tmp_path, clock=clock,
                                 sleep=clock.sleep, background=False) == (False, "same_key")
    assert not [a for a in runner.argvs if "up" in a]
    # The fingerprint is computed inside gluetun: the script names the key's sources, never a value.
    assert "WIREGUARD_PRIVATE_KEY" in connector_actions.KEY_HASH_SCRIPT and "sha256sum" in connector_actions.KEY_HASH_SCRIPT


@pytest.mark.parametrize("case", ["live key unreadable", "candidate key missing", "no candidate folder",
                                  "a warning before the config"])
def test_the_key_check_fails_closed(tmp_path: Path, case: str) -> None:
    """#378 re-review 4: an unreadable key is not a different key. Fail-before: an empty fingerprint skipped the
    check and the test brought a tunnel up; the config was parsed with stderr joined to it (a warning: no folder)."""
    clock = Clock()
    if case == "live key unreadable":
        _, config = candidate(tmp_path, "/x.yml", wireguard=True)
        answers = {**config, "docker inspect --format STATE=": LIVE_WIREGUARD,
                   "docker exec clearstream-gluetun sh -c": (1, "Error response from daemon")}
        want = (False, "key_unchecked")
    elif case == "candidate key missing":
        _, config = candidate(tmp_path, "/x.yml", wireguard=True, key="")
        answers = {**config, "docker inspect --format STATE=": LIVE_WIREGUARD}
        want = (False, "key_unchecked")
    elif case == "no candidate folder":
        answers = {"docker compose -f /x.yml -p clearstream --profile vpn-check config": (1, "no such file")}
        want = (False, "no_candidate")
    else:  # the folder is still found behind a warning; a different live key: the test goes ahead
        _, config = candidate(tmp_path, "/x.yml", wireguard=True, warning="WARN[0000] a variable is not set\n")
        answers = {**config, "docker inspect --format STATE=": LIVE_WIREGUARD,
                   "docker exec clearstream-gluetun sh -c": (0, access.key_hash(WG_B) + "\n"),
                   "docker logs": (0, GLUETUN_LOG)}
        want = (True, "done")
    runner = FakeRunner(answers)
    connector_actions._key_cache.clear()
    assert connector_actions.run("test-vpn", runner, compose_file="/x.yml", state_dir=tmp_path, clock=clock,
                                 sleep=clock.sleep, background=False) == want
    if not want[0]:
        assert not [a for a in runner.argvs if "up" in a]  # nothing brought up


def test_a_crashed_test_never_stays_running(tmp_path: Path) -> None:
    """#378 re-review 5, the helper's side: a test that raises still writes a result, so "Testing…" ends."""
    class Broken(FakeRunner):
        def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
            raise RuntimeError("docker went away")

    assert connector_actions.run("test-vpn", Broken(), compose_file="/x.yml", state_dir=tmp_path,
                                 background=False)[0] is False
    result = json.loads((tmp_path / "vpn-test.json").read_text())
    assert result.get("running") is not True and result["ok"] is False


def test_access_status_reads_containers_the_sidecar_s_name_and_production_s_own_serve(tmp_path: Path) -> None:
    serve = {"TCP": {"8451": {"HTTPS": True}}, "Web": {
        "box.tail1234.ts.net:8451": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8000"}}},
        "box.tail1234.ts.net:10000": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8790"}}}}}
    runner = FakeRunner({
        "docker inspect --format STATE=": (0, "STATE=running|0\nVPN_SERVICE_PROVIDER=mullvad\nVPN_TYPE=wireguard\n"
                                              "VPN_PORT_FORWARDING=off\nFIREWALL_VPN_INPUT_PORTS=\n"),
        "docker inspect": (0, "/clearstream-tailscale|running|healthy\n"),
        "docker exec clearstream-tailscale": (0, json.dumps({"Self": {"DNSName": "clearstream.tail1234.ts.net."}})),
        "docker exec clearstream-gluetun": (0, access.key_hash(WG_B) + "\n"),
        "tailscale serve status": (0, json.dumps(serve)),
    })
    found = connector_actions.read("access-status", runner, compose_file="", state_dir=tmp_path, app_port="8000")
    assert found == {"compose": False,
                     "containers": {"clearstream-cloudflared": {"status": "missing", "health": None},
                                    "clearstream-tailscale": {"status": "running", "health": "healthy"}},
                     "tailscale_name": "clearstream.tail1234.ts.net",
                     "outside_serve": "https://box.tail1234.ts.net:8451", "vpn_test": None, "last_action": None,
                     "live_vpn": {"provider": "mullvad", "type": "wireguard", "forwarding": False},
                     "gluetun_created": None, "live_key_hash": "", "vpn_managed": False}
    # day 37 M3: no Compose file (production) means no `docker exec` into gluetun, so no key hash
    assert not [a for a in runner.argvs if a[:3] == ["docker", "exec", "clearstream-gluetun"]]
    # gluetun's environment is read through a template that prints only the four VPN_KEYS, never a key or password.
    template = next(a for a in runner.argvs if a[:3] == ["docker", "inspect", "--format"] and a[-1] == "clearstream-gluetun")
    assert template[3] == connector_actions.VPN_FORMAT and "WIREGUARD" not in template[3] and "OPENVPN" not in template[3]
    airvpn = FakeRunner({"docker inspect": (0, "VPN_SERVICE_PROVIDER=airvpn\nVPN_TYPE=wireguard\n"
                                               "VPN_PORT_FORWARDING=off\nFIREWALL_VPN_INPUT_PORTS=51234\n")})
    assert connector_actions.live_vpn(airvpn) == {"provider": "airvpn", "type": "wireguard", "forwarding": True}
    assert connector_actions.live_vpn(FakeRunner({"docker inspect": (1, "No such object")})) is None
    # The compose's guard stopped it (exit 78, no gluetun.env): "VPN not configured", whatever the image's default says.
    # #378 re-review 1: as Docker really reports it, restart: unless-stopped makes it "restarting" (Running=true).
    for state in ("restarting|78", "exited|78"):
        refused = FakeRunner({"docker inspect": (0, f"STATE={state}\nVPN_SERVICE_PROVIDER=pia\nVPN_TYPE=openvpn\n")})
        assert connector_actions.live_vpn(refused) == {"refused": True}, state
    crashed = FakeRunner({"docker inspect": (0, "STATE=exited|1\nVPN_SERVICE_PROVIDER=mullvad\nVPN_TYPE=wireguard\n")})
    assert connector_actions.live_vpn(crashed)["provider"] == "mullvad"  # set up, just down: not "not configured"
    assert all(argv[0] in ("docker", "tailscale") for argv in runner.argvs)
    assert not any(a in ("restart", "stop", "rm", "up", "down", "reset", "off") for argv in runner.argvs for a in argv)


# --------------------------------------------------------------------------------------------- #377's job contract
def _helper_377() -> Path | None:
    """#377's helper: beside connector_actions.py once it is merged, or CLEARSTREAM_HELPER_377 (its tree) before."""
    import os

    for found in (HELPER_DIR / "clearstream_helper.py", Path(os.environ.get("CLEARSTREAM_HELPER_377", "/nonexistent"))):
        if found.is_file():
            return found
    return None


def test_the_cards_follow_377_s_job_shape(authed: TestClient, helper: FakeHelper, upstream: Upstream) -> None:
    """#377's contract (clearstream_helper.py, Helper.handle and _job): a press answers {"ok", "accepted", "job":
    "<12 hex>"}; status's snapshot lists jobs by id ({"action", "state", "started", "ok", "words", "finished"}). The
    page remembers the id and follows that job; last_action is only the fallback."""
    authed.put("/api/admin/access/cloudflare", json={"token": CF_TOKEN})
    helper.answers["connect-cloudflare"] = {"ok": True, "accepted": True, "words": "turned on", "job": "0123456789ab"}
    authed.post("/api/admin/access/cloudflare/connect")
    assert files_of(authed).state()["cloudflare_job"] == "0123456789ab"
    now = time.time()
    helper.answers["status"] = snapshot(jobs={"0123456789ab": {"action": "connect-cloudflare", "state": "running",
                                                               "started": now}})
    # (a stale last_action of another outcome: the job by id wins)
    helper.answers["access-status"] = {"compose": True, "last_action": {"action": "connect-cloudflare",
                                                                        "running": False, "ok": True, "at": now}}
    assert card(authed.get("/api/admin/access"), "cloudflare")["words"] == "Connecting…"
    helper.answers["status"] = snapshot(jobs={"0123456789ab": {
        "action": "connect-cloudflare", "state": "failed", "started": now, "ok": False,
        "words": "failed (exit 1)", "finished": now + 5}})
    assert card(authed.get("/api/admin/access"), "cloudflare")["words"] == "Couldn’t connect: failed (exit 1)."
    assert access.job_of({"action": "rm -rf", "state": "done"}) is None  # only known actions and states


def test_connect_tailscale_s_job_words_are_the_node_s_name(authed: TestClient, helper: FakeHelper,
                                                           tmp_path: Path) -> None:
    """#377's contract (SECURITY.md "Connector actions"): connect's job words are the node's DNS name, regex-checked.
    The helper waits for it; the card shows it as the tailnet address before access-status has it."""
    clock = Clock()
    runner = FakeRunner({"docker exec clearstream-tailscale": (0, json.dumps({"Self": {"DNSName":
                                                                                      "clearstream.tail1234.ts.net."}}))})
    assert connector_actions.run("connect-tailscale", runner, compose_file="/x.yml", state_dir=tmp_path, clock=clock,
                                 sleep=clock.sleep) == (True, "clearstream.tail1234.ts.net")  # blocks: the job's words
    silent = FakeRunner({"docker exec clearstream-tailscale": (0, json.dumps({"Self": {"DNSName": "rm -rf ."}}))})
    clock2 = Clock()
    assert connector_actions.run("connect-tailscale", silent, compose_file="/x.yml", state_dir=tmp_path, clock=clock2,
                                 sleep=clock2.sleep, background=False) == (True, "done")  # no valid name in time
    authed.put("/api/admin/access/tailscale", json={"authkey": TS_KEY})
    helper.answers["connect-tailscale"] = {"ok": True, "accepted": True, "job": "abcdef012345"}
    authed.post("/api/admin/access/tailscale/connect")
    helper.answers["status"] = snapshot(jobs={"abcdef012345": {
        "action": "connect-tailscale", "state": "done", "started": time.time(), "ok": True,
        "words": "clearstream.tail1234.ts.net", "finished": time.time()}})
    assert card(authed.get("/api/admin/access"), "tailscale")["address"] == "https://clearstream.tail1234.ts.net"
    # The same words reach the card through last_action, #377's settled contract (no job ids).
    files_of(authed).note(tailscale_job=None)
    helper.answers["status"] = snapshot()
    helper.answers["access-status"] = {"compose": True, "last_action": {
        "action": "connect-tailscale", "running": False, "ok": True, "words": "clearstream.tail1234.ts.net",
        "at": time.time()}}
    assert card(authed.get("/api/admin/access"), "tailscale")["address"] == "https://clearstream.tail1234.ts.net"


def test_the_contract_against_377_s_real_helper(authed: TestClient, monkeypatch: pytest.MonkeyPatch,
                                                tmp_path: Path) -> None:
    """The app's routes driven by #377's real Helper.handle, with this module loaded into it as #377 loads it. Either
    shape #377 has drafted works: a job id (then job-status / status's jobs) or none (then access-status's
    last_action, the one its SECURITY.md settled on)."""
    import importlib.util as iu
    import os

    source = _helper_377()
    if source is None:
        pytest.skip("#377's clearstream_helper.py is not beside connector_actions.py yet (set CLEARSTREAM_HELPER_377)")
    monkeypatch.setenv("CLEARSTREAM_HELPER_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("CLEARSTREAM_COMPOSE_FILE", "/srv/dc.yml")
    spec = iu.spec_from_file_location("clearstream_helper_377", source)
    assert spec and spec.loader
    mod = iu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.NOT_CONFIGURED == access.NOT_CONFIGURED_CODE
    assert set(mod.load_connector_actions(HELPER_DIR / "connector_actions.py")) >= {"connect-cloudflare", "apply-vpn"}

    class Quiet(mod.Runner):  # no command, no network: the compose call fails, as a broken install's would
        def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
            return (1, "boom") if argv[:2] == ["docker", "compose"] else (0, "")

        def notify(self, title: str, text: str) -> None:
            return None

        def get(self, url: str, timeout: float = 2.0) -> str | None:
            return None

    host = mod.Host(runner=Quiet(), store=mod.Store(tmp_path / "store"))
    token = "t" * 40
    real = mod.Helper(host, token)  # its real mode: "accepted" with a job id at once, the work in a thread

    def handle(action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        request = {"token": token, "action": action, **({"params": params} if params is not None else {})}
        return real.handle(json.dumps(request).encode(), os.getuid())

    async def through(settings: Any, action: str, timeout: float = access.HELPER_WAIT,
                      params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        return handle(action, params)

    monkeypatch.setattr(access, "helper", through)
    authed.put("/api/admin/access/cloudflare", json={"token": CF_TOKEN})
    import threading

    before = set(threading.enumerate())
    pressed = authed.post("/api/admin/access/cloudflare/connect")
    assert pressed.status_code == 200 and "manual" not in pressed.json(), pressed.text
    for worker in set(threading.enumerate()) - before:
        if worker.daemon:
            worker.join(10)  # #377's job thread
    ident = files_of(authed).state().get("cloudflare_job")
    if ident:  # job ids: the job holds the real outcome (a run that returned at once would say "done" here)
        polled = handle("job-status", {"job": ident})
        assert polled["ok"] is True and (polled["job"]["state"], polled["job"]["words"]) == ("failed", "failed (exit 1)")
    else:  # the settled contract: the outcome is in access-status's last_action
        last = handle("access-status")["snapshot"]["last_action"]
        assert (last["action"], last["ok"], last["words"]) == ("connect-cloudflare", False, "failed (exit 1)")
    # The card reads that job (status lists it), and says why it failed: not "run it by hand", not "Connecting…".
    shown = card(authed.get("/api/admin/access"), "cloudflare")
    assert shown["state"] == "degraded" and shown["words"].startswith("Couldn’t connect: failed (exit 1)")
    assert handle("access-status")["ok"] is True and "snapshot" in handle("access-status")
    monkeypatch.delenv("CLEARSTREAM_COMPOSE_FILE")
    assert handle("connect-tailscale") == {"ok": False, "error": "not_configured", "words": "not set up here"}


# --------------------------------------------------------------------------------------------- round 4 (#386 review)
def switched(authed: TestClient, helper: FakeHelper, *, job: str | None = "a1b2c3d4e5f6",
             wg0: bool = False) -> tuple[access.Access, float]:
    """A Switch the helper took, from a live Mullvad (key WG_B) to a tested Proton VPN (key WG_A). Returns the files
    and the press's time (``vpn_switch_at``). ``wg0``: the install was migrated with WIREGUARD_CONF (S1)."""
    files = files_of(authed)
    access._write(files.path(access.LIVE, access.GLUETUN_ENV), "CLEARSTREAM_VPN=1\nVPN_SERVICE_PROVIDER=mullvad\n")
    access._write(files.path(access.LIVE, "wireguard_private_key"), WG_B + "\n")
    if wg0:
        access._write(files.path(access.LIVE, "wg0.conf"), "[Interface]\nPrivateKey = " + WG_B + "\n")
    helper.answers["status"] = snapshot(containers={"clearstream-gluetun": {"status": "running", "health": "healthy"}})
    authed.put("/api/admin/access/vpn", json={"provider": "protonvpn", "type": "wireguard",
                                              "fields": {"private_key": WG_A}})
    passed = {"ok": True, "country": "Switzerland", "forwarded_port": None, "error": None,
              "config": files.state()["vpn_candidate"]["config"]}
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True, "vpn_test": passed}
    helper.answers["apply-vpn"] = {"ok": True, "accepted": True, **({"job": job} if job else {})}
    assert authed.post("/api/admin/access/vpn/apply", json={"confirm": True}).json()["done"] is True
    return files, float(files.state()["vpn_switch_at"])


def later(files: access.Access, seconds: float) -> float:
    """The page opened ``seconds`` after the press: the press's time moves back (the files and jobs stay)."""
    at = float(files.state()["vpn_switch_at"]) - seconds
    files.note(vpn_switch_at=at)
    return at


def live_is(files: access.Access, provider: str, key: str) -> bool:
    return (f"VPN_SERVICE_PROVIDER={provider}" in files.path(access.LIVE, access.GLUETUN_ENV).read_text()
            and files.path(access.LIVE, "wireguard_private_key").read_text().strip() == key)


@pytest.mark.parametrize("source", ["job id", "last_action"])
def test_b1_a_late_page_open_after_a_good_switch_keeps_the_new_set_up(authed: TestClient, helper: FakeHelper,
                                                                    source: str) -> None:
    """#386 B1: the switch worked; the page opens 10 minutes later while gluetun reads "starting". The press's own job
    (by its id, or last_action for a helper without ids) settles it whatever its age: the new set-up stays and becomes
    vpn_live. Fail-before: job() ignored jobs older than 300 s, the guess failed, and the old files and key went back
    while Proton ran (its next restart: Proton with Mullvad's key)."""
    files, _ = switched(authed, helper, job="a1b2c3d4e5f6" if source == "job id" else None)
    at = later(files, 600)
    done = {"action": "apply-vpn", "state": "done", "started": at + 1, "ok": True, "words": "done",
            "finished": at + 40}
    helper.answers["status"] = snapshot(containers={"clearstream-gluetun": {"status": "running", "health": "starting"}},
                                        jobs={"a1b2c3d4e5f6": done} if source == "job id" else {})
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True, "gluetun_created": at + 20,
                                       "live_vpn": {"provider": "protonvpn", "type": "wireguard", "forwarding": False}}
    if source == "last_action":
        helper.answers["access-status"]["last_action"] = {"action": "apply-vpn", "running": False, "ok": True,
                                                          "words": "done", "at": at + 40}
    found = card(authed.get("/api/admin/access"), "vpn")
    assert live_is(files, "protonvpn", WG_A)
    state = files.state()
    assert state["vpn_live"]["label"] == "Proton VPN" and state["vpn_pending"] is None
    assert not state.get("vpn_switch_result") and not list(files.path(access.PREVIOUS).glob("*"))
    assert "Couldn’t" not in found["words"]


def test_b1_a_helper_that_doesn_t_answer_during_settle_never_restores(authed: TestClient, helper: FakeHelper) -> None:
    """#386 B1: no answer is not a failure. The helper times out (or answers without the job) long after the press:
    the new files stay, the card says it is still checking, no second Switch is taken over it; once the job is read
    it settles. Fail-before: past 300 s with no job, gluetun None (or not healthy) restored the old files."""
    files, _ = switched(authed, helper)
    at = later(files, 600)
    helper.answers.update({"status": None, "access-status": None, "job-status": None})  # timed out
    assert card(authed.get("/api/admin/access"), "vpn")["state"] == "unknown"
    assert live_is(files, "protonvpn", WG_A) and files.state()["vpn_pending"]
    # It answers, but neither status's jobs nor job-status has the job (and no last_action): still checking.
    helper.answers["status"] = snapshot(containers={"clearstream-gluetun": {"status": "running", "health": "starting"}})
    helper.answers["job-status"] = {"ok": False, "error": "unknown job"}
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True, "gluetun_created": at + 20}
    found = card(authed.get("/api/admin/access"), "vpn")
    assert (found["state"], found["words"]) == ("starting", "Still checking how the VPN switch went…")
    assert (found["can_switch"], found["can_test"]) == (False, False)
    assert live_is(files, "protonvpn", WG_A)
    refused = authed.post("/api/admin/access/vpn/apply", json={"confirm": True})
    assert refused.status_code == 409 and "still being checked" in refused.json()["detail"]
    assert helper.asked.count("apply-vpn") == 1
    # The job is read (job-status), whatever its age: the switch worked.
    helper.answers["job-status"] = {"ok": True, "job": {"action": "apply-vpn", "state": "done", "started": at + 1,
                                                        "ok": True, "words": "done", "finished": at + 40}}
    card(authed.get("/api/admin/access"), "vpn")
    assert files.state()["vpn_live"]["label"] == "Proton VPN" and live_is(files, "protonvpn", WG_A)


@pytest.mark.parametrize("case", ["recreated, then failed", "never reached gluetun", "gluetun gone",
                                  "creation time unknown", "the job died with the helper"])
def test_b1_a_failed_switch_ends_with_files_that_match_gluetun(authed: TestClient, helper: FakeHelper,
                                                               case: str) -> None:
    """#386 B1: Docker reads env_file at create, gluetun its key files at every start. A failed switch keeps the files
    the running gluetun was created from: created after the press → the new ones stay (vpn_live says so, the card says
    it restarted with them); before it, or gone → the previous ones go back; unknown → nothing changes yet. Fail-before:
    every failure restored the old files, so a gluetun recreated from the new env_file met the old key at its next
    restart. "never reached gluetun" and "gluetun gone" guard the files (#386 put those back too; they fail before
    only on the record the card words come from)."""
    files, _ = switched(authed, helper)
    at = later(files, 60)
    created = {"recreated, then failed": at + 20, "never reached gluetun": at - 3600, "gluetun gone": None,
               "creation time unknown": None, "the job died with the helper": at + 20}[case]
    if case == "the job died with the helper":
        at = later(files, getattr(access, "SWITCH_LOST", 900.0))  # (getattr: the fail-before run predates it)
        created = at + 20
        job = {"action": "apply-vpn", "state": "running", "started": at + 1}
    else:
        job = {"action": "apply-vpn", "state": "failed", "started": at + 1, "ok": False,
               "words": "failed (exit 1)", "finished": at + 50}
    helper.answers["status"] = snapshot(
        containers={"clearstream-gluetun": {"status": "missing" if case == "gluetun gone" else "running",
                                            "health": None if case == "gluetun gone" else "unhealthy"}},
        jobs={"a1b2c3d4e5f6": job})
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True, "gluetun_created": created,
                                       "live_vpn": None if case == "gluetun gone" else {
                                           "provider": "protonvpn", "type": "wireguard", "forwarding": False}}
    found = card(authed.get("/api/admin/access"), "vpn")
    state = files.state()
    if case == "creation time unknown":
        assert live_is(files, "protonvpn", WG_A) and state["vpn_pending"]
        assert found["words"] == "Still checking how the VPN switch went…"
        return
    assert state["vpn_pending"] is None and not list(files.path(access.PREVIOUS).glob("*"))
    if case in ("recreated, then failed", "the job died with the helper"):
        assert live_is(files, "protonvpn", WG_A)  # what gluetun was created from: one provider, its own key
        assert state["vpn_live"]["label"] == "Proton VPN" and state["vpn_switch_result"]["kept"] is True
        assert "already restarted with the new set-up" in found["words"]
        assert "back in place" not in found["words"] and "worked before" not in found["words"]
    else:
        assert live_is(files, "mullvad", WG_B)
        assert not state.get("vpn_live") and state["vpn_switch_result"]["kept"] is False
        assert "The set-up that worked before stays in use." in found["words"]
    why = "it didn’t report back" if case == "the job died with the helper" else "failed (exit 1)"
    assert found["words"].startswith(f"Couldn’t switch the VPN: {why}.")


def test_s1_a_failed_switch_keeps_a_migrated_wg0_conf(authed: TestClient, helper: FakeHelper) -> None:
    """#386 S1: an install migrated with WIREGUARD_CONF reads wg0.conf, which Clearstream never writes. A switch that
    never reached gluetun puts back only what it replaced. Fail-before: previous() returned every CANDIDATE_FILES
    name (wg0.conf as ""), and restore deleted it: the "set-up that worked before" couldn't start."""
    files, _ = switched(authed, helper, wg0=True)
    at = later(files, 60)
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True, "gluetun_created": at - 3600,
                                       "last_action": {"action": "apply-vpn", "running": False, "ok": False,
                                                       "words": "not switched", "at": at + 5}}
    card(authed.get("/api/admin/access"), "vpn")
    assert live_is(files, "mullvad", WG_B)
    assert files.path(access.LIVE, "wg0.conf").read_text().startswith("[Interface]")
    assert "wg0.conf" not in access.PROMOTED


def test_s2_a_failed_read_of_gluetun_is_not_no_gluetun(tmp_path: Path) -> None:
    """#386 S2: `docker inspect` of gluetun timing out under load is not "no gluetun": a WireGuard candidate isn't
    tested (key_unchecked) and nothing is brought up. Only Docker's "No such object" means none. Fail-before: any
    failed inspect read as no gluetun, the key check was skipped and `compose up gluetun-check` ran."""
    for answer in ((1, "context deadline exceeded"), (124, ""), (0, "STATE=running|0\nVPN_SERVICE_PROVIDER=\n")):
        _, config = candidate(tmp_path, "/x.yml", wireguard=True)
        runner = FakeRunner({**config, "docker inspect --format STATE=": answer,
                             "docker exec clearstream-gluetun sh -c": (1, "timeout")})
        connector_actions._key_cache.clear()
        clock = Clock()
        assert connector_actions.run("test-vpn", runner, compose_file="/x.yml", state_dir=tmp_path, clock=clock,
                                     sleep=clock.sleep, background=False) == (False, "key_unchecked"), answer
        assert not [a for a in runner.argvs if "up" in a]
    # Guards: no gluetun at all, or one that runs OpenVPN (no WireGuard key to share): the test goes ahead.
    for answer in ((1, "Error: No such object: clearstream-gluetun"),
                   (1, "\nerror: no such object: clearstream-gluetun"),  # Docker 29.0.4's words (this host)
                   (0, "STATE=running|0\nVPN_SERVICE_PROVIDER=privatevpn\nVPN_TYPE=openvpn\n")):
        _, config = candidate(tmp_path, "/x.yml", wireguard=True)
        runner = FakeRunner({**config, "docker inspect --format STATE=": answer, "docker logs": (0, GLUETUN_LOG)})
        connector_actions._key_cache.clear()
        clock = Clock()
        assert connector_actions.run("test-vpn", runner, compose_file="/x.yml", state_dir=tmp_path, clock=clock,
                                     sleep=clock.sleep, background=False) == (True, "done"), answer
    assert connector_actions.live_vpn(FakeRunner({"docker inspect": (1, "timeout")})) == {"unknown": True}
    assert connector_actions.live_vpn(FakeRunner({"docker inspect": (1, "Error: No such object: x")})) is None


def test_s2_the_card_won_t_test_when_gluetun_couldn_t_be_read(authed: TestClient, helper: FakeHelper) -> None:
    """#386 S2, the app's side: access-status says gluetun is there but couldn't be read ({"unknown": true}) and no
    key fingerprint came back: key_unchecked, no Test (and the route refuses). Fail-before: only a gluetun read as
    WireGuard was checked, so a failed read let the test through."""
    helper.answers["status"] = snapshot(containers={"clearstream-gluetun": {"status": "unknown", "health": None}})
    authed.put("/api/admin/access/vpn", json={"provider": "protonvpn", "type": "wireguard",
                                              "fields": {"private_key": WG_A}})
    helper.answers["access-status"] = {"compose": True, "live_vpn": {"unknown": True}}
    found = card(authed.get("/api/admin/access"), "vpn")
    assert (found["key_unchecked"], found["can_test"]) == (True, False)
    assert authed.post("/api/admin/access/vpn/test").status_code == 409 and "test-vpn" not in helper.asked
    # Guards: no gluetun (None), or OpenVPN: nothing to compare, the test may run.
    for live in (None, {"provider": "privatevpn", "type": "openvpn", "forwarding": False}):
        helper.answers["access-status"] = {"compose": True, "live_vpn": live}
        assert card(authed.get("/api/admin/access"), "vpn")["key_unchecked"] is False
    # Docker 29 says "no such object" in lower case, which #377's status reads as "unknown": the helper's own None
    # still means no gluetun, so the card says "VPN not configured".
    helper.answers["access-status"] = {"compose": True, "live_vpn": None}
    assert card(authed.get("/api/admin/access"), "vpn")["state"] == "unconfigured"


def test_gluetun_s_creation_time_comes_from_the_same_inspect(tmp_path: Path) -> None:
    """The creation time access.settle_switch compares (#386 B1): Docker's .Created, read in the one template that
    prints only the state, the four VPN_KEYS and it."""
    runner = FakeRunner({"docker inspect --format STATE=": (0, "STATE=running|0\nCREATED=2026-12-04T05:12:33.5Z\n"
                                                                "VPN_SERVICE_PROVIDER=mullvad\nVPN_TYPE=wireguard\n")})
    found = connector_actions.read("access-status", runner, compose_file="", state_dir=tmp_path)
    assert found["gluetun_created"] == pytest.approx(1796361153.5)
    assert connector_actions.created_at("2026-12-04T05:12:33.123456789Z") == pytest.approx(1796361153.123456789)
    assert connector_actions.created_at("2026-12-04T00:12:33-05:00") == pytest.approx(1796361153)
    assert connector_actions.created_at("yesterday") is None and connector_actions.created_at("") is None
    assert "{{.Created}}" in connector_actions.VPN_FORMAT and "WIREGUARD" not in connector_actions.VPN_FORMAT


def test_the_round_4_nits(tmp_path: Path) -> None:
    """#386's nits. A DNS name with a trailing newline is not a name ("$" matched before it); the tailnet wait ends
    with NAME_WAIT, not ~43 s; "Testing…" follows the test's job past TEST_STALE (an image pull); and the helper's
    labels, which #377's phone alert puts before the outcome, never say an action was done."""
    for regex in (access.TS_NAME, connector_actions.TS_NAME):
        assert regex.match("clearstream.tail1234.ts.net") and not regex.match("clearstream.tail1234.ts.net\n")
    assert not access.JOB_ID.match("0123456789ab\n")
    clock = Clock()

    class Slow(FakeRunner):  # each read takes as long as it is allowed, and finds no name
        def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
            clock.sleep(timeout)
            return super().run(argv, timeout)

    assert connector_actions.tailnet_name(Slow(), clock=clock, sleep=clock.sleep) == ""
    assert clock.now <= connector_actions.NAME_WAIT + 1
    now, candidate_ = time.time(), {"config": "a" * 16}
    test = {"running": True, "at": now - access.TEST_STALE - 60}
    assert access.this_test(test, candidate_, now, {"action": "test-vpn", "running": True, "at": test["at"]}) == {
        "running": True}  # its job still runs (an image pull): still testing
    assert access.this_test({"running": True, "at": now - 60}, candidate_, now, {
        "action": "test-vpn", "running": False, "ok": False, "at": now - 45}) == {"ok": False, "error": "stale"}
    assert access.TEST_STALE >= 400  # without a job: past test_vpn's own limits (about 6.5 minutes)
    assert {label.split()[0] for label, _, _ in connector_actions.ACTIONS.values()} == {
        "turn", "put", "take", "test", "switch"}  # what was asked ("switch the VPN…: not switched"), never "switched"


# ------------------------------------------------------------------------------- the merge desk's re-review (#386)
def test_b_1_two_pages_settling_one_switch_never_delete_the_live_files(authed: TestClient, helper: FakeHelper) -> None:
    """#386 re-review B-1: ``view`` reads the state, then waits seconds on probes and the helper before it settles,
    and two pages (the Connectors page polling, the Health page, a second device) can settle the same failed switch.
    The second, on its stale state, restored the already-forgotten previous set: every name read "" and restore
    deleted gluetun.env and the key, while the card said the set-up that worked before stayed in use. Now settles run
    one at a time on the state as it is, and a forgotten set is never restored. Fail-before: the files were {}."""
    files, _ = switched(authed, helper)
    at = later(files, 60)
    stale = files.state()
    extra = {"compose": True, "vpn_managed": True, "gluetun_created": at - 3600,
             "last_action": {"action": "apply-vpn", "running": False, "ok": False, "words": "not switched",
                             "at": at + 5}}
    gluetun = {"status": "running", "health": "unhealthy"}
    first = access.settle_switch(files, stale, extra, gluetun, time.time())
    assert first["vpn_pending"] is None and live_is(files, "mullvad", WG_B)
    second = access.settle_switch(files, stale, extra, gluetun, time.time())  # the other page, on the old state
    assert live_is(files, "mullvad", WG_B), "the second settle deleted the live set-up"
    assert second["vpn_switch_result"] == first["vpn_switch_result"]
    # And restore never reads "forgotten" as "had none": previous() says so.
    assert files.previous() is None


def test_s_2_an_app_killed_mid_switch_leaves_a_switch_that_settles(authed: TestClient, helper: FakeHelper,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """#386 re-review S-2: the new live files were written, and only after the helper answered (up to FIX_WAIT) were
    the previous files and the pending switch saved. An app killed in between left new files, gluetun on the old
    env, and nothing to settle: its next restart ran one provider with the other's key. Now both are written ahead,
    so the switch settles by gluetun's creation time like any other. Fail-before: no vpn_pending, nothing kept."""
    files = files_of(authed)
    access._write(files.path(access.LIVE, access.GLUETUN_ENV), "CLEARSTREAM_VPN=1\nVPN_SERVICE_PROVIDER=mullvad\n")
    access._write(files.path(access.LIVE, "wireguard_private_key"), WG_B + "\n")
    helper.answers["status"] = snapshot(containers={"clearstream-gluetun": {"status": "running", "health": "healthy"}})
    authed.put("/api/admin/access/vpn", json={"provider": "protonvpn", "type": "wireguard",
                                              "fields": {"private_key": WG_A}})
    passed = {"ok": True, "country": "Switzerland", "forwarded_port": None, "error": None,
              "config": files.state()["vpn_candidate"]["config"]}
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True, "vpn_test": passed}

    async def killed(settings: Any, action: str, *args: Any, **kwargs: Any) -> Any:
        if action == "apply-vpn":
            raise RuntimeError("the app was killed here")
        return await helper(settings, action, *args, **kwargs)

    installed = access.helper  # the fixture's fake, back after the kill
    monkeypatch.setattr(access, "helper", killed)
    with pytest.raises(RuntimeError):
        authed.post("/api/admin/access/vpn/apply", json={"confirm": True})
    monkeypatch.setattr(access, "helper", installed)
    state = files.state()
    assert state["vpn_pending"] and state["vpn_switch_at"] and live_is(files, "protonvpn", WG_A)
    assert files.previous() is not None
    # The helper never got the press: past SWITCH_LOST, gluetun (created long before) gets the previous files back.
    at = later(files, access.SWITCH_LOST)
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True, "gluetun_created": at - 3600}
    found = card(authed.get("/api/admin/access"), "vpn")
    assert live_is(files, "mullvad", WG_B) and files.state()["vpn_pending"] is None
    assert "The set-up that worked before stays in use." in found["words"]


def test_s_2_a_refused_switch_leaves_nothing_pending(authed: TestClient, helper: FakeHelper) -> None:
    """The written-ahead record is undone when the helper doesn't take the switch: old files, nothing pending, nothing
    kept, and the next Switch isn't refused as "still being checked"."""
    files, _ = switched(authed, helper)
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True, "gluetun_created": time.time() + 20,
                                       "last_action": {"action": "apply-vpn", "running": False, "ok": True,
                                                       "words": "done", "at": time.time() + 5}}
    card(authed.get("/api/admin/access"), "vpn")  # settled: Proton is live
    access._write(files.path(access.LIVE, "wireguard_private_key"), WG_A + "\n")
    authed.put("/api/admin/access/vpn", json={"provider": "mullvad", "type": "wireguard",
                                              "fields": {"private_key": WG_B, "addresses": "10.99.0.2/32"}})
    passed = {"ok": True, "country": "Sweden", "forwarded_port": None, "error": None,
              "config": files.state()["vpn_candidate"]["config"]}
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True, "vpn_test": passed}
    helper.answers["apply-vpn"] = {"ok": False, "words": "busy"}
    refused = authed.post("/api/admin/access/vpn/apply", json={"confirm": True})
    assert refused.status_code == 409, refused.text
    state = files.state()
    assert not state.get("vpn_pending") and not state.get("vpn_switch_at") and files.previous() is None
    assert live_is(files, "protonvpn", WG_A)


def ready_to_switch(authed: TestClient, helper: FakeHelper) -> access.Access:
    """switched()'s set-up without the press: a live Mullvad (WG_B), a tested Proton VPN (WG_A) saved."""
    files = files_of(authed)
    access._write(files.path(access.LIVE, access.GLUETUN_ENV), "CLEARSTREAM_VPN=1\nVPN_SERVICE_PROVIDER=mullvad\n")
    access._write(files.path(access.LIVE, "wireguard_private_key"), WG_B + "\n")
    helper.answers["status"] = snapshot(containers={"clearstream-gluetun": {"status": "running", "health": "healthy"}})
    authed.put("/api/admin/access/vpn", json={"provider": "protonvpn", "type": "wireguard",
                                              "fields": {"private_key": WG_A}})
    passed = {"ok": True, "country": "Switzerland", "forwarded_port": None, "error": None,
              "config": files.state()["vpn_candidate"]["config"]}
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True, "vpn_test": passed}
    helper.answers["apply-vpn"] = {"ok": True, "accepted": True, "job": "a1b2c3d4e5f6"}
    return files


def test_s_1_two_presses_at_once_switch_once(authed: TestClient, helper: FakeHelper,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """#386 re-review S-1: a double click (or two tabs) sent two Switches at once. Both passed the "still being
    checked" check across its awaits; the second kept the first's NEW files as "the set-up that worked before". Now
    one Switch runs at a time: the second meets the pending switch (409), and the kept set is the original one."""
    files = ready_to_switch(authed, helper)

    async def slow(settings: Any, action: str, *args: Any, **kwargs: Any) -> Any:
        if action == "apply-vpn":
            await asyncio.sleep(1)  # the helper takes its time: the other press arrives meanwhile
        return await helper(settings, action, *args, **kwargs)

    monkeypatch.setattr(access, "helper", slow)

    async def both() -> list[httpx.Response]:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=authed.app), base_url=str(authed.base_url),
                                     cookies=authed.cookies, headers=dict(authed.headers)) as client:
            return list(await asyncio.gather(*(client.post("/api/admin/access/vpn/apply", json={"confirm": True})
                                               for _ in range(2))))

    codes = sorted(answer.status_code for answer in asyncio.run(both()))
    assert codes == [200, 409], codes
    assert helper.asked.count("apply-vpn") == 1
    kept = files.previous()
    assert kept is not None and "mullvad" in kept[access.GLUETUN_ENV] and kept["wireguard_private_key"] == WG_B


def test_n_1_an_app_killed_mid_promote_is_never_kept(authed: TestClient, helper: FakeHelper,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """The re-check's N-1: the app dies while promote_vpn writes (the new key in place, the old env still there), and
    a restart recreates gluetun after the press. Its creation time alone said "kept": the card named Proton over
    Mullvad's env with Proton's key. Now only a promote that finished counts; the previous files go back."""
    files = ready_to_switch(authed, helper)

    def half(self: access.Access) -> dict[str, str]:
        access._write(self.path(access.LIVE, "wireguard_private_key"), WG_A + "\n")
        raise RuntimeError("the app was killed here")

    monkeypatch.setattr(access.Access, "promote_vpn", half)
    with pytest.raises(RuntimeError):
        authed.post("/api/admin/access/vpn/apply", json={"confirm": True})
    installed = helper  # the fixture's fake (monkeypatch.undo() also took it away)
    monkeypatch.undo()
    monkeypatch.setattr(access, "helper", installed)
    at = later(files, access.SWITCH_LOST)
    helper.answers["access-status"] = {"compose": True, "vpn_managed": True, "gluetun_created": at + 30}
    found = card(authed.get("/api/admin/access"), "vpn")
    state = files.state()
    assert live_is(files, "mullvad", WG_B) and state["vpn_pending"] is None
    assert state["vpn_switch_result"]["kept"] is False and not state.get("vpn_live")
    assert "The set-up that worked before stays in use." in found["words"]
