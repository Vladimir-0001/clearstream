"""Smart Auto-get: the account's yes (Settings, the series sheet's one question), the sheet's "Auto-get as I watch"
(app/smartget.py) and the administrator's switch (routers/admin.py)."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Path, status
from pydantic import BaseModel

from app import ratings
from app.deps import CsrfDep, SessionDep, StateDep
from app.smartget import service

router = APIRouter(prefix="/api/smart-get", tags=["smart-get"])
TitleId = Annotated[str, Path(pattern=r"^tt\d{5,12}$")]
RIGHTS = "Confirm you have the right to download and share this show's episodes"


class SmartChoice(BaseModel):
    on: bool
    attest_rights: bool = False


@router.get("")
async def mine(state: StateDep, session: SessionDep) -> dict[str, Any]:
    """The account's own yes (``on``), whether it was asked (``asked``) and whether the household allows it
    (``available``)."""
    svc = service(state)
    return {**await asyncio.to_thread(svc.account, session.username),
            "available": (await asyncio.to_thread(svc.config))["enabled"]}


@router.put("")
async def decide(body: SmartChoice, state: StateDep, session: CsrfDep) -> dict[str, Any]:
    """The account's yes ("Auto-get the shows you watch?": needs the rights acknowledgement) or its "Not now" / off."""
    if body.on and not body.attest_rights:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, RIGHTS)
    await asyncio.to_thread(service(state).set_account, session.username, body.on)
    return await mine(state, session)


@router.get("/{identity}")
async def show(identity: TitleId, state: StateDep, session: SessionDep) -> dict[str, Any]:
    """The sheet's answer (``on``: working for this account's show; ``account``/``asked``: its yes; ``available``:
    the household's switch; ``note``: why it stays off; ``line``: true now or empty). Round 3: a show above the
    person's ratings level is refused in words (it would name the show and its next episode)."""
    ratings.require(state, session.username, identity)
    title = await state.entertainment.detail("series", identity, account=session.username)
    return await service(state).status(session.username, title)


@router.put("/{identity}")
async def choose(identity: TitleId, body: SmartChoice, state: StateDep, session: CsrfDep) -> dict[str, Any]:
    """Switch "Auto-get as I watch" on or off for this account's show alone: a tick is an opt-in for this show (it
    needs the rights acknowledgement when the account has not said yes to "Auto-get the shows you watch?"), and
    never turns the account's yes on. A film or an unknown id stores nothing when switching on; switching off works
    whatever the catalog says."""
    svc = service(state)
    if body.on:
        ratings.require(state, session.username, identity)  # day 36
        try:
            title = await state.entertainment.detail("series", identity, account=session.username)
        except Exception:  # noqa: BLE001 - a film, or an id the catalog doesn't know as a series
            title = None
        if title is None or not title.episodes:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Auto-get is only for shows")
        if not body.attest_rights and not (await asyncio.to_thread(svc.account, session.username))["on"]:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, RIGHTS)
    await asyncio.to_thread(svc.choose, session.username, identity, body.on)
    try:
        return await show(identity, state, session)
    except Exception:  # noqa: BLE001 - the catalog is down: the switch is stored, the sheet's words wait
        return {**await mine(state, session), "on": False, "line": "", "note": ""}
