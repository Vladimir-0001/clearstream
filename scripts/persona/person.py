"""One person at one browser: real Chrome, human pace, everything it sees written down (docs/PERSONA-KIT.md).

``Person`` wraps a Playwright page with what a person does (look, tap near the middle of a control, type a key at a
time, wait) and with a record: ``steps.jsonl`` (what was done, when), ``findings.jsonl`` (what looked wrong, with
severity), ``console.jsonl``, ``http.jsonl`` (status >= 400 and failed requests), a screenshot per ``shot``, a video of
the whole sitting, and a ``summary.json``. Async Playwright, Chrome's own engine (``channel="chrome"``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import random
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

import personas

VIDEO_JS = """() => {
  const v = document.querySelector('#player-dialog video') || document.querySelector('video');
  if (!v) return null;
  const q = v.getVideoPlaybackQuality ? v.getVideoPlaybackQuality() : null;
  return {t: +v.currentTime.toFixed(1), d: +((v.duration || 0)).toFixed(1), paused: v.paused, ended: v.ended,
          rs: v.readyState, w: v.videoWidth, h: v.videoHeight,
          buf: v.buffered.length ? +v.buffered.end(v.buffered.length - 1).toFixed(1) : 0,
          dropped: q ? q.droppedVideoFrames : null, total: q ? q.totalVideoFrames : null,
          tracks: [...v.textTracks].map((x) => [x.kind, x.label, x.language, x.mode]),
          error: v.error ? v.error.code : null};
}"""
VISIBLE_TEXT_JS = """(sel) => {
  const root = sel ? document.querySelector(sel) : document.body;
  return root ? (root.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 1500) : '';
}"""
CONTROLS_JS = """() => { document.querySelectorAll('[data-pk]').forEach((e) => e.removeAttribute('data-pk'));
  return [...document.querySelectorAll(
  'a[href], button, [role=button], [role=tab], [role=menuitem], summary')]
  .filter((b) => { const r = b.getBoundingClientRect(); const s = getComputedStyle(b);
    return r.width > 4 && r.height > 4 && s.visibility !== 'hidden' && s.display !== 'none' && !b.disabled
      && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth
      && (() => { const t = document.elementFromPoint(Math.min(Math.max(r.x + r.width / 2, 0), innerWidth - 1),
                                                       Math.min(Math.max(r.y + r.height / 2, 0), innerHeight - 1));
                  return !!t && (t === b || b.contains(t) || t.contains(b)); })(); })
  .map((b, i) => { b.setAttribute('data-pk', String(i));
    const raw = b.getAttribute('aria-label') || b.innerText || b.title || '';
    return {i, label: raw.replace(/\\s+/g, ' ').trim().slice(0, 60),
            tag: b.tagName.toLowerCase(), href: b.getAttribute('href') || ''}; }); }"""
HITS_JS = """([[x, y], el]) => { const t = document.elementFromPoint(x, y);
  return !!t && (t === el || el.contains(t)); }"""
TOP_LABEL_JS = """([x, y]) => { const t = document.elementFromPoint(x, y);
  const c = t && t.closest('a, button, [role=button], [role=tab], [role=menuitem], summary, label');
  const e = c || t; return e ? (e.getAttribute('aria-label') || e.innerText || e.title || '') : ''; }"""
INIT_JS = r"""(() => { window.__pk = {vid: []};
  for (const n of ['playing','waiting','stalled','seeking','seeked','error','ended','pause','emptied','loadstart'])
    document.addEventListener(n, (e) => { const v = e.target; if (!v || v.tagName !== 'VIDEO') return;
      window.__pk.vid.push([n, Math.round(performance.now()), +(v.currentTime || 0).toFixed(1)]); }, true); })();"""

SEVERITY = ("P1", "P2", "P3", "note")


class Person:
    def __init__(self, persona: personas.Persona, out: Path, base: str, scale: float = 1.0, seed: int | None = None,
                 allow_download: bool = False):
        self.persona, self.out, self.base, self.scale = persona, out, base, scale
        self.allow_download = allow_download
        self.state: dict = {}  # what one session leaves for the next (where I stopped watching)
        self.rng = random.Random(seed)  # noqa: S311 - pacing, not secrets
        self.t0 = time.time()
        self.n = 0
        self.findings: list[dict] = []
        self.page = self.ctx = self.browser = self.cdp = None
        self.current_session = "-"
        out.mkdir(parents=True, exist_ok=True)

    # ----- the record
    def rel(self) -> float:
        return round(time.time() - self.t0, 1)

    def log(self, name: str, rec: dict) -> None:
        with open(self.out / name, "a") as f:
            f.write(json.dumps({"t": self.rel(), **rec}, default=str) + "\n")

    def mark(self, text: str) -> None:
        self.log("steps.jsonl", {"session": self.current_session, "step": text})

    def finding(self, severity: str, text: str, **extra) -> None:
        """Something that looks wrong to a person. P1: a person could not do the thing or lost something; P2: wrong or
        confusing; P3: rough; note: worth knowing."""
        assert severity in SEVERITY, severity
        rec = {"severity": severity, "session": self.current_session, "text": text, **extra}
        self.findings.append({"t": self.rel(), **rec})
        self.log("findings.jsonl", rec)

    async def shot(self, label: str) -> str:
        self.n += 1
        path = self.out / f"{self.n:02d}-{re.sub(r'[^A-Za-z0-9_-]+', '-', label)[:40]}.jpg"
        await self.page.screenshot(path=str(path), type="jpeg", quality=70)
        self.mark(f"shot {path.name}")
        return str(path)

    # ----- being a person
    async def start(self, state: Path, chrome: bool = True) -> None:
        from playwright.async_api import async_playwright
        self._pw = await async_playwright().start()
        args = ["--autoplay-policy=no-user-gesture-required", "--mute-audio"]
        try:
            if not chrome:
                raise RuntimeError("chromium asked for")
            self.browser = await self._pw.chromium.launch(channel="chrome", headless=True, args=args)
        except Exception:  # noqa: BLE001 - no Google Chrome on this host: Playwright's own Chromium
            self.browser = await self._pw.chromium.launch(headless=True, args=args)
        prof = dict(personas.PROFILES[self.persona.profile])
        if "user_agent" in prof:
            prof["user_agent"] = prof["user_agent"].format(v=self.browser.version)
        self.ctx = await self.browser.new_context(
            service_workers="allow" if self.allow_download else "block",
            storage_state=str(state), locale="en-US", timezone_id="America/New_York",
            record_video_dir=str(self.out), record_video_size={"width": 390 if prof.get("is_mobile") else 960,
                                                                  "height": 844 if prof.get("is_mobile") else 600},
            **prof)
        # Context-wide extra headers also reached trailer fonts and broke their CORS preflight.
        await self.ctx.route(self.base + "/**", self._tag_request)
        if not self.allow_download:
            await self.ctx.route(re.compile(r"/api/torrents(?:[/?]|$)"), self._guard_download)
        await self.ctx.add_init_script(INIT_JS)
        self.page = await self.ctx.new_page()
        p = self.page
        p.on("console", lambda m: m.type in ("error", "warning") and self.log(
            "console.jsonl", {"type": m.type, "text": m.text[:400]}))
        p.on("pageerror", lambda e: (self.log("console.jsonl", {"type": "pageerror", "text": str(e)[:600]}),
                                     self.finding("P2", f"page error: {str(e)[:200]}")))
        p.on("requestfailed", lambda r: self.log("http.jsonl", {"failed": r.failure, "url": r.url[:160]}))
        p.on("response", lambda r: r.status >= 400 and self.log(
            "http.jsonl", {"status": r.status, "method": r.request.method, "url": r.url[:160]}))
        p.on("dialog", lambda d: (self.mark(f"browser dialog: {d.message[:120]}"), asyncio.ensure_future(d.dismiss())))
        self.cdp = await self.ctx.new_cdp_session(p)
        await self.set_network(self.persona.network)
        self.mark(f"start {self.persona.name} ({self.persona.profile}, network {self.persona.network}) on {self.base}")

    async def _tag_request(self, route) -> None:
        await route.fallback(headers={**route.request.headers, "x-request-id": f"persona-{self.persona.name}"})

    async def _guard_download(self, route) -> None:
        """Backstop for an unexpected label or a page that changes under a tap."""
        request = route.request
        path = urlsplit(request.url).path.rstrip("/")
        # Opening a title sheet resolves a link, without adding a download.
        if request.method in {"GET", "HEAD", "OPTIONS"} or (
            request.method == "POST" and path == "/api/torrents/warm"
        ):
            await route.fallback()
            return
        if path in {"/api/torrents/from-result", "/api/torrents/magnet", "/api/torrents/file"}:
            self.finding("P2", "blocked a download action without --allow-download")
        else:
            self.mark("skipped a download management action without --allow-download")
        # A network failure makes Get & play retry. Use its terminal "downloads off" answer.
        await route.fulfill(status=424, json={"detail": "Downloads are off for this persona run."})

    async def whoami(self) -> str | None:
        """Who the state file is signed in as, asked of the server (``/api/auth/session``); None when nobody."""
        try:
            resp = await self.ctx.request.get(f"{self.base}/api/auth/session", timeout=15_000)
            info = await resp.json()
        except Exception:  # noqa: BLE001 - an answer we can't read is "unknown", which the caller refuses
            return None
        return info.get("username") if info.get("authenticated") else None

    async def close(self) -> None:
        """Shut the browser without a summary (a refused run)."""
        if self.ctx:
            await self.ctx.close()
        if self.browser:
            await self.browser.close()
        await self._pw.stop()

    async def set_network(self, name: str) -> None:
        c = personas.cdp_conditions(name)
        await self.cdp.send("Network.enable")
        await self.cdp.send("Network.emulateNetworkConditions", c)
        self.mark(f"network: {name}")

    async def think(self, kind: float = 1.0) -> None:
        await asyncio.sleep(personas.think_seconds(self.persona, self.rng, self.scale * kind))

    async def goto(self, path: str) -> None:
        self.mark(f"goto {path}")
        await self.page.goto(self.base + (path if path.startswith("/") else "/" + path), wait_until="domcontentloaded")
        await self.think(0.7)

    async def landing(self, box: dict, handle=None) -> tuple[float, float] | None:
        """Where the finger lands. A person aims at the part of a control they can see: the floating nav bar covers
        the foot of cards and buttons, and a tap on it opens another page (smoke run: a Play button half under the
        nav, the kid's tap opened TV Shows). Try a few jittered spots, then the middle; None when it is all covered."""
        if handle is None:
            return personas.tap_point(self.persona, self.rng, box)
        spots = [personas.tap_point(self.persona, self.rng, box) for _ in range(5)]
        spots.append((box["x"] + box["width"] / 2, box["y"] + box["height"] / 2))
        for x, y in spots:
            if await self.page.evaluate(HITS_JS, [[x, y], handle]):
                return (x, y)
        return None

    async def tap_box(self, box: dict, handle=None) -> bool:
        """Press where the finger lands. What is on top at that spot is what gets pressed (an open menu covers the
        page behind it), so that is what is checked: a destructive or downloading control is never pressed."""
        spot = await self.landing(box, handle)
        if spot is None:
            self.mark("tap: the control is covered where a finger would land")
            return False
        x, y = spot
        phone = self.persona.profile == "phone"
        for i in range(2 if self.rng.random() < self.persona.double_tap else 1):
            if not phone:
                await self.page.mouse.move(x - 40, y - 30)
                await asyncio.sleep(0.12)
                await self.page.mouse.move(x, y, steps=6)
            # Hover or the first tap may reveal a new action under the finger.
            top = await self.page.evaluate(TOP_LABEL_JS, [x, y])
            if personas.is_dangerous(top) or (not self.allow_download and personas.is_download(top)):
                self.mark(f"refused to press {top.strip()[:40]!r}: it is on top at that spot")
                return i > 0
            if phone:
                await self.page.touchscreen.tap(x, y)
            else:
                await self.page.mouse.click(x, y)
            await asyncio.sleep(0.09)
        return True

    async def tap(self, locator, what: str, timeout_ms: int = 8000) -> bool:
        """Look at a control, then press it near its middle. False (and a note) when it is not there."""
        try:
            await locator.first.wait_for(state="visible", timeout=timeout_ms)
            await locator.first.scroll_into_view_if_needed(timeout=3000)
            handle = await locator.first.element_handle(timeout=3000)
            box = await handle.bounding_box()
            if box and await self.landing(box, handle) is None:  # under the nav bar: a person scrolls it into view
                await self.page.mouse.wheel(0, 180)
                await asyncio.sleep(0.4)
                box = await handle.bounding_box()
        except Exception as exc:  # noqa: BLE001
            self.mark(f"tap {what}: not there ({type(exc).__name__})")
            return False
        if not box:
            return False
        self.mark(f"tap {what}")
        pressed = await self.tap_box(box, handle)
        await self.think(0.5)
        return pressed

    async def tap_name(self, pattern: str, what: str | None = None, timeout_ms: int = 8000) -> bool:
        rx = re.compile(pattern, re.I)
        loc = self.page.locator("button, a, [role=button], [role=tab], [role=menuitem]").filter(has_text=rx)
        if not await loc.count():
            loc = self.page.get_by_role("button", name=rx)
        return await self.tap(loc, what or pattern, timeout_ms)

    async def type_in(self, selector: str, text: str) -> None:
        box = self.page.locator(selector).first
        await self.tap(box, f"field {selector}")
        await box.fill("")
        for ch in text:
            await self.page.keyboard.type(ch)
            await asyncio.sleep(personas.key_delay_ms(self.persona, self.rng) / 1000)
        self.mark(f"typed {text!r}")

    async def wake_controls(self) -> None:
        w = self.page.viewport_size or {"width": 800, "height": 600}
        await self.page.mouse.move(w["width"] / 2, w["height"] / 2)
        await asyncio.sleep(0.2)
        await self.page.mouse.move(w["width"] / 2 + 30, w["height"] / 2 + 20)
        await asyncio.sleep(0.4)

    # ----- looking
    async def vstate(self) -> dict | None:
        return await self.page.evaluate(VIDEO_JS)

    async def text(self, selector: str | None = None) -> str:
        return await self.page.evaluate(VISIBLE_TEXT_JS, selector)

    async def controls(self) -> list[dict]:
        return await self.page.evaluate(CONTROLS_JS)

    async def player_open(self) -> bool:
        return await self.page.evaluate("() => !!document.querySelector('#player-dialog[open]')")

    def read(self, text: str, where: str, waiting: bool = False) -> None:
        """What a person who reads would think of a message: engineer words are a finding."""
        if self.persona.reads and (bad := personas.jargon_in(text, waiting)):
            self.finding("P2", f"engineer words in {where}: {', '.join(bad)}", seen=text[:200])

    async def finish(self) -> dict:
        summary = {"persona": self.persona.name, "base": self.base, "seconds": self.rel(), "findings": self.findings,
                   "counts": {s: sum(1 for f in self.findings if f["severity"] == s) for s in SEVERITY}}
        vid = self.page.video if self.page else None
        if self.ctx:
            await self.ctx.close()
        if vid:
            with contextlib.suppress(Exception):  # a video is a convenience
                Path(await vid.path()).replace(self.out / "video.webm")
        if self.browser:
            await self.browser.close()
        await self._pw.stop()
        (self.out / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
        return summary
