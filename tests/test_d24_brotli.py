"""Day 24: Brotli is in the image (requirements.txt), so /static/, the shell, /sw.js and the TV app's /tv/ send a Brotli
body to a browser that accepts one (docs/FRONTEND-PERFORMANCE.md "Day 24: Brotli")."""
from __future__ import annotations

import os
import re
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main
from app import assets as assets_module
from app.assets import Assets, encodings
from app.config import Settings
from app.main import STATIC_DIR

BROWSER = "gzip, deflate, br, zstd"  # what Chrome and Safari send over HTTPS


def real_brotli():
    """The brotli module. CI installs requirements.txt, so there a missing one fails; a bare local venv skips."""
    if assets_module.brotli is None:
        if os.environ.get("CI") or os.environ.get("CLEARSTREAM_CI_LIKE"):
            pytest.fail("brotli is a runtime dependency (requirements.txt) and is not installed")
        pytest.skip("brotli is not installed in this venv (pip install -r requirements.txt)")
    return assets_module.brotli


class FakeBrotli:
    """brotli.compress with its full signature, recording the quality asked for."""

    def __init__(self) -> None:
        self.qualities: list[int] = []

    def compress(self, string, mode=0, quality=11, lgwin=22, lgblock=0) -> bytes:
        self.qualities.append(quality)
        return b"br:" + string[:8]


def test_brotli_is_pinned_with_its_hash_for_the_image() -> None:
    root = Path(__file__).resolve().parent.parent
    assert "brotli==1.2.1" in (root / "requirements.txt").read_text().splitlines()
    lock = (root / "requirements.lock").read_text()
    # The CPython 3.12 manylinux x86_64 wheel's SHA-256 (PyPI's, checked against pip download on 2026-11-26).
    wheel = "4b9dd0173ca5e01d1eb307d3c184fe8c09bdc168ede560889b1018d216d38c61"
    assert re.search(rf"^brotli==1\.2\.1 \\\n    --hash=sha256:{wheel}( \\|$)", lock, re.M)
    # Day 31: the manylinux aarch64 wheel's beside it, so a Raspberry Pi or Jetson NAS builds the image (PyPI's digest).
    arm = "875975f91870682cca4371260522ad3f22d636e845b5c5355c52bc045c0f75c8"
    assert re.search(rf"^    --hash=sha256:{wheel} \\\n    --hash=sha256:{arm}$", lock, re.M)


def test_brotli_is_encoded_at_quality_10(monkeypatch: pytest.MonkeyPatch) -> None:
    # Level 11 took 1.5 s of every start for ~2 % less than 10 (docs/FRONTEND-PERFORMANCE.md "Day 24: Brotli").
    fake = FakeBrotli()
    monkeypatch.setattr(assets_module, "brotli", fake)
    monkeypatch.setattr(assets_module, "_ENCODED", {})
    body = b"function x() { return 1; }\n" * 200
    assert encodings(body)["br"] == b"br:" + body[:8]
    assert fake.qualities == [10] == [assets_module.BROTLI_QUALITY]


# The worker and the TV app answer the store app differently (app/playeronly.py), so a cache keeps the two apart.
PER_APP = "Accept-Encoding, User-Agent"


def test_every_static_text_file_the_shell_names_is_sent_as_brotli(client: TestClient) -> None:
    brotli = real_brotli()
    assets = Assets(STATIC_DIR)
    shell = client.get("/", headers={"Accept-Encoding": BROWSER})
    assert shell.headers["content-encoding"] == "br" and shell.headers["etag"].endswith('-br"')
    worker = client.get("/sw.js", headers={"Accept-Encoding": BROWSER})
    assert worker.headers["content-encoding"] == "br" and worker.headers["vary"] == PER_APP
    urls = set(re.findall(r'(?:href|src)="(/static/[^"]+)"', shell.text))
    urls.add(assets.url("vendor/hls.light.min.js"))  # app.js loads it at the first play
    texts = [u for u in urls if u.split("?")[0].endswith(assets_module.COMPRESSIBLE)]
    assert {"app.js", "styles.css", "base.css", "boot.js"} <= {u.split("?")[0].rsplit("/", 1)[1] for u in texts}
    for url in texts:
        name = url.split("?")[0].removeprefix("/static/")
        response = client.get(url, headers={"Accept-Encoding": BROWSER})
        assert response.headers["content-encoding"] == "br", name
        assert response.headers["vary"] == "Accept-Encoding", name
        assert response.headers["etag"] == f'"{assets.versions[name]}-br"', name
        assert response.content == assets.bodies[name], name  # httpx decodes it: the stored body is the file
        assert int(response.headers["content-length"]) == len(brotli.compress(assets.bodies[name], quality=10)), name
        # Smaller than gzip, and a validator from either representation revalidates.
        assert len(assets.variants[name]["br"]) < len(assets.variants[name]["gzip"]), name
        gz = client.get(url, headers={"Accept-Encoding": "gzip"})
        assert gz.headers["content-encoding"] == "gzip", name
        for tag in (response.headers["etag"], gz.headers["etag"]):
            again = client.get(url, headers={"Accept-Encoding": BROWSER, "If-None-Match": tag})
            assert again.status_code == 304 and again.content == b"", name


def test_the_tv_app_is_sent_as_brotli_and_gzip_with_one_vary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_client: Callable[[Settings], TestClient], settings: Settings
) -> None:
    real_brotli()
    www = tmp_path / "www"
    (www / "js").mkdir(parents=True)
    (www / "vendor").mkdir()
    (www / "fonts").mkdir()
    (www / "index.html").write_text("<!doctype html><title>Clearstream TV</title>" + "<p>row</p>\n" * 200)
    source = "".join(f"// why {i}\nfunction go{i}() {{\n    return {i}; // because\n}}\n" for i in range(100))
    (www / "js" / "app.js").write_text(source)
    (www / "vendor" / "x.js").write_text("/*! licence */\n" + "var x=1;\n" * 300)
    (www / "fonts" / "f.woff2").write_bytes(bytes(range(256)) * 8)
    monkeypatch.setattr(app.main, "TV_DIR", www)
    client = make_client(settings)
    stripped = "".join(f"function go{i}(){{\nreturn {i};}}\n" for i in range(100)).encode()  # day 27: tight; 29: "}"

    br = client.get("/tv/js/app.js", headers={"Accept-Encoding": BROWSER})
    assert br.headers["content-encoding"] == "br" and br.content == stripped
    assert br.headers["vary"] == PER_APP and br.headers["etag"].endswith('-br"')
    assert br.headers["cache-control"] == "no-cache" and "javascript" in br.headers["content-type"]
    # The LG and Samsung TVs open http://NAS:8002/tv/; Chromium offers br only over HTTPS, so they get gzip.
    gz = client.get("/tv/js/app.js", headers={"Accept-Encoding": "gzip, deflate"})
    assert gz.headers["content-encoding"] == "gzip" and gz.content == stripped
    assert gz.headers["vary"] == PER_APP and gz.headers["etag"].endswith('-gzip"')
    plain = client.get("/tv/js/app.js", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers and plain.content == stripped
    assert plain.headers.get_list("vary") == [PER_APP]  # the middleware's alone, not twice
    for tag in (br.headers["etag"], gz.headers["etag"], plain.headers["etag"]):
        assert client.get("/tv/js/app.js", headers={"Accept-Encoding": BROWSER, "If-None-Match": tag}).status_code == 304
    # The shell and hls.js (sent as written) are pre-compressed too; a font is sent as it is.
    for url in ("/tv/", "/tv/index.html", "/tv/vendor/x.js"):
        response = client.get(url, headers={"Accept-Encoding": BROWSER})
        assert response.headers["content-encoding"] == "br", url
        assert response.headers["vary"] == PER_APP, url
    assert client.get("/tv/vendor/x.js").content == (www / "vendor" / "x.js").read_bytes()
    font = client.get("/tv/fonts/f.woff2", headers={"Accept-Encoding": BROWSER})
    assert "content-encoding" not in font.headers and font.content == (www / "fonts" / "f.woff2").read_bytes()
    # A new UI on disk is a new body, new compressed bodies and a new ETag at the next load.
    (www / "js" / "app.js").write_text(source.replace("return 7;", "return 77;"))
    fresh = client.get("/tv/js/app.js", headers={"Accept-Encoding": BROWSER, "If-None-Match": br.headers["etag"]})
    assert fresh.status_code == 200 and b"return 77;" in fresh.content
    assert fresh.headers["content-encoding"] == "br" and fresh.headers["etag"] != br.headers["etag"]
