"""Day 37 round 5 (the desk's security review of #512 r4, Minor 1; docs/GET-AND-PLAY.md "Day 37", round 5): a warm's
adoption refused for sure (qBittorrent's ``setLocation`` answering 409, the engine's adopt answering 409) placed
nothing, so its placement record goes; one whose answer was lost (the move may have happened) keeps it. Called on the
layer directly: the press that follows adds the same hash afresh, whose own record is a real placement. The add paths:
test_d37_r5_refusals.py; the engine's adoption: test_d37_r5_engine_adopt.py."""

from __future__ import annotations

from typing import Any

import pytest

from app.routers import torrents
from tests.test_d27_greedy import _on, film  # noqa: F401 - film: a fixture
from tests.test_d28_greedy_qbit_adopt import _warm, fake_qbit  # noqa: F401 - fake_qbit: MoveFailsQbit


def _placed(client: Any) -> dict[str, Any]:
    return torrents._placement(client.app.state.cs).placed


@pytest.mark.parametrize(("fail", "kept"), [("refused", False), ("lost", True)])
def test_a_qbittorrent_adoption_refused_for_sure_holds_no_name(film, fake_qbit, fail: str,  # noqa: F811
                                                               kept: bool) -> None:
    """``refused``: setLocation answered 409 and moved nothing (was: its name held for 30 s on r4). ``lost``: the move
    was done and its answer lost: the copy is in the save path, its name held (a guard)."""
    client = film.client
    layer = _on(client)
    _release, row = _warm(client, fake_qbit)
    warm = layer._warms["admin"]
    fake_qbit.fail = fail
    assert client.portal.call(layer._adopt, warm) is False
    assert (row["hash"] in _placed(client)) is kept
