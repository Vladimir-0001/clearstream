"""Settings → Library caretaker (day 31; docs/LIBRARY-CARETAKER.md): what it did lately with Undo, its quiet hours and
its settings, the Get & play preferences among them. The administrator's alone: every route answers members 403."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Path, status
from pydantic import BaseModel, ConfigDict, Field

from app import caretaker
from app.attribution import record_done
from app.deps import AdminCsrfDep, AdminDep, StateDep
from app.routers.media import MemberMedia

router = APIRouter(prefix="/api/caretaker", tags=["caretaker"])


class Changes(BaseModel):
    """Any of the settings (``caretaker.DEFAULTS``); each is checked by ``caretaker.save``."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    auto_fix: bool | None = None
    auto_dedupe: bool | None = None
    keep_days: int | None = None
    order: list[str] | None = None
    quiet: dict[str, int] | None = None
    prefer: str | None = None
    prefer_language: bool | None = None
    utc_offset: int | None = None


def _answer(state: Any, cfg: dict[str, Any]) -> dict[str, Any]:
    done, _freed = caretaker.lately(state.db)
    return {"settings": cfg, "quiet": caretaker.quiet(state.db, cfg), "lately": done,
            **caretaker.space(state.db, cfg["keep_days"]), "preview": caretaker.preview_card(state.db, cfg),
            "language": state.settings.household_language,
            "choices": {"order": list(caretaker.ORDER), "prefer": list(caretaker.releases.PREFERENCES),
                        "keep_days": list(caretaker.KEEP_DAYS)}}


@router.get("")
def show(state: StateDep, _session: AdminDep) -> dict[str, Any]:
    """The card: its settings, the quiet hours (UTC hours; the page shows them in local time), what it did lately."""
    return _answer(state, caretaker.config(state.db))


@router.put("")
def change(body: Changes, state: StateDep, session: AdminCsrfDep) -> dict[str, Any]:
    """Change settings; only those sent. ``quiet``: ``{"start": 0-23, "hours": 1-12}`` in UTC, or null for the learned
    hours (sent as JSON null, so a field left out is kept)."""
    changes = body.model_dump(exclude_unset=True)
    try:
        cfg = caretaker.save(state.db, state.settings.household_language, changes)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"That value doesn’t fit the {exc} setting.") from exc
    record_done(state.db, session.username, "caretaker-settings", "library caretaker", ",".join(sorted(changes)))
    return _answer(state, cfg)


@router.post("/undo/{action_id}")
async def undo(state: StateDep, session: AdminCsrfDep, action_id: int = Path(ge=1)) -> dict[str, Any]:
    """Put a copy the caretaker set aside back in the library."""
    try:
        done = await caretaker.undo(state, action_id)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Nothing to undo.") from exc
    except caretaker.UndoError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    record_done(state.db, session.username, "caretaker-undo", str(done["label"]), str(done["kind"]))
    return _answer(state, caretaker.config(state.db))


@router.post("/again/{action_id}")
def again(state: StateDep, session: AdminCsrfDep, action_id: int = Path(ge=1)) -> dict[str, Any]:
    """Let the caretaker look again at a file the administrator put back with Undo (round 2, B1: until then it is
    left alone)."""
    try:
        done = caretaker.tidy_again(state.db, action_id)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Nothing to change.") from exc
    except caretaker.UndoError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    record_done(state.db, session.username, "caretaker-tidy-again", str(done["label"]), str(done["kind"]))
    return _answer(state, caretaker.config(state.db))


class ReviewedFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pick: str = Field(pattern=r"^[1-9][0-9]{0,18}-[0-9a-f]{24}$")
    suggested: bool = False


@router.get("/library")
async def library_review(state: StateDep, _session: AdminDep, summary: bool = False) -> dict[str, Any]:
    """Household totals only, loaded separately from the ordinary library and Home."""
    from app import library_use

    return await library_use.review(state, await caretaker._torrents_of(state), summary)


@router.post("/library")
async def set_aside(body: ReviewedFile, state: StateDep, session: AdminCsrfDep) -> dict[str, Any]:
    """Review is advisory. Check the actual file again before each move."""
    from app import library_use

    try:
        answer = await library_use.put_aside(state, body.pick, body.suggested)
    except caretaker.Leave as exc:
        raise HTTPException(409, "This copy can’t be set aside right now. Check your library again.") from exc
    await asyncio.to_thread(record_done, state.db, session.username, "library-set-aside", str(answer["action"]),
                            "prune")
    return answer


# docs/LIBRARY-HEALTH.md "Switch copy" (a copy that plays wrong kept coming back): an administrator stops the household
# using one copy of a title (wrong colours, a broken track) that can't be set aside, without deleting anything. Switch
# copy already passes it over for whoever switched; this is the same for everyone. "Use again" undoes it.
@router.post("/unused/{media_id}", dependencies=[MemberMedia])
async def stop_using(state: StateDep, session: AdminCsrfDep, media_id: int = Path(ge=1)) -> dict[str, Any]:
    """Every screen passes this copy over while another copy of the title is here (``watch.bad_copies``)."""
    from app.watch import mark_unused

    marked = await asyncio.to_thread(mark_unused, state.db, media_id)
    if marked is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That copy isn’t in the library.")
    if not marked:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Only a video copy can be set aside.")
    await asyncio.to_thread(record_done, state.db, session.username, "copy-not-used", f"media {media_id}")
    return {"media_id": media_id, "unused": True}


@router.delete("/unused/{media_id}", dependencies=[MemberMedia])
async def use_again(state: StateDep, session: AdminCsrfDep, media_id: int = Path(ge=1)) -> dict[str, Any]:
    """"Use again" for the household: the copy is one of the title's copies as before."""
    from app.watch import unmark_unused

    if await asyncio.to_thread(unmark_unused, state.db, media_id):
        await asyncio.to_thread(record_done, state.db, session.username, "copy-used-again", f"media {media_id}")
    return {"media_id": media_id, "unused": False}
