# VPN tunnel for the torrent engines

Clearstream sends torrent traffic, and only torrent traffic, through a WireGuard VPN. The app, FFmpeg, metadata
lookups and your screens use your normal connection. This page explains how that is wired and how to set it up.

## The layout

| Container | Network | Talks to |
| --- | --- | --- |
| `app` (Clearstream + FFmpeg) | Your normal Docker network (`backend`) | Your screens, metadata providers, both engines |
| `gluetun` | `backend`, plus the WireGuard tunnel `tun0` | VPN server |
| `qbittorrent` | **Gluetun's namespace** (`network_mode: service:gluetun`) | Peers and trackers, through `tun0` |
| `riptide` (Riptide engine) | **Gluetun's namespace** (`network_mode: service:gluetun`) | Peers and trackers, through `tun0` |

A container with `network_mode: service:gluetun` has no network interface of its own. It sees Gluetun's
interfaces, so its traffic leaves through the tunnel or not at all. The app reaches qBittorrent's Web API at
`qbittorrent:8080`, a network alias of Gluetun (its firewall opens that one input port), and Riptide over a Unix socket in a shared folder,
so no torrent port is ever published on your LAN.

## Three safeguards

1. **Gluetun's firewall.** With `FIREWALL=on`, Gluetun drops any packet in its namespace that isn't going through
   the tunnel. If the tunnel is down, nothing leaves.
2. **Interface binding.** Riptide binds libtorrent's listen and outgoing sockets to `tun0`
   (`CLEARSTREAM_ENGINE_TORRENT_INTERFACE`). The example qBittorrent entrypoint starts qBittorrent only once `tun0`
   exists. In qBittorrent, also set *Tools → Options → Advanced → Network interface* to `tun0`.
3. **Riptide's kill switch.** [opening_engine/vpn.py](../opening_engine/vpn.py) checks `tun0` continuously. While it
   is missing or has no address, every torrent is paused and new adds are refused (`503 vpn_down`). When the
   tunnel is back for two checks in a row, Riptide re-binds to the new interface and resumes. It never restarts
   Gluetun.

## Set it up

All files go in `VPN_CONFIG_DIR` (default `./volumes/vpn`). Copy the examples first:

```sh
mkdir -p volumes/vpn && cp deploy/vpn/* volumes/vpn/
```

| File | What to put in it |
| --- | --- |
| `wireguard_private_key` | The `PrivateKey` value from your provider's WireGuard config. Keep it mode 0600. |
| `wireguard_addresses` | The `Address` value from the same config, for example `10.x.y.z/32`. |
| `resolv.conf` | Use the example: `nameserver 127.0.0.1`, which is Gluetun's own DNS inside the namespace. |
| `post-rules.txt` | Extra iptables rules for Gluetun. The empty example adds none. |
| `qbit-vpn-entrypoint.sh` | The example waits for `tun0`, then runs qBittorrent's normal entrypoint. |

Set `VPN_SERVICE_PROVIDER` in `.env` to your provider's name as Gluetun spells it. With `custom` (the default),
also add your server's public key and endpoint to the `gluetun` service's `environment` in `docker-compose.yml`,
using the variable names from [Gluetun's wiki](https://github.com/qdm12/gluetun-wiki) for your Gluetun version.
Then start the stack with the engine overlay:

```sh
docker compose -f docker-compose.yml -f compose.engine.yml up -d --build
```

## Check it

```sh
# Both engines should report the VPN's exit address, not your home address.
docker compose exec gluetun wget -qO- https://ipinfo.io/ip
docker compose exec qbittorrent wget -qO- https://ipinfo.io/ip
# The app is outside the tunnel: this shows your normal address.
docker compose exec app python -c "import urllib.request; print(urllib.request.urlopen('https://ipinfo.io/ip').read().decode())"
```

Stop Gluetun's tunnel (`docker compose stop gluetun`) and both engines lose their network at once; Riptide logs that
it paused. This repository's tests cover the kill switch's logic with a simulated interface
(`tests/test_opening_engine*.py`); they don't replace checking your own deployment as above.
