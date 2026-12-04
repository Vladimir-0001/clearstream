"""Start the opening engine: ``python -m opening_engine`` (docs/OPENING-ENGINE.md "Running it").

Configuration (environment):
- CLEARSTREAM_ENGINE_TOKEN_FILE: the API token, 32+ characters in a 0600 file (required).
- CLEARSTREAM_ENGINE_API_SOCKET (/run/engine/api.sock): the API's Unix socket, in a folder only the app and the engine
  mount. For tests and the Jetson prototype only, CLEARSTREAM_ENGINE_API_BIND / _API_PORT (8090) serve TCP instead;
  that never binds the tunnel's address.
- CLEARSTREAM_ENGINE_TORRENT_INTERFACE (tun0) / CLEARSTREAM_ENGINE_TORRENT_PORT (6882): libtorrent's only interface.
  qBittorrent has 6881, and Bitmagnet's DHT 3334/udp, in the same namespace. With a forwarded port (AirVPN) the
  listen port is that port; CLEARSTREAM_ENGINE_ANNOUNCE_PORT (0) is told to trackers and the DHT instead, only when
  the VPN forwards a different public port to it.
- CLEARSTREAM_ENGINE_TRACKERS_FILE (the image's opening_engine/trackers.txt): the curated trackers (trackers.py).
- CLEARSTREAM_ENGINE_DHT (1), CLEARSTREAM_ENGINE_GREEDY (0: the greedy layer's settings), CLEARSTREAM_ENGINE_STATE
  (/state), CLEARSTREAM_DOWNLOADS_DIR (/downloads).
- CLEARSTREAM_ENGINE_DHT_STATE (1): the DHT's known nodes kept in the state folder's dht.json and added back after a
  restart or a tunnel change (dhtstate.py); 0 starts the DHT from the routers only, as before day 30.
- CLEARSTREAM_ENGINE_QBIT_URL (http://127.0.0.1:8080), CLEARSTREAM_ENGINE_QBIT_USER and
  CLEARSTREAM_ENGINE_QBIT_PASSWORD_FILE: the hand-over. Without a password file there is no automatic hand-over.
"""

from __future__ import annotations

import logging
import os
import signal
import sys
from pathlib import Path

from opening_engine import api, handover, trackers, vpn
from opening_engine.engine import Config, Engine


def _secret(name: str) -> str:
    path = os.environ.get(name)
    if not path:
        return ""
    return Path(path).read_text().strip()


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(asctime)s %(name)s %(message)s")
    os.umask(0o002)  # files group-writable, as qBittorrent's UMASK 002: qBittorrent may move or delete them later
    token = _secret("CLEARSTREAM_ENGINE_TOKEN_FILE")
    if len(token) < 32:
        sys.exit("opening engine: CLEARSTREAM_ENGINE_TOKEN_FILE must hold a token of 32+ characters")
    env = os.environ.get
    qbit_password = _secret("CLEARSTREAM_ENGINE_QBIT_PASSWORD_FILE")
    qbit = None
    if qbit_password:
        qbit = handover.Qbit(env("CLEARSTREAM_ENGINE_QBIT_URL", "http://127.0.0.1:8080"),
                             env("CLEARSTREAM_ENGINE_QBIT_USER", "admin"), qbit_password)
    cfg = Config(downloads=env("CLEARSTREAM_DOWNLOADS_DIR", "/downloads"),
                 state=Path(env("CLEARSTREAM_ENGINE_STATE", "/state")),
                 torrent_interface=env("CLEARSTREAM_ENGINE_TORRENT_INTERFACE", "tun0"),
                 torrent_port=int(env("CLEARSTREAM_ENGINE_TORRENT_PORT", "6882")),
                 announce_port=int(env("CLEARSTREAM_ENGINE_ANNOUNCE_PORT", "0")),
                 trackers=trackers.load(env("CLEARSTREAM_ENGINE_TRACKERS_FILE")),
                 dht=env("CLEARSTREAM_ENGINE_DHT", "1") == "1", qbit=qbit,
                 dht_state=env("CLEARSTREAM_ENGINE_DHT_STATE", "1") == "1",
                 greedy=env("CLEARSTREAM_ENGINE_GREEDY", "0") == "1")
    log = logging.getLogger("opening_engine")
    bind = env("CLEARSTREAM_ENGINE_API_BIND")
    if bind and bind == vpn.interface_address(cfg.torrent_interface):
        sys.exit("opening engine: refusing to serve the API on the tunnel's address")
    engine = Engine(cfg)
    server: api.Server | api.UnixServer
    if bind:
        server = api.Server((bind, int(env("CLEARSTREAM_ENGINE_API_PORT", "8090"))), engine, token)
        log.info("API on %s:%s (TCP: tests and the prototype only)", bind, server.server_port)
    else:
        path = env("CLEARSTREAM_ENGINE_API_SOCKET", "/run/engine/api.sock")
        server = api.UnixServer(path, engine, token)
        log.info("API on %s", path)
    log.info("torrents on %s:%s%s, %d curated trackers", cfg.torrent_interface, cfg.torrent_port,
             f" (announced as {cfg.announce_port})" if cfg.announce_port else "", len(cfg.trackers))

    def stop(signum: int, frame: object) -> None:
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    try:
        server.serve_forever()
    finally:
        engine.shutdown()  # resume data for every torrent, within compose's stop_grace_period
        server.server_close()


if __name__ == "__main__":
    main()
