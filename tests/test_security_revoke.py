"""Sessions ending tell their listeners (playback tokens end with the sign-in, docs/SECURITY.md)."""

from __future__ import annotations

import hashlib

from fastapi.testclient import TestClient

from tests.conftest import login
from tests.test_accounts import create, member


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def test_every_way_a_session_ends_is_reported(authed: TestClient) -> None:
    auth = authed.app.state.cs.auth
    heard: list[set[str] | None] = []
    auth.revoke_listeners.append(heard.append)

    token = authed.cookies.get("cs_session")
    assert authed.post("/api/auth/logout").status_code == 204
    assert heard[-1] == {digest(token)}

    login(authed)
    create(authed)
    rowan = member(authed)
    brother_token = rowan.cookies.get("cs_session")
    tv, _ = auth.create_session("rowan", kind="device", client="TV")
    assert authed.patch("/api/admin/accounts/rowan", json={"disabled": True}).status_code == 204
    assert heard[-1] == {digest(brother_token), digest(tv)}

    other, _ = auth.create_session("admin", client="Other browser")
    rows = authed.get("/api/auth/devices").json()
    victim = next(r["id"] for r in rows if not r["current"])
    assert authed.delete(f"/api/auth/devices/{victim}").status_code == 204
    assert heard[-1] == {digest(other)}

    auth.destroy_all_sessions()
    assert heard[-1] is None


def test_a_failing_listener_never_blocks_sign_out(authed: TestClient) -> None:
    def broken(_: object) -> None:
        raise RuntimeError("boom")

    authed.app.state.cs.auth.revoke_listeners.append(broken)
    assert authed.post("/api/auth/logout").status_code == 204
    assert authed.get("/api/auth/session").json()["authenticated"] is False


def test_a_deleted_name_leaves_no_settings_behind(authed: TestClient) -> None:
    db = authed.app.state.cs.db
    create(authed)
    with db.connect() as conn:
        conn.execute("INSERT INTO user_ready_ahead(username, enabled, acknowledged_at) VALUES('rowan', 1, 1.0)")
    assert authed.delete("/api/admin/accounts/rowan").status_code == 204
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_ready_ahead WHERE username='rowan'").fetchone()[0] == 0
