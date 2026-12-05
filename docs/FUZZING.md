# Fuzzing Clearstream

Day 31 (2026-12-04), the Cyber team. The owner asked for "a deep custom tailored fuzzer for us", because strangers
will run the open-source release and some will attack it. This is a fuzzer built for Clearstream's own surfaces,
not a generic scanner. It has two modes:

- **CI mode** runs on every pull request. It is seeded and deterministic, takes seconds per harness, and never reads
  the clock to decide what to run. It has **no coverage feedback**: a fixed seed gives a fixed list of inputs (the
  harness's seeds, then mutations drawn from the seeded generator over that same list), plus every reproducer. The
  lead's rule (day 31): a fuzz test that can flake on CI is worse than none; with coverage of the app's threads
  steering it, one harness failed 1 run in 3.
- **Deep mode** runs nightly on the Jetson. It is coverage-guided, grows its corpus night after night, and minimises
  every new finding.

Every finding becomes a reproducer that CI replays forever after.

Code: [`tests/fuzz/`](../tests/fuzz/) (the engine, harnesses, seed corpus, dictionary and reproducers),
[`tests/test_security_fuzz.py`](../tests/test_security_fuzz.py) (the CI job) and
[`scripts/fuzz/deep.sh`](../scripts/fuzz/deep.sh) (the nightly run). It uses the standard library only: no new
dependency in CI's image or the app's.

## How to run it

```bash
# CI mode, as CI runs it (the security set: every pull request)
scripts/sandbox/pytest-ffmpeg51.sh --ci tests/test_security_fuzz.py

# One harness from the command line, inside the CI or release image (it needs the app's packages)
python -m tests.fuzz.run --list
python -m tests.fuzz.run --mode ci --runs 5000 release-names           # more runs than CI, same seed
python -m tests.fuzz.run --mode deep --seconds 600 --out DIR http-api    # coverage-guided, the corpus kept in DIR
python -m tests.fuzz.run --mode deep --budget 7200 --out DIR             # the whole run's seconds, shared out
python -m tests.fuzz.run --replay FILE --harness NAME                    # one input, with its traceback

# Deep mode on the Jetson: ships this checkout (uncommitted work included) and runs it there, capped
scripts/fuzz/deep.sh --hours 2                     # every harness, sharing 2 h (run.py --budget)
scripts/fuzz/deep.sh --hours 1 http-api host-helper
```

Fuzzing an open pull request's host helper: put its `clearstream_helper.py` and `rules.json` in a folder beside
`connector_actions.py`, then set `CLEARSTREAM_FUZZ_HELPER=/that/folder/clearstream_helper.py`.

## The engine (`tests/fuzz/engine.py`)

- **Harness.** A harness is a function of `bytes` registered with `@harness(name, targets=[...])`. An exception out
  of it is a finding, except `Reject`, which means "not an input this harness judges". `Violation(kind, "place:
  detail")` names a broken invariant.
- **Coverage.** `sys.settrace` records the line-to-line edges taken in the harness's target files, on the fuzzing
  thread and on every thread started during the harness's setup (the app's portal thread and its worker pool). An
  input that adds an edge joins the corpus.
- **Resource feedback.** `engine.feature(key, amount)` turns a measured count into coverage, in powers of two (the
  idea behind PerfFuzz). The media harness counts the reads and bytes of one call this way, so the search climbs
  towards inputs that make the code do unbounded work. Plain edge coverage never found those.
- **Mutations.** Mutations include bit flips, interesting bytes and numbers (including 4,400-digit numbers and
  non-ASCII digits), dictionary words ([`dictionary.txt`](../tests/fuzz/dictionary.txt) plus the harness's own),
  splices, truncation, runs repeated up to 1,024 times, and unicode trouble (RTL, BOM, lone surrogates, overlong
  UTF-8).
- **Structured inputs.** The HTTP API and the state harnesses read their input through `Choices`, a byte stream read
  as decisions, so the same mutator and minimiser work on programs. When the bytes run out, every draw is the
  smallest choice.
- **Findings.** A finding is deduplicated by its signature: the kind and the innermost app frame, or the violation's
  place. It is then minimised by delta debugging while its signature holds, and saved as `ID.bin` with `ID.txt`
  beside it (the signature and the traceback).
- **Limits.** A watchdog (SIGALRM, main thread) makes one run longer than the harness's `deadline` a `Hang`. While
  fuzzing, `memory_cap` lowers the process's address-space limit to its size plus the harness's `memory_mb`, so an
  input that asks for gigabytes is a `MemoryError` finding rather than a killed run, container or CI job. The limit
  is restored afterwards.

## Harnesses (what each covers)

| Harness | Surface | Invariants |
|---|---|---|
| `http-api` | All 128 routes, from the app's route table and OpenAPI schema, as nobody, member A, member B (read-only) and the administrator; malformed JSON, 3 MB bodies, 5,000-deep nesting, type confusion, unicode/RTL/NUL; Range headers; traversal in every path part; CSRF none/wrong/other's; Origin and Sec-Fetch-Site | No 500 (or a 5xx without a JSON detail); no traceback, app path, password or another person's token in an answer; no ERROR logged; no 2xx without a session where one is needed, for a member on an admin route, for a mutation without its own CSRF token or a cross-site one; A and nobody never receive B's canaries (watch list, follow, resume point, track choice, download in progress); B's rows and download unchanged unless the admin acted on B |
| `qbit-answers` | qBittorrent's torrent list with hostile names, sizes, progress, paths and states, through the downloads, status and library routes | As `http-api` |
| `release-names` | `releases.match_release`, `build_release`, `dedupe`, `group` (season packs, episode numbers, language and quality tags) | Never raises; seasons and episodes are small non-negative ints; `play_rank` ranks every copy once |
| `torrent-file`, `magnet` | `torrentfile.bdecode`, `validate_torrent`, `validate_magnet` | Only `InvalidTorrentError`; an accepted magnet's hash is 40 hex |
| `range-header`, `safe-join` | `paths.parse_range`; `paths.safe_join` with symlinks out of the root | A range inside the file, or 416, or none; never a path outside the root |
| `subtitle-ads`, `subtitle-sync`, `subtitle-vtt-blocks` | SRT/VTT/ASS: ad removal, the timing fit (`subsync`), partial WebVTT answers | No growth, bounded work, finite fits, cues in order |
| `torznab-xml`, `torznab-doctype` | The indexer's Torznab XML and indexer list (Bitmagnet indexes names strangers chose) | Results or `ProviderError`, never another exception; no DOCTYPE/ENTITY document parsed in any encoding |
| `media-container` | `partial.py`'s header walks (MP4 boxes, Matroska SeekHead, AVI idx1) over a virtual file of up to 64 GiB (the input repeated, or a header then the rest repeated) | Ranges inside the file; at most 20,000 reads and 80 MiB per call whatever the size |
| `ffprobe-json` | `transcode.plan` and the track readers, with ffprobe's fixed shape and a hostile file's values (tags, rates such as `1/1000000000`, `N/A`, 5,000 digits) | Never raises |
| `catalog-meta` | `entertainment.normalize` on the catalog's metadata | A Title or None; no `javascript:`, `data:` or outside host in it |
| `host-helper` | The host helper's socket (the real framing over a socket pair, the real `Helper` and `Host`, every command faked): framing, tokens, actions, params, extra keys, another uid | No token, no command; only the helper's fixed commands; no word of a request in a command, never docker.sock; one JSON line, never the token |

The route audit in `test_security_fuzz.py` reads the route table the way `http-api` does. A new route that changes
something without `require_csrf`, or answers without a session, fails at once. The exceptions are listed with their
reasons in `h_http.NO_SESSION` and `PUBLIC_GET`.

Not yet covered, for the next rounds, ranked:

1. **ffmpeg on mutated files.** Run probe, remux and HLS on mutated MKV/MP4/TS inside the release image (deep mode
   only; `h_media._no_ffmpeg` is the gate). The seed files are in `corpus/media-files/`, all synthetic, and they are
   shared with the "Play never dead-ends" team.
2. **Stateful models.** Model the Get & play flow (press, cancel, re-press, switch screens, slow catalog, failed
   source), sign-in and sessions, and downloads.
3. **The library caretaker (#379).** Once it is merged: plan → act → Undo → purge, with the invariants "never the
   only copy" and "never anything not shown".
4. **The settings and connectors config files**, and the NFO files.

## CI mode

`test_fuzz_ci` runs each harness with seed 31 for its own fixed `ci_runs`, about 15 s in all on the Jetson's CI. No
coverage is traced in CI mode (`engine.fuzz`'s `guided` is off), so the inputs never depend on thread timing, load or
hash seeds; coverage-guided search, which can find deeper inputs but not the same ones twice, runs only in deep mode on
the Jetson, and what it finds comes back here as a reproducer.
`test_regression` replays every file under `tests/fuzz/regressions/HARNESS/`. The file matches `tests/test_security_*`,
so `scripts/ci/testmap.py` runs it on every pull request, and a change under `tests/fuzz/` or `scripts/fuzz/` runs it
too.

When CI finds something, the failure prints the reproducer's path (in the test's tmp_path) and the replay command.

## Adding a finding

1. Replay it: `python -m tests.fuzz.run --replay FILE --harness NAME`.
2. Fix the code. Then copy the reproducer to `tests/fuzz/regressions/NAME/` as `d<day>-<what>.bin` with a `.txt` note:
   its severity, what it did, and where it was fixed. Check that it fails on the base and passes on the fix.
3. An HTTP finding is written out by hand as a test in `test_security_fuzz.py`. A fuzz program's bytes mean a
   different request once a route is added, so an `http-api` reproducer doesn't survive the next route.
4. Security findings stay private until fixed: the lead's report, never a public doc, the OSS repo or a phone alert's
   words.

## Adding a harness

Create `tests/fuzz/h_<area>.py` (every `h_*.py` is loaded) with a function of `bytes` and `@harness("name",
targets=["app/<module>.py"], ci_runs=N, tokens=(...))`. Keep the input's shape the one its producer always writes,
and fuzz the values an attacker decides (`ffprobe-json` is the example). Add seeds under `corpus/<name>/`: synthetic
only, with no family data, titles or names. Check that CI mode stays within a few seconds.

## Deep mode on the Jetson

`scripts/fuzz/deep.sh` ships the tree with `git ls-files` to `/storage/clearstream-fuzz/src/RUN` and runs every
harness for `--hours` (2) in CI's pinned image. The run is capped:

- `--cpus 2`, `--memory 3g` (memory and swap alike; refused above 4g) and `--cpu-shares 256`, so CI's jobs win;
- no network, a read-only root, the ssh user's uid (never root) and `--cap-drop ALL`;
- one run at a time (flock), and only while 3,500 MiB are available;
- the time: `--hours` is `run.py --budget`, the whole run's wall clock. Each harness gets what is left, divided by the
  harnesses still to run, less `RESERVE` (45 s) each for setup, minimising and teardown. So the run ends inside
  `--hours` however many harnesses there are, and one that overruns shortens the rest. A harness left with under
  `MIN_SECONDS` (30 s) is skipped and logged. `summary.json` is rewritten after every harness. The container's
  `timeout` (`--hours` plus 15 minutes) is only a backstop, and exit 124 means a bug.

The state stays under `/storage/clearstream-fuzz`: `state/corpus/` grows each night, `state/findings/` keeps each
finding once, and `nights/RUN/` has `log.txt`, `summary.json` and `SUMMARY.txt`, with `latest` pointing to the newest.
The exit status is 0 when nothing new was found (findings already in `state/findings/` or the tree's regressions are
"known"), 1 when a run found something new, and 124 when the backstop deadline ended it.

Measured on 2026-12-04 (the Jetson at load 5-6, beside CI and the Headless team's soak): a 6-minute trial of six
harnesses at `--cpus 1 --memory 1500m` ran clean (see the lead's report for the numbers).

## Nightly on the Jetson

Installed by the lead on 2026-12-04 (about 12:30 UTC). It is two systemd **user** units for the Jetson's `chase`
account (`arm64-runner`), kept in `~/.config/systemd/user/` and **not in this repository** (they run as the host's user and
touch its disk, so they follow the live-systems rule: installed by the lead, never by a team):

- `clearstream-fuzz.timer`: `OnCalendar=*-*-* 03:00:00` in the host's zone (America/New_York), `RandomizedDelaySec=300`
  (so up to five minutes late), `Persistent=false` (a night the Jetson was off is not made up).
- `clearstream-fuzz.service` (`Type=oneshot`, `Nice=10`, `TimeoutStartSec=3h`):
  `ExecStart=/storage/clearstream-fuzz/tree/clearstream-nas/scripts/fuzz/deep.sh --here --hours 2 --cpus 2 --memory 3g`
  with `WorkingDirectory` the same tree. `--here` runs it on the Jetson itself, from that tree, instead of shipping a
  checkout. `SuccessExitStatus=1 75`: exit 1 (a new finding) and exit 75 (no slot or memory: CI had the Jetson) are
  not unit failures.
- **What it fuzzes** is the *deployed* tree: `/storage/clearstream-fuzz/tree` is the production release's checkout,
  and the lead's deploy step (`deploy-sha.sh`, outside the repo) ships it there after each good deploy. Its
  `REVISION` file names the commit (on 2026-12-05 it read `7417ba88`, the day's release). A night therefore fuzzes what
  the family runs, not a branch someone is still working on. Change the tree only through a deploy.
- **The phone:** `ExecStopPost=/storage/clearstream-fuzz/nightly-notify.sh` phones the owner the first night (the file
  `state/first-night-said` marks it), and after that only when the run exited 1 (a new finding) or failed (anything
  but 0 and 75). It sends counts only, never a finding: details stay in `/storage/clearstream-fuzz/latest`
  (`SUMMARY.txt`, `summary.json`, `log.txt`), the corpus in `state/corpus/` and each finding once in `state/findings/`.
- **Capacity.** `--cpus 2 --memory 3g` is the cap the Headless soak allows; `deep.sh` itself refuses above 4g, and
  the one-run-at-a-time lock and the "3,500 MiB available" check above still apply, so a night that CI keeps busy ends
  at exit 75 and is only logged.
- **To read last night:** `ssh user@arm64-runner cat /storage/clearstream-fuzz/latest/SUMMARY.txt`; to see the next
  run, `systemctl --user list-timers clearstream-fuzz.timer`. A finding is a reproducer that must be copied into
  `tests/fuzz/regressions/NAME/` with its fix, as in the CI-mode section.

## Results (day 31)

The first runs found 4 P1 and 8 P2 issues in merged code, all fixed in this change with a reproducer each, and no P0.
They are listed by class in [SECURITY.md "Day 31: the fuzzer"](SECURITY.md#day-31-the-fuzzer). The host helper from
the open self-healing PR (#382, `cba3e431`) held 5,000+ runs with no finding.

## First night (2026-12-05)

The first nightly run (03:01 to 05:41 EST, the deployed tree at 7417ba88) ended with **exit 124**, and the unit showed
failed. The cause, confirmed from `deep.sh`: each harness got `2 h / 12` = 600 s, a count guessed when there were 12
harnesses, but there were 16. 16 x 600 s is 9,600 s, exactly the container's deadline (`2 h x 1.25 + 600 s`), so the
16th harness (`torznab-xml`, last in name order) was killed mid-run. Its finding survived because findings are saved
the moment they're found, but the run had no `summary.json` and no line in SUMMARY.txt. Fixed (day 32) by `run.py
--budget` (see "Deep mode on the Jetson"): the night now ends inside `--hours`. With the slot wait (`--wait-max`, at
most 30 minutes) the worst case is 30 min + 2 h + the 15-minute backstop, which is 2 h 45 min, inside the unit's
`TimeoutStartSec=3h`. **No unit or timer change is needed.** The fix reaches the nightly with the next deploy, because
the nightly fuzzes the deployed tree.

Each of the six findings was reproduced from its stored input (`state/findings/HARNESS/ID.bin`, replayed with
`--replay`) and classified:

| Finding | Class | Why | Fixed in |
|---|---|---|---|
| `magnet` 8de67786efeb, "Incorrect padding" | **real, P2** | `$` matched before a trailing `%0A`; `binascii.Error` escaped `validate_magnet`: a 500 on the magnet route, a crashed indexer search | `torrentfile` (`\Z`, error wrapped) |
| `torznab-xml` dcf80cb5c9aa, "Invalid IPv6 URL" | **real, P2** | one item's bad link ended the whole indexer's answer ("provider crashed", none of its results shown) | `catalog.item_torrent`, `_torznab_item` (a bad item is skipped, INFO count); `declarative` links |
| `catalog-meta` cc3c9c373bf3, "169.254.169.254 reached the Title" | harness bug, **not SSRF** | the text was an episode's release date; the harness searched the whole Title. Every fetcher traced: SECURITY.md "Day 32" | `h_answers` checks the URL fields exactly; `subfinder`'s download link hardened anyway |
| `subtitle-ads` bd3957773b63, "grew 262 -> 269 bytes" | harmless | bytes that aren't UTF-8 become U+FFFD (3 bytes) when an ad cue is dropped; `clean()` only ever gets ffmpeg's UTF-8 WebVTT | `h_parsers` bound: the input decoded with replacement |
| `host-helper` 2cd90abf5614, another uid got "bad request" | harmless, hardened | a 1,026-byte request hit the size check before the uid check; no command ran, nothing leaked | `clearstream_helper._answer_one` refuses another uid before reading |
| `media-container` 7192cd12bd03, TypeError | harness bug | `partial.moov_hint` returns one `(start, end)`, which the harness iterated as a list | `h_media` |

Each finding's input is kept as `tests/fuzz/regressions/HARNESS/d32-*.bin`, with a note, and fails on the base. Once
the fix is deployed, a night that finds nothing new exits 0.
