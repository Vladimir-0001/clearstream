"""Day 31 (docs/SECURITY.md "Day 31: the set-up link in the log"; the lead's decision): a new install prints its set-up
link, the token in the URL's fragment, once to the container's log beside the file, so a NAS's own app screen (which
shows `docker logs`) is enough. Never again: not at a later start, never once the administrator exists, and never in the
app's own (kept, shipped) log lines."""

from __future__ import annotations

import logging
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from app.config import Settings


def test_a_new_install_prints_the_link_once_and_never_after(make_client: Callable[[Settings], TestClient],
                                                            settings: Settings, capsys: pytest.CaptureFixture[str],
                                                            caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    client = make_client(settings.model_copy(update={"admin_password_hash": None}))
    token = settings.bootstrap_token_path.read_text().strip()
    printed = capsys.readouterr().err
    assert f"#/setup?token={token}" in printed, "the link, its token in the fragment (never sent to a server)"
    assert printed.count(token) == 2, "the link and the token, once"
    assert token not in caplog.text, "never in the app's own log lines"
    # A later start of the same install: the file is there, nothing printed again.
    assert client.app.state.cs.auth.ensure_bootstrap_token() == token
    assert token not in capsys.readouterr().err
    # The administrator exists: the file goes, and no start prints a token again.
    assert client.post("/api/auth/setup", json={"bootstrap_token": token, "password": "a long enough password"}).status_code == 200
    assert client.app.state.cs.auth.ensure_bootstrap_token() is None
    assert "setup?token=" not in capsys.readouterr().err


def test_an_install_with_its_administrator_never_prints_it(make_client: Callable[[Settings], TestClient],
                                                           settings: Settings, capsys: pytest.CaptureFixture[str]) -> None:
    make_client(settings)  # configured from the start (production)
    assert "setup?token=" not in capsys.readouterr().err


def test_a_broken_log_never_stops_the_start(make_client: Callable[[Settings], TestClient], settings: Settings,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """The review of #395, N3: a closed or full stderr would have failed the first start; the file still has the token."""
    class Broken:
        def write(self, _: str) -> int:
            raise OSError(28, "No space left on device")

        def flush(self) -> None:
            raise OSError(28, "No space left on device")

    monkeypatch.setattr("sys.stderr", Broken())
    client = make_client(settings.model_copy(update={"admin_password_hash": None}))
    assert settings.bootstrap_token_path.read_text().strip()
    assert client.get("/api/auth/session").json()["setup_required"] is True


def test_the_link_says_where_it_opens(make_client: Callable[[Settings], TestClient], settings: Settings,
                                      capsys: pytest.CaptureFixture[str]) -> None:
    """N4: the compose file publishes on 127.0.0.1 by default, so "http://<this NAS>:8000" didn't open elsewhere."""
    make_client(settings.model_copy(update={"admin_password_hash": None}))
    printed = capsys.readouterr().err
    assert "<this NAS>" not in printed and "http://127.0.0.1:8000, on the NAS itself" in printed
