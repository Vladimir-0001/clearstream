# Opening engine: deadline-based Get & play

Day 29 follow-up: [file-priority intent across handle swaps](days/archive/day29/day29-engine-priority-intent.md)
records the asynchronous-priority evidence, bounded fix and validation status.

The deadline engine runs in production for Get & play. See [pack openings](GET-AND-PLAY.md#astra-pack-openings)
and [handling removal during a tick](#handling-removal-during-a-tick). The phase 2 rollout notes below describe
the original plan. The engine flag is enabled in production. Disabling it routes new adds back to qBittorrent.

- The code: the service is `opening_engine/`, its image `opening_engine/Dockerfile`, and the measuring rig is
  `prototypes/opening-engine/`. Tests: `tests/test_opening_engine.py` (25, the pure parts),
  `tests/test_opening_engine_adopt.py` (16, adopt and trackers), `tests/test_opening_engine_lt.py` (11, the real
  engine on a loopback swarm) and `tests/test_engine_contract.py` (the adapter's calls against the real engine and
  its doubles).
- The API is frozen as **v1**.
- The app-side adapter (`app/engine.py`, behind `CLEARSTREAM_DEADLINE_ENGINE`, off by default) is the "Opening
  engine: app-side adapter" team's, built against it.

**In one line:** on the Jetson's private swarm, against production's qBittorrent 5.1.0:
- held opening pieces: 36 s → 10 s;
- pack episodes: 30 s → 9 s;
- a thinning swarm: 3 of 3 runs stalled for 210+ s → 0 stalls;
- plain films: 9.7 s → 7.7 s;
- the hand-over to qBittorrent downloaded nothing twice.
Without inbound connections (your-provider), only the dialable share of a swarm is reachable.

## Why

The day-27 real-download measurement (39 presses, `~/.local/state/clearstream/getplay-d27/REPORT.md`) gave a median
of 53 s, and 13 % of presses were not ready in 5 min. 76 % of the wait came after the first bytes. It had two causes:
- **A held opening piece.** A slow peer holds one early piece for 25 to more than 275 s while the rest of the file races
  ahead. qBittorrent's API has no per-piece deadline, so the app can only restart the torrent (`Pieces._unstick`).
- **Pack episodes without their index.** The selected file's last pieces aren't fetched early.

libtorrent has the missing tool: `set_piece_deadline`. Pieces with a deadline are "time-critical". They are asked
of the fastest peers, and a block that is late is asked of a second peer. The engine uses it for Get & play adds only.
Everything else stays in qBittorrent.

## The engine's API (v1, frozen 2026-11-27)

**This section is frozen as v1.** That covers:
- the endpoints and their shapes;
- the `X-Engine-Token` header;
- the `focus`, `metainfo`, `release` and `health` calls;
- the socket path `/run/engine/api.sock`.

`GET /api/v2/clearstream/health` answers `"api": 1` (`opening_engine.API_VERSION`). Any change is an announced v2:
the lead is told first and forwards it to the adapter (`app/engine.py`, docs/TORRENT-ENGINES.md), and the engine
then answers `"api": 2`.

**One rule: the engine speaks qBittorrent's Web API v2, the subset `app/qbit.py` `QbitClient` uses, with the same
shapes.** So the adapter can be `QbitClient` on another transport, plus a few calls of its own. Every field the app
reads from qBittorrent is there under the same name and meaning.

**Where it lives** (changed from the first sketch, which used `http://opening-engine:8090`):
- **A Unix socket**, `/run/engine/api.sock`, in a user-owned host folder (`${CONFIG_ROOT}/engine-run`, 0770) that only the app and the engine mount. It has no
  network port at all. gluetun's firewall admits only 8080 on `eth0` (`FIREWALL_INPUT_PORTS`), and opening another
  port means recreating gluetun. That restarts the tunnel and qBittorrent, and the owner forbids it. A socket also
  keeps the attack surface where it is today.
- **The adapter's client:** `QbitClient("http://engine", user, token,
  transport=httpx.AsyncHTTPTransport(uds="/run/engine/api.sock"))`. `QbitClient` already takes `transport`.
- TCP (`CLEARSTREAM_ENGINE_API_BIND`) exists only for tests and the Jetson prototype.
- Auth: send `X-Engine-Token: <token>` on every request. The token is a 0600 secret file mounted into both
  containers. As a fallback, `POST /api/v2/auth/login` with `password=<token>` sets the cookie `SID`, the way
  `QbitClient.login` already works.
- Errors:
  - 403: a bad token.
  - 404: a hash the engine doesn't hold, on per-hash reads, `filePrio`, `focus`, `metainfo` and `release`.
  - 409 `{"error": "no_metadata"}`: `focus` or `metainfo` before a magnet's metadata. Before that, `files` and
    `pieceStates` answer `[]` and `properties` zeros, as qBittorrent does. The adapter also accepts a 409 there.
  - 400 `{"error": …}`: bad input, such as a bad `focus` body, a priority other than 0/1/6/7, a save path outside
    `/downloads`, or a v2-only torrent.
  - 503 `{"error": "vpn_down"}`: an add while the kill switch is engaged ("VPN binding").
  - 500: an engine fault; the server keeps running.

### The qBittorrent-shaped part (unchanged shapes)

| Method and path | Parameters | Answer |
|---|---|---|
| `GET /api/v2/app/version` | none | text, e.g. `v5.1.0-clearstream-engine` (a liveness check, as for qBittorrent) |
| `GET /api/v2/app/buildInfo` | none | `{"libtorrent": "2.0.11.0", "engine": "0.1"}` |
| `GET /api/v2/torrents/info` | `hashes=a\|b` (optional), `category` (optional) | a list of torrent rows (below) |
| `GET /api/v2/torrents/files` | `hash` | `[{"index", "name", "size", "progress", "priority", "piece_range": [first, last], "is_seed"}]`, with `priority` in qBittorrent's numbers (0, 1, 6, 7) |
| `GET /api/v2/torrents/properties` | `hash` | `{"save_path", "piece_size", "pieces_num", "pieces_have"}` |
| `GET /api/v2/torrents/pieceStates` | `hash` | **the piece map**: one integer per piece of the whole torrent, 0 = missing, 1 = requested now, 2 = have (verified). It is exactly qBittorrent's, so `partial.Pieces`, `readiness` and the gate need no change. |
| `POST /api/v2/torrents/add` | `urls` (magnets, one per line) or the multipart `torrents` file; `savepath`, `category`, **`clearstream_play=true`** | `Ok.` or `Fails.`. Without `clearstream_play` it is a plain download with no deadlines. `sequentialDownload`, `firstLastPiecePrio` and `addToTopOfQueue` are accepted and ignored: the engine places the opening itself and has no queue. |
| `POST /api/v2/torrents/filePrio` | `hash`, `id=1\|2`, `priority` 0/1/6/7 | empty 200 |
| `POST /api/v2/torrents/stop`, `/start` | `hashes` | empty 200, even for a hash the engine doesn't hold, as qBittorrent does. A 404 would make `QbitClient` take the engine for a qBittorrent older than 5 and retry `/pause`. |
| `POST /api/v2/torrents/delete` | `hashes`, `deleteFiles=true\|false` | empty 200, skipping hashes it doesn't hold (one just handed over is qBittorrent's now). Round 2: `deleteFiles=false` never touches the files, and a hand-over in flight then leaves qBittorrent's copy and finishes its steps there; only `true` takes qBittorrent's copy out too |
| `POST /api/v2/torrents/topPrio`, `/toggleFirstLastPiecePrio` | `hashes` | empty 200, a no-op. The app's pack selection may send them; they must not fail. |

**The torrent row** carries qBittorrent's names and meanings: `hash`, `name`, `state`, `category`, `progress` (over
wanted files, as qBittorrent counts it), `dlspeed`, `upspeed`, `size` (wanted), `total_size`, `amount_left`,
`num_seeds`, `num_leechs`, `save_path`, `content_path`, `added_on`, `completion_on`, `eta`, `seq_dl`,
`f_l_piece_prio`, `priority`.
- `state` takes only qBittorrent values: `metaDL`, `downloading`, `stalledDL`, `stoppedDL`, `checkingDL`, `uploading`,
  `stalledUP`, `stoppedUP`, `error`.
- Three extra fields: `engine: "opening"`, which lets the adapter tell the engines apart in a merged list;
  `deadlines`, the pieces with a deadline now; and `overdue`, how many of them are past their deadline. The last two
  are for the stage log (#162), and members never see them.

### The Clearstream part

**`POST /api/v2/clearstream/focus`.** This is the deadline window. It takes JSON and answers `{"ok": true, "deadlines": N}`.

```json
{"hash": "…40 hex…", "file": 4, "index": [[66076684, 67125260]], "need": 8388608,
 "position": 0, "bitrate": 524288, "playing": false}
```

| Field | Meaning |
|---|---|
| `file` | The file index in the torrent that Play streams (`PartialFile.index`). |
| `index` | Tier-1 byte ranges *within that file* that ffmpeg needs before it can open the file: `partial.focus_ranges(pf, pieces)`. Send `null` for an unknown index. Omission keeps the previous explicit focus. The default guess covers the last two piece lengths. At byte zero before playback, a file starting mid-piece with pieces ≥8 MiB and no other reader cursors first guesses its last 2 MiB. Once that tail and the first head stage verify, a still unknown index restores the full two-piece-length guess ([measurements](GET-AND-PLAY.md#astra-pack-openings)). Send `[]` when no tail index is needed. For an MP4 whose `moov` header isn't on disk yet, or an MKV whose `SeekHead` points to missing tail `Tags`/`Attachments`, the app sends `moov_hint`/`mkv_hint` instead. |
| `seek_index` | Optional (v1-additive) Tier-2 byte ranges needed for seeking (MKV `Cues`): excluded from `opening()` and `gate_pieces()` so initial `0:00` Play pays zero slowdown, then prioritized immediately after the opening completes (or during mid-file seeks). |
| `positions` | Optional (v1-additive) sorted list of active sequential reader byte offsets when multiple viewers watch the same growing file concurrently; merged without resetting either viewer's lookahead window. |
| `need` | The opening's byte count (`partial.MIN_START_BYTES` while unprobed so the opening gate stays focused on probe + first frame; `partial.start_bytes(pf, speed)` once probed or if probe fails). |
| `position` | The byte offset in the file that is read now. That is the gate's read position (`Gate._stream`), not the picture: ffmpeg reads ahead of it, and that read is what blocks. |
| `bitrate` | Bytes per second, `partial.byte_rate`. If it isn't known, leave it out; the engine assumes 600 KB/s. |
| `playing` | True while the gate serves reads. The engine then moves the position forward at `bitrate` between calls, capped at `MAX_DRIFT_SECONDS` (`10 s`) past the last reported read so paused/`SIGSTOP`ped readers never drift past missing lookahead pieces. |

What the engine does with it:
1. It gives deadlines in this order: the index pieces, then the opening `[0, need)`, staggered 40 ms apart so they
   are asked for in order; then every piece from `position` to `position + 60 s × bitrate`, each due when playback
   will reach it. **Round 2:** that window only once the index and the opening are in, while the read position is
   inside the opening ("Round 2: the opening first"). A read past the opening (a seek) gets its window at once.
2. **Round 2: one window per file.** A focus moves only its own `file`'s window; every file's plan is merged by
   time, so two members on two episodes of one pack each keep theirs. A file's window goes when it isn't `playing`
   and hasn't been focused for 120 s, or when its file priority goes to 0. Before, a focus naming another file
   cleared every deadline. Health says which: `"focus": "file"`.
3. A deadline is set once. It is moved only when a new focus makes it more than 1 s earlier. Re-sending the same
   focus every poll is therefore safe and cheap, and an overdue piece stays overdue, which is what makes libtorrent
   ask other peers for it.
4. Pieces behind the position lose their deadline. Every other wanted piece fills in order behind the deadlines.
5. **When to call it:**
   - right after the file is chosen (the pack selection, or `pick_file`);
   - on each availability poll while Play waits, with `index` once it is known;
   - from the gate when a read opens or seeks, and every few seconds while reads continue;
   - once with `playing: false` when the last read closes.
6. **On metadata, before any focus,** the engine focuses the largest file's head and tail by itself. So a magnet's
   opening is under way before the app's first poll. The app's first focus replaces that guess.


**`GET /api/v2/clearstream/metainfo?hash=`.** It answers with the `.torrent` (`application/x-bittorrent`). The info
dictionary is byte-for-byte the original, so the info hash is the same. For a magnet it answers 409 until the metadata
is in. The engine also keeps the file in its state folder (`torrents/<hash>.torrent`), so a retired engine's downloads
can still be adopted.

**`POST /api/v2/clearstream/release`** (form `hash=`). It flushes everything to disk (`save_resume_data` with
`flush_disk_cache`) and stops the torrent, so nothing seeds twice. It answers
`{"ok": true, "all_pieces": bool, "wanted_done": bool}`. The engine's own hand-over calls it. The adapter needs it
only to force a hand-over.

**`GET /api/v2/clearstream/health`.** It answers
`{"vpn": "up"|"down", "interface": "tun0", "listen_port": 6882, "dht_nodes": N, "torrents": N, "tunnel_changes": N,
"libtorrent": "2.0.11.0", "api": 1, "focus": "file"}`. `vpn` is the kill switch's view, and the adapter's health line
reads it. `focus` (round 2, additive within v1): `"file"` means one window per file; an engine without the field
keeps one per torrent, and the adapter then sends one file's window per torrent. `warm` (day 28, additive): `1`
means the engine takes the greedy layer's warms ("Warms" below: `clearstream_warm` on an add, `clearstream/warm`,
`clearstream/adopt`); a warm is in no list and not in `torrents`.

### Checked against the adapter (2026-11-27)

The adapter is `app/engine.py` and docs/TORRENT-ENGINES.md in the adapter team's worktree
`t3-3e8b288c-c7b4c73f1c23972a`. Every endpoint, header, socket path and field it uses matches v1. The check found
these:

| # | What | Where | State |
|---|---|---|---|
| 1 | `stop`, `start` and `delete` answered 404 for a hash the engine doesn't hold. `QbitClient._pause_resume` reads a 404 as "qBittorrent older than 5" and retries `/pause`, and the adapter deletes in the engine first, where a hash just handed over is gone. | engine | **Fixed in v1**: 200, skipping unknown hashes, as qBittorrent does (`test_stop_start_and_delete_ignore_a_hash_the_engine_no_longer_holds`). |
| 2 | The adapter expects 409 from `files`, `properties` and `pieceStates` before a magnet's metadata. The engine answers `[]` and zeros there (409 only for `focus` and `metainfo`). | adapter doc | Harmless: the adapter maps both to the empty answer. |
| 3 | While both list a hash, the adapter shows qBittorrent's row, including while qBittorrent is still `checking…` a cut-down pack. qBittorrent's piece map then reads half-checked. | both | Engine side done: no hand-over while the file is played (`handover.due`), and the engine lets go only once qBittorrent's row is complete and seeding. Adapter: prefer qBittorrent's row only in a seeding state (`handover.DONE_STATES`). |
| 4 | `Pieces._unstick` can still stop and start an engine-held torrent. That drops its peers for nothing: the deadlines already handle a held piece. | adapter | To do (the adapter doc lists it). |
| 5 | The flag and setting names are `CLEARSTREAM_DEADLINE_ENGINE`, `_SOCKET` and `_TOKEN_FILE`. | this doc | Aligned (compose change, rollback). |
| 6 | The adapter reads `vpn` from `health`, but not `api`. | adapter | Suggested: route Play's adds to the engine only when `api == 1`, so a v2 engine never meets a v1 adapter silently. |
| 7 | `focus` has no callers yet. | adapter | Known (the adapter's "Next steps"). Until then the engine's own guess (the largest file's head and tail) is all it gets, and the pack episodes' index comes late again. |

## Prototype: measured on the Jetson

**The setup** (`prototypes/opening-engine/`, `run.sh`, 2026-11-27):
- **The network:** a private swarm on an `--internal` docker network on the Jetson (no route out), all data under
  `/storage/clearstream-test/oe27`. Every container was capped (768 MB–1 GB, 0.5–2 CPUs; the rule card allows up to 4
  GB / 4 CPUs).
- **The peers:** a minimal HTTP tracker, and libtorrent seeders throttled per torrent.
- **The leechers:**
  - qBittorrent **5.1.0-1** (`qbittorrentofficial/qbittorrent-nox:5.1.0-1`, production's image, which is
    **libtorrent 1.2.20**). It had DHT, PEX, LSD and queueing off, and was given exactly what `QbitClient._add` sends
    for Play: `sequentialDownload`, `firstLastPiecePrio` and `addToTopOfQueue`, plus `watch._select_pack_files`'s
    `filePrio` and toggle for a pack.
  - **The engine prototype** (libtorrent **2.0.11**, `engine.py`), given the same adds plus `focus`.
- **The client** (`driver.py`) is the app's side through the same qBittorrent API calls:
  - press → "ready", as `partial.readiness` judges it: the opening's `need_bytes` contiguous from the start (8 MiB)
    plus the index ranges;
  - then playback at the file's bitrate from the piece maps, counting every stall (a stall is the next byte not on
    disk).
- **The content:**
  - a 256 MiB "film" with 1 MiB pieces, whose index is its last 1.5 MiB (an MP4 `moov`);
  - a 6-file season pack with episode 4 asked for (64 MiB, starting 2.5 pieces into a piece, with its index in its
    own last MiB);
  - bitrate 512 KiB/s (4 Mbit/s); 120 s of playback.
- **The swarms:**
  - "film"/"pack": three seeders at 1 MiB/s, 768 KiB/s and 512 KiB/s.
  - "slow": the same plus two near-stalled peers at 2 KiB/s. Production's held pieces (512 KiB held for more than
    275 s, press 37) mean a peer sending under 2 KiB/s. A first try with one 16 KiB/s peer held nothing for either
    client (9.7 s and 14.3 s, one run each, not counted below).
  - "thin": 1 MiB/s, 768 KiB/s, 384 KiB/s and the two stalled peers. 10 s after "ready" the two fast seeders leave,
    so 384 KiB/s remains for a 512 KiB/s film.
- **The runs:** qBittorrent and the engine alternated, 3 runs each, 5 for "slow" (its first 2 runs per client were
  the confirming runs, with the same settings). The Jetson's load was 0.1–7, from CI jobs, and each run waited for
  a 1-minute load under 6.
- **Every run counts.** No void, no rerun dropped.

### Press → ready, and stalls in 120 s of playback

| Scenario | Client | Runs | Ready, median (s) | Ready, range (s) | Runs with a stall | Stall time per run (s) | Playback reached (s of 120) |
|---|---|---|---|---|---|---|---|
| Film, index at the end | qBittorrent | 3 | 9.7 | 8.7–10.2 | 0 | 0 | 120 |
| | **engine** | 3 | **7.7** | 7.7–9.2 | 0 | 0 | 120 |
| Pack episode (E04 of 6) | qBittorrent | 3 | 30.4 | 29.0–32.0 | 0 | 0 | 120 |
| | **engine** | 3 | **8.7** | 8.7–9.2 | 0 | 0 | 120 |
| Slow peers holding the opening | qBittorrent | 5 | 36.4 | 35.9–37.0 | 4 of 5 | 0, 8.1, 9.6, 10.1, 17.7 | 120 |
| | **engine** | 5 | **10.2** | 9.2–15.3 | 0 | 0 | 120 |
| Swarm thins mid-film | qBittorrent | 3 | 36.5 | 35.4–36.5 | 3 of 3 | 209.2, 217.8, 223.9 (to the end of the run) | 75.5, 81.5, 90.0 |
| | **engine** | 3 | **9.7** | 8.2–12.8 | 0 | 0 | 120 |

**The mechanism, checked against the piece maps** (the driver's `head_gaps`: the opening's first missing piece and
how long it stayed missing):
- **Slow peers:** in qBittorrent's slow and thin runs, one opening piece was missing for 31–36 s while the rest of
  the opening was in. That is production's pattern (REPORT.md, cause 1). The engine's longest such gap was 7.6 s,
  the swarm's first seconds, the same as in the film runs.
- **Thin:**
  - qBittorrent stalled once per run and never recovered. The next piece sat with a 2 KiB/s peer, and sequential
    download had already given the fast peers' share to later pieces.
  - The engine played all 120 s. The deadlines move its last 384 KiB/s peer onto the pieces playback needs, and a
    stalled peer's block past its deadline is asked of that peer too.
- **Pack:**
  - qBittorrent fetched the episode's opening first, then the episode's end last. That is production's pack-tail
    pattern (REPORT.md, cause 2), here even with `filePrio` plus the toggle as the app sends them: ready at 29–32 s,
    when nearly the whole 64 MiB episode was in.
  - The engine puts the index first by deadline: 8.7 s.
- **Film:** both are bound by the swarm's speed: 9.5 MiB over 2.25 MiB/s, plus the ramp. The engine is about 2 s
  faster because it asks for the index and the opening at once from every peer.

**What this does not show:**
- Real swarms (hundreds of peers, the VPN's latency) aren't modelled.
- Neither is "no inbound connections": every leecher here could be dialled, and every seeder could be dialled. See
  "The greedy layer" for the NAT experiment.
- The swarm speed is about half of production's.
- The absolute numbers are this rig's. The gaps between the clients are the result.

### The hand-over and the crash case (engine prototype, then qBittorrent 5.1.0)

| Case | Mode | qBittorrent's part | Downloaded again by qBittorrent | Result |
|---|---|---|---|---|
| Film complete | `skip_checking` | 0.02 s to seeding (`stalledUP`) | 0 bytes | engine removed it, file in place |
| Cut-down pack (E04 complete, 5 files unwanted) | stopped → `filePrio 0` → recheck → start | recheck 2.5 s; all 65 of the episode's pieces verified | 0 bytes | seeding; unwanted files stay at 0 |
| Engine killed at 50 % (`os._exit`) | adopted from the `.torrent` with a recheck | recheck 2.3 s; 128 pieces verified (the engine had reported 126, two more were on disk) | 135.0 MB for the 128 missing MiB (0.6 % protocol overhead) | complete, seeding: nothing fetched twice |

The first two crash runs stalled after their recheck, with 0 peers. That was the rig, not the design: the
prototype tracker forgot peers after 60 s, and libtorrent seeders re-announce only every 300 s
(`min_announce_interval`). The adopt came about 70 s after the seeders started. The third run had a 15-minute
tracker memory and is the result above.

### The service skeleton (`opening_engine/`), in the same swarm (`skeleton.sh`)

The container is capped (1 GB, 1 CPU, 256 pids), with a read-only root, `cap_drop ALL` and `no-new-privileges`. Its
`eth0` plays `tun0`. Mid-download, the "tunnel" is detached for 15 s and attached again:

| Step | Result |
|---|---|
| Start | `vpn: up`, `api: 1`, listening on the "tunnel" only (`listen_port` 6882) |
| Cut | `vpn: down` at the next look, an add answers **503 `vpn_down`**, and **no piece arrived in 13 s down** (44 → 44) |
| Back (a new ifindex) | `vpn: up`, `tunnel_changes: 1`; **44 → 72 pieces 6 s later**, 96 by 16 s |
| Hand-over | by itself, once the driver stopped "playing" (120 s without a focus, `PLAYING_STALE`); qBittorrent `stalledUP`, `progress` 1, `downloaded` 0; the engine's state folder empty |

Three skeleton runs before that are kept in `~/.local/state/clearstream/opening-engine-d27/`. They found two bugs and
one rig fault:
- **No download for 1–2 minutes after the tunnel came back.**
  - The debug log showed **no outgoing connection attempt at all** after the resume, even with explicit
    `connect_peer` calls and re-announces that returned 4 peers.
  - Before the cut, every connection was uTP. libtorrent 2.0 makes outgoing uTP connections through a listen socket,
    and a torrent kept through the re-bind appears to hold on to the old ones. That part is inferred.
  - Fix: after a tunnel change, each torrent is taken out and added again from its resume data (`_readd_all`, no
    recheck). This is the 44 → 72 above.
  - Tried first, without effect: re-announcing after the listen socket was up, and re-dialling the remembered peers.
- **Re-announces went out before the new listen socket was up** and were skipped. Now they go when
  `listen_succeeded_alert` arrives, and again at 3 s and 10 s.
- **The rig:** with two networks attached before the start, docker named the interfaces in either order. In one run
  the engine bound the API network. It then found no route to any peer, so the binding held: nothing went out of the
  other interface. The rig now attaches the API network after the start.

### Resources (the engine container, `docker stats` during a run)

The prototype engine used 25 MiB RAM and under 1 % CPU of one Jetson core at about 2 MB/s. The 1 GB and 1-CPU caps
leave room for production's 5 MB/s. libtorrent's memory-mapped storage is file cache within the cgroup, so phase 3
checks it on the NAS ("Risks", 2).

## The greedy layer ("ever so slightly faster than a sequential streaming engine")

The bar (2026-11-27) is to start slightly faster than a plain sequential engine. That engine (peerflix /
torrent-stream) fetches in order, with a critical window at the playhead, and starts after a few MB. The deadlines
above are that technique, so they are the parity base. The greedy layer adds four things on top. Each can be
switched on its own, and each is measured on against off below.

### 1. Aggressive openings (`OE_GREEDY=1` in the prototype; session settings in the skeleton)

- The opening and index pieces get deadline 0 at once, so they are overdue from the first tick. In libtorrent's
  time-critical mode, an overdue piece's blocks are asked of several peers at once. That is end-game behaviour from
  the start, for those pieces only.
- `set_piece_deadline` has one flag, `alert_when_available`, which is not used: reads go through the gate, not
  `read_piece`. Duplicate requests come from the overdue state, not from a flag.
- **The settings** (libtorrent 2.0 names, with defaults; `GREEDY` in `prototypes/opening-engine/engine.py`):

| Setting | Default → greedy | Why |
|---|---|---|
| `request_timeout` | 60 → 10 s | A block not in by then is asked of another peer. A peer that sends nothing is snubbed (queue of 1) sooner. |
| `piece_timeout` | 20 → 5 s | A peer silent for this long after a request is taken as slow. |
| `peer_timeout` | 120 → 30 s | A connection with no traffic at all is dropped. |
| `strict_end_game_mode` | true → false | Duplicate requests before every block has been asked for. |
| `whole_pieces_threshold` | 20 → 2 s | Fewer whole-piece claims, so several peers fill one opening piece. |
| `request_queue_time` | 3 → 2 s | Shorter request queues at each peer, so a slow one hoards fewer blocks. |
| `max_out_request_queue` | 500 → 1500 | Room for the duplicates. |
| `connection_speed` | 30 → 100 per s | Item 2. |
| `torrent_connect_boost` | 30 → 100 | Item 2. |
| `min_reconnect_time` | 60 → 10 s | Item 2; also after a tunnel change. |

- **Limits:**
  - A peer that sends slowly but steadily (the 2 KiB/s case) is never snubbed. Only the deadlines move its pieces.
  - `peer_timeout` 30 s may drop an idle but healthy seed between requests. Watch `num_seeds` in phase 4.

### 2. More peers, faster

- **Connect fast:** `connection_speed` 100 and `torrent_connect_boost` 100 (item 1's table). libtorrent 2.0 has no
  half-open limit; `connection_speed` is that knob.
- **A curated tracker list:**
  - Tracker-less magnets (Bitmagnet's) already get `qbit.PUBLIC_TRACKERS` (10 public UDP trackers, checked
    2026-11-21) from the app's add (`with_trackers`). The engine receives the same magnet.
  - For `.torrent` adds, and for magnets that name trackers, the engine appends the same list unless the torrent is
    private (`ti.priv()`). That is the same rule as `with_trackers`: a private tracker's torrent is never announced
    elsewhere. Phase 2 builds it.
- **Inside the VPN:** the trackers are reached through `tun0` only (`outgoing_interfaces`), behind gluetun's
  firewall. Their names resolve through gluetun's DNS-over-TLS. So the engine mounts the same `resolv.conf` as
  qBittorrent (`/etc/vpn/resolv.conf`, added to the compose change).
- **Not measurable offline:** the Jetson swarm has no internet. Phase 4's real-download test measures it, with
  `num_seeds` and `num_leechs` in the stage line.
- DHT and PEX stay on.

### 3. Start sooner (`--adaptive` in the prototype driver)

- **The rule:** the opening is a few seconds of film, sized by how far the download outruns playback.
  - 4 s of film when the rate is at least 2× the bitrate;
  - 10 s at 1.15× or more;
  - otherwise 24 MiB (`READY_BYTES`, as today);
  - never under 2 MiB.
- **App-side, not engine-side.** `partial.start_bytes` already scales with the rate:
  `max(MIN_START_BYTES 8 MiB, 15 s × bitrate)` when fast enough. The greedy start lowers that floor and the seconds.
- **The floor is the probe, not the network:** ffprobe and ffmpeg read about 5 MB before the first HLS segment
  (`PROBE_START_BYTES` 6 MiB). So in production the floor is about 6 MiB unless the probe is made cheaper.
- **Stalls are the risk:** the table below counts them. A fast swarm keeps the deadline window ahead of playback, so
  a short opening should cost nothing. A slow one keeps the 24 MiB.

### 4. No inbound connections (your-provider: no port forwarding)

- Production's VPN is your-provider WireGuard with `VPN_PORT_FORWARDING=off`; your-provider dropped forwarding. No peer can
  dial the engine or qBittorrent. Both reach only peers that accept connections.
- Two peers that are both behind NAT never meet, except over uTP hole punching, which libtorrent's `ut_holepunch`
  attempts through a third peer.
- **What it means for the numbers above:** every seeder in the main matrix accepted connections, and the leecher
  dialled all of them. A seeder's own dial-in adds nothing when the leecher already dialled it. So the matrix is
  production's case: an unconnectable leecher in a fully connectable swarm.
- **The NAT experiment** ("nat" below):
  - Half the swarm's upload is behind NAT: 1 MiB/s and 512 KiB/s dialable, 768 KiB/s and 512 KiB/s firewalled
    (`announce_port` closed).
  - Run once with the engine dialable ("connectable", what a forwarded port gives) and once with it undialable
    (`UNCONN=1`, production).
- **What a forwarded port would gain:** the firewalled share of the swarm's upload, times the share of time they
  are connected to us.
  - In real swarms that share is unknown here: the brief forbids public downloads.
  - Phase 4 can measure it on production, read-only: qBittorrent's `num_complete` (the swarm's seeds from the
    tracker scrape) against `num_seeds` (those connected) per Get & play copy. The gap is the most a forwarded port
    could add. A provider with forwarding would be the owner's decision, and outside this design.

### The greedy layer, measured (engine prototype, each piece on against off)

**The setup:**
- The same swarms as the main table, with seeders announcing every 10 s.
- 60 s of playback, 2 runs per variant, interleaved (`PLAY=60 run.sh greedy 2`).
- "base" is the engine without the layer, re-run under the same seeder settings.
- Every run counts.

| Scenario | base: ready (s) | + greedy settings | + adaptive start | Stalls (all variants) |
|---|---|---|---|---|
| Film | 9.2, 10.2 | 8.2, 8.2 | **6.8, 7.2** | 0 |
| Slow peers | 8.7, 10.2 | 9.2, 9.2 | 8.8, 8.8 | 0 |
| Swarm thins | 10.2, 10.2 | **8.7, 9.7** | 10.4, 10.8 | 0 |
| Pack episode | 7.2, 9.7 | 7.2, 11.8 | 6.2, 9.3 | 0 |

**What it says:**
- **Greedy settings:** about −1.5 s on the film and −1 s on the thin swarm. The slow and pack cases are within the
  run-to-run spread (±2 s). The deadlines already take the held piece away from the stalled peers, so shorter
  timeouts add little in this rig. It may matter more on real swarms with many slow peers, so it's switched off by
  default (`CLEARSTREAM_ENGINE_GREEDY=0`) until phase 4 measures it.
- **Adaptive start:**
  - About −2.7 s on the film and −0.7 s on the pack. It is no help where the swarm starts slowly, because the rule
    keeps 24 MiB until the rate is measured, and that is right.
  - It caused no stall in 60 s of playback, at 2 MiB (4 s of film).
  - In production the floor is the probe's 6 MiB, so expect about half this gain.
- **Neither moves the needle** the way the deadlines do: 36 s → 10 s for slow peers, 30 s → 9 s for packs, and 3
  of 3 runs stalled → 0 when the swarm thins.

**No inbound connections ("nat")** (`nat-results.jsonl`):
- The swarm: 1 MiB/s and 512 KiB/s dialable; 768 KiB/s and 512 KiB/s firewalled.

| Engine | Ready (s) | Film in after 60 s of playback | Download rate |
|---|---|---|---|
| Dialable (a forwarded port) | 8.7, 7.2 | 72 %, 71 % | ~2.6 MiB/s: the whole swarm |
| Not dialable (production: your-provider, no forwarding) | 9.2, 11.2 | 40 %, 41 % | ~1.5 MiB/s: only the dialable seeders |

- **What it means:**
  - A firewalled peer can only reach a dialable one. Without a forwarded port, the engine gets only the dialable
    share of the swarm's upload: here half, so 1.8× less throughput, and the opening 1–4 s later.
  - The opening suffers less than the throughput, because firewalled seeders find a dialable engine only at their
    next announce (10 s here; on the internet, the tracker interval, or DHT and PEX).
- **For production:** how much of a real swarm is firewalled is not measured here; the brief forbids public
  downloads. Phase 4 reads it per Get & play copy: `num_complete` (the scrape) against `num_seeds` (connected).
- **What it would take:** a forwarded port needs a VPN provider that offers one, plus
  `FIREWALL_VPN_INPUT_PORTS=6882` in gluetun, which recreates the tunnel. Both are the owner's call.
- **First NAT runs void, and why:** the first 4 NAT runs (in `greedy-results.jsonl`) showed no difference: 0.73
  against 0.72. The prototype tracker had kept the previous swarm's entries, so the "firewalled" seeders were also
  listed at their real port. The tracker is now fresh for each swarm, and the 4 runs above are after that fix.

## Decisions

### 1. VPN binding and the kill switch

| Decision | Why |
|---|---|
| The engine runs in gluetun's namespace, with `network_mode: service:gluetun`, as qBittorrent does. | Every packet leaves through the your-provider tunnel or not at all. gluetun's firewall (`FIREWALL=on`) is the first kill switch, and it is already proven for qBittorrent and Bitmagnet. |
| libtorrent is bound to `tun0` only: `listen_interfaces=tun0:6882` and `outgoing_interfaces=tun0`. | A second kill switch, for the case where gluetun's firewall rules are ever missing. `eth0` (the docker backend) is never used for peers. |
| The engine's own kill switch (`opening_engine/vpn.py`) reads `/sys/class/net/tun0/ifindex` and the interface's IPv4 address every 0.5 s. | It needs no capability and no gluetun API. |
| Down means `tun0` is missing or has no address. The session is paused at once (no peer, tracker or DHT traffic), and adds answer 503 `vpn_down`. | The app then says so instead of waiting. Reads still answer, so a paused film keeps its piece map. |
| Up means the link is seen up twice in a row (1 s). If the ifindex changed (a new tunnel), libtorrent is re-bound first, then resumed and re-announced. | qBittorrent wedges after a tunnel restart, re-listening on a dead socket (OPERATIONS.md "qBittorrent watchdog"). The engine re-binds instead. |
| **gluetun is never restarted, and its configuration is not changed.** | gluetun's environment (`FIREWALL_INPUT_PORTS`) would need a recreate, which restarts the tunnel and qBittorrent. So the API is a Unix socket instead (above). |
| Torrent port **6882** on `tun0`, with no forwarded port. | The namespace already uses 6881 (qBittorrent), 3334/udp (Bitmagnet's DHT) and 6771/udp (qBittorrent's LSD), read-only from `/proc/net` in gluetun. your-provider offers no port forwarding (`VPN_PORT_FORWARDING=off`), so like qBittorrent the engine makes only outgoing connections. That is enough for Get & play, which leeches from seeds. `FIREWALL_VPN_INPUT_PORTS` stays empty. With a forwarded port (AirVPN), the engine takes its own: "Port forwarding" under the compose change. |
| DHT on. | Bitmagnet's magnets carry no tracker. The app adds public trackers (`qbit.with_trackers`), but DHT finds more peers. It runs inside the tunnel, like qBittorrent's. |
| PEX on (libtorrent's default plugin). | It finds more peers, and only through the tunnel. |
| LSD, UPnP and NAT-PMP off. | LSD would multicast onto the docker bridge, outside the tunnel, and find nothing. UPnP and NAT-PMP have no router to talk to. (qBittorrent's LSD is on today: a side note, not changed here.) |

### 2. The interface to the app: one adapter, two engines

The adapter team builds this. It is recorded here so both sides agree on it.

- **One internal interface, `TorrentEngine`, with QbitClient's methods**: `torrents`, `files`, `properties`,
  `piece_states`, `add_magnet`, `add_torrent_file`, `pause`, `resume`, `delete`, `set_file_priority`, `top_priority`,
  `toggle_first_last_piece_prio`, `transfer_info` and `version`.
  - `app/qbit.py` already is that interface. The engine's client is a second `QbitClient` on the socket.
  - A `Router` holds both and is what `state.qbit` becomes when the flag is on. With the flag off, `state.qbit` stays
    the plain qBittorrent client, so nothing else in the app changes or knows.
- **Reads merge.** `torrents()` is qBittorrent's list plus the engine's. While a hash is in both (the hand-over),
  qBittorrent's row wins once it is complete or checking, and the engine's row wins until then.
  - The engine's rows carry `engine: "opening"`. `member_view` must drop it with the other non-member fields.
- **Per-hash calls go to whoever holds the hash**, taken from the last merged list, and asked again on a miss.
  - This covers `files`, `piece_states`, `set_file_priority`, `pause`, `resume`, `delete` and the toggles.
  - Calls for an unknown hash go to qBittorrent, as today.
- **Adds:**
  - A Get & play add goes to the engine with `clearstream_play=true`. That is `/from-result` with Play's intent; the
    add path already knows it, since it sends `top`. The flag must be on and the engine's health must say `vpn: up`.
  - Everything else goes to qBittorrent: Download, ready-ahead and Follow.
  - **A join** (the hash is already held) goes to whoever holds it, never to the other engine. One copy, one seeder.
- **The piece map and readiness:** no change. `partial.Pieces.get` asks the router for `piece_states`. `readiness`,
  `index_ranges` and the gate read the same 0/1/2 map.
- **The deadlines** (the only new calls):
  - Watch's availability poll sends `focus` with `index_ranges` and `start_bytes` as soon as it computes them. It
    already calls `readiness` on every poll.
  - `partial.Gate` sends `focus` with the read offset when a read opens or seeks, and at most every 2 s while reads
    continue. Gate already counts open reads per file (`Gate.reading`).
  - Both are skipped for qBittorrent rows.
- **`Pieces._unstick`** (pause/resume restarts) never runs for an engine torrent: deadlines replace it.
- **Stage logging (#162):** the "get and play stages" line gains `engine` ("opening" or "qbit") and `overdue_max`,
  the most overdue pieces seen while waiting. So the next real-download test can tell the engines apart without a
  probe.
- **Downloads page and rule 13:**
  - The rows look the same, so the page needs no change.
  - The engine never sees an account: adds carry no names, only the `clearstream` category and the save path.
    Attribution stays in the app's `submissions` table, keyed by info hash, which doesn't change at the hand-over.
  - Rule 13's member A/B test for the adapter: member B's availability answer and timings are identical whether
    member A's Get & play is in the engine or in qBittorrent. The engine is per-torrent shared state, like
    qBittorrent.
- **Cancel and delete:** these go to the holder. During a hand-over, the engine's delete cancels it, and it removes
  the copy from qBittorrent too if it was already added (`handover.hand_over`, tested).
- **Ready-ahead** stays in qBittorrent. It isn't watched, so deadlines buy nothing there. Play on a ready-ahead copy
  joins it in qBittorrent, which limits what the engine can do for that press (see "Risks").

### 3. The hand-over

| Case | What happens |
|---|---|
| **Single file, complete** | The engine flushes and stops the torrent (`release`). qBittorrent adds the same `.torrent` with the same save path and category, `skip_checking=true`: no disk read, and it seeds at once. Then the engine drops it, keeping the files. |
| **Cut-down pack** (only the episode was wanted) | `skip_checking` would claim the other episodes too, and qBittorrent would serve zeros for them and mark them done. So qBittorrent adds it stopped, sets the unwanted files to 0, rechecks (it hashes only what is on disk) and starts it. |
| **When** | At completion, but **never while the file is being played** (`handover.due`). During a recheck qBittorrent's piece map is half-checked, and the adapter lists qBittorrent's row once both hold the hash, so a viewer would stall. The engine waits for the gate's `playing: false` plus 60 s, or for 120 s without a focus. |
| **Letting go** | The engine drops its copy only once qBittorrent's row reads complete (`progress` 1) in a seeding state, never while it says `checking…`. Otherwise it retries in 60 s. |
| **The engine crashes mid-film** | `restart: unless-stopped`. On start, the engine reloads every torrent from `state/resume/*.resume`, written every 60 s and at completion. It re-verifies at most the pieces since the last save, and downloads no piece twice. Playback reads from disk, so it waits at most the restart (a few seconds). |
| **The engine is gone for good** (rollback) | `python -m opening_engine.adopt` (phase 2, in the engine's image) adds each `state/torrents/*.torrent` to qBittorrent with a recheck. The measured crash case below is this path. |
| **qBittorrent is slow, or down** | The engine's copy stays stopped on disk and the file plays from disk meanwhile. The hand-over is retried every 60 s (`HANDOVER_RETRY`). Nothing seeds twice, and nothing is deleted. |
| **Deleted mid-hand-over** | The job is cancelled. If qBittorrent already has it, qBittorrent's copy is deleted with its files, as the member asked. |
| **qBittorrent already holds the hash** | Not added twice. The engine drops its copy once qBittorrent's is done. |
| **Disk paths** | Both see the host's downloads folder at `/downloads` (the same bind), so qBittorrent's `save_path` is the engine's. The engine runs as `PUID:PGID` with `UMASK 002`, like qBittorrent, so qBittorrent can later move or delete the files. The app's library rows are keyed by path, so they don't move. |

The engine holds the hand-over, not the app. It knows the moment a torrent completes, and it runs while the app is
being redeployed. It reaches qBittorrent at `127.0.0.1:8080` inside the shared namespace, with the credentials the app
already uses, from a 0600 secret file.

### 4. Resources and security

- **Caps:** `mem_limit: 1g`, `cpus: 1.0`, `pids_limit: 256`, a read-only root filesystem, a 16 MB `/tmp`,
  `cap_drop: ALL` and `no-new-privileges`. It needs no `NET_ADMIN`, because gluetun owns the firewall.
- **Measured on the Jetson:** see "Resources" under "Prototype: measured on the Jetson".
- **Disk I/O:** the same writes as qBittorrent for the same download, through libtorrent 2.0's memory-mapped storage.
  The hand-over reads nothing for a complete single file. A cut-down pack's recheck reads the episode once (see the
  pack hand-over below).
- **Attack surface:** no new TCP port anywhere.
  - The API is a Unix socket (0660) in a folder mounted only into the app and the engine, behind a 32+ character
    token compared in constant time.
  - The torrent port is on `tun0` only, which takes no inbound connections (no forwarding).
  - The engine parses untrusted `.torrent`, magnet and peer input, as qBittorrent does, with the same libtorrent
    code base.
- **Supply chain:**
  - The image is built from the app's own pinned base (`python:3.12.16-slim-bookworm@sha256:935c3c5b…`).
  - One dependency: `libtorrent==2.0.11`, pinned by SHA-256 for aarch64 and x86_64 wheels
    (`opening_engine/requirements.txt`, `--require-hashes --only-binary=:all:`).
  - The wheel comes from the libtorrent project's own PyPI release. It links its own Boost and OpenSSL statically,
    so OpenSSL fixes arrive only with a new wheel. Watch libtorrent releases as we watch the app's lock file.
  - The fallback is Debian's `python3-libtorrent` (bookworm: 2.0.8, patched by Debian security).
  - The image has no pip and no shell at all (phase 2: "The engine image").

### 5. Rollback: one switch

**The owner's decision (2026-11-27): "adopt the engine natively, default our engine."** The engine is Get & play's
default path in production. `CLEARSTREAM_DEADLINE_ENGINE` stays, but only as the rollback switch: `true` in
production's compose, `false` rolls back to qBittorrent alone. The app's own default stays `false`, so a sandbox, a
test or a compose without the line runs qBittorrent alone.

- `CLEARSTREAM_DEADLINE_ENGINE` in the app's environment (the adapter's name, docs/TORRENT-ENGINES.md).
  - **`true` (production):** the router, with Get & play adds going to the engine while its health says `vpn: up`
    and `api: 1`. If the engine doesn't answer in time, or says `down`, Get & play adds go to qBittorrent. That
    fallback is automatic and logged.
  - **`false` (the rollback):** `state.qbit` is the plain qBittorrent client. Get & play adds go to qBittorrent, as
    before the engine.
- **Turning it off with downloads in the engine:** with the flag off, the app no longer sees the engine's torrents.
  The engine still finishes each one and hands it over by itself, and each reappears through qBittorrent. Until
  then, an unfinished one is missing from Downloads.
  - So turn it off when the engine holds nothing (`health.torrents == 0`), or accept the gap.
  - To remove the engine at once, retire it (`python -m opening_engine.adopt`, "The production compose change"
    below), then remove the container.
- The engine never touches qBittorrent's other torrents, so rolling back can't affect them.

### 6. The production compose change (ready to apply; NOT applied: the owner approves it first)

Prepared on day 27 (phase 2) against production's `~/.config/clearstream/docker-compose.yml` as it was read (read-only)
at 18:20 local, 2026-11-27: 315 lines, the app on `clearstream-nas:rackett-compat-20261028`, gluetun v3.41.3 with
`FIREWALL_INPUT_PORTS: '8080'`, qBittorrent 5.1.0-1 on 6881. Checked read-only in gluetun's namespace: the tunnel is
`tun0`, and 6882 is free (in use: 6881 qBittorrent, 3334/udp Bitmagnet's DHT, 6771/udp LSD, 8000, 9999, 5432).
gluetun's `post-rules.txt` drops only new connections to and from the backend network, which the engine never makes.
The lead shows the owner this diff; the desk applies it in a quiet window.

#### Rollback first

**Every compose command in this section** (desk review, M1) runs as
`DC="docker compose --project-directory /home/user/projects/clearstream/clearstream-nas -f /home/user/.config/clearstream/docker-compose.yml"`,
never a bare `docker compose`:
- Run from the project folder, a bare command picks up the stale `clearstream-nas/docker-compose.yml` (`name:
  clearstream`), the Nov 4 regression.
- Run without `--project-directory`, there is no `.env`, so `CONFIG_ROOT` falls back and the app gets an empty `/config`.
- **The app's restarts go through** `deployment/app-update.sh /home/user/.config/clearstream/docker-compose.yml
  /home/user/projects/clearstream/clearstream-nas`, which also checks the Rackett mapping, saves the old log and
  uses `--no-deps`.
- **Before every step**, save the compose file as a dated backup: `cp -p ~/.config/clearstream/docker-compose.yml
  ~/.config/clearstream/docker-compose.yml.before-engine-<step>-<UTC>`.

Each step is enough on its own; go as far as the problem needs.
1. **Flag off, then a restart:** in the app's `environment:` set `CLEARSTREAM_DEADLINE_ENGINE: 'false'`, then
   the app's restart through `app-update.sh` (above). From that moment every Get & play add goes to qBittorrent,
   as before the engine. The engine stays up and hands each torrent it still holds to qBittorrent by itself when it
   completes (5 "Rollback: one switch"); until then an unfinished one is missing from Downloads.
2. **The engine retired, nothing lost:** `$DC stop opening-engine`, then
   `$DC run --rm --no-deps --entrypoint python opening-engine -m opening_engine.adopt`. That hands every
   torrent of its state folder to qBittorrent with a recheck (same files, nothing downloaded twice; a torrent
   qBittorrent already holds is left to it) and prints one JSON line each; a `"failed"` one stays in the folder, and
   the command can run again. It refuses while an engine runs (`state/engine.lock`). `--list` shows the decisions and
   changes nothing.
3. **The service removed:** `$DC rm -f opening-engine`, then take out the `opening-engine:` block, the
   app's three engine lines, its `engine-run` socket volume line and its `clearstream_engine_token` secret, and
   the two top-level secrets; the app's restart through `app-update.sh`. The host steps' files can stay (inert) or go, all
   user-owned, so no root is needed: `${CONFIG_ROOT}/engine-run`, `~/.config/clearstream/secrets/engine-*`,
   `${CONFIG_ROOT}/opening-engine` (empty after step 2).

#### What must be true before the flip

1. **A green flag-on gate on the merge result** (phase 1's adapter + this phase 2, one image): `promises.sh --only
   1,2,3 --calm 6 --deadline-engine` three times and `--only 2 --slow-catalog 25 --deadline-engine` once, every run
   counted, plus the same runs with the flag off. Today's runs ("Phase 2: measured" below) are on the two branches'
   images, not yet the merge result.
2. **The engine healthy for 30 minutes before the app's flag is on:** the apply order below starts the engine first.
   Over those 30 minutes `GET /api/v2/clearstream/health` (through the socket; the engine has no shell, so from the app
   container, never printing the token: `docker exec clearstream-app python -c "import httpx; t=open('/run/secrets/clearstream_engine_token').read().strip(); print(httpx.Client(transport=httpx.HTTPTransport(uds='/run/engine/api.sock')).get('http://engine/api/v2/clearstream/health', headers={'X-Engine-Token': t}).text)"`) says `vpn: up`, `api: 1`,
   `tunnel_changes: 0`, the healthcheck stays healthy, `docker stats clearstream-engine` stays under the caps, and its
   log shows no `engine tick failed`.
3. **The final judge:** the owner-approved real-download re-test on production with the engine on (the day-27
   method, `~/.local/state/clearstream/getplay-d27/REPORT.md`): at most 2 % of presses not ready and a median under
   15 s. A miss is rollback step 1.

**Apply order** (the desk, a quiet window): the host steps; build the engine's image on the NAS from the merged commit
(`scripts/ci/build-engine-image.sh --check`, which prints the ID to pin); `$DC up -d --no-deps opening-engine` (the
app untouched, gluetun and qBittorrent not recreated: `--no-deps`); the 30 minutes of precondition 2; then
the flag line set to `'true'` and the app's restart through `app-update.sh` (with the full postdeploy); then the real-download re-test.

#### The diff

Additions only. gluetun, qBittorrent, Bitmagnet, the published ports and the backend network stay as they are.

```diff
--- ~/.config/clearstream/docker-compose.yml   (production, read 2026-11-27 18:20 local)
+++ ~/.config/clearstream/docker-compose.yml   (with the opening engine)
@@ services: app: environment: (after CLEARSTREAM_GPU) @@
       CLEARSTREAM_GPU: …
+      # The opening engine (docs/OPENING-ENGINE.md): Get & play's default path (owner, 2026-11-27).
+      # 'false' rolls back to qBittorrent alone (rollback step 1).
+      CLEARSTREAM_DEADLINE_ENGINE: 'false'   # 'false' while applied (review m2): set to 'true' only at the last step
+      CLEARSTREAM_DEADLINE_ENGINE_SOCKET: /run/engine/api.sock
+      CLEARSTREAM_DEADLINE_ENGINE_TOKEN_FILE: /run/secrets/clearstream_engine_token
       # Secrets from files instead of the environment (docs/SECURITY.md "Secrets"): create the files (mode 0600),
@@ services: app: (the commented "# secrets:" lines stay as they are; a real key after them) @@
     # secrets:
     # - clearstream_qbit_password
     # - clearstream_admin_password_hash
+    secrets:
+    - clearstream_engine_token
     devices:
@@ services: app: volumes: (after /run/clearstream-saves) @@
     - /run/clearstream-saves:/saves
+    # The opening engine's API socket (a user-owned folder, 0770 PUID:PGID; no root); no network port (OPENING-ENGINE.md).
+    - type: bind                        # long syntax (review m1): a missing folder refuses loudly, never root:root
+      source: /home/user/projects/clearstream/clearstream-nas/volumes/config/engine-run
+      target: /run/engine
+      bind:
+        create_host_path: false
     - type: bind
@@ services: (a new service, after qbittorrent:) @@
+  opening-engine:
+    image: clearstream-engine:<id>      # scripts/ci/build-engine-image.sh --check on the NAS; pinned by ID like the app
+    container_name: clearstream-engine
+    restart: unless-stopped
+    user: ${PUID:-1000}:${PGID:-1000}   # the same owner as qBittorrent's files (UMASK 002 in the engine)
+    network_mode: service:gluetun       # the tunnel or nothing, as qBittorrent
+    depends_on:
+      gluetun:
+        condition: service_healthy
+        restart: true
+      qbittorrent:
+        condition: service_healthy      # the hand-over's target
+    environment:
+      CLEARSTREAM_ENGINE_TOKEN_FILE: /run/secrets/clearstream_engine_token
+      CLEARSTREAM_ENGINE_API_SOCKET: /run/engine/api.sock
+      CLEARSTREAM_ENGINE_TORRENT_INTERFACE: tun0
+      # The listen port: 6881 is qBittorrent's, 3334/udp Bitmagnet's. With a forwarded port (AirVPN, below) this is
+      # that port, and CLEARSTREAM_ENGINE_ANNOUNCE_PORT only if the VPN forwards a different public port to it.
+      CLEARSTREAM_ENGINE_TORRENT_PORT: ${CLEARSTREAM_ENGINE_TORRENT_PORT:-6882}
+      CLEARSTREAM_ENGINE_ANNOUNCE_PORT: ${CLEARSTREAM_ENGINE_ANNOUNCE_PORT:-0}
+      CLEARSTREAM_ENGINE_QBIT_URL: http://127.0.0.1:8080
+      CLEARSTREAM_ENGINE_QBIT_USER: ${CLEARSTREAM_QBIT_USERNAME:-admin}
+      CLEARSTREAM_ENGINE_QBIT_PASSWORD_FILE: /run/secrets/clearstream_engine_qbit_password
+      CLEARSTREAM_DOWNLOADS_DIR: /downloads
+      CLEARSTREAM_ENGINE_STATE: /state
+    secrets:
+    - clearstream_engine_token
+    - clearstream_engine_qbit_password
+    volumes:
+    - type: bind                        # the very same bind as qBittorrent's
+      source: ${DOWNLOADS_ROOT:-./volumes/downloads}
+      target: /downloads
+      read_only: false
+      bind:
+        create_host_path: false
+    - type: bind                        # resume data, .torrent copies, engine.lock (long syntax: review m1)
+      source: /home/user/projects/clearstream/clearstream-nas/volumes/config/opening-engine
+      target: /state
+      bind:
+        create_host_path: false
+    - type: bind                        # the API socket (user-owned, 0770)
+      source: /home/user/projects/clearstream/clearstream-nas/volumes/config/engine-run
+      target: /run/engine
+      bind:
+        create_host_path: false
+    - /etc/vpn/resolv.conf:/etc/resolv.conf:ro      # gluetun's DNS, as qBittorrent mounts it
+    read_only: true
+    tmpfs:
+    - /tmp:size=16m
+    security_opt:
+    - no-new-privileges:true
+    cap_drop:
+    - ALL
+    mem_limit: 1g
+    cpus: 1.0
+    pids_limit: 256
+    stop_grace_period: 30s              # SIGTERM writes every torrent's resume data (Engine.shutdown)
+    healthcheck:                        # python, not a shell: the image has none
+      test: [CMD, python, -c, "import socket; s=socket.socket(socket.AF_UNIX); s.connect('/run/engine/api.sock')"]
+      interval: 30s
+      timeout: 5s
+      retries: 3
+      start_period: 20s
+    logging: *id001
@@ secrets: (top level, after wireguard_addresses) @@
   wireguard_addresses:
     file: …
+  clearstream_engine_token:
+    file: /home/user/.config/clearstream/secrets/engine-token          # 32+ random characters, 0600 PUID
+  clearstream_engine_qbit_password:
+    file: /home/user/.config/clearstream/secrets/engine-qbit-password  # qBittorrent's Web UI password, 0600 PUID
```

The engine's secret is named `clearstream_engine_qbit_password`, not the commented `clearstream_qbit_password`
production already reserves for the app (docs/SECURITY.md "Secrets"), so turning that one on later can't collide.

**Host steps** (the desk's, each once, before `up`; **no root**, no sudo password: lead and owner, 2026-11-28). Both
containers run as `${PUID}:${PGID}` (1000:1000: the app by compose's `user:`, the engine by its own `user:` line).
Compose bind-mounts a `file:` secret with the host file's owner and mode, so files that user owns at 0600 are readable
by both and by nobody else.
- The socket folder: `install -d -m 0770 /home/user/projects/clearstream/clearstream-nas/volumes/config/engine-run`
  (owned by the user who runs Docker Compose, 1000:1000; the absolute path, since the shell has no `CONFIG_ROOT`;
  production's `.env` gives `./volumes/config`). It replaces `/run/clearstream-engine` and its tmpfiles.d rule: it lasts across reboots, and the engine
  removes a stale socket at start (`opening_engine/api.py`, "a socket left by the last run").
- The secrets folder: `install -d -m 0700 ~/.config/clearstream/secrets`.
- The token: `(umask 077; python3 -c "import secrets; print(secrets.token_urlsafe(32))" > ~/.config/clearstream/secrets/engine-token)`.
- The qBittorrent password: copy the value of `CLEARSTREAM_QBIT_PASSWORD` from production's `.env` into
  `~/.config/clearstream/secrets/engine-qbit-password` inside `umask 077`, without echoing it (for example
  `sed -n 's/^CLEARSTREAM_QBIT_PASSWORD=//p' <env> > <file>`).
- Then check, without printing contents: `stat -c '%a %u:%g %n'` on both files gives `600 1000:1000`.
- Never in Git, `.env` or a log.
- `install -d -m 0750 /home/user/projects/clearstream/clearstream-nas/volumes/config/opening-engine` (the state
  folder, user-owned).

**What it does not change:** gluetun's environment, firewall and ports (so no tunnel restart); qBittorrent's
settings; the published ports; the backend network. The engine adds one process to gluetun's namespace and two
listening sockets on `tun0` only: 6882 TCP and uTP, and libtorrent's DHT on the same port.

#### Port forwarding (AirVPN, being tested)

Production may move to AirVPN with a forwarded port. The engine is ready for it, with no code change:
- **AirVPN gives several forwarded ports**, so the engine and qBittorrent each get their own. In AirVPN's client
  area forward two ports, one per client.
- **The engine's:** `CLEARSTREAM_ENGINE_TORRENT_PORT=<its forwarded port>` in production's `.env` (the compose line
  above reads it). libtorrent listens on it on `tun0` and announces it. Only if AirVPN maps a different public port
  to that local port: `CLEARSTREAM_ENGINE_ANNOUNCE_PORT=<the public port>` (libtorrent's `announce_port`; 0, the
  default, announces the listen port).
- **qBittorrent's:** `QBT_TORRENTING_PORT=<its forwarded port>` (production's compose already reads it).
- **gluetun:** `FIREWALL_VPN_INPUT_PORTS=<qBittorrent's port>,<the engine's port>`. That is a gluetun environment
  change, so it recreates gluetun and restarts the tunnel and qBittorrent: it belongs to the AirVPN move itself (the
  owner's), not to this change.
- What it buys: the prototype's NAT experiment ("The greedy layer", 4): a dialable engine got the whole swarm's
  upload, 1.8× an undialable one's. `docker exec clearstream-engine` has no shell; the listen port is in the health
  answer (`listen_port`).

## Phase 2: the engine behind the flag (day 27)

The phase-2 team, 2026-11-27, on 9dffbed plus the design team's files above (copied in: not yet on the tip). Nothing
of it runs in production. In short:
- **The image:** pinned and content-reproducible, no shell, no pip, runs read-only; built by
  `scripts/ci/build-engine-image.sh` on the Jetson (arm64) and the NAS (amd64). CI's jobs have no Docker, so CI runs
  the engine itself instead, with the same pinned wheel.
- **Adopt:** after a restart each torrent is resumed, rechecked, forgotten, or its hand-over finished in qBittorrent,
  from the state folder and qBittorrent's row (`opening_engine/adopt.py`); the same module retires the engine.
- **Trackers:** a curated list in config (`opening_engine/trackers.txt`), on `.torrent` adds and magnets, never on a
  private tracker's torrent.
- **Testing:** the real engine on a loopback swarm in CI, and one contract suite run against the real engine, the
  app's double and the adapter team's fake, so a double that drifts fails CI.
- **The kit:** `sandbox.sh up --deadline-engine` runs the real engine and a local swarm beside the sandbox, and
  `promises.sh --deadline-engine` gates Get & play through it.
- **Port forwarding:** an env var for the listen port and one for `announce_port` ("Port forwarding" above).
- **Four engine bugs found by the real-engine tests**, fixed ("What the real engine found").

### The engine image

`opening_engine/Dockerfile`, built from `clearstream-nas/`:
- **Pinned:** the app's own base by its multi-arch index digest (`python:3.12.16-slim-bookworm@sha256:935c3c5b…`), and
  libtorrent 2.0.11's cp312 manylinux wheels by SHA-256 (`opening_engine/requirements.txt`, `--require-hashes
  --only-binary=:all: --no-deps`). Both hashes were checked against the wheels PyPI served on 2026-11-27.
- **Hardened:** user 10001 by default (compose runs it as `PUID:PGID`); no pip, setuptools or wheel; **no shell**:
  `/bin/sh`, `bash`, `dash` and `rbash` are removed in the last `RUN` (`docker run --entrypoint /bin/sh` answers "no
  such file"); the healthcheck is `python`. It runs with a read-only root (`--read-only`: libtorrent imports, the
  engine starts), writing only `/state`, `/downloads`, `/run/engine` and a 16 MB `/tmp`.
- **Small:** 150,090,885 bytes on amd64 (the NAS), 175,364,692 on arm64 (the Jetson).
- **Content-reproducible:** no `.pyc` in its layers, `SOURCE_DATE_EPOCH` from the last commit that touched
  `opening_engine/`, and the user written into `/etc/passwd` directly (`useradd` stamps `/etc/shadow` with the day's
  date). `build-engine-image.sh --check` builds twice, the second without the cache, and compares the two images'
  content manifests (`scripts/ci/image_manifest.py`: every path's mode, owner, size and SHA-256):

| Machine | Build, cached → no cache | Files | Differ |
|---|---|---|---|
| desktop (amd64) | 28 s → 15 s | 6,086 | 0 |
| Jetson (arm64) | 25 s → 11 s | 6,081 | 0 |

- **Not byte-identical:** the two builds' image IDs differ. Both machines run Docker's classic overlay2 store, which
  re-stamps layer files with the build's own times; BuildKit's `rewrite-timestamp` applies only to its OCI exporter.
  That needs a `docker-container` builder (a privileged BuildKit container: card rule 4) or the containerd image
  store, both a CI-team and owner decision. Until then the manifest is the reproducibility check.
- **Why CI doesn't build it:** the Jetson runner never mounts Docker's socket into jobs (`docker_host: "-"` in
  `/storage/ci-runner/config.yaml`: a mounted socket is root on the Jetson; `<private checkout>`). Building in
  CI would need a rootless BuildKit daemon on the Jetson that jobs reach, or that socket. CI tests the engine itself
  instead (below), with the very wheel the image installs.

### Adopt after a restart, and retiring the engine

`opening_engine/adopt.py` (no libtorrent) decides each torrent of the state folder at the engine's start, from its
files there and qBittorrent's row for the hash (`adopt.decide`):

| qBittorrent's row | The engine's files | Action |
|---|---|---|
| complete, seeding | any | **forget**: the hand-over had finished before the restart; the engine's state goes, the files stay |
| present, not done, with `handover` in meta | any | **finish the hand-over** in qBittorrent (recheck, start, wait for done), never loaded beside it |
| present, not done, no `handover` | any | **wait**: qBittorrent's own copy; decided again every minute |
| unknown (qBittorrent unreachable), `handover` in meta | any | **wait**, decided again every minute |
| none, or unknown without `handover` | readable resume data | **resume**: as before, nothing re-verified |
| none, or unknown without `handover` | a `.torrent`, no usable resume data | **recheck**: from the `.torrent`, the data on disk verified, the curated trackers again |
| none | neither | **drop**: nothing to load (a magnet whose metadata never came); the files stay |

- `meta/<hash>.json` now also keeps the save path, `trackers_pending`, and `handover` (written before qBittorrent's
  add, so a restart in the middle finishes the hand-over in qBittorrent instead of loading the torrent beside it).
- The engine holds `state/engine.lock` while it runs; a second engine on the same folder refuses to start.
- **Retiring the engine:** `python -m opening_engine.adopt` (in the engine's image, with the engine stopped: rollback
  step 2 above) hands each torrent to qBittorrent stopped, its unwanted files at 0 (from the resume data), rechecked
  and started; one without metadata goes as a magnet with its trackers; one qBittorrent holds is left to it. Each
  success is forgotten; a failure stays for the next run.
- Tests: 8 decisions and the retire paths in `tests/test_opening_engine_adopt.py`; the real engine's restart, recheck,
  forget and mid-hand-over cases in `tests/test_opening_engine_lt.py`.

### Trackers

- **The list is config:** `opening_engine/trackers.txt` (shipped in the image; `CLEARSTREAM_ENGINE_TRACKERS_FILE`
  points elsewhere). One URL a line, `#` comments; a line that is no announce URL stops the engine's start.
- **Its source:** the ten UDP trackers of [PLAY-NOW.md](PLAY-NOW.md) "Public trackers on tracker-less magnets" (probed
  2026-11-21), which are also `app/qbit.py`'s `PUBLIC_TRACKERS` and production qBittorrent's `add_trackers`. A test
  keeps the file equal to `PUBLIC_TRACKERS`.
- **When** (`opening_engine/trackers.py`):
  - a `.torrent`: at the add, unless it is private (`ti.priv()`);
  - a magnet naming no tracker, or only curated ones: at the add. The app's add puts `PUBLIC_TRACKERS` on a
    tracker-less magnet before the engine sees it; treating those as "may be private" kept the kit's first Get &
    play from finding anyone for 21 s;
  - a magnet naming any other tracker (maybe a private tracker's passkey): only once the metadata says it isn't
    private. Until then its info hash goes to its own trackers only. (libtorrent never serves a private torrent's
    metadata to a magnet, so a private one waits for ever, with the curated list never told.)
- `announce_to_all_trackers` and `announce_to_all_tiers` are on: Get & play wants every peer any tracker knows.
- **Through the VPN only:** libtorrent's `outgoing_interfaces` and `listen_interfaces` are `tun0`, behind gluetun's
  firewall, and the names resolve through gluetun's DNS (the compose change mounts qBittorrent's `resolv.conf`).

### Testing the engine: a test double that can't drift (the owner's ask, day 27)

The owner: since the engine is ours, its test double should come from the engine itself, not be hand-emulated like
the fake qBittorrent (three teams hit that fake differing from the real one on day 27).
- **(a) The real engine in CI**, on a tiny loopback swarm (`tests/engine_swarm.py`): a stdlib HTTP tracker, a
  throttled libtorrent seeder and `opening_engine.Engine` itself behind its Unix-socket API, a few MiB, nothing
  beyond 127.0.0.1. The kill switch watches a copy of `lo`'s `ifindex` that a test can remove.
  `tests/test_opening_engine_lt.py` (11 tests): downloads through the curated tracker, private torrents, a magnet's
  deferred trackers, the announce port, the deadlines (the index in before the middle), restart from resume data,
  recheck from the `.torrent`, forget and finish-hand-over after a restart, and the hand-over itself.
  - CI installs the wheel with `scripts/ci/engine-libtorrent.sh` (the image's pin, `--require-hashes`) whenever the
    selection has an engine test (the full tier always), and sets `CLEARSTREAM_LIBTORRENT=required`: a broken install
    fails the run instead of skipping it. Locally: `pytest-ffmpeg51.sh --libtorrent`.
  - libtorrent runs fine on the runner: the job container's loopback is all it needs.
- **(b) One contract, three backends:** `tests/test_engine_contract.py` (14 checks) drives every call the adapter
  makes through the app's real client (`app.engine.DeadlineEngine`) against the real engine, against
  `tests/engine_double.py` `OpeningDouble` (the in-process double for the app's tests, built to v1), and against
  the adapter team's `FakeOpening`. A check also fails when the adapter's `TorrentEngine` gains a call the contract
  doesn't cover. `FakeOpening`'s drifts on 9dffbed are xfails, each named (`DRIFTS`): 11, among them a delete of an
  unknown hash answering 404, health answering 503 with the VPN down, and a fixed piece map. The adapter team fixed
  the first two on its branch (f4b6b99); swapping `FakeOpening` for `OpeningDouble` ends the list.
- **Proof that it catches drift** (each fix reverted alone in a scratch copy, the test that guards it run):

| Reverted | Caught by | Result |
|---|---|---|
| `metainfo` reading libtorrent 2.0's dict trackers as objects | `test_a_play_magnet_…_keeps_its_torrent` | fails |
| a `.torrent`-only restart left paused | `test_a_restart_without_resume_data_…` | fails |
| a `.torrent`-only restart without the curated trackers | the same | fails |
| curated trackers on a private torrent | `test_a_torrent_file_gets_the_curated_trackers_and_a_private_one_never_does` | fails |
| a restart ignoring qBittorrent's complete row | `test_a_restart_forgets_…` | fails |
| `OpeningDouble` answering 404 to a delete of an unknown hash | the contract's `[double]` (the `[engine]` one passes) | fails |

- **(c) Moving the app's Get & play tests onto the real engine:** 38 test files (364 tests) drive Get & play through
  conftest's `FakeQbit` today. About 40-60 of them test what both engines share and could run on the real engine
  through the router: readiness from the piece map, the pack's file priorities, availability while downloading,
  delete during a hand-over. The rest test qBittorrent itself (its queue, force start, `_unstick`, the v4/v5 rename,
  its login ban) and stay on the fake. Cost, from today's numbers: a real-engine test takes about 4 s alone (the
  swarm's start plus a few MiB at the throttle), so 50 of them add about 40 s to the full tier at 5 workers, or about
  15 s with one swarm per worker shared by the tests. Not built this round: the router tests belong to the adapter
  team, and the contract suite first.

### What the real engine found

- **libtorrent 2.0's Python `torrent_handle.trackers()` returns dicts**, so the skeleton's `metainfo()` (`t.url`) raised
  on every magnet's metadata: the `.torrent` was never kept, so no magnet could be handed over or adopted. Fixed
  (`t["url"]`; `info_section()` instead of the deprecated `metadata()`).
- **A `.torrent`-only restart stayed paused** (libtorrent's default add flags include `paused`) **and lost the curated
  trackers.** Fixed.
- **The app's own `PUBLIC_TRACKERS` made every Get & play magnet "possibly private"**, so the curated list waited for
  metadata. Fixed (named trackers that are all curated count as none).
- **For the adapter team (reported, theirs to fix, fixed on their branch):** the router lacked `force_start`,
  `add_tags` and `remove_tags`, which `watch.force_now` calls on every Play add: with the flag on, an
  `AttributeError` in a background task.

### Phase 2: measured

**Tests** (desktop, `pytest-ffmpeg51.sh --ci --libtorrent`, the release image's Python 3.12, load 7-19): the engine's
five files, `test_engine_router.py` and `test_ci_testmap.py`: **133 passed, 11 xfailed** (`FakeOpening`'s named
drifts), 0 failed; the kit's 39 files (`test_sandbox*.py`, `test_promises*.py`, the new `test_sandbox_d27_engine.py`
among them): **499 passed, 24 skipped**, 0 failed. **On the Jetson, in
CI's own image** (`sha256:94519f9f…`, capped 4 GB / 4 CPUs, load 5.2-5.8): the wheel installed in 3.6 s; the engine's
five files plus the router's tests took 47 s at 4 workers (105 s for the real-engine and contract files alone, in
one process), exit 0.

**CI minutes added:** a full tier, about 4 s of install plus the real-engine tests spread over its 5 workers: about
0.5 min. A fast tier that touches no engine file: 0 (no install, no engine test selected). One that does: about 1 min.

**Press → ready on the kit's swarm** (`sandbox.sh getplay`, The Matrix, the 70 MB kit film, one seeder at 4 MiB/s;
phase 1's image `clearstream-nas:engine27p1-f4b6b99`, load 6.5-7.5):

| Flag | Engine | Runs | Ready (s) | Median |
|---|---|---|---|---|
| on | the real engine, from the local swarm | 6 | 5.75, 6.87, 7.24, 7.96, 9.09, 9.09 | 7.6 |
| off | the fake qBittorrent ("healthy": 4 MiB/s, simulated) | 1 counted | 4.10 | — |

- Four more flag-off runs are void, all counted: the first removal step between runs didn't reach the fake
  qBittorrent's copy, so two found the file already there (ready 0.38 s and 0.35 s) and two found it in the library;
  and the host's load rose to 19-25 (other teams' WebKit runs).
- The flag-off number is the fake's model of qBittorrent, not qBittorrent: it isn't a measure of the engine against
  qBittorrent (that is the prototype's table above, and phase 4's real downloads). What the flag-on runs show: Get &
  play works end to end through the real engine, the router, the socket and the token, at about the swarm's speed:
  the app waits for 24 MB (`READY_BYTES`) at 4 MiB/s.
- **Why the fake looks faster here (a lead, not confirmed):** at the first bytes the fake reported its full 4.0 MB/s
  (4.8 MB in at 2.8 s, ready at 4.1 s), the engine libtorrent's ramping rate (0.4 MB/s), and the app kept waiting
  for 24 MB. That fits the app sizing the opening from the reported speed (`partial.start_bytes`); the app's own
  logs weren't checked. Phase 1's focus and the adaptive start are where it would change.

**The gate** (`promises.sh --calm 6`, desktop, phase 1's image `clearstream-nas:engine27p1-f4b6b99`, the engine
`sha256:48cf60bb…`, 2026-11-27 18:35-18:55 local; every run counted, kept in
`~/.local/state/clearstream/engine-phase2-d27/gate/` with each run's log, play.json files and sandbox logs):

| Run | Flag | Promises | Result | Promise 2: press → first frame |
|---|---|---|---|---|
| on-1, on-2, on-3 | on (`--deadline-engine`) | 1 (Chrome, WebKit), 2, 3 | 12 of 12 PASS | 8.45, 8.09, 7.07 s |
| on-slow | on, `--slow-catalog 25` | 2 | PASS (WARN: first key → frame 40.3 s, the injected catalog delay) | 6.33 s |
| off-1, off-2, off-3 | off (the fake qBittorrent) | 1 (Chrome, WebKit), 2, 3 | 12 of 12 PASS (one WARN: a fragment 2.3 s after the release, at load 8.1) | 3.99, 3.96, 3.82 s |
| off-slow | off, `--slow-catalog 25` | 2 | PASS (WARN: first key → frame 34.6 s, the same delay) | 3.96 s |

- 8 runs, 26 promise results: 26 PASS, 0 FAIL, 0 inconclusive, 0 voids, no WebKit start wedge. Load 4.4-8.1.
- Each flag-on promise 2 went through the engine: the swarm seeded the title, the engine's log shows the add, and
  the fake qBittorrent's log never names it.
- This is phase 1's branch plus this phase's kit and engine: the app code is phase 1's alone (phase 2 changes none),
  so it is the two branches' merge result as of f4b6b99, not yet the merged commit.
- Phase 1's `focus` calls are not on 9dffbed. Without them the engine runs on its own guess (the largest file's head
  and its last 2 pieces) and its window doesn't follow playback; the adaptive start's smaller opening isn't sent
  either, so the app still waits for 24 MB.

## Round 2 (day 27 evening): the opening first, one window per file

The phase-2 team, on the tip 1f13173 with phase 2 (c545cb6) applied. The owner approved section 6; the engine goes to
production once the merged gate passes and phase 1's flag-on fixes are in.

### The opening first (why the kit's engine was slower than the fake)

- **The evidence** (the small-fixes team, GET-AND-PLAY.md "Day 27: the partner copy, held state and the add's force
  start", item 6): at ready the app's need was 8 MiB, the head 8.4-13 MB, but the engine had fetched 19-25 MB. The time
  went to the engine's piece order, not to the app's sizing (my round-1 lead, `start_bytes`, didn't fit).
- **Seen directly** (a probe on the loopback swarm shaped like the kit: a 70 MB file, 256 KiB pieces, one seeder at
  4 MiB/s, the app's focus with an 8 MiB need; 3 runs, the release image's Python, load 5.8-6.4): until the
  metadata the engine fetched pieces 0, 1, 2… in order. The moment the app's first focus landed (1.3-1.5 s), 18-33
  pieces were in flight at once: the opening, the index and the 60 s window past the opening (pieces 32-62, with
  the kit film's 262 KB/s). The 8 MiB head was whole at 5.3-5.8 s, with 17-18 MB in by then, and 34-37 pieces past
  the head finished before it.
- **The cause:** libtorrent treats every piece with a deadline as time-critical and spreads its requests over all
  of them. The 40 ms stagger orders the opening, but the window's far deadlines (14-60 s ahead) joined the same
  pool, so one seeder's speed was shared between what Play waits for and what it will need a minute later. Not the
  stagger, not `set_piece_deadline`'s flags, not sequential download (the head was in order until the window came).
- **The fix** (`plan.plan`): while the read position is inside the opening, no window until the index and the
  opening are in; the next refresh (0.5 s) adds it. A read past the opening (a seek) gets its window at once.
- **Loopback, after** (the same probe, 3 runs): head whole at 3.85-4.44 s (was 5.35-5.82), 10.0-12.1 MB in by then
  (was 17.3-18.1), 0-8 pieces past the head first (was 34-37), besides the 6 index pieces the opening needs.

**Kit press → ready** (`sandbox.sh getplay`, The Matrix, the 70 MB kit film at 4 MiB/s, the tip's app image
`clearstream-nas:release-1f13173`, flag on; 5 presses an arm, every run counted, 15 of 15 answered; load 4.1-6.9;
`~/.local/state/clearstream/engine-phase2-d27/round2/`):

| Arm | Engine | App | Ready (s) | Median | At ready (the app's stage lines): got / head / need |
|---|---|---|---|---|---|
| before | round 1 (`sha256:48cf60bb…`, the gate's) | tip | 8.23, 7.96, 6.82, 7.94, 7.94 | 7.94 | 24.7-34.4 MB / 8.4-10.5 MB / 8 MiB |
| engine fix | round 2 (`sha256:77f63282…`) | tip | 3.79, 3.47, 2.36, 3.47, 5.70 | 3.47 | 10.2-12.4 MB / 9.2-13.1 MB / 8 MiB |
| engine fix + steady | round 2 | tip + `app/partial.py` (`--only`) | 3.76, 3.54, 2.43, 3.49, 3.57 | 3.54 | 9.9-14.0 MB / 8.9-11.3 MB / 8 MiB |

- The engine is now as fast as the fake qBittorrent was in the kit (the small-fixes team's 3.0-3.2 s ready, round
  1's 4.10 s getplay). Each arm's first press includes the magnet's metadata (2.6 s "details"); the later ones found
  the seeder at once.
- The 5.70 s press had an 8 MiB need too: not the speed rule below. Its cause isn't known.
- The steady speed changes nothing in the kit, where the speed never dipped at ready; it guards production's real
  swarms (GET-AND-PLAY.md "Day 27: a steady opening size").

### One window per file (phase 1's proposal, the desk's MAJOR 9)

- **Before:** focus was per torrent. A focus naming another file cleared every deadline, so member A playing E2
  (the gate, every 2 s) and member B waiting on E3 (each poll) reset each other.
- **Now** (`Entry.windows`, `plan.merged`, `plan.expire`): one `Focus` per file; each call moves only its file's.
  Each file's plan staggers its index and opening from now, and the plans are merged by time, so two openings
  interleave piece by piece; a piece two windows share takes the earlier deadline. A window goes when it isn't
  `playing` and hasn't been focused for 120 s (`WINDOW_STALE`, the hand-over's `PLAYING_STALE`), or when its file
  priority goes to 0. The engine's own metadata guess is one more window, dropped at the app's first focus and never
  back. The hand-over waits while any window is played.
- **Announced** additively within v1: health's `"focus": "file"` (`opening_engine.FOCUS_MODE`). Old single-window
  calls work unchanged; the adapter sends every file's window only when it reads the field (phase 1, round 2).
- **Measured on the swarm** (a 3-episode pack, 3 MiB each, one seeder at 1 MiB/s; A on E2 and B on E3, their focus
  calls interleaved every 0.25 s; 3 runs each):

| Focus | E2's opening in (s) | E3's opening in (s) | E1 by then |
|---|---|---|---|
| one window per file (now) | 3.51, 3.51, 3.51 | 3.51, 3.01, 3.51 | 0.26-0.33 MB |
| one per torrent (before, emulated) | 9.02, 9.03, 10.53 | 2.51, 2.51, 2.51 | 3.15 MB (all of it) |

  Before, whoever spoke last held every deadline, and the other episode waited behind E1 in Play's sequential order.

### A delete without files

The adapter's fall-back (phase 1, round 2) drops the engine's copy of a hash qBittorrent took, with `deleteFiles=false`.
The engine never touched the files then, but a hand-over in flight, cancelled by that delete, deleted qBittorrent's
copy with its files. Now (`handover.Job.delete_files`) only a delete with files takes qBittorrent's copy out; one
without leaves it and finishes its steps (filePrio, recheck, start), so it isn't left stopped half-way.

### Tests (round 2)

- `test_opening_engine.py`: the opening first (`test_no_window_competes_with_the_opening_until_it_is_in`, and the
  first plan test now says the window waits), two files' windows merged and interleaved, a window's expiry, the
  hand-over cancelled without files.
- `test_opening_engine_lt.py`: two members on two episodes of one pack, both keeping deadlines on every poll and
  neither starved (the real engine on the swarm).
- `test_engine_contract.py`: health's `"focus": "file"`; two files' windows both counted (the row's `deadlines` is
  the engine's merged plan over the piece map); a delete without files leaves them on disk; the v1 double
  (`OpeningDouble(focus_mode=None)`) for an engine without the field, which keeps one window. `OpeningDouble` now
  counts its deadlines with the engine's own `plan.merged`. One `FakeOpening` drift is gone (phase 1 fixed the delete
  of an unknown hash); three new checks are drifts of it, 13 xfails in all.
- **Fail-before** (each change reverted alone in a scratch copy): the window held back, the per-file windows, and the
  cancel without files each make their tests fail (6 of 6).
- **Counts** (desktop, `pytest-ffmpeg51.sh --ci --libtorrent`, load 4.4): the engine's files, the contract, the kit's
  engine tests, `test_partial_steady_speed.py`, `test_ci_testmap.py` and the 12 files that read `partial.opening`,
  `start_bytes` or `need_bytes`: **253 passed, 13 xfailed**, 0 failed.

### The gate (round 2)

`promises.sh --calm 6`, desktop, the merge result as an image (`clearstream-nas:engine27p2r2`: the tip 1f13173 with
this change, `app/partial.py` included) and the final engine (`sha256:2dfa2c87…`), 2026-11-27 19:53-20:19 local; every
run counted, kept in `~/.local/state/clearstream/engine-phase2-d27/round2/gate/`:

| Run | Flag | Result | Promise 2: press → first frame |
|---|---|---|---|
| on-1, on-2, on-3 | on (`--deadline-engine`) | 12 of 12 PASS (on-1's promise 1 taken at load 20.5) | 6.91, 5.17, 6.94 s (round 1: 8.45, 8.09, 7.07) |
| on-slow | on, `--slow-catalog 25` | PASS (WARN: first key → frame 36.9 s, the injected delay) | 6.27 s |
| off-1, off-2 | off | 8 of 8 PASS | 4.10, 3.96 s |
| off-3 | off | **1 BREAK**: promise 1 in WebKit, "play didn't finish: killed after 360 s" (load 9.0); 3 PASS | 4.21 s |
| off-slow | off, `--slow-catalog 25` | PASS (WARN: first key → frame 34.4 s) | 3.99 s |

- **26 results: 25 PASS, 1 BREAK.** No start wedge, no inconclusive.
- **The break's mechanism** (the kit's own trace, `slowreq`): `GET …/seg00001.m4s` of the on-disk "Sandbox Long MKV
  Film" was answered and the proxy had that answer (`proxy_fwd → proxy_ans` 0.00 s), but WebKit never received it in
  358 s: held between the kit's proxy and WebKit, outside the app. Flag off, a library film: neither the engine nor
  `partial.opening` (a download's availability poll) is in its path. The same class as the small-fixes team's v2-c
  break and the race gate's "OFF c" today: a library film's first segment after init, in WebKit. Third time today:
  a kit issue for the tools team.
- Promise 2 through the engine is still 1-3 s behind the fake there, though ready is now level in `getplay` (3.5 s);
  what fills the time after ready wasn't looked at this round.

### The merge desk's review of round 2 (2026-11-28)

No blocker. The delete-without-files fix holds: no delete with `deleteFiles=false` reaches qBittorrent's or a family
download's files, and a delete with files takes only that torrent's own.
- **MAJOR, reachable with the flag off, fixed by the desk:** `steady_speed` took the best reading of 5 s, so after a
  fast peer choked, Play kept the 8 MiB opening for 5 s on a download slower than the film (an early start that could
  stall; production's qBittorrent polls go through `partial.opening`). It now takes the upper median of the 5 s: one
  low reading among fast ones is still ignored, and a download that is mostly slow gets 24 MiB at once. `held` reads
  the raw speed again. Test: `test_one_low_reading_keeps_the_8_mib_opening_and_a_steady_slow_download_gets_24`.
- **MAJOR, flag on, before the flag goes on (the lead, 2026-11-28: the phase-1 team's round 3, a step-4 condition):** a member's "remove, keep files" (the Downloads
  delete's default, and cancel, race and keep-expiry with shared files, and metadata expiry) during a hand-over:
  when the cancel lands while `hand_over` is still in `login()` or `q.info`, the app's qBittorrent delete is a no-op
  (qBittorrent lacks the hash yet), then the hand-over adds it and qBittorrent keeps seeding a download the member
  removed. No data lost; the removal is ignored. Fix: the job records whether the engine made the qBittorrent add; a
  cancel without files after that add removes it from qBittorrent without files (or the add is skipped once cancelled).
  - **Fixed adapter-side (engine phase 1 round 3, TORRENT-ENGINES.md "Round 3"):** the router remembers a member's
    removal and, when qBittorrent lists the hash, removes it there as the member asked, unless another account added
    or joined it since. The engine is unchanged, so this holds on any engine version. An engine-side skip of the add
    once cancelled would still save the recheck's disk read; optional.
- **MINOR, flag on:** a delete between `release()` and `entry.job = ...` (`engine.py` ~487) pops the entry with no
  job; `_hand_over` can then hand over a deleted torrent (with files deleted, a "skip" add claims complete files). Set
  the job and check the entry under `self.lock`, and have `remove()` take it.
- **MINOR, flag on:** a cancelled-without-files hand-over that then fails (a QbitError) leaves a "recheck" add stopped
  for good, with nothing to retry. Start it best-effort, or log it for attention.
- **MINOR, flag on:** playing windows never expire (`plan.py` ~126): a lost final `playing=False` keeps a window
  advancing for the rest of the file. Expire them after `handover.PLAYING_STALE` without a fresh focus.
- **`"focus": "file"`:** neither direction breaks. An older app on a newer engine leaves the old file's window up to
  120 s beside the new one (bandwidth only); a newer app on an older engine keeps item 9's v1 rule.
- NITs: `_refresh` asks `get_file_priorities()` every 0.5 s before its early return; the steady-speed test's
  `gate.focus` fake takes any call (rule 7).

## Day 28: the first production findings (engine team, round 3)

Riptide's engine has run in production since day 28 (the app's flag on at 05:43 UTC). Morning triage
(`~/.local/state/clearstream/team/triage-d28.md`) found three engine issues. Started from 41337a3 (the local
`origin/main`; `git fetch` isn't available to this task). The engine in production is the
same code (`clearstream-engine:aae0dcf40b6f`).

### 1. One hand-over per torrent (triage A, MAJOR)

- **Production, 06:01:22 UTC:** the first hand-over logged "handed over … skip, stalledUP", then
  `RuntimeError: invalid torrent handle used` from a second `_hand_over` thread at `ses.remove_torrent`.
- **The mechanism, confirmed against the code:** `_tick` (every 0.5 s) started a hand-over thread whenever
  `entry.job is None`. The thread set `job` only after `release()`, and `release()` waits for the save-resume alert,
  which only the next tick pops. So that very tick started a second thread. Both released, both asked qBittorrent; the
  first removed the handle and the second's `remove_torrent` raised. A second qBittorrent add was possible whenever the
  second thread reached the add before the first had listed the torrent.
- **The fix** (`handover.Claim`, `handover.start_now`, `Engine._hand_over`): the tick claims the torrent atomically
  before it starts the thread, so later ticks start nothing; the thread gives the claim back however it ends (a
  failed try is retried after `HANDOVER_RETRY`). A handle already gone is never removed again, and any other failure
  in the thread is logged and retried instead of ending it silently. A release that finds the wanted files unfinished
  waits `HANDOVER_RETRY` too, rather than releasing on every tick.
- **Tests:** `test_ticks_while_a_hand_over_waits_never_start_a_second_one` (an injected clock: ticks at 0.5 and 1.0 s
  while the thread holds the claim start nothing), `test_one_claim_however_many_ask_at_once` (8 threads, one winner),
  and on the real engine `test_a_finished_film_is_handed_over_once_…` (one hand-over attempt, one qBittorrent add, no
  thread exception). With the claim reverted, the injected-clock test and the real-engine test fail.

### 2. Slow first lookups (triage F and the 14.3 s metadata)

- **Production's engine log** (read-only, names masked), the press at 05:48:29, the engine's first after 2 h 44 min
  idle: 7 of the 10 curated UDP trackers "timed out" at the same millisecond, 10.0 s after the add (libtorrent's
  `tracker_receive_timeout`), then each failed again with "torrent aborted", 0.5-7.5 s later. The other 3
  (opentrackr, stealth.si, torrent.eu.org) logged no error. The next press, 3 min later, had only explodie.org time
  out (5 times in 8 min).
- **What "torrent aborted" means here** (libtorrent 2.0.11's source, `udp_tracker_connection::name_lookup`): a UDP
  tracker request fails `torrent_aborted` only when its **hostname lookup succeeds after the request was already
  cancelled**. So those lookups took 10.5-17.5 s. It is not the torrent being paused or removed, and not the file
  selection (nothing in the app's log lines up: the selection came at 05:48:43, after metadata).
- **Why lookups were slow for the engine and not for qBittorrent:** both resolve through gluetun, whose DNS goes over
  TLS. gluetun's log shows that TLS connection "renewing" (a new handshake) for requests after quiet spells (11-27,
  04:20 and 10:17-10:18). qBittorrent announces to the same ten trackers all day for its many torrents, so its lookups
  stay cached (libtorrent caches 20 min); the engine had been idle, its cache was cold, and every name waited on
  gluetun at once.
- **Reproduced** (a throwaway container, a resolver that answers a name it hasn't seen for 300 s after 12 s, as cold,
  and at once while cached; `~/.local/state/clearstream/engine-r3-d28/dns_probe.py`): the UDP tracker logged "timed
  out" at 10.0 s, then "torrent aborted" at 12.0 s when its lookup came back, as in production. The magnet's metadata
  came after **25.5 s** (its HTTP tracker waited on DNS too). With the warmer below run once first: **1.5 s**.
- **The fix** (`opening_engine/warm.py`, the engine's `_warm_loop`): while the tunnel is up the engine looks up every
  curated tracker's host and every DHT router's every 240 s (`WARM_EVERY`, under libtorrent's 1200 s cache), so
  gluetun's cache stays filled and its TLS connection in use. Tracker hostnames only, through the tunnel's DNS: no
  hash, no account. A name that doesn't resolve is logged by name ("names not resolved").
- **DHT routers:** libtorrent's default is one router (`dht.libtorrent.org:25401`); one slow lookup and the DHT
  starts empty. The engine now has qBittorrent's routers too, as production's qBittorrent was seen resolving them in
  gluetun's log (`router.utorrent.com`, `dht.transmissionbt.com`, `router.silotis.us`). Parity, not a measured cause:
  production's engine log doesn't say how many DHT nodes it had.
- **Magnets keep their own trackers:** yes. libtorrent keeps a magnet's `tr=` list, and the engine adds the curated
  list beside it by `trackers.py`'s rule (unchanged; `test_a_magnet_naming_trackers_…`, `…_only_curated_…`).
- **The next slow press explains itself:** at each magnet's metadata the engine logs one line by hash only:
  `metadata 7885a4b2 after 14.3 s: N peers, N seeds, N DHT nodes, N of M trackers answered`.
- **Not done:** a lookup probe inside production's namespace (the card allows only logs and `cat`/`ls` there), and
  persisting the DHT routing table across engine restarts. After the redeploy, the metadata line and "names not
  resolved" answer both: the lead can read `docker logs --tail 50 clearstream-engine`.

### 3. Logs without names (triage G, privacy)

- **Before:** every libtorrent alert line was `alert.message()`, which starts with the torrent's name. 19 lines in
  production's log named what the family was getting (the app's own logs use hashes only).
- **Now** (`opening_engine/logs.py` `describe`): an alert line is the hash prefix, the alert's type, its tracker URL,
  its error code's text and its fail count, never `message()`:
  `libtorrent bc0e4f6e: tracker_error_alert tracker=udp://open.demonii.com:1337/announce error="timed out" fails=1`.
  "resume data refused" logs the exception's type, not its text (which can hold a path).
- **Guard test** (`test_no_engine_log_line_names_the_torrent_with_every_alert_logged`, the real engine with
  `CLEARSTREAM_ENGINE_DEBUG` on, so every alert is logged): a named torrent's metadata, a tracker that never answers,
  the download and the hand-over; no engine log line holds the name. It fails with `message()` back.

### Tests and image (day 28)

- **Counts** (`pytest-ffmpeg51.sh --ci --libtorrent --image clearstream-nas:release-52f7ba5`, load 4.4-4.9): the
  engine's files, the contract, the router's tests, the kit's engine tests and `test_ci_testmap.py`: **208 passed, 14
  xfailed** (the named `FakeOpening` drifts), 0 failed. New: `tests/test_opening_engine_d28.py` (4), 2 in
  `test_opening_engine.py`, 1 new and 1 strengthened in `test_opening_engine_lt.py`. ruff 0.11.8 clean on every
  changed file.
- **The image:** `scripts/ci/build-engine-image.sh --check` on the desktop: `sha256:d6859d79…`, 150,103,131 bytes, two
  builds the same content (6,088 files, 0 differ).
- **The gate** (`promises.sh --calm 6 --keep-evidence`, the tip's app `clearstream-nas:release-41337a3`, this engine,
  2026-11-28 08:29-08:51 UTC, load 3.7-8.4; every run counted; `~/.local/state/clearstream/engine-r3-d28/gate/`):

| Runs | Flag | Results | Promise 2: press → first frame |
|---|---|---|---|
| on ×3 (`--deadline-engine`, 1,2,3) | on | 12 PASS, 6 SKIP | 6.32, 6.86, 6.24 s |
| on, `--slow-catalog 25` | on | 1 PASS (WARN: first key → frame 36.8 s, the injected delay), 2 SKIP | 6.23 s |
| off ×3 (1,2,3) | off | 18 PASS | 4.19, 4.00, 4.23 s (the late checks 11.2-11.8 s) |
| off, `--slow-catalog 25` | off | 3 PASS (WARN: first key → frame 34.7 s) | 4.09 s |

  42 results: 34 PASS, 0 FAIL, 0 BREAK, 0 inconclusive; the 8 SKIPs are the kit's own (promise 2's late checks need
  the fake qBittorrent, so they don't run with `--deadline-engine`). Promise 2 through the engine is still about 2 s
  behind the fake, as on day 27 round 2.
- **The kit's engine log after one press** (getplay, ready in 4.89 s): 26 lines, none with the title; the metadata
  line `metadata 0d7a4aed after 1.9 s: 1 peers, 1 seeds, 0 DHT nodes, 1 of 11 trackers answered`; "names not
  resolved" for the ten public names (the kit has no internet: expected there).

### Rebuild and redeploy the engine (the desk, a quiet window)

Only the engine container changes; the app, gluetun and qBittorrent are not recreated.
1. **Build** on the NAS from the merged commit (`clearstream-nas/`): `scripts/ci/build-engine-image.sh --check`. It
   tags `clearstream-engine:<the opening_engine tree's 12 hex>` and prints the image ID; the check must say "0
   differ". (A dirty tree tags `…-dirty`: build from a clean checkout.)
2. **Quiet check:** no family stream (the release team's quiet check), and the engine holds nothing in flight: its
   log's last "handed over" after its last add, or `ls /state/meta` (read-only) empty. A torrent it holds is safe
   anyway: SIGTERM writes resume data (`stop_grace_period: 30s`) and the restart resumes it (`adopt.decide`).
3. **Compose:** in `~/.config/clearstream/docker-compose.yml`, the `opening-engine:` service's line 203,
   `image: clearstream-engine:aae0dcf40b6f`, becomes the new tag, and its comment the new ID.
4. **Recreate the engine alone:** `docker compose up -d --no-deps opening-engine`. `--no-deps` matters: without it
   compose may recreate gluetun's dependants (day 28's 06:00 deploy recreated qBittorrent too). For the few seconds
   the engine is down, the router's health check fails and Play's adds go to qBittorrent by themselves.
5. **Verify** within a minute: `docker inspect -f '{{.State.Health.Status}}' clearstream-engine` is `healthy`;
   `docker logs --tail 20 clearstream-engine` shows "API on /run/engine/api.sock", "torrents on tun0:6882, 10 curated
   trackers" and "kill switch: resume"; any "names not resolved" line names a tracker host to note (not a failure).
   At the next press: one "metadata … after N s" line, and no torrent name anywhere in the log.
6. **Rollback:** the image line back to `clearstream-engine:aae0dcf40b6f`, the same `up -d --no-deps
   opening-engine`. Or the app's flag off (section 6's rollback step 1).

### Day 28 round 3: the merge desk's review

No blocker. Fixed by the desk:
- **MAJOR:** the "name-free" alert line still logged a tracker's whole URL, and a private tracker's announce path or
  query holds the member's passkey (an account secret). `logs.describe` now logs the tracker's scheme, host and port
  only (`test_a_tracker_line_never_holds_its_passkey`; the real-engine guard asserts no `/announce` in any line).
- **MINOR:** the name warmer asks for A and AAAA, as libtorrent does (it asked A only, so AAAA lookups stayed cold);
  the warm loop survives an exception; a hand-over thread that fails to start gives its claim back.

For the team (day 29, flag on):
- A member's removal is not cancelled in the claim's first stretch (between `release()` and the `Job`): make the job,
  or a cancel flag, at claim time, have `remove()` check the claim, and check `cancelled` again before `_save_meta`.
- `_readd_all` (a tunnel change) unpauses an entry whose hand-over waits on qBittorrent's recheck (two clients on one
  file): keep claimed entries paused.
- NITs: "names not resolved" every round while it fails (log only on change); the doc's test count.

## Day 28 round 4: the re-measure's gaps (engine team)

Riptide's real re-measure (`~/.local/state/clearstream/getplay-d28-riptide/REPORT.md`): 37 presses, 2.7 % not
playable, median 32.1 s (the evening before: 7.7 %, 52 s); the engine took every copy. Started from the tip 27bdff0
(local `origin`) with round 3 applied as the desk reviewed it (`agents/…/d28-engine-r3` 8aea668: not yet on the tip);
the two SECURITY.md sections that met in one place are both kept.

### 1. An MP4 whose index starts outside the tail guess (press 15, the one timeout)

- **Confirmed from the report's box walks and the code:** `partial.moov_range` walks the top-level boxes and returns
  None at the first header not on disk, so `Gate._send_focus` sent `index: []`, and the engine guessed the file's
  last 2 pieces. Press 15/38's `moov` started in the 4th piece from the end (2 MiB pieces); no deadline ever asked
  for that piece, and the app couldn't learn the range without it. 2 of the run's 4 end-`moov` MP4s were like that.
- **App** (`partial.moov_hint`, `partial.focus_ranges`; `Gate._send_focus` uses it): while the `moov`'s header is
  missing but the walk has passed `mdat`, the engine is told the tail from `mdat`'s end to the file's end (the
  `moov` is in there). Only for the deadlines: readiness still waits for the exact `moov`. No hint before the walk
  passes `mdat`, or for a tail longer than `MOOV_READ_MAX` (64 MiB).
- **Engine** (`plan.TAIL_GUESS_BYTES`, `plan.opening`): when the app sends `index: []` (it looked and couldn't place
  the index), the pieces covering the file's last 8 MiB, at least its last piece (was the last 2 pieces). 8 MiB covers
  both moovs seen (3 pieces of 2 MiB, 3 of 1 MiB). With 16 MiB pieces it is now 1 piece, not 2 (16 MiB less before
  the opening). The engine's *own* guess on metadata, before the app's first focus (`focus.guessed`), stays the last
  2 pieces (`TAIL_GUESS_PIECES`): with 8 MiB there too, the kit's fast-start film fetched 6 MB more and was ready
  1.1 s later (interleaved presses below), and the app's first focus comes within about a second anyway.
- **Measured** (the kit, `sandbox.sh up --deadline-engine`, the same app image, the round-3 engine against this one,
  4 presses each interleaved; load at start 5.6-7.7 (`arms`, above the card's 6: other teams' sandboxes) and 5.1-6.8
  (`arms2`); `~/.local/state/clearstream/engine-r4-d28/arms`, `arms2`):

  | Engine | press → ready (s) | got at ready (MB) |
  |---|---|---|
  | round 3 | 4.86, 6.03, 4.88, 4.91 / 4.92, 4.92, 4.91, 4.95 | 12.1-13.6 / 9.5-14.2 |
  | round 4, 8 MiB guess everywhere (`fa51a168…`) | 6.03, 6.02, 5.98, 7.13 | 17.9-18.7 |
  | round 4, the split (`87dfdf26…`; as shipped but for a guard the guess never reaches) | 4.88, 4.99, 4.95, 4.93 | 10.1-12.2 |
- **Tests:** `tests/test_d28_moov_focus.py` (4): the hint while the header is missing (press 38's piece map), no hint
  before `mdat` or for a fast-start file (guard), Play's wait sending the hint (fails before: `[]`), and the engine's
  guess covering the 4th piece from the end (fails with the 2-piece guess). On the real engine,
  `test_an_mp4_moov_starting_3_pieces_before_the_end_is_fetched_before_the_middle` (64 MiB, 256 KiB pieces; fails with
  the 2-piece guess). `test_a_play_adds_opening_and_index_come_before_the_middle` now uses a 24 MiB film (an 8 MiB
  one is all tail guess).

### 2. Bandwidth spread with large pieces (measured; not changed)

The lead's idea: while a file's index or opening isn't whole, every other piece at priority 0, restored after. Measured
first on the Jetson (`~/.local/state/clearstream/engine-r4-d28/spread_probe.py`, the real engine, a magnet, the app's
focus: an 8 MiB opening and the last 2 MiB as the index; capped container, load 0.1-7.9; every run kept in
`jetson-all.jsonl`):

| Swarm | Pieces | Variant | Runs | Ready (s), median | MiB fetched by ready | Peers at ready |
|---|---|---|---|---|---|---|
| 4 seeders at 1 MiB/s | 8 MiB | base / gate0 / gate1 / greedy | 3 each | 5.83 / 4.92 / 6.33 / 5.82 | 18-30 / 16 / 19-22 / 19-26 | 4 / **0** / 4 / 4 |
| same | 16 MiB | base / gate0 / gate1 / greedy | 3 each | 10.84 / 10.54 / 10.55 / 10.44 | 34-37 / 32-33 / 34-52 / 36-37 | 4 / **0** / 4 / 4 |
| 4 at 1 MiB/s + 8 at 24 KiB/s | 8 MiB | base / gate1 / greedy / gate0 | 3 each | 10.88 / 12.28 / 10.77 / 4.22 | 30-47 / 35-45 / 32-46 / 17-18 | 12 / 12 / 12 / **0** |
| same | 16 MiB | base / gate1 / greedy / gate0 | 3 each | 13.65 / 14.67 / 12.76 / 9.05 | 48-69 / 48-61 / 44-89 / 32-33 | 12 / 12 / 12 / **0** |
| same, fresh seeders each run | 8 MiB | base / gate0n / gate0 | 4 each | 13.9 / 6.53 / 4.49 | 31-49 / 25 / 17-18 | 12 / **12, 0, 0, 0** / **0** |

(gate0: every other piece at 0; gate1: at 1; gate0n: at 0 except the first missing piece after the opening at 1;
greedy: `CLEARSTREAM_ENGINE_GREEDY`'s settings.)

- **What it shows:** with even peers the round-2 "opening first" already holds the spread to about the swarm's speed.
  With uneven peers (production's case: 59-146 seeders, some slow) the spread is real: 30-69 MiB fetched for a
  16-32 MiB opening, and priority 0 roughly halves the time to ready. Priority 1 doesn't help, and neither do the
  greedy settings.
- **Why it isn't built:** priority 0 drops the seeds. With nothing else wanted, libtorrent takes the torrent for
  finished as the opening completes, tells its peers "upload only", and the seeds close the connection; libtorrent
  then won't dial them again for 60 s (`min_reconnect_time`). In the runs above the next 2 pieces after the opening
  never came within 60 s. gate0n's keep piece narrows that race but doesn't close it (3 of 4 runs still lost every
  peer), and a real-engine test on loopback reproduced it at once: after the gate lifted, the rest of the film never
  came. That is a stall right after the start, worse than the slower start it buys. **Next design (not tried):**
  lift the gate when every block of the opening has been *requested*, before any of it completes, so the copy is
  never "finished" and the seeds stay; the deadlines then still chase the slow blocks.
- **Kept from the attempt:** `plan.opening` / `plan.in_opening` (one helper for "inside the opening", used by
  `plan.plan`). A guard on `torrent_finished_alert` (count it only if the torrent is still finished) was taken out
  again: without the gate nothing in this round triggers it, and no test showed it.

### 3. A removal lost to a hand-over in flight (the desk's round-3 review)

- **Checked against the code:** the old `remove()` cancelled a hand-over only once it had its `Job`. A removal before
  `metainfo()` was in fact never handed over (the removal deleted the `.torrent`, so `metainfo()` failed); the lost
  removal is the stretch after `metainfo()` until the `Job` was set, where qBittorrent then took the copy the member
  had removed.
- **Fix** (`handover.Claim.cancel`, `Claim.attach`, `Engine._hand_over_once`): the claim carries the cancel from the
  moment it is taken; `remove()` always cancels through it; the thread attaches its Job atomically (a cancelled claim
  marks the Job cancelled and stops the hand-over), checks again after `release()` and after writing its meta (and
  forgets what it wrote when the removal came first). A removal after the add still takes qBittorrent's copy out,
  with the files only when the member asked.
- **Tests:** `test_a_removal_before_the_hand_overs_job_exists_still_cancels_it` (the claim, no libtorrent) and
  `test_a_removal_while_the_hand_over_releases_is_never_handed_to_qbittorrent` (the real engine, the thread held as
  its Job is made: with the old `remove()` qBittorrent got the add).

### 4. A tunnel change unpausing a torrent mid hand-over (the desk's round-3 review)

- `_readd_all` (after a tunnel change) re-added every torrent from its resume data, unpaused, including one its
  hand-over had paused while qBittorrent takes or rechecks the same files: two clients on one file.
- **Fix:** a torrent whose hand-over claim is held is left as it is, paused, on its own handle (logged
  "tunnel change: HASH kept paused"); the others are re-added as before.
- **Test:** `test_a_tunnel_change_keeps_a_torrent_mid_hand_over_paused` (the real engine; fails with the old
  `_readd_all`: re-added, unpaused).
- **Day 28 (the race's safety round, GET-AND-PLAY.md "Day 28: the race's safety round"):** every other torrent came
  back running too, so a tunnel change restarted one stopped on purpose (the race's paused reserve, a member's stop).
  `_readd_all` now keeps each torrent's own paused flag. Test (real engine, fails before):
  `tests/test_d28_race_safety.py::test_a_tunnel_change_keeps_a_paused_engine_copy_paused`.

### 5. Two of this team's tests that failed in PR #202's CI run (CI 3584, task 3534)

- **FLAKY:** `test_a_restart_resumes_from_resume_data_and_downloads_nothing_twice`: "not within 20 s: the resumed
  pieces" on the loaded arm64 runner (4 workers), passed alone. Its captured log shows no error, only the restarted
  engine not yet reporting the resumed pieces. Now: 60 s for them, a 3 MiB payload (was 6), and a separate check
  that tells a slow machine from a slow resume: it fails if the torrent ever enters `checking_files` (a full re-hash
  instead of trusting the resume data), and the timeout's message lists the states seen. On the Jetson in CI's image,
  two jobs at once with 4 workers each: the whole real-engine file 6 of 6 runs green.
- **FAILED:** `test_the_availability_poll_judges_the_opening_by_the_steady_speed` (day 27): its hand-made gate lacked
  `_probe_failed`, which PR #202 gives the real `Gate`. It now drives the real `Gate` (`partial.gate_for` on a
  stand-in state), as card rule 7 asks of fakes.
- **Found on the Jetson, same class:** `test_engine_router.py::test_a_restart_after_the_engine_lost_a_play_add_still_re_adds_it_to_qbittorrent`
  failed once in two CI-image jobs ("assert not [… engine-pending/….json]"). `_rescue_add` drops the kept press just
  after qBittorrent's add returns, and the test read the folder the moment it saw the add. It now waits on the drop
  (`wait_until`, which still fails if the press is never settled). With the drop slowed by 0.3 s (a throwaway probe),
  the old line fails and the new one passes. The app's code is unchanged.

### Also kept

The desk's round-3 fix stands: a tracker line carries the tracker's scheme, host and port only, never its path or
query (a private tracker's passkey); `test_a_tracker_line_never_holds_its_passkey` and the real-engine guard.

### The gate (round 4, the merge result: tip 27bdff0 + round 3 + round 4)

`promises.sh --calm 6 --keep-evidence`, the app `clearstream-nas:engine-r4-d28`, every run counted
(`~/.local/state/clearstream/engine-r4-d28/gate`, `gate-final`, `control`):
- **First attempt, 10:10Z:** 8 of 8 runs void (rc 5: the host's 2 sandbox slots were taken by other teams; kept in
  `gate/void-10-10Z`). Re-run with a wait for a free slot.
- **Both ways, the engine `fa51a168…` (8 MiB guess everywhere), 10:17-10:48Z, load 4.4-7.0:** flag ON (`--only 1,2,3
  --deadline-engine` ×3 and `--only 2 --slow-catalog 25 --deadline-engine`) and OFF (the same without the flag): 32
  PASS, 2 FAIL with their BREAK lines, 8 SKIP (the late checks need the fake qBittorrent), 2 WARN (the slow
  catalog's first key → first frame, 39.3 and 34.7 s: the 25 s catalog itself). The 2 FAILs are both promise 1
  WebKit, the named kit hold "the browser's page stopped answering" (+3.1 s and +3.2 s after the press, busiest
  WPEWebProcess 314 % and 247 % CPU, 0 bytes unread), at on-1 and at off-2, which ran **without** the engine.
  Promise 2's press → first frame: ON 7.86, 8.77, 7.82, 8.67 s; OFF 4.15, 4.16, 4.12, 4.04 s (OFF plays from the
  kit's fake qBittorrent, not a swarm: not comparable with ON).
- **The interleaved control for those holds (10:48-10:57Z, load 4.8-8.7):** promise 1 alone, base (tip 27bdff0's app,
  round 3's engine) and this change, alternated ×3: 6 of 6 PASS, no hold. The hold is the kit's, not the change's.
- **Flag ON again with the shipped engine `87dfdf26…` (the guess split), 11:06-11:16Z, load 4.3-6.6:** 13 PASS
  (one with the slow catalog's WARN, 36.0 s), 8 SKIP, 0 FAIL, 0 BREAK. Promise 2's press → first frame 6.25, 6.88,
  4.11 s and 5.52 s on the slow catalog (with `fa51a168…`: 7.82-8.77 s). The app image is the same, so the OFF runs
  above stand for it.
- **And with the final engine `77502bc8…`** (`87dfdf26…` without the untested `torrent_finished` guard, section 2),
  11:23-11:35Z, load 2.9-6.1: the engine's tests in the card's image 114 passed, 14 xfailed; flag ON ×3 and the slow
  catalog: 13 PASS (one with the slow catalog's WARN, 36.6 s), 8 SKIP, 0 FAIL, 0 BREAK. Promise 2: 7.92, 4.02, 5.41
  s, and 6.00 s on the slow catalog (`gate-final2`).

### Tests and images (round 4)

- **Counts** (the final tree, 11:16-11:21Z, `pytest-ffmpeg51.sh --ci --libtorrent --calm 6 --image
  clearstream-nas:release-52f7ba5`, load 5.2-7.5): the engine's 4 files (`test_opening_engine.py`, `_lt`, `_d28`,
  `_adopt`), the contract, `test_sandbox_d27_engine.py`, `test_ci_testmap.py`, and the 8 files that read `partial`'s
  index and focus code (`test_d26_play_wait`, `test_d27_getplay_speed`, `test_engine_router`, `test_d28_moov_focus`,
  `test_partial_steady_speed`, `test_playnow_pack_opening`, `test_playnow_stream_threshold`, `test_security_d3`):
  **262 passed, 14 xfailed** (the named `FakeOpening` drifts), 0 failed. The same set on the Jetson in arm64 CI's
  image, two jobs at once with 4 workers each: before the router test's fix 1 of 2 jobs failed (section 5); after it,
  2 of 2 exit 0. ruff 0.11.8: the changed files are clean except `engine.py:115`'s unused `noqa` (the round-3 review's
  line, unchanged here).
- **Fail-before** (each change reverted alone, in CI's image): the app's hint (Play's wait sends `[]`), the engine's
  guess (the pure test and the real-engine moov test, re-run on the final split), the removal (qBittorrent got the
  add) and the tunnel change (re-added, unpaused): 5 of 5 fail. The router test's fix: the old line fails with the
  drop slowed by 0.3 s.
- **Images:** the engine of this tree, `sha256:77502bc8bfd1097b27d6863487e4d9d563b1f66f3aeebafb29259c285e4dfc5f`
  (150,107,853 bytes; `--check`: 6,088 files, 0 differ; tagged `clearstream-engine:aae0dcf40b6f-dirty` because this
  tree was uncommitted: the desk's build of the merged commit gets that commit's own 12-hex tag and ID). Before it,
  `sha256:87dfdf26…` (the same plus the `torrent_finished` guard; the arms2 presses) and `sha256:fa51a168…` (the
  8 MiB guess everywhere; gated, then replaced, see section 1). The app for the gate,
  `clearstream-nas:engine-r4-d28` (this tree: tip 27bdff0 + round 3 + round 4).

### Rebuild and redeploy (the desk, a quiet window)

This round changes **both** the engine and the app (`app/partial.py`). Deploy the engine first: the app's hint is
harmless to the old engine (it is an ordinary `index` range), and the engine's new guess needs no app change.
1. **Engine:** from a clean checkout of the merged commit (`clearstream-nas/`), `scripts/ci/build-engine-image.sh
   --check` on the NAS: "0 differ", and a tag `clearstream-engine:<12 hex>` with no `-dirty`. Note the tag running
   now (`docker inspect -f '{{.Config.Image}}' clearstream-engine`): it is the rollback. Quiet check as in "Day 28"
   above (step 2). Set the `opening-engine:` service's `image:` line in `~/.config/clearstream/docker-compose.yml` to
   the new tag (its comment to the printed ID), then `docker compose up -d --no-deps opening-engine`. Verify as in
   step 5: `healthy`, "API on /run/engine/api.sock", "torrents on tun0:6882, 10 curated trackers", "kill switch:
   resume". Rollback: the image line back to the noted tag, then the same command.
2. **App:** the release team's ordinary app deploy of the merged commit (`deployment/app-update.sh`, its quiet check,
   `--no-deps`); nothing in compose changes for it.
3. **First check after both:** the next MP4 press whose `moov` is at the end: its stage line's `index_s` comes with
   the opening, not after the whole download.

### Day 28 round 4: the merge desk's review

- **MAJOR, reverted by the desk (Riptide is on in production):** the engine's 8 MiB tail guess for every
  `index: []` also covered "no index needed" (.ts, an MKV with nothing at its end) and every MP4 or MKV until its head
  landed, so the opening waited behind up to 6 MiB more tail (several seconds in a 1 MiB/s swarm; the kit's
  sub-second heads hide it). The engine's guess stays the last 2 pieces; press 15's moov is the app's to place
  (`partial.moov_hint`, from mdat's end, once the head is in). The real-engine test now sends that range.
  A follow-up could tell "known: no index" apart from "unknown" in the focus body.
- **For the team (round 5, flag on):** a torrent kept paused through a tunnel change is never re-added if its
  hand-over then doesn't complete (it runs on its old handle: the 1-2 min without connections `_readd_all` exists for);
  a tick looping over a stale copy of the entries can take a claim after `remove()`'s cancel (only the invalid handle
  stops it: check `self.entries.get(key) is entry` after `attach`); a delete without files racing qBittorrent's add is
  still lost (round 2's case: "honoured" in the write-up is too strong). NITs: a removed torrent logs "hand-over failed;
  retrying"; the thread's `_forget` could remove a same-hash re-add's state; the 64 MiB cap on the hint.

## Warms (day 28, v1-additive: the greedy layer's openings before the press)

The Riptide routing team (TORRENT-ENGINES.md "Day 28: the race and the warms through the engine"), proposed in
`~/.local/state/clearstream/team/engine-phase.md` (09:15 UTC) and built in `opening_engine/lease.py` with small hooks in
`engine.py` and `api.py`. The API stays v1: health announces `"warm": 1`, and an engine without it (absent) gets no
warm; the app then keeps warms on qBittorrent.

| Call | What it does |
|---|---|
| `torrents/add` + `clearstream_warm=<lease s>` (≤ 600) and `clearstream_warm_bytes=<n>` (≤ 512 MiB), optionally `clearstream_warm_file=pick` (round 4) | a warm: sequential and the guessed window, as a Play add, but only the largest file's first n bytes and its last 2 pieces wanted (every other piece at priority 0). A magnet waits in libtorrent's upload mode until its metadata, so it asks for no piece before it is shaped. 400 when the engine holds the torrent, or when the add is over a warm |
| `POST clearstream/warm` `hashes=a\|b&lease=<s>` | renews each that is still a warm; answers `{"held": [...]}` (day 37 round 3 added a `"names"` field; round 4 removed it, unreleased: the app no longer counts warms at rest, GET-AND-PLAY.md "Day 37", round 4) |
| `POST clearstream/adopt` `hash=&savepath=` | the warm becomes an ordinary Play copy: storage moved to `savepath` (`move_storage` with `fail_if_exist`), every piece wanted again, listed, kept and handed over like any Play copy. Answers `{"ok": true, "moved": bool}` once the move is done or after 1 s (round 2). 404 if it isn't a warm (any more: its lease ended under the same lock); **409 `conflict`** if any of its files already exists in `savepath`, and then nothing changed (round 2) |

- **In no list:** `torrents/info` skips a warm with or without `hashes`, and health's `torrents` doesn't count it. Its
  own hash's reads (files, properties, pieceStates) answer: the app's greedy layer asks by its own hashes only.
- **Never stuck:** past its lease it is removed with its files (`_expire_warms`, every tick, tunnel up or down); any
  delete takes its files (they are nobody's); its opening in is no completion (`completion_on` stays 0, so no
  hand-over); a restart removes it with its files (`_drop_warm`: its meta says `"warm"`), and `adopt.retire` drops it.
- **No data handed across members:** an ordinary add of a warm's hash is refused (the router sends that press to
  qBittorrent, and its drop of the engine's copy takes the warm's files); the app removes another member's warm before
  any add of its copy (app/greedy.py `claim`).
- **Round 2 (the desk's review, GET-AND-PLAY.md "Round 2"):** the lease's expiry re-checks and removes under the entry's
  lock, the one the adopt holds, so an adopt at the lease's last moment keeps its copy; the adopt refuses to replace
  files already in the save path; a warm is saved only under `<downloads>/.cs-warm/` and at most `lease.WARMS_MAX`
  (32) at once (400 otherwise). The app never deletes a copy whose adopt it sent and got no answer to.
- **Found on real libtorrent:** a piece deadline raises that piece to the top priority, so the guessed window (8 MiB,
  then the 60 s read-ahead) un-did the shaping and the whole 1.5 MiB test film came in. A warm's deadlines are kept to
  its wanted pieces (`lease.Warm.only`); the contract test then saw exactly pieces {0, 1, 30, 31}.
- **Round 4: a warm whose file the app names (a season pack's episode, GET-AND-PLAY.md "Round 4").** Health also
  announces `"warm_file": "pick"` (`lease.WARM_FILE`); an add with `clearstream_warm_file=pick` is a warm that
  fetches nothing (upload mode, `.torrent` or magnet alike) until the app's first `clearstream/focus` names its file:
  that file's opening and tail are then wanted, every other piece at 0 (`engine.focus`, `_shape` with
  `Warm.file`). Any other value is a 400 (`lease.ask`). Its adopt keeps only that file wanted (priority 4, every other
  file 0): the selection the press's own Get & play of one episode makes, so it never fetches another episode. An
  engine without `warm_file` ignores the field, so the app never sends a pack warm there.
- **Round 4, found on real libtorrent: an adopted warm whose opening was all in got no more data.** Its opening in,
  libtorrent calls it finished and disconnects its seeds ("torrent finished"); wanting pieces again after the adopt,
  it never dials a known seed again, not with `force_reannounce`, not with `connect_peer` (probed on a one-seed
  swarm). The engine then takes it out and adds it again from its own fresh resume data, after the move (as
  `_readd_all` does after a tunnel change), which dials at once. **Round 5 (the desk's M1, M2):** the adopt answers at
  once and marks the entry (`Entry.fresh`, the new path); the tick thread does the re-add (`engine._fresh`) at the
  first resume alert naming that path. The move's `storage_moved_alert` asks for it; an earlier save's answer, from
  the warm folder, is passed over; after `FRESH_WAIT` (30 s from the adopt) it gives up, whatever a later save names
  (round 6: before, a late save at the new path still swapped). Under the engine's and the entry's locks it
  re-adds only the engine's own entry, outside a hand-over, with a valid handle, never during `shutdown`, and a copy
  paused meanwhile stays paused (round 6). Resume data libtorrent refuses keeps the old handle. An add that fails
  after the old handle is out is added again under the same locks from its metadata, its data on disk checked and its
  file priorities kept (round 6: before, the entry went and a restore ran after the locks, so a delete landing
  between them was undone). If that fails too, it is out of the engine, its files and state kept, never a dead
  handle. An API call that met the old handle mid-swap runs again on the new one (round 6, `api.py` `_route`;
  round 7: only on libtorrent's "invalid torrent handle"). Resume files are written to a temporary file of their own and renamed (`_write_whole`); `_forget`
  removes a crash's leftover. In production a real swarm has more peers and the DHT, and a complete warm was seen
  handed over (17:26 UTC, by hash); the fix matters most in thin swarms.
- **Round 5, found on real libtorrent 2.0.11: a torrent added again from resume data had no file list.** The engine
  saves resume data without `save_info_dict`, so it has no info dictionary. After `_readd_all` (every tunnel change)
  each copy answered `files` with [] until peers sent the metadata again (probe: 2 files before, 0 after), and a
  restart's resume did the same. `_with_info` now gives the re-add the old handle's metadata (a restart: the state
  folder's .torrent). This predates the warms: it touched every Play copy at every tunnel change.
- **Round 6 (the desk's MINOR): a restart never fails on a .torrent libtorrent refuses.** `adopt.read_local` keeps a
  .torrent that bencodes and has an info dict, but libtorrent can still refuse it (bad piece hashes). Round 5 parsed
  it for a resume's metadata, and with refused resume data parsed it again outside any try: the engine's start
  raised, a crash loop that served no copy. Now `_checked_info` returns libtorrent's `torrent_info` only when
  libtorrent takes it and its info hash is this torrent's (a .torrent of another hash is never put on this one's
  resume); else the resume goes on without it (metadata from peers, as before round 5), or, with no usable resume
  data either, the torrent waits in `parked`, its state and files kept, said once, tried again every minute. Each
  torrent's restore is guarded (`_adopt_safely`), so one torrent's state never stops the others.
- **Round 5 (the desk's NIT), round 6 (its MINOR): the hand-over's file ids.** libtorrent counts pad files and
  qBittorrent (4.4 on; production's 5.1, itself on libtorrent) lists none, so the unwanted files of a cut-down pack
  are sent to `filePrio` as qBittorrent's ids (`handover.qbit_ids`). Before, a pack with pad files had the wrong
  episodes turned off, or an id past qBittorrent's count, which its `filePrio` refuses (409), so the hand-over failed
  and was tried again every minute. Round 5 knew only BEP 47's `attr` "p". libtorrent 2.0.11 also makes BitComet's
  `_____padding_file_` names pads, and adds its own pad after each file of a v2-only torrent that doesn't end on a
  piece boundary (probed, round 6). So the engine's jobs now carry libtorrent's own flags (`Job.pads`, `_pads`), and
  the retire command, which runs without libtorrent, reads the same rules from the .torrent
  (`handover.bencoded_pads`, tested equal to libtorrent's flags for five kinds of torrent).
- Tests: tests/test_engine_contract.py (6 checks: health, no list and the opening only, the lease, adoption, no add
  over a warm, round 5: a pick warm wants nothing until its file is named, then that file's opening only; real
  engine and double, FakeOpening's drifts as xfails), tests/test_opening_engine_warm.py (real libtorrent: no
  completion, a restart removes it with its files; `lease.py`'s pure parts; round 4: a pick warm fetches nothing until
  its file is named, then only that file's opening, and its adopted copy downloads only that file, whole; round 5:
  the adopt answers before the fresh handle, which the tick makes, and the copy downloads whole; no fresh handle for
  a removed copy, one in a hand-over or a dead handle; its errors leave no dead handle; an earlier save's path makes
  none; a re-add keeps its file list; resume files written whole), tests/test_opening_engine.py (round 5: pad files
  and qBittorrent's ids).

## Running it

**The service** (`opening_engine/`: `plan.py`, `vpn.py`, `handover.py`, `adopt.py`, `trackers.py` and
`trackers.txt`, `warm.py`, `dhtstate.py`, `lease.py`, `api.py`, `engine.py`, `__main__.py`, `Dockerfile`,
`requirements.txt`):
- Build it from `clearstream-nas/`: `scripts/ci/build-engine-image.sh [--check]` (tag `clearstream-engine:<the
  opening_engine tree's hash>`; prints the image ID). 150 MB on amd64, 175 MB on arm64.
- Its settings are listed in `opening_engine/__main__.py`'s docstring. Production's are in the compose change above.
- **Tests:**
  - `tests/test_opening_engine.py`, 25 tests, no libtorrent needed: the deadline plan, the kill switch, the hand-over
    choice, and the API's shapes and refusals over TCP and the Unix socket.
  - `tests/test_opening_engine_adopt.py`, 16, no libtorrent: trackers, the restart's decisions, retiring.
  - `tests/test_opening_engine_dht_state.py` (12, day 30): the DHT's known nodes across a restart and a tunnel
    change, on a loopback DHT; 3 need libtorrent.
  - `tests/test_opening_engine_lt.py` (11) and `tests/test_engine_contract.py` (14 checks × 3 backends): the real
    engine; they skip without libtorrent, so run them with `--libtorrent`:
    `scripts/sandbox/pytest-ffmpeg51.sh --ci --libtorrent --image clearstream-nas:release-66d16c9
    tests/test_opening_engine_lt.py tests/test_engine_contract.py` (about 1 min).
- **In the sandbox:** `sandbox.sh up NAME --deadline-engine`, `sandbox.sh swarm NAME seed TITLE`, and
  `promises.sh --deadline-engine` ([SANDBOX.md "Day 27: the opening engine in the kit"](SANDBOX.md)).

**The prototype and its measurements** (`prototypes/opening-engine/`; Jetson only, private swarm):
- **Setup:** `run.sh setup` builds the image from a pinned `python:3.12-slim-bookworm` digest and libtorrent 2.0.11
  by hash. It makes the content, and starts the tracker and qBittorrent 5.1.0-1.
- **Runs:**
  - `run.sh one CLIENT SCENARIO N` runs one press;
  - `run.sh matrix 3` runs the main table;
  - `PLAY=60 run.sh greedy 2` runs the greedy layer;
  - `skeleton.sh SRC` checks the real service (the kill switch and its hand-over);
  - `analyse.py results.jsonl -v` summarises.
- **Afterwards:** `run.sh cleanup` removes every container, both networks, both images and the data.
- **Raw results:** `~/.local/state/clearstream/opening-engine-d27/` (`matrix-results.jsonl`,
  `greedy-results.jsonl`, the skeleton logs).

## Risks

Ranked, each with its mitigation.

1. **The private swarm is not the internet.** Real swarms have hundreds of peers, choking, uTP, the VPN's latency and
   your-provider's exit.
   - What libtorrent's time-critical mode costs there is unmeasured: duplicate block requests cost bandwidth, and
     snubbed peers behave differently.
   - Mitigation: phase 4's real-download test is the gate, and the flag switches it off.
2. **libtorrent 2.0 is not what qBittorrent runs.** qBittorrent 5.1.0-1's image runs libtorrent 1.2.20 (its
   `app/buildInfo`).
   - libtorrent 2.0 stores data in memory-mapped files. qBittorrent users reported high resident memory with it, and
     slower writes to spinning disks.
   - Mitigation: the 1 GB cap (the cgroup reclaims mapped file pages), and phase 3 watches `docker stats` and the film
     drive's latency.
3. **Bandwidth is shared, with no arbiter.** The engine and qBittorrent's own active downloads (ready-ahead, Follow,
   Download) share one tunnel of about 5 MB/s. Deadlines order the engine's pieces, not qBittorrent's.
   - Mitigation, if phase 4 shows it: the router pauses qBittorrent's automatic downloads while a Get & play waits.
     Ready-ahead already yields to Play. Changing qBittorrent's alternative speed limit would be a settings change,
     which is the owner's call.
4. **Joins get no deadlines.** Play on a copy already in qBittorrent (fetched ahead, or someone else's download)
   stays in qBittorrent, with today's behaviour (`Pieces._unstick`, the priority-7 raise). Moving a live torrent
   between clients mid-download is out of scope: it would mean a stop, a hand-over and the opening being re-verified.
5. **A torrent qBittorrent can't take.** The engine (libtorrent 2.0) can download a v2-only torrent, which
   qBittorrent's libtorrent 1.2 can't load, so its hand-over would retry for ever. Mitigation: the engine refuses
   v2-only adds with 400 (`Engine.add`, built). The adapter treats a refusal as the answer and doesn't fall back.
   qBittorrent couldn't load the torrent either, so the press fails as it does today.
6. **The kill-switch test is simulated.** On the Jetson the "tunnel" was a docker network detached and attached
   again, not gluetun's WireGuard `tun0`. The re-bind after a real tunnel restart is untested. Mitigation: phase 3
   checks `/api/v2/clearstream/health` `tunnel_changes` against gluetun's next restart.
7. **Supply chain.** The PyPI wheel links its own OpenSSL and Boost. Mitigation: hash-pinned, and re-pinned with
   libtorrent's releases. Debian's `python3-libtorrent` is the patched fallback.
8. **Privacy (rule 9 / rule 13).** The engine is shared state like qBittorrent. It holds no account names, and its
   rows reach members only through `member_view`, which must drop `engine`, `deadlines` and `overdue`. The adapter's
   member A/B test is required (phase 1).

## Plan

| Phase | What | Who | Gate | Effort |
|---|---|---|---|---|
| 0 (this doc) | Design, prototype and measurements, plus the service skeleton (`opening_engine/`, 25 tests) | opening-engine team | none | done |
| 1. Adapter | `TorrentEngine` router, flag off by default; `focus` from watch's poll and from `partial.Gate`; `_unstick` skipped for engine rows; stage fields `engine` and `overdue_max`; `member_view` drops the engine fields; member A/B test | adapter team (running) | `promises.sh --calm 6`, `--only 2 --slow-catalog 25`, on the merge result with the flag off: no change | 1–1.5 days |
| 2. Engine behind the flag | The skeleton finished: adopt (`opening_engine/adopt.py`, in the image rather than `deployment/`: it shares the state format and runs where qBittorrent is reachable), the image (built by script: CI's jobs have no Docker), the real engine and the contract in CI, the curated trackers, the engine in the sandbox kit | phase-2 team (day 27: built, "Phase 2") | unit and real-engine tests in CI; promises 1-3 with the flag on in the sandbox | 1.5–2 days |
| 3. Deploy | The owner approves the compose change above (flag `true`), then the host steps. The engine first, 30 minutes healthy, then the app with the flag on, in a quiet window ("What must be true before the flip"). Watch health, `docker stats`, the first hand-overs and `tunnel_changes` | lead / desk | the owner's yes; a green flag-on gate on the merge result; the service healthy for 24 h with the flag on | 0.5 day |
| 4. Real-download test | The day-27 method (owner-approved real downloads, the same 4 film groups and pack episodes) with the flag on, against REPORT.md's median of 53 s and 13 % timeouts | measurement team | ≤ 2 % failures, median < 15 s (the owner's targets) | 0.5 day |

**Effort in all:** about 4–5 team-days, with phases 1 and 2 in parallel. Calendar: about 2–3 days to phase 3, plus
the owner's review of the compose change.

### Greedy round 4: the merge desk's review (PR #211, 2026-11-28): sent back

The engine changes run on the family's live copies as soon as this deploys (greedy is on). Two MAJORs in
`_fresh_handle` need fixing before it lands:

- **M1: the adopt waits on resume data, inline.** On most good adoptions the warm is finished (its 64 MiB opening is
  in), so `_fresh_handle` runs.
  - Alerts are popped once per tick (`TICK` 0.5 s). The adopt's own `save_resume_data` usually answers with the old
    `.cs-warm` path, so the loop asks again: 0.5-1 s. At 1 s it gives up with the old handle, so the seed fix often
    doesn't apply.
  - With the move wait (up to 1 s) before it, the call can use the app's whole 2.0 s (`HEALTH_WAIT`). The app then
    reads the adopt as unanswered, the press goes to qBittorrent, and the warm's head start is lost.
  - Fix: answer the adopt at once and mark the entry. Swap the handle on the tick thread, in `_alert`, on the
    `save_resume_data_alert` whose save path is the new one. That adds no wait and serialises with `_readd_all` and
    hand-over starts.
- **M2: the swap never re-checks that the copy is still the engine's.** It holds only `entry.lock`, but `remove()`
  and `_readd_all` call `remove_torrent` without it.
  - Scenario: after M1's timeout, the router drops the "uncertain" engine copy without its files and qBittorrent
    starts on the same save path. `_fresh_handle` then wakes and re-adds the torrent. The result is a ghost handle in
    no entry: unlisted, never removed, writing the files qBittorrent writes. Or it re-creates files that were
    removed.
  - Fix: under `self.lock` and `entry.lock`, skip unless `self.entries.get(key) is entry`, `not entry.claim.busy`,
    and the handle is valid. Keep the old handle on any `read_resume_data` or `add_torrent` error. Today an error
    after the remove leaves a dead handle, and the call answers 500.

**MINORs:**
- **A pick warm reads weak when it waited by design.** Its age counts from `started`, but it fetches nothing until
  `tend` names its file. So a press 1 s after the file is named reads `held` and starts a second copy. Count from
  when the warm was shaped.
- **`_pick_file`'s "no file" drop can delete a copy the press just adopted, with its files.** The fix: inside the
  lock, return if `self._warms.get(warm.account) is not warm`.
- **The `.part` resume file has a fixed name.** `shutdown()`'s alert pump on the main thread can race the tick
  thread, and a `replace()` FileNotFoundError then aborts the pump. A failed write's `.part` is never removed. Use a
  unique temporary name, and unlink stale `.part` files in `_forget`.
- **`_resume_saved` keeps the bytes of every waiter** (`release`, `_readd_all`, `shutdown`), but only `_fresh_handle`
  pops them. This leaks with greedy off too.
- **The engine double isn't faithful** (rule 7). `wanted()` always takes the largest file, so a pick warm fetches
  before it is named, then the wrong file. No contract test covers `warm_file`, and no test covers `_fresh_handle`'s
  guard, failure or path-check branches.

**NITs:**
- `_resume_waiters[key]` is shared with `_readd_all`, so a tunnel change during an adopt stalls the tick for 5 s.
- Pick warms make many files unwanted, so check that the hand-over's libtorrent file indices (pad files included)
  match qBittorrent's `filePrio` ids.

**Checked and fine:**
- `_fresh_handle` runs only from `adopt_warm`, for a finished warm whose move completed. The save-path check is
  right.
- A member who already has the pack is never warmed. A later press of another episode turns that member's own file
  on.
- Pick files stay under `.cs-warm` until the adopt moves them with `fail_if_exist`.
- The weak answer is per account and lasts 30 s.

**Not run:** the libtorrent tests (7) skip in the app image. They need CI's wheel run.

### Greedy round 5: the team's answer to the review (on #211's head f0baed9)

Each finding was checked against the code first; both MAJORs held as written.

| Finding | Change | Test (fails on f0baed9 → passes) |
|---|---|---|
| M1: the adopt waits inline for resume data | `adopt_warm` marks a finished warm (`Entry.fresh`, `fresh_until`) and answers after the move wait only. The tick thread re-adds it in `_alert` at the first `save_resume_data_alert` naming the new path (`_fresh`); `storage_moved_alert` asks for that save, and an already-done move asks at once. `_fresh_handle` and its waiters are gone. | `test_an_adopt_answers_at_once_and_the_tick_gives_the_finished_copy_a_fresh_handle` (before: "answered in 1.00 s", the swap done inline) |
| M2: no ownership re-check at the swap | Under `self.lock` and `entry.lock`: only `self.entries.get(key) is entry`, `not entry.claim.busy`, no warm, a valid handle, not during `shutdown`. A refused resume buffer keeps the old handle. A failed add after the removal restores from the state folder. | `test_a_fresh_handle_is_never_made_for_a_copy_that_is_no_longer_the_engine_s_own` (removed / handing over / invalid handle), `test_a_fresh_handle_s_errors_never_leave_a_dead_handle`, `test_an_earlier_save_naming_the_warm_folder_makes_no_fresh_handle` (no `_fresh` before: they fail as missing) |
| A pick warm reads weak when it waited by design | `Warm.named` is set when `_pick_file` names the file, and the weak dwell counts from it (the line adds `dwell_s`) | `test_a_pick_warm_s_dwell_counts_from_when_its_file_was_named` (before: held) |
| `_pick_file`'s drop can delete an adopted copy | Inside the lock it drops only `self._warms.get(account) is warm`, and it sends no focus for a warm no longer tracked | `test_a_pack_warm_s_late_look_never_drops_or_focuses_the_press_s_adopted_copy` (before: a `delete`); guard `test_guard_a_tracked_pack_warm_without_its_episode_still_goes` |
| `.part` has a fixed name | `_write_whole`: `mkstemp` beside the file, renamed; a failed write unlinks it; `_forget` removes `<key>.*.part` | `test_a_resume_file_is_written_whole_under_a_name_of_its_own` |
| `_resume_saved` leaks | Removed with `_fresh_handle` (the swap uses the alert's own bytes) | — |
| The double isn't faithful; no `warm_file` contract | `OpeningDouble.wanted`: nothing for a pick warm before its file is named, then that file | contract `test_a_pick_warm_wants_nothing_until_the_app_names_its_file_then_only_that_file` (engine and double; FakeOpening xfails) |
| NIT: `_resume_waiters` shared with `_readd_all` | The adopt no longer uses a waiter | — |
| NIT: pad files and `filePrio` ids | `handover.qbit_ids`, used by `hand_over` (the live and the restart path) | `test_a_pack_with_pad_files_hands_qbittorrent_its_own_file_ids` |
| Found here: a re-add from resume data has no file list | `_with_info` in `_readd_all` and `_fresh`; a restart's resume takes the .torrent's info | `test_a_torrent_added_again_from_its_resume_data_keeps_its_file_list` (before: 0 files after `_readd_all`) |

**The real-libtorrent tests ran** (`pytest-ffmpeg51.sh --ci --libtorrent`, CI's wheel, libtorrent 2.0.11; 0 skipped).
In `test_opening_engine_warm.py` and `test_engine_contract.py`: 71 passed, 20 xfailed (FakeOpening's drifts), 0
skipped. The libtorrent ones are 15 in the warm file (13 tests, the M2 test with 3 cases), plus the "engine" case
of each of the 24 contract checks.

### Greedy round 6: the team's answer to the desk's round-5 review (on #211's head 2cdd429, the tip 80c0002 merged)

The desk found no blocker and no MAJOR, and three MINORs that reach production. Each was checked against the code
first and held. The desk's full notes were not in any ref this team could read (#211's head was still 2cdd429), so
this answers the lead's summary of them. All tests are in `tests/test_opening_engine_r6.py` (real libtorrent) unless
named; "before" is the merged base (2cdd429 + d4851ef; the tip's later commits, 80c0002, touch no engine file).

| Finding | Change | Test (before → after) |
|---|---|---|
| 1. The swap lands under the press's first focus and reads: 500 | The API runs a call again (at most `SWAP_TRIES` 3 in all) when it met an invalid handle or a swap counted meanwhile (`Engine.swaps`, under `self.lock` before the old handle goes), after the swap's lock is free. `_readd_all` now swaps under `self.lock` too. (Round 7: only on the invalid handle; the counter is gone.) | `test_the_press_s_calls_never_answer_500_while_its_copy_s_handle_is_swapped`: two readers (files, properties, piece map, focus) across back-to-back re-adds. Before: 96 of 13,168 calls answered 5xx in 164 swaps. After: none. |
| 2. Pads: BitComet names and libtorrent's own v2 pads missed | `Job.pads` from libtorrent's flags (`engine._pads`) on the live and the restart hand-over; `handover.bencoded_pads` for the retire command (BEP 47 `attr`, `_____padding_file_` names, the v2 pad after each unaligned file) | `test_qbittorrent_s_file_ids_skip_exactly_the_files_libtorrent_calls_pads` × 5 kinds. Before: the BitComet, v2-only and nested-v2 kinds sent ids past qBittorrent's (hybrid and v1-only were right: guards). After: equal to libtorrent's flags. An index the torrent doesn't have is left out too (`test_opening_engine_adopt.py`'s retire fixture was a one-file .torrent with 4 file priorities; now the 4-file pack it describes). |
| 3. A refused .torrent re-parsed outside any try: a crash loop | `_checked_info` (libtorrent takes it and the info hash matches, else None), `_adopt_safely` around each restore and each parked retry | `test_a_restart_with_a_torrent_libtorrent_refuses_serves_every_other_copy` (resume kept / refused). Before: "incorrect number of piece hashes" raised out of the start. After: the other copy is served, this one resumes or waits. `test_a_restart_never_takes_another_torrent_s_metadata_for_this_one`: before, "mismatching info-hash" raised out of the start. |
| `_fresh` unpauses a paused copy | Its pause is kept, as `_readd_all` keeps it (not libtorrent's own error pause) | `test_a_fresh_handle_keeps_a_copy_paused_that_was_paused` (before: "still paused" failed) |
| A rare restore brings a deleted copy back | A failed fresh add is added again under the same locks, from its metadata, its data checked, its file priorities kept (`_recheck_handle`); no restore after the locks | `test_a_failed_fresh_add_never_brings_back_a_copy_a_delete_removed` (before: the copy was back after the delete); the round-5 error test now expects "out of the engine, files and state kept" when both adds fail |
| The FRESH_WAIT docs are wrong | The code now does what they said: past `FRESH_WAIT`, nothing is swapped whatever a save names | `test_past_fresh_wait_even_a_save_at_the_new_path_makes_no_fresh_handle` (before: swapped) |

### Greedy rounds 5 and 6: the merge desk's review (PR #211, 2026-11-29)

These notes record the desk's round-5 review. It was given to the lead in chat and is committed here only now, which
is why the round-6 team had to work from the lead's summary. From now on, review notes go on the PR branch before a
team starts.

**Round 5 (2cdd429).** The desk found no BLOCKER and no MAJOR:
- M1 and M2 hold: the swap happens on the tick thread, and only for the engine's own idle entry.
- `_with_info` takes the info dict from the copy's own handle and writes nothing new into the resume file.
- qBittorrent 5.1 hides pad files, and `filePrio` answers 409 for an id past the end.

**MINORs, each with what round 6 did:**

| Round-5 MINOR | Round 6 |
|---|---|
| 1. The swap lands in the press's first focus and info calls, which can answer 500 | `api._route` retries a call that meets a swapped handle (`Engine.swaps`), and `_readd_all` swaps under the engine lock |
| 2. The pad mapping uses qBittorrent's rule: BitComet `_____padding_file_` names and libtorrent's v2 pads were wrong | hand-over jobs carry libtorrent's own pad flags, and retire reads the same rule from the `.torrent` (5 kinds checked) |
| 3. A `.torrent` libtorrent rejects, parsed again outside any `try` at restart: the engine crash-loops | a `.torrent` is used only when libtorrent accepts it and its hash matches. Every restore is guarded, and one bad copy waits with its files |
| 4. `_fresh` unpauses a paused copy | it keeps the pause, as `_readd_all` does |
| 5. A failed add's restore can bring back a deleted copy | the restore is re-added under the locks, onto the same entry |
| 6. `FRESH_WAIT` isn't honoured | past it, the swap gives up whatever a save names |

**Round-5 NITs:**
- **Still open:** `_fresh` checks `_stopping` before it takes the lock, so a swap already under way at shutdown can
  leave `shutdown`'s pump on a dead handle. Check it inside the lock, and catch RuntimeError per entry in shutdown.
- **Done or moot:**
  - The late focus in `greedy.py`: the warm is checked as still the account's, inside the lock.
  - The kit's `FLAG_LINES`: one copy is kept, #214's full fix. `promises.py` is unchanged from the tip.
  - The resume file's temporary name is unique (`mkstemp`, 0600), which is harmless.

**Round 6 (4d29c14),** on #211's head with tip 80c0002 merged in: the desk's review, gate and controls follow.

**Round 6: the desk's review (4d29c14): sent back as round 7.** There is no BLOCKER.

What holds:
- `_readd_all` holds the engine lock only around the remove and the add, with the 5 s resume wait outside it, so
  there is no N×5 s stall.
- The retry is bounded (3 attempts) and holds no lock while it waits.
- There is no deadlock: the lock order is engine, then entry, and the RLock covers the one reverse path on the tick
  thread.
- Hand-over jobs are rebuilt from the state folder. `pads=None` falls back to `bencoded_pads`, which matches
  libtorrent for all 5 kinds.
- The info-hash check compares v1 with v1.
- The fixture change is right.

Two MAJORs from code that was already there, each a few lines; round 6 touches the first and gives the second new
ways in:

- **MAJOR 1: `_readd_all` swaps without checking that the copy is still the engine's** (engine.py, the swap under the
  lock). This happens with greedy on or off, at every tunnel change.
  - Scenario: a member's delete or a hand-over's `handed_over` removes a torrent the loop hasn't reached yet.
    `remove()` pops the entry, then runs `ses.remove_torrent` and `_forget` outside the lock. Either the swap's
    `remove_torrent` meets a dead handle (a RuntimeError ends the tick, and every later copy keeps its stalled old
    handle), or it adds the copy back as a ghost not in `entries`, perhaps while its files are being deleted.
  - A delete whose own `remove_torrent` meets the swapped handle retries, finds the entry gone (404, which the delete
    route ignores) and skips `_forget`, so the deleted copy comes back at the next restart.
  - Fix:
    - inside the lock, skip unless `self.entries.get(key) is entry and not entry.claim.busy and
      entry.handle.is_valid()`, as `_fresh` does;
    - put a try/except around each torrent;
    - in `remove()`, run the pop and `ses.remove_torrent` together under `self.lock`.
- **MAJOR 2: retrying a parked copy replaces a live one.** `_adopt` never checks `key in self.entries`.
  - Scenario: a copy parked for a refused `.torrent`, a "wait" decision, or an error after the add (`_save_meta`
    OSError) is added again by the app. A parked copy isn't listed, so a press or a warm adds it. At the next
    minute's retry, `ses.add_torrent` returns the existing handle, and a new Entry overwrites the live one, losing its
    windows, warm and claim.
  - Worse: if the re-add was a warm, the meta says warm, and `_drop_warm` removes the live warm with its files.
  - Fix:
    - at the start of `_adopt`, `if key in self.entries: self.parked.pop(key, None); return`;
    - pop `parked` in `add` when it makes the entry.
- **MINOR 3: the retry is wider than "invalid handle".** Any RuntimeError on any route is retried if any torrent
  swapped meanwhile. `adopt_warm` isn't idempotent: a retry after it applied answers 404. Match only the handle
  message, and make a repeated adopt answer success.
- **MINOR 4: a pause and file priorities can be lost in `_readd_all`.** `paused` is read before the resume wait, and
  the new add takes priorities from the earlier resume data, so a stop or `filePrio` in that window is lost.
  `set_file_priority` and `pause` also call the handle outside `entry.lock`. Read both under the lock just before the
  remove, set `atp.file_priorities`, and lock those calls.
- **MINOR 5: a parked copy is invisible.** Nothing cleans it up, and `health()` doesn't count it. Add `parked` to
  `health`.
- **NITs:**
  - `_recheck_handle` drops `sequential_download` and the magnet's trackers.
  - `_stopping` is still checked before the lock (above).
  - The swap test covers reads and focus only.

### Greedy round 7: the team's answer to the desk's round-6 review (on #211's head a6d3764)

Each finding was checked against the code first, and all held. Tests are in `tests/test_opening_engine_r7.py`, on
real libtorrent (`--libtorrent`), unless named. "Before" is a6d3764.

| Finding | Change | Test (before → after) |
|---|---|---|
| MAJOR 1: `_readd_all` swaps a copy being removed | **Swap:** under `self.lock` and `entry.lock`, `_readd` re-adds only `self.entries.get(key) is entry`, not in a hand-over, with a valid handle. **Loop:** each torrent's step is in its own try. **`remove()`:** pops the entry and removes the torrent from the session together under `self.lock`, and runs `_forget` in a `finally`, so a deleted copy's state is always gone. **Hand-over:** its `handed_over` removal does the same. (Not `entry.lock` in `remove`: `_expire_warms` calls it holding that lock.) | `test_a_tunnel_change_never_brings_back_a_copy_removed_meanwhile_and_re_adds_every_other`. **Member delete** (it lands after the resume wait, before the swap): before, "invalid torrent handle" raised out of the loop, and the next copy was never re-added; after, the next copy is re-added, the deleted one isn't in the session, its state is gone and its files are deleted. **Hand-over:** before, swapped beside qBittorrent; after, untouched. |
| MAJOR 2: a parked copy's retry replaces a live one | `_adopt` returns at once for a live entry, dropping only the parked record, and checks again under `self.lock` at its own add. `add` drops the parked record when it makes the entry. A retry (`retry=True`, the tick's) never runs `_drop_warm`: no retry deletes a file. | `test_a_parked_copy_s_retry_never_touches_the_live_copy_the_app_added_again`. **Play:** before, the live entry was replaced. **Warm:** before, `_drop_warm` ran over the live warm; with the refused .torrent here it forgot the warm's state (no restart would remove its files), and with a good one it would have deleted the live warm with its files. After: the entry, its files and its state are untouched. |
| MINOR 3: the retry is wider than "invalid handle" | `api._route` runs a call again only on libtorrent's "invalid torrent handle" (`INVALID_HANDLE`); the `swaps` counter is gone. A repeated adopt to the same path answers ok (`Entry.adopted_to`). | `test_the_api_runs_a_call_again_only_for_a_swapped_handle_and_a_repeated_adopt_answers_ok` (before: the second adopt answered 404) |
| MINOR 4: a stop or a priority lost in `_readd_all` | The pause and the file priorities are read under the locks just before the remove (`atp.file_priorities`); `pause` and `set_file_priority` take `entry.lock` | `test_a_stop_and_a_file_priority_during_a_tunnel_change_s_re_add_are_kept` (before: "the stop kept" failed) |
| MINOR 5: a parked copy is invisible | `health()["parked"]`, a count | `test_an_add_of_a_parked_copy_drops_its_parked_record_and_health_counts_the_parked` (before: no `parked`) |
| NIT: `_recheck_handle` | It keeps `sequential_download` for a Play copy, and the old handle's trackers | — |
| NIT: `_stopping` | Checked under the lock too | — |
| NIT: the swap test | Its readers also send `filePrio` and `start` (`tests/test_opening_engine_r6.py`) | — |

**Round 7: the desk's review (c671498): sent back as round 8.** Round 7 closes round 6's MAJORs.
- There is no deadlock. The order is engine, then entry, everywhere except `_expire_warms` (entry, then engine,
  through `remove`), which runs on the same tick thread as `_readd` and `_fresh`.
- `remove_torrent` only posts in libtorrent 2.0, so holding the engine lock across it is short.
- The 5 s resume wait is outside both locks.

What's left:
- **MAJOR (greedy on or off, every tunnel change): a failed re-add leaves a dead handle** (`_readd`). If
  `ses.add_torrent(atp)` raises after `ses.remove_torrent(old)` succeeded, "its handle stays" is false, because the
  old one is out of libtorrent.
  - The entry's API calls answer 500 after 3 tries.
  - `_remember_peers` and `_announce_all` abort every 5 s, so later copies miss that tick's refresh and hand-over
    check.
  - A delete never reaches libtorrent, so the files stay.
  - Fix: as `_fresh` does, try `_recheck_handle(..., play=entry.play, trackers=named)`, and if that fails, pop the
    entry and keep its state. One shared swap helper would keep the two paths from drifting.
- **MINOR: a re-add at the same moment can lose its state files.** `_forget` runs after the engine lock is released,
  in `remove()` and in the hand-over removal. A press adding the same hash in between has its meta and `.torrent`
  deleted, so after a restart it has no category and no Play flag. Move `_forget` inside the lock; `add` already
  writes under it.
- **MINOR: `tests/test_opening_engine_r7.py` imports `opening_engine.engine` at module level,** so collection fails
  without libtorrent (the desk's image), before `needs_libtorrent` can skip. CI installs the wheel. Import inside the
  tests, as round 6's file does.
- **NITs:**
  - A parked retry's `key in self.entries` check runs before the `_qbit_row` HTTP call: check again under the lock
    before `forget` and `_finish_hand_over`.
  - Make the lock order uniform: `with self.lock, entry.lock:` in `_expire_warms`.
  - A retried adopt answers through the "same adopt" branch, which skips `entry.save_path` and `_save_meta`, so the
    meta keeps the warm folder.

### Greedy round 8: the team's answer to the desk's round-7 review (on #211's head d7430e9, which holds the tip 166f9e9)

Each finding was checked against the code first, and all held. Tests are in `tests/test_opening_engine_r8.py`, on
real libtorrent (`--libtorrent`), unless named. "Before" is d7430e9.

| Finding | Change | Test (before → after) |
|---|---|---|
| MAJOR: a re-add that fails after the old handle is out leaves a dead handle | One swap for both paths, `_swap`, used by `_fresh` and `_readd`, under both locks. **Refused once:** it is added again from its metadata, its data checked (`_recheck_handle`; a magnet with no metadata, by its hash). **Refused twice:** it is out of the engine and parked, its state and files kept, and the minute retry restores it from the state folder. **A delete of a parked copy:** `_remove_parked`, under the lock, takes its parked record, its state and, with the files, its files (as `_drop_warm`), unless it is in a hand-over (qBittorrent may hold its files). Before, that delete answered "not found" and the next retry would have brought the copy back. | `test_a_tunnel_change_s_failed_re_add_never_leaves_a_dead_handle`, with the session refusing 1 or 2 adds. **Before:** a dead handle in the entry, and the engine's close then met it. **After, refused once:** a live handle, `files` answers 200, `_announce_all` and `_remember_peers` run. **After, refused twice:** parked, its state kept, counted in health. **Either way:** a member's delete then removes its files and state, and no retry brings it back. |
| MINOR: `_forget` outside the lock | `remove()` and the hand-over's removal forget under `self.lock`, the lock `add` writes a copy's state under | `test_a_press_adding_the_same_hash_while_a_delete_forgets_its_state_keeps_its_state`: a press adds the same hash the moment the delete reaches its forget. **Before:** the press's meta was deleted. **After:** the press's meta, `.torrent` and category are kept. |
| MINOR: round 7's test file needs libtorrent to load | It imports the engine inside its helper; its tests are `needs_libtorrent`, as the other `--libtorrent` files are (none of them uses `importorskip`) | `test_round_7_s_test_file_loads_without_libtorrent` (before: ModuleNotFoundError at import) |
| NIT: a parked retry checks for a live entry before the qBittorrent call | Checked again under `self.lock` before `forget` and before a hand-over thread starts | — |
| NIT: lock order | `_expire_warms` takes `self.lock, entry.lock`, as everywhere else | — |
| NIT: a retried adopt keeps the warm folder in the meta | The "same adopt" branch records the new save path once the move is done | — |

**Round 8: the desk's review (60cb7f1, PR head fce3e5a).** There is no BLOCKER. What holds:
- `_swap` ends with exactly one handle, or a parked copy and no entry, so the API answers "not found", never a dead
  handle.
- No path ends with two handles.
- The lock order is engine, then entry, everywhere.
- A parked copy can't meet a hand-over: it has no entry, and the claim is checked on the tick thread.
- A parked delete stays inside the downloads folder.
- With greedy off, the success path is unchanged and the failure path is strictly better than the old dead handle.

What's left:
- **MAJOR (rare, reachable): the minute retry can still bring back a parked copy a member deleted.**
  - `_adopt` reads the state and then asks qBittorrent, which takes milliseconds to seconds. A delete in that window
    forgets the copy, and `_adopt` then adds it back from the resume data it read. The row returns to the family's
    list, and the copy downloads again.
  - Also, the parked record is popped outside the lock, so a delete between the pop and the add answers "not found"
    (200), and the add goes ahead.
  - Fix: don't pop outside the lock. Under the lock at the add, continue only if `self.parked.get(key)` is still the
    record seen at the start. Add a test for the race, and one for an actual restore.
- **MINOR: a stale hand-over marker makes a parked copy undeletable.** A failed hand-over (qBittorrent down) leaves
  `handover` in the meta file. `_remove_parked` then refuses the delete silently, and the retry can resume the deleted
  copy.
  - Fix: rewrite the meta file without the marker when a hand-over fails.
  - In `_remove_parked`, ask qBittorrent: if it doesn't list the hash, delete as usual; if it does, forget the
    engine's state and keep the files.
- **MINOR: the fallback can still leave a dead handle.** A non-`RuntimeError` from `read_bytes()` or `_curated` in
  `_recheck_handle` leaves the entry on a dead handle. Catch `Exception` there in `_swap`, and park the copy.
- **MINOR: a stale save path.** The fallback and `_remove_parked` use the engine's recorded save path, which can still
  be the warm folder after a late move. A recheck of an empty folder downloads from zero, and a delete with files
  deletes nothing. Use the resume data's `save_path`.
- **NITs:**
  - A parked warm deleted inside its minute keeps its `.cs-warm` files: force `delete_files` when the meta says warm.
  - A restored copy loses its adopted path.
  - `startswith(realpath(downloads))` also accepts `/downloads2`, as `add` already does.
- **CI 3663 (8ddc216): two tests failed in the parallel run and passed alone.** Neither has a KNOWN-FLAKES row.
  - `test_opening_engine_r6.py::test_the_press_s_calls_never_answer_500_while_its_copy_s_handle_is_swapped` is round
    6's own test: make it deterministic in round 9 (done: "Greedy round 9" below).
  - `test_watch_settled.py::test_a_pack_covered_episode_settles_at_once_and_completes_without_waiting_out_the_public_sources`
    is older and not this PR's.

### Greedy round 9: the team's answer to the desk's round-8 review (on #211's head e541467, which holds the tip e3f8fd3)

Each finding was checked against the code first, and all held. Tests are in `tests/test_opening_engine_r9.py`, on
real libtorrent (`--libtorrent`), unless named. "Before" is e541467: 6 of its 7 tests fail there, and the real
restore passes on both.

| Finding | Change | Test (before → after) |
|---|---|---|
| MAJOR: the minute retry brings back a parked copy a member deleted | `_adopt` keeps the parked record it started from (`seen`, by identity) until the add. Every step that acts (forget, park again, a hand-over, the add) does so under `self.lock`, and only while `self.parked.get(key) is seen` and there's no live entry. A delete during the qBittorrent call took the record, so the retry does nothing. | `test_a_delete_during_the_minute_retry_s_qbittorrent_call_is_never_undone[True]`: a member's delete lands inside the retry's `_qbit_row`. Before: the copy was back. After: no entry, nothing in the session, state and files gone. `[False]`: the same retry without a delete restores the copy, whole from disk. |
| MINOR: a stale hand-over marker makes a parked copy undeletable | `_remove_parked` asks qBittorrent first, outside the lock, and re-checks under it. If qBittorrent doesn't list the hash, the copy goes with its files. If it lists it, or can't be asked, the engine forgets its own state and keeps the files. The delete wins either way. | `test_a_parked_copy_with_a_stale_hand_over_marker_is_deleted_all_the_same` (qBittorrent unreachable / not listing it). Before: the record and state stayed (a silent 200). |
| MINOR: a non-RuntimeError in the fallback leaves a dead handle | `_swap` catches any exception from `_recheck_handle`, logs it, and parks | `test_any_error_in_the_re_add_s_fallback_parks_the_copy_never_a_dead_handle` (before: "invalid torrent handle") |
| MINOR: a stale save path after a late move | `_swap` and `_remove_parked` take the resume data's `save_path` | `test_the_re_add_s_fallback_rechecks_where_the_copy_s_data_is_after_a_late_move` (before: rechecked in the warm folder, nothing found) |
| NIT: a parked warm keeps its `.cs-warm` files | `_remove_parked` deletes a warm's files whatever the delete asked | — |
| NIT: `startswith(realpath(downloads))` also takes `/downloads2` | `_inside` (`commonpath`) in `add`, `adopt_warm`, `_drop_warm` and `_remove_parked` | — |
| CI 3663: the round-6 swap test is flaky | **Rewritten:** it now puts each API call inside the swap itself. From inside the swap's add, once the old handle is invalid, it makes one call and waits until a read has met the dead handle. The tick is stopped, so only the test pumps alerts, and the hook fires once per turn. All 6 kinds (files, properties, piece map, focus, filePrio, start) must answer 200. | **Parallel repeat**, 4 runners × 10 runs (the sandbox runner has neither xdist nor pytest-repeat, so these are separate runs, 4 at a time). Before the second fix: 39 of 40 passed. After: **40 of 40**. |
| Found by that repeat: two threads pumping libtorrent's alerts | **Cause:** a libtorrent alert is valid only until the next `pop_alerts`. With two threads popping, a Boost.Python.ArgumentError hit `alert.params`, and that resume save was lost. SIGTERM's `shutdown` (`__main__`) pumped beside the still-running tick. **Fix:** `shutdown` stops the tick first. | `test_sigterm_s_shutdown_is_the_only_thread_popping_libtorrent_s_alerts` (before: the tick was still alive) |

**Not done:** the restored copy's adopted path (`Entry.adopted_to` isn't in the meta) is a NIT; next.

**Round 9: the desk's review (b4564ce, PR head d7f2163).** There is no BLOCKER. What holds:
- The retry's own add, forget and park steps are guarded by the record's identity, with `still()` and the add in one
  `self.lock` section.
- "Unlisted → files go" is the same judgment `decide` makes to resume the copy.
- "Can't be asked → state only" deletes no files.
- `_inside` resolves both sides with `realpath`, so `/downloads2` and symlinks out of the folder are refused.
- `_swap`'s broad catch wraps only the fallback, so a healthy copy is never parked.
- The shutdown order (stop the tick, join, pause, save, pump) is right.

Left, for a round 10 or a follow-up:
- **MAJOR (greedy on or off, rare): a delete during a finishing hand-over is undone.**
  - After a restart mid hand-over, the retry decides `finish_handover`, drops the parked record and starts
    `_finish_hand_over` without the lock.
  - A delete then answers "not found", and the app deletes the copy in qBittorrent.
  - The thread times out (600 s) and parks the copy again with no identity check. The next retry then resumes the
    deleted copy (and `hand_over` can re-add it to qBittorrent).
  - Fix: `_finishing[key] = job`, and a delete cancels the job and forgets the state. On failure, re-park only while
    it is the same job and not cancelled.
- **MAJOR (greedy on or off): shutdown's 5 s tick join times out exactly when the tick is busy.**
  - Case: a gluetun restart's `_readd_all`, where each `_readd` waits up to 5 s with no `_stop` check, or a parked
    retry's 10 s qBittorrent calls. The double alert pump then returns.
  - `_readd` keeps swapping handles after `ses.pause()`, because the swap guard doesn't check `_stopping`.
  - It is no worse than before: the pause still lands inside the 30 s grace.
  - Fix: check `_stop` between copies, add `self._stopping` to the swap guard, and serialize `pop_alerts` plus
    dispatch under one `_alerts_lock`.
- **MINOR: `_remove_parked` isn't exception-safe.** A raise between dropping the record and `_forget` (a non-UTF-8
  `resumed.decode()`, `_checked_info`) leaves the state on disk, and the next restart brings the deleted copy back.
  Use `try/finally: self._forget(key)` and `os.fsdecode`.
- **MINOR: `_adopt_safely` parks again on any exception, with no lock and no identity check.** It is self-healing (the
  next retry finds no state and drops it). Fix: park only `if self.parked.get(key) is was`.
- **NITs:**
  - `log.exception` prints exception text, which may hold a path.
  - "Every acting step" overstates it for `_finish_hand_over` (in the docs and SECURITY.md).

## Round 10 (day 29): a resume that gets data again, the desk's round-9 review, two parallel-only flakes

The engine team, on the tip `befa5b5c` (`6d244b6` plus the day-29 kit PR #326, which touches no engine or app file).
Production's engine still runs the old image `c78e6843` (`clearstream-engine:running-20261202`); this round ships
with rounds 4-9 as one engine image. It changes only `opening_engine/` and its tests, no app file.

Each finding was checked against the code first, and all held, except that the brief's suggested fix for the resume
(a re-announce and dialling the known peers) was measured and doesn't work alone (below). Tests are in
`tests/test_opening_engine_r10.py` on real libtorrent 2.0.11 (`--libtorrent`), and one test in
`tests/test_opening_engine_lt.py` is rewritten. "Before" is `6d244b6`'s engine: there, 7 of the 9 new tests fail
for the reason each names, and the 2 guards pass (`~/.local/state/clearstream/engine-r10/fail-before-6d244b6.txt`).

### 1. A copy paused and resumed through the engine got no data for 60 s

**Evidence** (the P0 resume team, `~/.local/state/clearstream/p0-resume/before-on.log`): with production's flags,
the kit's promise 7 left Get & play's wait, which paused the copy, then pressed Play again. `/resume` answered 204,
but the engine got no byte from the kit's one seeder in 45 s ("nobody was sending it after 45 s"), and no first frame
came in 180 s.

**Cause, measured on real libtorrent** (a throwaway probe,
`~/.local/state/clearstream/engine-r10/probe-resume-nudges.txt`). A 24 MiB film from one seeder at 512 KiB/s: the
copy is paused once data flows, and resumed once the pause has closed the seeder's connection. Data came back
**63.0 s** after the resume in all four cases: with nothing done, with `force_reannounce`, with `connect_peer` to the
seeder, and with both. A pause closes every peer connection, and libtorrent dials a peer it was connected to only
`min_reconnect_time` later. That is 60 s by default, and production's engine runs without `CLEARSTREAM_ENGINE_GREEDY`
(checked read-only: the engine container's environment names neither it nor the DHT), so it has the default.
`connect_peer` doesn't get around it on a handle that knew the peer. A torrent added again does: its peer list is
fresh, and it dials at once. That is why the tunnel change's re-add (`_readd`) works.

**Change** (`Engine.pause`, `_tick`, `_readd`, `_announce`): a start of a copy the engine had paused marks it
(`Entry.redial`). The next tick adds it again from its resume data with the tunnel change's own swap (`_readd`:
fresh resume data, the pause and file priorities kept, `_swap`'s fallback and park), then announces it to its
trackers and the DHT and dials the peers it had (`_announce`). It never runs during a hand-over; it runs once the
claim is free. The same goes for the hand-over's own resume when a copy turns out not to be ready (`release` had
paused it). A start of a copy that isn't paused (the app's force starts) changes nothing.

Who calls it: Play again after Back on a copy that Back paused (on the tip, before the P0 resume team's change
ships), Downloads' resume, and the race waking a paused reserve (`race._wake`), which hit the same 60 s.

| Test | Before | After |
|---|---|---|
| `test_a_copy_paused_and_resumed_through_the_engine_gets_data_again_from_its_one_seeder` | no 1 MiB within 30 s of the resume | passes. The same probe as above, after: the first byte within the first 1 s look, and 1 MiB more **3.0 s** after the resume, 3 of 3 (63.0 s before; `probe-resume-after.txt`) |
| `test_a_start_of_a_copy_that_isn_t_paused_never_adds_it_again` (guard) | passes | passes: the same handle |

### 2. The desk's round-9 MAJOR: a delete during a finishing hand-over was undone

**Checked:** after a restart mid hand-over, `_adopt` dropped the parked record and started `_finish_hand_over`, with
no entry and no record left. A member's delete then answered "not found", and the app deleted the copy in qBittorrent
(`app/engine.py` `delete` always deletes there too). The thread waited for qBittorrent to finish a copy it no longer
had, gave up after `hand_over`'s 600 s, and parked it again without checking anything. The next minute's retry
resumed the deleted copy from its state.

**Change:**
- `Engine._finishing[key] = job` under `self.lock`, where the parked record is dropped.
- `remove` asks `_remove_finishing` first. It cancels the job and forgets the state under the lock, and the delete
  answers 200. The files are qBittorrent's (it lists the copy), and the app's delete there removes them.
- `_finish_hand_over` doesn't start a cancelled job. It forgets the state, or parks the copy again, only while it is
  still the same job (`self._finishing.get(key) is job`) and not cancelled.
- `handover.hand_over` stops waiting once its job is cancelled: in the recheck wait for a delete with files, and in
  the wait for "done" for any cancel. The existing contract is kept: a job cancelled before the add is still added
  and then deleted with its files, and a cancel without files still finishes qBittorrent's steps.

| Test | Before | After |
|---|---|---|
| `test_a_delete_during_a_restart_s_finishing_hand_over_is_never_undone` (hand-over wait 3 s, not 600 s) | parked again (`Decision("wait", "the hand-over's rest failed …")`), and the retry would resume it | not parked, state gone, the next retry adds nothing, qBittorrent gets no add |

### 3. The desk's round-9 MAJOR: shutdown's 5 s tick join timed out under a busy tick

**Checked:** `_readd_all` waited up to 5 s per copy for resume data, and the parked retry's qBittorrent calls take up
to 10 s, neither checking `_stop`. `_readd`'s swap guard didn't check `_stopping`, and nor did the retry's add.

**Change:**
- `_readd_all` stops between copies, and `_readd` stops inside its wait, once `_stop` is set.
- `_readd`'s guard includes `self._stopping`, as `_fresh`'s does.
- The parked retries stop between copies. `_adopt`'s `still()` is false once shutdown has begun, so a retry that was
  already in its qBittorrent call adds nothing: the copy stays parked, its state on disk for the next start.
- One `_alerts_lock` serializes every `pop_alerts` and its dispatch (`_pump`: the tick, `_readd`'s wait and
  shutdown), so even a timed-out join never has two threads popping alerts.

| Test | Before | After |
|---|---|---|
| `test_shutdown_never_leaves_a_busy_tick_swapping_handles_after_its_pause` (3 copies, each re-add's resume wait held for its full 5 s) | the tick was still running when shutdown returned, and went on swapping | the tick has ended when shutdown returns; no handle changes after |
| `test_a_parked_retry_s_slow_qbittorrent_call_never_restores_the_copy_after_shutdown` (a 7 s qBittorrent answer) | the copy was added after shutdown's pause and save | still parked, its state kept |

### 4. The desk's two round-9 MINORs

| Finding | Change | Test (before → after) |
|---|---|---|
| `_remove_parked` isn't exception-safe | The parked record is dropped, then everything else runs in a `try`, with `_forget` in its `finally`. The save path is `os.fsdecode`d, and a path libtorrent can't take (`ValueError`) only skips the file removal. | `test_a_parked_copy_s_delete_forgets_its_state_whatever_its_resume_data_holds` (resume data whose save path isn't UTF-8). Before: `UnicodeDecodeError`, and the state stayed. After: no error, record and state gone. |
| `_adopt_safely` parks again on any exception | Under `self.lock`, only while `self.parked.get(key) is was` and there's no live entry. It also logs the exception's type, not its text (the desk's NIT: the text may hold a path). | `test_a_failed_minute_retry_never_parks_again_a_copy_a_member_deleted_meanwhile`. Before: parked again. After: not parked. Guard: `test_a_failed_restore_without_a_delete_still_waits_parked` passes on both. |

### 5. The engine's two parallel-only flakes (KNOWN-FLAKES rows removed)

**`test_a_finished_film_is_handed_over_once_…` (CI 3617): a real second hand-over thread.** CI's log
(`~/.local/state/clearstream/engine-r10/ci-3603.log`, task 3603) shows the second try raising `Unknown` in
`release()`, so the entry was already gone. The tick loops over a list of the entries taken before the first
hand-over thread let the copy go, and that thread gives its claim back only after the removal. So the claim was free
again, and the tick started a second thread on the dead entry. With no re-add, that thread only logged an error.
With the same hash added again in that window (a press of the same release), its `release()` found the **new** copy
and paused it, and nothing resumed it.
- **Change** (`_tick`): after taking the claim, the tick checks the entry is still the engine's own
  (`self.entries.get(key) is entry`). If not, the claim goes back and no thread starts. This needs no timing: the
  first thread removes the entry before it gives the claim back.
- **Test:** `test_a_tick_never_starts_a_second_hand_over_on_a_copy_the_first_already_let_go` runs the first
  hand-over to its end between the tick's list and its claim, then adds the hash again. Before: "the new copy was
  paused" (flags 536 & 16), and two tries. After: one try, the new copy running, one qBittorrent add.

**`test_two_members_on_two_episodes_of_one_pack_…` (CI 3615): the test's own timing.** It read the pieces once a
second, and its seeder was there before the first focus. Under load, the poll that saw both openings came seconds
late, with E1 whole by then. Also, libtorrent may have queued E1's blocks in sequential order before a late focus.
- **Rewritten:** the seeder joins only after both focuses. The order libtorrent finished the pieces in (its
  `piece_finished_alert`s) decides, not when the test looked: each opening's last piece comes before E1 is whole.
- The per-poll check that every missing opening piece holds a deadline is kept.

### Tests, images and the gate

**The engine image** of this tree: `clearstream-engine:d29-engine-r10`,
`sha256:0c7d56f53537af455e0220477b44471f80077bcc02b977e23e867faafd763d7c`, 150,164,639 bytes.
`build-engine-image.sh --check` found 0 of 6,089 files differing. It is tagged by name because the tree is
uncommitted; the desk's build of the merged commit gets that commit's own 12-hex tag and ID. An earlier build,
`sha256:5714e5e5…`, checked `_stop` where the final one checks `_stopping`, which differs only at shutdown (below). It
ran the first two production-flags runs and was then deleted.

**The gate** (`~/.local/state/clearstream/engine-r10/gate/`):
- **Kit and app:** the tip's kit (`--wait-slot`, the isolated source), with the lead's day-29 window settings
  (`SBX_MAX=4`, `--calm 10`). The app is `clearstream-nas:release-6d244b6`: `app/` is byte-identical in
  `befa5b5c` plus this round, so that image is the merge result's app. The engine is this tree's, through
  `SBX_ENGINE_IMAGE`.
- **Load:** the 1-minute load ran 4.7-39 (other teams' suites), so most checks carry the kit's "taken above load 8"
  mark.
- **Counts:** every run is counted, and none was void.

| Run | Engine | Result |
|---|---|---|
| promises 1, 2, 3, 6, production's flags (`--deadline-engine`, greedy, race) | `5714e5e5…` | 4 kept, 0 broken; promise 2's late checks SKIP (they need the fake qBittorrent); a WebKit start wedge (the named kit WARN, counted apart from the drop verdict); press → first frame 6.13 s |
| the same | `0c7d56f5…` (final) | 4 kept, 0 broken, the same SKIPs; press → first frame 4.44 s |
| promises 1, 2, 3, 6, flags off | (none: no engine with the flag off) | 4 kept, 0 broken, 0 not checked; press → first frame 4.32 s |
| promise 2, `--slow-catalog 25`, production's flags | `5714e5e5…` | kept; press → first frame 3.90 s; first key → first frame 34.6 s (the WARN: 27.6 s of it the slow catalog's answer) |
| the same | `0c7d56f5…` (final) | kept; press → first frame 8.44 s; first key → first frame 39.1 s (27.6 s of it the catalog) |
| promise 2, `--slow-catalog 25`, flags off | (none) | kept; press → first frame 4.16 s; first key → first frame 35.0 s (27.6 s the catalog) |

Promises 7 and 8 aren't on the tip (`NAMES` is 1-6).

**End to end, the resume:** the P0 resume team's promise 7 ("leave and return": their kit, read-only from their
unmerged worktree). It ran with production's flags and the tip's app, whose Back pauses the copy. The tip's engine
(`9ae12426d47f`, rounds 4-9) and this one were alternated:

| Run | Engine | Second press → first frame (Chrome, WebKit) | On return |
|---|---|---|---|
| p7-ctl | tip | none in 180 s, none | "paused" |
| p7-r10 | round 10 | 5.58 s, 1.09 s | "paused" |
| p7-ctl2 | tip | none, none | "paused" |
| p7-r10b | round 10 | 4.32 s, 7.36 s | "paused" |

With this engine every press again reaches its first frame, within promise 7's 30 s. Promise 7 still says FAIL in
all four runs because the title says "paused" on return. That's the tip app's Back pausing the copy, which the P0
resume team's app change removes (their flags-off run says the same words). It isn't the engine's.

**Tests** (`pytest-ffmpeg51.sh --ci --libtorrent`, the CI image `release-6d244b6-l`):
- **The engine's files on the final tree:** `test_opening_engine*.py`, the contract, the router, the greedy and race
  engine tests, the kit's engine test, the timing lint, the testmap and the privacy scan. **315 passed**, 20 xfailed
  (the named `FakeOpening` drifts), 0 failed.
- **An earlier run on the build before:** round 6's swap test failed there. It stops the tick with `_stop` and runs
  `_readd_all` itself, and that build's new checks read `_stop`, so its swaps were skipped. The checks now read
  `_stopping`, which only shutdown sets.
- **ruff 0.11.8:** the changed files are clean.
- **The whole suite** (every `tests/test_*.py`, the final tree, 17:48-18:28 UTC, load 3.8-9.5): **3,891 passed**, 0
  failed, 138 skipped, 20 xfailed (`suite2.log`). An earlier start was stopped by hand at 1 % for the host's load and
  isn't counted.

**One failure, counted:** in a later run of the 108 test files that read these docs (1,356 passed, 1 failed;
`docs-tests.log`), the new resume test failed in its **setup**, before any pause. "Not within 30 s: data from the
seeder": the engine never reached the loopback tracker. Its first four announces, 0.5-11 s after the kill switch's
first resume, were all skipped as "unreachable", and after four failures libtorrent backs off for minutes. That is
older than this round: CI 3600 and 3603 show the same skips (1-3 of them) in other `_lt` tests. A probe of 36 starts
(3 at once, `probe-startup-*.txt`) reached the tracker every time within about 1 s, with 1-2 skips each, so it is
rare and wasn't reproduced. Of the 14 runs of this test on this tree, this is the only failure. It is next item 2.

**The parallel repeat** (`repeat.sh`, 18:29-18:35 UTC): `test_opening_engine_lt.py` and `test_opening_engine_r10.py`
in 3 containers at once, 3 rounds (the runner has neither xdist nor pytest-repeat). **9 of 9 runs passed**, 25 of 25
tests each. A repeat can't show the old handed-over-once race, which needs one interleaving. The round-10 test forces
that interleaving instead, so it fails on `6d244b6` every time.

**Not done:**
- **The Jetson's private swarm:** its 6 cores were busy with two CI jobs, and its CI image has no Python dependencies
  (CI builds them per job). The resume was measured on real libtorrent in the loopback swarm and end to end in the
  kit (above).
- **A real-download re-measure** of a resume: the desk's, after the engine ships.
- `add()` of a hash whose hand-over a restart is finishing (two clients on one file) is older than this round and
  unchanged: the app routes such an add to qBittorrent, which lists it.
- `_finish_hand_over` handles only `QbitError`. Any other exception ends the thread with the job still in
  `_finishing`: a delete still cancels it, but nothing retries it before the next start.
- `opening_engine/plan.py:99` is 121 characters (ruff E501). It is older than this round and untouched here.

**Next, ranked:**
1. Ship this engine with rounds 4-9 (the desk). After the deploy, read the first resumes in the engine's log: the
   `resume <hash>` swap, and data again within seconds.
2. **A torrent added just after the engine's start can lose every scheduled announce** ("unreachable", above). A
   production restart adds the restored copies at that same moment. Measure it on the Jetson with a cold start, and if
   it holds, announce again on `listen_succeeded` for every copy added since the rebind.
3. Promise 7 with the P0 resume team's app change and this engine together: expected PASS (their app no longer
   pauses on Back; this engine resumes the copies other paths still pause).
4. The restored copy's adopted path (round 9's NIT, `Entry.adopted_to` isn't in the meta).

## Round 11 (day 29 P0): two adds of one copy at once

The copy-rank fix team, 2026-12-02, on 3623bf1 (the brief's SHA; `origin/main` was the
same). The app half and the measured evidence are in GET-AND-PLAY.md "Day 29 P0: the warm that took the press's copy".

**The symptom (production, engine r10-3623bf1, 20:56 UTC):** greedy's warm of a copy and a press's Play add of the
same copy reached the engine 4 ms apart. The engine kept the warm. The press's add was answered "Ok.", and the app
logged no "opening engine add failed" line. The app's `PENDING_WAIT` rescue moved the add to qBittorrent 20 s later
("never listed a Play add … not listed"). By then the warm held the swarm's peers, and the press died at metadata.

**The mechanism (checked against the code and the test):** `Engine.add` looked for a held torrent before
`ses.add_torrent` and outside `self.lock`. Both adds passed that look. libtorrent 2.0.11 gave the second add the first
one's handle without raising, and the locked block then skipped the second add's entry (`if key not in
self.entries`). The API answers "Ok." whenever `add` returns a key. The brief's step 4 said the engine refused the
press's add, but a refusal would have been a 400 and the app would have fallen back at once. Only an add that comes
after the first one's entry exists was refused.

**The change (`Engine.add`):** the look for a held torrent and `ses.add_torrent` now run together under `self.lock`
(an RLock). Other session calls already run under it (`remove`, the hand-over's release), so there's no new lock
order. The second add of a copy at the same moment now waits for the first one's entry and is refused like any later
add: "a warm holds this torrent", or "this torrent is held" when the second is the warm. A plain repeat of a Play add
over a Play add still answers its key, as before.

- Round 1 put a second look after the session's add instead. The merge desk's review (#336, MAJOR) found that it
  covered one order only. When the warm's `add_torrent` ran first (with its flags: upload mode, not sequential) but
  the Play add took the lock first, the Play entry was built on the warm's handle. `_shape` lifts upload mode only for
  warms, so that press would download nothing. Round 3 replaced the second look with the lock.

**Test:** `tests/test_opening_engine_r11.py`, deterministic interleavings on real libtorrent: both add orders (warm
first, Play first), times both lock orders. A session proxy holds the first add inside `add_torrent` until the
second add either reaches the session (it takes the lock after the first) or runs to its end (it takes the lock
first), with a 2 s cap, because the lock now keeps the second waiting. The assertions:
- the second add is refused with the right message;
- the first add's entry is its own;
- a Play entry never sits on an upload-mode handle.

| Head | Result |
|---|---|
| 3623bf1 | all 4 cases fail with `DID NOT RAISE` |
| Round 2's b7ae1eb | the 2 "second takes the lock first" cases fail (`the second add was not refused`) |
| Now | all 4 pass |

**Ships with:** the engine image (the app half needs no engine change). With the app half alone, a press no longer
races its own account's warm. This round covers any remaining case, such as a warm whose start began before another
account's press of the same copy: that press now goes to qBittorrent at once, not after 20 s.

## Day 30: a DHT that starts warm

The Riptide × Bitmagnet team, 2026-12-03, on production's app 6bff553a. The owner asked whether Riptide could be
"persistent or like working in tandem with bitmagnets dht indexer". The Bitmagnet half is in
[LOCAL-INDEX.md "Day 30: what Bitmagnet knows about a copy's swarm"](LOCAL-INDEX.md). Evidence:
`~/.local/state/clearstream/riptide-bitmagnet-d30/`.

**The premise, confirmed.** Nothing saved libtorrent's DHT between runs (no `save_state`, `session_params` or
`dht_state` anywhere in `opening_engine/`). It's worse than the brief guessed: the routing table is lost on every
**tunnel change** too.
- libtorrent 2.0.11 keeps a routing table per listen socket. The kill switch's `rebind` sets `listen_interfaces` to ""
  and back, which closes the sockets.
- On loopback, in the engine's own image (`dht_probe.py`): 8-9 nodes before a re-bind, 0 at 0.1-5 s after, and 1 at
  10 s.

**Production's DHT after a restart** (the engine's log, read-only: `docker logs --tail 3000` and the two deploy logs
before it, 232 metadata lines from 11-29 to 12-03):

| Restart (UTC) | DHT nodes at the first press | Its metadata |
|---|---|---|
| 12-02 11:41 (the server's reboot; qBittorrent was still refusing connections) | **5**, 48 min later | 0.6 s (7 of 10 trackers answered) |
| 12-02 20:42 (r10 deploy) | 102, 8.7 min later; 214 at 9.2 min | 3.4 s |
| 12-03 02:13 (r11 deploy) | 187, 8.9 min later | 2.0 s |
| Warm (any press later in a run) | 320-369 | median 1.5-1.9 s |

During the tunnel storm of 11-29 14:44-15:02 (186 re-binds), the engine logged 0 DHT nodes.

**Does a cold DHT slow the first press? Not measurably today.** Metadata time by DHT size, over the 232 presses:
- under 250 nodes: 8 presses, median about 2 s;
- 250-330: 64 presses, 1.5 s;
- over 330: 160 presses, 1.9 s.

No press had 0 trackers answering. The curated trackers (9 of 10 answer) find the peers and the metadata, so the DHT is
the fallback for when they don't: a tracker outage, a copy the trackers don't know, or a run whose DHT never
bootstrapped (12-02 11:41). The sandbox can't measure the ramp itself (its network has no route out), so the change
also logs it in production (below).

**The change** (`opening_engine/dhtstate.py`; `Engine._dht_keep`, `_dht_seed`, `_tick`, `_alert`, `shutdown`):
- Every 300 s (`SAVE_EVERY`) and at shutdown, the table's nodes are written to `state/dht.json`: at most 256, as
  `{"v": 1, "nodes": [[ip, port], ...]}`, 0600, written whole and renamed. A re-bind keeps them in memory first.
- A smaller table never replaces a bigger list unless it holds at least 16 nodes (`worth_saving`), so a cold start
  like 12-02 11:41 (5 nodes) can't wipe a warm list.
- Each `listen_succeeded_alert` (the start, every tunnel change) adds the known nodes back with
  `session.add_dht_node`. They only add to the four routers, never replace them. A missing, corrupt or foreign file
  starts the DHT from the routers, as before, and is logged by exception type only.
- Two log lines measure the warm-up: `dht: N nodes 30 s after the tunnel came up (M known from before)`, and the same
  at 120 s. After the first production restart they show the cold-vs-warm difference this team couldn't measure in a
  sandbox. Read them in `docker logs --tail 50 clearstream-engine`.
- `CLEARSTREAM_ENGINE_DHT_STATE=0` turns it off; the default is on.
- **The desk's review of #359** (fixed on the branch):
  - `load` reads at most 64 KiB (`MAX_FILE`; 256 nodes take about 13 KB) and treats any exception as "no file": a
    file of deep nesting raised `RecursionError` out of `Engine.__init__`, a crash loop.
  - `shutdown` writes `dht.json` after the copies' resume data, so a stalled disk delays the DHT's file, never the
    resume data, before the 30 s `stop_grace_period`.
  - No node is a LAN, loopback, link-local, multicast, unspecified or reserved address (10/8, 172.16/12, 192.168/16,
    100.64/10, fc00::/7; v4-mapped v6 unwrapped), from the file or the table, and a host is always an IP string
    (`_node`; `ALLOW_LOCAL` lets the tests' loopback DHT through). The socket is tun0's, so this is defence in depth.
  - The table's nodes top up the known list (`merge`: the table's first, then the known ones it lacks, at most 256)
    instead of replacing it, so a rebind's few router nodes never push out the warm list.
  - The known nodes are added once per rebind (`DHT_SEED_ONCE`), not once per socket's `listen_succeeded_alert`.
  - Left as is: `dhtstate.save` and `Engine._write_whole` are two copies of one helper.
- **Why `add_dht_node`, not `session_params`:** a new session built from `read_session_params` with the saved DHT state
  had 0 nodes after 10 s on loopback. The same nodes given to `add_dht_node` gave 12 nodes within 0.5 s, both after a
  re-bind and in a new session (`dht_probe.py`).
- **Privacy:** the file holds DHT nodes' addresses (strangers on the internet): no info-hash, no account and no time.
  It stays in the engine's state folder, and no API serves it. Bucket placement follows the engine's own node id, not
  what was looked up.

**Tests** (`tests/test_opening_engine_dht_state.py`, 12, and 3 from the desk's review; the real engine on a loopback DHT of 8 libtorrent sessions):

| Test | Base 6bff553a | Now |
|---|---|---|
| a restarted engine's DHT starts with the nodes it knew | fails: "not within 20 s: the restarted engine's DHT has the saved nodes back" (0 nodes) | passes |
| a tunnel change keeps the DHT's nodes | fails: "not within 20 s: the re-bound socket's DHT has the known nodes back" (0 nodes) | passes |
| with the switch off nothing is saved or added (guard) | fails: no `dht_state` setting | passes |
| 9 pure tests: compact v4/v6 decoding, a 0600 round trip, corrupt or foreign files start clean (5 cases), bad entries skipped, a cold table never replaces a warm list | pass (pure guards) | pass |

- libtorrent 2.0.11 runs no DHT on a socket listening on the device `lo`, only on `127.0.0.1` (5 variants probed), so
  the test's engine listens on `127.0.0.1:0`. Production listens on `tun0`, which has the DHT (320-369 nodes in its
  log).
- The test also relaxes the DHT's IP rules (one node per /24 per bucket, no loopback) for loopback only. Production
  keeps libtorrent's defaults.

**Not done:**
- Bitmagnet's own DHT node (3334/udp, in the same namespace) as a bootstrap node for the engine. It answers
  `find_node` with a crawler's large table, but trying it needs a probe inside production's namespace, which this team
  may not run.
- The node id isn't kept. Each restart takes a new one, as before.

## Day 30: Riptide round 6, the pack episode's held first piece

The Riptide round-6 team, 2026-12-03 20:17-21:00 UTC, read on c4c0a285 (production's app; the local
`origin/main`) with the engine image `clearstream-engine:c50c53634272`'s libtorrent 2.0.11.
Evidence: `~/.local/state/clearstream/riptide-r6/` (`probe1-5.txt`, `probes/`, the engine log's tail).

**The symptom** (round 5's re-measure, `~/.local/state/clearstream/getplay-3e9e680/REPORT.md` "The slow episodes"):
in 6 of the 8 episode presses over 30 s, the episode file's first piece was the opening's last missing piece for
21-45 s while the copy ran at 2-21 MB/s. **The hypothesis:** in a season pack that piece straddles the previous
(unselected) file and so misses the deadline or the priority.

**The hypothesis doesn't hold.**
- **The engine places the pieces by the file's offset.** `plan.Span.pieces`, `plan.opening` (the head and the tail
  guess) and `lease.wanted` all compute `(offset + byte) // piece_length`, so a file that starts mid-piece gets its
  shared first piece, and its shared last piece, as deadline pieces. The "head pieces" count is by offset too.
- **libtorrent keeps a shared piece wanted** (`probes/prio.py`, real libtorrent in the engine's image): files at
  priority 0, 4, 0 make the shared pieces priority 4 (the higher file's), never 0. `set_piece_deadline` raises them to
  7, and setting the neighbours to 0 again leaves them there.
- **The rig doesn't reproduce it** (`tests/engine_swarm.py`'s loopback swarm, the real `Engine`): with a 3-file pack
  where the episode starts half a piece into its first piece, against the same pack aligned, through a Play add and a
  pick warm adopted before its metadata, the episode's first piece came in 1.6-3.0 s and the whole opening by 4.1 s in
  every run (`probe3.txt`, 12 runs with a 24 KiB/s peer beside a 4 MiB/s seed). Straddled and aligned were the same.
  A pick warm focused and then adopted took 1.5-1.7 s in 6 runs with one seed (`probe1.txt`).
- The engine's log has no per-piece lines (it logs metadata, errors and restarts), so production can't say which
  pieces were asked for, or when.

**What the evidence does show** (none of it shown to cause 21-45 s):
1. **Every first copy in round 5 ran without the warm's head start.** The engine's metadata lines against the
   app's `play add steps`: in all 36 presses (films too) the warm was adopted 0.5-10.4 s *before* it had its
   metadata. The driver presses right after it opens the sheet, so the greedy layer prefetched nothing, and every copy
   was a magnet fetched at the press.
2. **An adopted warm is never sequential.** A warm is added with `play: false`, and `adopt_warm` sets neither
   `sequential_download` nor `entry.play` (so there's no engine guess window on metadata either). A Play add is
   sequential. So in round 5, 33 of 34 first copies fetched by rarest-first behind the deadlines.
3. **A pack's selection takes the opening's top priority away.** libtorrent applies a file priority on its disk
   thread and then recomputes every piece's priority from the files. A deadline piece set before that completes drops
   from 7 to 4. `plan.Deadlines.diff` sends a deadline only once (or earlier), so the engine never raises it again. In
   the rig, 2-5 of 8 pack runs per variant showed opening pieces back at 4.
4. **Production's engine runs libtorrent's default request settings** (`CLEARSTREAM_ENGINE_GREEDY` isn't set:
   `request_queue_time` 3 s, `strict_end_game_mode` on).

**The rig's numbers for items 2 and 3** (`probe5.txt`: 4 seeds at 1.5 MiB/s each, a 64 MiB episode in 512 KiB pieces,
a 4 MiB opening plus the tail guess, the warm adopted before its metadata, 8 runs each, every run counted):

| Variant | Opening in, median (range) | Share of the file in by then |
|---|---|---|
| Film, adopted warm | 6.0 s (5.0-11.1) | 20 % |
| Pack episode, adopted warm (today) | 7.5 s (5.0-12.6) | 22 % |
| + the opening raised back to 7 | 7.3 s (4.5-8.5) | 21.5 % |
| + sequential, and raised back to 7 | **4.8 s** (3.5-9.1) | 15 % |

Sequential download saves about 2.7 s here. Re-raising the priority alone saves nothing measurable. Neither explains
a 21-45 s hold.

**A kit trap found on the way:** the engine's session refuses a second connection from one IP (libtorrent's
default), and every loopback seeder is 127.0.0.1. So a rig with several `Seeder`s connects only the first one that
dials. The first probe's "slow peer holds the first piece for 34-50 s" (9 of 18 runs) was runs where only the slow
seed got in (`probe2.txt`'s peer lists). The later probes set `allow_multiple_connections_per_ip` on the engine for
the test only.

### Round 2: the change (the lead's decision: items 1-3 of the investigation as one engine change)

1. **The held opening piece, logged once** (`opening_engine/held.py`; `Engine._holds`, `_log_held`, called from
   `_refresh`). For each focus window, the lowest missing piece of its opening (`plan.opening`) is timed. When one
   has been the first missing piece for `HELD_LOG_S` (10 s) while the copy downloads (`download_rate > 0`, and not a
   warm), one INFO line, once per piece:

   ```
   held opening piece 0d1e2f3a: piece=12 file=1 offset_mod=32768 piece_length=65536 held_s=21.3 priority=4
   deadline=overdue:19.5s blocks=none:1,requested:2,writing:1,finished:1 holders_kBps=[24] copy_kBps=6100 peers=2
   sequential=false adopted_warm=true
   ```

   - `offset_mod` is the file's `offset % piece_length` (not 0: its first piece is shared with the file before it).
   - `deadline` is `none`, `set`, or `overdue:Ns`.
   - `blocks` comes from `get_download_queue()` (`not-started`: no block in flight).
   - `holders_kBps` is the download rate of each peer one of its requested blocks waits on. Only rates are logged,
     never an address.
   - The bookkeeping runs under the entry's lock (`focus` refreshes from the API's thread too). The three libtorrent
     reads (`get_download_queue`, `get_peer_info`, `piece_priority`) happen only when a line is due. An adopt clears
     the warm's holds, so a held piece is timed from the press, never from the warm's time on the sheet (the desk's
     review); a restart adds a Play copy, an adopted warm too, back as sequential (meta `play`).
2. **An adopted warm is a Play copy** (`adopt_warm`): `sequential_download` and `entry.play = True`, saved in its
   meta. `_swap` sets sequential for every Play copy, since an adopted warm's resume data may predate the flag. An
   adopted pick warm also sets `told`, so the engine doesn't guess the largest file (another episode of the pack)
   before the app's focus names the episode. A film warm adopted before its metadata now gets the engine's own guess
   on metadata, as a Play add does. A warm that's never adopted is unchanged: not sequential, `play` false.
3. **Deadline pieces go back to priority 7** (`Engine._raise`, every refresh): a missing piece with a deadline whose
   priority is above 0 and below 7 is raised again. A piece at 0 stays there: its file is unwanted, and libtorrent
   dropped its deadline.

**The kit** (`tests/engine_swarm.py`): `Running` sets `allow_multiple_connections_per_ip` on the engine's session for
tests, kept through later settings applies. `Running.connected(key, *seeders)` dials each seeder and fails unless all
of them are peers. Tests that use it give the seeders no tracker, so every connection is one the engine dialled and
shows the seeder's listen port.

**Tests** (`tests/test_opening_engine_riptide_r6.py`, 12; real libtorrent 2.0.11 on loopback for 7 of them):

| Test | Base c4c0a285 | Now |
|---|---|---|
| an adopted warm fills its episode in order behind the opening (focused, then adopted) | fails: "107 pieces in, only the first 0 contiguous" | passes |
| the same, adopted before its metadata, then selected (round 5's path) | fails: "103 pieces in, only the first 17 contiguous" | passes |
| the opening is back at priority 7 after the select | fails: "the opening at 7: [4, 4, …]" | passes |
| the same after the adopt's `prioritize_files` | fails: "the opening at 7: [4, 4, …]" | passes |
| a held opening piece is logged once, with numbers only | fails: no line within 30 s | passes |
| the kit connects every loopback seeder | fails: "every seeder connected … peers []" | passes |
| a warm never adopted stays out of Play's order (guard) | passes | passes |
| 5 pure tests of the line's parts: due once after 10 s while downloading, not while stalled, the lowest missing piece, the blocks by state, the line's exact text without an address | pass | pass |

The in-order test's first base run (focused, then adopted) had the episode's own first piece, which was straddled and
had a deadline, still missing with 107 of its pieces in. That is round 5's symptom. A probe of the same path with the
seeder joining 1.5 s after the adopt brought that piece in 1.0 s in 6 of 6 runs, both straddled and aligned
(`probe6-base.txt`). So it's a timing case, not a mechanism shown. The probe did show the adopt drops the opening from
7 to 4 in 6 of 6 base runs, and that it stays at 7 with the change (`probe6-mine.txt`).

**Validation** (2026-12-03 21:04-21:45 UTC; evidence in `~/.local/state/clearstream/riptide-r6/`):
- **The engine suite on the Jetson** (`scripts/ci/jetson-pytest.sh`, all 21 `tests/test_*engine*.py` files, CI's
  image with the pinned libtorrent): 306 passed, 20 xfailed, 0 failed (`jetson-engine-suite-2.txt`).
  - The first run had 1 failure: `test_opening_engine_priority_intent.py`'s fake handle had no `set_flags`, which the
    adopt now calls. The fake now takes libtorrent's `set_flags(flags[, mask])`.
- **The engine image:** `clearstream-engine:riptide-r6-aab252ae` (`scripts/ci/build-engine-image.sh --tag`), image
  `sha256:34a023c77cc5`.
- **The family-promise gate on the merge result:** production's app `clearstream-nas:release-c4c0a28` (the same image
  ID production runs) with this engine. Every run is counted:

| Run | Promises | Press → first frame (promise 2) |
|---|---|---|
| All three flags on (`--deadline-engine`, GREEDY, RACE) | 8 kept, 0 broken; promise 2's two late checks not run (they need the fake qBittorrent, which `--deadline-engine` replaces) | 5.44 s |
| Flags off | 8 kept, 0 broken, 0 not checked (3 checks taken above load 8) | 4.09 s |
| `--only 2 --slow-catalog 25`, flags on | kept, plus the same two late checks not run; WARN first key → frame 37.3 s | 7.90 s |
| `--only 2 --slow-catalog 25`, flags off | kept; WARN first key → frame 35.0 s (at load 14) | 5.34 s |
| Control: the same slow-catalog flags-on gate with production's engine `c50c53634272` | kept, the same two not run; WARN 39.0 s | 9.69 s |

The slow-catalog WARN is the catalog's 27.5 s search answer that the gate injects. It's the same with production's
engine and with the flags off, so it isn't this change. Each run's `up.log` names its engine image.

**Next, ranked:**
1. **The next re-measure reads the new line** (`docker logs clearstream-engine | grep "held opening piece"`) for every
   press over 30 s, and compares episode times against round 5.
2. **The driver presses before the warm has its metadata** in 36 of 36 presses, so round 5 measured Get & play with
   greedy's prefetch effectively off. A family member reads the sheet first. A re-measure arm that waits until the
   warm has its metadata (or 10 s on the sheet) would measure what members get.
3. **Measure `CLEARSTREAM_ENGINE_GREEDY=1`** on production's next re-measure (shorter request queues, no strict end
   game), since libtorrent's time-critical requests stop at a fastest peer's 2 s queue.

### Regression check (2026-12-04 00:00-01:00 UTC): does the sequential adopt slow a whole download?

**The question:** CI 4125 (job 4437, PR head 9efd47a7, which contains #372) failed once in
`tests/test_engine_contract.py::test_an_adopted_warm_is_an_ordinary_listed_copy_in_the_save_path[engine]` with
"not within 60 s: the download" (61.6 s) and passed alone. Does #372's sequential adopt slow a whole-file download?
Evidence: `~/.local/state/clearstream/riptide-r6/regress/`; read on 5f9a9bda (the local
`origin/main`, with #372 and #374).

**The answer: no slowdown, and the stall didn't reproduce.**

| Run (Jetson, CI's image) | Failures | The test's time |
|---|---|---|
| The test alone, `--repeat 10 -n 4`, at 5f9a9bda | 0 of 10 | ~5 s |
| The whole contract file, `--repeat 10 -n 4`, at 5f9a9bda | 0 of 10 rounds | median 5.60 s (5.08-5.61) |
| The same with #372's adopt change reverted (no `sequential_download`, no `entry.play`) | 2 of 10 rounds, both in another test (`test_file_priorities_round_trip…`, a getter lag; KNOWN-FLAKES.md) | median 5.55 s (4.61-5.62) |
| The contract's own scenario timed (add → metadata → adopt → whole), `-n 4`, 80 runs, at 5f9a9bda | 0 over 15 s | all under the 75 s cap |
| The same at `-n 6`, 120 runs, beside a CI job (load 4) | 0 over 15 s | median 7.09 s, max 12.09 s (add to whole) |

- **Sequential download doesn't slow a full download here.** A Play copy fetches the same pieces in a different
  order, so the time is the swarm's: 5.60 s against 5.55 s on a 1.5 MiB pack at 512 KiB/s.
- **A 60 s stall isn't slowness.** 61.6 s for a 3 s download means the copy stopped getting data, and 60 s is
  libtorrent's `min_reconnect_time` for dialling a peer it was connected to.
- **Ruled out:** a warm that finishes while `adopt_warm` checks it. Its `is_finished` check is synchronous and its
  `prioritize_files` is applied later, so the warm could finish and drop its seed in between, missing the fresh-handle
  path. Forced (the adopt sees "not finished" on a finished warm whose seed had gone), the download still finished in
  9.1 s. Seen normally: 9.3 s.
- **In 400 CI job logs (from 12-01)** this test failed once: 1 of 13 pytest jobs since #372, 0 of 170 before. One
  event isn't enough to say (p ≈ 0.07), and the Jetson didn't reproduce it in 330 runs.

**Production:** no change. A copy doesn't finish later. A warm that's never adopted is still non-sequential with
`play` false, so warms don't hog (`test_a_warm_never_adopted_stays_out_of_plays_order`). Only the press's own copy is
sequential, as every Play add has been since phase 2.

**"Sequential for the head, then rarest-first"** isn't proposed: no slowdown was measured that it would fix, and the
deadlines already place the opening and the window ahead of playback.

**Changed (tests only, nothing weakened):**
- `tests/engine_swarm.py` `copy_facts(engine, key)`: a copy's missing pieces, state, finished, peers, seeds,
  connections, rate, flags, file priorities, warm/fresh/adopted, deadlines and each peer's port, rate and queue, plus
  `net_facts`.
- The contract's `Real.finish` appends it to "not within 60 s: the download", so the next failure says whether the
  swarm went quiet or the copy stopped asking.
- Guard: `test_the_kit_s_download_timeout_message_says_what_the_copy_looked_like` (the helper runs only when a test
  has already failed, so a broken helper would hide the evidence).
- Validation: Jetson, `test_opening_engine_riptide_r6.py` and `test_engine_contract.py`: 67 passed, 20 xfailed,
  0 failed. ruff is clean.

### Riptide Neon Slice 1 (2026-12-07): opening focus gate, fast-opening defaults, pre-probe staging, and `priority=0` recovery

**What production data showed (`getplay-3e9e680`, 36 presses + live `clearstream-engine` `held opening piece` logs):**
- **89% of Get & play wait** was the opening download itself (`bytes_s → ready_s`: median 17.35 s, movies 16.1 s,
  pack episodes 23.1 s, p90 41.5 s), while lookup (0.14 s), add (0.04 s), metadata (2.10 s), and HLS start (0.41 s)
  were already fast.
- **6.02× median bandwidth waste** (`got_bytes / need_bytes` at `ready_s`; p75 9.11×, p90 29.3×, max 31.8×): fast
  swarms at 7–19 MB/s downloaded 50–763 MB of later pieces before finishing an 8–24 MB opening.
- **Root causes in libtorrent 2.0.11:**
  1. **No end-game mode on opening pieces while priority-4 pieces exist:** fast peers refill their request queue
     (`request_queue_time=3`) with priority-4 pieces on every `incoming_piece`, so slow peers (3–24 kB/s) hold the
     last blocks of piece 0 for 10–45 s (`a325d0f3`: 253/256 blocks finished, `holders_kBps=[3]`, `copy_kBps=2819`;
     `1f3ba2fe`: `none:171, requested:1`, `holders_kBps=[8]`, `copy_kBps=1984`). Enabling `CLEARSTREAM_ENGINE_GREEDY=1`
     alone does not trigger end-game while priority-4 pieces remain.
  2. **Why Day 28's `gate0` stalled continuation:** libtorrent's default `close_redundant_connections=True` +
     `min_reconnect_time=60` disconnected all seeders on `torrent_finished_alert` and waited 60 s to re-dial them.
     Setting `close_redundant_connections=False` + `min_reconnect_time=5` and lifting the gate immediately on
     `torrent_finished_alert` preserves all peers with zero post-lift stall.
  3. **`priority=0` held-piece race (`7e460ea6`):** `_refresh` read lagging `get_file_priorities()` instead of
     `priority_intent`, and `_raise` skipped `prios[p] == 0` even when `p` belonged to a wanted file whose async
     recompute had zeroed `p` and dropped its deadline.
  4. **Pre-probe 24 MiB over-focus:** 14/36 presses stayed at `need=24 MiB` before `ffprobe` completed (`probe_ready`
     needs only 6 MiB + index).

**Changed (`opening_engine/plan.py`, `opening_engine/engine.py`; API v1 unchanged):**
1. **Opening focus gate (`plan.gate_pieces`, `Engine._refresh`, `_ungate`, `_alert`):** while a Play copy (`entry.play`,
   not a warm, not yet playing, not paused, not in handover) still needs opening/index pieces and has wanted pieces
   beyond them, hold non-opening pieces at priority 0 so libtorrent enters true end-game mode on the opening.
   - `TICK_GATED = 0.1 s` while gated (returns to 0.5 s once ungated); safety cap `GATE_MAX_S = 25.0 s` prevents
     starvation on incomplete swarms.
   - Immediate lift on `torrent_finished_alert` without setting `completion_on` or saving gated resume data;
     `pause(stop=True)`, `_readd()`, `release()`, and `shutdown()` all ungate first.
   - Preserves intended pack file selections via `priority_intent` / `gate_file_prios` snapshot across `_ungate()`,
     `info()` (never reports false `progress=1.0` or `stalledUP` while gated), and `files()`.
2. **Always-on `FAST_OPENING` session defaults (`Engine._settings`):** `close_redundant_connections=False`,
   `strict_end_game_mode=False`, `prioritize_partial_pieces=True`, `whole_pieces_threshold=2`, `request_queue_time=1`,
   `request_timeout=10`, `piece_timeout=5`, `min_reconnect_time=5`, `connection_speed=100`, `torrent_connect_boost=100`,
   `smooth_connects=False`, `max_out_request_queue=1500`, `max_queued_disk_bytes=4 MiB`. `GREEDY` extends `FAST_OPENING`
   with `peer_timeout=30`.
3. **Two-stage pre-probe gating (`plan.Focus.bitrate_known`, `plan.gate_pieces`):** before the app sends a positive
   probed `bitrate`, focuses `min(need, 8 MiB) + index` first so `ffprobe` completes 3× sooner without spray, then
   widens seamlessly to full `need` (or lifts immediately once `ffprobe` drops `need` to 8 MiB).
4. **`priority=0` recovery (`Engine._refresh`, `Engine._raise`):** uses accepted `priority_intent` / `gate_file_prios`
   for `unwanted`, and re-issues `set_piece_deadline(p, 0)` when a missing deadline piece in a wanted file (`allowed`)
   drops to priority 0.

**Before vs. after on the real `opening_engine.Engine` (libtorrent 2.0.11, `--network=none`, 4×1 MiB/s + 12×8 KiB/s):**

| Scenario | Baseline (`339b57d7`) | Neon Slice 1 | Speedup | Waste (Base → Neon) | Post-lift continuation |
|---|---:|---:|---:|---:|---|
| 4 MiB film (128 MiB, end-moov) | 19.54 / 28.34 s (avg **23.94 s**) | 5.53 / 5.01 s (avg **5.27 s**) | **4.5×** | 4.00–4.67× → **1.00×** | 16/16 peers, 0 false done |
| 8 MiB film (256 MiB, end-moov) | 19.05 / 26.03 s (avg **22.54 s**) | 7.12 / 7.41 s (avg **7.27 s**) | **3.1×** | 2.50–4.50× → **1.00×** | 16/16 peers, **3.38 MiB/s** (+33.8 MiB/10 s) |
| 8 MiB straddled pack (E02 only) | 19.43 / 12.53 s (avg **15.98 s**) | 8.04 / 9.54 s (avg **8.79 s**) | **1.8×** | 1.33–2.33× → **1.00×** | 16→17 peers, **4.01 MiB/s** (+40.1 MiB/10 s), **0 unselected leak** |
| Pre-probe 24 MiB → 8 MiB (4 MiB) | 20.76 / 16.35 s (avg **18.56 s**) | 6.82 / 5.33 s (avg **6.08 s**) | **3.1×** | 3.33–4.00× → **1.00×** | 16/16 peers, probe at 5.0–6.5 s (vs 16.1–20.5 s) |

**Tests & validation:**
- `tests/test_opening_engine_neon_speed.py` (12 tests: 5 pure unit/regression tests including `7e460ea6` and
  staggered-deadline preservation, 7 real libtorrent 2.0.11 loopback tests covering uneven-swarm gating + full
  continuation, straddled pack preservation, `GATE_MAX_S` safety cap, ungate-before-pause, stale
  `torrent_finished_alert` after gate lift, resume-data `piece_priorities` stripping & corrupted-resume recovery,
  transient post-ungate `info()` guard + pack progress isolation, and in-place pre-probe Stage 1 → Stage 2 transition).
- **Round 2 review hardening:**
  - `torrent_finished_alert`: verifies all wanted non-pad pieces (`_wanted_pieces`) are present under `entry.lock`
    even when `not entry.gated` (ignoring stale alerts queued before a gate lift), and transitions pre-probe Stage 1
    → Stage 2 in place without bouncing through `_ungate()`.
  - Resume-data safety: `save_resume_data_alert` strips `piece_priorities` for non-warm copies while keeping intended
    `file_priorities`; `_adopt()` and `_swap()` clear `atp.piece_priorities = []`; `_refresh()` skips gating while
    `entry.fresh` is pending and `_fresh()` ungates defensively.
  - `info()` & `files()` atomicity: snapshots `gated`, `completion_on`, `status()`, and `_intended_file_prios()` under
    `entry.lock`; keeps `done=False` and `size=intended_wanted` across any transient post-ungate `total_wanted` lag;
    computes wanted progress from wanted non-pad files (`file_progress`, skipping BEP-47 `flag_pad_file`) so an
    already-downloaded pack episode cannot inflate another episode's progress.
  - `_raise()` skips pieces just given a deadline in `sets` and re-issues remaining ms (`max(0, int((when-now)*1000))`)
    so staggered read-ahead deadlines are never clobbered to `0 ms`.
- **Round 3 (CI 4552 & review nits):**
  - Kept `files()` lock-free so a handle swap's dead-handle retry (`test_opening_engine_r6.py`) never blocks on
    `entry.lock`, while `_intended_file_prios()` snapshots local refs; `set_file_priority()` builds on
    `_intended_file_prios()` when metadata is present.
  - Single-bound `params = alert.params` in `save_resume_data_alert`, moved `entry.completion_on` assignment inside
    `with entry.lock:` in `torrent_finished_alert`, and returned the snapshotted `completion_on` in `info()`.
  - Hardened `test_info_never_reports_false_done_across_ungate_or_inflates_pack_progress` to close the file-0 seeder
    and wait for `[0, 4]` disk-thread application before focusing with `quiet_tick`.
- Jetson CI runner (`scripts/ci/jetson-pytest.sh`):
  - `--repeat 10` on both CI 4552 tests (`test_opening_engine_r6.py::test_the_press_s_calls_never_answer_500_while_its_copy_s_handle_is_swapped`
    and `test_opening_engine_neon_speed.py::test_info_never_reports_false_done_across_ungate_or_inflates_pack_progress`):
    **10/10 rounds passed, 0 failed**.
  - Full 22-file engine + router + policy suite (`test_opening_engine*.py`, `test_engine_contract.py`,
    `test_engine_router.py`, `test_d28_greedy_engine.py`, `test_d28_race_engine.py`, `test_platform_timing.py`,
    `test_platform_privacy_caches.py`, `test_ci_testmap.py`): **355 passed, 20 xfailed, 0 failed**. `ruff check`: **0 errors**.

### Streaming Slice C (2026-12-07): Handover, Lookahead, Warm-Adoption & Two-Tier MKV Seeking Hardening

Hardens the opening engine handover state machine, lookahead scheduler, warm adoption, and growing-file MKV seeking (`P0-3`–`P0-6`, `P1-1`–`P1-4`; API v1 backwards-compatible, strict lock order `_alerts_lock` → `self.lock` → `entry.lock`, `files()` kept lock-free):

- **Handover loop & `recheck` hardening (`P0-3`, `P0-5`, `opening_engine/engine.py`, `handover.py`, `adopt.py`):**
  - Clear `entry.completion_on = 0` when `set_file_priority()` turns on an incomplete file (`>0`), when `adopt_warm()` clears `entry.warm`, and when `release()` reports `wanted_done=False` (`how is None`); guard `torrent_finished_alert` with `has_metadata`, non-empty `wanted_pcs`, `not missing_wanted`, and `total_wanted > 0 and total_wanted_done >= total_wanted`.
  - Pass `useDownloadPath=false` on handover/retire `q.add()` calls (preventing `Session\TempPath=/downloads/temp` from hiding existing files); poll for `checking*` transition instead of blind `sleep(1.0)` and skip re-issuing `/recheck` on retries already `checking*` or done; preserve `sequentialDownload` + `firstLastPiecePrio` on `adopt.retire()`.
  - Record concurrent `set_file_priority()` updates arriving during an in-flight handover (`entry.handover_prios`) and forward them to qBittorrent (with `handover.qbit_ids` pad-file mapping + `start`) atomically before dropping the engine entry.
  - Check `event.wait(10)` in `release()` (deferring handover on flush timeout instead of proceeding to `skip_checking=true`), guard `all([]) == True` / `0 >= 0`, and hold `self.lock` around `_forget(key)` on cancel.
- **Post-handover 404 fallback (`P0-4`, `app/engine.py`):**
  - `EngineRouter._read()` and `set_file_priority()` catch 404 from `opening_engine` (during the gap before `torrents()` refreshes `_held`), invalidate `_held`, and fall back seamlessly to qBittorrent without killing active `Gate._stream` readers.
- **Engine-side warm-adoption P0s (`P0-6`, `opening_engine/engine.py`):**
  - Adopting a season-pack `pick` warm before `warm.file` is named zeros piece priorities (`prioritize_pieces([0]*n)`) and file priorities (`[0]*n`) before unsetting `upload_mode` so unselected episodes never leak.
  - `_fresh()` and `_swap()` clear `atp.piece_priorities = []` so warm `[4..0]` maps in resume data never freeze an adopted copy past its opening; `_fresh()` redials remembered `_dialled` peers via `_announce()`.
- **Lookahead, paused-reader heartbeat & multi-viewer isolation (`P1-1`, `P1-2`, `P1-3`, `opening_engine/plan.py`, `engine.py`, `app/partial.py`):**
  - `in_opening()` evaluates actual `focus.position < focus.need` (eliminating 40 Mbps 4K dead-reckoning thrash at `t = 1.68 s`); `index=None` appends the 2-piece tail guess while `index=[]` means known no tail needed; unprobed `partial.opening()` focuses `MIN_START_BYTES` (`8 MiB`) instead of `READY_BYTES` (`24 MiB`).
  - `Focus.at(now)` caps dead-reckoning at `MAX_DRIFT_SECONDS = 10.0 s`, and `Gate._serve` runs a `HEARTBEAT_EVERY = 30.0 s` keepalive while blocked in `writer.drain()` (`SIGSTOP`ped `ffmpeg`) so lookahead deadlines stay anchored and `PLAYING_STALE = 120 s` never fires mid-session.
  - `_refresh()` reverts `piece_priority` from `7 → 4` on wanted pieces whose deadlines are reset; mid-file seeks (`position >= need`) no longer schedule `[0, need)` at `0 ms`; `Gate` tracks per-connection cursors (`_readers`), ignores short probe/EOF Range requests (`< 256 KiB`) beside an active sequential reader, and passes merged `positions` for concurrent viewers.
- **Two-tier MKV `Cues` & `SeekHead` seeking (`P1-4`, `app/partial.py`, `opening_engine/plan.py`):**
  - `_mkv_walk()` returns `None` (not `[]`) on `OSError` (same in `avi_ranges`), adds `mkv_hint()` for missing tail required elements beyond 2 pieces, keeps `_CUES` out of `required_index` / `opening()` / `gate_pieces()` (zero `0:00` Play slowdown), and sends `_CUES` via `seek_index` so `opening_engine` fetches `Cues` immediately after the opening completes.
- **Validation (`scripts/ci/jetson-pytest.sh`, real `libtorrent 2.0.11.0`):**
  - **Round 2 review hardening:** restrict active data-recheck matching to `DATA_CHECKING_STATES` (`checkingDL`/`checkingUP`), wait out `checkingResumeData` and never skip `filePrio` + `/recheck` on fresh adds; atomically re-check `completion_on`, snapshot `prios`, clear stale `handover_prios`, attach `claim`, and bind `entry.job` under `entry.lock`; drop engine handle/entry even if post-`handed_over` `filePrio` forwarding hits a transient `QbitError` (no dual-client split-brain); offload unprobed `first_segment_bytes` in `partial.opening()` to `asyncio.to_thread()`; track `save_resume_data_failed_alert` as `flushed=False` with identity-checked waiter pop; suppress concurrent-remove `RuntimeError` on `_fresh()` `_announce()`; check `len(buf) < min(4, pf.size)` and prioritize `(hints + ranges)[:64]` in `_mkv_walk()`; clear `Gate._readers` in `close()`; use O(N) `seen` set in `opening_engine/plan.py`.
  - 27-file suite (`tests/test_streaming_slice_c.py`, `tests/test_opening_engine*.py`, `tests/test_engine_contract.py`, `tests/test_engine_router.py`, `tests/test_partial*.py`, `tests/test_d28_moov_focus.py`, `tests/test_d28_fast_start_trailer.py`, `tests/test_playnow_stream_*.py`, `tests/test_platform_event_loop.py`, `tests/test_platform_timing.py`, `tests/test_platform_privacy_caches.py`): **368 passed, 0 failed** (4 skipped for absent ffmpeg, 20 xfailed). `ruff check`: **0 errors**.

### Riptide Neon v2 Slice 1 (2026-12-08): Rate-Adaptive Fast Opening + Pre-Probe Unblocking

Production waterfall audits (`getplay-neon-full` + `getplay-neon-dwell`) showed real swarms download at a median **8.65×** video bitrate COLD (`33/34 ≥ 2×`, `31/34 ≥ 3×`) and **9.22×** WARM while median bitrate is `1.98 Mbps` (~0.24 MiB/s), yet three fixed thresholds held back startup:
- `start_bytes()` pinned `need = READY_BYTES` (`24 MiB`) until `ffprobe` returned, and `PROBE_START_BYTES = 6 MiB` delayed `ffprobe` until 6 MiB landed (`7/36` COLD and `3/10` WARM presses waited `>0.5 s` after `8 MiB` for `ffprobe`).
- Fixed `MIN_START_BYTES = 8 MiB` + `START_SECONDS = 15.0` forced ~33 s of pre-roll runway even on 8–9× engine-held swarms.
- Freshly-adopted capped engine warms reading `dlspeed == 0` on tick 1 snapped `need` from `8 MiB` up to `24 MiB` even when `≥ 8 MiB` + index were already contiguous on disk (Dwell #3: `3.84 s` wait at `10.0 MiB` on disk).

**Changed (`app/partial.py`, `opening_engine/plan.py`, `app/privacy_manifest.py`; API v1 unchanged):**
1. **Instant Container Bitrate Reader (`app/partial.py:container_byte_rate`, `_mp4_duration`, `_mkv_info_duration`, `<2 ms`, zero subprocess):**
   - Walks MP4 `moov` → `mvhd` (v0 & v1, header-only reads, no full-`moov` allocation, works even when only piece 0 of a fast-start `moov` has landed) and MKV `Info` (`TimestampScale` + 4/8-byte IEEE float `Duration`, inline in the 64 KiB header scan or via `SeekHead`).
   - Strictly bounded (`_MIN_CONTAINER_DURATION = 1.0 s`, `_MAX_CONTAINER_DURATION = 24 h`, `1 kB/s <= rate <= 250 MB/s`, NaN/inf/zero/ISO sentinel/unverified-piece rejection, capped child-box walks). Populated off-loop in `readiness()` / `_focus_plan()` and cached in `_container_rates`; `byte_rate()` remains pure in-memory and always prefers `ffprobe` once present.
2. **Earlier Background Probe (`app/partial.py:PROBE_START_BYTES`):**
   - Lowered `PROBE_START_BYTES` from `6 MiB` → `2 MiB` so `gate.warm(pf)` overlaps `ffprobe` with megabytes `2 → 4`.
3. **3-Tier Rate-Adaptive Fast-Start Floor (`app/partial.py:start_bytes`, `opening_bytes`, `opening`):**
   - **Fast engine swarm** (`engine_holds`, `peers >= 2`, `steady_speed >= 2.5 * rate`): `min(moderate, max(FAST_MIN_START_BYTES (3 MiB), int(rate * FAST_START_SECONDS (6.0)), 1 piece))` (never exceeds `moderate` even on 16 MiB pieces), always clamped `>= first_segment_bytes(pf, pieces)`. Peer & seed counts are read from the torrent row in `stream_option()` and from `EngineRouter._rows` in `opening()` (covering pack episodes without changing `app/watch.py`).
   - **Moderate / thin / qBittorrent** (`1.15 * rate <= steady_speed < 2.5 * rate`, `< 2` peers, or qBit): conservative `max(8 MiB, 15 s * rate)`.
   - **Slow / unknown** (`steady_speed < 1.15 * rate` or `rate is None`): full `24 MiB` (`READY_BYTES`).
   - **Capped-warm grace:** strictly narrowed to the first `opening()` poll of an engine-held copy with zero prior speed history, `seeds >= 1`, `peers >= 2`, `speed == 0`, and `head_bytes >= moderate` (`warm_grace=True`). Stalled 0-seed copies, previously-degraded copies that stall to `0 B/s`, slow trickles (`0 < speed < 1.15 * rate`), `< 2` peers, unwarmed heads (`< moderate`), and qBit all stay strictly at `24 MiB`.
   - **`playback-info` agreement & thread safety:** `_fast_keys` (pruned by `FAST_HOLD_SECONDS = 30 s`, no shared cap, cleared on slowdown and `forget()`) and `_container_rates` are guarded by `_state_lock` (`threading.Lock`) across worker threads and the event loop, cleared in `tests/conftest.py:opening_speeds`, and registered in `app/privacy_manifest.py`. `readiness()` / `_focus_plan()` skip `container_byte_rate()` once `ffprobe` answers, and `_mkv_walk()` caps SeekHead `_INFO` parse attempts at `_MKV_INFO_CHECKS_MAX = 4`.
4. **Stage 1 Gate Alignment (`opening_engine/plan.py:FAST_NEED`, `gate_pieces`):**
   - Whenever `w.need` exceeds a tighter stage (`FAST_NEED` `3 MiB`, then `DEFAULT_NEED` `8 MiB`) — whether `guessed=True`, pre-probe, or cold-start Piece-0 ramping with container bitrate already known — `gate_pieces()` stages `3 MiB` + index first, then widens in place to `8 MiB` and finally full `need`, lifting immediately once an adaptive fast focus is satisfied.

**Measured on real `opening_engine.Engine` (`libtorrent 2.0.11.0`, `--network=none`, synthetic 64 MiB 2 Mbps end-`moov` MP4, 1 MiB pieces):**

| Scenario | Mode | `need` | `press → ready` | `got` at ready | Rate source | Playback | Stalls |
|---|---|---:|---:|---:|---|---:|---:|
| Fast uneven swarm (3×512 KiB/s + 4×8 KiB/s) | Baseline (`8 MiB` + probe @ 6 MiB) | 8.0 MiB | 12.63 s | 10.0 MiB | `ffprobe` @ 6 MiB (`244.1 kB/s`) | — | — |
| Fast uneven swarm (identical) | **Slice 1** | **3.0 MiB** | **10.88 s (−1.75 s)** | **6.0 MiB (−40%)** | instant `mvhd` (`244.5 kB/s`) | **120.1 s** | **0 (0.0%)** |
| Fast start → mid-film thinning (2 fast seeders drop @ t+10 s) | **Slice 1** | **3.0 MiB** | **10.87 s** | **5.0 MiB** | instant `mvhd` (`244.5 kB/s`) | **120.2 s** | **0 (0.0%)** |
| Thin 1-peer fallback (1×1 MiB/s) | **Slice 1 (`peers < 2`)** | **8.0 MiB** | **13.12 s** | **10.0 MiB** | instant `mvhd` (`244.5 kB/s`) | **120.1 s** | **0 (0.0%)** |
| Slow swarm fallback (2×120 KiB/s `< 1.15×`) | **Slice 1 (slow guard)** | **24.0 MiB** | **113.18 s** | **25.0 MiB** | instant `mvhd` (`243.8 kB/s`) | — | — |

**Tests & validation:**
- `tests/test_d36_neon_v2_slice1.py` (12 tests: MP4 `mvhd` v0/v1 + partial fast-start `moov` + `largesize`/`size==0`, MKV `Info` 4/8-byte float + custom `TimestampScale` + `SeekHead` tail + `0x00` VINT + `_INFO` cap + skip-once-probed, malformed/NaN/zero/sentinel/missing-piece rejection, `PROBE_START_BYTES = 2 MiB`, 3-tier `start_bytes` + 4/16 MiB piece-size `fast <= moderate` & `first_segment_bytes` clamps, `playback-info` agreement + cross-file isolation, strictly monotonic `warm_grace` vs stalled 0-seed & trickling→stalled fallback, Piece-0 cold-start MKV `3 MiB` staging, concurrent multi-thread cache safety, `plan.gate_pieces` 3-stage & `guessed` alignment, and real `libtorrent 2.0.11.0` 3 MiB fast-start lift & completion).
- Updated `tests/test_opening_engine_neon_speed.py` pre-probe staging assertions for `3 MiB → 8 MiB → full need`, and cleared `_fast_keys`/`_container_rates` in `tests/conftest.py:opening_speeds`.
- Jetson CI (`scripts/ci/jetson-pytest.sh`, 17-file suite including `test_platform_timing.py`, `test_platform_event_loop.py`, `test_platform_privacy_caches.py`, `test_streaming_slice_c.py`, `test_partial*.py`, `test_playnow_stream_threshold.py`, `test_d28_wait_share.py`, `test_opening_engine*.py`, `test_engine_router.py`): **237 passed, 0 failed** (6 skipped for absent ffmpeg). `ruff check`: **0 errors**.

### Riptide Neon v2 audit (2026-12-09): `dlspeed_carried`

`info()` still reports a capped warm's carried rate (`warm_speed_grace`) as `dlspeed` while peers stay connected, and
now also sets `"dlspeed_carried": True` whenever the carried value is above the real `download_rate`.
`EngineRouter`'s outage fallback rows set it to False. Round 2 (historical; r4 replaced this rule and its constant with
`carry.Ticks`, below): the flag needed evidence that the swarm isn't sending: every connected peer remote_choked, or no
`total_payload_download` since the adopt for 1 s. libtorrent's smoothed `download_rate` lags a fresh swarm by
seconds, so "below the warm's peak" alone would mark healthy adopts carried (now `test_a_healthy_capped_warm_adopted_in_place_passes_the_fast_tier_within_three_seconds`). The app uses carried readings for the moderate tier only. The
fast (3 MiB) tier needs a current reading (`partial.current_speed`), because peers that stay connected but choked keep
the grace alive with no data flowing. Swarm test: `tests/test_riptide_neon_audit.py::test_a_capped_warm_adopted_over_choked_peers_marks_its_carried_speed`
(the seeder has `unchoke_slots_limit=0` and its local peer class's `ignore_unchoke_slots` cleared; loopback peers are
otherwise always unchoked). The choke check runs for the whole grace window, not only while no payload has moved: a choked
peer still serves its allowed-fast pieces (160 KiB in that test), which must not clear the flag. r4 (the #511 follow-up): a carried peak stays flagged from the first poll until the
payload counter's clusters give the swarm's own rate (`carry.Ticks`: one cluster per 0.5 s libtorrent tick, noted from
the engine's tick and from `info()`; the adopt's burst cluster and the first sending cluster's bytes never count), and
always while every peer chokes us. A rate under `CARRY_SHARE` (0.5) of the peak stays carried, from `CARRY_MATCH` (0.8)
the peak is reported as current, and in between that rate. The formula is `opening_engine/carry.py` (no libtorrent;
tested deterministically in `tests/test_riptide_neon_audit.py`). Details: GET-AND-PLAY.md, "Riptide Neon v2 audit fixes".

r5 (2026-12-09, GET-AND-PLAY.md "Riptide r5"): the swarm's own rate needs four sending clusters (`CARRY_SPANS` + 1),
not three, and leaves out the newest cluster while it is under `CARRY_YOUNG` (0.1 s) old; a counter that hasn't moved
for `CARRY_STALL` (0.7 s) reads 0. In between `CARRY_SHARE` and `CARRY_MATCH` the reading is that rate alone, no longer
raised to libtorrent's. For `CARRY_TRACK` (10 s) after the adopt the engine keeps noting the counter after the grace,
and `carry.after_grace` keeps libtorrent's lagging rate between the last spans (0 once the counter stalls). The engine
loop ticks at `TICK_GATED` (0.1 s) while any copy is gated or tracked (`Engine._tracking`), and logs one line per adopt
at the end of tracking: `carry <hash8>: clusters start:KiB ...` (the first 24 clusters, no names or titles).

**Known, no change (day 38, the lead's #517 (b)).** Most adopts in the #517 re-press logged one or two clusters
(`carry 5578f21f: clusters 0.21:63484`), never r5's four. Clusters are split by a gap in the payload counter, and a fast
continuous transfer never leaves one, so it stays one cluster. The grace then ends on libtorrent's own rate reaching
the peak, or on the `WARM_SPEED_GRACE` timer (4 s). That is the intended way out for a fast swarm: the rate the carry
would measure is not needed when libtorrent already reads at least the peak. Of the 9 adopts, 5 ended on the timer
and 4 on libtorrent's rate (one of them, at 4.14 s, also past the timer); three of those four were ready within
2.5 s of the press. The fourth swarm slowed later
(582964ae, the report's job 31: the grace ended at 2.86 s on 2.64 MB/s, the swarm fell to 0.35-0.75 MB/s from 28 s).
Its 47 s wait came from a different cause, though: the app published no need for that copy at all, because the
library had no MPEG-TS (GET-AND-PLAY.md "Day 38: an MPEG-TS copy had no stream"). Evidence:
`~/.local/state/clearstream/getplay-517-repress/REPORT.md` section 3 (not in the repository).

## Day 37: the folders a delete leaves (`leftover.py`)

On production's NTFS disk (ntfs-3g FUSE), a file deleted while a reader still has it open becomes `.fuse_hidden<hex>`
in its folder. libtorrent's delete with files then fails its last step (`torrent_delete_failed_alert`, "Directory not
empty"), and the folder stays, empty once the reader closes. The engine now notes the copy's own folder at each delete
with files (`_note_folder`; `remove`, `_remove_parked`, `_drop_warm`). It moves the folder to a waiting list on the
failed alert, and the tick (`_sweep_leftovers`, every `leftover.RETRY_EVERY` = 30 s) removes it with `os.rmdir` once
its tree holds only real folders, through open folder descriptors (`os.fwalk`, the top opened `O_NOFOLLOW` and
checked by device and inode, its parent reached from the downloads folder element by element with `O_NOFOLLOW`, round
3). It waits while a regular `.fuse_hidden` file or a live copy (`_live_folder`, asked under `self.lock` right before
the rmdirs; a copy moving to or from the folder counts, and `adopt_warm` takes `self.lock` too, round 3) is there.
Round 3 also refuses an adoption whose top name another engine copy holds (round 4: `_name_held`, a copy listed in
or moving to that save path; never a warm at rest in its own `.cs-warm/<n>` folder; round 3's `warm_names` is gone). It leaves the folder on anything else, or after 6 h. It never unlinks a file, and the list is not kept over a
restart. Rules, limits and tests: GET-AND-PLAY.md "Day 37: the engine clears the folders its deletes leave".

### Riptide (2026-12-09): "had" before written? Measured at the download edge, no fix

**The question.** A throwaway probe for the CI 4707 warm flake read a piece from disk at the first poll that showed it
had. In 1 of 36 presses it found piece 30 with 20,480 of its 32,768 bytes still zero (the press the CI 4707 KNOWN-FLAKES
row cites; the row and the test's fix came from the flake team's day-37 branch, since merged). A direct tight-loop read
at the exact poll caught it once more, in 1 of 24 runs (piece 0, 16,384 bytes zero: one libtorrent block). Both used
16-32 KiB pieces. libtorrent 2.0 hashes a finished piece from its store buffer on its own hashing threads (the engine
runs `hashing_threads` 2 beside `aio_threads` 4). So the hash can pass, and the piece read as had, while the disk thread
is still copying a block into the file. Does that reach what a player is served?

**Where the risk is.** A downloading film reaches ffmpeg and the players only through the gate (`partial.Gate`, the
loopback Range server) and the index walks behind `readiness`. Both read the file after the shared piece map
(`Pieces.get`) shows `HAVE` (2). `PIECES_TTL` (1 s) and `WAIT_POLL` (0.25 s) are the *longest* a map is reused, not
a margin. A reader waiting at the download edge (`Gate._stream`) sleeps `WAIT_POLL`, fetches a fresh map, and reads
the new pieces at once. The only margin is the round trip of that ask (the engine's HTTP API in production;
qBittorrent's pieceStates). The race needs a piece to turn had within that margin, and a read right after.

**The probe (r2, measured at the edge).** A real download through a real `Gate`, reading `Range: bytes=0-` from the
moment the file existed, so the reads chased the pieces as they turned had. Every served byte was compared with the
source as it arrived. Piece sizes were real ones (1, 4 and 16 MiB, 20-40 pieces a press) at film rates (2, 8 and
16 MiB/s), so a press took 20-30 s at the edge. Bytes are unique across the file. Counted separately:
- an *edge cycle*: a map answer whose new had pieces were read within 100 ms of it (fetch, then read at once);
- an *edge piece*: a piece read within 100 ms of the answer that first showed it had (the at-risk read).

`tight` sets `WAIT_POLL` to 0.01 s: harsher than production, the reader re-asks 25 times as often.

Two paths:
- **Engine:** the real `Engine` behind the map, read in-process with no HTTP margin (harsher than production). CI image,
  `jetson-pytest.sh` targeted runs on arm64-runner.
- **qBittorrent:** production's `qbittorrent-nox:5.1.0-1` downloading from a loopback seeder, the gate asking its
  pieceStates through the app's own `QbitClient` over HTTP, as in production. Its binary is built on libtorrent 1.2.20
  (its peer id `-LT12K0-`, string `libtorrent/1.2.20`), not 2.0: the hash-before-write race above is libtorrent 2.0's,
  so this path tests production's real stack, not that mechanism. The desktop, in Docker with no route out (the probe
  container is `--network none`; qBittorrent shares its namespace).

"Presses compared" counts every press whose served bytes were compared, including those cut short (in brackets); the
presses that broke before the probe kept counts are listed after the slash and excluded from every other column.

| path | piece | rate | WAIT_POLL | presses compared (cut) / broke | edge cycles | edge pieces | read <= 5 ms / <= 20 ms of the answer | served | wrong bytes | load |
|---|---|---|---|---|---|---|---|---|---|---|
| engine (Jetson) | 1 MiB | 2 MiB/s | 0.25 s | 60 (0 / 0) | 960 | 1,087 | 987 / 1,056 | 2.3 GiB | 0 | 3.4-7.8 |
| engine (Jetson) | 1 MiB | 2 MiB/s | 0.01 s (tight) | 20 (0 / 0) | 348 | 364 | 347 / 358 | 0.8 GiB | 0 | 3.0-7.5 |
| engine (Jetson) | 4 MiB | 8 MiB/s | 0.25 s | 60 (0 / 0) | 1,462 | 2,094 | 1,457 / 1,690 | 9.4 GiB | 0 | 2.7-7.7 |
| engine (Jetson) | 4 MiB | 8 MiB/s | 0.01 s (tight) | 20 (0 / 0) | 696 | 703 | 667 / 693 | 3.1 GiB | 0 | 3.8-17.2 |
| engine (Jetson) | 16 MiB | 16 MiB/s | 0.25 s | 80 (0 / 0) | 1,414 | 1,419 | 1,395 / 1,411 | 25.0 GiB | 0 | 3.9-18.2 |
| engine (Jetson) | 16 MiB | 16 MiB/s | 0.01 s (tight) | 20 (0 / 0) | 353 | 353 | 350 / 352 | 6.2 GiB | 0 | 4.3-8.9 |
| qBittorrent (desktop) | 1 MiB | 2 MiB/s | 0.25 s | 68 (3 / 2) | 824 | 2,474 | 1,976 / 2,382 | 2.6 GiB | 0 | 5.0-51.5 |
| qBittorrent (desktop) | 1 MiB | 2 MiB/s | 0.01 s (tight) | 10 (3 / 0) | 104 | 281 | 226 / 280 | 0.3 GiB | 0 | 28.5-56.8 |
| qBittorrent (desktop) | 4 MiB | 8 MiB/s | 0.25 s | 68 (2 / 2) | 810 | 2,222 | 870 / 1,781 | 10.5 GiB | 0 | 5.5-56.6 |
| qBittorrent (desktop) | 4 MiB | 8 MiB/s | 0.01 s (tight) | 9 (2 / 1) | 88 | 254 | 92 / 187 | 1.3 GiB | 0 | 27.4-58.9 |
| qBittorrent (desktop) | 16 MiB | 16 MiB/s | 0.25 s | 67 (1 / 3) | 695 | 1,011 | 695 / 696 | 20.7 GiB | 0 | 5.5-58.7 |
| qBittorrent (desktop) | 16 MiB | 16 MiB/s | 0.01 s (tight) | 10 (2 / 0) | 89 | 114 | 89 / 89 | 2.8 GiB | 0 | 29.5-55.6 |

**Result: 0 wrong bytes.** Across 492 presses (85 GiB served) there were 7,843 edge cycles and 12,376 edge pieces:
- **engine:** 260 presses, 5,233 cycles, 6,020 pieces;
- **qBittorrent:** 232 compared presses (240 run, 8 broke), 2,610 cycles, 6,356 pieces.

74% of edge pieces overall were read within 5 ms of the answer that showed them had (engine 86%, qBittorrent 62%; only
36-39% on qBittorrent's 4 MiB rows). The fastest was 0.05-0.11 ms.

**What the qBittorrent path adds.** Its piece map moves in steps about every 1.5-3 s (0.3-0.6 edge cycles a second
against the engine's 0.6-1.0), so several pieces turn had in one answer. The reads after an answer were just as
immediate (first read 0.05 ms after it). What the step does not show is how long after its hash a piece reaches
qBittorrent's map: the probe can time the read against the answer, not against libtorrent's hash.

**Cut presses.** Under the desktop's load (27-59 while other teams ran), qBittorrent's download sometimes stalled long
enough for the gate to give up or the client to time out:
- 13 presses were cut short and still compared every byte they received;
- 8 broke before the probe kept partial counts, and are left out of the table.

None of it was a wrong byte. One Jetson round was stopped by `jetson-pytest`'s CI yield at 128 of 130 presses and
rerun whole (`jp-engine-edge-r2-yielded.log`).

**Decision: no product change** (the lead's rule for r2: a product PR only if a wrong byte shows at the edge). No
path showed it. With zero events in N trials the 95% upper bound is about 3/N, and only roughly here, because the edge
cycles inside one press are not independent. Per edge cycle, per path:
- **qBittorrent (production's path, libtorrent 1.2.20): at most about 1 in 870 edge cycles** (2,610 cycles);
- **engine (libtorrent 2.0.11, the mechanism in question):** at most about 1 in 1,700 (5,233 cycles).

Per press directly: 0 in 492 compared presses is at most about 0.6% a press overall, and 0 in 232 is about 1.3% on
qBittorrent. A press averaged 16-35 edge cycles by row on the engine and 9-12 on qBittorrent. A "press" here is 20-30 s
at the download edge, not a whole watch: a viewer keeping pace with a download meets the edge far more over a film, so
a per-film figure would be higher than either. The candidate fixes would each cost something on every press:
- `read_piece` for recently had pieces would add an engine round trip per piece and a second read path;
- a flush or release fence is a disk-thread fence job;
- a delay before reporting a piece as had would delay the first frame.

**Not covered.** The measurement says nothing about:
- other qBittorrent or libtorrent versions: only `qbittorrent-nox:5.1.0-1` (libtorrent 1.2.20) and the engine's
  libtorrent 2.0.11; a qBittorrent built on libtorrent 2.0 is not covered;
- the NAS, spinning or network disks, and an overlay vs a bind mount (the probe ran on the Jetson's and the
  desktop's local disks);
- page-cache or memory pressure, and fsync or writeback stalls;
- real multi-peer swarms (one loopback seeder delivers in order);
- the engine on amd64, or qBittorrent on arm64;
- whether wrong bytes would persist downstream (HLS segments, caches).

**If it is ever seen.** Corruption would not always be loud. Zeros inside an `mdat` usually decode silently as a
visual glitch, and ffmpeg's "invalid data" covers only damaged headers. So "never seen live" proves little, and the
measurement above is the evidence. The cheapest fix: a verify-and-retry in `Gate._stream` that re-reads a 16 KiB-aligned
all-zero block of a piece that turned had under 1 s ago, after ~50 ms. It costs nothing when no such block shows up.
If a wrong byte ever shows at the edge, that becomes a product PR with its press cost measured.

**The MP4 index walk.** `moov_range` reads 16-byte box headers from pieces the map shows had. A header still zero
reads as size 0 ("to the end of the file"), with type `\0\0\0\0`, so the walk steps past the end and returns None.
That is "the index isn't found yet": the next poll walks again. Transient, never a wrong index.

**Piece-state readers (`== 2` vs truthiness).** `piece_states` reports 1 for a piece that is only queued. Every app
reader compares with `HAVE`/`2`:
- `contiguous`, which every index walk, readiness check, gate read and race progress goes through;
- `Pieces._unstick`, `Pieces.landed`, and the `media.py` landed count;
- the `greedy.py` warm run and disk bytes.

The engine reads libtorrent's own `status().pieces` bits (`have`, `all_pieces`). None treats a queued piece as in.
Only the old warm test did. Its fix, from the flake team's branch `feature-branch`
(988887fc, merged since), waits for state 2 plus the bytes matching.

**#512 and the same assumption (as of #512 r7, head 4864cdb3; #512 has since merged as 290cf8bf).** Adopt does not rest
on had-means-on-disk:
- `adopt_warm` moves storage with `move_storage`, a libtorrent fence job that waits for outstanding writes;
- `remove` (with files) and the fresh re-add from resume data release the files the same way.

The day-37 leftover sweep in that head only `rmdir`s folders that are empty when checked, and `_live_folder` keeps
any folder a live copy writes in. Its name check (`_name_held`) keys on names, not on files present.

**Reproduce.** The probe is kept out of the repository, at `~/.local/state/clearstream/riptide-have-disk/`:
- `edge_core.py`: the press and its counts;
- `test_zz_probe_edge.py`: the engine path, copied into `tests/` for a `jetson-pytest.sh` run;
- `qbit_edge.py` and `run_qbit.sh`: the qBittorrent path;
- `agg.py`: the table.

The raw logs are kept beside them: `jp-engine-edge-r1.log`, `jp-engine-edge-r2.log` and `qbit-{1,4,16}.jsonl`.
`agg.py` finds no rows in the engine `.log` files (their lines start `E   Failed: EDGE`), so its engine rows are
`engine-edge-r{1,2}.jsonl`, taken from those logs with:

```
grep -o '{"served.*' jp-engine-edge-rN.log > engine-edge-rN.jsonl
python3 agg.py engine-edge-r*.jsonl qbit-*.jsonl
```

Each press shows twice in a log (its failure and the `-rf` summary); `agg.py` keys rows by path, piece size, tight and
press number, so a repeat counts once.

## Ordering tick and focus deadlines after #627

The engine tick and the API can both call `Engine._refresh` for the same torrent.
On 46598055, the entry lock protected the deadline map but ended before the writes
to libtorrent. A tick could record fallback deadlines for pieces 30 and 31, then
pause. A focus with an explicit index in piece 31 would reset 30 before the tick
had sent it. When the tick resumed, the handle had both deadlines and the map
remembered only 31. Later diffs could miss the extra deadline.

Keep the handle snapshot, plan, deadline diff, resets, priority repairs and sets
under the same per-entry lock. A focus on that torrent can now wait for the
tick's handle calls. Other torrents have independent locks. Held-piece logging
stays outside the critical section. This orders concurrent refreshes without
changing the fallback ranges. A fallback issued before a hint can still start
transferring data before the hint cancels it.

Run `CLEARSTREAM_LIBTORRENT=required python -m pytest -q tests/test_opening_refresh_order.py`
from `clearstream-nas` in the CI environment. The test suspends the first send,
introduces the explicit focus on a second thread and checks both the recorded
map and the handle's final deadlines. The extra 30 failed this assertion on
46598055. Both end with just 31 after the fix. See [Get & play](GET-AND-PLAY.md#ordering-concurrent-refreshes)
for private swarm checks. The desk must rebuild and deploy the engine image.

## Handling removal during a tick

**Invariant.** Removing one torrent at any step leaves the other torrents'
tick intact. Another torrent must still get its deadline resets and sets
in that tick and keep its own resume data, including at shutdown. A new
entry for the same hash owns its files and waiters from the moment it is
registered.

### Desk review of #631

On 907665ed a remove between two libtorrent calls could abort the tick.
The entry lock orders deadline writes (#629). Removal uses the engine lock
and can invalidate the handle while the tick holds the entry lock. Warm
expiry already holds both locks when it calls `remove`, so acquiring the
non-reentrant entry lock again there would deadlock.

The first revision (a5225719) passed the original 19 forced removals.
The desk reproduced four gaps. The first two also reproduced here with
a separate thread taking the real removal lock.

* **P1.** A delete after the metadata write left the subsequent dictionary
  lookup without an entry. A late tracker update could recreate deleted
  metadata.
* **P1.** A delete between the temporary resume write and rename unlinked
  the temporary file. The rename then failed, losing the remaining alerts
  in the popped batch.
* **P2.** A removal during shutdown's ungate or flush stopped later saves.
  Removal just after a save request could leave its waiter outstanding.
* **P3.** A substring test hid a different error code and a wrapper error
  containing the same words. The pinned libtorrent 2.0.11 binding supplies
  the code in its RuntimeError argument. The new per-item guard requires
  the entire `invalid torrent handle used [libtorrent:20]` diagnostic,
  an invalid handle and no live registration for that handle. The API's
  separate retry policy is unchanged. The guard catches neither filesystem
  nor lookup exceptions.

The second revision (ee737400) still had three gaps. The desk found all
three and the private rig reproduced them before the third revision.

* **P1.** A delayed hand-over worker looked up the hash again in `release`.
  Deleting the original torrent and pressing Play again in that interval
  left the replacement paused. The worker now passes the entry it claimed.
  Under the engine lock, flush registration checks that entry and the
  post-wait pause checks both the entry and the handle.
* **P2.** A periodic save from before a pause could wake the shutdown
  waiter. With the first torrent removed, shutdown returned while the
  second torrent's resume file still said it was running. The regression
  test delivers a real pre-pause save in a separate batch ahead of the
  shutdown flush and reads the persisted pause bit with libtorrent.
  A second test overlaps two flushes. On ee737400, a failure for the
  first woke the second and left the first waiting.
* **P3.** The next torrent could trigger three persistence hooks. In a
  control run we omitted the first test save. All three tests passed on
  ee737400. With serialization filtered by hash and rename and final
  write filtered by destination, all three detect the missing save.

Libtorrent reports a handle with each save result. The engine orders
requests under its lock and keeps a FIFO for the current handle on each
entry. Add, restore, warm adoption and recovery, periodic, move and
completion saves each occupy a slot, as do the explicit flushes for
re-add, release and shutdown. A success or failure consumes one slot.
A release timeout leaves its slot in place so a late result cannot wake
a later flush. A synchronous rejection removes the unissued request.
Removal or handle swap fails any outstanding waiters and clears the queue.
The existing shutdown time limit still applies if the disk stalls.

**Round 4, failed persistence inside an alert batch.** On c1c6e0dd the
first write error aborted the entire batch returned by `pop_alerts()`.
Libtorrent had already delivered the remaining alerts. The engine kept
their outstanding requests, so a failed flush could consume an earlier
save's slot. The next periodic save then incorrectly confirmed the flush,
allowing hand-over without proof that the disk cache had been flushed.

The pump now handles every alert in the batch under the existing pump
lock. It re-raises the first exception after the batch and logs the types
of further exceptions. The failing write still fails its own waiter.
This neither retries the write nor guarantees that a failing disk can
save state. It preserves the result of each later request and keeps the
original error visible.

Two tests reproduce the sequence of two successes in one batch, a
failure, then a success. `test_lost_write_does_not_let_an_ordinary_save_confirm_a_failed_flush`
uses the desk's single-handle test double. The waiter on c1c6e0dd was
unset after the failure, then set with no failure recorded after the
periodic save. `test_write_error_keeps_the_other_handles_save_and_failure_in_order`
uses two private torrents and real libtorrent 2.0.11 alerts. Only the first
file's write raises an injected `OSError`. A flush with `only_if_modified`
on the unchanged second handle supplies a real failure alert. The test
checks the order of the three batches, the original exception, the second
file's persisted hash and the failed waiter after the final periodic save.
Both tests failed on c1c6e0dd and passed after the change.

### Where removal can intervene

| Per-torrent operation | Handling and regression coverage |
|---|---|
| Tunnel re-add, resume redial | Guard flush registration and the resume file read with the engine lock. Recheck ownership at swap. Force removal during each save and between the read and swap (round 7). |
| Tracker, DHT and peer announcements, peer snapshot | Skip only the stale handle at each item. Remove on each call including the remembered peer connection. |
| Alert dispatch | Match both the registered entry and its handle under the engine lock. Replay metadata, successful and failed resume, successful and failed move, and completion alerts after a same-hash replacement. A listen alert still announces all copies. Delete success and failure use the alert's own hashes even after the handle is gone (day 37). |
| Metadata and resume persistence | Keep the engine lock through shaping, metainfo read and write, tracker state, resume serialization, temporary file rename, waiter notification and any fresh swap. Inject a competing delete at the reads, writes, serialization and rename, move save and finish check. Check the following alert by parsing its persisted resume hash. Also test late metadata with and without replacement. |
| Lease expiry, leftover sweep, parked retry | Expire a warm under the engine and entry locks. The sweep rechecks live folders under the add lock (day 37). Parked retry rechecks its record after the external request (rounds 9 and 10). |
| Warm resume and counters, refresh, held diagnostics and periodic save | Remove during both warm checks, handle validation, metadata and priority reads, shaping, gate changes, deadline resets and sets, held queue read and save. Check the next opening in the same tick. |
| Hand-over admission and release | Check ownership before starting the thread, before flushing and before pausing. Test a same-hash replacement just before release, removal during release and cancellation before job attachment. A second delete waiting behind a replacement cannot forget it. |
| Shutdown | Check ownership, lift the gate and register and request a flush under the same locks as re-add and release. Test each ungate read and write and both sides of the save request. Removing a torrent fails its waiters. Check the next file's hash and pause bit with libtorrent. Final session removal holds the engine lock. |

The lock order for state updates is engine then entry. No flush waits or
alert pumping happen under either of those locks. The alert pump still
owns the lifetime of its batch. A slow state disk can now delay operations
that take the engine lock during a write. The lock is released between
alerts, and ordinary deadline refreshes retain their per-entry locking.

### Reproduction and rollout

Run `CLEARSTREAM_LIBTORRENT=required python -m pytest -q tests/test_opening_tick_removal.py tests/test_opening_engine_priority_intent.py`
from `clearstream-nas` in the Python 3.12 CI environment. The rig generates
two private torrents on loopback. For competing writes the deleting thread
tries the real engine lock. If it is available, the test waits for deletion
before allowing the write to continue. If held, the test allows the critical
section to end, joins the delete and checks the files on disk. No production
torrents are involved.

The desk must rebuild and deploy the engine with
`scripts/ci/build-engine-image.sh`. Rolling back the engine image restores
the previous behavior. No API, configuration or state migration is needed.

**Round 2 validation on 14 December 2026, x86 desktop, Jetson offline.** The Python
3.12 CI image ran libtorrent 2.0.11 with Docker networking disabled, two
CPUs and 2350 MiB. Across the 56 focused cases, 44 failed on 907665ed and
all 56 passed on the revision. These include controls that already passed
on base. In a separate comparison, 14 of 24 selected cases still failed
on a5225719, including the two error-matching controls. Both controls
propagated on base and now propagate again. The other two existing tests
for failed resume and storage-move alerts also passed with the revised
handle-aware test doubles.

Ruff and 70 additional regression tests passed, including hand-over,
restart, leftover cleanup, deadline ordering and privacy. Promise 2
with `--slow-catalog 25` passed 3/3 with the rebuilt engine, greedy and
race on, and 3/3 with the flags off. Earlier attempts exhausted the kit's
per-play deadlines during browser contention. The final complete runs
were on a busy desktop (load above 8). Use them as playback checks only.

**Round 3 validation, x86 desktop, Jetson offline.** Under the same
network and resource limits, 330 tests passed, including all 59 removal
cases, the opening engine suites, timing and privacy. A separate run
passed 61 checks, including six reruns with stronger assertions on the
replacement's queue, the paused tunnel-change test and the engine API
contract. The contract suite also reported its 20 expected failures for
the router fake. Ruff passed on all changed Python files. This revision
changes only the engine, tests and documentation. The browser results
above are from round 2.

**Round 4 validation, x86 desktop, Jetson offline.** All 332 tests in the
same engine, timing and privacy run passed in the isolated Python 3.12
image with libtorrent 2.0.11 required. Ruff passed on all changed Python
files. This revision did not change the app or browser gates.
