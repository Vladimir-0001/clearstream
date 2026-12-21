"""Opt-in touch regression for Episodes, Lock and Cast inside Options."""

import shutil
from urllib.parse import urlsplit

import pytest

from tests.play_on_browser import ANSWERS, BASE, ROOT, film


@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_episode_screen_targets(authed, tmp_path, engine):
    pw = pytest.importorskip("playwright.sync_api")
    film(tmp_path)
    session = authed.get("/api/auth/session").json()
    answers = {**ANSWERS, "/api/auth/session": session, "/api/media/42/display": {
        "kind": "series", "title_id": "tt0000002", "season": 5, "episode": 8,
        "title": "Northbound", "subtitle": "S5 E8 · Crossing the river at the end of the valley",
    }}
    root = ROOT / "app/static"
    errors = []

    def respond(route):
        req = route.request
        url = urlsplit(req.url)
        path = url.path
        if url.netloc != "static.invalid":
            return route.abort()
        if path == "/api/screens":
            return route.fulfill(json={"screens": []})
        if path == "/api/media/42/stream":
            return route.fulfill(path=tmp_path / "film.mp4", content_type="video/mp4")
        if path.startswith("/api/"):
            if req.method != "GET":
                return route.fulfill(status=204)
            if path in answers:
                return route.fulfill(json=answers[path])
            return route.fulfill(status=404, json={"detail": "No fixture"})
        asset = (root / (path.removeprefix("/").removeprefix("static/") or "index.html")).resolve()
        if asset.is_relative_to(root) and asset.is_file():
            return route.fulfill(path=asset)
        return route.fulfill(status=404)

    with pw.sync_playwright() as driver:
        chrome = shutil.which("google-chrome") or shutil.which("chromium")
        browser = getattr(driver, engine).launch(executable_path=chrome if engine == "chromium" else None)
        page = browser.new_page(viewport={"width": 956, "height": 440}, is_mobile=True,
                                has_touch=True, reduced_motion="reduce", service_workers="block")
        page.set_default_timeout(20000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error"
                and not msg.text.startswith("Failed to load resource:") else None)
        page.route("**/*", respond)
        page.goto(BASE + "/#/watch/42", wait_until="domcontentloaded")
        page.wait_for_selector('.player-head [aria-label="Episodes"]')
        page.wait_for_selector(".player-advanced #player-screens:not([hidden])", state="attached")
        assert not page.locator(".player-head #player-screens").count()
        for width, height in [(956, 440), (390, 844), (320, 568), (844, 390)]:
            page.set_viewport_size({"width": width, "height": height})
            # Match an iPhone safe inset, then rotate back. Wait for ResizeObserver.
            boxes = page.evaluate("""async w => {
              const head = document.querySelector('.player-head');
              head.style.paddingRight = w > 700 ? '62px' : '';
              await document.fonts.ready;
              await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
              return ['[aria-label="Episodes"]','.player-lock'].map(sel => {
                const b = head.querySelector(sel), r = b.getBoundingClientRect();
                const hit = document.elementFromPoint(r.x+r.width/2, r.y+r.height/2);
                return [sel, r.x, r.right, r.width, r.height, b.contains(hit)];
              });
            }""", width)
            for _, left, right, w, h, hit in boxes:
                assert hit and min(w, h) >= 44 and 0 <= left < right <= width, (width, boxes)
            assert boxes[0][2] + 7 <= boxes[1][1], boxes
            if width > 700:
                assert boxes[1][2] <= width - 62
            page.get_by_role("button", name="Options", exact=True).tap()
            cast = page.get_by_role("menuitem", name="Cast to screen")
            assert cast.bounding_box()["height"] >= 44
            cast.tap()
            page.wait_for_selector("#screens-dialog[open]")
            assert page.locator(".player-advanced").is_hidden()
            assert page.locator("#screens-dialog").evaluate("d => d.scrollWidth <= d.clientWidth")
            page.locator("#screens-dialog[open] .dialog-close").tap()
            page.locator(".player-lock").tap()
            page.wait_for_selector("#player-dialog.is-locked")
            page.touchscreen.tap(width // 2, height // 2)
            page.locator(".player-unlock").tap()
            page.wait_for_selector("#player-dialog:not(.is-locked)")
        assert not errors, errors
        browser.close()
