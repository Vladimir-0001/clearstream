"""Who may change a download, and what members see of others' (audit 2026-11-17).

Any member could pause, resume or delete any download, files included, read every account's download history
with its magnets, and read the administrator's source report. The API schema and explorers were public.
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from tests.conftest import FakeQbit, login
from tests.test_accounts import create, member

MINE = "c" * 40  # added by the member
THEIRS = "d" * 40  # added by the administrator
LEGACY = "e" * 40  # added before accounts were recorded


def magnet(info_hash: str) -> str:
    return f"magnet:?xt=urn:btih:{info_hash}&dn=Film"


def put(fake_qbit: FakeQbit, info_hash: str, progress: float = 0.5) -> None:
    fake_qbit.torrents[info_hash] = {
        "hash": info_hash, "name": f"Film {info_hash[0]}", "state": "uploading" if progress >= 1 else "downloading",
        "progress": progress, "size": 1000, "added_on": 1, "content_path": f"/downloads/Film {info_hash[0]}",
    }


@pytest.fixture
def rowan(authed: TestClient, fake_qbit: FakeQbit) -> TestClient:
    create(authed)
    rowan = member(authed)
    assert rowan.post("/api/torrents/magnet", json={"magnet": magnet(MINE), "attest_rights": True}).status_code == 201
    assert authed.post("/api/torrents/magnet", json={"magnet": magnet(THEIRS), "attest_rights": True}).status_code == 201
    for digest in (MINE, THEIRS, LEGACY):
        put(fake_qbit, digest)
    return rowan


@pytest.mark.parametrize("digest", [THEIRS, LEGACY])
def test_a_member_cannot_pause_or_remove_someone_elses_download(rowan: TestClient, fake_qbit: FakeQbit,
                                                                digest: str) -> None:
    before = list(fake_qbit.calls)
    for resp in (rowan.post(f"/api/torrents/{digest}/pause"),
                 rowan.delete(f"/api/torrents/{digest}"),
                 rowan.delete(f"/api/torrents/{digest}?delete_files=true")):
        assert resp.status_code == 403, resp.text
        assert "added this download" in resp.json()["detail"]
    put(fake_qbit, digest, progress=1)
    assert rowan.post(f"/api/torrents/{digest}/resume").status_code == 404  # re-sharing a finished one (round 5)
    assert not {"/api/v2/torrents/stop", "/api/v2/torrents/start", "/api/v2/torrents/delete"} & set(
        fake_qbit.calls[len(before):])
    assert digest in fake_qbit.torrents


def test_play_may_resume_someone_elses_unfinished_download(rowan: TestClient, fake_qbit: FakeQbit) -> None:
    """Play resumes a paused download before the player opens, so no earlier join or save is required. It sends the
    opaque id a member's answer gives for someone else's download; by raw hash only a member who added or joined it
    may (day 4, docs/SECURITY.md)."""
    from app.routers.torrents import opaque_id

    fake_qbit.torrents[THEIRS]["state"] = "stoppedDL"
    assert rowan.post(f"/api/torrents/{THEIRS}/resume").status_code == 404
    assert rowan.post(f"/api/torrents/{opaque_id(THEIRS)}/resume").status_code == 204
    assert fake_qbit.torrents[THEIRS]["state"] == "downloading"


def test_joining_a_download_does_not_make_it_yours(authed: TestClient, rowan: TestClient) -> None:
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(?, 'joined', 'x', ?, 'Film', 'rowan')", (time.time(), THEIRS))
    assert rowan.post(f"/api/torrents/{THEIRS}/pause").status_code == 403


def test_the_member_who_added_it_may_pause_resume_and_remove_it(rowan: TestClient, fake_qbit: FakeQbit) -> None:
    assert rowan.post(f"/api/torrents/{MINE}/pause").status_code == 204
    assert fake_qbit.torrents[MINE]["state"] == "stoppedDL"
    assert rowan.post(f"/api/torrents/{MINE}/resume").status_code == 204
    assert fake_qbit.torrents[MINE]["state"] == "downloading"
    assert rowan.delete(f"/api/torrents/{MINE}?delete_files=true").status_code == 204  # unfinished: partial data
    assert MINE not in fake_qbit.torrents


def test_only_the_administrator_deletes_a_finished_downloads_files(authed: TestClient, rowan: TestClient,
                                                                   fake_qbit: FakeQbit) -> None:
    put(fake_qbit, MINE, progress=1)
    resp = rowan.delete(f"/api/torrents/{MINE}?delete_files=true")
    assert resp.status_code == 403 and "administrator" in resp.json()["detail"]
    assert MINE in fake_qbit.torrents
    assert rowan.delete(f"/api/torrents/{MINE}").status_code == 204  # removing it and keeping the files is fine
    put(fake_qbit, MINE, progress=1)
    assert authed.delete(f"/api/torrents/{MINE}?delete_files=true").status_code == 204
    assert MINE not in fake_qbit.torrents


def test_the_administrator_may_change_anyones_download(authed: TestClient, rowan: TestClient,
                                                       fake_qbit: FakeQbit) -> None:
    for digest in (MINE, LEGACY):
        assert authed.post(f"/api/torrents/{digest}/pause").status_code == 204
        assert authed.post(f"/api/torrents/{digest}/resume").status_code == 204
        assert authed.delete(f"/api/torrents/{digest}?delete_files=true").status_code == 204
        assert digest not in fake_qbit.torrents


def test_the_list_says_which_rows_the_viewer_may_change(authed: TestClient, rowan: TestClient,
                                                        fake_qbit: FakeQbit) -> None:
    def manageable(client: TestClient) -> dict[str, bool]:
        return {t["hash"]: t["can_manage"] for t in client.get("/api/torrents").json()["torrents"]}

    # Others' downloads in progress aren't the member's to see at all (round-2 audit); finished ones are.
    assert manageable(rowan) == {MINE: True}
    put(fake_qbit, THEIRS, progress=1)
    authed.app.state.cs.qbit._read_cache.clear()  # type: ignore[attr-defined]  # its one-second read cache
    rows = manageable(rowan)
    assert rows.pop(MINE) is True and list(rows.values()) == [False] and THEIRS not in rows
    assert manageable(authed) == {MINE: True, THEIRS: True, LEGACY: True}


def test_members_see_no_hash_owner_or_path_of_others_downloads(authed: TestClient, rowan: TestClient,
                                                               fake_qbit: FakeQbit) -> None:
    """Round-2 security audit: members read every download's info hash, adder and save path."""
    put(fake_qbit, THEIRS, progress=1)
    put(fake_qbit, LEGACY, progress=1)
    rows = rowan.get("/api/torrents").json()["torrents"]
    mine = next(t for t in rows if t["hash"] == MINE)
    others = [t for t in rows if t is not mine]
    assert mine["added_by"] == "you" and mine["can_manage"] is True
    assert len(others) == 2
    for t in others:
        assert t["hash"] not in (THEIRS, LEGACY) and len(t["hash"]) == 24  # an opaque, stable row key
        assert t["added_by"] is None and t["save_path"] is None and t["can_manage"] is False
    assert all(t["save_path"] is None for t in rows)
    assert {t["hash"] for t in rowan.get("/api/torrents").json()["torrents"]} == {t["hash"] for t in rows}
    admin_rows = {t["hash"]: t for t in authed.get("/api/torrents").json()["torrents"]}
    assert admin_rows[THEIRS]["added_by"] == "admin" and admin_rows[MINE]["added_by"] == "rowan"
    assert admin_rows[LEGACY]["added_by"] is None


def test_someone_elses_ready_ahead_opening_stays_theirs(authed: TestClient, rowan: TestClient,
                                                        fake_qbit: FakeQbit) -> None:
    db = authed.app.state.cs.db  # type: ignore[attr-defined]
    with db.connect() as conn:
        conn.execute("INSERT INTO ready_ahead(username, kind, title_id, state, info_hash, created_at) "
                     "VALUES('admin', 'movie', 'tt1', 'primed', ?, ?)", (THEIRS, time.time()))
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(?, 'joined', 'x', ?, 'Film', 'rowan')", (time.time(), THEIRS))
    fake_qbit.torrents[THEIRS]["state"] = "stoppedDL"
    assert rowan.post(f"/api/torrents/{THEIRS}/resume").status_code == 204
    with db.connect() as conn:
        assert conn.execute("SELECT state FROM ready_ahead WHERE info_hash=?", (THEIRS,)).fetchone()[0] == "primed"
    assert authed.post(f"/api/torrents/{THEIRS}/resume").status_code == 204  # the owner's Play claims it
    with db.connect() as conn:
        assert conn.execute("SELECT 1 FROM ready_ahead WHERE info_hash=?", (THEIRS,)).fetchone() is None


def test_members_see_only_their_own_history_without_magnets(authed: TestClient, rowan: TestClient) -> None:
    mine = rowan.get("/api/torrents/submissions").json()
    assert [(s["username"], s["name"], s["source"], s["info_hash"]) for s in mine] == [("rowan", "Film", None, None)]
    everyone = authed.get("/api/torrents/submissions").json()
    assert {s["username"] for s in everyone} == {"admin", "rowan"}
    assert {s["source"] for s in everyone} == {magnet(MINE), magnet(THEIRS)}


def test_the_source_report_is_for_the_administrator(authed: TestClient, rowan: TestClient) -> None:
    assert rowan.get("/api/sources/status").status_code == 403
    assert authed.get("/api/sources/status").status_code == 200
    assert rowan.get("/api/providers").status_code == 200  # search's source list stays open to members


@pytest.mark.parametrize("path", ["/openapi.json", "/docs", "/redoc", "/docs/oauth2-redirect"])
def test_no_api_schema_or_explorer(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404
    login(client)
    assert client.get(path).status_code == 404
