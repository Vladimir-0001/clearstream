"""Per-account discovery: taste relevance, varied genres/decades and repeat cooldowns.

Existing Cinemeta metadata/art only. Delivered slates stay stable for six hours;
explicit refresh advances a generation. Dismissal is reversible and independent
of library, playback and download state. No download service is called here.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import sqlite3
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException

from app import legalhold
from app.entertainment import GENRES, Title
from app.providers import ProviderError

log = logging.getLogger(__name__)

WATCHED, IN_LIBRARY, SAVED = 3.0, 2.0, 1.0
TOP_GENRES = 3
TOP_CAST = 5
LIMIT = 16


@dataclass
class Seed:
    title: Title
    weight: float
    watched_at: float = 0.0  # last playback update; 0 when never played
    added_at: float = 0.0


@dataclass
class Profile:
    genres: dict[str, float]  # genre -> share of total taste weight (0..1)
    directors: set[str]
    cast: set[str]


def profile(seeds: list[Seed]) -> Profile:
    total = sum(s.weight for s in seeds) or 1.0
    genres: dict[str, float] = defaultdict(float)
    for s in seeds:
        for g in s.title.genres:
            genres[g] += s.weight
    return Profile(
        genres={g: w / total for g, w in genres.items()},
        directors={d for s in seeds for d in s.title.directors},
        cast={c for s in seeds for c in s.title.cast[:TOP_CAST]},
    )


def _rating(title: Title) -> float:
    try:
        return float(title.rating)
    except ValueError:
        return 0.0


def score(candidate: Title, taste: Profile) -> tuple[float, str]:
    """Points for one candidate and the short reason shown under its card."""
    matched = sorted((g for g in candidate.genres if g in taste.genres), key=lambda g: -taste.genres[g])
    points = sum(taste.genres[g] for g in matched)
    directors = [d for d in candidate.directors if d in taste.directors]
    actors = [c for c in candidate.cast[:TOP_CAST] if c in taste.cast]
    if not (matched or directors or actors):
        return 0.0, ""  # nothing in common; a good rating alone is not a reason
    points += min(2, len(directors) + len(actors))
    points += max(0.0, min(1.0, (_rating(candidate) - 6) / 3)) * 0.5
    if directors:
        reason = f"From {directors[0]}"
    elif actors:
        reason = f"With {actors[0]}"
    else:
        reason = " · ".join(matched[:2])
    return points, reason


def discovery_reason(candidate: Title, taste: Profile) -> str:
    """The caption under a card picked for variety rather than taste: what sets it apart, such as
    "Western · 1990s" or "Highly rated · Comedy". The row is already titled "Something different"."""
    fresh = [g for g in candidate.genres if g not in taste.genres]
    genre = (fresh or candidate.genres or [""])[0]
    decade = f"{candidate.year[:3]}0s" if re.fullmatch(r"(?:19|20)\d\d", candidate.year[:4]) else ""
    if _rating(candidate) >= 8:
        return " · ".join(p for p in ("Highly rated", genre) if p)
    return " · ".join(p for p in (genre, decade) if p) or "Popular now"


def rank(seeds: list[Seed], candidates: list[Title], exclude: set[str], limit: int = LIMIT) -> list[dict[str, Any]]:
    if not seeds:
        return []
    taste = profile(seeds)
    seen: set[str] = set()
    scored = []
    for c in candidates:
        if c.id in exclude or c.id in seen or c.adult:  # family app: never recommend adult titles
            continue
        seen.add(c.id)
        points, reason = score(c, taste)
        if points > 0:
            scored.append((points, c, reason))
    scored.sort(key=lambda x: -x[0])
    return [{**c.model_dump(exclude={"episodes"}), "episodes": [], "reason": r} for _, c, r in scored[:limit]]


def strongest_genres(seeds: list[Seed], kind: str) -> list[str]:
    weights: dict[str, float] = defaultdict(float)
    for s in seeds:
        if s.title.kind == kind:
            for g in s.title.genres:
                weights[g] += s.weight
    return sorted(weights, key=lambda g: -weights[g])[:TOP_GENRES]


async def library_seeds(state: Any, username: str) -> list[Seed]:
    """Library titles (resolved the same way as the Library page) plus this account's My List."""
    from app.releases import normalize
    from app.routers.library import cached_titles, file_identity, resolve_title

    def rows() -> tuple[list[dict[str, Any]], list[str]]:
        with state.db.connect() as conn:
            media = [
                dict(r)
                for r in conn.execute(
                    "SELECT media.*, p.position, p.updated_at FROM media LEFT JOIN user_playback p "
                    "ON p.media_id = media.id AND p.username = ?",
                    (username,),
                )
            ]
            saved = [
                r["payload"] for r in conn.execute("SELECT payload FROM user_watchlist WHERE username=?", (username,))
            ]
        return media, saved

    media, saved = await asyncio.to_thread(rows)
    cached = await asyncio.to_thread(cached_titles, state, username)  # the shared rows and its own (PT-88b)
    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in media:
        kind, name, year = file_identity(row)
        if kind == "audio":
            continue
        g = groups.setdefault((kind, normalize(name), year), {"kind": kind, "name": name, "year": year, "rows": []})
        g["rows"].append(row)
    limit = asyncio.Semaphore(4)

    async def resolve(g: dict[str, Any]) -> Seed | None:
        async with limit:
            title = await resolve_title(state, g["kind"], g["name"], g["year"], cached)
        if title is None:
            return None
        watched_at = max(((r["updated_at"] or 0) for r in g["rows"] if (r["position"] or 0) > 60), default=0.0)
        return Seed(title, WATCHED if watched_at else IN_LIBRARY, watched_at, max(r["mtime"] for r in g["rows"]))

    seeds = [s for s in await asyncio.gather(*(resolve(g) for g in groups.values())) if s]
    have = {s.title.id for s in seeds}
    for payload in saved:
        try:
            title = Title.model_validate(json.loads(payload))
        except (ValueError, TypeError):
            continue
        if title.id not in have:
            have.add(title.id)
            seeds.append(Seed(title, SAVED))
    return seeds


# Persist delivered slates, not inferred watch events. A stable six-hour slate avoids
# reshuffling on every tab visit; explicit refresh moves to a new generation.
SLATE_TTL = 6 * 3600
REPEAT_COOLDOWN = 7 * 86400
# Saving a slate is bookkeeping: the computed slate is the answer even when the save can't get the write lock in time
# (a locked database made this a 500 after 10 s: round-5b QA). The next visit computes and saves it again.
SAVE_WAIT_MS = 2000


def _try_save(write: Any) -> None:
    """Run one slate write (blocking), waiting at most SAVE_WAIT_MS for the lock; a locked database is logged."""
    try:
        write()
    except sqlite3.OperationalError as exc:
        log.warning("recommendations not saved", extra={"error": str(exc)[:200]})


def account_lock(state: Any, username: str) -> asyncio.Lock:
    if not hasattr(state.db, "recommendation_locks"):
        state.db.recommendation_locks = {}
    return state.db.recommendation_locks.setdefault(username, asyncio.Lock())  # type: ignore[no-any-return]


def key(title: Title | dict[str, Any]) -> tuple[str, str]:
    return (title.kind, title.id) if isinstance(title, Title) else (title["kind"], title["id"])


def select_diverse(candidates: list[Title], seeds: list[Seed], shown: dict[tuple[str, str], float],
                   salt: str, now: float, limit: int, *, explore: bool = False) -> list[Title]:
    taste = profile(seeds)
    remaining = [c for c in candidates if not c.adult]  # family app: never recommend adult titles
    selected: list[Title] = []
    genres: Counter[str] = Counter()
    decades: Counter[str] = Counter()
    while remaining and len(selected) < limit:
        def order(t: Title) -> tuple[float, float, float]:
            last = shown.get(key(t), 0)
            recent = last > now - REPEAT_COOLDOWN
            jitter = int(hashlib.sha256(f"{salt}:{t.kind}:{t.id}".encode()).hexdigest()[:8], 16) / 0xffffffff
            relevance = score(t, taste)[0]
            diversity = sum(genres[g] for g in t.genres[:2]) * 0.45 + decades[t.year[:3]] * 0.2
            points = (min(relevance, 2) * 0.25 if explore else relevance) + jitter - diversity
            return float(recent), last if recent else 0, -points
        chosen = min(remaining, key=order)
        remaining.remove(chosen)
        selected.append(chosen)
        genres.update(chosen.genres[:2])
        decades[chosen.year[:3]] += 1
    return selected


def account_stamp(conn: Any, username: str) -> float:
    row = conn.execute("SELECT created_at FROM account_activity WHERE username=?", (username,)).fetchone()
    if row is None:
        raise HTTPException(401, "Account no longer exists")
    return float(row[0])


def assert_account(conn: Any, username: str, stamp: float) -> None:
    if account_stamp(conn, username) != stamp:
        raise HTTPException(401, "Account has changed; sign in again")


def _stamp(state: Any, username: str) -> float:
    with state.db.connect() as conn:
        return account_stamp(conn, username)


async def recommendations(state: Any, username: str, *, refresh: bool = False) -> dict[str, Any]:
    expected_stamp = await asyncio.to_thread(_stamp, state, username)  # off the loop: disk stalls froze the site
    async with account_lock(state, username):
        result = await _recommendations(state, username, refresh=refresh, expected_stamp=expected_stamp)
        public = {k: v for k, v in result.items() if not k.startswith("_")}
        for section in ("for_you", "explore"):
            public[section] = [t for t in public[section] if t is not None]
        return _within_level(state, username, public)


def _within_level(state: Any, username: str, public: dict[str, Any]) -> dict[str, Any]:
    """Day 36 (docs/PARENTAL.md): a person with a ratings level is offered nothing above it, nothing unrated. The
    slate is stored whole (and returned as stored while it is fresh), so this is applied on the way out, every time."""
    from app import ratings

    if not ratings.restricted(state, username):
        return public
    keep = ratings.keeper(state, username)
    hero = public.get("hero")
    out = {**public, "hero": hero if isinstance(hero, dict) and keep(hero.get("id")) else None}
    for section in ("for_you", "explore"):
        out[section] = [t for t in public.get(section) or [] if isinstance(t, dict) and keep(t.get("id"))]
    ratings.counted("recommendations", sum(len(public.get(s) or []) - len(out[s]) for s in ("for_you", "explore")))
    return out


async def _recommendations(state: Any, username: str, *, refresh: bool, expected_stamp: float) -> dict[str, Any]:
    now = time.time()
    def snapshot() -> tuple[Any, Any]:
        with state.db.connect() as conn:
            conn.execute("BEGIN")
            assert_account(conn, username, expected_stamp)
            stored = conn.execute("SELECT * FROM recommendation_slates WHERE username=?", (username,)).fetchone()
            feedback = conn.execute("SELECT * FROM recommendation_feedback WHERE username=?", (username,)).fetchall()
            conn.execute("COMMIT")
            return stored, feedback

    stored, feedback = await asyncio.to_thread(snapshot)
    previous: dict[str, Any] | None = json.loads(stored["payload"]) if stored else None
    dismissed = {(r["kind"], r["title_id"]) for r in feedback if r["dismissed"]}
    shown = {(r["kind"], r["title_id"]): r["shown_at"] for r in feedback}
    if (stored and previous is not None and not refresh and stored["created_at"] > now - SLATE_TTL
            and not previous.get("_repair") and not previous.get("stale")):
        return previous
    repairing = bool(previous and previous.get("_repair") and not refresh and stored["created_at"] > now - SLATE_TTL)
    generation = stored["generation"] + (0 if repairing else 1) if stored else 0
    seeds = await library_seeds(state, username)
    wanted: set[tuple[Any, str, int]] = set()
    for kind in ("movie", "series"):
        strongest = strongest_genres(seeds, kind)[:2]
        for genre in strongest:
            wanted.add((kind, genre, 0))
            wanted.add((kind, genre, 100 * (1 + generation % 3)))
        other = [g for g in GENRES if g not in strongest]
        for offset in (0, len(other) // 2):
            wanted.add((kind, other[(generation + offset) % len(other)], 0))
    pages = await asyncio.gather(
        *(state.entertainment.popular(kind, genre, skip) for kind, genre, skip in sorted(wanted)),
        return_exceptions=True,
    )
    candidates = {key(t): t for page in pages if isinstance(page, list) for t in page}
    excluded = dismissed | {key(s.title) for s in seeds}
    degraded = any(isinstance(p, Exception) for p in pages)
    if degraded:
        if previous:
            # Current eligibility still applies when providers fail.
            old = dict(previous)
            old["for_you"] = [t if t and key(t) not in excluded else None for t in old["for_you"]]
            old["explore"] = [t if t and key(t) not in excluded else None for t in old.get("explore", [])]
            if old.get("hero") and key(old["hero"]) in excluded:
                old["hero"] = None
            old["stale"] = True
            def retain() -> None:
                with state.db.connect() as conn:
                    conn.execute(f"PRAGMA busy_timeout={SAVE_WAIT_MS}")
                    conn.execute("BEGIN IMMEDIATE")
                    assert_account(conn, username, expected_stamp)
                    conn.execute("UPDATE recommendation_slates SET payload=? WHERE username=?",
                                 (json.dumps(old), username))
                    conn.execute("COMMIT")
            await asyncio.to_thread(_try_save, retain)
            return old
        if not candidates:
            raise ProviderError("Recommendations are unavailable right now.")
    from app import ratings

    keep = ratings.keeper(state, username)  # day 36: a person's level narrows what can be picked, not only shown
    pool = [t for k, t in candidates.items() if k not in excluded and keep(t.id)]
    salt = f"{username}:{generation}"
    leading = [t for t in pool if t.backdrop or t.poster]
    heroes = select_diverse(leading, seeds, shown, salt, now, 1)
    used = {key(t) for t in heroes}
    taste = profile(seeds)
    relevant = [t for t in pool if key(t) not in used and (not seeds or score(t, taste)[0] > 0)]
    personal = select_diverse(relevant, seeds, shown, salt, now, 10)
    used.update(key(t) for t in personal)
    explore = select_diverse([t for t in pool if key(t) not in used], seeds, shown, salt, now, 10, explore=True)

    def card(t: Title, discovery: bool = False) -> dict[str, Any]:
        reason = score(t, taste)[1] if seeds and not discovery else ""
        return {**t.model_dump(exclude={"episodes"}, context={"raw_poster": True}), "episodes": [],
                "reason": reason or discovery_reason(t, taste)}

    result: dict[str, Any] = {"hero": card(heroes[0]) if heroes else None, "for_you": [card(t) for t in personal],
              "explore": [card(t, True) for t in explore], "because": None, "stale": degraded,
              "personalized": bool(seeds)}
    if repairing and previous is not None:
        # Keep surviving slots in place; use newly ranked candidates only for holes.
        available = ([result["hero"]] if result["hero"] else []) + result["for_you"] + result["explore"]
        survivors = ([previous["hero"]] if previous["hero"] else []) + previous["for_you"] + previous["explore"]
        occupied = {key(t) for t in survivors if t is not None}
        available = [t for t in available if key(t) not in occupied]
        result = dict(previous)
        unresolved = []
        for section, index in result.pop("_repair"):
            replacement = available.pop(0) if available else None
            if replacement is None:
                unresolved.append([section, index])
            if section == "hero":
                result["hero"] = replacement
            else:
                result[section][index] = replacement
        result["_repair"] = unresolved
        result["stale"] = False

    def save() -> None:
        body = json.dumps(result)  # before taking the lock
        with state.db.connect() as conn:
            conn.execute(f"PRAGMA busy_timeout={SAVE_WAIT_MS}")
            conn.execute("BEGIN IMMEDIATE")
            assert_account(conn, username, expected_stamp)
            conn.execute(
                "INSERT INTO recommendation_slates VALUES(?,?,?,?) ON CONFLICT(username) DO UPDATE SET "
                "generation=excluded.generation,created_at=excluded.created_at,payload=excluded.payload",
                (username, generation, stored["created_at"] if repairing else now, body),
            )
            for title in ([result["hero"]] if result["hero"] else []) + result["for_you"] + result["explore"]:
                if title is None:
                    continue
                conn.execute(
                    "INSERT INTO recommendation_feedback(username,kind,title_id,shown_at) VALUES(?,?,?,?) "
                    "ON CONFLICT(username,kind,title_id) DO UPDATE SET shown_at=excluded.shown_at",
                    (username, title["kind"], title["id"], now),
                )
            if not legalhold.active():  # legal hold: cooled rows stay; select_diverse compares shown_at itself
                conn.execute("DELETE FROM recommendation_feedback WHERE username=? AND dismissed=0 AND shown_at<?",
                             (username, now - REPEAT_COOLDOWN))
            conn.execute("COMMIT")

    await asyncio.to_thread(_try_save, save)
    return result


async def feedback(state: Any, username: str, kind: str, identity: str, *, dismissed: bool) -> None:
    stamp = await asyncio.to_thread(_stamp, state, username)
    async with account_lock(state, username):
        def write() -> None:
            with state.db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                assert_account(conn, username, stamp)
                conn.execute(
                    "INSERT INTO recommendation_feedback(username,kind,title_id,dismissed) VALUES(?,?,?,?) "
                    "ON CONFLICT(username,kind,title_id) DO UPDATE SET dismissed=excluded.dismissed",
                    (username, kind, identity, int(dismissed)),
                )
                row = conn.execute("SELECT payload FROM recommendation_slates WHERE username=?", (username,)).fetchone()
                if row:
                    slate = json.loads(row[0])
                    undo_key = f"{kind}:{identity}"
                    undo = slate.setdefault("_undo", {})
                    holes = slate.setdefault("_repair", [])
                    if dismissed and undo_key not in undo:
                        if slate.get("hero") and key(slate["hero"]) == (kind, identity):
                            undo[undo_key] = ["hero", 0, slate["hero"]]
                            slate["hero"] = None
                            holes.append(["hero", 0])
                        for section in ("for_you", "explore"):
                            for index, title in enumerate(slate[section]):
                                if title and key(title) == (kind, identity):
                                    undo[undo_key] = [section, index, title]
                                    slate[section][index] = None
                                    holes.append([section, index])
                    elif not dismissed and undo_key in undo:
                        section, index, title = undo.pop(undo_key)
                        if section == "hero":
                            slate["hero"] = title
                        else:
                            slate[section][index] = title
                        slate["_repair"] = [slot for slot in holes if slot != [section, index]]
                    conn.execute("UPDATE recommendation_slates SET payload=? WHERE username=?",
                                 (json.dumps(slate), username))
                conn.execute("COMMIT")
        await asyncio.to_thread(write)
