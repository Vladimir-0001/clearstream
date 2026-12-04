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
WRITE_SECONDS = 60.0
WORDS = {
    "library_held": "A library drive looks missing, or many files went at once: their titles are kept.",
    "downloads_stopped": "Downloads stopped: the downloads disk is full.",
    "downloads_disk_low": "The downloads disk is nearly full, so downloads are paused.",
    "data_disk_low": "The disk with Clearstream's database is nearly full.",
    "key_dead": "A connector key stopped working.",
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
    from app import connectors, diskguard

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
    return [k for k in WORDS if k in up]


def render(found: list[str], now: float) -> bytes:
    body = json.dumps({"version": 1, "at": round(now, 1), "notes": [{"kind": k, "words": WORDS[k]} for k in found]})
    return body.encode().ljust(FILE_BYTES)[:FILE_BYTES] if len(body) <= FILE_BYTES else body.encode()


def write(folder: Path, found: list[str], now: float | None = None) -> None:
    """``health-notes.json`` (0600): a new file renamed into place, or, when the disk refuses one, the old one
    rewritten in place (its blocks are already there)."""
    data = render(found, time.time() if now is None else now)
    path = folder / FILE_NAME
    part = folder / (FILE_NAME + ".part")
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
        await asyncio.sleep(WRITE_SECONDS)
