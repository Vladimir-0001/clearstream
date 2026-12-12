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
    another device's session cookie) is neither a tile nor a switch target, so it can't be made to look parked."""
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


def test_two_tabs_switching_at_once_always_leave_one_usable_session_and_lose_none(client: TestClient) -> None:
    import threading

    device = household(client, "sbx-anna", "sbx-ben", "sbx-cy")
    for name in ("sbx-anna", "sbx-ben", "sbx-cy"):
        sign_in(device, name)
    for round_ in range(6):
        tabs = [second_tab(client, device), second_tab(client, device)]
        gate = threading.Barrier(2)
        answers: list[int] = []

        def go(tab: TestClient, name: str, gate: threading.Barrier = gate, answers: list[int] = answers) -> None:
            gate.wait(timeout=10)
            answers.append(tab.post("/api/auth/switch", json={"username": name}).status_code)

        threads = [threading.Thread(target=go, args=(tabs[0], "sbx-ben" if round_ % 2 else "sbx-anna")),
                   threading.Thread(target=go, args=(tabs[1], "sbx-cy"))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        assert sorted(answers)[0] == 200 and set(answers) <= {200, 404, 409}, answers
        assert len(active_rows(client)) == 1, f"round {round_}: {active_rows(client)}"
        assert sorted(r for r in rows(client) if r != "admin") == ["sbx-anna", "sbx-ben", "sbx-cy"]
        # the next round's tabs start from whichever tab won: its jar is the device's now
        device = tabs[0] if tabs[0].get("/api/auth/session").json()["authenticated"] else tabs[1]
        if not device.get("/api/auth/session").json()["authenticated"]:
            break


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


def test_a_switch_from_nobody_active_parks_what_another_tab_just_made_active(
        client: TestClient, monkeypatch: Any) -> None:
    """The in-lock re-read of the device (the first reads are only a guess): tab 2 has nobody active and taps anna;
    before its transaction tab 1 switched to ben, so ben is now a usable session. Read as a parked-only list, ben would
    stay usable beside anna."""
    device = household(client, "sbx-anna", "sbx-ben", "sbx-cy")
    for name in ("sbx-anna", "sbx-ben", "sbx-cy"):
        sign_in(device, name)
    device.post("/api/auth/add")  # nobody active, all three parked
    tab1, tab2 = second_tab(client, device), second_tab(client, device)
    after_this_tabs_reads(monkeypatch, "switch_sessions",
                          lambda: tab1.post("/api/auth/switch", json={"username": "sbx-ben"}))
    answer = tab2.post("/api/auth/switch", json={"username": "sbx-anna"})
    assert answer.status_code == 200, answer.text
    assert active_rows(client) == ["sbx-anna"], "one usable session: ben, made active by the other tab, is parked"
    assert sorted(tiles(answer.json())) == ["sbx-ben", "sbx-cy"], "and nobody was lost"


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
