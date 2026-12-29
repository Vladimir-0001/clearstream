"""The libtorrent 2.0 session behind the API (docs/OPENING-ENGINE.md). Everything libtorrent-specific is here.

One session, bound to the tunnel's interface, with no queue: a Get & play add starts at once. Per torrent, state is
kept under the state dir: ``torrents/<hash>.torrent`` (for the hand-over, and for adopting if the engine is retired),
``resume/<hash>.resume`` (libtorrent resume data, so a restart never downloads a piece twice) and
``meta/<hash>.json`` (category, Play flag, add time).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import tempfile
import threading
import time
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import libtorrent as lt

from opening_engine import (
    API_VERSION,
    FOCUS_MODE,
    adopt,
    carry,
    dhtstate,
    handover,
    headers,
    held,
    lease,
    leftover,
    logs,
    plan,
    trackers,
    unsafe,
    vpn,
    warm,
    written,
)
from opening_engine.errors import Conflict, NoMetadata, Unknown, VpnDown

log = logging.getLogger("opening_engine")

TICK = 0.5
TICK_GATED = 0.1  # fast tick only while an active opening focus gate is engaged (lifts within ~50 ms of ready)
# Bug #89, a press that waited 30 min on a full drive (docs/OPENING-ENGINE.md "A full drive ends the press"): a copy
# whose writes failed for want of space downloads again once its drive has this much room (or room for what is left).
DISK_ROOM = 64 * 1024 * 1024
DISK_HEAL_AFTER = 5.0  # s after the last failed write before the tick looks for room (a full drive never flaps faster)
DISK_FULL_ERRNOS = (28, 122)  # ENOSPC, EDQUOT
DISK_ERROR_HOLD = 2.0  # s a failed write must still stop the copy before ``info`` says "error" (one blip ends no press)
GUARD_WAIT = 0.05  # bugfinder #167: the longest one wait for an alert while a guard waits for its file list
TOP_PRIORITY = 7  # libtorrent's top piece priority, the one ``set_piece_deadline`` gives (``Engine._raise``)
GATE_MAX_S = 25.0  # s: safety cap on the opening focus gate (e.g. incomplete swarm where no peer has piece 0)
RESUME_EVERY = 60.0
HANDOVER_RETRY = 60.0
DHT_SEED_ONCE = 5.0  # day 30 (the desk's review of #359): one add of the known nodes per rebind, not one per socket
ADOPT_MOVE_WAIT = 1.0  # s an adopt's answer waits for its move (under the app's 2 s bound on the call)
FRESH_WAIT = 30.0  # round 5: s an adopted finished warm waits for resume data at its new path (``Engine._fresh``)
WARM_RESUME_GRACE = 2.5  # s: fallback to _fresh() if an in-place adopted finished warm transfers nothing
WARM_SPEED_GRACE = carry.WARM_SPEED_GRACE  # s: the capped warm's rate carried across an in-place adopt (carry.py)
# Riptide Neon r3 review: while the warm's peak is carried, ``carry.reading`` decides what info() reports (the formula
# and its reasons live there, with no libtorrent, so a deterministic test covers it everywhere).
CARRY_SHARE = carry.CARRY_SHARE
CARRY_MATCH = carry.CARRY_MATCH
SERVE_UNWRITTEN = "CLEARSTREAM_ENGINE_SERVE_UNWRITTEN"  # bug #84's off switch: "1" serves had = hash passed
UNWRITTEN_WARN = 5.0  # bug #84: s a had piece may sit unwritten before one warning (a write normally lands in ms)
# Always-on fast-opening session settings: short per-peer queues, partial-piece priority, fast peer connect burst,
# quick snubbing of stalled peers, and keeping seeders connected across the opening focus gate's lift.
FAST_OPENING: dict[str, Any] = {
    "close_redundant_connections": False,  # True: disconnecting seeds at the opening gate's lift stalled continuation
    "strict_end_game_mode": False,  # True: duplicate slow-peer opening blocks before every last block is requested
    "prioritize_partial_pieces": True,  # False: finish partial opening pieces instead of scattering across new ones
    "whole_pieces_threshold": 2,  # 20: stripe 4-32 MiB opening pieces across all fast peers
    "request_queue_time": 1,  # 3: slow peers hoard 3x fewer blocks, fast peers pivot at once to opening deadlines
    "request_timeout": 10,  # 60: snub silent/stalled peers 6x sooner
    "piece_timeout": 5,  # 20: mark stalled piece holders slow 4x sooner
    "min_reconnect_time": 5,  # 60: re-dial dropped peers within seconds instead of waiting a full minute
    "connection_speed": 100,  # 30: connect to swarm peers in a burst at press time
    "torrent_connect_boost": 100,  # 30
    "smooth_connects": False,  # True: burst outgoing peer dials immediately at press time
    "max_out_request_queue": 1500,  # 500: room for end-game duplicate block requests
    "max_queued_disk_bytes": 4 * 1024 * 1024,  # 1 MiB: avoid write-queue backpressure on 10-20 MB/s swarms
}
# The greedy layer (docs/OPENING-ENGINE.md "The greedy layer", 1 and 2), CLEARSTREAM_ENGINE_GREEDY=1. Kept for
# backwards compatibility; most knobs are now part of FAST_OPENING, leaving the tighter peer_timeout opt-in.
GREEDY: dict[str, Any] = {
    **FAST_OPENING,
    "peer_timeout": 30,  # 120
}


def _with_info(atp: Any, handle: Any) -> None:
    """Round 5 (found on real libtorrent 2.0.11): resume data saved without ``save_info_dict`` (every save here) has no
    info dictionary, so a torrent added again from it (a tunnel change's ``_readd_all``, an adopt's fresh handle, a
    restart) had no metadata: no file list (``files`` answered []) until peers sent it again. The old handle's own
    metadata goes with it."""
    if atp.ti is None and handle.is_valid() and handle.status().has_metadata:
        atp.ti = handle.torrent_file()


def _checked_info(raw: bytes | None, key: str) -> Any | None:
    """Round 6 (the desk's MINOR): the state folder's .torrent as libtorrent's ``torrent_info``, or None when there is
    none, libtorrent refuses it (it passed ``adopt``'s own bencode check), or it is another torrent's (its info hash
    isn't ``key``): never an exception out of a restart, never another torrent's metadata on this one's resume."""
    if not raw:
        return None
    try:
        ti = lt.torrent_info(lt.bdecode(raw))
    except Exception:  # noqa: BLE001 - a refused dict raises RuntimeError; bdecode's None, Boost's ArgumentError
        return None
    return ti if str(ti.info_hash()).lower() == key.lower() else None


def _inside(path: str, root: str) -> bool:
    """``path`` is ``root`` or under it (round 9, the desk's NIT: ``startswith`` also took ``/downloads2``)."""
    real, top = os.path.realpath(path), os.path.realpath(root)
    return os.path.commonpath([real, top]) == top


def _pads(ti: Any | None) -> list[bool] | None:
    """Round 6 (the desk's MINOR): which of libtorrent's files are pad files, as libtorrent itself decides (BEP 47's
    ``attr`` "p", BitComet's ``_____padding_file_`` names, the pads it adds to a v2 torrent): the files qBittorrent,
    on libtorrent too, never lists (``handover.qbit_ids``). None without metadata."""
    if ti is None:
        return None
    fs = ti.files()
    return [bool(fs.file_flags(i) & lt.file_storage.flag_pad_file) for i in range(fs.num_files())]


def _programs(ti: Any | None) -> frozenset[int]:
    """Bugfinder #167: the file indexes of program and script files (``unsafe.is_program``), never downloaded.
    Empty without metadata. A file whose name can't be read counts as one: the guard stays shut on it (never a
    shrug that lets it through), and no caller (the tick among them) fails on it."""
    if ti is None:
        return frozenset()
    fs = ti.files()
    return frozenset(i for i in range(fs.num_files()) if _program_at(fs, i))


def _program_at(fs: Any, i: int) -> bool:
    try:
        return bool(unsafe.is_program(fs.file_path(i)))
    except Exception:  # noqa: BLE001 - a name that can't be read: never downloaded either
        return True


def _mask(ti: Any | None, prios: list[int]) -> list[int]:
    """File priorities with every program file at 0 (short lists padded with libtorrent's default, 4). Unchanged when
    the torrent has none, or without metadata."""
    progs = _programs(ti)
    if not progs:
        return list(prios)
    n = ti.files().num_files()
    out = [*list(prios)[:n], *[4] * max(0, n - len(prios))]
    for i in progs:
        out[i] = 0
    return out


def _guard_add(atp: Any, warm: bool = False) -> bool:
    """Bugfinder #167, before any ``add_torrent``: with the file list known, its program files start at 0; without
    it, the add asks for nothing (upload mode) until ``Engine._guard`` has seen the file list. True: the guard must
    lift that upload mode (it set it). A warm's upload mode is its own (set at its add, lifted by its shaping), never
    the guard's to lift. Anything else with its file list asks again: resume data keeps the upload mode it was saved
    in, so a Play magnet saved before its file list would otherwise come back from a restart (or a re-add) asking
    for nothing, for good."""
    if atp.ti is not None:
        progs = _programs(atp.ti)
        if progs:
            atp.file_priorities = _mask(atp.ti, list(atp.file_priorities))
        if not warm:
            atp.flags &= ~lt.torrent_flags.upload_mode
        return False
    atp.flags |= lt.torrent_flags.upload_mode
    return not warm


@dataclass
class Config:
    downloads: str = "/downloads"
    state: Path = Path("/state")
    torrent_interface: str = "tun0"
    torrent_port: int = 6882  # qBittorrent has 6881 in the same namespace
    # A forwarded port (AirVPN): the port trackers and the DHT are told, when the VPN's public port isn't the listen
    # port. 0: the listen port itself (a forward to the same port, or none).
    announce_port: int = 0
    trackers: list[str] = field(default_factory=list)  # the curated list (trackers.txt), appended per trackers.py
    dht: bool = True
    dht_state: bool = True  # day 30: the DHT's known nodes kept across restarts and tunnel changes (dhtstate.py)
    greedy: bool = False  # the greedy layer's settings (GREEDY); phase 4 measures them on against off
    qbit: handover.Qbit | None = None  # None: no automatic hand-over (the prototype, tests)
    sysfs: Path = Path("/sys/class/net")


LOCATE_RETRY_S = 1.0  # #168: a header walk waiting for its bytes looks again this often


@dataclass
class Entry:
    handle: Any
    category: str
    added_on: int
    play: bool
    added_at: float = field(default_factory=time.monotonic)  # this run's monotonic time of the add (the log)
    save_path: str = ""
    trackers_pending: bool = False  # a magnet naming trackers: the curated ones wait for the metadata (trackers.py)
    windows: dict[int, plan.Focus] = field(default_factory=dict)  # round 2: one focus window per file
    # Day 29: accepted file selection, bounded by the known file vector. libtorrent's getter can lag its setter
    # until disk completion; a handle swap must carry intent even before that completion. None: no selection here.
    priority_intent: list[int] | None = None
    told: bool = False  # the app has focused it: the engine's own guess never comes back
    deadlines: plan.Deadlines = field(default_factory=plan.Deadlines)
    completion_on: int = 0
    job: handover.Job | None = None
    claim: handover.Claim = field(default_factory=handover.Claim)  # day 28: one hand-over thread at a time
    handover_after: float = 0.0
    handover_note: str = ""
    handover_prios: list[tuple[list[int], int]] = field(default_factory=list)  # concurrent filePrio during handover
    lock: threading.Lock = field(default_factory=threading.Lock)
    warm: lease.Warm | None = None  # day 28, the greedy layer's warm (lease.py): in no list, gone when its lease ends
    # Round 5: an adopted warm that was finished waits for a fresh handle (``Engine._fresh``) on resume data naming
    # this save path (a realpath; "" none), until ``fresh_until`` (monotonic)
    fresh: str = ""
    fresh_until: float = 0.0
    adopted_to: str = ""  # round 7: the save path (a realpath) its adopt took it to, a warm no more
    redial: bool = False  # round 10: resumed after a pause; the tick adds it again so it dials its peers at once
    holds: dict[int, held.Held] = field(default_factory=dict)  # day 30 Riptide r6: each file's held opening piece
    # #168: each file's index as its own headers tell it (headers.locate; None: nothing to change), when to look again
    # while the bytes it needs aren't proved, and the pieces proved for that read (written.piece_proof)
    located: dict[int, headers.Located | None] = field(default_factory=dict)
    locate_at: dict[int, float] = field(default_factory=dict)
    proved: set[int] = field(default_factory=set)
    gated: bool = False  # opening focus gate active: pieces outside the active opening(s) sit at priority 0
    gated_since: float = 0.0  # monotonic time the current gate window began
    gated_pieces: frozenset[int] = frozenset()  # opening pieces currently kept wanted by the gate
    gate_file_prios: list[int] | None = None  # intended file priorities snapshot while gated (for resume-restored)
    gate_used: float = 0.0  # cumulative seconds spent gated for this copy (capped at GATE_MAX_S)
    warm_shaped_at: float = 0.0  # monotonic time warm shaping lifted upload_mode
    warm_rate: int = 0  # recent active warm download rate (bytes/s), frozen when warm hits cap
    warm_last_done: int = 0  # total_wanted_done last seen while warm was actively fetching
    warm_stalled_since: float = 0.0  # monotonic time warm sat at 0 B/s without progress before cap
    warm_speed_grace: int = 0  # carried warm rate (bytes/s) reported briefly after capped in-place adopt
    warm_speed_until: float = 0.0  # monotonic expiry for warm_speed_grace
    warm_ticks: carry.Ticks = field(default_factory=carry.Ticks)  # the payload counter's clusters since the adopt
    warm_adopt_at: float = 0.0  # monotonic time of the capped in-place adopt (the clusters' zero)
    warm_track_until: float = 0.0  # r5: monotonic end of the counter's tracking (carry.CARRY_TRACK after the adopt)
    warm_resume_check: float = 0.0  # monotonic deadline to confirm in-place adopted finished warm resumed
    # Bug #84 (24 Dec): pieces libtorrent calls had (hash passed) while their blocks are still being written,
    # with the monotonic time ``piece_states`` first saw each; ``unwritten_waits`` counts those that later landed
    unwritten: dict[int, float] = field(default_factory=dict)
    unwritten_waits: int = 0
    unwritten_warned: set[int] = field(default_factory=set)  # pieces whose UNWRITTEN_WARN line is out
    # #84, the last piece: pieces had at or after the seed transition, until proven written (written.py)
    written: Any = None
    warm_resume_done: int = 0  # total_wanted_done at adopt_warm() time
    warm_resume_payload: int = 0  # monotonic total_payload_download at adopt_warm() time
    warm_resume_path: str = ""  # realpath(save_path) for fallback _fresh() if in-place adopt stalls
    # A failed write (libtorrent's file_error_alert): "disk_full" (no space, over quota) or "broken" (any other
    # write error: this copy can't be written here), since the monotonic time of the latest such alert
    disk_error: str = ""
    disk_error_at: float = 0.0
    disk_error_since: float = 0.0  # this episode's first alert (the heal's log line)
    # Bugfinder #167: a magnet added (or swapped) before its file list sits in upload mode, so nothing is fetched,
    # until ``_guard`` has set its program files to 0 on the metadata; then the guard lifts upload mode.
    guard_lift: bool = False
    # The handle ``_shut`` last asked libtorrent to put every program file at 0 for (one job per handle, read back).
    guard_asked: Any = None

    # Under the engine lock, one slot per request on this handle. Even an ordinary save
    # owes us an alert before the next flush can complete. A swap retires the whole queue.
    saves: deque[threading.Event | None] = field(default_factory=deque)

    def finish_save(self, *, failed: bool = False) -> None:
        if self.saves and (event := self.saves.popleft()) is not None:
            if failed:
                event.failed = True  # type: ignore[attr-defined]
            event.set()

    def cancel_saves(self) -> None:
        while self.saves:
            self.finish_save(failed=True)


class Engine:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        for sub in ("torrents", "resume", "meta"):
            (cfg.state / sub).mkdir(parents=True, exist_ok=True)
        self._lock_file = adopt.hold_lock(cfg.state)  # one engine per state folder; the retire command waits for it
        self.kill = vpn.KillSwitch()
        self.ses = lt.session(self._settings())
        self.ses.pause()  # nothing moves until the kill switch has seen the tunnel up
        self.lock = threading.RLock()
        self.entries: dict[str, Entry] = {}
        self._stopping = False  # round 5: ``shutdown`` has begun (its alert pump never re-adds a torrent: ``_fresh``)
        self._last_resume = time.monotonic()
        self._announce_due: list[float] = []  # re-announces after the tunnel came back (``_tick``)
        self._dialled: dict[str, set[tuple[str, int]]] = {}  # per torrent, the peers we connected out to lately
        self._peers_at = 0.0
        self.parked: dict[str, adopt.Decision] = {}  # held back at start (adopt.decide "wait"), decided again later
        self._parked_at = time.monotonic()
        # Round 10 (the desk's MAJOR): a hand-over a restart cut short, being finished in qBittorrent (no entry, not
        # parked): its job, so a member's delete can cancel it (``_remove_finishing``)
        self._finishing: dict[str, handover.Job] = {}
        # Round 10 (the desk's MAJOR): one thread pops and dispatches libtorrent's alerts at a time (an alert is valid
        # only until the next ``pop_alerts``), even when shutdown's join of a busy tick times out
        self._alerts_lock = threading.Lock()
        self._stop = threading.Event()
        # #84, the last piece (written.py): alert batches popped so far, the hash thread's wake-up, Entry.written
        self._pops = 0
        self._wake = threading.Event()
        self._written_lock = threading.Lock()
        # Day 28 ("Slow first lookups"): the trackers' and DHT routers' names kept resolved while the tunnel is up
        self.warmer = warm.Warmer(warm.hosts(cfg.trackers, warm.DHT_BOOTSTRAP if cfg.dht else ()))
        # Day 30 (dhtstate.py): the DHT nodes known last run, added back when a listen socket comes up; the node
        # count logged 30 s and 120 s after the tunnel comes up, so the warm-up is measured in production
        self._dht_file = cfg.state / dhtstate.FILE
        self._dht_known = dhtstate.load(self._dht_file) if cfg.dht and cfg.dht_state else []
        self._dht_seeded = -DHT_SEED_ONCE  # monotonic time of the last _dht_seed
        self._dht_saved_at = time.monotonic()
        self._dht_report: list[tuple[float, int]] = []  # (when, seconds after the tunnel came up)
        # Day 37 (leftover.py): the folders this run's deletes with files left behind ("Directory not empty")
        self.leftovers = leftover.Leftovers(cfg.downloads)
        if self._dht_known:
            log.info("dht: %d nodes known from the last run", len(self._dht_known))
        self._restore()
        self._thread = threading.Thread(target=self._loop, name="engine-loop", daemon=True)
        self._thread.start()
        threading.Thread(target=self._warm_loop, name="engine-warm", daemon=True).start()
        threading.Thread(target=self._hash_loop, name="engine-hash", daemon=True).start()

    def _warm_loop(self) -> None:
        while not self._stop.wait(5.0):
            try:  # (desk review: one odd name never ends the warming for good)
                if self.kill.up and self.warmer.due(time.monotonic()):
                    failed = self.warmer.tick(time.monotonic())
                    if failed:
                        log.warning("names not resolved: %s", ", ".join(failed[:12]))
            except Exception:
                log.exception("name warming failed; trying again next round")

    def _settings(self) -> dict[str, Any]:
        iface, port = self.cfg.torrent_interface, self.cfg.torrent_port
        return {
            "listen_interfaces": f"{iface}:{port}",
            "outgoing_interfaces": iface,  # never another interface, even if gluetun's firewall were off
            "enable_dht": self.cfg.dht, "enable_lsd": False, "enable_upnp": False, "enable_natpmp": False,
            "dht_bootstrap_nodes": ",".join(warm.DHT_BOOTSTRAP),  # day 28: qBittorrent's routers, not one
            "user_agent": "clearstream-engine/0.1",
            "alert_mask": lt.alert_category.error | lt.alert_category.status | lt.alert_category.storage
            | (lt.alert_category.peer | lt.alert_category.connect if os.environ.get("CLEARSTREAM_ENGINE_DEBUG") else 0),
            "connections_limit": 200,
            "active_downloads": -1, "active_seeds": -1, "active_limit": -1,
            "aio_threads": 4, "hashing_threads": 2,
            "validate_https_trackers": True,
            # Every tracker of every tier, at once: the curated list's ten are one UDP packet each, and Get & play
            # wants every peer any of them knows (libtorrent's defaults stop at the first that answers).
            "announce_to_all_trackers": True, "announce_to_all_tiers": True,
            **({"announce_port": self.cfg.announce_port} if self.cfg.announce_port else {}),
            **FAST_OPENING,
            **(GREEDY if self.cfg.greedy else {}),
        }

    # --- state on disk ---
    def _path(self, sub: str, key: str, ext: str) -> Path:
        return self.cfg.state / sub / f"{key}.{ext}"

    def _qbit_row(self, key: str) -> tuple[dict[str, Any] | None, bool]:
        """qBittorrent's row for ``key`` and whether qBittorrent could be asked at all."""
        if self.cfg.qbit is None:
            return None, False
        try:
            self.cfg.qbit.login()
            return self.cfg.qbit.info(key), True
        except handover.QbitError as exc:
            log.warning("qBittorrent unreachable for the restart's check: %s", str(exc)[:200])
            return None, False

    def _restore(self) -> None:
        """After a restart, each torrent of the state folder as ``adopt.decide`` says (resume, recheck, forget, finish
        a hand-over, or wait for qBittorrent)."""
        for key in adopt.keys(self.cfg.state):
            self._adopt_safely(key, retry=False)

    def _adopt_safely(self, key: str, *, retry: bool = True) -> None:
        """``_adopt``; round 6: one torrent's state never stops the engine's start (a crash loop that serves no copy) or
        a tick's retry of the parked: it waits, its state and files kept, tried again every minute."""
        failed = adopt.Decision("wait", "its restore failed")
        was = self.parked.get(key)
        try:
            self._adopt(key, retry=retry)
        except Exception as exc:  # noqa: BLE001 - logged by type: its text may hold a path (the desk's NIT)
            if was != failed:  # (said once, not every minute)
                log.error("restart: %s not restored (%s); it waits", key[:8], type(exc).__name__)
            with self.lock:
                # Round 10 (the desk's MINOR): parked again only while it is the record this try started from and no
                # live copy: a member's delete meanwhile (it took the record and the state) is never undone
                if self.parked.get(key) is was and key not in self.entries:
                    self.parked[key] = failed

    def _adopt(self, key: str, *, retry: bool = False) -> None:
        """One torrent of the state folder, at the engine's start or (``retry``) a parked one's minute retry."""
        if key in self.entries:
            # Round 7 (the desk's MAJOR 2): the copy is live already (the app added it again meanwhile: a parked copy
            # is unlisted, so a press or a warm can add it). Only the parked record goes; nothing live is touched.
            self.parked.pop(key, None)
            return
        # Round 9 (the desk's MAJOR): the parked record this retry started from, by identity. It stays parked until
        # the add; every step that acts (forget, park again, a hand-over, the add) does so under the lock and only
        # while it is still that same record. A member's delete meanwhile (``_remove_parked``, during the qBittorrent
        # call below) took the record and the state, and this retry then does nothing: a delete is never undone.
        seen = self.parked.get(key)

        def still() -> bool:  # (under self.lock; round 10: and never once shutdown has begun)
            return key not in self.entries and self.parked.get(key) is seen and not self._stopping

        local = adopt.read_local(self.cfg.state, key)
        if local.meta.get("warm"):  # day 28: a warm never outlives the engine run that held it (lease.py)
            if retry:
                # Round 7: a retry never deletes files. A warm's state with no entry is no copy of this run's; the
                # next start removes it (``_drop_warm``), as any warm of a run before.
                with self.lock:
                    if still():
                        self.parked.pop(key, None)
                return
            self._drop_warm(key, local)
            return
        row, known = self._qbit_row(key)
        decision = adopt.decide(local, row, qbit_known=known)
        decided = decision
        again = seen == decided
        if not again:  # a parked one is decided again every minute: said once
            log.info("restart: %s %s (%s)", key[:8], decision.action, decision.why)
        meta = local.meta
        if decision.action in ("forget", "drop", "finish_handover", "wait"):
            with self.lock:
                if not still():
                    # Round 8 (the desk's NIT): the app added it again during the qBittorrent check above (it is the
                    # copy, its state its own); round 9: or a member's delete took it. Nothing from here.
                    if key in self.entries:
                        self.parked.pop(key, None)
                    return
                if decision.action == "wait":
                    self.parked[key] = decision
                    return
                if decision.action != "finish_handover":
                    self.parked.pop(key, None)
                    adopt.forget(self.cfg.state, key)
                    return
                # (its hand-over goes on in qBittorrent; a failure parks it again.) Round 10 (the desk's MAJOR): its
                # job is kept, so a member's delete cancels it (``_remove_finishing``) instead of answering "not found"
                job = handover.Job(key, local.torrent or b"", local.save_path or self.cfg.downloads,
                                   str(meta.get("category") or ""), local.unwanted, decision.how,
                                   pads=_pads(_checked_info(local.torrent, key)))  # round 6: libtorrent's pad files
                self.parked.pop(key, None)
                self._finishing[key] = job
        if decision.action == "finish_handover":  # qBittorrent lists it, so the .torrent isn't added again
            try:
                threading.Thread(target=self._finish_hand_over, args=(key, job), daemon=True).start()
            except RuntimeError:  # (no thread: parked again, tried next minute)
                with self.lock:
                    if self._finishing.get(key) is job:
                        del self._finishing[key]
                        self.parked[key] = decided
            return
        if decision.action == "resume":
            try:
                atp = lt.read_resume_data(local.resume_raw)
            except RuntimeError as exc:  # libtorrent's own reading refused what bdecode took: from the .torrent
                log.warning("resume data refused: %s %s", key[:8], type(exc).__name__)  # (its text may hold a path)
                if local.torrent is None:
                    with self.lock:
                        if still():
                            self.parked.pop(key, None)
                            adopt.forget(self.cfg.state, key)
                    return
                decision = adopt.Decision("recheck", "resume data refused by libtorrent")
            else:
                if atp.ti is None:  # round 5: as ``_with_info``, from its .torrent (round 6: only one libtorrent
                    atp.ti = _checked_info(local.torrent, key)  # takes, of this hash; else from peers, as before)
                # Never restore gated piece-priority zeros from resume data (file_priorities carries pack selection).
                atp.piece_priorities = []
        if decision.action == "recheck":
            ti = _checked_info(local.torrent, key)
            if ti is None:
                # Round 6 (the desk's MINOR): a .torrent libtorrent refuses (or another torrent's) and no usable
                # resume data. Before, the parse raised out of the engine's start: a crash loop, no family copy
                # served. It waits instead, its state and files kept, decided again every minute.
                with self.lock:
                    if not still():
                        return  # (round 9: deleted or added meanwhile)
                    if not again:
                        log.warning("restart: %s waits: libtorrent refuses its .torrent and resume data", key[:8])
                    self.parked[key] = decided  # (the same decision next minute: said once)
                return
            atp = lt.add_torrent_params()
            atp.ti = ti
            atp.save_path = local.save_path or self.cfg.downloads
            atp.flags &= ~lt.torrent_flags.paused  # libtorrent's default flags pause it (resume data keeps its own)
            self._curated(atp)  # resume data keeps the trackers it had; a bare .torrent needs them again
        atp.flags &= ~lt.torrent_flags.auto_managed
        if meta.get("play"):  # (the desk's review: a Play copy, an adopted warm too, stays sequential after a restart)
            atp.flags |= lt.torrent_flags.sequential_download
        with self.lock:
            if not still():
                # Round 7: the app's add came first while this was decided: that one is the copy. Round 9 (the desk's
                # MAJOR): or a member's delete took the parked record and the state: never added back from the state
                # read before the delete.
                if key in self.entries:
                    self.parked.pop(key, None)
                else:
                    log.info("restart: %s not restored: deleted meanwhile, or shutting down", key[:8])
                return
            self.parked.pop(key, None)
            lift = _guard_add(atp)  # bugfinder #167: program files at 0, or nothing asked before the file list
            h = self.ses.add_torrent(atp)
            entry = Entry(h, str(meta.get("category") or ""), int(meta.get("added_on") or time.time()),
                          bool(meta.get("play")), save_path=atp.save_path,
                          trackers_pending=bool(meta.get("trackers_pending")), guard_lift=lift)
            self.entries[key] = entry
        if not meta:
            self._save_meta(key, entry)
        if decision.action == "recheck":
            self._save_resume(key, entry)

    def _finish_hand_over(self, key: str, job: handover.Job) -> None:
        """A hand-over a restart cut short: qBittorrent already lists the torrent. Its steps go on there (the recheck,
        the start, the wait for "done"); the engine never loads it again."""
        assert self.cfg.qbit is not None
        try:
            if job.cancelled:
                return  # round 10: deleted before this thread began (``_remove_finishing``): never to qBittorrent
            self.cfg.qbit.login()
            result = handover.hand_over(self.cfg.qbit, job)
            with self.lock:
                # Round 10 (the desk's MAJOR): only while it is still this job: a member's delete took it (and the
                # state) already, and a copy the app added again meanwhile keeps its own state
                if self._finishing.get(key) is job:
                    del self._finishing[key]
                    adopt.forget(self.cfg.state, key)
            log.info("hand-over finished after the restart %s: %s", key[:8], result)
        except handover.QbitError as exc:
            with self.lock:
                # Round 10 (the desk's MAJOR): parked again only while it is this job, not cancelled: before, a
                # delete during the wait (it answered "not found", and the app deleted the copy in qBittorrent) was
                # parked again after the 600 s, and the next retry resumed the deleted copy
                if self._finishing.get(key) is job and not job.cancelled:
                    del self._finishing[key]
                    self.parked[key] = adopt.Decision("wait", f"the hand-over's rest failed: {str(exc)[:120]}")
            log.warning("finishing the hand-over of %s failed; retrying: %s", key[:8], str(exc)[:200])

    def _save_meta(self, key: str, entry: Entry, **extra: Any) -> None:
        # Restore, adopt and hand-over can finish after a delete or same-hash add.
        with self.lock:
            if self.entries.get(key) is not entry:
                return
            data = {"category": entry.category, "added_on": entry.added_on, "play": entry.play,
                    "save_path": entry.save_path, "trackers_pending": entry.trackers_pending, **extra}
            if entry.warm is not None:
                data["warm"] = True  # (kept only so the next start removes its files: ``_drop_warm``)
            self._path("meta", key, "json").write_text(json.dumps(data))

    def _drop_entry(self, key: str) -> None:
        # All callers hold self.lock. No alert for the removed handle can be used again.
        self.entries.pop(key).cancel_saves()

    def _forget(self, key: str) -> None:
        for sub, ext in (("torrents", "torrent"), ("resume", "resume"), ("meta", "json")):
            self._path(sub, key, ext).unlink(missing_ok=True)
        for part in (self.cfg.state / "resume").glob(f"{key}.*.part"):  # round 5: a write cut short (``_write_whole``)
            part.unlink(missing_ok=True)

    @staticmethod
    def _write_whole(path: Path, data: bytes) -> None:
        """``data`` in ``path``, written to a temporary file of its own beside it and renamed (round 4; round 5, the
        desk's MINOR: a unique name, as ``shutdown``'s alert pump on another thread may write the same torrent's at
        once, and a failed write leaves no ``.part`` behind). A reader (``_readd_all``, a restart) never meets a half
        written file."""
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.stem}.", suffix=".part")
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(data)
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    # --- adds and removals ---
    def add(self, *, torrent: bytes | None, magnet: str | None, save_path: str, category: str, play: bool,
            warming: lease.Warm | None = None) -> str:
        """``warming``: day 28, the greedy layer's warm (lease.py), not an ordinary add."""
        if not self.kill.up:
            raise VpnDown
        atp = lt.parse_magnet_uri(magnet) if magnet else lt.add_torrent_params()
        if torrent is not None:
            atp.ti = lt.torrent_info(lt.bdecode(torrent))
        hashes = atp.ti.info_hashes() if atp.ti is not None else atp.info_hashes
        if not hashes.has_v1():  # qBittorrent's libtorrent 1.2 couldn't take it over at completion
            raise ValueError("a v2-only torrent can't be handed over to qBittorrent")
        atp.save_path = save_path or self.cfg.downloads
        if not _inside(atp.save_path, self.cfg.downloads):  # (round 9: not /downloads2)
            raise ValueError("save path outside the downloads folder")
        if warming is not None:  # round 2 (desk NITs): a warm lives only in the warm folder, and only so many at once
            lease.check(atp.save_path, self.cfg.downloads, sum(1 for e in list(self.entries.values()) if e.warm))
        atp.flags &= ~lt.torrent_flags.auto_managed
        atp.flags &= ~lt.torrent_flags.paused
        if play:  # behind the deadlines a Play add fills in order: the longest contiguous buffer
            atp.flags |= lt.torrent_flags.sequential_download
        if warming is not None and (atp.ti is None or warming.pick):
            # Day 28: a warm magnet asks for no piece until it is shaped (its metadata still comes; ``_shape`` lifts
            # this), nor (round 4) a warm whose file the app picks, until its focus names the file
            atp.flags |= lt.torrent_flags.upload_mode
        named = self._curated(atp)
        with self.lock:
            # Day 29 P0 (docs/OPENING-ENGINE.md "Round 11: two adds of one copy at once"): the look for a held torrent
            # and the session's add happen together under the lock (the session is called under it elsewhere too).
            # Before, the look ran first and outside it, so a warm and a Play add of one copy at the same moment both
            # passed it, and libtorrent gave the second the first one's handle: answered "Ok." with no entry (a Play
            # add then waited 20 s unlisted behind a warm), or, when the second took the lock first, its entry built on
            # the first one's handle and flags (a Play entry on a warm's upload-mode handle: a press that downloads
            # nothing).
            held = self.entries.get(str(hashes.v1))
            if held is not None and (warming is not None or held.warm is not None):
                # Day 28 (lease.py): a warm is never added over a torrent, and no add ever takes over a warm's data:
                # the app removes a warm before another add of its copy; one it lost track of is refused here (its
                # lease ends it), so that add goes to qBittorrent.
                raise ValueError("a warm holds this torrent" if held.warm is not None else "this torrent is held")
            # Bugfinder #167: a .torrent's program files start at 0; a magnet asks for nothing until ``_guard`` has
            # its file list (a held copy's own handle comes back unchanged: it was guarded at its own add)
            lift = _guard_add(atp, warm=warming is not None)
            h = self.ses.add_torrent(atp)
            key = str(h.info_hash())
            if held is None:
                entry = Entry(h, category, int(time.time()), play, save_path=atp.save_path,
                              trackers_pending=atp.ti is None and not set(named) <= set(self.cfg.trackers),
                              warm=warming, guard_lift=lift)
                self.entries[key] = entry
                self.parked.pop(key, None)  # round 7 (the desk's MAJOR 2): live now, its parked record goes
                if warming is not None and atp.ti is not None and warming.to_shape:  # a warm .torrent: at once
                    with entry.lock:
                        self._shape(entry, h.torrent_file())
                self._save_meta(key, entry)
                if torrent is not None:
                    self._path("torrents", key, "torrent").write_bytes(torrent)
                self._save_resume(key, entry)
        return key

    def _curated(self, atp: Any) -> list[str]:
        """The curated trackers put on an add as trackers.py says; returns the trackers the add named itself."""
        named = [t.url for t in atp.ti.trackers()] if atp.ti is not None else list(atp.trackers)
        extra = trackers.at_add(curated=self.cfg.trackers, existing=named, is_torrent=atp.ti is not None,
                                private=atp.ti is not None and atp.ti.priv())
        atp.trackers = [*atp.trackers, *extra]
        atp.tracker_tiers = [*atp.tracker_tiers, *[len(named)] * len(extra)]  # the curated ones: one tier after
        return named

    def entry(self, key: str) -> Entry:
        entry = self.entries.get(key.lower())
        if entry is None:
            raise Unknown(key)
        return entry

    def remove(self, key: str, *, delete_files: bool) -> None:
        key = key.lower()
        if key not in self.entries and (self._remove_finishing(key, delete_files=delete_files)
                                        or self._remove_parked(key, delete_files=delete_files)):
            return
        entry = self.entry(key)
        # A hand-over in flight stops, from its claim on (round 4: also before its Job exists); qBittorrent's copy,
        # if it already took one, goes too only with the files.
        entry.claim.cancel(delete_files=delete_files)
        delete_files = delete_files or entry.warm is not None  # a warm's files are nobody's (lease.py)
        with self.lock:
            if self.entries.get(key) is not entry:
                return  # a concurrent delete already removed it, possibly followed by another add
            try:
                # Round 7 (the desk's MAJOR 1): out of ``entries`` and out of the session together, under the lock a
                # swap (``_fresh``, ``_readd_all``) holds first: a swap either ran before (this removes its new
                # handle) or finds the entry gone and adds nothing back. (Not ``entry.lock``: ``_expire_warms`` calls
                # this holding it.)
                self._drop_entry(key)
                if delete_files:
                    self._note_folder(key, entry.handle)
                self.ses.remove_torrent(entry.handle, lt.session.delete_files if delete_files else 0)
            finally:
                # (always: a deleted copy never comes back at the next restart). Round 8 (the desk's MINOR): under
                # the lock too, as ``add`` writes a copy's state, so a press adding the same hash at this moment never
                # has its meta and .torrent deleted
                self._forget(key)

    def _remove_finishing(self, key: str, *, delete_files: bool) -> bool:
        """Round 10 (the desk's MAJOR): a member's delete of a copy whose hand-over a restart is finishing in
        qBittorrent (``_finish_hand_over``: no entry, not parked). Before, it answered "not found"; the app deleted the
        copy in qBittorrent, and the thread, waiting for qBittorrent to finish it, parked it again after 600 s: the next
        retry resumed the deleted copy. Now the job is cancelled (``hand_over`` stops, and never adds it to qBittorrent
        again) and the engine's state goes. The files are qBittorrent's (it lists the copy): the app's delete there
        removes them. False: not such a copy."""
        with self.lock:
            if key in self.entries or (job := self._finishing.pop(key, None)) is None:
                return False
            job.cancelled, job.delete_files = True, delete_files
            self._forget(key)
        log.info("hand-over %s cancelled by a delete", key[:8])
        return True

    def _remove_parked(self, key: str, *, delete_files: bool) -> bool:
        """Round 8: a member's delete of a copy that is parked (no live handle: its restore or its re-add failed,
        retried every minute). Before, it answered "not found", which the delete route skips, and the next retry
        brought the deleted copy back. Now its parked record and state go, and with ``delete_files`` its files, as
        a warm of the last run goes (``_drop_warm``). Not one in a hand-over (its marker): qBittorrent may hold
        those files. False: not such a copy. Round 9 (the desk's MINOR): a hand-over marker (a failed hand-over leaves
        one) no longer makes it undeletable: qBittorrent is asked first, outside the lock. If it lists the hash, or
        can't be asked, only the engine's state goes and the files stay (they may be qBittorrent's); otherwise it
        goes as any parked copy. Either way the delete wins: nothing is left to restore."""
        with self.lock:
            if key in self.entries or key not in self.parked:
                return False
            marked = bool(adopt.read_local(self.cfg.state, key).meta.get("handover"))
        qbit_may_hold = False
        if marked:
            row, known = self._qbit_row(key)
            qbit_may_hold = row is not None or not known
        with self.lock:
            if key in self.entries or key not in self.parked:
                return False  # (live again, or another delete took it, while qBittorrent was asked)
            self.parked.pop(key, None)
            try:
                local = adopt.read_local(self.cfg.state, key)
                ti = _checked_info(local.torrent, key)
                # Round 9 (the desk's MINOR): the resume data's save path, the copy's own after a late move (the
                # meta's can still name the warm folder); the desk's NIT: a parked warm's files go, as any warm's do.
                # Round 10 (the desk's MINOR): ``fsdecode``, as the OS names it (a path that isn't UTF-8 raised here)
                resumed = (local.resume or {}).get(b"save_path")
                save = os.fsdecode(resumed) if isinstance(resumed, bytes) else (local.save_path or self.cfg.downloads)
                delete_files = (delete_files or bool(local.meta.get("warm"))) and not qbit_may_hold
                if delete_files and ti is not None and _inside(save, self.cfg.downloads):
                    try:
                        atp = lt.add_torrent_params()
                        atp.ti, atp.save_path = ti, save
                        atp.flags = (atp.flags | lt.torrent_flags.paused) & ~lt.torrent_flags.auto_managed
                        handle = self._add_handle(atp)
                        self._note_folder(key, handle)
                        self.ses.remove_torrent(handle, lt.session.delete_files)
                    except (RuntimeError, ValueError) as exc:  # (round 10: a path libtorrent can't take, too)
                        log.warning("parked %s: its files not removed: %s", key[:8], type(exc).__name__)
            finally:
                # Round 10 (the desk's MINOR): always, as ``remove`` does: the record is gone, so state left on disk
                # would bring the deleted copy back at the next restart
                self._forget(key)
            log.info("parked %s removed by a delete", key[:8])
            return True

    # --- warms (day 28, lease.py) ---
    def renew(self, keys: list[str], seconds: float) -> list[str]:
        """Each of ``keys`` that is still a warm holds for ``seconds`` more; returns those (the app's look too)."""
        until = time.monotonic() + seconds
        held = []
        for key in keys:
            entry = self.entries.get(key)
            if entry is not None and entry.warm is not None:
                entry.warm.until = until
                held.append(key)
        return held

    @staticmethod
    def _top_name(entry: Entry) -> str:
        """The name a copy's files take in its save path: its files' first path element (a single file's own name),
        or, before its metadata, its name (a magnet's ``dn``); "" when it has none."""
        ti = entry.handle.torrent_file()
        if ti is not None:
            return ti.files().file_path(0).replace("\\", "/").split("/")[0]
        return str(entry.handle.status().name or "")

    def _name_held(self, entry: Entry, save_path: str) -> bool:
        """Day 37 round 3 (the desk's review of #512 r2, MUST): another copy of the engine's in ``save_path``, or
        moving there, has this warm's top name, its files maybe not written yet: two copies in one folder, and a later
        delete with files takes the other's (day 28). Round 4 (the desk's security review of r3, Major 1): never a warm
        at rest (in its own ``.cs-warm/<n>`` folder, shared with nothing; an adoption makes it a listed copy in the
        same locked step), so a warm says nothing about what another account browses. Asked under ``self.lock``."""
        mine = self._top_name(entry)
        if not mine:
            return False
        target = os.path.realpath(save_path)
        for other in list(self.entries.values()):
            if other is entry or other.warm is not None:
                continue
            try:
                wheres = {other.handle.status().save_path, other.save_path, other.adopted_to, other.fresh} - {""}
                if self._top_name(other) == mine and target in {os.path.realpath(w) for w in wheres}:
                    return True
            except RuntimeError:
                return True  # (a handle that can't be read: can't be told apart, refused)
        return False

    def adopt_warm(self, key: str, save_path: str) -> dict[str, Any]:
        """The press took its member's warm: an ordinary Play copy from now on, its storage moved to ``save_path``
        (libtorrent moves it in the background; ``info`` says the new path once it is there), every piece wanted
        again, listed and kept."""
        entry = self.entry(key)
        save_path = save_path or self.cfg.downloads
        if not _inside(save_path, self.cfg.downloads):  # (round 9: not /downloads2)
            raise ValueError("save path outside the downloads folder")
        h = entry.handle
        moving = False
        # Day 37 round 3 (the desk's review of #512 r2, minor 2): under ``self.lock`` too (the engine's lock order), the
        # lock the leftover sweep asks ``_live_folder`` and rmdirs under, so a sweep never empties the folder this move
        # is about to fill (``adopted_to`` is set, and the move asked, before the sweep can look).
        with self.lock, entry.lock:
            # Round 2 (desk MINOR): under the lock _expire_warms holds too, so a lease ending at this moment either
            # removed the warm already (Unknown: the press adds afresh) or finds it adopted and leaves it.
            again = entry.adopted_to == os.path.realpath(save_path)
            if self.entries.get(key) is entry and entry.warm is None and again:
                # Round 7 (the desk's MINOR 3): the same adopt again (the API's run after a handle swap, an app retry)
                # answers as the first did, never 404 for a copy that is the press's own. Round 8 (the desk's NIT): a
                # move done by now is recorded as the first answer's would have been (meta not left on the warm folder)
                moved = os.path.realpath(h.status().save_path) == entry.adopted_to
                if moved and os.path.realpath(entry.save_path) != entry.adopted_to:
                    entry.save_path = save_path
                    self._save_meta(key, entry)
                return {"ok": True, "moved": moved}
            if self.entries.get(key) is not entry or entry.warm is None:
                raise Unknown(key)
            moving = os.path.realpath(save_path) != os.path.realpath(entry.save_path)
            if moving and h.status().has_metadata:
                # Round 2 (desk MINOR): never over files already there (a "remove, keep files" leftover, another
                # release's file of the same name): refused, the warm untouched, and the press adds afresh.
                fs = h.torrent_file().files()
                taken = [i for i in range(fs.num_files()) if os.path.lexists(os.path.join(save_path, fs.file_path(i)))]
                if taken:
                    raise Conflict(f"{len(taken)} of its files already exist in the save path")
            if moving and self._name_held(entry, save_path):
                raise Conflict("another copy of the same name is held")
            pick = entry.warm.pick
            picked = entry.warm.file if pick else None
            st = h.status()
            now = time.monotonic()
            self._note_warm_rate(entry, st, now)
            if st.is_finished:
                close_redundant = bool(self.ses.get_settings().get("close_redundant_connections", True))
                if st.num_peers > 0 and not close_redundant:
                    # Slice 2: under close_redundant_connections=False, live peers stay connected across
                    # the warm cap. Lift priorities in-place without dropping seeders via _fresh(), and
                    # keep a short fallback check in _tick() in case peers disconnect or refuse requests.
                    entry.warm_resume_check = now + WARM_RESUME_GRACE
                    entry.warm_resume_done = st.total_wanted_done
                    entry.warm_resume_payload = int(getattr(st, "total_payload_download", 0) or 0)
                    entry.warm_resume_path = os.path.realpath(save_path)
                    if entry.warm_rate > 0:
                        entry.warm_speed_grace = entry.warm_rate
                        entry.warm_speed_until = now + WARM_SPEED_GRACE
                        entry.warm_ticks = carry.Ticks()
                        entry.warm_adopt_at = now
                        entry.warm_track_until = now + carry.CARRY_TRACK
                else:
                    # Round 4 (found on real libtorrent): a warm whose opening was all in was "finished" and
                    # lost all peers; libtorrent then never dialled a known seed again. Re-add from resume
                    # data on the tick thread so it dials at once.
                    entry.fresh = os.path.realpath(save_path)
                    entry.fresh_until = now + FRESH_WAIT
            entry.warm = None
            entry.completion_on = 0
            entry.adopted_to = os.path.realpath(save_path)  # round 7: a repeated adopt answers ok
            # Day 30 Riptide r6 (docs/OPENING-ENGINE.md "Day 30: Riptide round 6"): the press's copy is a Play copy
            # from now on, as a Play add is: sequential behind its deadlines, and kept so by a swap or a restart (meta
            # "play"). A warm is added with play false, so 33 of round 5's 34 first copies fetched by rarest-first;
            # the rig: the opening 2.7 s sooner. A warm never adopted stays as it was, taking no bandwidth in order.
            h.set_flags(lt.torrent_flags.sequential_download)
            entry.play = True
            entry.holds.clear()  # (the desk's review: a hold is timed from the press, never from the warm's focus)
            # A pick warm's file is the app's to name (round 4): adopted before its metadata, the engine's own guess
            # (the largest file, another episode of the pack) would only take bandwidth until the app's focus.
            entry.told = entry.told or pick
            if st.has_metadata:
                # Every piece back to libtorrent's default; round 4: for a warm whose file the app picked (a pack's
                # episode), only that file, every other at 0: the selection the press itself makes for a Get & play
                # of one episode (watch.select_pack_files, ``only``), so it never fetches another episode meanwhile.
                # If a pick warm is adopted before its episode was named (picked is None), zero piece priorities
                # synchronously BEFORE unsetting upload_mode so libtorrent's network thread never requests unselected
                # pack episodes while prioritize_files() is still queued on the disk thread.
                ti = h.torrent_file()
                n = ti.num_files()
                if pick and picked is None:
                    priorities = [0] * n
                    h.prioritize_files(priorities)
                    h.prioritize_pieces([0] * ti.num_pieces())
                else:  # (bugfinder #167: never a program file, picked or not)
                    priorities = _mask(ti, [4 if picked is None or i == picked else 0 for i in range(n)])
                    wanted_pcs = self._wanted_pieces(ti, priorities)
                    h.prioritize_files(priorities)
                    # Lift warm piece-priority zeros synchronously so libtorrent resumes requesting on
                    # connected peers immediately instead of waiting for disk-thread file-priority propagation.
                    h.prioritize_pieces([4 if p in wanted_pcs else 0 for p in range(ti.num_pieces())])
                entry.priority_intent = priorities  # whole selection supersedes earlier per-file requests
                entry.guard_asked = h  # (bugfinder #167: that one call is the guard's: every program file in it is 0)
            # A warm magnet waits in upload mode until it is shaped; adopted before its metadata, nothing shapes it
            # any more, so the mode goes here (after any pick-warm zeroing above so no unselected pieces leak).
            # Bugfinder #167: before its metadata, or before its program files' 0s read back (``_shut``), ``_guard``
            # lifts it instead.
            if st.has_metadata and self._shut(entry, h, h.torrent_file()):
                h.unset_flags(lt.torrent_flags.upload_mode)
            else:
                entry.guard_lift = True
            if moving:
                # fail_if_exist (round 2): a file that appeared since the check above is never replaced; the move
                # fails and the copy stays where it was, still whole.
                h.move_storage(save_path, lt.move_flags_t.fail_if_exist)
        self._save_meta(key, entry)  # (not a warm any more: kept, listed, handed over as any Play copy)
        self._save_resume(key, entry)
        # Round 2 (desk NIT): the answer waits a moment for the move (a rename on one disk), so the app needs no polling
        # of the shared read cache; "moved" false: still under way (or refused by fail_if_exist), the copy is whole.
        def there() -> bool:
            return os.path.realpath(h.status().save_path) == os.path.realpath(save_path)

        deadline = time.monotonic() + ADOPT_MOVE_WAIT
        while moving and not there() and time.monotonic() < deadline:
            time.sleep(0.02)
        moved = not moving or there()
        if moved:
            entry.save_path = save_path
            self._save_meta(key, entry)
            if entry.fresh:
                # (still moving: ``_alert`` asks for it at the storage_moved_alert instead)
                self._save_resume(key, entry, lt.save_resume_flags_t.flush_disk_cache)
        if not entry.fresh:
            self._refresh(entry)
        return {"ok": True, "moved": moved}

    def _fresh(self, key: str, entry: Entry, buf: bytes, saved: str) -> None:
        """Round 5 (the desk's M1, M2): on the tick thread, at a resume alert of an adopted finished warm: its torrent
        out and in again from that resume data (no recheck), once, if the data names the new save path. Skipped, and
        never tried again, unless the copy is still this engine's own entry, outside a hand-over, with a valid handle:
        a copy the router dropped (its files perhaps qBittorrent's by now) never comes back as a ghost handle."""
        if time.monotonic() > entry.fresh_until:
            # Round 6 (the desk's MINOR: FRESH_WAIT said "gives up" but a late save at the new path still swapped,
            # minutes into the film): past it, given up whatever this save names
            entry.fresh = ""
            log.info("adopt %s: no fresh resume data in time; the handle stays", key[:8])
            return
        if os.path.realpath(saved) != entry.fresh:
            return  # an earlier save's answer, from the warm folder: the move's own save comes next
        if self._stopping:
            return  # (``shutdown``'s own alert pump, on another thread: the session is paused for the exit)
        with self.lock, entry.lock:  # (``remove`` takes self.lock to drop the entry; the hand-over claims under it)
            entry.fresh = ""
            if (self.entries.get(key) is not entry or entry.claim.busy or entry.warm is not None or self._stopping
                    or not entry.handle.is_valid()):  # (round 7, the desk's NIT: ``_stopping`` under the lock too)
                log.info("adopt %s: the fresh handle skipped (no longer the engine's own copy)", key[:8])
                return
            self._ungate(key, entry, redial=False)
            try:
                atp = lt.read_resume_data(buf)
            except RuntimeError as exc:  # the old handle stays, untouched
                log.warning("adopt %s: fresh resume data refused: %s", key[:8], type(exc).__name__)
                return
            # Round 6 (the desk's MINOR): a copy paused meanwhile (a member's pause, the race's reserve) stays paused,
            # as ``_readd_all`` keeps it; before, the swap always unpaused it. Not one libtorrent paused on an error.
            st = entry.handle.status()
            paused = bool(st.flags & lt.torrent_flags.paused) and not st.errc.value()
            atp.flags &= ~lt.torrent_flags.auto_managed
            atp.flags = atp.flags | lt.torrent_flags.paused if paused else atp.flags & ~lt.torrent_flags.paused
            atp.flags &= ~lt.torrent_flags.upload_mode
            # Never carry a warm's [4..0] piece-priority map from resume data onto an adopted handle.
            atp.piece_priorities = []
            _with_info(atp, entry.handle)
            if not self._swap(key, entry, atp, saved, paused, "adopt"):
                return
            if os.path.realpath(entry.save_path) != os.path.realpath(saved):
                entry.save_path = saved  # (a move that ended after the adopt's answer)
                self._save_meta(key, entry)
        if not paused and entry.handle.is_valid():
            with contextlib.suppress(RuntimeError):
                self._announce(key, entry)  # redial remembered peers at once on the fresh handle
        log.info("adopt %s: a fresh handle for the adopted copy", key[:8])

    def _swap(self, key: str, entry: Entry, atp: Any, save_path: str, paused: bool, what: str) -> bool:
        """Round 8 (the desk's MAJOR: one swap for ``_fresh`` and ``_readd``, so the two never drift): ``entry``'s
        torrent out of libtorrent and in again from ``atp``, under the engine's and the entry's locks (the caller
        holds them). The old handle is gone once it is removed (libtorrent holds one per hash), so an add that fails
        is tried again from its metadata, its data on disk checked (``_recheck_handle``: a magnet with none, by its
        hash). Only if that fails too is it out of the engine, parked with its state and files kept, restored from
        its state folder by the minute retry: never a dead handle (every call 500, the 5 s loops aborted each tick, a
        member's delete never reaching libtorrent). Returns whether the entry has a live handle."""
        ti = atp.ti
        # Round 9 (the desk's MINOR): the resume data's save path, the copy's own after a late move (the caller's can
        # still name the warm folder: a recheck there would find nothing and download from zero)
        save_path = atp.save_path or save_path
        has_metadata = entry.handle.status().has_metadata
        prios = (list(entry.priority_intent) if entry.priority_intent is not None
                 else list(entry.handle.get_file_priorities())) if has_metadata else []
        if has_metadata:
            atp.file_priorities = prios  # the same accepted intent for normal add and fallback recheck
        if entry.warm is None:
            # Clear piece_priorities so stale gated zeros in resume data never override atp.file_priorities.
            atp.piece_priorities = []
        if entry.play:  # day 30 Riptide r6: a Play copy stays sequential (an adopted warm's resume data may predate it)
            atp.flags |= lt.torrent_flags.sequential_download
        named = [t["url"] for t in entry.handle.trackers()]  # (round 7, the desk's NIT: for ``_recheck_handle``)
        hashes = entry.handle.info_hashes()
        self.ses.remove_torrent(entry.handle, 0)
        entry.cancel_saves()
        try:
            entry.handle = self._add_handle(atp, warm=entry.warm is not None)
        except RuntimeError as exc:
            log.warning("%s %s: not added again (%s); checked again from its metadata", what, key[:8],
                        type(exc).__name__)
            try:
                handle = self._recheck_handle(key, ti, save_path, prios, paused, play=entry.play, trackers=named,
                                              hashes=hashes, warm=entry.warm is not None)
            except Exception:  # round 9 (the desk's MINOR): any error here (a read, the trackers) parks it, never
                log.exception("%s %s: its recheck failed", what, key[:8])  # a dead handle
                handle = None
            if handle is None:
                self._drop_entry(key)
                self.parked[key] = adopt.Decision("wait", "its re-add failed")
                log.error("%s %s: not added again; parked, its files and state kept", what, key[:8])
                return False
            entry.handle = handle
        if entry.warm is None and entry.handle.status().flags & lt.torrent_flags.upload_mode:
            entry.guard_lift = True  # bugfinder #167: ``_add_handle`` left it asking for nothing until its file list
        entry.deadlines.clear()  # libtorrent's were the old handle's; the next tick sets them again
        entry.gated = False
        entry.gated_pieces = frozenset()
        entry.gate_file_prios = None
        self._clear_warm_carry(entry)
        return True

    def _recheck_handle(self, key: str, ti: Any | None, save_path: str, prios: list[int], paused: bool, *,
                        play: bool = False, trackers: list[str] | None = None, hashes: Any = None,
                        warm: bool = False) -> Any | None:
        """Round 6: ``key``'s torrent added again without resume data, its data on disk checked (as a restart's
        ``recheck``), from ``ti`` (else the state folder's .torrent), in ``save_path`` with the file priorities it had
        (a pack's one episode stays the only file wanted); None when libtorrent refuses that too. Round 7 (the desk's
        NIT): a Play copy stays sequential, and keeps the trackers it had (a magnet's own)."""
        if ti is None:
            saved = self._path("torrents", key, "torrent")
            ti = _checked_info(saved.read_bytes() if saved.exists() else None, key)
        if ti is None and hashes is None:
            return None
        atp = lt.add_torrent_params()
        if ti is not None:
            atp.ti = ti
            atp.file_priorities = prios
        else:
            atp.info_hashes = hashes  # round 8: a magnet with no metadata yet, again by its hash (peers send it)
        atp.save_path = save_path or self.cfg.downloads
        atp.flags &= ~lt.torrent_flags.auto_managed
        atp.flags = atp.flags | lt.torrent_flags.paused if paused else atp.flags & ~lt.torrent_flags.paused
        if play:
            atp.flags |= lt.torrent_flags.sequential_download
        if trackers:
            atp.trackers = list(trackers)  # (the old handle's: its own and the curated ones it was given)
        else:
            self._curated(atp)
        try:
            return self._add_handle(atp, warm=warm)
        except RuntimeError:
            return None

    def _add_handle(self, atp: Any, warm: bool = False) -> Any:
        """``ses.add_torrent``, one place (a test makes it fail: the fresh handle's error path). Bugfinder #167: its
        program files at 0, or (no file list yet) asking for nothing until ``_guard`` lifts it."""
        _guard_add(atp, warm=warm)
        return self.ses.add_torrent(atp)

    def _guard(self, entry: Entry) -> bool:
        """Bugfinder #167 (docs/OPENING-ENGINE.md "December 25: program files"): once the file list is known, every
        program file at 0, its own pieces at 0 synchronously (``prioritize_files`` is queued on the disk thread), and
        only then the upload mode ``_guard_add`` set lifted. Pieces a program shares with another file stay asked for
        that file: the program's bytes in them go to the part file, never to a program file on disk (nor a file whose
        name can't be read: ``_programs``). False: no handle, no file list, or the 0s not read back yet (``_shut``)."""
        with entry.lock:
            h = entry.handle
            if not h.is_valid():
                return False
            ti = h.torrent_file()
            if ti is None:
                return False
            if not self._shut(entry, h, ti):
                return False  # guard_lift stays: its file_prio_alert, ``_wait``'s pump or the tick looks again
            if entry.guard_lift:
                entry.guard_lift = False
                if entry.warm is None:  # (a warm's own shaping lifts its upload mode)
                    h.unset_flags(lt.torrent_flags.upload_mode)
        return True

    def _shut(self, entry: Entry, h: Any, ti: Any) -> bool:
        """Bugfinder #167 after CI 6434 (docs/OPENING-ENGINE.md "December 27: one call, read back"): True once
        libtorrent's own lists read every program file at 0 and every piece only programs touch at 0, the moment
        nothing of a refused file can be asked for or written under its name. ``file_priority`` and
        ``prioritize_files`` are jobs on the disk thread, and each job's reply sets every piece's priority from its
        own list: one call per file let the in-between list (the first program at 0, the second still 4) ask for the
        second's pieces again, and a block written while its file is still wanted lands under the file's real name and
        stays there. So: one call with the whole list, asked once per handle (its pieces at 0 at once as well), and
        the upload mode lifted only when this reads it back, never when it is merely asked for. Caller holds
        ``entry.lock``."""
        progs = _programs(ti)
        if not progs:
            return True
        if entry.priority_intent is not None:
            entry.priority_intent = _mask(ti, entry.priority_intent)
        if entry.gate_file_prios is not None:
            entry.gate_file_prios = _mask(ti, entry.gate_file_prios)
        if entry.guard_asked is not h:
            entry.guard_asked = h
            prios = self._intended_file_prios(entry, h)
            h.prioritize_files(prios)
            wanted = self._wanted_pieces(ti, prios)
            h.prioritize_pieces([p if i in wanted else 0 for i, p in enumerate(h.get_piece_priorities())])
            log.warning("program files %s: %d never downloaded", str(h.info_hash())[:8], len(progs))
        file_prios = list(h.get_file_priorities())
        if any(i >= len(file_prios) or file_prios[i] != 0 for i in progs):
            return False
        pieces = list(h.get_piece_priorities())
        return not any(p >= len(pieces) or pieces[p] != 0 for p in self._program_pieces(ti, progs))

    @classmethod
    def _program_pieces(cls, ti: Any, progs: frozenset[int]) -> set[int]:
        """The pieces only program files touch (a piece shared with a wanted file stays that file's)."""
        fs = ti.files()
        plen, n = ti.piece_length(), ti.num_pieces()
        out: set[int] = set()
        for i in progs:
            size = fs.file_size(i)
            if size > 0:
                first = fs.file_offset(i) // plen
                out.update(range(first, min(n - 1, (fs.file_offset(i) + size - 1) // plen) + 1))
        return out - cls._wanted_pieces(ti, [4] * fs.num_files())

    def _shape(self, entry: Entry, ti: Any) -> None:
        """A warm with its metadata: only its opening and tail guess are wanted (``lease.wanted``), in the file the app
        named (round 4, ``pick``) or else the largest. Not before its program files' 0s read back (``_shut``):
        ``to_shape`` stays, and the next tick (``_refresh``) or the file_prio_alert shapes it."""
        assert entry.warm is not None
        if not self._shut(entry, entry.handle, ti):
            return
        fs = ti.files()
        progs = _programs(ti)  # bugfinder #167: a program file is never a warm's file
        safe = [i for i in range(fs.num_files()) if i not in progs]
        file = entry.warm.file if entry.warm.file is not None else max(safe, key=fs.file_size, default=None)
        keep = lease.wanted(self._span(ti, file), entry.warm) if file is not None and file not in progs else set()
        entry.handle.prioritize_pieces(lease.priorities(ti.num_pieces(), keep))
        entry.handle.unset_flags(lt.torrent_flags.upload_mode)  # (a magnet's: it asked for nothing until now)
        entry.warm.keep, entry.warm.shaped = frozenset(keep), True
        if entry.warm_shaped_at == 0.0:
            entry.warm_shaped_at = time.monotonic()

    @staticmethod
    def _note_warm_rate(entry: Entry, st: Any, now: float) -> None:
        """Track a warm's observed download speed so a capped pause (is_finished=True) does not look like
        0 B/s at adoption, while genuinely stalled warms still decay to 0."""
        if entry.warm is None or not st.has_metadata:
            return
        rate = int(st.download_rate or 0)
        if not st.is_finished:
            if rate > 0:
                entry.warm_rate = rate
                entry.warm_stalled_since = 0.0
            elif entry.warm_rate > 0 and st.total_wanted_done == entry.warm_last_done:
                if entry.warm_stalled_since == 0.0:
                    entry.warm_stalled_since = now
                elif now - entry.warm_stalled_since >= 2.0:
                    entry.warm_rate = 0
            if st.total_wanted_done > entry.warm_last_done:
                entry.warm_last_done = st.total_wanted_done
                entry.warm_stalled_since = 0.0
        else:
            if rate > entry.warm_rate:
                entry.warm_rate = rate
            if entry.warm_rate == 0 and st.total_wanted_done > 0 and entry.warm_shaped_at > 0.0:
                elapsed = max(0.5, now - entry.warm_shaped_at)
                entry.warm_rate = int(st.total_wanted_done / elapsed)

    @staticmethod
    def _clear_warm_carry(entry: Entry) -> None:
        """Clear carried warm speed grace and in-place resume fallback state (caller holds ``entry.lock``)."""
        entry.warm_resume_check = 0.0
        entry.warm_resume_path = ""
        entry.warm_speed_grace = 0
        entry.warm_speed_until = 0.0
        entry.warm_ticks = carry.Ticks()
        entry.warm_adopt_at = 0.0
        entry.warm_track_until = 0.0

    def _note_warm_ticks(self, key: str, entry: Entry, now: float) -> None:
        """#511 follow-up: while a warm's peak is carried, note the payload counter's clusters from the tick too, so the
        rate since the adopt never waits for the app's 1.1 s polls. r5: for CARRY_TRACK after the adopt (past the
        grace, for ``carry.after_grace``), at TICK_GATED (``_tracking``); then one compact log line of the clusters
        (times and KiB only) for the press, so live presses show what remote swarms really send."""
        with entry.lock:
            until = entry.warm_track_until
            if until <= 0.0:
                return
            if now >= until:
                log.info("carry %s: clusters %s", key[:8], entry.warm_ticks.line())
                entry.warm_track_until = 0.0
                return
            try:
                got = int(getattr(entry.handle.status(), "total_payload_download", 0) or 0)
            except RuntimeError:
                return
            entry.warm_ticks.note(time.monotonic() - entry.warm_adopt_at, got - entry.warm_resume_payload)

    def _check_warm_resume(self, key: str, entry: Entry, now: float) -> None:
        """Fallback to ``_fresh()`` if an in-place adopted finished warm loses its peers or transfers
        nothing within ``WARM_RESUME_GRACE``."""
        if entry.warm_resume_check <= 0.0:
            return
        need_save = False
        with entry.lock:
            if entry.warm_resume_check <= 0.0:
                return
            h = entry.handle
            if (self.entries.get(key) is not entry or entry.warm is not None or entry.claim.busy
                    or entry.completion_on != 0 or self._stopping or not h.is_valid()):
                entry.warm_resume_check = 0.0
                return
            try:
                st = h.status()
                paused = bool(st.flags & lt.torrent_flags.paused)
                wanted = st.total_wanted or 0
                done = bool(wanted) and st.total_wanted_done >= wanted
                if st.has_metadata and (entry.gated or done):
                    ti = h.torrent_file()
                    prios = self._intended_file_prios(entry, h)
                    intended_wanted = self._intended_wanted_size(ti, prios)
                    if intended_wanted > 0 and (entry.gated or wanted < intended_wanted):
                        done = False
            except RuntimeError:
                # Concurrent remove() takes self.lock (not entry.lock) and can invalidate h after is_valid().
                self._clear_warm_carry(entry)
                return
            if paused or st.errc.value() or done:
                entry.warm_resume_check = 0.0
                return
            payload = int(getattr(st, "total_payload_download", 0) or 0)
            if payload > entry.warm_resume_payload or st.total_wanted_done > entry.warm_resume_done:
                entry.warm_resume_check = 0.0
                return
            if st.num_peers == 0 or now >= entry.warm_resume_check:
                resume_path = entry.warm_resume_path
                self._clear_warm_carry(entry)
                if not entry.fresh and resume_path:
                    entry.fresh = resume_path
                    entry.fresh_until = now + FRESH_WAIT
                    need_save = os.path.realpath(st.save_path) == entry.fresh
                    log.info("adopt %s: in-place warm resume stalled (%d peers); falling back to fresh handle",
                             key[:8], st.num_peers)
        if need_save:
            with contextlib.suppress(RuntimeError):
                self._save_resume(key, entry, lt.save_resume_flags_t.flush_disk_cache)

    def _expire_warms(self, now: float) -> None:
        for key, entry in list(self.entries.items()):
            if entry.warm is None or not entry.warm.expired(now):
                continue
            # Round 2 (desk MINOR): checked again and removed under the entry's lock, the one ``adopt_warm`` holds, so
            # a press adopting it at this moment keeps its copy (and its files) instead of losing both.
            with self.lock, entry.lock:  # (round 8, the desk's NIT: the engine's lock order everywhere)
                if entry.warm is None or not entry.warm.expired(now) or self.entries.get(key) is not entry:
                    continue
                log.info("warm %s: its lease ended", key[:8])
                with contextlib.suppress(Unknown):
                    self.remove(key, delete_files=True)

    def _note_folder(self, key: str, handle: Any) -> None:
        """Day 37 (leftover.py): the folder this delete with files may leave, noted before it is asked. Never fatal."""
        try:
            ti = handle.torrent_file()
            if ti is not None and ti.num_files() > 0:
                self.leftovers.noted(key, leftover.folder_of(handle.status().save_path, ti.files().file_path(0),
                                                             self.cfg.downloads), time.monotonic())
        except (RuntimeError, ValueError, OSError) as exc:
            log.warning("delete %s: its folder not noted (%s)", key[:8], type(exc).__name__)

    def _live_folder(self, key: str, folder: str) -> bool:
        """Day 37: a live copy of the engine's may write in ``folder``, so a waiting leftover is left alone. Round 2
        (the desk's review of #512): asked under ``self.lock`` (``_sweep_leftovers``), the lock ``add`` takes, so a
        copy added meanwhile is seen. Busy: the same copy pressed again since its delete (a magnet re-press too),
        another copy whose files go in that folder, or a magnet still without metadata whose name (its ``dn``) is the
        folder's, or that has no name yet. qBittorrent's copies are not looked at (docs/GET-AND-PLAY.md "Day 37")."""
        with self.lock:
            entries = list(self.entries.items())
        if key in dict(entries):
            return True
        real = os.path.realpath(folder)
        for _key, entry in entries:
            try:
                ti = entry.handle.torrent_file()
                st = entry.handle.status()
                if ti is None:
                    if not st.name or st.name == os.path.basename(folder):
                        return True
                    continue
                first = ti.files().file_path(0)
                # Round 3 (the desk's review of #512 r2, minor 2): every folder the copy is in or moving between:
                # libtorrent's save path reads the old folder until a move ends, so the one an adoption moves it to
                # (``adopted_to``), the one recorded, and a fresh re-add's count too.
                wheres = {st.save_path, entry.save_path, entry.adopted_to, entry.fresh} - {""}
                mine = {leftover.folder_of(where, first, self.cfg.downloads) for where in wheres}
            except (RuntimeError, ValueError, OSError):
                return True  # can't be told: wait
            if any(m is not None and os.path.realpath(m) == real for m in mine):
                return True
        return False

    def _sweep_leftovers(self, now: float) -> None:
        """Day 37 (leftover.py): each failed delete's folder, removed once only empty folders are left (rmdir only)."""
        for key, outcome in self.leftovers.sweep(now, self._live_folder, lambda: self.lock):
            log.info("delete %s: its emptied folder %s", key[:8], outcome)

    @staticmethod
    def _alert_keys(alert: Any) -> list[str]:
        """Day 37 round 2 (the desk's review of #512): the hashes a delete alert may name a copy by. The engine's key
        is ``handle.info_hash()``, the best hash truncated (a hybrid torrent's v2); v1 too, as before. The removed
        copy's handle is gone (it reads 0000...), so the alert's own hashes name it."""
        keys: list[str] = []
        hashes = getattr(alert, "info_hashes", None)
        reads = ((lambda: hashes.get_best()), (lambda: hashes.v1)) if hashes is not None else (
            (lambda: alert.info_hash),)
        for read in reads:
            with contextlib.suppress(AttributeError, RuntimeError, TypeError):
                key = str(read()).lower()
                if key.strip("0") and key not in keys:
                    keys.append(key)
        return keys

    def _drop_warm(self, key: str, local: adopt.Local) -> None:
        """At start-up: a warm of the last run goes, with the files it wrote (none for a magnet with no metadata)."""
        if local.torrent is not None:
            try:
                atp = lt.add_torrent_params()
                atp.ti = lt.torrent_info(lt.bdecode(local.torrent))
                atp.save_path = local.save_path or self.cfg.downloads
                if _inside(atp.save_path, self.cfg.downloads):  # (round 9: not /downloads2)
                    atp.flags |= lt.torrent_flags.paused
                    atp.flags &= ~lt.torrent_flags.auto_managed
                    handle = self.ses.add_torrent(atp)
                    self._note_folder(key, handle)
                    self.ses.remove_torrent(handle, lt.session.delete_files)
            except RuntimeError as exc:
                log.warning("warm %s: its files not removed: %s", key[:8], type(exc).__name__)
        adopt.forget(self.cfg.state, key)
        log.info("restart: %s warm removed", key[:8])

    @staticmethod
    def _any_incomplete(h: Any, ids: list[int]) -> bool:
        """Whether any file in ``ids`` is missing bytes (or unknown because metadata/progress is unavailable)."""
        if not h.is_valid():
            return True
        st = h.status()
        if not st.has_metadata or not hasattr(h, "file_progress"):
            return True
        ti = h.torrent_file()
        fs = ti.files()
        prog = h.file_progress(flags=1)
        return any(0 <= i < fs.num_files() and prog[i] < fs.file_size(i) for i in ids)

    def set_file_priority(self, key: str, ids: list[int], priority: int) -> None:
        entry = self.entry(key)
        with entry.lock:  # round 7 (the desk's MINOR 4): never between a swap's read of the priorities and its add
            priorities = (self._intended_file_prios(entry, entry.handle)
                          if entry.handle.status().has_metadata else [])
            progs = _programs(entry.handle.torrent_file()) if priorities else frozenset()
            wanted = {0: 0, 1: 4, 6: 6, 7: 7}[priority]
            if not priorities:  # no file list yet: no piece to ask for (upload mode until the guard)
                for i in ids:
                    entry.handle.file_priority(i, wanted)
            elif any(0 <= i < len(priorities) for i in ids):  # never grow storage for an invalid file index
                for i in ids:
                    if 0 <= i < len(priorities):
                        priorities[i] = 0 if i in progs else wanted  # (bugfinder #167: a program stays 0)
                # Bugfinder #167 after CI 6434: one call with the whole list, never one per file (``_shut``)
                entry.handle.prioritize_files(priorities)
                entry.priority_intent = priorities  # setter accepted; getter completion may still be pending
            if priority == 0:
                for i in ids:
                    entry.windows.pop(i, None)  # a file nobody wants keeps no deadlines
            elif ids and entry.completion_on and entry.job is None and self._any_incomplete(entry.handle, ids):
                # Turning on an incomplete file (e.g. Ep2 of a cut-down pack) clears completion_on so _hand_over does
                # not pause and redial the active download every 60 s.
                entry.completion_on = 0
            if ids and entry.claim.busy and entry.job is not None:
                # Handover is already in flight with qBittorrent (e.g. Ep1 recheck): record the change so
                # _hand_over_once forwards it to qBittorrent before removing the engine's handle.
                entry.handover_prios.append((list(ids), priority))

    def pause(self, key: str, stop: bool) -> None:
        entry = self.entry(key)
        with entry.lock:  # round 7 (the desk's MINOR 4): as ``set_file_priority``
            if stop:
                self._ungate(key, entry, redial=False)
                self._clear_warm_carry(entry)
                entry.handle.pause()
                return
            was_paused = bool(entry.handle.status().flags & lt.torrent_flags.paused)
            entry.handle.resume()
            # Round 10 (the P0 resume team): the pause closed every peer's connection, and libtorrent dials a peer it
            # was connected to only ``min_reconnect_time`` later (60 s; 10 s greedy), re-announce and ``connect_peer``
            # or not: a copy with one seeder got nothing for that long (the race's reserve woken, Play again after
            # Back). Added again from its resume data, as after a tunnel change, it dials at once (``_tick``).
            entry.redial = entry.redial or was_paused

    # --- deadlines ---
    def focus(self, key: str, body: dict[str, Any]) -> dict[str, Any]:
        entry = self.entry(key)
        if not entry.handle.status().has_metadata:
            raise NoMetadata(key)
        file = body.get("file", 0)
        new = plan.parse_focus(body, entry.windows.get(file) if isinstance(file, int) else None)
        ti = entry.handle.torrent_file()
        if new.file >= ti.num_files():
            raise ValueError("no such file")
        if new.file in _programs(ti):
            raise ValueError("a program file is never downloaded")  # bugfinder #167
        with entry.lock:
            # Round 2 ("One window per file"): a focus moves its own file's window only. Before, a focus naming
            # another file cleared every deadline: two members on two episodes of one pack reset each other.
            for f in [f for f, w in entry.windows.items() if w.guessed]:
                del entry.windows[f]  # the engine's own guess on metadata gives way to the app's first focus
            entry.windows[new.file] = new
            entry.told = True
            if entry.warm is not None and entry.warm.pick and entry.warm.file is None:
                # Round 4: the app names a pick warm's file (a season pack's episode, by the press's own rule): its
                # opening is that file's, from now on and at the adoption
                entry.warm.file = new.file
                self._shape(entry, ti)
        self._refresh(entry)
        return {"ok": True, "deadlines": len(entry.deadlines.set)}

    def _span(self, ti: Any, file: int) -> plan.Span:
        fs = ti.files()
        return plan.Span(fs.file_offset(file), fs.file_size(file), ti.piece_length(), ti.num_pieces())

    @staticmethod
    def _wanted_pieces(ti: Any, file_prios: list[int]) -> set[int]:
        """All piece indices covered by non-pad files with priority > 0 (includes straddled boundary pieces)."""
        fs = ti.files()
        pad = lt.file_storage.flag_pad_file
        plen = ti.piece_length()
        num_pieces = ti.num_pieces()
        progs = _programs(ti)  # bugfinder #167: never wanted, whatever the list says
        out: set[int] = set()
        for i in range(fs.num_files()):
            if fs.file_flags(i) & pad or i in progs:
                continue
            if i < len(file_prios) and file_prios[i] == 0:
                continue
            size = fs.file_size(i)
            if size <= 0:
                continue
            offset = fs.file_offset(i)
            first = offset // plen
            last = min(num_pieces - 1, (offset + size - 1) // plen)
            out.update(range(first, last + 1))
        return out

    @staticmethod
    def _intended_wanted_size(ti: Any, file_prios: list[int]) -> int:
        """Total byte size of wanted non-pad files according to ``file_prios``."""
        fs = ti.files()
        pad = lt.file_storage.flag_pad_file
        return sum(
            fs.file_size(i)
            for i in range(fs.num_files())
            if not (fs.file_flags(i) & pad) and not (i < len(file_prios) and file_prios[i] == 0)
        )

    @staticmethod
    def _intended_file_prios(entry: Entry, h: Any) -> list[int]:
        """The copy's intended file priorities: accepted ``priority_intent``, else the snapshot taken before gating,
        else libtorrent's current getter."""
        intent = entry.priority_intent
        snap = entry.gate_file_prios
        if intent is not None:
            out = list(intent)
        elif entry.gated and snap is not None:
            out = list(snap)
        else:
            out = list(h.get_file_priorities())
        ti = h.torrent_file()  # bugfinder #167: a program file is 0 in every intended list
        return _mask(ti, out) if ti is not None else out

    def _ungate(self, key: str, entry: Entry, *, redial: bool = True) -> None:
        """Lift the opening focus gate (caller holds ``entry.lock``): restore intended file priorities (preserving
        cut-down pack selections), keep active deadlines at top priority, and re-dial remembered peers if needed."""
        if not entry.gated:
            return
        h = entry.handle
        has_meta = h.is_valid() and h.status().has_metadata
        file_prios = self._intended_file_prios(entry, h) if has_meta else []
        entry.gate_used += max(0.0, time.monotonic() - entry.gated_since)
        entry.gated = False
        entry.gated_pieces = frozenset()
        entry.gate_file_prios = None
        if not has_meta:
            return
        ti = h.torrent_file()
        if not file_prios:
            file_prios = [4] * ti.num_files()
        h.prioritize_files(file_prios)
        wanted = self._wanted_pieces(ti, file_prios)
        dead = set(entry.deadlines.set)
        h.prioritize_pieces([TOP_PRIORITY if p in dead and p in wanted else (4 if p in wanted else 0)
                             for p in range(ti.num_pieces())])
        if redial and key:
            for ip in self._dialled.get(key, ()):
                h.connect_peer(ip)

    def _refresh(self, entry: Entry) -> None:
        # The tick and API focus can refresh one torrent concurrently. Serialize the handle
        # snapshot, deadline diff and writes so a late set cannot undo a newer reset.
        with entry.lock:
            h = entry.handle
            if not h.is_valid():
                return
            st = h.status(lt.status_flags_t.query_pieces)
            if not st.has_metadata:
                return
            key = str(h.info_hash())
            if self._watch_written(entry, h, st):
                self._held(entry, h, key, st)  # #84: the seed transition is seen even when no reader asks
            ti = h.torrent_file()
            now = time.monotonic()
            if entry.warm is not None:
                if entry.warm.to_shape:
                    self._shape(entry, ti)
                self._note_warm_rate(entry, st, now)
            # Use accepted priority_intent (or the pre-gate snapshot) so libtorrent's async file-priority getter lag
            # never expires a newly focused pack episode's window (production 7e460ea6: piece 23 stuck at priority 0).
            file_prios = self._intended_file_prios(entry, h)
            unwanted = {i for i, p in enumerate(file_prios) if p == 0}
            for f in plan.expire(entry.windows, now, unwanted):
                del entry.windows[f]
            if not entry.windows and entry.play and not entry.told and entry.completion_on == 0:
                fs = ti.files()  # on metadata, before the app's first focus: the largest file's tail and head
                progs = _programs(ti)  # (bugfinder #167: never a program file)
                guess = max((i for i in range(fs.num_files()) if i not in progs), key=fs.file_size, default=None)
                if guess is not None:
                    entry.windows[guess] = plan.Focus(file=guess, guessed=True)
            if not entry.windows and not entry.deadlines.set:
                if entry.gated:
                    self._ungate(key, entry)
                return
            have = list(st.pieces)
            spans = {f: self._span(ti, f) for f in entry.windows}
            for f, window in list(entry.windows.items()):
                prior = entry.located.get(f)
                hinted = prior is not None and not prior.final and window.index == prior.index
                if window.index is not None and not hinted:
                    continue
                found = self._located(entry, h, ti, st, f, spans[f], have, now)
                if found:
                    # #168: the index where the file's own headers say it is, not the tail guess; the next focus
                    # without an index gets it again (the guess and an app focus with index None alike), and an
                    # MKV's 16-byte hints and an MP4's tail boxes are read again till they're settled. A seek range
                    # the app sent stays; one that is only this walk's earlier hint is replaced by what it reads now
                    own = not window.seek_index or (prior is not None and window.seek_index == prior.seek)
                    entry.windows[f] = replace(window, index=found.index,
                                               seek_index=found.seek if own else window.seek_index)
                elif hinted and entry.located.get(f) is None:
                    # the headers lied (an MP4 tail that doesn't run to the end): back to today's tail guess
                    entry.windows[f] = replace(window, index=None,
                                               seek_index=[] if window.seek_index == prior.seek else window.seek_index)
            wanted_pieces = self._wanted_pieces(ti, file_prios)
            # Opening focus gate: while a Play copy (not a warm, not yet playing) still needs its opening pieces and
            # has wanted pieces beyond the opening, hold non-opening pieces at priority 0 so libtorrent enters true
            # end-game mode on the opening instead of spraying bandwidth across later pieces.
            paused = bool(st.flags & lt.torrent_flags.paused)
            used = entry.gate_used + (max(0.0, now - entry.gated_since) if entry.gated else 0.0)
            keep = (plan.gate_pieces(entry.windows, spans, have, now)
                    if (entry.play and entry.warm is None and entry.completion_on == 0 and not entry.claim.busy
                        and not entry.fresh and not paused and used < GATE_MAX_S)
                    else None)
            if keep is not None:
                keep = keep & wanted_pieces
            should_gate = bool(keep and (wanted_pieces - keep) and any(not have[p] for p in keep))
            cur_prios = h.get_piece_priorities()
            if should_gate:
                assert keep is not None
                keep_frozen = frozenset(keep)
                drifted = entry.gated and any(
                    cur_prios[p] > 0 for p in range(len(cur_prios)) if p not in keep_frozen and not have[p]
                )
                if not entry.gated or keep_frozen != entry.gated_pieces or drifted:
                    if not entry.gated:
                        entry.gated_since = now
                        entry.gate_file_prios = list(file_prios)
                    h.prioritize_pieces([TOP_PRIORITY if p in keep_frozen else 0 for p in range(ti.num_pieces())])
                    entry.gated = True
                    entry.gated_pieces = keep_frozen
                    cur_prios = [TOP_PRIORITY if p in keep_frozen else 0 for p in range(ti.num_pieces())]
            elif entry.gated:
                self._ungate(key, entry)
                cur_prios = h.get_piece_priorities()
            wanted = plan.merged(entry.windows, spans, have, now)
            if entry.warm is not None:  # day 28: never a deadline past a warm's opening (lease.Warm.only)
                wanted = entry.warm.only(wanted)
            elif entry.gated:
                # Never set deadlines on pieces outside the active gated opening stage (libtorrent raises any piece
                # with a deadline to priority 7, which would defeat the pre-probe 8 MiB first stage).
                wanted = {p: t for p, t in wanted.items() if p in entry.gated_pieces}
            sets, resets = entry.deadlines.diff(wanted, have, now)
            dead = dict(entry.deadlines.set)
            due = self._holds(entry, spans, have, now, moving=bool(st.download_rate) and entry.warm is None)
            allowed_raise = entry.gated_pieces if entry.gated else wanted_pieces
            normal_allowed = entry.warm.keep if entry.warm is not None else allowed_raise
            reset_to_normal = [p for p in resets if p in normal_allowed]
            for p in resets:
                h.reset_piece_deadline(p)
            for p in reset_to_normal:
                # Revert piece priority from TOP_PRIORITY (7) back to normal (4) so dropped deadlines never starve
                # future seeks or other pack episodes.
                h.piece_priority(p, 4)
            for p, ms in sets:
                h.set_piece_deadline(p, ms)
            just_set = {p for p, _ in sets}
            self._raise(h, dead, have, allowed_raise, cur_prios, now=now, skip=just_set)
        for file, piece, span, since in due:
            self._log_held(entry, h, st, file, piece, span, now - since, dead.get(piece), now)

    def _located(self, entry: Entry, h: Any, ti: Any, st: Any, file: int, span: plan.Span, have: list[bool],
                 now: float) -> headers.Located | None:
        """#168: ``file``'s index from its own headers (``headers.locate``), read only from pieces it has and whose
        bytes on disk hash to the piece (a sparse file reads as zeros till the flush). Once settled, never read again;
        while waiting for bytes, at most once a second. Under the entry's lock."""
        if file in entry.located and (entry.located[file] is None or entry.located[file].final):
            return entry.located[file]
        if now < entry.locate_at.get(file, 0.0):
            return entry.located.get(file)
        first = span.offset // span.piece_length
        if first >= len(have) or not have[first]:
            # every walk starts with the file's first bytes: till they're here, not even the handle is asked
            return entry.located.get(file)
        entry.locate_at[file] = now + LOCATE_RETRY_S
        save = path = ""
        prios: list[int] = []
        pad = lt.file_storage.flag_pad_file

        def read(offset: int, n: int) -> bytes | None:
            a, b = span.offset + offset, span.offset + offset + n
            for p in range(a // span.piece_length, (b - 1) // span.piece_length + 1):
                if p >= len(have) or not have[p]:
                    return None
                if p not in entry.proved:
                    if written.piece_proof(ti, p, prios, save, pad) is not True:
                        return None
                    entry.proved.add(p)
            try:
                fd = os.open(path, os.O_RDONLY)
            except OSError:
                return None
            try:
                data = os.pread(fd, n, offset)
            finally:
                os.close(fd)
            return data if len(data) == n else None

        try:
            # the tick's status asks for pieces only, so its save_path is "": ask for the path itself
            save = st.save_path or h.status().save_path
            path = os.path.join(save, ti.files().file_path(file))
            prios = self._intended_file_prios(entry, h)
            found = headers.locate(read, span.size)
        except Exception:  # noqa: BLE001 - a header walk never costs a tick; the guess stays
            log.warning("index not located: header walk failed", exc_info=True)
            found = None
        if found is headers.WAIT:
            return entry.located.get(file)
        entry.located[file] = found  # type: ignore[assignment]  (WAIT handled above)
        if found is not None and found.final:
            log.info("index located %s", json.dumps({
                "hash": str(h.info_hash())[:8], "file": file, "kind": found.kind, "index_bytes": found.index_bytes,
                "at_end": bool(found.index) and found.index[-1][1] == span.size,
                "from_end": span.size - min((a for a, _ in found.index), default=span.size),
                "guess_bytes": min(span.size, plan.TAIL_GUESS_PIECES * span.piece_length),
                "since_add_s": round(now - entry.added_at, 2)}))
        return found  # type: ignore[return-value]

    @staticmethod
    def _holds(entry: Entry, spans: dict[int, plan.Span], have: list[bool], now: float,
               moving: bool) -> list[tuple[int, int, plan.Span, float]]:
        """Day 30 Riptide r6 (``held.py``): each window's first missing opening piece, timed; the ones to log now
        (file, piece, span, since). Under the entry's lock: ``focus`` refreshes from the API's thread too."""
        for f in [f for f in entry.holds if f not in entry.windows]:
            del entry.holds[f]
        due = []
        for f, focus in entry.windows.items():
            hold = entry.holds.setdefault(f, held.Held())
            piece = held.first_missing(plan.opening(spans[f], focus, have), have)
            if hold.note(piece, moving, now) and piece is not None:
                due.append((f, piece, spans[f], hold.since))
        return due

    @staticmethod
    def _raise(h: Any, dead: dict[int, float], have: list[bool], allowed: set[int] | None = None,
               prios: list[int] | None = None, *, now: float | None = None,
               skip: set[int] | None = None) -> None:
        """Day 30 Riptide r6 + Neon fix: keep missing deadline pieces at top priority. libtorrent applies file
        priorities on its disk thread and recomputes piece priorities, which can drop a deadline piece from 7 to 4 or
        (when an episode's file was previously 0, production 7e460ea6) to 0, also dropping its deadline. When ``p``
        belongs to a wanted file (``allowed``), restore priority 7 — and re-issue ``set_piece_deadline`` with its
        remaining ms if it had dropped to 0 (skipping pieces just given a deadline in ``sets``)."""
        if not dead:
            return
        if prios is None:
            prios = h.get_piece_priorities()
        if now is None:
            now = time.monotonic()
        for p, when in dead.items():
            if (skip and p in skip) or p >= len(have) or have[p] or p >= len(prios):
                continue
            if prios[p] == 0:
                if allowed is not None and p in allowed:
                    h.set_piece_deadline(p, max(0, int((when - now) * 1000)))
            elif prios[p] < TOP_PRIORITY:
                h.piece_priority(p, TOP_PRIORITY)

    def _log_held(self, entry: Entry, h: Any, st: Any, file: int, piece: int, span: plan.Span, held_s: float,
                  deadline: float | None, now: float) -> None:
        """The held opening piece's one line (``held.line``): what libtorrent knew of it then, numbers only."""
        try:
            counts, holders = held.blocks(h.get_download_queue(), piece)
            peers = [((str(p.ip[0]), int(p.ip[1])), int(p.payload_down_speed)) for p in h.get_peer_info()]
            log.info("%s", held.line(
                str(h.info_hash()), piece=piece, file=file, offset=span.offset, piece_length=span.piece_length,
                held_s=held_s, priority=int(h.piece_priority(piece)),
                overdue_s=None if deadline is None else now - deadline, counts=counts,
                holder_kbps=held.rates(holders, peers), copy_bps=int(st.download_rate), peers=len(peers),
                sequential=bool(st.flags & lt.torrent_flags.sequential_download), adopted_warm=bool(entry.adopted_to)))
        except RuntimeError as exc:  # (a handle removed meanwhile): a log line is never worth a tick
            log.warning("held opening piece: not logged (%s)", type(exc).__name__)

    # --- the loop: alerts, kill switch, deadlines, resume data, hand-overs ---
    def _loop(self) -> None:
        while not self._wait(TICK_GATED if self._tracking() else TICK):
            try:
                self._tick()
            except Exception:
                log.exception("engine tick failed")

    def _wait(self, timeout: float) -> bool:
        """The wait between ticks; True: stopped. Bugfinder #167 (#979 r2): while a guard waits for its copy's file
        list (``guard_lift``), libtorrent's alerts are pumped as they come (``wait_for_alert`` lets go of the GIL), so
        the guard lifts a Play's upload mode within a few ms of its metadata, not up to a tick later (median 11 ms,
        max 70 ms measured before). The ticks keep their own pace."""
        end = time.monotonic() + timeout
        while any(e.guard_lift for e in list(self.entries.values())):
            left = end - time.monotonic()
            if left <= 0 or self._stop.is_set():
                return self._stop.is_set()
            if self.ses.wait_for_alert(max(1, int(min(left, GUARD_WAIT) * 1000))) is not None:
                try:
                    self._pump()
                except Exception:
                    log.exception("engine alerts failed")
        return self._stop.wait(max(0.0, end - time.monotonic()))

    def _tracking(self) -> bool:
        """The fast tick: an opening is gated, or (r5) an adopt's counter is tracked (``warm_track_until``): an ungated
        0.5 s tick times the counter's 0.5 s clusters a whole tick late (docs/GET-AND-PLAY.md "Riptide r5")."""
        now = time.monotonic()
        return any(e.gated or e.warm_track_until > now or e.guard_lift for e in list(self.entries.values()))

    @contextlib.contextmanager
    def _skip_removed(self, handle: Any) -> Iterator[None]:
        """A member can remove a torrent between any two libtorrent calls, even under entry.lock.
        Abandon only that stale item, so the rest of this tick (or alert batch) still runs."""
        try:
            yield
        except RuntimeError as exc:
            # The pinned Python binding exposes the error code only in the RuntimeError argument.
            # Match the entire libtorrent diagnostic. A wrapper or another code must still propagate.
            if (exc.args != ("invalid torrent handle used [libtorrent:20]",) or handle is None or handle.is_valid()
                    or any(e.handle == handle for e in list(self.entries.values()))):
                raise

    def _tick(self) -> None:
        for action in self.kill.observe(vpn.read_link(self.cfg.torrent_interface, self.cfg.sysfs)):
            log.warning("kill switch: %s (ifindex %s)", action, self.kill.ifindex)
            if action == "pause":
                self.ses.pause()
            elif action == "rebind":
                self._dht_keep(write=False)  # day 30: the re-bind empties the DHT's table; its nodes come back
                self._dht_seeded = -DHT_SEED_ONCE  # (the desk: a re-bind soon after the last add still adds them back)
                self.ses.apply_settings({"listen_interfaces": "", "outgoing_interfaces": ""})
                self.ses.apply_settings(self._settings())
                if self.kill.changes:
                    self._readd_all()
            elif action == "resume":
                self.ses.resume()
                # An announce sent before the new listen socket is up is skipped ("unreachable"), and the next
                # one would wait out min_announce_interval (300 s): on the Jetson, 1-2 minutes with no download after
                # the tunnel came back. So: again when the socket is up (listen_succeeded_alert), and at 3 s and 10 s.
                start = time.monotonic()
                self._announce_due = [start, start + 3.0, start + 10.0]
                self._dht_report = [(start + 30.0, 30), (start + 120.0, 120)] if self.cfg.dht else []
        self._pump()
        for entry in [e for e in list(self.entries.values()) if e.guard_lift]:
            # Bugfinder #167's catch-up: a file list that came without its alert (a swap's handle that kept it, or an
            # alert lost to a full queue) still gets the guard before the upload mode lifts
            with self._skip_removed(entry.handle):
                if entry.handle.is_valid() and entry.handle.status().has_metadata:
                    self._guard(entry)
        self._expire_warms(time.monotonic())  # day 28: tunnel up or down, a warm's lease ends on time
        self._sweep_leftovers(time.monotonic())  # day 37: tunnel up or down (no network: only the disk)
        if not self.kill.up:
            return
        now = time.monotonic()
        if self._announce_due and now >= self._announce_due[0]:
            self._announce_due.pop(0)
            self._announce_all()
        if self._dht_report and now >= self._dht_report[0][0]:
            after = self._dht_report.pop(0)[1]
            log.info("dht: %d nodes %d s after the tunnel came up (%d known from before)", self.ses.status().dht_nodes,
                     after, len(self._dht_known))
        if now - self._dht_saved_at > dhtstate.SAVE_EVERY:
            self._dht_saved_at = now
            self._dht_keep(write=True)
        save = now - self._last_resume > RESUME_EVERY
        if save:
            self._last_resume = now
        if now - self._peers_at > (1.0 if any(e.gated for e in list(self.entries.values())) else 5.0):
            self._peers_at = now
            self._remember_peers()
        if self.parked and now - self._parked_at > HANDOVER_RETRY:
            self._parked_at = now
            for key in list(self.parked):
                if self._stopping:
                    return  # round 10 (the desk's MAJOR): shutdown waits for the tick; each retry may ask qBittorrent
                self._adopt_safely(key)
        for key, entry in list(self.entries.items()):
            if entry.redial and not entry.claim.busy and not self._stopping:
                entry.redial = False  # round 10 (``pause``): once, and not in a hand-over (``_readd`` skips it)
                try:
                    if self._readd(key, entry, "resume"):
                        self._announce(key, entry)  # (its trackers and the DHT told at once, too)
                except Exception as exc:  # noqa: BLE001 - one copy's failure never stops the tick; logged by type
                    log.error("resume %s: not added again (%s); its handle stays", key[:8], type(exc).__name__)
                if self.entries.get(key) is not entry:
                    continue  # (parked by a failed re-add, or removed meanwhile)
            with self._skip_removed(entry.handle):
                self._check_warm_resume(key, entry, now)
                self._note_warm_ticks(key, entry, now)
                self._refresh(entry)
                self._heal_disk(key, entry, now)
                if save and not entry.gated:
                    self._save_resume(key, entry)
            if self.entries.get(key) is not entry:
                continue
            told = [w for w in entry.windows.values() if not w.guessed]  # the app's windows, not the engine's guess
            if self.cfg.qbit and handover.start_now(  # claimed here, before the thread waits (day 28)
                    entry.claim, completed=bool(entry.completion_on) and not entry.gated,
                    playing=any(w.playing for w in told),
                    idle_s=(now - max(w.position_at for w in told)) if told else None,
                    retry_ok=now >= entry.handover_after):
                if self.entries.get(key) is not entry:
                    # Round 10 (CI 3617's "handed over once" failure): this loop's list was taken before a hand-over
                    # thread let the copy go, and that thread gives its claim back only after the removal, so the
                    # claim was free again here. A second thread then met "not found", or, with the hash added
                    # again meanwhile, paused the new copy (``release``). Its claim goes back; no thread.
                    entry.claim.give()
                    continue
                try:
                    threading.Thread(target=self._hand_over, args=(key, entry), daemon=True).start()
                except RuntimeError:  # (desk review: no thread, so the claim goes back for the next tick)
                    entry.claim.give()
                    log.warning("hand-over %s not started; trying again", key[:8])

    def _readd_all(self) -> None:
        """After a tunnel change, each torrent is taken out and added again from its resume data (no recheck). On the
        Jetson a torrent kept through the re-bind made no outgoing connection at all for 1-2 minutes, not even for
        ``connect_peer``. Its uTP connections went through the old listen socket. A fresh torrent dials at once."""
        for key, entry in list(self.entries.items()):
            if self._stopping:
                return  # round 10 (the desk's MAJOR): shutdown waits for the tick; each copy may wait 5 s
            try:
                self._readd(key, entry)
            except Exception:  # round 7 (the desk's MAJOR 1): one copy's failure never leaves the rest stalled
                log.exception("tunnel change: %s not added again; its handle stays", key[:8])

    def _readd(self, key: str, entry: Entry, what: str = "tunnel change") -> bool:
        """``_readd_all``'s step for one torrent (round 10: and a resume's, ``what``). Returns whether it was added
        again."""
        if entry.claim.busy:
            # Round 4 (the desk's review): its hand-over has it paused while qBittorrent takes or rechecks the
            # same files. Re-added unpaused, two clients would write one file. It stays as it is, paused.
            log.info("%s: %s kept paused (hand-over in flight)", what, key[:8])
            return False
        event = self._request_flush(key, entry)
        if event is None:
            return False
        deadline = time.monotonic() + 5.0
        while not event.is_set() and time.monotonic() < deadline:
            if self._stopping:
                return False  # round 10 (the desk's MAJOR): shutdown's own pump and save take it from here
            self._pump()
            time.sleep(0.02)
        with self.lock:
            path = self._path("resume", key, "resume")
            if self.entries.get(key) is not entry or not path.exists():
                return False  # removed during the wait, or nothing to come back from
            data = path.read_bytes()  # _forget cannot unlink it between exists and read
        atp = lt.read_resume_data(data)
        atp.flags &= ~lt.torrent_flags.auto_managed
        _with_info(atp, entry.handle)
        with self.lock, entry.lock:  # round 6: as ``_fresh``, so an API call that met the old handle waits it out
            # Round 7 (the desk's MAJOR 1): still the engine's own copy, outside a hand-over, with a live handle; a
            # member's delete or a hand-over that removed it meanwhile is never undone by a ghost handle. Round 10
            # (the desk's MAJOR): and never once shutdown has paused the session for the exit (``_fresh``'s rule)
            if (self.entries.get(key) is not entry or entry.claim.busy or not entry.handle.is_valid()
                    or self._stopping):
                log.info("%s: %s skipped (removed, handed over or shutting down meanwhile)", what, key[:8])
                return False
            # Day 28 (the race's safety round): a copy paused on purpose (the race's reserve, a member's pause) comes
            # back paused; not one libtorrent paused itself on an error (a NAS drop, a full disk). Round 7 (the desk's
            # MINOR 4): read the pause here, just before removal. Day 29: _swap carries accepted file-priority
            # intent too, since libtorrent's getter may still lag a setter made during the resume wait.
            st = entry.handle.status()
            paused = bool(st.flags & lt.torrent_flags.paused) and not st.errc.value()
            atp.flags = atp.flags | lt.torrent_flags.paused if paused else atp.flags & ~lt.torrent_flags.paused
            return self._swap(key, entry, atp, entry.save_path, paused, what)  # round 8: never a dead handle

    def _announce_all(self) -> None:
        for key, entry in list(self.entries.items()):
            with self._skip_removed(entry.handle):
                self._announce(key, entry)

    def _announce(self, key: str, entry: Entry) -> None:
        entry.handle.force_reannounce(0, -1, lt.reannounce_flags_t.ignore_min_interval)
        if self.cfg.dht:
            entry.handle.force_dht_announce()
        # The peers we had dialled, dialled again now: the cut counted as a failed connection to each, and libtorrent
        # would wait min_reconnect_time (60 s) per failure before trying them, even when a tracker names them again.
        # (Round 10, measured: on a handle that was connected to them, ``connect_peer`` waits that out too; only a
        # handle added again, as ``_readd``'s, dials at once.)
        for ip in self._dialled.get(key, ()):
            entry.handle.connect_peer(ip)

    def _pump(self) -> None:
        """libtorrent's alerts, popped and handled by one thread at a time (round 10, the desk's MAJOR: an alert is
        valid only until the next ``pop_alerts``; shutdown's join of a busy tick can time out)."""
        with self._alerts_lock:
            # Popping consumes the whole batch. Dropping even one save result shifts
            # that handle's queue and could let a later save confirm a failed flush.
            first_error: Exception | None = None
            self._pops += 1  # before the pop: written.py credits a flush alert by the batch it came in
            for alert in self.ses.pop_alerts():
                try:
                    with self._skip_removed(getattr(alert, "handle", None)):
                        self._alert(alert)
                except Exception as exc:  # noqa: BLE001 - defer the first error until every popped alert has run
                    if first_error is None:
                        first_error = exc
                    else:
                        log.warning("additional alert failure in the same batch (%s)", type(exc).__name__)
            self._ask_flushes()
            if first_error is not None:
                raise first_error

    # --- #84, the last piece (written.py) ---
    def _ask_flushes(self) -> None:
        """``flush_cache`` for each torrent with pieces seen had while seeding in an earlier alert batch: its
        ``cache_flushed_alert`` then pops in a later batch than the next, the one written.py credits (drain first)."""
        for entry in list(self.entries.values()):
            w = entry.written
            if w is None:
                continue
            with w.lock:
                if w.ask is None or w.ask >= self._pops:
                    continue
                w.ask = None
                h = w.handle
            try:
                with self._skip_removed(h):
                    h.flush_cache()
            except Exception as exc:  # noqa: BLE001 - no flush: the hash or the cap decides
                log.warning("pieces %s: flush not asked (%s)", w.key8, type(exc).__name__)

    def _flushed(self, handle: Any) -> None:
        key = str(handle.info_hash())
        with self.lock:
            entry = self.entries.get(key)
        w = entry.written if entry is not None else None
        if w is None or w.handle != handle:
            return
        with w.lock:
            if w.flushed_at(self._pops, time.monotonic()):
                self._wake.set()

    def _written(self, entry: Entry, h: Any, key: str) -> written.Written:
        with self._written_lock:
            w = entry.written
            if w is None or w.handle is not h:
                w = entry.written = written.Written(h, key[:8].lower())
            return w

    def _watch_written(self, entry: Entry, h: Any, st: Any) -> bool:
        """#84: does the tick still look at this copy's had pieces (``_held``, which reads the download queue)? Not
        with the off switch, and not once the last look found it finished with nothing queued and nothing waiting for
        proof (``Written.settled``): it stays so until a priority is raised, and then it no longer reads finished. A
        finished copy with only some files picked never turns seed, so without this its tick read the queue forever."""
        if os.environ.get(SERVE_UNWRITTEN) == "1":
            return False
        w = entry.written
        return not (w is not None and w.handle is h and w.settled and st.is_finished)

    def _held(self, entry: Entry, h: Any, key: str, st: Any = None) -> tuple[list[bool], set[int], set[int]]:
        """libtorrent's had bits, its download queue and the had pieces not known to be in the file: still queued,
        or had at the seed transition and not proven written yet (written.py). Read in this order: had, queue, the
        torrent state, the alert batch. Nothing held with the off switch."""
        if st is None:
            st = h.status(lt.status_flags_t.query_pieces)
        had = list(st.pieces)
        queue = {q["piece_index"] for q in h.get_download_queue()}
        if os.environ.get(SERVE_UNWRITTEN) == "1":
            return had, queue, set()
        after = h.status()
        w = self._written(entry, h, key)
        now = time.monotonic()
        with w.lock:
            if w.see(had, queue, bool(after.is_seeding), int(after.total_payload_download or 0), self._pops, now):
                self._wake.set()
            w.cap(now)
            held = {i for i in queue if i < len(had) and had[i]} | set(w.pending)
            w.settled = bool(after.is_finished) and not queue and not w.pending
        return had, queue, held

    def _hash_loop(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            try:
                did = self._hash_next()
            except Exception:
                log.exception("pieces: written check failed")
                did = False
            if not did:
                self._wake.wait(1.0)

    def _hash_next(self) -> bool:
        """One pending piece hashed from the file, off the engine loop: the one nearest ahead of a reader first."""
        best = None
        for entry in list(self.entries.values()):
            w = entry.written
            if w is None or not w.pending:
                continue
            ti, focus = None, []
            try:
                ti = w.handle.torrent_file()
                fs, plen = ti.files(), ti.piece_length()
                focus = [(fs.file_offset(f.file) + f.position) // plen for f in list(entry.windows.values())]
            except Exception:  # noqa: BLE001 - a removed handle or no metadata: still ranked in order
                focus = []
            with w.lock:
                pick = w.next_piece(focus)
            if pick is not None and (best is None or pick[0] < best[0]):
                best = (pick[0], pick[1], pick[2], entry, w, ti)
        if best is None:
            return False
        _, i, was_flushed, entry, w, ti = best
        batch = self._pops
        proof = None
        if ti is not None:
            try:
                h = w.handle
                proof = written.piece_proof(ti, i, list(h.get_file_priorities()), h.status().save_path,
                                            lt.file_storage.flag_pad_file)
            except Exception:  # noqa: BLE001 - no proof: the flush or the cap decides
                proof = None
        with w.lock:
            if entry.written is w:
                w.result(i, proof, was_flushed, batch, time.monotonic())
        return True

    # --- day 30: the DHT's known nodes (dhtstate.py) ---
    def _dht_keep(self, *, write: bool) -> None:
        """The table's nodes now kept in memory (and, with ``write``, in the state folder), unless a smaller table
        would replace a bigger list (``dhtstate.worth_saving``). Never fatal: the DHT then starts from the routers."""
        if not (self.cfg.dht and self.cfg.dht_state):
            return
        try:
            nodes = dhtstate.merge(dhtstate.from_state(self.ses.save_state(lt.save_state_flags_t.save_dht_state)),
                                   self._dht_known)
            if not dhtstate.worth_saving(nodes, self._dht_known):
                return
            self._dht_known = nodes
            if write:
                dhtstate.save(self._dht_file, nodes)
        except Exception as exc:  # noqa: BLE001 - the DHT's list is a speed-up, never a reason to stop
            log.warning("dht: nodes not saved (%s)", type(exc).__name__)

    def _dht_seed(self) -> None:
        """The known nodes added to the DHT (``session.add_dht_node``): libtorrent asks them and keeps the live ones."""
        # The desk's review: listen_succeeded fires once per socket (TCP, UDP, ...): the nodes are added once a rebind.
        if time.monotonic() - self._dht_seeded < DHT_SEED_ONCE:
            return
        self._dht_seeded = time.monotonic()
        for node in self._dht_known if self.cfg.dht else ():
            self.ses.add_dht_node(node)

    def _remember_peers(self) -> None:
        for key, entry in list(self.entries.items()):
            with self._skip_removed(entry.handle):
                dialled = {p.ip for p in entry.handle.get_peer_info() if p.flags & lt.peer_info.local_connection}
                if dialled:
                    self._dialled[key] = set(list(dialled)[:50])

    def _alert(self, alert: Any) -> None:
        # Only these alerts mutate a live torrent. A delete alert belongs to an already
        # removed handle and uses its own hashes. A listen alert may announce every torrent.
        live_alerts = (lt.metadata_received_alert, lt.save_resume_data_alert, lt.save_resume_data_failed_alert,
                       lt.storage_moved_alert, lt.storage_moved_failed_alert, lt.torrent_finished_alert,
                       lt.file_prio_alert)
        if isinstance(alert, live_alerts):
            handle = alert.handle
            key = str(handle.info_hash())
            with self.lock:
                entry = self.entries.get(key)
                if entry is None or entry.handle != handle:
                    return  # stale even if the same hash was added again, or its handle swapped
                self._torrent_alert(alert, key, entry)
            return
        if isinstance(alert, lt.cache_flushed_alert):
            self._flushed(alert.handle)  # #84 (written.py)
            return
        if isinstance(alert, lt.file_error_alert) and self._disk_error(alert):
            return
        deleted = isinstance(alert, lt.torrent_deleted_alert)
        if deleted or isinstance(alert, lt.torrent_delete_failed_alert):
            gone = self._alert_keys(alert)  # Day 37 (leftover.py)
            if deleted:
                self.leftovers.deleted(gone)
            elif self.leftovers.failed(gone, time.monotonic()):
                log.info("delete %s: its folder is still in use; removed once it is empty", gone[0][:8])
        if isinstance(alert, lt.listen_succeeded_alert) and self.kill.up:
            self._dht_seed()  # day 30: the socket's DHT starts from the nodes known before, not from nothing
            self._announce_all()  # the new tunnel's socket is up: tell trackers and the DHT now
        elif alert.category() & lt.alert_category.error or os.environ.get("CLEARSTREAM_ENGINE_DEBUG"):
            key = str(alert.handle.info_hash()) if hasattr(alert, "handle") else ""
            log.warning("libtorrent %s: %s", key[:8], logs.describe(alert))  # never message(): it names the torrent

    def _disk_error(self, alert: Any) -> bool:
        """A failed disk job on a live copy (libtorrent ``torrent::handle_disk_error``): no space puts it in upload
        mode (it stops downloading), any other failure in error. Recorded for ``info`` (state "error" with its reason,
        so a waiting press ends with plain words) and for the tick's heal; one log line per episode, never the file's
        path. False: not a live copy's (logged as any other error alert)."""
        handle = alert.handle
        key = str(handle.info_hash())
        code = alert.error.value()
        if code == 12:  # ENOMEM: libtorrent only drops the peer; nothing about the drive or the copy
            return False
        reason = "disk_full" if code in DISK_FULL_ERRNOS else "broken"
        now = time.monotonic()
        with self.lock:
            entry = self.entries.get(key)
            if entry is None or entry.handle != handle:
                return False
            new = entry.disk_error != reason
            if new:
                entry.disk_error, entry.disk_error_since = reason, now
            entry.disk_error_at = now
        if new:
            log.warning("copy %s: %s (%s)", key[:8], "the drive is full; downloading stops until there is room"
                        if reason == "disk_full" else "a file can't be written or read here", logs.describe(alert))
        return True

    def _heal_disk(self, key: str, entry: Entry, now: float) -> None:
        """A copy stopped by a full drive downloads again once the drive has room (``DISK_ROOM``, or what it has left):
        libtorrent only retries a write by itself for auto-managed torrents, and the engine manages its own. Nothing is
        deleted or checked again; what is on disk stays. A copy whose mode or error went otherwise is just forgotten.
        Off switch: CLEARSTREAM_ENGINE_DISK_HEAL=0."""
        if not entry.disk_error:
            return
        h = entry.handle
        st = h.status()
        stopped = bool(st.flags & lt.torrent_flags.upload_mode) or bool(st.errc.value())
        if stopped and (entry.disk_error != "disk_full" or now - entry.disk_error_at < DISK_HEAL_AFTER
                        or os.environ.get("CLEARSTREAM_ENGINE_DISK_HEAL") == "0"
                        or not self._room(st.save_path, max(0, (st.total_wanted or 0) - st.total_wanted_done))):
            return
        if stopped:
            if st.errc.value():
                h.clear_error()  # (over quota: libtorrent errors the copy rather than stopping its downloads)
            h.unset_flags(lt.torrent_flags.upload_mode)
            log.info("copy %s: room on the drive again after %d s; downloading resumes", key[:8],
                     round(now - entry.disk_error_since))
        with self.lock:
            entry.disk_error = ""

    @staticmethod
    def _room(path: str, left: int) -> bool:
        try:
            free = shutil.disk_usage(path or ".").free
        except OSError:
            return False
        return free >= min(DISK_ROOM, max(left, 1))

    def _torrent_alert(self, alert: Any, key: str, entry: Entry) -> None:
        """Apply one live alert under self.lock, the lock remove and swaps take. Keep the
        lock through persistence (including rename), never while waiting for another alert."""
        if isinstance(alert, lt.save_resume_data_alert):
            try:
                params = alert.params
                if entry.warm is None:
                    with entry.lock:
                        # Never serialize gated piece-priority zeros to resume/<key>.resume (a restart or swap would
                        # wedge the handle because atp.piece_priorities overrides atp.file_priorities).
                        params.piece_priorities = []
                        if entry.priority_intent is not None:
                            params.file_priorities = list(entry.priority_intent)
                        elif entry.gated and entry.gate_file_prios is not None:
                            params.file_priorities = list(entry.gate_file_prios)
                buf = lt.write_resume_data_buf(params)
                self._write_whole(self._path("resume", key, "resume"), buf)
            except Exception:
                # Even when persistence fails the alert was consumed. Preserve the error
                # and keep later requests aligned with their own responses.
                entry.finish_save(failed=True)
                raise
            entry.finish_save()
            if entry.fresh:
                self._fresh(key, entry, buf, params.save_path)
        elif isinstance(alert, lt.save_resume_data_failed_alert):
            entry.finish_save(failed=True)
        elif isinstance(alert, lt.storage_moved_alert):
            if entry.fresh:  # round 5: the adopt's move is done: the resume data naming the new path (``_fresh``)
                self._save_resume(key, entry, lt.save_resume_flags_t.flush_disk_cache)
        elif isinstance(alert, lt.storage_moved_failed_alert):
            with entry.lock:
                entry.fresh = ""  # (the copy stays where it was, whole: its handle too)
                entry.warm_resume_check = 0.0
                entry.warm_resume_path = ""
            log.warning("libtorrent %s: %s", key[:8], logs.describe(alert))
        elif isinstance(alert, lt.file_prio_alert):
            # Bugfinder #167: a file priority job landed, the moment ``_shut`` can read the program files' 0s back
            if entry.guard_lift or (entry.warm is not None and entry.warm.to_shape):
                safe = self._guard(entry)
                if safe and entry.warm is not None and entry.warm.to_shape and entry.handle.status().has_metadata:
                    with entry.lock:
                        self._shape(entry, entry.handle.torrent_file())
        elif isinstance(alert, lt.metadata_received_alert):
            safe = self._guard(entry)  # bugfinder #167: program files at 0 before anything is asked for
            if safe and entry.warm is not None and entry.warm.to_shape:
                with entry.lock:
                    self._shape(entry, entry.handle.torrent_file())
            self._path("torrents", key, "torrent").write_bytes(self.metainfo(key))
            # Day 28: how the magnet found its metadata, by hash only: the next slow press reads from this line
            st = entry.handle.status()
            named = entry.handle.trackers()
            log.info("metadata %s after %.1f s: %d peers, %d seeds, %d DHT nodes, %d of %d trackers answered",
                     key[:8], time.monotonic() - entry.added_at, st.num_peers, st.num_seeds,
                     self.ses.status().dht_nodes, sum(1 for t in named if t.get("verified")), len(named))
            if entry.trackers_pending:  # trackers.py: a magnet that named trackers learns now whether it is private
                h = entry.handle
                named = h.trackers()  # dicts in libtorrent 2.0's bindings (torrent_info.trackers(): objects)
                tier = 1 + max((t["tier"] for t in named), default=-1)
                for url in trackers.on_metadata(curated=self.cfg.trackers, existing=[t["url"] for t in named],
                                                private=h.torrent_file().priv()):
                    h.add_tracker({"url": url, "tier": tier})
                entry.trackers_pending = False
                self._save_meta(key, entry)
        elif isinstance(alert, lt.torrent_finished_alert):
            if entry.warm is not None:
                with entry.lock:
                    if entry.warm is not None and entry.handle.is_valid():
                        self._note_warm_rate(entry, entry.handle.status(), time.monotonic())
            else:  # a warm's opening in is no completion: never handed over (lease.py)
                with entry.lock:
                    h = entry.handle
                    st = h.status(lt.status_flags_t.query_pieces) if h.is_valid() else None
                    if st is None or not st.has_metadata:
                        return
                    ti = h.torrent_file()
                    file_prios = self._intended_file_prios(entry, h)
                    wanted_pcs = self._wanted_pieces(ti, file_prios)
                    if not wanted_pcs:
                        return
                    have = list(st.pieces)
                    missing_wanted = any(p < len(have) and not have[p] for p in wanted_pcs)
                    incomplete_wanted = st.total_wanted <= 0 or st.total_wanted_done < st.total_wanted
                    if entry.gated:
                        # Check whether another gate stage is still needed (e.g. pre-probe Stage 1 -> Stage 2)
                        # in place before ungating, so Stage 1 doesn't bounce priority-4 pieces past the opening.
                        now = time.monotonic()
                        spans = {f: self._span(ti, f) for f in entry.windows}
                        used = entry.gate_used + max(0.0, now - entry.gated_since)
                        next_keep = (
                            plan.gate_pieces(entry.windows, spans, have, now)
                            if (entry.play and entry.completion_on == 0 and not entry.claim.busy
                                and not entry.fresh and used < GATE_MAX_S)
                            else None
                        )
                        if next_keep is not None:
                            next_keep = next_keep & wanted_pcs
                        if next_keep and (wanted_pcs - next_keep) and any(not have[p] for p in next_keep):
                            keep_frozen = frozenset(next_keep)
                            h.prioritize_pieces([TOP_PRIORITY if p in keep_frozen else 0
                                                 for p in range(ti.num_pieces())])
                            entry.gated_pieces = keep_frozen
                            return
                        self._ungate(key, entry)
                        if missing_wanted or incomplete_wanted:
                            return
                    elif missing_wanted or incomplete_wanted:
                        # Stale torrent_finished_alert queued while gated or while a warm before adopt_warm().
                        return
                    entry.completion_on = entry.completion_on or int(time.time())
            self._save_resume(key, entry, lt.save_resume_flags_t.flush_disk_cache)

    # --- the hand-over ---
    def metainfo(self, key: str) -> bytes:
        saved = self._path("torrents", key, "torrent")
        if saved.exists():
            return saved.read_bytes()
        h = self.entry(key).handle
        if not h.status().has_metadata:
            raise NoMetadata(key)
        return handover.torrent_from_info(bytes(h.torrent_file().info_section()), [t["url"] for t in h.trackers()])

    def _save_resume(self, key: str, entry: Entry, flags: int = 0, *, waiter: threading.Event | None = None) -> None:
        """Order every request with its alert, including periodic saves and saves without a waiter."""
        with self.lock:
            if self.entries.get(key) is not entry:
                return
            entry.saves.append(waiter)
            try:
                entry.handle.save_resume_data(flags)
            except Exception:
                # A synchronous rejection produces no alert. Removal may already have
                # cancelled the queue (e.g. a reentrant delete from inside the call).
                if entry.saves:
                    entry.saves.pop()
                raise

    def _request_flush(self, key: str, entry: Entry) -> threading.Event | None:
        """Register under the removal lock. The caller waits or pumps only after releasing both locks."""
        with self.lock, entry.lock:
            if self.entries.get(key) is not entry:
                return None
            self._ungate(key, entry, redial=False)
            event = threading.Event()
            self._save_resume(key, entry, lt.save_resume_flags_t.flush_disk_cache, waiter=event)
            return event

    def release(self, key: str, *, claimed: Entry | None = None) -> dict[str, Any]:
        """Flush to disk and stop, so qBittorrent can take it and the two never seed it at once."""
        key = key.lower()
        with self.lock:
            entry = claimed if claimed is not None else self.entry(key)
            h = entry.handle
            event = self._request_flush(key, entry)
            if event is None:
                raise Unknown(key)
        flushed = event.wait(10) and not getattr(event, "failed", False)
        with self.lock:
            if self.entries.get(key) is not entry or entry.handle != h:
                raise Unknown(key)
            if event in entry.saves:
                # Timeout: discard the waiter, but its eventual alert still owns this slot.
                entry.saves[entry.saves.index(event)] = None
            h.pause()
            st = h.status(lt.status_flags_t.query_pieces)
        pieces = list(st.pieces)
        return {
            "ok": True,
            "flushed": flushed,
            "all_pieces": bool(pieces) and all(pieces),
            "wanted_done": st.total_wanted > 0 and st.total_wanted_done >= st.total_wanted,
        }

    def _hand_over(self, key: str, entry: Entry) -> None:
        """The one hand-over thread for ``key``: ``_tick`` took ``entry.claim`` before starting it, and it gives the
        claim back however it ends."""
        try:
            self._hand_over_once(key, entry)
        except Exception:  # never a silent dead thread: logged, and tried again later
            with entry.lock:
                entry.job = None
                entry.handover_prios.clear()
            entry.handover_after = time.monotonic() + HANDOVER_RETRY
            log.exception("hand-over of %s failed; retrying", key[:8])
        finally:
            entry.claim.give()

    def _hand_over_once(self, key: str, entry: Entry) -> None:
        assert self.cfg.qbit is not None
        try:
            try:
                done = self.release(key, claimed=entry)
            except (RuntimeError, KeyError):
                if entry.claim.cancelled:
                    return  # removed while it released: nothing left to hand over
                raise
            if entry.claim.cancelled:
                return
            if not done.get("flushed", True):
                log.warning("hand-over of %s deferred: disk cache flush failed or timed out", key[:8])
                entry.handle.resume()
                entry.redial = True
                entry.handover_after = time.monotonic() + HANDOVER_RETRY
                return
            how = handover.mode(all_pieces=done["all_pieces"], wanted_done=done["wanted_done"])
            if how is None:
                with entry.lock:
                    entry.completion_on = 0
                    entry.handover_prios.clear()
                entry.handle.resume()
                entry.redial = True  # round 10: release() closed its peers' connections (``pause``)
                entry.handover_after = time.monotonic() + HANDOVER_RETRY  # not every tick
                return
            # Compute metainfo/save_path/pads before taking entry.lock, then atomically re-check completion_on,
            # snapshot priority_intent, build job, attach claim, and set entry.job so concurrent set_file_priority()
            # either clears completion_on BEFORE this section (aborting handover) or appends to handover_prios AFTER.
            meta_torrent = self.metainfo(key)
            save_path = entry.handle.status().save_path
            pads = _pads(entry.handle.torrent_file())
            with entry.lock:
                if not entry.completion_on:
                    entry.handover_prios.clear()
                    abort = True
                    job: handover.Job | None = None
                else:
                    abort = False
                    prios = self._intended_file_prios(entry, entry.handle)
                    job = handover.Job(key, meta_torrent, save_path, entry.category,
                                       [i for i, p in enumerate(prios) if p == 0], how,
                                       pads=pads)  # round 6: libtorrent's own pad files
                    entry.handover_prios.clear()
                    if not entry.claim.attach(job):
                        return  # a member's removal came first: qBittorrent never takes it
                    entry.job = job
            if abort:
                entry.handle.resume()
                entry.redial = True
                entry.handover_after = time.monotonic() + HANDOVER_RETRY
                return
            assert job is not None
            # Before qBittorrent's add: a restart from here on finishes the hand-over in qBittorrent rather than
            # loading the torrent again beside qBittorrent's copy (adopt.decide "finish_handover").
            self._save_meta(key, entry, handover=how)
            if job.cancelled:  # removed just now: remove() forgot its state first, so forget what we wrote
                with self.lock:
                    if self.entries.get(key) in (None, entry):
                        self._forget(key)
                return
            self.cfg.qbit.login()
            result = handover.hand_over(self.cfg.qbit, job)
            if result["outcome"] == "handed_over" and not job.cancelled:  # (a cancel's remove() did this)
                # qBittorrent now owns and runs the files on disk. Forward any concurrent set_file_priority() calls
                # before popping our entry; even if forwarding hits a transient QbitError, ALWAYS drop our handle
                # so libtorrent and qBittorrent can never resume concurrently on the same files (no split-brain).
                while True:
                    with self.lock, entry.lock:  # round 7: together, as ``remove`` (no swap between pop & removal)
                        if self.entries.get(key) is not entry or entry.job is not job or job.cancelled:
                            break
                        if not entry.handover_prios:
                            self._drop_entry(key)
                            if entry.handle.is_valid():
                                self.ses.remove_torrent(entry.handle, 0)  # the files stay: qBittorrent has them now
                            self._forget(key)  # round 8: under the lock too (``remove``)
                            break
                        ids, prio = entry.handover_prios.pop(0)
                    if qids := handover.qbit_ids(job.torrent, ids, job.pads):
                        try:
                            self.cfg.qbit.form("/api/v2/torrents/filePrio", {
                                "hash": key, "id": "|".join(map(str, qids)), "priority": str(prio),
                            })
                            if prio > 0:
                                self.cfg.qbit.form("/api/v2/torrents/start", {"hashes": key})
                        except handover.QbitError as exc:
                            log.warning("hand-over %s: failed forwarding filePrio %s (prio=%s) to qBittorrent: %s",
                                        key[:8], qids, prio, str(exc)[:200])
                            with self.lock, entry.lock:
                                if self.entries.get(key) is entry and not job.cancelled:
                                    entry.handover_prios.clear()
                                    self._drop_entry(key)
                                    if entry.handle.is_valid():
                                        self.ses.remove_torrent(entry.handle, 0)
                                    self._forget(key)
                            break
            log.info("handed over %s: %s", key[:8], result)
        except handover.QbitError as exc:
            with entry.lock:
                entry.job = None
                entry.handover_prios.clear()
            entry.handover_after = time.monotonic() + HANDOVER_RETRY
            entry.handover_note = str(exc)[:200]
            log.warning("hand-over of %s failed; retrying: %s", key[:8], str(exc)[:200])

    def shutdown(self, wait: float = 10.0) -> None:
        """SIGTERM (a redeploy, a gluetun restart): pause, and write every torrent's resume data before exiting, so
        the restart re-verifies nothing and downloads no piece twice."""
        self._stopping = True
        # Round 9 (found by the swap test's parallel repeat): a libtorrent alert is valid only until the next
        # ``pop_alerts``, so two threads popping invalidate each other's (Boost.Python.ArgumentError on
        # ``alert.params``, a resume save lost). SIGTERM's ``shutdown`` ran its pump beside the tick's: the tick stops
        # first, and this pump is the only one.
        self._stop.set()
        self._wake.set()  # the hash thread (#84) ends too
        if self._thread is not threading.current_thread():
            self._thread.join(5)
        self.ses.pause()
        events = []
        for key, entry in list(self.entries.items()):
            with self._skip_removed(entry.handle):
                if event := self._request_flush(key, entry):
                    events.append(event)
        deadline = time.monotonic() + wait
        while events and time.monotonic() < deadline:
            self._pump()
            events = [e for e in events if not e.is_set()]
            time.sleep(0.05)
        # Day 30: the next start's DHT begins with these nodes. After the resume data (the desk's review of #359): a
        # stalled disk delays this write, never the copies' resume data before the 30 s stop_grace_period.
        self._dht_keep(write=True)

    def close(self) -> None:
        """Stop for good, as SIGTERM does, then let the state folder go: a restart (tests, ``adopt``) may take it."""
        self._stop.set()
        self._thread.join(5)
        self.shutdown()
        with self.lock:
            for entry in list(self.entries.values()):
                self.ses.remove_torrent(entry.handle, 0)
                entry.cancel_saves()
            self.entries.clear()
        self._lock_file.close()

    # --- qBittorrent-shaped reads ---
    def info(self, key: str, entry: Entry) -> dict[str, Any]:
        with entry.lock:
            h = entry.handle
            gated = entry.gated
            completion_on = entry.completion_on
            st = h.status()
            ti = h.torrent_file() if st.has_metadata else None
            prios = self._intended_file_prios(entry, h) if st.has_metadata else []
            piece_size = ti.piece_length() if ti is not None else 0
            warm_speed_grace = entry.warm_speed_grace
            warm_speed_until = entry.warm_speed_until
            got_since_adopt = int(getattr(st, "total_payload_download", 0) or 0) - entry.warm_resume_payload
            read_at = time.monotonic()  # with the counter, under the same lock
            sent = None
            tracked = entry.warm_track_until > read_at
            if tracked:
                entry.warm_ticks.note(read_at - entry.warm_adopt_at, got_since_adopt)
                sent = entry.warm_ticks.rate()
            ticks = entry.warm_ticks
            disk_error, disk_error_since = entry.disk_error, entry.disk_error_since
            all_choked = False
            if warm_speed_until > 0.0:
                # Checked whatever has arrived: a choked peer still serves its allowed-fast pieces, so a few KiB may
                # arrive after the adopt while the swarm as a whole sends nothing.
                peers = h.get_peer_info()
                all_choked = bool(peers) and all(p.flags & lt.peer_info.remote_choked for p in peers)
        paused = bool(st.flags & lt.torrent_flags.paused) or not self.kill.up
        wanted = st.total_wanted or 0
        wanted_done = st.total_wanted_done
        done = bool(wanted) and wanted_done >= wanted
        if ti is not None and (gated or (done and completion_on == 0)):
            intended_wanted = self._intended_wanted_size(ti, prios)
            if intended_wanted > 0 and (gated or wanted < intended_wanted):
                fs = ti.files()
                pad = lt.file_storage.flag_pad_file
                prog = h.file_progress(flags=1)
                file_done = sum(
                    prog[i] for i in range(fs.num_files())
                    if not (fs.file_flags(i) & pad) and not (i < len(prios) and prios[i] == 0)
                )
                wanted = intended_wanted
                wanted_done = min(file_done, max(0, intended_wanted - 1))
                done = False
        if done and self._not_whole(entry, h, key):
            # Bug #84: "done" counts pieces whose hash passed; Gate reads a finished file straight from disk,
            # so it stays one byte short until libtorrent has written every block (``piece_states``)
            wanted_done = max(0, wanted - 1)
            done = False
        rate = st.download_rate
        carried = False
        if warm_speed_until > 0.0:
            now = read_at
            if paused or st.errc.value() or done or now >= warm_speed_until or rate >= warm_speed_grace:
                with entry.lock:
                    if entry.warm_speed_until == warm_speed_until:
                        entry.warm_speed_grace = 0
                        entry.warm_speed_until = 0.0
            elif st.num_peers > 0:
                # Riptide Neon audit item 1 (docs/GET-AND-PLAY.md "Riptide Neon v2 audit fixes"): the warm's old rate,
                # not one its peers send now (they may be connected and choked). It keeps the app's moderate opening
                # from snapping to 24 MiB; "dlspeed_carried" keeps it out of the fast tier, which needs a current rate.
                # #511 follow-up: carried until the counter's clusters after the burst give the swarm's own rate, never
                # on the smoothed rate alone, and always while every peer chokes us (``carry.reading``).
                rate, carried = carry.reading(warm_speed_grace, rate, sent, all_choked)
        if tracked and not carried and not (paused or st.errc.value() or done) and st.num_peers > 0 and (
                warm_speed_until <= 0.0 or rate >= warm_speed_grace or read_at >= warm_speed_until):
            # r5: past the grace, libtorrent's smoothed rate lags the swarm by 3-5 s both ways; the counter's last
            # spans bound it, so a swarm that falls (or stops) leaves the fast tier within a poll
            # (``carry.after_grace``).
            with entry.lock:
                rate = carry.after_grace(rate, ticks)
        s = lt.torrent_status.states
        # A failed write (``_disk_error``): libtorrent stopped the copy (upload mode or error) until the tick heals it.
        # Said only once it has held DISK_ERROR_HOLD (one failed write that clears at once ends no press). A full drive
        # with room again is not an error any more: the tick lifts the stop within DISK_HEAL_AFTER, so a press made
        # right after freeing space waits for it instead of ending.
        reason = ""
        if st.errc.value() or (disk_error and st.flags & lt.torrent_flags.upload_mode):
            reason = disk_error or "broken"
            held = not disk_error or time.monotonic() - disk_error_since >= DISK_ERROR_HOLD
            if not held or (reason == "disk_full" and self._room(st.save_path, max(0, (st.total_wanted or 0)
                                                                                    - st.total_wanted_done))):
                reason = ""
        if reason:
            state = "error"
        elif paused:
            state = "stoppedUP" if done else "stoppedDL"
        elif st.state in (s.checking_files, s.checking_resume_data):
            state = "checkingDL"
        elif st.state == s.downloading_metadata:
            state = "metaDL"
        elif done:
            state = "uploading" if st.upload_rate else "stalledUP"
        else:
            state = "downloading" if rate else "stalledDL"
        name = st.name or key
        left = max(0, wanted - wanted_done)
        return {
            "hash": key, "name": name, "state": state, "category": entry.category,
            "progress": (wanted_done / wanted) if wanted else 0.0,
            "dlspeed": rate, "dlspeed_carried": carried, "upspeed": st.upload_rate,
            # every received byte, before its piece verifies: the race's stall wake (app/race.py ``_stalled``)
            "payload": int(getattr(st, "total_payload_download", 0) or 0),
            "size": wanted, "total_size": st.total, "amount_left": left,
            "num_seeds": st.num_seeds, "num_leechs": max(0, st.num_peers - st.num_seeds),
            "save_path": st.save_path, "content_path": os.path.join(st.save_path, name),
            "added_on": entry.added_on, "completion_on": completion_on,
            "eta": int(left / rate) if rate else 8640000,
            "seq_dl": False, "f_l_piece_prio": False, "priority": 0,
            "engine": "opening", "deadlines": len(entry.deadlines.set),
            "overdue": entry.deadlines.overdue(time.monotonic()),
            "piece_size": piece_size,
            **({"error_reason": reason} if reason else {}),
        }

    def infos(self, hashes: set[str], category: str | None) -> list[dict[str, Any]]:
        with self.lock:
            items = list(self.entries.items())
        return [self.info(k, e) for k, e in items  # day 28: a warm is in no list, asked by its hash or not (lease.py)
                if (not hashes or k in hashes) and (category is None or e.category == category) and e.warm is None]

    def files(self, key: str) -> list[dict[str, Any]]:
        entry = self.entry(key)
        h = entry.handle
        if not h.status().has_metadata:
            return []
        ti = h.torrent_file()
        fs = ti.files()
        progress = h.file_progress(flags=1)  # piece granularity, as qBittorrent reports it
        # Lock-free read: ``files()`` must meet a swapped-out handle immediately so api.py's retry wrapper runs it
        # again on the new handle (r6); ``_intended_file_prios`` snapshots local refs to avoid any NoneType TOCTOU.
        prios = self._intended_file_prios(entry, h) if entry.gated else list(h.get_file_priorities())
        back = {0: 0, 1: 1, 2: 1, 3: 1, 4: 1, 5: 6, 6: 6, 7: 7}  # libtorrent's numbers to qBittorrent's
        plen = ti.piece_length()
        if any(fs.file_size(i) and progress[i] >= fs.file_size(i) for i in range(fs.num_files())):
            # Bug #84: a file is whole only once its pieces are written; Gate reads a whole file from disk
            unwritten = self._not_whole(entry, h, str(h.info_hash()))
            for i in range(fs.num_files()):
                first, last = fs.file_offset(i) // plen, (fs.file_offset(i) + fs.file_size(i) - 1) // plen
                if fs.file_size(i) and progress[i] >= fs.file_size(i) and any(first <= p <= last for p in unwritten):
                    progress[i] = fs.file_size(i) - 1
        return [{"index": i, "name": fs.file_path(i), "size": fs.file_size(i),
                 "progress": progress[i] / fs.file_size(i) if fs.file_size(i) else 1.0,
                 "priority": back.get(int(prios[i]), 1),
                 "piece_range": [fs.file_offset(i) // plen,
                                 max(fs.file_offset(i), fs.file_offset(i) + fs.file_size(i) - 1) // plen],
                 "is_seed": False} for i in range(fs.num_files())]

    def properties(self, key: str) -> dict[str, Any]:
        h = self.entry(key).handle
        st = h.status()
        ti = h.torrent_file() if st.has_metadata else None
        return {"save_path": st.save_path, "piece_size": ti.piece_length() if ti else 0,
                "pieces_num": ti.num_pieces() if ti else 0, "pieces_have": st.num_pieces}

    def _not_whole(self, entry: Entry, h: Any, key: str) -> set[int]:
        """Pieces that keep a torrent or a file from reading whole (bug #84): had but not known to be in the
        file yet (``_held``), or wanted and still in the download queue not had. libtorrent's byte counts
        (``total_wanted_done``, ``file_progress``) take a piece in once its hash passed, a moment before its had bit
        is set and while its blocks are still on their way to the disk; Gate reads a whole file from disk. A
        priority-0 piece left in the queue counts for nothing. Empty with the off switch."""
        if os.environ.get(SERVE_UNWRITTEN) == "1":
            return set()
        had, queue, held = self._held(entry, h, key)
        return held | {i for i in queue if (i >= len(had) or not had[i]) and h.piece_priority(i) > 0}

    def piece_states(self, key: str) -> list[int]:
        """qBittorrent's pieceStates: 0 missing, 1 downloading, 2 had. Had means in the file (bug #84): a reader
        (Gate) serves a had piece's bytes from the file at once, so a piece is 2 only once libtorrent has written
        every block of it.

        libtorrent 2.0 says had earlier: ``status().pieces`` is ``piece_picker::have_piece``, true as soon as the
        piece's hash passed, and 2.0 hashes the blocks from its store buffer while the disk thread may still be
        writing them (piece_picker.cpp ``have_piece``, ``piece_passed``). The piece leaves the download queue only in
        ``piece_flushed``, which runs once the hash passed and the last block's write completed
        (``mark_as_finished`` from ``peer_connection::on_disk_write_complete``). So a piece still in
        ``get_download_queue()`` is not in the file yet, whatever ``pieces`` says: it is 1, and a reader keeps
        waiting for it like any piece still downloading. No timer, no added read: the queue is the one we already
        asked. The queue is read after the status: a piece flushed in between has left it and reads 2, and it is
        written.

        ``CLEARSTREAM_ENGINE_SERVE_UNWRITTEN=1`` is the off switch (had = hash passed, as before 24 Dec). One log line
        each time a piece was held this way and then landed: how long ``piece_states`` saw it unwritten (at the
        callers' polling grain) and how many on this copy, so production shows how often it happens.

        A piece whose write never lands (disk full, a write error) is never had: it stays 1, with one warning once
        it has waited UNWRITTEN_WARN. libtorrent itself then takes the had back (``piece_picker::write_failed``
        clears ``passed_hash_check``), and either stops downloading (upload mode, full or read-only disk) or puts the
        torrent in error (``handle_disk_error``; ``info`` reads ``error``).

        The queue says nothing once the torrent turns into a seed: libtorrent drops its piece picker then, while the
        last piece's blocks may still be on their way to the disk. A piece had at or after that is held until its
        bytes in the file hash right, or a flush proves it, or WRITTEN_CAP passes (written.py)."""
        e = self.entry(key)
        h = e.handle
        had, queued, held = self._held(e, h, key.lower())
        states = [2 if p else 0 for p in had]
        now = time.monotonic()
        for i in queued:
            if i < len(states) and states[i] == 0:
                states[i] = 1
        for i in held:
            if i < len(states):
                states[i] = 1
                if i in queued:
                    e.unwritten.setdefault(i, now)
        for i, since in list(e.unwritten.items()):
            if i in held:
                if i in queued and now - since >= UNWRITTEN_WARN and i not in e.unwritten_warned:
                    e.unwritten_warned.add(i)
                    log.warning("piece %s %d: had but not written after %d s; still held as downloading",
                                key[:8], i, round(now - since))
                continue
            e.unwritten.pop(i, None)
            e.unwritten_warned.discard(i)
            if states[i] == 2:
                e.unwritten_waits += 1
                log.info("piece %s %d: had %d ms before it was written; held until then (%d on this copy)",
                         key[:8], i, round((now - since) * 1000), e.unwritten_waits)
        return states

    def health(self) -> dict[str, Any]:
        st = self.ses.status()
        return {"vpn": "up" if self.kill.up else "down", "interface": self.cfg.torrent_interface,
                "listen_port": self.ses.listen_port(), "dht_nodes": st.dht_nodes,
                "torrents": sum(1 for e in list(self.entries.values()) if e.warm is None),
                "tunnel_changes": self.kill.changes, "libtorrent": lt.__version__, "api": API_VERSION,
                "focus": FOCUS_MODE, "warm": lease.WARM_API, "warm_file": lease.WARM_FILE,
                # Round 7 (the desk's MINOR 5): copies of the state folder waiting to be restored (a refused .torrent,
                # qBittorrent not answering, a failed restore), retried every minute: counted, by number only
                "parked": len(self.parked)}
