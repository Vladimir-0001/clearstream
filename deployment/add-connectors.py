#!/usr/bin/env python3
"""Add Settings → Connectors' services to an existing install's Compose file, leaving its VPN untouched (day 31).

The connectors need three services (cloudflared, tailscale, gluetun-check) and the edge network beside the app. On an
install whose Compose file predates them (the owner's production: ``~/.config/clearstream/docker-compose.yml``), this
copies exactly those blocks from the repository's docker-compose.yml into it. Then it adds the edge network to the
app, and trusts the edge subnet's forwarded headers. Nothing else changes, gluetun least of all (#378 S5):

- **Refuses while gluetun belongs to another file.** If the running gluetun was created from a Compose file other than
  the one being changed (production's came from the stale repository checkout), it refuses (exit 3). Pointing the
  helper at this file then could recreate the VPN from a definition it wasn't made from. Migrate first, and move
  gluetun into this file with the owner's OK (docs/OPERATIONS.md, ROADMAP).
- **Proves it, then writes.** It renders the old and the new file with ``docker compose config`` (privately: the
  rendered config holds secrets, never printed) and refuses unless every service but the app and the three new ones,
  and every network but edge, renders byte for byte the same. The app may differ only in its networks and its
  ``FORWARDED_ALLOW_IPS``.
- **Keeps a copy and never starts anything.** It keeps ``FILE.before-connectors-<UTC>`` (0600) and writes the new
  file atomically. It never starts a container: that is Connect (the host helper) or the next app update.

``--check`` does everything but write. Run it through ``deployment/app-update.sh --connectors [--check] FILE DIR``.
Python 3.10 standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

NEW_SERVICES = ("cloudflared", "tailscale", "gluetun-check")
GLUETUN = "clearstream-gluetun"
FORWARDED = "      FORWARDED_ALLOW_IPS: ${FORWARDED_ALLOW_IPS:-127.0.0.1},${CLEARSTREAM_EDGE_SUBNET:-172.31.240.0/28}\n"
TOP_KEY = re.compile(r"^[a-z][a-z0-9_-]*:", re.M)
# What chooses gluetun's provider, servers, forwarding and keys: scripts/vpn-migrate.py's PROVIDER_KEYS and SECRETS
# (with their *_SECRETFILE), which belong in gluetun.env (tests/test_d31_access_connectors.py keeps the lists equal).
SETUP_KEYS = (
    "VPN_SERVICE_PROVIDER", "VPN_TYPE", "SERVER_COUNTRIES", "SERVER_REGIONS", "SERVER_CITIES", "SERVER_HOSTNAMES",
    "SERVER_NAMES", "SERVER_NUMBER", "SERVER_CATEGORIES", "ISP", "OWNED_ONLY", "FREE_ONLY", "PREMIUM_ONLY",
    "STREAM_ONLY", "MULTIHOP_ONLY", "PORT_FORWARD_ONLY", "SECURE_CORE_ONLY", "TOR_ONLY", "VPN_PORT_FORWARDING",
    "VPN_PORT_FORWARDING_PROVIDER", "VPN_PORT_FORWARDING_LISTENING_PORT", "FIREWALL_VPN_INPUT_PORTS",
    "WIREGUARD_ENDPOINT_IP", "WIREGUARD_ENDPOINT_PORT", "WIREGUARD_PUBLIC_KEY", "WIREGUARD_MTU",
    "WIREGUARD_IMPLEMENTATION", "WIREGUARD_PERSISTENT_KEEPALIVE_INTERVAL", "OPENVPN_PROTOCOL", "OPENVPN_ENDPOINT_IP",
    "OPENVPN_ENDPOINT_PORT", "OPENVPN_VERSION", "PRIVATE_INTERNET_ACCESS_OPENVPN_ENCRYPTION_PRESET",
    "WIREGUARD_PRIVATE_KEY", "WIREGUARD_ADDRESSES", "WIREGUARD_PRESHARED_KEY", "OPENVPN_USER", "OPENVPN_PASSWORD",
    "WIREGUARD_CONF",
)
# One such key set under gluetun's `environment:`, as a mapping (`KEY: v`) or a list (`- KEY=v`), quoted or not.
SETUP_KEY = re.compile(r"^[ \t]+(?:-[ \t]+)?[\"']?(" + "|".join(SETUP_KEYS) + r")(?:_SECRETFILE)?[\"']?[ \t]*[:=]",
                       re.M)


class Refused(RuntimeError):
    """Why nothing was written, in plain words."""


class AlreadyDone(RuntimeError):
    """The connectors are in the file already: nothing to do (a second run is fine)."""


def block(text: str, name: str, indent: str = "  ") -> str:
    """One mapping entry (``  name:`` and everything indented under it), with the comment lines just above it that
    belong to it (an indented ``# ----`` heading)."""
    found = re.search(rf"^{indent}{re.escape(name)}:\n(?:(?:{indent} .*|\s*)\n)*", text, re.M)
    if not found:
        raise Refused(f"the repository's compose has no {name!r}")
    return found.group(0).rstrip("\n") + "\n"


def section_end(text: str, key: str) -> int:
    """Where the top-level ``key:`` mapping ends (the start of the next top-level key, or the end)."""
    start = re.search(rf"^{key}:.*\n", text, re.M)
    if not start:
        raise Refused(f"the file has no top-level {key!r}")
    following = TOP_KEY.search(text, start.end())
    return following.start() if following else len(text)


def transform(private: str, repo: str) -> str:
    """The private file with the connectors added. Text in, text out: every byte outside the insertions is kept."""
    if re.search(r"^  cloudflared:\n", private, re.M):
        raise AlreadyDone("already added (it has a cloudflared service); nothing changed")
    gluetun = block(private, "gluetun") if re.search(r"^  gluetun:\n", private, re.M) else ""
    reads_env = "secrets/access/vpn/gluetun.env" in gluetun and "target: /run/secrets/clearstream-vpn" in gluetun
    if gluetun and not reads_env:
        # #378 re-review 2: a gluetun defined inline (provider and keys in the file) doesn't read Clearstream's
        # gluetun.env, so the helper's Switch could only recreate the same tunnel and claim another one.
        raise Refused("its gluetun doesn't read Clearstream's gluetun.env (no env_file and no /run/secrets/"
                      "clearstream-vpn folder); migrate it first (scripts/vpn-migrate.py, docs/OPERATIONS.md)")
    inline = sorted({m.group(1) for m in SETUP_KEY.finditer(gluetun)})
    if inline:
        # #386 nit: Compose's `environment:` overrides `env_file`, so a provider or key set in the file would win
        # over every set-up the page switches to.
        raise Refused(f"its gluetun sets {', '.join(inline)} in the file, which would override Clearstream's "
                      "gluetun.env; move them into gluetun.env first (scripts/vpn-migrate.py, docs/OPERATIONS.md)")
    app = block(private, "app")
    if "FORWARDED_ALLOW_IPS" in app:
        raise Refused("the app already sets FORWARDED_ALLOW_IPS in the file; add the edge subnet to it by hand")
    new_app = app
    if not re.search(r"^    networks:\n    - backend\n", new_app, re.M):
        raise Refused("the app's networks aren't the usual '- backend' list; add '- edge' by hand")
    new_app = new_app.replace("    networks:\n    - backend\n", "    networks:\n    - backend\n    - edge\n", 1)
    if not re.search(r"^    environment:\n", new_app, re.M):
        raise Refused("the app has no environment mapping; add FORWARDED_ALLOW_IPS by hand")
    new_app = new_app.replace("    environment:\n", "    environment:\n" + FORWARDED, 1)
    out = private.replace(app, new_app, 1)
    services = "".join(block(repo, name) for name in NEW_SERVICES)
    end = section_end(out, "services")
    out = out[:end] + services + out[end:]
    edge = block(repo, "edge")
    end = section_end(out, "networks")
    return out[:end] + edge + out[end:]


def gluetun_created_from(container: str = GLUETUN) -> set[str] | None:
    """The Compose file(s) the running gluetun was created from (its label), or None when there is no gluetun."""
    done = subprocess.run(["docker", "inspect", "--format",  # noqa: S603,S607 - fixed argv
                           '{{index .Config.Labels "com.docker.compose.project.config_files"}}', container],
                          capture_output=True, text=True, timeout=30, check=False)
    if done.returncode != 0:
        return None
    return {os.path.realpath(f.strip()) for f in done.stdout.strip().split(",") if f.strip()}


def rendered(path: Path, project_dir: Path) -> dict:
    """``docker compose config`` of one file, parsed (never printed: it holds the environment's secrets)."""
    done = subprocess.run(["docker", "compose", "--project-directory", str(project_dir),  # noqa: S603,S607
                           "-f", str(path), "config", "--format", "json"],
                          capture_output=True, text=True, timeout=120, check=False)
    if done.returncode != 0:
        raise Refused(f"docker compose couldn't read {path.name} (exit {done.returncode})")
    return json.loads(done.stdout)


def unchanged(old: dict, new: dict) -> list[str]:
    """What changed beyond the allowed: the names, never the values."""
    problems = []
    for name, service in old.get("services", {}).items():
        theirs = new.get("services", {}).get(name)
        if name == "app" and theirs is not None:
            a = {k: v for k, v in service.items() if k not in ("networks", "environment")}
            b = {k: v for k, v in theirs.items() if k not in ("networks", "environment")}
            env_a = {k: v for k, v in (service.get("environment") or {}).items() if k != "FORWARDED_ALLOW_IPS"}
            env_b = {k: v for k, v in (theirs.get("environment") or {}).items() if k != "FORWARDED_ALLOW_IPS"}
            if a != b or env_a != env_b or set(service.get("networks") or {}) | {"edge"} != set(theirs.get("networks")
                                                                                              or {}):
                problems.append("app")
        elif theirs != service:
            problems.append(name)
    added = set(new.get("services", {})) - set(old.get("services", {}))
    if added - set(NEW_SERVICES):
        problems.append("unexpected services: " + ", ".join(sorted(added - set(NEW_SERVICES))))
    for name, network in old.get("networks", {}).items():
        if new.get("networks", {}).get(name) != network:
            problems.append(f"network {name}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true", help="everything but write")
    parser.add_argument("--container", default=GLUETUN)
    parser.add_argument("compose_file", type=Path, help="the install's Compose file, e.g. ~/.config/clearstream/...")
    parser.add_argument("project_dir", type=Path)
    parser.add_argument("--repo-compose", type=Path, default=Path(__file__).resolve().parents[1] / "docker-compose.yml")
    args = parser.parse_args(argv)
    target = args.compose_file.expanduser().resolve()
    try:
        created = gluetun_created_from(args.container)
        if created is not None and created != {os.path.realpath(target)}:
            raise Refused(f"the running gluetun was created from {', '.join(sorted(created))}, not {target}. "
                          "Run scripts/vpn-migrate.py, then move gluetun into this file with the owner's OK "
                          "(docs/OPERATIONS.md \"Production's VPN container came from the stale checkout\").")
        text = transform(target.read_text(), args.repo_compose.read_text())
        with tempfile.NamedTemporaryFile("w", dir=target.parent, prefix=f".{target.name}.", suffix=".new",
                                         delete=False) as out:
            out.write(text)
            candidate = Path(out.name)
        try:
            os.chmod(candidate, target.stat().st_mode & 0o777)
            problems = unchanged(rendered(target, args.project_dir), rendered(candidate, args.project_dir))
            if problems:
                raise Refused("the change would touch more than the connectors: " + ", ".join(problems))
            print(f"{target}: adds {', '.join(NEW_SERVICES)} and the edge network; the app joins edge and trusts its "
                  "subnet. Every other service, gluetun included, renders the same.")
            if args.check:
                return 0
            stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
            backup = target.with_name(f"{target.name}.before-connectors-{stamp}")
            fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as copy:
                copy.write(target.read_text())
            os.replace(candidate, target)
            print(f"written; the old file is {backup.name}. Nothing was started.")
            return 0
        finally:
            candidate.unlink(missing_ok=True)
    except AlreadyDone as exc:
        print(f"add-connectors: {exc}")
        return 0
    except Refused as exc:
        print(f"add-connectors: refused: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
