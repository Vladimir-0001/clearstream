"""Settings → Health (day 30; docs/OPERATIONS.md "Health page: the host helper"): one plain answer, one row per part,
and a single safe "Fix it" where one exists.

Each part's state is measured, never guessed. The app measures what it can reach itself (qBittorrent, the opening
engine, its own volumes); the host helper (deployment/host-helper/clearstream_helper.py) measures what only the host
sees (the containers, the Cloudflare tunnel, Tailscale, Docker's disk) and runs the fixes. The app never gets the
Docker socket: it asks the helper for one of ``FIXES`` by name over a unix socket with a shared token, and the helper
holds its own allowlist and caps (docs/SECURITY.md "Day 30: the host helper"). Without the helper the page still
answers, read-only: the parts only the host can see read "Can't check from here", and no Fix it is offered.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from typing import Any

from app import grab, health

log = logging.getLogger(__name__)

STATUS_WAIT = 4.0  # seconds for the helper's snapshot (it reuses one for 5 s)
RECHECK_WAIT = 20.0  # "Check again" measures everything afresh, `docker system df` included
FIX_WAIT = 5.0  # a fix is answered once accepted; it runs on after the answer
PART_WAIT = 3.0  # seconds for qBittorrent's and the engine's own answers
LOW_FREE = 10 * 1024**3  # Docker's disk below this is broken: builds and deploys fail first
LOW_SHARE = 0.10  # below this share free it needs a look
PRUNE_WORTH = 1024**3  # build cache worth clearing
ANSWER_MAX = 1024 * 1024  # bytes of the helper's one-line answer (a snapshot is a few KB)

# The fixes, by the helper's names (clearstream_helper.ACTIONS; the helper refuses any other name itself):
# name -> (activity log verb, what, interrupts someone watching, for how long)
FIXES: dict[str, tuple[str, str, bool, str]] = {
    "restart-app": ("restarted", "Clearstream", True, "about a minute"),
    "restart-engine": ("restarted", "the engine that starts films fast", True, "about a minute"),
    "restart-downloads": ("restarted", "downloads", True, "about a minute"),
    "restart-vpn": ("restarted", "the VPN and downloads", True, "a minute or two"),
    "restart-outside-access": ("restarted", "outside access", True, "a few seconds"),
    "prune-build-cache": ("cleared", "old build files", False, ""),
    "clean-up": ("cleaned up", "old test files and images", False, ""),  # day 31: disk tier 2 (the helper's plan)
}
# Desk review B1, lead decision 2026-12-04: the VPN stack's restarts are offered only as Fix it on a row that is broken,
# never as a quiet Restart, and always ask first, saying what stops (and how many are watching, never who). The helper
# checks "broken" again from its own reading (clearstream_helper.NEEDS_BROKEN), and no watchdog rule may name them.
ALWAYS_ASK = {
    "restart-downloads": "Restarting downloads pauses downloads and fast starts for about a minute.",
    "restart-vpn": "Restarting the VPN pauses downloads and fast starts for a minute or two.",
}
PART_OF = {"restart-app": "app", "restart-engine": "engine", "restart-downloads": "downloads",
           "restart-vpn": "downloads", "restart-outside-access": "outside", "prune-build-cache": "storage",
           "clean-up": "storage"}
HEADLINES = {"ok": "Everything’s working", "look": "Something needs a look", "broken": "Something’s broken"}
# Day 32: said to a stranger, so "host helper" is explained once, in plain words (no "ask the lead").
NO_HELPER = ("Can’t check from here without the host helper, a small optional service on the server machine that lets "
             "Clearstream check and restart its parts (docs/OPERATIONS.md).")


class HelperUnavailable(RuntimeError):
    """No helper answered (not installed, no token, not running): the page is read-only."""


async def ask_helper(settings: Any, action: str, timeout: float,
                     params: dict[str, Any] | None = None) -> dict[str, Any]:
    """One request to the host helper: ``{"token", "action"}`` (and ``params`` when given, e.g. ``job-status``'s
    ``{"job": id}``) as a JSON line, its JSON line back."""
    token = settings.host_helper_token.get_secret_value() if settings.host_helper_token else ""
    if not token:
        raise HelperUnavailable("no helper token")
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(settings.host_helper_socket, limit=ANSWER_MAX), 2.0)
    except (OSError, asyncio.TimeoutError) as exc:
        raise HelperUnavailable(type(exc).__name__) from None
    try:
        request = {"token": token, "action": action, **({"params": params} if params is not None else {})}
        writer.write(json.dumps(request).encode() + b"\n")
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout)
    except (OSError, asyncio.TimeoutError, ValueError) as exc:  # ValueError: an answer past ANSWER_MAX (review nit)
        raise HelperUnavailable(type(exc).__name__) from None
    finally:
        writer.close()
    try:
        answer = json.loads(line)
    except ValueError:
        raise HelperUnavailable("unreadable answer") from None
    if not isinstance(answer, dict):
        raise HelperUnavailable("unreadable answer")
    if answer.get("error") == "refused":
        log.error("the host helper refused the app's token (CLEARSTREAM_HOST_HELPER_TOKEN_FILE)")
        raise HelperUnavailable("refused")
    return answer


def watching_now(state: Any) -> int:
    """How many accounts are watching right now: presence only (rules card 9), never who or what. Accounts whose
    player saved progress in the last minute (``health.WATCHING_SECONDS``); one when only a stream is being read."""
    from app import transcode, vod

    with state.db.connect() as conn:
        count = int(conn.execute("SELECT COUNT(DISTINCT username) FROM user_playback WHERE updated_at > ?",
                                 (time.time() - health.WATCHING_SECONDS,)).fetchone()[0])
    if count:
        return count
    cutoff = time.monotonic() - transcode.HLS_ACTIVE_SECONDS
    return int(any(s.last_access > cutoff for s in [*transcode._hls.values(), *vod._sessions.values()]))


def presence_words(count: int, action: str) -> str:
    who = "1 person is watching" if count == 1 else f"{count} people are watching"
    if action in ALWAYS_ASK:
        return f"{who}. {ALWAYS_ASK[action]}" if count else ALWAYS_ASK[action]
    return f"{who}; restarting stops their film for {FIXES[action][3]}."


def _part(pid: str, name: str, what: str, state: str, words: str, since: float | None = None,
          fix: str | None = None, counts: bool = True) -> dict[str, Any]:
    if fix in ALWAYS_ASK and state != "broken":
        fix = None  # B1: the VPN stack is restarted only to fix a broken row
    return {"id": pid, "name": name, "what": what, "state": state, "words": words, "since": since,
            "fix": fix if fix in FIXES else None, "counts": counts}


def _container(snap: dict[str, Any] | None, name: str) -> dict[str, Any] | None:
    return (snap or {}).get("containers", {}).get(name)


def _up(c: dict[str, Any] | None) -> bool:
    return bool(c) and c.get("status") == "running" and c.get("health") in (None, "healthy", "starting")


def _unread(c: dict[str, Any] | None) -> bool:
    """Re-review blocker A: Docker didn't answer for it (the helper says "unknown"): not down, only not checked."""
    return bool(c) and c.get("status") == "unknown"


UNREAD = "Couldn’t check just now. Check again in a minute."


def _gb(n: float) -> str:
    return f"{n / 1024**3:.0f} GB" if n >= 10 * 1024**3 else f"{n / 1024**3:.1f} GB"


def parts(snap: dict[str, Any] | None, qbit: dict[str, Any] | Exception | None,
          engine: dict[str, Any] | Exception | None, volumes: list[Any], min_free: int,
          no_vpn: bool = False) -> list[dict[str, Any]]:
    """Every row, from what was measured. ``snap``: the helper's snapshot (None without it); ``qbit``: qBittorrent's
    transfer info, or its error; ``engine``: the opening engine's health, its error, or None when it is off;
    ``no_vpn``: app/grab.py's verdict that no VPN is set up here (so the client behind it can't run)."""
    rows = []
    app = _container(snap, "clearstream-app")
    rows.append(_part("app", "Clearstream", "The app you’re using", "ok", "Working",
                      app.get("since") if app else None, "restart-app" if snap else None))

    vpn, qb = _container(snap, "clearstream-gluetun"), _container(snap, "clearstream-qbittorrent")
    if snap and (_unread(vpn) or _unread(qb)):  # no Fix it on a reading not taken
        rows.append(_part("downloads", "Downloads (VPN)", "Gets films safely through the VPN", "unknown", UNREAD))
    elif no_vpn and (isinstance(qbit, Exception) or qbit is None):
        # Day 32, round 2: Home sent a stranger here and the row said only "aren't answering". Not broken, and no
        # restart offered: nothing to restart until a VPN is set up.
        rows.append(_part("downloads", "Downloads (VPN)", "Gets films safely through the VPN", "look",
                          f"{grab.VPN_OFF}. {grab.VPN_HOW}"))
    elif snap and not _up(vpn):
        rows.append(_part("downloads", "Downloads (VPN)", "Gets films safely through the VPN", "broken",
                          "The VPN is down, so downloads are paused.", (vpn or {}).get("since"), "restart-vpn"))
    elif isinstance(qbit, Exception) or qbit is None:
        rows.append(_part("downloads", "Downloads (VPN)", "Gets films safely through the VPN", "broken",
                          "Downloads aren’t answering.", (qb or {}).get("since"), "restart-downloads"))
    elif qbit.get("connection_status") != "connected" and not qbit.get("dht_nodes"):
        rows.append(_part("downloads", "Downloads (VPN)", "Gets films safely through the VPN", "broken",
                          "Downloads have lost the network.", (qb or {}).get("since"), "restart-downloads"))
    else:
        rows.append(_part("downloads", "Downloads (VPN)", "Gets films safely through the VPN", "ok", "Working",
                          (qb or {}).get("since")))  # fine: no restart offered (B1)

    if engine is not None:
        en = _container(snap, "clearstream-engine")
        if isinstance(engine, Exception):
            state, words, fix = "broken", "Not answering. Films still start, more slowly.", "restart-engine"
        elif engine.get("vpn") != "up":
            # The VPN restart only when the helper itself sees Gluetun down (else it would refuse); otherwise the
            # engine's own restart, which re-binds it to the tunnel
            state, words = "broken", "Waiting for the VPN. Films still start, more slowly."
            fix = "restart-vpn" if snap and not _up(vpn) and not _unread(vpn) else "restart-engine"
        else:
            state, words, fix = "ok", "Working", "restart-engine"
        rows.append(_part("engine", "Fast starts", "The engine that starts films fast", state, words,
                          (en or {}).get("since"), fix))

    tunnel = (snap or {}).get("tunnel")
    if not tunnel:
        rows.append(_part("outside", "Outside access", "Watching away from home", "unknown", NO_HELPER))
    elif tunnel.get("active") != "active":
        rows.append(_part("outside", "Outside access", "Watching away from home", "broken",
                          "Stopped: nobody away from home can reach Clearstream.", tunnel.get("since"),
                          "restart-outside-access"))
    elif not tunnel.get("connections"):
        rows.append(_part("outside", "Outside access", "Watching away from home", "broken",
                          "Not connected: nobody away from home can reach Clearstream.",
                          tunnel.get("zero_since") or tunnel.get("since"), "restart-outside-access"))
    else:
        rows.append(_part("outside", "Outside access", "Watching away from home", "ok", "Connected",
                          tunnel.get("since"), "restart-outside-access"))

    tail = (snap or {}).get("tailscale")
    if not tail:
        rows.append(_part("tailnet", "Private network", "Your own devices, anywhere", "unknown", NO_HELPER))
    elif tail.get("state") == "Running" and tail.get("online"):
        rows.append(_part("tailnet", "Private network", "Your own devices, anywhere", "ok", "Connected"))
    else:
        rows.append(_part("tailnet", "Private network", "Your own devices, anywhere", "look",
                          "Off. There’s no Fix it for this here: start Tailscale on the server machine."))

    rows.append(_storage(snap, volumes, min_free))

    bm, db = _container(snap, "bitmagnet"), _container(snap, "bitmagnet-postgres")
    if snap and (_unread(bm) or _unread(db)):
        rows.append(_part("finding", "Finding films", "The server’s own list of films to download", "unknown", UNREAD))
    elif snap:
        good = _up(bm) and _up(db)
        rows.append(_part("finding", "Finding films", "The server’s own list of films to download",
                          "ok" if good else "look", "Working" if good else "Down: search uses the outside sources, a "
                          "little slower. Restarting the VPN restarts it too.", (bm or {}).get("since")))
    beta = _container(snap, "clearstream-beta")
    if beta and _unread(beta):
        rows.append(_part("beta", "Test version", "Where new versions are tried first", "unknown", UNREAD,
                          counts=False))
    elif beta and beta.get("status") != "missing":
        rows.append(_part("beta", "Test version", "Where new versions are tried first", "ok" if _up(beta) else "look",
                          "Working" if _up(beta) else "Down. The main version isn’t affected.", beta.get("since"),
                          counts=False))
    if snap is None:  # only the helper can run a fix: without it, the page is read-only
        for row in rows:
            row["fix"] = None
    return rows


def _storage(snap: dict[str, Any] | None, volumes: list[Any], min_free: int) -> dict[str, Any]:
    known = [v for v in volumes if v is not None and v.total_bytes]
    low = [v for v in known if v.free_bytes < min_free]
    tight = [v for v in known if v.free_bytes < max(2 * min_free, LOW_SHARE * v.total_bytes)]
    disk = (snap or {}).get("disk") or {}
    free, total, cache = disk.get("free"), disk.get("total"), disk.get("build_cache") or 0
    fix = "prune-build-cache" if cache >= PRUNE_WORTH else None
    # Day 31 (disk tier 2): a helper with the dry run offers Clean up, with what it would free ("Can free 4.2 GB")
    plan = (snap or {}).get("cleanup")
    frees = int(plan.get("bytes") or 0) if isinstance(plan, dict) else 0
    unworked = snap is not None and "cleanup" in snap and plan is None  # #382 review S2: its dry run failed
    if isinstance(plan, dict) or unworked:
        fix = "clean-up" if frees >= PRUNE_WORTH else None
    least = min(known, key=lambda v: v.free_bytes) if known else None
    row = _storage_row(low, free, total, tight, least, fix)
    if row["fix"] == "clean-up":
        row["frees"] = frees
    if unworked:  # said on this row only; every other row, and its own state, as measured
        row["words"] = f"{row['words']} Clean up can’t work out what it would free right now."
    return row


def _storage_row(low: list[Any], free: int | None, total: int | None, tight: list[Any], least: Any,
                 fix: str | None) -> dict[str, Any]:
    if low:
        return _part("storage", "Storage space", "Room for films and the app", "broken",
                     f"Almost full: {_gb(low[0].free_bytes)} free. New downloads wait until space is freed.")
    if free is not None and free < LOW_FREE:
        return _part("storage", "Storage space", "Room for films and the app", "broken",
                     f"The system disk is almost full ({_gb(free)} free).", fix=fix)
    if tight or (free is not None and total and free < LOW_SHARE * total):
        words = f"Getting full: {_gb(least.free_bytes)} free." if tight and least else \
            f"The system disk is getting full ({_gb(free or 0)} free)."
        return _part("storage", "Storage space", "Room for films and the app", "look", words, fix=fix)
    words = f"{_gb(least.free_bytes)} free for films" if least else "Working"
    return _part("storage", "Storage space", "Room for films and the app", "ok", words, fix=fix)


def overall(rows: list[dict[str, Any]]) -> tuple[str, str]:
    """The one plain answer, and the sentence under it (the first part that isn't fine)."""
    counted = [r for r in rows if r["counts"] and r["state"] in ("broken", "look")]
    worst = next((r for r in counted if r["state"] == "broken"), counted[0] if counted else None)
    if worst is None:
        return "ok", ""
    return worst["state"], f"{worst['name']}: {worst['words']}"


def events(snap: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The helper's log, newest first, in words: "Fixed itself at 21:04: restarted outside access"."""
    out = []
    for e in reversed((snap or {}).get("events", [])):
        if not isinstance(e, dict) or e.get("action") not in FIXES:
            continue
        out.append({"at": e.get("at"), "automatic": e.get("by") == "watchdog", "ok": bool(e.get("ok")),
                    "part": PART_OF[e["action"]],
                    "words": FIXES[e["action"]][0] + " " + FIXES[e["action"]][1], "why": str(e.get("why") or "")[:200]})
    return out[:10]


def record_automatic(state: Any, snap: dict[str, Any] | None) -> None:
    """Copies the watchdogs' fixes into the administrator's activity log, once each (by the helper's event id)."""
    for e in (snap or {}).get("events", []):
        if not isinstance(e, dict) or e.get("by") != "watchdog" or e.get("action") not in FIXES:
            continue
        key = str(e.get("id", ""))[:80]
        verb, what = FIXES[e["action"]][:2]
        at = e.get("at") if isinstance(e.get("at"), int | float) else time.time()
        try:
            with state.db.connect() as conn:  # at the fix's own time, not when the page was first opened after it
                if not conn.execute("SELECT 1 FROM audit WHERE username = 'watchdog' AND substr(detail, 1, ?) = ? "
                                    "LIMIT 1", (len(key) + 1, key + ":")).fetchone():
                    conn.execute("INSERT INTO audit(created_at, username, action, target, detail) VALUES(?,?,?,?,?)",
                                 (at, "watchdog", verb, what, f"{key}: {str(e.get('why') or '')[:200]}"))
        except sqlite3.Error:  # as attribution.record_done: the page still answers
            log.exception("could not record a watchdog fix")
