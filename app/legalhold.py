"""Legal hold mode (docs/SECURITY.md "Legal hold mode").

With ``CLEARSTREAM_LEGAL_HOLD`` on (``1``, ``true``, ``yes``, ``on``: pydantic's truthy words, the same as
``Settings.legal_hold``), the app deletes no log or record on a timer:

- app log files roll over by renaming only (``app/logging_setup.py``): no 7-day prune, no backups-count deletion;
- retention deletes keep their rows: ``player_starts``, expired ``sessions``, ``smart_grabs``, shown-and-cooled
  ``recommendation_feedback`` rows and the activity log's old hide rows (``audit``);
- crash-recovery journals (the Play engine's and the race's) are moved into a ``legal-hold/`` folder beside them
  instead of being unlinked.

Caches whose only purpose is to save disk (transcode output, previews, trickplay, artwork, probe and catalog caches)
are unchanged: SECURITY.md lists each with what it holds. The flag is read on each call, never cached, so a test or
an operator flips it without a restart of the module.
"""

from __future__ import annotations

import contextlib
import logging
import os
import time
from pathlib import Path

ENV = "CLEARSTREAM_LEGAL_HOLD"
FOLDER = "legal-hold"  # set-aside files go in a folder of this name beside the original
_TRUE = {"1", "true", "yes", "on", "y", "t"}

log = logging.getLogger("clearstream.legalhold")


def active() -> bool:
    """True while the legal hold is on (the environment variable, read now)."""
    return os.environ.get(ENV, "").strip().lower() in _TRUE


def set_aside(path: Path) -> Path | None:
    """Under the hold, move ``path`` into ``legal-hold/`` beside it (name + UTC stamp) instead of deleting it; off the
    hold, unlink it. Returns where it went (None when deleted or already gone). Never raises."""
    if not active():
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)
        return None
    folder = path.parent / FOLDER
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    try:
        folder.mkdir(mode=0o700, exist_ok=True)
        target = folder / f"{path.name}.{stamp}"
        n = 1
        while target.exists():  # never overwrite an earlier set-aside copy
            target = folder / f"{path.name}.{stamp}.{n}"
            n += 1
        os.replace(path, target)
        return target
    except FileNotFoundError:
        return None
    except OSError as exc:  # kept where it was: the hold forbids the delete, so a failed move leaves the file
        log.warning("legal hold: a file could not be set aside (kept in place)", extra={"file": path.name,
                                                                                         "error": str(exc)[:200]})
        return path
