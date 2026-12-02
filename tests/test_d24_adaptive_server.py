"""Day 24: adaptive quality, first step, server half (docs/STREAMING.md "Day 24: adaptive quality, first step").

The owner's slow iPhone starts on 2026-11-25 could be split into the NAS's part and the network's only by guessing:
``player_starts`` had no film and no link speed (docs/IOS-PLAYBACK.md "Day 24: iPhone starts on big films").

1. The ``start`` report's ``start_kbps`` (the link the start measured) is a named field on the diagnostic line, and kept
   with the start's film (``media_id``) in ``player_starts``; the administrator's medians include it. A value the field
   can't hold becomes None, the report kept.
2. Production's day-14 table (no such columns) gets them through app/db.py's ``_COLUMNS`` path, its rows kept.
3. Only the administrator reads them: a member's /api/health carries no start rows, its own or another's.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from app import db as app_db
from app import health
from app.routers import media
from tests.test_accounts import create
from tests.test_d7_screens import SAFARI, _screen
from tests.test_d13_server import MEDIA_LOG, _lines, _shown
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

START = {"event": "start", "mode": "remux", "native": False, "engine": "mms", "greedy": True, "position": 300}


def _until(check: Any, seconds: float = 5.0) -> bool:
    """Wait (on this thread; the app's loop runs in its portal thread) until ``check()`` holds."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return bool(check())


def _rows(db: Any) -> list[sqlite3.Row]:
    with db.connect() as conn:
        return conn.execute("SELECT username, device, media_id, start_first_ms, start_kbps FROM player_starts "
                            "ORDER BY at").fetchall()


def test_a_start_s_link_speed_and_film_are_logged_and_kept(mkv_client, caplog) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    create(client)
    phone = _screen(client, SAFARI)
    try:
        for first, kbps in ((12960, 4600), (8127, 7600), (20985, 2800)):  # the owner's 11-25 starts (IOS-PLAYBACK.md)
            r = phone.post(f"/api/media/{mid}/diagnostic", json=START | {"start_first_ms": first, "start_kbps": kbps})
            assert r.status_code == 204, r.text
        db = client.app.state.cs.db
        assert _until(lambda: len(_rows(db)) == 3), _rows(db)
        rows = _rows(db)
        assert [(r["username"], r["device"], r["media_id"], r["start_kbps"]) for r in rows] == [
            ("rowan", "Safari on iPhone", mid, 4600), ("rowan", "Safari on iPhone", mid, 7600),
            ("rowan", "Safari on iPhone", mid, 2800)], "before: no film and no link in the row"
        shown = [_shown(rec) for rec in _lines(caplog, "player diagnostic")]
        assert [(s["media_id"], s["diag_start_kbps"]) for s in shown] == [(mid, 4600), (mid, 7600), (mid, 2800)]
        [iphone] = client.get("/api/health").json()["start_timings"]
        assert (iphone["start_kbps"], iphone["start_first_ms"]) == (4600, 12960), "the medians include the link"
        assert "start_timings" not in phone.get("/api/health").json(), "a member reads no start rows, its own or others'"
    finally:
        phone.__exit__(None, None, None)


def test_a_link_speed_the_field_can_t_hold_becomes_none_and_the_report_is_kept(mkv_client, caplog) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger=MEDIA_LOG)
    for odd in (-1, media.START_KBPS_MAX + 1, "4600", True):
        r = client.post(f"/api/media/{mid}/diagnostic", json=START | {"start_first_ms": 900, "start_kbps": odd})
        assert r.status_code == 204, (odd, r.text)
    assert client.post(f"/api/media/{mid}/diagnostic", json=START | {"start_kbps": 52_000.4}).status_code == 204
    shown = [_shown(rec)["diag_start_kbps"] for rec in _lines(caplog, "player diagnostic")]
    assert shown == [None, None, None, None, 52000], shown
    db = client.app.state.cs.db
    assert _until(lambda: len(_rows(db)) == 5)
    assert [r["start_kbps"] for r in _rows(db)] == [None, None, None, None, 52000]


def test_production_s_day_14_table_gets_the_columns_and_keeps_its_rows(tmp_path: Path) -> None:
    path = tmp_path / "clearstream.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE player_starts (username TEXT NOT NULL, device TEXT NOT NULL, at REAL NOT NULL, "
                 "start_answer_ms INTEGER, start_first_ms INTEGER, start_second_ms INTEGER, "
                 "start_playing_ms INTEGER)")  # as production's (app/db.py since day 14 follow-up)
    conn.execute("INSERT INTO player_starts(username, device, at, start_first_ms) VALUES('admin', 'TV', ?, 9365)",
                 (time.time(),))
    conn.commit()
    conn.close()
    db = app_db.Database(path)
    db.initialize()
    with db.connect() as conn:
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(player_starts)")}
    assert {"media_id", "start_kbps"} <= columns, "before: no such columns, and every start report's write failed"
    assert health.record_start(db, "admin", "TV", {"start_first_ms": 8127, "start_kbps": 7600}, media_id=78607)
    assert [(r["media_id"], r["start_first_ms"], r["start_kbps"]) for r in _rows(db)] == [
        (None, 9365, None), (78607, 8127, 7600)], "the old row kept, the new one whole"
    db.initialize()  # again (every start of the app): nothing to add
    db.close()
