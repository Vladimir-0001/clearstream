"""Day 40 (owner P0, README "Day 40"): a film still downloading at its open walls at what was on disk then; when the
file finishes during play, the wall lifts and the film plays on by itself, with no close and resume.

    python3 tests/e2e/wall_flow.py --base http://127.0.0.1:PORT --password-file FILE --out DIR

Against tools/local-server.sh. The film is whole on that server, so Playwright plays the download: playback-info
answers carry `downloading: {playable_seconds: LIMIT}` until the wall, then none (the file finished).
Real Chrome at 1920x1080. Exit 0 when the wall showed with its words and then lifted and played past the old limit.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright


def wait_js(page, js: str, timeout: float = 120) -> bool:
    """Poll with evaluate: the page's CSP (script-src 'self') blocks Playwright's wait_for_function."""
    end = time.time() + timeout
    while not page.evaluate(js):
        if time.time() > end:
            return False
        time.sleep(0.3)
    return True


STATE = """() => { const v = document.querySelector('.screen.player video');
    return {t: v ? +v.currentTime.toFixed(1) : null, paused: v ? v.paused : null,
            note: (document.querySelector('.screen.player .player-note:not(.hidden)') || {}).textContent || ''}; }"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--password-file", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--title", default="Carnival of Souls")
    ap.add_argument("--limit", type=float, default=20.0, help="playable_seconds the fake download reaches")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rep: dict[str, object] = {"timeline": [], "asks": []}
    mode = {"downloading": True}

    def info(route, request):
        rep["asks"].append({"at": round(time.time(), 1), "downloading": mode["downloading"],
                            "url": request.url.split("/api")[1]})
        body = route.fetch().json()
        # local-server.sh's qBittorrent is a closed port, so every real answer says `download_unknown`; production's
        # qBittorrent answers. Both phases play an answering qBittorrent: downloading, then finished (no `downloading`).
        body.pop("download_unknown", None)
        body["downloading"] = {"playable_seconds": args.limit, "fraction": 0.05} if mode["downloading"] else None
        return route.fulfill(json=body)

    def sample(page, label: str) -> dict:
        s = page.evaluate(STATE)
        s["label"], s["at"] = label, round(time.time(), 1)
        rep["timeline"].append(s)
        print(json.dumps(s), flush=True)
        return s

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True,
                                     args=["--autoplay-policy=no-user-gesture-required"])
        page = browser.new_context(viewport={"width": 1920, "height": 1080}).new_page()
        page.set_default_timeout(120000)
        page.route("**/api/media/*/playback-info*", info)
        page.goto(args.base + "/tv/", wait_until="domcontentloaded")
        page.wait_for_selector(".screen.signin.active, .screen.home.active")
        page.evaluate("""pw => fetch('/api/auth/login', {method: 'POST', credentials: 'same-origin',
            headers: {'Content-Type': 'application/json'}, body: JSON.stringify({username: 'admin', password: pw})})""",
                      Path(args.password_file).read_text().strip())
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector(".screen.whos.active, .screen.home.active .card")
        if page.query_selector(".screen.whos.active"):
            page.keyboard.press("Enter")  # "Who's watching?": the signed-in person's tile has the focus
        page.wait_for_selector(".screen.home.active .card")
        page.evaluate("""t => { const c = Array.from(document.querySelectorAll('.screen.home .card'))
            .find(c => (c.getAttribute('aria-label') || '').indexOf(t) === 0); c._activate(); }""", args.title)
        page.wait_for_selector(".screen.title.active .btn.primary")
        time.sleep(1)
        page.evaluate("""() => { const b = Array.from(document.querySelectorAll('.screen.title .btn'))
            .find(b => /Start over/.test(b.textContent)) || document.querySelector('.screen.title .btn.primary');
            b._activate(); }""")
        walled = wait_js(page, """() => { const n = document.querySelector('.screen.player .player-note:not(.hidden)');
            const v = document.querySelector('.screen.player video');
            return !!(n && /^Still downloading/.test(n.textContent) && v && v.paused); }""",
                         timeout=args.limit + 90)
        wall = sample(page, "wall")
        page.screenshot(path=str(out / "wall-1-still-downloading.png"))
        rep["walled"] = walled
        time.sleep(3)
        sample(page, "wall +3 s")
        mode["downloading"] = False  # the download finished
        finished_at = time.time()
        lifted = wait_js(page, f"""() => {{ const v = document.querySelector('.screen.player video');
            return !!(v && !v.paused && v.currentTime > {args.limit + 3}
                      && !document.querySelector('.screen.player .player-note:not(.hidden)')); }}""", timeout=25)
        rep["lifted_after_s"] = round(time.time() - finished_at, 1) if lifted else None
        sample(page, "after finish")
        page.screenshot(path=str(out / "wall-2-plays-on.png"))
        time.sleep(5)
        last = sample(page, "after finish +5 s")
        browser.close()
    rep["wall_words"] = wall["note"]
    rep["played_past_limit"] = bool(lifted and last["t"] > args.limit + 5 and not last["paused"])
    (out / "wall-report.json").write_text(json.dumps(rep, indent=2))
    print(json.dumps({k: v for k, v in rep.items() if k not in ("timeline", "asks")}, indent=2))
    return 0 if walled and rep["played_past_limit"] else 1


if __name__ == "__main__":
    sys.exit(main())
