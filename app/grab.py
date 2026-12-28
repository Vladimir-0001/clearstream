"""Day 32 (docs/SOURCES.md): what this install can grab right now, in plain words. The owner: "we in reality are a
smart grabbing service, so we need something to grab". The stranger walkthrough of day 31 found a fresh install with
nothing to grab from (a "Local index" nobody set up, the public-domain source off) and errors that hid the cause
("try again in a moment", "The server had a problem").

Here the server says what it already knows: which sources can answer a Get & play (``sources``), whether downloads
can start (``downloads``: "ok", "vpn" when no VPN is set up, so qBittorrent behind it never started, or "down"), and
the words for each. The first-run guide, Sources, Home's hero and the add routes' refusals all read these, so
they never disagree. Nothing here changes a setting except ``set_public`` (the administrator keeping or turning off a
bundled public-domain source, saved in the database).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import time
from functools import cache
from typing import Any

from app import access, playeronly
from app.providers.catalog import OUTAGE_STREAK, CatalogProvider

log = logging.getLogger(__name__)

OFF = "sources_off"  # setting: the bundled sources the administrator turned off, a JSON list of ids
CHECK_SECONDS = 20.0  # how long a downloads reading is kept (Home asks on every visit)
OFF_AFTER = 2  # #407 B1: Home says downloads are off only after this many failed readings in a row, never on one
REFUSAL_SECONDS = 15.0  # #407 S2: an add's "vpn"/"down" verdict is kept this long, so the next refusal is instant
SEEN = "vpn_seen"  # setting: #407 B1', set once a VPN container or the download client was ever there

VPN_WORDS = ("Downloads need a VPN. Add yours in Settings → Connectors, or play files you already have.")
DOWN_WORDS = ("Downloads aren’t working right now: the download client isn’t answering. Settings → Health shows "
              "why.")
# Day 32, round 2: Home, the guide and Health say the same thing while no VPN is set up (never "isn't answering")
VPN_OFF = "Downloads are off until a VPN is set up"
VPN_HOW = "Add yours in Settings → Connectors. Your own files play already."
# #407 N5: a member can't open Settings → Connectors or Health
VPN_ASK = "Ask whoever runs Static here; your files still play."
VPN_MEMBER = f"{VPN_OFF}. {VPN_ASK}"
DOWN_MEMBER = "Downloads aren’t working right now. Ask whoever runs Static here; your files still play."
NO_SOURCE_WORDS = "No source to grab from yet. Add one in Sources: the public-domain source is one click."
NO_SOURCE_MEMBER = "No source to grab from yet. Ask whoever runs Static here to add one."


def turned_off(db: Any) -> list[str]:
    try:
        found = json.loads(db.get_setting(OFF) or "[]")
    except (ValueError, TypeError):
        return []
    except Exception:  # noqa: BLE001 - a start never fails on it
        return []
    return [str(x) for x in found] if isinstance(found, list) else []


def apply_off(state: Any) -> None:
    """At start: the bundled sources the administrator turned off stay off (the allowlist still decides what loads)."""
    off = set(turned_off(state.db))
    state.registry.enabled = [pid for pid in state.registry.enabled if pid not in off]


@cache
def bundled_ids() -> frozenset[str]:
    """The ids the app ships (app/sources/*.json and the Linux index): #407 N2, never an administrator's own source."""
    from app.providers.declarative import bundled_source_files
    from app.providers.linux_distros import LinuxDistroProvider

    ids = {LinuxDistroProvider.id}
    for path in bundled_source_files():
        with contextlib.suppress(OSError, ValueError, TypeError, AttributeError):
            ids |= {str(s["id"]) for s in json.loads(path.read_text(encoding="utf-8"))["sources"]}
    return frozenset(ids)


def bundled(state: Any) -> list[Any]:
    """The bundled, rights-documented sources this install loaded (allowlisted): never a catalog, the local index or an
    administrator's own declarative source (#407 N2)."""
    return [p for p in state.registry.providers.values()
            if not isinstance(p, CatalogProvider) and p.id in bundled_ids()]


def set_public(state: Any, provider_id: str, on: bool) -> None:
    off = [pid for pid in turned_off(state.db) if pid != provider_id] + ([] if on else [provider_id])
    state.db.set_setting(OFF, json.dumps(off))
    enabled = [pid for pid in state.registry.enabled if pid != provider_id]
    state.registry.enabled = [*enabled, provider_id] if on else enabled


def working(state: Any) -> list[str]:
    """The names of the sources a Get & play can ask now: the enabled ones that list films, without a local index
    that was never there (``LocalIndexProvider.dormant``)."""
    names = []
    for pid in state.registry.enabled:
        provider = state.registry.get_enabled(pid)
        if provider is None or (getattr(provider, "local", False) and provider.dormant()):
            continue
        if "video" in provider.media_types:
            names.append(provider.name)
    return names


def vpn_file(files: Any) -> bool:
    """A gluetun.env is in the compose's VPN folder (``volumes/data/secrets/access/vpn``, gluetun's env_file): without
    one, gluetun refuses to start (docker-compose.yml's guard), so qBittorrent behind it never runs. One the app can't
    look at counts as there (never "vpn" on "can't tell")."""
    try:
        return files.path(access.LIVE, access.GLUETUN_ENV).stat().st_size > 0
    except FileNotFoundError:
        return False
    except OSError:
        return True


def vpn_missing(state: Any, card: dict[str, Any] | None = None) -> bool:
    """No VPN at all here, so the download client behind it can't run (compose keeps qBittorrent in the VPN's network
    and gluetun fails closed without a set-up: docs/CONNECTORS.md "No VPN, no downloads"). Blocking: a worker thread.

    #407 B1: only on positive evidence, never on "can't tell". The host helper's card saying "unconfigured" is. Without
    the helper (its card is "unknown"): an install that never saw a VPN (``vpn_seen`` unset) and has no gluetun.env in
    the VPN folder (``vpn_file``) has none. Day 32, round 2 of the stranger walkthrough: the old look, "the ``gluetun``
    name resolves on neither of two looks", answered "down" on a real fresh install, because the crash-looping gluetun's
    name was there at those moments. Once a VPN was ever seen (production, set up by hand outside the VPN folder), only
    the helper's "unconfigured" is "vpn": a qBittorrent restart or a gluetun reconnect there is "down"."""
    state_ = (card or {}).get("state")
    if state_ == "unconfigured":
        return True
    if state_ not in (None, "unknown"):
        return False  # connected, outside, starting, degraded: a VPN is there
    if ever_seen(state):
        return False  # #407 B1': a stopped or crash-looping gluetun loses its DNS name; this install had a VPN
    files = access.of(state)
    return not (files.state().get("vpn_live") or vpn_file(files))


def ever_seen(state: Any) -> bool:
    """Whether a VPN container or the download client was ever there (saved, so it holds across restarts). Blocking."""
    db = getattr(state, "db", None)
    return bool(db and db.get_setting(SEEN))


def seen(state: Any) -> None:
    """#407 B1' (merge desk): the download client answered, so this install has its VPN. From then on "no VPN" needs
    the helper's "unconfigured": Docker drops a stopped, restarting or recreating container's name, and a crash-looping
    gluetun's restart wait outlasts the 2 s second look. Blocking: a worker thread."""
    if not ever_seen(state):
        state.db.set_setting(SEEN, "1")


async def _why(state: Any) -> str:
    """"vpn" or "down" for a download client that didn't answer. #407 S3: any failure here is "down", never a 500."""
    try:
        card = None
        with contextlib.suppress(Exception):
            card = next((c for c in (await asyncio.wait_for(access.view(state), 2))["cards"]
                         if c["name"] == "vpn"), None)
        return "vpn" if await asyncio.to_thread(vpn_missing, state, card) else "down"
    except Exception:  # noqa: BLE001 - can't tell: say the client isn't answering
        log.warning("couldn't tell why the download client isn't answering", exc_info=True)
        return "down"


async def downloads(state: Any) -> str:
    """"ok", "vpn" (no VPN at all, so the download client can't run) or "down". Kept CHECK_SECONDS. #407 B1: one slow or
    failed reading never flips it to "down": that needs OFF_AFTER failures in a row, the last good one standing until
    then. "vpn" (positive evidence, ``vpn_missing``) is said on the first."""
    kept = getattr(state, "_grab_downloads", None)
    if kept and time.monotonic() - kept[0] < CHECK_SECONDS:
        return str(kept[1])
    answered = False
    try:
        await asyncio.wait_for(state.qbit.version(), 4)
        verdict, state._grab_fails, answered = "ok", 0, True
    except Exception:  # noqa: BLE001 - any failure is "not answering"; why is said below
        state._grab_fails = getattr(state, "_grab_fails", 0) + 1
        last = str(kept[1]) if kept else "ok"
        why = await _why(state)
        # Day 32, round 2: "vpn" is evidence (never saw one, no gluetun.env; or the helper's "unconfigured"), so it
        # needs no second failure: the reading at start has it before the first Home (it led with an unfetchable film)
        verdict = why if state._grab_fails >= OFF_AFTER or why == "vpn" else last
    # Only an answer marks it. Day 32, round 2 (the real no-VPN compose): a first failed reading kept "ok" (no reading
    # yet) and so marked a fresh install as having had a VPN at its very first reading (read_at_start).
    if answered and (not kept or kept[1] != "ok"):
        with contextlib.suppress(Exception):  # a failed write (a full disk) is never "not answering" (re-check S1)
            await asyncio.to_thread(seen, state)  # the client answered: this install has its VPN (#407 B1')
    state._grab_downloads = (time.monotonic(), verdict)
    return verdict


async def read_at_start(state: Any) -> None:
    """One reading after startup, so an install whose download client answers is marked ``vpn_seen`` before anyone
    opens Home (re-check N1: production's first deploy, beta)."""
    with contextlib.suppress(Exception):
        await downloads(state)


def downloads_known(state: Any) -> str:
    """The last reading ("ok" until one is in), never asking qBittorrent: for the header's status, which has its own
    hold on qBittorrent (system.STATUS_FAILED_KEEP, PT-85) and must not add asks to it. read_at_start and Home read."""
    kept = getattr(state, "_grab_downloads", None)
    return str(kept[1]) if kept else "ok"


async def never_set_up(state: Any) -> bool:
    """No VPN now and none before, so nothing here can be fetched and Get & play isn't offered (docs/NEWCOMER-TEST.md,
    finding 3). The reading alone isn't enough: the helper's card says "unconfigured" (so "vpn") while gluetun is being
    recreated, and an install that has a VPN must not lose its buttons for that moment. The database is asked only then,
    in a worker thread."""
    return downloads_known(state) == "vpn" and not await asyncio.to_thread(ever_seen, state)


async def nothing_fetched(state: Any) -> bool:
    """No download client ever answered here, neither since the start nor before (``never_set_up``), and none ever took
    a download (``submissions``), so no file in the library can be another account's download on its way (PT-57). False
    on any doubt: a VPN that is out for now, or a client that answered once, keeps the stall rules."""
    def recorded() -> bool:
        with state.db.connect() as conn:
            return conn.execute("SELECT 1 FROM submissions LIMIT 1").fetchone() is not None

    if getattr(state, "_coming_known", None) is not None or not await never_set_up(state):
        return False
    try:
        return not await asyncio.to_thread(recorded)
    except sqlite3.Error:  # a busy database: can't tell
        return False


def downloads_soon(state: Any) -> str:
    """The last reading without waiting ("ok" until one is in); a stale one is read again in the background."""
    kept = getattr(state, "_grab_downloads", None)
    reading = getattr(state, "_grab_reading", None)
    if (not kept or time.monotonic() - kept[0] >= CHECK_SECONDS) and (reading is None or reading.done()):
        state._grab_reading = asyncio.ensure_future(downloads(state))
        state._grab_reading.add_done_callback(lambda t: t.cancelled() or t.exception())
    return str(kept[1]) if kept else "ok"


def off_words() -> str:
    """Why there is nothing to press for a title that isn't here (``no_vpn``)."""
    return f"{playeronly.NOT_HERE}." if playeronly.asked() else f"{VPN_OFF}."


async def cannot_fetch(state: Any) -> bool:
    """Whether answers say so (``no_vpn``): a VPN was never set up here. Asked again in the background each time, so
    the buttons come back soon after a VPN does. The store app and the demo (app/playeronly.py) get nothing, whatever
    is set up."""
    if playeronly.asked():
        return True
    return not state.settings.demo and await never_set_up(state) and downloads_soon(state) == "vpn"


async def refused(state: Any) -> str:
    """Why an add the download client didn't answer was refused: "vpn" or "down". The add already failed, so the
    client isn't asked again; #407 S2: the verdict is kept REFUSAL_SECONDS (a 424 never waits ~8 s)."""
    kept = getattr(state, "_grab_refused", None)
    if kept and time.monotonic() - kept[0] < REFUSAL_SECONDS:
        return str(kept[1])
    verdict = await _why(state)
    state._grab_refused = (time.monotonic(), verdict)
    return verdict


def hero(state: Any, admin: bool) -> dict[str, Any] | None:
    """Home's hero while this install can't grab (no working source, or downloads off), in place of a title it could
    not fetch. None when Get & play can work. Only cached readings: Home never waits on it."""
    sources, dl = working(state), downloads_soon(state)
    if sources and dl == "ok":
        return None
    files = {"label": "Play your files", "href": "#/library"}
    if not sources:
        return {"title": "Add something to grab from",
                "text": ("Static finds films through sources you choose. Keep the public-domain source, or add "
                         "your own indexer, then search any film." if admin else NO_SOURCE_MEMBER),
                "actions": [{"label": "Add a source", "href": "#/connections"}, files] if admin else [files]}
    vpn = dl == "vpn"
    return {"title": VPN_OFF if vpn else "Downloads are off for now",
            "text": (VPN_HOW if vpn else DOWN_WORDS) if admin else (VPN_ASK if vpn else DOWN_MEMBER),
            "actions": [{"label": "Set up the VPN" if vpn else "Open Settings", "href": "#/system"}, files]
            if admin else [files]}


async def probe_local(state: Any) -> None:
    """At start: ask the local index (an outage's three tries, OUTAGE_STREAK), so one that isn't there is known before
    the first search waits on it. One that answers ends it at once."""
    local = next((p for p in state.registry.providers.values() if getattr(p, "local", False)), None)
    if local is None:
        return
    for _ in range(OUTAGE_STREAK):
        try:
            await local.find({"t": "search", "q": "", "cat": "2000"}, limit=1)
            return
        except Exception:  # noqa: BLE001 - recorded in its health; tried again after a short pause
            await asyncio.sleep(2)
    if local.dormant():
        log.info("the local index isn't answering; searches skip it until it does", extra={"url": local.config.url})
