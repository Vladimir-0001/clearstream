"""Day-16 review, server: a warm spare stopped across pools (docs/STREAMING.md "Day 16: a warm switch never stops
another screen", "Review fix: only the spare ``_spares`` gave up").

``warm_spare`` said yes for any session of a live warm pair, so ``_make_account_room`` marked nobody replaced for it.
A pair split across pools (the TV's kept film copied, its new session converting) has no spare in the encode pool:
``choose_victim`` picks the new session there, and the TV, not marked replaced, then took its place back from the
phone with its automatic restart (last starter wins; the day-3 409 is what stops that). Now only the session the same
pool's ``_spares`` gave up counts as a spare.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from app import transcode
from tests.test_d16_server import _Pending

pytestmark = pytest.mark.usefixtures("fresh_playback")


class _Ended:
    """An encoder that has exited: ``stop_hls`` reads only ``returncode``."""

    returncode = 0


def _session(tmp_path: Path, sid: str, signin: str, *, encoding: bool, ago: float) -> transcode.HlsSession:
    now = time.monotonic()
    session = transcode.HlsSession(sid, 1, tmp_path / sid, _Ended(), encoding=encoding,  # type: ignore[arg-type]
                                   account="rowan", signin=signin, created=now - ago - 5, last_fragment=now - ago)
    session.directory.mkdir()
    transcode._hls[sid] = session
    return session


def _tv_pair(tmp_path: Path) -> None:
    """The TV mid-switch: it plays A (copied) and fills its warm start's B (converting), a live pair."""
    _session(tmp_path, "A", "tv", encoding=False, ago=0.5)
    _session(tmp_path, "B", "tv", encoding=True, ago=0.1)
    transcode._warm_pairs["B"] = frozenset({"A"})
    transcode._warm_ends["B"] = _Pending()  # type: ignore[assignment]


def test_a_pair_split_across_pools_is_replaced_when_its_new_session_goes(tmp_path: Path,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """One encode each for the account (``account_encodes`` 1): the phone's converted start stops the TV's B. That is
    ``choose_victim``'s pick in the encode pool (A isn't there, so there is no spare): the TV is replaced, the phone
    is told, and the TV's restart is refused (409) instead of stopping the phone's film."""
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 1)
    _tv_pair(tmp_path)
    others = asyncio.run(transcode._make_account_room("rowan", "phone", encode=True))
    assert "B" not in transcode._hls and "A" in transcode._hls
    assert others == [("encode", "tv")], "before: [] (warm_spare said yes for any pair's session)"
    assert ("encode", "tv") in transcode._replaced
    _session(tmp_path, "N", "phone", encoding=True, ago=0.0)  # the phone's film now
    with pytest.raises(transcode.AccountLimit):  # before: the TV's warm restart stopped N (last starter wins)
        transcode._account_victim("rowan", "tv", encode=True, keep={"A"})
    assert "N" in transcode._hls


def test_the_spare_its_own_pool_gives_up_still_replaces_nobody(tmp_path: Path,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """PT-53 unchanged: with the pair in one pool (all event sessions) a third screen's start gives up the spare B
    first, and the TV, whose film A plays on, is neither marked replaced nor named. (A third screen still stops one
    screen: the phone's idle P, ``choose_victim``'s pick, as the documented limit says.)"""
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)
    _tv_pair(tmp_path)
    _session(tmp_path, "P", "phone", encoding=False, ago=transcode.PLAYING_SECONDS + 5)
    others = asyncio.run(transcode._make_account_room("rowan", "laptop", encode=False))
    assert set(transcode._hls) == {"A"}, "B (the spare) and then the phone's idle P"
    assert others == [("hls", "phone")] and ("hls", "tv") not in transcode._replaced


def test_warm_spare_reads_the_pool_it_was_chosen_from() -> None:
    now = time.monotonic()
    transcode._warm_pairs["B"] = frozenset({"A"})
    transcode._warm_ends["B"] = _Pending()  # type: ignore[assignment]
    both = [("A", "tv", now - 1, now - 50), ("B", "tv", now, now - 2)]
    assert transcode.warm_spare("B", both, "phone")
    assert not transcode.warm_spare("A", both, "phone"), "the film on the TV's screen is no spare"
    assert not transcode.warm_spare("B", both[1:], "phone"), "B alone in its pool (A copied): no spare there"
    assert not transcode.warm_spare("B", both, "tv"), "a screen's own pair is never its spare"
    transcode._warm_ends["B"] = _Pending(done=True)  # type: ignore[assignment]
    assert not transcode.warm_spare("B", both, "phone"), "past the bound it is no pair"
