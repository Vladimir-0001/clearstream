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
# Day 37 (desk, 6 cold samples on production 12-09): a helper with no snapshot under 5 s old measures afresh: 0.56-0.75
# s normally, 3.3 s once under load above 8 (a gate plus a deploy). That cold call gets 6 s; a warm one keeps 4 s.
STATUS_WAIT_COLD = 6.0
SNAPSHOT_REUSE = 5.0  # the helper's own reuse window (clearstream_helper SNAPSHOT_TTL)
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
# Day 37 (b): the helper's watchdog-only restart of a stuck qBittorrent (clearstream_helper.QBIT_ACTION) is shown as the
# restart it is; never a press (the router's FIXES only), so not in FIXES itself.
SHOWN_AS = {"restart-stuck-downloads": "restart-downloads"}


def _shown(e: dict[str, Any]) -> str | None:
    action = e.get("action")
    return SHOWN_AS.get(action, action) if isinstance(action, str) else None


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

    rows.extend(_vpn_steady(snap, no_vpn))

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

    rows.append(_still_measuring(snap, _storage(snap, volumes, min_free)))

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
    _drop_fixes_off(rows, snap)
    return rows


# Day 37 (desk review of fbcebcbc, M1): a helper whose unit doesn't turn the VPN stack's fixes on lists them in its
# snapshot's "fixes_off" (production: always). Those rows offer no button; one that isn't working says what to do
# instead, calmly (#528 review: the Health page is the administrator's, PRODUCT.md "How it talks"). Day 37, the
# lead's one switch: it also says how to turn the automatic fixes on (install.sh's one question, asked again).
# #554 review 4: two short sentences, and where to run it (the path is relative to Clearstream's folder)
FIX_OFF = (" If it stays like this, restart the server computer. To let Clearstream restart it for you, run"
           " deployment/host-helper/install.sh --vpn-fixes=yes in Clearstream’s folder on the server.")


# Day 37: the helper's watchdog counts the VPN's new tunnels (clearstream_helper.Host.vpn_tunnel). More than this
# many in an hour is a storm: the person can do something about it (usually Wi-Fi), so the row says what.
VPN_STORM = 3
# #531 review 2, the lead's words: true for Wi-Fi (11-21's storms) and for an upstream outage (11-19's), which no
# cable fixes
VPN_STORM_FIX = ("On Wi-Fi, a wired connection usually fixes this. If it keeps happening on a wired connection, "
                 "the VPN service itself may be having trouble.")


def _vpn_steady(snap: dict[str, Any] | None, no_vpn: bool) -> list[dict[str, Any]]:
    """The VPN connection row, only where the watchdog measured a tunnel (none without a VPN or a helper). Never a
    button: reconnecting is Gluetun's own job, and what fixes a storm is the network, not a restart."""
    tun = (snap or {}).get("vpn_tunnel")
    if no_vpn or not isinstance(tun, dict) or tun.get("state") != "up" or tun.get("changes_1h") is None:
        return []  # down: the Downloads row says so already
    n = int(tun["changes_1h"])
    if n > VPN_STORM:
        return [_part("vpn", "VPN connection", "Keeps downloads private", "look",
                      f"It reconnected {n} times in the last hour, so downloads keep pausing. {VPN_STORM_FIX}",
                      tun.get("last_change"))]
    return [_part("vpn", "VPN connection", "Keeps downloads private", "ok",
                  "Steady" if n == 0 else f"Steady (reconnected {n} {'time' if n == 1 else 'times'} in the last hour)",
                  tun.get("last_change"))]


def _drop_fixes_off(rows: list[dict[str, Any]], snap: dict[str, Any] | None) -> None:
    off = {f for f in ((snap or {}).get("fixes_off") or []) if isinstance(f, str)}
    if not off:
        return
    for row in rows:
        if row["fix"] in off:
            row["fix"] = None
            if row["state"] != "ok":  # #528 review M-A: a Working row just loses its button
                row["words"] = row["words"] + FIX_OFF
        elif row["id"] == "finding" and "restart-vpn" in off:
            row["words"] = row["words"].replace(" Restarting the VPN restarts it too.", "")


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
    # Day 37 (desk, production 12-09): the words name the drive that crossed its line, not the one with the fewest
    # bytes free (a 230 GB system disk at 10.4 % read "Getting full: 22 GB free" while /downloads was the one under
    # 10 %). Almost full: the fewest bytes free; getting full: the lowest share free among those over the line.
    low = sorted(low, key=lambda v: v.free_bytes)
    tight = sorted(tight, key=lambda v: v.free_bytes / v.total_bytes)
    device = disk.get("device") if isinstance(disk.get("device"), int) else None
    row = _storage_row(low, free, total, tight, least, fix, device)
    if row["fix"] == "clean-up":
        row["frees"] = frees
    # #540 nit: not on a row where only another drive is over its line (a films drive alone): Clean up can't help there
    if unworked and (_docker_tight(free, total) or not (low or tight)):
        # #552 review nit 1: before the films advice, so "Clean up" never follows it on a row without the button
        said, advice = row["words"], f" {FILMS_ADVICE}"
        head = said[:-len(advice)] if said.endswith(advice) else said
        row["words"] = f"{head} Clean up can’t work out what it would free right now.{said[len(head):]}"
    return row


DRIVES = {"downloads": "The downloads drive", "data": "The disk with Clearstream’s database",
          "config": "The disk with Clearstream’s settings"}


FILMS_DRIVE = "downloads"  # the drive films are saved to; the others hold the app (often Docker's own disk)
LIBRARY_PREFIX = "media"  # media1..N, the films library drives (app/routers/system.py): films drives too
FILMS_ADVICE = "Remove films you’re done with, or add a drive."  # never an offer to delete them for the person


def _drive(volume: Any) -> str:
    """Which drive, in plain words (app/routers/system.py's volume names)."""
    name = getattr(volume, "name", "")
    # #552 r3 (the lead: a 200 TB server has 12-24 identical drives): a library drive by its number, the order the
    # settings list them in (media1..N), so the one that's full is named, not "a" drive
    number = name[len(LIBRARY_PREFIX):]
    if name.startswith(LIBRARY_PREFIX):
        return f"Films library drive {number}" if number.isdigit() else "A films library drive"
    return DRIVES.get(name, "A drive")


def _is_films(volume: Any) -> bool:
    """A drive films are on: the downloads drive or a library drive (#552 review Minor 1)."""
    name = getattr(volume, "name", "")
    return name == FILMS_DRIVE or name.startswith(LIBRARY_PREFIX)


def _docker_tight(free: int | None, total: int | None) -> bool:
    return free is not None and (free < LOW_FREE or bool(total and free < LOW_SHARE * total))


def _storage_row(low: list[Any], free: int | None, total: int | None, tight: list[Any], least: Any,
                 fix: str | None, docker_device: int | None = None) -> dict[str, Any]:
    """Day 37 B (the lead): each drive over its line is named with its own free space, both when both are; a films
    drive alone gets calm advice and no button. Clean up and Free up space free Docker's disk only (desk,
    production 12-09: offered for a films drive alone, a press left the row as it was), so they're offered only while
    Docker's disk is under its own line, and say so when a films drive is over its line too (#540 review 1)."""
    docker_low = free is not None and free < LOW_FREE
    docker_tight = _docker_tight(free, total)
    offer = fix if docker_tight else None  # a row over its line; the "ok" row keeps "Can free up to …" (day 31)
    films_low = [v for v in low if _is_films(v)]
    films_tight = [v for v in tight if _is_films(v)]
    films = (films_low or films_tight or [None])[0]
    films_level = "almost full" if films_low else "getting full"
    # #552 review Major 1: on one disk (the usual OSS install) the films folder, the app's folders and Docker's disk are
    # the same disk: named once. Folders share a disk by st_dev, and Docker's disk too: the helper reports its st_dev.
    # #552 r3 (the lead): never by size, since a 1 TB system SSD and a 1 TB USB drive are two disks. A device that
    # isn't known (an older helper, no reading) means two disks: the safe side keeps "system disk only".
    films_dev = getattr(films, "device", None)

    def other_disk(v: Any) -> bool:
        return not _is_films(v) and (films_dev is None or getattr(v, "device", None) != films_dev)

    docker_is_films = films is not None and docker_device is not None and films_dev == docker_device
    # The other side: an app drive over its line (named by its own figure), else Docker's system disk.
    other_low = [v for v in low if other_disk(v)]
    other_tight = [v for v in tight if other_disk(v)]
    other: tuple[str, int, str] | None = None
    for drives, docker, level in ((other_low, docker_low, "almost full"), (other_tight, docker_tight, "getting full")):
        if other is None and drives:
            other = (_drive(drives[0]), drives[0].free_bytes, level)
        elif other is None and docker and not docker_is_films:
            other = ("The system disk", int(free or 0), level)
    if films is None and other is None:
        words = f"{_gb(least.free_bytes)} free for films" if least else "Working"
        return _part("storage", "Storage space", "Room for films and the app", "ok", words, fix=fix)
    state = "broken" if low or docker_low else "look"
    if other is None:  # the films drive alone: no button unless it is Docker's disk too, and what a person can do
        words = f"{_drive(films)} is {films_level}: {_gb(films.free_bytes)} free."
    elif films is None:
        name, left, level = other
        words = (f"The system disk is {level} ({_gb(left)} free)." if name == "The system disk" else
                 f"{name} is {level}: {_gb(left)} free.")
    else:
        name, left, level = other
        second = f"{name[0].lower()}{name[1:]}"
        if level == films_level:
            words = f"{_drive(films)} ({_gb(films.free_bytes)} free) and {second} ({_gb(left)} free) are both {level}."
        else:
            words = (f"{_drive(films)} is {films_level} ({_gb(films.free_bytes)} free), and {second} is {level} "
                     f"({_gb(left)} free).")
    if low:
        words += " New downloads wait until space is freed."
    if films is not None and other is not None and offer and not docker_is_films:
        words += f" {'Clean up' if offer == 'clean-up' else 'Free up space'} frees space on the system disk only."
    if films is not None:
        words += f" {FILMS_ADVICE}"
    return _part("storage", "Storage space", "Room for films and the app", state, words, fix=offer)


def _still_measuring(snap: dict[str, Any] | None, row: dict[str, Any]) -> dict[str, Any]:
    """#547 round 3 (desk Minor 2): a helper that hasn't measured Clean up yet sends {"measuring": true}. No button
    (it frees 0 so far); while Docker's disk is tight, the row says it's still being worked out, not "nothing"."""
    plan, disk = (snap or {}).get("cleanup"), (snap or {}).get("disk") or {}
    free, total = disk.get("free"), disk.get("total")
    tight = free is not None and (free < LOW_FREE or bool(total and free < LOW_SHARE * total))
    if isinstance(plan, dict) and plan.get("measuring") and row["state"] != "ok" and tight:
        row["words"] = f"{row['words']} Clean up is still working out what it can free."
    return row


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
        action = _shown(e) if isinstance(e, dict) else None
        if action not in FIXES:
            continue
        out.append({"at": e.get("at"), "automatic": e.get("by") == "watchdog", "ok": bool(e.get("ok")),
                    "part": PART_OF[action],
                    "words": FIXES[action][0] + " " + FIXES[action][1], "why": str(e.get("why") or "")[:200]})
    return out[:10]


def record_automatic(state: Any, snap: dict[str, Any] | None) -> None:
    """Copies the watchdogs' fixes into the administrator's activity log, once each (by the helper's event id)."""
    for e in (snap or {}).get("events", []):
        if not isinstance(e, dict) or e.get("by") != "watchdog" or _shown(e) not in FIXES:
            continue
        key = str(e.get("id", ""))[:80]
        verb, what = FIXES[_shown(e)][:2]  # type: ignore[index]
        at = e.get("at") if isinstance(e.get("at"), int | float) else time.time()
        try:
            with state.db.connect() as conn:  # at the fix's own time, not when the page was first opened after it
                if not conn.execute("SELECT 1 FROM audit WHERE username = 'watchdog' AND substr(detail, 1, ?) = ? "
                                    "LIMIT 1", (len(key) + 1, key + ":")).fetchone():
                    conn.execute("INSERT INTO audit(created_at, username, action, target, detail) VALUES(?,?,?,?,?)",
                                 (at, "watchdog", verb, what, f"{key}: {str(e.get('why') or '')[:200]}"))
        except sqlite3.Error:  # as attribution.record_done: the page still answers
            log.exception("could not record a watchdog fix")
