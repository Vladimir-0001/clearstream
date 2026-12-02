"""Day 16 security fixes (pentest cycle 16; docs/SECURITY.md "Day 16: pentest cycle 16").

1. PT-50: the same-site guard's 403 sits outside the rate limiter, wrote a "cookie request from another site refused"
   warning for every refusal, and its access line was keyed by the raw path (only a 404 was ``(no route)``): with no
   account, 12,000-character paths wrote 1080 KiB/s. Now the warning is written once per address per window with a
   ``suppressed`` count, every request no route matched is ``(no route)`` whatever its status, ``path`` and ``method``
   are cut to 200 characters in access lines, and one address writes at most ``ACCESS_ADDRESS_LINES`` access lines
   and opens at most ``ACCESS_ADDRESS_KEYS`` keys a window (day-15 "Next 1").
2. PT-51: made-up methods (h11 takes any) on a real route made a key each, uncut. Now any method outside the
   standard ones is ``OTHER`` in the key.
3. PT-52: the fold key was one ``who|method|route|status`` string split with ``rsplit("|", 3)``; a raw path with ``|``
   forged a "requests repeated" line the GPU gate counted as stream starts. Now the key is a tuple.
"""

from __future__ import annotations

import logging
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from app import middleware
from app.config import Settings
from app.logging_setup import JsonFormatter
from tests.conftest import login

ACCESS_LOG = "clearstream.access"
KIT = Path(__file__).resolve().parents[1] / "scripts" / "sandbox"
GUARD_LINE = "cookie request from another site refused"
CROSS_SITE = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"}
FORGED = "/api/zz|GET|/api/media/{media_id}/hls"  # pt16/t2_forge.py's path


def _records(caplog: Any, msg: str | None = None) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == ACCESS_LOG and (msg is None or r.getMessage() == msg)]


def _capture(caplog: Any) -> None:
    if caplog.handler not in logging.getLogger().handlers:  # the app's logging setup replaced the root's handlers
        logging.getLogger().addHandler(caplog.handler)
    caplog.set_level(logging.INFO, logger=ACCESS_LOG)


def _close_windows(client: Any) -> int:
    """Every fold window ends now, and the closed ones' counts are written (the timer's work)."""
    return middleware._flush_access(client.app.state, time.monotonic() + middleware.ACCESS_FOLD_WINDOW + 1)


def _letters(n: int) -> str:
    """A unique path part with no digits (digits would be ``{n}`` in the old key, one key for every path)."""
    return "".join(chr(ord("a") + int(d)) for d in f"{n:05d}")


def _fresh(client: Any) -> None:
    """Forget the sign-in's own request: its line and key count toward the address's share."""
    client.app.state._access_folds = {}
    client.app.state._access_addresses = {}


def _gate() -> Any:
    sys.path.insert(0, str(KIT))
    import gpugate

    return gpugate


@pytest.fixture
def signed_in(make_client, settings: Settings) -> Any:
    client = make_client(settings.model_copy(update={"rate_limit_read_per_minute": 10_000,
                                                     "rate_limit_mutation_per_minute": 10_000}))
    login(client)
    return client


@pytest.fixture
def stranger(make_client, settings: Settings) -> Any:
    """No account: a made-up session cookie, as pt16/t2_logflood.py's guard modes."""
    client = make_client(settings)
    client.cookies.set(settings.cookie_name, "made-up-cookie-of-nobody")
    return client


# ----- 1. PT-50: the same-site guard's refusals


def test_a_cross_site_flood_with_unique_long_paths_writes_at_most_61_lines(stranger, caplog, monkeypatch) -> None:
    """t2_guardlong: 1436 refusals of 12,000-character paths in 10 s wrote 1758 lines (1080 KiB/s). Now 200 refusals
    of unique 4,000-character paths write the key's first ACCESS_FOLD_AFTER access lines and one warning."""
    _capture(caplog)
    monkeypatch.setattr(middleware, "GUARD_REFUSALS_PER_MINUTE", 1000)  # day 17: the fold, not the guard's 429
    for n in range(200):
        r = stranger.get(f"/api/{_letters(n)}{'q' * 4000}", headers=CROSS_SITE)
        assert r.status_code == 403 and r.json()["detail"] == middleware.SITE_REFUSED
    lines = _records(caplog)
    assert len(lines) <= middleware.ACCESS_FOLD_AFTER + 1, f"before: {len(lines)} lines (400: two per refusal)"
    (warning,) = _records(caplog, GUARD_LINE)
    assert warning.suppressed == 0
    assert all(len(r.path) <= 200 for r in _records(caplog, "request"))
    assert max(len(JsonFormatter().format(r)) for r in lines) < 1024, "no 4,000-character path in any line"


def test_a_guard_flood_s_count_reaches_the_log_when_its_window_closes(stranger, caplog) -> None:
    """t2_guardfix: one fixed path wrote a warning per refusal (67 KiB/s). Now the warning comes once a window; the
    rest are counted, and the closed window's count is written ("refusals counted", PT-46's line)."""
    _capture(caplog)
    for _ in range(30):
        assert stranger.get("/api/library", headers=CROSS_SITE).status_code == 403
    assert len(_records(caplog, GUARD_LINE)) == 1, "before: 30"
    state = stranger.app.state.cs
    assert middleware._flush_refusals(state, time.monotonic() + 3600) == 1
    (counted,) = _records(caplog, "refusals counted")
    assert counted.suppressed == 29 and counted.key == "site:testclient"
    assert stranger.get("/api/library", headers=CROSS_SITE).status_code == 403
    assert [r.suppressed for r in _records(caplog, GUARD_LINE)] == [0, 0], "a new window writes its line again"


def test_the_guard_still_refuses_and_lets_its_own_origin_through(stranger, signed_in, caplog) -> None:
    """Guards: folding the line changes no answer; a same-origin request and an app's (no Fetch Metadata) pass."""
    _capture(caplog)
    for _ in range(5):
        assert stranger.get("/api/auth/session", headers=CROSS_SITE).status_code == 403
    assert signed_in.get("/api/auth/session", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200
    assert signed_in.get("/api/auth/session").status_code == 200
    assert signed_in.get("/api/auth/session", headers=CROSS_SITE).status_code == 403


def test_every_request_no_route_matched_is_one_key_whatever_its_status(signed_in, stranger, caplog,
                                                                       monkeypatch) -> None:
    """A guard 403 or a body-limit 413 never reaches the router: its key was its raw path. Now ``(no route)``."""
    _capture(caplog)
    monkeypatch.setattr(middleware, "GUARD_REFUSALS_PER_MINUTE", 1000)  # day 17: the fold, not the guard's 429
    for n in range(middleware.ACCESS_FOLD_AFTER + 5):
        assert stranger.get(f"/api/x{_letters(n)}y", headers=CROSS_SITE).status_code == 403
        assert signed_in.post(f"/api/zz{'q' * n}", content=b"x" * (70 * 1024),
                              headers={"Content-Type": "application/json"}).status_code == 413
    _close_windows(signed_in)
    _close_windows(stranger)
    reps = sorted((r.method, r.route, r.status, r.repeats) for r in _records(caplog, "requests repeated"))
    assert reps == [("GET", middleware._UNROUTED, 403, 5), ("POST", middleware._UNROUTED, 413, 5)], reps


# ----- 2. PT-51: made-up methods


def test_made_up_methods_on_a_real_route_share_one_key(signed_in, caplog) -> None:
    """t2_method: X000001, X000002, ... on /api/library wrote one 405 line each (3000 in 10 s); 12,000-character methods
    wrote 1673 KiB/s. Now they are one ``OTHER`` key, and the line's method is cut to 200 characters."""
    _capture(caplog)
    extra = 15
    for n in range(middleware.ACCESS_FOLD_AFTER + extra):
        method = f"X{n:06d}" + ("Q" * 12_000 if n % 2 else "")
        assert signed_in.request(method, "/api/auth/session").status_code == 405
    lines = [r for r in _records(caplog, "request") if r.path == "/api/auth/session"]
    assert len(lines) == middleware.ACCESS_FOLD_AFTER, f"before: {len(lines)}"
    assert max(len(r.method) for r in lines) == 200
    _close_windows(signed_in)
    (rep,) = _records(caplog, "requests repeated")
    assert (rep.method, rep.route, rep.status, rep.repeats) == ("OTHER", "/api/auth/session", 405, extra)


def test_standard_methods_keep_their_own_keys(signed_in) -> None:
    keys = set()
    for method in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "PROPFIND", "X" * 300):
        signed_in.request(method, "/api/auth/session")
        keys |= {k[1] for k in signed_in.app.state._access_folds if k[2] == "/api/auth/session"}
    assert keys == {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "OTHER"}, keys


# ----- 3. PT-52: a forged "requests repeated" line


def test_a_path_with_bars_can_t_change_a_repeats_line(signed_in, caplog) -> None:
    """t2_forge: 75 oversized POSTs to /api/zz|GET|/api/media/{media_id}/hls wrote a repeats line "GET
    /api/media/{media_id}/hls 413 repeats 15", which the GPU gate counted as 15 stream starts."""
    _capture(caplog)
    for _ in range(75):
        assert signed_in.post(FORGED, content=b"x" * (70 * 1024),
                              headers={"Content-Type": "application/json"}).status_code == 413
    _close_windows(signed_in)
    (rep,) = _records(caplog, "requests repeated")
    assert (rep.method, rep.route, rep.status, rep.repeats) == ("POST", middleware._UNROUTED, 413, 15), \
        (rep.method, rep.route)
    seen = _gate().scan([JsonFormatter().format(r) for r in _records(caplog)])
    assert seen["count"] == 0 and seen["kinds"] == {}, f"before: {seen['kinds']}"


def test_the_key_is_a_tuple_and_the_repeats_line_takes_its_fields_as_they_are(caplog) -> None:
    _capture(caplog)
    middleware._repeats_line(("who|x", "GET", "/a|POST|/b", 413), [0.0, 60, 3, 2.0, "1.2.3.4", ""])
    (rep,) = _records(caplog, "requests repeated")
    assert (rep.method, rep.route, rep.status) == ("GET", "/a|POST|/b", 413)


# ----- 4. the per-address cap (day-15 "Next 1")


def test_one_address_writes_at_most_its_share_of_lines_across_keys(signed_in, caplog) -> None:
    """Eight keys of one sign-in, 50 requests each (each key under ACCESS_FOLD_AFTER): 400 lines before, now
    ACCESS_ADDRESS_LINES; every request is still counted in a repeats line."""
    _capture(caplog)
    _fresh(signed_in)
    keys = [(m, p) for m in ("GET", "HEAD", "OPTIONS", "PROPFIND") for p in ("/api/auth/session", "/api/zz-missing")]
    for _ in range(50):
        for method, path in keys:
            signed_in.request(method, path)
    written = len(_records(caplog, "request"))
    assert written == middleware.ACCESS_ADDRESS_LINES, f"before: {written}"
    _close_windows(signed_in)
    assert written + sum(r.repeats for r in _records(caplog, "requests repeated")) == 400


def test_past_its_keys_an_address_s_new_keys_fold_into_one_line(signed_in, caplog, monkeypatch) -> None:
    _capture(caplog)
    monkeypatch.setattr(middleware, "ACCESS_ADDRESS_LINES", 5)
    monkeypatch.setattr(middleware, "ACCESS_ADDRESS_KEYS", 3)
    _fresh(signed_in)
    for path in ("/api/auth/session", "/api/zz-a", "/api/media/900000/display"):  # keys A, B, C: 3 requests each
        for _ in range(3):
            signed_in.get(path)
    signed_in.post("/api/zz-a", json={})  # D and E: past the address's 3 keys
    signed_in.delete("/api/zz-a")
    assert len(_records(caplog, "request")) == 5
    _close_windows(signed_in)
    reps = sorted((r.route, r.method, r.repeats) for r in _records(caplog, "requests repeated"))
    assert reps == sorted([(middleware._OVER, "*", 2), ("/api/media/{media_id}/display", "GET", 3),
                           (middleware._UNROUTED, "GET", 1)]), reps


def test_the_overflow_line_names_its_busiest_routes_and_statuses(signed_in, caplog, monkeypatch) -> None:
    """Day-16 review: past its keys an address's line said only how many (method "*", status 0), so the admin lost
    which routes were probed for the rest of the minute. It now names its ACCESS_OVER_TOP busiest (method, route,
    status) from a tally of at most ACCESS_OVER_TALLY, and ``others``; the GPU gate still counts it all."""
    _capture(caplog)
    monkeypatch.setattr(middleware, "ACCESS_ADDRESS_KEYS", 1)
    monkeypatch.setattr(middleware, "ACCESS_OVER_TALLY", 3)
    monkeypatch.setattr(middleware, "ACCESS_OVER_TOP", 2)
    _fresh(signed_in)
    signed_in.get("/api/auth/session")  # the address's one key
    stats = {signed_in.get(f"/api/media/hls/{n:024x}/stats").status_code for n in range(5)}
    display = {signed_in.get("/api/media/900000/display").status_code for _ in range(3)}
    posted = {signed_in.post("/api/zz-a", json={}).status_code for _ in range(2)}
    signed_in.options("/api/zz-b")  # a fourth (method, route, status): past the tally's 3, counted in ``others``
    assert len(stats) == len(display) == len(posted) == 1
    _close_windows(signed_in)
    (over,) = [r for r in _records(caplog, "requests repeated") if r.route == middleware._OVER]
    assert (over.method, over.status, over.repeats) == ("*", 0, 11), "its own fields as before (the gate reads them)"
    assert over.top == [{"method": "GET", "route": "/api/media/hls/{session_id}/stats", "status": stats.pop(),
                         "repeats": 5},
                        {"method": "GET", "route": "/api/media/{media_id}/display", "status": display.pop(),
                         "repeats": 3}], over.top
    assert over.others == 3, "the unrouted POSTs (tallied, not in the top 2) and the OPTIONS (past the tally)"
    line = JsonFormatter().format(over)
    assert '"top": [{"method": "GET"' in line and '"others": 3' in line
    seen = _gate().scan([JsonFormatter().format(r) for r in _records(caplog)])
    assert seen["kinds"].get("over the address cap") == 11, seen  # still fails closed


def test_server_errors_are_never_folded_past_any_cap(signed_in, caplog, monkeypatch) -> None:
    monkeypatch.setattr(middleware, "ACCESS_ADDRESS_LINES", 0)
    monkeypatch.setattr(middleware, "ACCESS_ADDRESS_KEYS", 0)

    class Request:  # what _access_fold reads of a request
        def __init__(self, app: Any) -> None:
            self.app, self.method, self.scope, self.client = app, "GET", {}, None
            self.headers, self.query_params = {}, {}
            self.url = type("U", (), {"path": "/api/broken"})()

    assert all(middleware._access_fold(Request(signed_in.app), 503, 1.0) for _ in range(20))
    _capture(caplog)
    assert signed_in.get("/api/zz-missing").status_code == 404
    assert _records(caplog, "request") == [], "a 404 folds at a cap of 0"


def test_the_gpu_gate_counts_a_real_stream_exactly_while_its_address_is_over_the_cap(signed_in, caplog) -> None:
    """A stream's own key keeps counting in its repeats line when its address has used its lines on other keys."""
    _capture(caplog)
    _fresh(signed_in)
    keys = [(m, p) for m in ("GET", "HEAD", "OPTIONS") for p in ("/api/auth/session", "/api/zz")][:5]
    for _ in range(middleware.ACCESS_FOLD_AFTER):
        for method, path in keys:
            signed_in.request(method, path)
    for n in range(100):  # every line of the address's window is used: the stream's requests fold into its own key
        signed_in.get(f"/api/media/hls/{n:024x}/stats")
    _close_windows(signed_in)
    assert len(_records(caplog, "request")) == middleware.ACCESS_ADDRESS_LINES
    seen = _gate().scan([JsonFormatter().format(r) for r in _records(caplog)])
    assert seen["count"] == 100 and seen["kinds"] == {"stats": 100}, seen


def test_the_gpu_gate_counts_an_address_s_overflow_as_streaming(signed_in, caplog, monkeypatch) -> None:
    """Fails closed: requests past an address's keys keep no route, so the gate can't tell they weren't a stream."""
    _capture(caplog)
    monkeypatch.setattr(middleware, "ACCESS_ADDRESS_KEYS", 1)
    _fresh(signed_in)
    signed_in.get("/api/auth/session")
    for n in range(4):
        signed_in.get(f"/api/media/hls/{n:024x}/stats")
    _close_windows(signed_in)
    seen = _gate().scan([JsonFormatter().format(r) for r in _records(caplog)])
    assert seen["count"] == 4 and seen["kinds"] == {"over the address cap": 4}, seen
