"""Plain HTTP on a LAN name (not localhost) is not a secure context: no Cache Storage, no
navigator.storage. Checks that the greedy cache still stores into IndexedDB there.

    python3 tests/e2e/insecure_context.py --port PROXY_PORT --password-file FILE
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright


def wait_js(page, js: str, timeout: float = 120) -> None:
    """Poll with evaluate: the page's CSP (script-src 'self') blocks Playwright's wait_for_function."""
    end = time.time() + timeout
    while not page.evaluate(js):
        if time.time() > end:
            raise AssertionError("timed out: " + js)
        time.sleep(0.3)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", required=True)
    ap.add_argument("--password-file", required=True)
    ap.add_argument("--title", default="Carnival of Souls")
    args = ap.parse_args()
    base = f"http://tv.lan:{args.port}"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True, args=[
            "--autoplay-policy=no-user-gesture-required", "--host-resolver-rules=MAP tv.lan 127.0.0.1"])
        page = browser.new_context(viewport={"width": 1920, "height": 1080}).new_page()
        page.set_default_timeout(120000)
        page.goto(base + "/tv/", wait_until="domcontentloaded")
        page.wait_for_selector(".screen.signin.active, .screen.home.active")
        page.evaluate("""pw => fetch('/api/auth/login', {method: 'POST', credentials: 'same-origin',
            headers: {'Content-Type': 'application/json'}, body: JSON.stringify({username: 'admin', password: pw})})""",
                      Path(args.password_file).read_text().strip())
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector(".screen.home.active .card")
        env = page.evaluate("""() => ({secure: window.isSecureContext, caches: typeof caches, storage: typeof navigator.storage,
            legacyQuota: !!navigator.webkitTemporaryStorage, idb: !!window.indexedDB})""")
        page.evaluate("""t => { const c = Array.from(document.querySelectorAll('.screen.home .card')).find(c => (c.getAttribute('aria-label') || '').indexOf(t) === 0);
            c._activate(); }""", args.title)
        page.wait_for_selector(".screen.title.active .btn.primary")
        time.sleep(1)
        page.evaluate("() => document.querySelector('.screen.title .btn.primary')._activate()")
        wait_js(page, "() => window.__csTv && window.__csTv.feed && window.__csTv.feed.stored >= 5")
        result = page.evaluate("""() => ({stored: window.__csTv.feed.stored, engine: window.__csTv.last.engine,
            ms: window.__csTv.last.pressToPicture, budget: window.__csTvCache.budget, quota: window.__csTvCache.quota,
            source: window.__csTvCache.source})""")
        browser.close()
    report = {"context": env, "playback": result}
    print(json.dumps(report, indent=2))
    return 0 if not env["secure"] and result["stored"] >= 5 else 1


if __name__ == "__main__":
    sys.exit(main())
