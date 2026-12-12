"""The data disk's status line, and the Settings notes for the host helper's phone alerts (day 31; OPERATIONS.md
"What Clearstream looks after by itself", "Phone alerts for the Settings notes").

**The data disk.** The Headless soak (HEADLESS.md, what's left #8) filled the app's own disk, the database's, to 100 %
for 10 minutes: Play and saves kept working, and nothing said a word, though sign-in and new records fail once SQLite
can't grow. ``data_note`` says so under ``data_min_free_bytes`` (1 GB), from the storage bars' own reading (no extra
disk read), joined to the downloads disk's note in ``storage_note``: Settings already shows that line.

**The notes file.** Once a minute ``write`` puts the notes that are up into ``health-notes.json`` beside the database
(0600): a kind and fixed words per note, never a name, a title or a count. The host helper's ``app_note`` signal reads
it for alert-only rules (deployment/host-helper/update_actions.py; SECURITY.md "Day 31: the update actions"). A full
disk refuses the new file a rename needs, so the file is then rewritten in place: it is padded to ``FILE_BYTES``, so an
in-place write never needs a new block.

**qBittorrent's network** (day 37, docs/SELF-HEALING.md "qBittorrent's watchdog in the helper"). In the same minute
the app writes ``qbit-network.json`` beside the database (0600, the same way): qBittorrent's DHT node count and its
connection status, from the app's own client, and nothing else (no torrent, no name, no address). The host helper's
``qbit_no_network`` signal reads it, so the helper never holds qBittorrent's password and never execs into a
container to ask. ``null`` for both: qBittorrent didn't answer.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from app.storage import VolumeUsage, usage

log = logging.getLogger(__name__)

FILE_NAME = "health-notes.json"
FILE_BYTES = 2048  # the file's fixed size (padded with spaces): rewritten in place on a full disk
NETWORK_FILE = "qbit-network.json"
NETWORK_BYTES = 256
NETWORK_WAIT = 10.0  # seconds qBittorrent has to answer; slower reads as no answer (null)
WRITE_SECONDS = 60.0
WORDS = {
    "library_held": "A library drive looks missing, or many files went at once: their titles are kept.",
    "downloads_stopped": "Downloads stopped: the downloads disk is full.",
    "downloads_disk_low": "The downloads disk is nearly full, so downloads are paused.",
    "data_disk_low": "The disk with Clearstream's database is nearly full.",
    "key_dead": "A connector key stopped working.",
    "source_failing": "A search source keeps failing.",  # day 34: app/sourcehealth.py
}


def data_note(volumes: list[VolumeUsage | None], settings: Any, *, admin: bool = True) -> str | None:
    """The data disk nearly full, in plain words; None when it has room (or wasn't measured). Only the
    administrator's says the free bytes (members see storage coarse: SECURITY.md, day 30)."""
    data = next((v for v in volumes if v is not None and v.name == "data"), None)
    floor = int(getattr(settings, "data_min_free_bytes", 1024**3))
    if data is None or data.free_bytes >= floor:
        return None
    free = f" ({data.free_bytes / 1024**3:.1f} GB free)" if admin else ""
    return (f"The disk that holds Clearstream's database is nearly full{free}. Sign-ins, saved places and settings "
            "start failing once it's full: free some space on it.")


def joined(*notes: str | None) -> str | None:
    found = [n for n in notes if n]
    return " ".join(found) or None


def kinds(state: Any) -> list[str]:
    """The notes up now, by kind (``WORDS``'s order)."""
    from app import connectors, diskguard, sourcehealth

    up: set[str] = set()
    with contextlib.suppress(Exception):  # an index mid-scan: say nothing this minute
        if state.indexer.note():
            up.add("library_held")
    guard = diskguard.service(state)
    if guard.stopped_full:
        up.add("downloads_stopped")
    if guard.note(admin=False):  # what Settings says (#404 re-check item 1), not the loop's own "low"
        up.add("downloads_disk_low")
    if data_note([usage("data", state.settings.data_dir)], state.settings):
        up.add("data_disk_low")
    with contextlib.suppress(Exception):
        if connectors.keys_note(state):
            up.add("key_dead")
    with contextlib.suppress(Exception):
        if sourcehealth.note(state):
            up.add("source_failing")
    return [k for k in WORDS if k in up]


def render(found: list[str], now: float) -> bytes:
    body = json.dumps({"version": 1, "at": round(now, 1), "notes": [{"kind": k, "words": WORDS[k]} for k in found]})
    return body.encode().ljust(FILE_BYTES)[:FILE_BYTES] if len(body) <= FILE_BYTES else body.encode()


def write(folder: Path, found: list[str], now: float | None = None) -> None:
    """``health-notes.json`` (0600): a new file renamed into place, or, when the disk refuses one, the old one
    rewritten in place (its blocks are already there)."""
    _put(folder, FILE_NAME, render(found, time.time() if now is None else now))


def render_network(info: dict[str, Any] | None, now: float) -> bytes:
    """Two fields from qBittorrent's transfer info, or nulls when it didn't answer."""
    dht = info.get("dht_nodes") if isinstance(info, dict) else None
    conn = info.get("connection_status") if isinstance(info, dict) else None
    body = json.dumps({"version": 1, "at": round(now, 1),
                       "dht": int(dht) if isinstance(dht, int | float) and not isinstance(dht, bool) else None,
                       "conn": conn[:40] if isinstance(conn, str) else None})
    return body.encode().ljust(NETWORK_BYTES)


def write_network(folder: Path, info: dict[str, Any] | None, now: float | None = None) -> None:
    # the lead (#541): atomic only. On a full disk no write happens; the file goes stale and the helper can't tell
    _put(folder, NETWORK_FILE, render_network(info, time.time() if now is None else now), atomic_only=True)


async def qbit_network(state: Any) -> dict[str, Any] | None:
    """qBittorrent's transfer info from the app's client; None when it isn't set up or didn't answer in time."""
    client = getattr(state, "qbit", None)
    client = getattr(client, "qbittorrent", client)  # behind the deadline engine's router: qBittorrent's own client
    if client is None:
        return None
    try:
        return await asyncio.wait_for(client.transfer_info(), NETWORK_WAIT)
    except Exception:  # noqa: BLE001 - no answer is an answer (null): the helper's signal reads it as "can't tell"
        return None


def _put(folder: Path, name: str, data: bytes, atomic_only: bool = False) -> None:
    path = folder / name
    part = folder / (name + ".part")
    try:
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        os.replace(part, path)
        return
    except OSError:
        with contextlib.suppress(OSError):
            part.unlink()
        if atomic_only:
            raise
    fd = os.open(path, os.O_WRONLY)  # no O_TRUNC: the same blocks, overwritten (raises when there is no file yet)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


async def run_forever(state: Any) -> None:
    while True:
        try:
            found = await asyncio.to_thread(kinds, state)
            await asyncio.to_thread(write, Path(state.settings.data_dir), found)
        except Exception as exc:  # noqa: BLE001 - keep the loop alive (a locked database, a full disk, no file yet)
            log.warning("health notes not written", extra={"error": type(exc).__name__})
        try:
            info = await qbit_network(state)
            await asyncio.to_thread(write_network, Path(state.settings.data_dir), info)
        except Exception as exc:  # noqa: BLE001 - as above
            log.warning("qBittorrent's network not written", extra={"error": type(exc).__name__})
        await asyncio.sleep(WRITE_SECONDS)
