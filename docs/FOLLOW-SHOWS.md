# Follow a show

Follow a series and its new episodes download to the NAS by themselves, in the quality you chose. They show up as
**New** on Home and on the show's page. This is the Sonarr idea built on Clearstream's own release picker and
download path. It downloads only what you have the right to download: following records that acknowledgement.

Code: `app/follow.py` (service), `app/routers/follow.py` (API), the "following shows" section of
`app/static/app.js`, and styles at the end of `app/static/styles.css`. Tests: `tests/test_follow.py` and
`tests/follow_state.cjs`.

## What the owner sees

- **Follow** on every TV show's page, next to My List. The first follow on a device asks once ("Follow
  “X”? New episodes download to your NAS by themselves… Only follow shows you have the right to download and
  share"). It uses the same device memory as the first-Play rights prompt, so after that it is one tap. The button
  then reads **Following** with a filled aqua bell.
- **Following** opens a small sheet: quality (720p, 1080p, 4K), largest file per episode (any size, or 1, 2, 4,
  8 GB), **Get N missing episodes**, and **Unfollow**. Changes save as you make them.
- **Episode list** of a followed show. These labels replace the plain library status:
  - *New*: in the library since the follow and not started by this account.
  - *Downloading soon*: aired after the follow (or wanted by "Get missing") and not yet downloading.
  - *No copy yet · trying again at 14:00*: searched, nothing acceptable found; the next retry time.
  - *Removed · won't download again*: the follow's download was removed in Downloads, or the file was deleted.
  - *Downloads when it airs*: not aired yet.
  - Episodes that are downloading keep their live download label. The season summary adds "N new".
- **Home → New episodes**: a row right after Continue watching with one card per followed show that has episodes
  that arrived since the follow, in the last 30 days, and that this account hasn't started (more than 5 s watched):
  "6 new episodes · S1 E3–E8", or "S1 E3 · Title" for one. A tap opens the show's sheet on its first new episode.
  A show already in Continue watching is not a card here; its Continue card says "N new" (UI.md "Day 32: New
  episodes, one card per show"). Starting an episode removes it from the count.
- **Settings → Auto-get shows** (was "Followed shows"; the family's word for following is "Auto-get" since UI round
  10, and every message says it since round 12, UI.md "Round 12"; the card is drawn by settings.js): every followed show with what is happening ("2 new · 1 downloading · 1 waiting
  for a copy · since 10 Jan 2025"), quality and size controls, and "Stop auto-get" (with Undo). The name opens the show.

## How it decides what to download

Every 30 minutes (`INTERVAL`), and right after a follow or a "Get missing", the service:

1. **Tends its downloads** (every 60 s while any are in flight). A follow download that finished is marked
   `done` and a library scan is requested, so the episode shows up at once. One that is gone from qBittorrent
   becomes `removed`. One of its own with under 2 % progress after 2 days (`STALL_AFTER`) is deleted with its
   files, and the release is remembered in `skip` so the next try picks a different copy.
2. **Reads each followed show** from the catalog (`entertainment.detail`, the cached Cinemeta metadata) and asks
   `watch.availability` + `library.episode_inventory` which episodes are ready, downloading or missing. These
   are the same functions the show page uses, so the page and the service never disagree. If qBittorrent cannot
   be reached, the show is skipped for that pass, because nothing would stop it adding duplicates.
3. **Picks what is wanted**: aired, missing episodes (season > 0) that aired on or after the **UTC day** of the
   follow. After **Get missing episodes** (`backfill`), all aired missing episodes. Unknown air dates are never
   wanted, the same as the "missing" count elsewhere. Episodes airing after a follow are queued before any
   back-catalog, across all shows.
4. **Searches and adds** through the existing path: `state.releases.find(title, season, episode)`, then
   `routers.torrents.add_result` (sequential download, joins an existing torrent instead of adding a duplicate)
   and `record_submission(kind="follow")`, so Downloads, "Added by" and the activity log attribute it to the
   following account.
5. **Season packs for back-catalog.** In a backfill, a season whose episodes have all aired and none of which is
   in the library is first looked up as one season pack (`find(title, season, None)`, `packs`). If no acceptable
   pack exists, it goes episode by episode. A multi-episode release marks every episode it covers.

### Quality choice (`pick_release`)

The release picker (`releases.group`) already groups verified releases by tier, each tier ordered by watchable
language, sharing and size. The follow picks:

- the preferred tier first, then the picker's usual order (`RESOLUTION_PREFERENCE`: 1080p, 720p, SD, unknown).
  4K only when 4K is the preference: a 4K episode is often 5–10 GB;
- within a tier, the first release that has a link, is well shared (`readyahead.WELL_SHARED`: fast/good), isn't
  a different year (maybe a remake), is in English or the show's original language, fits the size cap (per
  episode, times the number of episodes for a pack), and isn't one that stalled before.

These are the same eligibility rules as ready-ahead (`readyahead.best_release`), plus the preference and cap.

### Limits and back-off

| Limit | Value | Why |
|---|---|---|
| Follow downloads in flight | 2 (`MAX_ACTIVE`), all accounts | Leaves qBittorrent's other slots for Play and manual downloads |
| Lookups per pass | 6 (`SEARCHES_PER_RUN`) | A big backfill must not hammer the indexers |
| Free space | `min_free_bytes` + 20 GB (`readyahead.RESERVE_BYTES`) | Same reserve as ready-ahead |
| No acceptable copy | retry after 1, 3, 6, 12 h, then every 24 h (`BACKOFF`) | New episodes appear on indexers within hours |
| Removed in Downloads / file deleted | never fetched again automatically | Removing it was a choice; no download loops |
| Stalled own download | deleted after 2 days, then another copy | A dead torrent must not hold a slot forever |

**Get missing episodes** clears `waiting`, `removed` and `done` history for that show (not downloads in flight),
because it is an explicit request.

When several accounts follow the same show, the earliest follow's quality applies, and the episodes are shared
like everything else in the library. Unfollowing stops new downloads for that account. Downloads already started
keep going.

## Smart Auto-get (day 32): what exists, and what it learns

**The map, before the change.** Three things get episodes onto the NAS without a press, each per account and each
by a different trigger:

| What | Trigger | Per account? | Gets |
|---|---|---|---|
| Auto-get (`follow.py`, `user_follows`, `follow_grabs`) | the person pressed **Auto-get** on a show | yes (the follow); the grab rows are shared by title | episodes aired after the follow, or all aired ones after "Get missing"; season packs only in a backfill |
| Ready-ahead (`readyahead.py`) | the person played an episode or opened a title | yes (its own consent and cap) | the opening of the *next* episode, held paused, so Play starts at once |
| Get & play (`routers/torrents`, Riptide) | a press on a title or episode | the audit row names the account | exactly what was pressed |

None of them reads a person's *progress*: someone who has finished a season and a half of a show they never
followed gets only the next episode's opening. Smart Auto-get is that missing half. It is not a new downloader:
it decides what to ask for and hands it to Auto-get's own `_context`/`_search`/`_grab`, so VPN, legality, quality,
the picker's filters and the stall repair are the ones above. `_context` also resumes a paused ready-ahead opening
that a follow *wants* (and `title_hashes` is household-wide), so smart Auto-get hands it a pseudo-follow that wants
nothing (`backfill` 0, `created_at` in 2096): another account's opening is never resumed, taken over or recorded as a
queued grab, and nothing is written before `_fetch`'s guards (desk review of #452, B2).

**What it learns (`app/smartget.py`, per account, never shared).** From `user_playback`, which is already stored
per account and already wiped by `delete_user`:

- An episode is *finished* when watched to the end (95 %, `playback.FINISHED_AT`) or when a later episode was started.
- **Into** a show: 3 or more episodes finished in the last 30 days, or more than half of a season.
- **Committed**: a whole season finished and into the next.
- **Nothing** when the show has not been watched for 30 days (abandoned), when the account marked it "Not
  interested", or when it turned "Auto-get as I watch" off for the show or for itself (Settings).

**What it gets.** Into: the next 2 unwatched aired episodes, and, once 2 or fewer are left of the season, the next
season. Committed: the rest of the season and the next season, as one season pack when none of it is on the NAS
(an episode at a time otherwise). The furthest episode reached is remembered (`user_smart.mark_*`), so deleting a
watched file never brings it back.

**Guards (each tested, and each test fails with its guard removed).** Disk: the same floor as ready-ahead
(`min_free_bytes` plus its reserve) plus what downloads in flight still have to write (qBittorrent's unfinished,
not-stopped ones, read once a pass, and the paused openings ready-ahead has primed) plus the copy's own size (a copy whose size is unknown reserves the
show's `max_bytes`, 6 GB by default, for every episode it covers, and is skipped when that does not fit), and each grab's size is added to that for the rest of the
pass, so two packs in one pass cannot both pass. At most 2 follow downloads in flight. Per account `per_night` grabs
(default 6, administrator's cap 0-20) in a night (20 hours) and 4 per show (a season pack is one). A season pack, any
copy over 2 GB (`BIG_BYTES`), or a copy whose size the indexer does not say, only in the caretaker's *learned* quiet hours (or the ones the administrator set); until
they are learned, only the next single episode of normal size. Never an episode that is on the NAS, downloading, removed
by hand (the follow's `removed`) or backing off. An account at its night's cap is not looked at again until its oldest
grab leaves the night (`_capped`), and the accounts take turns going first (the order moves along each pass), so the
first one does not always meet the shared limits first.

**Consent (the lead's decisions on the reviews of #452).** The household switch is on by default (the owner asked for
the feature). Per account, **no row means off**, and only two things count: the account's own standing yes
(`smart_accounts.enabled`, from the sheet's one question or Settings), or a show-only opt-in (`user_smart.chosen`,
from that show's own tick, which asks for the rights). A ready-ahead yes does **not** count, and neither does an old
Auto-get follow (Auto-get's yes is per show). A show's tick opts in *that show only*: a second show stays off until it
is ticked too, and an account-wide yes comes only from the sheet's question or the Settings switch. Turning the
account's own switch off also clears its show opt-ins. The account's own "no" is recorded and the question does not
come back. The series sheet asks each account **once**: "Auto-get the shows you watch?" and, under it, "Gets what comes next, overnight. Only for shows you have the right to download." with **Yes** / **Not now**. Settings
→ Auto-get shows has the account's own switch ("Auto-get the shows I watch"), as well as each show's. Turning a show
or the account off works even while the catalog is down (no 404). Consent is re-read at the top of each account's
pass **and again just before every download is started**, so a "no" said mid-pass stops the next grab. Downloads
already started keep running: they are ordinary downloads, and the person can remove them in Downloads (the sheet
and the question say so plainly).

**Control and words.** The administrator's switch and nightly cap are in Settings, "Smart Auto-get" (on by default;
`GET/PUT /api/admin/smart-get`, logged). On a series sheet: **Auto-get as I watch** ("Also gets the next episodes, and the next season near its end. Only for you."), with one true line under it when something
was fetched or is on its way: "Season 3 is ready, since you’re watching" / "Getting the next episode, since you’re
watching". The line is the server's (`/api/smart-get/{id}`) and says nothing it has not done: it claims only what smart
Auto-get itself fetched for *this* account (`smart_grabs`, kept 30 days), never a download someone else started. A show
marked "Not interested" says "You marked this show Not interested, so it stays off." instead of unticking silently. The Auto-get button's
own explanatory line is unchanged: it describes the follow only, and the smart row explains itself. Day 33 (real-person
user team): the two controls had two names on one sheet ("Auto-get" and "Keep this show ready"). PRODUCT.md's rule is one
clear control, so they keep their two jobs under one word: the button is **Auto-get** (new episodes when they air), the
tick is **Auto-get as I watch** (what comes next, while you watch), and the question and the Settings switch say
"Auto-get the shows …". Consent is unchanged (the follow is not a yes; a show's tick opts in that show only).

**Storage.** `smart_accounts(username, enabled, decided_at)`: the account's one yes or "Not now";
`user_smart(username, title_id, enabled, level, mark_s, mark_e, next_s, next_e, line_season, seen_at)`: one row per
account and show; `smart_grabs(username, title_id, season, episodes, first_episode, info_hash, created_at)`: what the
night counted and what the sheet's line may claim. All three are in `privacy_manifest.py` and removed by
`security.delete_user`.
An account's follow and "Auto-get as I watch" never touch another account's rows; the shared `follow_grabs` rows
are the follow service's, as before.

**API.**

| Route | What |
|---|---|
| `GET /api/smart-get` | `{on, asked, available}`: this account's standing yes, whether it was asked, the household switch |
| `PUT /api/smart-get` | `{"on": bool, "attest_rights": bool}`: the account's yes (needs `attest_rights`, else 422) or "Not now" / off |
| `GET /api/smart-get/{imdb id}` | `{available, account, asked, on, line, note}` for this account and show |
| `PUT /api/smart-get/{imdb id}` | `{"on": bool, "attest_rights": bool}`; switching on with no standing yes and no attest is 422 (with it, the show alone is opted in, `chosen`; the account's yes comes only from `PUT /api/smart-get`); switching off is stored even when the catalog is down; a film or an unknown id is 404 and stores nothing |
| `GET/PUT /api/admin/smart-get` | administrator only: `{enabled, per_night}` |

**Validation (2026-12-06; review round the same day).** `tests/test_smartget.py` (47 tests): the signal and plan
rules as pure functions, then the service with the follow service's own fakes: into gets the next episodes, a season's
last two bring the next season, committed gets the rest plus a season pack, the consent rules (no row is off; an old
follow is no yes; ready-ahead's yes is no yes; a show's tick opts in that show only and a second show stays off; the
account's own no wins and clears the opt-ins; "Not now" is asked once; a film stores nothing; off works with the catalog
down; consent re-checked before each grab), unknown size = big and reserved (for a season pack, for every episode it covers), primed ready-ahead bytes counted, a
second account's shows filling `MAX_SHOWS` cannot crowd out the first's, raising the nightly cap lifts the skip, abandoned/"Not interested"/off stop it, the administrator's switch and cap, the show cap, the disk floor with
in-flight bytes and within one pass, the in-flight limit, the learned-quiet rule and big copies, no duplicates, a removed
episode is not fetched again, another account's paused opening is never resumed, the account at its cap is skipped, the
accounts rotate, the mark never moves back, the sheet and season lines claim only what was fetched, one account's shows
stay its own, `delete_user` removes the rows. The review's four "passing without their guard" tests were rebuilt
(the fixture no longer lifts `MAX_ACTIVE` or ignores the bytes of the free-space check; the removed-episode test empties
qBittorrent so only the `removed` row blocks; the scoping test gives the other account a yes and one episode of the
same file). Each guard was removed in turn and its test failed (round 3 added 16 more probes, all caught, among them the
pre-grab consent re-check, the unknown-size reserve, the primed ready-ahead bytes and `_recent_rows`'s `username` filter,
which round 2 could not catch and a second account's shows filling `MAX_SHOWS` now does). `tests/d32_smart_sheet_browser.cjs`
(10 tests, real Chrome at 390 px): the row, the line, the once-only question with Yes / Not now, Cancel and "Turn on", the
"Not interested" note, Settings' own switch, the row gone when unavailable or on an error, nothing shifts when it arrives,
the administrator's switch and nightly share (0 to 20), Settings' two smart panels arriving late, off or failing without moving the Library health panel below them (round 5), no console errors. Nothing was downloaded for real; the
sandbox's fake qBittorrent and indexer carry the tests.

**Limits and next.** A season's last episode is judged from the catalog's air dates (a day, as above), so a show whose
catalog lists an unaired season gets nothing for it until it airs. One quality per show (the account's own
Auto-get choice, else its latest follow's, else 1080p). A single-episode release is not upgraded to a pack later.
Not deployed: it needs the normal guarded release. Next: a "ready for you" Home line for what it fetched, and a
household-wide cap of grabs a night if several people watch at once.

## Storage

Two tables in `app/db.py`, created on startup (`CREATE TABLE IF NOT EXISTS`, the project's migration style):

- `user_follows(username, title_id, title, poster, quality, max_bytes, backfill, created_at)`: one row per
  account and show. `created_at` is the follow time and stays when the quality changes.
- `follow_grabs(title_id, season, episode, state, info_hash, release_key, release_title, username, attempts,
  next_try, skip, created_at, updated_at)`: one row per episode the service acted on, shared across accounts.
  `state` is `queued` | `waiting` | `done` | `removed`.

"New" is not stored. It is computed from the library: a matched episode file whose `mtime` is after the follow
and within 30 days, that isn't part of an unfinished torrent, and that has no saved position over 5 s for this
account. Episodes you download yourself after following count too.

Ready-ahead interplay: if ready-ahead has primed (paused after a few minutes) an episode the follow wants, the
follow resumes it and claims it (`ReadyAhead.played`), so it finishes instead of staying paused.

## API

All routes need a session. Writes also need `X-CSRF-Token`.

| Route | What |
|---|---|
| `GET /api/follows` | This account's follows with counts (`queued`, `waiting`, `done`, `removed`) |
| `GET /api/follows/new` | Unstarted new episodes (newest arrival first, at most 30). `?group=show`: Home's row, one entry per show with `count`, the first episode to watch, `words` and `in_continue` |
| `GET /api/follows/{imdb id}` | `{"following": false}`, or the follow, the episode rows (`grabs`) and `new` |
| `PUT /api/follows/{imdb id}` | Follow or change: `{"quality": "720"\|"1080"\|"2160", "max_bytes": int\|null, "attest_rights": bool}`. A new follow needs `attest_rights: true` (422 otherwise) |
| `POST /api/follows/{imdb id}/missing` | Turn on "Get missing episodes" (404 if not followed) |
| `DELETE /api/follows/{imdb id}` | Unfollow (204) |

## Setup

Nothing to configure. The service starts with the app (`app/main.py` lifespan, next to ready-ahead) and stays
idle until someone follows a show. It needs a connected index (Connections) and qBittorrent, like Play.

## Validation (2026-11-16)

- `tests/test_follow.py` (12 tests, fake qBittorrent, stubbed catalog and search). They cover: the rights
  acknowledgement and CSRF; only post-follow episodes; preferred quality, then the size cap, then the fallback;
  4K only when asked; poorly shared, other-year and foreign-language copies are refused; library and downloading
  episodes are skipped; the 2-download limit, then the next one after one finishes; back-off and retry; a
  removed download isn't fetched again until "Get missing"; season packs in a backfill; a stalled copy is
  replaced by another; New episodes until started; unfollow.
- `tests/follow_state.cjs` (10 tests): the episode-list labels.
- Full suite: 387 pytest tests pass, 82 node tests pass, `ruff check app tests` clean. `mypy app` reports no
  errors in the new files (the 57 existing errors elsewhere are unchanged).
- Headless Chrome (Playwright) at 1440×900 and 390×844 against a local server with a fake qBittorrent and live
  Cinemeta metadata, seeded with followed shows (Hallowmark, The Bear, Andor), library files, a download in
  flight, a waiting, a removed and a done episode. Checked: the Home row, the Settings list, the title page,
  the episode labels, the Following sheet and the first-follow prompt. A scripted click-through covered: follow,
  change quality and size (saved), Get missing (backfill on), the episode labels, unfollow, follow again, and
  unfollow + Undo in Settings. No page errors.

## Known limitations

- **Air dates are days.** Cinemeta gives a date, not a time. An episode counts as aired from 00:00 UTC on that
  day, and a follow covers episodes from its UTC day. The first searches for a new episode often find nothing,
  and the back-off handles that (retry after 1 h, 3 h, …).
- **Catalog freshness.** Episode lists come from the cached catalog (refreshed daily, served stale while
  refreshing). A newly announced episode can take up to a day to appear.
- **One quality per show.** With several followers, the earliest follow's choice wins.
- **No release-group or codec preferences**, no upgrade of an existing copy to a better one, and no per-episode
  manual "search again" for a removed episode other than "Get missing episodes" for the whole show.
- **Not deployed.** This change was validated locally only. Production needs the normal guarded release
  ([OPERATIONS.md](OPERATIONS.md)).

## Next steps

- On deploy: confirm on the NAS that a real airing episode is picked up within a pass, and check
  the Downloads attribution ("Added by").
- A Home badge or push notification when a new episode arrives (the iPhone shell could show it).
- Upgrades: replace a 720p copy when the preferred 1080p appears later.
- Optional per-show "start from season N" instead of all-or-nothing back-catalog.
