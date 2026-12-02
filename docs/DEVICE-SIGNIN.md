# Device-code sign-in (Link a TV)

Status: implemented 2026-11-16 (server and web app). TV clients still have to adopt it; see
[What each client changes](#what-each-client-changes).

A TV shows a short code. Someone already signed in on a phone or computer opens **Link a TV**, types the code
(or follows the link the TV shows), checks which device asked, and approves it. The TV is then signed in to that
account for 90 days from its last use, with no password typed on a remote. This is Jellyfin's Quick Connect,
shaped after OAuth 2.0's device authorization grant ([RFC 8628](https://www.rfc-editor.org/rfc/rfc8628)).

It lifts scorecard line 1 (setup and sign-in) of every TV client in [`apps/README.md`](../apps/README.md), and
lets the TV apps drop the stored password they use today for silent re-login.

## Flow

```
TV                                   Server                                   Phone / computer (signed in)
POST /api/auth/device/start  ───────► code pair (hashes stored)
  {client: "Clearstream TV (webOS)"}  ◄─ {device_code, user_code "K7Q-4M2",
                                          verification_uri, interval 3, expires_in 600}
shows "open …/#link, enter K7Q-4M2"                                          opens /#link?code=K7Q-4M2
POST /api/auth/device/poll  ────────► 428 pending                            POST /api/auth/device/lookup  (CSRF)
  every 3 s                                                                  ◄─ {client, client_ip, requested_at, expires_in}
                                                                             "Sign in this device?"  [Deny] [Sign in]
                                      ◄───────────────────────────────────── POST /api/auth/device/approve (CSRF)
POST /api/auth/device/poll  ────────► 200 SessionInfo + session cookie
                                      (+ token in the body if asked); the code is deleted
```

## API

All bodies are JSON. Errors use the app's usual `{"detail": …, "request_id": …}` shape.

| Call | Who | Result |
| --- | --- | --- |
| `POST /api/auth/device/start` `{client}` | anyone (no session) | `200 {device_code, user_code, verification_uri, verification_uri_complete, interval: 3, expires_in: 600}`; `429` when rate limited or 50 codes are already waiting |
| `POST /api/auth/device/poll` `{device_code, token?: bool}` | the TV | `428 {status: "pending"}` until decided; `403` declined; `410` expired, unknown or already used; `429` polled faster than once a second; `200 SessionInfo` (+ `token`, `expires_at`) with `Set-Cookie` once approved |
| `POST /api/auth/device/lookup` `{user_code}` | signed in, CSRF | `200 {client, client_ip, requested_at, expires_in}`; `404` wrong or expired code; `429` after 10 wrong codes |
| `POST /api/auth/device/approve` `{user_code}` | signed in, CSRF | `200` as lookup; the TV's next poll succeeds as this account |
| `POST /api/auth/device/deny` `{user_code}` | signed in, CSRF | `200`; the TV's next poll gets `403` |
| `GET /api/auth/devices` | signed in | this account's sessions: `[{id, kind: "browser"\|"device", client, created_at, last_seen_at, expires_at, current}]` |
| `DELETE /api/auth/devices/{id}` | signed in, CSRF | `204`; signs that browser or TV out. `404` if it is not this account's |

- `client` is any name up to 200 characters; it is cleaned of control characters and cut to 64 for display.
- `user_code` is 6 characters from `ABCDEFGHJKMNPQRSTVWXYZ23456789` (no `0/O`, `1/I/L`, `U`), shown as `K7Q-4M2`.
  Lookups ignore case, the dash and spaces.
- `verification_uri` is `<the server address the TV used>/#link`; `verification_uri_complete` adds `?code=…`
  (for a QR code). A TV on a LAN address shows that address; a phone on the tailnet may need its own address
  for the server, then types the code.
- The poll's `200` body is `SessionInfo` (`authenticated, setup_required, username, csrf_token, admin`) plus
  `expires_at`, and `token` only when the request had `"token": true`.
- `POST /api/auth/logout` also signs out a Bearer session (the token in the header).

The contract is the one `apps/tv-web` already polls for (`CS.pollDeviceLogin`), extended only compatibly
(`verification_uri_complete`, `expires_at`, `token`, the 429 slow-down).

## Web app

- **`/#link`** (also `#/link`, `#link?code=…`). Signed out, the sign-in card says "Sign in to link your TV" and the
  page continues after sign-in. The code field formats as you type (`k7q4m2` → `K7Q-4M2`). The confirmation shows
  the device's name, when and from which address it asked, the code, how long it stays valid, the account it will
  be signed in as, and a warning to approve only a code on your own TV's screen. **Deny** and **Sign in**.
- **Settings → Devices**: a **Link a TV** button and the account's signed-in browsers and TVs (name, last use,
  sign-in date, "This device"), each with **Sign out**. Browser sessions are named from their User-Agent
  ("Chrome on Windows"); TVs by the name they sent.

## Sessions

- Device sessions are rows in `sessions` with `kind = 'device'` and a `client` name. They last
  `CLEARSTREAM_DEVICE_SESSION_DAYS` (default 90) and **slide**: each use, at most once a minute (the same
  throttled write as the account's last-seen time), moves the expiry to 90 days from then. The cookie's `Max-Age`
  is 90 days. Browser sessions keep their 12 hours.
- **App sessions** (`kind = 'app'`, 2026-11-17) last and slide the same way. The web app asks for one at
  sign-in (`"app": true`) when it runs as the iPhone app (the Expo shell) or from the Home Screen
  (`inAppShell()`). Before this, the iPhone app got a 12 h browser session: it ran out in the middle of an
  episode (the stream answered 401) and the next launch asked for the password again. `GET /api/auth/session`
  renews an app session's cookie, so it doesn't run out 90 days after sign-in while the app is in use.
  Settings → Devices names these sessions "Clearstream app on iPhone". A browser tab keeps 12 hours.
- **Absolute cap** (2026-11-17, live audit): however often it is used, an app or TV session ends
  `CLEARSTREAM_SESSION_MAX_DAYS` (default 180) after sign-in, and its cookie's `Max-Age` shrinks to match. Then
  the app asks for the password once, or the TV shows a new code. Administrators keep app and TV sessions.
- They end like any session: Sign out in Settings, password reset, disable or delete of the account
  (`app/security.py`), 90 days unused, or the cap. A changed administrator password (`CLEARSTREAM_ADMIN_PASSWORD_HASH`)
  ends every administrator session at the next start. Details: [SECURITY.md § Sessions](SECURITY.md#sessions).
- Codes live in `device_codes`; both codes are stored as SHA-256 digests, never in clear. A code is deleted when
  the TV reads its decision, and expired rows are purged whenever a new code is issued.

## Security reasoning

**Guessing the short code.** The code is short so it can be read off a TV. The space is 30^6 = 729 million;
at most 50 codes wait at once, each for 10 minutes. Only a signed-in account can submit a code (lookup, approve,
deny all need a session and CSRF), each account gets 10 wrong codes per 10 minutes (then even the right code is
refused for the rest of the window), and every mutation is also under the per-session rate limit. One account guessing
at that rate for a full code lifetime hits a given live code with probability about 10 × 50 / 729 M ≈ 7 × 10^-7.
And a successful guess gains the guesser nothing: it would sign *someone else's* TV into the *guesser's* account.

**Guessing the device code.** 256 random bits (`secrets.token_urlsafe(32)`). Not guessable; only its digest is
stored, so a database copy cannot be used to poll.

**Phishing ("approve this code for me").** Someone who can reach the server starts a code and persuades a user
to approve it. Mitigations: the confirmation names the device and the address that asked, says which account it
will sign in as, and warns to approve only a code shown on your own screen; the code lasts 10 minutes; the
server is reachable only on the LAN/tailnet (or behind the Cloudflare Access gate); and the session can be
signed out in Settings. This is the residual risk of every device-code scheme (RFC 8628 §5.4).

**Unauthenticated start.** `start` is in the login rate-limit bucket (10 a minute per address, with login and
setup), and at most 50 codes may wait server-wide, so it cannot fill the database.

**One-time use.** The poll that returns the session deletes the row in the same transaction; a replayed poll
gets `410`, and a decided code cannot be approved again.

**Bearer tokens without weakening CSRF.** Roku's channel cannot easily keep a cookie from a POST response, so
a poll with `"token": true` also returns the session token in the body. The client then sends
`Authorization: Bearer <token>` on API and playback requests (Roku: the `HttpHeaders` of its HTTP requests and
of the Video node's content). Rules (`app/deps.py`):

1. CSRF exists because browsers attach cookies to cross-site requests by themselves. They never attach an
   `Authorization: Bearer` header by themselves: a page on another site can only set one through `fetch`/XHR,
   which makes the request non-simple and triggers a CORS preflight that this server never approves (it sends
   no CORS headers). So a Bearer request cannot be forged by a third-party page, and it needs no CSRF header.
2. When an `Authorization` header is present it is the **only** credential considered. The request never falls
   back to the cookie, so adding a junk header to a cookie request cannot be used to skip the CSRF check: it
   just fails with `401`. Any scheme other than `Bearer` is rejected the same way.
3. Only **device** sessions accept Bearer. Browser sessions stay in the `HttpOnly`, `SameSite=Strict` cookie,
   are never returned in a body, and are refused as Bearer tokens.
4. The token is returned only when asked for; the TV web app (`apps/tv-web`) does not ask, so on webOS/Tizen it
   lives only in the `HttpOnly` cookie.
5. Tokens never go in URLs (so they stay out of access logs and `Referer`); the access log records method, path
   and status only. HLS fragments keep using the per-session `playback_token` they already carry.

A Bearer token is a full session for its account (the same rights as that account's cookie), so a Roku that is
lost or given away should be signed out under Settings → Devices.

## Validation

- `tests/test_device_signin.py` (23 tests): the start contract and code alphabet; digests only in the database;
  the full pending → approve → session flow, one-time use and the 90-day cookie; deny; expiry and unknown codes;
  approval needs a session and CSRF; poll slow-down; the per-account wrong-code limit; the waiting-code cap;
  rate limiting of `start`; device-name cleaning; a member's approval signs the TV in as that member; Bearer on
  API, playback (`/stream`) and logout; cookie requests still need CSRF; an Authorization header never falls
  back to the cookie (also `Basic` and empty Bearer); browser tokens refused as Bearer; sliding expiry (alive
  and extended at day 80, gone after 90 unused days) while browser sessions still expire at 12 h; devices list
  and revoke, per account and CSRF-protected; disabling an account ends its device sessions; browser sessions
  named from the User-Agent.
- `tests/test_auth.py`: an app sign-in has a 90-day cookie, is alive and extended at day 80 (cookie renewed),
  is listed as "Clearstream app on iPhone", and ends after 90 unused days; a browser tab still ends at 12 h.
- `tests/trickplay_scrub.cjs`: code formatting while typing.
- Headless Chrome (system Chrome through Playwright) against a throwaway local server with a throwaway admin,
  2026-11-16, desktop 1440×900 and phone 390×844: results in [TRICKPLAY.md § Validation](TRICKPLAY.md#validation)
  (same run).

## What each client changes

- **`apps/tv-web` (LG, Samsung)**: nothing required; `tryDeviceLogin` already starts a code, shows it with
  `verification_uri`, and polls. The app should now keep the code panel visible (it is no longer optional), can
  draw a QR code of `verification_uri_complete`, should call `start` again after a `410`, and can drop "Sign in
  automatically on this TV" (the stored password), since device sessions last 90 days from last use.
- **`apps/roku`**: a sign-in screen that calls `start` with `client: "Clearstream Roku (<device name>)"`, shows
  `user_code` (and a QR code), polls every `interval` seconds with `{"device_code": …, "token": true}`, stores
  the returned `token` in the registry instead of the password, and sends `Authorization: Bearer <token>` on
  every `roUrlTransfer` and in the Video node content's `HttpHeaders` (also for BIF thumbnails, see
  [TRICKPLAY.md](TRICKPLAY.md)). No CSRF header is needed with Bearer. On `401`, show the code screen again.
- **`apps/android` (phone + Android TV)**: on TV, the same code screen; the WebView/OkHttp client can keep the
  cookie, or ask for `token` and use Bearer. On the phone app, a "Link a TV" entry can open `/#link`.

## Limitations

- Lookups by a signed-in account are limited per account and per address, not globally; many accounts guessing
  together would get proportionally more attempts (still negligible at 729 M codes and a 10-minute life).
- The wrong-code counter is in memory: a server restart resets it.
- No push from server to TV: the TV learns of the approval on its next poll (up to 3 s).
- `verification_uri` reflects the address the TV used; when the phone reaches the server under another name, the
  user types the code instead of following the link. Behind Tailscale Serve or Cloudflare it is `https://` and the
  code screen shows the TV's real address only once `FORWARDED_ALLOW_IPS` lists the Docker gateway; until then
  both proxies' requests look like `http://` from 172.18.0.1 ([SECURITY.md](SECURITY.md#how-requests-reach-the-app)).
