# Clearstream platform apps

Native and TV clients for the Clearstream server, one folder per platform. The web app
(`app/static/`) and the iPhone Expo shell (`mobile/`) stay where they are.

Started 2026-11-16 at the owner's request: "use Jellyfin on the various platforms as our
5, and we want at least a 6.5". No paid developer programmes for now (no Apple $99), so
everything must build and be tested with free tools: SDKs, emulators and simulators that
can be downloaded, or free online services.

| Folder | Platforms | Stack | Status |
| --- | --- | --- | --- |
| `android/` | Android phones and tablets, Android TV / Google TV, Fire TV | Kotlin, Media3 ExoPlayer, Compose (+ Compose for TV) | started |
| `desktop/` | Windows, macOS, Linux | Electron around the web app, greedy cache on, native integration | started |
| `tv-web/` | LG webOS, Samsung Tizen (and any TV browser) | 10-foot web UI, D-pad navigation, packaged `.ipk` / `.wgt` | started |
| `roku/` | Roku | BrightScript / SceneGraph | started |
| — | iPhone, iPad, Apple TV (native) | SwiftUI + AVPlayer | blocked: needs a Mac (Xcode) to build; no Mac is linked. The iPhone uses the web app / Expo shell meanwhile |

## Scorecard

Each app is scored against the Jellyfin client on the same platform. Jellyfin = **5** on
every line. **Target: 6.5 or better overall, and nothing below 5.** Every app's README
keeps its own filled-in scorecard with evidence (measurements, screenshots, test names).
A score without evidence counts as 5 at most.

| # | Area | What a higher score means |
| --- | --- | --- |
| 1 | Setup and sign-in | Server address remembered; sign in once; on TVs, no long typing with the remote (e.g. sign in on the phone or with a short code), or at least a usable on-screen keyboard |
| 2 | Home and browsing | Fast, Netflix-like rows (continue watching, My List, new, recommendations), artwork, no layout jank; TV: D-pad focus always visible and predictable |
| 3 | Title page | Artwork, overview, seasons/episodes, resume point, versions, library-health warnings |
| 4 | Press-to-picture | Time from Play to first frame on a library file over Tailscale (measure it; Jellyfin is often 2–5 s) |
| 5 | Playback robustness | Server-side conversion where needed; all audio tracks, subtitles (text at least), no stalls over a weak link; recovers after network drops and server restarts |
| 6 | Greedy cache | Collects as much of the film as it can, as fast as it can, onto device storage, so CPU spikes or Tailscale dips do not stall playback and seeks in the stored part are instant. This is Clearstream's differentiator; Jellyfin has none (5 = none) |
| 7 | Seeking and controls | Fast seek, ±10 s, scrubbing with position preview, remote/keyboard/media keys |
| 8 | Continuity | Progress saved to the server, resume on any device, next episode / autoplay, Continue Watching in sync with the web |
| 9 | Platform integration | Phone: PiP, background audio, lock-screen / Now Playing, casting. TV: launcher row / recommendations. Desktop: media keys, fullscreen, tray, startup |
| 10 | Polish | Brand (`docs/BRAND.md`), transitions, empty and error states in plain words, no zoom/scroll artefacts, accessible sizes |

## Rules for every app

- Talk to the existing server API. Read `app/routers/*.py` and how `app/static/app.js`
  uses it. Auth is a session cookie from `POST /api/auth/login`, plus the
  `X-CSRF-Token` header (from the login response) on state-changing requests. HLS
  playlist and fragment URLs carry their own playback token.
- **Playback must use the server's VOD HLS session** (`/api/media/{id}/hls?native_vod=true`
  and friends; see `docs/STREAMING.md`, `docs/IOS-PLAYBACK.md`, `docs/GREEDY-CACHE.md`).
  Fetch fragments **in order, one stream at a time**: the server treats a request far
  from its newest fragment as a seek and restarts its encoder.
- No server changes in an app PR. If an app truly needs one, describe it in the app's
  README under "Server requests" and the lead will schedule it.
- Builds and emulators run on the same machine as the production server. Run them with
  `nice -n 19 ionice -c3`, one emulator at a time per app, and shut emulators down when
  idle. The disk has about 20 GB free. Keep each app's SDK/emulator/cache downloads within
  its budget in the agent brief, and never commit build output, SDKs or caches.
- Keep the test server and accounts local: start a local Clearstream (see `tests/e2e/`)
  on a port from `appdir port <name>`. Do not use the owner's production account.
