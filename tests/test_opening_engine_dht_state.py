"""Day 30 (opening_engine/dhtstate.py; docs/OPENING-ENGINE.md "Day 30: a DHT that starts warm"): the DHT's known
nodes kept across an engine restart and a tunnel change. The pure parts (no libtorrent), then the real engine on a
small DHT of libtorrent sessions on loopback (each on a port of its own, nothing beyond 127.0.0.1).

Before day 30 a restart's new session and a re-bind's new socket both started with an empty routing table, rebuilt only
from the routers' names: here (no router reachable) they stay at 0 nodes."""

from __future__ import annotations

import contextlib
import json
import os
import socket
import struct
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from opening_engine import dhtstate
from tests.engine_swarm import needs_libtorrent, until

# --- the pure parts ---


def _compact(host: str, port: int) -> bytes:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    return socket.inet_pton(family, host) + struct.pack(">H", port)


def test_the_saved_state_s_compact_nodes_are_read_v4_and_v6() -> None:
    state = {b"dht state": {b"node-id": b"x" * 20, b"nodes": [_compact("203.0.113.7", 6881), b"short"],
                            b"nodes6": [_compact("2001:db8::1", 51413)]}}
    assert dhtstate.from_state(state) == [("203.0.113.7", 6881), ("2001:db8::1", 51413)]
    assert dhtstate.from_state({}) == []


def test_saved_nodes_round_trip_in_a_0600_file(tmp_path: Path) -> None:
    path = tmp_path / dhtstate.FILE
    nodes = [("203.0.113.7", 6881), ("2001:db8::1", 51413)]
    dhtstate.save(path, nodes)
    assert dhtstate.load(path) == nodes
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert [p.name for p in tmp_path.iterdir()] == [dhtstate.FILE]  # no .part left behind


@pytest.mark.parametrize("body", [b"\xff\xfe not json", b"[1, 2]", b'{"v": 2, "nodes": []}', b'{"v": 1}', b""])
def test_a_corrupt_or_foreign_file_starts_from_the_routers(tmp_path: Path, body: bytes) -> None:
    """Guard: a file the engine can't use is never fatal; the DHT then starts as before day 30."""
    path = tmp_path / dhtstate.FILE
    path.write_bytes(body)
    assert dhtstate.load(path) == []
    assert dhtstate.load(tmp_path / "missing.json") == []


def test_bad_entries_are_skipped_and_the_rest_kept(tmp_path: Path) -> None:
    path = tmp_path / dhtstate.FILE
    path.write_text(json.dumps({"v": 1, "nodes": [["203.0.113.7", 6881], ["not-an-ip", 1], ["203.0.113.8", 0],
                                                  ["203.0.113.9", 70000], ["203.0.113.10", True], "x", [1, 2, 3],
                                                  ["2001:db8::2", 6881]]}))
    assert dhtstate.load(path) == [("203.0.113.7", 6881), ("2001:db8::2", 6881)]


def test_a_hostile_file_never_stops_the_engine(tmp_path: Path) -> None:
    """The desk's review of #359. Fails before: 100k levels of nesting raised RecursionError out of load(), so
    Engine.__init__ failed and the engine crash-looped; a file over MAX_FILE is not read at all."""
    path = tmp_path / dhtstate.FILE
    path.write_text("[" * 100_000 + "]" * 100_000)
    assert dhtstate.load(path) == []
    path.write_text(json.dumps({"v": 1, "nodes": [["203.0.113.7", 6881]] * 6000}))  # about 120 KB
    assert path.stat().st_size > dhtstate.MAX_FILE
    assert dhtstate.load(path) == []


def test_never_a_lan_local_or_odd_address(tmp_path: Path) -> None:
    """The desk's review of #359: no node points at the LAN, this host or a multicast group, and a non-string host is
    never handed to add_dht_node (which would resolve "True" as a name); a v4-mapped v6 address is kept as v4."""
    path = tmp_path / dhtstate.FILE
    path.write_text(json.dumps({"v": 1, "nodes": [
        ["192.168.1.22", 6881], ["192.168.1.10", 6881], ["172.20.0.5", 6881], ["100.64.1.1", 6881], ["127.0.0.1", 6881],
        ["0.0.0.0", 6881],  # noqa: S104 - a node to refuse, not a bind
        ["224.0.0.1", 6881], ["169.254.1.1", 6881], ["fe80::1", 6881], ["fd00::1", 6881],
        [True, 6881], [3405803783, 6881], ["::ffff:192.168.1.1", 6881], ["::ffff:203.0.113.5", 6881],
        ["203.0.113.7", 6881]]}))
    assert dhtstate.load(path) == [("203.0.113.5", 6881), ("203.0.113.7", 6881)]
    lan = {b"dht state": {b"nodes": [_compact("192.168.1.15", 6881), _compact("203.0.113.8", 6881)]}}
    assert dhtstate.from_state(lan) == [("203.0.113.8", 6881)]


def test_a_fresh_table_tops_up_the_warm_list_never_replaces_it() -> None:
    """The desk's review of #359: right after a rebind the table holds a few router nodes; the list keeps the known
    ones behind them, the table's first, at most MAX_NODES."""
    warm = [("203.0.113.1", p) for p in range(1, 257)]
    fresh = [("203.0.113.2", 1), ("203.0.113.1", 5)]
    merged = dhtstate.merge(fresh, warm)
    assert merged[:2] == fresh and len(merged) == dhtstate.MAX_NODES and len(set(merged)) == dhtstate.MAX_NODES


def test_a_cold_table_never_replaces_a_warm_list() -> None:
    """Guard: a restart that bootstrapped badly (production 12-02: 5 nodes after 48 min) keeps the bigger list."""
    warm = [("203.0.113.1", p) for p in range(1, 301)]
    assert not dhtstate.worth_saving([("203.0.113.1", 1)] * 5, warm)
    assert not dhtstate.worth_saving([], [])
    assert dhtstate.worth_saving([("203.0.113.1", 1)] * dhtstate.MIN_SAVE, warm)
    assert dhtstate.worth_saving([("203.0.113.1", 1)] * 3, [("203.0.113.1", 1)] * 2)


# --- the real engine on a loopback DHT ---

# libtorrent's DHT keeps one node per /24 in a bucket and ignores loopback by default: relaxed for loopback only, here
# (production keeps libtorrent's defaults). No router: the only way to a node is what the test (or the file) gives.
LOOPBACK_DHT = {"dht_restrict_routing_ips": False, "dht_restrict_search_ips": False, "dht_enforce_node_id": False,
                "dht_prefer_verified_node_ids": False, "dht_ignore_dark_internet": False,
                "dht_bootstrap_nodes": ""}


def _hub(n: int = 8) -> list[Any]:
    """``n`` libtorrent sessions forming a DHT on loopback, each told of every other."""
    import libtorrent as lt

    hub = [lt.session({"listen_interfaces": "127.0.0.1:0", "enable_dht": True, "enable_lsd": False,
                       "enable_upnp": False, "enable_natpmp": False, "alert_mask": 0, **LOOPBACK_DHT})
           for _ in range(n)]
    for a in hub:
        for b in hub:
            if a is not b:
                a.add_dht_node(("127.0.0.1", b.listen_port()))
    return hub


def _nodes(engine: Any) -> int:
    return int(engine.ses.status().dht_nodes)


@contextlib.contextmanager
def _engine(base: Path, **cfg: Any) -> Iterator[Any]:
    """``opening_engine.Engine`` on ``lo`` with the DHT on, its settings relaxed for loopback (LOOPBACK_DHT, also after
    a re-bind). ``base/sysfs`` is a copy of lo's ifindex the test can change: a new tunnel."""
    from opening_engine.engine import Config, Engine

    class LoopbackEngine(Engine):
        def _settings(self) -> dict[str, Any]:
            # (libtorrent 2.0.11 runs no DHT on a socket listening on the device "lo", only on 127.0.0.1; production
            # listens on tun0, which has the DHT: 320-369 nodes in its log)
            return {**super()._settings(), **LOOPBACK_DHT, "listen_interfaces": "127.0.0.1:0"}

    sysfs = base / "sysfs"
    (sysfs / "lo").mkdir(parents=True, exist_ok=True)
    (sysfs / "lo" / "ifindex").write_text(Path("/sys/class/net/lo/ifindex").read_text())
    (base / "downloads").mkdir(parents=True, exist_ok=True)
    engine = LoopbackEngine(Config(downloads=str(base / "downloads"), state=base / "state", torrent_interface="lo",
                                   torrent_port=0, dht=True, sysfs=sysfs, **cfg))
    try:
        until(lambda: engine.kill.up, 15, what="the kill switch sees lo up")
        yield engine
    finally:
        engine.close()


def _bootstrapped(engine: Any, hub: list[Any]) -> int:
    """The hub's nodes told to the engine at each look until its table holds 4 (CI 4072, the desk: told once at the
    start, on a loaded runner they could come before the engine's DHT socket was up and be dropped; it never
    bootstrapped in 30 s, and passed alone)."""
    def told() -> int:
        for h in hub:
            engine.ses.add_dht_node(("127.0.0.1", h.listen_port()))
        return _nodes(engine) >= 4 and _nodes(engine)

    return int(until(told, 30, what="the engine's DHT bootstrapped"))


@pytest.fixture
def loopback_nodes(monkeypatch: pytest.MonkeyPatch) -> None:
    """These engines' DHT runs on 127.0.0.1, which production's nodes never are (dhtstate._node)."""
    monkeypatch.setattr(dhtstate, "ALLOW_LOCAL", True)


@needs_libtorrent
def test_a_restarted_engine_s_dht_starts_with_the_nodes_it_knew(tmp_path: Path, loopback_nodes: None) -> None:
    hub = _hub()
    with _engine(tmp_path) as first:
        _bootstrapped(first, hub)
    with _engine(tmp_path) as second:  # a new session on a new port: no node of the hub knows it
        until(lambda: _nodes(second) >= 4, 20, what="the restarted engine's DHT has the saved nodes back")
        assert len(second._dht_known) >= 4
    assert dhtstate.load(tmp_path / "state" / dhtstate.FILE), "the second run's shutdown saved its nodes too"


@needs_libtorrent
def test_a_tunnel_change_keeps_the_dht_s_nodes(tmp_path: Path, loopback_nodes: None) -> None:
    hub = _hub()
    with _engine(tmp_path) as engine:
        _bootstrapped(engine, hub)
        # Day 37 (flake team; CI 5331, 5360): the change came one tick after the tunnel first came up, while that
        # socket's listen_succeeded alerts were still queued. The re-bind's tick handled them after resetting the seed
        # clock, so the known nodes went to the socket being replaced and the new socket's own alerts were skipped
        # (DHT_SEED_ONCE): 20 of 20 changes on the desktop. The test then passed only while libtorrent's table
        # outlived the re-bind. Production's tunnel changes come long after it came up: wait for that first seed.
        until(lambda: engine._dht_seeded > 0, 15, what="the first socket's listen alerts handled")
        port = engine.ses.listen_port()
        (tmp_path / "sysfs" / "lo" / "ifindex").write_text("999999\n")  # a new tunnel: re-bind in place (port 0: new)
        until(lambda: engine.kill.changes == 1 and engine.ses.listen_port() != port, 15, what="the re-bind")
        until(lambda: _nodes(engine) >= 4, 20, what="the re-bound socket's DHT has the known nodes back")


@needs_libtorrent
def test_with_the_switch_off_nothing_is_saved_or_added(tmp_path: Path, loopback_nodes: None) -> None:
    """Guard: CLEARSTREAM_ENGINE_DHT_STATE=0 is the engine before day 30 (and a corrupt file never stops a start)."""
    hub = _hub()
    with _engine(tmp_path, dht_state=False) as engine:
        _bootstrapped(engine, hub)
    assert not (tmp_path / "state" / dhtstate.FILE).exists()
    (tmp_path / "state" / dhtstate.FILE).write_bytes(b"\x00garbage")
    with _engine(tmp_path) as engine:
        assert engine._dht_known == [] and engine.kill.up
