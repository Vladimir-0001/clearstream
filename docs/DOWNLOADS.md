# Downloads page, getting titles and source health

Status: changed 2026-11-17 after the live audit of that day (UX "Fix first" #5, and the UX findings
"Downloads page", "Health status" and "Play on a title not in the library"). Code: `app/static/app.js`
(`updateTorrentRow`, `timeLeft`, `releaseState`, `pressPlay`, `serviceIssues`, Connections),
`app/routers/torrents.py` (`list_torrents`), `app/display.py` (`download_title`, `library_files`),
`app/providers/catalog.py` (`CatalogProvider.health`), `app/routers/system.py` (`source_health`).

## Downloads page

What a row shows depends on who is looking.

| | Member | Admin |
| --- | --- | --- |
| Name | The title, named the way the library names files: "Nosferatu (1922)", "Larkspur · S1 · E2", "Larkspur · Season 1" | The same, with the release name in small type under it |
| Status | "Downloading", "Waiting for sources", "Waiting to start", "Getting file details", "Paused", "Not available" (stuck), "Ready to play" (a ready-ahead opening); once finished, "In your library" or "Adding to your library" | The same |
| Progress | Percent of size, speed and time left | The same, plus seeds, peers and ratio, and whether a finished one is still seeding |
| Actions | Pause or resume, and remove, on the rows they added. Finished: **Play** (one file) or **Open in Library** (a pack) | The same on every row. Finished rows also get **Stop seeding** / **Resume seeding** as a worded button |

- Before, a finished row's ▶ button meant "resume seeding", not Play, and every member saw seeds, peers,
  ratio and the raw release name (`www.UIndex.org - …`).
- Every finished or paused row printed the text "null". `replaceChildren()` turns a `null` argument into
  text, so the row (and the player's failure panel, `pressPlay`'s `fail`) now filter out empty slots.
- `GET /api/torrents` adds `title` (from `download_title`, which reuses the library's name rules:
  `_clean_name` drops site prefixes and group tags, `_split_year` cuts at the year or the release tags; no
  catalog lookup, because the page polls every 3 s), and for finished downloads `files` and `media_id` (the
  library videos under the download's path, found with one query per poll). `media_id` is set only when
  there is exactly one file.
- Hiding Pause/Remove on other people's rows mirrors the server's owner-or-admin rule for those routes.
  The server enforces it; the page only avoids offering what would be refused.

## Time left

`timeLeft()` is the one wording for the Downloads page and the title sheet. A download that is stalled,
fetching its file details, or receiving nothing says "Waiting for sources" instead of qBittorrent's last
estimate (a stalled download read "44m left"). Otherwise it says "about 44m left", or nothing when there is no
estimate. Queued and paused downloads show no time.

## Getting a title

- **Download buttons.** A release this tab started, or one already in the download client (matched by info hash
  or by name), shows a disabled **Downloading** (or **Downloaded** once in the library) instead of Download, in
  the recommended card and under Technical details. A second click used to add a duplicate.
- **The confirmation dialog** shows quality, size ("Size not reported" when unknown), where it comes from, and how
  well it is shared. Not ticking the rights box shows the app's inline message under it instead of the
  browser's "check this box" bubble (`required` is gone from that box and from Add a download's box).
- **Play on a title not in the library** starts one copy, not two (`PLAY_RACE = 2` started two at once, and up to
  four in all). The copy is replaced by the next best one when it errors or has nothing arriving after 45 s, up
  to three copies in total. Since round 5b a copy still below 400 KB/s but moving is kept, with one more started
  alongside it, and closing the player keeps a copy that has data for 30 min (docs/PLAY-NOW.md "Stuck, queued
  and slow copies"). A copy the source can't hand over is skipped for the next.
  The other listing of a torrent already tried is never re-added. This trades some start time on poorly
  shared titles for never fetching the same film twice; see `docs/COUNCIL.md` item 7 for the measurements
  that led to the race.

## One health model for sources

The header badge said "Bitmagnet not answering" while Connections said "Working · 11 min ago". They read
different things: the badge read each title lookup's per-indexer results (Bitmagnet was one indexer behind
the connected aggregate), and Connections read only searches of the whole source, which title lookups never
make against an aggregate.

Now each connected indexer source keeps both kinds of outcome, and `CatalogProvider.health()` is the one
model that `/api/catalogs` (Connections) and `/api/system/status` (the header) read:

- The source is **not answering** when its own latest answer failed, or when every indexer behind it failed
  its latest query (outcomes more than 30 minutes older than the newest are ignored).
- One failing indexer among working ones is **not an outage**. Connections says "Working, but Bitmagnet isn't
  answering" with a yellow dot; the header shows nothing.
- Both use the configured source's name and the same words: the header says "Rackett isn't answering" and
  Connections says "Not answering: <error>".
- Sources that aren't connected indexers (the bundled ones, magnet lists) keep the previous rule: the latest
  outcome in the release lookups of the last half hour.

Limit: health is only what real searches found. Nothing is probed to fill it in, so a source nobody searched
for half an hour drops out of the header's count, and Connections shows its last result with its age.

## Admin pages

- **Activity log.** Ready-ahead clean-ups (`ready-ahead-removed`) are logged under the account they ran for,
  which made the admin look responsible for most of the log. They now read "Automatic cleared the
  ready-to-play start of … for admin".
- **Slow actions.** `stillWorking()` changes a busy label to "Still working…" after 3 s. It is used by every
  form dialog (account and source actions) and by `pressing()` (Play and similar buttons).
- Not done: one date format for the admin pages. They still mix relative times and dates.

## Round 2 (live audit 2026-11-17, round 2; downloads team, 2026-11-20)

**Phone layout.** Below 600 px `.torrent-head` wraps: the title takes the full width and the actions get their
own row, right-aligned (`styles.css`, Downloads section). The admin's seeding choice ("Resume/Stop seeding") moved
from a text button into a "⋯" menu (`[data-act=more]` → `.torrent-menu`; focus moves into the menu, Escape and
focus-out close it and return focus). Pause/resume stays an icon for unfinished downloads. A row with no allowed
action hides its empty action row. Measured at 390 px: title 319 of 357 px (89%; was about 50 px).

**Polling keeps focus.** `renderTorrents` keys rows by hash, removes gone rows, and moves only rows that are out of
place (`insertBefore`), instead of `replaceChildren` on every row. `.torrent-meta` has fixed slots (chip, size,
speed, stats, added-by) that `updateTorrentRow` fills with `setText`/`setAttr`, which skip unchanged values, so an
unchanged poll writes nothing. Polling is every 3 s while something downloads and every 10 s otherwise.

**Active / Finished.** With both kinds present, the list gets "Active N" and "Finished N" headings
(`li.torrent-section`). Admin swarm numbers show while downloading and while seeding; a finished row that isn't
seeding just says "Not seeding".

**Stuck downloads.** `/api/torrents` rows carry `stuck` (`torrents.is_stuck`): still without file details, or
stalled with no source and nothing downloaded, 180 s after being added; or, since day 26, partly downloaded with
nobody there for `NO_SOURCE_AFTER` (below). Never while paused or finished. The row then reads "Not available" (the
server's `label`) and "No one is sharing this copy right now." with Try another version (a search for the title)
and Remove (owners). "0% of 0 B" is never shown: the size waits until file details arrive.

**The chip's words from the server (`label`, day 26).** A row whose qBittorrent state would mislead carries the
words to show instead: "Not available" when stuck, "Ready to play" on a ready-ahead opening (below). `null`
otherwise, and the page says the state's own words.

### Day 26: a download nobody is sharing

The triage of 2026-11-27 reported a download sitting at 73% with 0 seeds and 0 peers for about 9 hours, since before
the 22:16 UTC reboot, and nothing saying so. **Checked against production first** (read only: `qbit_snapshot.py`,
hash prefix and state only, and a `mode=ro` SELECT): qBittorrent reported it as **`stoppedDL` (paused) at 73.26%**,
not stalled, and its `ready_ahead` row was `primed`. It was a **ready-ahead opening** (series S1 E1, added
2026-11-26 21:47 UTC): ready-ahead pauses an opening itself once it is in, and a paused download has 0 peers
because it is paused. Nobody was waiting on it, and "Nobody is sharing this" would have been untrue. Its Downloads
row said "Paused" with a Resume button, while the title page said "Ready to play". The other 40 downloads were
finished (`stoppedUP`). Two changes follow, one for what production showed and one for the case the triage feared:

1. **A ready-ahead opening reads "Ready to play"** in Downloads, the title page's words (`watch.py` sets the same
   label). `list_torrents` reads the primed openings once per `VIEW_TTL` with the rest of the shared view
   (`DownloadsView.primed`) and labels a paused row that is one. A member sees it only on **their own** opening
   (rule 13). Another account who once joined the copy sees the paused row as before, never that it is someone's
   ready-ahead. The administrator sees it on every opening.
2. **A part-downloaded copy nobody shares is stuck** (`is_stuck`'s day-26 branch). All of these, in qBittorrent's
   own fields:
   - `state` is `stalledDL`: qBittorrent's own "nothing is moving", not paused, queued, checking or downloading;
   - `num_seeds + num_leechs == 0`: nobody connected;
   - `num_complete <= 0`: no tracker counts a seed. Seeds a tracker counts but nobody reaches are the network's
     problem (VPN-HEALTH.md), not "nobody is sharing";
   - more than `NO_SOURCE_AFTER` = **1800 s** since the latest of `last_activity` (qBittorrent: the last time any
     data moved), `added_on`, this app's start (`STARTED`) and the last `/resume` of that download (`_resumed`).

   **Why 1800 s:** it is one full round of asking every source again. libtorrent re-announces to a tracker at the
   interval the tracker gives, 1800 s when it gives none (the common public value), and to the DHT every 15 min. A
   shared copy that lost its peers is found again within that round. After it, nobody connected and nobody counted
   means nobody is sharing it right now. Not chosen: the 180 s of the zero-data rule (a swarm that dropped for a
   minute would read "Not available" and come back), and the follow service's 2 days (that one removes the
   download; this one only says what is true).

   **Why the extra clocks:** `last_activity` survives a restart. After the 2026-11-26 reboot every download's
   last activity was hours old while qBittorrent had only just started asking, and a download resumed after days
   paused has a days-old one. Both get the full 1800 s from the restart (`STARTED`) or the press (`_resumed`).
   A restart of qBittorrent alone (the watchdog's) doesn't restart the app, so the clock doesn't restart: see Limits.

   The **title page** says it too: `wait_facts` carries `stuck` (same rule), and `downloadState` says "No one is
   sharing this copy right now · 73%" instead of "Waiting for sources · 73%". Under Play: "… · 73%. You can watch up
   to 1:10:00." (what is on the NAS still plays). Availability no longer calls it "On its way to your library": it
   says "Not in your library yet." with **Choose a version**, the next step. In Downloads the next step is **Try
   another version** (the search, then Get & play), and Remove for the owner. Both happen only on the member's own
   press. Nothing pauses, removes or replaces a download by itself. `member_wait` leaves `stuck` out of someone
   else's download, as it does `age`: it would say when that account's download last moved.

**Seen** (sandbox `feat26` of the checkout, member, 390×844 and 1440×900): `~/.local/state/clearstream/team/feature26/`
`downloads-{phone,desktop}.png` and `title-{phone,desktop}.png`. The Godfather's "Ready to play" came from the real
server (a primed `ready_ahead` row, the download paused). Nosferatu's stuck fields were set in the browser to what
`is_stuck` answers after 1800 s: the fake qBittorrent always reports `last_activity` as now, so a sandbox can't
reach the state without that change, which would also change the kept-copy sweep the promise gate runs.

**Review (merge desk):** Follow's claim of a primed opening resumed it straight through qBittorrent, not `/resume`,
so a copy paused for days could read "Not available" on its first quiet poll. Both paths now call
`torrents.note_resumed`. Left for the follow-ups: the title sheet still tells another member that someone's opening of
the same title is "Ready to play" (`watch.py`'s ready-ahead loop, from before day 26; Downloads shows it only to the
owner and the admin); ready-ahead's change to primed doesn't refresh the shared 10 s Downloads view, so the owner can
see "Paused" for up to 10 s first (`readyahead.py`, left to the ready-ahead overshoot PR, which edits that file);
another member's sheet never says stuck for someone else's copy (rule 13's trade-off, as before).

**Limits:**
- A qBittorrent-only restart (the watchdog) keeps the app's clock. A stalled part-download whose `last_activity` is
  older than 30 min can read "Not available" until its first peer connects. That is true for those seconds (nobody is
  connected), but the row can flip back.
- The rule needs nobody connected. A copy whose connected peers all lack the same missing pieces (`availability`
  below 1) stays "Waiting for sources".
- ~~The **TV web app** shows no download status of its own~~: done the same day, with the owner's P0
  ([below](#day-26-the-tv-plays-a-download)). The Library answer now carries each download's `label` per viewer.
- The Downloads header still counts a ready-ahead opening as "1 paused".
- The production opening was 73% of 4.8 GB, not `PRIME_BYTES` (200 MiB): ready-ahead fetched far past its opening
  before it paused. Worth a look by whoever owns `readyahead.py`.

### Day 26: the TV plays a download

**The owner's P0** (2026-11-27, on the Hisense, Android TV app 0.1.0, which wraps the server's `/tv/`): "if I start a
pre-Fetch on my phone and then I open up that same page on the TV it shows it downloading instead of a play button
and it won't allow me to play".

**Reproduced first** (sandbox `p0tv` of the checkout at 262c73c, fake qBittorrent, one throwaway member on both
screens; evidence in `~/.local/state/clearstream/team/p0tv26/`, `before/` and `after/`):
- The phone (390×844) on The Matrix, downloading at 40%: **Play**, "Waiting for sources · 40%. You can start watching
  now." (`before/phone.png`).
- The TV (1920×1080), the same account, reached through Search (Home lists no title still downloading): a
  "Downloading" pill, **My List only**, and "Downloading to your library now. It plays on this TV once it has
  finished." OK did nothing (`before/tv-title.png`).

**The mechanism, shown.** `/api/library` gave the TV what it needed: The Matrix with `files: []` and the playable file
in `downloading` (media 78661, progress 0.404; [STREAMING.md "Day 14: server"](STREAMING.md#day-14-server), item 3,
whose client change was listed for the TV and never made). tv-web's `bestFile` read only `files`, so a title whose
files were all still downloading had nothing to play. The TV's player was never the problem: it already plays a
download (`info.downloading`, the event session and its edge), as Continue watching did. The phone's "pre-fetch" can
mean Get & play or a ready-ahead opening. Both land in `downloading` for their own account, because a ready-ahead add
is recorded as that account's submission (`readyahead.py`, kind `ready-ahead`, so `_member_of` holds).

**What changed:**
- **tv-web** (`www/js/app.js` `playable`, `bestFile`, the title page's `render`): with no finished file, the title
  page's Play opens the first of `downloading`. A show's opening (ready-ahead's S1 E1) is picked by the same rule as a
  finished one (`CS.showTarget`). Resume and the hand-off work as for any file: the phone's saved point on that media
  id is the TV's "Resume · from 1:02".
- **Server** (`routers/library.py` `download_label`, called in `downloading_files`): each `downloading` entry carries
  `label`, the download's words for this viewer, by the rules Downloads and the title sheet already follow:
  - "Ready to play" on the viewer's own primed ready-ahead opening (the administrator's on every one);
  - "Not available" on a stuck download the viewer added or joined (the title sheet's `stuck`);
  - otherwise qBittorrent's state in the title sheet's words (`watch.PHASES`: "Downloading", "Waiting for sources",
    "Paused", …).
- **The TV's words:**
  - The pill and the search badge say that label.
  - Under Play: "Ready to play." for an opening, else "Waiting for sources · 40 %. You can watch what has downloaded
    so far."
  - A title still downloading that this account may not play yet (someone else's) keeps no Play and now says "Its
    download hasn't finished yet. It plays on this TV once it has." "Downloading to your library now" was untrue of
    a paused or stuck download.
  - Search's head is "Still downloading" (was "Downloading: it plays here once it has finished").

**Rule 13 (member A/B).** `downloading` already lists only the downloads the viewer may play now (PT-13:
`_hidden_from`, unchanged), so B's TV lists none of A's. The new `label` adds nothing for B:
- B was handed A's file (B's phone opened the title, PT-13) or joined it: B reads "Paused", never that it is A's
  ready-ahead opening.
- B was only handed it: B never reads "Not available", which would say when A's download last moved.
- `downloads_view` is the shared 10 s read Downloads already uses, done for every Library answer that holds an
  unfinished file, so there is no timing difference either.
- Checked in the sandbox with a fresh member C who never opened the title: C's TV had no Play, asked for no media of
  A's, and said only the generic sentence (`member-c/`).

**Not changed:**
- **The Library still lists another member's in-progress title** (a "Downloading" card and pill, with no state of
  it). This is from before today: `collection` groups every library row, finished or not. That is rule-13 material
  for its own PR (the lead's call), not this one.
- **"Downloading" at 0 B/s.** The label is qBittorrent's state, as the availability answer's `label` is. The phone's
  "Waiting for sources" comes from its wait facts, which the Library doesn't carry.

**Tests:**
- `apps/tv-web/tests/p0tv26.test.js` (4): Play and OK on the downloading film; the hand-off's Resume and start; a
  primed show opening; another account's download. It fails 4/4 on 262c73c.
- `followup9.test.js`: the two changed sentences.
- `tests/test_d26_tv_play.py` (3): the labels, the ready-ahead A/B, and stuck only where the viewer took part. It fails
  3/3 on 262c73c (`label` absent).

**Gate (rule 14):** `promises.sh --image clearstream-nas:p0tv26-262c73c --only 1,2,6 --calm 6`, an image of 262c73c
plus this change, one run (load 2.6-3.5): **3 kept (1, 2, 6), 0 broken, 0 voids, 190 s.**
- 1: drop, Chrome and WebKit, both with a longest stop of 0.0 s.
- 2: search → first frame in 3.91 s.
- 6: the TV's keys, 4 runs (player, tour, held, offline).

Promise 6's player run plays a finished film on the TV. The downloading case was played in the sandbox
(`after/tv-after-ok.png`: the partial film on the TV at 1:06, after Resume from the phone's 0:58).

**Review (merge desk): Play resumes a paused copy first.** A primed opening is paused at its 200 MB, and the TV's Play
never resumed it, so it played about 8 minutes and then said "Still downloading" with nothing coming. The phone's Play
resumes first (`/api/torrents/{id}/resume`, which claims the opening, #159). Now each `downloading` entry carries
`resume`: the hash to resume, for a paused copy this viewer added, joined or primed (`library.download_label`), never
for one only handed to them (rule 13). The TV's `P.open` posts it before the stream (`p0tv26.test.js`, and
`test_d26_tv_play.py::test_the_tv_resumes_only_a_paused_copy_the_viewer_added_joined_or_primed`). Left as before: a
copy only handed to a member is not resumed by the TV; that member's phone resumes it with its opaque id.

### Day 27: every Play resumes

**The user team's F1** (day 27, `~/.local/state/clearstream/user-d27/FINDINGS.md`, r04, r06, r36): a phone started a
film, its download was paused, and that title's **Continue watching** card played it on the TV (2 of 2) and on the
phone (1 of 1) without resuming it. On the TV the picture stopped at 2:45 under "Still downloading. You can watch up
to 2:47." and was still stuck 60 s later. The title page's Resume (TV) and the title sheet's Play (phone) resumed it
(r09, r35).

**The mechanism, confirmed in the code.** Each press decided for itself whether to POST `/resume`:
- The phone's title sheet does it in `pressPlay` (`watch`, and Get & play's wait).
- The TV's `P.open` resumes the entry of `o.group.downloading` that carries `resume`. Its Continue watching card passes
  `group: lib.byMedia[id]`, and `lib.byMedia` maps only finished `files`, so for a title still downloading the group
  is null and nothing is resumed.
- Every other way into the player (the web's Continue watching and pick-up cards, Up next and the end card's next
  episode, a `watch=` link, Downloads' Play, the Android app) calls `openPlayer` / `P.open` / `PlaybackController`
  with no resume at all.

**What changed: one server-side step.** Every player streams a file still downloading through the same asks, so the
server resumes there, whichever press opened it. `media._resume_watched` runs in the background, so the start
doesn't wait on qBittorrent. It calls `torrents.resume_watched`, which claims the viewer's ready-ahead opening first
(`played()`), then, if the download is paused, does the rest of the `/resume` route's work: `qbit.resume`,
`note_resumed` and `top_priority` (#159's order).
- **`/hls`**, once a session has started: the web's event HLS, the TV, and Android's `native_vod`, at the start and
  at each seek. A refused ask (409, 422, 429, or an `only_low` refusal) resumes nothing.
- **`/transcode`**, once it has its seat: the web's progressive start.
- **playback-info, only a player's (`?play=1`) and only when the file's start isn't on the NAS yet** (its "The start
  of this file is still downloading"). That is a player that can't begin until the start arrives. The web player
  (`openPlayer`'s `codecParams`), the TV's player and Android's `start` and hand-over retry send `play`.

**Who it resumes for (rule 9).** Only for a download the viewer took part in (`took_part`: added it, joined it
through Play, or it is their own ready-ahead opening), or for the administrator. This is the rule of the TV's
`resume` hash (`library.download_label`). It is stricter than `/resume`'s opaque id, which anyone may use for an
unfinished download their answer carried.
- A member only handed someone else's file (PT-13) streams what is there and resumes nothing.
- `took_part` is checked before qBittorrent is asked, so that member's ask does the same work whether the other
  account's download is paused or not (`test_a_member_handed_someone_elses_paused_download_resumes_nothing` counts
  the looks: 0 and 0).

**A deliberate pause and a preview** (ROADMAP "Lead decisions", 2026-11-27). Opening the player on one's own paused
download is Play, and it resumes the download, as the title page's Play already did. Looking is not Play, so these
leave a paused download paused:
- the title page and sheet opening (their warm-up asks playback-info only for finished files);
- Get & play's hand-off plans (playback-info, only for a copy whose start is here, never with `play`);
- the Android app's prefetch (`PlaybackController.prefetch`, playback-info without `play`), asked of Home's first
  Continue watching card and of a title page, a title still downloading included;
- Downloads, the Library and Continue watching being shown;
- trickplay, thumbnails and previews.

**Kept:** the clients' own `/resume` calls (the phone's sheet, Get & play's wait, the TV's `P.open`). They are needed
where no stream is asked yet (Get & play waits for the start before the player opens) and are harmless elsewhere: a
second resume of a running download only resumes it. The clients' only F1 change is the review's `play`:
- app.js: the whole round-2 change, n2 and n3 included, is −6 B served gzip (166,871 → 166,865);
- tv-web: +5 B (35,211 → 35,216, of 35,300);
- Android: `ApiClient.playbackInfo(play)` with `PrefetchedInfo`.

**Tests:** `tests/test_d27_play_paths.py` (11), with the fake qBittorrent and a download paused in Downloads. A
session really starts in them: the probe answers and `transcode.start_hls` / `transcode.stream` are stand-ins with the
real signatures.
- Each client's first stream ask, as it sends it: web event HLS (which every web press opens), the TV, Android's
  native VOD with every soundtrack, and the web's progressive `/transcode`. Each one resumes the download, starts the
  stuck clock afresh and claims the ready-ahead opening.
- The claim comes before the resume, and an opening ready-ahead is still fetching is claimed too (review m1).
- playback-info resumes only for a player's `play` ask whose start isn't here: never for a start that is (warm-up,
  plans), and never for Android's prefetch, with or without `hevc` (review M1).
- A refused `/hls` and `/transcode` (422) resume nothing; the next started one does (review m3).
- The administrator's player resuming ana's download writes exactly one `resumed-download` audit row; ana's own, and
  the administrator's own download, write none (review m2, the desk's PT-94 audit).
- The shutdown drain lets a quick resume finish and cancels a stuck task (review n1).
- Member A/B: handed only, nothing is resumed and the download isn't looked at; once B has joined, B's player resumes
  it.
- A download already moving is left alone.
- With media.py's call sites taken out (the helper kept), 6 of the 6 behavioural tests fail: nothing was resumed
  within 60 s. With them in, 8 of 8 pass. 26 nearby files (resume, ready-ahead, security, partial `/hls`): 281
  passed, 0 failed.

**Gate (rule 8)** on `clearstream-nas:pp27-8d84d69`, an image of 8d84d69 (the tip as of this work) plus this change
and F4's (GET-AND-PLAY.md "Day 27: the wait's words"): `promises.sh --only 1,2,3 --calm 6`. There were 4 invocations,
every run counted. Evidence: `~/.local/state/clearstream/team/playpaths27/gate{1,2,3,4-p3}/`.

| Promise | Kept | Broken | Void | Measured |
|---|---|---|---|---|
| 1, drop, Chrome | 3 | 0 | 0 | longest stop 0.0 s each time |
| 1, drop, WebKit | 3 | 0 | 0 | longest stop 0.0 s each time; no start wedge, no silence at the first append |
| 2, search to first frame | 3 | 0 | 0 | 3.80, 4.00, 3.96 s |
| 3, hand-off | 3 | 0 | 1 | 0.00 s skipped each time |

- The void was gate 3's promise 3: the run's own `timeout 590` killed it during the calm wait. It is a time limit,
  not a break, and gate 4 ran promise 3 alone.
- The load was 5.4 to 10.4 (other teams' sandboxes). Gates 2 and 3 took some promises above load 8, and the kit
  marks those.

**Limits:**
- A pause made while that account's player is playing the download lasts until the player's next start or seek,
  which resumes it again. Pausing a film someone is watching is rare, and it would leave them at "Still downloading"
  with nothing coming.
- A member only handed the copy (never joined it) still plays it to its edge if it is paused. Their phone's title
  sheet Play resumes it with the opaque id, as before.
- A player's playback-info "start not here" on a paused download the viewer took part in resumes it, even if the
  player is then closed at once. That is a press of Play.
- Android builds older than this change send no `play`: their press resumes at the first `/hls` (a start that is
  here), and a press on a file whose start isn't here says "isn't playable yet" without resuming, as before day 27.

**Review (merge desk, round 2).** On the desk's head cc1036f (this change on 647a460, plus the desk's PT-94 audit in
`resume_watched`):
- **M1 (major).** Android's prefetch asked playback-info of Home's first Continue watching card and of a title page.
  For a file whose start wasn't here, that resumed an own paused download and moved it to the front with no press.
  Now the playback-info resume needs `play`, which only players send. Android's `start` doesn't reuse a prefetched
  "unreadable": it asks again with `play` (`PrefetchedInfo`).
- **m1.** `resume_watched` returned at the paused check before `played()`, so an opening ready-ahead was still
  fetching stayed ready-ahead's. `_prime` then paused it under a native-VOD or `/transcode` player, which don't ask
  again. It now claims right after `took_part`: one database delete, and still no qBittorrent read for a member only
  handed the copy.
- **m2.** The audit test.
- **m3.** `/hls` resumes only once a session has started (`hls_session`, after `_hls_start`). `/transcode` resumes
  once it has its seat.
- **n1.** `media.drain_background` runs in `main.lifespan` after `vod.stop_all()`, before qBittorrent closes. The
  module's background work gets `BACKGROUND_DRAIN` (2 s), then is cancelled.
- **n2 and n3:** the wait's words (GET-AND-PLAY.md "Day 27: the wait's words").
- **Before and after:** on cc1036f's server code, the M1, m1 and m3 tests fail (3 of 11), each on its own reason. With
  this change, 11 of 11 pass.
- **Other checks:** 33 nearby files, 332 passed, after `test_d19_android_server`'s signature pin learnt `play`. Node
  1,627 of 1,627, tv-web 333 of 333, Android `ApiClientTest` 13 of 13 and `Day27PlayPathsTest` 2 of 2.
- **Test harnesses:** 16 node test files and `tests/player_harness.js` matched the player's ask as a whole URL
  (`url.endsWith('/playback-info')`), and failed 930 tests once it carried `?play=1`. They now match its path.
  `d2_handoff.cjs` asserts the player's `?play=1`.

**Gate (rule 8), round 2, on the merge result.** The tip had moved to ab666cb (#171, #172: the TV's Get & play, which
also edits media.py and tv-web). `clearstream-nas:pp27r2-ab666cb` is ab666cb with the PR's diff from 647a460 applied
(only GET-AND-PLAY.md's appended section conflicted, a doc). On that tree:
- node 1,627 of 1,627 and tv-web 344 of 344;
- tv-web 35,259 of 35,300 served gzip, app.js 166,865;
- 8 Python files, 70 passed.

`promises.sh --only 1,2,3 --calm 6`, 3 runs, then `--only 1 --engine webkit --repeat 3`. Evidence:
`~/.local/state/clearstream/team/playpaths27/r2-gate{1,2,3,4-webkit}/`.

| Promise | Kept | Broken | Void | Measured |
|---|---|---|---|---|
| 1, drop, Chrome | 3 | 0 | 0 | longest stop 0.0 s |
| 1, drop, WebKit | 5 | 1 | 0 | longest stop 0.0 s in the 5 |
| 2, search to first frame | 3 | 0 | 0 | 3.82, 3.65, 3.66 s |
| 3, hand-off | 3 | 0 | 0 | 0.00, 0.02, 0.00 s skipped |

**The WebKit break** (r2-gate3, taken at load 8.2) is still counted as a break. Its mechanism, from the evidence:
- The press got playback-info (`?hevc=true&play=1`, 200 in 78 ms), `/hls` (200), the playlist, `init.mp4`, and
  segments 0 and 1, all within 0.4 s.
- Then the page asked for nothing for 358 s. Not even the event playlist's reload, which hls.js makes every target
  duration while it runs. The server reaped the idle session 75 s later.
- play.py's driver logged no player status in the same 358 s, and was killed at 360 s.
- So the WebKit page itself hung, not the player's logic: a stalled player keeps polling, and play.py keeps
  reporting it.
- The film is a finished library file, so `_resume_watched` had nothing to do. The change's only part on this path is
  `&play=1` in an answered URL.
- It is not day 25's start wedge (a held first frame that frees in 2-5 s). The same build kept WebKit 3 of 3 right
  after.
- Not done: base runs of ab666cb without the change. The merge desk may want them before integrating.

**Who added it.** `added_by` is the latest real add (`kind != 'joined'`), the same rule as `may_manage` and the
Accounts counts, in `/api/torrents` and `Attribution.load` (Library, title sheet). A deleted account shows as
"Removed account". Deleting an account (`admin.delete_account`) calls `attribution.retire_owner`, which rekeys that
name's submissions to `removed:<name>` (usernames can't contain ":"), so a re-created name inherits nothing.
Creating an account does the same first, for names deleted by older builds (found through the `delete-account`
audit rows by `attribution.removed_accounts`).

**What members get from `/api/torrents`** (CONTRACTS.md "Members' view of downloads: implemented"): their own
downloads, ones their Play joined, and everyone's finished downloads. Not others' in-progress rows, so the app-bar
badge counts only theirs. Rows they can't change carry an opaque, stable 24-character id instead of the info hash;
`added_by` is "you" or null; `save_path` is null; `name` is the display title; swarm numbers are zero. Since day 30
`transfer` (the NAS's speeds, everyone's downloads at once) is zero too ("Day 30: Downloads in family words").

**Resume.** Anyone may resume an unfinished download, because Play resumes a paused download before the player
opens. (A first version required an earlier Play join or playback save; the integration review found that this
stalled Play on someone else's paused download, so it was reverted.) A non-owner's resume no longer turns the
owner's ready-ahead opening into an ordinary download (`ReadyAhead.played(hash, username)` deletes only that
account's row). Finished downloads stay with whoever added them.

**Deleting files** of a download as the admin requires a recent password (`app.stepup.require_recent_auth`,
CONTRACTS.md "Step-up re-authentication").

**One name.** `display.display_title()` (alias `download_title`; `admin.readable_release` delegates to it) names
Downloads rows, the activity log and Account details downloads: "Larkspur · Seasons 1–4" for S01-S04 packs, "Dr." keeps
its period, tracker prefixes ("www.UIndex.org -") are dropped. Account details › Watching uses the catalog title and
episode (`display.describe`) when the catalog answers within 3 s, else `display_title` of the file name.

**Activity log.** Ready-ahead adds are `ready-ahead-added` ("Automatic fetched the ready-to-play start of …"), and
an add followed by its clean-up on the same page folds into one `ready-ahead-cycled` entry. Play joining a download
isn't logged. Rows carry `automatic`. Sign-in protection entries (`login-slowed`, user `security`) read "Sign-in
protection …". "removed X from downloads" now reads "removed X from the download list (files kept)".

**Speed.** `/api/torrents` reads submissions once (`downloads_view`: latest adds, joins, removed accounts) and the
library files of finished downloads (`cached_library_files`) at most every 10 s for all viewers, invalidated when a
download is submitted, removed or cancelled, an account is deleted or created, or a download finishes. Before, each
3 s poll per viewer scanned all media and all submissions three times.

**Not done (round 2):** a "Hide automatic" filter (folding was done instead); the Accounts notice copy
("N older downloads predate account tracking", owned by web, suggested wording on web's inbox); the release dialog's
"Good availability" wording (web; the fields are listed on web's inbox); `asyncio.to_thread` for the rest of
`readyahead.py` (platform did not ask during this run).

## Round 3 (downloads team, 2026-11-21)

Not deployed yet; production runs a0f5691. These are the get-and-play team's ranked follow-ups
([GET-AND-PLAY.md](GET-AND-PLAY.md) "Remaining work" 1, 2, 4 and 5), built on its one-episode-out-of-a-pack code in
`app/watch.py`.

### Season packs

**Selection right after a ready-ahead or Follow add** (`torrents.select_files`, `_select_when_listed`).
- Before, a pack that ready-ahead or Follow added for one episode (a magnet marked `&x.ep=S02E03`) downloaded
  from episode 1 until someone opened the title, because only an availability answer applied the file selection.
- Now `follow._grab` and `ReadyAhead._fill` call `select_files(state, added)` once the add is in the audit. For a
  marked link it waits until qBittorrent lists the torrent (up to `LIST_WAIT` 10 s, every 0.5 s), then calls
  `watch.start_selection`, which runs `select_when_ready` (file list polled every 1 s for up to 180 s). Ordinary
  links start no task at all.
- Why after the audit row and not inside `add_result` (as the follow-up suggested): the selection reads the asked
  episodes from the audit. For a join it would otherwise find the pack's earlier selection already applied and
  return before the new episode was recorded.
- Why not for Play's own `from-result` adds: Play's page polls availability every 2 s, which already selects. A
  second selector running at the same time could flip "first and last pieces first" back off, because qBittorrent
  only has a toggle for it (`toggle_first_last_piece_prio`).
- Why wait for the listing: `select_when_ready` treats a torrent missing from the list as removed and stops, and
  qBittorrent adds magnets asynchronously.

**Joins are recorded** (`follow._grab`, `ReadyAhead._fill`).
- Both used to skip `record_submission` when the torrent was already there. Now they record the join as kind
  `joined`, which never counts as an add (owner, Downloads attribution and cancel rules are unchanged), and with
  `request_id` set to `follow` or `ready-ahead`.
- So a second episode they want out of a pack already present is in the audit and gets selected (its file is
  made wanted).
- **Hook in `app/watch.py`** (two lines; needed so the join doesn't break Get & play): `submissions_for` also
  selects `request_id`, and `pack_pick` counts a row as automatic when its kind *or* its `request_id` is in
  `AUTOMATIC_KINDS`. Without it, a ready-ahead join for episode 4, recorded under rowan's name, became rowan's
  "latest" ask. His Play row then switched from episode 3, the one he was watching, to episode 4. The test shows
  this.
- Side effect: a member now sees in Downloads the download that their Follow or ready-ahead joined, the way they
  see one their Play joined: with an opaque id and without Pause or Remove.

**Per-episode streams for whole packs** (`partial.stream_option` → `stream.episodes`, `partial.episode_streams`;
`app.js` `episodeView`, `downloadFor`, the `pressPlay` wait loop).
- Before, a pack someone downloads whole had one `stream`: the first unfinished file. So Play on episode 5 started
  whatever was being fetched (often episode 1). A finished episode in a pack still downloading wasn't in the library
  answer either (`unfinished_local`), so its Play also started the file being fetched.
- Now, for a series download with at least two episode files named with season and episode (`file_episodes`),
  `stream.episodes` lists, per episode, `{season, episode, ready, media?, position?, duration?, fraction?}`:
  - the file being fetched carries the row's stream;
  - a finished file plays from disk (`watch.file_stream`; a file the library hasn't seen is indexed once);
  - any other file has `ready: false` and no media.
  Samples and unwanted files (priority 0) are left out.
- In `app.js`, `episodeView(d, target)` turns such a row into one standing for the asked episode only: `episodes:
  [E]`, with that episode's stream, or `stream: null` until its opening has arrived. When the pack doesn't have the
  episode it returns `null`, so `downloadFor` moves on to the next download or says nothing is downloading.
- `pressPlay`'s wait loop maps rows through `episodeView` too. Otherwise it would accept the pack's own ready stream
  (the wrong episode) as the winner.
- Rows without `stream.episodes` (films, single episodes, Get & play's one-episode rows, packs with unparseable
  names) match exactly as before.
- Cost, measured with the fake qBittorrent on a 10-episode pack with 5 finished episodes: still 3 qBittorrent calls
  per availability answer, before and after. The finished episodes cost only database reads. The answer grew from
  1,251 to 3,431 bytes.

### Resuming by opaque id

- `POST /api/torrents/{id}/resume` takes the info hash or the opaque id members see (`opaque_id`, pattern
  `^r[0-9a-f]{23}$`). An opaque id is resolved against qBittorrent's list. If it's no longer there, the answer is 404;
  anything else is 422.
- The rules are unchanged: anyone may resume an unfinished download; a finished one only by whoever added it (or the
  admin), and 403 otherwise; CSRF is required. `ReadyAhead.played(hash, username)` still runs with the real hash and
  the caller's name, so a member's resume never converts the owner's ready-ahead opening.
- `watch.member_view` no longer keeps the real hash for paused and fetched-ahead rows; only for downloads the member
  knows (passed in `hashes`, added or joined). `pressPlay` already resumed with `d.hash`, whatever it holds, so the
  front end needed no change for this.
- `FollowService._context` resumed primed openings with `d["hash"]` from the follower's availability answer. For a
  member follower that is now the opaque id, so Follow maps it back through `ReadyAhead.ahead_states()`.

### Validation

- `tests/test_downloads_packs.py` (10) and `tests/downloads_pack_episodes.cjs` (4). Run against the code before this
  change (HEAD 8811d59), 8 of the 10 Python tests and all 4 JS tests fail. The other two are guards that pass
  either way:
  - a Follow join of a member's primed opening by real hash: it fails with the new `member_view` but the old
    `follow.py`;
  - a single-episode download has no per-episode list.
- With the `pack_pick` hook removed, the Follow join test fails: rowan's row switches to episode 4.
- `tests/test_watch_member_view.py`: the paused-row assertion now expects no real hash.
- Selection latency with the fake qBittorrent: the episode's file was selected 0.05 s after Follow's add returned,
  with no availability request at all.
- Not tested live: no download was started (round rules). The first live ready-ahead or Follow pack add should be
  watched in qBittorrent: only one file ticked within seconds of the file list arriving.

### Limits

- **A later episode of someone's whole pack waits for sequential download to reach it.** Play on episode 8, while
  episode 5 is being fetched, shows "Getting it ready…" until episodes 5 to 7 are done. It never plays the wrong
  episode. File priorities aren't raised for it.
- **Per-episode answers need the file being fetched to be in the library.** `stream_option` returns no stream (and
  so no `episodes`) until that file is indexed, normally on the first answer. Packs whose names give no season
  (bare numbering) have no per-episode list and match as before.
- **Concurrent selectors: fixed in the pre-deploy review.** A viewer's availability poll and a ready-ahead or
  Follow background selection could both send the selection the moment a file list arrived, and the first/last-piece
  toggle is not idempotent. `select_pack_files` now runs one selector per download at a time and toggles only when a
  fresh read says it is off ([GET-AND-PLAY.md](GET-AND-PLAY.md) "Pre-deploy review fixes").
- **A forged `X-Request-ID: ready-ahead`: fixed in the pre-deploy review.** The middleware replaces the request ids
  the services record (`SERVICE_REQUEST_IDS`), so a client's own Play is never taken for an automatic join.
- **Pre-deploy review, also fixed here:** `select_when_ready` no longer stops at 100%, so ready-ahead's join for the
  next episode of a cut-down pack (which reads 100% once its one file is done) is selected; and ready-ahead's
  `record_submission` runs in a thread. Details and tests in GET-AND-PLAY.md "Pre-deploy review fixes".

## Ready-ahead openings (day 26)

Code: `app/readyahead.py` (`ReadyAhead._tend`, `run_forever`). Ready-ahead fetches the opening of what an account
will likely play next and pauses it once that opening is in (`PRIME_BYTES`, 200 MiB). Play then starts from the NAS
and resumes the rest.

Day 38: for the episode after the one an account is watching right now, ready-ahead fetches the WHOLE episode
(states `whole`/`yielded`) if that account said yes to binge-ahead (its own opt-in; openings alone never do), yielding to any Play wait and falling back to an opening without room on the disk. See
GET-AND-PLAY.md "Binge-ahead".

### What production showed (read-only, 2026-11-27)

The opening of a show's S1 E1 grew to 3.5 GB instead of about 200 MiB.
- **The download.** A season pack (`…S01.COMPLETE…`, hash `2b087c45`) with only S01E01 selected: one MKV of
  4,833,700,000 bytes. qBittorrent shows it `stoppedDL` at 73.3%. Its `ready_ahead` row is `primed`. The file holds
  3,539,312,640 bytes on disk.
- **Where the bytes are.** One 4 KB sample per MiB of the file, read in the container: 0 to 3,322 MiB is contiguous,
  plus most of the last 2%. So sequential download and the first/last-piece order worked, and the file selection
  limited it to E01. Production's own `partial._index_ranges` on the file finds the MKV's Tags in its last 1,067 bytes.
- **When it stopped.** It was added at 21:47:21 UTC on 11-26. The file was last written at 22:12:44, and `_warm_probe`
  (which runs right after a pause) wrote both of its `probe_cache` rows at 22:12:45: 25.4 minutes, about 2.3 MB/s.
  The server's unclean reboot came later, at about 22:16, so it did not interrupt the stop.
- **The day before.** The same pack was added at 20:37:25 on 11-25. It was deleted with its data (`ready-ahead-removed`)
  at 21:07:26, exactly `FETCH_TIMEOUT` (30 min) later, and retried after `RETRY_AFTER` (24 h).

### The mechanism

- `_tend` paused only when `stream["ready"]` was true. For an MKV, that means its index ranges are on disk too
  (`partial.readiness`), here the Tags in the file's last piece.
- The byte fallback (`progress × size ≥ 1.5 × PRIME_BYTES`) ran only when the library had no stream for the file.
- So while one last piece was slow, nothing stopped sequential download. The opening ran until that piece came
  (3.3 GB, 11-26) or until the 30-minute timeout deleted it (11-25).
- The suspected causes were each checked against this:
  - **Overshoot between 10 s checks:** about 23 MB at 2.3 MB/s. It is real on a fast swarm (600 MB at 60 MB/s,
    measured below), but it was not this case.
  - **File priorities:** E01 alone was selected.
  - **The reboot:** it came after the pause.

### What changed

- **`PRIME_CAP` (1.5 × PRIME_BYTES, 300 MiB) of the file's start.** Once that much of the start is in without a gap,
  the opening is paused (`primed`), whether or not its index has arrived. Play then resumes it, and qBittorrent's
  first/last-piece order fetches the missing index first, as for any fresh Play. An opening whose index is in still
  stops at PRIME_BYTES and runs the format probe.
  - The start is measured: `stream_option`'s `fraction` is the contiguous head from the file's first byte
    (`partial.readiness`), so it costs no extra qBittorrent call. Counting every byte in (the first version, merge
    desk review) was wrong for a large film. qBittorrent fetches about 1% at each end first, out of order, so a 20 GB
    film's first 300 MiB in held only 157 MB of its start.
  - Before the library has seen the file there is no stream, only the bytes in. The cap is then
    `PRIME_CAP + END_SHARE × size` (2%: both ends' 1%). For production's 4.8 GB episode that is about 400 MiB.
  - That same figure is a ceiling on all bytes in for every opening, with or without a stream (the merge desk's
    second review). One slow piece inside the start held the head at 100 MiB while sequential fetching ran on: 11.4
    GB of a 20 GB film in 600 s, never paused. The opening is then paused with less than 300 MiB of its start,
    so Play waits on that piece as a fresh Play would.
- **Play claiming it during the pause.** The pause (`_prime`) marks the row primed only if it is still fetching.
  When Get & play's `/resume` and `played` came in between, it resumes the torrent again rather than leaving it
  paused under the viewer.
- **qBittorrent down:** the run's traceback is logged once per outage, and the next check waits `TEND_INTERVAL`
  (10 s), not 1 s. Marks for torrents missing from the list are dropped once their row is gone.
- **Paced by speed.** A fetching opening is checked again about when its speed says it reaches the next stop:
  - between `MIN_TEND` (1 s; qBittorrent's list is cached for 1 s) and `TEND_INTERVAL` (10 s);
  - 1 s right after an add, while its speed is unknown.
- **After an app restart,** an opening left fetching is checked 1 s after the loop starts, not after the 30 s start-up
  wait. qBittorrent keeps downloading while the app is down. The first look for new openings still waits for
  `STARTUP` (30 s).
- **After a qBittorrent restart,** a torrent missing from qBittorrent's list drops its row only once it has been
  missing for `ADD_GRACE` (120 s). A restarting qBittorrent may list its torrents as it loads them; an opening dropped
  then downloaded in full once it was listed again. This is not measured on a real qBittorrent; it is a guard.
  - The cost: an opening removed in Downloads keeps its row (and "fetching" in Settings) up to 2 minutes longer.

### Measured in tests

Fake qBittorrent, a fake clock and a fake swarm; `tests/test_readyahead.py`, the day-26 tests. The review round
added a swarm that fetches 1% at each end side by side first.

| Case | Before | After |
|---|---|---|
| Fast swarm, 60 MB/s, index in | paused at 600 MB | paused at PRIME_BYTES + at most 60 MB (one second) |
| Index waiting on a slow piece, 2.3 MB/s | ran 30 min, then `failed` with its data deleted | paused at PRIME_CAP (≤ 23 MB over), kept |
| App restart mid-prime, 60 MB/s, 100 MB in | paused at 1.9 GB | ≤ PRIME_BYTES + 60 MB |
| qBittorrent's list leaves it out for 40 s | row dropped; downloaded with nothing to pause it | kept, paused ≤ PRIME_CAP |
| Get & play after an opening primed by size | (never primed by size) | resumed, row gone, never paused again |
| 20 GB film, 1% at each end first: index in, index late, not in the library | first version: paused with 157 MB of the start | paused with the start at ≥ PRIME_BYTES (3 cases) |
| Get & play's claim lands during the pause | left paused, no row | resumed again |
| qBittorrent down for 60 s while checks run each second | 60 tracebacks | 1, then a check every 10 s |

### Limits

- **A primed opening that qBittorrent itself resumes is still let go.** For example, an unclean restart could lose
  its stop. `_tend` deletes a `primed` row whose torrent is running ("resumed from Downloads"), so the download then
  runs in full. Re-pausing it raced Get & play while `/resume` and Follow called `qbit.resume` before
  `ReadyAhead.played`; they now call `played` first (the merge desk's follow-up), so re-pausing is possible but not
  yet done.
- **Play on an opening primed by size may still wait for its index** (one slow piece), as a fresh Play would. It
  never waits longer than that, and its first 300 MiB are already on disk.
- **Get & play can still race the pause, slightly more often than before.** Checks now run up to every second near
  a stop, not every 10 s, so more of them overlap a press. `_prime` covers a claim made before its row update. The
  one order left (Play's resume reaching qBittorrent just before the pause, its claim just after the row update) is
  closed by the merge desk's follow-up: `/resume` and Follow's claim call `played` before `qbit.resume`
  (`test_resume_claims_the_opening_before_qbittorrent_resumes_it`). A removed download also drops its row at once,
  so a Get & play re-adding the same release isn't tended as the old opening
  (`test_removing_a_download_drops_its_ready_ahead_row`).
- **The production torrent `2b087c45` is left as it is** (agents don't touch production's torrents). It is a valid
  opening: Play resumes it, and its 3.3 GB head plays at once. The owner may keep it or remove it; nothing is lost.

## Tests

- `tests/downloads_page.cjs`: no "null" in finished or paused rows; what members and the admin see; packs; the
  owner-only controls; `timeLeft()` on both pages; `releaseState()` (Downloading / Downloaded).
- `tests/press_play.cjs`: one copy at a time (never two downloading at once, at most four in all), and no
  "null" in the failure panel.
- `tests/admin_activity.cjs`: "Automatic" in the activity log (clean-ups, fetches, folded pairs); sign-in
  protection; "Still working…".
- `tests/downloads_focus.cjs`: `document.activeElement` survives a poll; an unchanged poll writes nothing;
  Active/Finished headings; empty action rows hidden. Uses the small fake DOM in `tests/downloads_dom.js`.
- `tests/downloads_layout.cjs`: real Chromium with the real stylesheets: at 390 px the title gets at least 60% of
  the card and the actions sit below it; at 1440 px they stay beside it (skipped without Chromium).
- `tests/download_polling.cjs`: 10 s when idle, 3 s while downloading.
- `tests/test_downloads_round2.py`: latest add wins; "Removed account" and no inheritance by a re-created name;
  `display_title`; `stuck`; automatic and folded activity; the cached view is read once per interval.
- `tests/test_d26_stuck_downloads.py` (day 26): `is_stuck`'s edges (1800 s exactly and one more; a peer, a seed a
  tracker counts, downloading, queued, checking, finished, paused; a restart, a resume); member A's stuck row and
  member B's view (nothing, or the same truth once B joined); "Ready to play" on A's own ready-ahead opening only;
  the title page's `wait.stuck` on the viewer's own download only. `tests/d26_stuck_downloads.cjs` and
  `tests/d21_polish.cjs` (day 26 case): the row's chip and panel, the title page's words, Availability.
- `tests/test_d27_play_paths.py` (day 27): a player's stream ask resumes the viewer's own paused download, from every
  client (["Day 27: every Play resumes"](#day-27-every-play-resumes)).
- `tests/test_download_permissions.py`: members' view (opaque ids, no owner or path, others' in-progress hidden),
  resume only while watching, someone else's ready-ahead opening stays theirs.
- `tests/test_torrents.py::test_downloads_are_named_like_the_library_and_finished_ones_can_play`.
- `tests/test_downloads_packs.py`, `tests/downloads_pack_episodes.cjs`: round 3 (above).
- `tests/test_readyahead.py`: ready-ahead; the day-26 tests drive `run_forever` on a fake clock against a fake swarm
  ("Ready-ahead openings (day 26)").
- `tests/test_releases.py::test_header_and_connections_read_one_health_model` and
  `test_status_reports_failing_sources`; `tests/test_catalogs.py` (the `failing` field).
- `tests/test_d30_private_download_rows.py`, `tests/downloads_page.cjs`: the family's words, Advanced, and what member
  A learns of member B ("Day 30: Downloads in family words").

## Day 27: Settings says when free space pauses it

Slow catalog team, day 27 (user team F3, r11 and r12). Not deployed when written.

**What the family saw.** With ready-ahead on and a film added to My List, nothing was fetched in 4+ minutes. No
`ready_ahead` row and no log line, while Settings said "Getting your list ready…".

**Mechanism (confirmed).** `ReadyAhead._fill` returns before its first candidate unless the downloads volume has
`min_free_bytes + RESERVE_BYTES` (20 GiB) free (`has_free_space`). The sandbox had 15 GiB free. Settings' sentence was
the web's own: "Getting your list ready…" whenever nothing was primed.

**Change.**
- `readyahead.py` `ReadyAhead.note`, sent as `note` by `GET`/`PUT /api/ready-ahead`. It gives Settings one sentence:
  - with any opening primed: "N titles are ready to play instantly." (as before);
  - with none primed and less free space than `_fill` needs: "Paused: your NAS needs about N GB free to get openings
    ready." N is `min_free_bytes + RESERVE_BYTES` in GiB, rounded up (21 with the default 1 GiB kept);
  - otherwise "Getting your list ready…".
  - With ready-ahead off, `note` is "" and the disk isn't read (review; Settings shows no sentence then).
- Primed openings win, because that sentence is true and the one thing the viewer needs. The threshold is unchanged.
- `app.js` `showAhead` shows `note` (the server's sentence) and no longer builds its own: 64 bytes less gzip.

**Tests.**
- `tests/test_d27_slow_catalog_sheet.py::test_settings_says_when_free_space_pauses_ready_ahead`, 3 cases. Short of
  space shows the pause sentence; with space, "Getting your list ready…"; two primed, the count. It asks `_fill`'s own
  threshold. Fails before: no `note`.
- `tests/d27_slow_catalog.cjs` (headless Chrome): Settings shows the server's pause sentence. Fails before: it said
  "Getting your list ready…".
- `tests/test_readyahead.py`: the two exact answers now carry `note`.

**Limits.** "Getting your list ready…" is still said when there is nothing left to fetch: an empty My List, or every
candidate failed or already in the library. Ready-ahead still logs nothing when it pauses for space. A sandbox on
`/dev/shm` (15 GiB) can never run ready-ahead (user team K3): it now says so in Settings.

## Day 27: pausing or removing a copy someone else holds

The lead's decision (ROADMAP "Lead decisions", 2026-11-27); the privacy side is in SECURITY.md "Day 27: one ownership
rule".

- **What a member sees:** their pause or Remove on their own download answers as always. If another account added or
  joined it since, or is playing it, the row leaves their Downloads and the copy goes on for the others. It comes back
  if they press Play on it again (a join), or once someone adds it anew.
- **What the server does:** nothing in qBittorrent. It writes one hide row in the activity log (`hide-pause-download`,
  `hide-remove-download` or `hide-delete-download`; day 27's were `hide-download`), so the administrator sees who,
  what was asked, and that nothing was paused or removed yet. The administrator's own pause and Remove still act.
- **Who holds a copy** is one helper now, `torrents.ownership`, for Downloads, Back, the race and the magnet guard.
- **Day 28: a hold ends** (SECURITY.md "Day 28: a hold ends"). A hold lasts 7 days after the others' last add, join
  or watch position since the member's add, to the next UTC midnight. A removal asked during a hold waits and is
  carried out then (`torrents.sweep_hidden`, every minute), with its files if the member asked and they are still
  partial. A pause asked during a hold just ends then, and the copy is back on their Downloads. Tests:
  `tests/test_d28_hold.py`.
  - **The merge result's gate** (e3020ca + this change, image `hold-d28`, 2026-11-28 03:00-03:12 UTC, load 2.5-8.9):
    `--only 1,2,3 --calm 6`, 4 runs counted. 3 kept every promise (9 of 9, 0 broken, 0 WebKit wedges). 1 was void:
    the team's own 190 s limit stopped it before any promise was checked. `--only 2 --slow-catalog 25` was kept, with
    first key → first frame 34.64 s (the catalog's 25 s). Evidence: `~/.local/state/clearstream/p0keep-d27/r3-*`.
- **Tests:** `tests/test_d27_ownership.py`.
- **The merge result's gate** (25d2449 + the P0 + this change, image `owners-d27`, 2026-11-28 01:43-01:52 UTC, load
  4.3-5.7): `--only 1,2,3 --calm 6`, 3 of 3 runs, 9 of 9 promises kept, 0 broken, 0 voids, 0 WebKit wedges.
  `--only 2 --slow-catalog 25` was kept, with first key → first frame 34.64 s: the catalog's 25 s (1f13173 gives
  34.52 s). Evidence: `~/.local/state/clearstream/p0keep-d27/r2-*`.

## Day 29: the badge on every page

The owner, verbatim: "download counters on the downloads page button thing only populate when that page is active and
then persists after page is left and only updates when the page is reopened".

- **Cause:** only the Downloads page's own 3 s list poll (`updateDownloads`) wrote the header's count
  (`#active-count`). The poll runs only while that page is open, so the badge was empty until Downloads was opened,
  then kept its last number after you left.
- **Fix, with no new poller:** `GET /api/system/status`, which every page already asks (`refreshStatus`: at sign-in,
  every 2 min, paused while the tab is hidden), now carries `downloading`. That's the asker's own downloads under way
  (not finished, not paused), counted by the Downloads list's own rule (`torrents._shown`, shared with `list_torrents`
  so the two can't disagree). A member never gets the household's count: their own adds and joins, minus any hidden
  from them. The administrator sees every download, as on Downloads. The count reads the 1 s shared qBittorrent list
  within the status's 2 s bound and stores nothing. It's `null` if qBittorrent failed a moment ago, fails or is slow,
  and then the page keeps the count it shows.
- **Freshness:**
  - Every page, from the first load.
  - While something is under way, the status is asked every 30 s instead of 2 min, so a finish shows within 30 s. A
    hidden tab still asks nothing.
  - A page change asks again once the last answer is 30 s old. A Get & play started on the title page (or on
    another device) is in the badge when you close the player.
  - The Downloads page still updates it every 3 s while it's open. One writer (`showActive`) serves both.
- **Apps:** the phone and desktop web share the header button. The phone's tab bar has no Downloads tab. Android and
  iPhone wrap the web app, so they get the fix. The TV web and Roku apps have no Downloads badge.
- **Bytes (app.js, served):**
  - gzip 162,101 of 162,200: 2 B under tip 3623bf1b's 162,103.
  - Brotli 135,348 of 135,400: 44 B under the tip's 135,392.
  - The addition is paid for by trims:
    - `h()` appends a non-Node child directly, which already makes it text.
    - `fmtEta`'s dead "∞" line (its one caller asks only for 0 < s < 8640000).
    - The dead `state.downloadsTimer = null` and a repeated `clearTimeout` in `markDownloadsStale`.
    - A doubled condition in the System page's skeleton.
    - Shorter number literals in the status and Downloads constants.
- **Tests:**
  - `tests/test_d29_downloads_badge.py` (CI image): 3 fail on 3623bf1b (no `downloading`), 3 pass.
  - `tests/d29_downloads_badge.cjs`: 4 fail on 3623bf1b, 6 pass. The failures give the stated reasons: "the badge
    stayed empty until the Downloads page was opened", "asked again in 30 s, not 2 min" (the badge after leaving),
    "the badge waited for the 2-minute status (or Downloads) to see the new download", and one writer. The 2 guards
    pass on both: a hidden tab asks nothing, and an unknown count keeps the count shown.
- **The merge result's gate:** image `p0badge-0e9f4e5` (`git archive` of 0e9f4e50 = 3623bf1b + this change),
  2026-12-02 UTC, `--only 1,2,3,6 --calm 10 --wait-slot 1800`, 2 runs counted, 0 broken, 0 voids, 0 WebKit wedges:
  - **Production's flags** (`--deadline-engine`, `CLEARSTREAM_GREEDY`, `CLEARSTREAM_RACE`), 21:47-21:51, load
    2.0-2.8: 4 of 4 kept. Press → first frame 3.02 s. Promise 2's late checks were not run (they need the fake
    qBittorrent).
  - **Flags off**, 21:51-21:55, load 2.6-3.8: 4 of 4 kept, nothing unchecked. Press → first frame 4.23 s; the late
    checks were 11.35 s (Chrome) and 11.79 s (WebKit).

## Day 30: Downloads in family words

The UX audit of 2026-12-03 (`~/.local/state/clearstream/ux-audit/20261203/notes.md` "Downloads", "Other pages"; done
as the administrator) found Downloads full of plumbing: release names ("The.Lake.S01.720p.Ru.Group"), "0 seeds · 0
peers", the account that added each row and an "Add a magnet link or torrent file" box. The Library's filter offered
"Added by: Removed account". PRODUCT.md: "The family never sees indexers, trackers, codecs"; "not a media server".

**The member view, audited first** (sandbox of production 688d265, two members and the administrator, each with a
download in progress and one finished; SECURITY.md "Day 30: what a member's Downloads and Library show of others"):
a member already saw none of it. Their own rows and everyone's finished ones, by title, "Added by you" on their own,
no magnet box, "Added by anyone / you" in the Library. Nobody saw another member's download in progress. The one leak
was in the answer, not the page: `/api/torrents` sent members the NAS's speeds. It now sends zeros.

**What changed** (ROADMAP "Lead decisions" 2026-12-03, "private download rows"):
- **Everyone reads the family's row**, the administrator included: the title ("Larkspur · Season 1", `download_title`),
  one chip and how far. A finished row's chip is the server's (`list_torrents`: `READY_LABEL` "Ready to play" once its
  library file is found, with Play beside it; `ADDING_LABEL` "Adding to your library" until then; nothing on an
  errored one, whose state says what is wrong). A row on its way reads "18% saved".
- **Advanced** (`#dl-adv`, beside the page's heading, the administrator's only, off on every visit and stored
  nowhere): the release name, sizes in bytes ("18.2% of 4 GB"), seeds, peers and ratio, the seeding "⋯" menu, other
  accounts' names, the NAS's speeds and the magnet/torrent box. `updateTorrentRow` and `updateDownloads` read
  `state.admin && state.advanced`, and `setIdentity` turns it off whenever the account changes (the desk's review: an
  administrator-to-administrator switch kept it), so no other account on the same page inherits it.
- **A copy nobody shares** (`is_stuck`) reads "Waiting for a source." with one button, "Find another
  copy" (the search, then Get & play). The panel's "Remove" went: removing it stays the row's trash icon. The chip keeps
  `STUCK_LABEL` "Not available", which the title sheet and the TV share.
- **The Library's filter** never offers "Removed account" (`collection`: `stats.contributors`). The film's own card
  still says it to the administrator.
- The empty page no longer says "add a magnet link" (the box is behind Advanced), and the speeds lost their hover
  title (their spoken names say it).

**Tests:**
- `tests/test_d30_private_download_rows.py` (CI image): 4 fail on 688d265 (no finished-row label, "Removed account" in
  the filter, the NAS's speeds in a member's answer, the member's finished row without its label). 2 guards pass on
  both: an errored or unfinished row keeps its own words, and member A's whole view (Downloads, Library, filter,
  `?added_by=ben`, the header badge) is the same before and after member B's download in progress and B's cap (shrunk
  to 1) is reached, with A's own add still accepted.
- **Day 30 flake fixed** (the desk; failed 2 of #373's 4 CI runs): the first `/api/torrents` read of a finished
  download starts `indexer.scan_soon()`, and `MediaIndexer.scan()` skips while one runs, so "Ready to play" came after
  the test's second read. The test stubs `scan_soon` (asserting it was asked) and asserts its own scan ran; no sleeps.
- Node: `downloads_page.cjs` (the administrator with Advanced off and on, the stuck row's one button),
  `d20_polish.cjs`, `d26_stuck_downloads.cjs`, `d28_ui_pass.cjs`, `downloads_focus.cjs`, `catalog_r5b_search.cjs`:
  8 fail on 688d265 for the reasons above. Five harnesses gained `#add-panel` in their element maps.

**Bytes** (served, against production 688d265):
- app.js gzip 162,877 of 162,920 (+2 B), Brotli 135,947 of 135,965 (+27 B).
- index.html gzip 9,715 (−3 B), Brotli 8,304 (+8 B). styles.css unchanged.
- Across the two files gzip is 1 B under the base. The additions (the switch, `adv`) are paid for by trims: the stuck
  panel's Remove and its handler, the client's finished-row words (now the server's), the empty page's magnet hint and
  the speeds' hover title.
- Brotli 10 on app.js swings ±150 B with a one-line respelling here (one removal priced +183 B on its own). The
  spelling kept is the one inside the budget; a merge-up will move it again, so the desk should re-measure the merge.

**Hands-on** (the sandbox on production's image with only this change's four files, `up --only`; desktop 1440×900 and
390×844 in Chromium; evidence `~/.local/state/clearstream/private-downloads-d30/shots-before/`, `shots-after/` and
`shots-stuck/`):
- Two members and the administrator. Members read as before, plus "Ready to play" and "18% saved".
- The administrator's default view matches the members': no release names, swarm numbers, account names, magnet box
  or speeds. Advanced brings each one back.
- A stuck magnet (the fake's `no-peers` scenario) reads "Not available · Waiting for a source. [Find
  another copy]".
- After a sandbox account was deleted, the administrator's filter offered the two live accounts only, and Sintel's
  card still said "Removed account".

**The merge result's gate:** the tip was 688d265 (local `origin/main`; this task can't fetch),
so the image is `clearstream-nas:pdl-688d265-*` (sha256:f3c31841…), `git archive` 688d265 plus this change.
`promises.sh --calm 6 --wait-slot 1800`, 2 runs counted, 0 broken, 0 voids, 0 WebKit wedges:
- **Production's flags** (`--deadline-engine`, `CLEARSTREAM_GREEDY`, `CLEARSTREAM_RACE`), 15:29-15:42 UTC, load
  4.3-6.8: 8 of 8 kept. Press → first frame 6.14 s. Promise 2's late checks were not run (they need the fake
  qBittorrent).
- **Flags off**, 15:42-16:00 UTC, load 4.5-8.9 (5 checks taken above load 8): 8 of 8 kept, nothing unchecked. Press →
  first frame 5.40 s; the late checks 11.55 s (Chrome) and 13.98 s (WebKit).

### The merge desk's review (PR #335, 2026-12-02; shipped in 3d66958)

No blocker. Checked: `active_count` applies `_shown` to the list's own `torrents()` read (hidden copies already
dropped, `progress < 1`, `PAUSED_STATES` as `Torrent.paused`), so a member counts only their own adds and Play joins;
the admin's TV / LAN member view holds (the contextvar reaches the gather task); signed-out callers are refused; the
qBittorrent read is a shielded single-flight 1 s cache, `downloads_view` a thread with its 10 s TTL, a timeout answers
`null`. Day 30 round for the badge team (the lead's call), ranked:

1. **A tab you come back to keeps an old count for up to 2 minutes** (`app.js` ~1214): no `visibilitychange`
   refresh; a hidden tab only wakes every 120 s. Refresh on `visibilitychange` when shown and the answer is over 30 s
   old (`statusAt`).
2. **A status call can land right at a press** (`app.js` ~1152, ~1202): `route()` drives the overlays, so opening
   the title sheet or the player refreshes status once it is 30 s old. Skip the hash-change refresh while
   `#player-dialog` is open, or refresh only when `state.view` changes.
3. **A playing Get & play stream polls every 30 s** (it is a download under way): 4× the disk and count reads for a
   whole film. Poll at 120 s while the player is open.

Not covered by a test yet: an unattributed download for a member, and the admin's member view.

## Round 13: one row per title (2026-12-04)

**Symptom:** the same title showed as several Downloads rows: a film grabbed twice, a season's episodes one row each.

**Fix:** the server says which title each download belongs to (`group`, its title without the episode or season:
"Larkspur" for "Larkspur · S1 E2"; a member's rows carry only these words, as their title), and the page lays the copies of
one title out as one row: its name and how many, a disclosure opening onto each copy's own row with its progress and
actions as before (still keyed by hash, so focus and an open disclosure survive the 3 s poll). A title with one copy
is its row as before; Active and Finished group apart.

**Tests:** `tests/d31_downloads_group.cjs` (Chrome: six downloads, three rows; open, three copies each with its bar
and buttons; still open after a poll); `tests/test_r13_typo.py` (the server's `group`).

## Recover the next episode when a request never starts

A scheduled request sat at zero bytes for 37 hours. The tracker listed sources, but none
was connected. The player interpreted the request as a download in progress and suppressed
Up next because there was no file it could open. Find another copy removed the episode
number and searched for the entire series. The Next action also omitted the chooser
callback that a normal Get & play press supplies.

For a catalog episode without an indexed file, the display endpoint skips a transfer only
when Downloads would show it to this viewer, its age is known, it meets the existing
three-minute stuck rule, and it is waiting for metadata or stalled with no connected source,
bytes, progress or download speed. Another matching active transfer still counts. If none
remains, the air date decides. An aired episode can follow the existing Get & play path
with its rights, autoplay, inactivity and closed-player checks. A private transfer still
exposes no file identifier to another member. No transfer is cancelled by the display read.

For a stuck single episode with a unique non-adult catalog match, the server supplies the
series and episode coordinates in the row's optional retry field. Find another copy opens
the version chooser for those coordinates. Ambiguous matches and packs keep search.
If automatic choices fail after Next, the player offers the same chooser. Opening it does
not authorize a download. This does not guarantee that an alternative exists or that a
partly downloaded file is healthy.

Run the server cases with `pytest tests/test_d14_server.py tests/test_d26_stuck_downloads.py`
and the web checks with `node --test --test-concurrency=1 tests/d26_stuck_downloads.cjs tests/d46_stuck_episode_browser.cjs`
from clearstream-nas. Use Chrome for the latter and require zero skips. The browser uses
synthetic answers and stops at the confirmation dialog. Check a current and a stale
request separately before releasing the web app and server together.

The December 17 preflight passed 70 cases across the display, Downloads, autoplay and
Up next suites, then 11 focused cases including the added private-request control.
The focused Node run passed 65 cases. The phone-sized Chrome test reached the right
episode confirmation with zero download submissions. The served-size checks passed on
the release branch and with the web changes applied to the current default branch.
These are pre-release checks. The original request can still finish later, and the
chooser may still list a previously tried source.

### Keeping the fresh request fresh in CI

On December 18 the same case failed on #761 and its dependent #762 (CI 5449 and
5450). The old pytest ID `change5` was the fresh metadata case. The stopped case
was `change9`. The fresh timestamp was evaluated at collection. More than three
minutes later, the server correctly treated that fixture as abandoned. An isolated
rerun created a new timestamp and passed.

A local collection probe subtracted ten minutes from the collected timestamp.
Only the fresh case failed. Cases now have descriptive IDs and store ages, so the
test creates the timestamp with the fake request. All ten passed with the same probe
and 79 tests passed across the display, Downloads and screen relay suites. Neither
the production threshold nor the stopped and private transfer rules changed.
