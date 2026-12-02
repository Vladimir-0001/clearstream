"""Day 10, security team: pentest cycle 10's PT-28, PT-30 and PT-32 (docs/SECURITY.md "Day 10: PT-28 to PT-32").

1. PT-28: Starlette's cookie parser ``str.strip()``\\s a name, which also removes a raw NBSP (0xA0) or NEL (0x85)
   byte. Browsers keep it, so another tailnet host's server could set ``\\xa0__Host-cs_session`` with ``Domain=`` and
   the app read it as the ``__Host-`` cookie only this origin can set: a signed-out browser was swapped, a signed-in
   one signed out on every toss. The session names are now matched byte for byte (only ASCII space and tab around).
2. PT-30: a session moved to ``__Host-`` kept its token, so that token still signed a browser in as a lone plain
   ``cs_session`` for the session's whole life. The move now gives it a new token, the plain window ends
   ``LEGACY_COOKIE_DAYS`` after the switch, and the switch is marked at start-up.
3. PT-32: ``vod.park`` awaited the session's clean-up while it was in neither table, so a stop or a sign-out at that
   moment missed it and its playback token revived it afterwards.

Raw bytes: the test client encodes a header as UTF-8 (NBSP becomes C2 A0, which no parser strips), so ``_raw`` turns
the Cookie header back into the latin-1 bytes a browser sends.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import Headers

from app import middleware, security, transcode, vod
from tests.test_accounts import MEMBER_PASSWORD, create
from tests.test_security_d9 import (
    HOST,
    HTTPS,
    LOGIN,
    PLAIN,
    _before_the_switch,
    _deleted,
    _https_token,
    _new,
    _set,
)

NBSP, NEL = "\xa0", "\x85"


def _raw(app):
    """The app, with each Cookie header's text sent as its latin-1 bytes (what a browser puts on the wire)."""
    async def wrapped(scope, receive, send):
        if scope["type"] == "http":
            scope = dict(scope, headers=[(k, v.decode("utf-8").encode("latin-1") if k == b"cookie" else v)
                                         for k, v in scope["headers"]])
        await app(scope, receive, send)
    return wrapped


def _ask(app, path: str, cookie: str | None = None, *, base: str = HTTPS, method: str = "GET", **headers: str):
    """One request with exactly this Cookie header, its characters sent as single bytes."""
    sent = {k.replace("_", "-"): v for k, v in headers.items()}
    if cookie is not None:
        sent["Cookie"] = cookie.encode("utf-8")  # type: ignore[assignment]  # the test client sends it as UTF-8
    body = LOGIN if path == "/api/auth/login" else None
    return TestClient(_raw(app), base_url=base).request(method, path, headers=sent, json=body)


@pytest.fixture
def member_token(authed: TestClient) -> str:
    """The attacker's own live session: a member, signed in over https (its own __Host- cookie)."""
    create(authed, "mallory")
    resp = TestClient(authed.app, base_url=HTTPS).post(
        "/api/auth/login", json={"username": "mallory", "password": MEMBER_PASSWORD}, headers={"Origin": HTTPS})
    assert resp.status_code == 200, resp.text
    (name, token, _), = _new(resp)
    assert name == HOST
    return token


def _who(app, cookie: str) -> str | None:
    me = _ask(app, "/api/auth/session", cookie).json()
    return me.get("username") if me["authenticated"] else None


# ----- 1. PT-28: the session names, byte for byte


@pytest.mark.parametrize("byte", [NBSP, NEL])
def test_pt28_a_raw_nbsp_or_nel_before_the_host_name_is_no_session(authed, member_token, byte) -> None:
    """R1: a signed-out browser holding only the disguised cookie (the attacker's live token) is signed out."""
    for cookie in (f"{byte}{HOST}={member_token}", f"{byte}{HOST}={member_token}{byte}", f" {byte} {HOST}={member_token}"):
        assert _who(authed.app, cookie) is None, "before: the member's account (swap)"
        assert _ask(authed.app, "/api/media", cookie).status_code == 401
    # The same with the plain name, and a byte after or inside the name: never a session name either.
    for cookie in (f"{byte}{PLAIN}={member_token}", f"{HOST}{byte}={member_token}", f"__Host-cs{byte}_session={member_token}"):
        assert _who(authed.app, cookie) is None
    assert authed.app.state.cs.auth.get_session(member_token) is not None, "ignored, so nothing ended"


def test_pt28_beside_the_browsers_own_cookie_the_disguised_one_is_ignored_not_ambiguous(authed, member_token) -> None:
    """R2/R2b: a signed-in browser stays signed in, and neither session ends (before: both, at every toss)."""
    admin = _https_token(authed.app)
    for cookie in (f"{HOST}={admin}; {NBSP}{HOST}={member_token}", f"{NBSP}{HOST}=madeupA1; {HOST}={admin}",
                   f"{HOST}={admin}; {NEL}{HOST}={member_token}"):
        resp = _ask(authed.app, "/api/auth/session", cookie)
        assert resp.json()["username"] == "admin", "before: signed out (two __Host- values)"
        assert not _set(resp), "no deletions: no plain cookie came, and the disguised one is nobody's"
        assert _ask(authed.app, "/api/admin/accounts", cookie).status_code == 200
    auth = authed.app.state.cs.auth
    assert auth.get_session(admin) is not None and auth.get_session(member_token) is not None, "before: both ended"


def test_pt28_the_production_probe_gets_no_deletions(authed) -> None:
    """Cycle 10's production check: ``\\xa0__Host-…=A; cs_session=C`` was read as a __Host- cookie beside a plain one,
    so the answer deleted the plain one (84 Set-Cookie). Now it is a lone plain cookie, refused as before (made up)."""
    resp = _ask(authed.app, "/api/auth/session", f"{NBSP}{HOST}=madeupA1; {PLAIN}=madeupC3")
    assert resp.json()["authenticated"] is False
    assert not _deleted(resp), "before: 21 plain deletions here (84 through Tailscale Serve's names)"
    utf8 = _ask(authed.app, "/api/auth/session", f"Â {HOST}=madeupA1; {PLAIN}=madeupC3")  # C2 A0: control
    assert not _deleted(utf8)


def test_pt28_ascii_spaces_and_tabs_and_other_cookies_still_read_as_before(authed) -> None:
    admin = _https_token(authed.app)
    for cookie in (f"{HOST}={admin}", f" {HOST} = {admin} ", f"\t{HOST}={admin}\t", f"a=1;{HOST}={admin};b=2",
                   f'{HOST}="{admin}"', f"_ga=GA1.2; __cf_bm=x{NBSP}y; {HOST}={admin}"):
        assert _who(authed.app, cookie) == "admin", cookie
    # Two Cookie headers (HTTP/2 may split them): both are read, as before.
    headers = Headers(raw=[(b"cookie", b"a=1"), (b"cookie", f"{HOST}={admin}".encode())])
    assert middleware.session_cookies(headers, HOST) == [admin]


def test_pt28_no_byte_outside_ascii_spaces_and_tabs_joins_a_session_name() -> None:
    odd = [chr(b) for b in (*range(0x00, 0x20), 0x7F, *range(0x80, 0x100)) if b != 0x09]
    for ch in odd:
        for raw in (f"{ch}{HOST}=v", f"{HOST}{ch}=v", f"{ch}{PLAIN}=v", f"={ch}{HOST}=v"):
            headers = Headers(raw=[(b"cookie", f"{HOST}=mine; {raw}".encode("latin-1"))])
            assert middleware.session_cookies(headers, HOST) == ["mine"], repr(raw)
            assert middleware.session_cookies(headers, PLAIN) == [], repr(raw)
    assert sum(middleware.disguised_session_cookies(
        Headers(raw=[(b"cookie", f"{ch}{HOST}=v".encode("latin-1"))]), PLAIN) for ch in odd) == 10  # what str.strip
    # strips besides space and tab (LF, VT, FF, CR, 0x1C-0x1F, NEL, NBSP): each read as the session name before


def test_pt28_the_disguised_cookie_is_logged_at_most_once_a_minute(authed, caplog, monkeypatch) -> None:
    monkeypatch.setattr(middleware, "_beside_logged", [float("-inf")] * 3)
    with caplog.at_level(logging.WARNING, logger="app.middleware"):
        for _ in range(3):
            _ask(authed.app, "/api/auth/session", f"{NBSP}{HOST}=madeup")
    lines = [r for r in caplog.records if "non-ASCII or control byte" in r.getMessage()]
    assert len(lines) == 1, "before: no line (the cookie was read as the session)"


# ----- 2. PT-30: the move to __Host- under a new token, and an end to the plain window


def _moved(authed: TestClient, monkeypatch=None) -> tuple[str, str, object]:
    """A family browser's session from before the switch (plain cookie), moved by its /api/auth/session."""
    old = authed.cookies.get(PLAIN)
    _before_the_switch(authed)
    before = authed.get("/api/auth/session").json()  # the http client's own view (csrf token)
    resp = _ask(authed.app, "/api/auth/session", f"{PLAIN}={old}")
    assert resp.json()["authenticated"] is True
    (name, new, attrs), = _new(resp)
    assert name == HOST and {"secure", "httponly"} <= set(attrs)
    assert ("/", None) in _deleted(resp) and ("/", "example.ts.net") in _deleted(resp), "the old one goes"
    assert resp.json()["csrf_token"] == before["csrf_token"], "the same session: the page's CSRF token still works"
    return old, new, resp


def test_pt30_a_moved_session_gets_a_new_token_and_the_old_one_names_nothing(authed, monkeypatch) -> None:
    old, new, _ = _moved(authed)
    assert new != old, "before: the same token under the new name"
    auth = authed.app.state.cs.auth
    assert _who(authed.app, f"{HOST}={new}") == "admin"
    assert auth.get_session(old) is None and auth.get_session(old, legacy=True) is not None, "the grace (60 s)"
    # L1: the member tosses the old value (a static page, Domain=) at a signed-out browser: nobody once the grace is
    # over (day 10 review: within it, the same new token for the same old one: tests/test_d10_review_security.py).
    monkeypatch.setattr(security, "MOVE_GRACE_SECONDS", 0.0)
    assert _who(authed.app, f"{PLAIN}={old}") is None, "before: admin (moved again, into the victim's browser)"
    assert _ask(authed.app, "/api/media", f"{PLAIN}={old}").status_code == 401, "before: 200 for 180 days"
    # One session, the same row: the account's sign-ins list shows it once, as the current one under its new cookie.
    listed = auth.list_sessions("admin", new)
    assert sum(1 for s in listed if s["current"]) == 1
    assert _ask(authed.app, "/api/auth/session", f"{HOST}={new}").json()["csrf_token"]


def test_pt30_requests_under_way_with_the_old_cookie_keep_working_but_are_never_moved_again(authed) -> None:
    """The boot prefetch, Android's parallel start, a second tab: sent with the old cookie before the answer landed."""
    old, new, _ = _moved(authed)
    assert _ask(authed.app, "/api/media", f"{PLAIN}={old}").status_code == 200, "a request already under way"
    again = _ask(authed.app, "/api/auth/session", f"{PLAIN}={old}")
    # Day 10 review (P2, P3): not moved again, but the same new token sent again (it was signed out here before).
    assert [(n, v) for n, v, _ in _new(again)] == [(HOST, new)], "never a second, different token"
    assert _who(authed.app, f"{HOST}={new}") == "admin"


def test_pt30_the_plain_window_ends_and_the_switch_is_marked_at_start_up(client: TestClient, monkeypatch) -> None:
    db = client.app.state.cs.db
    assert db.get_setting("host_cookie_since") is not None, "before: only at the first sign-in"
    signed = client.post("/api/auth/login", json=LOGIN)
    old = signed.cookies.get(PLAIN)
    auth = client.app.state.cs.auth
    with db.connect() as conn:  # signed in before the switch, the switch 31 days ago (a 90-day app session's case)
        conn.execute("UPDATE settings SET value = ? WHERE key = 'host_cookie_since'", (repr(time.time() - 31 * 86400),))
        conn.execute("UPDATE sessions SET created_at = ?", (time.time() - 40 * 86400,))
    assert _ask(client.app, "/api/media", f"{PLAIN}={old}").status_code == 401, "before: 200"
    assert auth.get_session(old, legacy=True) is None
    assert _ask(client.app, "/api/media", f"{PLAIN}={old}", base="http://testserver").status_code == 200, "plain http"
    assert auth._live([security._token_digest(old)], legacy=True) == {security._token_digest(old): False}, "settling"
    with db.connect() as conn:
        conn.execute("UPDATE settings SET value = ? WHERE key = 'host_cookie_since'", (repr(time.time() - 29 * 86400),))
    assert auth.get_session(old, legacy=True) is not None, "inside the window, as day 9"
    assert _ask(client.app, "/api/media", f"{PLAIN}={old}").status_code == 200


def test_pt30_a_busy_database_moves_nothing_and_sets_no_cookie(authed, monkeypatch) -> None:
    old = authed.cookies.get(PLAIN)
    _before_the_switch(authed)
    monkeypatch.setattr(security, "SETTLE_WAIT_MS", 50)
    path = authed.app.state.cs.settings.db_path
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    try:
        resp = _ask(authed.app, "/api/auth/session", f"{PLAIN}={old}")
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert resp.json()["authenticated"] is True
    assert not _new(resp), "no __Host- cookie with the old token (day 9's move), none with an unwritten one"
    moved = _ask(authed.app, "/api/auth/session", f"{PLAIN}={old}")
    (name, new, _), = _new(moved)
    assert name == HOST and new != old, "the next start moves it"


def test_pt30_the_moved_sessions_playback_tokens_end_with_the_old_token(authed) -> None:
    ended: list[set[str] | None] = []
    authed.app.state.cs.auth.revoke_listeners.append(ended.append)
    old, _, _ = _moved(authed)
    assert ended == [{security._token_digest(old)}]


# ----- 3. PT-32: a park that overlaps a stop or a sign-out


def _vod_session(root: Path, owner: str = "phone") -> vod.VodSession:
    session = vod.VodSession(secrets.token_hex(12), root / "film.mkv", {"copy_video": False}, 0, root,
                             (0.0, 6.0, 12.0, 18.0), 0.0, (0.0, 6.0, 12.0), owner=owner, account="ellis")
    vod._sessions[session.id] = session
    return session


@pytest.fixture
def slow_end(monkeypatch, fresh_playback):
    """``_end`` held in its first await (the encoder's stop, a disk stall's rmtree) until ``go`` is set."""
    go = asyncio.Event()

    async def held(_session):
        await go.wait()

    monkeypatch.setattr(vod, "_stop_run", held)
    yield go
    vod._sessions.clear()
    vod._parked.clear()
    vod._reaper = None


@pytest.mark.anyio
@pytest.mark.parametrize("racer", ["stop", "revoke"])
async def test_pt32_a_stop_or_a_sign_out_during_the_park_wins(anyio_backend, tmp_path: Path, slow_end, racer) -> None:
    session = _vod_session(tmp_path)
    parking = asyncio.create_task(vod.park(session.id))
    await asyncio.sleep(0)
    assert vod.get(session.id) is None
    assert vod.revive(session.id, token=session.token) is None, "not revivable while its files go"
    if racer == "stop":
        await vod.stop(session.id)  # the player's DELETE beside its pagehide park
    else:
        vod.revoke({"phone"})  # an administrator's "sign out", an account disabled
    slow_end.set()
    assert await parking is False
    assert vod.parked(session.id) is None, "before: parked, with a live token"
    assert vod.revive(session.id, token=session.token) is None and vod.revive(session.id, account="ellis") is None


@pytest.mark.anyio
async def test_pt32_a_park_nothing_raced_still_parks_and_revives(anyio_backend, tmp_path: Path, slow_end) -> None:
    session, other = _vod_session(tmp_path), _vod_session(tmp_path, owner="laptop")
    parking = asyncio.create_task(vod.park(session.id))
    await asyncio.sleep(0)
    vod.revoke({"laptop"})  # another sign-in's revoke doesn't touch it
    slow_end.set()
    assert await parking is True
    parked = vod.parked(session.id)
    assert parked is not None and parked.expires > time.monotonic(), "its own expiry back"
    assert parked.authorized(session.token)
    revived = vod.revive(session.id, token=session.token)
    assert revived is not None and vod.get(session.id) is revived
    assert other.expires == 0.0
    assert transcode  # imported for the fixture's playback reset
