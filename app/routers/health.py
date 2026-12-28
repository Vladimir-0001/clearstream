"""Library health: each file's last check, a check on demand, and the files that need replacing."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from app import connectors, display, health, ratings, subfinder, titlepick
from app.attribution import record_done
from app.deps import AdminCsrfDep, CsrfDep, SessionDep, StateDep
from app.qbit import QbitError
from app.ratelimit import RateLimiter
from app.routers.library import cached_titles

# Pentest PT-13: a member's per-id routes, as in routers/media.py; PT-16 (day 7): its rule for the list and the check.
from app.routers.media import (
    MemberMedia,
    _downloading_for_others,
    _hidden_from,
    _root_answers,
    _subtitle_list_verified,
    level_rows,
)

router = APIRouter(tags=["health"])
log = logging.getLogger(__name__)


@router.get("/api/media/{media_id}/health", dependencies=[MemberMedia])
async def media_health(media_id: int, state: StateDep, session: SessionDep) -> dict[str, Any]:
    """The last result, or ``{"status": "unchecked"}`` (never checked, or the file changed since). Spots players
    reported: those this account may see (health ``_PLAYED_VISIBLE``, day-4 review). Stored subtitle facts are
    reconciled against the player's live track list so the title sheet never promises subtitles that aren't there."""
    try:
        result, stamp = await asyncio.to_thread(health.stored_with_stamp, state.db, media_id, _viewer(state, session))
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Media not found") from exc
    if result.get("subtitles") is not None and stamp is not None:
        try:
            tracks, probed, live_stamp = await _subtitle_list_verified(media_id, state)
        except (HTTPException, LookupError, OSError):
            tracks, probed, live_stamp = None, False, None
        if tracks is not None and probed and live_stamp == stamp:
            live = health.facts_from_tracks(tracks)
            if live != result["subtitles"]:
                result = {**result, "subtitles": live}
                await asyncio.to_thread(health.update_subtitles, state.db, media_id, live, stamp)
    return result


def _viewer(state: StateDep, session: Any) -> str | None:
    """Whose view of player-reported spots: None for the administrator (every spot), else the username."""
    return None if state.auth.is_admin(session.username) else str(session.username)


@router.delete("/api/media/{media_id}/health/played", status_code=status.HTTP_204_NO_CONTENT,
               response_class=Response, dependencies=[MemberMedia])  # PT-13's rule, as every per-id route
def clear_played(media_id: int, state: StateDep, session: AdminCsrfDep,
                 at: int | None = Query(None, ge=0, le=1_000_000, description="Only the spot at these seconds")
                 ) -> Response:
    """The administrator forgets the spots players reported for this file, or the one at ``at`` (a false alarm;
    day-4 review, ``at``: day 5). Settings' Clear button. Not behind step-up: a cleared spot is re-reported by the
    next player that fails there, and the administrator can confirm it again. Day 27 (PT-94): in the activity log,
    with how many spots, never who reported them."""
    cleared = health.clear_played(state.db, media_id, at)
    record_done(state.db, session.username, "cleared-played-spots-of", _title(state, media_id),
                f"{cleared} at {at} s" if at is not None else f"{cleared}, all")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _nothing_found(state: StateDep, media_id: int, languages: list[str], fitting: bool = False) -> str:
    """Day 29 P0: what Find subtitles says when the provider has none: "No English subtitles found for this file.",
    why its own can't be used when they are pictures (PGS, VobSub), and when to try again. Day 30 (``fitting``): some
    were found but none fit this copy (made for a longer cut, or unreadable)."""
    from app.subtitles import _LANGUAGES

    names = " or ".join(_LANGUAGES.get(code, code.upper()) for code in languages) or "matching"
    try:
        with state.db.connect() as conn:
            row = conn.execute("SELECT json_extract(result, '$.subtitles') AS subs FROM media_health "
                               "WHERE media_id = ?", (media_id,)).fetchone()
        facts = json.loads(row["subs"]) if row and row["subs"] else {}
    except (sqlite3.Error, ValueError):
        facts = {}
    pictures = (" Its own subtitles are pictures, which the players can’t show."
                if facts.get("pictures") and not facts.get("languages") else "")
    what = f"No {names} subtitles that fit this copy were found." if fitting else \
        f"No {names} subtitles found for this file."
    return f"{what}{pictures} Try again tomorrow."


def _title(state: StateDep, media_id: int) -> str:
    """The file's library title, for the activity log (its id when the row is gone)."""
    try:  # review: run after the action, so a failed read names the file by its id rather than fail the answer
        with state.db.connect() as conn:
            row = conn.execute("SELECT title FROM media WHERE id = ?", (media_id,)).fetchone()
    except sqlite3.Error:
        row = None
    return str(row["title"]) if row else f"file {media_id}"


class PlayedConfirm(BaseModel):
    at_seconds: int = Field(ge=0, le=1_000_000)


@router.post("/api/media/{media_id}/health/played/confirm", status_code=status.HTTP_204_NO_CONTENT,
             response_class=Response, dependencies=[MemberMedia])  # PT-13's rule, as every per-id route
def confirm_played(media_id: int, body: PlayedConfirm, state: StateDep, session: AdminCsrfDep) -> Response:
    """The administrator confirms one player-reported spot, so every account is warned (day 5; Settings' Confirm).
    404 when the file has no current spot there. Day 27 (PT-94): in the activity log, as a clear is."""
    if not health.confirm_played(state.db, media_id, body.at_seconds):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There’s no reported spot there any more.")
    record_done(state.db, session.username, "confirmed-a-played-spot-of", _title(state, media_id),
                f"at {body.at_seconds} s")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# Pentest PT-19 (day 7, docs/SECURITY.md "Day 7: PT-16 to PT-19"): any member could keep the checker decoding the
# film drive (1.2-1.6 s a check, back to back at the general 120 a minute) while the family streamed. A member's check
# of a file whose stored result is still current returns that result (the file hasn't changed, so neither would the
# answer), and fresh checks are limited per member. The administrator's always run.
MEMBER_CHECKS = 6
MEMBER_CHECK_WINDOW = 600.0


def _check_limiter(state: Any) -> RateLimiter:
    limiter: RateLimiter | None = getattr(state, "_health_check_limiter", None)
    if limiter is None:
        limiter = state._health_check_limiter = RateLimiter(MEMBER_CHECK_WINDOW, max_keys=1024)
    return limiter


def _library_row(state: Any, media_id: int) -> Any:
    with state.db.connect() as conn:
        return conn.execute("SELECT root_index, rel_path FROM media WHERE id = ?", (media_id,)).fetchone()


@router.post("/api/media/{media_id}/health/check", dependencies=[MemberMedia])
async def check_now(media_id: int, state: StateDep, session: CsrfDep) -> dict[str, Any]:
    """Check the file now. PT-16 (day 7): a file still downloading (``watch.unfinished_local``, which the background
    pass skips too) is refused with 409, since its missing parts would be stored as damage until the file next
    changed, and a member gets a current result back instead of a new check (PT-19).

    Bugfinder (2026-12-25, docs/LIBRARY-HEALTH.md "A check that can't finish answers in words"): a file removed while
    it is checked, its row removed, a busy database or the app stopping answer in words (404 or 503), never a bare 500
    ("Internal Server Error")."""
    try:
        return await _check_now(media_id, state, session)
    except health.CheckFailed as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f"The check could not run: {exc}") from exc
    except (LookupError, FileNotFoundError, sqlite3.IntegrityError) as exc:  # the file or its row went away
        # #957 review M1: a drive that dropped (while its path was still cached) is not a removed title: 503, as
        # media._resolve answers it.
        if await asyncio.to_thread(_drive_dropped, state, media_id):
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, DRIVE_DROPPED,
                                headers={"Retry-After": "30"}) from exc
        if isinstance(exc, LookupError):
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc) or "Media not found") from exc
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This file is no longer in the library.") from exc
    except (sqlite3.OperationalError, OSError, RuntimeError) as exc:
        if not _passing(exc):  # #957 review S1: only a busy database, the disk, or the app stopping
            raise
        # An OSError's text names the file (a title): its errno only.
        reason = exc.errno if isinstance(exc, OSError) else str(exc)[:200]
        log.warning("health check could not finish", extra={"media_id": media_id, "error": type(exc).__name__,
                                                            "reason": reason})
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "The check could not run just now. Try again in a minute.") from exc


DRIVE_DROPPED = "Your library drive isn’t answering. Try again soon."


def _drive_dropped(state: Any, media_id: int) -> bool:
    """Whether the media row's library drive has stopped answering (``media._root_answers``). False when the row is
    gone or can't be read: the 404 then stands."""
    try:
        row = _library_row(state, media_id)
    except sqlite3.Error:
        return False
    roots = state.settings.media_roots
    if row is None or int(row["root_index"]) >= len(roots):
        return False
    return not _root_answers(roots[int(row["root_index"])])


def _passing(exc: BaseException) -> bool:
    """A trouble that passes: a locked or busy database, an unreadable disk (OSError), or the job pool stopping with
    the app. Any other OperationalError or RuntimeError is a bug, and stays one (a 500 with its traceback)."""
    if isinstance(exc, sqlite3.OperationalError):
        return any(word in str(exc) for word in ("locked", "busy"))
    if isinstance(exc, RuntimeError):
        return "after shutdown" in str(exc)
    return isinstance(exc, OSError)


async def _check_now(media_id: int, state: Any, session: Any) -> dict[str, Any]:
    row = await asyncio.to_thread(_library_row, state, media_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Media not found")
    if row["root_index"] == 0 and row["rel_path"] in await _downloading_for_others(state):
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "This file is still downloading. It is checked by itself once the download is complete.")
    if not state.auth.is_admin(session.username):
        kept = await asyncio.to_thread(health.stored, state.db, media_id, str(session.username))
        if kept["status"] != "unchecked" and not kept.get("unchecked") and not kept.get("stale"):
            return kept
        allowed, wait = _check_limiter(state).hit(str(session.username), MEMBER_CHECKS)
        if not allowed:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                                "Too many checks from this account. Try again in a few minutes.",
                                headers={"Retry-After": str(wait)})
    return await health.service(state).check_media(media_id)


@router.get("/api/health")
async def summary(state: StateDep, session: SessionDep) -> dict[str, Any]:
    """Counts by status and every file with a problem, worst first, with what is needed to find
    another copy (catalog ``title_id``/``kind``/``season``/``episode`` when the file is recognised). ``checked``
    (day 6): files with a current check; an unchecked file a player reported counts as a warning, as its row says,
    so "N of M files checked" can't be read off the counts any more. PT-16 (day 7): a member's list and counts leave
    out the downloads that member can't reach (PT-13's rule), and so does ``checking``. Day 37 audit
    (docs/PARENTAL.md): for a person with a ratings level, only the files the file catalog shows them (a matched title
    within the level, no music: ``media.level_rows``) are listed or counted, and ``checking`` names no other."""
    viewer = _viewer(state, session)
    hidden = await _unreachable(state, viewer) if viewer is not None else {}
    visible: set[int] | None = None
    corrected = titlepick.generation()
    if viewer is not None and ratings.restricted(state, viewer):
        visible = {int(r["id"]) for r in await level_rows(state, viewer, "kind = 'video'", [], "mtime DESC", "health")}
    counts, rows, checked = await asyncio.to_thread(health.summary_rows, state.db, viewer, set(hidden.values()),
                                                    state.settings.media_roots, visible)
    cached = await asyncio.to_thread(cached_titles, state)
    # Day 5: the administrator's list carries each player-reported spot (Settings' Clear and Confirm), and only the
    # administrator gets the file's path; a member sees catalog names (the day-4 server review).
    played = await asyncio.to_thread(health.played_details, state.db, [r["id"] for r in rows]) if viewer is None \
        else {}
    limit = asyncio.Semaphore(4)

    async def item(row: Any) -> dict[str, Any]:
        async with limit:
            name = await display.describe(state, row, cached)
        result = row["health"]  # the check's result, with the spots players couldn't play through (day 4)
        entry = {
            "id": row["id"], "title": name["title"], "subtitle": name["subtitle"], "media_kind": row["kind"],
            "size": row["size"], "status": result["status"],
            "issues": result["issues"], "checked_at": result.get("checked_at"),
            "replace": {"kind": name["kind"], "title_id": name["title_id"], "season": name["season"],
                        "episode": name["episode"], "query": name["title"]},
        }
        if viewer is None:
            entry["rel_path"] = row["rel_path"]
            entry["played"] = played.get(row["id"], [])
        return entry

    items = await asyncio.gather(*(item(row) for row in rows))
    if visible is not None and titlepick.generation() != corrected:
        return await summary(state, session)  # a title was corrected after ``visible`` was decided by the old one
    # Day 28 round 2 (the lead): the household's subtitle languages are the administrator's only. In a family of three
    # or four, a member could read another's language off the per-language counts.
    subtitles = await _subtitle_gaps(state, set(hidden.values()), cached, limit) if viewer is None else None
    checking = health.service(state).current
    # Day 8: the players' reloads after leaving the app and refused Picture in Picture, per account and device, for
    # the administrator only (health.player_reports).
    reports = {"player_reports": await asyncio.to_thread(health.player_reports, state.db)} if viewer is None else {}
    if viewer is None:
        # Day 14 (docs/STREAMING.md "Day 14: server", item 4): the medians of the players' start timings per account and
        # device over the last 7 days (health.start_medians), for the administrator only.
        reports["start_timings"] = await asyncio.to_thread(health.start_medians, state.db)
    return {"counts": counts, "total": sum(counts.values()), "checked": checked, "version": health.VERSION,
            "checking": None if checking in hidden or (visible is not None and checking not in visible) else checking,
            "items": items} | reports \
        | ({"subtitles": subtitles} if subtitles is not None else {})


async def _subtitle_gaps(state: StateDep, hidden: set[str], cached: Any, limit: asyncio.Semaphore) -> dict[str, Any]:
    """Day 28 (docs/LIBRARY-HEALTH.md "Day 28: subtitles"): the files without subtitles in a member's language, with
    how many per language (never which account wants it), and whether finding them is set up (``can_find``)."""
    languages = await asyncio.to_thread(health.member_languages, state)
    gaps = await asyncio.to_thread(health.subtitle_gaps, state.db, languages, hidden)

    async def item(row: dict[str, Any]) -> dict[str, Any]:
        async with limit:
            name = await display.describe(state, row, cached)
        return {"id": row["id"], "title": name["title"], "subtitle": name["subtitle"], "missing": row["missing"],
                "pictures": row["pictures"]}

    gaps["items"] = await asyncio.gather(*(item(row) for row in gaps["items"]))
    return gaps | {"can_find": subfinder.provider_from(state.settings, connectors.peek(state)) is not None}


@router.post("/api/media/{media_id}/subtitles/find", dependencies=[MemberMedia])
async def find_subtitles(media_id: int, state: StateDep, session: AdminCsrfDep) -> dict[str, Any]:
    """Day 28: the administrator's Find subtitles (Library health): fetch the subtitles this file lacks in the members'
    languages now (app/subfinder.py). 503 when no provider is set up. An administrator's action, never a member's, so
    a lookup says nothing about anyone's viewing (docs/SECURITY.md).

    Day 29 P0: the page's error toast shows a 4xx answer's words and turns every 5xx into "The server had a problem"
    (app.js ``friendlyError``), so the answers a person must read are 4xx: 404 nothing found, 409 the downloads used
    up or the service refusing (busy, down)."""
    try:
        kept = await health.find_for(state, media_id)
    except HTTPException:
        raise  # _resolve's 404
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Media not found") from exc
    except subfinder.NotConfigured as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except subfinder.OutOfDownloads as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except subfinder.NothingFound as exc:
        # Said, never a silent nothing; the row and its button stay for another try.
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            _nothing_found(state, media_id, exc.languages, exc.fitting)) from exc
    except subfinder.ProviderError as exc:
        log.warning("subtitle search failed", extra={"media_id": media_id, "error": "ProviderError",
                                                     "status": exc.status, "detail": str(exc)})
        busy = exc.status == 429
        raise HTTPException(status.HTTP_409_CONFLICT, "The subtitle service is busy. Try again in a few minutes."
                            if busy else "The subtitle service didn’t answer. Try again later.") from exc
    except Exception as exc:  # the provider's own failure, said plainly
        log.warning("subtitle search failed", extra={"media_id": media_id, "error": type(exc).__name__})
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "The subtitle service didn’t answer. Try again later.") from exc
    record_done(state.db, session.username, "found-subtitles-for", _title(state, media_id), ",".join(kept) or "none")
    return {"found": kept}


async def _unreachable(state: Any, username: str) -> dict[int, str]:
    """The files still downloading that this member can't reach, by id, with their library paths (PT-16): those the
    media list leaves out (``_downloading_for_others``) and PT-13's ``_hidden_from`` keeps from them, so a download
    they added, joined, were handed or have a resume point on stays listed, as its title page opens for them. Day 19:
    qBittorrent's list is asked once, here, for both (was once more per file still downloading)."""
    try:
        torrents = await state.qbit.torrents()
    except QbitError:
        return {}  # as ``_downloading_for_others``: without qBittorrent nothing is known to be downloading
    paths = await _downloading_for_others(state, torrents)
    if not paths:
        return {}

    def rows() -> list[dict[str, Any]]:
        with state.db.connect() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM media WHERE root_index = 0 AND rel_path IN (SELECT value FROM json_each(?))",
                (json.dumps(paths),))]

    return {int(row["id"]): str(row["rel_path"]) for row in await asyncio.to_thread(rows)
            if await _hidden_from(state, username, int(row["id"]), row, torrents=torrents)}
