"""Ready before you press Play: opt-in, picking, priming, limits and clean-up."""

import asyncio
import logging
import time
from types import SimpleNamespace

import pytest

from app import readyahead
from app.routers import torrents as torrent_routes

HASH = "ab" * 20


def release(title, level="good", recommended=False, **extra):
    return {"recommended": recommended, "alternates": [],
            "release": {"title": title, "provider": "catalog_index", "torrent_url": f"tok-{title}",
                        "availability": {"level": level}, **extra}}


@pytest.fixture
def ra(authed, fake_qbit, monkeypatch):
    """The account's ready-ahead service with search, add and library lookups stubbed."""
    state = authed.app.state.cs
    svc = readyahead.service(state)
    movie = SimpleNamespace(kind="movie", id="tt0063350", episodes=[])
    added = []

    async def candidates(username):
        return [(movie, None, None)]

    async def find(title, season, episode, **_):
        return {"choices": [release("slow", "slow"), release("best", "fast", recommended=True)]}

    async def add_result(state, provider, torrent_url, magnet_url, title="", *, top=False, member=None, forced=False):
        added.append(torrent_url)
        fake_qbit.torrents[HASH] = {"hash": HASH, "name": title, "progress": 0.01, "state": "downloading"}
        return torrent_routes.Added(HASH, title, "provider", torrent_url, provider)

    async def have(*_):
        return False

    monkeypatch.setattr(svc, "candidates", candidates)
    monkeypatch.setattr(svc, "_have", have)
    monkeypatch.setattr(state.releases, "find", find)
    monkeypatch.setattr(torrent_routes, "add_result", add_result)
    monkeypatch.setattr(readyahead, "has_free_space", lambda *_: True)
    listed(state, movie.id)

    def run():
        state.qbit._read_cache.clear()  # each run sees the current torrent list
        authed.portal.call(svc.run_once)  # on the app's event loop

    return SimpleNamespace(svc=svc, state=state, added=added, run=run, movie=movie, portal=authed.portal)


def listed(state, *ids, username="admin"):
    with state.db.connect() as conn:
        for identity in ids:
            conn.execute("INSERT OR IGNORE INTO user_watchlist(username,title_id,kind,payload,added_at) "
                         "VALUES(?,?,'movie','{}',?)", (username, identity, time.time()))


def enable(authed):
    return authed.put("/api/ready-ahead", json={"enabled": True, "attest_rights": True})


def rows(state):
    with state.db.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM ready_ahead").fetchall()]


def test_off_until_the_account_opts_in_with_the_rights_acknowledgement(authed, ra):
    assert authed.get("/api/ready-ahead").json() == {"enabled": False, "binge": False, "titles": [], "note": ""}  # off
    ra.run()
    assert ra.added == []
    assert authed.put("/api/ready-ahead", json={"enabled": True}).status_code == 422
    assert enable(authed).json()["enabled"] is True
    authed.headers.pop("X-CSRF-Token")
    assert authed.put("/api/ready-ahead", json={"enabled": False}).status_code == 403


def test_fetches_the_best_shared_copy_once(authed, ra):
    enable(authed)
    ra.run()
    ra.run()
    assert ra.added == ["tok-best"]
    assert [(r["title_id"], r["state"], r["info_hash"]) for r in rows(ra.state)] == [("tt0063350", "fetching", HASH)]
    assert authed.get("/api/torrents/submissions").json()[0]["kind"] == "ready-ahead"


def test_poorly_shared_titles_are_not_fetched_ahead():
    found = {"choices": [release("slow", "slow", recommended=True), release("dead", "none")]}
    assert readyahead.best_release(found) is None
    found["choices"][0]["alternates"] = [release("alt", "good")["release"]]
    assert readyahead.best_release(found)["title"] == "alt"


def test_pauses_once_the_opening_has_arrived(authed, ra, fake_qbit, monkeypatch):
    enable(authed)
    ra.run()
    head = {"fraction": 0.01}

    async def stream_option(state, torrent, username, film=True):
        return {"ready": True, "fraction": head["fraction"], "media": {"size": 4 * 1024**3, "id": 1}}

    probed = []

    async def warm_probe(media_id):
        probed.append(media_id)

    monkeypatch.setattr("app.partial.stream_option", stream_option)
    monkeypatch.setattr(ra.svc, "_warm_probe", warm_probe)
    ra.run()
    assert rows(ra.state)[0]["state"] == "fetching"  # 41 MB is not enough yet
    head["fraction"] = 0.06
    ra.run()
    assert rows(ra.state)[0]["state"] == "primed"
    assert probed == [1]  # Play will not wait for the format probe
    assert any(c.endswith(("/stop", "/pause")) for c in fake_qbit.calls)
    assert authed.get("/api/ready-ahead").json()["titles"][0]["state"] == "primed"
    # Play resumes it; from then on it is an ordinary download.
    assert authed.post(f"/api/torrents/{HASH}/resume").status_code == 204
    assert rows(ra.state) == []
    assert fake_qbit.calls[-1] == "/api/v2/torrents/topPrio"  # what is being watched goes first


def test_a_copy_that_never_primes_is_removed_and_not_retried_for_a_day(authed, ra, fake_qbit, monkeypatch):
    enable(authed)
    ra.run()

    async def nothing(*_, **__):
        return None

    monkeypatch.setattr("app.partial.stream_option", nothing)
    with ra.state.db.connect() as conn:
        conn.execute("UPDATE ready_ahead SET created_at=?", (time.time() - readyahead.FETCH_TIMEOUT - 1,))
    ra.run()
    assert rows(ra.state)[0]["state"] == "failed"
    assert any(c.endswith("/delete") for c in fake_qbit.calls)
    ra.run()
    assert ra.added == ["tok-best"]


def test_storage_reserve_and_per_run_budget(authed, ra, monkeypatch):
    enable(authed)
    monkeypatch.setattr(readyahead, "has_free_space", lambda *_: False)
    ra.run()
    assert ra.added == []
    monkeypatch.setattr(readyahead, "has_free_space", lambda *_: True)
    many = [SimpleNamespace(kind="movie", id=f"tt{i:07d}", episodes=[]) for i in range(5)]
    listed(ra.state, *(m.id for m in many))

    async def candidates(username):
        return [(m, None, None) for m in many]

    monkeypatch.setattr(ra.svc, "candidates", candidates)
    ra.run()
    assert len(ra.added) == 1  # one opening in flight at a time, across accounts
    monkeypatch.setattr(readyahead, "FETCHING_MAX", 10)
    ra.run()
    assert len(ra.added) == 1 + readyahead.NEW_PER_RUN


def test_turning_off_or_leaving_my_list_removes_unplayed_openings(authed, ra, fake_qbit):
    enable(authed)
    ra.run()
    assert authed.put("/api/ready-ahead", json={"enabled": False}).json() == {
        "enabled": False, "binge": False, "titles": [], "note": ""}
    assert any(c.endswith("/delete") for c in fake_qbit.calls)
    assert rows(ra.state) == []
    fake_qbit.calls.clear()
    enable(authed)
    ra.run()
    assert authed.delete("/api/entertainment/watchlist/movie/tt0063350").status_code == 204
    assert any(c.endswith("/delete") for c in fake_qbit.calls)
    assert rows(ra.state) == []


def _stream(media_id=1, fraction=0.06):
    async def stream_option(state, torrent, username, film=True):
        return {"ready": True, "fraction": fraction, "media": {"size": 4 * 1024**3, "id": media_id}}
    return stream_option


def _media(state, media_id=1):
    with state.db.connect() as conn:
        conn.execute("INSERT OR IGNORE INTO media(id, root_index, rel_path, title, kind, mime, size, mtime, "
                     "indexed_at) VALUES(?, 0, 'x/Film.mkv', 'Film', 'video', 'video/x-matroska', 1, 0, 0)",
                     (media_id,))


def test_an_opening_someone_started_watching_is_never_paused_or_deleted(authed, ra, fake_qbit, monkeypatch):
    enable(authed)
    ra.run()
    _media(ra.state)
    with ra.state.db.connect() as conn:  # another account pressed Play while it was still fetching
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES('someone', 1, 30, 5400, ?)", (time.time() + 1,))
    monkeypatch.setattr("app.partial.stream_option", _stream())
    fake_qbit.calls.clear()
    ra.state.qbit._read_cache.clear()
    authed.portal.call(ra.svc.run_once, False)
    assert rows(ra.state) == []  # released to the viewer
    assert not any(c.endswith(("/stop", "/pause", "/delete")) for c in fake_qbit.calls)
    # Leaving My List later must not delete what is being watched either.
    ra.state.qbit._read_cache.clear()
    assert authed.delete("/api/entertainment/watchlist/movie/tt0063350").status_code == 204
    assert not any(c.endswith("/delete") for c in fake_qbit.calls)


def test_an_active_stream_also_counts_as_watching(authed, ra, fake_qbit, monkeypatch):
    from app import transcode

    enable(authed)
    ra.run()
    monkeypatch.setitem(transcode._hls, "s9", SimpleNamespace(media_id=1))
    monkeypatch.setattr("app.partial.stream_option", _stream())
    fake_qbit.calls.clear()
    ra.state.qbit._read_cache.clear()
    assert authed.put("/api/ready-ahead", json={"enabled": False}).status_code == 200
    assert not any(c.endswith("/delete") for c in fake_qbit.calls)


def test_tending_without_filling_adds_nothing(authed, ra, monkeypatch):
    enable(authed)
    authed.portal.call(ra.svc.run_once, False)
    assert ra.added == []
    ra.run()
    assert ra.svc._fetching()  # the loop now checks every TEND_INTERVAL until it primes
    assert readyahead.TEND_INTERVAL <= 15


def test_switched_off_during_a_search_is_undone(authed, ra, fake_qbit, monkeypatch):
    enable(authed)
    find = ra.state.releases.find

    async def slow_find(*args, **kwargs):
        ra.svc.set_enabled("admin", False)  # the viewer switched it off meanwhile
        return await find(*args, **kwargs)

    monkeypatch.setattr(ra.state.releases, "find", slow_find)
    ra.run()
    assert ra.added == ["tok-best"]
    assert rows(ra.state) == []
    assert any(c.endswith("/delete") for c in fake_qbit.calls)


def test_primes_on_downloaded_bytes_when_the_file_is_not_indexed_yet(authed, ra, fake_qbit, monkeypatch):
    enable(authed)
    ra.run()

    async def unindexed(*_, **__):
        return None  # the library scan hasn't seen the file yet

    monkeypatch.setattr("app.partial.stream_option", unindexed)
    fake_qbit.torrents[HASH].update(progress=0.5, size=2 * readyahead.PRIME_BYTES)
    ra.run()
    assert rows(ra.state)[0]["state"] == "fetching"  # 1x the opening is not enough without the index
    fake_qbit.torrents[HASH].update(progress=0.8)
    ra.run()
    assert rows(ra.state)[0]["state"] == "primed"


def test_a_finished_opening_stays_linked_to_its_title(authed, ra, fake_qbit):
    enable(authed)
    ra.run()
    fake_qbit.torrents[HASH].update(progress=1.0, state="stoppedUP")
    ra.state.qbit._read_cache.clear()
    authed.portal.call(ra.svc.run_once, False)
    assert rows(ra.state)[0]["state"] == "done"
    assert ra.svc.title_hashes("movie", "tt0063350") == {HASH}
    assert ra.svc.settings("admin")["titles"] == []  # not counted as an opening any more


# ---------------------------------------------------------------- day 26: an opening stays near PRIME_BYTES
# Production, 2026-11-26: an S01E01 (MKV, 4,833,700,000 bytes, out of a season pack) was paused at 3.3 GB after 25 min
# (about 2.3 MB/s), because its index (Tags in the last 1,067 bytes) waited on one slow last piece. These drive the
# real ``run_forever`` on a fake clock that moves only while ready-ahead waits, against a fake swarm.

EPISODE = 4_833_700_000


class Done(Exception):
    pass


class Swarm:
    """A torrent that grows ``speed`` bytes per fake second while it is listed and not paused, and the clock and
    waits ``readyahead`` sees. Sequential: all of it is the head, except ``ends`` (a share of the file at each end,
    qBittorrent's first and last pieces), which arrive side by side first. ``hidden``: fake seconds during which
    qBittorrent's list leaves it out (a qBittorrent restart loading its torrents). ``indexed=False``: the library
    hasn't seen the file (no stream)."""

    def __init__(self, ra, fake_qbit, monkeypatch, speed, *, index_ready=True, horizon=600.0, hidden=0.0,
                 size=EPISODE, ends=0.0, indexed=True):
        self.ra, self.fake_qbit, self.speed, self.size = ra, fake_qbit, speed, size
        self.index_ready, self.horizon, self.ends = index_ready, horizon, ends * size
        self.start = self.now = 1000.0
        self.wall = time.time()
        self.hidden_until = self.start + hidden
        self.stash = None
        self.waits = 0
        swarm = self

        class Clock:
            @staticmethod
            def monotonic():
                return swarm.now

            @staticmethod
            def time():
                return swarm.wall + swarm.now - swarm.start

        class Aio:
            def __getattr__(self, name):
                return getattr(asyncio, name)

            async def sleep(self, seconds):
                swarm.advance(seconds)

            async def wait_for(self, aw, timeout):
                if getattr(aw, "__qualname__", "") != "Event.wait":
                    return await asyncio.wait_for(aw, timeout)  # a release search
                aw.close()
                swarm.advance(timeout)
                raise asyncio.TimeoutError

        async def stream_option(state, torrent, username, *, film=True):
            if not indexed:
                return None
            return {"ready": swarm.index_ready, "fraction": round(swarm.head() / swarm.size, 4),
                    "media": {"size": swarm.size, "id": 1}}

        async def warm_probe(media_id):
            return None

        monkeypatch.setattr(readyahead, "time", Clock)
        monkeypatch.setattr(readyahead, "asyncio", Aio())
        monkeypatch.setattr("app.partial.stream_option", stream_option)
        monkeypatch.setattr(ra.svc, "_warm_probe", warm_probe)

    def got(self):
        t = self.fake_qbit.torrents.get(HASH) or self.stash or {}
        return float(t.get("progress", 0)) * int(t.get("size", 0) or 0)

    def head(self):
        """Downloaded without a gap from the file's start."""
        got = self.got()
        return got / 2 if got <= 2 * self.ends else got - self.ends

    def paused(self):
        t = self.fake_qbit.torrents.get(HASH)
        return t is not None and str(t["state"]).startswith(("paused", "stopped"))

    def advance(self, seconds):
        self.waits += 1
        t = self.fake_qbit.torrents.get(HASH)
        if t is not None:  # listed: a restarting qBittorrent downloads nothing until it has loaded the torrent
            if "size" not in t:  # just added
                t.update(progress=0.0, size=self.size)
            if not self.paused():
                t.update(progress=min(1.0, (self.got() + self.speed * seconds) / self.size), dlspeed=self.speed)
        self.now += seconds
        if self.now < self.hidden_until and t is not None:
            self.stash = self.fake_qbit.torrents.pop(HASH)
        elif self.now >= self.hidden_until and self.stash is not None:
            self.fake_qbit.torrents[HASH], self.stash = self.stash, None
        self.ra.state.qbit._read_cache.clear()  # each look sees the swarm as it is now
        deleted = t is not None and HASH not in self.fake_qbit.torrents and self.stash is None
        if self.paused() or deleted or self.now - self.start > self.horizon:
            raise Done

    def run(self, svc=None):
        self.ra.state.qbit._read_cache.clear()
        with pytest.raises(Done):
            self.ra.portal.call((svc or self.ra.svc).run_forever)


def test_a_fast_swarm_stops_near_the_opening(authed, ra, fake_qbit, monkeypatch):
    enable(authed)
    swarm = Swarm(ra, fake_qbit, monkeypatch, speed=60e6)  # ~480 Mbit/s
    swarm.run()
    assert rows(ra.state)[0]["state"] == "primed"
    # Checked every 10 s, it stopped at 600 MB (3x the opening); paced by its speed, within a second of it.
    assert readyahead.PRIME_BYTES <= swarm.got() <= readyahead.PRIME_BYTES + swarm.speed * readyahead.MIN_TEND


def test_an_index_that_waits_on_a_slow_piece_still_stops_at_the_cap(authed, ra, fake_qbit, monkeypatch):
    enable(authed)
    # Production's day-26 case: 2.3 MB/s, the MKV's last bytes not in. It ran to the 30-minute timeout, which
    # deleted the ~4 GB fetched (2026-11-25), or until the last piece came (3.3 GB, 2026-11-26).
    swarm = Swarm(ra, fake_qbit, monkeypatch, speed=2.3e6, index_ready=False, horizon=2400.0)
    swarm.run()
    assert [r["state"] for r in rows(ra.state)] == ["primed"]
    assert HASH in fake_qbit.torrents  # paused, never deleted
    assert readyahead.PRIME_CAP <= swarm.got() <= readyahead.PRIME_CAP + swarm.speed * readyahead.TEND_INTERVAL


def test_a_slow_piece_in_the_start_still_stops_at_the_total_ceiling(authed, ra, fake_qbit, monkeypatch):
    enable(authed)
    # Review: one slow piece at 100 MiB held the gap-free start there while sequential fetching ran on; the head-only
    # cap never tripped (11.4 GB of a 20 GB film in 600 s). All bytes in now have a ceiling in every branch.
    size = 20 * 10**9
    swarm = Swarm(ra, fake_qbit, monkeypatch, speed=20e6, index_ready=False, size=size, horizon=1200.0)
    swarm.head = lambda: 100 * 1024 * 1024
    swarm.run()
    assert [r["state"] for r in rows(ra.state)] == ["primed"]
    ceiling = readyahead.PRIME_CAP + readyahead.END_SHARE * size
    assert ceiling <= swarm.got() <= ceiling + swarm.speed * readyahead.TEND_INTERVAL


def test_an_app_restart_mid_prime_still_stops(authed, ra, fake_qbit, monkeypatch):
    enable(authed)
    ra.run()  # the earlier app run added it
    assert rows(ra.state)[0]["state"] == "fetching"
    swarm = Swarm(ra, fake_qbit, monkeypatch, speed=60e6)
    fake_qbit.torrents[HASH].update(progress=100e6 / EPISODE, size=EPISODE)  # 100 MB in when the app went down
    restarted = readyahead.ReadyAhead(ra.state)  # a new process: nothing in memory
    monkeypatch.setattr(restarted, "candidates", ra.svc.candidates)
    monkeypatch.setattr(restarted, "_have", ra.svc._have)
    monkeypatch.setattr(restarted, "_warm_probe", ra.svc._warm_probe)
    swarm.run(restarted)
    assert rows(ra.state)[0]["state"] == "primed"
    # Waiting the 30 s start-up first, it stopped at 1.9 GB.
    assert swarm.got() <= readyahead.PRIME_BYTES + swarm.speed * readyahead.MIN_TEND


def test_a_qbittorrent_restart_mid_prime_still_stops(authed, ra, fake_qbit, monkeypatch):
    enable(authed)
    ra.run()
    with ra.state.db.connect() as conn:  # added a while ago, out of the just-added grace
        conn.execute("UPDATE ready_ahead SET created_at=created_at-600")

    async def have(*_):
        return True  # the availability answer lists the download: never added again

    monkeypatch.setattr(ra.svc, "_have", have)
    # qBittorrent restarting: its list leaves the torrent out for 40 s, then it is back and downloading.
    swarm = Swarm(ra, fake_qbit, monkeypatch, speed=20e6, hidden=40.0)
    fake_qbit.torrents[HASH].update(progress=50e6 / EPISODE, size=EPISODE)
    swarm.run()
    # Dropped at the first look without it, the opening downloaded in full with nothing left to pause it.
    assert [r["state"] for r in rows(ra.state)] == ["primed"]
    assert swarm.got() <= readyahead.PRIME_CAP


def test_play_after_an_opening_primed_by_size_downloads_the_rest(authed, ra, fake_qbit, monkeypatch):
    enable(authed)
    swarm = Swarm(ra, fake_qbit, monkeypatch, speed=2.3e6, index_ready=False, horizon=2400.0)
    swarm.run()
    assert rows(ra.state)[0]["state"] == "primed"
    primed = swarm.got()
    assert authed.post(f"/api/torrents/{HASH}/resume").status_code == 204  # Get & play
    assert rows(ra.state) == []  # an ordinary download from now on

    async def have(*_):
        return True  # it is downloading: never fetched ahead again

    monkeypatch.setattr(ra.svc, "_have", have)
    fake_qbit.calls.clear()
    swarm.horizon, swarm.start = 1200.0, swarm.now
    swarm.run()
    assert not swarm.paused()
    assert not any(c.endswith(("/stop", "/pause", "/delete")) for c in fake_qbit.calls)
    assert swarm.got() >= primed + 0.9 * swarm.speed * 1200


# Merge-desk review (day 26): qBittorrent fetches about 1% at each end of a file first, out of order, so on a large
# film 300 MiB in can hold half that of its start. The pause must wait for a playable start.
@pytest.mark.parametrize("index_ready, indexed", [(True, True), (False, True), (False, False)],
                         ids=["index-in", "index-late", "not-in-library"])
def test_a_large_film_pauses_only_once_its_start_is_in(authed, ra, fake_qbit, monkeypatch, index_ready, indexed):
    enable(authed)
    swarm = Swarm(ra, fake_qbit, monkeypatch, speed=20e6, index_ready=index_ready, indexed=indexed,
                  size=20 * 10**9, ends=0.01)
    swarm.run()
    assert rows(ra.state)[0]["state"] == "primed"
    assert swarm.head() >= readyahead.PRIME_BYTES  # counting every byte, it paused with 157 MB of the start
    limit = readyahead.PRIME_CAP + readyahead.END_SHARE * swarm.size + swarm.speed * readyahead.TEND_INTERVAL
    assert swarm.got() <= limit


def test_play_claiming_an_opening_while_it_is_paused_keeps_it_downloading(authed, ra, fake_qbit, monkeypatch):
    enable(authed)
    ra.run()

    async def stream_option(state, torrent, username, *, film=True):
        # Get & play's /resume lands during this check: qBittorrent resumed, then ``played`` drops the row.
        fake_qbit.torrents[HASH]["state"] = "downloading"
        ra.svc.played(HASH, "admin")
        return {"ready": True, "fraction": 0.06, "media": {"size": 4 * 1024**3, "id": 1}}

    monkeypatch.setattr("app.partial.stream_option", stream_option)
    ra.state.qbit._read_cache.clear()
    authed.portal.call(ra.svc.run_once, False)
    assert rows(ra.state) == []
    assert fake_qbit.torrents[HASH]["state"] == "downloading"  # was left paused under the viewer


def test_qbittorrent_down_is_logged_once_and_checked_every_ten_seconds(authed, ra, fake_qbit, monkeypatch, caplog):
    import httpx

    enable(authed)
    ra.run()  # fetching: checked every second
    swarm = Swarm(ra, fake_qbit, monkeypatch, speed=20e6, horizon=60.0)
    fake_qbit.fail_with = httpx.ConnectError("qBittorrent restarting")
    caplog.set_level(logging.INFO, logger="clearstream.readyahead")
    swarm.run()
    failed = [r for r in caplog.records if r.getMessage() == "ready-ahead run failed"]
    assert len(failed) == 1  # was a traceback every second
    assert swarm.waits <= 60 / readyahead.TEND_INTERVAL + 2  # one look per wait


def test_missing_marks_of_rows_gone_since_are_forgotten(authed, ra):
    enable(authed)
    ra.run()
    ra.svc._missing["cd" * 20] = 0.0  # a row Play or a switch-off deleted while qBittorrent left it out
    ra.run()
    assert "cd" * 20 not in ra.svc._missing
