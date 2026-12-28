"""Follow a show: its new episodes download by themselves and show up as new.

An account follows a series from its title page, which records its rights acknowledgement, and picks a quality
(720p, 1080p or 4K, plus an optional size cap per episode). Every ``INTERVAL`` the service reads each followed
show's episode list from the catalog. Each aired episode that is neither in the library nor downloading gets the
best matching release, added the way Play adds one (``add_result``: sequential, audited as kind ``follow``).

Which episodes: those that air on or after the day of the follow. "Get missing episodes" (``backfill``) adds the
ones that aired before. In a backfill, a finished season with none of its episodes in the library is fetched as one
season pack when a well-shared one exists, otherwise episode by episode. Episodes airing after the follow go
before back-catalog ones, across all shows.

Limits and back-off: ``MAX_ACTIVE`` follow downloads in flight across all accounts, ``SEARCHES_PER_RUN`` lookups
per pass, and the downloads volume keeps ``min_free_bytes`` plus ``RESERVE_BYTES`` free. An episode with no
acceptable copy is retried after ``BACKOFF`` (1, 3, 6, 12, then every 24 hours). A follow download removed in
Downloads, or an episode file deleted from the library, is never fetched again automatically (``removed``). A
download of ours with no progress after ``STALL_AFTER`` is deleted and a different copy is tried later.
"Get missing episodes" clears both, because it is an explicit request.

When several accounts follow a show, the earliest follow's quality choice is used.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from app import ratings
from app.qbit import QbitError, QbitUnavailable
from app.readyahead import RESERVE_BYTES, WELL_SHARED
from app.releases import RESOLUTION_PREFERENCE, original_language
from app.storage import has_free_space

log = logging.getLogger("clearstream.follow")

QUALITIES = {"720": "720p", "1080": "1080p", "2160": "4K"}
INTERVAL = 1800.0
TEND_INTERVAL = 60.0  # while follow downloads are in flight: notice finished/removed ones quickly
MAX_ACTIVE = 2  # follow downloads in flight, all accounts together
SEARCHES_PER_RUN = 6
SEARCH_TIMEOUT = 120.0
BACKOFF = (3600.0, 3 * 3600.0, 6 * 3600.0, 12 * 3600.0, 24 * 3600.0)
STALL_AFTER = 2 * 86400.0
STALL_PROGRESS = 0.02
ADD_GRACE = 120.0  # qBittorrent may not list a just-added download yet
NEW_DAYS = 30  # how long an unwatched arrival stays in "New episodes"
STARTED = 5.0  # seconds watched after which an episode is no longer new
CONTINUE_WAIT = 5.0  # seconds Home's New episodes waits for Continue watching's read before listing a show anyway


def backoff(attempts: int) -> float:
    return BACKOFF[min(max(attempts, 1), len(BACKOFF)) - 1]


def follow_day(created_at: float) -> str:
    return datetime.fromtimestamp(created_at, timezone.utc).date().isoformat()


def wants(episode: dict[str, Any], follows: list[dict[str, Any]], *, backfill: bool = True) -> bool:
    """Is this episode one the follows ask for? ``backfill=False`` counts only episodes airing after a follow."""
    released = str(episode.get("released") or "")[:10]
    return any(
        (backfill and f["backfill"]) or (bool(released) and released >= follow_day(f["created_at"])) for f in follows
    )


def pick_release(
    found: dict[str, Any],
    quality: str,
    max_bytes: int | None,
    *,
    country: str = "",
    skip: set[str] | frozenset[str] = frozenset(),
    episodes: int = 1,
    packs: bool = False,
    fits: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, Any] | None:
    """The copy to fetch: the preferred quality first, then the release picker's usual order (4K only when asked
    for). Within a quality, the picker's own order (watchable language, well shared, smallest). Like ready-ahead:
    only well-shared copies, never one whose year differs (maybe a remake)."""
    original = original_language(country)
    tiers = {c["tier"]: c for c in found.get("packs" if packs else "choices", [])}
    order = [quality, *(t for t in RESOLUTION_PREFERENCE if t not in (quality, "2160"))]
    limit = max_bytes * episodes if max_bytes else None
    for tier in order:
        choice = tiers.get(tier)
        if not choice:
            continue
        for r in (choice["release"], *choice.get("alternates", [])):
            if not (r.get("torrent_url") or r.get("magnet_url")) or r.get("key") in skip:
                continue
            if r.get("availability", {}).get("level") not in WELL_SHARED:
                continue
            if r.get("manual_only") or r.get("confidence", {}).get("year_differs"):
                continue
            if not (r.get("english", True) or (original and original in r.get("languages", []))):
                continue
            if limit and r.get("size_bytes") and r["size_bytes"] > limit:
                continue
            if fits and not fits(r):
                continue
            return dict(r)
    return None


def _covers(download: dict[str, Any], season: int, episode: int) -> bool:
    if download["episodes"]:
        return bool(download["season"] == season and episode in download["episodes"])
    return not download["seasons"] or season in download["seasons"]


class _ListUnavailable(QbitUnavailable):
    """The opening snapshot failed before this pass could change any download."""


class FollowService:
    def __init__(self, state: Any) -> None:
        self.state = state
        self._poke = asyncio.Event()
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ follows
    def follows(self, username: str | None = None) -> list[dict[str, Any]]:
        with self.state.db.connect() as conn:
            if username is None:
                rows = conn.execute("SELECT * FROM user_follows ORDER BY created_at").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM user_follows WHERE username=? ORDER BY created_at DESC", (username,)
                ).fetchall()
        return [dict(r) for r in rows]

    def get(self, username: str, title_id: str) -> dict[str, Any] | None:
        with self.state.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM user_follows WHERE username=? AND title_id=?", (username, title_id)
            ).fetchone()
        return dict(row) if row else None

    def follow(self, username: str, title: Any, quality: str, max_bytes: int | None) -> dict[str, Any]:
        """Follow, or change the quality of an existing follow (its start day stays)."""
        with self.state.db.connect() as conn:
            conn.execute(
                "INSERT INTO user_follows(username, title_id, title, poster, quality, max_bytes, created_at) "
                "VALUES(?,?,?,?,?,?,?) ON CONFLICT(username, title_id) DO UPDATE SET title=excluded.title, "
                "poster=excluded.poster, quality=excluded.quality, max_bytes=excluded.max_bytes",
                (username, title.id, title.title, title.poster, quality, max_bytes, time.time()),
            )
        self.poke()
        return self.get(username, title.id) or {}

    def unfollow(self, username: str, title_id: str) -> bool:
        """Downloads already started keep going; nothing new is fetched for this account."""
        with self.state.db.connect() as conn:
            removed: int = conn.execute(
                "DELETE FROM user_follows WHERE username=? AND title_id=?", (username, title_id)
            ).rowcount
        return removed > 0

    def get_missing(self, username: str, title_id: str) -> bool:
        """Also fetch episodes that aired before the follow, including ones removed or not found earlier."""
        with self.state.db.connect() as conn:
            changed: int = conn.execute(
                "UPDATE user_follows SET backfill=1 WHERE username=? AND title_id=?", (username, title_id)
            ).rowcount
            if changed:
                conn.execute("DELETE FROM follow_grabs WHERE title_id=? AND state != 'queued'", (title_id,))
        if changed:
            self.poke()
        return changed > 0

    def grabs(self, title_id: str | None = None) -> list[dict[str, Any]]:
        with self.state.db.connect() as conn:
            if title_id is None:
                rows = conn.execute("SELECT * FROM follow_grabs").fetchall()
            else:
                rows = conn.execute("SELECT * FROM follow_grabs WHERE title_id=?", (title_id,)).fetchall()
        return [dict(r) for r in rows]

    def poke(self) -> None:
        self._poke.set()

    async def new_episodes(self, username: str, title_id: str | None = None,
                           limit: int | None = 30) -> list[dict[str, Any]]:
        """Followed shows' episodes that arrived since the follow (within ``NEW_DAYS``) and this account
        hasn't started. Newest arrival first, at most ``limit`` (None: all)."""
        from app.watch import finished_files, owned_copies, target_for, unfinished_local

        follows = [f for f in await asyncio.to_thread(self.follows, username)
                   if title_id is None or f["title_id"] == title_id]
        if not follows:
            return []
        torrents: list[dict[str, Any]] = []
        with contextlib.suppress(QbitError):
            torrents = await self.state.qbit.torrents()
        save_root = self.state.settings.qbit_save_path
        now = time.time()
        out: dict[tuple[str, int, int], dict[str, Any]] = {}
        for f in follows:
            try:
                title = await self.state.entertainment.detail("series", f["title_id"])
            except Exception:  # noqa: BLE001 - one show's metadata outage must not hide the others
                log.info("new episodes skipped a show", extra={"title": f["title_id"]})
                continue
            # round 3 of #1053: qBittorrent's word first, so an episode complete in a pack still fetching others
            # isn't left out as unfinished before the check below sees it
            local, _unfinished, _hidden = await owned_copies(self.state, title, target_for(title), username, torrents)
            cutoff = max(f["created_at"], now - NEW_DAYS * 86400)
            names = {(e.season, e.episode): e.title for e in title.episodes}
            # A new episode complete in a pack that fetches another counts (round 5); cached per download.
            done = await finished_files(self.state, torrents, {
                m["media"]["rel_path"] for m in local
                if m["root_index"] == 0 and (m["position"] or 0) <= STARTED and m["media"]["mtime"] >= cutoff})
            for m in local:
                media = m["media"]
                if not m["season"] or not m["episodes"] or (m["position"] or 0) > STARTED or media["mtime"] < cutoff:
                    continue
                key = (title.id, m["season"], m["episodes"][0])
                if key in out:
                    continue  # local_matches lists the largest copy of an episode first
                if unfinished_local({"root_index": m["root_index"], "rel_path": media["rel_path"]}, torrents,
                                    save_root, done):
                    continue
                out[key] = {
                    "title_id": title.id, "title": title.title, "poster": title.poster, "backdrop": title.backdrop,
                    "season": m["season"], "episode": m["episodes"][0],
                    "episode_title": names.get((m["season"], m["episodes"][0]), ""),
                    "media": media, "arrived_at": media["mtime"],
                }
        return sorted(out.values(), key=lambda e: -e["arrived_at"])[:limit]

    async def new_shows(self, username: str) -> list[dict[str, Any]]:
        """Home's New episodes: one entry per followed show, never one per episode (a season pack landing was a row
        of the same picture). ``count`` and ``words`` (say "6 new episodes", plus the range when it is one run),
        the show's art and the FIRST new episode (``season``, ``episode``, ``episode_title``, ``media``): the next one
        this account hasn't started.
        ``in_continue``: the show is already in this account's Continue watching, so Home leaves it out of the row
        and hints on that card instead. Newest arrival first, at most 30 shows."""
        eps: dict[str, list[dict[str, Any]]] = {}
        for e in await self.new_episodes(username, limit=None):
            eps.setdefault(e["title_id"], []).append(e)
        seen = await self._continuing(username) if eps else set()
        out = []
        for title_id, group in eps.items():
            group.sort(key=lambda e: (e["season"], e["episode"]))
            first, last = group[0], group[-1]
            if len(group) == 1:
                title = f" · {first['episode_title']}" if first["episode_title"] else ""
                words = f"S{first['season']} E{first['episode']}{title}"
            else:
                words = f"{len(group)} new episodes"
                if first["season"] == last["season"] and last["episode"] - first["episode"] + 1 == len(group):
                    words += f" · S{first['season']} E{first['episode']}–E{last['episode']}"
            out.append({
                "title_id": title_id, "title": first["title"], "poster": first["poster"], "backdrop": first["backdrop"],
                "count": len(group), "season": first["season"], "episode": first["episode"],
                "episode_title": first["episode_title"], "media": first["media"], "words": words,
                "arrived_at": max(e["arrived_at"] for e in group), "in_continue": title_id in seen,
            })
        return sorted(out, key=lambda s: -s["arrived_at"])[:30]

    async def _continuing(self, username: str) -> set[str]:
        """The shows in this account's Continue watching (its resume cards and its next-up entries). The web asks
        both at once (Home's own call reuses a finished read for a few seconds), so this shares Continue's own
        read; if that is slow or fails the row is listed in full (a duplicate card for a moment beats a missing
        row)."""
        from app.routers.playback import WATCHING_REUSE_SECONDS, _watching

        try:
            items, ups = await asyncio.wait_for(
                _watching(self.state, username, reuse=WATCHING_REUSE_SECONDS), CONTINUE_WAIT)
        except Exception as exc:  # noqa: BLE001 - Continue watching's trouble must not hide New episodes
            log.info("new episodes couldn't read continue watching", extra={"error": repr(exc)[:200]})
            return set()
        shows = {str(i.display["title_id"]) for i in items
                 if i.display and i.display.get("kind") == "series" and i.display.get("title_id")}
        return shows | {str(u.title["id"]) for u in ups if u.title.get("id")}

    # ------------------------------------------------------------------ worker
    async def run_forever(self, interval: float = INTERVAL) -> None:
        await asyncio.sleep(45)  # let the app (and ready-ahead) finish starting
        last_fill = -interval
        retry_fill = False
        while True:
            retrying, retry_fill = retry_fill, False
            fill = retrying or self._poke.is_set() or time.monotonic() - last_fill >= interval
            self._poke.clear()
            try:
                await self.run_once(fill=fill)
            except _ListUnavailable:
                # Retry a full pass once, outside the lock. A normal tending pass already runs every minute.
                if fill and not retrying and interval > TEND_INTERVAL:
                    retry_fill = True
                    log.warning("follow list unavailable, retrying in %s seconds", TEND_INTERVAL)
                else:
                    log.exception("follow pass failed")
            except Exception:  # keep the background loop alive
                log.exception("follow pass failed")
            if fill:
                last_fill = time.monotonic()
            active = await asyncio.to_thread(self._active)
            wait = TEND_INTERVAL if active or retry_fill else interval - (time.monotonic() - last_fill)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._poke.wait(), max(1.0, wait))

    async def run_once(self, fill: bool = True) -> None:
        async with self._lock:
            # Day 36 review M4 (docs/PARENTAL.md): a person's follow of a show above their ratings level (or unrated) is
            # paused: nothing is searched or fetched for it while the level stands; raising the level resumes it.
            follows = [f for f in await asyncio.to_thread(self.follows)
                       if ratings.allowed(self.state, f["username"], f["title_id"])]
            if not follows and not await asyncio.to_thread(self._active):
                return
            try:
                snapshot = await self.state.qbit.torrents()
            except QbitUnavailable as exc:
                raise _ListUnavailable("follow download list unavailable") from exc
            torrents = {str(t.get("hash", "")).lower(): t for t in snapshot}
            await self._tend(torrents)
            if not fill or not follows:
                return
            shows: dict[str, list[dict[str, Any]]] = {}
            for f in follows:  # earliest follow first: it decides the quality
                shows.setdefault(f["title_id"], []).append(f)
            contexts = []
            for title_id, show_follows in shows.items():
                ctx = await self._context(title_id, show_follows)
                if ctx is not None:
                    contexts.append(ctx)
            budget = {"searches": SEARCHES_PER_RUN}
            # Episodes airing after a follow go first, for every show, before any back-catalog.
            for backfill in (False, True):
                for ctx in contexts:
                    if not await self._fill(ctx, budget, backfill=backfill):
                        return

    def _active(self) -> int:
        with self.state.db.connect() as conn:
            return int(conn.execute(
                "SELECT COUNT(DISTINCT info_hash) FROM follow_grabs WHERE state='queued'").fetchone()[0])

    def _queued(self) -> list[dict[str, Any]]:
        with self.state.db.connect() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT info_hash, MIN(created_at) AS created_at, username, release_key FROM follow_grabs "
                "WHERE state='queued' AND info_hash IS NOT NULL GROUP BY info_hash").fetchall()]

    async def _tend(self, torrents: dict[str, dict[str, Any]]) -> None:
        rows = await asyncio.to_thread(self._queued)  # this loop runs on the event loop: no DB waits on it
        now = time.time()
        for row in rows:
            digest = row["info_hash"]
            t = torrents.get(digest)
            if t is None:
                if now - row["created_at"] >= ADD_GRACE:
                    # Removed in Downloads: never fetched again automatically.
                    await asyncio.to_thread(self._set_hash, digest, "removed")
                    log.info("follow download was removed", extra={"info_hash": digest})
                continue
            progress = float(t.get("progress", 0) or 0)
            if progress >= 1:
                await asyncio.to_thread(self._set_hash, digest, "done")
                self.state.indexer.scan_soon()  # so it shows up as new without waiting for the next scan
                continue
            if (now - row["created_at"] > STALL_AFTER and progress < STALL_PROGRESS
                    and await asyncio.to_thread(self._ours, digest)):
                await self._drop_stalled(row, t, list(torrents.values()))

    def _ours(self, info_hash: str) -> bool:
        """Did the follow service add this download (the latest real add of it, not a join)?"""
        with self.state.db.connect() as conn:
            last = conn.execute(
                "SELECT kind FROM submissions WHERE lower(info_hash)=? AND kind != 'joined' "
                "ORDER BY created_at DESC LIMIT 1", (info_hash.lower(),)).fetchone()
        return bool(last and last["kind"] == "follow")

    async def _drop_stalled(self, row: dict[str, Any], torrent: dict[str, Any], listed: list[dict[str, Any]]) -> None:
        """Day 28: with its files only when nothing else has them (``torrents.cleanup_keeps_files``): a copy that
        landed on a library film's name before the press check takes the film as its own (qBittorrent 5.1)."""
        from app.routers.torrents import cleanup_keeps_files, deleting_files, unplaced

        digest = row["info_hash"]
        try:
            files = not await cleanup_keeps_files(self.state, torrent, listed)
            async with deleting_files(self.state, torrent, files=files) as gone:
                await self.state.qbit.delete([digest], delete_files=files)
                unplaced(self.state, digest)  # day 37 round 4: gone, its name free at once
                await asyncio.to_thread(self._requeue, row, torrent, files, gone)
        except QbitError:
            return
        log.info("follow download stalled; another copy will be tried", extra={"info_hash": digest, "files": files})

    def _requeue(self, row: dict[str, Any], torrent: dict[str, Any], files: bool,
                 gone: list[str] | None = None) -> None:
        from app.attribution import record
        from app.routers.torrents import forget_files

        digest = row["info_hash"]
        if files:  # kept files are still there, the library's rows with them
            forget_files(self.state, torrent, gone)
        record(self.state.db, row["username"] or "follow", "follow-stalled-removed", digest, digest)
        now = time.time()
        with self.state.db.connect() as conn:
            for g in conn.execute("SELECT * FROM follow_grabs WHERE info_hash=?", (digest,)).fetchall():
                skip = ",".join(filter(None, [g["skip"], g["release_key"] or ""]))
                attempts = g["attempts"] + 1
                conn.execute(
                    "UPDATE follow_grabs SET state='waiting', info_hash=NULL, skip=?, attempts=?, next_try=?, "
                    "updated_at=? WHERE title_id=? AND season=? AND episode=?",
                    (skip, attempts, now + backoff(attempts), now, g["title_id"], g["season"], g["episode"]),
                )

    async def _context(self, title_id: str, follows: list[dict[str, Any]]) -> dict[str, Any] | None:
        """What the show has, is downloading and is missing right now; None when that can't be told."""
        from app.readyahead import service as ready_ahead
        from app.routers.library import episode_inventory
        from app.watch import availability

        try:
            title = await self.state.entertainment.detail("series", title_id)
        except Exception as exc:  # noqa: BLE001 - catalog outage: try again next pass
            log.info("follow skipped a show", extra={"title": title_id, "reason": str(exc)[:200]})
            return None
        rows = {(g["season"], g["episode"]): g for g in await asyncio.to_thread(self.grabs, title_id)}
        hashes = {g["info_hash"] for g in rows.values() if g["info_hash"]}
        avail = await availability(self.state, title, hashes, follows[0]["username"])
        if avail["downloads_error"]:
            return None  # can't tell what is already downloading
        inventory = episode_inventory(title, avail["local"], avail["downloads"])
        now = time.time()
        for ep in inventory:
            g = rows.get((ep["season"], ep["episode"]))
            if ep["status"] == "ready" and g and g["state"] == "waiting":
                # Someone downloaded it by hand.
                await asyncio.to_thread(self._set, title_id, ep["season"], ep["episode"], "done")
            elif ep["status"] == "missing" and g and g["state"] == "done":
                # It arrived and was deleted from the library since: deleting it was a choice.
                await asyncio.to_thread(self._set, title_id, ep["season"], ep["episode"], "removed")
                g["state"] = "removed"
        # A ready-ahead opening of a followed episode is paused after a few minutes: claim and resume it.
        primed = [d for d in avail["downloads"] if d.get("primed")]
        if primed:
            from app.routers.torrents import note_resumed, opaque_id

            # A member's answer carries the opaque id for someone else's opening (watch.member_view).
            real = {opaque_id(h): h for h in await asyncio.to_thread(ready_ahead(self.state).ahead_states)}
        for d in primed:
            eps = [e for e in inventory if e["status"] == "downloading" and wants(e, follows)
                   and _covers(d, e["season"], e["episode"])]
            digest = real.get(d["hash"], d["hash"])
            if eps:
                with contextlib.suppress(QbitError):
                    # Claimed before the resume (day 26), so ready-ahead's pause can't land between the two
                    await asyncio.to_thread(ready_ahead(self.state).played, digest)
                    await self.state.qbit.resume([digest])
                    note_resumed(digest)  # day 26: its paused days aren't "nobody sharing"
                    for e in eps:
                        await asyncio.to_thread(self._upsert, title_id, e["season"], e["episode"], "queued",
                                                digest, None, d["name"], follows[0]["username"], 0, 0, now)
        return {"title": title, "follows": follows, "inventory": inventory, "rows": rows}

    def _eligible(self, ctx: dict[str, Any], backfill: bool) -> list[dict[str, Any]]:
        now = time.time()
        out = []
        for ep in ctx["inventory"]:
            if ep["season"] <= 0 or ep["status"] != "missing" or not wants(ep, ctx["follows"], backfill=backfill):
                continue
            if backfill and wants(ep, ctx["follows"], backfill=False):
                continue  # handled in the first phase
            g = ctx["rows"].get((ep["season"], ep["episode"]))
            if g and (g["state"] in ("queued", "removed", "done") or g["next_try"] > now):
                continue
            out.append(ep)
        return out

    async def _fill(self, ctx: dict[str, Any], budget: dict[str, int], *, backfill: bool) -> bool:
        """Queue this show's missing episodes. False once a limit is reached, so the pass stops."""
        title, owner = ctx["title"], ctx["follows"][0]
        s = self.state.settings
        todo = self._eligible(ctx, backfill)
        packed: set[int] = set()
        while todo:
            if budget["searches"] <= 0 or await asyncio.to_thread(self._active) >= MAX_ACTIVE:
                return False
            if not await asyncio.to_thread(has_free_space, s.downloads_dir, s.min_free_bytes + RESERVE_BYTES):
                log.info("follow paused: the downloads volume is nearly full")
                return False
            ep = todo[0]
            season = ep["season"]
            whole = [e for e in ctx["inventory"] if e["season"] == season]
            if (backfill and season not in packed and len(whole) >= 2
                    and all(e["status"] == "missing" for e in whole)
                    and {(e["season"], e["episode"]) for e in todo} >= {(e["season"], e["episode"]) for e in whole}):
                packed.add(season)  # a finished season with nothing in the library: one season pack if shared
                budget["searches"] -= 1
                r = await self._search(title, season, None, owner, whole, packs=True)
                if r is not None:
                    await self._grab(ctx, r, whole)
                    todo = [e for e in todo if e["season"] != season]
                continue
            budget["searches"] -= 1
            r = await self._search(title, season, ep["episode"], owner, [ep])
            covered = [ep]
            if r is not None:
                covered = [e for e in todo if e["season"] == season and e["episode"] in (r.get("episodes") or [])]
                await self._grab(ctx, r, covered or [ep])
            else:
                await asyncio.to_thread(self._wait, ctx, [ep])
            todo = [e for e in todo if e not in covered and e is not ep]
        return True

    async def _search(self, title: Any, season: int, episode: int | None, owner: dict[str, Any],
                      eps: list[dict[str, Any]], packs: bool = False) -> dict[str, Any] | None:
        skip = {k for g in await asyncio.to_thread(self.grabs, title.id) if (g["season"], g["episode"]) in
                {(e["season"], e["episode"]) for e in eps} for k in g["skip"].split(",") if k}
        try:
            found = await asyncio.wait_for(self.state.releases.find(title, season, episode), SEARCH_TIMEOUT)
        except Exception as exc:  # noqa: BLE001 - a failed lookup is retried later
            log.info("follow lookup failed", extra={"title": title.id, "reason": str(exc)[:200]})
            return None

        def fits(r: dict[str, Any]) -> bool:
            if packs:
                return r.get("kind") == "season" and r.get("seasons") == [season]
            return r.get("seasons") == [season] and episode in (r.get("episodes") or [])

        return pick_release(found, owner["quality"], owner["max_bytes"], country=title.country, skip=skip,
                            episodes=len(eps), packs=packs, fits=fits)

    async def _grab(self, ctx: dict[str, Any], r: dict[str, Any], eps: list[dict[str, Any]]) -> None:
        from app.routers.torrents import add_result, record_submission, select_files

        title, owner = ctx["title"], ctx["follows"][0]
        try:
            added = await add_result(self.state, r["provider"], r.get("torrent_url"),
                                     None if r.get("torrent_url") else r.get("magnet_url"), r.get("title", ""))
        except Exception as exc:  # noqa: BLE001 - e.g. not enough space or the source refused: retry later
            log.info("follow could not add a download", extra={"title": title.id, "reason": str(exc)[:200]})
            # Day 28 (the desk's review of the taken-name fix): a copy whose names are already in the downloads
            # folder (409) is refused every time, and pick_release is deterministic: skip it, as a stalled copy is.
            taken = getattr(exc, "status_code", None) == 409
            await asyncio.to_thread(self._wait, ctx, eps, r.get("key") if taken else None)
            return
        # A join (the download was already there) is recorded too, as "joined", so it never makes the follower
        # its owner; its request_id says Follow asked, so a second episode out of a season pack already there is
        # selected without taking the episode the account's own Play is waiting on (watch.pack_pick).
        await asyncio.to_thread(record_submission, self.state, owner["username"],
                                "joined" if added.joined else "follow", added.source, added.info_hash, added.name,
                                added.provider, None, "follow")
        select_files(self.state, added)
        now = time.time()
        for e in eps:
            prior = ctx["rows"].get((e["season"], e["episode"]))
            await asyncio.to_thread(self._upsert, title.id, e["season"], e["episode"], "queued",
                                    added.info_hash.lower(), r.get("key"), r.get("title"), owner["username"],
                                    prior["attempts"] if prior else 0, 0, now, prior["skip"] if prior else "")
        log.info("follow queued a download", extra={"title": title.id, "info_hash": added.info_hash,
                                                    "episodes": len(eps)})

    def _wait(self, ctx: dict[str, Any], eps: list[dict[str, Any]], skip_key: str | None = None) -> None:
        now = time.time()
        for e in eps:
            prior = ctx["rows"].get((e["season"], e["episode"]))
            attempts = (prior["attempts"] if prior else 0) + 1
            skip = ",".join(filter(None, [prior["skip"] if prior else "", skip_key or ""]))
            row = self._upsert(ctx["title"].id, e["season"], e["episode"], "waiting", None, None, None,
                               (prior["username"] if prior and prior["username"] else ctx["follows"][0]["username"]),
                               attempts, now + backoff(attempts), now, skip)  # a shared row keeps its account
            ctx["rows"][(e["season"], e["episode"])] = row

    # ------------------------------------------------------------------ rows
    def _upsert(self, title_id: str, season: int, episode: int, state: str, info_hash: str | None,
                release_key: str | None, release_title: str | None, username: str, attempts: int,
                next_try: float, now: float, skip: str = "") -> dict[str, Any]:
        row = {"title_id": title_id, "season": season, "episode": episode, "state": state, "info_hash": info_hash,
               "release_key": release_key, "release_title": release_title, "username": username,
               "attempts": attempts, "next_try": next_try, "skip": skip, "created_at": now, "updated_at": now}
        with self.state.db.connect() as conn:
            conn.execute(
                "INSERT INTO follow_grabs(title_id, season, episode, state, info_hash, release_key, release_title, "
                "username, attempts, next_try, skip, created_at, updated_at) "
                "VALUES(:title_id,:season,:episode,:state,:info_hash,:release_key,:release_title,:username,"
                ":attempts,:next_try,:skip,:created_at,:updated_at) "
                "ON CONFLICT(title_id, season, episode) DO UPDATE SET state=excluded.state, "
                "info_hash=excluded.info_hash, release_key=excluded.release_key, "
                "release_title=excluded.release_title, username=excluded.username, attempts=excluded.attempts, "
                "next_try=excluded.next_try, skip=excluded.skip, created_at=excluded.created_at, "
                "updated_at=excluded.updated_at",
                row,
            )
        return row

    def _set(self, title_id: str, season: int, episode: int, state: str) -> None:
        with self.state.db.connect() as conn:
            conn.execute("UPDATE follow_grabs SET state=?, updated_at=? WHERE title_id=? AND season=? AND episode=?",
                         (state, time.time(), title_id, season, episode))

    def _set_hash(self, info_hash: str, state: str) -> None:
        with self.state.db.connect() as conn:
            conn.execute("UPDATE follow_grabs SET state=?, updated_at=? WHERE info_hash=? AND state='queued'",
                         (state, time.time(), info_hash))


def service(state: Any) -> FollowService:
    """The app's follow service (one per AppState)."""
    svc = getattr(state, "_follow", None)
    if svc is None:
        svc = FollowService(state)
        state._follow = svc
    return svc
