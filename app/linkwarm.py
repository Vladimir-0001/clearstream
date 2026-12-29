"""#336 (docs/GET-AND-PLAY.md "#336: links in hand before the press"): the download links of the copies Play would
take are fetched while the title's page is open, so a press doesn't wait on the page source first.

A Get & play press used to fetch its copy's link from the page source inside the add itself (``/from-result``). On a
real slow press that link alone took 6.6 s, before anything could download. The web already warmed one link
(``warmRelease``), but only once the full releases answer was in: a press 0.7 s after opening came first.

- ``after_lookup``: each releases answer of an opened page (not a hover prefetch) warms the links of the first
  LOOKUP_COPIES copies of its play order, LOOKUP_DELAY after the answer, in parallel, in the background. Never a link
  that is resolved or resolving already (``CatalogProvider.link_state``), never more than LOOKUP_COPIES links for
  one page within PAGE_SECONDS, and none when the account closed a page meanwhile (``closed``: a page opened and
  closed within LOOKUP_DELAY costs the page sources nothing). The answer never waits for any of it.
- ``at_press``: a Play press warms its race partners' links (``race.partners``), so the race (and #336's early copy,
  ``race.early``) has them in hand when it needs them.

Nothing is downloaded: a link is the .torrent or magnet, fetched from the provider's own host as the add would.
LINK_WARM_ENV "0" turns both off.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import OrderedDict
from typing import Any

log = logging.getLogger(__name__)

LINK_WARM_ENV = "CLEARSTREAM_LINK_WARM"  # "0": off (the web's one ``warmRelease`` alone, as before #336)
LOOKUP_COPIES = 3  # links one opened page warms at most: Play's first three (PLAY_COPIES)
LOOKUP_DELAY = 0.5  # s after the answer: a page closed again by then warms nothing
PAGE_SECONDS = 120.0  # s a page's warmed links count against its LOOKUP_COPIES
PAGES_KEPT = 256  # pages remembered (oldest first out)

_tasks: set[asyncio.Task[None]] = set()


def on() -> bool:
    return os.environ.get(LINK_WARM_ENV, "1").strip() != "0"


def _pages(state: Any) -> OrderedDict[tuple[Any, ...], tuple[float, set[str]]]:
    pages: OrderedDict[tuple[Any, ...], tuple[float, set[str]]] | None = getattr(state, "_link_warm_pages", None)
    if pages is None:
        pages = state._link_warm_pages = OrderedDict()
    return pages


def _closes(state: Any) -> dict[str, int]:
    closes: dict[str, int] | None = getattr(state, "_link_warm_closes", None)
    if closes is None:
        closes = state._link_warm_closes = {}
    return closes


def closed(state: Any, account: str) -> None:
    """The account closed a title page without pressing (``DELETE /api/entertainment/warm``): a warm still waiting
    out its LOOKUP_DELAY for it is dropped."""
    closes = _closes(state)
    closes[account] = closes.get(account, 0) + 1


def _provider(state: Any, provider_id: Any) -> Any:
    from app.providers.catalog import CatalogProvider

    registry = getattr(state, "registry", None)
    try:
        provider = registry.get_enabled(str(provider_id)) if registry is not None else None
    except Exception:  # noqa: BLE001 - an unknown or disabled provider: nothing to warm
        return None
    if not isinstance(provider, CatalogProvider) or getattr(provider, "discovery_only", False):
        return None
    return provider


def _cold(state: Any, r: dict[str, Any]) -> tuple[Any, str] | None:
    """(provider, token) when this copy's link may be warmed: a catalog provider's link that is neither resolved nor
    resolving. A magnet-only copy needs no link."""
    token = r.get("torrent_url")
    provider = _provider(state, r.get("provider")) if token else None
    if provider is None or provider.link_state(str(token)) is not None:
        return None
    return provider, str(token)


def in_hand(state: Any, r: dict[str, Any]) -> bool:
    """Would this copy's add start without waiting on its page source? A magnet, a link that isn't a catalog
    provider's (fetched as before #336), or a catalog link that is resolved already."""
    token = r.get("torrent_url")
    provider = _provider(state, r.get("provider")) if token else None
    return provider is None or provider.link_state(str(token)) == "ready"


async def _warm(state: Any, picks: list[tuple[Any, str]], why: str) -> None:
    limit = state.settings.max_remote_torrent_bytes
    began = time.monotonic()
    outcomes = await asyncio.gather(*(p.warm_torrent(t, limit) for p, t in picks), return_exceptions=True)
    failed = sum(isinstance(o, BaseException) for o in outcomes)  # (an expired token; a fetch's own error is quiet)
    log.info("links warmed", extra={"why": why, "links": len(picks), "failed": failed,
                                    "took_s": round(time.monotonic() - began, 2)})


def _spawn(coro: Any) -> None:
    from app import watch

    watch._background(coro, _tasks)


def after_lookup(state: Any, account: str, key: tuple[Any, ...], found: dict[str, Any]) -> None:
    """A releases answer for an opened page (``key``: the account's lookup key): its first copies' links, soon, in
    the background. Returns at once."""
    if not on() or not found.get("choices"):
        return
    _spawn(_after_lookup(state, account, key, found, _closes(state).get(account, 0)))


async def _after_lookup(state: Any, account: str, key: tuple[Any, ...], found: dict[str, Any], gen: int) -> None:
    from app.routers.entertainment import play_order

    await asyncio.sleep(LOOKUP_DELAY)
    if _closes(state).get(account, 0) != gen:
        return  # the page was closed again meanwhile
    pages, now = _pages(state), time.monotonic()
    at, done = pages.get(key, (now, set()))
    if now - at > PAGE_SECONDS:
        at, done = now, set()
    picks: list[tuple[Any, str]] = []
    for r in play_order(found)[:LOOKUP_COPIES]:
        token = r.get("torrent_url")
        if not token or token in done or len(done) + len(picks) >= LOOKUP_COPIES:
            continue
        if (pick := _cold(state, r)) is not None:
            picks.append(pick)
    if not picks:
        return
    done = done | {t for _, t in picks}
    pages.pop(key, None)
    pages[key] = (at, done)
    while len(pages) > PAGES_KEPT:
        pages.popitem(last=False)
    await _warm(state, picks, "lookup")


def at_press(state: Any, copies: list[dict[str, Any]]) -> None:
    """A Play press: its race partners' links, in the background (each one that is cold)."""
    if not on():
        return
    picks = [p for r in copies if (p := _cold(state, r)) is not None]
    if picks:
        _spawn(_warm(state, picks, "press"))
