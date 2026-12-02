# Clearstream for iPhone

A dark native Expo Go shell around the existing Clearstream NAS website. Five
native tabs provide Home, Browse (Movies / TV Shows), Library, My List and
Downloads. One persistent WebView retains the first-party website session.
Search, account settings, login, download confirmations and playback use the
existing website. No NAS/backend change or new NAS credentials are required.

## Open on your iPhone

1. Connect **Tailscale** on the iPhone to the same tailnet. Confirm that
   <https://nas.example.ts.net:8451/> opens in Safari.
2. Update **Expo Go** from the App Store to a version supporting **SDK 58**.
   The installed version on the owner's phone has not been inspected.
3. Physical iOS Expo Go now requires **Expo CLI and Expo Go signed into the same
   Expo account**. On this desktop, in this directory, run `npx expo login`
   interactively; sign in to that same account inside Expo Go. Do not paste
   passwords or tokens into chat. The CLI was signed out during implementation and authenticated on 2026-11-15.
   After login, run `systemctl --user restart clearview-expo.service` so the
   managed server picks up the authenticated session. No paid Expo plan,
   Apple Developer account or Mac is needed for this Expo Go workflow.
4. Open **exps://nas.example.ts.net:21004** in Expo Go, or scan
   [the launch QR](assets/launch-qr.png) with the iPhone Camera. `exps` is
   intentional: this private route uses HTTPS. An `exp://` link would request
   plaintext HTTP on a TLS port and fail.
5. Sign into Clearstream inside the app with your existing NAS account.
   Safari's login is not assumed to transfer into Expo Go's WebView.

The private development server must remain running. This is an Expo Go project,
not an independently installed App Store application or an offline media app.
The QR contains only the private launch address; generating it is not evidence
of an iPhone launch. Desktop Expo login is complete; physical-device validation remains pending.

## Development and validation

Use Node 24 LTS and npm. From `clearstream-nas/mobile`:

```sh
npm ci
npm run typecheck
npm test
npx expo install --check
npx expo-doctor
npm run build:ios
node scripts/launch-qr.cjs
```

`build:ios` compiles an iOS-targeted JavaScript/Hermes bundle and assets; it does
not create a signed IPA or execute an iPhone app. The live Expo Go development
route serves plain JavaScript. The `dist/`, `.expo/` and `node_modules/`
directories are ignored. The lockfile pins dependencies. Do not use
`npm audit fix --force`: its suggested Expo downgrade breaks SDK compatibility.
The current audit reports three moderate findings in Expo's fingerprinting
chain caused by minimatch's glob amplification advisory; review an upstream
SDK-compatible fix when available. This is build tooling, not native bridge input.

Tests execute the injected bridge against the actual site HTML using jsdom:
route targets, navigation/back history, session-cookie continuity within the
same document, modal cancellation, exact-origin checks and malicious message
rejection. They do not exercise real credentials, API mutations or media.

## Private managed server

The installed App Directory Operations guide was read at
`<private checkout>`; the project-root README was a placeholder.
`appdir port clearview-expo` allocated **20004**, published privately at **21004**.
Only this new registration was created; existing routes and port 443 Funnel
were not changed.

- Service: `clearview-expo.service` (systemd user unit, enabled at boot).
- Local bind: `127.0.0.1:20004`.
- Private manifest: <https://nas.example.ts.net:21004/>.
- Health: <https://nas.example.ts.net:21004/status>.
- Directory: <https://nas.example.ts.net:8455/>.
- Recipes: [systemd unit](ops/clearview-expo.service), [registration](ops/clearview-expo.yaml).

The unit uses `--localhost` to bind loopback and `EXPO_PACKAGER_PROXY_URL` to
advertise the HTTPS tailnet address in manifests, asset URLs and Expo Go launch
URLs. TLS terminates at the existing Tailscale Serve infrastructure. The
WebSocket route uses WSS. No public Expo tunnel is used.

The reviewed deployment runs from the lead's isolated
worktree recorded in the unit. **Retain that worktree while the service uses
it.** After integration the lead can install dependencies in a stable checked-out
release, update `WorkingDirectory`, reinstall the unit and restart. Do not point
at a shared checkout while another agent is editing it.

```sh
systemctl --user status clearview-expo.service
journalctl --user -u clearview-expo.service -n 40 --no-pager
systemctl --user restart clearview-expo.service
```

The managed server uses CI mode (no hot reload). Restart after source/config
changes. To recreate this deployment, confirm `appdir port clearview-expo` still
returns the same port, inspect existing service/registration state, adapt the
unit's absolute working directory, then install the unit, run
`systemctl --user daemon-reload`, `appdir register ops/clearview-expo.yaml`, and
`systemctl --user start clearview-expo.service`. Do not overwrite an unrelated
service or take over a route. To stop this app only, use
`systemctl --user stop clearview-expo.service`. Remove its registration with
`appdir unregister clearview-expo` only when retiring it.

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

## Physical-device checklist (pending owner)

- Sign in; visit each tab; search Movies and TV Shows; use the account menu.
- Open a title; back closes it before changing section. Repeat with nested dialogs.
- Open an existing library file; verify HLS audio, inline/fullscreen, seeking,
  rotation, pause, back/close cleanup, and resume after background/foreground.
- Toggle Tailscale off, reload, verify error/retry, reconnect and retry.
- Check keyboard, notch/home indicator and larger system font sizes.
- Verify download confirmation appears; cancel it. Do not start media downloads
  merely to validate the shell.

The implementation brief, rubric and evidence are in
[the approved plan](../../docs/plans/2026-11-14-expo-go-council.md).

## Compatibility sources checked 2026-11-15

- [Expo Go download/SDK selector](https://expo.dev/go) and the
  [Expo versions API](https://exp.host/--/api/v2/versions) reported SDK 58;
  npm reported Expo 58.0.25. `expo install` selected the compatible native modules.
- [Expo WebView reference](https://docs.expo.dev/versions/latest/sdk/webview/)
  includes iOS and Expo Go, recommending WebView 14.0.1.
- [Physical-device launch instructions](https://docs.expo.dev/get-started/start-developing/)
  require matching Expo CLI/Expo Go accounts on iOS.
- [Expo Go loading changes](https://expo.dev/changelog/expo-go-loading-changes-may-2026)
  distinguish self-hosted plain JavaScript from EAS bytecode updates.
- [WebView reference](https://github.com/react-native-webview/react-native-webview/blob/master/docs/Reference.md)
  documents media, navigation and message callbacks.

For a read-only compatibility check against the deployed site's current HTML:

```sh
curl -fsS https://nas.example.ts.net:8451/ -o /tmp/clearview-live-index.html
CLEARVIEW_SITE_HTML=/tmp/clearview-live-index.html npm test
```

This checks DOM/navigation compatibility without executing the site's API calls.
It was also run because the T3-created implementation worktree began at the older
ancestor `28957b0`; the fetched default branch was `bfa3542` at handoff. The PR
adds only mobile/docs files relative to its merge base, and does not revert
later default-branch changes. The lead should review integration against current
default and preserve existing work.


## Lead review corrections (2026-11-15)

The lead merged current default into its own branch, preserving the contributor
commit and resolving the README conflict by retaining both mobile and existing
performance/LAN guidance. The first Sol review scored 7/10 and requested the
mobile tabbar and Reload corrections above; regression coverage was added.
Claude review is unavailable because its provider is unauthenticated. Actual
iPhone acceptance remains pending; static checks do not certify playback.

The updated service recipe targets the lead's retained isolated checkout:
`<private checkout>`.
Sol round 2 approved the code for deployment at 9/10, with no blocking findings.
The service now serves this corrected checkout. HTTPS manifest and plain JS bundle
returned 200, both WSS endpoints upgraded, and the listener remained loopback-only.
The deployed bundle contains the tabbar and Reload fixes. Inspect
`systemctl --user show clearview-expo.service -p WorkingDirectory` for the active
location. Run Expo login in that location and restart the service afterward.


## Expo sign-in receipt (2026-11-15)

Desktop CLI sign-in completed through Expo's existing browser OAuth/PKCE flow.
The owner approved on the phone and supplied the localhost callback through a
private secret card; Safari had omitted the HTTP scheme, which was normalized
before forwarding strictly to the pending local callback. No credential, code,
state or sign-in URL is recorded here. The temporary callback used App Directory
allocation `clearview-expo-login` (20005), loopback only. Its listener exited after
success. Health probes were answered separately so they could not cancel OAuth.
`expo whoami` confirmed sign-in without printing identity; the managed service
was restarted and private `/status` returned `packager-status:running`.

PR #22 merged as `55efd53686da759f8d074eae5603587e908b3b95` after exact-head CI
runs 2632 and 2633 passed. The app remains on the retained lead checkout. Next:
open the launch link in Expo Go with the same account and Tailscale connected;
complete the physical-device checklist. No further desktop login is required
unless the Expo session expires or is signed out.


## Menu cleanup after first phone launch (2026-11-15)

Owner confirmed the app launches, but reported duplicated menu items and excess
text. The NAS sends `style-src 'self'`; the original injected `<style>` text was
blocked by that policy, a gap the jsdom tests did not exercise. The bridge now
uses direct CSSOM `style.setProperty` assignments with important priority, without
loosening CSP or changing the ordinary website. It hides duplicate web navigation,
the account-menu Downloads entry (available in native tabs), and the redundant
menu status heading. Search, account settings, connections and sign-out remain.
The native header loses its tagline/decorative dot and shrinks to 52px; loading
copy is simply “Loading…”.

Validation: TypeScript, 10 regression tests and iOS export pass. Optional real
browser CSP regression: `python3 test/csp_layout.py` (Python Playwright + Chromium
required). It intercepts all requests locally, reproduces rejection of the old
style element and tests the replacement at 390px. Local WebKit could not launch
because libevent/libavif dependencies were missing; no packages were installed.
Phone launch is confirmed, but actual media playback remains unverified. Reopen
the Expo project to download the new native bundle; the in-app Reload button only
reloads the website and cannot update the native shell.

## Phone visual revision (2026-11-15)

The owner's first iPhone screenshot exposed a large stacked native/web header,
a clipped feature title, verbose synopsis and oversized navigation. The prior
9/10 Sol review was a code review; it did not establish visual quality or a
comparison win against another streaming app.

The shell now uses one 56px web header on ordinary pages, with compact expanding
search, a framed feature with its full title and two actions, condensed shelves,
and slimmer native tabs without the large selected pill. Feature descriptions
remain available in title details. Native modal Back remains explicit and
ordinary iOS back gestures are enabled only outside modals. Modal reload guards
and failed-page recovery are retained. The web tabbar and duplicate Downloads
menu entry stay hidden. These changes apply only inside the Expo shell.

Presentation rules are inserted into an existing first-party stylesheet via
CSSOM; this works under the NAS's strict CSP, without unsafe-inline or backend
changes. Rules target future rendered cards too, unlike a one-time DOM restyle.

Run `python3 test/visual_fixture.py` to render the real site JavaScript with
synthetic session/catalog/progress API responses and public Metahub artwork.
All requests are intercepted; this does not access NAS accounts or media. It
checks 390/430px layout, title/action flow, expanding search and page overflow.
Screenshots in `/tmp/clearview-visual` are Chromium WebView-area fixtures, **not
native iPhone screenshots**. Public art is cached in /tmp, never committed.
The local device catalog has no iOS host; native safe areas, gestures and actual
playback still require phone acceptance.

Visual comparison reference: Netflix's official mobile home artwork from
https://about.netflix.com/en/news/introducing-exciting-new-ways-to-find-and-enjoy-your-next-favorite-on-mobile
(image `en-US-Home-UI-Still.jpg`). Compare the home content area at a common width,
excluding OS bars and bottom native tabs on both. Reviewers receive neutral A/B
labels and no requested winner. This is blind to ownership, not fully blinded:
recognizable branding/content and different artwork remain confounders. It is
an expert visual comparison, not a user study or a whole-app superiority claim.
Sol visual review pending; Claude authentication unavailable. No full council
pass or “better than Netflix” result is claimed.

Revision validation: TypeScript passed; navigation/security 10/10 passed; Chromium
strict-CSP test passed; real-renderer fixture passed at 390/430px, including long
feature title and expanded search. Expo iOS export passed (639 modules). Native
bottom-tab appearance is not represented in those WebView-only screenshots.

### Visual council round 1 and response

Sol scored the public Netflix reference 8.3/10 and Clear View 7.8/10, choosing
Netflix narrowly. Clear View did not receive a premium visual pass. Main issues:
hero image crop/empty sky, excessive space after continuation metadata, and no
visible playback action. Revision: hero minimum 320px (from 350), artwork focal
point 28%/35%, reduced shelf margin, and persistent Play affordances on actual
Continue watching items. The featured catalog title keeps More info: changing
its label to Play would misrepresent a details action, and the shell must not
invent library availability or trigger a download. No new API behavior was added.
A fresh visual comparison and implementation review are pending. Claude remains
unavailable; neither the prior review nor this round constitutes a full council
pass or a Netflix superiority claim.

### Visual round 2 and behavior corrections

Sol again preferred Netflix (8.4/10) over Clear View (7.8/10), with no premium
visual pass. Its independent implementation audit scored 7.5/10 and found three
P2 defects. Long unbroken titles could expand the grid beyond the hero, category
switching dropped search text, and external back/forward traversals produced
phantom bridge history entries. These are corrected before release:

- Hero content/actions use bounded grid tracks and titles can wrap anywhere.
  Browser tests check each button against the actual hero bounds at 320/390/430px,
  including an unbroken word, rather than just testing overall page width.
- Movie/TV native navigation preserves the encoded `q` value within browse routes;
  other sections clear it. The fixture now submits a search, switches both ways,
  verifies the input/results, and supplies the full catalog response shape.
- Bridge history entries carry a private session/index marker via replaceState,
  preserving existing state fields. Both popstate and hashchange reconcile that
  marker; back/forward traversal no longer looks like a fresh navigation. Unit
  and real-browser regressions cover traversal, forward, and branching history.

Typography and the hero gradient are softened following the visual feedback.
Visual round 3 and independent implementation re-review remain pending. The
available local evidence still does not establish WKWebView gesture timing,
native safe areas, playback, or a win over Netflix.

### Visual round 3 and final corrections

Sol awarded **Clear View a premium visual pass at 8.1/10**. Netflix still won
at 8.6/10. Both scores are static content-area assessments with moderate confidence,
not native-device tests. Implementation scored 8.3/10: no P0/P1, with a P2 where
reload reset the history marker session and produced phantom Back state.

Initialization now restores a valid session/index marker from the current history
entry. The browser regression traverses Home → search → Library → reload →
external Back → bridge Back and verifies Home reports no remaining Back entry.
The empty-catalog action spans both grid columns and is checked for text clipping
at 320px. Earlier swipe-navigation guidance is corrected. No further visual
comparison is needed for the earned premium pass; these behavior fixes require
focused verification. Claude and actual iPhone acceptance remain outstanding.

## Reviewed deployment receipt — 2026-11-15

Final focused Sol review of `0edb374d6468ec47b3ca62eb68d50554c3da852c`:
**8.6/10 implementation; no blocking or should-fix findings.** It independently
passed TypeScript, 12 unit tests, strict-CSP and renderer checks, repeated reload/
back probes, malformed-marker handling and empty-state layout. Visual verdict
remains Clear View 8.1/10 premium pass, Netflix 8.6/10 winner; Claude unavailable.

Exact-head server CI runs 2658 and 2659 succeeded. After checking the installed
unit against the committed recipe, restarted `clearview-expo.service` on the
retained lead worktree. Private HTTPS iOS manifest passed; its 4,066,574-byte JS
bundle returned HTTP 200 and contained the reviewed history/grid corrections.
Both WSS `/message` and `/hot` upgraded; NAS `/readyz` returned 200. No NAS data,
downloads, credentials, service routes or public tunnels were changed.

Fully close and reopen the project in Expo Go to load the new native bundle:
`exps://nas.example.ts.net:21004`, with Tailscale connected.
Expo sign-in is already complete. In-app Reload reloads only the website.
Remaining physical acceptance: check header/tab insets, Movies/TV search continuity,
swipe Back before/after reopening, modal close/reload guards, session persistence,
and actual inline/fullscreen audio/seek playback. Browser fixture tests do not
certify these WKWebView behaviors. Keep the retained worktree while this service
uses it. Final integration is subject to CI on the documentation-receipt commit.

## Product naming

The product is **Clearstream** on the web, in Expo Go, and in accessibility labels.
Library means media stored on the NAS; Downloads means transfer activity; My List
means titles saved for later, not downloaded files. Historical review results above
retain the name used at review time. Existing `clear-view` Expo slug, Android
identifier, `clearview-expo` service and routes stay stable to preserve installed
sessions and deployment references; these are technical identifiers, not branding.

### Clearstream discovery release — 2026-11-15

PR24 merged as `c98afea` and its NAS application is deployed. The retained lead
checkout serves the renamed Clearstream Expo bundle. Manifest/bundle HTTPS and
both WSS endpoints passed; NAS health/readiness passed. Close and reopen the
project in Expo Go to load the changed native name/presentation. Physical iPhone
acceptance remains pending. [Deployment and rollback receipt](../../docs/plans/2026-11-15-recommendations-artwork.md#deployed-2026-11-15-1735-utc).

## Main by default; Beta for checks we ask for (2026-11-26)

The owner asked for the Expo Go app to default to beta. They use one server every day, so the lead chose **Main**
(production) as the default: beta's nightly database copy loses their progress and the hand-off between screens (see
below). Beta is one tap away for the checks the team asks the owner for.

**What you see.** The app opens Main, the Clearstream the family uses
(<https://nas.example.ts.net:8451/>), as before. At the right end of the bottom bar is a small swap
icon with no word under it. Tap it once to open **Beta**
(<https://nas.example.ts.net:21339/>). While you're on Beta, the word "Beta" shows under the icon. Tap
it again to go back to Main. No word means Main. The app remembers your choice when you close it and opens where you
left it, so after a check, tap back to Main. Like Reload, the switch is greyed out while a dialog or the player is
open, so it can't interrupt a film or a download confirmation. If Beta doesn't answer, the page says
"Beta isn't answering." with one button, **Open Main**.

**Signing in.** Each server has its own sign-in (Main's cookie is `__Host-cs_session`, Beta's is `__Host-cs_beta`), so
signing in or out of one never touches the other. On Beta you sign in with your administrator account. Beta ends every
copied session at each refresh, so you sign in to Beta again after one.

**How it works.** `src/navigation.ts` holds the two origins (`SERVERS`) and the default (`DEFAULT_SERVER = "main"`).
`App.tsx` saves the choice to `clearstream-server.txt` in the app's documents folder (`expo-file-system`, which Expo Go
ships and `expo` already installs). It reads the file synchronously at launch, so the first page already comes from the
saved server. A missing, damaged or unreadable file means Main. Every origin check takes the chosen origin:
`trustedPage`, `navigationPolicy` (the other server's links are external, so they prompt before opening Safari),
`parseState`, `routeScript`, `backScript` and `bridgeScript` (the injected bridge's exact-origin guard). The WebView is
keyed by server, so a switch unmounts the old page, its history and its bridge before the other server loads. The
shell never talks to both at once.

**What Beta means for your watching** (from docs/OPERATIONS.md "Release channels" and `scripts/beta/` in the
release-channels work, read 2026-11-26):
- Beta's database is a copy of Main's. `dbcopy.py` makes it with SQLite's backup API and opens Main's database
  read-only. The copy lives in memory (tmpfs, `/dev/shm/clearstream-beta/data`).
- Everything you do on Beta goes into that copy only: resume positions, finished episodes (a watched mark comes from
  the saved position), Continue watching hides, My list adds and removes, and follows.
- **None of it ever reaches Main.** Nothing copies from Beta to Main, and Main's database is only ever read.
- **At each refresh, all of it is gone.** The copy is replaced by a fresh copy of Main's, so Beta then shows your Main
  progress as of that moment. A refresh happens on `beta.sh refresh` or `deploy` (by hand today), after every reboot
  (the memory is empty, and `beta.sh up` copies again), and at 04:30 every night once
  `clearstream-beta-nightly.timer` is enabled. On 2026-11-26 the timer was still disabled, waiting for the
  release-channels merge. A night whose gate fails still refreshes the copy.
- The hand-off between screens works only within one server. A film paused on Beta doesn't resume on Main.
- One thing does last: a Get & play or download you start on Beta uses Main's downloads, so the film lands in Main's
  library for everyone (with no "added by" name).

**Proposed, not built: keep the owner's own Beta progress across a refresh.** In `beta.sh refresh`, before
`swap_db`, carry the administrator's own `user_playback` and `user_watchlist` rows from the old copy into the new one,
and only where Beta's row is newer (`updated_at`, `added_at`). Match each media row by its file path, not its id: ids
can differ once beta indexes new files. Run it inside the beta image with `--network none`, like `accounts.py`, and
test it like `tests/test_d24_beta_accounts.py`. It writes only to Beta's copy, never to Main, and it still gives no
hand-off with Main. With Main as the daily server, this is a low priority (a ROADMAP "Lead decisions" row).

**Validation (2026-11-26).** `npm test`: 19 of 19 pass, including six new tests: Main is the default (and the fallback
for a missing, damaged or unreadable choice); a saved Beta survives a restart; only Beta is labelled; link
classification and the origin guard follow the choice, with the other server external; the bridge and the
navigate/back scripts act only on the chosen server; Beta's unreachable page. Before the change, the new test file
fails to load (`TypeError`: the old module has no `SERVERS`). `tsc --noEmit` passes, `python3 test/csp_layout.py`
passes, and `expo export --platform ios` bundles 661 modules. Not yet checked on the phone: the switch, the saved file
in Expo Go's documents folder after closing Expo Go, and Beta's sign-in inside the app. A stale assertion in the
menu-cleanup test was also fixed: the site shows Connections to the administrator only (`data-admin hidden`), so that
test now unhides it before checking that the bridge doesn't hide it.

**Serving it.** The managed Expo server serves `WorkingDirectory` from the unit (see "Private managed server"). After
the merge, point it at a retained checkout of the merged default branch's `clearstream-nas/mobile`, give that checkout
`node_modules` (`npm ci`; `expo-file-system` 58.0.13 was already in `expo`'s tree, so the lockfile gains one line and
no new package), restart
`clearview-expo.service`, then fully close and reopen the project in Expo Go.

**Served (2026-11-26 16:45 UTC).** `clearview-expo.service` serves the merged default branch at 7e50a45 from the
retained checkout `<private checkout>` (a detached worktree; `npm ci`,
`expo-file-system` 58.0.13 deduped under `expo`). `ops/clearview-expo.service` matches it. After the restart,
`https://nas.example.ts.net:21004/status` answered `packager-status:running` within 10 s. The
previous checkout (`agents-task…/clearstream-nas/mobile`) is kept for a rollback: point
`WorkingDirectory` back at it, `systemctl --user daemon-reload`, restart. Not yet checked on the phone.
