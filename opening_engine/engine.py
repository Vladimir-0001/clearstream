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
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import libtorrent as lt

from opening_engine import (
    API_VERSION,
    FOCUS_MODE,
    adopt,
    dhtstate,
    handover,
    held,
    lease,
    logs,
    plan,
    trackers,
    vpn,
    warm,
)
from opening_engine.errors import Conflict, NoMetadata, Unknown, VpnDown

log = logging.getLogger("opening_engine")

TICK = 0.5
TOP_PRIORITY = 7  # libtorrent's top piece priority, the one ``set_piece_deadline`` gives (``Engine._raise``)
RESUME_EVERY = 60.0
HANDOVER_RETRY = 60.0
DHT_SEED_ONCE = 5.0  # day 30 (the desk's review of #359): one add of the known nodes per rebind, not one per socket
ADOPT_MOVE_WAIT = 1.0  # s an adopt's answer waits for its move (under the app's 2 s bound on the call)
FRESH_WAIT = 30.0  # round 5: s an adopted finished warm waits for resume data at its new path (``Engine._fresh``)
# The greedy layer (docs/OPENING-ENGINE.md "The greedy layer", 1 and 2), CLEARSTREAM_ENGINE_GREEDY=1. Defaults in the
# comments; the same values the Jetson prototype measured.
GREEDY: dict[str, Any] = {
    "request_timeout": 10,  # 60
    "piece_timeout": 5,  # 20
    "peer_timeout": 30,  # 120
    "strict_end_game_mode": False,  # True
    "connection_speed": 100,  # 30
    "torrent_connect_boost": 100,  # 30
    "min_reconnect_time": 10,  # 60
    "max_out_request_queue": 1500,  # 500
    "whole_pieces_threshold": 2,  # 20
    "request_queue_time": 2,  # 3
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
    lock: threading.Lock = field(default_factory=threading.Lock)
    warm: lease.Warm | None = None  # day 28, the greedy layer's warm (lease.py): in no list, gone when its lease ends
    # Round 5: an adopted warm that was finished waits for a fresh handle (``Engine._fresh``) on resume data naming
    # this save path (a realpath; "" none), until ``fresh_until`` (monotonic)
    fresh: str = ""
    fresh_until: float = 0.0
    adopted_to: str = ""  # round 7: the save path (a realpath) its adopt took it to, a warm no more
    redial: bool = False  # round 10: resumed after a pause; the tick adds it again so it dials its peers at once
    holds: dict[int, held.Held] = field(default_factory=dict)  # day 30 Riptide r6: each file's held opening piece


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
        self._resume_waiters: dict[str, threading.Event] = {}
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
        # Day 28 ("Slow first lookups"): the trackers' and DHT routers' names kept resolved while the tunnel is up
        self.warmer = warm.Warmer(warm.hosts(cfg.trackers, warm.DHT_BOOTSTRAP if cfg.dht else ()))
        # Day 30 (dhtstate.py): the DHT nodes known last run, added back when a listen socket comes up; the node
        # count logged 30 s and 120 s after the tunnel comes up, so the warm-up is measured in production
        self._dht_file = cfg.state / dhtstate.FILE
        self._dht_known = dhtstate.load(self._dht_file) if cfg.dht and cfg.dht_state else []
        self._dht_seeded = -DHT_SEED_ONCE  # monotonic time of the last _dht_seed
        self._dht_saved_at = time.monotonic()
        self._dht_report: list[tuple[float, int]] = []  # (when, seconds after the tunnel came up)
        if self._dht_known:
            log.info("dht: %d nodes known from the last run", len(self._dht_known))
        self._restore()
        self._thread = threading.Thread(target=self._loop, name="engine-loop", daemon=True)
        self._thread.start()
        threading.Thread(target=self._warm_loop, name="engine-warm", daemon=True).start()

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
            "close_redundant_connections": True,
            "validate_https_trackers": True,
            # Every tracker of every tier, at once: the curated list's ten are one UDP packet each, and Get & play
            # wants every peer any of them knows (libtorrent's defaults stop at the first that answers).
            "announce_to_all_trackers": True, "announce_to_all_tiers": True,
            **({"announce_port": self.cfg.announce_port} if self.cfg.announce_port else {}),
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
            h = self.ses.add_torrent(atp)
            entry = Entry(h, str(meta.get("category") or ""), int(meta.get("added_on") or time.time()),
                          bool(meta.get("play")), save_path=atp.save_path,
                          trackers_pending=bool(meta.get("trackers_pending")))
            self.entries[key] = entry
        if not meta:
            self._save_meta(key, entry)
        if decision.action == "recheck":
            h.save_resume_data()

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
        data = {"category": entry.category, "added_on": entry.added_on, "play": entry.play,
                "save_path": entry.save_path, "trackers_pending": entry.trackers_pending, **extra}
        if entry.warm is not None:
            data["warm"] = True  # (kept only so the next start removes its files: ``_drop_warm``)
        self._path("meta", key, "json").write_text(json.dumps(data))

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
            h = self.ses.add_torrent(atp)
            key = str(h.info_hash())
            if held is None:
                entry = Entry(h, category, int(time.time()), play, save_path=atp.save_path,
                              trackers_pending=atp.ti is None and not set(named) <= set(self.cfg.trackers),
                              warm=warming)
                self.entries[key] = entry
                self.parked.pop(key, None)  # round 7 (the desk's MAJOR 2): live now, its parked record goes
                if warming is not None and atp.ti is not None and warming.to_shape:  # a warm .torrent: at once
                    with entry.lock:
                        self._shape(entry, h.torrent_file())
                self._save_meta(key, entry)
                if torrent is not None:
                    self._path("torrents", key, "torrent").write_bytes(torrent)
                h.save_resume_data()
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
            try:
                # Round 7 (the desk's MAJOR 1): out of ``entries`` and out of the session together, under the lock a
                # swap (``_fresh``, ``_readd_all``) holds first: a swap either ran before (this removes its new
                # handle) or finds the entry gone and adds nothing back. (Not ``entry.lock``: ``_expire_warms`` calls
                # this holding it.)
                self.entries.pop(key, None)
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
                        self.ses.remove_torrent(self._add_handle(atp), lt.session.delete_files)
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
        with entry.lock:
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
            pick = entry.warm.pick
            picked = entry.warm.file if pick else None
            if h.status().is_finished:
                # Round 4 (found on real libtorrent): a warm whose opening was all in was "finished"; libtorrent then
                # disconnected its seeds ("torrent finished") and, wanting pieces again after the adopt, never dialled
                # a known seed again, not even through connect_peer: in a one-seed swarm the adopted copy got nothing
                # more. As after a tunnel change (``_readd_all``) it is taken out and added again from its resume
                # data, which dials at once. Round 5 (the desk's M1): not here, so the answer never waits for it; the
                # tick thread does it on the first resume data naming the new save path (``_alert``, ``_fresh``).
                entry.fresh = os.path.realpath(save_path)
                entry.fresh_until = time.monotonic() + FRESH_WAIT
            entry.warm = None
            entry.adopted_to = os.path.realpath(save_path)  # round 7: a repeated adopt answers ok
            # A warm magnet waits in upload mode until it is shaped; adopted before its metadata, nothing shapes it
            # any more, so the mode goes here (the greedy slow-catalog gate, 10:20 UTC: it never downloaded).
            h.unset_flags(lt.torrent_flags.upload_mode)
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
            if h.status().has_metadata:
                # Every piece back to libtorrent's default; round 4: for a warm whose file the app picked (a pack's
                # episode), only that file, every other at 0: the selection the press itself makes for a Get & play
                # of one episode (watch.select_pack_files, ``only``), so it never fetches another episode meanwhile.
                n = h.torrent_file().num_files()
                priorities = [4 if picked is None or i == picked else 0 for i in range(n)]
                h.prioritize_files(priorities)
                entry.priority_intent = priorities  # whole selection supersedes earlier per-file requests
            if moving:
                # fail_if_exist (round 2): a file that appeared since the check above is never replaced; the move
                # fails and the copy stays where it was, still whole.
                h.move_storage(save_path, lt.move_flags_t.fail_if_exist)
        self._save_meta(key, entry)  # (not a warm any more: kept, listed, handed over as any Play copy)
        h.save_resume_data()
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
                h.save_resume_data(lt.save_resume_flags_t.flush_disk_cache)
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
            _with_info(atp, entry.handle)
            if not self._swap(key, entry, atp, saved, paused, "adopt"):
                return
            if os.path.realpath(entry.save_path) != os.path.realpath(saved):
                entry.save_path = saved  # (a move that ended after the adopt's answer)
                self._save_meta(key, entry)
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
        if entry.play:  # day 30 Riptide r6: a Play copy stays sequential (an adopted warm's resume data may predate it)
            atp.flags |= lt.torrent_flags.sequential_download
        named = [t["url"] for t in entry.handle.trackers()]  # (round 7, the desk's NIT: for ``_recheck_handle``)
        hashes = entry.handle.info_hashes()
        self.ses.remove_torrent(entry.handle, 0)
        try:
            entry.handle = self._add_handle(atp)
        except RuntimeError as exc:
            log.warning("%s %s: not added again (%s); checked again from its metadata", what, key[:8],
                        type(exc).__name__)
            try:
                handle = self._recheck_handle(key, ti, save_path, prios, paused, play=entry.play, trackers=named,
                                              hashes=hashes)
            except Exception:  # round 9 (the desk's MINOR): any error here (a read, the trackers) parks it, never
                log.exception("%s %s: its recheck failed", what, key[:8])  # a dead handle
                handle = None
            if handle is None:
                self.entries.pop(key, None)
                self.parked[key] = adopt.Decision("wait", "its re-add failed")
                log.error("%s %s: not added again; parked, its files and state kept", what, key[:8])
                return False
            entry.handle = handle
        entry.deadlines.clear()  # libtorrent's were the old handle's; the next tick sets them again
        return True

    def _recheck_handle(self, key: str, ti: Any | None, save_path: str, prios: list[int], paused: bool, *,
                        play: bool = False, trackers: list[str] | None = None, hashes: Any = None) -> Any | None:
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
            return self._add_handle(atp)
        except RuntimeError:
            return None

    def _add_handle(self, atp: Any) -> Any:
        """``ses.add_torrent``, one place (a test makes it fail: the fresh handle's error path)."""
        return self.ses.add_torrent(atp)

    def _shape(self, entry: Entry, ti: Any) -> None:
        """A warm with its metadata: only its opening and tail guess are wanted (``lease.wanted``), in the file the app
        named (round 4, ``pick``) or else the largest."""
        assert entry.warm is not None
        fs = ti.files()
        file = entry.warm.file if entry.warm.file is not None else max(range(fs.num_files()), key=fs.file_size)
        keep = lease.wanted(self._span(ti, file), entry.warm)
        entry.handle.prioritize_pieces(lease.priorities(ti.num_pieces(), keep))
        entry.handle.unset_flags(lt.torrent_flags.upload_mode)  # (a magnet's: it asked for nothing until now)
        entry.warm.keep, entry.warm.shaped = frozenset(keep), True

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
                    self.ses.remove_torrent(self.ses.add_torrent(atp), lt.session.delete_files)
            except RuntimeError as exc:
                log.warning("warm %s: its files not removed: %s", key[:8], type(exc).__name__)
        adopt.forget(self.cfg.state, key)
        log.info("restart: %s warm removed", key[:8])

    def set_file_priority(self, key: str, ids: list[int], priority: int) -> None:
        entry = self.entry(key)
        with entry.lock:  # round 7 (the desk's MINOR 4): never between a swap's read of the priorities and its add
            priorities = (list(entry.priority_intent) if entry.priority_intent is not None
                          else list(entry.handle.get_file_priorities()) if entry.handle.status().has_metadata else [])
            for i in ids:
                wanted = {0: 0, 1: 4, 6: 6, 7: 7}[priority]  # qBittorrent's to libtorrent's
                entry.handle.file_priority(i, wanted)
                if 0 <= i < len(priorities):  # never grow storage for an invalid or not-yet-known file index
                    priorities[i] = wanted
                    entry.priority_intent = priorities  # setter accepted; getter completion may still be pending
            if priority == 0:
                for i in ids:
                    entry.windows.pop(i, None)  # a file nobody wants keeps no deadlines

    def pause(self, key: str, stop: bool) -> None:
        entry = self.entry(key)
        with entry.lock:  # round 7 (the desk's MINOR 4): as ``set_file_priority``
            if stop:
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

    def _refresh(self, entry: Entry) -> None:
        h = entry.handle
        if not h.is_valid():
            return
        st = h.status(lt.status_flags_t.query_pieces)
        if not st.has_metadata:
            return
        ti = h.torrent_file()
        now = time.monotonic()
        with entry.lock:
            if entry.warm is not None and entry.warm.to_shape:
                self._shape(entry, ti)
            unwanted = {i for i, p in enumerate(h.get_file_priorities()) if p == 0}
            for f in plan.expire(entry.windows, now, unwanted):
                del entry.windows[f]
            if not entry.windows and entry.play and not entry.told and entry.completion_on == 0:
                fs = ti.files()  # on metadata, before the app's first focus: the largest file's tail and head
                guess = max(range(fs.num_files()), key=fs.file_size)
                entry.windows[guess] = plan.Focus(file=guess, guessed=True)
            if not entry.windows and not entry.deadlines.set:
                return
            have = list(st.pieces)
            spans = {f: self._span(ti, f) for f in entry.windows}
            wanted = plan.merged(entry.windows, spans, have, now)
            if entry.warm is not None:  # day 28: never a deadline past a warm's opening (lease.Warm.only)
                wanted = entry.warm.only(wanted)
            sets, resets = entry.deadlines.diff(wanted, have, now)
            dead = dict(entry.deadlines.set)
            due = self._holds(entry, spans, have, now, moving=bool(st.download_rate) and entry.warm is None)
        for p in resets:
            h.reset_piece_deadline(p)
        for p, ms in sets:
            h.set_piece_deadline(p, ms)
        self._raise(h, dead, have)
        for file, piece, span, since in due:
            self._log_held(entry, h, st, file, piece, span, now - since, dead.get(piece), now)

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
            piece = held.first_missing(plan.opening(spans[f], focus), have)
            if hold.note(piece, moving, now) and piece is not None:
                due.append((f, piece, spans[f], hold.since))
        return due

    @staticmethod
    def _raise(h: Any, dead: dict[int, float], have: list[bool]) -> None:
        """Day 30 Riptide r6: a deadline piece back at the top priority. libtorrent applies a file priority on its disk
        thread and then sets every piece's priority from the files again, so a pack's selection (or an adopt's) landing
        after ``set_piece_deadline`` left the opening at 4, one more piece to the ordinary picker, and ``Deadlines``
        never sends a deadline twice. Never a piece at 0: its file is unwanted, and libtorrent dropped its deadline."""
        if not dead:
            return
        prios = h.get_piece_priorities()
        for p in dead:
            if p < len(have) and not have[p] and p < len(prios) and 0 < prios[p] < TOP_PRIORITY:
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
        while not self._stop.wait(TICK):
            try:
                self._tick()
            except Exception:
                log.exception("engine tick failed")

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
        self._expire_warms(time.monotonic())  # day 28: tunnel up or down, a warm's lease ends on time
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
        if now - self._peers_at > 5.0:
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
            self._refresh(entry)
            if save:
                entry.handle.save_resume_data()
            told = [w for w in entry.windows.values() if not w.guessed]  # the app's windows, not the engine's guess
            if self.cfg.qbit and handover.start_now(  # claimed here, before the thread waits (day 28)
                    entry.claim, completed=bool(entry.completion_on), playing=any(w.playing for w in told),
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
        event = threading.Event()
        self._resume_waiters[key] = event
        entry.handle.save_resume_data(lt.save_resume_flags_t.flush_disk_cache)
        deadline = time.monotonic() + 5.0
        while not event.is_set() and time.monotonic() < deadline:
            if self._stopping:
                return False  # round 10 (the desk's MAJOR): shutdown's own pump and save take it from here
            self._pump()
            time.sleep(0.02)
        path = self._path("resume", key, "resume")
        if not path.exists():
            return False  # nothing to come back from: keep the old handle
        atp = lt.read_resume_data(path.read_bytes())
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
            for alert in self.ses.pop_alerts():
                self._alert(alert)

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
            dialled = {p.ip for p in entry.handle.get_peer_info() if p.flags & lt.peer_info.local_connection}
            if dialled:
                self._dialled[key] = set(list(dialled)[:50])

    def _alert(self, alert: Any) -> None:
        key = str(alert.handle.info_hash()) if hasattr(alert, "handle") else ""
        if (isinstance(alert, lt.metadata_received_alert) and (held := self.entries.get(key)) is not None
                and held.warm is not None and held.warm.to_shape):
            with held.lock:  # day 28: a warm magnet is shaped at its metadata (lease.py)
                self._shape(held, alert.handle.torrent_file())
        if isinstance(alert, lt.listen_succeeded_alert) and self.kill.up:
            self._dht_seed()  # day 30: the socket's DHT starts from the nodes known before, not from nothing
            self._announce_all()  # the new tunnel's socket is up: tell trackers and the DHT now
        elif isinstance(alert, lt.save_resume_data_alert):
            buf = lt.write_resume_data_buf(alert.params)
            if key in self.entries:
                self._write_whole(self._path("resume", key, "resume"), buf)
            if event := self._resume_waiters.pop(key, None):
                event.set()
            if (entry := self.entries.get(key)) is not None and entry.fresh:
                self._fresh(key, entry, buf, alert.params.save_path)
        elif isinstance(alert, lt.save_resume_data_failed_alert):
            if event := self._resume_waiters.pop(key, None):
                event.set()
        elif isinstance(alert, lt.storage_moved_alert) and (entry := self.entries.get(key)) is not None:
            if entry.fresh:  # round 5: the adopt's move is done: the resume data naming the new path (``_fresh``)
                entry.handle.save_resume_data(lt.save_resume_flags_t.flush_disk_cache)
        elif isinstance(alert, lt.storage_moved_failed_alert) and (entry := self.entries.get(key)) is not None:
            entry.fresh = ""  # (the copy stays where it was, whole: its handle too)
            log.warning("libtorrent %s: %s", key[:8], logs.describe(alert))
        elif isinstance(alert, lt.metadata_received_alert) and key in self.entries:
            self._path("torrents", key, "torrent").write_bytes(self.metainfo(key))
            entry = self.entries[key]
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
        elif isinstance(alert, lt.torrent_finished_alert) and key in self.entries:
            entry = self.entries[key]
            if entry.warm is None:  # a warm's opening in is no completion: never handed over (lease.py)
                entry.completion_on = entry.completion_on or int(time.time())
            entry.handle.save_resume_data(lt.save_resume_flags_t.flush_disk_cache)
        elif alert.category() & lt.alert_category.error or os.environ.get("CLEARSTREAM_ENGINE_DEBUG"):
            log.warning("libtorrent %s: %s", key[:8], logs.describe(alert))  # never message(): it names the torrent

    # --- the hand-over ---
    def metainfo(self, key: str) -> bytes:
        saved = self._path("torrents", key, "torrent")
        if saved.exists():
            return saved.read_bytes()
        h = self.entry(key).handle
        if not h.status().has_metadata:
            raise NoMetadata(key)
        return handover.torrent_from_info(bytes(h.torrent_file().info_section()), [t["url"] for t in h.trackers()])

    def release(self, key: str) -> dict[str, Any]:
        """Flush to disk and stop, so qBittorrent can take it and the two never seed it at once."""
        h = self.entry(key).handle
        event = threading.Event()
        self._resume_waiters[key] = event
        h.save_resume_data(lt.save_resume_flags_t.flush_disk_cache)
        event.wait(10)
        h.pause()
        st = h.status(lt.status_flags_t.query_pieces)
        return {"ok": True, "all_pieces": all(st.pieces), "wanted_done": st.total_wanted_done >= st.total_wanted}

    def _hand_over(self, key: str, entry: Entry) -> None:
        """The one hand-over thread for ``key``: ``_tick`` took ``entry.claim`` before starting it, and it gives the
        claim back however it ends."""
        try:
            self._hand_over_once(key, entry)
        except Exception:  # never a silent dead thread: logged, and tried again later
            entry.job = None
            entry.handover_after = time.monotonic() + HANDOVER_RETRY
            log.exception("hand-over of %s failed; retrying", key[:8])
        finally:
            entry.claim.give()

    def _hand_over_once(self, key: str, entry: Entry) -> None:
        assert self.cfg.qbit is not None
        try:
            try:
                done = self.release(key)
            except (RuntimeError, KeyError):
                if entry.claim.cancelled:
                    return  # removed while it released: nothing left to hand over
                raise
            if entry.claim.cancelled:
                return
            how = handover.mode(all_pieces=done["all_pieces"], wanted_done=done["wanted_done"])
            if how is None:
                entry.handle.resume()
                entry.redial = True  # round 10: release() closed its peers' connections (``pause``)
                entry.handover_after = time.monotonic() + HANDOVER_RETRY  # not every tick
                return
            prios = entry.handle.get_file_priorities()
            job = handover.Job(key, self.metainfo(key), entry.handle.status().save_path, entry.category,
                               [i for i, p in enumerate(prios) if p == 0], how,
                               pads=_pads(entry.handle.torrent_file()))  # round 6: libtorrent's own pad files
            if not entry.claim.attach(job):
                return  # a member's removal came first: qBittorrent never takes it
            entry.job = job
            # Before qBittorrent's add: a restart from here on finishes the hand-over in qBittorrent rather than
            # loading the torrent again beside qBittorrent's copy (adopt.decide "finish_handover").
            self._save_meta(key, entry, handover=how)
            if job.cancelled:  # removed just now: remove() forgot its state first, so forget what we wrote
                self._forget(key)
                return
            self.cfg.qbit.login()
            result = handover.hand_over(self.cfg.qbit, entry.job)
            if result["outcome"] == "handed_over" and not entry.job.cancelled:  # (a cancel's remove() did this)
                with self.lock:  # round 7: together, as ``remove`` (no swap between the pop and the removal)
                    self.entries.pop(key, None)
                    if entry.handle.is_valid():
                        self.ses.remove_torrent(entry.handle, 0)  # the files stay: qBittorrent has them now
                    self._forget(key)  # round 8: under the lock too (``remove``)
            log.info("handed over %s: %s", key[:8], result)
        except handover.QbitError as exc:
            entry.job = None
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
        if self._thread is not threading.current_thread():
            self._thread.join(5)
        self.ses.pause()
        events = []
        for key, entry in list(self.entries.items()):
            event = threading.Event()
            self._resume_waiters[key] = event
            entry.handle.save_resume_data(lt.save_resume_flags_t.flush_disk_cache)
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
        for entry in list(self.entries.values()):
            self.ses.remove_torrent(entry.handle, 0)
        self.entries.clear()
        self._lock_file.close()

    # --- qBittorrent-shaped reads ---
    def info(self, key: str, entry: Entry) -> dict[str, Any]:
        h = entry.handle
        st = h.status()
        paused = bool(st.flags & lt.torrent_flags.paused) or not self.kill.up
        wanted = st.total_wanted or 0
        done = bool(wanted) and st.total_wanted_done >= wanted
        s = lt.torrent_status.states
        if st.errc.value():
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
            state = "downloading" if st.download_rate else "stalledDL"
        name = st.name or key
        left = max(0, wanted - st.total_wanted_done)
        return {
            "hash": key, "name": name, "state": state, "category": entry.category,
            "progress": (st.total_wanted_done / wanted) if wanted else 0.0,
            "dlspeed": st.download_rate, "upspeed": st.upload_rate,
            "size": wanted, "total_size": st.total, "amount_left": left,
            "num_seeds": st.num_seeds, "num_leechs": max(0, st.num_peers - st.num_seeds),
            "save_path": st.save_path, "content_path": os.path.join(st.save_path, name),
            "added_on": entry.added_on, "completion_on": entry.completion_on,
            "eta": int(left / st.download_rate) if st.download_rate else 8640000,
            "seq_dl": False, "f_l_piece_prio": False, "priority": 0,
            "engine": "opening", "deadlines": len(entry.deadlines.set),
            "overdue": entry.deadlines.overdue(time.monotonic()),
        }

    def infos(self, hashes: set[str], category: str | None) -> list[dict[str, Any]]:
        with self.lock:
            items = list(self.entries.items())
        return [self.info(k, e) for k, e in items  # day 28: a warm is in no list, asked by its hash or not (lease.py)
                if (not hashes or k in hashes) and (category is None or e.category == category) and e.warm is None]

    def files(self, key: str) -> list[dict[str, Any]]:
        h = self.entry(key).handle
        if not h.status().has_metadata:
            return []
        ti = h.torrent_file()
        fs = ti.files()
        progress = h.file_progress(flags=1)  # piece granularity, as qBittorrent reports it
        prios = h.get_file_priorities()
        back = {0: 0, 1: 1, 2: 1, 3: 1, 4: 1, 5: 6, 6: 6, 7: 7}  # libtorrent's numbers to qBittorrent's
        plen = ti.piece_length()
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

    def piece_states(self, key: str) -> list[int]:
        h = self.entry(key).handle
        st = h.status(lt.status_flags_t.query_pieces)
        states = [2 if p else 0 for p in st.pieces]
        for q in h.get_download_queue():
            i = q["piece_index"]
            if states[i] == 0:
                states[i] = 1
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
