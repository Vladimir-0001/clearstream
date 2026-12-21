# Web experience

## Leaving a film while offline (day 41)

The last place on this screen can be ahead of the other screens. On web and TV, Back saves as usual.
If the exact exit point is still in local storage after 800 ms, show **Saved on this device** once in
the existing toast area. The delay keeps normal saves quiet. The message never appears over the film,
claims another device is ready or takes focus. If storage rejects the write or the point cannot be
read back, say nothing. A matching confirmation clears the message immediately. An older response
cannot clear a newer point.

While the page stays open, returning online retries that exit point with its original observation time.
On web, seeking outside the current stream saves the target immediately. Back before the replacement
stream loads uses that same stored target. Both clients combine reconnect events during a write into
one further attempt if it fails temporarily. Check the viewer and the exact stored value again before sending it. A late
401 from an old session cannot sign out the new viewer. A stale CSRF token cannot confirm a save.

Both players mark a checkpoint made without a server clock reading with `deviceTime` in the existing
local record. Before a delayed send, including a token retry, read server time again and subtract
the age of that checkpoint. If the read fails temporarily, keep the point for another attempt.
Stamping it with the time of reconnect could overwrite a later viewing on a different screen.
This assumes the device clock advances normally between saving and reconnecting, even if its
time is wrong.

The retry belongs to the last exit only. Another player, an account change or a different point in
storage retires the notice and its retry. The web app also keeps its sign-in recovery pass. On TV a
restart still relies on reopening the title to read a newer local point. If the server stops answering
while the device stays online, there may be no browser reconnect event. A toast is temporary and
doesn't guarantee a successful hand-off. The normal web and TV save intervals remain 5 s and 15 s.

### Who sends the last position

| Trigger | Web | TV |
| --- | --- | --- |
| Playing | Save locally each second and send every 5 s. | Save locally each second and send every 15 s. |
| Pause, seek, reload, end or Next | Force a write. An explicit seek target takes priority until the replacement stream has a frame. | Force a write. Behind a held PUT, keep only the newest pending point, including completion before Next. |
| Hide or suspend | Pagehide, freeze and the native bridge can send a keepalive past an older write. A failed seek can still be in memory. | Hiding the player forces a final save. |
| Back | Join a PUT for the identical pause or stalled seek. A changed position goes out immediately. | A matching successful pause satisfies Back. A different point waits for the pause or can go out on reconnect first. |
| Another title | Dismiss the notice and stop future retries. A keepalive already sent can settle. | Dismiss the notice and stop reconnects. The previous player still owes its first forced send if the viewer, sign-in and stored point match. |
| Reconnect | Retry only the last exit. Sign-in recovery separately scans up to 20 recent local points for this viewer. | Use the same pending point for the first send and any retry. A queued reconnect reads storage again before sending. |
| New sign-in | Reject old player work by viewer and session generation. Restoring the same page for the same viewer keeps the player and uses the refreshed CSRF token. Explicit logout forgets local points. | A session change cancels delayed sends and fences late authentication errors, including a return to the same account. |

**Save invariant.** A position is cleared as synced only after the server confirms that exact write
for that viewer and title. Match the sign-in, media ID, position, duration and observation time. A
different position sent in between invalidates an older confirmation, even if the viewer goes back
to the same second. A clock read, a token refresh and a dismissed notice do not confirm a PUT.

A permanent refusal (404, 422 or denied access) discards only the rejected observation, without
claiming sync. An explicit invalid-CSRF response leaves the point unconfirmed. On web the newest
page restore takes precedence over any earlier session request. A changed token for the same viewer
releases a waiting writer or retries the last stored exit if the rejection already arrived. On TV
the writer asks for the session itself. It retries once only with a different token for the same
viewer, after checking the sign-in, title and observation again. Network errors, 429 and 503 leave
the point eligible for retry. Storage failure leaves only a best-effort send, with no notice or
promise of later recovery.

On TV the current session object is also the credential version. Profile selection and API
requests read its one CSRF token. Only a request started with the current version can sign out
the viewer on a 401 or replace that version on a successful refresh. Refreshing credentials
keeps the playback generation. Changing accounts or signing out ends it.

The token belongs to the session. A retry belongs to a particular observation. A newer local
point can supersede the rejected write while the session read is pending. Keep the valid new
token for the next save, and retry the rejected point only if it still belongs to the active
player or the last eligible exit. A closed player's one forced send ends when its PUT starts.

### Reproducing the save races

Run the rendered Chrome checks from `clearstream-nas/` on the desktop with one browser at a time.

```sh
LANG=en_US.UTF-8 TZ=UTC node --test --test-concurrency=1 tests/d32_player_ui_browser.cjs tests/d39_tv_player_dpad_browser.cjs
```

The shared cases in `tests/exit_save_browser.js` close the actual players, delay an older save,
restore connectivity, switch accounts, replace a save from another tab, block storage and confirm quickly. They check focus, the
stored and retried position, visible feedback and page errors including console errors. The TV runs
in a browser with a simulated remote. No household display is needed.

The December 14 review reproduced five gaps on `1c8fb7b6` in eight rendered cases. On phone
(390×844 with touch) and desktop (1440×900), seek from 544 s to 100 s offline and press Back before
the replacement stream loads. The point stayed in storage without a notice or retry. On TV
(1920×1080), reconnect twice while holding the first retry, then return a 503. No second request went
out. Switch viewers before a delayed 401 and the new viewer lost their session. Return a 404 and the
same point went out again on the next reconnect. On all three screens, fail the first progress read,
set the device five minutes fast and reconnect after two minutes. A save one minute older than another
screen's looked four minutes newer.

The next review reproduced two more races on `ba139874`. Use the same failed read and fast clock.
On web, restore the network **before** Back with the seek still loading. A failed save of 544 s
could displace the failed seek to 100 s in memory. Only the latest observation can return to the
queue now. Back retries the stored seek through the same clock check as a reconnect. On TV, hold
the pause request, leave at 149 s, reconnect and let that exit sync. Then return a 503 for the pause.
The closed player used to send 149 s a second time using the device clock. Both paths now share
one exit record, which the first confirmation retires. The three rendered cases simulate the server
clamping future times on arrival. Each requires one correctly timed write, an empty local queue
and the newer remote point still at 77 s.

On `2760e2a6`, the stored-point checks lost six writes when the player had to rely on memory.
On phone and desktop, block storage, seek from 544 s to 100 s and let the seek PUT fail. Restore
connectivity before pressing Back. Repeat with storage available and a pagehide instead of Back.
Neither route retried the seek. A forced save now retries the latest pending observation even
when the replacement stream has no first frame. It checks the sign-in and any saved copy again.

On TV, hold a pause at 31 s. Block storage, move to 149 s, press Back and release the pause with
a 503. Or allow storage, advance into the last 25 s of a 1,320 s episode and choose Next episode.
Both lost their final write. The forced save queued behind the pause now gets one attempt for the
same sign-in, even without a reconnect record. A stored completion must still match before sending.
Switching away and signing back in as the original viewer cancels the old attempt. Run each case
with a known clock and with the first read missing. Only the latter needs another clock reading.
Blocked storage cannot survive a process exit and never earns a local-save notice.

On `4f5ca972`, all 20 cases in the shared delivery matrix failed. The harness checks the full
sequence of PUT positions before and after releasing a held response, plus local state, notices,
the refreshed request header and console errors. Reproduce with `--test-name-pattern="Delivery matrix"`
before the two filenames in the Chrome command above.

- Restore the page at 31 s with a new token for the same account, pause at 155 s and press Back.
  With storage available or blocked, the old player sent only 31. Both widths now send 31 then 155.
- On TV, hold the 31 s pause, leave at 149 s, open a different video, then return 503 for the pause.
  The old title used to lose its first send. It now sends 149 once. Stay at 31 s instead and a
  successful held pause is enough, even during a reconnect. The web test also blocks storage and
  fails the held pause, requiring a second 31 s attempt only after failure.
- Hold the 149 s exit PUT and signal online twice. Both players used to duplicate it. On web, return
  429 or 503 for the exit instead and hold the first retry. Only a failed retry earns the queued
  attempt. Return 404 for the first exit and wait through the toast delay. There must be no notice,
  local point or later retry.

Run the full Node check in the x86 CI image with the TV dependencies available.

```sh
env LC_ALL=en_US.UTF-8 LANG=en_US.UTF-8 TZ=UTC node --test --test-concurrency=2 \
  tests/*.cjs apps/desktop/test/*.test.js apps/tv-web/tests/*.test.js
```

### Merge desk notes from round 7 (`8544a11d`)

The desk confirmed the three web fixes. The TV recovered from a simple invalid token but failed
four timing cases. Run `node --test apps/tv-web/tests/session_refresh41.test.js` from `clearstream-nas/`
in the x86 CI image. The harness renders the whole TV app, drives the player and profile picker,
records request headers and positions, and fails on console errors.

1. Hold the initial media health request, leave at 149 s, refresh the token and confirm 149.
   Return 401 for the old request. It used to sign the viewer out. Home must stay signed in.
2. After the same successful save, choose the current person again and play the next episode.
   Its 52 s save used the old profile token. It must use the refreshed one.
3. Hold 31 s, choose Next at 149 s and fail 31 with 503. Reject the deferred 149 for invalid
   CSRF and open another title during refresh. The closed player sent 149 again. Require only
   31 then 149 and keep the unconfirmed point locally.
4. Reject the periodic save at 46 s. Advance to 47 s during the session read, then play to 61 s.
   The old code ignored the new token and sent 61 with the expired one. The next periodic save
   must use the new token on its first attempt.

Three more cases cover a newer point arriving before the first rejection, a late refresh trying
to replace the next episode's newer credential, and a session read returning 403. Only a refusal
of the playback write can retire it as rejected. All seven tests failed on the reviewed head and
passed on the round 8 fix.

### Merge desk notes from round 8 (`2e42ca98`)

On the TV, two token refreshes could overlap and the older reply could win. Hold a 31 s save,
choose Next at 149 s and reject the deferred 149 for an invalid token. Refresh A starts. The
next episode plays, and leaving it at 83 s is rejected too, so refresh B starts. A's reply
arrived first and installed its token. B's newer reply then lost to A's because B compared
against the token A had just installed. The exit retried with A's outdated token and 83 never
synced.

Every refresh now runs through `refreshToken()` in `apps/tv-web/www/js/app.js`, beside
`account()` and `api()`. A playback task calls it with `yield*` after an invalid-token 403.
One counter, `refreshes`, numbers each refresh and each new session generation.
`account()` and `forgetAccount()` take their `sessionGeneration` from it. A refresh installs
its answer only if no later refresh, sign-in, switch or sign-out has started since. A refresh
never changes the generation, so a running save still owns its viewer. A failed or refused
session read installs nothing and never rejects the save.

The server sends a username only with a signed-in session and its token. That rule lives in
`session_info` in `app/routers/auth.py`. A reply that matches the current username is
therefore signed in. The flush no longer checks `owns()` before refreshing, because every
generation change also replaces `me`. `credential === me` covers that case, and `current()`
checks again after the read. `forgetAccount()` now clears `username` itself, as it does in
Episodes (#625).

Two tests in `apps/tv-web/tests/session_refresh41.test.js` cover the race. In the first, the
older refresh answers first and only the newest token may be kept. It fails on round 8.
In the second, the older refresh answers last and cannot replace the newer token. It passes
on round 8 and guards the reverse order.

**Merge with Episodes.** Episodes' `newSession()` resets the library load, the profile
question, the title page's pending play and queued press, and the warm-up state. Keep all of
that. Also keep this branch's `clearExitSave()` call and its `sessionGeneration = ++refreshes`.
The shared helper was left out here because it cost 11 bytes over the TV budget.

### Round 9 validation on December 14

The desktop ran the full TV Node suite: 479 tests, 479 passed, none failed.
`session_refresh41` and `session41` passed 16 of 16. On round 8 (`2e42ca98`), `session_refresh41`
failed only the new test where the older refresh answers first, so that test fails before the
fix. No browser was used and no Python files changed.

The served TV script measured 39,690 bytes gzip and 35,729 bytes Brotli, against limits of
39,853 and 35,814. Both are below round 8's 39,695 and 35,750. The web `app.js` did not
change and still measures 171,170 and 143,013 bytes.

### Round 8 validation on December 14

The x86 CI image passed 465 TV and 1,913 web and desktop Node checks, plus 16 privacy and
budget checks. The image skips 12 TV and 540 other browser cases. The desktop browser remained
available for the desk's fresh playback gates. The previous Chrome results below belong to
round 7. No Python files changed.

The checkout and `clearstream-nas:d41-ui8-c048` both passed the gzip and Brotli budgets. The
served TV script measured 39,695 and 35,750 bytes respectively, with 64 bytes left under the
Brotli limit. Neither budget changed.

### Merge desk notes from round 6 (`17cf7945`)

The desk confirmed the three round 5 fixes and all 37 delivery cases. Four gaps remained.
Use `--test-name-pattern="Restore race"` before the Chrome filenames above. All 20 added cases
failed on the reviewed head, including the variants with blocked storage and a replaced session.

1. **Delayed web saves.** Fail the first clock read and run the device five minutes fast. Leave
   at 155 s during a restore or hold an invalid-token response across it. Another screen reaches
   77 s one minute later. Release the restore two minutes after exit. The old timestamp was three
   minutes ahead of arrival and four minutes ahead of the other screen. The server accepted 155.
   Every delayed writer now uses the same clock check. With one clock read, the original exit
   must precede the other screen by a minute and the server must keep 77.
2. **Overlapping restores.** Hold restore A, leave at 155 s, complete B for the same viewer, then
   fail A with 503. The old writer waited for A and sent nothing. B must release one fresh PUT
   before A settles, even when the browser refuses storage. A cannot replace B's identity.
3. **Early rejection.** Return an invalid-token 403 for 155 s before starting the restore.
   The old page kept only the local copy. Require the stale PUT and one fresh PUT, including
   with a fast device clock. A writer still busy on a restore handles its own retry.
4. **TV rejection.** Confirm 31 s, exit at 149 s, then reject the token. The TV used to clear
   149 as if access had been denied. Require one session read and one fresh 149 s attempt.
   A second rejection keeps the point. Change title, change accounts and return, or reply for
   a different viewer during the session read. None may send another PUT or clear 149.

### Round 7 validation on December 14

The two rendered Chrome files passed 102/102 with no page or console errors. Those include the
20 restore races, 37 delivery cases, 24 Back cases and 16 clock and recovery cases. The x86 CI
image passed all 2,371 runnable Node checks plus 16 privacy and budget tests. TV passed 470/470
across that image and desktop Chrome. Of 540 other browser cases skipped in the image, the 102
player cases ran on desktop. No Python files changed.

Both the checkout and the sandbox image passed the gzip and Brotli checks. The served web script
measured 171,170 bytes gzip and 143,013 Brotli. Only its Brotli limit rose, to 143,063 bytes.
TV keeps the resume key with the player and creates optional fields as needed. It measured 39,674
bytes gzip and 35,739 Brotli, leaving 75 bytes under the unchanged TV Brotli limit.

On `clearstream-nas:d41-ui7-c048` with both flags off and the catalog delayed 25 seconds,
regular Chrome reached the first frame 5.41 seconds after the press. Late Chrome timed out
waiting for the shared browser. Late WebKit was still waiting when the lead asked us to stop
and free the queue. Neither opened the page. The merge desk owns the fresh network-cut and
slow-catalog gates on the submitted head, including both flag settings.

### Merge desk notes from round 5 (`fe7d70f6`)

The desk confirmed the 404 handling and duplicate-send fixes. Its 20 cases failed on `4f5ca972`.
Desktop passed 8/8 and TV 4/4 on the reviewed head. The budget increases matched the measured
sizes. Three interleavings still lost progress.

1. **Browser restore.** Rotate the token and hold the session reply. Seek from 31 to 155 seconds
   and press Back. Both PUTs received 403 and the only local copy was cleared. The old test
   accepted the stale first header. The fixture now rejects that header. While the reply is held,
   require zero PUTs. A same-viewer reply releases just 155, even without storage. Another viewer
   must send nothing. Also rotate during the reconnect clock read and release an already-sent
   exit PUT with 403 on either side of the session reply.
2. **Returning to a prior position on TV.** Confirm 31, hold 149, return to 31, press Back,
   reconnect and confirm 149. The server received only 31 and 149, yet storage was empty.
   Require 31, 149, 31. This case passed on `4f5ca972` and regressed on `fe7d70f6`. An uninterrupted
   pause can satisfy Back only for the very same observation, including its timestamp.
3. **Changing title during a TV clock read.** Fail the initial progress GET. Hold the 31-second
   pause, leave at 149 and reconnect. Switch titles while the clock GET waits and release the
   pause with 503. The only requests were the 31-second PUT and the GET. The 149-second point
   stayed local. In either reply order the first send remains due until the PUT starts. Require
   one clock read and one 149-second PUT, and keep the checkpoint through the wait.

### Round 6 validation on December 14

Run the two Chrome files under “Reproducing the save races” and the sandbox commands in the
round 5 validation below. The final 37-case delivery matrix failed 36 cases on `4f5ca972` and 23
on `fe7d70f6`. The delayed restore, rejected header and clock-read checks failed on both old heads.
The return to 31 failed only on round 5. On both old heads the held pause and Back also carried
different timestamps. All 37 passed on the fix at their applicable widths. The complete rendered
player run passed 82/82 with no page or console errors, including the prior 24 Back and 16 recovery
cases. The focus assertion waits for the close handler to remove the player before sampling focus.

All 2,371 runnable Node checks and three privacy checks passed in the x86 CI image. The TV suite
passed 470/470 across the image (458) and desktop Chrome (12). The wider Chrome run passed
524/525. One search test timed out waiting for a missing poster's fallback after closing the player.
Its suite (`tests/d35_ui_pass_batch_a.cjs`) passed 8/8 unchanged in isolation. All 532 Chrome
skips in the CI image were covered on desktop. The default update at `a006d3ba` changed only
`docs/GET-AND-PLAY.md`. No Python files changed.

Web measured 171,128 bytes gzip
and 142,905 Brotli. TV measured 39,803 and 35,807. Both budgets passed in the checkout and
the built image. The TV Brotli limit stayed unchanged with 7 bytes remaining.

On `clearstream-nas:d41-ui6-c048` the first network-cut run passed in Chrome and WebKit, with
first frames at 0.55 and 2.11 s and no stops or spinner at the cut. All six slow-catalog starts
passed. Regular, late Chrome and late WebKit took 5.81, 15.44 and 14.47 s after the press with
flags on, and 4.92, 12.90 and 12.01 s with flags off. Four and five slow requests respectively
remained unanswered at capture end. The gate flagged host load above 8 on these runs.

### Round 5 validation on December 14

The x86 CI image passed all 2,371 runnable Node checks before and after merging `907665ed`.
The three privacy checks and the new opening-order test passed with the engine image's pinned
libtorrent. Ruff passed on both incoming Python files. Chrome on the desktop ran all 515 browser
cases skipped by that image. The 65 player checks passed together, including 24 Back cases, 16
clock and recovery races, and all 20 delivery cases. Of 544 additional checks including repeats,
541 passed together. The phone Home grain step measured 1.23 levels against 1.0. Both subtitle
checks in `tests/d30_r11_area12.cjs` hit the known timing failures ([KNOWN-FLAKES.md](KNOWN-FLAKES.md)).
The grain and keyboard checks passed unchanged in the smaller run. The subtitle timing check
failed again there and passed unchanged alone. Both served budgets passed with 50 B remaining per
encoding. Web measured 170,840 bytes gzip and 142,725 Brotli, TV 39,742 and 35,764.

The desktop sandbox used an isolated index and synthetic media. To repeat, build the checkout image
and run `scripts/sandbox/promises.sh --image IMAGE --only 1` with
`--deadline-engine --env CLEARSTREAM_RACE=true --env CLEARSTREAM_GREEDY=true`.
Run `--only 2 --slow-catalog 25` with those flags, then without the deadline engine and with both
flags false. The first run on `46598055` with these UI changes failed the Chrome startup limit
(3.13 s against 3 s, host load 25.84 before the test). The first save went out at 3.41 s. WebKit
passed at 1.66 s. After waiting for load to fall to 7.64, the same images passed at 0.69 s Chrome
and 0.79 s WebKit. Neither run stalled or showed a spinner at the cut. All six slow-catalog starts
passed. These timings describe individual sandbox runs and cannot predict production speeds.

On the merged base `907665ed`, the app image was identical and the opening engine image changed.
The first cut run started in 1.06 s Chrome and 2.31 s WebKit. WebKit passed. Chrome **failed** despite
zero playback stops. At 10.611 s the browser fired `waiting` with 26.89 s buffered and returned to
`playing` at 10.617 s. The gate counts the six-millisecond spinner even though its summary rounds to
0.0 s. A rendered replay on both the unmodified default and this PR toggled `is-loading` identically.
To reproduce the transition, play a muted clip, set the element clock to 9.109333 s with a buffered
range ending at 35.999022 s, dispatch `waiting` at ready state 2 and dispatch `playing` six milliseconds
later at state 4. The spinner class appears and clears on both. This PR leaves that behavior unchanged.
An unchanged repeat passed with no stalls or spinner and first frames at 0.59 s Chrome and 0.62 s WebKit.

With the merged engine, all six slow-catalog starts passed. Regular, late Chrome and late WebKit
took 6.15, 14.55 and 13.52 s from the press with flags on, and 5.13, 13.33 and 12.45 s with flags
off. Five and six slow requests respectively were still unanswered when capture ended.

### Beta reproduction notes, 2026-12-14

One desktop (1440×900) and one phone-width (390×844) private browser session on the desktop,
beta build `202cff1` over tailnet HTTPS, separate logins to the same throwaway viewer. No timing
benchmark. The beta downloader was off. No rights confirmation or download was attempted on beta.

- **Silent local save, fixed here.** Play a library film, block just the playback PUTs in the tab,
  pause and press Back. At both widths one local checkpoint remained with no message. Restore PUTs
  and fire the browser online event. The point stayed until reload. With normal connectivity, the
  phone resumed the desktop at 0:48 and desktop Home after refresh resumed the phone at 14:35.
- **Search misses the intended film.** Enter “Big Buck Bunny” and submit at either width. The three
  movie results omit the 2008 short even though `#/title/movie/tt1254207` opens it. Get & play on
  that sheet reached the first-use rights prompt at both widths. Desktop also logged three art 404s.
- **Already-open Home can look stale.** Leave the film’s sheet open over Home on desktop. Play past
  two minutes on the phone and close. Dismiss the desktop sheet and check Home before and after reload. The new Resume card appeared
  after reload in this run. Check refresh on return before changing polling.
- **Play can mean Resume.** Stop a long film at 0:48, then search the library on the other screen,
  open its title and press Play. The player says “Resumed at 0:48”. Keep the deliberate two-minute
  Home threshold separate from any change to the title button.
- **Ambiguous spoken names.** On desktop search “A Trip to the Moon”. The two 2021 cards visibly
  distinguish Musical and Drama but both buttons are named “A Trip to the Moon, 2021”.
- Settings opened from the account menu at both widths. The 390 px page had no horizontal overflow.

## Round-2 fixes (2026-11-20)

Purpose: what the web team changed in response to the round-2 live audit (`docs/AUDIT-2026-11-17-LIVE.md`,
round 2), and the rules that keep it that way. Code is in `app/static/app.js`, `styles.css` and `index.html`;
behaviour tests are in `tests/web_ux.cjs`.

## Rules

- **Members never see torrent internals.** Release names, groups, indexer/source names, seeders, match reasoning
  ("IMDb ID confirmed by the indexer"), per-source errors ("Bitmagnet: Took too long…"), the "How these were
  matched" diagnostics and the raw manual search are shown only when `state.admin`. Members see the catalog title,
  the quality (`member_label`, from catalog's "Member-safe release label" contract), the size and the plain
  availability word (`availability.label`).
  - Library copies in the title sheet ("Availability") are named by the catalog title (+ "copy 2" when there are
    several), with the quality read from the file name (`fileQuality`) and the size; the file name is admin-only.
  - Words like seed, share, indexes and Cinemeta/Stremio are not used in member copy. The server's legal notice
    (which mentions them) is shown only to the administrator; members get `MEMBER_NOTICE`.
- **Buttons say what they do.** A title or episode that is not in the library offers **Get & play** (it downloads
  first), with the expected wait under the hero button (`getWait`: from the best version's availability, "about a
  minute" / "1–3 minutes" / "may take a while"). The release-confirm Download shows "Adding…", then
  "Still working…", and says "That's already in your downloads" when the server joined an existing download.
  Connections search results that are already downloading show "In downloads" instead of Download.
- **Sign-in pauses belong to an account.** security's "Sign-in error fields" contract: a 401 carries `tries_left`,
  a 429 `retry_after` and `reason`. At ≤2 tries left the form warns. A `reason: "address"|"account"` pause holds only
  the username it was issued for (typing another clears it; going back resumes the countdown, also after a reload,
  via `sessionStorage`); `reason: "rate"` is per address and holds every username. Needs `error.body` from `api()`
  (frontend-perf).
- **Navigation keeps your place.** Each page history entry gets an id in `history.state`; its scroll offset is kept
  in `sessionStorage`, so Back and reload return to it once the page is tall enough (`restoreScroll`, up to 8 s,
  cancelled if you scroll). A new entry (a nav click) starts at the top. `history.scrollRestoration = "manual"`.
  Browse also keeps how many cards the entry showed, and Back/reload draws them all again first (round 5b, below).
- **Routes.** `#/settings`, `#/tv`, `#/shows`, `#/my-list`… are aliases (`ROUTE_ALIASES`). A member opening an
  admin page lands on Home with the toast "That page is for the administrator."
- **Home.** A "Ready to watch" row (library titles not in Continue watching) follows the first picks row, and every
  Home card gets the "In library" badge. `ownedTitles()` reads every library page (up to 2,000 titles), not the
  first 100.
- **Keyboard.** A card row is one Tab stop: ←/→, Home and End move between cards; Delete (or the menu key /
  Shift+F10) opens the card's "Not interested" / "Hide" action. The per-card × and ⋯ are not Tab stops. Esc in the
  search box closes suggestions, and a second Esc leaves search for the page it started from.
- **Touch.** Under `pointer: coarse` the nav links, logo, "See all", "New picks", hero "Not interested" and account
  buttons are at least 44 px. Toast buttons belong to frontend-perf (asked on the board).
- **Phone landscape** (`max-height: 500px` and landscape): the title sheet is full screen with a 52 px bar and a
  hero only as tall as its headline, so the action row is visible.
- **Same-name titles.** Cards and typeahead rows show catalog's `disambiguator` when present; the sheet header shows
  the synopsis's first sentence (a one-sentence synopsis is then not repeated in the body).
- **Step-up.** security's "Step-up re-authentication": a 403 with `X-Reauth-Required` makes `api()` open
  `reauthPrompt()` (one password field, "Confirm"), POST `/api/auth/reauth`, and retry the request once; Cancel
  leaves the action undone and the 403 reaches the caller. A plain 403 never prompts. (frontend-perf agreed to the
  hook in `api()`.)
- **Dates.** One locale: the viewer's. `fmtAgo` (relative, then a date) and `fmtDay` (air dates: Today, Yesterday,
  "3 days ago", "In 2 days", then a UTC calendar date). No hard-coded `en-GB`.
- **Library copy.** "Download status is unavailable" no longer overlaps the count; stat labels align at the top;
  "37 files" for a 32-episode show reads "37 files, incl. 5 extra copies of episodes you have"; Filters looks
  pressed when open.
- **Connections health** uses catalog's "Source health status": Working / Working, but slow / Having trouble /
  Not answering / "Not checked since restart" (replaces "Not used yet").
- **Local index first** ([LOCAL-INDEX.md](LOCAL-INDEX.md), 2026-11-20). A mouse dwell or keyboard focus on a card
  asks the NAS's local index for that title (`warmReleases(…, { prefetch: true })`: never a public source), so the
  chooser and Get & play are ready when the sheet opens.
  - While the public sources top up the local answer, the chooser says "More versions may still appear." and
    updates in place. When they weren't needed, a **More versions** button asks them.
  - Get & play: the first-time rights question names the version it will fetch ("You’ll get: Full HD 1080p ·
    Blu-ray · 2.1 GB") when the answer is `confident`, and offers **Choose another version**. That makes it the one
    confirm. While the copy is fetched, the player says "Getting Full HD 1080p · Blu-ray…" and offers **Choose a
    different version**.
  - The chooser's Download dialog keeps the rights box. It starts ticked once this account attested on this device,
    the same memory as Get & play's question.
  - Connections lists the local index as "Local index, asked first", with health and no Remove. Typed searches
    (manual search, Connections search) show local results at once and add the public ones in place.

## Validation (2026-11-20)

- `tests/web_ux.cjs`: 22 tests (sign-in copy and per-username pauses, member labels, Get & play wait, routes,
  scroll restore, owned-title paging, Ready row, row keyboard, touch CSS, Library copy, duplicate check, health copy, step-up retry, no "null" in the sheet).
- Playwright against the streaming team's sandbox (copy of production data) with this checkout's app.js/CSS
  injected, 1440 px and 390 px, member (session `admin:false`) and admin, plus 844×390 landscape:
  no page errors; member chooser text contains none of YTS/1337x/Bitmagnet/seeder/IMDb/BluRay/x264/group names
  (admin sees all); landscape action row at y=152 of 390; Library scroll 1500 → Movies → Back = 1500, reload = 1534;
  7 arrow presses reach the 8th card and Tab leaves the row; `#/settings` → Settings; member `#/accounts` → Home
  with the administrator toast.

## Round 5b (2026-11-21): QA of production d100c7c

Code in `app/static/app.js` (Browse, artwork control) and `apps/tv-web/www/js/app.js`; tests in
`tests/web_r5_ux.cjs` (14).

- **Back/reload to a deep Browse grid.** QA: #/movies scrolled to ~240 cards (scrollY 8141), Home, Back: the page sat
  at the top with 96 cards for ~10 s, then `restoreScroll`'s 8 s budget ran out and it jumped to the end of what had
  loaded (3222). Cause: `route()` reset `skip: 0` and loaded page 0 only, so the offset never existed in time.
  - `loadBrowse` stores the number of cards shown per history entry in `sessionStorage`
    (`clearstream.browse.<entry>`, beside `clearstream.scroll.<entry>`; try/catch, nothing stored for the sheet's or
    player's entry, capped at 240). `route()` passes it as `loadBrowse({ restore })` when the entry was scrolled.
  - With `restore`, every page up to that count is asked for **at once** (`cachedApi`, so pages still in the 5-minute
    client cache answer immediately; the server answers each from its own page cache) and merged in order, then the
    grid is drawn once. A page that fails ends the grid there and Show more carries on from it; a superseded load
    (another genre, another route) is dropped, as before.
  - Kept raw `scrollY` rather than a card anchor: with all cards back the offset is exact at the same width, and
    `restoreScroll` already clamps.
  - A fresh visit (a nav click, a new entry) still asks page 0 only. Back from the title sheet doesn't reach this code
    (same page key), so it is unchanged.
  - Replay of QA's repro (test, virtual clock, 300 ms per answer, 33.9 px of page per card): before, page 0 only,
    scroll lands at **814 after 8,000 ms**; after, ten parallel requests, it lands at **8141 after 300 ms**.
- **Artwork control focus and on-screen cards.** After "Poster is wrong", `markArtwork` → `renderTitle` replaced the
  button and focus fell to `<body>`. The buttons now carry `data-part`; after the redraw (in the reopened control, or
  in place when the sheet has closed) the button for the same part is focused ("Show the poster again"). A poster
  mark also redraws the `.card` already on screen for that title (Browse, Home rows, My List; matched by kind and id
  through `card._title`): the placeholder, or the image again from the refreshed title, keeping its "Series"/"In
  library" badges (`markCardPosters`). With no fresh title to show again, the card is left alone. Backdrop marks
  don't touch cards (the Home hero is redrawn on Home's next load, as before).
- **TV app console noise.** The TV app itself never logged the 428s; the red lines are Chromium's own "Failed to
  load resource … 428" for every non-2xx `fetch`, one per poll (3 s) for up to 10 minutes, so about 200 per sign-in.
  No client code can silence that, so the poll now asks for the quiet answer: `devicePollPost` sends
  `{device_code, quiet_pending: true}`, and `pollDeviceLogin` treats a 200 `{status: "pending"}` exactly like a 428
  (it already waited on any 200 without `authenticated`). **This needs one change in `app/routers/auth.py`
  (security's)**: in `device_poll`, when `exc.status == 428` and the request had `quiet_pending`, answer
  `JSONResponse({"status": "pending"}, status_code=200)`. Until then the server ignores the field (pydantic's default
  `extra="ignore"`, checked) and keeps answering 428, so nothing breaks.

## Not done / next

- `quiet_pending` on the server's device poll (security, above).
- Restore a deep Browse grid in a real browser against the sandbox: the replay is a model of `restoreScroll` and
  `loadBrowse`, not a Playwright run.
- Completion plan `downloads[i].alternatives` (catalog) are not offered yet; notes and warnings are.
- Toast Dismiss/Undo tap targets (frontend-perf).
- Applied for frontend-perf: `openTitle` opens an empty sheet then fills it; one `.title-art` per open (high fetch
  priority for a linked title); dialog close refocuses without scrolling; a cached hero skips its fade. The Hero
  placeholder height / fade CSS is frontend-perf's.
- Play-preparing backdrop size (forwarded to player).
