"""Step-up re-authentication for destructive administrator actions (app/stepup.py, docs/SECURITY.md)."""

from __future__ import annotations

import pytest
from fastapi import Response
from fastapi.testclient import TestClient

from app import stepup
from app.config import Settings
from app.stepup import RecentAuthDep
from tests.conftest import ADMIN_PASSWORD, login
from tests.test_accounts import create, member


@pytest.fixture
def guarded_app(make_client, settings: Settings):
    c = make_client(settings.model_copy(update={"step_up_auth": True}))

    def danger(_: RecentAuthDep) -> Response:
        return Response(status_code=204)

    c.app.add_api_route("/api/test/danger", danger, methods=["DELETE"])
    return c


def test_a_fresh_sign_in_counts(guarded_app: TestClient) -> None:
    login(guarded_app)
    assert guarded_app.delete("/api/test/danger").status_code == 204


def test_an_old_session_must_confirm_the_password(guarded_app: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    login(guarded_app)
    monkeypatch.setattr(stepup, "RECENT_AUTH_SECONDS", -1)  # ten minutes have passed
    resp = guarded_app.delete("/api/test/danger")
    assert resp.status_code == 403 and resp.headers["X-Reauth-Required"] == "password"
    assert resp.json()["detail"] == "Confirm your password to continue."
    wrong = guarded_app.post("/api/auth/reauth", json={"password": "not-the-password"})
    assert wrong.status_code == 401 and wrong.json()["tries_left"] >= 0
    assert guarded_app.delete("/api/test/danger").status_code == 403
    assert guarded_app.post("/api/auth/reauth", json={"password": ADMIN_PASSWORD}).status_code == 204
    monkeypatch.setattr(stepup, "RECENT_AUTH_SECONDS", 600)
    assert guarded_app.delete("/api/test/danger").status_code == 204


def test_reauth_needs_csrf_and_a_session(guarded_app: TestClient) -> None:
    assert TestClient(guarded_app.app).post("/api/auth/reauth", json={"password": ADMIN_PASSWORD}).status_code == 401
    login(guarded_app)
    no_csrf = TestClient(guarded_app.app, cookies=dict(guarded_app.cookies))
    assert no_csrf.post("/api/auth/reauth", json={"password": ADMIN_PASSWORD}).status_code == 403


def test_on_by_default_and_can_be_switched_off(make_client, settings: Settings,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings().step_up_auth is True
    c = make_client(settings.model_copy(update={"step_up_auth": False}))

    def danger(_: RecentAuthDep) -> Response:
        return Response(status_code=204)

    c.app.add_api_route("/api/test/danger", danger, methods=["DELETE"])
    login(c)
    monkeypatch.setattr(stepup, "RECENT_AUTH_SECONDS", -1)
    assert c.delete("/api/test/danger").status_code == 204


def test_reauth_shares_the_wrong_password_guard(make_client, settings: Settings) -> None:
    c = make_client(settings.model_copy(update={"login_failures_per_client": 2}))
    login(c)
    codes = [c.post("/api/auth/reauth", json={"password": "nope-nope"}).status_code for _ in range(3)]
    assert codes == [401, 401, 429], "a stolen session cannot guess the password through reauth"


def test_members_never_pass(guarded_app: TestClient) -> None:
    login(guarded_app)
    create(guarded_app)
    rowan = member(guarded_app)
    assert rowan.delete("/api/test/danger").status_code == 403
    assert "X-Reauth-Required" not in rowan.delete("/api/test/danger").headers


def test_bearer_device_sessions_never_pass(guarded_app: TestClient) -> None:
    login(guarded_app)
    state = guarded_app.app.state.cs
    token, _ = state.auth.create_session("admin", kind="device", client="TV")
    state.auth.mark_password_checked(token)
    tv = TestClient(guarded_app.app, headers={"Authorization": f"Bearer {token}"})
    assert tv.delete("/api/test/danger").status_code == 403
