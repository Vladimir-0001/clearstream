"""Day 32, the merge desk's review of #418 (N2; mobile/README.md "Native player"): CLEARSTREAM_APP_PLAYER is the
server's switch for the iPhone app's own player. Off by default since day 31 (the owner: the native player is gross and
bulky; native-UI changes ship off until checked on TestFlight); on, app.js may hand a film to builds 6-7. Every identity answer
carries it, signed out too."""

from __future__ import annotations

from collections.abc import Callable

from fastapi.testclient import TestClient

from app.config import Settings
from tests.conftest import login


def test_the_app_player_is_off_by_default_in_every_identity_answer(client: TestClient, authed: TestClient) -> None:
    assert Settings.model_fields["app_player"].default is False
    assert client.get("/api/auth/session").json()["app_player"] is False  # before sign-in
    assert authed.get("/api/auth/session").json()["app_player"] is False


def test_the_switch_on_reaches_the_page(make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    client = make_client(settings.model_copy(update={"app_player": True}))
    assert client.get("/api/auth/session").json()["app_player"] is False  # signed out: never, whatever the setting
    login(client)
    assert client.get("/api/auth/session").json()["app_player"] is True


def test_the_switch_reads_its_environment_name(monkeypatch, settings: Settings) -> None:
    monkeypatch.setenv("CLEARSTREAM_APP_PLAYER", "true")
    assert Settings(**{k: v for k, v in settings.model_dump().items() if k != "app_player"}).app_player is True
