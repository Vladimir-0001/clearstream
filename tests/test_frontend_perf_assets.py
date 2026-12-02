"""Frontend-perf: pre-compressed UI assets, no gzip on fonts, and an ETag on the HTML shell."""
from __future__ import annotations

import gzip
import re

import pytest
from fastapi.testclient import TestClient

from app import assets as assets_module
from app.assets import Assets, accepted, encodings, matches
from app.main import STATIC_DIR


def _asset_urls(client: TestClient) -> dict[str, str]:
    shell = client.get("/").text
    return {re.sub(r"\?.*", "", u).removeprefix("/static/"): u for u in re.findall(r'(?:href|src)="(/static/[^"]+)"', shell)}


def test_text_assets_are_served_precompressed_with_vary_and_per_encoding_etags(client: TestClient) -> None:
    urls = _asset_urls(client)
    raw = Assets(STATIC_DIR).bodies["app.js"]
    response = client.get(urls["app.js"], headers={"Accept-Encoding": "gzip"})
    assert response.headers["content-encoding"] == "gzip"
    assert response.headers["vary"] == "Accept-Encoding"
    assert response.headers["etag"].endswith('-gzip"')
    assert int(response.headers["content-length"]) < len(raw) / 3
    assert response.content == raw  # httpx decodes it: the stored gzip body is the asset
    plain = client.get(urls["app.js"], headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers and plain.content == raw
    refused = client.get(urls["app.js"], headers={"Accept-Encoding": "gzip;q=0"})
    assert "content-encoding" not in refused.headers
    # A validator from either representation revalidates.
    for tag in (response.headers["etag"], plain.headers["etag"]):
        assert client.get(urls["app.js"], headers={"If-None-Match": tag}).status_code == 304
    assert "boot.js" in urls


def test_brotli_is_preferred_when_installed(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    if assets_module.brotli is None:
        pytest.skip("brotli is optional and not installed here")
    urls = _asset_urls(client)
    response = client.get(urls["styles.css"], headers={"Accept-Encoding": "gzip, deflate, br"})
    assert response.headers["content-encoding"] == "br"


def test_fonts_and_images_are_never_gzipped(client: TestClient) -> None:
    urls = _asset_urls(client)
    font = client.get(urls["fonts/InterLatin.woff2"], headers={"Accept-Encoding": "gzip, br"})
    assert "content-encoding" not in font.headers
    assert int(font.headers["content-length"]) == (STATIC_DIR / "fonts/InterLatin.woff2").stat().st_size
    icon = client.get(urls["apple-touch-icon.png"], headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in icon.headers


def test_shell_is_precompressed_and_revalidates_with_an_etag(client: TestClient) -> None:
    first = client.get("/", headers={"Accept-Encoding": "gzip"})
    assert first.status_code == 200
    assert first.headers["content-encoding"] == "gzip"
    assert first.headers["cache-control"] == "no-cache"
    assert first.headers["content-type"].startswith("text/html")
    assert "content-security-policy" in first.headers
    again = client.get("/", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304 and again.content == b""
    assert client.get("/", headers={"If-None-Match": '"stale"'}).status_code == 200


def test_encoding_helpers() -> None:
    assert accepted("gzip, deflate, br;q=0.5") == {"gzip", "deflate", "br"}
    assert accepted("br;q=0, gzip") == {"gzip"}
    assert matches('W/"abc-gzip"', "abc") and matches('"x", "abc-br"', "abc") and matches("*", "abc")
    assert not matches('"abcd"', "abc")
    body = b"x" * 5000
    assert gzip.decompress(encodings(body)["gzip"]) == body
    assert encodings(b"\x00") == {}  # compression that doesn't help is dropped
