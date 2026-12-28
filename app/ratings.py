"""Official age ratings and each person's "Ratings allowed" (day 36; docs/PARENTAL.md).

**Where a rating comes from.** TMDB, through the key the administrator already gave the artwork connector. Its
``release_dates`` (films) and ``content_ratings`` (shows) say what the country's board gave a title, and sometimes why
("language, violence"). They ride on the artwork lookup's own call (``append_to_response``), so a new title costs
nothing extra; the rest of the library is filled by the same sweep, a few titles a round, through the same gap and
429 stop (``Ratings.round``). A title no board rated, or one TMDB can't match, is **unrated**: never a guess from its
genre, never a descriptor made up.

**What it keeps.** One versioned JSON file beside the artwork picks (``ratings.json``): imdb id -> certification,
descriptors, when it was asked. It is household state: a rating says nothing that the title's own page doesn't.

**Who it limits.** A person ("who's watching": an account) has a level: Kids, Older kids, Teens or Everything
(``user_ratings``, one row; none means Everything, so nothing changes for anyone until a grown-up sets it). The
server applies it where titles are listed, found, played and added (see docs/PARENTAL.md "What is enforced where"):
a title above the level, or with no rating, is simply not there for that person (**fail closed**), and a play or an
add of one is refused with a plain 4xx sentence. Only the administrator sets a level.

Nothing here logs a title or a person's level. Only counts.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import logging
import os
import re
import sqlite3
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from app import cinema

log = logging.getLogger("clearstream.ratings")

FILE_NAME = "ratings.json"
FILE_VERSION = 1
MAX_TITLES = 8000
FRESH = 60 * 86400  # a rated title is asked again after this
UNRATED_RETRY = 7 * 86400  # TMDB knows the title, no board in the country rated it: asked again after this
MISSING_RETRY = 14 * 86400  # TMDB can't match the title at all
FAILED_RETRY = 3600  # a lookup that failed (network, 5xx)
ROUND_TITLES = 30  # per sweep round (10 min): about 60 TMDB calls, 15 s at the artwork gap; a few hundred an hour
SAVE_EVERY = 1  # rounds that changed something are always saved (a round is rare and the file is small)

# --- the levels -------------------------------------------------------------------------------------------------
LEVELS = ("kids", "older", "teens", "all")
WORDS = {"kids": "Kids", "older": "Older kids", "teens": "Teens", "all": "Everything"}
RANK = {"kids": 1, "older": 2, "teens": 3, "all": 4}  # a level allows the ratings of rank <= its own
LEVEL_LINES = {
    "kids": "Kids: G, TV-Y, TV-Y7 and TV-G.",
    "older": "Older kids: also PG and TV-PG.",
    "teens": "Teens: also PG-13 and TV-14.",
    "all": "Everything: no limit, as before.",
}
ASK = "Ask a grown-up to change your ratings in Settings."
GRANT_SECONDS = 4 * 3600  # a copy offered for an allowed title may be added this long after (a Get & play, a Download)
GRANT_MAX = 600  # links kept per person

# Certification -> rank (1 kids, 2 older kids, 3 teens, 4 adults only). A certification not listed has no rank: it is
# unrated, for a person with a level as much as a title with none ("NR", "Not Rated", a board we don't know). These
# tables are the boards' own words, matched to the levels by the closest US meaning; docs/PARENTAL.md lists them.
_US = {"G": 1, "TV-Y": 1, "TV-Y7": 1, "TV-Y7-FV": 1, "TV-G": 1, "PG": 2, "TV-PG": 2, "PG-13": 3, "TV-14": 3,
       "R": 4, "NC-17": 4, "TV-MA": 4}
TABLES: dict[str, dict[str, int]] = {
    "US": _US,
    "GB": {"U": 1, "PG": 2, "12": 3, "12A": 3, "15": 3, "18": 4, "R18": 4},
    "CA": {"G": 1, "PG": 2, "14A": 3, "18A": 4, "R": 4, "A": 4},
    "AU": {"G": 1, "PG": 2, "M": 3, "MA15+": 3, "R18+": 4},
    "DE": {"0": 1, "6": 1, "12": 2, "16": 3, "18": 4},
    "FR": {"U": 1, "10": 2, "12": 2, "16": 3, "18": 4},
}
DEFAULT_COUNTRY = "US"
# Release types, best first: the rating a film carries in the cinema, then its digital, physical, TV releases.
_TYPE_ORDER = {3: 0, 2: 1, 4: 2, 5: 3, 1: 4, 6: 5}
_DESCRIPTOR = re.compile(r"^[A-Za-z][A-Za-z ,&'/\-]{0,38}$")
MAX_DESCRIPTORS = 6

# Set by ``of``: entertainment.Title reads it as it is serialized (as arttint's ``tint_of``).
_TT = re.compile(r"^tt\d{5,12}$")
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def country_of(settings: Any) -> str:
    found = str(getattr(settings, "ratings_country", DEFAULT_COUNTRY) or "").strip().upper()
    if found in TABLES:
        return found
    log.warning("ratings country not supported; using the default", extra={"supported": ",".join(sorted(TABLES))})
    return DEFAULT_COUNTRY


def clean_cert(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).upper()[:12] if isinstance(value, str) else ""


def clean_descriptors(value: Any) -> list[str]:
    """TMDB's own words for why, as it gave them: only plain words, a few, no repeats. Nothing is ever added."""
    out: list[str] = []
    for raw in value if isinstance(value, list) else []:
        word = raw.strip() if isinstance(raw, str) else ""
        if _DESCRIPTOR.fullmatch(word) and word.lower() not in {w.lower() for w in out}:
            out.append(word)
    return out[:MAX_DESCRIPTORS]


def certification(kind: str, details: dict[str, Any], country: str) -> tuple[str, list[str]]:
    """The country's certification and descriptors from a TMDB title's ``release_dates`` (film) or ``content_ratings``
    (show), or ("", []) when no board of the country rated it."""
    if kind == "movie":
        for block in ((details.get("release_dates") or {}).get("results") or []):
            if not isinstance(block, dict) or block.get("iso_3166_1") != country:
                continue
            rows = [r for r in block.get("release_dates") or [] if isinstance(r, dict) and clean_cert(
                r.get("certification"))]
            rows.sort(key=lambda r: _TYPE_ORDER.get(r.get("type"), 9))  # type: ignore[arg-type]
            if rows:
                return clean_cert(rows[0]["certification"]), clean_descriptors(rows[0].get("descriptors"))
        return "", []
    for row in ((details.get("content_ratings") or {}).get("results") or []):
        if isinstance(row, dict) and row.get("iso_3166_1") == country and clean_cert(row.get("rating")):
            return clean_cert(row["rating"]), clean_descriptors(row.get("descriptors"))
    return "", []


def admits(level: str, rank: int | None) -> bool:
    """Does ``level`` allow a title of this rank? Everything allows all, rated or not; any other level allows only a
    rated title at or under it (an unrated one never: fail closed)."""
    if level == "all" or level not in RANK:
        return level == "all"
    return rank is not None and rank <= RANK[level]


def _dates(entry: Any) -> dict[str, Any]:
    """The release-date fields of an entry (read file or memory), kept when the entry is rebuilt."""
    if not isinstance(entry, dict) or entry.get("w") != 1:
        return {}
    return {"w": 1, **{k: entry[k] for k in ("th", "dg") if isinstance(entry.get(k), str) and _ISO.fullmatch(entry[k])}}


def _in_window(cinema_date: Any, now: float) -> bool:
    if not isinstance(cinema_date, str) or not _ISO.fullmatch(cinema_date):
        return False
    return dt.datetime.fromtimestamp(now, dt.timezone.utc).date() < (
        dt.date.fromisoformat(cinema_date) + dt.timedelta(days=cinema.WINDOW_DAYS))


class Ratings:
    """The household titles' ratings (the file) and each account's level (the table's rows), read by every request."""

    def __init__(self, path: Path | None, country: str = DEFAULT_COUNTRY) -> None:
        self.path, self.country = path, country
        # imdb id -> {"c": cert, "d": [...], "s": state, "at": when, "t": tmdb id}; a film's also "w": 1 once its
        # release dates were read, with "th"/"dg" the earliest cinema / digital date when known (``cinema.window``)
        self.entries: dict[str, dict[str, Any]] = {}
        self.levels: dict[str, str] = {}  # account -> level, only those that are not Everything
        self.levels_loaded = False
        self.changed: Callable[[str], None] | None = None  # identity -> drop serialized copies
        self.calls = 0  # TMDB calls the sweep's own rounds made, for tests and logs
        self.grants: dict[str, dict[str, float]] = {}  # account -> link digest -> expiry (``grant``)
        self.wanted: set[str] = set()  # films ``cinema`` wants dates of, as of this round

    # --- the titles ---------------------------------------------------------------------------------------------
    def rank(self, identity: str | None) -> int | None:
        entry = self.entries.get(identity or "")
        return None if not entry or entry.get("s") != "ok" else TABLES[self.country].get(str(entry.get("c") or ""))

    def get(self, identity: str | None) -> tuple[str, list[str]] | None:
        """(certification, descriptors) to show for a title, or None when it is unrated (no badge, no card)."""
        if self.rank(identity) is None:
            return None
        entry = self.entries[identity or ""]
        return str(entry["c"]), list(entry.get("d") or [])

    def due(self, identity: str, now: float) -> bool:
        entry = self.entries.get(identity)
        if entry is None:
            return True
        wait = {"ok": FRESH, "none": UNRATED_RETRY, "missing": MISSING_RETRY}.get(str(entry.get("s")), FAILED_RETRY)
        if entry.get("s") in ("ok", "none") and "w" not in entry and identity in self.wanted:
            return True  # a film searched lately whose dates were never read (an entry from before ``cinema``)
        if _in_window(entry.get("th"), now):
            wait = min(wait, cinema.REFRESH)  # a film still young: its digital date may appear any day
        return now - float(entry.get("at") or 0) >= wait

    def take(self, kind: str, identity: str, details: dict[str, Any], tmdb_id: int | None = None) -> bool:
        """A TMDB title's details (an artwork lookup's, or this module's own): keep what it says of this title. True
        when what a person is shown changed."""
        cert, notes = certification(kind, details, self.country)
        entry: dict[str, Any] = {"c": cert, "d": notes, "s": "ok" if cert else "none", "at": time.time()}
        tmdb = tmdb_id if tmdb_id is not None else details.get("id")
        if isinstance(tmdb, int):
            entry["t"] = tmdb
        if kind == "movie" and isinstance(details.get("release_dates"), dict):
            entry.update({"w": 1, **{k: v for k, v in zip(("th", "dg"), cinema.window(details), strict=True) if v}})
        else:
            entry.update(_dates(self.entries.get(identity)))
        return self._set(identity, entry)

    def note(self, identity: str, state: str) -> None:
        """A title asked about and not rated: "missing" (TMDB can't match it) or "failed" (try again soon). A failed
        ask never replaces a rating already known."""
        before = self.entries.get(identity)
        if state == "failed" and before and before.get("s") == "ok":
            before["at"] = time.time() - FRESH + FAILED_RETRY
            return
        self._set(identity, {"c": "", "d": [], "s": state, "at": time.time(), **(
            {"t": before["t"]} if before and "t" in before else {}), **_dates(before)})

    def dates(self, identity: str) -> tuple[str | None, str | None] | None:
        """``cinema.dates_of``: a film's (earliest cinema date, earliest digital date), None when never read."""
        entry = self.entries.get(identity)
        if not entry or "w" not in entry:
            return None
        return entry.get("th"), entry.get("dg")

    def _set(self, identity: str, entry: dict[str, Any]) -> bool:
        before = self.entries.get(identity)
        self.entries[identity] = entry
        shown = (before or {}).get("c") != entry["c"] or (before or {}).get("d") != entry["d"]
        if shown and self.changed is not None:
            self.changed(identity)
        return shown

    # --- the people ---------------------------------------------------------------------------------------------
    def level(self, username: str | None) -> str:
        return self.levels.get(username or "", "all")

    def restricted(self, username: str | None) -> bool:
        return self.level(username) != "all"

    def allows(self, username: str | None, identity: str | None) -> bool:
        level = self.level(username)
        return level == "all" or (bool(identity) and admits(level, self.rank(identity)))

    # --- the sweep ----------------------------------------------------------------------------------------------
    async def round(self, sources: Any, titles: Iterable[tuple[str, str]], limit: int = ROUND_TITLES) -> int:
        """Ask TMDB about up to ``limit`` due titles of ``titles`` ((kind, id), most wanted first), a few a round, on
        the artwork sweep's own gap and its 429 stop. Returns how many were asked."""
        from app.artsource import Limited

        cinema.flush()  # the rule's log lines, out of any request's context
        if not sources.store.ready("tmdb"):
            return 0
        asked, now = 0, time.time()
        self.wanted = set(cinema.wanted())  # films searched lately go first: a search may be of a film just out
        for kind, identity in [*(("movie", f) for f in self.wanted), *titles]:
            if asked >= limit:
                break
            if not self.due(identity, now):
                continue
            asked += 1
            try:
                await self._ask(sources, kind, identity)
            except Limited:
                log.info("ratings round ended: TMDB asked us to slow down")
                break
            except Exception as exc:  # noqa: BLE001 - one title's failure leaves the others
                log.info("a rating lookup failed", extra={"error": exc.__class__.__name__})
                self.note(identity, "failed")
        if asked:
            await asyncio.to_thread(self.save)
        return asked

    async def _ask(self, sources: Any, kind: str, identity: str) -> None:
        before = self.entries.get(identity)
        tmdb_id = before.get("t") if before and isinstance(before.get("t"), int) else await sources.find(kind, identity)
        if tmdb_id is None:
            self.note(identity, "missing")
            return
        extra = "release_dates" if kind == "movie" else "content_ratings"
        details = await sources.details(kind, tmdb_id, extra)
        if details is None:
            self.note(identity, "missing")
            return
        self.calls += 1
        self.take(kind, identity, details, tmdb_id)

    # --- the file -----------------------------------------------------------------------------------------------
    def load(self) -> None:
        if self.path is None:
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict) or raw.get("v") != FILE_VERSION or raw.get("country") != self.country:
            return  # another country's certifications are not this one's: the sweep asks again
        for identity, entry in list((raw.get("ratings") or {}).items())[-MAX_TITLES:]:
            if (_TT.fullmatch(str(identity)) and isinstance(entry, dict) and entry.get("s") in (
                    "ok", "none", "missing", "failed") and isinstance(entry.get("c", ""), str)):
                self.entries[identity] = {"c": clean_cert(entry.get("c")), "d": clean_descriptors(entry.get("d")),
                                          "s": entry["s"], "at": float(entry.get("at") or 0),
                                          **({"t": entry["t"]} if isinstance(entry.get("t"), int) else {}),
                                          **_dates(entry)}

    def save(self) -> None:
        if self.path is None:
            return
        if len(self.entries) > MAX_TITLES:
            for identity in sorted(self.entries, key=lambda i: float(self.entries[i].get("at") or 0))[
                    :len(self.entries) - MAX_TITLES]:
                self.entries.pop(identity, None)
        part = self.path.with_name(f".{self.path.name}.part")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            part.write_text(json.dumps({"v": FILE_VERSION, "country": self.country, "ratings": self.entries},
                                       separators=(",", ":")), encoding="utf-8")
            os.replace(part, self.path)
        except OSError:
            log.warning("ratings not saved", exc_info=True)


# --- the app's wiring ---------------------------------------------------------------------------------------------
def of(state: Any) -> Ratings:
    """The app's ratings (one per AppState), read by every ``Title`` as it is serialized."""
    found: Ratings | None = getattr(state, "_ratings", None)
    if found is None:
        from app import artwork, entertainment

        found = Ratings(artwork.directory(state.settings) / FILE_NAME, country_of(state.settings))
        found.load()
        state._ratings = found

        def changed(identity: str) -> None:
            for bodies in (getattr(state, "_title_bodies", None) or {}).values():
                for kind in ("movie", "series"):
                    bodies.pop((kind, identity), None)

        found.changed = changed
        entertainment.cert_of = found.get
        cinema.dates_of = found.dates
        try:
            load_levels(state)
        except sqlite3.Error:
            log.warning("ratings levels not read yet; they are read at the first ask")
    return found


def load_levels(state: Any) -> None:
    found = of(state)
    with state.db.connect() as conn:
        rows = conn.execute("SELECT username, level FROM user_ratings").fetchall()
    found.levels = {r["username"]: r["level"] for r in rows if r["level"] in RANK and r["level"] != "all"}
    found.levels_loaded = True


def level_of(state: Any, username: str | None) -> str:
    """The person's level ("all" for the administrator, for anyone never set, and for no one signed in)."""
    found = of(state)
    if not found.levels_loaded:
        load_levels(state)  # a failed read raises: never "Everything" by default for a table we couldn't read
    if not username or state.auth.is_admin(username):
        return "all"
    return found.level(username)


def restricted(state: Any, username: str | None) -> bool:
    return level_of(state, username) != "all"


def set_level(state: Any, username: str, level: str) -> None:
    """Set a person's level (the administrator's route only). ``all`` removes the row."""
    if level not in RANK:
        raise ValueError("Pick Kids, Older kids, Teens or Everything")
    # Round 4 review: the level and the devices it locks are one transaction. A level set after the child signed out
    # reaches the devices they were on only through ``lock_seen`` (no session of theirs is left there), so a busy
    # database must not save one without the other: sqlite3.Error leaves both as they were, for the route's 4xx.
    with state.db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if level == "all":
            conn.execute("DELETE FROM user_ratings WHERE username=?", (username,))
        else:
            conn.execute("INSERT INTO user_ratings(username, level) VALUES(?, ?) ON CONFLICT(username) "
                         "DO UPDATE SET level=excluded.level", (username, level))
            lock_seen(conn, state, username, level)
        # the stored Home slate was made for the old level: clear it atomically so it is made again at the next ask
        conn.execute("DELETE FROM recommendation_slates WHERE username=?", (username,))
        conn.execute("COMMIT")
    found = of(state)
    if level == "all":
        found.levels.pop(username, None)
    else:
        found.levels[username] = level
    found.levels_loaded = True
    found.grants.pop(username, None)
    from app.routers.playback import _forget

    _forget(state, username)  # and Continue watching, which was read for it


def lock_seen(conn: sqlite3.Connection, state: Any, username: str, level: str) -> None:
    """Day 36 round 3 (docs/PARENTAL.md "The lock"): a level set or lowered for someone locks every device they were
    on at once: each live session that saw them there (``sessions.seen``) and has fewer limits remembers them, as if
    the next listing had (``auth._stick``). Before, a level set after the child signed out locked nothing. On
    ``conn``, inside ``set_level``'s transaction (round 4); ``level`` is the person's new level."""
    import time

    rank = RANK[level]
    rows = conn.execute("SELECT s.token_hash, s.username, s.ratings_lock FROM sessions s, json_each(s.seen) j "
                        "WHERE j.value = ? AND s.expires_at > ?", (username, time.time())).fetchall()
    for r in rows:
        if RANK[level_of(state, r["username"])] <= rank:
            continue
        if r["ratings_lock"] and RANK[level_of(state, r["ratings_lock"])] <= rank:
            continue
        conn.execute("UPDATE sessions SET ratings_lock = ? WHERE token_hash = ?", (username, r["token_hash"]))


def forget(state: Any, username: str) -> None:
    """An account deleted: its level goes with it (the table's row goes in ``AuthService.delete_user``)."""
    of(state).levels.pop(username, None)
    of(state).grants.pop(username, None)


# --- asking ------------------------------------------------------------------------------------------------------
def allowed(state: Any, username: str | None, identity: str | None) -> bool:
    """May this person see and play this title? (Unrated and above their level: no.)"""
    return level_of(state, username) == "all" or of(state).allows(username, identity)


def keeper(state: Any, username: str | None) -> Callable[[str | None], bool]:
    """``allowed`` for one person, read once: for filtering a list of titles."""
    if level_of(state, username) == "all":
        return lambda _identity: True
    found = of(state)
    return lambda identity: found.allows(username, identity)


def _id_of(item: Any) -> str | None:
    return item.get("id") if isinstance(item, dict) else None


def only(state: Any, username: str | None, items: Iterable[Any],
         identity: Callable[[Any], str | None] = _id_of) -> list[Any]:
    """``items`` without the titles this person may not see. Anything that names no title is left out too (fail
    closed); an unrestricted person's list is returned as it is."""
    if level_of(state, username) == "all":
        return list(items)
    keep = keeper(state, username)
    return [t for t in items if keep(identity(t))]


def refusal(state: Any, identity: str | None) -> str:
    """The plain sentence for a title this person may not have. A 4xx's words are shown as written (app.js
    friendlyError); a 5xx's never are."""
    cert = of(state).get(identity)
    rated = f"This one is rated {cert[0]}." if cert else "This one has no age rating yet."
    return f"{rated} {ASK}"


def require(state: Any, username: str | None, identity: str | None) -> None:
    """Refuse (403, in words) a title this person's level doesn't allow."""
    if not allowed(state, username, identity):
        raise HTTPException(403, refusal(state, identity))


def counted(where: str, removed: int) -> None:
    if removed:
        log.info("titles left out by a ratings level", extra={"where": where, "filtered": removed})


# --- the idle screen, the title page and the player ask for the words ---------------------------------------------
def badge(state: Any, identity: str | None) -> dict[str, Any] | None:
    """{"cert", "notes"} for a title with a known rating, else None: true words or no words."""
    got = of(state).get(identity)
    return {"cert": got[0], "notes": got[1]} if got else None


# --- adding a download -------------------------------------------------------------------------------------------
# Get & play and Download add a *copy* (a link a release lookup offered), which names no title. A person with a level
# may add only a copy that a lookup of an allowed title offered to them, in the last few hours: the version list is
# asked per title (``require`` there), so this closes the way round it (a link made up by hand, a pasted magnet, an
# uploaded file). Their own offers only; nothing here is read by anyone else.
def _digest(link: str) -> str:
    return hashlib.blake2b(link.strip().encode("utf-8", "replace"), digest_size=12).hexdigest()


def _links(found: Any, out: list[str], depth: int = 0) -> None:
    if depth > 6 or len(out) > 400:
        return
    if isinstance(found, dict):
        for key, value in found.items():
            if key in ("torrent_url", "magnet_url") and isinstance(value, str) and value:
                out.append(value)
            elif isinstance(value, dict | list):
                _links(value, out, depth + 1)
    elif isinstance(found, list):
        for value in found[:200]:
            _links(value, out, depth + 1)


def grant(state: Any, username: str, found: Any) -> None:
    """Remember the copies this answer to a restricted person offers them (``found``: a release lookup's answer)."""
    if not restricted(state, username):
        return
    links: list[str] = []
    _links(found, links)
    book = of(state).grants.setdefault(username, {})
    now = time.time()
    for stale in [d for d, until in book.items() if until < now]:
        book.pop(stale, None)
    for link in links:
        book[_digest(link)] = now + GRANT_SECONDS
    while len(book) > GRANT_MAX:
        book.pop(min(book, key=lambda d: book[d]), None)


def require_grant(state: Any, username: str | None, *links: str | None) -> None:
    """Refuse (403, in words) a copy this person's level didn't offer them. Nothing to check without a level."""
    if not restricted(state, username):
        return
    book = of(state).grants.get(username or "", {})
    now = time.time()
    asked = [link for link in links if link]
    if not asked or any(book.get(_digest(link), 0) < now for link in asked):
        raise HTTPException(403, f"This download isn't one your ratings allow. {ASK}")


def refuse_adding(state: Any, username: str | None) -> None:
    """A pasted magnet or an uploaded file names no title to rate: a person with a level doesn't add them."""
    if restricted(state, username):
        raise HTTPException(403, f"Adding your own downloads isn't allowed with your ratings. {ASK}")


# --- the lock on switching people -------------------------------------------------------------------------------
# A person with a level on a shared screen must not become someone with fewer limits by tapping their tile: the tile
# of a grown-up is on the same device (a remembered account, or the TV's jar). So a switch to a person with a *higher*
# level than any person already on the device (signed in, or remembered: signing out parks the child's session, it
# doesn't remove it) asks for the "grown-up key": the administrator's password, or the household's PIN, which the
# administrator sets and which opens members' tiles only (never the administrator's: a PIN is six to eight digits).
PIN_KEY = "ratings_pin"
PIN_SHAPE = re.compile(r"\d{6,8}")  # review M2: six to eight digits (a million guesses at least)
PIN_GUARD = "\x00ratings-pin"  # the sign-in guard's name for wrong PINs: no username can hold a control character
LOCKED = "Switching to this person needs a grown-up. Enter the password or PIN to switch."


PIN_TAG = "v2:"  # round 3: a PIN set under the six-digit rule; one from round 1 (never released) counts as none


def _stored_pin(state: Any) -> str | None:
    stored = state.db.get_setting(PIN_KEY)
    return stored[len(PIN_TAG):] if stored and stored.startswith(PIN_TAG) else None


def pin_set(state: Any) -> bool:
    """Whether a household PIN can open a tile. A stored PIN without the round-3 tag (a 4-5 digit one from round 1,
    which can't be typed under the six-digit rule) is no PIN: the tiles say ``pin: false`` until a new one is set."""
    return _stored_pin(state) is not None


def set_pin(state: Any, pin: str | None) -> None:
    """The administrator's route only. ``None`` clears it (the administrator's password still opens every tile)."""
    from app.security import hash_password

    if pin is None:
        with state.db.connect() as conn:
            conn.execute("DELETE FROM settings WHERE key=?", (PIN_KEY,))
        return
    if not PIN_SHAPE.fullmatch(pin):
        raise ValueError("A PIN is six to eight digits")
    state.db.set_setting(PIN_KEY, PIN_TAG + hash_password(pin))


def pin_right(state: Any, pin: str) -> bool:
    from app.security import verify_password

    stored = _stored_pin(state)
    return bool(stored) and PIN_SHAPE.fullmatch(pin) is not None and verify_password(pin, stored or "")


def most_limited(state: Any, names: Iterable[str]) -> str | None:
    """The most limited person of these (review H1: whom a device's sessions remember), None when no one has a level."""
    ranked = sorted((RANK[level_of(state, n)], n) for n in set(names) if n)
    return ranked[0][1] if ranked and ranked[0][0] < RANK["all"] else None


def switch_locked(state: Any, target: str, device: Iterable[str]) -> bool:
    """Is a switch to ``target`` one that needs the key: a higher level than the most limited person on this device?"""
    names = set(device)
    names.discard(target)
    floor = min((RANK[level_of(state, n)] for n in names), default=RANK["all"])
    return RANK[level_of(state, target)] > floor
