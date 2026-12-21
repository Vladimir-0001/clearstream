"""Day 30 (docs/DOWNLOADS.md "Day 30: Downloads in family words"): Downloads and the Library speak the family's words.

The UX audit (ux-audit 20261203 notes.md "Downloads", "Other pages", as the administrator) found raw release names,
"0 seeds · 0 peers", account names, a magnet box, and a Library filter offering "Added by: Removed account". The member
view, audited first in a sandbox the same day, already showed none of them. Here: the server's words for a finished
row, the filter without "Removed account", and member A learning nothing of member B's downloads (privacy rule 9)."""

from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.attribution import REMOVED_ACCOUNT
from app.routers import system, torrents
from app.routers.torrents import ADDING_LABEL, READY_LABEL
from app.storage import VolumeUsage
from tests.conftest import FakeQbit
from tests.test_accounts import create, member

pytestmark = pytest.mark.usefixtures("fixture_account_cost")

SITA = "f" * 40  # finishes into the fixture library's Films/Sita Sings the Blues
OTHER = "c3" * 20


def _magnet(digest: str, name: str) -> dict[str, Any]:
    return {"magnet": f"magnet:?xt=urn:btih:{digest}&dn={name}", "attest_rights": True}


def _finished(fake: FakeQbit, digest: str = SITA, **extra: Any) -> None:
    fake.torrents[digest] = {"hash": digest, "name": "Sita.Sings.the.Blues.2008.1080p.WEB-DL.x264-GRP",
                             "state": "stalledUP", "progress": 1.0, "size": 10240, "added_on": int(time.time()) - 60,
                             "completion_on": 1, "content_path": "/downloads/Films/Sita Sings the Blues", **extra}


def _coming(fake: FakeQbit, digest: str, name: str) -> None:
    fake.torrents[digest] = {"hash": digest, "name": name, "state": "downloading", "progress": 0.183, "size": 2**30,
                             "dlspeed": 10**6, "num_seeds": 4, "num_leechs": 2, "added_on": int(time.time()) - 30,
                             "content_path": f"/downloads/{name}"}


def _rows(client: TestClient) -> list[dict[str, Any]]:
    client.app.state.cs.qbit._read_cache.clear()  # type: ignore[attr-defined]  # its one-second read cache
    torrents.invalidate_downloads_view()
    resp = client.get("/api/torrents")
    assert resp.status_code == 200, resp.text
    return resp.json()["torrents"]


# ---------------------------------------------------------------- the finished row's words (server-side wording)


def test_a_finished_row_says_ready_to_play_once_its_library_file_is_found(
        authed: TestClient, fake_qbit: FakeQbit, monkeypatch: pytest.MonkeyPatch) -> None:
    """Before: the server sent no label for a finished row and app.js said "In your library" itself; the brief's row reads
    "<title> · Ready to play" beside Play."""
    indexer = authed.app.state.cs.indexer  # type: ignore[attr-defined]
    # Day 30 flake (#373's CI, 2 runs of 4): the first read's finished download made list_torrents start a background
    # scan (indexer.scan_soon). While it ran, the test's scan() skipped ("index scan already running"), so the second
    # read could come before the file's row; it could also index the file before the first read answered. The test makes
    # its one scan itself; that list_torrents asks for one is checked.
    asked: list[bool] = []

    def _ask_scan() -> bool:
        asked.append(True)
        return False

    monkeypatch.setattr(indexer, "scan_soon", _ask_scan)
    _finished(fake_qbit)
    assert [r["label"] for r in _rows(authed)] == [ADDING_LABEL]  # not scanned yet: no file to play
    assert asked, "a download finished since the last scan asks for one"
    assert indexer.scan().scanned  # it ran (nothing else scans: the test app starts no background jobs)
    row = _rows(authed)[0]
    assert (row["label"], row["files"]) == (READY_LABEL, 1) and row["media_id"]


def test_guard_an_errored_or_unfinished_row_keeps_its_own_words(authed: TestClient, fake_qbit: FakeQbit) -> None:
    """Guard: "Ready to play" never covers a finished copy whose files went missing, nor a download still coming."""
    _finished(fake_qbit, state="missingFiles")
    _coming(fake_qbit, OTHER, "Larkspur.S01.1080p.WEB")
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    assert {r["state"]: r["label"] for r in _rows(authed)} == {"missingFiles": None, "downloading": None}


# ---------------------------------------------------------------- the Library's "Added by" filter


def test_the_library_filter_never_offers_removed_account(authed: TestClient, fake_qbit: FakeQbit) -> None:
    """ux-audit 20261203 notes.md "Other pages": the administrator's filter offered "Added by: Removed account", plumbing
    and an account-boundary smell. The film's own card keeps the fact (test_catalog_r5b_names)."""
    create(authed, "ana")
    ana = member(authed, "ana")
    assert ana.post("/api/torrents/magnet", json=_magnet(SITA, "Sita")).status_code == 201
    _finished(fake_qbit)
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    assert authed.get("/api/library").json()["stats"]["contributors"] == ["ana"]  # guard: a live account is offered
    assert authed.delete("/api/admin/accounts/ana").status_code == 204
    seen = authed.get("/api/library").json()
    film = next(i for i in seen["items"] if "Sita" in i["name"])
    assert film["added_by"] == [REMOVED_ACCOUNT]
    assert seen["stats"]["contributors"] == [], "before: [\"Removed account\"]"


# ---------------------------------------------------------------- privacy rule 9: member A and member B


def _view(client: TestClient) -> dict[str, Any]:
    """Everything member A's Downloads, Library and header can show about downloads, without times that move."""
    rows = _rows(client)
    lib = client.get("/api/library").json()
    status = client.get("/api/system/status").json()
    return {
        "rows": [(r["title"], r["name"], r["progress"], r["added_by"], r["label"], r["num_seeds"], r["num_leechs"],
                  r["save_path"], r["can_manage"]) for r in rows],
        "items": sorted((i["name"], tuple(i["added_by"])) for i in lib["items"]),
        "contributors": lib["stats"]["contributors"],
        "by_ben": client.get("/api/library", params={"added_by": "ben"}).json()["total"],
        "by_removed": client.get("/api/library", params={"added_by": REMOVED_ACCOUNT}).json()["total"],
        "downloading": status.get("downloading"),
        "transfer": client.get("/api/torrents").json()["transfer"],  # the desk's review: the NAS's speeds too
    }


def test_member_a_learns_nothing_of_member_b_downloading_with_the_cap_shrunk_to_one(
        authed: TestClient, fake_qbit: FakeQbit, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule 9, A/B with caps shrunk to 1 (GUARD_CAP, a member's magnets waiting for their details): B's download in
    progress, and B's cap reached, change nothing A's Downloads, Library, filter or header badge show, and A's own
    add still passes. A guard: the member view already held this on production 688d265 (sandbox audit, same day)."""
    monkeypatch.setattr(torrents, "GUARD_CAP", 1)
    create(authed, "ana")
    create(authed, "ben")
    ana, ben = member(authed, "ana"), member(authed, "ben")
    before = _view(ana)
    assert ben.post("/api/torrents/magnet", json=_magnet(OTHER, "Larkspur")).status_code == 201
    assert ben.post("/api/torrents/magnet", json=_magnet("d4" * 20, "Hallowmark")).status_code == 429  # B's cap
    _coming(fake_qbit, OTHER, "Larkspur.S01.1080p.WEB")
    assert _view(ana) == before, "B's download in progress showed in A's view"
    assert ana.post("/api/torrents/magnet", json=_magnet("e5" * 20, "Nosferatu")).status_code == 201  # A's own cap
    assert authed.get("/api/library").json()["stats"]["contributors"] == []  # nothing in the library yet


def test_a_members_answer_has_no_nas_speeds(authed: TestClient, fake_qbit: FakeQbit) -> None:
    """The member audit (sandbox, 688d265): the page hid the NAS's speeds from members, but /api/torrents still sent them,
    so member A could read, second by second, that someone else's download was moving (the fake says 2048 B/s down)."""
    create(authed, "ana")
    ana = member(authed, "ana")
    assert ana.get("/api/torrents").json()["transfer"] == {"dl_info_speed": 0, "up_info_speed": 0,
                                                            "connection_status": "unknown"}, "before: 2048 and 512"
    assert authed.get("/api/torrents").json()["transfer"]["dl_info_speed"] == 2048  # guard: the administrator's stay


def test_member_a_sees_bs_finished_film_as_the_familys_never_as_bs(authed: TestClient, fake_qbit: FakeQbit) -> None:
    """The library is shared (DOWNLOADS.md "What members get"): B's finished film is A's to play, with no account
    name, no release name, no swarm numbers and no controls; the filter and ?added_by=ben say nothing (no oracle)."""
    create(authed, "ana")
    create(authed, "ben")
    ana, ben = member(authed, "ana"), member(authed, "ben")
    assert ben.post("/api/torrents/magnet", json=_magnet(SITA, "Sita")).status_code == 201
    _finished(fake_qbit, num_seeds=5, num_leechs=3)
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    seen = _view(ana)
    [(title, name, progress, added_by, label, seeds, peers, save_path, can_manage)] = seen["rows"]
    assert name == title and "WEB-DL" not in name and "1080p" not in name
    assert (added_by, label, seeds, peers, save_path, can_manage) == (None, READY_LABEL, 0, 0, None, False)
    assert any("Sita" in name for name, _ in seen["items"]) and all(by == () for _, by in seen["items"])
    assert (seen["contributors"], seen["by_ben"], seen["by_removed"]) == ([], 0, 0)
    assert "ben" not in str(ana.get("/api/torrents").json()) + str(ana.get("/api/library").json())
    # B sees it as theirs; the administrator sees the name (behind Advanced in the page, not in the API).
    assert [r["added_by"] for r in _rows(ben)] == ["you"]
    assert [r["added_by"] for r in _rows(authed)] == ["ben"]


def test_a_members_free_space_moves_in_10_gib_steps(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's review of #357: /api/system/status's storage was every member's, to the byte, every 30 s (STORAGE_TTL),
    so member A could watch the downloads volume fill while B downloaded. A member's figures now move in 10 GiB steps;
    the administrator's stay exact. Fails before: A saw 123,456,789,012 free, then 300 MB less."""
    free = [123_456_789_012]
    monkeypatch.setattr(system, "usage", lambda name, path: VolumeUsage(
        name=name, path=str(path), total_bytes=2 * 10**12, used_bytes=2 * 10**12 - free[0], free_bytes=free[0]))
    create(authed, "ana")
    ana = member(authed, "ana")

    def seen(client: TestClient) -> list[tuple[int, int, int]]:
        authed.app.state.cs._volume_usage = None  # measured again, as after STORAGE_TTL
        return [(v["total_bytes"], v["used_bytes"], v["free_bytes"]) for v in client.get("/api/system/status").json()["storage"]]

    before = seen(ana)
    assert all(f % system.COARSE_BYTES == 0 and t - u == f for t, u, f in before), before
    free[0] -= 300 * 10**6  # B's download writes 300 MB
    assert seen(ana) == before, "B's download moved A's free space"
    assert seen(authed)[0][2] == free[0]  # guard: the administrator's figures stay exact
