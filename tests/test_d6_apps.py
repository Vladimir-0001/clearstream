"""Day 6, apps team (docs/PLAY-NOW.md "Day 6: the encoder stopped, unreadable sound"): the server's small half.

Native VOD's ``/stats`` says which sound a run plays (``audio``: "other"/"silent", else None), as event HLS's has since
day 5. The VOD playlist is static and Apple's player reads no headers, so the players' 10 s ask is how they hear it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app import vod
from tests.test_vod_fragments import FakeEncoder, copy_run

pytestmark = pytest.mark.usefixtures("fresh_playback")


@pytest.mark.anyio
@pytest.mark.parametrize(("stage", "said"), [("decode", None), ("coerce", None), ("other", "other"),
                                             ("silent", "silent")])
async def test_vod_stats_say_the_runs_sound(anyio_backend, tmp_path: Path, stage: str, said: str | None) -> None:
    proc = FakeEncoder()
    proc.stage = stage  # transcode.Conversion's current audio stage
    session, _run = copy_run(tmp_path, proc=proc)
    assert vod.stats(session.id)["audio"] == said
    await vod.stop(session.id)


@pytest.mark.anyio
async def test_vod_stats_without_a_run_or_a_stage_say_nothing(anyio_backend, tmp_path: Path) -> None:
    session, _run = copy_run(tmp_path)  # a plain encoder (a copy run before day 5's stages): no stage at all
    assert vod.stats(session.id)["audio"] is None
    session.run = None
    assert vod.stats(session.id)["audio"] is None
    await vod.stop(session.id)

