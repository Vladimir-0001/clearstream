"""Disk usage reporting and free-space guardrails."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from pydantic import BaseModel


class VolumeUsage(BaseModel):
    name: str
    path: str
    total_bytes: int
    used_bytes: int
    free_bytes: int
    device: int | None = None  # st_dev: folders on one disk share it, so the UI shows the disk once


def usage(name: str, path: Path) -> VolumeUsage | None:
    try:
        du = shutil.disk_usage(path)
        device = os.stat(path).st_dev
    except OSError:
        return None
    return VolumeUsage(name=name, path=str(path), total_bytes=du.total, used_bytes=du.used, free_bytes=du.free,
                       device=device)


def has_free_space(path: Path, min_free_bytes: int) -> bool:
    try:
        return shutil.disk_usage(path).free >= min_free_bytes
    except OSError:
        return False
