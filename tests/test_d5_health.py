"""Day 5, admin-health team: player-reported damage spots (docs/LIBRARY-HEALTH.md "Day 5").

1. The administrator's ``GET /api/health`` carries each player-reported spot (time, how many accounts, confirmed or
   not, the latest report) for Settings' list; ``POST /api/media/{id}/health/played/confirm`` confirms one, and
   ``DELETE /api/media/{id}/health/played?at=`` clears one. Members get neither the details nor the routes.
2. One account's unconfirmed spots are capped: PLAYED_ACCOUNT_FILE_MAX in a file, PLAYED_ACCOUNT_MAX in 30 days.
   Past them its new spots are not kept, and past the total its reports do not confirm another account's spot.
3. A member's ``GET /api/health`` names files by catalog name only (no ``rel_path``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app import health
from tests.test_accounts import create, member
from tests.test_d4_review import SITA, _id, _listed, _report, _spots

pytestmark = pytest.mark.usefixtures("fresh_playback")


def _films(client: Any, media_root: Path, count: int) -> list[int]:
    """``count`` more small films in the library (the indexer lists them by extension; nothing reads them)."""
    for n in range(count):
        folder = media_root / "Films" / f"Spare Film {n} (2001)"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"Spare.Film.{n}.2001.mp4").write_bytes(bytes([n]) * 4096)
    _id(client)  # scans
    return [_id(client, f"Films/Spare Film {n} (2001)/Spare.Film.{n}.2001.mp4") for n in range(count)]


def _item(client: Any, media_id: int) -> dict[str, Any]:
    return next(i for i in client.get("/api/health").json()["items"] if i["id"] == media_id)


# ----- 2. the per-account caps


def test_one_account_holds_at_most_three_unconfirmed_spots_in_a_file(authed, media_root) -> None:
    sita = _id(authed)
    create(authed, "sister")
    create(authed, "cousin")
    sister, cousin = member(authed, "sister"), member(authed, "cousin")
    for at in (100, 600, 1200, 1800):
        assert _report(sister, sita, at) == 204  # answered as before: the player never needs to know
    assert _spots(sister, sita) == ["1:40", "10:00", "20:00"], "the fourth is not kept, not even for the reporter"
    assert _spots(authed, sita) == ["1:40", "10:00", "20:00"]
    # Her reports near her own spots still count towards them, and the file still takes another account's spots.
    assert _report(sister, sita, 610) == 204
    assert [s["reports"] for s in _item(authed, sita)["played"]] == [1, 2, 1]
    assert _report(cousin, sita, 2400) == 204 and _report(cousin, sita, 3000) == 204
    assert _spots(cousin, sita) == ["40:00", "50:00"]
    # The administrator is not capped (its spots are confirmed at once, so they count for nobody's cap).
    state = authed.app.state.cs
    with state.db.connect() as conn:
        conn.execute("DELETE FROM media_damage")
    for at in (100, 600, 1200, 1800, 2400):
        assert health.report_played(state.db, sita, at, "admin", admin=True)
    assert len(_spots(cousin, sita)) == 5


def test_a_confirmed_spot_frees_the_reporters_place_in_the_file(authed, media_root) -> None:
    sita = _id(authed)
    create(authed, "sister")
    sister = member(authed, "sister")
    for at in (100, 600, 1200):
        assert _report(sister, sita, at) == 204
    assert authed.post(f"/api/media/{sita}/health/played/confirm", json={"at_seconds": 600}).status_code == 204
    assert _report(sister, sita, 1800) == 204
    assert _spots(sister, sita) == ["1:40", "10:00", "20:00", "30:00"]


def test_one_account_marks_at_most_twenty_unconfirmed_spots_and_then_confirms_nothing(authed, media_root) -> None:
    films = _films(authed, media_root, 7)
    sita = _id(authed)
    state = authed.app.state.cs
    for name in ("sister", "cousin", "aunt"):
        create(authed, name)
    cousin, aunt = member(authed, "cousin"), member(authed, "aunt")
    kept = [health.report_played(state.db, film, at, "sister") for film in films for at in (100, 600, 1200)]
    assert kept.count(True) == health.PLAYED_ACCOUNT_MAX == 20 and kept[-1] is False
    with state.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM media_damage").fetchone()[0] == 20
    # Past the total, a report on another account's spot is counted but no longer confirms it for everyone.
    assert _report(cousin, sita, 300) == 204
    assert not health.report_played(state.db, sita, 900, "sister"), "and no new spot anywhere"
    assert health.report_played(state.db, sita, 305, "sister")
    assert _spots(cousin, sita) == ["5:00"] and _spots(aunt, sita) == [], "the reporters see it, nobody else yet"
    assert [(s["reporters"], s["confirmed"]) for s in _item(authed, sita)["played"]] == [(2, False)]
    assert _report(aunt, sita, 290) == 204  # a third account in good standing does confirm it
    assert _spots(cousin, sita) == ["4:50"] and _spots(member(authed, "sister"), sita) == ["4:50"]
    # Spots older than the window no longer count against her.
    with state.db.connect() as conn:
        conn.execute("UPDATE media_damage SET reported_at = reported_at - ? WHERE media_id = ?",
                     (health.PLAYED_ACCOUNT_WINDOW + 60, films[0]))
    assert health.report_played(state.db, sita, 2000, "sister")


# ----- 1. the administrator's list, Confirm and Clear


def test_the_administrators_list_carries_each_spot_and_members_get_names_only(authed, media_root) -> None:
    sita = _id(authed)
    create(authed, "sister")
    create(authed, "cousin")
    sister, cousin = member(authed, "sister"), member(authed, "cousin")
    assert _report(sister, sita, 600) == 204
    assert _report(cousin, sita, 605) == 204
    assert _report(sister, sita, 1800) == 204
    item = _item(authed, sita)
    assert item["rel_path"] == SITA
    played = item["played"]
    assert [(s["at_seconds"], s["reporters"], s["reports"], s["confirmed"]) for s in played] == [
        (600, 2, 2, True), (1800, 1, 1, False)]
    assert all(isinstance(s["reported_at"], float) for s in played)
    assert "sister" not in str(played), "how many accounts, not who"
    # Members: catalog names only, and no per-spot details.
    mine = _item(sister, sita)
    assert "rel_path" not in mine and "played" not in mine
    assert mine["title"] and "Sita.Sings" not in str(mine)
    assert "rel_path" not in _item(cousin, sita)


def test_the_administrator_confirms_a_spot_for_everyone(authed, media_root) -> None:
    sita = _id(authed)
    create(authed, "sister")
    create(authed, "cousin")
    sister, cousin = member(authed, "sister"), member(authed, "cousin")
    assert _report(sister, sita, 600) == 204
    assert _spots(cousin, sita) == [] and not _listed(cousin, sita)
    url = f"/api/media/{sita}/health/played/confirm"
    assert sister.post(url, json={"at_seconds": 600}).status_code == 403, "members cannot confirm"
    assert cousin.post(url, json={"at_seconds": 600}).status_code == 403
    csrf = authed.headers.pop("X-CSRF-Token")
    assert authed.post(url, json={"at_seconds": 600}).status_code == 403, "CSRF, as every administrator write"
    authed.headers["X-CSRF-Token"] = csrf
    assert authed.post(url, json={"at_seconds": 601}).status_code == 404, "an exact spot"
    assert authed.post(url, json={"at_seconds": -1}).status_code == 422
    assert authed.post(url, json={"at_seconds": 600}).status_code == 204
    assert _spots(cousin, sita) == ["10:00"] and _listed(cousin, sita)
    assert _item(authed, sita)["played"][0]["confirmed"] is True
    # A changed file has no spot to confirm.
    (media_root / SITA).write_bytes(b"\x00" * 20480)
    _id(authed)
    assert authed.post(url, json={"at_seconds": 600}).status_code == 404


def test_the_administrator_clears_one_spot_or_all(authed, media_root) -> None:
    sita = _id(authed)
    create(authed, "sister")
    sister = member(authed, "sister")
    for at in (600, 1800):
        assert _report(authed, sita, at) == 204
    assert sister.delete(f"/api/media/{sita}/health/played?at=600").status_code == 403
    assert authed.delete(f"/api/media/{sita}/health/played?at=600").status_code == 204
    assert _spots(sister, sita) == ["30:00"]
    assert authed.delete(f"/api/media/{sita}/health/played?at=-5").status_code == 422
    assert authed.delete(f"/api/media/{sita}/health/played").status_code == 204
    assert _spots(sister, sita) == [] and not _listed(authed, sita)
