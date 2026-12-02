"""The curated tracker list and when it is appended (docs/OPENING-ENGINE.md "Trackers"). No libtorrent here.

The list is config, not code: ``trackers.txt`` beside this file, or CLEARSTREAM_ENGINE_TRACKERS_FILE. The rule is
app/qbit.py ``with_trackers``'s, widened to .torrent files and to magnets that name trackers, never to a private
tracker's torrent, whose info hash must reach no other tracker:
- a .torrent: appended at the add, unless it is private (``ti.priv()``);
- a magnet that names no tracker: appended at the add (such a torrent can only be found through the DHT, which private
  torrents never use). The same for one that names only curated trackers: the app's add appends its PUBLIC_TRACKERS
  (the same list) to a tracker-less magnet before the engine sees it;
- a magnet that names any other tracker: it may be a private tracker's (a passkey in its announce URL), and that is
  known only from the metadata. So appended when the metadata arrives and says it isn't private; until then the info
  hash goes to the magnet's own trackers only.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

DEFAULT_FILE = Path(__file__).with_name("trackers.txt")
SCHEMES = ("udp://", "http://", "https://")


def load(path: str | Path | None) -> list[str]:
    """The announce URLs in ``path`` (DEFAULT_FILE when None or empty), in order, without duplicates. A line that is
    not a tracker URL stops the engine's start: a typo must not silently mean fewer peers."""
    text = Path(path or DEFAULT_FILE).read_text()
    urls: list[str] = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if not line.lower().startswith(SCHEMES) or any(c.isspace() for c in line):
            raise ValueError(f"trackers file line {n}: not an announce URL: {line[:80]!r}")
        if line not in urls:
            urls.append(line)
    return urls


def at_add(*, curated: Iterable[str], existing: Iterable[str], is_torrent: bool, private: bool) -> list[str]:
    """The trackers to append when the add arrives: those of ``curated`` not already in ``existing``."""
    have, curated = list(existing), list(curated)
    if private or (not is_torrent and not set(have) <= set(curated)):  # a magnet whose trackers may be private: later
        return []
    return [t for t in curated if t not in have]


def on_metadata(*, curated: Iterable[str], existing: Iterable[str], private: bool) -> list[str]:
    """The trackers to append when a magnet's metadata arrives (nothing new for one that got them at the add)."""
    have = list(existing)
    return [] if private else [t for t in curated if t not in have]
