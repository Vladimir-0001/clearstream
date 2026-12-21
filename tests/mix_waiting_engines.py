"""Desk gate for overlapping Play requests and focus after Escape. No live services.

Run python3 tests/mix_waiting_engines.py [chrome|webkit ...] with Playwright installed.
"""

from __future__ import annotations

import sys
from urllib.parse import parse_qs, urlsplit

import d34_card_glow_engines as base

FIRST, SECOND = "tt8234650", "tt8234651"
PLAY = "#title-dialog[open] .primary-slot button:enabled:not(.is-pending)"
DOWNLOAD = {
    "hash": "b" * 40, "phase": "downloading", "progress": 0.1, "dlspeed": 1024000,
    "stream": {"media": {"id": 10, "size": 200000000}, "fraction": 0.1, "need_bytes": 24000000, "opening": 80, "ready": False},
    "wait": {"stage": "downloading", "connected": True, "peers": 4, "age": 15},
}


class Waiting(base.World):
    def __init__(self, direct):
        super().__init__(base.ROOT / "app/static", {"hero": None, "rows": []}, {})
        self.films = {
            key: {"id": key, "kind": "movie", "title": name, "year": "2020", "genres": [], "episodes": [],
                  "backdrop": None if direct else f"/art/{key}"}
            for key, name in [(FIRST, "First light"), (SECOND, "Second light")]
        }
        self.fetched = False

    def handle(self, route):
        url = urlsplit(route.request.url)
        path, query = url.path, parse_qs(url.query)
        key = path.rsplit("/", 1)[-1]
        if path.startswith("/art/"):
            color = "white" if key == FIRST else "blue"
            svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90"><rect width="160" height="90" fill="{color}"/></svg>'
            return route.fulfill(body=svg, content_type="image/svg+xml")
        if path == "/api/playback/next-up":
            return route.fulfill(json=[])
        if path == "/api/entertainment/catalog":
            items = list(self.films.values()) if query.get("kind") == ["movie"] else []
            return route.fulfill(json={"items": items, "has_more": False, "total": len(items), "total_exact": True,
                                       "errors": [], "corrected": None})
        if path == "/api/entertainment/suggest":
            return route.fulfill(json={"movie": [], "series": [], "library": [], "ready": True})
        if path.startswith("/api/entertainment/releases/movie/"):
            return route.fulfill(json={"complete": True, "choices": [], "errors": [], "sources": 1})
        if path == "/api/entertainment/warm":
            return route.fulfill(status=204)
        if path.startswith("/api/entertainment/title/movie/"):
            return route.fulfill(json=self.films[key])
        if path == f"/api/free/{FIRST}/fetch":
            self.fetched = True
            return route.fulfill(json={"state": "ready"})
        if path.startswith("/api/entertainment/availability/movie/"):
            if key == SECOND:
                return route.fulfill(json={"local": [], "downloads": [DOWNLOAD]})
            if self.fetched and query.get("library") == ["true"]:
                return route.fulfill(json={"local": [{"media": {"id": 9, "kind": "video"}, "position": 0}], "downloads": []})
            free = {"id": FIRST, "size": 200000000, "state": "available", "licence": "CC BY"}
            return route.fulfill(json={"local": [], "downloads": [], "free": free})
        return super().handle(route)


def overlap(page):
    page.goto(f"{base.ORIGIN}/#/search?q=light")
    page.locator('#search-results .card[aria-label^="First light"]').click()
    page.wait_for_function("() => document.querySelector('.play-hint')?.textContent.includes('Free to watch')")
    # Hold only the body of the final response. The quick library read on sheet open stays immediate.
    page.evaluate("""() => {
        const json = Response.prototype.json;
        Response.prototype.json = async function () {
            const data = await json.call(this);
            if (this.url.endsWith('?library=true') && data?.local?.[0]?.media?.id === 9) {
                Response.prototype.json = json;
                await new Promise(resolve => { window.releaseLookup = resolve; });
            }
            return data;
        };
    }""")
    page.locator(PLAY).click()
    page.wait_for_function("() => !!window.releaseLookup")
    page.keyboard.press("Escape")
    page.wait_for_function("() => !location.hash.includes('watch=') && !document.querySelector('#player-dialog[open]')")
    page.keyboard.press("Escape")
    page.wait_for_function("() => !location.hash.includes('title=') && !document.querySelector('#title-dialog[open]')")
    page.locator('#search-results .card[aria-label^="Second light"]').click()
    page.locator(f'.title-art.is-loaded[src="/art/{SECOND}"]').wait_for()
    page.evaluate("window.borrowed = document.querySelector('.title-art')")
    page.locator(PLAY).click()
    page.wait_for_function("""() => document.querySelector('#player-dialog[open] .prep-art') === window.borrowed &&
        document.querySelector('#player-title').textContent === 'Second light' && location.hash.includes('watch=')""")
    before = page.url
    assert parse_qs(urlsplit(before).fragment.partition("?")[2], keep_blank_values=True).get("watch") == [""]
    page.evaluate("""async () => {
        window.releaseLookup();
        await new Promise(requestAnimationFrame);
        await new Promise(requestAnimationFrame);
    }""")
    assert page.url == before, page.url
    assert page.locator("#player-title").text_content() == "Second light"
    assert page.evaluate("document.querySelector('#player-dialog[open] .prep-art') === window.borrowed")


def check(browser, direct):
    context = browser.new_context(**base.PHONE, reduced_motion="reduce")
    try:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.route("**/*", Waiting(direct).handle)
        if direct:
            page.goto(f"{base.ORIGIN}/#/title/movie/{SECOND}")
            page.locator(PLAY).click()
        else:
            overlap(page)
        page.locator(".prep-more summary").click()
        page.locator(".prep-more[open]").wait_for()
        page.keyboard.press("Escape")
        page.wait_for_function("""() => !location.hash.includes('watch=') &&
            document.querySelector('#title-dialog[open]:not(.is-covered) .primary-slot button:enabled:not([aria-busy])')""")
        # A focus sampled on the first frame can drop again during WebKit's uncover.
        settled = """() => {
            const play = document.querySelector('#title-dialog[open] .primary-slot .btn-primary:enabled:not([aria-busy])');
            return play && play === document.activeElement && play.textContent.trim() === 'Play' &&
                getComputedStyle(play).visibility === 'visible';
        }"""
        page.wait_for_function(settled, timeout=2000)
        page.wait_for_timeout(1650)  # past the observed late visibility change at 1244 ms
        assert page.evaluate(settled), "Escape must leave focus on the enabled primary Play button"
        if not direct:
            assert page.evaluate("""document.querySelectorAll('.title-hero .title-art').length === 1 &&
                document.querySelector('.title-hero .title-art') === window.borrowed""")
        assert not errors, errors
    finally:
        context.close()


def main():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        for engine in sys.argv[1:] or ["chrome", "webkit"]:
            browser = pw.webkit.launch() if engine == "webkit" else pw.chromium.launch(executable_path=base.CHROME)
            try:
                for direct in (False, True):
                    check(browser, direct)
                    print(engine, "direct" if direct else "overlap", "passed")
            finally:
                browser.close()


if __name__ == "__main__":
    main()
