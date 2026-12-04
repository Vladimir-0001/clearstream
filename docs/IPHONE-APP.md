# The iPhone app and the server

The iPhone app (`mobile/`, its own [README](../mobile/README.md)) is a native shell around this server's website. Until
day 31 it opened two addresses written into its code, the owner's. Now it opens whatever Clearstream its owner
connects it to. This page covers the server's side of that: what the app asks before it saves an address, and how
Settings hands a phone the address. The app's side is in the mobile README, "Connect the app to your server".

## `GET /api/app/hello`: "is this a Clearstream?"

No sign-in, like `/healthz`. The answer is `{"app": "clearstream", "version": "1.0.0"}` and nothing else: no library,
accounts, set-up or address. The app asks it before saving an address, so a typo or another site reads "That's not a
Clearstream server" instead of loading a stranger's page into the app. It goes through the rate limiter like every other
route (it isn't in `SKIP_LIMIT_PATHS`) and is listed in the security fuzzer's `PUBLIC_GET`.

An app talking to a server from before this route gets a 404. The app then falls back to the page itself (see the
mobile README), so an older server still connects.

## Settings → Devices → Connect your phone

A button beside **Link a TV**. Its press imports `app/static/phone.js` (864 B served; nothing on a start or on Settings'
first draw), which asks `GET /api/app/pair?address=<location.origin>` and draws the answer in a dialog: the QR code,
the address under it, three steps and one line, all in the server's words (`PAIR_WORDS`).

- **The code holds only the address**, never a token or a sign-in. Signing in still happens in the app's web view,
  with the account's password, as in a browser. Anyone who sees the code learns only an address they could type.
- **Which address:** the one this page was opened at, which is the one this phone can reach. The server draws it only
  if it answers at that address: the request's own Host, or one of `CLEARSTREAM_PUBLIC_ORIGINS`. Anything else
  (another host, a path, a query, a `user:password@`, a malformed port) is a 400 with "This page's address can't be
  shown as a code."
- **Signed in only:** `/api/app/pair` takes the session, like the rest of Settings.
- **Not in the app's own web view** (`ReactNativeWebView`): the app already knows the address it's showing.

### The QR encoder (`app/qr.py`)

There was no QR library in the server or its image, and a new package would mean a new image layer and a new
dependency to vet. `app/qr.py` is a small encoder (byte mode, error correction M, versions 1-10, up to 213 bytes;
longer raises `ValueError`) following ISO/IEC 18004 as Project Nayuki's reference encoder lays it out. The server sends
the modules as rows of `0`/`1`; `phone.js` draws them as one SVG path with a 4-module light border.

**How it's checked:** `tests/qr_reference.json` holds the `qrcode` npm package's matrices (1.5.4, byte mode, level M,
from `mobile/node_modules`) for three addresses at versions 2, 3 and 7, each with all 8 masks: 24 matrices, all equal
to `app/qr.py`'s. Version 7 is the first with the version blocks. During development the same check also passed for
versions 2 to 10 (64 matrices). The mask chosen automatically can differ from npm's on some inputs (the two score the
finder-like penalty slightly differently); every mask is a valid code, and the test checks the choice is one of the 8.

## Validation (2026-12-04)

- `tests/test_d31_phone_qr.py` (Python, 18 cases): the reference matrices, version 10's limit, hello with no sign-in
  and no-store, pair needs a sign-in, draws this server's own address with the server's words, refuses 10 kinds of
  wrong address, and accepts a `PUBLIC_ORIGINS` entry.
- `tests/test_d31_lazy_assets.py`: phone.js is versioned, compressed and stripped like the other lazy pages, and
  imported by settings.js, never app.js. `tests/test_d23_strip.py` lists it among the stripped bodies.
- `tests/d31_phone_qr.cjs` (headless Chrome): a start and Settings' draw never ask for phone.js; the press sends the
  page's origin and draws one square per dark module in a 4-module border; a 400 shows the server's words and draws
  nothing; inside the app's web view there is no button. On the base, the first test fails for the right reason (no
  button); the third passes there as well (it's a guard).
- Bytes (`scripts/perf-budget.py`): app.js unchanged; settings.js +98 served (6,135 -> 6,233), lazy; phone.js 864
  served, 700 Brotli (budgets 910 and 750).
- Family-promise gate on an image of this branch on the default tip 62095cb2, so the merge result
  (`clearstream-nas:team-phoneqr-379a-62095cb`), 19:00-19:06 UTC, load under 6:
  - promise 1 with production's flags on (deadline engine, greedy, race): PASS in Chrome (longest stop 0.0 s, 30.1 s
    buffered at the cut) and WebKit (0.0 s, 31.0 s);
  - promise 1 with the flags off: PASS in Chrome (0.0 s, 30.0 s) and WebKit (0.0 s, 31.7 s);
  - promise 6 (flags on): PASS on all four (player, tour, held, offline): no key changed nothing, and Back went
    somewhere every time.
  Evidence: `~/.local/state/clearstream/phoneqr-gate-62095cb/`. A first run, on an image of an older base by mistake,
  passed the same way (`phoneqr-gate/`).
- Python, in the CI image (`pytest-ffmpeg51.sh --ci`): the new file, `test_d31_lazy_assets.py`, `test_d23_strip.py`,
  `test_performance.py`, `test_security_fuzz.py` and `test_auth.py`, 106 passed. Node on the tip: `tests/*.cjs`
  1,921 of 1,924 in one parallel run. `d28_ui_responsive` passes on its own. `d31_settings_axe` (laptop and phone)
  fails the same way on the untouched default branch (waiting for a "Services" card), so it comes from before this
  change. TV web: 363 of 363.
