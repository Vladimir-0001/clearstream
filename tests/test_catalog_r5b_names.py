"""Day 1 user-team finding: a member's Matrix download read "the -matrix (1999)" on Downloads while its title sheet
said "The Matrix (1999)" (docs/CATALOG.md "Day 1"). Downloads now names a download by its catalog title."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from app.display import download_title
from app.entertainment import Title
from app.releases import normalize
from tests.conftest import FakeQbit
from tests.test_accounts import create, member

HASH = "e" * 40
MATRIX = Title(id="tt0133093", kind="movie", title="The Matrix", year="1999")


def _catalog(*titles: Title) -> dict[str, list[Title]]:
    names: dict[str, list[Title]] = {}
    for t in titles:
        names.setdefault(normalize(t.title), []).append(t)
    return names


def test_a_download_takes_the_catalog_title():
    catalog = _catalog(MATRIX, Title(id="tt0234215", kind="movie", title="The Matrix Reloaded", year="2003"),
                       Title(id="tt0118480", kind="series", title="Larkspur", year="2018–2023"))
    assert download_title("the -matrix 1999 1080p BluRay x264", catalog) == "The Matrix (1999)"
    assert download_title("the.matrix.1999.2160p.UHD", catalog) == "The Matrix (1999)"
    assert download_title("larkspur.s01e02.720p.web", catalog) == "Larkspur · S1 · E2"
    assert download_title("larkspur 2018 S01-S04 1080p", catalog) == "Larkspur · Seasons 1–4"


def test_unknown_or_ambiguous_names_keep_the_cleaned_release_name():
    twins = _catalog(Title(id="tt0000001", kind="movie", title="Crossing", year="2007"),
                     Title(id="tt0000002", kind="movie", title="Crossing", year="2024"))
    assert download_title("Crossing.1080p.WEB", twins) == "Crossing"  # two films by that name, no year: no guess
    assert download_title("Crossing.2024.1080p.WEB", twins) == "Crossing (2024)"
    assert download_title("Nosferatu.1922.1080p", twins) == "Nosferatu (1922)"  # not cached
    assert download_title("the -matrix 1999 1080p", {}) == "the matrix (1999)"  # no catalog: the stray dash goes
    assert download_title("Spider-Man.2002.1080p", {}) == "Spider-Man (2002)"  # a real hyphen stays
    assert download_title("Matrix.1962.1080p", _catalog(MATRIX)) == "Matrix (1962)"  # years too far apart


def put(fake_qbit: FakeQbit) -> None:
    fake_qbit.torrents[HASH] = {
        "hash": HASH, "name": "the -matrix 1999 1080p BluRay x264", "state": "downloading", "progress": 0.5,
        "size": 1000, "added_on": int(time.time()), "content_path": "/downloads/the -matrix 1999 1080p BluRay x264",
    }


def test_members_downloads_page_shows_the_title_sheets_name(authed: TestClient, fake_qbit: FakeQbit) -> None:
    from app.routers.torrents import invalidate_downloads_view

    cs = authed.app.state.cs  # type: ignore[attr-defined]
    cs.entertainment._write_cache("/meta/movie/tt0133093.json", {"meta": {
        "id": "tt0133093", "imdb_id": "tt0133093", "name": "The Matrix", "releaseInfo": "1999", "type": "movie"}})
    create(authed)
    rowan = member(authed)
    with cs.db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(?,?,?,?,?,?)", (time.time(), "magnet", "x", HASH, "the -matrix", "rowan"))
    put(fake_qbit)
    invalidate_downloads_view()
    mine = rowan.get("/api/torrents").json()["torrents"]
    assert [(t["title"], t["name"]) for t in mine] == [("The Matrix (1999)", "The Matrix (1999)")]
    admin = authed.get("/api/torrents").json()["torrents"]
    assert admin[0]["title"] == "The Matrix (1999)" and admin[0]["name"].startswith("the -matrix")  # admin: both


def test_a_removed_accounts_film_names_nobody_to_members(authed: TestClient, fake_qbit: FakeQbit) -> None:
    """Library sheets showed members "Removed account" as who added a film; the administrator keeps that fact."""
    sita = "f" * 40
    create(authed)
    create(authed, "two")
    rowan, two = member(authed), member(authed, "two")
    magnet = {"magnet": f"magnet:?xt=urn:btih:{sita}&dn=Sita", "attest_rights": True}
    assert rowan.post("/api/torrents/magnet", json=magnet).status_code == 201
    fake_qbit.torrents[sita] = {"hash": sita, "name": "Sita Sings the Blues", "state": "uploading", "progress": 1.0,
                                "size": 10240, "added_on": 1, "content_path": "/downloads/Films/Sita Sings the Blues"}
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    assert authed.delete("/api/admin/accounts/rowan").status_code == 204
    seen = two.get("/api/library").json()
    film = next(i for i in seen["items"] if "Sita" in i["name"])
    assert film["added_by"] == [] and film["files"][0]["added_by"] is None
    assert "Removed account" not in str(seen) and seen["stats"]["contributors"] == []
    admin = next(i for i in authed.get("/api/library").json()["items"] if "Sita" in i["name"])
    assert admin["added_by"] == ["Removed account"]
