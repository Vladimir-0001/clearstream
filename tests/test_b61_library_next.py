"""Bug #61 (docs/EPISODES.md "Bug #61: the Library card and the show page agree"): the library's ``next`` per show.

After S1 E1 was watched to the end, the Library card said "Play S1 E1" while the show page said "Play S1 E2": the card
knew only the files on disk. ``library_next`` names the episode after the newest finished file with its inventory state,
in ``/display``'s ``next_status`` shape, so the card's ``primaryTarget`` answers as the show page's does. The rendered
half (card and page side by side) is tests/b61_library_next.cjs."""

from __future__ import annotations

from app.routers.library import library_next


def _file(media: int, season: int, episode: int, position: float, played_at: float, duration: float = 180.0) -> dict:
    return {"media": {"id": media}, "season": season, "episodes": [episode], "position": position,
            "duration": duration, "played_at": played_at}


def _ep(season: int, episode: int, status: str, released: str | None = "2019-01-01") -> dict:
    return {"season": season, "episode": episode, "status": status, "released": released}


EPISODES = [_ep(0, 1, "missing"), _ep(1, 1, "ready"), _ep(1, 2, "downloading"), _ep(1, 3, "upcoming", "2099-03-04"),
            _ep(2, 1, "missing")]


def test_after_a_finished_episode_names_the_next_with_its_state() -> None:
    nxt = library_next([_file(11, 1, 1, 180.0, 1000)], EPISODES)
    assert nxt == {"media": 11, "status": {"season": 1, "episode": 2, "state": "downloading", "released": "2019-01-01"}}


def test_the_newest_finished_file_decides_and_an_unaired_next_says_when() -> None:
    local = [_file(11, 1, 1, 180.0, 1000), _file(12, 1, 2, 179.0, 2000)]  # 179/180 is past FINISHED_AT
    nxt = library_next(local, EPISODES)
    assert nxt == {"media": 12, "status": {"season": 1, "episode": 3, "state": "upcoming", "released": "2099-03-04"}}


def test_a_season_end_moves_on_and_specials_are_skipped() -> None:
    nxt = library_next([_file(13, 1, 3, 180.0, 1)], EPISODES)
    assert nxt is not None and (nxt["status"]["season"], nxt["status"]["episode"]) == (2, 1)
    assert library_next([_file(10, 0, 1, 180.0, 5)], EPISODES) is None  # a special isn't a place in the order


def test_nothing_finished_or_nothing_after_is_none() -> None:
    assert library_next([_file(11, 1, 1, 60.0, 1000)], EPISODES) is None  # part-watched: the card resumes it
    assert library_next([_file(11, 1, 1, 180.0, 0)], EPISODES) is None  # never played
    assert library_next([_file(21, 2, 1, 180.0, 9)], EPISODES) is None  # the last episode listed
