"""The downloads disk never fills to its last byte (day 31; OPERATIONS.md "What Clearstream looks after by itself").

Before: Clearstream refused a new download under ``min_free_bytes`` (``torrents._require_space``), but nothing watched
the downloads already running. A download bigger than the free space filled the disk; qBittorrent then stopped it
with a file error and left it stopped after space came back, and a full disk fails every other write on it. The
Jetson soak: qBittorrent sat in ``error`` for 20 min on a full disk while Settings said "Online".

Now, once a minute, one read of qBittorrent's list (the shared one) and of the free space:
- **The free space** is the app's downloads folder's, or qBittorrent's own ``free_space_on_disk`` when that is less
  (its save path may be another volume; asked only near the floor or after a new error, and logged when low).
- **Under ``min_free_bytes``** every download still fetching is paused, and so is any that restarts while the disk
  stays low. Seeding and finished downloads are never touched, nor any Play copy (#390 review S3): a force-started
  or ``cs-forced`` one, one a Play waits for, a race's, or one a player opened.
- **The opening engine's copies** (day 31, the safe-updates team): paused too, unless someone is playing one right
  now (a Play waiting for it, a race's, one a player opened). One paused here that a press or a player then wants
  starts again within WAKE_SECONDS (``wake``); with room again they all start again.
- **Stopped by the full disk:** a download in ``error`` now that was fetching at the last look (a forced Play copy
  too, #390 re-review S5) while the disk is low. Never one stopped by an error of its own before (S4).
- **A copy someone plays that the full disk stopped** (#150 C, ``heal``): starts again as soon as ``min_free_bytes``
  is free, looked at every WAKE_SECONDS, not at the next minute's look with RESUME_MARGIN to spare. The guard never
  pauses a played copy, so it may fetch at the floor; the viewer's player carries on by itself.
- **Once ``min_free_bytes`` + RESUME_MARGIN is free again,** exactly those start again: what the guard paused and what
  the full disk stopped, a forced copy force-started again. The others stay as they were. Kept in the settings table,
  so a restart remembers them.
- **Settings says so** (``note``, ``stopped``): the header's "Downloads stopped: disk full", and for the
  administrator downloads stopped on an error of their own too.

Fail closed: when neither free space can be read, or qBittorrent doesn't answer, nothing changes (``cant_tell``).
Everyone's downloads are paused alike, and what a member is told names no account, title or count (docs/SECURITY.md).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
import time
from typing import Any

log = logging.getLogger(__name__)

CHECK_SECONDS = 60.0
WAKE_SECONDS = 2.0  # while an engine copy is paused or a played copy stopped (``wake``, ``heal``): how soon it starts
ENGINE_AWAY_SAY = 600.0  # #404 review N1: an engine that doesn't answer is logged at most this often
FORCED_TAG = "cs-forced"  # watch.FORCED_TAG: a copy Play force-started (S3)
RESUME_MARGIN = 2 * 1024**3  # resume only this far above the floor, so it doesn't pause and resume every minute
KEY = "diskguard.paused"  # settings table: {"paused", "full", "forced"} hash lists (a bare list: day 31's first form)
# Force-started copies (forcedDL, forcedMetaDL) are Play's own (#390 review S3): never paused.
FETCHING = {"downloading", "stalledDL", "metaDL", "queuedDL", "checkingDL", "allocating"}
FORCED_STATES = {"forcedDL", "forcedMetaDL"}
STOPPED = {"error", "missingFiles"}  # unfinished downloads qBittorrent stopped on a fault
NEAR = 2  # within the floor + NEAR x RESUME_MARGIN, qBittorrent's own free space is asked too
FULL_NOW_SECONDS = 2.0  # error-ends-press: drive_full's own free-space reading is reused this long
RECENT_LOW = 300.0  # #399 N1: a low reading this recent still makes a download that just errored the disk's


def _hash(t: dict[str, Any]) -> str:
    return str(t.get("hash") or "").lower()


def _unfinished(t: dict[str, Any]) -> bool:
    return bool(t.get("hash")) and float(t.get("progress", 0) or 0) < 1


def _play_held(t: dict[str, Any]) -> bool:
    """#399 B1: Play still holds this copy: force start on, or Play's ``cs-forced`` tag (``watch.force_now``)."""
    tags = {x.strip() for x in str(t.get("tags") or "").split(",")}
    return bool(t.get("force_start")) or FORCED_TAG in tags


def _forced(t: dict[str, Any]) -> bool:
    tags = {x.strip() for x in str(t.get("tags") or "").split(",")}
    return bool(t.get("force_start")) or t.get("state") in FORCED_STATES or FORCED_TAG in tags


def playing_copies(state: Any) -> set[str]:
    """#390 review S3: the copies someone is playing or waiting to play. Play's waits (``watch._play_stages``), the
    race's copies, and every copy a player has opened (``partial``'s openings). The disk guard never pauses them and
    the fake sweep never removes them (#997)."""
    from app import race, watch

    live = set(watch._play_stages(state))
    for r in list(race._races(state).values()):
        live |= set(r.copies) | ({r.handle} if r.handle else set())
    gate = getattr(state, "_partial_gate", None)
    if gate is not None:
        live |= set(gate.openings)
        # #404 review B2: and every copy being read right now (``_reading``: "hash:index" -> open reads). After a
        # restart ``openings`` starts empty while a viewer's player reconnects and reads on.
        live |= {str(key).split(":", 1)[0] for key, count in dict(getattr(gate, "_reading", {})).items()
                 if count > 0}
    return {str(h).lower() for h in live}


class DiskGuard:
    def __init__(self, state: Any) -> None:
        self.state = state
        self.low = False
        self.free: int | None = None
        self.cant_tell = False
        self.fetching_seen: set[str] = set()  # fetching (forced or not) at the last look (#390 review S4, S5)
        self.forced_seen: set[str] = set()  # of those, the force-started ones (S5)
        self.errored_seen: set[str] = set()  # stopped (error, missingFiles) at the last look
        self.stopped_full = 0  # downloads the full disk stopped, still stopped (for Settings)
        self.stopped_other = 0  # downloads stopped on an error of their own (the administrator's line)
        self.low_at: float | None = None  # monotonic time of the last reading under the floor (#399 N1)
        self.unsaved = False  # released() changed the sets: saved at the next look (the desk's re-check, N2)
        self.paused: set[str] = set()
        self.full: set[str] = set()  # stopped by the full disk: resumed with the rest
        self.forced: set[str] = set()  # of paused and full, the forced Play copies: force-started again (S5)
        self.engine_paused: set[str] = set()  # the opening engine's Play copies paused here (safe updates, day 31)
        self.engine_away_said = float("-inf")  # loop time the engine's silence was last logged (#404 review N1)
        self.now_free: int | None = None  # full_now's last reading (error-ends-press)
        self.now_at = float("-inf")  # and its monotonic time
        self.now_low_at: float | None = None  # a full_now reading under the floor the next look hasn't taken yet
        # #1064 r1 (the desk): ``heal``'s resume and a person's pause (``pausing``) take turns, so a pause sent while a
        # resume is on its way is never undone by it
        self.turn = asyncio.Lock()
        raw = None
        with contextlib.suppress(Exception):  # a fresh database, or a locked one: start with nothing kept
            raw = state.db.get_setting(KEY)
        try:
            kept = json.loads(raw) if raw else {}
        except ValueError:
            kept = {}
        if isinstance(kept, list):
            kept = {"paused": kept}
        if isinstance(kept, dict):
            self.paused, self.full, self.forced, self.engine_paused = (
                {str(h) for h in kept.get(k) or []} for k in ("paused", "full", "forced", "engine"))
        if self.paused or self.full or self.engine_paused:
            self.low = True  # kept before a restart: still ours to resume

    def _qbittorrent(self) -> Any:
        return getattr(self.state.qbit, "qbittorrent", self.state.qbit)  # the router's qBittorrent, never the engine

    def _engine(self) -> Any:
        return getattr(self.state.qbit, "opening", None)  # the opening engine (engine.EngineRouter), if there is one

    def _playing(self) -> set[str]:
        """#390 review S3: never paused, whatever the disk says (``playing_copies``); with the force-start tag and
        state checked per torrent in ``check``."""
        return playing_copies(self.state)

    def _save(self) -> None:
        self.state.db.set_setting(KEY, json.dumps({"paused": sorted(self.paused), "full": sorted(self.full),
                                                   "forced": sorted(self.forced),
                                                   "engine": sorted(self.engine_paused)}))

    async def _pause_engine(self, playing: set[str]) -> int:
        """Day 31 (the safe-updates team; HEADLESS.md what's left #4): the opening engine's copies still fetching are
        paused too, as qBittorrent's are: they write the same downloads disk, and before they kept going (exempt).
        Never one someone is playing right now: a Play waiting for it, a race's, or one a player opened. An engine
        that doesn't answer changes nothing."""
        engine = self._engine()
        if engine is None:
            return 0
        try:
            rows = await engine.torrents()
            fetching = sorted(_hash(t) for t in rows if _unfinished(t) and t.get("state") in FETCHING
                              and _hash(t) not in playing and _hash(t) not in self.engine_paused)
            if fetching:
                await engine.pause(fetching)
                self.engine_paused |= set(fetching)
        except Exception as exc:  # noqa: BLE001 - #404 review B1: the engine away changes nothing this minute
            self._engine_away(exc)
            return 0
        return len(fetching)

    def _engine_away(self, exc: BaseException) -> None:
        """#404 review N1: said once per ENGINE_AWAY_SAY seconds, as a warning with no traceback."""
        now = asyncio.get_running_loop().time()
        if now - self.engine_away_said >= ENGINE_AWAY_SAY:
            self.engine_away_said = now
            log.warning("disk guard: the opening engine didn't answer", extra={"error": type(exc).__name__})

    async def wake(self) -> list[str]:
        """An engine copy paused here that someone now plays (a press, a race, a player opened it) starts again at
        once, low disk or not: the watcher comes first. Called every WAKE_SECONDS while any is paused (in memory only:
        no client is asked unless there is one to wake)."""
        engine = self._engine()
        if engine is None:  # #404 review B3: the engine was switched off since: nothing of it left to resume
            self.engine_paused.clear()
            return []
        again = sorted(self.engine_paused & self._playing())
        if not again:
            return []
        try:
            await engine.resume(again)
        except Exception as exc:  # noqa: BLE001 - tried again WAKE_SECONDS later
            self._engine_away(exc)
            return []
        self.engine_paused -= set(again)
        log.info("a paused Play copy is being played; started again", extra={"copies": len(again)})
        await asyncio.to_thread(self._save)
        return again

    def _stopped_played(self) -> set[str]:
        """The copies the full disk stopped that someone plays now (``heal``'s to start again)."""
        return self.full & self._playing() if self.full else set()

    async def heal(self) -> list[str]:
        """#150 C (docs/OPENING-ENGINE.md "A full drive ends the press"): a copy the full disk stopped that someone
        plays starts again as soon as the floor is free, low or not; a forced one is force-started again. Before, it
        waited for RESUME_MARGIN above the floor and the next minute's look: drill C's viewer stood still for minutes
        with room enough. Called every WAKE_SECONDS while there is one; the others still wait for the margin."""
        if not self._stopped_played():
            return []
        floor = int(self.state.settings.min_free_bytes)
        free = await self._free(floor, False)
        if free is None or free < floor:
            return []
        async with self.turn:
            # #1064 r1 (the desk): looked at again after the wait for the free space: a copy a person paused
            # meanwhile (``released``) is theirs now, and one paused while this resume is on its way waits its turn
            again = sorted(self._stopped_played())
            if not again:
                return []
            forced = sorted(self.forced & set(again))
            qbit = self._qbittorrent()
            try:
                await qbit.resume(again)
                if forced:
                    await qbit.force_start(forced)  # S5: a Play copy goes back to the front of the queue
            except Exception:  # noqa: BLE001 - qBittorrent away: tried again WAKE_SECONDS later
                return []
            self.full -= set(again)
            self.paused -= set(again)
            self.forced -= set(forced)
            self.stopped_full = max(0, self.stopped_full - len(again))
        log.info("a Play copy the full disk stopped is being played; room again, started again",
                 extra={"free": free, "floor": floor, "copies": len(again), "forced": len(forced)})
        await asyncio.to_thread(self._save)
        return again

    async def _free(self, floor: int, new_errors: bool) -> int | None:
        """The least free space of the two: the app's downloads folder, and qBittorrent's own when it may matter."""
        local: int | None = None
        with contextlib.suppress(OSError):
            local = await asyncio.to_thread(lambda: shutil.disk_usage(self.state.settings.downloads_dir).free)
        theirs: int | None = None
        if local is None or local < floor + NEAR * RESUME_MARGIN or new_errors:
            with contextlib.suppress(Exception):  # qBittorrent doesn't say: the app's reading decides
                theirs = await self._qbittorrent().free_space()
            if theirs is not None and theirs < floor:
                log.warning("qBittorrent reports its downloads disk nearly full",
                            extra={"free_space_on_disk": theirs, "floor": floor, "app_free": local})
        known = [f for f in (local, theirs) if f is not None]
        return min(known) if known else None

    async def check(self) -> str:
        """One look: "low", "ok", or "cant_tell". Pauses or resumes as the module docstring says."""
        floor = int(self.state.settings.min_free_bytes)
        qbit = self._qbittorrent()
        try:
            torrents = await qbit.torrents()
        except Exception:  # noqa: BLE001 - qBittorrent away (any client error): nothing changes this minute
            self.cant_tell = True
            return "cant_tell"
        if self.unsaved:  # a pause since the last look: on disk before anything else, so a restart honours it
            self.unsaved = False
            await asyncio.to_thread(self._save)
        errored = {_hash(t) for t in torrents if _unfinished(t) and t.get("state") in STOPPED}
        free = await self._free(floor, bool(errored - self.errored_seen))
        if free is None:
            self.cant_tell = True
            return "cant_tell"
        self.free, self.cant_tell = free, False
        # S4, S5: stopped since the last look while it was fetching (forced or not), with the disk low now: the disk
        # stopped it. qBittorrent stops writing once it's full, so the disk is still low at the next look.
        newly = {_hash(t) for t in torrents if _unfinished(t) and t.get("state") == "error"} & self.fetching_seen
        now = time.monotonic()
        taken, self.now_low_at = self.now_low_at, None
        if free < floor:
            self.low_at = now
        elif taken is not None and (newly or self.full & errored) and now - taken <= RECENT_LOW:
            # error-ends-press: the drive filled and freed between two looks, but a press read it under the floor
            # (full_now): that reading is the guard's low reading, so the copies it stopped resume below (#399 N1)
            self.low, self.low_at = True, max(self.low_at or taken, taken)
        # #399 N1: a disk that filled and freed within the minute still stopped them: a low reading a few minutes old
        # counts, so they're resumed, never left as "stopped on an error"
        # the desk's re-check (N1): only while still low, so an error of its own after the resume isn't "disk full"
        if free < floor or (self.low and self.low_at is not None and now - self.low_at <= RECENT_LOW):
            self.full |= newly
            self.forced |= newly & self.forced_seen
        self.full &= errored | self.paused  # resumed or removed by someone meanwhile: no longer ours
        # #399 B1: force start goes back only on a copy whose Play still holds it (its row still forced or tagged):
        # one whose Play ended meanwhile (Back, sweep_forced) resumes in the queue like any download
        self.forced = {_hash(t) for t in torrents if _hash(t) in self.forced and _play_held(t)}
        live = [t for t in torrents if _unfinished(t) and (t.get("state") in FETCHING or t.get("state") in
                                                           FORCED_STATES)]
        self.fetching_seen = {_hash(t) for t in live}
        self.forced_seen = {_hash(t) for t in live if _forced(t)}
        self.errored_seen = errored
        self.stopped_full = len(self.full & errored)
        self.stopped_other = len(errored - self.full)
        if free < floor:
            playing = self._playing()
            fetching = sorted(_hash(t) for t in live if t.get("state") in FETCHING and not _forced(t)
                              and _hash(t) not in playing)
            new = (set(fetching) | self.full) - self.paused
            if fetching:
                await qbit.pause(fetching)
            # #404 review B1: qBittorrent's pauses are ours (and saved) before the engine is asked, so an engine that
            # fails can never leave them paused with nobody to resume them
            was_low = self.low
            self.paused |= set(fetching)
            self.low = True
            await asyncio.to_thread(self._save)
            engine = await self._pause_engine(playing)
            if engine:
                await asyncio.to_thread(self._save)
            if not was_low or new or engine:
                log.warning("downloads disk nearly full; downloads paused",
                            extra={"free": free, "floor": floor, "paused": len(fetching), "stopped": len(self.full),
                                   "engine_paused": engine})
            return "low"
        if self.low and free >= floor + RESUME_MARGIN:
            ours = sorted(self.paused | self.full)
            again = sorted(self.forced & set(ours))  # pruned above against this look's rows (#399 B1)
            try:
                if ours:
                    await qbit.resume(ours)
                if again:
                    await qbit.force_start(again)  # S5: a Play copy goes back to the front of the queue
            except Exception:  # noqa: BLE001 - qBittorrent away: try again next minute, still "low"
                self.cant_tell = True
                return "cant_tell"
            self.paused.clear()
            self.full.clear()
            self.forced.clear()
            self.stopped_full = 0
            # #404 review B3: the engine's own, apart: switched off since (no engine), there's nothing to resume and
            # they're dropped; not answering, they wait for the next minute without holding qBittorrent's back
            engine, engine_ours = self._engine(), sorted(self.engine_paused)
            if engine is None:
                self.engine_paused.clear()
            elif engine_ours:
                try:
                    await engine.resume(engine_ours)
                    self.engine_paused.clear()
                except Exception as exc:  # noqa: BLE001
                    self._engine_away(exc)
            self.low = bool(self.engine_paused)
            if not self.low:
                log.info("downloads disk has room again; downloads resumed",
                         extra={"free": free, "resumed": len(ours), "forced": len(again), "engine": len(engine_ours)})
            await asyncio.to_thread(self._save)
        return "low" if self.low else "ok"

    def full_now(self) -> bool:
        """Error-ends-press: the downloads folder is under the floor now. A press on a qBittorrent copy that just
        stopped in "error" can't wait for the next look (up to CHECK_SECONDS); one ``disk_usage`` of the app's folder,
        reused for FULL_NOW_SECONDS. Can't tell: False (the minute's look still decides)."""
        now = time.monotonic()
        if now - self.now_at >= FULL_NOW_SECONDS:
            self.now_at, self.now_free = now, None
            with contextlib.suppress(Exception):  # no settings or folder: can't tell
                self.now_free = shutil.disk_usage(self.state.settings.downloads_dir).free
        low = False
        with contextlib.suppress(Exception):
            low = self.now_free is not None and self.now_free < int(self.state.settings.min_free_bytes)
        if low:
            self.now_low_at = self.now_at  # the next look counts it as its own low reading (check)
        return low

    def low_unseen(self) -> bool:
        """A full_now reading under the floor that the next look hasn't taken yet: room may be back, but the copies
        that stopped then are resumed at that look, so a press keeps them meanwhile."""
        return self.now_low_at is not None and time.monotonic() - self.now_low_at <= RECENT_LOW

    def _held(self) -> bool:
        """What the words go by (#404 re-check item 1): downloads held now (qBittorrent's paused or stopped by the
        full disk), or the disk under the floor now; not ``low``, which stays on while an engine that doesn't answer
        keeps its copies' resume for the next minute, after room came back."""
        floor = int(self.state.settings.min_free_bytes)
        return bool(self.paused or self.full) or (self.free is not None and self.free < floor)

    @contextlib.asynccontextmanager
    async def pausing(self, info_hash: str) -> Any:
        """#1064 r1 (the desk): a person's pause of this copy, in turn with ``heal``'s resume: sent after a resume on
        its way, never before it; once it is sent the copy is theirs (``released``)."""
        async with self.turn:
            yield
            self.released(info_hash)

    def stopped_play(self, raw: dict[str, Any]) -> None:
        """#1064 r1 (the desk): a Play copy Play read as stopped by the full drive (``drive_full``) is the guard's to
        start again, even one that started and stopped between two looks (never in ``fetching_seen``). Never one
        already stopped at the last look: that one's stop is the look's to judge (S4)."""
        h = _hash(raw)
        if not h or h in self.full or h in self.errored_seen:
            return
        self.full.add(h)
        if _play_held(raw):
            self.forced.add(h)
        self.unsaved = True

    def released(self, info_hash: str) -> None:
        """#399 S1: someone paused or let go of this copy after the full disk stopped it (the race putting a copy to
        sleep or switching away from it, Play's Back, a person's Pause): it's theirs now, so the guard won't resume
        or re-force it when room returns."""
        h = info_hash.lower()
        self.unsaved = self.unsaved or h in self.full | self.forced | self.paused
        self.full.discard(h)
        self.forced.discard(h)
        self.paused.discard(h)

    def let_go(self, info_hash: str) -> None:
        """Play let go of this copy (Back, ``/keep``, the race keeping its winner downloading): no force start any more,
        but it stays the guard's, so a copy the full disk stopped is resumed in the queue when room returns (the
        desk's re-check of #399, B1: Day 29's "leaving the wait keeps downloading"). A pause after it calls
        ``released``."""
        h = info_hash.lower()
        self.unsaved = self.unsaved or h in self.forced
        self.forced.discard(h)

    def note(self, *, admin: bool = True) -> str | None:
        """The problem in plain words for Settings and the Health page; None when there is none. Only the
        administrator's says the free bytes (members see storage coarse: SECURITY.md, day 30)."""
        if not self._held():
            return None
        floor = int(self.state.settings.min_free_bytes) + RESUME_MARGIN
        free = f" ({self.free / 1024**3:.1f} GB free)" if admin and self.free is not None else ""
        return (f"The downloads disk is nearly full{free}, so downloads are paused. They start again by themselves "
                f"once {floor / 1024**3:.0f} GB is free: delete something you've watched, or add space.")

    def stopped(self, *, admin: bool = True) -> str | None:
        """The header's words (app.js ``serviceIssues``) when qBittorrent stopped downloads; None when none are.
        A member hears only the disk-full state (everyone's), never a count or another account's own error."""
        if self.stopped_full and admin:
            return f"{self.stopped_full} download{'s' if self.stopped_full > 1 else ''} stopped: disk full"
        if self.stopped_full:
            return "Downloads stopped: disk full"
        if self._held():
            return "Downloads paused: disk nearly full"
        if self.stopped_other and admin:
            n = self.stopped_other
            return f"{n} download{'s' if n > 1 else ''} stopped on an error"
        return None

    async def run_forever(self) -> None:
        last = None
        while True:
            now = asyncio.get_running_loop().time()
            try:
                if last is None or now - last >= CHECK_SECONDS:
                    last = now
                    await self.check()
                else:
                    if self.engine_paused:
                        await self.wake()
                    if self.full:
                        await self.heal()
            except Exception:  # keep the loop alive (a locked database)
                log.exception("disk guard check failed")
            quick = False
            with contextlib.suppress(Exception):  # #150 C: a played copy the full disk stopped is looked at often too
                quick = bool(self.engine_paused or self._stopped_played())
            await asyncio.sleep(WAKE_SECONDS if quick else CHECK_SECONDS)


def drive_full(state: Any, raw: dict[str, Any]) -> bool:
    """Error-ends-press (docs/OPENING-ENGINE.md "A full drive ends the press"): a stopped download stopped by a full
    drive, not by a fault of its own. The opening engine says so itself (``error_reason``, after its 2 s hold);
    qBittorrent only says "error", so its row counts when this guard reads the drive low or stopped that one, or the
    drive reads under the floor now (``full_now``: the guard looks once a minute) or did since the last look."""
    if raw.get("error_reason"):
        return raw["error_reason"] == "disk_full"
    if str(raw.get("state", "")) != "error":
        return False
    guard = service(state)
    if _hash(raw) in guard.full:
        return True
    if guard.low or guard.full_now() or guard.low_unseen():
        guard.stopped_play(raw)  # #1064 r1: tracked, so the guard starts it again when room comes back
        return True
    return False


def service(state: Any) -> DiskGuard:
    """The app's disk guard (one per AppState)."""
    guard = getattr(state, "_diskguard", None)
    if guard is None:
        guard = DiskGuard(state)
        state._diskguard = guard
    return guard
