"""#204 (docs/STREAMING.md "Day 47: the place through an engine restart"): the proof run of Dec 26 on the live image.
The download engine left under a playing copy that was still downloading; hls.js emptied the element (0:00) and the
page saved 0:00 over the film's place. The NAS kept it (204) and the saved point stayed 0:00 for ~94 s. Open pages
from before the player fix, and the Roku and Android apps, send no flag, so the server tells a fall from a choice by
who saved the place: the same sign-in falling to the opening moments after a save on the Continue watching line keeps
the place, until the play from there runs START_OVER_RUN on (a start over, as Day 30). Everything else is as before."""

from __future__ import annotations

from typing import Any

from app.routers.playback import START_OVER_RUN
from tests.conftest import login
from tests.helpers import screen
from tests.test_d30_resume_place import FILM, _film, _save

PLACE = 2400.0


def _at(client: Any, media_id: int) -> float:
    return float(client.get(f"/api/playback/{media_id}").json()["position"])


def _watching(authed: Any, before: float = 0.0) -> int:
    """A film playing to 40:00, its last save 3 s (and ``before``) ago."""
    media_id = _film(authed)
    for position, ago in ((PLACE - 10, 13), (PLACE - 5, 8), (PLACE, 3)):  # a playing screen's saves every 5 s
        _save(authed, media_id, position, ago=ago + before)
    return media_id


def test_a_fall_to_the_opening_in_the_same_viewing_keeps_the_place(authed):
    """Fails before: 0:00, 3 s after the 40:00 save from the same page, replaced it (the proof's PUT, 204)."""
    media_id = _watching(authed)
    _save(authed, media_id, 0.0)
    assert _at(authed, media_id) == PLACE


def test_an_old_page_playing_on_from_the_fall_keeps_the_place_until_a_start_over(authed):
    """An open page from before the player fix plays on from 0:00 after the fall: 0:05, 0:10 ... keep 40:00 (before:
    0:05 replaced it, a seek back in the same viewing); once it has played START_OVER_RUN on, it is a start over."""
    end = START_OVER_RUN + 5
    media_id = _watching(authed, before=end)
    position = 0.0
    while position < START_OVER_RUN:
        _save(authed, media_id, position, ago=end - position)
        assert _at(authed, media_id) == PLACE, position
        position += 5.0
    _save(authed, media_id, end)
    assert _at(authed, media_id) == end  # never stuck: playing on from the opening is a start over, as Day 30


def test_moving_on_from_the_fall_ends_it(authed):
    """After the fall, a seek to 30:00 is the person's (written, as before), and a later 0:00 counts again."""
    media_id = _watching(authed)
    _save(authed, media_id, 0.0, ago=2)
    _save(authed, media_id, 1800.0, ago=1)
    assert _at(authed, media_id) == 1800.0
    _save(authed, media_id, 0.0)  # a fall again, moments after 30:00 from this page
    assert _at(authed, media_id) == 1800.0


def test_a_seek_back_in_the_same_viewing_above_the_opening_is_written(authed):
    """Day 30's guard: 0:30 moments after 40:00 is a seek back, the new point, as before (not under NEAR_START)."""
    media_id = _watching(authed)
    _save(authed, media_id, 30.0)
    assert _at(authed, media_id) == 30.0


def test_another_sign_in_starting_afresh_is_as_before(authed):
    """Two devices: the TV at 40:00 and a phone started fresh on the same title. The phone's 0:00 is another sign-in,
    so the Day 30 rules alone decide (a point saved moments ago: its save is written, as today)."""
    media_id = _watching(authed)
    phone = screen(authed)
    login(phone)
    _save(phone, media_id, 0.0)
    assert _at(authed, media_id) == 0.0


def test_an_old_place_and_a_short_play_are_day_30(authed):
    """A point saved 15 min ago: a short play from 0:00 keeps it (Day 30), from this sign-in or any."""
    media_id = _film(authed)
    _save(authed, media_id, PLACE, ago=900)
    _save(authed, media_id, 0.0)
    assert _at(authed, media_id) == PLACE


def test_the_next_episode_and_another_file_are_their_own(authed):
    """The next episode's first save (another file, nothing saved there) is written; the first file keeps its place."""
    media_id = _watching(authed)
    authed.app.state.cs.indexer.scan()
    others = [i["id"] for i in authed.get("/api/media").json()["items"] if i["kind"] == "video" and i["id"] != media_id]
    if not others:
        _save(authed, media_id, FILM)  # a single-file library: finishing it is still written
        assert _at(authed, media_id) == FILM
        return
    _save(authed, others[0], 0.0)
    assert _at(authed, others[0]) == 0.0
    assert _at(authed, media_id) == PLACE


def test_b_another_account_s_saves_never_touch_a_s_fall(authed):
    """Privacy (state._session_points, state._falls, member scope): the administrator falls to 0:00 at 40:00; a member
    on the same film starts afresh and then moves to 30:00. The member's points are written for the member, and they
    neither end the administrator's fall nor count as its last point (keyed without the account, 30:00 would end it)."""
    from tests.test_accounts import create, member

    media_id = _watching(authed)
    create(authed)
    rowan = member(authed)
    _save(authed, media_id, 0.0, ago=3)  # the administrator's fall: kept
    _save(rowan, media_id, 0.0, ago=2)  # the member's own first save: written for the member
    assert _at(rowan, media_id) == 0.0
    _save(rowan, media_id, 1800.0, ago=1)
    assert _at(rowan, media_id) == 1800.0
    _save(authed, media_id, 5.0)  # the administrator's page plays on from the fall
    assert _at(authed, media_id) == PLACE
