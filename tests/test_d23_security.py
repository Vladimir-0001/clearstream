"""Day 23 security (docs/SECURITY.md "Day 23: security"): pentest 23's PT-79 to PT-82.

PT-80: a Host with a stray bracket gets 400 before the app (it made request.url raise: a 500 and two tracebacks).
PT-79: the administrator's TV reads only its own account's event-HLS files, as every other route already answered.
PT-82: /readyz shares the status answer's one qBittorrent ask and asks nothing while the breaker is open. PT-81: a
joiner's claim on a dead magnet dates from its first join, so re-pasting doesn't hold it for good."""

from __future__ import annotations

import asyncio
import logging
import time
from threading import Event

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from app import qbit, serve, transcode
from app.routers import media, system, torrents
from app.security import MEMBER_VIEW
from tests import test_local_index, test_watch_pack_episode
from tests.test_accounts import create, member
from tests.test_d18_security import _magnet, _until, pack  # noqa: F401 - fixture
from tests.test_d20_pt68 import _digest, _waiting
from tests.test_d21_security import PUBLIC, app, https, link, phone_signed_in  # noqa: F401 - fixture
from tests.test_d22_pt73 import _dead, _expired, _short
from tests.test_d22_security import MEMBER_PASSWORD, _door, _signs_in, lan_app  # noqa: F401 - fixture

net, show, fake_qbit = test_local_index.net, test_watch_pack_episode.show, test_watch_pack_episode.fake_qbit

# ----- PT-80: a malformed Host gets 400 before the app

BAD_HOSTS = ["[::1]x", "[", "]", "a[b", "[::1", "[zz]", "[192.168.1.12]", "[::1]:x", "[::1]]"]  # "[]", "[v1.x]": 421


@pytest.mark.parametrize("host", BAD_HOSTS)
def test_pt80_a_malformed_host_gets_400_on_the_lan_port_and_writes_no_error(lan_app, host: str, caplog) -> None:  # noqa: F811
    caplog.set_level(logging.INFO)
    tv = _door(lan_app, host)
    resp = tv.get("/api/auth/session")
    assert resp.status_code == 400, f"was {resp.status_code} (pt23 t1g_bad_host.out: 500 and a 6 KB traceback)"
    assert resp.text == serve.BAD_HOST.decode()
    assert tv.post("/api/auth/login", json={"username": "rowan", "password": MEMBER_PASSWORD}).status_code == 400
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING], "a refusal writes no line"


@pytest.mark.parametrize("host", ["[::1]x", "[", "a[b", "[]"])
def test_pt80_the_https_door_refuses_it_too(lan_app, host: str) -> None:  # noqa: F811
    proxied = serve.ProxyPortOnly(lan_app, trusted=["127.0.0.1"], proxy_port=8000, allow=["192.168.1.0/24"], hosts=[])
    door = TestClient(proxied, base_url="http://nas.example.ts.net:8000", client=("127.0.0.1", 1))
    door.headers["Host"] = host
    assert door.get("/api/auth/session").status_code == 400
    del door.headers["Host"]
    assert door.get("/api/auth/session").status_code == 200


@pytest.mark.parametrize("host", ["192.168.1.12:8002", "192.168.1.12", "[::1]:8002", "[::ffff:192.168.1.12]", "[::1]",
                                  "localhost:8002", "nas.local:8002", "nas.LOCAL.:8002"])
def test_pt80_the_lan_ports_own_names_are_still_answered(lan_app, host: str) -> None:  # noqa: F811
    assert _signs_in(_door(lan_app, host)) == 200, "the Samsung TV's http://192.168.1.12:8002 and every own name"


def test_pt80_a_public_name_still_gets_421_first(lan_app) -> None:  # noqa: F811
    assert _signs_in(_door(lan_app, "rebind.attacker.example:8002")) == 421  # PT-77, unchanged
    assert _signs_in(_door(lan_app, "rebind.attacker.example[:8002")) == 421


def test_pt80_well_formed_host() -> None:
    for good in ["192.168.1.12:8002", "[::1]:8002", "[fe80::1%eth0]", "nas.local", ":8002", "", "a:",
                 "nas.example.ts.net"]:
        assert serve.well_formed_host(good), good
    for bad in [*BAD_HOSTS, "[]", "[v1.x]", "a:b:c", "192.168.1.12:80:80", "a]b", "[::1]x:80", "a:8002²"]:
        assert not serve.well_formed_host(bad), bad


def test_pt80_the_access_line_reads_the_scope_not_request_url(lan_app) -> None:  # noqa: F811
    """Without app/serve.py in front (tests, uvicorn by hand), RequestContextMiddleware no longer builds request.url,
    so a malformed Host can't make it raise (was: ValueError("Invalid IPv6 URL") in its ``finally``)."""
    bare = TestClient(lan_app)
    bare.headers["Host"] = "[::1]x"
    resp = bare.get("/healthz")
    assert resp.status_code == 200 and resp.headers["X-Request-ID"]


# ----- PT-79: the administrator's TV reads only its own account's HLS files


def _hls_request(sid: str, tv: TestClient | None = None, *, bearer: str = "") -> Request:
    headers = [(b"host", PUBLIC.removeprefix("https://").encode())]
    if bearer:
        headers.append((b"authorization", f"Bearer {bearer}".encode()))
    elif tv is not None:
        headers.append((b"cookie", f"__Host-cs_session={tv.cookies.get('__Host-cs_session')}".encode()))
    return Request({"type": "http", "scheme": "https", "method": "GET", "path": f"/api/media/hls/{sid}/index.m3u8",
                    "query_string": b"", "client": ("100.64.1.9", 1), "server": ("nas", 443),
                    "headers": headers})


def _reads(sid: str, request: Request, state) -> bool:
    try:
        media._hls_access(sid, request, state)
    except HTTPException as exc:
        assert exc.status_code == 404 and exc.detail == media.ENDED
        return False
    return True


@pytest.mark.usefixtures("fresh_playback")
def test_pt79_the_administrators_tv_cant_read_another_accounts_hls_files(app) -> None:  # noqa: F811
    state = app.state.cs
    phone = phone_signed_in(app)
    tv = https(app, "100.64.1.9")
    assert link(phone, tv)["username"] == "admin"
    bearer = link(phone, https(app, "100.64.1.8"), token=True)["token"]
    transcode.remember_ended("brothers-session-0000001", "rowan")
    transcode.remember_ended("admins-own-session-00001", "admin")
    media._hls_authorized.clear()
    for _ in range(2):  # the sign-in check, then HLS_AUTH_TTL's trusted entry
        assert not _reads("brothers-session-0000001", _hls_request("brothers-session-0000001", tv), state), \
            "was 200 (pt23 t1e_admin_tv_hls.out: 412,962 bytes of a member's film)"
        assert not _reads("brothers-session-0000001", _hls_request("brothers-session-0000001", bearer=bearer), state)
        assert _reads("admins-own-session-00001", _hls_request("admins-own-session-00001", tv), state)
        # The administrator's phone and browser still read every account's (day 10, PT-31).
        assert _reads("brothers-session-0000001", _hls_request("brothers-session-0000001", phone), state)
        assert MEMBER_VIEW.get() is None, "the member view stays in the check"
    assert len(media._hls_authorized) == 3


@pytest.mark.usefixtures("fresh_playback")
def test_pt79_a_members_own_and_the_lan_port(app) -> None:  # noqa: F811
    state = app.state.cs
    rowan = phone_signed_in(app, "rowan", MEMBER_PASSWORD)
    transcode.remember_ended("brothers-session-0000001", "rowan")
    transcode.remember_ended("admins-own-session-00001", "admin")
    assert _reads("brothers-session-0000001", _hls_request("brothers-session-0000001", rowan), state)
    assert not _reads("admins-own-session-00001", _hls_request("admins-own-session-00001", rowan), state)
    # The administrator's phone on the LAN port: a member's screen there (deps._administers), entry or none.
    phone = phone_signed_in(app)
    media._hls_authorized.clear()
    assert _reads("brothers-session-0000001", _hls_request("brothers-session-0000001", phone), state)
    lan = _hls_request("brothers-session-0000001", phone)
    lan.scope[serve.LISTENER_KEY] = "direct"
    assert not _reads("brothers-session-0000001", lan, state)


# ----- PT-82: /readyz shares one qBittorrent ask and takes no trial call


def test_pt82_a_readyz_flood_during_a_stall_makes_one_qbittorrent_ask(client, monkeypatch) -> None:
    state = client.app.state.cs
    asks: list[float] = []

    async def version() -> str:
        asks.append(time.monotonic())
        await asyncio.sleep(30)  # qBittorrent paused
        return "v5.1.0"

    monkeypatch.setattr(state.qbit, "version", version)
    monkeypatch.setattr(system, "STATUS_QBIT_WAIT", 0.2)

    async def flood() -> list[object]:
        answers = await asyncio.wait_for(asyncio.gather(*(system.readyz(state) for _ in range(50))), 5)
        state.__dict__.pop("_status_qbit").cancel()
        return answers

    answers = asyncio.run(flood())
    assert len(asks) == 1, f"{len(asks)} asks (pt23 t2c_breaker.out: one per request, 837 in 12 s)"
    assert {a.status_code for a in answers} == {200}
    assert b'"qbittorrent":"degraded: qBittorrent is slow to answer"' in answers[0].body


def test_pt82_readyz_takes_no_breaker_trial(authed, fake_qbit, monkeypatch) -> None:
    import httpx

    state = authed.app.state.cs
    monkeypatch.setattr(qbit, "BREAKER_TRIAL_SECONDS", 0.0)  # every call a trial while the breaker is open
    fake_qbit.fail_with = httpx.ConnectError("connection refused")
    assert authed.get("/api/torrents").status_code == 503  # the breaker trips
    tried = state.qbit._tried_at
    assert time.monotonic() < state.qbit._down_until
    anyone = TestClient(authed.app)
    bodies = [anyone.get("/readyz").json() for _ in range(20)]
    assert state.qbit._tried_at == tried, "a /readyz took the breaker's trial call (pt23 t2c: 503 for 3.3 s after)"
    assert all(b["status"] == "ready" and b["qbittorrent"] == "degraded: qBittorrent is not responding"
               for b in bodies)
    fake_qbit.fail_with = None
    torrents.invalidate_downloads_view()
    assert authed.get("/api/torrents").status_code == 200, "the trial is still a member's"
    assert anyone.get("/readyz").json()["qbittorrent"] == "ok"


# ----- PT-81: a joiner's re-pastes don't renew the claim


def _removed_at(state, username: str, h: str) -> float:
    """When the app wrote ``username``'s removal notice (wall time, the clock its claims are dated on)."""
    with state.db.connect() as conn:
        return conn.execute("SELECT MIN(created_at) FROM audit WHERE action=? AND username=? AND target=?",
                            (torrents.EXPIRED_MAGNET, username, h.lower())).fetchone()[0]


def test_pt81_rejoining_doesnt_hold_a_dead_magnet_past_one_wait_from_the_first_join(pack, fake_qbit, monkeypatch,  # noqa: F811
                                                                                     authed) -> None:
    rowan, state = pack["member"], pack["state"]
    create(authed, "sister")
    sister = member(authed, "sister")
    _short(monkeypatch, 1.0)
    monkeypatch.setattr(torrents, "GUARD_CAP", 1)
    h = _digest(0x8100)
    assert _magnet(rowan, h, "Dead.Lock").status_code == 201
    _dead(fake_qbit, h, "Dead.Lock")
    state.qbit._read_cache.clear()
    time.sleep(0.3)
    assert _magnet(sister, h, "Dead.Lock").json()["joined"] is True
    joined = time.monotonic()
    claimants, claimed = torrents._wanted_by_others(state, h, "rowan")
    assert claimants == {"sister"} and claimed > 0, "her join is a claim"
    # Day 39 (KNOWN-FLAKES): the guard counts its wait in polls, so on a CPU-capped, loaded run it ends later than
    # 1.0 s of wall time (a 3.0 s cap failed once, nothing expired yet). The cap below bounds the failure only; that
    # her re-pastes don't renew her claim is checked on the claim itself, which no wall clock can make flaky.
    while ("rowan", h) not in _expired(state) and time.monotonic() - joined < 30.0:
        time.sleep(0.25)
        if ("rowan", h) not in _expired(state):
            _magnet(sister, h, "Dead.Lock")  # she pastes it again and again
            others, newest = torrents._wanted_by_others(state, h, "rowan")
            # Day 50: her claim never vanishes either (an empty answer would let the guard remove it at the adder's
            # own wait's end, 0.7 s after her join, which the timing below catches too).
            assert others == {"sister"} and newest == claimed, "her re-paste renewed or lost her claim (PT-81)"
    assert ("rowan", h) in _expired(state), "held while she re-pastes (pt23 probe D: 3/3 held, rowan 429)"
    # Day 50 (lead 12-28, 0.77 s once at load 20): timed from her join's own row to the removal's own row, both written
    # by the app on one clock. `joined` above is read when her answer is back, which at load 20 can be a quarter second
    # after the row it claims from, so it started the clock late and read an early removal where there was none.
    # Stricter than before (1.0 s, not 0.9): the guard removes only when a whole METADATA_WAIT has passed since her claim.
    gone = _removed_at(state, "rowan", h) - claimed
    assert gone >= torrents.METADATA_WAIT, f"removed {gone:.2f} s after her first join, before one METADATA_WAIT (1.0 s)"
    # Each claimant's audit write commits separately. Member B's notice can precede member S's; the guard ends only
    # after both writes, so wait for that completed state before checking every claimant (CI 3819 / job 4260).
    assert _until(lambda: _waiting(state, "rowan") == 0, 5), "rowan's cap is free"
    assert ("sister", h) in _expired(state), "each claimant told NEVER_FOUND (the day-22 review fix)"
    assert _magnet(rowan, _digest(0x81FF), "Brothers.Next.Film").status_code == 201, "was 429"


def test_pt81_rejoining_waits_for_completed_notifications(pack, fake_qbit, monkeypatch, authed) -> None:  # noqa: F811
    """Hold member S's audit write after member B's commits: the rejoining check must await the guard's completion."""
    held, release = Event(), Event()
    record, waiting = torrents.record, _waiting
    observed: list[bool] = []

    def record_with_gap(db, username, action, target, detail):
        if username == "sister" and action == torrents.EXPIRED_MAGNET:
            held.set()
            # Released by the completed-state check below, or by the finally on any failure. Not a wall clock: on a
            # loaded host 5 s ran out before the main thread reached that check, which then saw no waiter (#62).
            release.wait()
        return record(db, username, action, target, detail)

    def waiting_with_gap(state, username):
        if held.is_set() and not release.is_set():
            h = _digest(0x8100)
            assert ("rowan", h) in _expired(state)
            assert ("sister", h) not in _expired(state)
            assert waiting(state, username) == 1, "the guard still holds the cap during notification"
            observed.append(True)
            release.set()
        return waiting(state, username)

    monkeypatch.setattr(torrents, "record", record_with_gap)
    monkeypatch.setitem(globals(), "_waiting", waiting_with_gap)
    try:
        test_pt81_rejoining_doesnt_hold_a_dead_magnet_past_one_wait_from_the_first_join(
            pack, fake_qbit, monkeypatch, authed)
        assert observed == [True], "the completed-state check crossed the held notification"
    finally:
        release.set()  # a failed assertion must not leave the executor's audit write held at teardown
