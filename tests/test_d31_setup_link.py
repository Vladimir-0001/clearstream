"""Day 31 (docs/SECURITY.md "Day 31: the set-up link in the log"; the lead's decision): a new install prints its set-up
link, the token in the URL's fragment, once to the container's log beside the file, so a NAS's own app screen (which
shows `docker logs`) is enough. Never again: not at a later start, never once the administrator exists, and never in the
app's own (kept, shipped) log lines."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app import cli, security
from app.config import Settings
from app.routers.auth import SETUP_DONE, SETUP_LINK_OVER, SETUP_REFUSED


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


PASSWORD = "a long enough password"


def test_the_installers_link_works_once_for_an_hour_and_only_the_newest(
        make_client: Callable[[Settings], TestClient], settings: Settings, capsys: pytest.CaptureFixture[str],
        caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    caplog.set_level(logging.DEBUG)
    new = settings.model_copy(update={"admin_password_hash": None, "setup_link_in_log": False})
    client = make_client(new)
    token = new.bootstrap_token_path.read_text().strip()
    assert token not in capsys.readouterr().err + caplog.text, "install.sh keeps it out of the container's log"

    def answer(key: str) -> tuple[int, str]:
        said = client.post("/api/auth/setup", json={"bootstrap_token": key, "password": PASSWORD})
        return said.status_code, said.json().get("detail", "")

    first, second = security.make_setup_link(new), security.make_setup_link(new)
    assert first and second and token not in (first, second)
    kept = new.setup_link_path
    assert kept.stat().st_mode & 0o777 == 0o600 and second not in kept.read_text(), "only its fingerprint is kept"
    assert answer(first) == (403, SETUP_REFUSED), "only the newest link works"
    now = time.time()
    monkeypatch.setattr(security.time, "time", lambda: now + security.SETUP_LINK_SECONDS + 5)
    assert answer(second) == (403, SETUP_LINK_OVER) and "--setup-link" in SETUP_LINK_OVER
    monkeypatch.undo()
    kept.write_text("{broken")
    assert answer(second)[0] == 403
    third = security.make_setup_link(new)
    assert answer(third)[0] == 200
    assert not kept.exists() and not new.bootstrap_token_path.exists(), "used, with the token of the file"
    assert answer(third) == (403, "Static is already set up. Sign in instead.")
    assert security.make_setup_link(new) is None and not kept.exists(), "no link once there is an account"
    assert third not in caplog.text


@pytest.mark.parametrize("keys", ["one link twice", "a link and the file's token"])
def test_two_presses_at_the_same_moment_make_one_administrator(
        make_client: Callable[[Settings], TestClient], settings: Settings, monkeypatch: pytest.MonkeyPatch,
        keys: str) -> None:
    """The desk on #896: both passed the check before either had saved, and both were signed in as administrator."""
    new = settings.model_copy(update={"admin_password_hash": None})
    client = make_client(new)
    link = security.make_setup_link(new)
    other = link if keys == "one link twice" else new.bootstrap_token_path.read_text().strip()
    both, hash_password = threading.Barrier(2, timeout=20), security.hash_password

    def together(password: str) -> str:
        both.wait()  # each has passed every check, and neither has saved anything
        return hash_password(password)

    monkeypatch.setattr(security, "hash_password", together)
    passwords = ("the first one's password", "the second one's password")

    def press(key: str, password: str) -> tuple[int, str, bool]:
        said = client.post("/api/auth/setup", json={"bootstrap_token": key, "password": password})
        return said.status_code, said.json().get("detail", ""), "set-cookie" in said.headers

    with ThreadPoolExecutor(2) as pool:
        said = list(pool.map(press, (link, other), passwords))
    assert sorted(said) == [(200, "", True), (403, SETUP_DONE, False)]
    auth = client.app.state.cs.auth  # type: ignore[attr-defined]
    won = [answer[0] == 200 for answer in said]
    assert [auth.check_credentials(new.admin_username, p) for p in passwords] == won, "the one signed in, only"
    with auth.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1
    assert not new.setup_link_path.exists() and not new.bootstrap_token_path.exists()


def test_the_file_still_works_beside_a_link(make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    new = settings.model_copy(update={"admin_password_hash": None})
    client = make_client(new)
    security.make_setup_link(new)
    token = new.bootstrap_token_path.read_text().strip()
    assert client.post("/api/auth/setup", json={"bootstrap_token": token, "password": PASSWORD}).status_code == 200
    assert not new.setup_link_path.exists()


def test_the_command_prints_only_the_key(settings: Settings, monkeypatch: pytest.MonkeyPatch,
                                         capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("CLEARSTREAM_CONFIG_DIR", str(settings.config_dir))
    settings.bootstrap_token_path.unlink(missing_ok=True)
    assert cli.main(["setup-link"]) == 1 and capsys.readouterr().out == ""
    settings.config_dir.mkdir(parents=True, exist_ok=True)
    settings.bootstrap_token_path.write_text("the file's own\n")
    assert cli.main(["setup-link"]) == 0
    said = capsys.readouterr().out
    assert len(said.split()) == 1 and "file" not in said
