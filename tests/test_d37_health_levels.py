"""Day 37 audit (docs/PARENTAL.md "What is enforced where"): ``GET /api/health`` follows a person's ratings level.

The audit of b5b46925 found the Library health list naming every damaged file's matched title, episode and id, and
counting every file, to any signed-in member: a child with the Kids level could read the names of R-rated films off it
(the title page asks it for its damage note, so every app asks it, not only Settings). Each file is named by the real
``display.describe`` from the catalog cache, as the player names it; no mock.
"""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from app import health
from app.entertainment import MOVIES
from tests.test_accounts import create, member
from tests.test_entertainment import metadata
from tests.test_ratings_routes import _rate

KIDS_FILM, ADULT_FILM = MOVIES[0], MOVIES[2]
DAMAGED = {"status": "bad", "issues": [{"code": "decode_errors", "severity": "error",
                                         "message": "2 decoding errors in short samples at 0:10, 0:20; replace it"}],
           "checked_at": 1.0, "version": health.VERSION}
FINE = {"status": "ok", "issues": [], "checked_at": 1.0, "version": health.VERSION}


def _library(client: TestClient) -> dict[str, int]:
    """A G film, an R film and a music track, each damaged; and a fine G film, so the counts have an ``ok``."""
    state = client.app.state.cs  # type: ignore[attr-defined]
    for identity, name in ((KIDS_FILM, "Kite Day"), (ADULT_FILM, "Night Ledger")):
        state.entertainment._write_cache(f"/meta/movie/{identity}.json", metadata(identity, name))
    _rate(state, KIDS_FILM, "G")
    _rate(state, ADULT_FILM, "R")
    now = time.time()
    files = {"kids": ("Films/Kite Day (2024).mkv", "Kite Day (2024)", "video", DAMAGED),
             "kids_ok": ("Films/Kite Day (2024) 2.mkv", "Kite Day (2024)", "video", FINE),
             "adult": ("Films/Night Ledger (2024).mkv", "Night Ledger (2024)", "video", DAMAGED),
             "music": ("Music/Band/Song.flac", "Song", "audio", DAMAGED)}
    ids = {}
    with state.db.connect() as conn:
        for key, (path, title, kind, _result) in files.items():
            conn.execute("INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                         "VALUES(0, ?, ?, ?, 'video/x-matroska', 1000, ?, ?)", (path, title, kind, now, now))
            ids[key] = conn.execute("SELECT id FROM media WHERE rel_path = ?", (path,)).fetchone()[0]
    for key, (path, _title, _kind, result) in files.items():
        health.store(state.db, ids[key], path, 1000, now, result)
    return ids


def test_a_childs_health_list_names_and_counts_only_files_within_the_level(authed: TestClient) -> None:
    ids = _library(authed)
    create(authed, "kid")
    authed.patch("/api/admin/accounts/kid", json={"ratings": "kids"})
    kid = member(authed, "kid")

    grown_up = authed.get("/api/health").json()
    assert {i["id"] for i in grown_up["items"]} == {ids["kids"], ids["adult"], ids["music"]}
    assert grown_up["total"] == 4 and grown_up["counts"]["bad"] == 3

    answer = kid.get("/api/health")
    assert answer.status_code == 200, answer.text
    seen = answer.json()
    assert [i["id"] for i in seen["items"]] == [ids["kids"]], "an R film's or a music track's damage named to a child"
    assert "Night Ledger" not in answer.text
    assert seen["total"] == 2, "files above the level counted for a child"
    assert seen["counts"]["bad"] == 1 and seen["counts"]["ok"] == 1


def test_an_unrestricted_member_still_sees_every_damaged_file(authed: TestClient) -> None:
    ids = _library(authed)
    create(authed, "grown")
    seen = member(authed, "grown").get("/api/health").json()
    assert {i["id"] for i in seen["items"]} == {ids["kids"], ids["adult"], ids["music"]}
    assert seen["total"] == 4
