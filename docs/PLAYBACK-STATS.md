# Playback stats ("stats for nerds")

A live panel in the web player that shows what is playing, how it reaches the screen and how well it is going, like
Netflix's Ctrl+Alt+Shift+D overlay. It is for diagnosing a stutter, a slow start or a failed start without reading
server logs. The iPhone app shows the same site, so it has the panel too.

## Opening it

| Where | How |
| --- | --- |
| Keyboard | **I**, or **Ctrl+Alt+Shift+D** (Netflix's keys). The same keys close it; so does Esc. |
| Touch screen (iPhone app, phone browser) | Tap **Options** five times quickly (each tap within 0.6 s of the last). Since day 29 (owner: "5-6x click options menu on mobile brings up" the diagnostics); it replaced holding the time readout. |
| Error screen | The keys still work: a failed start is when the numbers matter most. |

**Copy** puts the panel's text, the browser's user agent and a timestamp on the clipboard, ready to paste into a bug
report. Where the clipboard is unavailable it selects the text instead.

## What it shows

Refreshed every second while open. The timer stops when the panel or the player closes.

| Row | Meaning | Source |
| --- | --- | --- |
| Playback | Direct play, Copy (remux) or Convert (transcode), "forced re-encode" after a fallback, and the delivery path: the file itself, hls.js, hls.js with the greedy cache, Apple's HLS player, or a converted MP4 stream | player state |
| Why | The server's plan reason, or the fallback reason after a forced re-encode | `playback-info` |
| Video / Audio (the source's) | Codec, pixel format, size; the selected audio track's codec, channels, language | `playback-info` probe |
| Encoder | Copy (no re-encode), GPU (NVDEC + NVENC), GPU (NVENC) or CPU (libx264), and whole-film (VOD) or live (event) timeline | server, below |
| Picture | Decoded size and measured frame rate | `videoWidth`, `getVideoPlaybackQuality()` |
| Screen | Player size and device pixel ratio | layout |
| Frames | Dropped of total decoded frames | `getVideoPlaybackQuality()` |
| Bitrate | Video + audio, per second of film: from the last 10 hls.js fragments, else WebKit/Chrome decoded byte counters, else the file's average for direct play | hls.js `FRAG_LOADED`, `webkitVideoDecodedByteCount` |
| Network | hls.js bandwidth estimate (not shown with the greedy cache, whose fragments mostly come from device storage) | `hls.bandwidthEstimate` |
| Last fragment | Size, fetch time and length of the most recent fragment | hls.js |
| Buffer | Seconds buffered ahead of and behind the playhead | `video.buffered` |
| Saved on device | Greedy cache: how much of the film is stored on this device | greedy feed |
| Server | Segments the encoder has ready ahead of the player, and whether it is resting (paced), finished or stopped (with its exit code) | server, below |
| Copy | Day 29: "On the NAS", or how much of a copy still downloading is there and what downloads it (`engine`: the opening engine, `qbittorrent`) | `playback-info` `downloading.holder` |
| PiP | Day 29: On, Offered (the button shows) or No | the player |
| Position / State | Position, speed, the conversion's start offset; playing or paused, `readyState`, stalls (`waiting` after the first frame) and source loads (each seek outside the buffer or recovery is one) | media element |
| Errors | Day 29: the last three media element errors or hls.js fatal errors, newest first (for example `mediaError: bufferAddCodecError`) | events |
| Session / Device | First 8 characters of the server session; HEVC, native HLS, MediaSource or ManagedMediaSource, iPhone app | capability checks |
| Version | Day 29: app.js's content version (`?v=`), which build the page runs | the page's script tag |

Day 29: the **NAS** row (open sessions and re-encodes across the household) is gone. It said how many other members
were watching, and five taps now put the panel in reach of every member. Day 29 review (merge desk, the follow-up
to PR #321): `/stats` answers `streams` and `encoding` to the admin only, so a member can't read the count from the
network tab either (`tests/test_d29_diagnostics.py`, fails before). The same follow-up:

* Mini player sits after Full screen on the bar. It appears at `loadedmetadata`, and placed before Full screen it
  pushed that button sideways under a finger reaching for it.
* Its accessible name is "Mini player", as its label (it was "Picture in Picture"; `tests/d29_pip.cjs` finds it by
  the new name).
* A held Enter on Options no longer counts as five taps: its repeated clicks have `detail` 0 and are ignored by the
  counter (keyboards open the panel with `I` or Ctrl+Alt+Shift+D).

Left for the next player round: on a phone in portrait the bar wraps one more row with Mini player on it
(`styles.css` `.player-options`); `tally.error` can hold the same error twice; the Version row shows `undefined` if
the script tag has no `?v=`.

### Server half

`GET /api/media/hls/{session}/stats` (any signed-in viewer; 404 once the session ends) answers for both session kinds
(`streams` and `encoding`, the household's counts, for the admin only since day 29):

```json
{"timeline": "vod", "encoder": "cuda", "running": true, "exit": null, "paused": false,
 "segment_seconds": 6, "fragments": 1180, "produced": 41, "requested": 37, "ahead": 3, "served": 38,
 "streams": 2, "encoding": 1}
```

`encoder` is `copy`, `cuda`, `nvenc`, `cpu`, or `null` before a VOD session's first fragment is asked for. Event
sessions report `produced`, `requested` and `ahead` in their 2-second segments and have no `fragments`/`served`.
The playback token is never included. The player asks at most every 2 seconds, one request at a time, and only while
the panel is open. Code: `vod.stats`, `transcode.hls_stats`, `app/routers/media.py` (registered before the segment
route, which would otherwise read `stats` as a file name).

## Validation (2026-11-18)

* `tests/test_playback_stats.py`: event session (copy encoder, lead, sign-in required, 404 after stop), VOD session
  (fragment count, no encoder before the first request, no token leak), unknown session.
* `tests/playback_stats.cjs`: names for every mode, encoder and `readyState`; keys reach the panel ahead of the
  error-panel and modifier bail-outs; Esc order; the timer stops on close; server polling interval; long press.
* Real browsers against a throwaway local server with generated 720p H.264 files: Google Chrome (direct play and
  remux via hls.js: 24 fps, 0 dropped frames, 2.8-3.0 Mbit/s, encoder "finished"), a 390×844 touch viewport (long
  press opens it; the clock does not switch), and Playwright Chromium without H.264 (the error screen still opens
  the panel and shows `hls.js mediaError: bufferAddCodecError` and the forced re-encode reason).

## Limits and next steps

* Safari's native HLS player exposes no fragment events, so Network and Last fragment are blank there; Bitrate falls
  back to WebKit's decoded byte counters.
* The TV app (`apps/tv-web`), Android, Roku and desktop apps have no panel yet.
* No history graph: the panel shows the current values only.
