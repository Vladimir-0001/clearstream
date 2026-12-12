"""Day 30 (docs/STREAMING.md "Day 30: a short play keeps the place"): the UX pass on the beta (c4c0a28) pressed a film
on Continue watching ("142 min left" of 145), the player started at 0:00, and 10 s later the ~3.75 min point was
9.8 s and the film was gone from the row. A short play never replaces a point on the Continue watching line further
on; and the Home hero never offers "Play" for a title Continue watching offers as "Resume"."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest

from app.routers import entertainment, playback
from app.routers.playback import CONTINUE_AFTER, ContinueItem

FILM = 8709.3  # the beta's film: 2 h 25 min


def _film(authed: Any) -> int:
    authed.app.state.cs.indexer.scan()
    return next(i for i in authed.get("/api/media").json()["items"] if i["kind"] == "video")["id"]


def _save(authed: Any, media_id: int, position: float, duration: float = FILM, ago: float = 0.0) -> None:
    """A save seen ``ago`` seconds before now, in the server's clock (as the player stamps ``observed_at``)."""
    now = authed.get(f"/api/playback/{media_id}").json()["server_time"]
    body = {"position": position, "duration": duration, "observed_at": now - ago}
    assert authed.put(f"/api/playback/{media_id}", json=body).status_code == 204


def _listed(authed: Any, media_id: int) -> bool:
    return any(r["media"]["id"] == media_id for r in authed.get("/api/playback").json())


def test_a_short_play_keeps_the_place_and_the_title_stays_on_continue_watching(authed):
    """Fails before: the 10 s play from 0:00, 15 min after the 3:45 point was saved, replaced it (9.8 s) and the film
    left the row (the beta: saved 20:21:12, the short play 20:36:29-20:37:06 UTC)."""
    media_id = _film(authed)
    _save(authed, media_id, 225.0, ago=900)
    assert _listed(authed, media_id)
    for position, ago in ((0.2, 10), (4.5, 5), (9.8, 0)):  # the player's saves while it plays from 0:00, every 5 s
        _save(authed, media_id, position, ago=ago)
    assert authed.get(f"/api/playback/{media_id}").json()["position"] == 225.0  # Resume opens here, not at 0:00
    assert _listed(authed, media_id)


def _plays_from(authed: Any, media_id: int, start: float, end: float, ended_ago: float = 0.0) -> None:
    """The player's saves every 5 s while it plays from ``start`` to ``end``, ending ``ended_ago`` s before now
    (stamped as it saw them)."""
    position = start
    while position <= end:
        _save(authed, media_id, position, ago=end - position + ended_ago)
        position += 5.0


def test_a_start_over_from_the_title_page_hands_off_within_30_s(authed):
    """Round 2 (the review's scenario; fails on round 1): a 2-day-old point at 40:00, the title page's Start over on
    the phone (it plays from 0:00 without saving first), watched to 1:30, then the TV: it resumes at 1:30, and no
    pick-up card offers 40:00. Round 1 refused every save under the 120 s line for two minutes."""
    media_id = _film(authed)
    _save(authed, media_id, 2400.0, ago=2 * 86400)
    _plays_from(authed, media_id, 0.0, 90.0)
    assert authed.get(f"/api/playback/{media_id}").json()["position"] == 90.0
    assert not _listed(authed, media_id)  # 1:30 is under the line: no card says 40:00 any more


def test_guard_an_accidental_10_s_play_still_keeps_the_old_place(authed):
    media_id = _film(authed)
    _save(authed, media_id, 2400.0, ago=2 * 86400)
    _plays_from(authed, media_id, 0.0, 10.0)
    assert authed.get(f"/api/playback/{media_id}").json()["position"] == 2400.0
    assert _listed(authed, media_id)


def test_guard_a_jump_starts_a_new_run(authed):
    """Guard: saves that don't play on from each other (0:05, then 0:50 at once) are two runs, neither 30 s long."""
    media_id = _film(authed)
    _save(authed, media_id, 2400.0, ago=2 * 86400)
    _save(authed, media_id, 5.0, ago=5)
    _save(authed, media_id, 50.0)
    assert authed.get(f"/api/playback/{media_id}").json()["position"] == 2400.0


def test_b_another_account_s_short_run_never_counts_toward_a_s_start_over(authed):
    """Privacy (state._short_runs, member scope): the administrator's 20 s run and then a member's 20 s run on the
    same file, one after the other in time, are two runs: neither is a start over, each keeps its own place."""
    from tests.test_accounts import create, member

    media_id = _film(authed)
    create(authed)
    rowan = member(authed)
    for who in (authed, rowan):
        _save(who, media_id, 2400.0, ago=2 * 86400)
    # The desk's re-check: the administrator's 0-20 ends 20 s ago and the member's 20-40 ends now, one continuous
    # 40 s run if the runs were shared by every account (a run keyed without the account writes 40.0 here).
    _plays_from(authed, media_id, 0.0, 20.0, ended_ago=20.0)
    _plays_from(rowan, media_id, 20.0, 40.0)
    assert rowan.get(f"/api/playback/{media_id}").json()["position"] == 2400.0
    assert authed.get(f"/api/playback/{media_id}").json()["position"] == 2400.0


def test_guard_seeking_back_to_the_opening_in_the_same_viewing_is_kept(authed):
    """Guard: a seek back to 0:30 moments after the 11:40 save (the same viewing) is the new point, as before."""
    media_id = _film(authed)
    _save(authed, media_id, 700.0, ago=5)
    _save(authed, media_id, 30.0)
    assert authed.get(f"/api/playback/{media_id}").json()["position"] == 30.0


def test_guard_a_start_over_that_passes_the_line_is_the_new_place(authed):
    """Guard: a real start over by the viewer still works once it passes the Continue watching line."""
    media_id = _film(authed)
    _save(authed, media_id, 225.0, ago=900)
    for position in (0.0, 60.0, CONTINUE_AFTER + 10):
        _save(authed, media_id, position)
    assert authed.get(f"/api/playback/{media_id}").json()["position"] == CONTINUE_AFTER + 10
    assert _listed(authed, media_id)


def test_guard_a_finished_film_still_counts_as_watched_and_watching_again_starts_afresh(authed):
    """Guard: finished at 98 % is watched (off the row); a new play from the start then replaces it, as before."""
    media_id = _film(authed)
    _save(authed, media_id, FILM * 0.98, ago=900)
    assert not _listed(authed, media_id)
    _save(authed, media_id, 9.8)
    assert authed.get(f"/api/playback/{media_id}").json()["position"] == 9.8


def test_guard_a_peek_replaces_a_peek(authed):
    """Guard: below the line on both sides there is no place to keep (a 60 s peek, then a 10 s one)."""
    media_id = _film(authed)
    _save(authed, media_id, 60.0, ago=900)
    _save(authed, media_id, 10.0)
    assert authed.get(f"/api/playback/{media_id}").json()["position"] == 10.0


def test_guard_moving_on_is_never_held(authed):
    """Guard: a later point always replaces (the 5 s saves of a film playing on)."""
    media_id = _film(authed)
    _save(authed, media_id, 225.0)
    _save(authed, media_id, 230.0)
    assert authed.get(f"/api/playback/{media_id}").json()["position"] == 230.0


def _slate(hero: str) -> dict[str, Any]:
    def card(tt: str, art: bool = True) -> dict[str, Any]:
        return {"id": tt, "kind": "movie", "title": tt, "backdrop": "b.jpg" if art else None, "poster": None}

    return {"hero": card(hero), "for_you": [card("tt-noart", art=False), card("tt-next")], "explore": [],
            "because": None, "stale": False, "personalized": True}


@pytest.fixture
def watching(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The slate (hero tt-film) and this account's Continue watching, by catalog title id."""
    titles: list[str] = []

    async def slate(state: Any, username: str, *, refresh: bool = False) -> dict[str, Any]:
        return _slate("tt-film")

    async def cards(state: Any, username: str, reuse: float = 0.0) -> tuple[list[ContinueItem], list[Any]]:
        media = {"id": 1, "title": "f", "kind": "video", "mime": "video/mp4", "size": 1, "mtime": 1.0, "rel_path": "f",
                 "has_poster": False, "browser_playable": True}
        return [ContinueItem(media=media, position=225.0, duration=FILM, display={"title_id": t}) for t in titles], []

    monkeypatch.setattr(entertainment.recommend, "recommendations", slate)
    monkeypatch.setattr(playback, "_watching", cards)
    return titles


def test_the_hero_is_never_a_title_on_continue_watching(authed, watching):
    """Fails before: the hero offered "Play" for the film Continue watching offered as "Resume" (cs-01)."""
    watching.append("tt-film")
    got = authed.get("/api/entertainment/recommendations").json()
    assert got["hero"]["id"] == "tt-next"  # the first For you pick with art
    assert [t["id"] for t in got["for_you"]] == ["tt-noart"]


def test_a_kept_continue_watching_answer_adds_no_wait_to_the_hero(authed, monkeypatch):
    """Round 2 (the review: up to 0.3 s on every Home answer): with Home's Continue watching just read and nothing
    changed since, the hero is checked against that answer, with no read (and no wait) of its own. After a save it
    reads again."""
    reads: list[str] = []
    # Day 37 (flake team; CI 5275, 5384: 'tt-film' == 'tt-next' at the read after the save): that read is joined for
    # HERO_WATCHING_WAIT, 0.3 s of wall clock, and a stalled CI worker outlasted it, so the hero stayed (the product's
    # fallback; a 0.4 s read fails this test the same way). This test is about which answers read, not about the
    # bound: the bound has its own test below, with a read that never answers.
    monkeypatch.setattr(entertainment, "HERO_WATCHING_WAIT", 30.0)

    async def slate(state: Any, username: str, *, refresh: bool = False) -> dict[str, Any]:
        return _slate("tt-film")

    async def built(state: Any, username: str) -> tuple[list[ContinueItem], list[Any]]:
        reads.append(username)
        return [_watched("tt-film")], []

    monkeypatch.setattr(entertainment.recommend, "recommendations", slate)
    monkeypatch.setattr(playback, "_continue_watching", built)
    authed.get("/api/playback")  # Home's own read
    assert len(reads) == 1
    assert authed.get("/api/entertainment/recommendations").json()["hero"]["id"] == "tt-next"
    assert len(reads) == 1  # answered from the kept answer: no read, no wait
    _save(authed, _film(authed), 300.0)  # a change: the next hero check reads again
    assert authed.get("/api/entertainment/recommendations").json()["hero"]["id"] == "tt-next"
    assert len(reads) == 2


def _watched(title_id: str) -> ContinueItem:
    media = {"id": 1, "title": "f", "kind": "video", "mime": "video/mp4", "size": 1, "mtime": 1.0, "rel_path": "f",
             "has_poster": False, "browser_playable": True}
    return ContinueItem(media=media, position=225.0, duration=FILM, display={"title_id": title_id})


def test_a_continue_watching_read_past_the_wait_leaves_the_hero_as_it_was(authed, monkeypatch):
    """Day 37: the bound the test above no longer bets on. After a change, a Continue watching read that hasn't
    answered within HERO_WATCHING_WAIT leaves the hero as the slate had it: Home never waits longer for it."""
    release = threading.Event()
    reads: list[str] = []

    async def slate(state: Any, username: str, *, refresh: bool = False) -> dict[str, Any]:
        return _slate("tt-film")

    async def built(state: Any, username: str) -> tuple[list[ContinueItem], list[Any]]:
        reads.append(username)
        await asyncio.to_thread(release.wait, 60)  # stuck until the test has seen the answer that didn't wait
        return [_watched("tt-film")], []

    monkeypatch.setattr(entertainment, "HERO_WATCHING_WAIT", 1.0)
    monkeypatch.setattr(entertainment.recommend, "recommendations", slate)
    monkeypatch.setattr(playback, "_continue_watching", built)
    try:
        assert authed.get("/api/entertainment/recommendations").json()["hero"]["id"] == "tt-film"
        assert len(reads) == 1, "the hero joined one read"
    finally:
        release.set()


def test_guard_the_hero_stays_when_it_is_not_being_watched(authed, watching):
    watching.append("tt-other")
    got = authed.get("/api/entertainment/recommendations").json()
    assert got["hero"]["id"] == "tt-film"
    assert [t["id"] for t in got["for_you"]] == ["tt-noart", "tt-next"]
