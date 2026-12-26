"""The Compose ``init`` step: make Clearstream's folders and give them to PUID:PGID before anything else starts.

docker-compose.yml runs it once per ``docker compose up``, as root with only CHOWN, DAC_OVERRIDE and FOWNER, no network
and a read-only root, with the four volume roots mounted under ``/volumes``. The stranger walkthrough of 2026-12-04
(day 31) failed three times in its first minutes without it: a missing ``secrets/access/vpn`` folder, then a
``config/clearstream`` that Docker had made as root, so the app (PUID) crash-looped on ``bootstrap-token``.

**It never takes over your files.** A folder changes owner only when it holds no files (``.gitkeep`` aside): what
Docker makes for a missing bind mount, or what this step just made. A root-owned folder that does hold files is left
alone with a warning saying the one command that fixes it. Private folders (the app's config, the connectors'
secrets) are then made 0700 once they are PUID's. ``scripts/init-volumes.sh`` does the same from the host by hand.

**qBittorrent's password (day 32).** qBittorrent 5 starts with a temporary password that changes at every start, and
its web page lives inside gluetun, out of a browser's reach, so a stranger had no way to give the app a working one.
Now this step keeps the password in ``config/clearstream/qbit-password`` (0600, PUID's; the app reads it through
``CLEARSTREAM_QBIT_PASSWORD_FILE``): ``CLEARSTREAM_QBIT_PASSWORD`` from .env when set, else the one already there,
else a new random one. A qBittorrent with no settings file yet gets that password's hash in the settings file the
image would have written. An existing qBittorrent's settings are never changed.

**Junk files (2026-12-15, owner-approved).** That new settings file also turns on qBittorrent's "excluded file names"
with ``JUNK_FILE_NAMES`` (``*.exe``, ``*.scr``, ``*.bat``, ``*.lnk``, ``*.msi``), so a torrent's Windows programs and
shortcuts are never downloaded: a film never needs them and they are a classic malware carrier. An existing
qBittorrent is changed only on purpose, through its API: ``python -m app.cli qbit-exclude-junk`` (keeps every entry
already there, adds the missing ones, writes nothing when all are present). docs/SECURITY.md "Junk files".
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import sys
from pathlib import Path

ROOT = Path("/volumes")
# Each folder relative to ROOT, and whether it is private (0700). The roots come first, so a folder's parent is
# settled before the folder.
FOLDERS: tuple[tuple[str, bool], ...] = (
    ("config", False),
    ("data", False),
    ("cache", False),
    ("downloads", False),
    ("config/clearstream", True),
    ("config/qbittorrent", False),
    ("config/flaresolverr", False),
    ("config/jellyfin", False),
    ("config/tailscale", True),
    ("cache/clearstream", False),
    ("cache/jellyfin", False),
    # The connectors' secrets (docs/CONNECTORS.md "The files"): the app writes them, gluetun and the sidecars read.
    # Day 32 (docs/FREE-FILMS.md): where the public-domain films fetched from the Internet Archive are kept.
    ("data/free-films", False),
    ("data/secrets", True),
    ("data/secrets/access", True),
    ("data/secrets/access/vpn", True),
    ("data/secrets/access/vpn-candidate", True),
    ("data/secrets/access/cloudflare", True),
    ("data/secrets/access/tailscale", True),
)
# Where each root lives on the host, for the warning's command (the .env names).
HOST_NAMES = {"config": "CONFIG_ROOT", "data": "DATA_ROOT", "cache": "CACHE_ROOT", "downloads": "DOWNLOADS_ROOT"}
PLACEHOLDERS = {".gitkeep"}
# No service writes these roots themselves (only folders inside them), so a root-owned one needs no warning.
QUIET = {"config", "cache"}


def holds_files(path: Path) -> bool:
    """Whether anything but folders and ``.gitkeep`` lies below ``path``. Stops at the first one, so a big library
    costs one directory read."""
    stack = [path]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif entry.name not in PLACEHOLDERS:
                        return True
        except OSError:
            return True  # unreadable: treat as someone's files
    return False


def host_path(rel: str) -> str:
    """``config/clearstream`` -> ``${CONFIG_ROOT}/clearstream``: the folder as the person's .env names it."""
    top = rel.split("/", 1)[0]
    return f"${{{HOST_NAMES[top]}}}" + rel[len(top):]


def settle(root: Path, uid: int, gid: int) -> list[str]:
    """Make every folder, hand the empty ones to uid:gid and close the private ones. Returns the warnings.

    #409 review S1: a folder the step can't make or change (NFS with root_squash, a CIFS share) is a warning, never a
    failure. The app starts either way, and says itself if it can't write somewhere."""
    warnings: list[str] = []
    for rel, private in FOLDERS:
        top = rel.split("/", 1)[0]
        if not (root / top).is_dir():
            continue  # that root isn't mounted (a caller that mounts only some)
        try:
            note = _settle_one(root / rel, rel, private, uid, gid)
        except OSError as exc:
            note = (f"couldn't make or change {host_path(rel)} ({exc.strerror or type(exc).__name__}); if Static "
                    f"can't write there, run on the server: sudo mkdir -p {host_path(rel)} && "
                    f"sudo chown {uid}:{gid} {host_path(rel)}")
        if note:
            warnings.append(note)
    return warnings


def _settle_one(path: Path, rel: str, private: bool, uid: int, gid: int) -> str | None:
    """One folder: made, handed over when empty, closed when private. A warning, or None."""
    if not path.is_dir():
        if path.exists():
            return f"{rel} is a file, not a folder: Static can't use it"
        path.mkdir()
    st = path.stat()
    if (st.st_uid, st.st_gid) != (uid, gid):
        if not holds_files(path):
            os.chown(path, uid, gid)
        elif st.st_uid != uid:
            if rel in QUIET:
                return None
            return (f"{rel} belongs to user {st.st_uid} and holds files, so it was left alone. If Static "
                    f"can't write there, run on the server: sudo chown -R {uid}:{gid} {host_path(rel)}")
    if private and path.stat().st_uid == uid:
        path.chmod(0o700)
    return None


QBIT_PASSWORD = "config/clearstream/qbit-password"  # noqa: S105 - a path
QBIT_CONF = "config/qbittorrent/qBittorrent/config/qBittorrent.conf"
JUNK_FILE_NAMES: tuple[str, ...] = ("*.exe", "*.scr", "*.bat", "*.lnk", "*.msi")


def merge_excluded_names(existing: str, extra: tuple[str, ...] = JUNK_FILE_NAMES) -> str:
    """qBittorrent's excluded-file-name list (one pattern per line, as its API's ``excluded_file_names``) with
    ``extra`` added: every existing entry kept in order, an extra one added only when no entry matches it already
    (case-insensitively, as Windows names are)."""
    kept = [line.strip() for line in existing.replace("\r", "").split("\n") if line.strip()]
    have = {line.casefold() for line in kept}
    return "\n".join(kept + [name for name in extra if name.casefold() not in have])


def qbit_hash(password: str, salt: bytes | None = None) -> str:
    """qBittorrent's ``WebUI\\Password_PBKDF2`` value: PBKDF2-HMAC-SHA512, 100,000 rounds, a 16-byte salt."""
    salt = salt if salt is not None else secrets.token_bytes(16)
    key = hashlib.pbkdf2_hmac("sha512", password.encode(), salt, 100_000)
    return f"@ByteArray({base64.b64encode(salt).decode()}:{base64.b64encode(key).decode()})"


def qbit_password(root: Path, uid: int, gid: int, chosen: str, username: str = "admin",
                  save: str = "/downloads") -> str | None:
    """Keep the app's qBittorrent password file and seed a new qBittorrent with it. Returns a warning or None."""
    if not (root / "config" / "clearstream").is_dir() or not (root / "config" / "qbittorrent").is_dir():
        return None
    path, conf, chosen = root / QBIT_PASSWORD, root / QBIT_CONF, chosen.strip()
    old = path.read_text(encoding="utf-8").strip() if path.is_file() else ""
    if conf.exists() and not chosen and not old:
        # #409 review S3: a qBittorrent from before this step has a password of its own. A new random one here would
        # be one it doesn't know, so none is written: the app keeps CLEARSTREAM_QBIT_PASSWORD, as before.
        return ("qBittorrent already has settings of its own, so no password was made for it. Put its password in .env "
                "as CLEARSTREAM_QBIT_PASSWORD (then docker compose up -d) if downloads say they can't sign in")
    password = chosen or old or secrets.token_urlsafe(24)
    if password != old:
        tmp = path.with_name(".qbit-password.tmp")
        tmp.unlink(missing_ok=True)  # a run killed halfway
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # never readable by others, not even briefly
        os.fchown(fd, uid, gid)  # by the open file, never a path someone could swap (re-check N4)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(password + "\n")
        tmp.replace(path)
    if conf.exists():
        if chosen and old and chosen != old:
            return ("CLEARSTREAM_QBIT_PASSWORD changed, but qBittorrent already has its own settings, which are left "
                    "alone: set the same password in qBittorrent, or the app can't sign in to it")
        return None
    # What the image's entrypoint writes when there is no settings file, plus the app's user name and password.
    name = username.strip() if username.strip() and not set(username) & set("\r\n\\") else "admin"
    save = save.strip().rstrip("/")
    if not save.startswith("/") or set(save) & set("\r\n\\"):
        save = "/downloads"
    for folder in (conf.parent.parent, conf.parent):
        folder.mkdir(exist_ok=True)
        os.chown(folder, uid, gid)
    conf.write_text("[BitTorrent]\nExcludedFileNamesEnabled=true\n"
                    f"Session\\DefaultSavePath={save}\n"
                    f"Session\\ExcludedFileNames={', '.join(JUNK_FILE_NAMES)}\nSession\\Port=6881\n"
                    f"Session\\TempPath={save}/temp\n\n[Preferences]\nWebUI\\Username={name}\n"
                    f"WebUI\\Password_PBKDF2=\"{qbit_hash(password)}\"\n", encoding="utf-8")
    conf.chmod(0o600)
    os.chown(conf, uid, gid)
    return None


def main() -> int:
    try:
        uid, gid = int(os.environ.get("PUID", "1000")), int(os.environ.get("PGID", "1000"))
    except ValueError:
        print("clearstream init: PUID and PGID must be numbers (see .env)", file=sys.stderr)
        return 2
    warnings = settle(ROOT, uid, gid)
    try:
        note = qbit_password(ROOT, uid, gid, os.environ.get("CLEARSTREAM_QBIT_PASSWORD", ""),
                             os.environ.get("CLEARSTREAM_QBIT_USERNAME", "admin"),
                             os.environ.get("CLEARSTREAM_QBIT_SAVE_PATH", "/downloads"))
    except OSError as exc:  # #409 review S1: never the reason the app doesn't start
        why = exc.strerror or type(exc).__name__
        note = f"couldn't write qBittorrent's password ({why}); downloads may not sign in to it"
    for line in [*warnings, *([note] if note else [])]:
        print(f"clearstream init: {line}", file=sys.stderr)
    print(f"clearstream init: folders ready for user {uid}:{gid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
