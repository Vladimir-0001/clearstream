"""Day 8, security team: pentest cycle 8, PT-20 to PT-23 (docs/SECURITY.md "Day 8: PT-20 to PT-23").

ts.net is a public suffix, so every tailnet host and every port of nas is the same *site* as
Clearstream, and ``SameSite=Strict`` doesn't keep their pages out.

1. PT-20: such a page could set a second ``cs_session`` (``Domain=``), and the server took the last one: the browser
   was switched into the page's account. Two or more session cookies now mean signed out, and the answer deletes every
   copy (host-only and ``Domain=`` variants, at each path that covers the request).
2. PT-22: such a page could make a signed-in browser start re-encodes, probes and scrub-thumbnail jobs with
   cookie-carrying GETs. A cookie request to /api/ marked ``Sec-Fetch-Site: same-site``/``cross-site`` is refused
   (403), unless it is a top-level navigation; apps (no header), Bearer and playback-token requests are unchanged.
3. PT-23: the screens records (``_taking_back``, ``_replaced``, ``_replaced_by``) were one LRU for all accounts, so
   one member's many sign-ins pushed another account's tap and "replaced" mark out. Each account is bounded on its own.
4. Info: ``_same_origin`` compares the scheme too, and ``CLEARSTREAM_PUBLIC_ORIGINS`` refuses ``*`` at start-up.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app import transcode, vod
from app.config import Settings
from tests.conftest import ADMIN_PASSWORD
from tests.test_accounts import create, member
from tests.test_device_signin import bearer_session, tv  # noqa: F401 - shared fixture
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")
LOGIN = {"username": "admin", "password": ADMIN_PASSWORD}
TAILNET_HOST = "nas.example.ts.net"


def _tokens(authed: TestClient) -> tuple[str, str]:
    """The administrator's session token (the victim) and a member's (the page's own account)."""
    create(authed)
    other = member(authed)
    admin, theirs = authed.cookies.get("cs_session"), other.cookies.get("cs_session")
    assert admin and theirs and admin != theirs
    return admin, theirs


def _raw(authed: TestClient) -> TestClient:
    """A client with no cookie jar of its own: the Cookie header is exactly what the test writes."""
    return TestClient(authed.app)


def _deleted(resp) -> set[tuple[str, str | None]]:
    """(path, domain or None for host-only) of every cs_session deletion in the answer."""
    out = set()
    for line in resp.headers.get_list("set-cookie"):
        pair, *attrs = [part.strip() for part in line.split(";")]
        fields = {a.split("=", 1)[0].lower(): [*a.split("=", 1), ""][1] for a in attrs}
        if pair == "cs_session=" and fields.get("max-age") == "0":
            out.add((fields.get("path", ""), fields.get("domain")))
    return out


# ----- 1. PT-20: two session cookies are no session


def test_pt20_a_tossed_second_cookie_signs_the_browser_out_instead_of_into_the_other_account(authed) -> None:
    admin, theirs = _tokens(authed)
    raw = _raw(authed)
    assert raw.get("/api/auth/session", headers={"Cookie": f"cs_session={admin}"}).json()["username"] == "admin"
    for cookie in (f"cs_session={admin}; cs_session={theirs}",  # the browser sends the tossed one last (PT-20)
                   f"cs_session={theirs}; cs_session={admin}",
                   f"other=1; cs_session={admin};cs_session= {theirs} ; x=2"):
        session = raw.get("/api/auth/session", headers={"Cookie": cookie})
        assert session.json()["authenticated"] is False, "before: signed in as the member, the last cookie"
        assert raw.get("/api/media", headers={"Cookie": cookie}).status_code == 401
    # One cookie, as every browser and app sends, is as before. (Day 9 follow-up, PT-24: the two-cookie requests above
    # ended both sessions, so a fresh one.)
    fresh = member(authed).cookies.get("cs_session")
    assert raw.get("/api/media", headers={"Cookie": f"cs_session={fresh}"}).status_code == 200


def test_pt20_the_answer_deletes_every_copy_the_browser_could_hold(authed) -> None:
    admin, theirs = _tokens(authed)
    resp = _raw(authed).get("/api/media/screens/taken", headers={
        "Cookie": f"cs_session={admin}; cs_session={theirs}", "Host": TAILNET_HOST})
    assert resp.status_code == 401
    deleted = _deleted(resp)
    paths = {"/", "/api", "/api/", "/api/media", "/api/media/", "/api/media/screens", "/api/media/screens/",
             "/api/media/screens/taken"}
    for domain in (None, TAILNET_HOST, "example.ts.net"):  # host-only, Domain=<this host>, Domain=<the tailnet>
        assert {(p, domain) for p in paths} <= deleted, domain
    # Plain "cs_session=" (no quotes): the Roku app's parser ignores a deleted cookie only when it is empty. (Day 9
    # follow-up, PT-24: and the nameless "=cs_session=", which it skips as a pair with no name.)
    assert all(line.startswith(("cs_session=;", "=cs_session=;")) for line in resp.headers.get_list("set-cookie"))
    # Over https the deletions are Secure; an IP address has no Domain= variants; one cookie deletes nothing.
    https = TestClient(authed.app, base_url="https://testserver")
    secure = https.get("/api/auth/session", headers={"Cookie": f"cs_session={admin}; cs_session={theirs}"})
    assert secure.headers.get_list("set-cookie") and all("Secure" in v for v in secure.headers.get_list("set-cookie"))
    by_ip = _raw(authed).get("/api/auth/session", headers={
        "Cookie": f"cs_session={admin}; cs_session={theirs}", "Host": "192.168.1.17:8000"})
    assert {d for _, d in _deleted(by_ip)} == {None}
    one = _raw(authed).get("/api/auth/session", headers={"Cookie": f"cs_session={admin}", "Host": TAILNET_HOST})
    assert "set-cookie" not in one.headers


def test_pt20_signing_in_again_leaves_exactly_one_cookie(authed) -> None:
    admin, theirs = _tokens(authed)
    raw = _raw(authed)
    signed = raw.post("/api/auth/login", json=LOGIN, headers={
        "Cookie": f"cs_session={admin}; cs_session={theirs}", "Host": TAILNET_HOST})
    assert signed.status_code == 200
    lines = signed.headers.get_list("set-cookie")
    new = [v for v in lines if v.startswith("cs_session=") and not v.startswith("cs_session=;")]
    assert len(new) == 1, "the sign-in's own cookie"
    deleted = _deleted(signed)
    assert ("/", None) not in deleted, "the new host-only cookie isn't deleted in the same answer"
    assert ("/", "example.ts.net") in deleted and ("/", TAILNET_HOST) in deleted and ("/api", None) in deleted
    token = new[0].split(";", 1)[0].split("=", 1)[1]
    after = raw.get("/api/auth/session", headers={"Cookie": f"cs_session={token}"}).json()
    assert after["authenticated"] is True and after["username"] == "admin"


def test_pt20_a_browser_holding_only_the_tossed_cookie_needs_one_sign_in_not_two(authed) -> None:
    _, theirs = _tokens(authed)
    raw = _raw(authed)
    # S5: a signed-out browser holds only the page's Domain= cookie; the request can't tell it from a host-only one.
    tossed = {"Cookie": f"cs_session={theirs}", "Host": TAILNET_HOST, "Origin": f"http://{TAILNET_HOST}"}
    signed = raw.post("/api/auth/login", json=LOGIN, headers=tossed)
    assert signed.status_code == 200
    deleted = _deleted(signed)
    assert ("/", "example.ts.net") in deleted and ("/", TAILNET_HOST) in deleted, "before: kept, so 2 cookies next"
    assert ("/", None) not in deleted
    # A wrong password deletes nothing (the cookie may be this browser's own), and neither does the Android app's
    # sign-in (no Origin): its jar keeps one cookie per host and name, so a deletion would take the new one.
    wrong = raw.post("/api/auth/login", json={**LOGIN, "password": "not-it-1234"}, headers=tossed)
    assert wrong.status_code == 401 and "set-cookie" not in wrong.headers
    android = raw.post("/api/auth/login", json=LOGIN, headers={"Cookie": f"cs_session={theirs}", "Host": TAILNET_HOST})
    assert android.status_code == 200 and len(android.headers.get_list("set-cookie")) == 1


def test_pt20_bearer_still_wins_and_the_rate_limiter_sees_no_credential(authed, tv) -> None:  # noqa: F811
    from app.middleware import _credential

    admin, theirs = _tokens(authed)
    token = bearer_session(tv, authed)
    both = {"Cookie": f"cs_session={admin}; cs_session={theirs}", "Authorization": f"Bearer {token}"}
    assert _raw(authed).get("/api/media", headers=both).status_code == 200

    def credential(cookie: str) -> str | None:
        scope = {"type": "http", "method": "GET", "path": "/api/media", "query_string": b"",
                 "headers": [(b"cookie", cookie.encode())]}
        return _credential(Request(scope), authed.app.state.cs.settings)

    assert credential(f"cs_session={admin}") == admin
    assert credential(f"cs_session={admin}; cs_session={theirs}") is None, "before: the member's, the last"


# ----- 2. PT-22: cookie requests from another site's pages


ANOTHER_SITE = ({"Sec-Fetch-Site": "same-site"}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "SAME-SITE"},
                {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Dest": "empty"},
                {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "iframe"},
                # Day 9 follow-up, PT-26: a link followed from such a page is no exception any more.
                {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"})
THIS_SITE = ({}, {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"},  # hls.js
             {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Dest": "video"},  # <video>
             {"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"})  # typed address


def test_pt22_another_sites_cookie_requests_are_refused_before_they_probe_or_convert(
        mkv_client, monkeypatch) -> None:  # noqa: F811
    client, mid = mkv_client
    probes = []
    real = transcode._run_ffprobe
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda p: probes.append(p) or real(p))
    for headers in ANOTHER_SITE:
        for path in (f"/api/media/{mid}/playback-info", f"/api/media/{mid}/hls?force=true&start=5",
                     f"/api/media/{mid}/trickplay.json", "/api/auth/session", "/api/media"):
            resp = client.get(path, headers=headers)
            assert resp.status_code == 403, (headers, path, resp.status_code)
            assert resp.json()["detail"] == "This request came from another site"
    assert probes == [] and not transcode._hls, "nothing probed or started for that page"
    for headers in THIS_SITE:
        assert client.get(f"/api/media/{mid}/playback-info", headers=headers).status_code == 200, headers
    assert probes, "the web app's own request probes as before"


def test_pt22_a_post_navigation_or_a_signed_out_request_is_no_exception(authed) -> None:
    form = {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
    assert authed.post("/api/auth/logout", headers=form).status_code == 403, "a form posted from that page"
    assert authed.get("/api/auth/session").json()["authenticated"] is True
    signed_out = TestClient(authed.app)
    assert signed_out.get("/api/media", headers={"Sec-Fetch-Site": "same-site"}).status_code == 401, "as before"


SAME_SITE_FETCH = {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"}


def test_pt22_a_bearer_request_carries_its_own_credential(authed, tv) -> None:  # noqa: F811
    token = bearer_session(tv, authed)
    assert tv.get("/api/media", headers={"Authorization": f"Bearer {token}", **SAME_SITE_FETCH}).status_code == 200


def test_pt22_hls_files_asked_for_with_their_playback_token_play_as_before(mkv_client, monkeypatch) -> None:  # noqa: F811
    client, mid = mkv_client
    same_site = SAME_SITE_FETCH

    async def fake_file(_s, _name, ahead=False, probe=False):  # vod.file's signature (day 15: ``probe``)
        return b"0123456789"

    monkeypatch.setattr(vod, "file", fake_file)
    body = client.get(f"/api/media/{mid}/hls?native_vod=true").json()
    segment = body["playlist"].replace("index.m3u8", "seg00001.m4s")
    # A Cast receiver or the player on another page of the site: the token is the credential, the cookie unused.
    assert client.get(segment, headers=same_site).status_code == 200
    assert client.get(segment.split("?")[0] + "?playback_token=wrong", headers=same_site).status_code == 403
    client.cookies.clear()
    assert client.get(segment, headers=same_site).status_code == 200, "an AirPlay receiver: no cookie at all"


def test_pt22_refused_requests_spend_none_of_the_accounts_budget(authed, monkeypatch) -> None:
    from app import middleware

    # Day 24 (docs/CI.md): a budget of 40, not conftest's 10,000, so the check is 45 refusals, not 10,005 (36 s).
    cap = 40
    monkeypatch.setattr(authed.app.state.cs.settings, "rate_limit_read_per_minute", cap)
    # Day 17: this checks the account's read budget, not the guard's own 429 (GUARD_REFUSALS_PER_MINUTE).
    monkeypatch.setattr(middleware, "GUARD_REFUSALS_PER_MINUTE", cap + 100)
    for _ in range(cap + 5):
        assert authed.get("/api/media", headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
    assert authed.get("/api/media").status_code == 200, "the page's refused requests didn't use the budget up"


# ----- 3. PT-23: the screens records are bounded per account


def _signed_in(signin: str, account: str) -> None:
    """A live event session of this sign-in (what ``replaced`` finds the replaced screen's account by)."""
    transcode._hls[f"{signin}-session"] = SimpleNamespace(signin=signin, account=account)  # type: ignore[assignment]


def _replace_and_tap(signin: str, by: str) -> None:
    transcode.replaced("hls", signin, by)
    assert transcode.take_back(signin)


def test_pt23_another_accounts_many_sign_ins_cannot_push_out_this_ones_tap_or_mark() -> None:
    for signin, account in (("a1", "ellis"), ("a2", "ellis"), ("b-main", "rowan")):
        _signed_in(signin, account)
    _replace_and_tap("a1", "a2")  # member M's TV was replaced by her laptop, and she pressed "Play here instead"
    since = transcode._replaced[("hls", "a1")]
    for i in range(300):  # member B's 300 sign-ins, each replaced and tapped (PT-23: 256 were enough)
        _signed_in(f"b{i}", "rowan")
        _replace_and_tap(f"b{i}", "b-main")
    assert transcode._taker("hls", "a1", since) == "a2", "before: ellis's tap was gone (her start got the card again)"
    for i in range(300, 1100):  # past the records' 1024 entries
        _signed_in(f"b{i}", "rowan")
        transcode.replaced("hls", f"b{i}", "b-main")
    taken = transcode.taken_by("a1")
    assert taken is not None and taken[0] == "a2", "before: ellis's mark was gone and her screens took turns again"
    now = time.monotonic()
    held = [("a2-session", "a2", now, now - 60), ("a3-session", "a3", now, now - 120)]
    assert transcode.account_room("hls", "ellis", "a1", held, 2) == "a2-session", "her tap takes the laptop's place"
    for record in (transcode._replaced, transcode._replaced_by, transcode._taking_back):
        keys = [k[1] if isinstance(k, tuple) else k for k in record]
        assert sum(k.startswith("b") and k != "b-main" for k in keys) <= transcode.SCREENS_PER_ACCOUNT


def test_pt23_past_the_overall_size_the_account_holding_the_most_gives_one_up(monkeypatch) -> None:
    monkeypatch.setattr(transcode, "SCREENS_PER_ACCOUNT", 4)
    record: dict = transcode._replaced
    for account in ("x", "y"):
        for i in range(4):
            _signed_in(f"{account}{i}", account)
            transcode.replaced("share", f"{account}{i}", "other")
    _signed_in("z0", "z")
    transcode._screens_account["z0"] = "z"
    record[("share", "z0")] = 1.0
    transcode._bound(record, "z0", 8)  # 9 entries in a record of 8: x and y hold 4 each, z one
    assert ("share", "z0") in record and len(record) == 8, "the newcomer keeps its one"
    assert ("share", "x0") not in record, "the oldest entry of the (first) biggest account went"


def test_pt23_a_sign_in_is_counted_for_the_account_whose_session_it_holds() -> None:
    transcode._seats.append(transcode.StreamSeat("dad", signin="seat-signin"))
    vod._sessions["v"] = SimpleNamespace(owner="vod-signin", account="sister")  # type: ignore[assignment]
    _signed_in("hls-signin", "ellis")
    assert [transcode._account_of(s) for s in ("seat-signin", "vod-signin", "hls-signin", "gone")] == [
        "dad", "sister", "ellis", ""]


# ----- 4. Info: the scheme is part of the origin; no wildcard origins


def test_same_origin_compares_the_scheme_too(make_client, settings) -> None:
    # Its own published origin, not the app's default (day 28: the default's public door changed)
    client = make_client(settings.model_copy(update={"public_origins": [f"https://{TAILNET_HOST}"]}))
    resp = client.post("/api/auth/login", json=LOGIN, headers={"Origin": "https://testserver"})
    assert resp.status_code == 403, "the request came over http; before: the name matched, 200"
    https = TestClient(client.app, base_url=f"https://{TAILNET_HOST}")
    resp = https.post("/api/auth/login", json=LOGIN, headers={"Origin": f"http://{TAILNET_HOST}"})
    assert resp.status_code == 403, "a page on plain http of this name (port 80) is another origin"
    # A TLS proxy that passes no X-Forwarded-Proto: the browser's https origin is one of the published ones.
    resp = client.post("/api/auth/login", content=json.dumps(LOGIN), headers={
        "Content-Type": "application/json", "Origin": f"https://{TAILNET_HOST}", "Host": TAILNET_HOST})
    assert resp.status_code == 200
    assert client.post("/api/auth/login", json=LOGIN, headers={"Origin": "http://testserver"}).status_code == 200


def test_public_origins_refuse_wildcards_at_start_up() -> None:
    for bad in ("https://*.example.ts.net", "*", "https://nas.example.ts.net, https://*.example"):
        with pytest.raises(ValueError, match="no wildcards"):
            Settings(public_origins=bad)
