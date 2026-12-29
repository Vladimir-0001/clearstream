"""Best-effort captions for an exact next episode. No player waits on this work.

Only the file inventory is shared. Resolve the actual pick anew on each status
read and require the same disk generation and positive timing evidence.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app import (
    diskguard,
    health,
    jobs,
    language,
    ratings,
    readyahead,
    subfinder,
    subsync,
    subtitles,
    titlepick,
    transcode,
    vod,
)
from app.paths import safe_join

log = logging.getLogger(__name__)
MAX_PENDING = 8
MAX_CACHED = 128
RETRY = 30.0
TTL = 1800.0
STATUS_LIMIT = .05
READY_RETRY = 1800.0  # day 45: seconds before a next episode that had its look (``find_ready``) gets another
READY_LOOKS = 10  # day 45: looks while a picture starts before ``find_ready`` leaves it to the next sighting
READY_WAIT = 30.0


@dataclass
class Inventory:
    path: Path
    stamp: subsync.Identity
    streams: list[dict[str, Any]]
    audio: list[dict[str, Any]]
    tracks: list[dict[str, Any]]
    full: set[str]
    expires: float
    directories: tuple[Any, ...]


@dataclass
class Queue:
    pending: dict[int, asyncio.Task[None]] = field(default_factory=dict)
    cache: dict[int, Inventory] = field(default_factory=dict)
    interrupt: asyncio.Event | None = None
    retry: dict[int, float] = field(default_factory=dict)
    slot: asyncio.Lock = field(default_factory=asyncio.Lock)
    quiet_until: float = 0
    ready: dict[tuple[int, str], asyncio.Task[list[str]]] = field(default_factory=dict)
    ready_retry: dict[tuple[int, str], float] = field(default_factory=dict)


def queue(state: Any) -> Queue:
    found: Queue | None = getattr(state, "_subtitle_warm", None)
    if found is None:
        found = state._subtitle_warm = Queue()
    return found


def _edges(state: Any, username: str) -> dict[tuple[str, int], tuple[int, float]]:
    """Only catalog-confirmed edges, never a choice. Independent expiry and capacity per account."""
    from app.routers.playback import bound_generation

    generation = bound_generation(username)
    if generation is None:
        return {}
    now = time.monotonic()
    if not hasattr(state, "_caption_edges"):
        state._caption_edges = {}
    store = state._caption_edges
    for key in [k for k, (_, until) in store.items() if until <= now]:
        del store[key]
    edges: dict[tuple[str, int], tuple[int, float]] = store.get((username, generation), ({}, 0))[0]
    store[username, generation] = edges, now + TTL
    return edges


def foreground(state: Any) -> None:
    """Fast path for Play and seek, including the gap before a session exists."""
    q = queue(state)
    q.quiet_until = time.monotonic() + 5
    if intros := health.service(state).intros:
        intros.foreground()
    if q.interrupt:
        q.interrupt.set()


def _busy(state: Any) -> bool:
    return (time.monotonic() < queue(state).quiet_until or state.indexer.running or diskguard.service(state).low
            or readyahead.service(state)._playback_active() or vod.starting(""))


def _pressure() -> bool:
    spare = transcode.cpu_spare()
    return spare is not None and spare < 1


def _directories(path: Path) -> tuple[Any, ...]:
    folder = subfinder.folder(path)
    return (subsync.identity(path.parent), subsync.identity(folder) if folder and folder.exists() else None)


def _current(inv: Inventory, row: Any, roots: Any) -> bool:
    path = inv.path
    st = path.stat()
    return (time.monotonic() < inv.expires and safe_join(roots[row["root_index"]], row["rel_path"]) == path
            and (st.st_dev, st.st_ino, st.st_ctime_ns) == inv.stamp and row["size"] == st.st_size
            and row["mtime"] == st.st_mtime and _directories(path) == inv.directories)


def _list(state: Any, mid: int, path: Path, row: Any, stamp: subsync.Identity,
          streams: list[dict[str, Any]]) -> Inventory:
    roots = state.settings.media_roots
    dirs = _directories(path)
    audio = [dict(s.get("tags") or {}, default=bool((s.get("disposition") or {}).get("default")))
             for s in streams if s.get("codec_type") == "audio"]
    full = {t["id"] for t in subtitles._embedded_tracks(streams)[0] if not t["_partial"]}
    # The actual menu, including sidecar order, exclusions and preferred replacements.
    st = path.stat()
    if (st.st_dev, st.st_ino, st.st_ctime_ns) != stamp:
        raise subsync.Changed("episode replaced")
    tracks = subtitles.menu(path, st, streams, (row["size"], row["mtime"]), roots[row["root_index"]],
                            state.db, mid, subfinder.fetched(path))
    inv = Inventory(path, stamp, streams, audio, tracks, full, time.monotonic() + TTL, dirs)
    if not _current(inv, row, roots):
        raise subsync.Changed("episode replaced")
    return inv


def _audio(audio: list[dict[str, Any]], saved: str | None, lang: str) -> str:
    if not audio:
        return ""
    pick = json.loads(saved) if saved else {}
    wanted = language.of(pick.get("language"))
    same = [a for a in audio if language.of(a.get("language"), a.get("title")) == wanted]
    if pick and (wanted or pick.get("title")):
        for a in same:
            if (a.get("title") or "").strip().lower() == (pick.get("title") or "").strip().lower():
                return wanted
        if wanted and not pick.get("commentary") and any(
                not language._COMMENTARY.search(a.get("title") or "") for a in same):
            return wanted
    a = audio[language.pick_audio(audio, lang)]
    return language.of(a.get("language"), a.get("title"))


def _pick(inv: Inventory, lang: str, audio: str | None, choice: Any, exact: bool) -> tuple[str | None, Any]:
    """None means no captions needed. An unknown language or missing track never means Off."""
    tracks = [t for t in inv.tracks if not t.get("unavailable") and not t.get("action")]
    by_id = {t["id"]: t for t in tracks}
    if choice is None:
        heard = _audio(inv.audio, audio, lang)
        if not heard:
            return "", None
        track = by_id.get(language.pick_subtitle(tracks, heard, lang))
        if heard == lang and not track:
            return None, None
        forced = heard == lang
    else:
        lang = language.of(choice.get("language"))
        forced = bool(choice.get("forced"))
        track = by_id.get(choice.get("id")) if exact else None
        if not track:
            track = next((t for t in tracks if t["language"] == lang and bool(t["forced"]) == forced), None)
    if track and track.get("prefer"):
        track = by_id.get(track["prefer"])
    if (not lang or not track or track["language"] != lang or bool(track["forced"]) != forced
            or (exact and choice and choice.get("shift") and track["id"] == choice.get("id"))):
        return lang, None
    return lang, track


def _choice(conn: Any, username: str, mid: int, previous: int | None, hint: str | None) -> tuple[Any, bool, Any]:
    from app.routers.playback import _subtitle_kept

    def saved(key: int) -> Any:
        return conn.execute("SELECT subtitle, audio FROM user_tracks WHERE username=? AND media_id=?",
                            (username, key)).fetchone()

    row = saved(mid)
    audio = row["audio"] if row else None
    if row and row["subtitle"]:
        return _subtitle_kept(row["subtitle"]), True, audio
    if hint:
        return "off" if hint == "off" else {"language": hint}, False, audio
    prior = saved(previous) if previous else None
    return (_subtitle_kept(prior["subtitle"]) if prior else None, False, audio or (prior["audio"] if prior else None))


def _confirmed(state: Any, mid: int, inv: Inventory, track: Any) -> bool:
    if not track:
        return False
    if track["id"] in inv.full:
        return True
    if "timing_unverified" not in track:
        return False
    folder = subfinder.folder(inv.path)
    return bool(folder and subfinder.plain(folder) and
                subtitles._confirmed(folder / (track["language"] + ".srt"), inv.path.stat(), state.db, mid))


def _read(state: Any, username: str, ids: dict[int, int | None], hint: str | None) -> dict[int, dict[str, Any]]:
    from app.routers.playback import account_is, bound_generation

    result: dict[int, dict[str, Any]] = {}
    with state.db.connect() as conn:
        conn.execute("PRAGMA busy_timeout=10")
        own = conn.execute("SELECT language FROM user_language WHERE username=?", (username,)).fetchone()
        lang = (own and own[0]) or state.settings.household_language
        for mid, previous in ids.items():
            choice, exact, audio = _choice(conn, username, mid, previous, hint)
            if choice == "off":
                result[mid] = {"subtitle_ready": None}
                continue
            inv = queue(state).cache.get(mid)
            if not inv:
                continue
            row = conn.execute("SELECT * FROM media WHERE id=?", (mid,)).fetchone()
            if not row or not _current(inv, row, state.settings.media_roots):
                continue
            code, track = _pick(inv, lang, audio, choice, exact)
            if code is None:
                result[mid] = {"subtitle_ready": None}
            elif _confirmed(state, mid, inv, track) and subsync.identity(inv.path) == inv.stamp:
                result[mid] = {"subtitle_ready": True, "subtitle_language": code}
        if not account_is(conn, state, username, bound_generation(username)):
            return {}
    return result


async def status(state: Any, username: str, ids: dict[int, int | None], hint: str | None = None) -> dict[int, Any]:
    """A bounded metadata lookup only. Never wait on the queue, subprocess, network or fit."""
    try:
        return await asyncio.wait_for(jobs.run(_read, state, username, ids, hint), STATUS_LIMIT)
    except Exception:  # noqa: BLE001 - a busy drive or stale row costs only the indicator
        return {}


async def _probe(path: Path) -> list[dict[str, Any]]:
    """Independent low-priority header read. Never take a foreground probe slot."""
    proc = await asyncio.create_subprocess_exec(
        *health._low_priority(), "ffprobe", "-v", "error", "-protocol_whitelist", "file",
        "-show_entries", "stream=codec_type,codec_name:stream_tags=language,title:stream_disposition",
        "-print_format", "json", "--", str(path),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 8)
        if proc.returncode:
            raise ValueError("probe failed")
        streams: list[dict[str, Any]] = json.loads(out)["streams"]
        return streams
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.communicate()


async def _complete(state: Any, row: Any, verified: tuple[int, str, int, float] | None = None) -> bool:
    from app.routers.media import _caption_stamp
    from app.routers.torrents import deleting_snapshot, is_deleting
    from app.watch import finished_files, unfinished_local

    if verified is not None:
        # Only this offer can reuse the request's unambiguous, finished sighting.
        # _file has rechecked the row and on-disk file for this account generation.
        return _caption_stamp(row) == verified and not is_deleting(row, deleting_snapshot(state))
    if row["root_index"] != 0:
        return True
    torrents = await asyncio.wait_for(state.qbit.torrents(), 3)
    uncertain: set[str] = set()
    done = await finished_files(state, torrents, {row["rel_path"]}, uncertain) if torrents else set()
    return (not uncertain and not is_deleting(row, deleting_snapshot(state))
            and not unfinished_local(row, torrents, state.settings.qbit_save_path, done))


def _file(state: Any, mid: int, username: str, previous: int | None, hint: str | None) -> Any:
    from app.routers.playback import account_is, bound_generation
    from app.watch import library_episodes

    with state.db.connect() as conn:
        choice, exact, audio = _choice(conn, username, mid, previous, hint)
        row = conn.execute("SELECT * FROM media WHERE id=? AND kind='video'", (mid,)).fetchone()
        if choice == "off" or not row or not account_is(conn, state, username, bound_generation(username)):
            return None
    if len(library_episodes(row["rel_path"])[1]) > 1:
        return None
    path = safe_join(state.settings.media_roots[row["root_index"]], row["rel_path"])
    st = path.stat()
    if health.sparse(st) or st.st_size != row["size"] or st.st_mtime != row["mtime"]:
        return None
    lang = language.account(state.db, username, state.settings.household_language)
    return path, dict(row), (st.st_dev, st.st_ino, st.st_ctime_ns), (lang, audio, choice, exact)


async def _warm(state: Any, mid: int, username: str, previous: int | None, hint: str | None,
                interrupted: asyncio.Event, verified: tuple[int, str, int, float] | None) -> None:
    from app.routers import media

    q = queue(state)
    if _busy(state) or await jobs.run(_pressure):
        return
    found = await jobs.run(_file, state, mid, username, previous, hint)
    if not found:
        q.retry.pop(mid, None)
        return
    path, row, stamp, preference = found
    if not await _complete(state, row, verified) or _busy(state):
        return
    inv = q.cache.get(mid)
    if not inv or not await jobs.run(_current, inv, row, state.settings.media_roots):
        streams = await _probe(path)
        if not streams or _busy(state) or interrupted.is_set():
            return
        inv = await jobs.run(_list, state, mid, path, row, stamp, streams)
        if len(q.cache) >= MAX_CACHED:
            q.cache.pop(next(iter(q.cache)))
        q.cache[mid] = inv
    code, track = _pick(inv, *preference)
    if not track or "timing_unverified" not in track or await jobs.run(_confirmed, state, mid, inv, track):
        return
    folder = subfinder.folder(path)
    if not folder:
        return
    srt = folder / f"{code}.srt"
    monitor = health.service(state)

    def stop() -> bool:
        try:
            if interrupted.is_set() or _busy(state) or _pressure() or health.busy(state) is not None:
                return True
            latest = _file(state, mid, username, previous, hint)
            return not latest or latest[2:] != (stamp, preference)
        except Exception:  # noqa: BLE001 - a stop callback must not abandon a running decoder
            return True

    warm_fit = monitor.warm_fit
    if warm_fit is None or await jobs.run(stop) or monitor.current is not None or monitor.fit_lock.locked():
        return
    identity = await jobs.run(subsync.identity, srt)
    retry = monitor._fit_retry.get(srt)
    if retry and retry[1] == identity and retry[0] > time.monotonic():
        return
    try:
        async with monitor.fit_lock:
            # Cancelling the await never stops the fit thread. Keep the slot until
            # the decoder observes stop() and the publication guard has returned.
            fit = asyncio.create_task(jobs.fit(warm_fit, mid, srt, identity, stop))
            try:
                changed = await asyncio.shield(fit)
            except asyncio.CancelledError:
                interrupted.set()
                await asyncio.gather(fit, return_exceptions=True)
                raise
    except (subsync.Deferred, subsync.Changed):
        return
    except Exception as exc:
        monitor._fit_retry[srt] = (time.monotonic() + health.RETRY_FAILED,
                                   exc.installed if isinstance(exc, subsync.RecordError) else identity)
        raise
    if changed is not None:
        media._subtitle_tracks.clear()
        if changed:
            q.cache[mid] = await jobs.run(_list, state, mid, path, row, stamp, inv.streams)


def offer(state: Any, mid: int, username: str, previous: int | None = None,
          hint: str | None = None, title_id: str | None = None, *,
          verified: tuple[int, str, int, float] | None = None) -> None:
    """A bounded, deduplicated offer. Repeated reads cannot queue more checks behind a slow file."""
    q = queue(state)
    if title_id and previous:
        edges = _edges(state, username)
        if len(edges) >= MAX_CACHED and (title_id, mid) not in edges:
            edges.pop(next(iter(edges)))
        edges[title_id, mid] = previous, time.monotonic() + TTL
    if mid in q.pending or len(q.pending) >= MAX_PENDING or time.monotonic() < q.retry.get(mid, 0):
        return

    async def run() -> None:
        try:
            if not await jobs.run(ratings.allowed, state, username, title_id):
                return
            if intros := health.service(state).intros:
                intros.offer(mid)
            if _busy(state):
                await asyncio.sleep(max(6, q.quiet_until - time.monotonic()))
            async with q.slot:
                if len(q.retry) >= MAX_CACHED:
                    q.retry.pop(next(iter(q.retry)))
                q.retry[mid] = time.monotonic() + RETRY
                with health.watch_play() as event:
                    q.interrupt = event
                    work = asyncio.create_task(_warm(state, mid, username, previous, hint, event, verified))
                    wake = asyncio.create_task(event.wait())
                    try:
                        await asyncio.wait((work, wake), return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        q.interrupt = None
                        event.set()
                        wake.cancel()
                        if not work.done():
                            work.cancel()
                        await asyncio.gather(wake, work, return_exceptions=True)
                    if not work.cancelled():
                        work.result()
        except Exception as exc:  # noqa: BLE001 - never fail or delay a viewer
            log.debug("caption warm deferred", extra={"media_id": mid, "reason": type(exc).__name__})

    from app.routers import media

    def settled(task: asyncio.Task[None]) -> None:
        q.pending.pop(mid, None)
        media._caption_tasks.discard(task)

    task = q.pending[mid] = asyncio.create_task(run())
    media._caption_tasks.add(task)
    task.add_done_callback(settled)


async def availability(state: Any, username: str, files: dict[int, dict[str, Any]],
                       title_id: str, uncertain: set[str]) -> dict[int, Any]:
    """Bound the metadata read to known complete files, preferring those already inspected."""
    q = queue(state)
    ids: dict[int, int | None] = {}
    edges = _edges(state, username)
    for mid in sorted(files, key=lambda mid: mid not in q.cache)[:MAX_CACHED]:
        if files[mid]["media"]["rel_path"] in uncertain:
            continue
        prior = edges.get((title_id, mid))
        ids[mid] = prior[0] if prior and prior[0] in files and prior[1] > time.monotonic() else None
    return await status(state, username, ids) if ids else {}


async def find_ahead(state: Any, media_id: int, username: str, generation: int, code: str) -> list[str]:
    """Day 38. A bounded look for the exact successor. Never search a partial file or spend a press's reserve."""
    from app import display
    from app.routers import media
    from app.routers.library import cached_titles
    from app.routers.playback import account_is

    db = state.db
    try:
        path, row = await jobs.run(media._resolve, state, media_id)
        source = await jobs.run(subsync.identity, path)
        named = await display.describe(state, dict(row), await jobs.run(cached_titles, state))
        if named.get("kind") != "series" or not named.get("season") or not named.get("episode"):
            return []
        title = await media._catalog_title(state, named)
        season, last = named["season"], named["episode"]
        target, _ = media.next_regular(title, (season, last), [(season, last + 1)])
        if target is None:
            return []

        prior = media_id if (title and title.id == named.get("title_id") and title.episodes
                             and any((ep.season, ep.episode) == (season, last) for ep in title.episodes)) else None

        def wanted(mid: int) -> str | None:
            with db.connect() as conn:
                conn.execute("PRAGMA busy_timeout=10")  # publication must not wait for a busy database
                choice, _, _ = _choice(conn, username, mid, prior, None)
                if (not account_is(conn, state, username, generation) or choice == "off"
                        or subsync.identity(path) != source):
                    return None
                if choice:
                    return None if choice.get("forced") else language.of(choice.get("language"))
                return code

        for look in range(media.FIND_AHEAD_LOOKS):
            if look:
                await asyncio.sleep(media.FIND_AHEAD_WAIT)
            if not ratings.allowed(state, username, named.get("title_id")):
                return []
            if _busy(state) or await jobs.run(_pressure):
                continue
            after = await display.episodes_after(state, row, named)
            candidate = next(((r, eps) for r, s, eps in after if s == target[0] and target[1] in eps), None)
            if not candidate:
                continue
            nxt, numbers = candidate
            if len(numbers) != 1:
                return []  # no single provider episode identifies a combined file
            if await _complete(state, nxt):
                break
        else:
            return []
        next_id = int(nxt["id"])
        only = await jobs.run(wanted, next_id)

        def still() -> bool:
            return (subsync.identity(path) == source and wanted(next_id) == only
                    and ratings.allowed(state, username, named.get("title_id")))

        return await _search(state, next_id, username, only, target, named.get("title_id"), prior, still)
    except Exception as exc:  # noqa: BLE001 - a find-ahead is a nicety
        log.info("subtitles not found ahead", extra={"media_id": media_id, "error": type(exc).__name__})
        return []


async def _search(state: Any, mid: int, username: str, only: str | None, episode: tuple[int, int],
                  title_id: str | None, prior: int | None, still: Callable[[], bool]) -> list[str]:
    """One bounded provider lookup for a complete next episode, shared by ``find_ahead`` and ``find_ready``: one at a
    time, never a press's reserve, never while a picture starts, never past a pause, and the same ``"ahead"`` key so
    the two never search one file twice. ``health.find_for`` keeps only a track for ``episode`` that fits its timing;
    the warm fit (``offer``) still confirms it before any player lists it ready."""
    db = state.db
    if only not in language.CHOICES or await jobs.run(subfinder.paused_for, db) > 0:
        return []
    found = await jobs.run(_file, state, mid, username, prior, None)
    if not found:
        return []
    target_path, _, stamp, _ = found
    search_key = json.dumps(["ahead", mid, *stamp, only])
    slot = health.subtitle_search_slot(state)
    if slot.locked():
        return []  # only one background provider lookup at a time
    titles = titlepick.generation()
    await slot.acquire()
    try:
        # File inspection can outlive another lookup, including its Retry-After.
        if await jobs.run(subfinder.searched_lately, db, search_key) or await jobs.run(subfinder.paused_for, db):
            return []
        with health.watch_play() as event:
            def authorized() -> bool:
                return (not event.is_set() and not _busy(state) and subsync.identity(target_path) == stamp
                        and not _pressure() and still() and not subfinder.paused_for(db))

            try:
                kept = await asyncio.wait_for(health.find_for(
                    state, mid, reserve=subfinder.PRESS_RESERVE, only=only,
                    episode=episode, authorized=authorized), 30)
            finally:
                event.set()  # a timed-out worker thread must not publish later
        if kept and titlepick.generation() == titles:
            await jobs.run(subfinder.mark_searched, db, search_key)
    except subfinder.NothingFound:
        # Only a completed search with no usable match earns the negative cache.
        if titlepick.generation() == titles:
            await jobs.run(subfinder.mark_searched, db, search_key)
        return []
    except subfinder.ProviderError as exc:
        await jobs.run(subfinder.pause, db, exc)
        raise
    finally:
        slot.release()
    if kept:
        queue(state).retry.pop(mid, None)
        offer(state, mid, username, prior, title_id=title_id)
    return kept


def find_ready(state: Any, mid: int, username: str, title_id: str | None, episode: tuple[int, int]) -> None:
    """The next episode is here ahead (ready-ahead finished it, or found it local), so
    look for its subtitles now, not at the hourly sweep that waits for nobody watching. Deduplicated and bounded like
    ``offer``; a viewer waits ``READY_RETRY`` between offers of the same file."""
    from app.routers import media

    key = mid, username
    q = queue(state)
    now = time.monotonic()
    if key in q.ready or len(q.ready) >= MAX_PENDING or now < q.ready_retry.get(key, 0):
        return
    if len(q.ready_retry) >= MAX_CACHED:
        q.ready_retry.pop(next(iter(q.ready_retry)))
    q.ready_retry[key] = now + READY_RETRY
    task = q.ready[key] = asyncio.create_task(_find_ready(state, mid, username, title_id, episode))
    media._background.add(task)
    task.add_done_callback(media._finish)
    task.add_done_callback(lambda _: q.ready.pop(key, None))


def _video_row(db: Any, mid: int) -> Any:
    """The finished video row, read off the event loop (``jobs.run``)."""
    with db.connect() as conn:
        return conn.execute("SELECT * FROM media WHERE id=? AND kind='video'", (mid,)).fetchone()


async def _find_ready(state: Any, mid: int, username: str, title_id: str | None,
                      episode: tuple[int, int]) -> list[str]:
    from app.routers.playback import account_is, bound_generation

    db = state.db
    generation = bound_generation(username)

    def current_generation() -> int | None:
        with db.connect() as conn:
            row = conn.execute("SELECT generation FROM users WHERE username=?", (username,)).fetchone()
            return row[0] if row else None

    def wanted() -> str | None:
        """The file's own choice, else the account's language (as the sweep finds for every member). Off, forced or
        an account that changed: nothing."""
        with db.connect() as conn:
            conn.execute("PRAGMA busy_timeout=10")
            choice, _, _ = _choice(conn, username, mid, None, None)
            if choice == "off" or not account_is(conn, state, username, generation):
                return None
            if choice:
                return None if choice.get("forced") else language.of(choice.get("language"))
        return language.account(db, username, state.settings.household_language)

    try:
        # Ready-ahead ordinarily runs outside the request that started it.
        if generation is None and username != state.settings.admin_username:
            generation = await jobs.run(current_generation)
            if generation is None:
                return []
        for look in range(READY_LOOKS):
            if look:
                await asyncio.sleep(READY_WAIT)
            if not await jobs.run(ratings.allowed, state, username, title_id):
                return []
            if not (_busy(state) or await jobs.run(_pressure)):
                break
        else:
            return []  # a picture kept starting: the next sighting (or the sweep) looks again
        row = await jobs.run(_video_row, db, mid)
        if not row or not await _complete(state, row):
            return []
        only = await jobs.run(wanted)

        def still() -> bool:
            return wanted() == only and ratings.allowed(state, username, title_id)

        return await _search(state, mid, username, only, episode, title_id, None, still)
    except Exception as exc:  # noqa: BLE001 - a nicety, never a viewer's failure
        log.info("subtitles not found for the ready episode", extra={"media_id": mid, "error": type(exc).__name__})
        return []
