"""What becomes of each torrent in the engine's state folder after a restart, or when the engine is retired
(docs/OPENING-ENGINE.md "Adopt after a restart, and retiring the engine"). No libtorrent here.

The state folder holds, per info hash, ``torrents/<hash>.torrent``, ``resume/<hash>.resume`` (libtorrent's resume data)
and ``meta/<hash>.json`` (category, save path, the Play flag, and ``handover`` while a hand-over is under way). After a
restart (a crash, a redeploy, a gluetun restart) each one is decided from those files and from qBittorrent's row for
the same hash (``decide``):

| qBittorrent's row | the engine's files | action |
|---|---|---|
| complete, seeding | any | ``forget``: the hand-over had finished; drop the engine's state, keep the files |
| present, not done, with ``handover`` in meta | any | ``finish_handover``: qBittorrent got it; finish the steps there |
| present, not done, no ``handover`` | any | ``wait``: qBittorrent's own copy; never two clients on one file |
| unknown (qBittorrent unreachable), ``handover`` in meta | any | ``wait``, decided again later |
| none (or unknown, no ``handover``) | readable resume data | ``resume``: as before the restart, nothing re-verified |
| none (or unknown, no ``handover``) | a .torrent, no good resume data | ``recheck``: the .torrent, its data verified |
| none | neither | ``drop``: nothing to load (a magnet whose metadata never came); the files are kept |

``python -m opening_engine.adopt`` (the engine stopped) hands every torrent the state folder holds to qBittorrent
with a recheck, by the same rows, and empties the folder: the engine's rollback.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import sys
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from opening_engine import handover

log = logging.getLogger("opening_engine.adopt")

LOCK = "engine.lock"  # held by a running engine (``hold_lock``); the retire command refuses while it is held


# --- reading the state folder ---


def bdecode(data: bytes) -> Any:
    """A bencoded value (resume data, .torrent files). Raises ValueError on anything malformed."""

    def at(i: int) -> tuple[Any, int]:
        c = data[i:i + 1]
        if c == b"i":
            end = data.index(b"e", i)
            return int(data[i + 1:end]), end + 1
        if c == b"l":
            out, i = [], i + 1
            while data[i:i + 1] != b"e":
                v, i = at(i)
                out.append(v)
            return out, i + 1
        if c == b"d":
            d, i = {}, i + 1
            while data[i:i + 1] != b"e":
                k, i = at(i)
                d[k], i = at(i)
            return d, i + 1
        if c.isdigit():
            colon = data.index(b":", i)
            n = int(data[i:colon])
            end = colon + 1 + n
            if end > len(data):
                raise ValueError("bencoded string runs past the end")
            return data[colon + 1:end], end
        raise ValueError(f"bad bencoding at {i}")

    try:
        value, end = at(0)
    except (IndexError, ValueError) as exc:
        raise ValueError(f"not bencoded: {exc}") from exc
    if end != len(data):
        raise ValueError("trailing bytes after the bencoded value")
    return value


@dataclass
class Local:
    """What the state folder holds for one info hash."""

    key: str
    torrent: bytes | None = None
    resume: dict[bytes, Any] | None = None  # decoded resume data, None when missing or unreadable
    resume_raw: bytes | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def save_path(self) -> str:
        if self.meta.get("save_path"):
            return str(self.meta["save_path"])
        if self.resume and isinstance(self.resume.get(b"save_path"), bytes):
            return self.resume[b"save_path"].decode()
        return ""

    @property
    def unwanted(self) -> list[int]:
        """Files set to priority 0 (a pack cut down to one episode), from the resume data."""
        prios = (self.resume or {}).get(b"file_priority")
        return [i for i, p in enumerate(prios) if p == 0] if isinstance(prios, list) else []

    @property
    def trackers(self) -> list[str]:
        tiers = (self.resume or {}).get(b"trackers")
        if not isinstance(tiers, list):
            return []
        return [t.decode() for tier in tiers if isinstance(tier, list) for t in tier if isinstance(t, bytes)]


def keys(state: Path) -> list[str]:
    """Every info hash any of the three subfolders names (a crash can leave one file without the others)."""
    found = set()
    for sub, ext in (("torrents", ".torrent"), ("resume", ".resume"), ("meta", ".json")):
        for path in (state / sub).glob(f"*{ext}"):
            stem = path.name[: -len(ext)]
            if len(stem) == 40 and all(c in "0123456789abcdef" for c in stem):
                found.add(stem)
    return sorted(found)


def _read(path: Path, parse: Callable[[bytes], Any]) -> Any:
    """A state file parsed, or None. A missing or damaged one is decided on as missing (the table above), never an
    engine that won't start."""
    try:
        return parse(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("state file unreadable: %s: %s", path.name[:12], str(exc)[:200])
        return None


def _dict(value: Any) -> dict[Any, Any] | None:
    return value if isinstance(value, dict) else None


def read_local(state: Path, key: str) -> Local:
    torrent = _read(state / "torrents" / f"{key}.torrent",
                    lambda b: b if isinstance((_dict(bdecode(b)) or {}).get(b"info"), dict) else None)
    raw = _read(state / "resume" / f"{key}.resume", lambda b: b if _dict(bdecode(b)) is not None else None)
    meta = _read(state / "meta" / f"{key}.json", lambda b: _dict(json.loads(b)))
    return Local(key, torrent=torrent, resume=bdecode(raw) if raw else None, resume_raw=raw, meta=meta or {})


def forget(state: Path, key: str) -> None:
    """The engine's state for ``key`` removed. Never the downloaded files."""
    for sub, ext in (("torrents", "torrent"), ("resume", "resume"), ("meta", "json")):
        (state / sub / f"{key}.{ext}").unlink(missing_ok=True)


# --- the decision ---


@dataclass(frozen=True)
class Decision:
    action: str  # forget | finish_handover | wait | resume | recheck | drop
    why: str
    how: str = ""  # finish_handover: the hand-over's mode ("skip" | "recheck")


def qbit_done(row: dict[str, Any] | None) -> bool:
    return bool(row) and float(row.get("progress") or 0) >= 1.0 and row.get("state") in handover.DONE_STATES


def decide(local: Local, row: dict[str, Any] | None, *, qbit_known: bool) -> Decision:
    """``row``: qBittorrent's ``torrents/info`` row for the hash, None when it holds none. ``qbit_known``: False when
    qBittorrent couldn't be asked (unreachable, no credentials), and then ``row`` is None too."""
    marker = str(local.meta.get("handover") or "")
    if row is not None:
        if qbit_done(row):
            return Decision("forget", "qBittorrent holds it complete: the hand-over had finished")
        if marker in ("skip", "recheck"):
            return Decision("finish_handover", f"qBittorrent took it ({row.get('state')}); its steps go on there",
                            how=marker)
        return Decision("wait", f"qBittorrent holds its own copy ({row.get('state')}); never two clients on one file")
    if not qbit_known and marker:
        return Decision("wait", "a hand-over was under way and qBittorrent can't be asked yet")
    if local.resume is not None:
        return Decision("resume", "resume data")
    if local.torrent is not None:
        return Decision("recheck", "no usable resume data: from the .torrent, the data on disk verified")
    return Decision("drop", "neither resume data nor a .torrent (no metadata ever came)")


# --- the running engine's lock ---


def hold_lock(state: Path) -> Any:
    """Taken by the engine at start and held while it runs (the returned file must stay open)."""
    f = open(state / LOCK, "a+")  # noqa: SIM115 - held open for the process's life
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        raise SystemExit(f"opening engine: another engine holds {state / LOCK}") from None
    return f


# --- retiring the engine: everything to qBittorrent ---


def magnet(local: Local) -> str:
    trackers = "".join(f"&tr={urllib.parse.quote(t, safe='')}" for t in local.trackers)
    return f"magnet:?xt=urn:btih:{local.key}{trackers}"


def retire(state: Path, q: handover.Qbit, *, wait: float = 600.0,
           sleep: Callable[[float], None] | None = None) -> list[dict[str, Any]]:
    """Hand every torrent of a stopped engine's state folder to qBittorrent with a recheck. A torrent qBittorrent
    already holds is left to it; one with no metadata goes as a magnet (nothing of it is on disk). Each torrent whose
    step succeeded is forgotten; one that failed stays in the folder for the next run."""
    lock = hold_lock(state)
    report = []
    try:
        q.login()
        for key in keys(state):
            local = read_local(state, key)
            entry: dict[str, Any] = {"hash": key[:8]}
            if local.meta.get("warm"):  # day 28 (lease.py): a warm is nobody's download, never handed to qBittorrent
                forget(state, key)  # (its opening's files stay under .cs-warm/: the next engine start never sees them)
                report.append({**entry, "outcome": "warm_dropped"})
                continue
            row = q.info(key)
            try:
                if row is not None and (qbit_done(row) or not local.meta.get("handover")):
                    entry["outcome"] = "qbittorrent_holds_it"
                elif local.torrent is not None:
                    how = str(local.meta.get("handover") or "recheck")
                    job = handover.Job(key, local.torrent, local.save_path or "/downloads",
                                       str(local.meta.get("category") or ""), local.unwanted, how,
                                       sequential=bool(local.meta.get("play")))
                    kwargs: dict[str, Any] = {"wait": wait, "until_done": False}
                    if sleep is not None:
                        kwargs["sleep"] = sleep
                    entry.update(handover.hand_over(q, job, **kwargs))
                else:
                    fields = {"urls": magnet(local), "category": str(local.meta.get("category") or ""),
                              "savepath": local.save_path or "/downloads", "autoTMM": "false",
                              "useDownloadPath": "false"}
                    if local.meta.get("play"):
                        fields["sequentialDownload"] = "true"
                        fields["firstLastPiecePrio"] = "true"
                    q.form("/api/v2/torrents/add", fields)
                    entry["outcome"] = "added_as_magnet"
                forget(state, key)
            except handover.QbitError as exc:
                entry.update({"outcome": "failed", "error": str(exc)[:200]})
            report.append(entry)
    finally:
        lock.close()
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m opening_engine.adopt",
                                 description="Retire the opening engine: hand every torrent in its state folder to "
                                             "qBittorrent with a recheck. The engine must be stopped.")
    env = os.environ.get
    ap.add_argument("--state", default=env("CLEARSTREAM_ENGINE_STATE", "/state"))
    ap.add_argument("--qbit-url", default=env("CLEARSTREAM_ENGINE_QBIT_URL", "http://127.0.0.1:8080"))
    ap.add_argument("--qbit-user", default=env("CLEARSTREAM_ENGINE_QBIT_USER", "admin"))
    ap.add_argument("--qbit-password-file", default=env("CLEARSTREAM_ENGINE_QBIT_PASSWORD_FILE", ""))
    ap.add_argument("--list", action="store_true", help="only show each torrent's decision; change nothing")
    a = ap.parse_args(argv)
    state = Path(a.state)
    if a.list:
        for key in keys(state):
            local = read_local(state, key)
            print(json.dumps({"hash": key[:8], "resume": local.resume is not None, "torrent": local.torrent is not None,
                              "handover": local.meta.get("handover") or None}))
        return 0
    if not a.qbit_password_file:
        print("adopt: --qbit-password-file (or CLEARSTREAM_ENGINE_QBIT_PASSWORD_FILE) is required", file=sys.stderr)
        return 2
    q = handover.Qbit(a.qbit_url, a.qbit_user, Path(a.qbit_password_file).read_text().strip())
    report = retire(state, q)
    for entry in report:
        print(json.dumps(entry))
    return 1 if any(e.get("outcome") == "failed" for e in report) else 0


if __name__ == "__main__":
    sys.exit(main())
