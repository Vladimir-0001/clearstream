"""Automatic cleanups may delete only a download the same account just started, never anyone's library file.

Seen in continuity tests: Play "joined" the torrent the owner's library film came from (same info hash),
then its race cleanup deleted that download with its files.
"""

import time

import httpx

from tests.conftest import info_hash_of, login, make_torrent

FEED = ('<rss><channel><item><title>Example Linux</title>'
        '<enclosure url="http://index.example/download"/></item></channel></rss>')


def _result(authed, upstream, torrent):
    upstream.routes["index.example/api"] = lambda request: httpx.Response(200, text=FEED)
    upstream.routes["index.example/download"] = lambda request: httpx.Response(200, content=torrent)
    authed.put("/api/catalogs", json={"id": "catalog_index", "name": "Index", "url": "http://index.example/api"})
    return authed.get("/api/search", params={"provider": "catalog_index"}).json()["results"][0]


def _member(authed, make_client, settings, name="member"):
    assert authed.post("/api/admin/accounts", json={"username": name, "password": "member-password-1"}).status_code == 201
    other = make_client(settings)
    login_resp = other.post("/api/auth/login", json={"username": name, "password": "member-password-1"})
    assert login_resp.status_code == 200
    other.headers["X-CSRF-Token"] = login_resp.json()["csrf_token"]
    return other


def _add(client, result):
    return client.post("/api/torrents/from-result", json={
        "provider": "catalog_index", "torrent_url": result["torrent_url"], "attest_rights": True})


def test_joining_someone_elses_download_never_lets_play_delete_it(authed, upstream, fake_qbit, make_client, settings):
    torrent = make_torrent()
    digest = info_hash_of(torrent)
    result = _result(authed, upstream, torrent)
    assert _add(authed, result).status_code == 201  # the owner's download
    fake_qbit.torrents[digest] = {"hash": digest, "name": "owner film", "progress": 0.4, "state": "downloading"}
    member = _member(authed, make_client, settings)
    member_result = member.get("/api/search", params={"provider": "catalog_index"}).json()["results"][0]
    joined = _add(member, member_result)
    assert joined.status_code == 201 and joined.json()["joined"] is True
    assert member.post(f"/api/torrents/{digest}/cancel").status_code == 409
    assert digest in fake_qbit.torrents  # untouched
    # Day 27 P0 (docs/SECURITY.md "Day 27: Back on a shared copy"): the owner's cancel answers as ever, but the member
    # joined it, so it stays for the member's Play (before, it was removed under the member's wait).
    assert authed.post(f"/api/torrents/{digest}/cancel").status_code == 204
    assert digest in fake_qbit.torrents


def test_finished_and_old_downloads_cannot_be_cancelled(authed, upstream, fake_qbit):
    torrent = make_torrent()
    digest = info_hash_of(torrent)
    _add(authed, _result(authed, upstream, torrent))
    fake_qbit.torrents[digest] = {"hash": digest, "name": "library film", "progress": 1.0, "state": "stoppedUP"}
    assert authed.post(f"/api/torrents/{digest}/cancel").status_code == 409  # a finished library file
    fake_qbit.torrents[digest].update(progress=0.3, state="downloading")
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE submissions SET created_at=?", (time.time() - 7 * 3600,))
    assert authed.post(f"/api/torrents/{digest}/cancel").status_code == 409  # not just started
    assert digest in fake_qbit.torrents


def test_cancel_requires_login_and_csrf(client):
    assert client.post(f"/api/torrents/{'ab' * 20}/cancel").status_code in (401, 403)
    login(client)
    assert client.post(f"/api/torrents/{'ab' * 20}/cancel").status_code == 409  # unknown: nothing to cancel
    client.headers.pop("X-CSRF-Token", None)
    assert client.post(f"/api/torrents/{'ab' * 20}/cancel").status_code == 403  # no CSRF header


def test_a_download_readded_after_someone_removed_it_belongs_to_the_readder(authed, upstream, fake_qbit,
                                                                          make_client, settings):
    torrent = make_torrent()
    digest = info_hash_of(torrent)
    result = _result(authed, upstream, torrent)
    _add(authed, result)  # the owner added it once, then removed it in Downloads
    member = _member(authed, make_client, settings, "readder")
    readded = _add(member, member.get("/api/search", params={"provider": "catalog_index"}).json()["results"][0])
    assert readded.json()["joined"] is False
    fake_qbit.torrents[digest] = {"hash": digest, "name": "film", "progress": 0.01, "state": "downloading"}
    assert member.post(f"/api/torrents/{digest}/cancel").status_code == 204
    assert digest not in fake_qbit.torrents  # the owner's add came before the re-add: it doesn't hold the copy
