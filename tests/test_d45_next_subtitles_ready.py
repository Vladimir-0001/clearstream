"""Ready-ahead looks for the next episode's subtitles before playback starts."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import health, readyahead, subfinder, subtitle_warm, watch
from app.routers import media
from tests.test_d29_subs_p0 import Provider, _films

SHOW = {"Show.S01E01.mkv": 1, "Show.S01E02.mkv": 1}


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subtitle_warm, "_pressure", lambda: False)
    monkeypatch.setattr(media, "_schedule_find_ahead", lambda *args: None, raising=False)


def _ready_ahead_finished(state: Any, second: int, monkeypatch: pytest.MonkeyPatch,
                          episode: int = 2) -> list[str] | None:
    """Ready-ahead's whole next episode finished downloading (``_captions``), as during a binge."""
    with state.db.connect() as conn:
        row = conn.execute("SELECT * FROM media WHERE id = ?", (second,)).fetchone()
    monkeypatch.setattr(watch, "download_path", lambda torrent, save: "Show")
    monkeypatch.setattr(watch, "torrent_files", lambda db, rel, who: [row])
    entry = {"info_hash": "ab" * 20, "kind": "series", "season": 1, "episode": episode, "username": "admin",
             "title_id": "tt0000001"}

    async def go() -> list[str] | None:
        await readyahead.service(state)._captions(entry, {"hash": "ab" * 20})
        ready = list(getattr(subtitle_warm.queue(state), "ready", {}).values())  # base: none
        return await ready[0] if ready else None

    return asyncio.run(go())


def test_ready_ahead_finishing_the_next_episode_finds_its_subtitles_before_next(
        authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before: nothing was searched (no ``find_ready``); the next episode opened with no English."""
    fake = Provider()
    state, ids = _films(authed, media_root, SHOW, monkeypatch, fake)
    second = ids["Show.S01E02.mkv"]
    kept = _ready_ahead_finished(state, second, monkeypatch)
    assert len(fake.searched) == 1, "ready-ahead had the next episode: its subtitles are looked for now"
    assert kept == ["en"] and fake.searched[-1].name.endswith("S01E02.mkv")
    assert [t["id"] for t in authed.get(f"/api/media/{second}/subtitles").json() if not t.get("unavailable")] == \
        ["fen", "another"], "Next opens with English, no press"
    assert asyncio.run(subtitle_warm._find_ready(state, second, "admin", "tt0000001", (1, 2))) == []
    assert len(fake.searched) == 1, "searched lately (the find-ahead's own key): never twice"


def test_a_wrong_episode_s_find_is_never_kept(authed: TestClient, media_root: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Provider()
    state, ids = _films(authed, media_root, SHOW, monkeypatch, fake)
    second = ids["Show.S01E02.mkv"]
    assert not asyncio.run(subtitle_warm._find_ready(state, second, "admin", "tt0000001", (1, 3)))
    assert fake.searched == [], "the file is S01E02, not the episode ready-ahead expected"


@pytest.mark.parametrize("guard", ["off", "busy", "paused", "reserve"])
def test_find_ready_guards(guard: str, authed: TestClient, media_root: Path,
                           monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Provider()
    state, ids = _films(authed, media_root, SHOW, monkeypatch, fake)
    second = ids["Show.S01E02.mkv"]
    if guard == "off":
        with state.db.connect() as conn:
            conn.execute("INSERT INTO user_tracks (username, media_id, subtitle, updated_at) VALUES ('admin', ?, 'off', 1)",
                         (second,))
    elif guard == "busy":  # a picture keeps starting: no extra work while it depends on the PC
        monkeypatch.setattr(subtitle_warm, "READY_LOOKS", 2)
        monkeypatch.setattr(subtitle_warm, "READY_WAIT", 0.0)
        monkeypatch.setattr(subtitle_warm, "_pressure", lambda: True)
    elif guard == "paused":  # the provider asked us to slow down
        monkeypatch.setattr(subfinder, "paused_for", lambda db: 60.0)
    else:  # only the presses' reserve left today
        monkeypatch.setattr(subfinder, "remaining", lambda db: subfinder.PRESS_RESERVE)
    assert not asyncio.run(subtitle_warm._find_ready(state, second, "admin", "tt0000001", (1, 2)))
    assert fake.searched == []


def test_one_look_per_file_however_often_ready_ahead_sees_it(authed: TestClient, media_root: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    state, ids = _films(authed, media_root, SHOW, monkeypatch, Provider(languages=()))
    second = ids["Show.S01E02.mkv"]
    calls: list[int] = []
    monkeypatch.setattr(subtitle_warm, "_find_ready", lambda *a: asyncio.sleep(0, calls.append(a[1])))

    async def go() -> None:
        for _ in range(3):
            subtitle_warm.find_ready(state, second, "admin", "tt0000001", (1, 2))
            await asyncio.sleep(0)

    asyncio.run(go())
    assert calls == [second]


@pytest.fixture
def ready_pair(authed, media_root, monkeypatch):
    fake = Provider()
    state, ids = _films(authed, media_root, {"Show.S01E02.mkv": 1, "Show.S01E03.mkv": 1}, monkeypatch, fake)
    return state, fake, ids["Show.S01E02.mkv"], ids["Show.S01E03.mkv"]


def _start(state, mid, who="admin", ep=2):
    scheduled = subtitle_warm.queue(state).ready
    before = set(scheduled.values())
    subtitle_warm.find_ready(state, mid, who, "tt0000001", (1, ep))
    fresh = set(scheduled.values()) - before
    assert len(fresh) == 1
    return fresh.pop()


def test_pause_between_file_check_and_search(ready_pair, monkeypatch):
    state, fake, second, third = ready_pair
    fake.error = subfinder.ProviderError(429, "retry", retry_after=120)
    read = subtitle_warm.jobs.run

    async def go():
        held, release = asyncio.Event(), asyncio.Event()

        async def delay(fn, *args, **kwargs):
            result = await read(fn, *args, **kwargs)
            if fn is subtitle_warm._file and args[1] == third:
                held.set()
                await release.wait()
            return result

        monkeypatch.setattr(subtitle_warm.jobs, "run", delay)
        later = _start(state, third, ep=3)
        await asyncio.wait_for(held.wait(), 6)
        await _start(state, second)
        assert subfinder.paused_for(state.db) > 0
        release.set()
        await later
        assert [ask.episode for ask in fake.searched] == [2]

    asyncio.run(go())


@pytest.mark.parametrize("sweep_first", [True, False])
def test_one_credit_for_a_sweep_and_ready_overlap(ready_pair, monkeypatch, sweep_first):
    state, fake, second, _ = ready_pair
    with state.db.connect() as conn:
        conn.execute("DELETE FROM media_health WHERE media_id != ?", (second,))
    sweep = health.HealthMonitor(state)
    search = fake.search

    async def go():
        held, release = asyncio.Event(), asyncio.Event()

        async def delay(ask):
            if not held.is_set():
                held.set()
                await release.wait()
            return await search(ask)

        monkeypatch.setattr(fake, "search", delay)
        first = asyncio.create_task(sweep.find_pass()) if sweep_first else _start(state, second)
        await asyncio.wait_for(held.wait(), 6)
        try:
            await asyncio.wait_for(_start(state, second) if sweep_first else sweep.find_pass(), 6)
        finally:
            release.set()
        await first
        assert len(fake.downloads) == 1
        if not sweep_first:
            assert not subfinder.searched_lately(state.db, second), "the deferred sweep did not search"

    asyncio.run(go())


def test_recreated_viewer_cannot_receive_the_old_download(ready_pair, authed, media_root, monkeypatch):
    from tests.test_accounts import create

    state, fake, second, _ = ready_pair
    create(authed, "reader")
    download = fake.download
    replaced = []

    async def swap(track):
        data = await download(track)
        assert authed.delete("/api/admin/accounts/reader").status_code == 204
        create(authed, "reader")
        replaced.append(True)
        return data

    monkeypatch.setattr(fake, "download", swap)

    async def go():
        assert not await _start(state, second, "reader")

    asyncio.run(go())
    assert replaced and not subfinder.fetched(media_root / "Show.S01E02.mkv")


def test_shutdown_stops_ready_search(ready_pair, monkeypatch):
    state, fake, second, _ = ready_pair

    async def go():
        started = asyncio.Event()

        async def hold(ask):
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(fake, "search", hold)
        task = _start(state, second)
        await asyncio.wait_for(started.wait(), 6)
        await media.drain_background(wait=0)
        assert task.done() and not health.subtitle_search_slot(state).locked()

    asyncio.run(go())


def test_viewer_with_off_cannot_defer_another_viewers_search(ready_pair, authed):
    from tests.test_accounts import create

    state, fake, second, _ = ready_pair
    create(authed, "reader")
    with state.db.connect() as conn:
        conn.execute("INSERT INTO user_tracks (username,media_id,subtitle,updated_at) VALUES ('admin',?,'off',1)",
                     (second,))

    async def go():
        await _start(state, second)
        assert not fake.searched
        assert await _start(state, second, "reader") == ["en"]

    asyncio.run(go())
