"""Choosing the drive for films on the set-up page (docs/SECURITY.md "The drive helper", docs/SETUP.md).

The app can't connect a drive: it has no rights over the computer it runs on. install.sh can leave a small system
service there (``install.sh --drive-helper``) that this module asks through a socket. It understands two lines, "list"
and "use ID", and decides by itself which drives exist and may be used; a page or the app never sends it a folder or a
name. After "use" the drive's name is kept in ``config/films-drive`` and the app starts again with it
(``app/config.py with_films_drive``), as every part of it reads its folders once.

The service isn't there for good: it removes itself once a drive is connected, or a day after it was installed. Its
socket is gone then, and what is left to know is in the folder of connected drives.

Offered only while nothing would be left behind: no download yet, and nothing in the downloads folder.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import signal
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.config import DRIVE_NAME, drive_choice_file, plain_folders
from app.deps import AdminCsrfDep, AdminDep, StateDep
from app.qbit import QbitError

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin/drives", tags=["admin"])

ANSWER_BYTES = 64 * 1024
LIST_WAIT, USE_WAIT = 30.0, 100.0  # seconds; a sleeping drive needs a while. systemd ends the helper after 120
SILENT = "The computer's drive service doesn't answer. Run install.sh again in Static's folder, then reload this page."
ENDED = ("The list of drives has turned itself off: it is there for a day after Static is installed. To bring it back, "
         "run this in Static's folder, then press Look again: sh install.sh --offer-drives")
_asking = asyncio.Lock()  # the helper takes one question at a time


class HelperError(Exception):
    """What went wrong, in words for the page."""


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # None: the drive that is connected already, when choosing it was cut short before.
    id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9-]{1,64}$")


async def _ask(socket: Path, line: str, wait: float) -> list[list[str]]:
    """The helper's answer, a list of fields for each line, or HelperError."""
    async def talk() -> bytes:
        reader, writer = await asyncio.open_unix_connection(str(socket))
        try:
            writer.write(line.encode() + b"\n")
            await writer.drain()
            data = b""
            while chunk := await reader.read(8192):
                data += chunk
                if len(data) > ANSWER_BYTES:
                    raise HelperError(SILENT)
            return data
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    try:
        async with _asking:
            data = await asyncio.wait_for(talk(), wait)
            if not data:  # systemd was still ending the last question, and closed this one unasked
                await asyncio.sleep(1)
                data = await asyncio.wait_for(talk(), wait)
    except (OSError, asyncio.TimeoutError) as exc:
        log.warning("the drive helper didn't answer: %s", type(exc).__name__)
        raise HelperError(SILENT) from exc
    rows = [row.split("|") for row in data.decode("utf-8", "replace").splitlines()]
    if rows and rows[0][0] == "sorry" and len(rows[0]) == 2:
        raise HelperError(rows[0][1])
    if not rows or rows[-1] != ["end"]:
        raise HelperError(SILENT)
    return rows[:-1]


def _size(value: str) -> str:
    n = int(value) if re.fullmatch(r"[0-9]{1,18}", value) else 0
    return f"{n / 1e12:.1f} TB" if n >= 1e12 else f"{n / 1e9:.0f} GB"


def _view(rows: list[list[str]]) -> dict[str, Any]:
    """The drives in words. A line that isn't in the helper's own form is left out."""
    out: dict[str, Any] = {"connected": None, "because": None, "drives": [], "others": []}
    for row in rows:
        match row:
            case ["in", name] if DRIVE_NAME.fullmatch(name):
                out["connected"] = name
            case ["because", words]:
                out["because"] = words
            case ["ok", name, drive, form, size, free]:
                room = f"{_size(free)} free of {_size(size)}" if free else f"{_size(size)} in all"
                out["drives"].append({"name": name, "id": drive, "words": f"{room} ({form})"})
            case ["no", name, size, words]:
                out["others"].append({"name": name, "words": f"{_size(size)}: {words}."})
    return out


def _ended(settings: Any) -> bool:
    return not os.path.lexists(settings.drive_helper)


def _connected(settings: Any) -> str | None:
    """The drive the service connected before it ended, plugged in or not: install.sh makes one folder for each."""
    try:
        names = [entry.name for entry in os.scandir(settings.drives_dir) if entry.is_dir(follow_symlinks=False)]
    except OSError:
        return None
    return names[0] if len(names) == 1 and DRIVE_NAME.fullmatch(names[0]) else None


def _empty(folder: Path) -> bool:
    """No file in it, however deep, but the one Git keeps the folder with. One that can't be read isn't called empty."""
    def stop(exc: OSError) -> None:
        raise exc
    try:
        return not any(set(files) - {".gitkeep"} for _, _, files in os.walk(folder, onerror=stop))
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _fresh(state: Any) -> bool:
    settings = state.settings
    if settings.drive_helper is None or settings.drives_dir is None or not plain_folders(settings):
        return False
    with state.db.connect() as conn:
        if conn.execute("SELECT 1 FROM media WHERE root_index = 0 LIMIT 1").fetchone():
            return False
    return _empty(settings.downloads_dir)


async def offered(state: Any) -> bool:
    """May a drive be chosen on the page now? Only while no film was downloaded: Static can't move them yet."""
    if not await asyncio.to_thread(_fresh, state):
        return False
    try:
        return not await state.qbit.torrents()
    except QbitError:  # it isn't running before a VPN is set up; then the empty folder says enough
        return True


@router.get("")
async def drives(state: StateDep, _: AdminDep) -> dict[str, Any]:
    if not await offered(state):
        return {"offered": False}
    if _ended(state.settings):
        name = await asyncio.to_thread(_connected, state.settings)
        return {"offered": True, **_view([]), "connected": name, "ended": None if name else ENDED}
    try:
        return {"offered": True, **_view(await _ask(state.settings.drive_helper, "list", LIST_WAIT))}
    except HelperError as exc:
        raise HTTPException(409, str(exc)) from exc


def _keep(path: Path, name: str) -> None:
    part = path.with_name(f".{path.name}.part")
    with open(part, "w", encoding="utf-8") as out:
        out.write(name + "\n")
        out.flush()
        os.fsync(out.fileno())
    os.replace(part, path)


def _start_again() -> None:
    """Docker starts the container again (``restart: unless-stopped``), now with the drive."""
    os.kill(os.getpid(), signal.SIGTERM)


@router.post("")
async def use(body: Choice, state: StateDep, _: AdminCsrfDep) -> dict[str, str]:
    if not await offered(state):
        raise HTTPException(409, "Static already keeps its films somewhere, and can't move them yet.")
    if not _ended(state.settings):
        try:
            rows = await _ask(state.settings.drive_helper, f"use {body.id}" if body.id else "list",
                              USE_WAIT if body.id else LIST_WAIT)
        except HelperError as exc:
            raise HTTPException(409, str(exc)) from exc
        name = _view(rows)["connected"]
    else:
        name = None if body.id else await asyncio.to_thread(_connected, state.settings)
        if name is None:
            raise HTTPException(409, ENDED)
    if name is None:
        raise HTTPException(409, "No drive is connected for Static yet. Choose one from the list.")
    try:
        await asyncio.to_thread(_keep, drive_choice_file(state.settings), name)
    except OSError as exc:
        log.warning("the chosen drive couldn't be kept: %s", type(exc).__name__)
        raise HTTPException(409, f"The drive {name} is connected, but Static couldn't save the choice. Check that "
                                 "this computer's own disk isn't full, then try again.") from exc
    log.info("films go to the drive %s from now on; starting again", name)
    asyncio.get_running_loop().call_later(1, _start_again)
    return {"name": name}


async def save_on_the_drive(state: Any, wait: float = 15.0) -> None:
    """qBittorrent's own two folders were written for this computer's disk before the drive was chosen. Every download
    names its folder, but unfinished files would still go to the old one. Folders changed by hand are left alone."""
    save = state.settings.qbit_save_path
    while True:
        with contextlib.suppress(QbitError):
            now = await state.qbit.preferences()
            changes = {key: new for key, old, new in (("save_path", "/downloads", save),
                                                      ("temp_path", "/downloads/temp", f"{save}/temp"))
                       if str(now.get(key, "")).rstrip("/") == old}
            if changes:
                await state.qbit.set_preferences(changes)
            return
        await asyncio.sleep(wait)
        wait = min(wait * 2, 600.0)
