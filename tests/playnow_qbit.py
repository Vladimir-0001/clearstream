"""A qBittorrent stand-in with the timings of a real Get & play start (docs/PLAY-NOW.md "Timeline").

Shared by tests/test_playnow_*.py. Times are scaled down (a tenth of a second stands for a second or so); the doc
gives the production figures each one stands for.

- An added magnet is listed only ``list_delay`` after torrents/add answers: qBittorrent adds magnets asynchronously.
- Its file details ("metaDL", "Getting file details") arrive ``tracker_meta`` after it is listed when the link names
  a tracker, ``dht_meta`` after when it doesn't (``None``: never, as with production's DHT at 0 nodes on 2026-11-21).
- Queueing is on, with ``max_active`` downloads at most (production: 3). A new torrent that finds every slot taken
  waits in "queuedDL", unless it was added with ``addToTopOfQueue`` or topPrio reached it once listed. Like the real
  one, topPrio ignores a hash that isn't listed yet.
"""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from tests.conftest import FakeQbit

ACTIVE = {"downloading", "metaDL", "stalledDL", "forcedDL"}


class TimedQbit(FakeQbit):
    def __init__(self, *, list_delay: float = 0.05, tracker_meta: float = 0.3, dht_meta: float | None = None,
                 max_active: int = 3) -> None:
        super().__init__()
        self.list_delay, self.tracker_meta, self.dht_meta, self.max_active = list_delay, tracker_meta, dht_meta, max_active
        self.waiting: dict[str, dict[str, Any]] = {}  # added, not listed yet
        self.meta_at: dict[str, float] = {}
        self.top: list[tuple[str, bool]] = []  # topPrio calls: (hash, was it listed)
        self.added_links: list[dict[str, list[str]]] = []

    def busy(self, n: int) -> None:
        """``n`` downloads already running (fetched ahead, someone else's)."""
        for i in range(n):
            digest = f"{i:x}" * 40
            self.torrents[digest[:40]] = {"hash": digest[:40], "name": f"Busy.{i}", "state": "downloading",
                                          "progress": 0.1, "size": 1, "added_on": 0}

    def _settle(self) -> None:
        now = time.monotonic()
        for digest, t in list(self.waiting.items()):
            if now < t["listed_at"]:
                continue
            del self.waiting[digest]
            running = sum(1 for x in self.torrents.values() if x["state"] in ACTIVE)
            state = "metaDL" if t["front"] or running < self.max_active else "queuedDL"
            meta = self.tracker_meta if t["trackers"] else self.dht_meta
            self.meta_at[digest] = now + meta if meta is not None else float("inf")
            self.torrents[digest] = {"hash": digest, "name": t["name"], "state": state, "progress": 0.0,
                                     "size": 2 * 2**30, "added_on": int(time.time()), "dlspeed": 0,
                                     "save_path": "/downloads", "content_path": "", "num_seeds": 0}
        for digest, t in self.torrents.items():
            if t["state"] == "metaDL" and now >= self.meta_at.get(digest, float("inf")):
                t.update(state="downloading", dlspeed=3_100_000)  # production's median rate, docs/PLAY-NOW.md

    def handler(self, request: httpx.Request) -> httpx.Response:
        authed = f"SID={self.sid}" in request.headers.get("cookie", "")
        path = request.url.path
        if authed and path == "/api/v2/torrents/add":
            form = parse_qs(request.content.decode())
            self.added_links.append(form)
            link = form.get("urls", [""])[0]
            query = parse_qs(urlsplit(link).query)
            digest = link.split("btih:")[1][:40].lower()
            self.waiting[digest] = {"listed_at": time.monotonic() + self.list_delay, "trackers": bool(query.get("tr")),
                                    "front": form.get("addToTopOfQueue") == ["true"],
                                    "name": query.get("dn", [digest])[0]}
        if authed and path == "/api/v2/torrents/topPrio":
            self._settle()
            for digest in parse_qs(request.content.decode()).get("hashes", [""])[0].split("|"):
                listed = digest in self.torrents
                self.top.append((digest, listed))
                if listed and self.torrents[digest]["state"] == "queuedDL":
                    self.torrents[digest]["state"] = "metaDL"
            return httpx.Response(200)
        if authed and path == "/api/v2/torrents/info":
            self._settle()
        return super().handler(request)
