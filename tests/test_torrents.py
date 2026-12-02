"""Torrent submission (magnet/.torrent/provider), CSRF on mutations, upload checks, storage guard."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from tests.conftest import FakeQbit, Upstream, info_hash_of, login, make_torrent

HASH = "a" * 40
MAGNET = f"magnet:?xt=urn:btih:{HASH}&dn=debian-12.iso"


def seed(fake_qbit: FakeQbit) -> None:
    fake_qbit.torrents[HASH] = {
        "hash": HASH, "name": "debian-12.iso", "state": "downloading", "progress": 0.5, "size": 1000,
        "downloaded": 500, "uploaded": 10, "dlspeed": 100, "upspeed": 5, "eta": 8640000, "ratio": 0.02,
        "num_seeds": 3, "num_leechs": 1, "added_on": 1700000000, "save_path": "/downloads",
    }


def test_list_torrents(authed: TestClient, fake_qbit: FakeQbit) -> None:
    seed(fake_qbit)
    data = authed.get("/api/torrents").json()
    assert data["transfer"]["dl_info_speed"] == 2048
    t = data["torrents"][0]
    assert t["hash"] == HASH and t["progress"] == 0.5 and t["eta"] is None and t["paused"] is False


def test_downloads_are_named_like_the_library_and_finished_ones_can_play(authed: TestClient, fake_qbit: FakeQbit, media_root) -> None:
    """Live audit 2026-11-17: rows showed raw release names ("www.UIndex.org - …") and a finished row had no Play."""
    (media_root / "Larkspur.S01").mkdir()
    for n in (1, 2):
        (media_root / "Larkspur.S01" / f"Larkspur.S01E0{n}.720p.WEB.mkv").write_bytes(b"\x00" * 64)
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    common = {"state": "stalledUP", "progress": 1, "size": 1000, "added_on": 1700000000}
    fake_qbit.torrents = {
        "b" * 40: {**common, "hash": "b" * 40, "name": "www.UIndex.org    -    Sita Sings the Blues 2008 1080p BluRay x264",
                   "content_path": "/downloads/Films/Sita Sings the Blues"},
        "c" * 40: {**common, "hash": "c" * 40, "name": "Larkspur.S01.720p.WEB", "content_path": "/downloads/Larkspur.S01"},
        "d" * 40: {**common, "hash": "d" * 40, "name": "Nosferatu.1922.1080p", "progress": 0.4, "state": "stalledDL",
                   "content_path": "/downloads/Nosferatu.1922.1080p"},
    }
    rows = {t["hash"][0]: t for t in authed.get("/api/torrents").json()["torrents"]}
    sita = authed.get("/api/media", params={"page_size": 100}).json()["items"]
    sita_id = next(m["id"] for m in sita if m["rel_path"].endswith("Sita.Sings.the.Blues.mp4"))
    assert (rows["b"]["title"], rows["b"]["media_id"], rows["b"]["files"]) == ("Sita Sings the Blues (2008)", sita_id, 1)
    assert (rows["c"]["title"], rows["c"]["media_id"], rows["c"]["files"]) == ("Larkspur · Season 1", None, 2)  # a pack
    assert (rows["d"]["title"], rows["d"]["media_id"], rows["d"]["files"]) == ("Nosferatu (1922)", None, 0)  # unfinished
    assert rows["b"]["name"].startswith("www.UIndex.org")  # the release name stays for the admin detail


@pytest.mark.parametrize(
    ("method", "path", "kwargs"),
    [
        ("post", "/api/torrents/magnet", {"json": {"magnet": MAGNET, "attest_rights": True}}),
        ("post", f"/api/torrents/{HASH}/pause", {}),
        ("post", f"/api/torrents/{HASH}/resume", {}),
        ("delete", f"/api/torrents/{HASH}", {}),
        ("post", "/api/media/reindex", {}),
        ("post", "/api/torrents/from-result", {"json": {
            "provider": "internet_archive", "attest_rights": True,
            "torrent_url": "https://archive.org/download/night_of_the_living_dead/night_of_the_living_dead_archive.torrent",
        }}),
    ],
)
def test_mutations_require_csrf(client: TestClient, fake_qbit: FakeQbit, method: str, path: str, kwargs: dict) -> None:
    seed(fake_qbit)
    # Unauthenticated -> 401
    assert getattr(client, method)(path, **kwargs).status_code == 401
    token = login(client)
    del client.headers["X-CSRF-Token"]
    # Authenticated but missing / wrong CSRF -> 403, and qBittorrent is never touched.
    before = list(fake_qbit.calls)
    assert getattr(client, method)(path, **kwargs).status_code == 403
    assert getattr(client, method)(path, headers={"X-CSRF-Token": "forged"}, **kwargs).status_code == 403
    assert fake_qbit.calls == before
    assert fake_qbit.torrents[HASH]["state"] == "downloading"
    # A valid token is accepted.
    resp = getattr(client, method)(path, headers={"X-CSRF-Token": token}, **kwargs)
    assert resp.status_code in {201, 202, 204}, resp.text


def test_pause_resume_delete(authed: TestClient, fake_qbit: FakeQbit) -> None:
    seed(fake_qbit)
    assert authed.post(f"/api/torrents/{HASH}/pause").status_code == 204
    assert fake_qbit.torrents[HASH]["state"] == "stoppedDL"
    assert authed.get("/api/torrents").json()["torrents"][0]["paused"] is True
    assert authed.post(f"/api/torrents/{HASH}/resume").status_code == 204
    assert fake_qbit.torrents[HASH]["state"] == "downloading"
    assert authed.delete(f"/api/torrents/{HASH}?delete_files=true").status_code == 204
    assert HASH not in fake_qbit.torrents
    assert "/api/v2/torrents/delete" in fake_qbit.calls


def test_invalid_hash_rejected(authed: TestClient) -> None:
    assert authed.post("/api/torrents/not-a-hash/pause").status_code == 422
    assert authed.delete("/api/torrents/" + "g" * 40).status_code == 422


def test_add_magnet(authed: TestClient, fake_qbit: FakeQbit) -> None:
    resp = authed.post("/api/torrents/magnet", json={"magnet": MAGNET, "attest_rights": True})
    assert resp.status_code == 201
    assert resp.json() == {"ok": True, "info_hash": HASH, "name": "debian-12.iso", "joined": False}
    body = fake_qbit.added[0]["body"].decode()
    assert "urls=magnet" in body and "category=clearstream" in body
    assert "sequentialDownload=true" in body and "firstLastPiecePrio=true" in body
    subs = authed.get("/api/torrents/submissions").json()
    assert subs[0]["kind"] == "magnet" and subs[0]["info_hash"] == HASH


@pytest.mark.parametrize(
    "magnet",
    ["http://example.com/x.torrent", "magnet:?xt=urn:sha1:abc", "magnet:?dn=nohash", f"magnet:?xt=urn:btih:{'z' * 40}"],
)
def test_add_magnet_rejects_invalid(authed: TestClient, fake_qbit: FakeQbit, magnet: str) -> None:
    resp = authed.post("/api/torrents/magnet", json={"magnet": magnet, "attest_rights": True})
    assert resp.status_code == 422
    assert not fake_qbit.added


def test_attestation_required(authed: TestClient, fake_qbit: FakeQbit) -> None:
    resp = authed.post("/api/torrents/magnet", json={"magnet": MAGNET, "attest_rights": False})
    assert resp.status_code == 422 and "right" in resp.json()["detail"]
    resp = authed.post("/api/torrents/file", files={"file": ("a.torrent", make_torrent(), "application/x-bittorrent")})
    assert resp.status_code == 422
    assert not fake_qbit.added


def test_upload_torrent_file(authed: TestClient, fake_qbit: FakeQbit) -> None:
    content = make_torrent()
    resp = authed.post(
        "/api/torrents/file",
        files={"file": ("../../etc/ubuntu.torrent", content, "application/x-bittorrent")},
        data={"attest_rights": "true"},
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["info_hash"] == info_hash_of(content)
    added = fake_qbit.added[0]
    assert added["content_type"].startswith("multipart/form-data")
    assert b'filename="ubuntu.torrent"' in added["body"]  # directory components stripped
    assert content in added["body"]


@pytest.mark.parametrize(
    ("filename", "content", "status"),
    [
        ("evil.exe", b"d4:infod4:name1:xee", 415),
        ("bad.torrent", b"not bencode at all", 422),
        ("noinfo.torrent", b"d8:announce3:urle", 422),
        ("trailing.torrent", make_torrent() + b"garbage", 422),
        ("empty.torrent", b"", 422),
        ("deep.torrent", b"l" * 100 + b"e" * 100, 422),
        # Well-formed bencode with a list or string as a file's length: int() on it was a 500 (audit 2026-11-17).
        ("listlength.torrent", b"d4:infod5:filesld6:lengthleee4:name1:x6:pieces0:ee", 422),
        ("textlength.torrent", b"d4:infod5:filesld6:length3:abcee4:name1:x6:pieces0:ee", 422),
    ],
)
def test_upload_rejects_bad_files(authed: TestClient, fake_qbit: FakeQbit, filename: str, content: bytes, status: int) -> None:
    resp = authed.post("/api/torrents/file", files={"file": (filename, content)}, data={"attest_rights": "true"})
    assert resp.status_code == status, resp.text
    if status == 422:
        assert resp.json()["detail"] == "This isn’t a valid .torrent file."
    assert not fake_qbit.added


def test_upload_size_limit(make_client: Callable[[Settings], TestClient], settings: Settings, fake_qbit: FakeQbit) -> None:
    client = make_client(settings.model_copy(update={"max_torrent_file_bytes": 200}))
    login(client)
    big = make_torrent(name="x" * 500)
    resp = client.post("/api/torrents/file", files={"file": ("big.torrent", big)}, data={"attest_rights": "true"})
    assert resp.status_code == 413
    assert not fake_qbit.added


def test_storage_guard_blocks_additions(make_client: Callable[[Settings], TestClient], settings: Settings, fake_qbit: FakeQbit) -> None:
    client = make_client(settings.model_copy(update={"min_free_bytes": 10**18}))
    login(client)
    resp = client.post("/api/torrents/magnet", json={"magnet": MAGNET, "attest_rights": True})
    assert resp.status_code == 507
    assert not fake_qbit.added


def test_add_from_result_follows_allowed_redirect(authed: TestClient, fake_qbit: FakeQbit, upstream: Upstream) -> None:
    resp = authed.post("/api/torrents/from-result", json={
        "provider": "internet_archive",
        "torrent_url": "https://archive.org/download/night_of_the_living_dead/night_of_the_living_dead_archive.torrent",
        "license_name": "Public Domain Mark", "attest_rights": True,
    })
    assert resp.status_code == 201, resp.text
    assert resp.json()["name"] == "night_of_the_living_dead"
    assert fake_qbit.added
    sub = authed.get("/api/torrents/submissions").json()[0]
    assert sub["provider"] == "internet_archive" and sub["license"] == "Public Domain Mark"


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example.com/x.torrent",
        "http://archive.org/download/x/x_archive.torrent",  # not TLS
        "https://archive.org.evil.com/x.torrent",
        "https://169.254.169.254/latest/meta-data",
        "file:///etc/passwd",
    ],
)
def test_add_from_result_rejects_unauthorized_hosts(authed: TestClient, fake_qbit: FakeQbit, upstream: Upstream, url: str) -> None:
    resp = authed.post("/api/torrents/from-result", json={"provider": "internet_archive", "torrent_url": url, "attest_rights": True})
    assert resp.status_code == 400
    assert not upstream.requests and not fake_qbit.added


def test_add_from_result_blocks_redirect_to_other_host(authed: TestClient, fake_qbit: FakeQbit, upstream: Upstream) -> None:
    import httpx

    upstream.routes["archive.org/download/a/a_archive.torrent"] = (
        lambda r: httpx.Response(302, headers={"location": "http://192.168.1.1/admin"})
    )
    resp = authed.post("/api/torrents/from-result", json={
        "provider": "internet_archive", "torrent_url": "https://archive.org/download/a/a_archive.torrent", "attest_rights": True})
    assert resp.status_code == 400
    assert len(upstream.requests) == 1 and not fake_qbit.added


def test_add_from_disabled_provider(make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    client = make_client(settings.model_copy(update={"providers_enabled": ["linux_distros"]}))
    login(client)
    resp = client.post("/api/torrents/from-result", json={
        "provider": "internet_archive", "torrent_url": "https://archive.org/download/a/a_archive.torrent", "attest_rights": True})
    assert resp.status_code == 404


def test_qbit_unavailable_maps_to_503(authed: TestClient, fake_qbit: FakeQbit) -> None:
    import httpx

    fake_qbit.fail_with = httpx.ConnectError("connection refused")
    resp = authed.get("/api/torrents")
    assert resp.status_code == 503
    assert "unavailable" in resp.json()["detail"]
    assert authed.get("/readyz").json()["qbittorrent"].startswith("degraded")
