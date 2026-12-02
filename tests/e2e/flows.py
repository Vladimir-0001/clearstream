# ruff: noqa: E702, BLE001 - scenario scripts read as step lists; a failed step must still write its report
"""Clearstream user-flow scenarios: what real viewers do, checked end to end on a live deployment.

    python -I flows.py --base URL --creds CREDS.json --scenario NAME --out DIR

CREDS.json: {"v1": {"user": "...", "password": "..."}, ...} (temporary member accounts, mode 0600).
Scenarios: behaviors (quick flows and app-state checks), and whole-movie continuity runs: notld, carnival,
zorkan, larkspur, unplanned, ready, uhd. Results: DIR/NAME.jsonl (events) and DIR/NAME.summary.json.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from viewer import Report, Viewer, launch, now

FILMS = {  # query, card label prefix ("Title, year")
    "notld": ("Night of the Living Dead", "Night of the Living Dead, 1968"),
    "carnival": ("Carnival of Souls", "Carnival of Souls, 1962"),
    "zorkan": ("Zor-kan-zor", "Zor-kan-zor!, 1986"),
    "lantern": ("Lantern", "Lantern, 1977"),
    "nosferatu": ("Nosferatu", "Nosferatu, 1922"),
    "metropolis": ("Metropolis", "Metropolis, 1927"),
    "charade": ("Charade", "Charade, 1963"),
    "kid": ("The Kid", "The Kid, 1921"),
    "kinfall": ("Kinfall", "Kinfall, 2018"),
}
SERIES = {"larkspur": ("Larkspur", "Larkspur, 2018"), "hallowmark": ("Hallowmark", "Hallowmark, 2022")}


class Ctx:
    def __init__(self, args: argparse.Namespace, creds: dict[str, Any]) -> None:
        self.args, self.creds = args, creds

    async def viewer(self, browser: Any, who: str, profile: str, report: Report) -> Viewer:
        c = self.creds[who]
        v = Viewer(browser, self.args.base, c["user"], c["password"], profile, report)
        await v.open()
        return v


async def open_film(v: Viewer, key: str) -> None:
    query, label = FILMS[key]
    await v.page.goto(f"{v.base}/#/movies?q={query}")
    await _click_card(v, label)


async def open_series(v: Viewer, key: str) -> None:
    query, label = SERIES[key]
    await v.page.goto(f"{v.base}/#/series?q={query}")
    await _click_card(v, label)


async def _click_card(v: Viewer, label: str) -> None:
    card = v.page.locator(f'button.card[aria-label^="{label}"]').first
    await card.wait_for(state="attached", timeout=60000)
    await card.evaluate("el => { el.scrollIntoView({block: 'center'}); el.click(); }")
    await v.page.wait_for_selector(".primary-slot button", timeout=60000)
    await v.page.wait_for_function(
        "() => /Play|Resume/.test(document.querySelector('.primary-slot button')?.textContent || '')", timeout=90000)
    await asyncio.sleep(1.5)  # a viewer reads the page; warm-ups run meanwhile


async def csrf(v: Viewer) -> str:
    return (await v.api("/api/auth/session"))["csrf_token"]


async def continue_watching(v: Viewer) -> list[str]:
    rows = await v.api("/api/playback") or []
    return [(r.get("display") or {}).get("title") or r["media"]["title"] for r in rows]


async def downloads(v: Viewer) -> list[dict[str, Any]]:
    data = await v.api("/api/torrents") or {}
    return data.get("torrents", data) if isinstance(data, dict) else data


async def media_id_playing(v: Viewer) -> int | None:
    return await v.page.evaluate("""() => { const v = document.querySelector('#player-slot video');
        const m = (v?.currentSrc || v?.src || '').match(/media\\/(\\d+)\\//); return m ? +m[1] : null; }""")


async def saved_position(v: Viewer, media_id: int | None, title: str = "") -> float:
    """What Continue watching says for ``title`` (what the viewer sees); else the media item's own record."""
    if title:
        for row in await v.api("/api/playback") or []:
            name = ((row.get("display") or {}).get("title") or row["media"]["title"]).lower()
            if title.lower() in name:
                return float(row["position"])
    if not media_id:
        return 0.0
    data = await v.api(f"/api/playback/{media_id}") or {}
    return float(data.get("position") or 0)


async def last_media_id(v: Viewer) -> int | None:
    """The media item the player last loaded (from requests the page made)."""
    return await v.page.evaluate("""() => { const e = performance.getEntriesByType('resource').map(r => r.name)
        .filter(n => /\\/api\\/media\\/\\d+\\/(playback-info|display)/.test(n)).pop();
        const m = e && e.match(/media\\/(\\d+)\\//); return m ? +m[1] : null; }""")


# ---------------------------------------------------------------------------------------------- behaviors
async def behaviors(ctx: Ctx, browser: Any, r: Report) -> None:
    v = await ctx.viewer(browser, "v1", "phone", r)
    recs0 = await v.api("/api/entertainment/recommendations") or {}
    r.event("recs-before", because=(recs0.get("because") or {}).get("title"))

    # 1. Accidental plays: 2 s on a series, 10 s on a film, 70 s on another series.
    for kind, key, secs in (("series", "larkspur", 2), ("film", "lantern", 10), ("series", "hallowmark", 70)):
        await (open_series(v, key) if kind == "series" else open_film(v, key))
        ttp = await v.press_primary()
        r.event("accidental-play", title=key, seconds=secs, time_to_picture=ttp)
        await v.watch(secs)
        await v.close_player()
        await v.close_title()
        await asyncio.sleep(2)
        cw = await continue_watching(v)
        name = (SERIES.get(key) or FILMS.get(key))[0]
        r.check(f"accidental {secs}s play of {name} stays out of Continue watching",
                not any(name.lower() in t.lower() for t in cw), continue_watching=cw)
    recs = await v.api("/api/entertainment/recommendations") or {}
    because = (recs.get("because") or {}).get("title")
    r.check("a 70 s sample does not become 'Because you watched'", because != "Hallowmark", because=because)

    # 2. Open a title not in the library and back out: nothing downloads.
    before = {t["hash"] for t in await downloads(v)}
    await open_film(v, "nosferatu")
    await asyncio.sleep(10)
    await v.close_title()
    await asyncio.sleep(5)
    after = {t["hash"] for t in await downloads(v)}
    r.check("opening a title without pressing Play starts no download", not (after - before), new=sorted(after - before))

    # 3. Accidental Play on a title not in the library, closed after 2 s.
    await open_film(v, "nosferatu")
    await v.page.click(".primary-slot button")
    await asyncio.sleep(2)
    await v.close_player()
    await v.close_title()
    await asyncio.sleep(20)
    left = [t for t in await downloads(v) if t["hash"] not in before]
    r.check("a Play closed after 2 s leaves no download running", not left,
            left=[{"name": t.get("name"), "progress": t.get("progress")} for t in left])

    # 4. Impatient viewer: Play, close while preparing, Play again, twice.
    before = {t["hash"] for t in await downloads(v)}
    await open_film(v, "metropolis")
    for _ in range(2):
        await v.page.click(".primary-slot button")
        await asyncio.sleep(3)
        await v.close_player()
        await asyncio.sleep(1)
    ttp = await v.press_primary(limit=120)
    started = [t for t in await downloads(v) if t["hash"] not in before]
    r.check("repeated Play presses do not pile up copies", len(started) <= 2, copies=len(started), time_to_picture=ttp)
    if ttp > 0:
        await v.watch(20)
    await v.close_player()
    await v.close_title()

    # 5. Halfway, stop, come back after the server session has expired (MP4 direct, then converted MKV).
    for key, half in (("notld", 48 * 60), ("carnival", 39 * 60)):
        await open_film(v, key)
        ttp = await v.press_primary()
        await v.watch(20)
        await v.seek(half)
        await v.watch(60, cause="seek")
        shown = await v.position()
        mid = await last_media_id(v)
        await v.close_player()
        await asyncio.sleep(2)
        saved = await saved_position(v, mid, FILMS[key][0])
        r.check(f"{key}: position saved on close", abs(saved - shown) <= 10, shown=shown, saved=saved)
        await v.close_title()
        await asyncio.sleep(200)  # past the 180 s idle teardown of the server's session
        await open_film(v, key)
        btn = await v.primary()
        r.check(f"{key}: title offers Resume near the saved point", btn["text"].startswith("Resume"), button=btn)
        v.received = 0
        ttp = await v.press_primary()
        pos = await v.position()
        await v.watch(30, cause="resume")
        r.check(f"{key}: resume starts where the viewer stopped (±15 s)", abs(pos - saved) <= 15,
                saved=saved, started_at=pos, time_to_picture=ttp)
        r.check(f"{key}: resuming does not re-fetch the film (first 30 s < 80 MB)", v.received < 80e6,
                bytes=v.received)
        # 6. Close right after a seek: the saved point is the new one.
        await v.seek(half + 20 * 60)
        await asyncio.sleep(1.5)
        await v.close_player()
        await asyncio.sleep(2)
        saved2 = await saved_position(v, mid, FILMS[key][0])
        r.check(f"{key}: closing right after a seek keeps the new position", abs(saved2 - (half + 20 * 60)) <= 10,
                saved=saved2)
        await v.close_title()

    # 7. Watch to the end credits: out of Continue watching; Play starts over.
    await open_film(v, "carnival")
    await v.press_primary()
    dur = (await v.page.evaluate("() => +document.querySelector('#player-slot .player-seek')?.max")) or 0
    await v.seek(dur - 75)
    end = await v.watch(240, until_end=True, cause="seek")
    r.check("carnival: plays through to the end", end.get("ended", False))
    await v.close_player()
    await v.close_title()
    await asyncio.sleep(3)
    cw = await continue_watching(v)
    r.check("a finished film leaves Continue watching", not any("carnival" in t.lower() for t in cw), cw=cw)
    await open_film(v, "carnival")
    btn = await v.primary()
    r.check("a finished film offers Play from the start", btn["text"].startswith("Play"), button=btn)
    await v.close_title()

    # 8. Remove from Continue watching, then watch again.
    mid = None
    for row in await v.api("/api/playback") or []:
        if "night" in ((row.get("display") or {}).get("title") or row["media"]["title"]).lower():
            mid = row["media"]["id"]
    if mid:
        token = await csrf(v)
        await v.page.request.delete(f"{v.base}/api/playback/{mid}", headers={"X-CSRF-Token": token})
        cw = await continue_watching(v)
        r.check("removed from Continue watching", not any("night" in t.lower() for t in cw))
        await open_film(v, "notld")
        await v.press_primary()
        await v.watch(20)
        await v.close_player()
        await v.close_title()
        cw = await continue_watching(v)
        r.check("watching again brings it back", any("night" in t.lower() for t in cw), cw=cw)

    # 9. Finish episode 1: the show should offer episode 2 next.
    await open_series(v, "larkspur")
    await v.press_primary()
    dur = (await v.page.evaluate("() => +document.querySelector('#player-slot .player-seek')?.max")) or 0
    await v.seek(dur - 60)
    end = await v.watch(200, until_end=True, cause="seek")
    await v.close_player()
    await v.close_title()
    await open_series(v, "larkspur")
    btn = await v.primary()
    r.check("after finishing S1E1 the show offers S1E2", "E2" in btn["text"] or "E 2" in btn["text"], button=btn,
            ended=end.get("ended"))
    await v.close_title()

    # 10. Another family member, and the same account on a second device.
    other = await ctx.viewer(browser, "v2", "laptop", r)
    cw2 = await continue_watching(other)
    r.check("another account's Continue watching is its own", not cw2, cw=cw2)
    await other.close()
    second = await ctx.viewer(browser, "v1", "laptop", r)
    await open_film(second, "notld")
    btn = await second.primary()
    r.check("the same account on a second device offers Resume", btn["text"].startswith("Resume"), button=btn)
    await second.close()
    await v.close()


# ---------------------------------------------------------------------------------------------- whole films
async def notld(ctx: Ctx, browser: Any, r: Report) -> None:
    """Laptop, MP4 played directly. Short pause, long pause, network drop, seek back, to the end."""
    v = await ctx.viewer(browser, "v3", "laptop", r)
    await open_film(v, "notld")
    r.event("time-to-picture", seconds=await v.press_primary())
    await v.watch(600)
    await v.pause(); await asyncio.sleep(30); await v.play()
    await v.watch(1200, cause="resume")
    await v.pause(); await asyncio.sleep(600); await v.play()
    await v.watch(1200, cause="resume")
    await v.network(False); await asyncio.sleep(20); await v.network(True)
    await v.watch(600, cause="network")
    await v.seek(max(0, await v.position() - 120))
    end = await v.watch(None, until_end=True, cause="seek")
    r.check("notld: watched to the end", end.get("ended", False))
    await v.close()


async def carnival(ctx: Ctx, browser: Any, r: Report) -> None:
    """Phone, MKV remuxed to HLS. Phone locked 10 min while paused, big seek, rapid scrubbing, to the end."""
    v = await ctx.viewer(browser, "v4", "phone", r)
    await open_film(v, "carnival")
    r.event("time-to-picture", seconds=await v.press_primary())
    await v.watch(900)
    await v.pause()
    await v.freeze(600)  # the server tears idle sessions down after 180 s
    t0 = now(); await v.play()
    out = await v.watch(120, cause="resume")
    r.check("carnival: playback resumes after the phone was locked 10 min", not out.get("closed"),
            after=round(now() - t0, 1))
    await v.watch(1080)
    await v.seek(await v.position() + 600)
    await v.watch(900, cause="seek")
    p = await v.position()
    for delta in (60, 180, 150):  # scrubbing around to find a scene
        await v.seek(p + delta); await asyncio.sleep(1)
    end = await v.watch(None, until_end=True, cause="seek")
    r.check("carnival: watched to the end", end.get("ended", False))
    await v.close()


async def zorkan(ctx: Ctx, browser: Any, r: Report) -> None:
    """Phone, 133-min MKV. Watch half, stop, come back two hours later on a fresh page, finish."""
    v = await ctx.viewer(browser, "v5", "phone", r)
    await open_film(v, "zorkan")
    r.event("time-to-picture", seconds=await v.press_primary())
    await v.watch(66 * 60)
    stopped = await v.position()
    await v.close_player()
    await v.close()
    r.event("stopped", pos=stopped)
    await asyncio.sleep(ctx.args.come_back)
    v = await ctx.viewer(browser, "v5", "phone", r)
    await open_film(v, "zorkan")
    btn = await v.primary()
    r.check("zorkan: hours later the title offers Resume", btn["text"].startswith("Resume"), button=btn)
    v.received = 0
    ttp = await v.press_primary()
    pos = await v.position()
    r.check("zorkan: resumes where it stopped (±15 s)", abs(pos - stopped) <= 15, stopped=stopped, started=pos,
            time_to_picture=ttp)
    await v.watch(60, cause="resume")
    r.check("zorkan: resume did not re-fetch the film (first 60 s < 120 MB)", v.received < 120e6, bytes=v.received)
    end = await v.watch(None, until_end=True)
    r.check("zorkan: watched to the end", end.get("ended", False))
    await v.close()


async def larkspur(ctx: Ctx, browser: Any, r: Report) -> None:
    """Phone, two episodes back to back."""
    v = await ctx.viewer(browser, "v6", "phone", r)
    for ep in (1, 2):
        await open_series(v, "larkspur")
        btn = await v.primary()
        r.event("episode-button", button=btn)
        if ep == 2 and "E2" not in btn["text"]:
            # Fall back to the episode list, as a viewer would.
            await v.page.evaluate("""() => [...document.querySelectorAll('.episode')].find(e => e.querySelector('.episode-num')
                ?.textContent.trim() === '2')?.querySelector('button')?.click()""")
            v.playing_intent = True
            ttp = await v.wait_picture(now(), 600)
        else:
            ttp = await v.press_primary()
        r.event("time-to-picture", episode=ep, seconds=ttp)
        end = await v.watch(None, until_end=True)
        r.check(f"larkspur: episode {ep} watched to the end", end.get("ended", False))
        await v.close_player()
        await v.close_title()
    await v.close()


async def unplanned(ctx: Ctx, browser: Any, r: Report) -> None:
    """Laptop, a film not on the NAS: Play, then watch the whole film while it downloads."""
    v = await ctx.viewer(browser, "v7", "laptop", r)
    await open_film(v, ctx.args.film or "charade")
    ttp = await v.press_primary()
    r.event("time-to-picture", seconds=ttp)
    if ttp < 0:
        r.check("unplanned: picture appeared", False)
        await v.close()
        return
    end = await v.watch(None, until_end=True)
    r.check("unplanned: watched to the end while downloading", end.get("ended", False))
    await v.close()


async def ready(ctx: Ctx, browser: Any, r: Report) -> None:
    """Laptop, a My List film whose opening was fetched ahead: the whole film."""
    v = await ctx.viewer(browser, "v8", "laptop", r)
    await open_film(v, ctx.args.film or "kid")
    r.event("time-to-picture", seconds=await v.press_primary())
    await v.watch(900)
    await v.seek(await v.position() + 300)
    end = await v.watch(None, until_end=True, cause="seek")
    r.check("ready: watched to the end", end.get("ended", False))
    await v.close()


async def uhd(ctx: Ctx, browser: Any, r: Report) -> None:
    """Laptop, 4K HEVC HDR re-encoded live: 20 minutes."""
    v = await ctx.viewer(browser, "v3", "laptop", r)
    await open_film(v, "kinfall")
    r.event("time-to-picture", seconds=await v.press_primary())
    await v.watch(1200)
    await v.close()


async def smoke(ctx: Ctx, browser: Any, r: Report) -> None:
    """Two minutes through every harness action, to check the harness itself."""
    v = await ctx.viewer(browser, "v2", "phone", r)
    await open_film(v, "carnival")
    r.event("time-to-picture", seconds=await v.press_primary())
    await v.watch(15)
    await v.seek(await v.position() + 300)
    await v.watch(15, cause="seek")
    await v.pause(); await v.freeze(10); await v.play()
    await v.watch(10, cause="resume")
    await v.network(False); await asyncio.sleep(5); await v.network(True)
    await v.watch(15, cause="network")
    mid = await last_media_id(v)
    shown = await v.position()
    await v.close_player()
    await asyncio.sleep(2)
    r.check("smoke: position saved", abs(await saved_position(v, mid) - shown) <= 10, media=mid, shown=shown)
    await v.close_title()
    await open_film(v, "carnival")
    r.check("smoke: Resume offered", (await v.primary())["text"].startswith("Resume"))
    await v.close()


SCENARIOS = {f.__name__: f for f in (smoke, behaviors, notld, carnival, zorkan, larkspur, unplanned, ready, uhd)}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--creds", required=True)
    ap.add_argument("--scenario", required=True, choices=sorted(SCENARIOS))
    ap.add_argument("--out", required=True)
    ap.add_argument("--film", default="")
    ap.add_argument("--come-back", type=float, default=7200.0)
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    creds = json.loads(Path(args.creds).read_text())
    r = Report(args.scenario)
    pw, browser = await launch()
    t0 = now()
    try:
        await SCENARIOS[args.scenario](Ctx(args, creds), browser, r)
    except Exception as exc:  # the report must still be written
        r.errors.append(f"scenario aborted: {type(exc).__name__}: {str(exc)[:300]}")
        r.event("aborted", error=str(exc)[:300])
    finally:
        summary = {"scenario": args.scenario, "wall_minutes": round((now() - t0) / 60, 1), **r.summary()}
        (out / f"{args.scenario}.summary.json").write_text(json.dumps(summary, indent=1))
        (out / f"{args.scenario}.events.json").write_text(json.dumps(r.events))
        print(json.dumps(summary), flush=True)
        await browser.close()
        await pw.stop()


if __name__ == "__main__":
    asyncio.run(main())
