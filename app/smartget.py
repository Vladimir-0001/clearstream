"""Smart Auto-get: learn from what an account watches, so the next thing is already there (day 32).

Auto-get (``app/follow.py``) fetches a followed show's *new* episodes. This module adds the other half, from the
person's own watching: someone a season and a half into a show will want the next episode, the rest of the season and
the next season, whether or not they pressed Auto-get. It reads what is already stored per account (``user_playback``),
changes no player and shares nothing across accounts.

The signal (per account and show, ``signal_for``; every number is a constant below):
- an episode is *finished* when watched to the end (``playback.FINISHED_AT``, the Continue watching rule) or when a
  later episode of the show was started;
- **into** a show: at least ``INTO_FINISHED`` episodes finished in the last ``WINDOW_DAYS`` days, or more than half of
  one season;
- **committed**: a whole season finished (all its aired episodes) and into the next one;
- nothing once the show was not watched for ``WINDOW_DAYS`` days (abandoned), or the account marked it "Not
  interested" (``recommendation_feedback``), or switched "Auto-get as I watch" off for it (``user_smart.enabled``)
  or for itself (``smart_accounts``, Settings).

What it gets (``plan_for``), from the furthest episode reached (``user_smart.mark_*`` never moves back, so deleting
a watched file never brings its episode back):
- **into**: the next ``KEEP_READY`` unwatched aired episodes, and, once ``LAST_LEFT`` or fewer are left in the season,
  the next season;
- **committed**: the rest of the season and the next season, as one season pack when none of it is on the NAS.

How (the same path as Auto-get, so the same VPN, legality and quality rules apply): ``FollowService._context`` (what
the library and downloads hold), ``_search`` (the release picker), ``_grab`` (``add_result``, audited as kind
``follow``) and its ``follow_grabs`` rows, which the follow service tends (done, removed in Downloads, stalled).
The account's own Auto-get quality is used, else its latest follow's, else 1080p, with ``DEFAULT_MAX_BYTES`` an episode.

Guards, each tested: free space (``min_free_bytes`` + ``readyahead.RESERVE_BYTES``, plus what downloads in flight
still have to write, plus the copy's own size, so two packs in one pass can't both pass); at most ``MAX_ACTIVE``
follow downloads in flight; ``per_night`` grabs an account and ``SHOW_CAP`` a show in a night (``NIGHT_HOURS``); a
season pack, or anything over ``BIG_BYTES``, only in the caretaker's *learned* quiet hours (until it has learned
them, or the administrator set them, only the next single episode of normal size); nothing already on the NAS,
downloading, removed by hand or backing off. The pseudo-follow it hands ``FollowService`` claims nothing
(``backfill`` 0, ``created_at`` far ahead), so another account's paused ready-ahead opening of the show is never
resumed or taken over. An account at its night's cap is not looked at again until a grab leaves the night, and the
accounts take turns going first (the order moves along each pass).

Rights (asked once, per account): nothing is fetched for an account that has not said yes. The account-wide yes is its
own (``smart_accounts``: the sheet's "Auto-get the shows you watch?" or Settings); a ready-ahead yes and an old
Auto-get follow are not one. A show's own "Auto-get as I watch" tick is an opt-in for that show only (``chosen``);
switching the account off clears those too. Consent is checked again before each grab, so switching off stops the rest
of a pass (a download already started keeps running; it is removed in Downloads). The household switch is on by
default; the administrator's nightly cap (``config``) covers everyone. A release of unknown size counts as big (quiet
hours only) and reserves the show's ``max_bytes`` an episode (``DEFAULT_MAX_BYTES`` when it has no cap of its own).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any

from app import episode_claims, legalhold, ratings
from app.follow import MAX_ACTIVE, SEARCHES_PER_RUN
from app.readyahead import RESERVE_BYTES
from app.storage import has_free_space

log = logging.getLogger("clearstream.smartget")

SETTING = "smartget.config"
DEFAULTS = {"enabled": True, "per_night": 6}  # the administrator's switch (on) and grabs an account may get a night
PER_NIGHT_MAX = 20
SHOW_CAP = 4  # grabs for one show an account's night may hold (a season pack is one)
NIGHT_HOURS = 20  # "a night": the last 20 hours, as the caretaker counts its own
WINDOW_DAYS = 30
INTO_FINISHED = 3
INTO_SHARE = 0.5
KEEP_READY = 2
LAST_LEFT = 2
STARTED = 5.0  # seconds watched after which an episode counts as started (follow.STARTED)
MAX_SHOWS = 12  # shows an account's pass looks at (the newest watched)
INTERVAL = 600.0
STARTUP = 60.0
RECHECK = 3 * 3600.0  # an account whose watching did not change is looked at again this often (new episodes air)
DEFAULT_MAX_BYTES = 6 * 1024**3  # per episode, unless the account's Auto-get for this show set its own
BIG_BYTES = 2 * 1024**3  # a copy over this (or a season pack) waits for the learned quiet hours
LINE_DAYS = 30  # smart_grabs are kept this long: the sheet's line credits only what smart Auto-get itself fetched
AIRED = ("ready", "downloading", "missing")  # episode_inventory statuses of an episode that has aired
NEVER = 4_000_000_000.0  # a follow "created" in 2096: it asks for no episode (``follow.wants``)
SERVICE_NAME = "smart"


Ep = tuple[int, int]  # (season, episode)
Plays = dict[Ep, tuple[float, float, float]]  # -> (position, duration, played_at)


@dataclass(frozen=True)
class Signal:
    level: str  # "into" | "committed"
    frontier: Ep  # the furthest episode started


@dataclass
class Target:
    season: int
    episodes: list[int]
    pack: bool = False
    first: bool = False  # the next single episode: the only fetch that may come outside the quiet hours


def finished_share() -> float:
    from app.routers.playback import FINISHED_AT

    return float(FINISHED_AT)


def signal_for(aired: list[Ep], plays: Plays, now: float, mark: Ep | None = None) -> Signal | None:
    """The account's signal for a show, or None. ``plays``: (season, episode) -> (position, duration, played_at)."""
    cut = now - WINDOW_DAYS * 86400
    started = {k for k, p in plays.items() if k[0] > 0 and p[0] > STARTED}
    if not started:
        return None
    latest = max(started)
    if max(plays[k][2] for k in started) < cut:
        return None  # abandoned: nothing watched for WINDOW_DAYS days
    share = finished_share()
    ended = {k for k in started if plays[k][1] > 0 and plays[k][0] >= plays[k][1] * share}
    done = ended | {k for k in started if k < latest}  # a later episode started: this one counts as finished
    recent = {k for k in done if plays[k][2] >= cut}
    total = Counter(s for s, _ in aired)

    def into_season(season: int) -> bool:
        n = sum(1 for k in recent if k[0] == season)
        return n >= INTO_FINISHED or (bool(total[season]) and n > INTO_SHARE * total[season])

    if not (len(recent) >= INTO_FINISHED or any(into_season(s) for s in total)):
        return None
    passed = done | {k for k in aired if k < latest}  # files deleted since still count as watched
    whole = [s for s in total if total[s] >= 2 and all(k in passed for k in aired if k[0] == s)]
    level = "committed" if any(into_season(s + 1) for s in whole) else "into"
    return Signal(level, max(latest, mark) if mark else latest)


def plan_for(sig: Signal, status: dict[Ep, str]) -> tuple[list[Target], int | None, Ep | None]:
    """(what to fetch in order, the season the sheet may say is coming, the next episode) from the show's inventory
    (``status``: (season, episode) -> episode_inventory's status)."""
    aired = sorted(k for k, s in status.items() if k[0] > 0 and s in AIRED)
    after = [k for k in aired if k > sig.frontier]
    if not after:
        return [], None, None
    cur = sig.frontier[0]
    rest = [k for k in after if k[0] == cur]
    nxt = [k for k in after if k[0] == cur + 1]
    want = after[:KEEP_READY]
    coming: int | None = None
    if sig.level == "committed":
        want = rest + nxt
        coming = cur + 1 if nxt else None
    elif len(rest) <= LAST_LEFT and nxt:
        want = want + nxt
        coming = cur + 1
    seen: set[tuple[int, int]] = set()
    want = [k for k in want if not (k in seen or seen.add(k))]
    targets: list[Target] = []
    for season in dict.fromkeys(k[0] for k in want):
        full = [e for s, e in aired if s == season]
        eps = [e for s, e in want if s == season and status[(s, e)] == "missing"]
        if not eps:
            continue
        unaired = any(s == season and st not in AIRED for (s, _), st in status.items())
        if (len(full) >= 2 and eps == full and not unaired
                and all(status[(season, e)] == "missing" for e in full)):
            targets.append(Target(season, eps, pack=True))
            continue
        targets += [Target(season, [e], first=(season, e) == after[0]) for e in eps]
    return targets, coming, after[0]


class SmartGet:
    def __init__(self, state: Any) -> None:
        self.state = state
        self._poke = asyncio.Event()
        self._lock = asyncio.Lock()
        self._seen: dict[str, tuple[float, float]] = {}  # account -> (its last save, when it was looked at)
        self._more: set[str] = set()  # accounts with something left to fetch next pass (a cap, a slot)
        self._quiet: set[str] = set()  # accounts with something left for the quiet hours
        self._capped: dict[str, float] = {}  # account -> when its night's cap frees a grab (until then: not looked at)
        self._rot = 0  # passes that had accounts: who goes first moves along one each pass

    # ------------------------------------------------------------------ settings and rows
    def config(self) -> dict[str, Any]:
        cfg = dict(DEFAULTS)
        with contextlib.suppress(ValueError, TypeError):
            raw = json.loads(self.state.db.get_setting(SETTING) or "{}")
            if isinstance(raw.get("enabled"), bool):
                cfg["enabled"] = raw["enabled"]
            if isinstance(raw.get("per_night"), int) and 0 <= raw["per_night"] <= PER_NIGHT_MAX:
                cfg["per_night"] = raw["per_night"]
        return cfg

    def set_config(self, enabled: bool, per_night: int) -> dict[str, Any]:
        cfg = {"enabled": enabled, "per_night": max(0, min(PER_NIGHT_MAX, per_night))}
        self.state.db.set_setting(SETTING, json.dumps(cfg))
        self._capped.clear()  # a raised nightly share frees the accounts that were waiting at their cap
        self.poke()
        return cfg

    def poke(self) -> None:
        self._poke.set()

    def row(self, username: str, title_id: str) -> dict[str, Any] | None:
        with self.state.db.connect() as conn:
            row = conn.execute("SELECT * FROM user_smart WHERE username=? AND title_id=?",
                               (username, title_id)).fetchone()
        return dict(row) if row else None

    def account(self, username: str) -> dict[str, bool]:
        """The account's own yes: ``on`` (it said yes to "Auto-get the shows you watch?" or switched it on in
        Settings) and ``asked`` (it has decided once, so the sheet doesn't ask again). A ready-ahead yes and an old
        Auto-get follow are no yes."""
        with self.state.db.connect() as conn:
            mine = conn.execute("SELECT enabled FROM smart_accounts WHERE username=?", (username,)).fetchone()
        return {"on": bool(mine and mine["enabled"]), "asked": mine is not None}

    def has_opt_in(self, username: str) -> bool:
        """Did the account tick "Auto-get as I watch" for at least one show (an opt-in for that show only)?"""
        with self.state.db.connect() as conn:
            return conn.execute("SELECT 1 FROM user_smart WHERE username=? AND chosen=1 AND enabled=1 LIMIT 1",
                                (username,)).fetchone() is not None

    def set_account(self, username: str, on: bool) -> None:
        with self.state.db.connect() as conn:
            conn.execute("INSERT INTO smart_accounts(username, enabled, decided_at) VALUES(?,?,?) "
                         "ON CONFLICT(username) DO UPDATE SET enabled=excluded.enabled, decided_at=excluded.decided_at",
                         (username, int(on), time.time()))
            if not on:  # off is off: the shows it ticked one by one stop with it
                conn.execute("UPDATE user_smart SET chosen=0 WHERE username=?", (username,))
        self._seen.pop(username, None)
        self._capped.pop(username, None)
        self.poke()

    def dismissed(self, username: str, title_id: str) -> bool:
        with self.state.db.connect() as conn:
            return conn.execute("SELECT 1 FROM recommendation_feedback WHERE username=? AND kind='series' "
                                "AND title_id=? AND dismissed=1", (username, title_id)).fetchone() is not None

    def effective(self, username: str, title_id: str, row: dict[str, Any] | None = None) -> bool:
        """Is smart Auto-get working for this account's show? The household's switch; then the show's own switch (off
        stops it; on, which the person ticked, opts in this show alone) or else the account's yes; and never a show
        marked "Not interested". Day 36 review M4 (docs/PARENTAL.md): never a show above the person's ratings level
        (or unrated): paused while the level stands, back on its own if the level is raised."""
        if not self.config()["enabled"]:
            return False
        if not ratings.allowed(self.state, username, title_id):
            return False
        row = row if row is not None else self.row(username, title_id)
        if row is not None and not row["enabled"]:
            return False
        if not (row is not None and row["chosen"]) and not self.account(username)["on"]:
            return False
        return not self.dismissed(username, title_id)

    def choose(self, username: str, title_id: str, enabled: bool) -> None:
        with self.state.db.connect() as conn:
            conn.execute("INSERT INTO user_smart(username, title_id, enabled, chosen) VALUES(?,?,?,1) "
                         "ON CONFLICT(username, title_id) DO UPDATE SET enabled=excluded.enabled, chosen=1",
                         (username, title_id, int(enabled)))
        self._seen.pop(username, None)
        self._capped.pop(username, None)
        self.poke()

    def _remember(self, username: str, title_id: str, level: str | None, mark: tuple[int, int] | None,
                  nxt: tuple[int, int] | None, coming: int | None) -> None:
        with self.state.db.connect() as conn:
            conn.execute(
                "INSERT INTO user_smart(username, title_id, level, mark_s, mark_e, next_s, next_e, line_season, "
                "seen_at) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(username, title_id) DO UPDATE SET "
                "level=excluded.level, "
                "mark_s=excluded.mark_s, mark_e=excluded.mark_e, next_s=excluded.next_s, next_e=excluded.next_e, "
                "line_season=excluded.line_season, seen_at=excluded.seen_at",
                (username, title_id, level, *(mark or (None, None)), *(nxt or (None, None)), coming, time.time()))

    def grabs_since(self, username: str, since: float, title_id: str | None = None) -> int:
        with self.state.db.connect() as conn:
            return int(conn.execute(
                "SELECT COUNT(*) FROM smart_grabs WHERE username=? AND created_at>? AND (? IS NULL OR title_id=?)",
                (username, since, title_id, title_id)).fetchone()[0])

    def _record(self, username: str, title_id: str, season: int, first: int, episodes: int,
                info_hash: str | None) -> None:
        now = time.time()
        with self.state.db.connect() as conn:
            if not legalhold.active():  # legal hold: old rows stay; grabs_since bounds its count by time
                conn.execute("DELETE FROM smart_grabs WHERE created_at<?", (now - LINE_DAYS * 86400,))
            conn.execute("INSERT INTO smart_grabs(username, title_id, season, episodes, first_episode, info_hash, "
                         "created_at) VALUES(?,?,?,?,?,?,?)", (username, title_id, season, episodes, first,
                                                               info_hash, now))

    def frees_at(self, username: str, now: float) -> float:
        """When the oldest grab of the account's night leaves it, so one more may be taken."""
        with self.state.db.connect() as conn:
            oldest = conn.execute("SELECT MIN(created_at) FROM smart_grabs WHERE username=? AND created_at>?",
                                  (username, now - NIGHT_HOURS * 3600)).fetchone()[0]
        return (oldest or now) + NIGHT_HOURS * 3600

    def credited(self, username: str, title_id: str, season: int, episode: int | None = None) -> bool:
        """Did smart Auto-get itself fetch this for this account (the season, or one episode of it)?"""
        with self.state.db.connect() as conn:
            return conn.execute(
                "SELECT 1 FROM smart_grabs WHERE username=? AND title_id=? AND season=? "
                "AND (? IS NULL OR (first_episode<=? AND ?<first_episode+episodes)) LIMIT 1",
                (username, title_id, season, episode, episode, episode)).fetchone() is not None

    # ------------------------------------------------------------------ what the sheet says
    async def status(self, username: str, title: Any) -> dict[str, Any]:
        """The title sheet's answer: the household switch (``available``), the account's yes (``account``) and whether
        it was asked (``asked``), this show's toggle (``on``), a ``note`` when "Not interested" keeps it off, and the
        one ``line``, which says only what is true now (checked here) and only for what smart Auto-get fetched for
        this account."""
        from app.routers.library import episode_inventory
        from app.watch import availability

        cfg = await asyncio.to_thread(self.config)
        row = await asyncio.to_thread(self.row, username, title.id)
        who = await asyncio.to_thread(self.account, username)
        on = await asyncio.to_thread(self.effective, username, title.id, row)
        out = {"available": cfg["enabled"], "account": who["on"], "asked": who["asked"], "on": on, "line": "",
               "note": ""}
        from app.readyahead import service as ready_ahead

        # Day 38 (docs/GET-AND-PLAY.md "Binge-ahead"): ready-ahead's once-only offer rides on this answer (smart.js
        # loads binge.js for it), so a sheet costs no extra request
        with contextlib.suppress(Exception):
            if await asyncio.to_thread(ready_ahead(self.state).offer, username, title):
                out["binge"] = True
        if (who["on"] or (row and row["chosen"])) and (row is None or row["enabled"]) and await asyncio.to_thread(
                self.dismissed, username, title.id):
            out["note"] = "You marked this show Not interested, so it stays off."
        if not on or not row or not (row["line_season"] or row["next_s"]):
            return out
        from app.follow import service as follow_service

        grabs = await asyncio.to_thread(follow_service(self.state).grabs, title.id)
        avail = await availability(self.state, title, {g["info_hash"] for g in grabs if g["info_hash"]}, username)
        episodes = episode_inventory(title, avail["local"], avail["downloads"])
        status = {(e["season"], e["episode"]): e["status"] for e in episodes}
        uncertain = {(e["season"], e["episode"]) for e in episodes if e["subtitle_ready"] is False}
        season = [st for (s, _), st in status.items() if s == row["line_season"] and st in AIRED]
        mine = bool(row["line_season"]) and await asyncio.to_thread(self.credited, username, title.id,
                                                                    row["line_season"])
        if mine and season and all(st == "ready" for st in season):
            out["line"] = f"Season {row['line_season']} is ready, since you’re watching"
            if any(s == row["line_season"] and status[s, e] == "ready" for s, e in uncertain):
                out["line"] = f"Season {row['line_season']} is in your library"
        elif mine and "downloading" in season:
            out["line"] = f"Getting season {row['line_season']}, since you’re watching"
        elif row["next_s"] and await asyncio.to_thread(self.credited, username, title.id, row["next_s"], row["next_e"]):
            nxt = status.get((row["next_s"], row["next_e"]))
            if nxt == "ready":
                out["line"] = "The next episode is ready, since you’re watching"
                if (row["next_s"], row["next_e"]) in uncertain:
                    out["line"] = "The next episode is in your library"
                from app import health

                target = next(e for e in episodes if (e["season"], e["episode"]) == (row["next_s"], row["next_e"]))
                if target["media_ids"] and (worker := health.service(self.state).captions):
                    worker.offer(target["media_ids"][0], username, title_id=title.id)
            elif nxt == "downloading":
                out["line"] = "Getting the next episode, since you’re watching"
        return out

    # ------------------------------------------------------------------ worker
    async def run_forever(self, interval: float = INTERVAL) -> None:
        await asyncio.sleep(STARTUP)  # let the app, ready-ahead and Auto-get finish starting
        while True:
            self._poke.clear()
            try:
                await self.run_once()
            except Exception:  # keep the background loop alive
                log.exception("smart auto-get pass failed")
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._poke.wait(), interval)

    def _users(self, now: float) -> list[tuple[str, float]]:
        """Accounts that played something lately, with the time of their last save."""
        with self.state.db.connect() as conn:
            return [(r["username"], r["last"]) for r in conn.execute(
                "SELECT p.username, MAX(p.updated_at) AS last FROM user_playback p WHERE p.updated_at>? "
                "AND p.position>? GROUP BY p.username", (now - WINDOW_DAYS * 86400, STARTED)).fetchall()]

    def in_quiet_hours(self, now: float) -> bool:
        """Is it the household's *known* quiet time (learned from its use, or set by the administrator)?"""
        from app import caretaker

        q = caretaker.quiet(self.state.db)
        if not (q["learned"] or q["override"]):
            return False  # the default window is a guess, not the household's quiet: only the small things
        return caretaker.in_window(q["start"], q["hours"], now)

    async def _in_flight_left(self) -> int:
        """What downloads in flight (and queued) still have to write to the downloads volume. A paused or stopped one
        is the person's own choice and not counted, except ready-ahead's primed openings: they wait paused for a Play
        and then write the rest. Unreadable: nothing is known, so nothing is added."""
        from app.qbit import QbitError
        from app.readyahead import service as ready_ahead

        try:
            torrents = await self.state.qbit.torrents()
        except QbitError:
            return 0
        ahead = await asyncio.to_thread(ready_ahead(self.state).ahead_states)
        left = 0
        for t in torrents:
            paused = str(t.get("state", "")).startswith(("paused", "stopped"))
            if (paused and str(t.get("hash", "")).lower() not in ahead) or float(t.get("progress", 0) or 0) >= 1:
                continue
            size = int(t.get("size", 0) or 0)
            left += int(t["amount_left"]) if t.get("amount_left") is not None else int(size * (1 - float(
                t.get("progress", 0) or 0)))
        return max(0, left)

    async def run_once(self) -> None:
        cfg = await asyncio.to_thread(self.config)
        if not cfg["enabled"] or cfg["per_night"] <= 0:
            return
        now = time.time()
        budget = {"searches": SEARCHES_PER_RUN, "left": await self._in_flight_left()}
        quiet_now = await asyncio.to_thread(self.in_quiet_hours, now)
        users = await asyncio.to_thread(self._users, now)
        if users:  # the accounts take turns going first, so one doesn't always meet the shared limits first
            users.sort()
            k = self._rot % len(users)
            users, self._rot = users[k:] + users[:k], self._rot + 1
        for username, last in users:
            freed = self._capped.get(username)
            if freed is not None:
                if freed > now:
                    continue  # at its night's cap: nothing to recompute until a grab leaves the night
                self._capped.pop(username, None)
                self._more.add(username)
            if not ((await asyncio.to_thread(self.account, username))["on"]
                    or await asyncio.to_thread(self.has_opt_in, username)):
                continue  # no yes and no show ticked: not even looked at
            seen = self._seen.get(username)
            due = username in self._more or (quiet_now and username in self._quiet)
            if seen and seen[0] == last and now - seen[1] < RECHECK and not due:
                continue
            self._seen[username] = (last, now)
            self._more.discard(username)
            self._quiet.discard(username)
            try:
                if not await self._account(username, cfg, budget):
                    return  # a shared limit ended the pass
            except Exception:  # one account's trouble must not stop the others
                log.exception("smart auto-get skipped an account")

    async def _account(self, username: str, cfg: dict[str, Any], budget: dict[str, int]) -> bool:
        from app.routers.library import cached_titles

        cached = await asyncio.to_thread(cached_titles, self.state)
        for title, plays in await self._shows(username, cached):
            row = await asyncio.to_thread(self.row, username, title.id)
            if not await asyncio.to_thread(self.effective, username, title.id, row):
                continue
            if not await self._show(username, title, plays, row, cfg, budget):
                return False
            if username in self._capped:
                break  # the night's cap: the other shows would only meet it too
        return True

    def _recent_rows(self, username: str, now: float) -> list[Any]:
        """The account's saved positions of the last ``WINDOW_DAYS`` days, newest first, with their media rows."""
        with self.state.db.connect() as conn:
            return conn.execute(
                "SELECT media.*, p.position, p.duration, p.updated_at AS played_at FROM user_playback p "
                "JOIN media ON media.id=p.media_id WHERE p.username=? AND p.updated_at>=? AND p.position>? "
                "ORDER BY p.updated_at DESC LIMIT 300", (username, now - WINDOW_DAYS * 86400, STARTED)).fetchall()

    async def _shows(self, username: str, cached: list[Any]) -> list[tuple[Any, Plays]]:
        """The shows the account watched lately, newest first, with its plays of each: (season, episode) ->
        (position, duration, played_at) over all its time, as the library's files know them."""
        from app import display
        from app.routers.library import file_identity
        from app.watch import local_matches, target_for

        rows = await asyncio.to_thread(self._recent_rows, username, time.time())
        out: list[tuple[Any, dict[tuple[int, int], tuple[float, float, float]]]] = []
        groups: set[tuple[str, str]] = set()
        ids: set[str] = set()
        for row in rows:
            kind, name, year = file_identity(dict(row))
            if kind != "series" or (name.lower(), year) in groups:
                continue
            groups.add((name.lower(), year))
            if len(groups) > MAX_SHOWS:
                break
            with contextlib.suppress(Exception):
                named = await display.describe(self.state, row, cached)
                if named.get("kind") != "series" or named["title_id"] in ids:
                    continue
                ids.add(named["title_id"])
                title = await self.state.entertainment.detail("series", named["title_id"])
                found = await asyncio.to_thread(local_matches, self.state.db, title, target_for(title), username)
                plays: dict[tuple[int, int], tuple[float, float, float]] = {}
                for m in found:
                    if not m["season"] or not m["episodes"] or not m["position"]:
                        continue
                    for ep in m["episodes"]:
                        have = plays.get((m["season"], ep))
                        if have is None or m["played_at"] > have[2]:
                            plays[(m["season"], ep)] = (
                                float(m["position"]), float(m["duration"]), float(m["played_at"]))
                out.append((title, plays))
        return out

    async def _show(self, username: str, title: Any, plays: dict[tuple[int, int], tuple[float, float, float]],
                    row: dict[str, Any] | None, cfg: dict[str, Any], budget: dict[str, int]) -> bool:
        """Look at one show. False once a limit shared by every account ends the whole pass."""
        from app.follow import service as follow_service
        from app.routers.library import released_episode

        now = time.time()
        mark = (row["mark_s"], row["mark_e"]) if row and row["mark_s"] else None
        aired = sorted((e.season, e.episode) for e in title.episodes
                       if e.season > 0 and e.episode > 0 and released_episode(e))
        sig = signal_for(aired, plays, now, mark)
        if sig is None:
            if row and (row["level"] or row["line_season"] or row["next_s"]):
                await asyncio.to_thread(self._remember, username, title.id, None, mark, None, None)
            return True
        fs = follow_service(self.state)
        pf = await asyncio.to_thread(self._pseudo_follow, username, title.id)
        async with fs._lock:
            read_at = time.time()
            ctx = await fs._context(title.id, [pf])
            if ctx is None:
                return True
            ctx["read_at"] = read_at  # ``episode_claims``: what was added after this look is not in ``ctx``
            status = {(e["season"], e["episode"]): e["status"] for e in ctx["inventory"] if e["season"] > 0}
            targets, coming, nxt = plan_for(sig, status)
            await asyncio.to_thread(self._remember, username, title.id, sig.level, sig.frontier, nxt, coming)
            return await self._fetch(username, ctx, targets, cfg, budget)

    def _pseudo_follow(self, username: str, title_id: str) -> dict[str, Any]:
        """The quality choices of the account's Auto-get, in the shape ``FollowService`` reads: this show's own follow,
        else the account's latest follow (its quality, but never 4K, which is a choice for a show it named), else
        1080p. It claims nothing: ``backfill`` 0 and a ``created_at`` far ahead make ``follow.wants`` false for every
        episode, so ``FollowService._context`` resumes and takes over no paused ready-ahead opening (any account's)."""
        from app.follow import service as follow_service

        mine = follow_service(self.state).follows(username)  # newest first
        own = next((f for f in mine if f["title_id"] == title_id), None)
        quality = own["quality"] if own else (mine[0]["quality"] if mine and mine[0]["quality"] != "2160" else "1080")
        return {"username": username, "title_id": title_id, "quality": quality,
                "max_bytes": (own and own["max_bytes"]) or DEFAULT_MAX_BYTES, "backfill": 0, "created_at": NEVER}

    async def _fetch(self, username: str, ctx: dict[str, Any], targets: list[Target], cfg: dict[str, Any],
                     budget: dict[str, int]) -> bool:
        """Fetch ``targets`` in order within the guards. False once a limit shared by every account is reached."""
        from app.follow import service as follow_service

        fs = follow_service(self.state)
        title, pf, s = ctx["title"], ctx["follows"][0], self.state.settings
        now = time.time()
        night = now - NIGHT_HOURS * 3600
        quiet = await asyncio.to_thread(self.in_quiet_hours, now)
        by_ep = {(e["season"], e["episode"]): e for e in ctx["inventory"]}
        queue = list(targets)

        async def room(extra: int = 0) -> bool:  # the floor, with what downloads in flight still have to write
            return await asyncio.to_thread(has_free_space, s.downloads_dir,
                                           s.min_free_bytes + RESERVE_BYTES + budget["left"] + extra)

        async def still() -> bool:  # consent is asked again before each grab: switching off stops the rest of the pass
            return await asyncio.to_thread(self.effective, username, title.id)

        while queue:
            t = queue.pop(0)
            if not await still():
                return True
            if not (t.first or quiet):
                self._quiet.add(username)  # the big ones wait for the quiet hours
                continue
            if await asyncio.to_thread(self.grabs_since, username, night) >= cfg["per_night"]:
                self._capped[username] = await asyncio.to_thread(self.frees_at, username, now)
                return True
            if await asyncio.to_thread(self.grabs_since, username, night, title.id) >= SHOW_CAP:
                return True  # this show's share of the night; the account is looked at again with its next change
            if budget["searches"] <= 0 or await asyncio.to_thread(fs._active) >= MAX_ACTIVE:
                self._more.add(username)
                return False
            eps = [by_ep[(t.season, e)] for e in t.episodes]
            blocked = [g for e in eps if (g := ctx["rows"].get((e["season"], e["episode"])))
                       and (g["state"] in ("queued", "removed", "done") or g["next_try"] > now)]
            if blocked and t.pack:  # someone is already handling part of the season: episode by episode
                queue = [Target(t.season, [e]) for e in t.episodes] + queue
                continue
            if blocked:
                continue
            if not await room():
                log.info("smart auto-get paused: the downloads volume is nearly full")
                return False
            # One episode, one start: ready-ahead may be searching for one of these episodes, or have added it since
            # ``ctx`` was read (the next pass reads the show again)
            if not episode_claims.claim(self.state, "smart", title.id, t.season, t.episodes, since=ctx.get("read_at")):
                self._more.add(username)
                continue
            grabbed = False
            try:
                budget["searches"] -= 1
                r = await fs._search(title, t.season, None if t.pack else t.episodes[0], pf, eps, packs=t.pack)
                if r is None:
                    if t.pack:
                        queue = [Target(t.season, [e]) for e in t.episodes] + queue
                    else:
                        await asyncio.to_thread(fs._wait, ctx, eps)
                    continue
                covered = eps if t.pack else [e for e in eps if e["episode"] in (r.get("episodes") or [])] or eps
                size = int(r.get("size_bytes") or 0)
                need = size or int(pf["max_bytes"] or DEFAULT_MAX_BYTES) * len(covered)  # unknown: the show's own cap
                if not quiet and (t.pack or not size or size > BIG_BYTES):
                    self._quiet.add(username)  # too big, or of unknown size, for the daytime: the learned quiet hours
                    continue
                if not await room(need):
                    log.info("smart auto-get skipped a copy: it would not fit")
                    self._more.add(username)
                    continue
                if not await still():
                    return True
                await fs._grab(ctx, r, covered)
                fresh = {(g["season"], g["episode"]): g for g in await asyncio.to_thread(fs.grabs, title.id)}
                got = next((g for e in covered
                            if (g := fresh.get((e["season"], e["episode"]))) and g["state"] == "queued"), None)
                if got:
                    grabbed = True
                    budget["left"] += need
                    await asyncio.to_thread(self._record, username, title.id, t.season,
                                            min(e["episode"] for e in covered), len(covered), got["info_hash"])
                    for e in covered:
                        ctx["rows"][(e["season"], e["episode"])] = fresh[(e["season"], e["episode"])]
                    done = {e["episode"] for e in covered}
                    queue = [x for x in queue if not (x.season == t.season and set(x.episodes) <= done)]
            finally:
                episode_claims.release(self.state, "smart", title.id, t.season, t.episodes, grabbed)
        return True


def service(state: Any) -> SmartGet:
    """The app's smart Auto-get service (one per AppState)."""
    svc = getattr(state, "_smartget", None)
    if svc is None:
        svc = SmartGet(state)
        state._smartget = svc
    return svc
