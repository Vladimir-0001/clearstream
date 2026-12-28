"""#284 (docs/STREAMING.md "#284: Start over clears the old place at once"): the player's "Resumed at 40:00 · Start
over" press, then a reopen at once, must open at the start. A plain drag to 0:00 still keeps the place (#204)."""

from __future__ import annotations

from typing import Any

from app.routers import playback
from tests.test_d30_resume_place import FILM, _film, _save
from tests.test_d47_keep_place_server import PLACE, _at, _watching


def _start_over(authed: Any, media_id: int, ago: float, position: float = 0.0) -> None:
    """The press's own save: 0:00, marked start_over (app.js writeCheckpoint)."""
    now = authed.get(f"/api/playback/{media_id}").json()["server_time"]
    body = {"position": position, "duration": FILM, "observed_at": now - ago, "start_over": True}
    assert authed.put(f"/api/playback/{media_id}", json=body).status_code == 204


def test_start_over_in_the_player_clears_the_old_place_at_once(authed):
    """Fails before: the reopen still resumed at 40:00 (2400.0), as for a fall to the start."""
    media_id = _watching(authed, before=12)  # resumed at 40:00, last save there 15 s ago
    _start_over(authed, media_id, ago=10)
    for position, ago in ((5.0, 5), (10.0, 0)):  # then the player's saves every 5 s
        _save(authed, media_id, position, ago=ago)
    assert _at(authed, media_id) < 60, "a reopen now must not resume at 40:00"


def test_guard_a_drag_to_the_start_without_the_mark_still_keeps_the_place(authed):
    media_id = _watching(authed, before=12)
    for position, ago in ((0.0, 10), (5.0, 5), (10.0, 0)):
        _save(authed, media_id, position, ago=ago)
    assert _at(authed, media_id) == PLACE, "a fall to 0:00 keeps the place until 30 s have played"


def test_round1_a_mark_on_a_save_past_the_start_is_ignored(authed):
    """Desk round 1 nit: the mark counts only on a save at the start (START_OVER_AT); one at 0:03 is an ordinary save,
    so a fall there keeps the place. Fails before: 0:03 marked was written over 40:00."""
    media_id = _watching(authed, before=12)
    _start_over(authed, media_id, ago=10, position=3.0)
    for position, ago in ((5.0, 5), (10.0, 0)):
        _save(authed, media_id, position, ago=ago)
    assert _at(authed, media_id) == PLACE


def test_round1_a_start_over_save_still_reads_the_point_for_its_account_check(authed, monkeypatch):
    """Desk round 1 nit: a marked save skipped ``_kept_point``, so its StaleAccount check (an account removed and made
    again meanwhile) never ran for it: a first save of a title on this sign-in read nothing. Fails before: no read."""
    media_id = _film(authed)
    reads: list[int] = []
    real = playback._kept_point

    def spy(*args: Any, **kwargs: Any) -> Any:
        reads.append(args[3])
        return real(*args, **kwargs)

    now = authed.get(f"/api/playback/{media_id}").json()["server_time"]  # (its own read, before the spy)
    monkeypatch.setattr(playback, "_kept_point", spy)
    body = {"position": 0.0, "duration": FILM, "observed_at": now - 1, "start_over": True}
    assert authed.put(f"/api/playback/{media_id}", json=body).status_code == 204
    assert media_id in reads, "the marked save read the point (and so checked its account)"
    assert _at(authed, media_id) == 0.0
