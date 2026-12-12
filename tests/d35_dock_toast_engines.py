#!/usr/bin/env python3
"""Day 35 P0, the dock survives toasts, in Chrome AND WebKit (Playwright): the real web app, every API answer canned.

The CI check is tests/d35_dock_toast.cjs (Chrome, no Playwright). This is the browser gate for the second engine
(docs/UI.md "Day 35: the dock survives toasts"). In each engine, at phone size, it walks the owner's sequence twice:
- as the iPhone app: the app's real bridge (tests/app_bridge.js, from mobile/src/bridge.ts) is injected as the app
  injects it. My List → a title → toggle My List → close (the Close button or Back) while the toast shows. The bridge's last state must
  let the native dock show: the toast still up, after Undo's toast on the page, after the toasts end, and on Home.
- as mobile web: the web dock must be drawn and take a tap after the sheet closes with the toast up.

    python3 tests/d35_dock_toast_engines.py [--static DIR] [--engines chrome,webkit] [--out DIR]

``--static`` serves another app/static (the base's, for the fail-before run). ``--out`` saves a screenshot per step.
Exits 1 if any check fails or the page threw.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import d34_card_glow_engines as base

ROOT = base.ROOT
ORIGIN = base.ORIGIN


def bridge_script() -> str:
    code = f"process.stdout.write(require('./tests/app_bridge.js').bridge({json.dumps(ORIGIN)}))"
    return subprocess.run(["node", "-e", code], cwd=ROOT, capture_output=True, text=True, check=True).stdout  # noqa: S603, S607


class World(base.World):
    def __init__(self, static: Path):
        home, posters = base.catalog(False)
        super().__init__(static, home, posters)
        self.items = home["for_you"]
        self.saved = {i["id"]: {**i, "added_at": 1000 - n} for n, i in enumerate(self.items[:2])}

    def handle(self, route):
        path = urlsplit(route.request.url).path
        if path == "/api/entertainment/watchlist":
            return route.fulfill(status=200, json=list(self.saved.values()))
        if path.startswith("/api/entertainment/watchlist/"):
            ident = path.rsplit("/", 1)[1]
            item = next(i for i in self.items if i["id"] == ident)
            if route.request.method == "DELETE":
                self.saved.pop(ident, None)
            else:
                self.saved[ident] = {**item, "added_at": 2000}
            return route.fulfill(status=200, json={"ok": True})
        if path.startswith("/api/entertainment/title/"):
            ident = path.rsplit("/", 1)[1]
            return route.fulfill(status=200, json=next((i for i in self.items if i["id"] == ident), self.items[0]))
        return super().handle(route)


DOCK = """() => { const s = (window.__msgs || []).filter((m) => m.type === 'state').at(-1);
  return s ? { shows: !!(s.authenticated && !s.modal && !s.menu && !s.player), modal: s.modal, menu: s.menu,
    popover: document.querySelector('[popover]:popover-open')?.id ?? null } : null; }"""
TOAST = """() => { const t = document.querySelector('.toast:not(.is-leaving)'); if (!t) return null;
  const r = t.getBoundingClientRect(), room = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--tabbar-h')) || 0;
  return { ok: r.height > 0 && r.top >= 0 && r.bottom <= innerHeight && innerHeight - r.bottom >= room
    && document.elementFromPoint(r.x + 30, r.y + r.height / 2)?.closest('.toast') === t, bottom: Math.round(r.bottom) }; }"""
WEB_DOCK = """() => { const t = document.querySelector('#tabbar'), r = t.getBoundingClientRect(), h = t.querySelector('[data-nav=home]').getBoundingClientRect();
  return { shown: getComputedStyle(t).display !== 'none' && r.height > 0 && r.bottom <= innerHeight,
    hit: document.elementFromPoint(h.x + h.width / 2, h.y + h.height / 2)?.closest('[data-nav]')?.dataset.nav ?? null,
    popover: document.querySelector('[popover]:popover-open')?.id ?? null }; }"""


def app_dock(page) -> dict:
    """The bridge's last state as the app's dock reads it; a page that posted none yet has no dock."""
    return page.evaluate(DOCK) or {"shows": False, "state": "none posted yet"}


def open_sheet_and_toggle(page) -> None:
    page.wait_for_function("document.querySelectorAll('#view-watchlist .card').length === 2")
    page.locator("#view-watchlist .card").first.click()
    page.wait_for_selector("#title-dialog[open] button[data-watch]")
    # Found and pressed in the page in one step: under load a real click could land on the preview's button as the
    # details' redraw replaced it (tests/d35_dock_toast.cjs).
    page.evaluate("document.querySelector('#title-dialog[open] button[data-watch]').click()")
    page.wait_for_function("/from My List/.test(document.querySelector('.toast')?.textContent ?? '')")


def run(engine: str, static: Path, out: Path | None, bridge: str) -> list[str]:
    from playwright.sync_api import sync_playwright

    fails: list[str] = []
    check = lambda ok, what: None if ok else fails.append(f"{engine}: {what}")  # noqa: E731
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=base.CHROME) if engine == "chrome" and base.CHROME else p.chromium.launch() if engine == "chrome" else p.webkit.launch()
        try:
            for mode in ("app-close", "app-back", "web"):
                errors: list[str] = []
                ctx = browser.new_context(**base.PHONE)
                page = ctx.new_page()
                page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
                page.route("**/*", World(static).handle)
                page.goto(f"{ORIGIN}/#/watchlist")
                page.wait_for_selector("#view-watchlist .card")
                shot = lambda step, page=page, mode=mode: out and page.screenshot(path=str(out / f"{engine}-{mode}-{step}.png"))  # noqa: E731
                if mode.startswith("app"):
                    page.evaluate("window.__msgs = []; window.ReactNativeWebView = { postMessage: (m) => window.__msgs.push(JSON.parse(m)) };")
                    page.evaluate(bridge)
                    check(app_dock(page)["shows"], "the app's dock shows on My List to start")
                open_sheet_and_toggle(page)
                shot("1-toast-in-sheet")
                if mode == "app-back":
                    page.evaluate("window.__clearView.back()")
                else:
                    page.locator("#title-dialog[open] [data-close]").first.click()
                page.wait_for_function("!document.querySelector('#title-dialog[open]')")
                page.wait_for_timeout(1000)
                shot("2-closed-toast-up")
                toast = page.evaluate(TOAST)
                check(toast and toast["ok"], f"the toast readable and tappable above the dock after the close: {toast}")
                if mode == "web":
                    dock = page.evaluate(WEB_DOCK)
                    check(dock == {"shown": True, "hit": "home", "popover": None}, f"the web dock after the close: {dock}")
                    page.locator("#tabbar [data-nav=home]").click()
                    page.wait_for_function("document.body.dataset.view === 'home'")
                else:
                    dock = app_dock(page)
                    check(dock["shows"], f"the app's dock with the toast still up after the close: {dock}")
                    page.locator(".toast:not(.is-leaving) .toast-action").click()
                    page.wait_for_function("/to My List/.test(document.querySelector('.toast:not(.is-leaving)')?.textContent ?? '')")
                    page.mouse.move(200, 300)  # off the toast: hovering holds it
                    page.wait_for_timeout(1000)
                    dock = app_dock(page)
                    check(dock["shows"], f"the app's dock with Undo's toast on the page: {dock}")
                    page.wait_for_function("!document.querySelector('.toast')", timeout=15000)
                    shot("3-toasts-ended")
                    dock = app_dock(page)
                    check(dock["shows"], f"the app's dock after the toasts ended: {dock}")
                    page.evaluate("window.__clearView.navigate('home')")
                    page.wait_for_function("document.body.dataset.view === 'home'")
                    page.wait_for_timeout(1000)
                    shot("4-home")
                    dock = app_dock(page)
                    check(dock["shows"], f"the app's dock on Home: {dock}")
                check(not errors, f"{mode}: page errors {errors}")
                print(json.dumps({"engine": engine, "mode": mode, "fails_so_far": len(fails)}))
                ctx.close()
        finally:
            browser.close()
    return fails


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--static", type=Path, default=ROOT / "app" / "static")
    ap.add_argument("--engines", default="chrome,webkit")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    bridge = bridge_script()
    fails = [f for engine in args.engines.split(",") for f in run(engine, args.static.resolve(), args.out, bridge)]
    for f in fails:
        print("FAIL", f)
    print("PASS" if not fails else f"{len(fails)} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
