#!/usr/bin/env python3
"""A safe update for a stranger's install: health and smoke checked, rolled back by itself (day 31).

docs/OPERATIONS.md "Updating safely" is the person's guide; docs/SECURITY.md "Day 31: the update actions" is the
helper's allowlist entry, with the lead's conditions (2026-12-04). Before this, a stranger updated with
``docker compose up -d --build`` and had no way back but finding an untagged image by hand (HEADLESS.md, item 16).

    safe-update.py check  [--json]          is there a newer version? (git fetch, or an image pull; restarts nothing)
    safe-update.py update [--yes] [--json]  update the app container, check it, roll back by itself on a failure
    safe-update.py undo   [--yes] [--json]  go back to the version before the last update (checked the same way)
    safe-update.py status [--json]          the last check and the last update's outcome
    common: [--compose FILE] [--project-dir DIR] [--state DIR]

An update, in order; every stage has a timeout (``TIMEOUTS``), and a stage that hangs is killed and said:

1. **Refuse, changing nothing,** when the app container doesn't exist, the checkout has local changes to tracked files,
   isn't on a branch with an upstream, or has commits of its own (it must fast-forward), or when the Docker disk has
   less free than the disk guard's floor (``CLEARSTREAM_MIN_FREE_BYTES``, 5 GB) plus the running image's size.
2. **Tag the running image** ``<repo>:rollback-<UTC>-<rev>``.
3. **Get the new version:** ``git merge --ff-only`` then ``docker compose build app`` when the Compose file builds the
   app (the README's install), else ``docker compose pull app``. A failed build or pull puts the checkout and the
   image tag back and never touches the running app.
4. **Snapshot the database** (SQLite's online backup, a 0600 file beside it: ``clearstream.sqlite3.before-update-*``;
   verify the closed file before publishing it or pruning older copies).
5. **Recreate only the app:** ``docker compose up -d --no-deps --no-build app``. No argv here ever names gluetun,
   qBittorrent or Bitmagnet (``FORBIDDEN``; the tests pin it).
6. **Check it:** healthy within ``HEALTH_WAIT``; then for ``SMOKE_WINDOW`` (the first minute) the app answers
   ``/healthz``, the sign-in page loads, ``/api/auth/session`` answers, the library count hasn't dropped, and the new
   container's log has no ``Traceback``.
7. **On any failure, roll back by itself:** stop the new app, point the image tag (and the checkout) back, restore the
   snapshot **only if the new version changed the database's schema** (then say plainly that changes made since the
   snapshot were lost), start the old version and check it the same way. Say so in plain words.
8. **Keep** ``KEEP`` (2) rollback tags: ``prune-images.py --rollbacks 2``.

Undo is the same switch towards the newest rollback tag: the running version is tagged first, so a failed undo goes
back to it by itself, and an undo can itself be undone.

The library count may grow during the check (a download finishing) but never drop: a drop is a failure. One run at a
time (a lock in the state folder). Python 3.10 standard library only: it runs on the host's own python3, as the
helper does. It reads the Compose file's resolved config privately (it holds secrets) and never prints it.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
KEEP = 2  # rollback tags and database snapshots kept (snapshots: all of them under the legal hold)

# Legal hold (docs/SECURITY.md "Legal hold mode"): on the host the hold is on while this marker file exists (or
# CLEARSTREAM_LEGAL_HOLD is set, as in the app). Lifting it renames the marker; nothing is deleted to lift it.
LEGAL_HOLD_MARKER = Path(os.environ.get("CLEARSTREAM_LEGAL_HOLD_MARKER",
                                        Path.home() / ".local/state/clearstream/legal-hold/ACTIVE"))


def legal_hold() -> bool:
    if os.environ.get("CLEARSTREAM_LEGAL_HOLD", "").strip().lower() in {"1", "true", "yes", "on", "y", "t"}:
        return True
    return LEGAL_HOLD_MARKER.is_file()
HEALTH_WAIT = 180.0  # seconds for the new container's healthcheck to say healthy
SMOKE_WINDOW = 60.0  # seconds after it started that its log must stay free of tracebacks ("the first minute")
POLL = 3.0
FLOOR = 5 * 1024**3  # the disk guard's default min_free_bytes (app/config.py), when the install doesn't set one
DATA_MARGIN = 256 * 1024**2  # the data disk keeps this much besides a snapshot of the database
TIMEOUTS = {"git": 60, "fetch": 120, "build": 1800, "pull": 900, "up": 300, "init": 120, "stop": 90, "exec": 60,
            "snapshot": 60, "restore": 300, "docker": 30, "logs": 30, "prune": 300}
ROLLBACK = "rollback-"
SNAPSHOT = "clearstream.sqlite3.before-update-"
STAMP = "%Y%m%dT%H%M%SZ"
_NO_DIGEST = object()  # Only an absent field denotes a pre-checksum update.
FORBIDDEN = ("gluetun", "qbittorrent", "bitmagnet")  # never in an argv this script runs
TAG_RE = re.compile(r"rollback-\d{8}T\d{6}Z-[0-9a-f]{7,12}")
SNAPSHOT_RE = re.compile(r"clearstream\.sqlite3\.before-update-\d{8}T\d{6}Z")

# The schema's fingerprint: the same text in every script below, so "changed" means the same thing everywhere.
_SCHEMA = r"""
import hashlib, json, os, sqlite3, sys, time
from pathlib import Path
DATA = os.environ.get("CLEARSTREAM_DATA_DIR", "/data")
DB = os.path.join(DATA, "clearstream.sqlite3")
def fingerprint(db):
    rows = db.execute("SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type, name")
    return hashlib.sha256(json.dumps(rows.fetchall()).encode()).hexdigest()[:16]
def readonly(path):
    return sqlite3.connect(Path(path).absolute().as_uri() + "?mode=ro", uri=True, timeout=5)
def schema(path):
    db = readonly(path)
    try:
        return fingerprint(db)
    finally:
        db.close()
"""
# In the running app container (docker exec): the smoke check's answers and the library count, read only.
PROBE = _SCHEMA + r"""
import urllib.request, urllib.error
out = {}
def get(path):
    try:
        with urllib.request.urlopen("http://127.0.0.1:" + os.environ.get("PORT", "8000") + path, timeout=5) as r:
            return r.status, r.read(400000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception:
        return 0, ""
out["healthz"] = get("/healthz")[0]
status, body = get("/")
out["signin"] = status == 200 and 'id="login-form"' in body
out["session"] = get("/api/auth/session")[0]
try:
    db = readonly(DB)
    db.execute("PRAGMA query_only = 1")
    out["library"] = db.execute("SELECT COUNT(*) FROM media").fetchone()[0]
    # how many accounts' players saved a place in the last minute: a count, never who or what (the helper's own)
    out["watching"] = db.execute("SELECT COUNT(DISTINCT username) FROM user_playback WHERE updated_at > ?",
                                 (time.time() - 60,)).fetchone()[0]
    db.close()
    out["schema"] = schema(DB)
    out["db_bytes"] = os.path.getsize(DB)
except Exception as exc:
    out["db_error"] = type(exc).__name__
print(json.dumps(out))
"""  # noqa: S608 - a fixed script: no value from outside reaches its SQL
# Bound the work in the container too. Killing a timed-out Docker client need not stop its Python.
_COPY_CHECKS = r"""
from contextlib import closing, contextmanager
import re, stat, tempfile
name = sys.argv[1]
if not re.fullmatch(r"clearstream\.sqlite3\.before-update-\d{8}T\d{6}Z", name):
    sys.exit("Invalid rollback name")
snap = os.path.join(DATA, name)
def check_time(*args):
    if time.monotonic() >= deadline:
        raise TimeoutError
def connect(path, mode):
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise ValueError
    db = sqlite3.connect(Path(path).absolute().as_uri() + "?mode=" + mode, uri=True, timeout=5)
    db.set_progress_handler(lambda: time.monotonic() >= deadline, 10000)
    return db
def evidence(db):
    # Common to older installs too. An empty library is fine, an empty SQLite schema isn't.
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"media", "user_playback"} <= tables:
        raise ValueError
    db.execute("SELECT id FROM media LIMIT 1").fetchone()
    db.execute("SELECT username, media_id, updated_at FROM user_playback LIMIT 1").fetchone()
    users = db.execute("SELECT count(*) FROM users").fetchone()[0] if "users" in tables else None
    size = db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0]
    return (fingerprint(db), size, db.execute("SELECT count(*) FROM media").fetchone()[0],
            db.execute("SELECT count(*) FROM user_playback").fetchone()[0], users)
def standalone(path):
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode) or any(os.path.lexists(path + suffix) for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError
    return st
def read_copy(path, output=None):
    # A bare WAL-format main file can pass integrity_check with committed frames missing.
    # Only the live online backup may consume WAL. Standalone files must use rollback journals.
    start = standalone(path)
    if output is not None:
        space = os.statvfs(DATA)
        if space.f_bavail * space.f_frsize < start.st_size + DATA_MARGIN:
            raise OSError("insufficient space for the private restore copy")
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        if f.read(20)[18:20] != b"\x01\x01":
            raise ValueError
        f.seek(0)
        while block := f.read(1024 * 1024):
            check_time()
            if f.tell() > start.st_size:
                raise ValueError
            digest.update(block)
            if output is not None:
                output.write(block)
    end = standalone(path)
    if not os.path.samestat(start, end) or start.st_ctime_ns != end.st_ctime_ns:
        raise ValueError
    check_time()
    return digest.hexdigest()
@contextmanager
def verified(path):
    start = standalone(path)
    with closing(connect(path, "ro&immutable=1")) as db:
        info = evidence(db)
        if not info[1] or start.st_size != info[1]:
            raise ValueError
        if db.execute("PRAGMA integrity_check(1)").fetchall() != [("ok",)]:
            raise ValueError
        digest = read_copy(path)
        end = standalone(path)
        if not os.path.samestat(start, end) or start.st_ctime_ns != end.st_ctime_ns:
            raise ValueError
        yield db, info, digest
"""
_COPY = _SCHEMA + _COPY_CHECKS + f"DATA_MARGIN = {DATA_MARGIN}\n"
# Pin one read transaction including committed WAL frames. Close the writer before checking the file alone.
SNAPSHOT_SCRIPT = _COPY + r"""
deadline = time.monotonic() + 50
if sys.argv[2] != "rotate":
    with tempfile.TemporaryDirectory(dir=DATA, suffix=".part") as scratch:
        part = os.path.join(scratch, "copy.part")
        os.close(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        with closing(connect(DB, "ro")) as src, closing(connect(part, "rw")) as dst:
            src.execute("BEGIN")
            expected = evidence(src)
            if sys.argv[2] == "publish" and len(sys.argv) > 3 and expected[0] != sys.argv[3]:
                raise ValueError
            # The host's earlier size check missed pages that are still only in the WAL.
            space = os.statvfs(DATA)
            if space.f_bavail * space.f_frsize < expected[1] + DATA_MARGIN:
                raise OSError("insufficient space for the rollback copy")
            src.backup(dst, pages=256, progress=check_time)
            if dst.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise ValueError
        with open(part, "rb") as f:
            os.fsync(f.fileno())
        with verified(part) as (_, info, digest):
            if info != expected:
                raise ValueError
        check_time()
        os.link(part, snap)  # atomic, no replacement even on a clock collision or under legal hold
        directory = os.open(DATA, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    # Check the final name after syncing the directory and dropping the staging link.
    if read_copy(snap) != digest:
        raise ValueError
    print(json.dumps({"snapshot": name, "schema": info[0], "bytes": info[1], "sha256": digest}))
    sys.exit(0)
# Only the host can authorize rotation, after accepting the published receipt. A lost reply leaves extra copies.
digest, keep, needed = sys.argv[3], int(sys.argv[4]), set(sys.argv[5:])
if read_copy(snap) != digest:
    raise ValueError
# Keep our own generation even after a clock correction. Hold (keep 0) bypasses all deletion.
if keep > 1:
    needed.add(name)
    keep -= 1
shape = re.compile(r"clearstream\.sqlite3\.before-update-\d{8}T\d{6}Z")
olds = sorted(f for f in os.listdir(DATA) if shape.fullmatch(f) and f not in needed)
for old in olds[:-keep] if keep > 0 else []:
    for f in (old, old + "-wal", old + "-shm", old + "-journal"):
        if os.path.exists(os.path.join(DATA, f)):
            os.remove(os.path.join(DATA, f))
print(json.dumps({"rotated": True}))
"""
# App stopped. Never back up directly from a mutable public name, even via SQLite immutable=1.
RESTORE_SCRIPT = _COPY + r"""
deadline = time.monotonic() + 280
with tempfile.TemporaryDirectory(dir=DATA, suffix=".part") as scratch:
    private = os.path.join(scratch, "restore.part")
    with os.fdopen(os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        copied = read_copy(snap, f)
    with verified(private) as (src, info, digest):
        if copied != digest or (len(sys.argv) > 2 and sys.argv[2] != digest):
            raise ValueError
        # The open immutable handle owns these bytes through backup, including uncached pages.
        os.unlink(private)
        now = schema(DB)
        if now == info[0]:
            print(json.dumps({"restored": False, "schema": now}))
            sys.exit(0)
        check_time()
        with closing(connect(DB, "rw")) as dst:
            src.backup(dst, pages=256, progress=check_time)
            dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            if evidence(dst) != info:
                raise ValueError
print(json.dumps({"restored": True, "schema": info[0]}))
"""


def valid_digest(value: object) -> bool:
    return value is _NO_DIGEST or (isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None)


class Refused(Exception):
    """Nothing was changed: the words say why and what to do."""


class Failed(Exception):
    """A stage failed after something changed: the caller rolls back."""


def say(text: str) -> None:
    print(text, flush=True)


class Runner:
    """Every command this script runs, each with a timeout (a hung one is killed with its whole process group)."""

    def run(self, argv: list[str], timeout: float) -> tuple[int, str]:
        bad = [w for w in argv for f in FORBIDDEN if f in w.lower()]
        if bad:  # a fixed rule, not a hope: the VPN stack is never named, whatever a Compose file says
            raise SystemExit(f"safe-update: refusing to run a command naming {bad[0]!r}")
        try:
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,  # noqa: S603
                                    start_new_session=True)
        except OSError as exc:
            return 127, f"{argv[0]}: {exc.strerror}"
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate()
            return 124, f"timed out after {int(timeout)} s and was stopped"
        return proc.returncode, out or ""

    def free(self, path: str) -> int | None:
        try:
            return shutil.disk_usage(path).free
        except OSError:
            return None

    def clock(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def interactive(self) -> bool:
        return sys.stdin.isatty()

    def ask(self, question: str) -> bool:
        return input(question).strip().lower() in ("y", "yes")


def errors_in(log: str) -> set[str]:
    """Each traceback in an app log as its kind: "logger: msg" for the app's JSON lines (the traceback in ``exc``),
    "ExceptionType" for a plain multi-line one (uvicorn's own). Values that vary (ids, times) never enter a kind."""
    kinds: set[str] = set()
    lines = log.splitlines()
    for i, line in enumerate(lines):
        if "Traceback (most recent call last)" not in line:
            continue
        if line.lstrip().startswith("{"):
            try:
                entry = json.loads(line)
            except ValueError:
                entry = None
            if isinstance(entry, dict):
                kinds.add(f"{entry.get('logger', '?')}: {str(entry.get('msg', '?'))[:80]}")
                continue
        last = next((ln for ln in lines[i + 1:] if ln and not ln[0].isspace()), "")
        kinds.add(last.split(":", 1)[0][:80] or "Traceback")
    return kinds


def _gb(n: int) -> str:
    return f"{n / 1024**3:.1f} GB"


def _repo_of(image: str) -> str:
    """``clearstream-nas:tag`` -> ``clearstream-nas`` (a registry port's colon is not a tag's)."""
    name = image.split("@", 1)[0]
    head, _, tail = name.rpartition(":")
    return head if head and "/" not in tail else name


class Install:
    def __init__(self, compose: Path | list[Path], project_dir: Path, state: Path,
                 runner: Runner | None = None) -> None:
        # #404 review S6: every Compose file of the install, in order (the first one's folder is the checkout)
        self.compose_files = list(compose) if isinstance(compose, list) else [compose]
        self.compose_file, self.project_dir, self.state = self.compose_files[0], project_dir, state
        self.runner = runner or Runner()
        self.stages: list[dict[str, Any]] = []
        self._app: dict[str, Any] | None = None
        self._services: dict[str, Any] = {}

    # ----- commands
    def run(self, argv: list[str], stage: str, *, check: bool = True) -> str:
        started = self.runner.clock()
        rc, out = self.runner.run(argv, TIMEOUTS.get(stage, 60))
        self.stages.append({"stage": stage, "ok": rc == 0, "seconds": round(self.runner.clock() - started, 1)})
        if check and rc != 0:
            if stage in {"snapshot", "restore"}:
                # Docker and SQLite errors can include paths, SQL and row values.
                reason = "timed out" if rc == 124 else f"failed (exit {rc})"
                raise Failed(f"database {stage} {reason}. Keep the existing copies and check disk space, "
                             "permissions and database integrity before retrying")
            if argv[0] == "docker" and "permission denied" in out and "docker.sock" in out.replace("Docker", "docker"):
                raise Failed("this user may not use Docker. Either allow it once: "
                             "sudo usermod -aG docker \"$USER\", then sign out and in again "
                             "(members of that group are as powerful as root). "
                             "Or run the same command again with sudo in front of it")
            raise Failed(f"{stage} {out.strip().splitlines()[-1][:200] if out.strip() else f'failed (exit {rc})'}"
                         if rc == 124 else f"{stage} failed (exit {rc}): {out.strip()[-200:]}")
        return out

    def dc(self, *args: str) -> list[str]:
        files = [w for f in self.compose_files for w in ("-f", str(f))]
        return ["docker", "compose", "--project-directory", str(self.project_dir), *files, *args]

    def git(self, *args: str) -> list[str]:
        return ["git", "-C", str(self.repo), *args]

    # ----- what the install is
    def app(self) -> dict[str, Any]:
        """The Compose file's app service, resolved (privately: it holds the .env's secrets)."""
        if self._app is None:
            out = self.run(self.dc("config", "--format", "json"), "docker")
            try:
                self._services = json.loads(out)["services"]
                self._app = self._services["app"]
            except (ValueError, KeyError, TypeError):
                raise Refused("The Compose file has no app service; pass --compose with Static's.") from None
            if not self._app.get("image"):
                raise Refused("The Compose file's app has no image name, so there is nothing to tag or go back to.")
        return self._app

    @property
    def image(self) -> str:
        return str(self.app()["image"])

    @property
    def builds(self) -> bool:
        return bool(self.app().get("build"))

    @property
    def repo(self) -> Path:
        return self.compose_file.resolve().parent

    def container(self) -> str | None:
        out = self.run(self.dc("ps", "-a", "-q", "app"), "docker")
        ids = out.split()
        return ids[0] if ids else None

    def inspect(self, ref: str, kind: str = "container") -> dict[str, Any] | None:
        rc, out = self.runner.run(["docker", kind, "inspect", ref], TIMEOUTS["docker"])
        if rc != 0:
            return None
        try:
            return json.loads(out)[0]  # type: ignore[no-any-return]
        except (ValueError, IndexError):
            return None

    def image_id(self, ref: str) -> str | None:
        info = self.inspect(ref, "image")
        return str(info["Id"]) if info else None

    def probe(self, cid: str) -> dict[str, Any] | None:
        rc, out = self.runner.run(["docker", "exec", cid, "python", "-c", PROBE], TIMEOUTS["exec"])
        try:
            return json.loads(out.strip().splitlines()[-1]) if rc == 0 else None  # type: ignore[no-any-return]
        except (ValueError, IndexError):
            return None

    def floor(self) -> int:
        """The disk guard's floor, as the install sets it (its environment, else its .env), else 5 GB."""
        raw = os.environ.get("CLEARSTREAM_MIN_FREE_BYTES") or (self.app().get("environment") or {}).get(
            "CLEARSTREAM_MIN_FREE_BYTES")
        if not raw:
            with contextlib.suppress(OSError):
                for line in (self.project_dir / ".env").read_text().splitlines():
                    if line.strip().startswith("CLEARSTREAM_MIN_FREE_BYTES="):
                        raw = line.split("=", 1)[1].strip().strip("'\"")
        try:
            return max(0, int(str(raw))) if raw else FLOOR
        except ValueError:
            return FLOOR

    def data_dir(self, info: dict[str, Any]) -> str | None:
        for m in info.get("Mounts") or []:
            if m.get("Destination") == "/data":
                return str(m.get("Source") or "") or None
        return None

    # ----- the checkout
    def git_out(self, *args: str, stage: str = "git") -> str:
        return self.run(self.git(*args), stage).strip()

    def checkout(self, fetch: bool = True) -> dict[str, Any]:
        """Where the checkout stands against its upstream. Refused (nothing changed) unless it can fast-forward."""
        rc, branch = self.runner.run(self.git("symbolic-ref", "-q", "--short", "HEAD"), TIMEOUTS["git"])
        if rc != 0:
            raise Refused("The checkout isn't on a branch (a detached HEAD), so it can't fast-forward. Check out your "
                          "branch (git switch main) and try again. Nothing was changed.")
        rc, upstream = self.runner.run(self.git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"),
                                       TIMEOUTS["git"])
        if rc != 0:
            raise Refused(f"The branch {branch.strip()} has no upstream to update from (git branch --set-upstream-to)."
                          " Nothing was changed.")
        dirty = self.git_out("status", "--porcelain", "--untracked-files=no")
        if dirty:
            raise Refused(f"The checkout has local changes to {len(dirty.splitlines())} tracked file(s) (git status). "
                          "Commit, stash or undo them first: an update only fast-forwards. Nothing was changed.")
        if fetch:
            self.git_out("fetch", "--quiet", stage="fetch")
        ahead, behind = (int(n) for n in self.git_out("rev-list", "--left-right", "--count", "HEAD...@{u}").split())
        if ahead:
            raise Refused(f"The checkout has {ahead} commit(s) of its own that {upstream.strip()} doesn't have, so it "
                          "can't fast-forward. Nothing was changed.")
        return {"branch": branch.strip(), "upstream": upstream.strip(), "behind": behind,
                "head": self.git_out("rev-parse", "HEAD"), "available": self.git_out("rev-parse", "@{u}")}

    # ----- state
    def path(self, name: str) -> Path:
        return self.state / name

    def read(self, name: str) -> dict[str, Any]:
        try:
            data = json.loads(self.path(name).read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def write(self, name: str, data: dict[str, Any]) -> None:
        self.state.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path(name + ".part")
        tmp.write_text(json.dumps(data, indent=1) + "\n")
        tmp.chmod(0o600)
        tmp.replace(self.path(name))

    @contextlib.contextmanager
    def lock(self) -> Any:
        self.state.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(self.path("lock"), "a") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise Refused("Another update or undo is running. Try again when it has finished.") from None
            yield

    # ----- the checks
    def wait_healthy(self, cid: str) -> None:
        deadline = self.runner.clock() + HEALTH_WAIT
        while True:
            info = self.inspect(cid) or {}
            st = info.get("State") or {}
            health = (st.get("Health") or {}).get("Status")
            if health == "healthy" and st.get("Running"):
                return
            if health == "unhealthy":
                raise Failed("its health check said unhealthy")
            if st and not st.get("Running") and not st.get("Restarting"):
                raise Failed(f"it stopped (exit {st.get('ExitCode')})")
            if self.runner.clock() >= deadline:
                raise Failed(f"it wasn't healthy within {int(HEALTH_WAIT)} s ({health or 'no answer'})")
            self.runner.sleep(POLL)

    def smoke(self, cid: str, before: dict[str, Any] | None) -> dict[str, Any]:
        got = self.probe(cid)
        if got is None:
            raise Failed("the smoke check couldn't run in the new container")
        if got.get("healthz") != 200:
            raise Failed(f"the app didn't answer (/healthz {got.get('healthz')})")
        if not got.get("signin"):
            raise Failed("the sign-in page didn't load")
        if got.get("session") != 200:
            raise Failed(f"sign-in's session check didn't answer ({got.get('session')})")
        if "db_error" in got:
            raise Failed(f"the database couldn't be read ({got['db_error']})")
        if before and isinstance(before.get("library"), int) and got.get("library", -1) < before["library"]:
            raise Failed(f"the library count dropped from {before['library']} to {got.get('library')}")
        return got

    def errors(self, cid: str) -> set[str] | None:
        """The kinds of traceback in a container's log (``errors_in``); None when the log can't be read."""
        rc, out = self.runner.run(["docker", "logs", "--tail", "3000", cid], TIMEOUTS["logs"])
        return errors_in(out) if rc == 0 else None

    def tracebacks(self, cid: str, known: set[str]) -> list[str]:
        """Tracebacks the new container logged that the version before it didn't (``known``, read from its log just
        before the recreate). Found on the Jetson (2026-12-04): with qBittorrent away, every version logs "forced-copy
        sweep failed" with a traceback at start, so any traceback at all rolled a good update back."""
        found = self.errors(cid)
        if found is None:
            raise Failed("the new container's log couldn't be read")
        return sorted(found - known)

    def verify(self, before: dict[str, Any] | None) -> dict[str, Any]:
        """Health, then the smoke check through the first minute: the answer is the last probe. ``before["known"]``:
        the kinds of traceback the version before already logged."""
        cid = self.container()
        if not cid:
            raise Failed("no app container after the recreate")
        self.wait_healthy(cid)
        self.smoke(cid, before)
        started = self.runner.clock()
        info = self.inspect(cid) or {}
        with contextlib.suppress(ValueError, TypeError):
            at = str((info.get("State") or {}).get("StartedAt", ""))[:19]
            started = datetime.datetime.strptime(at, "%Y-%m-%dT%H:%M:%S").replace(
                tzinfo=datetime.timezone.utc).timestamp()
        known = set((before or {}).get("known") or ())
        while True:
            new = self.tracebacks(cid, known)
            if new:
                raise Failed(f"it logged a new error in its first minute (a Traceback: {new[0][:120]})")
            if self.runner.clock() >= started + SMOKE_WINDOW:
                break
            self.runner.sleep(min(10.0, max(1.0, started + SMOKE_WINDOW - self.runner.clock())))
        return self.smoke(cid, before)

    # ----- the switch
    def tag_running(self, image_id: str, rev: str, now: float) -> str:
        tag = f"{_repo_of(self.image)}:{ROLLBACK}{time.strftime(STAMP, time.gmtime(now))}-{rev[:12]}"
        self.run(["docker", "tag", image_id, tag], "docker")
        return tag

    def database_result(self, argv: list[str], stage: str) -> dict[str, Any]:
        out = self.run(argv, stage)
        try:
            result = json.loads(out.strip().splitlines()[-1])
            if (isinstance(result, dict) and isinstance(result.get("schema"), str)
                    and re.fullmatch("[0-9a-f]{16}", result["schema"])):
                return result
        except (ValueError, IndexError):
            pass
        raise Failed(f"could not confirm the database {stage}. Keep existing copies and check the data disk")

    def snapshot(self, cid: str, now: float, before: dict[str, Any] | None,
                 keep: dict[str, str] | None = None) -> dict[str, Any]:
        """The database copied beside it; the newest KEEP stay, and (S7) the copy an undo still needs."""
        name = f"{SNAPSHOT}{time.strftime(STAMP, time.gmtime(now))}"
        needed = [s for s in [(keep or {}).get("snapshot", "")] if SNAPSHOT_RE.fullmatch(s)]
        expected = (before or {}).get("schema")
        if not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{16}", expected):
            raise Failed("could not read the database schema. Check the data mount before retrying")
        held = legal_hold()
        command = ["docker", "exec", cid, "python", "-c", SNAPSHOT_SCRIPT, name]
        result = self.database_result([*command, "publish", expected], "snapshot")
        size, digest = result.get("bytes"), result.get("sha256")
        if (result.get("snapshot") != name or type(size) is not int or size < 512 or size % 512
                or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)
                or result["schema"] != expected):
            raise Failed("the rollback copy could not be verified. Keep existing copies and check the data disk")
        if not held and not legal_hold():
            self.run([*command, "rotate", digest, str(KEEP), *needed], "snapshot")
        return {**result, "at": now}

    def restore(self, snapshot: str | None, digest: object = _NO_DIGEST) -> bool:
        """With the app stopped and the old image tagged in: the snapshot back, only if the schema changed."""
        if not isinstance(snapshot, str) or not SNAPSHOT_RE.fullmatch(snapshot):
            raise Failed("missing or invalid rollback copy name. Check the last update record before retrying")
        if not valid_digest(digest):
            raise Failed("invalid rollback checksum. Check the last update record before retrying")
        # #404 review S2: confirmed stopped, not assumed: a database restored under a running app would be torn
        cid = self.container()
        if cid and ((self.inspect(cid) or {}).get("State") or {"Running": True}).get("Running"):
            raise Failed("the app was still running, so its database wasn't touched")
        argv = self.dc("run", "--rm", "--no-deps", "-T", "--entrypoint", "python", "app", "-c",
                       RESTORE_SCRIPT, snapshot)
        if isinstance(digest, str):
            argv.append(digest)
        restored = self.database_result(argv, "restore").get("restored")
        if not isinstance(restored, bool):
            raise Failed("could not confirm the restore. Check the database before restarting")
        return restored

    def up(self) -> None:
        self._app = None  # read the Compose file again: the update's fast-forward may have brought init (re-check S1)
        extra = [] if self.builds else ["--pull", "never"]
        if "init" in self._services:
            # Day 32 (#409 B1): the folders and qBittorrent's password file the app expects, from the image about to
            # run, since --no-deps skips it. Its exit decides nothing: the app's own checks judge the update.
            self.run(self.dc("run", "--rm", "--no-deps", "-T", "init"), "init", check=False)
        self.run(self.dc("up", "-d", "--no-deps", "--no-build", *extra, "app"), "up")

    def back(self, image_id: str, rev: str | None, snapshot: str | None, before: dict[str, Any] | None,
             why: str, digest: str) -> dict[str, Any]:
        """Roll back to ``image_id`` (and ``rev``): stop, re-tag, restore if the schema changed, start, check."""
        restored = False
        notes = []
        try:
            self.run(self.dc("stop", "app"), "stop", check=False)
            self.run(["docker", "tag", image_id, self.image], "docker")
            if rev and self.builds:
                self.run(self.git("reset", "--keep", rev), "git", check=False)
            restored = self.restore(snapshot, digest)
            self.up()
            self.verify(before)
        except (Failed, Refused) as exc:
            notes.append(f"The way back didn't check out either ({exc}). Static may be down: run `docker compose "
                         "ps` and `docker compose logs app`, or ask for help.")
            return {"ok": False, "restored": restored, "words": " ".join(notes), "why": why}
        return {"ok": True, "restored": restored, "why": why}

    # ----- the three verbs
    def check(self) -> dict[str, Any]:
        """#404 review S3: under the same lock as update and undo (a check's pull or fetch never races them)."""
        with self.lock():
            return self._check()

    def _check(self) -> dict[str, Any]:
        now = self.runner.clock()
        cid = self.container()
        info = self.inspect(cid) if cid else None
        running = str(info.get("Image")) if info else None
        if info:
            # #404 re-check item 2: on a host set up by hand a check says so plainly, never "An update is ready", and
            # fetches nothing (the card reads this record)
            try:
                self.not_the_owners_host(info)
            except Refused as exc:
                words = f"This install is managed by hand, so the safe update doesn't check here. {exc}"
                self.write("check.json", {"at": now, "managed": True, "update": False, "words": words})
                raise Refused(words) from None
        rec: dict[str, Any] = {"at": now, "mode": "build" if self.builds else "image"}
        if self.builds:
            st = self.checkout()
            rec.update(current=st["head"][:12], available=st["available"][:12], behind=st["behind"],
                       update=st["behind"] > 0)
            rec["words"] = (f"An update is ready: {st['behind']} new change(s) ({st['head'][:7]} → "
                            f"{st['available'][:7]})." if st["behind"] else "Static is up to date.")
        else:
            self.room(info)
            self.run(self.dc("pull", "app"), "pull")
            new = self.image_id(self.image)
            if running and new and new != running:
                # The pull moved the tag: point it back, so a plain `docker compose up -d` can't start an unchecked
                # version; `update` pulls again (the layers are here by now) and checks it.
                self.run(["docker", "tag", running, self.image], "docker")
            rec.update(current=(running or "")[7:19], available=(new or "")[7:19], update=bool(new and new != running))
            rec["words"] = ("An update is downloaded and ready." if rec["update"] else "Static is up to date.")
        probe = self.probe(cid) if cid else None
        if probe and isinstance(probe.get("watching"), int):
            rec["watching"] = probe["watching"]
        rec["undo"] = self.undo_target() is not None
        self.write("check.json", rec)
        return rec

    def room(self, info: dict[str, Any] | None) -> None:
        """Refuse (nothing changed) when the Docker disk can't take a new image above the disk guard's floor."""
        rc, root = self.runner.run(["docker", "info", "-f", "{{.DockerRootDir}}"], TIMEOUTS["docker"])
        free = self.runner.free(root.strip()) if rc == 0 and root.strip() else None
        if free is None:
            raise Refused("Couldn't read the Docker disk's free space, so the update didn't start. Nothing was "
                          "changed.")
        size = 0
        if info:
            image = self.inspect(str(info.get("Image")), "image") or {}
            size = int(image.get("Size") or 0)
        need = self.floor() + size
        if free < need:
            raise Refused(f"The Docker disk has {_gb(free)} free; an update needs {_gb(need)} (the {_gb(self.floor())} "
                          f"floor plus the {_gb(size)} image). Free some space (docker image prune, old downloads) and "
                          "try again. Nothing was changed.")

    def data_room(self, info: dict[str, Any], before: dict[str, Any] | None) -> None:
        source = self.data_dir(info)
        free = self.runner.free(source) if source else None
        need = int((before or {}).get("db_bytes") or 0) + DATA_MARGIN
        if free is not None and free < need:
            raise Refused(f"The data disk has {_gb(free)} free, too little for a copy of the database ({_gb(need)}). "
                          "Free some space and try again. Nothing was changed.")

    @staticmethod
    def needed(last: dict[str, Any]) -> dict[str, str]:
        """#404 review S7: the rollback tag and database copy an undo of ``last`` needs: never pruned meanwhile, so a
        failed undo (which keeps that record) can be tried again."""
        if last.get("outcome") not in ("updated", "undone", "in_progress"):
            return {}
        return {k: str(last[k]) for k in ("rollback_tag", "snapshot") if last.get(k)}

    def undo_target(self, last: dict[str, Any] | None = None) -> dict[str, Any] | None:
        last = self.read("last.json") if last is None else last
        tag = last.get("rollback_tag")
        # in_progress (#404 review S1): a run killed part-way; undo goes back to the version it left
        if not self.needed(last) or not tag or not TAG_RE.fullmatch(tag.rpartition(":")[2]):
            return None
        image = self.image_id(tag)
        if not image:
            return None
        return {"tag": tag, "image": image, "rev": last.get("from_rev"), "snapshot": last.get("snapshot"),
                "snapshot_at": last.get("snapshot_at"), "sha256": last.get("snapshot_sha256", _NO_DIGEST)}

    def switch(self, verb: str, yes: bool,
               prepare: Callable[[dict[str, Any]], dict[str, Any] | None]) -> dict[str, Any]:
        """The shared body of update and undo. ``prepare`` gets the new version in place (or answers that there is
        nothing to do) and returns {"rev": ...}; everything before it refuses without changing anything."""
        now = self.runner.clock()
        cid = self.container()
        info = self.inspect(cid) if cid else None
        if not cid or not info:
            raise Refused("Static's app container isn't there, so there's nothing to update or go back to. Start "
                          "it first (docker compose up -d). Nothing was changed.")
        state = info.get("State") or {}
        if not state.get("Running"):  # #404 review N3: no working version to come back to, so nothing starts
            raise Refused(f"Static's app is stopped ({state.get('Status') or 'not running'}, exit "
                          f"{state.get('ExitCode')}). Start it first (docker compose up -d app) so there's a working "
                          "version to come back to, then update. Nothing was changed.")
        self.not_the_owners_host(info)
        self.preflight()
        old_image = str(info.get("Image"))
        before = self.probe(cid)
        prev = self.read("last.json")  # what an undo needs if this run fails (#404 review S7)
        ctx: dict[str, Any] = {"now": now, "cid": cid, "info": info, "old_image": old_image, "before": before,
                               "verb": verb, "prev": prev}
        # #404 re-check item 3: in_progress before prepare (the ff-merge, the build or pull, the retag), so a run killed
        # mid-build leaves a record; ``progress`` adds the rollback tag the moment it exists (``tag_running``)
        self.progress(ctx)
        try:
            plan = prepare(ctx)
        except Refused:
            self.unprogress(prev)
            raise
        if plan is None:
            if ctx.get("repaired"):  # the interrupted run's moves undone: its record is settled, nothing left to undo
                self.write("last.json", {"at": now, "action": verb, "outcome": "repaired", "ok": True,
                                         "words": ctx["words"]})
            else:
                self.unprogress(prev)
            return {"at": now, "action": verb, "outcome": "current", "ok": True, "words": ctx["words"]}
        watching = (before or {}).get("watching")
        if watching:
            say(f"Note: {watching} {'person is' if watching == 1 else 'people are'} watching right now; the app "
                "restarts for about a minute.")
        if not yes and (not self.runner.interactive() or not self.runner.ask(f"{ctx['question']} [y/N] ")):
            self.cancel(ctx)
            self.unprogress(prev)
            raise Refused("Not confirmed (add --yes to skip the question). Nothing was changed.")
        rec: dict[str, Any] = {"at": now, "action": verb, "from_image": old_image[:19], "from_rev": ctx.get("old_rev"),
                               "to_rev": plan.get("rev")}
        try:
            rec["rollback_tag"] = ctx["rollback_tag"]
            snap = self.snapshot(cid, now, before, keep=self.needed(prev))
            rec.update(snapshot=snap["snapshot"], snapshot_at=now, snapshot_sha256=snap["sha256"])
        except Failed as exc:
            self.cancel(ctx)
            self.unprogress(prev)
            raise Refused(f"The {verb} stopped before restarting the app. {exc}.") from None
        # The errors the running version already logs (a dependency away, say): only new ones fail the check.
        before = {**(before or {}), "known": sorted(self.errors(cid) or ())}
        # #404 review S1: said before the app is touched, so a run killed part-way never leaves status and undo acting
        # on the run before it: undo then goes back to the version this run left (its rollback tag)
        self.write("last.json", {**rec, "outcome": "in_progress", "ok": False,
                                 "words": f"An {verb} started at {time.strftime('%H:%M UTC', time.gmtime(now))} didn't "
                                          "finish (it was stopped part-way). Check `docker compose ps`; undo goes "
                                          f"back to the version before it ({rec['rollback_tag']}).",
                                 "previous": prev})
        say(f"Recreating the app container ({verb}) and checking it…")
        try:
            if ctx.get("pre_up"):
                ctx["pre_up"]()  # undo: the app stopped and the database put back first, when the schema changed
            self.up()
            after = self.verify(before)
        except Failed as exc:
            say(f"The new version failed: {exc}. Going back…")
            back = self.back(old_image, ctx.get("old_rev"), rec["snapshot"], before, str(exc),
                             rec["snapshot_sha256"])
            rec.update(outcome="rolled_back" if back["ok"] else "rollback_failed", ok=False, why=str(exc),
                       restored=back["restored"], to_image=None)
            lost = (f" The new version had changed the database, so the copy taken at "
                    f"{time.strftime('%H:%M UTC', time.gmtime(now))} was put back: anything saved in the last few "
                    "minutes (a resume point, a setting) was lost." if back["restored"] else "")
            rec["words"] = (f"The {verb} failed its check ({exc}), so Static went back to the version it had "
                            f"before, by itself.{lost}" if back["ok"] else
                            f"The {verb} failed its check ({exc}), and going back failed too. {back.get('words', '')}")
            rec["stages"] = self.stages
            self.write("last.json", {**prev, "attempt": rec} if verb == "undo" else rec)
            if back["ok"]:  # each failed try left a tag too (the Jetson run: 3 after two); not after a bad way back
                self.prune()
            return rec
        rec.update(outcome="updated" if verb == "update" else "undone", ok=True, library=after.get("library"),
                   to_image=str(self.image_id(self.image) or "")[:19], restored=ctx.get("restored", False))
        rec["words"] = ctx["done"](rec)
        rec["stages"] = self.stages
        self.write("last.json", rec)
        self.prune()
        return rec

    def prune(self) -> None:
        """KEEP rollback tags (and the untagged images prune-images.py's own rules let go); a failure only warns."""
        tag = self.needed(self.read("last.json")).get("rollback_tag")  # S7: what the next undo needs stays
        self.run([sys.executable, str(HERE / "prune-images.py"), "--rollbacks", str(KEEP),
                  *(["--protect", tag] if tag else [])], "prune", check=False)

    def not_the_owners_host(self, info: dict[str, Any]) -> None:
        """#404 review S5 (lead decision): never on the owner's production, which releases through promote.sh and the
        two-argument app-update.sh. Its markers, from a read of production (2026-12-04): the running app was created
        from another Compose file (~/.config/clearstream/docker-compose.yml, while a checkout's file is its own), and
        promote.sh's ``before-*`` rollback tags (15 there). Otherwise
        ``app-update.sh update`` from a checkout would build over production's live tag (the Nov 4 regression)."""
        labels = (info.get("Config") or {}).get("Labels") or {}
        made_from = {str(Path(f).resolve()) for f in str(labels.get("com.docker.compose.project.config_files") or
                                                          "").split(",") if f.strip()}
        ours = {str(Path(f).resolve()) for f in self.compose_files}
        if made_from and made_from != ours:
            raise Refused("The running app was started from another Compose file "
                          f"({', '.join(sorted(made_from))}). Update from that one (--compose), or, on the owner's "
                          "server, use the guarded release procedure (docs/OPERATIONS.md). Nothing was changed.")
        rc, tags = self.runner.run(["docker", "images", "--format", "{{.Tag}}", _repo_of(self.image)],
                                   TIMEOUTS["docker"])
        if rc != 0:
            raise Refused("Couldn't read Docker's image list, so the update didn't start. Nothing was changed.")
        if any(t.startswith("before-") for t in tags.split()):
            raise Refused("This server releases through promote.sh (it has its before-* rollback tags), so the safe "
                          "update stays off here: use the guarded release procedure (docs/OPERATIONS.md). Nothing was "
                          "changed.")

    def preflight(self) -> None:
        """#404 review S5: the two-argument path's own config pre-flight (GPU devices, the NVIDIA libraries) on the
        install's first Compose file; its refusal is ours. ``--check-install``, not ``--check``: the Rackett mapping and
        forwarder are the owner's server's, which ``not_the_owners_host`` has already turned away. The repo's Compose
        file has neither, so ``--check`` refused every other install (docs/NEWCOMER-TEST.md, finding 5)."""
        rc, out = self.runner.run(["bash", str(HERE / "app-update.sh"), "--check-install", str(self.compose_file),
                                   str(self.project_dir)], TIMEOUTS["docker"] * 4)
        if rc != 0:
            last = out.strip().splitlines()[-1] if out.strip() else f"exit {rc}"
            raise Refused(f"The Compose file didn't pass the pre-flight ({last[:300]}). Nothing was changed.")

    def progress(self, ctx: dict[str, Any]) -> None:
        """The in_progress record of this run (#404 review S1, re-check item 3): written before anything changes, and
        again with the rollback tag as soon as it exists, so a kill at any point leaves status and undo right."""
        tag = ctx.get("rollback_tag")
        at = time.strftime("%H:%M UTC", time.gmtime(ctx["now"]))
        words = (f"An {ctx['verb']} started at {at} didn't finish (it was stopped part-way). Check `docker compose "
                 f"ps`; undo goes back to the version before it ({tag})." if tag else
                 f"An {ctx['verb']} started at {at} didn't finish; it was stopped before the running version was "
                 "touched.")
        self.write("last.json", {"at": ctx["now"], "action": ctx["verb"], "outcome": "in_progress", "ok": False,
                                 "from_image": ctx["old_image"][:19], "from_rev": ctx.get("old_rev"),
                                 "rollback_tag": tag, "words": words, "previous": ctx["prev"]})

    def unprogress(self, prev: dict[str, Any]) -> None:
        """Nothing changed after all: the record before this run comes back."""
        if prev:
            self.write("last.json", prev)
        else:
            with contextlib.suppress(OSError):
                self.path("last.json").unlink()

    def cancel(self, ctx: dict[str, Any]) -> None:
        """Nothing changed after all: the image tag and the checkout back where they were."""
        if ctx.get("retag"):
            self.run(["docker", "tag", ctx["old_image"], self.image], "docker", check=False)
        if ctx.get("moved") and ctx.get("old_rev"):
            self.run(self.git("reset", "--keep", ctx["old_rev"]), "git", check=False)

    def update(self, yes: bool = False) -> dict[str, Any]:
        def prepare(ctx: dict[str, Any]) -> dict[str, Any] | None:
            old_rev = ""
            if self.builds:
                st = self.checkout()
                old_rev = st["head"]
                if not st["behind"]:
                    ctx["words"] = "Static is up to date: nothing to do."
                    return None
            ctx["old_rev"] = old_rev or None
            self.room(ctx["info"])
            self.data_room(ctx["info"], ctx["before"])
            ctx["rollback_tag"] = self.tag_running(ctx["old_image"], old_rev[:7] or ctx["old_image"][7:19],
                                                   ctx["now"])
            self.progress(ctx)  # the tag recorded before the checkout or the live tag moves (re-check item 3)
            say(f"Kept the running version as {ctx['rollback_tag']}.")
            try:
                if self.builds:
                    ctx["moved"] = True
                    self.git_out("merge", "--ff-only", "--quiet", "@{u}")
                    say("Building the new version (this can take a few minutes)…")
                    ctx["retag"] = True
                    self.run(self.dc("build", "app"), "build")
                else:
                    ctx["retag"] = True
                    self.run(self.dc("pull", "app"), "pull")
            except Failed as exc:
                self.cancel(ctx)
                raise Refused(f"Getting the new version failed ({exc}). The running app was never touched; nothing "
                              "was changed.") from None
            new_rev = self.git_out("rev-parse", "HEAD") if self.builds else ""
            if self.image_id(self.image) == ctx["old_image"]:
                ctx["words"] = (f"Static's code moved to {new_rev[:7]}, but the app's image is the same, so "
                                "nothing needed restarting." if self.builds else "Static is up to date.")
                return None
            ctx["question"] = (f"Update Static from {old_rev[:7]} to {new_rev[:7]}?" if self.builds else
                               "Update Static to the downloaded version?")
            moved = f" from {old_rev[:7]} to {new_rev[:7]}" if old_rev else ""
            ctx["done"] = lambda rec: (f"Updated Static{moved}. Health and the smoke check passed (library "
                                       f"{rec.get('library')}). The version before is kept as {ctx['rollback_tag']}: "
                                       "Undo last update goes back.")
            return {"rev": new_rev or None}
        with self.lock():
            return self.switch("update", yes, prepare)

    def undo(self, yes: bool = False) -> dict[str, Any]:
        def prepare(ctx: dict[str, Any]) -> dict[str, Any] | None:
            target = self.undo_target(ctx["prev"])  # the record before this run (this run's own is in_progress)
            if target is None:
                raise Refused("There's no update to undo (no rollback image from the last update). Nothing was "
                              "changed.")
            if not valid_digest(target["sha256"]):
                raise Refused("Invalid rollback checksum. Check the last update record before retrying.")
            if target["image"] == ctx["old_image"]:
                # An update killed mid-build left the app running but the live tag and the checkout moved on: put them
                # back on what runs, so a plain `docker compose up -d` can't start the unchecked build
                fixed = []
                if self.image_id(self.image) != ctx["old_image"]:
                    self.run(["docker", "tag", ctx["old_image"], self.image], "docker")
                    fixed.append("the image tag")
                if self.builds and target.get("rev"):
                    rc, head = self.runner.run(self.git("rev-parse", "HEAD"), TIMEOUTS["git"])
                    if rc == 0 and head.strip() != target["rev"]:
                        self.run(self.git("reset", "--keep", target["rev"]), "git")
                        fixed.append("the checkout")
                ctx["words"] = ("Static already runs the version before the last update" +
                                (f"; put {' and '.join(fixed)} back on it (an interrupted update had moved them)."
                                 if fixed else "."))
                ctx["repaired"] = bool(fixed)
                return None
            old_rev = ""
            if self.builds:
                rc, head = self.runner.run(self.git("rev-parse", "HEAD"), TIMEOUTS["git"])
                old_rev = head.strip() if rc == 0 else ""
                dirty = self.git_out("status", "--porcelain", "--untracked-files=no")
                if dirty:
                    raise Refused("The checkout has local changes to tracked files (git status); undo puts the "
                                  "checkout back too, so commit or undo them first. Nothing was changed.")
            ctx["old_rev"] = old_rev or None
            self.data_room(ctx["info"], ctx["before"])
            ctx["rollback_tag"] = self.tag_running(ctx["old_image"], old_rev[:7] or ctx["old_image"][7:19],
                                                   ctx["now"])
            self.progress(ctx)  # before the live tag moves (re-check item 3)
            ctx["retag"] = True
            self.run(["docker", "tag", target["image"], self.image], "docker")
            if self.builds and target.get("rev"):
                ctx["moved"] = True
                self.run(self.git("reset", "--keep", target["rev"]), "git")
            # The database goes back only if the newer version changed its schema (the lead's rule): a stopped app,
            # the version going back in, then the copy taken at that update.
            when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(target.get("snapshot_at") or 0))
            ctx["question"] = (f"Go back to the version before the last update ({target['tag']})? If that update "
                               f"changed the database, its copy from {when} comes back and anything saved since is "
                               "lost.")

            def restore_first() -> None:
                self.run(self.dc("stop", "app"), "stop", check=False)
                ctx["restored"] = self.restore(target.get("snapshot"), target["sha256"])
            ctx["pre_up"] = restore_first
            ctx["done"] = lambda rec: ("Went back to the version before the last update. Health and the smoke check "
                                       f"passed (library {rec.get('library')})." +
                                       (f" That update had changed the database, so its copy from {when} was put "
                                        "back: anything saved since then was lost." if ctx.get("restored") else "") +
                                       f" The version you left is kept as {ctx['rollback_tag']}.")
            return {"rev": target.get("rev")}
        with self.lock():
            return self.switch("undo", yes, prepare)

    def status(self) -> dict[str, Any]:
        return {"check": self.read("check.json"), "last": self.read("last.json")}


def default_compose() -> list[str]:
    """#404 review S6: every entry of CLEARSTREAM_COMPOSE_FILE (":"-separated, as Compose reads it), else the
    checkout's docker-compose.yml plus docker-compose.override.yml beside it, which Compose adds when no -f is given."""
    named = [f for f in os.environ.get("CLEARSTREAM_COMPOSE_FILE", "").split(":") if f.strip()]
    if named:
        return named
    base = HERE.parent / "docker-compose.yml"
    override = base.with_name("docker-compose.override.yml")
    return [str(base)] + ([str(override)] if override.exists() else [])


def main(argv: list[str] | None = None, runner: Runner | None = None) -> int:
    ap = argparse.ArgumentParser(prog="safe-update.py", description=__doc__.splitlines()[0])
    ap.add_argument("verb", choices=["check", "update", "undo", "status"])
    ap.add_argument("--yes", action="store_true", help="don't ask before updating or undoing")
    ap.add_argument("--json", action="store_true", help="print the outcome as one JSON line (the host helper)")
    ap.add_argument("--compose", action="append", help="the install's Compose file; repeat for more (default: every "
                    "entry of CLEARSTREAM_COMPOSE_FILE, else the checkout's docker-compose.yml and, as Compose itself "
                    "does, its docker-compose.override.yml when there is one)")
    ap.add_argument("--project-dir", help="Compose's project directory, where .env is (the Compose file's folder)")
    ap.add_argument("--state", default=os.environ.get("CLEARSTREAM_UPDATE_STATE", str(
        Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "clearstream/updates")))
    a = ap.parse_args(argv)
    files = [Path(f).resolve() for f in (a.compose or default_compose())]
    inst = Install(files, Path(a.project_dir).resolve() if a.project_dir else files[0].parent, Path(a.state), runner)
    try:
        if a.verb == "check":
            rec = inst.check()
        elif a.verb == "update":
            rec = inst.update(a.yes)
        elif a.verb == "undo":
            rec = inst.undo(a.yes)
        else:
            rec = inst.status()
            rec["words"] = (rec["last"].get("words") or "No update has run here yet.")
    except Refused as exc:
        rec = {"at": inst.runner.clock(), "action": a.verb, "outcome": "refused", "ok": False, "words": str(exc)}
        if a.verb in ("update", "undo"):
            with contextlib.suppress(OSError):
                inst.write("refused.json", rec)
    except Failed as exc:
        rec = {"at": inst.runner.clock(), "action": a.verb, "outcome": "failed", "ok": False,
               "words": f"The {a.verb} couldn't finish: {exc}."}
    if a.json:
        print(json.dumps({k: v for k, v in rec.items() if k != "stages"}))
    else:
        say(rec.get("words", ""))
    return 0 if rec.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
