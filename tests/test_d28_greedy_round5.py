"""Day 28, the greedy layer's round 5 (the merge desk's review of round 4, PR #211; docs/GET-AND-PLAY.md "Round 5"):
a pick warm's dwell counts from when its file was named, and a pack warm's late look never drops or focuses a copy
the press adopted meanwhile. The engine is tests/engine_double.py's contract-checked ``OpeningDouble``."""

from __future__ import annotations

from tests.helpers import wait_until
from tests.test_d27_greedy import _press, fake_qbit  # noqa: F401
from tests.test_d28_greedy_engine import _layer
from tests.test_d28_greedy_round4 import (  # noqa: F401 - make_client and opening: the fixtures
    PACK,
    _held,
    _offer,
    _pack_release,
    _tend,
    _torrent,
    make_client,
    opening,
)
from tests.test_episodes_library import net as episodes_net  # noqa: F401 - the shows' fixture

PACK_NAME = "Kestrelyn.S01.1080p.WEB-DL.x264-GRP"


def test_a_pick_warm_s_dwell_counts_from_when_its_file_was_named(episodes_net, fake_qbit, opening,  # noqa: F811
                                                                 tmp_path) -> None:
    """The desk's MINOR: a pick warm fetches nothing until ``tend`` names its file, by design. One that waited 60 s
    for the pack's file list and was pressed a moment after its file was named had no dwell to speak of: it is not
    weak, and its press reads the copy's own state. Before: its age (60 s) counted, so it read held and Play started a
    second copy beside a warm that had only just begun."""
    client = episodes_net.client
    layer = _layer(client)
    torrent, digest = _torrent(PACK_NAME, PACK)
    opening.seed(torrent)
    release = _pack_release(digest)
    _offer(client, release)
    layer._warms["admin"].started -= 60.0  # it waited a minute for the pack's file list
    _tend(client)
    assert layer._warms["admin"].file is not None, "its file named just now"
    _press(client, release)
    assert _held(client, tmp_path, digest, "admin") is False, "not weak: its dwell began when its file was named"


def test_a_pack_warm_s_late_look_never_drops_or_focuses_the_press_s_adopted_copy(episodes_net, fake_qbit,  # noqa: F811
                                                                                opening) -> None:  # noqa: F811
    """The desk's MINOR: ``_pick_file`` reads the pack's files, then drops the warm when the pack lacks its episode.
    A press that adopted the warm in between made it the press's own copy, and the drop would take it with its files.
    Now a warm no longer tracked (adopted, replaced) is left alone: no removal, no focus."""
    client = episodes_net.client
    layer = _layer(client)
    no_e04 = [f for f in PACK if "S01E04" not in f[0]]
    torrent, digest = _torrent(PACK_NAME, no_e04)
    opening.seed(torrent)
    _offer(client, _pack_release(digest))
    warm = layer._warms["admin"]
    layer._warms.pop("admin")  # the press's adoption, between the look's file read and its drop
    calls = len(opening.calls)
    client.portal.call(layer._pick_file, warm)
    after = [p for p, _b, _a in opening.calls[calls:]]
    assert "delete" not in after and "focus" not in after, after
    assert digest in opening.warms or digest in opening.torrents, "still there"


def test_guard_a_tracked_pack_warm_without_its_episode_still_goes(episodes_net, fake_qbit, opening) -> None:  # noqa: F811
    """Guard (passes before too): still tracked, a pack without the asked episode is dropped, as the press would find."""
    client = episodes_net.client
    layer = _layer(client)
    torrent, digest = _torrent(PACK_NAME, [f for f in PACK if "S01E04" not in f[0]])
    opening.seed(torrent)
    _offer(client, _pack_release(digest))
    client.portal.call(layer._pick_file, layer._warms["admin"])
    assert "admin" not in layer._warms
    assert wait_until(lambda: digest not in opening.warms, 5)
