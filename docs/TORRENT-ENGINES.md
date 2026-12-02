# Torrent engines: the interface, the router and the opening engine's adapter

Status: built on day 27 (2026-11-27) by the engine adapter team, on 425eab8, and finished against the engine's frozen
v1 API by the phase-1 team on f4b6b99 ("Phase 1: the engine team's v1 check", below). Not deployed. The flag is off by
default in the code, and with it off nothing changes (see "Zero change with the flag off").

**The owner's decision (2026-11-27): "adopt the engine natively, default our engine."** The deadline engine is Get &
play's default path once production's compose sets `CLEARSTREAM_DEADLINE_ENGINE=true` (phase 2 prepares that). The
flag is then the rollback switch, and qBittorrent is the safety net on every press ("The safety net", below).

## Purpose

The owner's priority is "a deadline based torrent request engine". The day-27 measurement
(`~/.local/state/clearstream/getplay-d27/REPORT.md`) found that 76 % of Get & play's wait comes after the first bytes
are in. One of two things holds it up. For films, it is one opening piece held by a slow peer. For pack episodes,
it is a file end that is never fetched early. qBittorrent's API has no per-piece deadline, so a sibling team is building the
**opening engine**: libtorrent with `set_piece_deadline`, inside gluetun's network namespace
([OPENING-ENGINE.md](OPENING-ENGINE.md), on its own branch).

This change is the app side. The engine plugs in without the rest of the app caring which engine holds a torrent:
- an interface for everything the app asks of a torrent client;
- a router that knows which engine holds each torrent;
- a flag, off by default.

## The interface (`app/engine.py` `TorrentEngine`)

The interface is a `typing.Protocol` with every call the app makes to qBittorrent today. Every engine answers in
qBittorrent's Web API v2 shapes:
- a `torrents/info` row;
- a `torrents/files` entry;
- `pieceStates`, with 0 missing, 1 requested and 2 have.

Errors are `QbitError` subclasses. So `partial.Pieces`, `readiness`, the gate, `watch` and the routers read every
engine the same way.

| Group | Calls |
|---|---|
| Info and state | `torrents(category)`, `files(hash)`, `properties(hash)`, `piece_states(hash)`, `transfer_info()` |
| Add | `add_magnet(uri, *, save_path, category, trackers, top)`, `add_torrent_file(filename, content, *, save_path, category, top)` |
| Control | `pause(hashes)`, `resume(hashes)`, `delete(hashes, *, delete_files)` |
| Priorities | `top_priority(hashes)`, `set_file_priority(hash, ids, priority)`, `toggle_first_last_piece_prio(hashes)` |
| The queue | `force_start(hashes, value)`, `add_tags(hashes, tags)`, `remove_tags(hashes, tags)` (the speed fixes' force start and its `cs-forced` tag; the opening engine has neither, so its own are no-ops) |
| Deadlines (optional) | `focus(hash, *, file, index, need, position, bitrate, playing)` |

- **The file selection** stays where it is today: `set_file_priority` after the add, as `watch.select_when_ready`
  does for a season pack. The opening engine takes the same call with the same numbers (0, 1, 6, 7).
- **`focus` is the deadline window.** It is the engine's `POST /api/v2/clearstream/focus` (OPENING-ENGINE.md "The
  Clearstream part"):
  - `index`: the byte ranges ffmpeg needs, as in `partial.index_ranges`;
  - `need`: the opening's bytes, as in `partial.start_bytes`;
  - `position`: the gate's read offset;
  - `bitrate`: `partial.byte_rate`;
  - `playing`: whether the gate is serving reads.

  `QbitClient.focus` does nothing: qBittorrent's sequential, first-and-last-pieces-first download is its only
  approximation. Its callers are Play's wait and the gate ("Phase 1", item 1); neither calls it for a download
  qBittorrent holds.
- `QbitClient` (`app/qbit.py`) is the first implementation. It is unchanged except for the no-op `focus`.
- `tests/test_engine_router.py::test_both_engines_and_the_router_take_the_interfaces_full_signatures` checks that
  `QbitClient`, `DeadlineEngine` and `EngineRouter` take exactly the interface's signatures.

## The opening engine's client (`DeadlineEngine`)

`DeadlineEngine` is a `QbitClient`. It keeps the breaker, the one-second shared reads and the per-account reads, and
it refuses beta's agent accounts in the same way. It differs from qBittorrent's client in these ways:
- **The transport is a Unix socket, `/run/engine/api.sock`, with the base URL `http://engine`.** gluetun's firewall
  admits only qBittorrent's 8080, and opening another port means recreating gluetun, which is forbidden. The
  socket's folder is the host's `/run/clearstream-engine` (0770, PUID:PGID), mounted into the app and the engine.
- **Auth:** the `X-Engine-Token` header on every request. There is no cookie login.
- **Adds** carry `clearstream_play=true`, which turns on the engine's deadlines.
- **Before a magnet's metadata arrives**, the real engine answers `files` and `pieceStates` with `[]` and
  `properties` with zeros, as qBittorrent does. The client also accepts a 409 there and turns it into the same empty
  answer.
- **`health()`** answers `{vpn: up|down, interface, listen_port, dht_nodes, torrents, api, ...}` (200 also while the
  VPN is down; only an add answers 503 `vpn_down` then).
- **`force_start`, `add_tags`, `remove_tags`** ask nothing: the engine has no queue and no tags (its API answers 404
  for both), and a Play copy in it never waits for a download slot, which is all force start buys in qBittorrent.

## The router (`EngineRouter`)

With the flag on, `state.qbit` is an `EngineRouter` over `QbitClient` and `DeadlineEngine`. With it off,
`state.qbit` is the `QbitClient` itself. So every caller goes through the router whenever an engine is attached,
and no call site changed (see "The call sites").

- **Adds.** An add with `top=True` goes to the opening engine while `health()` answers, within 2 s (`HEALTH_WAIT`),
  `vpn: up` **and** `api: 1` (`ENGINE_API`, the frozen v1). Only Play (`POST /api/torrents/from-result`) adds with
  `top=True`. Everything else goes to qBittorrent:
  - ready-ahead and Follow (`top=False`), and the race's partners (`app/race.py` adds them with `top=False`);
  - a pasted magnet or torrent file;
  - every add while the engine is down, its VPN is down, it is unreachable, or it speaks another API;
  - an add the engine fails with **any** error (a fault, a 409, a token it no longer takes, no answer within
    `ADD_WAIT`, 5 s).

  Only a refusal of the account (`QbitReadOnly`, beta's refusal of its `beta-` accounts) stands as the answer and is
  never retried on qBittorrent, which would refuse it too. See "The safety net".
- **Routing by hash.** `_held` is the set of hashes the opening engine holds. `files`, `properties`, `piece_states`,
  `set_file_priority` and `focus` go to the engine holding the hash. Lists of hashes (`pause`, `resume`,
  `top_priority`, the toggle, `force_start` and the tags) are split by engine, qBittorrent's share first.
- **The list.** `torrents()` is qBittorrent's list followed by the engine's rows (which carry `engine: "opening"`).
  - The engine is asked beside qBittorrent, for at most `HEALTH_WAIT`. One that didn't answer in time isn't asked
    again for `ENGINE_QUIET` (10 s).
  - If the engine doesn't answer, its last rows stand in with no speed, so a waiting Play never sees its copy
    "removed" and starts another.
  - The `on_torrents` listener (PT-75's last answer for a stall) gets the merged list.
- **`transfer_info()`** is qBittorrent's, plus the speeds of what the engine alone holds.
- **Adoption.** A hash the engine lists that the router didn't add, for example after an app restart, is adopted
  into `_held`.
- **qBittorrent's own parts** stay qBittorrent's: `version()`, the breaker's `_down_until`, `_answered_at` and
  `_failed_at`, and `on_torrents`. So `/readyz` and the status page still describe qBittorrent.

### The hand-over (done by the engine)

The engine hands a finished torrent over itself, inside gluetun's namespace (OPENING-ENGINE.md):
1. `release`;
2. the add to qBittorrent at 127.0.0.1:8080, with `skip_checking` or a recheck, and the skipped files set to 0;
3. it forgets the torrent.

The adapter's part:
- **While both list the hash**, the list never shows two rows, and every call about the hash goes to the engine whose
  row is listed:
  - **the engine's**, while qBittorrent is still taking it (`checkingUP`, `checkingDL`, `stoppedDL`: the cut-down
    pack's recheck). qBittorrent's piece map then reads half-checked, so a viewer would stall on it;
  - **qBittorrent's**, from the moment its row reads complete (`progress` 1) in a seeding state
    (`QBIT_DONE_STATES`: `uploading`, `stalledUP`, `stoppedUP`, `queuedUP`, `forcedUP`, the engine's own
    `handover.DONE_STATES`), and from then on (`_both`), even through a later recheck someone asks for.
- **Once the engine no longer lists it**, the hash leaves `_held`. The same applies when another app process (a
  second screen's app in the tests) saw the hand-over.
- **A delete** of an engine-held hash goes to the engine first, then to qBittorrent (`delete_files` as asked):
  - the engine's delete cancels a hand-over in flight, so the engine never adds the torrent back after
    qBittorrent's delete;
  - qBittorrent's delete takes the copy a hand-over may already have made. qBittorrent ignores a hash it doesn't
    have;
  - a 404 from the engine means it has already handed the torrent over. qBittorrent's delete still runs;
  - an engine that doesn't answer (or not within `ADD_WAIT`) never keeps qBittorrent's delete from running. A copy
    only the engine holds then stays in `_held`, and the delete raises `QbitUnavailable` so the caller says so.

### Rule 13 (privacy)

- **Attribution.** The submission row (`submissions`) is written by the route as before, with the adder's account
  and the hash. The engine, the hand-over and the router never write one. The hash is the same in both engines, so
  every per-account rule that reads `submissions` holds before, during and after the hand-over. The app never re-adds
  a handed-over torrent under anyone's name.
- **The add runs as the adder** (`qbit.ACCOUNT`), so beta's refusals apply to the engine as to qBittorrent.
- **Member B's view** of A's download is the one qBittorrent alone gives, before, during and after the hand-over:
  `test_get_and_play_through_the_engine_stays_the_adders_before_during_and_after_the_hand_over`.
- **New stores**, classified in `app/privacy_manifest.py`:
  - `_held` (`server`): the hashes the engine holds;
  - `_both` (`server`): the held hashes qBittorrent lists complete and seeding too;
  - `_rows` (`server`): the engine's last full list, filtered per account when read, as `state._coming_known` is;
  - `_health` (`member`): the engine's health per account for `HEALTH_TTL` (5 s). A's Play add never spares B's ask,
    and expired entries go at each look with no size cap (an evicting cap would let A's adds cost B an ask).
    Test: `test_b_play_add_asks_the_engines_health_whether_or_not_a_just_pressed_play` (B's asks are 1 whether A
    pressed 0, 1 or 2 times);
  - `Gate._focus_next`, `Gate._focusing`, `Gate._focused` (`household`, as `Gate._reading`): the deadline window per
    file of a download the engine holds, never read by an answer.

  None of them answers a request by itself; the routes filter the merged list per account, as they filter
  qBittorrent's.
- **The engine's own row fields** (`engine`, `deadlines`, `overdue`) reach no answer. The brief and OPENING-ENGINE.md
  asked for `member_view` to drop them. Checked first (card rule 6): every answer is built field by field
  (`routers/torrents._to_torrent`, `watch.availability`'s download dict, `wait_facts`), and no route passes a raw
  torrent row through, so there was nothing to drop and no code was added. The app-level test now asserts none of the
  three keys is in a member's `/api/torrents`, so a later pass-through fails it.
- **The deadline window is work on a download**, so only Play's own wait for a copy the asking account added or
  joined sends one (`watch.availability`: `play` and the hash among the account's own tracked ones). A title sheet's
  look, and another member's Play on the same title, send nothing, whatever hashes they name:
  `test_only_plays_wait_for_the_askers_own_copy_moves_the_engines_window`. Every `focus` call runs in the
  background, so no answer's timing waits on the engine.

## The flag (`app/config.py`)

| Setting | Default | Meaning |
|---|---|---|
| `CLEARSTREAM_DEADLINE_ENGINE` | `false` | `true` attaches the opening engine: `state.qbit` becomes the router, and Play's adds go to the engine while its VPN is up |
| `CLEARSTREAM_DEADLINE_ENGINE_SOCKET` | `/run/engine/api.sock` | The engine API's Unix socket |
| `CLEARSTREAM_DEADLINE_ENGINE_TOKEN_FILE` | none | The 0600 token file mounted into both containers (first line; read like `QBIT_PASSWORD_FILE`). `CLEARSTREAM_DEADLINE_ENGINE_TOKEN` is the inline form |

- **To turn it on** (not done; the lead decides):
  1. Mount `/run/clearstream-engine` at `/run/engine` in the app container, plus the token file.
  2. Set the three variables.
  3. Recreate only the app.
- **Before turning it off again**, let the engine hand over what it holds. With the flag off, the app no longer
  sees the engine's torrents.

## The call sites

**No call site moved textually.** Every caller already reaches the torrent client as `state.qbit` (or `Pieces(state.qbit)` in
`partial.gate_for`). That attribute is now typed `QbitClient | EngineRouter` (`app/deps.py`), so with the flag on
every one of them goes through the router:

| Module | Calls |
|---|---|
| `routers/torrents.py` | the list and transfer info, every add (Play, pasted, file), pause, resume, top priority, delete, files, the PT-60 guards' lists |
| `watch.py` | the pack selection (`files`, `set_file_priority`, pause, the first-and-last toggle), availability's lists, the kept-copy sweep's delete, `transfer_info` |
| `partial.py` | `Pieces` (`piece_states`, the stuck-piece restart's pause and resume and list), `find`'s files and properties |
| `routers/media.py`, `playback.py`, `library.py`, `entertainment.py`, `admin.py`, `health.py`, `system.py` | lists, files, `version` and the breaker's times |
| `readyahead.py`, `follow.py`, `warmup.py`, `trickplay.py`, `health.py` (the monitor) | lists, pause, resume, delete |

The choice, and why: renaming about 100 `state.qbit.` call sites to a new name would have touched every file the
Day 28 speed team is editing (`qbit.py`, `partial.py`, `watch.py`, `torrents.py`) for no behavioural gain. It would
also have broken the suite's test doubles built as `SimpleNamespace(qbit=...)` and its 60 or so reads of
`state.qbit._read_cache`. With the flag off, the object behind `state.qbit` is exactly today's.

**The only edits outside `app/engine.py`:**
- `app/qbit.py`: the no-op `QbitClient.focus`;
- `app/main.py`: `build_state` builds the router when the flag is on (with a token; on without one it logs an
  error and keeps qBittorrent's own client), and takes `engine_transport` for tests;
- `app/deps.py`: the annotation;
- `app/config.py`: the three settings;
- `app/privacy_manifest.py`: the stores above;
- phase 1: `app/partial.py` (`engine_holds`, `Gate.focus` and its callers, `opening(focus=)`,
  `stream_option(focus=)`, the `_unstick` skip) and `app/watch.py` (`file_stream(focus=)`, and `availability`
  passing `focus` for Play's own copies).

## Zero change with the flag off

`build_state` builds the same `QbitClient` with the same arguments and stores it in `state.qbit`.
`test_flag_off_state_qbit_is_qbittorrents_own_client` asserts `type(state.qbit) is QbitClient`.

**The full Python suite**, in the CI image stand-in (`pytest-ffmpeg51.sh --ci --image clearstream-nas:release-66d16c9`,
Python 3.12.16), ran in 8 serial chunks: **2,997 passed, 130 skipped, 7 failed, 3 errors**.
- All 7 failures and 3 errors are the stand-in's environment: the image has no `git`, no `node`, no pytest inside
  `/opt/venv` for subprocesses, and no repo-root `.github/`.
  - `test_ci_testmap.py`: 5 failures;
  - `test_sandbox_d7.py`: 2 failures;
  - `test_sandbox_tools.py`: 3 errors.
- The same three files on a clean export of 425eab8, in the same image, fail with the same 7 and 3.
- The cache lint (`test_platform_privacy_caches.py`) and the timing lint (`test_platform_timing.py`) pass. The new
  test file has no sub-second sleeps, bounds or timeouts.
- `ruff check` (0.11.8, CI's file list plus the new files) passes. `mypy --strict` passes on `app/engine.py`.

**The family promises:** `promises.sh --only 1,2 --calm 6`, on image `clearstream-nas:engine27-425eab8` (425eab8 plus
this change, built from the worktree, id `891abeaa54a7`). Every run is counted:

| Run | P1 Chrome | P1 WebKit | P2 press → first frame | Note |
|---|---|---|---|---|
| 1 | kept, longest stop 0.0 s | kept, 0.0 s | **3.67 s** (4.85 s with the rights question) | load 2.7 at start |
| 2 | kept, 0.0 s | kept, 0.0 s | **3.92 s** (5.11 s) | load 4.0 |
| 3 | kept (first frame 0.54 s) | **void** | not run | the known Linux WebKit silence at the first append: `init.mp4` at 0.35 s, then no media request for 245 s; killed by the team's own 280 s timeout |
| 4 | – | – | – | refused before start: the host's two sandbox slots were taken by other teams |
| 5 | kept, 0.0 s | kept, 0.0 s | **3.83 s** (5.03 s) | P1 taken at load 9.0 (above 8; the kit marks it) |
| 6 (`--only 2 --slow-catalog 25`) | – | – | – | refused before start: sandbox slots full |

So: 3 complete runs (1, 2, 5) kept both promises, with P2 at 3.67–3.92 s. There was 1 WebKit void of the known
first-append kind, and 2 refusals by the host's slot cap. The slow-catalog run was not done.

## Validation of the new code (`tests/test_engine_router.py`, 13 tests on 425eab8; phase 1's in "Phase 1")

What the tests show:
- **Routing:**
  - a Play add goes to the engine with `clearstream_play=true`, and qBittorrent never sees it;
  - its files, piece map, focus, pause and file priority follow the hash;
  - a mixed `pause` is split by engine;
  - the 409 before metadata reads as an empty list;
  - the engine's speed is added to `transfer_info`.
- **What stays in qBittorrent:**
  - fetch-ahead adds (`top=False`) and the flag's Play part off;
  - a VPN down (health's `"vpn": "down"`) and an unreachable engine (the Play add goes to qBittorrent);
  - an engine that stops answering keeps its downloads listed with speed 0.
- **Beta:** a `beta-` account's Play add is refused by the engine client and never falls back to qBittorrent.
- **The hand-over:**
  - while both list the hash, one row (since phase 1: the engine's during qBittorrent's recheck, qBittorrent's once
    it seeds);
  - after the engine forgets it, nothing is left in `_held` or `_both`;
  - a delete goes to the engine first, then qBittorrent, in three cases: engine only, both list it, and the engine
    already forgot.
- **Through the app** (member A adds, member B reads):
  - the engine's add runs as A;
  - the `submissions` row is A's, before and after;
  - A sees one row, B none, before and during the hand-over; once finished it is a library file B sees too, without
    the right to change it (`list_torrents`' rule, as qBittorrent alone gives it);
  - the app never re-adds the torrent.

**Fail-before** (logs in `~/.local/state/clearstream/engine-adapter/`):
- Listing both rows during the hand-over fails 2 tests.
- Deleting in qBittorrent before the engine fails the 3 delete cases.
- `mutations-fail.txt`: 5 failed together.
- Without the module, every test fails on import.

## Limits

- **The first focus of a pack episode** comes from the first Play poll that finds the episode's file in the library
  (`file_stream` → `partial.opening`), not from the pack selection itself (`select_pack_files`). Until that poll
  (usually the same one, at most one poll later) the engine works from its own guess, the largest file's ends.
- **Two viewers of one engine download** move one window: the engine keeps one focus per torrent, so the latest read
  position wins. Watching someone else's downloading film (allowed, `hand_media`) therefore moves the adder's window
  too (see "Presence channels").
- **A resume mid-film** still gets the opening `[0, need)` first: the wait's focus says position 0, as `readiness`
  judges from the file's start; the gate's first read then moves the window to the resume point.
- **Calls during the hand-over's recheck** (pause, resume, file priority) go to the engine, whose row is listed. A
  resume sent then could start the engine's released copy again. Not tested against the real engine.
- **The engine's torrents disappear from the app** if the flag is turned off while the engine still holds some.
- **Real-engine runs:** none from this side. The adapter is tested against a fake of the engine's v1 API (aligned
  with the real engine's `health` and `delete` answers, phase 2's contract notes). Phase 2's contract suite runs the
  adapter's calls against the real engine on its branch.

## Next steps (ranked)

1. **Gate with the flag on** once phase 2's sandbox option lands (`promises.sh --deadline-engine`, coordinated in
   `~/.local/state/clearstream/team/engine-phase.md`): promises 1-3 ×3 and `--only 2 --slow-catalog 25`, then one Get &
   play through the real `opening_engine` API ending in its hand-over.
2. **Swap `FakeOpening` for phase 2's `tests/engine_double.py`** once both are on the default branch.
3. **The stage log (#162)** gains the engine row's `deadlines` and `overdue` (`engine`, `overdue_max`).
   **The status page** gains the engine's `health()` line: VPN, DHT nodes.
4. **Focus at the pack selection** (`select_pack_files`), so a pack episode's index is asked for one poll sooner.
5. **Measure** with the owner's real-download permission (`clearstream-real-getplay-test`): the same 40-press
   method as `getplay-d27/REPORT.md`, flag on against flag off.

## Before the flag is turned on (merge desk review, 2026-11-27)

The flag stays off in production. With it off nothing of `app/engine.py` is in the path, and the token file is never
read: a missing one named early stopped start-up before the review fix. Each of these must be fixed, with a test,
before `CLEARSTREAM_DEADLINE_ENGINE=true` anywhere.

**State after phase 1 (f4b6b99 + phase 1):** items 1, 2, 3, 4 and 6 are fixed, each with a test that fails before
("The safety net", and item 6 in "Phase 1"). Item 1's breaker trip on a read timeout isn't done: the router's own
`ENGINE_QUIET` covers the list instead. Item 5's notes stand. The list as the desk wrote it:

1. **A hung engine slows every list** (`engine.py` ~196-203). `router.torrents` waits for qBittorrent, then for the
   engine, and a read timeout never trips the breaker. An engine that accepts and never answers adds the whole timeout
   (10 s by default) to every `torrents()` call: 34 call sites, including Get & play's polls.
   - Put the engine's list under `asyncio.wait_for(..., HEALTH_WAIT)`, or run it beside qBittorrent's, and use the
     last rows on timeout.
   - Trip the breaker on a read timeout.
2. **With the engine dead, a handed-over torrent can't be deleted** (`engine.py` ~288-295). A hash in both `_held` and
   `_both` asks the engine first and raises `QbitUnavailable`, so qBittorrent's delete never runs. That affects a
   user's delete, PT-60's removal and the kept-copy sweep. Ask the engine only for `_held - _both`, and on
   `QbitUnavailable` log and still delete in qBittorrent.
3. **Only `QbitUnavailable` falls back** (`engine.py` ~254-257). An engine 5xx or 409, or a token rejected after
   health, fails Get & play where qBittorrent would have worked. Fall back on any `QbitError` except `QbitReadOnly`.
4. **The flag on with an empty token isn't refused** (`main.py` ~76-84). Refuse start-up, or log and keep the plain
   qBittorrent client.
5. **Notes:**
   - `on_torrents` runs on every router `torrents()` call, skipping the client's once-per-answer dedupe.
   - An engine add that times out after the engine accepted it falls back to qBittorrent, and both download until the
     hand-over.
6. **The router doesn't forward the speed fixes' calls** (merge desk, on the merge with 229a4cd). `EngineRouter` has no
   `force_start`, `add_tags` or `remove_tags`. With the flag on, `watch._force` sees no `force_start` and skips it, so
   Play's copy is never force-started and `sweep_forced` can't release a tagged copy. Forward them to qBittorrent for
   its hashes, and add them to the interface test.

## Phase 1: the engine team's v1 check (day 27, on f4b6b99)

The to-do list from OPENING-ENGINE.md "Checked against the adapter" (rows 3, 4, 6 and 7), the merge desk's items above,
and the owner's decision that the engine is Get & play's default path.

### 1. The deadline window (`focus`), row 7

Nothing called `focus`, so with the engine on, a pack episode's index came late again: the engine only guesses the
largest file's ends. Now two places tell the engine what the viewer needs next, both through `partial.Gate.focus`:

| Caller | When | What it sends |
|---|---|---|
| Play's wait (`watch.availability` with `play`, the route's `plan=true`) → `stream_option`/`file_stream` → `partial.opening(focus=True)`, the stage that computes `readiness` and `index_ranges` | each poll, for the asking account's own copies only, unless the gate is already playing that file | the file, `index_ranges` (`[]` while unknown: the engine guesses the tail), `need` (the poll's `need_bytes`), position 0, `playing: false` |
| The gate (`Gate._serve`, `Gate._stream`), playback reads only (not the warm-up probe's) | a read opens or seeks; every `FOCUS_EVERY` (2 s) while it reads or waits for a piece; once at the last read's close | the read offset, `playing: true`; at the close the last offset, `playing: false` |

- Each call carries `bitrate` (`partial.byte_rate` from the file's probe) when known, and the order the engine gives
  deadlines in is its own: index ranges, the opening, then about 60 s ahead of the read position.
- **In the background, one call per file at a time.** A newer window replaces one not yet sent, so the last always
  arrives (the close's `playing: false` included), and no answer or read ever waits on the engine.
- **Nothing at all** (not even a task) for a download qBittorrent holds, with the flag off, or on beta
  (`Pieces.automation`, `CLEARSTREAM_QBIT_AUTOMATION=false`): `partial.engine_holds` is false whenever `state.qbit` is
  qBittorrent's own client.
- A `focus` the engine refuses (409 before a magnet's metadata) or doesn't answer is logged at info and dropped; the
  next poll or read sends the window again.

### 2. The stuck-piece restart, row 4

`Pieces._unstick` never stops and starts a torrent the engine holds (`engine_holds`): its deadlines already ask a
second peer for a late piece, and a restart would only drop its peers. qBittorrent's torrents restart as before.

### 3. Rows while both list a hash, row 3

The engine's row and calls stand until qBittorrent's row reads complete and seeding ("The hand-over", above).

### 4. Adds only to an engine that speaks v1, row 6, and the safety net

#### The safety net

The engine is now the default path, so every way it can fail must leave the press in qBittorrent:

| The engine… | Play's add | Test |
|---|---|---|
| is unreachable, or its VPN is down | qBittorrent | `test_with_the_engine_down_a_play_add_goes_to_qbittorrent` |
| answers health without `api: 1` (none, or an announced v2) | qBittorrent, with a warning | `test_play_adds_go_to_the_engine_only_while_its_health_speaks_api_1` |
| doesn't answer health within `HEALTH_WAIT` (2 s) | qBittorrent | (as unreachable) |
| fails the add: a fault (500), a 409, a token it no longer takes (403) | qBittorrent | `test_any_engine_add_error_falls_back_to_qbittorrent_so_a_press_is_never_stranded` |
| takes the add but never answers | qBittorrent after `ADD_WAIT` (5 s); that account's next press for `HEALTH_TTL` goes straight there | `test_an_engine_add_that_never_answers_goes_to_qbittorrent_within_its_bound` |
| refuses the account (`QbitReadOnly`, beta's `beta-`) | refused, never retried | `test_a_beta_accounts_play_add_is_refused_and_never_falls_back_to_qbittorrent` |
| hangs on its list | every list answers within `HEALTH_WAIT`, then for `ENGINE_QUIET` (10 s) without asking, from its last rows | `test_a_hung_engine_costs_one_list_its_bound_and_never_every_list` |
| is dead when a handed-over copy is deleted | qBittorrent's delete still runs | `test_with_the_engine_dead_a_handed_over_copy_is_still_deleted_in_qbittorrent` |
| has no token configured (flag on) | qBittorrent's own client, an error logged at start | `test_flag_off_state_qbit_is_qbittorrents_own_client` |

- **Health is reused for `HEALTH_TTL` (5 s) per account**, up or down, so a burst of presses costs one ask. Per
  account, not shared: one member's press never spares another's ask (rule 9).
- An add the engine took but answered after `ADD_WAIT` downloads in both until the hand-over. The engine doesn't add a
  hash qBittorrent already holds, and it drops its copy once qBittorrent's is done (OPENING-ENGINE.md "The hand-over").

### 5. Privacy (rule 9)

See "Rule 13 (privacy)" above: the health cache's A/B test, the engine's row fields (nothing to drop; now asserted),
and the window sent only for the asker's own copy.

#### Presence channels (the lead asked each wiring's to be flagged, 2026-11-27)

None of these reveals what anyone searched, watched or downloaded. They are listed for the timing-noise team:
1. **Watching someone else's downloading copy moves its window.** When B plays A's engine-held download (allowed: the
   availability answer offers it, `hand_media`), B's gate reads send the window to B's position. A's download then
   fetches around B's position, and A could notice their own copy slowing or stalling. That tells A someone else is
   watching their download, not who. qBittorrent has the same class today: B's reads move nothing there, but the
   gate's `opened` hook lowers a queue jump in another file of the torrent.
2. **The engine's quiet window** (`ENGINE_QUIET`) is shared, but only a hung engine opens it, and any list call
   (background loops every few seconds included) would. It is a server condition, not a member's action.
3. No others found. The health cache is per account, the per-hash reads are shared within an account only
   (`QbitClient._read`), and every `focus` runs in the background, so no answer's timing depends on it.

### 6. Force start, tags and the race

- **What they mean for an engine torrent: nothing, explicitly.** The engine has no queue (`addToTopOfQueue` is
  ignored) and no tags. `DeadlineEngine.force_start`, `add_tags` and `remove_tags` ask nothing; the router sends
  qBittorrent its share and the engine's share nowhere.
- So with the flag on:
  - Play's engine copy: `watch.force_now` reads the list and changes nothing, on or off. `sweep_forced` never finds
    an engine row (no `cs-forced` tag), and the hand-over adds the copy to qBittorrent untagged and not forced.
  - A qBittorrent copy (a join, a race partner, the race's reserve taking over, `race._force_press`): force-started,
    tagged and released exactly as with the flag off.
- Before this, with the flag on, `watch._force` saw no `force_start` on the router and skipped **every** copy, and
  `sweep_forced` raised `AttributeError` (not a `QbitError`), stopping `keep_sweeper`'s loop.
- **The race** (`CLEARSTREAM_RACE`; day 28: partners go to the engine too, "Day 28: the race and the warms through
  the engine" below): the press's own copy goes to the engine, its partners to qBittorrent
  (`top=False`). The race pauses, resumes and removes copies by hash through the router, which routes each to its
  holder.
- Tests: `test_force_start_and_tags_reach_qbittorrent_for_its_copies_and_ask_nothing_of_the_engine`,
  `test_watchs_force_start_and_its_sweep_with_the_engine_on`.

### Validation

`tests/test_engine_router.py`: **24 tests (32 with their cases)**, 13 of them new. In the CI image
(`pytest-ffmpeg51.sh --ci --image clearstream-nas:release-66d16c9`):
- **Fail before:** with phase 1's app changes taken out (`app/engine.py`, `app/partial.py`, `app/watch.py`,
  `app/main.py`), **21 of 32 cases fail**, each for its behavioural reason: qBittorrent's half-checked row listed; a v2
  engine taken; a 500/409/403 add failing the press; health asked on every add; `AttributeError` on the router's
  missing calls; the engine stopped and started; no focus at all (`TimeoutError`, or Play's wait passing no
  `focus`); a hung list or add waiting it out; a delete raising with qBittorrent's copy still there; an empty token
  building the router. The two `opening(focus=)` tests fail on the missing keyword. Logs:
  `~/.local/state/clearstream/engine-phase1/fail-before.txt`.
- **After:** 32 of 32 pass. On f4b6b99 + phase 1, every test file that reaches the gate, `Pieces`, `opening`,
  `stream_option`, force start, the manifest, `build_state` or the router (39 files), plus the timing lint and
  `tests/test_opening_engine.py`: **408 passed, 4 skipped, 0 failed** (`~/.local/state/clearstream/engine-phase1/final.txt`).
  The full suite was not run.
- Five other tests' fakes of `stream_option`/`opening` now take the real signature (`focus`): `test_d21_download`,
  `test_d27_race`, `test_playnow_pack_opening`, `test_releases` and `test_security_d4_media`.
- `ruff check` 0.11.8 clean on every changed file; `mypy --strict app/engine.py` clean.

**The family promises, flag off, on the merge result** (`clearstream-nas:engine27p1-f4b6b99`, f4b6b99 + phase 1).
Every run is counted:

| Run | P1 Chrome | P1 WebKit | P2 press → first frame | P3 hand-off | Note |
|---|---|---|---|---|---|
| 1 (`--only 1,2,3 --calm 6`) | kept, longest stop 0.0 s | kept, 0.0 s | **3.75 s** (4.92 s with the rights question) | 0.00 s skipped | load 3.7 at start |
| 2 | kept, 0.0 s | kept, 0.0 s | **3.80 s** (4.90 s) | 0.00 s | load 4.3 |
| 3 | played (first frame 0.55 s), not judged: the run was killed | **void** | not run | not run | WebKit never left the page's setup (no media request), the known start wedge. My 290 s `timeout -s KILL` ended `promises.sh` but not its play: WPEWebProcess ran on at 282 % CPU for about 15 minutes, with the host's load at 19 while the family streamed, until the lead flagged it and I stopped it by pid. |
| 4 | kept, 0.0 s | kept, 0.0 s | **3.75 s** (4.93 s) | 0.00 s | P1 taken at load 10.8 (above 8; the kit marks it) |
| 5 (`--only 2 --slow-catalog 25`) | – | – | **4.00 s** (5.19 s) | – | WARN: first key → first frame 34.72 s (over 15 s), at load 12.1: the search's catalog requests were held 27.6 s at the app (the kit's 25 s per fetch), `/api/library?q=` 16.0 s. That path is not touched here; reported for triage |

So: 4 complete runs kept every promise they ran, with P2 at 3.75-4.00 s. One WebKit void of the known start-wedge
kind. **Not gated with the flag on**: phase 2's sandbox engine isn't on the default branch yet.
Logs: `~/.local/state/clearstream/engine-phase1/gate/`.

### Phase 1 review (merge desk, 2026-11-27): more before the flag goes on

Flag off: no findings beyond a NIT. `opening()` builds `gate.reading()` and `_refocus` calls `focus()` per 256 KB chunk
before bailing out; check `engine_holds` first in both (`partial.py` ~1026, ~661).

7. **MAJOR: a press is stranded when the engine takes an add, then dies before its next list** (`engine.py` ~260,
   ~328). The hash is in `_held` but not in `_rows`, so it drops out of `torrents()`, every call goes to the dead
   engine, and nothing re-adds it to qBittorrent. Fix: keep the add callable per held hash until the engine lists it.
   If the engine stays unreachable about 2×`ENGINE_QUIET` and qBittorrent doesn't list it, call `to_qbittorrent()`
   and drop it from `_held`.
8. **MAJOR: an add the engine accepts after `ADD_WAIT` lives in both clients** (`engine.py` ~328). Pause, file
   priority and force start reach only the engine, while qBittorrent's copy downloads the whole torrent, and both
   write the same `/downloads` files. Fix: on TimeoutError, background `opening.delete([digest], delete_files=False)`
   before the qBittorrent add, or route a `_fallen` set to qBittorrent.
9. **MAJOR, and cross-member: Play's wait on another episode of the same pack resets the playing member's window**
   (`partial.py` ~1026; the engine keeps one focus per torrent, `opening_engine/engine.py` ~197-199). A plays E2 and B
   waits for E3, so they thrash every 2 s and both stall. Fix: skip the wait's focus while anything in that torrent
   is being read, or keep focus per file in the engine. This is a second presence channel (SECURITY.md).
10. **MINOR:**
   - A hung engine makes each piece-map ask wait the full 10 s timeout: bound `piece_states`, `files` and
     `properties` for engine hashes with `HEALTH_WAIT`.
   - Health that answers while adds hang costs each account 5 s on its first press: per account by design (rule 9);
     write it down, or add a server-scope breaker.
   - `_send_focus` exceptions other than `QbitError`/`OSError` are never retrieved (`partial.py` ~659).
   - NITs: `_focused` is never cleared after a cancelled Play; `torrents()` doesn't catch a ValueError from engine
     JSON.

**State after round 2** (on 1f13173): items 7, 8 and 9 are fixed adapter-side, each with a test that fails before;
item 10's first, third and fourth bullets and the flag-off NIT are fixed; item 10's second is written down. Details in
"Round 2", below.

## Round 2: the flag-on MAJORs (day 27, on 1f13173)

### Item 7: a press the engine took and never listed

- The router keeps each Play add the engine took (`_pending`: when, the adder's account, and the very same add to
  qBittorrent: the magnet or `.torrent`, save path, category, `top`) until the engine lists the hash.
- After each list (`_settle`):
  - listed by the engine: the add is the engine's, kept no longer;
  - not listed for `PENDING_WAIT` (2 × `ENGINE_QUIET` = 20 s), whether the engine answers without it or not at all:
    re-added to qBittorrent;
  - at once when the engine's connection failed (its client's breaker is open: the process is gone).
- The re-add runs in the background **as the adder** (beta's refusals and the audit stay theirs), whoever's list
  noticed it, and no answer waits on it. The hash then counts as fallen back (item 8), so a copy the engine still has
  when it comes back is removed from it without its files.
- Test: `test_a_play_add_the_engine_took_and_never_listed_is_re_added_to_qbittorrent_as_the_adder` (engine dies;
  engine forgets).

### Item 8: no copy in both clients

- Every Play add that falls back after reaching for the engine (any error, or no answer within `ADD_WAIT`) marks the
  hash `_fallen` for `FALLEN_KEEP` (10 min). Such a hash is qBittorrent's whatever the engine says: its calls go
  there, and the engine's row for it is never merged or adopted.
- The engine copy is removed with `delete(deleteFiles=false)` (`_drop`): at the fall-back itself (it took the add
  before the router gave up), and again at any list that shows it (it took the add after). The files stay:
  qBittorrent's copy writes the same files under the same save path. A user's delete of a fallen hash drops any
  engine copy too.
- Chosen over an idempotency token, which would need an engine API change (v1 is frozen) and still leave the case
  where the engine took the add before the timeout.
- Test: `test_an_add_the_engine_takes_late_never_lives_in_both_clients`, both orders.

### Item 9: two members on two episodes of one pack

- **Confirmed on the engine** (`opening_engine/engine.py` `Engine.focus`): v1 keeps **one window per torrent**, and a
  focus naming another file clears every deadline (`clear_piece_deadlines`). So the thrash was real, and no adapter
  change can give two files of one torrent fair deadlines on today's engine.
- **The adapter's fix for v1** (`Gate.focus`, `Gate._windows`): one file of a torrent holds its window.
  - The file being read holds it, and nothing else moves it while it is read: not another member's Play wait, nor
    their reads of another episode.
  - A file Play only waits for holds it for `WINDOW_HOLD` (10 s) after its last ask, and a playing read takes it from
    a mere wait.
  - When the holder's last read closes, the window is free at once, and the other file's next read or poll takes it.
  - So the member already watching keeps their deadlines. The second member's episode downloads without deadlines
    until then, with the engine's normal order (as with qBittorrent).
- **Per-file windows** need the engine. The proposal, sent to phase 2 (`engine-phase.md`, 19:15), is v1-compatible:
  the same endpoint and body, `api` stays 1. The engine keeps one window per `file`, a call moves only its file's
  window, the plans are merged by deadline time so two files interleave fairly, and a file's window ends when it
  isn't playing and is older than `PLAYING_STALE`, or when the file's priority goes to 0. The engine announces it in
  health as `"focus": "file"`. The adapter reads that (`DeadlineEngine.focus_per_file`) and then sends every file's
  window. Until then, the rule above holds.
- Test: `test_two_members_on_two_episodes_of_one_pack_never_reset_each_others_window`, for both engines (the v1 case
  fails before: E2's window went out while A read E1).
- **Rule 9:** B never moves A's window, and nothing B sees names A's episode. The presence channel that remains
  (SECURITY.md names it): B's episode of a pack someone else is watching gets no deadlines until they stop, so B could
  notice it slower, that is, that someone is watching something in that pack, not what. With per-file windows, A's and
  B's deadlines share one swarm: each could notice the other's activity as speed, never the episode.

### Item 10

- Per-hash reads of an engine hash (`files`, `properties`, `piece_states`) are bounded by `HEALTH_WAIT`, then
  `QbitUnavailable` (the gate serves the last map). Test: `test_a_hung_engine_holds_a_piece_map_ask_only_its_bound`.
- `_send_focus` logs any other exception instead of leaving it unread. `_focused` is set by reads only, so a
  cancelled Play's wait leaves nothing. `torrents()` treats a non-JSON engine answer as no answer.
- Health that answers while adds hang costs each account one `ADD_WAIT` (5 s) on its first press, then 5 s of
  presses straight to qBittorrent. It is per account by design: a shared breaker would let one member's press change
  another's timing (rule 9).
- The flag-off NIT: `_refocus` and `opening()` check `engine_holds` before anything else.
- Also: `DeadlineEngine._add` takes the `tags` parameter `QbitClient._add` gained (the greedy layer's), which
  `mypy --strict` flagged on the tip.

### Not done in round 2

- The engine side of per-file windows (`opening_engine/**` is phase 2's).
- The contract suite and `tests/engine_double.py` (phase 2, c545cb6) aren't on the tip, so these tests run against
  `FakeOpening` only.

### Round 2: validation

- `tests/test_engine_router.py`: **28 tests (39 with their cases)**; round 2 adds 4 (7 cases). With round 2's
  `app/engine.py` and `app/partial.py` taken out, **6 of the 7 new cases fail**, each for its reason: no re-add to
  qBittorrent (both the engine that dies and the one that forgets), the engine's late copy listed and kept (both
  orders), E2's window sent while A read E1, a hung piece-map ask. The per-file case passes before (nothing to fix
  there). Logs: `~/.local/state/clearstream/engine-phase1/r2/fail-before.txt`.
- On 1f13173 + round 2, the 40 related test files plus the timing lint and `tests/test_opening_engine.py`: **426
  passed, 4 skipped, 0 failed**. `ruff` clean on the changed files; `mypy --strict app/engine.py` clean.
- **The family promises, flag off, on the merge result** (`clearstream-nas:engine27p1r2-1f13173`). Every run is
  counted. Each run went through a wrapper that kills its whole process group at a deadline (round 1's orphaned
  WebKit play).

| Run | P1 Chrome | P1 WebKit | P2 press → first frame | P3 hand-off | Note |
|---|---|---|---|---|---|
| 1 | – | – | – | – | refused before start: the host's 2 sandbox slots were other teams' |
| 2 | kept, 0.0 s | kept, 0.0 s | **3.90 s** (5.09 s) | 0.00 s | load 5.0 |
| 3 | kept, 0.0 s | kept, 0.0 s | **3.96 s** (5.16 s) | 0.00 s | load 6.1 |
| 4 | kept, 0.0 s | kept, 0.0 s | **3.96 s** (5.15 s) | 0.00 s | load 4.8 |
| 5 (`--only 2 --slow-catalog 25`) | – | – | **3.99 s** (5.17 s) | – | WARN first key → first frame 34.60 s, at load 4.7 this time (12.1 in round 1): the search waits for the slow catalog. Not this change's path; reported for triage |

- **Not gated with the flag on**: phase 2 (c545cb6, `promises.sh --deadline-engine`) isn't on the tip.

### Round 2: the merge desk's review (2026-11-28, on tip 25d2449)

An independent review of round 2: no blocker; nothing reachable with the flag off (`EngineRouter` is never built).
- **MAJOR, fixed by engine phase 2 round 2:** the router's automatic drop (`delete` with `deleteFiles=false`) of a late
  engine copy reached the engine's `remove()`, which cancelled a hand-over in flight into a qBittorrent delete WITH its
  files. Phase 2 round 2 (#187, item 4) makes only a delete with files do that. Round 2 must not go on without it.
- **MAJOR (part fixed by the desk):** a fallen-back Play add (`_fallen`) deleted by a member with its files sent the
  engine's late copy a delete without files, so what the engine wrote stayed on disk. It now goes with the files the
  caller deletes (`test_a_delete_with_files_of_a_fallen_back_add_takes_the_engines_late_copy_with_its_files`).
  **Still open before the flag goes on (the lead, 2026-11-28: the phase-1 team's round 3, a step-4 condition):** when the fall-back's own qBittorrent add fails (or a rescue's add fails,
  logged only), the engine's late copy is still dropped without its files and nothing holds them: partial files stay
  under the save path, and no sweep removes them. Drop without files only once qBittorrent lists the hash, or remove
  with files when qBittorrent's add was refused for a reason other than a duplicate.
- **Fixed by the desk:** a second press of a hash still in `_fallen` went to a live engine and cleared the guard
  (both clients again): it goes to qBittorrent (`test_a_second_press_of_a_fallen_back_hash_goes_to_qbittorrent`). A
  delete forgets a pending rescue, so a cancelled press is never re-added to qBittorrent. `_pending` is `member` in the
  privacy manifest (it holds the adder and the adder's add). `Gate._windows` evicts the least recently used torrent.
- **Open (documented, flag on):** `_fallen` and `_pending` live in memory. After an app restart (or once `_fallen`'s
  10 min pass while the engine hung) a late engine copy is adopted next to qBittorrent's copy of the same files; a
  press the engine took and then lost before the restart strands as before round 2. At start-up, drop (without files,
  as above) engine hashes qBittorrent also lists that aren't complete.
- NITs: item 9's v1 negative assertion waits a fixed 3 × WAIT_POLL × 4 and would pass if B never asked; count B's asks.
  `tests/test_playnow_queue.py`'s `old_add` fake lacks `tags=`.

## Round 3: the step-4 conditions (day 27, on f200f52)

Two flag-on items from the desk's reviews (OPENING-ENGINE.md "The merge desk's review of round 2", and "Still open
before the flag goes on" above). Both are fixed in the router, so they hold whatever engine version runs.

### 1. A member's removal during a hand-over

- **Confirmed** (`opening_engine/engine.py` `remove`, `handover.hand_over`): an engine delete without files marks the
  hand-over job cancelled with `delete_files=False`, and the job then still adds the copy to qBittorrent and finishes
  its steps there. That is by design for the router's own drop (item 8: qBittorrent owns the copy). For a member's
  "remove, keep files" it is wrong: the app's qBittorrent delete ran before the hand-over's add, found nothing, and
  qBittorrent kept seeding what the member removed.
- **The fix** (`EngineRouter.delete`, `_removed`, `_follow_removal`): the router remembers each engine copy a member
  removed for `REMOVED_KEEP` (10 min), with the remover, the time and `delete_files`. When qBittorrent lists the hash
  (the hand-over's add landed), the removal follows it there, as the remover, with or without files as asked.
- **The ownership rule** (the P0 rounds' `torrents._others_took_part`): the route already decided the removal. Only
  what happened since can change that, so the router asks `torrents.claimed_since` (another account added or joined
  it since the removal: the same submissions rule). If so, the copy is theirs and stays. A fresh add of the hash
  through the router also ends the removal. (The brief's `torrents.ownership()` doesn't exist; this is the rule it
  names.)
- With files, the engine's job already takes qBittorrent's copy out (phase 2 round 2); the router's follow-up is then
  a no-op delete.
- Tests: `test_a_removal_during_a_hand_over_follows_the_copy_into_qbittorrent_unless_someone_wants_it` (keep files,
  with files, another account added it since), `test_adding_a_removed_hash_again_stops_its_removal_from_following_it`
  (a guard: passes before too).

### 2. The fall-back's own qBittorrent add fails

- **Confirmed:** `_fall_back` dropped the engine's copy (without files) **before** the qBittorrent add. When that add
  failed (refused, or a rescue's add, which was only logged), what the engine had written for the press stayed under
  the save path, held by nobody.
- **The fix** (`_fall_back_add`, `_abandon`, `_discard`):
  - the engine's copy is dropped without files only **after** qBittorrent took the add;
  - if qBittorrent refuses it too, the hash is abandoned, and the engine's copy goes **with** the files it wrote for
    that press, whether the engine took the add before the fall-back, after it, or lost it before a rescue;
  - never files anyone else holds: if qBittorrent lists the hash after all, they are qBittorrent's, and the copy goes
    without them; if `torrents.shares_files` (library included, wired by `build_state`) says the files are, contain or
    are inside another download's or an older library file's, they stay. A bare router with no hook keeps them;
  - **the press is told:** the fall-back's error goes to the add's caller (the route answers it, and the page says
    the press failed or starts its next copy). A rescue's refusal is logged as an error, and the hash is then in
    neither list, so the waiting Play sees its copy gone, as for a removed copy.
- Tests: `test_when_qbittorrent_refuses_the_fall_back_too_only_the_engines_own_files_go_and_the_press_fails` (taken
  before, taken after, shared files, qBittorrent holds it after all, the rescue's add),
  `test_build_state_wires_the_routers_ownership_rules`.
- **Contract:** `tests/test_engine_contract.py::test_a_delete_with_files_takes_what_the_engine_wrote` (the call
  `_discard` relies on): passes on the real engine (`--libtorrent`) and `OpeningDouble`; `FakeOpening` keeps no files
  (a recorded drift).

### Privacy

- `_removed` holds the remover's account and is `member` in the privacy manifest. Its follow-up runs as the remover,
  in the background, whoever's list noticed it, and no answer waits on it. `_abandoned` and `_following` are `server`.
- No new presence channel: the follow-up and the discard are background work triggered by a list, invisible in any
  answer's content or timing.

### Round 3: validation

- `tests/test_engine_router.py`: **34 tests (51 with their cases)**, round 3 adds 4 (10 cases). With round
  3's `app/engine.py`, `app/main.py` and `app/routers/torrents.py` taken out, **8 of the 10 new cases fail**, each for
  its reason (no follow-up into qBittorrent, the ownership rule never asked, the engine's copy dropped without its
  files, the shared-files rule never asked, the hooks missing). The 2 guards pass before, as they should (a re-add
  stops a removal; a hash qBittorrent holds keeps its files). Logs: `~/.local/state/clearstream/engine-phase1/r3/`.
- On f200f52 + round 3: 44 related test files plus the timing lint and `tests/test_opening_engine.py`: **486 passed,
  24 skipped, 14 xfailed, 0 failed**. The contract suite with `--libtorrent`: 42 passed, 14 xfailed. `ruff` clean;
  `mypy --strict app/engine.py` clean.
- **The family promises on the merge result** (`clearstream-nas:engine27p1r3-f200f52`; flag on with `--deadline-engine`,
  the engine built from this checkout, sha256:95388ca4…). Every run is counted, each in its own process group with a
  hard deadline:

| Run | P1 Chrome | P1 WebKit | P2 press → first frame | P3 hand-off | Note |
|---|---|---|---|---|---|
| ON 1 | kept, 0.0 s | kept, 0.0 s | **6.98 s** (8.08 s) | 0.00 s | WARN first key → frame 17.56 s: the two catalog searches held 8.6 s at the app, no slow catalog set (load 3.5); not in ON 2-3 |
| ON 2 | kept, 0.0 s | kept, 0.0 s | **5.34 s** (6.54 s) | 0.00 s | load 4.0 |
| ON 3 | kept, 0.0 s | kept, 0.0 s | **7.13 s** (8.31 s) | 0.00 s | load 5.3 |
| ON `--slow-catalog 25` | – | – | **5.86 s** (7.04 s) | – | WARN first key → frame 36.48 s: the kit's 25 s per catalog fetch, as flag off |
| OFF 1 | kept, 0.0 s | kept, 0.0 s | **4.09 s** (5.26 s) | 0.00 s | load 4.8 |
| OFF 2 | kept, 0.0 s | kept, 0.0 s | **4.08 s** (5.27 s) | 0.00 s | load 4.7 |
| OFF 3 | kept, 0.0 s | kept, 0.0 s | **4.12 s** (5.31 s) | 0.00 s | load 4.1 |
| OFF `--slow-catalog 25` | – | – | **4.05 s** (5.22 s) | – | WARN first key → frame 34.62 s (as rounds 1-2) |

  So: 8 of 8 runs kept every promise; no void, no break, no wedge. Promise 2 through the engine is 1.3-3.0 s behind
  flag off in the kit (phase 2's open item: what fills the time after ready). Logs:
  `~/.local/state/clearstream/engine-phase1/r3/gate/`.

### Round 3: the merge desk's review (2026-11-28, on tip a3ed1c8)

No blocker; nothing reachable with the flag off. Fixed by the desk:
- **MAJOR:** the remembered removal could delete the copy the member had just pressed Play on again (a join or an
  adopted warm pops nothing, and `claimed_since` counted other accounts only). `claimed_since` now asks whether
  ANYONE, the remover too, added or joined the copy since the removal, by a direct query: not `ownership()`, which
  answers who holds a copy against its adder (each other account from its first row since the latest add) and would
  also miss an account with a row before the removal and a new one after it. `follow()` re-checks the removal is
  still remembered before it deletes, and the removal's time is taken before the delete's awaits.
- **MAJOR:** the follow-up deleted files without the route's file guards (judged on the engine's row at removal time;
  by now the copy may be finished or overlap another download, PT-1's class). It always removes WITHOUT files; the
  engine's own with-files job takes what it wrote.
- **MINOR:** `_discard` re-checks the hash is still abandoned before deleting with files (another press's add may
  have been taken meanwhile); the fall-back's add catches `Exception`, so a cancellation at shutdown never abandons
  a copy qBittorrent may have taken.
- **Round 4 (kept by the desk):** round 4 made `claimed_since` read `ownership()` again (PT-81: a re-paste never
  renews a claim). The desk kept the direct query: the follow-up REMOVES a copy, so anyone's press after the removal,
  the remover's own included, must keep it (ownership() misses both); it fails safe, a copy kept. PT-81's rule is about
  taking over someone's download. The round-4 test now asserts this (`test_a_removals_follow_up_yields_to_anyone_who_took_the_copy_after_it`).
- **Open, documented (closed by round 4's journal, `engine.recover()`):** an app restart inside the 10 minutes loses the remembered removal; the hand-over copy then
  stays in qBittorrent and comes back on the member's Downloads (part of the lead's restart gap, a step-4 condition).

## Round 4: the restart gap (day 27, on f785519 + #187 + round 3)

**The base.** The tip f785519 (#191, one ownership rule) didn't contain #187 (f200f52: engine phase 2 and this team's
rounds 1-3), so round 4 is built on f785519 merged with f200f52 in the working tree (one conflict: two blocks of
ROADMAP "Lead decisions" rows, both kept), plus round 3, plus this round.

The router's safety state lived in memory, so a restart (a deploy mid-press) forgot it. `engine.recover`, run once at
start-up (the lifespan's background tasks, flag on, `qbit_automation` on), rebuilds each of the three flows:

| Flow | Rebuilt from | What the restarted app does |
|---|---|---|
| A press the engine took and lost (item 7) | the **pending-add journal** and both lists | `_pending`, timed from the press, as the adder: rescued into qBittorrent after `PENDING_WAIT` if the engine still doesn't list it, or at once while the engine doesn't answer |
| A late engine copy beside qBittorrent's (item 8) | both lists | an unfinished engine copy qBittorrent also lists is a fall-back's: `_fallen`, and the engine's copy goes without its files |
| An engine copy nobody's press recorded (round 3) | the engine's list and `submissions` | abandoned: it goes with the files it wrote, unless they are anyone else's (`shares_files`) |
| A removal during a hand-over (round 3) | `audit` (`cancel-download`, `delete-download`, `remove-download` of the last 10 min) | `_removed`, unless the hash was added again since or the engine still holds it; followed into qBittorrent as the remover, with or without files, unless another account added or joined it since |

- **Why a journal for item 7, not the audit rows (checked first, card rule 6):** a `submissions` row can't make the
  press again. For a catalog source its `source` is the search result's link, an in-memory token, so the restarted
  app's fetch fails with "Search result expired; search again before downloading" (seen in this round's first run).
  So when the engine takes a Play add, the router keeps the add on disk (`data_dir/engine-pending/<hash>.json`, 0600,
  written whole: the magnet, or the `.torrent`, its save path, category, the adder and the time). It goes once the
  engine lists the hash, once a rescue settles it, or when the copy is deleted. At start-up an entry is dropped when
  either client lists the hash, or when an `audit` row about it came after the press (removed, kept or expired).
  The file holds one press's add and its adder for seconds to minutes, on the server's data disk, and is never
  served.
- **The removal follow-up** now also needs an untagged qBittorrent row: the hand-over adds it untagged, so a tagged
  row (a warm, a forced add) made without the router is never the removed copy.
- **`claimed_since` (the team proposed `torrents.ownership`; the merge desk kept its direct query):** anyone's add or
  join at or after the removal, the remover's own included, keeps the copy (see "Round 3: the merge desk's review").
- Not rebuilt: `_health` (asked again), `_quiet_until`, the focus windows (the gate's next reads send them).
- Tests (`tests/test_engine_router.py`), each with an app restart in the middle (a second app on the same database
  and the same fakes): `test_a_restart_after_the_engine_lost_a_play_add_still_re_adds_it_to_qbittorrent`,
  `test_a_restart_with_a_late_engine_copy_beside_qbittorrents_drops_it_without_its_files` (with an abandoned copy),
  `test_a_restart_between_a_removal_and_its_hand_over_still_removes_the_copy`; the guard
  `test_a_restart_never_resurrects_a_play_add_its_member_cancelled`; and
  `test_a_removals_follow_up_yields_to_anyone_who_took_the_copy_after_it`.
- **Fail before:** with round 4's app changes taken out, 4 of the 5 fail, each for its reason (no re-add, the late
  copy kept, qBittorrent kept seeding, bob's later press: the desk's rule keeps the copy); the guard passes before, as it should. After: 39
  tests (56 with their cases) pass. With the 46 related test files, the timing lint, the engine's tests and the
  contract suite (`--libtorrent`): **570 passed, 6 skipped, 28 xfailed, 0 failed**. `ruff` clean; `mypy --strict
  app/engine.py` clean. Logs: `~/.local/state/clearstream/engine-phase1/r4/`.
- **The family promises on the merge result** (`clearstream-nas:engine27p1r4-f785519`; flag on with `--deadline-engine`,
  the engine built from this checkout). Every run is counted, each in its own process group with a hard deadline:

| Run | P1 Chrome | P1 WebKit | P2 press → first frame | P3 hand-off | Note |
|---|---|---|---|---|---|
| ON 1 | kept, 0.0 s | kept, 0.0 s | **7.93 s** (9.05 s) | 0.00 s | WARN P1 Chrome first fragment 2.1 s after the release (over 2 s) |
| ON 2 | kept, 0.0 s | kept, 0.0 s | **5.27 s** (6.45 s) | 0.00 s | load 4.7 |
| ON 3 | kept, 0.0 s | kept, 0.0 s | **4.01 s** (5.18 s) | 0.01 s | WARN P1 Chrome first fragment 2.3 s (load 5.1, 11 by the end) |
| ON `--slow-catalog 25` | – | – | **8.35 s** (9.52 s) | – | WARN first key → frame 38.94 s (the kit's 25 s per catalog fetch); started after a calm wait (load 11.2 at the first look) |
| OFF 1 | kept, 0.0 s | kept, 0.0 s | **4.24 s** (5.41 s) | 0.00 s | load 3.7 |
| OFF 2 | kept, 0.0 s | kept, 0.0 s | **4.45 s** (5.63 s) | 0.00 s | load 5.3 |
| OFF 3 | kept, 0.0 s | kept, 0.0 s | **4.20 s** (5.40 s) | 0.00 s | load 4.5 |
| OFF `--slow-catalog 25` | – | – | **4.11 s** (5.28 s) | – | WARN first key → frame 34.77 s (as in rounds 1-3) |

  So: 8 of 8 runs kept every promise; no void, break or wedge. Two flag-on P1 Chrome warnings (first fragment 2.1 and
  2.3 s after the release, over the kit's 2 s mark, still kept); none flag off this round. Logs:
  `~/.local/state/clearstream/engine-phase1/r4/gate/`.

### Round 4: the merge desk's review (2026-11-28, on tip 6b58bb7)

Nothing runs with the flag off (`journal` and `recover` only under an `EngineRouter`). Two flag-on MAJORs, for the
phase-1 team's round 5; **step 4 (the flag on) waits on them**:
- **MAJOR:** start-up recovery runs beside live requests and treats an engine copy with no `submissions` row as
  nobody's. The Play route writes that row only after the add returns (and it can wait out a stalled writer, or be
  swallowed on "database is locked"), so a press made right after a restart can be abandoned and `_discard`ed WITH
  its files. Fix: count as known any hash in `_pending`/`_held` since start-up or in the journal; abandon only a copy
  whose `added_on` is before the process started and older than about a minute; never delete files when unsure.
- **MAJOR:** journal entries never expire. When qBittorrent doesn't answer at start-up, `recover` keeps the files for
  the next start-up and never retries; days later an old press (the member long since chose another copy) comes back
  as a rescue, at the queue's front, as that member. Fix: drop entries older than `RECOVER_WINDOW` at read time; retry
  `recover` with backoff while qBittorrent is down, within that window.
- **MINOR:** `_add` sets `_pending` before the journal write lands (a list between them leaves the file); a second
  press's fall-back clears `_pending` but not the file; the journal write sits in Get & play's add path (a stalled
  disk delays the press: write it in the background, or cap it); any audit row counts as "ended" (only removals
  should); the privacy manifest has no entry for the journal (an account name and a magnet on disk; a deleted
  account's entries should go, or be skipped at recovery).
- **NIT:** `.part` leftovers and unreadable files are never cleaned; no fsync; a recovered rescue is added unforced
  (the in-memory one is forced).

## Round 5: the desk's round-4 MAJORs (day 28, on #194's head a724255)

1. **Recovery abandoned a fresh press** (`engine.recover`). It runs beside live requests, and the Play route writes
   its `submissions` row only after the add returns (or never, on "database is locked"). Now:
   - known also means in this process's `_pending` or `_held`, or kept in the journal;
   - an engine copy is abandoned only if it was added **before this process began** (`EngineRouter.started_at`) and
     is over `ABANDON_AFTER` (60 s) old. A copy without `added_on` is never abandoned: unsure means nothing is
     deleted.
2. **Journal entries never expired.**
   - `_journal_read` deletes an entry older than `RECOVER_WINDOW` (10 min) instead of making it again.
   - `recover` returns None when qBittorrent doesn't answer. The start-up runs `recover_soon`, which asks again after
     `RECOVER_TRY` (5 s), doubling each time, and stops once `RECOVER_WINDOW` has passed.
- **MINORs fixed:**
  - the journal write runs beside the press (background), not in Get & play's add path, and a press settled while
    it was written drops its file;
  - a second press's fall-back drops the file (a rescue keeps it until its add settles);
  - only removals (`cancel-`, `delete-`, `remove-`, `expire-download`, `expire-magnet`, `refuse-magnet`) end a kept
    press, not a keep or a hide.
- **Not done (MINOR/NIT):** a privacy-manifest entry for the journal (the lint covers code stores, not files), skipping
  a deleted account's entries, cleaning `.part` leftovers, fsync, and a forced recovered rescue.
- **The clock is injected** (`EngineRouter.wall`, `recover_soon(sleep=)`): the tests move it; nothing waits.
- **Tests** (`tests/test_engine_router.py`):
  - `test_recovery_never_abandons_a_press_it_cannot_be_sure_of`, 5 cases: added after the restart; in the router since
    the restart; a young copy from before; no `added_on`; and the control, an old copy nobody pressed, abandoned with
    its files;
  - `test_a_kept_press_older_than_the_window_expires_instead_of_coming_back`;
  - `test_recovery_asks_again_while_qbittorrent_is_down_and_gives_up_with_the_window`.
- **Fail before:** with round 5's app changes taken out, 6 of the 7 cases fail for their reasons; the control passes,
  as it should. After: 42 tests (63 with their cases) pass.
- **Also:** round 3's contract check `test_a_delete_with_files_takes_what_the_engine_wrote[engine]` failed once in a
  parallel run. libtorrent removes the files a moment after the delete answers, and the check read the disk at once.
  It now waits for the files to go (passes alone and in the suite).
- **On the merge with the tip** (845c4d8, merged in the working tree; no conflict): 46 related files, the timing lint,
  the engine's tests and the contract suite (`--libtorrent`): **590 passed, 6 skipped, 28 xfailed, 1 failed**. The
  failure was that contract race, fixed above: the contract and router files then passed 105, 14 xfailed. `ruff` and
  `mypy --strict app/engine.py` are clean.
- **Gate on the merge result** (`clearstream-nas:engine27p1r5-845c4d8`; every run counted, own process group, hard
  deadline): **8 of 8 kept every promise**, no void, break or wedge.

| Run | P2 press → first frame | Note |
|---|---|---|
| ON 1-3 (`--deadline-engine`) | 6.36, 7.71, 6.35 s | P1 Chrome and WebKit 0.0 s stops; P3 0.00-0.01 s |
| ON `--slow-catalog 25` | 3.95 s | WARN first key → frame 34.50 s (the kit's 25 s catalog, as before) |
| OFF 1-3 | 4.07, 4.20, 4.03 s | all 0.0 s stops |
| OFF `--slow-catalog 25` | 4.08 s | the same WARN, 34.62 s |

Logs: `~/.local/state/clearstream/engine-phase1/r5/`.

### Round 5: the merge desk's review (2026-11-28, on tip 52f7ba5)

Round 4's two MAJORs are closed (a fresh press is never abandoned; journal entries expire after 10 min, deleted, and
`recover_soon` retries with a bounded backoff, cancelled at shutdown). Fixed by the desk:
- **MAJOR (flag on):** recovery still abandoned, WITH its files, an old engine copy with no `submissions` row, and no
  row is no proof nobody pressed (the row write swallows "database is locked"; the journal goes once the engine lists
  the copy). Recovery now never deletes on that evidence: such a copy is left to the engine (it hands it to qBittorrent
  when complete) and counted as `unknown`. Only the live router abandons, on a refusal it saw. Tests updated:
  `test_recovery_never_abandons_a_press_it_cannot_be_sure_of`, the late-copy restart test.
- **MINOR:** a live re-press since the restart is never replaced by the journal's older entry; a press whose engine add
  succeeds clears an earlier abandon of its hash; the contract's `on_disk` returns False while libtorrent removes the
  files (no FileNotFoundError flake).
- **Left (NITs, day 28):** one temp file per hash (two presses of one hash a few ms apart); unreadable or future-dated
  journal entries never expire (age by mtime); the privacy-manifest entry for the journal and skipping a deleted
  account's entries; beta must never point at production's engine socket with the flag on.

## Day 28: the race and the warms through the engine

The Riptide routing team, day 28, on deb4778 (started on 27bdff0; engine round 3 merged in with one textual conflict).
**Riptide** is the owner's name for the Get & play speed stack: this engine, the race (`CLEARSTREAM_RACE`) and the
greedy layer (`CLEARSTREAM_GREEDY`). Both flags stay **off** in production; turning them on is the lead's call after
the kit numbers below and a real re-measure. Evidence: `~/.local/state/clearstream/d28-riptide-route/`.

### The mechanism, confirmed first (card rule 6)

The day-28 re-measure (`~/.local/state/clearstream/getplay-d28-riptide/REPORT.md`) found, from the code, that each
flag as built moved presses OUT of the engine. Both confirmed on 27bdff0:
- **The race:** `race._start` adds each partner with `add_result(..., top=False)`; `EngineRouter._add` sends only `top`
  adds to the engine (`if top and self.play ...`), so partners went to qBittorrent with no deadlines. The race's pause,
  resume, removal and hand-over already went through the router by hash, and its rule-9 checks through
  `torrents.ownership()` (`race._ours`); they needed no change.
- **The greedy layer:** `Greedy.qbit` is `state.qbit.qbittorrent`, so every warm (`add_tagged`, `set_location`,
  `set_download_limit`, the tags) was qBittorrent's, and an adopted warm stayed a qBittorrent copy for its press.
- **Not in the brief, found:** Play's wait focused only the page's own copy (`watch.title_availability`: `focus = play and
  hash in asked`), so a partner in the engine would have run on the engine's guess (the largest file's head and last 2
  pieces: the wrong episode of a pack, and an MP4 index outside the tail guess, the re-measure's press 15).
- **And the engine has no tags, no download limit and no setLocation** (its API answers 404 for them), and it lists
  every torrent it holds, which the router merges into every answer. A warm can't live there as it lives in
  qBittorrent: it needs a warm class of the engine's own (OPENING-ENGINE.md "Warms", `opening_engine/lease.py`).

### The race: partners are Play copies

- `engine.PARTNER` (a context variable) is set by `race._start` around each partner's `add_result`. The router treats
  `top or PARTNER` as "someone's press waits on it": the engine takes it while its health is up (the same per-account
  `_opening_up`, the same safety net: `_pending`, the rescue, the journal). With the engine down or refusing, the add
  goes to qBittorrent with its `top=False`, at the queue's back, exactly as day 27.
- The journal keeps each engine add's `top` (round 4's restart rescue): a partner made again after a restart keeps
  the queue's back (`_again`; before, every kept add was made again at the front).
- Play's wait focuses this account's race partners too (`watch.title_availability`, `partners`): each racing copy gets
  its own index and opening. They are different torrents, so their windows never meet (round 2's per-file windows
  are per torrent); a pack partner's window is its press's episode.
- **Bandwidth:** the engine has no queue, so the three copies download at once, sharing the link (and the family's
  other downloads share it too, as with any Play copy). That is the race's design: a stalled copy costs nothing because
  the others are already moving. It lasts until the race decides: losers are removed, the reserve is paused once its
  opening is in (at most `RESERVE_FILL`, 120 s). On qBittorrent the partners waited behind the household's downloads
  instead (SECURITY.md "Day 27: presence channels", found, not mitigated); in the engine they don't.
- Unchanged, through the router by hash: `_shelve` (pause: the engine's `torrents/stop`), `_wake` (resume, `topPrio` a
  no-op in the engine), `_remove` (the router's delete, engine first, with files only when `shares_files` says
  they're nobody else's), `_switch` and `_force_press` (`force_start` asks nothing of the engine).

### The greedy layer: warms in the engine

- A warm starts in the engine when `EngineRouter.takes_warms()`: Play's adds go there, its health is up (asked as the
  warm's member, so another member's warm never fills or spares that member's health ask) and says `"warm": 1`.
  Otherwise it is day 27's tagged qBittorrent warm. `Warm.engine` says which.
- `DeadlineEngine.add_warm` (lease `greedy.LEASE`, 30 s; opening `greedy_warm_bytes`, 64 MiB), into the same
  `.cs-warm/<slot>` folder: the library scan still skips it. Nothing to limit or force-start: the engine fetches only
  the opening.
- `tend` renews every engine warm's lease each round (`renew_warms`, which also answers which are still held); one
  the engine no longer holds is forgotten. A warm the app stops renewing (a crash, a restart, the flag turned off, a
  removal that failed) is removed with its files by the engine within the lease: no start-up sweep is needed there.
- Adoption (`Greedy._adopt_engine`): one `adopt_warm` call (the storage moves to the save path, every piece wanted, the
  copy listed and kept), then `EngineRouter.hold` routes the hash to the engine before its next list. The press's copy
  is the engine's, with its deadlines and its hand-over to qBittorrent at completion.
- Removals (another member's Play lookup, a stale warm, `claim`) go to the client that holds each warm (`_drop`).
- Privacy: SECURITY.md "Day 28: warms and partners in the engine".
- **Round 2** (the desk's greedy-on review; GET-AND-PLAY.md "Round 2"): an adopt sent and not answered never removes
  anything (`EngineRouter.uncertain`: the press goes to qBittorrent as a fall-back's, the engine's copy goes without its
  files, `_unsure` keeps them through an abandon too); an adopt the engine refuses (4xx) drops the untouched warm; a
  failed engine look in `claim` ends the engine's part of that add (`EngineRouter.unanswered`, as that account); the
  engine's adopt and lease expiry share the entry's lock, and it never adopts over files already there.

### Tests

- `tests/test_d28_race_engine.py` (6): day 27's first race with the engine on (every copy the engine's, a Play add;
  the loser removed from the engine with its data, the reserve paused there); partners focused; the journal's `top`;
  the press's own copy ready at the press wins at once (below); and two guards (engine down: day 27 on qBittorrent;
  a one-peer copy ready after the press still waits).
- `tests/test_d28_greedy_engine.py` (9): the warm is the engine's, in no list, adopted at the press and routed there;
  the lease (renewed by `tend`, gone with its files without it); a stale warm's removal; an add over an untracked warm
  goes to qBittorrent and the warm goes; a press over an untracked engine warm is a fresh engine copy with the same
  work; an engine that stops answering never fails or holds up a press; two member-A/B tests with caps of 1
  (`SLOTS` 1) counting both clients' work; and a guard (an engine without warms, or with its VPN down: day 27's).
- The engine side: tests/test_engine_contract.py (+5, real engine and double), tests/test_opening_engine_warm.py (4,
  one of them the gate's adoption-before-metadata break).
- The kit: `scripts/sandbox/getplay.cjs` asks Play's wait with `plan=true`, as app.js does (tests/sandbox_getplay.cjs).
- Before the change (27bdff0 with only these tests, the double and `lease.py` copied in): every test above fails
  except the guards, which pass; the app-level failures are behavioural ("engine adds 1, qBittorrent's 2", "a
  qBittorrent warm", partners unfocused); the contract's fail on the missing `add_warm` call and health's `"warm"`.
  The tests added after the first run (the untracked warm, the engine outage, the adoption before metadata, the
  race's at-the-press rule, getplay's `plan`) were each checked failing with their fix reverted.

### The race and an adopted warm (found in the kit, both flags on)

The race took the press's own copy at once only when it was ready before every partner AND had 2 peers
(`SUSTAIN_PEERS`: day 27's guard against "a good burst from one peer, then he drops"). An adopted warm is ready at the
race's first look, but a warm whose opening is in has dropped its seeds (it wants no more pieces), and the kit's swarm
has one seeder: the race held a press that was ready at 0.2 s for 7-10 s. Now the press's own copy also wins at once
when it was ready within `READY_AT_PRESS` (1 s) of the race's start: its whole opening was on disk at the press, so
nothing of the opening can burst and drop, and the post-win watch still guards the rest (resume the reserve, hand
over). A fresh add can't be ready that soon (its metadata alone takes longer), so day 27's guard is unchanged for it.
Numbers: GET-AND-PLAY.md "Day 28: the race and the warms in the engine".

### Round 4 (the engine team) merged first

The desk integrates engine round 4 before this. This change is rebased onto it (deb4778 plus round 4's working tree,
11:25 UTC): one hand merge in `Engine.remove()` (round 4's `entry.claim.cancel(...)`, then this change's "a warm's
files are nobody's"), round 4's `plan.TAIL_GUESS_PIECES` in `lease.wanted`, and both OPENING-ENGINE.md sections kept.
The 293 tests of both changes pass together.

## Day 28: qBittorrent's move keeps same-named files

The warm-cleanup team, 2026-11-28 21:51-21:54 UTC, on the real image production and the kit run
(`qbittorrentofficial/qbittorrent-nox:5.1.0-1`: qBittorrent v5.1.0, libtorrent 1.2.20.0). The container had no
network and used tmpfs only. Nothing of production was touched. Script and raw output:
`~/.local/state/clearstream/d28-warm-cleanup/probe/` (`probe.sh`, `inside.py`, `run2.txt`).

**Question** (the qbit-adopt team's open item 4): a warm sits in `/downloads/.cs-warm/<slot>/`. If the press adopts it
with `setLocation` to `/downloads`, and a file of the same name is already there, what happens to that file?

**Method.** Each scenario uses its own 4 MiB single-file torrent (256 KiB pieces) and its own slot. The warm's file is
put in `.cs-warm/<slot>`, whole or the first 1 MiB only, and qBittorrent checks it on the add. Then the probe calls
`setLocation` to `/downloads`, waits until the torrent is no longer `moving`, runs a recheck, and finally deletes the
torrent, with or without its files. "Library" means a file of the torrent's name already in `/downloads`.

| Scenario | The warm had | `setLocation` | After the move | Recheck | Delete | Library file after the delete |
|---|---|---|---|---|---|---|
| no library file (control) | 100% | 200 | the warm's file moved to `/downloads`, 100% | 100% | with files | gone (it was the warm's) |
| library file, other bytes | 100% | 200 | **the library file kept, unchanged**; the warm's file **left in `.cs-warm/<slot>`**; torrent at `/downloads` claims **100%** | 0%, still checking at 40 s (1 CPU) | without files | kept |
| library file, other bytes | 25% | 200 | the same; the torrent claims 25% | 0%, still checking at 40 s | **with files** | **deleted** |
| library file, the same bytes | 25% | 200 | the same; the torrent claims 25% | 100% | **with files** | **deleted** |
| smaller library file, other bytes | 25% | 200 | the same | 0% | without files | kept |

**Result: the risk is real.** qBittorrent 5.1.0 moves storage with "keep existing files" (libtorrent's
`dont_replace`), and the move answers 200 OK.
- The torrent takes the library's file as its own.
- Until a recheck, it reports the warm's progress, so it would serve the library file's bytes as its own pieces.
- The warm's own bytes stay behind in `.cs-warm/<slot>`.
- Any later "remove with files" of that torrent deletes the library file. That covers the family removing the
  download, or a Clearstream clean-up.
- A removal without files leaves the library file alone.
- The opening engine's adopt doesn't have this problem: it refuses with 409 when a name is taken
  (`opening_engine/engine.py` `adopt_warm`: `taken`, `move_flags_t.fail_if_exist`).

**The fix (built, `app/greedy.py`).** Before `setLocation`, `Greedy._adopt` reads the warm's file list and asks
`_taken`. `_taken` uses the rule that refuses a member's add over existing names (`torrents._names_land`, PT-60/PT-62:
the first path element of every file, as libtorrent would write it). If a name is taken, nothing is moved. The warm
goes with its own files, from its own folder only, and the press adds afresh, just as after the engine's 409. A name
that can't be told apart, or a missing downloads folder, counts as taken. A warm with no file list yet (no metadata)
moves nothing and is adopted as before, the same as an ordinary add of its magnet. Tests and the rest:
GET-AND-PLAY.md "Day 28: warm clean-up after a failed adoption".

**Not fixed here (next items):**
- The press's fresh add over a taken name. It is refused for a member's magnet or upload (PT-60), but an
  administrator's add, and a `torrent_url` add of any account, still land on the library file.
- After a recheck over other bytes, the torrent wants those pieces again. A download that goes on would then write
  them into the library file. This is inferred, not measured (the probe has no peers), and it is the ordinary add's
  behaviour, outside the warms.
