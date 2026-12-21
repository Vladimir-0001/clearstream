"""Day 32, the owner's P0 ("account switcher need to save account cookies or else it's just a glorified sign out
button"): a device remembers several signed-in accounts, so switching is one tap and no password.

docs/SECURITY.md "Day 32: remembered accounts". The model under test:

- every remembered account keeps its OWN server-issued session (a row in ``sessions``); no password is stored anywhere;
- the active account's session stays in the usual session cookie; the others' tokens ride in a second HttpOnly cookie
  (``cs_accounts``, ``__Host-`` over https), never in a body, never in storage a script can read;
- switching swaps the two, so no session is destroyed; "Sign out" ends only the active one; "Sign out of all accounts
  on this device" ends every one; an account's password reset, disabling or deletion ends its remembered session
  everywhere (the rows are gone: nothing to switch to);
- at most ``MAX_REMEMBERED`` accounts per device; the administrator's account asks for its password to be switched
  INTO (it was one password away before this change; it stays so by default).
"""

from __future__ import annotations

import contextlib
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import security
from app.routers import torrents
from tests.conftest import ADMIN_PASSWORD, login
from tests.helpers import screen
from tests.test_accounts import MEMBER_PASSWORD, create

OTHERS = "cs_accounts"


def sign_in(device: TestClient, name: str, password: str = MEMBER_PASSWORD) -> dict[str, Any]:
    """Sign ``name`` in on this device (one cookie jar) the way the sign-in form does: a browser page's POST sends an
    Origin (a Roku's or the Android app's does not, and keeps no other account: test_security_d8/d9b)."""
    device.headers.setdefault("Origin", "http://testserver")
    answer = device.post("/api/auth/login", json={"username": name, "password": password})
    assert answer.status_code == 200, answer.text
    device.headers["X-CSRF-Token"] = answer.json()["csrf_token"]
    return dict(answer.json())


def household(admin: TestClient, *names: str) -> TestClient:
    """The administrator creates ``names``; returns one fresh device (a browser's cookie jar, nobody signed in)."""
    login(admin)
    for name in names:
        create(admin, name)
    return screen(admin)


def tiles(answer: dict[str, Any]) -> list[str]:
    return [a["username"] for a in answer["accounts"]]


def rows(admin: TestClient) -> list[str]:
    with admin.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        return [r[0] for r in conn.execute("SELECT username FROM sessions ORDER BY rowid")]


def test_a_second_sign_in_keeps_the_first_account_signed_in(client: TestClient) -> None:
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    ben = sign_in(device, "sbx-ben")
    assert ben["username"] == "sbx-ben"
    assert tiles(ben) == ["sbx-anna"], "before: signing in as ben ended anna's session, nothing was remembered"
    assert sorted(r for r in rows(client) if r != "admin") == ["sbx-anna", "sbx-ben"]
    assert tiles(device.get("/api/auth/session").json()) == ["sbx-anna"]


def test_switching_is_one_call_with_no_password_and_ends_no_session(client: TestClient) -> None:
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    sign_in(device, "sbx-ben")
    before = sorted(rows(client))
    logins = []
    original = security.AuthService.check_credentials

    def counting(self: Any, *a: Any, **k: Any) -> bool:
        logins.append(a[0])
        return original(self, *a, **k)

    security.AuthService.check_credentials = counting  # type: ignore[method-assign]
    try:
        answer = device.post("/api/auth/switch", json={"username": "sbx-anna"})
        assert answer.status_code == 200, answer.text
        anna = answer.json()
        assert anna["username"] == "sbx-anna" and tiles(anna) == ["sbx-ben"]
        device.headers["X-CSRF-Token"] = anna["csrf_token"]
        assert device.get("/api/auth/session").json()["username"] == "sbx-anna"
        back = device.post("/api/auth/switch", json={"username": "sbx-ben"})
        assert back.status_code == 200 and back.json()["username"] == "sbx-ben"
    finally:
        security.AuthService.check_credentials = original  # type: ignore[method-assign]
    assert logins == [], "a switch never checks a password"
    assert sorted(rows(client)) == before, "a switch destroys and creates no session"


def test_a_household_tapping_between_profiles_is_not_held_to_the_sign_in_budget(client: TestClient) -> None:
    """Found in a real WebKit run: switch sat in the 10-a-minute sign-in bucket, so the 11th tap from one address
    (a family on one router) answered 429. A switch holds a session already; only the password is guarded."""
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    answer = sign_in(device, "sbx-ben")
    for i in range(30):
        name = "sbx-anna" if i % 2 == 0 else "sbx-ben"
        answer = device.post("/api/auth/switch", json={"username": name})
        assert answer.status_code == 200, (i, answer.status_code, answer.text)
        device.headers["X-CSRF-Token"] = answer.json()["csrf_token"]


def test_tokens_stay_in_httponly_cookies_and_never_in_an_answer(client: TestClient) -> None:
    device = household(client, "sbx-anna", "sbx-ben")
    first = sign_in(device, "sbx-anna")
    answer = device.post("/api/auth/login", json={"username": "sbx-ben", "password": MEMBER_PASSWORD})
    jar = {c.name: c for c in device.cookies.jar}
    assert OTHERS in jar and "cs_session" in jar
    # The Set-Cookie of the answer: HttpOnly, the session cookie's SameSite, the whole site.
    sets = [v for k, v in answer.headers.multi_items() if k == "set-cookie" and v.startswith(OTHERS + "=")]
    assert len(sets) == 1
    assert "HttpOnly" in sets[0] and "Path=/" in sets[0] and "SameSite=" in sets[0], sets[0]
    # No token (the cookie's values) in any answer a script can read.
    secrets = [jar[OTHERS].value, jar["cs_session"].value, *jar[OTHERS].value.split(".")]
    for text in (answer.text, device.get("/api/auth/session").text, first["csrf_token"]):
        assert not any(s and s in text for s in secrets)


def test_sign_out_ends_only_the_active_account_and_the_others_stay_one_tap_away(client: TestClient) -> None:
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    sign_in(device, "sbx-ben")
    assert device.post("/api/auth/logout").status_code == 204
    assert sorted(r for r in rows(client) if r != "admin") == ["sbx-anna"], "ben's session ended, anna's stands"
    signed_out = device.get("/api/auth/session").json()
    assert signed_out["authenticated"] is False
    assert tiles(signed_out) == ["sbx-anna"], "the sign-in page can offer the accounts this device remembers"
    back = device.post("/api/auth/switch", json={"username": "sbx-anna"})
    assert back.status_code == 200 and back.json()["username"] == "sbx-anna" and back.json()["accounts"] == []


def test_sign_out_of_all_accounts_on_this_device_ends_every_session(client: TestClient) -> None:
    device = household(client, "sbx-anna", "sbx-ben", "sbx-cy")
    for name in ("sbx-anna", "sbx-ben", "sbx-cy"):
        sign_in(device, name)
    other = screen(client)  # anna on another device keeps her session there
    sign_in(other, "sbx-anna")
    assert device.post("/api/auth/logout/all").status_code == 204
    assert sorted(r for r in rows(client) if r != "admin") == ["sbx-anna"], "only the other device's own remains"
    after = device.get("/api/auth/session").json()
    assert after["authenticated"] is False and after["accounts"] == []
    assert {c.name for c in device.cookies.jar} & {"cs_session", OTHERS} == set(), "both cookies are cleared"
    assert device.post("/api/auth/switch", json={"username": "sbx-anna"}).status_code == 404
    assert other.get("/api/auth/session").json()["username"] == "sbx-anna"


def test_sign_out_of_all_works_with_only_remembered_accounts_left(client: TestClient) -> None:
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    sign_in(device, "sbx-ben")
    device.post("/api/auth/logout")  # ben signs out; anna is remembered, nobody is active
    assert device.post("/api/auth/logout/all").status_code == 204
    assert [r for r in rows(client) if r != "admin"] == []


def test_a_password_reset_ends_the_remembered_session_on_every_device(client: TestClient) -> None:
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    sign_in(device, "sbx-ben")
    assert client.patch("/api/admin/accounts/sbx-anna", json={"password": "another-pass-1234"}).status_code == 204
    after = device.get("/api/auth/session").json()
    assert after["username"] == "sbx-ben" and after["accounts"] == [], "anna is gone from the tiles"
    assert device.post("/api/auth/switch", json={"username": "sbx-anna"}).status_code == 404
    assert device.post("/api/auth/login", json={"username": "sbx-anna", "password": MEMBER_PASSWORD}).status_code == 401


def test_the_administrators_sign_out_of_an_account_and_disabling_and_deleting_end_it_too(client: TestClient) -> None:
    device = household(client, "sbx-anna", "sbx-ben", "sbx-cy", "sbx-di")
    for name in ("sbx-anna", "sbx-ben", "sbx-cy", "sbx-di"):
        sign_in(device, name)
    assert tiles(device.get("/api/auth/session").json()) == ["sbx-cy", "sbx-ben", "sbx-anna"]
    assert client.post("/api/admin/accounts/sbx-anna/sign-out").status_code == 204  # the administrator's "Forget"
    assert client.patch("/api/admin/accounts/sbx-ben", json={"disabled": True}).status_code == 204
    assert client.delete("/api/admin/accounts/sbx-cy").status_code == 204  # the administrator is signed in: it is done
    live = tiles(device.get("/api/auth/session").json())
    assert "sbx-anna" not in live and "sbx-ben" not in live
    for gone in ("sbx-anna", "sbx-ben", "sbx-cy"):
        assert device.post("/api/auth/switch", json={"username": gone}).status_code == 404


def test_at_most_six_accounts_are_remembered_and_the_oldest_leaves_first(client: TestClient) -> None:
    names = [f"sbx-u{i}" for i in range(8)]
    device = household(client, *names)
    for name in names:
        answer = sign_in(device, name)
    assert answer["username"] == "sbx-u7"
    assert tiles(answer) == ["sbx-u6", "sbx-u5", "sbx-u4", "sbx-u3", "sbx-u2"], "the active one and 5 remembered = 6"
    left = sorted(r for r in rows(client) if r != "admin")
    assert left == sorted(names[2:]), "the two oldest sessions were ended, not just forgotten by the cookie"


def test_signing_in_again_as_a_remembered_account_replaces_its_session_not_the_others(client: TestClient) -> None:
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    sign_in(device, "sbx-ben")
    answer = sign_in(device, "sbx-anna")
    assert answer["username"] == "sbx-anna" and tiles(answer) == ["sbx-ben"]
    assert sorted(r for r in rows(client) if r != "admin") == ["sbx-anna", "sbx-ben"], "one session each"


def test_switching_to_a_name_this_device_never_signed_in_is_refused(client: TestClient) -> None:
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    for name in ("sbx-ben", "nobody", "admin", "sbx-anna"):  # not signed in here, unknown, the administrator, itself
        answer = device.post("/api/auth/switch", json={"username": name})
        assert answer.status_code == 404, (name, answer.text)
    assert device.get("/api/auth/session").json()["username"] == "sbx-anna"


def test_a_damaged_or_forged_cookie_is_no_remembered_account_and_no_error(client: TestClient) -> None:
    device = household(client, "sbx-anna")
    sign_in(device, "sbx-anna")
    for junk in ("", "x", "a.b.c", "." * 40, "A" * 5000, ".".join(["A" * 43] * 40)):
        device.cookies.set(OTHERS, junk)
        answer = device.get("/api/auth/session")
        assert answer.status_code == 200 and answer.json()["accounts"] == [], junk[:20]


def test_only_cookie_sessions_are_remembered_a_tv_session_is_never_parked(client: TestClient) -> None:
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    with client.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        conn.execute("UPDATE sessions SET kind = 'device' WHERE username = 'sbx-anna'")
    ben = sign_in(device, "sbx-ben")
    assert tiles(ben) == [], "a TV's session is not a household device's remembered account"


# ----- the administrator's account

def admin_remembered(client: TestClient) -> TestClient:
    """A device where the administrator signed in, then a member did."""
    device = household(client, "sbx-anna")
    sign_in(device, "admin", ADMIN_PASSWORD)
    sign_in(device, "sbx-anna")
    return device


def test_the_administrator_is_remembered_but_switching_into_it_asks_for_the_password(client: TestClient) -> None:
    device = admin_remembered(client)
    session = device.get("/api/auth/session").json()
    assert session["accounts"] == [{"username": "admin", "avatar": None, "asks": True, "pin": False}], session["accounts"]
    refused = device.post("/api/auth/switch", json={"username": "admin"})
    assert refused.status_code == 403 and refused.json()["reason"] == "password", refused.text
    assert device.get("/api/auth/session").json()["username"] == "sbx-anna", "still anna"
    wrong = device.post("/api/auth/switch", json={"username": "admin", "password": "wrong-password-1"})
    assert wrong.status_code == 401
    assert device.get("/api/auth/session").json()["username"] == "sbx-anna"
    right = device.post("/api/auth/switch", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert right.status_code == 200 and right.json()["username"] == "admin" and right.json()["admin"] is True
    # Back to a member: one tap, no password (the administrator's session stays remembered the other way round).
    device.headers["X-CSRF-Token"] = right.json()["csrf_token"]
    assert device.post("/api/auth/switch", json={"username": "sbx-anna"}).status_code == 200


def test_the_administrator_password_gate_can_be_switched_off_for_a_trusted_home(
        make_client: Any, settings: Any) -> None:
    settings.switch_admin_asks_password = False
    client = make_client(settings)
    device = admin_remembered(client)
    assert device.get("/api/auth/session").json()["accounts"][0]["asks"] is False
    assert device.post("/api/auth/switch", json={"username": "admin"}).status_code == 200


def test_a_wrong_password_for_the_administrator_counts_against_the_sign_in_guard(client: TestClient) -> None:
    device = admin_remembered(client)
    codes = [device.post("/api/auth/switch", json={"username": "admin", "password": f"wrong-password-{i}"}).status_code
             for i in range(12)]
    assert 429 in codes, codes  # the same guard as sign-in: no way to guess the password through the switch


# ----- member privacy

def test_a_members_answers_are_the_same_whatever_another_member_does_on_another_device(
        client: TestClient, monkeypatch: Any) -> None:
    """The privacy gate (card rule 9): the remembered accounts are this browser's own cookie. Another member's
    sign-in, switching and sign-out on ANOTHER device add no state A can read. Caps shrunk to 1 as the downloads
    team's tests do."""
    monkeypatch.setattr(torrents, "GUARD_CAP", 1)
    anna_device = household(client, "sbx-anna", "sbx-ben", "sbx-cy")
    sign_in(anna_device, "sbx-anna")

    def seen() -> list[tuple[Any, ...]]:
        answer = anna_device.get("/api/auth/session").json()
        answer.pop("csrf_token", None)
        return [tuple(sorted((k, repr(v)) for k, v in answer.items()))]

    before = seen()
    ben_device = screen(client)
    sign_in(ben_device, "sbx-ben")
    sign_in(ben_device, "sbx-cy")
    ben_device.post("/api/auth/switch", json={"username": "sbx-ben"})
    ben_device.post("/api/auth/logout/all")
    assert seen() == before, "member A's identity answer changed when B signed in, switched and signed out elsewhere"
    assert b"sbx-ben" not in repr(seen()).encode() and b"sbx-cy" not in repr(seen()).encode()


def test_a_cookie_from_another_device_names_no_account_on_this_one_until_its_own_session_is_valid(
        client: TestClient) -> None:
    """The container carries only the tokens this device signed in with; a name is shown only for a token that is a
    live session, and a switch needs that same token: guessing a name gets 404, never a session."""
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    thief = screen(client)
    thief.cookies.set(OTHERS, "A" * 43)
    sign_in(thief, "sbx-ben")
    assert tiles(thief.get("/api/auth/session").json()) == [], "a made-up token is dropped, not trusted"
    assert thief.post("/api/auth/switch", json={"username": "sbx-anna"}).status_code == 404


def test_someone_else_parks_the_active_account_and_the_next_sign_in_keeps_it(client: TestClient) -> None:
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    answer = device.post("/api/auth/add")
    assert answer.status_code == 200 and answer.json()["authenticated"] is False
    assert tiles(answer.json()) == ["sbx-anna"], "the sign-in page offers the account that was just active"
    assert device.get("/api/auth/session").json()["authenticated"] is False
    assert [r for r in rows(client) if r != "admin"] == ["sbx-anna"], "nothing ended: it was parked"
    ben = sign_in(device, "sbx-ben")
    assert tiles(ben) == ["sbx-anna"]
    assert device.post("/api/auth/switch", json={"username": "sbx-anna"}).json()["username"] == "sbx-anna"


def test_a_sign_in_without_an_origin_is_one_cookie_line_and_keeps_no_other_account(client: TestClient) -> None:
    """A Roku's or the Android app's jar parser reads Set-Cookie lines one by one (PT-20/PT-24): only a browser page
    (it sends an Origin) parks accounts and writes the container; everything else keeps the one-cookie behaviour."""
    device = household(client, "sbx-anna", "sbx-ben")
    for name in ("sbx-anna", "sbx-ben"):
        device.headers.pop("Origin", None)
        answer = device.post("/api/auth/login", json={"username": name, "password": MEMBER_PASSWORD})
        assert answer.status_code == 200, answer.text
        lines = answer.headers.get_list("set-cookie")
        assert len(lines) == 1 and lines[0].startswith("cs_session="), lines
        assert tiles(answer.json()) == [], "no Origin: nothing is parked, nothing remembered"
    assert OTHERS not in device.cookies


def test_a_browser_sign_in_with_no_container_adds_no_deletion_line(client: TestClient) -> None:
    device = household(client, "sbx-anna")
    device.headers["Origin"] = "http://testserver"
    answer = device.post("/api/auth/login", json={"username": "sbx-anna", "password": MEMBER_PASSWORD})
    assert answer.status_code == 200, answer.text
    assert [v for v in answer.headers.get_list("set-cookie") if v.startswith(OTHERS)] == []


# ----- The desk's security review of #444 (High): the administrator's password gate was UI-only. A remembered account's
# raw session token sat in the container cookie and get_session took it anywhere, so anyone on the device could copy it
# (DevTools), set it as the session cookie of a fresh client and be the administrator with no password. A remembered
# session is now PARKED (sessions.parked): get_session refuses it, and only /api/auth/switch, after its checks, un-parks
# it (and parks the account that was active) in one transaction.


def container_tokens(device: TestClient) -> list[str]:
    return str(next(c.value for c in device.cookies.jar if c.name == OTHERS)).split(".")


def thief_with(client: TestClient, token: str) -> TestClient:
    """A fresh client (nothing signed in) whose session cookie is a token copied out of someone's cookie jar."""
    thief = screen(client)
    thief.cookies.set("cs_session", token)
    return thief


def test_a_parked_administrator_token_is_no_session_whoever_presents_it(client: TestClient) -> None:
    device = admin_remembered(client)  # the administrator signed in first, then a member: the admin is parked
    (admin_token,) = container_tokens(device)
    thief = thief_with(client, admin_token)
    assert thief.get("/api/auth/session").json()["authenticated"] is False, "before: the administrator, no password"
    assert thief.get("/api/auth/devices").status_code == 401
    # The same account is still one password away for the device that holds it.
    right = device.post("/api/auth/switch", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert right.status_code == 200 and right.json()["admin"] is True


def test_a_parked_members_token_is_no_session_either(client: TestClient) -> None:
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    sign_in(device, "sbx-ben")  # anna is parked
    (anna_token,) = container_tokens(device)
    thief = thief_with(client, anna_token)
    assert thief.get("/api/auth/session").json()["authenticated"] is False
    assert thief.get("/api/auth/devices").status_code == 401


def test_after_a_switch_the_old_active_token_is_parked_and_refused_and_the_new_one_works(client: TestClient) -> None:
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    sign_in(device, "sbx-ben")
    old_active = str(next(c.value for c in device.cookies.jar if c.name == "cs_session"))
    (parked,) = container_tokens(device)
    answer = device.post("/api/auth/switch", json={"username": "sbx-anna"})
    assert answer.status_code == 200, answer.text
    new_active = str(next(c.value for c in device.cookies.jar if c.name == "cs_session"))
    assert new_active == parked and container_tokens(device) == [old_active], "the two tokens traded places"
    assert thief_with(client, old_active).get("/api/auth/session").json()["authenticated"] is False, "ben is parked"
    assert thief_with(client, new_active).get("/api/auth/session").json()["username"] == "sbx-anna"
    with client.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        flags = sorted(r[0] for r in conn.execute("SELECT parked FROM sessions WHERE username != 'admin'"))
    assert flags == [0, 1], "one usable session, one parked"


def test_someone_else_parks_the_active_token_so_a_copy_of_it_is_no_session(client: TestClient) -> None:
    device = household(client, "sbx-anna")
    sign_in(device, "sbx-anna")
    token = str(next(c.value for c in device.cookies.jar if c.name == "cs_session"))
    assert thief_with(client, token).get("/api/auth/session").json()["username"] == "sbx-anna"
    device.post("/api/auth/add")
    assert thief_with(client, token).get("/api/auth/session").json()["authenticated"] is False
    assert container_tokens(device) == [token], "this device still has it as a tile"


def test_a_token_in_the_container_that_is_not_parked_is_no_tile_and_no_switch(client: TestClient) -> None:
    """The container cookie is the device's own claim: an account's live, usable token placed there (copied from
    another device's session cookie) is neither a tile nor a switch target, so it can't be made to look parked.
    Day 32 r3: a session check makes it the session cookie (the repair after a lost switch answer), which is what
    the copied token already was; it is still no tile, and nothing about it is parked or ended."""
    other = household(client, "sbx-anna")
    sign_in(other, "sbx-anna")
    live = str(next(c.value for c in other.cookies.jar if c.name == "cs_session"))
    device = screen(client)
    device.headers["Origin"] = "http://testserver"
    device.cookies.set(OTHERS, live)
    assert tiles(device.get("/api/auth/session").json()) == []
    assert device.post("/api/auth/switch", json={"username": "sbx-anna"}).status_code == 404
    assert other.get("/api/auth/session").json()["username"] == "sbx-anna", "and nobody was signed out by trying"


def test_a_switch_ends_a_duplicate_remembered_session_of_the_same_account(client: TestClient) -> None:
    """Two parked sessions of one name in the container (a hand-made cookie, or a bug) leave one, and the active
    account's own is the one kept: the duplicate's row is gone, not left usable somewhere."""
    first = household(client, "sbx-anna", "sbx-ben")
    sign_in(first, "sbx-anna")
    sign_in(first, "sbx-ben")
    second = screen(client)
    sign_in(second, "sbx-anna")
    sign_in(second, "sbx-ben")
    (a1,), (a2,) = container_tokens(first), container_tokens(second)
    for cookie in first.cookies.jar:
        if cookie.name == OTHERS:
            cookie.value = f"{a1}.{a2}"
    before = len([r for r in rows(client) if r == "sbx-anna"])
    assert before == 2
    answer = first.post("/api/auth/switch", json={"username": "sbx-anna"})
    assert answer.status_code == 200, answer.text
    assert [r for r in rows(client) if r == "sbx-anna"] == ["sbx-anna"], "the duplicate session ended"
    assert thief_with(client, a2).get("/api/auth/session").json()["authenticated"] is False


def test_a_switch_from_nobody_active_works_and_ends_a_session_cookie_nothing_may_keep(client: TestClient) -> None:
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    device.post("/api/auth/add")  # nobody active, anna parked
    answer = device.post("/api/auth/switch", json={"username": "sbx-anna"})
    assert answer.status_code == 200 and answer.json()["username"] == "sbx-anna"
    # A session cookie the device may not keep (a TV's session in a browser's jar) is ended by a switch, not left behind.
    sign_in(device, "sbx-ben")
    tv = client.app.state.cs.auth.create_session("sbx-ben", kind="device")[0]
    device.cookies.set("cs_session", tv)
    answer = device.post("/api/auth/switch", json={"username": "sbx-anna"})
    assert answer.status_code == 200, answer.text
    assert thief_with(client, tv).get("/api/auth/session").json()["authenticated"] is False


def test_the_remembered_accounts_routes_refuse_another_site_and_the_wrong_method(client: TestClient) -> None:
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    sign_in(device, "sbx-ben")
    for path, body in (("/api/auth/switch", {"username": "sbx-anna"}), ("/api/auth/add", None),
                       ("/api/auth/logout/all", None)):
        foreign = device.post(path, json=body, headers={"Origin": "https://evil.example"})
        assert foreign.status_code == 403, (path, foreign.status_code)
        site = device.post(path, json=body, headers={"Sec-Fetch-Site": "cross-site"})
        assert site.status_code == 403, (path, site.status_code)
        assert device.get(path).status_code == 405, path
    plain = device.post("/api/auth/switch", content='{"username": "sbx-anna"}', headers={"Content-Type": "text/plain"})
    assert plain.status_code == 415
    assert device.get("/api/auth/session").json()["username"] == "sbx-ben", "none of them did anything"
    assert tiles(device.get("/api/auth/session").json()) == ["sbx-anna"]


def test_the_parked_column_is_added_to_a_database_that_has_none(tmp_path: Any) -> None:
    """An existing production database: the additive migration gives every row parked = 0 (usable, as before)."""
    import sqlite3

    from app.db import Database

    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, csrf_token TEXT NOT NULL, username TEXT NOT "
                     "NULL, created_at REAL NOT NULL, expires_at REAL NOT NULL)")
        conn.execute("INSERT INTO sessions VALUES('h', 'c', 'u', 1, 2)")
    db = Database(path)
    db.initialize()
    with db.connect() as conn:
        assert [r[0] for r in conn.execute("SELECT parked FROM sessions")] == [0]


# ----- Day 32 follow-up: parked sessions leave every cache; a device's accounts settle in ONE transaction


def active_rows(client: TestClient) -> list[str]:
    """The usable (unparked) non-administrator sessions: a device that follows the rules has at most one."""
    with client.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        return [r[0] for r in conn.execute("SELECT username FROM sessions WHERE parked = 0 AND username != 'admin'")]


def second_tab(client: TestClient, device: TestClient) -> TestClient:
    """Another tab of the same browser: its own client with a copy of the device's cookie jar as it is now."""
    import copy

    tab = screen(client)
    tab.headers["Origin"] = "http://testserver"
    tab.headers["X-CSRF-Token"] = device.headers["X-CSRF-Token"]
    for cookie in device.cookies.jar:
        tab.cookies.jar.set_cookie(copy.copy(cookie))
    return tab


def after_this_tabs_reads(monkeypatch: Any, method: str, other: Any) -> None:
    """Run ``other()`` once, right before ``AuthService.<method>`` takes the write lock: another tab's request that
    lands between this one's first reads and its transaction."""
    original = getattr(security.AuthService, method)
    ran: list[bool] = []

    def wrapper(self: Any, *a: Any, **k: Any) -> Any:
        if not ran:
            ran.append(True)
            other()
        return original(self, *a, **k)

    monkeypatch.setattr(security.AuthService, method, wrapper)


def test_a_just_parked_token_leaves_the_hls_trust_at_once_not_30_seconds_later(client: TestClient) -> None:
    """``_hls_authorized`` trusts a sign-in for HLS_AUTH_TTL (30 s) so a stalled disk doesn't stall segments; a token
    parked by "Someone else" or a switch was still read by it for that long. Now it leaves with the parking."""
    from starlette.requests import Request

    from app.routers import media

    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    token = str(next(c.value for c in device.cookies.jar if c.name == "cs_session"))
    state = client.app.state.cs  # type: ignore[attr-defined]

    def reads() -> bool:
        request = Request({"type": "http", "scheme": "http", "method": "GET", "path": "/api/media/hls/x/index.m3u8",
                           "query_string": b"", "client": ("127.0.0.1", 1), "server": ("testserver", 80),
                           "headers": [(b"host", b"testserver"), (b"cookie", f"cs_session={token}".encode())]})
        try:
            media._hls_access("x" * 24, request, state)
        except media.HTTPException as exc:
            return exc.status_code != 401  # past the sign-in check (an ended film is 404), not turned away at it
        return True

    media._hls_authorized.clear()
    assert reads() and len(media._hls_authorized) == 1, "a sign-in is trusted for HLS_AUTH_TTL"
    sign_in(device, "sbx-ben")  # anna's session is parked
    assert media._hls_authorized == {}, "the parked token's trust left with the parking"
    assert not reads(), "before: still read for up to 30 s, with no sign-in behind it"
    media._hls_authorized.clear()
    back = device.post("/api/auth/switch", json={"username": "sbx-anna"})  # anna's token is usable again
    assert back.status_code == 200
    device.headers["X-CSRF-Token"] = back.json()["csrf_token"]
    assert reads() and len(media._hls_authorized) == 1
    assert device.post("/api/auth/add").status_code == 200  # "Someone else": anna parked again
    assert media._hls_authorized == {} and not reads()


def test_a_tab_that_switches_after_another_tab_signed_in_is_turned_away_not_left_beside_it(
        client: TestClient, monkeypatch: Any) -> None:
    """Tab 2 read "cy is active, ben and anna wait" and then tab 1 signed di in (parking all three). Tab 2's switch
    to anna used to un-park anna from that stale picture: two usable sessions, di and anna."""
    device = household(client, "sbx-anna", "sbx-ben", "sbx-cy", "sbx-di")
    for name in ("sbx-anna", "sbx-ben", "sbx-cy"):
        sign_in(device, name)
    tab1, tab2 = second_tab(client, device), second_tab(client, device)
    after_this_tabs_reads(monkeypatch, "switch_sessions", lambda: sign_in(tab1, "sbx-di"))
    answer = tab2.post("/api/auth/switch", json={"username": "sbx-anna"})
    assert answer.status_code == 409, answer.text
    assert active_rows(client) == ["sbx-di"], "one usable session, the one signed in last"
    assert sorted(r for r in rows(client) if r != "admin") == ["sbx-anna", "sbx-ben", "sbx-cy", "sbx-di"]


def test_a_sign_in_after_another_tab_switched_parks_what_that_tab_made_active(
        client: TestClient, monkeypatch: Any) -> None:
    device = household(client, "sbx-anna", "sbx-ben", "sbx-cy", "sbx-di")
    for name in ("sbx-anna", "sbx-ben", "sbx-cy"):
        sign_in(device, name)
    tab1, tab2 = second_tab(client, device), second_tab(client, device)
    after_this_tabs_reads(monkeypatch, "create_session",
                          lambda: tab1.post("/api/auth/switch", json={"username": "sbx-anna"}))
    answer = tab2.post("/api/auth/login", json={"username": "sbx-di", "password": MEMBER_PASSWORD})
    assert answer.status_code == 200, answer.text
    assert active_rows(client) == ["sbx-di"], "anna, made active by the other tab, is parked by this sign-in"
    assert sorted(tiles(answer.json())) == ["sbx-anna", "sbx-ben", "sbx-cy"], "and nobody was lost"


def test_someone_else_after_another_tab_switched_parks_every_account_it_names(
        client: TestClient, monkeypatch: Any) -> None:
    """"Someone else" parked only the account this tab thought was active; the one another tab had just switched to
    stayed usable while the sign-in page offered it as a tile that could no longer be switched to."""
    device = household(client, "sbx-anna", "sbx-ben", "sbx-cy")
    for name in ("sbx-anna", "sbx-ben", "sbx-cy"):
        sign_in(device, name)
    tab1, tab2 = second_tab(client, device), second_tab(client, device)
    after_this_tabs_reads(monkeypatch, "settle_device",
                          lambda: tab1.post("/api/auth/switch", json={"username": "sbx-anna"}))
    answer = tab2.post("/api/auth/add")
    assert answer.status_code == 200, answer.text
    assert active_rows(client) == [], "nobody usable: this tab asked for the sign-in page"
    assert sorted(tiles(answer.json())) == ["sbx-anna", "sbx-ben", "sbx-cy"]
    assert tab2.post("/api/auth/switch", json={"username": "sbx-anna"}).status_code == 200


def switch_tabs(client: TestClient) -> tuple[TestClient, TestClient]:
    device = household(client, "sbx-anna", "sbx-ben", "sbx-cy")
    for name in ("sbx-cy", "sbx-ben", "sbx-anna"):
        sign_in(device, name)
    return device, second_tab(client, device)


def assert_whole_device(client: TestClient, device: TestClient) -> None:
    session = device.get("/api/auth/session").json()
    assert session["authenticated"]
    assert active_rows(client) == [session["username"]]
    names = ["sbx-anna", "sbx-ben", "sbx-cy"]
    assert sorted([session["username"], *tiles(session)]) == names
    assert sorted(r for r in rows(client) if r != "admin") == names


def test_a_late_session_refresh_cannot_overwrite_the_winning_container(client: TestClient) -> None:
    old, winner = switch_tabs(client)
    assert winner.post("/api/auth/switch", json={"username": "sbx-ben"}).status_code == 200
    # A losing tab asks before the winner's headers arrive. Its refresh reaches the shared jar last.
    refresh = old.get("/api/auth/session")
    # Day 32 r3: the old jar is repaired to the switch's own answer (the same tokens), so landing last changes nothing.
    assert refresh.json()["authenticated"] and refresh.json()["username"] == "sbx-ben"
    expected = {c.name: c.value for c in winner.cookies.jar}
    winner.cookies.extract_cookies(refresh)
    assert {c.name: c.value for c in winner.cookies.jar} == expected
    assert_whole_device(client, winner)


@pytest.mark.parametrize("signed_in", [True, False])
def test_overlapping_switch_replies_work_in_either_order(client: TestClient, signed_in: bool) -> None:
    first, _ = switch_tabs(client)
    if not signed_in:
        assert first.post("/api/auth/add").status_code == 200
    second = second_tab(client, first)
    original = second_tab(client, first)
    # Hold the complete first response in transit. The second request still carries the original cookies.
    cy = first.post("/api/auth/switch", json={"username": "sbx-cy"})
    ben = second.post("/api/auth/switch", json={"username": "sbx-ben"})
    assert cy.status_code == 200
    for order in ((ben, cy), (cy, ben)):
        device = second_tab(client, original)
        for answer in order:
            device.cookies.extract_cookies(answer)
        assert_whole_device(client, device)
    assert ben.status_code == 409 and ben.json()["reason"] == "stale"
    assert "set-cookie" not in ben.headers


@pytest.mark.parametrize("logout_all", [True, False])
def test_revocation_before_the_switch_lock_beats_a_stale_active_account(
        client: TestClient, monkeypatch: Any, logout_all: bool) -> None:
    old, other = switch_tabs(client)

    def revoke() -> None:
        if logout_all:
            assert other.post("/api/auth/logout/all").status_code == 204
        else:
            assert other.post("/api/auth/switch", json={"username": "sbx-ben"}).status_code == 200
            client.app.state.cs.auth.set_disabled("sbx-cy", True)  # type: ignore[attr-defined]

    after_this_tabs_reads(monkeypatch, "switch_sessions", revoke)
    late = old.post("/api/auth/switch", json={"username": "sbx-cy"})
    assert "sbx-cy" not in rows(client)
    assert active_rows(client) == ([] if logout_all else ["sbx-ben"])
    assert late.status_code == 404 and "set-cookie" not in late.headers


def test_a_stale_switch_with_duplicate_plain_cookies_never_sends_deletions(
        client: TestClient, monkeypatch: Any) -> None:
    old, other = switch_tabs(client)
    old.cookies.set("cs_session", old.cookies["cs_session"], domain="testserver.local", path="/api")
    auth = client.app.state.cs.auth
    original = auth.switch_sessions

    def sign_in_before_reply(plan: security.DevicePlanner) -> str | None:
        token = original(plan)
        assert active_rows(client) == ["sbx-cy"]
        sign_in(other, "sbx-ben")
        return token

    monkeypatch.setattr(auth, "switch_sessions", sign_in_before_reply)
    late = old.post("/api/auth/switch", json={"username": "sbx-cy"})
    assert late.status_code == 409
    assert len(late.headers.get_list("set-cookie")) == 0
    assert_whole_device(client, other)


def test_a_switch_cannot_delete_the_session_another_tab_just_parked(
        client: TestClient, monkeypatch: Any) -> None:
    """A competing switch now gets 409. A fresh sign-in can still park Cy in the same post-commit gap."""
    names = ["sbx-anna", "sbx-ben", "sbx-cy"]
    device = household(client, *names)
    for name in reversed(names):
        sign_in(device, name)
    other = second_tab(client, device)
    auth = client.app.state.cs.auth
    original = auth.switch_sessions

    def switch_then_park(plan: security.DevicePlanner) -> str | None:
        token = original(plan)
        assert active_rows(client) == ["sbx-cy"]
        monkeypatch.setattr(auth, "switch_sessions", original)
        assert sorted(tiles(sign_in(other, "sbx-ben"))) == ["sbx-anna", "sbx-cy"]
        return token

    monkeypatch.setattr(auth, "switch_sessions", switch_then_park)
    late = device.post("/api/auth/switch", json={"username": "sbx-cy"})
    assert active_rows(client) == ["sbx-ben"]
    assert sorted(r for r in rows(client) if r != "admin") == names
    assert late.status_code == 409 and late.json()["reason"] == "stale"
    assert "set-cookie" not in late.headers
    back = other.post("/api/auth/switch", json={"username": "sbx-cy"})
    assert back.status_code == 200 and back.json()["username"] == "sbx-cy"


def test_a_switch_cannot_restore_a_session_revoked_before_the_reply(
        client: TestClient, monkeypatch: Any) -> None:
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    sign_in(device, "sbx-ben")
    auth = client.app.state.cs.auth
    original = auth.switch_sessions

    def switch_then_disable(plan: security.DevicePlanner) -> str | None:
        token = original(plan)
        assert active_rows(client) == ["sbx-anna"]
        auth.set_disabled("sbx-anna", True)
        return token

    monkeypatch.setattr(auth, "switch_sessions", switch_then_disable)
    late = device.post("/api/auth/switch", json={"username": "sbx-anna"})
    assert late.status_code == 404 and "set-cookie" not in late.headers
    assert "sbx-anna" not in rows(client)


def test_two_tabs_switching_at_once_always_leave_one_usable_session_and_lose_none(client: TestClient) -> None:
    import threading

    device = household(client, "sbx-anna", "sbx-ben", "sbx-cy")
    for name in ("sbx-anna", "sbx-ben", "sbx-cy"):
        sign_in(device, name)
    for round_ in range(6):
        tabs = [second_tab(client, device), second_tab(client, device)]
        gate = threading.Barrier(2)
        answers: list[httpx.Response] = []

        def go(tab: TestClient, name: str, gate: threading.Barrier = gate,
               answers: list[httpx.Response] = answers) -> None:
            gate.wait(timeout=10)
            answers.append(tab.post("/api/auth/switch", json={"username": name}))

        threads = [threading.Thread(target=go, args=(tabs[0], "sbx-ben" if round_ % 2 else "sbx-anna")),
                   threading.Thread(target=go, args=(tabs[1], "sbx-cy"))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        codes = sorted(answer.status_code for answer in answers)
        assert codes in ([200, 404], [200, 409]), (round_, codes)
        # Both replies reach one browser jar. Never select a working jar or stop the loop early.
        for answer in answers:
            device.cookies.extract_cookies(answer)
            if answer.status_code == 200:
                device.headers["X-CSRF-Token"] = answer.json()["csrf_token"]
            else:
                assert "set-cookie" not in answer.headers
        assert_whole_device(client, device)


def test_someone_else_parks_and_dedupes_in_one_transaction(client: TestClient) -> None:
    """A failure halfway through must leave the account as it was: the session parked first and the duplicate's end
    after used to be two commits, so a failure of the second left a signed-in browser with no usable session."""
    first = household(client, "sbx-anna", "sbx-ben")
    sign_in(first, "sbx-anna")
    sign_in(first, "sbx-ben")
    second = screen(client)
    sign_in(second, "sbx-anna")
    sign_in(second, "sbx-ben")
    (a1,), (a2,) = container_tokens(first), container_tokens(second)
    for cookie in first.cookies.jar:
        if cookie.name == OTHERS:
            cookie.value = f"{a1}.{a2}"  # a duplicate of anna beside her own
    with client.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        conn.execute("DROP TRIGGER IF EXISTS boom")
        conn.execute("CREATE TRIGGER boom BEFORE DELETE ON sessions BEGIN SELECT RAISE(ABORT, 'boom'); END")
    try:
        with contextlib.suppress(Exception):  # the server error reaches the test client
            first.post("/api/auth/add")
        assert "sbx-ben" in active_rows(client), "nothing was parked: the whole transaction rolled back"
    finally:
        with client.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
            conn.execute("DROP TRIGGER IF EXISTS boom")
    answer = first.post("/api/auth/add")
    assert answer.status_code == 200, answer.text
    assert [r for r in rows(client) if r == "sbx-anna"] == ["sbx-anna"], "the duplicate ended with the parking"


def test_someone_else_from_a_session_cookie_the_device_may_not_keep_ends_that_session(client: TestClient) -> None:
    """A browser whose session cookie is not a session a device keeps (a TV's, here; a lone pre-switch cookie is the
    same case) asks for the sign-in page: that session signs out, as Sign out does, instead of staying usable behind
    a page that says nobody is signed in. The container's accounts stay."""
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    sign_in(device, "sbx-ben")
    device.post("/api/auth/add")  # nobody active: anna and ben parked, no session cookie in the jar
    tv = client.app.state.cs.auth.create_session("sbx-ben", kind="device")[0]
    device.cookies.set("cs_session", tv)
    device.headers["X-CSRF-Token"] = client.app.state.cs.auth.get_session(tv).csrf_token
    answer = device.post("/api/auth/add")
    assert answer.status_code == 200, answer.text
    assert thief_with(client, tv).get("/api/auth/session").json()["authenticated"] is False, "that session ended"
    assert sorted(tiles(answer.json())) == ["sbx-anna", "sbx-ben"], "the remembered accounts are still offered"


def test_a_switch_from_nobody_active_respects_a_concurrent_winner(
        client: TestClient, monkeypatch: Any) -> None:
    """Even without an active cookie, an in-lock read must detect the winner in the container."""
    device = household(client, "sbx-anna", "sbx-ben", "sbx-cy")
    for name in ("sbx-anna", "sbx-ben", "sbx-cy"):
        sign_in(device, name)
    device.post("/api/auth/add")  # nobody active, all three parked
    tab1, tab2 = second_tab(client, device), second_tab(client, device)
    after_this_tabs_reads(monkeypatch, "switch_sessions",
                          lambda: tab1.post("/api/auth/switch", json={"username": "sbx-ben"}))
    answer = tab2.post("/api/auth/switch", json={"username": "sbx-anna"})
    assert answer.status_code == 409 and "set-cookie" not in answer.headers
    assert active_rows(client) == ["sbx-ben"]
    assert_whole_device(client, tab1)
    # A retry from the current jar can still switch to Anna and park Ben.
    retry = tab1.post("/api/auth/switch", json={"username": "sbx-anna"})
    assert retry.status_code == 200 and active_rows(client) == ["sbx-anna"]
    assert sorted(tiles(retry.json())) == ["sbx-ben", "sbx-cy"]


def test_switch_sessions_refuses_a_session_that_is_not_parked(client: TestClient) -> None:
    """Only a parked session can be made the usable one: a usable row (or a stolen, unparked token) named as the target
    changes nothing, and what the plan would have parked or ended is left alone."""
    household(client, "sbx-anna", "sbx-ben")
    auth = client.app.state.cs.auth
    live = auth.create_session("sbx-anna")[0]  # not parked
    other = auth.create_session("sbx-ben")[0]
    plan = security.DevicePlan(park=[other], end=[], target=live)
    assert auth.switch_sessions(lambda conn: plan) is None
    assert sorted(active_rows(client)) == ["sbx-anna", "sbx-ben"], "nothing parked, nothing ended"
    assert thief_with(client, other).get("/api/auth/session").json()["username"] == "sbx-ben"


def test_switch_reconciliation_never_renews_or_deletes_a_sliding_cookie(client: TestClient) -> None:
    device = household(client, "sbx-anna")
    device.headers["Origin"] = "http://testserver"
    answer = device.post("/api/auth/login", json={"username": "sbx-anna", "password": MEMBER_PASSWORD, "app": True})
    assert answer.status_code == 200
    device.cookies.set("cs_session", device.cookies["cs_session"], domain="testserver.local", path="/api")
    check = device.get("/api/auth/session?reconcile=1")
    assert check.json()["username"] == "sbx-anna"
    assert "set-cookie" not in check.headers
    # Normal launch still clears the extra plain copy (PT-24). Day 32 r3: an app cookie issued since r3 already lives
    # until the session's cap, so the launch writes no new session cookie (test_..._held_across_a_switch below).
    ordinary = device.get("/api/auth/session")
    assert ordinary.json()["username"] == "sbx-anna"
    lines = ordinary.headers.get_list("set-cookie")
    assert len(lines) > 1 and all("max-age=0" in line.lower() for line in lines), lines


# ----- Day 32 r3 (review of #641 r2; docs/SECURITY.md "Day 32 r3: one device, one usable session") -----

def app_sign_in(device: TestClient, name: str) -> dict[str, Any]:
    """The installed app's sign-in: an ``app`` session, whose expiry slides with use."""
    device.headers.setdefault("Origin", "http://testserver")
    answer = device.post("/api/auth/login", json={"username": name, "password": MEMBER_PASSWORD, "app": True})
    assert answer.status_code == 200, answer.text
    device.headers["X-CSRF-Token"] = answer.json()["csrf_token"]
    return dict(answer.json())


def grace_passes(client: TestClient) -> None:
    """SETTLE_GRACE_SECONDS later: no sign-in's or switch's answer can still be on its way to a jar."""
    with client.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        conn.execute("UPDATE sessions SET settled_at = settled_at - ? WHERE settled_at IS NOT NULL",
                     (security.SETTLE_GRACE_SECONDS + 60,))


def session_lines(answer: httpx.Response) -> list[str]:
    """The answer's Set-Cookie lines that write a session or container value (not a deletion)."""
    return [line for line in answer.headers.get_list("set-cookie") if "max-age=0" not in line.lower()]


@pytest.mark.parametrize("reconcile", [False, True])
def test_a_switch_whose_answer_was_lost_is_repaired_by_the_next_session_check(
        client: TestClient, reconcile: bool) -> None:
    """r2 HIGH 4(a): the switch to Ben committed but its headers never reached the jar. The jar's own session cookie
    (Anna) is parked and its container holds Ben's usable token, so every offered tile answered 409 forever. Now the
    next session check makes Ben the session cookie again, and the next tap switches."""
    device, _ = switch_tabs(client)
    assert second_tab(client, device).post("/api/auth/switch", json={"username": "sbx-ben"}).status_code == 200
    check = device.get("/api/auth/session" + ("?reconcile=1" if reconcile else ""))
    assert check.json()["authenticated"] and check.json()["username"] == "sbx-ben", check.text
    assert sorted(tiles(check.json())) == ["sbx-anna", "sbx-cy"]
    device.headers["X-CSRF-Token"] = check.json()["csrf_token"]
    again = device.get("/api/auth/session")
    assert again.json()["username"] == "sbx-ben" and session_lines(again) == [], "repaired once, then idempotent"
    to_cy = device.post("/api/auth/switch", json={"username": "sbx-cy"})
    assert to_cy.status_code == 200, to_cy.text
    assert_whole_device(client, device)


def test_only_a_usable_token_repairs_a_jar_never_a_parked_one(client: TestClient) -> None:
    """The repair is authorized by the usable session it installs: a jar holding parked tokens only (a copied
    container, here) gets the sign-in page and nothing else."""
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    sign_in(device, "sbx-ben")
    (anna,) = container_tokens(device)
    thief = screen(client)
    thief.cookies.set(OTHERS, anna)
    thief.cookies.set("cs_session", anna)
    answer = thief.get("/api/auth/session")
    assert answer.json()["authenticated"] is False and session_lines(answer) == []
    assert active_rows(client) == ["sbx-ben"]


def test_an_ordinary_app_launch_held_across_a_switch_cannot_bring_the_old_account_back(client: TestClient) -> None:
    """r2 HIGH 4(b), no packet loss: an app tab's ordinary launch check (which renewed Anna's sliding cookie) was
    answered before another tab's switch to Ben and arrived after it. The jar held parked Anna again, Ben's token
    was nowhere, and Anna, Cy, Ben, Cy answered 409, 409, 404, 409. Now an app cookie already lives until its cap,
    so the launch check writes nothing that a switch could be overtaken by."""
    device = household(client, "sbx-anna", "sbx-ben", "sbx-cy")
    for name in ("sbx-cy", "sbx-ben", "sbx-anna"):
        app_sign_in(device, name)
    held = second_tab(client, device).get("/api/auth/session")
    assert held.json()["username"] == "sbx-anna"
    switched = device.post("/api/auth/switch", json={"username": "sbx-ben"})
    assert switched.status_code == 200
    device.headers["X-CSRF-Token"] = switched.json()["csrf_token"]
    device.cookies.extract_cookies(held)  # the launch check's answer lands last
    assert_whole_device(client, device)
    assert device.get("/api/auth/session").json()["username"] == "sbx-ben"
    assert device.post("/api/auth/switch", json={"username": "sbx-cy"}).status_code == 200
    assert_whole_device(client, device)


def test_an_old_renewing_app_cookie_overtaken_by_a_switch_stops_refusing_after_the_grace(
        client: TestClient) -> None:
    """An app session from before r3 still renews its cookie once. If that one renewal is overtaken by a switch, the
    jar names nothing usable; a tap is turned away only while the switch's answer may still be on its way, then it
    switches and parks the session nobody holds, instead of 409 forever."""
    device = household(client, "sbx-anna", "sbx-ben", "sbx-cy")
    for name in ("sbx-cy", "sbx-ben", "sbx-anna"):
        app_sign_in(device, name)
    with client.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        conn.execute("UPDATE sessions SET capped = 0")  # issued before r3
    held = second_tab(client, device).get("/api/auth/session")
    assert session_lines(held), "the pre-r3 cookie is renewed once"
    assert device.post("/api/auth/switch", json={"username": "sbx-ben"}).status_code == 200
    device.cookies.extract_cookies(held)
    assert device.get("/api/auth/session").json()["authenticated"] is False
    early = device.post("/api/auth/switch", json={"username": "sbx-cy"})
    assert early.status_code == 409 and early.json()["reason"] == "stale"
    grace_passes(client)
    late = device.post("/api/auth/switch", json={"username": "sbx-cy"})
    assert late.status_code == 200, late.text
    assert active_rows(client) == ["sbx-cy"], "one usable session: the orphaned Ben is parked"
    assert device.get("/api/auth/session").json()["username"] == "sbx-cy"


def test_a_switch_answer_landing_after_a_password_sign_in_leaves_a_working_picker(client: TestClient) -> None:
    """r2 HIGH 4(c): Cy's switch answer is held, Ben signs in with a password from the old jar, then Cy's headers land
    last. The jar names parked Cy and Anna; Ben's new session is nowhere in it. The sole offered tile (Anna) answered
    409 forever on r2. Now it is turned away only during the grace, then switches and parks Ben's orphan."""
    device, _ = switch_tabs(client)
    cy = second_tab(client, device).post("/api/auth/switch", json={"username": "sbx-cy"})
    assert cy.status_code == 200
    sign_in(device, "sbx-ben")
    device.cookies.extract_cookies(cy)
    device.headers["X-CSRF-Token"] = cy.json()["csrf_token"]
    picker = device.get("/api/auth/session").json()
    assert picker["authenticated"] is False and tiles(picker) == ["sbx-anna"]
    assert device.post("/api/auth/switch", json={"username": "sbx-anna"}).status_code == 409
    grace_passes(client)
    anna = device.post("/api/auth/switch", json={"username": "sbx-anna"})
    assert anna.status_code == 200, anna.text
    assert active_rows(client) == ["sbx-anna"]
    assert device.get("/api/auth/session").json()["username"] == "sbx-anna"


@pytest.mark.parametrize("leftover", ["distinct", "identical"])
@pytest.mark.parametrize("winner_last", [False, True])
def test_a_losing_404_switch_sends_no_deletions_whatever_the_order(
        client: TestClient, leftover: str, winner_last: bool) -> None:
    """r2 MED 5: two switches to Ben from one plain-HTTP jar holding Anna's root cookie and a leftover at /api. The
    loser (Ben is no longer parked) answered 404 with 12 or 14 deletion lines; landing last, the 14 erased the
    winner's root cookie. An unsuccessful switch now sends none: the jar ends as the winner left it either way."""
    device, _ = switch_tabs(client)
    value = "not-a-session-leftover" if leftover == "distinct" else device.cookies["cs_session"]
    device.cookies.set("cs_session", value, domain="testserver.local", path="/api")
    first, second = second_tab(client, device), second_tab(client, device)
    win = first.post("/api/auth/switch", json={"username": "sbx-ben"})
    lose = second.post("/api/auth/switch", json={"username": "sbx-ben"})
    assert win.status_code == 200 and lose.status_code == 404, lose.text
    assert lose.headers.get_list("set-cookie") == []
    for answer in ((lose, win) if winner_last else (win, lose)):
        device.cookies.extract_cookies(answer)
    device.headers["X-CSRF-Token"] = win.json()["csrf_token"]
    session = device.get("/api/auth/session").json()
    assert session["username"] == "sbx-ben" and active_rows(client) == ["sbx-ben"]
    if leftover == "identical":
        assert_whole_device(client, device)
    else:  # PT-24: a session cookie sent beside a different value is never kept, so Anna's session ended
        assert tiles(session) == ["sbx-cy"]


def test_a_switch_to_an_account_disabled_meanwhile_sends_no_deletions(client: TestClient, monkeypatch: Any) -> None:
    """r2 MED 5, the disable variant: identical plain copies, the target disabled between the reads and the lock."""
    device, _ = switch_tabs(client)
    device.cookies.set("cs_session", device.cookies["cs_session"], domain="testserver.local", path="/api")
    after_this_tabs_reads(monkeypatch, "switch_sessions",
                          lambda: client.app.state.cs.auth.set_disabled("sbx-cy", True))  # type: ignore[attr-defined]
    late = device.post("/api/auth/switch", json={"username": "sbx-cy"})
    assert late.status_code == 404 and late.headers.get_list("set-cookie") == []
    assert device.get("/api/auth/session").json()["username"] == "sbx-anna", "the jar still signs Anna in"


def picker_copies(client: TestClient) -> tuple[TestClient, TestClient]:
    """Three remembered accounts at the sign-in page ("Someone else"), and a second copy of that jar."""
    device, _ = switch_tabs(client)
    assert device.post("/api/auth/add").status_code == 200
    return device, second_tab(client, device)


def test_a_sign_in_and_a_switch_from_two_copies_of_one_picker_leave_one_usable_session(client: TestClient) -> None:
    """r2 MED 6: from the picker, one copy signs Ben in with his password while the other switches to Cy. Both
    succeeded and both jars were signed in (the switch only knew Ben's replaced token). The switch now sees the
    device's fresh sign-in: turned away while its answer may still arrive, and afterwards it parks it."""
    picker, other = picker_copies(client)
    sign_in(other, "sbx-ben")
    assert picker.post("/api/auth/switch", json={"username": "sbx-cy"}).status_code == 409
    assert active_rows(client) == ["sbx-ben"]
    grace_passes(client)
    assert picker.post("/api/auth/switch", json={"username": "sbx-cy"}).status_code == 200
    assert active_rows(client) == ["sbx-cy"], "one usable session on the device"
    follows = other.get("/api/auth/session").json()
    assert follows["username"] == "sbx-cy", "the other copy holds that one session too (its repair), not Ben's"


def test_sign_out_of_all_reaches_a_sign_in_this_jar_never_received(client: TestClient) -> None:
    """r2 MED 6, logout-all's reach: Ben signed in from the other copy of the jar, and this copy never got his token.
    "Sign out of all accounts on this device" from this copy ends Ben's session too: it is the device's."""
    picker, other = picker_copies(client)
    sign_in(other, "sbx-ben")
    assert picker.post("/api/auth/logout/all").status_code == 204
    assert other.get("/api/auth/session").json()["authenticated"] is False
    assert [r for r in rows(client) if r != "admin"] == []


def test_sign_out_of_all_never_reaches_another_device(client: TestClient) -> None:
    device = household(client, "sbx-anna", "sbx-ben")
    sign_in(device, "sbx-anna")
    elsewhere = screen(client)
    sign_in(elsewhere, "sbx-ben")
    assert device.post("/api/auth/logout/all").status_code == 204
    assert elsewhere.get("/api/auth/session").json()["username"] == "sbx-ben"
