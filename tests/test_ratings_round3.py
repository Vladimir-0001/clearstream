"""Day 36 review, round 3 (docs/PARENTAL.md "The lock", docs/SECURITY.md "Day 36"): the lock is the device's, recorded
as soon as anyone is on it and when a level is set later; the PIN's pause ends when the administrator saves the PIN; a
child's Library stays fast on a big library; the Smart Auto-get sheet and the add history follow the level; a PIN from
round 1 is no PIN.

``app.ratings`` is not imported at the top, so on the round-2 tree each test fails on what a child can do or see.
"""

from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.entertainment import MOVIES, SERIES, Title
from app.releases import normalize
from tests.test_accounts import create, member
from tests.test_d32_remembered_accounts import household, login, sign_in
from tests.test_entertainment import metadata, seed
from tests.test_ratings_lock import PIN, locked_household, tile
from tests.test_ratings_routes import _rate

KIDS_FILM, ADULT_FILM = MOVIES[0], MOVIES[2]
KIDS_SHOW, ADULT_SHOW = SERIES[0], SERIES[1]


def state_of(client: TestClient) -> Any:
    return client.app.state.cs  # type: ignore[attr-defined]


def lock_of(client: TestClient, username: str) -> str | None:
    with state_of(client).db.connect() as conn:
        row = conn.execute("SELECT ratings_lock FROM sessions WHERE username = ? AND kind != 'device' "
                           "ORDER BY created_at DESC", (username,)).fetchone()
    return row[0] if row else None


# --- 1. the lock is the device's ------------------------------------------------------------------------------
def test_a_grown_up_signing_in_after_the_child_signed_out_is_locked_too(authed: TestClient) -> None:
    """The review's repro: member M remembered, the kid active; the kid signs out (member M asks); member D signs in
    with his password, and a grown-up opens member M with the PIN. Member D's tile must still ask, and once member M
    signs out, the child on the sign-in page can't tap into member D."""
    device = locked_household(authed)
    login(authed)
    create(authed, "dad")
    assert device.post("/api/auth/logout").status_code == 204
    assert tile(device, "mum")["asks"] is True
    sign_in(device, "dad")
    answer = device.post("/api/auth/switch", json={"username": "mum", "password": PIN})
    assert answer.status_code == 200, answer.text
    device.headers["X-CSRF-Token"] = answer.json()["csrf_token"]
    assert tile(device, "dad")["asks"] is True, "r2: dad's session never learned of the child: asks false"
    assert device.post("/api/auth/switch", json={"username": "dad"}).status_code == 403
    assert device.post("/api/auth/logout").status_code == 204  # member M signs out; member D stays remembered
    assert tile(device, "dad")["asks"] is True
    assert device.post("/api/auth/switch", json={"username": "dad"}).status_code == 403
    assert device.post("/api/auth/switch", json={"username": "dad", "password": PIN}).status_code == 200


def test_the_pin_opens_one_switch_not_the_grown_up_for_good(authed: TestClient) -> None:
    """Round 4, the review's repro: the kid active and member M remembered; the kid signs out (member M asks); a
    grown-up opens member M with the PIN, then taps "Someone else…" to hand the tablet back. Member M's tile must ask
    again."""
    device = locked_household(authed)
    assert device.post("/api/auth/logout").status_code == 204
    assert tile(device, "mum")["asks"] is True
    answer = device.post("/api/auth/switch", json={"username": "mum", "password": PIN})
    assert answer.status_code == 200, answer.text
    device.headers["X-CSRF-Token"] = answer.json()["csrf_token"]
    assert device.post("/api/auth/add").status_code == 200
    assert tile(device, "mum")["asks"] is True, "r3: the PIN cleared mum's mark: asks false"
    assert device.post("/api/auth/switch", json={"username": "mum"}).status_code == 403


# --- 2. recorded early ------------------------------------------------------------------------------------------
def test_a_sign_in_beside_a_child_is_marked_at_once(authed: TestClient) -> None:
    device = household(authed, "kid", "mum")
    authed.patch("/api/admin/accounts/kid", json={"ratings": "kids"})
    sign_in(device, "kid")
    sign_in(device, "mum")  # "Someone else…": member M's new session, beside the kid's
    assert lock_of(authed, "mum") == "kid", "r2: the new session was marked only at a later listing"


def test_a_level_set_after_the_child_signed_out_locks_that_device(authed: TestClient) -> None:
    device = household(authed, "kid", "mum")
    assert authed.put("/api/admin/ratings-pin", json={"pin": PIN}).status_code == 204
    sign_in(device, "mum")
    sign_in(device, "kid")
    assert tile(device, "mum")["asks"] is False  # no level yet
    assert device.post("/api/auth/logout").status_code == 204
    assert authed.patch("/api/admin/accounts/kid", json={"ratings": "kids"}).status_code == 204
    assert tile(device, "mum")["asks"] is True, "r2: a level set after the child left locked nothing"
    assert device.post("/api/auth/switch", json={"username": "mum"}).status_code == 403


def test_a_busy_database_saves_neither_the_level_nor_half_the_lock(authed: TestClient,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """Round 4 review: the level set after the child signed out reaches mum's device only through the marking; a busy
    database there answered 204 with the level saved and mum's tile open. Now: a 4xx in family words, nothing saved."""
    import sqlite3

    from app import ratings

    device = household(authed, "kid", "mum")
    assert authed.put("/api/admin/ratings-pin", json={"pin": PIN}).status_code == 204
    sign_in(device, "mum")
    sign_in(device, "kid")
    assert device.post("/api/auth/logout").status_code == 204

    def busy(*args: Any, **kwargs: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(ratings, "lock_seen", busy)
        answer = authed.patch("/api/admin/accounts/kid", json={"ratings": "kids"})
    assert 400 <= answer.status_code < 500, f"r4: {answer.status_code}: the level saved, mum's tile left open"
    assert answer.json()["detail"] == "Couldn’t save that just now. Try again."
    assert ratings.level_of(state_of(authed), "kid") == "all"
    with state_of(authed).db.connect() as conn:
        assert conn.execute("SELECT level FROM user_ratings WHERE username = 'kid'").fetchone() is None
    assert tile(device, "mum")["asks"] is False  # nothing changed: no level, so nothing to lock
    assert authed.patch("/api/admin/accounts/kid", json={"ratings": "kids"}).status_code == 204  # tried again
    assert tile(device, "mum")["asks"] is True


def test_a_level_set_does_not_lock_a_device_the_child_was_never_on(authed: TestClient) -> None:
    other = household(authed, "kid", "mum")
    sign_in(other, "mum")
    kid_phone = member(authed, "kid")
    assert kid_phone.get("/api/auth/session").json()["username"] == "kid"
    assert authed.patch("/api/admin/accounts/kid", json={"ratings": "kids"}).status_code == 204
    assert lock_of(authed, "mum") is None


# --- 3. the PIN's pause -------------------------------------------------------------------------------------------
def test_saving_the_pin_again_ends_the_pause_from_wrong_pins(authed: TestClient,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    device = locked_household(authed)
    guard = state_of(authed).login_guard
    monkeypatch.setattr(guard, "per_client", 2)
    for wrong in ("999999", "888888"):
        assert device.post("/api/auth/switch", json={"username": "mum", "password": wrong}).status_code == 401
    assert device.post("/api/auth/switch", json={"username": "mum", "password": PIN}).status_code == 429
    assert authed.put("/api/admin/ratings-pin", json={"pin": PIN}).status_code == 204
    answer = device.post("/api/auth/switch", json={"username": "mum", "password": PIN})
    assert answer.status_code == 200, "r2: the pause stood until the window drained"


# --- 4. a child's Library on a big library ------------------------------------------------------------------------
def test_a_childs_library_of_6000_files_answers_warm_in_under_a_second(authed: TestClient,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """The real path: each file named by ``display.describe`` from the catalog cache, no mock (a counter wraps the
    real describe). Warm, no file is described again: on a real library a describe can wait on the catalog."""
    from app import display

    real, calls = display.describe, [0]

    async def counted(*args: Any, **kwargs: Any) -> Any:
        calls[0] += 1
        return await real(*args, **kwargs)

    monkeypatch.setattr(display, "describe", counted)
    state = state_of(authed)
    for identity, name in ((KIDS_FILM, "Kite Day"), (ADULT_FILM, "Night Ledger")):  # as a catalog browse stores them
        state.entertainment._write_cache(f"/meta/movie/{identity}.json", metadata(identity, name))
    _rate(state, KIDS_FILM, "G")
    _rate(state, ADULT_FILM, "R")
    now = time.time()
    with state.db.connect() as conn:
        conn.executemany(
            "INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
            "VALUES(0, ?, ?, 'video', 'video/x-matroska', 1000, ?, ?)",
            [(f"Films/{i:04d}/{name} (2024).mkv", f"{name} (2024)", now - i, now)
             for i in range(6000) for name in (("Kite Day",) if i % 2 else ("Night Ledger",))])
    create(authed, "kid")
    authed.patch("/api/admin/accounts/kid", json={"ratings": "kids"})
    kid = member(authed, "kid")
    first = kid.get("/api/media", params={"page_size": 24})
    assert first.status_code == 200, first.text
    assert calls[0] == 5000  # cold: the newest 5,000 files matched once
    began = time.perf_counter()
    answer = kid.get("/api/media", params={"page_size": 24}).json()
    took_ms = round((time.perf_counter() - began) * 1000)
    assert calls[0] == 5000, f"r2: a warm page described {calls[0] - 5000} files again"
    assert answer["total"] == 2500  # the newest 5,000 checked; half of them the G film
    assert {i["title"] for i in answer["items"]} == {"Kite Day (2024)"}
    assert took_ms < 1_000, f"a warm child's Library took {took_ms} ms"


def test_a_files_match_ages_from_describes_own_stamp(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Round 4 review: a describe-cache hit (up to ten minutes old) was kept another ten from the copy, so a match could
    be trusted twenty minutes against PARENTAL.md's ten. The copy keeps describe's own stamp."""
    from app import display
    from app.routers import media

    monkeypatch.setattr(media, "_level_titles", {})
    state = state_of(authed)
    _rate(state, KIDS_FILM, "G")
    now = time.time()
    with state.db.connect() as conn:
        conn.execute("INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                     "VALUES(0, 'Films/Kite Day (2024).mkv', 'Kite Day (2024)', 'video', 'video/x-matroska', 1000, ?, ?)",
                     (now, now))
        row = conn.execute("SELECT id, rel_path FROM media WHERE rel_path = 'Films/Kite Day (2024).mkv'").fetchone()
    described = time.monotonic() - 500  # describe matched it 500 s ago
    monkeypatch.setitem(display._cache, (int(row["id"]), str(row["rel_path"])), (described, {"title_id": KIDS_FILM}))
    create(authed, "kid")
    authed.patch("/api/admin/accounts/kid", json={"ratings": "kids"})
    assert member(authed, "kid").get("/api/media").json()["total"] == 1
    (stamp, title_id), = [v for k, v in media._level_titles.items() if k[0] == int(row["id"])]
    assert title_id == KIDS_FILM
    assert round(stamp * 1000) == round(described * 1000), "r3: stamped when copied, so trusted up to twenty minutes in all"


# --- 5. two lists -------------------------------------------------------------------------------------------------
@pytest.fixture
def kid(authed: TestClient, upstream: Any) -> TestClient:
    seed(upstream)
    state = state_of(authed)
    _rate(state, KIDS_SHOW, "TV-Y7", "series")
    _rate(state, ADULT_SHOW, "TV-MA", "series")
    _rate(state, KIDS_FILM, "G")
    _rate(state, ADULT_FILM, "R")
    create(authed, "kid")
    authed.patch("/api/admin/accounts/kid", json={"ratings": "kids"})
    return member(authed, "kid")


def test_the_smart_auto_get_sheet_refuses_a_show_above_the_level(authed: TestClient, kid: TestClient) -> None:
    assert kid.get(f"/api/smart-get/{KIDS_SHOW}").status_code == 200
    answer = kid.get(f"/api/smart-get/{ADULT_SHOW}")
    assert answer.status_code == 403, "r2: the sheet named the show and its next episode"
    assert authed.get(f"/api/smart-get/{ADULT_SHOW}").status_code == 200


def test_the_add_history_follows_the_level(authed: TestClient, kid: TestClient,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import torrents

    catalog = {normalize("Kite Day"): [Title(id=KIDS_FILM, kind="movie", title="Kite Day", year="2008")],
               normalize("Night Ledger"): [Title(id=ADULT_FILM, kind="movie", title="Night Ledger", year="2008")]}
    monkeypatch.setattr(torrents, "catalog_names", lambda state, account=None: catalog)
    with state_of(authed).db.connect() as conn:
        for name in ("Kite.Day.2008.1080p.WEB-DL", "Night.Ledger.2008.1080p.WEB-DL", "Unknown.Thing.2008.720p"):
            conn.execute("INSERT INTO submissions(created_at, kind, source, name, username) VALUES(?,?,?,?,?)",
                         (time.time(), "magnet", "magnet:?xt=urn:btih:" + "b" * 40, name, "kid"))
    names = [s["name"] for s in kid.get("/api/torrents/submissions").json()]
    assert names == ["Kite.Day.2008.1080p.WEB-DL"], "r2: the history listed an R film's add"
    assert len(authed.get("/api/torrents/submissions").json()) == 3


# --- 6. a round-1 PIN -----------------------------------------------------------------------------------------------
def test_a_four_digit_pin_from_round_one_is_no_pin(authed: TestClient) -> None:
    from app.security import hash_password

    device = locked_household(authed)
    state_of(authed).db.set_setting("ratings_pin", hash_password("4321"))  # as round 1 stored it
    assert tile(device, "mum") == {**tile(device, "mum"), "asks": True, "pin": False}, "r2: the tile offered a PIN"
    assert device.post("/api/auth/switch", json={"username": "mum", "password": "4321"}).status_code in {401, 403}
