"""Identity responses must populate Settings immediately, before a separate session refresh."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from app import language
from app.config import Settings
from tests.conftest import login
from tests.helpers import screen
from tests.test_d20_whos import link, people, switch

MEMBER_PASSWORD = "language-member-password"


def assert_language(info: dict, expected: str) -> None:
    assert info["authenticated"] is True
    assert info["language"] == expected
    assert info["languages"] == list(language.CHOICES)
    assert expected in info["languages"]


@pytest.mark.parametrize("app", [False, True])
@pytest.mark.parametrize("saved", [None, "es"])
def test_password_signin_populates_language_before_session_refresh(
    make_client: Callable[[Settings], TestClient], settings: Settings, app: bool, saved: str | None,
) -> None:
    client = make_client(settings.model_copy(update={"household_language": "fr"}))
    state = client.app.state.cs
    state.auth.create_user("viewer", MEMBER_PASSWORD)
    if saved:
        # Stored preference, with no warm cache (as after a server restart).
        language.choose(state.db, "viewer", saved)
        language.forget("viewer")
    signed_in = client.post("/api/auth/login", json={
        "username": "viewer", "password": MEMBER_PASSWORD, "app": app,
    })
    assert signed_in.status_code == 200, signed_in.text
    info = signed_in.json()
    assert info["username"] == "viewer" and info["admin"] is False
    # A real page startup calls /session; navigation after login consumes the POST response instead.
    refreshed = client.get("/api/auth/session").json()
    assert_language(refreshed, saved or "fr")
    assert_language(info, saved or "fr")
    assert info == refreshed

    csrf = {"X-CSRF-Token": info["csrf_token"]}
    changed = client.put("/api/auth/language", json={"language": "de"}, headers=csrf)
    assert changed.status_code == 200
    assert_language(changed.json(), "de")
    assert client.post("/api/auth/logout", headers=csrf).status_code == 204
    again = client.post("/api/auth/login", json={
        "username": "viewer", "password": MEMBER_PASSWORD, "app": app,
    })
    assert again.status_code == 200
    assert_language(again.json(), "de")


def test_first_run_setup_populates_household_language(
    make_client: Callable[[Settings], TestClient], settings: Settings,
) -> None:
    client = make_client(settings.model_copy(update={"admin_password_hash": None, "household_language": "fr"}))
    response = client.post("/api/auth/setup", json={
        "bootstrap_token": settings.bootstrap_token_path.read_text().strip(), "password": MEMBER_PASSWORD,
    })
    assert response.status_code == 200, response.text
    assert response.json()["admin"] is True
    assert_language(response.json(), "fr")
    assert response.json() == client.get("/api/auth/session").json()


@pytest.mark.parametrize("token", [False, True])
def test_approved_device_signin_populates_approving_accounts_language(client: TestClient, token: bool) -> None:
    login(client)
    assert client.put("/api/auth/language", json={"language": "es"}).status_code == 200
    with screen(client) as tv:
        started = tv.post("/api/auth/device/start", json={"client": "Clearstream TV (webOS)"}).json()
        assert client.post("/api/auth/device/approve", json={"user_code": started["user_code"]}).status_code == 200
        response = tv.post("/api/auth/device/poll", json={"device_code": started["device_code"], "token": token})
        assert response.status_code == 200, response.text
        info = response.json()
        assert info["username"] == "admin" and info["admin"] is False
        assert ("token" in info) is token
        assert_language(info, "es")
        if token:
            tv.cookies.clear()
            tv.headers["Authorization"] = f"Bearer {info['token']}"
        assert_language(tv.get("/api/auth/session").json(), "es")


def test_tv_switch_uses_chosen_persons_language_without_refresh(client: TestClient) -> None:
    login(client)
    assert client.put("/api/auth/language", json={"language": "es"}).status_code == 200
    client.app.state.cs.auth.create_user("viewer", MEMBER_PASSWORD)
    with screen(client) as member, screen(client) as tv:
        signed_in = member.post("/api/auth/login", json={"username": "viewer", "password": MEMBER_PASSWORD})
        member.headers["X-CSRF-Token"] = signed_in.json()["csrf_token"]
        assert member.put("/api/auth/language", json={"language": "de"}).status_code == 200
        link(client, tv)
        people(tv)
        link(member, tv)
        listed = people(tv)
        for person in listed:
            response = switch(tv, person["id"])
            assert response.status_code == 200, response.text
            info = response.json()
            assert info["username"] == person["name"] and info["admin"] is False
            assert_language(info, "es" if person["name"] == "admin" else "de")
            assert info == tv.get("/api/auth/session").json()


def test_anonymous_or_rejected_signin_does_not_expose_language(client: TestClient) -> None:
    anonymous = client.get("/api/auth/session").json()
    assert anonymous["authenticated"] is False
    assert anonymous["language"] is None and anonymous["languages"] is None
    refused = client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
    assert refused.status_code == 401
    assert "language" not in refused.json() and "languages" not in refused.json()
    assert client.put("/api/auth/language", json={"language": "es"}).status_code == 401
