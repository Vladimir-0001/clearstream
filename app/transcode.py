"""On-the-fly conversion so library files play in any browser.

Browsers only decode a narrow set of containers and codecs (MP4/WebM, H.264/VP9/AV1, AAC/MP3/Opus).
Downloads are usually MKV, often with AC-3/E-AC-3/DTS audio or HEVC video. ``probe`` inspects a file
with ffprobe and picks the cheapest way to make it playable:

* ``direct``    - the browser can play the file as-is (served by ``/stream`` with byte ranges).
* ``remux``     - H.264 (or negotiated HEVC) is copied into MP4; only incompatible audio is converted.
* ``transcode`` - unsupported video is re-encoded to H.264 (10-bit AVC, MPEG-4 Part 2, ...).

Converted output is a progressive fragmented MP4 piped from ffmpeg, so it has no byte ranges; the
player seeks by restarting the stream at ``start`` seconds.

Safari (and therefore every iPhone/iPad browser) refuses media responses without byte ranges, so
Apple clients get the same conversion as HLS instead: ffmpeg writes fragmented-MP4 segments and an
event playlist into a per-session cache directory (``start_hls``), the player streams the playlist
natively, and the session is torn down when the player closes or goes idle.

Re-encoded video uses the NVIDIA GPU when one is available (``app/gpu.py``, docs/GPU-ENCODING.md) and
libx264 otherwise; both place keyframes identically, so segment boundaries do not depend on the encoder.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import json
import logging
import math
import os
import re
import secrets
import shutil
import signal
import subprocess
import threading
import time
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app import channels, gpu, health, jobs
from app.formats import MPEG_TS_SUFFIXES

log = logging.getLogger(__name__)

CHUNK_SIZE = 256 * 1024
PROBE_TIMEOUT = 20.0
PROBE_CACHE_ENTRIES = 256
MAX_SESSIONS = 4  # concurrent progressive conversions; each 1080p encode uses a few CPU cores
# HLS sessions. A session someone is watching is never stopped to make room for another (it used to be:
# with five viewers the least recently fetched stream was killed mid-film, its player re-encoded, and the
# cascade buried the server). Copying video is cheap; re-encoding is what the CPU cannot do many of at once.
MAX_HLS_SESSIONS = 12
MAX_HLS_ENCODES = 2  # re-encoding sessions on the CPU; with working NVENC see max_hls_encodes()
HLS_ACTIVE_SECONDS = 60.0  # touched this recently = someone is watching it

HLS_SEGMENT_SECONDS = 2
# Riptide Neon v2 Slice 3: opening segment length for Event-HLS transcodes (``-hls_init_time 1`` with matching
# opening keyframe at t=1 s, then normal ``HLS_SEGMENT_SECONDS`` thereafter). Cuts first-segment transcode frames in
# half (24 vs 48 frames at 24 fps) while preserving identical segment grids between ``auto`` and ``low``.
HLS_INIT_SECONDS = 1
HLS_LEAD_SEGMENTS = 20  # pause ffmpeg this many segments ahead (copied GOP lengths may vary)
HLS_KEEP_BEHIND = 90  # segments kept behind the player (3 min) before they are deleted
# Tear a session down when the player has not touched it for this long. hls.js reloads an event playlist every
# couple of seconds, and a paused player probes it every 30 s, so only a gone player stays silent this long
# (a closed tab used to hold its encoder, often an NVENC slot, for over three minutes).
HLS_IDLE_SECONDS = 75.0
# Day 34 P0 (docs/STREAMING.md "Day 34 P0: a reopened app"): a page that leaves with its film paused (an iPhone's app
# switch or lock: iOS freezes its scripts, so nothing asks for 75 s) says so (POST .../park); an event session of such
# a page is kept this long from that word instead. It still goes sooner when another screen needs its place
# (``_make_room`` takes idle sessions first). No request ends the hold, not even the page's own (a hidden page's hls.js
# still reloads the playlist, its 30 s keepalive asks, requests are in flight when it closes): only the page's word that
# it is visible again does (POST .../back, ``unpark_hls``), and a page that never returns keeps it the whole time. The
# session ends at the later of that and 75 s after its last request. Native VOD has its own parking (vod.park).
HLS_PARKED_SECONDS = 600.0
# 12-28 (docs/STREAMING.md "12-28: a frozen page's player lets go"): a playlist read alone is no sign that anyone
# watches. iOS froze a Home Screen app's page with its film playing, and Apple's own player went on reading the event
# playlist every 31 s for 14 minutes (all night, unasked), a still image, no fragment, no /stats: the session stayed
# "in use" for every rule that asks (``last_access``: the hand-over to qBittorrent, the warm-ups' yield, the slots).
# Now a playlist read keeps a session only this long after its last sign of life (``heard_at``): a fragment or the
# init section, a /stats ask, the page's park or back, a start or reuse, or a read its page marks as its own
# (``X-Clearstream-Keep: 1``: the web page's paused 30 s probe; Apple's player can't send it). After that the session
# is idle for every 60 s rule and the reaper ends it 75 s later (or when a park's hold ends, if later).
HLS_PLAYLIST_ONLY_SECONDS = 240.0
# 12-28 (the lead's review of #1171): those 4 minutes only for a client that says, when it starts the session, that it
# keeps a real pause alive itself (``keep=1``: the web page's paused 30 s probe, the TV web app's paused /stats beat).
# The Android TV and Roku apps beat /stats only while playing, and their paused player only reloads a growing
# playlist; nor can an installed older version of any app say ``keep``. Their bare playlist reads keep a session this
# long instead: a 30-minute pause stays as before, and an all-night ghost still ends.
HLS_PLAYLIST_ONLY_OTHER_SECONDS = 1800.0
# Day 37 audit: the hold above is the session's life, not its treatment. A parked session is paused (SIGSTOP), first in
# line for reclaim and left out of health.busy() only while its player is not fetching fragments: one asked for after
# the park (its POST .../back was lost, a phone waking before its Wi-Fi; or a page playing out of sight) makes it a
# playing session again for this long, and the hold still stands for a return. Playlist reloads don't count.
HLS_PARK_LIVE_SECONDS = 20.0
# #508 review m1: fragments asked for in the first seconds after a park are a paused page's buffer-ahead finishing (the
# player fills its buffer goal), not a player playing: they don't count.
HLS_PARK_SETTLE_SECONDS = 2.0
HLS_START_TIMEOUT = 8.0  # how long one playlist request waits for the first segments before answering 503
# (the player retries the same encoder). Holding it longer met a proxy timeout live and sent the player into
# a needless re-encode.
HLS_SEGMENT_TIMEOUT = 5.0
# Minimum seconds of decoded audio needed before ``sound_unreadable`` (day 5) judges a soundtrack mostly rejected.
HLS_STARTUP_SECONDS = float(HLS_SEGMENT_SECONDS)
# Riptide Neon v2 Slice 3: release the first Event-HLS playlist as soon as ``init.mp4`` and segment 0 are atomically
# listed on disk with at least ``HLS_STARTUP_MIN_SECONDS`` past ``target`` (paired with the web player's early startup
# playlist refresh while ``fragments.length < 3``, which eliminates the targetDuration wait that previously required
# holding up to 1.5 s for 2 segments / 4 s). If a copy resume lands near the end of segment 0 (< 0.5 s left), wait up
# to ``HLS_STARTUP_HOLD`` for segment 1 so the player never opens on a sub-half-second sliver.
HLS_STARTUP_MIN_SECONDS = 0.5
HLS_STARTUP_SEGMENTS = 2
HLS_STARTUP_AHEAD = 2.0 * HLS_SEGMENT_SECONDS
HLS_STARTUP_HOLD = 1.5
HLS_STARTUP_LISTED = 2
# Day-13 review: the hold never runs into the playlist request's own HLS_START_TIMEOUT. It is skipped when it would
# end less than this before the request's deadline.
HLS_STARTUP_MARGIN = 0.5
# Fast startup probe flags for FFmpeg when ``probe()`` already verified stream codecs/dimensions on a headered
# container (Riptide Neon v2 Slice 3). Opt-in via ``FAST_PROBE`` only from ``start_hls()`` (which wires
# ``on_full_probe`` retry); Native VOD and progressive streams never receive unretried probe caps.
FAST_PROBE_SUFFIXES = (".mkv", ".webm", ".mp4", ".m4v", ".mov")
FAST_PROBESIZE = "1000000"
FAST_ANALYZEDURATION = "1000000"
FAST_PROBE = "_fast_probe"
FULL_PROBE = "_full_probe"
FAST_START = "_fast_start"
_EXTINF_RE = re.compile(rb"^#EXTINF:([0-9.]+)", re.M)
_HLS_FILE_RE = re.compile(r"^(?:index\.m3u8|init\.mp4|seg(\d{5})\.m4s)$")

DIRECT_CONTAINERS = {"mov,mp4,m4a,3gp,3g2,mj2", "webm"}
DIRECT_VIDEO = {"h264", "vp8", "vp9", "av1"}
DIRECT_AUDIO = {"aac", "mp3", "opus", "vorbis", "flac"}
COPY_AUDIO = {"aac", "mp3"}  # can be copied into MP4 as-is
# A forced re-encode (the player's `force=true`) converts the audio as well as the picture: it is the player's last
# try for a file this browser didn't play, or a copy damaged partway through, whose broken audio packets stop a
# browser's decoder as surely as broken video (docs/IOS-PLAYBACK.md "Day 3: player errors").
FORCED = {"copy_video": False, "copy_audio": False}
# ISO BMFF sources (a partial file's gate URL ends in the file's own suffix): their HEVC hvcC is copied verbatim.
MP4_SUFFIXES = (".mp4", ".m4v", ".mov")
COPY_PIX_FMTS = {"yuv420p", "yuvj420p"}
# Re-encoded video fits this box (H.264 level 4.1 allows 8192 macroblocks, about 1920x1080). Scaling wide 4K by
# height alone gave 2583x1080, which libx264 wrote out of level and NVENC refuses.
MAX_WIDTH, MAX_HEIGHT = 1920, 1080
# Day 39 (picture team, docs/PICTURE.md): HDR sources are tone mapped to SDR BT.709 when converted. Before, NVENC and
# libx264 wrote 8-bit pixels still tagged PQ/BT.2020, which every player showed washed out (grey blacks, pale skin).
# A copied HEVC Main10 stream keeps its HDR for the screens that asked for it (``hevc=true``).
HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}  # PQ (HDR10, HDR10+, Dolby Vision 8.1) and HLG
# The stream's colour, as ffprobe names it, stored in the plan's ``video`` for 10- and 12-bit sources (8-bit HDR is
# not a thing): plan key -> ffprobe stream key.
COLOUR_KEYS = {"transfer": "color_transfer", "primaries": "color_primaries", "matrix": "color_space"}
# PQ's light -> SDR: linear light at 100 nits peak, BT.709 primaries, Möbius curve (keeps SDR-range contrast and
# skin, rolls the highlights off; desat=0 keeps colour in bright skies). Floats: zscale's tone map input. Measured on
# the production image (RTX GPU, ffmpeg 5.1): +0.5 s to the first 2 s of one 4K PQ film, within noise on another;
# ~1.8-2.2x realtime on 4 threads.
TONEMAP = ("zscale=t=linear:npl=100:p=bt709,format=gbrpf32le,tonemap=tonemap=mobius:desat=0,"
           "zscale=t=bt709:m=bt709:r=tv,format=yuv420p")
TONEMAP_THREADS = "4"
SDR_TAGS = ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv"]
# NVENC -cq for both profiles: measured higher SSIM/PSNR than libx264 veryfast CRF 21 and ultrafast CRF 23 at a
# similar or lower bitrate (docs/GPU-ENCODING.md, "Picture quality").
NVENC_QUALITY = 25
# Day 8 (U6-5, docs/STREAMING.md "Day 8: server"): the ``low`` rendition for a slow link, asked with ``quality=low``
# on /hls. Always a re-encode: H.264 inside 854x480 (never scaled up) capped at 1 Mbit/s, AAC stereo at 128 kbit/s,
# keyframes where ``auto`` puts them. ``info | LOW`` marks a plan for it; ``_video_args``/``_conversion_args`` read it.
QUALITIES = ("auto", "low", "720", "1080")
LOW = {"copy_video": False, "copy_audio": False, "quality": "low"}
LOW_WIDTH, LOW_HEIGHT = 854, 480
LOW_VIDEO_CAP = ("-maxrate", "1M", "-bufsize", "2M")
LOW_AAC_OUTPUT = ("-c:a", "aac", "-profile:a", "aac_low", "-b:a", "128k", "-ac", "2", "-ar", "48000")
# Day 11 follow-up (U11-8, docs/STREAMING.md "Day 11 follow-up: server"): ``-ac 2`` spreads a mono soundtrack over both
# sides at -3 dB each (swresample's fixed 1/sqrt(2)), while a browser plays the copied mono track at full level on
# both: ``low`` was 3 dB quieter than the copy (-24.1 against -21.1 dBFS). This puts it on both sides at its own level.
MONO_TO_STEREO = "pan=stereo|c0=c0|c1=c0"
# Day 11 follow-up (U11-3): ``low`` of a film the copy plays is offered only when it is clearly smaller than the copy:
# its most (LOW_MOST_BPS: the 1 Mbit/s video cap, 128 kbit/s sound and the boxes; 1.13-1.17 Mbit/s measured) at most
# LOW_MARGIN of the file's own rate (its size over its duration). A 1.08 Mbit/s film's ``low`` came out at 1.13 Mbit/s,
# and Auto's step-down cost 12 s of black for nothing. A rate under LOW_RATE_FLOOR_BPS is taken for a wrong size or
# duration (no film with a picture is that small) and decides nothing.
LOW_MOST_BPS = 1_170_000
LOW_MARGIN = 0.7
# Day 17 (docs/STREAMING.md "Day 17: server", item 3): a converted film's ``low`` is not lower when ``rates`` says it
# carries this share of ``auto`` or more (``low_not_lower``). The player's own threshold (app.js LOW_SAME: Auto skips
# the step down at it); change them together.
LOW_SAME = 0.8
LOW_RATE_FLOOR_BPS = 100_000
# Day 16 (U16-2, docs/STREAMING.md "Day 16: streaming"): a converted picture is never sent at more than the source
# needs. The kit's 640x360 HEVC film (685 kbit/s, sound included) went out as 1.9 Mbit/s of H.264 (constant quality,
# no ceiling on event /hls), 2.7x the source: past what H.264 needs to match the source, the bits only redraw its own
# blocks. Each converted rung's -maxrate is now the source picture's rate (``video.bit_rate``) times its codec's
# factor, never above the rung's own ceiling (``low`` 1 Mbit/s, the VOD profile 8 Mbit/s; event /hls has none).
# HEVC, VP9 and AV1 need about 1.3-1.5x the bits in H.264 for the same picture: 1.4. The older codecs (MPEG-2/4,
# VC-1) get 1.2: they need less in H.264, not more (H.264 itself: the review below). A rate under LOW_RATE_FLOOR_BPS
# is taken for a wrong one and caps nothing.
# Day-16 review (docs/STREAMING.md "Day 16 review: the cap keeps busy scenes"): the source's rate is its AVERAGE, and
# its busy seconds run 1.5-2x that, so a 1.5 Mbit/s 1080p HEVC rip capped at 2.1 Mbit/s with a 2 s VBV lost 1.4 dB of
# SSIM in its busy part (synthetic grainy pan, CPU profile). Three changes: a floor by the picture's size the cap never
# goes under (CAP_FLOOR_BPS at 1920x1080, times the picture's share of it to the CAP_FLOOR_POWER: 2 Mbit/s at 720p,
# 1 Mbit/s at 854x480, 0.62 Mbit/s at 640x360, still under the kit film's 959k); a VBV of VBV_SECONDS (``low``, the
# slow-link rung, keeps LOW_VIDEO_CAP's 2 s, so its first fragments don't burst); and H.264 re-encoded (past damage, for
# 10-bit) gets 1.4 as well: the same codec saves nothing, and each generation loses a little. Measured: 0.10 dB under
# uncapped at 4.5 against 6.7 Mbit/s; a 3 Mbit/s source capped at 1.4x lost 0.09 dB.
SOURCE_FACTORS = {"hevc": 1.4, "vp9": 1.4, "av1": 1.4, "h264": 1.4}
SOURCE_FACTOR = 1.2
CAP_FLOOR_BPS, CAP_FLOOR_POWER, VBV_SECONDS = 4_000_000, 0.85, 4
LOW_VIDEO_BPS, MOBILE_VIDEO_BPS = 1_000_000, 8_000_000  # LOW_VIDEO_CAP's and the VOD profile's ceilings
# What a quality carries on the wire past its picture's cap (``rates``): its sound and the fMP4 boxes (LOW_MOST_BPS:
# 1 Mbit/s and 128 kbit/s measured at 1.13-1.17 Mbit/s, so 4 %).
LOW_AUDIO_BPS, AUTO_AUDIO_BPS, BOX_SHARE = 128_000, 192_000, 1.04


# #256 (docs/GPU-ENCODING.md "Quality steps for away from home"): ``quality=720`` and ``quality=1080`` on /hls, two
# more re-encoded steps beside day 8's ``low``, for a screen away from home. The house's upload is about 41-46 Mbit/s
# and the family shares it, so each step has a ceiling well under it: 1080p at most 6 Mbit/s of picture (about
# 6.4 Mbit/s on the wire with its sound and boxes), 720p at most 3 Mbit/s. Each step is ``low``'s machinery with its own
# box, ceiling, VBV and sound (``step``); ``low`` keeps its own numbers exactly. Without the parameter nothing changes.
@dataclass(frozen=True)
class Step:
    width: int
    height: int
    ceiling: int  # the picture's -maxrate ceiling, bit/s (``video_cap``)
    vbv: int  # seconds of the cap in -bufsize
    audio: int  # AAC stereo, bit/s


STEPS = {"low": Step(LOW_WIDTH, LOW_HEIGHT, LOW_VIDEO_BPS, 2, LOW_AUDIO_BPS),
         "720": Step(1280, 720, 3_000_000, VBV_SECONDS, LOW_AUDIO_BPS),
         "1080": Step(1920, 1080, 6_000_000, VBV_SECONDS, AUTO_AUDIO_BPS)}
AWAY_STEPS = ("720", "1080")
# What the house's upload may carry of these steps at once (``uplink_busy``): about 60 % of 41 Mbit/s, the rest for
# the family's other uses and the films the server copies to screens away from home. Three 1080p and one 720p fit.
STEP_UPLINK_BPS = 24_000_000


def step_plan(name: str) -> dict[str, Any]:
    """The plan marks of the step ``name`` (``LOW`` for "low"): always a re-encode of picture and sound."""
    return {"copy_video": False, "copy_audio": False, "quality": name}


def step_most(name: str) -> int:
    """The most the step ``name`` carries on the wire at its ceiling, bit/s: picture, sound and boxes (BOX_SHARE)."""
    step = STEPS[name]
    return int((step.ceiling + step.audio) * BOX_SHARE)


def step_audio(info: dict[str, Any]) -> tuple[str, ...]:
    """The AAC output of this plan's step (``low``: LOW_AAC_OUTPUT; ``1080``: 192 kbit/s as ``auto``)."""
    rate = STEPS[quality(info)].audio
    return ("-c:a", "aac", "-profile:a", "aac_low", "-b:a", f"{rate // 1000}k", "-ac", "2", "-ar", "48000")
# Day 12 follow-up (U12-3, docs/STREAMING.md "Day 12 follow-up: server"): the words said "wouldn't load any faster",
# untrue on a link that carries 270 kbit/s of a 1.1 Mbit/s film. What is true: ``low`` wouldn't be much smaller.
LOW_NOT_LOWER = ("This film is already small: the lower quality your library makes wouldn't be much smaller. This one "
                 "keeps the original quality.")
LOW_BUSY = ("A lower quality needs a converter, and every one is in use on another screen. This one keeps the "
            "original quality.")
# Day 12 (docs/STREAMING.md "Day 12: server"): one reason was given for three states, so a player had to treat "no
# GPU" as something that could change in a moment (2 minutes) even on a NAS without one. Now: every GPU session in use
# (LOW_GPU_BUSY, "gpu_busy": may change any moment), the GPU switched off after failed starts until its re-check, or
# still being checked (LOW_GPU_OFF, "gpu_off": the day-11 words), and no GPU this server can encode on for as long as
# it runs (LOW_NO_GPU, "no_gpu": none found, switched off in its settings, or its test encode failed; ``gpu_absent``).
LOW_GPU_BUSY = ("A lower quality of this film needs the graphics card, and it's in use for other films right now. "
                "This one keeps the original quality.")
LOW_GPU_OFF = ("A lower quality of this film needs the graphics card, which isn't available right now. This one keeps "
               "the original quality.")
LOW_NO_GPU = ("A lower quality of this film needs a graphics card, and your library has none it can use. This one "
              "keeps the original quality.")
# Day 18 (U17-4, docs/STREAMING.md "Day 18: server", item 1): on a NAS without a GPU (``gpu_absent``), event /hls's
# ``low`` of a copied film runs on the CPU (``cpu_low``) when its picture is small enough (CPU_LOW_PIXEL_RATE: up to
# 1080p at 30 frames/s) and the processor has a core free (CPU_LOW_FREE_CORES, ``cpu_free``). Measured in the release
# image (libx264, ``_video_args``' ``low``; i7-9700K): with one core it ran 576p at 4.7x real time, 720p 3.3x, 1080p
# (8.8 and 24.5 Mbit/s) 2.2x and 1.8x, 2160p 1.3x; with half a core 1080p at 1.2x. Bigger or faster pictures keep
# LOW_NO_GPU (true: a graphics card is what they need); a busy processor says LOW_CPU_BUSY ("cpu_busy", which may
# change any moment, unlike "no_gpu" that players hold for the viewing). Day 19: native VOD gets it too (a ``CpuHold``
# for the session's runs, which restart on every seek).
CPU_LOW = "cpu_low"
# Bugfinder #229 (docs/STREAMING.md "Day 47: a 4K film's lower quality on the processor"): since the move to a server
# without an NVIDIA card, a 4K film had no lower quality at all (no_gpu), so a phone over the internet got the whole
# original or nothing. Measured there (i7-8700, 6 cores / 12 threads; the production image's ffmpeg, nice 19): a 4K
# HDR10 HEVC film at 23.976 frames/s, tone mapped and fitted, ran at 2.28x real time (worst 3 s 2.03x), the box at most
# 65% busy. So pictures up to 4K at 30 frames/s (CPU_LOW_PIXEL_RATE) get the CPU ``low`` too. Those above day 18's
# 1080p at 30 (CPU_LOW_SMALL_PIXEL_RATE, ``cpu_low_big``) run one at a time (``big_cpu_low_running``: two at once
# would run near real time) and cost at least CPU_LOW_BIG_COST (that run's measure: the day-18 model said 1.8).
CPU_LOW_PIXEL_RATE = 3840 * 2160 * 30
CPU_LOW_SMALL_PIXEL_RATE = 1920 * 1080 * 30
CPU_LOW_BIG_COST = 3.2  # core-seconds per film second of a 4K HDR10 HEVC film's CPU ``low`` (#229's run)
CPU_LOW_FREE_CORES = 1.0
CPU_MAX_FILE = Path("/sys/fs/cgroup/cpu.max")  # cgroup v2's CPU quota ("max 100000": none), ``cpu_cores``
LOW_CPU_BUSY = ("A lower quality of this film needs your library's processor, and it's too busy right now. This one "
                "keeps the original quality.")
# Day 19 (docs/STREAMING.md "Day 19: server", items 1 and 2): the CPU ``low`` is judged by what the conversion costs
# and how fast it really runs, not by one free core. It is offered while the processor has the cores it needs
# (``cpu_low_need``: CPU_LOW_COST core-seconds per film second, decode threads included, times what the runs here
# measured, ``_cpu_scale``, with CPU_LOW_HEADROOM) free (``cpu_spare``: the host's cores less its load average and
# what that average doesn't count yet of the CPU lows just started, ``_cpu_runs``; and the container's quota less its
# own cgroup use, CPU_STAT_FILE). Running, each one is timed (``CpuPace``): slower than CPU_LOW_MIN_SPEED for
# CPU_LOW_JUDGE_SECONDS unpaused, it steps down to the copy (``low_ended``: the player hears
# X-Clearstream-Quality: auto) and a picture that size or bigger hears LOW_CPU_BUSY for CPU_SLOW_SECONDS. Native VOD
# gets the CPU ``low`` too (a ``CpuHold`` for its life, as the GPU's ``hold_encode``).
CPU_LOW_COST = (0.12, 0.0085)  # core-seconds per film second: a + b x megapixels per second (day 18's runs, worst)
# #256: libx264 veryfast CRF 23, core-seconds per output megapixel a second past 480p's (2026-12-27, i7-9700K, a
# noisy 1080p30 source, encode only: 480p 0.37, 720p 1.04, 1080p 2.82 core-s per film second; worst of 0.044/0.049)
STEP_ENCODE_COST = 0.049
CPU_LOW_HEADROOM = 1.5  # it needs the cores to run this much faster than real time (a start's buffer, sharing)
CPU_LOW_MIN_SPEED = 1.0
CPU_LOW_JUDGE_SECONDS = 30.0
CPU_SLOW_SECONDS = 600.0
CPU_LOAD_LAG = 60.0  # the 1-minute load average's time constant (an exponential average)
CPU_STAT_FILE = Path("/sys/fs/cgroup/cpu.stat")  # cgroup v2: usage_usec, the container's CPU time
CPU_USAGE_SPAN = (2.0, 60.0)  # the container's use is measured over at least, at most this many seconds
# Day-19 review (docs/STREAMING.md "Day 19: review fixes", item 1): a run slower than real time is the processor's
# fault only if the cores it lacked weren't free. A still-downloading file (event HLS through the partial gate) waits
# for its pieces, so it never steps down; any other run whose window had at least what it lacked, and
# CPU_WAITED_FREE, free (PROC_STAT_FILE's idle time of this server's CPUs, and under a quota the quota less this
# container's use) waited on its input (a slow disk): neither steps down nor sets ``cpu_slow``.
PROC_STAT_FILE = Path("/proc/stat")
CPU_WAITED_FREE = 0.5
_cpu_scale = 1.0  # learned from the runs (``cpu_learned``): their real cost over CPU_LOW_COST's
_cpu_slow: tuple[float, float] | None = None  # (megapixels per second, when) of the last CPU low that fell behind
_cpu_usage: deque[tuple[float, int]] = deque(maxlen=64)  # (monotonic, usage_usec) samples of CPU_STAT_FILE
_cpu_runs: dict[str, tuple[float, float]] = {}  # running CPU lows: key -> (when it began, core-seconds a film second)
_cpu_big: set[str] = set()  # #229: the keys of ``_cpu_runs`` whose picture is ``cpu_low_big`` (one at a time)
# Day 12 follow-up: a GPU-only ``low`` (a film ``auto`` copies) of a picture NVENC can't take once fitted into
# 854x480 (``gpu_sizes``: under 145x49) has no encoder at all. It heard LOW_BUSY ("every one is in use"), which was not
# the reason; this never changes for the film ("gpu_size", like "not_lower").
LOW_GPU_SIZE = ("The graphics card can't make a lower quality of a picture this size. This one keeps the original "
                "quality.")
LOW_NO_PICTURE = "This file has no picture to make smaller."
# Day-8 review (server B, docs/STREAMING.md "Day 8 review fixes (server B)"): ``low`` of a film ``auto`` copies runs
# on the GPU only (``low_plan``'s GPU_ONLY mark). Native VOD's runs restart on every seek without asking again, so
# there it isn't offered for such a film; and a film whose ``low`` the GPU couldn't convert keeps the copy a while.
GPU_ONLY = "gpu_only"
LOW_NO_VOD = ("A lower quality of this film isn't offered in this player yet. This one keeps the original quality.")
LOW_GPU_FAILED = ("The graphics card couldn't make a lower quality of this film. This one keeps the original "
                  "quality.")
LOW_FAILED_SECONDS = 600.0  # how long such a film keeps the copy when ``low`` is asked again
# Day 10 (docs/STREAMING.md "Day 10: server"): ``low`` of a film ``auto`` copies is optional (the copy plays it), so
# with more than one encode slot it never takes the last one (``leaves_encode_slot``): a TV's required re-encode (HEVC
# it can't play, a damaged stretch) would then answer 503 for it.
LOW_KEPT = ("A lower quality needs a converter, and the last one free is kept for a screen that can't play its film "
            "without one. This one keeps the original quality.")
# #256: a 1080 step that would take the house's upload past STEP_UPLINK_BPS with the steps already playing
# (``uplink_left``) plays at 720 (``step_refused``): the original, which ``auto`` sends, is often bigger than either.
LOW_UPLINK = ("The house's internet upload is full with the films other screens are watching away from home. This one "
              "plays at 720p.")
# #256 r1: 1080 refused for another reason (converter, processor or graphics busy; or not clearly smaller than the
# original) and 720 given instead (``step_refused``).
LOW_STEP_DOWN = "1080p of this film can't be made right now. This one plays at 720p."
# Day 11 (docs/STREAMING.md "Day 11: server"): a phone whose paused native-VOD ``low`` was parked to give its encode
# slot to another screen's re-encode (``_make_room``) heard only LOW_BUSY or LOW_KEPT on its next ``low``. It now
# hears this, while the screen that took the slot still converts (``screen_reason``). Day 11 (share team, PT-37): a
# watched ``low`` of an account over its share is stopped for another account's re-encode too, so the words no longer
# say "while it was paused".
LOW_PARKED = ("This film's lower quality was stopped to give its converter to another screen. "
              "This one keeps the original quality.")
PARKED_RECORD_SECONDS = 6 * 3600.0  # a parked phone's record is kept this long at most (a playback token's life)
_low_parked: OrderedDict[str, tuple[str, float, int | None]] = OrderedDict()  # sign-in -> (taker's, when, its film)
_low_failed: OrderedDict[str, float] = OrderedDict()  # str(path) -> when its GPU-only ``low`` ran out of encoders
# Day 9 (docs/STREAMING.md "Day 9: server"). Native VOD gets ``low`` of a copied film too: the session holds one GPU
# session for its life (``hold_encode``, a ``gpu.Hold`` counted in ``max_hls_encodes``), and its runs use it. A ``low``
# session the GPU couldn't convert (``low_ended``) says ``X-Clearstream-Quality: auto`` on its 422/404 answers
# (``QUALITY_HEADER``), so the player asks for ``auto`` at once instead of a "Reconnecting…" retry of ``low``. The
# failure mark (``_low_failed``) is kept in SQLite too (``use_db``), so a restart doesn't fail the film again.
QUALITY_HEADER = "X-Clearstream-Quality"
_gpu_holds: dict[str, gpu.Hold] = {}  # native VOD session id -> the GPU session it holds
_low_ended: OrderedDict[str, None] = OrderedDict()  # native VOD sessions whose ``low`` the GPU couldn't go on with
_db: Any = None


def use_db(db: Any) -> None:
    """Keep the ``low`` failure marks in SQLite (the probe_cache table) too, across restarts (day 9)."""
    global _db
    _db = db


def _low_failed_key(path: Path | str) -> str:
    return json.dumps(["low-failed", str(path)])


def load_low_failed(path: Path | str) -> None:
    """Blocking: bring a stored failure mark of this film (``low_failed``) into memory, unless one is there already.
    The route calls it (a worker thread) before ``low_refused`` for a ``low`` ask only, so it costs one read then."""
    if _db is None or str(path) in _low_failed:
        return
    with contextlib.suppress(Exception), _db.connect() as conn:
        row = conn.execute("SELECT plan FROM probe_cache WHERE cache_key=?", (_low_failed_key(path),)).fetchone()
        if row is not None:
            age = time.time() - float(json.loads(row["plan"])["at"])
            if 0 <= age < LOW_FAILED_SECONDS:
                _low_failed[str(path)] = time.monotonic() - age


def _store_low_failed(path: str, at: float) -> None:
    if _db is not None:  # a record: never fail playback over it
        with contextlib.suppress(Exception), _db.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO probe_cache(cache_key, plan, created_at) VALUES(?,?,?)",
                         (_low_failed_key(path), json.dumps({"at": at}), at))


# Day 11 (docs/GPU-ENCODING.md "Day 11: a per-film skip-cuda mark"): a film whose ``cuda`` run lost its picture (the
# day-10 watchdog, ``Conversion.picture_lost``) skips ``cuda`` on its next starts (``encoders``) for CUDA_LOST_SECONDS,
# so the player's restart after a lost picture goes straight to ``nvenc`` instead of failing on ``cuda`` once more.
# It is this film's stream that runs NVDEC short, not the GPU: the GPU stays on for every other film. Kept in SQLite
# too (``use_db``), as the ``low`` failure mark, and read once per film per process (``load_cuda_lost``).
CUDA_LOST_SECONDS = 30 * 86400.0
_cuda_lost: OrderedDict[str, float] = OrderedDict()  # str(path) -> when (monotonic) its cuda run lost the picture
_cuda_checked: OrderedDict[str, None] = OrderedDict()  # films whose stored mark was read already


def _cuda_lost_key(path: Path | str) -> str:
    return json.dumps(["cuda-lost", str(path)])


def load_cuda_lost(path: Path | str) -> None:
    """Blocking: bring this film's stored skip-cuda mark into memory. One read the first time a re-encode of it
    starts in this process; a read that fails (a busy disk) is tried again by the next start."""
    key = str(path)
    if _db is None or key in _cuda_lost or key in _cuda_checked:
        return
    with contextlib.suppress(Exception), _db.connect() as conn:
        row = conn.execute("SELECT plan FROM probe_cache WHERE cache_key=?", (_cuda_lost_key(key),)).fetchone()
        if row is not None:
            age = time.time() - float(json.loads(row["plan"])["at"])
            if 0 <= age < CUDA_LOST_SECONDS:
                _cuda_lost[key] = time.monotonic() - age
        _cuda_checked[key] = None
        while len(_cuda_checked) > 4096:
            _cuda_checked.popitem(last=False)


def _store_cuda_lost(path: str, at: float) -> None:
    if _db is not None:  # a record: never fail playback over it
        with contextlib.suppress(Exception), _db.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO probe_cache(cache_key, plan, created_at) VALUES(?,?,?)",
                         (_cuda_lost_key(path), json.dumps({"at": at}), at))


def mark_cuda_lost(path: Path | str) -> None:
    """This film's ``cuda`` run lost its picture: its next starts skip ``cuda`` (``encoders``)."""
    key = str(path)
    _cuda_lost[key] = time.monotonic()
    _cuda_lost.move_to_end(key)
    while len(_cuda_lost) > 1024:
        _cuda_lost.popitem(last=False)
    if _db is not None:  # written off the event loop; a failure only costs the mark after a restart
        with contextlib.suppress(RuntimeError):  # no running loop (a test calling it directly): memory only
            asyncio.get_running_loop().run_in_executor(None, _store_cuda_lost, key, time.time())


def skips_cuda(path: Path | str | None) -> bool:
    """Does this film start without ``cuda`` (``mark_cuda_lost`` within CUDA_LOST_SECONDS)? Memory only."""
    at = _cuda_lost.get(str(path)) if path is not None else None
    return at is not None and time.monotonic() - at < CUDA_LOST_SECONDS


# A film whose GPU run died mid-film (``gpu.Encoder.gpu_lost``, docs/GPU-ENCODING.md "Mid-film fallback"): its
# session ended there (X-Clearstream-Ended: encoder) and the player starts again where it stopped; that start and the
# film's next ones for GPU_LOST_SECONDS convert on the CPU (``encoders``). Memory only: a restart is a fresh try.
# A death whose output doesn't name the GPU (a driver crash, a signal, a damaged film) restarts on the GPU once; a
# second within GPU_RETRY_SECONDS sends the film to the CPU for GPU_RETRY_CPU_SECONDS only, so it can't die at the
# same place forever (lead, 2026-12-27).
GPU_LOST_SECONDS = 6 * 3600.0
GPU_RETRY_SECONDS = 15 * 60.0
GPU_RETRY_CPU_SECONDS = 3600.0
_gpu_lost: OrderedDict[str, float] = OrderedDict()  # str(path) -> until when (monotonic) it converts on the CPU
_gpu_died: OrderedDict[str, float] = OrderedDict()  # str(path) -> when (monotonic) a GPU run died unnamed mid-film


def mark_gpu_lost(path: Path | str, named: bool = True) -> None:
    """This film's GPU run died after its first output. ``named`` (the output named the GPU, ``gpu.lost``): its next
    starts convert on the CPU for GPU_LOST_SECONDS. Otherwise only a second such death within GPU_RETRY_SECONDS
    does, for GPU_RETRY_CPU_SECONDS."""
    key, now = str(path), time.monotonic()
    if not named:
        before = _gpu_died.get(key)
        _gpu_died[key] = now
        _gpu_died.move_to_end(key)
        while len(_gpu_died) > 1024:
            _gpu_died.popitem(last=False)
        if before is None or now - before >= GPU_RETRY_SECONDS:
            return
        _gpu_died.pop(key, None)
    until = now + (GPU_LOST_SECONDS if named else GPU_RETRY_CPU_SECONDS)
    _gpu_lost[key] = max(_gpu_lost.get(key, 0.0), until)
    _gpu_lost.move_to_end(key)
    while len(_gpu_lost) > 1024:
        _gpu_lost.popitem(last=False)


def skips_gpu(path: Path | str | None) -> bool:
    """Does this film start on the CPU (``mark_gpu_lost``, until its mark ends)?"""
    until = _gpu_lost.get(str(path)) if path is not None else None
    return until is not None and time.monotonic() < until


def encodes_in_use(gone: Collection[str] = ()) -> int:
    """Re-encodes counted against ``max_hls_encodes``: event sessions running and starting, and native VOD sessions
    holding a GPU session (day 9). ``gone``: sessions excluded as already superseded or reclaimable."""
    return (sum(s.encoding for s in _hls.values() if s.id not in gone) + sum(_starting.values())
            + sum(1 for sid, held in _gpu_holds.items() if held.live and sid not in gone))


def _parked_event_encodes(now: float | None = None) -> list[HlsSession]:
    """Parked event-HLS re-encodes that can be reclaimed immediately when encode/GPU slots are full."""
    t = time.monotonic() if now is None else now
    return [s for s in _hls.values() if s.encoding and s.parked(t)]


def _parked_gpu_encodes(now: float | None = None) -> list[HlsSession]:
    """Parked event-HLS re-encodes currently holding a GPU session."""
    return [
        s for s in _parked_event_encodes(now)
        if s.process is not None and s.process.returncode is None
        and getattr(s.process, "encoder", gpu.CPU) in gpu.GPU_ENCODERS
    ]


def hold_encode(session_id: str) -> gpu.Hold | None:
    """A GPU session for this native VOD ``low`` session's life, counted in ``max_hls_encodes``; None when the GPU or
    the encode cap is full. Nothing is awaited here, so the check and the hold are one step. Day 10: also None when
    it would take the last encode slot a required re-encode could have (``leaves_encode_slot``): every hold is an
    optional ``low``."""
    if encodes_in_use() >= max_hls_encodes() or not leaves_encode_slot():
        return None
    held = gpu.hold()
    if held is not None:
        _gpu_holds[session_id] = held
    return held


def hold_cpu(session_id: str) -> gpu.Hold | None:
    """Day 19: ``hold_encode`` for a CPU ``low`` (CPU_LOW, a NAS without a GPU): a ``CpuHold``, the encode slot alone,
    by the same rules (the cap, never the last slot)."""
    if encodes_in_use() >= max_hls_encodes() or not leaves_encode_slot():
        return None
    held = _gpu_holds[session_id] = CpuHold()
    return held


def leaves_encode_slot(gone: Collection[str] = ()) -> bool:
    """Day 10: would one more optional re-encode (``low`` of a film ``auto`` copies) still leave an encode slot for a
    required one? Free for this count: an idle
    event encode and a held VOD ``low`` whose player asked for no fragment for ``vod.PLAYING_SECONDS``, which a
    required start takes back (``_room_victim``). ``gone``: sessions this start replaces (the same screen's own).
    Day 19 (PT-64, docs/STREAMING.md "Day 19: server 2"): never with a single slot (``CLEARSTREAM_MAX_HLS_ENCODES=1``).
    It was always yes there, so the one slot went to a film the copy plays, and a TV's film that needs converting
    was refused."""
    from app import vod  # vod imports this module

    cap = max_hls_encodes()
    if cap <= 1:
        return False
    now = time.monotonic()
    taken = sum(
        1 for s in _hls.values()
        if s.encoding and s.id not in gone and not s.parked(now) and s.last_access >= now - HLS_ACTIVE_SECONDS
    )
    taken += sum(_starting.values())
    for sid, held in _gpu_holds.items():
        movie = vod._sessions.get(sid)  # None: a session taking its hold right now (vod._start), so watched
        if held.live and sid not in gone and (movie is None or movie.last_fragment >= now - vod.PLAYING_SECONDS):
            taken += 1
    for movie in list(vod._sessions.values()):
        if movie.id not in gone and movie.id not in _gpu_holds and _vod_gpu_run(movie):
            taken += 1
    for seat in list(_seats):
        if seat.encoder in gpu.GPU_ENCODERS and seat.proc is not None and seat.proc.returncode is None:
            taken += 1
    return taken + 1 < cap


def _own_sessions(account: str, signin: str) -> set[str]:
    """This screen's own event sessions (its new start replaces them), for ``leaves_encode_slot``'s ``gone``."""
    return {s.id for s in _hls.values() if signin and s.account == account and s.signin == signin}


def _own_holds(account: str, signin: str) -> set[str]:
    """Day 19 (server 2): this screen's own native VOD sessions holding an encode slot (``_gpu_holds``), which its
    next native ``low`` takes over (``vod._start``): ``low_refused``'s dry run leaves them out."""
    from app import vod  # vod imports this module

    return {m.id for m in list(vod._sessions.values()) if signin and m.account == account and m.owner == signin
            and (held := _gpu_holds.get(m.id)) is not None and held.live}


def low_reason(exc: BaseException) -> str:
    """The ``quality_reason`` for a ``low`` start refused at its last step (``NoFreeGpu``'s words), else LOW_BUSY."""
    return str(exc) if str(exc) in (LOW_BUSY, LOW_KEPT) else LOW_BUSY


# Day 11: a code for each ``quality_reason``, for apps that decide on the reason rather than show its words. The
# words stay the contract for what is shown; an unknown reason has no code.
LOW_CODES = {LOW_BUSY: "busy", LOW_KEPT: "kept", LOW_PARKED: "parked", LOW_NO_GPU: "no_gpu",
             LOW_NO_PICTURE: "no_picture", LOW_NO_VOD: "no_vod", LOW_GPU_FAILED: "gpu_failed",
             LOW_NOT_LOWER: "not_lower",  # day 11 follow-up (U11-3): for this film, never (``low_not_lower``)
             LOW_GPU_BUSY: "gpu_busy", LOW_GPU_OFF: "gpu_off",  # day 12: "no_gpu" is now for this server's life
             LOW_GPU_SIZE: "gpu_size",  # day 12 follow-up: for this film, never (its picture's size)
             LOW_CPU_BUSY: "cpu_busy",  # day 18: a NAS without a GPU, its processor busy (may change any moment)
             LOW_UPLINK: "uplink_busy",  # #256: the steps playing fill the upload: 1080 plays at 720 (may change)
             LOW_STEP_DOWN: "step_down"}  # #256 r1: 1080 refused otherwise, 720 plays (its log says why)


def gpu_absent() -> bool:
    """Day 12: this server has no GPU it can encode on for as long as it runs (LOW_NO_GPU): detection found none, its
    settings switch it off, or its test encode failed (``gpu.start`` doesn't check again then). Not a GPU switched off
    after failed starts (checked again after ``gpu.RECHECK_SECONDS``), nor one still being checked (no status yet):
    those are LOW_GPU_OFF. Day 13: ``gpu.absent``, the GPU module's own answer (was its private names read here)."""
    return gpu.absent()


def low_parked(signin: str, taker: str, media_id: int | None) -> None:
    """Day 11: this screen's paused ``low`` of this film was parked for ``taker``'s re-encode (``_make_room``)."""
    if not signin:
        return
    _low_parked[signin] = (taker, time.monotonic(), media_id)
    _low_parked.move_to_end(signin)
    while len(_low_parked) > 256:
        _low_parked.popitem(last=False)


def forget_parked(signin: str) -> None:
    """This screen plays ``low`` again (or its parked session was revived): nothing is left to explain."""
    _low_parked.pop(signin, None)


def screen_reason(reason: str, signin: str, media_id: int) -> str:
    """Day 11: the ``quality_reason`` for this screen's refused ``low`` of this film. LOW_PARKED instead of a busy
    reason (LOW_BUSY, LOW_KEPT, or LOW_GPU_BUSY: the GPU session is what was given away) when this
    screen's own paused ``low`` of the same film was parked for another screen's re-encode and that screen still
    converts, so the words stay true. Any other reason (no GPU at all, the GPU failed on this film, no picture) is the
    one that decides, and is kept; so is any reason for another film."""
    # Day 12: the GPU's busy reason is LOW_GPU_BUSY (was LOW_NO_GPU while NVENC works); no GPU, or one switched off,
    # decides as it is.
    record = _low_parked.get(signin) if signin else None
    if record is None or reason not in (LOW_BUSY, LOW_KEPT, LOW_GPU_BUSY) or record[2] is None or record[2] != media_id:
        return reason
    taker, at, _film = record
    if time.monotonic() - at >= PARKED_RECORD_SECONDS:
        _low_parked.pop(signin, None)
        return reason
    converting = any(s.encoding and taker and s.signin == taker for s in _hls.values())
    return LOW_PARKED if converting else reason


def cpu_hold_refusal() -> str:
    """Day 19: why ``hold_cpu`` just answered None: LOW_KEPT when a slot was free but the last one, else LOW_BUSY."""
    return LOW_KEPT if encodes_in_use() < max_hls_encodes() and not leaves_encode_slot() else LOW_BUSY


def hold_refusal() -> str:
    """Why ``hold_encode`` just answered None: LOW_KEPT when a slot and a GPU session were free but the slot was the
    last one (``leaves_encode_slot``), else LOW_BUSY."""
    found = gpu.status()
    free = found["encode"] and found["active"] < found["max_sessions"] and encodes_in_use() < max_hls_encodes()
    return LOW_KEPT if free and not leaves_encode_slot() else LOW_BUSY


def move_hold(old: str, new: str) -> gpu.Hold | None:
    """Hand a replaced session's hold to the one replacing it (the same screen's next ``low``), or None."""
    held = _gpu_holds.pop(old, None)
    if held is not None and held.live:
        _gpu_holds[new] = held
        return held
    return None


def drop_hold(session_id: str) -> None:
    """This native VOD session ended: its GPU session is free (its run was stopped first)."""
    held = _gpu_holds.pop(session_id, None)
    if held is not None:
        held.release()


def mark_low_ended(session_id: str) -> None:
    """This native VOD ``low`` session can't go on on the GPU: no run starts for it again, and its hold is freed. Day
    19: or a CPU ``low`` (event or native) that couldn't keep real time (``cpu_step_down``)."""
    drop_hold(session_id)
    _low_ended[session_id] = None
    _low_ended.move_to_end(session_id)
    while len(_low_ended) > 1024:
        _low_ended.popitem(last=False)


def low_ended(session_id: str) -> bool:
    """Did this ``low`` session end because the GPU couldn't convert it (every GPU encoder failed, or none was free for
    its next run)? Its answers then carry ``X-Clearstream-Quality: auto`` (day 9)."""
    if session_id in _low_ended:
        return True
    session = _hls.get(session_id)
    return session is not None and bool(getattr(session.process, "gpu_ended", False))


def quality(info: dict[str, Any]) -> str:
    """The step of a plan marked with one (``LOW``, ``step_plan``: "low", "720", "1080"), else "auto"."""
    name = info.get("quality")
    return name if isinstance(name, str) and name in STEPS else "auto"


def low_plan(info: dict[str, Any], step: str = "low") -> dict[str, Any]:
    """The ``low`` plan for ``info`` (``LOW``). For a film ``auto`` copies it is also marked GPU_ONLY: the CPU is left
    out of its encoder chain (``encoders``), since libx264 ran even ``low`` slower than real time where the copy plays.
    Without a GPU session at its start it raises ``NoFreeGpu`` (a TranscodeBusy), which the route answers with the
    copy (review, day 8: the free session ``low_refused`` saw could be taken before the encoder's claim). Day 18: on a
    NAS without a GPU, a copy whose picture the CPU can take (``cpu_low_fits``) is marked CPU_LOW instead: its chain is
    the CPU (``gpu.chain`` has nothing else there), and it is still an optional re-encode (``optional_low``)."""
    plan = step_plan(step)  # #256: "720" and "1080" the same way as ``low``
    if not info.get("copy_video"):
        return info | plan
    return info | plan | ({CPU_LOW: True} if gpu_absent() and cpu_low_fits(info | plan) else {GPU_ONLY: True})


def optional_low(info: dict[str, Any]) -> bool:
    """Is this plan ``low`` of a film ``auto`` copies (GPU_ONLY, or day 18's CPU_LOW)? Such a re-encode is optional (the
    copy would play), so it never takes the last encode slot (``leaves_encode_slot``)."""
    return bool(info.get(GPU_ONLY) or info.get(CPU_LOW))


def cpu_low_fits(info: dict[str, Any]) -> bool:
    """Day 18: is this film's picture small enough for ``low`` on the CPU (width x height x frame rate at most
    CPU_LOW_PIXEL_RATE: 1080p at 30 frames/s, and since #229 4K at 30)? An unknown size is not (it may be 8K); an
    unknown rate counts as 30."""
    video = info.get("video") or {}
    width, height = _float(video.get("width")), _float(video.get("height"))
    if not width or not height:
        return False
    fps = _float(video.get("fps")) or 30.0
    # #256: a 720/1080 step re-encodes a big picture on the CPU; it fits up to 1080p at 30 only (4K's decode and tone
    # map already cost 3.2 cores at 480p).
    most = CPU_LOW_SMALL_PIXEL_RATE if quality(info) in AWAY_STEPS else CPU_LOW_PIXEL_RATE
    return width * height * fps <= most


def cpu_low_big(info: dict[str, Any] | None) -> bool:
    """#229: is this picture bigger than day 18's CPU ``low`` (above CPU_LOW_SMALL_PIXEL_RATE: 4K, 1080p at 60)? Such
    lows run one at a time (``big_cpu_low_running``)."""
    return _megapixels(info) * 1e6 > CPU_LOW_SMALL_PIXEL_RATE


def big_cpu_low_running(gone: Collection[str] = ()) -> bool:
    """#229: is a ``cpu_low_big`` CPU ``low`` running or held now, other than this screen's own (``gone``: its event
    sessions and native VOD sessions, which its new start replaces)? A run (``_cpu_big``, event or native VOD), or a
    native VOD session's ``CpuHold`` of a big picture between its runs (its next seek starts one with no check of its
    own). A hold whose session is still being made (not in ``vod._sessions`` yet) counts: its picture isn't known."""
    from app import vod  # vod imports this module

    for key in list(_cpu_big):
        sid = key.split(":")[1] if key.startswith("vod:") else key
        if sid not in gone:
            return True
    for sid, held in list(_gpu_holds.items()):
        if isinstance(held, CpuHold) and held.live and sid not in gone:
            movie = vod._sessions.get(sid)
            if movie is None or cpu_low_big(movie.info):
                return True
    return False


def cpu_cores() -> float:
    """The cores this server may run on: its affinity, under a cgroup v2 quota when one is set (``docker --cpus``)."""
    quota = cpu_quota()
    return _affinity_cores() if quota is None else min(_affinity_cores(), quota)


def _affinity_cores() -> float:
    """The host cores this server may be scheduled on (its affinity), whatever its cgroup quota."""
    return float(len(os.sched_getaffinity(0))) if hasattr(os, "sched_getaffinity") else float(os.cpu_count() or 1)


def cpu_quota() -> float | None:
    """The cgroup v2 CPU quota in cores (``docker --cpus``), or None without one."""
    with contextlib.suppress(OSError, ValueError, IndexError, ZeroDivisionError):
        quota, period = CPU_MAX_FILE.read_text().split()[:2]
        if quota != "max":
            return int(quota) / int(period)
    return None


def cpu_free(info: dict[str, Any] | None = None) -> bool:
    """Day 18: has the processor a core free for ``low`` on the CPU (CPU_LOW_FREE_CORES)? Its cores less the
    1-minute load average (which counts the encodes already running, and tasks waiting on the disk: either way the
    NAS is busy). Measured: one free core ran 1080p's ``low`` at 1.8-2.2x real time. Day 19: the cores this film's
    ``low`` needs (``cpu_low_need``, at least that core) free by ``cpu_spare``."""
    spare = cpu_spare()
    return spare is None or spare >= cpu_low_need(info)


def _megapixels(info: dict[str, Any] | None) -> float:
    """Megapixels a second of this film's picture (an unknown rate counts as 30, as ``cpu_low_fits``), 0 unknown."""
    video = (info or {}).get("video") or {}
    width, height = _float(video.get("width")) or 0.0, _float(video.get("height")) or 0.0
    return width * height * (_float(video.get("fps")) or 30.0) / 1e6


def cpu_low_cost(info: dict[str, Any] | None) -> float:
    """Day 19: core-seconds a film second of this film's CPU ``low`` costs here: decoding the source (ffmpeg's decode
    threads, the larger part: day 18 measured 1.55-3.36 cores at full speed) and libx264 into 854x480. CPU_LOW_COST
    from day 18's runs (i7-9700K: 576p 0.21, 1080p 0.34-0.54), times what this server's own runs measured."""
    return _cpu_model(info) * _cpu_scale


def _cpu_model(info: dict[str, Any] | None) -> float:
    """CPU_LOW_COST's core-seconds a film second for this picture, at least CPU_LOW_BIG_COST for a big one (#229)."""
    base, per = CPU_LOW_COST
    model = base + per * _megapixels(info) + _step_encode_cost(info)
    return max(model, CPU_LOW_BIG_COST) if cpu_low_big(info) else model


def _step_encode_cost(info: dict[str, Any] | None) -> float:
    """#256: what libx264 veryfast costs past ``low``'s 854x480 encode for a 720/1080 step, core-seconds a film
    second: STEP_ENCODE_COST per output megapixel a second above 480p's (the picture as sent: fitted, never
    enlarged)."""
    if quality(info or {}) not in AWAY_STEPS:
        return 0.0
    step = STEPS[quality(info or {})]
    video = (info or {}).get("video") or {}
    width, height = _float(video.get("width")) or step.width, _float(video.get("height")) or step.height
    fit = min(1.0, step.width / width, step.height / height)
    low_fit = min(1.0, LOW_WIDTH / width, LOW_HEIGHT / height)
    fps = _float(video.get("fps")) or 30.0
    extra = (width * height * (fit * fit - low_fit * low_fit)) * fps / 1e6
    return STEP_ENCODE_COST * max(0.0, extra)


def cpu_low_need(info: dict[str, Any] | None = None) -> float:
    """Day 19: the cores a CPU ``low`` of this film needs free: its cost at CPU_LOW_HEADROOM times real time, and
    never under CPU_LOW_FREE_CORES (day 18's one core)."""
    if info is None:
        return CPU_LOW_FREE_CORES
    return max(CPU_LOW_FREE_CORES, cpu_low_cost(info) * CPU_LOW_HEADROOM)


def _cpu_sample(now: float | None = None) -> None:
    """Note the container's CPU time (cgroup v2 ``usage_usec``), at most once a second."""
    now = time.monotonic() if now is None else now
    if _cpu_usage and now - _cpu_usage[-1][0] < 1.0:
        return
    with contextlib.suppress(OSError, ValueError, IndexError):
        for line in CPU_STAT_FILE.read_text().splitlines():
            if line.startswith("usage_usec "):
                _cpu_usage.append((now, int(line.split()[1])))
                return


def container_busy(now: float | None = None) -> float | None:
    """Day 19: the cores this container used lately (its cgroup's CPU time over the last CPU_USAGE_SPAN), or None
    without two samples that far apart. Unlike the load average it has no minute of lag."""
    now = time.monotonic() if now is None else now
    _cpu_sample(now)
    if not _cpu_usage:
        return None
    at, used = _cpu_usage[-1]
    low, high = CPU_USAGE_SPAN
    for then, before in reversed(_cpu_usage):
        if at - then > high:
            break
        if at - then >= low:
            return max(0.0, (used - before) / 1e6 / (at - then))
    return None


def cpu_spare(now: float | None = None) -> float | None:
    """Day 19: the cores free for one more CPU ``low``, or None without a load average (not Linux: the slot rules
    decide). The least of: the host's cores less its 1-minute load average and what that average doesn't count yet of
    the CPU lows started in its last minutes (``_cpu_runs``: it rises to a new run's load over CPU_LOAD_LAG); and,
    under a cgroup quota (``cpu_quota``), the quota less this container's own use now (``container_busy``; before two
    samples exist, the CPU lows it runs). The host's load (the whole machine's) is never set against the quota: day 18
    did, and a ``--cpus 2`` container on an 8-core host at load 3 had "no core free" while its own two were idle.
    Without a quota the container's use is part of the host's load."""
    now = time.monotonic() if now is None else now
    try:
        load = os.getloadavg()[0]
    except OSError:
        return None
    running = list(_cpu_runs.values())
    unseen = sum(cost * math.exp(-(now - began) / CPU_LOAD_LAG) for began, cost in running)
    spare = _affinity_cores() - load - unseen
    quota = cpu_quota()
    if quota is not None:
        busy = container_busy(now)
        spare = min(spare, quota - (busy if busy is not None else sum(cost for _began, cost in running)))
    return spare


def cpu_slow(info: dict[str, Any]) -> bool:
    """Day 19: did a CPU ``low`` of a picture this size or smaller fall behind real time in the last
    CPU_SLOW_SECONDS (``CpuPace``)? A bigger one would too."""
    if _cpu_slow is None:
        return False
    rate, at = _cpu_slow
    return time.monotonic() - at < CPU_SLOW_SECONDS and _megapixels(info) >= rate * 0.95


def cpu_learned(info: dict[str, Any], cost: float) -> None:
    """Day 19: a CPU ``low`` here cost ``cost`` core-seconds a film second (its process's CPU time, ``CpuPace``):
    ``cpu_low_cost`` follows it (half the way each time; between half and eight times day 18's numbers)."""
    global _cpu_scale
    expected = _cpu_model(info)
    if cost > 0 and expected > 0:
        _cpu_scale = min(8.0, max(0.5, (_cpu_scale + cost / expected) / 2))


def cpu_fell_behind(info: dict[str, Any], speed: float) -> None:
    """Day 19: a CPU ``low`` of this picture ran at ``speed`` (under CPU_LOW_MIN_SPEED): ``cpu_slow`` from now."""
    global _cpu_slow
    _cpu_slow = (_megapixels(info), time.monotonic())


def _process_seconds(pid: int | None) -> float | None:
    """CPU time (user + system, its threads included) of a running process, from /proc; None if unreadable."""
    if pid is None:
        return None
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return None


def _free_mark() -> tuple[float | None, float | None]:
    """Day-19 review: (idle and I/O-wait seconds so far of the host CPUs this server may run on, from PROC_STAT_FILE's
    ``cpuN`` lines; this container's CPU seconds, CPU_STAT_FILE's ``usage_usec``), each None if unreadable."""
    idle = used = None
    allowed = os.sched_getaffinity(0) if hasattr(os, "sched_getaffinity") else None
    with contextlib.suppress(OSError, ValueError, IndexError):
        ticks, seen = 0, False
        for line in PROC_STAT_FILE.read_text().splitlines():
            parts = line.split()
            if parts and parts[0][3:].isdigit() and parts[0].startswith("cpu") and (
                    allowed is None or int(parts[0][3:]) in allowed):
                ticks, seen = ticks + int(parts[4]) + int(parts[5]), True
        idle = ticks / os.sysconf("SC_CLK_TCK") if seen else None
    with contextlib.suppress(OSError, ValueError, IndexError):
        for line in CPU_STAT_FILE.read_text().splitlines():
            if line.startswith("usage_usec "):
                used = int(line.split()[1]) / 1e6
    return idle, used


def _free_cores(then: tuple[float | None, float | None], at: tuple[float | None, float | None],
                wall: float) -> float | None:
    """Day-19 review: the cores free on average between two ``_free_mark``s ``wall`` seconds apart (under a quota, no
    more than the quota less this container's use), or None unmeasured."""
    if wall <= 0 or then[0] is None or at[0] is None:
        return None
    free = (at[0] - then[0]) / wall
    quota = cpu_quota()
    if quota is not None and then[1] is not None and at[1] is not None:
        free = min(free, quota - (at[1] - then[1]) / wall)
    return max(0.0, free)


class CpuPace:
    """Day 19: how fast one CPU ``low`` run really converts. ``tick`` is called by its pacer (event HLS:
    ``_monitor_hls``; native VOD: ``vod._pace``) with the film seconds written so far and whether it is paused there.
    Over each CPU_LOW_JUDGE_SECONDS it runs unpaused (a pause starts the count again: the player was far behind), its
    speed is film seconds over wall seconds; under CPU_LOW_MIN_SPEED it can't keep real time, so ``tick`` answers True
    and the caller steps it down. Its process's CPU time over the same film (``_process_seconds``) is what it really
    costs here (``cpu_learned``). Registered in ``_cpu_runs`` until ``close``. Day-19 review: ``gated`` (a
    still-downloading file, read through the partial gate) never steps down, and a slow window with the cores it
    lacked free (``_free_cores``) waited on its input (``waited`` counts them): neither is the processor's fault."""

    def __init__(self, key: str, info: dict[str, Any], proc: Any, gated: bool = False) -> None:
        self.key, self.info, self.proc, self.gated = key, info, proc, gated
        self.speed: float | None = None
        self.waited = 0
        # (when, film seconds, CPU seconds, ``_free_mark``)
        self._since: tuple[float, float, float | None, tuple[float | None, float | None]] | None = None
        _cpu_runs[key] = (time.monotonic(), cpu_low_cost(info))
        if cpu_low_big(info):
            _cpu_big.add(key)

    def _cpu(self) -> float | None:
        inner = getattr(self.proc, "_proc", None) or self.proc  # gpu.Encoder wraps the asyncio process
        return _process_seconds(getattr(inner, "pid", None))

    def tick(self, film: float, paused: bool, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        _cpu_sample(now)
        if paused or film <= 0:
            self._since = None
            return False
        if self._since is None:
            self._since = (now, film, self._cpu(), _free_mark())
            return False
        began, done, used, then = self._since
        if now - began < CPU_LOW_JUDGE_SECONDS:
            return False
        self.speed = (film - done) / (now - began)
        cpu, mark = self._cpu(), _free_mark()
        timed = cpu is not None and used is not None
        cost = (cpu - used) / (film - done) if timed and film > done else None
        if cost is not None:
            cpu_learned(self.info, cost)
        self._since = (now, film, cpu, mark)
        if self.speed >= CPU_LOW_MIN_SPEED:
            return False
        # Day-19 review: the cores it lacked to keep real time (its own CPU time a film second, or the expected cost
        # when it wrote nothing, times the speed it missed); free all along, it waited on its input. Without its own
        # CPU time, day 19's rule (the processor).
        free = _free_cores(then, mark, now - began) if timed else None
        lacked = (cost if cost is not None else cpu_low_cost(self.info)) * (CPU_LOW_MIN_SPEED - self.speed)
        if self.gated or (free is not None and free >= max(lacked, CPU_WAITED_FREE)):
            if not self.waited:
                log.info("cpu low slower than real time while waiting on its input; not stepped down",
                         extra={"run": self.key, "speed": round(self.speed, 2), "gated": self.gated,
                                "free": None if free is None else round(free, 2)})
            self.waited += 1
            return False
        cpu_fell_behind(self.info, self.speed)
        return True

    def close(self) -> None:
        _cpu_runs.pop(self.key, None)
        _cpu_big.discard(self.key)


class CpuHold(gpu.Hold):
    """Day 19 (item 2): a native VOD CPU ``low``'s encode slot for its life, as ``hold_encode``'s GPU session is on a
    NAS with one (counted in ``encodes_in_use``, parked and taken back by the same rules). It holds no GPU session."""

    def release(self) -> None:
        self.live = False


def low_failed(path: Path | str) -> None:
    """This film's GPU-only ``low`` couldn't be converted (every GPU encoder failed before output)."""
    _low_failed[str(path)] = time.monotonic()
    _low_failed.move_to_end(str(path))
    while len(_low_failed) > 256:
        _low_failed.popitem(last=False)
    if _db is not None:  # day 9: kept across a restart too (written off the event loop; a failure is only logged)
        with contextlib.suppress(RuntimeError):  # no running loop (a test calling it directly): memory only
            asyncio.get_running_loop().run_in_executor(None, _store_low_failed, str(path), time.time())


def max_hls_encodes() -> int:
    """Concurrent re-encoding HLS sessions. ``CLEARSTREAM_MAX_HLS_ENCODES`` overrides. Otherwise two on the CPU, and
    with working NVENC as many as the GPU takes (``CLEARSTREAM_GPU_MAX_SESSIONS``, default 4): two GPU sessions used
    about a quarter of the encoder, and anything past the GPU's slots still falls back to the CPU."""
    configured = os.environ.get("CLEARSTREAM_MAX_HLS_ENCODES", "").strip()
    if configured:
        with contextlib.suppress(ValueError):
            return max(1, int(configured))
    if gpu.status()["encode"]:
        return max(MAX_HLS_ENCODES, gpu.max_sessions())
    return MAX_HLS_ENCODES


_probe_cache: OrderedDict[tuple[str, int, float, str, bool], dict[str, Any]] = OrderedDict()
_sessions = asyncio.Semaphore(MAX_SESSIONS)


class TranscodeUnavailable(RuntimeError):
    """ffmpeg/ffprobe are not installed or the file cannot be read. ``detail``: why, for the log only (day 28 evening:
    ffprobe's own error line, or "timed out"), never a title or a URL."""

    def __init__(self, *args: object, detail: str | None = None, transient: bool = False) -> None:
        super().__init__(*args)
        self.detail = detail
        # Day 31 (the merge desk's review of the Play P0): True when ffprobe never got to judge the data (it timed out,
        # the disk or share answered an I/O error, ffprobe isn't there): no proof the copy is bad, so nothing may mark
        # it or fetch a fresh one (a NAS spinning up, a share hanging, an EIO blip).
        self.transient = transient


class TranscodePending(RuntimeError):
    """The encoder is still running but has not produced the requested output yet."""


# Python 3.12's asyncio child watcher reports 255 when the exit status was reaped elsewhere first ("child process pid N
# exit status already read: will report returncode 255"; QA saw it on the deployed image after windowed subtitle
# reads). That run may have ended well, so, as app/subtitles.py does, such a run is judged by its output instead.
LOST_STATUS = 255
_lost_pids: OrderedDict[int, None] = OrderedDict()


class _LostStatus(logging.Filter):
    """Notes the pids asyncio's watcher could not read an exit status for (it logs them; nothing else says so)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if "will report returncode 255" in str(record.msg) and record.args:
            with contextlib.suppress(TypeError, ValueError, IndexError, KeyError):
                _lost_pids[int(record.args[0])] = None  # type: ignore[index]
                while len(_lost_pids) > 256:
                    _lost_pids.popitem(last=False)
        return True


logging.getLogger("asyncio").addFilter(_LostStatus())


def status_lost(proc: Any) -> bool:
    """Exit code 255 that only means the child watcher lost the real one (an asyncio process or a gpu.Encoder)."""
    if proc.returncode != LOST_STATUS:
        return False
    inner = getattr(proc, "_proc", None) or proc  # gpu.Encoder wraps the asyncio process it reports for
    return getattr(inner, "pid", None) in _lost_pids


def ended_well(proc: Any, directory: Path) -> bool:
    """Did this HLS encoder finish? Exit 0, or a lost exit status with ffmpeg's final playlist (ENDLIST) written,
    which it writes only once every segment is complete. Blocking (reads the playlist)."""
    if proc.returncode == 0:
        return True
    if not status_lost(proc):
        return False
    try:
        return b"#EXT-X-ENDLIST" in (directory / "index.m3u8").read_bytes()[-256:]
    except OSError:
        return False


def available() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def input_protocols(path: Path | str) -> list[str]:
    """``-protocol_whitelist`` for one ffmpeg/ffprobe input (security, round-2 audit): a crafted file (a playlist
    saved as .mkv) must not make ffmpeg open network, ``concat:`` or ``subfile:`` inputs. Library files get
    ``file,pipe``; the partial-file gate's loopback URL (a still-downloading file) also needs ``http,tcp``.

    With ``http`` allowed, a downloading "video" that is really an HLS playlist made ffmpeg fetch the playlist's
    absolute URLs from any host the container reaches (pentest PT-2, SSRF). So the gate's input may only be opened
    by the container demuxers its files have (``partial.VIDEO_SUFFIXES``): never ``hls``, ``concat`` or the like."""
    if isinstance(path, str) and path.startswith("http://127.0.0.1:"):
        return ["-protocol_whitelist", "file,pipe,http,tcp", "-format_whitelist", GATE_FORMATS]
    return ["-protocol_whitelist", "file,pipe"]


GATE_FORMATS = "matroska,mov,avi,mpegts"  # .mkv/.webm, .mp4/.m4v/.mov, .avi, .ts/.m2ts


# ffprobe's words when the disk or share failed it, not the data (strerror texts): no word on the copy itself.
IO_FAILURES = (b"Input/output error", b"Transport endpoint is not connected", b"Stale file handle",
               b"No such file or directory", b"Permission denied", b"Connection timed out", b"Resource temporarily",
               b"Host is down", b"Connection reset by peer", b"No such device")


def _io_failure(stderr: bytes | None) -> bool:
    return any(word in (stderr or b"") for word in IO_FAILURES)


def subtitle_generation(path: Path) -> tuple[int, int, int] | None:
    """Identify the file that supplied a menu, even across a same-size, same-date replacement."""
    try:
        st = path.stat()
        return st.st_dev, st.st_ino, st.st_ctime_ns
    except OSError:
        return None


def _run_ffprobe(path: Path | str) -> dict[str, Any]:
    # Capture before a real local probe. A late completion must never be stamped with a replacement's identity.
    # Playback cache hits and partial URLs do not pass through this read.
    generation = subtitle_generation(path) if isinstance(path, Path) else None
    exe = shutil.which("ffprobe")
    if exe is None:
        raise TranscodeUnavailable("ffprobe is not installed", transient=True)
    try:
        out = subprocess.run(  # noqa: S603 - fixed argv, path already confined to a media root
            [exe, "-v", "error", *input_protocols(path), "-print_format", "json", "-show_format", "-show_streams",
             "--", str(path)],
            capture_output=True, timeout=PROBE_TIMEOUT, check=True,
        )
    except subprocess.TimeoutExpired as exc:
        raise TranscodeUnavailable(UNREADABLE, detail=f"timed out after {PROBE_TIMEOUT:g} s", transient=True) from exc
    except subprocess.CalledProcessError as exc:
        raise TranscodeUnavailable(UNREADABLE, detail=_probe_error(exc.stderr, path),
                                   transient=_io_failure(exc.stderr)) from exc
    except (subprocess.SubprocessError, OSError) as exc:
        raise TranscodeUnavailable(UNREADABLE, detail=type(exc).__name__, transient=True) from exc
    data: dict[str, Any] = json.loads(out.stdout or b"{}")
    if generation is not None:
        data["_subtitle_generation"] = list(generation)
    return data


UNREADABLE = "Could not read this file's format"


def _probe_error(stderr: bytes | None, path: Path | str) -> str:
    """ffprobe's last error line, for the log (day 28 evening): its input, a library path (titles) or the gate's URL
    (its token), is replaced by "<input>", wherever ffprobe names it."""
    lines = [line.strip() for line in (stderr or b"").decode("utf-8", "replace").splitlines() if line.strip()]
    if not lines:
        return "failed with no message"
    line = lines[-1]
    for name in sorted({str(path), Path(str(path)).name}, key=len, reverse=True):
        line = line.replace(name, "<input>")
    return line[:200]


def _float(value: object) -> float | None:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _rate(value: object) -> float | None:
    """ffprobe's frame rate ("24000/1001"), or None ("0/0", missing). The player's frozen-picture watch skips a film
    under 5 fps (app.js frozenWatch, day-4 review: a still image reads as frozen)."""
    num, _, den = str(value or "").partition("/")
    rate = _float(num) if not den else (_float(num) or 0) / (_float(den) or math.inf)
    return round(rate, 3) if rate else None


def _stream_bps(stream: dict[str, Any]) -> int | None:
    """A stream's own bit rate: ffprobe's ``bit_rate`` (MP4), else mkvmerge's ``BPS`` tag (MKV), else None."""
    tags = stream.get("tags") or {}
    for value in (stream.get("bit_rate"), tags.get("BPS"), tags.get("BPS-eng")):
        if (bps := _float(value)) is not None:
            return int(bps)
    return None


def _video_bps(video: dict[str, Any], audios: list[dict[str, Any]], fmt: dict[str, Any]) -> int | None:
    """The source picture's bit rate (day 16, ``video_cap``): its stream's own, else the file's less the sound tracks
    whose rates are known (the kit's MKV films carry neither, so their whole rate: a little high, never low)."""
    if (own := _stream_bps(video)) is not None:
        return own
    whole = _float(fmt.get("bit_rate"))
    if whole is None:
        return None
    rest = int(whole) - sum(_stream_bps(a) or 0 for a in audios)
    return rest if rest >= LOW_RATE_FLOOR_BPS else int(whole)


def video_cap(info: dict[str, Any], mobile: bool = False) -> int | None:
    """The -maxrate (bit/s) of this plan's converted picture (day 16): the source picture's rate times its codec's
    factor (SOURCE_FACTORS), never above the rung's ceiling (``low`` LOW_VIDEO_BPS, the VOD profile ``mobile``
    MOBILE_VIDEO_BPS). None when neither is known (event /hls ``auto`` of a film whose rate isn't known: no cap).
    Day-16 review: never under the floor for the picture's size (``cap_floor``), the ceiling still over both."""
    video = info.get("video") or {}
    step = STEPS.get(quality(info))
    ceiling = step.ceiling if step else MOBILE_VIDEO_BPS if mobile else None
    source = _float(video.get("bit_rate"))
    if source is None or source < LOW_RATE_FLOOR_BPS:
        return ceiling
    capped = max(int(source * SOURCE_FACTORS.get(str(video.get("codec") or ""), SOURCE_FACTOR)), cap_floor(info))
    return capped if ceiling is None else min(capped, ceiling)


def cap_floor(info: dict[str, Any]) -> int:
    """Day-16 review: the least -maxrate (bit/s) a converted picture of this plan gets, by the size it is sent at
    (``_video_args``' box, never scaled up; an unknown size counts as the box's): CAP_FLOOR_BPS at 1920x1080, times
    the picture's share of that to the CAP_FLOOR_POWER."""
    video = info.get("video") or {}
    box_w, box_h = step_box(info)
    width, height = _float(video.get("width")) or box_w, _float(video.get("height")) or box_h
    fit = min(1.0, box_w / width, box_h / height)
    return int(CAP_FLOOR_BPS * ((width * fit) * (height * fit) / (MAX_WIDTH * MAX_HEIGHT)) ** CAP_FLOOR_POWER)


def step_box(info: dict[str, Any]) -> tuple[int, int]:
    """The box this plan's converted picture is fitted into: its step's, else MAX_WIDTH x MAX_HEIGHT."""
    step = STEPS.get(quality(info))
    return (step.width, step.height) if step else (MAX_WIDTH, MAX_HEIGHT)


def _bps_arg(bps: int) -> str:
    """FFmpeg's spelling of a rate: "1M", "8M", "959k"."""
    return f"{bps // 1_000_000}M" if bps % 1_000_000 == 0 else f"{round(bps / 1000)}k"


def rates(info: dict[str, Any], mobile: bool = False) -> dict[str, int | None]:
    """The most each quality of this plan carries on the wire, in bit/s (day 16, playback-info's ``rates``): the
    picture's cap (``video_cap``), its sound and the boxes (BOX_SHARE). ``low`` is always converted; ``auto`` only when
    the plan converts it (a copy carries the file's own rate, which the player measures). None: no cap known."""
    def most(plan: dict[str, Any], audio: int) -> int | None:
        cap = video_cap(plan, mobile) if plan.get("video") else None
        return None if cap is None else int((cap + audio) * BOX_SHARE)
    return {"auto": None if info.get("copy_video") else most(info, AUTO_AUDIO_BPS),
            "low": most(info | LOW, LOW_AUDIO_BPS)}


def step_rates(info: dict[str, Any]) -> dict[str, int | None]:
    """#256: ``rates`` for the away-from-home steps (playback-info's ``step_rates``): the most each carries on the
    wire for this film, bit/s (its cap from the source's rate, never above the step's ceiling). None: no picture."""
    def most(name: str) -> int | None:
        plan = info | step_plan(name)
        cap = video_cap(plan) if plan.get("video") else None
        return None if cap is None else int((cap + STEPS[name].audio) * BOX_SHARE)
    return {name: most(name) for name in AWAY_STEPS}


def _deep(pix_fmt: Any) -> bool:
    """More than 8 bits a sample (``yuv420p10le``, ``p010le``, ``yuv444p12le``...): the formats HDR comes in."""
    return isinstance(pix_fmt, str) and re.search(r"1[0-6](?:le|be)$", pix_fmt) is not None


def _colour(stream: dict[str, Any]) -> dict[str, Any]:
    """A video stream's colour for the plan (``COLOUR_KEYS``); None where ffprobe has none. ``dovi``: its Dolby Vision
    configuration (``_dovi``), or None."""
    return {key: stream.get(name) if isinstance(stream.get(name), str) else None
            for key, name in COLOUR_KEYS.items()} | {"dovi": _dovi(stream)}


def _dovi(stream: dict[str, Any]) -> dict[str, Any] | None:
    """The stream's Dolby Vision configuration record (ffprobe's ``side_data_list``): ``profile`` and ``compat``
    (``dv_bl_signal_compatibility_id``: 0 = no base layer anything but a Dolby Vision decoder shows right), or None."""
    for side in stream.get("side_data_list") or []:
        if isinstance(side, dict) and "dv_profile" in side:
            compat = side.get("dv_bl_signal_compatibility_id")
            return {"profile": side.get("dv_profile"), "compat": compat if isinstance(compat, int) else None}
    return None


def raw_wrong_colours(raw: dict[str, Any] | None) -> bool:
    """``wrong_colours`` from ffprobe's raw answer (a downloading file's warm-up probe, ``partial_raw``)."""
    video = _first_video(raw or {})
    return video is not None and wrong_colours({"video": {"dovi": _dovi(video)}})


WRONG_COLOURS = ("This copy’s colours would look wrong: it’s Dolby Vision only, with no HDR10 picture we can show. "
                 "Try another copy.")


def wrong_colours(info: dict[str, Any] | None) -> bool:
    """Day 45 (docs/PICTURE.md "Dolby Vision without HDR10"): the plan's picture is Dolby Vision with no base layer
    (profile 5, compatibility id 0). Its colours are reshaped by the Dolby Vision data only: shown as plain HEVC (every
    client we have) or converted as SDR (our ffmpeg can't apply it) it comes out green and purple, so it is never
    played."""
    dovi = ((info or {}).get("video") or {}).get("dovi")
    return isinstance(dovi, dict) and (dovi.get("compat") == 0 or (dovi.get("compat") is None
                                                                    and dovi.get("profile") == 5))


def _first_video(raw: dict[str, Any]) -> dict[str, Any] | None:
    """The stream ``plan`` delivers: the first video that is not cover art."""
    return next((s for s in raw.get("streams", []) if s.get("codec_type") == "video"
                 and not (s.get("disposition") or {}).get("attached_pic")), None)


def hdr(info: dict[str, Any]) -> str | None:
    """The plan's HDR transfer (``smpte2084`` or ``arib-std-b67``), or None for SDR and plans stored before day 39
    (whose 10-bit ones the next probe() upgrades: ``_needs_colour``)."""
    transfer = (info.get("video") or {}).get("transfer")
    return transfer if transfer in HDR_TRANSFERS else None


def plan(raw: dict[str, Any], container_mime: str, *, hevc: bool = False) -> dict[str, Any]:
    """Decide how to deliver a probed file. Pure function so it is easy to test."""
    streams = raw.get("streams", [])
    fmt = raw.get("format", {})
    videos = [s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    video = videos[0] if videos else None
    audio = [
        {
            "index": i,
            "codec": s.get("codec_name"),
            "profile": s.get("profile"),
            "channels": s.get("channels"),
            "language": (s.get("tags") or {}).get("language"),
            "title": (s.get("tags") or {}).get("title"),
            "default": bool((s.get("disposition") or {}).get("default")),
            # The file's own stream number, as ffmpeg names it in "Error while decoding stream #0:N" (day 5,
            # ``SoundCheck``). Plans stored before day 5 have none: ``SoundCheck.stream`` assumes video first.
            "stream": s.get("index"),
        }
        for i, s in enumerate(audios)
    ]
    duration = _float(fmt.get("duration")) or (_float(video.get("duration")) if video else None)
    vcodec = video.get("codec_name") if video else None
    pix_fmt = video.get("pix_fmt") if video else None
    first_audio = audio[0]["codec"] if audio else None

    hevc_copy = hevc and vcodec == "hevc" and pix_fmt in COPY_PIX_FMTS | {"yuv420p10le"}
    copy_video = video is None or (vcodec == "h264" and pix_fmt in COPY_PIX_FMTS) or hevc_copy
    # HEVC in MP4 must carry the hvc1 sample entry for Apple playback. Repack
    # hev1-tagged files instead of asking Safari to decode the wrong entry.
    direct_video = video is None or (vcodec in DIRECT_VIDEO and pix_fmt in COPY_PIX_FMTS) or (
        hevc_copy and (video or {}).get("codec_tag_string") == "hvc1"
    )
    direct = (
        fmt.get("format_name") in DIRECT_CONTAINERS
        and container_mime in {"video/mp4", "video/webm", "audio/mp4"}
        and direct_video
        and (first_audio is None or first_audio in (
            COPY_AUDIO if container_mime in {"video/mp4", "audio/mp4"} else DIRECT_AUDIO
        ))
        and (first_audio != "aac" or audio[0]["profile"] in {None, "LC"})
        and len(audio) <= 1
        and (not audio or (audio[0]["channels"] or 2) <= 2)
    )
    if direct:
        mode, reason = "direct", "Plays natively in the browser."
    elif copy_video:
        mode, reason = "remux", "Repackaged for the browser; original video quality is preserved."
    else:
        mode, reason = "transcode", f"Converted to H.264 on the fly ({vcodec or 'unknown'} video)."
    return {
        "mode": mode,
        "reason": reason,
        "duration": duration,
        "video": {"codec": vcodec, "pix_fmt": pix_fmt, "width": video.get("width"), "height": video.get("height"),
                  "fps": _rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate")),
                  "bit_rate": _video_bps(video, audios, fmt),  # day 16: video_cap
                  **(_colour(video) if _deep(pix_fmt) else {})}  # day 39: hdr()
        if video else None,
        "audio": audio,
        "copy_video": copy_video,
        "subtitle_streams": _subtitle_streams(streams),
        **({"_subtitle_generation": raw["_subtitle_generation"]} if "_subtitle_generation" in raw else {}),
    }


# ----- Apple and copied HEVC from MP4 (day 5, docs/IOS-PLAYBACK.md "Day 5: Apple and MP4 HEVC")
# Copied HEVC from an MP4/M4V/MOV source never played on an iPhone, through either Apple engine (hls.js on
# ManagedMediaSource, Apple's own HLS player), even after day 1 rebuilt its hvcC (``hevc_mp4toannexb``,
# ``complete_hvcc``), while copied HEVC from MKV plays on the same phone. What else differs (the ``hev1`` source's
# extra fiel/colr/btrt boxes, its empty sdtp, a 959:960 pixel aspect) cannot be tried on an Apple decoder here, and
# every re-encode of the film played. So an Apple client never gets such a copy: the plan re-encodes it to H.264 from
# the first session (NVENC, as the player's forced re-encode does). Other clients keep the copy as before. The stored
# plan stays client-neutral; ``for_client`` decides on every read, so plans stored before this rule need no
# migration. A file the player reports Apple refused (``refuse_copy``) is not copied for Apple either, whatever its
# codec and container.
APPLE_REFUSED = "apple_copy_refused"  # plan field: the player reported both Apple engines refused this file's copy
# Day-5 review: the mark is when it was made (epoch seconds) and lasts APPLE_REFUSED_SECONDS (an iOS update may play the
# copy by then; the next refusal marks it again), or until the administrator clears it (``clear_refused``). A mark of
# the first day-5 build (``True``, never deployed) reads as 1970: expired.
APPLE_REFUSED_SECONDS = 30 * 86400
# Day 6, PT-15 (docs/SECURITY.md "Day 6: PT-15"): a report is the client's word and its User-Agent, both the member's
# to set. So it counts only for a file whose Apple plan copies HEVC video (``copies_hevc_for_apple``; H.264 always
# played), and at first only for the reporting account (APPLE_REFUSED_BY, account -> when): that account's Apple
# devices re-encode it. APPLE_REFUSED, the household-wide mark, is made when a second account reports it within the
# 30 days, or the administrator does (as library health's played spots, ``health.report_played``).
APPLE_REFUSED_BY = "apple_copy_refused_by"
APPLE_REFUSED_BY_MAX = 32  # accounts kept per file (the newest); a family has a handful
APPLE_HEVC_MP4 = "Converted to H.264 on the fly: Apple devices don't play HEVC copied from this MP4."
# Day-6 review: the mark is the account's or the household's, not this device's (another Apple device may have made it).
APPLE_REFUSED_REASON = "Converted to H.264 on the fly: an Apple device on this account couldn't play the copied video."
APPLE_REFUSED_HOUSEHOLD_REASON = ("Converted to H.264 on the fly: an Apple device in this household couldn't play the "
                                  "copied video.")
_NOT_APPLE = ("Chrome/", "Chromium/", "Firefox/", "Edg/")  # other engines a Mac user agent may name


def apple_client(user_agent: str | None) -> bool:
    """Does this request come from an Apple media engine? Every iPhone/iPad browser and the iPhone app's WebView
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko)
    Mobile/15E148", no "Safari") are WebKit with CoreMedia underneath, Chrome and Firefox for iOS included. On a Mac
    (and an iPad asking for the desktop site) only Safari and other WebKit apps: Chrome, Edge, Firefox and the
    Electron desktop app decode with their own engines. TVs, Android and Roku never say iPhone or Macintosh.
    Day-5 review: Apple's media engine asking for itself ("AppleCoreMedia/1.0.0.21G83 (Macintosh; U; Intel Mac OS X
    12_5; en_us)": Safari's native HLS segment requests, QuickTime, an Apple TV) is CoreMedia whatever it names."""
    ua = user_agent or ""
    if any(marker in ua for marker in ("iPhone", "iPad", "iPod", "AppleCoreMedia/")):
        return True
    return "Macintosh" in ua and "AppleWebKit/" in ua and not any(marker in ua for marker in _NOT_APPLE)


def apple_copy_refused(info: dict[str, Any], path: Path | str, account: str | None = None) -> str | None:
    """Why an Apple client must not get this plan's copied video, or None. ``"hevc_mp4"``: HEVC from an ISO BMFF
    source (``MP4_SUFFIXES``; a downloading file's gate URL keeps the suffix); ``"refused"``: copied HEVC the player
    reported both Apple engines refused (``refuse_copy``), household-wide or by this ``account`` (day 6, PT-15: a
    mark on anything but copied HEVC is never honoured)."""
    if not info.get("copy_video") or not info.get("video"):
        return None  # converted already, or audio only
    if info["video"].get("codec") != "hevc":
        return None
    if str(path).lower().endswith(MP4_SUFFIXES):
        return "hevc_mp4"  # never copied for Apple, marked or not
    if refused_live(info) or (account is not None and account in refused_by(info)):
        return "refused"
    return None


def copies_hevc_for_apple(info: dict[str, Any], path: Path | str) -> bool:
    """Does this plan give an Apple client copied HEVC video (``for_client`` with no mark)? The only copy a
    ``copy_refused`` report can be about (PT-15): copied H.264 plays on every Apple device, a converted plan copies
    nothing, and HEVC from an MP4 is re-encoded for Apple already (``"hevc_mp4"``)."""
    return (bool(info.get("copy_video")) and (info.get("video") or {}).get("codec") == "hevc"
            and not str(path).lower().endswith(MP4_SUFFIXES))


def for_client(info: dict[str, Any], path: Path | str, *, apple: bool, account: str | None = None) -> dict[str, Any]:
    """The plan as this client gets it: unchanged, except that an Apple client re-encodes the video
    ``apple_copy_refused`` names for its ``account`` (``mode`` "transcode", ``apple_reencode`` the cause), and that
    who reported a refusal (APPLE_REFUSED_BY) is left out for everyone. A new dict when it changes: the cached plan
    is shared by every client."""
    why = apple_copy_refused(info, path, account) if apple else None
    if APPLE_REFUSED_BY in info or "_subtitle_generation" in info:
        info = {k: v for k, v in info.items() if k not in (APPLE_REFUSED_BY, "_subtitle_generation")}
    if why is None:
        return info
    if why == "hevc_mp4" and info.get("mode") == "direct":
        # An hvc1 MP4 that Safari opens as it is (an iPhone's own recording): the file plays natively, as before;
        # only a conversion of it (the greedy cache asks for one) re-encodes instead of copying.
        return info | {"copy_video": False, "apple_reencode": why}
    reason = APPLE_HEVC_MP4 if why == "hevc_mp4" else APPLE_REFUSED_HOUSEHOLD_REASON if refused_live(info) \
        else APPLE_REFUSED_REASON
    return info | {"copy_video": False, "mode": "transcode", "apple_reencode": why, "reason": reason}


def refused_live(info: dict[str, Any], now: float | None = None) -> bool:
    """Is this plan's ``refuse_copy`` mark still in force (made within APPLE_REFUSED_SECONDS)?"""
    since = info.get(APPLE_REFUSED)
    if isinstance(since, bool) or not isinstance(since, int | float):
        return False
    return (time.time() if now is None else now) - since < APPLE_REFUSED_SECONDS


def refused_by(info: dict[str, Any], now: float | None = None) -> dict[str, float]:
    """The accounts whose own ``refuse_copy`` mark on this plan is in force, with when each was made (PT-15)."""
    marks, now = info.get(APPLE_REFUSED_BY), time.time() if now is None else now
    if not isinstance(marks, dict):
        return {}
    return {str(who): float(at) for who, at in marks.items()
            if isinstance(at, int | float) and not isinstance(at, bool) and now - at < APPLE_REFUSED_SECONDS}


# What refuse_copy did (day-6 review: the log said "copies no HEVC video" when SQLite failed).
REFUSE_MARKED = "marked"
REFUSE_NO_PLAN = "no_plan"  # no plan of this file version is stored (a downloading file's is under its gate key)
REFUSE_NOT_HEVC = "not_hevc"  # its Apple plan copies no HEVC video: nothing to refuse
REFUSE_UNREADABLE = "unreadable"  # the stored plans couldn't be read: nothing marked
REFUSE_NOT_STORED = "not_stored"  # marked, but the marks couldn't be written to SQLite: in memory only


@dataclass(frozen=True)
class Refusal:
    """:func:`refuse_copy`'s answer: ``outcome`` (REFUSE_*); ``marks``, the marks now on the plans (for
    :func:`remember_refused`; with REFUSE_NOT_STORED in memory only, until a restart), else None; ``error``, the
    SQLite failure's type and message (never a path) for the log."""
    outcome: str
    marks: dict[str, Any] | None = None
    error: str | None = None


def refuse_copy(path: Path, stamp: tuple[int, float], container_mime: str, db: Any, *, account: str,
                admin: bool = False) -> Refusal:
    """``account``'s player saw both Apple engines refuse this file's copied video: mark this file version's stored
    plans (both ``hevc`` variants), so that account's Apple clients re-encode it from now on (``for_client``), and
    every account's once a second account reported it within APPLE_REFUSED_SECONDS, or the administrator (``admin``)
    did (PT-15). Only for a file whose stored plan copies HEVC for Apple (``copies_hevc_for_apple``): anything else is
    left unmarked. A changed file (new size or mtime) is planned afresh, unmarked. Blocking (SQLite): run in a
    thread, then :func:`remember_refused` with the result's ``marks`` on the event loop. Returns a :class:`Refusal`:
    the marks now on the plans (APPLE_REFUSED_BY, and APPLE_REFUSED when household-wide), or why nothing was marked
    (no stored plan, not copied HEVC, or SQLite failed). Day-6 review: one read-merge-write under
    :func:`_rewrite_plans`'s lock, so two accounts reporting at once both count, and a clear is never undone."""
    if db is None:
        return Refusal(REFUSE_NO_PLAN)
    now, found = time.time(), Refusal(REFUSE_NO_PLAN)

    def mark(rows: dict[tuple[Any, ...], dict[str, Any]]) -> dict[tuple[Any, ...], dict[str, Any]]:
        nonlocal found
        if not rows:
            return {}
        if not any(copies_hevc_for_apple(row, path) for row in rows.values()):
            found = Refusal(REFUSE_NOT_HEVC)
            return {}
        by: dict[str, float] = {}
        for row in rows.values():  # both variants are marked together, but one may have been stored later
            by |= refused_by(row, now)
        by[account] = now
        by = dict(sorted(by.items(), key=lambda item: item[1])[-APPLE_REFUSED_BY_MAX:])
        household = next((float(row[APPLE_REFUSED]) for row in rows.values() if refused_live(row, now)), None)
        if household is None and (admin or len(by) >= 2):
            household = now
        marks = {APPLE_REFUSED_BY: by} | ({APPLE_REFUSED: household} if household is not None else {})
        found = Refusal(REFUSE_MARKED, marks)
        return {key: row | marks for key, row in rows.items()}

    try:
        _rewrite_plans(db, _stored_keys(path, stamp, container_mime), mark)
    except PlanStoreError as exc:
        if exc.stage == "read":
            return Refusal(REFUSE_UNREADABLE, error=str(exc))
        return Refusal(REFUSE_NOT_STORED, found.marks, str(exc))
    return found


def remember_refused(path: Path, stamp: tuple[int, float], container_mime: str, marks: dict[str, Any]) -> None:
    """The in-memory half of :func:`refuse_copy` (its ``marks``), on the event loop (where ``probe`` changes the
    cache)."""
    for key in _stored_keys(path, stamp, container_mime):
        memo = _probe_cache.get(key)
        if memo is not None:
            _probe_cache[key] = memo | marks


def clear_refused(path: Path, stamp: tuple[int, float], container_mime: str, db: Any) -> bool:
    """The administrator clears :func:`refuse_copy`'s mark on this file version (day-5 review): Apple clients get its
    copy again. Blocking (SQLite): run in a thread, then :func:`forget_refused` on the event loop. True when a stored
    plan was marked (expired or not). Every account's own mark goes too (day 6, PT-15). Day-6 review: under
    :func:`_rewrite_plans`'s lock, so a report at the same time can't write back the marks it read. Day 7: a failed
    read or write raises :class:`PlanStoreError` (it was logged and read as cleared: the route said 204); the caller
    still clears this process's copy (:func:`forget_refused`) and says the stored marks remain."""
    if db is None:
        return False
    cleared = False

    def clear(rows: dict[tuple[Any, ...], dict[str, Any]]) -> dict[tuple[Any, ...], dict[str, Any]]:
        nonlocal cleared
        marked = {key: row for key, row in rows.items() if APPLE_REFUSED in row or APPLE_REFUSED_BY in row}
        cleared = bool(marked)
        return {key: {k: v for k, v in row.items() if k not in (APPLE_REFUSED, APPLE_REFUSED_BY)}
                for key, row in marked.items()}

    _rewrite_plans(db, _stored_keys(path, stamp, container_mime), clear)
    return cleared


def cached_plans(path: Path, stamp: tuple[int, float], container_mime: str) -> list[dict[str, Any]]:
    """This file version's plans in memory (either ``hevc`` variant), for :func:`refused_marks`. On the event loop,
    where ``probe`` changes the cache (day-6 review); the dicts are never changed in place, only replaced."""
    return [memo for key in _stored_keys(path, stamp, container_mime) if (memo := _probe_cache.get(key)) is not None]


def refused_marks(path: Path, stamp: tuple[int, float], container_mime: str, db: Any,
                  cached: Collection[dict[str, Any]] = ()) -> dict[str, Any] | None:
    """The :func:`refuse_copy` marks in force on this file version, from either ``hevc`` variant, in memory
    (``cached``: :func:`cached_plans`, read on the event loop first; day-6 review: never the cache from here) or
    SQLite:
    ``{"at": the newest mark's time, "everyone": the household-wide mark (APPLE_REFUSED) is in force, "accounts": how
    many accounts' own marks (APPLE_REFUSED_BY, PT-15) are}``, never who; None when there is none (or all expired).
    The administrator's ``playback-info`` says it (``copy_refused``, day 6), for the title page's "Copy again for
    Apple", which :func:`clear_refused` answers. Blocking (SQLite): run in a thread."""
    now, times, everyone, by = time.time(), [], False, set()
    stored = [_load_plan(db, key) for key in _stored_keys(path, stamp, container_mime)] if db is not None else []
    for plan in [*cached, *stored]:
        if plan is None:
            continue
        if refused_live(plan, now):
            everyone = True
            times.append(float(plan[APPLE_REFUSED]))
        accounts = refused_by(plan, now)
        by |= set(accounts)
        times += accounts.values()
    if not times:
        return None
    return {"at": max(times), "everyone": everyone, "accounts": len(by)}


def forget_refused(path: Path, stamp: tuple[int, float], container_mime: str) -> bool:
    """The in-memory half of :func:`clear_refused`, on the event loop. True when a cached plan was marked."""
    cleared = False
    for key in _stored_keys(path, stamp, container_mime):
        memo = _probe_cache.get(key)
        if memo is not None and (APPLE_REFUSED in memo or APPLE_REFUSED_BY in memo):
            cleared = True
            _probe_cache[key] = {k: v for k, v in memo.items() if k not in (APPLE_REFUSED, APPLE_REFUSED_BY)}
    return cleared


SUBTITLE_TAGS = ("language", "title")
PARTIAL_SUBTITLES = ("comment", "lyrics", "karaoke")
SUBTITLE_DISPOSITIONS = ("default", "forced", "hearing_impaired", *PARTIAL_SUBTITLES)


def current_subtitle_summary(streams: Any) -> bool:
    """Old summaries dropped partial-track flags. Explicit zeros distinguish complete summaries."""
    return isinstance(streams, list) and all(
        all(flag in (s.get("disposition") or {}) for flag in PARTIAL_SUBTITLES) for s in streams
    )


def _subtitle_streams(streams: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the subtitle menu needs of each subtitle stream, kept with the plan in ffprobe's own shape (app/subtitles.py
    reads it like ffprobe's output). The menu then needs no ffprobe of its own: a cold one took 4-10 s on the loaded
    library disk (docs/IOS-PLAYBACK.md, "Instant subtitles", round 4)."""
    out = []
    for s in streams:
        if s.get("codec_type") != "subtitle":
            continue
        tags, disposition = s.get("tags") or {}, s.get("disposition") or {}
        out.append({"index": s.get("index"), "codec_type": "subtitle", "codec_name": s.get("codec_name"),
                    "tags": {k: tags[k] for k in SUBTITLE_TAGS if tags.get(k) is not None},
                    "disposition": {k: int(bool(disposition.get(k))) for k in SUBTITLE_DISPOSITIONS}})
    return out


def _stored_keys(path: Path, stamp: tuple[int, float], container_mime: str) -> list[tuple[str, int, float, str, bool]]:
    return [(str(path), int(stamp[0]), float(stamp[1]), container_mime, hevc) for hevc in (False, True)]


def _same_generation(plan: dict[str, Any], generation: tuple[int, int, int] | None) -> bool:
    return generation is None or plan.get("_subtitle_generation") == list(generation)


def cached_subtitle_streams(path: Path, stamp: tuple[int, float], container_mime: str,
                            generation: tuple[int, int, int] | None = None) -> list[dict[str, Any]] | None:
    """:func:`subtitle_streams` from memory only, on the event loop (where ``probe`` changes ``_probe_cache``; day 7,
    as day-6 review finding 3): the caller hands the answer to the thread that reads SQLite."""
    for key in _stored_keys(path, stamp, container_mime):
        found = _probe_cache.get(key)
        if (found is not None and _same_generation(found, generation)
                and isinstance(found.get("subtitle_streams"), list)):
            return list(found["subtitle_streams"])
    return None


def subtitle_streams(path: Path, stamp: tuple[int, float], container_mime: str, db: Any,
                     cached: list[dict[str, Any]] | None = None,
                     generation: tuple[int, int, int] | None = None) -> list[dict[str, Any]] | None:
    """The subtitle streams a playback probe of this file version (``stamp``: its indexed size and mtime) kept, from
    memory (``cached``: :func:`cached_subtitle_streams`, read on the event loop first; never the cache from here) or
    SQLite, either ``hevc`` variant. None when it was not probed yet or its plan was stored before these were kept;
    :func:`keep_subtitle_streams` then adds them. Blocking (SQLite): run in a thread."""
    if cached is not None:
        return list(cached)
    for key in _stored_keys(path, stamp, container_mime):
        found = _load_plan(db, key) if db is not None else None
        if (found is not None and _same_generation(found, generation)
                and isinstance(found.get("subtitle_streams"), list)):
            return list(found["subtitle_streams"])
    return None


def keep_subtitle_streams(path: Path, stamp: tuple[int, float], container_mime: str, db: Any,
                          raw: dict[str, Any], generation: tuple[int, int, int] | None = None) -> list[dict[str, Any]]:
    """The subtitle menu had to run its own ffprobe (``raw``) for a plan stored before subtitle streams were kept:
    add them to this file version's plans in SQLite, so it never has to again. Only plans that exist are changed;
    nothing else in them is. Blocking (SQLite): run in a thread. Returns the kept streams, for
    :func:`remember_subtitle_streams` on the event loop (``_probe_cache`` is only changed there)."""
    kept = _subtitle_streams(raw.get("streams", []))
    marker = {"_subtitle_generation": list(generation)} if generation is not None else {}
    if db is not None:
        with contextlib.suppress(PlanStoreError):  # a cache: the menu has its streams either way
            # Under the lock (day-6 review), so it never writes back a plan without a refuse_copy mark made meanwhile.
            _rewrite_plans(db, _stored_keys(path, stamp, container_mime),
                           lambda rows: {key: row | {"subtitle_streams": kept} | marker
                                         for key, row in rows.items()
                                         if not _same_generation(row, generation)
                                         or not current_subtitle_summary(row.get("subtitle_streams"))})
    return kept


def remember_subtitle_streams(path: Path, stamp: tuple[int, float], container_mime: str,
                              kept: list[dict[str, Any]], generation: tuple[int, int, int] | None = None) -> None:
    """The in-memory half of :func:`keep_subtitle_streams`: on the event loop, where probe() changes the cache."""
    for key in _stored_keys(path, stamp, container_mime):
        memo = _probe_cache.get(key)
        if memo is not None and (not _same_generation(memo, generation)
                                 or not current_subtitle_summary(memo.get("subtitle_streams"))):
            marker = {"_subtitle_generation": list(generation)} if generation is not None else {}
            _probe_cache[key] = memo | {"subtitle_streams": kept} | marker


async def probe(path: Path, container_mime: str, *, hevc: bool = False, source: str | None = None,
                key: str | None = None, stamp: tuple[int, float] | None = None, db: Any = None,
                apple: bool = False, account: str | None = None) -> dict[str, Any]:
    """``source``/``key``: read a still-downloading file through the partial-file gate URL, cached
    under a stable key (the file's size and mtime change while it downloads).

    ``stamp``: the file's indexed (size, mtime), so a cache hit needs no disk access (a stat on the NAS's
    NTFS downloads disk can take a second). ``db``: also keep plans in SQLite, so a restart does not
    send the next Play back to ffprobe (8 s on a cold disk).

    ``apple``: the request comes from an Apple media engine (``apple_client``); the plan is then ``for_client``'s
    (day 5), with ``account``'s own ``copy_refused`` marks (day 6, PT-15). Cached and stored plans are the same for
    every client."""
    gpu.start()  # GPU detection runs in the background before anyone presses Play (the warm-up probes at startup)
    if source is not None:
        cache_key = (key or source, 0, 0.0, container_mime, hevc)
    else:
        if stamp is None:
            st = await asyncio.to_thread(path.stat)
            stamp = (st.st_size, st.st_mtime)
        cache_key = (str(path), int(stamp[0]), float(stamp[1]), container_mime, hevc)
    cached: dict[str, Any] | None = None
    for _ in range(3):
        cached = _probe_cache.get(cache_key)
        if cached is not None:
            break
        if source is not None:  # a downloading file: one ffprobe answers both codec variants (and the gate's warm-up)
            if db is not None:
                cached = await asyncio.to_thread(_load_plan_marked, db, cache_key)
                _probe_step("probe_read")
            if cached is None:
                raw = await probe_partial(source, key or source)
                cached = plan(raw, container_mime, hevc=hevc)
                _probe_step("probe_ffprobe")
                if db is not None:
                    cached = await _store_briefly(_store_new_plan, _marked_plan, db, cache_key, cached)
                    _probe_step("probe_store")
            if cache_key not in _probe_cache:
                cached = _with_sibling_marks(cached, _probe_cache.get(_sibling_key(cache_key)))
                _probe_cache[cache_key] = cached
            break
        results = await _probe_finished_file(path, stamp, container_mime, hevc, cache_key, db)
        if hevc in results:
            cached = results[hevc]
            break
    if cached is None:
        raw = await jobs.probe(_run_ffprobe, path)
        cached = plan(raw, container_mime, hevc=hevc)
        _probe_step("probe_ffprobe")
    if cache_key in _probe_cache:
        _probe_cache.move_to_end(cache_key)
    while len(_probe_cache) > PROBE_CACHE_ENTRIES:
        _probe_cache.popitem(last=False)
    if wrong_colours(cached):
        # Day 45: never played with wrong colours. The plan stays stored as it is (a later ffmpeg that applies the
        # Dolby Vision data only drops this refusal); every Play answers it as a copy that can't play: playback-info's
        # "unreadable" (a finished copy is listed in Library health and replaced), a conversion's 422.
        raise TranscodeUnavailable(WRONG_COLOURS, detail="dolby vision without a base layer")
    return for_client(cached, path, apple=apple, account=account)


def _with_file_rate(info: dict[str, Any], size: int) -> dict[str, Any]:
    """A plan stored before day 16 has no ``video.bit_rate`` (``video_cap``): the file's own rate stands in (its indexed
    ``size`` over the duration, sound included: a little high, never low), in memory only. A new dict when it
    changes; anything else as it was."""
    video, duration = info.get("video"), _float(info.get("duration"))
    if not isinstance(video, dict) or "bit_rate" in video or not duration or not size or size <= 0:
        return info
    return info | {"video": video | {"bit_rate": int(size * 8 / duration)}}


def _needs_colour(info: dict[str, Any] | None) -> bool:
    """A 10-bit plan stored before day 39 (no ``transfer``, so ``hdr`` can't tell an HDR film from SDR) or day 45 (no
    ``dovi``, so ``wrong_colours`` can't see a Dolby Vision-only picture)."""
    video = (info or {}).get("video")
    return isinstance(video, dict) and _deep(video.get("pix_fmt")) and ("transfer" not in video or "dovi" not in video)


def _with_colour(info: dict[str, Any] | None, colour: dict[str, Any]) -> dict[str, Any] | None:
    return info | {"video": info["video"] | colour} if info is not None and _needs_colour(info) else info


async def _colour_stored(path: Path, db: Any, keys: tuple[tuple[Any, ...], tuple[Any, ...]],
                         cached: dict[str, Any], other: dict[str, Any] | None,
                         ) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Day 39: give stored 10-bit plans their colour (``COLOUR_KEYS``) with one ffprobe, once per film: the first Play
    after the upgrade pays it (a fraction of a second on a warm disk, and it warms the disk ffmpeg reads next). Both
    codec variants are rewritten in place, so their refusal marks stay. A failed probe or store keeps the plans as
    they were (the film converts as before, without a tone map) and is logged; ``_probe_cache`` then keeps this
    process from probing again."""
    try:
        raw = await jobs.probe(_run_ffprobe, path)
    except Exception as exc:  # noqa: BLE001 - an upgrade: Play goes on with the stored plan
        log.warning("Colour probe for a stored plan failed: %s", exc)
        return cached, other
    finally:
        _probe_step("probe_ffprobe")
    colour = _colour(_first_video(raw) or {})
    cached, other = _with_colour(cached, colour) or cached, _with_colour(other, colour)
    if db is not None:
        def change(rows: dict[tuple[Any, ...], dict[str, Any]]) -> dict[tuple[Any, ...], dict[str, Any]]:
            return {key: row | {"video": row["video"] | colour} for key, row in rows.items() if _needs_colour(row)}
        await _store_briefly(_rewrite_colour, None, db, keys, change)
        _probe_step("probe_store")
    return cached, other


def _rewrite_colour(db: Any, keys: Collection[tuple[Any, ...]],
                    change: Callable[[dict[tuple[Any, ...], dict[str, Any]]], dict[tuple[Any, ...], dict[str, Any]]],
                    ) -> None:
    """:func:`_colour_stored`'s write: a failure is logged (Play has its plan either way)."""
    try:
        _rewrite_plans(db, keys, change)
    except PlanStoreError as exc:
        log.warning("Storing a plan's colour failed (%s): %s", exc.stage, exc)


# ffprobe's raw answer for files still downloading, by the gate's stable key (``partial.PartialFile.key``). The
# partial-file gate probes a download in the background as soon as its opening is on disk (docs/PLAY-NOW.md,
# "Streaming threshold"); Play then plans from this answer for either codec variant without running ffprobe again,
# and a probe already running is joined rather than started twice.
PARTIAL_RAW_ENTRIES = 64
_partial_raw: OrderedDict[str, dict[str, Any]] = OrderedDict()
_partial_running: dict[str, asyncio.Task[dict[str, Any]]] = {}
# In-flight finished-file probe dedup: parallel Play + subtitles + credits (and hevc=False + hevc=True) share one
# ffprobe + DB-store pass and stay coalesced until _probe_cache is populated.
_probe_running: dict[tuple[str, int, float, str], asyncio.Task[dict[bool, dict[str, Any]]]] = {}


async def _probe_finished_file(path: Path, stamp: tuple[int, float], container_mime: str, hevc: bool,
                               cache_key: tuple[Any, ...], db: Any) -> dict[bool, dict[str, Any]]:
    """Load or probe a finished file once per (path, size, mtime, mime); returns ``{hevc: plan}``."""
    file_key = (str(path), int(stamp[0]), float(stamp[1]), container_mime)
    task = _probe_running.get(file_key)
    if task is None or task.get_loop() is not asyncio.get_running_loop():
        async def run() -> dict[bool, dict[str, Any]]:
            other_key = _sibling_key(cache_key)
            cached: dict[str, Any] | None = None
            other: dict[str, Any] | None = None
            if db is not None:
                cached, other = await asyncio.to_thread(_load_plans_marked, db, cache_key)
                _probe_step("probe_read")
            if cached is None:
                raw = await jobs.probe(_run_ffprobe, path)  # its own pool: never queued behind quick DB calls
                cached = plan(raw, container_mime, hevc=hevc)
                other = plan(raw, container_mime, hevc=not hevc)
                _probe_step("probe_ffprobe")
                if db is not None:
                    cached, other = await _store_briefly(_store_new_plans, _marked_plans, db, cache_key, cached,
                                                         other_key, other)
                    _probe_step("probe_store")
                other = _with_file_rate(other, stamp[0])
            else:
                if _needs_colour(cached) or _needs_colour(other):
                    cached, other = await _colour_stored(path, db, (cache_key, other_key), cached, other)
                cached = _with_file_rate(cached, stamp[0])
                if other is not None:
                    other = _with_file_rate(other, stamp[0])
            results: dict[bool, dict[str, Any]] = {}
            if other is not None:
                if other_key not in _probe_cache and PROBE_CACHE_ENTRIES >= 2:
                    _probe_cache[other_key] = _with_sibling_marks(other, cached)
                results[not hevc] = _probe_cache.get(other_key, _with_sibling_marks(other, cached))
            if cache_key not in _probe_cache:
                cached = _with_sibling_marks(cached, _probe_cache.get(other_key))
                _probe_cache[cache_key] = cached
            results[hevc] = _probe_cache[cache_key]
            return results

        task = asyncio.ensure_future(run())
        _probe_running[file_key] = task

        def done(finished: asyncio.Task[dict[bool, dict[str, Any]]]) -> None:
            if _probe_running.get(file_key) is finished:
                _probe_running.pop(file_key, None)
            if not finished.cancelled():
                finished.exception()

        task.add_done_callback(done)
    return await asyncio.shield(task)


def partial_raw(key: str) -> dict[str, Any] | None:
    """The stored ffprobe answer for a downloading file, if it was probed in this process."""
    return _partial_raw.get(key)


async def probe_partial(source: str, key: str) -> dict[str, Any]:
    """ffprobe a downloading file through its gate URL ``source`` once per ``key``; concurrent callers share the run.
    An answer without a video stream (the reader saw too little of the file) is returned but not kept."""
    if (raw := _partial_raw.get(key)) is not None:
        return raw
    task = _partial_running.get(key)
    if task is None or task.get_loop() is not asyncio.get_running_loop():  # another loop's run (tests) is not ours
        task = asyncio.ensure_future(jobs.probe(_run_ffprobe, source))
        _partial_running[key] = task

        def done(finished: asyncio.Task[dict[str, Any]]) -> None:
            if _partial_running.get(key) is finished:
                _partial_running.pop(key, None)
            if finished.cancelled() or finished.exception() is not None:
                return
            found = finished.result()
            if any(s.get("codec_type") == "video" for s in found.get("streams", [])):
                _partial_raw[key] = found
                _partial_raw.move_to_end(key)
                while len(_partial_raw) > PARTIAL_RAW_ENTRIES:
                    _partial_raw.popitem(last=False)

        task.add_done_callback(done)
    return await asyncio.shield(task)  # a caller that gives up (a poll's short wait) leaves the run going


PROBE_STORE_ENTRIES = 5000


def _plan_key(cache_key: tuple[Any, ...]) -> str:
    return json.dumps(list(cache_key))


def _fetch_plan(db: Any, cache_key: tuple[Any, ...]) -> dict[str, Any] | None:
    """The stored plan, or None when there is none. Raises what SQLite (or a damaged row) raises."""
    with db.connect() as conn:
        row = conn.execute("SELECT plan FROM probe_cache WHERE cache_key=?", (_plan_key(cache_key),)).fetchone()
    return None if row is None else dict(json.loads(row["plan"]))


_PLAN_ROW_FILTER = (
    "cache_key NOT LIKE '[\"vod-index\",%' "
    "AND cache_key NOT LIKE '[\"cuda-lost\",%' "
    "AND cache_key NOT LIKE '[\"low-failed\",%' "
    "AND cache_key NOT LIKE '[\"credits\",%'"
)


def _put_plan(db: Any, cache_key: tuple[Any, ...], result: dict[str, Any]) -> None:
    """Store a plan (the newest PROBE_STORE_ENTRIES plan rows are kept; vod-index/marks/credits stay separate)."""
    with db.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO probe_cache(cache_key, plan, created_at) VALUES(?,?,?)",
                     (_plan_key(cache_key), json.dumps(result), time.time()))
        conn.execute(
            f"DELETE FROM probe_cache WHERE {_PLAN_ROW_FILTER} AND cache_key NOT IN "  # noqa: S608 - constant filter
            f"(SELECT cache_key FROM probe_cache WHERE {_PLAN_ROW_FILTER} ORDER BY created_at DESC LIMIT ?)",
            (PROBE_STORE_ENTRIES,),
        )


def _load_plan(db: Any, cache_key: tuple[Any, ...]) -> dict[str, Any] | None:
    with contextlib.suppress(Exception):  # a cache: never fail playback over it
        return _fetch_plan(db, cache_key)
    return None


def _store_plan(db: Any, cache_key: tuple[Any, ...], result: dict[str, Any]) -> None:
    with contextlib.suppress(Exception):  # a cache: never fail playback over it
        _put_plan(db, cache_key, result)


# Day 7 (docs/SECURITY.md "Day 7: server", item 4): refuse_copy marks both ``hevc`` variants of a file version, but only
# the ones stored then. A variant planned afresh later (its row pruned past PROBE_STORE_ENTRIES) was stored unmarked,
# and one whose mark couldn't be written (one write failed, the other not: the day-6 limit) was read back unmarked
# after a restart, so the account's Apple client asking for it got the copy again. A plan is now read and stored with
# the other variant's marks in force (``_with_sibling_marks``).

def _sibling_key(cache_key: tuple[Any, ...]) -> tuple[Any, ...]:
    """The same file version's other ``hevc`` variant."""
    return (*cache_key[:-1], not cache_key[-1])


def _with_sibling_marks(plan: dict[str, Any], sibling: dict[str, Any] | None) -> dict[str, Any]:
    """``plan`` with the :func:`refuse_copy` marks in force on ``sibling`` too: the accounts' (each its newest time)
    and the household's. Expired marks are not carried. ``plan`` itself when there is nothing to add (it is shared:
    never changed in place)."""
    if not sibling or (APPLE_REFUSED not in sibling and APPLE_REFUSED_BY not in sibling):
        return plan
    now = time.time()
    by = refused_by(plan, now)
    for who, at in refused_by(sibling, now).items():
        by[who] = max(by.get(who, 0.0), at)
    household = [float(p[APPLE_REFUSED]) for p in (plan, sibling) if refused_live(p, now)]
    marks = ({APPLE_REFUSED_BY: dict(sorted(by.items(), key=lambda item: item[1])[-APPLE_REFUSED_BY_MAX:])} if by
             else {}) | ({APPLE_REFUSED: max(household)} if household else {})
    if all(plan.get(k) == v for k, v in marks.items()):
        return plan
    return plan | marks


def _load_plan_marked(db: Any, cache_key: tuple[Any, ...]) -> dict[str, Any] | None:
    """:func:`_load_plan`, with the other variant's marks (one more indexed read, on a cold load only)."""
    found = _load_plan(db, cache_key)
    if found is None:
        return None
    return _with_sibling_marks(found, _load_plan(db, _sibling_key(cache_key)))


_REAL_LOAD_PLAN_MARKED = _load_plan_marked


def _load_plans_marked(db: Any, cache_key: tuple[Any, ...]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Load ``cache_key`` and its ``hevc`` sibling together with cross-variant marks in the same two indexed reads."""
    if _load_plan_marked is not _REAL_LOAD_PLAN_MARKED:
        return _load_plan_marked(db, cache_key), None
    found = _load_plan(db, cache_key)
    if found is None:
        return None, None
    sibling = _load_plan(db, _sibling_key(cache_key))
    marked = _with_sibling_marks(found, sibling)
    marked_sibling = _with_sibling_marks(sibling, found) if sibling is not None else None
    return marked, marked_sibling


def _marked_plan(db: Any, cache_key: tuple[Any, ...], result: dict[str, Any]) -> dict[str, Any]:
    """A plan just made, with the other variant's stored marks, read only (nothing stored, no lock): what
    :func:`_store_new_plan` answers when it can't store now."""
    with contextlib.suppress(Exception):
        result = _with_sibling_marks(result, _fetch_plan(db, _sibling_key(cache_key)))
    return result


def _marked_plans(db: Any, cache_key: tuple[Any, ...], result: dict[str, Any], sibling_key: tuple[Any, ...],
                  sibling_result: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """:func:`_marked_plan` for :func:`_store_new_plans`: both variants, read only."""
    with contextlib.suppress(Exception):
        existing = _fetch_plan(db, sibling_key)
        result = _with_sibling_marks(result, existing)
        sibling_result = existing if existing is not None else _with_sibling_marks(sibling_result, result)
    return result, sibling_result


def _store_new_plan(db: Any, cache_key: tuple[Any, ...], result: dict[str, Any]) -> dict[str, Any]:
    """Store a plan just made, with the other variant's stored marks, under the plans lock (so a clear can't come
    between the read and the write); returns the plan as stored. A cache: a failure stores nothing, and a held lock
    (a report's write in a disk stall, or another store) is not waited for by a Play: the plan is then read with the
    stored marks but not stored (it is kept in memory; the next cold start after a restart plans it again). Day 7
    review: the wait was up to 5 s (PLAN_STORE_LOCK_SECONDS) of a Play's start; the lock is process-wide, so one
    report stuck in a stall held up every film's first Play for those 5 s."""
    if not _plans_lock.acquire(blocking=False):
        return _marked_plan(db, cache_key, result)
    try:
        with contextlib.suppress(Exception):
            result = _with_sibling_marks(result, _fetch_plan(db, _sibling_key(cache_key)))
        _store_plan(db, cache_key, result)
    finally:
        _plans_lock.release()
    return result


def _store_new_plans(db: Any, cache_key: tuple[Any, ...], result: dict[str, Any],
                     sibling_key: tuple[Any, ...],
                     sibling_result: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Store both ``hevc`` plan variants from a single ``ffprobe`` pass while preserving any existing sibling marks."""
    if not _plans_lock.acquire(blocking=False):
        return _marked_plans(db, cache_key, result, sibling_key, sibling_result)
    try:
        existing = None
        with contextlib.suppress(Exception):
            existing = _fetch_plan(db, sibling_key)
        result = _with_sibling_marks(result, existing)
        _store_plan(db, cache_key, result)
        if existing is None:
            sibling_result = _with_sibling_marks(sibling_result, result)
            _store_plan(db, sibling_key, sibling_result)
        else:
            sibling_result = _with_sibling_marks(existing, result)
    finally:
        _plans_lock.release()
    return result, sibling_result


# #124 (docs/PLAYBACK-LATENCY.md "Plan store off the Play path"): a first Play on 2026-12-25 waited 5.9 s for its plan's
# row (one 5.85 s write, DELETE FROM probe_cache, in a disk stall) after ffprobe had answered. A plan's store now runs
# on its own thread (one writer: the stores take _plans_lock anyway) and Play waits for it PLAN_STORE_WAIT_S at most;
# past that it answers with the same marks read without writing, and the store finishes on its own, still under the
# lock (so a clear can't come between its read and its write).
PLAN_STORE_WAIT_S = 0.25
_plan_store_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="plan-store")


async def _store_briefly(store: Callable[..., Any], marked: Callable[..., Any] | None, *args: Any) -> Any:
    """Run ``store(*args)`` on the plan-store thread and give its answer if it comes within PLAN_STORE_WAIT_S; else
    leave it running and answer ``marked(*args)`` (a read, no lock), or None without ``marked``."""
    future = asyncio.get_running_loop().run_in_executor(_plan_store_pool, store, *args)
    try:
        return await asyncio.wait_for(asyncio.shield(future), PLAN_STORE_WAIT_S)
    except asyncio.TimeoutError:
        log.info("plan store slow: answering before it", extra={"store": store.__name__,
                                                                "wait_ms": round(PLAN_STORE_WAIT_S * 1000)})
        future.add_done_callback(_store_finished)
    return None if marked is None else await asyncio.to_thread(marked, *args)


def _store_finished(future: asyncio.Future[Any]) -> None:
    if not future.cancelled() and (exc := future.exception()) is not None:
        log.warning("A plan store that Play didn't wait for failed: %s", exc)


# #124: playback-info's "slow start step" splits the probe into probe_read (the stored plan), probe_ffprobe,
# probe_store (the wait for the store above) and probe (the rest). routers/media.py sets this to its ``_step``.
step_hook: Callable[[str], None] | None = None


def _probe_step(name: str) -> None:
    if step_hook is not None:
        step_hook(name)


# Day-6 review: refuse_copy read both stored plans, merged and wrote them back with no lock, so two accounts reporting
# at once lost one's mark (and the household mark), and a report racing the administrator's clear wrote the cleared
# marks back. Every read-modify-write of a stored plan holds this lock (one process: app/serve.py runs one server). It
# is held across SQLite statements only, always in worker threads (never on the event loop); a waiter gives up after
# PLANS_LOCK_SECONDS (the root SSD stalled writes for up to 29 s).
_plans_lock = threading.Lock()
PLANS_LOCK_SECONDS = 60.0


class PlanStoreError(Exception):
    """:func:`_rewrite_plans` couldn't read (``stage`` "read") or write ("write") the stored plans. Its message is the
    cause's type and message (SQLite's say no path)."""

    def __init__(self, stage: str, cause: BaseException) -> None:
        super().__init__(f"{type(cause).__name__}: {cause}")
        self.stage = stage


def _rewrite_plans(db: Any, keys: Collection[tuple[Any, ...]],
                   change: Callable[[dict[tuple[Any, ...], dict[str, Any]]], dict[tuple[Any, ...], dict[str, Any]]],
                   ) -> None:
    """Locked read-modify-write of stored plans: ``change`` gets the plans of ``keys`` that are stored (key -> plan) and
    returns the ones to write (key -> new plan). Blocking: worker threads only. Raises PlanStoreError (nothing was
    changed when the read failed; when a write fails, the plans before it in ``change``'s order were written)."""
    if not _plans_lock.acquire(timeout=PLANS_LOCK_SECONDS):
        raise PlanStoreError("read", TimeoutError(f"stored plans busy for {PLANS_LOCK_SECONDS:.0f} s"))
    try:
        try:
            rows = {key: row for key in keys if (row := _fetch_plan(db, key)) is not None}
        except Exception as exc:
            raise PlanStoreError("read", exc) from exc
        for key, plan in change(rows).items():
            try:
                _put_plan(db, key, plan)
            except Exception as exc:
                raise PlanStoreError("write", exc) from exc
    finally:
        _plans_lock.release()


def keyframe_expr(keyframes: int, init_seconds: int | None = None) -> str:
    """FFmpeg ``-force_key_frames`` expression: uniform ``keyframes`` grid, or a shorter opening segment of
    ``init_seconds`` followed by ``keyframes`` intervals (``0, init, init+k, init+2k, ...``)."""
    if init_seconds is not None and 0 < init_seconds < keyframes:
        return f"expr:if(eq(n_forced,0),1,gte(t,{init_seconds}+(n_forced-1)*{keyframes}))"
    return f"expr:gte(t,n_forced*{keyframes})"


def _video_args(info: dict[str, Any], encoder: str, keyframes: int, mobile: bool,
                init_seconds: int | None = None) -> list[str]:
    """Codec options for re-encoded video. ``keyframes``: forced keyframe interval in seconds (segment cuts);
    ``mobile``: the full-timeline VOD profile (faster encode, 8 Mbit/s ceiling). A ``LOW`` plan (day 8) fits 854x480
    at 1 Mbit/s on every encoder, with these same keyframes; #256's ``720`` and ``1080`` steps their own box and
    ceiling (``STEPS``), and on an Intel GPU ``h264_vaapi`` (``vaapi_decodes``)."""
    video = info.get("video") or {}
    step = STEPS.get(quality(info))
    low = quality(info) == "low"
    width, height = step_box(info)
    fit = (video.get("width") or 0) > width or (video.get("height") or 1080) > height
    box = f"w={width}:h={height}:force_original_aspect_ratio=decrease:force_divisible_by=2"
    # 4:2:0 needs even dimensions even when the source already fits. Use the filter input dimensions so
    # auto-rotation still works. Scale adjusts the sample aspect ratio and preserves every edge pixel.
    if not fit and ((video.get("width") or 0) % 2 or (video.get("height") or 0) % 2):
        box = "w=ceil(iw/2)*2:h=ceil(ih/2)*2"
        fit = True
    # Keyframes every few seconds keep fragments small so playback starts quickly, at the same times
    # whichever encoder runs.
    keys = ["-force_key_frames", keyframe_expr(keyframes, init_seconds)]
    # Day 16 (U16-2): the rung's ceiling, or less when the source needs less (``video_cap``). Day-16 review: a VBV of
    # VBV_SECONDS, so a busy scene may spend what the calm ones saved; ``low`` keeps its two seconds.
    rate = video_cap(info, mobile)
    vbv = step.vbv if step else VBV_SECONDS
    cap = [] if rate is None else ["-maxrate", _bps_arg(rate), "-bufsize", _bps_arg(vbv * rate)]
    # Day 39 (docs/PICTURE.md): an HDR source is tone mapped to SDR BT.709 on the CPU, and tagged so.
    tone, scale = hdr(info) is not None, f"scale={box}," if fit else ""
    if encoder == gpu.CPU:
        # ``low``: veryfast at 480p costs less than the 1080p profiles, and ultrafast's blocks show at 1 Mbit/s. #256's
        # steps the same (veryfast, CRF 23 under their ceiling), with every core: their cost is ``cpu_low_need``'s.
        args = [
            "-c:v", "libx264", "-preset", "ultrafast" if mobile and not step else "veryfast", "-tune", "zerolatency",
            "-crf", "23" if mobile or step else "21", "-profile:v", "high", "-level:v", "4.1", "-pix_fmt", "yuv420p",
            *keys,
        ]
        if tone:
            return [*args, *(["-threads", "2"] if mobile or low else []), *cap, *_tone_map(scale)]
        if fit:
            args += ["-vf", f"scale={box}"]
        return [*args, *(["-threads", "2"] if mobile or low else []), *cap]
    if encoder == gpu.VAAPI:
        return _vaapi_video_args(info, rate, keys, box if fit else "", tone)
    # NVENC marks only IDR frames as keyframes, so forced keyframes must be IDR for the muxers to cut there.
    args = [*gpu.nvenc_options(NVENC_QUALITY), *cap, *keys, "-forced-idr", "1"]
    if encoder == gpu.CUDA:  # frames stay on the GPU: resize and 10-to-8-bit conversion in scale_cuda
        # passthrough=0: with nothing to scale, scale_cuda handed NVENC the decoder's own surfaces, and a 1-reference
        # H.264 then ran out of them after ~20 frames ("No decoder surfaces left": sound, frozen picture; day 9 U9-1,
        # docs/GPU-ENCODING.md "Day 9: CUDA decode threads (U9-1)").
        if tone:  # the GPU still decodes and scales, keeping 10 bits (p010); the tone map downloads its frames
            return [*args, *_tone_map(f"scale_cuda={box + ':' if fit else ''}format=p010:passthrough=0,"
                                      "hwdownload,format=p010le,")]
        return [*args, "-vf", f"scale_cuda={box + ':' if fit else ''}format=nv12:passthrough=0"]
    if tone:
        return [*args, *_tone_map(scale)]
    return [*args, "-pix_fmt", "yuv420p", *(["-vf", f"scale={box}"] if fit else [])]


def vaapi_decodes(info: dict[str, Any]) -> bool:
    """#256: does the Intel GPU decode this picture too (``gpu.can_decode``: its codec and pixel format), or does the
    CPU decode it and upload the frames? One answer for the input (``_conversion_args``) and the filters."""
    return gpu.can_decode(gpu.current(), info.get("video"))


def _vaapi_video_args(info: dict[str, Any], rate: int | None, keys: list[str], box: str, tone: bool) -> list[str]:
    """#256: ``h264_vaapi`` on the Intel GPU (docs/GPU-ENCODING.md "Quality steps for away from home"): the cap as
    QVBR/VBR (``gpu.vaapi_options``), the keyframes forced as IDR with no others (``-g 9999``). Decoded on the GPU the
    frames are resized there (``scale_vaapi``); an HDR picture is downloaded in 10 bits for the CPU's tone map and
    uploaded again. Decoded on the CPU they are resized, tone mapped and uploaded (``hwupload``)."""
    args = [*gpu.vaapi_options(NVENC_QUALITY, rate), *keys, "-g", "9999", "-sc_threshold", "0"]
    if vaapi_decodes(info):
        size = f"{box}:" if box else ""
        if tone:
            down = f"scale_vaapi={size}format=p010,hwdownload,format=p010le,"
            return [*args, *_tone_map(down, ",format=nv12,hwupload")]
        return [*args, "-vf", f"scale_vaapi={size}format=nv12"]
    scale = f"scale={box}," if box else ""
    if tone:
        return [*args, *_tone_map(scale, ",format=nv12,hwupload")]
    return [*args, "-vf", f"{scale}format=nv12,hwupload"]


def _tone_map(before: str, after: str = "") -> list[str]:
    """Day 39: the filter and output tags of an HDR source's conversion, after ``before`` (its resize, or the CUDA
    path's download): SDR BT.709 pixels tagged BT.709 (``TONEMAP``)."""
    return ["-filter_threads", TONEMAP_THREADS, "-vf", before + TONEMAP + after, *SDR_TAGS]


# Day 4 (user team U4-1/U4-2, docs/IOS-PLAYBACK.md "Day 4: damaged stretches"): a conversion that re-encodes the
# picture (a format the browser can't play, or the player's forced re-encode past damage) tolerates a damaged stretch.
# Copied audio across one lost its packets with the bytes, which left segments whose audio track had no samples (hls.js
# stalled and re-requested them hundreds of times), and an audio encoder fed nothing for 12 s wrote one 12 s sample.
# So such a conversion always encodes the audio, through aresample's async mode: gaps are filled with silence and
# overlaps trimmed, so every segment carries both tracks, and the audio starts at 0 with the picture (first_pts=0).
# Decoders carry on over broken packets. A copied picture (remux) and the full-timeline VOD profile are unchanged.
TOLERANT_INPUT = ("-err_detect", "ignore_err", "-fflags", "+discardcorrupt")
TOLERANT_AUDIO = "aresample=async=1:first_pts=0"
# Past a gap, the picture's repeated frames and the audio's silence arrive a moment apart, and the muxer (by default)
# writes up to 10 s of one stream without the other: the segments over the gap came out with video only. It may hold
# up to a minute of the earlier stream instead (a longer gap still gives picture-only segments past its first minute).
TOLERANT_INTERLEAVE = "60000000"  # microseconds
AAC_OUTPUT = ("-c:a", "aac", "-profile:a", "aac_low", "-b:a", "192k", "-ac", "2", "-ar", "48000")
# What a tolerant conversion does with the audio, tried in order when one exits with an error before writing anything
# (U4-2: ffmpeg 5.1 stopped on random bytes decoded as AAC with 37 or 42 channels and no layout, "Rematrix is needed
# between 37 channels and stereo", and the forced re-encode answered 422):
# - ``decode``: the audio as above;
# - ``coerce``: also never rebuild the audio filters when a frame's parameters change, so a frame with an unknown
#   layout is read as the track's own layout (a real layout change, 2.0 to 5.1, stops this one: ``decode`` took it);
# - ``other``: the file's next audio track instead, as ``decode`` (day-4 review: a file with a second soundtrack plays
#   that, not silence); only for a file with more than one;
# - ``silent``: the source's audio is not read at all; a silent stereo track keeps the picture playing. Said to the
#   player (``audio_note``: the /hls answer and the playlist's X-Clearstream-Audio), which says so on screen.
AUDIO_STAGES = ("decode", "coerce", "other", "silent")
# The stages the player is told about (``audio_note``), by the header value it reads.
AUDIO_NOTES = {"other": "other", "silent": "silent"}


def tolerant(info: dict[str, Any], mobile: bool = False) -> bool:
    """Does this conversion re-encode the picture with the damage tolerance above (``_conversion_args``)? Day 5: the
    full-timeline VOD profile (``mobile``) too, once its spliced audio timeline was checked across runs
    (docs/IOS-PLAYBACK.md "Day 5"); a copied picture never."""
    return not info["copy_video"]


def audio_stages(info: dict[str, Any]) -> tuple[str, ...]:
    """The ``AUDIO_STAGES`` a conversion of this file may try (another track needs one; a silent track needs a picture
    to end with)."""
    if not tolerant(info):
        return AUDIO_STAGES[:1]
    return tuple(stage for stage in AUDIO_STAGES if (stage != "other" or len(info.get("audio") or []) > 1)
                 and (stage != "silent" or info.get("video")))


def audio_note(process: Any) -> str | None:
    """"other" or "silent" when this conversion (a ``Conversion``) plays another track or a silent one, else None."""
    return AUDIO_NOTES.get(str(getattr(process, "stage", "")))


# Day 5 (user team U5-2, docs/IOS-PLAYBACK.md "Day 5: unreadable sound"): a soundtrack whose packets the decoder
# rejects almost all of. ``decode`` doesn't stop on it (``-max_error_rate 1``) and ``aresample`` fills the gaps, so
# the film played silent and said nothing (6144 real samples in 60 s; the player's own check saw a few KB of audio).
# Before a tolerant conversion's first playlist is served (``check_sound``), the decode errors its ffmpeg logged for
# the track (``Conversion._drain``; a healthy film logs none, so nothing more runs) are set against the packets the
# seconds written so far hold. Mostly rejected, and also at another spot of the film (``SoundCheck.elsewhere``: four
# seconds of that track alone, decoded halfway round the film; a damaged stretch, where the player's repair starts
# its forced re-encodes, reads fine there), the track is unreadable: the conversion starts again on ``other`` (the
# file's next soundtrack), or ``silent``, and the playlist's X-Clearstream-Audio says so.
SOUND_UNREADABLE_SHARE = 0.8  # of the packets the decoder rejected
# r3 review m1: rejected packets of the track that hold a library file's fast_start segment 0 for the sound check
# (``Conversion.sound_may_restart``). A TS rip cut mid-frame rejects one or two leading packets and plays fine; a
# mostly-rejected track logs ~20 a second. Not a share of the second: segment 0 may be released at 0.9 s, and ffmpeg
# prints a run of identical lines' "Last message repeated N times" only once a different line comes, so the count
# at the release reads low. A false hold costs at most HLS_STARTUP_SECONDS - 1 s.
SOUND_HOLD_ERRORS = 3
SOUND_PROBE_SECONDS = 4.0
SOUND_EARLY_SECONDS = 6.0  # rejected packets for this much sound with no output yet: checked then (``_early``)
SOUND_PROBE_TIMEOUT = 5.0  # seconds; a probe that takes longer (a busy disk) decides nothing
# Packets a second of each codec at the lowest common sample rate (44.1 kHz; 48 kHz has more, so the share holds):
# its samples per frame. A codec not named is taken at 20 (so FLAC's ~10 never counts as mostly rejected).
# Opus (day-5 review): its frames are 2.5 to 60 ms. At 50 a second (20 ms, the usual size) a 10 ms track whose decoder
# rejected 40 % of its packets read as 80 %: a readable soundtrack swapped for another or for silence. Taken at the
# highest plausible rate, 100 a second, the share is never over-read; a 20 ms track rejected entirely (50 errors a
# second, under the 80 needed) is then not caught, and plays as it did before day 5.
AUDIO_PACKETS_PER_SECOND = {"aac": 43.0, "ac3": 28.7, "eac3": 28.7, "dts": 86.1, "mp3": 38.3, "mp2": 38.3,
                            "opus": 100.0, "vorbis": 21.5, "truehd": 1102.5}
_DECODE_ERROR = re.compile(rb"Error while decoding stream #0:(\d+)")
_REPEATED = re.compile(rb"Last message repeated (\d+) times")


def sound_unreadable(errors: int, seconds: float, codec: str | None) -> bool:
    """Did the decoder reject most of the packets ``seconds`` of this codec hold?"""
    return seconds >= HLS_STARTUP_SECONDS and errors >= SOUND_UNREADABLE_SHARE * seconds * (
        AUDIO_PACKETS_PER_SECOND.get(codec or "", 20.0))


@dataclass
class SoundCheck:
    """What ``check_sound`` needs to know about one event conversion."""

    path: str  # the file, or a downloading file's gate URL
    info: dict[str, Any]
    audio_index: int
    start: float
    directory: Path
    partial: bool = False  # a downloading file: another spot may not be on disk yet

    def track(self, stage: str) -> int:
        """The audio track (0-based among the file's audio) this stage plays."""
        tracks = len(self.info.get("audio") or [])
        return (self.audio_index + 1) % tracks if stage == "other" and tracks > 1 else self.audio_index

    def stream(self, stage: str) -> int:
        audio = self.info["audio"][self.track(stage)]
        if audio.get("stream") is not None:
            return int(audio["stream"])
        return self.track(stage) + (1 if self.info.get("video") else 0)  # an older stored plan: video first

    def codec(self, stage: str) -> str | None:
        return self.info["audio"][self.track(stage)].get("codec")

    async def elsewhere(self, stage: str) -> bool:
        """Is this stage's track mostly rejected at another spot too (``SOUND_PROBE_SECONDS`` of it alone)? False when
        that can't be told (no length, a downloading file, a probe that failed or took too long)."""
        duration = _float(self.info.get("duration")) or 0.0
        if self.partial or duration < 2 * SOUND_PROBE_SECONDS:
            return False
        spot = self.start + duration / 2
        if spot > duration - SOUND_PROBE_SECONDS:
            spot = max(0.0, self.start - duration / 2)
        exe = shutil.which("ffmpeg") or "ffmpeg"
        args = [exe, "-hide_banner", "-nostdin", "-loglevel", "error", *TOLERANT_INPUT, "-ss", f"{spot:.3f}",
                *input_protocols(self.path), "-i", self.path, "-map", f"0:a:{self.track(stage)}",
                "-t", f"{SOUND_PROBE_SECONDS:g}", "-f", "null", "-"]
        try:
            proc = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.DEVNULL,
                                                        stdout=asyncio.subprocess.DEVNULL,
                                                        stderr=asyncio.subprocess.PIPE)
        except OSError:
            return False
        try:
            err = await asyncio.wait_for(_stderr_tail(proc.stderr, keep=1 << 20), SOUND_PROBE_TIMEOUT)  # type: ignore[arg-type]
            await asyncio.wait_for(proc.wait(), 1)
        except asyncio.TimeoutError:
            return False
        finally:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
        errors = _count_errors(err).get(self.stream(stage), 0)
        return sound_unreadable(errors, SOUND_PROBE_SECONDS, self.codec(stage))

    def can_switch(self) -> bool:
        """Can ``elsewhere`` ever say yes (a whole file long enough to probe)? A downloading file's run (Get & play) is
        never started again on its sound."""
        return not self.partial and (_float(self.info.get("duration")) or 0.0) >= 2 * SOUND_PROBE_SECONDS

    def clear(self) -> None:
        """Remove a stopped run's output (blocking), so the next run's playlist starts from nothing."""
        for f in self.directory.iterdir():
            if f.is_file():
                f.unlink(missing_ok=True)


def _tally(errors: dict[int, int], lines: list[bytes], last: int | None = None) -> int | None:
    """Count "Error while decoding stream #0:N" lines into ``errors`` by N, with ffmpeg's "Last message repeated"
    counts. ``last``: the stream of the line before these (returned for the next lines)."""
    for line in lines:
        if (found := _DECODE_ERROR.search(line)) is not None:
            last = int(found.group(1))
            errors[last] = errors.get(last, 0) + 1
        elif last is not None and (again := _REPEATED.search(line)) is not None:
            errors[last] += int(again.group(1))
        else:
            last = None
    return last


def _count_errors(stderr: bytes) -> dict[int, int]:
    errors: dict[int, int] = {}
    _tally(errors, stderr.split(b"\n"))
    return errors


async def check_sound(session: HlsSession) -> bool:
    """Before a tolerant conversion's first playlist: is its soundtrack unreadable (``Conversion.check``)? Then it
    started again on another soundtrack or silence, and the playlist waits for the new run's output (True).

    Day-13 review: a restart forgets ``startup_since``, so the new run's first playlist is held as a new start's is
    (with the old run's time it skipped the hold and listed one fragment)."""
    proc = session.process
    if not isinstance(proc, Conversion) or proc.sound is None:
        return False
    if proc.sound_checked:  # checked, or being checked (``_early``): its answer
        restarted = await proc.check(None)
    else:
        try:
            seconds = sum(float(m) for m in _EXTINF_RE.findall(
                await asyncio.to_thread((session.directory / "index.m3u8").read_bytes)))
        except (OSError, ValueError):
            return False
        restarted = await proc.check(seconds)
    if restarted:
        session.startup_since = None
        session.requested = -1  # sound.clear() removed the old run's output; wait for the new run's first playlist
    return restarted


EVERY_AUDIO_SHARE = 0.10  # day 25: the most the other soundtracks may add to a film's bytes (slow links, principle 2)
EVERY_AUDIO_BPS = 192_000  # each soundtrack's rate as estimated for that share (AAC_OUTPUT's; a copied one is near it)


def every_audio(info: dict[str, Any], asked: bool) -> bool:
    """Day 25 (docs/STREAMING.md "Day 25: every soundtrack in one session"): does a conversion asked for every
    soundtrack (``all_audio``) carry them all? Only a copied picture with more than one, whose other tracks add at most
    EVERY_AUDIO_SHARE to its bytes (an unknown rate: no). A tolerant conversion's audio stages (``other``, ``silent``)
    change which track plays, so it keeps the one asked for."""
    tracks = len(info.get("audio") or [])
    if not asked or tolerant(info) or tracks < 2:
        return False
    # every track is decoded in the one audio stage: one ffprobe can't name, or an odd layout, would fail the start
    if not all(a.get("codec") and 1 <= (a.get("channels") or 0) <= 8 for a in info["audio"]):
        return False
    video = _float((info.get("video") or {}).get("bit_rate"))
    return video is not None and (tracks - 1) * EVERY_AUDIO_BPS <= EVERY_AUDIO_SHARE * (video + EVERY_AUDIO_BPS)


def _audio_copies(audio: dict[str, Any] | None, info: dict[str, Any]) -> bool:
    """Is this soundtrack copied as it is (AAC-LC or MP3, at most stereo) rather than converted to AAC?"""
    codec = audio.get("codec") if audio else None
    return bool(audio and info.get("copy_audio", True) and codec in COPY_AUDIO
                and (audio.get("channels") or 2) <= 2 and (codec != "aac" or audio.get("profile") in {None, "LC"}))


def _adts(path: Path | str) -> bool:
    """Day 38: an MPEG-TS source (a library path or the gate's URL, which keeps the suffix) carries AAC as ADTS. A
    copy into MP4 (HLS fMP4 or the progressive copy) needs ``aac_adtstoasc``: without it the init had no
    AudioSpecificConfig (hls.js: codec ``mp4a.40``, Chrome refused the SourceBuffer) and FFmpeg 5.1 stopped at the
    first audio packet, so every TS remux fell back to a full re-encode (docs/STREAMING.md "Day 38")."""
    name = str(path).lower()
    return any(name.endswith(suffix) for suffix in MPEG_TS_SUFFIXES)


def _every_audio_args(info: dict[str, Any], *, hls: bool, adts: bool = False) -> list[str]:
    """Day 25: each soundtrack's codec by its own output index, in the file's order (the player picks by that order;
    the HLS muxer passes no default mark on to its fMP4). HLS fMP4 carries AAC, not MP3 (``hls_args``)."""
    args: list[str] = []
    for i, audio in enumerate(info["audio"]):
        if _audio_copies(audio, info) and not (hls and audio["codec"] == "mp3"):
            args += [f"-c:a:{i}", "copy"]
            if adts and audio["codec"] == "aac":
                args += [f"-bsf:a:{i}", "aac_adtstoasc"]
        else:
            args += [f"-c:a:{i}", "aac", f"-profile:a:{i}", "aac_low", f"-b:a:{i}", "192k", f"-ac:a:{i}", "2",
                     f"-ar:a:{i}", "48000"]
    return args


def can_fast_probe(path: Path | str, info: dict[str, Any], audio_index: int, *,
                   audio_stage: str = AUDIO_STAGES[0], all_audio: bool = False) -> bool:
    """True when ``info`` explicitly opts into ``FAST_PROBE`` (from ``start_hls()``, which wires ``on_full_probe``
    retry) and carries complete probed stream/codec metadata for a headered container."""
    if not info.get(FAST_PROBE) or info.get(FULL_PROBE) or audio_stage != AUDIO_STAGES[0] or all_audio:
        return False
    if not str(path).lower().endswith(FAST_PROBE_SUFFIXES):
        return False
    video = info.get("video")
    if not isinstance(video, dict) or not video.get("codec") or not video.get("width") or not video.get("height"):
        return False
    audios = info.get("audio")
    if not isinstance(audios, list):
        return False
    if audios:
        if not (0 <= audio_index < len(audios)):
            return False
        track = audios[audio_index]
        if not isinstance(track, dict) or not track.get("codec"):
            return False
    return True


def _conversion_args(path: Path | str, info: dict[str, Any], start: float, audio_index: int, *,
                     encoder: str = gpu.CPU, keyframes: int = 2, mobile: bool = False,
                     audio_stage: str = AUDIO_STAGES[0], all_audio: bool = False, hls: bool = False,
                     init_seconds: int | None = None) -> list[str]:
    """Input, stream selection and codec arguments shared by the progressive and HLS outputs. ``all_audio`` (day 25):
    every soundtrack, when ``every_audio`` allows it."""
    exe = shutil.which("ffmpeg") or "ffmpeg"
    args = [exe, "-hide_banner", "-nostdin", "-loglevel", "error"]
    robust = tolerant(info, mobile)
    every = every_audio(info, all_audio)
    silent = robust and audio_stage == "silent" and bool(info.get("video"))
    if robust and audio_stage == "other" and len(info.get("audio") or []) > 1:
        audio_index = (audio_index + 1) % len(info["audio"])  # the next soundtrack (day-4 review)
    if robust:
        # A film with many broken frames is still a finished conversion (ffmpeg exits 69 past 2/3 by default).
        args += ["-max_error_rate", "1", *TOLERANT_INPUT]
        if audio_stage == "coerce":
            args += ["-reinit_filter:a", "0"]
    if encoder == gpu.CUDA and not info["copy_video"]:
        args += gpu.cuda_input()
    if encoder == gpu.VAAPI and not info["copy_video"]:
        args += gpu.vaapi_input(decode=vaapi_decodes(info))
    if can_fast_probe(path, info, audio_index, audio_stage=audio_stage, all_audio=every):
        args += ["-probesize", FAST_PROBESIZE, "-analyzeduration", FAST_ANALYZEDURATION]
    if start > 0:
        args += ["-ss", f"{start:.3f}"]  # input seeking: fast, lands on the nearest keyframe
        if info["copy_video"]:
            # Keep encoded audio preroll alongside copied video. Accurate seeking trims
            # only the audio, leaving seconds of silent video after each resume/seek.
            args += ["-noaccurate_seek"]
    args += [*input_protocols(path), "-i", str(path)]
    if silent:
        args += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000", "-map", "0:v:0", "-map",
                 "1:a", "-shortest"]
    else:
        args += ["-map", "0:v:0?", "-map", "0:a?" if every else f"0:a:{audio_index}?"]
    args += ["-sn", "-dn", "-map_chapters", "-1"]
    if info["copy_video"]:
        args += ["-c:v", "copy"]
        if (info.get("video") or {}).get("codec") == "hevc":
            args += ["-tag:v", "hvc1"]  # Apple plays only hvc1
            if str(path).lower().endswith(MP4_SUFFIXES):
                # An MP4 source's hvcC is copied byte for byte, and FFmpeg tags HEVC in MP4 hev1 by default (both
                # HEVC MP4s in the library, YTS and RARBG x265): parameter sets marked incomplete and none in the
                # samples, which never played on an iPhone (P0 2026-11-21, docs/IOS-PLAYBACK.md "Resume that never
                # started"). hevc_mp4toannexb makes FFmpeg build the hvcC itself (complete) and repeat VPS/SPS/PPS
                # before each keyframe: the layout of copied MKV HEVC, which iPhones play. MKV sources already carry
                # them in band and stay as they were (complete_hvcc still checks their flag).
                args += ["-bsf:v", "hevc_mp4toannexb"]
    else:
        args += _video_args(info, encoder, keyframes, mobile, init_seconds=init_seconds)
    audio = info["audio"][audio_index] if audio_index < len(info["audio"]) else None
    if robust:
        sound = step_audio(info) if quality(info) in STEPS else AAC_OUTPUT
        # Day 11 follow-up (U11-8): a mono soundtrack on both sides at its own level, as the copy plays it.
        mono = audio is not None and audio.get("channels") == 1
        chain = f"{TOLERANT_AUDIO},{MONO_TO_STEREO}" if mono else TOLERANT_AUDIO
        args += [*sound, *([] if silent else ["-af", chain]),
                 "-max_interleave_delta", TOLERANT_INTERLEAVE]
    elif every:
        args += _every_audio_args(info, hls=hls, adts=_adts(path))
    elif _audio_copies(audio, info):
        args += ["-c:a", "copy"]
        if audio is not None and audio.get("codec") == "aac" and _adts(path):
            args += ["-bsf:a", "aac_adtstoasc"]
    else:
        args += [*AAC_OUTPUT]
    return [*args, "-avoid_negative_ts", "make_zero"]


def ffmpeg_args(path: Path | str, info: dict[str, Any], start: float, audio_index: int, *,
                encoder: str = gpu.CPU, audio_stage: str = AUDIO_STAGES[0]) -> list[str]:
    return [
        *_conversion_args(path, info, start, audio_index, encoder=encoder, audio_stage=audio_stage),
        "-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof",
        "-frag_duration", "2000000",
        "pipe:1",
    ]


# Day 13 (owner P0, docs/STREAMING.md "Day 13: smooth fragment joins"): options for the HLS muxer's own fMP4 muxer.
# Without ``skip_sidx`` FFmpeg's HLS fMP4 output (its mp4 muxer in ``dash`` mode, flushed by the HLS muxer) rewrites
# the first sample of every fragment to show at the previous fragment's end. An open-GOP keyframe (x265's default:
# leading pictures show before it) then shows 3 frames early, 1 ms before another frame. On copied HEVC every 2 s
# join overlapped and WebKit dropped a frame there: a 43 ms hole in the buffer that hls.js stalled on and skipped
# (the iPhone's copy). With it, every sample keeps its source time and joins are exact. HLS never reads sidx.
# ``hls_ts_options`` is the HLS muxer's name for these options in FFmpeg 4.4 and 5.1 (5.1 also calls it
# ``hls_segment_options``; both set the same dictionary, so the last one given wins).
HLS_SEGMENT_OPTIONS = "movflags=+skip_sidx"
# Day-13 review: every event-HLS start (and native VOD's run) now passes this dictionary, so a name the FFmpeg doesn't
# know fails every start. FFmpeg 4.4 (the dev host) knows only ``hls_ts_options``; 5.1 (production's image) both,
# ``hls_ts_options`` marked deprecated; later releases may drop it. ``segment_options_flag`` asks the FFmpeg once.
_segment_options_flag: str | None = None


def _muxer_help(muxer: str) -> str:
    """``ffmpeg -h muxer=NAME``'s text ("" when FFmpeg can't answer)."""
    try:
        return subprocess.run(  # noqa: S603 - fixed argv
            [shutil.which("ffmpeg") or "ffmpeg", "-hide_banner", "-h", f"muxer={muxer}"], capture_output=True,
            text=True, errors="replace", timeout=10, check=False).stdout
    except (subprocess.SubprocessError, OSError):
        return ""


def segment_options_flag() -> str:
    """Day-13 review (docs/STREAMING.md "Day 13: smooth fragment joins", "Review fixes"): the HLS muxer's option for its
    segment muxer's options, ``-hls_segment_options`` when this FFmpeg lists it, else ``-hls_ts_options``. Asked once
    (a ~50 ms blocking run on the first HLS start; an answerless FFmpeg gets the 4.4 name, which 5.1 also takes)."""
    global _segment_options_flag
    if _segment_options_flag is None:
        listed = re.search(r"^\s*-hls_segment_options\b", _muxer_help("hls"), re.M)
        _segment_options_flag = "-hls_segment_options" if listed else "-hls_ts_options"
    return _segment_options_flag


async def ensure_segment_options_flag() -> str:
    """Warm :func:`segment_options_flag` off the asyncio event loop before building HLS ffmpeg args."""
    if _segment_options_flag is None:
        return await asyncio.to_thread(segment_options_flag)
    return _segment_options_flag


def hls_args(path: Path | str, info: dict[str, Any], start: float, audio_index: int, directory: Path, *,
             encoder: str = gpu.CPU, keyframes: int = HLS_SEGMENT_SECONDS, mobile: bool = False,
             audio_stage: str = AUDIO_STAGES[0], all_audio: bool = False) -> list[str]:
    """Same conversion as ``ffmpeg_args`` written as an HLS event playlist of fMP4 segments."""
    # Riptide Neon v2 Slice 3: Event-HLS transcodes with explicit ``FAST_START`` opt-in (hls.js clients running
    # early startup playlist refresh) emit a short 1 s opening segment (``-hls_init_time 1`` + matching opening
    # keyframe at t=1 s) while classic RFC 8216 clients and Native VOD (``mobile=True``) keep their standard grid.
    init_seconds = (
        HLS_INIT_SECONDS
        if info.get(FAST_START) and not mobile and not info["copy_video"] and keyframes > HLS_INIT_SECONDS
        else None
    )
    args = _conversion_args(path, info, start, audio_index, encoder=encoder, keyframes=keyframes, mobile=mobile,
                            audio_stage=audio_stage, all_audio=all_audio, hls=True, init_seconds=init_seconds)
    audio = info["audio"][audio_index] if audio_index < len(info["audio"]) else None
    if (audio and audio.get("codec") == "mp3" and "-c:a" in args
            and "copy" in args[args.index("-c:a") + 1:args.index("-c:a") + 2]):
        # HLS fMP4 carries AAC, not MP3: hls.js and Chrome refused copied MP3 (old AVI rips).
        at = args.index("-c:a")
        args[at:at + 2] = [*AAC_OUTPUT]
    init_args = ["-hls_init_time", str(init_seconds)] if init_seconds is not None else []
    return [
        *args,
        segment_options_flag(), HLS_SEGMENT_OPTIONS,
        "-f", "hls", *init_args, "-hls_time", str(HLS_SEGMENT_SECONDS), "-hls_playlist_type", "event",
        "-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4",
        # Segments and the playlist are renamed into place only once complete, so a file that
        # exists is safe to serve.
        "-hls_flags", "independent_segments+temp_file",
        "-hls_segment_filename", str(directory / "seg%05d.m4s"),
        str(directory / "index.m3u8"),
    ]


# A run that failed because of the GPU says so (gpu.py's own patterns, and the CUDA filters'); anything else that
# stops a tolerant conversion before its first output is taken for the file's audio.
_GPU_FAULT = gpu.GPU_NAMED  # the same words gpu.failed counts (day 5)


def gpu_fault(encoder: str, stderr: str) -> bool:
    return encoder != gpu.CPU and bool(_GPU_FAULT.search(stderr))


# Day 10 (P3, docs/GPU-ENCODING.md "Day 10: a watchdog for a lost picture"): an NVDEC decoder out of surfaces prints
# one of these for every frame it can't decode, and a tolerant run (``-max_error_rate 1``) carries on with the sound
# alone. HLS cuts segments only at video keyframes, so the session sat on one growing segment of sound under a frozen
# picture (U9-1: 21 frames and 240 s of audio). SURFACE_FAULT_LINES of them within SURFACE_FAULT_SECONDS end the run:
# a clean CUDA run prints none, and the U9-1 runs printed thousands (28,149 in one 20 s run).
_SURFACE_ERROR = re.compile(rb"No decoder surfaces left|hardware accelerator failed to decode picture")
SURFACE_FAULT_LINES = 50
SURFACE_FAULT_SECONDS = 10.0


class Conversion(gpu.Encoder):
    """``gpu.Encoder`` with a tolerant conversion's audio fallbacks (``AUDIO_STAGES``, day 4). A run that exits with an
    error before writing anything tries the next stage on the same encoder before any other encoder: an audio failure
    is not the GPU's, and counted as one (``gpu.failed``) it would switch NVENC off after three damaged starts. A GPU
    failure moves to the next encoder and starts again from the first stage, as ``gpu.Encoder`` does.

    ``build(encoder, stage)`` returns the ffmpeg arguments. ``stage`` names the audio stage now running.

    Day-8 review: a chain without the CPU (``encoders``, a GPU_ONLY ``low`` plan) never falls back to it. A start with
    no GPU session free raises ``NoFreeGpu`` (checked in the same step as the claim, so nothing takes it in between); a
    run that fails before output with no GPU encoder left ends the conversion there and calls ``gpu_out``.

    Day 10 (P3): a ``cuda`` run whose decoder runs out of surfaces (``_SURFACE_ERROR``) is ended. With nothing written
    yet it starts again on the next encoder without ``cuda`` (``nvenc``: decoded on the CPU); with output, the
    conversion ends there, as an encoder that stops after output does (a GPU-only ``low``: ``gpu_ended``).

    Day 11: either way ``picture_out`` is called once (the film's skip-cuda mark, ``mark_cuda_lost``).

    2026-12-27 (Intel, docs/GPU-ENCODING.md "Mid-film fallback"): a GPU run that dies after its first output
    (``gpu.Encoder.died_mid_film``) ends the session as before, and ``gpu_lost_out(named)`` is called once: the
    film's mark (``mark_gpu_lost``), so the player's start where it stopped converts on the CPU (named: at once;
    otherwise after a second such death)."""

    def __init__(self, encoders: list[str], build: Callable[[str, str], list[str]], produced: Callable[[], bool],
                 label: str = "", stages: tuple[str, ...] = AUDIO_STAGES[:1], sound: SoundCheck | None = None,
                 gpu_out: Callable[[], None] | None = None, held: gpu.Hold | None = None,
                 picture_out: Callable[[], None] | None = None,
                 on_full_probe: Callable[[], bool] | None = None,
                 gpu_lost_out: Callable[[bool], None] | None = None) -> None:
        self.gpu_only = gpu.CPU not in encoders
        self._gpu_lost_out = gpu_lost_out  # 2026-12-27: a GPU run died mid-film (``mark_gpu_lost``)
        self._gpu_out = gpu_out
        self._picture_out = picture_out
        self._on_full_probe = on_full_probe
        # Day 9: a GPU-only conversion that ended for want of the GPU (every GPU encoder failed before output, or no
        # session for its next run): ``low_ended``, and its answers say X-Clearstream-Quality: auto.
        self.gpu_ended = False
        self.stages = tuple(stages) or AUDIO_STAGES[:1]
        self._stage_at = 0
        self._rest: list[str] = []
        # Day 5 (U5-2): the run's audio decode errors by input stream, counted from its stderr (``_drain``), and the
        # check of its sound before the first playlist (``check_sound``).
        self.sound = sound
        self._check_task: asyncio.Task[bool] | None = None
        self.decode_errors: dict[int, int] = {}
        self._switch_to: int | None = None
        self._switched: asyncio.Event | None = None
        self._early_task: asyncio.Task[None] | None = None
        # Day 10 (P3): when the run's last surface errors came (``_watch``), and whether it was ended for them.
        self._surfaces: deque[float] = deque(maxlen=SURFACE_FAULT_LINES)
        self._surface_line = False
        self.picture_lost = False
        super().__init__(encoders, lambda encoder: build(encoder, self.stage), produced, label=label, held=held)

    @property
    def stage(self) -> str:
        return self.stages[self._stage_at]

    async def _spawn(self) -> None:
        self.decode_errors, self._early_task, self._check_task = {}, None, None
        self._surfaces.clear()
        self._surface_line = self.picture_lost = False
        if self.gpu_only:
            # gpu.Encoder._spawn claims before its first await, so a session free here is the one it takes. A native
            # VOD session's run uses its own held session instead (day 9).
            found = gpu.status()
            if self._held is not None and self._held.live:
                free = gpu.lendable(self._held)
            else:
                free = found["encode"] and found["active"] < found["max_sessions"]
            if not self._pending or not free:
                self.gpu_ended = self._supervisor is not None  # a later run's start, not the first: the session ends
                raise NoFreeGpu(LOW_BUSY)
        await super()._spawn()
        # The fallbacks are chosen in _supervise below: the base class sees no other encoder to move to.
        self._rest, self._pending = self._pending, []

    async def _drain(self, proc: asyncio.subprocess.Process) -> None:
        """``gpu.Encoder._drain`` (the stderr tail), also counting "Error while decoding stream #0:N" lines: ffmpeg
        writes one for each packet its decoder rejects (4.4 and 5.1 alike), and "Last message repeated N times" for
        a run of identical ones."""
        assert proc.stderr is not None
        tail = rest = b""
        errors = self.decode_errors
        last: int | None = None
        while chunk := await proc.stderr.read(65536):
            tail = (tail + chunk)[-gpu.STDERR_TAIL:]
            self.stderr_tail = tail.decode(errors="replace")
            *lines, rest = (rest + chunk).split(b"\n")
            rest = rest[-4096:]  # a line is short; never keep an unterminated one without bound
            last = _tally(errors, lines, last)
            if self.encoder == gpu.CUDA and not self.picture_lost and self._watch(lines):
                self.picture_lost = True  # read by ``_supervise`` once this run has ended
                log.warning("gpu decoder lost the picture; ending this run", extra={
                    "path": self._label, "encoder": self.encoder, "errors": len(self._surfaces)})
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
            if (self._early_task is None and not self.sound_checked and self.sound is not None
                    and sound_unreadable(self._errors_now(), SOUND_EARLY_SECONDS, self.sound.codec(self.stage))):
                self._early_task = asyncio.create_task(self._early())

    def _watch(self, lines: list[bytes]) -> bool:
        """Day 10 (P3): count these stderr lines' surface errors (with ffmpeg's "Last message repeated N times");
        True once SURFACE_FAULT_LINES of them came within SURFACE_FAULT_SECONDS."""
        now = time.monotonic()
        for line in lines:
            if _SURFACE_ERROR.search(line):
                self._surfaces.append(now)
                self._surface_line = True
            elif self._surface_line and (again := _REPEATED.search(line)) is not None:
                self._surfaces.extend([now] * min(int(again.group(1)), SURFACE_FAULT_LINES))
            else:
                self._surface_line = False
        return (len(self._surfaces) == SURFACE_FAULT_LINES
                and self._surfaces[-1] - self._surfaces[0] <= SURFACE_FAULT_SECONDS)

    def _errors_now(self) -> int:
        return self.decode_errors.get(self.sound.stream(self.stage), 0) if self.sound is not None else 0

    @property
    def sound_checked(self) -> bool:
        return self.sound is None or self._check_task is not None

    @property
    def sound_may_restart(self) -> bool:
        """Riptide Neon audit item 3 (docs/GET-AND-PLAY.md "Riptide Neon v2 audit fixes"): can this run's sound check,
        not run yet, still start it again (``switch``) under the same names? Then ``fast_start`` must not serve its
        init.mp4 and segment 0 first: hls.js keeps an init whose map URI didn't change, and the segments it holds.
        Round 2 (review M2): only once the decoder has rejected a packet of this track. A restart needs
        SOUND_UNREADABLE_SHARE (80 %) of the packets rejected by the check at HLS_STARTUP_SECONDS, which a first
        second without one error can't reach; a healthy transcoded film keeps Slice 3's 1 s release.
        r3 (r2 review follow-up 2): one rejected leading packet (TS rips cut mid-frame) is no such problem either.
        r3 review m1: the hold starts at SOUND_HOLD_ERRORS rejected packets, not at 80 % of a second's packets (a
        0.9 s segment 0, and repeat lines ffmpeg has not printed yet, read under that)."""
        return (self.sound is not None and self._check_task is None and self.returncode is None and not self._killed
                and self.stage in ("decode", "coerce", "other")
                and self._errors_now() >= SOUND_HOLD_ERRORS
                and self.sound.can_switch()
                and any(s in ("other", "silent") for s in self.stages[self._stage_at + 1:]))

    async def check(self, seconds: float | None) -> bool:
        """Is this run's soundtrack unreadable (``SoundCheck``)? Then it starts again on the next of ``other`` and
        ``silent`` (True once the new run has started). ``seconds``: the film written so far, before the first
        playlist; None before any output (``_early``). Once per run: a second caller (the first playlist while the
        early check probes) waits for the first one's answer.

        Riptide Neon v2 Slice 3 (B1): when ``fast_start`` releases the first playlist at 1 s
        (< ``HLS_STARTUP_SECONDS``), do not latch ``_check_task`` yet so the next playlist reload (once >= 2 s are
        listed) runs and latches the sound check instead of silently bypassing unreadable-audio detection."""
        if self.sound is None or self.returncode is not None or self._killed:
            return False
        if self._check_task is None:
            if seconds is not None and seconds < HLS_STARTUP_SECONDS:
                return False
            self._check_task = asyncio.ensure_future(self._check(seconds))
        return await asyncio.shield(self._check_task)

    async def _check(self, seconds: float | None) -> bool:
        sound, stage = self.sound, self.stage
        assert sound is not None
        errors = self._errors_now()
        if (stage not in ("decode", "coerce", "other")
                or not sound_unreadable(errors, SOUND_EARLY_SECONDS if seconds is None else seconds,
                                        sound.codec(stage))
                or not await sound.elsewhere(stage)):
            return False
        following = [s for s in self.stages[self._stage_at + 1:] if s in ("other", "silent")]
        log.warning("conversion's sound couldn't be read", extra={
            "path": self._label, "audio": stage, "errors": errors, "next": following[0] if following else None,
            "seconds": None if seconds is None else round(seconds, 2)})
        # The next run's sound is checked as well (another soundtrack may fail too): ``_spawn`` forgets this check.
        return bool(following) and await self.switch(following[0])

    async def _early(self) -> None:
        """Rejected packets for ``SOUND_EARLY_SECONDS`` of sound and still no output: a track that never decodes
        holds the output back (its stream starts with its first decoded frame), 13-20 s on a five-minute test
        film. Checked then, not at the first playlist; with output by now, the first playlist's check decides."""
        if not await asyncio.to_thread(self._produced):
            await self.check(None)

    async def switch(self, stage: str) -> bool:
        """Start this conversion again on a later audio stage (``check_sound``), on the same encoder, its output so
        far removed. Returns once the new run has started (False: no such stage, or the conversion has ended)."""
        if stage not in self.stages[self._stage_at + 1:] or self._killed or self.returncode is not None:
            return False
        self._switch_to, self._switched = self.stages.index(stage), asyncio.Event()
        switched = self._switched
        if self._proc is not None and self._proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self._proc.kill()
        await switched.wait()
        return self.returncode is None and not self._killed

    def _died_on_gpu(self) -> bool:
        # Day 10's lost picture is this stream's surface pool, handled below (``mark_cuda_lost``): not a GPU death.
        return not self.picture_lost

    def _stopped_by_us(self) -> bool:
        # Desk review #1106 r1: ``switch`` kills the run to start it again on another audio stage; a sound-track change
        # after output was counted as the GPU dying mid-film (the film's CPU mark, a step to switching the GPU off).
        return super()._stopped_by_us() or self._switch_to is not None

    async def _supervise(self) -> int:
        while True:
            code = await super()._supervise()
            self.returncode = None  # still running while a fallback may start (nothing was awaited since it was set)
            if self._switch_to is not None and not self._killed:  # ``switch``: the stage is changed on purpose
                self._stage_at, self._switch_to = self._switch_to, None
                if self.sound is not None:
                    await asyncio.to_thread(self.sound.clear)
                self._pending = [self.encoder, *self._rest]
                log.warning("conversion's sound couldn't be read; starting again", extra={
                    "path": self._label, "audio": self.stage, "errors": sum(self.decode_errors.values())})
                try:
                    await self._spawn()
                except NoFreeGpu:  # GPU-only: its session was taken while this run was ending; the stop stands
                    break
                finally:
                    if self._switched is not None:
                        self._switched.set()
                if self._killed:
                    self.kill()
                continue
            produced = await asyncio.to_thread(self._produced)
            tail = self.stderr_tail
            if self.picture_lost and not self._killed:
                # Day 10 (P3): the CUDA decoder lost the picture. Not counted against the GPU (``gpu.failed``): it is
                # this stream's surface pool, and NVENC itself works. Day 11: the film is marked, so its next start
                # (the player's restart here, or another day) skips ``cuda`` (``picture_out``: ``mark_cuda_lost``).
                if self._picture_out is not None:
                    with contextlib.suppress(Exception):
                        self._picture_out()
                rest = [e for e in self._rest if e != gpu.CUDA]
                if produced or not rest:
                    # Playable output is out (or nothing is left to try): the session ends where its picture went,
                    # and its player asks again (a GPU-only low: X-Clearstream-Quality: auto, the copy).
                    self.gpu_ended = self.gpu_only
                    if not produced and self.gpu_only and self._gpu_out is not None:
                        with contextlib.suppress(Exception):
                            self._gpu_out()
                    break
                log.warning("conversion's picture was lost before any output; trying again without gpu decoding",
                            extra={"path": self._label, "next": rest[0], "audio": self.stage})
                self._rest = self._pending = rest
                try:
                    await self._spawn()
                except NoFreeGpu:  # GPU-only, and another start took the session this run gave back: it ends here
                    break
                if self._killed:
                    self.kill()
                continue
            if code == 0 or produced or self._killed:
                break
            retried_full_probe = False
            if not gpu_fault(self.encoder, tail) and self._on_full_probe is not None:
                retry_full, self._on_full_probe = self._on_full_probe, None
                retried_full_probe = bool(retry_full())
            if retried_full_probe:
                self._pending = [self.encoder, *self._rest]
            elif not gpu_fault(self.encoder, tail) and self._stage_at + 1 < len(self.stages):
                self._stage_at += 1
                self._pending = [self.encoder, *self._rest]
            elif self._rest:
                if gpu.failed(self.encoder, tail):
                    self._rest = [e for e in self._rest if e not in gpu.GPU_ENCODERS]
                self._stage_at = 0
                self._pending = self._rest
            else:
                self._pending = []
            if not self._pending:  # nothing left to try; a GPU-only chain says so (``gpu_out``) rather than use the CPU
                self.gpu_ended = self.gpu_only
                if self.gpu_only and self._gpu_out is not None:
                    with contextlib.suppress(Exception):
                        self._gpu_out()
                break
            log.warning("conversion stopped before any output; trying again",
                        extra={"path": self._label, "code": code, "audio": self.stage, "stderr": tail.strip()[-300:]})
            try:
                await self._spawn()
            except NoFreeGpu:  # GPU-only, and another start took the session this run gave back: it ends here
                break
            if self._killed:  # stopped while the next run was starting
                self.kill()
        if self.died_mid_film and self._gpu_lost_out is not None:
            with contextlib.suppress(Exception):
                self._gpu_lost_out(self.gpu_lost)
        self.returncode = code
        if self._switched is not None:
            self._switched.set()  # a switch asked while this last run was ending: nothing is left to switch
        return code


_HVCC_PARENTS = {b"moov", b"trak", b"mdia", b"minf", b"stbl"}
_PARAMETER_SETS = {32, 33, 34}  # HEVC VPS, SPS, PPS NAL unit types


def complete_hvcc(init: bytes) -> bytes:
    """Mark an ``hvc1`` initialization's parameter-set arrays complete (``array_completeness = 1``).

    ISO/IEC 14496-15 requires it for ``hvc1``: every VPS/SPS/PPS is in the sample entry and none in the samples.
    FFmpeg copies an MP4 source's ``hvcC`` byte for byte, so a ``hev1`` file (FFmpeg's own default tag for HEVC
    in MP4) retagged ``hvc1`` kept the source's 0. On 2026-11-21 such a film (YTS x265 10-bit MP4) never started
    on an iPhone, natively or through ManagedMediaSource, while copied HEVC from MKV (``hvcC`` built by FFmpeg, flag
    1) played (docs/IOS-PLAYBACK.md, "Resume that never started"). Only the flag bits change: box sizes, offsets and
    every other byte stay as they are. Anything unexpected returns the input unchanged."""
    data = bytearray(init)

    def walk(start: int, end: int) -> None:
        while start + 8 <= end:
            size, kind, header = int.from_bytes(data[start:start + 4], "big"), bytes(data[start + 4:start + 8]), 8
            if size == 1 and start + 16 <= end:
                size, header = int.from_bytes(data[start + 8:start + 16], "big"), 16
            elif size == 0:
                size = end - start
            if size < header or start + size > end:
                return
            body, stop = start + header, start + size
            if kind in _HVCC_PARENTS:
                walk(body, stop)
            elif kind == b"stsd":
                walk(body + 8, stop)  # version/flags and entry count
            elif kind == b"hvc1":
                walk(body + 78, stop)  # the visual sample entry's fixed fields, then its boxes
            elif kind == b"hvcC":
                mark(body, stop)
            start = stop

    def mark(at: int, end: int) -> None:
        # 22 bytes of profile/level fields, the array count, then per array: completeness bit + NAL type, a NAL
        # count and length-prefixed NAL units. Arrays are checked whole before any bit is set.
        if end - at < 23:
            return
        arrays, p = [], at + 23
        for _ in range(data[at + 22]):
            if p + 3 > end:
                return
            count, q = int.from_bytes(data[p + 1:p + 3], "big"), p + 3
            for _ in range(count):
                if q + 2 > end:
                    return
                q += 2 + int.from_bytes(data[q:q + 2], "big")
            if q > end:
                return
            arrays.append((p, count))
            p = q
        for p, count in arrays:
            if count and (data[p] & 0x3F) in _PARAMETER_SETS:
                data[p] |= 0x80

    walk(0, len(data))
    return bytes(data)


@dataclass(eq=False)
class StreamSeat:
    """One account's progressive conversion, from its request until its stream ends (:func:`claim_stream`)."""
    account: str
    signin: str = field(default="", repr=False)
    since: float = field(default_factory=time.monotonic)
    started: bool = False
    replaced: bool = False
    proc: Any = None  # the running ffmpeg
    encoder: str = ""  # day 11: the encoder ``proc`` runs on (``_encodes_by_account`` counts a GPU one)

    def replace(self) -> None:
        self.replaced = True
        if self.proc is not None and self.proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.proc.kill()


_seats: list[StreamSeat] = []
SEAT_UNSTARTED_SECONDS = 30.0  # a response that never began streaming (the client left first) holds no seat after


def claim_stream(account: str, signin: str) -> StreamSeat:
    """A place for one more progressive conversion of this account (``account_room``; the server-wide MAX_SESSIONS
    still queue): replaces one of its own past ACCOUNT_STREAMS. Raises AccountLimit or TranscodeBusy."""
    now = time.monotonic()
    _seats[:] = [s for s in _seats if s.started or now - s.since < SEAT_UNSTARTED_SECONDS]
    mine = [s for s in _seats if s.account == account]
    victim = account_room("stream", account, signin, [(str(i), s.signin, s.since) for i, s in enumerate(mine)],
                          ACCOUNT_STREAMS)
    if victim is not None:
        old = mine[int(victim)]
        replaced("stream", old.signin, signin)
        _seats.remove(old)
        old.replace()
    seat = StreamSeat(account, signin)
    _seats.append(seat)
    return seat


async def stream(path: Path, info: dict[str, Any], start: float, audio_index: int,
                 source: str | None = None, seat: StreamSeat | None = None) -> AsyncIterator[bytes]:
    """Yield fragmented MP4 from ffmpeg. The process is killed as soon as the client disconnects.

    A GPU encoder that exits before its first byte is replaced by the next one in ``gpu.chain``. ``seat``: the
    account's place (:func:`claim_stream`), given up when the stream ends; a replaced one ends the stream."""
    if seat is not None:
        seat.started = True
    try:
        async with contextlib.aclosing(_stream(path, info, start, audio_index, source, seat)) as chunks:
            async for chunk in chunks:
                yield chunk
    finally:
        if seat in _seats:
            _seats.remove(seat)


async def _stderr_tail(stream: asyncio.StreamReader, keep: int = 64 * 1024) -> bytes:
    """Read ffmpeg's stderr to the end, keeping its last ``keep`` bytes. Reading only the first 64 KB (as this did)
    left a damaged file's error lines to fill the pipe, and ffmpeg then blocked mid-film (day 4)."""
    tail = b""
    while chunk := await stream.read(65536):
        tail = (tail + chunk)[-keep:]
    return tail


async def _stream(path: Path, info: dict[str, Any], start: float, audio_index: int, source: str | None,
                  seat: StreamSeat | None) -> AsyncIterator[bytes]:
    async with _sessions:
        encoders = [e for e in await gpu.chain(info) if e != gpu.CUDA or not skips_cuda(path)]  # day 11
        encoders = sized_chain(encoders, info, path)  # day 12 follow-up: the GPU sizes, as ``encoders`` (PT-40)
        stages, stage = audio_stages(info), 0  # a tolerant conversion's audio fallbacks (Conversion, day 4)
        sent = 0
        try:
            while encoders:
                if seat is not None and seat.replaced:  # another screen of this account took its place (PT-3)
                    break
                encoder = encoders.pop(0)
                if not gpu.claim(encoder):
                    continue
                try:
                    proc = await asyncio.create_subprocess_exec(
                        *ffmpeg_args(source or path, info, start, audio_index, encoder=encoder,
                                     **({"audio_stage": stages[stage]} if stage else {})),
                        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                except BaseException:
                    gpu.release(encoder)
                    raise
                stderr_task: asyncio.Task[bytes] | None = None
                try:
                    if seat is not None:
                        seat.proc, seat.encoder = proc, encoder
                        if seat.replaced:
                            with contextlib.suppress(ProcessLookupError):
                                proc.kill()
                    assert proc.stdout is not None and proc.stderr is not None
                    stderr_task = asyncio.create_task(_stderr_tail(proc.stderr))
                    output = False
                    while chunk := await proc.stdout.read(CHUNK_SIZE):
                        sent += len(chunk)
                        if not output and encoder != gpu.CPU:
                            # Day 14 follow-up (docs/STREAMING.md "Day 14 follow-up: server", item 4): a GPU run's
                            # first output is its success, as event HLS's (PT-44, ``gpu.Encoder._watch_output``).
                            # Counted at exit 0 only, a film on NVENC reset the out-of-memory run when it ended, and
                            # one the viewer closed (a kill: the usual end of a progressive stream) never did.
                            gpu.succeeded(encoder)
                        output = True
                        yield chunk
                    if seat is not None and seat.replaced:
                        log.info("transcode replaced by another of its account's", extra={"path": path.name})
                        break  # killed on purpose: not an encoder failure, and no next encoder
                    code = await proc.wait()
                    if code != 0 and sent and status_lost(proc):
                        log.info("ffmpeg exit status lost after the stream ended", extra={"path": path.name})
                    elif code != 0:
                        err = (await stderr_task).decode(errors="replace").strip()[-500:]
                        if not sent and stage + 1 < len(stages) and not gpu_fault(encoder, err):
                            stage += 1
                            encoders.insert(0, encoder)
                            log.warning("conversion stopped before any output; trying again",
                                        extra={"path": path.name, "code": code, "audio": stages[stage], "stderr": err})
                            continue
                        if not sent and encoders and encoder != gpu.CPU:
                            stage = 0
                            if gpu.failed(encoder, err):
                                encoders = [e for e in encoders if e not in gpu.GPU_ENCODERS]
                            continue
                        log.warning("ffmpeg exited with an error",
                                    extra={"code": code, "path": path.name, "stderr": err})
                    elif encoder != gpu.CPU and not output:
                        gpu.succeeded(encoder)  # exit 0 with no output: counted as before
                    break
                finally:
                    try:
                        if proc.returncode is None:
                            with contextlib.suppress(ProcessLookupError):
                                proc.kill()
                            await proc.wait()
                    finally:
                        gpu.release(encoder)
                        if stderr_task is not None:
                            stderr_task.cancel()
                            with contextlib.suppress(asyncio.CancelledError, Exception):
                                await stderr_task
        finally:
            log.info("transcode session ended", extra={"path": path.name, "start": start, "bytes": sent})


# ----- HLS sessions (Apple browsers)


@dataclass
class HlsSession:
    id: str
    media_id: int
    directory: Path
    process: gpu.Encoder
    start: float = 0.0
    last_access: float = field(default_factory=time.monotonic)
    requested: int = -1  # highest segment index the player has fetched
    asked_at: float = 0.0  # day 48 (#238): its player's last init/segment ask (monotonic; 0: never), /stats' asked_ago
    frontier: int = -1  # highest unwritten frontier edge segment a paused encoder was woken for
    encoding: bool = False  # re-encoding video (CPU heavy) rather than copying it
    paused: bool = False
    monitor: asyncio.Task[None] | None = None
    target: float = 0.0  # where the player starts (``start`` is the keyframe before it for copied video)
    floor: int = 0  # segments below this index were pruned (or are being pruned)
    account: str = ""  # who started it (per-account shares, pentest PT-3)
    signin: str = field(default="", repr=False)  # sha256 hex of that sign-in's token
    # Day 3 (user team U3): when it began, and when its player last asked for a segment (the playlist doesn't count:
    # hls.js reloads it while paused too). A session to replace is chosen by these (``account_room``).
    created: float = field(default_factory=time.monotonic)
    last_fragment: float = field(default_factory=time.monotonic)
    hold_until: float = 0.0  # day 34 P0: its page left with the film paused (``park_hls``): not reaped before this
    heard_at: float = field(default_factory=time.monotonic)  # 12-28: its last sign of life (``touch``)
    keeps: bool = False  # 12-28: its client keeps a pause alive itself (``keep=1`` on its start, ``hls_keeps``)
    parked_at: float = 0.0  # day 37 audit: its page's last leave (``park_hls``)
    live_ask: float = -math.inf  # day 37 audit: its player's last fragment request (``parked``)
    client_id: str = field(default="", repr=False)  # optional X-Clearstream-Client-Id (transient, never logged)
    # (pool, sign-in) of other screens of its account stopped to make room for it: its screen is told (day 3, U3).
    replaced: list[tuple[str, str]] = field(default_factory=list, repr=False)
    quality: str = "auto"  # "low": the slow-link rendition (day 8, ``LOW``)
    startup_since: float | None = None  # day 13: when the first playlist first had the day-12 startup amount
    # Day 14 (PT-45): the deadlines of the first-playlist requests waiting now, and the one task polling for them all
    # (``_startup_wait``).
    startup_waits: list[float] = field(default_factory=list, repr=False)
    startup_poller: asyncio.Task[str] | None = field(default=None, repr=False)
    pace: CpuPace | None = field(default=None, repr=False)  # day 19: a CPU ``low``'s real speed (``_monitor_hls``)
    optional: bool = False  # day 19 (PT-64): an optional ``low`` (``optional_low``), stepped down for a required start
    fast_start: bool = False  # Slice 3: client opted into early startup refresh; release on segment 0 + init.mp4

    @property
    def playlist(self) -> str:
        return f"/api/media/hls/{self.id}/index.m3u8"

    def startup_ready(self, deadline: float | None = None) -> bool:
        """Enough to start on (blocking).

        With ``fast_start=True`` (Riptide Neon v2 Slice 3, hls.js clients running early startup playlist refresh):
        release as soon as ``init.mp4`` and at least one complete segment are atomically listed covering
        ``HLS_STARTUP_MIN_SECONDS`` past ``target`` (or an ended playlist), while holding copy-resume slivers
        (``0 < after < HLS_STARTUP_MIN_SECONDS``) up to ``HLS_STARTUP_HOLD`` (bounded by
        ``deadline - HLS_STARTUP_MARGIN``).

        With ``fast_start=False`` (native RFC 8216 clients without early startup refresh): keep the classic Day 13 /
        Day 24 gate (``HLS_STARTUP_AHEAD`` in at least ``HLS_STARTUP_LISTED`` segments, or ``HLS_STARTUP_SEGMENTS + 1``
        whole segments, or ``HLS_STARTUP_HOLD`` after ``HLS_STARTUP_SECONDS`` / ``HLS_STARTUP_SEGMENTS``)."""
        if self.fast_start:
            if not (self.directory / "init.mp4").is_file():
                return False
            try:  # temp_file: the playlist is renamed into place, so a read never sees half of it
                body = (self.directory / "index.m3u8").read_bytes()
                durations = [float(m) for m in _EXTINF_RE.findall(body)]
            except (OSError, ValueError):
                return False
            if not durations or self.produced() < 1:
                return False
            if b"#EXT-X-ENDLIST" in body:
                return True
            if sum(durations) < HLS_STARTUP_SECONDS and getattr(self.process, "sound_may_restart", False):
                # Audit item 3: a library file's sound check needs HLS_STARTUP_SECONDS listed and may then start the
                # run again under the same names; it runs before this playlist is served (``check_sound``), so nothing
                # of a run about to be killed reaches the player. A downloading file's run is never restarted.
                return False
            after = sum(durations) - max(0.0, self.target - self.start)
            if after >= HLS_STARTUP_MIN_SECONDS:
                return True
            if after <= 0.0:
                return False
            if len(durations) >= HLS_STARTUP_SEGMENTS:
                return True
            now = time.monotonic()
            if self.startup_since is None:
                self.startup_since = now
            if deadline is not None and self.startup_since + HLS_STARTUP_HOLD > deadline - HLS_STARTUP_MARGIN:
                return True
            return now - self.startup_since >= HLS_STARTUP_HOLD

        produced = self.produced()
        if produced > HLS_STARTUP_SEGMENTS:
            return True
        try:  # temp_file: the playlist is renamed into place, so a read never sees half of it
            durations = [float(m) for m in _EXTINF_RE.findall((self.directory / "index.m3u8").read_bytes())]
        except (OSError, ValueError):
            return False
        after = sum(durations) - max(0.0, self.target - self.start)
        if after >= HLS_STARTUP_AHEAD and len(durations) >= HLS_STARTUP_LISTED:
            return True
        if produced < HLS_STARTUP_SEGMENTS and after < HLS_STARTUP_SECONDS:
            return False
        now = time.monotonic()
        if self.startup_since is None:
            self.startup_since = now
        if deadline is not None and self.startup_since + HLS_STARTUP_HOLD > deadline - HLS_STARTUP_MARGIN:
            return True  # day-13 review: the day-12 answer rather than a 503 at the deadline
        return now - self.startup_since >= HLS_STARTUP_HOLD

    def produced(self) -> int:
        """Segments written so far (the highest index + 1; old ones may have been pruned)."""
        names = (_HLS_FILE_RE.match(f.name) for f in self.directory.glob("seg*.m4s"))
        indexes = [int(m.group(1)) for m in names if m and m.group(1)]
        return max(indexes) + 1 if indexes else 0

    def prune(self) -> int:
        """Delete segments far behind what the player has fetched, so a long film fits a RAM disk.
        Seeking back past them starts a new session, as any seek outside the buffer does: a request below
        ``floor`` answers 410 Gone at once (it used to wait 5 s and answer 503, forever, and froze the player)."""
        return self.prune_below(self.requested - HLS_KEEP_BEHIND)

    def prune_below(self, floor: int) -> int:
        """Delete the segments below ``floor`` (blocking); see :meth:`prune`."""
        removed = 0
        self.floor = max(self.floor, floor)  # raised before the files go, so a request never waits for one
        for f in self.directory.glob("seg*.m4s"):
            m = _HLS_FILE_RE.match(f.name)
            if m and m.group(1) and int(m.group(1)) < floor:
                f.unlink(missing_ok=True)
                removed += 1
        return removed

    def touch(self, heard: bool = True) -> None:
        """A request for this session (a request never ends a park: ``unpark_hls`` does). ``heard=False`` for a bare
        playlist read: it keeps the session only ``HLS_PLAYLIST_ONLY_SECONDS`` past its last sign of life (12-28), or
        ``HLS_PLAYLIST_ONLY_OTHER_SECONDS`` for a client that never said it keeps its own pause alive (``keeps``)."""
        now = time.monotonic()
        if heard:
            self.heard_at = now
        cap = HLS_PLAYLIST_ONLY_SECONDS if self.keeps else HLS_PLAYLIST_ONLY_OTHER_SECONDS
        if heard or now - self.heard_at < cap:
            self.last_access = now

    def parked(self, now: float | None = None) -> bool:
        """Whether this event session is currently parked (its page left paused via ``park_hls``) and its player has
        not fetched a fragment since, within ``HLS_PARK_LIVE_SECONDS`` (day 37 audit: a lost POST .../back)."""
        now = time.monotonic() if now is None else now
        if self.hold_until <= now:
            return False
        return not (self.live_ask >= self.parked_at and self.live_ask > now - HLS_PARK_LIVE_SECONDS)

    def ends_at(self) -> float:
        """When the reaper ends this session if nobody asks for it again: 75 s after its last request, or the end of
        its page's park (``park_hls``), whichever is later."""
        return max(self.last_access + HLS_IDLE_SECONDS, self.hold_until)


_hls: dict[str, HlsSession] = {}
_starting: dict[str, bool] = {}  # sessions whose encoder is starting (not in _hls yet) -> re-encodes video
_starting_by: dict[str, tuple[str, str]] = {}  # the same sessions -> (their account, the sign-in that asked)
_hls_reaper: asyncio.Task[None] | None = None


class TranscodeBusy(RuntimeError):
    """Every slot is in use by someone watching; try again shortly (never evict a viewer)."""


class NoFreeGpu(TranscodeBusy):
    """A GPU-only conversion (``low_plan``) found no GPU session free when it started (day-8 review)."""


# Day 12 (pentest PT-40, docs/SECURITY.md "Day 12: PT-38 to PT-40"): the picture sizes the GPU takes, from NVIDIA's
# Video Codec SDK tables for Turing (the RTX 2080 SUPER; later GPUs take at least these). NVDEC, by codec: (least
# width, least height, most width, most height); the pentest's 32x32 H.264 got "Video width 32 not within range from 48
# to 4096", NVDEC's own words. NVENC's H.264 (``h264_nvenc``) encodes from 145x49 up to 4096x4096; the 32x32 file got
# "Frame Dimension less than the minimum supported value". A film outside them is the file's case, not the GPU's: its
# start skips the GPU stage that can't take it (``gpu_sizes``) instead of failing there first.
GPU_DECODE_SIZES = {"h264": (48, 16, 4096, 4096), "hevc": (144, 144, 8192, 8192), "vp9": (128, 128, 8192, 8192),
                    "mpeg2video": (48, 16, 4080, 4080)}
GPU_ENCODE_SIZE = (145, 49, 4096, 4096)


def gpu_sizes(info: dict[str, Any]) -> tuple[bool, bool]:
    """Day 12 (PT-40): can NVDEC decode this plan's source picture, and NVENC encode the picture it becomes (after
    ``_video_args``' fit into MAX_WIDTH x MAX_HEIGHT, or LOW_WIDTH x LOW_HEIGHT for ``low``)? True when the size isn't
    known (a probe without it: the GPU is tried, as before; ``gpu.failed`` doesn't count a size refusal either)."""
    video = info.get("video") or {}
    width, height = _float(video.get("width")), _float(video.get("height"))
    if width is None or height is None:
        return True, True
    least_w, least_h, most_w, most_h = GPU_DECODE_SIZES.get(str(video.get("codec")), (0, 0, math.inf, math.inf))
    decode = least_w <= width <= most_w and least_h <= height <= most_h
    box_w, box_h = step_box(info)
    scale = min(1.0, box_w / width, box_h / height)  # force_original_aspect_ratio=decrease: never enlarged
    if scale < 1:  # force_divisible_by=2
        width, height = int(width * scale) // 2 * 2, int(height * scale) // 2 * 2
    least_w, least_h, most_w, most_h = GPU_ENCODE_SIZE
    return decode, least_w <= width <= most_w and least_h <= height <= most_h


async def encoders(info: dict[str, Any], path: Path | str | None = None) -> list[str]:
    """``gpu.chain`` for this plan, without the CPU for a GPU_ONLY one (``low_plan``). Day 11: without ``cuda`` for a
    film (``path``) whose ``cuda`` run lost its picture (``skips_cuda``). Day 12 (PT-40): without ``cuda`` for a source
    NVDEC can't take by its size, and without the GPU at all for a picture NVENC can't (``gpu_sizes``): such a file
    failed on the GPU first, and its failures switched NVENC off for the house. A GPU_ONLY plan is then left with no
    encoder: its start is refused (``NoFreeGpu``) and the copy plays, as when no GPU session is free."""
    chain = await gpu.chain(info)
    if skips_gpu(path):  # its GPU run died mid-film (``mark_gpu_lost``): the CPU, or for a GPU_ONLY low nothing
        chain = [e for e in chain if e not in gpu.GPU_ENCODERS]
    if skips_cuda(path):
        chain = [e for e in chain if e != gpu.CUDA]
    chain = sized_chain(chain, info, path)
    return [e for e in chain if e != gpu.CPU] if info.get(GPU_ONLY) else chain


def sized_chain(chain: list[str], info: dict[str, Any], path: Path | str | None = None) -> list[str]:
    """Day 12 (PT-40): ``chain`` without ``cuda`` for a source NVDEC can't take by its size, and without the GPU at all
    for a picture NVENC can't (``gpu_sizes``). Day 12 follow-up: for the progressive path (``_stream``) too, which
    took ``gpu.chain`` as it was and paid a failed GPU start for each such play."""
    if [e for e in chain if e != gpu.CPU]:
        decode, encode = gpu_sizes(info)
        if not (decode and encode):
            log.info("gpu skipped for this picture's size", extra={
                "path": str(path or ""), "decode": decode, "encode": encode, "video": info.get("video")})
            chain = [e for e in chain if e == gpu.CPU or (encode and e != gpu.CUDA)]
    return chain


class HlsSessionNotFound(LookupError):
    """The session expired or never existed."""


class HlsSegmentGone(LookupError):
    """The segment was pruned behind the player: start a new session at the seek target (HTTP 410)."""


# ----- Per-account shares (pentest PT-3, docs/SECURITY.md)
#
# Every pool above (native VOD sessions, event-HLS sessions and their re-encodes, progressive conversions) was shared
# by the whole house with no per-account cap, so one member could hold all of it and every other screen got 503. Now
# an account holds at most ACCOUNT_STREAMS of each. A new one past that replaces one of the account's own instead of
# being refused: first the oldest of the same sign-in (the screen that asks, switching film or episode, whose old
# session a crash or a lost DELETE left behind), else the account's least recently used. A screen that was replaced
# that way and asks again within REPLACED_SECONDS is refused (AccountLimit, HTTP 409) with the reason, rather than
# replacing the one that replaced it: two screens of one account must not take turns stopping each other.
#
# Day 3 (user team U1, U3): which of the account's other sessions goes is the least recently used *idle* one, one whose
# player has asked for no video for PLAYING_SECONDS (paused with its buffer full, or a tab left open), else, when all
# of them are playing, the one that started first: before, a phone someone had just started watching could be stopped
# while a paused TV kept its place. Re-encodes are a soft share: an account may have up to ACCOUNT_STREAMS converted
# while the server has free slots (a phone and a TV both on an HEVC 10-bit film); only when another account needs a
# slot and has fewer than its share (``encode_share``) is one of the account's re-encodes past its share replaced.
ACCOUNT_STREAMS = 2  # a phone and a TV at once
REPLACED_SECONDS = 600.0
PLAYING_SECONDS = 30.0  # event HLS: hls.js asks for a segment about every 2 s while it plays (copied GOPs up to 10 s)
_replaced: OrderedDict[tuple[str, str], float] = OrderedDict()  # (pool, sign-in digest) -> when it was replaced
# Day 7 (user team U7-3): the refused screen's card was a dead end ("Try again" got the same 409 for 10 minutes) and
# didn't say which screen took over. Now it names that screen (``taken_by``, media.screen_taken) and offers "Play here
# instead": the viewer's tap (``take_back``, media.screen_take_back) lets this screen's next start, within
# TAKE_BACK_SECONDS, take the place of the screen that took its own (``account_room``). That screen is then the
# replaced one: its player gets the same honest 409 card, naming this screen. Only a tap takes a place back, never a
# player's own reconnect, so two screens never take turns by themselves; two people may, each one tap at a time, and
# each card says who and when. The account still plays on ACCOUNT_STREAMS screens at most.
_replaced_by: OrderedDict[tuple[str, str], str] = OrderedDict()  # (pool, sign-in digest) -> the sign-in that took it
_taking_back: OrderedDict[str, float] = OrderedDict()  # sign-in digest -> when its viewer pressed "Play here instead"
TAKE_BACK_SECONDS = 60.0  # the tap's start (playback-info, then the session) comes within seconds
# Pentest PT-23 (day 8): these three records were one LRU for the whole house, so a member with a few hundred sign-ins
# could push another account's tap and "replaced" mark out (its card vanished, its screens took turns again). Each
# account now keeps at most SCREENS_PER_ACCOUNT entries in each record, its own oldest going first; past the record's
# overall size the account holding the most entries gives one up (``_bound``).
SCREENS_PER_ACCOUNT = 32  # an account plays on ACCOUNT_STREAMS screens; a family's sign-ins are a handful
_screens_account: dict[str, str] = {}  # sign-in digest -> its account, for the sign-ins in the three records
# Sessions stopped for another screen -> why ("account": another screen of its account, "share": another account's
# re-encode). Their files and stats still answer 404, for every player's "session ended" path, with this in an
# X-Clearstream-Stopped header: the web player then starts again at once instead of saying "Reconnecting…", and the
# start's own answer (409 with the reason, or a session) is what it shows.
_stopped: OrderedDict[str, str] = OrderedDict()
Held = tuple[str, str, float] | tuple[str, str, float, float]  # a session account_room may stop (see there)


class AccountLimit(RuntimeError):
    """This account already plays on as many other screens as one account may; one of them must stop first."""


def account_encodes() -> int:
    """Re-encoding event-HLS sessions one account may hold while the server has free slots: as many as its screens,
    up to the server's (both of the CPU's two, two of four). Day 2 had half the server's: one on the CPU, so a phone
    and a TV of one account could not both play a film that needs converting (user team day 3, U1)."""
    return min(ACCOUNT_STREAMS, max_hls_encodes())


def encode_share() -> int:
    """Re-encodes an account keeps when another account needs a slot: half the server's, at least 1 (``_make_room``).
    One account can't lock the others out of converting (PT-3)."""
    return max(1, max_hls_encodes() // 2)


# Day 14 (docs/STREAMING.md "Day 14: server", item 1; day-13 client review P2): the web player's seamless quality
# switch plays the film on while it asks for the new session (``&warm=1`` on /hls) and fills it, then loads it and
# ends the old one. At the account's share (a phone and a TV) that start stopped this screen's own playing session
# (``account_room`` replaces the asking screen's own first), so the old stream died mid-switch and the player had to
# recover. A warm start now leaves this screen's own session of the same film (one: ``warm_pick``, day-14 review) out
# of the account's count (``keep``) and stops it not; the account holds one more stream for a few seconds. The kept
# session ends when the player ends it at the switch, or WARM_KEEP_SECONDS after the new one started if the player
# took the new one over (a lost DELETE; ``end_kept``). If it didn't (the player dropped the switch), the old one plays
# on. Where the server itself can't hold both (every place or encode slot in use), the start goes on as without
# ``warm``. Event HLS (``start_hls``) and native VOD (``vod.start``).
# Day-15 review (docs/SECURITY.md "Day 15: PT-47 and PT-48", "Review fixes"): 20 s was below the web player's longest
# switch since day 15's gapless step (app.js ``warmSwitch``), counted from its ask, which is before this start: the
# fill up to WARM_MAX_MS 10 s, the gapless fetches up to GAPLESS_BYTES_MS 2.5 s (+ one WARM_LOOK_MS 0.3 s look), the
# wait for a fragment's first frame up to GAPLESS_EDGE_MS 8 s (+ one 0.1 s look): 20.9 s, then the load's first ask of
# the new session. hls.js plays (and fetches) the old one all that time, so at 20 s PT-47's rule stopped the new
# session a real switch was about to load (404: the glitch ``warm`` exists to stop). 30 s leaves ~9 s for that ask, a
# slow link and a busy host; ``end_kept`` also looks once more when the new session was fetched just before the bound.
WARM_KEEP_SECONDS = 30.0
_warm_ends: dict[str, asyncio.Task[None]] = {}  # new session id -> its kept sessions' end


def _heard(session: HlsSession) -> float:
    """When this session's player last fetched a segment (``last_fragment``), or -inf when it has fetched none."""
    return session.last_fragment if session.requested >= 0 else -math.inf


def hls_keeps(session_id: str) -> None:
    """12-28: the client that started (or reused) this event session keeps a real pause alive itself (``keep=1``), so a
    bare playlist read keeps it only ``HLS_PLAYLIST_ONLY_SECONDS``. A native-VOD session (parked instead) is left be."""
    if (session := _hls.get(session_id)) is not None:
        session.keeps = True


def hls_heard(session_id: str) -> float | None:
    """``end_kept``'s ``heard`` for event HLS: None when the session is gone, else ``_heard``."""
    session = _hls.get(session_id)
    return None if session is None else _heard(session)


def warm_pick(account: str, signin: str, heard: dict[str, float]) -> set[str]:
    """The session a warm start of this screen keeps (day-14 review): of ``heard`` (its own sessions of this film and
    when each player last fetched a fragment, as ``_heard``), the one it fetched from most recently.

    Day-14 review P2: every session of this screen and film was kept, the previous warm start's new one too, and all
    were left out of the account's count: a warm start every 0.5-1 s (a chain of switches) held all 12 of the server's
    places in about 6 s, and other accounts got 503 for as long as it went on. Now one: the screen's others count, and
    its start replaces them first (``account_room``: the asking screen's own, least recently played), as without
    ``warm``. So a start leaves its account at most one session over its share, whatever came before. (Not the review's
    second rule, "warm off while an earlier kept session is still there": after a switch whose DELETE was lost, a
    second switch then replaced the stale old session and then the one playing, the glitch ``warm`` exists to stop.)"""
    if not account or not signin or not heard:
        return set()
    return {max(heard, key=lambda sid: heard[sid])}


def warm_keep(account: str, signin: str, media_id: int | None) -> set[str]:
    """This screen's own event session of this film which its warm start plays on beside (day 14): ``warm_pick``."""
    return warm_pick(account, signin, {s.id: _heard(s) for s in _hls.values()
                                       if s.account == account and s.signin == signin and s.media_id == media_id})


def end_kept(kept: Collection[str], new: str, heard: Callable[[str], float | None],
             stop: Callable[[str], Any]) -> None:
    """After WARM_KEEP_SECONDS: if the player took ``new`` (the warm start's session) over, ``stop`` (awaited) each of
    ``kept`` still there; else the switch was dropped and they play on (day 14). ``heard(sid)``: when that session's
    player last fetched a fragment (-inf: none yet), or None when it is gone.

    Day-14 review P2: only ``new``'s presence was checked. A switch dropped (a seek during the fill) on a flaky link
    whose DELETE was lost left ``new`` in the table, unplayed, until the reaper (75 s): at 20 s the kept session, the
    one playing, was stopped (404, then the player's recover: the owner's glitch). Taken over now means: ``new``
    served a fragment, and later than the kept session did. A kept session fetched from after that plays: it stays.

    PT-47 (day 15, docs/SECURITY.md "Day 15: PT-47 and PT-48"): the bound was looked at once, and when the switch
    wasn't taken both sessions stayed. A screen that kept reading the new session's playlist without playing it (or
    played both, the old one last) held its account one stream over ``ACCOUNT_STREAMS`` for as long as it liked. Now
    the bound leaves one: when the new session is still there beside a kept one, the one fetched from less recently
    goes. The new one goes when it never played or was last fetched from no later than the kept one (the dropped
    switch: the playing stream stays, the day-14 review's rule); else the kept ones go, as before.

    Day-15 review: a switch still under way at the bound looks like that dropped switch (the gapless fetches of
    ``new``, then up to 8 s of the old one playing to a fragment's first frame). When ``new`` would go but was fetched
    from within the last third of the bound (10 s), it is looked at once more that much later, and that look decides.
    Once only: a screen that plays both still holds its account one over for at most 40 s. ``heard``'s times are
    ``time.monotonic()``'s (``last_access``)."""
    kept = tuple(kept)

    async def end() -> None:
        await asyncio.sleep(WARM_KEEP_SECONDS)
        fresh = WARM_KEEP_SECONDS / 3
        for last in (False, True):
            took = heard(new)
            if took is None:
                return  # gone: the switch was dropped (or ended) and its kept session counts as any other
            there = {sid: was for sid in kept if (was := heard(sid)) is not None}
            if not there:
                return  # the player ended the kept one at the switch
            if took > max(there.values()):  # each kept one heard before: the switch came and its DELETE was lost
                for sid in there:
                    log.info("session kept for a warm switch ended after its bound", extra={"session": sid, "by": new})
                    await stop(sid)
                return
            if last or time.monotonic() - took >= fresh:
                # Never played, or the kept one was fetched from since: the switch was dropped; what plays stays.
                log.info("warm switch not taken by its bound; its new session ended", extra={"session": new})
                await stop(new)
                return
            await asyncio.sleep(fresh)  # fetched just now: the switch may be on its way to the frame edge

    task = asyncio.create_task(end())
    _warm_ends[new] = task
    task.add_done_callback(lambda done: _warm_ends.pop(new, None) if _warm_ends.get(new) is done else None)


# Day 16 (PT-53, docs/STREAMING.md "Day 16: a warm switch never stops another screen"): a TV mid-switch holds two
# sessions (the one it plays and the warm start's new one) for up to WARM_KEEP_SECONDS. Another screen of the account
# starting then counted both, and chose the TV's oldest playing one, the film on its screen, over the new one the
# bound ends anyway; the TV was then refused for its own restart as "playing on 2 other screens" (one screen). Now a
# warm pair of another screen holds the account's one place over its share (``account_room``'s ``keeping``), and is
# the first thing given up when something of it must go: its spare (``_spares``), never the film on screen.
_warm_pairs: dict[str, frozenset[str]] = {}  # a warm start's new session id -> the session it plays on beside
# A warm start still under way (event HLS: its session id, native VOD: its start key) -> (its sign-in, what it keeps).
# Sandbox (t1_chain.py dual): both screens asked at once, and the TV's start, still starting (``busy``) beside the
# film it keeps, counted as two places, so the phone's start stopped that film all the same.
_warm_starting: dict[str | int, tuple[str, frozenset[str]]] = {}


def warm_paired(keep: Collection[str], new: str) -> None:
    """Day 16: ``new`` (a warm start's session, event HLS or native VOD) plays beside ``keep`` until ``end_kept``'s
    bound (``_warm_ends``); for ``account_room``. Called right after ``end_kept``."""
    for done in [n for n in _warm_pairs if n not in _warm_ends]:
        del _warm_pairs[done]
    _warm_pairs[new] = frozenset(keep)


def _spares(held: list[Held], signin: str, playing: float) -> list[str]:
    """Day 16: of ``held`` (as in :func:`account_room`), the spare of each other screen's warm pair whose bound is
    still to come: the new session while the switch is under way (its player plays the kept one and fills this),
    the kept one when its player has asked it for nothing for ``playing`` seconds and the new one since (the switch
    came and its DELETE was lost). The other of the pair is the film on that screen."""
    by_id, now, spares = {h[0]: h for h in held}, time.monotonic(), []
    for new, kept in list(_warm_pairs.items()):
        task = _warm_ends.get(new)
        fresh = by_id.get(new)
        if task is None or task.done() or fresh is None or (signin and fresh[1] == signin):
            continue
        old = [by_id[sid] for sid in kept if sid in by_id and by_id[sid][1] == fresh[1]]
        if old:
            stale = now - old[0][2] >= playing and fresh[2] > old[0][2]
            spares.append(old[0][0] if stale else new)
    return spares


def _paired_start(held: list[Held], signin: str, starting: Collection[str]) -> bool:
    """Day 16: is another screen's warm start under way (counted in ``starting``) beside a session of ``held`` it
    keeps? That pair is one screen's place too, as a pair in ``_spares`` (but its new session can't be stopped yet)."""
    ids = {h[0] for h in held}
    return any(who != signin and who in starting and kept & ids for who, kept in list(_warm_starting.values()))


def account_room(pool: str, account: str, signin: str, held: list[Held], cap: int, busy: int = 0,
                 starting: Collection[str] = (), playing: float = PLAYING_SECONDS,
                 keeping: bool = False) -> str | None:
    """The session to stop so this account may start one more in ``pool``, or None when it has room.

    ``held``: the account's sessions in the pool that can be stopped, as (id, sign-in digest, last played[, started]):
    when its player last asked for video, and when it began (default: last played); ``busy``:
    more of its sessions that count but cannot be stopped yet (starting), ``starting`` the sign-ins that asked for
    them. Raises AccountLimit (see above), and TranscodeBusy when only starting sessions hold the account's places,
    or when this screen's own start is still under way and it has no running session of its own to replace: its
    second tap within a second (two episodes still downloading, or two films on native VOD: ``vod._account_victim``,
    day 3) must wait for the first, not stop another screen's film (day-2 review). Another screen's session is chosen
    by :func:`choose_victim` (``playing``: how long without a request still counts as playing). Changes nothing:
    see :func:`replaced`.

    Day 16 (PT-53): ``keeping``: this start keeps a session of its own beside it (a warm switch, left out of
    ``held``), the account's one place over its share. Without one, another screen's warm pair counts as that
    screen's one place (its spare is the one over), so the account still holds at most one over its share; with
    one, that spare is the first to go, before :func:`choose_victim`'s pick (the film on another screen)."""
    spares = _spares(held, signin, playing) if account else []
    paired = bool(spares) or bool(account and _paired_start(held, signin, starting))
    if not account or len(held) + busy - (paired and not keeping) < cap:
        return None
    if channels.ahead():
        # Batch 8 (docs/CHANNELS.md): a channel's next title uses only free room; it never stops even its own screen's
        raise AccountLimit(_limit_text(pool, len({h[1] for h in held} | set(starting))))
    own = [h for h in held if signin and h[1] == signin]
    if own:
        return min(own, key=lambda h: h[2])[0]
    if channels.starting():
        # Bugfinder #257 (docs/CHANNELS.md): a channel never stops another screen's stream to start its own
        raise AccountLimit(_limit_text(pool, len({h[1] for h in held} | set(starting))))
    if signin and signin in starting:
        raise TranscodeBusy("This screen is still starting the film it asked for a moment ago; try again in a moment")
    if spares:
        return spares[0]
    since = _replaced.get((pool, signin)) if signin else None
    if since is not None and time.monotonic() - since < REPLACED_SECONDS:
        taker = _taker(pool, signin, since)
        if taker is None:
            # Day 16 (PT-53): screens, not sessions (a screen mid-switch holds two; "2 other screens" was one).
            raise AccountLimit(_limit_text(pool, len({h[1] for h in held} | set(starting))))
        # "Play here instead" (day 7): the screen that took this one's place gives it back, else the usual choice.
        theirs = [h for h in held if taker and h[1] == taker]
        if theirs:
            return min(theirs, key=lambda h: h[2])[0]
    if not held:
        raise TranscodeBusy("Your account's other screens are starting their films; try again in a moment")
    return choose_victim(held, playing)


def choose_victim(held: list[Held], playing: float) -> str:
    """Of these sessions (as in :func:`account_room`), the one to stop: the least recently used idle one (nothing asked
    for ``playing`` seconds), else the one that started first (user team day 3, U3)."""
    now = time.monotonic()
    # #257: a channel's next title waiting to play goes first (batch 8), then a channel's stream, before any film
    held = [h for h in held if channels.is_ahead(h[0])] or [h for h in held if channels.is_channel(h[0])] or held
    idle = [h for h in held if now - h[2] >= playing]
    if idle:
        return min(idle, key=lambda h: h[2])[0]
    return min(held, key=lambda h: h[3] if len(h) > 3 else h[2])[0]


def stopped(session_id: str, why: str) -> None:
    """This session was stopped for another one (``why``: "account" or "share"; see ``_stopped``), or its encoder
    stopped with an error after writing part of the film ("encoder", day 5: ``encoder_ended``)."""
    _stopped[session_id] = why
    _stopped.move_to_end(session_id)
    while len(_stopped) > 1024:
        _stopped.popitem(last=False)
    session = _hls.get(session_id)
    # For the note on the screen that took its place (day 4, U4-3); an encoder's stop took no screen's place.
    if why != "encoder" and session is not None and session.signin:
        _stopped_screens[session.signin] = (session.created, session.last_fragment, time.monotonic())
        _stopped_screens.move_to_end(session.signin)
        while len(_stopped_screens) > 256:
            _stopped_screens.popitem(last=False)


# Sign-in digest -> (when its event session began, when its player last asked for video, when it was stopped),
# monotonic, for the last session of that sign-in stopped for another screen: media._replaced_note says which screen
# and whether it was idle. Read once, by the start that stopped it, within STOPPED_SCREEN_SECONDS (day-4 review: a
# record kept for ever labelled a later stop of that screen's native VOD film, which records none, "idle for 3 hours").
_stopped_screens: OrderedDict[str, tuple[float, float, float]] = OrderedDict()
STOPPED_SCREEN_SECONDS = 30.0


def stopped_screen(signin: str) -> tuple[float, float] | None:
    """(seconds since it began, seconds since its player last asked for video) of this sign-in's event session that
    was just stopped for another screen of its account, or None (none recorded, e.g. native VOD, or stopped over
    STOPPED_SCREEN_SECONDS ago). The record is used up."""
    times = _stopped_screens.pop(signin, None) if signin else None
    now = time.monotonic()
    if times is None or now - times[2] > STOPPED_SCREEN_SECONDS:
        return None
    return max(0.0, now - times[0]), max(0.0, now - times[1])


def taken_by(signin: str) -> tuple[str, float] | None:
    """(the sign-in that took this screen's place, seconds ago) for this sign-in's latest replacement by another
    screen of its account within REPLACED_SECONDS, the time a start from here is refused for (day 7, U7-3), or None.
    Another account's re-encode ("share", ``_make_room``) has no screen to name and is never given back here."""
    now, latest = time.monotonic(), None
    for (pool, who), since in _replaced.items():
        by = _replaced_by.get((pool, who))
        if (who == signin and by and pool != "share" and now - since < REPLACED_SECONDS
                and (latest is None or since > latest[1])):
            latest = (by, since)
    return (latest[0], now - latest[1]) if latest else None


def take_back(signin: str) -> bool:
    """This screen's viewer pressed "Play here instead" (day 7): its next start within TAKE_BACK_SECONDS may take the
    place of the screen that took its own (``account_room``). False when no screen of its account took this one's
    place (nothing to give back: a plain start decides)."""
    if not signin or taken_by(signin) is None:
        return False
    _screens_account[signin] = _account_of(signin)
    _taking_back[signin] = time.monotonic()
    _taking_back.move_to_end(signin)
    _bound(_taking_back, signin, 256)
    return True


def _account_of(signin: str) -> str:
    """The account this sign-in belongs to: from a session it holds (a replaced screen's session is still in its table
    when :func:`replaced` runs), else as recorded, else "" (all such sign-ins share one allowance)."""
    from app import vod  # vod imports this module

    for held in (*_hls.values(), *_seats):
        if held.signin == signin and held.account:
            return held.account
    for movie in list(vod._sessions.values()):
        if movie.owner == signin and movie.account:
            return movie.account
    return _screens_account.get(signin, "")


def _bound(record: OrderedDict, signin: str, total: int) -> None:
    """PT-23: keep one of the screens records (oldest first) to SCREENS_PER_ACCOUNT entries of ``signin``'s account
    and ``total`` in all; past that, the account with the most entries gives up its oldest. Another account's entries
    go only when it holds as many as the one adding, so no account can push a family member's out."""
    def owner(key: tuple[str, str] | str) -> str:
        return _screens_account.get(key[1] if isinstance(key, tuple) else key, "")

    account = owner(signin)
    mine = [key for key in record if owner(key) == account]
    for key in mine[:-SCREENS_PER_ACCOUNT]:
        del record[key]
    while len(record) > total:
        counts: dict[str, int] = {}
        for key in record:
            counts[owner(key)] = counts.get(owner(key), 0) + 1
        most = max(counts, key=lambda a: counts[a])
        del record[next(key for key in record if owner(key) == most)]
    if len(_screens_account) > 2 * (len(_replaced) + len(_taking_back)) + 64:  # forget sign-ins in none of them
        keep = {key[1] for key in (*_replaced, *_replaced_by)} | set(_taking_back)
        for gone in [s for s in _screens_account if s not in keep]:
            del _screens_account[gone]


def _taker(pool: str, signin: str, since: float) -> str | None:
    """With a "Play here instead" tap under way for this sign-in: the sign-in that took its place in ``pool`` ("" when
    unknown), else None. Reads only: the tap is used up by the start that stops a screen for it (``replaced``).

    Day 7 review: only a tap made after the replacement it answers (``since``, when this screen was last replaced).
    A tap whose start then found room (the other screen had stopped) was never used up; when the other screen took
    this place again within TAKE_BACK_SECONDS, this player's own reconnect took it back with the old tap."""
    at = _taking_back.get(signin)
    if at is None or at <= since or time.monotonic() - at >= TAKE_BACK_SECONDS:
        return None
    return _replaced_by.get((pool, signin), "")


def stopped_headers(session_id: str) -> dict[str, str] | None:
    """Headers for a 404 about this session: X-Clearstream-Stopped when it was stopped for another (``_stopped``),
    X-Clearstream-Ended: encoder when its encoder stopped (``encoder_ended``). A header of its own: every client reads
    any X-Clearstream-Stopped as "start again at once", which at a spot where the encoder stops each time would loop.
    Day 9: X-Clearstream-Quality: auto as well when it was a ``low`` the GPU couldn't go on with (``low_ended``)."""
    why = _stopped.get(session_id)
    headers = {"X-Clearstream-Ended": "encoder"} if why == "encoder" else {"X-Clearstream-Stopped": why} if why else {}
    if low_ended(session_id):
        headers[QUALITY_HEADER] = "auto"
    return headers or None


# Day 5 (playback team, docs/IOS-PLAYBACK.md "Day 5"): an encoder that stops with an error after writing part of the
# film (ffmpeg failing at a damaged spot, killed, out of memory) ended its session there. Before, the session stayed
# up with a playlist that never grew: the player's picture froze for 16 s (sandbox, a killed conversion), then it said
# "The film stopped arriving here", or "Reconnecting…" once a 404 came, though the network was fine. Now the segments
# it wrote are still served, and its playlist, /stats and any segment it never wrote answer 404 with
# X-Clearstream-Ended: encoder (``stopped_headers``): the player plays what it has, then starts again there, and a
# second stop near the same spot is damage. Not a session we stopped (seek, close, idle, another screen: those leave
# ``_hls`` before their encoder is killed), not a conversion failure before output (422). An I/O exit before output
# also needs a fresh session because retrying the dead encoder cannot produce any bytes. Exclude a session with
# ENDLIST (the stream says where it stops, the player's early-end rule applies).
# Day-5 review: the check reads files (a worker thread); the record (``stopped``, ``_stopped``) is written on the event
# loop only (``encoder_ended``), as every other write of ``_stopped``/``_stopped_screens``.
def _encoder_failed(session: HlsSession) -> bool:
    """Blocking, and writes nothing: does this encoder failure require a fresh session?"""
    proc = session.process
    if proc.returncode is None or _hls.get(session.id) is not session:
        return False
    if session.produced() == 0:
        return _io_failure(proc.stderr_tail.encode(errors="replace"))
    return not (ended_well(proc, session.directory) or _playlist_ended(session.directory))


async def encoder_ended(session: HlsSession) -> bool:
    """Does this encoder failure require a fresh session? Recorded once, on the event loop."""
    if _stopped.get(session.id) == "encoder":
        return True
    if (session.process.returncode is None or not await asyncio.to_thread(_encoder_failed, session)
            or _hls.get(session.id) is not session):
        return False
    if _stopped.get(session.id) != "encoder":  # another request may have recorded it during the check
        stopped(session.id, "encoder")
        log.warning("hls encoder stopped; start a new session",
                    extra={"session": session.id, "code": session.process.returncode, "segments": session.produced()})
    return True


def _playlist_ended(directory: Path) -> bool:
    try:
        return b"#EXT-X-ENDLIST" in (directory / "index.m3u8").read_bytes()[-256:]
    except OSError:
        return False


def plays_elsewhere(signin: str, victim: str) -> bool:
    """Day 50 (owner log 2026-12-27 02:22Z; docs/IOS-PLAYBACK.md "Day 50: two screens"): ``signin`` still has a live
    session other than ``victim`` (event HLS or native VOD). Safari had loaded a second, hidden copy of the page, whose
    paused player held the account's second place; stopping that one for another screen recorded Safari as replaced,
    and the app said "Playback on your other screen (Safari) was stopped" while Safari played on. That screen lost
    nothing anyone watches: no replaced record and no note for it. Only a film that plays (asked for video within
    ``PLAYING_SECONDS``) counts, and never ``victim``'s own warm pair: a switch whose new session was stopped is
    replaced as on day 16 (its old film is what it leaves)."""
    from app import vod  # vod imports this module

    if not signin:
        return False
    pair = _warm_pairs.get(victim, frozenset())
    since = time.monotonic() - PLAYING_SECONDS
    playing = [(s.id, s.signin, s.last_fragment) for s in list(_hls.values())]
    playing += [(m.id, m.owner, m.last_fragment) for m in list(vod._sessions.values())]
    return any(who == signin and sid != victim and sid not in pair and victim not in _warm_pairs.get(sid, ())
               and last >= since for sid, who, last in playing)


def replaced(pool: str, signin: str, by: str) -> None:
    """``signin``'s session in ``pool`` was stopped for another screen (``by``) of its account."""
    if signin and signin != by:
        _screens_account[signin] = _account_of(signin)  # PT-23: each account's entries are bounded on their own
        _replaced[(pool, signin)] = time.monotonic()
        _replaced.move_to_end((pool, signin))
        _bound(_replaced, signin, 1024)
        # Day 7: who took it (its card names that screen), and ``by`` plays here now: no longer a replaced screen,
        # and a "Play here instead" tap of its is used up.
        _replaced_by[(pool, signin)] = by
        _replaced_by.move_to_end((pool, signin))
        _bound(_replaced_by, signin, 1024)
        _replaced.pop((pool, by), None)
        _replaced_by.pop((pool, by), None)
        _taking_back.pop(by, None)


# The web player shows a 4xx detail as it is only up to 240 characters (app.js friendlyError), else a generic line
# ("That changed in the meantime…", seen in the day-3 sandbox run): every text here stays within TEXT_MAX.
TEXT_MAX = 240


def _limit_text(pool: str, others: int) -> str:
    screens = "another screen" if others == 1 else f"{others} other screens"
    # A tab closed without stopping its film holds its place until the server notices: event HLS after
    # HLS_IDLE_SECONDS (75 s), native VOD after vod.IDLE_SECONDS (parked, 75 s since day 9; 180 s before), a progressive
    # stream at once. Both within a minute and a half now; the words below keep their wider range (still true).
    freed = " A screen closed without stopping frees its place within about 1–3 minutes."
    # Only a screen that was replaced is refused (account_room), so it says what happened here too (day 3, U3).
    then = f" Playback here stopped when {'it' if others == 1 else 'one of them'} started; stop one to watch here."
    if pool == "encode":
        return f"Your account has films converting for {screens}, as many as one account can at once.{then}{freed}"
    return f"Your account is already playing on {screens}, as many as one account can at once.{then}{freed}"


def _share_text(kept: int) -> str:
    """A screen whose re-encode another account took (``_make_room``), asking again while its account still has
    ``kept`` converted on its other screens and the server is full."""
    total = max_hls_encodes()
    others, which = ("the one on its other screen", "that") if kept == 1 else (f"the {kept} on its other screens",
                                                                              "one of them")
    return (f"Your library converts {total} films at once, and another account needed one, so the film converting here "
            f"was stopped. Your account keeps {others}. Stop {which} to watch here, or try again when another film "
            f"stops converting.")


def clear_hls_cache(root: Path) -> None:
    """Remove segment directories left behind by a previous process."""
    if root.is_dir():
        for child in root.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)


def _seek_start(path: Path | str, start: float) -> float:
    """Find the keyframe retained by input seeking for the player's absolute timeline."""
    if start <= 0:
        return 0.0
    try:
        out = subprocess.run(  # noqa: S603 - fixed argv, confined media path
            [shutil.which("ffprobe") or "ffprobe", "-v", "error", *input_protocols(path), "-select_streams", "v:0",
             "-read_intervals", f"{start:.3f}%+#1", "-show_packets", "-show_entries", "packet=pts_time,flags",
             "-of", "json", str(path)], capture_output=True, timeout=5, check=True,
        )
        packet = json.loads(out.stdout)["packets"][0]
        value = float(packet["pts_time"])
        if "K" in packet.get("flags", "") and 0 <= value <= start:
            return value
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, IndexError):
        log.warning("Could not resolve playback keyframe", extra={"path": str(path)[-80:]})
    return start


def is_ghost(
    *,
    account: str,
    signin: str,
    media_id: int | None,
    client_id: str,
    session_account: str,
    session_signin: str,
    session_media_id: int | None,
    session_client_id: str,
) -> bool:
    """Whether an existing session belongs to this same caller and should be superseded on a non-warm start.

    - Same ``(account, signin)`` is always required so another account or sign-in is never touched.
    - With ``client_id`` (sanitized ``X-Clearstream-Client-Id``): matches any session of this
      ``(account, signin, client_id)``, even for a different film (force-quit + reopen on another movie).
      Distinct ``client_id`` values under one sign-in stay isolated for multi-device/multi-tab playback.
    - Without ``client_id`` (older clients/tests): matches the same ``(account, signin, media_id)`` when
      ``media_id`` is known and the existing session also carries no ``client_id``.
    """
    if not (account and signin) or session_account != account or session_signin != signin:
        return False
    if client_id:
        return session_client_id == client_id
    return media_id is not None and session_media_id == media_id and not session_client_id


class StaleStart(AccountLimit):
    """#185 r2: a newer start from this same screen came in while this one was still under way (``fence_start``)."""


# #185 r2 (docs/STREAMING.md "#185: a TV's leftover stream"): per screen ``(account, sign-in, client id)``, the newest
# start's number (``X-Clearstream-Start``, rising per screen) and when it came. A TV's film A that the viewer left with
# Back while its slow start ran, then film B: A could finish last and supersede B through the shared client id, and the
# TV's stale-answer DELETE then ended A too: neither played. Now A, older than B, is refused (``StaleStart``) instead.
_newest_start: OrderedDict[tuple[str, str, str], tuple[int, float]] = OrderedDict()
NEWEST_START_KEPT = 512  # screens remembered
NEWEST_START_SECONDS = 120.0  # longer than any start runs; a screen whose clock went back is fenced at most this long


def note_start(account: str, signin: str, client_id: str, number: int) -> None:
    """A start from this screen came in with ``number`` (#185 r2). Without a client id or number nothing is noted."""
    if not (account and signin and client_id and number):
        return
    key = (account, signin, client_id)
    kept = _newest_start.get(key)
    now = time.monotonic()
    if kept is None or number > kept[0] or now - kept[1] > NEWEST_START_SECONDS:
        _newest_start[key] = (number, now)
    _newest_start.move_to_end(key)
    while len(_newest_start) > NEWEST_START_KEPT:
        _newest_start.popitem(last=False)


def fence_start(account: str, signin: str, client_id: str, number: int) -> None:
    """Raises ``StaleStart`` when this screen asked for a newer start than ``number`` since (#185 r2)."""
    if not (client_id and number):
        return
    kept = _newest_start.get((account, signin, client_id))
    if kept is not None and kept[0] > number and time.monotonic() - kept[1] <= NEWEST_START_SECONDS:
        raise StaleStart("This screen asked for another film since.")


def _ghost_hls(account: str, signin: str, media_id: int | None, client_id: str,
               keep: Collection[str] = (), number: int = 0) -> set[str]:
    """Running event-HLS sessions owned by this same caller to supersede on a non-warm start. Raises ``StaleStart``
    (``fence_start``) when a newer start from this same screen came in: an older start never supersedes a newer."""
    fence_start(account, signin, client_id, number)
    return {
        s.id for s in _hls.values()
        if s.id not in keep and is_ghost(
            account=account, signin=signin, media_id=media_id, client_id=client_id,
            session_account=s.account, session_signin=s.signin,
            session_media_id=s.media_id, session_client_id=s.client_id,
        )
    }


async def start_hls(path: Path, info: dict[str, Any], start: float, audio_index: int, root: Path,
                    media_id: int, source: str | None = None,
                    keyframe: tuple[float, float] | None = None, account: str = "", signin: str = "",
                    warm: bool = False, client_id: str = "", fast_start: bool = False, number: int = 0) -> HlsSession:
    """``source``: read a still-downloading file through the partial-file gate URL instead of ``path``.

    ``account``/``signin``: who asks (the username, the sha256 of the sign-in token), for the per-account shares
    (``account_room``); a session of that account may be stopped to make room for this one.

    ``warm`` (day 14): the screen's seamless quality switch, which plays its own session of this film on while this
    one starts. That session is left out of the account's count and never stopped here (``warm_keep``); it ends at
    the switch, or WARM_KEEP_SECONDS after this start if it is still there. When the server can't hold both, the
    start goes on as without ``warm``.

    ``keyframe``: copied video only, ``(seek, at)`` from the film's stored keyframe index (``vod.keyframe_before``):
    reading from ``seek`` starts the copy at the keyframe ``at``, so no ffprobe lookup runs before Play. Without
    it the lookup runs alongside the encoder's start instead of before it (it took 1.4-9.6 s on the library disk)."""
    from app import vod  # vod imports this module

    copy = bool(info["copy_video"])
    seek_from = keyframe[0] if copy and keyframe else start
    lookup = (asyncio.create_task(jobs.probe(_seek_start, source or path, start))
              if copy and not keyframe and start > 0 else None)
    session_id = secrets.token_hex(12)
    others: list[tuple[str, str]] = []  # other screens of this account stopped for this one (day 3, U3)
    keep = warm_keep(account, signin, media_id) if warm else set()  # day 14: the session a warm switch plays on
    directory: Path | None = None
    proc: gpu.Encoder | None = None
    deferred_hls_ghosts: set[str] = set()
    deferred_vod_ghosts: set[str] = set()
    try:
        await asyncio.to_thread(root.mkdir, parents=True, exist_ok=True)
        # Check and reserve in one step (no await between them): two Plays at once both passed the check before
        # either registered and together went over the encode cap. The account's own share first (PT-3).
        while True:
            hls_ghosts = set() if warm else _ghost_hls(account, signin, media_id, client_id, keep, number)
            vod_ghosts = set() if warm or not client_id else vod._ghost_sessions(account, signin, media_id, client_id)
            pre_gone = hls_ghosts | vod_ghosts
            try:
                # A dry run first (review, day 3): a third screen's start stopped one of the account's own and then
                # found the server full anyway (503), so the film stopped for nothing. Refused here, nobody is stopped.
                gone = _room_check(account, signin, encode=not copy, keep=keep, optional=optional_low(info),
                                   pre_gone=pre_gone)
                if keep and _others_in(gone, account):
                    # Day-14 review P3: a warm start on a full server stopped another account's session so this screen
                    # could keep its own old one for WARM_KEEP_SECONDS. Without warm its own goes and the other plays.
                    raise TranscodeBusy("A warm switch never stops another account's session")
                if keep and _screens_in(gone, account, signin) and _spares_screens(account, signin, encode=not copy):
                    # Day 16 (PT-53): nor another screen's of this account (a TV mid-switch: its new session) when
                    # the same start without warm would leave that screen alone. This screen's own session goes.
                    raise TranscodeBusy("A warm switch never stops another screen's session")
                # Day-10 review: the last-slot rule below in the dry run too. Checked only after the stops, a ``low``
                # another start had got ahead of stopped an idle encode (another account's, or one of this account's
                # screens) and was then refused anyway: stopped for nothing, as on day 3.
                if optional_low(info) and not leaves_encode_slot(gone | (_own_sessions(account, signin) - keep)):
                    raise NoFreeGpu(LOW_KEPT)
            except (TranscodeBusy, AccountLimit, NoFreeGpu):
                if not keep:
                    raise
                keep = set()  # day 14: the server can't hold both: this screen's own session goes, as without warm
                continue
            # Only stop ghosts up front when their slots/GPU are actually needed to make room; otherwise defer until
            # Conversion.start() succeeds so a failed start (e.g. only_low NoFreeGpu) leaves the live session untouched.
            need_ghost_room = False
            if pre_gone:
                try:
                    plain_gone = _room_check(account, signin, encode=not copy, keep=keep, optional=optional_low(info))
                    need_ghost_room = bool(plain_gone) or (
                        optional_low(info) and not leaves_encode_slot(plain_gone)
                    )
                except (TranscodeBusy, AccountLimit):
                    need_ghost_room = True
                if not need_ghost_room and not copy:
                    gstat = gpu.status()
                    if gstat["encode"] and gstat["active"] >= gstat["max_sessions"]:
                        need_ghost_room = any(
                            (s := _hls.get(sid)) is not None and s.encoding for sid in hls_ghosts
                        ) or any(
                            (h := _gpu_holds.get(sid)) is not None and h.live for sid in vod_ghosts
                        )
            if need_ghost_room:
                deferred_hls_ghosts, deferred_vod_ghosts = set(), set()
                for gid in list(hls_ghosts):
                    if gid in _hls:
                        log.info("hls ghost session superseded by same caller", extra={"session": gid})
                        await stop_hls(gid)
                for gid in list(vod_ghosts):
                    if gid in vod._sessions:
                        log.info("native ghost session superseded by same caller", extra={"session": gid})
                        await vod.stop(gid)
            else:
                deferred_hls_ghosts, deferred_vod_ghosts = hls_ghosts, vod_ghosts
            others += await _make_account_room(account, signin, encode=not copy, keep=keep)
            if keep:
                # Day 17 (PT-58): a warm start stops one of its account's per pass; while the account is still over,
                # the next pass's dry run decides what goes next. ``_make_room`` before it counted the session that
                # pass gives up, and stopped another account's idle film for a place the account then left free.
                try:
                    over = _account_victim(account, signin, encode=not copy, keep=keep) is not None
                except (TranscodeBusy, AccountLimit):
                    over = True
                if over:
                    continue
            await _make_room(encode=not copy, account=account, signin=signin, optional=optional_low(info))
            if _account_victim(account, signin, encode=not copy, keep=keep) is None:
                break  # still so: nothing was awaited since (another start of this account may have got in before)
        # Day 10: an optional low (GPU_ONLY: the copy would play) never takes the last encode slot. ``low_refused``
        # checked before the awaits above; this is the same check in the step that takes the slot. Day 18: CPU_LOW too.
        if optional_low(info) and not leaves_encode_slot(_own_sessions(account, signin) - keep):
            raise NoFreeGpu(LOW_KEPT)
        _starting[session_id] = not copy
        _starting_by[session_id] = (account, signin)
        if keep:
            _warm_starting[session_id] = (signin, frozenset(keep))  # day 16: one place of this screen meanwhile
        directory = root / session_id
        await asyncio.to_thread(directory.mkdir)
        await ensure_segment_options_flag()

        probe_state = {"full": False, "used_fast": False}
        start_marks = {FAST_START: True} if fast_start else {}

        def build(encoder: str, stage: str = AUDIO_STAGES[0]) -> list[str]:
            # The first stage is the plain call (the conversion as it runs on a healthy file).
            probe_mark = {FULL_PROBE: True} if probe_state["full"] else {FAST_PROBE: True}
            plan_info = info | start_marks | probe_mark
            built = hls_args(source or path, plan_info, seek_from, audio_index, directory, encoder=encoder,
                             **({"audio_stage": stage} if stage != AUDIO_STAGES[0] else {}))
            probe_state["used_fast"] = "-probesize" in built
            return built

        def retry_full_probe() -> bool:
            if probe_state["full"] or not probe_state["used_fast"]:
                return False
            probe_state["full"] = True
            return True

        def produced() -> bool:
            return any(directory.glob("seg*.m4s"))

        stages = audio_stages(info)
        # Its sound is checked before the first playlist (day 5, U5-2), when there is a stage to move to.
        sound = SoundCheck(str(source or path), info, audio_index, seek_from, directory, partial=source is not None) \
            if len(stages) > 1 and info.get("audio") else None
        chain = await encoders(info, path)
        try:
            proc = await Conversion(chain, build, produced, label=path.name, stages=stages, sound=sound,
                                    gpu_out=(lambda: low_failed(path)) if info.get(GPU_ONLY) else None,
                                    picture_out=lambda: mark_cuda_lost(path),
                                    gpu_lost_out=lambda named: mark_gpu_lost(path, named),
                                    on_full_probe=retry_full_probe).start()
        except NoFreeGpu:
            log.info("low start found no GPU session free; refused", extra={"session": session_id, "path": path.name})
            raise
        actual_start = keyframe[1] if copy and keyframe else (await lookup if lookup else max(0.0, start))
        for gid in list(deferred_hls_ghosts):
            if gid in _hls:
                log.info("hls ghost session superseded by same caller", extra={"session": gid})
                await stop_hls(gid)
        for gid in list(deferred_vod_ghosts):
            if gid in vod._sessions:
                log.info("native ghost session superseded by same caller", extra={"session": gid})
                await vod.stop(gid)
    except BaseException:
        if proc is not None:
            proc.kill()
            with contextlib.suppress(BaseException):
                await _wait_process(proc)
        if directory is not None:
            with contextlib.suppress(BaseException):
                await asyncio.shield(asyncio.to_thread(shutil.rmtree, directory, True))
        raise
    finally:
        _starting.pop(session_id, None)
        _starting_by.pop(session_id, None)
        _warm_starting.pop(session_id, None)
        if lookup is not None:
            if not lookup.done():
                lookup.cancel()
            with contextlib.suppress(BaseException):
                await lookup
    session = HlsSession(session_id, media_id, directory, proc, start=actual_start, encoding=not copy,
                         target=start, account=account, signin=signin, client_id=client_id,
                         replaced=others, quality=quality(info), optional=optional_low(info),
                         fast_start=fast_start)
    if info.get(CPU_LOW):
        # Day 19: timed while it runs (``_monitor_hls``). Day-19 review: a still-downloading file (``source``, the
        # partial gate) waits for its pieces, which is no sign of a slow processor: it never steps down.
        session.pace = CpuPace(session_id, info, proc, gated=source is not None)
    session.monitor = asyncio.create_task(_monitor_hls(session, path.name))
    _hls[session_id] = session
    if keep:
        end_kept(keep, session_id, hls_heard, stop_hls)  # day 14: at the switch, or after the bound
        warm_paired(keep, session_id)  # day 16: another screen's start counts the pair as this screen's one place
    global _hls_reaper
    if _hls_reaper is None or _hls_reaper.done():
        _hls_reaper = asyncio.create_task(_reap_hls())
    log.info("hls session started", extra={"session": session_id, "path": path.name, "start": start,
                                           "copy_video": info["copy_video"], "encoder": proc.encoder,
                                           "quality": session.quality})
    return session


def low_not_lower(info: dict[str, Any], size: int | None, step: str = "low") -> bool:
    """Day 11 follow-up (U11-3): would ``low`` of this film fail to be clearly smaller than the copy it replaces? Its
    most (LOW_MOST_BPS) above LOW_MARGIN of the file's own rate (``size`` bytes over the duration). Only for a film
    ``auto`` copies: one ``auto`` converts plays the converter's output, whose rate the file's doesn't tell (a
    1.5 Mbit/s HEVC film can convert to several Mbit/s of H.264). False when the size or duration is unknown, or the
    rate is too small to be true (LOW_RATE_FLOOR_BPS): today's answer then decides.

    Day 17 (docs/STREAMING.md "Day 17: server", item 3): a film ``auto`` converts is judged by ``rates`` instead (the
    converter's caps, from the source's rate): ``low`` carrying LOW_SAME of ``auto`` or more is not lower. ``low`` never
    scales up, so at or under 854x480 it was the same picture under the same cap (the kit's 360p HEVC film: 1.13
    against 1.2 Mbit/s), and a step down cost a switch's break for nothing. LOW_SAME is the player's own (app.js
    ``lowSame``), so the server's "not lower" and the player's skipped step-down agree. False when either rate is
    unknown (no source rate: today's answer then decides).

    #256: ``step`` "720" or "1080" the same way, by that step's numbers (``step_rates``, ``step_most``): a copy that
    already carries less than the step would plays as it is."""
    if not info.get("video"):
        return False
    if not info.get("copy_video"):
        auto = rates(info)["auto"]
        mine = rates(info)["low"] if step == "low" else step_rates(info)[step]
        return bool(auto and mine) and mine >= LOW_SAME * auto
    duration = _float(info.get("duration"))
    if not size or size <= 0 or not duration:
        return False
    rate = size * 8 / duration
    return rate >= LOW_RATE_FLOOR_BPS and LOW_MARGIN * rate < (LOW_MOST_BPS if step == "low" else step_most(step))


def uplink_used(gone: Collection[str] = ()) -> int:
    """#256: what the 720/1080 steps watched now may carry on the house's upload, bit/s: each one's most
    (``step_most``) while its player asked for a fragment in the last PLAYING_SECONDS, converting or already
    converted (its fragments still cross the upload). ``gone``: sessions left out (this screen's own, which its new
    start replaces)."""
    from app import vod  # vod imports this module

    now = time.monotonic()
    event = sum(step_most(s.quality) for s in list(_hls.values())
                if s.id not in gone and s.quality in AWAY_STEPS and s.last_fragment >= now - PLAYING_SECONDS)
    native = sum(step_most(quality(m.info)) for m in list(vod._sessions.values())
                 if m.id not in gone and quality(m.info) in AWAY_STEPS
                 and m.last_fragment >= now - vod.PLAYING_SECONDS)
    return event + native


def step_uplink() -> int:
    """STEP_UPLINK_BPS, or CLEARSTREAM_STEP_UPLINK_BPS (bit/s) for another house's line."""
    raw = os.environ.get("CLEARSTREAM_STEP_UPLINK_BPS", "")
    return int(raw) if raw.isdigit() and int(raw) > 0 else STEP_UPLINK_BPS


def uplink_left(step: str, gone: Collection[str] = ()) -> bool:
    """#256: does one more ``step`` fit the house's upload beside the steps already playing (``uplink_used``)?"""
    return step not in AWAY_STEPS or uplink_used(gone) + step_most(step) <= step_uplink()


def low_refused(info: dict[str, Any], *, account: str = "", signin: str = "", event: bool = True,
                path: Path | str | None = None, size: int | None = None, step: str = "low") -> str | None:
    """Why this film can't have the ``low`` rendition now (``LOW_BUSY``, ``LOW_KEPT``, ``LOW_NO_GPU``,
    ``LOW_NO_PICTURE``, ``LOW_NO_VOD``, ``LOW_GPU_FAILED``), or None when it can (day 8, docs/STREAMING.md "Day 8:
    server"). A film ``auto`` already converts always can: it holds the same slot and costs less (on the CPU too: 30 s
    of 1080p in 48.8 s against 110.9 s). For one ``auto`` would copy, ``low`` is a new re-encode, so it must never
    cost anyone their film: refused without a free GPU session (libx264 ran even ``low`` of 1080p slower than real
    time on the loaded host, where the copy plays as it is), or, on event HLS (``event``), when the encode slot could
    only be freed by stopping another screen's film. For ``LOW_FAILED_SECONDS`` after the GPU couldn't convert this
    film (``path``), day-8 review. Day 9: native VOD (``event`` False) gets it too. Its session holds a GPU session
    for its life (``hold_encode``), so its seeks' runs need no check of their own. It is refused when the server's
    re-encodes are all in use (``encodes_in_use``): it never stops another film to get one. ``LOW_NO_VOD`` is no
    longer answered. Day 10: and ``LOW_KEPT`` when it would take the last encode slot (``leaves_encode_slot``). Day 11
    follow-up: ``LOW_NOT_LOWER`` when it wouldn't be clearly smaller than the copy (``low_not_lower``, ``size``: the
    file's bytes), whatever the converters; it decides before them, as it never changes for this film. Day 12: the GPU
    reason is one of three (LOW_GPU_BUSY, LOW_GPU_OFF, LOW_NO_GPU; see LOW_GPU_BUSY). Day 12 follow-up:
    ``LOW_GPU_SIZE`` when NVENC can't take its picture (``gpu_sizes`` of the ``low`` plan): ``encoders`` would leave it
    none. After LOW_NO_GPU (a NAS without a GPU says that), before the reasons that may change. Day 17: a film auto
    converts gets ``LOW_NOT_LOWER`` too when ``low`` wouldn't carry clearly less (``low_not_lower`` by ``rates``).
    Day 18: on a NAS without a GPU, event HLS's ``low`` of a copy whose picture fits ``cpu_low_fits`` is given on the
    CPU, or ``LOW_CPU_BUSY`` without a free core (``cpu_free``); other copies keep ``LOW_NO_GPU``. Day 19: native VOD's
    too, and ``LOW_CPU_BUSY`` without the cores the picture needs or after one this size fell behind (``cpu_slow``).
    #229: up to 4K at 30 frames/s fits; a picture above 1080p at 30 (``cpu_low_big``) also says ``LOW_CPU_BUSY`` while
    another screen's big CPU low runs or is held (``big_cpu_low_running``): one at a time.

    #256: ``step`` "720" or "1080" (docs/GPU-ENCODING.md "Quality steps for away from home") is judged the same way by
    its own plan (``step_plan``: box, ceiling, CPU cost). The house's upload is ``step_refused``'s: never a reason to
    send the original instead."""
    plan = step_plan(step)
    own = _own_sessions(account, signin) | (set() if event else _own_holds(account, signin))
    if not info.get("copy_video"):
        return LOW_NOT_LOWER if low_not_lower(info, size, step) else None
    if not info.get("video"):
        return LOW_NO_PICTURE
    if low_not_lower(info, size, step):
        return LOW_NOT_LOWER
    failed_at = _low_failed.get(str(path)) if path is not None else None
    if failed_at is not None and time.monotonic() - failed_at < LOW_FAILED_SECONDS:
        return LOW_GPU_FAILED
    found = gpu.status()
    now = time.monotonic()
    reclaimable_gpu = len(_parked_gpu_encodes(now))
    if not found["encode"] and gpu_absent():
        # Day 18: event /hls of a picture the CPU can take runs it there (``low_plan``'s CPU_LOW) while a core is free;
        # the slot rules below still hold. Bigger pictures: no GPU, as before. Day 19: native VOD too (its session
        # holds a ``CpuHold``), with the cores this picture needs, and not while one this size fell behind lately.
        if not cpu_low_fits(info | plan):
            return LOW_NO_GPU
        if cpu_slow(info | plan) or not cpu_free(info | plan):
            return LOW_CPU_BUSY
        # #229: a 4K picture's CPU ``low`` (``cpu_low_big``) one at a time; this screen's own runs and holds don't
        # count (its new start replaces them).
        if cpu_low_big(info) and big_cpu_low_running(own):
            return LOW_CPU_BUSY
    elif not gpu_sizes(info | plan)[1]:
        return LOW_GPU_SIZE
    elif not found["encode"]:  # day 12: switched off / being checked for now
        return LOW_GPU_OFF
    elif found["active"] - reclaimable_gpu >= found["max_sessions"]:
        return LOW_GPU_BUSY  # day 12: every GPU session in use (was LOW_NO_GPU too)
    # Day 10: never the last encode slot (``leaves_encode_slot``). On event HLS this screen's own sessions don't
    # count, as in ``encode_fits``: its new start replaces them. Day 19 (server 2): nor, on native VOD, this screen's
    # own held ``low``: its next ``low`` takes that slot over (``vod._start``). It heard ``kept`` on a 2-slot NAS.
    parked_ids = {s.id for s in _parked_event_encodes(now)}
    mine = _own_sessions(account, signin) if event else (_own_holds(account, signin) | _own_sessions(account, signin))
    freeable = mine | parked_ids
    if not (encode_fits(account, signin) if event else encodes_in_use(freeable) < max_hls_encodes()):
        return LOW_BUSY
    if not leaves_encode_slot(freeable):
        return LOW_KEPT
    return None


def step_refused(info: dict[str, Any], *, step: str, account: str = "", signin: str = "", event: bool = True,
                 path: Path | str | None = None, size: int | None = None) -> tuple[str, str | None]:
    """#256 r1: what plays for the quality asked (``step``), and why not that one: ``(played, reason)``, ``played``
    the asked quality (reason None), "720" for a 1080 that can't be given, or "auto" (``low_refused``'s reason).

    A refused step never yields more than asked: ``auto`` away from home is often the original copied as it is (an
    H.264 1080p file at its own 8-15 Mbit/s, a 4K HEVC copy at 40-60), more than 1080's 6.4. So 1080 over the house's
    upload share (``uplink_left``) plays 720 (LOW_UPLINK), and 1080 refused otherwise plays 720 too (LOW_STEP_DOWN).
    720 is never refused for the upload: it is the least a screen away can get but ``low``. It plays ``auto`` only when
    ``low_refused`` says so (the converter, processor or graphics can't keep up, each with its own code, or the
    original is already about as small)."""
    kw = {"account": account, "signin": signin, "event": event, "path": path, "size": size}
    if step == "1080":
        own = _own_sessions(account, signin) | (set() if event else _own_holds(account, signin))
        why = low_refused(info, step="1080", **kw) if uplink_left("1080", own) else LOW_UPLINK
        if why is None:
            return "1080", None
        down = low_refused(info, step="720", **kw)
        return ("720", why if why == LOW_UPLINK else LOW_STEP_DOWN) if down is None else ("auto", down)
    why = low_refused(info, step=step, **kw)
    return (step, None) if why is None else ("auto", why)


def encode_fits(account: str, signin: str) -> bool:
    """Could one more event re-encode start for this screen without stopping another screen's film? This screen's own
    sessions don't count (its new start replaces them); idle sessions may still be stopped, as for any start. Within
    the account's re-encodes (``account_encodes``) and the server's (``_room_victim``, without a share victim)."""
    gone = {s.id for s in _hls.values() if signin and s.account == account and s.signin == signin}
    if account:
        mine = sum(1 for s in _hls.values() if s.account == account and s.encoding and s.id not in gone)
        mine += sum(1 for sid, (who, _by) in _starting_by.items() if who == account and _starting.get(sid))
        if mine >= account_encodes():
            return False
    try:
        while (victim := _room_victim(encode=True, account=account, signin=signin, gone=gone,
                                      optional=True)) is not None:  # day 19: a low never steps another down
            if victim[1]:  # another account's re-encode, stopped for its share
                return False
            gone.add(victim[0].id)
    except (TranscodeBusy, AccountLimit):
        return False
    return True


def _account_victim(account: str, signin: str, *, encode: bool, gone: Collection[str] = (),
                    keep: Collection[str] = ()) -> tuple[str, HlsSession] | None:
    """(pool, session) this account must give up for one more event session (``account_room``), or None. ``gone``:
    sessions taken as stopped already (``_room_check``'s dry run). ``keep``: this screen's own sessions a warm switch
    plays on while it starts (day 14, ``warm_keep``): neither counted nor stopped."""
    for pool, cap, counts in (("hls", ACCOUNT_STREAMS, True), ("encode", account_encodes(), encode)):
        if not counts:
            continue
        starting = [by for sid, (who, by) in _starting_by.items()
                    if who == account and (pool == "hls" or _starting.get(sid))]
        victim = account_room(pool, account, signin, _pool_held(account, pool, gone, keep), cap, len(starting),
                              starting, keeping=any((s := _hls.get(sid)) is not None and sid not in gone
                                          and (pool == "hls" or s.encoding) for sid in keep))
        if victim is not None:
            return pool, _hls[victim]
    return None


def _pool_held(account: str, pool: str, gone: Collection[str] = (), keep: Collection[str] = ()) -> list[Held]:
    """This account's event sessions in ``pool`` ("hls": all, "encode": re-encodes) as ``account_room``'s ``held``,
    but those in ``gone`` or ``keep`` (as for ``_account_victim``)."""
    return [(s.id, s.signin, s.last_fragment, s.created) for s in _hls.values() if s.account == account
            and (pool == "hls" or s.encoding) and s.id not in gone and s.id not in keep]


async def _make_account_room(account: str, signin: str, *, encode: bool,
                             keep: Collection[str] = ()) -> list[tuple[str, str]]:
    """Stops what this account must give up for one more event session; returns the other screens' (pool, sign-in).
    ``keep``: as for ``_account_victim``; with one, at most one session is stopped per call (day 17, PT-58)."""
    others = []
    while (victim := _account_victim(account, signin, encode=encode, keep=keep)) is not None:
        pool, session = victim
        # Day 16: that screen's film plays on; only when its pool's ``_spares`` gave it up (day-16 review).
        spare = session.signin != signin and warm_spare(session.id, _pool_held(account, pool, keep=keep), signin)
        spare = spare or plays_elsewhere(session.signin, session.id)  # day 50: that screen plays on
        if not spare:
            replaced(pool, session.signin, signin)
        if session.signin != signin:
            # A spare: its screen's switch loads again at once (app.js stoppedBy). A screen's own film waits for a
            # Play there (app.js takenOver, docs/IOS-PLAYBACK.md "Newest press wins"): the newest press wins.
            stopped(session.id, "account")
            if not spare:
                others.append((pool, session.signin))
        log.info("hls session replaced by another of its account's", extra={"session": session.id, "pool": pool})
        await stop_hls(session.id)
        if keep:
            # Day 17 (PT-58): one at a time for a warm start. Another screen's warm start can get in during that
            # await (it isn't counted: this start registers only once its room is made); the next pick is then made
            # by ``start_hls``'s loop, after its dry run and the day-16 guards ("never another screen's session").
            break
    return others


def _vod_gpu_run(movie: Any) -> bool:
    """Day 11 (PT-37): is this native VOD session's run converting on the GPU now (a claim of its own, not a hold)?"""
    run = movie.run
    return (run is not None and not run.copy and run.proc.returncode is None
            and getattr(run.proc, "encoder", gpu.CPU) in gpu.GPU_ENCODERS)


def _encodes_by_account(gone: Collection[str] = ()) -> dict[str, int]:
    """Re-encodes per account, running and starting (but those in ``gone``). Day 11 (PT-37): native VOD too, so an
    account can't pass its share by mixing kinds. A ``low`` holding a GPU session (``_gpu_holds``, counted in
    ``encodes_in_use``) counts, and so does a converting session whose run has a GPU session of its own (not in
    ``encodes_in_use``: it never fills the server, but it is the account's GPU all the same)."""
    from app import vod  # vod imports this module

    counts: dict[str, int] = {}
    for s in _hls.values():
        if s.encoding and s.id not in gone:
            counts[s.account] = counts.get(s.account, 0) + 1
    for sid, (who, _by) in _starting_by.items():
        if _starting.get(sid):
            counts[who] = counts.get(who, 0) + 1
    for movie in list(vod._sessions.values()):
        held = _gpu_holds.get(movie.id)
        if movie.id not in gone and ((held is not None and held.live) or _vod_gpu_run(movie)):
            counts[movie.account] = counts.get(movie.account, 0) + 1
    for seat in list(_seats):  # day 11: a progressive conversion on the GPU, as a native-VOD GPU run (``_stream``)
        if seat.encoder in gpu.GPU_ENCODERS and seat.proc is not None and seat.proc.returncode is None:
            counts[seat.account] = counts.get(seat.account, 0) + 1
    return counts


def _share_victim(account: str, gone: Collection[str] = (), *, take_lows: bool = True) -> Any:
    """A re-encode to stop so ``account``, below its share (``encode_share``), gets a slot on a full server: one of an
    account holding more than its share (idle first, else the one that started first: ``choose_victim``), or None.

    Day 11 (PT-37): a native VOD ``low`` holding a GPU session (a ``vod.VodSession``) goes first, watched or not: it
    is optional, and its film plays on as the copy, where a stopped required re-encode leaves its screen with nothing
    (``_make_room`` stops it and records why, ``low_parked``). Before, only event re-encodes were counted and taken,
    so two ``low`` holds and two forced re-encodes of one account kept every slot (4 of 4, 2 counted).

    Day 11 review: ``take_lows`` False when what is short is an event-HLS place (``MAX_HLS_SESSIONS``), not an encode
    slot: a native ``low`` holds no place in ``_hls``, so stopping it freed nothing there, and the dry run stopped
    every ``low`` of the account before the re-encode that frees the place (or 503 once that left it within its
    share)."""
    from app import vod  # vod imports this module

    if not account:
        return None
    share, counts = encode_share(), _encodes_by_account(gone)
    if counts.get(account, 0) >= share:
        return None

    def over(who: str) -> bool:
        return bool(who) and who != account and counts.get(who, 0) > share

    lows = [m for m in list(vod._sessions.values()) if take_lows and m.id not in gone and over(m.account)
            and (held := _gpu_holds.get(m.id)) is not None and held.live]
    if lows:
        return vod._sessions[choose_victim([(m.id, m.owner, m.last_fragment, m.created) for m in lows],
                                           vod.PLAYING_SECONDS)]
    events = [s for s in _hls.values() if s.encoding and over(s.account) and s.id not in gone]
    if not events:
        return None
    return _hls[choose_victim([(s.id, s.signin, s.last_fragment, s.created) for s in events], PLAYING_SECONDS)]


# Day 19 (PT-64, docs/STREAMING.md "Day 19: server 2"): an optional ``low`` (its film plays as the copy) that started
# while a slot was free kept it while watched. With every other slot taken by films that need converting, a third
# account's such film was refused (503): nobody past their share, nothing idle. Such a start now steps one watched
# optional ``low`` down to the copy first (``_room_victim``'s LOW_STEP, ``_step_down``), with day 9's answer: its
# player hears X-Clearstream-Quality: auto and goes on with the film's own quality at the same spot ("Your NAS stopped
# preparing the lower quality at …"). Never for another optional ``low``: that would only trade one for the other.
LOW_STEP = "low"


def _low_victim(gone: Collection[str] = ()) -> Any:
    """A watched optional ``low`` to step down for a required re-encode (idle and paused ones went first): an event
    session marked ``optional``, or a native VOD session holding an encode slot (each is an optional ``low``). The
    least recently played of them, else the one that started first (``choose_victim``); None when there is none."""
    from app import vod  # vod imports this module

    lows = [(s.id, s.signin, s.last_fragment, s.created) for s in list(_hls.values())
            if s.optional and s.encoding and s.id not in gone]
    lows += [(m.id, m.owner, m.last_fragment, m.created) for m in list(vod._sessions.values())
             if m.id not in gone and (held := _gpu_holds.get(m.id)) is not None and held.live]
    if not lows:
        return None
    picked = choose_victim(lows, PLAYING_SECONDS)
    return _hls.get(picked) or vod._sessions[picked]


async def _step_down(victim: Any, taker: str) -> None:
    """Day 19 (PT-64): end this watched optional ``low`` for ``taker``'s required re-encode. Its answers then say
    X-Clearstream-Quality: auto (``low_ended``; an event session also X-Clearstream-Ended: encoder, as
    ``cpu_step_down``'s), and its screen's next ``low`` of the film hears LOW_PARKED while ``taker`` converts."""
    from app import vod  # vod imports this module

    if isinstance(victim, HlsSession):
        low_parked(victim.signin, taker, victim.media_id)
        mark_low_ended(victim.id)
        stopped(victim.id, "encoder")
        log.info("optional low stepped down to the copy for a required re-encode", extra={"session": victim.id})
        await stop_hls(victim.id)
        return
    low_parked(victim.owner, taker, victim.media_id)
    log.info("native optional low stepped down to the copy for a required re-encode", extra={"session": victim.id})
    vod.step_down(victim.id)


def _room_victim(*, encode: bool, account: str, signin: str, gone: Collection[str] = (),
                 optional: bool = False) -> tuple[Any, bool | str] | None:
    """The next session ``_make_room`` stops, and whether it goes for another account's share (else it is idle), or
    None when there is room; raises when there is none to be made. ``gone``: sessions taken as stopped already.
    Mostly an HlsSession; day 9 review: or a native VOD ``low`` session (a ``vod.VodSession``), parked instead. Day 11
    (PT-37): or a watched one of an account over its share (``_share_victim``), stopped. Day 19 (PT-64): or, for a
    required re-encode (not ``optional``: a start of an optional ``low``), a watched optional ``low`` stepped down to
    the copy (LOW_STEP, ``_low_victim``)."""
    from app import vod  # vod imports this module

    live = [s for s in _hls.values() if s.id not in gone]
    # Day 9: native VOD ``low`` sessions holding a GPU session count too.
    held = {sid for sid, h in _gpu_holds.items() if h.live and sid not in gone}
    encodes = sum(s.encoding for s in live) + sum(_starting.values()) + len(held)
    full = len(live) >= MAX_HLS_SESSIONS
    # Day 11 review: which limit is hit. Only the encode limit: a native ``low`` (no place in ``_hls``) frees it.
    places = len(live) + len(_starting) >= MAX_HLS_SESSIONS
    now = time.monotonic()
    if not (places or (encode and encodes >= max_hls_encodes())):
        # Even below max_hls_encodes(), reclaim a parked Event-HLS GPU encode when NVENC sessions are full.
        if encode:
            gstat = gpu.status()
            gone_gpu = sum(
                1 for sid in gone
                if (
                    ((s := _hls.get(sid)) is not None and s.encoding
                     and s.process is not None and s.process.returncode is None
                     and getattr(s.process, "encoder", gpu.CPU) in gpu.GPU_ENCODERS)
                    or ((h := _gpu_holds.get(sid)) is not None and h.live and not isinstance(h, CpuHold))
                )
            )
            if gstat["encode"] and (gstat["active"] - gone_gpu) >= gstat["max_sessions"]:
                parked_gpu = [
                    s for s in live
                    if s.encoding and s.parked(now) and s.process is not None and s.process.returncode is None
                    and getattr(s.process, "encoder", gpu.CPU) in gpu.GPU_ENCODERS
                ]
                if parked_gpu:
                    return min(parked_gpu, key=lambda s: s.last_access), False
        return None
    cutoff = now - HLS_ACTIVE_SECONDS
    # Parked event-HLS sessions are immediately reclaimable under pressure (never shielded for HLS_ACTIVE_SECONDS),
    # ahead of unparked idle sessions. When only the encode limit is hit, only an encode frees what is needed.
    reclaimable = [s for s in live if (s.parked(now) or s.last_access < cutoff) and (places or s.encoding)]
    if reclaimable:
        return min(reclaimable, key=lambda s: (not s.parked(now), s.last_access)), False
    if encode and encodes >= max_hls_encodes() and not places:
        # Day 9 review: a native VOD ``low`` is optional (its film plays as the copy), and its GPU session was never
        # given back while its player was heard (a paused phone's /stats every 30 s), so four paused phones on
        # ``low`` made a TV's required re-encode answer 503. One whose player asked for no fragment to play for
        # vod.PLAYING_SECONDS is parked for it (``_make_room``); its revival then needs a GPU session free, else its
        # player starts again and gets the copy (LOW_BUSY).
        since = time.monotonic() - vod.PLAYING_SECONDS
        paused = [s for s in list(vod._sessions.values()) if s.id in held and s.last_fragment < since]
        if paused:
            return min(paused, key=lambda s: s.last_fragment), False
    victim = None if full or not encode else _share_victim(account, gone, take_lows=not places)
    if victim is None and encode and not optional and not places and encodes >= max_hls_encodes():
        low = _low_victim(gone)
        if low is not None:
            return low, LOW_STEP
    if victim is None:
        # A screen whose re-encode another account took asks again while its account converts on another screen:
        # the reason, not "busy" (409; once one of them stops, it plays).
        since = _replaced.get(("share", signin)) if signin else None
        kept = _encodes_by_account(gone).get(account, 0) if account else 0
        if encode and kept and since is not None and time.monotonic() - since < REPLACED_SECONDS:
            raise AccountLimit(_share_text(kept))
        raise TranscodeBusy("The NAS is busy converting other films right now; try again in a moment")
    return victim, True


def _screens_in(gone: Collection[str], account: str, signin: str) -> bool:
    """Day 16 (PT-53): are any of these event sessions another screen's of this account?"""
    return any((s := _hls.get(sid)) is not None and s.account == account and s.signin != signin for sid in gone)


def _spares_screens(account: str, signin: str, *, encode: bool) -> bool:
    """Day 16 (PT-53): would this screen's start without ``keep`` stop none of the account's other screens' sessions
    (its own goes instead)? False when that start would be refused."""
    try:
        return not _screens_in(_room_check(account, signin, encode=encode), account, signin)
    except (TranscodeBusy, AccountLimit):
        return False


def warm_spare(session_id: str, held: list[Held], signin: str, playing: float = PLAYING_SECONDS) -> bool:
    """Day 16 (PT-53): was this session (event HLS or native VOD), stopped for ``signin``, the spare ``account_room``
    gave up (``_spares`` of the same ``held``, the pool it was chosen from)? It is no screen's film: that screen isn't
    marked replaced (its film plays on, so its next start isn't refused for REPLACED_SECONDS) and the start that
    stopped it says nothing of it. Day-16 review: being one of a pair isn't enough. A pair split across pools (its
    kept film copied, its new session converting) has no spare in the encode pool, and ``choose_victim``'s pick
    there is a screen replaced as on day 3: its restart is refused, so the last starter doesn't stop the other."""
    return session_id in _spares(held, signin, playing)


def _others_in(gone: Collection[str], account: str) -> bool:
    """Are any of these sessions (``_room_check``'s, event HLS or a native-VOD ``low``) another account's?"""
    from app import vod  # vod imports this module

    held = [_hls.get(sid) or vod._sessions.get(sid) for sid in gone]
    return any(s is not None and s.account != account for s in held)


def _room_check(account: str, signin: str, *, encode: bool, keep: Collection[str] = (),
                optional: bool = False, pre_gone: Collection[str] = ()) -> set[str]:
    """``start_hls``'s dry run: raises as ``_make_account_room`` and then ``_make_room`` would, stopping nothing.
    Returns the sessions they would stop (day-10 review: for ``leaves_encode_slot`` before anyone is stopped).
    ``keep``: as for ``_account_victim`` (they still count for the server's own limits). ``optional``: as for
    ``_room_victim`` (day 19). ``pre_gone``: caller's own ghost sessions that will be superseded first."""
    gone: set[str] = set(pre_gone)
    while (mine := _account_victim(account, signin, encode=encode, gone=gone, keep=keep)) is not None:
        gone.add(mine[1].id)
    while (other := _room_victim(encode=encode, account=account, signin=signin, gone=gone,
                                 optional=optional)) is not None:
        gone.add(other[0].id)
    return gone


async def _make_room(*, encode: bool, account: str = "", signin: str = "", optional: bool = False) -> None:
    """Free slots by stopping idle sessions only, or, for a re-encode, one of another account's past its share
    (``_share_victim``); refuse when everyone holding one is watching within their share. Day 19 (PT-64): for a
    required re-encode (not ``optional``), a watched optional ``low`` is stepped down to the copy (``_step_down``)."""
    while (next_ := _room_victim(encode=encode, account=account, signin=signin, optional=optional)) is not None:
        victim, share = next_
        if share == LOW_STEP:
            await _step_down(victim, signin)
            continue
        if not isinstance(victim, HlsSession):  # day 9 review: a paused native VOD low gives its GPU session back
            from app import vod

            low_parked(victim.owner, signin, victim.media_id)  # day 11: its next low hears why (``screen_reason``)
            if share:
                # Day 11 (PT-37): a watched low of an account over its share. Stopped, not parked: its player is
                # playing, and a parked session's next fragment would revive it into a refusal (a plain 404). Its
                # 404s say X-Clearstream-Stopped: share, so the player starts again at once, and that start's low is
                # refused with LOW_PARKED: the film plays on as the copy.
                stopped(victim.id, "share")
                log.info("native low stopped for another account's share", extra={"session": victim.id})
                await vod.stop(victim.id)
                continue
            log.info("paused native low parked for a re-encode", extra={"session": victim.id})
            await vod.park(victim.id)
            continue
        if share:
            replaced("share", victim.signin, signin)
            stopped(victim.id, "share")
            log.info("hls re-encode replaced for another account's share", extra={"session": victim.id})
        await stop_hls(victim.id)


# The /hls RAM disk (3 GB in production) is shared too: each event session keeps HLS_KEEP_BEHIND segments behind its
# player plus up to HLS_LEAD_SEGMENTS ahead, which for a remuxed 4K film is about 1.6 GB, so two of them filled it and
# every encoder on it (native VOD's too) failed with "disk full". Event segments together may use HLS_BUDGET_SHARE of
# that file system, split evenly between the accounts that have event sessions; an account over its share loses its
# own oldest segments behind its players first, never one of the newest HLS_MIN_BEHIND behind a player or one ahead.
# Native VOD keeps no segments behind its players (served ones are deleted), and its runs fit vod's byte budget (the
# 40 % this share leaves; day 11, docs/STREAMING.md "Day 11: native-VOD runs by size").
HLS_BUDGET_SHARE = 0.6
HLS_BUDGET_BYTES: int | None = None  # a fixed budget instead (tests); None: HLS_BUDGET_SHARE of the file system
HLS_MIN_BEHIND = 15  # segments (30 s) a player can always step back into


def account_share(root: Path) -> int:
    """Bytes of event-HLS segments one account may keep under ``root`` right now (blocking: statvfs)."""
    budget = HLS_BUDGET_BYTES
    if budget is None:
        try:
            budget = int(shutil.disk_usage(root).total * HLS_BUDGET_SHARE)
        except OSError:
            return 1 << 62
    accounts = {s.account for s in list(_hls.values())}
    return budget // max(1, len(accounts))


def trim_account(account: str, share: int) -> int:
    """Delete this account's oldest segments behind its players until its event sessions keep at most ``share``
    bytes (blocking). Returns how many were deleted; a request for one answers 410, as for :meth:`HlsSession.prune`."""
    sessions = [s for s in list(_hls.values()) if s.account == account]
    used, behind = 0, []
    for session in sessions:
        for f in session.directory.glob("seg*.m4s"):
            m = _HLS_FILE_RE.match(f.name)
            try:
                st = f.stat()
            except OSError:
                continue
            used += st.st_size
            if m and m.group(1) and int(m.group(1)) < session.requested - HLS_MIN_BEHIND:
                behind.append((st.st_mtime, int(m.group(1)), st.st_size, session))
    if used <= share:
        return 0
    floors: dict[str, tuple[HlsSession, int]] = {}
    for _mtime, index, size, session in sorted(behind, key=lambda b: (b[0], b[1])):
        if used <= share:
            break
        used -= size
        floors[session.id] = (session, max(index + 1, floors.get(session.id, (session, 0))[1]))
    removed = sum(session.prune_below(floor) for session, floor in floors.values())
    if removed:
        log.info("hls segments trimmed to the account's share", extra={"segments": removed, "share": share})
    return removed


def _trim_account_to_share(account: str, root: Path) -> int:
    """Blocking worker: compute ``account_share(root)`` (statvfs) and trim off the event loop."""
    return trim_account(account, account_share(root))


async def _monitor_hls(session: HlsSession, name: str) -> None:
    """Throttle ffmpeg so a session never runs far ahead of the player (bounded disk and CPU). Day 19: a CPU ``low``
    that can't keep real time (``session.pace``) is stepped down (``cpu_step_down``)."""
    proc = session.process
    ticks = 0
    try:
        with contextlib.suppress(ProcessLookupError):
            while proc.returncode is None:
                produced = await asyncio.to_thread(session.produced)
                lead = produced - max(session.requested, session.frontier) - 1
                if gpu_absent():
                    _cpu_sample()  # day 19: the container's use is known when a CPU low is asked for
                paused = session.paused or bool(getattr(proc, "_paused", False))
                if session.pace is not None and session.pace.tick(produced * HLS_SEGMENT_SECONDS, paused):
                    cpu_step_down(session, name)
                ticks += 1
                if ticks % 20 == 0:  # every ~10 s
                    await asyncio.to_thread(session.prune)
                    await asyncio.to_thread(_trim_account_to_share, session.account, session.directory.parent)
                parked = session.parked()
                if not session.paused and (lead > HLS_LEAD_SEGMENTS or (parked and produced > session.frontier)):
                    _pause_process(session)
                elif paused and not parked and lead <= HLS_LEAD_SEGMENTS // 2:
                    _resume_process(session)
                await asyncio.sleep(0.5)  # the encoder's supervisor sets returncode once no fallback remains
            if not await asyncio.to_thread(ended_well, proc, session.directory):
                err = proc.stderr_tail.strip()[-500:]
                log.warning("ffmpeg exited with an error", extra={"code": proc.returncode, "path": name, "stderr": err})
                await encoder_ended(session)  # after output: the session ends there (day 5)
    finally:
        if session.pace is not None:
            session.pace.close()


def cpu_step_down(session: HlsSession, name: str) -> None:
    """Day 19: this event session's CPU ``low`` can't keep real time (``CpuPace``). It ends where it is: its answers
    say X-Clearstream-Quality: auto (``low_ended``), so the player goes on with the film's own quality at the same
    spot ("Your NAS stopped preparing the lower quality at …"), and ``cpu_slow`` keeps the next asks honest."""
    assert session.pace is not None
    mark_low_ended(session.id)
    log.warning("cpu low fell behind real time; stepped down to the copy",
                extra={"session": session.id, "path": name, "speed": round(session.pace.speed or 0.0, 2),
                       "scale": round(_cpu_scale, 2)})
    session.process.kill()


async def _wait_process(proc: gpu.Encoder) -> None:
    with contextlib.suppress(ProcessLookupError):
        await proc.wait()


def hls_count() -> tuple[int, int]:
    """Running event sessions, and how many of them re-encode video."""
    return len(_hls), sum(s.encoding for s in _hls.values())


async def hls_stats_checked(session_id: str) -> dict[str, Any] | None:
    """:func:`hls_stats` for the route: whether its encoder stopped is checked (and recorded) on the event loop first,
    so the 404 carries X-Clearstream-Ended (day 5), and again when it stopped during the listing."""
    session = _hls.get(session_id)
    if session is None or low_ended(session_id) or await encoder_ended(session):
        return None  # day 9: a low the GPU couldn't convert answers 404 with X-Clearstream-Quality: auto
    stats = await asyncio.to_thread(hls_stats, session_id)
    if stats is None:
        await encoder_ended(session)
    return stats


def hls_stats(session_id: str) -> dict[str, Any] | None:
    """The server's side of the player's stats overlay (docs/PLAYBACK-STATS.md). Blocking: lists the segments. None
    for a session whose encoder stopped (day 5), recorded by :func:`hls_stats_checked`, not here (a worker thread)."""
    session = _hls.get(session_id)
    if session is None or _stopped.get(session_id) == "encoder" or _encoder_failed(session):
        return None
    produced = session.produced()
    return {
        "timeline": "event",
        "encoder": session.process.encoder if session.encoding else "copy",
        "running": session.process.returncode is None,
        "exit": session.process.returncode,
        "paused": session.paused,
        "segment_seconds": HLS_SEGMENT_SECONDS,
        "produced": produced,
        "requested": session.requested,
        "floor": session.floor,
        "ahead": max(0, produced - session.requested - 1),
        "start": session.start,
        "audio": audio_note(session.process),  # "other"/"silent": the sound it plays (day 5, U5-2), else None
        "quality": session.quality,  # "auto" or "low" (day 8)
        "asked_ago": round(time.monotonic() - session.asked_at, 1) if session.asked_at else None,  # day 48 (#238)
    }


# Day 14 (pentest PT-45, docs/SECURITY.md "Day 14: PT-43 to PT-46"): each held first-playlist request polled on its own,
# every 0.1 s with up to two worker-thread calls, and a session took any number of them: 150 held requests of one
# member raised other accounts' library list from 11 to 230 ms and their first playlist from 46 to 372 ms (the thread
# pool and the event loop were busy polling). Now one task per session polls (``_startup_poll``, one thread call a
# poll), the requests wait for its answer, and a session holds at most HLS_STARTUP_WAITERS of them: the next gets
# TranscodePending at once (503, Retry-After 1, as at the end of the wait). A player asks for its first playlist once,
# and again after a 503; Apple's player, hls.js, the page's probe and a quick retry together stay well under 8.
HLS_STARTUP_WAITERS = 8
HLS_STARTUP_POLL = 0.03
STARTUP_CROWDED = "Playback is still buffering for this screen's other requests; retry this session shortly"


def _startup_seen(session: HlsSession, path: Path, deadline: float | None) -> bool:
    """Blocking: is the first playlist ready to answer (the day-13 rule, ``startup_ready``), or need it wait no more
    (a segment was asked for, or the encoder ended, with the playlist written)?"""
    if not path.is_file():
        return False
    return session.requested >= 0 or session.process.returncode is not None or session.startup_ready(deadline)


async def _startup_poll(session: HlsSession, path: Path) -> str:
    """The one poller of a session's first playlist: "ready", "gone" (the session was stopped), "ended" (its encoder
    stopped before the playlist was written), or "idle" (nobody waits any more). Each poll judges the hold
    (``startup_ready``) by the earliest deadline of the requests waiting, so none of them waits past its own."""
    while True:
        if not session.startup_waits:
            return "idle"
        if await asyncio.to_thread(_startup_seen, session, path, min(session.startup_waits, default=None)):
            return "ready"
        if _hls.get(session.id) is not session:
            return "gone"
        if session.process.returncode is not None:
            return "ended"
        await asyncio.sleep(HLS_STARTUP_POLL)


async def _startup_wait(session: HlsSession, path: Path, deadline: float) -> None:
    """Wait (until ``deadline``) for this session's first playlist with the other requests for it (PT-45). Raises
    TranscodePending at the deadline, or at once when HLS_STARTUP_WAITERS already wait, and HlsSessionNotFound for a
    session stopped meanwhile. Returns when the playlist can be answered, or when its encoder ended (``hls_file``'s
    own loop then says how)."""
    if len(session.startup_waits) >= HLS_STARTUP_WAITERS:
        raise TranscodePending(STARTUP_CROWDED)
    session.startup_waits.append(deadline)
    try:
        while True:
            poller = session.startup_poller
            if poller is None or poller.done():
                poller = session.startup_poller = asyncio.create_task(_startup_poll(session, path))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TranscodePending("Playback is still buffering; retry this session shortly")
            try:  # shielded: a request leaving (its deadline, a closed connection) never stops the others' poller
                outcome = await asyncio.wait_for(asyncio.shield(poller), remaining)
            except asyncio.TimeoutError:
                raise TranscodePending("Playback is still buffering; retry this session shortly") from None
            if outcome == "gone":
                raise HlsSessionNotFound(session.id)
            if outcome in ("ready", "ended"):
                return
    finally:
        session.startup_waits.remove(deadline)


async def hls_file(session_id: str, name: str, kept: bool = False) -> tuple[HlsSession, Path]:
    """Resolve a playlist/segment request, waiting briefly for ffmpeg to produce the file. ``kept``: a playlist read its
    page marked as its own (``X-Clearstream-Keep``), a sign of life as a fragment is (``HLS_PLAYLIST_ONLY_SECONDS``)."""
    match = _HLS_FILE_RE.match(name)
    session = _hls.get(session_id)
    if match is None or session is None:
        raise HlsSessionNotFound(session_id)
    session.touch(heard=kept or name != "index.m3u8")
    # Its encoder failed (including a disk error before output). The playlist will never grow, so it answers 404
    # (X-Clearstream-Ended); the segments it wrote are still served below, one it never wrote answers 404 too.
    if name == "index.m3u8" and session.process.returncode is not None and await encoder_ended(session):
        raise HlsSessionNotFound(session_id)
    seg_index = int(match.group(1)) if match.group(1) is not None else None
    if seg_index is not None and (now := time.monotonic()) > session.parked_at + HLS_PARK_SETTLE_SECONDS:
        session.live_ask = now  # day 37 audit: a player fetching is not parked (``parked``)
    if seg_index is not None and seg_index < session.floor:
        raise HlsSegmentGone(name)
    path = session.directory / name
    timeout = HLS_START_TIMEOUT if name == "index.m3u8" else HLS_SEGMENT_TIMEOUT
    deadline = time.monotonic() + timeout
    # A resume may start near the end of the first GOP, so the first playlist holds enough media past the
    # starting point that variable GOP lengths cannot exhaust the buffer before the next reload (startup_ready).
    # Day 14 (PT-45): one poller per session for those, and at most HLS_STARTUP_WAITERS of them (``_startup_wait``).
    if name == "index.m3u8" and session.requested < 0 and session.process.returncode is None:
        if session.paused or getattr(session.process, "_paused", False):
            _resume_process(session)
        await _startup_wait(session, path, deadline)
    woke = False
    began = time.monotonic()
    while not await asyncio.to_thread(path.is_file):
        if _hls.get(session_id) is not session:
            # Stopped (seek, close, idle) while this request waited: the session ended, the file is not broken
            # (a DELETE racing a held playlist used to answer 422 "couldn't be converted").
            raise HlsSessionNotFound(session_id)
        if seg_index is not None and seg_index < session.floor:
            raise HlsSegmentGone(name)
        if session.process.returncode is not None:
            if await encoder_ended(session):
                raise HlsSessionNotFound(session_id)
            if _hls.get(session_id) is not session:
                raise HlsSessionNotFound(session_id)
            raise TranscodeUnavailable("This file couldn't be converted for playback")
        if not woke:
            if name == "index.m3u8":
                woke = True
                _resume_process(session)
            elif seg_index is not None:
                produced = await asyncio.to_thread(session.produced)
                if produced <= seg_index <= produced + 1:
                    woke = True
                    session.frontier = max(session.frontier, seg_index)
                    _resume_process(session)
        if time.monotonic() > deadline:
            raise TranscodePending("Playback is still buffering; retry this session shortly")
        await asyncio.sleep(HLS_STARTUP_POLL)
    if seg_index is not None:
        session.requested = max(session.requested, seg_index)
        session.last_fragment = session.last_access
        health.note_wait("transcode", time.monotonic() - began)  # bug #3: the fit watchdog
    sound_pending = isinstance(session.process, Conversion) and not session.process.sound_checked
    if name == "index.m3u8" and (session.requested < 0 or sound_pending) and await check_sound(session):
        return await hls_file(session_id, name)  # started again on another soundtrack or silence (day 5, U5-2)
    if name == "init.mp4" and not session.encoding:
        await asyncio.to_thread(_complete_init_file, path)
    return session, path


def _complete_init_file(path: Path) -> None:
    """Copied HEVC: mark the written init's parameter sets complete (``complete_hvcc``) before it is served. FFmpeg
    writes init.mp4 once, before the first segment; the new bytes replace it atomically, and a second request finds
    nothing left to change."""
    with contextlib.suppress(OSError):
        data = path.read_bytes()
        fixed = complete_hvcc(data)
        if fixed != data:
            # A name of its own per writer (day-1 review): two requests racing here shared "init.mp4.hvcc", and one
            # could move the other's half-written file into place.
            temporary = path.with_name(f"{path.name}.{secrets.token_hex(6)}.hvcc")
            try:
                temporary.write_bytes(fixed)
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)


def with_start(body: bytes, offset: float) -> bytes:
    """Day 20 (docs/STREAMING.md "Day 20: downloading films"): ``#EXT-X-START:TIME-OFFSET=offset,PRECISE=YES`` after
    the playlist's ``#EXTM3U`` line. An event playlist has no ENDLIST until its copy is done, so a player that reads
    it as live (Apple's own, ExoPlayer) joins three fragments before its newest one: an iPhone pressed Play on a
    downloading film at 0:00 and began at 0:54, where the copy had stopped at a piece still downloading. With the line
    it starts where the session was asked to (hls.js is given its start and ignores the line). One that already says
    where to start, or isn't a playlist, is left as it is."""
    if not body.startswith(b"#EXTM3U") or b"#EXT-X-START" in body:
        return body
    end = body.find(b"\n") + 1
    return body[:end] + f"#EXT-X-START:TIME-OFFSET={max(0.0, offset):.3f},PRECISE=YES\n".encode() + body[end:]


async def read_playlist(session: HlsSession) -> bytes:
    """Read the playlist, retrying while ffmpeg is in the middle of rewriting it. It says where to start
    (``with_start``): the asked point (``target``), counted from the keyframe the session begins at (``start``)."""
    path = session.directory / "index.m3u8"
    for _ in range(40):
        try:
            body = await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError as exc:  # stopped (seek, close, idle) while this request waited: not a server error
            raise HlsSessionNotFound(session.id) from exc
        lines = body.decode(errors="replace").splitlines()
        last = next((line for line in reversed(lines) if line.strip()), "")
        if body.startswith(b"#EXTM3U") and body.endswith(b"\n") and (
            last.startswith("#EXT-X-ENDLIST") or await asyncio.to_thread((session.directory / last).is_file)
        ):
            return with_start(body, session.target - session.start)
        await asyncio.sleep(0.025)
    raise TranscodeUnavailable("This file couldn't be converted for playback")


# Day 10 (docs/SECURITY.md "Day 10: server"): the account of each recently ended session (event HLS and native VOD), so
# its own player's late DELETE (a closing tab's keepalive after the reaper, a seek's old session the start replaced)
# still answers 204, while another account's answers 404 like an id that never was.
ENDED_KEPT = 4096
_ended_accounts: OrderedDict[str, str] = OrderedDict()


def remember_ended(session_id: str, account: str) -> None:
    _ended_accounts[session_id] = account
    _ended_accounts.move_to_end(session_id)
    while len(_ended_accounts) > ENDED_KEPT:
        _ended_accounts.popitem(last=False)


def ended_account(session_id: str) -> str | None:
    """The account of a session that ended lately (``remember_ended``), or None."""
    return _ended_accounts.get(session_id)


def _pause_process(session: HlsSession) -> bool:
    """Pause an event-HLS encoder via SIGSTOP when running (safe for None/stub processes in unit tests)."""
    proc = session.process
    if session.paused or proc is None or proc.returncode is not None:
        return session.paused
    send = getattr(proc, "send_signal", None)
    if not callable(send):
        return False
    try:
        delivered = send(signal.SIGSTOP)
    except ProcessLookupError:
        return False
    # gpu.Encoder.send_signal() returns bool (False when no child is alive mid-fallback); stubs return None.
    if delivered is False:
        return False
    session.paused = True
    return True


def _resume_process(session: HlsSession) -> None:
    """Resume a paused event-HLS encoder via SIGCONT when running."""
    proc = session.process
    was_paused = session.paused
    session.paused = False
    if (
        (was_paused or getattr(proc, "_paused", False))
        and proc is not None
        and proc.returncode is None
        and callable(getattr(proc, "send_signal", None))
    ):
        with contextlib.suppress(ProcessLookupError):
            proc.send_signal(signal.SIGCONT)


def park_hls(session_id: str, *, playing: bool = False) -> bool:
    """Day 34 P0: this event session's page left with its film paused: keep it ``HLS_PARKED_SECONDS`` from now (see
    there), so the player coming back finds it and plays on, instead of a 404 and a new session that throws its buffer
    away. Immediately pauses ffmpeg via SIGSTOP while parked so backgrounded ghosts don't burn CPU/disk. False when
    there is no such session (ended already). Day 37 audit: ``playing``, a page leaving with its film still playing
    (iOS may freeze it before its ``pause``): the hold is taken, but it counts as parked only once its player has
    stopped fetching for ``HLS_PARK_LIVE_SECONDS`` (``parked``; ``_monitor_hls`` pauses it then)."""
    session = _hls.get(session_id)
    if session is None:
        return False
    now = time.monotonic()
    if session.hold_until <= now:  # a holding park is not extended: only a return (unpark_hls) and a new leave do
        session.hold_until = now + HLS_PARKED_SECONDS
    session.parked_at = now
    session.heard_at = now  # 12-28: the page's word is a sign of life (``HLS_PLAYLIST_ONLY_SECONDS``)
    if playing:
        session.live_ask = now
    if session.parked(now):
        _pause_process(session)
    return True


def unpark_hls(session_id: str) -> bool:
    """Day 34 P0 (round 3): this event session's page is visible again (its own word, POST .../back): the 75 s rule
    applies again, so an app killed after the return goes at 75 s, not after the park's 10 min. Resumes a SIGSTOPped
    encoder via SIGCONT. A request does not do this (a hidden page still asks). False when there is no such session."""
    session = _hls.get(session_id)
    if session is None:
        return False
    session.last_access = session.heard_at = time.monotonic()  # the word is a request too: the page asks next
    session.hold_until = 0.0
    _resume_process(session)
    return True


async def stop_hls(session_id: str) -> None:
    session = _hls.pop(session_id, None)
    if session is None:
        return
    remember_ended(session_id, session.account)
    proc = session.process
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()  # also ends a SIGSTOPped process
        await _wait_process(proc)
    if session.monitor is not None:
        session.monitor.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await session.monitor
    await asyncio.to_thread(shutil.rmtree, session.directory, True)
    log.info("hls session ended", extra={"session": session_id, "segments": session.requested + 1})


async def end_screens(left: Collection[tuple[str, str]]) -> int:
    """#185 (docs/STREAMING.md "#185: a TV's leftover stream"): stop every running stream of these sign-ins, each
    ``(account, sign-in digest)``. A TV's switch of profile ends what the people it switched away from left running
    there: the player ends its own on leaving (its DELETE), but an app that crashed or lost power never did, and its
    encode ran on, unwatched, to the 75 s idle limit. A TV's device sign-ins live only in that TV's jar
    (routers/auth.py ``_tv_jar``), so no other screen's stream is named, another TV of the same account included.
    A parked native session (``vod._parked``: the app left with Home) runs nothing and stays for its own resume.
    Returns how many ended."""
    from app import vod  # vod imports this module

    pairs = set(left)
    hls = [s.id for s in _hls.values() if (s.account, s.signin) in pairs]
    native = [s.id for s in vod._sessions.values() if (s.account, s.owner) in pairs]
    for session_id in hls:
        await stop_hls(session_id)
    for session_id in native:
        await vod.stop(session_id)
    if hls or native:
        log.info("TV switch ended streams left running", extra={"sessions": len(hls) + len(native)})
    return len(hls) + len(native)


async def stop_all_hls() -> None:
    for session_id in list(_hls):
        await stop_hls(session_id)
    if _hls_reaper is not None:
        _hls_reaper.cancel()


REAP_MAX_SLEEP = 5.0


def _reap_delay(now: float) -> float:
    """Seconds until the next session goes idle (at most REAP_MAX_SLEEP), so a gone player's encoder is freed
    HLS_IDLE_SECONDS after its last request rather than up to 15 s later (a crashed tab held one for 88 s)."""
    due = min((s.ends_at() for s in _hls.values()), default=now + REAP_MAX_SLEEP)
    return min(REAP_MAX_SLEEP, max(0.05, due - now + 0.01))


async def _reap_hls() -> None:
    while _hls:
        await asyncio.sleep(_reap_delay(time.monotonic()))
        now = time.monotonic()
        for session in list(_hls.values()):
            if now > session.ends_at():
                await stop_hls(session.id)
