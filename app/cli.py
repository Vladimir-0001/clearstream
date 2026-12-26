"""Admin CLI.

    python -m app.cli hash-password            # prompt for a password, print an scrypt hash
    python -m app.cli healthcheck              # exit 0 if /healthz answers (used by Docker)
    python -m app.cli validate-sources [FILE]  # validate source configs; exit 1 if any are rejected
    python -m app.cli qbit-exclude-junk        # make qBittorrent skip *.exe/*.scr/*.bat/*.lnk/*.msi (keeps its list)
    python -m app.cli setup-link               # print the key of a new set-up link (install.sh uses it); 1 = no need
"""

from __future__ import annotations

import getpass
import json
import os
import sys
import urllib.request
from pathlib import Path

from app.security import MIN_PASSWORD_LENGTH, hash_password


def _hash_password() -> int:
    password = os.environ.get("CLEARSTREAM_NEW_PASSWORD") or getpass.getpass("New admin password: ")
    if len(password) < MIN_PASSWORD_LENGTH:
        print(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.", file=sys.stderr)
        return 1
    if "CLEARSTREAM_NEW_PASSWORD" not in os.environ and getpass.getpass("Repeat: ") != password:
        print("Passwords do not match.", file=sys.stderr)
        return 1
    print(hash_password(password))
    return 0


def _healthcheck() -> int:
    port = os.environ.get("PORT", "8000")
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=4) as resp:
            return 0 if resp.status == 200 else 1
    except OSError:
        return 1


def _validate_sources(files: list[str]) -> int:
    from app.config import Settings
    from app.providers import source_files
    from app.providers.declarative import load_sources
    from app.providers.linux_distros import LinuxDistroProvider

    settings = Settings()
    paths = [Path(f) for f in files] if files else source_files(settings)
    missing = [str(p) for p in paths if files and not p.is_file()]
    _, report = load_sources(paths, settings.providers_enabled, {LinuxDistroProvider.id})
    out: dict[str, object] = {
        "files": [str(p) for p in paths],
        "allowlist": settings.providers_enabled,
        **report.model_dump(),
    }
    if missing:
        out["missing_files"] = missing
    print(json.dumps(out, indent=2))
    return 1 if report.rejected or missing else 0


async def exclude_junk(client) -> dict[str, object]:
    """Merge ``JUNK_FILE_NAMES`` into qBittorrent's excluded file names and turn the list on, keeping every entry
    already there. Writes only when something is missing, so a second run changes nothing (docs/SECURITY.md
    "Junk files")."""
    from app.volumes_init import JUNK_FILE_NAMES, merge_excluded_names

    prefs = await client.preferences()
    before = str(prefs.get("excluded_file_names") or "")
    names = merge_excluded_names(before)
    changes: dict[str, object] = {}
    if names != "\n".join(line.strip() for line in before.replace("\r", "").split("\n") if line.strip()):
        changes["excluded_file_names"] = names
    if prefs.get("excluded_file_names_enabled") is not True:
        changes["excluded_file_names_enabled"] = True
    if changes:
        await client.set_preferences(changes)
    return {"changed": sorted(changes), "excluded_file_names": names.split("\n"), "junk": list(JUNK_FILE_NAMES)}


def _qbit_exclude_junk() -> int:
    import asyncio

    from app.config import Settings
    from app.qbit import QbitClient

    settings = Settings()
    client = QbitClient(settings.qbit_url, settings.qbit_username, settings.qbit_password.get_secret_value(),
                        timeout=settings.qbit_timeout_seconds, readonly=settings.qbit_readonly)

    async def run() -> dict[str, object]:
        try:
            return await exclude_junk(client)
        finally:
            await client.aclose()

    try:
        print(json.dumps(asyncio.run(run()), indent=2))
    except Exception as exc:  # noqa: BLE001 - one line for the person running it, never a traceback with settings
        print(f"qBittorrent could not be changed: {type(exc).__name__}: {str(exc)[:200]}", file=sys.stderr)
        return 1
    return 0


def _setup_link() -> int:
    from app.config import Settings
    from app.security import make_setup_link

    key = make_setup_link(Settings())
    if key is None:
        print("Static is already set up.", file=sys.stderr)
        return 1
    print(key)
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["validate-sources"]:
        return _validate_sources(argv[1:])
    commands = {"hash-password": _hash_password, "healthcheck": _healthcheck, "qbit-exclude-junk": _qbit_exclude_junk,
                "setup-link": _setup_link}
    if len(argv) != 1 or argv[0] not in commands:
        print(__doc__, file=sys.stderr)
        return 2
    return commands[argv[0]]()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
