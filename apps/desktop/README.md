# Clearstream for Windows, macOS and Linux

Status: working app, started 2026-11-16. The Linux AppImage is built and passes the end-to-end
checks. The Windows portable exe and zip are built on Linux but not run. macOS needs a Mac to
build (see [Build](#build)).

**Day 21 (2026-11-25): made for Windows, version 0.2.0.** Clearstream's own bar is the window's title bar, the exe,
taskbar and installer carry Clearstream's mark, the taskbar thumbnail has play/pause and ±10 s, there is a per-user
installer, and the app offers new versions. Built on Linux without Wine; not yet run on Windows. See
[Day 21: made for Windows](#day-21-made-for-windows).

Rebuilt for the owner on 2026-11-25 (01:06 UTC, from day 19's tree; unit tests 24/24) and sent to laptop by
Taildrop: `Clearstream-0.1.0-portable.exe` (sha256 `f31435fa…e8bce9`) and the zip (`b0da5f96…bdb6`), both in
`~/.cache/clearstream-apps/desktop/dist/` on the server. The build ran in `/dev/shm` at `nice -n 19 ionice -c3`,
because builds that write to the root SSD slow production's database. First run on Windows not yet reported.

The app is Electron showing the server's own web app (`app/static/`), so every feature stays in
step with the web. What it adds, which a browser tab cannot:

- **Greedy cache on by default**, with a large budget. The whole film is downloaded ahead, in
  order, into this computer's storage. Seeks in the stored part are instant, and a busy NAS or a
  Tailscale dip no longer stalls playback ([docs/GREEDY-CACHE.md](../../docs/GREEDY-CACHE.md)).
- **Persistent storage.** Chromium grants `navigator.storage.persist()` to the app, so the
  stored films are not evicted under storage pressure.
- **Media keys and the OS's Now Playing**, through the page's MediaSession. On Linux it shows up
  as an MPRIS player, which the media keys and the GNOME/KDE media applets use.
- **Real fullscreen**: the player's full-screen button fills the screen, not just the window.
  F11 toggles it on Windows and Linux.
- **Display kept awake** while a film plays, released on pause.
- **One instance.** A second launch focuses the running window and hands it any `clearstream://` link.
- **Remembered window** size, position and maximised state. A window left on an unplugged monitor
  comes back to the main one.
- **Remembered server**, chosen on first run. Sign-in lasts as long as the server's session
  (`CLEARSTREAM_SESSION_TTL_HOURS`).
- **Open at Login** (menu), **`clearstream://` links**, and mouse back/forward buttons.
- **Downloads continue in the background.** The window is never throttled, so the greedy feed
  keeps downloading while the app is minimised.

## Use it

1. Install it (below) and open **Clearstream**.
2. Enter the address you use in a browser, for example `https://nas.tail1234.ts.net`. A bare host
   or `host:port` works: the app tries HTTPS first, then HTTP. It checks the address is a
   Clearstream server and says in plain words what is wrong if it is not.
3. Sign in once. The app opens on Home next time.

The menu is hidden on Windows and Linux; press **Alt** to show it. On Windows (no system title bar since day 21)
Alt alone opens it as a menu under the bar; right-click the bar for Windows' own Move/Size/Close menu.

| Menu item | What it does |
| --- | --- |
| File → Change Server… | Pick another server |
| File → Open in Browser | Open the same page in your browser |
| File → Open at Login | Start Clearstream (hidden) when you log in |
| File → Check for Updates… | Ask your server whether a newer Clearstream exists (day 21) |
| View → Back / Forward / Home | Alt+Left, Alt+Right, Alt+Home (macOS: Cmd+[, Cmd+], Shift+Cmd+H) |
| View → Toggle Full Screen | F11 (macOS: Ctrl+Cmd+F) |
| View → Zoom | Ctrl +/−/0, for larger text |

`clearstream://` links: `clearstream://library`, `clearstream://downloads`,
`clearstream://movies?q=alien`. The views are home, movies, series, watchlist, library, downloads,
connections, system and accounts. `clearstream://connect?server=https://nas.example.ts.net` offers
to switch servers, and the app asks first.

If the server cannot be reached at launch, the app says so, names the address, retries every
10 s, and offers **Change server**.

## Install

The builds are **unsigned**: there is no paid Apple or Microsoft developer programme. Each OS
warns once.

### Windows (10 and 11, x64)

- **Installer (built, recommended):** `Clearstream-Setup-0.2.0.exe`. One click, for this Windows user only, no
  admin: it installs into `%LOCALAPPDATA%\Programs\Clearstream`, adds Start menu and desktop shortcuts (they carry
  the app's AppUserModelID, so the taskbar groups it as Clearstream), registers `clearstream://`, opens the app,
  and uninstalls from Settings → Apps. SmartScreen says "Windows protected your PC" (unsigned); choose **More info
  → Run anyway**. Running a newer installer over it updates it in place.
- **Portable (built):** `Clearstream-0.2.0-portable.exe` is one file. Run it from anywhere, for example
  Downloads or Desktop. Same SmartScreen step. Each launch unpacks to a temporary folder first, which takes a few
  seconds.
- **Zip (built):** unzip `Clearstream-0.2.0-win-x64.zip` into a folder you keep, e.g.
  `%LOCALAPPDATA%\Programs\Clearstream`, and pin `Clearstream.exe` to Start or the taskbar. It
  starts faster than the portable exe.
- The portable exe and the zip don't register `clearstream://` links; the installer does.
- On laptop: copy the portable exe over (Taildrop or a shared folder), run it, and enter the
  NAS address. Your settings and stored films live in `%APPDATA%\Clearstream`, so switching
  between the portable exe, the zip and the installer keeps them.

### macOS (11 and later)

There is no macOS build yet: electron-builder's macOS packaging needs a Mac. To build on a Mac,
see [Build](#build). The result is unsigned. On first open, right-click the app → **Open** → **Open**
(macOS 15 and later: System Settings → Privacy & Security → **Open Anyway**). If macOS says the app
"is damaged", run `xattr -dr com.apple.quarantine /Applications/Clearstream.app`.

### Linux (x64)

```sh
chmod +x Clearstream-0.1.0-linux-x86_64.AppImage
./Clearstream-0.1.0-linux-x86_64.AppImage
```

For a launcher entry and `clearstream://` links, integrate the AppImage with
[Gear Lever](https://flathub.org/apps/it.mijorus.gearlever) or AppImageLauncher. If the AppImage
does not start, install FUSE 2 (`sudo apt install libfuse2` on Ubuntu 22.04,
`libfuse2t64` on 24.04), or run it with `--appimage-extract-and-run`.

## Build

Needs Node 20+ and npm. Free tools only. Electron and electron-builder download into
`~/.cache/electron*`, never into the repo.

```sh
cd clearstream-nas/apps/desktop
npm install                       # git-ignored node_modules (~400 MB)
node node_modules/electron/install.js   # if npm skipped Electron's download script
npm start                         # run from source
npm test                          # unit tests

npm run dist:linux                # dist/Clearstream-0.1.0-linux-x86_64.AppImage
npm run dist:win                  # dist/Clearstream-0.2.0-portable.exe and dist/Clearstream-0.2.0-win-x64.zip
npm run dist:win-installer        # dist/Clearstream-Setup-0.2.0.exe (Windows or Linux, no Wine)
npm run dist:mac                  # on a Mac only: dist/Clearstream-0.2.0-mac-<arch>.zip
```

- **Windows on Linux needs no Wine** (day 21), for all three. electron-builder 26 edits the exe's icon and version
  details with `resedit`, a JavaScript library, not with `rcedit` (which needed Wine), so `signAndEditExecutable`
  is on again; `signExecutable: false` skips only code signing, which has no certificate. The installer's one Wine
  step, running a first build of it to write out its uninstaller, is replaced by `build-tools/wine-shim/wine`:
  `npm run dist:win-installer` puts it first on `PATH`, and it runs electron-builder's own `UninstallerReader`,
  which reads the uninstaller straight out of that first build (electron-builder uses the same reader on macOS
  10.15 and later). It refuses any other use. On Windows the same command is plain electron-builder.
- **Icons** are made from the brand's SVGs by `build-tools/make-icons.py` (headless Chrome + Pillow) and committed,
  so a build needs neither.
- **macOS** cannot be built here. electron-builder needs macOS tools (`hdiutil`, `codesign`,
  `iconutil`). On any Mac, the commands above make an unsigned zip (`mac.identity` is `null`). A
  free GitHub Actions `macos-latest` runner could do the same, but this repository lives on the
  private Gitea, so that would need a mirror. Not set up.
- On this machine, which also runs production, builds run as
  `nice -n 19 ionice -c3 npx electron-builder … --config.directories.output=~/.cache/clearstream-apps/desktop/dist`.

## Design decisions

- **Electron around the live web app**, not a copy of it. A copy would fall behind the server.
  The window loads `https://<server>/`; only the first-run and "can't reach" pages ship in the app
  (`src/shell/`).
- **How the page knows it is the app.** `app.js` is not this folder's to change. Its
  `inAppShell()` treats `display-mode: standalone` as the installed app, which turns the greedy
  cache's default ("In the app, not in a browser tab") on. Chromium reports `browser` in Electron,
  so the preload answers that one media query with `matches: true` in the page's own world
  (`contextBridge.executeInMainWorld`). The setting then reads correctly in Settings → Player.
  If that ever fails, the app sets `clearstream.cache.mode` to `on` instead.
- **Cache budget.** On the first visit to a server the app sets `clearstream.cache.budgetGb` to the
  largest Settings option within a third of the free disk: 16 GB from 48 GB free, 32 GB from 96 GB.
  Browsers default to 4 GB. It does this once (`clearstream.desktop.defaults`), so a change made
  later in Settings sticks. Logic and tests: `src/lib/cache-defaults.js`.
- **Security.** Context isolation and the renderer sandbox are on; Node is not exposed to pages.
  Only the configured server's origin gets the bridge, IPC and permissions (fullscreen, persistent
  storage, notifications). Links to other sites open in the default browser, and pages cannot
  navigate the window anywhere else. A `clearstream://connect` link asks before switching servers,
  because a hostile server could otherwise collect a password.
- **User agent.** Chromium's own string plus ` ClearstreamDesktop/0.1.0`, so the server's player
  diagnostics show the app.
- **No tray.** Closing the window quits on Windows and Linux; a film playing in the tray makes
  little sense, and GNOME hides tray icons by default. Optional, not built.
- **Updates are offered, never installed by the app** (day 21; see the Day 21 section for why).
- **Codecs.** The server converts what Chromium cannot play into H.264/AAC HLS, so Chromium's
  limits do not stop playback. Measured inside the app on Linux: H.264, AAC and AV1 play in Media
  Source; HEVC and AC-3 do not. On Linux the server therefore re-encodes HEVC films to H.264 for
  the app. On Windows and macOS, Chromium reports HEVC where the GPU decodes it, and the server then
  copies HEVC (`hevc=true`). Not verified here.

## Testing

Unit tests for the non-UI logic (server addresses, cache defaults, window placement, deep links,
autostart entry, the display lock, the settings file):

```sh
npm test        # node --test test/*.test.js — 45 tests (day 21: title bar, taskbar buttons, updates)
```

The Windows title bar and taskbar buttons, on Linux with the title bar forced on (`e2e/titlebar.cjs`, day 21):

```sh
PORT=$(~/.local/bin/appdir port clearstream-desktop-test) CLEARSTREAM_TEST_STATE=/dev/shm/cs-state e2e/local-server.sh &
DISPLAY=:97 node e2e/titlebar.cjs . http://127.0.0.1:$PORT /dev/shm/titlebar-out
```

End to end, the real app driven by Playwright against a throwaway local server:

```sh
# Xvfb without root: apt-get download xvfb; dpkg -x xvfb_*.deb root
~/.cache/clearstream-apps/desktop/xvfb/root/usr/bin/Xvfb :97 -screen 0 1600x1000x24 -nolisten tcp &
DISPLAY=:97 node e2e/run.cjs /tmp/out              # source tree
CLEARSTREAM_APP_EXECUTABLE=dist/Clearstream-0.1.0-linux-x86_64.AppImage DISPLAY=:97 node e2e/run.cjs /tmp/out
DISPLAY=:97 node e2e/compare-chrome.cjs electron|chrome /tmp/profile   # same click in Google Chrome
```

`e2e/run.cjs` starts `e2e/local-server.sh` itself, because it cuts the server off mid-film. That
script needs a venv with the server's `requirements.txt` (default `~/.cache/clearstream-apps/desktop/venv`).
It makes synthetic media with ffmpeg: a 4-minute 720p H.264 + AC-3 MKV (like the greedy-cache
validation film) and two 2.5-minute episodes named as Larkspur S1E1/E2, so the catalog knows E2
follows E1. It binds 127.0.0.1 on `appdir port clearstream-desktop-test` and uses a throwaway
local admin. Electron 44 crashes under `--ozone-platform=headless` when it opens a window, so the
tests need an X display: Xvfb unpacked from the Ubuntu package, as above, without root.

## Validation (2026-11-16)

Linux, Electron 44.3.0 (Chromium 152), Xvfb, against a local server on 127.0.0.1. The AppImage column
is the packaged `Clearstream-0.1.0-linux-x86_64.AppImage`, driven by `CLEARSTREAM_APP_EXECUTABLE`;
the final build only adds the window icon file to it. The machine also
ran production and other agents' builds: load average 12–40 during the source runs and 46–80
during the AppImage run. All figures come from
`results.json` of the runs named.

| Check | Source tree (run 5) | AppImage | Notes |
| --- | --- | --- | --- |
| End-to-end checks | 24/24 | 24/24 | `e2e/run.cjs` |
| Press-to-picture, first play since server start | 0.81 s (run 4: 3.72 s) | 1.75 s | the server's first look at a file costs up to ~6 s (earlier run: 9.6 s) |
| Press-to-picture, warm server | 0.87, 1.03 s | | `compare-chrome.cjs`; Google Chrome: 1.85, 0.91 s |
| Whole 4-min film stored (40 fragments, 122 MB) | 70 s (run 4: 14.2 s) | 150.8 s (load average 80) | bounded by the server's encoder on a busy CPU. `compare-chrome.cjs`: app 12.5, 13.2 s; Chrome 12.4, 50.8 s |
| Server killed, seek to 3:20 | 0.13 s (run 4: 0.16 s) | 0.68 s | 0 network requests |
| Server killed, seek back to 0:30 | 0.17 s (run 4: 0.16 s) | 0.41 s | kept playing with the server down |
| Reopen the app, play: fragment requests | 0 | 0 | |
| Reopen, press-to-picture | 0.95 s (run 4: 0.36 s) | 0.8 s | resumed at 1:36 after closing at 1:33 |
| Progress saved on close | 90 s saved, closed at 93 s (run 4: 93.98) | 93.97 s, closed at 93 s | right after the server outage the close save can land late: the web keeps a checkpoint on the device and retries it (first AppImage run read 50 s at once) |
| Continue watching lists the film | yes | | |
| Next episode by itself at the end of S1E1 | after 8.3 s, "S1 · E2 · Part Two" | | |
| MPRIS player on the session bus | `org.mpris.MediaPlayer2.chromium.instance…`, title "Synthetic Film", length 240 s | same | PlayPause from the OS paused and resumed the film. The test picks the player by the film's title, never another program's |
| Display kept awake | while playing; released when paused | | `powerSaveBlocker` |
| Full-screen button | window becomes fullscreen; Esc restores | | |
| Window bounds after reopen | 1180×720 at (60, 40), as left | | |
| Second launch with `clearstream://downloads` | exits in 0.4 s; running window shows Downloads | | |
| Storage | quota 11.4–12.9 GB (this disk had ~12–16 GB free); `persist()` → true | | Chromium's quota follows the free disk |

The greedy-cache validation in Chrome ([docs/GREEDY-CACHE.md](../../docs/GREEDY-CACHE.md)): first
frame 2.55 s, whole film within 15 s, offline seeks 0.63–0.64 s, reopen 0.17 s with 0 fragment
requests. The app matches or beats it, except the whole-film time when the CPU is busy. That time
depends on the server.

Screenshots (scratchpad, not committed): first-run connect, connect error, sign-in, home, library,
playing, fullscreen, offline playing, Continue watching, reopen resumed, show page, next episode,
deep link to Downloads.

## Scorecard

Jellyfin's desktop client (Jellyfin Media Player / Jellyfin Desktop 2.x: Qt WebEngine around
jellyfin-web, playback by libmpv) = **5** on every line.

| # | Area | Score | Evidence |
| --- | --- | --- | --- |
| 1 | Setup and sign-in | 6 | Bare host or URL accepted (HTTPS then HTTP); checks it is Clearstream; plain-words errors (`02-connect-error`); server and sign-in remembered across restarts (e2e "reopen: server remembered and still signed in"); `clearstream://connect` link. Jellyfin: a server picker and login, also remembered |
| 2 | Home and browsing | 6 | The web app's Netflix-like rows, unchanged (`04-home`, `05-library`); Alt+Left/Right and mouse back/forward; window remembered. Same web UI as the browser, so no desktop-specific gain beyond navigation |
| 3 | Title page | 6 | The web's title page: episodes with ready/missing, resume, versions, library health (`11-show`). Jellyfin shows similar detail |
| 4 | Press-to-picture | 7 | 0.81–1.03 s warm or after the first file probe; 3.7 s on a cold server; 0.36–0.95 s on reopen from storage. Local server: Tailscale adds round trips per request, not measured here. Jellyfin is often 2–5 s |
| 5 | Playback robustness | 6 | Keeps playing with the server killed (`08-offline-playing`); seeks while offline 0.13–0.17 s; the web reconnects after a server restart (404 → reload at the same point). Weaker than Jellyfin: mpv plays HEVC/HDR/DTS and ASS subtitles directly, while this app depends on the server converting to H.264/AAC, and subtitles are text only |
| 6 | Greedy cache | 9 | Whole 4-min film stored ahead (40/40 fragments, 122 MB) in 12.5–14.2 s, 70 s on a busier CPU; 0 fragment requests on reopen; persistent storage granted; default budget up to 32 GB instead of 4 GB. Jellyfin has none |
| 7 | Seeking and controls | 6.5 | Seeks inside the stored part 0.13–0.17 s; ±10 s buttons; keyboard Space/K, F, M, ←/→ (±10 s), Shift+N; OS media controls verified through MPRIS; the stored part drawn on the scrubber (`12-next-episode`). No picture preview while scrubbing, which Jellyfin's trickplay has |
| 8 | Continuity | 6.5 | Saved on close (90 s saved, closed at 93 s); resumed at 1:36 after reopening; Continue watching lists it (`09-continue-watching`); S1E1 → S1E2 by itself (`12-next-episode`). Jellyfin has Next Up and resume too |
| 9 | Platform integration | 6.5 | MPRIS player with title and length; display kept awake; real fullscreen; one instance; `clearstream://` links; Open at Login (Linux autostart entry unit-tested, Windows/macOS use Electron's login items, not run here). No tray, no auto-update. Windows SMTC and macOS Now Playing come from Chromium's MediaSession, not verified here. Jellyfin 2.x has MPRIS and screensaver inhibit too |
| 10 | Polish | 6 | Branded connect and "can't reach" pages (`01`, `02`), plain words, hidden menu, zoom for accessibility. Against it: unsigned builds warn on first launch; the Windows exe has Electron's icon when built on Linux, and the Linux-built Windows options are a portable exe or a zip, not an installer |

**Overall 6.55** (65.5/10), above the 6.5 target; nothing below 5.

## Server requests

None are required. Nice to have:

1. **Detect the desktop app directly.** The preload exposes `window.clearstreamDesktop`
   (`{ app: "desktop", version, platform }`), and the user agent ends in `ClearstreamDesktop/<version>`.
   If `inAppShell()` in `app.js` also checked `globalThis.clearstreamDesktop`, the app would not need
   to answer the `display-mode` query, and the server's player diagnostics could label the engine
   "desktop".
2. **A larger budget in Settings.** The menu stops at 32 GB. A desktop with a large disk could keep
   several 4K films; 64 and 128 GB options would let it.
3. **Parallel fragment fetches** (already noted in GREEDY-CACHE.md). The whole-film time is bounded by
   one request at a time and by the encoder, not by the app.

## Limitations

- macOS is not built or tested (no Mac here). Windows is built (installer, portable exe and zip) but has never run
  on Windows; day 21's Windows-only parts are checked on Linux and in the files only (see Day 21). All builds are
  unsigned.
- The AppImage starts Chromium with `--no-sandbox`, as electron-builder's AppImage launcher always
  does (an AppImage cannot carry a setuid sandbox helper). Pages are still isolated from Node.
- Measurements are from a local server on loopback, not over Tailscale.
- Playing a film still needs the server to be reachable when the app opens; a film stored in full
  plays offline once the page has loaded, but the app cannot start offline.
- Picture in Picture uses Chromium's floating window; not checked here.

## Next steps

1. Run `Clearstream-Setup-0.2.0.exe` on laptop and fill in the Windows evidence: the checklist in
   [Day 21: what only Windows can show](#what-only-windows-can-show), the SMTC media overlay, HEVC copy,
   fullscreen on a second monitor.
2. Build and check macOS on a Mac (Now Playing, media keys, Gatekeeper steps above).
3. A server route that serves the installers, so the update offer has a download link (Day 21, "Updates").
4. Offline start: keep the web app's shell and the library listing so stored films can be opened
   with no server.
5. Measure over Tailscale from another machine.

## Day 21: made for Windows

Feature team, 2026-11-25. Roadmap item 2 ([docs/ROADMAP.md](../../docs/ROADMAP.md)), PRODUCT.md P6: the owner
said the Windows app "definitely feels like an afterthought". Slice 1: four items. Decisions are recorded in
ROADMAP.md "Lead decisions".

### 1. Clearstream's bar is the title bar (owner pick A)

- On Windows the window has no grey frame (`titleBarStyle: 'hidden'` + `titleBarOverlay`). Windows draws its own
  minimise, maximise and close buttons at the top right, 32 px tall (Windows' own caption height, as in the
  mockup), on a transparent background in the web's text colour `#f5f5f7`, so Home's hero runs under them as it
  runs under the bar. Windows draws its hover fills, the red Close included. Snap layouts, double-click to maximise
  and Win+arrow keys are Windows' own and still apply.
- The web app is not changed. The desktop app adds its own stylesheet to the server's page only
  (`src/lib/titlebar.js` `PAGE_CSS`, `insertCSS` on `dom-ready`):
  - The app bar drags the window, and its links, buttons, search and menus don't.
  - The bar's right edge stays clear of Windows' buttons. Their width comes from the Window Controls Overlay's own
    CSS variables (`env(titlebar-area-*)`), and the padding is only the part not already in the centred bar's
    margin, so a wide window loses nothing.
  - Signed out, and while the app starts, there is no bar, so a 32 px strip drags the window.
  - Dialogs never drag. The player's top bar drags while it is shown and stops as soon as it fades, so a mouse
    move there still wakes the controls (the web's "chrome hidden" selector is copied and checked against
    `styles.css` by a unit test).
  - In full screen (F11, or a film's full-screen button) Windows hides its buttons, the variables become undefined,
    and every value falls back to 0.
  - `insertCSS` sheets cascade before the page's own, so the one property the web also sets (the bar's
    `padding-right`) is `!important`; the first run showed the account button 58 px under the buttons without it.
- No system frame means no menu bar: **Alt** pressed and released alone opens the app menu under the bar, as
  Windows apps do (`titlebar.altTap`). Alt+Left and other shortcuts are unchanged.
- The connect and "can't reach" pages have the same 32 px drag strip.
- macOS and Linux keep their native frames: macOS's is the system's own, and Linux desktops differ (some draw no
  buttons at all). `CLEARSTREAM_TITLEBAR=native` brings back Windows' frame if the integrated bar ever misbehaves;
  `CLEARSTREAM_TITLEBAR=overlay` turns it on elsewhere for tests.

### 2. The real icon and identity

- `build/icon.ico`: 10 sizes (16, 20, 24, 32, 40, 48, 64, 96, 128, 256). 16 to 32 px use the small mark (plain C,
  `app/static/favicon.svg`), as BRAND.md says, because the stream cuts blur that small; 40 px and up use the mark
  (`app/static/brand/mark.svg`). Entries up to 64 px are 32-bit BMPs, larger ones PNGs. Made by
  `build-tools/make-icons.py` (headless Chrome renders the SVGs at 1024 px, Pillow scales and writes the ICO).
- The exe's icon and version details are written by electron-builder 26's `resedit`, without Wine (Build above).
  Read back from the built files with resedit (`node build-tools/pecheck.cjs node_modules build/icon.ico FILE...`):

  | File | Icon group | Same images as `build/icon.ico` | FileDescription / ProductName | Version |
  | --- | --- | --- | --- | --- |
  | `win-unpacked/Clearstream.exe` | 1, 10 sizes | yes | Clearstream / Clearstream | 0.2.0.0 |
  | `Clearstream.exe` in the zip | 1, 10 sizes | yes | Clearstream / Clearstream | 0.2.0.0 |
  | `Clearstream-0.2.0-portable.exe` | 103, 10 sizes | yes | Clearstream / Clearstream | 0.2.0.0 |
  | `Clearstream-Setup-0.2.0.exe` | 103, 10 sizes | yes | Clearstream / Clearstream | 0.2.0.0 |
  | `Uninstall Clearstream.exe` (inside the installer) | 103, 10 sizes | yes | Clearstream | 0.2.0.0 |

  package.json's `description` is now just "Clearstream", because Windows shows it as the portable exe's and the
  installer's FileDescription (Task Manager, Properties); the first build showed the whole sentence there.
- App identity: the AppUserModelID `app.clearstream.desktop` (`app.setAppUserModelId`) equals `appId`, which the
  installer writes into its Start menu and desktop shortcuts. Taskbar grouping, pinning and notifications then
  show "Clearstream" with this icon. The window icon on Windows is the exe's; `build/icon.ico` also ships in the
  app for `npm start`.

### 3. Taskbar media controls

- While a film is open, the taskbar thumbnail has three buttons: Back 10 seconds, Play or Pause, Forward 10
  seconds (`setThumbarButtons`, `src/lib/thumbar.js`). The icons are the player's own glyphs (`i-back-10`,
  `i-play`, `i-pause`, `i-fwd-10`) at 1x, 1.5x and 2x. At 16 px the "10" is left out because it is a smudge; the
  tooltip says it.
- They follow the page's MediaSession, which already says what the player's buttons say (`shownPaused`): Play
  during a hold, Pause while playing. A press runs the page's own MediaSession handler, the same path as a
  keyboard's media keys or Windows' media overlay, so the taskbar can't disagree with the player. The preload
  watches `setActionHandler` and `playbackState` in the page's own world and passes them on by a DOM event.
- They show only while a `<video>` is in the page. Closing the player doesn't always clear the MediaSession (web
  bug, below), so the preload checks again after any dialog closes.
- The taskbar progress bar for the greedy cache was not built. The cache's progress lives inside `openPlayer`
  (the player team's) with no event the app could read; next round.

### 4. Installer and updates

- **Installer:** NSIS, one click, per user, no admin (`oneClick`, `perMachine: false`, `allowElevation: false`),
  Start menu and desktop shortcuts, opens the app when done, keeps `%APPDATA%\Clearstream` (server, sign-in,
  stored films) on uninstall. One click is how Spotify, Discord and Slack install: no wizard the family must read
  (P5, P6). Built on Linux by the Wine-free path above.
- **Updates: offered, never installed by the app.** The server publishes the current desktop version in
  `app/static/apps/desktop.json` (served at `/static/apps/desktop.json` with every deploy; no server code).
  `{ "version", "notes", "downloads": { "win32": url, "linux": url, "darwin": url } }`. The app asks 20 s after it
  starts and every 12 hours (`src/lib/update.js`):
  - A newer version **with a download for this computer**: a dialog, "Clearstream 0.3.0 is available. You have
    0.2.0. ... Download opens it in your browser; run it to update. Your server, sign-in and stored films are kept."
    with **Download** and **Not now**. Not now is remembered for that version, so it asks once per version.
  - **Never over a film:** while the player is open (playing or paused), the offer waits and appears about 2 s
    after the player closes. Only one update dialog at a time. File → Check for Updates… answers at once, since the
    person asked.
  - Up to date, no download for this computer, or the server lists nothing: silent. File → **Check for Updates…**
    always answers in plain words.
  - Download links must be on the server's own address (same scheme, host and port; a relative path is the
    server's). Anything else (`javascript:`, `file:`, another site, https or not) is refused. Day-21 review: it
    was "https anywhere", but a computer on the NAS's plain-http home address reads the manifest in clear, so
    whoever could change it on its way could point Download at their own site. The server serves its own
    installers (next step 3, below); `app/static/apps/desktop.json` lists none yet, so nothing changes today.
- **Why not auto-install** (electron-updater): the builds are unsigned (a certificate costs money: an owner
  decision). An app that silently downloads and runs unsigned code from whatever its server says would let anyone
  who controlled the server run any program on every family computer. SmartScreen also warns on each new
  unsigned version anyway. The person sees the offer, the browser downloads the file, and Windows shows its usual
  checks (P1 security, P3 true words).
- **Today the manifest has no download links** (`"downloads": {}`): there is no address yet from which the
  laptop can fetch an installer. Builds still go over Taildrop, so the offer stays silent. To publish a version:
  put the installer where the laptop can reach it, set `version` and `downloads.win32`, and deploy. A unit test
  stops the manifest from announcing a version newer than `package.json`. The real fix is a small server route
  that serves installers from the data folder (proposed; server work).

### Validation (2026-11-25, Linux, Electron 44.3.0)

- Unit tests: 45/45 (`npm test`; 21 new: title bar 4, taskbar 7, updates 10), with fakes for the page's
  MediaSession reports, the server's manifest, the film and the dialogs (an offer waits over a paused film and
  shows once the player closes; one dialog at a time; Not now remembered). The fakes caught one bug before it
  shipped: Check for Updates said nothing while a film was open. and contract checks against `index.html`, `styles.css` and
  `app.js`.
- The real app, title bar forced on, Xvfb, against `e2e/local-server.sh` (state in /dev/shm), `e2e/titlebar.cjs`:
  25/25 (load average 4–7). It checked:
  - Windows-style buttons 113 px wide on Linux; Windows' are 3 × 46 = 138 px, and the padding follows the
    variables.
  - The account button ends 27 px left of the buttons at 700, 1000 and 1280 px wide, and 60 px left at 1900.
  - The bar drags while its links, search and buttons don't; the signed-out strip is 32 px and drags.
  - The player's top bar drags while shown and not after it fades (opacity 0).
  - Full screen: no buttons, padding 0.
  - Taskbar state "back, Pause, forward" while playing. Pause pauses and turns into Play. Forward moved the film
    from −3:18 to −3:08. Play resumes. The buttons are gone after closing and back after playing again.
  - The update check read the server's manifest ("current"; automatic: quiet).
- The overlay's position reaches the page 1–2 s after the first load: the signed-out strip was 0 px at once and
  32 px 2.5 s later. Harmless (the bar isn't shown before sign-in), but noted.
- Builds in /dev/shm at `nice -n 19 ionice -c3`, then copied to `~/.cache/clearstream-apps/desktop/dist/`:

  | File | Size | sha256 |
  | --- | --- | --- |
  | `Clearstream-Setup-0.2.0.exe` | 120.5 MB | `c26062038cc1…` |
  | `Clearstream-0.2.0-portable.exe` | 109.1 MB | `beb62db2ac26…` |
  | `Clearstream-0.2.0-win-x64.zip` | 153.2 MB | `b617de6e76f7…` |

  These are builds of the final tree; the pre-review builds had other hashes. The sha256 is only a check for this
  copy: the builds are not reproducible bit for bit.

### What only Windows can show

None of this has run on Windows. Checked here: the logic, the page stylesheet in the real app with Electron's
overlay on Linux, and the built files' resources. To check on laptop:

1. The installer runs, the Start menu and desktop show the Clearstream mark, and the taskbar groups the window
   under it.
2. The title bar: the buttons sit on Clearstream's bar with no grey strip. The transparent overlay is unverified
   on Windows; if Windows paints it black, set `COLORS.color` to `#0a0a0c`. Check dragging, a double-click to
   maximise, snap layouts on hover over Maximise, and Alt opening the menu.
3. Maximised and full screen (F11, a film's full-screen button): nothing cut off at the edges.
4. The taskbar thumbnail's three buttons while a film plays.
5. Windows' media overlay (SMTC) shows the film.

### Known limits

- The page's scrollbar runs under Windows' buttons for its top 32 px (as in Chrome's own installed apps). Moving
  it needs a change in the web's layout.
- **Web bug found (reported, not fixed here):** the player dialog's close handler in `app/static/app.js` sets
  `state.playerToken = null` before `state.player.destroy()`. destroy's MediaSession clean-up checks
  `state.playerToken === token`, so it never runs on close. The OS's media overlay (Windows SMTC, macOS Now
  Playing, Linux MPRIS) can keep showing the closed film. The desktop taskbar works around it (above).
- Until a server route serves installers, the update offer has no download to offer (above).

## Files

| Path | What |
| --- | --- |
| `src/main.js` | Window, menu, single instance, links, permissions, display lock, IPC, taskbar buttons, update check |
| `src/preload.js` | Standalone detection and cache defaults on the server's page; the MediaSession bridge for the taskbar; the connect page's bridge |
| `src/shell/` | First-run, Change server and "Can't reach your server" page |
| `src/lib/` | Pure logic (tested): server addresses, cache defaults, window placement, deep links, autostart, playback tracker, settings file; day 21: `titlebar.js`, `thumbar.js`, `update.js` |
| `src/assets/` | Taskbar button glyphs (the player's own icons, 1x/1.5x/2x) |
| `test/` | Unit tests (`npm test`) |
| `e2e/` | `local-server.sh`, `run.cjs` (end to end), `compare-chrome.cjs`, `titlebar.cjs` (day 21) |
| `build/icon.png` | Linux icon (copied from `mobile/assets/icon.png`) |
| `build/icon.ico` | Windows icon: exe, taskbar, Start menu, installer (day 21, from the brand SVGs) |
| `build-tools/` | `make-icons.py`, `build-win-installer.cjs`, `wine-shim/wine`, `pecheck.cjs` (day 21) |
| `../../app/static/apps/desktop.json` | The server's "current desktop version" file, read by the update check |
