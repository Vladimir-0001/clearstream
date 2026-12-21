<div align="center">

# Static

A self-hosted media server for your own films and shows. Start on your phone and pick up on your TV.

[![Checks](https://github.com/Vladimir-0001/clearstream/actions/workflows/ci.yml/badge.svg)](https://github.com/Vladimir-0001/clearstream/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-38bdf8.svg)](LICENSE)
[![Latest release](https://img.shields.io/github/v/release/Vladimir-0001/clearstream?color=5eead4)](https://github.com/Vladimir-0001/clearstream/releases)

**[Quick start](#-quick-start)** · **[Features](#-what-you-get)** · **[Compared with Jellyfin and Plex](#-static-jellyfin-and-plex)** · **[FAQ](#-faq)** · **[Found a problem? Tell us](#-found-a-problem-tell-us)**

</div>

---

Static runs on your computer or NAS. Watch in a browser or use a phone, TV or desktop app. Each viewer can
resume at the same second with their own audio and subtitle choices. No cloud account, tracking or subscription.

Static was formerly called Clearstream. The [GitHub repository](https://github.com/Vladimir-0001/clearstream),
folder names and setup commands still use `clearstream`.

## 🚀 Quick start

> **What you need**
> - A computer or NAS that runs **Docker with Compose v2** (`docker compose version` prints a version)
> - A folder of films or shows (optional: a new install has a few public-domain films to try it with)
> - Optional: an NVIDIA GPU for faster conversion; it falls back to the CPU without one

```bash
git clone https://github.com/Vladimir-0001/clearstream.git && cd clearstream
docker compose up -d --build
# Wait until docker compose ps shows the app as healthy before reading the token.
cat volumes/config/clearstream/bootstrap-token   # open http://localhost:8000 and paste this to create your account
```

The first start creates the folders for you. You can leave `.env` alone. Follow the in-app guide to add your
films, or see the [setup guide](docs/SETUP.md) for access from another computer.

`docker compose ps` shows one optional helper container as `Restarting` until you configure it
for [optional downloads](docs/SETUP.md#6-downloads-optional-needs-a-vpn). Your own library still plays.

**Running on a separate VPS?** Start with empty volumes and create a new administrator account. Never copy home
sessions, cookies, databases or configuration. Keep the app on loopback (`127.0.0.1:8000`) behind an HTTPS reverse
proxy. Keep credentials and the bootstrap token private and out of Git, screenshots and issue reports. If you
enable downloads, register a fresh VPN device with its own key for the VPS.

## ✨ What you get

| | |
| --- | --- |
| ⚡ **Fast starts** | Files in your library start playing almost at once, long films included: keyframe indexes are worked out ahead of time. |
| 🔁 **Pick up on any screen** | Stop on one screen, carry on from the same second on another, with the same audio and subtitle choices. |
| 🏠 **A calm home screen** | Continue watching, new episodes and per-person suggestions, with real artwork and episode details. |
| 🎞️ **A proper player** | Scrub thumbnails, audio and subtitle menus, resume or *Start over*, keyboard shortcuts, Picture in Picture and AirPlay. |
| ⏭️ **Next episode at the credits** | The end card appears when the closing credits begin, then counts down to the next episode. |
| 👨‍👩‍👧 **Everyone gets their own** | Separate accounts, My List, resume points and suggestions, with kid-safe options. |
| 📺 **TVs without typing** | Sign a TV in with a short code approved on your phone. |
| 🩺 **Looks after itself** | Every file is checked end to end, damaged copies are flagged, and problems are explained in one plain sentence. |

**Where it plays:** any modern browser, iPhone, Android, Android TV and Fire TV, LG and Samsung TVs, Roku, and desktop
apps for Windows, macOS and Linux ([apps/README.md](apps/README.md)).

<a name="-clearstream-jellyfin-and-plex"></a>

## 🏁 Static, Jellyfin and Plex

Static focuses on quick playback and resuming across screens. Here is how all three performed in a small local test.

| | Static | Jellyfin | Plex |
| --- | ---: | ---: | ---: |
| Play → first frame, same file and browser (median of 3, ms) | **38** | 395 | 141 |
| Seek → next frame (median of 3, ms) | 113 | 116 | 124 |

That is a small warm local pilot (one 60-second 640×360 H.264 file, same host and browser, 2026-11-30), not a general
speed claim: [the method, the per-trial table and its limits](docs/benchmarks/table.md). If you measure something
different on your own hardware, [tell us](#-found-a-problem-tell-us), good or bad.

## ❓ FAQ

**Is it a replacement for Jellyfin or Plex?** For some households. If you want plugins, music, live TV or a huge
device catalogue, those are better choices. If you want a small, quiet server that plays your own films fast on every
screen, you can try Static alongside the one you already run.

**Do I need an account somewhere?** No. Accounts live on your server. Nothing is sent to us; there is no telemetry.

**What does it need to run?** Docker with Compose v2. An NVIDIA GPU is used when present for faster conversion
([docs/GPU-ENCODING.md](docs/GPU-ENCODING.md)).

**Can I reach it away from home?** Yes, through your own Cloudflare Tunnel or Tailscale, set up in Settings →
Connectors ([docs/CONNECTORS.md](docs/CONNECTORS.md)).

**Where do films come from?** From your own folders. See [optional downloads](docs/SETUP.md#6-downloads-optional-needs-a-vpn) for VPN setup.

**How do I update?** Pull the latest release and run the same `docker compose up -d --build`
([docs/SETUP.md](docs/SETUP.md)). The public repository follows tested releases only.

## 🐞 Found a problem? Tell us

**We want to hear about it.** Your reports help us find problems on devices we don’t own. Slow starts count as bugs.

1. In Static, an admin can press **Settings → About → Report a problem**. It opens a new issue with the version,
   platform, browser and the kinds of recent errors already filled in (never titles, names or addresses), and copies
   the same text. You read it before anything is sent.
2. Or pick a form:
   - 🐛 [Something is broken](https://github.com/Vladimir-0001/clearstream/issues/new?template=bug.yml)
   - 🐢 [It was slow](https://github.com/Vladimir-0001/clearstream/issues/new?template=slow.yml)
   - 📺 [A TV or device problem](https://github.com/Vladimir-0001/clearstream/issues/new?template=device.yml)
   - ❔ [A question](https://github.com/Vladimir-0001/clearstream/issues/new?template=question.yml), or ask in
     [Discussions → Q&A](https://github.com/Vladimir-0001/clearstream/discussions/categories/q-a)
3. A security problem? Report it privately: [SECURITY.md](SECURITY.md).

## 📚 Docs

| Topic | Read |
| --- | --- |
| 🏁 Speed against Jellyfin and Plex: a small local pilot | [docs/benchmarks/table.md](docs/benchmarks/table.md) |
| 🚀 Set it up, step by step | [docs/SETUP.md](docs/SETUP.md) |
| 🌐 Reach it from outside (Cloudflare Tunnel, Tailscale) | [docs/CONNECTORS.md](docs/CONNECTORS.md) |
| 🧩 The apps for each platform | [apps/README.md](apps/README.md) |
| ⚡ GPU encoding, with CPU fallback | [docs/GPU-ENCODING.md](docs/GPU-ENCODING.md) |
| 🎞️ Scrub thumbnails | [docs/TRICKPLAY.md](docs/TRICKPLAY.md) |
| ⏭️ Next episode when the credits start | [docs/CREDITS.md](docs/CREDITS.md) |
| 📺 Link a TV with a code | [docs/DEVICE-SIGNIN.md](docs/DEVICE-SIGNIN.md) |
| 🩺 Library health | [docs/LIBRARY-HEALTH.md](docs/LIBRARY-HEALTH.md) |
| 🤖 What it looks after by itself | [docs/HEADLESS.md](docs/HEADLESS.md) |
| 📊 Playback stats in the player | [docs/PLAYBACK-STATS.md](docs/PLAYBACK-STATS.md) |
| 🚀 Load time and responsiveness measurements | [docs/PERFORMANCE.md](docs/PERFORMANCE.md) |
| 🔎 Optional downloads | [VPN setup](docs/SETUP.md#6-downloads-optional-needs-a-vpn) |

## 🤝 Contributing and governance

Bug reports help most. Code is welcome too, within a deliberately narrow scope: [GOVERNANCE.md](GOVERNANCE.md) says
what's in and out (an out-of-scope idea gets a polite no and "fork it and maintain your own"), and
[CONTRIBUTING.md](CONTRIBUTING.md) says how to send a change. MIT licensed ([LICENSE](LICENSE)).
