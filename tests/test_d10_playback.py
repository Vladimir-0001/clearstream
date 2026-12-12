"""Day 10, server follow-up team (docs/PERFORMANCE.md "Day 10: a resume save during a disk stall").

1. D10-2: a resume-point save whose write lock stayed taken for all of ``playback.SAVE_WAIT_MS`` (a disk stall over
   20 s) answered 500 with a traceback (``sqlite3.OperationalError: database is locked``). Now it answers 503 with
   ``Retry-After`` and the sign-in's disk-busy words (day 7), logs one warning, and writes nothing; the app's retry,
   stamped with when its point was seen (``observed_at``), never replaces a newer point.
2. ``security.client_name`` names the Android app on a TV ("; TV" in its User-Agent) "Android TV".
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import saves, security
from app.routers import playback
from tests.conftest import ADMIN_PASSWORD
from tests.test_d7_stall import hold_write_lock

ANDROID_TV = "Clearstream-Android/0.1.0 (Android 12; BRAVIA 4K VH2; TV)"
ANDROID_PHONE = "Clearstream-Android/0.1.0 (Android 15; Pixel 6)"


def a_video(client: TestClient) -> str:
    client.app.state.cs.indexer.scan()
    mid = client.get("/api/media?kind=video").json()["items"][0]["id"]
    return f"/api/playback/{mid}"


# ----- 1. a resume save during a disk stall


def test_a_save_whose_write_waits_out_its_budget_is_tried_again_and_keeps_the_saved_point_until_then(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Day 22 (docs/STREAMING.md "Day 22: server", item 2): was a 503 after the budget (D10-2's fix of a 500); the save
    writer now answers within saves.ANSWER_WAIT and tries the write again once the lock is free."""
    path = a_video(authed)
    stamp = authed.get(path).json()["server_time"]
    assert authed.put(path, json={"position": 600, "duration": 3600, "observed_at": stamp}).status_code == 204
    monkeypatch.setattr(playback, "SAVE_WAIT_MS", 300, raising=False)  # before: a fixed 20 s in the handler
    holder = hold_write_lock(authed, 1.5)
    caplog.set_level(logging.WARNING)
    started = time.monotonic()
    resp = authed.put(path, json={"position": 900, "duration": 3600, "observed_at": stamp + 1})
    took = time.monotonic() - started
    # Was (day 10): 503 "Your NAS is busy writing to its disk" after the save's 0.3 s budget; before that, a 500.
    assert resp.status_code == 204, resp.text
    assert took < 0.9, took  # the answer's wait, not the holder's 1.5 s
    assert authed.get(path).json()["position"] == 900  # read back while it waits to be written
    holder.join()
    assert authed.app.state.cs._saves.settle(("admin", int(path.rsplit("/", 1)[1])), 5)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR or r.exc_info]  # no traceback anywhere
    with authed.app.state.cs.db.connect() as conn:
        assert conn.execute("SELECT position FROM user_playback").fetchone()[0] == 900  # written once the lock freed


def test_a_save_answers_before_a_lock_held_for_less_than_its_budget_is_free(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    path = a_video(authed)
    monkeypatch.setattr(playback, "SAVE_WAIT_MS", 4000, raising=False)
    holder = hold_write_lock(authed, 1.0)
    started = time.monotonic()
    resp = authed.put(path, json={"position": 300, "duration": 3600})
    took = time.monotonic() - started
    assert resp.status_code == 204, resp.text
    assert took < 0.9, took  # day 22: was 0.8-3.5 s (it waited out the holder)
    assert authed.get(path).json()["position"] == 300
    holder.join()
    assert authed.app.state.cs._saves.settle(("admin", int(path.rsplit("/", 1)[1])), 5)
    assert authed.get(path).json()["position"] == 300


def test_the_save_budget_stays_20_s() -> None:
    """Decision (docs/PERFORMANCE.md "Day 10"): the wait stays 20 s. Each waiting save holds a worker thread, and a
    stall is when every screen's saves pile up; the apps keep the point and send it again, so a 503 loses nothing."""
    assert playback.SAVE_WAIT_MS == 20_000


def test_a_late_retry_of_an_older_point_never_replaces_a_newer_one(authed: TestClient) -> None:
    """The phone's save at minute 10 got the 503; the TV then saved minute 20. The phone's retry (stamped minute 10's
    time) changes nothing, and a stamp from the future is taken as now."""
    path = a_video(authed)
    seen = authed.get(path).json()["server_time"]
    assert authed.put(path, json={"position": 1200, "duration": 3600}).status_code == 204  # the TV, live (now)
    assert authed.put(path, json={"position": 600, "duration": 3600, "observed_at": seen - 5}).status_code == 204
    assert authed.get(path).json()["position"] == 1200
    future = time.time() + 3600
    assert authed.put(path, json={"position": 1300, "duration": 3600, "observed_at": future}).status_code == 204
    got = authed.get(path).json()
    assert got["position"] == 1300 and got["updated_at"] <= time.time()


def test_another_database_error_in_a_save_is_still_a_server_error(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only "database is locked" is the stalled disk; a 503 for anything else would tell the family to wait for a disk
    that isn't the problem."""
    path = a_video(authed)
    # Day 35 (CI run 4521, "DID NOT RAISE" under the parallel run): the save answers after saves.ANSWER_WAIT (0.5 s)
    # whether or not its point is written, and only an error known by then reaches the answer; a later one is logged
    # ("resume point not saved") behind a 204. On a loaded host the writer thread reached the write after 0.5 s.
    # This test is about the error known in time, so the answer waits for the write.
    monkeypatch.setattr(saves, "ANSWER_WAIT", 30.0)
    db = authed.app.state.cs.db
    real = db.connect

    class Broken:
        def __init__(self, conn: Any) -> None:
            self.conn = conn

        def execute(self, sql: str, *args: Any) -> Any:
            if sql.startswith("INSERT INTO user_playback"):
                raise sqlite3.OperationalError("disk I/O error")
            return self.conn.execute(sql, *args)

    @contextmanager
    def connect() -> Iterator[Any]:
        with real() as conn:
            yield Broken(conn)

    monkeypatch.setattr(db, "connect", connect)
    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        authed.put(path, json={"position": 300, "duration": 3600})


# ----- 2. the Android app on a TV


def test_client_name_says_android_tv_for_the_android_app_on_a_tv() -> None:
    assert security.client_name(ANDROID_TV) == "Browser on Android TV"
    assert security.client_name("Clearstream-Android/0.1.0 (Android; TV)") == "Browser on Android TV"
    assert security.client_name(ANDROID_PHONE) == "Browser on Android"
    # A phone browser's User-Agent stays as it was, and so does a model that only has "TV" in its name.
    chrome = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Mobile Safari"
    assert security.client_name(chrome) == "Chrome on Android"
    assert security.client_name("Clearstream-Android/0.1.0 (Android 11; TVBox X1)") == "Browser on Android"


def test_the_android_tv_app_s_sign_in_is_named_for_the_tv(client: TestClient) -> None:
    resp = client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD, "app": True},
                       headers={"User-Agent": ANDROID_TV})
    assert resp.status_code == 200, resp.text
    client.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    devices = client.get("/api/auth/devices", headers={"User-Agent": ANDROID_TV}).json()
    assert [d["client"] for d in devices] == ["Clearstream app on Android TV"]
