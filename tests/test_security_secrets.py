"""Secrets from files (CLEARSTREAM_*_FILE) and password hashing strength (docs/SECURITY.md)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import security
from app.config import Settings
from app.security import hash_password, verify_password
from tests.conftest import ADMIN_PASSWORD


def test_qbit_password_and_admin_hash_from_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "qbit").write_text("s3cret-from-file\n")
    (tmp_path / "hash").write_text(hash_password("a-long-admin-password") + "\n")
    monkeypatch.setenv("CLEARSTREAM_QBIT_PASSWORD", "from-the-environment")
    monkeypatch.setenv("CLEARSTREAM_QBIT_PASSWORD_FILE", str(tmp_path / "qbit"))
    monkeypatch.setenv("CLEARSTREAM_ADMIN_PASSWORD_HASH_FILE", str(tmp_path / "hash"))
    s = Settings()
    assert s.qbit_password.get_secret_value() == "s3cret-from-file", "the file replaces the plain variable"
    assert s.admin_password_hash is not None
    assert verify_password("a-long-admin-password", s.admin_password_hash.get_secret_value())


def test_an_unreadable_secret_file_stops_start_up_without_leaking(tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLEARSTREAM_QBIT_PASSWORD_FILE", str(tmp_path / "missing"))
    with pytest.raises(ValueError, match="cannot read"):
        Settings()


def test_blank_file_settings_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLEARSTREAM_QBIT_PASSWORD_FILE", "")
    monkeypatch.setenv("CLEARSTREAM_QBIT_PASSWORD", "plain")
    assert Settings().qbit_password.get_secret_value() == "plain"


def test_new_hashes_use_the_stronger_cost() -> None:
    assert hash_password("x" * 12).split("$")[1] == str(security.SCRYPT_N)
    assert security.SCRYPT_N >= 2**16


def test_an_old_member_hash_is_upgraded_at_the_next_sign_in(client: TestClient) -> None:
    from tests.conftest import login
    from tests.test_accounts import MEMBER_PASSWORD, create, member

    login(client)
    create(client)
    db = client.app.state.cs.db
    with db.connect() as conn:
        conn.execute("UPDATE users SET password_hash = ? WHERE username = 'rowan'",
                     (hash_password(MEMBER_PASSWORD, n=2**14),))
    member(client)
    with db.connect() as conn:
        upgraded = conn.execute("SELECT password_hash FROM users WHERE username = 'rowan'").fetchone()[0]
    assert upgraded.split("$")[1] == str(security.SCRYPT_N)
    assert verify_password(MEMBER_PASSWORD, upgraded)
    # A wrong password never rewrites anything.
    with db.connect() as conn:
        conn.execute("UPDATE users SET password_hash = ? WHERE username = 'rowan'",
                     (hash_password(MEMBER_PASSWORD, n=2**14),))
    TestClient(client.app).post("/api/auth/login", json={"username": "rowan", "password": "wrong-password"})
    with db.connect() as conn:
        assert conn.execute("SELECT password_hash FROM users WHERE username = 'rowan'").fetchone()[0].split("$")[1] \
            == str(2**14)


def test_the_db_admin_hash_is_upgraded_too(make_client, settings: Settings) -> None:
    c = make_client(settings.model_copy(update={"admin_password_hash": None}))
    state = c.app.state.cs
    state.db.set_setting("admin_password_hash", hash_password(ADMIN_PASSWORD, n=2**14))
    assert c.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}).status_code == 200
    assert state.db.get_setting("admin_password_hash").split("$")[1] == str(security.SCRYPT_N)
