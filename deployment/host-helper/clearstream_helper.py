#!/usr/bin/env python3
"""Clearstream's host helper and its first watchdog (day 30; docs/OPERATIONS.md "Health page: the host helper").

The app runs in a container and never gets the Docker socket or host root (docs/SECURITY.md "Day 30: the host
helper"). Settings → Health still needs two things only the host can do: measure the parts the container can't see
(the other containers, the Cloudflare tunnel, Tailscale, the Docker disk) and restart one of them when the
administrator presses "Fix it". This helper does both and nothing else:

- ``serve``: a unix socket (0600, in a 0700 folder the app mounts at /run/helper) that takes one JSON line,
  ``{"token": ..., "action": NAME}``, and answers one JSON line. ``NAME`` must be one of ``ACTIONS``; there are no
  arguments, no container names and no commands in a request, so nothing a request says reaches a command line.
  Restarts are capped here too (``Limits``), whatever the app asks.
- ``watchdog``: one check of every rule in rules.json, run every minute by clearstream-watchdog.timer. A rule is data:
  a named signal and when it is bad, for how many checks and seconds, its guards, one action from ``ACTIONS``, a
  cool-down, an hourly cap and its alert (docs/SELF-HEALING.md). Each action is logged, sent as a phone alert and
  shown on the Health page ("Fixed itself at 21:04: restarted outside access").
- ``status``: the same snapshot ``serve`` answers, printed (for the person installing it).

Python 3.10 standard library only: it runs on the host's own python3.
"""

from __future__ import annotations

import argparse
import calendar
import contextlib
import datetime
import fcntl
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

HOME = Path.home()
STATE_DIR = Path(os.environ.get("CLEARSTREAM_HELPER_STATE", HOME / ".local/state/clearstream/host-helper"))
SOCKET_PATH = Path(os.environ.get("CLEARSTREAM_HELPER_SOCKET",
                                  HOME / ".local/state/clearstream/helper-run/helper.sock"))
TOKEN_FILE = Path(os.environ.get("CLEARSTREAM_HELPER_TOKEN_FILE", HOME / ".config/clearstream/secrets/helper-token"))
NODE = os.environ.get("NODE", str(HOME / ".local/bin/node"))
NOTIFY = HOME / "<private checkout>"
QBIT_WATCHDOG_STATE = HOME / ".local/state/clearstream/qbit-watchdog"  # deployment/qbit-watchdog's last restart

# The parts, by the names production uses (docs/OPERATIONS.md). Fixed here: a request can't name a container.
APP, ENGINE, QBIT, GLUETUN = "clearstream-app", "clearstream-engine", "clearstream-qbittorrent", "clearstream-gluetun"
BITMAGNET, BITMAGNET_DB, BETA = "bitmagnet", "bitmagnet-postgres", "clearstream-beta"
CONTAINERS = (APP, ENGINE, QBIT, GLUETUN, BITMAGNET, BITMAGNET_DB, BETA)
VPN_GROUP = (QBIT, ENGINE, BITMAGNET)  # they live in Gluetun's network namespace, so they restart after it
TUNNEL_UNIT = "clearstream-cloudflare.service"
TUNNEL_METRICS = "http://127.0.0.1:49314/metrics"  # the unit's --metrics address (deployment/cloudflare)
# The first-MB probe's two doors (day 31; docs/SELF-HEALING.md "outside-access-slow"), set in the helper's unit, which
# the app can't change; unset: the probe and its rule do nothing.
PUBLIC_URL = os.environ.get("CLEARSTREAM_HELPER_PUBLIC_URL", "")
TAILNET_URL = os.environ.get("CLEARSTREAM_HELPER_TAILNET_URL", "")
PROBE_PATHS = ("/static/vendor/hls.light.min.js", "/static/fonts/InterVariable.woff2", "/static/app.js")  # ~1.2 MB
PROBE_BYTES = 1024 * 1024
PROBE_TIMEOUT = 15.0  # seconds: slower than this reads as no answer (None)
PROBE_EVERY = 300.0  # seconds between probes (each moves ~2 MB: one MB through each door)
PROBE_MIN_BYTES = 256 * 1024  # the static files together under a MB but at least this: timed and scaled to a MB
# #382 review S3: the slow-tunnel rule acts only when nobody else used the tunnel across its whole span, and the app's
# presence count is 0 (read-only from its database; unset in doors.env: the rule never acts)
QUIET_SPAN = 900.0  # seconds, the rule's span
QUIET_KEEP = 2400.0  # seconds of request-count samples kept
APP_DB = os.environ.get("CLEARSTREAM_HELPER_APP_DB", "")
# Disk tier 2 (day 31; docs/SELF-HEALING.md "Disk, tier 2"): what "Clean up" may remove, by fixed rules only. The plan
# is measured afresh at the press: the app's word is never trusted, and nothing outside these rules is ever touched.
SHM = Path("/dev/shm")  # noqa: S108 - the folder cleaned, never a temp file written
SBX_ROOT = SHM / f"clearstream-sbx-{os.getuid()}"  # the sandbox kit's data folders, one per sandbox name
SHM_DIRS = ("clearstream-promises-*", "cs-sheet-browser-*")  # gate evidence and test browsers left on the tmpfs
SHM_FILES = ("*pytest*.txt", "*-node*.txt")  # teams' test outputs
STALE_DAYS = 2.0  # by the newest file inside: nothing touched in two days
IMAGE_REPOS = ("clearstream-nas", "clearstream-engine")
IMAGE_DAYS = 3.0  # an image tag younger than this is kept
RELEASE_DAYS = 14.0  # release-* tags (they double as the teams' test images) kept longer
KEEP_ROLLBACKS = 3  # the newest before-* tags per repository, always kept
KEEP_IMAGES = HOME / ".config/clearstream/host-helper/keep-images.txt"  # repo:tag lines kept (install.sh seeds)
KEEP_DIR = HOME / ".local/state/clearstream/keep-images.d"  # the desk's *.txt: open PRs' gate images (#382 review B1)
# Always kept, whatever the keep files say or whether they can be read (#382 re-review SF1): the merge desk's
# standing keeps and the teams' pytest image.
KEEP_FLOOR = frozenset({"release-6d244b6", "release-6d244b6-l", "pdl-688d265-643902c8"})
ROLLBACK_STAMP = re.compile(r"(\d{8})T(\d{4,6})Z?$")  # the time at the end of a before-*/rollback-* tag
CLEANUP_TTL = 600.0  # the dry run's figure is reused this long (Health asks every 30 s)
WALK_LIMIT = 20000  # entries looked at per folder; a bigger folder counts as fresh (left alone)

# Limits on what the socket may do, whatever the app asks (a compromised app included: SECURITY.md "Day 30").
ACTION_COOLDOWN = 120.0  # seconds before the same restart is taken again
RESTARTS_PER_HOUR = 6  # every restart the socket takes, together
# The watchdog's own rule (docs/OPERATIONS.md "The first watchdog: outside access").
# The watchdog's rules are data (rules.json beside this file; docs/SELF-HEALING.md): each names a signal, when it is
# bad, how long, the guards, one action from ACTIONS, a cool-down, an hourly cap and its alert. The engine is below.
RULES_FILE = Path(os.environ.get("CLEARSTREAM_HELPER_RULES", Path(__file__).resolve().with_name("rules.json")))
TUNNEL_SETTLE = 180.0  # the guard "tunnel_settled": a tunnel up for less than this is still connecting
EVENTS_KEPT = 200
SNAPSHOT_TTL = 5.0  # seconds a snapshot is reused (the Health page asks every 30 s per open tab)
RECHECK_REUSE = 60.0  # "Check again" measures afresh at most this often (desk review S4)
DISK_TTL = 600.0  # `docker system df` walks the build cache: at most every 10 minutes, kept in disk.json
LOCK_WAIT = 2.0  # seconds a press waits for the state lock before "busy" (the app waits 5 s in all)
MAX_CLIENTS = 8  # socket connections answered at once; more are closed at once (desk review nit)
REQUEST_DEADLINE = 3.0  # seconds a client has to send its whole request
# Desk review B1, lead decision 2026-12-04: the VPN stack's restarts are a person's Fix it on a broken row only. The
# helper checks "broken" itself (Host.downloads_broken / vpn_broken), whatever the app says, and no rule may name them.
NEEDS_BROKEN = {"restart-downloads": "downloads_broken", "restart-vpn": "vpn_broken"}
BROKEN_STATES = ("exited", "dead", "restarting", "paused")  # a container read as one of these is broken
PRESS_INSPECT_WAIT = 4.0  # seconds a press's own docker inspect may take (inside the app's 5 s wait, re-review nit)
QBIT_CHECKS_NEEDED = 3  # the qBittorrent watchdog's own threshold (deployment/qbit-watchdog CHECKS_NEEDED)
QBIT_FRESH = 120.0  # its timer runs every minute: a `bad` file older than two runs is not trusted (re-review S-B)
# The read-only actions: answered at once, no cap. job-status (re-review S-D): a connector action's outcome by its id.
MEASURING = ("status", "recheck", "job-status")
JOBS_KEPT = 20
WATCHDOG_ACTIONS = ("restart-outside-access", "prune-build-cache", "alert",  # the only actions a rule may name
                    "start-exited-container")
# Day 31 (docs/SELF-HEALING.md "start-exited-container, its limits"; lead decision 2026-12-04, an allowlist change in
# SECURITY.md): a container the Docker
# daemon couldn't start because a bind source was missing (a media drive late at boot, with `create_host_path: false`)
# stays Exited: Docker's restart policy only applies after a successful start. The watchdog's own action, never the
# socket's (not in ACTIONS): it only *starts* something stopped whose cause is gone, and checks that itself at the
# moment it acts (Host.start_exited). Only the app and qBittorrent, one container per rule (the rule's ``container``,
# review S1); qBittorrent only while Gluetun runs healthy (it lives in Gluetun's network namespace). Gluetun and
# Bitmagnet are never started or restarted here: they stay a person's Fix it on a broken row (desk review B1).
WATCHDOG_STARTS = {"start-exited-container": ("started what a late drive had kept from starting", True, False)}
STARTABLE = (APP, QBIT)
# The soak's reboot-order (lead decision 2026-12-04): qBittorrent started before Gluetun fails with this and stays
# Exited; once Gluetun runs healthy, starting it is all it needs (qBittorrent only, the same caps).
# Docker 29 (production's 29.0.4; the Jetson soak's 29.6.2) says "cannot join network namespace of a non running
# container"; older daemons said "cannot join network of a non running container" (review N5): both are matched.
NETNS_ERROR = re.compile(r"cannot join network (?:namespace )?of a non running container", re.IGNORECASE)
MOUNT_ERROR = re.compile(r"(?:bind source path does not exist|error while creating mount source path)"
                         r"[:\s']*(/[^\s']+)?")
MAX_REQUEST = 1024  # bytes: a request is one short JSON line

# action name -> (what the Health page and the log call it, restarts something, interrupts someone watching)
ACTIONS: dict[str, tuple[str, bool, bool]] = {
    "status": ("checked the parts", False, False),
    "recheck": ("checked every part again", False, False),
    "job-status": ("checked a connector action", False, False),  # params {"job": its id}
    "restart-app": ("restarted Clearstream", True, True),
    "restart-engine": ("restarted the engine that starts films fast", True, True),
    "restart-downloads": ("restarted downloads", True, True),
    "restart-vpn": ("restarted the VPN and downloads", True, True),
    "restart-outside-access": ("restarted outside access", True, True),
    "prune-build-cache": ("cleared old build files", False, False),
    "clean-up": ("cleaned up old test files and images", False, False),  # day 31: disk tier 2, a person's press only
}
# Parameters (day 30, the shape the Connectors team's actions will use; SECURITY.md "Day 30: the host helper"): an
# action takes parameters only if PARAMS declares them, each checked by one of the validators below. A request's
# "params" must name exactly the declared ones, and Host.restart gets only the validated values (a Path, a choice, a
# name), never the request's raw words. No action takes any yet. Planned names (the lead fixes them):
# connector.cloudflared.enable {"token_file": secret_file()} / .disable; connector.tailscale.enable / .disable;
# vpn.apply {"config_file": secret_file()} / vpn.test.
SECRETS_DIR = HOME / ".config/clearstream/secrets"
SECRET_MAX = 64 * 1024


class BadParam(ValueError):
    """A parameter that isn't declared, is missing, or fails its validator: the request is refused, nothing runs."""


def secret_file(root: Path = SECRETS_DIR) -> Callable[[Any], Path]:
    """A secret passed by path, never inline: a regular file directly in ``root`` (no subfolder, no symlink, no ..),
    owned by this user, readable by it alone (0600 or stricter), at most 64 KB. The helper never reads or logs it; the
    action hands the path to its tool (e.g. cloudflared's --token-file)."""
    def check(value: Any) -> Path:
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", Path(value).name) \
                or Path(value).name.startswith("."):
            raise BadParam("not a secret file name")
        path = Path(value)
        if path.parent != root or path.name in (".", ".."):
            raise BadParam("a secret file must be directly in the secrets folder")
        try:
            st = os.lstat(path)
        except OSError:
            raise BadParam("no such secret file") from None
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077 or st.st_size > SECRET_MAX:
            raise BadParam("a secret file must be a regular 0600 file of this user, at most 64 KB")
        return path
    return check


def choice(*allowed: str) -> Callable[[Any], str]:
    def check(value: Any) -> str:
        if value not in allowed:
            raise BadParam("not one of the allowed values")
        return str(value)
    return check


def name(pattern: str = r"[a-z0-9][a-z0-9-]{0,31}") -> Callable[[Any], str]:
    def check(value: Any) -> str:
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            raise BadParam("not a valid name")
        return value
    return check


PARAMS: dict[str, dict[str, Callable[[Any], Any]]] = {
    "job-status": {"job": name(r"[0-9a-f]{12}")},  # re-review S-D: a connector action's job id, as "accepted" gave it
}


def check_params(action: str, params: Any) -> dict[str, Any]:
    """The validated parameters of ``action``: exactly the declared ones, each through its validator."""
    declared = PARAMS.get(action, {})
    if not isinstance(params, dict):
        raise BadParam("params must be an object")
    if set(params) != set(declared):
        raise BadParam("params must name exactly the action's declared parameters")
    return {key: declared[key](value) for key, value in params.items()}


# Connector actions (day 31, the Connectors team's deployment/host-helper/connector_actions.py; SECURITY.md "Day 30:
# the host helper", "Connector actions"): ACTIONS in this shape plus run(action, runner) -> (ok, words), each a fixed
# argv with no arguments. Merged by load_connector_actions() when that file is beside this one. They act only when the
# helper's unit sets CLEARSTREAM_COMPOSE_FILE (production's doesn't: "not set up here"), run in the foreground (connect
# answers the node's DNS name), never restart the app, and no watchdog rule may name them.
COMPOSE_FILE_ENV = "CLEARSTREAM_COMPOSE_FILE"
NOT_CONFIGURED = "not_configured"  # the error code of a connector action gated off (the Connectors page's contract)
CONNECTOR: dict[str, Callable[[str, Any], Any]] = {}
CONNECTOR_NAME = re.compile(r"(connect|disconnect)-[a-z]{2,20}|(test|apply)-vpn")
# Their READS (read(action, runner) -> dict): read-only snapshots, answered at once like "status": the token and the
# peer check, but no cap, no lock and no event; a crash answers "failed". Never in ACTIONS, so never a rule's action.
CONNECTOR_READ: dict[str, Callable[[str, Any], Any]] = {}
CONNECTOR_READ_NAME = re.compile(r"[a-z]{2,20}-status")


def load_connector_actions(path: Path | None = None) -> list[str]:
    """Merges connector_actions.py's actions; returns their names. A name that isn't a connector name, or that a core
    action already has, is refused (logged), so the file can never redefine restart-app or status."""
    path = path or Path(__file__).resolve().with_name("connector_actions.py")
    if not path.exists():
        return []
    import importlib.util

    spec = importlib.util.spec_from_file_location("connector_actions", path)
    if spec is None or spec.loader is None:
        return []
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    added = []
    for name, entry in dict(getattr(module, "ACTIONS", {})).items():
        if not isinstance(name, str) or not CONNECTOR_NAME.fullmatch(name) \
                or (name in ACTIONS and name not in CONNECTOR) \
                or not (isinstance(entry, tuple) and len(entry) == 3 and isinstance(entry[0], str)):
            log(f"connector action refused: {str(name)[:40]!r}")
            continue
        ACTIONS[name] = (entry[0], bool(entry[1]), bool(entry[2]))
        CONNECTOR[name] = module.run
        added.append(name)
    for name in dict(getattr(module, "READS", {})):
        if not isinstance(name, str) or not CONNECTOR_READ_NAME.fullmatch(name) or name in ACTIONS \
                or not callable(getattr(module, "read", None)):
            log(f"connector read refused: {str(name)[:40]!r}")
            continue
        CONNECTOR_READ[name] = module.read
        added.append(name)
    return added


def connector_ready() -> bool:
    return bool(os.environ.get(COMPOSE_FILE_ENV, "").strip())


# The watchdog's own, never the socket's: a rule that only tells the owner (runs nothing).
WATCH_ONLY = {"alert": ("sent the owner an alert", False, False)}
UNITS = (TUNNEL_UNIT, "clearstream-beta-nightly.service")  # the units a rule may read the state of


def log(message: str) -> None:
    print(f"clearstream-helper: {message}", flush=True)  # the unit's journal


class Runner:
    """Runs a fixed argument list (never a shell) with a timeout; returns (exit code, output)."""

    def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
        try:
            # S603: a fixed list from this file (Host.restart's or a measurement's), never a request's words
            done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 125, f"{type(exc).__name__}"
        return done.returncode, (done.stdout or "") + (done.stderr or "")

    def get(self, url: str, timeout: float = 2.0) -> str | None:
        try:
            with urllib.request.urlopen(url, timeout=timeout) as answer:  # noqa: S310 - a fixed loopback URL
                return answer.read(1_000_000).decode("utf-8", "replace")
        except (OSError, ValueError):
            return None

    def reachable(self, host: str, port: int, timeout: float = 3.0) -> bool:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False

    def disk(self, path: str) -> tuple[int, int] | None:
        try:
            st = os.statvfs(path)
        except OSError:
            return None
        return st.f_bavail * st.f_frsize, st.f_blocks * st.f_frsize

    def first_mb(self, base: str) -> float | None:  # the module's first_mb, here so tests fake it
        return first_mb(base)

    def notify(self, title: str, text: str) -> None:
        if NOTIFY.exists():
            self.run([NODE, str(NOTIFY), "--title", title, text], timeout=30)


class Store:
    """The helper's small files under STATE_DIR: limits.json, watchdog.json, events.jsonl. One flock serialises the
    socket's actions and the watchdog's, so the two never restart something at the same moment."""

    def __init__(self, root: Path = STATE_DIR) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True, mode=0o700)

    def lock(self, wait: float | None = None) -> Any:
        """The state lock. ``wait`` (the socket's): give up after that many seconds with ``Busy``, so a press never
        queues behind the watchdog's action while the app has already stopped waiting (desk review S2)."""
        handle = open(self.root / "lock", "a")  # noqa: SIM115 - closed by the caller's ``with``
        if wait is None:
            fcntl.flock(handle, fcntl.LOCK_EX)
            return handle
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return handle
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    handle.close()
                    raise Busy from None
                time.sleep(0.1)

    def read(self, name: str) -> dict[str, Any]:
        try:
            data = json.loads((self.root / name).read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def write(self, name: str, data: dict[str, Any]) -> None:
        # A temp name of this writer's own (re-review nit): the socket and the watchdog are two processes
        tmp = self.root / f".{name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        tmp.write_text(json.dumps(data))
        os.replace(tmp, self.root / name)

    def events(self) -> list[dict[str, Any]]:
        try:
            lines = (self.root / "events.jsonl").read_text().splitlines()
        except OSError:
            return []
        out = []
        for line in lines[-EVENTS_KEPT:]:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    def add_event(self, event: dict[str, Any]) -> None:
        kept = self.events()[-(EVENTS_KEPT - 1):] + [event]
        tmp = self.root / f".events.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        tmp.write_text("".join(json.dumps(e) + "\n" for e in kept))
        os.replace(tmp, self.root / "events.jsonl")


class Busy(Exception):
    """Another action (often the watchdog's) holds the state lock."""


class CantTell(Exception):
    """A reading the helper couldn't take (Docker didn't answer, a stale file): it runs nothing on a guess."""


def event(by: str, action: str, ok: bool, why: str, now: float) -> dict[str, Any]:
    """One line of the log the Health page shows. ``id`` lets the app copy it into the activity log once (unique: two
    actions in one second no longer share one, desk review nit)."""
    return {"id": f"{int(now)}-{action}-{secrets.token_hex(3)}", "at": now, "by": by, "action": action, "ok": ok,
            "words": {**ACTIONS, **WATCH_ONLY, **WATCHDOG_STARTS}.get(action, (action,))[0], "why": why}


class Limits:
    """The socket's caps: one of each non-measuring action per ACTION_COOLDOWN (connectors too), RESTARTS_PER_HOUR
    pressed restarts an hour. Re-review S-C: the watchdog keeps its own caps (each rule's ``per_hour`` and
    ``cooldown``), so presses can never use up its slots; its actions still note ``last`` here, so a press right after
    one waits the cool-down."""

    def __init__(self, store: Store) -> None:
        self.store = store

    def refusal(self, action: str, now: float) -> str | None:
        if action in MEASURING or action in WATCH_ONLY:
            return None
        data = self.store.read("limits.json")
        last = float(data.get("last", {}).get(action, 0))
        if now - last < ACTION_COOLDOWN:
            return f"done {int(now - last)} s ago; try again in {int(ACTION_COOLDOWN - (now - last)) + 1} s"
        recent = [t for t in data.get("restarts", []) if now - float(t) < 3600]
        if ACTIONS[action][1] and len(recent) >= RESTARTS_PER_HOUR:
            return f"{RESTARTS_PER_HOUR} restarts in the last hour already; ask the lead"
        return None

    def note(self, action: str, now: float, counted: bool = True) -> None:
        data = self.store.read("limits.json")
        data.setdefault("last", {})[action] = now
        if counted and ACTIONS.get(action, ("", False, False))[1]:
            data["restarts"] = [t for t in data.get("restarts", []) if now - float(t) < 3600] + [now]
        self.store.write("limits.json", data)


_SIZE = re.compile(r"([\d.]+)\s*([kKMGT]?B)")
_UNITS = {"B": 1, "kB": 1e3, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}


def size_bytes(text: str) -> int:
    """``docker system df``'s "2.152GB" or "3.215GB (63%)" as bytes (0 when it isn't a size)."""
    found = _SIZE.search(text or "")
    return int(float(found.group(1)) * _UNITS.get(found.group(2), 1)) if found else 0


def parse_started(text: str) -> float | None:
    """Docker's StartedAt ("2026-12-02T11:41:45.084431074Z") as a Unix time; None for the zero time."""
    try:
        base = text.strip().rstrip("Z").split(".")[0]
        at = calendar.timegm(time.strptime(base, "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return None
    return at if at > 0 else None


def tunnel_connections(metrics: str | None) -> int | None:
    """cloudflared's ``cloudflared_tunnel_ha_connections`` (registered connections to Cloudflare's edge); None when
    its metrics didn't answer."""
    if metrics is None:
        return None
    found = re.search(r"^cloudflared_tunnel_ha_connections\s+([\d.e+]+)\s*$", metrics, re.M)
    return int(float(found.group(1))) if found else 0


def tunnel_total_requests(metrics: str | None) -> int | None:
    """Every request the tunnel has carried since cloudflared started (``cloudflared_tunnel_total_requests``)."""
    if metrics is None:
        return None
    found = re.search(r"^cloudflared_tunnel_total_requests\s+([\d.e+]+)\s*$", metrics, re.M)
    return int(float(found.group(1))) if found else None


def tunnel_requests(metrics: str | None) -> int | None:
    """Requests going through the tunnel right now (``cloudflared_tunnel_concurrent_requests_per_tunnel``): someone
    away from home is using Clearstream. Presence only: a count, never who or what."""
    if metrics is None:
        return None
    found = re.search(r"^cloudflared_tunnel_concurrent_requests_per_tunnel\s+([\d.e+]+)\s*$", metrics, re.M)
    return int(float(found.group(1))) if found else None


def first_mb(base: str, *, timeout: float = PROBE_TIMEOUT) -> float | None:
    """Seconds to receive the first MB through one door (day 31, rule "outside-access-slow"): the app's own static
    files (no sign-in, no family data), uncompressed and with a fresh query so no cache answers, on one connection
    as a browser would use it, stopping at 1 MB. None: the door didn't deliver a MB within ``timeout``."""
    import http.client
    from urllib.parse import urlsplit

    url = urlsplit(base)
    if url.scheme not in ("https", "http") or not url.hostname:
        return None
    conn_cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(url.hostname, url.port, timeout=timeout)
    tag, got, started = secrets.token_hex(6), 0, time.monotonic()
    try:
        for path in PROBE_PATHS:
            conn.request("GET", f"{path}?first-mb={tag}", headers={
                "Accept-Encoding": "identity", "Cache-Control": "no-cache",
                "User-Agent": "clearstream-helper first-MB probe",
                "X-Request-ID": f"probe-first-mb-{tag}"})  # the app's log shows it as a probe (#382 review nit)
            answer = conn.getresponse()
            if answer.status != 200:
                return None
            while got < PROBE_BYTES:
                chunk = answer.read(64 * 1024)
                if not chunk:
                    break
                got += len(chunk)
                if time.monotonic() - started > timeout:
                    return None
            if got >= PROBE_BYTES:
                return round(time.monotonic() - started, 3)
            answer.read()  # the rest of a file shorter than the remaining MB, then the next file
        if got >= PROBE_MIN_BYTES:  # #382 review nit: the files shrank under a MB; scaled to one, not silence
            return round((time.monotonic() - started) * PROBE_BYTES / got, 3)
    except (OSError, http.client.HTTPException):
        return None
    finally:
        conn.close()
    return None  # under PROBE_MIN_BYTES in all: too little to time


class Host:
    """What the helper measures and does on the host, through ``Runner``: tests pass a fake runner."""

    def __init__(self, runner: Runner | None = None, store: Store | None = None,
                 clock: Callable[[], float] = time.time, monotonic: Callable[[], float] = time.monotonic) -> None:
        self.runner = runner or Runner()
        self.store = store or Store()
        self.clock, self.monotonic = clock, monotonic
        self._snapshot: tuple[float, dict[str, Any]] | None = None
        self._disk: tuple[float, dict[str, Any]] | None = None
        self._measuring = threading.Lock()

    # ----- measuring
    def containers(self, timeout: float = 15.0) -> dict[str, dict[str, Any]]:
        fmt = "{{.Name}}|{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}|{{.State.StartedAt}}"
        # Only these fields: never `{{json .}}`, whose Config.Env carries secrets.
        _, out = self.runner.run(["docker", "inspect", "--format", fmt, *CONTAINERS], timeout=timeout)
        found: dict[str, dict[str, Any]] = {}
        for line in out.splitlines():
            parts = line.strip().split("|")
            if len(parts) == 4 and parts[0].lstrip("/") in CONTAINERS:
                found[parts[0].lstrip("/")] = {"status": parts[1], "health": parts[2] or None,
                                               "since": parse_started(parts[3])}
            for name in re.findall(r"No such (?:object|container): (\S+)", line):
                found.setdefault(name.lstrip("/"), {"status": "missing", "health": None, "since": None})
        # Re-review blocker A: only what Docker said. A container it didn't answer for (a timeout, a stall, an error)
        # is "unknown", never "missing": a failed reading must never look like a broken part.
        return {name: found.get(name, {"status": "unknown", "health": None, "since": None}) for name in CONTAINERS}

    def tunnel(self) -> dict[str, Any]:
        _, out = self.runner.run(["systemctl", "--user", "show", TUNNEL_UNIT, "-p", "ActiveState", "-p", "LoadState",
                                  "-p", "ActiveEnterTimestampMonotonic"], timeout=10)
        props = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        # "present": the unit is installed (the Connectors page shows "set up outside Clearstream" for it).
        present = props.get("LoadState", "loaded") not in ("not-found", "masked")
        active = props.get("ActiveState", "unknown")
        since = None
        try:
            mono = int(props.get("ActiveEnterTimestampMonotonic", "0")) / 1e6
            if mono > 0:
                since = self.clock() - (self.monotonic() - mono)
        except ValueError:
            pass
        watch = self.store.read("watchdog.json")
        return {"active": active, "since": since, "connections": tunnel_connections(self.runner.get(TUNNEL_METRICS)),
                "zero_since": (watch.get("outside-access") or {}).get("first_bad"), "present": present}

    def tailscale(self) -> dict[str, Any]:
        """The host's own tailscaled. "present": its CLI runs (125: not installed); "dns": the node's name."""
        rc, out = self.runner.run(["tailscale", "status", "--json"], timeout=10)
        try:
            data = json.loads(out) if out.strip().startswith("{") else {}
        except ValueError:
            data = {}
        dns = str((data.get("Self") or {}).get("DNSName") or "").rstrip(".")
        return {"state": data.get("BackendState", "unknown"), "online": bool((data.get("Self") or {}).get("Online")),
                "present": rc != 125, "dns": dns if re.fullmatch(r"[a-z0-9.-]{1,253}", dns) else ""}

    def docker_disk(self) -> tuple[int, int] | None:
        """Free and total bytes of Docker's disk (statvfs: cheap, asked every minute by the disk rule)."""
        return self.runner.disk("/var/lib/docker") or self.runner.disk("/")

    def build_cache(self) -> int:
        """Reclaimable build cache in bytes. `docker system df` walks it, so a reading is kept with its time in the
        state folder and reused for DISK_TTL: each watchdog run is a new process (desk review S3)."""
        kept = self.store.read("disk.json")
        if isinstance(kept.get("at"), int | float) and 0 <= self.clock() - kept["at"] < DISK_TTL:
            return int(kept.get("build_cache") or 0)
        _, out = self.runner.run(["docker", "system", "df", "--format", "{{.Type}}|{{.Size}}|{{.Reclaimable}}"],
                                 timeout=60)
        cache = next((line.split("|") for line in out.splitlines() if line.startswith("Build Cache|")), None)
        found = size_bytes(cache[2]) if cache and len(cache) > 2 else 0
        self.store.write("disk.json", {"at": self.clock(), "build_cache": found})
        return found

    # ----- disk tier 2: "Clean up" (day 31)
    def _walk(self, path: Path) -> tuple[float, int] | None:
        """(newest mtime, bytes) of a folder, never following links; None past WALK_LIMIT entries, or when the folder
        went meanwhile (left alone; #382 review S2: a folder removed after the glob never fails the dry run)."""
        try:
            newest, size, seen = os.lstat(path).st_mtime, 0, 0
        except OSError:
            return None
        for root, dirs, files in os.walk(path, followlinks=False):
            for name in dirs + files:
                seen += 1
                if seen > WALK_LIMIT:
                    return None
                try:
                    st = os.lstat(os.path.join(root, name))
                except OSError:
                    continue
                newest = max(newest, st.st_mtime)
                if stat.S_ISREG(st.st_mode):
                    size += st.st_size
        return newest, size

    def _busy_paths(self) -> list[str]:
        """Where this user's processes sit (their working folders): a folder holding one is never removed."""
        found = []
        for pid in os.listdir("/proc"):
            if pid.isdigit():
                try:
                    found.append(os.readlink(f"/proc/{pid}/cwd"))
                except OSError:
                    continue
        return found

    def _stale_folders(self) -> list[tuple[Path, int]]:
        now, busy, out = self.clock(), self._busy_paths(), []
        rc, names = self.runner.run(["docker", "ps", "-a", "--format", "{{.Names}}"], timeout=15)
        containers = set(names.split())
        candidates = [p for pattern in (*SHM_DIRS, *SHM_FILES) for p in sorted(SHM.glob(pattern))]
        # #382 review S1: fails closed: without Docker's list of containers no sandbox folder counts as abandoned
        if rc == 0 and SBX_ROOT.is_dir() and not SBX_ROOT.is_symlink():
            # A sandbox's data folder whose containers are all gone (sandbox.sh down never ran)
            candidates += [p for p in sorted(SBX_ROOT.iterdir())
                           if not any(c == f"clearstream-sbx-{p.name}" or c.startswith(f"clearstream-sbx-{p.name}-")
                                      for c in containers)]
        for path in candidates:
            try:
                st = os.lstat(path)
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode) or st.st_uid != os.getuid():
                continue  # only the owner's own real files and folders
            real = os.path.realpath(path)
            if any(b == real or b.startswith(real + os.sep) for b in busy):
                continue
            if stat.S_ISDIR(st.st_mode):
                walked = self._walk(path)
                if walked is None:
                    continue
                newest, size = walked
            elif stat.S_ISREG(st.st_mode):
                newest, size = st.st_mtime, st.st_size
            else:
                continue
            if now - newest >= STALE_DAYS * 86400:
                out.append((path, size))
        return out

    def _keep_names(self) -> set[str] | None:
        """The pinned images: KEEP_FLOOR, keep-images.txt (install.sh seeds the teams' test images) and the desk's
        keep-images.d/*.txt (open PRs' gate images). A line is "repo:tag", or a bare tag of either repository; "#"
        starts a comment anywhere on a line. None when a keep file or the folder exists but can't be read: the caller
        then plans no image (#382 re-review SF1; before, an unreadable list was skipped and its images planned)."""
        found: set[str] = set(KEEP_FLOOR)
        try:
            listed = sorted(n for n in os.listdir(KEEP_DIR) if n.endswith(".txt")) if KEEP_DIR.exists() else []
        except OSError:
            return None
        for path in [KEEP_IMAGES, *(KEEP_DIR / n for n in listed)]:
            if not path.exists():
                continue  # no list: the floor and the age rules still hold
            try:
                text = path.read_text()
            except (OSError, UnicodeDecodeError):
                return None
            found |= {line.split("#", 1)[0].strip() for line in text.splitlines()} - {""}
        return found

    def _stale_images(self) -> list[tuple[list[str], int]]:
        """(every tag of one image, bytes freed) for the images "Clean up" removes. #382 review B1: `docker system df
        -v` lists one row per image with only one of its tags, so the tags come from `docker image ls`, and the keep
        rules apply per image across all its tags: one kept tag keeps the image, and an image goes whole (its bytes
        count once, when its last tag goes). Anything unreadable keeps everything (fails closed)."""
        rc, out = self.runner.run(["docker", "image", "ls", "--no-trunc", "--format",
                                   "{{.ID}}|{{.Repository}}|{{.Tag}}|{{.CreatedAt}}"], timeout=60)
        rc2, df = self.runner.run(["docker", "system", "df", "-v", "--format", "{{json .Images}}"], timeout=60)
        if rc != 0 or rc2 != 0:
            return []
        try:
            usage = {str(i.get("ID")): i for i in json.loads(df or "[]")}
        except ValueError:
            return []
        tags: dict[str, list[tuple[str, str, float]]] = {}
        now, keep = self.clock(), self._keep_names()
        if keep is None:
            return []  # a keep list that can't be read keeps everything
        for line in out.splitlines():
            parts = line.split("|")
            if len(parts) != 4 or parts[2] in ("", "<none>"):
                continue
            iid, repo, tag, stamp = parts
            try:  # "2026-12-03 19:52:48 -0500 EST": the offset says the zone
                created = datetime.datetime.strptime(stamp[:25], "%Y-%m-%d %H:%M:%S %z").timestamp()
            except ValueError:
                created = now  # unreadable: as new, so kept
            tags.setdefault(iid, []).append((repo, tag, created))
        kept: set[str] = set()
        for repo in IMAGE_REPOS:  # the newest KEEP_ROLLBACKS rollback tags per repository, by the time in the tag
            rollbacks = []
            for iid, ts in tags.items():
                for r, t, _ in ts:
                    if r != repo or not t.startswith(("before-", "rollback-")):
                        continue
                    stamp = ROLLBACK_STAMP.search(t)
                    if stamp is None:  # a hand-made name without a readable time: kept (#382 re-review SF2)
                        kept.add(iid)
                    else:
                        rollbacks.append((stamp.group(1) + stamp.group(2).ljust(6, "0"), iid))
            kept |= {iid for _, iid in sorted(rollbacks, reverse=True)[:KEEP_ROLLBACKS]}
        out_plan = []
        for iid, ts in tags.items():
            row = usage.get(iid)
            if iid in kept or row is None or str(row.get("Containers", "0")) not in ("0", ""):
                continue  # a kept rollback, an image Docker gave no usage for, or one a container uses
            if any(r not in IMAGE_REPOS for r, _, _ in ts):
                continue  # also another project's
            if any(f"{r}:{t}" in keep or t in keep or t == "local"
                   or (now - c) / 86400 < (RELEASE_DAYS if t.startswith("release-") else IMAGE_DAYS) for r, t, c in ts):
                continue
            out_plan.append(([f"{r}:{t}" for r, t, _ in ts], size_bytes(str(row.get("UniqueSize", "")))))
        return out_plan

    def _cleanup_or_none(self) -> dict[str, Any] | None:
        """#382 review S2: the dry run's own failure is the snapshot's "cleanup": None (Clean up says it can't work
        out right now), never a failed status that blanks the whole Health page."""
        try:
            return self.cleanup_summary()
        except Exception as exc:  # noqa: BLE001 - any failure of the dry run stays inside it
            log(f"clean-up dry run failed: {type(exc).__name__}")
            return None

    def cleanup_summary(self) -> dict[str, Any]:
        """The dry run for the Health card ("Can free 4.2 GB · Clean up"): what Clean up would free, measured at most
        every CLEANUP_TTL s and kept in cleanup.json."""
        kept = self.store.read("cleanup.json")
        if isinstance(kept.get("at"), int | float) and 0 <= self.clock() - kept["at"] < CLEANUP_TTL:
            return kept
        folders, images = self._stale_folders(), self._stale_images()
        cache = self.build_cache()
        found = {"at": self.clock(), "bytes": sum(s for _, s in folders) + sum(s for _, s in images) + cache,
                 "folders": len(folders), "images": len(images), "build_cache": cache}
        self.store.write("cleanup.json", found)
        return found

    def clean_up(self) -> tuple[bool, str]:
        """Clean up, by the plan measured now: the stale folders and files, the stale image tags (by tag, never
        forced), build cache older than 48 h."""
        folders, images = self._stale_folders(), self._stale_images()
        freed, failed = 0, 0
        for path, size in folders:
            try:  # re-checked at the last moment: still the owner's, not a link, under /dev/shm, and still stale
                st = os.lstat(path)
                if stat.S_ISLNK(st.st_mode) or st.st_uid != os.getuid() or SHM not in path.parents:
                    continue
                newest = (self._walk(path) or (self.clock(), 0))[0] if stat.S_ISDIR(st.st_mode) else st.st_mtime
                if self.clock() - newest < STALE_DAYS * 86400:
                    continue  # written to since the plan (#382 review nit)
                shutil.rmtree(path) if stat.S_ISDIR(st.st_mode) else path.unlink()
                freed += size
            except OSError:
                failed += 1
        removed = 0
        for names, size in images:
            gone = 0
            for tag in names:  # by tag, never --force: an image in use refuses
                rc, _ = self.runner.run(["docker", "rmi", tag], timeout=120)
                gone += rc == 0
                failed += rc != 0
            removed += gone
            if gone == len(names):
                freed += size  # its bytes go only with its last tag
        cache = self.build_cache()
        rc, _ = self.runner.run(["docker", "builder", "prune", "--force", "--filter", "until=48h"], timeout=600)
        if rc == 0:
            freed += cache
        self.forget_build_cache()
        self.store.write("cleanup.json", {})
        why = (f"freed about {freed / 1024**3:.1f} GB: {len(folders)} old test folders and files, {removed} image "
               f"tags, old build cache" + (f"; {failed} couldn't go" if failed else ""))
        return failed == 0 or freed > 0, why

    def door_probe(self) -> dict[str, Any]:
        """The first-MB probe of both doors, at most every PROBE_EVERY s (kept in probe.json with its time, since each
        watchdog run is a new process); between probes, the last one. Doors not configured: nothing measured."""
        kept = self.store.read("probe.json")
        if not (PUBLIC_URL and TAILNET_URL):
            return {}
        if isinstance(kept.get("at"), int | float) and 0 <= self.clock() - kept["at"] < PROBE_EVERY:
            self.sample_requests()
            return kept
        found = {"at": self.clock(), "public": self.runner.first_mb(PUBLIC_URL),
                 "tailnet": self.runner.first_mb(TAILNET_URL)}
        self.store.write("probe.json", found)
        self.sample_requests(probed=True)
        return found

    def sample_requests(self, probed: bool = False) -> None:
        """#382 review S3: the tunnel's total request count each minute (``requests.json``, kept QUIET_KEEP s), with
        the probe's own requests counted apart, so ``tunnel_quiet`` can tell that nobody else used it all span."""
        data = self.store.read("requests.json")
        samples = [s for s in data.get("samples", []) if self.clock() - s[0] <= QUIET_KEEP]
        probes = int(data.get("probe_requests", 0)) + (len(PROBE_PATHS) if probed else 0)
        total = tunnel_total_requests(self.runner.get(TUNNEL_METRICS))
        if total is not None:
            samples.append([self.clock(), total, probes])
        self.store.write("requests.json", {"samples": samples, "probe_requests": probes})

    def tunnel_quiet(self) -> bool:
        """No request through the tunnel but the probe's own across the last QUIET_SPAN s (a whole span sampled)."""
        samples = self.store.read("requests.json").get("samples", [])
        now = self.clock()
        old = [s for s in samples if now - s[0] >= QUIET_SPAN]
        if not old or not samples:
            return False  # not sampled across the whole span yet: not known to be quiet
        first, last = old[-1], samples[-1]
        if last[1] < first[1]:
            return False  # cloudflared restarted meanwhile: its counter began again
        return (last[1] - first[1]) - (last[2] - first[2]) <= 0

    def nobody_watching(self) -> bool:
        """#382 review S3: the app's presence count (accounts whose player saved progress in the last minute, as the
        Health page's ``watching``) is 0, read-only from its database (CLEARSTREAM_HELPER_APP_DB, in doors.env). A
        count only, never who or what. Unset or unreadable: not known to be 0, so the slow-tunnel rule doesn't act."""
        if not APP_DB:
            return False
        import sqlite3
        try:
            conn = sqlite3.connect(f"file:{APP_DB}?mode=ro", uri=True, timeout=5)
            try:
                count = conn.execute("SELECT COUNT(DISTINCT username) FROM user_playback WHERE updated_at > ?",
                                     (self.clock() - 60,)).fetchone()[0]
            finally:
                conn.close()
        except sqlite3.Error:
            return False
        return int(count) == 0

    def forget_build_cache(self) -> None:  # after a prune, the next reading is a fresh one
        self.store.write("disk.json", {})

    def _broken_container(self, name: str) -> str | None:
        """Re-review blocker A: broken only from a positive reading of that container (exited, dead, restarting,
        paused, or unhealthy). A reading Docker didn't give raises ``CantTell``: nothing is restarted on a guess."""
        c = self.containers(timeout=PRESS_INSPECT_WAIT)[name]
        if c["status"] == "unknown":
            raise CantTell("Docker didn't answer for it")
        if c["status"] in BROKEN_STATES or c["health"] == "unhealthy":
            return f"{name} is {c['health'] if c['health'] == 'unhealthy' else c['status']}"
        return None

    def downloads_broken(self) -> str | None:
        """The helper's own reading of whether downloads are broken (lead decision on desk review B1: it never trusts
        the app's word for it): qBittorrent's container broken (a positive reading), or the qBittorrent watchdog's own
        threshold reached (``bad`` ≥ its CHECKS_NEEDED) in a file fresh enough to trust (re-review S-B). None: fine.
        ``CantTell``: Docker didn't answer, or the watchdog's count is at its threshold but too old to trust."""
        broken = self._broken_container(QBIT)
        if broken:
            return broken
        path = QBIT_WATCHDOG_STATE / "bad"
        try:
            bad, age = int(path.read_text().strip() or 0), self.clock() - path.stat().st_mtime
        except (OSError, ValueError):
            return None  # no qBittorrent watchdog here: the container's reading decides
        if bad >= QBIT_CHECKS_NEEDED:
            if age > QBIT_FRESH:
                raise CantTell("the qBittorrent watchdog's last reading is too old to trust")
            return f"qBittorrent has no network ({bad} checks in a row by the qBittorrent watchdog)"
        return None

    def vpn_broken(self) -> str | None:
        """Gluetun broken, by the helper's own positive reading; ``CantTell`` when Docker didn't answer."""
        return self._broken_container(GLUETUN)

    def mount_blocked(self, name: str) -> str | None:
        """Day 31: why ``name`` is stopped, for the start-exited rules.
        - "ready": Exited (or never started) because a bind source was missing, and every bind source is there now,
          the one Docker named not empty (a drive that came back); or, qBittorrent only, because it started before
          Gluetun ("cannot join network namespace").
        - "waiting": a bind source is still missing, or the named one is an empty folder (the bare mount point).
        - "unreadable": a bind source is there but can't be read (review N3: an I/O error, a dead mount).
        - "fine": running, or stopped for another reason: not these rules'.
        - None: Docker didn't answer (cant_tell)."""
        # never `{{json .}}` (its Config.Env carries secrets): the state, its error and the bind sources only
        fmt = "{{.State.Status}}\n{{json .State.Error}}\n{{json .HostConfig.Binds}}\n{{json .HostConfig.Mounts}}"
        rc, out = self.runner.run(["docker", "inspect", "--format", fmt, name], timeout=PRESS_INSPECT_WAIT)
        lines = out.strip().split("\n")
        if rc != 0 or len(lines) != 4:
            return None
        try:
            error, binds, mounts = (json.loads(x) for x in lines[1:])
        except ValueError:
            return None
        stopped = isinstance(error, str) and lines[0] in ("exited", "created")
        if stopped and name == QBIT and NETNS_ERROR.search(error):
            return "ready"  # started before Gluetun: start_exited (and the rule's vpn_healthy) wait for Gluetun healthy
        found = MOUNT_ERROR.search(error) if stopped else None
        if found is None:
            return "fine"
        named = found.group(1)
        # review N1: every bind source, not only the one Docker named (it stops at the first it misses)
        sources = {str(b).split(":", 1)[0] for b in (binds or []) if isinstance(b, str) and b.startswith("/")}
        sources |= {str(m.get("Source")) for m in (mounts or []) if isinstance(m, dict) and m.get("Type") == "bind"
                    and str(m.get("Source") or "").startswith("/")}
        if named:
            sources.add(named)
        if not sources:
            return "waiting"
        for source in sorted(sources):
            try:
                empty = False
                if source == named and stat.S_ISDIR(os.lstat(source).st_mode):
                    with os.scandir(source) as entries:
                        empty = not any(entries)
                else:
                    os.lstat(source)
            except FileNotFoundError:
                return "waiting"
            except PermissionError:
                if source != named:  # the desk's re-check F1: a root-only bind (qBittorrent's /etc/vpn
                    continue  # files, 0700) the helper's user can't look at; Docker reads it as root, so it's there
                return "unreadable"
            except OSError:
                return "unreadable"  # there, but it can't be read: plugging it in again isn't the answer
            if empty:
                return "waiting"  # the bare mount point, not the drive
        return "ready"

    def start_exited(self, name: str | None) -> tuple[bool, str]:
        """The action, for one container (review S1: the rule's own ``container``): start it if ``mount_blocked``
        reads "ready" now, qBittorrent only with Gluetun running and healthy. It reads afresh here, whatever the rule
        saw a minute ago; nothing ready starts nothing."""
        if name not in STARTABLE:
            return False, "not a container this rule may start"
        if self.mount_blocked(name) != "ready":
            return False, "it isn't waiting to start any more"
        if name == QBIT:
            g = self.containers(timeout=PRESS_INSPECT_WAIT)[GLUETUN]
            if g["status"] != "running" or g["health"] != "healthy":
                return False, "downloads wait for the VPN"
        rc, _ = self.runner.run(["docker", "start", name], timeout=120)
        if rc != 0:
            return False, f"docker start {name} failed (exit {rc})"
        return True, f"started {({APP: 'Clearstream', QBIT: 'downloads'})[name]} once what it needed was back"

    def disk(self) -> dict[str, Any]:
        now = self.monotonic()
        if self._disk and now - self._disk[0] < DISK_TTL:
            return self._disk[1]
        free_total = self.docker_disk()
        found = {"free": free_total[0] if free_total else None, "total": free_total[1] if free_total else None,
                 "build_cache": self.build_cache()}
        self._disk = (now, found)
        return found

    def qbit_watchdog_restart(self) -> float | None:
        try:
            return float((QBIT_WATCHDOG_STATE / "last-restart").read_text().strip())
        except (OSError, ValueError):
            return None

    def snapshot(self, fresh: bool = False) -> dict[str, Any]:
        """One reading at a time (desk review S4: each connection has a thread); "fresh" reuses one under
        RECHECK_REUSE s old, so a flood of rechecks measures at most once a minute."""
        with self._measuring:
            now = self.monotonic()
            age = now - self._snapshot[0] if self._snapshot else None
            if age is not None and age < (RECHECK_REUSE if fresh else SNAPSHOT_TTL):
                return self._snapshot[1]  # type: ignore[index]
            if fresh:
                self._disk = None
                self.forget_build_cache()
            return self._measure(now)

    def _measure(self, now: float) -> dict[str, Any]:
        events = self.store.events()
        qbit_at = self.qbit_watchdog_restart()
        if qbit_at:
            events.append({"id": f"{int(qbit_at)}-qbit-watchdog", "at": qbit_at, "by": "watchdog",
                           "action": "restart-downloads", "ok": True, "words": "restarted downloads",
                           "why": "downloads had lost the network behind a working VPN"})
        snap = {"at": self.clock(), "containers": self.containers(), "tunnel": self.tunnel(),
                "tailscale": self.tailscale(), "disk": self.disk(), "cleanup": self._cleanup_or_none(),
                "events": sorted(events, key=lambda e: e.get("at", 0))[-20:],
                "jobs": self.store.read("jobs.json")}  # re-review S-D: connector actions, running and done
        self._snapshot = (now, snap)
        return snap

    # ----- doing (each one a fixed command)
    def restart(self, action: str, params: dict[str, Any] | None = None) -> tuple[bool, str]:
        """``params``: check_params's validated values only (none of today's actions takes any)."""
        if action in CONNECTOR:
            if not connector_ready():
                return False, "not set up here"
            try:
                # in the foreground: this job (one at a time, its own words) is the only background layer (#377
                # re-review 3 S1; #378's run would otherwise start its own thread and answer "started" at once)
                ok, words = CONNECTOR[action](action, self.runner, background=False)
            except Exception as exc:  # noqa: BLE001 - the connector module's failure is an answer, not a crash
                return False, f"failed ({type(exc).__name__})"
            return bool(ok), str(words)[:200]
        run = self.runner.run
        if action == "restart-app":
            rc, out = run(["docker", "restart", "--time", "20", APP], timeout=120)
        elif action == "restart-engine":
            rc, out = run(["docker", "restart", "--time", "20", ENGINE], timeout=120)
        elif action == "restart-downloads":
            rc, out = run(["docker", "restart", "--time", "20", QBIT], timeout=120)
        elif action == "restart-outside-access":
            rc, out = run(["systemctl", "--user", "restart", TUNNEL_UNIT], timeout=60)
        elif action == "restart-vpn":
            rc, out = run(["docker", "restart", "--time", "20", GLUETUN], timeout=120)
            if rc == 0 and not self._healthy(GLUETUN, 120):
                return False, "the VPN didn't come back healthy within 2 minutes; downloads left as they were"
            if rc == 0:
                rc, out = run(["docker", "restart", "--time", "20", *VPN_GROUP], timeout=180)
        elif action == "prune-build-cache":
            # Build cache only (never images, so every rollback tag stays), older than 48 h: what the agents cleared
            # by hand on 12-02 (RECOVERY-20261202.md: "build cache older than 48 h (3.2 GB)").
            rc, out = run(["docker", "builder", "prune", "--force", "--filter", "until=48h"], timeout=600)
            self.forget_build_cache()
        elif action == "clean-up":
            return self.clean_up()
        elif action == "start-exited-container":
            return self.start_exited((params or {}).get("container"))
        else:
            return False, "not an action"
        return rc == 0, "done" if rc == 0 else f"failed (exit {rc})"

    def _healthy(self, name: str, within: float) -> bool:
        deadline = self.monotonic() + within
        while self.monotonic() < deadline:
            _, out = self.runner.run(["docker", "inspect", "--format",
                                      "{{if .State.Health}}{{.State.Health.Status}}{{end}}", name], timeout=10)
            if out.strip() == "healthy":
                return True
            time.sleep(3)
        return False


class Helper:
    """The socket's rules: the token, the allowlist, the caps, one action at a time, every action logged."""

    def __init__(self, host: Host, token: str, *, background: bool = True) -> None:
        self.host, self.token, self.background = host, token, background
        self.limits = Limits(host.store)
        self._busy = threading.Lock()

    def handle(self, raw: bytes, peer_uid: int | None) -> dict[str, Any]:
        if peer_uid != os.getuid():  # fails closed: an unreadable peer is refused too (desk review nit)
            return {"ok": False, "error": "refused"}
        try:
            request = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return {"ok": False, "error": "bad request"}
        if not isinstance(request, dict) or not isinstance(request.get("token"), str) or not self.token \
                or not hmac.compare_digest(request["token"].encode(), self.token.encode()):
            return {"ok": False, "error": "refused"}
        if set(request) - {"token", "action", "params"}:
            return {"ok": False, "error": "bad request"}  # nothing a request says goes unchecked
        action = request.get("action")
        if isinstance(action, str) and action in CONNECTOR_READ:  # read-only: at once, no cap, no lock
            if request.get("params", {}) != {}:
                return {"ok": False, "error": "bad params", "words": "this read takes no parameters"}
            try:
                snapshot = CONNECTOR_READ[action](action, self.host.runner)
            except (Exception, SystemExit) as exc:  # the module's failure is an answer, even SystemExit (re-review nit)
                log(f"{action} failed: {type(exc).__name__}")
                return {"ok": False, "error": "failed"}
            if not isinstance(snapshot, dict):
                return {"ok": False, "error": "failed"}
            return {"ok": True, "snapshot": snapshot}
        if not isinstance(action, str) or action not in ACTIONS:
            log(f"refused an unknown action ({str(action)[:40]!r})")
            return {"ok": False, "error": "unknown action"}
        try:
            params = check_params(action, request.get("params", {}))
        except BadParam as exc:
            log(f"{action} refused: {exc}")  # the reason only, never the value (it may name a secret's path)
            return {"ok": False, "error": "bad params", "words": str(exc)}
        if action == "status":
            return {"ok": True, "snapshot": self.host.snapshot()}
        if action == "recheck":
            return {"ok": True, "snapshot": self.host.snapshot(fresh=True)}
        if action == "job-status":  # re-review S-D: a connector action's outcome, polled by its id
            job = self.host.store.read("jobs.json").get(params["job"])
            return {"ok": True, "job": job} if job else {"ok": False, "error": "unknown job"}
        if action in CONNECTOR and not connector_ready():  # before any cap: production says so and spends nothing
            # "not_configured": the code Connectors (#378) reads (contract test pins it); the words are for people
            return {"ok": False, "error": NOT_CONFIGURED, "words": "not set up here"}
        if action in NEEDS_BROKEN:
            try:
                broken = getattr(self.host, NEEDS_BROKEN[action])()
            except CantTell as exc:  # re-review blocker A: a reading not taken never restarts anything
                log(f"{action} refused: can't tell ({exc})")
                return {"ok": False, "error": "cant_tell", "words": "couldn't check it just now; try again in a minute"}
            if broken is None:
                log(f"{action} refused: the helper's own reading says it isn't broken")
                return {"ok": False, "error": "not broken", "words": "it looks fine now, so there's nothing to fix"}
        if not self._busy.acquire(blocking=False):
            return {"ok": False, "error": "busy", "words": "Another fix is still running. Try again in a minute."}
        try:
            with self.host.store.lock(wait=LOCK_WAIT):
                now = self.host.clock()
                refused = self.limits.refusal(action, now)
                if not refused:
                    self.limits.note(action, now)
        except Busy:
            self._busy.release()
            return {"ok": False, "error": "busy", "words": "Another fix is still running. Try again in a minute."}
        except BaseException:
            self._busy.release()
            raise
        if refused:
            self._busy.release()
            log(f"{action} refused: {refused}")
            return {"ok": False, "error": "limited", "words": refused}
        log(f"{action} asked by the app")
        # Re-review S-D: a connector action (up to minutes) is a job: answered "accepted" with its id at once, its
        # outcome (connect: the DNS name) in job-status and in status's "jobs".
        job = secrets.token_hex(6) if action in CONNECTOR else None
        if job:
            self._job(job, action=action, state="running", started=now)
        if self.background:
            # Answered first: restarting the app ends the very connection that asked.
            threading.Thread(target=self._run, args=(action, now, params, job), daemon=True).start()
            return {"ok": True, "accepted": True, "words": ACTIONS[action][0], **({"job": job} if job else {})}
        return {**self._run(action, now, params, job), **({"job": job} if job else {})}

    def _job(self, job: str, **fields: Any) -> None:
        with self.host.store.lock():
            jobs = self.host.store.read("jobs.json")
            jobs[job] = {**jobs.get(job, {}), **fields}
            kept = sorted(jobs.items(), key=lambda kv: kv[1].get("started", 0))[-JOBS_KEPT:]
            self.host.store.write("jobs.json", dict(kept))

    def _run(self, action: str, now: float, params: dict[str, Any] | None = None,
             job: str | None = None) -> dict[str, Any]:
        ok, why = False, "failed"
        try:
            if self.background and not job:
                time.sleep(1.0)
            ok, why = self.host.restart(action, params or {})
            with self.host.store.lock():
                self.host.store.add_event(event("admin", action, ok, why, now))
            self.host._snapshot = None
            log(f"{action}: {why}")
            # The owner hears of every press too, so restarts nobody pressed (a compromised app) can't go unnoticed.
            self.host.runner.notify(f"Clearstream: {ACTIONS[action][0]} (Fix it)",
                                    f"Settings → Health {ACTIONS[action][0]}: {why}.")
            return {"ok": ok, "accepted": True, "words": ACTIONS[action][0], "why": why}
        finally:
            if job:
                self._job(job, state="done" if ok else "failed", ok=ok, words=str(why)[:200],
                          finished=self.host.clock())
            self._busy.release()


def peer_uid(conn: socket.socket) -> int | None:
    try:
        creds = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    except OSError:
        return None
    return struct.unpack("3i", creds)[1]


def serve(helper: Helper, path: Path = SOCKET_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    if path.exists() or path.is_symlink():
        path.unlink()
    old = os.umask(0o177)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(str(path))
    finally:
        os.umask(old)
    os.chmod(path, 0o600)
    server.listen(8)
    log(f"listening on {path}")
    clients = threading.BoundedSemaphore(MAX_CLIENTS)
    while True:
        conn, _ = server.accept()
        if not clients.acquire(blocking=False):  # too many at once: closed unanswered, nothing measured or run
            conn.close()
            continue
        threading.Thread(target=_answer, args=(helper, conn, clients), daemon=True).start()


def _answer(helper: Helper, conn: socket.socket, clients: threading.BoundedSemaphore | None = None) -> None:
    try:
        _answer_one(helper, conn)
    finally:
        if clients is not None:
            clients.release()


def _answer_one(helper: Helper, conn: socket.socket) -> None:
    with conn:
        if peer_uid(conn) != os.getuid():  # day 32 fuzz: another uid is refused before a byte is read, whatever it sent
            with contextlib.suppress(OSError):
                conn.settimeout(10.0)
                conn.sendall(json.dumps({"ok": False, "error": "refused"}).encode() + b"\n")
            return
        deadline = time.monotonic() + REQUEST_DEADLINE  # the whole request, not each read (desk review nit)
        raw = b""
        try:
            while b"\n" not in raw and len(raw) <= MAX_REQUEST:
                left = deadline - time.monotonic()
                if left <= 0:
                    return
                conn.settimeout(left)
                chunk = conn.recv(512)
                if not chunk:
                    break
                raw += chunk
        except OSError:
            return
        if len(raw) > MAX_REQUEST:
            reply: dict[str, Any] = {"ok": False, "error": "bad request"}
        else:
            try:
                reply = helper.handle(raw.strip(), peer_uid(conn))
            except Exception as exc:  # noqa: BLE001 - one bad request never stops the helper
                log(f"error: {type(exc).__name__}")
                reply = {"ok": False, "error": "failed"}
        conn.settimeout(10.0)
        with contextlib.suppress(OSError):
            conn.sendall(json.dumps(reply).encode() + b"\n")


# ----- the watchdog: one engine, its rules in rules.json (docs/SELF-HEALING.md)
def internet_up(runner: Runner) -> bool:
    """The internet answers (two resolvers' HTTPS ports, by address: no DNS): a restart can only help then."""
    return runner.reachable("1.1.1.1", 443) or runner.reachable("9.9.9.9", 443)


class Reading:
    """One watchdog run's measurements, each taken at most once however many rules read it."""

    def __init__(self, host: Host) -> None:
        self.host, self._seen = host, {}  # type: ignore[var-annotated]

    def get(self, name: str) -> Any:
        if name not in self._seen:
            self._seen[name] = getattr(self.host, name)()
        return self._seen[name]

    def mount_blocked(self, name: str) -> str | None:
        key = f"mount:{name}"
        if key not in self._seen:
            self._seen[key] = self.host.mount_blocked(name)
        return self._seen[key]  # type: ignore[no-any-return]

    def unit(self, unit: str) -> str:
        key = f"unit:{unit}"
        if key not in self._seen:
            _, out = self.host.runner.run(["systemctl", "--user", "show", unit, "-p", "ActiveState"], timeout=10)
            props = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
            self._seen[key] = props.get("ActiveState") or None
        return self._seen[key]  # type: ignore[no-any-return]


def _gb(n: int | None) -> float | None:
    return None if n is None else n / 1024**3


# What a rule may measure, by name, and the guards it may name. Each signal returns a value, or None (no answer: the
# condition's "missing" says whether that counts as bad). A rule names only these; it can't name a command.
SIGNALS: dict[str, Callable[[Reading, dict[str, Any]], Any]] = {
    "tunnel_connections": lambda r, c: r.get("tunnel")["connections"],
    "docker_free_gb": lambda r, c: _gb((r.get("docker_disk") or (None,))[0]),
    "build_cache_gb": lambda r, c: _gb(r.get("build_cache")),
    "container_health": lambda r, c: r.get("containers")[c["container"]]["health"],
    "container_status": lambda r, c: r.get("containers")[c["container"]]["status"],
    "unit_state": lambda r, c: r.unit(c["unit"]),
    # Day 31: seconds to the first MB through the public door and through the tailnet door (Host.door_probe)
    "public_first_mb_s": lambda r, c: r.get("door_probe").get("public"),
    "tailnet_first_mb_s": lambda r, c: r.get("door_probe").get("tailnet"),
    # Day 31: "ready" | "waiting" | "unreadable" | "fine" (Host.mount_blocked), one of STARTABLE
    "mount_blocked": lambda r, c: r.mount_blocked(c["container"]),
}
GUARDS: dict[str, Callable[[Reading], bool]] = {
    # Stopped on purpose, or failed (systemd's Restart=on-failure has it): not the watchdog's to start.
    "tunnel_active": lambda r: r.get("tunnel")["active"] == "active",
    "tunnel_settled": lambda r: r.get("tunnel")["since"] is None
    or r.host.clock() - r.get("tunnel")["since"] >= TUNNEL_SETTLE,
    # The internet answers: otherwise a restart can't help.
    "internet_up": lambda r: internet_up(r.host.runner),
    # Nobody away from home is mid-request through the tunnel (a slow tunnel still works: never cut a viewer off it)
    "tunnel_idle": lambda r: tunnel_requests(r.host.runner.get(TUNNEL_METRICS)) == 0,
    # #382 review S3: no outside request across the whole span (the gauge above is one sample), and nobody watching
    "tunnel_quiet": lambda r: r.host.tunnel_quiet(),
    "nobody_watching": lambda r: r.host.nobody_watching(),
    # Day 31: Gluetun runs and is healthy (qBittorrent lives in its network namespace)
    "vpn_healthy": lambda r: r.get("containers")[GLUETUN]["status"] == "running"
    and r.get("containers")[GLUETUN]["health"] == "healthy",
}
OPS: dict[str, Callable[[Any, Any], bool]] = {
    "<": lambda a, b: a < b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, ">=": lambda a, b: a >= b,
    "==": lambda a, b: a == b, "!=": lambda a, b: a != b,
}
RULE_KEYS = {"name", "about", "evidence", "when", "only_if", "requires", "checks", "span", "action", "cooldown",
             "per_hour", "per_day", "container", "why", "title", "alert", "gave_up_title", "gave_up_alert"}
PER_DAY_MAX = 3  # day 31: a rule's optional per_day cap (start-exited-container: 3 a day, lead decision 2026-12-04)


def rule_errors(rules: Any) -> list[str]:
    """What is wrong with a rules file (empty: it may run). A bad file runs no rule at all."""
    if not isinstance(rules, list) or not rules:
        return ["the rules file must be a non-empty list"]
    errors, names = [], set()
    for i, rule in enumerate(rules):
        where = f"rule {i + 1}"
        if not isinstance(rule, dict):
            errors.append(f"{where}: not an object")
            continue
        where = f"rule {rule.get('name', i + 1)!r}"
        errors += [f"{where}: unknown key {k!r}" for k in sorted(set(rule) - RULE_KEYS)]
        if not isinstance(rule.get("name"), str) or not re.fullmatch(r"[a-z0-9-]{1,40}", rule["name"]) \
                or rule["name"] in names:
            errors.append(f"{where}: needs a unique name of a-z, 0-9 and -")
        names.add(rule.get("name"))
        action = rule.get("action")
        if action not in WATCHDOG_ACTIONS:  # never a VPN-stack restart, a connector or the app (desk review B1)
            errors.append(f"{where}: the action must be one of {', '.join(WATCHDOG_ACTIONS)}")
        conditions = rule.get("when")
        if not isinstance(conditions, list) or not conditions:
            errors.append(f"{where}: 'when' needs at least one condition")
            conditions = []
        for cond in conditions:
            if not isinstance(cond, dict) or cond.get("signal") not in SIGNALS or cond.get("op") not in OPS \
                    or "value" not in cond or cond.get("missing", "ok") not in ("ok", "bad"):
                errors.append(f"{where}: a condition needs a known signal, op and value")
            elif cond["signal"].startswith("container_") and cond.get("container") not in CONTAINERS:
                errors.append(f"{where}: a container condition needs one of the known containers")
            elif cond["signal"] == "unit_state" and cond.get("unit") not in UNITS:
                errors.append(f"{where}: a unit condition needs one of the known units")
            elif cond["signal"] == "mount_blocked" and cond.get("container") not in STARTABLE:
                errors.append(f"{where}: a mount_blocked condition needs the app or qBittorrent")
        for key in ("only_if", "requires"):
            if any(g not in GUARDS for g in rule.get(key, [])):
                errors.append(f"{where}: unknown guard in {key}")
        for key, low in (("checks", 1), ("span", 0), ("cooldown", 60), ("per_hour", 1)):
            if not isinstance(rule.get(key), int | float) or rule[key] < low:
                errors.append(f"{where}: {key} must be a number of at least {low}")
        if isinstance(rule.get("per_hour"), int | float) and rule["per_hour"] > 6:
            errors.append(f"{where}: per_hour may be at most 6")
        if "per_day" in rule and (not isinstance(rule["per_day"], int) or not 1 <= rule["per_day"] <= PER_DAY_MAX):
            errors.append(f"{where}: per_day must be a whole number from 1 to {PER_DAY_MAX}")
        if action == "start-exited-container" and not isinstance(rule.get("per_day"), int):
            errors.append(f"{where}: start-exited-container needs a per_day cap")
        if action == "start-exited-container" and (
                rule.get("container") not in STARTABLE
                or any(c.get("container") != rule.get("container") for c in conditions
                       if isinstance(c, dict) and c.get("signal") == "mount_blocked")):
            errors.append(f"{where}: start-exited-container needs its container (the app or qBittorrent), the same "
                          "as its mount_blocked condition's")
        if "container" in rule and action != "start-exited-container":
            errors.append(f"{where}: only start-exited-container takes a container")
        for key in ("why", "title", "alert", "gave_up_title", "gave_up_alert"):
            if not isinstance(rule.get(key), str) or not rule[key]:
                errors.append(f"{where}: needs its {key} text")
    return errors


def load_rules(path: Path = RULES_FILE) -> list[dict[str, Any]]:
    try:
        rules = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise ValueError(f"can't read {path}: {type(exc).__name__}") from None
    errors = rule_errors(rules)
    if errors:
        raise ValueError("; ".join(errors[:5]))
    return rules


def _holds(reading: Reading, cond: dict[str, Any]) -> bool:
    value = SIGNALS[cond["signal"]](reading, cond)
    if value is None:
        return cond.get("missing", "ok") == "bad"
    try:
        return OPS[cond["op"]](value, cond["value"])
    except TypeError:
        return False


def _say(text: str, **values: Any) -> str:
    try:
        return text.format(**values)
    except (KeyError, IndexError, ValueError):
        return text


def run_rule(host: Host, reading: Reading, rule: dict[str, Any], st: dict[str, Any], now: float,
             save: Callable[[], None] = lambda: None) -> str:
    """One rule, one check: "ok", "counting", "off:GUARD", "waiting:GUARD", "cooldown", "capped", "acted", "failed"."""
    name = rule["name"]
    for guard in rule.get("only_if", []):
        if not GUARDS[guard](reading):
            st.update(bad=0, first_bad=None)
            return f"off:{guard}"
    if not all(_holds(reading, cond) for cond in rule["when"]):  # in order: a cheap first condition spares the rest
        if st.get("bad"):
            log(f"{name}: fine again")
        st.update(bad=0, first_bad=None, gave_up=None)
        return "ok"
    st["bad"] = int(st.get("bad") or 0) + 1
    st["first_bad"] = st.get("first_bad") or now
    log(f"{name}: bad ({st['bad']}/{rule['checks']})")
    if st["bad"] < rule["checks"] or now - st["first_bad"] < rule["span"]:
        return "counting"
    for guard in rule.get("requires", []):
        if not GUARDS[guard](reading):
            log(f"{name}: waiting, {guard} doesn't hold")
            return f"waiting:{guard}"
    acted = [t for t in st.get("acted", []) if now - float(t) < 3600]
    if now - float(st.get("last") or 0) < rule["cooldown"]:
        # #382 review S4: with a cool-down of an hour or more the hourly cap is never reached, so "still bad after
        # acting" is said here instead: once, when the rule is fully bad again inside its cool-down
        # (not for an alert-only rule: its own alert repeats after the cool-down)
        if (rule["action"] not in WATCH_ONLY and rule["cooldown"] * rule["per_hour"] >= 3600 and st.get("acted")
                and not st.get("gave_up")):
            st["gave_up"] = now
            host.runner.notify(rule["gave_up_title"], _say(rule["gave_up_alert"], per_hour=rule["per_hour"]))
        return "cooldown"
    day = [t for t in st.get("acted_day", []) if now - float(t) < 86400]
    if len(acted) >= rule["per_hour"] or ("per_day" in rule and len(day) >= rule["per_day"]):
        if not st.get("gave_up"):
            st["gave_up"] = now
            host.runner.notify(rule["gave_up_title"], _say(rule["gave_up_alert"], per_hour=rule["per_hour"]))
        return "capped"
    limits = Limits(host.store)  # re-review S-C: only the rule's own caps; presses never use up the watchdog's slots
    minutes = max(1, int(now - st["first_bad"]) // 60)
    # Noted before acting and saved at once (desk review S1): a run killed mid-action has still spent its cool-down.
    # gave_up cleared: a later cap window (still bad) alerts once more (re-review S-C: one alert per cap window)
    st.update(bad=0, first_bad=None, acted=[*acted, now], last=now, gave_up=None,
              **({"acted_day": [*day, now]} if "per_day" in rule else {}))
    save()
    if rule["action"] not in WATCH_ONLY:
        limits.note(rule["action"], now, counted=False)  # a press waits its cool-down; the presses' count is theirs
    params = {"container": rule["container"]} if "container" in rule else None  # review S1: its own container only
    ok, why = (True, "alerted") if rule["action"] in WATCH_ONLY else host.restart(rule["action"], params)
    host.store.add_event({**event("watchdog", rule["action"], ok, _say(rule["why"], minutes=minutes) if ok else why,
                                  now), "rule": name})
    host._snapshot = None
    log(f"{name}: {rule['action']} after {minutes} min: {why}")
    host.runner.notify(rule["title"] if ok else f"{rule['title']} (failed)",
                       _say(rule["alert"], minutes=minutes) + ("" if ok else f" It failed: {why}."))
    return "acted" if ok else "failed"


def watchdog(host: Host, rules: list[dict[str, Any]] | None = None) -> dict[str, str]:
    """One check of every rule (clearstream-watchdog.timer, every minute). Returns each rule's outcome."""
    rules = load_rules() if rules is None else rules
    store, now, reading = host.store, host.clock(), Reading(host)
    out = {}
    with store.lock():
        state = store.read("watchdog.json")
        for rule in rules:
            st = state.setdefault(rule["name"], {})
            try:
                out[rule["name"]] = run_rule(host, reading, rule, st, now,
                                             save=lambda: store.write("watchdog.json", state))
            except Exception as exc:  # noqa: BLE001 - one rule's failure never stops the others
                log(f"{rule['name']}: error {type(exc).__name__}")
                out[rule["name"]] = "error"
            store.write("watchdog.json", state)
    return out


def read_token(path: Path = TOKEN_FILE) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=["serve", "watchdog", "status"])
    args = parser.parse_args(argv)
    host = Host()
    added = load_connector_actions()
    if added:
        log(f"connector actions: {', '.join(added)} ({'on' if connector_ready() else 'not set up here'})")
    if args.command == "serve":
        token = read_token()
        if len(token) < 32:
            log(f"no token in {TOKEN_FILE} (run install.sh); not serving")
            return 2
        serve(Helper(host, token))
    elif args.command == "watchdog":
        try:
            rules = load_rules()
        except ValueError as exc:
            log(f"watchdog: no rule runs: {exc}")
            return 2
        log("watchdog: " + ", ".join(f"{k} {v}" for k, v in watchdog(host, rules).items()))
    else:
        print(json.dumps(host.snapshot(fresh=True), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
