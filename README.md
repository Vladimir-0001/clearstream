<h1 align="center">
  <picture>
    <source media="(max-width: 540px)" srcset="docs/images/static-square.jpg">
    <img src="docs/images/static.jpg" width="100%" alt="Static — Movie night, hosted at home. Open source media server.">
  </picture>
</h1>

<div align="center">

**Static turns your films and shows into a shared streaming library.**<br>
Host it on a computer or NAS. Start on your phone and finish on the TV.

**[Quick start](#quick-start)** · [Devices](#devices) · [Guides](#guides) · [Help](#get-help)

</div>

<a name="-quick-start"></a>

## Quick start

On a Linux computer that stays on, run this in a terminal:

```sh
sh -c "$(curl -fsSL https://raw.githubusercontent.com/Vladimir-0001/clearstream/main/install.sh)"
```

It says what it will do and asks before it changes anything. It installs Docker if that’s missing, lets you
[choose a drive for your films](docs/SETUP.md#keep-films-on-another-drive), and ends with a link where you create your
account. The link works once and for one hour. [What the script does](install.sh) ·
[Install it by hand](docs/SETUP.md#install-it-by-hand) · [For AI agents](AI-AGENTS.md)

**On a Mac, on Windows or on a NAS**, some of this differs. See
[what works today](docs/SETUP.md#mac-windows-and-nas).

**Play your first film.** Until you have films of your own, Home has a row of [free films](docs/FREE-FILMS.md). Choose one,
then press **Play** on its card. Static fetches the whole film first, so a slow connection takes longer.

**Add your own.** Films already on the drive you chose show up in the library by themselves. You can also
[copy films in or connect a folder](docs/SETUP.md#play-a-film-you-already-have).

**Let Static fetch a title (optional).** Static can also download films and shows over BitTorrent, through a VPN you
add. It downloads nothing until you [set that up](docs/SETUP.md#downloads-optional-needs-a-vpn). A new server has one
source, the Internet Archive’s public-domain films, and you connect any others yourself. Only download what you have the
right to.

<details>
<summary>Running on a rented server?</summary>

The default server listens on `127.0.0.1:8000`. For remote access, use an SSH tunnel or put an HTTPS reverse proxy
in front of that loopback address. See the [setup guide](docs/SETUP.md) and [remote access options](docs/CONNECTORS.md).

On a separate VPS, start with empty volumes and new credentials. Never copy home sessions, cookies, databases or
configuration. Keep credentials, set-up links and tokens out of Git, screenshots and issues. For optional downloads,
register a fresh VPN device with its own key.

</details>

<a name="-what-you-get"></a>

## A list for everyone

<p align="center">
  <img src="docs/images/library.webp" width="80%" alt="Static desktop demo showing The Last Ferry and a shelf of five films and shows with watch progress.">
  <img src="docs/images/phone.webp" width="17%" alt="Static phone demo showing Night Signal above a two-column library.">
</p>

*Fictional titles in the Static web demo.* [Desktop](docs/images/library.webp) · [Phone](docs/images/phone.webp)

Two people can watch the same series at their own pace. Each account has its own **My List**, progress and
recommendations. Resume on another screen with your audio and subtitle choices, or start the episode over.

## Devices

Open the server in a [web browser](docs/SETUP.md#3-open-it) or use a [device app](apps/README.md).
Some apps require a local build or sideload.

- **Phone and tablet** · [iPhone, on the App Store](https://apps.apple.com/app/id6852568434) · [iPhone and iPad, your own build](mobile/README.md#build-it-yourself) · [Android](apps/android/README.md#install-on-a-real-device-free)
- **Computer** · [macOS, Windows and Linux](apps/desktop/README.md#install)
- **TV** · [Android TV and Fire TV](apps/android/README.md#install-on-a-real-device-free) · [LG](apps/tv-web/README.md#install-on-an-lg-tv-webos) · [Samsung](apps/tv-web/README.md#install-on-a-samsung-tv-tizen) · [Roku](apps/roku/README.md#build-test-sideload) · [Sign in with a code](docs/DEVICE-SIGNIN.md)

<a name="-docs"></a>

## Guides

- **Start** · [Installation](docs/SETUP.md) · [The first-run guide](docs/FIRSTRUN.md) · [Free films](docs/FREE-FILMS.md)
- **Run your server** · [Updates](docs/SETUP.md#updating) · [Watch away from home](docs/CONNECTORS.md) · [Privacy](docs/PRIVACY.md)
- **Playback** · [Graphics cards](docs/PLAYBACK.md#graphics-cards) · [Seek previews](docs/PLAYBACK.md#seek-previews) · [Next episode](docs/PLAYBACK.md#next-episode) · [Player statistics](docs/PLAYBACK.md#player-statistics) · [Comparison with Jellyfin and Plex](docs/benchmarks/table.md)

<a name="-faq"></a>

<details>
<summary>Do I need a subscription, GPU or VPN?</summary>

Static accounts live on your server. You can play your own files without a subscription, GPU or VPN.
The CPU handles conversion when a supported GPU isn’t available. Only the torrent engines use the VPN.
Until you [set up optional downloads](docs/SETUP.md#downloads-optional-needs-a-vpn), the VPN helper may
show `Restarting`. Your local library still works.

</details>

<a name="-clearstream-jellyfin-and-plex"></a>
<a name="-static-jellyfin-and-plex"></a>

<details>
<summary>How was playback speed measured?</summary>

In a warm local test on 30 November 2026, median time to first frame was 38 ms for Static, 395 ms for Jellyfin
and 141 ms for Plex. Each played the same 60-second 640 × 360 H.264 clip three times in one browser on the same host.
Other files, devices and networks can give very different results. [See every trial](docs/benchmarks/table.md).

</details>

<a name="-found-a-problem-tell-us"></a>

## Get help

[Report a bug](https://github.com/Vladimir-0001/clearstream/issues/new?template=bug.yml) ·
[Slow playback](https://github.com/Vladimir-0001/clearstream/issues/new?template=slow.yml) ·
[Device problem](https://github.com/Vladimir-0001/clearstream/issues/new?template=device.yml) ·
[Ask a question](https://github.com/Vladimir-0001/clearstream/issues/new?template=question.yml) ·
[Browse Q&A](https://github.com/Vladimir-0001/clearstream/discussions/categories/q-a)

Administrators can open **Settings → About → Report a problem** to prepare a report. Review the diagnostics
before posting. **[Report security issues privately](SECURITY.md)** and keep personal data out of public reports.

<a name="-contributing-and-governance"></a>

---

Static’s [repository](https://github.com/Vladimir-0001/clearstream), folders and commands still use `clearstream`.

[Contributing](CONTRIBUTING.md) · [Governance](GOVERNANCE.md) · [MIT license](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md) · [Releases](https://github.com/Vladimir-0001/clearstream/releases) · [Build checks](https://github.com/Vladimir-0001/clearstream/actions/workflows/ci.yml)
