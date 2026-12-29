"""Ready before you press Play: fetch the opening of what an account is likely to play next.

Off until an account turns it on, which also records its rights acknowledgement. Candidates are, in order:
the episode after the one each series was last watched at, then My List (films, and a series' first episode
when none of it has been watched). Each candidate's recommended, well-shared release is added like Play adds
it (sequential, first/last pieces first). Once its first ``PRIME_BYTES`` (and an MP4's index) have arrived it
is paused: Play then starts from the NAS at once and resumes the rest. Whatever the index does, it is paused once
``PRIME_CAP`` bytes are in (docs/DOWNLOADS.md "Ready-ahead openings"). A copy that has not primed within
``FETCH_TIMEOUT`` is removed with its partial data and not retried for ``RETRY_AFTER``.
Priming also runs the format probe, so Play goes straight to the stream.

Binge-ahead (day 38, docs/GET-AND-PLAY.md "Binge-ahead"): while an account watches an episode (its latest save is
under ``BINGE_WINDOW`` old and past halfway), the episode after it is fetched WHOLE, not just its opening (state
``whole``), so it is on the NAS well before the end. One episode ahead, for the series being watched only. It yields:
while anyone's Play wait, race or growing-file read runs it is held to ``YIELD_RATE`` (state ``yielded``; its peers
stay connected), and it takes the bandwidth again after ``CALM`` without one. Without room on the disk for the rest
(``min_free_bytes`` + ``RESERVE_BYTES`` + what is left), or with the disk guard low, it becomes an ordinary opening
(``fetching``), primed like any other. A pack already here only has the next file selected, as before.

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

from app import episode_claims, ratings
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
PROGRESS_SHARE = 0.5  # trigger next-episode ready-ahead once an episode passes ~50%
PROGRESS_REMAINING = 600.0  # ...or has <= 10 minutes remaining
PLAYBACK_YIELD_RETRY = 30.0  # re-check fill sooner after yielding to active Gate/Play traffic
BINGE_WINDOW = 900.0  # s: an account whose latest save is this recent is watching now (binge-ahead)
# Next-ready (settings.next_ready, docs/EPISODES.md): binge-ahead starts once the episode has played this long, not at
# halfway. 12-10 in production: 22-minute episodes out of one pack, ~12-17 min to fetch each; halfway left 11.
BINGE_FROM = 180.0
CALM = 30.0  # s with no Play wait, race or growing-file read before a yielded whole episode takes the bandwidth again
YIELD_RATE = 16 * 1024  # bytes/s while it yields: its peers stay connected (greedy's TRICKLE)
STUCK_AFTER = 1800.0  # s without a byte in: a whole next episode stops counting toward the one-per-person limit
WHOLE = ("whole", "yielded")  # binge-ahead's states: fetching the whole next episode, at full speed or yielding
AHEAD = ("fetching", "primed", *WHOLE)  # an unplayed fetch-ahead: Play claims it, Settings counts it (and the SQL)


def _past_halfway(position: float, duration: float) -> bool:
    """True once an episode is past 5 s and either past ~50% or within 10 min of the end (on >20 min episodes)."""
    if position <= 5.0:
        return False
    if duration > 0:
        return position >= duration * PROGRESS_SHARE or (
            duration > PROGRESS_REMAINING * 2 and (duration - position) <= PROGRESS_REMAINING
        )
    return True


def _binge_started(position: float, duration: float, early: bool) -> bool:
    """Is the episode far enough in for binge-ahead? With next-ready on, BINGE_FROM seconds in; else past halfway."""
    return position >= BINGE_FROM if early else _past_halfway(position, duration)


def best_release(found: dict[str, Any]) -> dict[str, Any] | None:
    """The copy Play would pick (recommended card first), restricted to well-shared ones."""
    return next(iter(well_shared(found)), None)


def well_shared(found: dict[str, Any]) -> list[dict[str, Any]]:
    """The well-shared copies in the order Play would try them (recommended card first)."""
    choices = sorted(found.get("choices", []), key=lambda c: not c.get("recommended"))
    releases = [c["release"] for c in choices] + [a for c in choices for a in c.get("alternates", [])]
    # year_differs: maybe a remake, never fetched without the viewer choosing it
    return [r for r in releases if not r.get("manual_only") and not r.get("confidence", {}).get("year_differs")
            and (r.get("torrent_url") or r.get("magnet_url")) and r.get("availability", {}).get("level") in WELL_SHARED]


COPY_TRIES = 3  # copies one fetch-ahead tries at most, as one press (app.js PLAY_MAX_COPIES)


async def _add_free(state: Any, copies: list[dict[str, Any]]) -> Any:
    """Day 28 round 2 (the desk's review): the first of ``copies`` whose names are free. A copy refused because its
    names are already in the downloads folder (409, ``torrents.ALREADY_ON_DISK``) is skipped for the next, as Play's
    press and Follow do; ready-ahead marked the title failed at the first one. Any other failure ends the try."""
    from fastapi import HTTPException

    from app import fakes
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
            # round 3: only a taken name, no other 409; P0 #167: a fake (``fakes.REFUSED``) is skipped the same way
            if exc.status_code != 409 or exc.detail not in (ALREADY_ON_DISK, fakes.REFUSED):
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
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = asyncio.Lock()
        self._soon = TEND_INTERVAL  # when the next fetching opening may reach its stop
        self._missing: dict[str, float] = {}  # info_hash -> when qBittorrent's list first left it out
        self._caption_retry: dict[str, float] = {}
        self._progress_poked: dict[str, tuple[int, float, int]] = {}  # username -> (media_id, monotonic, stage)
        self._fill_deferred = False
        self._whole_grew: dict[str, tuple[float, float]] = {}  # info_hash -> (bytes in, monotonic when they last grew)
        self._trickled: set[str] = set()  # info hashes this service held to YIELD_RATE (``_yield``)
        self._calm_from: float | None = None  # monotonic: since when no stream needs the tunnel (``_calm``)
        self.yielding = False  # a whole episode is fetching: a new Play wait pokes the service (watch.note_play_wait)

    # ------------------------------------------------------------------ settings
    def settings(self, username: str) -> dict[str, Any]:
        with self.state.db.connect() as conn:
            row = conn.execute("SELECT enabled, binge FROM user_ready_ahead WHERE username=?", (username,)).fetchone()
            titles = conn.execute(
                "SELECT kind, title_id, season, episode, state FROM ready_ahead WHERE username=? "
                "AND state IN ('fetching','primed','whole','yielded') ORDER BY created_at",
                (username,),
            ).fetchall()
        enabled = bool(row and row["enabled"])
        # Review: off, there is no sentence (Settings shows none) and no read of the disk.
        # Day 38: ``binge`` is binge-ahead's own opt-in (``set_binge``), apart from the openings switch
        primed = [t for t in titles if t["state"] == "primed"]
        note = self.note(len(primed)) if enabled else ""
        if enabled and any(t["kind"] == "series" for t in primed):
            note = "1 opening downloaded." if len(primed) == 1 else f"{len(primed)} openings downloaded."
        return {"enabled": enabled, "binge": bool(row and row["binge"]), "titles": [dict(t) for t in titles],
                "note": note}

    def offer(self, username: str, title: Any) -> bool:
        """Binge-ahead's once-only offer on a series sheet (static/binge.js, through smart.js's ``binge``): this
        account was never asked (``binge`` NULL: showing the offer records "not now", Yes records Yes; the openings
        switch leaves it alone) and has watched an episode of this show past halfway here."""
        from app.watch import row_match, target_for

        with self.state.db.connect() as conn:
            row = conn.execute("SELECT binge FROM user_ready_ahead WHERE username=?", (username,)).fetchone()
            if row is not None and row["binge"] is not None:
                return False
        recent, _saved = self._load_candidates_rows(username)
        target = target_for(title)
        return any(_past_halfway(float(r.get("position") or 0), float(r.get("duration") or 0))
                   and row_match(r, target) for r in recent)

    def note(self, primed: int) -> str:
        """Day 27 (docs/DOWNLOADS.md "Day 27: Settings says when free space pauses it"): Settings' one sentence. With
        none primed yet and less free than ``_fill`` needs, it says so: it said "Getting your list ready…" while
        ``_fill`` added nothing (user team day 27, F3)."""
        if primed:
            return f"{primed} {'title is' if primed == 1 else 'titles are'} ready to play instantly."
        s = self.state.settings
        need = s.min_free_bytes + RESERVE_BYTES
        if not has_free_space(s.downloads_dir, need):
            return f"Paused: your library needs about {-(-need // 1024**3)} GB free to get openings ready."
        return "Getting your list ready…"

    def set_enabled(self, username: str, enabled: bool) -> list[dict[str, Any]]:
        """Store the openings choice. Turning it off returns its openings, for ``remove_all``; a whole next episode
        binge-ahead fetches stays while binge-ahead is on (its own opt-in, ``set_binge``)."""
        with self.state.db.connect() as conn:
            conn.execute(
                "INSERT INTO user_ready_ahead(username, enabled, acknowledged_at) VALUES(?,?,?) "
                "ON CONFLICT(username) DO UPDATE SET enabled=excluded.enabled, "
                "acknowledged_at=COALESCE(excluded.acknowledged_at, user_ready_ahead.acknowledged_at)",
                (username, int(enabled), time.time() if enabled else None),
            )
            if enabled:
                return []
            binge = conn.execute("SELECT binge FROM user_ready_ahead WHERE username=?", (username,)).fetchone()["binge"]
            keep = WHOLE if binge else ("",)  # binge-ahead on: its whole episode stays
            gone = [a for a in AHEAD if a not in keep]
            rows = conn.execute(
                f"SELECT * FROM ready_ahead WHERE username=? AND state IN ({','.join('?' * len(gone))})",  # noqa: S608
                (username, *gone),
            ).fetchall()
            conn.execute(f"DELETE FROM ready_ahead WHERE username=? AND state NOT IN ({','.join('?' * len(keep))})",  # noqa: S608
                         (username, *keep))
        return [dict(r) for r in rows if r["info_hash"]]

    def set_binge(self, username: str, on: bool) -> list[dict[str, Any]]:
        """Day 38 (docs/GET-AND-PLAY.md "Binge-ahead"): binge-ahead's own opt-in, given by Yes on its once-only offer
        (or its switch in Settings), each with the rights acknowledgement. Off ("not now", shown once) returns the
        whole episodes it fetches, for ``remove_all``; with openings off too, everything fetched ahead."""
        with self.state.db.connect() as conn:
            conn.execute(
                "INSERT INTO user_ready_ahead(username, binge, binge_at) VALUES(?,?,?) ON CONFLICT(username) DO UPDATE "
                "SET binge=excluded.binge, binge_at=excluded.binge_at", (username, int(on), time.time()))
            if on:
                return []
            openings = conn.execute("SELECT enabled FROM user_ready_ahead WHERE username=?", (username,)).fetchone()
            if openings["enabled"]:
                rows = conn.execute("SELECT * FROM ready_ahead WHERE username=? AND state IN ('whole','yielded')",
                                    (username,)).fetchall()
                conn.execute("DELETE FROM ready_ahead WHERE username=? AND state IN ('whole','yielded')", (username,))
            else:
                rows = conn.execute("SELECT * FROM ready_ahead WHERE username=? AND state IN "
                                    "('fetching','primed','whole','yielded')", (username,)).fetchall()
                conn.execute("DELETE FROM ready_ahead WHERE username=?", (username,))
        return [dict(r) for r in rows if r["info_hash"]]

    def poke(self) -> None:
        if self._loop is not None and not self._loop.is_closed():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is not self._loop:
                with contextlib.suppress(RuntimeError):
                    self._loop.call_soon_threadsafe(self._poke.set)
                return
        self._poke.set()

    def progress(self, username: str, media_id: int, position: float, duration: float) -> None:
        """Poke ready-ahead from playback.save() once an episode passes ~50% or <= 10 min remaining, and (next-ready)
        once it is BINGE_FROM in: each stage once per episode and INTERVAL. Safe to call from FastAPI's sync thread
        pool."""
        if duration <= 0:
            return
        stage = 2 if _past_halfway(position, duration) else int(
            self.state.settings.next_ready and _binge_started(position, duration, True))
        if not stage:
            return
        now = time.monotonic()
        last = self._progress_poked.get(username)
        if last is not None and last[0] == media_id and now - last[1] < INTERVAL and last[2] >= stage:
            return
        self._progress_poked[username] = (media_id, now, stage)
        self.poke()

    def played(self, info_hash: str, username: str | None = None) -> None:
        """Play resumed this download: from now on it is an ordinary download. With ``username``, only that
        account's opening: someone else's Play must not take over the owner's (round-2 security audit). Day 38 round 3:
        a whole episode binge-ahead fetches is anyone's Play's, as its wait's claim in ``_tend`` already was, so a
        press by another account is never held to YIELD_RATE (the owner still gets the whole episode)."""
        digest = info_hash.lower()
        with self.state.db.connect() as conn:
            if conn.execute("SELECT 1 FROM ready_ahead WHERE info_hash=? AND state='yielded' LIMIT 1",
                            (digest,)).fetchone():
                self._trickled.add(digest)  # held to YIELD_RATE, maybe before a restart: ``unthrottle``
            conn.execute("DELETE FROM ready_ahead WHERE info_hash=? AND (? IS NULL OR username=? OR state IN "
                         "('whole','yielded'))", (digest, username, username))

    async def unthrottle(self, info_hash: str) -> None:
        """After ``played``: a whole episode binge-ahead held to YIELD_RATE gets its full speed back for the Play that
        claimed it (routers/torrents.py ``restart``, ``resume_watched``). Nothing for any other download."""
        await self._lift(info_hash.lower())

    async def _lift(self, info_hash: str, *, force: bool = False) -> None:
        if info_hash not in self._trickled and not force:
            return
        self._trickled.discard(info_hash)
        with contextlib.suppress(QbitError):
            await self.state.qbit.set_download_limit([info_hash], 0)

    def title_hashes(self, kind: str, title_id: str) -> set[str]:
        """Downloads ready-ahead started for this title, whatever their release names say."""
        with self.state.db.connect() as conn:
            rows = conn.execute(
                "SELECT info_hash FROM ready_ahead WHERE kind=? AND title_id=? AND info_hash IS NOT NULL",
                (kind, title_id),
            ).fetchall()
        return {r["info_hash"] for r in rows}

    def ahead_states(self) -> dict[str, str]:
        """info_hash -> fetching/primed/whole/yielded for every account: Play must claim any of them (``played``)."""
        with self.state.db.connect() as conn:
            rows = conn.execute(
                "SELECT info_hash, state FROM ready_ahead WHERE state IN ('fetching','primed','whole','yielded') "
                "AND info_hash IS NOT NULL"
            ).fetchall()
        return {r["info_hash"]: r["state"] for r in rows}

    def _forget_row(self, username: str, kind: str, title_id: str) -> dict[str, Any] | None:
        with self.state.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM ready_ahead WHERE username=? AND kind=? AND title_id=?",
                (username, kind, title_id),
            ).fetchone()
            conn.execute(
                "DELETE FROM ready_ahead WHERE username=? AND kind=? AND title_id=?", (username, kind, title_id)
            )
        return dict(row) if row else None

    async def forget(self, username: str, kind: str, title_id: str) -> None:
        """A title left My List: drop its unplayed opening."""
        row = await asyncio.to_thread(self._forget_row, username, kind, title_id)
        if row and row["info_hash"] and row["state"] in AHEAD:
            await self._drop(row)

    async def remove_all(self, username: str, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            await self._drop(row)

    async def _entry_stream(self, entry: dict[str, Any], t: dict[str, Any]) -> dict[str, Any] | None:
        """Resolve the target file's stream info for ``entry``, picking the target (season, episode) in season packs
        rather than blindly inspecting the first unfinished file."""
        from app import partial, watch

        if entry["kind"] == "series" and entry.get("season") is not None and entry.get("episode") is not None:
            info_hash = entry.get("info_hash") or str(t.get("hash", "")).lower()
            files = await self.state.qbit.files(info_hash)
            target = watch.episode_file(files, int(entry["season"]), int(entry["episode"])) if files else None
            if target is not None:
                return await watch.file_stream(self.state, t, target, entry["username"])
        return await partial.stream_option(self.state, t, entry["username"], film=entry["kind"] == "movie")

    async def _drop(self, entry: dict[str, Any]) -> None:
        """Delete an opening with its data, unless someone has watched it since it was fetched."""
        torrents = []
        with contextlib.suppress(QbitError):
            torrents = await self.state.qbit.torrents()
        t = next((t for t in torrents if str(t.get("hash", "")).lower() == entry["info_hash"]), None)
        stream = None
        if t is not None:  # not listed yet (just added) cannot be playing: delete it anyway
            with contextlib.suppress(Exception):
                stream = await self._entry_stream(entry, t)
        if stream and await asyncio.to_thread(self._watched, int(stream["media"]["id"]), entry["created_at"]):
            return  # someone is watching it: an ordinary download now
        await self._remove(entry["username"], entry["info_hash"])

    def _watched(self, media_id: int, since: float) -> bool:
        """Is anyone streaming this file, or has anyone saved a position in it since ``since``?"""
        from app import health, transcode, vod

        if any(session.media_id == media_id for session in list(transcode._hls.values())):
            return True
        if any(session.media_id == media_id for session in list(vod._sessions.values())):
            return True
        if any(getattr(seat, "media_id", None) == media_id for seat in list(transcode._seats)):
            return True
        if health.direct_stream_active(media_id):
            return True
        with self.state.db.connect() as conn:
            return conn.execute(
                "SELECT 1 FROM user_playback WHERE media_id=? AND updated_at>? LIMIT 1", (media_id, since)
            ).fetchone() is not None

    def _flags(self, username: str) -> tuple[bool, bool]:
        """(openings, binge-ahead): the account's two opt-ins (day 38: each its own consent)."""
        with self.state.db.connect() as conn:
            row = conn.execute("SELECT enabled, binge FROM user_ready_ahead WHERE username=?", (username,)).fetchone()
        return bool(row and row["enabled"]), bool(row and row["binge"])

    def _wants(self, username: str, state: str, kind: str, title_id: str | None = None) -> bool:
        """Is this row still the account's choice? A whole episode only with binge-ahead on (or, next-ready, the
        account's Smart Auto-get yes for the show); an opening with openings on, or a series' opening binge-ahead fell
        back to (no room for the whole episode) with that same consent."""
        openings, binge = self._flags(username)
        if state in WHOLE:
            return binge or self._smart_yes(username, title_id)
        if openings:
            return True
        return kind == "series" and (binge or self._smart_yes(username, title_id))

    def _smart_yes(self, username: str, title_id: str | None) -> bool:
        """Next-ready: the account said yes to smart Auto-get for this show (its own Settings yes or the show's tick),
        under every rule smart Auto-get has (household switch, ratings level, "Not interested", the show's switch)."""
        smart = self._smart()
        return title_id is not None and smart is not None and smart.effective(username, title_id)

    def _smart_any(self, username: str) -> bool:
        """Next-ready: could the account's Smart Auto-get yes cover any show? (Cheap check before ``binge_target``.)"""
        smart = self._smart()
        return bool(smart is not None and smart.config()["enabled"]
                    and (smart.account(username)["on"] or smart.has_opt_in(username)))

    def _smart(self) -> Any:
        """Next-ready: the app's smart Auto-get service, read off the app state rather than imported. smartget
        imports follow (and this module), so importing it here made every importer of ready-ahead depend on follow
        and moved follow/smartget/caretaker into the full CI tier (desk #911 r1). ``main`` starts smartget with
        ready-ahead (qbit_automation), and ``smartget.service`` stores it as ``state._smartget``; None (not started,
        or the off switch) is no yes."""
        return getattr(self.state, "_smartget", None) if self.state.settings.next_ready else None

    def _fetching(self) -> bool:
        """An opening or a whole episode in flight: checked every TEND_INTERVAL (or sooner) rather than INTERVAL."""
        with self.state.db.connect() as conn:
            row = conn.execute("SELECT 1 FROM ready_ahead WHERE state IN ('fetching','whole','yielded') LIMIT 1")
            return row.fetchone() is not None

    async def _remove(self, username: str, info_hash: str) -> None:
        from app.attribution import record
        from app.routers.torrents import cancellable, cleanup_keeps_files, deleting_files, forget_files, unplaced

        with contextlib.suppress(Exception):
            listed = await self.state.qbit.torrents()
            raw = next((t for t in listed if str(t.get("hash", "")).lower() == info_hash), None)
            if not await asyncio.to_thread(cancellable, self.state, username, info_hash, raw):
                log.warning("ready-ahead left a download it did not start", extra={"info_hash": info_hash})
                return
            # Day 28: with its files only when nothing else has them (a copy on a library film's name owns the film)
            files = not (raw and await cleanup_keeps_files(self.state, raw, listed))
            async with deleting_files(self.state, raw, files=bool(raw and files)) as gone:
                await self.state.qbit.delete([info_hash], delete_files=files)
                unplaced(self.state, info_hash)  # day 37 round 4: gone, its name free at once
                if raw and files:
                    # Its files must not show up as playable library copies.
                    await asyncio.to_thread(forget_files, self.state, raw, gone)
            await asyncio.to_thread(record, self.state.db, username, "ready-ahead-removed", info_hash, info_hash)

    def _playback_active(self) -> bool:
        """True while any growing-file Gate read or active Get & play wait/race is running on the VPN tunnel."""
        now = time.monotonic()
        gate = getattr(self.state, "_partial_gate", None)
        if gate is not None and any(v > 0 for v in dict(getattr(gate, "_reading", {})).values()):
            return True
        waits: dict[str, dict[str, float]] = getattr(self.state, "_play_waits", None) or {}
        if any(until > now for entries in list(waits.values()) for until in entries.values()):
            return True
        races = getattr(self.state, "_races", None) or {}
        return any(not getattr(r, "ended", True) for r in list(races.values()))

    def _claimed(self, info_hash: str) -> bool:
        """Someone is playing or pressing Play on this very download: a Play wait listed it (by hash, or by the
        opaque id a member's answer shows), a race's press or partner is it, or the Gate reads one of its files.
        A whole episode binge-ahead fetched is theirs then, never held to YIELD_RATE (#581 review MUST: a TV or
        Android Play never sends /resume, so ``played`` alone missed it)."""
        from app.routers.torrents import opaque_id

        info_hash = info_hash.lower()
        gate = getattr(self.state, "_partial_gate", None)
        if gate is not None and gate.reading(info_hash):
            return True
        now = time.monotonic()
        ids = {info_hash, opaque_id(info_hash)}
        waits: dict[str, dict[str, float]] = getattr(self.state, "_play_waits", None) or {}
        if any(i in ids and until > now for entries in list(waits.values()) for i, until in list(entries.items())):
            return True
        races = getattr(self.state, "_races", None) or {}
        return any(not getattr(r, "ended", True) and (str(r.handle).lower() == info_hash or info_hash in
                                                       {str(d).lower() for d in r.copies})
                   for r in list(races.values()))

    def _greedy_warming(self, username: str, kind: str, title_id: str,
                        season: int | None, episode: int | None) -> bool:
        """True when this account's greedy layer is already warming or starting this exact title/episode."""
        layer = getattr(self.state, "_greedy", None)
        if layer is None:
            return False
        target = (kind, title_id, season, episode)
        warm = getattr(layer, "_warms", {}).get(username)
        if warm is not None and getattr(warm, "key", None) == target:
            return True
        token = getattr(layer, "_starting", {}).get(username)
        return token is not None and getattr(token, "key", None) == target

    # ------------------------------------------------------------------ worker
    async def run_forever(self, interval: float = INTERVAL) -> None:
        self._loop = asyncio.get_running_loop()
        started = time.monotonic()
        # An opening left fetching by a restart is checked at once: qBittorrent kept downloading meanwhile.
        await asyncio.sleep(MIN_TEND if await asyncio.to_thread(self._fetching) else STARTUP)
        last_fill = started + STARTUP - interval
        failing = False
        while True:
            # New openings are looked for every ``interval`` (or when poked); a fetching one is checked every
            # TEND_INTERVAL, or sooner on a fast swarm (``_soon``), so it is paused close to PRIME_BYTES.
            fill = self._poke.is_set() or self._fill_deferred or time.monotonic() - last_fill >= interval
            self._poke.clear()
            try:
                await self.run_once(fill=fill)
                failing = False
            except Exception:  # keep the background loop alive
                if not failing:  # once per outage (qBittorrent down), not every check
                    log.exception("ready-ahead run failed")
                failing = True
                self._soon = TEND_INTERVAL
            if fill and not self._fill_deferred:
                last_fill = time.monotonic()
            if await asyncio.to_thread(self._fetching):
                wait = self._soon
            elif self._fill_deferred:
                wait = min(interval, PLAYBACK_YIELD_RETRY)
            else:
                wait = interval - (time.monotonic() - last_fill)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._poke.wait(), max(1.0, wait))

    def _load_run_state(self) -> tuple[list[str], list[dict[str, Any]]]:
        with self.state.db.connect() as conn:
            # Next-ready: an account's Smart Auto-get yes is binge-ahead's consent for that show's next episode
            query = ("SELECT username FROM user_ready_ahead WHERE enabled=1 OR binge=1 UNION SELECT username"
                     " FROM smart_accounts WHERE enabled=1 UNION SELECT username FROM user_smart"
                     " WHERE chosen=1 AND enabled=1"
                     if self.state.settings.next_ready else
                     "SELECT username FROM user_ready_ahead WHERE enabled=1 OR binge=1")
            users = [r["username"] for r in conn.execute(query).fetchall()]
            entries = [dict(r) for r in conn.execute("SELECT * FROM ready_ahead").fetchall()]
        return users, entries

    async def run_once(self, fill: bool = True) -> None:
        self._loop = asyncio.get_running_loop()
        async with self._lock:
            users, entries = await asyncio.to_thread(self._load_run_state)
            if not users and not entries:
                self._fill_deferred = False
                return
            torrents = {str(t.get("hash", "")).lower(): t for t in await self.state.qbit.torrents()}
            self._soon = TEND_INTERVAL
            tracked = {e["info_hash"] for e in entries}
            self._missing = {h: at for h, at in self._missing.items() if h in tracked}  # rows gone since
            self._caption_retry = {h: at for h, at in self._caption_retry.items() if h in tracked}
            self.yielding = any(e["state"] in WHOLE for e in entries)
            for entry in entries:
                await self._tend(entry, torrents)
            held = await asyncio.to_thread(self._hashes, "yielded")
            for info_hash in self._trickled - held:  # its row went (removed, claimed): never left slowed
                await self._lift(info_hash)
            if fill:
                if self._playback_active():
                    self._fill_deferred = True
                    return
                self._fill_deferred = False
                for username in users:
                    await self._fill(username, torrents)

    async def _captions(self, entry: dict[str, Any], torrent: dict[str, Any]) -> None:
        """Only existing indexed bytes. Never select, resume, enlarge or probe a pack to find an episode."""
        from app import health
        from app.watch import download_path, library_episodes, torrent_files

        digest, now = entry["info_hash"], time.monotonic()
        if (entry["kind"] != "series" or not entry.get("season") or not entry.get("episode")
                or now < self._caption_retry.get(digest, 0) or self._playback_active()):
            return
        self._caption_retry[digest] = now + 60
        rel = download_path(torrent, self.state.settings.qbit_save_path)
        if not rel:
            return
        with contextlib.suppress(Exception):
            rows = await asyncio.to_thread(torrent_files, self.state.db, rel, entry["username"])
            for row in rows:
                season, episodes = library_episodes(row["rel_path"])
                if season == entry["season"] and entry["episode"] in episodes:
                    if worker := health.service(self.state).captions:
                        worker.offer(int(row["id"]), entry["username"], title_id=entry["title_id"])
                        if worker.find_ready:  # and its subtitles, before Next (day 45)
                            worker.find_ready(int(row["id"]), entry["username"], entry["title_id"],
                                              (season, entry["episode"]))
                    return

    async def _tend(self, entry: dict[str, Any], torrents: dict[str, dict[str, Any]]) -> None:
        key = (entry["username"], entry["kind"], entry["title_id"])
        now = time.time()
        t = torrents.get(entry["info_hash"] or "")
        if entry["state"] in ("failed", "done"):
            if now - entry["created_at"] > RETRY_AFTER:
                await asyncio.to_thread(self._delete, *key)
            elif entry["state"] == "done" and t and now - entry["created_at"] < 2 * INTERVAL:
                await self._captions(entry, t)  # a fast swarm can outrun the index
            return
        if t is None and entry["state"] in ("fetching", "whole") and now - entry["created_at"] < ADD_GRACE:
            return  # just added; qBittorrent may not list it yet
        if t is None:
            # A restarting qBittorrent lists its torrents as it loads them: an opening dropped then would download
            # in full once listed again, with nothing left to pause it.
            missing = self._missing.setdefault(entry["info_hash"] or "", time.monotonic())
            if time.monotonic() - missing >= ADD_GRACE:
                self._missing.pop(entry["info_hash"] or "", None)
                await asyncio.to_thread(self._delete, *key)  # removed in Downloads
            return
        self._missing.pop(entry["info_hash"], None)
        if float(t.get("progress", 0) or 0) >= 1:
            # Finished (a fast swarm can outrun the index): an ordinary library film now. Keep the row a day so
            # the title still finds its download by hash when the release name doesn't match the catalog.
            if entry["state"] in AHEAD:
                await asyncio.to_thread(self._set_state, *key, "done", now)
                await self._lift(entry["info_hash"])
                await self._captions(entry, t)
            return
        if entry["state"] == "primed" and not str(t.get("state", "")).startswith(("paused", "stopped")):
            await asyncio.to_thread(self._delete, *key)  # resumed from Downloads
            return
        who = entry["username"]
        wants = await asyncio.to_thread(self._wants, who, entry["state"], entry["kind"], entry["title_id"])
        if not wants or not ratings.allowed(self.state, who, entry["title_id"]):
            # Switched off while a run was adding it: remove it like the switch-off did the others. Day 36 review M4:
            # so is an opening above the person's ratings level (set or lowered since it was opened).
            await asyncio.to_thread(self._delete, *key)
            await self._drop(entry)
            return
        if entry["state"] in WHOLE:
            await self._tend_whole(entry, t, key, now)
            return
        self._whole_grew.pop(entry["info_hash"], None)  # cut to an opening: a whole state again starts a new clock
        if entry["state"] == "primed":
            return
        stream = None
        with contextlib.suppress(QbitError):
            stream = await self._entry_stream(entry, t)
        if stream and await asyncio.to_thread(self._watched, int(stream["media"]["id"]), entry["created_at"]):
            # Someone started watching it while it was fetching: never pause or delete it.
            await asyncio.to_thread(self._delete, *key)
            return
        if stream:
            if float(stream.get("fraction", 0) or 0) >= 1.0:
                await asyncio.to_thread(self._set_state, *key, "done", now)
                return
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
            await asyncio.to_thread(self._set_state, *key, "failed", now)

    async def _tend_whole(self, entry: dict[str, Any], t: dict[str, Any], key: tuple[str, str, str],
                          now: float) -> None:
        """Binge-ahead's whole next episode: done once its file is in; an ordinary download once someone watches it;
        an opening (``fetching``) without room on the disk for the rest; held to YIELD_RATE while a stream needs the
        tunnel, and at full speed again after CALM without one."""
        info_hash = entry["info_hash"]
        got = float(t.get("progress", 0) or 0) * int(t.get("size", 0) or 0)
        waiting = str(t.get("state", "")).startswith(("queued", "paused", "stopped"))  # qBittorrent's choice
        if (seen := self._whole_grew.get(info_hash)) is None or got != seen[0] or waiting:
            # ``_stuck``: when it last gained bytes. A recheck that lowers it, or a wait in qBittorrent's queue or
            # a pause, starts the clock again: neither is a swarm that gave up.
            self._whole_grew[info_hash] = (got, time.monotonic())
        if self._claimed(info_hash):
            # Someone presses Play on it or watches it: an ordinary download now, at full speed, never yielded again
            await asyncio.to_thread(self._delete, *key)
            await self._lift(info_hash, force=True)
            log.info("binge-ahead's next episode is being played: an ordinary download now",
                     extra={"info_hash": info_hash})
            return
        stream = None
        with contextlib.suppress(QbitError):
            stream = await self._entry_stream(entry, t)
        if stream and await asyncio.to_thread(self._watched, int(stream["media"]["id"]), entry["created_at"]):
            await asyncio.to_thread(self._delete, *key)  # someone is watching it: an ordinary download now
            await self._lift(info_hash, force=entry["state"] == "yielded")  # a limit set before a restart too
            return
        if stream and float(stream.get("fraction", 0) or 0) >= 1.0:
            await asyncio.to_thread(self._set_state, *key, "done", now)
            await self._lift(info_hash)
            await self._captions(entry, t)
            return
        if not await self._room(t):
            if await asyncio.to_thread(self._move, key, WHOLE, "fetching"):
                await self._lift(info_hash, force=entry["state"] == "yielded")
                log.info("binge-ahead kept only the opening: no room for the whole episode",
                         extra={"info_hash": info_hash})
            return
        calm = self._calm()
        if self._calm_from is None:  # a Play wait, race or growing-file read right now
            await self._yield(key, info_hash)
            return
        if entry["state"] == "yielded":
            if calm and await asyncio.to_thread(self._move, key, ("yielded",), "whole", now):
                await self._lift(info_hash, force=True)  # set before a restart too: the row says so
            return
        total = float(t.get("progress", 0) or 0) * int(t.get("size", 0) or 0)
        if now - entry["created_at"] > FETCH_TIMEOUT and total < PRIME_BYTES:
            # Not even an opening's worth in FETCH_TIMEOUT at full speed (a dead swarm): gone, as an opening goes
            await self._drop(entry)
            await asyncio.to_thread(self._set_state, *key, "failed", now)

    def _calm(self) -> bool:
        """No Play wait, race or growing-file read for CALM. ``_calm_from`` is None while one runs."""
        now = time.monotonic()
        if self._playback_active():
            self._calm_from = None
            return False
        if self._calm_from is None:
            self._calm_from = now
        return now - self._calm_from >= CALM

    async def _room(self, t: dict[str, Any]) -> bool:
        """Room for the rest of a whole episode: the disk guard isn't low or holding it, and the volume keeps
        ``min_free_bytes`` + RESERVE_BYTES free after what is left of it."""
        from app import diskguard

        guard = diskguard.service(self.state)
        info_hash = str(t.get("hash", "")).lower()
        if guard.low or info_hash in guard.paused | guard.full | guard.engine_paused:
            return False
        left = int(t.get("amount_left") or (1 - float(t.get("progress", 0) or 0)) * int(t.get("size", 0) or 0))
        s = self.state.settings
        return await asyncio.to_thread(has_free_space, s.downloads_dir, s.min_free_bytes + RESERVE_BYTES + left)

    async def _yield(self, key: tuple[str, str, str], info_hash: str) -> None:
        """Hold a whole episode to YIELD_RATE. Claimed in SQLite first, like ``_prime``: a Play that claims it meanwhile
        (``played``) gets the limit lifted, here or by ``unthrottle``, never left slowed."""
        if not await asyncio.to_thread(self._move, key, ("whole",), "yielded"):
            return
        self._trickled.add(info_hash)
        try:
            with contextlib.suppress(QbitError):  # not held: CALM moves it back to whole and lifts nothing harmful
                await self.state.qbit.set_download_limit([info_hash], YIELD_RATE)
        finally:
            if not await asyncio.to_thread(self._in_state, key, "yielded"):
                await self._lift(info_hash, force=True)

    async def _whole_from(self, key: tuple[str, str, str], entry: dict[str, Any],
                          torrents: dict[str, dict[str, Any]]) -> None:
        """The opening of the episode the account is about to reach (fetching or primed) is fetched whole from now."""
        t = torrents.get(entry["info_hash"] or "")
        if t is None or float(t.get("progress", 0) or 0) >= 1 or self._claimed(entry["info_hash"]):
            return  # being played: Play's own download, not binge-ahead's to hold back
        if not await self._room(t):
            return
        if await asyncio.to_thread(self._move, key, ("fetching", "primed"), "whole", time.time()):
            self.yielding = True
            if entry["state"] == "primed":
                await self.state.qbit.resume([entry["info_hash"]])
            log.info("binge-ahead fetches the next episode whole", extra={"info_hash": entry["info_hash"]})

    async def _prime(self, key: tuple[str, str, str], info_hash: str) -> bool:
        """Atomically claim ``primed`` in SQLite BEFORE calling ``qbit.pause()`` so a torrent Play already claimed
        is never paused (which would drop all peers for ~60 s). If Play claims it while pause is in flight, resume."""
        primed = await asyncio.to_thread(self._mark_primed, key)
        if not primed:
            return False
        try:
            await self.state.qbit.pause([info_hash])
        except BaseException:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self._unmark_primed, key)
            raise
        if not await asyncio.to_thread(self._is_primed, key):
            await self.state.qbit.resume([info_hash])
            return False
        return True

    def _mark_primed(self, key: tuple[str, str, str]) -> int:
        """Primed only if still fetching: 0 when Play claimed it meanwhile."""
        with self.state.db.connect() as conn:
            return conn.execute(
                "UPDATE ready_ahead SET state='primed' WHERE username=? AND kind=? AND title_id=? AND state='fetching'",
                key,
            ).rowcount

    def _unmark_primed(self, key: tuple[str, str, str]) -> None:
        with self.state.db.connect() as conn:
            conn.execute(
                "UPDATE ready_ahead SET state='fetching' WHERE username=? AND kind=? AND title_id=? AND state='primed'",
                key,
            )

    def _is_primed(self, key: tuple[str, str, str]) -> bool:
        with self.state.db.connect() as conn:
            return conn.execute(
                "SELECT 1 FROM ready_ahead WHERE username=? AND kind=? AND title_id=? AND state='primed' LIMIT 1",
                key,
            ).fetchone() is not None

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

    def _stuck(self, info_hash: str | None) -> bool:
        """A whole next episode that gained no byte in STUCK_AFTER (``_tend_whole`` notes when it last grew). Not yet
        seen since a start: not stuck, so the clock starts again after a restart."""
        seen = self._whole_grew.get(info_hash or "")
        return seen is not None and time.monotonic() - seen[1] >= STUCK_AFTER

    def _load_fill_state(self, username: str) -> tuple[dict[tuple[str, str], dict[str, Any]], int]:
        with self.state.db.connect() as conn:
            rows = {(r["kind"], r["title_id"]): dict(r) for r in conn.execute(
                "SELECT * FROM ready_ahead WHERE username=?", (username,)).fetchall()}
            fetching = int(conn.execute(  # a whole episode in flight counts: openings wait for it
                "SELECT COUNT(*) FROM ready_ahead WHERE state IN ('fetching','whole','yielded')").fetchone()[0])
        return rows, fetching

    async def _fill(self, username: str, torrents: dict[str, dict[str, Any]]) -> None:
        from app.routers.torrents import record_submission, select_files

        if self._playback_active():
            self._fill_deferred = True
            return
        rows, fetching = await asyncio.to_thread(self._load_fill_state, username)
        for gone in [h for h in self._whole_grew if h not in torrents]:
            del self._whole_grew[gone]  # removed in Downloads, or never listed: nothing left to watch
        openings, binge_on = await asyncio.to_thread(self._flags, username)
        active = sum(1 for r in rows.values() if r["state"] in ("fetching", "primed"))
        # One opening at a time across accounts, so fetch-ahead never fills qBittorrent's active slots. Day 38: no
        # openings without their opt-in, and no whole episode without binge-ahead's (each its own consent).
        budget = min(NEW_PER_RUN, PER_ACCOUNT - active, FETCHING_MAX - fetching) if openings else 0
        s = self.state.settings
        smart = await asyncio.to_thread(self._smart_any, username)
        binge = await self.binge_target(username) if binge_on or smart else None
        if binge is not None and not binge_on and not await asyncio.to_thread(self._smart_yes, username, binge[0]):
            binge = None  # next-ready: Smart said yes to other shows, not this one
        if budget <= 0 and binge is None:
            return
        found_candidates = await self.candidates(username)
        if binge is not None and not any((t.id, se, ep) == binge for t, se, ep in found_candidates):
            # Next-ready: reached BINGE_FROM in, before ``candidates`` (halfway) lists it
            with contextlib.suppress(Exception):
                title = await self.state.entertainment.detail("series", binge[0])
                found_candidates = [*ratings.only(self.state, username, [(title, *binge[1:])], lambda c: c[0].id),
                                    *(c for c in found_candidates if c[0].id != binge[0])]
        for title, season, episode in found_candidates:
            if self._playback_active():
                self._fill_deferred = True
                return
            if not await asyncio.to_thread(has_free_space, s.downloads_dir, s.min_free_bytes + RESERVE_BYTES):
                return
            # Binge-ahead: the episode after the one being watched now is fetched whole, whatever openings are in
            # flight (FETCHING_MAX is the openings' limit; one whole episode per account, the series being watched)
            whole = binge == (title.id, season, episode)
            if whole and any(r["state"] in WHOLE and not self._stuck(r["info_hash"])
                             for k, r in rows.items() if k != (title.kind, title.id)):
                # One unfinished next episode per person (lead 12-24): hopping between shows must not fill the
                # drive. The other show's is never deleted to make room; this one waits until that one is done, or
                # has had no byte in for STUCK_AFTER (no peers, an error): a stuck one doesn't block the rest.
                whole = False
            if budget <= 0 and not whole:
                continue
            existing = rows.get((title.kind, title.id))
            if existing:
                same = (existing["season"], existing["episode"]) == (season, episode)
                if same and whole and existing["state"] in ("fetching", "primed"):
                    await self._whole_from((username, title.kind, title.id), existing, torrents)
                    budget = 0  # openings wait for the whole episode (``_load_fill_state`` counts it)
                    continue
                if same or existing["state"] == "failed":
                    continue
                # The series moved on: its old opening was never played.
                await self.forget(username, title.kind, title.id)
            if self._greedy_warming(username, title.kind, title.id, season, episode):
                continue
            # One episode, one start: smart Auto-get may be searching for, or have just added, this very episode
            eps = (episode,) if season is not None and episode is not None else ()
            if eps and not episode_claims.claim(self.state, "ready-ahead", title.id, season, eps):
                continue
            added = None
            try:
                if await self._have(username, title, season, episode, torrents):
                    continue
                try:
                    found = await asyncio.wait_for(self.state.releases.find(title, season, episode), SEARCH_TIMEOUT)
                    # Re-check after the potentially 120 s release search before adding to qBittorrent.
                    if self._playback_active():
                        self._fill_deferred = True
                        return
                    if self._greedy_warming(username, title.kind, title.id, season, episode):
                        continue
                    copies = well_shared(found)
                    if whole and not binge_on and smart:
                        # Next-ready on a Smart-only yes: Smart's own size cap an episode (desk #911 r1)
                        pf = await asyncio.to_thread(self._smart()._pseudo_follow, username, title.id)
                        copies = [r for r in copies
                                  if not r.get("size_bytes") or int(r["size_bytes"]) <= pf["max_bytes"]]
                    added = await _add_free(self.state, copies)
                except Exception as exc:  # noqa: BLE001 - a failed candidate must not stop the others
                    log.info("ready-ahead skipped", extra={"title": title.id, "reason": str(exc)[:200]})
                    await asyncio.to_thread(self._upsert, username, title.kind, title.id, season, episode, None,
                                            "failed")
                    continue
            finally:
                if eps:
                    episode_claims.release(self.state, "ready-ahead", title.id, season, eps, added is not None)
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
                await asyncio.to_thread(self._upsert, username, title.kind, title.id, season, episode,
                                        added.info_hash.lower(), "done")
                continue
            await asyncio.to_thread(self._upsert, username, title.kind, title.id, season, episode,
                                    added.info_hash.lower(), "whole" if whole else "fetching")
            if whole:
                self.yielding = True  # a Play wait from now on pokes the service (``watch.note_play_wait``)
                log.info("binge-ahead fetches the next episode whole", extra={"info_hash": added.info_hash.lower()})
            self._soon = MIN_TEND  # its speed is not known yet
            if not await asyncio.to_thread(self._still_wanted, username, title, whole):
                # Switched off or removed from My List during the search: undo it now.
                await self.forget(username, title.kind, title.id)
                continue
            budget = 0 if whole else budget - 1
            if budget <= 0 and binge is None:
                return

    def _still_wanted(self, username: str, title: Any, whole: bool = False) -> bool:
        if not self._wants(username, WHOLE[0] if whole else "fetching", title.kind, title.id):
            return False
        if not ratings.allowed(self.state, username, title.id):
            return False  # day 36 review M4: nothing opened ahead above the person's ratings level
        if title.kind == "series":
            return True  # a next episode does not depend on My List
        with self.state.db.connect() as conn:
            return conn.execute("SELECT 1 FROM user_watchlist WHERE username=? AND kind=? AND title_id=?",
                                (username, title.kind, title.id)).fetchone() is not None

    async def _have(self, username: str, title: Any, season: int | None, episode: int | None,
                    torrents: dict[str, dict[str, Any]]) -> bool:
        """Already in the library, downloading (with the target episode actually selected in cut-down season packs),
        or already warming in this account's greedy layer."""
        from app.routers.torrents import opaque_id
        from app.watch import availability, episode_file, parked

        if self._greedy_warming(username, title.kind, title.id, season, episode):
            return True
        avail = await availability(self.state, title, set(), username)
        if season is None:
            return bool(avail["local"] or avail["downloads"])

        def covers_local(item: dict[str, Any]) -> bool:
            if item.get("episodes"):
                return item.get("season") == season and episode in item["episodes"]
            return season in (item.get("seasons") or [])

        if any(covers_local(m) for m in avail["local"]):
            from app import health

            for item in avail["local"]:
                if item.get("season") == season and episode in (item.get("episodes") or []):
                    if worker := health.service(self.state).captions:
                        worker.offer(item["media"]["id"], username, title_id=title.id)
                        if worker.find_ready:  # and its subtitles, before Next (day 45)
                            worker.find_ready(item["media"]["id"], username, title.id, (season, episode))
                    break
            return True
        opaque_map: dict[str, str] | None = None
        for d in avail["downloads"]:
            if d.get("episodes"):
                if d.get("season") == season and episode in d["episodes"]:
                    return True
                continue
            if season not in (d.get("seasons") or []):
                continue
            raw_hash = str(d.get("hash") or "").lower()
            digest = raw_hash
            if digest and digest not in torrents and raw_hash.startswith("r"):
                if opaque_map is None:
                    opaque_map = {opaque_id(h): h for h in torrents}
                digest = opaque_map.get(raw_hash, "")
            if digest and digest in torrents:
                try:
                    files = await self.state.qbit.files(digest)
                except QbitError:
                    files = []
                if files:
                    ep_file = episode_file(files, season, int(episode)) if episode is not None else None
                    if ep_file is None:
                        continue  # pack doesn't contain this episode
                    if int(ep_file.get("priority", 1) or 0) > 0 or float(ep_file.get("progress", 0) or 0) >= 1:
                        return True
                    continue  # cut-down pack: target episode is deselected (priority 0)
                if not parked(torrents[digest]):
                    return True
                continue
            stream_eps = (d.get("stream") or {}).get("episodes") or []
            if any(e.get("season") == season and e.get("episode") == episode for e in stream_eps):
                return True
        return False

    def _load_candidates_rows(self, username: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        with self.state.db.connect() as conn:
            recent = [dict(r) for r in conn.execute(
                "SELECT media.*, p.position, p.duration, p.updated_at AS watched_at FROM user_playback p "
                "JOIN media ON media.id=p.media_id "
                "WHERE p.username=? AND p.position > 5 ORDER BY p.updated_at DESC LIMIT 20",
                (username,),
            ).fetchall()]
            saved = [dict(r) for r in conn.execute(
                "SELECT kind, title_id FROM user_watchlist WHERE username=? ORDER BY added_at DESC LIMIT 20",
                (username,),
            ).fetchall()]
        return recent, saved

    async def candidates(self, username: str) -> list[tuple[Any, int | None, int | None]]:
        """(title, season, episode) in the order they are likely to be played."""
        from app import display
        from app.routers.library import cached_titles
        from app.watch import row_match, target_for

        catalog = self.state.entertainment
        out: list[tuple[Any, int | None, int | None]] = []
        seen: set[tuple[str, str]] = set()
        recent, saved = await asyncio.to_thread(self._load_candidates_rows, username)
        cached = await asyncio.to_thread(cached_titles, self.state)
        for row in recent:
            if not _past_halfway(float(row.get("position") or 0), float(row.get("duration") or 0)):
                continue
            with contextlib.suppress(Exception):
                named = await display.describe(self.state, row, cached)
                if named.get("kind") != "series" or ("series", named["title_id"]) in seen:
                    continue
                seen.add(("series", named["title_id"]))
                title = await catalog.detail("series", named["title_id"])
                match = row_match(row, target_for(title))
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
        # Day 36 review M4 (docs/PARENTAL.md): nothing above the person's ratings level is opened ahead
        return ratings.only(self.state, username, out, lambda c: c[0].id)[: PER_ACCOUNT * 2]

    async def binge_target(self, username: str) -> tuple[str, int, int] | None:
        """Binge-ahead's episode: (title id, season, episode) after the one this account's latest save is in, when that
        save is under BINGE_WINDOW old and BINGE_FROM in (next-ready; else past halfway): it is watching now. Fetched
        whole only as one of ``candidates`` (``_fill`` adds it, under the ratings rule, before halfway lists it)."""
        from app import display
        from app.routers.library import cached_titles
        from app.watch import row_match, target_for

        recent, _saved = await asyncio.to_thread(self._load_candidates_rows, username)
        row = recent[0] if recent else None
        if (row is None or time.time() - float(row.get("watched_at") or 0) >= BINGE_WINDOW
                or not _binge_started(float(row.get("position") or 0), float(row.get("duration") or 0),
                                      self.state.settings.next_ready)):
            return None
        with contextlib.suppress(Exception):
            named = await display.describe(self.state, row, await asyncio.to_thread(cached_titles, self.state))
            if named.get("kind") != "series":
                return None
            title = await self.state.entertainment.detail("series", named["title_id"])
            match = row_match(row, target_for(title))
            if match and match.seasons and match.episodes and match.seasons[0] > 0:  # a special: no next
                later = [e for e in _aired(title) if e > (match.seasons[0], match.episodes[-1])]
                if later:
                    return (title.id, *later[0])
        return None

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

    def _move(self, key: tuple[str, str, str], from_states: tuple[str, ...], to_state: str,
              created_at: float | None = None) -> int:
        """Atomically: ``to_state`` only from one of ``from_states`` (0 when Play claimed the row meanwhile)."""
        with self.state.db.connect() as conn:
            return conn.execute(
                f"UPDATE ready_ahead SET state=?, created_at=COALESCE(?, created_at) WHERE username=? AND kind=? "  # noqa: S608
                f"AND title_id=? AND state IN ({','.join('?' * len(from_states))})",
                (to_state, created_at, *key, *from_states),
            ).rowcount

    def _in_state(self, key: tuple[str, str, str], state: str) -> bool:
        with self.state.db.connect() as conn:
            return conn.execute("SELECT 1 FROM ready_ahead WHERE username=? AND kind=? AND title_id=? AND state=?",
                                (*key, state)).fetchone() is not None

    def _hashes(self, state: str) -> set[str]:
        with self.state.db.connect() as conn:
            return {r[0] for r in conn.execute("SELECT info_hash FROM ready_ahead WHERE state=? AND info_hash IS NOT "
                                               "NULL", (state,)).fetchall()}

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
