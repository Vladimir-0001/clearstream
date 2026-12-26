"""Bugfinder #44 (docs/SUBTITLE-WARMUP.md "Bugfinder #44: the list of a file still downloading"): the first track-list ask
of a brand-new episode got 503 "Media changed". Get & play starts the film while it downloads, and every write moves
the file's ctime, part of ``transcode.subtitle_generation`` (the fence against a same-size, same-date replacement), so
both listing passes saw a "different" file. A file the download client still writes keeps its list when only the
ctime moved; a replacement (new inode) or a finished file whose ctime moves still gets the 503 and its Retry-After."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest

from app import partial, subtitles, transcode
from app.routers import media
from tests.test_d5_applehevc import films  # noqa: F401 - shared fixture
from tests.test_security_d6 import H264_MP4, household  # noqa: F401 - shared fixture

SUBRIP = {"index": 2, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "eng"}}


def _touch_ctime(path: Path) -> None:
    """Move the file's ctime only (what a download's write does to it), never its bytes, size or mtime."""
    before = transcode.subtitle_generation(path)
    mode = path.stat().st_mode
    for _ in range(1_000_000):  # the kernel's ctime clock is coarse (a few ms): chmod until it ticks
        os.chmod(path, mode)
        if transcode.subtitle_generation(path) != before:
            return
    pytest.fail("the ctime never moved")


@pytest.fixture
def writing(household, monkeypatch) -> tuple[Any, int, Path, list[bool]]:  # noqa: F811
    """The sandbox film, its listing run while a 'download' writes to it; ``still[0]``: what the client answers."""
    admin, _who, ids = household
    film = ids["H264"]
    path, _row = media._resolve(admin.app.state.cs, film)
    still = [True]
    listing = media._subtitle_listing

    def written(*args: Any, **kwargs: Any) -> list[dict[str, object]]:
        found = listing(*args, **kwargs)
        _touch_ctime(path)
        return found

    async def downloading(_state: Any, _path: Path, _row: dict[str, object]) -> bool | None:
        return still[0]

    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: {**H264_MP4, "streams": [*H264_MP4["streams"], SUBRIP]})
    monkeypatch.setattr(media, "_subtitle_listing", written)
    monkeypatch.setattr(media, "_still_downloading", downloading)
    media._subtitle_tracks.clear()
    return admin, film, path, still


def test_a_file_still_downloading_gets_its_list(writing) -> None:
    admin, film, _path, _still = writing
    resp = admin.get(f"/api/media/{film}/subtitles")
    assert resp.status_code == 200, resp.text
    assert [t["language"] for t in resp.json()] == ["en"], resp.json()


def test_a_growing_files_list_is_not_kept_under_a_stale_identity(writing) -> None:
    admin, film, _path, _still = writing
    assert admin.get(f"/api/media/{film}/subtitles").status_code == 200
    assert media._subtitle_tracks == {}, "a list read while the file changed is answered, never remembered"


@pytest.mark.parametrize("still", [False, None])
def test_a_finished_or_unknown_file_whose_ctime_moves_still_says_media_changed(writing, still, monkeypatch) -> None:
    admin, film, _path, answer = writing
    answer[0] = still
    monkeypatch.setattr(partial, "recall", lambda _state, _path: None)  # never listed as downloading
    resp = admin.get(f"/api/media/{film}/subtitles")
    assert resp.status_code == 503
    assert resp.headers["Retry-After"] == "1"


def test_an_unanswered_client_decides_by_what_it_last_listed(writing, monkeypatch) -> None:
    """R1 NIT (a): qBittorrent stalls 5-10 s on this server. Unknown (None) is not "finished": a file it listed as
    downloading within ``partial.KNOWN_SECONDS`` (``partial.recall``) keeps its list, as the credits do."""
    admin, film, path, still = writing
    still[0] = None
    asked = []
    monkeypatch.setattr(partial, "recall", lambda _state, seen: asked.append(seen) or object())
    resp = admin.get(f"/api/media/{film}/subtitles")
    assert resp.status_code == 200, resp.text
    assert asked and all(seen == path for seen in asked)
    assert media._subtitle_tracks == {}, "still a list read while the file changed: answered, never remembered"


@pytest.mark.parametrize(("listed", "status"), [(True, 200), (False, 503)])
def test_a_client_slower_than_the_wait_decides_by_what_it_last_listed(writing, monkeypatch, listed, status) -> None:
    """R1 NIT (b): the TimeoutError branch. A client past ``QBIT_WAIT_SECONDS`` is unknown, never a hang."""
    admin, film, _path, _still = writing

    async def stalled(_state: Any, _path: Path, _row: dict[str, object]) -> bool | None:
        await asyncio.sleep(30)
        return True  # pragma: no cover - cancelled by the wait

    monkeypatch.setattr(media, "_still_downloading", stalled)
    monkeypatch.setattr(media, "QBIT_WAIT_SECONDS", 1.0)
    monkeypatch.setattr(partial, "recall", lambda _state, _path: object() if listed else None)
    resp = admin.get(f"/api/media/{film}/subtitles")
    assert resp.status_code == status, resp.text
    if status == 503:
        assert resp.headers["Retry-After"] == "1"


def test_a_replaced_file_still_says_media_changed_while_downloading(writing, monkeypatch) -> None:
    admin, film, path, _still = writing
    copy = path.read_bytes()

    def replaced(*_args: Any, **_kwargs: Any) -> list[dict[str, object]]:
        spare = path.with_suffix(".new")
        spare.write_bytes(copy)
        os.replace(spare, path)  # a new inode, same bytes: the fence d1c66199 added
        return []

    monkeypatch.setattr(media, "_subtitle_listing", replaced)
    resp = admin.get(f"/api/media/{film}/subtitles")
    assert resp.status_code == 503
    assert resp.headers["Retry-After"] == "1"


def test_a_list_kept_waiting_for_a_probe_asks_again_in_5_seconds_not_30(household, monkeypatch) -> None:  # noqa: F811
    admin, _who, ids = household
    monkeypatch.setattr(subtitles, "PROBE_QUEUE_WAIT", 0)
    media._subtitle_tracks.clear()
    for _ in range(subtitles.PROBE_RUNS):
        subtitles._probe_runs.acquire()
    try:
        resp = admin.get(f"/api/media/{ids['H264']}/subtitles")
    finally:
        for _ in range(subtitles.PROBE_RUNS):
            subtitles._probe_runs.release()
    assert resp.status_code == 503
    assert resp.headers["Retry-After"] == str(subtitles.LIST_BUSY_RETRY_AFTER) == "5"
