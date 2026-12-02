"""An in-process double of the opening engine's v1 API (docs/OPENING-ENGINE.md "The engine's API"), for the app's
tests: an ``httpx.MockTransport`` handler with no libtorrent and no sockets.

It is proven equal to the real engine by tests/test_engine_contract.py, which runs every call the adapter
(``app.engine.DeadlineEngine``) makes against both; a change that makes them differ fails CI. Its surface is also
that of tests/test_engine_router.py's ``FakeOpening`` (``row``, ``torrents``, ``files``, ``calls``, ``order``, ``vpn``,
``down``, ``paths``), so that one can be swapped for it.

Time doesn't pass by itself here: a magnet of a torrent ``seed``-ed into the double gets its metadata at the add, any
other magnet waits for it for ever (``metaDL``, as with nobody seeding), and ``advance`` moves a download on.
Not a test file.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import re
import threading
import time
from typing import Any

import httpx

from app.qbit import ACCOUNT
from opening_engine import API_VERSION, FOCUS_MODE, lease, plan
from opening_engine.adopt import bdecode
from opening_engine.handover import info_hash

TOKEN = "engine-test-token"  # test-only value, the same as tests/test_engine_router.py's
STATES_DONE = ("uploading", "stalledUP")
QBIT_PRIORITIES = {0, 1, 6, 7}


class Torrent:
    """What the double knows of one torrent: its files, pieces and how far it got."""

    def __init__(self, torrent: bytes) -> None:
        info = bdecode(torrent)[b"info"]
        start = torrent.index(b"4:info") + 6
        self.torrent, self.key = torrent, info_hash(torrent[start:-1])
        self.name = info[b"name"].decode()
        self.piece_length = int(info[b"piece length"])
        self.num_pieces = len(info[b"pieces"]) // 20
        files = info.get(b"files")
        self.files = ([("/".join(p.decode() for p in f[b"path"]), int(f[b"length"])) for f in files] if files
                      else [("", int(info[b"length"]))])
        self.private = bool(info.get(b"private"))


class OpeningDouble:
    def __init__(self, order: list[str] | None = None, token: str = TOKEN, focus_mode: str | None = FOCUS_MODE,
                 warm_api: int | None = lease.WARM_API,
                 warm_file: str | None = getattr(lease, "WARM_FILE", None)) -> None:
        """``focus_mode``: health's ``"focus"`` (round 2). ``None`` is an engine from before it: no field, and one
        window per torrent (a focus naming another file replaces it), for the adapter's fallback. ``warm_api``:
        health's ``"warm"`` (day 28, opening_engine/lease.py); ``None``: an engine from before warms (no field, and an
        add's warm fields are ignored, as that engine ignores them). ``warm_file``: health's ``"warm_file"`` (round 4);
        ``None``: an engine before it, which ignores ``clearstream_warm_file``."""
        self.token = token
        self.focus_mode = focus_mode
        self.warm_api = warm_api
        self.warm_file = warm_file
        self.warms: dict[str, lease.Warm] = {}  # day 28: per hash, its lease (monotonic) and opening; in no list
        self.taken: set[str] = set()  # round 2: hashes whose files already exist in the save path (adopt: 409)
        self.hang: set[str] = set()  # round 2, ``async_handler``: calls that never answer ...
        self.hang_after: set[str] = set()  # ... calls done, then never answered ...
        self.hung = False  # ... and every call
        self.release = threading.Event()  # set: every hanging call ends (a refused connection)
        self.clock = time.monotonic  # the leases' clock (tests set theirs)
        self.windows: dict[str, dict[int, plan.Focus]] = {}  # per hash, per file: the engine's own Focus windows
        self.on_disk: set[str] = set()  # hashes whose files are on disk (a delete without files keeps them)
        self.torrents: dict[str, dict[str, Any]] = {}  # the rows ``torrents/info`` answers
        self.files: dict[str, list[dict[str, Any]]] = {}  # per hash, once its metadata is in
        self.calls: list[tuple[str, dict[str, Any], str | None]] = []
        self.order = order if order is not None else []
        self.vpn = "up"
        self.down = False  # True: not reachable at all
        self.known: dict[str, Torrent] = {}  # torrents someone seeds: a magnet of one gets its metadata
        self.have: dict[str, list[int]] = {}  # the piece map, 0/1/2
        self.meta: dict[str, Torrent] = {}
        self.focused: dict[str, dict[str, Any]] = {}

    # --- driving it ---
    def seed(self, torrent: bytes) -> str:
        t = Torrent(torrent)
        self.known[t.key] = t
        return t.key

    def advance(self, key: str, share: float) -> None:
        """The download's first ``share`` of pieces in (in order), as a finished one at 1."""
        t = self.meta[key]
        n = round(t.num_pieces * share)
        self.have[key] = [2] * n + [0] * (t.num_pieces - n)
        self._refresh(key)

    def row(self, digest: str, **fields: Any) -> dict[str, Any]:
        """A row as the engine's ``info`` makes it (FakeOpening's helper: tests set rows by hand too)."""
        row = {"hash": digest, "name": digest, "state": "metaDL", "category": "", "progress": 0.0, "dlspeed": 0,
               "upspeed": 0, "size": 0, "total_size": 0, "amount_left": 0, "num_seeds": 0, "num_leechs": 0,
               "save_path": "/downloads", "content_path": f"/downloads/{digest}", "added_on": int(time.time()),
               "completion_on": 0, "eta": 8640000, "seq_dl": False, "f_l_piece_prio": False, "priority": 0,
               "engine": "opening", "deadlines": 0, "overdue": 0}
        row.update(fields)
        self.torrents[digest] = row
        return row

    def paths(self) -> list[str]:
        return [path for path, _body, _account in self.calls]

    async def async_handler(self, request: httpx.Request) -> httpx.Response:
        """``handler`` for an ``httpx.MockTransport`` that may hang (round 2): a call whose last path part is in
        ``hang`` never answers; one in ``hang_after`` does its work, then never answers (an engine that adopted but
        whose answer was lost); ``hung`` set: every call hangs."""
        name = request.url.path.rsplit("/", 1)[-1]
        if self.hung or name in self.hang:
            await self._held_up()
        answer = self.handler(request)
        if name in self.hang_after:
            await self._held_up()
        return answer

    async def _held_up(self) -> None:
        """Until ``release`` (a test's teardown, before its app closes: a call still hanging then would be another
        event loop's task at the app's close)."""
        await asyncio.to_thread(self.release.wait)  # (a threading.Event: the apps' loops differ)
        raise httpx.ConnectError("engine double released")

    # --- the engine's state, as engine.py computes it ---
    def _metadata(self, key: str, t: Torrent) -> None:
        self.meta[key] = t
        self.have.setdefault(key, [0] * t.num_pieces)
        prio = {f["index"]: f["priority"] for f in self.files.get(key, [])}
        self.files[key] = [{"index": i, "name": f"{t.name}/{p}" if p else t.name, "size": size, "progress": 0.0,
                            "priority": prio.get(i, 1), "piece_range": self._range(t, i), "is_seed": False}
                           for i, (p, size) in enumerate(t.files)]
        self._refresh(key)

    @staticmethod
    def _span(t: Torrent, i: int) -> plan.Span:
        offset = sum(size for _p, size in t.files[:i])
        return plan.Span(offset, t.files[i][1], t.piece_length, t.num_pieces)

    @staticmethod
    def _range(t: Torrent, i: int) -> list[int]:
        offset = sum(size for _p, size in t.files[:i])
        size = t.files[i][1]
        return [offset // t.piece_length, max(offset, offset + size - 1) // t.piece_length]

    def _refresh(self, key: str) -> None:
        row, t = self.torrents[key], self.meta.get(key)
        if t is None:
            return
        have = self.have[key]
        wanted = [f for f in self.files[key] if f["priority"]]
        size = sum(f["size"] for f in wanted)
        done_pieces = {i for i, s in enumerate(have) if s == 2}
        for f in self.files[key]:
            first, last = f["piece_range"]
            span = range(first, last + 1)
            f["progress"] = sum(1 for p in span if p in done_pieces) / len(span) if f["size"] else 1.0
        got = min(size, sum(round(f["progress"] * f["size"]) for f in wanted))
        done = bool(size) and got >= size
        paused = row["state"].startswith("stopped")
        state = ("stoppedUP" if done else "stoppedDL") if paused else ("stalledUP" if done else "stalledDL")
        row.update(name=t.name, state=state, size=size, total_size=sum(s for _p, s in t.files),
                   amount_left=max(0, size - got), progress=got / size if size else 0.0,
                   content_path=f"{row['save_path']}/{t.name}", completion_on=row["completion_on"] or (
                       int(time.time()) if done else 0))

    def _add(self, key: str, t: Torrent | None, form: dict[str, Any], warm: lease.Warm | None = None) -> None:
        if key in self.torrents and (warm is not None or key in self.warms):
            raise ValueError("a warm holds this torrent" if key in self.warms else "this torrent is held")
        if key in self.torrents:
            return
        check = getattr(lease, "check", None)  # (an engine from before round 2 checked neither)
        if warm is not None and check is not None:  # round 2: only under .cs-warm/, and only so many (lease.check)
            check(str(form.get("savepath") or "/downloads"), "/downloads", len(self.warms))
        self.row(key, category=str(form.get("category", "")), save_path=str(form.get("savepath") or "/downloads"))
        self.on_disk.add(key)
        if warm is not None:
            self.warms[key] = warm
        if t is not None:
            self._metadata(key, t)

    def _expire(self) -> None:
        """The engine's ``_expire_warms``: a warm past its lease goes with its files."""
        now = self.clock()
        for key in [k for k, w in self.warms.items() if w.expired(now)]:
            self._remove(key, files=True)

    def _remove(self, key: str, *, files: bool) -> None:
        for table in (self.torrents, self.files, self.meta, self.have, self.focused, self.windows):
            table.pop(key, None)
        was_warm = self.warms.pop(key, None) is not None
        if files or was_warm:  # a warm's files are nobody's
            self.on_disk.discard(key)

    def wanted(self, key: str) -> set[int]:
        """A warm's wanted pieces (``lease.wanted``), as the engine shapes it: over the file the app named for a
        ``pick`` warm (round 5, the desk's MINOR: none before it is named), else over its largest file."""
        t = self.meta[key]
        warm = self.warms[key]
        if getattr(warm, "pick", False):
            if warm.file is None:
                return set()  # (upload mode: it asks for nothing until its file is named)
            return lease.wanted(self._span(t, warm.file), warm)
        largest = max(range(len(t.files)), key=lambda i: t.files[i][1])
        return lease.wanted(self._span(t, largest), warm)

    # --- the API ---
    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("engine down")
        path = request.url.path
        ctype = request.headers.get("content-type", "")
        if path == "/api/v2/auth/login" and request.method == "POST":
            ok = dict(httpx.QueryParams(request.content.decode())).get("password") == self.token
            return httpx.Response(200 if ok else 403, text="Ok." if ok else "Fails.",
                                  headers={"set-cookie": f"SID={self.token}; HttpOnly"} if ok else {})
        cookie = re.search(r"SID=([^;]+)", request.headers.get("cookie", ""))
        if self.token not in (request.headers.get("x-engine-token"), cookie and cookie.group(1)):
            return httpx.Response(403, text="Forbidden")
        files: list[bytes] = []
        if request.method == "GET":
            body: dict[str, Any] = dict(request.url.params)
        elif ctype.startswith("application/json"):
            body = json.loads(request.content or b"{}")
        elif ctype.startswith("multipart/form-data"):
            body = {k.decode(): v.decode("latin-1") for k, v in
                    re.findall(rb'name="([^"]+)"\r\n\r\n(.*?)\r\n--', request.content, re.S)}
            files = re.findall(rb"application/x-bittorrent\r\n\r\n(.*?)\r\n--", request.content, re.S)
        else:
            body = dict(httpx.QueryParams(request.content.decode()))
        self.calls.append((path.rsplit("/", 1)[-1], body, ACCOUNT.get()))
        self.order.append("engine " + path.rsplit("/", 1)[-1])
        try:
            return self._route(request.method, path, body, files)
        except (ValueError, KeyError) as exc:
            return httpx.Response(400, json={"error": str(exc)[:200]})

    def _route(self, method: str, path: str, body: dict[str, Any], files: list[bytes]) -> httpx.Response:
        key = str(body.get("hash", "")).lower()
        hashes = [h for h in str(body.get("hashes", "")).lower().split("|") if h]
        self._expire()
        if method == "GET" and path == "/api/v2/app/version":
            return httpx.Response(200, text="v5.1.0-clearstream-engine")
        if method == "GET" and path == "/api/v2/clearstream/health":
            health = {"vpn": self.vpn, "interface": "tun0", "listen_port": 6882, "dht_nodes": 0,
                      "torrents": len(set(self.torrents) - set(self.warms)), "tunnel_changes": 0,
                      "libtorrent": "2.0.11.0", "api": API_VERSION}
            if self.focus_mode:
                health["focus"] = self.focus_mode
            if self.warm_api:
                health["warm"] = self.warm_api
                if self.warm_file:
                    health["warm_file"] = self.warm_file
            return httpx.Response(200, json=health)
        if method == "GET" and path == "/api/v2/torrents/info":
            want = {h for h in str(body.get("hashes", "")).lower().split("|") if h}
            category = body.get("category")
            return httpx.Response(200, json=[r for k, r in self.torrents.items()
                                             if (not want or k in want) and k not in self.warms
                                             and (category is None or r["category"] == category)])
        if method == "POST" and path == "/api/v2/torrents/add":
            if self.vpn != "up":
                return httpx.Response(503, json={"error": "vpn_down"})
            pick = str(body.get("clearstream_warm_file", "")) if self.warm_file else ""  # (round 4; older: ignored)
            fields = (str(body.get("clearstream_warm", "")), str(body.get("clearstream_warm_bytes", "")), self.clock())
            asked = (lease.ask(*fields, pick) if pick else lease.ask(*fields)) if self.warm_api else None
            added = []
            for raw in files:
                t = Torrent(raw)
                self._add(t.key, t, body, asked and dataclasses.replace(asked))
                added.append(t.key)
            for uri in str(body.get("urls", "")).split("\n"):
                match = re.search(r"btih:([0-9a-fA-F]{40})", uri)
                if match:
                    k = match.group(1).lower()
                    self._add(k, self.known.get(k), body, asked and dataclasses.replace(asked))
                    added.append(k)
            return httpx.Response(200, text="Ok." if added else "Fails.")
        if method == "POST" and path == "/api/v2/clearstream/warm" and self.warm_api:
            seconds = lease.number(str(body.get("lease", "")), "lease", lease.LEASE_MAX)
            held = [k for k in hashes if k in self.warms]
            for k in held:
                self.warms[k].until = self.clock() + seconds
            return httpx.Response(200, json={"held": held})
        if method == "POST" and path == "/api/v2/clearstream/adopt" and self.warm_api:
            if key not in self.warms:
                return httpx.Response(404, text="Not Found")
            if key in self.taken:  # round 2: files of the same names already in the save path: refused, untouched
                return httpx.Response(409, json={"error": "conflict"})
            warm = self.warms.pop(key)
            if getattr(warm, "pick", False) and warm.file is not None:  # round 4: only the named file stays wanted (the engine's adopt)
                for f in self.files.get(key, []):
                    f["priority"] = 1 if f["index"] == warm.file else 0
            self.torrents[key]["save_path"] = str(body.get("savepath") or "/downloads")
            self._refresh(key)
            return httpx.Response(200, json={"ok": True, "moved": True})
        if method == "POST" and path in ("/api/v2/torrents/stop", "/api/v2/torrents/start"):
            for k in hashes:  # 200, skipping a hash the engine doesn't hold (qBittorrent's way)
                if k in self.torrents:
                    row = self.torrents[k]
                    stop = path.endswith("stop")
                    if k in self.meta:
                        row["state"] = "stoppedDL" if stop else "stalledDL"
                        self._refresh(k)
                    elif stop != row["state"].startswith("stopped"):
                        row["state"] = "stoppedDL" if stop else "metaDL"
            return httpx.Response(200)
        if method == "POST" and path == "/api/v2/torrents/delete":
            for k in hashes:  # a hash just handed over is gone: 200 all the same
                self._remove(k, files=str(body.get("deleteFiles", "")).lower() == "true")
            return httpx.Response(200)
        if method == "POST" and path in ("/api/v2/torrents/topPrio", "/api/v2/torrents/toggleFirstLastPiecePrio"):
            return httpx.Response(200)
        if (key and key not in self.torrents) or (path in ("/api/v2/torrents/files", "/api/v2/torrents/properties",
                                                           "/api/v2/torrents/pieceStates") and not key):
            return httpx.Response(404, text="Not Found")
        t = self.meta.get(key)
        if method == "GET" and path == "/api/v2/torrents/files":
            return httpx.Response(200, json=self.files.get(key, []) if t else [])
        if method == "GET" and path == "/api/v2/torrents/properties":
            return httpx.Response(200, json={"save_path": self.torrents[key]["save_path"],
                                             "piece_size": t.piece_length if t else 0,
                                             "pieces_num": t.num_pieces if t else 0,
                                             "pieces_have": self.have.get(key, []).count(2)})
        if method == "GET" and path == "/api/v2/torrents/pieceStates":
            return httpx.Response(200, json=self.have.get(key, []) if t else [])
        if method == "POST" and path == "/api/v2/torrents/filePrio":
            priority = int(body.get("priority", ""))
            if priority not in QBIT_PRIORITIES:
                raise ValueError("priority must be 0, 1, 6 or 7")
            for i in (int(i) for i in str(body.get("id", "")).split("|") if i):
                if t is not None:
                    self.files[key][i]["priority"] = priority
                if priority == 0:
                    self.windows.get(key, {}).pop(i, None)  # as the engine: a file nobody wants keeps no window
            self._refresh(key)
            return httpx.Response(200)
        if method == "POST" and path == "/api/v2/clearstream/focus":
            if t is None:
                return httpx.Response(409, json={"error": "no_metadata"})
            mine = self.windows.setdefault(key, {})
            new = plan.parse_focus(body, mine.get(body.get("file", 0)))  # the engine's own parser and refusals
            if new.file >= len(t.files):
                raise ValueError("no such file")
            self.focused[key] = body
            if self.focus_mode != "file":
                mine.clear()  # an engine from before "focus": one window per torrent
            mine[new.file] = new
            warm = self.warms.get(key)
            if warm is not None and getattr(warm, "pick", False) and warm.file is None:
                warm.file = new.file  # round 4: the app names a pick warm's file (the engine's ``focus``)
            # the engine's own plan, merged per file, over this piece map: the count can't drift from the engine's
            spans = {f: self._span(t, f) for f in mine}
            wanted = plan.merged(mine, spans, [s == 2 for s in self.have[key]], time.monotonic())
            self.torrents[key]["deadlines"] = len(wanted)
            return httpx.Response(200, json={"ok": True, "deadlines": len(wanted)})
        if method == "GET" and path == "/api/v2/clearstream/metainfo":
            if t is None:
                return httpx.Response(409, json={"error": "no_metadata"})
            return httpx.Response(200, content=t.torrent, headers={"content-type": "application/x-bittorrent"})
        if method == "POST" and path == "/api/v2/clearstream/release":
            row = self.torrents[key]
            row["state"] = "stoppedUP" if row["progress"] >= 1 else "stoppedDL"
            have = self.have.get(key, [])
            return httpx.Response(200, json={"ok": True, "all_pieces": bool(have) and all(s == 2 for s in have),
                                             "wanted_done": row["progress"] >= 1})
        return httpx.Response(404, text="Not Found")
