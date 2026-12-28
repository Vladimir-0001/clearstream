"""Day 7 review fixes, server (docs/SECURITY.md and docs/PERFORMANCE.md "Day 7 review fixes (server)").

1. A TV's approved code was deleted and committed before its session was written: a session write the stalled disk
   held up answered 500, and the TV's next poll 410 "expired". The code is now deleted in the session's own
   transaction, and a busy disk is a 503 with Retry-After and the disk words (first-run setup too).
2. A right password on an old-cost hash rewrote it before the session write, with the default 5 s lock wait: ~33 s
   in a 29 s stall, past the Roku app's 30 s. The rewrite waits ``security.REHASH_WAIT_MS`` and is skipped.
3. A "Play here instead" tap whose start found room stayed live, and let the player's own reconnect take its place
   back after the other screen took it again (the reviewer's bounce.py).
4. A new plan's store waited up to 5 s for the process-wide plans lock on Play's path; now it doesn't wait.
5. PT-18 behind a proxy that rewrites Host: the app's configured public origins are accepted, X-Forwarded-Host
   never is, and a refusal logs the origin and host.
6. Nits: the origin checks are async dependencies; production's ``PAD_N`` is today's ``SCRYPT_N``.
"""

from __future__ import annotations

import importlib.util
import inspect
import logging
import sqlite3
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import devicecode, security, transcode
from app.config import Settings
from app.routers import auth as auth_router
from tests.test_accounts import MEMBER_PASSWORD, create
from tests.test_d6_review_server import _DB, COPIED_HEVC, MIME, PATH, STAMP
from tests.test_d7_stall import hold_write_lock, sessions

REPO = Path(__file__).resolve().parents[1]
DISK_WORDS = "Your library is busy writing to its disk. Try again in a moment."


# ----- 1. a TV's approval survives a session write the disk held up


def _approved(authed: TestClient, tv: TestClient) -> str:
    started = tv.post("/api/auth/device/start", json={"client": "Living room TV"}).json()
    assert authed.post("/api/auth/device/approve", json={"user_code": started["user_code"]}).status_code == 200
    return str(started["device_code"])


def test_a_tv_poll_in_a_stall_says_the_disk_is_busy_and_keeps_its_approval(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The reviewer's test_rev7_poll.py: the stall begins right after the code is read. Was: 500, then 410."""
    tv = TestClient(authed.app, raise_server_exceptions=False)
    code = _approved(authed, tv)
    monkeypatch.setattr(security, "SESSION_WRITE_WAIT_MS", 300)
    auth = authed.app.state.cs.auth  # type: ignore[attr-defined]
    real = auth.create_session

    def stalled(*args: Any, **kwargs: Any) -> Any:
        holder = hold_write_lock(authed, 1.0)
        try:
            return real(*args, **kwargs)
        finally:
            holder.join()

    before = sessions(authed)
    monkeypatch.setattr(auth, "create_session", stalled)
    caplog.set_level(logging.WARNING)
    busy = tv.post("/api/auth/device/poll", json={"device_code": code})
    assert busy.status_code == 503, busy.text
    assert busy.headers["Retry-After"] == "5"
    assert busy.json()["detail"] == DISK_WORDS and busy.json()["reason"] == "disk"
    assert "set-cookie" not in busy.headers and sessions(authed) == before
    assert any(r.getMessage() == "sign-in not saved: the database stayed busy" for r in caplog.records)
    monkeypatch.setattr(auth, "create_session", real)
    ok = tv.post("/api/auth/device/poll", json={"device_code": code})  # the TV's next poll, once the disk caught up
    assert ok.status_code == 200, ok.text
    assert ok.json()["authenticated"] is True and sessions(authed) == before + 1
    assert tv.post("/api/auth/device/poll", json={"device_code": code}).status_code == 410, "one sign-in per code"


def test_two_polls_of_one_approved_code_make_one_session(authed: TestClient) -> None:
    """Both polls read the code approved before either wrote; only the first session write claims it."""
    tv = TestClient(authed.app)
    code = _approved(authed, tv)
    state = authed.app.state.cs  # type: ignore[attr-defined]
    first, second = state.device_codes.poll(code), state.device_codes.poll(code)
    assert first == second and first[0] == "admin"
    before = sessions(authed)
    state.auth.create_session("admin", kind="device", claim=lambda conn: state.device_codes.claim(conn, code, "admin"))
    with pytest.raises(devicecode.DeviceCodeError) as refused:
        state.auth.create_session("admin", kind="device",
                                  claim=lambda conn: state.device_codes.claim(conn, code, "admin"))
    assert refused.value.status == 410
    assert sessions(authed) == before + 1, "the second session rolled back with its claim"


def test_a_denied_code_is_still_said_once_then_gone(authed: TestClient) -> None:
    tv = TestClient(authed.app)
    started = tv.post("/api/auth/device/start", json={"client": "TV"}).json()
    assert authed.post("/api/auth/device/deny", json={"user_code": started["user_code"]}).status_code == 200
    assert tv.post("/api/auth/device/poll", json={"device_code": started["device_code"]}).status_code == 403
    assert tv.post("/api/auth/device/poll", json={"device_code": started["device_code"]}).status_code == 410


def _first_run(make_client: Callable[[Settings], TestClient], settings: Settings) -> tuple[TestClient, str]:
    client = make_client(settings.model_copy(update={"admin_password_hash": None}))
    return client, settings.bootstrap_token_path.read_text().strip()


def test_setup_whose_session_write_runs_out_of_time_says_the_password_is_set(
        make_client: Callable[[Settings], TestClient], settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    client, token = _first_run(make_client, settings)
    auth = client.app.state.cs.auth  # type: ignore[attr-defined]

    def busy(*args: Any, **kwargs: Any) -> Any:
        raise security.SessionWriteBusy(27.0)

    monkeypatch.setattr(auth, "create_session", busy)
    resp = client.post("/api/auth/setup", json={"bootstrap_token": token, "password": "new-admin-password!"})
    assert resp.status_code == 503, resp.text  # was: a 500 after the password was saved and the token spent
    assert resp.headers["Retry-After"] == "5" and resp.json()["reason"] == "disk"
    assert resp.json()["detail"] == auth_router.SETUP_SAVED_DISK_BUSY
    monkeypatch.undo()
    signed_in = client.post("/api/auth/login", json={"username": "admin", "password": "new-admin-password!"})
    assert signed_in.status_code == 200, "the words are true: the password is set, sign in"


def test_setup_whose_password_write_finds_the_database_locked_can_be_done_again(
        make_client: Callable[[Settings], TestClient], settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    client, token = _first_run(make_client, settings)
    db = client.app.state.cs.db  # type: ignore[attr-defined]

    def locked(key: str, value: str) -> bool:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "add_setting", locked)
    resp = client.post("/api/auth/setup", json={"bootstrap_token": token, "password": "new-admin-password!"})
    assert resp.status_code == 503, resp.text
    assert resp.json()["detail"] == DISK_WORDS and resp.headers["Retry-After"] == "5"
    assert settings.bootstrap_token_path.exists(), "nothing saved: the token still works"
    monkeypatch.undo()
    again = client.post("/api/auth/setup", json={"bootstrap_token": token, "password": "new-admin-password!"})
    assert again.status_code == 200 and again.json()["authenticated"]


# ----- 2. an old-cost hash's rewrite doesn't add its own lock wait


def _old_hash(authed: TestClient, username: str) -> None:
    with authed.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        conn.execute("UPDATE users SET password_hash = ? WHERE username = ?",
                     (security.hash_password(MEMBER_PASSWORD, n=2**10), username))


def _stored_n(authed: TestClient, username: str) -> int:
    with authed.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        row = conn.execute("SELECT password_hash FROM users WHERE username = ?", (username,)).fetchone()
    return int(row["password_hash"].split("$")[1])


def test_an_old_cost_sign_in_in_a_stall_waits_only_the_session_budget(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The reviewer's test_rev7_probe.py. Was: the rewrite waited out the lock (5 s default), then the session."""
    create(authed, "kid")
    _old_hash(authed, "kid")
    monkeypatch.setattr(security, "SESSION_WRITE_WAIT_MS", 1000)
    authed.cookies.clear()
    caplog.set_level(logging.WARNING)
    holder = hold_write_lock(authed, 3.5)
    started = time.monotonic()
    resp = authed.post("/api/auth/login", json={"username": "kid", "password": MEMBER_PASSWORD})
    took = time.monotonic() - started
    holder.join()
    # The rewrite's 0.25 s, one 2^16 derivation (~0.5 s) and the session's 1 s; before: 200 after the holder's 3.5 s.
    assert resp.status_code == 503, resp.text
    assert took < 2.8, took
    assert any(r.getMessage() == "skipped password rehash" for r in caplog.records)
    assert _stored_n(authed, "kid") == 2**10, "skipped, not half-written"
    assert authed.post("/api/auth/login", json={"username": "kid", "password": MEMBER_PASSWORD}).status_code == 200
    assert _stored_n(authed, "kid") == security.SCRYPT_N, "the next right password rewrites it"


def test_the_rehash_wait_is_short() -> None:
    assert security.REHASH_WAIT_MS <= 500


# ----- 3. a leftover "Play here instead" tap


def _held(*screens: str, idle: tuple[str, ...] = ()) -> list[tuple[str, str, float, float]]:
    now = time.monotonic()
    return [(f"{s}-s", s, now - (100 if s in idle else 0), now - 60 + i) for i, s in enumerate(screens)]


@pytest.mark.usefixtures("fresh_playback")
def test_a_tap_whose_start_found_room_doesnt_let_a_reconnect_take_the_place_back() -> None:
    """The reviewer's bounce.py: the laptop takes the TV's place, the TV's viewer taps, the laptop stops by itself
    and the TV starts with room (the tap is never used up). The laptop's viewer presses Play and takes the paused
    TV's place again: the TV's own reconnect must get the card, not stop the laptop with the old tap."""
    transcode.replaced("hls", "tv", "laptop")
    assert transcode.take_back("tv")
    assert transcode.account_room("hls", "ellis", "tv", _held("phone"), 2) is None  # room: no one stopped
    assert transcode.account_room("hls", "ellis", "laptop", _held("phone", "tv", idle=("tv",)), 2) == "tv-s"
    transcode.replaced("hls", "tv", "laptop")
    with pytest.raises(transcode.AccountLimit):  # before: "laptop-s", the screen that had just pressed Play
        transcode.account_room("hls", "ellis", "tv", _held("phone", "laptop"), 2)
    assert transcode.take_back("tv"), "a new tap, after this replacement, still gives it back"
    assert transcode.account_room("hls", "ellis", "tv", _held("phone", "laptop"), 2) == "laptop-s"


# ----- 4. a new plan's store never waits for the plans lock


def test_a_new_plan_is_not_stored_while_the_plans_lock_is_held_and_play_doesnt_wait(tmp_path: Path) -> None:
    db = _DB(tmp_path / "plans.db")
    mine, sibling = transcode._stored_keys(PATH, STAMP, MIME)
    marked = COPIED_HEVC | {transcode.APPLE_REFUSED_BY: {"sister": time.time()}}
    transcode._store_plan(db, sibling, marked)
    with transcode._plans_lock:  # a report's write stuck in a disk stall
        started = time.monotonic()
        result = transcode._store_new_plan(db, mine, dict(COPIED_HEVC))
        took = time.monotonic() - started
    assert took < 0.5, took  # before: PLAN_STORE_LOCK_SECONDS, 5 s of a Play's start
    assert "sister" in result.get(transcode.APPLE_REFUSED_BY, {}), "read with the stored marks all the same"
    assert transcode._load_plan(db, mine) is None, "not stored: the next cold start after a restart plans it again"
    stored = transcode._store_new_plan(db, mine, dict(COPIED_HEVC))
    assert "sister" in (transcode._load_plan(db, mine) or {}).get(transcode.APPLE_REFUSED_BY, {}), stored


# ----- 5. PT-18 behind a proxy that rewrites Host

WRONG = {"username": "nobody-made-up", "password": "not-the-password-1"}
TUNNEL = "https://prod-box.tail00000.ts.net:8451"  # a tailnet-only route production's Compose file lists itself
CLOUDFLARE = "https://clearstream.example.com"  # the public door since 2026-11-28 (Funnel's root is off)


def test_a_proxy_that_rewrites_host_still_lets_the_apps_own_pages_sign_in(
        make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    """cloudflared with httpHostHeader (or any proxy) sends the app's local address as Host: the browser's Origin is
    the public one. Was: 403 for every browser sign-in through it."""
    client = make_client(settings.model_copy(update={"public_origins": [CLOUDFLARE, TUNNEL]}))
    rewritten = {"Host": "127.0.0.1:8000", "Sec-Fetch-Site": "same-origin"}
    for origin in (TUNNEL, CLOUDFLARE, "https://clearstream.example.com:443"):
        resp = client.post("/api/auth/login", json=WRONG, headers={**rewritten, "Origin": origin})
        assert resp.status_code == 401, (origin, resp.text)


def test_a_rewritten_host_doesnt_open_the_door_to_other_origins(
        client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    for origin, forwarded in (("https://evil.example", "evil.example"),
                              ("https://nas.example.ts.net:8455", ""),  # another port: the app list
                              ("https://nas.example.ts.net", ""),  # Funnel's root: off since day 28
                              ("http://nas.example.ts.net:8451", ""),  # another scheme
                              ("https://nas.example.ts.net.evil.example", ""),
                              ("null", "")):
        headers = {"Host": "127.0.0.1:8000", "Origin": origin}
        if forwarded:
            headers["X-Forwarded-Host"] = forwarded  # anyone can send one: never trusted
        assert client.post("/api/auth/login", json=WRONG, headers=headers).status_code == 403, origin
    refused = [r for r in caplog.records if r.getMessage() == "sign-in request from another site refused"]
    assert len(refused) == 6
    assert refused[0].origin == "https://evil.example" and refused[0].host == "127.0.0.1:8000"  # type: ignore[attr-defined]
    assert WRONG["password"] not in caplog.text


def test_public_origins_are_normalized_and_only_origins(settings: Settings) -> None:
    custom = Settings(public_origins="HTTPS://Films.Example:443/, http://192.168.1.13:8000 ,https://[::1]:8443")
    assert custom.public_origins == ["https://films.example", "http://192.168.1.13:8000", "https://[::1]:8443"]
    assert Settings(public_origins="").public_origins == [], "empty: the request's Host only"
    for bad in ("films.example", "https://films.example/app", "https://user@films.example", "ftp://films.example",
                "https://films.example?x=1"):
        with pytest.raises(ValueError, match="CLEARSTREAM_PUBLIC_ORIGINS"):
            Settings(public_origins=bad)
    assert settings.public_origins == [CLOUDFLARE], "the public door only: no machine's address is a default (12-25)"
    assert "https://nas.example.ts.net" not in settings.public_origins, "Funnel's root is off"


def test_an_empty_list_means_the_host_only(make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    client = make_client(settings.model_copy(update={"public_origins": []}))
    assert client.post("/api/auth/login", json=WRONG, headers={"Host": "127.0.0.1:8000", "Origin": TUNNEL}).status_code == 403
    assert client.post("/api/auth/login", json=WRONG, headers={"Origin": "http://testserver"}).status_code == 401


# ----- 6. nits


@pytest.mark.parametrize("name", ["from_this_site", "json_from_this_site"])
def test_the_origin_checks_run_on_the_event_loop(name: str) -> None:
    assert inspect.iscoroutinefunction(getattr(auth_router, name)), f"{name} takes a worker thread per sign-in"


def test_production_pads_every_check_to_todays_cost() -> None:
    """tests/conftest.py lowers ``security.PAD_N`` for speed; a fresh copy of the module is what production runs."""
    spec = importlib.util.spec_from_file_location("security_as_shipped", REPO / "app" / "security.py")
    assert spec is not None and spec.loader is not None
    shipped = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = shipped  # dataclasses look their module up while it runs
    try:
        spec.loader.exec_module(shipped)
    finally:
        del sys.modules[spec.name]
    assert shipped.PAD_N == shipped.SCRYPT_N == 2**16
    assert security.PAD_N != security.SCRYPT_N, "the suite's override is in force here (this test reads the file)"
