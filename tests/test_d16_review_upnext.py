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


def _loop_while_grouped(client: TestClient) -> tuple[list[dict[str, Any]], int, int, int]:
    """One Continue watching read with a heartbeat on the app's own event loop, all in whole ms: (cards, the read,
    the grouping (timed around ``display.series_groups``), the loop's longest stall while the grouping ran: the
    part of a gap between two beats that falls inside the grouping)."""
    beats: list[tuple[float, float]] = []
    grouped: list[tuple[float, float]] = []
    stop = threading.Event()
    real = display.series_groups

    def series_groups(db: Any) -> display.SeriesGroups:  # the real signature
        began = time.monotonic()
        try:
            return real(db)
        finally:
            grouped.append((began, time.monotonic()))

    async def beat() -> None:
        last = time.monotonic()
        while not stop.is_set():
            await asyncio.sleep(0.01)
            now = time.monotonic()
            beats.append((last, now))
            last = now

    display.series_groups = series_groups
    running = client.portal.start_task_soon(beat)
    try:
        started = time.monotonic()
        cards = _cards(client)
        took = time.monotonic() - started
    finally:
        stop.set()
        display.series_groups = real
        running.result(timeout=10)
    assert len(grouped) == 1, "one grouping a read"
    (g0, g1), = grouped
    stalled = max(min(b, g1) - max(a, g0) for a, b in beats)
    return cards, round(took * 1000), round((g1 - g0) * 1000), round(max(stalled, 0) * 1000)


def test_the_event_loop_keeps_serving_while_a_large_library_is_grouped(authed: TestClient, media_root,
                                                                       named_afresh) -> None:  # noqa: F811
    """A heartbeat on the app's own event loop (where the HLS segments are served) while Continue watching lists
    three next episodes in a library of 40,000 more episode rows. Before the review the three lookups grouped the
    library on the loop, ~0.5 s each here (CPU, so neither the semaphore nor the 2.5 s wait could interrupt it)."""
    ids = _shows(authed, media_root)
    _filler(authed, 40_000)
    cards, took_ms, grouped_ms, stalled_ms = _loop_while_grouped(authed)
    print(f"day-16 review: 40,000 extra rows: read {took_ms} ms, grouping {grouped_ms} ms, longest event-loop stall "
          f"meanwhile {stalled_ms} ms")
    # Relative, in whole ms (day 27; docs/CI.md "Writing tests that run in parallel"): day 26's fixed 0.4 s failed at
    # 401 ms under CI's load (run 3437). Grouping on the loop (the bug) stalls it for the whole grouping, on any host at
    # any load; in a thread the loop gets the GIL back every 5 ms (stalls of 10-20 ms). A pause of the whole worker
    # stretches the grouping as much as the stall, so only a pause longer than an unloaded grouping fails this.
    assert stalled_ms * 2 < grouped_ms, f"the event loop stalled {stalled_ms} ms of the grouping's {grouped_ms} ms"
    if took_ms < playback.NEXT_WAIT_SECONDS * 1000:  # a very slow host may run past the lookups' wait: no next cards
        assert [c["media"]["id"] for c in cards if c.get("up_next")] == [ids[s][2] for s in reversed(SHOWS)]


def test_the_loop_check_fails_when_the_grouping_runs_on_the_loop(authed: TestClient, media_root, named_afresh,  # noqa: F811
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """The check above still catches the bug (day 27): the read's worker thread hands the grouping to the event loop
    (the portal's ``call`` runs it in the loop's thread and waits), as the lookups did before the review."""
    _shows(authed, media_root)
    _filler(authed, 40_000)
    real = display.series_groups

    def on_the_loop(db: Any) -> display.SeriesGroups:  # the real signature
        return authed.portal.call(real, db)

    monkeypatch.setattr(display, "series_groups", on_the_loop)
    _, _took_ms, grouped_ms, stalled_ms = _loop_while_grouped(authed)
    print(f"day-16 review, the grouping on the loop: grouping {grouped_ms} ms, loop stalled {stalled_ms} ms of it")
    assert grouped_ms >= 100, f"the grouping was measured at all ({grouped_ms} ms; review: else this passes vacuously)"
    assert not stalled_ms * 2 < grouped_ms, "the check would have passed with the grouping on the event loop"


# ----- 2. one show's failure is that show's, never the list's


def test_one_failing_show_leaves_the_others_listed(authed: TestClient, media_root, named_afresh,  # noqa: F811
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    ids = _shows(authed, media_root)
    real = playback._next_episode
    broken = ids["Bravo Show"][1]

    async def next_episode(state: Any, row: dict[str, object], named: dict[str, Any], username: str = "", *,
                           groups: Any = None, torrents: Any = None, title: Any = ...) -> Any:  # the real signature
        if row["id"] == broken:
            raise sqlite3.OperationalError("database is locked")
        return await real(state, row, named, username, groups=groups, torrents=torrents, title=title)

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
