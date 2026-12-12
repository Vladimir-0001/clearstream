"""Day 34 (docs/IDLE.md): the idle screen's slides, one answer for every screen that has one.

When Home has sat untouched for a while, a TV or a big browser window eases into a slow rotation of full-bleed art, one
title at a time, each with a quiet label of why it is there. This module assembles that rotation from what the server
already holds: Cinemeta's popular lists, this account's recommendation slate, its Continue watching and its My List. It
reaches no new host and keeps no new store. Every slide carries a ``why`` and the label that says it:

- ``popular``: "#3 popular film". The rank is the title's place in Cinemeta's popular list, the same order Browse shows.
  That list has no country, so no such label names one (principle 3: true words or no words). When the administrator
  has turned on the "Apple TV movie chart" connector (app/charts.py) the film slides are instead that chart's places,
  each named for what it is: "#1 movie on Apple TV in the US". The chart failing or being off is the line above.
- ``recommended``: "Recommended for you", only when the slate is personal; else "Worth a look".
- ``continue``: "Pick up where you left off", or "Up next" with the episode's words.
- ``list``: "On your list".

Only the asking account's own picks are ever used (the slate, history and list are read by its name). Adult titles and
anything without wide art are left out here, so no client can show one by mistake.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app import recommend
from app.entertainment import TINT, Title

log = logging.getLogger(__name__)

MAX_SLIDES = 12
POPULAR_DEPTH = 6  # the top of each popular list is what the screen says "popular" of
WAIT = 2.5  # seconds any one read may take: a slow source costs its slides, never the screen
FIELDS = ("id", "kind", "title", "year", "genres", "backdrop", "logo", "poster", "tint", "description", "rating")


def _slide(title: dict[str, Any], why: str, label: str, line: str = "") -> dict[str, Any] | None:
    """One slide from a title's fields, or None for an adult title or one with no wide art (a cropped poster is not
    full-bleed art)."""
    if title.get("adult") or not title.get("backdrop") or not title.get("id") or not title.get("title"):
        return None
    out: dict[str, Any] = {k: title.get(k) for k in FIELDS}
    out["genres"] = list(title.get("genres") or [])[:3]
    out["description"] = str(title.get("description") or "")[:240]
    tint = title.get("tint") or ""
    out["tint"] = tint if isinstance(tint, str) and TINT.fullmatch(tint) else ""
    return {**out, "why": why, "label": label, "line": line}


async def _within(awaitable: Any) -> Any:
    """``awaitable`` within WAIT seconds. A read that runs over is not cancelled: it goes on and fills its cache, so
    the next idle screen has it (a slate is computed once and kept)."""
    return await asyncio.wait_for(asyncio.shield(asyncio.ensure_future(awaitable)), WAIT)


async def _chart(state: Any) -> list[dict[str, Any]]:
    """The regional chart's films (connector on, feed answering, titles matched), [] otherwise."""
    from app import charts, connectors

    store = await asyncio.to_thread(connectors.of, state)
    if not store.ready("charts"):
        return []
    cc = charts.country(store)
    found = await _within(charts.of(state).movies(state, cc))
    return [s for rank, t in found if (s := _slide(t, "popular", charts.label(rank, cc)))][:POPULAR_DEPTH]


async def _popular(state: Any, username: str, kind: str) -> list[dict[str, Any]]:
    if kind == "movie":
        try:
            if chart := await _chart(state):
                return chart
        except Exception as exc:  # noqa: BLE001 - no chart: Cinemeta's own popular list, as ever
            log.info("idle: the chart was left out", extra={"error": repr(exc)[:120]})
    page = await _within(state.entertainment.browse(kind, "", "", 0, account=username))
    noun = "film" if kind == "movie" else "show"
    found = (_slide(t, "popular", f"#{rank} popular {noun}") for rank, t in enumerate(page["items"][:POPULAR_DEPTH], 1))
    return [s for s in found if s]


async def _recommended(state: Any, username: str) -> list[dict[str, Any]]:
    data = state.entertainment.scrub(await _within(recommend.recommendations(state, username)))
    label = "Recommended for you" if data.get("personalized") else "Worth a look"
    picks = [t for t in [data.get("hero"), *list(data.get("for_you") or [])[:5]] if isinstance(t, dict)]
    return [s for t in picks if (s := _slide(t, "recommended", label))]


async def _title(state: Any, username: str, kind: str, identity: str) -> dict[str, Any] | None:
    """A history or list entry's full title (its logo, tint and adult flag), None when it can't be had in time."""
    try:
        title: Title = await _within(state.entertainment.detail(kind, identity, account=username))
    except Exception as exc:  # noqa: BLE001 - not known to be family-safe: it is left out
        log.info("idle: a title was left out", extra={"error": repr(exc)[:120]})
        return None
    return state.entertainment.scrub(title.model_dump(exclude={"episodes"}))


async def _continue(state: Any, username: str) -> list[dict[str, Any]]:
    from app.routers.playback import _watching

    items = (await _within(_watching(state, username)))[0]
    seen: set[str] = set()
    chosen = []
    for item in items:
        shown = item.display or {}
        identity = shown.get("title_id")
        if identity and identity not in seen and shown.get("kind") in ("movie", "series"):
            seen.add(identity)
            chosen.append((item, shown))
    titles = await asyncio.gather(*(_title(state, username, s["kind"], s["title_id"]) for _, s in chosen[:3]))
    slides = []
    for (item, _), title in zip(chosen, titles, strict=False):
        if title is None:
            continue
        up = (item.up_next or {}).get("words") or ""
        secs = item.duration - item.position if item.duration > item.position > 0 else 0
        left = "Less than a minute left" if 0 < secs < 60 else f"{round(secs / 60)} min left" if secs else ""
        slide = _slide(title, "continue", "Up next" if up else "Pick up where you left off",
                       up or left)
        if slide:
            slides.append(slide)
    return slides


async def _list(state: Any, username: str) -> list[dict[str, Any]]:
    import json

    def rows() -> list[dict[str, Any]]:
        with state.db.connect() as conn:
            found = conn.execute("SELECT payload FROM user_watchlist WHERE username=? ORDER BY added_at DESC LIMIT 4",
                                 (username,)).fetchall()
        return [json.loads(r["payload"]) for r in found]

    saved = state.entertainment.scrub(await asyncio.to_thread(rows))
    return [s for t in saved if (s := _slide(t, "list", "On your list"))]


def interleave(lists: list[list[dict[str, Any]]], cap: int = MAX_SLIDES) -> list[dict[str, Any]]:
    """One slide from each list in turn, never the same title twice, up to ``cap``."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    queues = [list(items) for items in lists]
    while len(out) < cap and any(queues):
        for queue in queues:
            while queue and queue[0]["id"] in seen:
                queue.pop(0)
            if queue and len(out) < cap:
                slide = queue.pop(0)
                seen.add(slide["id"])
                out.append(slide)
    return out


async def _enrich(state: Any, username: str, chosen: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The title's logo (and tint, if the list had none) from its sheet, for the slides that will show. A sheet that is
    slow or fails leaves the slide with its name; one that says adult drops the slide."""

    async def one(slide: dict[str, Any]) -> dict[str, Any] | None:
        if slide.get("logo") and slide.get("tint"):
            return slide
        full = await _title(state, username, slide["kind"], slide["id"])
        if full is None:
            return slide
        if full.get("adult"):
            return None
        tint = full.get("tint") or ""
        return {**slide, "logo": slide.get("logo") or full.get("logo"),
                "tint": slide["tint"] or (tint if isinstance(tint, str) and TINT.fullmatch(tint) else "")}

    done = await asyncio.gather(*(one(slide) for slide in chosen))
    return [slide for slide in done if slide]


async def slides(state: Any, username: str) -> list[dict[str, Any]]:
    """The rotation for ``username``: what it was watching, today's most popular film and show, its recommendations and
    its list, in turn. A source that fails or is slow leaves its slides out; the rest still show."""
    reads = await asyncio.gather(
        _continue(state, username), _popular(state, username, "movie"), _recommended(state, username),
        _list(state, username), _popular(state, username, "series"), return_exceptions=True)
    lists = []
    for read in reads:
        if isinstance(read, BaseException):
            log.info("idle: a source was left out", extra={"error": repr(read)[:120]})
        else:
            lists.append(read)
    from app import ratings

    if ratings.restricted(state, username):  # day 36: a person's level applies here as everywhere (docs/PARENTAL.md)
        lists = [ratings.only(state, username, one) for one in lists]
    shown = await _enrich(state, username, interleave(lists))
    if ratings.restricted(state, username):  # a sheet read late may have said otherwise: the same rule once more
        shown = ratings.only(state, username, shown)
    for slide in shown:  # the big poster's rating, in the board's words, only when known
        slide["certification"] = (ratings.of(state).get(slide.get("id")) or ("",))[0]
    return shown
