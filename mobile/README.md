# Clearstream for iPhone

Just want to watch? [Static at Home](https://apps.apple.com/app/id6852568434) is on the App Store. This page is about building your own.

A dark native shell around your Clearstream server's website, with no server address written into the code. Five
native tabs provide Home, Browse (Movies / TV Shows), Library, My List and Downloads. One persistent WebView keeps the
website's own session. Search, account settings, sign-in, download confirmations and playback use the website as it
is. No server change or new credentials are needed.

It runs two ways: as an **Expo Go project** for quick checks, or as **your own installed build** through EAS and
TestFlight (needed for Picture in Picture and sound with the app out of sight: Apple doesn't let a Home Screen web app
start Picture in Picture).

## Connect the app to your server

### What a person sees

- **A build with no preset server** opens on **Connect to your Clearstream**: type the address you open Clearstream
  at, or tap **Scan QR** and point the camera at the code in Clearstream's **Settings → Devices → Connect your phone**.
  The code holds only the address, never a sign-in;
  you sign in afterwards in the app, as in a browser.
- **Before saving, the app checks it's a Clearstream** (`src/servers.ts` `checkServer`): the server's
  `/api/app/hello`, or for a server from before it (a 404) the page's `<title>`. The answers, word for word:
  - "Can’t reach that address — is Tailscale on?" (nothing answered within 8 s);
  - "That’s not a Clearstream server." (something answered, not a Clearstream);
  - "That doesn’t look like an address. Try one like https://clearstream.example.com."
- **Addresses:** `https://…` for a tailnet or Cloudflare address, `http://host:port` for a LAN one. With no scheme,
  an IP address, `localhost`, a `.local` or a bare host name gets `http`, anything else `https`. A pasted
  `…/#/home` is cut to the server. A `user:password@` is refused, never stored. A redirect (http to https) saves the
  address it ended at.
- **Servers** (the button at the right of the tab bar): every saved server, the open one
  checked. Tap one to open it, the bin to remove it ("The app forgets this address. Your account and everything on
  the server stay as they are."), or **Add a server**. Only a server other than the first is named under the button,
  so the everyday one shows no word. Removing the last one goes back to Connect. Like Reload, the
  button is off while a dialog or the player is open.
- **A server that stops answering** says "Can’t reach <name>" with **Try again**, plus **Open <the other server>**
  when there is one.

## Build it yourself

Use Node 24 LTS and npm, and your own [Expo](https://expo.dev) account. From `mobile/`:

```sh
npm ci
npx eas-cli login
npx eas-cli init          # writes your EAS project ID into app.json (extra.eas.projectId and updates.url)
```

- Set `app.json` → `ios.bundleIdentifier` to an identifier you own.
- To submit to TestFlight, put your App Store Connect app ID in `eas.json` → `submit.production.ios.ascAppId`, and
  your App Store Connect API key's settings in the environment variables `eas.json` names (`EXPO_ASC_API_KEY_PATH`,
  `EXPO_ASC_KEY_ID`, `EXPO_ASC_ISSUER_ID`). Keep the `.p8` key outside the repository; `.gitignore` refuses signing
  files and keys.
- Always build through the npm scripts (`npm run ios:build`, `npm run ios:submit`, `npm run ios:update`). They run
  `scripts/eas.sh`, which roots EAS at this folder without version control, so only the app is uploaded to Expo's
  build servers, not the whole repository.

The placeholders in this repository (`00000000-…` project ID, `0000000000` app ID) are there so the tests run; replace
them with yours.

## Development and validation

```sh
npm ci
npm run typecheck
npm test
npx expo install --check
npx expo-doctor
npm run build:ios
```

`build:ios` compiles an iOS-targeted JavaScript/Hermes bundle and assets; it does not create a signed IPA. The
`dist/`, `.expo/` and `node_modules/` directories are ignored, and the lockfile pins dependencies. Do not use
`npm audit fix --force`: its suggested Expo downgrade breaks SDK compatibility.

Tests execute the injected bridge against the actual site HTML using jsdom: route targets, navigation/back history,
session-cookie continuity within the same document, modal cancellation, exact-origin checks and malicious message
rejection. They do not exercise real credentials, API mutations or media.

## Navigation and security decisions

The website's real routes are `#/home`, `#/movies`, `#/series`, `#/library`,
`#/watchlist`, `#/downloads`, `#/connections`, `#/accounts`, and `#/system`.
Native tabs update the hash in one document. Back dismisses the focused modal
first using its cancel/close events (honoring `preventDefault`), then traverses
section history. Native tabs and ordinary Reload are disabled while a modal is open so playback and
download confirmation cannot be bypassed. iOS swipe history is enabled outside modals and disabled while a modal is open.
The bridge reconciles traversals using history-entry markers, including after reload. Recovery reload remains available after network/process failure even if the last
reported state had an open modal. The browser's existing close controls
continue to work and run player cleanup.

The bridge applies CSSOM style properties directly to hide the web mobile tabbar and its reserved spacing,
plus the known brand/primary-nav and duplicated
Downloads link within `#appbar`. It retains search, account menu and sign-out.
Nothing is changed for ordinary website visitors. A main-frame, exact-origin,
root-path guard restricts the injected bridge. Native messages carry only an
allowlisted route and booleans; they cannot choose URLs or JavaScript. Messages
are size bounded and validated; state changes are deduplicated. The native
navigation command accepts only a route enum. HTTPS external links prompt before
opening the system browser; other schemes and credential-bearing URLs are
blocked. No message can open an external link. Same-origin media/API requests
remain on the existing server. Cookies and CSRF remain in the WebView/server
flow and are never extracted into native storage or logs.

Safe areas surround the shell, the keyboard hides native tabs, and native
loading/error/retry UI covers network failures and WebView process loss. Website
API failures still use the site's own error UI. WebView enables inline/fullscreen
video and retains the default WebKit user agent for the site's Apple HLS
capability detection. No autoplay/muted preview logic is rewritten.

