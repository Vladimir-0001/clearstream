"""Day 32, the merge desk's review of #418 (N2; mobile/README.md "Native player"): CLEARSTREAM_APP_PLAYER is the
server's switch for the iPhone app's own player. On by default; off, app.js hands no film to the app (build 6 on)
and every film plays in the website's player, with no app release. Every identity answer carries it."""

from __future__ import annotations

from collections.abc import Callable

from fastapi.testclient import TestClient

from app.config import Settings
from tests.conftest import login


def test_the_app_player_is_on_by_default_in_every_identity_answer(authed: TestClient) -> None:
    assert Settings.model_fields["app_player"].default is True
    assert authed.get("/api/auth/session").json()["app_player"] is True


def test_the_switch_off_reaches_the_page(make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    client = make_client(settings.model_copy(update={"app_player": False}))
    login(client)
    assert client.get("/api/auth/session").json()["app_player"] is False


def test_the_switch_reads_its_environment_name(monkeypatch, settings: Settings) -> None:
    monkeypatch.setenv("CLEARSTREAM_APP_PLAYER", "false")
    assert Settings(**{k: v for k, v in settings.model_dump().items() if k != "app_player"}).app_player is False
