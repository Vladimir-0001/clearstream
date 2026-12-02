"""Day 17 security follow-ups (pentest cycle 16 "Next" 1 and 2; docs/SECURITY.md "Day 17: server").

1. The same-site guard (PT-22) sits outside the rate limiter, so its 403s were unlimited (day 16 folded their lines
   only). Past ``GUARD_REFUSALS_PER_MINUTE`` refusals an address now gets a 429 with Retry-After, one "rate limited"
   line a window (bucket "guard") and no access line. Allowed requests from the same address never count.
2. The per-address overflow line ("requests repeated", route ``(over the address's keys)``) said only how many, so the
   GPU gate counted it all as streaming (fails closed) and a signed-out client could make it refuse. Its ``repeats`` is
   now split into ``refused`` (401/403), ``signed_in`` and ``signed_out``, for the gate (the tools team's).
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi.testclient import TestClient

from app import middleware
from app.logging_setup import JsonFormatter
from tests.test_d16_security import (  # noqa: F401 - fixtures
    CROSS_SITE,
    GUARD_LINE,
    _capture,
    _close_windows,
    _fresh,
    _gate,
    _records,
    signed_in,
    stranger,
)


def _rate_lines(caplog: Any) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == "rate limited" and getattr(r, "bucket", "") == "guard"]


# ----- 1. a per-address limit on the guard's refusals


def test_past_its_refusals_an_address_gets_429_with_one_line_and_no_access_lines(stranger, caplog,  # noqa: F811
                                                                                monkeypatch) -> None:
    _capture(caplog)
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(middleware, "GUARD_REFUSALS_PER_MINUTE", 5)
    codes = [stranger.get("/api/library", headers=CROSS_SITE).status_code for _ in range(12)]
    assert codes == [403] * 5 + [429] * 7, f"before day 17: 12 x 403 ({codes})"
    r = stranger.get("/api/library", headers=CROSS_SITE)
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1
    assert r.json()["reason"] == "rate" and r.json()["retry_after"] >= 1, "the rate limiter's own answer"
    (line,) = _rate_lines(caplog)
    assert (line.client, line.path, line.suppressed) == ("testclient", "/api/library", 0)
    assert [x.status for x in _records(caplog, "request")] == [403] * 5, "a 429 writes no access line"
    assert len(_records(caplog, GUARD_LINE)) == 1, "the 403s' warning as on day 16"
    # The window's other 429s are counted, and written when it closes (PT-46's "refusals counted").
    assert middleware._flush_refusals(stranger.app.state.cs, float("inf")) >= 1
    counted = [x for x in caplog.records if x.getMessage() == "refusals counted" and x.key.startswith("guard:")]
    assert [x.suppressed for x in counted] == [7]


def test_the_limit_is_sized_well_above_production_s_refusals() -> None:
    """The saved production logs of days 13-16: at most 4 guard refusals a minute (all addresses), at most 8 refused
    requests from one address a minute (docs/SECURITY.md "Day 17: server")."""
    assert middleware.GUARD_REFUSALS_PER_MINUTE >= 7 * 8


def test_allowed_requests_from_the_same_address_are_never_limited(signed_in, monkeypatch) -> None:  # noqa: F811
    """The family's own requests come from the address a page of another site used: only refusals count, so Search,
    Get & play and the player's requests (same-origin, or an app's with no Fetch Metadata) still pass."""
    monkeypatch.setattr(middleware, "GUARD_REFUSALS_PER_MINUTE", 3)
    for _ in range(3):
        assert signed_in.get("/api/auth/session", headers=CROSS_SITE).status_code == 403
    assert signed_in.get("/api/auth/session", headers=CROSS_SITE).status_code == 429
    for _ in range(10):
        assert signed_in.get("/api/auth/session", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200
        assert signed_in.get("/api/auth/session").status_code == 200  # an app: no Fetch Metadata
        assert signed_in.get("/api/library", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200
    assert signed_in.get("/api/media", params={"q": "x"}, headers={"Sec-Fetch-Site": "none"}).status_code == 200


def test_the_limit_is_per_address(stranger, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(middleware, "GUARD_REFUSALS_PER_MINUTE", 2)
    state = stranger.app.state.cs
    for _ in range(2):
        assert stranger.get("/api/library", headers=CROSS_SITE).status_code == 403
    assert stranger.get("/api/library", headers=CROSS_SITE).status_code == 429
    allowed, _retry = state.limiter.hit("guard:203.0.113.9", middleware.GUARD_REFUSALS_PER_MINUTE)
    assert allowed, "another address has its own count"
    state.limiter.reset()  # the window passed
    assert stranger.get("/api/library", headers=CROSS_SITE).status_code == 403


# ----- 2. the overflow line split by who asked


def test_the_overflow_line_splits_refused_signed_in_and_signed_out(signed_in, caplog, monkeypatch) -> None:  # noqa: F811
    _capture(caplog)
    monkeypatch.setattr(middleware, "ACCESS_ADDRESS_KEYS", 1)
    _fresh(signed_in)
    signed_in.get("/api/auth/session")  # the address's one key
    stats = {signed_in.get(f"/api/media/hls/{n:024x}/stats").status_code for n in range(4)}  # signed in
    nobody = TestClient(signed_in.app)  # the same address, no cookie
    unsigned = {nobody.get("/api/library").status_code for _ in range(3)}
    made_up = {nobody.request("PROPFIND", "/api/library").status_code for _ in range(2)}
    assert unsigned == {401} and made_up == {405} and stats.isdisjoint({401, 403})
    _close_windows(signed_in)
    (over,) = [r for r in _records(caplog, "requests repeated") if r.route == middleware._OVER]
    assert (over.method, over.status, over.repeats) == ("*", 0, 9), "its day-16 fields unchanged"
    assert (over.refused, over.signed_in, over.signed_out) == (3, 4, 2), "before day 17: no split"
    assert sum(getattr(over, k) for k in middleware.ACCESS_OVER_SPLIT) == over.repeats
    line = JsonFormatter().format(over)
    assert '"refused": 3' in line and '"signed_in": 4' in line and '"signed_out": 2' in line


def test_a_signed_out_overflow_is_all_refused_or_signed_out(stranger, caplog, monkeypatch) -> None:  # noqa: F811
    """What a signed-out flood makes: nothing in ``signed_in``, so a gate that counts only that never refuses for it."""
    _capture(caplog)
    monkeypatch.setattr(middleware, "ACCESS_ADDRESS_KEYS", 1)
    monkeypatch.setattr(middleware, "GUARD_REFUSALS_PER_MINUTE", 1000)
    _fresh(stranger)
    for n in range(6):
        stranger.get(f"/api/media/{n}/hls", headers=CROSS_SITE)  # the guard's 403
        stranger.request("PROPFIND", f"/api/media/{n}/hls")  # 405
        stranger.get(f"/api/media/hls/{n:024x}/index.m3u8")  # 401: a made-up cookie
    _close_windows(stranger)
    (over,) = [r for r in _records(caplog, "requests repeated") if r.route == middleware._OVER]
    assert over.signed_in == 0 and over.repeats >= 12 and over.refused + over.signed_out == over.repeats, over.__dict__


def test_the_gate_still_fails_closed_on_the_overflow_line(signed_in, caplog, monkeypatch) -> None:  # noqa: F811
    """The fields are additive: today's gate (scripts/sandbox/gpugate.py) still counts the whole line as streaming
    until the tools team reads ``signed_in``."""
    _capture(caplog)
    monkeypatch.setattr(middleware, "ACCESS_ADDRESS_KEYS", 1)
    _fresh(signed_in)
    signed_in.get("/api/auth/session")
    for n in range(4):
        signed_in.get(f"/api/media/hls/{n:024x}/stats")
    _close_windows(signed_in)
    seen = _gate().scan([JsonFormatter().format(r) for r in _records(caplog)])
    assert seen["count"] >= 4, seen
