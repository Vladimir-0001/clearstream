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
- **Home → New episodes**: a row right after Continue watching with every followed episode that arrived since
  the follow, in the last 30 days, and that this account hasn't started (more than 5 s watched). Each card plays
  the episode directly. Starting an episode removes it from the row.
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
| `GET /api/follows/new` | New episodes for Home (newest arrival first, at most 30) |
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
