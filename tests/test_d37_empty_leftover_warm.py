"""Day 37 round 2 (the desk's security review of #510 r1, MAJOR): a qBittorrent warm's move into the save path
(``greedy._taken``) read only the disk (``_names_land``), so after r1 an empty folder another listed download owns
let the warm move in, and qBittorrent's move would take that download's files, once written, as the warm's own. Now
it reads qBittorrent's list too (``torrents._names_taken``); an empty leftover folder nobody lists still lets it
move (docs/GET-AND-PLAY.md "Day 37")."""

from __future__ import annotations

from typing import Any

import pytest

from app.routers import torrents
from tests.test_d27_greedy import film  # noqa: F401 - a fixture
from tests.test_d28_greedy_qbit_adopt import _warm
from tests.test_d28_warm_cleanup import _post_press, fake_qbit  # noqa: F401 - fake_qbit: CleanupQbit
from tests.test_watch_member_view import _put


def test_r2_a_warm_never_moves_into_an_empty_folder_another_download_lists(film, fake_qbit) -> None:  # noqa: F811
    """Was setLocation on r1 (the folder is empty, so ``_names_land`` passed it over)."""
    client = film.client
    release, warm = _warm(client, fake_qbit)
    (client.app.state.cs.settings.downloads_dir / warm["name"]).mkdir()
    _put(fake_qbit, "e" * 40, warm["name"])  # someone's copy of that name, listed, its files not written yet
    _post_press(client, release)
    actions = [a for a, _ in fake_qbit.forms]
    assert "setLocation" not in actions, actions
    assert fake_qbit.wiped == [warm["save_path"]], "the warm goes with its own files, from its own folder only"


def test_r2_a_warm_still_moves_over_an_empty_leftover_folder_nobody_lists(film, fake_qbit) -> None:  # noqa: F811
    """The day's heal for warms: an empty folder a deleted download left is not in the way of the move."""
    client = film.client
    release, warm = _warm(client, fake_qbit)
    (client.app.state.cs.settings.downloads_dir / warm["name"] / "Extras").mkdir(parents=True)
    _post_press(client, release)
    actions = [a for a, _ in fake_qbit.forms]
    assert "setLocation" in actions, actions


def test_two_same_named_warm_adoptions_never_both_move_into_one_folder(film, fake_qbit) -> None:  # noqa: F811
    """The desk's review of #512 (MAJOR, follow-up (a) reverted): another account's warm of a same-named copy (another
    hash), whose adoption passed its check and sent ``setLocation`` that qBittorrent hasn't started (it still reads at
    rest in its ``.cs-warm`` folder), takes the name: this warm is not moved there. Was setLocation on #512 r1, so
    both moved into one folder and qBittorrent took the other's same-named files as its own. Round 4 (the desk's
    security review of r3, Major 1): that adoption is told by its placement record (``torrents.placed``, written under
    the placement lock before its ``setLocation``), not by its row at rest, which no longer counts."""
    client = film.client
    release, warm = _warm(client, fake_qbit)
    _resting(fake_qbit, warm["name"])
    torrents.placed(client.app.state.cs, "e" * 40, {warm["name"]})  # its adoption: checked, placed, move sent
    _post_press(client, release)
    actions = [a for a, _ in fake_qbit.forms]
    assert "setLocation" not in actions, actions
    assert fake_qbit.wiped == [warm["save_path"]], "the warm goes with its own files, from its own folder only"


def test_r4_a_warm_moves_beside_another_warm_of_its_name_at_rest(film, fake_qbit) -> None:  # noqa: F811
    """Was refused on #512 r3 (every warm counted): another warm at rest in its own ``.cs-warm`` folder, with no
    adoption placed, shares no folder with this one. Its own adoption, if it ever comes, checks this one's name under
    the placement lock and is refused then."""
    client = film.client
    release, warm = _warm(client, fake_qbit)
    _resting(fake_qbit, warm["name"])
    _post_press(client, release)
    actions = [a for a, _ in fake_qbit.forms]
    assert "setLocation" in actions, actions
    assert "e" * 40 in fake_qbit.torrents, "the other warm is untouched"


def _resting(qbit: Any, name: str) -> None:
    _put(qbit, "e" * 40, name, state="stoppedDL")
    qbit.torrents["e" * 40].update(save_path="/downloads/.cs-warm/7", content_path=f"/downloads/.cs-warm/7/{name}",
                                   tags="cs-warm")


@pytest.mark.parametrize(("state", "where"), [("moving", "/downloads/.cs-warm/7"), ("stalledDL", "/downloads")])
def test_r3_a_warm_never_moves_onto_another_tagged_warm_moving_or_moved_there(film, fake_qbit, state,  # noqa: F811
                                                                              where) -> None:
    """Round 3: the other adoption's row, still tagged, moving into the save path or moved but not yet untagged."""
    client = film.client
    release, warm = _warm(client, fake_qbit)
    _put(fake_qbit, "e" * 40, warm["name"], state=state)
    fake_qbit.torrents["e" * 40].update(save_path=where, content_path=f"{where}/{warm['name']}", tags="cs-warm")
    _post_press(client, release)
    actions = [a for a, _ in fake_qbit.forms]
    assert "setLocation" not in actions, actions
