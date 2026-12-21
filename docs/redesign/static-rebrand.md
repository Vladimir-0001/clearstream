# Static · display name

The product is **Static**. The [promise](../PRODUCT.md) is unchanged. The name fits
the fine grain already present over the artwork.

Web, the installed web app, TV, Roku, Android, the Expo shell and desktop now use
Static in their labels and messages. The same name appears in setup, device approval,
updates, server errors, the support pages and phone notifications. A linked TV is
identified by its platform, such as LG TV. The server translates known historical
device labels for display and leaves user-provided names alone.

## Upgrade compatibility

- Keep Android packages, iOS bundle ID, Tizen and webOS IDs, Roku registry and channel,
  Expo slug and update project, web manifest ID, URL schemes and Android bridge names.
- Keep Electron's product and process names, app ID, profile path, executable,
  installer filenames and shortcut identity. Some OS-managed surfaces can still
  show Clearstream. The window, About panel and update prompts use Static.
- Keep the hello response, clients sent at sign-in, user agents, headers, report keys,
  cookies, browser storage, worker caches, environment variables, service and image
  names, filenames, log prefixes, privacy keys and repository URLs. Both the mobile
  fallback and the deployment probe recognize either generation of the page title.

Ship through the usual server and app releases. Installed clients pick up packaged
labels on their next upgrade. No data migration, reinstall, store listing or
repository rename is part of this change. The original image assets remain until
the separate identity change. The palette stays as shipped.

## Verification

From the project directory run `python -m pytest tests/test_static_name.py
tests/test_auth.py tests/test_device_signin.py tests/test_deploy_canary.py` and
`python scripts/perf-budget.py` with Brotli installed. The manifest checks pair the
new names with the existing install IDs. The device checks cover an existing session
and approval by TV model. The merge desk runs the browser checks.

The name change passed 201 desktop, web and targeted TV Node tests, 64 mobile
tests, 369 offline Roku checks and 478 Android unit tests with one skipped. Python
passed the 694-case selection after rerunning the helper with a shorter temporary
socket path, plus the new manifest and compatibility checks. Ruff and the web and
TV gzip and Brotli budgets passed without cap changes.

### Round 2 · Accounts activity

The iPhone sign-in test reproduced a stale name in Accounts while Devices
already showed Static. Activity now formats only the display title of an app
sign-in. The test compares that title with Devices and verifies that the audit
target and stored session client still match their original value. The private
Expo directory card also reads **Static for iPhone** and keeps its existing key.

### Round 3 · TV episode packs

After merging cf7ce385, the name change in the pack message alone took
TV `core.js` from 20,329 to 20,455 Brotli bytes. The shorter message keeps
both the reason and the next step. “This episode is only in a pack. Choose
it in Static on your phone.” No selection or download logic changed.

Run `node --test apps/tv-web/tests/getplay27.test.js` to exercise a pack-only
answer on the TV title page. The test checks the displayed message, focus on
Get & play, no download request and no console error. The 24 targeted Node
and 94 Python checks passed. Running `python3 scripts/perf-budget.py` in
`clearstream-nas:release-cf7ce38` passed for this branch and together with
the Off Air identity. TV `core.js` measured 22,009 of 22,023 gzip bytes and
20,368 of 20,391 Brotli bytes in both configurations.
