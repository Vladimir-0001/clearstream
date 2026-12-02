"""Real encoder checks for local thumbnails and silent previews without resume side effects."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import previews


@pytest.fixture
def video(authed: TestClient, tmp_path: Path) -> tuple[TestClient, int, Path]:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("Real preview regression requires ffmpeg and ffprobe")
    state = authed.app.state.cs
    path = state.settings.downloads_dir / "Preview fixture.mp4"
    subprocess.run(  # noqa: S603 - fixed encoder arguments and a temporary test file
        [shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=15",
         "-f", "lavfi", "-i", "sine=frequency=440", "-t", "8", "-c:v", "libx264",
         "-preset", "ultrafast", "-threads", "1", "-c:a", "aac", "-y", str(path)],
        check=True, capture_output=True, timeout=30,
    )
    state.indexer.scan()
    item = authed.get("/api/media", params={"q": "Preview fixture"}).json()["items"][0]
    assert not item["has_poster"]
    return authed, item["id"], path


def test_generated_thumbnail_and_muted_preview_preserve_resume(video: tuple[TestClient, int, Path], tmp_path: Path) -> None:
    client, mid, _ = video
    assert client.put(f"/api/playback/{mid}", json={"position": 3, "duration": 8}).status_code == 204
    thumb = client.get(f"/api/media/{mid}/thumbnail")
    assert thumb.status_code == 200 and thumb.headers["content-type"] == "image/jpeg"
    assert thumb.content.startswith(b"\xff\xd8") and len(thumb.content) > 1000
    clip = client.get(f"/api/media/{mid}/preview")
    assert clip.status_code == 200 and clip.headers["content-type"] == "video/mp4"
    generated = tmp_path / "preview.mp4"
    generated.write_bytes(clip.content)
    info = json.loads(subprocess.check_output(  # noqa: S603 - inspect only the generated test clip
        [shutil.which("ffprobe") or "ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(generated)], timeout=10,
    ))
    assert [s["codec_type"] for s in info["streams"]] == ["video"]
    assert info["streams"][0]["codec_name"] == "h264" and info["streams"][0]["width"] == 480
    assert 0 < float(info["format"]["duration"]) <= 6.1
    resume = client.get(f"/api/playback/{mid}").json()
    assert (resume["position"], resume["duration"]) == (3, 8)
    assert 0 < resume["updated_at"] <= resume["server_time"]
    part = client.get(f"/api/media/{mid}/preview", headers={"Range": "bytes=0-15"})
    assert part.status_code == 206 and part.content == clip.content[:16]


def test_cache_is_reused_and_invalidated_when_source_changes(video: tuple[TestClient, int, Path]) -> None:
    client, mid, path = video
    cache = client.app.state.cs.settings.data_dir / "previews"
    first = client.get(f"/api/media/{mid}/thumbnail")
    assert first.status_code == 200
    cached = next(cache.glob("*.jpg"))
    before = cached.stat().st_mtime_ns
    second = client.get(f"/api/media/{mid}/thumbnail")
    assert second.content == first.content and cached.stat().st_mtime_ns == before
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    assert client.get(f"/api/media/{mid}/thumbnail").status_code == 200
    assert len(list(cache.glob("*.jpg"))) == 2


def test_preview_routes_require_login(client: TestClient) -> None:
    for route in ["thumbnail", "preview"]:
        assert client.get(f"/api/media/1/{route}").status_code == 401


def test_partial_download_never_starts_a_preview_read(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    authed.app.state.cs.indexer.scan()
    item = next(x for x in authed.get("/api/media").json()["items"] if x["kind"] == "video")
    # qBittorrent's latest full answer names this unfinished file. It remains known during an outage.
    authed.app.state.cs._coming_known = [("a" * 40, item["rel_path"])]

    async def unexpected(*args: object, **kwargs: object) -> Path:
        pytest.fail("a partial file must not reach the thumbnail/clip renderer")

    monkeypatch.setattr(previews, "render", unexpected)
    for route in ("thumbnail", "preview"):
        response = authed.get(f"/api/media/{item['id']}/{route}")
        assert response.status_code == 404
        assert "download finishes" in response.json()["detail"]


def test_unreadable_and_non_video_previews_fail_cleanly(authed: TestClient) -> None:
    authed.app.state.cs.indexer.scan()
    for item in authed.get("/api/media").json()["items"]:
        expected = 422 if item["kind"] == "video" else 404
        for route in ["thumbnail", "preview"]:
            assert authed.get(f"/api/media/{item['id']}/{route}").status_code == expected
    for route in ["thumbnail", "preview"]:
        assert authed.get(f"/api/media/99999/{route}").status_code == 404


def test_encoder_timeout_cleans_temporary_output(video: tuple[TestClient, int, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid, _ = video
    monkeypatch.setattr(previews, "RENDER_TIMEOUT", 0.000001)
    assert client.get(f"/api/media/{mid}/preview").status_code == 422
    cache = client.app.state.cs.settings.data_dir / "previews"
    assert not list(cache.iterdir())


def test_preview_cannot_read_outside_media_root(authed: TestClient) -> None:
    with authed.app.state.cs.db.connect() as conn:
        conn.execute(
            "INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
            "VALUES(0, '../../etc/passwd', 'escape', 'video', 'video/mp4', 1, 0, 0)"
        )
        mid = conn.execute("SELECT id FROM media WHERE title='escape'").fetchone()[0]
    for route in ["thumbnail", "preview"]:
        assert authed.get(f"/api/media/{mid}/{route}").status_code == 404
