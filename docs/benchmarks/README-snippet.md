### Streaming performance: small local pilot

On 2026-11-30 we compared public Clearstream `5987123` with Jellyfin Server/Web
12.4.0 and Plex Media Server 1.43.5.11079-b3b13e506 / Web 4.162.1. Each played
the identical generated 60-second, 640×360 H.264/AAC MP4 in the same Chrome
158 browser on the same Linux host, through localhost, with matching server
limits (2 CPUs, 2 GiB RAM, no GPU). Each had one instrumented warmup, then three
rotated native-direct-play trials; normal browser/server/OS caches stayed warm.

| Metric, ms: median [range] | Clearstream OSS | Jellyfin | Plex |
|---|---:|---:|---:|
| Play click → first observed compositor frame callback | 38.3 [32.9–62.2] | 395.0 [334.5–429.3] | 140.9 [130.5–153.5] |
| Seek to 45s → next advancing frame callback | 112.9 [95.0–114.6] | 115.6 [111.8–115.8] | 124.3 [103.0–130.7] |
| Completed / attempted | 3/3 | 3/3 | 3/3 |
| Trials with >250ms callback gaps in 30s viewing | 1/3 | 1/3 | 0/3 |

Clearstream started sooner in all three rounds of this setup. Seek ranges
**overlap**. Clearstream's 266.7ms and Jellyfin's 283.3ms callback gaps had no
viewing buffering event or reported dropped frame; callback scheduling can
contribute to these gaps. Across all nine timed attempts there were zero
viewing `waiting`/`stalled` events, playback errors, timeouts or invalid trials.
Plex also had a 300ms gap in its separate warmup. These are browser callback
observations including application work, not isolated API timings, throughput,
or physical screen measurements. This n=3 warm local pilot does not test cold
caches, WAN, 4K, concurrency, subtitles, software/GPU transcoding or claimed Plex
accounts, and does not establish universal speed or stall-free playback.

This measurement qualifies public commit `5987123` only. The expanded Riptide,
subtitle and native-source candidate has not been timed against these products;
its changes cannot inherit the measured speed result. [Per-trial table](table.md)
and [standalone chart](comparison.html) preserve the observations.
