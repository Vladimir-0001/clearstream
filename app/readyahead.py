"""Ready before you press Play: fetch the opening of what an account is likely to play next.

Off until an account turns it on, which also records its rights acknowledgement. Candidates are, in order:
the episode after the one each series was last watched at, then My List (films, and a series' first episode
when none of it has been watched). Each candidate's recommended, well-shared release is added like Play adds
it (sequential, first/last pieces first). Once its first ``PRIME_BYTES`` (and an MP4's index) have arrived it
is paused: Play then starts from the NAS at once and resumes the rest. Whatever the index does, it is paused once
``PRIME_CAP`` bytes are in (docs/DOWNLOADS.md "Ready-ahead openings"). A copy that has not primed within
``FETCH_TIMEOUT`` is removed with its partial data and not retried for ``RETRY_AFTER``.
Priming also runs the format probe, so Play goes straight to the stream.

Limits: ``PER_ACCOUNT`` fetching/primed titles per account, ``NEW_PER_RUN`` new fetches per account per run,
``FETCHING_MAX`` openings in flight across all accounts (qBittorrent queues downloads; anything Play adds
or resumes is moved to the front), and the downloads volume must keep ``min_free_bytes`` plus ``RESERVE_BYTES`` free.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from datetime import date
from typing import Any

from app.qbit import QbitError
from app.storage import has_free_space

log = logging.getLogger("clearstream.readyahead")

PRIME_BYTES = 200 * 1024 * 1024  # about 8 minutes of a typical 1080p web release
# Day 26: an MKV whose Tags (its last bytes) waited on one slow piece read "not ready", and sequential download
# fetched 3.3 GB of a 4.8 GB episode meanwhile. Past this the opening is paused, index or not.
PRIME_CAP = PRIME_BYTES * 3 // 2
END_SHARE = 0.02  # qBittorrent's first and last pieces: about 1% at each end of a file, fetched out of order
STARTUP = 30.0  # the first look for new openings waits for the app to finish starting
INTERVAL = 600.0
PER_ACCOUNT = 6
NEW_PER_RUN = 2
FETCHING_MAX = 1  # openings fetched at once, all accounts together
FETCH_TIMEOUT = 1800.0
RETRY_AFTER = 86400.0
RESERVE_BYTES = 20 * 1024**3
SEARCH_TIMEOUT = 120.0
TEND_INTERVAL = 10.0  # how often a fetching opening is checked, so it stops near PRIME_BYTES
MIN_TEND = 1.0  # sooner when its speed says it gets there sooner (qBittorrent's list is cached for 1 s)
ADD_GRACE = 120.0
WELL_SHARED = {"fast", "good"}
READY_AHEAD = "ready-ahead"  # its submissions' kind (adds) and request_id (adds and joins)


def best_release(found: dict[str, Any]) -> dict[str, Any] | None:
    """The copy Play would pick (recommended card first), restricted to well-shared ones."""
    return next(iter(well_shared(found)), None)


def well_shared(found: dict[str, Any]) -> list[dict[str, Any]]:
    """The well-shared copies in the order Play would try them (recommended card first)."""
    choices = sorted(found.get("choices", []), key=lambda c: not c.get("recommended"))
    releases = [c["release"] for c in choices] + [a for c in choices for a in c.get("alternates", [])]
    # year_differs: maybe a remake, never fetched without the viewer choosing it
    return [r for r in releases if not r.get("confidence", {}).get("year_differs")
            and (r.get("torrent_url") or r.get("magnet_url")) and r.get("availability", {}).get("level") in WELL_SHARED]


COPY_TRIES = 3  # copies one fetch-ahead tries at most, as one press (app.js PLAY_MAX_COPIES)


async def _add_free(state: Any, copies: list[dict[str, Any]]) -> Any:
    """Day 28 round 2 (the desk's review): the first of ``copies`` whose names are free. A copy refused because its
    names are already in the downloads folder (409, ``torrents.ALREADY_ON_DISK``) is skipped for the next, as Play's
    press and Follow do; ready-ahead marked the title failed at the first one. Any other failure ends the try."""
    from fastapi import HTTPException

    from app.routers.torrents import ALREADY_ON_DISK, add_result

    def add(r: dict[str, Any]) -> Any:
        return add_result(state, r["provider"], r.get("torrent_url"),
                          None if r.get("torrent_url") else r.get("magnet_url"), r.get("title", ""))

    if not copies:
        raise LookupError("no well-shared copy")
    tries = copies[:COPY_TRIES]
    for r in tries[:-1]:
        try:
            return await add(r)
        except HTTPException as exc:
            if (exc.status_code, exc.detail) != (409, ALREADY_ON_DISK):  # round 3: only a taken name, no other 409
                raise
    return await add(tries[-1])


def _aired(title: Any) -> list[tuple[int, int]]:
    today = date.today().isoformat()
    return sorted(
        (e.season, e.episode) for e in title.episodes
        if e.season > 0 and e.episode > 0 and e.released and e.released[:10] <= today
    )


class ReadyAhead:
    def __init__(self, state: Any) -> None:
        self.state = state
        self._poke = asyncio.Event()
        self._lock = asyncio.Lock()
        self._soon = TEND_INTERVAL  # when the next fetching opening may reach its stop
        self._missing: dict[str, float] = {}  # info_hash -> when qBittorrent's list first left it out

    # ------------------------------------------------------------------ settings
    def settings(self, username: str) -> dict[str, Any]:
        with self.state.db.connect() as conn:
            row = conn.execute("SELECT enabled FROM user_ready_ahead WHERE username=?", (username,)).fetchone()
            titles = conn.execute(
                "SELECT kind, title_id, season, episode, state FROM ready_ahead WHERE username=? "
                "AND state IN ('fetching','primed') ORDER BY created_at",
                (username,),
            ).fetchall()
        enabled = bool(row and row["enabled"])
        # Review: off, there is no sentence (Settings shows none) and no read of the disk.
        return {"enabled": enabled, "titles": [dict(t) for t in titles],
                "note": self.note(sum(t["state"] == "primed" for t in titles)) if enabled else ""}

    def note(self, primed: int) -> str:
        """Day 27 (docs/DOWNLOADS.md "Day 27: Settings says when free space pauses it"): Settings' one sentence. With
        none primed yet and less free than ``_fill`` needs, it says so: it said "Getting your list ready…" while
        ``_fill`` added nothing (user team day 27, F3)."""
        if primed:
            return f"{primed} {'title is' if primed == 1 else 'titles are'} ready to play instantly."
        s = self.state.settings
        need = s.min_free_bytes + RESERVE_BYTES
        if not has_free_space(s.downloads_dir, need):
            return f"Paused: your NAS needs about {-(-need // 1024**3)} GB free to get openings ready."
        return "Getting your list ready…"

    def set_enabled(self, username: str, enabled: bool) -> list[dict[str, Any]]:
        """Store the choice. Turning it off returns its openings, for ``remove_all``."""
        with self.state.db.connect() as conn:
            conn.execute(
                "INSERT INTO user_ready_ahead(username, enabled, acknowledged_at) VALUES(?,?,?) "
                "ON CONFLICT(username) DO UPDATE SET enabled=excluded.enabled, "
                "acknowledged_at=COALESCE(excluded.acknowledged_at, user_ready_ahead.acknowledged_at)",
                (username, int(enabled), time.time() if enabled else None),
            )
            if enabled:
                return []
            rows = conn.execute(
                "SELECT * FROM ready_ahead WHERE username=? AND state IN ('fetching','primed')", (username,)
            ).fetchall()
            conn.execute("DELETE FROM ready_ahead WHERE username=?", (username,))
        return [dict(r) for r in rows if r["info_hash"]]

    def poke(self) -> None:
        self._poke.set()

    def played(self, info_hash: str, username: str | None = None) -> None:
        """Play resumed this download: from now on it is an ordinary download. With ``username``, only that
        account's opening: someone else's Play must not take over the owner's (round-2 security audit)."""
        with self.state.db.connect() as conn:
            conn.execute("DELETE FROM ready_ahead WHERE info_hash=? AND (? IS NULL OR username=?)",
                         (info_hash.lower(), username, username))

    def title_hashes(self, kind: str, title_id: str) -> set[str]:
        """Downloads ready-ahead started for this title, whatever their release names say."""
        with self.state.db.connect() as conn:
            rows = conn.execute(
                "SELECT info_hash FROM ready_ahead WHERE kind=? AND title_id=? AND info_hash IS NOT NULL",
                (kind, title_id),
            ).fetchall()
        return {r["info_hash"] for r in rows}

    def ahead_states(self) -> dict[str, str]:
        """info_hash -> fetching/primed for every account: Play must claim any of them (``played``)."""
        with self.state.db.connect() as conn:
            rows = conn.execute(
                "SELECT info_hash, state FROM ready_ahead "
                "WHERE state IN ('fetching','primed') AND info_hash IS NOT NULL"
            ).fetchall()
        return {r["info_hash"]: r["state"] for r in rows}

    async def forget(self, username: str, kind: str, title_id: str) -> None:
        """A title left My List: drop its unplayed opening."""
        with self.state.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM ready_ahead WHERE username=? AND kind=? AND title_id=?",
                (username, kind, title_id),
            ).fetchone()
            conn.execute(
                "DELETE FROM ready_ahead WHERE username=? AND kind=? AND title_id=?", (username, kind, title_id)
            )
        if row and row["info_hash"] and row["state"] in ("fetching", "primed"):
            await self._drop(dict(row))

    async def remove_all(self, username: str, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            await self._drop(row)

    async def _drop(self, entry: dict[str, Any]) -> None:
        """Delete an opening with its data, unless someone has watched it since it was fetched."""
        from app import partial

        torrents = []
        with contextlib.suppress(QbitError):
            torrents = await self.state.qbit.torrents()
        t = next((t for t in torrents if str(t.get("hash", "")).lower() == entry["info_hash"]), None)
        stream = None
        if t is not None:  # not listed yet (just added) cannot be playing: delete it anyway
            with contextlib.suppress(Exception):
                stream = await partial.stream_option(self.state, t, entry["username"], film=entry["kind"] == "movie")
        if stream and self._watched(int(stream["media"]["id"]), entry["created_at"]):
            return  # someone is watching it: an ordinary download now
        await self._remove(entry["username"], entry["info_hash"])

    def _watched(self, media_id: int, since: float) -> bool:
        """Is anyone streaming this file, or has anyone saved a position in it since ``since``?"""
        from app import transcode

        if any(session.media_id == media_id for session in list(transcode._hls.values())):
            return True
        with self.state.db.connect() as conn:
            return conn.execute(
                "SELECT 1 FROM user_playback WHERE media_id=? AND updated_at>? LIMIT 1", (media_id, since)
            ).fetchone() is not None

    def _enabled(self, username: str) -> bool:
        with self.state.db.connect() as conn:
            row = conn.execute("SELECT enabled FROM user_ready_ahead WHERE username=?", (username,)).fetchone()
        return bool(row and row["enabled"])

    def _fetching(self) -> bool:
        with self.state.db.connect() as conn:
            return conn.execute("SELECT 1 FROM ready_ahead WHERE state='fetching' LIMIT 1").fetchone() is not None

    async def _remove(self, username: str, info_hash: str) -> None:
        from app.attribution import record
        from app.routers.torrents import cancellable, cleanup_keeps_files, forget_files

        with contextlib.suppress(Exception):
            listed = await self.state.qbit.torrents()
            raw = next((t for t in listed if str(t.get("hash", "")).lower() == info_hash), None)
            if not cancellable(self.state, username, info_hash, raw):
                log.warning("ready-ahead left a download it did not start", extra={"info_hash": info_hash})
                return
            # Day 28: with its files only when nothing else has them (a copy on a library film's name owns the film)
            files = not (raw and await cleanup_keeps_files(self.state, raw, listed))
            await self.state.qbit.delete([info_hash], delete_files=files)
            if raw and files:
                forget_files(self.state, raw)  # its files must not show up as playable library copies
            record(self.state.db, username, "ready-ahead-removed", info_hash, info_hash)

    # ------------------------------------------------------------------ worker
    async def run_forever(self, interval: float = INTERVAL) -> None:
        started = time.monotonic()
        # An opening left fetching by a restart is checked at once: qBittorrent kept downloading meanwhile.
        await asyncio.sleep(MIN_TEND if self._fetching() else STARTUP)
        last_fill = started + STARTUP - interval
        failing = False
        while True:
            # New openings are looked for every ``interval`` (or when poked); a fetching one is checked every
            # TEND_INTERVAL, or sooner on a fast swarm (``_soon``), so it is paused close to PRIME_BYTES.
            fill = self._poke.is_set() or time.monotonic() - last_fill >= interval
            self._poke.clear()
            try:
                await self.run_once(fill=fill)
                failing = False
            except Exception:  # keep the background loop alive
                if not failing:  # once per outage (qBittorrent down), not every check
                    log.exception("ready-ahead run failed")
                failing = True
                self._soon = TEND_INTERVAL
            if fill:
                last_fill = time.monotonic()
            wait = self._soon if self._fetching() else interval - (time.monotonic() - last_fill)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._poke.wait(), max(1.0, wait))

    async def run_once(self, fill: bool = True) -> None:
        async with self._lock:
            with self.state.db.connect() as conn:
                users = [r["username"] for r in conn.execute(
                    "SELECT username FROM user_ready_ahead WHERE enabled=1").fetchall()]
                entries = [dict(r) for r in conn.execute("SELECT * FROM ready_ahead").fetchall()]
            if not users and not entries:
                return
            torrents = {str(t.get("hash", "")).lower(): t for t in await self.state.qbit.torrents()}
            self._soon = TEND_INTERVAL
            tracked = {e["info_hash"] for e in entries}
            self._missing = {h: at for h, at in self._missing.items() if h in tracked}  # rows gone since
            for entry in entries:
                await self._tend(entry, torrents)
            if fill:
                for username in users:
                    await self._fill(username, torrents)

    async def _tend(self, entry: dict[str, Any], torrents: dict[str, dict[str, Any]]) -> None:
        from app import partial

        key = (entry["username"], entry["kind"], entry["title_id"])
        now = time.time()
        t = torrents.get(entry["info_hash"] or "")
        if entry["state"] in ("failed", "done"):
            if now - entry["created_at"] > RETRY_AFTER:
                self._delete(*key)
            return
        if t is None and entry["state"] == "fetching" and now - entry["created_at"] < ADD_GRACE:
            return  # just added; qBittorrent may not list it yet
        if t is None:
            # A restarting qBittorrent lists its torrents as it loads them: an opening dropped then would download
            # in full once listed again, with nothing left to pause it.
            missing = self._missing.setdefault(entry["info_hash"] or "", time.monotonic())
            if time.monotonic() - missing >= ADD_GRACE:
                self._missing.pop(entry["info_hash"] or "", None)
                self._delete(*key)  # removed in Downloads
            return
        self._missing.pop(entry["info_hash"], None)
        if float(t.get("progress", 0) or 0) >= 1:
            # Finished (a fast swarm can outrun the index): an ordinary library film now. Keep the row a day so
            # the title still finds its download by hash when the release name doesn't match the catalog.
            if entry["state"] in ("fetching", "primed"):
                self._set_state(*key, "done", created_at=now)
            return
        if entry["state"] == "primed" and not str(t.get("state", "")).startswith(("paused", "stopped")):
            self._delete(*key)  # resumed from Downloads
            return
        if not self._enabled(entry["username"]):
            # Switched off while a run was adding it: remove it like the switch-off did the others.
            self._delete(*key)
            await self._drop(entry)
            return
        if entry["state"] == "primed":
            return
        stream = None
        with contextlib.suppress(QbitError):
            stream = await partial.stream_option(self.state, t, entry["username"], film=entry["kind"] == "movie")
        if stream and self._watched(int(stream["media"]["id"]), entry["created_at"]):
            self._delete(*key)  # someone started watching it while it was fetching: never pause or delete it
            return
        if stream:
            head = stream["fraction"] * stream["media"]["size"]  # downloaded without a gap from the file's start
            if stream["ready"] and head >= min(PRIME_BYTES, stream["media"]["size"]):
                if await self._prime(key, entry["info_hash"]):
                    log.info("ready-ahead primed", extra={"info_hash": entry["info_hash"]})
                    await self._warm_probe(int(stream["media"]["id"]))
                return
            # qBittorrent fetches about 1% at each end of a file first, out of order: the cap counts the start only.
            measure, cap = head, PRIME_CAP
        # Every branch's ceiling on all bytes in (review: one slow piece in the start stalled `head` while 11 GB came)
        total = float(t.get("progress", 0) or 0) * int(t.get("size", 0) or 0)
        ceiling = PRIME_CAP + int(END_SHARE * int(t.get("size", 0) or 0))
        if not stream:
            # The library hasn't seen the file yet (a busy disk can delay the scan for minutes): only the bytes in
            # are known, so the cap leaves room for both ends' 1%.
            measure, cap = total, ceiling
        if measure >= cap or total >= ceiling:
            # The start is in but the library hasn't seen the file, or its index is still missing (one slow last
            # piece), or a slow piece holds the start back (the ceiling). Pause now; Play checks the opening is
            # readable before it starts, and fetches what is missing first when it resumes.
            if await self._prime(key, entry["info_hash"]):
                if stream is None:
                    self.state.indexer.scan_soon()
                log.info("ready-ahead primed by size", extra={"info_hash": entry["info_hash"], "indexed": bool(stream)})
            return
        speed = float(t.get("dlspeed", 0) or 0)
        if speed > 0:  # check again about when it gets to its next stop, so a fast swarm stops near it
            left = min((PRIME_BYTES if stream and measure < PRIME_BYTES else cap) - measure, ceiling - total)
            self._soon = min(self._soon, max(MIN_TEND, left / speed))
        if now - entry["created_at"] > FETCH_TIMEOUT:
            await self._drop(entry)
            self._set_state(*key, "failed", created_at=now)

    async def _prime(self, key: tuple[str, str, str], info_hash: str) -> bool:
        """Pause a fetching opening. Play may claim it meanwhile (``played`` deletes the row): then it is resumed
        again, never left paused under the viewer."""
        await self.state.qbit.pause([info_hash])
        primed = await asyncio.to_thread(self._mark_primed, key)  # off the event loop (CI's event-loop guard)
        if not primed:
            await self.state.qbit.resume([info_hash])
        return bool(primed)

    def _mark_primed(self, key: tuple[str, str, str]) -> int:
        """Primed only if still fetching: 0 when Play claimed it meanwhile."""
        with self.state.db.connect() as conn:
            return conn.execute(
                "UPDATE ready_ahead SET state='primed' WHERE username=? AND kind=? AND title_id=? AND state='fetching'",
                key,
            ).rowcount

    async def _warm_probe(self, media_id: int) -> None:
        """Run the format probe now (both codec answers a browser can give) so Play skips it (~2.4 s)."""
        from app import transcode
        from app.routers.media import _partial_source, _resolve

        with contextlib.suppress(Exception):
            path, row = await asyncio.to_thread(_resolve, self.state, media_id)
            source, key, _pf = await _partial_source(self.state, path, row)
            for hevc in (False, True):
                await transcode.probe(path, str(row["mime"]), hevc=hevc, source=source, key=key,
                                      stamp=(int(row["size"]), float(row["mtime"])), db=self.state.db)

    async def _fill(self, username: str, torrents: dict[str, dict[str, Any]]) -> None:
        from app.routers.torrents import record_submission, select_files

        with self.state.db.connect() as conn:
            rows = {(r["kind"], r["title_id"]): dict(r) for r in conn.execute(
                "SELECT * FROM ready_ahead WHERE username=?", (username,)).fetchall()}
        active = sum(1 for r in rows.values() if r["state"] in ("fetching", "primed"))
        with self.state.db.connect() as conn:
            fetching = conn.execute("SELECT COUNT(*) FROM ready_ahead WHERE state='fetching'").fetchone()[0]
        # One opening at a time across accounts, so fetch-ahead never fills qBittorrent's active slots.
        budget = min(NEW_PER_RUN, PER_ACCOUNT - active, FETCHING_MAX - fetching)
        s = self.state.settings
        for title, season, episode in await self.candidates(username):
            if budget <= 0 or not has_free_space(s.downloads_dir, s.min_free_bytes + RESERVE_BYTES):
                return
            existing = rows.get((title.kind, title.id))
            if existing:
                same = (existing["season"], existing["episode"]) == (season, episode)
                if same or existing["state"] == "failed":
                    continue
                # The series moved on: its old opening was never played.
                await self.forget(username, title.kind, title.id)
            if await self._have(username, title, season, episode, torrents):
                continue
            try:
                found = await asyncio.wait_for(self.state.releases.find(title, season, episode), SEARCH_TIMEOUT)
                added = await _add_free(self.state, well_shared(found))
            except Exception as exc:  # noqa: BLE001 - a failed candidate must not stop the others
                log.info("ready-ahead skipped", extra={"title": title.id, "reason": str(exc)[:200]})
                self._upsert(username, title.kind, title.id, season, episode, None, "failed")
                continue
            # A join is recorded as "joined" (never this account's to pause or delete), with request_id
            # "ready-ahead" so it is told apart from the account's own Play (watch.pack_pick): the episode it
            # wants out of a season pack already there is selected too.
            # In a thread: the insert waits up to 20 s on a busy database, which froze every request.
            await asyncio.to_thread(record_submission, self.state, username,
                                    "joined" if added.joined else "ready-ahead", added.source, added.info_hash,
                                    added.name, added.provider, None, READY_AHEAD)
            select_files(self.state, added)
            if added.joined:
                # Someone's existing download (or a library file's torrent): not ours to pause or delete.
                self._upsert(username, title.kind, title.id, season, episode, added.info_hash.lower(), "done")
                continue
            self._upsert(username, title.kind, title.id, season, episode, added.info_hash.lower(), "fetching")
            self._soon = MIN_TEND  # its speed is not known yet
            if not self._still_wanted(username, title):
                # Switched off or removed from My List during the search: undo it now.
                await self.forget(username, title.kind, title.id)
                continue
            budget -= 1
            if budget <= 0:
                return

    def _still_wanted(self, username: str, title: Any) -> bool:
        if not self._enabled(username):
            return False
        if title.kind == "series":
            return True  # a next episode does not depend on My List
        with self.state.db.connect() as conn:
            return conn.execute("SELECT 1 FROM user_watchlist WHERE username=? AND kind=? AND title_id=?",
                                (username, title.kind, title.id)).fetchone() is not None

    async def _have(self, username: str, title: Any, season: int | None, episode: int | None,
                    torrents: dict[str, dict[str, Any]]) -> bool:
        """Already in the library or downloading."""
        from app.watch import availability

        avail = await availability(self.state, title, set(), username)
        if season is None:
            return bool(avail["local"] or avail["downloads"])

        def covers(item: dict[str, Any]) -> bool:
            if item.get("episodes"):
                return item.get("season") == season and episode in item["episodes"]
            return season in (item.get("seasons") or [])

        return any(covers(m) for m in avail["local"]) or any(covers(d) for d in avail["downloads"])

    async def candidates(self, username: str) -> list[tuple[Any, int | None, int | None]]:
        """(title, season, episode) in the order they are likely to be played."""
        from app import display
        from app.routers.library import cached_titles
        from app.watch import _local_match, target_for

        catalog = self.state.entertainment
        out: list[tuple[Any, int | None, int | None]] = []
        seen: set[tuple[str, str]] = set()
        with self.state.db.connect() as conn:
            recent = conn.execute(
                "SELECT media.*, p.position, p.duration FROM user_playback p JOIN media ON media.id=p.media_id "
                "WHERE p.username=? AND p.position > 5 ORDER BY p.updated_at DESC LIMIT 20",
                (username,),
            ).fetchall()
            saved = conn.execute(
                "SELECT kind, title_id FROM user_watchlist WHERE username=? ORDER BY added_at DESC LIMIT 20",
                (username,),
            ).fetchall()
        cached = await asyncio.to_thread(cached_titles, self.state)
        for row in recent:
            with contextlib.suppress(Exception):
                named = await display.describe(self.state, row, cached)
                if named.get("kind") != "series" or ("series", named["title_id"]) in seen:
                    continue
                seen.add(("series", named["title_id"]))
                title = await catalog.detail("series", named["title_id"])
                match = _local_match(row["rel_path"], target_for(title))
                if not match or not match.seasons or not match.episodes:
                    continue
                last = (match.seasons[0], match.episodes[-1])
                later = [e for e in _aired(title) if e > last]
                if later:
                    out.append((title, *later[0]))
        for row in saved:
            if (row["kind"], row["title_id"]) in seen:
                continue
            seen.add((row["kind"], row["title_id"]))
            with contextlib.suppress(Exception):
                title = await catalog.detail(row["kind"], row["title_id"])
                if title.kind == "movie":
                    out.append((title, None, None))
                elif aired := _aired(title):
                    out.append((title, *aired[0]))
        return out[: PER_ACCOUNT * 2]

    # ------------------------------------------------------------------ rows
    def _upsert(self, username: str, kind: str, title_id: str, season: int | None, episode: int | None,
                info_hash: str | None, state: str) -> None:
        with self.state.db.connect() as conn:
            conn.execute(
                "INSERT INTO ready_ahead(username, kind, title_id, season, episode, info_hash, state, created_at) "
                "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(username, kind, title_id) DO UPDATE SET season=excluded.season, "
                "episode=excluded.episode, info_hash=excluded.info_hash, state=excluded.state, "
                "created_at=excluded.created_at",
                (username, kind, title_id, season, episode, info_hash, state, time.time()),
            )

    def _set_state(self, username: str, kind: str, title_id: str, state: str, created_at: float | None = None) -> None:
        with self.state.db.connect() as conn:
            if created_at is None:
                conn.execute("UPDATE ready_ahead SET state=? WHERE username=? AND kind=? AND title_id=?",
                             (state, username, kind, title_id))
            else:
                conn.execute("UPDATE ready_ahead SET state=?, created_at=? WHERE username=? AND kind=? AND title_id=?",
                             (state, created_at, username, kind, title_id))

    def _delete(self, username: str, kind: str, title_id: str) -> None:
        with self.state.db.connect() as conn:
            conn.execute("DELETE FROM ready_ahead WHERE username=? AND kind=? AND title_id=?",
                         (username, kind, title_id))


def service(state: Any) -> ReadyAhead:
    """The app's ready-ahead service (one per AppState)."""
    svc = getattr(state, "_ready_ahead", None)
    if svc is None:
        svc = ReadyAhead(state)
        state._ready_ahead = svc
    return svc
