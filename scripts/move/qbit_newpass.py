#!/usr/bin/env python3
"""Give the moved qBittorrent a fresh Web UI password in all four places at once, without printing it.

    qbit_newpass.py ENV_FILE ENGINE_FILE QBIT_CONF [APP_FILE]

Production keeps the same password in three or four places (docs/SERVER-MOVE.md, 7.0):

- ENV_FILE: ``CLEARSTREAM_QBIT_PASSWORD=`` in ``PROD_DIR/.env`` (the app signs in with it);
- ENGINE_FILE: the opening engine's secret file (the whole file is the password);
- QBIT_CONF: ``WebUI\\Password_PBKDF2=`` in qBittorrent's ``qBittorrent.conf`` (only the hash);
- APP_FILE: ``VOLS/config/clearstream/qbit-password``, the copy the app's start step keeps (app/volumes_init.py).
  Pass it whenever it exists: left stale, the next start logs "CLEARSTREAM_QBIT_PASSWORD changed ... can't sign in".

Run it on NEW as root, with qBittorrent stopped: it refuses while a qbittorrent-nox process runs, because qBittorrent
rewrites its settings on exit and would put the old hash back. Each file keeps its owner and mode; a missing
ENGINE_FILE is made 0600 with ENV_FILE's owner. The terminal only says which files changed. If it fails partway,
run it again: every run makes one new password and writes it to every file.
Python 3.10 standard library only, so it runs on a bare host.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import sys
from pathlib import Path

ENV_KEY = "CLEARSTREAM_QBIT_PASSWORD="
CONF_KEY = "WebUI\\Password_PBKDF2="


def qbit_hash(password: str) -> str:
    """qBittorrent's PBKDF2 value: PBKDF2-HMAC-SHA512, 100,000 rounds, a 16-byte salt (as app/volumes_init.py)."""
    salt = secrets.token_bytes(16)
    key = hashlib.pbkdf2_hmac("sha512", password.encode(), salt, 100_000)
    return f"@ByteArray({base64.b64encode(salt).decode()}:{base64.b64encode(key).decode()})"


def replace_key(text: str, key: str, value: str, section: str | None = None) -> str:
    """Set ``key`` to ``value``: replace its line, or add it (under ``[section]`` when given)."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith(key):
            lines[i] = key + value
            return "\n".join(lines) + "\n"
    if section is not None:
        head = f"[{section}]"
        if head in lines:
            lines.insert(lines.index(head) + 1, key + value)
        else:
            lines += ["", head, key + value]
    else:
        lines.append(key + value)
    return "\n".join(lines) + "\n"


def write_like(path: Path, text: str, like: Path) -> None:
    """Write ``text`` to ``path`` atomically with ``like``'s owner and mode (0600 at most while being written)."""
    st = like.stat()
    tmp = path.with_name(f".{path.name}.newpass")
    if tmp.exists():
        tmp.unlink()  # our own leftover from a run killed halfway
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.fchown(fd, st.st_uid, st.st_gid)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(text)
    os.chmod(tmp, st.st_mode & 0o777)
    tmp.replace(path)


def qbit_running(proc: Path = Path("/proc")) -> bool:
    """Any qbittorrent-nox process on this host, inside a container or not (root sees them all in /proc)."""
    for comm in proc.glob("[0-9]*/comm"):
        try:
            if comm.read_text().strip() == "qbittorrent-nox":
                return True
        except OSError:
            continue
    return False


def main(argv: list[str]) -> int:
    if len(argv) not in (3, 4):
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    env, engine, conf = (Path(p) for p in argv[:3])
    app = Path(argv[3]) if len(argv) == 4 else None
    for p in (env, conf, *([app] if app else [])):
        if not p.is_file():
            print(json.dumps({"error": f"{p.name} not found; nothing changed"}))
            return 2
    if qbit_running():
        print(json.dumps({"error": "qBittorrent is running; stop it first (it rewrites its settings on exit); "
                                   "nothing changed"}))
        return 2
    password = secrets.token_urlsafe(24)
    write_like(env, replace_key(env.read_text(encoding="utf-8"), ENV_KEY, password), env)
    if engine.exists():
        write_like(engine, password + "\n", engine)
    else:
        write_like(engine, password + "\n", env)
        os.chmod(engine, 0o600)
    write_like(conf, replace_key(conf.read_text(encoding="utf-8"), CONF_KEY, f'"{qbit_hash(password)}"', "Preferences"),
               conf)
    if app:
        write_like(app, password + "\n", app)
    print(json.dumps({"changed": [env.name, engine.name, conf.name, *([app.name] if app else [])]}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
