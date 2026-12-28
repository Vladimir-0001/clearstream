"""Day 27, the race team (docs/GET-AND-PLAY.md "Day 27: racing copies from the press").

A Get & play press used to fetch one copy and start another only after 45 s (the page's swap rule). Production's
real presses (getplay-d27/REPORT.md) lost 19-97 s on every swap. Now the SERVER races copies from the press:

1. The press's own add (the page's copy, the race's ``handle``) is joined by up to RACE_COPIES - 1 more copies of the
   same title from the account's own lookup (``partners``): at most one tier apart (TIER_ORDER), never a copy of
   unknown quality or a cam, in an understood language, with RACE_MIN_SEEDERS sharing it where the lookup has them.
   They are added at the back of qBittorrent's queue and never moved up: they never take a download slot or a place
   from the family's other downloads. Day 28: with the opening engine on and healthy they go to the engine instead,
   as the press's own add does (``engine.PARTNER``), so they get its deadlines; it has no queue. Day 28 round 3 (the
   lazy race): they are chosen at the press but added only once the press's own copy looks slow (``_slow``); until
   then that copy plays the moment its opening is in, so a healthy press costs nothing.
2. The winner is the first copy whose opening is ready AND that looks sustainable: SUSTAIN_PEERS peers or seeds
   connected, and a rate over the last RATE_WINDOW seconds above the file's bitrate (the owner's concern: a good
   burst from one peer, then he drops). A ready copy that doesn't look sustainable waits READY_GRACE for one that
   does, and wins after it if none does (a press is never stranded).
3. The runner-up is paused as a reserve once its opening is on disk; any other copy is removed with its data at once.
   The reserve goes once the winner is RESERVE_AHEAD of film ahead of the play position, or RESERVE_SHARE in.
4. After the win (``_watch``): a winner slower than its bitrate whose lead shrinks for WEAK_SECONDS has the reserve
   resumed; a winner with no peers, or next to nothing arriving, for DEAD_SECONDS hands over to the reserve: the
   reserve becomes the press's copy, at the same film time (the play position is carried to its file), with the
   server's words on the row. The player itself doesn't switch files mid-film (a limit).

The page keeps ONE wait. It never learns the partners' hashes: the account's availability answer hides them, and the
row of the page's own copy stands for the winner (``rewrite``). So app.js and the TV app needed no change.

Rule 9: only this press's own adds are paused or removed, and never one another account added, joined or watched
since (``_ours``). The races are per account: another member's ask never reads, drives or sees one (``rewrite``).

Day 28 (GET-AND-PLAY.md "Day 28: the race's safety round"): every partner and reserve is kept on disk
(``JOURNAL``) while the race holds it, so a copy a restart, an error or a failed removal left behind is removed by
``sweep_left``, never one someone took part in since.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import Any

from app import diskguard, engine, legalhold, saves
from app.qbit import QbitError
from app.releases import GIANT_PIECE_BYTES, TIER_ORDER, estimated_piece_bytes, learned_piece_bytes, picture_rank

log = logging.getLogger(__name__)

RACE_COPIES = 3  # copies one press races, its own add included
RACE_MIN_SEEDERS = 5  # partners with this many sharing come first; fewer only when the lookup has no more
TIER_GAP = 1  # a partner at most this many tiers (TIER_ORDER) from the press's own copy
RACE_TIERS = TIER_ORDER[:4]  # 2160, 1080, 720, sd: cams never race; "unknown" only as below
UNKNOWN_SEEDERS, UNKNOWN_TIMES = 20, 5  # an "unknown" copy races only with this many sharing and this many times the
# press's copy's; it may win only once its file's probe shows at least the press's copy's resolution (ROADMAP)
SUSTAIN_PEERS = 2  # peers or seeds connected
RATE_WINDOW = 10.0  # s: the rate a copy is judged by is over this window ...
RATE_SPAN = 5.0  # ... and spans at least this long
READY_GRACE = 10.0  # s a ready copy that doesn't look sustainable waits for one that does
READY_AT_PRESS = 1.0  # s: the press's own copy ready this soon after the race began had its opening on disk already
# (an adopted warm is ready at the race's first look; a fresh add can't be, its metadata alone takes longer)
RESERVE_AHEAD = 15 * 60.0  # s of film the winner is ahead of the play position when the reserve goes
RESERVE_SHARE = 0.40  # or this share of the winner's file in
RESERVE_FILL = 120.0  # s a runner-up without its whole opening may still fetch it before it is paused anyway
WEAK_SECONDS = 30.0  # below its bitrate with a shrinking lead this long: the reserve is resumed
DEAD_SECONDS = 60.0  # no peers, or under DEAD_RATE, this long: the reserve takes over
DEAD_RATE = 16 * 1024  # bytes/s: "a rate near 0"
FALLBACK_RATE = 500_000  # bytes/s a file of unknown bitrate must beat (about a 1080p film's)
TICK = 5.0  # s between the race's own looks (after the win, and for a press left without a winner)
IDLE_SECONDS = 30.0  # no ask about the press for this long before a winner: the press was left
ORPHAN_SECONDS = 5.0  # the page let its copy go: this long for it to take one of the partners as its own
SWITCH_KEPT = 30 * 60.0  # s a race that handed over to its reserve keeps standing for the press
RACE_MAX = 3 * 3600.0  # no race lives longer
PENDING_SECONDS = 120.0  # a Play add is raced only if its page asks within this long
# Per account (day 27, presence channels): one shared list let 32 presses of the household end another account's
# live race (its reserve and hand-over gone, its partners left in qBittorrent). Ended races are dropped first.
PENDING_KEPT = 16  # Play adds waiting for their page's first ask, per account
RACES_KEPT = 8  # races per account
SWITCHED = "Another copy took over · Play picks up where you were"  # the row's label after a hand-over
# Day 28 round 3, the lazy race (the lead: the race costs a healthy press nothing). The partners are chosen at the
# press but added only once the press's own copy looks slow (``_slow``); until then that copy plays the moment its
# opening is in. Thresholds from the real re-measure (getplay-d28-riptide, 37 presses; GET-AND-PLAY.md "Round 3"):
LAZY_BYTES_AT, LAZY_BYTES = 8.0, 1 << 20  # s after the press, bytes: no first MiB by then (4 dead or stalled firsts)
# Riptide (a), the 4 s peer wake (GET-AND-PLAY.md "The 4 s peer wake"): 0 peers AND 0 bytes this long after the press.
# The real presses (getplay-d28-riptide, n=38: 4 dead, 34 healthy) had every healthy copy's first peer by 2.55 s; the
# 8 s "no bytes" rule above stays as the backstop (it still catches a dead copy that has peers)
PEERLESS_AT = 4.0
PEERLESS_ENV = "CLEARSTREAM_PEERLESS_WAKE"  # "0": off, the 8 s rule alone (the wake before (a))
LOOK_MARKS = (3.0, 4.0, 5.0)  # s after the press: the own copy's peers and bytes, one "race first looks" line a press
GIANT_WAKE_PIECE_BYTES = 32 * 1024 * 1024  # 32 MiB outlier (e.g. mis-estimated giant packs); never standard 16 MiB 4K
QUICK_WAKE_PIECE_BYTES = 4 * 1024 * 1024  # #297: a 16 MiB 4K copy wakes a same-tier partner this quick
LAZY_RATE_AT = 12.0  # s after the press: the rate over the last RATE_WINDOW ...
LAZY_RATE_FLOOR, LAZY_MARGIN = 512 * 1024, 1.0  # ... under max(this, MARGIN x the film's bitrate) (3 slow firsts;
# round 4, the desk: 1x, the bitrate ``sustainable`` judges by: a copy at its film's rate keeps up and isn't "slow")
# s a race copy may be listed nowhere, on end, before ``observe`` takes it for removed. Round 5 (the desk): above the
# engine router's PENDING_WAIT (20 s), at which it rescues an engine add the engine never listed into qBittorrent
UNLISTED_SECONDS = 25.0
JOURNAL = "race-copies"  # day 28: under DATA_DIR, one file per partner or reserve the race holds (``_note``)
LEFT_KEEP = RACE_MAX  # s an entry whose copy isn't listed (an engine add made again later) is looked for
FORCE_SETTLE = 10.0  # s a shelved reserve waits for force-start calls in flight before pausing it again (``_shelve``)
_DIGEST = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")

_tasks: set[asyncio.Task[None]] = set()  # running race starts, looks and removals, kept so they aren't collected
_loops: set[asyncio.Task[None]] = set()  # day 28: the races' ``_watch`` loops among them, cancelled at shutdown


@dataclass
class Copy:
    digest: str
    partner: bool  # added by the race (False: the page's own copy)
    added: float = field(default_factory=time.monotonic)
    samples: deque[tuple[float, float]] = field(default_factory=lambda: deque(maxlen=64))
    ready_at: float | None = None
    row: dict[str, Any] | None = None  # its last availability row (real hash, before a member's view)
    peers: int = 0
    bitrate: float | None = None
    piece_size: int = 0  # real observed torrent piece length (bytes) once metadata arrives
    error: bool = False
    paused: bool = False
    resumed: bool = False  # a paused reserve resumed by the watch
    unknown: bool = False  # its quality was unknown at the lookup: it wins only once ``probed`` says enough
    probed: str | None = None  # the tier its file's probe shows (``_probed_tier``)
    # Round 5 (the desk's BLOCKER): since when it has been listed nowhere, on end (None: listed); and when it was noted,
    # as wall time (the removal claim's ``since``; round 4 converted from the monotonic clock)
    unlisted_since: float | None = None
    noted: float = field(default_factory=time.time)
    # #1065 r1 (the desk): when a listing last named it and its bytes in that listing, unthrottled (``samples`` keeps
    # one per 0.2 s, so its last entry can be older than the listing being judged)
    seen_at: float | None = None
    got_now: float = 0.0


@dataclass
class Race:
    account: str
    kind: str
    identity: str
    handle: str  # the page's own copy: its row stands for the press
    tier: str = "1080"  # the press's own copy's quality
    picture: int = 0  # #297: its HDR / Dolby Vision (releases.picture_rank), part of the tier for a quick wake
    copies: dict[str, Copy] = field(default_factory=dict)
    started: float = field(default_factory=time.monotonic)
    asked: float = field(default_factory=time.monotonic)  # the account's last ask naming the press
    filled: bool = False  # its partners were added (or none could be)
    winner: str | None = None
    reserve: str | None = None
    decided: float | None = None
    orphaned: float | None = None  # when the page let its copy go before a winner
    switched: float | None = None
    carried: bool = False
    ended: bool = False
    weak_since: float | None = None
    weak_lead: float = 0.0
    dead_since: float | None = None
    dead: set[str] = field(default_factory=set)  # a winner that died and handed over: kept out of the answer
    task: asyncio.Task[None] | None = None
    chosen: list[dict[str, Any]] = field(default_factory=list)  # round 3: the partners, added once ``woke``
    pressed_at: float = field(default_factory=time.monotonic)  # the press's add (``note_add``)
    woke: float | None = None  # when the press's own copy looked slow and the partners were started
    woke_why: str | None = None  # ``_slow``'s answer then
    held_back: list[dict[str, Any]] = field(default_factory=list)  # #1174 r1: a "giant piece" wake's other partners
    looks: dict[float, tuple[int, int]] = field(default_factory=dict)  # LOOK_MARKS -> the own copy's (peers, bytes)
    looked: bool = False  # its "race first looks" line is out


def _races(state: Any) -> OrderedDict[str, Race]:
    races: OrderedDict[str, Race] | None = getattr(state, "_races", None)
    if races is None:
        races = state._races = OrderedDict()
    return races


def _pending(state: Any) -> OrderedDict[str, dict[str, Any]]:
    pending: OrderedDict[str, dict[str, Any]] | None = getattr(state, "_race_pending", None)
    if pending is None:
        pending = state._race_pending = OrderedDict()
    return pending


def _spawn(coro: Any, *, look: bool = False) -> asyncio.Task[None] | None:
    """In the background through the speed fixes' helper (``watch._background``), which logs a task's error (day 28:
    a race task's exception was never retrieved). ``look``: a ``_watch`` loop, which ``stop_looks`` cancels."""
    from app import watch

    task = watch._background(coro, _tasks)
    if task is not None and look:
        _loops.add(task)
        task.add_done_callback(_loops.discard)
    return task


def stop_looks() -> None:
    """Shutdown (``watch.drain_background``): the races' endless looks are cancelled, so the drain waits only for the
    starts and removals in flight (day 28: a live look made it wait its whole 2 s every time)."""
    loop = asyncio.get_running_loop()
    for task in [t for t in _loops if t.get_loop() is loop]:
        task.cancel()


# ------------------------------------------------------------------ day 28: the copies a race holds, on disk


def _journal(state: Any) -> Path | None:
    folder = getattr(getattr(state, "settings", None), "data_dir", None)
    return Path(folder) / JOURNAL if folder else None


async def _note(state: Any, account: str, digest: str) -> None:
    """A partner (after its add) or a reserve (before its pause) on disk, 0600, written whole, before the race holds
    it: ``sweep_left`` removes it if a restart, an error or a failed removal leaves it behind. A failed write is
    logged and the race goes on, as before day 28."""
    folder = _journal(state)
    if folder is None or not _DIGEST.match(digest):
        return
    entry = {"hash": digest, "account": account, "at": time.time()}  # after the add's own submissions row

    def write() -> None:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        part = folder / f"{digest}.part"
        part.write_text(json.dumps(entry))
        part.chmod(0o600)
        part.replace(folder / f"{digest}.json")

    try:
        await asyncio.to_thread(write)
    except OSError as exc:
        log.warning("could not keep a race copy for a restart", extra={"hash": digest, "error": str(exc)[:200]})


def _settled(state: Any, digest: str) -> None:
    """The race no longer holds the copy: removed, the press's own now (a winner, the page's), or someone else's."""
    folder = _journal(state)
    if folder is not None and _DIGEST.match(digest):
        legalhold.set_aside(folder / f"{digest}.json")  # unlinked, or kept aside under the legal hold


REMOVED_KEEP = 60.0  # s a copy one path removed is never removed again by the other (qBittorrent's reads lag a second)


def _claim(state: Any, digest: str, since: float) -> bool:
    """Round 3 (the desk, on CI 3598): ONE owner per removal. ``_remove`` (the race's own cleanup) and ``sweep_left``
    could take the same partner at once, an ended race's removals beside a sweep round, and each read it still listed
    (the shared one-second read) after the other deleted it: two deletes and two audit rows. The first to claim
    removes it; the other skips it while that runs and for REMOVED_KEEP after a removal.

    Round 4 (the desk): keyed on the copy, not the hash. ``since`` (wall time) is when the caller's copy was noted
    (its ``Copy``, its journal entry's ``at``): a removal done before that was of an earlier copy of the same hash,
    so a partner re-added within REMOVED_KEEP is removed at once, not by the sweep 2 minutes later."""
    claims: dict[str, float | None] | None = getattr(state, "_race_removals", None)
    if claims is None:
        claims = state._race_removals = {}
    wall = time.time()
    for key in [k for k, at in claims.items() if at is not None and wall - at > REMOVED_KEEP]:
        claims.pop(key)
    if digest in claims and (claims[digest] is None or (claims[digest] or 0.0) >= since):
        return False  # in flight, or this very copy was removed already
    claims[digest] = None  # in flight
    return True


def _release(state: Any, digest: str, removed_at: float | None) -> None:
    """``removed_at``: the wall time taken at the delete itself (round 5), so a copy added again during the awaits
    after it (``forget_files``, the audit row) is never taken for the one removed; or None: nothing removed."""
    claims: dict[str, float | None] = getattr(state, "_race_removals", None) or {}
    if removed_at is not None:
        claims[digest] = removed_at  # when this copy went
    else:
        claims.pop(digest, None)


def _kept(folder: Path | None) -> list[dict[str, Any]]:
    if folder is None or not folder.is_dir():
        return []
    entries = []
    for path in sorted(folder.glob("*.json")):
        try:
            entry = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(entry, dict) and path.stem == entry.get("hash") and _DIGEST.match(path.stem) \
                and isinstance(entry.get("account"), str):
            entries.append(entry)
    return entries


def _leftover(state: Any, entry: dict[str, Any], raw: dict[str, Any]) -> bool:
    """May ``sweep_left`` remove this copy with its data? Unfinished, still the race's account's alone
    (``torrents.ownership``, a position another account saved on its file ever, as cancel and the sweep of kept copies
    count), and nobody, that account too, added, joined or saved a position on it since the race kept it."""
    from app.routers import torrents as t

    digest, account, at = str(entry["hash"]), str(entry["account"]), float(entry.get("at") or 0)
    held = t.ownership(state, account, digest)
    if t._finished(raw) or held.owner != account or held.shared or t.claimed_since(state, digest, None, at):
        return False
    if t._others_watched(state, account, raw, history=True) > 0:
        return False
    return t._others_watched(state, "", raw, history=True) < at  # "": every account's, the race's own included


def _held(state: Any) -> set[str]:
    """The copies live races hold: a live race's copies, and every race's press and winner."""
    races = _races(state).values()
    return {d for r in races if not r.ended for d in r.copies} | {d for r in races for d in (r.handle, r.winner) if d}


async def sweep_left(state: Any) -> list[str]:
    """Day 28: the partners and reserves no live race holds (the last run's, at start-up; a failed removal's later),
    each round of ``watch.keep_sweeper``, whatever the flag. Each goes with its data as Play's cancel does, if
    ``_leftover`` says it may; one someone took part in is left as it is and forgotten. Returns the hashes removed."""
    from app.attribution import record
    from app.routers import torrents as t

    entries = await asyncio.to_thread(_kept, _journal(state))
    if not entries:
        return []
    held = _held(state)
    entries = [e for e in entries if e["hash"] not in held]
    if not entries:
        return []
    listed = await state.qbit.torrents()
    by_hash = {str(x.get("hash", "")).lower(): x for x in listed}
    removed: list[str] = []
    for entry in entries:
        digest, raw = str(entry["hash"]), by_hash.get(str(entry["hash"]))
        if raw is None:
            if time.time() - float(entry.get("at") or 0) > LEFT_KEEP:
                _settled(state, digest)
            continue  # not listed (yet: the engine router may make a kept add again): looked for next round
        if digest in _held(state) or not _claim(state, digest, float(entry.get("at") or 0)):
            continue  # a race took it up again, or its own cleanup is removing it (or just did): theirs
        released = False
        try:
            if not (folder := _journal(state)) or not await asyncio.to_thread((folder / f"{digest}.json").exists):
                continue  # settled since this round read the folder
            if not await asyncio.to_thread(_leftover, state, entry, raw):
                _settled(state, digest)  # someone's now (or a library file): never touched
                continue
            if digest in _held(state):
                continue  # a live race took it while this round awaited (its ``_note`` lands before ``race.copies``)
            account = str(entry["account"])
            files = not await t.cleanup_keeps_files(state, raw, listed)
            async with t.deleting_files(state, raw, files=files) as gone:
                try:
                    await state.qbit.delete([digest], delete_files=files)
                    t.unplaced(state, digest)  # day 37 round 4: gone, its name free at once
                except QbitError as exc:
                    log.warning("could not remove a race copy left behind",
                                extra={"hash": digest, "reason": str(exc)[:200]})
                    continue
                _release(state, digest, time.time())  # round 5: stamped and released at the delete, before the awaits
                released = True
                t.invalidate_downloads_view()
                _settled(state, digest)
                if files:
                    await asyncio.to_thread(t.forget_files, state, raw, gone)
            await asyncio.to_thread(record, state.db, account, "cancel-download" if files else "remove-download",
                                    str(raw.get("name") or digest), digest)
            removed.append(digest)
        finally:
            if not released:
                _release(state, digest, None)
    if removed:
        log.warning("race copies left behind removed", extra={"copies": len(removed)})
    return removed


def enabled(state: Any) -> bool:
    """CLEARSTREAM_RACE (``Settings.race``), off by default; never where Clearstream changes nothing in qBittorrent
    on its own (``qbit_automation`` false: beta). Off, no race code runs: every caller asks this first."""
    settings = getattr(state, "settings", None)
    return bool(getattr(settings, "race", False)) and getattr(settings, "qbit_automation", True) is not False


def mine(state: Any, username: str, kind: str, identity: str) -> list[Race]:
    """This account's live races for this title. Never another account's (rule 9)."""
    return [r for r in _races(state).values()
            if r.account == username and r.kind == kind and r.identity == identity and not r.ended]


def partner_hashes(state: Any, username: str, kind: str, identity: str) -> set[str]:
    """The copies this account's races hold for the title: its availability answer computes their rows too."""
    return {d for r in mine(state, username, kind, identity) for d in r.copies}


# ------------------------------------------------------------------ the press: its add, its first ask


def note_add(state: Any, username: str, digest: str, body: dict[str, Any]) -> None:
    """``/from-result`` added a new copy (not a join): raced if this account's Play wait asks about it soon
    (``pressed``). A chooser Download is added the same way but no Play ask names it, so it is never raced."""
    pending = _pending(state)
    pending.pop(digest, None)
    entry = pending[digest] = {**body, "account": username, "at": time.monotonic()}
    for key in [k for k, e in pending.items() if entry["at"] - e["at"] > PENDING_SECONDS]:
        pending.pop(key)  # too late to be raced (``pressed``)
    own = [k for k, e in pending.items() if e["account"] == username]
    for key in own[:max(0, len(own) - PENDING_KEPT)]:
        pending.pop(key)  # this account's oldest, never another account's


async def hand_over(state: Any, username: str, digest: str) -> bool:
    """The page added a copy one of this account's races added for it (its next candidate, after a swap or beside a
    slow copy): the page takes it as its own add (``/from-result`` answers it as added, not joined, so the page may
    cancel it), and the race lets it go. A copy the page's own add came back for becomes the press's copy when the
    page had let its copy go (``orphaned``). Day 28 (rule 9): only while it is still the race's alone (``_ours``):
    the page's add written as a fresh one would start ``ownership``'s "since" anew and wipe another member's join."""
    for race in list(_races(state).values()):
        c = race.copies.get(digest)
        if race.account != username or race.ended or c is None or not c.partner:
            continue
        if not await _mine(state, race, digest):
            return False  # someone else took part: the page's add is a join, as anyone's
        if race.ended or race.copies.get(digest) is not c:
            return False  # decided or let go meanwhile
        if race.orphaned is not None and race.winner is None:
            race.handle, race.orphaned = digest, None  # the page waits on this one now: it stands for the press
            c.partner = False
        else:
            race.copies.pop(digest)
        _settled(state, digest)  # the page's own add now
        return True
    return False


def pressed(state: Any, username: str, kind: str, identity: str, asked: set[str]) -> None:
    """A Play ask (``plan``, the web's wait) for this title names ``asked``: a copy this account just added there
    starts a race (its partners are added in the background); a race already running is still waited on. When a
    reopened client checks ``plan=true`` for the same title with no ``hashes`` yet, refresh any live non-orphaned
    race's ``asked`` so force-quit + reopen mid-Get-&-play does not kill live race partners at +30 s."""
    now = time.monotonic()
    for race in mine(state, username, kind, identity):
        own = race.copies.get(race.handle)
        if race.handle in asked or (
            not asked and race.orphaned is None and race.winner is None
            and own is not None and own.unlisted_since is None
        ):
            race.asked = now
    pending = _pending(state)
    for digest in sorted(asked):
        entry = pending.get(digest)
        if entry is None or entry["account"] != username:
            continue
        pending.pop(digest)
        if now - entry["at"] > PENDING_SECONDS:
            continue
        race = Race(username, kind, identity, digest, pressed_at=float(entry["at"]))
        found = _lookup(state, race, entry)
        chosen = partners(*found) if found else []
        if not chosen:
            continue  # nothing to race it against: no race, and the press is exactly as without one
        race.tier = str(found[1].get("tier")) if found else race.tier
        race.picture = picture_rank(found[1]) if found else 0
        race.chosen = chosen
        race.copies[digest] = Copy(digest, partner=False)
        races = _races(state)
        for key in [k for k, r in races.items() if r.ended]:
            races.pop(key)
        races.pop(digest, None)
        races[digest] = race
        own = [k for k, r in races.items() if r.account == username]
        for key in own[:max(0, len(own) - RACES_KEPT)]:
            old = races.pop(key)  # this account's oldest, never another account's
            _end(state, old, drop=old.winner is None)
        # Round 3: armed, not started. Its look ends it if the press is left; ``observe`` starts the partners.
        log.info("race armed", extra={"hash": race.handle, "partners": len(chosen)})
        race.task = _spawn(_watch(state, race), look=True)


def _understood(r: dict[str, Any], lead: dict[str, Any]) -> bool:
    return bool(r.get("english")) or bool(set(r.get("languages") or []) & set(lead.get("languages") or []))


def partners(order: list[dict[str, Any]], lead: dict[str, Any]) -> list[dict[str, Any]]:
    """The copies that race the press's own (``lead``), from the account's play order (``play_order``): one tier
    apart at most, or of unknown quality when far better shared (UNKNOWN_SEEDERS, UNKNOWN_TIMES; it wins only once
    its probe shows enough, ``judge``). Known tiers first, 5+ seeders first, the play order within each."""
    tier = lead.get("tier")
    if tier not in RACE_TIERS:
        return []  # a copy of unknown quality (or a cam): nothing is "one tier apart" from it
    at, seeds = RACE_TIERS.index(tier), lead.get("seeders") or 0

    def fits(r: dict[str, Any]) -> bool:
        if r.get("tier") == "unknown":
            return (r.get("seeders") or 0) >= max(UNKNOWN_SEEDERS, UNKNOWN_TIMES * seeds)
        return r.get("tier") in RACE_TIERS and abs(RACE_TIERS.index(r["tier"]) - at) <= TIER_GAP

    eligible = [r for r in order if r.get("title") != lead.get("title") and (r.get("seeders") or 0) > 0
                and fits(r) and _understood(r, lead)]
    eligible.sort(key=lambda r: ((r.get("seeders") or 0) < RACE_MIN_SEEDERS, r.get("tier") == "unknown"))
    return eligible[:RACE_COPIES - 1]


def _probed_tier(state: Any, c: Copy) -> str | None:
    """The tier the copy's file probe shows (its video's width, or 16/9 of its height), or None before the gate's
    warm-up probe has read it."""
    from app import partial, transcode

    rel = _media(c).get("rel_path")
    pf = partial.recall(state, Path(state.settings.downloads_dir) / str(rel)) if rel else None
    raw = transcode.partial_raw(pf.key) if pf is not None else None
    video = next((s for s in (raw or {}).get("streams") or [] if s.get("codec_type") == "video"), None)
    if not video:
        return None
    wide = max(int(video.get("width") or 0), int(int(video.get("height") or 0) * 16 / 9))
    return "2160" if wide >= 3200 else "1080" if wide >= 1700 else "720" if wide >= 1100 else "sd"


def _lookup(state: Any, race: Race, entry: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    """The account's own lookup that offered the press's copy (PT-88b: never another member's), as play order."""
    from app.routers.entertainment import play_order

    finder = state.releases
    searches = [*getattr(finder, "_inflight", {}).items(), *getattr(finder, "_cache", {}).items()]
    for key, search in reversed(searches):
        if key[:3] != (race.account, race.kind, race.identity):
            continue
        order = play_order(search.snapshot())
        # By its link too: a season pack is the same release in every episode's lookup, and its magnet's episode
        # marker (watch.mark_episode) says which episode this press asked for.
        lead = next((r for r in order if r.get("title") == entry.get("title")
                     and r.get("provider") == entry.get("provider")
                     and (r.get("torrent_url") or None) == (entry.get("torrent_url") or None)
                     and (entry.get("torrent_url") or r.get("magnet_url") == entry.get("magnet_url"))), None)
        if lead is not None:
            return order, lead
    return None


async def _start(state: Any, race: Race, chosen: list[dict[str, Any]]) -> None:
    from app.routers import torrents as t

    member = None if t.is_admin(state, race.account) else race.account
    for r in chosen:
        if race.ended or race.winner or race.orphaned is not None:
            break
        partner = engine.PARTNER.set(True)  # day 28: the opening engine takes it, with deadlines, while it's up
        try:
            added = await t.add_result(state, r["provider"], r.get("torrent_url"),
                                       None if r.get("torrent_url") else r.get("magnet_url"), r.get("title") or "",
                                       top=False, member=member)
        except Exception as exc:  # noqa: BLE001 - a partner that can't be added (409, 429, 507, a dead link) is skipped
            # Day 37: with its answer (a 409 for a taken name was "HTTPException" only, GET-AND-PLAY.md "Day 37")
            log.info("race partner not added", extra={"hash": race.handle, "reason": type(exc).__name__,
                                                      "status": getattr(exc, "status_code", None),
                                                      "taken_name": getattr(exc, "detail", None) == t.ALREADY_ON_DISK})
            continue
        finally:
            engine.PARTNER.reset(partner)
        if added.joined or added.info_hash.lower() in race.copies:
            continue  # already there (someone's, or this press's): never raced, never touched
        digest = added.info_hash.lower()
        await asyncio.to_thread(t.record_submission, state, race.account, added.kind, added.source, digest,
                                added.name, added.provider)
        await _note(state, race.account, digest)  # day 28: on disk before the race holds it
        race.copies[digest] = Copy(digest, partner=True, unknown=r.get("tier") == "unknown")
        if race.ended or race.winner or race.orphaned is not None:
            await _remove(state, race, digest)  # decided (or left) while it was being added: it lost already
    race.filled = True
    log.info("race started", extra={"hash": race.handle, "copies": len(race.copies)})  # (its look runs since the press)


# ------------------------------------------------------------------ judging, from the account's own asks


def _rate(c: Copy, now: float) -> float | None:
    recent = [s for s in c.samples if now - s[0] <= RATE_WINDOW]
    if len(recent) < 2 or recent[-1][0] - recent[0][0] < RATE_SPAN:
        return None
    return (recent[-1][1] - recent[0][1]) / (recent[-1][0] - recent[0][0])


def _sample(c: Copy, raw: dict[str, Any], now: float) -> None:
    got = raw.get("downloaded")
    got = float(got) if got is not None else float(raw.get("progress", 0) or 0) * float(raw.get("size", 0) or 0)
    if not c.samples or now - c.samples[-1][0] >= 0.2:
        c.samples.append((now, got))
    c.seen_at, c.got_now = now, got
    c.peers = int(raw.get("num_seeds") or 0) + int(raw.get("num_leechs") or 0)
    ps = int(raw.get("piece_size") or 0)
    if ps > 0:
        c.piece_size = ps


def _head_empty(own: Copy) -> bool:
    """True when the copy has 0 verified contiguous opening bytes (``head_bytes == 0``)."""
    stream = (own.row or {}).get("stream")
    if isinstance(stream, dict):
        if "head_bytes" in stream:
            return int(stream["head_bytes"] or 0) == 0
        return float(stream.get("fraction") or 0) <= 0.0
    got = own.samples[-1][1] if own.samples else 0.0
    return got < own.piece_size


def _tier_rank(tier: str | None) -> int:
    return RACE_TIERS.index(tier) if tier in RACE_TIERS else len(RACE_TIERS)


def _smaller_same_tier_partners(race: Race, piece_size: int, picture: int = 0) -> list[dict[str, Any]]:
    """The chosen partners at least the press's quality tier (and its HDR / Dolby Vision, ``picture``) whose pieces
    are strictly smaller than ``piece_size``. Never a lower-quality partner (e.g. 1080p downgrading a healthy 4K
    press)."""
    lead_rank = _tier_rank(race.tier)
    found = []
    for partner in race.chosen:
        if _tier_rank(partner.get("tier")) > lead_rank or picture_rank(partner) < picture:
            continue
        est = estimated_piece_bytes(partner)
        if est is not None and est < piece_size:
            found.append(partner)
    return found


def _has_smaller_same_tier_partner(race: Race, piece_size: int, picture: int = 0) -> bool:
    """True when ``_smaller_same_tier_partners`` finds one."""
    return bool(_smaller_same_tier_partners(race, piece_size, picture))


def _giant_partners(race: Race, own: Copy) -> list[dict[str, Any]]:
    """Slice 2: the partners a giant piece size with 0 verified head bytes wakes early: those at least the press's
    quality tier with strictly smaller pieces. Standard 16 MiB 4K movies never wake this way (only >= 32 MiB 4K
    remuxes with a smaller 4K partner, or >= 16 MiB non-4K giant packs with a smaller same-or-better tier partner).
    #297 (docs/GET-AND-PLAY.md "Day 51"): a 16 MiB 4K copy wakes too, but only a 4K partner whose pieces are
    QUICK_WAKE_PIECE_BYTES at most (the private swarm at 2.45 MB/s: 23.6 s against 9.0 s to the opening). #1174 r1
    (the desk): never one with less HDR / Dolby Vision than the press's own copy, on either path, and only these
    start: the wake leaves the other partners (a 1080p one a tier down) to the ordinary slow rules (``held_back``)."""
    if own.piece_size < GIANT_PIECE_BYTES or not _head_empty(own):
        return []
    if race.tier == "2160" and own.piece_size < GIANT_WAKE_PIECE_BYTES:
        return _smaller_same_tier_partners(race, QUICK_WAKE_PIECE_BYTES + 1, race.picture)
    return _smaller_same_tier_partners(race, own.piece_size, race.picture)


def _giant_piece_slow(race: Race, own: Copy) -> bool:
    """True when ``_giant_partners`` wakes any partner."""
    return bool(_giant_partners(race, own))


def _slow(race: Race, own: Copy, now: float, *, giant: bool = True) -> str | None:
    """Round 3: why the press's own copy looks slow enough to start its partners, or None. Never once its opening is
    in. An error or a held opening at once; a giant piece size with 0 head bytes and a strictly smaller same-or-better
    tier partner (Slice 2: lets a 2-4 MiB partner beat a 16-32 MiB pack immediately instead of waiting 8-12 s, without
    downgrading healthy 4K movies); no first MiB LAZY_BYTES_AT after the press (a dead copy: no metadata, nobody
    sharing); or, LAZY_RATE_AT after it, a rate under max(LAZY_RATE_FLOOR, LAZY_MARGIN x the film's bitrate).
    On the 37 real presses (getplay-d28-riptide) these fire on 9 (films' bitrate as size over 2 h), each ready after
    29 s or never, and on none of the 28 others (GET-AND-PLAY.md "Round 3: the lazy race").
    Round 4: a near-empty warm the press adopted reaches it as ``held`` (the greedy layer's ``weak_at_press`` makes
    that account's row read held for 30 s after the adopt, engine-phase.md 20:57 UTC), so it wakes on the press's
    first ask."""
    if own.ready_at is not None:
        return None
    if own.error:
        return "error"
    if ((own.row or {}).get("stream") or {}).get("held"):
        return "held"
    if giant and _giant_piece_slow(race, own):  # (``giant`` False: the held-back partners' ordinary rules)
        return "giant piece"
    age = now - race.pressed_at
    got = own.samples[-1][1] if own.samples else 0.0
    # Round 5 (the desk's BLOCKER): never on a copy the engine router hasn't listed yet (it lists an engine add late, or
    # rescues it into qBittorrent at PENDING_WAIT): no samples there is no evidence of a dead copy
    if age >= LAZY_BYTES_AT and own.samples and got < LAZY_BYTES:  # (a copy is sampled only once it is listed)
        return "no bytes"
    # #1065 r1 (the desk): only on the listing being judged (an empty one keeps the last look, no evidence now), and
    # on that listing's own bytes, not the throttled sample's
    if (age >= PEERLESS_AT and own.seen_at == now and own.peers == 0 and own.got_now <= 0
            and peerless_on()):
        return "no peers"  # (a): nobody sharing it and nothing in, 4 s on
    rate = _rate(own, now)
    if age >= LAZY_RATE_AT and rate is not None and rate < max(LAZY_RATE_FLOOR, LAZY_MARGIN * (own.bitrate or 0)):
        return "slow"
    return None


def peerless_on() -> bool:
    """The 4 s peer wake's own switch (PEERLESS_ENV, on unless "0")."""
    return os.environ.get(PEERLESS_ENV, "1").strip() != "0"


def _mark(race: Race, own: Copy, now: float) -> None:
    """The own copy's peers and bytes at each LOOK_MARKS mark it reached (its first sample at or after the mark)."""
    age = now - race.pressed_at
    got = int(own.samples[-1][1]) if own.samples else 0
    for at in LOOK_MARKS:
        if age >= at and at not in race.looks:
            race.looks[at] = (own.peers, got)


def _looked(race: Race, now: float) -> None:
    """One line a press (no titles): the own copy's peers and bytes at 3, 4 and 5 s (None: not reached, the press
    decided or ended before), what woke the race, if anything, and when the own copy was ready. The 4 s rule is
    re-judged from these lines (the lead: at 100 presses or 10 dead copies, whichever is first)."""
    if race.looked:
        return
    race.looked = True
    own = race.copies.get(race.handle)
    extra: dict[str, Any] = {"hash": race.handle, "rule": peerless_on(), "woke": race.woke_why,
                             "after_s": round(now - race.pressed_at, 1),
                             "own_ready_s": None if own is None or own.ready_at is None
                             else round(own.ready_at - race.pressed_at, 1)}
    for at in LOOK_MARKS:
        peers, got = race.looks.get(at, (None, None))
        extra[f"peers_{at:.0f}s"], extra[f"bytes_{at:.0f}s"] = peers, got
    log.info("race first looks", extra=extra)


def sustainable(c: Copy, now: float) -> bool:
    rate = _rate(c, now)
    return c.peers >= SUSTAIN_PEERS and rate is not None and rate >= (c.bitrate or FALLBACK_RATE)


def _steady_after_connect(c: Copy, now: float) -> bool:
    """A second chance only while judge would wait. Ignore the initial burst too."""
    if (not c.partner or c.peers < SUSTAIN_PEERS or not c.bitrate or c.bitrate <= 0
            or c.unlisted_since is not None or c.paused or not ((c.row or {}).get("stream") or {}).get("ready")):
        return False
    recent = [s for s in c.samples if now - s[0] <= RATE_WINDOW]
    if not recent or recent[0][1] != 0 or now - recent[-1][0] > 0.2:
        return False
    first = next((i for i, (_, total) in enumerate(recent) if total > 0), None)
    if first is None:
        return False
    active = recent[first:]  # exclude connection time and all bytes at the first positive observation
    end, total = active[-1]
    if end - active[0][0] < RATE_SPAN or total <= active[-2][1]:
        return False
    if any(b < a or t2 - t1 > RATE_SPAN / 4 for (t1, a), (t2, b) in pairwise(active)):
        return False
    # A burst and a trickle can clear the average. Demand the bitrate over the closing half as well.
    middle = next(s for s in reversed(active) if s[0] <= end - RATE_SPAN / 2)
    return all(total - got >= c.bitrate * (end - at) for at, got in (active[0], middle))


def _good_enough(race: Race, c: Copy) -> bool:
    """A known tier always; an unknown one once probed at the press's copy's tier or better."""
    if not c.unknown:
        return True
    tier = race.tier if race.tier in RACE_TIERS else RACE_TIERS[-1]
    return c.probed in RACE_TIERS and RACE_TIERS.index(c.probed) <= RACE_TIERS.index(tier)


def judge(race: Race, now: float, *, current: set[str] | None = None) -> str | None:
    """The winner, once there is one:
    - the press's own copy at once when its opening is ready before any partner's and it has SUSTAIN_PEERS peers
      (round 2, the lead: a fast press pays nothing for the race; the post-win watch still guards it);
    - else the first ready copy that looks sustainable;
    - else, READY_GRACE after the first ready one (or as soon as every copy is ready and its rate is known: no other
      can still come), the fastest one.
    Only while otherwise waiting, check for a currently listed partner with sustained post-connect data.
    A copy of unknown quality counts only once its probe shows at least the press's copy's tier.

    Round 3: before any partner (the lazy race not woken), the press's own copy wins the moment its opening is in."""
    own = race.copies.get(race.handle)
    if own is not None and own.unlisted_since is not None:
        own = None  # the desk's review: listed nowhere now (removed by someone else?): never a winner on old rows
    if race.woke is None and not any(c.partner for c in race.copies.values()):
        return race.handle if own is not None and not own.error and own.ready_at is not None else None
    if (own is not None and not own.error and own.ready_at is not None
            and (own.peers >= SUSTAIN_PEERS or own.ready_at - race.started <= READY_AT_PRESS)
            and not any(c.ready_at is not None for d, c in race.copies.items() if d != race.handle)):
        # Day 28: or its opening was on disk at the press (the greedy layer's adopted warm): nothing of the opening
        # can burst and drop any more, and the post-win watch still guards the rest (kit: both flags held a warm
        # that was ready at 0.2 s for 7-10 s, its one seeder never "sustainable"; GET-AND-PLAY.md "Day 28").
        return race.handle
    live = [c for c in race.copies.values() if not c.error and _good_enough(race, c)]
    ready = sorted((c for c in live if c.ready_at is not None), key=lambda c: c.ready_at or 0)
    if not ready:
        return None
    steady = [c for c in ready if sustainable(c, now)]
    if steady:
        return steady[0].digest
    first = ready[0].ready_at or now
    judged = all(_rate(c, now) is not None for c in ready)
    if now - first >= READY_GRACE or (race.filled and len(ready) == len(live) and judged):
        return max(ready, key=lambda c: _rate(c, now) or 0).digest
    if current:
        for c in ready:
            if c.digest in current and _steady_after_connect(c, now):
                return c.digest
    return None


def _decide(state: Any, race: Race, winner: str, now: float) -> None:
    race.winner, race.decided = winner, now
    _settled(state, winner)  # the press's copy now, whoever added it: never a leftover
    rest = sorted((c for d, c in race.copies.items() if d != winner and not c.error and c.unlisted_since is None),
                  key=lambda c: (c.ready_at is None, -float(((c.row or {}).get("stream") or {}).get("fraction") or 0),
                                 -(_rate(c, now) or 0)))
    race.reserve = rest[0].digest if rest else None
    for c in [*rest[1:], *(c for c in race.copies.values() if c.error and c.digest != winner)]:
        _spawn(_remove(state, race, c.digest))
    if race.reserve and race.copies[race.reserve].ready_at is not None:
        _spawn(_shelve(state, race, race.reserve))
    log.info("race decided", extra={"hash": race.handle, "winner_is_own": winner == race.handle,
                                    "copies": len(race.copies), "reserve": race.reserve is not None,
                                    "after_s": round(now - race.started, 1),
                                    "steady": sustainable(race.copies[winner], now),
                                    "post_connect_steady": _steady_after_connect(race.copies[winner], now)})
    if winner != race.handle:
        from app import watch

        # Day 30: the press is ready now, on a partner's opening (``rewrite`` shows it as the press's copy). Its stages
        # line said "unfinished" 600 s later: the press's own copy never got ready (4 of 35 presses, getplay-d12528f).
        watch.note_race_won(state, race.handle, winner)


def observe(state: Any, username: str, kind: str, identity: str, asked: set[str], downloads: list[dict[str, Any]],
            torrents: list[dict[str, Any]], bitrates: dict[str, float],
            piece_sizes: dict[str, int] | None = None, *, play: bool = False) -> None:
    """This account's availability answer for the title, before a member's view: the races' copies are sampled and
    judged, and the answer is rewritten so the page sees ONE copy for the press (``rewrite``). ``play``: True for
    ``plan=true`` Play availability asks, keeping a live non-orphaned race's ``asked`` fresh on reopen when ``asked``
    has no tracked hashes yet and the press copy is still listed."""
    races = mine(state, username, kind, identity)
    if not races:
        return
    now = time.monotonic()
    raws = {str(t.get("hash", "")).lower(): t for t in torrents}
    rows = {d["hash"]: d for d in downloads}
    for race in races:
        if race.handle in asked or (
            play and not asked and race.orphaned is None and race.winner is None and race.handle in raws
        ):
            race.asked = now
        for digest, c in list(race.copies.items()):
            raw, row = raws.get(digest), rows.get(digest)
            if raw is None:
                # Round 5: listed nowhere for UNLISTED_SECONDS on end (a magnet is listed a moment after its add; the
                # engine router lists a Play add only once the engine does, or rescues it at PENDING_WAIT). The press's
                # own copy is never dropped: its page's cancel, keep or removal lets it go (``let_go``).
                if torrents:
                    c.unlisted_since = c.unlisted_since if c.unlisted_since is not None else now
                    if digest != race.handle and now - c.unlisted_since > UNLISTED_SECONDS:
                        race.copies.pop(digest)  # removed (by its page, Downloads, or this race)
                continue
            c.unlisted_since = None
            _sample(c, raw, now)
            if digest == race.handle:
                _mark(race, c, now)
            c.bitrate = bitrates.get(digest) or c.bitrate
            if piece_sizes and (ps := int(piece_sizes.get(digest) or 0)) > 0:
                c.piece_size = ps
            elif c.piece_size == 0 and (learned := learned_piece_bytes(digest)) is not None:
                c.piece_size = learned
            if row is not None:
                c.row = row
                c.error = row["phase"] == "error"
                if (row.get("stream") or {}).get("ready") and c.ready_at is None:
                    c.ready_at = now
                if c.unknown and c.probed is None and row.get("stream"):
                    c.probed = _probed_tier(state, c)
                    if c.probed is not None and not _good_enough(race, c) and race.winner is None:
                        log.info("race copy below the press's quality", extra={"hash": race.handle})
                        _spawn(_remove(state, race, digest))  # lower than asked for: it never races (ROADMAP)
        own = race.copies.get(race.handle)
        # The desk's review: judged only when listed in this answer. A press copy removed by someone else (no
        # ``let_go``: the administrator's removal, qBittorrent losing it) keeps its last samples, and those woke the
        # race and added partners for a press that no longer existed.
        if (race.woke is None and race.winner is None and race.orphaned is None and own is not None
                and own.unlisted_since is None):
            why = _slow(race, own, now)
            if why is not None:  # round 3: the press's own copy looks slow: now its partners start
                race.woke, race.woke_why = now, why
                log.info("race woken", extra={"hash": race.handle, "why": why,
                                              "after_s": round(now - race.pressed_at, 1)})
                # #1174 r1 (the desk): a "giant piece" wake starts only the partners it found; the rest wait
                first = _giant_partners(race, own) if why == "giant piece" else race.chosen
                race.held_back = [p for p in race.chosen if p not in first]
                _spawn(_start(state, race, first))
        elif (race.held_back and race.filled and race.winner is None and race.orphaned is None and own is not None
              and own.unlisted_since is None and (why := _slow(race, own, now, giant=False)) is not None):
            rest, race.held_back = race.held_back, []  # the press is slow by the ordinary rules: now the others too
            race.filled = False  # (judged as at a first wake: these are still being added)
            log.info("race woken for the rest", extra={"hash": race.handle, "why": why, "partners": len(rest),
                                                        "after_s": round(now - race.pressed_at, 1)})
            _spawn(_start(state, race, rest))
        if race.winner is None and race.orphaned is None and race.copies:
            winner = judge(race, now, current=raws.keys() & rows.keys())
            if winner is not None:
                _decide(state, race, winner, now)
        if not race.looked and (len(race.looks) == len(LOOK_MARKS) or race.winner is not None):
            _looked(race, now)
        rewrite(race, asked, downloads)


def rewrite(race: Race, asked: set[str], downloads: list[dict[str, Any]]) -> None:
    """The account's answer shows the press as one copy: the partners' rows are left out (unless the page asks about
    one itself), and the row of the page's own copy stands for the winner. Before a winner, its ready opening is not
    offered (``stream`` None: the page says "Downloading…") while the race checks that it keeps up."""
    hidden = ({d for d in race.copies if d != race.handle} | race.dead) - asked
    winner = race.copies.get(race.winner or "")
    keep = [d for d in downloads if d["hash"] not in hidden]
    if winner is not None and race.winner != race.handle and winner.row is not None:
        here = next((d for d in downloads if d["hash"] == race.winner), None) or winner.row
        stand = {**here, "hash": race.handle, "tracked": True}
        if race.switched is not None:
            stand["label"] = SWITCHED if race.carried else SWITCHED.split(" · ")[0]
        at = next((i for i, d in enumerate(keep) if d["hash"] == race.handle), len(keep))
        keep = [*keep[:at], stand, *keep[at + 1:]] if at < len(keep) else [*keep, stand]
    elif race.winner is None:
        keep = [d | {"stream": None} if d["hash"] == race.handle and (d.get("stream") or {}).get("ready") else d
                for d in keep]
    downloads[:] = keep


# ------------------------------------------------------------------ the race's own looks and its cleanup


def _ours(state: Any, race: Race, digest: str, raw: dict[str, Any] | None = None, *, history: bool = False) -> bool:
    """May this race pause or remove the copy (rule 9)? This account's own latest add, and nobody else added or joined
    it since: a copy another member joined is theirs too, and is left as it is. Day 27 round 2: ``torrents.ownership``,
    the one rule (before, any other account's row ever counted, even one from an earlier copy that was removed).

    Day 28: nor watched it. Another account's playback position on its file (``raw``, the copy's list row) holds it
    too, as Back and cancel count one (``torrents._others_took_part``): a member streams a partner of the same title
    without joining it (``media.hand_media``). ``history`` False (a pause, deleting nothing): only a position saved
    since this account's add; True (a removal with the data, as cancel and the sweep): any."""
    from app.routers import torrents as t

    held = t.ownership(state, race.account, digest)
    if held.owner != race.account or held.shared:
        return False
    return raw is None or t._others_watched(state, race.account, raw, history=history) <= 0


async def _row(state: Any, digest: str) -> dict[str, Any] | None:
    try:
        return next((x for x in await state.qbit.torrents() if str(x.get("hash", "")).lower() == digest), None)
    except QbitError:
        return None


async def _mine(state: Any, race: Race, digest: str, *, history: bool = False) -> bool:
    """``_ours`` with the copy's list row (its file, for the positions), off the event loop."""
    return await asyncio.to_thread(_ours, state, race, digest, await _row(state, digest), history=history)


async def _remove(state: Any, race: Race, digest: str) -> None:
    """A losing copy goes with its data, as Play's cancel does (``torrents.cancel``), if it is still this press's.
    Day 28: one not listed yet, or whose removal failed, stays on disk (``JOURNAL``) for ``sweep_left``."""
    from app import watch
    from app.attribution import record
    from app.routers import torrents as t

    c = race.copies.pop(digest, None)
    if race.reserve == digest:
        race.reserve = None
    if not _claim(state, digest, c.noted if c is not None else 0.0):  # round 5: the copy's own wall time
        return  # the sweep is removing it (or just did): one owner (round 3)
    released = False
    try:
        listed = await state.qbit.torrents()
        raw = next((x for x in listed if str(x.get("hash", "")).lower() == digest), None)
        if raw is None:
            return  # (a magnet is listed a moment after its add; the engine's may be made again after a restart)
        if t._finished(raw) or not await asyncio.to_thread(_ours, state, race, digest, raw, history=True):
            _settled(state, digest)  # a library file now, or someone else's too: left as it is
            return
        watch.play_released(state, digest)  # as cancel does
        files = not await t.cleanup_keeps_files(state, raw, listed)
        async with t.deleting_files(state, raw, files=files) as gone:
            await state.qbit.delete([digest], delete_files=files)
            t.unplaced(state, digest)  # day 37 round 4: gone, its name free at once
            _release(state, digest, time.time())  # round 5: stamped and released at the delete, before the awaits
            released = True
            _settled(state, digest)
            t.invalidate_downloads_view()
            if files:
                await asyncio.to_thread(t.forget_files, state, raw, gone)
        await asyncio.to_thread(record, state.db, race.account, "cancel-download" if files else "remove-download",
                                str(raw.get("name") or digest), digest)
    except QbitError as exc:
        log.warning("could not remove a losing copy", extra={"hash": digest, "reason": str(exc)[:200]})
    finally:
        if not released:
            _release(state, digest, None)


async def _shelve(state: Any, race: Race, digest: str) -> None:
    """The runner-up stops at its opening, paused, as the reserve.

    Day 28: Play's force start is released first (``watch.play_released``: the press's own copy as reserve was forced
    while its page waited), and after the pause every force-start call already in flight lands before it is paused
    once more: qBittorrent 5.1's setForceStart starts a stopped torrent either way (the Jetson), so a switch-off that
    read the copy before the pause restarted the reserve. In the opening engine force start asks nothing and a pause
    is libtorrent's own; its tunnel change keeps a paused copy paused (``opening_engine.engine._readd_all``)."""
    from app import watch

    c = race.copies.get(digest)
    if c is None or c.paused:
        return
    if not await _mine(state, race, digest):
        race.copies.pop(digest, None)  # someone else's now: not this race's reserve
        race.reserve = None if race.reserve == digest else race.reserve
        _settled(state, digest)
        return
    c.paused = True
    if not c.partner:
        await _note(state, race.account, digest)  # the press's own copy as the reserve: on disk too (a partner is)
    watch.play_released(state, digest)
    diskguard.service(state).released(digest)  # #399 S1: the reserve is paused: never the disk guard's to resume
    with contextlib.suppress(QbitError):
        await state.qbit.pause([digest])
        # (round 3, the desk: its own copy's calls only, never the family's: ``watch._force`` names each)
        flying = [t for t in watch._forcing if not t.done() and t.get_name() == f"force:{digest}"]
        if flying:
            await asyncio.wait(flying, timeout=FORCE_SETTLE)
            await state.qbit.pause([digest])


async def _wake(state: Any, race: Race, digest: str, front: bool = False) -> None:
    c = race.copies.get(digest)
    if c is None or not await _mine(state, race, digest):
        return
    c.paused, c.resumed = False, True
    with contextlib.suppress(QbitError):
        await state.qbit.resume([digest])
        if front:
            await state.qbit.top_priority([digest])  # the press's copy now: someone is watching it


def _position(state: Any, account: str, media_id: Any) -> float:
    with state.db.connect() as conn:
        row = conn.execute("SELECT position FROM user_playback WHERE username = ? AND media_id = ?",
                           (account, media_id)).fetchone()
    return float(row[0]) if row else 0.0


def _carry(state: Any, account: str, old: Any, new: Any) -> bool:
    """The play position on the winner's file goes to the reserve's, so Play picks up where the viewer was."""
    with state.db.connect() as conn:
        row = conn.execute("SELECT position, duration FROM user_playback WHERE username = ? AND media_id = ?",
                           (account, old)).fetchone()
        if not row or not row[0]:
            return False
        # bugfinder #40 R2: with the clock offset of its stamp (``saves.clock_offset``), as a save writes it
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at, clock_offset) "
                     "VALUES(?,?,?,?,?,?) ON CONFLICT(username, media_id) DO UPDATE SET position=excluded.position, "
                     "duration=excluded.duration, updated_at=excluded.updated_at, "
                     "clock_offset=excluded.clock_offset, hidden=0",
                     (account, new, row[0], row[1], time.time(), saves.clock_offset()))
    return True


def _media(c: Copy) -> dict[str, Any]:
    return ((c.row or {}).get("stream") or {}).get("media") or {}


async def _head(state: Any, c: Copy, raw: dict[str, Any], torrents: list[dict[str, Any]]) -> tuple[float, float]:
    """(bytes of the copy's file on disk without a gap from its start, the file's size): from the piece map, or, for a
    file the NAS can't map, its progress (sequential download fills from the start)."""
    from app import partial

    media = _media(c)
    size = float(media.get("size") or raw.get("size") or 0)
    rel = media.get("rel_path")
    if rel:
        try:
            pf = await partial.find(state, Path(state.settings.downloads_dir) / str(rel), torrents)
            if pf is not None:
                pieces = await partial.gate_for(state).pieces.get(c.digest, pf.piece(0))
                return float(partial.contiguous(pf, pieces, 0, pf.size)), float(pf.size)
        except Exception:  # noqa: BLE001 - the progress below still says how far it got
            log.debug("race piece map not read", exc_info=True)
    return float(raw.get("progress", 0) or 0) * size, size


async def _watch(state: Any, race: Race) -> None:
    """The race's own look every TICK: a press left before a winner ends it; after the win, the reserve is filled,
    dropped, resumed or handed the press as the winner does (module docstring, 3-4)."""
    try:
        while not race.ended:
            await asyncio.sleep(TICK)
            await _look(state, race)
    except asyncio.CancelledError:
        raise
    except Exception:  # day 28: a race that fails to look ends as a left press does, its own copies removed
        log.exception("race look failed")
        _end(state, race, drop=race.winner is None)


def _end(state: Any, race: Race, drop: bool) -> None:
    race.ended = True
    _looked(race, time.monotonic())  # a press left before 5 s and before a winner still has its line
    if drop:
        for digest, c in list(race.copies.items()):
            if c.partner and digest != race.winner:
                _spawn(_remove(state, race, digest))
    if race.reserve and race.reserve in race.copies:
        _spawn(_remove(state, race, race.reserve))


async def _look(state: Any, race: Race) -> None:
    now = time.monotonic()
    if now - race.started > RACE_MAX or (race.switched is not None and now - race.switched > SWITCH_KEPT):
        _end(state, race, drop=race.winner is None)
        return
    if race.winner is None:
        if (race.orphaned is not None and now - race.orphaned >= ORPHAN_SECONDS) or now - race.asked >= IDLE_SECONDS:
            _end(state, race, drop=True)  # the press was left (closed, gone): its partners go
        return
    try:
        torrents = await state.qbit.torrents()
    except QbitError:
        return
    raws = {str(t.get("hash", "")).lower(): t for t in torrents}
    winner = race.copies.get(race.winner)
    raw = raws.get(race.winner)
    if winner is None or raw is None:
        _end(state, race, drop=False)  # the winner was removed: nothing left to keep a reserve for
        return
    _sample(winner, raw, now)
    reserve = race.copies.get(race.reserve or "")
    if race.reserve and (reserve is None or race.reserve not in raws):
        race.reserve, reserve = None, None
    if reserve is None:
        if race.switched is None:
            race.ended = True  # nothing to hand over to: the race is over, its copy plays on as any download
        return
    if not reserve.paused and not reserve.resumed:
        r_raw = raws[reserve.digest]
        _sample(reserve, r_raw, now)
        head, _ = await _head(state, reserve, r_raw, torrents)
        need = float(((reserve.row or {}).get("stream") or {}).get("need_bytes") or 0)
        if (need and head >= need) or now - reserve.added >= RESERVE_FILL:
            await _shelve(state, race, reserve.digest)
    if float(raw.get("progress", 0) or 0) >= 1:
        _end(state, race, drop=False)
        return
    head, size = await _head(state, winner, raw, torrents)
    bitrate = winner.bitrate or FALLBACK_RATE
    position = await asyncio.to_thread(_position, state, race.account, _media(winner).get("id"))
    lead = head / bitrate - position
    if lead >= RESERVE_AHEAD or (size and head / size >= RESERVE_SHARE):
        log.info("race reserve dropped", extra={"hash": race.handle, "lead_s": round(lead), "after_s":
                                                round(now - race.started)})
        _end(state, race, drop=False)
        return
    rate = _rate(winner, now)
    if winner.peers == 0 or (rate is not None and rate < DEAD_RATE):
        race.dead_since = race.dead_since or now
    else:
        race.dead_since = None
    if race.dead_since is not None and now - race.dead_since >= DEAD_SECONDS:
        await _switch(state, race, winner, reserve)
        return
    if rate is not None and rate < bitrate:
        if race.weak_since is None:
            race.weak_since, race.weak_lead = now, lead
        elif now - race.weak_since >= WEAK_SECONDS and lead < race.weak_lead and reserve.paused:
            log.info("race reserve resumed", extra={"hash": race.handle, "lead_s": round(lead)})
            await _wake(state, race, reserve.digest)
    else:
        race.weak_since = None


FORCE_TRIES, FORCE_GAP = 6, 0.5  # the resumed reserve's look for its leaving "stopped" before force start


async def _force_press(state: Any, race: Race, digest: str) -> None:
    """The lead's call (ROADMAP): the reserve that takes over the press IS the press's copy, so it is force-started
    as the press's own copy is (the speed fixes' ``watch.force_now``: tagged ``cs-forced``) and recorded as that
    press's forced wait (``watch.note_play_add``, ``forced``), so ``play_released`` and ``sweep_forced`` clear it as
    they clear the press's own. On the Jetson's qBittorrent 5.1.0 a resumed copy waited ``queuedDL`` on a full queue;
    force start takes it out of the queue. ``force_now`` skips a stopped copy, and the resume lands a moment later, so
    it waits up to FORCE_TRIES x FORCE_GAP for that. Partners that aren't handed over are never forced."""
    from app import watch

    if not await _mine(state, race, digest):
        return
    watch.note_play_add(state, digest)
    watch._play_stages(state)[digest]["forced"] = True
    for _ in range(FORCE_TRIES):
        try:
            raw = next((t for t in await state.qbit.torrents() if str(t.get("hash", "")).lower() == digest), None)
        except QbitError:
            raw = None
        if raw is not None and not str(raw.get("state", "")).startswith(("stopped", "paused")):
            await watch.force_now(state, digest, True)
            return
        await asyncio.sleep(FORCE_GAP)
    log.warning("the hand-over copy could not be force-started", extra={"hash": race.handle})


async def _switch(state: Any, race: Race, winner: Copy, reserve: Copy) -> None:
    """The winner died: the reserve becomes the press's copy, at the same film time; the dead one is paused and kept
    as Play keeps a copy on close (``torrents.keep``: the sweep removes it unless someone plays it again)."""
    from app.attribution import record
    from app.routers import torrents as t

    if not await _mine(state, race, reserve.digest):
        # Day 28 (rule 9): another account added, joined or watched the reserve since: never this press's to take
        # over, and the winner is left as it is (before: the winner was paused and the press pointed at that copy).
        race.copies.pop(reserve.digest, None)
        race.reserve = None
        _settled(state, reserve.digest)
        log.info("race reserve held by someone else; no hand-over", extra={"hash": race.handle})
        return
    await _wake(state, race, reserve.digest, front=True)
    await _force_press(state, race, reserve.digest)
    old, new = _media(winner).get("id"), _media(reserve).get("id")
    race.carried = bool(old and new) and await asyncio.to_thread(_carry, state, race.account, old, new)
    race.switched, race.winner, race.reserve = time.monotonic(), reserve.digest, None
    _settled(state, reserve.digest)  # the press's copy now
    race.dead.add(winner.digest)
    race.copies.pop(winner.digest, None)
    if await _mine(state, race, winner.digest):
        diskguard.service(state).released(winner.digest)  # #399 S1: paused after a full disk stopped it: kept so
        with contextlib.suppress(QbitError):
            await state.qbit.pause([winner.digest])
        await asyncio.to_thread(record, state.db, race.account, t.KEPT, str((winner.row or {}).get("name") or
                                                                            winner.digest), winner.digest)
    _settled(state, winner.digest)  # kept (the kept-copy sweep's), or someone else's: not the race's
    log.info("race handed over", extra={"hash": race.handle, "carried": race.carried})


def let_go(state: Any, username: str, digest: str, *, back: bool = False) -> None:
    """The account cancelled, kept or removed one of its race's copies. The page's own copy before a winner: the page
    may take a partner next (``hand_over``), else the race ends at the next look. Any other: no longer raced.

    Day 28, ``back`` (Play's Back: ``/keep``, cancel) on the press after a win: it reaches the winner (``_back``), and
    the race ends. Before, a partner that won went on downloading, and a winner that was the page's own copy, paused
    by the keep, read as dead to the watch, which then handed the press over to the reserve and force-started it."""
    if not enabled(state):
        return
    for race in list(_races(state).values()):
        if race.account != username or race.ended or (digest not in race.copies and digest != race.handle):
            continue
        if back and digest == race.handle and race.winner is not None:
            race.ended = True
            _spawn(_back(state, race, digest))
        elif digest not in race.copies:
            continue
        elif digest == race.handle and race.winner is None:
            race.orphaned = time.monotonic()
            race.copies.pop(digest)
            _settled(state, digest)
        elif digest != race.handle:
            race.copies.pop(digest)
            _settled(state, digest)  # the page's cancel, keep or removal decides it now
            if race.reserve == digest:
                race.reserve = None


async def _back(state: Any, race: Race, digest: str) -> None:
    """Back on a press whose race has a winner: the winner is released and kept, as ``/keep`` keeps the page's own
    copy (a ``kept-download`` row, so Play again waits on it as its own), if it is still this press's alone (``_ours``:
    history False). Day 29 owner P0: it goes on downloading, unforced, as ``/keep``'s copy does; it was paused. The
    reserve goes, unless it is the copy the page just kept or cancelled itself."""
    from app import watch
    from app.attribution import record
    from app.routers import torrents as t

    winner = race.winner
    if winner and winner != digest:
        raw = await _row(state, winner)
        if raw is not None and not t._finished(raw) and await asyncio.to_thread(_ours, state, race, winner, raw):
            # The desk's review: released only when it is still this press's alone, as ``/keep`` does. Released
            # first, another member's Play wait force-starting the same copy undid its own force.
            watch.play_released(state, winner)
            await asyncio.to_thread(record, state.db, race.account, t.KEPT, str(raw.get("name") or winner), winner)
    if race.reserve and race.reserve != digest:
        await _remove(state, race, race.reserve)
    elif race.reserve:
        race.copies.pop(digest, None)
        race.reserve = None
        _settled(state, digest)  # the page kept or cancelled it itself
    log.info("race ended by Back", extra={"hash": race.handle, "winner_is_own": winner == digest})
