"""What the engine's log may say about a libtorrent alert (day 28; docs/OPENING-ENGINE.md "Logs without names"). No
libtorrent import, so tests need none.

libtorrent's ``alert.message()`` starts with the torrent's name (a title), and the engine logged it whole: production's
engine log named what the family was getting, while the app's logs use hashes only. Now an alert line is built from
parts that never hold a name: the hash prefix (the caller's ``key[:8]``), the alert's type, its tracker's scheme,
host and port (never its path: a private tracker's announce URL carries the member's passkey; merge desk review), its
error code's text and its fail count.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit


def describe(alert: Any) -> str:
    """``tracker_error_alert tracker=udp://host:port/announce error="timed out" fails=1``: never ``message()``."""
    parts = [type(alert).__name__]
    url = getattr(alert, "tracker_url", None)
    if callable(url):
        parts.append(f"tracker={_tracker(str(url()))}")
    error = getattr(alert, "error", None)
    text = getattr(error, "message", None)
    if callable(text) and getattr(error, "value", lambda: 0)():
        parts.append(f'error="{str(text())[:80]}"')
    fails = getattr(alert, "times_in_row", None)
    if isinstance(fails, int):
        parts.append(f"fails={fails}")
    return " ".join(parts)


def _tracker(url: str) -> str:
    """``udp://host:port``: a tracker's scheme, host and port only (a passkey lives in the path or the query)."""
    try:
        u = urlsplit(url)
        host = u.hostname or "?"
        return f"{u.scheme}://{host}" + (f":{u.port}" if u.port else "")
    except ValueError:
        return "?"
