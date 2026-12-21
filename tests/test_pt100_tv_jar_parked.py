"""PT-100 (pentest cycle 33, docs/SECURITY.md "PT-100: the TV jar holds parked sessions"): the "Who's watching?" jar
held live device-session tokens, so whoever read the jar could set any of them as the session cookie and be that person
without the day-36 PIN lock on ``/tv/switch``. Now only the person the TV is on has a usable session; everyone else in
the jar is parked (refused by ``get_session``, as a browser's remembered accounts are) until ``/tv/switch`` swaps them
in one transaction."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from app import ratings
from app.config import Settings
from tests.test_d20_security import MEMBER, MEMBER_PASSWORD, lan, phone_signed_in
from tests.test_d20_whos import family_tv, link, people, switch


@pytest.fixture
def app(make_client: Callable[[Settings], TestClient], settings: Settings):
    client = make_client(settings.model_copy(update={
        "cookie_secure": True, "allow_http_lan_login": True, "direct_allow": ["192.168.1.0/24"]}))
    client.app.state.cs.auth.create_user(MEMBER, MEMBER_PASSWORD)
    return client.app


def jar_tokens(tv: TestClient) -> list[str]:
    jar = tv.cookies.get("cs_tv", path="/api/auth/tv")
    assert jar
    return jar.split(".")


def who_is(app, token: str) -> str | None:
    """The account a stolen token opens on the TV's own LAN port (a fresh client: no jar, no other cookie)."""
    thief = lan(app, "192.168.1.21")
    thief.headers["Cookie"] = f"cs_session={token}"
    body = thief.get("/api/auth/session").json()
    return body["username"] if body["authenticated"] else None


def test_a_jar_value_as_the_session_cookie_opens_only_the_person_the_tv_is_on(app) -> None:
    _, _, tv = family_tv(app)  # the member linked last: the TV is on the member
    opened = {t: who_is(app, t) for t in jar_tokens(tv)}
    assert sorted(v for v in opened.values() if v) == [MEMBER], opened  # the admin's jar entry opens nobody
    thief = lan(app, "192.168.1.21")
    admin_token = next(t for t, v in opened.items() if v is None)
    thief.headers["Cookie"] = f"cs_session={admin_token}"
    assert thief.get("/api/media").status_code == 401


def test_switching_parks_the_person_left_and_the_switch_still_works_both_ways(app) -> None:
    _, _, tv = family_tv(app)
    before = jar_tokens(tv)
    admin = next(p for p in people(tv) if p["name"] == "admin")
    assert switch(tv, admin["id"]).json()["username"] == "admin"
    assert [who_is(app, t) for t in before] == ["admin", None], "the member's token is parked now"
    assert tv.get("/api/auth/session").json()["username"] == "admin"
    member = next(p for p in people(tv) if p["name"] == MEMBER)
    assert switch(tv, member["id"]).json()["username"] == MEMBER
    assert [who_is(app, t) for t in jar_tokens(tv)] == [None, MEMBER]
    assert [(p["name"], p["current"]) for p in people(tv)] == [("admin", False), (MEMBER, True)]


def test_the_pin_lock_still_holds_with_parked_people(app) -> None:
    """The lock is the switch's: a parked grown-up is reached only through /tv/switch, which asks."""
    app.state.cs.auth.create_user("kid", MEMBER_PASSWORD)
    ratings.set_level(app.state.cs, "kid", "kids")
    ratings.set_pin(app.state.cs, "432165")
    admin_phone, kid_phone, tv = phone_signed_in(app), phone_signed_in(app, "kid", MEMBER_PASSWORD), lan(app)
    link(admin_phone, tv)
    people(tv)
    link(kid_phone, tv)
    listed = people(tv)
    admin = next(p for p in listed if p["name"] == "admin")
    assert admin["asks"] is True
    assert switch(tv, admin["id"]).status_code == 403
    assert [who_is(app, t) for t in jar_tokens(tv)] == [None, "kid"], "no way round the lock through the jar"


def test_a_jar_from_before_the_fix_is_parked_at_the_next_list(app) -> None:
    _, _, tv = family_tv(app)
    with app.state.cs.db.connect() as conn:
        conn.execute("UPDATE sessions SET parked = 0 WHERE kind = 'device'")  # the jar as an older server left it
    assert sorted(filter(None, (who_is(app, t) for t in jar_tokens(tv)))) == ["admin", MEMBER]
    people(tv)
    assert [who_is(app, t) for t in jar_tokens(tv)] == [None, MEMBER]
