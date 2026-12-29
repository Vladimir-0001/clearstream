"""The greedy layer: win the seconds before the press (day 27, docs/GET-AND-PLAY.md "Day 27: the greedy layer").

Off unless ``settings.greedy`` (CLEARSTREAM_GREEDY): with it off, ``of(state)`` is None and no hook does anything.
One warm per member, of two kinds:

- **sheet**: a member's Play lookup of a title (``/releases`` with ``play`` or ``order``: the opened title sheet, the
  TV's Get & play) answers with the copy Play would take first (``play_order``). That copy is added to qBittorrent,
  tagged ``TAG``, into ``<save path>/.cs-warm/<slot>``, and fetches its opening up to ``greedy_warm_bytes``; then a
  ``TRICKLE`` limit keeps its peers connected. It goes, with its files, ``SHEET_TTL`` after the member's last ask.
- **next**: while a member plays an episode whose next one isn't on the NAS (``/display``'s ``next_status``
  "missing"), a progress save within ``NEXT_LEAD`` of the end starts the next episode's warm, looked up as that
  member. It goes ``NEXT_IDLE`` after the saves stop.

The press (``claim``, from ``add_result``) adopts its member's own warm: moved into the save path, its limit lifted,
untagged, and then recorded as that member's add like any other.

Day 28 (docs/TORRENT-ENGINES.md "Day 28: the race and the warms through the engine"): with the opening engine on and
taking warms (health ``"warm": 1``), a warm is the ENGINE's (``Warm.engine``; opening_engine/lease.py): in no list, only
its opening fetched, removed with its files unless ``tend`` renews its lease (LEASE), and the press adopts it as its own
engine copy (``_adopt_engine``). Otherwise, as below, a tagged qBittorrent copy. Every rule below holds for both.

Privacy (card rule 9). A warm is in no answer: ``QbitClient.hidden_tag`` leaves it out of every ``torrents()`` list
(Downloads, availability, the library's downloading rule), and the library scan skips dot-folders. In one qBittorrent a
copy is one torrent, so two members' warms of the same copy can't both be kept, and however that is settled, one of
them would tell from how long its press takes that the other had opened the title. So the household's newest Play
lookup holds the warms: another account's Play lookup removes every warm, whatever it warmed (``browse``), and a
start another account's Play lookup overtook is dropped. What that leaves is that someone else opened a title, never
which (the owner's presence channels, 2026-11-27; docs/SECURITY.md "Day 27: presence channels"). Their mitigations:
- the removal runs in the background: the other account's lookup never waits on it;
- a press does the same qBittorrent work whether or not another account's warm of its copy is there (``claim``: one
  removal, a dummy one when there is none, as OpenSSH hashes a password for an unknown user);
- no quiet window: a warm starts at its member's own lookup, whoever else browsed before it;
- a warm lost to another account's lookup starts again ``RETRY`` (jittered) later, once no other account's warm is
  there, while its member may still press.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import posixpath
import random
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from app.qbit import QbitError, QbitUnavailable

log = logging.getLogger("clearstream.greedy")

TAG = "cs-warm"
FOLDER = ".cs-warm"  # under the save path: the library scan skips dot-folders (indexer._walk)
SLOTS = 8  # folders a warm may use in turn, so a new one never writes where a removed one is still being deleted
TRICKLE = 16 * 1024  # bytes/s once a warm's opening is in: its peers stay connected for the press
SHEET_TTL = 90.0  # sheet warm TTL after last ask (closed sheets also cancel immediately)
NEXT_LEAD = 600.0  # an episode's next one is warmed from this many seconds before its end
NEXT_IDLE = 180.0  # ... and goes this long after the playing episode's last progress save
MAX_AGE = 3600.0  # no warm is kept longer, pressed or not
RETRY = (5.0, 20.0)  # s, drawn per loss: a warm another account's lookup removed starts again this long after
DUMMY = "0" * 40  # the hash a press removes when no other account's warm of its copy is there (the same work)
TEND = 2.0
PICK_POLL = 0.25  # fast poll between tend rounds while a season-pack pick warm waits for its file list
SEARCH_WAIT = 15.0  # s to await an account's own in-flight Play lookup before giving up on sheet warmup
GONE_WAIT = 5.0  # a removal waits this long for qBittorrent to stop listing the warm
MOVE_WAIT = 5.0  # an adoption waits this long for the warm's data to reach the save path
CLAIM_HOLD = 60.0  # day 29 P0 (desk review): no warm of a copy its own account's press claimed starts for this long


class _Token:
    """Identity token for an in-flight warm start or search wait, tagging its title key and kind."""

    __slots__ = ("key", "kind")

    def __init__(self, key: tuple[Any, ...], kind: str = "sheet") -> None:
        self.key = key
        self.kind = kind


def _streams_busy() -> bool:
    """True while anyone in the household is actively streaming (HLS/VOD session or conversion in flight).
    Content- and identity-blind: a household-wide presence bit so browsing warms yield to active playback."""
    from app import transcode, vod

    cutoff = time.monotonic() - transcode.HLS_ACTIVE_SECONDS
    sessions = (*transcode._hls.values(), *vod._sessions.values())
    if any(s.last_access > cutoff for s in sessions):
        return True
    return getattr(transcode._sessions, "_value", transcode.MAX_SESSIONS) < transcode.MAX_SESSIONS


_SEEDING_STATES = frozenset({"uploading", "stalledup", "queuedup", "forcedup", "checkingup"})


def _busy_reason(torrents: list[dict[str, Any]]) -> str | None:
    """What a household (non-warm) download makes a sheet warm yield to, for the log: "opening deadline" (an opening
    press waits on deadlines; it wins), "other download" (one pulling bytes), or None. Who yields is unchanged (day
    38): before, every yield logged "active playback", even for a download that was not one."""
    reason = None
    for t in torrents:
        if float(t.get("progress") or 0) >= 1.0:
            continue
        state = str(t.get("state") or "").lower()
        if state.startswith(("stopped", "paused", "error", "missing")) or state in _SEEDING_STATES:
            continue
        if t.get("engine") == "opening" and int(t.get("deadlines") or 0) > 0:
            return "opening deadline"
        if int(t.get("dlspeed") or 0) > 0:
            reason = "other download"
    return reason


def _downloads_busy(torrents: list[dict[str, Any]]) -> bool:
    """True while any household (non-warm) download is actively pulling bytes or waiting on opening deadlines."""
    return _busy_reason(torrents) is not None


@dataclass
class Warm:
    account: str
    key: tuple[Any, ...]  # (kind, id, season, episode)
    kind: str  # "sheet" | "next"
    info_hash: str
    slot: int
    started: float
    seen: float
    trickled: bool = False
    release: dict[str, Any] | None = None  # the copy, so a warm lost to another account's lookup can start again
    retry: float = 0.0  # lost: when it may start again (``_lost``)
    engine: bool = False  # day 28: held in the opening engine (a lease it renews), not in qBittorrent
    # Round 4: a season pack's episode (season, episode), from its link's mark; ``file``, the pack's file for it once
    # the engine has the file list (``watch.episode_file``, the press's own rule), told the engine by a focus.
    episode: tuple[int, int] | None = None
    file: int | None = None
    named: float = 0.0  # round 5: when ``file`` was named (monotonic): a pick warm fetches nothing before it
    piece_size: int = 0  # observed torrent piece_length (bytes); recorded in releases only after adopt_warm succeeds


@dataclass
class Watching:
    media_id: int
    title_id: str
    season: int
    episode: int
    position: float = 0.0
    duration: float = 0.0
    seen: float = 0.0
    asked: bool = False  # its next episode's warm was looked for (once per episode played)


def of(state: Any) -> Greedy | None:
    """The app's greedy layer, or None with the flag off, and on beta (``qbit_automation`` false: Clearstream changes
    nothing in qBittorrent on its own, so ``tend`` would never limit or expire a warm; the desk's review item 4)."""
    settings = state.settings
    if not getattr(settings, "greedy", False) or getattr(settings, "qbit_automation", True) is False:
        return None
    svc = getattr(state, "_greedy", None)
    if svc is None:
        svc = state._greedy = Greedy(state)
    return svc  # type: ignore[no-any-return]


async def _neutral(coro: Any) -> Any:
    """``coro`` as no account (an empty context): a warm is the server's, so its removal never meets a request's
    account rules (beta's ``readonly_accounts``; the desk's review item 3)."""
    return await contextvars.Context().run(asyncio.ensure_future, coro)


def weak_at_press(state: Any, digest: str, username: str) -> bool:
    """Round 4 (the re-measure's "weak top copies"): ``username``'s press adopted ``digest`` as a warm that had its
    dwell and held under WEAK_BYTES of its opening, WEAK_HOLD s ago at most. Its availability row then reads "held"
    (``partial.stream_option``), so Play starts the copy alongside at the press, not at the 30-45 s rules. Only that
    account's own answer: another account's look at the same copy reads the copy's own state."""
    layer = getattr(state, "_greedy", None)
    found = layer._weak.get(username) if layer is not None else None
    if found is None:
        return False
    if time.monotonic() - found[1] > WEAK_HOLD:
        layer._weak.pop(username, None)
        return False
    return found[0] == digest.lower()


def _refused(exc: QbitError) -> bool:
    """The engine answered, and said no (a 4xx: the call did nothing), as against no answer (a timeout, a refused
    connection, a 5xx), after which it may or may not have done it (round 2, desk MAJOR)."""
    from app.qbit import QbitRequestError

    text = str(exc)
    return isinstance(exc, QbitRequestError) and ("not found" in text or any(f"HTTP 4{d}" in text for d in range(10)))


def refused_for_sure(exc: QbitError) -> bool:
    """Round 5 (the desk's security review of #512 r4, Minor 1): an add or a move that certainly placed nothing, so its
    placement record goes (``torrents.placement``): any request error but a 5xx, which may have done it. That is a
    4xx or 404 (``_refused``: the engine's 409 over a held name, a gone copy), qBittorrent's "Fails." or invalid file,
    and a read-only client's own refusal (``QbitReadOnly``: never sent). Not a timeout, no answer or a 5xx."""
    from app.qbit import QbitRequestError

    return isinstance(exc, QbitRequestError) and not any(f"HTTP 5{d}" in str(exc) for d in range(10))


async def _engine(coro: Any) -> Any:
    """Day 28: one call to the opening engine, as no account, bounded as the router bounds its reads (HEALTH_WAIT): an
    engine that doesn't answer is ``QbitUnavailable``, so a warm never holds a press up for the client's 10 s."""
    from app.engine import HEALTH_WAIT
    from app.qbit import QbitUnavailable

    try:
        return await asyncio.wait_for(_neutral(coro), HEALTH_WAIT)
    except asyncio.TimeoutError as exc:
        raise QbitUnavailable("the opening engine didn't answer in time") from exc
    except ValueError as exc:
        # Day 37 round 4 (the desk's security review of #512 r3, m4): an answer that isn't JSON fails open as no answer
        # does (the router's lists do the same), never a 500 to the press
        raise QbitUnavailable("the opening engine's answer wasn't JSON") from exc


SWEEP_TRIES, SWEEP_GAP = 10, 30.0  # start-up's removal of warms left from before, while qBittorrent doesn't answer


def in_warm_folder(row: dict[str, Any], save_root: str) -> bool:
    """Desk review (flag-off reachable): only a torrent saved under ``<save path>/.cs-warm/`` is a warm. A family
    torrent someone tagged TAG by hand in qBittorrent's own UI is never removed with its files."""
    where = posixpath.normpath(str(row.get("save_path") or ""))
    warm_root = posixpath.normpath(posixpath.join(save_root, FOLDER))
    return where == warm_root or where.startswith(warm_root + "/")


def _moving(row: dict[str, Any]) -> bool:
    """Day 28 warm-cleanup: qBittorrent is moving this torrent's data (only an adoption's setLocation moves a warm).
    Its ``save_path`` still reads the warm folder until the move ends, but the data may be in the save path already."""
    return str(row.get("state") or "") == "moving"


async def warm_rows(state: Any) -> list[dict[str, Any]]:
    """Day 37 round 3 (the desk's review of #512 r2, MUST), narrowed in round 4 (the desk's security review of r3,
    Major 1): qBittorrent's ``TAG`` rows the taken-name check (``torrents._taken_by_others``) counts, which
    ``torrents()`` leaves out (``hidden_tag``): only an adoption's, moving into the save path (``_moving``) or moved
    there but not yet untagged. A warm at rest in its own ``.cs-warm/<n>`` folder shares no folder with anything and
    counts for no one: a 409 over it told a member WHAT another account had open (SECURITY.md rule 10), and a press of
    another copy 409'd against the presser's own warm. An adoption between its check and qBittorrent's move starting
    is in the placement record instead (``torrents.placed``, under ``torrents.placing``). The opening engine's warms
    are not asked: at rest they count for no one either, and an adoption makes one a listed copy in the same step (the
    router's list, its last answer standing in while the engine is quiet). Raises QbitError when qBittorrent can't
    list them."""
    client = getattr(state.qbit, "qbittorrent", state.qbit)
    tagged = getattr(client, "tagged", None)
    rows = list(await tagged(TAG)) if tagged is not None else []
    save_root = state.settings.qbit_save_path
    return [r for r in rows if _moving(r) or not in_warm_folder(r, save_root)]


def _own_name(name: Any, info_hash: str) -> list[dict[str, Any]]:
    """A warm without metadata as ``_taken``'s file rows: its name, the top name its files will take (a magnet's dn);
    none when it has no name of its own yet (qBittorrent then shows the hash)."""
    name = str(name or "")
    return [] if not name or name.lower() == info_hash.lower() else [{"name": name}]


def _tops(files: list[dict[str, Any]]) -> set[str]:
    """The first path element of each of these file rows: the names a move or an add of them takes in the save path."""
    return {PurePosixPath(str(row.get("name") or "")).parts[0] for row in files
            if PurePosixPath(str(row.get("name") or "")).parts}


def placing(state: Any) -> Any:
    """``torrents.placing``: the one placement lock (imported late: the router imports this module)."""
    from app.routers.torrents import placing as lock

    return lock(state)


def placement(state: Any, info_hash: str, names: set[str]) -> Any:
    """``torrents.placement``: around one adoption's move, its placement record (imported late, as ``placing``)."""
    from app.routers.torrents import placement as record

    return record(state, info_hash, names)


def _listed(row: dict[str, Any] | None, files: list[dict[str, Any]]) -> set[str]:
    """The names a list will show this warm under once it is moved (what ``placement`` holds, as a listed copy counts
    in ``torrents._taken_by_others``): its row's name, and the one top folder its files share. Not each file's name of
    a pack with no root folder (round 5, the desk's nit: ``E01.mkv``); with no row and no shared folder (an engine
    warm's list without one), its files' top names."""
    tops = _tops(files)
    names = {str(row.get("name"))} if row and row.get("name") else set()
    names |= tops if len(tops) == 1 else set()
    return names or tops


async def _taken(state: Any, files: list[dict[str, Any]], info_hash: str) -> bool:
    """Day 28 warm-cleanup (TORRENT-ENGINES.md "Day 28: qBittorrent's move keeps same-named files"): a name these
    torrent files would take in the save path (each one's first path element) is there already, by the rule a
    member's add is refused with (``torrents._names_land``, PT-60/PT-62: as libtorrent writes the name). qBittorrent
    5.1's setLocation keeps such a file and takes it as the torrent's own, and a later removal with files deletes it.
    A name that can't be told, or no downloads folder to look in (the app's read-only view of it), counts as taken.
    Day 37 round 2 (the desk's MAJOR): ``torrents._names_taken``, which also reads qBittorrent's list, so an empty
    leftover folder another download still owns is taken here too (``_names_land`` alone let a warm move into it)."""
    from app.routers.torrents import _names_taken

    if not await asyncio.to_thread(Path(state.settings.downloads_dir).is_dir):
        return True
    names = set()
    for row in files:
        parts = PurePosixPath(str(row.get("name") or "")).parts
        if not parts or parts[0] == "/" or ".." in parts:
            return True
        names.add(parts[0])
    return await _names_taken(state, names, info_hash)


async def sweep_left(state: Any) -> int:
    """Start-up, flag on or off (the desk's review item 5: a flag turned off after it was on left its warms in
    Downloads, still fetching): every torrent tagged TAG goes, with its files. Warms live in memory, so none is wanted
    after a restart; ``hidden_tag`` keeps them out of every answer meanwhile. Not on beta. Returns how many went."""
    if getattr(state.settings, "qbit_automation", True) is False:
        return 0
    qbit = getattr(state.qbit, "qbittorrent", state.qbit)
    for attempt in range(SWEEP_TRIES):
        try:
            found = [t for t in await qbit.tagged(TAG, fresh=True) if in_warm_folder(t, state.settings.qbit_save_path)]
            rows = [str(t.get("hash", "")).lower() for t in found if not _moving(t)]
            # Day 28 warm-cleanup: one an adoption was moving when the app stopped goes without its files
            moving = [str(t.get("hash", "")).lower() for t in found if _moving(t)]
            if rows:
                await _neutral(qbit.delete(rows, delete_files=True))
            if moving:
                await _neutral(qbit.delete(moving, delete_files=False))
            if found:
                log.info("greedy warms left from before a restart removed",
                         extra={"count": len(found), "moving": len(moving)})
            return len(found)
        except (QbitError, ValueError) as exc:  # desk review: a bad answer must not end the sweep task quietly
            log.info("greedy sweep failed", extra={"error": repr(exc)[:200], "attempt": attempt + 1})
            await asyncio.sleep(SWEEP_GAP)
    return 0


def eligible(found: dict[str, Any], *, packs: bool = False) -> dict[str, Any] | None:
    """The copy a Play press would take first from this answer, if it would take it now: every source answered, or
    (as the TV's ``play_now`` and the web's ``releaseChoices``) a well-shared copy that starts without converting. A
    season pack's episode only with ``packs`` (round 4: the engine names the warm's file, ``warm_pick``) and only a
    pack choice whose link asks for one episode (``watch.mark_episode``): its file is then the press's own pick."""
    from app.readyahead import WELL_SHARED
    from app.releases import start_cost
    from app.routers.entertainment import play_order
    from app.watch import marked_episode

    copies = play_order(found)
    if not copies or (copies[0].get("pack") and not (packs and marked_episode(copies[0].get("magnet_url")))):
        return None
    top = copies[0]
    takes = found.get("complete") or (not found.get("provisional") and start_cost(top) == 0
                                      and (top.get("availability") or {}).get("level") in WELL_SHARED)
    return top if takes else None


class Greedy:
    def __init__(self, state: Any) -> None:
        self.state = state
        self._warms: dict[str, Warm] = {}  # account -> its one warm
        self._lost: dict[str, Warm] = {}  # account -> its warm another account's lookup removed, to start again
        self._watching: dict[str, Watching] = {}  # account -> the episode it plays whose next one isn't here
        self._starting: dict[str, object] = {}  # account -> the token of its warm being added (gone: overtaken)
        self._removing: set[asyncio.Task[Any]] = set()  # removals ``browse`` left running
        self._tasks: set[asyncio.Task[Any]] = set()
        self._locks: tuple[asyncio.AbstractEventLoop, asyncio.Lock] | None = None
        self._slot = 0
        # Round 4: account -> (the hash its press adopted as a weak warm, when): its own answer only
        # (``weak_at_press``); one per account, replaced by its next, so no account's entry pushes out another's.
        self._weak: dict[str, tuple[str, float]] = {}
        # Day 28 warm-cleanup: hashes of warms that go WITHOUT their files (a move into the save path was asked, or
        # is under way) and that qBittorrent still lists: ``tend`` asks again, ``claim`` before an add of that copy.
        self._kept: set[str] = set()
        # Day 29 P0 (desk review): account -> (the copy its own press last claimed, when): its own ``_start`` skips
        # that copy for CLAIM_HOLD; one per account, replaced by its own next, never read for another account.
        self._claimed: dict[str, tuple[str, float]] = {}

    # ------------------------------------------------------------------ helpers
    @property
    def qbit(self) -> Any:
        """qBittorrent's own client: its warms are tagged rows there."""
        return getattr(self.state.qbit, "qbittorrent", self.state.qbit)

    @property
    def opening(self) -> Any:
        """Day 28: the opening engine's client while it takes warms (health ``"warm": 1``, the router's last read), or
        None (flag off, or an engine from before warms): the client a warm starts in and a dummy removal asks
        (``_gone``), the same whoever's warms there are."""
        router = self.state.qbit
        opening = getattr(router, "opening", None)
        return opening if getattr(router, "play", False) and getattr(opening, "warms", False) else None

    def _packs(self) -> bool:
        """Round 4: a season pack's episode may be warmed: the engine takes warms whose file the app names
        (health ``"warm_file": "pick"``, the router's last read)."""
        return self.opening is not None and bool(getattr(self.opening, "warm_pick", False))

    async def _engine_takes(self) -> bool:
        """The next warm starts in the opening engine: its health is up and takes warms. Asked as the warm's member
        (``_start`` runs in their context): the router's health answers are kept per account, so another member's
        warm never spares or fills this one's ask (rule 9, as for Play's adds)."""
        takes = getattr(self.state.qbit, "takes_warms", None)
        return takes is not None and bool(await takes())

    async def _held(self, warms: list[Warm] | None = None, also: tuple[str, ...] = ()) -> set[str]:
        """The engine's warms still held, of ``warms`` (default: every engine warm tracked) and ``also`` (hashes no
        warm may track), their leases renewed (LEASE); one ask whenever the engine takes warms, whoever's they are.
        Not asked without an engine."""
        opening = self.opening
        if opening is None:
            return set()
        asked = [w.info_hash for w in (self._warms.values() if warms is None else warms) if w.engine]
        return await _engine(opening.renew_warms([*asked, *also], LEASE))  # type: ignore[no-any-return]

    def _lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._locks is None or self._locks[0] is not loop:
            self._locks = (loop, asyncio.Lock())
        return self._locks[1]

    def _claimed_by(self, account: str, info_hash: str) -> bool:
        """``account``'s own press claimed ``info_hash`` less than CLAIM_HOLD ago (only its own entry is read)."""
        claimed = self._claimed.get(account)
        return claimed is not None and claimed[0] == info_hash and time.monotonic() - claimed[1] < CLAIM_HOLD

    def _others(self, account: str | None) -> bool:
        """Another account has a warm, or one being added."""
        return any(who != account for who in (*self._warms, *self._starting))

    def _spawn(self, coro: Any, context: contextvars.Context | None = None) -> asyncio.Task[Any]:
        # (context.run, not create_task's context=, which is 3.11's)
        task = (context or contextvars.copy_context()).run(asyncio.get_running_loop().create_task, coro)
        self._tasks.add(task)
        task.add_done_callback(self._done)
        return task

    def _done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.warning("greedy task failed", extra={"error": repr(task.exception())[:200]})

    async def _rows(self, *, fresh: bool = False) -> dict[str, dict[str, Any]]:
        save_root = self.state.settings.qbit_save_path
        return {str(t.get("hash", "")).lower(): t for t in await self.qbit.tagged(TAG, fresh=fresh)
                if in_warm_folder(t, save_root)}

    # ------------------------------------------------------------------ hooks
    def browse(self, account: str, key: tuple[Any, ...] | None = None) -> None:
        """``account``'s Play lookup (a title sheet, the TV's Get & play; never a prefetch) is under way: every other
        account's warm goes, and every other account's start is dropped, whatever they warmed, so nothing this
        account's offer then warms can meet one (the module's privacy rule). When ``key`` names a different title than
        ``account``'s own sheet warm (e.g. moving to a library title or another sheet), ``account``'s old sheet warm is
        cancelled promptly too. Out of the lookup's way: the warms leave ``_warms`` now and removals run in the
        background, so this lookup takes the same time whether or not anyone else had a warm (SECURITY.md "Day 27:
        presence channels", channel G2)."""
        for who in [who for who in self._starting if who != account]:
            self._starting.pop(who, None)  # overtaken: its ``_start`` adds nothing
        if key is not None and (cur := self._starting.get(account)) is not None:
            cur_key = getattr(cur, "key", None)
            if cur_key is not None and cur_key != key and getattr(cur, "kind", "sheet") == "sheet":
                self._starting.pop(account, None)
        gone = [w for w in self._warms.values() if w.account != account]
        now = time.monotonic()
        for w in gone:
            self._warms.pop(w.account, None)
            if w.release is not None and now - w.started < MAX_AGE:
                w.retry = now + random.uniform(*RETRY)  # noqa: S311 - jitter, not a secret
                self._lost[w.account] = w
        if key is not None:
            own = self._warms.get(account)
            if own is not None and own.kind == "sheet" and own.key != key:
                self._warms.pop(account, None)
                gone.append(own)
            lost = self._lost.get(account)
            if lost is not None and lost.kind == "sheet" and lost.key != key:
                self._lost.pop(account, None)
        if not gone:
            return
        task = self._spawn(self._remove(gone))
        self._removing.add(task)
        task.add_done_callback(self._removing.discard)

    def cancel(self, account: str) -> None:
        """Cancel ``account``'s own title-sheet warm when they close the sheet (never touches other accounts or
        next-episode warms). Removal runs in the background."""
        cur = self._starting.get(account)
        if cur is not None and getattr(cur, "kind", "sheet") == "sheet":
            self._starting.pop(account, None)
        lost = self._lost.get(account)
        if lost is not None and lost.kind == "sheet":
            self._lost.pop(account, None)
        own = self._warms.get(account)
        if own is None or own.kind != "sheet":
            return
        self._warms.pop(account, None)
        task = self._spawn(self._remove([own]))
        self._removing.add(task)
        task.add_done_callback(self._removing.discard)

    async def _remove(self, warms: list[Warm]) -> None:
        async with self._lock():
            await self._drop(warms)

    def touch(self, account: str, key: tuple[Any, ...]) -> None:
        now = time.monotonic()
        for warm in (self._warms.get(account), self._lost.get(account)):
            if warm is not None and warm.key == key:
                warm.seen = now

    def offer(self, account: str, key: tuple[Any, ...], found: dict[str, Any]) -> None:
        """A Play lookup of ``key`` answered ``found`` for ``account``: warm its first copy (in the background)."""
        self.touch(account, key)
        warm = self._warms.get(account)
        if (warm is not None and warm.key == key) or account in self._starting:
            return
        release = eligible(found, packs=self._packs())
        if release is not None:
            self._lost.pop(account, None)  # this lookup's own warm replaces one lost earlier
            self._starting[account] = token = _Token(key, "sheet")
            self._spawn(self._start(account, key, "sheet", release, token))

    def offer_inflight(self, account: str, key: tuple[Any, ...], search: Any) -> None:
        """When a Play lookup returned early (e.g. sheet open's ``wait=0``) while ``account``'s own ``search`` is
        still running, wait on ``search.settled`` / ``search.done`` so warmup starts as soon as the local index
        answers instead of waiting for the client's next poll."""
        if search is None:
            return
        warm = self._warms.get(account)
        if (warm is not None and warm.key == key) or account in self._starting:
            return
        self._lost.pop(account, None)
        self._starting[account] = token = _Token(key, "sheet")
        self._spawn(self._wait_offer(account, key, search, token))

    async def _wait_offer(self, account: str, key: tuple[Any, ...], search: Any, token: object) -> None:
        """Await ``account``'s own in-flight Search and start the sheet warm the instant an eligible copy lands."""
        def mine() -> bool:
            return self._starting.get(account) is token and not any(w != account for w in self._warms)

        release: dict[str, Any] | None = None
        try:
            deadline = time.monotonic() + SEARCH_WAIT
            for event in (search.settled, search.done):
                if not mine():
                    return
                left = deadline - time.monotonic()
                if left <= 0:
                    return
                if not event.is_set():
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(event.wait(), timeout=left)
                if not mine():
                    return
                release = eligible(search.snapshot(), packs=self._packs())
                if release is not None:
                    break
            if release is not None and mine():
                await self._start(account, key, "sheet", release, token)
        except Exception as exc:  # noqa: BLE001 - only a head start
            log.info("greedy warm wait failed", extra={"error": repr(exc)[:200]})
        finally:
            if self._starting.get(account) is token:
                self._starting.pop(account, None)

    def watching(self, account: str, media_id: int, title_id: str, season: int, episode: int) -> None:
        """``/display``: ``account`` plays ``media_id``, an episode whose next one (``season``, ``episode``) is
        missing from the NAS."""
        now = time.monotonic()
        was = self._watching.get(account)
        if was is not None and (was.media_id, was.season, was.episode) == (media_id, season, episode):
            was.seen = now
            return
        # One entry per account (replaced by its next episode played), gone NEXT_IDLE after its last save (``tend``):
        # never evicted by another account's.
        self._watching[account] = Watching(media_id, title_id, season, episode, seen=now)

    def progress(self, account: str, media_id: int, position: float, duration: float) -> None:
        """A progress save (a worker thread: only plain assignments here)."""
        watch = self._watching.get(account)
        if watch is not None and watch.media_id == media_id:
            watch.position, watch.duration, watch.seen = position, duration, time.monotonic()

    async def claim(self, account: str | None, info_hash: str, *, adopt: bool = True) -> bool:
        """Before an add of ``info_hash`` (``add_result``, the pasted-magnet and upload routes). True: it was this
        account's own warm, now adopted (``adopt``), so the caller adds nothing and records it as its add. Another
        account's warm of it goes first, so the add finds none (that account's press then joins this download, as any
        press of a copy someone added does). A member's add does the same qBittorrent work either way: without such a
        warm, ``DUMMY`` is removed instead (SECURITY.md "Day 27: presence channels", channel G3). ``account`` None
        (ready-ahead, Follow: no member waits on the answer): only a warm of that copy goes, and no dummy.

        Day 29 P0 (docs/GET-AND-PLAY.md "Day 29 P0: the warm that took the press's copy"): this account's warm still
        being started (its link resolving outside the lock) is overtaken, as ``browse`` overtakes another account's:
        its ``_start`` adds nothing. Before, it could land between this look and the press's own add, and take the copy
        the press was adding (production: a press dead, a first copy lost). The desk's review: and no later start of
        this account warms this copy for CLAIM_HOLD (``_claimed_by``: a sheet still polling after Play offers again)."""
        digest = info_hash.lower()
        async with self._lock():
            if account is not None:
                self._starting.pop(account, None)
                self._claimed[account] = (digest, time.monotonic())
            rows = await self._rows(fresh=True)  # every add looks once, so an untracked copy is found too
            # Day 28: and once at the engine while it takes warms, whoever's warms it holds (renewing them: G3's work
            # is the same with or without one), this copy's hash included: an untracked warm of it (a removal that
            # failed) goes first, as in qBittorrent, else the engine would refuse this add and the press would go to
            # qBittorrent, slower, telling that someone had warmed this very copy.
            try:
                held: set[str] | None = await self._held(also=(digest,))
            except QbitUnavailable:
                # No answer within HEALTH_WAIT: round 2 (desk MINOR), the router learns it too, so this press pays
                # this one wait and goes on to qBittorrent (as this add's account: claim runs in its request's context)
                if (unanswered := getattr(self.state.qbit, "unanswered", None)) is not None:
                    unanswered()
                held = None
            except QbitError:
                held = None  # a look that failed otherwise: the same as no answer, below
            # Round 2 (desk MINOR): a failed look never holds up or fails the add, and nothing more is asked of the
            # engine for it (no adopt, no removal, no dummy: before, two more 2 s waits). An engine warm then counts
            # as none (its lease ends it, never renewed again), and the rest is as with no engine attached: the same
            # qBittorrent work whoever's warm it was (G3, test_b_s_press_does_the_same_work_while_the_engine_hangs…).
            engine_ok = held is not None
            warm = next((w for w in self._warms.values() if w.info_hash == digest), None)
            if warm is not None and warm.engine and not engine_ok:
                self._warms.pop(warm.account, None)
                warm = None
            if warm is not None and adopt and warm.account == account:
                return await self._adopt(warm)
            if warm is not None:
                await self._drop([warm])
            elif digest in self._kept:
                await self._gone([digest], files=False)  # day 28 warm-cleanup: a moved warm's removal that failed
            elif digest in rows:
                # tagged, but no warm tracks it (a removal failed): it goes too, without its files while it moves
                await self._gone([digest], files=not _moving(rows[digest]))
            elif held and digest in held:
                await self._gone([digest], engine=True)  # day 28: the same in the engine
            elif account:  # where a warm would start now (qBittorrent while the engine doesn't answer)
                await self._gone([], dummy=True, engine=engine_ok and self.opening is not None)
            return False

    # ------------------------------------------------------------------ the work
    async def _start(self, account: str, key: tuple[Any, ...], kind: str, release: dict[str, Any],
                     token: object) -> None:
        """Add ``account``'s warm, unless another account's Play lookup overtook it (``browse`` took ``token``) or
        another account holds a warm (theirs was the newer lookup, or a next episode's): the same rule whatever
        either of them warmed."""
        from app.watch import marked_episode

        def mine() -> bool:
            return self._starting.get(account) is token and not any(w != account for w in self._warms)

        try:
            if kind == "sheet" and _streams_busy():
                log.info("greedy warm yielded", extra={"kind": kind, "yielded_to": "playback"})
                return
            # The link first, outside the lock: an indexer's slow answer never holds another account's lookup.
            resolved = await self._resolve(release) if mine() else None
            if resolved is None:
                return
            info_hash, link = resolved
            from app import fakes  # P0 #167: a listed fake, or a .torrent whose file list shows one, is never warmed

            files = fakes.torrent_files(link) if isinstance(link, bytes) else None
            if await asyncio.to_thread(fakes.refuse, self.state.db, info_hash, files, (release.get("title"),)):
                log.info("greedy warm skipped a fake copy", extra={"kind": kind})
                return
            async with self._lock():
                if not mine():
                    return
                if self._claimed_by(account, info_hash):
                    return  # its own press claimed this copy: the press adds it (day 29 P0, the desk's review)
                active = await self.state.qbit.torrents()
                busy = "playback" if kind == "sheet" and _streams_busy() else None
                busy = busy or (_busy_reason(active) if kind == "sheet" else None)
                if busy:
                    log.info("greedy warm yielded", extra={"kind": kind, "yielded_to": busy})
                    return
                present = {str(t.get("hash", "")).lower() for t in active}
                if (info_hash in present or info_hash in self._kept or info_hash in await self._rows()
                        or any(w.info_hash == info_hash for w in self._warms.values())):
                    return  # a household download (it shows as one) or a warm already
                engine = await self._engine_takes()
                episode = marked_episode(release.get("magnet_url")) if release.get("pack") else None
                if release.get("pack") and not (engine and episode and self._packs()):
                    return  # round 4: a pack's episode only as a pick warm in the engine (its file named by ``tend``)
                old = self._warms.pop(account, None)
                if old is not None:
                    await self._drop([old])
                slot = self._slot = (self._slot + 1) % SLOTS
                save = posixpath.join(self.state.settings.qbit_save_path, FOLDER, str(slot))
                s = self.state.settings
                if engine:
                    # Day 28: the opening engine's warm class (opening_engine/lease.py): in no list, its opening only
                    # (no limit to set), gone with its files unless ``tend`` renews it within LEASE. Round 4: a pack's
                    # (``pick``) fetches nothing until ``tend`` names its episode's file.
                    await _engine(self.opening.add_warm(link, save_path=save, category=s.qbit_category, lease=LEASE,
                                                        warm_bytes=int(s.greedy_warm_bytes), pick=episode is not None))
                else:
                    await self.qbit.add_tagged(link, tags=TAG, save_path=save, category=s.qbit_category, stopped=True)
                now = time.monotonic()
                self._warms[account] = Warm(account, key, kind, info_hash, slot, now, now, release=release,
                                            engine=engine, episode=episode)
                if not engine:
                    # Added stopped, then force-started: outside qBittorrent's queue, so a warm never holds one of its
                    # 3 download slots from a family download (the desk's review item 6). A missed call: ``tend``.
                    with contextlib.suppress(QbitError):
                        await _neutral(self.qbit.force_start([info_hash], True))
                log.info("greedy warm started", extra={"kind": kind, "hash": info_hash[:8], "engine": engine})
        except (QbitError, OSError) as exc:
            log.info("greedy warm not started", extra={"error": repr(exc)[:200]})
        except Exception as exc:  # noqa: BLE001 - a warm is only a head start; the press reports real problems
            log.info("greedy warm not started", extra={"error": repr(exc)[:200]})
        finally:
            if self._starting.get(account) is token:
                self._starting.pop(account, None)

    async def _resolve(self, release: dict[str, Any]) -> tuple[str, str | bytes] | None:
        """(info hash, its magnet or .torrent) for this copy, as ``add_result`` resolves it, or None."""
        from app.providers.catalog import CatalogProvider
        from app.routers.torrents import _require_space, _validate
        from app.torrentfile import validate_magnet

        s = self.state.settings
        provider = self.state.registry.get_enabled(str(release.get("provider") or ""))
        if provider is None or getattr(provider, "discovery_only", False):
            return None
        link: str | bytes | None = None
        if release.get("torrent_url") and isinstance(provider, CatalogProvider):
            link = await provider.fetch_torrent(str(release["torrent_url"]), s.max_remote_torrent_bytes)
        elif not release.get("torrent_url") and release.get("magnet_url") and provider.allows_magnets:
            link = str(release["magnet_url"]).strip()
        if isinstance(link, str):
            magnet = validate_magnet(link)
            await asyncio.to_thread(_require_space, self.state)
            return magnet.info_hash.lower(), link
        if isinstance(link, bytes):
            meta = _validate(link, s.max_remote_torrent_bytes)
            await asyncio.to_thread(_require_space, self.state, meta.total_size)
            return meta.info_hash.lower(), link
        return None

    async def _adopt(self, warm: Warm) -> bool:
        """The press found its member's warm: into the save path, unlimited, untagged (shown from now on)."""
        if warm.engine:
            return await self._adopt_engine(warm)
        save = self.state.settings.qbit_save_path
        sent = False  # day 28 warm-cleanup: the move was asked (its answer may be lost): the data may be moving
        moved = False  # the move was asked and answered: the data is the save path's from here
        try:
            tagged = (await self._rows()).get(warm.info_hash)
            if tagged is None:
                self._warms.pop(warm.account, None)
                return False  # gone meanwhile (removed in qBittorrent): an ordinary add
            got = int(tagged.get("downloaded") or 0)  # round 4: what it brought, for its line
            # Day 28 warm-cleanup (TORRENT-ENGINES.md "Day 28: qBittorrent's move keeps same-named files"): the move
            # would take a same-named file already in the save path as this torrent's own (the engine's adopt answers
            # 409 for the same). Then nothing is moved: the warm goes with its own files, from its folder only, and the
            # press adds afresh. No file list yet (no metadata): nothing to move, as an ordinary add of the magnet.
            files = await self.qbit.files(warm.info_hash)
            # Day 37 round 3: no file list yet (no metadata): the name its files will take is its name (a magnet's dn)
            named = files or _own_name(tagged.get("name"), warm.info_hash)
            # Round 4 (the desk's security review of #512 r3): the check and the move under the placement lock every
            # add takes, the move recorded before it is let go (qBittorrent's row reads at rest until its move starts)
            async with placing(self.state):
                taken = await _taken(self.state, named, warm.info_hash)
                if not taken:
                    with placement(self.state, warm.info_hash, _listed(tagged, named)):
                        sent = True
                        await self.qbit.set_location([warm.info_hash], save)
                        moved = True
            if taken:
                log.info("greedy warm not adopted: a name is taken in the save path",
                         extra={"hash": warm.info_hash[:8]})
                await self._drop([warm])
                return False
            deadline = time.monotonic() + MOVE_WAIT
            while time.monotonic() < deadline:
                row = (await self._rows(fresh=True)).get(warm.info_hash)
                if row is None or str(row.get("save_path", "")).rstrip("/") == save.rstrip("/"):
                    break
                await asyncio.sleep(0.1)
            await self.qbit.set_download_limit([warm.info_hash], 0)
            # A Play add from here on: in the queue at its front (``top``), where the Play wait force-starts it under
            # its own tag (``watch._force``); one forced untagged would look forced by hand and stay so.
            await _neutral(self.qbit.force_start([warm.info_hash], False))
            await self.qbit.top_priority([warm.info_hash])
            await self.qbit.remove_tags([warm.info_hash], TAG)
        except QbitError as exc:
            # Day 28 qbit-adopt (round 2's MAJOR in qBittorrent): once the move is asked, the data may be in the save
            # path, and qBittorrent's move may take a same-named file already there (a download removed with its files
            # kept: the library's) as the torrent's own. So the warm goes WITH its files only when qBittorrent answered
            # no before the move (a 4xx: ``_refused``, untouched in its folder); else WITHOUT them, and the press adds
            # afresh (an add that finds data there checks it). Never kept as a warm: ``tend`` would expire it WITH them.
            # Day 28 warm-cleanup: a failure before the move was asked (the files read) moved nothing either.
            wipe = not sent or (not moved and _refused(exc))
            log.warning("greedy warm not adopted", extra={"error": repr(exc)[:200], "files": wipe})
            await self._drop([warm], files=wipe)
            return False
        self._warms.pop(warm.account, None)
        self._lost.pop(warm.account, None)
        log.info("greedy warm adopted", extra={"kind": warm.kind, "hash": warm.info_hash[:8],
                                               "age_s": round(time.monotonic() - warm.started, 1),
                                               "downloaded_bytes": got})
        return True

    async def _pick_file(self, warm: Warm) -> None:
        """Round 4: a season pack's warm (a ``pick`` warm, fetching nothing yet): its asked episode's file, by the
        press's own rule (``watch.episode_file``, which ``select_pack_files`` applies to the same file list at the
        press), named to the engine with a focus; its opening is then that file's. A pack without that episode: the
        warm goes (the press would find the same). A look that fails is tried again next round."""
        from app.partial import MIN_START_BYTES
        from app.watch import episode_file

        opening = self.opening
        if opening is None or warm.episode is None:
            return
        try:
            files = await _engine(opening.files(warm.info_hash))
            if not files:
                return  # the metadata isn't in yet
            found = episode_file(files, *warm.episode)
            if found is None:
                log.info("greedy pack warm: no file for its episode", extra={"hash": warm.info_hash[:8]})
                async with self._lock():
                    # Round 5 (the desk's MINOR): not if the press adopted it meanwhile (the files read above):
                    # then it is the press's own copy, and a drop would take it with its files
                    if self._warms.get(warm.account) is warm:
                        await self._drop([warm])
                return
            if self._warms.get(warm.account) is not warm:
                return  # adopted or gone meanwhile: never a focus on the press's own copy
            # Riptide Neon audit item 2 (docs/GET-AND-PLAY.md "Riptide Neon v2 audit fixes"): index=[], no tail guess.
            # With None the engine's 2-piece guess at the file's end went before its head: 32-64 MiB on a pack's
            # 16-32 MiB pieces (opening_engine/plan.py on ``index: []``). Play's own focus names the real index.
            await _engine(opening.focus(warm.info_hash, file=int(found["index"]), index=[], need=MIN_START_BYTES,
                                        position=0))
        except QbitError as exc:
            log.info("greedy pack warm: file not named yet", extra={"error": repr(exc)[:200]})
            return
        warm.file = int(found["index"])
        warm.named = time.monotonic()  # round 5: its fetching starts here (``_adopt_engine``'s weak rule)
        log.info("greedy pack warm on its episode's file", extra={"hash": warm.info_hash[:8], "file": warm.file})

    async def _warmed(self, opening: Any, warm: Warm, *,
                      files: list[dict[str, Any]] | None = None) -> dict[str, int]:
        """Round 4: what the warm holds at its adoption: ``head_bytes``, its file's opening on disk without a gap
        (whole pieces, from the file's first piece: the pack's episode, else the largest file), and ``disk_bytes``,
        every whole piece. Empty when the engine can't say (no metadata, no answer): never holds up the press."""
        try:
            if files is None:
                files, pieces, props = await asyncio.gather(_engine(opening.files(warm.info_hash)),
                                                            _engine(opening.piece_states(warm.info_hash)),
                                                            _engine(opening.properties(warm.info_hash)))
            else:
                pieces, props = await asyncio.gather(_engine(opening.piece_states(warm.info_hash)),
                                                     _engine(opening.properties(warm.info_hash)))
        except QbitError:
            return {}
        size = int(props.get("piece_size") or 0)
        if size > 0:
            warm.piece_size = size
        if not files or not pieces or not size:
            return {}
        chosen = next((f for f in files if int(f["index"]) == warm.file), None) if warm.file is not None else None
        chosen = chosen or max(files, key=lambda f: int(f.get("size") or 0))
        first, last = (int(p) for p in chosen.get("piece_range") or (0, len(pieces) - 1))
        run = 0
        while first + run <= last and first + run < len(pieces) and pieces[first + run] == 2:
            run += 1
        return {"head_bytes": min(int(chosen.get("size") or 0), run * size),
                "disk_bytes": sum(1 for p in pieces if p == 2) * size}

    async def _adopt_engine(self, warm: Warm) -> bool:
        """Day 28: the press found its member's warm in the opening engine: the engine makes it an ordinary Play copy
        in the save path (``adopt_warm``: listed, every piece wanted, handed to qBittorrent when complete), and the
        router routes it there at once (``hold``). The same steps as qBittorrent's adoption, in one call."""
        save = self.state.settings.qbit_save_path
        opening = self.opening
        self._warms.pop(warm.account, None)  # whatever happens below: never renewed again (the lease ends a leftover)
        try:
            if opening is None or warm.info_hash not in await self._held([warm]):
                return False  # gone meanwhile (its lease ended, the engine restarted): an ordinary add
        except QbitError:
            return False  # the engine doesn't answer: no adopt and no removal (its lease ends it); an ordinary add
        known_files: list[dict[str, Any]] | None = None
        if warm.episode is not None and warm.file is None:
            # P0-6: never adopt an unnamed season-pack pick warm (picked=None in opening_engine enables every episode
            # in the pack). Name the episode's file via focus() before adopt_warm(); if metadata isn't in yet, the pack
            # lacks that episode, or files()/focus() fails, abort adoption cleanly so the press adds afresh.
            from app.partial import MIN_START_BYTES
            from app.watch import episode_file

            try:
                known_files = await _engine(opening.files(warm.info_hash))
            except QbitError as exc:
                log.info("greedy pack warm not adopted: file list unavailable", extra={"error": repr(exc)[:200]})
                if _refused(exc):
                    await self._drop([warm])
                return False
            if not known_files:
                log.info("greedy pack warm not adopted: metadata not ready", extra={"hash": warm.info_hash[:8]})
                await self._drop([warm])
                return False
            found = episode_file(known_files, *warm.episode)
            if found is None:
                log.info("greedy pack warm not adopted: missing episode", extra={"hash": warm.info_hash[:8]})
                await self._drop([warm])
                return False
            try:
                await _engine(opening.focus(warm.info_hash, file=int(found["index"]), index=[],  # head first (audit 2)
                                            need=MIN_START_BYTES, position=0))
            except QbitError as exc:
                log.info("greedy pack warm not adopted: focus failed", extra={"error": repr(exc)[:200]})
                if _refused(exc):
                    await self._drop([warm])
                return False
            warm.file = int(found["index"])
            warm.named = time.monotonic()
        # Day 37 round 3 (the desk's review of #512 r2, MUST): the engine's adoption reads names as qBittorrent's does
        # (``_taken``: the disk, every listed download and every other warm). The engine's own check saw only files
        # already written, so a press of another copy of its name, its files not in yet, shared the folder (day 28).
        try:
            named = known_files if known_files is not None else await _engine(opening.files(warm.info_hash))
        except QbitError as exc:
            log.info("greedy warm not adopted: file list unavailable", extra={"error": repr(exc)[:200]})
            return False  # its lease ends it; the press adds afresh
        if not named:  # no metadata yet: the name its files will take is its magnet's dn (round 4: the release's own)
            from app.routers.torrents import _magnet_names

            named = [{"name": n} for n in sorted(_magnet_names(str((warm.release or {}).get("magnet_url") or "")))]
        warmed = await self._warmed(opening, warm, files=known_files)  # round 4: read before adopt changes anything
        try:
            # Round 4 (the desk's security review of #512 r3): the check and the adopt under the placement lock every
            # add takes, the adopt recorded before it is let go
            async with placing(self.state):
                taken = await _taken(self.state, named, warm.info_hash)
                if not taken:
                    # The engine answers once the move is done or a moment later (``moved``): no polling (round 2).
                    with placement(self.state, warm.info_hash, _listed(None, named)):
                        await _engine(opening.adopt_warm(warm.info_hash, save))
            if taken:
                log.info("greedy warm not adopted: a name is taken in the save path",
                         extra={"hash": warm.info_hash[:8], "engine": True})
                await self._drop([warm])
                return False
        except QbitError as exc:
            if _refused(exc):
                # The engine answered no (409: files of the same names already in the save path; 404: gone): it is
                # still a warm, untouched, so it goes with its own files, and the press adds afresh.
                log.info("greedy warm not adopted", extra={"error": repr(exc)[:200]})
                await self._drop([warm])
                return False
            # Round 2 (desk MAJOR): no answer after the adopt was sent. The engine may have adopted it: then it is the
            # press's copy, its files the press's, and it is NEVER removed here (before: removed WITH its files). The
            # press goes to qBittorrent instead, and the router treats the hash as a fall-back's: any engine copy of it
            # goes WITHOUT its files once the engine lists it (item 8), a warm left over ends with its lease.
            log.warning("greedy warm adopt unanswered; the press goes to qBittorrent", extra={"error": repr(exc)[:200]})
            uncertain = getattr(self.state.qbit, "uncertain", None)
            if uncertain is not None:
                uncertain(warm.info_hash)
            return False
        self.state.qbit.hold(warm.info_hash)
        if warm.piece_size > 0:
            from app.releases import note_piece_size

            note_piece_size(warm.info_hash, warm.piece_size)
        self._lost.pop(warm.account, None)
        age = time.monotonic() - warm.started
        # Round 4: a warm that had its dwell and holds almost nothing is a slow copy already: its press is told so at
        # once (``weak_at_press``: its opening "held"), so Play starts the next copy now, not at its 30-45 s rules
        # Round 5 (the desk's MINOR): a pack's warm fetched nothing until its file was named, by design, so its dwell
        # counts from then (a pack whose file list never came: from its start, as a film's without its metadata)
        dwell = time.monotonic() - (warm.named or warm.started)
        weak = dwell >= WEAK_AFTER and warmed.get("head_bytes", WEAK_BYTES) < WEAK_BYTES
        if weak:
            self._weak[warm.account] = (warm.info_hash, time.monotonic())
        # Round 4 (the re-measure's wish): what the warm brought, in its line
        log.info("greedy warm adopted", extra={"kind": warm.kind, "hash": warm.info_hash[:8], "engine": True,
                                               "age_s": round(age, 1), "dwell_s": round(dwell, 1), "weak": weak,
                                               "pack": warm.episode is not None,
                                               "file": warm.file, **warmed})
        return True

    async def _drop(self, warms: list[Warm], *, files: bool = True) -> None:
        """Remove these warms with their files, each from the client holding it (day 28: qBittorrent or the engine),
        waiting (GONE_WAIT at most) until it holds them no more. ``files`` False: qBittorrent's without (``_adopt``)."""
        for w in warms:
            if self._warms.get(w.account) is w:
                self._warms.pop(w.account, None)
        await self._gone([w.info_hash for w in warms if w.engine], engine=True)
        await self._gone([w.info_hash for w in warms if not w.engine], files=files)

    async def _gone(self, hashes: list[str], *, dummy: bool = False, engine: bool = False,
                    files: bool = True) -> None:
        """One client's part of a removal, as no account (``_neutral``). A removal that fails (qBittorrent down, a
        timeout) leaves a tagged row nothing tracks: ``tend`` removes it again (``_untracked``), and ``claim`` before
        an add of its copy, so it can never make another member's add of that copy fail (the desk's review item 3).
        ``engine``: the opening engine's warms (day 28); one that stays (a failed removal) ends with its lease, and the
        engine refuses another add of its copy meanwhile. ``files`` False (qBittorrent's): its files stay, and the wait
        looks wherever it is (its move may have left the warm folder); one still listed is asked again
        (``_forsake``)."""
        if not hashes and not dummy:
            return
        opening = self.opening if engine else None
        if engine and opening is None:
            return  # the engine no longer takes warms: their leases end them

        async def still() -> set[str]:
            if opening is not None:
                return set(hashes) & await _engine(opening.renew_warms(hashes, LEASE))
            if not files:
                return set(hashes) & {str(t.get("hash", "")).lower() for t in await self.qbit.tagged(TAG, fresh=True)}
            return set(hashes) & set(await self._rows(fresh=True))

        if opening is None and not files:
            self._kept.update(hashes)  # day 28 warm-cleanup: until qBittorrent lists them no more (``_forsake``)
        left = set(hashes)
        try:
            if opening is not None:
                await _engine(opening.delete(hashes or [DUMMY], delete_files=True))
            else:
                await _neutral(self.qbit.delete(hashes or [DUMMY], delete_files=files))
            deadline = time.monotonic() + GONE_WAIT
            while time.monotonic() < deadline:
                if not (left := await still()):
                    break
                await asyncio.sleep(0.1)
        except QbitError as exc:
            log.info("greedy warm removal failed; tried again next round", extra={"error": repr(exc)[:200]})
            return
        self._kept.difference_update(set(hashes) - left)
        if hashes:
            log.info("greedy warm removed", extra={"count": len(hashes)})

    async def _untracked(self, rows: dict[str, dict[str, Any]]) -> None:
        """Tagged rows that no warm tracks (a removal or an add that failed half way): confirmed on a fresh look,
        under the lock (an add in flight holds it), then removed."""
        tracked = {w.info_hash for w in self._warms.values()} | self._kept
        if not set(rows) - tracked:
            return
        async with self._lock():
            tracked = {w.info_hash for w in self._warms.values()} | self._kept  # (kept: ``_forsake``'s, no files)
            fresh = await self._rows(fresh=True)
            left = [h for h in fresh if h not in tracked]
            # Day 28 warm-cleanup: one whose data is moving into the save path (an adoption's move slower than its
            # wait) goes without its files: WITH them, qBittorrent would delete them wherever the move takes them
            moving = [h for h in left if _moving(fresh[h])]
            left = [h for h in left if h not in moving]
            if moving:
                log.info("greedy untracked warms removed", extra={"count": len(moving), "moving": True})
                await self._gone(moving, files=False)
            if left:
                log.info("greedy untracked warms removed", extra={"count": len(left)})
                await self._gone(left)

    async def _forsake(self) -> None:
        """Day 28 warm-cleanup: warms whose removal without their files failed (``_kept``) are asked again, only while
        qBittorrent lists them with TAG; one no longer listed so is forgotten. Otherwise such a hidden torrent stays in
        the save path, where ``_untracked`` never looks, and every later add of its copy is refused as a duplicate."""
        if not self._kept:
            return
        async with self._lock():
            listed = {str(t.get("hash", "")).lower() for t in await self.qbit.tagged(TAG, fresh=True)}
            self._kept &= listed
            if self._kept:
                await self._gone(sorted(self._kept), files=False)

    async def tend(self) -> None:
        """One round: force-start a warm qBittorrent lists stopped, limit one whose opening is in, remove what has
        gone stale or nothing tracks, start next-episode warms and warms lost to another account's lookup."""
        now = time.monotonic()
        rows = await self._rows()
        await self._untracked(rows)
        await self._forsake()
        if self._warms:
            cap = int(self.state.settings.greedy_warm_bytes)
            stale: list[Warm] = []
            unforced: list[Warm] = []
            # Day 28: the engine's warms, their leases renewed each round (a renewal that fails keeps them this round;
            # LEASE is many rounds). The engine fetches only their openings: nothing to limit or force-start.
            held: set[str] = set()
            if any(w.engine for w in self._warms.values()):
                try:
                    held = await self._held()
                except QbitError:
                    held = {w.info_hash for w in self._warms.values() if w.engine}
            # Round 4: a pack's warm learns its episode's file once the engine has the pack's file list
            for warm in [w for w in self._warms.values() if w.episode and w.file is None and w.info_hash in held]:
                await self._pick_file(warm)
            # Yield active sheet warms immediately whenever anyone in the household is actively playing or downloading.
            sheet_busy: str | None = None  # what running sheet warms yield to (for the log), or None
            if any(w.kind == "sheet" for w in self._warms.values()):
                sheet_busy = "playback" if _streams_busy() else None
                if not sheet_busy:
                    with contextlib.suppress(QbitError):
                        sheet_busy = _busy_reason(await self.state.qbit.torrents())
            for warm in list(self._warms.values()):
                row = rows.get(warm.info_hash)
                watch = self._watching.get(warm.account)
                gone = (now - warm.seen > SHEET_TTL if warm.kind == "sheet"
                        else watch is None or now - watch.seen > NEXT_IDLE)
                if warm.engine and warm.info_hash not in held:
                    self._warms.pop(warm.account, None)  # its lease ended, or the engine restarted: nothing to do
                elif not warm.engine and row is None and now - warm.started > LISTED_WAIT:
                    self._warms.pop(warm.account, None)  # removed in qBittorrent: nothing left to do
                elif gone or now - warm.started > MAX_AGE or (warm.kind == "sheet" and sheet_busy):
                    if warm.kind == "sheet" and sheet_busy and not gone and now - warm.started <= MAX_AGE:
                        log.info("greedy warm stopped, yielded", extra={"kind": warm.kind, "yielded_to": sheet_busy})
                    stale.append(warm)
                elif row is not None and not warm.engine:
                    if not row.get("force_start"):
                        unforced.append(warm)
                    if not warm.trickled and int(row.get("downloaded") or 0) >= cap:
                        with contextlib.suppress(QbitError):
                            await self.qbit.set_download_limit([warm.info_hash], TRICKLE)
                            warm.trickled = True
            if stale or unforced:
                async with self._lock():
                    await self._drop(stale)
                    # (under the lock: an adoption switches force start off, and a warm it took is no longer here)
                    for warm in [w for w in unforced if self._warms.get(w.account) is w]:
                        with contextlib.suppress(QbitError):
                            await _neutral(self.qbit.force_start([warm.info_hash], True))  # the add's call missed
        for account, watch in list(self._watching.items()):
            if now - watch.seen > NEXT_IDLE:
                self._watching.pop(account, None)
            elif (not watch.asked and watch.duration > 0 and watch.duration - watch.position <= NEXT_LEAD
                  and account not in self._warms and account not in self._starting and not self._others(account)):
                watch.asked = True
                key_next = ("series", watch.title_id, watch.season, watch.episode)
                self._starting[account] = token = _Token(key_next, "next")
                self._spawn(self._next(account, watch, token), _as(account))
        for account, lost in list(self._lost.items()):
            # A warm another account's lookup removed starts again once no other account's warm is there (a start
            # never removes one: two members on title sheets don't take turns removing each other's).
            watch = self._watching.get(account)
            wanted = (now - lost.seen <= SHEET_TTL if lost.kind == "sheet" else watch is not None
                      and now - watch.seen <= NEXT_IDLE and lost.key == ("series", watch.title_id, watch.season,
                                                                         watch.episode))
            if not wanted or now - lost.started > MAX_AGE or account in self._warms:
                self._lost.pop(account, None)
            elif now >= lost.retry and account not in self._starting and not self._others(account):
                self._lost.pop(account, None)
                self._starting[account] = token = _Token(lost.key, lost.kind)
                self._spawn(self._start(account, lost.key, lost.kind, lost.release or {}, token), _as(account))

    async def _next(self, account: str, watch: Watching, token: object) -> None:
        """Look up the next episode as ``account`` would (its own lookups) and warm its first copy."""
        key = ("series", watch.title_id, watch.season, watch.episode)
        try:
            title = await self.state.entertainment.detail("series", watch.title_id, account=account)
            found = await self.state.releases.find(title, watch.season, watch.episode, wait=NEXT_LOOKUP_WAIT,
                                                   account=account)
            release = eligible(found, packs=self._packs())
        except Exception as exc:  # noqa: BLE001 - only a head start
            log.info("greedy next lookup failed", extra={"error": repr(exc)[:200]})
            release = None
        if release is None or self._watching.get(account) is not watch:
            if self._starting.get(account) is token:
                self._starting.pop(account, None)
            return
        await self._start(account, key, "next", release, token)

    async def sweep(self) -> None:
        """Start-up: warms live in memory, so any tagged copy left from before a restart goes, with its files."""
        await sweep_left(self.state)

    async def pick_pending(self) -> None:
        """Fast-path file naming for season-pack pick warms waiting on metadata between ``tend`` rounds."""
        for warm in [w for w in self._warms.values() if w.engine and w.episode and w.file is None]:
            await self._pick_file(warm)

    async def run_forever(self) -> None:
        # (start-up's sweep is ``service``'s, which runs whatever the flag)
        while True:
            try:
                await self.tend()
            except QbitError as exc:
                log.debug("greedy round failed", extra={"error": repr(exc)[:200]})
            except Exception:  # a round's failure must never stop the layer
                log.exception("greedy round failed")
            next_tend = time.monotonic() + TEND
            while True:
                left = next_tend - time.monotonic()
                if left <= 0:
                    break
                if any(w.engine and w.episode and w.file is None for w in self._warms.values()):
                    await asyncio.sleep(min(PICK_POLL, left))
                    with contextlib.suppress(Exception):
                        await self.pick_pending()
                else:
                    await asyncio.sleep(left)
                    break


LISTED_WAIT = 30.0  # a warm qBittorrent hasn't listed (as tagged) this long after its add is forgotten
# Round 4: a warm adopted at least WEAK_AFTER s after it started with under WEAK_BYTES of its opening is a slow copy
# already; its press's opening reads "held" for WEAK_HOLD s from the adoption (``weak_at_press``).
WEAK_AFTER = 20.0  # (watch.DEAD_START_SECONDS: the same dwell after which a copy with nobody is called dead)
WEAK_BYTES = 1024 * 1024
WEAK_HOLD = 30.0  # (partial.HELD_SECONDS: the held rule takes over after it)
LEASE = 30.0  # day 28: s an engine warm lives without a renewal (``tend`` renews it every TEND)
NEXT_LOOKUP_WAIT = 20.0


async def service(state: Any) -> None:
    """main.py's task wherever Clearstream runs qBittorrent (``qbit_automation``), the flag on or off: the start-up
    sweep (``sweep_left``), then, with the flag on, the layer's rounds."""
    await sweep_left(state)
    if (layer := of(state)) is not None:
        await layer.run_forever()


def _as(account: str) -> contextvars.Context:
    """A context whose lookups are ``account``'s own (the local index's per-member answers, Downloads' qbit.ACCOUNT)."""
    from app.providers.catalog import ASKING
    from app.qbit import ACCOUNT

    context = contextvars.copy_context()
    context.run(ASKING.set, account)
    context.run(ACCOUNT.set, account)
    return context
