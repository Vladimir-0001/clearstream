"""Per-account "ready before you press Play" settings (app/readyahead.py): openings, and binge-ahead (day 38)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from app.deps import CsrfDep, SessionDep, StateDep
from app.readyahead import service

router = APIRouter(prefix="/api/ready-ahead", tags=["playback"])


class ReadyAheadUpdate(BaseModel):
    enabled: bool
    attest_rights: bool = False


@router.get("")
def get_ready_ahead(state: StateDep, session: SessionDep) -> dict[str, Any]:
    return service(state).settings(session.username)


@router.put("")
async def put_ready_ahead(body: ReadyAheadUpdate, state: StateDep, session: CsrfDep) -> dict[str, Any]:
    if body.enabled and not body.attest_rights:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "Confirm you have the right to download and share what is fetched ahead")
    svc = service(state)
    removed = svc.set_enabled(session.username, body.enabled)
    await svc.remove_all(session.username, removed)
    if body.enabled:
        svc.poke()
    # Review (day 27): settings() now reads the disk's free space (``note``); off the event loop, as a stalled disk
    # would hold every request
    return await asyncio.to_thread(svc.settings, session.username)


class BingeUpdate(BaseModel):
    on: bool
    attest_rights: bool = False


@router.put("/binge")
async def put_binge(body: BingeUpdate, state: StateDep, session: CsrfDep) -> dict[str, Any]:
    """Day 38 (docs/GET-AND-PLAY.md "Binge-ahead"): binge-ahead's own opt-in, apart from the openings switch above.
    Yes on its once-only offer (static/binge.js) or its switch in Settings; off records "not now"."""
    if body.on and not body.attest_rights:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "Confirm you have the right to download what is fetched ahead")
    svc = service(state)
    removed = await asyncio.to_thread(svc.set_binge, session.username, body.on)
    await svc.remove_all(session.username, removed)
    if body.on:
        svc.poke()
    return await asyncio.to_thread(svc.settings, session.username)
