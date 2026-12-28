"""The title sheet's "Wrong title?": the administrator says which film or show a library file really is
(app/titlepick.py; docs/EPISODES.md). Every route answers members 403. No file is renamed and nobody's place moves."""

from __future__ import annotations

import asyncio
import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from app import health, titlepick
from app.attribution import record_done
from app.deps import AdminCsrfDep, AdminDep, StateDep
from app.entertainment import TitleKind, TitleNotFound
from app.providers.base import ProviderError

router = APIRouter(prefix="/api/title-pick", tags=["library"])

MOST = 1000  # files in one question
FileId = Annotated[int, Field(ge=1, lt=2**63)]


class Choice(BaseModel):
    """The files, and the title they are: ``kind`` and ``id`` from the catalog, or neither for "None of these"."""

    model_config = ConfigDict(extra="forbid")
    ids: list[FileId] = Field(min_length=1, max_length=MOST)
    kind: TitleKind | None = None
    id: str | None = Field(default=None, pattern=r"^tt\d{5,12}$")


class Files(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[FileId] = Field(min_length=1, max_length=MOST)


def _groups(state: Any, ids: list[int]) -> dict[str, Any]:
    with state.db.connect() as conn:
        found = titlepick.groups(conn, ids)
    return {"groups": [{
        "id": group.rows[0]["id"], "kind": group.kind, "name": group.name, "year": group.year,
        "folder": group.folder, "files": len(group.rows),
        "file": str(group.rows[0]["rel_path"]).rsplit("/", 1)[-1],
        "pick": group.pick and {"kind": group.pick.kind, "id": group.pick.title_id, "title": group.pick.title,
                                "year": group.pick.year},
    } for group in found]}


GONE = "Those files aren’t in the library any more."


@router.get("")
async def show(state: StateDep, _: AdminDep,
               ids: Annotated[str, Query(max_length=13 * MOST, pattern=r"^\d{1,12}(,\d{1,12})*$")]) -> dict[str, Any]:
    """What we read from these files' names, one entry per film or per show and folder, with the correction if any."""
    try:
        return await asyncio.to_thread(_groups, state, [int(one) for one in ids.split(",")])
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, GONE) from exc


async def _choose(state: Any, username: str, ids: list[int], pick: titlepick.Pick | None) -> dict[str, Any]:
    def write() -> dict[str, Any]:
        with state.db.connect() as conn:
            changed = titlepick.choose(conn, ids, pick)
        if changed:
            health.title_changed(state, changed)
        answer = _groups(state, sorted({*ids, *changed}))  # its other copies changed too: the page shows them
        said = "undone" if pick is None else f"{pick.kind} {pick.title_id}" if pick.title_id else "none of these"
        for group in answer["groups"]:
            record_done(state.db, username, "title.pick", group["name"] or group["file"], said)
        return answer

    try:
        return await asyncio.to_thread(write)
    except titlepick.PickRefused as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, GONE) from exc
    except sqlite3.Error as exc:
        raise HTTPException(503, "The title couldn’t be saved right now. Try again shortly.") from exc


@router.put("")
async def choose(body: Choice, state: StateDep, session: AdminCsrfDep) -> dict[str, Any]:
    """Use this title for these files, for everyone. The name and year come from the catalog, never from the page."""
    if (body.kind is None) != (body.id is None):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Choose a title, or None of these.")
    if body.kind is None or body.id is None:
        return await _choose(state, session.username, body.ids, titlepick.Pick("", ""))
    try:
        title = await state.entertainment.detail(body.kind, body.id)
    except TitleNotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The catalog doesn’t know that title.") from exc
    except ProviderError as exc:  # a 4xx, so the page shows these words (app.js friendlyError hides a 5xx's)
        raise HTTPException(status.HTTP_424_FAILED_DEPENDENCY,
                            "The catalog can’t be reached right now, so nothing changed. Try again shortly.") from exc
    return await _choose(state, session.username, body.ids,
                         titlepick.Pick(title.kind, title.id, title.title, title.year))


@router.post("/undo")
async def undo(body: Files, state: StateDep, session: AdminCsrfDep) -> dict[str, Any]:
    """Back to what we read from the files' names."""
    return await _choose(state, session.username, body.ids, None)
