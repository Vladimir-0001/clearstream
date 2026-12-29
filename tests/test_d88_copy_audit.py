"""Copy audit (docs/notes/library-health/copy-audit.md): Continue watching and Switch copy, server side.

#1 a title pick whose file was deleted no longer fails Continue watching; #4 a healthy copy takes a bad copy's card,
and Switch copy offers it, only when this person may open it; #6 a film cut short offers its longer copy."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.test_accounts import create, member
from tests.test_health import FOUR_K, HD, SD, _check, _files
from tests.test_ratings import ADULT_FILM, KIDS_FILM, level, rated  # noqa: F401 - the fixture


def test_1_a_deleted_picks_title_still_opens_continue_watching(authed: TestClient, media_root: Any) -> None:
    """A title pick outlives its file (media_id ON DELETE SET NULL). Before: int(None) in _title_rows, a TypeError
    the sqlite3.Error guard let through, and Continue watching answered 500."""
    from app.routers.playback import CONTINUE_AFTER

    bad, good = "Film.2010.tt1000001.2160p.mkv", "Film.2010.tt1000001.1080p.mkv"
    ids = _files(authed, media_root, ((bad, 3000), (good, 1000)))
    _check(authed, ids[bad], "bad", duration=6000)
    _check(authed, ids[good], "ok", duration=6000)
    with authed.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        conn.execute("INSERT INTO title_pick (media_id, root_index, folder, name, read_year, read_kind, kind, title_id, "
                     "title, title_year) VALUES (NULL, 0, '', 'gone.mkv', '2010', 'movie', 'movie', 'tt1000001', "
                     "'Film', '2010')")
    assert authed.put(f"/api/playback/{ids[bad]}", json={"position": CONTINUE_AFTER + 600, "duration": 6000}
                      ).status_code == 204
    cards = authed.get("/api/playback")
    assert cards.status_code == 200, cards.text
    assert [c["media"]["id"] for c in cards.json()] == [ids[good]]
    copies = authed.get(f"/api/playback/{ids[bad]}/copies?at=600")
    assert copies.status_code == 200 and [c["id"] for c in copies.json()["copies"]] == [ids[good]]


def _openable_setup(client: TestClient, media_root: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, int], TestClient]:
    from app.routers.playback import CONTINUE_AFTER

    ids = _files(client, media_root, ((FOUR_K, 9000), (HD, 3000), (SD, 1000)))
    _check(client, ids[FOUR_K], "bad", duration=2700)
    _check(client, ids[HD], "ok", duration=2700)
    _check(client, ids[SD], "ok", duration=2700)
    create(client, "kid")
    kid = member(client, "kid")
    assert kid.put(f"/api/playback/{ids[FOUR_K]}", json={"position": CONTINUE_AFTER + 600, "duration": 2700}
                   ).status_code == 204
    return ids, kid


def test_4_another_members_unfinished_download_never_takes_the_card(authed: TestClient, media_root: Any,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """The healthy copies are another member's downloads, not theirs to open (media._hidden_from, PT-14). Before:
    Continue watching swapped the card onto one, whose Play then 404'd."""
    from app.routers import media

    ids, kid = _openable_setup(authed, media_root, monkeypatch)
    assert [c["media"]["id"] for c in kid.get("/api/playback").json()] == [ids[HD]], "the swap, when it may be opened"
    shut = {ids[HD], ids[SD]}

    async def hidden(state: Any, username: str, media_id: int, row: Any, **_: Any) -> bool:
        return username == "kid" and media_id in shut

    monkeypatch.setattr(media, "_hidden_from", hidden)
    assert [c["media"]["id"] for c in kid.get("/api/playback").json()] == [ids[FOUR_K]]
    assert kid.get(f"/api/playback/{ids[FOUR_K]}/copies?at=600").json()["copies"] == []
    assert [c["media"]["id"] for c in authed.get("/api/playback").json()] == [], "the admin has no place here"


def test_4_a_copy_above_the_ratings_level_is_never_handed_over(rated: TestClient, media_root: Any,  # noqa: F811
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """The healthy copies name a title above the person's level. Before: Continue watching and Switch copy both
    handed them over, and media_access then refused them (403)."""
    from app import display

    ids, kid = _openable_setup(rated, media_root, monkeypatch)
    level(rated, "kid", "kids")

    async def describe(state: Any, row: Any, cached: Any = None) -> dict[str, Any]:
        return {"title_id": KIDS_FILM if row["rel_path"] == FOUR_K else ADULT_FILM, "kind": "movie"}

    monkeypatch.setattr(display, "describe", describe)
    assert [c["media"]["id"] for c in kid.get("/api/playback").json()] == [ids[FOUR_K]]
    assert kid.get(f"/api/playback/{ids[FOUR_K]}/copies?at=600").json()["copies"] == []
    # the same copies within the level are handed over as before
    monkeypatch.setattr(display, "describe", lambda state, row, cached=None: _named(KIDS_FILM))
    assert [c["media"]["id"] for c in kid.get("/api/playback").json()] == [ids[HD]]
    assert [c["id"] for c in kid.get(f"/api/playback/{ids[FOUR_K]}/copies?at=600").json()["copies"]] == [ids[HD], ids[SD]]


async def _named(title_id: str) -> dict[str, Any]:
    return {"title_id": title_id, "kind": "movie"}


def test_6_a_film_cut_short_offers_its_longer_copy(authed: TestClient, media_root: Any,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """"Cut short" needs another copy over 1/SHORT_SHARE (1.11x) as long, past carry_place's 10 % CARRY_SPREAD, so
    that copy was always left out: the reason with nothing to switch to. Theatrical beside extended stays apart."""
    from app.routers import playback

    film, other = "Film.2010.1080p.mkv", "Film.2010.720p.mkv"
    ids = _files(authed, media_root, ((film, 3000), (other, 1000)))
    _check(authed, ids[film], "ok", duration=5000)
    _check(authed, ids[other], "ok", duration=6600)
    runtime = {"value": 6600.0}

    async def known(state: Any, row: Any) -> float | None:
        return runtime["value"]

    monkeypatch.setattr(playback, "_catalog_runtime", known)
    got = authed.get(f"/api/playback/{ids[film]}/copies?at=600").json()
    assert got["reasons"] == ["short"]
    assert [(c["id"], c["at"]) for c in got["copies"]] == [(ids[other], 595.0)], "the same second, a few early"
    runtime["value"] = 5300.0  # the catalog says this length: another cut, not cut short, and not offered
    assert authed.get(f"/api/playback/{ids[film]}/copies?at=600").json() == {"copies": [], "reasons": [], "kept": False}
