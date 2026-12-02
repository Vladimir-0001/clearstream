"""A tiny swarm on loopback for the real opening engine (docs/OPENING-ENGINE.md "Testing the engine"): an HTTP tracker,
a throttled libtorrent seeder, and ``opening_engine.Engine`` itself behind its Unix-socket API, all in this process.
A few MiB, seconds, nothing beyond 127.0.0.1. libtorrent comes from the hash-pinned wheel CI installs
(``scripts/ci/engine-libtorrent.sh``); without it, ``needs_libtorrent`` skips.

Not a test file: tests/test_opening_engine_lt.py and tests/test_engine_contract.py use it.
"""

# ruff: noqa: S104 - binds 127.0.0.1 only

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import os
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

HAVE_LIBTORRENT = importlib.util.find_spec("libtorrent") is not None
if os.environ.get("CLEARSTREAM_LIBTORRENT") == "required" and not HAVE_LIBTORRENT:
    # CI installed it for this run (scripts/ci/run.sh): a missing one is a broken install, never a silent skip
    raise RuntimeError("CLEARSTREAM_LIBTORRENT=required, and libtorrent can't be imported")
needs_libtorrent = pytest.mark.skipif(not HAVE_LIBTORRENT, reason="libtorrent isn't installed (CI installs the "
                                      "hash-pinned wheel: scripts/ci/engine-libtorrent.sh)")
KiB, MiB = 1024, 1024 * 1024
TOKEN = "loopback-engine-token-" + "x" * 16  # test-only value, 32+ characters as the engine requires


def until(check: Callable[[], Any], timeout: float = 30.0, every: float = 0.1, what: str = "") -> Any:
    """Wait for ``check()`` to be truthy and return it; fail the test after ``timeout`` s (CI is a busy arm64 board)."""
    end = time.monotonic() + timeout
    while True:
        got = check()
        if got:
            return got
        if time.monotonic() > end:
            raise AssertionError(f"not within {timeout:g} s: {what or check}")
        time.sleep(every)


# --- the tracker (BEP 3, compact peers) ---


def bencode(value: object) -> bytes:
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    if isinstance(value, str):
        return bencode(value.encode())
    if isinstance(value, list):
        return b"l" + b"".join(bencode(v) for v in value) + b"e"
    if isinstance(value, dict):
        return b"d" + b"".join(bencode(k) + bencode(value[k]) for k in sorted(value)) + b"e"
    raise TypeError(type(value))


class Tracker:
    def __init__(self) -> None:
        self.peers: dict[bytes, dict[tuple[str, int], float]] = {}
        self.announces: list[tuple[bytes, int]] = []  # every announce's info hash and port, in order
        lock = threading.Lock()
        tracker = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def do_GET(self) -> None:
                q = parse_qs(urlsplit(self.path).query, keep_blank_values=True, encoding="latin-1")
                ih = q.get("info_hash", [""])[0].encode("latin-1")
                port = int(q.get("port", ["0"])[0] or 0)
                with lock:
                    tracker.announces.append((ih, port))
                    swarm = tracker.peers.setdefault(ih, {})
                    if q.get("event", [""])[0] == "stopped":
                        swarm.pop(("127.0.0.1", port), None)
                    elif port:
                        swarm[("127.0.0.1", port)] = time.monotonic()
                    others = [k for k in swarm if k != ("127.0.0.1", port)]
                compact = b"".join(bytes([127, 0, 0, 1]) + p.to_bytes(2, "big") for _h, p in others)
                body = bencode({"interval": 2, "min interval": 1, "peers": compact})
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}/announce"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def heard(self, key: str, run: Running) -> bool:
        """Whether the engine of ``run`` (by its listen port) announced ``key`` here."""
        return (bytes.fromhex(key), run.engine.ses.listen_port()) in self.announces

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


# --- content and the seeder ---


@dataclass
class Made:
    """A torrent made from files under ``root``: its bytes, info hash and the files' paths."""

    torrent: bytes
    key: str
    name: str
    files: list[Path]
    piece_length: int
    num_pieces: int

    def magnet(self, trackers: list[str] | None = None) -> str:
        return f"magnet:?xt=urn:btih:{self.key}&dn={self.name}" + "".join(f"&tr={t}" for t in trackers or [])


def make(root: Path, name: str, sizes: list[int], *, piece: int = 64 * KiB, trackers: list[str] | None = None,
         private: bool = False, seed: int = 1) -> Made:
    """Files of random (seeded) bytes under ``root/name`` (one file: ``root/name`` itself), and their v1 torrent."""
    import libtorrent as lt

    rnd = hashlib.sha256(f"{name}/{seed}".encode()).digest()
    paths = [root / name] if len(sizes) == 1 else [root / name / f"part{i:02d}.mkv" for i in range(len(sizes))]
    for path, size in zip(paths, sizes, strict=True):
        path.parent.mkdir(parents=True, exist_ok=True)
        block = (rnd * (MiB // len(rnd) + 1))[:MiB]
        with path.open("wb") as f:
            left = size
            while left > 0:
                f.write(block[: min(left, MiB)])
                left -= MiB
        rnd = hashlib.sha256(rnd).digest()
    fs = lt.file_storage()
    for path, size in zip(paths, sizes, strict=True):  # in this order (lt.add_files takes the directory's)
        fs.add_file(str(path.relative_to(root)), size)
    ct = lt.create_torrent(fs, piece, flags=lt.create_torrent.v1_only)
    for tier, url in enumerate(trackers or []):
        ct.add_tracker(url, tier)
    ct.set_priv(private)
    lt.set_piece_hashes(ct, str(root))
    data = lt.bencode(ct.generate())
    ti = lt.torrent_info(lt.bdecode(data))
    return Made(data, str(ti.info_hashes().v1), name, paths, ti.piece_length(), ti.num_pieces())


class Seeder:
    """One libtorrent session seeding ``made`` from ``root`` at ``rate`` bytes/s (per torrent: local peers ignore the
    session-wide limit), announcing every second or two to its torrents' own trackers and to ``announce``."""

    def __init__(self, root: Path, *made: Made, rate: int = 4 * MiB, announce: list[str] | None = None) -> None:
        import libtorrent as lt

        self.ses = lt.session({"listen_interfaces": "127.0.0.1:0", "enable_dht": False, "enable_lsd": False,
                               "enable_upnp": False, "enable_natpmp": False, "user_agent": "loopback-seeder",
                               "unchoke_slots_limit": -1, "min_announce_interval": 1, "alert_mask": 0,
                               "allow_multiple_connections_per_ip": True})
        self.handles = []
        for m in made:
            atp = lt.add_torrent_params()
            atp.ti = lt.torrent_info(lt.bdecode(m.torrent))
            atp.save_path = str(root)
            atp.flags |= lt.torrent_flags.seed_mode
            atp.flags &= ~lt.torrent_flags.auto_managed
            atp.flags &= ~lt.torrent_flags.paused
            h = self.ses.add_torrent(atp)
            h.set_upload_limit(rate)
            for url in announce or []:
                h.add_tracker({"url": url, "tier": 9})
            self.handles.append(h)

    @property
    def port(self) -> int:
        return int(self.ses.listen_port())

    def close(self) -> None:
        for h in self.handles:
            self.ses.remove_torrent(h)
        self.handles.clear()


# --- the engine behind its API ---


class Running:
    """``opening_engine.Engine`` on ``lo`` with its Unix-socket API in ``state``'s parent. ``sysfs`` is a copy of
    lo's ``ifindex`` the test can remove: the kill switch then sees the "tunnel" gone (no capability needed)."""

    def __init__(self, base: Path, tracker: Tracker | None, *, qbit: Any = None, state: Path | None = None) -> None:
        from opening_engine import api
        from opening_engine.engine import Config, Engine

        self.base = base
        self.downloads = base / "downloads"
        self.downloads.mkdir(parents=True, exist_ok=True)
        self.state = state or base / "state"
        self.sysfs = base / "sysfs"
        (self.sysfs / "lo").mkdir(parents=True, exist_ok=True)
        self.link_up()
        self.socket = str(base / f"api-{secrets.token_hex(3)}.sock")
        cfg = Config(downloads=str(self.downloads), state=self.state, torrent_interface="lo", torrent_port=0,
                     dht=False, qbit=qbit, sysfs=self.sysfs, trackers=[tracker.url] if tracker else [])
        self.engine = Engine(cfg)
        self.server = api.UnixServer(self.socket, self.engine, TOKEN)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        until(lambda: self.engine.kill.up, 15, what="the kill switch sees lo up")

    def link_up(self) -> None:
        (self.sysfs / "lo" / "ifindex").write_text(Path("/sys/class/net/lo/ifindex").read_text())

    def link_down(self) -> None:
        (self.sysfs / "lo" / "ifindex").unlink(missing_ok=True)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.engine.close()
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.socket)


@contextlib.contextmanager
def swarm(tmp: Path, sizes: list[int], *, rate: int = 4 * MiB, name: str = "Loopback.Film.2026.mkv",
          piece: int = 64 * KiB, qbit: Any = None) -> Iterator[tuple[Running, Made, Seeder, Tracker]]:
    """A seeded torrent, its tracker and a running engine; everything closed afterwards."""
    tracker = Tracker()
    seeds = tmp / "seeds"
    made = make(seeds, name, sizes, piece=piece)
    seeder = Seeder(seeds, made, rate=rate, announce=[tracker.url])
    run = Running(tmp / "engine", tracker, qbit=qbit)
    try:
        yield run, made, seeder, tracker
    finally:
        run.close()
        seeder.close()
        tracker.close()
