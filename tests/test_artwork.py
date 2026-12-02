"""Same-origin artwork: allowlisted hosts only, resized WebP, fetched once, capped on disk (docs/ARTWORK.md)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import artwork

HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg is not installed")
BACKDROP = "https://images.metahub.space/background/medium/tt1375666/img"


@pytest.fixture(scope="module")
def jpeg(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    if not HAVE_FFMPEG:
        pytest.skip("ffmpeg is not installed")
    out = tmp_path_factory.mktemp("art") / "backdrop.jpg"
    subprocess.run(  # noqa: S603 - fixed encoder arguments and a temporary test file
        [shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1920x1080",
         "-frames:v", "1", "-q:v", "2", "-y", str(out)],
        check=True, capture_output=True, timeout=30,
    )
    return out.read_bytes()


def size_of(data: bytes, tmp_path: Path) -> tuple[int, int]:
    path = tmp_path / "probe.webp"
    path.write_bytes(data)
    probe = subprocess.run(  # noqa: S603 - fixed probe arguments and a temporary test file
        [shutil.which("ffprobe") or "ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "json",
         str(path)], check=True, capture_output=True, timeout=30,
    )
    stream = json.loads(probe.stdout)["streams"][0]
    return stream["width"], stream["height"]


def serve(upstream, data: bytes, path: str = "images.metahub.space/background/medium/tt1375666/img") -> list[int]:
    hits: list[int] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        hits.append(1)
        return httpx.Response(200, content=data, headers={"content-type": "image/jpeg"})

    upstream.routes[path] = handler
    return hits


def fetch(client: TestClient, w: int, url: str = BACKDROP, timeout: float = 30) -> httpx.Response:
    """The art route's answer once the background encode a miss started has finished."""
    deadline = time.monotonic() + timeout
    while True:
        response = client.get("/api/entertainment/art", params={"u": url, "w": w}, follow_redirects=False)
        if response.status_code != 307 or time.monotonic() > deadline:
            return response
        time.sleep(0.05)


def test_only_catalog_image_hosts_are_fetched(authed: TestClient, upstream) -> None:
    for url in ["https://evil.example/a.jpg", "http://images.metahub.space/background/medium/tt1/img",
                "https://user@images.metahub.space/x", "https://images.metahub.space:8443/x",
                "https://127.0.0.1/x", "file:///etc/passwd", "https://images.metahub.space.evil.example/x"]:
        response = authed.get("/api/entertainment/art", params={"u": url, "w": 480})
        assert response.status_code == 400, url
    assert authed.get("/api/entertainment/art", params={"u": BACKDROP, "w": 500}).status_code == 422
    assert not upstream.requests  # nothing left the server for a refused URL


def test_art_needs_a_session(client: TestClient) -> None:
    assert client.get("/api/entertainment/art", params={"u": BACKDROP, "w": 480}).status_code == 401


@needs_ffmpeg
def test_resizes_to_webp_once_and_serves_from_disk(authed: TestClient, upstream, jpeg: bytes, tmp_path: Path) -> None:
    hits = serve(upstream, jpeg)
    fetch(authed, 480)
    small = authed.get("/api/entertainment/art", params={"u": BACKDROP, "w": 480},
                       headers={"Accept-Encoding": "gzip"})
    assert small.status_code == 200
    assert small.headers["content-type"] == "image/webp"
    assert "immutable" in small.headers["cache-control"] and "max-age=31536000" in small.headers["cache-control"]
    assert "content-encoding" not in small.headers  # an image is never gzipped again
    assert small.content[:4] == b"RIFF" and small.content[8:12] == b"WEBP"
    assert size_of(small.content, tmp_path) == (480, 270)
    assert len(small.content) < len(jpeg) / 5
    # Every width was written by the first request; the next widths come from disk.
    large = authed.get("/api/entertainment/art", params={"u": BACKDROP, "w": 1920})
    again = authed.get("/api/entertainment/art", params={"u": BACKDROP, "w": 480})
    assert size_of(large.content, tmp_path) == (1920, 1080)
    assert again.content == small.content
    assert len(hits) == 1
    cache_dir = authed.app.state.cs.settings.data_dir / "cache" / "art"
    assert sorted(p.name.split("-")[1] for p in cache_dir.iterdir()) == ["1280.webp", "1920.webp", "480.webp",
                                                                          "828.webp"]


@needs_ffmpeg
def test_small_sources_are_never_upscaled(authed: TestClient, upstream, tmp_path: Path) -> None:
    out = tmp_path / "small.jpg"
    subprocess.run(  # noqa: S603 - fixed encoder arguments and a temporary test file
        [shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:size=640x360",
         "-frames:v", "1", "-y", str(out)], check=True, capture_output=True, timeout=30,
    )
    serve(upstream, out.read_bytes())
    response = fetch(authed, 1280)
    assert size_of(response.content, tmp_path) == (640, 360)


def test_failures_fall_back_to_the_original_and_are_not_retried(authed: TestClient, upstream) -> None:
    hits = serve(upstream, b"<html>not an image</html>")
    response = authed.get("/api/entertainment/art", params={"u": BACKDROP, "w": 828}, follow_redirects=False)
    assert response.status_code == 307 and response.headers["location"] == BACKDROP
    assert response.headers["cache-control"] == "no-store"
    for _ in range(5):
        response = fetch(authed, 1280, timeout=0.5)
        assert response.status_code == 307 and response.headers["location"] == BACKDROP
    assert len(hits) == 1  # the failure is remembered for a while


def test_redirects_are_rechecked_against_the_allowlist(authed: TestClient, upstream) -> None:
    upstream.routes["images.metahub.space/background/medium/tt1375666/img"] = lambda _r: httpx.Response(
        302, headers={"location": "https://169.254.169.254/latest/meta-data"})
    response = fetch(authed, 480, timeout=1)
    assert response.status_code == 307 and response.headers["location"] == BACKDROP
    assert not any(r.url.host == "169.254.169.254" for r in upstream.requests)


def test_input_format_is_pinned_by_magic_bytes() -> None:
    assert artwork.input_format(b"\xff\xd8\xff\xe0rest") == "jpeg_pipe"
    assert artwork.input_format(b"\x89PNG\r\n\x1a\nrest") == "png_pipe"
    assert artwork.input_format(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "webp_pipe"
    assert artwork.input_format(b"#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:0\nfile:///etc/passwd") is None
    args = artwork.encode_args(Path("/x/src"), "jpeg_pipe", [(480, Path("/x/a.webp"))])
    assert args[args.index("-i") - 1] == "jpeg_pipe" and "-max_pixels" in args


def test_trim_keeps_the_cache_under_its_cap(tmp_path: Path) -> None:
    cache = artwork.ArtCache(httpx.AsyncClient(), tmp_path, max_bytes=1000)
    for i in range(6):
        path = tmp_path / f"{i:032x}-480.webp"
        path.write_bytes(b"x" * 300)
        os.utime(path, (1000 + i, 1000 + i))  # file 0 is the least recently used
    assert cache.trim() == 1200  # 1800 bytes trimmed to at most 80% of the cap, oldest first
    assert sorted(p.name[:32] for p in tmp_path.iterdir()) == [f"{i:032x}" for i in (4, 5)]
    assert cache.trim() == 0
