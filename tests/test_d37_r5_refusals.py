"""Day 37 round 5 (the desk's security review of #512 r4: SHIP WITH FOLLOW-UPS; docs/GET-AND-PLAY.md "Day 37", round 5).

Minor 1: an add or a move refused for sure kept its placement record, so its name stayed taken for PLACED_HOLD (30 s):
a read-only beta account could hold any name for everyone, renewably, and a family Get & play of a same-named copy
409'd for 30 s after a failed add. Now ``torrents.placement`` drops the record on a refusal that placed nothing
(``greedy.refused_for_sure``) and keeps it when the add may have happened (no answer, a time-out, a 5xx). Minor 2: the
record's 30 s ran from before the add, which may take the engine's health wait and its add (up to 7 s), and the
engine's pending rescue lists a copy it took up to 20 s after its answer; now it is stamped again at the answer. The
adoptions' refusals: test_d37_r5_adoptions.py."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from app import greedy
from app.qbit import QbitError, QbitReadOnly, QbitRequestError, QbitUnavailable
from app.routers import torrents
from tests.test_d18_security import _magnet, pack  # noqa: F401 - pack: a fixture

NAME = "Some.Film.2024.1080p.WEB-DL-GRP"


def _holds(state: Any) -> set[str]:
    """The names placement records hold for any other copy."""
    return torrents._recently_placed(state, "9" * 40, set())


@pytest.mark.parametrize(("exc", "kept"), [
    (QbitReadOnly("read-only"), False),  # this client's own refusal: never sent
    (QbitRequestError("qBittorrent returned HTTP 409"), False),  # a 4xx (the engine's 409 over a held name)
    (QbitRequestError("endpoint not found: /api/v2/clearstream/adopt"), False),  # a 404 (the engine's: gone)
    (QbitRequestError("qBittorrent refused to add the torrent (duplicate or invalid)"), False),  # "Fails."
    (QbitRequestError("qBittorrent rejected the torrent file as invalid"), False),  # a 415
    (QbitRequestError("qBittorrent returned HTTP 503"), True),  # a 5xx: it may have added it
    (QbitUnavailable("qBittorrent unreachable: ReadTimeout"), True),  # no answer: it may have added it
])
def test_a_placement_refused_for_sure_frees_its_name_and_one_unanswered_keeps_it(exc: QbitError, kept: bool) -> None:
    state = SimpleNamespace()
    with pytest.raises(type(exc)), torrents.placement(state, "d" * 40, {NAME}):
        raise exc
    assert (NAME in _holds(state)) is kept


def test_guard_a_placement_answered_holds_its_name() -> None:
    state = SimpleNamespace()
    with torrents.placement(state, "d" * 40, {NAME}):
        assert NAME in _holds(state), "held while the add is out"
    assert NAME in _holds(state)


class _Clock:
    """``torrents.time`` with a monotonic clock the test moves (the rest is the real ``time``)."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


def test_a_placement_record_runs_its_hold_from_the_answer(pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Minor 2: a Play add that took 25 s to answer (the engine's health wait, its add) still holds its name for
    PLACED_HOLD after the answer, past the router's pending rescue (``PENDING_WAIT``, 20 s), not 5 s. Was dropped at
    30 s from before the add on r4."""
    state, client = pack["state"], pack["member"]
    clock = _Clock()
    monkeypatch.setattr(torrents, "time", clock)
    real = state.qbit.add_magnet

    async def slow(*a: Any, **k: Any) -> None:
        await real(*a, **k)
        clock.now += 25.0  # its answer

    monkeypatch.setattr(state.qbit, "add_magnet", slow)
    client.portal.call(lambda: torrents._add_magnet(state, f"magnet:?xt=urn:btih:{'d' * 40}&dn={NAME}", "d" * 40,
                                                    top=False, tag=None, guard=None))
    clock.now += torrents.PLACED_HOLD - 1.0
    assert NAME in _holds(state)
    clock.now += 2.0
    assert NAME not in _holds(state), "still lapses"


def test_the_hold_outlasts_the_pending_rescue() -> None:
    from app.engine import PENDING_WAIT

    assert torrents.PLACED_HOLD > PENDING_WAIT


def test_a_read_only_accounts_refused_paste_holds_no_name(pack, fake_qbit) -> None:  # noqa: F811
    """The desk's probe: a read-only paste (refused by the client itself, 4xx) left its name taken, and the next paste
    of another copy of it, by anyone, got 409 for 30 s. Now added."""
    state, member = pack["state"], pack["member"]
    added = len(fake_qbit.added)
    state.qbit.readonly = True
    refused = _magnet(member, "d" * 40, NAME)
    assert 400 <= refused.status_code < 500 and refused.status_code != 409, refused.text
    state.qbit.readonly = False
    assert _magnet(member, "e" * 40, NAME).status_code == 201
    assert len(fake_qbit.added) == added + 1


def test_a_refused_play_add_holds_no_name(pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """A Play (result) add qBittorrent answers no: the next press of another copy of the name is added."""
    state, client = pack["state"], pack["member"]
    real = state.qbit.add_magnet

    async def refused(*_a: Any, **_k: Any) -> None:
        raise QbitRequestError("qBittorrent refused to add the torrent (duplicate or invalid)")

    monkeypatch.setattr(state.qbit, "add_magnet", refused)
    with pytest.raises(QbitRequestError):
        client.portal.call(lambda: torrents._add_magnet(state, f"magnet:?xt=urn:btih:{'d' * 40}&dn={NAME}", "d" * 40,
                                                        top=False, tag=None, guard=None))
    monkeypatch.setattr(state.qbit, "add_magnet", real)
    client.portal.call(lambda: torrents._add_magnet(state, f"magnet:?xt=urn:btih:{'e' * 40}&dn={NAME}", "e" * 40,
                                                    top=False, tag=None, guard=None))


def test_guard_an_unanswered_play_add_still_holds_its_name(pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """No answer: qBittorrent may have added it, so its name stays taken (r4, kept)."""
    state, client = pack["state"], pack["member"]

    async def lost(*_a: Any, **_k: Any) -> None:
        raise QbitUnavailable("qBittorrent unreachable: ReadTimeout")

    monkeypatch.setattr(state.qbit, "add_magnet", lost)
    with pytest.raises(QbitUnavailable):
        client.portal.call(lambda: torrents._add_magnet(state, f"magnet:?xt=urn:btih:{'d' * 40}&dn={NAME}", "d" * 40,
                                                        top=False, tag=None, guard=None))
    with pytest.raises(HTTPException) as refused:
        client.portal.call(lambda: torrents._add_magnet(state, f"magnet:?xt=urn:btih:{'e' * 40}&dn={NAME}", "e" * 40,
                                                        top=False, tag=None, guard=None))
    assert refused.value.status_code == 409


@pytest.mark.parametrize(("files", "row", "names"), [
    ([{"name": "Pack.S01/E01.mkv"}, {"name": "Pack.S01/E02.mkv"}], {"name": "Pack.S01"}, {"Pack.S01"}),
    ([{"name": "E01.mkv"}, {"name": "E02.mkv"}], {"name": "Pack.S01"}, {"Pack.S01"}),  # no root folder (the nit)
    ([{"name": "Film.mkv"}], {"name": "Film.mkv"}, {"Film.mkv"}),
    ([{"name": NAME}], None, {NAME}),  # an engine warm: no row
    ([{"name": "E01.mkv"}, {"name": "E02.mkv"}], None, {"E01.mkv", "E02.mkv"}),  # no row, no root: its files'
])
def test_an_adoption_records_the_names_a_list_will_show(files: list[dict[str, Any]], row: dict[str, Any] | None,
                                                        names: set[str]) -> None:
    assert greedy._listed(row, files) == names
