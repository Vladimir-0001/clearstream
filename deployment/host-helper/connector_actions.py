"""The host helper's connector actions (day 31; docs/CONNECTORS.md, docs/SECURITY.md "Day 31: access and VPN
connectors").

Settings → Connectors starts and stops the containers behind its cards through the host helper
(clearstream_helper.py, the self-healing team's), because the app never gets the Docker socket. This module is the part
of the helper's allowlist for those cards. Like the helper's own actions, a request names an action and nothing else:
every command below is a fixed argument list, and what the administrator pasted reaches a container only as a file the
app wrote under the data volume, which Compose mounts (docker-compose.yml, the ``cloudflare``, ``tailscale`` and
``vpn-check`` profiles).

The actions only act on the Compose file(s) the helper's unit names (``CLEARSTREAM_COMPOSE_FILE``, ``:``-separated).
Unset, as on the owner's production install, every action answers ``{"ok": false, "error": "not_configured"}``
(``NOT_CONFIGURED``: one code for both helpers and the app, #378 S4) and runs nothing; ``access-status`` still reads
what it can. A set-up made outside Clearstream (a cloudflared user unit, the host's tailscaled, a gluetun created from
another compose file) is only ever read here, never stopped, recreated or changed.

An action that changes something can take minutes (a VPN test up to about 6.5, an image pull), past the app's few
seconds' wait, so the helper answers "accepted" at once and runs it in the background. #377's clearstream_helper.py
does that with a job of its own: it calls ``run(action, runner, background=False)``, which blocks to the action's end,
and records the outcome as the job's (job-status, and status's "jobs"). Its outcome is also in ``access-status``
(``last_action``, ``vpn_test``). One runs at a time.

For a helper without jobs, ``answer(action, runner)`` is the whole answer for any name in ``NAMES``; it starts the
action in a thread of its own (``background=True``) and answers "started"::

    if action in connector_actions.NAMES:                # after the token check, before the caps for READS
        return connector_actions.answer(action, self.host.runner)

tests/test_d31_access_connectors.py runs both against the app's own client code (the contract tests, #377's real
``Helper.handle`` among them).

Python 3.10 standard library only, as the helper.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol


class Runner(Protocol):  # clearstream_helper.Runner
    def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]: ...


COMPOSE_FILE = os.environ.get("CLEARSTREAM_COMPOSE_FILE", "")
PROJECT = os.environ.get("CLEARSTREAM_COMPOSE_PROJECT", "clearstream")
APP_PORT = os.environ.get("CLEARSTREAM_PORT", "8000")  # the host port tailscaled's own Serve would proxy to
STATE_DIR = Path(os.environ.get("CLEARSTREAM_HELPER_STATE",
                                Path.home() / ".local/state/clearstream/host-helper"))
CLOUDFLARED, TAILSCALE, CHECK = "clearstream-cloudflared", "clearstream-tailscale", "clearstream-gluetun-check"
GLUETUN = "clearstream-gluetun"
CHECK_WAIT = 90.0  # seconds for the test tunnel to report its public address
FORWARD_WAIT = 20.0  # then this long for a forwarded port, when the set-up asks for one
POLL = 3.0
NOT_CONFIGURED = "not_configured"  # the answer's error when no Compose file is named (the app: NOT_CONFIGURED_CODE)
GUARD_EXIT = 78  # gluetun's entrypoint guard (docker-compose.yml): no gluetun.env, no VPN started

# name -> (what the Health page and the log call it, counts as a restart for the helper's caps, interrupts viewing)
ACTIONS: dict[str, tuple[str, bool, bool]] = {
    # Said as what was asked, never as done: #377's phone alert puts these before the outcome ("switch the VPN to its
    # new set-up: not switched"), so a refused switch never alerts "switched" (#386 nit).
    "connect-cloudflare": ("turn on outside access through Cloudflare", True, False),
    "disconnect-cloudflare": ("turn off outside access through Cloudflare", True, True),
    "connect-tailscale": ("put Clearstream on your tailnet", True, False),
    "disconnect-tailscale": ("take Clearstream off your tailnet", True, True),
    "test-vpn": ("test a VPN set-up", False, False),
    "apply-vpn": ("switch the VPN to its new set-up", True, True),
}
READS = {"access-status": ("read the connectors", False, False)}
NAMES = frozenset(ACTIONS) | frozenset(READS)

PUBLIC_IP = re.compile(r"Public IP address is \S+ \(([A-Za-z .'-]{2,60})[,)]")
FORWARDED = re.compile(r"port forwarded is (\d{1,5})\b")
AUTH_FAILED = re.compile(r"AUTH_FAILED|authentication failed|auth failure", re.I)
SETTINGS_ERROR = re.compile(r"ERROR.*(settings|validat)", re.I)
TS_NAME = re.compile(r"^[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63}){2,4}\Z")  # \Z: "$" also matches before a final newline
HASH = re.compile(r"^[0-9a-f]{16}\Z")
# Docker's words for "there is no gluetun" (#386 S2): "Error: No such object: …", or Docker 29's "error: no such
# object: …" (checked on this host, 2026-12-04).
NO_SUCH = re.compile(r"no such (?:object|container)", re.I)
CREATED = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)\Z")
# The live gluetun's provider, type and forwarding, for "set up outside Clearstream: Mullvad over WireGuard, no port
# forwarding". The template prints only the state and these four variables: no key, password or address.
VPN_KEYS = ("VPN_SERVICE_PROVIDER", "VPN_TYPE", "VPN_PORT_FORWARDING", "FIREWALL_VPN_INPUT_PORTS")
# .State.Status, not .State.Running: with restart: unless-stopped a gluetun its guard stopped reads Running=true,
# "restarting", exit 78 (the desk's probe, #378 re-review 1).
VPN_FORMAT = ("STATE={{.State.Status}}|{{.State.ExitCode}}\nCREATED={{.Created}}\n"
              "{{range .Config.Env}}{{$k := index (split . \"=\") 0}}{{if or "
              + " ".join(f'(eq $k "{k}")' for k in VPN_KEYS) + "}}{{println .}}{{end}}{{end}}")
PROVIDER_ID = re.compile(r"^[a-z][a-z ]{1,30}$")
# Where gluetun came from, and whether it reads Clearstream's gluetun.env: the marker in its environment and the VPN
# folder mounted (#378 re-review 2: a gluetun defined inline in the same file proves its origin, not that).
MANAGED_FORMAT = ('{{index .Config.Labels "com.docker.compose.project.config_files"}}\n'
                  '{{range .Config.Env}}{{if eq . "CLEARSTREAM_VPN=1"}}VPN=1{{end}}{{end}}\n'
                  '{{range .Mounts}}{{if eq .Destination "/run/secrets/clearstream-vpn"}}MOUNT=1{{end}}{{end}}\n'
                  "{{.State.Status}}|{{.State.ExitCode}}")
CANDIDATE_FILES = ("gluetun.env", "wireguard_private_key", "wireguard_addresses", "wireguard_preshared_key",
                   "openvpn_user", "openvpn_password", "wg0.conf")
KEY_CACHE = 60.0  # seconds a live key fingerprint is reused (access-status runs on every view)
_key_cache: dict[str, tuple[float, str]] = {}
# The WireGuard key the running gluetun reads (inline, or its *_SECRETFILE, or the default file), as a 16-hex
# fingerprint computed inside the container: the key itself never leaves it (#378 S2). The app's key_hash() matches.
KEY_HASH_SCRIPT = ('k="${WIREGUARD_PRIVATE_KEY:-}"; f="${WIREGUARD_PRIVATE_KEY_SECRETFILE:-/run/secrets/'
                   'wireguard_private_key}"; if [ -z "$k" ] && [ -r "$f" ]; then k=$(cat "$f"); fi; '
                   '[ -n "$k" ] && printf %s "$k" | tr -d " \\t\\r\\n" | sha256sum | cut -c1-16')
CANDIDATE_MOUNT = "/run/secrets/clearstream-vpn"
_busy = threading.Lock()


def compose(*args: str, compose_file: str = COMPOSE_FILE) -> list[str]:
    files = [f for f in compose_file.split(":") if f]
    return ["docker", "compose", *[a for f in files for a in ("-f", f)], "-p", PROJECT, *args]


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_check(logs: str) -> dict[str, Any]:
    """What gluetun-check's log says: the exit's country, a forwarded port, or why it failed. Never the address."""
    country = PUBLIC_IP.search(logs)
    port = FORWARDED.search(logs)
    out: dict[str, Any] = {"ok": bool(country), "country": country.group(1).strip() if country else None,
                           "forwarded_port": int(port.group(1)) if port else None, "error": None}
    if not country:
        out["error"] = "rejected" if AUTH_FAILED.search(logs) else (
            "settings" if SETTINGS_ERROR.search(logs) else "no_answer")
    return out


def refused(state: str) -> bool:
    """``Status|ExitCode`` says the compose's guard stopped gluetun (no gluetun.env): exit 78, restarting or exited."""
    status, _, code = state.partition("|")
    return code.strip() == str(GUARD_EXIT) and status.strip() in ("restarting", "exited")


# #528 review m1 (lead decision): no restart, recreate or exec of the VPN stack unless the person opts in, the same
# switch as the helper's VPN Fix it buttons (clearstream_helper.VPN_FIXES_ENV, in helper.env; production never sets
# it). Off: no `docker exec` into gluetun, and Switch (apply-vpn) never recreates gluetun or qBittorrent. The one
# exception (#528 r2 review, the lead's day-31 decision): the watchdog's start-exited-container may still `docker
# start` an already-stopped qBittorrent or engine while Gluetun runs healthy (clearstream_helper.Host.start_exited);
# it never stops, restarts or recreates anything, and no press can ask for it.
VPN_FIXES_ENV = "CLEARSTREAM_HELPER_VPN_FIXES"


def vpn_fixes_on() -> bool:
    return os.environ.get(VPN_FIXES_ENV, "").strip() == "1"


def live_key_hash(runner: Runner, fresh: bool = False, clock: Callable[[], float] = time.monotonic) -> str:
    """The running gluetun's WireGuard key, fingerprinted inside it; "" when there is none, gluetun isn't running, the
    read failed, or the VPN fixes are off here (#528 m1: then no `docker exec` into gluetun at all, and test-vpn's key
    check fails closed with "key_unchecked"). Reused for KEY_CACHE seconds unless ``fresh``."""
    if not vpn_fixes_on():
        return ""
    cached = _key_cache.get(GLUETUN)
    if not fresh and cached and clock() - cached[0] < KEY_CACHE:
        return cached[1]
    rc, out = runner.run(["docker", "exec", GLUETUN, "sh", "-c", KEY_HASH_SCRIPT], timeout=15)
    out = out.strip()
    found = out if rc == 0 and HASH.match(out) else ""
    _key_cache[GLUETUN] = (clock(), found)
    return found


def _json_in(out: str) -> dict[str, Any]:
    """The JSON object in a command's output, which the helper's Runner joins with stderr (a warning before it)."""
    start = out.find("{")
    if start < 0:
        return {}
    try:
        found, _ = json.JSONDecoder().raw_decode(out[start:])
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def candidate_folder(runner: Runner, compose_file: str) -> Path | None:
    """The saved (candidate) set-up's folder on the host: what Compose mounts into gluetun-check. The resolved config
    holds other services' settings too; it is parsed here, never printed."""
    rc, out = runner.run(compose("--profile", "vpn-check", "config", "--format", "json", compose_file=compose_file),
                         timeout=60)
    service = (_json_in(out) if rc == 0 else {}).get("services", {}).get("gluetun-check", {})
    for volume in service.get("volumes") or []:
        if isinstance(volume, dict) and volume.get("target") == CANDIDATE_MOUNT and volume.get("source"):
            return Path(volume["source"])
    return None


def candidate_key_hash(folder: Path) -> str:
    try:
        key = "".join((folder / "wireguard_private_key").read_text().split())
    except OSError:
        return ""
    return hashlib.sha256(key.encode()).hexdigest()[:16] if key else ""


def config_fingerprint(folder: Path) -> str:
    """The saved set-up's fingerprint: its files by fixed name, SHA-256, 16 hex ("" without a gluetun.env). The app's
    access.config_fingerprint computes the same, so a test result names the set-up it tested (#378 re-review 6)."""
    digest, found = hashlib.sha256(), False
    for name in CANDIDATE_FILES:
        try:
            data = (folder / name).read_bytes()
        except OSError:
            continue
        found = found or name == "gluetun.env"
        digest.update(name.encode() + b"\0" + data + b"\0")
    return digest.hexdigest()[:16] if found else ""


def _failed(error: str, config: str = "") -> dict[str, Any]:
    return {"ok": False, "country": None, "forwarded_port": None, "error": error, "config": config}


def test_vpn(runner: Runner, *, compose_file: str, forward: bool, clock: Callable[[], float] = time.monotonic,
             sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """Start a throwaway gluetun from the saved (candidate) set-up, read its log until it reports a public address
    (and a forwarded port, when asked), then remove it. The live VPN is never touched. The result names the set-up
    it tested (``config``, its fingerprint).

    The key check fails closed (#378 re-review 4, #386 S2): a WireGuard candidate is tested only when both keys could
    be read and differ, or Docker says there is no gluetun, or gluetun is OpenVPN or stopped by its guard. One key on
    two tunnels can drop the live one (S2), an unreadable key is not a different key, and a failed read of gluetun (a
    timeout under load) is not "no gluetun"."""
    folder = candidate_folder(runner, compose_file)
    config = config_fingerprint(folder) if folder else ""
    if not config or folder is None:
        return _failed("no_candidate")
    try:
        wireguard = "WIREGUARD_PRIVATE_KEY_SECRETFILE" in (folder / "gluetun.env").read_text()
    except OSError:
        return _failed("no_candidate", config)
    if wireguard:
        mine = candidate_key_hash(folder)
        live = live_vpn(runner)
        if not mine:
            return _failed("key_unchecked", config)
        if keyed(live):
            theirs = live_key_hash(runner, fresh=True)
            if not theirs:
                return _failed("key_unchecked", config)
            if theirs == mine:
                return _failed("same_key", config)
    rc, _ = runner.run(compose("--profile", "vpn-check", "up", "-d", "--force-recreate", "gluetun-check",
                               compose_file=compose_file), timeout=120)
    if rc != 0:
        return _failed("start_failed", config)
    logs, result = "", read_check("")
    try:
        deadline = clock() + CHECK_WAIT
        found_at: float | None = None
        while clock() < deadline:
            _, logs = runner.run(["docker", "logs", "--tail", "400", CHECK], timeout=15)
            result = read_check(logs)
            if result["error"] == "rejected":
                break
            if result["ok"]:
                found_at = found_at or clock()
                if not forward or result["forwarded_port"] or clock() - found_at >= FORWARD_WAIT:
                    break
            sleep(POLL)
    finally:
        runner.run(compose("--profile", "vpn-check", "rm", "-sf", "gluetun-check", compose_file=compose_file),
                   timeout=60)
    return {**result, "config": config}


def perform(action: str, runner: Runner, *, compose_file: str, state_dir: Path, forward: bool = True,
            clock: Callable[[], float] = time.monotonic,
            sleep: Callable[[float], None] = time.sleep) -> tuple[bool, str]:
    """One connector action, to its end: (ok, why). Each is one fixed command (test-vpn: a few)."""
    if action in ("connect-cloudflare", "connect-tailscale"):
        # --force-recreate: a replaced token or key is the one the sidecar starts with (#378 B1).
        service = "cloudflared" if action == "connect-cloudflare" else "tailscale"
        profile = "cloudflare" if action == "connect-cloudflare" else "tailscale"
        rc, _ = runner.run(compose("--profile", profile, "up", "-d", "--force-recreate", service,
                                   compose_file=compose_file), timeout=300)
        if rc == 0 and action == "connect-tailscale":  # #377's contract: connect answers the node's DNS name
            return True, tailnet_name(runner, clock=clock, sleep=sleep) or "done"
    elif action in ("disconnect-cloudflare", "disconnect-tailscale"):
        service = "cloudflared" if action == "disconnect-cloudflare" else "tailscale"
        profile = "cloudflare" if action == "disconnect-cloudflare" else "tailscale"
        rc, _ = runner.run(compose("--profile", profile, "rm", "-sf", service, compose_file=compose_file), timeout=60)
    elif action == "test-vpn":
        _write_json(state_dir / "vpn-test.json", {"running": True, "at": time.time()})
        result = _failed("failed")
        try:
            result = test_vpn(runner, compose_file=compose_file, forward=forward, clock=clock, sleep=sleep)
        finally:  # never left "running" (#378 re-review 5): a crash writes a failed result
            _write_json(state_dir / "vpn-test.json", {**result, "at": time.time()})
        return result["ok"], "done" if result["ok"] else str(result["error"])
    else:  # apply-vpn: gluetun from its new set-up, then qBittorrent in its namespace (Compose waits for healthy)
        if not vpn_fixes_on():  # #528 m1: the helper's socket refuses it first; here too, whoever calls
            return False, "turned off on this server"
        if not vpn_managed(runner, compose_file):
            return False, "the running VPN wasn't created from this Compose file; not switched"
        rc, _ = runner.run(compose("up", "-d", "--force-recreate", "gluetun", "qbittorrent", compose_file=compose_file),
                           timeout=300)
        if rc == 0 and not keep_vpn_profile(compose_file):
            return True, "done; add COMPOSE_PROFILES=vpn to .env so a later docker compose up keeps downloads on"
    return rc == 0, "done" if rc == 0 else f"failed (exit {rc})"


VPN_PROFILE = re.compile(r"(?m)^\s*profiles:\s*\n\s*-\s*vpn\s*$")


def keep_vpn_profile(compose_file: str) -> bool:
    """Day 32 (#409 S2): once Switch has started qBittorrent, which the repository's compose keeps in the ``vpn``
    profile, the install's .env gets ``COMPOSE_PROFILES=vpn``: otherwise a later plain ``docker compose up -d`` that
    recreates gluetun leaves qBittorrent behind, and downloads stop without a word. .env is the one beside the first
    Compose file (Compose's project folder). Other lines stay as they were; an existing COMPOSE_PROFILES gains ``vpn``.
    True when .env has it (or this Compose file has no such profile); False when it couldn't be written."""
    files = [f for f in compose_file.split(":") if f]
    try:
        if not files or not VPN_PROFILE.search(Path(files[0]).read_text(encoding="utf-8")):
            return True
    except OSError:
        return True  # not a file this helper can read: nothing to keep
    try:
        env = (Path(files[0]).parent / ".env").resolve()  # a symlinked .env: its target (re-check N1)
        text = env.read_text(encoding="utf-8") if env.exists() else ""
        lines = text.splitlines()
        found = [i for i, line in enumerate(lines) if line.partition("=")[1]
                 and line.partition("=")[0].strip().removeprefix("export ").strip() == "COMPOSE_PROFILES"]
        if len(found) > 1 or any("#" in lines[i] or lines[i].lstrip().startswith("export ") for i in found):
            return False  # a shape this edit could get wrong (re-check N2): the person adds it by hand
        for i in found:
            names = [v.strip() for v in lines[i].partition("=")[2].strip().strip("'\"").split(",") if v.strip()]
            if "vpn" in names:
                return True
            lines[i] = "COMPOSE_PROFILES=" + ",".join([*names, "vpn"])
        if not found:
            lines += ["# Written by Settings → Connectors' Switch: qBittorrent (vpn profile) stays in a plain `up`.",
                      "COMPOSE_PROFILES=vpn"]
        mode = env.stat().st_mode & 0o777 if env.exists() else 0o600
        tmp = env.with_name(f".env.{os.getpid()}.tmp")
        tmp.unlink(missing_ok=True)  # a run killed halfway
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.fchmod(fd, mode)  # the file's own mode, whatever the umask (re-check N1)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write("\n".join(lines) + "\n")
        os.replace(tmp, env)
        return True
    except OSError:
        return False


def run(action: str, runner: Runner, *, compose_file: str = COMPOSE_FILE, state_dir: Path | None = None,
        background: bool = False, **kwargs: Any) -> tuple[bool, str]:
    """One connector action, to its end: (ok, why). #377's helper calls this from its own job thread and records the
    return as the job's outcome (job-status; its SECURITY.md "Connector actions", 2026-12-04), so it blocks: a thread
    of its own here would mark the job "done: started" at once (the contract test catches that). ``background=True``
    (``answer``'s, for a helper without jobs): (True, "started") at once, the outcome later in ``last_action``. Or
    (False, why): "not an action", NOT_CONFIGURED (no Compose file: nothing runs), "busy" (one at a time)."""
    if action not in ACTIONS:
        return False, "not an action"
    if not compose_file:
        return False, NOT_CONFIGURED
    if not _busy.acquire(blocking=False):
        return False, "busy"
    store = state_dir or STATE_DIR
    try:
        _write_json(store / "last-action.json", {"action": action, "running": True, "at": time.time()})
    except BaseException:
        _busy.release()
        raise

    def work() -> tuple[bool, str]:
        try:
            ok, why = perform(action, runner, compose_file=compose_file, state_dir=store, **kwargs)
        except Exception as exc:  # noqa: BLE001 - the outcome is recorded, the helper keeps serving
            ok, why = False, f"failed ({type(exc).__name__})"
        try:
            _write_json(store / "last-action.json", {"action": action, "running": False, "ok": ok, "words": why,
                                                     "at": time.time()})
        finally:
            _busy.release()
        return ok, why

    if not background:
        return work()
    threading.Thread(target=work, name=f"connector-{action}", daemon=True).start()
    return True, "started"


def answer(action: str, runner: Runner, *, compose_file: str = COMPOSE_FILE, state_dir: Path | None = None,
           **kwargs: Any) -> dict[str, Any]:
    """The helper's whole answer for a connector name: what the app's routes expect (the contract)."""
    if action in READS:
        # A read answers as the helper's "status" does (#377): its data under "snapshot".
        return {"ok": True, "snapshot": read(action, runner, compose_file=compose_file, state_dir=state_dir)}
    if action not in ACTIONS:
        return {"ok": False, "error": "unknown action"}
    if not compose_file:
        return {"ok": False, "error": NOT_CONFIGURED, "words": "not set up here"}
    ok, why = run(action, runner, compose_file=compose_file, state_dir=state_dir, **{"background": True, **kwargs})
    if not ok:
        return {"ok": False, "error": "busy" if why == "busy" else "failed",
                "words": "Another change is still running." if why == "busy" else why}
    return {"ok": True, "accepted": True, "words": ACTIONS[action][0]}


def _container_states(runner: Runner) -> dict[str, dict[str, Any]]:
    fmt = "{{.Name}}|{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}"
    _, out = runner.run(["docker", "inspect", "--format", fmt, CLOUDFLARED, TAILSCALE], timeout=15)
    found: dict[str, dict[str, Any]] = {}
    for line in out.splitlines():
        parts = line.strip().split("|")
        if len(parts) == 3:
            found[parts[0].lstrip("/")] = {"status": parts[1], "health": parts[2] or None}
    return {n: found.get(n, {"status": "missing", "health": None}) for n in (CLOUDFLARED, TAILSCALE)}


NAME_WAIT = 30.0  # seconds connect-tailscale waits for the node's name (its job's words); then "done"


def tailnet_name(runner: Runner, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> str:
    """The tailscale sidecar's DNS name once it has joined (regex-checked), or "" after NAME_WAIT: each read and each
    pause is cut to the time left, so the wait ends within about a second of it (it could reach ~43 s, #386 nit)."""
    deadline = clock() + NAME_WAIT
    while True:
        left = deadline - clock()
        _, out = runner.run(["docker", "exec", TAILSCALE, "tailscale", "status", "--json"],
                            timeout=max(1.0, min(10.0, left)))
        name = _dns_name(out)
        left = deadline - clock()
        if name or left <= 0:
            return name
        sleep(min(POLL, left))


def _dns_name(out: str) -> str:
    try:
        name = str((json.loads(out).get("Self") or {}).get("DNSName") or "").rstrip(".")
    except (ValueError, AttributeError):
        return ""
    return name if TS_NAME.match(name) else ""


def outside_serve(runner: Runner, app_port: str = APP_PORT) -> str:
    """The host tailscaled's own Serve route to this app (a set-up made outside Clearstream), as its URL, or ""."""
    rc, out = runner.run(["tailscale", "serve", "status", "--json"], timeout=10)
    try:
        web = (json.loads(out) if rc == 0 and out.strip() else {}).get("Web") or {}
    except ValueError:
        return ""
    targets = {f"http://127.0.0.1:{app_port}", f"http://localhost:{app_port}"}
    for site, conf in web.items():
        handlers = (conf or {}).get("Handlers") or {}
        if any(str((h or {}).get("Proxy", "")).rstrip("/") in targets for h in handlers.values()):
            host, _, port = str(site).rpartition(":")
            if TS_NAME.match(host) and port.isdigit():
                return f"https://{host}" + ("" if port == "443" else f":{port}")
    return ""


def vpn_managed(runner: Runner, compose_file: str = COMPOSE_FILE) -> bool:
    """Switch may recreate gluetun only when it was created from exactly the Compose file(s) this helper acts on (its
    label: production's came from the stale repository checkout, #378 S1) AND it reads Clearstream's gluetun.env: the
    VPN folder is mounted and CLEARSTREAM_VPN=1 is in its environment, or the guard stopped it for want of that file
    (a new install's first Switch). A gluetun defined inline in the same file is not managed (re-review 2)."""
    if not compose_file:
        return False
    rc, out = runner.run(["docker", "inspect", "--format", MANAGED_FORMAT, GLUETUN], timeout=15)
    lines = [*out.splitlines(), "", "", "", ""][:4] if rc == 0 else ["", "", "", ""]
    created = {os.path.realpath(f.strip()) for f in lines[0].strip().split(",") if f.strip()}
    origin = bool(created) and created == {os.path.realpath(f) for f in compose_file.split(":") if f}
    reads_env = lines[2].strip() == "MOUNT=1" and (lines[1].strip() == "VPN=1" or refused(lines[3]))
    return origin and reads_env


def read(action: str, runner: Runner, *, compose_file: str = COMPOSE_FILE, state_dir: Path | None = None,
         app_port: str = APP_PORT) -> dict[str, Any]:
    """``access-status``: the connector containers' states, the sidecar's tailnet name, a Serve route made outside
    Clearstream, the live VPN (described, its key's fingerprint, whether this helper's Compose file made it), the
    last test and the last action. Reads only."""
    if action not in READS:
        return {"error": "unknown action"}
    store = state_dir or STATE_DIR
    states = _container_states(runner)
    name = ""
    if states[TAILSCALE]["status"] == "running":
        _, out = runner.run(["docker", "exec", TAILSCALE, "tailscale", "status", "--json"], timeout=10)
        name = _dns_name(out)
    live, created = gluetun_reading(runner)
    return {"compose": bool(compose_file), "containers": states, "tailscale_name": name,
            "outside_serve": outside_serve(runner, app_port), "vpn_test": _read_json(store / "vpn-test.json") or None,
            "last_action": _read_json(store / "last-action.json") or None, "live_vpn": live,
            # Day 37 (desk review of fbcebcbc, M3): the key's fingerprint needs a `docker exec` into gluetun, so only
            # where this helper acts on a Compose file (CLEARSTREAM_COMPOSE_FILE) AND the person turned the VPN fixes
            # on (#528 m1); production sets neither, so access-status there never execs into its VPN.
            "gluetun_created": created,
            "live_key_hash": live_key_hash(runner) if compose_file and vpn_fixes_on() and keyed(live) else "",
            "vpn_managed": vpn_managed(runner, compose_file)}


def live_vpn(runner: Runner) -> dict[str, Any] | None:
    """The live gluetun's provider, type and whether a port is forwarded (asked of the provider, or fixed ports let in).
    None only when Docker says there is no gluetun; ``{"unknown": True}`` when the read failed otherwise (a timeout
    under load, #386 S2) or names no provider. ``{"refused": True}`` when the compose's guard stopped it for want of a
    gluetun.env (it exited 78): "VPN not configured". Only VPN_KEYS, the state and the creation time are printed
    (VPN_FORMAT)."""
    return gluetun_reading(runner)[0]


def keyed(live: dict[str, Any] | None) -> bool:
    """A gluetun is there whose WireGuard key must be fingerprinted before a test: anything but none, one stopped by
    the guard, or one known to run OpenVPN (S2: a failed read counts as there)."""
    return live is not None and not live.get("refused") and live.get("type") != "openvpn"


def created_at(text: str) -> float | None:
    """Docker's ``.Created`` ("2026-12-04T05:12:33.123456789Z") as epoch seconds, or None."""
    found = CREATED.match(text.strip())
    if not found:
        return None
    zone = "+00:00" if found.group(3) == "Z" else found.group(3)
    try:
        whole = datetime.fromisoformat(found.group(1) + zone).timestamp()
    except ValueError:
        return None
    return whole + float(f"0.{found.group(2) or 0}")


def gluetun_reading(runner: Runner) -> tuple[dict[str, Any] | None, float | None]:
    """(live_vpn, when the running gluetun was created) from one inspect. The creation time says which gluetun.env it
    runs: Docker reads ``env_file`` only at create, while gluetun re-reads its key files at every start, so the app
    keeps the files that match it (access.settle_switch, #386 B1). None when unknown."""
    rc, out = runner.run(["docker", "inspect", "--format", VPN_FORMAT, GLUETUN], timeout=15)
    if rc != 0:
        return (None if NO_SUCH.search(out) else {"unknown": True}), None
    env = {}
    for line in out.splitlines():
        key, _, value = line.strip().partition("=")
        if key in VPN_KEYS or key in ("STATE", "CREATED"):
            env[key] = value.strip()
    created = created_at(env.get("CREATED", ""))
    if refused(env.get("STATE", "")):
        return {"refused": True}, created
    provider = env.get("VPN_SERVICE_PROVIDER", "").lower()
    if not PROVIDER_ID.match(provider):
        return {"unknown": True}, created
    kind = env.get("VPN_TYPE", "openvpn").lower()
    forwarding = env.get("VPN_PORT_FORWARDING", "off").lower() == "on" or bool(env.get("FIREWALL_VPN_INPUT_PORTS"))
    return {"provider": provider, "type": kind if kind in ("wireguard", "openvpn") else "",
            "forwarding": forwarding}, created
