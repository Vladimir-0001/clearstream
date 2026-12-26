"""Day 16 review of the next episode in Continue watching (docs/EPISODES.md "Day 16 review: Continue watching").

1. Every ``GET /api/playback`` (each app's home) looked up the next episode of up to 12 shows, and each lookup loaded
   and grouped every video row of the library (``display._series_rows``, ``file_identity`` + ``normalize`` a row) on
   the event loop: 5,000 rows took ~65 ms a show, ~0.8 s a read, and no HLS segment went to any screen meanwhile. Now
   the library is grouped once per read, in a thread (``display.series_groups``), and qBittorrent is asked once.
2. Any error in one show's lookup (a busy database, a root removed from the settings) made the whole list a 500.
3. Hide on a next-episode card stores a hidden point at 0 of 0, which the admin's account stats counted as finished.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import display
from app.routers import playback
from tests.test_d14_server import _file, named_afresh  # noqa: F401 - shared fixture
from tests.test_d16_upnext import EPISODE, SHOW, _cards, _next_up, _show, _watch

pytestmark = pytest.mark.usefixtures("fresh_playback")
SHOWS = ("Alpha Show", "Bravo Show", "Charlie Show")


def _shows(client: TestClient, media_root: Any) -> dict[str, dict[int, int]]:
    """Three shows the catalog doesn't know, S1 E1-E2 each; E1 of each watched to the end, newest last: three next
    cards (S1 E2), Charlie's first."""
    for show in SHOWS:
        for episode in (1, 2):
            _file(media_root, f"{show}/Season 01/{show} S01E{episode:02d}.mkv")
    client.app.state.cs.indexer.scan()
    ids: dict[str, dict[int, int]] = {}
    for show in SHOWS:
        items = client.get("/api/media", params={"q": show, "page_size": 50}).json()["items"]
        ids[show] = {int(i["rel_path"][-6:-4]): i["id"] for i in items}
    for n, show in enumerate(SHOWS):
        _watch(client, ids[show][1], EPISODE, 30 - n)
    return ids


def _next_ids(client: TestClient) -> list[int]:
    return [c["media"]["id"] for c in _cards(client) if c.get("up_next")]


def _filler(client: TestClient, count: int) -> None:
    """``count`` more episode rows in the library (rows only: no file is read), ten to a show."""
    now = time.time()
    with client.app.state.cs.db.connect() as conn:
        conn.executemany(
            "INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
            "VALUES(0, ?, ?, 'video', 'video/x-matroska', 1000, ?, ?)",
            [(f"Filler {i // 10}/Season 01/Filler {i // 10} S01E{i % 10 + 1:02d}.mkv", f"Filler {i // 10}", now, now)
             for i in range(count)])


# ----- 1. the work of a read, and the event loop meanwhile


def test_a_read_groups_the_library_once_in_a_thread_and_asks_qbittorrent_once(
        authed: TestClient, media_root, named_afresh, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    ids = _shows(authed, media_root)
    state = authed.app.state.cs
    loads: list[bool] = []
    real_rows = display._series_rows

    def series_rows(db: Any) -> list[dict[str, Any]]:  # the real signature
        loads.append(threading.current_thread() is threading.main_thread() or _on_a_loop())
        return real_rows(db)

    asked: list[str | None] = []
    real_torrents = state.qbit.torrents

    async def torrents(category: str | None = None) -> list[dict[str, Any]]:  # the real signature
        asked.append(category)
        return await real_torrents(category)

    monkeypatch.setattr(display, "_series_rows", series_rows)
    monkeypatch.setattr(state.qbit, "torrents", torrents)
    assert _next_ids(authed) == [ids[show][2] for show in reversed(SHOWS)], "the three shows' next episodes"
    print("day-16 review: one read with 3 next cards:", {"series_rows": len(loads), "qbit_asks": len(asked)})
    assert len(loads) == 1, "before the review: once per show (3), each grouped on the event loop"
    assert loads == [False], "loaded and grouped in a worker thread, never on the event loop"
    assert len(asked) <= 1, "before the review: one ask for the downloads check and one per show (4)"
    loads.clear()
    asked.clear()
    assert len(_next_up(authed)) == 0 and len(loads) == 1 and len(asked) <= 1, "the next read groups afresh"


def _on_a_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


GROUPED_WAIT = 60.0  # seconds: the read and the barrier wait this long only when the check fails


def _loop_while_grouped(client: TestClient) -> tuple[list[dict[str, Any]], bool, int]:
    """One Continue watching read while a concurrent coroutine waits to serve on the app's own event loop.

    Returns ``(cards, ran_on_loop, served)``: when ``display._series_rows`` runs off the loop (worker thread via
    ``asyncio.to_thread``), it signals the loop and waits on a barrier until the concurrent coroutine executes 5 event
    loop turns (proving the loop keeps serving while grouping is held, with zero wall-clock dependency). When grouping
    runs on the event loop itself (the bug), ``ran_on_loop`` is True and ``served`` is 0."""
    app_loop = client.portal.call(asyncio.get_running_loop)
    entered = asyncio.Event()
    release = threading.Event()
    done = threading.Event()
    ran_on_loop: list[bool] = []
    served = 0
    real_rows = display._series_rows

    def probed_rows(db: Any) -> list[dict[str, Any]]:  # _series_rows's real signature
        on_loop = _on_a_loop()
        ran_on_loop.append(on_loop)
        rows = real_rows(db)
        if not on_loop:
            app_loop.call_soon_threadsafe(entered.set)
            # Day 39 (KNOWN-FLAKES): a bound for the failure only; the barrier, not this, paces a passing run.
            assert release.wait(GROUPED_WAIT), "the event loop never served concurrent pings while grouping waited"
        return rows

    async def serve_while_grouped() -> None:
        nonlocal served
        await entered.wait()
        if done.is_set():
            return
        for _ in range(5):
            await asyncio.sleep(0)
            served += 1
        release.set()

    display._series_rows = probed_rows
    running = client.portal.start_task_soon(serve_while_grouped)
    try:
        cards = _cards(client)
    finally:
        done.set()
        display._series_rows = real_rows
        release.set()
        app_loop.call_soon_threadsafe(entered.set)
        running.result(timeout=10)
    assert len(ran_on_loop) == 1, "one grouping a read"
    return cards, ran_on_loop[0], served


def test_the_event_loop_keeps_serving_while_a_large_library_is_grouped(authed: TestClient, media_root,
                                                                       named_afresh,  # noqa: F811
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """While Continue watching lists three next episodes in a library of 40,000 more episode rows, grouping runs off
    the event loop (``asyncio.to_thread``) and the loop serves concurrent turns while grouping is held on a barrier.
    Before the review the three lookups grouped the library on the loop, stalling HLS segments."""
    # Day 39 (KNOWN-FLAKES): 10 s ran out on a CPU-capped, loaded full-suite run (0 turns served). It bounds the
    # failure only: a passing read returns as soon as the grouping and the barrier finish.
    monkeypatch.setattr(playback, "NEXT_WAIT_SECONDS", GROUPED_WAIT)
    ids = _shows(authed, media_root)
    _filler(authed, 40_000)
    cards, on_loop, served = _loop_while_grouped(authed)
    assert not on_loop, "grouping ran on the event loop instead of a worker thread"
    assert served == 5, f"the event loop served {served} concurrent turns while grouping was held (expected 5)"
    assert [c["media"]["id"] for c in cards if c.get("up_next")] == [ids[s][2] for s in reversed(SHOWS)]


def test_the_loop_check_fails_when_the_grouping_runs_on_the_loop(authed: TestClient, media_root, named_afresh,  # noqa: F811
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """The check above still catches the bug (day 27): the read's worker thread hands the grouping to the event loop
    (the portal's ``call`` runs it in the loop's thread and waits), as the lookups did before the review."""
    monkeypatch.setattr(playback, "NEXT_WAIT_SECONDS", 10.0)
    _shows(authed, media_root)
    _filler(authed, 40_000)
    real = display.series_groups

    def on_the_loop(db: Any) -> display.SeriesGroups:  # the real signature
        return authed.portal.call(real, db)

    monkeypatch.setattr(display, "series_groups", on_the_loop)
    _, on_loop, served = _loop_while_grouped(authed)
    assert on_loop and served == 0, "the check would have passed with the grouping on the event loop"


# ----- 2. one show's failure is that show's, never the list's


def test_one_failing_show_leaves_the_others_listed(authed: TestClient, media_root, named_afresh,  # noqa: F811
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    ids = _shows(authed, media_root)
    real = playback._next_episode
    broken = ids["Bravo Show"][1]

    async def next_episode(state: Any, row: dict[str, object], named: dict[str, Any], username: str = "", *,
                           groups: Any = None, torrents: Any = None, title: Any = ..., captions: Any = None) -> Any:
        if row["id"] == broken:
            raise sqlite3.OperationalError("database is locked")
        return await real(state, row, named, username, groups=groups, torrents=torrents, title=title, captions=captions)

    monkeypatch.setattr(playback, "_next_episode", next_episode)
    assert _next_ids(authed) == [ids["Charlie Show"][2], ids["Alpha Show"][2]], "before the review: a 500"
    assert _next_up(authed) == []


def test_a_busy_database_while_grouping_keeps_the_rest_of_the_list(authed: TestClient, media_root,
                                                                   named_afresh,  # noqa: F811
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    ids = _shows(authed, media_root)
    _watch(authed, ids["Alpha Show"][2], 600, 1)  # Alpha's E2 in progress: an ordinary card

    def series_rows(db: Any) -> list[dict[str, Any]]:  # the real signature
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(display, "_series_rows", series_rows)
    cards = _cards(authed)
    assert [(c["media"]["id"], c["position"], c.get("up_next")) for c in cards] == [(ids["Alpha Show"][2], 600, None)]
    assert _next_up(authed) == []


def test_a_next_episode_on_a_removed_root_keeps_the_list(authed: TestClient, media_root, named_afresh) -> None:  # noqa: F811
    """The next episode's row names a media root no longer in the settings (removed, not rescanned yet): its runtime
    (``_runtime``, ``media_roots[root_index]``) was an IndexError and the whole list a 500."""
    ids = _shows(authed, media_root)
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE media SET root_index=7 WHERE id=?", (ids["Bravo Show"][2],))
    cards = _cards(authed)
    assert [c["media"]["id"] for c in cards if c.get("up_next")][:1] == [ids["Charlie Show"][2]]
    assert ids["Alpha Show"][2] in [c["media"]["id"] for c in cards]
    for c in cards:
        assert c["duration"] == EPISODE, "never 0: the finished episode's runtime when the file's can't be read"


# ----- the family's path: the next episode, then the hand-off between screens


def test_the_next_card_then_the_hand_off_still_resume_where_the_viewer_was(authed: TestClient, media_root,
                                                                         named_afresh) -> None:  # noqa: F811
    """The owner's favourite path after the review: S2 E3 finished on the phone lists S2 E4 at 0:00; S2 E4 played to
    5:00 there, the laptop's Continue watching resumes it at 5:00 (one card, no up_next)."""
    ids = _show(authed, media_root)
    _filler(authed, 2_000)
    _watch(authed, ids["S02E03"], EPISODE - 0.5, 10)
    assert [(c["media"]["id"], c["position"], c["up_next"]["words"]) for c in _cards(authed)] == [
        (ids["S02E04"], 0, "Next: S2 E4")]
    _watch(authed, ids["S02E04"], 300, 1)
    assert [(c["media"]["id"], c["position"], c.get("up_next")) for c in _cards(authed)] == [(ids["S02E04"], 300, None)]
    assert authed.get(f"/api/playback/{ids['S02E04']}").json()["position"] == 300
    assert SHOW in _cards(authed)[0]["media"]["rel_path"]


# ----- 3. Hide on a next episode is not a finish


def test_hiding_a_next_episode_is_not_counted_as_finished_in_the_admin_stats(authed: TestClient, media_root,
                                                                             named_afresh) -> None:  # noqa: F811
    ids = _show(authed, media_root)
    _watch(authed, ids["S02E03"], EPISODE, 10)

    def admin() -> dict[str, Any]:
        r = authed.get("/api/admin/accounts")
        assert r.status_code == 200, r.text
        rows = r.json()
        rows = rows.get("accounts", rows) if isinstance(rows, dict) else rows
        return next(a for a in rows if a["username"] == "admin")

    before = admin()
    assert before["finished"] == 1
    assert authed.delete(f"/api/playback/{ids['S02E04']}").status_code == 204  # Hide on the "Next: S2 E4" card
    after = admin()
    assert (after["finished"], after["in_progress"]) == (1, before["in_progress"]), "before the review: 2 finished"
    watching = authed.get("/api/admin/accounts/admin").json()["watching"]
    assert [w["id"] for w in watching] == [ids["S02E03"]], "the hidden 0:00 point is no title watched (in 1970)"
    # Watching S2 E4 for real lists it again.
    _watch(authed, ids["S02E04"], 200, 1)
    assert [w["id"] for w in authed.get("/api/admin/accounts/admin").json()["watching"]] == [
        ids["S02E04"], ids["S02E03"]]
