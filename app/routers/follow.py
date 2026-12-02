"""Followed shows: new episodes download automatically (app/follow.py)."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Path, Response, status
from pydantic import BaseModel, Field

from app.deps import CsrfDep, SessionDep, StateDep
from app.follow import QUALITIES, follow_day, service

router = APIRouter(prefix="/api/follows", tags=["follow"])
TitleId = Annotated[str, Path(pattern=r"^tt\d{5,12}$")]


class FollowUpdate(BaseModel):
    quality: Literal["720", "1080", "2160"] = "1080"
    max_bytes: int | None = Field(None, ge=256 * 1024**2, le=200 * 1024**3)  # per episode; None: any size
    attest_rights: bool = False


def _public(row: dict[str, Any], grabs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    out = {
        "title_id": row["title_id"],
        "title": row["title"],
        "poster": row["poster"],
        "quality": row["quality"],
        "quality_label": QUALITIES.get(row["quality"], row["quality"]),
        "max_bytes": row["max_bytes"],
        "backfill": bool(row["backfill"]),
        "followed_at": row["created_at"],
        "wanted_from": None if row["backfill"] else follow_day(row["created_at"]),
    }
    if grabs is not None:
        mine = [g for g in grabs if g["title_id"] == row["title_id"]]
        out["counts"] = {s: sum(g["state"] == s for g in mine) for s in ("queued", "waiting", "done", "removed")}
    return out


def _grab(g: dict[str, Any]) -> dict[str, Any]:
    return {k: g[k] for k in ("season", "episode", "state", "next_try", "release_title", "updated_at")}


@router.get("")
def list_follows(state: StateDep, session: SessionDep) -> list[dict[str, Any]]:
    svc = service(state)
    grabs = svc.grabs()
    return [_public(f, grabs) for f in svc.follows(session.username)]


@router.get("/new")
async def new_episodes(state: StateDep, session: SessionDep) -> list[dict[str, Any]]:
    """Downloaded episodes of followed shows this account hasn't started (Home's "New episodes")."""
    return await service(state).new_episodes(session.username)


@router.get("/{identity}")
async def show(identity: TitleId, state: StateDep, session: SessionDep) -> dict[str, Any]:
    svc = service(state)
    row = await asyncio.to_thread(svc.get, session.username, identity)
    if row is None:
        return {"following": False}
    new = await svc.new_episodes(session.username, identity)
    return {
        "following": True,
        "follow": _public(row),
        "grabs": [_grab(g) for g in await asyncio.to_thread(svc.grabs, identity)],
        "new": [{"season": e["season"], "episode": e["episode"]} for e in new],
    }


@router.put("/{identity}")
async def follow(identity: TitleId, body: FollowUpdate, state: StateDep, session: CsrfDep) -> dict[str, Any]:
    svc = service(state)
    if await asyncio.to_thread(svc.get, session.username, identity) is None and not body.attest_rights:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "Confirm you have the right to download and share this show's episodes")
    title = await state.entertainment.detail("series", identity, account=session.username)  # PT-88
    return _public(await asyncio.to_thread(svc.follow, session.username, title, body.quality, body.max_bytes))


@router.post("/{identity}/missing")
def get_missing(identity: TitleId, state: StateDep, session: CsrfDep) -> dict[str, Any]:
    svc = service(state)
    if not svc.get_missing(session.username, identity):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "You don't follow this show")
    return _public(svc.get(session.username, identity) or {})


@router.delete("/{identity}", status_code=204, response_class=Response)
def unfollow(identity: TitleId, state: StateDep, session: CsrfDep) -> Response:
    service(state).unfollow(session.username, identity)
    return Response(status_code=204)
