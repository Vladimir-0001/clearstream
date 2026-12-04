"""Settings → Library caretaker (day 31; docs/LIBRARY-CARETAKER.md): what it did lately with Undo, its quiet hours and
its settings, the Get & play preferences among them. The administrator's alone: every route answers members 403."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Path, status
from pydantic import BaseModel, ConfigDict

from app import caretaker
from app.attribution import record_done
from app.deps import AdminCsrfDep, AdminDep, StateDep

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
