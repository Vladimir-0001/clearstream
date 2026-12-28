"""Day 50 (owner log 2026-12-27 02:22Z; docs/IOS-PLAYBACK.md "Day 50: two screens"). Safari loaded a second, hidden
copy of the page; its paused player held the account's second place. The app's start then stopped that spare (the
right one: idle first), but the server recorded Safari as replaced, so the app said "Playback on your other screen
(Safari) was stopped" while Safari played on. A screen that still plays another film loses nothing anyone watches."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from app import transcode

pytestmark = pytest.mark.usefixtures("fresh_playback")


class _Ended:
    returncode = 0


def _session(tmp_path: Path, sid: str, signin: str, *, ago: float, started: float = 5) -> transcode.HlsSession:
    now = time.monotonic()
    session = transcode.HlsSession(sid, 1, tmp_path / sid, _Ended(), encoding=False,  # type: ignore[arg-type]
                                   account="family", signin=signin, created=now - ago - started, last_fragment=now - ago)
    session.directory.mkdir()
    transcode._hls[sid] = session
    return session


@pytest.fixture(autouse=True)
def _encodes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)


def test_a_hidden_copy_s_paused_spare_is_stopped_and_safari_is_not_replaced(tmp_path: Path) -> None:
    _session(tmp_path, "spare", "safari", ago=transcode.PLAYING_SECONDS + 30, started=60)  # the hidden copy, paused
    _session(tmp_path, "film", "safari", ago=0.5)  # what Safari's visible tab plays
    others = asyncio.run(transcode._make_account_room("family", "app", encode=False))
    assert set(transcode._hls) == {"film"}, "the paused spare goes, Safari's film plays on"
    assert others == [], "before: [('hls', 'safari')], the app's false 'your other screen was stopped'"
    assert ("hls", "safari") not in transcode._replaced
    assert transcode._stopped.get("spare") == "account", "its own player still hears why (the stopped header)"


def test_two_screens_that_both_play_still_hear_the_truth(tmp_path: Path) -> None:
    _session(tmp_path, "tv", "tv", ago=0.5, started=600)
    _session(tmp_path, "phone", "phone", ago=0.5, started=60)
    others = asyncio.run(transcode._make_account_room("family", "laptop", encode=False))
    assert set(transcode._hls) == {"phone"}, "the one that started first, as before"
    assert others == [("hls", "tv")] and ("hls", "tv") in transcode._replaced


def test_a_third_player_takes_the_paused_one_before_the_oldest(tmp_path: Path) -> None:
    _session(tmp_path, "tv", "tv", ago=0.5, started=600)  # oldest, playing
    _session(tmp_path, "phone", "phone", ago=transcode.PLAYING_SECONDS + 5)  # paused
    others = asyncio.run(transcode._make_account_room("family", "laptop", encode=False))
    assert set(transcode._hls) == {"tv"}
    assert others == [("hls", "phone")]


def test_a_switch_whose_new_session_goes_is_still_replaced(tmp_path: Path) -> None:
    """The warm pair's old film is what that screen leaves: it doesn't count as playing on (day 16)."""
    _session(tmp_path, "old", "tv", ago=0.5, started=600)
    _session(tmp_path, "new", "tv", ago=0.1)
    transcode._warm_pairs["new"] = frozenset({"old"})
    assert not transcode.plays_elsewhere("tv", "new")
    assert not transcode.plays_elsewhere("tv", "old")
    _session(tmp_path, "other", "tv", ago=0.2)
    assert transcode.plays_elsewhere("tv", "new")


def test_a_second_screen_that_finds_room_stops_and_pauses_nothing(tmp_path: Path) -> None:
    """Two screens of one account may each play their own film: a start that fits the account's places stops no
    one. With nothing stopped, the first screen gets no stopped header, so the app's takenOver pause (newest press
    wins) never runs there. Only a start over the account's places takes one, as the tests above show."""
    _session(tmp_path, "tv", "tv", ago=0.5, started=600)  # the first screen, playing
    others = asyncio.run(transcode._make_account_room("family", "phone", encode=False))
    assert others == [], "no other screen was told it lost its place"
    assert set(transcode._hls) == {"tv"}, "the first screen's film plays on"
    assert "tv" not in transcode._stopped, "its player never hears 'stopped' (account), so it never pauses"
    assert ("hls", "tv") not in transcode._replaced
