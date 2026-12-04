"""The DHT's known nodes kept across engine restarts and tunnel changes (day 30; docs/OPENING-ENGINE.md "Day 30: a DHT
that starts warm"). No libtorrent here.

libtorrent 2.0.11 keeps its DHT routing table per listen socket. The engine's re-bind (a tunnel change) closes the
sockets, and a restart starts a new session: either way the table starts empty and is rebuilt from the four routers'
names (warm.DHT_BOOTSTRAP). On loopback (the engine's own image) a re-bind took a 9-node table to 0, and 0 ten seconds
later. In production, after the 12-02 11:41 restart (gluetun and qBittorrent were still starting), the engine had 5 DHT
nodes 48 min later; after the restarts at 20:42 and 02:13 it had 102 and 187 nodes at the first press, 9 min in, against
about 320-369 once warm.

So the engine writes the nodes it knows to ``FILE`` in its state folder every ``SAVE_EVERY`` and at shutdown, keeps
them in memory over a re-bind, and adds them back (``session.add_dht_node``) each time a listen socket comes up. They
only add to the routers; they never replace them. The file holds DHT nodes' addresses (strangers on the internet), no
info-hash and no account, 0600 in the engine's own state folder.
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import logging
import os
import socket
import struct
import tempfile
from pathlib import Path
from typing import Any

log = logging.getLogger("opening_engine")

FILE = "dht.json"
SAVE_EVERY = 300.0  # s
MAX_NODES = 256  # kept and added back: libtorrent's table holds about 360 once warm
MIN_SAVE = 16  # a table at least this big may replace a bigger saved one (a cold start never wipes a warm list)

Node = tuple[str, int]
MAX_FILE = 64 * 1024  # the desk's review of #359: 256 nodes take about 13 KB; anything bigger is not ours
# Never a LAN or local address, from a file or from the table (the desk's review: defence in depth; the socket is
# tun0's, so these would go into the tunnel anyway).
ALLOW_LOCAL = False  # tests only: their DHT runs on 127.0.0.1 (tests/test_opening_engine_dht_state.py)
_LOCAL = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10",
                                             "fc00::/7")]


def _node(host: object, port: object) -> Node | None:
    """``(host, port)`` as a node to keep: an IP address string (a v4-mapped v6 one unwrapped) that is not loopback,
    link-local, multicast, unspecified or a LAN's, and a port 1-65535; else None."""
    if not isinstance(host, str) or not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ALLOW_LOCAL:
        return (str(ip), port)
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        return None
    if any(ip.version == n.version and ip in n for n in _LOCAL):
        return None
    return (str(ip), port)


def merge(nodes: list[Node], known: list[Node]) -> list[Node]:
    """The table's nodes first, then the known ones it doesn't hold, at most MAX_NODES (the desk's review: a fresh
    table of router nodes right after a rebind or a restart never pushes out the warm list; it tops it up)."""
    seen = set(nodes)
    return (nodes + [n for n in known if n not in seen])[:MAX_NODES]


def from_state(state: dict[Any, Any]) -> list[Node]:
    """The nodes in ``session.save_state(save_dht_state)``, ``{b"dht state": {b"nodes": [...], b"nodes6": [...]}}``
    (libtorrent's compact form: 6 and 18 bytes), in order, at most MAX_NODES."""
    dht = state.get(b"dht state") or {}
    out: list[Node] = []
    for raw in dht.get(b"nodes") or []:
        if isinstance(raw, bytes) and len(raw) == 6 and (
                node := _node(socket.inet_ntop(socket.AF_INET, raw[:4]), struct.unpack(">H", raw[4:])[0])):
            out.append(node)
    for raw in dht.get(b"nodes6") or []:
        if isinstance(raw, bytes) and len(raw) == 18 and (
                node := _node(socket.inet_ntop(socket.AF_INET6, raw[:16]), struct.unpack(">H", raw[16:])[0])):
            out.append(node)
    return out[:MAX_NODES]


def worth_saving(nodes: list[Node], known: list[Node]) -> bool:
    """Replace ``known`` with ``nodes``? Yes when there are some and they are at least MIN_SAVE or as many as known."""
    return bool(nodes) and len(nodes) >= min(MIN_SAVE, len(known))


def load(path: Path) -> list[Node]:
    """The saved nodes, or [] when the file is missing, unreadable or not what ``save`` writes (the engine then
    starts as before: the routers only). A bad entry is skipped, never fatal."""
    try:
        if path.stat().st_size > MAX_FILE:
            raise ValueError("too big")
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return []
    except Exception as exc:  # noqa: BLE001 - the desk's review: deep nesting raises RecursionError; a speed-up, never fatal
        log.warning("dht: saved nodes not read (%s); starting from the routers", type(exc).__name__)
        return []
    if not isinstance(data, dict) or data.get("v") != 1 or not isinstance(data.get("nodes"), list):
        log.warning("dht: saved nodes not in the expected form; starting from the routers")
        return []
    out: list[Node] = []
    for item in data["nodes"]:
        if isinstance(item, list) and len(item) == 2 and (node := _node(*item)):
            out.append(node)
    return out[:MAX_NODES]


def save(path: Path, nodes: list[Node]) -> None:
    """``nodes`` in ``path``, 0600, written to a temporary file beside it and renamed: a reader never meets half a
    file, and a write cut short leaves the old one."""
    body = json.dumps({"v": 1, "nodes": [list(n) for n in nodes[:MAX_NODES]]}).encode()
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.stem}.", suffix=".part")  # (mkstemp: 0600)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(body)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
