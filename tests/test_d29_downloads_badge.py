"""Day 29 P0: the Downloads badge on every page (docs/DOWNLOADS.md "Day 29: the badge on every page").

The owner: "download counters on the downloads page button thing only populate when that page is active and then
persists after page is left and only updates when the page is reopened". The header badge was written only by the
Downloads page's own poll. ``/api/system/status``, which every page already asks, now carries ``downloading``: the
asker's own downloads under way, by the Downloads list's own rule (``torrents._shown``), never the household's.
"""

from __future__ import annotations

import time

import httpx
from fastapi.testclient import TestClient

from app.routers import torrents
from tests.conftest import FakeQbit
from tests.test_accounts import create, member

STATUS = "/api/system/status"
ADMINS, BROTHERS, JOINED = "a1" * 20, "b2" * 20, "c3" * 20


def _put(fake: FakeQbit, digest: str, state: str = "downloading", progress: float = 0.4) -> None:
    fake.torrents[digest] = {"hash": digest, "name": f"Film.{digest[:4]}", "state": state, "progress": progress,
                             "size": 2**30, "dlspeed": 5000, "added_on": int(time.time()), "save_path": "/downloads",
                             "content_path": f"/downloads/Film.{digest[:4]}"}


def _row(client: TestClient, username: str, kind: str, digest: str) -> None:
    with client.app.state.cs.db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(?, ?, 'x', ?, 'Film', ?)", (time.time(), kind, digest, username))
    torrents.invalidate_downloads_view()


def _fresh(client: TestClient) -> None:
    client.app.state.cs.qbit._read_cache.clear()  # type: ignore[attr-defined]  # its one-second read cache
    torrents.invalidate_downloads_view()


def _badge(client: TestClient) -> int:
    """What the Downloads page's badge counts from its own list (app.js updateDownloads): under way, not paused."""
    rows = client.get("/api/torrents").json()["torrents"]
    return sum(1 for t in rows if t["progress"] < 1 and not t["paused"])


def test_status_carries_each_accounts_own_count_without_the_downloads_page(authed: TestClient,
                                                                            fake_qbit: FakeQbit) -> None:
    create(authed)
    rowan = member(authed)
    assert authed.get(STATUS).json()["downloading"] == 0
    assert rowan.get(STATUS).json()["downloading"] == 0
    # The administrator's download starts: the administrator's badge counts it, the member's never does.
    _put(fake_qbit, ADMINS)
    _row(authed, "admin", "magnet", ADMINS)
    _fresh(authed)
    assert authed.get(STATUS).json()["downloading"] == 1
    assert rowan.get(STATUS).json()["downloading"] == 0, "a member never gets the household's count"
    # The member's own download, and one Play joined: theirs. The administrator sees every download, as on Downloads.
    _put(fake_qbit, BROTHERS)
    _row(authed, "rowan", "magnet", BROTHERS)
    _put(fake_qbit, JOINED)
    _row(authed, "admin", "magnet", JOINED)
    _row(authed, "rowan", "joined", JOINED)
    _fresh(authed)
    assert rowan.get(STATUS).json()["downloading"] == 2
    assert authed.get(STATUS).json()["downloading"] == 3
    # Finished, and paused: no longer under way, so the badge goes down with no Downloads page open.
    fake_qbit.torrents[BROTHERS].update(state="uploading", progress=1.0)
    fake_qbit.torrents[JOINED].update(state="stoppedDL")
    _fresh(authed)
    assert rowan.get(STATUS).json()["downloading"] == 0
    assert authed.get(STATUS).json()["downloading"] == 1
    # Each account's count is the one its Downloads page counts.
    for client in (authed, rowan):
        _fresh(authed)
        assert client.get(STATUS).json()["downloading"] == _badge(client)


def test_a_download_hidden_from_a_member_leaves_their_count(authed: TestClient, fake_qbit: FakeQbit) -> None:
    create(authed)
    rowan = member(authed)
    _put(fake_qbit, JOINED)
    _row(authed, "admin", "magnet", JOINED)
    _row(authed, "rowan", "joined", JOINED)
    _fresh(authed)
    assert rowan.get(STATUS).json()["downloading"] == 1
    view = torrents.downloads_view(authed.app.state.cs)
    view.hidden.add(("rowan", JOINED))  # day 27 round 2's ``_hide``: gone from their Downloads
    authed.app.state.cs.qbit._read_cache.clear()  # type: ignore[attr-defined]
    assert rowan.get(STATUS).json()["downloading"] == 0 == _badge(rowan)


def test_guard_status_still_answers_when_qbittorrent_fails(authed: TestClient, fake_qbit: FakeQbit) -> None:
    """Guard: the count never holds up the status or fails it; with no answer it is None (the page keeps its count)."""
    _put(fake_qbit, ADMINS)
    _row(authed, "admin", "magnet", ADMINS)
    fake_qbit.fail_with = httpx.ConnectError("qBittorrent down")
    _fresh(authed)
    resp = authed.get(STATUS)
    assert resp.status_code == 200 and resp.json()["downloading"] is None
    assert resp.json()["qbittorrent"] != "ok"
