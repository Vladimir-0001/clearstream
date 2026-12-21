"""Play on across three actual players, with a local ASGI broker and a synthetic film.

No network listener, real accounts, downloads or TVs. Only /api/screens goes through the
test app. Each browser context has its own page identity, storage and media clock.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://static.invalid"
MEDIA = {"id": 42, "title": "Clock", "rel_path": "Clock.mp4", "kind": "video", "size": 100000, "mime": "video/mp4", "mtime": 1}
ANSWERS = {
    "/api/library": {"items": [], "total": 0, "page": 1, "page_size": 24},
    "/api/entertainment/recommendations": {"hero": None, "rows": [], "for_you": [], "explore": []},
    "/api/entertainment/catalog": {"items": []},
    "/api/entertainment/watchlist": [],
    "/api/auth/tv/people": {"people": [{"id": 1, "name": "admin", "current": True}]},
    "/api/follows": [], "/api/follows/new": [], "/api/playback": [], "/api/playback/next-up": [],
    "/api/media/42": MEDIA, "/api/media/42/subtitles": [],
    "/api/media/42/display": {"kind": "movie", "title": "Clock"},
    "/api/media/42/playback-info": {
        "mode": "direct", "duration": 90, "video": {"codec": "h264"},
        "audio": [{"codec": "aac", "channels": 1}], "convertible": True,
    },
    # Deliberately stale. Both moves must start at the sending player's actual second.
    "/api/playback/42": {"position": 12, "duration": 90, "updated_at": 1},
}


def film(folder: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("needs ffmpeg")
    # A real, seekable, 90-second clock. TV uses a VOD playlist, the web players use MP4.
    subprocess.run([ffmpeg, "-v", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc2=s=80x48:r=5",  # noqa: S603
                    "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", "90", "-threads", "1",
                    "-c:v", "libx264", "-g", "10", "-bf", "0", "-c:a", "aac", "-movflags", "+faststart",
                    "film.mp4"], check=True, cwd=folder, timeout=15)
    subprocess.run([ffmpeg, "-v", "error", "-nostdin", "-i", "film.mp4", "-c", "copy", "-f", "hls",  # noqa: S603
                    "-hls_time", "4", "-hls_playlist_type", "vod", "-hls_segment_type", "fmp4",
                    "index.m3u8"], check=True, cwd=folder, timeout=15)


def test_play_on_phone_remote_pull_and_tv_handoff(authed, tmp_path):
    """A phone controls a computer, brings the film here, then sends it to the chosen TV."""
    pytest.importorskip("playwright.async_api")
    from playwright.async_api import async_playwright

    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        pytest.skip("needs Chrome with H.264 playback")
    film(tmp_path)
    movie = (tmp_path / "film.mp4").read_bytes()
    session = authed.get("/api/auth/session").json()
    errors, starts, actions = [], [], []
    tv_listening = asyncio.Event()

    async def respond(route):
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != "static.invalid":
            return await route.abort()
        path = url.path
        if path == "/api/screens":
            data = request.post_data_json
            if data["action"] == "listen" and data.get("tv"):
                tv_listening.set()
            headers = {"X-CSRF-Token": request.headers.get("x-csrf-token", ""), "User-Agent": request.headers["user-agent"]}
            response = await asyncio.to_thread(authed.request, request.method, path, json=data, headers=headers)
            actions.append((data["action"], response.status_code))
            return await route.fulfill(status=response.status_code, body=response.content, content_type="application/json")
        if path == "/api/auth/session":
            return await route.fulfill(json=session)
        if path == "/api/media/42/stream":
            match = re.fullmatch(r"bytes=(\d+)-(\d*)", request.headers.get("range", ""))
            if not match:
                return await route.fulfill(body=movie, content_type="video/mp4", headers={"Accept-Ranges": "bytes"})
            lo, hi = int(match[1]), min(int(match[2] or len(movie)), len(movie) - 1)
            return await route.fulfill(status=206, body=movie[lo:hi + 1], content_type="video/mp4",
                                       headers={"Content-Range": f"bytes {lo}-{hi}/{len(movie)}", "Accept-Ranges": "bytes"})
        if path == "/api/media/42/hls":
            starts.append(float(parse_qs(url.query)["start"][0]))
            return await route.fulfill(json={"session": "test", "playlist": "/kit/index.m3u8", "start": 0, "timeline": "vod"})
        if path.startswith("/api/"):
            if request.method != "GET":
                return await route.fulfill(status=204)
            if path in ANSWERS:
                return await route.fulfill(json=ANSWERS[path])
            return await route.fulfill(status=404, json={"detail": "No fixture"})
        for prefix, root in (("/kit/", tmp_path), ("/tv/", ROOT / "apps/tv-web/www"), ("/", ROOT / "app/static")):
            if path.startswith(prefix):
                name = path.removeprefix(prefix).removeprefix("static/") or "index.html"
                asset = (root / name).resolve()
                if asset.is_relative_to(root) and asset.is_file():
                    return await route.fulfill(path=asset)
                break
        return await route.fulfill(status=404)

    async def run(browser):
        async def screen(ua, width, suffix, *, touch=False):
            page = await browser.new_page(user_agent=ua, viewport={"width": width, "height": 844},
                                          has_touch=touch, reduced_motion="reduce", service_workers="block")
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" and not m.text.startswith("Failed to load resource:") else None)
            await page.route("**/*", respond)
            if suffix == "/tv/":
                await page.add_init_script("localStorage.setItem('cs-tv:who', JSON.stringify({user:'admin',at:Date.now()}))")
            await page.goto(BASE + suffix, wait_until="domcontentloaded")
            return page

        laptop = await screen("Mozilla/5.0 (X11; Linux x86_64) Chrome/130", 1280, "/#/watch/42")
        video = "#player-dialog video"
        # A watch URL restores the saved point and deliberately holds there until Play.
        await laptop.wait_for_function(
            "s => {const v = document.querySelector(s); return v?.paused && Math.abs(v.currentTime - 12) < 1}", arg=video,
        )
        await laptop.locator(".player-big").click()
        await laptop.wait_for_function(
            "s => {const v = document.querySelector(s); return v && !v.paused && v.currentTime > 12.25}", arg=video,
        )
        await laptop.locator(video).first.evaluate("v => {v.currentTime = 32}")
        await laptop.wait_for_function("s => document.querySelector(s)?.currentTime > 32.1", arg=video)
        phone = await screen("Mozilla/5.0 (iPhone) Safari/605", 390, "/#/home", touch=True)
        await phone.locator(".avatar-btn").click()
        await phone.locator("#menu-screens").click()
        picker = phone.locator("#screens-dialog[open]")
        await picker.locator('[data-act="pause"]').click()
        await laptop.wait_for_function("s => document.querySelector(s)?.paused", arg=video)
        assert await picker.evaluate("d => d.scrollWidth <= d.clientWidth && d.getBoundingClientRect().right <= innerWidth")
        paused = await laptop.locator(video).first.evaluate("v => v.currentTime")
        await picker.locator('[data-act="back"]').click()
        await laptop.wait_for_function("t => Math.abs(document.querySelector('#player-dialog video').currentTime - t) < 1", arg=paused - 10)
        await picker.locator('[data-act="forward"]').click()
        await laptop.wait_for_function("t => Math.abs(document.querySelector('#player-dialog video').currentTime - t) < 1", arg=paused)
        await picker.locator('[data-act="resume"]').click()
        await laptop.wait_for_function("t => document.querySelector('#player-dialog video').currentTime > t", arg=paused)
        await picker.locator('[data-act="here"]').click()
        await phone.wait_for_function("s => document.querySelector(s)?.currentTime > 30", arg=video)
        source = await laptop.locator(video).first.evaluate("v => ({paused:v.paused, at:v.currentTime})")
        assert source["paused"]
        assert abs(await phone.locator(video).first.evaluate("v => v.currentTime") - source["at"]) < 3

        tv = await screen("Mozilla/5.0 (SMART-TV; Tizen)", 1920, "/tv/")
        await tv.locator(".screen.home.active").wait_for()
        # The receiver waits until after first paint before registering with the server.
        await asyncio.wait_for(tv_listening.wait(), timeout=25)
        # The TV boots long enough for the playing phone to hide its controls. A touch on
        # the picture wakes them. A forced click would hide a genuinely obstructed button.
        button = phone.get_by_role("button", name="Options", exact=True)
        if await button.evaluate("b => getComputedStyle(b).pointerEvents === 'none'"):
            await phone.locator(video).first.tap()
        await button.tap()
        await phone.get_by_role("menuitem", name="Cast to screen").tap()
        assert not await phone.locator(video).first.evaluate("v => v.paused"), "waking the controls paused playback"
        row = picker.locator(".screen-row").filter(has_text=re.compile("TV", re.I))
        await row.locator('[data-act="open"]').click()
        await tv.wait_for_function("() => [...document.querySelectorAll('video')].some(v => !v.paused && v.currentTime > 30)")
        assert len(starts) == 1 and starts[0] > 30
        # A successful play() at the right seek target is not proof the TV decoded a picture.
        await tv.wait_for_function(
            "s => [...document.querySelectorAll('video')].some(v => v.readyState >= 2 && v.currentTime > s + 0.5)",
            arg=starts[0],
        )
        await phone.wait_for_selector("#player-dialog[open]", state="detached")
        assert await phone.locator("#player-dialog video").count() == 0
        await row.locator('[data-act="pause"]').click()
        await tv.wait_for_function("() => [...document.querySelectorAll('video')].every(v => v.paused)")
        await row.locator('[data-act="resume"]').click()
        await tv.wait_for_function("() => [...document.querySelectorAll('video')].some(v => !v.paused && v.currentTime > 30)")
        assert await phone.locator("#player-dialog video").count() == 0
        assert not errors, errors
        assert all(status == 200 for _, status in actions), actions
        assert {"back", "forward", "pause", "resume", "open", "ack"} <= {a for a, _ in actions}

    async def go():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(executable_path=chrome, args=["--autoplay-policy=no-user-gesture-required", "--disable-gpu"])
            try:
                await run(browser)
            finally:
                await browser.close()

    asyncio.run(go())
