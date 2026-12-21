"""Render the launcher icons from the shared app icon with headless Chrome (Playwright).

    python3 tools/make-icons.py     # writes launcher/icon.png, largeIcon.png, icon-tizen.png, splash.png
"""
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
MARK = (ROOT.parents[1] / "app/static/brand/mark.svg").read_text()
WORD = (ROOT / "www/img/wordmark.svg").read_text()
SIZES = {"icon.png": (80, 80), "largeIcon.png": (130, 130), "icon-tizen.png": (512, 512)}

with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True)
    for name, (w, h) in SIZES.items():
        page = browser.new_page(viewport={"width": w, "height": h})
        icon = MARK.replace("<svg", f"<svg width={w} height={h}", 1)
        page.set_content(f'<html><body style="margin:0;background:#0b0b0f">'
                         f'<div style="width:{w}px;height:{h}px">{icon}</div></body></html>')
        page.screenshot(path=str(ROOT / "launcher" / name), omit_background=False)
        page.close()
    page = browser.new_page(viewport={"width": 1920, "height": 1080})
    wordmark = WORD.replace("<svg", "<svg width=456 height=60", 1)
    page.set_content('<html><body style="margin:0;background:#0b0b0f;display:flex;'
                     'align-items:center;justify-content:center;'
                     f'width:1920px;height:1080px"><div style="width:456px;height:60px">{wordmark}</div></body></html>')
    page.screenshot(path=str(ROOT / "launcher" / "splash.png"))
    browser.close()
print("icons written")
