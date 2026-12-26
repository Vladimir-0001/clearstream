"""Smart Auto-get (day 32, docs/FOLLOW-SHOWS.md "Smart Auto-get"): what an account watched decides what is fetched next.

The signal and the plan are pure functions, tested directly. The service is run with the catalog, the release search
and the download add stubbed (the Auto-get fixtures), an account's watching written as playback rows, and the quiet
hours, the disk floor and the caps set per test. Fake downloads only."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from app import display, follow, smartget
from app.entertainment import Title
from app.readyahead import RESERVE_BYTES
from tests.test_accounts import create, member
from tests.test_follow import SHOW, choices, library_file, release, show

DAY = 86400
NOW = 1_800_000_000.0


def aired(*seasons: int, per: int = 6) -> list[tuple[int, int]]:
    return [(s, e) for s in seasons for e in range(1, per + 1)]


def plays(*items: tuple[tuple[int, int], float]) -> smartget.Plays:
    """(episode, days ago) -> finished plays."""
    return {k: (2900.0, 3000.0, NOW - ago * DAY) for k, ago in items}


# ------------------------------------------------------------------ the signal


def test_into_a_show_needs_three_finished_episodes_or_over_half_a_season() -> None:
    eps = aired(1)
    assert smartget.signal_for(eps, plays(((1, 1), 2), ((1, 2), 1)), NOW) is None
    sig = smartget.signal_for(eps, plays(((1, 1), 3), ((1, 2), 2), ((1, 3), 1)), NOW)
    assert sig and sig.level == "into" and sig.frontier == (1, 3)
    # Over half a season is enough in a short season: two of three.
    assert smartget.signal_for(aired(1, per=3), plays(((1, 1), 2), ((1, 2), 1)), NOW).level == "into"  # 2 > 1.5
    assert smartget.signal_for(aired(1, per=4), plays(((1, 1), 2), ((1, 2), 1)), NOW) is None  # 2 is not > 2


def test_an_episode_counts_as_finished_when_a_later_one_was_started_or_it_ran_to_the_end() -> None:
    eps = aired(1)
    started = {(1, 1): (400.0, 3000.0, NOW - 3 * DAY), (1, 2): (500.0, 3000.0, NOW - 2 * DAY),
               (1, 3): (600.0, 3000.0, NOW - DAY), (1, 4): (60.0, 3000.0, NOW - DAY)}
    assert smartget.signal_for(eps, started, NOW).level == "into"  # E1-E3 were left for a later one; E4 isn't finished
    assert smartget.signal_for(eps, {k: v for k, v in started.items() if k != (1, 1)}, NOW) is None  # two only
    brief = {(1, e): (3.0, 3000.0, NOW - DAY) for e in (1, 2, 3)}  # three samples are not watching
    assert smartget.signal_for(eps, brief, NOW) is None


def test_a_show_nobody_watched_for_a_month_is_abandoned() -> None:
    old = plays(((1, 1), 41), ((1, 2), 40), ((1, 3), 39))
    assert smartget.signal_for(aired(1), old, NOW) is None
    lately = plays(((1, 1), 29), ((1, 2), 28), ((1, 3), 27))
    assert smartget.signal_for(aired(1), lately, NOW) is not None


def test_a_whole_season_and_into_the_next_is_committed() -> None:
    eps = aired(1, 2)
    one = plays(*[((1, e), 10 - e) for e in range(1, 7)])
    assert smartget.signal_for(eps, one, NOW).level == "into"  # a whole season, the next not started
    two = {**one, **plays(((2, 1), 3), ((2, 2), 2), ((2, 3), 1))}
    sig = smartget.signal_for(eps, two, NOW)
    assert sig.level == "committed" and sig.frontier == (2, 3)
    # An episode of season 1 whose file went away still counts when later ones were watched.
    gone = {k: v for k, v in two.items() if k != (1, 2)}
    assert smartget.signal_for(eps, gone, NOW).level == "committed"


def test_the_furthest_episode_reached_never_moves_back() -> None:
    sig = smartget.signal_for(aired(1), plays(((1, 1), 3), ((1, 2), 2), ((1, 3), 1)), NOW, mark=(1, 5))
    assert sig and sig.frontier == (1, 5)


# ------------------------------------------------------------------ the plan


def inventory(missing: list[tuple[int, int]], ready: list[tuple[int, int]] = (), upcoming: list[tuple[int, int]] = (),
              downloading: list[tuple[int, int]] = ()) -> dict[smartget.Ep, str]:
    out = {k: "missing" for k in missing}
    out |= {k: "ready" for k in ready} | {k: "upcoming" for k in upcoming} | {k: "downloading" for k in downloading}
    return out


def test_into_keeps_the_next_two_ready_and_the_next_one_may_come_any_time() -> None:
    inv = inventory(aired(1)[3:], ready=aired(1)[:3])
    targets, coming, nxt = smartget.plan_for(smartget.Signal("into", (1, 3)), inv)
    assert [(t.season, t.episodes, t.first) for t in targets] == [(1, [4], True), (1, [5], False)]
    assert coming is None and nxt == (1, 4)


def test_at_the_last_two_of_a_season_into_gets_the_next_season_as_a_pack() -> None:
    inv = inventory(aired(1)[4:] + aired(2), ready=aired(1)[:4])
    targets, coming, _ = smartget.plan_for(smartget.Signal("into", (1, 4)), inv)
    assert [(t.season, t.episodes, t.pack) for t in targets] == [(1, [5], False), (1, [6], False),
                                                                (2, [1, 2, 3, 4, 5, 6], True)]
    assert coming == 2
    # Three left in the season: not yet.
    inv = inventory(aired(1)[3:] + aired(2), ready=aired(1)[:3])
    assert all(t.season == 1 for t in smartget.plan_for(smartget.Signal("into", (1, 3)), inv)[0])


def test_committed_gets_the_rest_of_the_season_and_the_next_season_pack() -> None:
    inv = inventory(aired(2)[3:] + aired(3), ready=aired(1) + aired(2)[:3])
    targets, coming, _ = smartget.plan_for(smartget.Signal("committed", (2, 3)), inv)
    assert [(t.season, t.episodes, t.pack) for t in targets] == [(2, [4], False), (2, [5], False), (2, [6], False),
                                                                (3, [1, 2, 3, 4, 5, 6], True)]
    assert coming == 3


def test_no_pack_for_a_season_still_airing_or_partly_here_and_nothing_for_unaired_episodes() -> None:
    inv = inventory(aired(2)[3:] + aired(3)[:4], ready=aired(2)[:3], upcoming=aired(3)[4:])
    targets, _, _ = smartget.plan_for(smartget.Signal("committed", (2, 3)), inv)
    assert not any(t.pack for t in targets)  # season 3 is still airing: episode by episode
    inv = inventory(aired(2)[3:] + aired(3)[1:], ready=aired(2)[:3] + [(3, 1)])
    targets, _, _ = smartget.plan_for(smartget.Signal("committed", (2, 3)), inv)
    assert not any(t.pack for t in targets)  # one episode of it is here: not a whole season to fetch
    assert smartget.plan_for(smartget.Signal("into", (1, 6)), inventory([], ready=aired(1))) == ([], None, None)


# ------------------------------------------------------------------ the service


def days_ago(n: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=n)).strftime("%Y-%m-%dT00:00:00.000Z")


@pytest.fixture
def sg(authed: Any, fake_qbit: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The smart service with the catalog, release search and add stubbed (like tests/test_follow.py's fs)."""
    import hashlib
    from types import SimpleNamespace

    from app.routers import torrents as torrent_routes

    state = authed.app.state.cs
    svc = smartget.service(state)
    ctx = SimpleNamespace(svc=svc, state=state, title=show([]), found={}, packs={}, added=[], quiet=True,
                          free_bytes=10**15, after_add=None, on_find=None, names={})  # the room the volume has; names: other shows

    async def detail(kind: str, identity: str, account: str | None = None) -> Any:
        assert kind == "series"
        if identity != SHOW:  # another show an account watched: known by name, with no episodes of its own
            return Title(id=identity, kind="series", title=ctx.names[identity], year="2000", poster=None, episodes=[])
        return ctx.title

    async def find(title: Any, season: int, episode: int | None, **_: Any) -> dict[str, Any]:
        if ctx.on_find:
            ctx.on_find()
        if episode is None:
            return {"choices": [], "packs": choices(*ctx.packs.get(season, []))}
        return {"choices": choices(*ctx.found.get((season, episode), [])), "packs": []}

    async def add_result(state_: Any, provider: str, torrent_url: str, magnet_url: str | None, title: str = "", *,
                         top: bool = False, member: str | None = None, forced: bool = False) -> Any:
        digest = hashlib.sha1(title.encode()).hexdigest()  # noqa: S324 - a test id, not security
        ctx.added.append(title)
        if ctx.after_add:
            ctx.after_add()
        fake_qbit.torrents[digest] = {"hash": digest, "name": title, "progress": 0.01, "state": "downloading",
                                      "size": 10**9, "content_path": f"/downloads/{title}"}
        return torrent_routes.Added(digest, title, "provider", torrent_url, provider)

    async def describe(state_: Any, row: Any, cached: Any = None) -> dict[str, Any]:
        name = row["rel_path"].split("/")[0]
        if name == "Breaking Bad":
            return {"kind": "series", "title_id": SHOW}
        found = next((i for i, n in ctx.names.items() if n == name), None)
        if found is None:
            found = f"tt{9000000 + len(ctx.names):07d}"
            ctx.names[found] = name
        return {"kind": "series", "title_id": found}

    monkeypatch.setattr(state.entertainment, "detail", detail)
    monkeypatch.setattr(state.releases, "find", find)
    monkeypatch.setattr(torrent_routes, "add_result", add_result)
    monkeypatch.setattr(display, "describe", describe)
    monkeypatch.setattr(follow, "has_free_space", lambda _path, need: ctx.free_bytes >= need)
    monkeypatch.setattr(smartget, "has_free_space", lambda _path, need: ctx.free_bytes >= need)
    monkeypatch.setattr(svc, "in_quiet_hours", lambda now: ctx.quiet)

    def run() -> None:
        state.qbit._read_cache.clear()
        authed.portal.call(svc.run_once)
        svc._seen.clear()  # each run looks again

    ctx.run = run
    ctx.client = authed
    return ctx


def watched(sg: Any, user: str, episodes: list[tuple[int, int]], days: float = 1.0, *, files: bool = True) -> None:
    """The account finished these episodes (files in the library, playback to the end) over the last ``days`` days."""
    n = len(episodes)
    for i, (s, e) in enumerate(episodes):
        media = library_file(sg.state, f"Breaking Bad/Season {s}/Breaking.Bad.S{s:02d}E{e:02d}.1080p.mkv")
        with sg.state.db.connect() as conn:
            conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                         "VALUES(?,?,?,?,?)", (user, media, 2900, 3000, time.time() - (n - i) * days / n * DAY))
        if not files:
            with sg.state.db.connect() as conn:
                conn.execute("DELETE FROM media WHERE id=?", (media,))


def catalog(sg: Any, seasons: int = 3, per: int = 6) -> None:
    sg.title = show([(s, e, days_ago(300 - 30 * s + e)) for s in range(1, seasons + 1) for e in range(1, per + 1)])
    sg.found = {(s, e): [release(s, [e])] for s in range(1, seasons + 1) for e in range(1, per + 1)}
    sg.packs = {s: [release(s, [], kind="season")] for s in range(1, seasons + 1)}


def unarmed(sg: Any) -> None:
    with sg.state.db.connect() as conn:
        conn.execute("DELETE FROM user_smart")
        conn.execute("DELETE FROM smart_grabs")


def agree(sg: Any, on: bool = True) -> Any:
    """The account's yes on the show (the rights acknowledgement included): the account's own, then the show's."""
    if on:
        assert sg.client.put("/api/smart-get", json={"on": True, "attest_rights": True}).status_code == 200
    return sg.client.put(f"/api/smart-get/{SHOW}", json={"on": on, "attest_rights": True})


def titles(sg: Any) -> list[str]:
    return sg.added


def test_into_a_show_fetches_the_next_two_episodes_in_the_quiet_hours(sg: Any) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    agree(sg)
    sg.run()
    assert titles(sg) == ["Breaking.Bad.S01E04.1080p.WEB-DL-GRP", "Breaking.Bad.S01E05.1080p.WEB-DL-GRP"]
    with sg.state.db.connect() as conn:
        assert {r["kind"] for r in conn.execute("SELECT kind FROM submissions")} == {"follow"}  # the Auto-get path
        assert [(r["season"], r["episode"], r["state"]) for r in
                conn.execute("SELECT * FROM follow_grabs ORDER BY episode")] == [(1, 4, "queued"), (1, 5, "queued")]


def test_outside_the_quiet_hours_only_the_next_single_episode_comes(sg: Any) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    agree(sg)
    sg.quiet = False
    sg.run()
    assert titles(sg) == ["Breaking.Bad.S01E04.1080p.WEB-DL-GRP"]
    sg.quiet = True
    sg.run()  # the quiet hours come: the rest of what it wants
    assert titles(sg)[1:] == ["Breaking.Bad.S01E05.1080p.WEB-DL-GRP"]


def test_at_the_last_two_of_a_season_the_next_season_comes_as_one_pack(sg: Any) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:4])
    for e in (5, 6):  # the last two are here already
        library_file(sg.state, f"Breaking Bad/Season 1/Breaking.Bad.S01E0{e}.1080p.mkv")
    agree(sg)
    sg.quiet = False
    sg.run()
    assert titles(sg) == []  # a whole season is a big grab: not while the family might be watching
    sg.quiet = True
    sg.run()
    assert titles(sg) == ["Breaking.Bad.S02.1080p.WEB-DL-GRP"]
    sg.run()
    assert len(titles(sg)) == 1  # not twice


def test_committed_fetches_the_rest_of_the_season_and_the_next_season_pack(
        sg: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(smartget, "MAX_ACTIVE", 10)  # three at once: the in-flight limit has its own test
    catalog(sg, per=5)
    watched(sg, "admin", aired(1, per=5) + aired(2, per=5)[:3], days=10)
    agree(sg)
    sg.run()
    assert titles(sg) == ["Breaking.Bad.S02E04.1080p.WEB-DL-GRP", "Breaking.Bad.S02E05.1080p.WEB-DL-GRP",
                          "Breaking.Bad.S03.1080p.WEB-DL-GRP"]



def test_nothing_is_fetched_without_the_accounts_standing_yes(sg: Any) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    sg.run()
    assert titles(sg) == []  # watching alone is no yes
    body = sg.client.get(f"/api/smart-get/{SHOW}").json()
    assert body["on"] is False and body["available"] is True and body["account"] is False and body["asked"] is False
    assert sg.client.put(f"/api/smart-get/{SHOW}", json={"on": True}).status_code == 422
    assert sg.client.put("/api/smart-get", json={"on": True}).status_code == 422
    # An old Auto-get follow is no yes (Auto-get's yes is per show).
    assert sg.client.put(f"/api/follows/{SHOW}", json={"attest_rights": True}).status_code == 200
    assert sg.client.get("/api/smart-get").json() == {"on": False, "asked": False, "available": True}
    sg.run()
    assert titles(sg) == []
    # "Not now" is asked once and is no yes either; the show's own tick still asks for the rights.
    assert sg.client.put("/api/smart-get", json={"on": False}).json() == {"on": False, "asked": True, "available": True}
    body = sg.client.get(f"/api/smart-get/{SHOW}").json()
    assert body["asked"] is True and body["account"] is False and body["on"] is False
    sg.run()
    assert titles(sg) == []
    assert sg.client.put(f"/api/smart-get/{SHOW}", json={"on": True}).status_code == 422
    # A ready-ahead yes is not smart Auto-get's yes: everyone is asked once on the sheet.
    assert sg.client.put("/api/ready-ahead", json={"enabled": True, "attest_rights": True}).status_code == 200
    with sg.state.db.connect() as conn:
        conn.execute("DELETE FROM smart_accounts")
    assert sg.client.get("/api/smart-get").json() == {"on": False, "asked": False, "available": True}
    assert sg.client.get(f"/api/smart-get/{SHOW}").json()["on"] is False
    sg.run()
    assert titles(sg) == []


def test_ticking_one_show_opts_in_that_show_alone_and_the_accounts_off_clears_it(sg: Any) -> None:
    """The per-show tick never turns the account's yes on (desk review of #452, N1): it opts in this show and no other,
    and it needs the rights acknowledgement when the account has not said yes."""
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    assert sg.client.put(f"/api/smart-get/{SHOW}", json={"on": True}).status_code == 422
    body = sg.client.put(f"/api/smart-get/{SHOW}", json={"on": True, "attest_rights": True}).json()
    assert body["on"] is True and body["account"] is False and body["asked"] is False  # this show; not the account
    assert sg.client.get("/api/smart-get").json() == {"on": False, "asked": False, "available": True}
    with sg.state.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM smart_accounts").fetchone()[0] == 0
    assert sg.svc.effective("admin", SHOW) is True
    assert sg.svc.effective("admin", "tt0000777") is False  # another show of the account stays off
    sg.run()
    assert len(titles(sg)) == 2  # the one show it ticked is looked after
    # The account's own switch off (Settings) is off for everything, including the show it ticked.
    assert sg.client.put("/api/smart-get", json={"on": False}).status_code == 200
    assert sg.svc.effective("admin", SHOW) is False and sg.svc.has_opt_in("admin") is False
    unarmed(sg)
    sg.run()
    assert len(titles(sg)) == 2


def test_a_ready_ahead_yes_is_not_smart_gets_yes_and_the_accounts_own_no_wins(sg: Any) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    assert sg.client.put("/api/ready-ahead", json={"enabled": True, "attest_rights": True}).status_code == 200
    assert sg.client.get("/api/smart-get").json() == {"on": False, "asked": False, "available": True}
    sg.run()
    assert titles(sg) == []  # ready-ahead's yes is for ready-ahead
    assert sg.client.put("/api/smart-get", json={"on": True, "attest_rights": True}).status_code == 200
    assert sg.client.put("/api/smart-get", json={"on": False}).status_code == 200  # Settings: off for itself
    assert sg.client.get(f"/api/smart-get/{SHOW}").json()["on"] is False
    sg.run()
    assert titles(sg) == []
    assert sg.client.put("/api/smart-get", json={"on": True, "attest_rights": True}).status_code == 200
    sg.run()
    assert titles(sg)


def test_the_sheet_asks_the_account_once_and_a_film_or_unknown_id_stores_nothing(sg: Any) -> None:
    catalog(sg)
    with sg.state.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM smart_accounts").fetchone()[0] == 0
    assert sg.client.get(f"/api/smart-get/{SHOW}").json()["asked"] is False
    assert sg.client.put("/api/smart-get", json={"on": True, "attest_rights": True}).json()["on"] is True
    assert sg.client.get(f"/api/smart-get/{SHOW}").json() | {"line": ""} == {
        "available": True, "account": True, "asked": True, "on": True, "line": "", "note": ""}
    other = sg.client.put("/api/smart-get/tt0000999", json={"on": True, "attest_rights": True})  # not a series here
    assert other.status_code == 404 and other.json()["detail"] == "Auto-get is only for shows", other.text  # was "kept ready"
    with sg.state.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_smart").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM smart_accounts").fetchone()[0] == 1  # only the one yes


def test_an_abandoned_show_a_dismissed_show_and_a_switched_off_show_stop(sg: Any) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:3], days=2)
    agree(sg)
    with sg.state.db.connect() as conn:
        conn.execute("UPDATE user_playback SET updated_at=?", (time.time() - 45 * DAY,))
    sg.run()
    assert titles(sg) == []  # nothing watched for 45 days
    with sg.state.db.connect() as conn:
        conn.execute("UPDATE user_playback SET updated_at=?", (time.time() - 3 * DAY,))
        conn.execute("INSERT INTO recommendation_feedback(username, kind, title_id, dismissed) "
                     "VALUES('admin','series',?,1)", (SHOW,))
    sg.run()
    body = sg.client.get(f"/api/smart-get/{SHOW}").json()
    assert titles(sg) == [] and body["on"] is False  # "Not interested"
    assert body["note"] == "You marked this show Not interested, so it stays off."  # and it says so
    assert sg.client.put(f"/api/smart-get/{SHOW}", json={"on": True}).json()["note"] == body["note"]  # ticking too
    with sg.state.db.connect() as conn:
        conn.execute("DELETE FROM recommendation_feedback")
    assert sg.client.get(f"/api/smart-get/{SHOW}").json()["on"] is True
    assert agree(sg, False).json()["on"] is False
    sg.run()
    assert titles(sg) == []
    agree(sg, True)
    sg.run()
    assert titles(sg)


def test_the_administrators_switch_and_nightly_cap(sg: Any) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    agree(sg)
    assert sg.client.get("/api/admin/smart-get").json() == {"enabled": True, "per_night": 6}
    assert sg.client.put("/api/admin/smart-get", json={"enabled": False, "per_night": 6}).json()["enabled"] is False
    assert sg.client.get(f"/api/smart-get/{SHOW}").json()["available"] is False
    sg.run()
    assert titles(sg) == []
    assert sg.client.put("/api/admin/smart-get", json={"enabled": True, "per_night": 1}).status_code == 200
    sg.run()
    assert len(titles(sg)) == 1  # one a night
    sg.run()
    assert len(titles(sg)) == 1
    with sg.state.db.connect() as conn:  # the next night
        conn.execute("UPDATE smart_grabs SET created_at=created_at-?", (21 * 3600,))
    sg.svc._capped = {u: t - 21 * 3600 for u, t in sg.svc._capped.items()}
    sg.run()
    assert len(titles(sg)) == 2
    sg.client.headers.pop("X-CSRF-Token")
    assert sg.client.put("/api/admin/smart-get", json={"enabled": False, "per_night": 6}).status_code == 403


def test_a_show_may_take_only_so_many_grabs_a_night(sg: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(smartget, "SHOW_CAP", 1)
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    agree(sg)
    sg.run()
    sg.run()
    assert len(titles(sg)) == 1



def test_the_free_space_floor_holds_and_counts_what_is_still_to_be_written(sg: Any, fake_qbit: Any) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    agree(sg)
    floor = RESERVE_BYTES  # the test settings keep nothing else free
    sg.free_bytes = floor - 1
    sg.run()
    assert titles(sg) == []  # under the floor itself
    # A download in flight with 40 GB still to write: 20 GB over the floor is not 20 GB of room.
    fake_qbit.torrents["ff" * 20] = {"hash": "ff" * 20, "name": "Some.Other.Download", "progress": 0.0,
                                     "state": "downloading", "size": 40 * 10**9, "content_path": "/downloads/o"}
    sg.free_bytes = floor + 20 * 10**9
    sg.run()
    assert titles(sg) == []
    fake_qbit.torrents["ff" * 20]["state"] = "stoppedDL"  # a stopped one is the person's own choice: not counted
    sg.run()
    assert len(titles(sg)) == 2


def test_two_copies_in_one_pass_cannot_both_use_the_same_room(sg: Any) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    agree(sg)
    sg.free_bytes = RESERVE_BYTES + 2_200_000_000  # room for one 1.5 GB episode, not for two
    sg.run()
    assert titles(sg) == ["Breaking.Bad.S01E04.1080p.WEB-DL-GRP"]


def test_no_more_than_the_follow_downloads_in_flight_limit(sg: Any) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    agree(sg)
    now = time.time()
    with sg.state.db.connect() as conn:  # two other shows' Auto-get downloads, already queued
        for i, other in enumerate(("tt0000001", "tt0000002")):
            conn.execute("INSERT INTO follow_grabs(title_id, season, episode, state, info_hash, created_at, "
                         "updated_at) VALUES(?,1,1,'queued',?,?,?)", (other, f"{i:040d}", now, now))
    sg.run()
    assert titles(sg) == []  # the limit is the same one Auto-get keeps
    with sg.state.db.connect() as conn:
        conn.execute("UPDATE follow_grabs SET state='done' WHERE title_id='tt0000001'")
    sg.run()
    assert len(titles(sg)) == 1  # one free place, one grab


def test_nothing_present_or_downloading_is_fetched_again(sg: Any, fake_qbit: Any) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    library_file(sg.state, "Breaking Bad/Season 1/Breaking.Bad.S01E04.1080p.mkv")  # E4 is here
    fake_qbit.torrents["ef" * 20] = {"hash": "ef" * 20, "name": "Breaking.Bad.S01E05.720p.HDTV", "progress": 0.3,
                                     "state": "downloading", "content_path": "/downloads/x"}
    agree(sg)
    sg.run()
    assert titles(sg) == []  # the next two are here and on the way
    sg.run()
    assert titles(sg) == []



def test_a_follow_grab_someone_removed_is_not_fetched_again(sg: Any, fake_qbit: Any) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    agree(sg)
    sg.run()
    assert len(titles(sg)) == 2
    fake_qbit.torrents.clear()  # both were removed in Downloads: nothing is downloading, nothing is on the NAS
    with sg.state.db.connect() as conn:
        conn.execute("UPDATE follow_grabs SET state='removed'")
        conn.execute("DELETE FROM smart_grabs")
    sg.run()
    assert len(titles(sg)) == 2  # deleting it was a choice


def test_the_furthest_episode_stays_when_a_watched_file_is_deleted(sg: Any) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:4])
    agree(sg)
    sg.run()
    with sg.state.db.connect() as conn:
        row = conn.execute("SELECT mark_s, mark_e FROM user_smart WHERE username='admin'").fetchone()
        assert (row["mark_s"], row["mark_e"]) == (1, 4)
        conn.execute("DELETE FROM media WHERE rel_path LIKE '%S01E04%'")  # the watched file went away
    sg.run()
    with sg.state.db.connect() as conn:
        row = conn.execute("SELECT mark_s, mark_e FROM user_smart WHERE username='admin'").fetchone()
    assert (row["mark_s"], row["mark_e"]) == (1, 4)  # never moves back


def test_the_sheet_says_only_what_is_true_now(sg: Any, fake_qbit: Any) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    agree(sg)
    assert sg.client.get(f"/api/smart-get/{SHOW}").json()["line"] == ""  # nothing looked at yet
    sg.run()
    sg.state.qbit._read_cache.clear()  # a fresh look at qBittorrent, as a moment later
    assert sg.client.get(f"/api/smart-get/{SHOW}").json()["line"] == "Getting the next episode, since you’re watching"
    for t in fake_qbit.torrents.values():
        t.update(progress=1.0, state="uploading")
    for e in (4, 5):
        library_file(sg.state, f"Breaking Bad/Season 1/Breaking.Bad.S01E0{e}.1080p.mkv")
    sg.run()
    sg.state.qbit._read_cache.clear()
    # A finished file alone says nothing about the viewer's captions.
    assert sg.client.get(f"/api/smart-get/{SHOW}").json()["line"] == "The next episode is in your library"
    with sg.state.db.connect() as conn:
        conn.execute("INSERT INTO user_tracks(username, media_id, subtitle, updated_at) "
                     "SELECT 'admin', id, 'off', 1 FROM media WHERE rel_path LIKE '%S01E04%'")
    assert sg.client.get(f"/api/smart-get/{SHOW}").json()["line"] == "The next episode is ready, since you’re watching"
    agree(sg, False)
    assert sg.client.get(f"/api/smart-get/{SHOW}").json()["line"] == ""  # off: it says nothing



def test_one_accounts_shows_stay_its_own(sg: Any) -> None:
    """Member B's answers, rows and fetches are the same whether or not A watches and keeps a show ready; B, with a
    yes of its own and only a film watched, gets nothing from A's watching (the manifest's test for these tables)."""
    catalog(sg)
    create(sg.client, "kid")
    kid = member(sg.client, "kid")
    before = kid.get(f"/api/smart-get/{SHOW}").json()
    watched(sg, "admin", aired(1)[:3])
    agree(sg)
    sg.run()
    assert len(titles(sg)) == 2  # A's, not B's
    assert kid.get(f"/api/smart-get/{SHOW}").json() == before
    assert before["on"] is False and before["line"] == "" and before["account"] is False and before["asked"] is False
    # B says yes and watched one episode of the same show (the same library file) and a film: not "into" the show,
    # so nothing is fetched or remembered for B, whatever A watched of it.
    assert kid.put("/api/smart-get", json={"on": True, "attest_rights": True}).status_code == 200
    movie = library_file(sg.state, "Films/Some Film (2010)/Some.Film.2010.1080p.mkv")
    with sg.state.db.connect() as conn:
        first = conn.execute("SELECT id FROM media WHERE rel_path LIKE '%S01E01%'").fetchone()["id"]
        for media in (movie, first):
            conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                         "VALUES('kid',?,2900,3000,?)", (media, time.time() - 3600))
    sg.run()
    assert len(titles(sg)) == 2  # nothing for B
    with sg.state.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_smart WHERE username='kid'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM smart_grabs WHERE username='kid'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM follow_grabs WHERE username='kid'").fetchone()[0] == 0
    # B's per-show off changes nothing of A's.
    assert kid.put(f"/api/smart-get/{SHOW}", json={"on": False}).status_code == 200
    with sg.state.db.connect() as conn:
        mine = conn.execute("SELECT enabled FROM user_smart WHERE username='admin' AND title_id=?", (SHOW,)).fetchone()
        assert mine["enabled"] == 1
        assert conn.execute("SELECT enabled FROM smart_accounts WHERE username='admin'").fetchone()["enabled"] == 1
    sg.run()
    assert len(titles(sg)) == 2


def test_another_accounts_paused_opening_is_never_taken_over(sg: Any, fake_qbit: Any) -> None:
    """B2: the pseudo-follow claims nothing, so ``FollowService._context`` neither resumes nor un-primes the opening
    ready-ahead keeps paused for B (title_hashes are household-wide), and nothing is queued before ``_fetch``."""
    catalog(sg)
    create(sg.client, "kid")
    name = "Breaking.Bad.S01E04.1080p.WEB-DL-GRP"
    digest = "cd" * 20
    fake_qbit.torrents[digest] = {"hash": digest, "name": name, "progress": 0.05, "state": "stoppedDL",
                                  "size": 10**9, "content_path": f"/downloads/{name}"}
    now = time.time()
    with sg.state.db.connect() as conn:
        conn.execute("INSERT INTO ready_ahead(username, kind, title_id, season, episode, info_hash, state, created_at) "
                     "VALUES('kid','series',?,1,4,?,'primed',?)", (SHOW, digest, now))
    watched(sg, "admin", aired(1)[:3])
    agree(sg)
    sg.run()
    assert fake_qbit.torrents[digest]["state"] == "stoppedDL"  # still paused: nothing resumed it
    with sg.state.db.connect() as conn:
        assert conn.execute("SELECT state FROM ready_ahead WHERE username='kid'").fetchone()["state"] == "primed"
        assert conn.execute("SELECT COUNT(*) FROM follow_grabs WHERE episode=4").fetchone()[0] == 0
    assert "/api/v2/torrents/start" not in fake_qbit.calls and "/api/v2/torrents/resume" not in fake_qbit.calls
    assert titles(sg) == ["Breaking.Bad.S01E05.1080p.WEB-DL-GRP"]  # E4 is the kid's opening: only E5 is missing
    pf = sg.svc._pseudo_follow("admin", SHOW)
    assert follow.wants({"released": "2000-01-01"}, [pf]) is False and pf["backfill"] == 0


def test_the_pseudo_follow_takes_quality_and_size_from_the_account_without_carrying_4k(sg: Any) -> None:
    now = time.time()
    with sg.state.db.connect() as conn:
        conn.execute("INSERT INTO user_follows(username, title_id, title, quality, max_bytes, backfill, created_at) "
                     "VALUES('admin','tt0000007','Other Show','2160',NULL,0,?)", (now,))
    other = sg.svc._pseudo_follow("admin", SHOW)
    assert other["quality"] == "1080" and other["max_bytes"] == smartget.DEFAULT_MAX_BYTES  # 4K is for the show it named
    with sg.state.db.connect() as conn:
        conn.execute("INSERT INTO user_follows(username, title_id, title, quality, max_bytes, backfill, created_at) "
                     "VALUES('admin',?,'Breaking Bad','2160',NULL,0,?)", (SHOW, now + 1))
    own = sg.svc._pseudo_follow("admin", SHOW)
    assert own["quality"] == "2160" and own["max_bytes"] == smartget.DEFAULT_MAX_BYTES  # no size set: still capped


def test_deleting_an_account_removes_what_smart_auto_get_kept(sg: Any) -> None:
    catalog(sg)
    create(sg.client, "kid")
    watched(sg, "kid", aired(1)[:3])
    kid = member(sg.client, "kid")
    assert kid.put("/api/smart-get", json={"on": True, "attest_rights": True}).status_code == 200
    assert kid.put(f"/api/smart-get/{SHOW}", json={"on": True}).status_code == 200
    sg.run()
    assert len(titles(sg)) == 2
    with sg.state.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_smart WHERE username='kid'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM smart_accounts WHERE username='kid'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM smart_grabs WHERE username='kid'").fetchone()[0] == 2
    assert sg.client.delete("/api/admin/accounts/kid").status_code in (200, 204)
    with sg.state.db.connect() as conn:
        for table in ("user_smart", "smart_accounts", "smart_grabs"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE username='kid'").fetchone()[0] == 0  # noqa: S608


def test_the_quiet_hours_count_only_when_learned_or_set_by_the_administrator(sg: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from app import caretaker

    now = time.time()
    hour = int(now // 3600) % 24

    def quiet(learned: bool, override: bool, start: int) -> None:
        monkeypatch.setattr(caretaker, "quiet", lambda db, cfg=None: {
            "start": start, "hours": 3, "learned": learned, "override": override, "days": 5})

    real = smartget.SmartGet.in_quiet_hours  # the fixture replaced the instance's
    quiet(False, False, hour)
    assert real(sg.svc, now) is False  # the default window is a guess: not "quiet" until the caretaker has learned it
    quiet(True, False, hour)
    assert real(sg.svc, now) is True
    quiet(False, True, hour)
    assert real(sg.svc, now) is True  # the administrator's own hours
    quiet(True, False, (hour + 6) % 24)
    assert real(sg.svc, now) is False  # learned, but not now


def test_a_big_copy_waits_for_the_quiet_hours_even_for_the_next_single_episode(sg: Any) -> None:
    catalog(sg)
    sg.found[(1, 4)] = [release(1, [4], size=3 * 1024**3)]  # a remux: over BIG_BYTES
    watched(sg, "admin", aired(1)[:3])
    agree(sg)
    sg.quiet = False
    sg.run()
    assert titles(sg) == []  # E4 is the next episode, but too big for the daytime; E5 is not the next one
    sg.quiet = True
    sg.run()
    assert titles(sg) == ["Breaking.Bad.S01E04.1080p.WEB-DL-GRP", "Breaking.Bad.S01E05.1080p.WEB-DL-GRP"]


def test_an_account_at_its_nights_cap_is_not_looked_at_again_until_a_grab_leaves_the_night(
        sg: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    agree(sg)
    sg.client.put("/api/admin/smart-get", json={"enabled": True, "per_night": 1})
    looked: list[str] = []
    real = sg.svc._account

    async def spy(username: str, cfg: Any, budget: Any) -> bool:
        looked.append(username)
        return await real(username, cfg, budget)

    monkeypatch.setattr(sg.svc, "_account", spy)
    sg.run()
    assert looked == ["admin"] and len(titles(sg)) == 1
    assert sg.svc._more == set() and sg.svc._capped["admin"] > time.time() + 18 * 3600  # frees when the grab ages out
    sg.run()
    sg.run()
    assert looked == ["admin"]  # not recomputed, pass after pass
    sg.svc._capped["admin"] = time.time() - 1  # the grab has left the night
    with sg.state.db.connect() as conn:
        conn.execute("UPDATE smart_grabs SET created_at=created_at-?", (21 * 3600,))
    sg.run()
    assert looked == ["admin", "admin"] and len(titles(sg)) == 2


def test_the_accounts_take_turns_going_first(sg: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    create(sg.client, "kid")
    movie = library_file(sg.state, "Films/Some Film (2010)/Some.Film.2010.1080p.mkv")
    with sg.state.db.connect() as conn:
        for user in ("admin", "kid"):
            conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                         "VALUES(?,?,2900,3000,?)", (user, movie, time.time() - 3600))
    for user in ("admin", "kid"):
        sg.svc.set_account(user, True)
    order: list[str] = []

    async def spy(username: str, cfg: Any, budget: Any) -> bool:
        order.append(username)
        return True

    monkeypatch.setattr(sg.svc, "_account", spy)
    for _ in range(3):
        sg.run()
    assert order == ["admin", "kid", "kid", "admin", "admin", "kid"]


def test_the_line_credits_only_what_smart_auto_get_fetched_for_this_account(sg: Any, fake_qbit: Any) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    for e in (4, 5):  # someone else started both: smart Auto-get has nothing to fetch, and nothing to claim
        name = f"Breaking.Bad.S01E0{e}.720p.HDTV"
        fake_qbit.torrents[f"{e}" * 40] = {"hash": f"{e}" * 40, "name": name, "progress": 0.3, "state": "downloading",
                                           "size": 10**9, "content_path": f"/downloads/{name}"}
    agree(sg)
    sg.run()
    assert titles(sg) == []
    sg.state.qbit._read_cache.clear()
    body = sg.client.get(f"/api/smart-get/{SHOW}").json()
    assert body["on"] is True and body["line"] == ""  # it is downloading, but not because of smart Auto-get


def test_an_account_without_a_standing_yes_is_not_even_looked_at(sg: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    looked: list[str] = []

    async def spy(username: str, cfg: Any, budget: Any) -> bool:
        looked.append(username)
        return True

    monkeypatch.setattr(sg.svc, "_account", spy)
    sg.run()
    assert looked == []  # no catalog, library or release lookups for someone who never said yes
    sg.svc.set_account("admin", True)
    sg.run()
    assert looked == ["admin"]


def test_the_season_line_credits_only_a_season_smart_auto_get_fetched(sg: Any) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:4])
    for e in (5, 6):  # the last two are here already
        library_file(sg.state, f"Breaking Bad/Season 1/Breaking.Bad.S01E0{e}.1080p.mkv")
    agree(sg)
    sg.run()
    assert titles(sg) == ["Breaking.Bad.S02.1080p.WEB-DL-GRP"]
    sg.state.qbit._read_cache.clear()
    assert sg.client.get(f"/api/smart-get/{SHOW}").json()["line"] == "Getting season 2, since you’re watching"
    with sg.state.db.connect() as conn:
        conn.execute("DELETE FROM smart_grabs")  # the same download, but not one smart Auto-get can claim
    sg.state.qbit._read_cache.clear()
    assert sg.client.get(f"/api/smart-get/{SHOW}").json()["line"] == ""


# ------------------------------------------------------------------ the desk's delta review of #452 (round 3)


def test_a_release_of_unknown_size_is_big_and_reserves_room(sg: Any) -> None:
    """N2: ``size_bytes`` None must not skip every size guard: it waits for the quiet hours and reserves the show's
    ``max_bytes`` an episode before it is fetched."""
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    agree(sg)
    sg.found[(1, 4)] = [release(1, [4], size=None)]
    sg.found[(1, 5)] = [release(1, [5], size=None)]
    sg.quiet = False
    sg.run()
    assert titles(sg) == []  # the next single episode would come in the daytime; unknown size makes it big
    assert "admin" in sg.svc._quiet
    sg.quiet = True
    sg.free_bytes = RESERVE_BYTES + 5 * 1024**3  # the default cap is 6 GB an episode: it does not fit
    sg.run()
    assert titles(sg) == []
    sg.free_bytes = RESERVE_BYTES + 7 * 1024**3  # fits once, and the 6 GB it reserved leaves no room for episode 5
    sg.run()
    assert titles(sg) == ["Breaking.Bad.S01E04.1080p.WEB-DL-GRP"]


def test_a_season_pack_of_unknown_size_reserves_room_for_every_episode_it_covers(sg: Any) -> None:
    """N2, the pack case: the reserve is ``max_bytes`` times the episodes covered, not one episode's worth."""
    catalog(sg)
    watched(sg, "admin", aired(1)[:4])
    for e in (5, 6):  # the last two are here already: season 2 comes as one pack
        library_file(sg.state, f"Breaking Bad/Season 1/Breaking.Bad.S01E0{e}.1080p.mkv")
    sg.packs = {2: [release(2, [], kind="season", size=None)]}
    agree(sg)
    sg.quiet = True
    sg.free_bytes = RESERVE_BYTES + 20 * 1024**3  # one episode's 6 GB would fit; six episodes' 36 GB do not
    sg.run()
    assert titles(sg) == []
    sg.free_bytes = RESERVE_BYTES + 40 * 1024**3
    sg.run()
    assert titles(sg) == ["Breaking.Bad.S02.1080p.WEB-DL-GRP"]


def test_switching_off_stops_the_rest_of_a_pass_and_what_started_keeps_running(sg: Any, fake_qbit: Any) -> None:
    """Consent is asked again before each grab: the account turns the show off while the first is being added."""
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    agree(sg)
    sg.after_add = lambda: sg.svc.choose("admin", SHOW, False)
    sg.run()
    assert titles(sg) == ["Breaking.Bad.S01E04.1080p.WEB-DL-GRP"]  # not the second
    assert len(fake_qbit.torrents) == 1  # the one that started is still there: the person removes it in Downloads
    # Off while the second release is being searched for (the check before the grab, not only the one before the search).
    sg.after_add = None
    agree(sg)
    searches: list[int] = []
    sg.on_find = lambda: searches.append(1) or (sg.svc.set_account("admin", False) if len(searches) == 1 else None)
    sg.run()
    assert len(searches) == 1 and len(titles(sg)) == 1  # the search ran, its release was not grabbed


def test_ready_aheads_primed_openings_count_in_the_bytes_still_to_be_written(sg: Any, fake_qbit: Any) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    agree(sg)
    other = "ab" * 20
    fake_qbit.torrents[other] = {"hash": other, "name": "Another.Show.S01E01", "progress": 0.02, "state": "stoppedDL",
                                 "size": 40 * 10**9, "amount_left": 39 * 10**9, "content_path": "/downloads/a"}
    with sg.state.db.connect() as conn:  # ready-ahead's primed opening: paused until a Play, then it writes the rest
        conn.execute("INSERT INTO ready_ahead(username, kind, title_id, season, episode, info_hash, state, created_at) "
                     "VALUES('kid','series','tt0000042',1,1,?,'primed',?)", (other, time.time()))
    sg.free_bytes = RESERVE_BYTES + 20 * 10**9
    sg.run()
    assert titles(sg) == []  # 39 GB still to write once someone presses Play
    with sg.state.db.connect() as conn:
        conn.execute("DELETE FROM ready_ahead")  # a paused download that is nobody's opening is the person's choice
    sg.run()
    assert len(titles(sg)) == 2


def test_other_accounts_shows_do_not_crowd_out_this_accounts_show(sg: Any) -> None:
    """S3: ``_recent_rows`` takes this account's rows only; with every account's, a busy account's 13 shows fill the
    pass's ``MAX_SHOWS`` slots and the kid's show is never looked at."""
    catalog(sg)
    create(sg.client, "kid")
    watched(sg, "kid", aired(1)[:3])
    for n in range(smartget.MAX_SHOWS + 2):
        media = library_file(sg.state, f"Other Show {n}/Season 1/Other.Show.{n}.S01E01.1080p.mkv")
        with sg.state.db.connect() as conn:
            conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                         "VALUES('admin',?,2900,3000,?)", (media, time.time() - 60 - n))
    found = sg.client.portal.call(sg.svc._shows, "kid", [])
    assert [t.id for t, _ in found] == [SHOW]
    assert len(found[0][1]) == 3


def test_a_show_can_be_switched_off_while_the_catalog_is_down_but_not_on(sg: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    catalog(sg)
    agree(sg)

    async def down(*_: Any, **__: Any) -> Any:
        raise RuntimeError("the catalog is unreachable")

    monkeypatch.setattr(sg.state.entertainment, "detail", down)
    off = sg.client.put(f"/api/smart-get/{SHOW}", json={"on": False})
    assert off.status_code == 200 and off.json()["on"] is False
    with sg.state.db.connect() as conn:
        assert conn.execute("SELECT enabled FROM user_smart WHERE username='admin' AND title_id=?",
                            (SHOW,)).fetchone()["enabled"] == 0
    assert sg.client.put(f"/api/smart-get/{SHOW}", json={"on": True}).status_code == 404


def test_a_shared_follow_row_keeps_its_account_when_smart_auto_get_waits_on_it(sg: Any) -> None:
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    agree(sg)
    sg.found[(1, 4)] = []  # nothing to be had for episode 4 now
    now = time.time()
    with sg.state.db.connect() as conn:  # a row the kid's Auto-get waits on, due again
        conn.execute("INSERT INTO follow_grabs(title_id, season, episode, state, username, attempts, next_try, "
                     "created_at, updated_at) VALUES(?,1,4,'waiting','kid',1,0,?,?)", (SHOW, now, now))
    sg.run()
    with sg.state.db.connect() as conn:
        row = conn.execute("SELECT username, attempts FROM follow_grabs WHERE episode=4").fetchone()
    assert (row["username"], row["attempts"]) == ("kid", 2)  # looked at again, still the kid's


def test_raising_the_nightly_share_frees_accounts_waiting_at_their_cap(sg: Any) -> None:
    sg.svc._capped["admin"] = time.time() + 3600
    assert sg.client.put("/api/admin/smart-get", json={"enabled": True, "per_night": 10}).status_code == 200
    assert sg.svc._capped == {}


def test_the_two_new_puts_need_csrf(sg: Any) -> None:
    catalog(sg)
    sg.client.headers.pop("X-CSRF-Token")
    assert sg.client.put("/api/smart-get", json={"on": True, "attest_rights": True}).status_code == 403
    assert sg.client.put(f"/api/smart-get/{SHOW}", json={"on": True, "attest_rights": True}).status_code == 403
    with sg.state.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM smart_accounts").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM user_smart").fetchone()[0] == 0
