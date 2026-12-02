"""Tracker and DHT names kept resolved (day 28; docs/OPENING-ENGINE.md "Slow first lookups"). No libtorrent here.

Production, 05:48 UTC: the engine's first Get & play after 2 h 44 min idle had 7 of its 10 curated UDP trackers time
out at once, 10 s after the add (libtorrent's tracker_receive_timeout), each then failing "torrent aborted". In
libtorrent 2.0.11 a UDP tracker request fails "torrent aborted" only when its hostname lookup succeeds after the
request was already cancelled (``udp_tracker_connection::name_lookup``): those lookups took 10.5-17.5 s. gluetun
resolves over TLS, and its log shows that TLS connection renewing (a handshake) for the first request after a quiet
spell. qBittorrent, in the same namespace, announces to the same trackers all day for its many torrents, so its
lookups stay cached; the idle engine's had expired (libtorrent caches 20 min).

So the engine looks every name up itself every WARM_EVERY while the tunnel is up: gluetun's cache stays filled and
its TLS connection in use, and libtorrent's own lookups are answered at once. Tracker hostnames only, through the
tunnel's own DNS: no hash and no account in them.
"""

from __future__ import annotations

import socket
from collections.abc import Callable, Iterable
from urllib.parse import urlsplit

WARM_EVERY = 240.0  # s: under gluetun's cache times for these names, and under libtorrent's 1200 s resolver cache

# qBittorrent's DHT routers, as production's qBittorrent was seen resolving them (gluetun's log, 2026-11-27), and
# libtorrent's own default. libtorrent's default alone is one router: one slow lookup and the DHT starts empty.
DHT_BOOTSTRAP = ("dht.libtorrent.org:25401", "router.utorrent.com:6881", "dht.transmissionbt.com:6881",
                 "router.silotis.us:6881")


def hosts(trackers: Iterable[str], bootstrap: Iterable[str] = DHT_BOOTSTRAP) -> list[str]:
    """The names to keep resolved: each tracker URL's host and each DHT router's, once each, in order."""
    out: list[str] = []
    for url in trackers:
        host = urlsplit(url).hostname
        if host and host not in out:
            out.append(host)
    for node in bootstrap:
        host = node.rsplit(":", 1)[0]
        if host and host not in out:
            out.append(host)
    return out


def _resolve(host: str) -> None:
    socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)  # A and AAAA, as libtorrent asks (desk review)


class Warmer:
    """``tick(now)`` looks every name up when WARM_EVERY has passed since the last round (or never ran)."""

    def __init__(self, names: list[str], resolve: Callable[[str], None] = _resolve) -> None:
        self.names = names
        self.resolve = resolve
        self.last: float | None = None
        self.failed: dict[str, int] = {}  # per name, failed lookups in a row (for the log; nothing else uses it)

    def due(self, now: float) -> bool:
        return self.last is None or now - self.last >= WARM_EVERY

    def tick(self, now: float) -> list[str]:
        """One round if due; returns the names that failed this round."""
        if not self.due(now):
            return []
        self.last = now
        failed = []
        for name in self.names:
            try:
                self.resolve(name)
                self.failed.pop(name, None)
            except OSError:
                self.failed[name] = self.failed.get(name, 0) + 1
                failed.append(name)
        return failed
