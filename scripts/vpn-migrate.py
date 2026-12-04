#!/usr/bin/env python3
"""Move a running gluetun's VPN set-up into gluetun.env and 0600 key files, printing no secret (day 31).

Before day 31 the repository's docker-compose.yml set gluetun's provider inline (your-provider, your provider's city) and read the
WireGuard key and address from /etc/vpn. From day 31 gluetun reads its provider from
``${DATA_ROOT}/secrets/access/vpn/gluetun.env`` and its keys from files beside it, and it refuses to start without
that file (fail closed). Run this ONCE, before the new compose applies to gluetun, on any install made before day 31
(the owner's production included). docs/CONNECTORS.md "Upgrading: migrate first"; docs/OPERATIONS.md has production's
steps.

What it does:
- reads the running container's provider settings (only a fixed list of non-secret variables, through a docker
  template that prints nothing else) and keeps those that differ from the image's defaults;
- streams each key or password straight from Docker into its 0600 file: an inline variable through a template that
  prints only that value, a mounted secret file through ``docker exec … cat``. Neither ever reaches this script's
  output, a log or the terminal;
- writes ``gluetun.env`` (with ``CLEARSTREAM_VPN=1``, which the compose's guard needs) last, atomically.

Idempotent: a second run that would write the same files says so and changes nothing. A different gluetun.env already
there is never overwritten (exit 3). ``--verify`` compares the files with the running container (exit 0: they match).
It only reads the container: it never restarts, recreates or changes it.

Python 3.10 standard library only: it runs on the host's own python3.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

CONTAINER = "clearstream-gluetun"
MOUNT = "/run/secrets/clearstream-vpn"  # where the compose mounts the folder in gluetun
# Non-secret variables that choose the provider, its servers and port forwarding (gluetun v3.41's names).
PROVIDER_KEYS = (
    "VPN_SERVICE_PROVIDER", "VPN_TYPE", "SERVER_COUNTRIES", "SERVER_REGIONS", "SERVER_CITIES", "SERVER_HOSTNAMES",
    "SERVER_NAMES", "SERVER_NUMBER", "SERVER_CATEGORIES", "ISP", "OWNED_ONLY", "FREE_ONLY", "PREMIUM_ONLY",
    "STREAM_ONLY", "MULTIHOP_ONLY", "PORT_FORWARD_ONLY", "SECURE_CORE_ONLY", "TOR_ONLY", "VPN_PORT_FORWARDING",
    "VPN_PORT_FORWARDING_PROVIDER", "VPN_PORT_FORWARDING_LISTENING_PORT", "FIREWALL_VPN_INPUT_PORTS",
    "WIREGUARD_ENDPOINT_IP", "WIREGUARD_ENDPOINT_PORT", "WIREGUARD_PUBLIC_KEY", "WIREGUARD_MTU",
    "WIREGUARD_IMPLEMENTATION", "WIREGUARD_PERSISTENT_KEEPALIVE_INTERVAL", "OPENVPN_PROTOCOL", "OPENVPN_ENDPOINT_IP",
    "OPENVPN_ENDPOINT_PORT", "OPENVPN_VERSION", "PRIVATE_INTERNET_ACCESS_OPENVPN_ENCRYPTION_PRESET",
)
# (gluetun's variable, its default secret file in the container, our file). The variable's value, when set inline,
# wins; else the file its *_SECRETFILE names (or the default) when it exists in the container.
SECRETS = (
    ("WIREGUARD_PRIVATE_KEY", "/run/secrets/wireguard_private_key", "wireguard_private_key"),
    ("WIREGUARD_ADDRESSES", "/run/secrets/wireguard_addresses", "wireguard_addresses"),
    ("WIREGUARD_PRESHARED_KEY", "/run/secrets/wireguard_preshared_key", "wireguard_preshared_key"),
    ("OPENVPN_USER", "/run/secrets/openvpn_user", "openvpn_user"),
    ("OPENVPN_PASSWORD", "/run/secrets/openvpn_password", "openvpn_password"),
    ("WIREGUARD_CONF", "/run/secrets/wg0.conf", "wg0.conf"),  # a whole .conf: only ever a file
)
FILE_ONLY = frozenset({"WIREGUARD_CONF"})
SECRETFILE_KEYS = tuple(f"{var}_SECRETFILE" for var, _, _ in SECRETS)
KEY = re.compile(r"^[A-Z][A-Z0-9_]*$")
PATH = re.compile(r"^/[A-Za-z0-9._/-]{1,200}$")
ENV = "gluetun.env"


class Failed(RuntimeError):
    """A plain-words reason to stop (never a value)."""


def _only(keys: tuple[str, ...]) -> str:
    """A docker template that prints KEY=value for these variables and nothing else."""
    for key in keys:
        if not KEY.match(key):
            raise ValueError(key)
    test = " ".join(f'(eq $k "{k}")' for k in keys)
    return ('{{range .Config.Env}}{{$k := index (split . "=") 0}}{{if or ' + test
            + " (false)}}{{println .}}{{end}}{{end}}")


def _one(key: str, what: str) -> str:
    """A docker template that prints ``what`` ({{len .}} or the value's slice) for one variable only."""
    if not KEY.match(key):
        raise ValueError(key)
    return '{{range .Config.Env}}{{if eq (index (split . "=") 0) "' + key + '"}}' + what + "{{end}}{{end}}"


class Docker:
    """The container, read through docker's CLI. Tests pass a fake with these methods."""

    def __init__(self, container: str = CONTAINER) -> None:
        self.container = container

    def _run(self, argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        # A fixed docker argument list, never a shell; only the container's name comes from the command line.
        return subprocess.run(argv, text=True, timeout=60, check=False, **kw)  # type: ignore[call-overload,no-any-return]  # noqa: S603

    def _inspect(self, fmt: str, *, image: bool = False) -> str:
        target = self.image() if image else self.container
        done = self._run(["docker", "image" if image else "container", "inspect", "--format", fmt, target],
                         capture_output=True)
        if done.returncode != 0:
            raise Failed(f"docker couldn't inspect {'its image' if image else self.container}")
        return str(done.stdout)

    def image(self) -> str:
        done = self._run(["docker", "container", "inspect", "--format", "{{.Image}}", self.container],
                         capture_output=True)
        if done.returncode != 0:
            raise Failed(f"there is no container {self.container}")
        return str(done.stdout).strip()

    def running(self) -> bool:
        return self._inspect("{{.State.Running}}").strip() == "true"

    def values(self, keys: tuple[str, ...], *, image: bool = False) -> dict[str, str]:
        """Non-secret variables only (``keys`` never holds a secret's name)."""
        out = {}
        for line in self._inspect(_only(keys), image=image).splitlines():
            key, sep, value = line.partition("=")
            if sep and key in keys:
                out[key] = value
        return out

    def length(self, key: str) -> int:
        """How long the variable's value is (0: unset or empty), never the value."""
        text = self._inspect(_one(key, "{{len .}}")).strip()
        return max(0, int(text) - len(key) - 1) if text.isdigit() else 0

    def stream_value(self, key: str, fd: int) -> None:
        """The variable's value, written by docker straight into ``fd``."""
        done = self._run(["docker", "container", "inspect", "--format", _one(key, "{{slice . " + str(len(key) + 1)
                          + "}}"), self.container], stdout=fd, stderr=subprocess.DEVNULL)
        if done.returncode != 0:
            raise Failed(f"docker couldn't read {key}")

    def has_file(self, path: str) -> bool:
        return self._run(["docker", "exec", self.container, "test", "-s", path],
                         capture_output=True).returncode == 0

    def stream_file(self, path: str, fd: int) -> None:
        """A file inside the container, written by docker straight into ``fd``."""
        done = self._run(["docker", "exec", self.container, "cat", path], stdout=fd, stderr=subprocess.DEVNULL)
        if done.returncode != 0:
            raise Failed(f"docker couldn't read {path} in {self.container}")


def plan(docker: Docker) -> tuple[dict[str, str], list[tuple[str, str, str]]]:
    """(the variables for gluetun.env, [(our file, "value" or "file", the variable or the path)]). Reads names and
    lengths only; no secret is read here."""
    if not docker.running():
        raise Failed(f"{docker.container} isn't running: migrate from the running VPN")
    current = docker.values(PROVIDER_KEYS + SECRETFILE_KEYS)
    defaults = docker.values(PROVIDER_KEYS, image=True)
    env = {k: current[k] for k in PROVIDER_KEYS if k in current and current[k] != defaults.get(k, "")}
    for key in ("VPN_SERVICE_PROVIDER", "VPN_TYPE"):  # always written, so the file says what it is
        value = current.get(key, defaults.get(key, ""))
        if value:
            env[key] = value
    if any(c in v for v in env.values() for c in "\n\r\0"):
        raise Failed("a provider setting has a line break; set it up in Settings → Connectors instead")
    found = []
    for var, default, ours in SECRETS:
        if var not in FILE_ONLY and docker.length(var) > 0:
            found.append((ours, "value", var))
        else:
            path = current.get(f"{var}_SECRETFILE") or default
            if not (PATH.match(path) and ".." not in path and docker.has_file(path)):
                continue
            found.append((ours, "file", path))
        env[f"{var}_SECRETFILE"] = f"{MOUNT}/{ours}"
    if not found:
        raise Failed("found no VPN key or password in the container (inline or as a secret file); nothing written")
    return env, found


def env_text(env: dict[str, str], container: str) -> str:
    for key in env:
        if not KEY.match(key):
            raise Failed("a variable name can't be written")
    return (f"# Migrated by scripts/vpn-migrate.py from {container}\n"
            "# (docs/CONNECTORS.md \"Upgrading: migrate first\").\n"
            "# Settings -> Connectors may replace it. Keys and passwords are the files beside it.\n"
            "CLEARSTREAM_VPN=1\n" + "".join(f"{k}={v}\n" for k, v in env.items()))


def build(docker: Docker, folder: Path) -> list[str]:
    """Write every file into ``folder`` (new, 0700). Returns the file names, gluetun.env last."""
    env, found = plan(docker)
    folder.mkdir(mode=0o700)
    names = []
    for ours, kind, source in found:
        fd = os.open(folder / ours, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            (docker.stream_value if kind == "value" else docker.stream_file)(source, fd)
        finally:
            os.close(fd)
        if (folder / ours).stat().st_size == 0:
            raise Failed(f"{ours} came out empty")
        names.append(ours)
    fd = os.open(folder / ENV, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(env_text(env, docker.container))
    return [*names, ENV]


def same(a: Path, b: Path, names: list[str]) -> list[str]:
    """The names whose files differ between two folders (compared byte by byte, never shown). Not ``filecmp.cmp``: it
    caches by path, size and mtime, so a same-size file rewritten at the same path within the filesystem's mtime
    resolution (a changed key, a second --verify in one process) read as unchanged (CI run 4165)."""
    return [n for n in names if not (b / n).is_file() or (a / n).read_bytes() != (b / n).read_bytes()]


def migrate(docker: Docker, dest: Path, *, verify: bool = False, dry_run: bool = False) -> int:
    if dry_run:
        env, found = plan(docker)
        print(f"would write {dest}/{ENV} with: CLEARSTREAM_VPN " + " ".join(sorted(env)))
        print("and, streamed from the container: " + ", ".join(f"{o} (from its {k})" for o, k, _ in found))
        return 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    work = dest.parent / f".vpn-migrate-{os.getpid()}"
    shutil.rmtree(work, ignore_errors=True)
    try:
        names = build(docker, work)
        there = (dest / ENV).exists()
        if verify:
            differ = same(work, dest, names) if there else names
            print("matches the running gluetun" if not differ else "differs from the running gluetun: "
                  + ", ".join(differ))
            return 0 if not differ else 5
        if there:
            differ = same(work, dest, names)
            if not differ:
                print(f"already migrated: {dest} matches the running gluetun; nothing changed")
                return 0
            print(f"{dest}/{ENV} exists and differs ({', '.join(differ)}); nothing changed. It may be Settings' own "
                  "set-up: move the folder aside only if you mean to migrate again.")
            return 3
        dest.mkdir(mode=0o700, exist_ok=True)
        for folder in (dest, dest.parent, dest.parent.parent):
            with contextlib.suppress(OSError):
                os.chmod(folder, 0o700)
        for name in names:  # gluetun.env last: until it is there, the compose's guard keeps gluetun from starting
            os.replace(work / name, dest / name)
        if os.geteuid() == 0:  # run with sudo: hand the files to the account the app writes as
            uid, gid = int(os.environ.get("PUID", "1000")), int(os.environ.get("PGID", "1000"))
            for path in [dest.parent.parent, dest.parent, dest, *(dest / n for n in names)]:  # secrets/access too
                os.chown(path, uid, gid)
        print(f"migrated {docker.container} into {dest}: {', '.join(names)} (each 0600). No value was printed.")
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--container", default=CONTAINER)
    parser.add_argument("--data-root", default=os.environ.get("DATA_ROOT", "./volumes/data"),
                        help="the compose's DATA_ROOT (default: $DATA_ROOT or ./volumes/data)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify", action="store_true", help="compare the files with the running gluetun")
    mode.add_argument("--dry-run", action="store_true", help="say what would be written (names only)")
    args = parser.parse_args(argv)
    dest = Path(args.data_root).expanduser().resolve() / "secrets" / "access" / "vpn"
    try:
        return migrate(Docker(args.container), dest, verify=args.verify, dry_run=args.dry_run)
    except Failed as exc:
        print(f"vpn-migrate: {exc}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    sys.exit(main())
