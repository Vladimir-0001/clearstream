#!/usr/bin/env python3
"""Day 34 glass top bar in Chrome AND WebKit (Playwright): the real web app, every API answer canned, synthetic art.

The CI check is tests/d34_topbar.cjs (Chrome, no Playwright). This is the manual gate, the screenshot and recording tool,
and the frame-time meter for the second engine (docs/UI.md "Day 34: the glass top bar"): a phone's Home with a very
bright (yellow) or a dark hero, shot at rest, mid-scroll, scrolled down (chips away) and scrolled back up, plus a scroll
recording and the frame times of a scripted scroll.

    python3 tests/d34_topbar_engines.py --out DIR [--static DIR] [--label NAME] [--engines chrome,webkit]
        [--hero bright|dark|white] [--prefix 01] [--video] [--perf]

``--static`` serves another app/static (the base's, for the "before" shots). Shots are ``OUT/PREFIX-LABEL-ENGINE-*.png``,
recordings ``OUT/PREFIX-LABEL-ENGINE.webm``. Not a test: it prints what it measured and exits 0 unless the page threw.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import d34_card_glow_engines as base

ROOT = base.ROOT
ORIGIN = base.ORIGIN
PHONE = base.PHONE


def hero_art(kind: str) -> bytes:
    """A 780x1100 backdrop: a very bright yellow scene, a white one, or a dark one, each with a lit figure and some detail."""
    from PIL import Image, ImageDraw, ImageFilter

    w, h = 780, 1100
    top, bottom = {"bright": ((255, 226, 40), (250, 170, 20)), "white": ((255, 255, 255), (238, 238, 232)),
                   "dark": ((12, 18, 30), (40, 56, 80))}[kind]
    img = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / (h - 1)
        d.line([(0, y), (w, y)], fill=tuple(round(top[i] * (1 - t) + bottom[i] * t) for i in range(3)))
    ink = (30, 24, 20) if kind != "dark" else (190, 210, 240)
    d.ellipse((250, 330, 530, 610), fill=ink)  # a head
    d.rectangle((170, 600, 610, 1100), fill=ink)  # shoulders
    for x in range(0, w, 60):  # stripes at the very top: the part the bar covers
        d.rectangle((x, 0, x + 24, 120), fill=ink)
    img = img.filter(ImageFilter.GaussianBlur(1.5))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=84)
    return out.getvalue()


def world_for(static: Path, hero: str) -> base.World:
    home, posters = base.catalog(False)
    posters["/posters/hero.jpg"] = hero_art(hero)
    home["hero"] = {**home["hero"], "title": "Sunday Best", "backdrop": "/posters/hero.jpg", "genres": ["Drama", "Comedy", "Family"]}
    return base.World(static, home, posters)


def settle(page) -> None:
    page.wait_for_function("[...document.querySelectorAll('#home-hero img.hero-art')].every((i) => i.complete)")
    page.wait_for_timeout(500)


def shot(page, path: str) -> None:
    page.screenshot(path=path)


def scroll_to(page, y: int, steps: int = 12) -> None:
    """A finger-like scroll: a run of small wheel/scroll steps, so the direction logic sees real deltas."""
    cur = page.evaluate("window.scrollY")
    for i in range(1, steps + 1):
        page.evaluate("(y) => window.scrollTo(0, y)", cur + (y - cur) * i / steps)
        page.wait_for_timeout(32)
    page.wait_for_timeout(450)


def chrome_state(page) -> dict:
    return page.evaluate("""() => {
      const bar = document.querySelector('#appbar'), chips = document.querySelector('.home-chips');
      const cs = (e, p) => e ? getComputedStyle(e)[p] : null;
      const r = (e) => { if (!e) return null; const b = e.getBoundingClientRect(); return [b.x, b.y, b.width, b.height].map((v) => Math.round(v * 10) / 10); };
      return { scrollY: Math.round(scrollY), barClass: bar.className, barBg: cs(bar, 'backgroundColor'), barRect: r(bar),
        chipsRect: r(chips), chipsOpacity: cs(chips, 'opacity'), chipsTransform: cs(chips, 'transform'), bodyClass: document.body.className,
        heroRect: r(document.querySelector('#home-hero')) };
    }""")


FRAMES = """() => new Promise((resolve) => {
  const dts = []; let last = performance.now(); let y = 0; const end = 2400; const t0 = last;
  const tick = (now) => {
    dts.push(now - last); last = now;
    y = Math.min(end, y + 40); window.scrollTo(0, (Math.floor(y / 1200) % 2 ? end - y % 1200 : y % 1200));
    if (now - t0 < 4500) requestAnimationFrame(tick); else resolve(dts);
  };
  requestAnimationFrame(tick);
})"""


def gpu_cpu(browser) -> float:
    """CPU seconds the browser's GPU process (Chrome's compositor, its VizCompositorThread among them) has used so far."""
    info = browser.new_browser_cdp_session().send("SystemInfo.getProcessInfo")["processInfo"]
    return sum(p["cpuTime"] for p in info if p["type"] == "GPU")


def frame_stats(dts: list[float]) -> dict:
    d = sorted(dts[3:])
    return {"n": len(d), "mean_ms": round(sum(d) / len(d), 2), "p50_ms": round(d[len(d) // 2], 2), "p95_ms": round(d[int(len(d) * 0.95)], 2),
            "p99_ms": round(d[int(len(d) * 0.99)], 2), "max_ms": round(d[-1], 2), "over_20ms": sum(1 for v in d if v > 20)}


def run(engine: str, static: Path, out: Path, label: str, prefix: str, hero: str, video: bool, perf: bool) -> int:
    from playwright.sync_api import sync_playwright

    world = world_for(static, hero)
    errors: list[str] = []
    name = lambda part: str(out / f"{prefix}-{label}-{engine}-{part}.png")  # noqa: E731
    report: dict = {"engine": engine, "label": label, "hero": hero}
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=base.CHROME) if engine == "chrome" and base.CHROME else p.chromium.launch() if engine == "chrome" else p.webkit.launch()
        try:
            kwargs = dict(PHONE)
            vdir = out / f".vid-{label}-{engine}"
            if video:
                kwargs.update(record_video_dir=str(vdir), record_video_size={"width": 390, "height": 844})
            ctx = browser.new_context(**kwargs)
            page = ctx.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "404" not in m.text else None)
            page.route("**/*", world.handle)
            page.goto(f"{ORIGIN}/#/home")
            page.wait_for_selector("#home-shelves .card")
            settle(page)
            report["rest"] = chrome_state(page)
            shot(page, name(f"{hero}-0-rest"))
            scroll_to(page, 260)
            report["down260"] = chrome_state(page)
            # Does this engine take the iOS-only blur? (Chrome: no, by design; WebKit on iOS: yes. Playwright's Linux WebKit: see UI.md.)
            report["blur_layer"] = page.evaluate("""() => { const s = getComputedStyle(document.querySelector('#appbar'), '::before');
              return { display: s.display, filter: s.webkitBackdropFilter || s.backdropFilter, height: s.height, touchCallout: CSS.supports('-webkit-touch-callout', 'none') }; }""")
            shot(page, name(f"{hero}-1-scrolled-down"))
            scroll_to(page, 470)
            report["down700"] = chrome_state(page)
            shot(page, name(f"{hero}-2-deep"))
            scroll_to(page, 380, steps=4)
            report["up"] = chrome_state(page)
            shot(page, name(f"{hero}-3-scrolled-up"))
            scroll_to(page, 0, steps=16)
            report["top"] = chrome_state(page)
            shot(page, name(f"{hero}-4-back-at-top"))
            if perf:
                report["frames"] = frame_stats(page.evaluate(FRAMES))
                if engine == "chrome":  # 4x CPU throttle, as a mid phone
                    cdp = ctx.new_cdp_session(page)
                    cdp.send("Emulation.setCPUThrottlingRate", {"rate": 4})
                    page.evaluate("window.scrollTo(0, 0)")
                    page.wait_for_timeout(300)
                    cdp.send("Performance.enable")
                    gpu0 = gpu_cpu(browser)
                    before = {m["name"]: m["value"] for m in cdp.send("Performance.getMetrics")["metrics"]}
                    report["frames_4x"] = frame_stats(page.evaluate(FRAMES))
                    for _ in range(2):  # three scripted scrolls in all: the GPU process's CPU clock ticks in 10 ms steps
                        page.evaluate("window.scrollTo(0, 0)")
                        page.wait_for_timeout(300)
                        page.evaluate(FRAMES)
                    after = {m["name"]: m["value"] for m in cdp.send("Performance.getMetrics")["metrics"]}
                    report["gpu_process_4x_ms_per_scroll"] = round((gpu_cpu(browser) - gpu0) * 1000 / 3)
                    # Main-thread seconds spent over the 4.5 s scroll, by kind: the real cost in a headless browser whose rAF is vsync-locked.
                    report["main_thread_4x_ms_per_scroll"] = {k: round((after[k] - before[k]) * 1000 / 3) for k in ("TaskDuration", "ScriptDuration", "LayoutDuration", "RecalcStyleDuration")}
                    cdp.send("Emulation.setCPUThrottlingRate", {"rate": 1})
            ctx.close()
            if video:
                vids = sorted(vdir.glob("*.webm"))
                if vids:
                    shutil.move(str(vids[0]), out / f"{prefix}-{label}-{engine}-{hero}.webm")
                shutil.rmtree(vdir, ignore_errors=True)
        finally:
            browser.close()
    report["errors"] = errors
    print(json.dumps(report, indent=1))
    return 1 if errors else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--static", default=str(ROOT / "app" / "static"))
    ap.add_argument("--label", default="shot")
    ap.add_argument("--prefix", default="01")
    ap.add_argument("--engines", default="chrome,webkit")
    ap.add_argument("--hero", default="bright")
    ap.add_argument("--video", action="store_true")
    ap.add_argument("--perf", action="store_true")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    rc = 0
    for engine in a.engines.split(","):
        rc |= run(engine, Path(a.static), out, a.label, a.prefix, a.hero, a.video, a.perf)
    return rc


if __name__ == "__main__":
    sys.exit(main())
