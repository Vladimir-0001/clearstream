"""Next-ready (docs/EPISODES.md "The next episode is ready"; bugfinder #7, the owner's ask of 12-10).

The whole next episode should be on the server about ten minutes before the end. Production 12-10: every wall between
episodes came from one Get & play season pack cut down to the pressed episode. Binge-ahead began at halfway, which
left ~11 minutes of a 22-minute episode, while the pack fetched one episode in 12-17 minutes; and the account had
said yes to smart Auto-get, not to binge-ahead's own card, so binge-ahead never ran for it at all.

Now (``settings.next_ready``) binge-ahead starts BINGE_FROM (3 minutes) into the episode, and an account's smart
Auto-get yes for a show is binge-ahead's consent for that show's next episode, under every smart Auto-get rule.
A fake qBittorrent; nothing is downloaded.
"""

from __future__ import annotations

import time

import pytest

from app import readyahead, smartget, watch
from tests.test_d38_binge_ahead import SHOW, _states, ba, binge, matched  # noqa: F401 - shared fixtures
from tests.test_d38_binge_ahead import _save as _save_episode
from tests.test_downloads_packs import AddingQbit, _wait_for
from tests.test_local_index import net  # noqa: F401 - the local-index fixture
from tests.test_readyahead import release
from tests.test_watch_pack_episode import AVAILABILITY, _fresh, _get_and_play, show  # noqa: F401 - the show fixture


def smart_yes(client, on: bool = True):
    """The account's yes to "Auto-get the shows you watch?" (with the rights acknowledgement it needs)."""
    return client.put("/api/smart-get", json={"on": on, "attest_rights": on})


@pytest.fixture
def next_ready_off(authed, monkeypatch):
    monkeypatch.setattr(authed.app.state.cs.settings, "next_ready", False)


# ---------------------------------------------------------------- whose yes
def test_a_smart_auto_get_yes_fetches_the_next_episode_whole(authed, ba) -> None:  # noqa: F811
    assert smart_yes(authed).status_code == 200
    ba.run()
    assert _states(ba.state) == {SHOW: "whole"}, "the next episode whole, on the account's smart Auto-get yes"


def test_no_yes_fetches_nothing(authed, ba) -> None:  # noqa: F811
    ba.run()
    assert _states(ba.state) == {}


def test_a_smart_no_for_the_show_fetches_nothing(authed, ba) -> None:  # noqa: F811
    assert smart_yes(authed).status_code == 200
    smartget.service(ba.state).choose("admin", SHOW, False)  # the show's own switch off
    ba.run()
    assert _states(ba.state) == {}


def test_the_household_smart_switch_off_fetches_nothing(authed, ba) -> None:  # noqa: F811
    assert smart_yes(authed).status_code == 200
    smartget.service(ba.state).set_config(False, 6)
    ba.run()
    assert _states(ba.state) == {}


def test_a_smart_tick_for_another_show_is_no_yes_for_this_one(authed, ba) -> None:  # noqa: F811
    smartget.service(ba.state).choose("admin", "tt0000001", True)
    ba.run()
    assert _states(ba.state) == {}


def test_turning_smart_auto_get_off_clears_the_whole_episode(authed, ba) -> None:  # noqa: F811
    assert smart_yes(authed).status_code == 200
    ba.run()
    assert _states(ba.state) == {SHOW: "whole"}
    assert smart_yes(authed, False).status_code == 200
    ba.run()
    assert _states(ba.state) == {}, "losing the yes drops it, as binge-ahead's own switch does"


def test_off_switch_a_smart_yes_alone_fetches_nothing(authed, ba, next_ready_off) -> None:  # noqa: F811
    assert smart_yes(authed).status_code == 200
    ba.run()
    assert _states(ba.state) == {}, "CLEARSTREAM_NEXT_READY=false: binge-ahead's own yes only"


def test_off_switch_binge_ahead_own_yes_still_works(authed, ba, next_ready_off) -> None:  # noqa: F811
    assert binge(authed).status_code == 200
    ba.run()
    assert _states(ba.state) == {SHOW: "whole"}


@pytest.mark.parametrize(("own_yes", "expected"), [(False, {SHOW: "failed"}), (True, {SHOW: "whole"})])
def test_a_smart_only_yes_keeps_smarts_size_cap(authed, ba, monkeypatch, own_yes, expected) -> None:  # noqa: F811
    """Desk #911 r1: on a Smart-only yes the next episode keeps Smart's cap an episode (6 GiB unless the account set
    one); binge-ahead's own yes has no such cap, as before."""
    async def find(title, season, episode, **_):
        return {"choices": [release(title.id, "fast", recommended=True, size_bytes=smartget.DEFAULT_MAX_BYTES + 1)]}

    monkeypatch.setattr(ba.state.releases, "find", find)
    assert (binge(authed) if own_yes else smart_yes(authed)).status_code == 200
    ba.run()
    assert _states(ba.state) == expected


# ---------------------------------------------------------------- when
@pytest.mark.parametrize(("position", "on", "expected"), [
    (120.0, True, None),  # two minutes in: maybe only sampling it
    (200.0, True, (SHOW, 1, 3)),  # BINGE_FROM (180 s) in: watching it
    (200.0, False, None),  # off switch: halfway, as before
    (1800.0, False, (SHOW, 1, 3)),
])
def test_the_binge_target_starts_three_minutes_in(authed, matched, monkeypatch, position, on, expected) -> None:  # noqa: F811
    state = authed.app.state.cs
    monkeypatch.setattr(state.settings, "next_ready", on)
    monkeypatch.setattr(state.entertainment, "detail", matched.detail)
    _save_episode(state, position=position, duration=1320.0, age=30.0)
    assert authed.portal.call(readyahead.service(state).binge_target, "admin") == expected


def test_progress_pokes_three_minutes_in_and_again_at_halfway(authed) -> None:
    svc = readyahead.service(authed.app.state.cs)
    svc._progress_poked.clear()
    pokes: list[int] = []
    svc.poke = lambda: pokes.append(1)  # type: ignore[method-assign]
    svc.progress("admin", 7, 100.0, 1320.0)
    assert not pokes
    svc.progress("admin", 7, 200.0, 1320.0)
    svc.progress("admin", 7, 230.0, 1320.0)
    assert len(pokes) == 1, "once at BINGE_FROM"
    svc.progress("admin", 7, 700.0, 1320.0)
    assert len(pokes) == 2, "the halfway poke still comes"


# ---------------------------------------------------------------- 12-10: one Get & play season pack
@pytest.fixture
def fake_qbit() -> AddingQbit:
    return AddingQbit()


def test_a_pack_cut_down_to_the_pressed_episode_fetches_the_next_before_the_end(show, fake_qbit,  # noqa: F811
                                                                                 monkeypatch) -> None:
    """Production 12-10: Get & play on one episode of a season pack wants only that file. Three minutes into that
    22-minute episode, with the account's smart Auto-get yes, the next episode's file is wanted too: it has ~19
    minutes to arrive instead of ~11 (halfway) or none (no binge-ahead yes)."""
    client = show.client
    state = client.app.state.cs
    _release, digest = _get_and_play(client, fake_qbit, episode=2)
    _fresh(client)
    client.get(AVAILABILITY, params={"hashes": digest})
    assert fake_qbit.priorities == [(digest, [0, 2, 3], 0)], "only the pressed episode wanted"
    fake_qbit.files[digest][1]["progress"] = 1.0
    with state.db.connect() as conn:
        mid = conn.execute(
            "INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) VALUES(0, ?, 'x', "
            "'video', 'video/x-matroska', 1, 0, 0)", ("Crown.of.Embers.S02/Crown.of.Embers.S02E02.mkv",)).lastrowid
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) VALUES(?,?,?,?,?)",
                     ("admin", mid, 200.0, 1320.0, time.time() - 20))

    async def describe(state_, row, cached=None):
        return {"kind": "series", "title_id": "tt8100006"}

    monkeypatch.setattr("app.display.describe", describe)
    monkeypatch.setattr(watch, "_local_match", lambda rel_path, target: type("M", (), {"seasons": [2],
                                                                                       "episodes": [2]})())
    monkeypatch.setattr(readyahead, "has_free_space", lambda *_: True)
    state._play_waits = {}
    assert smart_yes(client).status_code == 200
    _fresh(client)
    client.portal.call(readyahead.service(state).run_once)
    _wait_for(lambda: len(fake_qbit.priorities) > 1)
    assert fake_qbit.priorities[-1] == (digest, [2], 1), "episode 3's file is wanted while episode 2 plays"
    assert _states(state) == {"tt8100006": "done"}, "a join is the person's own download: recorded, never tended"
