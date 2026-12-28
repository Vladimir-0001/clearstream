"""Next-ready PR 2 (lead 12-24, before next-ready goes live): one episode, one start; one unfinished next episode each.

1. Smart Auto-get's nightly grab and ready-ahead's next episode each check "here or downloading?", search for up to
   two minutes, then add. Overlapping, both started the same episode from two copies. ``app/episode_claims`` makes
   the second one wait.
2. Hopping between shows started one whole next episode per show and could fill the drive: at most one unfinished
   next episode per person, and a started one is never deleted to make room.

A fake qBittorrent; nothing is downloaded.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import episode_claims, readyahead
from tests.test_d38_binge_ahead import SHOW, _states, ba, binge  # noqa: F401 - shared fixtures
from tests.test_smartget import SHOW as SMART_SHOW
from tests.test_smartget import agree, aired, catalog, sg, titles, watched  # noqa: F401 - shared fixtures

OTHER = "tt0000002"  # another show the account was watching


# ---------------------------------------------------------------- the claims
def test_a_claim_held_by_one_side_refuses_the_other_until_released() -> None:
    state = SimpleNamespace()
    assert episode_claims.claim(state, "smart", SHOW, 1, [3, 4])
    assert not episode_claims.claim(state, "ready-ahead", SHOW, 1, [4]), "smart is searching for it"
    assert episode_claims.claim(state, "ready-ahead", SHOW, 1, [5]), "other episodes are free"
    assert episode_claims.claim(state, "smart", SHOW, 1, [3]), "a side's own claim is renewed"
    episode_claims.release(state, "smart", SHOW, 1, [3, 4], added=False)
    assert episode_claims.claim(state, "ready-ahead", SHOW, 1, [4]), "nothing added: free at once"


def test_an_add_holds_the_episode_a_minute_and_is_remembered_for_an_earlier_look(monkeypatch) -> None:
    state, now = SimpleNamespace(), [1000.0]
    monkeypatch.setattr(episode_claims.time, "time", lambda: now[0])
    looked = now[0]  # smart reads the show
    now[0] += 30
    assert episode_claims.claim(state, "ready-ahead", SHOW, 1, [3])
    episode_claims.release(state, "ready-ahead", SHOW, 1, [3], added=True)
    now[0] += 30
    assert not episode_claims.claim(state, "smart", SHOW, 1, [3]), "inside HOLD: qBittorrent may not show it yet"
    now[0] += episode_claims.HOLD
    assert not episode_claims.claim(state, "smart", SHOW, 1, [3], since=looked), "added after smart's look"
    assert episode_claims.claim(state, "smart", SHOW, 1, [3], since=now[0]), "a fresh look sees the download"


# ---------------------------------------------------------------- ready-ahead side
def test_ready_ahead_does_not_start_an_episode_smart_is_searching_for(authed, ba) -> None:  # noqa: F811
    binge(authed)
    assert episode_claims.claim(ba.state, "smart", SHOW, 1, [3])
    ba.run()
    assert _states(ba.state) == {}, "smart's grab of it is in flight: no second copy"
    episode_claims.release(ba.state, "smart", SHOW, 1, [3], added=False)  # smart found no copy
    ba.run()
    assert _states(ba.state) == {SHOW: "whole"}


def test_smart_cannot_start_an_episode_ready_ahead_is_searching_for(authed, ba, monkeypatch) -> None:  # noqa: F811
    binge(authed)
    seen: list[bool] = []
    find = ba.state.releases.find

    async def searching(title, season, episode, **kw):
        seen.append(episode_claims.claim(ba.state, "smart", SHOW, season, [episode]))
        return await find(title, season, episode, **kw)

    monkeypatch.setattr(ba.state.releases, "find", searching)
    ba.run()
    assert seen == [False], "smart is refused while ready-ahead searches"
    assert _states(ba.state) == {SHOW: "whole"}
    assert not episode_claims.claim(ba.state, "smart", SHOW, 1, [3]), "and for a minute after ready-ahead's add"


# ---------------------------------------------------------------- smart side
def test_smart_does_not_grab_an_episode_ready_ahead_added_during_its_pass(sg, fake_qbit) -> None:  # noqa: F811
    """Smart reads the show once, then searches E4 and E5 in turn. While it searches E4, ready-ahead starts E5 (the
    episode its viewer is about to reach). Before: smart's old look still said E5 was missing, so it grabbed a
    second copy."""
    catalog(sg)
    watched(sg, "admin", aired(1)[:3])
    agree(sg)

    def ready_ahead_adds_e5() -> None:
        sg.on_find = None
        assert episode_claims.claim(sg.state, "ready-ahead", SMART_SHOW, 1, [5])
        fake_qbit.torrents["ab" * 20] = {"hash": "ab" * 20, "name": "Breaking.Bad.S01E05.720p.HDTV", "progress": 0.01,
                                         "state": "downloading", "content_path": "/downloads/y"}
        episode_claims.release(sg.state, "ready-ahead", SMART_SHOW, 1, [5], added=True)

    sg.on_find = ready_ahead_adds_e5
    sg.run()
    assert titles(sg) == ["Breaking.Bad.S01E04.1080p.WEB-DL-GRP"], "E5 is ready-ahead's: started once"
    sg.state._episode_claims.clear()  # a restart: the next look sees E5 downloading
    sg.run()
    assert titles(sg) == ["Breaking.Bad.S01E04.1080p.WEB-DL-GRP"]


# ---------------------------------------------------------------- one unfinished next episode each
def _other_show_whole(ba, state: str = "whole") -> None:  # noqa: F811
    digest = "cd" * 20
    ba.qbit.torrents[digest] = {"hash": digest, "name": "x", "progress": 0.4, "state": "downloading",
                                "size": 1_000_000_000, "amount_left": 600_000_000}
    ba.svc._upsert("admin", "series", OTHER, 2, 5, digest, state)


def test_a_second_shows_next_episode_waits_for_the_first(authed, ba) -> None:  # noqa: F811
    binge(authed)
    _other_show_whole(ba)
    ba.run()
    assert _states(ba.state) == {OTHER: "whole"}, "one unfinished next episode: the other show's, kept, not deleted"
    with ba.state.db.connect() as conn:
        conn.execute("UPDATE ready_ahead SET state='done' WHERE title_id=?", (OTHER,))
    ba.run()
    assert _states(ba.state)[SHOW] == "whole", "once it is done, this show's next episode comes"


def test_a_yielding_next_episode_counts_as_unfinished(authed, ba) -> None:  # noqa: F811
    binge(authed)
    _other_show_whole(ba, "yielded")
    ba.run()
    assert SHOW not in _states(ba.state)


def test_one_unfinished_is_per_person(authed, ba) -> None:  # noqa: F811
    binge(authed)
    _other_show_whole(ba)
    with ba.state.db.connect() as conn:
        conn.execute("UPDATE ready_ahead SET username='someone-else'")
    ba.run()
    assert _states(ba.state)[SHOW] == "whole", "another account's next episode is not this account's"


def _stall(ba, digest: str = "cd" * 20) -> None:  # noqa: F811
    got, _ = ba.svc._whole_grew[digest]
    ba.svc._whole_grew[digest] = (got, readyahead.time.monotonic() - readyahead.STUCK_AFTER - 1)  # no byte since


def test_a_stuck_next_episode_stops_blocking_the_persons_other_shows_and_is_kept(authed, ba) -> None:  # noqa: F811
    """No peers or a qBittorrent error: no byte in for STUCK_AFTER. It stops counting toward the one-per-person
    limit, so this show's next episode comes; the stuck one is not deleted (row and download both stay)."""
    binge(authed)
    _other_show_whole(ba)
    ba.run()
    assert SHOW not in _states(ba.state)
    _stall(ba)
    ba.run()
    assert _states(ba.state) == {OTHER: "whole", SHOW: "whole"}
    assert "cd" * 20 in ba.qbit.torrents, "the stuck one is kept"


def test_a_next_episode_still_gaining_bytes_keeps_counting(authed, ba) -> None:  # noqa: F811
    binge(authed)
    _other_show_whole(ba)
    ba.run()
    _stall(ba)
    ba.qbit.torrents["cd" * 20]["progress"] = 0.5  # a byte came in after all
    ba.run()
    assert SHOW not in _states(ba.state), "it moved: still the person's one unfinished next episode"


@pytest.mark.parametrize("qstate", ["queuedDL", "pausedDL", "stoppedDL"])
def test_a_next_episode_waiting_in_qbittorrent_is_not_stuck(authed, ba, qstate) -> None:  # noqa: F811
    """Desk R1 S1: qBittorrent's queue or a pause holds it. Not a dead swarm: the clock starts again, it counts."""
    binge(authed)
    _other_show_whole(ba)
    ba.run()
    _stall(ba)
    ba.qbit.torrents["cd" * 20]["state"] = qstate
    ba.run()
    assert SHOW not in _states(ba.state), "queued or paused: still the person's one unfinished next episode"


def test_a_recheck_that_lowers_progress_starts_the_clock_again(authed, ba) -> None:  # noqa: F811
    """Desk R1 S2: a recheck finds less than before. The old stamp must not make it stuck at once."""
    binge(authed)
    _other_show_whole(ba)
    ba.run()
    _stall(ba)
    ba.qbit.torrents["cd" * 20]["progress"] = 0.2
    ba.run()
    assert SHOW not in _states(ba.state)


def test_a_cut_to_its_opening_drops_the_clock_so_a_whole_state_again_starts_fresh(authed, ba) -> None:  # noqa: F811
    """Desk R1 S2: cut to ``fetching``, later whole again: a fresh clock, not the stamp from before the cut."""
    binge(authed)
    _other_show_whole(ba)
    ba.run()
    _stall(ba)
    with ba.state.db.connect() as conn:
        conn.execute("UPDATE ready_ahead SET state='fetching' WHERE title_id=?", (OTHER,))
    ba.run()
    assert "cd" * 20 not in ba.svc._whole_grew, "an opening has no whole-episode clock"


def test_a_next_episode_without_room_stops_counting(authed, ba, monkeypatch) -> None:  # noqa: F811
    """Drive full: it is cut to its opening (``fetching``, not whole), kept, and no longer blocks."""
    binge(authed)
    _other_show_whole(ba)
    monkeypatch.setattr(readyahead, "has_free_space", lambda _dir, need: need < 500_000_000)
    before = set(ba.qbit.torrents)
    ba.run()
    assert _states(ba.state)[OTHER] == "fetching"
    assert SHOW not in _states(ba.state), "no room for this show's next episode either: ready-ahead skips it"
    assert before <= set(ba.qbit.torrents), "nothing deleted to make room: the torrent list only grows"
    assert "cd" * 20 in ba.qbit.torrents


def test_the_off_switch_keeps_the_claims_module_unimported_by_readyaheads_graph() -> None:
    assert readyahead.episode_claims is episode_claims
    assert not [n for n in vars(episode_claims) if n in ("smartget", "readyahead", "follow")]


@pytest.fixture(autouse=True)
def _fresh_claims(authed):
    authed.app.state.cs.__dict__.pop("_episode_claims", None)
    yield
