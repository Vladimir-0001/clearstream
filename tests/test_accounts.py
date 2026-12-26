"""Per-account watchlists and progress, download attribution, and administrator account controls."""

from __future__ import annotations

import sqlite3
import time

from fastapi.testclient import TestClient

from app.db import Database
from tests.conftest import FakeQbit, login
from tests.helpers import screen

MEMBER_PASSWORD = "member-password-123"
HASH = "b" * 40
MAGNET = f"magnet:?xt=urn:btih:{HASH}&dn=Sita.Sings.the.Blues"


def member(client: TestClient, username: str = "rowan", password: str = MEMBER_PASSWORD) -> TestClient:
    other = screen(client)   # day 22: never restarts or shuts down the app (tests/helpers.py "Screen")
    resp = other.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    other.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    return other


def create(authed: TestClient, username: str = "rowan") -> None:
    resp = authed.post("/api/admin/accounts", json={"username": username, "password": MEMBER_PASSWORD})
    assert resp.status_code == 201, resp.text


def test_admin_creates_member_and_members_cannot_administer(authed: TestClient) -> None:
    assert authed.get("/api/auth/session").json()["admin"] is True
    create(authed)
    assert authed.post("/api/admin/accounts", json={"username": "rowan", "password": MEMBER_PASSWORD}).status_code == 422
    assert authed.post("/api/admin/accounts", json={"username": "admin", "password": MEMBER_PASSWORD}).status_code == 422
    assert authed.post("/api/admin/accounts", json={"username": "x", "password": "short"}).status_code == 422
    rowan = member(authed)
    # Day 31: the fields this test is about, not the whole answer (a new field is no failure here).
    session, want = rowan.get("/api/auth/session").json(), {
        "authenticated": True, "setup_required": False, "username": "rowan", "admin": False,
        "language": "en", "languages": ["en", "es", "fr", "de", "it", "pt", "nl", "sv", "da", "no", "fi", "pl", "ru",
                                        "tr", "ar", "he", "hi", "ja", "ko", "zh"],
        "subtitle_look": None,  # day 30: never chosen, the player's own look
        "avatar": None,  # day 30 P0: never picked, the picture from the name
        "firstrun": False}  # day 31: the first-run guide is the administrator's (docs/SETUP.md)
    assert {k: session.get(k) for k in want} == want
    assert rowan.get("/api/admin/accounts").status_code == 403
    assert rowan.get("/api/admin/activity").status_code == 403
    assert rowan.post("/api/admin/accounts", json={"username": "x", "password": MEMBER_PASSWORD}).status_code == 403
    names = [a["username"] for a in authed.get("/api/admin/accounts").json()["accounts"]]
    assert names == ["admin", "rowan"]
    assert authed.patch("/api/admin/accounts/admin", json={"disabled": True}).status_code == 422
    assert authed.delete("/api/admin/accounts/admin").status_code == 422


def test_watchlist_and_progress_are_per_account(authed: TestClient, upstream) -> None:
    from tests.test_entertainment import MOVIES, seed

    seed(upstream)
    create(authed)
    rowan = member(authed)
    assert authed.put(f"/api/entertainment/watchlist/movie/{MOVIES[0]}").status_code == 204
    assert rowan.get("/api/entertainment/watchlist").json() == []
    assert rowan.put(f"/api/entertainment/watchlist/movie/{MOVIES[1]}").status_code == 204
    assert [t["id"] for t in authed.get("/api/entertainment/watchlist").json()] == [MOVIES[0]]
    assert rowan.delete(f"/api/entertainment/watchlist/movie/{MOVIES[0]}").status_code == 204
    assert len(authed.get("/api/entertainment/watchlist").json()) == 1  # removing your copy leaves theirs

    authed.app.state.cs.indexer.scan()
    mid = authed.get("/api/media?kind=video").json()["items"][0]["id"]
    assert authed.put(f"/api/playback/{mid}", json={"position": 600, "duration": 3600}).status_code == 204
    assert rowan.get(f"/api/playback/{mid}").json()["position"] == 0
    assert rowan.get("/api/playback").json() == []
    assert len(authed.get("/api/playback").json()) == 1


def test_remove_from_continue_watching_keeps_resume_point(authed: TestClient) -> None:
    authed.app.state.cs.indexer.scan()
    mid = authed.get("/api/media?kind=video").json()["items"][0]["id"]
    path = f"/api/playback/{mid}"
    assert authed.put(path, json={"position": 600, "duration": 3600}).status_code == 204
    assert authed.delete(path).status_code == 204
    assert authed.get("/api/playback").json() == []
    assert authed.get(path).json()["position"] == 600  # the player still resumes
    library = authed.get("/api/library").json()
    assert all(item["resume"] is None for item in library["items"])
    # Saving the same spot (closing the player) doesn't bring it back; watching on does.
    assert authed.put(path, json={"position": 610, "duration": 3600}).status_code == 204
    assert authed.get("/api/playback").json() == []
    assert authed.put(path, json={"position": 900, "duration": 3600}).status_code == 204
    assert authed.get("/api/playback").json()[0]["position"] == 900
    authed.headers.pop("X-CSRF-Token")
    assert authed.delete(path).status_code == 403


def test_downloads_are_attributed_in_library_downloads_and_activity(authed: TestClient, fake_qbit: FakeQbit) -> None:
    create(authed)
    rowan = member(authed)
    resp = rowan.post("/api/torrents/magnet", json={"magnet": MAGNET, "attest_rights": True})
    assert resp.status_code == 201
    fake_qbit.torrents[HASH] = {
        "hash": HASH, "name": "Sita Sings the Blues", "state": "uploading", "progress": 1.0, "size": 10240,
        "content_path": "/downloads/Films/Sita Sings the Blues", "added_on": 1,
    }
    assert authed.get("/api/torrents").json()["torrents"][0]["added_by"] == "rowan"
    assert authed.get("/api/torrents/submissions").json()[0]["username"] == "rowan"

    authed.app.state.cs.indexer.scan()
    library = authed.get("/api/library").json()
    sita = next(i for i in library["items"] if "Sita" in i["name"])
    assert sita["added_by"] == ["rowan"] and sita["files"][0]["added_by"] == "rowan"
    assert library["stats"]["contributors"] == ["rowan"]
    only = authed.get("/api/library?added_by=rowan").json()["items"]
    assert [i["key"] for i in only] == [sita["key"]]
    assert authed.get("/api/library?added_by=admin").json()["items"] == []
    assert rowan.get("/api/library").json()["total"] == library["total"]  # one shared library

    accounts = {a["username"]: a for a in authed.get("/api/admin/accounts").json()["accounts"]}
    assert accounts["rowan"]["downloads"] == {"count": 1, "active": 1, "size": 10240}
    assert accounts["rowan"]["sessions"] == 1 and accounts["rowan"]["logins"] == 1
    detail = authed.get("/api/admin/accounts/rowan").json()
    assert detail["downloads"][0]["hash"] == HASH and detail["downloads"][0]["in_client"] is True

    assert authed.delete(f"/api/torrents/{HASH}").status_code == 204
    events = authed.get("/api/admin/activity").json()
    assert [(e["action"], e["username"]) for e in events[:2]] == [("remove-download", "admin"),
                                                                   ("add-download", "rowan")]
    assert events[0]["target"] == "Sita Sings the Blues"
    # Removed from the client, the files are still traced to who added them by name.
    authed.app.state.cs.indexer.scan()
    sita = next(i for i in authed.get("/api/library").json()["items"] if "Sita" in i["name"])
    assert sita["added_by"] == ["rowan"]


def test_disable_reset_sign_out_and_delete(authed: TestClient) -> None:
    create(authed)
    rowan = member(authed)
    assert authed.patch("/api/admin/accounts/rowan", json={"disabled": True}).status_code == 204
    assert rowan.get("/api/entertainment/watchlist").status_code == 401
    assert TestClient(authed.app).post(
        "/api/auth/login", json={"username": "rowan", "password": MEMBER_PASSWORD}).status_code == 401
    assert authed.patch("/api/admin/accounts/rowan", json={"disabled": False}).status_code == 204
    rowan = member(authed)

    new_password = "a-new-member-password"
    assert authed.patch("/api/admin/accounts/rowan", json={"password": new_password}).status_code == 204
    assert rowan.get("/api/entertainment/watchlist").status_code == 401
    rowan = member(authed, password=new_password)
    assert authed.post("/api/admin/accounts/rowan/sign-out").status_code == 204
    assert rowan.get("/api/entertainment/watchlist").status_code == 401

    rowan = member(authed, password=new_password)
    assert rowan.post("/api/torrents/magnet", json={"magnet": MAGNET, "attest_rights": True}).status_code == 201
    assert authed.delete("/api/admin/accounts/rowan").status_code == 204
    assert rowan.get("/api/entertainment/watchlist").status_code == 401
    assert authed.delete("/api/admin/accounts/rowan").status_code == 404
    assert authed.patch("/api/admin/accounts/nobody", json={"disabled": True}).status_code == 404
    # The record of what they downloaded survives the account, retired so a new account of that name doesn't inherit
    # it.
    assert authed.get("/api/torrents/submissions").json()[0]["username"] == "removed:rowan"
    actions = [e["action"] for e in authed.get("/api/admin/activity").json()]
    assert actions[:2] == ["delete-account", "add-download"]
    assert {"disable-account", "enable-account", "reset-password", "sign-out-account", "create-account"} <= set(actions)


def test_sessions_of_deleted_accounts_are_rejected(authed: TestClient) -> None:
    auth = authed.app.state.cs.auth
    token, _ = auth.create_session("ghost")  # e.g. a leftover session for an account that no longer exists
    assert auth.get_session(token) is None
    assert auth.get_session(authed.cookies.get("cs_session")) is not None


def test_legacy_shared_data_moves_to_the_administrator(tmp_path) -> None:
    path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.executescript(
            "CREATE TABLE users (username TEXT PRIMARY KEY, password_hash TEXT NOT NULL);"
            "CREATE TABLE submissions (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at REAL NOT NULL, "
            "kind TEXT NOT NULL, source TEXT NOT NULL, info_hash TEXT, name TEXT, provider TEXT, license TEXT, "
            "request_id TEXT);"
            "CREATE TABLE watchlist (title_id TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL, "
            "added_at REAL NOT NULL, PRIMARY KEY(title_id, kind));"
            "INSERT INTO users VALUES ('rowan', 'x');"
            "INSERT INTO submissions(created_at, kind, source) VALUES (1, 'magnet', 'm');"
        )
        conn.execute("INSERT INTO watchlist VALUES ('tt0000001', 'movie', '{}', ?)", (time.time(),))
    db = Database(path)
    db.initialize(owner="boss")
    db.initialize(owner="boss")  # idempotent
    with db.connect() as conn:
        assert [tuple(r) for r in conn.execute("SELECT username, title_id FROM user_watchlist")] == [
            ("boss", "tt0000001")]
        assert conn.execute("SELECT disabled FROM users").fetchone()[0] == 0
        assert conn.execute("SELECT username FROM submissions").fetchone()[0] is None


def test_member_login_works_after_admin_login(client: TestClient) -> None:
    login(client)
    create(client)
    assert member(client).get("/api/auth/session").json()["username"] == "rowan"


def test_resume_observation_time_rejects_late_old_writes(authed: TestClient) -> None:
    authed.app.state.cs.indexer.scan()
    mid = authed.get("/api/media?kind=video").json()["items"][0]["id"]
    path = f"/api/playback/{mid}"
    empty = authed.get(path).json()
    assert empty["updated_at"] == 0
    stamp = empty["server_time"]
    assert authed.put(path, json={"position": 700, "duration": 3600, "observed_at": stamp}).status_code == 204
    assert authed.put(path, json={"position": 500, "duration": 3600, "observed_at": stamp - 1}).status_code == 204
    latest = authed.get(path).json()
    assert latest["position"] == 700
    assert latest["updated_at"] == stamp
    # Seeking backwards is legitimate when the observation itself is newer.
    assert authed.put(path, json={"position": 30, "duration": 3600}).status_code == 204
    assert authed.get(path).json()["position"] == 30
    for bad in (-1, "Infinity", "NaN"):
        assert authed.put(path, json={"position": 1, "duration": 3600, "observed_at": bad}).status_code == 422


def test_library_scan_is_for_the_administrator(authed: TestClient) -> None:
    create(authed)
    assert member(authed).post("/api/media/reindex").status_code == 403
    assert authed.post("/api/media/reindex").status_code == 202


def test_activity_pages_and_reads_like_titles(authed: TestClient) -> None:
    from app.attribution import record

    create(authed)
    rowan = member(authed)
    assert rowan.post("/api/torrents/magnet", json={"magnet": MAGNET, "attest_rights": True}).status_code == 201
    db = authed.app.state.cs.db
    with db.connect() as conn:
        conn.execute("UPDATE submissions SET name = 'Sita.Sings.the.Blues.2008.1080p.BluRay.x264-GRP'")
    record(db, "rowan", "ready-ahead-removed", HASH, HASH)
    record(db, "rowan", "follow-stalled-removed", "c" * 40, "c" * 40)
    record(db, "admin", "remove-source", "catalog_abc123")
    events = authed.get("/api/admin/activity").json()
    titles = {e["action"]: e["title"] for e in events}
    assert titles["add-download"] == "Sita Sings the Blues (2008)"
    assert titles["ready-ahead-removed"] == "Sita Sings the Blues (2008)"  # the hash resolves to its download
    assert titles["follow-stalled-removed"] == ""  # never a raw hash
    assert titles["remove-source"] == ""
    first = authed.get("/api/admin/activity?limit=2").json()
    rest = authed.get("/api/admin/activity?limit=2&offset=2").json()
    assert [e["created_at"] for e in first + rest] == [e["created_at"] for e in events[:4]]


def test_readable_release_names() -> None:
    from app.routers.admin import readable_release

    assert readable_release("Larkspur.S01E02.720p.WEB-DL.mkv") == "Larkspur · S1 E2"  # the same words as Downloads
    assert readable_release("The.Wire.S03.1080p.BluRay") == "The Wire · Season 3"
    assert readable_release("Glass.Meridian.2049.2017.2160p.UHD") == "Glass Meridian 2049 (2017)"
    assert readable_release("1917.2019.1080p") == "1917 (2019)"
    assert readable_release("[Group] Some Film (1999) [1080p]") == "Some Film (1999)"
    assert readable_release("Sita Sings the Blues") == "Sita Sings the Blues"


def test_sign_out_everywhere_else_keeps_this_session(authed: TestClient) -> None:
    create(authed)
    phone, laptop = member(authed), member(authed)
    resp = phone.post("/api/auth/devices/sign-out-others")
    assert resp.status_code == 200 and resp.json() == {"signed_out": 1}
    assert phone.get("/api/auth/devices").status_code == 200
    assert laptop.get("/api/auth/devices").status_code == 401
    assert authed.get("/api/auth/devices").status_code == 200  # another account is untouched
    phone.headers.pop("X-CSRF-Token")
    assert phone.post("/api/auth/devices/sign-out-others").status_code == 403
