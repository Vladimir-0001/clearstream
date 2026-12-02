"""Day 7, security team: pentest cycle 7, PT-16 to PT-19 (docs/SECURITY.md "Day 7: PT-16 to PT-19").

1. PT-17: a wrong password for an account whose hash is at the old scrypt cost (production's three were 2^15) was
   answered in half the time an unknown name was (89 vs 177 ms): every check now costs one derivation at today's
   cost, and the dummy hash is made at import.
2. PT-18: sign-in took a body with no Content-Type and any Origin, so another page on the tailnet's site (ts.net is a
   public suffix) could sign a family browser into its own account, and any website could spend a device's wrong-
   password tries. The unauthenticated sign-in routes take only application/json from this origin; sign-out refuses
   another origin.
3. PT-16: ``/api/health`` listed (and counted) other accounts' downloads in progress, and a check of a file still
   downloading stored a false "bad" until the file next changed.
4. PT-19: a member could keep the checker decoding the film drive back to back.
"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import health, security
from app.routers import health as health_routes
from tests.conftest import ADMIN_PASSWORD
from tests.test_accounts import MEMBER_PASSWORD, create, member
from tests.test_security_d4_media import FILE, _ids, theirs  # noqa: F401 - shared fixture
from tests.test_watch_member_view import family  # noqa: F401 - shared fixture

# ----- 1. PT-17: every password check costs the same


class _Work:
    """Stands in for ``security.hashlib``: records the N of every scrypt derivation (the work a check does)."""

    def __init__(self) -> None:
        import hashlib

        self.real, self.ns = hashlib, []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.real, name)

    def scrypt(self, *args: Any, **kwargs: Any) -> bytes:
        self.ns.append(kwargs["n"])
        return bytes(self.real.scrypt(*args, **kwargs))

    def take(self) -> list[int]:
        ns, self.ns = self.ns, []
        return ns


TODAY = 2**10  # stands in for SCRYPT_N, so the test does real derivations quickly
OLD = 2**8


@pytest.fixture
def work(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> _Work:
    spy = _Work()
    # The dummy at TODAY too (raising=False: the same test runs on the code before the fix, on-head.sh).
    dummy = security.hash_password("nobody's password", n=TODAY)
    monkeypatch.setattr(security, "PAD_N", TODAY, raising=False)
    monkeypatch.setattr(security, "_DUMMY_HASH", dummy, raising=False)
    monkeypatch.setattr(security, "_dummy_hash", lambda: dummy)
    for name, cost in (("oldcost", OLD), ("newcost", TODAY), ("gone", OLD)):
        create(authed, name)
        with authed.app.state.cs.db.connect() as conn:
            conn.execute("UPDATE users SET password_hash = ? WHERE username = ?",
                         (security.hash_password(MEMBER_PASSWORD, n=cost), name))
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE users SET disabled = 1 WHERE username = 'gone'")
    monkeypatch.setattr(security, "hashlib", spy)
    return spy


def test_pt17_a_wrong_password_costs_the_same_for_an_old_hash_a_new_one_and_an_unknown_name(authed,
                                                                                            work) -> None:
    auth = authed.app.state.cs.auth
    for name in ("oldcost", "newcost", "no-such-name", "gone"):
        assert auth.check_credentials(name, "wrong-password-1") is False
        assert sum(work.take()) == TODAY, f"{name}: one derivation's work at today's cost"
    # The test administrator's hash is 2^12, above TODAY: no padding, and no less work than TODAY either.
    assert auth.check_credentials("admin", ADMIN_PASSWORD) is True
    assert sum(work.take()) >= TODAY


def test_pt17_a_right_password_on_an_old_hash_costs_today_plus_its_rehash(authed, work) -> None:
    auth = authed.app.state.cs.auth
    assert auth.check_credentials("oldcost", MEMBER_PASSWORD) is True
    checked = work.take()
    assert sum(checked[:-1]) == TODAY and checked[-1] == security.SCRYPT_N, "the check, then the rehash at today's N"
    with authed.app.state.cs.db.connect() as conn:
        stored = conn.execute("SELECT password_hash FROM users WHERE username = 'oldcost'").fetchone()[0]
    assert stored.split("$")[1] == str(security.SCRYPT_N), "rehash on a right password is kept"


def test_pt17_an_unreadable_hash_is_no_quicker(authed, work) -> None:
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE users SET password_hash = 'not-a-hash' WHERE username = 'newcost'")
    assert authed.app.state.cs.auth.check_credentials("newcost", MEMBER_PASSWORD) is False
    assert sum(work.take()) == TODAY


def test_pt17_padding_reaches_any_lower_cost(monkeypatch: pytest.MonkeyPatch) -> None:
    """Several parts when needed (2^10 - 2^7 = 2^9 + 2^8 + 2^7); none for a hash at or above the cost."""
    spy = _Work()
    monkeypatch.setattr(security, "PAD_N", TODAY)
    monkeypatch.setattr(security, "hashlib", spy)
    weak, strong = security.hash_password("x" * 12, n=2**7), security.hash_password("x" * 12, n=2**11)
    spy.take()
    assert security._verify_at_full_cost("x" * 12, weak) is True
    assert spy.take() == [2**7, 2**9, 2**8, 2**7]
    assert security._verify_at_full_cost("y" * 12, strong) is False
    assert spy.take() == [2**11]


def test_pt17_the_dummy_hash_is_made_once_at_import_and_costs_today(monkeypatch: pytest.MonkeyPatch) -> None:
    spy = _Work()
    monkeypatch.setattr(security, "hashlib", spy)
    first = security._dummy_hash()
    assert security._dummy_hash() == first and spy.take() == [], "no derivation to make it, even the first time"
    scheme, n, r, p, salt, digest = first.split("$")
    assert (scheme, int(n), int(r), int(p)) == ("scrypt", security.SCRYPT_N, security.SCRYPT_R, security.SCRYPT_P)
    assert len(security.base64.b64decode(digest)) == 32 and not security.needs_rehash(first)
    assert security.PAD_N == 2**12, "tests/conftest.py lowers it for the suite; production pads to SCRYPT_N"


# ----- 2. PT-18: sign-in only as JSON, only from this origin

LOGIN = {"username": "admin", "password": ADMIN_PASSWORD}
EVIL = "https://evil.example.ts.net:21234"


def test_pt18_a_sign_in_without_a_json_content_type_is_refused_before_the_password_is_checked(client) -> None:
    body = json.dumps(LOGIN)
    # PT-18's request: a no-cors fetch of an untyped Blob, from a page on another port of the tailnet's site.
    untyped = client.post("/api/auth/login", content=body, headers={"Origin": EVIL, "Sec-Fetch-Site": "same-site"})
    assert untyped.status_code == 403 and "set-cookie" not in untyped.headers
    assert client.post("/api/auth/login", content=body).status_code == 415, "no Content-Type at all"
    for kind in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x"):
        resp = client.post("/api/auth/login", content=body, headers={"Content-Type": kind})
        assert resp.status_code == 415 and "set-cookie" not in resp.headers, kind


def test_pt18_a_foreign_origin_is_refused_and_this_one_or_none_is_not(client) -> None:
    for headers in ({"Origin": EVIL}, {"Origin": "null"}, {"Origin": "http://testserver.evil"},
                    {"Origin": "http://testserver:8443"}, {"Sec-Fetch-Site": "cross-site"},
                    {"Sec-Fetch-Site": "same-site", "Origin": "http://testserver"}):
        resp = client.post("/api/auth/login", json=LOGIN, headers=headers)
        assert resp.status_code == 403 and "set-cookie" not in resp.headers, headers
        assert resp.json()["detail"] == "This request came from another site"
    # The web app and TV page (same origin), Android (OkHttp adds the charset), Roku and scripts (no Origin).
    for headers in ({"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}, {"Origin": "http://TESTSERVER"},
                    {"Content-Type": "application/json; charset=utf-8"}, {"Content-Type": "application/json"}):
        resp = client.post("/api/auth/login", content=json.dumps(LOGIN),
                           headers={"Content-Type": "application/json", **headers})
        assert resp.status_code == 200 and "set-cookie" in resp.headers, headers


def test_pt18_refused_cross_site_tries_spend_none_of_the_wrong_password_budget(client) -> None:
    wrong = json.dumps({"username": "admin", "password": "wrong-password-1"})
    for _ in range(8):  # more than login_failures_per_client (5)
        assert client.post("/api/auth/login", content=wrong).status_code == 415
        assert client.post("/api/auth/login", content=wrong, headers={
            "Origin": EVIL, "Content-Type": "application/json"}).status_code == 403
    assert client.post("/api/auth/login", json=LOGIN).status_code == 200, "this address isn't locked out"


def test_pt18_setup_and_device_sign_in_are_guarded_too(client) -> None:
    for path, body in (("/api/auth/setup", {"bootstrap_token": "x" * 16, "password": "y" * 16}),
                       ("/api/auth/device/start", {"client": "Evil TV"}),
                       ("/api/auth/device/poll", {"device_code": "abc"})):
        assert client.post(path, content=json.dumps(body)).status_code == 415, path
        assert client.post(path, json=body, headers={"Origin": EVIL}).status_code == 403, path
    started = client.post("/api/auth/device/start", json={"client": "TV"}, headers={"Origin": "http://testserver"})
    assert started.status_code == 200
    poll = client.post("/api/auth/device/poll", json={"device_code": started.json()["device_code"]})
    assert poll.status_code == 428, "the TV page's own poll still waits for approval"


def test_pt18_sign_out_refuses_another_origin_and_still_takes_no_body(authed) -> None:
    assert authed.post("/api/auth/logout", headers={"Origin": EVIL}).status_code == 403
    assert authed.get("/api/auth/session").json()["authenticated"] is True, "still signed in"
    # The web app, TV page and Roku sign out with no body and no Content-Type.
    assert authed.post("/api/auth/logout", headers={"Origin": "http://testserver"}).status_code == 204
    assert authed.get("/api/auth/session").json()["authenticated"] is False


# ----- 3. PT-16: the health list and on-demand check of downloads in progress


def _bad(client: TestClient, media_id: int) -> None:
    """What a check of the 40 % file stored before the fix ("34770 decoding errors in short samples")."""
    state = client.app.state.cs
    with state.db.connect() as conn:
        row = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id = ?", (media_id,)).fetchone()
    health.store(state.db, media_id, row["rel_path"], row["size"], row["mtime"], health._result(
        [{"code": "decode_errors", "severity": "bad", "message": "34770 decoding errors in short samples"}]))


def test_pt16_a_member_neither_sees_nor_counts_someone_elses_download_in_progress(
        authed, family, theirs) -> None:  # noqa: F811
    _bad(authed, theirs)
    admin = authed.get("/api/health").json()
    assert [i["id"] for i in admin["items"]] == [theirs] and admin["counts"]["bad"] == 1, "the admin sees all"
    assert family.get(f"/api/media/{theirs}").status_code == 404
    mine = family.get("/api/health").json()
    assert mine["items"] == [] and mine["counts"]["bad"] == 0, "no id, title or size of it"
    assert mine["total"] == admin["total"] - 1 and mine["checked"] == admin["checked"] - 1, "not counted either"
    listed = family.get("/api/media").json()["total"]
    assert mine["total"] == listed, "the health total is the media list's: no count oracle"
    # The checker busy on that file isn't named to the member.
    svc = health.service(authed.app.state.cs)
    svc.current = theirs
    try:
        assert family.get("/api/health").json()["checking"] is None
        assert authed.get("/api/health").json()["checking"] == theirs
    finally:
        svc.current = None


def test_pt16_a_member_who_can_reach_the_download_still_sees_it(authed, family, theirs) -> None:  # noqa: F811
    _bad(authed, theirs)
    assert family.put(f"/api/playback/{theirs}", json={"position": 0, "duration": 0}).status_code == 404
    with authed.app.state.cs.db.connect() as conn:  # a resume point on it (PT-13: Continue watching opens it)
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES('rowan', ?, 30, 100, ?)", (theirs, time.time()))
    assert family.get(f"/api/media/{theirs}").status_code == 200
    assert [i["id"] for i in family.get("/api/health").json()["items"]] == [theirs]


def test_pt16_a_file_still_downloading_is_not_checked(authed, family, theirs, monkeypatch,  # noqa: F811
                                                      fake_qbit) -> None:
    ran: list[str] = []
    # health.check's full signature (day 28 added media_root)
    monkeypatch.setattr(health, "check",
                        lambda path, kind=None, media_root=None: ran.append(str(path)) or health._result([]))
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES('rowan', ?, 30, 100, ?)", (theirs, time.time()))
    for who in (authed, family):  # the download's owner (the admin here) and a member who can reach it
        resp = who.post(f"/api/media/{theirs}/health/check")
        assert resp.status_code == 409 and "still downloading" in resp.json()["detail"]
    assert ran == [] and health.stored(authed.app.state.cs.db, theirs)["status"] == "unchecked", "nothing stored"
    # Finished, it is a library file like any other.
    from tests.test_watch_member_view import THEIRS

    fake_qbit.torrents[THEIRS].update(progress=1.0, state="uploading")
    authed.app.state.cs.qbit._read_cache.clear()
    assert authed.post(f"/api/media/{theirs}/health/check").json()["status"] == "ok" and len(ran) == 1


# ----- 4. PT-19: a member can't keep the checker busy

CHECKS = getattr(health_routes, "MEMBER_CHECKS", 6)  # a default: the test also runs before the fix (on-head.sh)


@pytest.fixture
def films(authed: TestClient, media_root) -> list[int]:
    folder = media_root / "Films" / "Checks"
    folder.mkdir(parents=True)
    for i in range(CHECKS + 2):
        (folder / f"Film.{i}.mkv").write_bytes(b"\x1a\x45\xdf\xa3" + bytes([i]) * 64)
    authed.app.state.cs.indexer.scan()
    return sorted(v for k, v in _ids(authed).items() if k.startswith("Films/Checks/"))


def test_pt19_a_members_checks_are_limited_and_a_current_result_is_returned_not_redone(authed, films,
                                                                                      monkeypatch) -> None:
    ran: list[str] = []
    monkeypatch.setattr(health, "check",  # health.check's full signature (day 28 added media_root)
                        lambda path, kind=None, media_root=None: ran.append(str(path)) or health._result([]))
    create(authed)
    rowan = member(authed)
    first = films[0]
    for _ in range(10):  # the same current file again and again: one check, then its stored result
        resp = rowan.post(f"/api/media/{first}/health/check")
        assert resp.status_code == 200 and resp.json()["status"] == "ok"
    assert len(ran) == 1
    for media_id in films[1:CHECKS]:
        assert rowan.post(f"/api/media/{media_id}/health/check").status_code == 200
    assert len(ran) == CHECKS
    over = rowan.post(f"/api/media/{films[CHECKS]}/health/check")
    assert over.status_code == 429 and int(over.headers["retry-after"]) > 0
    assert len(ran) == CHECKS, "refused before any decoding"
    # Another member has their own budget; the administrator's checks always run, current or not.
    create(authed, "sister")
    assert member(authed, "sister").post(f"/api/media/{films[-1]}/health/check").status_code == 200
    for _ in range(3):
        assert authed.post(f"/api/media/{first}/health/check").status_code == 200
    assert len(ran) == CHECKS + 4
