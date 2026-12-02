"""Day 8 review fixes, server team A (docs/EPISODES.md and docs/LIBRARY-HEALTH.md "Day 8 review fixes (server A)").

1. A weekly show comes one release folder per episode. An episode downloaded twice (two releases of E01) made two
   folders hold the same episode, so ``library.overlapping`` split the show into one card per episode, and
   ``display.episodes_after`` (own folder only) named no next episode for any of them. Only folders holding two or
   more episodes now count as another show (or copy); the one-episode folders of a group that does split stay together.
2. ``health.unfinished_checks`` judged completion per download, so a complete episode in a pack still downloading
   lost its correct "bad" result (and was read again from the film drive) at every start. Files qBittorrent reports
   complete are kept, only results stored before the day-7 deploy (PT-16) are looked at, and the cleanup runs once
   (a marker in the settings table), not at every start.
3. ``/display`` waited for ``next`` with no overall limit (a catalog outage or disk stall: ~28 s), holding back the
   heading and lock-screen title on every client. ``next`` now gets ``NEXT_WAIT_SECONDS``, then is None.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from app import display, health
from app.routers import library
from app.routers import media as media_router
from tests.test_d8_server import _bad, _file, _ids, _named_afresh, _next, _torrent  # noqa: F401 - fixture
from tests.test_episodes_library import net  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

WEEKLY = ["Weekly Show S01E01 720p WEB-A/Weekly Show S01E01 720p WEB-A.mkv",
          "Weekly Show S01E01 1080p WEB-B/Weekly Show S01E01 1080p WEB-B.mkv",  # E01 downloaded twice
          "Weekly Show S01E02 720p WEB-A/Weekly Show S01E02 720p WEB-A.mkv",
          "Weekly Show S01E03 720p WEB-A/Weekly Show S01E03 720p WEB-A.mkv"]


def _cards(client, q: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = client.get("/api/library", params={"kind": "series", "q": q}).json()["items"]
    return items


# ----- 1. a weekly show with one episode downloaded twice


def test_a_weekly_show_with_an_episode_downloaded_twice_stays_one_show_with_next(net, media_root) -> None:  # noqa: F811
    client = net.client
    for rel in WEEKLY:
        _file(media_root, rel)
    client.app.state.cs.indexer.scan()
    ids = _ids(client)
    cards = _cards(client, "Weekly Show")
    assert [len(c["files"]) for c in cards] == [4], f"was one card per episode: {[len(c['files']) for c in cards]}"
    for copy in WEEKLY[:2]:
        assert _next(client, ids[copy])["media_id"] == ids[WEEKLY[2]], "either copy of E01 is followed by E02"
    assert _next(client, ids[WEEKLY[2]])["media_id"] == ids[WEEKLY[3]]
    assert _next(client, ids[WEEKLY[3]]) is None


def test_two_whole_seasons_of_one_name_still_split_and_one_episode_folders_stay_together(net, media_root) -> None:  # noqa: F811
    client = net.client
    for n in (1, 2, 3):
        _file(media_root, f"Home Videos S01 Mum/Home Videos S01E0{n}.mkv")
        _file(media_root, f"Home Videos S01 Dad/Home Videos S01E0{n}.mkv")
    for n in (5, 6):  # two weekly folders beside them
        _file(media_root, f"Home Videos S01E0{n} WEB/Home Videos S01E0{n} WEB.mkv")
    client.app.state.cs.indexer.scan()
    ids = _ids(client)
    cards = _cards(client, "Home Videos")
    folders = sorted(sorted({f["media"]["rel_path"].split("/")[0] for f in c["files"]}) for c in cards)
    assert folders == [["Home Videos S01 Dad"], ["Home Videos S01 Mum"],
                       ["Home Videos S01E05 WEB", "Home Videos S01E06 WEB"]], folders
    assert _next(client, ids["Home Videos S01 Mum/Home Videos S01E03.mkv"]) is None, "not the weekly folders' E05"
    assert _next(client, ids["Home Videos S01 Dad/Home Videos S01E01.mkv"])["media_id"] == \
        ids["Home Videos S01 Dad/Home Videos S01E02.mkv"], "its own folder's E02"
    assert _next(client, ids["Home Videos S01E05 WEB/Home Videos S01E05 WEB.mkv"])["media_id"] == \
        ids["Home Videos S01E06 WEB/Home Videos S01E06 WEB.mkv"]


def test_the_folder_rule_alone() -> None:
    def rows(*paths: str) -> list[dict[str, Any]]:
        return [{"id": i, "rel_path": p, "root_index": 0} for i, p in enumerate(paths)]

    assert not library.overlapping(rows("A E01/S01E01.mkv", "B E01/S01E01.mkv", "C E02/S01E02.mkv")), "copies"
    assert not library.overlapping(rows("Whole/S01E01.mkv", "Whole/S01E02.mkv", "Week E01/S01E01.mkv")), \
        "a season and a one-episode copy beside it"
    assert library.overlapping(rows("A/S01E01.mkv", "A/S01E02.mkv", "B/S01E01.mkv", "B/S01E04.mkv"))
    assert library.overlapping(rows("A/S01E01-E02.mkv", "B/S01E01.mkv", "B/S01E02.mkv")), "a two-episode file counts"
    assert library.show_parts(rows("A E01/S01E01.mkv", "B E01/S01E01.mkv")) is None
    assert library.show_parts(rows("A/S01E01.mkv", "A/S01E02.mkv", "B/S01E01.mkv", "B/S01E02.mkv",
                                   "Week/S01E05.mkv")) == [(0, "A"), (0, "A"), (0, "B"), (0, "B"), None]


# ----- 2. results stored from files still downloading, once


DAY7_DEPLOYED = 1795338300.0  # 2026-11-22 09:05 UTC, merge ae38a2b (docs/days/DAY-07.md): PT-16 refuses unfinished files
PT16_BEFORE = DAY7_DEPLOYED - 86400  # a result stored the day before


def _monitor(client, fake_qbit, media_root, monkeypatch, *, checked: float) -> tuple[Any, dict[str, int]]:
    names = ["Pack.S01/Pack.S01E01.mkv", "Pack.S01/Pack.S01E02.mkv", "Still.Coming.2024.mkv"]
    for name in names:
        _file(media_root, name)
    state = client.app.state.cs
    state.indexer.scan()
    ids = _ids(client)
    for name in names:
        _bad(state, ids[name], checked)
    for t in (_torrent(state, "Pack.S01", progress=0.6), _torrent(state, "Still.Coming.2024.mkv", progress=0.4)):
        fake_qbit.torrents[t["hash"]] = t
    pack = _torrent(state, "Pack.S01", progress=0.6)["hash"]

    async def files(digest: str) -> list[dict[str, Any]]:  # E01 complete, E02 still coming
        assert digest == pack, "only the pack holding a stored result is asked"
        return [{"name": "Pack.S01/Pack.S01E01.mkv", "progress": 1}, {"name": "Pack.S01/Pack.S01E02.mkv",
                                                                         "progress": 0.2}]

    monkeypatch.setattr(state.qbit, "files", files)
    return state, {name: ids[name] for name in names}


def test_a_complete_episode_in_a_pack_still_downloading_keeps_its_result(authed, fake_qbit, media_root,
                                                                         monkeypatch) -> None:
    state, ids = _monitor(authed, fake_qbit, media_root, monkeypatch, checked=PT16_BEFORE)
    assert asyncio.run(health.HealthMonitor(state).clear_unfinished()) == 2
    status = {name: health.stored(state.db, mid)["status"] for name, mid in ids.items()}
    assert status == {"Pack.S01/Pack.S01E01.mkv": "bad",  # complete: a true result, was removed at every start
                      "Pack.S01/Pack.S01E02.mkv": "unchecked", "Still.Coming.2024.mkv": "unchecked"}


def test_the_cleanup_runs_once_not_at_every_start(authed, fake_qbit, media_root, monkeypatch) -> None:
    state, ids = _monitor(authed, fake_qbit, media_root, monkeypatch, checked=PT16_BEFORE)
    assert asyncio.run(health.HealthMonitor(state).clear_unfinished()) == 2
    _bad(state, ids["Still.Coming.2024.mkv"], PT16_BEFORE + 1)  # (as a result a check on demand stored)
    second = health.HealthMonitor(state)  # the next start
    assert asyncio.run(second.clear_unfinished()) == 0 and second.cleared == 0, "done once: not swept again"
    assert health.stored(state.db, ids["Still.Coming.2024.mkv"])["status"] == "bad"


def test_without_qbittorrent_the_cleanup_waits_and_is_not_marked_done(authed, fake_qbit, media_root,
                                                                      monkeypatch) -> None:
    import httpx

    state, ids = _monitor(authed, fake_qbit, media_root, monkeypatch, checked=PT16_BEFORE)
    fake_qbit.fail_with = httpx.ConnectError("refused")
    assert asyncio.run(health.HealthMonitor(state).clear_unfinished()) is None
    fake_qbit.fail_with = None
    state.qbit._down_until = 0.0  # (the client's breaker: the next start is minutes later)
    assert asyncio.run(health.HealthMonitor(state).clear_unfinished()) == 2, "the next start still does it"


def test_results_stored_since_the_day_7_deploy_are_never_removed(authed, fake_qbit, media_root, monkeypatch) -> None:
    state, ids = _monitor(authed, fake_qbit, media_root, monkeypatch, checked=DAY7_DEPLOYED + 60)
    assert health.PT16_SINCE == DAY7_DEPLOYED
    assert asyncio.run(health.HealthMonitor(state).clear_unfinished()) == 0
    assert {health.stored(state.db, mid)["status"] for mid in ids.values()} == {"bad"}


def test_the_rule_alone_skips_finished_files_and_new_results() -> None:
    rows = [{"media_id": 1, "checked_at": 100.0, "rel_path": "P/e1.mkv"},
            {"media_id": 2, "checked_at": 100.0, "rel_path": "P/e2.mkv"},
            {"media_id": 3, "checked_at": DAY7_DEPLOYED + 1, "rel_path": "P/e3.mkv"}]
    torrents = [{"name": "P", "content_path": "/dl/P", "progress": 0.9999, "completion_on": -1}]  # dead at 99.99%
    assert health.unfinished_checks(rows, torrents, "/dl", finished={"P/e1.mkv"}) == [2]
    assert health.unfinished_checks(rows, torrents, "/dl") == [1, 2], "without the file list: as before"


# ----- 3. /display never waits long for next


def test_display_answers_without_next_when_the_next_lookup_is_slow(net, media_root, monkeypatch, caplog) -> None:  # noqa: F811
    import logging

    client = net.client
    for n in (1, 2):
        _file(media_root, f"Sandbox Show/Season 01/Sandbox Show S01E0{n}.mkv")
    client.app.state.cs.indexer.scan()
    ids = _ids(client)
    first, second = (ids[f"Sandbox Show/Season 01/Sandbox Show S01E0{n}.mkv"] for n in (1, 2))
    real = display.describe

    async def describe(state: Any, row: Any, cached: Any = None) -> dict[str, Any]:
        if int(dict(row)["id"]) == second:  # the next file's heading: a catalog outage, a disk stall
            await asyncio.sleep(5)
        return await real(state, row, cached)

    monkeypatch.setattr(display, "describe", describe)
    monkeypatch.setattr(media_router, "NEXT_WAIT_SECONDS", 0.3)
    caplog.set_level(logging.DEBUG, logger="app.routers.media")
    started = time.monotonic()
    shown = client.get(f"/api/media/{first}/display").json()
    took = time.monotonic() - started
    assert took < 2.0, f"/display waited {took:.1f} s for next"
    assert (shown["title"], shown["subtitle"], shown["next"]) == ("Sandbox Show", "S1 E1", None)  # day-15 form
    assert any("next episode" in r.getMessage() for r in caplog.records)
    monkeypatch.setattr(display, "describe", real)
    assert _next(client, first)["media_id"] == second, "an ordinary lookup is unchanged"
