"""Day 48, bugfinder #246: a Play press that does nothing (docs/IOS-PLAYBACK.md "Day 48: a Play press that does nothing").

The web player watches every Play press; when the film doesn't start (play() refused with anything but NotAllowedError,
or the data there and the time still), it rebuilds once and then rests on the big Play. Each step reports
``play_stuck`` (the refusal's name or "", the element's readyState in ``code``, what it did in ``reason``, ``waited_ms``
since the press). Before, the report model refused the event (422) and a dead press lived only in the family's words.
"""

from __future__ import annotations

import logging

from app import health
from tests.test_d5_applehevc import films  # noqa: F401 - shared fixture
from tests.test_d7_server import _diag, _records
from tests.test_security_d6 import household  # noqa: F401 - shared fixture

STUCK = {"event": "play_stuck", "mode": "transcode", "engine": "native", "native": True, "position": 600,
         "error": "NotSupportedError", "code": 4, "reason": "rebuilt, paused", "waited_ms": 512}


def test_a_dead_press_is_logged_as_a_warning_with_what_the_player_did(household, caplog) -> None:  # noqa: F811
    _, who, ids = household
    caplog.set_level(logging.INFO, logger="app.routers.media")
    assert _diag(who["sister"], ids["Mr.Halfway"], STUCK) == 204
    [record] = _records(caplog, "play_stuck")
    assert record.levelno == logging.WARNING, "the family pressed Play and nothing happened: a fault"
    assert (record.diag_error, record.diag_reason) == ("NotSupportedError", "rebuilt, paused")  # type: ignore[attr-defined]
    assert (record.diag_code, record.diag_waited_ms) == (4, 512)  # type: ignore[attr-defined]
    assert health.stored(who["admin"].app.state.cs.db, ids["Mr.Halfway"])["status"] == "unchecked", "nothing kept"  # type: ignore[attr-defined]


def test_the_still_press_and_the_give_up_are_reported_too(household, caplog) -> None:  # noqa: F811
    _, who, ids = household
    caplog.set_level(logging.INFO, logger="app.routers.media")
    for reason in ("rebuilt, playing", "gave up, paused"):
        assert _diag(who["sister"], ids["Mr.Halfway"], STUCK | {"error": "", "reason": reason}) == 204
    assert [r.diag_reason for r in _records(caplog, "play_stuck")] == ["rebuilt, playing", "gave up, paused"]  # type: ignore[attr-defined]


def test_its_fields_are_bounded(household) -> None:  # noqa: F811
    _, who, ids = household
    for bad in ({"code": 100}, {"waited_ms": -1}, {"reason": "x" * 41}, {"error": "x" * 161}):
        assert _diag(who["sister"], ids["Mr.Halfway"], STUCK | bad) == 422, bad


def test_276_a_stored_read_past_its_deadline_is_logged_with_its_count_and_wait(household, caplog) -> None:  # noqa: F811
    """#276 (docs/IOS-PLAYBACK.md "Stored read deadline (12-27)"): the feed's ``store_slow``, count and ms only."""
    _, who, ids = household
    caplog.set_level(logging.INFO, logger="app.routers.media")
    slow = {"event": "store_slow", "mode": "transcode", "engine": "mms", "greedy": True, "position": 0, "code": 2,
            "waited_ms": 1503}
    assert _diag(who["sister"], ids["Mr.Halfway"], slow) == 204
    [record] = _records(caplog, "store_slow")
    assert record.levelno == logging.WARNING
    assert (record.diag_code, record.diag_waited_ms) == (2, 1503)  # type: ignore[attr-defined]


def test_352_lock_screen_play_events_quiet_unless_it_stopped_again(household, caplog) -> None:  # noqa: F811
    """#352 (docs/IOS-PLAYBACK.md "#352: Play from the lock screen after the small window closed"): ``pause`` and
    ``woke`` are logged only; ``remote_play`` is a fault when the film paused again or never moved."""
    _, who, ids = household
    caplog.set_level(logging.INFO, logger="app.routers.media")
    base = {"mode": "transcode", "engine": "mms", "greedy": True, "native": True, "position": 2608}
    sent = [
        base | {"event": "pause", "paused_by": "hidden", "trigger": "hidden", "code": 4, "reason": "ahead 812.4"},
        base | {"event": "woke", "waited_ms": 200846, "trigger": "hidden", "code": 4, "reason": "paused"},
        base | {"event": "remote_play", "reason": "playing", "resume_ms": 240, "woke_ms": 200846, "trigger": "hidden"},
        base | {"event": "remote_play", "reason": "paused again", "resume_ms": 240, "waited_ms": 5200,
                "woke_ms": 200846, "paused_by": "hidden", "trigger": "hidden"},
        base | {"event": "remote_play", "reason": "no sound", "trigger": "visible"},
    ]
    for report in sent:
        assert _diag(who["sister"], ids["Mr.Halfway"], report) == 204, report
    levels = [r.levelno for event in ("pause", "woke") for r in _records(caplog, event)]
    assert levels == [logging.INFO, logging.INFO]
    remote = _records(caplog, "remote_play")
    assert [(r.diag_reason, r.levelno) for r in remote] == [  # type: ignore[attr-defined]
        ("playing", logging.INFO), ("paused again", logging.WARNING), ("no sound", logging.WARNING)]
    assert (remote[1].diag_paused_by, remote[1].diag_waited_ms, remote[1].diag_woke_ms) == ("hidden", 5200, 200846)  # type: ignore[attr-defined]


def test_352_a_sleep_past_a_day_is_refused_unbounded(household) -> None:  # noqa: F811
    _, who, ids = household
    woke = {"event": "woke", "mode": "transcode", "engine": "mms", "position": 0, "waited_ms": 86_400_001}
    assert _diag(who["sister"], ids["Mr.Halfway"], woke) == 422, "the page caps it at a day"
