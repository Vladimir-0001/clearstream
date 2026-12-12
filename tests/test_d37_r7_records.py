"""Day 37 round 7 (the desk's security review of #512 r6: SHIP WITH FOLLOW-UPS; docs/GET-AND-PLAY.md "Day 37", round 7).

- Minor 1: round 6 kept a refused add's record whenever its hash was in the engine router's ``_abandoned``. A read-only
  account's paste of a hash the router holds as fallen back (``_fallen``, 600 s) goes to qBittorrent, which refuses it
  (``QbitReadOnly``), and ``_fall_back_add`` abandons it: the record stayed, so that account held any name it chose for
  everyone, renewably, r4's Minor 1 again. Now the record stays only when this press made the abandon, never on a
  read-only refusal.
- Nit 2: a record one of Clearstream's removals cleared while the add was out came back (the refusal's restore, the
  answer's stamp). Now only the press's own record is put back or stamped."""

from __future__ import annotations

import time
from typing import Any

import pytest

from app.qbit import QbitReadOnly, QbitRequestError
from app.routers import torrents
from tests.test_d18_security import pack  # noqa: F401 - pack: a fixture
from tests.test_d37_r6_records import NAME, _press
from tests.test_engine_router import FakeOpening, NotingQbit, _router


def test_a_read_only_paste_of_a_fallen_back_hash_holds_no_name(pack, monkeypatch) -> None:  # noqa: F811
    """The desk's probe: a hash the router holds as fallen back and qBittorrent doesn't list; a read-only account
    pastes it under a name it chose, refused; another copy of that name, pasted by anyone, is added. On r6: 409."""
    state, client = pack["state"], pack["member"]
    qbit, opening = NotingQbit(), FakeOpening()

    async def run() -> None:
        router = _router(qbit, opening)
        monkeypatch.setattr(state, "qbit", router)
        try:
            router._fallen["d" * 40] = time.monotonic() + 600
            router.qbittorrent.readonly = True
            with pytest.raises(QbitReadOnly):
                await _press(state, "d" * 40)
            router.qbittorrent.readonly = False
            await _press(state, "e" * 40)
            assert len(qbit.added) == 1
        finally:
            await router.aclose()

    client.portal.call(run)


@pytest.mark.parametrize("answer", ["refused", "taken"])
def test_a_record_a_removal_cleared_while_the_add_was_out_stays_cleared(pack, fake_qbit, monkeypatch,  # noqa: F811
                                                                        answer: str) -> None:
    """Nit 2: a copy of the name was added (not listed yet); a second add of that copy is out when one of
    Clearstream's removals takes the copy and clears its record. Whatever the second add's answer, the cleared record
    stays cleared, and another copy of the name is added. On r6 a refusal put the first add's record back, and an
    answer stamped it again: 409."""
    state, client = pack["state"], pack["member"]
    calls: list[str] = []

    async def add(*_a: Any, **_k: Any) -> None:
        calls.append("add")
        if len(calls) == 2:
            torrents.unplaced(state, "d" * 40)  # the removal, while this add is out
            if answer == "refused":
                raise QbitRequestError("qBittorrent refused to add the torrent (duplicate or invalid)")

    monkeypatch.setattr(state.qbit, "add_magnet", add)
    client.portal.call(_press, state, "d" * 40)
    if answer == "refused":
        with pytest.raises(QbitRequestError):
            client.portal.call(_press, state, "d" * 40)
    else:
        client.portal.call(_press, state, "d" * 40)
    client.portal.call(_press, state, "e" * 40)
    assert len(calls) == 3


def test_guard_a_press_that_made_the_abandon_keeps_its_name() -> None:
    """Round 6's Minor B stands (test_d37_r6_records.py has it end to end): the router abandoned the hash during this
    press, refused by qBittorrent (not read-only), so the record stays."""
    from types import SimpleNamespace

    state = SimpleNamespace(qbit=SimpleNamespace(_abandoned=set()))
    with pytest.raises(QbitRequestError), torrents.placement(state, "d" * 40, {NAME}):
        state.qbit._abandoned.add("d" * 40)
        raise QbitRequestError("qBittorrent refused to add the torrent (duplicate or invalid)")
    assert NAME in torrents._recently_placed(state, "9" * 40, set())
