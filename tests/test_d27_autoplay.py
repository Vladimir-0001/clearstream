"""Day 27 P0, Get & play opened paused (docs/PLAY-NOW.md "Day 27: Get & play starts playing").

The web player now says when the browser refused its start's play() (``autoplay_refused``, with the refusal's name and
message), so a paused start on a family device shows in the log instead of only in the owner's words. Before, the
report model refused the event (422) and nothing was logged.
"""

from __future__ import annotations

import logging

from app import health
from tests.test_d5_applehevc import films  # noqa: F401 - shared fixture
from tests.test_d7_server import _diag, _records
from tests.test_security_d6 import household  # noqa: F401 - shared fixture

REFUSED = {"event": "autoplay_refused", "mode": "transcode", "engine": "native", "native": True, "position": 0,
           "error": "NotAllowedError: The request is not allowed by the user agent or the platform in the current "
                    "context, possibly because the user denied permission."}


def test_a_refused_start_is_logged_as_a_warning_with_its_words(household, caplog) -> None:  # noqa: F811
    _, who, ids = household
    caplog.set_level(logging.INFO, logger="app.routers.media")
    assert _diag(who["sister"], ids["Mr.Halfway"], REFUSED) == 204
    [record] = _records(caplog, "autoplay_refused")
    assert record.levelno == logging.WARNING, "the family saw a paused start: a fault, not a step"
    assert record.diag_error == REFUSED["error"] and record.diag_engine == "native"  # type: ignore[attr-defined]
    assert health.stored(who["admin"].app.state.cs.db, ids["Mr.Halfway"])["status"] == "unchecked", "nothing kept"  # type: ignore[attr-defined]


def test_its_words_are_bounded_as_every_report_s(household) -> None:  # noqa: F811
    _, who, ids = household
    assert _diag(who["sister"], ids["Mr.Halfway"], REFUSED | {"error": "x" * 161}) == 422
