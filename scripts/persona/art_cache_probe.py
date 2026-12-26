"""Compare Chromium's artwork traffic with persona routing on fixed loopback fixtures only.

Run from the desk browser slot. No target, login, real title or production service is used.
See docs/PERSONA-KIT.md for interpreting the request counts.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from person import Person
from personas import PERSONAS

ART = "/api/entertainment/art"
POSTERS = 12
VISITS = 3
PAGE = ("<!doctype html><title>Fixture</title>" + "".join(
    f'<img src="{ART}?w=342&u={i}" alt="">' for i in range(POSTERS)
)).encode()
IMAGE = b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="48"><rect width="32" height="48"/></svg>'


def fixture(port: int, counts: Counter) -> ThreadingHTTPServer:
    lock = threading.Lock()

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            if self.headers.get("Host") != f"127.0.0.1:{port}":
                self.send_error(404)
                return
            if self.path.startswith("/visit/"):
                data, mime, cache = PAGE, "text/html", "no-store"
            elif self.path.startswith(ART + "?"):
                data, mime = IMAGE, "image/svg+xml"
                cache = "private, max-age=31536000, immutable"
                with lock:
                    counts["images"] += 1
                    if self.headers.get("x-request-id") == "persona-owner":
                        counts["tagged"] += 1
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", cache)
            self.send_header("Content-Security-Policy", "default-src 'none'; img-src 'self'; connect-src 'self'")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            with lock:
                counts["writes"] += 1
            self.send_error(405)

    return ThreadingHTTPServer(("127.0.0.1", port), Fixture)


async def compare(port: int, root: Path, counts: Counter):
    from playwright.async_api import async_playwright

    base = f"http://127.0.0.1:{port}"
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome" if shutil.which("google-chrome") else None)
        try:
            for mode in ("plain", "guarded", "guarded-cache-requested"):
                counts.clear()
                person = Person(PERSONAS["owner"], root, base)
                ctx = await browser.new_context(service_workers="block")
                if mode != "plain":
                    await ctx.route(base + "/**", person._tag_request)
                    await ctx.route(re.compile(r"/api/torrents(?:[/?]|$)"), person._guard_download)
                page = await ctx.new_page()
                person.cdp = await ctx.new_cdp_session(page)
                await person.set_network("home")
                if mode == "guarded-cache-requested":
                    await person.cdp.send("Network.setCacheDisabled", {"cacheDisabled": False})
                visits = []
                for visit in range(VISITS):
                    await page.goto(f"{base}/visit/{visit}")
                    decoded = await page.evaluate("Array.from(document.images).filter(x => x.naturalWidth > 0).length")
                    if decoded != POSTERS:
                        raise RuntimeError("Fixture images missing")
                    visits.append(counts["images"])
                if mode != "plain":
                    status = await page.evaluate("""async () =>
                        (await fetch('/api/torrents/from-result', {method:'POST'})).status""")
                    if status != 424 or counts["writes"] or counts["tagged"] != counts["images"]:
                        raise RuntimeError("Download block or same-origin tag missing")
                print(json.dumps({"mode": mode, "cumulative_image_requests": visits,
                                  "tagged": counts["tagged"], "server_writes": counts["writes"]}))
                await ctx.close()
        finally:
            await browser.close()


def main():
    appdir = shutil.which("appdir")
    if not appdir:
        raise SystemExit("Run on the desk host with appdir on PATH")
    port = int(subprocess.check_output([appdir, "port", "static-art-probe"], timeout=15))  # noqa: S603
    if not 20000 <= port <= 20999:
        raise SystemExit("Expected an allocated appdir port")
    counts = Counter()
    with TemporaryDirectory() as scratch, fixture(port, counts) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            asyncio.run(compare(port, Path(scratch), counts))
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
