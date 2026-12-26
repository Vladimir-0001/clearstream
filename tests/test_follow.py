"""Follow a show: which episodes are fetched, quality choice, limits, back-off, removal and New episodes."""

import hashlib
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app import display, follow
from app.entertainment import Episode, Title
from app.routers import torrents as torrent_routes

SHOW = "tt0903747"


def day(offset: int) -> str:
    # The UTC date, as follow.follow_day uses: the local date is a day behind each evening west of UTC.
    return f"{(datetime.now(timezone.utc).date() + timedelta(days=offset)).isoformat()}T00:00:00.000Z"


def show(episodes):
    return Title(id=SHOW, kind="series", title="Breaking Bad", year="2008-2013", poster=None,
                 episodes=[Episode(season=s, episode=e, title=f"Episode {e}", released=r) for s, e, r in episodes])


def release(season, episodes, tier="1080", level="good", size=1_500_000_000, kind="episode", key=None, **extra):
    name = (f"Breaking.Bad.S{season:02d}" + "".join(f"E{e:02d}" for e in episodes) if kind != "season"
            else f"Breaking.Bad.S{season:02d}") + f".{tier}p.WEB-DL-GRP"
    return {"title": name, "provider": "catalog_index", "torrent_url": f"tok-{name}", "magnet_url": None,
            "key": key or name, "kind": kind, "seasons": [season], "episodes": episodes if kind != "season" else [],
            "tier": tier, "size_bytes": size, "english": True, "languages": [],
            "availability": {"level": level}, "confidence": {"year_differs": False}, **extra}


def choices(*releases):
    tiers = {}
    for r in releases:
        tiers.setdefault(r["tier"], []).append(r)
    return [{"tier": t, "release": rs[0], "alternates": rs[1:]} for t, rs in tiers.items()]


@pytest.fixture
def fs(authed, fake_qbit, monkeypatch):
    """The follow service with the catalog, release search and download add stubbed."""
    state = authed.app.state.cs
    svc = follow.service(state)
    ctx = SimpleNamespace(svc=svc, state=state, title=show([]), found={}, packs={}, added=[], searches=[])

    async def detail(kind, identity, account=None):  # EntertainmentCatalog.detail's signature
        assert (kind, identity) == ("series", SHOW)
        return ctx.title

    async def find(title, season, episode, **_):
        ctx.searches.append((season, episode))
        if episode is None:
            return {"choices": [], "packs": choices(*ctx.packs.get(season, []))}
        return {"choices": choices(*ctx.found.get((season, episode), [])), "packs": []}

    async def add_result(state_, provider, torrent_url, magnet_url, title="", *, top=False, member=None, forced=False):
        digest = hashlib.sha1(title.encode()).hexdigest()  # noqa: S324 - a test id, not security
        ctx.added.append(title)
        fake_qbit.torrents[digest] = {"hash": digest, "name": title, "progress": 0.01, "state": "downloading",
                                      "size": 10**9, "content_path": f"/downloads/{title}"}
        return torrent_routes.Added(digest, title, "provider", torrent_url, provider)

    monkeypatch.setattr(state.entertainment, "detail", detail)
    monkeypatch.setattr(state.releases, "find", find)
    monkeypatch.setattr(torrent_routes, "add_result", add_result)
    monkeypatch.setattr(follow, "has_free_space", lambda *_: True)

    def run():
        state.qbit._read_cache.clear()  # each run sees the current torrent list
        authed.portal.call(svc.run_once)

    ctx.run = run
    return ctx


def follow_show(authed, **body):
    return authed.put(f"/api/follows/{SHOW}", json={"attest_rights": True, **body})


def followed_days_ago(state, days):
    with state.db.connect() as conn:
        conn.execute("UPDATE user_follows SET created_at=?", (time.time() - days * 86400,))


def grabs(state):
    with state.db.connect() as conn:
        return {(r["season"], r["episode"]): dict(r) for r in conn.execute("SELECT * FROM follow_grabs")}


def library_file(state, rel, mtime=None):
    with state.db.connect() as conn:
        cur = conn.execute("INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                           "VALUES(0, ?, 'x', 'video', 'video/mp4', 900000000, ?, ?)",
                           (rel, mtime if mtime is not None else time.time(), time.time()))
        return cur.lastrowid


def test_follow_needs_the_rights_acknowledgement_and_csrf(authed, fs):
    assert authed.get(f"/api/follows/{SHOW}").json() == {"following": False}
    assert authed.put(f"/api/follows/{SHOW}", json={}).status_code == 422
    body = follow_show(authed).json()
    assert body["quality"] == "1080" and body["quality_label"] == "1080p" and body["backfill"] is False
    assert body["wanted_from"] == follow.follow_day(time.time())  # the UTC day of the follow
    assert [f["title_id"] for f in authed.get("/api/follows").json()] == [SHOW]
    # Changing the quality needs no new acknowledgement and keeps the follow's start day.
    followed_days_ago(fs.state, 3)
    changed = authed.put(f"/api/follows/{SHOW}", json={"quality": "720", "max_bytes": 2 * 1024**3}).json()
    assert changed["quality"] == "720" and changed["max_bytes"] == 2 * 1024**3
    assert changed["followed_at"] < time.time() - 2 * 86400
    authed.headers.pop("X-CSRF-Token")
    assert authed.delete(f"/api/follows/{SHOW}").status_code == 403


def test_only_episodes_airing_after_the_follow_are_fetched(authed, fs):
    fs.title = show([(1, 1, day(-30)), (1, 2, day(-20)), (1, 3, day(-2)), (1, 4, day(5))])
    fs.found = {(1, e): [release(1, [e])] for e in (1, 2, 3, 4)}
    follow_show(authed)
    followed_days_ago(fs.state, 10)
    fs.run()
    assert fs.added == ["Breaking.Bad.S01E03.1080p.WEB-DL-GRP"]  # aired after the follow; E4 hasn't aired
    assert grabs(fs.state)[(1, 3)]["state"] == "queued"
    assert authed.get("/api/torrents/submissions").json()[0]["kind"] == "follow"
    fs.run()
    assert len(fs.added) == 1  # already downloading


def test_preferred_quality_then_size_cap_then_fallback(authed, fs):
    fs.title = show([(1, 1, day(0))])
    fs.found = {(1, 1): [release(1, [1], tier="720", size=600 * 1024**2),
                         release(1, [1], tier="1080", size=3 * 1024**3),
                         release(1, [1], tier="2160", size=9 * 1024**3)]}
    follow_show(authed, quality="1080", max_bytes=2 * 1024**3)
    fs.run()
    assert fs.added == ["Breaking.Bad.S01E01.720p.WEB-DL-GRP"]  # the 1080p copy is over the cap


def test_four_k_only_when_asked_and_poor_or_doubtful_copies_never():
    found = {"choices": choices(release(1, [1], tier="2160"),
                                release(1, [1], tier="1080", level="slow"),
                                release(1, [1], tier="720", confidence={"year_differs": True}))}
    assert follow.pick_release(found, "1080", None) is None
    assert follow.pick_release(found, "2160", None)["tier"] == "2160"
    foreign = {"choices": choices(release(1, [1], english=False, languages=["German"]))}
    assert follow.pick_release(foreign, "1080", None) is None
    assert follow.pick_release(foreign, "1080", None, country="Germany")["tier"] == "1080"


def test_library_and_downloading_episodes_are_skipped(authed, fs, fake_qbit):
    fs.title = show([(1, 1, day(0)), (1, 2, day(0)), (1, 3, day(0))])
    fs.found = {(1, e): [release(1, [e])] for e in (1, 2, 3)}
    library_file(fs.state, "Breaking Bad/Season 1/Breaking.Bad.S01E01.1080p.mkv")
    fake_qbit.torrents["ef" * 20] = {"hash": "ef" * 20, "name": "Breaking.Bad.S01E02.720p.HDTV", "progress": 0.3,
                                     "state": "downloading", "content_path": "/downloads/x"}
    follow_show(authed)
    fs.run()
    assert fs.added == ["Breaking.Bad.S01E03.1080p.WEB-DL-GRP"]


def test_concurrency_limit_then_next_after_one_finishes(authed, fs, fake_qbit):
    fs.title = show([(1, e, day(0)) for e in (1, 2, 3)])
    fs.found = {(1, e): [release(1, [e])] for e in (1, 2, 3)}
    follow_show(authed)
    fs.run()
    assert len(fs.added) == follow.MAX_ACTIVE == 2
    first = next(t for t in fake_qbit.torrents.values() if "E01" in t["name"])
    first.update(progress=1.0, state="uploading")
    fs.run()
    assert grabs(fs.state)[(1, 1)]["state"] == "done"
    assert fs.added[-1] == "Breaking.Bad.S01E03.1080p.WEB-DL-GRP"


def test_no_copy_yet_backs_off_then_retries(authed, fs):
    fs.title = show([(1, 1, day(0))])
    follow_show(authed)
    fs.run()
    row = grabs(fs.state)[(1, 1)]
    assert row["state"] == "waiting" and row["attempts"] == 1
    assert row["next_try"] == pytest.approx(time.time() + follow.BACKOFF[0], abs=60)
    fs.run()
    assert fs.searches == [(1, 1)]  # not searched again before the back-off ends
    with fs.state.db.connect() as conn:
        conn.execute("UPDATE follow_grabs SET next_try=0")
    fs.found = {(1, 1): [release(1, [1])]}
    fs.run()
    assert fs.added and grabs(fs.state)[(1, 1)]["state"] == "queued"
    assert follow.backoff(2) == follow.BACKOFF[1] and follow.backoff(99) == follow.BACKOFF[-1]


def test_removed_download_is_not_fetched_again_until_get_missing(authed, fs, fake_qbit, monkeypatch):
    fs.title = show([(1, 1, day(0))])
    fs.found = {(1, 1): [release(1, [1])]}
    follow_show(authed)
    fs.run()
    fake_qbit.torrents.clear()  # removed in Downloads
    monkeypatch.setattr(follow, "ADD_GRACE", 0)
    fs.run()
    fs.run()
    assert grabs(fs.state)[(1, 1)]["state"] == "removed"
    assert len(fs.added) == 1
    assert authed.post(f"/api/follows/{SHOW}/missing").json()["backfill"] is True
    fs.run()
    assert len(fs.added) == 2


def test_get_missing_fetches_back_catalog_with_season_packs(authed, fs):
    fs.title = show([(1, 1, day(-400)), (1, 2, day(-393)), (1, 3, day(-386)),
                     (2, 1, day(-30)), (2, 2, day(-23))])
    fs.packs = {1: [release(1, [], kind="season", size=4 * 1024**3)]}
    fs.found = {(2, 1): [release(2, [1])], (2, 2): [release(2, [2])]}
    library_file(fs.state, "Breaking Bad/Season 2/Breaking.Bad.S02E02.1080p.mkv")
    follow_show(authed, max_bytes=2 * 1024**3)
    fs.run()
    assert fs.added == []  # all aired before the follow
    assert authed.post(f"/api/follows/{SHOW}/missing").status_code == 200
    fs.run()
    # Season 1 is finished and wholly missing: one pack (within 3 x 2 GB). Season 2 has one episode: an episode.
    assert fs.added == ["Breaking.Bad.S01.1080p.WEB-DL-GRP", "Breaking.Bad.S02E01.1080p.WEB-DL-GRP"]
    rows = grabs(fs.state)
    assert {rows[(1, e)]["info_hash"] for e in (1, 2, 3)} == {rows[(1, 1)]["info_hash"]}
    assert authed.post("/api/follows/tt0000001/missing").status_code == 404


def test_stalled_download_is_replaced_by_another_copy(authed, fs, fake_qbit):
    fs.title = show([(1, 1, day(0))])
    fs.found = {(1, 1): [release(1, [1], key="dead"), release(1, [1], key="alive", size=1_600_000_000)]}
    follow_show(authed)
    fs.run()
    with fs.state.db.connect() as conn:
        conn.execute("UPDATE follow_grabs SET created_at=?", (time.time() - follow.STALL_AFTER - 1,))
    fs.run()
    row = grabs(fs.state)[(1, 1)]
    assert row["state"] == "waiting" and row["skip"] == "dead"
    assert not fake_qbit.torrents  # the dead copy was deleted
    with fs.state.db.connect() as conn:
        conn.execute("UPDATE follow_grabs SET next_try=0")
    fs.run()
    assert grabs(fs.state)[(1, 1)]["release_key"] == "alive"


def test_new_episodes_until_started(authed, fs):
    fs.title = show([(1, 1, day(-3)), (1, 2, day(-1))])
    follow_show(authed)
    followed_days_ago(fs.state, 5)
    old = library_file(fs.state, "Breaking Bad/Season 1/Breaking.Bad.S01E01.1080p.mkv", time.time() - 6 * 86400)
    new = library_file(fs.state, "Breaking Bad/Season 1/Breaking.Bad.S01E02.1080p.mkv")
    items = authed.get("/api/follows/new").json()
    assert [(i["season"], i["episode"], i["media"]["id"]) for i in items] == [(1, 2, new)]
    assert items[0]["title"] == "Breaking Bad" and items[0]["episode_title"] == "Episode 2"
    assert authed.get(f"/api/follows/{SHOW}").json()["new"] == [{"season": 1, "episode": 2}]
    assert old != new
    assert authed.put(f"/api/playback/{new}", json={"position": 60, "duration": 2700}).status_code in (200, 204)
    assert authed.get("/api/follows/new").json() == []


def pack_in_library(state, episodes, *, mtime=None):
    """A season pack landed: one library file per episode, all at once. Returns {episode: media id}."""
    return {e: library_file(state, f"Breaking Bad/Season 1/Breaking.Bad.S01E{e:02d}.1080p.mkv", mtime)
            for e in episodes}


def test_a_season_pack_is_one_new_card_with_a_count(authed, fs):
    """The owner (day 31): a downloaded series filled Home's New episodes with one card per episode. The same
    answer is one entry per show: how many, which is next to watch (the first), and its words."""
    fs.title = show([(1, e, day(-3)) for e in range(1, 9)])
    follow_show(authed)
    followed_days_ago(fs.state, 5)
    ids = pack_in_library(fs.state, range(3, 9))
    one = authed.get("/api/follows/new", params={"group": "show"}).json()
    assert len(one) == 1, one  # before: the grouped answer didn't exist and the plain one had 6
    row = one[0]
    assert (row["title_id"], row["title"], row["count"]) == (SHOW, "Breaking Bad", 6)
    assert (row["season"], row["episode"], row["episode_title"], row["media"]["id"]) == (1, 3, "Episode 3", ids[3])
    assert row["words"] == "6 new episodes · S1 E3–E8"
    assert row["in_continue"] is False
    # The sheet's own per-episode list (the "New" labels) and Settings' counts are unchanged.
    assert {(i["season"], i["episode"]) for i in authed.get("/api/follows/new").json()} == {(1, e) for e in range(3, 9)}
    assert {(n["season"], n["episode"]) for n in authed.get(f"/api/follows/{SHOW}").json()["new"]} == \
        {(1, e) for e in range(3, 9)}


def test_one_new_episode_keeps_its_own_words(authed, fs):
    fs.title = show([(1, 1, day(-3)), (1, 2, day(-1))])
    follow_show(authed)
    followed_days_ago(fs.state, 5)
    pack_in_library(fs.state, [2])
    (row,) = authed.get("/api/follows/new", params={"group": "show"}).json()
    assert (row["count"], row["words"]) == (1, "S1 E2 · Episode 2")


def test_gaps_say_how_many_but_not_a_range(authed, fs):
    fs.title = show([(1, e, day(-3)) for e in range(1, 9)])
    follow_show(authed)
    followed_days_ago(fs.state, 5)
    pack_in_library(fs.state, [3, 4, 7])
    (row,) = authed.get("/api/follows/new", params={"group": "show"}).json()
    assert (row["count"], row["episode"], row["words"]) == (3, 3, "3 new episodes")


def test_a_watched_episode_is_not_counted_and_its_show_is_marked_as_in_continue_watching(authed, fs, monkeypatch):
    """Rule 2: a show already in Continue watching is flagged, so Home leaves it out of New episodes and hints on
    its Continue card instead. Episodes the person started never count (guard: the rule's meaning is kept)."""
    from app.routers import playback

    fs.title = show([(1, e, day(-3)) for e in range(1, 9)])
    follow_show(authed)
    followed_days_ago(fs.state, 5)
    ids = pack_in_library(fs.state, range(1, 9))
    assert authed.put(f"/api/playback/{ids[1]}", json={"position": 600, "duration": 2700}).status_code in (200, 204)
    in_continue = {"yes": True}

    async def watching(state, username, reuse=0.0):
        card = SimpleNamespace(display={"kind": "series", "title_id": SHOW} if in_continue["yes"] else None)
        return [card], []

    monkeypatch.setattr(playback, "_watching", watching)
    (row,) = authed.get("/api/follows/new", params={"group": "show"}).json()
    assert (row["count"], row["episode"], row["in_continue"]) == (7, 2, True)  # E1 was started: not new, not next
    in_continue["yes"] = False
    assert authed.get("/api/follows/new", params={"group": "show"}).json()[0]["in_continue"] is False


def test_a_started_episode_puts_its_show_in_continue_watching_by_the_title_id(authed, fs):
    """The real rows, no stand-in for Continue's read: the show's own title id (the one Home's Continue card carries
    as data-show) is what marks it, and another show's resume doesn't."""
    fs.title = show([(1, e, day(-3)) for e in range(1, 5)])
    follow_show(authed)
    followed_days_ago(fs.state, 5)
    ids = pack_in_library(fs.state, range(1, 5))
    # The library names its files from the catalog's cache (the title sheet was opened once), as it does for real.
    videos = [{"season": 1, "episode": e, "title": f"Episode {e}", "released": day(-3)} for e in range(1, 5)]
    fs.state.entertainment._write_cache(f"/meta/series/{SHOW}.json", {"meta": {
        "id": SHOW, "name": "Breaking Bad", "type": "series", "year": "2008", "releaseInfo": "2008", "videos": videos}})
    display._cache.clear()  # describe keeps its answers per (media id, path) across tests
    (row,) = authed.get("/api/follows/new", params={"group": "show"}).json()
    assert (row["count"], row["in_continue"]) == (4, False)
    assert authed.put(f"/api/playback/{ids[1]}", json={"position": 600, "duration": 2700}).status_code in (200, 204)
    (row,) = authed.get("/api/follows/new", params={"group": "show"}).json()
    assert row["title_id"] == SHOW and row["in_continue"] is True, row
    resume = [r for r in authed.get("/api/playback").json() if r["media"]["id"] == ids[1]]
    assert resume and resume[0]["display"]["title_id"] == row["title_id"]  # the id the Continue card hints by


def test_a_show_in_the_next_up_list_is_in_continue_watching_too(authed, fs, monkeypatch):
    from app.routers import playback

    fs.title = show([(1, e, day(-3)) for e in range(1, 4)])
    follow_show(authed)
    followed_days_ago(fs.state, 5)
    pack_in_library(fs.state, [2, 3])

    async def watching(state, username, reuse=0.0):
        return [], [SimpleNamespace(title={"id": SHOW})]

    monkeypatch.setattr(playback, "_watching", watching)
    assert authed.get("/api/follows/new", params={"group": "show"}).json()[0]["in_continue"] is True


def test_a_slow_continue_watching_never_holds_up_the_row(authed, fs, monkeypatch):
    """Continue watching's own read failing or lagging costs only the de-duplication, never the row."""
    import asyncio

    from app.routers import playback

    fs.title = show([(1, e, day(-3)) for e in range(1, 4)])
    follow_show(authed)
    followed_days_ago(fs.state, 5)
    pack_in_library(fs.state, [2, 3])
    monkeypatch.setattr(follow, "CONTINUE_WAIT", 1.0)

    async def stuck(state, username, reuse=0.0):
        await asyncio.sleep(5)

    monkeypatch.setattr(playback, "_watching", stuck)
    (row,) = authed.get("/api/follows/new", params={"group": "show"}).json()
    assert (row["count"], row["in_continue"]) == (2, False)

    async def broken(state, username, reuse=0.0):
        raise RuntimeError("the database is busy")

    monkeypatch.setattr(playback, "_watching", broken)
    assert authed.get("/api/follows/new", params={"group": "show"}).json()[0]["count"] == 2


def test_more_than_thirty_new_episodes_are_all_counted(authed, fs):
    """The plain list stops at 30 (newest first); a show's count must not."""
    fs.title = show([(1, e, day(-3)) for e in range(1, 41)])
    follow_show(authed)
    followed_days_ago(fs.state, 5)
    pack_in_library(fs.state, range(1, 41))
    assert len(authed.get("/api/follows/new").json()) == 30
    (row,) = authed.get("/api/follows/new", params={"group": "show"}).json()
    assert (row["count"], row["episode"], row["words"]) == (40, 1, "40 new episodes · S1 E1–E40")


def test_unfollow_stops_new_fetches(authed, fs):
    fs.title = show([(1, 1, day(0))])
    fs.found = {(1, 1): [release(1, [1])]}
    follow_show(authed)
    assert authed.delete(f"/api/follows/{SHOW}").status_code == 204
    fs.run()
    assert fs.added == [] and authed.get("/api/follows").json() == []


def test_a_copy_refused_for_a_taken_name_is_skipped_next_time(authed, fs, monkeypatch):
    """The desk's review of the taken-name fix: a 409 (its names are already in the downloads folder) is refused
    every time, so Follow skips that copy, as it skips a stalled one; before, every retry picked it again."""
    from fastapi import HTTPException

    fs.title = show([(1, 1, day(0))])
    fs.found = {(1, 1): [release(1, [1], tier="1080", key="taken"), release(1, [1], tier="720", key="free")]}
    stub = torrent_routes.add_result

    async def add_result(state_, provider, torrent_url, magnet_url, title="", **kw):
        if "1080p" in title:
            raise HTTPException(409, torrent_routes.ALREADY_ON_DISK)
        return await stub(state_, provider, torrent_url, magnet_url, title, **kw)

    monkeypatch.setattr(torrent_routes, "add_result", add_result)
    follow_show(authed)
    fs.run()
    row = grabs(fs.state)[(1, 1)]
    assert row["state"] == "waiting" and "taken" in row["skip"].split(","), row
    with fs.state.db.connect() as conn:
        conn.execute("UPDATE follow_grabs SET next_try=0")
    fs.run()
    assert fs.added == ["Breaking.Bad.S01E01.720p.WEB-DL-GRP"], fs.added



@pytest.mark.parametrize(("failure", "waits", "reads", "tended", "lookups"), [
    ("timeout", [60, 1800], 2, 1, 1),
    ("outage", [60, 1800], 2, 0, 0),
    ("unfollow", [60, 1800], 1, 0, 0),
    ("restricted", [60, 1800], 1, 0, 0),
    ("auth", [1800], 1, 0, 0),
    ("after_list", [1800], 1, 1, 0),
    ("active", [60, 60], 2, 1, 1),
    ("tend_only", [60, 60, 60], 3, 2, 1),
])
def test_worker_retries_only_an_unavailable_initial_list(monkeypatch, failure, waits, reads, tended, lookups):
    import asyncio
    from unittest.mock import AsyncMock

    from app.qbit import QbitAuthError, QbitUnavailable

    clock = [10000]
    delays = []
    unavailable = QbitUnavailable("test outage")
    outcomes = {
        "auth": [QbitAuthError("test rejection")], "after_list": [[]],
        "outage": [unavailable, unavailable], "tend_only": [[], unavailable, []],
    }.get(failure, [unavailable, []])
    listing = AsyncMock(side_effect=outcomes)
    worker = follow.FollowService(SimpleNamespace(qbit=SimpleNamespace(torrents=listing)))
    worker.follows = lambda: [] if delays and failure == "unfollow" else [{"username": "viewer", "title_id": SHOW}]
    worker._active = lambda: int(failure in ("active", "tend_only"))
    worker._tend = AsyncMock(side_effect=unavailable if failure == "after_list" else None)
    worker._context = AsyncMock(return_value=None)
    monkeypatch.setattr(follow.ratings, "allowed", lambda *_: not (delays and failure == "restricted"))
    monkeypatch.setattr(follow, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def wait_for(event, timeout):
        event.close()
        assert not worker._lock.locked()
        delays.append(timeout)
        if len(delays) >= len(waits):
            raise asyncio.CancelledError
        clock[0] += timeout
        raise asyncio.TimeoutError

    monkeypatch.setattr(follow, "asyncio", SimpleNamespace(
        sleep=AsyncMock(), wait_for=wait_for, TimeoutError=asyncio.TimeoutError, to_thread=asyncio.to_thread,
    ))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(worker.run_forever())
    assert delays == waits
    assert listing.await_count == reads
    assert worker._tend.await_count == tended
    assert worker._context.await_count == lookups
