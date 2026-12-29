"""#378 part 2 (docs/notes/get-and-play/real-copy.md): a copy's file list from the local index, before Static lists
or adds it.

Bitmagnet keeps every multi-file torrent's list (``torrent_files``) and answers it over its GraphQL on the same port
as its Torznab (``CLEARSTREAM_LOCAL_INDEX_URL``). A magnet carries no list, so before this a program file or a film
packed in a .rar was seen only after the add, by the sweep (app/fakes.py). Now the release lookup hides such a copy
(``Search._collect``) and Static's own magnet add refuses it (``torrents._refuse_fake``).

Bounded on purpose: one POST per ``BATCH`` hashes, ``WAIT`` seconds at most, answers kept ``KEEP_SECONDS``, per member
(``ASKING``, PT-88b, as the local index's own answers): no member's lookup is answered, sped up or evicted by another's,
so how fast a list comes back never says what someone else looked up. Anything
not known (no local index, a slow or failed answer, a single-file torrent, which has no rows) is ``None``, and the
copy goes on as before: the sweep still judges it once qBittorrent has the list. A hash is not a title, and nothing
here is logged by name.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit, urlunsplit

log = logging.getLogger(__name__)

WAIT = 1.0  # seconds: the lookup's whole budget (the local index answers in ~50-200 ms on the LAN)
BATCH = 40  # hashes per POST
LIMIT = 2000  # file rows per POST; more says the list may be cut (``complete`` False)
KEEP_SECONDS = 1800.0
KEEP_MAX = 4096  # the server's own lookups (ASKING None)
KEEP_MEMBER = 512  # each member's own
QUIET_SECONDS = 30.0  # after a failed or slow answer, the index isn't asked again for this long: unknown, as before
QUERY = (f"query($h:[Hash20!]){{torrent{{files(input:{{infoHashes:$h,limit:{LIMIT},hasNextPage:true}})"
         "{hasNextPage items{infoHash path size}}}}")
_HEX = re.compile(r"^[0-9a-f]{40}$")


class Listed:
    """One hash's list from the index: its files, and whether the list is whole (``complete``)."""

    __slots__ = ("complete", "files")

    def __init__(self, files: list[tuple[str, int]], complete: bool) -> None:
        self.files = files
        self.complete = complete


# whose (the ASKING member; None: the server's) -> hash -> (kept at, list), oldest first
_kept: dict[str | None, OrderedDict[str, tuple[float, Listed | None]]] = {}
# the index's GraphQL address -> when it last failed or was slow (no member data: the server's own health)
_quiet: dict[str, float] = {}
_ASKING = object()  # ``whose`` not given: the context's ASKING


def _whose(whose: Any = _ASKING) -> str | None:
    if whose is not _ASKING:
        return whose
    from app.providers.catalog import ASKING

    return ASKING.get()


def endpoint(url: str | None) -> str | None:
    """Bitmagnet's GraphQL beside its Torznab: ``…/torznab/api`` → ``…/graphql``. None for any other address."""
    if not url:
        return None
    p = urlsplit(url)
    path = p.path.rstrip("/")
    for tail in ("/torznab/api", "/torznab"):
        if path.endswith(tail):
            return urlunsplit((p.scheme, p.netloc, path[: -len(tail)] + "/graphql", "", ""))
    return None


def _keep(whose: str | None, h: str, value: Listed | None) -> None:
    mine = _kept.setdefault(whose, OrderedDict())
    mine[h] = (time.monotonic(), value)
    mine.move_to_end(h)
    while len(mine) > (KEEP_MAX if whose is None else KEEP_MEMBER):
        mine.popitem(last=False)


def kept(h: str, whose: Any = _ASKING) -> tuple[bool, Listed | None]:
    """(known, list) from this member's memory alone (``whose``, else ``ASKING``): no request."""
    found = _kept.get(_whose(whose), {}).get(h.lower())
    if found is None or time.monotonic() - found[0] > KEEP_SECONDS:
        return False, None
    return True, found[1]


async def _ask(http: Any, url: str, hashes: list[str]) -> dict[str, Listed]:
    answer = await http.post(url, json={"query": QUERY, "variables": {"h": hashes}}, timeout=WAIT)
    answer.raise_for_status()
    body = answer.json()
    result = ((body.get("data") or {}).get("torrent") or {}).get("files") or {}
    complete = not result.get("hasNextPage")
    out: dict[str, list[tuple[str, int]]] = {}
    for item in result.get("items") or []:
        h = str(item.get("infoHash") or "").lower()
        if h in hashes:
            out.setdefault(h, []).append((str(item.get("path") or ""), int(item.get("size") or 0)))
    return {h: Listed(files, complete) for h, files in out.items()}


def local_index(registry: Any) -> Any:
    """The enabled local index provider (``LocalIndexProvider``), or None."""
    from app.providers.catalog import LOCAL_INDEX_ID

    get = getattr(registry, "get_enabled", None)
    return get(LOCAL_INDEX_ID) if get is not None else None


async def lookup(provider: Any, hashes: Iterable[str | None], whose: Any = _ASKING) -> dict[str, Listed]:
    """The local index's lists for these hashes (hex, any case), through ``provider`` (``local_index``); a hash it
    doesn't list, no provider, or any failure, is left out. ``whose``: the member it is for (default ``ASKING``)."""
    whose = _whose(whose)
    config = getattr(provider, "config", None)
    url = endpoint(getattr(config, "url", None))
    wanted = sorted({h.lower() for h in hashes if h and _HEX.match(h.lower())})
    found: dict[str, Listed] = {}
    ask = []
    for h in wanted:
        known, value = kept(h, whose)
        if not known:
            ask.append(h)
        elif value is not None:
            found[h] = value
    http = getattr(provider, "http", None)
    if not ask or url is None or http is None or time.monotonic() - _quiet.get(url, -QUIET_SECONDS) < QUIET_SECONDS:
        return found
    try:
        answers = await asyncio.wait_for(
            asyncio.gather(*(_ask(http, url, ask[i:i + BATCH]) for i in range(0, len(ask), BATCH))), WAIT)
    except Exception as exc:  # noqa: BLE001 - never a reason to refuse or to fail a lookup: unknown, as before
        log.info("the local index's file lists were not read", extra={"hashes": len(ask), "error": type(exc).__name__})
        _quiet[url] = time.monotonic()  # a slow index costs one WAIT per QUIET_SECONDS, not one per source per lookup
        return found
    _quiet.pop(url, None)
    for batch in answers:
        found.update(batch)
    for h in ask:
        _keep(whose, h, found.get(h))  # a hash without rows: a single-file copy, or one the index doesn't have
    return found


def unsafe(listed: Listed | None) -> str | None:
    """``fakes.unsafe`` for an index list: a program is known from any list; a film only in an archive only from a
    whole one (a cut list may miss the video)."""
    from app import fakes

    if listed is None or not listed.files:
        return None
    why = fakes.unsafe(listed.files)
    if why == fakes.ARCHIVE_ONLY and not listed.complete:
        return None
    return why


def forget() -> None:
    """Tests: drop the kept answers."""
    _kept.clear()
    _quiet.clear()
