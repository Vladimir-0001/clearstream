"""Downloads, round-2 audit (2026-11-17): who "Added by" names, deleted accounts, one display name, stuck
downloads, the activity log's automatic entries and the cached Downloads view."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from tests.conftest import FakeQbit
from tests.test_accounts import create, member

HASH = "f" * 40


def magnet(info_hash: str = HASH) -> str:
    return f"magnet:?xt=urn:btih:{info_hash}&dn=The.General.1926"


def put(fake_qbit: FakeQbit, info_hash: str = HASH, **extra: object) -> None:
    fake_qbit.torrents[info_hash] = {
        "hash": info_hash, "name": "The.General.1926.1080p", "state": "downloading", "progress": 0.5, "size": 1000,
        "added_on": int(time.time()), "content_path": "/downloads/The.General.1926.1080p", **extra,
    }


def submit(db: object, username: str, kind: str = "magnet", info_hash: str = HASH, at: float | None = None) -> None:
    with db.connect() as conn:  # type: ignore[attr-defined]
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(?,?,?,?,?,?)", (at or time.time(), kind, "x", info_hash, "The.General.1926", username))


def rows(client: TestClient) -> dict[str, dict]:
    from app.routers.torrents import invalidate_downloads_view

    invalidate_downloads_view()
    return {t["hash"]: t for t in client.get("/api/torrents").json()["torrents"]}


def test_added_by_is_the_latest_add_not_the_first_or_a_join(authed: TestClient, fake_qbit: FakeQbit) -> None:
    """Admin's new download of The General showed "council-probe", the first account ever to add that file."""
    db = authed.app.state.cs.db  # type: ignore[attr-defined]
    create(authed)
    submit(db, "rowan", at=time.time() - 100)
    submit(db, "admin", at=time.time() - 50)
    submit(db, "rowan", kind="joined", at=time.time() - 10)  # Play joining it is not adding it
    put(fake_qbit)
    assert rows(authed)[HASH]["added_by"] == "admin"


def test_a_deleted_account_reads_removed_and_a_recreated_name_inherits_nothing(
        authed: TestClient, fake_qbit: FakeQbit) -> None:
    create(authed)
    rowan = member(authed)
    assert rowan.post("/api/torrents/magnet", json={"magnet": magnet(), "attest_rights": True}).status_code == 201
    put(fake_qbit)
    assert rows(authed)[HASH]["added_by"] == "rowan"
    assert authed.delete("/api/admin/accounts/rowan").status_code == 204
    assert rows(authed)[HASH]["added_by"] == "Removed account"
    create(authed)  # a new member who happens to pick the same name
    again = member(authed)
    assert again.post(f"/api/torrents/{HASH}/pause").status_code == 403
    assert HASH not in rows(again)  # someone else's unfinished download: not shown to members


def test_names_deleted_before_the_fix_are_retired_when_the_name_is_created_again(
        authed: TestClient, fake_qbit: FakeQbit) -> None:
    db = authed.app.state.cs.db  # type: ignore[attr-defined]
    submit(db, "council-probe")
    with db.connect() as conn:  # deleted by an older build: the bare name stayed on its downloads
        conn.execute("INSERT INTO audit(created_at, username, action, target) "
                     "VALUES(?, 'admin', 'delete-account', 'council-probe')", (time.time(),))
    put(fake_qbit)
    assert rows(authed)[HASH]["added_by"] == "Removed account"
    assert authed.post("/api/admin/accounts", json={"username": "council-probe", "password": "a-long-password-1"}
                       ).status_code == 201
    from app.routers.torrents import latest_adds

    assert latest_adds(authed.app.state.cs)[HASH]["username"] == "removed:council-probe"  # type: ignore[attr-defined]
    assert rows(authed)[HASH]["added_by"] == "Removed account"


@pytest.mark.parametrize(("name", "shown"), [
    ("Larkspur 2018 S01-S04 1080p WEB", "Larkspur · Seasons 1–4"),
    ("Larkspur.S01.720p.WEB", "Larkspur · Season 1"),
    ("Larkspur.S01E02.720p.WEB-DL.mkv", "Larkspur · S1 E2"),  # round 13: one person-facing form (was "S1 · E2")
    ("Larkspur.1x02.720p.WEB-DL.mkv", "Larkspur · S1 E2"),  # round 13: a "1x02" name reads the same
    ("Dr.Strangelove.1964.1080p.BluRay", "Dr. Strangelove (1964)"),
    ("Dr. Strangelove 1964 1080p", "Dr. Strangelove (1964)"),
    ("www.UIndex.org    -    Nosferatu 1922 1080p BluRay x264", "Nosferatu (1922)"),
    ("The General [Silent Classic] (1927)", "The General (1927)"),
])
def test_one_display_title_everywhere(name: str, shown: str) -> None:
    from app.display import display_title
    from app.routers.admin import readable_release

    assert display_title(name) == shown
    assert readable_release(name) == shown  # the activity log and Account details use the same words


def test_a_download_without_file_details_for_three_minutes_is_stuck(authed: TestClient, fake_qbit: FakeQbit) -> None:
    put(fake_qbit, state="metaDL", progress=0, size=0, added_on=int(time.time()) - 200)
    put(fake_qbit, "1" * 40, state="metaDL", progress=0, size=0, added_on=int(time.time()) - 30)
    put(fake_qbit, "2" * 40, state="stalledDL", progress=0, size=10, downloaded=0, added_on=int(time.time()) - 600)
    put(fake_qbit, "3" * 40, state="stoppedDL", progress=0, size=10, added_on=int(time.time()) - 600)
    found = rows(authed)
    assert found[HASH]["stuck"] is True
    assert found["1" * 40]["stuck"] is False  # still early
    assert found["2" * 40]["stuck"] is True  # file details, but no one sharing
    assert found["3" * 40]["stuck"] is False  # paused on purpose


def test_ready_ahead_adds_read_automatic_and_fold_with_their_clear_up(authed: TestClient) -> None:
    db = authed.app.state.cs.db  # type: ignore[attr-defined]
    submit(db, "admin", kind="ready-ahead", at=time.time() - 30)
    submit(db, "admin", kind="ready-ahead", info_hash="9" * 40, at=time.time() - 20)
    submit(db, "admin", kind="joined", info_hash="8" * 40, at=time.time() - 15)
    with db.connect() as conn:
        conn.execute("INSERT INTO audit(created_at, username, action, target, detail) "
                     "VALUES(?, 'admin', 'ready-ahead-removed', ?, ?)", (time.time() - 10, HASH, HASH))
    events = authed.get("/api/admin/activity").json()
    automatic = [e for e in events if e["action"].startswith("ready-ahead")]
    assert [e["action"] for e in automatic] == ["ready-ahead-cycled", "ready-ahead-added"]
    assert all(e["automatic"] for e in automatic)
    assert automatic[0]["title"] == "The General (1926)"
    assert not any(e["action"] == "add-download" for e in events)  # neither the fetch-ahead nor the join


def test_the_downloads_view_is_read_once_per_interval_and_refreshed_by_writes(
        authed: TestClient, fake_qbit: FakeQbit, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import torrents

    loads = []
    real = torrents._load_view
    monkeypatch.setattr(torrents, "_load_view", lambda state: loads.append(1) or real(state))
    torrents.invalidate_downloads_view()
    put(fake_qbit)
    for _ in range(5):
        assert authed.get("/api/torrents").status_code == 200
    assert len(loads) == 1
    assert authed.post("/api/torrents/magnet", json={"magnet": magnet("7" * 40), "attest_rights": True}
                       ).status_code == 201
    authed.get("/api/torrents")
    assert len(loads) == 2  # a new download shows its owner at once
