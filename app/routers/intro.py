"""Read-only optional opening, protected like the player's media."""
from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Response

from app import intro
from app.deps import StateDep
from app.routers.media import MemberMedia

router = APIRouter(prefix="/api/media", tags=["media"])


@router.get("/{media_id}/intro")
async def opening(media_id: int, state: StateDep, response: Response,
                  sure: Annotated[bool, MemberMedia]) -> dict[str, float] | None:
    response.headers["Cache-Control"] = "private, no-store"
    if not state.settings.skip_intro or not sure:
        return None
    return await asyncio.to_thread(intro.marker, state, media_id)
