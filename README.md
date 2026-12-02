<div align="center">

<img src="app/static/brand/wordmark.svg" alt="Clearstream" width="440">

### Your movies and shows, streaming from your own server

Netflix-style browsing and one Play button, for a library that lives in your house.

**Browser · iPhone · Android · Android TV · Fire TV · Desktop · LG · Samsung · Roku**

[Quick start](#quick-start) · [How the VPN works](#only-the-torrent-engines-use-the-vpn) · [Speed](#speed-against-jellyfin-and-plex) · [Apps](apps/README.md)

</div>

---

## What it does

| | |
| --- | --- |
| **A real home screen** | Hero picks, Continue watching, New episodes, My List and recommendations for each person. |
| **One Play button** | A file you already have starts at once. Anything else is fetched and starts by itself as soon as its opening has arrived. |
| **Riptide, a deadline engine** | Our own torrent engine (built on libtorrent) asks for the pieces the player needs next, by a deadline, instead of whatever is rarest. |
| **Racing copies** | If the copy you picked starts slowly, a second copy of the same title joins the race. The first one that is ready *and* keeps up with the film's bitrate wins; the other is kept as a reserve. |
| **Greedy warm-ups** | Opening a title, or watching an episode, quietly fetches the opening of the copy Play would pick (or of the next episode), so Play starts sooner. |
| **Download ahead** | The player keeps fetching the film onto your device while you watch, so a busy server or a wobbly connection doesn't interrupt the story. |
| **A proper player** | Direct play or HLS (CPU or NVIDIA GPU), scrub thumbnails, audio and subtitle menus, resume, Picture in Picture and AirPlay. |
| **Subtitles that fit** | Embedded and sidecar subtitles, plus optional downloaded ones matched to the exact file. |
| **Next episode at the credits** | The end card appears when the closing credits begin, then counts down to the next episode. |
| **Follow a show** | New episodes arrive by themselves in the quality you pick. |
| **Accounts for everyone** | Separate lists, resume points and recommendations. TVs sign in with a short code approved on a phone. |

## Watch it anywhere

| Screen | Source |
| --- | --- |
| Any browser | Served by the app itself |
| iPhone | Expo shell in [mobile/](mobile/README.md), or add the site to your Home Screen |
| Android, Android TV, Fire TV | Native Media3 app in [apps/android](apps/android) |
| Windows, macOS, Linux | Electron app in [apps/desktop](apps/desktop) |
| LG and Samsung TVs | The TV interface at `/tv/`, packaged in [apps/tv-web](apps/tv-web/README.md) |
| Roku | Channel source in [apps/roku](apps/roku) |

This is a source release. You build the server image and the apps yourself; no signed installers are published.

## Only the torrent engines use the VPN

Clearstream has two torrent engines: **Riptide**, our own deadline engine, and **qBittorrent** for ordinary
downloads. Both run inside the network namespace of a [Gluetun](https://github.com/qdm12/gluetun) container, so
their only way out is the WireGuard tunnel. The app, FFmpeg and your screens stay on your normal network.

```mermaid
flowchart LR
  screens[Browser · phone · desktop · TV] -->|HTTPS| proxy[Your reverse proxy]
  proxy --> app[Clearstream app + FFmpeg]
  app --> library[(Your library)]
  app -->|Unix socket| riptide
  app -->|Web API| qbit
  subgraph vpn["Gluetun network namespace: torrent traffic only"]
    riptide[Riptide deadline engine]
    qbit[qBittorrent]
    tun["tun0 (WireGuard) + Gluetun firewall"]
    riptide --> tun
    qbit --> tun
  end
  riptide -->|writes| library
  qbit -->|writes| library
  tun --> peers[Torrent peers and trackers]
```

Three separate safeguards keep torrent traffic in the tunnel:

1. **No network of their own.** Both engines use `network_mode: service:gluetun`. Gluetun's firewall drops
   anything that isn't going through the tunnel.
2. **Bound to the tunnel.** Riptide binds libtorrent to `tun0` only. qBittorrent waits for `tun0` before it starts.
3. **Pause when the tunnel drops.** Riptide watches `tun0`. If it disappears, the engine pauses every torrent and
   refuses new ones; when a new tunnel comes up, it re-binds and resumes ([opening_engine/vpn.py](opening_engine/vpn.py)).

The setup, files and checks are in [docs/VPN-TUNNEL.md](docs/VPN-TUNNEL.md).

## Speed against Jellyfin and Plex

We timed the press of Play to the first frame on screen, in the same Chrome browser on the same machine, with
the same generated 60-second 360p H.264 file and the same CPU and memory limits for each server. Each server had
one warm-up and then three timed trials.

| Median of 3 trials (range), ms | Clearstream | Jellyfin | Plex |
| --- | ---: | ---: | ---: |
| Play → first frame | **38.3** (32.9–62.2) | 395.0 (334.5–429.3) | 140.9 (130.5–153.5) |
| Seek to 0:45 → playing again | 112.9 (95.0–114.6) | 115.6 (111.8–115.8) | 124.3 (103.0–130.7) |

Clearstream started first in every round. Seek times overlap, so there is no seek winner. This is a small,
warm, local test of direct play: it says nothing about cold starts, remote viewing, 4K or transcoding. It was
measured on an earlier public build (30 November 2026). The method, every trial and the unfavourable
observations are in [docs/benchmarks](docs/benchmarks/README-snippet.md).

## Quick start

You need Linux with Docker Engine and Compose v2, and a WireGuard configuration from a VPN provider of your choice
for the torrent side. The stack waits for the tunnel before the engines start.

```sh
cp .env.example .env                 # set your paths, user/group IDs and time zone
mkdir -p volumes/config volumes/data volumes/downloads volumes/cache volumes/vpn
cp deploy/vpn/* volumes/vpn/         # then add your WireGuard key and address (docs/VPN-TUNNEL.md)
docker compose -f docker-compose.yml -f compose.engine.yml up -d --build
cat volumes/config/clearstream/bootstrap-token
```

Open `http://localhost:8000`, enter the one-time token and create the administrator account. The web UI binds to
`127.0.0.1` by default: put your own HTTPS reverse proxy or tunnel in front of it to reach it from other devices.
Every setting is described in [.env.example](.env.example).

## Learn more

- [How the deadline engine works](docs/OPENING-ENGINE.md) and [how the app talks to both engines](docs/TORRENT-ENGINES.md)
- [Get & play: from search to first frame](docs/GET-AND-PLAY.md), including racing and greedy warm-ups, and
  [the on-device playback cache](docs/GREEDY-CACHE.md)
- [VPN tunnel setup](docs/VPN-TUNNEL.md)
- [GPU encoding](docs/GPU-ENCODING.md), [scrub thumbnails](docs/TRICKPLAY.md), [TV sign-in](docs/DEVICE-SIGNIN.md),
  [following shows](docs/FOLLOW-SHOWS.md) and [episodes](docs/EPISODES.md)

The longer documents are engineering notes written while each feature was built, so they keep their test logs and
dated decisions.

## Develop

```sh
python3.12 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements.lock
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q -n auto tests
cd apps/tv-web && npm ci --ignore-scripts && node --test tests/*.test.js
```

See [CONTRIBUTING.md](CONTRIBUTING.md). Report security problems privately as described in [SECURITY.md](SECURITY.md).

## License

Clearstream's own source is [MIT](LICENSE). Bundled fonts, hls.js and other third-party parts keep their own
licenses: see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Play and download only media you have the right to use.
