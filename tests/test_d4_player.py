"""Day 4, player team (docs/IOS-PLAYBACK.md "Day 4: frozen picture", docs/LIBRARY-HEALTH.md "Day 4"): the player's
"damaged at" report.

When the player's repair of a damaged spot fails (the "This copy is damaged" card) or it skips past one, it posts
``event: "damaged"`` with ``damaged_at`` to ``/api/media/{id}/diagnostic``. The spot is kept in library health with the
file's path, size and mtime, so the title page (``/api/health``) and ``/api/media/{id}/health`` say "This copy may
glitch around 47:09" before anyone presses Play again. Before day 4 the diagnostic only logged, and refused the event.
"""

from __future__ import annotations

import os
import time

import pytest
from fastapi.testclient import TestClient

from app import health
from app.routers import media
from tests.test_accounts import create, member

SITA = "Films/Sita Sings the Blues/Sita.Sings.the.Blues.mp4"


@pytest.fixture
def film(authed: TestClient, media_root) -> int:  # media_root: the library it scans
    state = authed.app.state.cs  # type: ignore[attr-defined]
    state.indexer.scan()
    with state.db.connect() as conn:
        return int(conn.execute("SELECT id FROM media WHERE rel_path=?", (SITA,)).fetchone()["id"])


def report(client: TestClient, media_id: int, at: float | None, **extra) -> int:
    body = {"event": "damaged", "mode": "remux", "reason": "skipped", "trigger": "frozen", **extra}
    if at is not None:
        body["damaged_at"] = at
    return client.post(f"/api/media/{media_id}/diagnostic", json=body).status_code


def test_a_damaged_report_names_the_spot_on_the_title_page_and_in_the_files_health(authed, film) -> None:
    assert authed.get(f"/api/media/{film}/health").json() == {"status": "unchecked"}
    assert report(authed, film, 2829.4) == 204
    stored = authed.get(f"/api/media/{film}/health").json()
    assert stored["status"] == "warning" and stored["unchecked"] is True
    [issue] = stored["issues"]
    assert issue == {"code": "played_damage", "severity": "warning", "at_seconds": 2829,
                     "message": "This copy may glitch around 47:09 (a player couldn’t play through it)"}
    summary = authed.get("/api/health").json()
    [item] = summary["items"]  # what the title page's health note reads (healthProblem)
    assert item["id"] == film and item["status"] == "warning" and item["issues"] == [issue]
    assert item["checked_at"] is None
    # Day 6 (U5-6): counted as the warning its row is, and not as checked (tests/test_d6_server.py).
    assert summary["counts"]["warning"] == 1 and summary["checked"] == 0


def test_a_checked_file_keeps_its_verdict_and_counts_as_a_warning_when_it_was_ok(authed, film) -> None:
    state = authed.app.state.cs  # type: ignore[attr-defined]
    with state.db.connect() as conn:
        row = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id=?", (film,)).fetchone()
    ok = {"status": "ok", "issues": [], "checked_at": time.time(), "version": health.VERSION, "duration": 5000.0}
    health.store(state.db, film, row["rel_path"], row["size"], row["mtime"], ok)
    assert authed.get("/api/health").json()["items"] == []
    assert report(authed, film, 95) == 204
    summary = authed.get("/api/health").json()
    assert summary["counts"]["ok"] == 0 and summary["counts"]["warning"] == 1
    assert summary["items"][0]["status"] == "warning"
    assert "unchecked" not in authed.get(f"/api/media/{film}/health").json()

    bad = {**ok, "status": "bad", "issues": [{"code": "audio_ends", "severity": "bad", "message": "Audio stops at 8:13 "
                                              "of 48:21", "at_seconds": 493.1}]}
    health.store(state.db, film, row["rel_path"], row["size"], row["mtime"], bad)
    stored = authed.get(f"/api/media/{film}/health").json()
    assert stored["status"] == "bad", "a worse verdict stays"
    assert [i["code"] for i in stored["issues"]] == ["audio_ends", "played_damage"]
    assert stored["issues"][1]["message"] == "This copy may glitch around 1:35 (a player couldn’t play through it)"


def test_reports_near_a_spot_count_towards_it_and_a_file_has_at_most_five(authed, film) -> None:
    state = authed.app.state.cs  # type: ignore[attr-defined]
    assert report(authed, film, 120) == 204
    assert report(authed, film, 100) == 204  # the earlier time is kept (a stop can be a buffer late)
    assert report(authed, film, 129) == 204
    with state.db.connect() as conn:
        assert [tuple(r) for r in conn.execute("SELECT at_seconds, reports FROM media_damage")] == [(100, 3)]
    for at in (600, 1200, 1800, 2400, 3000):
        assert report(authed, film, at) == 204  # the sixth spot is not kept, but the report is still answered
    message = authed.get(f"/api/media/{film}/health").json()["issues"][0]["message"]
    assert message == "This copy may glitch around 1:40, 10:00, 20:00, 30:00, 40:00 (a player couldn’t play through them)"


def test_a_replaced_file_starts_clean(authed, film, media_root) -> None:
    assert report(authed, film, 300) == 204
    path = media_root / SITA
    later = path.stat().st_mtime + 600
    os.utime(path, (later, later))
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    assert authed.get(f"/api/media/{film}/health").json() == {"status": "unchecked"}
    assert authed.get("/api/health").json()["items"] == []
    assert report(authed, film, 900) == 204
    assert authed.get(f"/api/media/{film}/health").json()["issues"][0]["at_seconds"] == 900  # the old spot is gone


def test_damaged_at_is_validated(authed, film) -> None:
    assert report(authed, film, None) == 422, "damaged names its spot"
    assert authed.post(f"/api/media/{film}/diagnostic", json={"event": "start", "damaged_at": 5}).status_code == 422
    for bad in (-1, 1e9, "soon"):
        assert report(authed, film, bad) == 422, bad
    # JSON has no NaN or Infinity; Python's encoder writes them as bare words, which the server refuses too.
    body = '{"event": "damaged", "damaged_at": Infinity}'
    assert authed.post(f"/api/media/{film}/diagnostic", content=body,
                       headers={"Content-Type": "application/json"}).status_code == 422
    assert report(authed, 999999, 10) == 404
    assert report(authed, film, 10, reason="x" * 41) == 422  # the old fields keep their bounds
    with authed.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        assert conn.execute("SELECT COUNT(*) FROM media_damage").fetchone()[0] == 0


def test_damaged_reports_share_the_diagnostics_rate_limit(authed, film, monkeypatch) -> None:
    create(authed)
    rowan = member(authed)
    monkeypatch.setattr(media, "DIAGNOSTICS_PER_MINUTE", 3)
    assert [report(rowan, film, 60 * i) for i in range(4)] == [204, 204, 204, 429]
    with authed.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        assert conn.execute("SELECT COUNT(*) FROM media_damage").fetchone()[0] == 3
