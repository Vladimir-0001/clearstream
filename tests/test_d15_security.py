"""Day 15 security fixes (pentest cycle 15; docs/SECURITY.md "Day 15: PT-47 and PT-48").

1. PT-47: the warm keep's bound (``transcode.end_kept``) was looked at once, 20 s after the warm start, and when the
   switch wasn't taken both sessions stayed: a screen that read the new session's playlist without playing it (or
   played both, the old one last) held its account one stream over ``ACCOUNT_STREAMS`` for as long as it liked. Now
   the bound leaves one: the new session goes when it never played or was fetched from no later than the kept one
   (the playing stream stays, the day-14 review's rule), else the kept one goes, as before. Event HLS and native VOD.
   Day-15 review: the bound is 30 s (the web player's switch can take 20.9 s from its ask), and a new session fetched
   from within the last third of it is looked at once more (a switch on its way to a fragment's first frame).
2. PT-48: with PT-46's caps every allowed request still wrote an access line (15.9 KiB/s sustained from one address,
   the container's 30 MB of logs in about 31 minutes). Now a sign-in's repeats of one route and status past
   ``ACCESS_FOLD_AFTER`` a minute fold into one "requests repeated" line; 5xx and every other key's lines are kept.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from app import middleware, transcode, vod
from app.config import Settings
from app.logging_setup import JsonFormatter
from tests.conftest import login
from tests.test_accounts import create
from tests.test_d7_screens import SAFARI, _screen
from tests.test_d8_server import _held, fake_hls  # noqa: F401 - shared fixture
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

ACCESS_LOG = "clearstream.access"
CHROME_TV = "Mozilla/5.0 (SMART-TV; Linux; Tizen 7.0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/94.0 TV Safari/537.36"
KIT = Path(__file__).resolve().parents[1] / "scripts" / "sandbox"
APP_JS = Path(__file__).resolve().parents[1] / "app" / "static" / "app.js"
END_KEPT = transcode.end_kept  # the real one (``_hold_the_bound`` replaces it)
BOUND = 0.5  # the integration tests' bound, timed from the end of their setup (``_start_the_bound``)


def _until(check: Any, seconds: float = 6.0) -> bool:
    """Wait (on this thread; the app's loop runs in its portal thread) until ``check()`` holds."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return bool(check())


# ----- 1. PT-47: the warm keep's bound leaves one session


@pytest.mark.anyio
@pytest.mark.parametrize(("new", "old", "ended"), [
    (-math.inf, 5.0, ["new"]),  # PT-47 "dropped": the new one never played (its playlist read only): it goes
    (4.0, 5.0, ["new"]),  # PT-47 "both": the old one was fetched from last: the new one goes, what plays stays
    (5.0, 5.0, ["new"]),  # a tie keeps the one that was playing
    (-math.inf, -math.inf, ["new"]),  # neither played: the new one goes
    (6.0, 5.0, ["old"]),  # the switch came (the old one's DELETE lost): the old one goes, as on day 14
    (6.0, -math.inf, ["old"]),
    (None, 5.0, []),  # the new one is gone already: the old one plays on
    (6.0, None, []),  # the old one ended at the switch
])
async def test_the_bound_leaves_one_of_the_two_sessions(anyio_backend, monkeypatch: pytest.MonkeyPatch,
                                                        new: float | None, old: float | None, ended: list[str]) -> None:
    monkeypatch.setattr(transcode, "WARM_KEEP_SECONDS", 0.05)
    heard = {"new": new, "old": old}
    stopped: list[str] = []

    async def stop(session_id: str) -> None:  # stop_hls's and vod.stop's signature
        stopped.append(session_id)

    transcode.end_kept(["old"], "new", heard.get, stop)
    await asyncio.wait_for(transcode._warm_ends["new"], 3)
    assert stopped == ended, "before: both stayed when the new session never played or the old one played last"


def test_the_production_bound_outlasts_the_web_player_s_longest_switch() -> None:
    """Day-15 review: from its ask (before the server's start), app.js's switch takes up to WARM_MAX_MS (the fill),
    GAPLESS_BYTES_MS + a WARM_LOOK_MS look (the gapless fetches) and GAPLESS_EDGE_MS + a 0.1 s look (a fragment's
    first frame), 20.9 s, while hls.js fetches the old session: at 20 s the new session a real switch was about to load
    was stopped (404). The bound leaves room for the load's first ask after that; the re-check's window covers the
    frame-edge wait (no new-session fetch then); a screen that plays both is held at most bound + a third."""
    js = APP_JS.read_text(encoding="utf-8")
    ms = {name: int(re.search(rf"\b{name} = (\d+)", js)[1]) for name in  # type: ignore[index]
          ("WARM_MAX_MS", "WARM_LOOK_MS", "GAPLESS_BYTES_MS", "GAPLESS_EDGE_MS")}
    edge = ms["GAPLESS_EDGE_MS"] / 1000 + 0.1
    switch = (ms["WARM_MAX_MS"] + ms["GAPLESS_BYTES_MS"] + ms["WARM_LOOK_MS"]) / 1000 + edge
    assert round(switch, 1) == 20.9
    bound = transcode.WARM_KEEP_SECONDS
    assert bound == 30.0, "was 20 s, under the player's own worst case"
    assert switch + 5 <= bound and edge + 1 <= bound / 3


@pytest.mark.anyio
@pytest.mark.parametrize(("then", "ended"), [
    ("switched", ["old"]),  # the load asked the new session since; the old one's DELETE was lost: it goes
    ("deleted", []),  # the switch's DELETE of the old one came: nothing left to end
    ("dropped", ["new"]),  # the old one still fetched last at the second look: the new one goes (PT-47 holds)
])
async def test_a_switch_under_way_at_the_bound_is_looked_at_once_more(anyio_backend, monkeypatch: pytest.MonkeyPatch,
                                                                     then: str, ended: list[str]) -> None:
    """At the first look the new session was fetched just now (the gapless step) and the old one since (hls.js plays
    it to a fragment's first frame): before, the new one was stopped there, under the switch about to load it."""
    monkeypatch.setattr(transcode, "WARM_KEEP_SECONDS", 0.3)
    looks: list[float] = []

    def heard(session_id: str) -> float | None:
        now = time.monotonic()
        if session_id == "new":
            looks.append(now)
        if len(looks) <= 1 or then == "dropped":  # under way: the new one fetched 20 ms ago, the old one now
            return now - 0.02 if session_id == "new" else now
        if session_id == "new":
            return now  # the switch: the load asks the new session
        return now - 0.5 if then == "switched" else None

    stopped: list[str] = []

    async def stop(session_id: str) -> None:  # stop_hls's and vod.stop's signature
        stopped.append(session_id)

    transcode.end_kept(["old"], "new", heard, stop)
    await asyncio.wait_for(transcode._warm_ends["new"], 3)
    assert stopped == ended, "before: the new session was stopped at the first look, mid-switch"
    assert len(looks) == 2, "one more look, and only one"
    assert looks[1] - looks[0] >= 0.1 - 0.01, "a third of the bound later"


def _hold_the_bound(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """The warm start's ``end_kept`` call, held until the test's setup is done (``_start_the_bound``). Day-15 review:
    the bound was timed from inside the start, before the test played or fetched anything, and a 1 s bound could fire
    first on a loaded CI host."""
    calls: list[tuple[Any, ...]] = []

    def held(kept: Any, new: str, heard: Any, stop: Any) -> None:  # end_kept's signature
        calls.append((kept, new, heard, stop))

    monkeypatch.setattr(transcode, "end_kept", held)
    return calls


def _start_the_bound(client: Any, calls: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch,
                     kept: str, new: str) -> None:
    """The start's own ``end_kept`` call (keeping ``kept`` for ``new``) runs now on ``client``'s app loop, BOUND long."""
    (args,) = calls
    assert set(args[0]) == {kept} and args[1] == new, args
    monkeypatch.setattr(transcode, "WARM_KEEP_SECONDS", BOUND)
    client.portal.call(END_KEPT, *args)


def _event_pair(client: Any, mid: int) -> tuple[str, dict[str, Any], str]:
    """This screen plays K (a segment fetched), the account's TV plays too, then the screen's warm start N."""
    k = client.get(f"/api/media/{mid}/hls").json()["session"]
    assert client.get(f"/api/media/hls/{k}/seg00000.m4s").status_code == 200
    _held(transcode._hls[k].account, "the-tv", encoding=False)
    n = client.get(f"/api/media/{mid}/hls", params={"start": 60, "warm": "true"}).json()
    return k, n, transcode._hls[k].account


@pytest.mark.usefixtures("fresh_playback")
@pytest.mark.parametrize("mode", ["dropped", "both"])
def test_an_event_switch_not_taken_ends_its_new_session_at_the_bound(
        mkv_client, fake_hls, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:  # noqa: F811
    """t2_warm.py: K, N and the TV all answered 200 from 0 to 105 s ("dropped") and to 55 s ("both")."""
    client, mid = mkv_client
    calls = _hold_the_bound(monkeypatch)
    k, n, account = _event_pair(client, mid)
    if mode == "both":
        assert client.get(f"/api/media/hls/{n['session']}/seg00000.m4s").status_code == 200
        time.sleep(0.02)
    assert client.get(f"/api/media/hls/{k}/seg00000.m4s").status_code == 200
    _start_the_bound(client, calls, monkeypatch, k, n["session"])
    deadline = time.monotonic() + BOUND + 6
    while n["session"] in transcode._hls and time.monotonic() < deadline:  # K plays on, N's playlist stays open
        assert client.get(f"/api/media/hls/{k}/seg00000.m4s").status_code == 200
        if mode == "dropped":
            client.get(n["playlist"])
        time.sleep(0.1)
    assert n["session"] not in transcode._hls, "before: N stayed beside K for as long as it was read"
    assert client.get(f"/api/media/hls/{n['session']}/stats").status_code == 404
    assert client.get(f"/api/media/hls/{k}/stats").status_code == 200, "the stream the screen plays stays"
    assert len([s for s in transcode._hls.values() if s.account == account]) == transcode.ACCOUNT_STREAMS


@pytest.mark.usefixtures("fresh_playback")
def test_an_event_switch_taken_still_ends_the_old_session(mkv_client, fake_hls,  # noqa: F811
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """Guard (day 14): the screen switched to N and its DELETE of K was lost: K goes at the bound."""
    client, mid = mkv_client
    calls = _hold_the_bound(monkeypatch)
    k, n, _account = _event_pair(client, mid)
    time.sleep(0.02)
    assert client.get(f"/api/media/hls/{n['session']}/seg00000.m4s").status_code == 200
    _start_the_bound(client, calls, monkeypatch, k, n["session"])
    assert _until(lambda: k not in transcode._hls, BOUND + 6)
    assert n["session"] in transcode._hls


@pytest.mark.usefixtures("fresh_playback")
@pytest.mark.parametrize("mode", ["dropped", "both", "taken"])
def test_a_native_vod_switch_not_taken_ends_its_new_session_at_the_bound(
        mkv_client, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:  # noqa: F811
    authed, mid = mkv_client
    calls = _hold_the_bound(monkeypatch)
    create(authed)
    phone, tv = _screen(authed, SAFARI), _screen(authed, CHROME_TV)
    url = f"/api/media/{mid}/hls?native_vod=true&force=true"
    try:
        k = phone.get(url).json()["session"]
        assert tv.get(url).status_code == 200  # the account's two streams
        vod._sessions[k].served, vod._sessions[k].last_fragment = 3, time.monotonic()
        r = phone.get(url + "&start=60&warm=true")
        assert r.status_code == 200, r.text
        n = r.json()["session"]
        assert k in vod._sessions and n in vod._sessions
        if mode in ("both", "taken"):
            vod._sessions[n].served, vod._sessions[n].last_fragment = 1, time.monotonic()
        if mode == "both":
            vod._sessions[k].last_fragment = time.monotonic() + 0.01  # K played after N
        _start_the_bound(phone, calls, monkeypatch, k, n)  # on the loop of the screen that asked
        gone, stays = (k, n) if mode == "taken" else (n, k)
        assert _until(lambda: gone not in vod._sessions, BOUND + 6), "before: both stayed (one over its share)"
        assert stays in vod._sessions
        assert len([s for s in vod._sessions.values() if s.account == "rowan"]) == transcode.ACCOUNT_STREAMS
    finally:  # each client runs its own event loop: shutting the app down must not wait on another loop's reaper
        vod._sessions.clear()
        vod._reaper = None
        for c in (phone, tv):
            c.__exit__(None, None, None)


# ----- 2. PT-48: repeated access lines fold


def _access(caplog: Any, msg: str = "request") -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == ACCESS_LOG and r.getMessage() == msg]


def _capture(caplog: Any) -> None:
    if caplog.handler not in logging.getLogger().handlers:  # the app's logging setup replaced the root's handlers
        logging.getLogger().addHandler(caplog.handler)
    caplog.set_level(logging.INFO, logger=ACCESS_LOG)


def _close_windows(client: Any) -> int:
    """Every fold window ends now, and the closed ones' counts are written (the timer's work)."""
    return middleware._flush_access(client.app.state, time.monotonic() + middleware.ACCESS_FOLD_WINDOW + 1)


@pytest.fixture
def signed_in(make_client, settings: Settings) -> Any:
    client = make_client(settings.model_copy(update={"rate_limit_read_per_minute": 10_000}))
    login(client)
    return client


def test_a_sign_in_s_repeats_of_one_route_fold_into_one_line(signed_in, caplog) -> None:
    """t4b_sustained.py: 5439 allowed requests in 90 s wrote 5439 access lines (15.9 KiB/s). Now a sign-in writes
    the first ACCESS_FOLD_AFTER of a route and status a minute, then one line with the count."""
    _capture(caplog)
    codes = [signed_in.get("/api/auth/session").status_code for _ in range(middleware.ACCESS_FOLD_AFTER + 25)]
    assert set(codes) == {200}
    lines = [r for r in _access(caplog) if r.path == "/api/auth/session"]
    assert len(lines) == middleware.ACCESS_FOLD_AFTER, f"before: {len(lines)} lines, one per request"
    assert _access(caplog, "requests repeated") == [], "written once the window has closed"
    assert _close_windows(signed_in) == 1
    (rep,) = _access(caplog, "requests repeated")
    assert (rep.method, rep.route, rep.status, rep.repeats) == ("GET", "/api/auth/session", 200, 25)
    assert rep.slowest_ms >= 0 and rep.client and len(rep.signin) == 8
    assert signed_in.get("/api/auth/session").status_code == 200, "a new window"
    assert len([r for r in _access(caplog) if r.path == "/api/auth/session"]) == middleware.ACCESS_FOLD_AFTER + 1


def test_ids_in_a_path_and_unrouted_paths_make_no_new_keys(signed_in, caplog) -> None:
    """A flood can't dodge the fold by changing ids (one route's template) or asking for made-up paths (one key)."""
    _capture(caplog)
    extra = 10
    for n in range(middleware.ACCESS_FOLD_AFTER + extra):
        assert signed_in.get(f"/api/media/hls/{n:024x}/stats").status_code == 404
        assert signed_in.get(f"/api/zz{'q' * (n % 40)}x{n}").status_code == 404
    assert len(_access(caplog)) == 2 * middleware.ACCESS_FOLD_AFTER, "before: one line per request"
    _close_windows(signed_in)
    reps = {r.route: r.repeats for r in _access(caplog, "requests repeated")}
    assert reps == {"/api/media/hls/{session_id}/stats": extra, middleware._UNROUTED: extra}, reps
    assert "0" * 23 not in json.dumps(reps), "no session id in the line"


def test_server_errors_other_keys_and_other_sign_ins_keep_their_lines(signed_in, make_client, settings,
                                                                     caplog, monkeypatch) -> None:
    """Guards: every 5xx is written; a new status or route of the same sign-in, and another sign-in, start their own
    count; folding never changes an answer."""
    other = make_client(settings.model_copy(update={"rate_limit_read_per_minute": 10_000}))
    login(other)
    _capture(caplog)  # after the second app's logging setup
    monkeypatch.setattr(middleware, "ACCESS_FOLD_AFTER", 3)
    for _ in range(6):
        assert signed_in.get("/api/auth/session").status_code == 200
    assert signed_in.get("/api/zz-missing").status_code == 404, "a new route and status: written"
    for _ in range(4):
        assert other.get("/api/auth/session").status_code == 200
    seen = [(r.path, r.status) for r in _access(caplog) if r.path in ("/api/auth/session", "/api/zz-missing")]
    assert seen.count(("/api/auth/session", 200)) == 3 + 3 and ("/api/zz-missing", 404) in seen

    class Request:  # what _access_fold reads of a request
        def __init__(self, app: Any) -> None:
            self.app, self.method, self.scope, self.client = app, "GET", {}, None
            self.headers, self.query_params = {}, {}
            self.url = type("U", (), {"path": "/api/broken"})()

    assert all(middleware._access_fold(Request(signed_in.app), 500, 1.0) for _ in range(10)), "5xx always written"
    assert middleware._access_fold(object(), 200, 1.0) is True, "on any trouble the line is written"  # type: ignore[arg-type]


def test_a_stopped_flood_s_count_is_written_by_the_timer(signed_in, caplog, monkeypatch) -> None:
    """The flood stops mid-window and nothing else comes: its count still reaches the log (one timer, as PT-46's)."""
    _capture(caplog)
    monkeypatch.setattr(middleware, "ACCESS_FOLD_AFTER", 2)
    monkeypatch.setattr(middleware, "ACCESS_FOLD_WINDOW", 0.5)
    for _ in range(7):
        assert signed_in.get("/api/auth/session").status_code == 200
    assert _until(lambda: _access(caplog, "requests repeated"), 4.0)
    assert [r.repeats for r in _access(caplog, "requests repeated")] == [5]
    assert signed_in.app.state._access_timer is None, "fired, and nothing left to re-arm for"


def test_the_fold_remembers_a_bounded_number_of_keys(signed_in, caplog, monkeypatch) -> None:
    _capture(caplog)
    monkeypatch.setattr(middleware, "ACCESS_FOLD_AFTER", 1)
    monkeypatch.setattr(middleware, "ACCESS_FOLD_KEYS", 3)
    for _ in range(3):
        signed_in.get("/api/auth/session")  # one written, two folded
    signed_in.get("/api/media/900000/display")  # three more keys: a route's 404, an unrouted GET and POST
    signed_in.get("/api/zz-missing")
    signed_in.post("/api/zz-missing", json={})
    assert len(signed_in.app.state._access_folds) == 3
    assert [r.repeats for r in _access(caplog, "requests repeated") if r.route == "/api/auth/session"] == [2], \
        "the forgotten key's count was written first"


def test_the_gpu_gate_still_sees_a_stream_whose_lines_fold(signed_in, caplog) -> None:
    """The GPU gate (scripts/sandbox/gpugate.py ``scan``) counts access lines of stream paths: a folded stream still
    writes its first ACCESS_FOLD_AFTER a minute, and (day-15 tools follow-up) the gate adds the "requests repeated"
    line's count, so it sees every request."""
    sys.path.insert(0, str(KIT))
    import gpugate

    _capture(caplog)
    for n in range(middleware.ACCESS_FOLD_AFTER + 40):
        signed_in.get(f"/api/media/hls/{n:024x}/stats")
    _close_windows(signed_in)
    fmt = JsonFormatter()
    seen = gpugate.scan([fmt.format(r) for r in caplog.records if r.name == ACCESS_LOG])
    total = middleware.ACCESS_FOLD_AFTER + 40
    assert seen["count"] == total and seen["kinds"] == {"stats": total}


def test_the_repeats_line_carries_no_other_request_s_id(caplog) -> None:
    """It is written by whichever request (or the timer) finds the window closed: that request's id would mislead."""
    from app.logging_setup import request_id_var

    caplog.set_level(logging.INFO, logger=ACCESS_LOG)
    seen: list[str] = []

    class Ids(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(request_id_var.get())

    handler = Ids()
    logging.getLogger(ACCESS_LOG).addHandler(handler)
    token = request_id_var.set("someone-elses-request")
    try:
        middleware._repeats_line(("address:1.2.3.4", "GET", "/api/auth/session", 200), [0.0, 60, 3, 2.0, "1.2.3.4", ""])
    finally:
        request_id_var.reset(token)
        logging.getLogger(ACCESS_LOG).removeHandler(handler)
    assert seen == ["-"]
