"""Day 9, security follow-up team: pentest cycle 9's PT-24 to PT-27 (docs/SECURITY.md "Day 9: PT-24 to PT-27").

1. PT-24: a nameless (``=cs_session=<token>``) or ``Partitioned`` cookie from another page of the site arrives as
   ``cs_session=<token>`` and escaped day 8's deletions: the answer removed the browser's own cookie and kept the
   page's (a swap), then every sign-in was signed out again (a loop). Now (a) a request with several session values
   ends every live session they name, (b) the answer deletes the nameless and ``Partitioned`` variants too, and (c)
   when exactly one value is live and the others are leftovers of its own sign-in, it is used. The day-9 ``__Host-``
   precedence stands.
2. PT-25: Chromium's speculation-rules prefetch says ``Sec-Fetch-Site: none``: a speculative cookie request to /api/ is
   refused unless it is ``same-origin``.
3. PT-26: no navigation exception under /api/ (a same-site page re-navigated a popup there forever).
4. PT-27: one account's many sign-ins can't push the other accounts off the administrator's player-reports list.
"""

from __future__ import annotations

import time
from collections import Counter

import pytest
from fastapi.testclient import TestClient

from app import health, transcode
from tests.conftest import ADMIN_PASSWORD
from tests.test_accounts import create, member
from tests.test_device_signin import bearer_session, tv  # noqa: F401 - shared fixture
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

LOGIN = {"username": "admin", "password": ADMIN_PASSWORD}
TAILNET_HOST = "nas.example.ts.net"
HTTP, HTTPS = f"http://{TAILNET_HOST}", f"https://{TAILNET_HOST}"
HOST, PLAIN = "__Host-cs_session", "cs_session"
DOMAINS = (None, TAILNET_HOST, "example.ts.net")  # host-only, Domain=<this host>, Domain=<the tailnet>
SESSION_PATHS = ("/", "/api", "/api/", "/api/auth", "/api/auth/", "/api/auth/session")


def _ask(app, path: str, cookie: str | None = None, *, base: str = HTTP, method: str = "GET", **headers: str):
    """One request with exactly this Cookie header (a fresh client: no jar carries anything over)."""
    sent = {k.replace("_", "-"): v for k, v in headers.items()}
    if cookie is not None:
        sent["Cookie"] = cookie
    body = LOGIN if path == "/api/auth/login" else None
    return TestClient(app, base_url=base).request(method, path, headers=sent, json=body)


def _set(resp) -> list[tuple[str, str, dict[str, str]]]:
    """(name, value, lower-case attributes) of each Set-Cookie, split at the first "=" as browsers do."""
    out = []
    for line in resp.headers.get_list("set-cookie"):
        pair, *attrs = [part.strip() for part in line.split(";")]
        name, _, value = pair.partition("=")
        out.append((name, value, {a.split("=", 1)[0].lower(): [*a.split("=", 1), ""][1] for a in attrs}))
    return out


def _deleted(resp, kind: str = "plain") -> set[tuple[str, str | None]]:
    """(path, domain or None) of the answer's deletions of one kind: ``plain`` (cs_session, not Partitioned),
    ``nameless`` (the empty name, value "cs_session=") or ``partitioned`` (cs_session, Partitioned)."""
    out = set()
    for name, value, a in _set(resp):
        if a.get("max-age") != "0":
            continue
        found = {"plain": (PLAIN, "", False), "nameless": ("", f"{PLAIN}=", False), "partitioned": (PLAIN, "", True)}
        if (name, value, "partitioned" in a) == found[kind]:
            out.add((a.get("path", ""), a.get("domain")))
    return out


def _signed_in(resp) -> str | None:
    body = resp.json()
    return body["username"] if body.get("authenticated") else None


def _new_token(resp, name: str = PLAIN) -> str:
    (token,) = [v for n, v, a in _set(resp) if n == name and v and a.get("max-age") != "0"]
    return token


def _live(app, token: str) -> bool:
    return app.state.cs.auth.get_session(token) is not None


def _roku(lines: list[str], *, deployed: bool) -> str:
    """apps/roku/source/Api.brs csCookieFromHeaders: the day-9 parser (the two session names, __Host- first), or the
    one the family's Roku runs today (the last pair with a name and a value)."""
    found = ""
    for line in lines:
        pair = line.split(";", 1)[0].strip()
        eq = pair.find("=") + 1  # BrightScript's Instr is 1-based, 0 when absent
        if not (eq > 1 and eq < len(pair)):
            continue
        key = pair[:eq - 1]
        if deployed or key == HOST or (key == PLAIN and not found.startswith("__Host-")):
            found = pair
    return found


@pytest.fixture
def tokens(authed: TestClient) -> tuple[str, str]:
    """The administrator's session token (the victim's browser) and a member's (the page's own account), plain http."""
    create(authed)
    admin, theirs = authed.cookies.get(PLAIN), member(authed).cookies.get(PLAIN)
    assert admin and theirs and admin != theirs
    return admin, theirs


# ----- 1. PT-24


def test_pt24_a_request_with_two_live_sessions_ends_both(authed, tokens) -> None:
    admin, theirs = tokens
    for cookie in (f"{PLAIN}={admin}; {PLAIN}={theirs}", f"{PLAIN}={theirs}; {PLAIN}={admin}"):
        assert _signed_in(_ask(authed.app, "/api/auth/session", cookie)) is None
    # Whatever copy survives the answer's deletions now names nobody: no swap, whichever one it is.
    assert not _live(authed.app, admin) and not _live(authed.app, theirs), "before: both still signed in"
    for token in tokens:
        assert _ask(authed.app, "/api/media", f"{PLAIN}={token}").status_code == 401
    # Over https, two __Host- values (a same-host page's Partitioned one beside the browser's) end both as well.
    https = [_new_token(_ask(authed.app, "/api/auth/login", base=HTTPS, method="POST", Origin=HTTPS), HOST)
             for _ in range(2)]
    assert _signed_in(_ask(authed.app, "/api/auth/session", f"{HOST}={https[0]}; {HOST}={https[1]}", base=HTTPS)) is None
    assert not any(_live(authed.app, t) for t in https)


def test_pt24_the_answer_also_deletes_nameless_and_partitioned_copies(authed, tokens) -> None:
    admin, theirs = tokens
    two = f"{PLAIN}={admin}; {PLAIN}={theirs}"
    resp = _ask(authed.app, "/api/auth/session", two, base=HTTPS)
    for kind in ("plain", "nameless", "partitioned"):
        deleted = _deleted(resp, kind)
        for domain in DOMAINS:
            assert {(p, domain) for p in SESSION_PATHS} <= deleted, (kind, domain, "before: no nameless/Partitioned")
    for name, _, a in _set(resp):
        assert "secure" in a and "httponly" in a and not name.startswith("__Host-"), "the __Host- one is never deleted"
        if "partitioned" in a:
            assert a["samesite"].lower() == "none", "as the tossed copy was set"
    # Neither Roku parser takes any of them for the session (no name, or an empty value).
    lines = resp.headers.get_list("set-cookie")
    assert _roku(lines, deployed=True) == "" and _roku(lines, deployed=False) == ""
    # Plain http: nameless deletions too, but no Partitioned one (it needs Secure, which plain http can't set).
    plain = _ask(authed.app, "/api/auth/session", two)
    assert ("/", None) in _deleted(plain, "nameless") and not _deleted(plain, "partitioned")


def test_pt24_a_sign_in_keeps_its_own_cookie_and_the_roku_still_reads_it(authed, tokens) -> None:
    admin, theirs = tokens
    signed = _ask(authed.app, "/api/auth/login", f"{PLAIN}={admin}; {PLAIN}={theirs}", method="POST", Origin=HTTP)
    assert signed.status_code == 200
    for kind in ("plain", "nameless", "partitioned"):
        assert ("/", None) not in _deleted(signed, kind), kind  # Firefox reads a Partitioned deletion as an ordinary one
    assert ("/", "example.ts.net") in _deleted(signed, "nameless"), "before: no nameless deletion"
    # A Roku (no Origin) signed in before the switch signs in again over https: the answer sets the __Host- cookie and
    # deletes every plain variant, and both parsers take the new cookie, not a deletion.
    old = _new_token(_ask(authed.app, "/api/auth/login", method="POST"))
    roku = _ask(authed.app, "/api/auth/login", f"{PLAIN}={old}", base=HTTPS, method="POST")
    lines = roku.headers.get_list("set-cookie")
    assert any(line.startswith("=cs_session=;") for line in lines)
    new = f"{HOST}={_new_token(roku, HOST)}"
    assert _roku(lines, deployed=True) == new and _roku(lines, deployed=False) == new


def test_pt24_a_dead_leftover_of_this_browsers_own_sign_in_no_longer_signs_it_out(authed, tokens) -> None:
    """The loop: a copy no deletion reaches (``theirs``) stays beside every new cookie of the browser."""
    admin, theirs = tokens
    assert _signed_in(_ask(authed.app, "/api/auth/session", f"{PLAIN}={admin}; {PLAIN}={theirs}")) is None
    signed = _ask(authed.app, "/api/auth/login", f"{PLAIN}={theirs}", method="POST", Origin=HTTP)
    mine = _new_token(signed)
    for cookie in (f"{PLAIN}={mine}; {PLAIN}={theirs}", f"{PLAIN}={theirs}; {PLAIN}={mine}"):
        again = _ask(authed.app, "/api/auth/session", cookie)
        assert _signed_in(again) == "admin", "before: signed out at every request (the loop)"
        assert ("/", None) not in _deleted(again), "the browser's own host-only cookie stays"
        assert ("/", "example.ts.net") in _deleted(again, "nameless") and ("/", "example.ts.net") in _deleted(again)
        assert _ask(authed.app, "/api/media", cookie).status_code == 200
    assert _live(authed.app, mine)


def test_pt24_a_fresh_toss_never_wins_beside_a_dead_cookie(authed, tokens) -> None:
    """The swap guard of (c): the browser's own cookie names an ended session (signed out elsewhere, or ended by an
    earlier two-cookie request) and the page tosses a fresh live one. It is nobody's leftover, so it signs nobody in,
    and it ends."""
    admin, theirs = tokens
    authed.app.state.cs.auth.destroy_session(admin)
    for cookie in (f"{PLAIN}={admin}; {PLAIN}={theirs}", f"{PLAIN}={theirs}; {PLAIN}={admin}"):
        assert _signed_in(_ask(authed.app, "/api/auth/session", cookie)) is None
    assert not _live(authed.app, theirs), "before: the page's session lived on"
    # After a sign-in, a fresh toss beside the live cookie: two live, so both end (no swap, as day 8).
    mine = _new_token(_ask(authed.app, "/api/auth/login", f"{PLAIN}={admin}", method="POST", Origin=HTTP))
    fresh = member(authed).cookies.get(PLAIN)
    assert _signed_in(_ask(authed.app, "/api/auth/session", f"{PLAIN}={mine}; {PLAIN}={fresh}")) is None
    assert not _live(authed.app, mine) and not _live(authed.app, fresh)


def test_pt24_a_plain_cookie_beside_the_host_cookie_loses_its_session(authed, tokens) -> None:
    _, theirs = tokens
    mine = _new_token(_ask(authed.app, "/api/auth/login", base=HTTPS, method="POST", Origin=HTTPS), HOST)
    beside = _ask(authed.app, "/api/auth/session", f"{HOST}={mine}; {PLAIN}={theirs}", base=HTTPS)
    assert _signed_in(beside) == "admin", "the day-9 precedence"
    assert not _live(authed.app, theirs), "before: the tossed session lived on"
    # The same token under both names (an answer moving it to __Host- while other requests were on their way): kept.
    same = _ask(authed.app, "/api/auth/session", f"{HOST}={mine}; {PLAIN}={mine}", base=HTTPS)
    assert _signed_in(same) == "admin" and _live(authed.app, mine)


def test_pt24_over_https_a_plain_toss_beside_a_session_from_before_the_switch_ends_both(authed) -> None:
    old = authed.cookies.get(PLAIN)  # signed in before the __Host- switch, still under the plain name
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE settings SET value = ? WHERE key = 'host_cookie_since'", (repr(time.time()),))
    create(authed)
    tossed = member(authed).cookies.get(PLAIN)  # after the switch: a plain cookie carrying it over https is a toss
    assert _signed_in(_ask(authed.app, "/api/auth/session", f"{PLAIN}={old}; {PLAIN}={tossed}", base=HTTPS)) is None
    assert not _live(authed.app, old) and not _live(authed.app, tossed), "before: both lived on"


def test_pt24_a_refused_or_bearer_request_changes_nothing(authed, tokens, tv) -> None:  # noqa: F811
    admin, theirs = tokens
    bearer = bearer_session(tv, authed)
    two = f"{PLAIN}={admin}; {PLAIN}={theirs}"
    refused = _ask(authed.app, "/api/media", two, Sec_Fetch_Site="same-site", Sec_Fetch_Mode="cors")
    assert refused.status_code == 403 and "set-cookie" not in refused.headers, "before: 28 deletions"
    assert _ask(authed.app, "/api/media", two, Authorization=f"Bearer {bearer}").status_code == 200
    assert _live(authed.app, admin) and _live(authed.app, theirs), "the cookies weren't this request's credential"


def test_pt24_the_work_is_bounded(authed, tokens) -> None:
    admin, theirs = tokens
    junk = [f"junk{i}" for i in range(10)]
    cookie = "; ".join(f"{PLAIN}={v}" for v in [admin, *junk, theirs])  # theirs is the 12th: past MAX_REPLACED
    assert _signed_in(_ask(authed.app, "/api/auth/session", cookie)) is None
    assert not _live(authed.app, admin), "before: lived on"
    assert _live(authed.app, theirs), "only the first eight values are looked at"


# ----- 2. PT-25 and 3. PT-26


NAVIGATE = {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
PURPOSES = ({"Sec-Purpose": "prefetch"}, {"Sec-Purpose": "prefetch;prerender"}, {"Purpose": "prefetch"},
            {"X-Moz": "prefetch"})


@pytest.mark.usefixtures("fresh_playback")
def test_pt25_a_speculative_prefetch_that_says_none_is_refused(mkv_client, monkeypatch, tv) -> None:  # noqa: F811
    client, mid = mkv_client
    probes = []
    real = transcode._run_ffprobe
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda p: probes.append(p) or real(p))
    for purpose in PURPOSES:  # Chromium 139's speculation-rules prefetch from a same-site page (cycle 9, hdrs.py)
        for path in (f"/api/media/{mid}/hls?force=true&start=5", f"/api/media/{mid}/playback-info"):
            resp = client.get(path, headers={"Sec-Fetch-Site": "none", **NAVIGATE, **purpose})
            assert resp.status_code == 403, (purpose, path, "before: 200")
    assert probes == [] and not transcode._hls, "nothing probed or started"
    # A typed address or bookmark; this origin's own prefetch (the app makes none); no Fetch Metadata (older
    # browsers, apps); a Bearer request: as before.
    info = f"/api/media/{mid}/playback-info"
    assert client.get(info, headers={"Sec-Fetch-Site": "none", **NAVIGATE}).status_code == 200
    assert client.get(info, headers={"Sec-Fetch-Site": "same-origin", "Sec-Purpose": "prefetch"}).status_code == 200
    assert client.get(info, headers={"Purpose": "prefetch"}).status_code == 200
    bearer = bearer_session(tv, client)
    assert tv.get(info, headers={"Authorization": f"Bearer {bearer}", "Sec-Fetch-Site": "none", **NAVIGATE,
                                 "Sec-Purpose": "prefetch"}).status_code == 200


@pytest.mark.usefixtures("fresh_playback")
def test_pt26_a_navigation_from_another_page_of_the_site_is_refused(mkv_client, monkeypatch) -> None:  # noqa: F811
    client, mid = mkv_client
    probes = []
    real = transcode._run_ffprobe
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda p: probes.append(p) or real(p))
    for site in ("same-site", "cross-site"):  # a popup re-navigated from a timer, a link clicked, a form GET
        for user in ({}, {"Sec-Fetch-User": "?1"}):
            for path in (f"/api/media/{mid}/hls?force=true&start=7", f"/api/media/{mid}/playback-info"):
                resp = client.get(path, headers={"Sec-Fetch-Site": site, **NAVIGATE, **user})
                assert resp.status_code == 403, (site, user, path, "before: 200")
    assert probes == [] and not transcode._hls
    # The web app's own download link (<a download>, same-origin) and a typed address or bookmark: as before.
    info = f"/api/media/{mid}/playback-info"
    assert client.get(info, headers={"Sec-Fetch-Site": "same-origin", **NAVIGATE}).status_code == 200
    assert client.get(info, headers={"Sec-Fetch-Site": "none", **NAVIGATE, "Sec-Fetch-User": "?1"}).status_code == 200


# ----- 4. PT-27


def test_pt27_one_accounts_many_devices_leave_room_for_every_other_account(authed) -> None:
    db, now = authed.app.state.cs.db, time.time()
    health.count_report(db, "admin", "Safari on iPad", "pip_refused", now - 7200)
    health.count_report(db, "rowan", "Chrome on Android", "left_reload", now - 3600)
    for i in range(30):  # cycle 9's reports.py: one sign-in and one report per made-up browser
        health.count_report(db, "mallory", f"Browser {i} on Linux", "left_reload", now - i)
    reports = authed.get("/api/health").json()["player_reports"]
    assert Counter(r["account"] for r in reports) == {"mallory": 5, "admin": 1, "rowan": 1}, "before: 20 mallory"
    assert [r["device"] for r in reports if r["account"] == "mallory"] == [f"Browser {i} on Linux" for i in range(5)]
    assert {r["account"]: r["hidden"] for r in reports} == {"mallory": 25, "admin": 0, "rowan": 0}
    assert [r["last_at"] for r in reports] == sorted((r["last_at"] for r in reports), reverse=True), "newest first"
    # When the list is full, every account's newest device comes before any account's second.
    assert {r["account"] for r in health.player_reports(db, limit=3)} == {"mallory", "admin", "rowan"}
