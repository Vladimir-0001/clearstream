"""Opt-in desk check of one web player crossing three episode boundaries without input.

Playwright supplies five local MP4 targets. No server listener, downloads or external accounts.
"""
from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
from urllib.parse import urlsplit

import pytest

from tests.play_on_browser import ANSWERS, BASE, MEDIA, ROOT

DURATION = 160
MARKER = 137
VIDEO = "#player-dialog video"


def episode(number):
    title = "Coastline"
    info = {"title": title, "kind": "series", "season": 1, "episode": number, "subtitle": f"S1 E{number}"}
    if number < 5:
        target = {"media_id": number + 1, "season": 1, "episode": number + 1}
        info["next"] = {**target, "title": title, "episode_title": f"Chapter {number + 1}"}
        info["next_status"] = {**target, "state": "ready"}
    media = f"/api/media/{number}"
    return {
        media: {**MEDIA, "id": number, "title": title, "rel_path": f"Coastline.S01E{number:02d}.mp4"},
        media + "/display": info,
        media + "/subtitles": [],
        media + "/playback-info": {**ANSWERS["/api/media/42/playback-info"], "duration": DURATION},
        media + "/credits": {"start": MARKER, "duration": DURATION},
        f"/api/playback/{number}": {"position": 0, "duration": DURATION, "updated_at": 1},
    }


def test_three_automatic_transitions_then_consent(authed, tmp_path):
    pw = pytest.importorskip("playwright.async_api")
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    ffmpeg = shutil.which("ffmpeg")
    if not chrome or not ffmpeg:
        pytest.skip("needs Chrome with H.264 and ffmpeg with libx264")
    clip = tmp_path / "coast.mp4"
    subprocess.run([ffmpeg, "-v", "error", "-nostdin", "-f", "lavfi", "-i", "testsrc2=s=96x54:r=8",  # noqa: S603
                    "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", str(DURATION), "-threads", "1",
                    "-c:v", "libx264", "-g", "8", "-bf", "0", "-c:a", "aac", "-movflags", "+faststart", str(clip)],
                   check=True, timeout=30)
    movie = clip.read_bytes()
    answers = {k: v for k, v in ANSWERS.items() if "/42" not in k}
    answers["/api/auth/session"] = authed.get("/api/auth/session").json()
    for n in range(1, 6):
        answers.update(episode(n))
    errors = []
    root = ROOT / "app/static"

    async def respond(route):
        request = route.request
        url = urlsplit(request.url)
        if url.scheme != "https" or url.netloc != "static.invalid":
            return await route.abort()
        path = url.path
        if path.startswith("/api/torrents"):
            errors.append("unexpected download request")
            return await route.abort()
        if re.fullmatch(r"/api/media/[1-5]/stream", path):
            match = re.fullmatch(r"bytes=(\d+)-(\d*)", request.headers.get("range", ""))
            if not match:
                return await route.fulfill(body=movie, content_type="video/mp4", headers={"Accept-Ranges": "bytes"})
            lo, hi = int(match[1]), min(int(match[2] or len(movie)), len(movie) - 1)
            return await route.fulfill(status=206, body=movie[lo:hi + 1], content_type="video/mp4",
                                       headers={"Accept-Ranges": "bytes", "Content-Range": f"bytes {lo}-{hi}/{len(movie)}"})
        if path.startswith("/api/"):
            if request.method != "GET":
                return await route.fulfill(status=204)
            return await route.fulfill(json=answers.get(path, {}))
        asset = (root / (path.removeprefix("/").removeprefix("static/") or "index.html")).resolve()
        if asset.is_relative_to(root) and asset.is_file():
            return await route.fulfill(path=asset)
        return await route.fulfill(status=404)

    async def run(browser):
        page = await browser.new_page(reduced_motion="reduce", service_workers="block")
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        await page.route("**/*", respond)
        # Observe actual playing events. A request for warmed media does not count as a start.
        await page.add_init_script("""window.starts = [];
          window.lastFrameTime = {};
          document.addEventListener('timeupdate', e => {
            if (e.target.matches('#player-dialog video') && e.target.currentSrc) {
              const key = new URL(e.target.currentSrc).pathname;
              window.lastFrameTime[key] = Math.max(window.lastFrameTime[key] || 0, e.target.currentTime);
            }
          }, true);
          document.addEventListener('playing', e => {
            if (e.target.matches('#player-dialog video')) {
              const source = new URL(e.target.currentSrc).pathname;
              if (window.starts.at(-1) !== source) window.starts.push(source);
            }
          }, true);""")
        await page.goto(BASE + "/#/watch/1", wait_until="domcontentloaded")
        await page.locator(".player-big").click()
        video = page.locator(VIDEO)
        card = page.locator(".player-upnext")
        order = []
        for n in range(1, 6):
            path = f"/api/media/{n}/stream"
            order.append(path)
            await page.wait_for_function("""([sel, path]) => {
              const v = document.querySelector(sel);
              return v?.currentSrc && new URL(v.currentSrc).pathname === path && v.currentTime > .3 &&
                !v.paused && !v.seeking && v.readyState >= 3 && v.videoWidth > 0;
            }""", arg=[VIDEO, path], timeout=30000)
            start, count = await video.evaluate("""v => {
              const q = v.getVideoPlaybackQuality();
              return [v.currentTime, q.totalVideoFrames - q.droppedVideoFrames];
            }""")
            assert start < 5, (n, start)
            await page.wait_for_function("""([sel, path, t, frames]) => {
              const v = document.querySelector(sel);
              if (!v?.currentSrc || v.paused || v.seeking || new URL(v.currentSrc).pathname !== path) return false;
              const q = v.getVideoPlaybackQuality();
              return v.currentTime >= t + 2 && q.totalVideoFrames - q.droppedVideoFrames >= frames + 4;
            }""", arg=[VIDEO, path, start, count], timeout=10000)
            assert await page.evaluate("window.starts") == order
            if 2 <= n <= 4:
                previous = await page.evaluate("path => window.lastFrameTime[path]", order[-2])
                assert MARKER + 14 <= previous < DURATION - 1, (n, previous)
                print(f"E{n - 1} last video time {previous:.2f} s")
            print(f"E{n} moving from {start:.2f} s for at least 2 s")
            if n == 5:
                break
            # No tap/key on the player between episodes. Skip only the middle of the clip.
            await video.evaluate("(v, t) => { v.currentTime = t; }", MARKER - 2)
            await card.wait_for(state="visible", timeout=12000)
            at = await video.evaluate("v => v.currentTime")
            assert MARKER <= at < MARKER + 3, (n, at)
            assert f"S1 E{n + 1}" in await card.locator(".upnext-title").inner_text()
            label = await card.locator(".upnext-label").text_content()
            if n < 4:
                assert label == "Up next", (n, label)
                continue
            assert label == "Still watching?", label
            await page.locator(".player-end-next").wait_for(state="visible", timeout=30000)
            assert await video.evaluate("v => v.ended && v.paused")
            assert await page.evaluate("window.starts") == order
            assert await page.locator(".player-end-next").text_content() == "Still watching?"
            print("E4 reached its end and held for confirmation")
            await page.locator(".player-end-go").click()
        assert not errors, errors

    async def go():
        async with pw.async_playwright() as driver:
            browser = await driver.chromium.launch(executable_path=chrome, args=["--disable-gpu",
                "--autoplay-policy=no-user-gesture-required"])
            try:
                await run(browser)
            finally:
                await browser.close()

    asyncio.run(go())
