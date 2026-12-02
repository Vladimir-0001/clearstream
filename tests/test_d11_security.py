"""Day 11, security follow-up: pentest cycle 11's PT-33 to PT-36 (docs/SECURITY.md "Day 11: PT-33 to PT-36").

1. PT-33: within the move's resend rule the old plain cookie signs in to the moved session, but "sign out everywhere
   else" and the devices list re-hashed the cookie as sent, which names no row after the move: the asking device was
   signed out with the others (rows 2 -> 0) and no device was "this one". ``Session.digest`` is now the row
   ``get_session`` resolved, and the auth routes use it (the sign-out too).
2. PT-34: a film started with the old cookie was owned by sha256(old) (``media._signin``), so no sign-out's
   ``vod.revoke`` named it: its playlist and fragments answered after the sign-out. ``_signin`` is now the resolved row's
   digest (``AuthService.signin_digest``).
3. PT-35: a member who moves his own pre-switch session with a script and never presents the new token kept the old one
   answerable (and tossable at a signed-out family browser) for the whole window. The lost-answer resend now ends
   ``MOVE_RESEND_DAYS`` after the move, and the plain window closes early once no pre-switch session is left to move.
4. PT-36: ``kit.scrub`` kept ``host_move_key`` in sandbox database copies.
"""

from __future__ import annotations

import logging
import sqlite3
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app import security, vod
from app.routers import media
from tests.conftest import ADMIN_PASSWORD
from tests.test_accounts import MEMBER_PASSWORD, create
from tests.test_security_d9 import HOST, HTTPS, PLAIN, TAILNET_HOST, _before_the_switch, _new
from tests.test_security_d10 import _ask, _moved, _vod_session, _who

DAY = 86400.0
RESEND_DAYS = 7  # security.MOVE_RESEND_DAYS (a literal, so the tests fail on 17f19d3 by behaviour, not by name)


def _rows(authed: TestClient, username: str = "admin") -> int:
    with authed.app.state.cs.db.connect() as conn:
        return conn.execute("SELECT count(*) FROM sessions WHERE username = ?", (username,)).fetchone()[0]


def _csrf(authed: TestClient, cookie: str) -> str:
    return _ask(authed.app, "/api/auth/session", cookie).json()["csrf_token"]


def _post(authed: TestClient, path: str, cookie: str, csrf: str):
    return _ask(authed.app, path, cookie, method="POST", Origin=HTTPS, X_CSRF_Token=csrf)


def _request(app, cookie: str) -> Request:
    """A request over https carrying exactly this Cookie header, as a route sees it."""
    return Request({"type": "http", "method": "GET", "scheme": "https", "path": "/api/media", "raw_path": b"/api/media",
                    "query_string": b"", "server": (TAILNET_HOST, 443), "client": ("testclient", 50000), "app": app,
                    "headers": [(b"host", TAILNET_HOST.encode()), (b"cookie", cookie.encode())]})


def _age_move(authed: TestClient, seconds: float, username: str = "admin") -> None:
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE sessions SET moved_at = moved_at - ? WHERE username = ?", (seconds, username))


# ----- 1. PT-33: the resolved row, not a re-hash of the cookie as sent


def test_pt33_sign_out_everywhere_else_with_the_old_cookie_keeps_the_asking_device(authed) -> None:
    old, new, _ = _moved(authed)  # a second tab still on the old cookie, or a browser whose move answer was lost
    other = TestClient(authed.app)
    assert other.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
                      ).status_code == 200  # another device of the account
    assert _rows(authed) == 2
    out = _post(authed, "/api/auth/devices/sign-out-others", f"{PLAIN}={old}", _csrf(authed, f"{PLAIN}={old}"))
    assert out.status_code == 200 and out.json() == {"signed_out": 1}, "before: 2 (the asking device too)"
    assert _rows(authed) == 1, "before: 0"
    assert _who(authed.app, f"{HOST}={new}") == "admin", "the device that asked stays signed in"
    assert other.get("/api/auth/session").json()["authenticated"] is False


def test_pt33_the_devices_list_asked_with_the_old_cookie_names_this_device(authed) -> None:
    old, new, _ = _moved(authed)
    listed = _ask(authed.app, "/api/auth/devices", f"{PLAIN}={old}")
    assert listed.status_code == 200
    assert [d["current"] for d in listed.json()] == [True], "before: [False] (no device was this one)"
    assert [d["current"] for d in _ask(authed.app, "/api/auth/devices", f"{HOST}={new}").json()] == [True]


def test_pt33_the_sign_out_ends_the_row_it_was_let_in_as(authed, monkeypatch) -> None:
    """The server team's ``destroy_session`` finds the moved row from the old token by reading the move key on its own
    connection; when that read finds nothing (its own limit: the very first move landing between), the sign-out ended
    nothing. Now the route also ends ``Session.digest``, the row the request was let in as."""
    old, new, _ = _moved(authed)
    auth = authed.app.state.cs.auth
    csrf = _csrf(authed, f"{PLAIN}={old}")
    real, calls = auth._moved_to, []

    def first_only(conn, token):  # get_session's follow sees the move; destroy_session's own read sees no key
        calls.append(token)
        return real(conn, token) if len(calls) == 1 else None

    monkeypatch.setattr(auth, "_moved_to", first_only)
    assert _post(authed, "/api/auth/logout", f"{PLAIN}={old}", csrf).status_code == 204
    assert len(calls) == 2
    monkeypatch.setattr(auth, "_moved_to", real)
    assert _who(authed.app, f"{HOST}={new}") is None, "before: still admin under the new cookie"
    assert _rows(authed) == 0


def test_pt33_a_session_signed_in_as_host_is_unchanged(authed) -> None:
    """Guard: no move anywhere. The digest is the token's own; sign out everywhere else keeps the asker."""
    signed = _ask(authed.app, "/api/auth/login", method="POST", Origin=HTTPS)
    (_, token, _), = _new(signed)
    session = authed.app.state.cs.auth.get_session(token)
    assert session is not None and session.digest == security._token_digest(token)
    out = _post(authed, "/api/auth/devices/sign-out-others", f"{HOST}={token}", signed.json()["csrf_token"])
    assert out.json() == {"signed_out": 1}  # the http test client's own session
    assert _who(authed.app, f"{HOST}={token}") == "admin"
    assert _post(authed, "/api/auth/logout", f"{HOST}={token}", signed.json()["csrf_token"]).status_code == 204
    assert _who(authed.app, f"{HOST}={token}") is None


# ----- 2. PT-34: a film started with the old cookie is the moved session's


def test_pt34_a_film_started_with_the_old_cookie_ends_at_the_sign_out(authed, tmp_path: Path) -> None:
    old, new, _ = _moved(authed)
    state = authed.app.state.cs
    assert _ask(authed.app, "/api/media", f"{PLAIN}={old}").status_code == 200  # require_session, as the hls route
    owner = media._signin(_request(authed.app, f"{PLAIN}={old}"), state)
    assert owner == security._token_digest(new), "before: sha256(old), which names no session"
    film = _vod_session(tmp_path, owner=owner)
    state.auth.revoke_listeners.append(vod.revoke)
    try:
        assert film.authorized(film.token)
        assert _post(authed, "/api/auth/logout", f"{HOST}={new}", _csrf(authed, f"{HOST}={new}")).status_code == 204
        assert not film.authorized(film.token), "before: its playlist and fragments answered 200 after the sign-out"
    finally:
        vod._sessions.pop(film.id, None)
        state.auth.revoke_listeners.remove(vod.revoke)


def test_pt34_the_resolved_digest_also_after_a_restart_and_unchanged_without_a_move(authed) -> None:
    old, new, _ = _moved(authed)
    cs = authed.app.state.cs
    fresh = security.AuthService(cs.settings, cs.db)  # nothing in memory
    assert fresh.signin_digest(old) == security._token_digest(old), "unknown until a request is let in"
    assert fresh.get_session(old, legacy=True) is not None  # require_session's follow fills it
    assert fresh.signin_digest(old) == security._token_digest(new)
    assert fresh.signin_digest(new) == security._token_digest(new)
    assert media._signin(_request(authed.app, f"{HOST}={new}"), cs) == security._token_digest(new)


# ----- 3. PT-35: the resend's hard end, and the window's early close


def test_pt35_the_lost_answer_resend_ends_days_after_the_move(authed) -> None:
    """The careful member (or a lost answer): the new token is never presented as __Host-."""
    create(authed, "mallory")
    mal = TestClient(authed.app)  # plain http: a plain cs_session, as every pre-switch session had
    assert mal.post("/api/auth/login", json={"username": "mallory", "password": MEMBER_PASSWORD}).status_code == 200
    old = mal.cookies.get(PLAIN)
    _before_the_switch(authed)
    (_, new, _), = _new(_ask(authed.app, "/api/auth/session", f"{PLAIN}={old}"))  # read and thrown away
    auth = authed.app.state.cs.auth
    _age_move(authed, (RESEND_DAYS - 1) * DAY, "mallory")
    resent = _ask(authed.app, "/api/auth/session", f"{PLAIN}={old}")
    assert resent.json()["username"] == "mallory" and [v for _, v, _ in _new(resent)] == [new], "a lost answer"
    _age_move(authed, 2 * DAY, "mallory")  # one day past the hard end
    tossed = _ask(authed.app, "/api/auth/session", f"{PLAIN}={old}")
    assert tossed.json()["authenticated"] is False, "before: mallory, the new token set in the victim's browser"
    assert not _new(tossed)
    assert _ask(authed.app, "/api/media", f"{PLAIN}={old}").status_code == 401, "before: 200"
    assert auth.move_to_host(old) is None, "before: the new token again"
    auth.destroy_session(old)  # the same rule: past it, the old value signs nobody out either
    assert _who(authed.app, f"{HOST}={new}") == "mallory", "the new token still works for whoever holds it"


def test_pt35_the_window_closes_early_once_no_session_from_before_the_switch_is_left(authed, monkeypatch,
                                                                                    caplog) -> None:
    """Production's case: three live pre-switch sessions, none moved yet. Nobody is signed out; the window stays open
    while one of them may still move, and closes once all have moved, been seen as __Host-, and the grace is over."""
    monkeypatch.setattr(security, "LEGACY_RECHECK_SECONDS", 0.0, raising=False)
    create(authed, "mallory")
    create(authed, "trudy")
    plain = {"admin": authed.cookies.get(PLAIN)}
    for name in ("mallory", "trudy"):
        c = TestClient(authed.app)
        assert c.post("/api/auth/login", json={"username": name, "password": MEMBER_PASSWORD}).status_code == 200
        plain[name] = c.cookies.get(PLAIN)
    _before_the_switch(authed)
    auth, db = authed.app.state.cs.auth, authed.app.state.cs.db
    since = float(db.get_setting("host_cookie_since"))

    def window() -> bool:
        with db.connect() as conn:
            return auth._legacy_open(conn, since, time.time())

    assert window(), "three sessions still to move"
    new = {}
    for name, old in plain.items():
        assert _ask(authed.app, "/api/media", f"{PLAIN}={old}").status_code == 200, "the deploy signs nobody out"
        moved = _ask(authed.app, "/api/auth/session", f"{PLAIN}={old}")
        assert moved.json()["username"] == name
        (_, new[name], _), = _new(moved)
        assert _who(authed.app, f"{HOST}={new[name]}") == name  # seen as __Host- (marked)
        assert window(), "the last move's grace (and an unmoved one) keeps it open"
    with caplog.at_level(logging.WARNING, logger="app.security"):
        for name in plain:
            _age_move(authed, security.MOVE_GRACE_SECONDS + 1, name)
        assert not window(), "before: open for the whole 30 days"
        assert not window()
    assert sum("closed early" in r.getMessage() for r in caplog.records) == 1, "said once"
    for name, old in plain.items():
        assert _who(authed.app, f"{PLAIN}={old}") is None
        assert _who(authed.app, f"{HOST}={new[name]}") == name, "nobody signed out"
    # Plain http (the LAN listener) is not the window's.
    lan = TestClient(authed.app).post("/api/auth/login", json={"username": "mallory", "password": MEMBER_PASSWORD})
    assert _ask(authed.app, "/api/media", f"{PLAIN}={lan.cookies.get(PLAIN)}", base="http://testserver"
                ).status_code == 200


def test_pt35_a_lost_answer_keeps_the_window_open_within_the_resend(authed, monkeypatch) -> None:
    """Guard: the last pre-switch session moved but its answer was lost: the window stays open for its resend."""
    monkeypatch.setattr(security, "LEGACY_RECHECK_SECONDS", 0.0, raising=False)
    old, new, _ = _moved(authed)
    _age_move(authed, security.MOVE_GRACE_SECONDS + 1)
    again = _ask(authed.app, "/api/auth/session", f"{PLAIN}={old}")
    assert again.json()["authenticated"] is True and [v for _, v, _ in _new(again)] == [new]
    _age_move(authed, RESEND_DAYS * DAY)
    assert _who(authed.app, f"{PLAIN}={old}") is None


# ----- 4. PT-36: the sandbox copy has no move key


def test_pt35_the_resend_limit_is_the_documented_one() -> None:
    assert security.MOVE_RESEND_DAYS == RESEND_DAYS


def test_pt36_a_scrubbed_copy_keeps_no_move_key(tmp_path: Path) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "sandbox"))
    import kit

    db = tmp_path / "c.sqlite3"
    conn = sqlite3.connect(db)
    key = "6d6164652d7570" * 9  # made up
    conn.executescript("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
                       "CREATE TABLE users (username TEXT PRIMARY KEY, password_hash TEXT NOT NULL);"
                       "CREATE TABLE sessions (token_hash TEXT);"
                       f"INSERT INTO settings VALUES('host_move_key', '{key}');"
                       "INSERT INTO settings VALUES('per_account_data', '1');")
    conn.commit()
    conn.close()
    kit.scrub(db, {"sbx-admin": "a" * 16, "sbx-member": "b" * 16})
    left = dict(sqlite3.connect(db).execute("SELECT key, value FROM settings").fetchall())
    assert "host_move_key" not in left, "before: kept in every sandbox copy"
    assert left["per_account_data"] == "1"
    assert key.encode() not in db.read_bytes(), "not left in a freed page either"
    assert [k for k in left if kit.SECRETISH.search(k)] == ["admin_password_hash"], "only the sandbox's own"


@pytest.fixture(autouse=True)
def _no_film_left():
    yield
    vod._sessions.clear()
