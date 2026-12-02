"""Admin CLI.

    python -m app.cli hash-password            # prompt for a password, print an scrypt hash
    python -m app.cli healthcheck              # exit 0 if /healthz answers (used by Docker)
    python -m app.cli validate-sources [FILE]  # validate source configs; exit 1 if any are rejected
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


def main(argv: list[str]) -> int:
    if argv[:1] == ["validate-sources"]:
        return _validate_sources(argv[1:])
    commands = {"hash-password": _hash_password, "healthcheck": _healthcheck}
    if len(argv) != 1 or argv[0] not in commands:
        print(__doc__, file=sys.stderr)
        return 2
    return commands[argv[0]]()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
