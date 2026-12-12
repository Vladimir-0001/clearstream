"""Day 32 (docs/FREE-FILMS.md): the free films a fresh install can play before anything is downloaded.

Off unless ``CLEARSTREAM_FREE_FILMS`` is on: then every route answers 404, so an install that never asked for them
(production) is unchanged. The list and a film's progress are open to every signed-in account (they are the same
public-domain films for everyone, and no account's data is in them); a fetch is a POST with the CSRF token like any
change. The archive is asked only by ``app/freefilms.py``, only for a film on its list.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Path

from app import freefilms, ratings
from app.deps import CsrfDep, SessionDep, StateDep

router = APIRouter(prefix="/api/free", tags=["free films"])

ImdbId = Annotated[str, Path(pattern=r"^tt\d{5,12}$")]


def _film(state: Any, imdb: str) -> freefilms.Film:
    film = freefilms.BY_ID.get(imdb) if freefilms.enabled(state) else None
    if film is None:
        raise HTTPException(404, "No such film here.")
    return film


@router.get("")
async def films(state: StateDep, session: SessionDep) -> dict[str, Any]:
    if not freefilms.enabled(state):
        raise HTTPException(404, "No such film here.")
    keep = ratings.keeper(state, session.username)  # day 36: the same level as everywhere (docs/PARENTAL.md)
    return {"enabled": True, "films": await asyncio.gather(*(freefilms.astatus(state, f) for f in freefilms.FILMS
                                                              if keep(f.imdb)))}


@router.get("/{imdb}")
async def film_status(imdb: ImdbId, state: StateDep, session: SessionDep) -> dict[str, Any]:
    ratings.require(state, session.username, imdb)
    return await freefilms.astatus(state, _film(state, imdb))


@router.post("/{imdb}/fetch", status_code=202)
async def fetch_film(imdb: ImdbId, state: StateDep, session: SessionDep, __: CsrfDep) -> dict[str, Any]:
    film = _film(state, imdb)
    ratings.require(state, session.username, imdb)  # day 36
    try:
        return await freefilms.start(state, film)
    except freefilms.Refused as refused:
        raise HTTPException(refused.status, refused.words) from refused
