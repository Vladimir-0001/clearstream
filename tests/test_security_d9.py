"""Day 9, security team (docs/SECURITY.md "Day 9: security").

1. A ``__Host-cs_session`` cookie over https. A browser refuses a ``__Host-`` cookie with a ``Domain`` or from another
   host, so a page elsewhere on the tailnet (ts.net is a public suffix) can no longer toss one: PT-20's S1 (a second
   cookie beside a signed-in browser's) and S5 (a cookie for a signed-out browser). One ``__Host-`` cookie wins over a
   plain ``cs_session`` beside it, which is deleted. A lone plain one over https counts only for a session signed in
   before the switch, and moves to the new name at the next ``/api/auth/session``. Plain http keeps ``cs_session``.
2. The plain-HTTP LAN listener, where browsers send no Fetch Metadata: a browser's cookie request to /api/ must show
   this origin's ``Origin`` or ``Referer`` (the app's pages send their own: ``Referrer-Policy: same-origin``).
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from tests.conftest import ADMIN_PASSWORD
from tests.test_accounts import create, member
from tests.test_device_signin import start, tv  # noqa: F401 - shared fixture

LOGIN = {"username": "admin", "password": ADMIN_PASSWORD}
TAILNET_HOST = "nas.example.ts.net"
HTTPS = f"https://{TAILNET_HOST}"
HOST, PLAIN = "__Host-cs_session", "cs_session"
CHROME = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 "
          "Safari/537.36")


def _ask(app, path: str, cookie: str | None = None, *, base: str = HTTPS, method: str = "GET",
         client: tuple[str, int] = ("testclient", 50000), **headers: str):
    """One request with exactly this Cookie header (a fresh client: no jar carries anything over)."""
    sent = {k.replace("_", "-"): v for k, v in headers.items()}
    if cookie is not None:
        sent["Cookie"] = cookie
    body = LOGIN if path == "/api/auth/login" else None
    return TestClient(app, base_url=base, client=client).request(method, path, headers=sent, json=body)


def _set(resp) -> list[tuple[str, str, dict[str, str]]]:
    """(name, value, lower-case attributes) of each Set-Cookie of the answer."""
    out = []
    for line in resp.headers.get_list("set-cookie"):
        pair, *attrs = [part.strip() for part in line.split(";")]
        name, _, value = pair.partition("=")
        out.append((name, value, {a.split("=", 1)[0].lower(): [*a.split("=", 1), ""][1] for a in attrs}))
    return out


def _new(resp) -> list[tuple[str, str, dict[str, str]]]:
    return [c for c in _set(resp) if c[1] not in ("", '""') and c[2].get("max-age") != "0"]


def _deleted(resp, name: str = PLAIN) -> set[tuple[str, str | None]]:
    return {(a.get("path", ""), a.get("domain")) for n, v, a in _set(resp) if n == name and a.get("max-age") == "0"}


def _https_token(app) -> str:
    signed = _ask(app, "/api/auth/login", method="POST", Origin=HTTPS)
    assert signed.status_code == 200, signed.text
    (cookie,) = _new(signed)
    assert cookie[0] == HOST, "before: cs_session"
    return cookie[1]


@pytest.fixture
def plain_member(authed: TestClient) -> str:
    """A member's session token, signed in after the switch (the page's own account, PT-20)."""
    create(authed)
    token = member(authed).cookies.get(PLAIN)
    assert token
    return token


def _before_the_switch(authed: TestClient) -> None:
    """Every session so far counts as signed in before the __Host- switch (a deploy of this code)."""
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE settings SET value = ? WHERE key = 'host_cookie_since'", (repr(time.time() + 3600),))


# ----- 1. the __Host- cookie


def test_https_sign_in_sets_a_host_cookie_and_plain_http_keeps_the_plain_one(authed: TestClient) -> None:
    signed = _ask(authed.app, "/api/auth/login", method="POST", Origin=HTTPS)
    (name, token, attrs), = _new(signed)
    assert name == HOST, "before: cs_session"
    assert {"secure", "httponly"} <= set(attrs) and attrs["path"] == "/" and "domain" not in attrs
    assert attrs["samesite"].lower() == "strict" and int(attrs["max-age"]) > 0
    me = _ask(authed.app, "/api/auth/session", f"{HOST}={token}").json()
    assert me["authenticated"] is True and me["username"] == "admin"
    # Plain http (the LAN listener, a dev server): a browser takes no Secure cookie there, so the plain name stays.
    lan = _ask(authed.app, "/api/auth/login", base="http://testserver", method="POST")
    assert [(n, "secure" in a) for n, _, a in _new(lan)] == [(PLAIN, False)]
    # The TV page's code sign-in sets the same cookie as a password sign-in.
    tv_page = TestClient(authed.app, base_url=HTTPS)
    d = start(tv_page)
    assert authed.post("/api/auth/device/approve", json={"user_code": d["user_code"]}).status_code == 200
    polled = tv_page.post("/api/auth/device/poll", json={"device_code": d["device_code"]}, headers={"Origin": HTTPS})
    assert [n for n, _, _ in _new(polled)] == [HOST]
    assert tv_page.get("/api/auth/session").json()["authenticated"] is True, "the browser's jar sends it back"


def test_s1_a_tossed_plain_cookie_beside_the_host_cookie_is_ignored_and_deleted(authed, plain_member) -> None:
    admin = _https_token(authed.app)
    for cookie in (f"{HOST}={admin}; {PLAIN}={plain_member}", f"{PLAIN}={plain_member}; {HOST}={admin}"):
        resp = _ask(authed.app, "/api/auth/session", cookie)
        assert resp.json()["username"] == "admin", "before: the member's (the only cs_session it read)"
        assert _ask(authed.app, "/api/admin/accounts", cookie).status_code == 200
        deleted = _deleted(resp)
        for domain in (None, TAILNET_HOST, "example.ts.net"):  # host-only and both Domain= variants, at "/"
            assert ("/", domain) in deleted, domain
        assert not _deleted(resp, HOST), "the browser's own cookie stays"
        assert all("secure" in a for _, _, a in _set(resp))


def test_s5_a_tossed_plain_cookie_alone_signs_nobody_in_over_https(authed, plain_member) -> None:
    tossed = f"{PLAIN}={plain_member}"
    assert _ask(authed.app, "/api/auth/session", tossed).json()["authenticated"] is False, "before: the member"
    assert _ask(authed.app, "/api/media", tossed).status_code == 401
    # Plain http (TVs on the LAN, a dev server) is as before: the plain cookie is the only one there.
    assert _ask(authed.app, "/api/media", tossed, base="http://testserver").status_code == 200
    # Two __Host- cookies (no browser holds two: one name, host and path) are no session either.
    admin = _https_token(authed.app)
    two = _ask(authed.app, "/api/auth/session", f"{HOST}={admin}; {HOST}={plain_member}")
    assert two.json()["authenticated"] is False


def test_pt24_a_copy_the_deletions_cant_reach_neither_swaps_nor_locks_the_browser_out(authed, plain_member) -> None:
    """Pentest cycle 9, PT-24: a nameless (``=cs_session=<token>``) or ``Partitioned`` cookie arrives as
    ``cs_session=<token>`` and survives every deletion. Day 8 signed the request out and deleted the browser's own
    cookie, so the next request was the attacker's (swap), and every sign-in after that was signed out again (loop)."""
    tossed = f"{PLAIN}={plain_member}"  # stays in the browser whatever the answers delete
    # Signed out, holding only it: nobody (not the attacker's account); one sign-in, and it stays signed in.
    assert _ask(authed.app, "/api/auth/session", tossed).json()["authenticated"] is False
    signed = _ask(authed.app, "/api/auth/login", tossed, method="POST", Origin=HTTPS)
    (_, mine, _), = _new(signed)
    for _ in range(3):
        again = _ask(authed.app, "/api/auth/session", f"{HOST}={mine}; {tossed}")
        assert again.json()["username"] == "admin", "before: signed out at every request (the loop)"
        assert not _deleted(again, HOST)
    # Two __Host- values (a same-host page's Partitioned one beside the browser's): the answer never deletes the
    # __Host- name, so it can't remove the browser's own and leave the page's (no swap). Day 9 follow-up (PT-24, tests/
    # test_security_d9b.py): this one is a dead leftover of this browser's own sign-in, so the live one is used.
    two = _ask(authed.app, "/api/auth/session", f"{HOST}={mine}; {HOST}={plain_member}")
    assert two.json()["username"] == "admin" and not _deleted(two, HOST)


def test_a_session_from_before_the_switch_keeps_working_and_moves_to_the_host_cookie(authed) -> None:
    old = authed.cookies.get(PLAIN)  # signed in over http, as every family browser is today
    _before_the_switch(authed)
    assert _ask(authed.app, "/api/media", f"{PLAIN}={old}").status_code == 200
    moved = _ask(authed.app, "/api/auth/session", f"{PLAIN}={old}")
    assert moved.json()["authenticated"] is True
    (name, new), = [(n, v) for n, v, _ in _new(moved)]
    assert name == HOST, "before: no __Host- cookie"
    assert new != old, "day 10 (PT-30, tests/test_security_d10.py): the move gives the session a new token"
    assert ("/", None) in _deleted(moved) and ("/", "example.ts.net") in _deleted(moved)
    assert _ask(authed.app, "/api/auth/session", f"{HOST}={new}").json()["username"] == "admin"
    # The switch is marked once (day 10: at start-up); a later sign-in keeps the mark.
    db = authed.app.state.cs.db
    mark = db.get_setting("host_cookie_since")
    _https_token(authed.app)
    assert db.get_setting("host_cookie_since") == mark


def test_the_android_and_roku_sign_ins_over_https_get_one_cookie_and_lose_the_old_one(authed) -> None:
    old = authed.cookies.get(PLAIN)
    # No Origin, no Fetch Metadata: the Android app (OkHttp) and Roku. The old session ends, as before.
    signed = _ask(authed.app, "/api/auth/login", f"{PLAIN}={old}", method="POST")
    new = _new(signed)
    assert [n for n, _, _ in new] == [HOST]
    # Roku keeps the last non-empty Set-Cookie pair; Android's jar keys cookies by host and name, so deleting the
    # plain name (every variant) can't take the new one, and the old one goes.
    assert _new(signed)[-1][0] == HOST and not _deleted(signed, HOST)
    assert ("/", None) in _deleted(signed)
    assert authed.app.state.cs.auth.get_session(old) is None
    assert _ask(authed.app, "/api/media", f"{HOST}={new[0][1]}").status_code == 200


def test_sign_out_over_https_deletes_both_names(authed) -> None:
    token = _https_token(authed.app)
    me = _ask(authed.app, "/api/auth/session", f"{HOST}={token}").json()
    out = _ask(authed.app, "/api/auth/logout", f"{HOST}={token}", method="POST", Origin=HTTPS,
               X_CSRF_Token=me["csrf_token"])
    assert out.status_code == 204
    gone = {n for n, _, a in _set(out) if a.get("max-age") == "0"}
    assert gone == {HOST, PLAIN}, "before: only cs_session"
    assert all("secure" in a for n, _, a in _set(out) if n == HOST)
    assert authed.app.state.cs.auth.get_session(token) is None


def test_the_rate_limiter_budgets_the_host_cookie(authed, plain_member) -> None:
    from app.middleware import _credential

    def credential(cookie: str) -> str | None:
        scope = {"type": "http", "method": "GET", "path": "/api/media", "query_string": b"",
                 "headers": [(b"cookie", cookie.encode())]}
        return _credential(Request(scope), authed.app.state.cs.settings)

    assert credential(f"{PLAIN}=tossed; {HOST}=mine") == "mine", "before: the plain one"
    assert credential(f"{HOST}=a; {HOST}=b") is None


# ----- 2. the plain-HTTP LAN listener


LAN = "http://192.168.1.13:8000"
TV_ON_LAN = ("192.168.1.19", 40000)


def test_plain_http_browser_cookie_requests_must_show_this_origin(authed, plain_member) -> None:
    cookie = f"{PLAIN}={plain_member}"

    def lan(*, peer=TV_ON_LAN, ua=CHROME, base=LAN, **headers: str) -> int:
        return _ask(authed.app, "/api/media", cookie, base=base, client=peer, User_Agent=ua, **headers).status_code

    # Another port of the LAN address (the same site, and http: no Fetch Metadata) or a page that hides its Referer.
    assert lan() == 403, "before: 200"
    assert lan(Referer="http://192.168.1.13:8001/evil.html") == 403
    assert lan(Origin="http://192.168.1.13:8001") == 403
    assert lan(Origin="null") == 403
    assert lan(Origin="http://192.168.1.13:8001", Referer=f"{LAN}/") == 403, "a foreign Origin decides"
    # This origin's own pages: a Referer (Referrer-Policy: same-origin), or Origin on a POST or CORS request.
    assert lan(Referer=f"{LAN}/tv/?launcher=webos") == 200
    assert lan(Origin=LAN) == 200
    # Not browsers: the Android app (OkHttp, ExoPlayer), Roku, Apple's media player send neither header.
    for ua in ("okhttp/4.12.0", "Roku/DVP-14.0 (14.0.0.4143-46)", "AppleCoreMedia/1.0.0.22A3354", ""):
        assert lan(ua=ua) == 200, ua
    # Fetch Metadata present (localhost), https (Safari before 16.4 sends none there), a loopback peer: unchanged.
    assert lan(Sec_Fetch_Site="same-origin") == 200
    assert _ask(authed.app, "/api/media", f"{HOST}={plain_member}", User_Agent=CHROME).status_code == 200
    assert lan(peer=("127.0.0.1", 40000)) == 200
    # No cookie: untouched (the 401 of a signed-out request).
    assert _ask(authed.app, "/api/media", base=LAN, client=TV_ON_LAN, User_Agent=CHROME).status_code == 401


def test_this_origins_pages_send_it_their_referer(client: TestClient) -> None:
    assert client.get("/").headers["referrer-policy"] == "same-origin", "before: no-referrer"
    assert client.get("/api/auth/session").headers["referrer-policy"] == "same-origin"
