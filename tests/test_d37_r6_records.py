"""Day 37 round 6 (the desk's security review of #512 r5: SHIP WITH FOLLOW-UPS; docs/GET-AND-PLAY.md "Day 37", round 6).

Round 5 dropped a placement record on a refusal for sure. Two refusals do not mean nothing is there:
- Minor A: qBittorrent's "Fails." also answers a hash already added. Two impatient presses of one copy both pass
  ``_present`` (qBittorrent lists a magnet a moment after it takes it); the second's "Fails." dropped the first add's
  record, so the name was free until qBittorrent listed the first copy. Now the refusal puts back the record it found.
- Minor B: the engine missed ADD_WAIT and qBittorrent refused the fall-back. The engine may still take its late copy
  (hidden from every list, ``_fallen``, and removed once it shows); a same-name press in that gap landed in the folder
  it was writing (the day-28 shape). Now the record stays while the router holds the hash abandoned."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import HTTPException

from app.qbit import QbitRequestError
from app.routers import torrents
from tests.test_d18_security import pack  # noqa: F401 - pack: a fixture
from tests.test_engine_router import HungOpening, NotingQbit, _fresh, _hung_router

NAME = "Some.Film.2024.1080p.WEB-DL-GRP"


def _uri(digest: str) -> str:
    return f"magnet:?xt=urn:btih:{digest}&dn={NAME}"


async def _press(state: Any, digest: str, *, top: bool = False) -> None:
    await torrents._add_magnet(state, _uri(digest), digest, top=top, tag=None, guard=None)


def test_a_double_press_refused_as_a_duplicate_keeps_the_first_adds_name(pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Minor A: the first press of a copy is taken (not listed yet), the second press of that same copy gets "Fails.":
    the name stays taken, and a press of another copy of it is refused (409). On r5 it was added beside the first."""
    state, client = pack["state"], pack["member"]
    answers = iter([None, QbitRequestError("qBittorrent refused to add the torrent (duplicate or invalid)"), None])

    async def add(*_a: Any, **_k: Any) -> None:  # takes the first (lists it later), refuses the second, takes another
        answer = next(answers)
        if answer is not None:
            raise answer

    monkeypatch.setattr(state.qbit, "add_magnet", add)
    client.portal.call(_press, state, "d" * 40)
    with pytest.raises(QbitRequestError):
        client.portal.call(_press, state, "d" * 40)
    with pytest.raises(HTTPException) as refused:
        client.portal.call(_press, state, "e" * 40)
    assert refused.value.status_code == 409
    assert next(answers, "untouched") is None, "the other copy never reached qBittorrent"


def test_guard_a_lone_refused_press_still_frees_its_name(pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Round 5's fix stands: with no earlier add of that copy, a refusal leaves nothing behind."""
    state, client = pack["state"], pack["member"]

    async def refused(*_a: Any, **_k: Any) -> None:
        raise QbitRequestError("qBittorrent refused to add the torrent (duplicate or invalid)")

    real = state.qbit.add_magnet
    monkeypatch.setattr(state.qbit, "add_magnet", refused)
    with pytest.raises(QbitRequestError):
        client.portal.call(_press, state, "d" * 40)
    monkeypatch.setattr(state.qbit, "add_magnet", real)
    client.portal.call(_press, state, "e" * 40)


def test_an_engine_add_abandoned_keeps_its_name_while_the_engine_may_take_it(pack, monkeypatch) -> None:  # noqa: F811
    """Minor B: Play's add to the engine misses ADD_WAIT (it took the add, its answer hangs) and qBittorrent refuses the
    fall-back. A same-name press of another copy in that gap is refused (409), never placed beside the engine's late
    copy. On r5 it was added."""
    from app import engine as engine_mod

    monkeypatch.setattr(engine_mod, "ADD_WAIT", 1.0)  # seconds of room (the timing lint); the hung add never answers
    state, client = pack["state"], pack["member"]
    qbit, opening = NotingQbit(), HungOpening({"add"}, takes_first=True)
    qbit.refuse_adds = True

    async def run() -> None:
        router = _hung_router(qbit, opening)
        monkeypatch.setattr(state, "qbit", router)
        try:
            with pytest.raises(QbitRequestError):
                await _press(state, "d" * 40, top=True)
            assert "d" * 40 in opening.torrents and "d" * 40 in router._abandoned  # the engine has it, late
            qbit.refuse_adds = False
            _fresh(router)
            with pytest.raises(HTTPException) as refused:
                await _press(state, "e" * 40)
            assert refused.value.status_code == 409
            assert not qbit.added
        finally:
            opening.release.set()
            await router.aclose()

    client.portal.call(run)
