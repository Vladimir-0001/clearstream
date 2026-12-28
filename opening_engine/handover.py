"""Hand a finished Get & play torrent to qBittorrent (docs/OPENING-ENGINE.md "The hand-over"). No libtorrent here.

The engine and qBittorrent share gluetun's namespace and the same /downloads, so qBittorrent takes the files where they
are. The steps:
1. The engine flushes and stops the torrent (``release``), so the two never seed it at once.
2. qBittorrent adds it with the same .torrent, save path and category:
   - **skip**: every piece of the torrent is in and verified by the engine. Added with ``skip_checking``, it seeds at
     once with no disk read.
   - **recheck**: only some files are wanted (a pack cut down to an episode), or the engine died mid-download.
     ``skip_checking`` would claim the missing files too, and qBittorrent would serve zeros for them. So it is
     added stopped, unwanted files are set to 0, and it is rechecked, then started. Only data on disk is hashed.
3. When qBittorrent lists it as done (or as checked, for a partial adopt), the engine removes it, keeping the files.

Never deleted, never downloaded twice: a failed step leaves the engine's copy stopped on disk, and it is retried.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from opening_engine import unsafe

# qBittorrent's states for a torrent it holds complete and verified. Not "checkingUP" or "checkingResumeData": while
# qBittorrent checks, its piece map is not the file's yet, so the engine keeps its own copy listed.
DONE_STATES = {"uploading", "stalledUP", "stoppedUP", "queuedUP", "forcedUP"}
DATA_CHECKING_STATES = {"checkingDL", "checkingUP"}  # active hash-check states (never checkingResumeData)
PLAYING_STALE = 120.0  # a focus saying "playing" this old (no read since) no longer holds a hand-over back
PAUSED_GRACE = 60.0  # after the last read closed, wait this long: a paused film often resumes
RECHECK_START_WAIT = 5.0  # s to poll for qBittorrent's async transition into checking* after /torrents/recheck


def due(*, completed: bool, playing: bool, idle_s: float | None, retry_ok: bool) -> bool:
    """Hand over now? Never while the file is being played or was a moment ago. A cut-down pack is rechecked, and
    a half-checked piece map under someone watching would stall them. ``idle_s``: seconds since the last focus
    (None: never focused)."""
    if not completed or not retry_ok:
        return False
    if idle_s is None:
        return True
    if playing:
        return idle_s > PLAYING_STALE
    return idle_s > PAUSED_GRACE


def mode(*, all_pieces: bool, wanted_done: bool, crashed: bool = False) -> str | None:
    """How qBittorrent should take the torrent, or None while it isn't ready to be handed over."""
    if crashed:
        return "recheck"
    if not wanted_done:
        return None
    return "skip" if all_pieces else "recheck"


def torrent_from_info(info: bytes, trackers: list[str]) -> bytes:
    """A .torrent around the exact info-dictionary bytes, so the info hash (sha1 of those bytes) doesn't change."""
    head = b""
    if trackers:
        first = trackers[0].encode()
        head = b"8:announce%d:%s" % (len(first), first)
        tiers = b"".join(b"l%d:%se" % (len(t.encode()), t.encode()) for t in trackers)
        head += b"13:announce-listl" + tiers + b"e"
    return b"d" + head + b"4:info" + info + b"e"


def info_hash(info: bytes) -> str:
    return hashlib.sha1(info, usedforsecurity=False).hexdigest()


class QbitError(Exception):
    pass


@dataclass
class Qbit:
    """The few qBittorrent Web API v2 calls the hand-over needs (stdlib only; the engine image has no httpx)."""

    url: str
    username: str
    password: str
    timeout: float = 10.0
    _cookie: str = ""
    opener: Callable[..., Any] = field(default=urllib.request.urlopen)

    def _call(self, method: str, path: str, data: bytes | None = None, ctype: str | None = None) -> bytes:
        headers = {"Referer": self.url, "Origin": self.url}
        if self._cookie:
            headers["Cookie"] = self._cookie
        if ctype:
            headers["Content-Type"] = ctype
        req = urllib.request.Request(self.url + path, data=data, headers=headers, method=method)  # noqa: S310
        try:
            with self.opener(req, timeout=self.timeout) as resp:
                cookie = resp.headers.get("Set-Cookie") or ""
                if cookie.startswith("SID="):
                    self._cookie = cookie.split(";", 1)[0]
                return bytes(resp.read())
        except OSError as exc:
            raise QbitError(f"{method} {path}: {exc}") from exc

    def login(self) -> None:
        body = urllib.parse.urlencode({"username": self.username, "password": self.password}).encode()
        if self._call("POST", "/api/v2/auth/login", body, "application/x-www-form-urlencoded").strip() != b"Ok.":
            raise QbitError("qBittorrent refused the login")

    def form(self, path: str, fields: dict[str, str]) -> bytes:
        return self._call("POST", path, urllib.parse.urlencode(fields).encode(), "application/x-www-form-urlencoded")

    def info(self, key: str) -> dict[str, Any] | None:
        rows = json.loads(self._call("GET", "/api/v2/torrents/info?" + urllib.parse.urlencode({"hashes": key})))
        return rows[0] if rows else None

    def add(self, torrent: bytes, fields: dict[str, str]) -> None:
        boundary = "ce" + secrets.token_hex(12)
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                 for k, v in fields.items()]
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="torrents"; filename="t.torrent"\r\n'
                     "Content-Type: application/x-bittorrent\r\n\r\n".encode() + torrent + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        ctype = f"multipart/form-data; boundary={boundary}"
        answer = self._call("POST", "/api/v2/torrents/add", b"".join(parts), ctype)
        if answer.strip().lower().startswith(b"fails"):
            raise QbitError("qBittorrent refused the add")


@dataclass
class Claim:
    """Day 28: at most one hand-over per torrent at a time, claimed before any wait. The engine's tick (every 0.5 s)
    asked ``job is None`` and started a thread; the thread set ``job`` only after ``release()``, which waits for an
    alert the next tick pops, so that tick started a second hand-over (production, 06:01:22: the second one's
    ``remove_torrent`` raised "invalid torrent handle", and qBittorrent could take the add twice)."""

    busy: bool = False
    # Day 28 round 4 (the desk's review): a member's removal can land anywhere after the claim, also before the
    # thread has made its Job (while release() waits). The claim carries the cancel, and ``attach`` hands it to the
    # Job atomically, so no removal is lost and qBittorrent never takes a copy the member removed.
    cancelled: bool = False
    delete_files: bool = True
    job: Job | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def take(self) -> bool:
        """True for the one caller that may start the hand-over now."""
        with self._lock:
            if self.busy:
                return False
            self.busy, self.cancelled, self.delete_files, self.job = True, False, True, None
            return True

    def give(self) -> None:
        with self._lock:
            self.busy, self.cancelled, self.job = False, False, None

    def cancel(self, *, delete_files: bool) -> None:
        """The torrent is being removed: the hand-over in flight (if any) stops, its Job too once it has one."""
        with self._lock:
            if not self.busy:
                return
            self.cancelled, self.delete_files = True, delete_files
            if self.job is not None:
                self.job.cancelled, self.job.delete_files = True, delete_files

    def attach(self, job: Job) -> bool:
        """The thread's Job, made after release(): False (and the Job marked cancelled) if a removal came first."""
        with self._lock:
            self.job = job
            if self.cancelled:
                job.cancelled, job.delete_files = True, self.delete_files
            return not self.cancelled


def start_now(claim: Claim, *, completed: bool, playing: bool, idle_s: float | None, retry_ok: bool) -> bool:
    """The engine's tick asks this for each torrent: hand it over now? True at most once until the claim is given
    back (the hand-over thread's end), however many ticks pass while that thread waits."""
    return due(completed=completed, playing=playing, idle_s=idle_s, retry_ok=retry_ok) and claim.take()


@dataclass
class Job:
    key: str
    torrent: bytes
    save_path: str
    category: str
    unwanted: list[int]
    how: str  # "skip" | "recheck"
    cancelled: bool = False
    # Round 2: the cancelling delete's deleteFiles. True (a member's delete): qBittorrent's copy goes too, files and
    # all. False (the adapter dropping the engine's copy because qBittorrent has the hash): qBittorrent's copy stays,
    # and its steps (filePrio, recheck, start) still run, so it isn't left stopped.
    delete_files: bool = True
    # Round 6: per libtorrent file index, whether it is a pad file, as libtorrent decided (``qbit_ids``); None: read
    # from the .torrent (the retire command, without libtorrent)
    pads: list[bool] | None = None
    # Preserve sequentialDownload + firstLastPiecePrio when handing unfinished Play copies over (e.g. retire).
    sequential: bool = False


BITCOMET_PAD = b"_____padding_file_"  # BitComet's pad files: named, with no BEP 47 ``attr``


def qbit_ids(torrent: bytes, unwanted: list[int], pads: list[bool] | None = None) -> list[int]:
    """Round 5 (the desk's NIT, pick warms): ``unwanted``, libtorrent's file indices (pad files counted), as
    qBittorrent's file ids. qBittorrent (4.4 on, production's 5.1) lists no pad file, so its ids skip them: sent as
    they were, a pack with pad files had the wrong episodes turned off, or an id past qBittorrent's count, which its
    filePrio refuses (409: the hand-over failed again every minute). Round 6 (the desk's MINOR): which files are pads
    is libtorrent's own rule. ``pads``: libtorrent's flags (the engine has them: ``engine._pads``); without them (the
    retire command runs without libtorrent) the same rule from the .torrent (``bencoded_pads``, checked against
    libtorrent's in tests/test_opening_engine_warm.py). A torrent this can't read: unchanged."""
    pads = pads if pads is not None else bencoded_pads(torrent)
    if pads is None:
        return list(unwanted)
    ids: dict[int, int] = {}
    for i, pad in enumerate(pads):
        if not pad:
            ids[i] = len(ids)
    return [ids[i] for i in unwanted if i in ids]  # (an unwanted pad file: qBittorrent has no id for it)


def bencoded_pads(torrent: bytes) -> list[bool] | None:
    """Per libtorrent file index, whether libtorrent 2.0 makes it a pad file, read from the .torrent alone: a v1 file
    list's entries whose ``attr`` has "p" (BEP 47) or whose name starts with BitComet's ``_____padding_file_``; for a
    v2-only torrent (a ``file tree``, no v1 list), the pad libtorrent adds after each file that doesn't end on a piece
    boundary. None: a torrent this can't read."""
    from opening_engine.adopt import bdecode  # (adopt imports this module)

    try:
        info = bdecode(torrent).get(b"info")
        if not isinstance(info, dict):
            return None
        files = info.get(b"files")
        if isinstance(files, list):
            out = []
            for f in files:
                attr = f.get(b"attr") if isinstance(f, dict) else None
                path = f.get(b"path") if isinstance(f, dict) else None
                name = path[-1] if isinstance(path, list) and path and isinstance(path[-1], bytes) else b""
                out.append((isinstance(attr, bytes) and b"p" in attr) or name.startswith(BITCOMET_PAD))
            return out
        if b"length" in info:
            return [False]  # one file
        tree, piece = info.get(b"file tree"), int(info.get(b"piece length") or 0)
        if not isinstance(tree, dict) or piece <= 0:
            return None
        out = []

        def walk(node: dict[bytes, Any]) -> None:
            for name in sorted(node):
                child = node[name]
                if name == b"" and isinstance(child, dict) and b"length" in child:
                    continue  # (handled by its parent)
                leaf = child.get(b"") if isinstance(child, dict) else None
                if isinstance(leaf, dict) and b"length" in leaf:
                    size = int(leaf[b"length"])
                    out.append(False)
                    if size % piece:
                        out.append(True)
                elif isinstance(child, dict):
                    walk(child)

        walk(tree)
        return out
    except (ValueError, AttributeError, IndexError, TypeError, KeyError):
        return None


def hand_over(q: Qbit, job: Job, *, wait: float = 600.0, poll: float = 0.5,
              sleep: Callable[[float], None] = time.sleep, until_done: bool = True) -> dict[str, Any]:
    """Run steps 2-3's qBittorrent side. Returns what happened; raises QbitError for a retry later.
    ``until_done=False`` (retiring the engine, ``adopt.retire``): done once qBittorrent has checked and started it;
    an unfinished torrent then downloads the rest there."""
    started = time.monotonic()
    if progs := unsafe.program_ids(job.torrent):
        # Bugfinder #167: a program file stays at 0 in qBittorrent too, whatever its own skip list says; a skip add
        # would take every piece as had, so the hand-over checks the data instead (filePrio 0 before the recheck)
        job.unwanted = sorted(set(job.unwanted) | set(progs))
        job.how = "recheck"
    row = q.info(job.key)
    fresh_add = row is None
    if fresh_add:
        skip = job.how == "skip"
        # A recheck add starts stopped: qBittorrent 5 reads "stopped", older versions "paused".
        # Pass useDownloadPath=false so Session\TempPath=/downloads/temp never hides existing files in savepath.
        fields = {"savepath": job.save_path, "category": job.category, "autoTMM": "false",
                  "useDownloadPath": "false", "contentLayout": "Original", "skip_checking": str(skip).lower(),
                  "stopped": str(not skip).lower(), "paused": str(not skip).lower()}
        if job.sequential:
            fields["sequentialDownload"] = "true"
            fields["firstLastPiecePrio"] = "true"
        q.add(job.torrent, fields)
        while (row := q.info(job.key)) is None:
            if time.monotonic() - started > 30:
                raise QbitError("qBittorrent never listed the added torrent")
            sleep(0.2)
    assert row is not None
    if job.cancelled and job.delete_files:  # a member deleted it while we added it: out of qBittorrent too
        q.form("/api/v2/torrents/delete", {"hashes": job.key, "deleteFiles": "true"})
        return {"outcome": "cancelled"}
    if job.cancelled:  # only the engine's copy was dropped: qBittorrent keeps the hash and downloads on
        until_done = False
    state = str(row.get("state") or "")
    already_done = (not fresh_add) and float(row.get("progress") or 0) >= 1.0 and state in DONE_STATES
    if job.how == "recheck" and not already_done:
        max_polls = max(1, int(RECHECK_START_WAIT / max(poll, 0.01)))
        if state == "checkingResumeData":
            # qBittorrent often reports checkingResumeData right after add/restart; wait briefly for it to clear
            # before applying filePrio + recheck (never mistake checkingResumeData for an active data recheck).
            resume_by = min(started + wait, time.monotonic() + RECHECK_START_WAIT)
            for _ in range(max_polls):
                if job.cancelled and job.delete_files:
                    return {"outcome": "cancelled"}
                if time.monotonic() >= resume_by:
                    break
                sleep(poll)
                row = q.info(job.key) or {}
                state = str(row.get("state") or "")
                if state != "checkingResumeData":
                    break
        # On a fresh add, never skip filePrio + /recheck. On a retry, skip re-issuing /recheck only if qBittorrent
        # is already actively hashing data (checkingDL / checkingUP).
        checking = (not fresh_add) and state in DATA_CHECKING_STATES
        if not checking:
            if unwanted := qbit_ids(job.torrent, job.unwanted, job.pads):
                q.form("/api/v2/torrents/filePrio", {"hash": job.key, "id": "|".join(map(str, unwanted)),
                                                    "priority": "0"})
            q.form("/api/v2/torrents/recheck", {"hashes": job.key})
            # Poll for qBittorrent's async transition into checkingDL/checkingUP (bounded by both wall time and
            # poll count so fast checks and injected no-op sleep() never spin).
            enter_by = min(started + wait, time.monotonic() + RECHECK_START_WAIT)
            for _ in range(max_polls):
                row = q.info(job.key) or {}
                state = str(row.get("state") or "")
                if state in DATA_CHECKING_STATES:
                    checking = True
                    break
                if float(row.get("progress") or 0) >= 1.0 or state in DONE_STATES:
                    break
                if job.cancelled and job.delete_files:
                    return {"outcome": "cancelled"}
                if time.monotonic() >= enter_by:
                    break
                sleep(poll)
        while checking and state in DATA_CHECKING_STATES:
            if job.cancelled and job.delete_files:  # round 10: a member's delete meanwhile (the app deletes it there)
                return {"outcome": "cancelled"}
            if time.monotonic() - started > wait:
                raise QbitError("qBittorrent's recheck took too long")
            sleep(poll)
            row = q.info(job.key) or {}
            state = str(row.get("state") or "")
        q.form("/api/v2/torrents/start", {"hashes": job.key})
    if not until_done:
        row = q.info(job.key) or {}
        return {"outcome": "handed_over", "how": job.how, "qbit_state": row.get("state"),
                "qbit_progress": row.get("progress"), "seconds": round(time.monotonic() - started, 2)}
    while True:  # the engine lets go only once qBittorrent holds it complete and verified
        row = q.info(job.key) or {}
        if float(row.get("progress") or 0) >= 1.0 and row.get("state") in DONE_STATES:
            break
        if job.cancelled:  # round 10: removed meanwhile; the engine no longer waits to let go of it
            return {"outcome": "cancelled"}
        if time.monotonic() - started > wait:
            raise QbitError(f"qBittorrent hasn't finished taking it ({row.get('state')})")
        sleep(poll)
    return {"outcome": "handed_over", "how": job.how, "qbit_state": row.get("state"),
            "qbit_progress": row.get("progress"), "seconds": round(time.monotonic() - started, 2)}
