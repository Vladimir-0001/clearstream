"""#185 r2 (docs/STREAMING.md "#185: a TV's leftover stream", round 2): a TV's film A, left with Back while its start
was slow (the keyframe index), then film B. A finished last and superseded B through the shared client id, and the
TV's stale-answer DELETE then ended A too: neither played. Each start from a TV carries a rising number
(``X-Clearstream-Start``); a start older than the newest from that same screen is refused (``transcode.StaleStart``,
a 409) instead of superseding it."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import transcode, vod
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture
from tests.test_ungraceful_reopen_backend import COPY_INFO, _fake_conversion

pytestmark = pytest.mark.usefixtures("fresh_playback")

CID = "tv-0123456789abcdef"
BOUNDARIES = tuple(float(i * 6) for i in range(101))


def _slow_index_for(monkeypatch: pytest.MonkeyPatch, slow: str) -> tuple[asyncio.Event, asyncio.Event]:
    """``vod._index`` answers at once, except for the file named ``slow``: that one sets the first returned event
    (it is waiting) and waits for the second."""
    entered, release = asyncio.Event(), asyncio.Event()

    async def fake_index(path: Path, *_a: Any, **_k: Any) -> tuple[tuple[float, ...], tuple[float, ...]]:
        if path.name == slow:
            entered.set()
            await release.wait()
        return BOUNDARIES, BOUNDARIES[:-1]

    monkeypatch.setattr(vod, "_index", fake_index)
    return entered, release


@pytest.mark.anyio
async def test_native_film_a_answering_after_film_b_is_refused_and_b_plays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = _slow_index_for(monkeypatch, "a.mkv")
    root = tmp_path / "hls"
    transcode.note_start("ellis", "tv", CID, 1)
    a = asyncio.create_task(vod.start(tmp_path / "a.mkv", COPY_INFO, 0.0, 0, root, owner="tv", media_id=10,
                                      account="ellis", client_id=CID, number=1))
    await asyncio.wait_for(entered.wait(), 10)  # A waits in its index
    assert not a.done()
    transcode.note_start("ellis", "tv", CID, 2)  # Back, then film B
    b = await vod.start(tmp_path / "b.mkv", COPY_INFO, 0.0, 0, root, owner="tv", media_id=20, account="ellis",
                        client_id=CID, number=2)
    release.set()
    with pytest.raises(transcode.StaleStart):
        await a
    assert b.id in vod._sessions and not b.closed, "B, the newer, plays on"
    assert len(vod._sessions) == 1
    assert vod._starting == 0, "the refused start's count is given back"


@pytest.mark.anyio
async def test_event_hls_older_start_is_refused_after_a_newer_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_conversion(monkeypatch)
    root = tmp_path / "hls"
    transcode.note_start("ellis", "tv", CID, 5)
    transcode.note_start("ellis", "tv", CID, 4)  # an older one arriving late: the newest stays
    b = await transcode.start_hls(tmp_path / "b.mkv", COPY_INFO, 0.0, 0, root, 20, account="ellis", signin="tv",
                                  client_id=CID, number=5)
    with pytest.raises(transcode.StaleStart):
        await transcode.start_hls(tmp_path / "a.mkv", COPY_INFO, 0.0, 0, root, 10, account="ellis", signin="tv",
                                  client_id=CID, number=4)
    assert b.id in transcode._hls, "B plays on"
    # A newer start from that screen still supersedes, as before; another screen's id is never fenced by it.
    c = await transcode.start_hls(tmp_path / "c.mkv", COPY_INFO, 0.0, 0, root, 30, account="ellis", signin="tv",
                                  client_id=CID, number=6)
    assert b.id not in transcode._hls and c.id in transcode._hls
    transcode.fence_start("ellis", "tv", "tv-otherscreen0001", 1)
    transcode.fence_start("ellis", "tv", CID, 0)  # no number (a phone, an old TV app): never fenced


def test_fence_forgets_after_its_window_and_keeps_a_bounded_table(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(transcode.time, "monotonic", lambda: now[0])
    transcode.note_start("ellis", "tv", CID, 9_000)  # e.g. sent before the TV's clock was set back
    with pytest.raises(transcode.StaleStart):
        transcode.fence_start("ellis", "tv", CID, 10)
    now[0] += transcode.NEWEST_START_SECONDS + 1
    transcode.fence_start("ellis", "tv", CID, 10)  # long since: not held against it
    transcode.note_start("ellis", "tv", CID, 10)
    assert transcode._newest_start[("ellis", "tv", CID)][0] == 10
    for i in range(transcode.NEWEST_START_KEPT + 5):
        transcode.note_start("ellis", "tv", f"tv-screen-{i:08d}", 1)
    assert len(transcode._newest_start) == transcode.NEWEST_START_KEPT


def test_route_refuses_the_older_start_with_a_409_and_ignores_a_malformed_number(
    mkv_client: tuple[TestClient, int],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, **_k: [sys.executable, "-c", "import time; time.sleep(60)"])
    tv = {"X-Clearstream-Client-Id": CID}
    newer = client.get(f"/api/media/{mid}/hls", headers=tv | {"X-Clearstream-Start": "200"})
    assert newer.status_code == 200
    older = client.get(f"/api/media/{mid}/hls", params={"start": 10}, headers=tv | {"X-Clearstream-Start": "100"})
    assert older.status_code == 409
    assert newer.json()["session"] in transcode._hls, "the newer start plays on"
    for bad in ("-1", "1e5", "12345678901234567", "abc"):  # ignored: no number, so not fenced
        rb = client.get(f"/api/media/{mid}/hls", headers={"X-Clearstream-Client-Id": "tv-bad-" + "0" * 10,
                                                          "X-Clearstream-Start": bad})
        assert rb.status_code == 200
