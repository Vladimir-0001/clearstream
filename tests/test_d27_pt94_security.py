"""Day 27, security follow-up: pentest cycle 27's PT-94 (docs/SECURITY.md "Day 27: PT-92 and PT-94").

Several administrator actions wrote no activity-log row: a library scan, clearing a file's copy-refused mark, clearing
or confirming a player-reported spot, the administrator's pause, resume and move to the front of another account's
download, first-run setup, the administrator's sign-ins and step-ups, and a changed administrator password noticed at
start-up (``security.sync_admin_credential``). Each now writes one row in the existing format (``attribution.record``:
who, action, target, detail), with no password, hash or other account's private detail in it. A member's own actions,
and anything done to the administrator's own download, still write none.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import Settings
from app.routers import torrents
from app.security import hash_password
from tests.conftest import ADMIN_PASSWORD, login
from tests.helpers import wait_until
from tests.test_accounts import MEMBER_PASSWORD, create, member
from tests.test_watch_member_view import _put

SITA = "Films/Sita Sings the Blues/Sita.Sings.the.Blues.mp4"
THEIRS = "5" * 40  # a download the member added
ORPHAN = "6" * 40  # one from before accounts were recorded: nobody's
RELEASE = "Some.Film.2020.1080p.WEB.x264-GRP"
SECRETS = (ADMIN_PASSWORD, MEMBER_PASSWORD, "a-brand-new-password", "$scrypt$", "scrypt")


def _rows(state: Any, action: str | None = None) -> list[tuple[Any, ...]]:
    with state.db.connect() as conn:
        return [tuple(r) for r in conn.execute(
            "SELECT username, action, target, detail FROM audit WHERE ? IS NULL OR action = ? ORDER BY id",
            (action, action))]


def _until(check: Callable[[], bool]) -> bool:
    """A row written after the answer (sign-in's, in a background task) lands a moment later on the Jetson."""
    return bool(wait_until(check))


def _clean(state: Any) -> None:
    """No row carries a password, a hash or the scrypt parameters."""
    for row in _rows(state):
        text = " ".join(str(v) for v in row)
        assert not any(s in text for s in SECRETS), row


def _media_id(client: TestClient) -> int:
    state = client.app.state.cs  # type: ignore[attr-defined]
    state.indexer.scan()
    with state.db.connect() as conn:
        return int(conn.execute("SELECT id FROM media WHERE rel_path = ?", (SITA,)).fetchone()["id"])


# ----- library maintenance


def test_a_library_scan_is_logged(authed: TestClient) -> None:
    state = authed.app.state.cs  # type: ignore[attr-defined]
    assert authed.post("/api/media/reindex").status_code == 202
    assert _until(lambda: _rows(state, "started-a-library-scan") == [("admin", "started-a-library-scan", "", None)]), \
        _rows(state)  # was: no row


def test_clearing_a_copy_refused_mark_is_logged(authed: TestClient) -> None:
    state = authed.app.state.cs  # type: ignore[attr-defined]
    sita = _media_id(authed)
    assert authed.delete(f"/api/media/{sita}/copy-refused").status_code == 204
    rows = _rows(state, "cleared-the-copy-refused-mark-of")
    assert len(rows) == 1 and rows[0][0] == "admin" and rows[0][3] == str(sita), _rows(state)  # was: no row
    assert rows[0][2] and rows[0][2] != SITA, "the file's library title, not its path"


def test_clearing_and_confirming_a_played_spot_is_logged_without_who_reported_it(authed: TestClient) -> None:
    state = authed.app.state.cs  # type: ignore[attr-defined]
    sita = _media_id(authed)
    create(authed, "sbx-member")
    reporter = member(authed, "sbx-member")
    body = {"event": "damaged", "mode": "remux", "reason": "skipped", "trigger": "frozen", "damaged_at": 300}
    assert reporter.post(f"/api/media/{sita}/diagnostic", json=body).status_code == 204
    assert authed.post(f"/api/media/{sita}/health/played/confirm", json={"at_seconds": 300}).status_code == 204
    assert authed.delete(f"/api/media/{sita}/health/played", params={"at": 300}).status_code == 204
    assert authed.delete(f"/api/media/{sita}/health/played").status_code == 204  # all (none left)
    confirmed = _rows(state, "confirmed-a-played-spot-of")
    cleared = _rows(state, "cleared-played-spots-of")
    assert [(r[0], r[3]) for r in confirmed] == [("admin", "at 300 s")], _rows(state)  # was: no row
    assert [(r[0], r[3]) for r in cleared] == [("admin", "1 at 300 s"), ("admin", "0, all")], _rows(state)
    assert not any("sbx-member" in " ".join(map(str, r)) for r in confirmed + cleared), "never who reported it"


def test_a_members_own_media_actions_are_refused_and_write_nothing(authed: TestClient) -> None:
    state = authed.app.state.cs  # type: ignore[attr-defined]
    sita = _media_id(authed)
    create(authed, "sbx-member")
    other = member(authed, "sbx-member")
    before = _rows(state)
    assert other.post("/api/media/reindex").status_code == 403
    assert other.delete(f"/api/media/{sita}/copy-refused").status_code == 403
    assert other.delete(f"/api/media/{sita}/health/played").status_code == 403
    assert _rows(state) == before


# ----- another account's download


def _downloads(authed: TestClient, fake_qbit: Any) -> tuple[Any, TestClient]:
    state = authed.app.state.cs  # type: ignore[attr-defined]
    create(authed, "sbx-member")
    adder = member(authed, "sbx-member")
    torrents.record_submission(state, "sbx-member", "magnet", f"magnet:?xt=urn:btih:{THEIRS}", THEIRS, RELEASE)
    _put(fake_qbit, THEIRS, RELEASE, state="queuedDL")
    _put(fake_qbit, ORPHAN, "Old.Download.2019", state="queuedDL")
    return state, adder


def test_the_administrators_pause_resume_and_front_of_another_accounts_download_are_logged(authed, fake_qbit) -> None:
    state, _ = _downloads(authed, fake_qbit)
    assert authed.post(f"/api/torrents/{THEIRS}/pause").status_code == 204
    assert authed.post(f"/api/torrents/{THEIRS}/resume").status_code == 204
    fake_qbit.torrents[THEIRS]["state"] = "queuedDL"
    assert authed.post(f"/api/torrents/{THEIRS}/front").status_code == 204
    got = [r for r in _rows(state) if r[1].endswith("-download")]
    assert got == [("admin", "paused-download", THEIRS, THEIRS), ("admin", "resumed-download", THEIRS, THEIRS),
                   ("admin", "moved-up-download", RELEASE, THEIRS)], _rows(state)  # was: no rows
    # The activity page reads them as the download's title, never a bare hash.
    shown = {e["action"]: e["title"] for e in authed.get("/api/admin/activity").json()}
    assert shown["paused-download"] and THEIRS not in shown["paused-download"], shown
    assert shown["moved-up-download"] == shown["paused-download"], shown


def test_nothing_is_logged_for_a_members_own_download_or_one_nobody_added(authed, fake_qbit) -> None:
    state, adder = _downloads(authed, fake_qbit)
    assert adder.post(f"/api/torrents/{THEIRS}/pause").status_code == 204  # the member manages its own
    assert adder.post(f"/api/torrents/{THEIRS}/resume").status_code == 204
    assert authed.post(f"/api/torrents/{ORPHAN}/pause").status_code == 204  # nobody's: not another account's
    assert authed.post(f"/api/torrents/{ORPHAN}/resume").status_code == 204
    assert [r for r in _rows(state) if r[1].endswith("-download")] == []


# ----- the administrator's account


def test_the_administrators_sign_in_and_step_up_are_logged_and_a_members_are_not(authed: TestClient) -> None:
    state = authed.app.state.cs  # type: ignore[attr-defined]
    assert _until(lambda: len(_rows(state, "signed-in-on")) == 1), _rows(state)  # authed's sign-in; was: no row
    who, _, device, kind = _rows(state, "signed-in-on")[0]
    assert (who, kind) == ("admin", "browser") and device, _rows(state)
    assert authed.post("/api/auth/reauth", json={"password": ADMIN_PASSWORD}).status_code == 204
    assert _until(lambda: _rows(state, "confirmed-password-for") == [
        ("admin", "confirmed-password-for", "a protected action", "browser")]), _rows(state)
    # A wrong password writes no sign-in row (no per-attempt pattern exists; many of them are "login-slowed").
    wrong = TestClient(authed.app)
    assert wrong.post("/api/auth/login", json={"username": "admin", "password": "not-the-password"}).status_code == 401
    create(authed, "sbx-member")
    other = member(authed, "sbx-member")
    assert other.post("/api/auth/reauth", json={"password": MEMBER_PASSWORD}).status_code == 204
    # Desk (the timing ratchet): no sleep for rows that never come. The administrator's next step-up, written the same
    # way after its answer, is waited for: the member's sign-in and step-up came before it and added none.
    assert authed.post("/api/auth/reauth", json={"password": ADMIN_PASSWORD}).status_code == 204
    assert _until(lambda: len(_rows(state, "confirmed-password-for")) == 2), _rows(state)
    assert len(_rows(state, "signed-in-on")) == 1, _rows(state)
    assert {r[0] for r in _rows(state, "confirmed-password-for")} == {"admin"}, _rows(state)
    _clean(state)


def test_first_run_setup_is_logged(make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    client = make_client(settings.model_copy(update={"admin_password_hash": None}))
    state = client.app.state.cs  # type: ignore[attr-defined]
    token = settings.bootstrap_token_path.read_text().strip()
    refused = client.post("/api/auth/setup", json={"bootstrap_token": "wrong-token-123", "password": "x" * 12})
    assert refused.status_code == 403
    assert _rows(state) == [], "a refused setup is not a setup"
    done = client.post("/api/auth/setup", json={"bootstrap_token": token, "password": "a-brand-new-password"})
    assert done.status_code == 200
    assert _until(lambda: _rows(state, "completed-first-run-setup") == [
        ("admin", "completed-first-run-setup", "", None)]), _rows(state)  # was: no row
    assert _rows(state, "admin-password-changed") == [], "setting the first password is not a change"
    _clean(state)
    assert token not in " ".join(" ".join(map(str, r)) for r in _rows(state))


def test_a_changed_admin_password_noticed_at_start_up_is_logged(make_client, settings: Settings) -> None:
    first = make_client(settings)
    login(first)
    first.app.state.cs.auth.create_session("admin", kind="app")  # type: ignore[attr-defined]
    same = make_client(settings)  # the same password: nothing changed, nothing logged
    assert _rows(same.app.state.cs, "admin-password-changed") == []  # type: ignore[attr-defined]
    new_hash = SecretStr(hash_password("a-brand-new-password", n=2**12))
    changed = make_client(settings.model_copy(update={"admin_password_hash": new_hash}))
    state = changed.app.state.cs  # type: ignore[attr-defined]
    assert _rows(state, "admin-password-changed") == [
        ("security", "admin-password-changed", "at start-up; 2 administrator sessions ended", "2")], _rows(state)
    _clean(state)
    assert new_hash.get_secret_value() not in " ".join(" ".join(map(str, r)) for r in _rows(state))
