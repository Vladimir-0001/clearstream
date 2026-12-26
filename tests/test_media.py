"""Background indexing, safe path handling and HTTP Range streaming."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database
from app.indexer import MediaIndexer, classify, pretty_title
from app.paths import ByteRange, RangeNotSatisfiable, UnsafePathError, parse_range, safe_join
from tests.conftest import login

VIDEO_BYTES = bytes(range(256)) * 40


# ------------------------------------------------------------------ path safety


@pytest.mark.parametrize("rel", ["../etc/passwd", "a/../../x", "/etc/passwd", "C:\\x", "a\\..\\..\\x", "", "a\x00b"])
def test_safe_join_rejects_escapes(tmp_path: Path, rel: str) -> None:
    with pytest.raises(UnsafePathError):
        safe_join(tmp_path, rel)


def test_safe_join_rejects_symlink_escape(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "secret.txt").write_text("x")
    (root / "link.txt").symlink_to(tmp_path / "secret.txt")
    with pytest.raises(UnsafePathError):
        safe_join(root, "link.txt")
    (root / "ok.txt").write_text("fine")
    assert safe_join(root, "ok.txt") == (root / "ok.txt").resolve()


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, None),
        ("bytes=0-99", ByteRange(0, 99)),
        ("bytes=100-", ByteRange(100, 999)),
        ("bytes=-100", ByteRange(900, 999)),
        ("bytes=-5000", ByteRange(0, 999)),
        ("bytes=990-5000", ByteRange(990, 999)),
        ("bytes=0-1,5-6", None),  # multi-range: full response is permitted
        ("items=0-1", None),
        ("bytes=-", None),
    ],
)
def test_parse_range(header: str | None, expected: ByteRange | None) -> None:
    assert parse_range(header, 1000) == expected


@pytest.mark.parametrize("header", ["bytes=1000-", "bytes=500-100", "bytes=-0"])
def test_parse_range_unsatisfiable(header: str) -> None:
    with pytest.raises(RangeNotSatisfiable):
        parse_range(header, 1000)


# ------------------------------------------------------------------ indexer


def test_classify_and_titles() -> None:
    assert classify(Path("a.MP4")) == ("video", "video/mp4")
    assert classify(Path("a.flac")) == ("audio", "audio/flac")
    assert classify(Path("a.iso")) is None
    assert pretty_title(Path("Sita.Sings_the.Blues.mp4")) == "Sita Sings the Blues"


def test_indexer_scan_upserts_and_prunes(tmp_path: Path, media_root: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    (media_root / ".hidden").mkdir()
    (media_root / ".hidden" / "skip.mp4").write_bytes(b"x")
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"x")
    (media_root / "escape.mp4").symlink_to(outside)
    indexer = MediaIndexer(db, [media_root, tmp_path / "unmounted"])

    stats = indexer.scan()
    assert stats.upserted == 2 and indexer.last_run is not None and not indexer.running
    with db.connect() as conn:
        rows = {r["rel_path"]: dict(r) for r in conn.execute("SELECT * FROM media")}
    assert set(rows) == {"Films/Sita Sings the Blues/Sita.Sings.the.Blues.mp4", "Music/track.mp3"}
    film = rows["Films/Sita Sings the Blues/Sita.Sings.the.Blues.mp4"]
    assert film["kind"] == "video" and film["poster_rel_path"] == "Films/Sita Sings the Blues/poster.jpg"
    assert film["title"] == "Sita Sings the Blues"

    (media_root / "Music" / "track.mp3").unlink()
    stats = indexer.scan()
    assert stats.removed == 1


def test_unmounted_root_keeps_entries(tmp_path: Path, media_root: Path) -> None:
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    MediaIndexer(db, [media_root]).scan()
    os.rename(media_root, tmp_path / "moved")
    stats = MediaIndexer(db, [media_root]).scan()
    assert stats.removed == 0
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM media").fetchone()[0] == 2


def test_indexer_skips_samples_and_extras(tmp_path: Path, media_root: Path) -> None:
    film = media_root / "Films" / "Glass.Meridian.2049.2017.1080p"
    extras = ("glass.meridian.2049.2017.1080p-sample.mkv", "Sample/sample.mkv", "Featurettes/Making Of.mkv",
              "Behind.The.Scenes/Design.mkv", "Outtakes.mkv", "Movie-trailer.mp4", "Deleted Scenes/Alt ending.mkv",
              "Extras/Interview.mkv", "Trailers/Teaser.mp4")
    for rel in ("Glass.Meridian.2049.2017.1080p.mkv", *extras):
        (film / rel).parent.mkdir(parents=True, exist_ok=True)
        (film / rel).write_bytes(b"x")
    (media_root / "Films" / "Sample.People.2019.mkv").write_bytes(b"x")  # a film that only starts with the word
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    indexer = MediaIndexer(db, [media_root])
    indexer.scan()
    with db.connect() as conn:
        paths = {r["rel_path"] for r in conn.execute("SELECT rel_path FROM media")}
    base = "Films/Glass.Meridian.2049.2017.1080p/"
    assert f"{base}Glass.Meridian.2049.2017.1080p.mkv" in paths
    assert "Films/Sample.People.2019.mkv" in paths
    assert not {base + rel for rel in extras} & paths
    assert indexer.index_file(0, film / "Sample" / "sample.mkv") is False


# ------------------------------------------------------------------ API


@pytest.fixture
def indexed(authed: TestClient) -> TestClient:
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    return authed


def _video_id(client: TestClient) -> int:
    items = client.get("/api/media", params={"kind": "video"}).json()["items"]
    return int(items[0]["id"])


def test_list_and_filter_media(indexed: TestClient) -> None:
    body = indexed.get("/api/media").json()
    assert body["total"] == 2
    video = indexed.get("/api/media", params={"q": "sita"}).json()["items"]
    assert len(video) == 1 and video[0]["browser_playable"] and video[0]["has_poster"]
    assert indexed.get("/api/media", params={"q": "%"}).json()["total"] == 0  # LIKE wildcards escaped
    assert indexed.get("/api/media", params={"kind": "audio"}).json()["items"][0]["mime"] == "audio/mpeg"
    titles = [i["title"] for i in indexed.get("/api/media", params={"sort": "title"}).json()["items"]]
    assert titles == sorted(titles, key=str.lower)
    assert indexed.get("/api/media", params={"sort": "bogus"}).status_code == 422


def test_stream_full_and_ranges(indexed: TestClient) -> None:
    mid = _video_id(indexed)
    full = indexed.get(f"/api/media/{mid}/stream")
    assert full.status_code == 200 and full.content == VIDEO_BYTES
    assert full.headers["accept-ranges"] == "bytes" and full.headers["content-type"] == "video/mp4"

    part = indexed.get(f"/api/media/{mid}/stream", headers={"Range": "bytes=100-199"})
    assert part.status_code == 206 and part.content == VIDEO_BYTES[100:200]
    assert part.headers["content-range"] == f"bytes 100-199/{len(VIDEO_BYTES)}"
    assert part.headers["content-length"] == "100"

    tail = indexed.get(f"/api/media/{mid}/stream", headers={"Range": "bytes=-10"})
    assert tail.status_code == 206 and tail.content == VIDEO_BYTES[-10:]

    big = 300_000  # larger than one chunk
    (Path(indexed.app.state.cs.settings.downloads_dir) / "big.webm").write_bytes(b"\x01" * big)  # type: ignore[attr-defined]
    indexed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    big_id = indexed.get("/api/media", params={"q": "big"}).json()["items"][0]["id"]
    resp = indexed.get(f"/api/media/{big_id}/stream", headers={"Range": "bytes=1-"})
    assert resp.status_code == 206 and len(resp.content) == big - 1

    bad = indexed.get(f"/api/media/{mid}/stream", headers={"Range": f"bytes={len(VIDEO_BYTES)}-"})
    assert bad.status_code == 416 and bad.headers["content-range"] == f"bytes */{len(VIDEO_BYTES)}"

    head = indexed.head(f"/api/media/{mid}/stream", headers={"Range": "bytes=0-9"})
    assert head.status_code == 206 and head.headers["content-length"] == "10" and head.content == b""


def test_download_link_saves_the_file_instead_of_opening_it(indexed: TestClient) -> None:
    """iOS cannot play MKV: an inline response (with nosniff) rendered the raw bytes as a text page."""
    mid = _video_id(indexed)
    assert indexed.get(f"/api/media/{mid}/stream").headers["content-disposition"] == "inline"
    saved = indexed.get(f"/api/media/{mid}/stream", params={"download": 1})
    assert saved.status_code == 200 and saved.content == VIDEO_BYTES
    assert saved.headers["content-disposition"].startswith("attachment; filename=")
    assert "filename*=UTF-8''" in saved.headers["content-disposition"]

    from app.routers.media import _attachment
    header = _attachment('Skälvan "1922".mkv')
    assert header == "attachment; filename=\"Sk_lvan _1922_.mkv\"; filename*=UTF-8''Sk%C3%A4lvan%20%221922%22.mkv"


def test_poster_and_missing_items(indexed: TestClient) -> None:
    mid = _video_id(indexed)
    poster = indexed.get(f"/api/media/{mid}/poster")
    assert poster.status_code == 200 and poster.headers["content-type"] == "image/jpeg"
    audio_id = indexed.get("/api/media", params={"kind": "audio"}).json()["items"][0]["id"]
    assert indexed.get(f"/api/media/{audio_id}/poster").status_code == 404
    assert indexed.get("/api/media/99999/stream").status_code == 404
    assert indexed.get("/api/media/abc/stream").status_code == 422


def test_tampered_db_path_cannot_escape_root(indexed: TestClient) -> None:
    state = indexed.app.state.cs  # type: ignore[attr-defined]
    with state.db.connect() as conn:
        conn.execute("INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                     "VALUES(0, '../../../../etc/passwd', 'x', 'video', 'video/mp4', 1, 0, 0)")
        bad_id = conn.execute("SELECT id FROM media WHERE title = 'x'").fetchone()[0]
    assert indexed.get(f"/api/media/{bad_id}/stream").status_code == 404


def test_reindex_requires_csrf(make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    client = make_client(settings)
    login(client)
    token = client.headers.pop("X-CSRF-Token")
    assert client.post("/api/media/reindex").status_code == 403
    resp = client.post("/api/media/reindex", headers={"X-CSRF-Token": token})
    assert resp.status_code == 202 and resp.json()["status"] in {"started", "already_running"}


def test_indexer_skips_release_site_promos_and_drops_their_rows(tmp_path: Path, media_root: Path) -> None:
    """Bundled promo clips stay on disk but never appear as library titles."""
    folder = media_root / "Films" / "Example.2001.1080p.Mock-EXAMPLE.COM"
    folder.mkdir(parents=True)
    film, promo = folder / "Example.2001.1080p.Mock-EXAMPLE.COM.mkv", folder / "EXAMPLE.com.mkv"
    film.write_bytes(b"feature" * 32)
    promo.write_bytes(b"promo")
    (folder / "www.EXAMPLE.org.mp4").write_bytes(b"x")
    episode = media_root / "Shows" / "Example.S01E01.1080p-EXAMPLE.COM.mkv"  # A domain suffix alone does not make a promo.
    episode.parent.mkdir(parents=True)
    episode.write_bytes(b"x")
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    base = "Films/Example.2001.1080p.Mock-EXAMPLE.COM/"
    with db.connect() as conn:  # Seed a stale library row from an earlier scan.
        conn.execute("INSERT INTO media (root_index, rel_path, title, kind, mime, size, mtime, poster_rel_path, "
                     "indexed_at) VALUES (0, ?, 'Example Clip', 'video', 'video/x-matroska', ?, 1, NULL, 1)",
                     (base + promo.name, promo.stat().st_size))
    indexer = MediaIndexer(db, [media_root])
    indexer.scan()
    with db.connect() as conn:
        paths = {r["rel_path"] for r in conn.execute("SELECT rel_path FROM media")}
    assert base + film.name in paths and "Shows/Example.S01E01.1080p-EXAMPLE.COM.mkv" in paths
    assert base + promo.name not in paths, "the promo's row is gone from the library"
    assert base + "www.EXAMPLE.org.mp4" not in paths
    assert promo.exists(), "the file itself is never touched"
    assert indexer.index_file(0, promo) is False
