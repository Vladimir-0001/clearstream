"""Day 38: binge-ahead (docs/GET-AND-PLAY.md "Binge-ahead").

The owner's repeat ask (12-10): while an episode plays, the WHOLE next episode is on the NAS about ten minutes before
the end; Play on it showing 0% is the wall. Ready-ahead fetched only the opening (~5%) and paused. Now, for the episode
after the one an account is watching right now, it fetches all of it, yields to any Play wait, race or growing-file
read (held to YIELD_RATE, peers kept), takes the bandwidth back after CALM, and falls back to an opening without room
on the disk. A fake qBittorrent; nothing is downloaded.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from app import readyahead, watch
from app.routers import torrents as torrent_routes
from tests.test_accounts import create, member
from tests.test_readyahead import enable as openings
from tests.test_readyahead import listed, release, rows

SHOW = "tt9900381"  # a made-up show id of the shape the API accepts
FILM = "tt0063350"
H_SHOW = "cd" * 20
H_FILM = "ef" * 20


def binge(client, on: bool = True):
    """Binge-ahead's own opt-in (round 3, lead FINAL 1): what Yes on its once-only card and its Settings switch send."""
    return client.put("/api/ready-ahead/binge", json={"on": on, "attest_rights": on})


def enable(client) -> None:
    """Both opt-ins: openings (Settings' ready-ahead switch, as before) and binge-ahead (its own)."""
    assert openings(client).status_code == 200
    assert binge(client).status_code == 200


def _episodes(n: int) -> list[SimpleNamespace]:
    return [SimpleNamespace(season=1, episode=e, released="2020-01-01") for e in range(1, n + 1)]


@pytest.fixture
def ba(authed, fake_qbit, monkeypatch):
    """Ready-ahead with a TV episode and a film as candidates; ``binge`` says which episode is being reached."""
    state = authed.app.state.cs
    svc = readyahead.service(state)
    show = SimpleNamespace(kind="series", id=SHOW, episodes=_episodes(4))
    film = SimpleNamespace(kind="movie", id=FILM, episodes=[])
    order = [(show, 1, 3), (film, None, None)]
    binge = {"target": (SHOW, 1, 3)}
    limits: list[tuple[str, int]] = []
    hashes = {SHOW: H_SHOW, FILM: H_FILM}

    async def candidates(username):
        return list(order)

    async def binge_target(username):
        return binge["target"]

    async def find(title, season, episode, **_):
        return {"choices": [release(title.id, "fast", recommended=True)]}

    async def add_result(state, provider, torrent_url, magnet_url, title="", *, top=False, member=None, forced=False):
        digest = hashes[torrent_url.removeprefix("tok-")]
        fake_qbit.torrents[digest] = {"hash": digest, "name": title, "progress": 0.01, "state": "downloading",
                                      "size": 1_000_000_000, "amount_left": 990_000_000}
        return torrent_routes.Added(digest, title, "provider", torrent_url, provider)

    async def have(*_):
        return False

    async def set_download_limit(digests, limit):
        limits.extend((d, limit) for d in digests)

    async def stream(entry, t):
        return {"ready": True, "fraction": 0.001, "media": {"id": 987654, "size": 4 * 1024**3}}

    monkeypatch.setattr(svc, "candidates", candidates)
    monkeypatch.setattr(svc, "binge_target", binge_target, raising=False)  # raising: the fail-before reads why
    monkeypatch.setattr(svc, "_have", have)
    monkeypatch.setattr(svc, "_entry_stream", stream)
    monkeypatch.setattr(state.releases, "find", find)
    monkeypatch.setattr(state.qbit, "set_download_limit", set_download_limit)
    monkeypatch.setattr(torrent_routes, "add_result", add_result)
    monkeypatch.setattr(readyahead, "has_free_space", lambda *_: True)
    listed(state, FILM)

    def run():
        state.qbit._read_cache.clear()
        authed.portal.call(svc.run_once)

    return SimpleNamespace(svc=svc, state=state, run=run, order=order, show=show, film=film, binge=binge,
                           limits=limits, qbit=fake_qbit)


def _states(state) -> dict[str, str]:
    return {r["title_id"]: r["state"] for r in rows(state)}


def _waiting(state, on: bool) -> None:
    state._play_waits = {"admin": {"some-download": time.monotonic() + 30.0}} if on else {}


def test_the_episode_after_the_one_being_watched_is_fetched_whole_and_openings_wait(authed, ba) -> None:
    enable(authed)
    ba.run()
    assert _states(ba.state) == {SHOW: "whole"}, "the next episode whole; the film's opening waits for it"
    assert authed.get("/api/ready-ahead").json()["titles"][0]["state"] == "whole", "Settings counts it"
    ba.run()
    assert _states(ba.state) == {SHOW: "whole"}, "one in flight: still no opening beside it"


def test_a_whole_episode_comes_even_with_an_opening_in_flight(authed, ba) -> None:
    """FETCHING_MAX is the openings' limit: an opening already fetching never keeps the next episode from coming."""
    enable(authed)
    ba.binge["target"] = None
    ba.order.reverse()
    ba.run()
    assert _states(ba.state) == {FILM: "fetching"}
    ba.binge["target"] = (SHOW, 1, 3)
    ba.run()
    assert _states(ba.state) == {FILM: "fetching", SHOW: "whole"}


def test_without_a_binge_it_stays_an_opening(authed, ba) -> None:
    enable(authed)
    ba.binge["target"] = None
    ba.run()
    assert _states(ba.state) == {SHOW: "fetching"}, "not watching now: the opening, as before"


def test_it_yields_to_a_play_wait_and_takes_the_bandwidth_back_after_calm(authed, ba, monkeypatch) -> None:
    enable(authed)
    ba.run()
    _waiting(ba.state, True)
    ba.run()
    assert _states(ba.state)[SHOW] == "yielded"
    assert ba.limits == [(H_SHOW, readyahead.YIELD_RATE)], "held to a trickle: peers stay connected"
    assert ba.qbit.torrents[H_SHOW]["state"] == "downloading", "never paused"
    _waiting(ba.state, False)
    ba.run()
    assert _states(ba.state)[SHOW] == "yielded", "the wait just ended: not calm yet"
    monkeypatch.setattr(readyahead, "CALM", 0.0)
    ba.run()
    assert _states(ba.state)[SHOW] == "whole"
    assert ba.limits[-1] == (H_SHOW, 0), "full speed again"


def test_a_new_play_wait_pokes_it_at_once(authed, ba, monkeypatch) -> None:
    """A press's wait reaches the whole episode now, not at its next look (TEND_INTERVAL)."""
    enable(authed)
    ba.run()
    assert ba.svc.yielding is True
    pokes = []
    monkeypatch.setattr(ba.svc, "poke", lambda: pokes.append(1))
    ba.state._ready_ahead = ba.svc
    watch.note_play_wait(ba.state, "admin", {"downloads": [{"hash": "aa" * 20}]})
    assert pokes == [1]
    watch.note_play_wait(ba.state, "admin", {"downloads": [{"hash": "aa" * 20}]})
    assert pokes == [1], "the same wait's next poll: once is enough"
    ba.state._play_waits = {}
    ba.svc.yielding = False
    watch.note_play_wait(ba.state, "admin", {"downloads": [{"hash": "aa" * 20}]})
    assert pokes == [1], "nothing whole in flight: no poke"


def test_plays_claim_of_a_yielded_episode_lifts_the_limit(authed, ba) -> None:
    enable(authed)
    ba.run()
    _waiting(ba.state, True)
    ba.run()
    assert ba.limits == [(H_SHOW, readyahead.YIELD_RATE)]
    _waiting(ba.state, False)
    assert authed.post(f"/api/torrents/{H_SHOW}/resume").status_code == 204  # Get & play on the next episode
    assert rows(ba.state) == []
    assert ba.limits[-1] == (H_SHOW, 0), "the episode being played gets its full speed back"


def _claim(state, how: str) -> None:
    """Someone plays the binge-ahead episode itself, by each way the server sees a press or a watch (#581 r1 MUST)."""
    soon = time.monotonic() + 30.0
    if how == "wait":  # a TV or Android Play's wait: no /resume
        state._play_waits = {"someone-else": {H_SHOW: soon}}
    elif how == "member-wait":  # a member's answer shows the download by its opaque id
        state._play_waits = {"someone-else": {torrent_routes.opaque_id(H_SHOW): soon}}
    elif how == "race":
        state._races = {"press": SimpleNamespace(ended=False, handle="ab" * 20, copies={H_SHOW: object()})}
    else:  # watching the file before it has finished: the Gate reads it
        from app.partial import gate_for

        gate_for(state)._reading[f"{H_SHOW}:0"] = 1


@pytest.mark.parametrize("how", ["wait", "member-wait", "race", "gate"])
@pytest.mark.parametrize("yielded", [False, True])
def test_play_on_the_binge_episode_itself_is_never_slowed(authed, ba, how, yielded) -> None:
    """Review MUST: a press or a watch of the very episode binge-ahead fetches made it yield to itself (16 KiB/s for
    the press's wait, for good while someone watched it). It is theirs now: dropped, full speed, never yielded again."""
    enable(authed)
    ba.run()
    if yielded:
        _waiting(ba.state, True)
        ba.run()
        assert _states(ba.state)[SHOW] == "yielded"
        _waiting(ba.state, False)
        ba.svc._trickled.clear()  # the limit was set before a restart: only the row says so
    _claim(ba.state, how)
    ba.run()
    assert rows(ba.state) == [], "an ordinary download now"
    assert ba.limits[-1] == (H_SHOW, 0), "at full speed"
    held = len(ba.limits)
    ba.run()
    assert all(lim == 0 for _, lim in ba.limits[held - 1:]), "never held to a trickle again"


def test_someone_watching_a_yielded_episode_after_a_restart_gets_its_full_speed(authed, ba, monkeypatch) -> None:
    """Review: the watched path lifted only a limit this process set; one set before a restart stayed at 16 KiB/s."""
    enable(authed)
    ba.run()
    _waiting(ba.state, True)
    ba.run()
    _waiting(ba.state, False)
    ba.svc._trickled.clear()
    monkeypatch.setattr(ba.svc, "_watched", lambda *_: True)

    async def have(*_):
        return True  # being watched: the library has it, so nothing fetches it again

    monkeypatch.setattr(ba.svc, "_have", have)
    ba.run()
    assert rows(ba.state) == []
    assert ba.limits[-1] == (H_SHOW, 0)


def test_a_limit_left_by_a_gone_row_is_lifted(authed, ba) -> None:
    """A row deleted while yielded (removed from Downloads): the trickle never stays on the copy."""
    enable(authed)
    ba.run()
    _waiting(ba.state, True)
    ba.run()
    with ba.state.db.connect() as conn:
        conn.execute("DELETE FROM ready_ahead")
    ba.run()
    assert ba.limits[-1] == (H_SHOW, 0)


def test_without_room_for_the_rest_it_keeps_only_the_opening(authed, ba, monkeypatch) -> None:
    enable(authed)
    ba.run()
    monkeypatch.setattr(readyahead, "has_free_space", lambda _dir, need: need < 500_000_000)
    ba.run()
    assert _states(ba.state)[SHOW] == "fetching", "an opening, primed and paused like any other"


def test_a_low_disk_guard_keeps_only_the_opening(authed, ba, monkeypatch) -> None:
    from app import diskguard

    enable(authed)
    ba.run()
    monkeypatch.setattr(diskguard.service(ba.state), "low", True)
    ba.run()
    assert _states(ba.state)[SHOW] == "fetching"


def test_a_primed_opening_of_the_next_episode_is_resumed_and_fetched_whole(authed, ba) -> None:
    enable(authed)
    ba.binge["target"] = None
    ba.run()
    with ba.state.db.connect() as conn:
        conn.execute("UPDATE ready_ahead SET state='primed' WHERE title_id=?", (SHOW,))
    ba.qbit.torrents[H_SHOW]["state"] = "stoppedDL"
    ba.binge["target"] = (SHOW, 1, 3)
    before = len(ba.qbit.calls)
    ba.run()
    assert _states(ba.state)[SHOW] == "whole"
    assert any(c.endswith(("/start", "/resume")) for c in ba.qbit.calls[before:])


def test_a_finished_whole_episode_is_done(authed, ba) -> None:
    enable(authed)
    ba.run()
    ba.qbit.torrents[H_SHOW].update(progress=1.0, amount_left=0)
    ba.run()
    assert _states(ba.state)[SHOW] == "done"


# ---------------------------------------------------------------- round 3: two opt-ins (lead FINAL 1)
def test_binge_ahead_alone_fetches_only_the_next_episode(authed, ba) -> None:
    """Yes on the card and nothing else: the whole next episode comes; no opening of anything else does."""
    assert binge(authed).status_code == 200
    ba.run()
    assert _states(ba.state) == {SHOW: "whole"}
    ba.binge["target"] = None
    ba.order.reverse()
    with ba.state.db.connect() as conn:
        conn.execute("DELETE FROM ready_ahead")
    ba.run()
    assert _states(ba.state) == {}, "not watching now: openings are their own opt-in, never given"


def test_openings_alone_never_fetch_a_whole_episode(authed, ba) -> None:
    assert openings(authed).status_code == 200
    ba.run()
    assert _states(ba.state)[SHOW] == "fetching", "the opening, exactly as before"
    assert "whole" not in _states(ba.state).values()


def test_turning_openings_off_keeps_the_whole_episode_while_binge_ahead_is_on(authed, ba) -> None:
    enable(authed)
    ba.run()
    assert authed.put("/api/ready-ahead", json={"enabled": False, "attest_rights": False}).status_code == 200
    assert _states(ba.state) == {SHOW: "whole"}
    ba.run()
    assert _states(ba.state) == {SHOW: "whole"}, "binge-ahead's own choice: still fetching"
    assert ba.qbit.torrents[H_SHOW]["state"] == "downloading"


def test_turning_binge_ahead_off_clears_its_episode_and_keeps_openings(authed, ba) -> None:
    enable(authed)
    ba.run()
    assert binge(authed, False).status_code == 200
    assert _states(ba.state) == {}, "its whole episode is cleared"
    assert authed.get("/api/ready-ahead").json()["enabled"] is True, "openings untouched"


# ---------------------------------------------------------------- round 3: the disk it measures (lead FINAL 2)
def test_the_free_space_guard_measures_the_downloads_folder(authed, ba, monkeypatch, tmp_path) -> None:
    """Production keeps downloads on their own disk (/downloads), apart from / and the app's /data. Every free-space
    read of ready-ahead and binge-ahead is of ``downloads_dir``, never of the root or the data volume."""
    downloads = tmp_path / "downloads-disk"
    downloads.mkdir()
    monkeypatch.setattr(ba.state.settings, "downloads_dir", downloads)
    measured: list = []

    def has_free_space(path, need):
        measured.append(path)
        return True

    monkeypatch.setattr(readyahead, "has_free_space", has_free_space)
    enable(authed)
    ba.run()  # _fill
    ba.run()  # _room for the rest of the whole episode
    authed.get("/api/ready-ahead")  # Settings' sentence
    assert _states(ba.state)[SHOW] == "whole"
    assert measured, "it looked"
    assert {str(p) for p in measured} == {str(downloads)}, "only the downloads folder"
    assert not {str(p) for p in measured} & {"/", "/data"}


# ---------------------------------------------------------------- round 3: a probe re-press (lead FINAL 3)
@pytest.fixture
def probe(authed, ba, monkeypatch):
    """Another account (a probe), able to ask about the show the way Play does, through the HTTP API."""
    from app import ratings
    from app.entertainment import Episode, Title

    show = Title(id=SHOW, kind="series", title="Some Show", year="2020",  # a TV episode's show, as the catalog has it
                 episodes=[Episode(season=1, episode=e, title=f"Episode {e}", released="2020-01-01") for e in (1, 2, 3, 4)])

    async def detail(kind, identity, **_):
        return show

    monkeypatch.setattr(ba.state.entertainment, "detail", detail)
    monkeypatch.setattr(ratings, "require", lambda *_: None)
    create(authed, "probe")
    return member(authed, "probe")


@pytest.mark.parametrize("yielded", [False, True])
def test_a_probe_pressing_play_on_the_binge_episode_is_never_slowed(authed, ba, probe, yielded) -> None:
    """The probe presses Play on the very episode binge-ahead is fetching: Play's wait (availability, plan=true) sees
    it, and from then on it is the probe's download at full speed, never held to YIELD_RATE."""
    enable(authed)
    ba.run()
    if yielded:
        _waiting(ba.state, True)
        ba.run()
        assert _states(ba.state)[SHOW] == "yielded"
        _waiting(ba.state, False)
    ba.state.qbit._read_cache.clear()  # its one-second read cache, from before the add
    pressed = len(ba.limits)
    resp = probe.get(f"/api/entertainment/availability/series/{SHOW}", params={"plan": "true"})
    assert resp.status_code == 200, resp.text
    ids = {d["hash"] for d in resp.json()["downloads"]}
    assert ids == {torrent_routes.opaque_id(H_SHOW)}, "the probe sees the episode, by its opaque id"
    assert "probe" in ba.state._play_waits, "Play's wait is on record"
    ba.run()
    assert rows(ba.state) == [], "the probe's now: no longer fetched ahead"
    assert (H_SHOW, readyahead.YIELD_RATE) not in ba.limits[pressed:], "never trickled after the press"
    if yielded:
        assert ba.limits[-1] == (H_SHOW, 0), "the trickle is lifted"
    held = len(ba.limits)
    _waiting(ba.state, True)  # another Play wait elsewhere: nothing to yield now
    ba.run()
    assert all(lim == 0 for _, lim in ba.limits[held:]), "never held to a trickle again"
    assert ba.qbit.torrents[H_SHOW]["state"] == "downloading"


def test_a_probes_resume_of_the_binge_episode_gets_its_full_speed(authed, ba, probe) -> None:
    """The probe's Play resumes it by the opaque id its answer gave (/resume takes either)."""
    enable(authed)
    ba.run()
    _waiting(ba.state, True)
    ba.run()
    _waiting(ba.state, False)
    ba.state.qbit._read_cache.clear()
    assert probe.post(f"/api/torrents/{torrent_routes.opaque_id(H_SHOW)}/resume").status_code == 204
    assert rows(ba.state) == [], "the probe's now, at once: not after its wait's next look"
    assert ba.limits[-1] == (H_SHOW, 0)
    held = len(ba.limits)
    _waiting(ba.state, True)  # another Play wait before the probe's first poll: nothing to yield now
    ba.run()
    assert (H_SHOW, readyahead.YIELD_RATE) not in ba.limits[held:]


# ---------------------------------------------------------------- which episode, and the offer
def _save(state, *, position: float, duration: float = 3000.0, age: float = 0.0, username: str = "admin") -> None:
    with state.db.connect() as conn:
        mid = conn.execute(
            "INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
            "VALUES(0, 'Some.Show.S01E02.mkv', 'Some Show', 'video', 'video/x-matroska', 1, 0, 0)"
        ).lastrowid
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) VALUES(?,?,?,?,?)",
                     (username, mid, position, duration, time.time() - age))


@pytest.fixture
def matched(monkeypatch):
    """The saved file is episode 2 of the show (display/local matching stubbed)."""
    show = SimpleNamespace(kind="series", id=SHOW, episodes=_episodes(3))

    async def describe(state, row, cached=None):
        return {"kind": "series", "title_id": SHOW}

    async def detail(kind, title_id):
        return show

    monkeypatch.setattr("app.display.describe", describe)
    monkeypatch.setattr(watch, "target_for", lambda title, season=None, episode=None, ambiguous=False: title)
    monkeypatch.setattr(watch, "_local_match", lambda rel_path, target: SimpleNamespace(seasons=[1], episodes=[2]))
    return SimpleNamespace(show=show, detail=detail)


@pytest.mark.parametrize(("position", "age", "expected"), [
    (1800.0, 60.0, (SHOW, 1, 3)),  # past halfway, saved a minute ago: watching now
    (120.0, 60.0, None),  # two minutes in (next-ready: BINGE_FROM, 180 s; tests/test_next_ready.py)
    (900.0, 60.0, (SHOW, 1, 3)),  # next-ready: not halfway, but well in
    (1800.0, 960.0, None),  # BINGE_WINDOW (900 s) + 60: watched earlier, not now
])
def test_the_binge_target_is_the_episode_after_the_one_being_watched_now(authed, matched, monkeypatch, position, age,
                                                                         expected) -> None:
    state = authed.app.state.cs
    monkeypatch.setattr(state.entertainment, "detail", matched.detail)
    _save(state, position=position, age=age)
    assert authed.portal.call(readyahead.service(state).binge_target, "admin") == expected


def test_no_binge_target_after_the_last_aired_episode(authed, matched, monkeypatch) -> None:
    state = authed.app.state.cs
    matched.show.episodes = _episodes(2)
    monkeypatch.setattr(state.entertainment, "detail", matched.detail)
    _save(state, position=2900.0)
    assert authed.portal.call(readyahead.service(state).binge_target, "admin") is None


def test_the_offer_shows_once_to_an_account_watching_the_show(authed, matched) -> None:
    state = authed.app.state.cs
    svc = readyahead.service(state)
    assert svc.offer("admin", matched.show) is False, "nothing watched here: no offer"
    _save(state, position=1800.0)
    assert svc.offer("admin", matched.show) is True
    assert binge(authed, False).status_code == 200  # binge.js, on display: "not now" until Yes
    assert svc.offer("admin", matched.show) is False, "shown once: never again"
    answer = authed.get("/api/ready-ahead").json()
    assert (answer["enabled"], answer["binge"]) == (False, False), "showing it turns nothing on"


def test_openings_on_is_no_answer_to_binge_ahead(authed, matched) -> None:
    """Round 3 (lead FINAL 1): openings' consent is not binge-ahead's. An account with openings on is still asked."""
    state = authed.app.state.cs
    _save(state, position=1800.0)
    assert openings(authed).status_code == 200
    svc = readyahead.service(state)
    assert svc.offer("admin", matched.show) is True, "openings on: binge-ahead is still its own question"
    assert authed.get("/api/ready-ahead").json()["binge"] is False
    assert binge(authed).status_code == 200
    assert svc.offer("admin", matched.show) is False, "answered Yes: asked once"
    assert authed.get("/api/ready-ahead").json()["binge"] is True


def test_binge_ahead_needs_the_rights_acknowledgement(authed) -> None:
    resp = authed.put("/api/ready-ahead/binge", json={"on": True, "attest_rights": False})
    assert resp.status_code == 422
    assert authed.get("/api/ready-ahead").json()["binge"] is False
    assert authed.put("/api/ready-ahead/binge", json={"on": False}).status_code == 200, "off needs no acknowledgement"


def test_one_accounts_binge_switch_leaves_anothers_alone(authed) -> None:
    """#581 r3 review SHOULD: user A's PUT /binge never touches user B's setting or B's whole episode."""
    create(authed, "probe")
    other = member(authed, "probe")
    assert binge(other).status_code == 200
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("INSERT INTO ready_ahead(username, kind, title_id, season, episode, info_hash, state, created_at) "
                     "VALUES('probe', 'series', ?, 1, 3, ?, 'whole', ?)", (SHOW, H_SHOW, time.time()))
    for on in (True, False):
        assert binge(authed, on).status_code == 200
        assert other.get("/api/ready-ahead").json()["binge"] is True, "B's own switch, untouched"
        assert [(r["username"], r["state"]) for r in rows(authed.app.state.cs)] == [("probe", "whole")]
    assert authed.get("/api/ready-ahead").json()["binge"] is False


# ---------------------------------------------------------------- review m-c of #574
def test_a_small_file_beside_big_pieces_is_begun_past_a_tenth_of_it() -> None:
    """A 40 MiB file next to 16 MiB pieces at 70% was "not begun" (two shared pieces, ~31 MiB, were its allowance)."""
    mib = 2**20
    raw = {"state": "stoppedDL"}

    def pack(done: float) -> list[dict]:
        return [{"size": 490 * mib, "progress": 1.0, "priority": 1, "piece_range": [0, 30]},
                {"size": 40 * mib, "progress": done, "priority": 1, "piece_range": [30, 33]}]

    assert not watch.resting(raw, pack(0.70)), "70% of it: begun"
    assert watch.resting(raw, pack(0.09)), "the piece it shares, under a tenth of it: not begun"
