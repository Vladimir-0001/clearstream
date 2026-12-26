"""Real-life sittings: what a person does on the site, and what they would notice (docs/PERSONA-KIT.md).

Each session is ``async def name(p: Person, **options)``; the names are the ones in ``personas.RECIPES``. A session
does things at the persona's pace and calls ``p.finding(severity, text)`` for what a person would call wrong. Waits are
real time times ``p.scale`` (a smoke run uses a small scale; a real run is 1.0). Nothing here presses a download
unless the run allows it (``p.allow_download``), and nothing presses a destructive control (``personas.DANGEROUS``).
"""

from __future__ import annotations

import asyncio
import re
import time
from urllib.parse import parse_qs, urlsplit

import personas

PLAY_RX = r"^(Play|Resume)\b"
PLAYER = "#player-dialog[open]"


def secs(p, seconds: float, floor: float = 0.5) -> float:
    return max(floor, seconds * p.scale)


async def wait_until(p, fn, timeout_s: float, every_s: float = 0.5):
    """Poll an async predicate; return its truthy value or None at the timeout."""
    end = time.time() + timeout_s
    while time.time() < end:
        v = await fn()
        if v:
            return v
        await asyncio.sleep(every_s)
    return None


# ----- the film's own timeline (docs/PERSONA-HLS.md)
# A converted stream is an event HLS the app re-anchors: it loads a new playlist at an offset, the element's currentTime
# starts again near 0, and the element's duration is only what has been produced so far. The app's position is
# offset + currentTime, and its Seek slider carries that position and the whole film's length (person.VIDEO_JS: pos,
# dur). Judge where the film is by the slider, and judge motion by the element's time only between two samples on the
# same load with no seek between them.
ORIGIN_SLACK_S = 2.0  # the slider shows whole seconds; the element's time has tenths


def where(v: dict) -> float:
    """Where the film is, in the film's own seconds; the element's time when the app does not show a position."""
    pos = v.get("pos")
    return float(pos) if pos is not None else float(v.get("t") or 0)


def length(v: dict) -> float:
    """How long the whole film is; the element's (possibly still growing) duration when the app does not know."""
    dur = v.get("dur")
    return float(dur) if dur and dur > 1 else float(v.get("d") or 0)


def auto_next(a: dict, b: dict, interval: float) -> bool:
    """Allow one watch interval on either side of the player's earliest possible credits handoff."""
    duration = a.get("dur")
    if not b.get("nextEpisode") or not duration or a.get("pos") is None:
        return False
    earliest = max(duration * 0.85, duration - 600)
    return where(a) + interval >= earliest and where(b) <= interval + ORIGIN_SLACK_S


def same_origin(a: dict, b: dict) -> bool:
    """True when both samples are on one load of one timeline: no seek, no fresh load, no re-anchor between them."""
    if b.get("nextEpisode"):
        return False
    if a.get("seeks") != b.get("seeks") or a.get("loads") != b.get("loads") or b.get("seeking"):
        return False
    if a.get("pos") is not None and b.get("pos") is not None:
        return abs((a["pos"] - a["t"]) - (b["pos"] - b["t"])) <= ORIGIN_SLACK_S
    return True


def advanced(a: dict, b: dict) -> float | None:
    """How far the picture moved from ``a`` to ``b``; None when a seek or re-anchor between them makes t meaningless."""
    return b["t"] - a["t"] if same_origin(a, b) else None


async def moving_now(p, gap_s: float = 3.0, tries: int = 3) -> tuple[bool | None, dict | None]:
    """Is the picture moving right now? Two samples ``gap_s`` apart on one timeline. Returns (moved, last sample);
    moved is None when every pair straddled a seek or re-anchor."""
    a = await p.vstate()
    for _ in range(tries):
        await asyncio.sleep(gap_s)
        b = await p.vstate()
        if a is None or b is None:
            return None, b
        step = advanced(a, b)
        if step is not None:
            return (not b["paused"] and step >= 0.3 * gap_s), b
        a = b
    return None, a


def title_key(label: str) -> str:
    """Play becomes Resume after progress is saved. Keep the episode number."""
    pickup = re.fullmatch(r"Continue (.+) here, from .+", label, re.I)
    if pickup:
        return pickup[1].casefold()
    return re.sub(PLAY_RX, "", label, flags=re.I).strip().casefold() or label.casefold()


async def open_player(p, timeout_s: float = 25.0, tries: int = 5) -> bool:
    """Play something, as a person would: the first Play or Resume button on Home (then Library, then Movies) that has
    not already failed; if that film cannot be played, close it (a finding, once per film) and try the next one. True
    once a picture is moving."""
    if await p.player_open():  # a person starts a new sitting from a screen, not inside the last film
        await close_player(p)
    broken = p.state.setdefault("broken", set())
    pages = ["/", "/#/library", "/#/movies", "/#/tv"]
    for i in range(tries):
        btns = p.page.get_by_role("button", name=re.compile(PLAY_RX, re.I))
        pick = label = None
        where = "/"
        for page in pages[(i if i < len(pages) else 0):] + pages[:i]:
            where = page
            await p.goto(page)
            n = await wait_until(p, btns.count, 8) or 0
            for k in range(n):
                lab = await btns.nth(k).get_attribute("aria-label") or await btns.nth(k).inner_text()
                if title_key(lab) not in broken:
                    pick, label = btns.nth(k), lab
                    break
            if pick is not None:
                break
        if pick is None:
            break
        if not await p.tap(pick, f"Play: {label[:80]}"):
            continue  # not pressable just now (still drawing, or covered): not the film's fault
        if not await wait_until(p, p.player_open, timeout_s):
            broken.add(title_key(label))
            p.finding("P2", f"pressed Play on {label[:80]!r} and no player opened in {timeout_s:.0f} s",
                      seen=(await p.text())[:160])
            await p.shot("no-player-opened")
            continue
        if await wait_playing(p, quiet=True):
            p.state["good"] = (where, label)  # a film known to play, for sessions that need to press it again
            return True
        err = (await p.text(PLAYER))[:160]
        broken.add(title_key(label))
        p.finding("P2", f"{label[:80]!r} would not play", seen=err)
        p.read(err, "the player's error")
        await p.shot("would-not-play")
        await close_player(p)
    p.finding("P1", "could not get a picture from anything on Home, Library, Movies or TV")
    return False


async def wait_playing(p, timeout_s: float | None = None, quiet: bool = False) -> dict | None:
    """Wait for real frames, as a person waits for the picture. Returns the video state, or None (and a finding,
    unless ``quiet``)."""
    limit = timeout_s or max(10.0, p.persona.patience_s)
    t0 = time.time()

    previous = None

    async def moving():
        nonlocal previous
        v = await p.vstate()
        if v and v["error"]:
            return {"failed": v}
        if v and v["rs"] >= 3 and not v["paused"] and v["w"] and v["t"] > 0.3 and not v.get("seeking"):
            # A seek or a fresh load moves t without a single frame shown: only motion on one timeline counts.
            if previous is not None and same_origin(previous, v) and v["t"] > previous["t"]:
                return v
            previous = v
        else:
            previous = None
        err = p.page.locator(f"{PLAYER} .player-error")
        if await err.count() and await err.first.is_visible() and (await err.first.inner_text()).strip():
            return {"failed": {"text": (await err.first.inner_text())[:200]}}
        return None

    v = await wait_until(p, moving, limit, 0.4)
    took = round(time.time() - t0, 1)
    if not v or "failed" in v:
        if not quiet:
            what = f"the picture did not start in {took} s" if not v else "the player showed an error"
            p.finding("P1", what, seen=(await p.text(PLAYER))[:200])
            await p.shot("no-picture")
        return None
    p.mark(f"picture after {took} s")
    if took > 15 and not quiet:
        p.finding("P2", f"{took} s from Play to a picture (a person gives up around 15 s)")
    return v


async def pause(p) -> bool:
    await p.wake_controls()
    if await p.tap(p.page.locator(f'{PLAYER} button[aria-label="Pause"]'), "Pause", 3000):
        return True
    p.mark("no Pause button seen; pressed Space like a person at a keyboard")
    await p.page.keyboard.press("Space")
    return True


async def resume(p) -> bool:
    await p.wake_controls()
    if await p.tap(p.page.locator(f'{PLAYER} button[aria-label="Play"]'), "Play (resume)", 3000):
        return True
    await p.page.keyboard.press("Space")
    return True


async def close_player(p) -> None:
    await p.wake_controls()
    closer = p.page.locator(f'{PLAYER} button[aria-label="Close player"], {PLAYER} button[aria-label="Close"]')
    if not await p.tap(closer, "close the player", 3000):
        await p.page.keyboard.press("Escape")
    await asyncio.sleep(0.8)


async def seek_to(p, frac: float, label: str) -> bool:
    """Wake and remeasure once if the slider is covered. Never tap through an overlay."""
    bar = p.page.locator(f"{PLAYER} input.player-seek").first
    for _ in range(2):
        await p.wake_controls()
        if not await bar.count():
            continue
        handle = await bar.element_handle(timeout=2000)
        box = await handle.bounding_box()
        if not box:
            continue
        target = {"x": box["x"] + box["width"] * frac - 1, "y": box["y"], "width": 2, "height": box["height"]}
        if await p.tap_box(target, handle):
            p.mark(f"scrub to {frac:.1%} ({label})")
            return True
    p.mark(f"no reachable seek bar for {label}")
    return False


# ----- sessions

async def watch(p, minutes: float = 10) -> None:
    """Watch for real: sample the picture every 20 s; a stall, a jump back to the start, dropped frames, an error."""
    if not await open_player(p) or not await wait_playing(p):
        return
    total = secs(p, minutes * 60, 4)
    every = max(2.0, 20 * p.scale)
    last = await p.vstate()
    stalled_s = 0.0
    dropped_bad = False
    end = time.time() + total
    replacements = 0
    unproven = 0  # samples in a row that straddled a seek or re-anchor
    await p.shot("watch-start")
    while time.time() < end:
        await asyncio.sleep(every)
        v = await p.vstate()
        if v is None:
            p.finding("P1", "the player disappeared while watching", seen=(await p.text())[:200])
            await p.shot("player-gone")
            return
        p.log("video.jsonl", v)
        if v["error"]:
            p.finding("P1", f"the video errored while watching (code {v['error']})")
            await p.shot("watch-error")
            return
        handoff = auto_next(last, v, every)
        if handoff:
            # The counter and playhead now belong to another episode. Do not count the change as motion.
            p.mark("the next episode opened while watching")
            stalled_s = 0.0
            dropped_bad = False
            moved = None
        else:
            if where(v) < where(last) - 5 and not v["ended"]:
                p.finding("P1", f"the film jumped back from {where(last):g} s to {where(v):g} s by itself")
            moved = advanced(last, v)
        if moved is None and not handoff:
            # The app re-anchored (or something seeked) between samples, so t restarted. That is not a stall and not
            # motion: hold the count once; a picture that keeps reloading without getting anywhere still stalls.
            unproven += 1
            moved = (where(v) - where(last)) if unproven > 1 else None
        else:
            unproven = 0
        if moved is None:
            pass
        elif not v["paused"] and moved < every * 0.3 and not v["ended"]:
            stalled_s += every
        else:
            stalled_s = 0.0
        if stalled_s >= 2 * every and stalled_s - every < 2 * every:
            p.finding("P1" if stalled_s >= 60 else "P2", f"the picture has not moved for ~{int(stalled_s)} s",
                      state=v)
            await p.shot("watch-stalled")
        if stalled_s >= 3 * every:
            # Record the stall first. Spend the rest of the sitting on another title.
            _, label = p.state.pop("good")
            p.state["broken"].add(title_key(label))
            p.state.pop("autoplay_target", None)
            p.state.pop("last_t", None)
            await close_player(p)
            if replacements >= 2 or end - time.time() < every:
                return
            replacements += 1
            if not await open_player(p):
                return
            last = await p.vstate()
            stalled_s = 0.0
            unproven = 0
            dropped_bad = False
            continue
        if v["total"] and v["dropped"] is not None and v["total"] > 300 and v["dropped"] / v["total"] > 0.05 \
                and not dropped_bad:
            dropped_bad = True
            p.finding("P2", f"{v['dropped']} of {v['total']} frames dropped", state=v)
        if v["ended"]:
            p.mark("the film ended while watching")
            break
        last = v
    final = await p.vstate()
    p.state.pop("autoplay_target", None)
    p.state["last_t"] = where(final) if final else None
    await p.shot("watch-end")


async def subtitles(p) -> None:
    """Change the subtitles mid-film: the picture must keep its place."""
    if not await open_player(p) or not await wait_playing(p):
        return
    await asyncio.sleep(secs(p, 8, 2))
    await p.wake_controls()
    btn = p.page.locator(f'{PLAYER} button[aria-label^="Subtitles"]')
    if not await btn.count() or not await btn.first.is_visible():
        p.finding("note", "no Subtitles button on this film")
        return
    before = await p.vstate()
    await p.tap(btn, "Subtitles")
    items = p.page.locator(f'{PLAYER} [role=menu][aria-label="Subtitles"] [role=menuitemradio]')
    n = await items.count()
    labels = [(await items.nth(i).inner_text()).strip() for i in range(n)]
    p.mark(f"subtitle choices: {labels}")
    await p.shot("subtitles-menu")
    p.read(" ".join(labels), "the subtitles menu")
    pick = None
    for i in range(n):
        if (await items.nth(i).get_attribute("aria-checked")) != "true" and not re.fullmatch(r"off", labels[i], re.I):
            pick = i
            break
    if pick is None:
        p.finding("note", "only one subtitle choice, nothing to change")
        return
    await p.tap(items.nth(pick), f"subtitles: {labels[pick]}")
    await asyncio.sleep(secs(p, 4, 2))
    after = await p.vstate()
    if before and after:
        if where(after) < where(before) - 3:
            p.finding("P1", f"changing the subtitles sent the film back from {where(before):g} s to {where(after):g} s")
        if after["paused"] and not before["paused"]:
            p.finding("P2", "changing the subtitles paused the film")
        shown = (await btn.first.get_attribute("aria-label")) or ""
        if labels[pick].lower() not in shown.lower():
            p.finding("P2", f"picked {labels[pick]!r} and the button says {shown!r}")
    await p.shot("subtitles-after")
    if (await items.count()) and await p.page.locator(f'{PLAYER} [role=menu][aria-label="Subtitles"]').is_visible():
        await p.page.keyboard.press("Escape")


async def pause_leave(p, away_s: float = 60) -> None:
    """Pause, leave the tab for a while, come back: it should be paused where it was, and play on one press."""
    if not await open_player(p) or not await wait_playing(p):
        return
    await asyncio.sleep(secs(p, 5, 2))
    await pause(p)
    await asyncio.sleep(1.0)
    v0 = await p.vstate()
    p.mark(f"paused at {v0 and where(v0)}; leaving for {away_s} s")
    if v0 and not v0["paused"]:
        p.finding("P1", "pressed Pause and the film kept playing", state=v0)
        await p.shot("pause-did-nothing")
    other = await p.ctx.new_page()
    await other.goto("about:blank")
    await asyncio.sleep(secs(p, away_s, 3))
    await other.close()
    await p.page.bring_to_front()
    await p.think()
    v1 = await p.vstate()
    if v1 is None:
        p.finding("P1", "came back and the player was gone")
        return
    if v0 and where(v1) < where(v0) - 2:
        p.finding("P1", f"came back and the film was at {where(v1):g} s, not {where(v0):g} s")
    if v0 and not v1["paused"]:
        p.finding("P2", "paused, left, and the film was playing when I came back")
    if v1["paused"]:
        await resume(p)
    await asyncio.sleep(secs(p, 6, 3))
    v2 = await p.vstate()
    if v2 and v2["paused"] and v1["paused"]:  # a person whose press did nothing presses again
        p.mark("the first Play press did nothing; pressing again")
        await resume(p)
        await asyncio.sleep(secs(p, 6, 3))
        v3 = await p.vstate()
        if v3 and not v3["paused"]:
            p.finding("P2", "the first press of Play after coming back did nothing; the second worked", state=v2)
            v2 = v3
    if v2 and v1 and (v2["paused"] or where(v2) <= where(v1) + 1):
        p.finding("P1", "came back and the film did not move", state=v2)
        await p.shot("resume-stuck")
    p.state.pop("autoplay_target", None)
    p.state["last_t"] = v2 and where(v2)
    await p.shot("pause-leave-end")


def _watch_key(url: str) -> int | None:
    """Compare the player target across Home navigation. Keep only a process-local hash, never log it."""
    path, _, query = urlsplit(url).fragment.partition("?")
    match = re.fullmatch(r"/?watch/([0-9]+)", path)
    target = match[1] if match else parse_qs(query).get("watch", [""])[0]
    return hash(("watch", target)) if re.fullmatch(r"[0-9]+", target) else None


async def episode_end(p) -> None:
    """Let it end: what does a person see next? (a next-episode offer, the end of the film, or a black box)"""
    if not await open_player(p) or not await wait_playing(p):
        return
    v = await p.vstate()
    # A converted stream's element duration is only what has been produced so far; the slider knows the whole film.
    dur = length(v) if v else 0.0
    if not v or dur < 30:
        p.finding("note", f"too short to run to the end ({dur:g} s)")
        return
    if v.get("dur") is None:
        p.mark("the player does not show the film's length; using the video's own duration")
    # A real tap on the Seek slider, like a person dragging to the end. Aim ~40 s before the end (never past 98.5 %:
    # a tap at the very edge lands on the last second, and taps are a few pixels wide).
    frac = min(0.985, max(0.5, 1 - 40 / dur))
    if not await seek_to(p, frac, "near the end"):
        p.finding("P2", "the seek bar was covered or missing after waking the controls twice")
        await p.shot("end-seek-covered")
        return
    target = frac * dur

    async def landed():
        s = await p.vstate()
        return s if s and where(s) >= target - max(30.0, 0.02 * dur) else None

    at = await wait_until(p, landed, 25, 1.0)
    if at is None:
        s = await p.vstate()
        p.finding("P2", f"pressed the seek bar near the end ({target:.0f} of {dur:.0f} s) and the film stayed at "
                        f"{s and where(s)} s", state=s)
        await p.shot("end-seek-missed")
        return
    remaining = max(0.0, dur - where(at))
    p.mark(f"at {where(at):g} of {dur:g} s; {remaining:.0f} s to the end")
    outcome = None
    # The film plays in real time whatever the run's scale: wait for what is left, within reason.
    end = time.time() + max(secs(p, 90, 12), min(remaining + 30, 300))
    offered = bool(at.get("offer"))
    if offered:
        p.mark("Up next offered Play now")
    opened = False
    previous = last_position = at
    while time.time() < end and not outcome:
        await asyncio.sleep(1.0)
        v = await p.vstate()
        if v is None:
            # The old video can disappear while the new one is being attached.
            if not offered and not opened:
                outcome = "player closed by itself"
            previous = None
            continue
        if v["error"]:
            outcome = f"error code {v['error']}"
            break
        if not opened and auto_next(last_position, v, 5):
            opened = True
            p.mark("the next episode opened at the end")
        if opened:
            # The switch itself is never playback. Require progress on a single, unpaused load.
            if previous and not previous["paused"] and not previous.get("seeking"):
                step = advanced(previous, v)
                frames = previous.get("total")
                decoded = frames is None or (v.get("total") is not None and
                    v["total"] - (v.get("dropped") or 0) > frames - (previous.get("dropped") or 0))
                if step is not None and step >= 0.3 and decoded and not v["paused"] and v["rs"] >= 3 and v["w"]:
                    # Continue now belongs to the new episode, even if it hasn't reached the save threshold.
                    p.state["last_t"] = where(v)
                    p.state["autoplay_target"] = _watch_key(p.page.url)
                    outcome = "the next episode is playing"
        else:
            if v.get("dur") and where(v) >= where(last_position):
                last_position = v
            txt = await p.text(PLAYER)
            if re.search(r"still watching[?]", txt, re.I):
                outcome = "ended: Still watching?"
            elif offered or v.get("offer") or (re.search(r"up next", txt, re.I) and re.search(r"play now", txt, re.I)):
                if not offered:
                    p.mark("Up next offered Play now")
                offered = True
            elif v["ended"] or re.search(r"up next|watch again|replay|finished", txt, re.I):
                outcome = "ended: " + txt[:160]
        previous = v
    p.mark(f"end of film: {outcome}")
    await p.shot("episode-end")
    if not outcome and (offered or opened):
        p.finding("P2", "the next episode opened but never played" if opened else
                  "Up next offered Play now but I could not verify the next episode opened")
    elif not outcome:
        p.finding("P2", "ran to the end and nothing told me it was over (no end screen, no next episode, no close)")
    elif outcome.startswith("error"):
        p.finding("P1", f"the end of the film showed an {outcome}")
    p.read(outcome or "", "the end of the film")
    if await p.player_open():
        await close_player(p)
        if not (await p.text()):
            p.finding("P1", "after the end I closed the player and the page was blank")
        await p.shot("after-end-closed")


async def continue_watching(p) -> None:
    """Come back later: Home's Continue watching should resume where this person stopped."""
    await p.goto("/")
    # The first item can be a single surface with a separate Resume button and no shelf heading.
    row = p.page.locator(
        "#home-hero.is-pickup .pickup-go:visible, "
        "#continue-shelf:not([inert]) .continuity-play:visible, "
        "#continue-shelf:not([inert]) button.card:not(.is-skeleton, .card-next-up):visible"
    )
    if not await wait_until(p, row.count, secs(p, 12, 4)):
        # The server lists a film in Continue watching after 120 s of watching (app/routers/playback.py).
        long_enough = (p.state.get("last_t") or 0) > 125
        p.finding("P2" if long_enough else "note",
                  "Home has no Continue watching row after watching a film" if long_enough
                  else f"no Continue watching row; only {p.state.get('last_t')} s watched (it needs 120 s)")
        await p.shot("no-continue-row")
        return
    await p.shot("continue-row")
    resume = None
    for i in range(await row.count()):
        candidate = row.nth(i)
        label = await candidate.get_attribute("aria-label") or await candidate.inner_text()
        if title_key(label) not in p.state.get("broken", set()):
            resume = candidate
            break
    if resume is None:
        p.finding("note", "only previously failed titles were available to resume")
        return
    if not await p.tap(resume, "the first Continue watching card"):
        p.finding("P2", "the Continue watching action was covered")
        return
    if not await p.player_open():
        btn = p.page.locator("#title-dialog[open]").get_by_role("button", name=re.compile(PLAY_RX, re.I))
        if await btn.count():
            await p.tap(btn, "Resume")
    if not await wait_until(p, p.player_open, 20):
        p.finding("P1", "pressed Continue watching and no player opened")
        await p.shot("continue-no-player")
        return
    v = await wait_playing(p)
    if not v:
        return
    last = p.state.get("last_t")
    p.mark(f"resumed at {where(v):g} s; I stopped at {last}")
    if "autoplay_target" in p.state:
        expected = p.state["autoplay_target"]
        actual = _watch_key(p.page.url)
        if expected is None or actual is None:
            p.finding("P2", "could not verify the episode after autoplay")
        elif expected != actual:
            p.finding("P1", "Continue watching opened a different file after autoplay")
        elif abs(where(v) - last) > 20:
            p.finding("P1", f"Continue watching started at {where(v):g} s after autoplay; I stopped at {last:g} s")
    elif last and last > 30 and where(v) < last - 20:
        p.finding("P1", f"Continue watching started at {where(v):g} s; I stopped at {last} s")
    await p.shot("continue-playing")


def _title_pattern(query: str) -> re.Pattern:
    # Playwright applies this to the name alone, without year, badges or plot.
    return re.compile(r"^\s*" + r"\s+".join(map(re.escape, query.split())) + r"\s*$", re.I)


def _title_rows(p, query: str, *, full: bool = False):
    if full:
        rows, name = "#search-results .card:not(.is-skeleton)", ".card-title"
    else:
        rows, name = "#search-suggest [role=option]:not(.suggest-all)", ".suggest-text > span:first-child"
    title = p.page.locator(name + ":visible").filter(has_text=_title_pattern(query))
    return p.page.locator(rows + ":visible").filter(has=title)


async def search_like_a_parent(p, query: str = "cast away") -> None:
    """Check the intended title, including after dropping a letter and pressing Enter."""
    await p.goto("/")
    slip = query[:-2] + query[-1:] if len(query) >= 4 else query
    suggestions = _title_rows(p, query)
    for q in dict.fromkeys((query, slip)):
        await p.type_in("#global-q", q)
        t0 = time.monotonic()
        patience = 6.0 if q != query else max(6.0, p.persona.patience_s * p.scale)
        got = await wait_until(p, suggestions.count, patience)
        took = round(time.monotonic() - t0, 1)
        txt = await p.text("#search-suggest")
        p.read(txt, "search results")
        await p.shot(f"search-{q[:12]}")
        if not got and q != query:
            await p.page.keyboard.press("Enter")
            full = await wait_until(p, _title_rows(p, query, full=True).count, 8)
            outcome = "full results showed the title" if full else "title missing from full results after 8 s"
            p.finding("P3" if full else "P2", f"typed the slip {q!r}: no matching suggestion, {outcome}")
            await p.shot(f"search-{q[:12]}-full")
        elif not got:
            p.finding("P1", f"typed {q!r} and no matching suggestion appeared in {took} s")
        elif took > 6:
            p.finding("P2", f"{took} s before results for {q!r}")
        await p.page.locator("#global-q").fill("")
    await p.type_in("#global-q", query)
    if await wait_until(p, suggestions.count, 8):
        await p.tap(suggestions, "the matching title")
        await p.shot("search-first-result")
        p.read(await p.text("#title-dialog[open]") or await p.text(), "the title sheet")


async def getplay_wait(p, minutes: float = 3, query: str | None = None) -> None:
    """Press Get & play and wait like a person: what does it say, for how long, in what words?

    Stops at the rights question unless the run allows downloads: beta with its public-domain downloader (it only takes
    the films on app/public_domain_list/list.json, so the title is one of those: BETA-DOWNLOADS.md), or a sandbox with
    a fake or allow-listed source (``--query "cast away"`` for the fake releases' title)."""
    if not await p.page.locator("#title-dialog[open]").count():
        await search_like_a_parent(p, query or (p.rng.choice(personas.PUBLIC_DOMAIN_TITLES) if p.allow_download
                                                else "cast away"))
    btn = p.page.get_by_role("button", name=re.compile(personas.GET_PLAY, re.I))
    if not await btn.count():
        p.finding("note", "the title sheet has no Get & play (the film is already in the library?)")
        return
    if not p.allow_download:
        p.mark("not pressing Get & play: --allow-download was not given (beta, a sandbox with a fake source)")
        p.state["getplay_skipped"] = True
        await p.shot("getplay-not-pressed")
        return
    await p.tap(btn, "Get & play")
    ask = p.page.locator("dialog.modal[open]:not(#player-dialog):not(#title-dialog)")
    if await ask.count():
        p.mark("a question: " + (await ask.first.inner_text())[:160].replace("\n", " "))
        await p.tap(p.page.get_by_role("button", name=re.compile(r"I have the right", re.I)), "I have the right")
    total = secs(p, minutes * 60, 6)
    every = max(2.0, 5 * p.scale)
    seen: dict[str, float] = {}
    last_txt, same_since, t0 = "", time.time(), time.time()
    while time.time() - t0 < total:
        await asyncio.sleep(every)
        if await p.player_open():
            await wait_playing(p, 20)
            p.mark(f"playing after {round(time.time() - t0, 1)} s")
            if time.time() - t0 > 15 * max(p.scale, 0.3):
                p.finding("P2", f"{round(time.time() - t0)} s from Get & play to the picture")
            return
        txt = (await p.text("#title-dialog[open]")) or (await p.text())
        p.read(txt, "the Get & play wait", waiting=True)
        for w in personas.STUCK_WORDS:
            if w in txt.lower():
                seen.setdefault(w, time.time())
                if time.time() - seen[w] > max(20.0 * p.scale, 6.0) and f"stuck:{w}" not in p.state:
                    p.state[f"stuck:{w}"] = True
                    p.finding("P2", f"{w!r} on screen for {int(time.time() - seen[w])} s with nothing else to say")
            else:
                seen.pop(w, None)
        if txt != last_txt:
            last_txt, same_since = txt, time.time()
            p.log("getplay.jsonl", {"text": txt[:240]})
        elif time.time() - same_since > p.persona.patience_s * max(p.scale, 0.2) + 20 * p.scale:
            p.finding("P2", f"the screen said the same thing for {int(time.time() - same_since)} s", seen=txt[:200])
            same_since = time.time() + 1e9
    p.finding("P1", f"{minutes} min after Get & play there was still no film", seen=last_txt[:200])
    await p.shot("getplay-timeout")


async def network_drop(p, seconds: float = 45) -> None:
    """Wi-Fi goes away mid-film. The position must survive, and the film must come back on its own or with one press."""
    if not await open_player(p) or not await wait_playing(p):
        return
    await asyncio.sleep(secs(p, 10, 3))
    v0 = await p.vstate()
    await p.set_network("offline")
    p.mark(f"offline for {seconds} s at {v0 and where(v0)}")
    await asyncio.sleep(secs(p, seconds, 4))
    await p.shot("offline")
    mid = await p.vstate()
    txt = await p.text(PLAYER)
    p.read(txt, "the player while offline", waiting=True)
    await p.set_network(p.persona.network)
    await asyncio.sleep(secs(p, 20, 6))
    v1 = await p.vstate()
    await p.shot("online-again")
    if v1 is None:
        p.finding("P1", "after the connection came back the player was gone")
        return
    if v0 and where(v1) < where(v0) - 5:
        p.finding("P1", f"after a dropped connection the film restarted at {where(v1):g} s (was at {where(v0):g} s)")
    elif v0 and v1["paused"] is False:
        # The app reloads at its offset after a drop, so t restarts: compare samples on the new timeline instead.
        moved, now = await moving_now(p, secs(p, 3, 2))
        if moved is None and now is not None:
            moved = where(now) > where(v1) + 1  # it kept reloading: did it at least get somewhere?
        if moved is False:
            p.finding("P1", "the connection came back and the film never moved again", state=now or v1)
    if mid and v0 and not mid["paused"] and txt and not re.search(r"connect|reconnect|offline|buffer|waiting|loading",
                                                                     txt, re.I):
        p.finding("P3", "offline mid-film and the player said nothing about it", seen=txt[:160])


async def press_everything(p, max_clicks: int = 40) -> None:
    """Press what is on screen, near its middle, one at a time; leave alone what destroys or downloads."""
    await p.goto("/")
    pressed: set[str] = set()
    for i in range(max_clicks):
        ctl = [c for c in await p.controls()
               if not personas.is_dangerous(c["label"])
               and (p.allow_download or not personas.is_download(c["label"]))
               and (not c["href"] or c["href"].startswith(("#", "/")))
               and f"{c['tag']}:{c['label']}:{c['href']}" not in pressed]
        if not ctl:
            await p.goto("/#/library" if i % 2 else "/")
            pressed.clear()
            continue
        c = p.rng.choice(ctl)
        key = f"{c['tag']}:{c['label']}:{c['href']}"
        pressed.add(key)
        loc = p.page.locator(f'[data-pk="{c["i"]}"]')
        # The page may have moved since it was read: look at what is really there before pressing it.
        real = await loc.first.evaluate("(e) => e.getAttribute('aria-label') || e.innerText || e.title || ''") \
            if await loc.count() else ""
        if not real or personas.is_dangerous(real) or (not p.allow_download and personas.is_download(real)):
            p.mark(f"skipped {c['label']!r}: what is there now is {real[:40]!r}")
            continue
        if await p.tap(loc, f"{c['tag']} {c['label'] or c['href']}", 2500):
            body = await p.text()
            if len(body) < 20 and not await p.player_open():
                p.finding("P1", f"after pressing {c['label']!r} the page was blank", href=c["href"])
                await p.shot(f"blank-{i}")
                await p.goto("/")
            p.read(await p.text("[role=status], .toast, .banner") or "", "a message")
            if await p.player_open():
                await asyncio.sleep(secs(p, 3, 1))
                await close_player(p)
            if p.page.url.split("/")[2:3] != p.base.split("/")[2:3]:
                p.finding("P2", f"pressing {c['label']!r} left the site: {p.page.url[:80]}")
                await p.goto("/")
        if i % 10 == 9:
            await p.shot(f"press-{i + 1}")
        if await p.page.locator("dialog[open]:not(#player-dialog)").count() and p.rng.random() < 0.5:
            await p.page.keyboard.press("Escape")


async def mash_play(p, rounds: int = 4) -> None:
    """The impatient hand: Play, then back out at once, again; nothing may keep playing behind a closed player."""
    if not await open_player(p, 15):
        return
    where, label = p.state["good"]
    await close_player(p)
    for r in range(rounds):
        await p.goto(where)
        btn = p.page.get_by_role("button", name=label)
        if not await wait_until(p, btn.count, 8):
            p.finding("P2", f"{label!r} was not on {where} the {r + 1}th time")
            continue
        await p.tap(btn, f"Play (round {r})", 4000)
        await asyncio.sleep(p.rng.uniform(0.2, 0.9))
        await close_player(p)
        await p.shot(f"mash-{r}")
        await asyncio.sleep(secs(p, 4, 2))
        ghost = await p.page.evaluate(
            "() => [...document.querySelectorAll('video')].some((v) => !v.paused && v.readyState > 2)")
        if ghost and not await p.player_open():
            p.finding("P1", f"closed the player in round {r} and a video kept playing behind it")
        if await p.page.locator("dialog[open]").count() > 1:
            p.finding("P2", f"two dialogs open at once after round {r}")
    p.mark("mash done")


async def scrub_wild(p, times: int = 8) -> None:
    """Drag the seek bar all over, fast; then wait: the picture must come back by itself."""
    if not await open_player(p) or not await wait_playing(p):
        return
    for i in range(times):
        await seek_to(p, p.rng.uniform(0.02, 0.97), f"wild {i}")
        await asyncio.sleep(p.rng.uniform(0.2, 1.2))
    await asyncio.sleep(secs(p, 12, 6))
    v = await p.vstate()
    await p.shot("scrub-after")
    if v is None:
        p.finding("P1", "scrubbed about and the player closed itself")
    elif v["error"]:
        p.finding("P1", f"scrubbed about and the video errored (code {v['error']})")
    elif v["rs"] < 3 or (v["paused"] and not v["ended"]):
        p.finding("P1", "scrubbed about, waited 12 s, and the picture did not come back", state=v)


SESSIONS = {f.__name__: f for f in (watch, subtitles, pause_leave, episode_end, continue_watching,
                                    search_like_a_parent, getplay_wait, network_drop, press_everything, mash_play,
                                    scrub_wild)}
