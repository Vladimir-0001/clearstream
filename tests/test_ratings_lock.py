"""Day 36 review H1/M1/M2 (docs/PARENTAL.md "The lock", docs/SECURITY.md "Day 36"): the switch lock sticks to the
device, not to the limited person's session.

H1: a child who signs out, removes their own session in Settings > Devices, or whose session runs out, must not leave
the grown-ups' tiles open; nor a child who removes themselves from a shared TV. M1: the household PIN never opens the
administrator, on a TV either. M2: a right PIN never makes an address "familiar" to the PIN's guard (that would lift
the per-account ceiling a guesser runs into), and many wrong PINs tell the administrator, with no PIN in the record.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from app import ratings
from app.config import Settings
from app.ratelimit import address_key
from tests.test_d20_security import MEMBER, MEMBER_PASSWORD, lan, phone_signed_in
from tests.test_d20_whos import link, people, switch
from tests.test_d32_remembered_accounts import sign_in
from tests.test_ratings import locked_household as _locked_household
from tests.test_ratings import state_of

PIN = "432165"


def locked_household(admin: TestClient) -> TestClient:
    """tests/test_ratings.py's device (a limited kid active, member M remembered), with this file's own PIN set."""
    device = _locked_household(admin)
    assert admin.put("/api/admin/ratings-pin", json={"pin": PIN}).status_code == 204
    return device


def tile(device: TestClient, name: str) -> dict:
    accounts = device.get("/api/auth/session").json()["accounts"]
    return next(a for a in accounts if a["username"] == name)


def still_locked(device: TestClient) -> None:
    """Member M's tile asks, a switch without the key is refused, and the PIN opens it."""
    assert tile(device, "mum")["asks"] is True
    assert device.post("/api/auth/switch", json={"username": "mum"}).status_code == 403
    answer = device.post("/api/auth/switch", json={"username": "mum", "password": PIN})
    assert answer.status_code == 200, answer.text
    assert answer.json()["username"] == "mum"


def test_a_child_who_signs_out_leaves_the_grown_ups_tiles_locked(authed: TestClient) -> None:
    device = locked_household(authed)
    assert device.post("/api/auth/logout").status_code == 204
    assert device.get("/api/auth/session").json()["authenticated"] is False
    still_locked(device)


def test_a_child_who_removes_their_own_session_in_devices_leaves_them_locked(authed: TestClient) -> None:
    device = locked_household(authed)
    mine = next(d for d in device.get("/api/auth/devices").json() if d["current"])
    assert device.delete(f"/api/auth/devices/{mine['id']}").status_code == 204
    assert device.get("/api/auth/session").json()["authenticated"] is False
    still_locked(device)


def test_a_child_whose_session_runs_out_leaves_them_locked(authed: TestClient) -> None:
    device = locked_household(authed)
    with state_of(authed).db.connect() as conn:
        conn.execute("UPDATE sessions SET expires_at = ? WHERE username = 'kid'", (time.time() - 60,))
    assert device.get("/api/auth/session").json()["authenticated"] is False
    still_locked(device)


def test_the_key_passes_one_switch_and_the_mark_stays(authed: TestClient) -> None:
    """Round 4 (the lead's option a): the key opens one switch; it never clears the device's mark."""
    device = locked_household(authed)
    assert device.post("/api/auth/logout").status_code == 204
    still_locked(device)  # member M now, with the PIN
    with state_of(authed).db.connect() as conn:
        assert conn.execute("SELECT ratings_lock FROM sessions WHERE username = 'mum'").fetchone()[0] == "kid"


@pytest.fixture
def tv_app(make_client: Callable[[Settings], TestClient], settings: Settings):
    """Production's LAN settings (tests/test_d20_whos.py), a member, a child with a level and the household PIN."""
    client = make_client(settings.model_copy(update={
        "cookie_secure": True, "allow_http_lan_login": True, "direct_allow": ["192.168.1.0/24"]}))
    state = client.app.state.cs
    state.auth.create_user(MEMBER, MEMBER_PASSWORD)
    state.auth.create_user("kid", MEMBER_PASSWORD)
    ratings.set_level(state, "kid", "kids")
    ratings.set_pin(state, PIN)
    return client.app


def test_a_child_who_removes_themselves_from_the_tv_leaves_the_others_locked(tv_app) -> None:
    member_phone, kid_phone, tv = (phone_signed_in(tv_app, MEMBER, MEMBER_PASSWORD),
                                   phone_signed_in(tv_app, "kid", MEMBER_PASSWORD), lan(tv_app))
    link(member_phone, tv)
    people(tv)
    link(kid_phone, tv)
    listed = {p["name"]: p for p in people(tv)}
    assert listed[MEMBER]["asks"] is True
    kid_tv = next(d for d in kid_phone.get("/api/auth/devices").json() if d["kind"] == "device")
    assert kid_phone.delete(f"/api/auth/devices/{kid_tv['id']}").status_code == 204
    listed = {p["name"]: p for p in people(tv)}
    assert list(listed) == [MEMBER]
    assert listed[MEMBER]["asks"] is True and listed[MEMBER]["pin"] is True
    assert switch(tv, listed[MEMBER]["id"]).status_code == 403
    answer = tv.post("/api/auth/tv/switch", json={"id": listed[MEMBER]["id"], "password": PIN})
    assert answer.status_code == 200, answer.text
    assert answer.json()["username"] == MEMBER
    tv.headers["X-CSRF-Token"] = answer.json()["csrf_token"]
    # Round 4 review: the TV's half of F1. The key opened that one switch; the mark stays, so the member still asks.
    assert people(tv)[0]["asks"] is True, "r3: the PIN cleared the TV's mark: asks false"
    assert switch(tv, listed[MEMBER]["id"]).status_code == 403


def test_the_household_pin_never_opens_the_administrator_on_a_tv(tv_app) -> None:
    admin_phone, kid_phone, tv = phone_signed_in(tv_app), phone_signed_in(tv_app, "kid", MEMBER_PASSWORD), lan(tv_app)
    link(admin_phone, tv)
    people(tv)
    link(kid_phone, tv)
    admin = next(p for p in people(tv) if p["name"] == "admin")
    assert admin["asks"] is True and admin["pin"] is False
    answer = tv.post("/api/auth/tv/switch", json={"id": admin["id"], "password": PIN})
    assert answer.status_code == 403, answer.text
    assert tv.get("/api/auth/session").json()["username"] == "kid"


def test_a_right_pin_never_makes_the_address_familiar(authed: TestClient) -> None:
    device = locked_household(authed)
    assert device.post("/api/auth/switch", json={"username": "mum", "password": PIN}).status_code == 200
    guard = state_of(authed).login_guard
    assert (ratings.PIN_GUARD, address_key("testclient")) not in guard._familiar


def test_many_wrong_pins_tell_the_administrator_without_the_pin(authed: TestClient,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    device = locked_household(authed)
    guard = state_of(authed).login_guard
    monkeypatch.setattr(guard, "delay_after", 2)
    for wrong in ("999999", "888888"):
        assert device.post("/api/auth/switch", json={"username": "mum", "password": wrong}).status_code == 401
    with state_of(authed).db.connect() as conn:
        rows = conn.execute("SELECT username, target, detail FROM audit WHERE action = 'ratings-pin-slowed'").fetchall()
    assert len(rows) == 1
    assert all(pin not in str(tuple(rows[0])) for pin in ("999999", "888888", PIN))


def test_a_new_pin_is_six_to_eight_digits(authed: TestClient) -> None:
    locked_household(authed)
    for short in ("1234", "12345", "123456789", "12a456"):
        assert authed.put("/api/admin/ratings-pin", json={"pin": short}).status_code == 422, short
    assert authed.put("/api/admin/ratings-pin", json={"pin": "12345678"}).status_code == 204


def test_a_child_signing_out_then_signing_in_again_keeps_one_lock(authed: TestClient) -> None:
    device = locked_household(authed)
    assert device.post("/api/auth/logout").status_code == 204
    sign_in(device, "kid")
    assert tile(device, "mum")["asks"] is True
