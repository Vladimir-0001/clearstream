"""Day 20, "Who's watching?" on a shared living-room TV (docs/PLAY-NOW.md "Day 20: Who's watching?").

Each person links the TV once with their own phone (the code sign-in). The TV keeps its people's device sessions in an
HttpOnly jar cookie that only ``GET /api/auth/tv/people`` and ``POST /api/auth/tv/switch`` read; choosing a person
sets the session cookie to that person's session. Never another person's session or Continue watching; the day-20 LAN
rules (tests/test_d20_security.py) hold for the jar too."""

from __future__ import annotations

import time
from collections.abc import Callable

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from tests.test_d20_security import LAN, MEMBER, MEMBER_PASSWORD, PUBLIC, https, lan, phone_signed_in

FILM = 5400.0


@pytest.fixture
def app(make_client: Callable[[Settings], TestClient], settings: Settings):
    """Production's LAN settings (as tests/test_d20_security.py), with a member."""
    client = make_client(settings.model_copy(update={
        "cookie_secure": True, "allow_http_lan_login": True, "direct_allow": ["192.168.1.0/24"]}))
    client.app.state.cs.auth.create_user(MEMBER, MEMBER_PASSWORD)
    return client.app


def link(phone: TestClient, tv: TestClient) -> httpx.Response:
    """The TV web app's code sign-in: started and polled by the TV (no token asked), approved from the phone."""
    d = tv.post("/api/auth/device/start", json={"client": "Clearstream TV (tizen)"}).json()
    assert phone.post("/api/auth/device/approve", json={"user_code": d["user_code"]}).status_code == 200
    polled = tv.post("/api/auth/device/poll", json={"device_code": d["device_code"]})
    assert polled.status_code == 200, polled.text
    assert "token" not in polled.json()
    tv.headers["X-CSRF-Token"] = polled.json()["csrf_token"]
    return polled


def people(tv: TestClient) -> list[dict]:
    resp = tv.get("/api/auth/tv/people")
    assert resp.status_code == 200, resp.text
    return resp.json()["people"]


def switch(tv: TestClient, person_id: int) -> httpx.Response:
    resp = tv.post("/api/auth/tv/switch", json={"id": person_id})
    if resp.status_code == 200:
        tv.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    return resp


def family_tv(app) -> tuple[TestClient, TestClient, TestClient]:
    """The admin and the member each link the LAN-port TV from their own phone (HTTPS); the member linked last."""
    admin_phone, member_phone, tv = phone_signed_in(app), phone_signed_in(app, MEMBER, MEMBER_PASSWORD), lan(app)
    link(admin_phone, tv)
    assert [p["name"] for p in people(tv)] == ["admin"]
    link(member_phone, tv)  # "Add a person"
    people(tv)  # the TV lists again after every link, which keeps the new person
    return admin_phone, member_phone, tv


def _film(tv: TestClient) -> int:
    tv.app.state.cs.indexer.scan()
    items = tv.get("/api/media", params={"page_size": 50}).json()["items"]
    return int(next(i["id"] for i in items if i["kind"] == "video"))


def test_each_person_links_once_and_the_tv_lists_them_in_link_order(app) -> None:
    _, _, tv = family_tv(app)
    listed = people(tv)
    assert [(p["name"], p["current"]) for p in listed] == [("admin", False), (MEMBER, True)]
    assert tv.get("/api/auth/session").json()["username"] == MEMBER
    # Ids are the rows Settings → Devices shows; tokens never leave the server in a body.
    with app.state.cs.db.connect() as conn:
        ids = {r[1]: r[0] for r in conn.execute("SELECT rowid, username FROM sessions WHERE kind = 'device'")}
    assert {p["name"]: p["id"] for p in listed} == ids
    assert set(listed[0]) == {"id", "name", "current", "asks", "pin"}  # day 36: "asks" (the ratings lock), no secret


def test_the_jar_is_httponly_and_goes_only_to_the_who_s_watching_routes_over_the_lan(app) -> None:
    admin_phone, tv = phone_signed_in(app), lan(app)
    link(admin_phone, tv)
    resp = tv.get("/api/auth/tv/people")
    jar = next(v for v in resp.headers.get_list("set-cookie") if v.startswith("cs_tv="))
    assert "HttpOnly" in jar and "Path=/api/auth/tv" in jar and "SameSite=strict" in jar
    assert "Secure" not in jar  # the LAN port is plain http, as its session cookie
    assert "Max-Age=15552000" in jar  # 180 days: no session in it outlives the cap
    seen: list[str] = []
    tv.event_hooks["request"] = [lambda r: seen.append(f"{r.url.path} {r.headers.get('cookie', '')}")]
    tv.get("/api/media")
    tv.get("/api/auth/session")
    tv.get("/api/auth/tv/people")
    assert all("cs_tv=" not in s for s in seen[:2]), "the people's tokens don't ride along on every request"
    assert "cs_tv=" in seen[2]


def test_switching_gives_the_tv_exactly_that_person_s_session(app) -> None:
    _, _, tv = family_tv(app)
    admin = next(p for p in people(tv) if p["name"] == "admin")
    chosen = switch(tv, admin["id"])
    assert chosen.status_code == 200, chosen.text
    body = chosen.json()
    assert body["username"] == "admin" and body["authenticated"] is True
    assert body["admin"] is False, "a LAN-port session never administers (PT-65)"
    assert tv.get("/api/auth/session").json()["username"] == "admin"
    assert tv.get("/api/auth/session").json()["csrf_token"] == body["csrf_token"]
    assert [(p["name"], p["current"]) for p in people(tv)] == [("admin", True), (MEMBER, False)]
    # The cookie set is the TV's session cookie for that person, nothing else.
    assert any(v.startswith("cs_session=") and "HttpOnly" in v for v in chosen.headers.get_list("set-cookie"))
    # And back: the member's session was kept in the jar, not ended.
    member = next(p for p in people(tv) if p["name"] == MEMBER)
    assert switch(tv, member["id"]).json()["username"] == MEMBER


def test_never_another_person_s_continue_watching(app) -> None:
    admin_phone, member_phone, tv = family_tv(app)
    media_id = _film(tv)
    saved = admin_phone.put(f"/api/playback/{media_id}", json={"position": 1200.0, "duration": FILM,
                                                              "observed_at": time.time()})
    assert saved.status_code == 204, saved.text
    assert tv.get("/api/auth/session").json()["username"] == MEMBER
    assert tv.get("/api/playback").json() == [], "the member's TV shows the member's row: empty"
    admin = next(p for p in people(tv) if p["name"] == "admin")
    switch(tv, admin["id"])
    rows = tv.get("/api/playback").json()
    assert [r["media"]["id"] for r in rows] == [media_id]
    assert rows[0]["saved_from"]["here"] is False, "the admin's phone point: a pick-up for the admin only"
    member = next(p for p in people(tv) if p["name"] == MEMBER)
    switch(tv, member["id"])
    assert tv.get("/api/playback").json() == []


def test_only_a_session_in_this_tv_s_jar_can_be_chosen(app) -> None:
    admin_phone, member_phone, tv = family_tv(app)
    with app.state.cs.db.connect() as conn:
        phone_ids = [r[0] for r in conn.execute("SELECT rowid FROM sessions WHERE kind != 'device'")]
    assert phone_ids
    for other in [*phone_ids, 0, 999]:
        refused = switch(tv, other)
        assert refused.status_code == 404, refused.text
        assert refused.json()["detail"] == "That person isn't on this TV any more."
    assert tv.get("/api/auth/session").json()["username"] == MEMBER, "a refused switch changes nothing"
    # Another TV (no jar) can't choose this TV's people by id.
    elsewhere = lan(app, "192.168.1.23")
    admin = next(p for p in people(tv) if p["name"] == "admin")
    assert elsewhere.get("/api/auth/tv/people").json() == {"people": []}
    assert switch(elsewhere, admin["id"]).status_code == 404
    assert elsewhere.get("/api/auth/session").json()["authenticated"] is False


def test_a_person_who_removes_the_tv_in_settings_devices_drops_out(app) -> None:
    _, member_phone, tv = family_tv(app)
    member = next(p for p in people(tv) if p["name"] == MEMBER)
    devices = member_phone.get("/api/auth/devices").json()
    tv_row = next(d for d in devices if d["kind"] == "device")
    assert tv_row["id"] == member["id"]
    assert member_phone.delete(f"/api/auth/devices/{tv_row['id']}").status_code == 204
    assert tv.get("/api/auth/session").json()["authenticated"] is False
    assert [(p["name"], p["current"]) for p in people(tv)] == [("admin", False)], "the others stay"
    assert switch(tv, member["id"]).status_code == 404
    admin = people(tv)[0]
    assert switch(tv, admin["id"]).json()["username"] == "admin"
    # A disabled account drops out too (get_session's own rule).
    app.state.cs.auth.create_user("cousin", MEMBER_PASSWORD)
    link(phone_signed_in(app, "cousin", MEMBER_PASSWORD), tv)
    with app.state.cs.db.connect() as conn:
        conn.execute("UPDATE users SET disabled = 1 WHERE username = 'cousin'")
    assert [p["name"] for p in people(tv)] == ["admin"]


def test_a_password_typed_on_the_tv_is_never_kept_and_ends_when_someone_is_chosen(app) -> None:
    admin_phone, tv = phone_signed_in(app), lan(app)
    link(admin_phone, tv)
    people(tv)
    app.state.cs.auth.create_user("cousin", MEMBER_PASSWORD)
    link(phone_signed_in(app, "cousin", MEMBER_PASSWORD), tv)
    assert [p["name"] for p in people(tv)] == ["admin", "cousin"]
    # A member types a password on the TV's sign-in form: that sign-in ends the session it replaces (login's own
    # rule, another member's link here); the TV web app offers the form only to a TV nobody has linked.
    signed = tv.post("/api/auth/login", json={"username": MEMBER, "password": MEMBER_PASSWORD})
    assert signed.status_code == 200
    tv.headers["X-CSRF-Token"] = signed.json()["csrf_token"]
    assert [(p["name"], p["current"]) for p in people(tv)] == [("admin", False)], "no password session in the jar"
    switch(tv, people(tv)[0]["id"])
    with app.state.cs.db.connect() as conn:
        left = [r[0] for r in conn.execute("SELECT username FROM sessions WHERE kind = 'browser' AND username = ?",
                                           (MEMBER,))]
    assert left == [], "the member's password session on the TV ended: nothing stays signed in unseen"


def test_linking_the_same_account_again_replaces_its_old_link(app) -> None:
    admin_phone, tv = phone_signed_in(app), lan(app)
    link(admin_phone, tv)
    first = people(tv)[0]["id"]
    link(admin_phone, tv)
    again = people(tv)
    assert [p["name"] for p in again] == ["admin"] and again[0]["id"] != first and again[0]["current"]
    with app.state.cs.db.connect() as conn:
        assert [r[0] for r in conn.execute("SELECT rowid FROM sessions WHERE kind = 'device'")] == [again[0]["id"]]


def test_a_switch_keeps_the_tv_s_own_code_sign_in_even_if_it_was_never_listed(app) -> None:
    # The list after a link can fail (the Wi-Fi drops at that moment): the person linked is the TV's session but not in
    # the jar yet. Switching away keeps them, so nobody falls off the TV unseen.
    member_phone, admin_phone, tv = phone_signed_in(app, MEMBER, MEMBER_PASSWORD), phone_signed_in(app), lan(app)
    link(member_phone, tv)
    member = people(tv)[0]
    link(admin_phone, tv)  # no list after it
    assert switch(tv, member["id"]).json()["username"] == MEMBER
    assert [(p["name"], p["current"]) for p in people(tv)] == [(MEMBER, True), ("admin", False)]


def test_the_lan_rules_hold_a_jar_copied_to_the_https_address_opens_nobody(app) -> None:
    _, _, tv = family_tv(app)
    jar = tv.cookies.get("cs_tv", path="/api/auth/tv")
    assert jar and jar.count(".") == 1
    stolen = https(app, "203.0.113.9")
    stolen.headers["Cookie"] = f"__Host-cs_tv={jar}"
    assert stolen.get("/api/auth/tv/people").json() == {"people": []}, "LAN sessions are listed only on the LAN port"
    assert switch(stolen, 1).status_code == 404
    plain = https(app, "203.0.113.9")
    plain.headers["Cookie"] = f"cs_tv={jar}"
    assert plain.get("/api/auth/tv/people").json() == {"people": []}, "over https only the __Host- jar is read"


def test_a_tossed_second_jar_is_read_as_none(app) -> None:
    _, _, tv = family_tv(app)
    jar = tv.cookies.get("cs_tv", path="/api/auth/tv")
    tossed = lan(app)
    tossed.headers["Cookie"] = f"cs_tv={jar}; cs_tv=someone-elses"
    assert tossed.get("/api/auth/tv/people").json() == {"people": []}
    assert switch(tossed, 1).status_code == 404


def test_over_https_the_jar_is_a_host_cookie(app) -> None:
    """A TV that reaches the app over HTTPS (Tailscale Serve): __Host-cs_tv, Secure, Path=/."""
    phone, tv = phone_signed_in(app), https(app, "100.64.1.9")
    link(phone, tv)
    resp = tv.get("/api/auth/tv/people")
    assert [p["name"] for p in resp.json()["people"]] == ["admin"]
    jar = next(v for v in resp.headers.get_list("set-cookie") if v.startswith("__Host-cs_tv="))
    assert "Secure" in jar and "Path=/" in jar and "HttpOnly" in jar and "Domain" not in jar
    assert tv.get("/api/auth/tv/people").headers.get("set-cookie") is None, "unchanged: not set again"


def test_switch_is_refused_from_another_site(app) -> None:
    _, _, tv = family_tv(app)
    resp = tv.post("/api/auth/tv/switch", json={"id": 1}, headers={"Origin": "http://192.168.1.12:9999"})
    assert resp.status_code == 403
    resp = tv.post("/api/auth/tv/switch", content=b'{"id": 1}', headers={"Content-Type": "text/plain"})
    assert resp.status_code == 415
    assert LAN.startswith("http://") and PUBLIC.startswith("https://")
