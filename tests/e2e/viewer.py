# ruff: noqa: SIM102 - nested conditions mirror the stall state machine
"""Real-browser viewer for Clearstream user-flow and whole-movie continuity tests.

Drives the real UI (search, title page, Play/Resume, the player's own controls) in headless Chromium and records
what a viewer would notice: time to picture, every buffering pause, errors, seek and resume latency, the bytes a
resume re-fetches, and what the app shows afterwards (Continue watching, recommendations, downloads).

Not collected by pytest. See docs/CONTINUITY.md for how to run it against a deployment.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from playwright.async_api import Browser, BrowserContext, Page, async_playwright

CHROME = "/home/user/.cache/ms-playwright/chromium-1208/chrome-linux64/chrome"
PROFILES = {
    "phone": {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True,
              "net": {"latency": 70, "downloadThroughput": 20e6 / 8, "uploadThroughput": 5e6 / 8}},
    "laptop": {"viewport": {"width": 1366, "height": 800}, "is_mobile": False, "has_touch": False,
               "net": {"latency": 20, "downloadThroughput": 100e6 / 8, "uploadThroughput": 20e6 / 8}},
}
STALL_AFTER = 1.0  # seconds without progress while meant to be playing = a buffering pause
GIVE_UP = 900.0  # a viewer stuck this long has given up; the run records it and stops

MEDIA_LOG = """
(() => {
  window.__mediaLog = [];
  for (const e of ['waiting','playing','stalled','error','seeking','seeked','ended','emptied','abort'])
    document.addEventListener(e, ev => {
      const v = ev.target; if (!(v instanceof HTMLMediaElement)) return;
      window.__mediaLog.push({t: Date.now() / 1000, e, ct: v.currentTime, rs: v.readyState, err: v.error && v.error.code});
    }, true);
})();
"""
SAMPLE = """
() => {
  const v = document.querySelector('#player-slot video');
  const bar = document.querySelector('#player-slot .player-seek');
  const out = {
    open: !!document.querySelector('#player-dialog[open]'),
    prep: document.querySelector('#player-slot .prep-caption')?.textContent || '',
    note: document.querySelector('#player-note')?.textContent || '',
    log: (window.__mediaLog || []).splice(0),
  };
  if (!v) return out;
  let ahead = 0;
  for (let i = 0; i < v.buffered.length; i++)
    if (v.buffered.start(i) <= v.currentTime + 0.25 && v.buffered.end(i) >= v.currentTime) ahead = v.buffered.end(i) - v.currentTime;
  return Object.assign(out, {ct: v.currentTime, paused: v.paused, ended: v.ended, rs: v.readyState, ahead,
    pos: bar ? +bar.value : null, dur: bar ? +bar.max : null, err: v.error && v.error.code});
}
"""


def now() -> float:
    return time.time()


@dataclass
class Stall:
    start: float
    end: float = 0.0
    at: float = 0.0  # film position (s)
    cause: str = ""  # "" for an unprompted buffering pause; "seek"/"resume"/"network" when we caused it


@dataclass
class Report:
    name: str
    events: list[dict[str, Any]] = field(default_factory=list)
    stalls: list[Stall] = field(default_factory=list)
    checks: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def event(self, kind: str, **data: Any) -> None:
        row = {"t": round(now(), 2), "event": kind, **data}
        self.events.append(row)
        print(json.dumps({"viewer": self.name, **row}), flush=True)

    def check(self, what: str, ok: bool, **data: Any) -> None:
        self.checks.append({"check": what, "ok": bool(ok), **data})
        self.event("check", check=what, ok=bool(ok), **data)

    def summary(self) -> dict[str, Any]:
        unprompted = [s for s in self.stalls if not s.cause and s.end]
        return {
            "viewer": self.name,
            "buffering_pauses": len(unprompted),
            "buffering_seconds": round(sum(s.end - s.start for s in unprompted), 1),
            "longest_pause": round(max((s.end - s.start for s in unprompted), default=0), 1),
            "pauses_at": [round(s.at) for s in unprompted],
            "recoveries": [{"cause": s.cause, "seconds": round(s.end - s.start, 1)} for s in self.stalls if s.cause],
            "checks_failed": [c for c in self.checks if not c["ok"]],
            "checks_passed": sum(c["ok"] for c in self.checks),
            "errors": self.errors[:40],
        }


class Viewer:
    """One person on one device: a browser context logged in as an account."""

    def __init__(self, browser: Browser, base: str, user: str, password: str, profile: str, report: Report) -> None:
        self.browser, self.base, self.user, self.password = browser, base, user, password
        self.profile, self.r = PROFILES[profile], report
        self.ctx: BrowserContext | None = None
        self.page: Page | None = None
        self.cdp: Any = None
        self.received = 0  # bytes received by the page (Network.loadingFinished)
        self.playing_intent = False

    async def open(self) -> None:
        p = self.profile
        self.ctx = await self.browser.new_context(viewport=p["viewport"], is_mobile=p["is_mobile"],
                                                  has_touch=p["has_touch"], bypass_csp=True)
        await self.ctx.add_init_script(MEDIA_LOG)
        self.page = await self.ctx.new_page()
        self.cdp = await self.ctx.new_cdp_session(self.page)
        await self.cdp.send("Network.enable")
        await self.network(online=True)
        self.cdp.on("Network.loadingFinished", self._bytes)
        self.page.on("pageerror", lambda e: self.r.errors.append(f"pageerror: {e}"[:300]))
        self.page.on("response", self._response)
        for attempt in range(5):  # this host's interfaces change when CI starts containers: retry the first load
            try:
                await self.page.goto(self.base)
                break
            except Exception as exc:
                if attempt == 4 or "ERR_NETWORK_CHANGED" not in str(exc):
                    raise
                self.r.event("network-changed", during="first load")
                await asyncio.sleep(3)
        await self.page.fill("#login-user", self.user)
        await self.page.fill("#login-pass", self.password)
        await self.page.keyboard.press("Enter")
        await self.page.wait_for_selector("#login-user", state="hidden", timeout=30000)
        # Earlier answered on this device: the one-time rights question is not part of these flows.
        await self.page.evaluate("u => localStorage.setItem('clearstream.rights.' + u, '1')", self.user)

    def _bytes(self, params: dict[str, Any]) -> None:
        self.received += int(params.get("encodedDataLength") or 0)

    def _response(self, resp: Any) -> None:
        if resp.status >= 400 and "/api/" in resp.url and not resp.url.endswith("/thumbnail"):
            if not (resp.status == 503 and "index.m3u8" in resp.url):  # 503 = "still preparing", polled by design
                self.r.errors.append(f"{resp.status} {resp.url.split('/api/', 1)[1][:80]}")

    async def close(self) -> None:
        if self.ctx:
            await self.ctx.close()

    async def network(self, online: bool) -> None:
        net = self.profile["net"]
        await self.cdp.send("Network.emulateNetworkConditions", {"offline": not online, **net})

    async def api(self, path: str) -> Any:
        resp = await self.page.request.get(self.base + path)
        return await resp.json() if resp.ok else None

    # ------------------------------------------------------------------ navigation
    async def open_title(self, query: str, label: str) -> None:
        """Search like a viewer and open the title's page from its card."""
        await self.page.goto(f"{self.base}/#/movies?q={query}" if "S0" not in label else f"{self.base}/#/series?q={query}")
        card = self.page.locator(f'button.card[aria-label="{label}"]').first
        await card.wait_for(state="attached", timeout=60000)
        await card.evaluate("el => { el.scrollIntoView({block: 'center'}); el.click(); }")
        await self.page.wait_for_selector(".primary-slot button", timeout=60000)
        await self.page.wait_for_function(
            "() => /Play|Resume/.test(document.querySelector('.primary-slot button')?.textContent || '')", timeout=60000)

    async def close_title(self) -> None:
        await self.page.evaluate("() => document.querySelector('#title-dialog')?.close()")

    async def primary(self) -> dict[str, str]:
        return await self.page.evaluate("""() => { const b = document.querySelector('.primary-slot button');
          return {text: b?.textContent.trim() || '', title: b?.title || ''}; }""")

    # ------------------------------------------------------------------ playback
    async def press_primary(self, limit: float = 600) -> float:
        """Press the title's main button and wait for a moving picture. Returns seconds to picture (-1: none)."""
        t0 = now()
        await self.page.click(".primary-slot button")
        self.playing_intent = True
        return await self.wait_picture(t0, limit=limit)

    async def wait_picture(self, t0: float, limit: float) -> float:
        last = None
        while now() - t0 < limit:
            s = await self.page.evaluate(SAMPLE)
            if s.get("prep") and s["prep"] != last:
                self.r.event("preparing", caption=s["prep"], after=round(now() - t0, 1))
                last = s["prep"]
            if s.get("ct") is not None and s["ct"] > 0.2 and not s["paused"] and s["rs"] >= 3:
                return round(now() - t0, 2)
            if not s["open"]:
                return -1.0
            await asyncio.sleep(0.25)
        return -1.0

    async def control(self, label: str) -> None:
        """Click one of the player's own buttons (shown on hover; clicked through JS like a tap)."""
        await self.page.evaluate("l => document.querySelector(`#player-slot button[aria-label='${l}']`)?.click()", label)

    async def pause(self) -> None:
        await self.page.evaluate("() => { const v = document.querySelector('#player-slot video'); if (v && !v.paused) "
                                 "document.querySelector('#player-slot button[aria-label=\"Pause\"]')?.click() || v.pause(); }")
        self.playing_intent = False

    async def play(self) -> None:
        await self.page.evaluate("() => { const v = document.querySelector('#player-slot video'); if (v && v.paused) "
                                 "(document.querySelector('#player-slot button[aria-label=\"Play\"]') || {click(){v.play()}}).click(); }")
        self.playing_intent = True

    async def seek(self, position: float) -> None:
        """Drop the scrubber at ``position`` seconds, as a viewer does."""
        await self.page.evaluate("""p => { const b = document.querySelector('#player-slot .player-seek');
            b.value = p; b.dispatchEvent(new Event('input')); b.dispatchEvent(new Event('change')); }""", position)

    async def close_player(self) -> None:
        await self.page.click("#player-dialog [data-close]")
        self.playing_intent = False

    async def freeze(self, seconds: float) -> None:
        """A phone locked or the app in the background: the page's timers and network stop."""
        await self.cdp.send("Page.setWebLifecycleState", {"state": "frozen"})
        await asyncio.sleep(seconds)
        await self.cdp.send("Page.setWebLifecycleState", {"state": "active"})

    async def position(self) -> float:
        s = await self.page.evaluate(SAMPLE)
        return float(s.get("pos") or 0)

    async def watch(self, seconds: float | None, *, until_end: bool = False, cause: str = "") -> dict[str, Any]:
        """Watch while recording buffering pauses. ``cause`` labels the first pause (after a seek/resume/drop)."""
        t_end = now() + seconds if seconds else float("inf")
        last_ct, last_progress, stall = None, now(), None
        first = bool(cause)
        while now() < t_end:
            s = await self.page.evaluate(SAMPLE)
            for e in s.get("log", []):
                if e["e"] in ("error", "emptied", "abort", "stalled"):
                    self.r.event("media", **e)
            if s.get("err"):
                self.r.errors.append(f"media error {s['err']} at {s.get('pos')}")
            if s.get("ended") or (s.get("dur") and s.get("pos") and s["pos"] >= s["dur"] - 2):
                if stall:
                    stall.end = now()
                self.r.event("ended", pos=s.get("pos"))
                return {"ended": True}
            if not s.get("open"):
                self.r.errors.append("player closed by itself")
                return {"ended": False, "closed": True}
            ct = s.get("ct")
            moving = ct is not None and last_ct is not None and ct > last_ct + 0.05 and not s["paused"]
            if moving:
                if stall:
                    stall.end = now()
                    self.r.event("resumed", after=round(stall.end - stall.start, 1), cause=stall.cause or "buffering",
                                 pos=round(s.get("pos") or 0))
                    stall, first = None, False
                last_progress = now()
            elif self.playing_intent and not stall and now() - last_progress >= STALL_AFTER:
                stall = Stall(start=last_progress, at=float(s.get("pos") or 0), cause=cause if first else "")
                self.r.stalls.append(stall)
                self.r.event("buffering", pos=round(stall.at), rs=s.get("rs"), ahead=round(s.get("ahead") or 0, 1),
                             cause=stall.cause or "buffering", note=s.get("note", "")[:80])
            if stall and now() - stall.start > GIVE_UP:
                stall.end = now()
                self.r.errors.append(f"stuck {GIVE_UP:.0f} s at {s.get('pos')}: viewer gave up")
                self.r.event("gave-up", pos=s.get("pos"), note=s.get("note", "")[:120])
                return {"ended": False, "gave_up": True}
            if s.get("paused") and self.playing_intent and not stall and now() - last_progress > 5:
                # The element paused itself (not us): record it; a viewer would have to press Play again.
                self.r.errors.append(f"player paused by itself at {s.get('pos')}")
                self.r.event("self-paused", pos=s.get("pos"))
                await self.play()
            last_ct = ct
            await asyncio.sleep(0.5)
        if stall:
            stall.end = now()
        return {"ended": False}


async def launch(headless: bool = True) -> tuple[Any, Browser]:
    pw = await async_playwright().start()
    browser = await pw.chromium.launch(executable_path=CHROME if Path(CHROME).exists() else None, headless=headless,
                                       args=["--autoplay-policy=no-user-gesture-required"])
    return pw, browser
