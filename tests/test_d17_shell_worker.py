"""Day 17 (docs/FRONTEND-PERFORMANCE.md "Day 17: the iPhone app's return"): the app-shell service worker at /sw.js, the
Home Screen app's manifest and its startup images. The worker's own rules run in tests/d17_relaunch.cjs."""
from __future__ import annotations

import json
import re
import struct

from fastapi.testclient import TestClient

from app.main import STATIC_DIR


def _list(body: str, name: str) -> list[str]:
    return json.loads(re.search(rf"^const {name} ?= ?(\[.*\]);$", body, re.M)[1])  # day 27: served tight


def test_the_worker_is_served_at_the_root_with_this_build_and_its_shell(client: TestClient) -> None:
    worker = client.get("/sw.js")
    assert worker.status_code == 200
    assert worker.headers["content-type"].startswith("text/javascript")
    assert worker.headers["cache-control"] == "no-cache"  # the browser's update check always sees a deploy
    body = worker.text
    assert "__BUILD__" not in body and "/*__PRECACHE__*/" not in body and "/*__ASSETS__*/" not in body
    shell = client.get("/")
    build = shell.headers["etag"].strip('"').removesuffix("-br").removesuffix("-gzip")
    assert re.search(r'^const BUILD ?= ?"([0-9a-f]{20})";$', body, re.M)[1] == build
    precache, assets = _list(body, "PRECACHE"), _list(body, "ASSETS")
    # The first screen: the page and exactly the files the page names (its stylesheets, boot.js, app.js, the font).
    named = set(re.findall(r'(?:href|src)="(/static/[^"]+\?v=[^"]+)"', shell.text))
    assert precache[0] == "/" and set(precache[1:]) <= named
    assert {u for u in named if re.search(r"/(base|styles)\.css|/(boot|app)\.js|InterLatin\.woff2", u)} <= set(precache)
    for url in precache[1:] + assets:
        answer = client.get(url)
        assert answer.status_code == 200, url
        assert answer.headers["cache-control"] == "public, max-age=31536000, immutable", url
    # Nothing signed-in, no media, nothing unversioned.
    assert all(u.startswith("/static/") and "?v=" in u for u in assets)
    assert not any("/api/" in u or "apple-touch-icon" in u for u in precache + assets)
    # Day 18 (docs/SECURITY.md "Day 18"): nor the manifest or the startup images, which iOS reads at icon-add time.
    assert not any("manifest.webmanifest" in u or "/launch/" in u for u in precache + assets)


def test_the_page_s_rollback_check_of_the_worker_is_a_304(client: TestClient) -> None:
    # Day 17 review fixes (docs/FRONTEND-PERFORMANCE.md "Rollback"): the Home Screen app asks for /sw.js on every
    # launch (registerShellWorker); only a 404 or 410 (a server from before day 17) removes the worker, and on this
    # server the question costs a 304 with no body. The worker itself asks with cache "no-store": a full 200.
    first = client.get("/sw.js")
    again = client.get("/sw.js", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304 and not again.content
    assert client.get("/sw.js", headers={"Cache-Control": "no-store"}).status_code == 200


def test_the_worker_changes_with_every_bundled_file(client: TestClient) -> None:
    from app.assets import Assets, Shell, ShellWorker

    template = (STATIC_DIR / "sw.js").read_text()
    assets = Assets(STATIC_DIR)
    one = ShellWorker(template, Shell(assets.version_urls((STATIC_DIR / "index.html").read_text())), assets)
    other = ShellWorker(template, Shell(assets.version_urls((STATIC_DIR / "index.html").read_text() + "\n")), assets)
    assert one.version != other.version  # a new shell is a new worker: the browser installs it


def test_the_stored_page_s_policy_has_no_nonce_and_is_the_same_for_every_answer(client: TestClient) -> None:
    # Day 17 review fixes (docs/FRONTEND-PERFORMANCE.md "Day 17 review fixes"): the worker replays the headers it stored
    # for "/". A per-answer nonce would then block every script of a relaunch; the policy has none, names scripts by
    # origin only, and is the same for each answer (a 304's too), so only a restart with other sources changes it (the
    # worker then stores the new answer: tests/d17_relaunch.cjs).
    first, second = client.get("/"), client.get("/")
    csp = first.headers["content-security-policy"]
    assert "nonce-" not in csp and "'strict-dynamic'" not in csp
    assert re.search(r"(^|; )script-src 'self'(;|$)", csp)
    assert second.headers["content-security-policy"] == csp
    again = client.get("/", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304 and again.headers["content-security-policy"] == csp
    assert "set-cookie" not in first.headers  # nothing signed-in is stored with the shell


def test_every_versioned_file_the_shell_may_ask_for_is_in_the_worker_s_build(client: TestClient) -> None:
    # Day 17 review fixes: install keeps all of them (hls.js, the rarer fonts), so a page of this build never fetches
    # one after a newer build is live; the server answers any "?v=" with its current file.
    assets = set(_list(client.get("/sw.js").text, "ASSETS"))
    shell = client.get("/").text
    # Every versioned URL the page's scripts and stylesheets ask for, as served (hls.js in app.js, the fonts in base.css).
    later = set()
    for url in re.findall(r'(?:href|src)="(/static/[^"]+\.(?:js|css)\?v=[^"]+)"', shell):
        later |= set(re.findall(r"/static/[^\"'()\s`]+\?v=[\w.-]+", client.get(url).text))
    assert {u for u in later if "hls.light" in u} and {u for u in later if "InterSymbols" in u}
    assert later <= assets, later - assets
    stale = client.get("/static/vendor/hls.light.min.js?v=0123456789abcdef0123")
    assert stale.status_code == 200 and stale.headers["cache-control"] == "no-cache"  # the current file, old URL
    assert stale.headers["etag"].strip('"').split("-")[0] != "0123456789abcdef0123"  # its ETag says which it is


def _png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


def test_the_home_screen_app_starts_on_the_brand_not_black(client: TestClient) -> None:
    shell = client.get("/").text
    manifest = client.get("/static/manifest.webmanifest")
    assert manifest.status_code == 200 and manifest.headers["content-type"].startswith("application/manifest+json")
    data = manifest.json()
    bg = re.search(r"--bg:\s*(#[0-9a-f]{6})", (STATIC_DIR / "base.css").read_text())[1]
    assert data["display"] == "standalone" and data["start_url"] == "/" and data["scope"] == "/"
    assert data["background_color"] == data["theme_color"] == bg
    assert "icons" not in data  # desktop Chrome then offers no install: browser tabs are unchanged
    links = re.findall(r'<link rel="apple-touch-startup-image" href="([^"]+)" media="([^"]+)" />', shell)
    assert len(links) >= 10
    for href, media in links:
        w, h = (int(x) for x in re.search(r"device-width: (\d+)px\) and \(device-height: (\d+)px", media).groups())
        ratio = int(re.search(r"pixel-ratio: (\d)", media)[1])
        image = client.get(href)
        assert image.status_code == 200 and image.headers["content-type"] == "image/png", href
        assert _png_size(image.content) == (w * ratio, h * ratio), href
    assert 'rel="manifest"' in shell
    # The TV app is its own page: no manifest, no startup images, no worker.
    tv = (STATIC_DIR.parent.parent / "apps" / "tv-web" / "www" / "index.html").read_text()
    assert "manifest" not in tv and "apple-touch-startup-image" not in tv and "sw.js" not in tv


def test_the_worker_says_vary_once(client: TestClient) -> None:
    """Day 18 (pentest cycle 18 nit): the gzip middleware encoded /sw.js again and sent Vary: Accept-Encoding twice."""
    worker = client.get("/sw.js", headers={"Accept-Encoding": "gzip, br"})
    vary = [v.strip().lower() for v in worker.headers.get("vary", "").split(",") if v.strip()]
    assert worker.status_code == 200 and vary.count("accept-encoding") == 1, worker.headers.get("vary")
