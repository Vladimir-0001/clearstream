"""Still only in cinemas (docs/GET-AND-PLAY.md "Still only in cinemas").

A film that opened in cinemas a few weeks ago and has no digital, disc or TV release anywhere yet has no real WEB or
BluRay copy. A copy labelled that way is almost always a fake, or a recording of a cinema screen under a false label
(the 12-25 case). So while a film is in that window, Get & play and Auto-get never take such a copy by themselves:
the copies are pushed to the bottom of the list with the words below, and a press that finds nothing else asks once
("Get & play anyway") instead of quietly taking one. Nothing is ever hidden, blocked or deleted, and a copy picked by
hand from the chooser starts as before. Honestly labelled cinema recordings (cams) keep today's rules.

**The window.** From TMDB's ``release_dates``, which the artwork lookup and the age-rating sweep already fetch (no
new request in a search or a Play): the earliest cinema date (types 2, 3) in any country, and the earliest digital,
physical or TV date (types 4, 5, 6) in any country. The rule holds from before the cinema date until 120 days after
it, and lifts 14 days before a known digital date. A film without a cinema date, or whose dates we don't have yet,
or any error: the rule is off (no words, no wait). Dates of films under 120 days old are asked again daily.

**Lifted for a film the household has.** As soon as one copy of the film in the library is checked healthy
(``media_health``) and someone has watched at least half of one, the rule is off for that film. The check runs in a
worker thread, never in a search's path; until it is in, the rule holds.

**Counted, never named.** One log line per film per day where it fires: film id, age in days, the digital gap and
how many copies it pushed down. Never a title, and never written inside a request (``flush``).
CLEARSTREAM_CINEMA_ONLY=false turns all of it off.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

log = logging.getLogger("clearstream.cinema")

WINDOW_DAYS = 120  # after the earliest cinema date
EARLY_DAYS = 14  # the rule lifts this long before a known digital/physical/TV date
WORDS = "Still only in cinemas"
SENTENCE = "These copies are probably fake or filmed off a screen."
ANYWAY = "Get & play anyway"
LABELLED = frozenset({"web", "webdl", "webrip", "bluray", "remux"})  # releases.parse_quality's sources
THEATRICAL = (2, 3)  # TMDB release types: limited, theatrical
HOME = (4, 5, 6)  # digital, physical, TV
REFRESH = 86400  # dates of a film still in its window are asked again after this
WANTED_MAX = 500  # films searched lately, which the sweep asks about first
EXEMPT_FOR = 600  # a library check stands this long
LOGGED_MAX = 2000

enabled = True  # main.py: settings.cinema_only
# Set by ``ratings.of``: film id -> (earliest cinema date, earliest digital date) as ISO dates, or None when unknown.
dates_of: Callable[[str], tuple[str | None, str | None] | None] | None = None
# Set by ``attach``: (film id, title) -> the household has a healthy copy someone watched at least half of. Blocking.
exempt_check: Callable[[str, Any], bool] | None = None

_wanted: OrderedDict[str, float] = OrderedDict()  # film id -> when it was last searched
_exempt: dict[str, tuple[float, bool]] = {}  # film id -> (until, exempt)
_checking: set[str] = set()
_logged: dict[str, str] = {}  # film id -> the day its line was written
_fired: dict[str, tuple[int, int | None, int]] = {}  # film id -> (age, gap, copies), until ``flush``
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FILM = re.compile(r"^tt\d{5,12}$")


def _day(value: Any) -> str | None:
    text = str(value or "")[:10]
    return text if _ISO.fullmatch(text) else None


def window(details: dict[str, Any]) -> tuple[str | None, str | None]:
    """(earliest cinema date, earliest digital/physical/TV date) of a TMDB film's ``release_dates``, any country."""
    cinema: list[str] = []
    home: list[str] = []
    for block in ((details.get("release_dates") or {}).get("results") or []):
        if not isinstance(block, dict):
            continue
        for row in block.get("release_dates") or []:
            if not isinstance(row, dict) or (day := _day(row.get("release_date"))) is None:
                continue
            if row.get("type") in THEATRICAL:
                cinema.append(day)
            elif row.get("type") in HOME:
                home.append(day)
    return min(cinema, default=None), min(home, default=None)


def ages(cinema: str | None, home: str | None, today: dt.date) -> tuple[int, int | None] | None:
    """(days since the cinema date, days since the digital date or None) when the rule holds today, else None."""
    if not cinema:
        return None
    try:
        opened = dt.date.fromisoformat(cinema)
        out = dt.date.fromisoformat(home) if home else None
    except ValueError:
        return None
    if today >= opened + dt.timedelta(days=WINDOW_DAYS):
        return None
    if out is not None and today >= out - dt.timedelta(days=EARLY_DAYS):
        return None
    return (today - opened).days, (today - out).days if out else None


def still_only(cinema: str | None, home: str | None, today: dt.date) -> bool:
    return ages(cinema, home, today) is not None


def want(film: str) -> None:
    """A film was searched: the sweep asks for its dates first (it may not be in the library or the catalog lists)."""
    if not _FILM.fullmatch(film or ""):
        return
    _wanted[film] = time.time()
    _wanted.move_to_end(film)
    while len(_wanted) > WANTED_MAX:
        _wanted.popitem(last=False)


def wanted(now: float | None = None) -> list[str]:
    """Films searched in the last day, latest first."""
    now = time.time() if now is None else now
    return [f for f, at in reversed(_wanted.items()) if now - at < REFRESH]


def _exempt_now(film: str, title: Any) -> bool:
    """The library's answer if it is in; else start the check in a worker thread and hold the rule meanwhile."""
    found = _exempt.get(film)
    now = time.monotonic()
    if found is not None and found[0] > now:
        return found[1]
    if exempt_check is None or title is None or film in _checking:
        return found[1] if found else False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return found[1] if found else False
    _checking.add(film)

    def done(job: asyncio.Future[bool]) -> None:
        _checking.discard(film)
        ok = not job.cancelled() and job.exception() is None
        _exempt[film] = (time.monotonic() + (EXEMPT_FOR if ok else 60), bool(ok and job.result()))
        if len(_exempt) > LOGGED_MAX:
            _exempt.pop(next(iter(_exempt)), None)

    check = exempt_check
    loop.run_in_executor(None, check, film, title).add_done_callback(done)
    return found[1] if found else False


def fires(film: str | None, title: Any = None, today: dt.date | None = None) -> tuple[int, int | None] | None:
    """(cinema age, digital gap) when the rule holds for this film now, else None. Any doubt is None: no dates, an
    error, the switch off, a household that has and watched the film."""
    if not enabled or not film:
        return None
    try:
        want(film)
        known = dates_of(film) if dates_of is not None else None
        if not known:
            return None
        found = ages(known[0], known[1], today or dt.datetime.now(dt.timezone.utc).date())
        if found is None or _exempt_now(film, title):
            return None
        return found
    except Exception:  # noqa: BLE001 - the rule never stands between a person and Play
        log.debug("cinema rule skipped", exc_info=True)
        return None


def labelled(r: dict[str, Any]) -> bool:
    """A copy whose name says it is a WEB or BluRay release (not one that says it is a cinema recording)."""
    quality = r.get("quality") or {}
    return (quality.get("source") in LABELLED and not quality.get("cam") and r.get("tier") != "cam")


def mark(releases: list[dict[str, Any]], film: str | None, title: Any = None,
         today: dt.date | None = None) -> int:
    """Mark the WEB/BluRay-labelled copies of a film still only in cinemas (``cinema``: ``releases.group`` pushes
    them down with the words). Returns how many; one log line per film per day."""
    found = fires(film, title, today)
    count = 0
    for r in releases:
        if found is not None and labelled(r):
            r["cinema"] = True
            count += 1
        else:
            r.pop("cinema", None)
    if found is not None and count and film:
        day = (today or dt.datetime.now(dt.timezone.utc).date()).isoformat()
        if _logged.get(film) != day:
            if len(_logged) > LOGGED_MAX:
                _logged.clear()
            _logged[film] = day
            _fired[film] = (found[0], found[1], count)
    return count


def flush() -> int:
    """Write the lines of the films the rule fired for since the last flush. Called by the background sweep
    (``ratings.round``), never inside a request: a line written there would share the request's id with the access
    line, which carries the client's address (docs/SECURITY.md "Day 32: the persisted log")."""
    lines = list(_fired.items())
    _fired.clear()
    for film, (age, gap, copies) in lines:
        log.info("cinema rule fired", extra={"film": film, "cinema_age_days": age, "digital_gap_days": gap,
                                             "copies": copies})
    return len(lines)


def note(choices: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The answer's words when a film's copies were pushed down: {"title", "note", "anyway"}; ``anyway``: some copy
    is held back by this rule alone, so one press may still take it."""
    copies = [r for c in choices for r in (c["release"], *(c.get("alternates") or []))]
    if not any(r.get("cinema") for r in copies):
        return None
    return {"title": WORDS, "note": SENTENCE, "anyway": any(r.get("anyway") for r in copies)}


def attach(state: Any, on: bool) -> None:
    """main.py: the switch, and the library check (``exempt_check``) on the app's database."""
    global enabled, exempt_check
    enabled = bool(on)
    exempt_check = (lambda film, title: watched_here(state, title)) if on else None


def watched_here(state: Any, title: Any) -> bool:
    """Blocking. Does the library hold a healthy copy of this film, and has someone watched at least half of one?"""
    from app.watch import local_matches, target_for

    ids = [m["media"]["id"] for m in local_matches(state.db, title, target_for(title), "")]
    if not ids:
        return False
    marks = ",".join("?" * len(ids))
    with state.db.connect() as conn:
        healthy = conn.execute(f"SELECT 1 FROM media_health WHERE status='ok' AND media_id IN ({marks}) "  # noqa: S608
                               "LIMIT 1", ids).fetchone()
        watched = conn.execute(f"SELECT 1 FROM user_playback WHERE media_id IN ({marks}) AND duration > 0 "  # noqa: S608
                               "AND position >= duration * 0.5 LIMIT 1", ids).fetchone()
    return bool(healthy and watched)


def reset() -> None:
    """Tests: forget every cache."""
    _wanted.clear()
    _exempt.clear()
    _checking.clear()
    _logged.clear()
    _fired.clear()
