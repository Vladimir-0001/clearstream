# Web experience: round-2 fixes (2026-11-20)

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
