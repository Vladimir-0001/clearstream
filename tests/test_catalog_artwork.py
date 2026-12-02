"""Admin "Wrong artwork": an admin marks a title's poster or backdrop as wrong, for everyone (docs/CATALOG.md "Round 4").

It replaces editing WRONG_UPSTREAM_POSTERS in code; that list stays as seed entries.
"""

import json

import httpx

from tests.conftest import login
from tests.test_accounts import create, member

FILM = "tt1000001"
PLANET_EARTH = "tt0795176"  # seed entry: metahub serves another documentary's poster for it


def meta(identity, name, kind="movie"):
    return {"id": identity, "imdb_id": identity, "type": kind, "name": name, "releaseInfo": "2006",
            "description": "A story.", "genres": ["Documentary"], "imdbRating": "8.0",
            "poster": f"https://images.metahub.space/poster/small/{identity}/img",
            "background": f"https://images.metahub.space/background/medium/{identity}/img"}


def serve(upstream):
    film, planet = meta(FILM, "Some Film"), meta(PLANET_EARTH, "Planet Earth", "series")
    upstream.routes[f"v3-cinemeta.strem.io/meta/movie/{FILM}.json"] = lambda r: httpx.Response(200, json={"meta": film})
    upstream.routes[f"v3-cinemeta.strem.io/meta/series/{PLANET_EARTH}.json"] = lambda r: httpx.Response(
        200, json={"meta": planet})
    upstream.routes["cinemeta-catalogs.strem.io/top/catalog/movie/top.json"] = lambda r: httpx.Response(
        200, json={"metas": [film]})
    upstream.routes["cinemeta-catalogs.strem.io/top/catalog/series/top.json"] = lambda r: httpx.Response(
        200, json={"metas": [planet]})


def art(client, kind, identity):
    """The poster and backdrop one viewer gets from the title sheet and from Browse."""
    sheet = client.get(f"/api/entertainment/title/{kind}/{identity}").json()
    card = next(t for t in client.get("/api/entertainment/catalog", params={"kind": kind}).json()["items"]
                if t["id"] == identity)
    return (sheet["poster"], sheet["backdrop"]), (card["poster"], card["backdrop"])


def test_members_cannot_read_or_mark_artwork(authed, upstream):
    serve(upstream)
    create(authed)
    rowan = member(authed)
    assert rowan.get(f"/api/entertainment/artwork/{FILM}").status_code == 403
    assert rowan.put(f"/api/entertainment/artwork/{FILM}", json={"poster": True}).status_code == 403
    no_csrf = authed.headers.pop("X-CSRF-Token")
    assert authed.put(f"/api/entertainment/artwork/{FILM}", json={"poster": True}).status_code == 403
    authed.headers["X-CSRF-Token"] = no_csrf
    assert authed.put(f"/api/entertainment/artwork/{FILM}", json={}).status_code == 422
    assert authed.put("/api/entertainment/artwork/not-an-id", json={"poster": True}).status_code == 422
    poster = f"https://images.metahub.space/poster/small/{FILM}/img"
    assert art(rowan, "movie", FILM)[0][0] == poster  # nothing changed


def test_a_mark_takes_effect_for_everyone_and_can_be_undone(authed, upstream, make_client, settings):
    serve(upstream)
    create(authed)
    rowan = member(authed)
    assert rowan.put(f"/api/entertainment/watchlist/movie/{FILM}").status_code == 204  # saved before the mark
    poster = f"https://images.metahub.space/poster/small/{FILM}/img"
    backdrop = f"https://images.metahub.space/background/medium/{FILM}/img"
    assert art(rowan, "movie", FILM) == ((poster, backdrop), (poster, backdrop))  # cached everywhere now

    marked = authed.put(f"/api/entertainment/artwork/{FILM}", json={"poster": True, "backdrop": True})
    assert marked.status_code == 200, marked.text
    assert marked.json() | {"at": None} == {"id": FILM, "poster": True, "backdrop": True, "seeded": [],
                                            "by": "admin", "at": None}
    assert art(rowan, "movie", FILM) == ((None, None), (None, None))
    assert rowan.get("/api/entertainment/watchlist").json()[0]["poster"] is None
    with authed.app.state.cs.db.connect() as conn:
        assert json.loads(conn.execute("SELECT value FROM settings WHERE key='artwork_overrides'").fetchone()[0])[
            FILM]["poster"] is True
        assert conn.execute("SELECT action, target FROM audit WHERE action='artwork.mark'").fetchone()[1] == FILM

    fresh = make_client(settings)  # survives a restart
    login(fresh)
    assert art(fresh, "movie", FILM) == ((None, None), (None, None))

    assert authed.put(f"/api/entertainment/artwork/{FILM}", json={"backdrop": False}).json()["backdrop"] is False
    assert art(rowan, "movie", FILM) == ((None, backdrop), (None, backdrop))
    assert authed.put(f"/api/entertainment/artwork/{FILM}", json={"poster": False}).json()["poster"] is False
    assert art(rowan, "movie", FILM) == ((poster, backdrop), (poster, backdrop))
    with authed.app.state.cs.db.connect() as conn:
        assert json.loads(conn.execute("SELECT value FROM settings WHERE key='artwork_overrides'").fetchone()[0]) == {}


def test_seed_entries_still_apply_and_an_admin_may_clear_one(authed, upstream):
    serve(upstream)
    backdrop = f"https://images.metahub.space/background/medium/{PLANET_EARTH}/img"
    assert art(authed, "series", PLANET_EARTH) == ((None, backdrop), (None, backdrop))
    state = authed.get(f"/api/entertainment/artwork/{PLANET_EARTH}").json()
    assert state | {"at": None, "by": None} == {"id": PLANET_EARTH, "poster": True, "backdrop": False,
                                                "seeded": ["poster"], "at": None, "by": None}
    cleared = authed.put(f"/api/entertainment/artwork/{PLANET_EARTH}", json={"poster": False}).json()
    assert cleared["poster"] is False
    poster = f"https://images.metahub.space/poster/small/{PLANET_EARTH}/img"
    assert art(authed, "series", PLANET_EARTH) == ((poster, backdrop), (poster, backdrop))
    assert authed.put(f"/api/entertainment/artwork/{PLANET_EARTH}", json={"poster": True}).json()["poster"] is True
    assert art(authed, "series", PLANET_EARTH) == ((None, backdrop), (None, backdrop))
    with authed.app.state.cs.db.connect() as conn:  # back to the seed: nothing stored for it
        assert json.loads(conn.execute("SELECT value FROM settings WHERE key='artwork_overrides'").fetchone()[0]) == {}


def test_stored_payloads_lose_marked_images_on_the_way_out(tmp_path):
    """My List rows and recommendation slates were saved before a mark; scrub() applies it to them."""
    from app.db import Database
    from app.entertainment import EntertainmentCatalog

    db = Database(tmp_path / "x.sqlite")
    db.initialize()
    catalog = EntertainmentCatalog(None, db)  # type: ignore[arg-type]
    catalog.set_art(FILM, {"backdrop": True}, "admin")
    slate = {"hero": {"id": FILM, "kind": "movie", "poster": "p", "backdrop": "b"},
             "for_you": [{"id": PLANET_EARTH, "kind": "series", "poster": "p", "backdrop": "b"}, None],
             "note": {"id": FILM}}  # not a title: no kind
    assert catalog.scrub(slate) == {"hero": {"id": FILM, "kind": "movie", "poster": "p", "backdrop": None},
                                    "for_you": [{"id": PLANET_EARTH, "kind": "series", "poster": None,
                                                 "backdrop": "b"}, None],
                                    "note": {"id": FILM}}


def test_marking_artwork_never_overwrites_overrides_that_could_not_be_read(tmp_path):
    """Review of round 4: when reading the stored overrides failed, set_art wrote this one mark over all of them."""
    import sqlite3

    import pytest

    from app.db import Database
    from app.entertainment import EntertainmentCatalog

    db = Database(tmp_path / "x.sqlite")
    db.initialize()
    EntertainmentCatalog(None, db).set_art(FILM, {"backdrop": True}, "admin")  # type: ignore[arg-type]
    before = db.get_setting("artwork_overrides")
    catalog = EntertainmentCatalog(None, db)  # type: ignore[arg-type]
    real = db.get_setting

    def locked(key):
        raise sqlite3.OperationalError("database is locked")

    db.get_setting = locked  # type: ignore[method-assign]
    assert catalog._load_art() == {}  # a read goes on with the seeds only
    with pytest.raises(sqlite3.Error):
        catalog.set_art("tt0133093", {"poster": True}, "admin")
    db.get_setting = real  # type: ignore[method-assign]
    assert db.get_setting("artwork_overrides") == before  # the earlier mark is still there
    catalog.set_art("tt0133093", {"poster": True}, "admin")  # and once it can be read, both are kept
    assert set(json.loads(db.get_setting("artwork_overrides"))) == {FILM, "tt0133093"}
