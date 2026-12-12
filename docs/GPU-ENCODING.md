# GPU encoding (NVENC)

Status: **live in production** (NVENC/CUDA enabled since Day 9, measured 2026-11-16 on the host's RTX 2080 SUPER).
See [Deploy](#deploy) for the Compose and NVIDIA library copy setup used in production.

## Why

The owner streams over Tailscale from the NAS. When a film's video has to be re-encoded (HEVC or AV1
for a browser, 10-bit H.264, old MPEG-4, a forced conversion), libx264 is the heaviest thing the NAS runs.
CPU spikes from downloads, indexing or other viewers then slow every converted stream at once, and players
stall. The host has an idle RTX 2080 SUPER. Moving decoding, scaling and encoding onto it:

- takes the encode off the contended CPU (a 4K HEVC conversion drops from about 2 cores to 0.4);
- starts sooner (first fragment 1.5–6× faster) and runs 3–6× faster, so the greedy cache
  ([GREEDY-CACHE.md](GREEDY-CACHE.md)) fills sooner;
- gives a better picture at a similar or lower bitrate (see [Picture quality](#picture-quality)).

## Design

Code: `app/gpu.py` (detection, slots, fallback), `app/transcode.py` (`_video_args`), `app/vod.py`
(`_start_run`).

### Three encoders, best first

| Encoder | Decode | Scale / 10→8-bit | Encode | Used for |
| --- | --- | --- | --- | --- |
| `cuda` | NVDEC (`-hwaccel cuda`, frames stay on the GPU) | `scale_cuda …:format=nv12` | `h264_nvenc` | HEVC 8/10-bit, H.264 8-bit, VP9, AV1 (when `detect()` proves hardware AV1 NVDEC), MPEG-2 |
| `nvenc` | CPU | CPU (`scale`, `-pix_fmt yuv420p`) | `h264_nvenc` | sources NVDEC cannot decode on the host card (e.g., AV1 on Turing / Debian FFmpeg 5.1, 10-bit/4:2:2 H.264, MPEG-4 Part 2) |
| `cpu` | CPU | CPU | `libx264` | no GPU, GPU busy or failed, `CLEARSTREAM_GPU=off` |

Copied video (remux, HEVC to Apple clients, the keyframe-joined VOD path) never touches the GPU;
only its audio is converted, as before.

### Detection (once, real encodes)

`gpu.detect()` does not trust `ffmpeg -encoders`: the Debian ffmpeg lists `h264_nvenc` whether or not a
device or driver is present. It:

1. skips everything if `CLEARSTREAM_GPU=off`, ffmpeg is missing or `/dev/nvidiactl` does not exist;
2. encodes 0.5 s of video with `h264_nvenc` and the **session options** (`-preset p6 -tune hq -rc vbr -cq …
   -bf 0 -forced-idr 1`), so a driver too old for them fails here and not at Play;
3. encodes a 10-bit HEVC sample with `hevc_nvenc` (falling back to an 8-bit `h264_nvenc` sample on cards without
   10-bit HEVC encode so NVDEC detection is not gated on `hevc_nvenc`), then decodes it with NVDEC and converts it
   with `scale_cuda` back into `h264_nvenc`, and probes a tiny 1-frame AV1 IVF sample to gate `decode_av1` on actual
   hardware AV1 NVDEC support. That proves the whole `cuda` path, and it also compiles `scale_cuda`'s kernels into
   `CUDA_CACHE_PATH` before the first viewer needs them.

Detection starts in the background on the first `transcode.probe` (the library warm-up probes files at
startup), so in practice it has finished before anyone presses Play. A conversion that arrives while it is
still running waits up to 5 s for it, then uses the CPU. It took 6.5 s in a production-like container on a
loaded host, most of it the one-time kernel compile; with a warm cache it takes about 1.9 s.

### Per-session fallback

Each conversion walks `gpu.chain(info)`. `gpu.Encoder` wraps the ffmpeg process and quacks like the
`asyncio.subprocess.Process` the session code already used (`returncode`, `send_signal`, `kill`, `wait`):

- An encoder that exits **before writing any output** (no complete `seg*.m4s`/`gop*.m4s`, or no byte for
  the progressive stream) is replaced by the next one. `returncode` stays `None` meanwhile, so the waiting
  request just sees a slightly slower start (one ffmpeg start, about 0.5–1 s).
- A failure that names NVENC (`OpenEncodeSessionEx`, `InitializeEncoder`, `CUDA_ERROR…`) skips straight to
  `cpu`. A decode problem (`Impossible to convert…`, `Failed setup for format cuda`) tries `nvenc` first.
- A failure **after** output is a normal error: restarting another encoder would splice two encoders into
  one run, which is exactly what `app/vod.py` must never do ([IOS-PLAYBACK.md](IOS-PLAYBACK.md),
  "Seeks never mix two encoders").
- Slots: at most `CLEARSTREAM_GPU_MAX_SESSIONS` (default 4) GPU encodes run at once; beyond that the next
  session encodes on the CPU. GeForce drivers cap concurrent NVENC sessions per system, and anything else
  using them is covered by the fallback: the driver's "out of memory" refusal is treated as load, not as a
  broken GPU.
- Three consecutive GPU start failures (other than the session limit) switch the GPU off; the next
  conversion after 10 minutes re-runs detection.
- The wrapper drains ffmpeg's stderr continuously (the old code read one 64 KB chunk, so an
  error-spamming ffmpeg on a damaged file could block on a full pipe) and keeps the last 4 KB for logs.

Logs: `gpu encoding` (detection result), `gpu encode started` (encoder, file),
`gpu encoder failed before output; falling back` (encoder, stderr tail), and `hls session started` now
carries `encoder`. `gpu.status()` returns the detection result and slot use for a future diagnostics API.

### Segment boundaries do not depend on the encoder

The client cache keys on the fragment plan ([GREEDY-CACHE.md](GREEDY-CACHE.md)), so cuts must land at the
same times whichever encoder runs:

- The **plan** (`VodSession.boundaries`: the 6-second grid, or indexed source keyframes for copied
  video) is computed from the duration and source file only. It is identical for GPU and CPU sessions.
- **Cuts** come from forced keyframes, `expr:gte(t,n_forced*K)` with K = 6 (VOD) or 2 (legacy HLS and
  progressive), passed unchanged to both encoders. NVENC marks only IDR frames as keyframes, so it gets
  `-forced-idr 1`; FFmpeg's HLS muxer cuts at the first keyframe at or after each target time, as with libx264.
- **No B-frames** (`-bf 0`, as libx264's `-tune zerolatency`): decode and presentation times stay equal,
  so the decode-time rewrite in `vod._movie_timestamps` and the exact track contiguity at cuts behave as
  with libx264. NVENC lookahead stays off, so it inserts no scene-cut keyframes either.
- Verified: every fragment duration of a 60 s GPU run equals the CPU run's on every measured file
  (`same_grid` in the tables below), and `tests/test_gpu.py::test_real_nvenc_cuts_segments_where_libx264_does`
  (opt-in, real GPU) checks it too.

What does differ is the fragment **content** (bytes, bitrate). Fragments from different encoder runs
already sit side by side in the greedy cache after seeks, and Media Source handles those joins; a GPU
and a CPU run of the same file are the same kind of seam. Within one run the encoder never changes.

### Output size: fit 1920×1080 (changed for the CPU too)

The old CPU path scaled anything taller than 1080 lines to `scale=-2:1080`. Wide 4K (3840×1606) became
2583×1080, which exceeds H.264 level 4.1 (8192 macroblocks). libx264 wrote it anyway, out of level; NVENC
refuses (`InitializeEncoder failed: invalid param (8): Invalid Level`). Both encoders now fit the video
into 1920×1080 (`force_original_aspect_ratio=decrease:force_divisible_by=2`) when it is wider or taller:
3840×1606 → 1920×802, 2560×1080 → 1920×810, 3840×2160 → 1920×1080. Smaller sources are never upscaled.
This is a deliberate change to CPU output for scope/ultra-wide films: level-correct for phones, and
cheaper to encode.

### Encoder settings

| | libx264 (unchanged) | h264_nvenc |
| --- | --- | --- |
| VOD (iPhone / greedy cache, 6 s) | `ultrafast`, CRF 23, `-threads 2`, max 8 Mbit/s | `p6`, `-tune hq`, VBR `-cq 25`, max 8 Mbit/s, `-spatial-aq 1`, `-bf 0` |
| Legacy HLS / progressive (2 s) | `veryfast`, CRF 21 | same as above without the 8 Mbit/s ceiling |

Both: High profile, level 4.1, 8-bit 4:2:0, forced keyframes as above, audio unchanged.

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `CLEARSTREAM_GPU` | `auto` | `auto`: use the GPU when the startup test encode passes. `off`: always libx264. |
| `CLEARSTREAM_GPU_DECODE` | `auto` | `off`: decode on the CPU, encode on the GPU (skips the `cuda` encoder). |
| `CLEARSTREAM_GPU_MAX_SESSIONS` | `4` | Concurrent GPU encodes; more sessions use the CPU. |
| `CUDA_CACHE_PATH` | `<data_dir>/cuda-cache` (fallback `$TMPDIR/clearstream-cuda-cache`) | Compiled CUDA kernels. Persists across container recreates in `data_dir` (or Compose's `/cache/cuda`), avoiding a ~3.5 s JIT recompile that can push startup past `READY_TIMEOUT` (5 s). |

They are read from the environment in `app/gpu.py` (not `app/config.py`), so tests and tools can switch
them without building a `Settings`. The test suite forces `CLEARSTREAM_GPU=off` (`tests/conftest.py`).

## Deploy

Docker on the host has only `runc`; nvidia-container-toolkit is not installed (installing it needs root).
None is needed: the container gets the NVIDIA device nodes plus a **copy** of the driver's user-space
libraries, mounted read-only. Proven in a throwaway container with the production hardening
(`--read-only`, `--cap-drop ALL`, `no-new-privileges`, 64 MB `/tmp`, uid 1000) and the production image.

Why a copy, not bind mounts of `/usr/lib/x86_64-linux-gnu/libcuda.so.580.82.09` etc.: after a driver update
those versioned files disappear, and a bind mount of a missing file stops the container from starting. A
stale copy only fails the NVENC test encode, and Clearstream encodes on the CPU until the copy is refreshed.

Files:

- `deployment/gpu/install-nvidia-libs.sh [--check] [DEST]` copies `libcuda`, `libnvidia-encode`,
  `libnvcuvid`, `libnvidia-ptxjitcompiler` and `libnvidia-gpucomp` (about 230 MB) for the loaded kernel
  driver into `DEST` (default `~/.config/clearstream/nvidia-libs`), with their `.so.1` names and a
  `DRIVER_VERSION` file, replacing the old copy atomically. `--check` exits 1 if the copy does not match the
  loaded driver.
- `deployment/gpu/docker-compose.gpu.yml`: the keys to merge into `services.app` (also valid as an extra
  `-f` override):

  ```yaml
  services:
    app:
      devices:
        - /dev/nvidiactl:/dev/nvidiactl
        - /dev/nvidia0:/dev/nvidia0
        - /dev/nvidia-uvm:/dev/nvidia-uvm
        - /dev/nvidia-uvm-tools:/dev/nvidia-uvm-tools
        - /dev/nvidia-modeset:/dev/nvidia-modeset
      environment:
        LD_LIBRARY_PATH: /usr/local/nvidia/lib
        CUDA_CACHE_PATH: /cache/cuda
        CLEARSTREAM_GPU: auto
      volumes:
        - type: bind
          source: ${NVIDIA_LIBS:-/home/user/.config/clearstream/nvidia-libs}
          target: /usr/local/nvidia/lib
          read_only: true
          bind:
            create_host_path: false
  ```

- `deployment/app-update.sh` now also refuses an update whose Compose file lists `/dev/nvidia*` devices
  that do not exist on the host (the container would not start), refuses when the libraries directory is
  missing, and warns when the copy is stale.

Steps (the integrator, on nas):

1. Deploy an image containing this change (no Dockerfile change: the Debian ffmpeg 5.1 already has
   `h264_nvenc`, NVDEC and `scale_cuda`).
2. `clearstream-nas/deployment/gpu/install-nvidia-libs.sh`
3. Merge `deployment/gpu/docker-compose.gpu.yml` into `services.app` of the reviewed
   `/home/user/.config/clearstream/docker-compose.yml` (keep the existing volumes and environment;
   these are additions).
4. `clearstream-nas/deployment/app-update.sh --check /home/user/.config/clearstream/docker-compose.yml /home/user/.config/clearstream`
   then the same without `--check`.
5. Verify: `docker logs clearstream-app 2>&1 | grep '"gpu encoding"'` shows `"encode": true, "decode": true`
   shortly after start; play a HEVC film in a browser and look for `gpu encode started` with
   `"encoder": "cuda"`; `nvidia-smi` lists an `ffmpeg` process while it plays.

Rollback: remove the merged keys (or set `CLEARSTREAM_GPU: off`) and run `app-update.sh` again.

After an NVIDIA driver update and reboot: run `install-nvidia-libs.sh` again and restart the app. Until
then GPU encoding is off (log: `NVENC test encode failed`), and playback continues on the CPU. If the
kernel driver fails to load at all, the device nodes are missing and the container cannot start with the
`devices` keys: `app-update.sh` refuses such an update; for a container that is already configured,
remove the GPU keys or fix the driver.

## Measurements

All measurements ran on nas (RTX 2080 SUPER, driver 580.82.09, 8 CPU threads) in a throwaway
container from the production image `clearstream-nas:rackett-compat-20261028` (Debian ffmpeg 5.1.9) with the
production hardening and the copied driver libraries. Library files were mounted read-only; the running
`clearstream-app` and its Compose file were not touched. Other agents' encodes kept the host busy
(1-minute load 16–34, heavy iowait), which is the contended situation this change is for, so
absolute times are noisy; the ratios are consistent with earlier runs on a quieter host.

### Speed and CPU (VOD profile, 60 s of film from 10:00)

`python3 scripts/gpu_bench.py --image IMAGE --start 600 --seconds 60 FILE...` (since day 15 a GPU bench runs only
this way, from the host behind the kit's GPU gate, in a container of the release image: docs/SANDBOX.md "Day 15").
*First fragment*: time from starting ffmpeg to the
first complete 6-second fragment (what a viewer waits for after Play or a seek, excluding the HTTP and player
side). *CPU cores*: ffmpeg's CPU seconds divided by wall time. *Same grid*: every fragment duration equals the
CPU run's.

| File | Source | Encoder | First fragment | Speed | CPU cores | kbit/s | Same grid |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Larkspur S01E03 | HEVC 1920×1080 10-bit | cpu | 5.31 s | 2.5× | 1.24 | 3959 | yes |
| | | nvenc | 2.23 s | 6.0× | 2.24 | 3430 | yes |
| | | **cuda** | **1.12 s** | **7.9×** | **0.37** | 3511 | yes |
| Hollowmere (2019) | HEVC 3840×1606 10-bit | cpu | 5.51 s | 1.9× | 2.11 | 3153 | yes |
| | | nvenc | 5.00 s | 1.8× | 2.03 | 3803 | yes |
| | | **cuda** | **3.58 s** | **6.8×** | **0.37** | 4128 | yes |
| Crown of Embers S01E01 | HEVC 3840×2160 10-bit HDR10 | cpu | 6.76 s | 1.2× | 2.09 | 5647 | yes |
| | | nvenc | 4.73 s | 1.6× | 2.64 | 6832 | yes |
| | | **cuda** | **1.23 s** | **7.6×** | **0.53** | 6733 | yes |
| Skyline: First Day | HEVC 3832×1600 10-bit Dolby Vision/HDR10 | cpu | 9.17 s | 1.8× | 2.41 | 6620 | yes |
| | | nvenc | 5.20 s | 2.3× | 2.66 | 5761 | yes |
| | | **cuda** | **1.45 s** | **7.8×** | **0.39** | 5813 | yes |
| Glass Meridian 2049 | AV1 1920×800 10-bit | cpu | 1.64 s | 3.7× | 1.58 | 2776 | yes |
| | | **nvenc** | **1.41 s** | **5.4×** | 1.71 | 2553 | yes |
| | | cuda | fails: Turing NVDEC has no AV1 | | | | |

Readings:

- The full GPU path (`cuda`) is the win: 1.5–6× faster first fragments and 3–6.5× the throughput, at 0.4–0.5
  cores instead of 1.2–2.4. The CPU baseline is capped by libx264's `-threads 2` in the VOD profile; it is already
  slower than 2× realtime on 4K, so on a busy NAS it falls behind playback.
- `nvenc` alone (CPU decoding) helps 1080p but not 4K, where decoding 10-bit HEVC and converting it on the
  CPU is the bottleneck; it even uses more cores, because it is no longer held back by the encoder. It is the
  fallback for sources NVDEC cannot decode, where it still beats libx264 (AV1: 5.4× vs 3.7×).
- `gpu.chain` never picks `cuda` for AV1. The failing row is the benchmark forcing it.
- Exploratory runs earlier the same morning (lighter load, 60 s from 10:00) agreed: Larkspur CPU 4.6× / NVENC
  9.0× (CPU decode) / 6.7× (`cuda`, before the kernel cache, first fragment 4.6 s); Hollowmere 2.3× / 3.6× /
  7.9×. The `cuda` start penalty then was the 3.5 s `scale_cuda` kernel compile, removed by
  `CUDA_CACHE_PATH` and the detection warm-up (`nvdec+scale_cuda` start: 4.1 s uncached, 0.57 s cached).

### Picture quality

30 s from 15:00, SSIM and PSNR of the output against the source scaled to the output size
(`ffmpeg … ssim; psnr`). The NVENC rows used the `cuda` path with the settings Clearstream now uses
(`p6`, `-tune hq`, `-bf 0`, `-spatial-aq 1`, 8 Mbit/s ceiling); the libx264 rows are the current settings.

| File | Encoder | Settings | kbit/s | SSIM | PSNR (dB) |
| --- | --- | --- | --- | --- | --- |
| Larkspur S01E03 (1080p) | libx264 | VOD: ultrafast CRF 23 | 4417 | 0.98899 | 47.77 |
| | libx264 | legacy: veryfast CRF 21 | 4413 | 0.99225 | 48.94 |
| | NVENC | cq 23 | 5499 | 0.99388 | 50.03 |
| | **NVENC** | **cq 25 (chosen)** | **4155** | **0.99328** | **49.55** |
| | NVENC | cq 27 | 3007 | 0.99248 | 48.95 |
| Hollowmere (4K scope) | libx264 | VOD: ultrafast CRF 23 | 4202 | 0.96820 | 36.26 |
| | libx264 | legacy: veryfast CRF 21 | 3274 | 0.97191 | 36.38 |
| | NVENC | cq 23 | 5009 | 0.97300 | 36.39 |
| | **NVENC** | **cq 25 (chosen)** | **3737** | **0.97287** | **36.39** |
| | NVENC | cq 27 | 2605 | 0.97264 | 36.39 |

cq 25 beats both libx264 profiles on SSIM and PSNR at a lower bitrate than the VOD profile, and at a similar
bitrate to the legacy one (−6% on Larkspur, +14% on grainy Hollowmere). cq 27 matches libx264 veryfast quality at
20–30% less bitrate if Tailscale throughput ever matters more than picture. (Hollowmere's low PSNR is film grain
and 10-bit rounding against any 8-bit encode; the ranking is the same.) `p4` was within 0.0002 SSIM of `p6` and
only marginally faster, because decoding, not encoding, limits throughput.

### Detection and fallback in the real container

- Detection: 6.3 s with a cold kernel cache, 1.9 s warm; result "NVDEC decode, CUDA scaling and NVENC encode".
- Stale/missing driver libraries (empty `/usr/local/nvidia/lib`): detection fails in 0.07 s with
  "NVENC test encode failed: … Cannot load libcuda.so.1", and every session uses `cpu`.
- `scripts/vod_fuzz.py --ids 1,2,3,4 --cases 2 --seed 7` against a scratch media table of the four files
  above, GPU enabled: **16/16 cases clean** (both tracks present, audio audible where the source is,
  each track exactly contiguous across fragments, A/V start aligned, joined fragments decode without errors).
  HEVC runs used `cuda`, Glass Meridian (AV1) `nvenc`, as logged by `gpu encode started`.
- Wide 4K with the old `scale=-2:1080` (2583×1080) made NVENC fail with "Invalid Level"; the 1920×1080 box
  fixed it for every file above.
- Kinfall (2018, 2160p HEVC HDR) was dropped from the set: even libx264 ran at 0.19× with matroska EBML
  errors and missing HEVC references at 10:00, so the file looks damaged (a case for
  [LIBRARY-HEALTH.md](LIBRARY-HEALTH.md)), not an encoder result.

## Validation

- `tests/test_gpu.py` (ffmpeg faked): detection runs real test encodes and reports why it failed;
  per-source encoder choice; identical forced-keyframe expressions and HLS segment times for all three
  encoders in both profiles; `scale_cuda` keeps frames on the GPU without a software `-pix_fmt`; the
  1920×1080 box; VOD runs build the 6-second grid for every encoder; fallback ordering (NVENC failure →
  CPU, decode failure → NVENC), session-limit handling, no retry after output, switch-off after repeated
  failures and re-check, kill during startup, progressive-stream fallback before the first byte, and the
  HLS session reporting the encoder that ran.
- `CLEARSTREAM_TEST_GPU=1 pytest tests/test_gpu.py -k real` (real GPU): converts a synthetic 2560×1080
  10-bit HEVC clip with every available encoder and requires identical playlist segment durations and a
  1920×810 output. On the host's Ubuntu ffmpeg 4.4 (no `scale_cuda format=`) detection correctly reports
  NVENC without GPU decoding and compares CPU and NVENC.
- Full suite and `ruff check app tests scripts` pass.
- `scripts/gpu_bench.py` produced the tables above inside the production-like container.

## Decoder surfaces (2026-11-16)

Live timing on long films found that the `cuda` encoder (NVDEC decode → `scale_cuda` → NVENC) broke on some
library files. NVDEC decodes into a pool of at most 32 surfaces, which holds the stream's reference frames, one
surface per decoder thread and any extra frames requested. Frames held downstream by `scale_cuda` and NVENC's
queue come from the same pool. With FFmpeg's defaults (a decoder thread per core, no extra frames) the pool
ran dry:

- **Saltmarrow (1997), 3 h 15 min H.265:** "No decoder surfaces left", then "hardware accelerator failed to decode
  picture" for every frame. 20 s of film took **98 s** and ended with an error. Because the encoder had already
  written output, the per-session fallback did not apply, so this film would have stalled or shown corrupt
  pictures.
- **Sunfallow (2019), 2 h 27 min H.264** (converted when its copy index is not ready): every start failed with
  "Impossible to convert between the formats supported by the filter 'Parsed_scale_cuda_0' and the filter
  'auto_scale_0'". Each start then fell back to `nvenc`, costing one failed ffmpeg start.

`gpu.cuda_input()` now adds `-threads 2 -extra_hw_frames 12` to the input. The settings were chosen by
measurement inside the production container (ffmpeg 5.1.9, RTX 2080 SUPER, driver 580.82.09), using 20–30 s of
film at a random point and the session's NVENC settings:

| Input options | Sunfallow (H.264) | Saltmarrow (H.265) | Skyline 4K HDR (H.265) |
| --- | --- | --- | --- |
| none (before) | fails | 98 s, error | 11.3 s |
| `-extra_hw_frames 4` | fails | 3.7 s, error | 19.8 s |
| `-extra_hw_frames 8` | fails | 2.8 s, 1,106 decode warnings | 5.9 s |
| `-threads 2 -extra_hw_frames 8` | fails | 70 s, error | 3.9 s |
| `-threads 1 -extra_hw_frames 8` | fails | 98 s, error | 3.1 s |
| `-extra_hw_frames 16` (default threads) | fails: "Using more than 32 (36) decode surfaces" | | |
| **`-threads 2 -extra_hw_frames 12` (chosen)** | **3.4 s, clean** | **2.8 s, clean** | **3.1 s, clean** |

Then every GPU-decodable conversion in the library (44 files: H.265 8- and 10-bit, 1080p to 4K) ran with the old
and the new options at a random point. The new options were never worse. Saltmarrow went from an error after 14 s
to clean in 2.1 s. Most files got faster (for example 7.9 → 2.1 s and 9.1 → 3.5 s). Four files showed the same
few decode warnings with both settings, which come from the source files themselves. One 4K remux took about 45 s
either way: that is the library disk reading a high-bitrate file, not the GPU.
`tests/test_gpu.py::test_cuda_keeps_frames_on_the_gpu` pins the options.

## Day 9: CUDA decode threads (U9-1)

**Finding (user team, U9-1).** On the deployed image with `--gpu`, Quality → Lower on the kit's H.264 films (640×360,
Constrained Baseline, level 3.0) gave about 28 s of black (playlist 503 three times), then sound under a frozen
picture: the `low` session's only segment held 21 video frames (0.875 s) and 240 s of audio. ffmpeg printed `No
decoder surfaces left`. The GPU re-encode that repairs a damaged film failed the same way (`segments: 1`; the player
skipped 0:58–1:13 instead of repairing it). The same command without `-threads 2` gave good segments.

**Cause.** It is not the thread count. The NVDEC pool is (measured, FFmpeg 5.1.9, RTX 2080 SUPER, driver 580.82.09):

    surfaces = stream references + reorder frames + 5 working surfaces + decoder threads + -extra_hw_frames   (max 32)

Above 32 the decoder doesn't open (`cuvidCreateDecoder … CUDA_ERROR_INVALID_VALUE`; the session falls back to
`nvenc`, one lost start). Below what the pipeline holds, it runs dry. What it holds depends on `scale_cuda`: when there
is nothing to do (same size, already nv12: 8-bit video inside the target box), FFmpeg 5.1's `scale_cuda` passes the
decoder's own surface on (its `passthrough` option, on by default), and NVENC's input queue then keeps about 16 of
them. A stream with one reference and no B-frames (Constrained Baseline) gets 1 + 5 + 2 + 12 = 20 surfaces, so it
decodes 20 frames and then fails every frame; with `-max_error_rate 1` ffmpeg keeps going and writes the audio alone.
Without `-threads 2` FFmpeg uses a thread per core (8 here), which happened to add enough surfaces. Profile and level
matter only through the reference count. On 2026-11-16 the settings were chosen on Saltmarrow, Sunfallow and a 4K HDR
film and swept over 44 HEVC files; Saltmarrow (8-bit HEVC, passed through) and Sunfallow (4 references + 2 reorder) had
enough, and no one-reference H.264 was in the set.

**Measurements** (the app's own `hls_args` for the `cuda` encoder, built in the release image `release-0283f89`;
20 s of film at a random point unless noted, by `-t` before `-i`; the right column only appends `:passthrough=0` to
`-vf`; frames counted with `ffprobe -count_packets` over init + segments; media read-only, one run at a time):

| Input | Profile, refs + reorder | Now (`-threads 2 -extra_hw_frames 12`) | With `passthrough=0` |
| --- | --- | --- | --- |
| Kit "Sandbox Long MKV Film", `low` and `auto` | CBP 640×360, 1 + 0 | **21 of 480 frames**, 28,149 surface errors | 481 of 481, 1.2 s |
| Kit "Sandbox Test Film" (MP4), `low` and `auto` | CBP 640×360, 1 + 0 | **20 frames** | — |
| Kit "Sandbox Damaged Film", repair from 0:55 (25 s), `auto`/`low` | CBP 640×360, 1 + 0 | **21 of 600 frames** | 601 of 601 |
| Generated 6 s clip (libx264 baseline, `-refs 1`) | CBP, 1 + 0 | **20 of 144 frames** | 144 of 144 |
| Kit HEVC 10-bit films ("Long HEVC", "Night of the Living Dead"), `low`/`auto` | Main 10 | clean | clean |
| Library: Carnival of Souls (1962), forced re-encode | CBP 1080p, 1 + 0 | **20 of 480 frames**, 76,575 errors, 39 s | 480 of 480, 3.0 s |
| Library: Paperhand (2026) | Main 1080p, 3 + 1 | clean (also 60 s: 1,440 of 1,440), 4.1 s | clean, 3.0 s |
| Library: Sunfallow (2019), the 2026-11-16 case | High 1920×944, 4 + 2 | clean, 3.4 s | clean, 2.7 s |
| Library: Saltmarrow (1997), the 2026-11-16 case | HEVC 8-bit 1920×816 | clean, 2.9 s | clean, 2.6 s |
| Library: Skyline 4K DV/HDR (15 s), the 2026-11-16 case | HEVC 10-bit 2160p | clean, 3.0 s | clean, 2.6 s |
| Library: Fuller's Landing (1990), 720p | High, 7 + 2 | clean, 2.1 s | — |

Pool boundaries on the kit's one-reference film with the pass-through on: 20 surfaces (the current options) fail
completely; 21 gave 52 errors in 60 s, 22 was clean in 60 s but gave 53–114 errors in other 20 s runs, 24 and more were
clean. `-threads 1` is worse (19). On Fuller's Landing (9 + 5 + 2 = 16 before extra frames) `-extra_hw_frames 16`
reached exactly 32, and 18 no longer opened the decoder. So no fixed `-threads`/`-extra_hw_frames` pair is safe for
both: covering a one-reference stream with a margin needs at least 18, which caps a stream at 9 reference + reorder
frames (now 13).

**Fix (proposal P1, for the server quality team, `transcode._video_args`):** `passthrough=0` on the CUDA scale, so it
copies each frame into its own pool and the decoder surface is free at once:

```python
        return [*args, "-vf", f"scale_cuda={box + ':' if fit else ''}format=nv12:passthrough=0"]
```

It costs one GPU copy per frame; every run in the table was as fast or faster with it. `gpu.cuda_input()` stays as it
is (`-threads 2 -extra_hw_frames 12`, the 2026-11-16 choice): with the copy, the pool only has to hold the stream, and
those numbers fit up to 13 reference + reorder frames. Trickplay (`trickplay.chunk_args`) always resizes and
downloads its frames, so it never passes a surface on (checked: 12 of 12 tiles on the kit's H.264 and HEVC). Tests
to update with P1: `tests/test_gpu.py::test_cuda_keeps_frames_on_the_gpu` (two exact `-vf` strings),
`tests/test_d8_server.py::test_low_fits_480p_at_1_mbit_on_every_encoder_with_auto_s_keyframes` (`endswith`) and
`::test_a_small_film_is_never_scaled_up` (exact string); then drop the `P1` strict-xfail marks in
`tests/test_d9_gpu.py`.

**Tests** (`tests/test_d9_gpu.py`): the `cuda_input()` options and where they go (passing); the rule that every CUDA
scale has `passthrough=0` (strict xfail until P1); real encodes, opt-in with `CLEARSTREAM_TEST_GPU=1`: a generated
one-reference baseline H.264 in `low` and `auto` must write all 144 frames (strict xfail until P1) and a 10-bit HEVC
must stay clean (passing). Run in the release image with the GPU: 8 passed, 7 xfailed as the checkout is; with P1
applied to a private copy of `transcode.py`, all 7 xfails passed (reported as strict XPASS).

**Production impact (read-only, 2026-11-22).**
- Library: 122 files have stored plans; 47 are 8-bit H.264/HEVC inside 1920×1080, the ones a CUDA forced re-encode
  passes through (39 of them still on disk). All 47 are copied in `auto`, so only a re-encode reaches the GPU decoder:
  the player's repair of a damaged stretch, a missing copy index, or `low`. `low` resizes every library file (the
  smallest is 1280×688), so it never passes through there. By reference count (`trace_headers` on the first frame):
  **Carnival of Souls (1962)** is one-reference and broken on any CUDA re-encode (played once); **Paperhand (2026)**
  (3 + 1) is two surfaces from the edge and measured clean; the other 37 have 6–9 and are clean. The kit's H.264
  films are all one-reference.
- Sessions: the production container's log starts at the 12:56 deploy (each deploy recreates it). Since then there
  were two `cuda` encodes, both 10-bit HEVC (not at risk), and no `No decoder surfaces left` line. Older sessions
  can't be counted: their logs went with the old containers. The one damage report (`media_damage`) is a 10-bit HEVC
  film, not at risk.

**Proposal P3 (not built; `transcode.py` and `gpu.Encoder`):** end an encode that writes no video. Today a run that
loses its picture keeps writing audio: ffmpeg cuts HLS segments only at video keyframes, so the session sits on one
growing segment (240 s of audio here) and the player shows a frozen frame. Two cheap signals, either enough:
1. `gpu.Encoder._drain` already reads all of stderr: count `No decoder surfaces left` and `hardware accelerator
   failed to decode picture`; past about 50 in one run, treat it as a GPU fault (`gpu.failed`, which counts towards
   the switch-off) and end the run.
2. In the HLS monitor, read the newest segment's video `trun` sample count (a few bytes of the `moof`): a segment, or
   20 s of encoder wall time without a new one while the encoder runs, with fewer than half the frames its duration
   needs, ends the run the same way.
On such an end, a session that has written nothing playable restarts on the next encoder (`nvenc`), as a failed start
does now; one that has, ends with the `low_ended`/422 path so the player asks again instead of playing on with sound.

**Not done:** no change to `cuda_input()` itself. Raising `-extra_hw_frames` to 16 would cover the films measured
here without P1 (kit and Carnival clean at 24 surfaces) but with a two-surface margin, and it would close the GPU
decoder to every stream above 9 reference + reorder frames, the library's 72 10-bit HEVC files included, which weren't
measured. Kept only as a fallback if P1 can't ship. After P1, `-extra_hw_frames 4` would open the decoder for
16-reference H.264 too (a generated 16-reference clip: 12 doesn't open, 4 is clean; kit, Carnival, Saltmarrow and the 4K
HDR film were clean at 4 with P1); it needs the 44-file sweep before it changes.

## Limitations and next steps

- **Live in production since Day 9.** Production runs with the GPU Compose override and host driver copy from [Deploy](#deploy).
- **HDR** sources are converted to 8-bit SDR without tone mapping, as on the CPU path before (washed-out
  colours on HDR10/Dolby Vision films). A GPU tone-mapping filter (`tonemap_opencl` or libplacebo) is a
  possible follow-up; Dolby Vision profile 5 needs its own handling either way.
- **Encode slot limits.** Since the 2026-11-17 live audit (two GPU sessions used about 25% of NVENC), re-encoding
  event-HLS sessions follow the GPU: `transcode.max_hls_encodes()` allows `CLEARSTREAM_GPU_MAX_SESSIONS` (default 4)
  when NVENC works and 2 on the CPU; `CLEARSTREAM_MAX_HLS_ENCODES` overrides both (docs/STREAMING.md, "Start speed").
  `vod.MAX_RUNS = 3` and `transcode.MAX_SESSIONS = 4` are unchanged: `MAX_RUNS` also bounds the 3 GB RAM disk.
  (Day 11: `MAX_RUNS` is replaced by a byte budget; see [STREAMING.md](STREAMING.md) "Day 11: native-VOD runs by
  size".)
- Detection runs once per process. A GPU that disappears later (driver reset) is caught by the per-session
  fallback and the switch-off after three failures, then re-checked every 10 minutes.
- Only NVIDIA. Intel QSV/VAAPI are listed by the image's ffmpeg but not used.
- The settings are environment variables read in `app/gpu.py`, not fields of `app/config.py`.

### P1 landed (lead, day 9)

`transcode._video_args` now builds the CUDA scale as `scale_cuda=…format=nv12:passthrough=0`. The four string
assertions in `tests/test_gpu.py` and `tests/test_d8_server.py` were updated, and the strict-xfail marks in
`tests/test_d9_gpu.py` removed (its real-GPU cases run with `CLEARSTREAM_TEST_GPU=1`). P2 (fewer extra frames) and
P3 (a watchdog that ends an encode writing no picture) stay open. (Day 10: P3 landed, below.)

## Day 10: a watchdog for a lost picture

Server team, day 10 (proposal P3 above; `app/transcode.py` `Conversion`). P1 fixed the cause measured on day 9, but
any stream whose pool still runs short (more than 13 reference + reorder frames, a driver change, a filter that holds
surfaces) would again play sound under a frozen picture: ffmpeg cuts HLS segments only at video keyframes, so the
session sits on one growing segment.

**What it does.**
- `Conversion._drain` already reads all of a run's stderr. On a `cuda` run it now also counts `No decoder surfaces
  left` and `hardware accelerator failed to decode picture` lines (`_SURFACE_ERROR`), with ffmpeg's `Last message
  repeated N times` after one of them (`_watch`). **50 within 10 s** (`SURFACE_FAULT_LINES`, `SURFACE_FAULT_SECONDS`)
  end the run: it is killed and marked `picture_lost`. A clean CUDA run prints none. The day-9 U9-1 runs printed
  thousands (28,149 in one 20 s run), and the 22-surface boundary case printed 53–114 in 20 s, about one lost frame in
  five. The 10 s window means sporadic errors spread over a long film end nothing.
- **Nothing playable written yet** (no complete segment; `-hls_flags temp_file` renames a segment into place only
  when it is whole): the conversion starts again on the next encoder without `cuda`, which is `nvenc` (CPU decoding,
  NVENC encoding). The audio stage is kept. On a GPU-only `low` the CPU is still never used.
- **Output already out:** the conversion ends there, as an encoder that stops after output always has (day 5).
  Event HLS answers 404 with `X-Clearstream-Ended: encoder`, and a GPU-only `low` adds `X-Clearstream-Quality: auto`
  (`gpu_ended`), so the player starts again where it was, with the copy. Native VOD answers the same way
  (`vod._from_run`). The film is not marked `low_failed`: its next start fails on `cuda` before output and plays on
  `nvenc`.
- **Not counted against the GPU** (`gpu.failed`): it is this stream's surface pool, and NVENC works. Three such films
  would otherwise have switched the GPU off for the family.
- Signal 2 of P3 (the newest segment's `trun` sample count) was not built. Signal 1 catches every case measured, and
  it costs nothing: the lines are already read.

**Validation** (`tests/test_d10_server.py` section 2, 7 tests):
- With fake encoders: lost before output, so it restarts on `nvenc` and doesn't count against the GPU; lost after
  output on `low` and `auto` chains, so it ends with `gpu_ended` set only for the GPU-only chain; 24 surface errors
  end nothing; the window and the repeat count (`_watch`); and the route: an event `low` answers `/stats` 404 with
  `X-Clearstream-Quality: auto`, and a forced `auto` with `X-Clearstream-Ended: encoder` only. On 8996f13
  (`scripts/sandbox/on-head.sh`) every one of these fails (the runs went on for 30 s).
- **Real GPU** (`CLEARSTREAM_TEST_GPU=1`, release image `clearstream-nas:release-e07ca43`, Python 3.12, FFmpeg 5.1,
  RTX 2080 SUPER, the sandbox's device and driver-library mounts): a generated 20 s one-reference baseline H.264,
  converted with P1 undone (`passthrough` on, the U9-1 case). With the watchdog, the `cuda` run is ended and `nvenc`
  writes **480 of 480 frames, 1.5 s in all**. The same test on 8996f13's code: the `cuda` run went to the end with
  exit 0 and `No decoder surfaces left` all along, and `nvenc` never ran. `tests/test_d9_gpu.py`'s three real tests
  pass in the same run (4 passed).

**Limits.**
- A run whose picture is lost after output ends the session at that spot. The player's restart there costs one
  failed `cuda` start (well under a second at decode speed) before `nvenc` takes over. A per-film "skip `cuda`" mark
  would save that and is not built. (Day 11: built, below.)
- Only the CUDA decoder's own words are watched. A picture lost any other way (a filter error that doesn't print,
  NVENC writing empty frames) is not caught. That needs signal 2.

## Day 11: a per-film skip-cuda mark

Server team, day 11 (the day-10 limit above). Code: `app/transcode.py` (`mark_cuda_lost`, `skips_cuda`,
`load_cuda_lost`, `encoders`, `Conversion(picture_out=…)`, `start_hls`, `_stream`), `app/vod.py` `_start_run`,
`app/routers/media.py` `_cuda_mark` (called by `hls_session` and `transcoded`). Tests: `tests/test_d11_server.py`
section 1 (4).

**The problem.** When the day-10 watchdog ended a `cuda` run after output, the session ended there and the player
started again at that spot. That restart went to `cuda` first once more: its picture was lost again (another 50 surface
errors, a killed run), and only then did `nvenc` take over. The same happened at every later start of that film, on
any screen and on any day, because nothing was remembered.

**What it does.**
- When the watchdog ends a `cuda` run (`picture_lost`), the conversion calls `picture_out`, which marks the film
  (`mark_cuda_lost(path)`). The mark is set both before output (where the run moves to `nvenc` at once, as on day
  10) and after it (where the session ends).
- `encoders(info, path)` leaves `cuda` out of the chain for a marked film. Event HLS, native VOD runs and the
  progressive `/transcode` stream all start on `nvenc` (CPU decoding, NVENC encoding), and a GPU-only `low` runs on
  `nvenc` alone. Every other film still starts on `cuda`.
- **Not counted against the GPU** (`gpu.failed`), as on day 10. The cause is this film's stream running NVDEC short,
  not the GPU.
- **Persisted like the `low` failure mark**: a `probe_cache` row `["cuda-lost", path]` with `{"at": wall time}`,
  written off the event loop. A restart reads it once per film: the first re-encode start of that film
  (`_cuda_mark` → `load_cuda_lost` in a worker thread) reads it, and later starts use memory only. A read that fails
  (a busy disk) is tried again at the next start.
- **How long it lasts: `CUDA_LOST_SECONDS`, 30 days.** The mark is a cost trade, not a safety rule. A marked film
  costs CPU decoding: about 2–2.7 cores instead of 0.4–0.5, and a slower first fragment on 4K, per "Speed and CPU"
  above (`nvenc` against `cuda`). Every surface fault measured so far was on H.264 (U9-1), and `nvenc` ran even a
  1080p 10-bit HEVC at 6× in that table. A driver or FFmpeg update may fix the pool, so the mark should not last for ever. In memory at most 1024 films are kept; in
  SQLite each film has one row, replaced in place.
- **A stalled disk never holds up a start.** The read waits at most `CUDA_MARK_WAIT` (1 s), then the start goes on
  without the mark: the day-10 path, which costs one `cuda` start that loses its picture. A WARNING says so.

**Validation** (`tests/test_d11_server.py` section 1; on 17f19d3 every one fails, `scripts/sandbox/on-head.sh`):
- Conversion with fake encoders: a `cuda` run that loses its picture before output marks the film. Then `encoders`
  gives `[nvenc, cpu]` for it (`[nvenc]` for a GPU-only `low`), another film still gets `[cuda, nvenc, cpu]`, the GPU's
  failure count stays 0, and the mark ends after `CUDA_LOST_SECONDS`.
- SQLite: the mark is written. After memory is cleared (a restart) it is read back, a 31-day-old mark is not, and a
  film is read only once.
- **Route** (event HLS, a forced re-encode): a `cuda` run loses its picture after writing two segments, and the session
  ends. The player's restart there then runs **`nvenc` at once**: encoders started `[cuda, nvenc]`, against
  **`[cuda, cuda]`** on 17f19d3, which went to `cuda` and lost the picture again. After a restart (memory cleared),
  the stored mark is read by the route and the start goes straight to `nvenc` again.
- A read stuck for 1 s (a stalled disk) costs the start at most the 0.2 s wait the test sets.
- Shared tests updated: `tests/test_d10_server.py::test_route_an_event_low_whose_picture_is_lost_tells_the_player_to_play_auto`
  now clears the mark between its two cases (the second one is the same film and would skip `cuda`).
  `tests/test_d10_review_server.py::test_a_low_that_fits_still_makes_room_as_before`'s fake `encoders` takes the new
  `path` argument. The `Recorder` fake in `tests/test_gpu.py::test_vod_run_uses_the_fragment_grid_with_any_encoder`
  accepts `picture_out`. (`vod._start_run` passes `picture_out` only when the chain has `cuda`, so the two
  `test_d5_playback` fakes needed no change.)
- No real-GPU run: the GPU path itself is unchanged (the chain only loses `cuda` for a marked film). Day 10's real test
  covers the watchdog.

**Limits.**
- The mark is keyed by the film's path, not its size and modification time. A file replaced under the same name keeps
  the mark (CPU decoding for up to 30 days) until it ends.
- A picture that the watchdog doesn't catch (signal 2 above) marks nothing.
- No admin view lists marked films or clears them. To clear one, delete its `probe_cache` row (`cache_key` starting
  with `["cuda-lost"`) and restart the app.

## Day 15: a real NVDEC out-of-memory

Server team, day 15 (docs/STREAMING.md "Day 15: server", item 4). PT-42 and PT-44 (docs/SECURITY.md "Day 13" and
"Day 14") classify a GPU out-of-memory from modelled stderr. This is the card's real stderr for the pentest's crafted
file, captured once so `gpu._GPU_MEMORY` is known to match it.

**Conditions.** 2026-11-23 21:15 UTC, host load 12-14 (other teams' test runs).
- Right before each run, `scripts/sandbox/gpugate.py check` exited 0: 0 stream requests in the last 10 minutes, and
  nothing streaming.
- `docker top clearstream-app` showed no ffmpeg, so no trickplay job.
- The RTX 2080 SUPER had 292 MiB of 8192 MiB in use, with encoder and decoder at 0 %, before and after.

**How.** Each run used a throwaway container (`srv15-gpucap`, removed by `--rm`) from `clearstream-nas:release-6124ead`,
never production:
- `--network none`, `--memory 4g`, `--cpus 2`;
- the `/dev/nvidia*` devices and the driver libraries mounted read-only, as `sandbox.sh up --gpu` does;
- the file `scratchpad/pt14/huge/huge8192.mkv`: HEVC Main 10, 8192×8192, yuv420p10le, 1 reference frame, 1.0 s, 9.7 MB.

The command lines came from the app's own functions, at `gpu.Encoder`'s `-loglevel error`:
- `cuda`: `gpu.cuda_input()` and `transcode._video_args(…, gpu.CUDA, …)`, with scale_cuda to 1920×1080;
- `nvenc`: CPU decoding, scale to 1920×1080, `h264_nvenc`.

Output went to `-f null`, at most 4 s. Script and raw JSON: `scratchpad/srv15/gpucap.py` and `gpucap-*.json`, not in
Git.

| run | exit | time | stderr (pointers as 0x0) |
|---|---|---|---|
| `cuda` | 1 | 1.43 s | `[hevc @ 0x0] decoder->cvdl->cuvidCreateDecoder(&decoder->decoder, params) failed -> CUDA_ERROR_OUT_OF_MEMORY: out of memory` · `[hevc @ 0x0] Failed setup for format cuda: hwaccel initialisation returned error.` · `Impossible to convert between the formats supported by the filter 'graph 0 input from stream 0:0' and the filter 'auto_scale_0'` · `Error reinitializing filters!` · `Failed to inject frame into filter network: Function not implemented` · `Error while processing the decoded data for stream #0:0` |
| `nvenc` | 0 | 4.88 s | (none) |

**What it shows.**
- NVDEC refuses the 8192×8192 10-bit stream's decoder with `CUDA_ERROR_OUT_OF_MEMORY` on an idle 8 GB card. This is
  not load: nothing else was on the GPU. The words are the modelled ones (tests/test_d13_security.py `DECODE_OOM`)
  plus the loader's `decoder->cvdl->` prefix.
- ffmpeg then decodes in software, and its 10-bit frames can't enter `scale_cuda`, so the run fails in the filter
  graph. Those lines name no GPU, which changes nothing: the first line names it.
- Classified by the release's `gpu.py`: GPU-named, out of memory, not broken, no size refusal, NVENC not named. So
  `gpu.failed("cuda", …)` returns False (try `nvenc` next) and counts nothing, which is the PT-42/PT-44 rule.
- The `nvenc` run (CPU decoding) plays the file. The crafted file's forced starts end on `nvenc`, whose success resets
  `memory_failures`, as modelled.

**Pinned:** `tests/test_d15_server.py::test_the_card_s_real_decode_out_of_memory_is_load_and_tries_nvenc` uses the
real stderr. It runs more starts than `FAILURE_LIMIT` and `MEMORY_FAILURE_LIMIT`: NVENC stays on with 0 failures. It
passes on HEAD too, because the classification was already right. No phrase in `gpu.py` changed; only its comment
cites the capture.

**Not measured:** where NVDEC's real memory ceiling lies (a size that decodes versus one that runs out). That would
take several decodes of other crafted sizes, and the brief allowed one of each.
