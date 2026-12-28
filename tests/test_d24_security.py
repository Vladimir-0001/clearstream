"""Day 24 security (docs/SECURITY.md "Day 24: security"): pentest 24's PT-84 and PT-85, the server half.

PT-84: a path no file can have (a NUL byte) made Starlette's static lookup raise ValueError: ``/static/x%00`` and
``/tv/%00`` were a 500 and three tracebacks (~14.7 KB of log) each, with no account. Now 404, and nothing logged; the
other routes that take a path part are swept for the same (NUL, an invalid UTF-8 byte, an over-long part).
PT-85: while qBittorrent fails fast (a reset, or a refused login), every /readyz and status request asked it again
(1,607 version asks, or 1,491 logins, in 5 s). A second failed ask in a row now answers for STATUS_FAILED_KEEP, and a
refused login waits 1, 2, 4 … 30 s. The web half (PT-83, PT-86) is tests/d24_security_web.cjs."""

from __future__ import annotations

import asyncio
import logging
import re
import time

import httpx
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import qbit
from app.routers import system
from tests.conftest import FakeQbit

# ----- PT-84: a path no file can have is a quiet 404

BAD_STATIC = ["/static/x%00", "/static/app.js%00", "/static/x%00.js", "/static/%00/app.js", "/tv/%00", "/tv/js/app.js%00",
              "/tv/x%00/", "/static/%ED%A0%80", "/tv/" + "a" * 300, "/static/" + "a/" * 3000]


def _quiet(client: TestClient) -> TestClient:
    """Whoever asks, with what a server answers (no exception raised into the test)."""
    return TestClient(client.app, raise_server_exceptions=False)


@pytest.mark.parametrize("path", BAD_STATIC)
def test_pt84_a_nul_in_a_static_path_is_404_and_logs_nothing(client: TestClient, path: str, caplog) -> None:
    caplog.set_level(logging.INFO)
    resp = _quiet(client).get(path)
    assert resp.status_code == 404, f"was {resp.status_code} (pt24 t1h_nul_path.out: 500 and 3 tracebacks, ~14.7 KB)"
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR or r.exc_info], "no traceback"


def test_pt84_the_files_are_still_served(client: TestClient) -> None:
    tv = client.get("/tv/js/app.js")
    assert tv.status_code == 200 and tv.headers["cache-control"] == "no-cache" and len(tv.content) > 1000
    assert "/*" not in tv.text[:200], "stripped as on day 23"
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/nothing-here.js").status_code == 404
    assert client.get("/tv/").status_code == 200


BAD_PARTS = ["x%00", "%ED%A0%80", "a" * 5000]


def _parameterised_routes(app) -> list[tuple[str, str]]:
    found = []
    for route in app.routes:
        if isinstance(route, APIRoute) and "{" in route.path:
            found += [(method, route.path) for method in sorted(route.methods) if method != "HEAD"]
    return found


def test_pt84_sweep_every_route_with_a_path_part_answers_bad_parts_without_a_500(authed: TestClient, caplog) -> None:
    """Each API route that takes a part of the path, signed in as the administrator, with each part a NUL, an invalid
    UTF-8 byte or 5,000 characters: never a 500 or a traceback."""
    caplog.set_level(logging.INFO)
    quiet = _quiet(authed)
    quiet.cookies, quiet.headers = authed.cookies, authed.headers
    routes = _parameterised_routes(authed.app)
    assert len(routes) > 20, routes
    failures = []
    for method, path in routes:
        for bad in BAD_PARTS:
            url = re.sub(r"\{[^}]+\}", bad, path)
            resp = quiet.request(method, url)
            if resp.status_code >= 500 and resp.status_code != 503:
                failures.append(f"{method} {path} {bad[:12]}: {resp.status_code}")
    assert not failures, failures
    assert not [r.getMessage()[:200] for r in caplog.records if r.exc_info], "no traceback"


# ----- PT-85: a qBittorrent failing fast is asked about once per STATUS_FAILED_KEEP, a refused login backs off


class Counting(httpx.AsyncBaseTransport):
    """The app's qBittorrent transport with every ask counted by path; ``reset`` fails each at once (ReadError)."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self.inner, self.paths, self.reset = inner, [], False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.paths.append(request.url.path)
        if self.reset:
            raise httpx.ReadError("connection reset", request=request)
        return await self.inner.handle_async_request(request)


def _counting(client: TestClient) -> Counting:
    q = client.app.state.cs.qbit
    q._client._transport = Counting(q._client._transport)
    return q._client._transport


def _hammer(client: TestClient, path: str, n: int) -> list[dict]:
    """``n`` requests back to back. A count, not a time: a loaded box fits fewer into a second, and each bound below
    is worked out from the time the requests really took."""
    return [client.get(path).json() for _ in range(n)]


def _logins_allowed(secs: float) -> int:
    """Logins a refused password may send in ``secs``: the first, then one after each wait of 1, 2, 4 … up to
    qbit.LOGIN_BACKOFF_MAX s, so at 0, 1, 3, 7 … s."""
    n, at, wait = 1, 0.0, 1.0
    while at + wait <= secs:
        n, at, wait = n + 1, at + wait, min(qbit.LOGIN_BACKOFF_MAX, wait * 2)
    return n


def test_pt85_readyz_while_qbittorrent_resets_asks_once_per_hold(authed: TestClient, fake_qbit: FakeQbit) -> None:
    asks = _counting(authed)
    assert authed.get("/api/system/status").json()["qbittorrent"] == "ok"
    asks.reset = True
    # The status check's torrent list is still shared for its second (``_read``): start from a fresh read, or the
    # Downloads asks below are answered from before the reset for as long as that second lasts.
    authed.app.state.cs.qbit.forget_reads()
    assert authed.get("/api/torrents").status_code == 503  # Downloads' read fails: _failed_at > _answered_at
    assert authed.app.state.cs.qbit._down_until == 0.0, "a reset isn't a connect error: the breaker stays closed"
    before, started = len(asks.paths), time.monotonic()

    def allowed() -> int:  # two failed asks, then one more per hold, however slow the machine (the Jetson's CI)
        return 2 + int((time.monotonic() - started) // system.STATUS_FAILED_KEEP)
    anyone = TestClient(authed.app)
    # At least 40 requests AND about 1.5 s of them (#933 review): a fast box sends 40 in ~0.2 s, and a hold shorter
    # than that would pass unseen. allowed() grows with the time taken, so the floor adds no flake; no count assert.
    bodies = _hammer(anyone, "/readyz", 40)
    while time.monotonic() - started < 1.5:
        bodies.append(anyone.get("/readyz").json())
    version_asks = asks.paths[before:].count("/api/v2/app/version")
    assert version_asks <= allowed(), f"{version_asks} asks for {len(bodies)} /readyz (pt24 t1c: one per request, 1,607 in 5 s)"
    assert all(b["qbittorrent"].startswith("degraded: qBittorrent unreachable: ReadError") for b in bodies), bodies[-1]
    # A member's status shares the hold, and a member's Downloads read still asks qBittorrent itself.
    status = _hammer(authed, "/api/system/status", 10)
    assert asks.paths[before:].count("/api/v2/app/version") <= allowed() and status[-1]["qbittorrent"] != "ok"
    reads = asks.paths.count("/api/v2/torrents/info")
    assert authed.get("/api/torrents").status_code == 503
    assert asks.paths.count("/api/v2/torrents/info") > reads


def test_pt85_concurrent_status_asks_count_one_failure_per_ask(authed: TestClient, monkeypatch) -> None:
    """50 /readyz at once share one ask (day 23's PT-82), and its failure counts once: the next request asks again."""
    state = authed.app.state.cs
    calls: list[float] = []

    async def version() -> str:
        calls.append(time.monotonic())
        await asyncio.sleep(0.05)
        raise qbit.QbitUnavailable("qBittorrent unreachable: ReadError")

    monkeypatch.setattr(state.qbit, "version", version)

    async def flood() -> None:
        for _ in range(2):
            await asyncio.gather(*(system.readyz(state) for _ in range(50)))
        await asyncio.gather(*(system.readyz(state) for _ in range(50)))

    asyncio.run(flood())
    assert len(calls) == 2, f"{len(calls)} asks: the first failure is a blip, the second holds"
    assert state._status_failures == 2 and state._status_held[0] > time.monotonic()


def test_pt85_the_hold_ends_and_a_working_qbittorrent_is_ok_again(authed: TestClient) -> None:
    state = authed.app.state.cs
    asks = _counting(authed)
    authed.get("/api/system/status")
    asks.reset = True
    authed.get("/api/torrents")
    for _ in range(2):
        authed.get("/api/system/status")  # two failed asks in a row: held
    asks.reset = False
    assert authed.get("/api/system/status").json()["qbittorrent"] != "ok", "held for STATUS_FAILED_KEEP"
    state._status_held = (time.monotonic() - 0.01, state._status_held[1])  # its STATUS_FAILED_KEEP is over
    body = authed.get("/api/system/status").json()
    assert body["qbittorrent"] == "ok" and body["qbittorrent_version"] == "v5.1.0"
    assert authed.app.state.cs._status_failures == 0


def test_pt85_readyz_with_a_refused_login_sends_a_login_per_backoff(client: TestClient) -> None:
    asks = _counting(client)
    q = client.app.state.cs.qbit
    q.password, q._logged_in = "not-the-password", False
    started = time.monotonic()
    bodies = _hammer(client, "/readyz", 40)
    allowed = _logins_allowed(time.monotonic() - started)
    logins = asks.paths.count("/api/v2/auth/login")
    assert logins <= allowed, f"{logins} login POSTs for {len(bodies)} /readyz, {allowed} allowed (pt24 t1c: 1,491 in 5 s)"
    assert all(b["qbittorrent"] == "degraded: qBittorrent rejected the configured credentials" for b in bodies)


def test_pt85_a_refused_login_waits_1_2_4_up_to_30_s_and_an_accepted_one_resets_it() -> None:
    logins: list[str] = []
    fake = FakeQbit()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/auth/login":
            logins.append(request.url.path)
        return fake.handler(request)

    async def run() -> list[float]:
        client = qbit.QbitClient("http://qbit.test", "qbit-user", "wrong", transport=httpx.MockTransport(handler))
        waits = []
        try:
            for _ in range(7):
                with pytest.raises(qbit.QbitAuthError, match="rejected the configured credentials"):
                    await client.login()
                waits.append(round(client._login_after - time.monotonic()))
                with pytest.raises(qbit.QbitAuthError, match="rejected the configured credentials"):
                    await client.version()  # within the wait: nothing sent
                client._login_after = 0.0  # the wait is over
            client.password = "qbit-test-password"
            assert await client.version() == "v5.1.0"
            assert client._refusals == 0 and client._refused is None
        finally:
            await client.aclose()
        return waits

    waits = asyncio.run(run())
    assert waits == [1, 2, 4, 8, 16, 30, 30]
    assert len(logins) == 8, "one POST per refusal, none within a wait, and the accepted one"


def test_pt85_a_banned_ip_says_so_through_the_wait() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="Forbidden")

    async def run() -> None:
        client = qbit.QbitClient("http://qbit.test", "u", "p", transport=httpx.MockTransport(handler))
        try:
            for _ in range(2):
                with pytest.raises(qbit.QbitAuthError, match="banned this client IP"):
                    await client.login()
        finally:
            await client.aclose()

    asyncio.run(run())
