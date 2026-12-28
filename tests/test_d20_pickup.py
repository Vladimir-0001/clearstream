"""Day 20, Pick up here (docs/EPISODES.md "Day 20: Pick up here"; docs/ROADMAP.md item 1).

A resume point now remembers the sign-in that saved it (``user_playback.saved_by``, the ``sessions`` rowid, and
``saved_from``, that sign-in's name then; both additive). ``GET /api/playback`` answers each card's ``saved_from`` for
the asking sign-in: ``{screen, here, ago}``. The laptop's Home offers "From your iPhone · 4 min ago" from it, and
the TV the first Continue watching card's "From your iPhone" badge; never for the asking screen's own point.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.db import Database
from app.routers import playback
from app.routers.playback import screen_name
from tests.conftest import ADMIN_PASSWORD
from tests.helpers import screen

IPHONE_APP = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
              "Mobile/15E148")
WINDOWS = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
FILM = 5400.0


def _screen(authed: TestClient, agent: str, app: bool = False) -> TestClient:
    """Another sign-in of the same account (its own cookie jar), as a phone or a laptop signs in."""
    other = screen(authed, headers={"User-Agent": agent})   # day 22: its exit never shuts the app down (helpers.py)
    resp = other.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD, "app": app})
    assert resp.status_code == 200, resp.text
    other.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    return other


def _film(client: TestClient) -> int:
    client.app.state.cs.indexer.scan()
    items = client.get("/api/media", params={"q": "Sita", "page_size": 5}).json()["items"]
    return int(next(i["id"] for i in items if i["kind"] == "video"))


def _save(client: TestClient, media_id: int, position: float, ago: float = 0.0) -> None:
    resp = client.put(f"/api/playback/{media_id}", json={"position": position, "duration": FILM,
                                                         "observed_at": time.time() - ago})
    assert resp.status_code == 204, resp.text
    # The PUT answers 204 after saves.ANSWER_WAIT (0.5 s) even when the point is still waiting for the writer, and the
    # Continue list (GET /api/playback) reads only the database. On a loaded PC (a 3-worker preflight at load 22) the
    # write came after the list read, so _card found no card (StopIteration). Wait for the writer, as a screen would.
    assert client.app.state.cs._saves.settle(("admin", media_id), 5)


def _card(client: TestClient, media_id: int) -> dict:
    return next(c for c in client.get("/api/playback").json() if c["media"]["id"] == media_id)


def test_the_screen_names_say_only_what_the_sign_in_s_name_says() -> None:
    assert screen_name("Clearstream app on iPhone") == "iPhone"
    assert screen_name("Safari on iPhone") == "iPhone"
    assert screen_name("Chrome on Windows") == "Windows PC"
    assert screen_name("Clearstream app on Windows") == "Windows PC"
    assert screen_name("Clearstream TV (tizen)") == "Samsung TV"
    assert screen_name("Clearstream TV (webos)") == "LG TV"
    assert screen_name("Clearstream TV (browser)") == "TV"
    assert screen_name("Clearstream app on Android TV") == "Android TV"
    assert screen_name("Chrome on Android") == "Android device"  # not "phone": the name doesn't say so
    assert screen_name("device") == "TV"
    assert screen_name("Browser") == "" and screen_name("browser") == "" and screen_name(None) == ""


def test_the_phone_s_point_is_offered_on_the_laptop_and_not_on_the_phone(authed: TestClient) -> None:
    mid = _film(authed)
    phone, laptop = _screen(authed, IPHONE_APP, app=True), _screen(authed, WINDOWS)
    try:
        _save(phone, mid, 4324.0, ago=240)  # 1:12:04, 4 min ago
        seen = _card(laptop, mid)
        assert seen["position"] == 4324.0
        assert seen["saved_from"]["screen"] == "iPhone" and seen["saved_from"]["here"] is False
        assert 239 <= seen["saved_from"]["ago"] <= 260, seen["saved_from"]
        assert set(seen["saved_from"]) == {"screen", "here", "ago"}, "the session id stays on the server"
        assert _card(phone, mid)["saved_from"]["here"] is True, "never the asking screen's own point"
        # The laptop plays on: now the phone is offered the laptop's point, and the laptop sees its own.
        _save(laptop, mid, 4500.0)
        # Day 24 (docs/CI.md): one read; two reads a beat apart differed in "ago" under CI load.
        saved_from = _card(phone, mid)["saved_from"]
        assert saved_from == {**saved_from, "screen": "Windows PC", "here": False}
        assert _card(laptop, mid)["saved_from"]["here"] is True
        # An older save (a slow keepalive from the phone) changes neither the point nor who saved it.
        _save(phone, mid, 4400.0, ago=600)
        assert _card(phone, mid)["position"] == 4500.0 and _card(phone, mid)["saved_from"]["screen"] == "Windows PC"
    finally:
        phone.__exit__(None, None, None)
        laptop.__exit__(None, None, None)


def test_a_new_sign_in_of_the_same_screen_is_never_offered_its_own_film(authed: TestClient) -> None:
    """Day 20 review: `here` was per sign-in, not per screen. Signed out and in again on the same laptop within 30 min,
    the laptop was offered its own film as "Playing on another screen". A sign-in with the saving one's name is here."""
    mid = _film(authed)
    laptop, phone = _screen(authed, WINDOWS), _screen(authed, IPHONE_APP, app=True)
    again = None
    try:
        _save(laptop, mid, 1200.0, ago=120)
        assert laptop.post("/api/auth/logout").status_code in (200, 204)
        again = _screen(authed, WINDOWS)  # the same Chrome on Windows, signed in afresh
        assert _card(again, mid)["saved_from"]["here"] is True, "was False: its own film offered as another screen's"
        assert _card(phone, mid)["saved_from"]["here"] is False, "the iPhone is still offered the laptop's point"
        # And the other way round: the phone's point is still the laptop's pick-up after its new sign-in.
        _save(phone, mid, 1300.0)
        saved_from = _card(again, mid)["saved_from"]
        assert saved_from == {**saved_from, "screen": "iPhone", "here": False}
        assert set(_card(again, mid)["saved_from"]) == {"screen", "here", "ago"}, "the sign-in's name stays here"
    finally:
        for c in (laptop, phone, again):
            if c is not None:
                c.__exit__(None, None, None)


def test_the_same_screen_name_is_here_and_a_nameless_sign_in_is_not_everyone(authed: TestClient) -> None:
    """"Add a person" as oneself on the TV: a second TV sign-in, the same "Clearstream TV (tizen)". By name, unit-level."""
    mid = _film(authed)
    cs = authed.app.state.cs
    with cs.db.connect() as conn:
        row = conn.execute("SELECT * FROM media WHERE id=?", (mid,)).fetchone()
        conn.execute("UPDATE sessions SET client=? WHERE username='admin'", ("Clearstream TV (tizen)",))
        digest = conn.execute("SELECT token_hash FROM sessions WHERE username='admin' LIMIT 1").fetchone()[0]

    def answer(name: str | None) -> bool:
        card = [playback.ContinueItem(media=playback._item(row), position=900.0, duration=FILM, played_at=time.time(),
                                      saved_from={"by": 10_000, "screen": screen_name(name), "name": name})]
        return asyncio.run(playback._for_signin(cs, SimpleNamespace(digest=digest), card))[0].saved_from["here"]

    assert answer("Clearstream TV (tizen)") is True, "another sign-in of this TV"
    assert answer("Clearstream app on iPhone") is False
    assert answer(None) is False, "a saving sign-in with no name is never taken for this one"


def test_a_point_from_before_day_20_or_a_sign_in_not_found_offers_nothing(authed: TestClient) -> None:
    mid = _film(authed)
    db = authed.app.state.cs.db
    with db.connect() as conn:
        conn.execute("INSERT INTO user_playback(username,media_id,position,duration,updated_at) VALUES(?,?,?,?,?)",
                     ("admin", mid, 600.0, FILM, time.time() - 60))
    assert _card(authed, mid)["saved_from"] is None, "an old point: no screen known"
    phone = _screen(authed, IPHONE_APP, app=True)
    try:
        _save(phone, mid, 900.0)
        assert _card(authed, mid)["saved_from"]["here"] is False
        # The saving sign-in ended (signed out): the point still came from the iPhone, and says so.
        assert phone.post("/api/auth/logout").status_code in (200, 204)
        saved_from = _card(authed, mid)["saved_from"]  # one answer: its "ago" moves between two asks on a slow host
        assert saved_from == {**saved_from, "screen": "iPhone", "here": False}
    finally:
        phone.__exit__(None, None, None)


def test_a_busy_database_or_an_unknown_sign_in_answers_here(authed: TestClient) -> None:
    """The asking sign-in can't be read: "here", so nothing is offered that may not be true. And the shared read's
    cards are copied, never changed (another sign-in of the account gets its own answer)."""
    mid = _film(authed)
    cs = authed.app.state.cs
    with cs.db.connect() as conn:
        row = conn.execute("SELECT * FROM media WHERE id=?", (mid,)).fetchone()
    shared = [playback.ContinueItem(media=playback._item(row), position=900.0, duration=FILM, played_at=time.time() - 30,
                                    saved_from={"by": 99, "screen": "iPhone"})]

    class Busy:
        def connect(self):
            raise sqlite3.OperationalError("database is locked")

    def answer(state: object, digest: str) -> dict:
        return asyncio.run(playback._for_signin(state, SimpleNamespace(digest=digest), shared))[0].saved_from

    assert answer(SimpleNamespace(db=Busy()), "d" * 64)["here"] is True
    assert answer(cs, "")["here"] is True, "a Session not from get_session (no digest)"
    assert answer(cs, "0" * 64)["here"] is True, "a sign-in not in the table"
    assert 29 <= answer(cs, "0" * 64)["ago"] <= 40
    assert shared[0].saved_from == {"by": 99, "screen": "iPhone"}, "the shared card is unchanged"


def test_a_next_episode_card_has_no_saving_screen() -> None:
    assert playback.ContinueItem.model_fields["saved_from"].default is None


def test_the_columns_are_additive_on_a_database_from_before_day_20(tmp_path: Path) -> None:
    # A day-19 database: today's schema less the two columns, with a point in it.
    path = tmp_path / "old.sqlite3"
    first = Database(path)
    first.initialize("owner")
    with first.connect() as c:
        c.execute("ALTER TABLE user_playback DROP COLUMN saved_by")
        c.execute("ALTER TABLE user_playback DROP COLUMN saved_from")
        c.execute("INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                  "VALUES(0, 'Old (2020).mkv', 'Old', 'video', 'video/x-matroska', 1, 1, 1)")
        c.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                  "VALUES('owner', 1, 600, 5400, 1000)")
    first.close()
    db = Database(path)
    db.initialize("owner")
    with db.connect() as c:
        cols = {r["name"] for r in c.execute("PRAGMA table_info(user_playback)")}
        row = c.execute("SELECT position, saved_by, saved_from FROM user_playback").fetchone()
    assert {"saved_by", "saved_from", "provisional"} <= cols
    assert (row["position"], row["saved_by"], row["saved_from"]) == (600, None, None), "the old point is kept"
