"""Several viewers at once: library scans and title polls must not fail playback with "database is locked"."""

import threading
import time

from app.attribution import Attribution


def _hold_write_lock(db, seconds):
    ready = threading.Event()

    def hold():
        with db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            ready.set()
            time.sleep(seconds)
            conn.execute("COMMIT")

    t = threading.Thread(target=hold)
    t.start()
    ready.wait()
    return t


def test_unchanged_library_scan_writes_nothing(authed):
    indexer = authed.app.state.cs.indexer
    first = indexer.scan()
    assert first.upserted > 0
    again = indexer.scan()
    assert again.upserted == 0 and again.removed == 0  # used to rewrite every row on every scan


def test_scan_still_notices_changes_and_removals(authed, media_root):
    indexer = authed.app.state.cs.indexer
    indexer.scan()
    video = media_root / "Films" / "Sita Sings the Blues" / "Sita.Sings.the.Blues.mp4"
    video.write_bytes(b"x" * 99)
    (media_root / "Music" / "track.mp3").unlink()
    stats = indexer.scan()
    assert stats.upserted == 1 and stats.removed == 1


def test_a_single_downloading_file_is_indexed_without_a_scan(authed, media_root):
    state = authed.app.state.cs
    new = media_root / "Films" / "New.Film.2024.mkv"
    new.write_bytes(b"\x1a\x45\xdf\xa3" + b"0" * 100)
    assert state.indexer.index_file(0, new)
    with state.db.connect() as conn:
        assert conn.execute("SELECT 1 FROM media WHERE rel_path='Films/New.Film.2024.mkv'").fetchone()


def test_title_polls_do_not_fail_while_another_writer_holds_the_lock(authed):
    db = authed.app.state.cs.db
    with db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username, rel_path) "
                     "VALUES(?, 'provider', 'x', ?, 'Film', 'admin', NULL)", (time.time(), "ab" * 20))
    torrents = [{"hash": "ab" * 20, "name": "Film", "content_path": "/downloads/Film"}]
    holder = _hold_write_lock(db, 2.0)
    t0 = time.monotonic()
    result = Attribution.load(db, torrents, "/downloads")  # used to wait 5 s, then raise
    assert result.by_hash["ab" * 20] == "admin"
    assert time.monotonic() - t0 < 1.5
    holder.join()


def test_saving_a_resume_point_waits_out_a_stalled_writer(authed):
    state = authed.app.state.cs
    state.indexer.scan()
    item = next(i for i in authed.get("/api/media").json()["items"] if i["kind"] == "video")
    holder = _hold_write_lock(state.db, 6.0)  # longer than the default 5 s busy timeout
    resp = authed.put(f"/api/playback/{item['id']}", json={"position": 600, "duration": 5400})
    holder.join()
    assert resp.status_code == 204
    assert authed.get(f"/api/playback/{item['id']}").json()["position"] == 600


def test_a_download_added_while_the_audit_write_fails_is_still_reported(authed, upstream, fake_qbit, monkeypatch):
    import sqlite3

    import httpx

    from app.routers import torrents
    from tests.conftest import make_torrent

    upstream.routes["index.example/api"] = lambda request: httpx.Response(
        200, text='<rss><channel><item><title>Example Linux</title>'
        '<enclosure url="http://index.example/download"/></item></channel></rss>')
    upstream.routes["index.example/download"] = lambda request: httpx.Response(200, content=make_torrent())
    authed.put("/api/catalogs", json={"id": "catalog_index", "name": "Index", "url": "http://index.example/api"})
    result = authed.get("/api/search", params={"provider": "catalog_index"}).json()["results"][0]

    def locked(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(torrents, "_insert_submission", locked)
    resp = authed.post("/api/torrents/from-result", json={
        "provider": "catalog_index", "torrent_url": result["torrent_url"], "attest_rights": True})
    assert resp.status_code == 201 and resp.json()["info_hash"]  # the player can track (and cancel) it
    assert len(fake_qbit.added) == 1
