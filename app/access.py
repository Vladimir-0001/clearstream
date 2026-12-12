"""Settings → Connectors: the ways in (Cloudflare Tunnel, Tailscale) and a bring-your-own VPN (day 31).

The owner (2026-12-03): "most people are going to be using cf tunnels or tailscale to access their own instance so both
of thoes should be one click connectors in the connectors page, and then like easy to setup vpn tunnels byo vpn
service ... not everyone will be using mulvad so whatever container has to be generalized".

What the administrator pastes is written here, never anywhere else: one file each, mode 0600 in a 0700 folder under
the data volume (``DATA_DIR/secrets/access/``). Compose mounts each file into the one container that needs it
(docker-compose.yml, the ``cloudflare``, ``tailscale`` and ``vpn-check`` profiles; gluetun's ``env_file``). No secret
goes to a client (the page hears only "set"), into a log line, into the database or into the activity log.

Starting and stopping a container is the host helper's job, never the app's (the app has no Docker socket): the app
asks it for one of ``HELPER_ACTIONS`` by name (deployment/host-helper/connector_actions.py). Without a helper every
card still works up to the last step and shows the one command to run instead (``manual``).

Each card's state is measured, never assumed (``view``):
- a container Clearstream started is probed on the ``edge`` network (cloudflared's ``/ready``, tailscale's
  ``/healthz``);
- a set-up made outside Clearstream (production's cloudflared user unit and host tailscaled) is read from the helper's
  snapshots and from the doors recent visits came in by (``saw``), and shown as "Connected (set up outside
  Clearstream)". Clearstream never stops or changes one of those.

docs/CONNECTORS.md is the guide; docs/SECURITY.md "Day 31: access and VPN connectors" the threat model.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hashlib
import inspect
import ipaddress
import json
import logging
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger("clearstream.connectors.access")  # "clearstream.access" is the request log's

FOLDER = "access"  # under DATA_DIR/secrets (connectors.json's folder)
# Each sidecar's files sit in a folder of their own, which Compose binds whole: a single-file bind keeps the old inode
# after an atomic replace, so a sidecar kept the old token or the old AllowFunnel (#378 B1).
CF_TOKEN = "cloudflare/token"  # noqa: S105 - a file name; the token is the file's content
TS_KEY = "tailscale/authkey"
TS_SERVE = "tailscale/serve.json"
STATE = "state.json"  # what isn't secret: each connector wanted on or off, the chosen VPN's provider, the last Test
LIVE, CANDIDATE = "vpn", "vpn-candidate"  # gluetun reads LIVE; a saved set-up waits in CANDIDATE until Apply
GLUETUN_ENV = "gluetun.env"
SECRET_MOUNT = "/run/secrets/clearstream-vpn"  # noqa: S105 - a folder; where gluetun (and gluetun-check) see the VPN folder

# The containers Clearstream starts, as the app reaches them on the edge network (docker-compose.yml).
CLOUDFLARED_READY = "http://cloudflared:2000/ready"
TAILSCALE_HEALTH = "http://tailscale:9002/healthz"
PROBE_TIMEOUT = 2.0
HELPER_WAIT = 4.0
SEEN_FRESH = 15 * 60.0  # a visit through a door within this long says the door is open
# A helper action runs in the background and may take minutes (an image pull, a VPN test, a switch): after it was
# taken the card shows its progress, and the page polls access-status, until the target state or this limit (#377's
# async actions; the lead, 2026-12-04). Slow is never a reason to say "run it by hand".
STARTING = 300.0
TEST_EVERY = 30.0  # a second VPN Test within this long answers the last one
# The helper's answer when its unit names no Compose file (production's): one code for both sides (#378 S4;
# connector_actions.NOT_CONFIGURED, the self-healing team's helper too).
NOT_CONFIGURED_CODE = "not_configured"
# What Switch restarts, said before the press (the lead, day 31): everything in gluetun's network namespace.
NOT_CONFIGURED = "VPN not configured: downloads stay off until you set one up here."
SWITCH_RESTARTS = ("Switching restarts the VPN and everything that goes through it: downloads, and where they run, the "
                   "engine that starts films fast and the search index. They pause for about 1–2 minutes; films "
                   "already in your library keep playing.")
MAX_SECRET = 2048
MAX_CONF = 4096

# The helper's names for what it may do (its own allowlist refuses any other; connector_actions.ACTIONS).
HELPER_ACTIONS = frozenset({"connect-cloudflare", "disconnect-cloudflare", "connect-tailscale", "disconnect-tailscale",
                            "test-vpn", "apply-vpn", "access-status"})
# What to run by hand when the helper is there but acts on no Compose file, and the card knows the door is off (the
# same commands the helper runs). Never for the VPN: on production that would recreate gluetun from the wrong file.
MANUAL = {
    "connect-cloudflare": "docker compose --profile cloudflare up -d cloudflared",
    "disconnect-cloudflare": "docker compose --profile cloudflare rm -sf cloudflared",
    "connect-tailscale": "docker compose --profile tailscale up -d tailscale",
    "disconnect-tailscale": "docker compose --profile tailscale rm -sf tailscale",
}


# --- the doors visits came in by (serve.door), for "set up outside Clearstream" -----------------------------------
# door ("cloudflare" or "tailnet") -> (when, the Host it named). A household fact about the server's own ways in:
# no account, no path, nothing a member sent beyond the name of the address they opened.
_seen: dict[str, tuple[float, str]] = {}


HOSTNAME = re.compile(r"^(?=.{1,253}(:|$))([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}(:\d{1,5})?$")


def saw(door: str, host: str) -> None:
    """Called for every request on the proxy port (serve.ProxyPortOnly); costs one dict write. Only a plain host name
    (and port) is kept: never "a@evil.example" or anything else a Host can carry (the desk's nit)."""
    host = (host or "").lower()
    if door in ("cloudflare", "tailnet") and HOSTNAME.match(host):
        _seen[door] = (time.time(), host)


def seen(door: str, now: float | None = None) -> tuple[float, str] | None:
    found = _seen.get(door)
    if found and (now or time.time()) - found[0] < SEEN_FRESH:
        return found
    return None


# --- the VPN providers (gluetun v3.41's VPN_SERVICE_PROVIDER values) ----------------------------------------------
@dataclass(frozen=True, slots=True)
class Provider:
    label: str
    types: tuple[str, ...]  # "wireguard", "openvpn": what gluetun supports for it
    forwarding: str  # "native" (gluetun asks the provider for a port), "static" (you pick it in the provider's
    # account and type it here) or "" (the provider forwards no port)
    wg_fields: tuple[str, ...] = ("private_key", "addresses")


# From gluetun's wiki for v3.41 (github.com/qdm12/gluetun-wiki, setup/providers). A provider not here can still be used
# with "Upload a WireGuard .conf" (custom). Mullvad is one entry among the others, nothing more.
PROVIDERS: dict[str, Provider] = {
    "airvpn": Provider("AirVPN", ("wireguard", "openvpn"), "static", ("private_key", "addresses", "preshared_key")),
    "cyberghost": Provider("CyberGhost", ("openvpn",), ""),
    "expressvpn": Provider("ExpressVPN", ("openvpn",), ""),
    "fastestvpn": Provider("FastestVPN", ("wireguard", "openvpn"), ""),
    "giganews": Provider("Giganews", ("openvpn",), ""),
    "hidemyass": Provider("HideMyAss", ("openvpn",), ""),
    "ipvanish": Provider("IPVanish", ("openvpn",), ""),
    "ivpn": Provider("IVPN", ("wireguard", "openvpn"), ""),
    "mullvad": Provider("Mullvad", ("wireguard",), ""),
    "nordvpn": Provider("NordVPN", ("wireguard", "openvpn"), "", ("private_key",)),
    "perfect privacy": Provider("Perfect Privacy", ("openvpn",), "native"),
    "privado": Provider("Privado", ("openvpn",), ""),
    "private internet access": Provider("Private Internet Access", ("openvpn",), "native"),
    "privatevpn": Provider("PrivateVPN", ("openvpn",), "native"),
    "protonvpn": Provider("Proton VPN", ("wireguard", "openvpn"), "native", ("private_key",)),
    "purevpn": Provider("PureVPN", ("openvpn",), ""),
    "slickvpn": Provider("SlickVPN", ("openvpn",), ""),
    "surfshark": Provider("Surfshark", ("wireguard", "openvpn"), ""),
    "torguard": Provider("TorGuard", ("openvpn",), ""),
    "vpn secure": Provider("VPNSecure", ("openvpn",), ""),
    "vpn unlimited": Provider("VPN Unlimited", ("openvpn",), ""),
    "vyprvpn": Provider("VyprVPN", ("openvpn",), ""),
    "windscribe": Provider("Windscribe", ("wireguard", "openvpn"), "", ("private_key", "addresses", "preshared_key")),
}
TYPE_LABELS = {"wireguard": "WireGuard", "openvpn": "OpenVPN"}
FIELD_LABELS = {"private_key": "WireGuard private key", "addresses": "WireGuard address",
                "preshared_key": "WireGuard preshared key", "user": "OpenVPN username", "password": "OpenVPN password"}
# Each field's secret file in the VPN folder, and the gluetun variable that points at it (gluetun reads *_SECRETFILE).
SECRET_FILES = {"private_key": ("wireguard_private_key", "WIREGUARD_PRIVATE_KEY_SECRETFILE"),
                "addresses": ("wireguard_addresses", "WIREGUARD_ADDRESSES_SECRETFILE"),
                "preshared_key": ("wireguard_preshared_key", "WIREGUARD_PRESHARED_KEY_SECRETFILE"),
                "user": ("openvpn_user", "OPENVPN_USER_SECRETFILE"),
                "password": ("openvpn_password", "OPENVPN_PASSWORD_SECRETFILE")}
OPTIONAL = frozenset({"preshared_key"})

WG_KEY = re.compile(r"^[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]=$")
COUNTRIES = re.compile(r"^[A-Za-z][A-Za-z .,'-]{0,199}$")
PORTS = re.compile(r"^\d{1,5}(,\d{1,5}){0,3}$")
CF_RUN = re.compile(r"[A-Za-z0-9+/=_-]{80,}")
TS_AUTHKEY = re.compile(r"^tskey-[A-Za-z0-9-]{10,200}$")
TS_NAME = re.compile(r"^[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63}){2,4}\Z")  # \Z: "$" also matches before a final newline


class Invalid(ValueError):
    """What the administrator typed can't be used; ``str()`` says why in plain words (never the value)."""


def _plain(value: str, limit: int = 256) -> str:
    """One line of printable text, or Invalid: a newline would add a variable to an env file."""
    value = (value or "").strip()
    if len(value) > limit or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise Invalid("That has characters that can’t be used.")
    return value


def _addresses(value: str) -> str:
    """WireGuard addresses, IPv4 only (Clearstream's gluetun runs with IPv6 off): "10.99.1.2/32"."""
    kept = []
    for part in _plain(value).replace(" ", "").split(","):
        if not part:
            continue
        try:
            net = ipaddress.ip_interface(part if "/" in part else f"{part}/32")
        except ValueError:
            raise Invalid("The WireGuard address should look like 10.99.1.2/32.") from None
        if net.version == 4:
            kept.append(str(net))
    if not kept:
        raise Invalid("The WireGuard address needs an IPv4 address, like 10.99.1.2/32.")
    return ",".join(kept)


def check_field(field: str, value: str) -> str:
    if field in ("private_key", "preshared_key"):
        value = _plain(value)
        if not WG_KEY.match(value):
            raise Invalid(f"That isn’t a {FIELD_LABELS[field]} (44 characters ending in “=”).")
        return value
    if field == "addresses":
        return _addresses(value)
    value = _plain(value)
    if not value:
        raise Invalid(f"Add the {FIELD_LABELS[field]}.")
    return value


def parse_wireguard_conf(text: str) -> dict[str, str]:
    """A WireGuard .conf (what a provider's "download config" gives) as gluetun's custom fields. Raises Invalid."""
    if len(text) > MAX_CONF:
        raise Invalid("That file is too big to be a WireGuard .conf.")
    section, found, peers = "", {}, 0
    wanted = {"interface": ("privatekey", "address"), "peer": ("publickey", "presharedkey", "endpoint")}
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
            peers += section == "peer"
            continue
        key, _, value = line.partition("=")
        key, value = key.strip().lower(), value.strip()
        if key in wanted.get(section, ()) and key not in found and (section != "peer" or peers == 1):
            found[key] = value  # the first [Peer] only: never one peer's key with another's endpoint
    missing = [k for k in ("privatekey", "address", "publickey", "endpoint") if not found.get(k)]
    if missing:
        raise Invalid("That .conf is missing its PrivateKey, Address, PublicKey or Endpoint.")
    host, _, port = found["endpoint"].rpartition(":")
    try:
        ip = ipaddress.IPv4Address(host)
    except ValueError:
        raise Invalid("gluetun needs the server’s IPv4 address in Endpoint, not a name. Most providers offer a "
                      "config with addresses.") from None
    if not port.isdigit() or not 0 < int(port) < 65536:
        raise Invalid("The Endpoint needs a port, like 51820.")
    out = {"private_key": check_field("private_key", found["privatekey"]),
           "addresses": check_field("addresses", found["address"]),
           "public_key": check_field("private_key", found["publickey"]),  # the same shape as a private key
           "endpoint_ip": str(ip), "endpoint_port": port}
    if found.get("presharedkey"):
        out["preshared_key"] = check_field("preshared_key", found["presharedkey"])
    return out


def vpn_config(change: dict[str, Any]) -> dict[str, Any]:
    """What the administrator chose, checked: ``{"provider", "type", "fields", "countries", "forward", "ports",
    "custom"}``. Raises Invalid. Nothing here is written yet."""
    conf = change.get("wireguard_conf")
    countries = _plain(str(change.get("countries") or ""), 200)
    if countries and not COUNTRIES.match(countries):
        raise Invalid("Countries should be names separated by commas, like Netherlands, Sweden.")
    ports = _plain(str(change.get("ports") or ""), 40).replace(" ", "")
    if ports and (not PORTS.match(ports) or not all(0 < int(p) < 65536 for p in ports.split(","))):
        raise Invalid("Forwarded ports should be numbers separated by commas, like 51234.")
    if conf:
        custom = parse_wireguard_conf(str(conf))
        return {"provider": "custom", "type": "wireguard", "custom": custom, "countries": "", "forward": bool(ports),
                "ports": ports, "fields": {k: custom[k] for k in ("private_key", "addresses", "preshared_key")
                                           if k in custom}}
    provider = str(change.get("provider") or "")
    spec = PROVIDERS.get(provider)
    if spec is None:
        raise Invalid("Pick your VPN provider, or upload a WireGuard .conf.")
    kind = str(change.get("type") or spec.types[0])
    if kind not in spec.types:
        raise Invalid(f"gluetun connects to {spec.label} with {' or '.join(TYPE_LABELS[t] for t in spec.types)} only.")
    wanted = spec.wg_fields if kind == "wireguard" else ("user", "password")
    given = change.get("fields") or {}
    fields = {}
    for field in wanted:
        value = given.get(field)
        if value in (None, "") and field in OPTIONAL:
            continue
        fields[field] = check_field(field, str(value or ""))
    forward = bool(change.get("forward")) and spec.forwarding != ""
    if spec.forwarding == "static" and forward and not ports:
        raise Invalid(f"Type the port {spec.label} forwarded for you (in its client area, under Ports).")
    return {"provider": provider, "type": kind, "fields": fields, "countries": countries, "forward": forward,
            "ports": ports if spec.forwarding == "static" and forward else "", "custom": None}


def gluetun_env(config: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """gluetun's variables and the secret files for one set-up: (env, {file name: content}). The env names no secret:
    each secret is a file gluetun reads through its ``*_SECRETFILE`` variable. Works for any provider gluetun knows."""
    env = {"VPN_SERVICE_PROVIDER": config["provider"], "VPN_TYPE": config["type"]}
    secrets: dict[str, str] = {}
    for field, value in config["fields"].items():
        name, variable = SECRET_FILES[field]
        secrets[name] = value
        env[variable] = f"{SECRET_MOUNT}/{name}"
    custom = config.get("custom")
    if custom:
        env.update(WIREGUARD_ENDPOINT_IP=custom["endpoint_ip"], WIREGUARD_ENDPOINT_PORT=custom["endpoint_port"],
                   WIREGUARD_PUBLIC_KEY=custom["public_key"])
    if config.get("countries"):
        env["SERVER_COUNTRIES"] = config["countries"]
    spec = PROVIDERS.get(config["provider"])
    if config.get("forward") and spec is not None and spec.forwarding == "native":
        env.update(VPN_PORT_FORWARDING="on", PORT_FORWARD_ONLY="on")  # only servers that can forward
    else:
        env["VPN_PORT_FORWARDING"] = "off"
    if config.get("ports"):  # a port the provider forwards to you (AirVPN, a custom server): let it in on the tunnel
        env["FIREWALL_VPN_INPUT_PORTS"] = config["ports"]
    return env, secrets


def env_text(env: dict[str, str]) -> str:
    for key, value in env.items():  # checked again here: the file is read by Compose on the host
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or any(c in value for c in "\n\r\0"):
            raise Invalid("A value can’t be written to gluetun’s file.")
    # CLEARSTREAM_VPN=1: gluetun's entrypoint starts only with it (docker-compose.yml, "No VPN, no downloads").
    return "# Written by Clearstream (Settings → Connectors → VPN). docs/CONNECTORS.md\nCLEARSTREAM_VPN=1\n" + "".join(
        f"{k}={v}\n" for k, v in env.items())


# --- the files --------------------------------------------------------------------------------------------------
_note_lock = threading.Lock()  # one read-modify-write of state.json at a time (the desk's nit)
_settle_lock = threading.Lock()  # one settle_switch at a time: two pages settling one switch (#386 re-review B-1)
KEPT = ".kept"  # in PREVIOUS: keep_previous ran, so an empty name there means "had none", not "already forgotten"


def _write(path: Path, text: str) -> None:
    """Atomically, mode 0600, its folder 0700 (connectors.Store._write's way), through a unique temporary file."""
    folder = path.parent
    folder.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(folder, 0o700)
    fd, part = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".part", dir=folder)  # 0600 by mkstemp
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.replace(part, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(part)
        raise


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""


CANDIDATE_FILES = ("gluetun.env", "wireguard_private_key", "wireguard_addresses", "wireguard_preshared_key",
                   "openvpn_user", "openvpn_password", "wg0.conf")  # connector_actions.CANDIDATE_FILES
# A test still "running" after this long stopped without an answer (#378 re-review 5), when no job says whether it
# runs: connector_actions.test_vpn's own time limits add up to about 6.5 minutes (an image pull, the tunnel, removal).
TEST_STALE = 420.0
PREVIOUS = "vpn-previous"  # the live set-up before a Switch, put back if the switch never reached gluetun (re-review 3)
# The files a Switch replaces (promote_vpn) and so the only ones it may put back: never wg0.conf, which an install
# migrated with WIREGUARD_CONF reads and Clearstream never writes (#386 S1).
PROMOTED = (*(name for name, _ in SECRET_FILES.values()), GLUETUN_ENV)
# An apply-vpn job still "running" this long after its press died with the helper: its commands are time-bounded
# (connector_actions.perform: an inspect and one `compose up` of at most 300 s).
SWITCH_LOST = 900.0


def config_fingerprint(folder: Path) -> str:
    """A saved set-up's fingerprint (connector_actions.config_fingerprint computes the same on the host): a test
    result names the set-up it tested, and Switch goes ahead only on a passing test of THIS one (re-review 6)."""
    digest, found = hashlib.sha256(), False
    for name in CANDIDATE_FILES:
        try:
            data = (folder / name).read_bytes()
        except OSError:
            continue
        found = found or name == "gluetun.env"
        digest.update(name.encode() + b"\0" + data + b"\0")
    return digest.hexdigest()[:16] if found else ""


def key_hash(key: str) -> str:
    """A WireGuard key's short fingerprint, to tell "the same key" without holding the other key (the helper reports
    the live gluetun's the same way: connector_actions.live_key_hash). 64 bits of SHA-256 of 256 random bits."""
    return hashlib.sha256("".join(key.split()).encode()).hexdigest()[:16] if key.strip() else ""


def serve_config(public: bool) -> str:
    """Tailscale's serve config for the sidecar: HTTPS on 443 to the app. ``AllowFunnel`` false keeps it to the
    tailnet (the default); true opens it to the internet through Funnel. tailscale reloads the file by itself (it sees
    the change because the folder is bound, not the file: #378 B1)."""
    site = "${TS_CERT_DOMAIN}:443"
    return json.dumps({"TCP": {"443": {"HTTPS": True}},
                       "Web": {site: {"Handlers": {"/": {"Proxy": "http://app:8000"}}}},
                       "AllowFunnel": {site: bool(public)}}, indent=2) + "\n"


def cloudflare_token(pasted: str) -> str:
    """The tunnel token from what was pasted: the token, or the dashboard's whole
    ``cloudflared service install <token>`` line. A token is base64 JSON naming an account, a tunnel and a secret.
    Raises Invalid."""
    pasted = (pasted or "").strip()
    if len(pasted) > MAX_SECRET:
        raise Invalid("That’s too long to be a tunnel token.")
    for candidate in sorted(CF_RUN.findall(pasted), key=len, reverse=True)[:3]:
        try:
            data = json.loads(base64.b64decode(candidate + "=" * (-len(candidate) % 4), validate=False))
        except (binascii.Error, ValueError):
            continue
        if isinstance(data, dict) and all(isinstance(data.get(k), str) and data[k] for k in ("a", "t", "s")):
            return candidate
    raise Invalid("That isn’t a tunnel token. In Cloudflare, open the tunnel and copy the token from its "
                  "install command.")


class Access:
    """The connectors' files (one per app). Blocking: call from a worker thread."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def __repr__(self) -> str:  # never a value
        return f"Access({self.root})"

    def path(self, *parts: str) -> Path:
        return self.root.joinpath(*parts)

    def has(self, *parts: str) -> bool:
        return bool(_read(self.path(*parts)))

    def state(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path(STATE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return data if isinstance(data, dict) else {}

    def note(self, **changes: Any) -> dict[str, Any]:
        with _note_lock:
            data = self.state() | changes
            _write(self.path(STATE), json.dumps(data))
        return data

    def set_cloudflare(self, token: str | None) -> None:
        if token:
            _write(self.path(CF_TOKEN), cloudflare_token(token) + "\n")
        else:
            with contextlib.suppress(FileNotFoundError):
                self.path(CF_TOKEN).unlink()

    def set_tailscale(self, key: str | None, public: bool | None) -> None:
        if key is not None:
            key = key.strip()
            if not key:
                with contextlib.suppress(FileNotFoundError):
                    self.path(TS_KEY).unlink()
            elif not TS_AUTHKEY.match(key):
                raise Invalid("That isn’t a Tailscale auth key (it starts with “tskey-”).")
            else:
                _write(self.path(TS_KEY), key + "\n")
        if public is not None or not self.path(TS_SERVE).exists():
            public = bool(public) if public is not None else bool(self.state().get("tailscale_public"))
            _write(self.path(TS_SERVE), serve_config(public))
            self.note(tailscale_public=public)

    def save_vpn(self, config: dict[str, Any]) -> None:
        """A checked set-up into the candidate folder (gluetun-check's). The live one changes only on Apply."""
        env, secrets = gluetun_env(config)
        folder = self.path(CANDIDATE)
        for name, _ in SECRET_FILES.values():  # a field this set-up has no use for leaves no old file behind
            if name not in secrets:
                with contextlib.suppress(FileNotFoundError):
                    (folder / name).unlink()
        for name, value in secrets.items():
            _write(folder / name, value + "\n")
        _write(folder / GLUETUN_ENV, env_text(env))
        label = "Custom WireGuard" if config["provider"] == "custom" else PROVIDERS[config["provider"]].label
        self.note(vpn_candidate={"provider": config["provider"], "label": label, "type": config["type"],
                                 "forward": config["forward"], "ports": config["ports"],
                                 "countries": config["countries"], "at": time.time(),
                                 "config": config_fingerprint(folder)}, vpn_test=None)

    def same_key_as_live(self, live_hash: str = "") -> bool:
        """The candidate's WireGuard key is the live tunnel's, whether Clearstream wrote the live one or it was set up
        outside (``live_hash``, the helper's fingerprint of the key the running gluetun reads, #378 S2). A test would
        use one key twice at once and can drop the live tunnel, so Test refuses."""
        mine = key_hash(_read(self.path(CANDIDATE, "wireguard_private_key")))
        return bool(mine) and mine in {key_hash(_read(self.path(LIVE, "wireguard_private_key"))), live_hash}

    def live_vpn(self) -> dict[str, str]:
        """The live files a Switch replaces, as promote_vpn returns them (kept before it writes: #386 S-2)."""
        return {name: _read(self.path(LIVE, name)) for name in PROMOTED}

    def promote_vpn(self) -> dict[str, str]:
        """The candidate becomes the live set-up gluetun reads at its next start (file by file, the env last).
        Returns what was there before, for ``restore`` when the helper doesn't take the switch."""
        src, dst = self.path(CANDIDATE), self.path(LIVE)
        if not self.has(CANDIDATE, GLUETUN_ENV):
            raise Invalid("Save a VPN set-up first.")
        before = {name: _read(dst / name) for name in PROMOTED}
        for name in PROMOTED:
            value = _read(src / name)
            if value:
                _write(dst / name, value + "\n")
            else:
                with contextlib.suppress(FileNotFoundError):
                    (dst / name).unlink()
        return before

    def keep_previous(self, before: dict[str, str]) -> None:
        """The live set-up from before a Switch, kept (0600) until the helper says how the switch went."""
        for name, value in before.items():
            path = self.path(PREVIOUS, name)
            if value:
                _write(path, value + "\n")
            else:
                with contextlib.suppress(FileNotFoundError):
                    path.unlink()
        _write(self.path(PREVIOUS, KEPT), "1\n")  # last: the set is whole

    def previous(self) -> dict[str, str] | None:
        """What keep_previous kept: only the names a Switch replaces (S1: an empty name here is deleted on restore).
        None once forgotten (or never whole): restoring that would delete every live file (#386 re-review B-1)."""
        if not self.path(PREVIOUS, KEPT).exists():
            return None
        return {name: _read(self.path(PREVIOUS, name)) for name in PROMOTED}

    def forget_previous(self) -> None:
        for name in (KEPT, *CANDIDATE_FILES):  # the marker first: a half-forgotten set is never restored
            with contextlib.suppress(FileNotFoundError):
                self.path(PREVIOUS, name).unlink()

    def restore_vpn(self, before: dict[str, str]) -> None:
        dst = self.path(LIVE)
        for name, value in before.items():
            if value:
                _write(dst / name, value + "\n")
            else:
                with contextlib.suppress(FileNotFoundError):
                    (dst / name).unlink()


def of(state: Any) -> Access:
    found = getattr(state, "_access", None)
    if found is None:
        found = Access(state.settings.data_dir / "secrets" / FOLDER)
        state._access = found
    return found


# --- the helper ---------------------------------------------------------------------------------------------------
async def helper(settings: Any, action: str, timeout: float = HELPER_WAIT,
                 params: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """One request to the host helper (app/hosthealth.py's client, the self-healing team's), or None when there is no
    helper here: not installed, not answering, or that module not in this build yet. ``params``: only job-status's
    {"job": id}, sent when the client can carry params (else None: the card reads status's jobs instead)."""
    if action not in HELPER_ACTIONS and action not in ("status", "job-status"):
        raise ValueError(action)
    try:
        from app.hosthealth import HelperUnavailable, ask_helper  # type: ignore[import-not-found,unused-ignore]
    except ImportError:
        return None
    if params is not None and "params" not in inspect.signature(ask_helper).parameters:
        return None
    try:
        return await (ask_helper(settings, action, timeout, params=params) if params is not None
                      else ask_helper(settings, action, timeout))
    except HelperUnavailable as exc:
        if action in CHANGES and str(exc) == "TimeoutError":
            # The helper is there (the card read its status a moment ago) but didn't answer in time: the action may
            # well be running. Treat it as taken and let the card's progress and access-status tell (never "by hand").
            return {"ok": True, "accepted": True, "pending": True}
        return None


CHANGES = HELPER_ACTIONS - {"access-status"}
VERBS = {"connect": ("Connecting…", "connect"), "disconnect": ("Disconnecting…", "disconnect"),
         "apply": ("Switching the VPN… downloads pause for about 1–2 minutes.", "switch")}


# #377's job contract: a press answers {"ok": true, "accepted": true, "job": "<12 hex>"}; job-status {"job": id}
# answers {"ok": true, "job": {"action", "state": running|done|failed, "started", "ok", "words", "finished"}}; status's
# snapshot lists the last 20 under "jobs" (id -> job). The card remembers each press's id (JOB_KEYS) and follows it.
JOB_ID = re.compile(r"^[0-9a-f]{12}\Z")
JOB_KEYS = {"connect-cloudflare": "cloudflare_job", "disconnect-cloudflare": "cloudflare_job",
            "connect-tailscale": "tailscale_job", "disconnect-tailscale": "tailscale_job",
            "test-vpn": "vpn_test_job", "apply-vpn": "vpn_switch_job"}


def job_of(raw: Any) -> dict[str, Any] | None:
    """One of #377's jobs as the cards read it: {"action", "running", "ok", "words", "at"}."""
    if not isinstance(raw, dict) or raw.get("action") not in JOB_KEYS or raw.get("state") not in (
            "running", "done", "failed"):
        return None
    running = raw["state"] == "running"
    try:
        at = float(raw.get("finished") or raw.get("started") or 0)
    except (TypeError, ValueError):
        return None
    return {"action": raw["action"], "running": running, "ok": None if running else raw["state"] == "done",
            "words": str(raw.get("words") or "")[:200], "at": at}


async def tracked_jobs(settings: Any, st: dict[str, Any], snap: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The jobs of the presses this page made (their ids in state.json): from status's "jobs", else job-status."""
    listed = (snap or {}).get("jobs") if isinstance((snap or {}).get("jobs"), dict) else {}
    found = []
    for key in sorted(set(JOB_KEYS.values())):
        ident = st.get(key)
        if not isinstance(ident, str) or not JOB_ID.match(ident):
            continue
        raw = listed.get(ident)
        # status's snapshot is reused for a few seconds (#377's SNAPSHOT_TTL), so a job it lists as running may have
        # ended: job-status reads the job afresh (and finds one status no longer lists)
        if raw is None or (isinstance(raw, dict) and raw.get("state") == "running"):
            answer = await helper(settings, "job-status", HELPER_WAIT, params={"job": ident})
            raw = answer["job"] if answer and answer.get("ok") and isinstance(answer.get("job"), dict) else raw
        if (normal := job_of(raw)) is not None:
            found.append(normal)
    return found


def job(extra: dict[str, Any] | None, actions: tuple[str, ...], now: float) -> dict[str, Any] | None:
    """The helper's latest job among ``actions``, when recent: {"action", "running", "ok", "words", "at"}. First the
    jobs this page's presses got ids for (#377's contract, ``extra["jobs"]`` filled by view), then, as a fallback for
    a helper without job ids, connector_actions' last-action.json read through access-status."""
    mine = [j for j in (extra or {}).get("jobs") or [] if j.get("action") in actions]
    found = max(mine, key=lambda j: j["at"]) if mine else (extra or {}).get("last_action")
    if not isinstance(found, dict) or found.get("action") not in actions:
        return None
    try:
        recent = now - float(found.get("at") or 0) < STARTING
    except (TypeError, ValueError):
        return None
    return found if recent else None


async def _probe(http: httpx.AsyncClient, url: str) -> dict[str, Any] | None:
    """A sidecar's own health answer on the edge network: {"ok", "connections"}, or None when no sidecar of ours
    answered (cloudflared's /ready and tailscale's /healthz answer 200 or 503, nothing else)."""
    try:
        answer = await http.get(url, timeout=PROBE_TIMEOUT, follow_redirects=False)
    except httpx.HTTPError:
        return None
    if answer.status_code != 200 and answer.status_code < 500:
        return None
    conns = None
    with contextlib.suppress(ValueError, AttributeError, TypeError):
        conns = int(answer.json().get("readyConnections"))
    return {"ok": answer.status_code == 200, "connections": conns}


def _ago(at: float, now: float) -> str:
    minutes = int((now - at) // 60)
    return "just now" if minutes < 1 else f"{minutes} min ago"


def _card(name: str, state: str, words: str, *, outside: bool = False, address: str = "", actions: tuple[str, ...] = (),
          **extra: Any) -> dict[str, Any]:
    """``actions``: the buttons the card may offer ("connect", "disconnect"). Never one that could start a second
    tunnel beside one set up outside, or one Clearstream can't see (#378 S7)."""
    return {"name": name, "state": state, "outside": outside, "words": words, "address": address,
            "actions": list(actions), **extra}


def door_card(name: str, label: str, files: Access, st: dict[str, Any], own: dict[str, Any] | None,
              outside: str | None, outside_down: str | None, address: str, snap_known: bool, now: float,
              connected: str, broken: str, extra: dict[str, Any] | None = None, **base: Any) -> dict[str, Any]:
    """Cloudflare's or Tailscale's card. ``outside``: words when a set-up made outside Clearstream works;
    ``outside_down``: when it is there but down. Clearstream's own sidecar is the one ``own`` (its probe) answers.
    While the helper's Connect or Disconnect runs, the card shows its progress; a failed one says why."""
    ours = bool(st.get(f"{name}_on"))  # set only once the helper took Connect (#378 S3)
    running = job(extra, (f"connect-{name}", f"disconnect-{name}"), now)
    if running and running.get("running"):
        verb = running["action"].split("-")[0]
        return _card(name, "starting", VERBS[verb][0], address=address, **base)
    if own is not None and own["ok"]:
        return _card(name, "connected", connected, address=address, actions=("disconnect",), **base)
    if running and running.get("ok") is False:
        return _card(name, "degraded", f"Couldn’t {VERBS[running['action'].split('-')[0]][1]}: "
                     f"{str(running.get('words') or 'the helper said no')[:160]}.", address=address,
                     actions=("connect", "disconnect") if ours else ("connect",), **base)
    if ours and now - float(st.get(f"{name}_at") or 0) < STARTING:
        return _card(name, "starting", "Connecting…", address=address, actions=("disconnect",), **base)
    if ours or own is not None:
        return _card(name, "degraded", broken if own is not None else f"The {label} isn’t running.",
                     address=address, actions=("connect", "disconnect"), **base)
    if outside_down:
        return _card(name, "degraded", outside_down, outside=True, address=address, **base)
    if outside:
        return _card(name, "outside", outside, outside=True, address=address, **base)
    if not snap_known:
        return _card(name, "unknown", "Can’t check from here without the host helper. A tunnel set up on this "
                     "server by hand may well be working.", **base)
    return _card(name, "off", "Off.", actions=("connect",), **base)


def cloudflare_card(files: Access, st: dict[str, Any], own: dict[str, Any] | None, snap: dict[str, Any] | None,
                    now: float, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    door = seen("cloudflare", now)
    tunnel = (snap or {}).get("tunnel") or {}
    unit_up = tunnel.get("active") == "active"
    outside = None
    if unit_up and tunnel.get("connections"):
        outside = "Connected (set up outside Clearstream)."
    elif door:
        outside = f"Connected (set up outside Clearstream). Last visit {_ago(door[0], now)}."
    links = f" {own['connections']} links to Cloudflare." if own and own.get("connections") else ""
    return door_card("cloudflare", "tunnel", files, st, own, outside,
                     "Set up outside Clearstream, but not linked to Cloudflare right now."
                     if unit_up and not tunnel.get("connections") else None,
                     f"https://{door[1]}" if door else "", snap is not None, now, "Connected." + links,
                     "The tunnel isn’t linked to Cloudflare. Check the token, or that this server reaches the "
                     "internet.", extra=extra, token_set=files.has(CF_TOKEN))


def tailscale_card(files: Access, st: dict[str, Any], own: dict[str, Any] | None, snap: dict[str, Any] | None,
                   extra: dict[str, Any] | None, now: float) -> dict[str, Any]:
    public = bool(st.get("tailscale_public"))
    door = seen("tailnet", now)
    name = str((extra or {}).get("tailscale_name") or "")
    joined = job(extra, ("connect-tailscale",), now)
    if not TS_NAME.match(name) and joined and joined.get("ok") and TS_NAME.match(str(joined.get("words") or "")):
        name = str(joined["words"])  # #377: a connect job's words are the node's DNS name
    outside_url = str((extra or {}).get("outside_serve") or "")
    address = (f"https://{name}" if TS_NAME.match(name) else outside_url if outside_url.startswith("https://")
               else f"https://{door[1]}" if door else "")
    host = (snap or {}).get("tailscale") or {}
    there = outside_url.startswith("https://") or bool(door)
    down = there and host.get("state") not in (None, "unknown", "Running")
    reach = "anyone with the link (Funnel)" if public else "your tailnet only"
    return door_card("tailscale", "Tailscale node", files, st, own,
                     "Connected (set up outside Clearstream)." if there and not down else None,
                     "Set up outside Clearstream, but this server is off the tailnet." if down else None,
                     address, snap is not None, now, f"Connected. Open to {reach}.",
                     "Not on your tailnet. The auth key may have expired: add a new one.",
                     extra=extra, key_set=files.has(TS_KEY), public=public)


# #528 r2 review follow-up 1: the helper's VPN switch is off (its snapshot lists apply-vpn in "fixes_off"; every
# install that hasn't opted in through helper.env, production included). Switch is refused and a WireGuard test can't
# check the live key, so the card says that, not "needs the host helper" or "couldn't check".
VPN_FIXES_OFF = ("Switching the VPN from here is turned off on this server, and so is the key check a WireGuard test "
                 "needs. docs/CONNECTORS.md says how to turn them on.")


def vpn_fixes_off(snap: dict[str, Any] | None) -> bool:
    off = (snap or {}).get("fixes_off")
    return isinstance(off, list) and "apply-vpn" in off


def vpn_card(files: Access, st: dict[str, Any], snap: dict[str, Any] | None,
             extra: dict[str, Any] | None, now: float | None = None, seen: bool = False) -> dict[str, Any]:
    """``managed``: the running gluetun was created from the Compose file the helper acts on
    (connector_actions.vpn_managed, its compose label), never inferred from a gluetun.env on disk (#378 S1). Only then
    may Switch recreate it; an outside VPN is shown, never switched, and never offered a command to recreate it."""
    extra = extra or {}
    can_act = bool(extra.get("compose"))
    managed = extra.get("vpn_managed") is True
    gluetun = ((snap or {}).get("containers") or {}).get("clearstream-gluetun")
    live, candidate = st.get("vpn_live"), st.get("vpn_candidate")
    now = time.time() if now is None else now
    testing = next((j for j in extra.get("jobs") or [] if j.get("action") == "test-vpn"), None)
    test = this_test(extra.get("vpn_test"), candidate, now, testing)
    same = files.same_key_as_live(str(extra.get("live_key_hash") or ""))
    found = extra.get("live_vpn") or {}
    # Fail closed (re-review 4, #386 S2): a gluetun is there that isn't known to be OpenVPN (WireGuard, or a read that
    # failed: {"unknown": true}) and its key couldn't be fingerprinted: no test. None is "no gluetun" only.
    unchecked = (bool(candidate) and candidate.get("type") == "wireguard" and isinstance(extra.get("live_vpn"), dict)
                 and not found.get("refused") and found.get("type") != "openvpn" and not extra.get("live_key_hash"))
    base = {"live": live if managed else None, "candidate": candidate, "test": test, "same_key": same,
            "key_unchecked": unchecked, "restarts": SWITCH_RESTARTS, "can_test": False, "can_switch": False,
            "switch_ready": False, "off": VPN_FIXES_OFF if vpn_fixes_off(snap) else None}
    if gluetun is None:
        # #412 review N5: ``seen`` (app/grab.py's vpn_seen, production's): downloads worked through a VPN here, so
        # "still need a VPN" was wrong there
        return _card("vpn", "unknown", "Can’t check the VPN from here without the host helper (a small optional "
                     "service on the server machine). " + ("Downloads have worked through a VPN here before." if seen
                     else "Downloads still need a VPN: set it up in Settings → Connectors."), **base)
    missing = gone(gluetun, extra)
    # A test needs the helper to act and a key that is known not to be the live one (whoever set the live one up).
    base["can_test"] = can_act and bool(candidate) and not same and not unchecked
    base["can_switch"] = can_act and bool(candidate) and (managed or missing) and not base["off"]
    base["switch_ready"] = base["can_switch"] and bool(test and test.get("ok"))  # a pass of THIS set-up
    healthy = gluetun.get("status") == "running" and gluetun.get("health") in (None, "healthy")
    if st.get("vpn_pending"):  # a Switch settle_switch couldn't settle yet: no second one over it (B1)
        switching = switch_job(st, extra)  # running, or ended without the evidence to settle it (still checking)
        early = bool(switching.get("running")) if switching is not None else now - float(
            st.get("vpn_switch_at") or 0) < STARTING
        return _card("vpn", "starting", VERBS["apply"][0] if early else "Still checking how the VPN switch went…",
                     **{**base, "can_test": False, "can_switch": False, "switch_ready": False})
    other = job(extra, ("apply-vpn",), now)  # a recent switch this state.json holds no press for (it was lost)
    if other and other.get("running"):
        return _card("vpn", "starting", VERBS["apply"][0], **{**base, "can_test": False, "can_switch": False})
    shown = vpn_state(found, missing, healthy, managed, base)
    result = st.get("vpn_switch_result")
    if isinstance(result, dict) and now - float(result.get("at") or 0) < STARTING:
        # Said as settle_switch left the files, which match the running gluetun either way (#386 B1).
        said = (" The VPN already restarted with the new set-up, so that one stays in use; check Settings → Health."
                if result.get("kept") else " The set-up that worked before stays in use.")
        shown["words"] = f"Couldn’t switch the VPN: {str(result.get('words') or '')[:160]}.{said} {shown['words']}"
    elif other and other.get("ok") is False:
        shown["words"] = f"Couldn’t switch the VPN: {str(other.get('words') or '')[:160]}. {shown['words']}"
    return shown


def vpn_state(found: dict[str, Any], missing: bool, healthy: bool, managed: bool,
              base: dict[str, Any]) -> dict[str, Any]:
    """The VPN card as the helper reads the running gluetun, no Switch in progress."""
    if found.get("refused") or missing:
        # Fail closed (docker-compose.yml's guard): gluetun refused to start without a gluetun.env, or there is none.
        return _card("vpn", "unconfigured", NOT_CONFIGURED, **base)
    if not healthy:
        return _card("vpn", "degraded", "The VPN isn’t connected, so downloads are paused.", outside=not managed,
                     **base)
    if managed:  # named as the helper reads the running gluetun, never from what was saved (re-review 3)
        name = provider_label(found)
        return _card("vpn", "connected", f"Connected through {name}." if name else "Connected.", **base)
    return _card("vpn", "outside", "Connected (set up outside Clearstream)." + described(found), outside=True, **base)


def this_test(test: Any, candidate: dict[str, Any] | None, now: float,
              job_: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The helper's last test, only when it tested the saved set-up as it is now (its ``config`` fingerprint: a new
    Save makes an older pass say nothing, re-review 6). A test reads "running" while its press's job does (``job_``,
    #377's; an image pull can take minutes); a job that ended, or without one a test "running" for over TEST_STALE,
    stopped without an answer (the helper restarted): never "Testing…" for good (re-review 5)."""
    if not isinstance(test, dict) or not candidate:
        return None
    if test.get("running"):
        if job_ is not None:  # (a job that ended a moment ago: its result may still be on its way to the file)
            ended = not job_.get("running") and now - float(job_.get("at") or 0) > TEST_EVERY
            return {"ok": False, "error": "stale"} if ended else {"running": True}
        try:
            stale = now - float(test.get("at") or 0) > TEST_STALE
        except (TypeError, ValueError):
            stale = True
        return {"ok": False, "error": "stale"} if stale else {"running": True}
    if not test.get("config") or test.get("config") != candidate.get("config"):
        return None
    return test


def provider_label(found: Any) -> str:
    """The live VPN's provider as the helper read it: "Mullvad", "a custom WireGuard server", or "" when unknown."""
    if not isinstance(found, dict) or not isinstance(found.get("provider"), str):
        return ""
    spec = PROVIDERS.get(found["provider"])
    return spec.label if spec else ("a custom WireGuard server" if found["provider"] == "custom" else "")


def described(found: Any) -> str:
    """The live VPN as the helper read it (connector_actions.live_vpn), in words: " Mullvad over WireGuard, no port
    forwarding." The owner's production reads so (2026-12-03). "" when unknown."""
    name = provider_label(found)
    if not name:
        return ""
    kind = TYPE_LABELS.get(str(found.get("type")))
    forward = "with a forwarded port" if found.get("forwarding") else "no port forwarding"
    return f" {name}{f' over {kind}' if kind else ''}, {forward}."


def gone(gluetun: dict[str, Any] | None, extra: dict[str, Any] | None) -> bool:
    """Docker says there is no gluetun: #377's status reads it "missing", or access-status's ``live_vpn`` is None
    (connector_actions.live_vpn: None only for Docker's "no such object", in either case; Docker 29 writes it lower
    case, which #377's status reads as "unknown")."""
    return (gluetun or {}).get("status") == "missing" or (extra is not None and "live_vpn" in extra
                                                          and extra["live_vpn"] is None)


def switch_job(st: dict[str, Any], extra: dict[str, Any] | None) -> dict[str, Any] | None:
    """The press's own apply-vpn job, whatever its age (#386 B1): by the id the press got (``vpn_switch_job``, which
    tracked_jobs reads into ``extra["jobs"]``), else connector_actions' last-action.json when it started after the
    press (one action runs at a time, and no second Switch is taken while one is pending)."""
    for found in (extra or {}).get("jobs") or []:
        if found.get("action") == "apply-vpn":
            return found
    last = (extra or {}).get("last_action")
    try:
        mine = isinstance(last, dict) and last.get("action") == "apply-vpn" and float(last.get("at") or 0) >= float(
            st.get("vpn_switch_at") or 0) - 5
    except (TypeError, ValueError):
        return None
    return last if mine else None


def settle_switch(files: Access, st: dict[str, Any], extra: dict[str, Any] | None,
                  gluetun: dict[str, Any] | None, now: float) -> dict[str, Any]:
    """A Switch's outcome (#378 re-review 3, #386 B1), settled from the press's own job however late the page opens.

    Docker reads gluetun's ``env_file`` when it creates the container, while gluetun reads the key files at every
    start: the live files must stay the ones the running gluetun was created from, or its next restart runs one
    provider with another's key. So nothing is put back without positive evidence, and only to match gluetun:
    - the job worked: the new set-up is ``vpn_live``;
    - it failed, or ended without a word (its commands are time-bounded: SWITCH_LOST), and gluetun was created before
      the press (or is gone, so its next start reads the files): the switch never reached it, the previous files go
      back;
    - gluetun was created after the press: it runs the new files, which stay (``kept``), whatever the job said;
    - anything unknown (the job still running or unreadable, no creation time): still checking, nothing changes.
    Returns the state to draw from.

    One at a time, on the state as it is now (#386 re-review B-1): ``view`` read ``st`` seconds earlier, before its
    probes, and two pages (the Connectors page polling, the Health page, a second device) can settle the same switch;
    the second, on its stale ``st``, would "restore" the already-forgotten previous set and delete every live file."""
    with _settle_lock:
        now_st = files.state()
        if (now_st.get("vpn_pending"), now_st.get("vpn_switch_at")) != (st.get("vpn_pending"), st.get("vpn_switch_at")):
            return now_st  # settled (or pressed again) since this page read it
        return _settle(files, now_st, extra, gluetun, now)


def _settle(files: Access, st: dict[str, Any], extra: dict[str, Any] | None,
            gluetun: dict[str, Any] | None, now: float) -> dict[str, Any]:
    pending, at = st.get("vpn_pending"), float(st.get("vpn_switch_at") or 0)
    if not pending or not at:
        return st
    done = switch_job(st, extra)
    if done is not None and not done.get("running"):
        ok, why = done.get("ok") is True, str(done.get("words") or "")[:160]
    elif extra is not None and now - at >= SWITCH_LOST:
        ok, why = False, ""  # ended without a word we can read (the helper restarted mid-switch)
    else:
        return st
    if ok:
        files.forget_previous()
        return files.note(vpn_live=pending, vpn_pending=None, vpn_switch_result=None)
    created = (extra or {}).get("gluetun_created")
    missing = gone(gluetun, extra)
    if not missing and not isinstance(created, int | float):
        return st  # can't tell which files gluetun was created from: put nothing back
    # The re-check's N-1: a gluetun created after the press "kept" the new files only if they were all written (an
    # app killed mid-promote, or mid-undo, left old or mixed files under the pending switch): else the previous go back.
    kept = not missing and created >= at and st.get("vpn_promoted") is not False
    before = files.previous()
    if not kept and before is not None:
        files.restore_vpn(before)
    files.forget_previous()
    return files.note(vpn_pending=None, vpn_switch_failed=now, vpn_live=pending if kept else st.get("vpn_live"),
                      vpn_switch_result={"kept": kept, "words": why or "it didn’t report back", "at": now})


async def view(state: Any) -> dict[str, Any]:
    """Every card's state, as the Connectors page and the Health page show it. Never a secret."""
    files = of(state)
    st = await asyncio.to_thread(files.state)
    own_cf, own_ts, status, reads = await asyncio.gather(
        _probe(state.http, CLOUDFLARED_READY), _probe(state.http, TAILSCALE_HEALTH),
        helper(state.settings, "status"), helper(state.settings, "access-status"))
    # Both answer as clearstream_helper.Helper.handle does: {"ok": true, "snapshot": {...}} (#377). A helper without
    # the connector actions yet answers access-status {"ok": false, "error": "unknown action"}: as if absent.
    snap = status.get("snapshot") if status and status.get("ok") else None
    extra = reads.get("snapshot") if reads and reads.get("ok") and isinstance(reads.get("snapshot"), dict) else None
    jobs = await tracked_jobs(state.settings, st, snap)
    if jobs:
        extra = {**(extra or {}), "jobs": jobs}
    now = time.time()
    gluetun = ((snap or {}).get("containers") or {}).get("clearstream-gluetun")
    st = await asyncio.to_thread(settle_switch, files, st, extra, gluetun, now)
    from app.grab import ever_seen  # here: app.grab imports this module

    cards = await asyncio.to_thread(lambda: [cloudflare_card(files, st, own_cf, snap, now, extra),
                                             tailscale_card(files, st, own_ts, snap, extra, now),
                                             vpn_card(files, st, snap, extra, now, ever_seen(state))])
    return {"helper": snap is not None, "can_act": bool((extra or {}).get("compose")), "cards": cards}


def health_rows(view_: dict[str, Any]) -> list[dict[str, str]]:
    """The cards as the Health page's rows (the self-healing team's page): id, state and its words."""
    states = {"connected": "ok", "outside": "ok", "starting": "look", "degraded": "broken", "off": "off",
              "unknown": "unknown", "unconfigured": "look"}
    names = {"cloudflare": "Cloudflare Tunnel", "tailscale": "Tailscale", "vpn": "VPN"}
    return [{"id": f"connector-{c['name']}", "name": names[c["name"]], "state": states.get(c["state"], "unknown"),
             "words": c["words"]} for c in view_["cards"]]
