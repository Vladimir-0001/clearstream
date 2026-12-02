"""A member's availability answer carries no release names and no info hashes they don't already know
(docs/GET-AND-PLAY.md, docs/SECURITY.md): listed as pre-existing in the round-2 audit."""

from __future__ import annotations

import time

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.conftest import FakeQbit
from tests.test_accounts import create, member
from tests.test_releases import _meta

FILM = "v3-cinemeta.strem.io/meta/movie/tt1375666.json"
AVAILABILITY = "/api/entertainment/availability/movie/tt1375666"
THEIRS = "d" * 40  # the administrator's download in progress
MINE = "c" * 40  # the member's own
RELEASE = "Inception.2010.1080p.BluRay.x264-GRP"


def _put(fake: FakeQbit, digest: str, name: str, state: str = "downloading") -> None:
    fake.torrents[digest] = {"hash": digest, "name": name, "state": state, "progress": 0.4, "size": 2**30,
                             "num_seeds": 37, "dlspeed": 5000, "added_on": int(time.time()),
                             "save_path": "/downloads", "content_path": f"/downloads/{name}"}


@pytest.fixture
def family(authed: TestClient, upstream, fake_qbit: FakeQbit) -> TestClient:
    upstream.routes[FILM] = lambda r: httpx.Response(200, json=_meta("tt1375666", "Inception", "movie", "2010"))
    create(authed)
    rowan = member(authed)
    magnet = f"magnet:?xt=urn:btih:{THEIRS}&dn={RELEASE}"
    assert authed.post("/api/torrents/magnet", json={"magnet": magnet, "attest_rights": True}).status_code == 201
    _put(fake_qbit, THEIRS, RELEASE)
    return rowan


def test_a_member_sees_no_hash_or_release_name_of_someone_elses_download(authed, family, fake_qbit) -> None:
    resp = family.get(AVAILABILITY)
    assert resp.status_code == 200
    row = resp.json()["downloads"][0]
    assert THEIRS not in resp.text and RELEASE not in resp.text and "x264" not in resp.text
    assert row["hash"].startswith("r") and len(row["hash"]) == 24  # the Downloads page's opaque id
    assert (row["name"], row["seeds"], row["added_by"]) == ("Inception (2010)", 0, None)
    assert row["phase"] == "downloading" and row["progress"] == 0.4  # what Get & play shows is still there
    # The administrator keeps every detail.
    admin = authed.get(AVAILABILITY).json()["downloads"][0]
    assert (admin["hash"], admin["name"], admin["seeds"], admin["added_by"]) == (THEIRS, RELEASE, 37, "admin")


def test_a_member_keeps_the_hashes_they_know_or_must_resume(authed, family, fake_qbit) -> None:
    magnet = f"magnet:?xt=urn:btih:{MINE}&dn=Inception.2010.720p.WEB-DL-OTHER"
    assert family.post("/api/torrents/magnet", json={"magnet": magnet, "attest_rights": True}).status_code == 201
    _put(fake_qbit, MINE, "Inception.2010.720p.WEB-DL-OTHER")
    rows = {r["progress"]: r for r in family.get(AVAILABILITY).json()["downloads"]}
    hashes = {r["hash"] for r in rows.values()}
    assert MINE in hashes and THEIRS not in hashes  # their own add: they had its hash from the add
    assert next(r for r in rows.values() if r["hash"] == MINE)["added_by"] == "you"
    # A hash the page passed comes back as itself only when it is Play's own copy, one this account added or
    # joined; any other passed hash stays opaque (pentest PT-5: passing it was an oracle for others' downloads).
    assert THEIRS not in family.get(AVAILABILITY, params={"hashes": THEIRS}).text
    with authed.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]  # Play joined it
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(?, 'joined', 'x', ?, 'Film', 'rowan')", (time.time(), THEIRS))
    assert THEIRS in {r["hash"] for r in family.get(AVAILABILITY, params={"hashes": THEIRS}).json()["downloads"]}
    with authed.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        conn.execute("DELETE FROM submissions WHERE kind='joined'")
    # Someone else's paused download: Play resumes it by its opaque id (/resume takes either), so no hash now
    # (tests/test_downloads_packs.py resumes it).
    fake_qbit.torrents[THEIRS]["state"] = "stoppedDL"
    authed.app.state.cs.qbit._read_cache.clear()  # type: ignore[attr-defined]  # its one-second read cache
    paused = family.get(AVAILABILITY).json()["downloads"]
    assert THEIRS not in {r["hash"] for r in paused} and any(r["phase"] == "paused" for r in paused)
    assert all(r["name"] != RELEASE for r in paused)
