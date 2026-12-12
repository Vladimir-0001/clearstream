"""Settings → Health, the administrator's alone (day 30; app/hosthealth.py, docs/OPERATIONS.md "Health page: the
host helper"): the parts' measured states, and "Fix it"."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import grab, hosthealth
from app.attribution import record_done
from app.deps import AdminCsrfDep, AdminDep, StateDep
from app.hosthealth import FIXES, HelperUnavailable
from app.qbit import QbitError
from app.ratelimit import RateLimiter
from app.routers.system import volume_usage

router = APIRouter(prefix="/api/admin/health", tags=["admin"])
log = logging.getLogger(__name__)

FIX_WINDOW, FIXES_PER_WINDOW = 600.0, 6  # per administrator; the helper caps restarts per hour on its own too
RECHECK_WINDOW, RECHECKS_PER_WINDOW = 60.0, 6  # "Check again" measures everything afresh


class Fix(BaseModel):
    action: str = Field(min_length=1, max_length=64)
    confirm: bool = False  # "Restart anyway" after the presence warning


def _fix_limiter(state: Any) -> RateLimiter:
    limiter: RateLimiter | None = getattr(state, "_health_fix_limiter", None)
    if limiter is None:
        limiter = state._health_fix_limiter = RateLimiter(FIX_WINDOW, max_keys=64)
    return limiter


def _recheck_limiter(state: Any) -> RateLimiter:
    limiter: RateLimiter | None = getattr(state, "_health_recheck_limiter", None)
    if limiter is None:
        limiter = state._health_recheck_limiter = RateLimiter(RECHECK_WINDOW, max_keys=64)
    return limiter


async def _snapshot(state: Any, fresh: bool) -> dict[str, Any] | None:
    # Day 37: cold (no answer within the helper's reuse window, so it measures afresh) waits STATUS_WAIT_COLD
    warm = time.monotonic() - getattr(state, "_health_status_at", -1e9) < hosthealth.SNAPSHOT_REUSE
    wait = hosthealth.RECHECK_WAIT if fresh else hosthealth.STATUS_WAIT if warm else hosthealth.STATUS_WAIT_COLD
    try:
        answer = await hosthealth.ask_helper(state.settings, "recheck" if fresh else "status", wait)
    except HelperUnavailable:
        return None
    state._health_status_at = time.monotonic()
    snap = answer.get("snapshot")
    return snap if isinstance(snap, dict) else None


async def _qbit(state: Any) -> dict[str, Any] | Exception:
    try:
        return await asyncio.wait_for(state.qbit.transfer_info(), hosthealth.PART_WAIT)
    except (QbitError, asyncio.TimeoutError) as exc:
        return exc


async def _engine(state: Any) -> dict[str, Any] | Exception | None:
    opening = getattr(state.qbit, "opening", None)  # the opening engine, only with CLEARSTREAM_DEADLINE_ENGINE
    if opening is None:
        return None
    try:
        return await asyncio.wait_for(opening.health(), hosthealth.PART_WAIT)
    except (QbitError, asyncio.TimeoutError, ValueError) as exc:
        return exc


@router.get("")
async def health_page(state: StateDep, session: AdminDep,
                      fresh: bool = Query(False, description="Check again: every part measured afresh")
                      ) -> dict[str, Any]:
    if fresh:
        allowed, wait = _recheck_limiter(state).hit(str(session.username), RECHECKS_PER_WINDOW)
        if not allowed:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Checked a moment ago. Try again shortly.",
                                headers={"Retry-After": str(wait)})
    snap, qbit, engine, volumes, watching = await asyncio.gather(
        _snapshot(state, fresh), _qbit(state), _engine(state), asyncio.to_thread(volume_usage, state),
        asyncio.to_thread(hosthealth.watching_now, state))
    no_vpn = isinstance(qbit, Exception) and await grab.refused(state) == "vpn"  # day 32: Health says why
    rows = hosthealth.parts(snap, qbit, engine, volumes, state.settings.min_free_bytes, no_vpn)
    level, detail = hosthealth.overall(rows)
    if snap:
        await asyncio.to_thread(hosthealth.record_automatic, state, snap)
    return {"overall": level, "headline": hosthealth.HEADLINES[level], "detail": detail, "parts": rows,
            "events": hosthealth.events(snap), "helper": snap is not None, "watching": watching,
            "checked_at": time.time()}


@router.post("/fix")
async def fix(body: Fix, state: StateDep, session: AdminCsrfDep) -> Any:
    """One allowlisted fix. A restart that would stop someone's film answers 409 with how many are watching (never
    who or what) until it is asked again with ``confirm``. Logged in the activity log once the helper accepts it."""
    if body.action not in FIXES:
        log.warning("refused a fix that isn't on the list", extra={"fix": body.action[:64]})
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That isn’t one of the fixes.")
    verb, what, interrupts, _ = FIXES[body.action]
    watching = await asyncio.to_thread(hosthealth.watching_now, state) if interrupts else 0
    # Ask first: a restart that would stop someone's film, and the VPN stack's restarts always (B1), saying what stops
    if (watching or body.action in hosthealth.ALWAYS_ASK) and not body.confirm:
        return JSONResponse({"detail": hosthealth.presence_words(watching, body.action), "watching": watching,
                             "confirm": True}, status_code=status.HTTP_409_CONFLICT)
    allowed, wait = _fix_limiter(state).hit(str(session.username), FIXES_PER_WINDOW)
    if not allowed:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many fixes in a few minutes. Try again shortly.",
                            headers={"Retry-After": str(wait)})
    try:
        answer = await hosthealth.ask_helper(state.settings, body.action, hosthealth.FIX_WAIT)
    except HelperUnavailable:
        raise HTTPException(status.HTTP_409_CONFLICT, "Fix it needs the host helper, which isn’t running on the "
                                                      "server machine (docs/OPERATIONS.md).") from None
    if not answer.get("ok"):
        if answer.get("error") == "limited":  # 409, not 429: the page shows its words (app.js friendlyError)
            raise HTTPException(status.HTTP_409_CONFLICT, f"Not now: {str(answer.get('words'))[:120]}.")
        if answer.get("error") == "busy":
            raise HTTPException(status.HTTP_409_CONFLICT, "Another fix is still running. Try again in a minute.")
        if answer.get("error") == "not broken":  # the helper's own reading (B1): nothing was restarted
            raise HTTPException(status.HTTP_409_CONFLICT, "It looks fine now, so nothing was restarted. "
                                                          "Check again in a minute.")
        if answer.get("error") == "cant_tell":  # re-review A: the helper couldn't take its reading, so it ran nothing
            raise HTTPException(status.HTTP_409_CONFLICT, "Couldn’t check it just now, so nothing was restarted. "
                                                          "Try again in a minute.")
        raise HTTPException(status.HTTP_409_CONFLICT, "That fix couldn’t start. Settings → Health shows what each "
                                                      "part is doing.")
    record_done(state.db, session.username, verb, what,
                f"while {watching} watching (Restart anyway)" if watching else None)
    doing = "Restarting" if verb == "restarted" else "Clearing"
    return {"ok": True, "words": f"{doing} {what}. Check again in a minute."}
