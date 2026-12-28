"""Event-driven Skip Intro evidence. Only this serial consumer may start a detector."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import os
import signal
import stat
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from starlette.types import ASGIApp, Receive, Scope, Send

from app import diskguard, ffjail, health, jobs, qbit, subtitle_warm, transcode, vod
from app.paths import safe_join

log = logging.getLogger(__name__)
WORKER = Path(__file__).resolve().parents[1] / "scripts" / "intro_worker.py"
MAX_ROWS = 50_000  # ~275 B a row without raw evidence: ~14 MB, far past a home library
MAX_FINGERPRINTS = 2_048  # raw evidence is the heavy part (<= 20,000 B each): at most ~41 MB in all
MAX_BACKOFF = 512  # in-memory back-off entries (failed reads, first faults)
MAX_PEERS = 5
VERSION = 1
SEASON_CAP = 8  # files per opened show: this episode, the next ones, then earlier ones
MAX_SEEDS = 16
IDLE_WAIT = 30.0
RETRY_FAILED = 6 * 3600.0
RETRY_STORED = 7 * 86400.0  # a file the worker could not read (stored ``FAILED``) is tried again after a week
FAULT_BURST = 3  # this many different files failing in a row is the server's fault (ffmpeg gone, OOM), not theirs
FAILED = "failed:"  # generation prefix of a stored failure: no evidence, no marker, skipped until it changes
LIBRARY_GAP = 60.0  # the library pass rests this long after each file it reads (~264 files: ~4-5 idle hours)
LIBRARY_MIN = 3  # a season needs this many episode files before matching can find anything


@dataclass(frozen=True)
class Episode:
    mid: int
    path: Path
    generation: str
    inode: tuple[int, int]
    season: str
    number: int


def _generation(path: Path, st: os.stat_result) -> str:
    # No ctime: a chown/chmod sweep over the library must not make every file new (docs/INTRO-MATCH.md, Storage).
    stamp = [VERSION, str(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]
    return hashlib.sha256(json.dumps(stamp).encode()).hexdigest()


def _episode(state: Any, row: Any) -> Episode | None:
    from app.routers.library import file_identity
    from app.watch import library_episodes

    if not row or row["kind"] != "video" or row["size"] <= 0:
        return None
    season, numbers = library_episodes(row["rel_path"])
    kind, name, year = file_identity(row)
    if kind != "series" or not season or len(numbers) != 1 or 0 in numbers:
        return None
    path = safe_join(state.settings.media_roots[row["root_index"]], row["rel_path"])
    st = path.stat()
    if (not stat.S_ISREG(st.st_mode) or health.sparse(st)
            or st.st_size != row["size"] or st.st_mtime != row["mtime"]):
        return None
    group = hashlib.sha256(json.dumps([VERSION, name.casefold(), year, season]).encode()).hexdigest()
    return Episode(row["id"], path, _generation(path, st), (st.st_dev, st.st_ino), group, next(iter(numbers)))


def marker(state: Any, mid: int) -> dict[str, float] | None:
    """Read only. No probing, enqueue, stale path cache, or playback side effects."""
    try:
        with state.db.connect() as conn:
            row = conn.execute(
                "SELECT m.*, i.generation, i.start, i.end FROM media m JOIN media_intro i ON m.id=i.media_id "
                "WHERE m.id=? AND i.start IS NOT NULL", (mid,)).fetchone()
        if row and 0 <= row["start"] < row["end"] <= 600:
            episode = _episode(state, row)
            if episode and episode.generation == row["generation"]:
                return {"start": row["start"], "end": row["end"]}
    except Exception as exc:  # noqa: BLE001 - inaccessible drive, stale row, or unavailable cache
        log.debug("intro unavailable: %s", type(exc).__name__)
    return None


def _candidate(state: Any, mid: int) -> tuple[Any, Episode] | None:
    with state.db.connect() as conn:
        row = conn.execute("SELECT m.*, i.generation, i.created_at AS intro_at FROM media m "
                           "LEFT JOIN media_intro i ON m.id=i.media_id WHERE m.id=?", (mid,)).fetchone()
    episode = _episode(state, row)
    if not episode or row["generation"] == episode.generation:
        return None
    if row["generation"] == FAILED + episode.generation and time.time() - row["intro_at"] < RETRY_STORED:
        return None  # the worker failed on this very file lately: not again on every restart
    return dict(row), episode


def _unchanged(state: Any, episode: Episode) -> bool:
    """True when the file a failed read was about is still there, still the same file, and its drive still reads
    (a small read near its end; raises OSError when the drive dropped or errors)."""
    found = _candidate(state, episode.mid)
    if not found or found[1].generation != episode.generation:
        return False
    with _pin(episode) as source:
        os.pread(source.fileno(), 4096, max(0, os.fstat(source.fileno()).st_size - 4096))
    return True


def _room(state: Any) -> bool:
    """The library pass reads a new file only while the cache keeps one opened season of headroom, so it never
    makes the ``MAX_ROWS`` cap delete a row (and never pushes out a watched season's answers). Failed rows past
    their week are dropped first, so old failures never hold the pass up."""
    with state.db.connect() as conn:
        conn.execute("DELETE FROM media_intro WHERE substr(generation,1,?)=? AND created_at<?",
                     (len(FAILED), FAILED, time.time() - RETRY_STORED))
        return conn.execute("SELECT COUNT(*) FROM media_intro").fetchone()[0] < MAX_ROWS - SEASON_CAP


def _cap(conn: Any) -> None:
    """Rows for files the index dropped go with them (``ON DELETE CASCADE``); this only bounds a huge library.
    Past ``MAX_FINGERPRINTS``, the oldest raw evidence ages out like a season's sixth: its answers stay."""
    conn.execute("DELETE FROM media_intro WHERE media_id IN (SELECT media_id FROM media_intro "
                 "ORDER BY created_at DESC LIMIT -1 OFFSET ?)", (MAX_ROWS,))
    conn.execute("UPDATE media_intro SET fingerprint=NULL WHERE media_id IN (SELECT media_id FROM media_intro "
                 "WHERE length(fingerprint) > 0 ORDER BY created_at DESC LIMIT -1 OFFSET ?)", (MAX_FINGERPRINTS,))


def _failed(state: Any, episode: Episode) -> None:
    """Remembers across restarts that the worker failed on this file (timeout, crash), until it changes."""
    with state.db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT OR REPLACE INTO media_intro (media_id,generation,season,fingerprint,created_at) "
                     "VALUES(?,?,?,?,?)", (episode.mid, FAILED + episode.generation, episode.season, b"",
                                           time.time()))
        _cap(conn)
        conn.execute("COMMIT")


def _peers(state: Any, episode: Episode) -> dict[Episode, list[Any]]:
    with state.db.connect() as conn:
        rows = conn.execute(
            "SELECT m.*, i.generation, i.chapter_start, i.chapter_end, i.fingerprint "
            "FROM media_intro i JOIN media m ON m.id=i.media_id WHERE i.season=? AND i.media_id!=? "
            "AND length(i.fingerprint) > 0 ORDER BY i.created_at DESC LIMIT ?",
            (episode.season, episode.mid, MAX_PEERS)).fetchall()
    peers: dict[Episode, list[Any]] = {}
    seen = {episode.inode}
    numbers = {episode.number}
    for r in rows:
        try:
            other = _episode(state, r)
        except OSError:
            continue
        if (not other or other.generation != r["generation"] or other.inode in seen
                or other.number in numbers or other.season != episode.season):
            continue
        seen.add(other.inode)
        numbers.add(other.number)
        peers[other] = [r["chapter_start"], r["chapter_end"], base64.b64encode(r["fingerprint"]).decode()]
    return peers


def _store(state: Any, episode: Episode, peers: dict[Episode, list[Any]], entry: Any, markers: Any) -> list[int]:
    """Returns the season's files to analyze again: when its group first forms, the episodes that went unmatched
    earlier and whose raw fingerprints have aged out (they could not be re-marked from evidence). A worker abstention
    (``entry`` None: no usable opening audio) stores an empty fingerprint, so it is never picked again."""
    # No disk reads under a write lock. A replacement after this check also fails the independent API check.
    for item in (episode, *peers):
        if _generation(item.path, item.path.stat()) != item.generation:
            return []
    again: list[int] = []
    start, end, raw = (entry[0], entry[1], base64.b64decode(entry[2], validate=True)) if entry else (None, None, b"")
    with state.db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        formed = not conn.execute("SELECT 1 FROM media_intro WHERE season=? AND start IS NOT NULL LIMIT 1",
                                  (episode.season,)).fetchone()
        conn.execute("INSERT OR REPLACE INTO media_intro "
                     "(media_id,generation,season,chapter_start,chapter_end,fingerprint,created_at) "
                     "VALUES(?,?,?,?,?,?,?)", (episode.mid, episode.generation, episode.season,
                                               start, end, raw, time.time()))
        if entry:
            for item in (episode, *peers):
                key = "new" if item is episode else str(item.mid)
                if item is not episode and key not in markers:
                    continue  # a newer match without this peer doesn't undo its earlier answer
                conn.execute("UPDATE media_intro SET start=?, end=? WHERE media_id=? AND generation=?",
                             (*markers.get(key, [None, None]), item.mid, item.generation))
            # Older answers remain usable. Only the next match needs raw evidence.
            conn.execute("UPDATE media_intro SET fingerprint=NULL WHERE media_id IN "
                         "(SELECT media_id FROM media_intro WHERE season=? AND length(fingerprint) > 0 "
                         "ORDER BY created_at DESC LIMIT -1 OFFSET ?)", (episode.season, MAX_PEERS))
            if formed and any(value and value[0] is not None for value in markers.values()):
                # Once per season, after the aging above: an empty generation makes the next look a fresh analysis.
                again = [r[0] for r in conn.execute(
                    "SELECT media_id FROM media_intro WHERE season=? AND start IS NULL AND fingerprint IS NULL "
                    "ORDER BY created_at DESC LIMIT ?", (episode.season, SEASON_CAP))]
                conn.executemany("UPDATE media_intro SET generation='' WHERE media_id=?", [(m,) for m in again])
        _cap(conn)
        conn.execute("COMMIT")
    return again


def _pin(item: Episode) -> BinaryIO:
    fd = os.open(item.path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    if _generation(item.path, os.fstat(fd)) != item.generation:
        os.close(fd)
        raise OSError
    return os.fdopen(fd, "rb")


def _worker_env() -> dict[str, str]:
    """The worker gets what Python, ffmpeg and the ffmpeg jail read, never the app's keys (docs/INTRO-MATCH.md)."""
    env = ffjail.scrubbed_env(dict(os.environ))
    jail = (ffjail.READ_ENV, ffjail.WRITE_ENV, ffjail.SWITCH_ENV)
    env.update({key: os.environ[key] for key in jail if key in os.environ})
    env.setdefault("LANG", "C.UTF-8")
    return env


READ_TIMEOUT = 35.0  # one file's read; past it the file counts as its own failure
CRASHES = frozenset({signal.SIGSEGV, signal.SIGABRT, signal.SIGBUS, signal.SIGFPE, signal.SIGILL})


async def _run(episode: Episode, peers: dict[Episode, list[Any]], stop: asyncio.Event) -> tuple[Any, bool]:
    """(answer or None, whether a failure was the worker's own: our ``READ_TIMEOUT``, an error exit or a crash).
    A stop, or a kill nobody here sent (shutdown, OOM killer, a person), is never the file's fault."""
    data = json.dumps({str(item.mid): value for item, value in peers.items()}).encode()
    with await jobs.run(_pin, episode) as source:
        if stop.is_set():
            return None, False
        proc = await asyncio.create_subprocess_exec(
            *health._low_priority(), sys.executable, "-B", str(WORKER), str(source.fileno()),
            pass_fds=(source.fileno(),), start_new_session=True, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=_worker_env())
    work = asyncio.create_task(proc.communicate(data))
    wake = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait((wake, work), timeout=READ_TIMEOUT, return_when=asyncio.FIRST_COMPLETED)
        if stop.is_set():
            return None, False
        if not work.done():
            return None, True  # our timeout: this file is too slow to read
        if proc.returncode == 0:
            return json.loads(work.result()[0]), False
        return None, proc.returncode > 0 or -proc.returncode in CRASHES
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
        wake.cancel()
        await asyncio.gather(work, wake, return_exceptions=True)


def _busy(state: Any) -> bool:
    return (subtitle_warm._busy(state) or diskguard.service(state).cant_tell or subtitle_warm._pressure()
            or health.busy(state) is not None)


def _plan(state: Any, mid: int) -> list[int]:
    """The season a person just opened, in the order they'll want it: this episode, the ones after, then before.

    Only library files of the same show (``display.series_groups``) and season, one file per episode number."""
    from app.display import normalize, series_groups
    from app.routers.library import file_identity
    from app.watch import library_episodes

    with state.db.connect() as conn:
        row = conn.execute("SELECT * FROM media WHERE id=?", (mid,)).fetchone()
    if not row or row["kind"] != "video":
        return []
    season, numbers = library_episodes(row["rel_path"])
    kind, name, year = file_identity(row)
    if kind != "series" or not season or len(numbers) != 1 or 0 in numbers:
        return []
    own = next(iter(numbers))
    files: dict[int, int] = {own: mid}
    for other in series_groups(state.db).get((normalize(name), year), ("", []))[1]:
        other_season, other_numbers = library_episodes(other["rel_path"])
        if other_season == season and len(other_numbers) == 1 and 0 not in other_numbers:
            files.setdefault(next(iter(other_numbers)), int(other["id"]))
    return _order(files, own)


def _order(files: dict[int, int], own: int) -> list[int]:
    """Episode ``own``, the ones after it, then the ones before it, newest first: at most ``SEASON_CAP`` ids."""
    after = sorted(n for n in files if n > own)
    before = sorted((n for n in files if n < own), reverse=True)
    return [files[n] for n in [own, *after, *before]][:SEASON_CAP]


def _library(state: Any) -> list[list[int]]:
    """The library pass: one plan per season of the downloads root with at least ``LIBRARY_MIN`` episode files.

    Library rows only, never a disk walk, grouped once per listing. Seasons someone watched (any account's
    ``user_playback``, or legacy ``playback``) come first, most recent first, each from its latest watched episode,
    then the ones after it, then before. The rest follow, newest file first, each from its first episode."""
    from app.display import series_groups
    from app.watch import library_episodes

    with state.db.connect() as conn:
        watched = {r[0]: r[1] for r in conn.execute(
            "SELECT media_id, MAX(t) FROM (SELECT media_id, updated_at AS t FROM user_playback "
            "UNION ALL SELECT media_id, updated_at FROM playback) GROUP BY media_id")}
    seasons = []
    for _name, rows in series_groups(state.db).values():
        files: dict[str, dict[int, Any]] = {}
        for row in rows:
            season, numbers = library_episodes(row["rel_path"])
            if row["root_index"] == 0 and season and len(numbers) == 1 and 0 not in numbers:
                files.setdefault(season, {}).setdefault(next(iter(numbers)), row)
        for episodes in files.values():
            if len(episodes) < LIBRARY_MIN:
                continue
            last = max(episodes, key=lambda n: watched.get(episodes[n]["id"], 0))
            seen = watched.get(episodes[last]["id"], 0)
            plan = _order({n: int(r["id"]) for n, r in episodes.items()}, last if seen else min(episodes))
            seasons.append((seen, max(r["mtime"] for r in episodes.values()), plan))
    return [plan for *_, plan in sorted(seasons, reverse=True)]


async def analyze(state: Any, mid: int, stop: asyncio.Event, again: list[int] | None = None,
                  strikes: dict[int, str] | None = None) -> str:
    """"done" (answered, cached, or nothing to learn), "yield" (gave way: run again later), "fault" (the worker
    failed on this very file) or "failed" (anything else went wrong).

    ``again`` receives the season's files to analyze again (``_store``). ``strikes`` holds the generation of each
    file whose first fault the caller remembers: a second fault on the same generation stores the week-long
    failed row; ``None`` stores and remembers nothing."""
    if await jobs.run(_busy, state):
        return "yield"
    candidate = await jobs.run(_candidate, state, mid)
    if not candidate:
        return "done"
    if stop.is_set():
        return "yield"
    row, episode = candidate
    if not await asyncio.wait_for(subtitle_warm._complete(state, row), 5):
        return "done"  # still downloading: the next open of the show asks again
    peers = await jobs.run(_peers, state, episode)
    if stop.is_set() or await jobs.run(_busy, state):
        return "yield"
    # Shutdown can arrive between fork and receipt of the process handle. Let _run finish
    # that handoff and reap the group via the same stop signal as a Play.
    job = asyncio.create_task(_run(episode, peers, stop))
    try:
        result, own = await asyncio.shield(job)
    except asyncio.CancelledError:
        stop.set()
        await asyncio.gather(job, return_exceptions=True)
        raise
    if stop.is_set() or await jobs.run(_busy, state):
        return "yield"
    if not result:
        # The week-long marker is only for the file's own failure, twice: a stop, an outside kill, a drive that
        # went away or errors (``_unchanged`` raises) or a file that changed under the read cost only the
        # in-memory back-off, and so does a first fault (a drive spinning up, a one-off).
        if not own or not await jobs.run(_unchanged, state, episode):
            return "failed"
        if strikes is not None:
            if strikes.pop(mid, None) == episode.generation:
                await jobs.run(_failed, state, episode)
            else:
                while len(strikes) >= MAX_BACKOFF:
                    strikes.pop(next(iter(strikes)))
                strikes[mid] = episode.generation
        return "fault"
    redo = await jobs.run(_store, state, episode, peers, *result)
    if again is not None:
        again.extend(redo)
    return "done"


class Service:
    """One serial consumer. ``pending``: shows people opened (newest last), each worked through as its season.
    ``library``: the slow library pass (``_library``: one plan per season), listed once per start, worked only
    while nothing is pending.

    Work runs only while nobody watches (``_busy``) and gives way at once to a Play, seek or HLS start. A show
    whose work gave way stays pending and continues at the next quiet moment. The library pass reads one file,
    then rests ``LIBRARY_GAP`` and gives way to any opened show. After a restart it is listed again and walks past
    answered files (the generation cache), so it resumes and never reads a finished file twice. It stops for good
    (until the next start) once the cache is near its cap (``_room``), so it never pushes out an answer."""

    def __init__(self, state: Any) -> None:
        self.state = state
        self.pending: dict[int, None] = {}
        self.failed: dict[int, float] = {}  # media id -> monotonic time it may be tried again
        self.strikes: dict[int, str] = {}  # media id -> generation the worker failed on once (``analyze``)
        self.faults = 0  # different files the worker failed on in a row; at ``FAULT_BURST`` nothing is stored
        self.wake = asyncio.Event()
        self.stop: asyncio.Event | None = None
        self.library: list[list[int]] | None = None  # None: not listed yet; []: finished, off, full or unlisted

    def offer(self, mid: int) -> None:
        self.pending.pop(mid, None)
        self.pending[mid] = None
        while len(self.pending) > MAX_SEEDS:
            self.pending.pop(next(iter(self.pending)))
        self.wake.set()

    def foreground(self) -> None:
        if self.stop:
            self.stop.set()

    def _fail(self, mid: int) -> None:
        if len(self.failed) >= MAX_BACKOFF:
            self.failed.pop(next(iter(self.failed)))
        self.failed[mid] = time.monotonic() + RETRY_FAILED

    async def _rest(self, gap: float) -> None:
        self.wake.clear()
        if not self.pending:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.wake.wait(), gap)

    async def _season(self, mid: int, gap: float = 0.0, season: list[int] | None = None) -> bool:
        """True when the whole season is answered, False when it gave way. ``gap``: the library pass (``season``: its
        plan from ``_library``), which passes answered files by, rests after each file it reads and gives way to a
        show someone opened. If every file of a library season errors (the drive went away), the season is kept, at
        the back of the pass, for a later quiet moment instead of counting as done."""
        plan = list(season) if season is not None else await jobs.run(_plan, self.state, mid)
        again: list[int] = []
        broken: list[int] = []
        reached = False
        while plan:
            item = plan.pop(0)
            if time.monotonic() < self.failed.get(item, 0):
                continue
            if gap:
                try:
                    found = await jobs.run(_candidate, self.state, item)
                except OSError:
                    broken.append(item)  # no verdict yet, and no rest
                    continue
                except ValueError:
                    self._fail(item)  # an unsafe path: this file backs off alone
                    continue
                reached = True
                if not found:
                    continue  # answered already: the pass resumes past it without reading it again
                if not await jobs.run(_room, self.state):
                    log.info("intro library pass stopped: the cache is near its cap")
                    self.library = []
                    return True
            with health.watch_play() as event:
                self.stop = event
                try:
                    strikes = self.strikes if self.faults < FAULT_BURST else None
                    outcome = await analyze(self.state, item, event, again, strikes)
                except FileNotFoundError:
                    outcome = "done"  # gone: the library scan drops its row, the rest of the season still runs
                except qbit.QbitError:
                    outcome = "yield"  # qBittorrent down: no verdict on any file; keep the season for later
                except (OSError, ValueError, asyncio.TimeoutError):
                    outcome = "failed"  # this file backs off alone, the rest of the season still runs
                finally:
                    self.stop = None
            plan.extend(m for m in again if m not in plan)
            again.clear()
            if outcome == "yield":
                return False
            if outcome == "done":
                self.faults = 0
            elif outcome == "fault":
                self.faults += 1
                if self.faults == FAULT_BURST:
                    log.warning("intro worker failed on %d files in a row; storing no failures", FAULT_BURST)
            if outcome in {"failed", "fault"}:
                self._fail(item)
            if gap:
                await self._rest(gap)
                if self.pending:
                    return False
        if broken and not reached:
            if self.library and self.library[0] is season:
                self.library.append(self.library.pop(0))
            return False
        for item in broken:
            self._fail(item)
        return True

    async def _list(self) -> None:
        self.library = []
        if self.state.settings.skip_intro_library:
            try:
                self.library = await jobs.run(_library, self.state)
            except Exception as exc:  # noqa: BLE001 - opened shows still work; never log a file
                log.debug("intro library unlisted: %s", type(exc).__name__)

    async def run(self) -> None:
        while True:
            if not self.pending and self.library == []:
                self.wake.clear()
                await self.wake.wait()
            await asyncio.sleep(2)  # let the warm and a following Play go first
            if not self.pending and self.library == []:
                continue
            if await jobs.run(_busy, self.state):
                await asyncio.sleep(IDLE_WAIT)
                continue
            if self.library is None:
                await self._list()
                continue
            opened = bool(self.pending)
            season = None if opened else self.library[0]
            mid = next(reversed(self.pending)) if season is None else season[0]
            try:
                finished = await self._season(mid, 0.0 if opened else LIBRARY_GAP, season)
            except Exception as exc:  # noqa: BLE001 - retry on another offer, never log a file
                log.debug("intro deferred: %s", type(exc).__name__)
                finished = True
            if finished:
                if opened:
                    self.pending.pop(mid, None)
                elif self.library and self.library[0] is season:
                    self.library.pop(0)
            elif opened or not self.pending:
                await asyncio.sleep(IDLE_WAIT)


class YieldOnSeek:
    """A parked native session can resume with a single fragment, without another Play or HLS start."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"].startswith("/api/media/hls/"):
            session = scope["path"].split("/", 5)[4]
            worker = health.service(scope["app"].state.cs).intros
            if worker and worker.stop and (vod.get(session) or vod.parked(session) or session in transcode._hls):
                worker.foreground()
        await self.app(scope, receive, send)
