"""Finite HLS for Apple's native player, without converting a whole movie before Play.

The immutable playlist describes the complete movie. Each independently decodable
fragment has an initialization section and absolute timestamps, so a native seek can
request it directly. Guarded keyframes keep compatible video intact; exact
interval encoding handles unsupported formats. Fragments come from one continuous encoder per
session (paused while far enough ahead, restarted only for a seek), so decode times are exactly
contiguous across cuts, and a shared memory LRU keeps recent ones. Evicted fragments are produced
again by a new encoder.
"""

from __future__ import annotations

import asyncio
import bisect
import contextlib
import functools
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import shutil
import signal
import struct
import subprocess
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field, replace
from itertools import accumulate, count, pairwise
from pathlib import Path
from typing import Any, BinaryIO

from app import channels, gpu, health, transcode, vod_diagnostics
from app.vod_diagnostics import Reason

log = logging.getLogger(__name__)
SEGMENT_SECONDS = 6
TAIL_SECONDS = 3  # no cut this close to the end: the copy index's rule, kept for conversions (_grid)
MAX_DURATION = 24 * 3600
CACHE_BYTES = 256 * 1024 * 1024
MAX_FRAGMENT_BYTES = 256 * 1024 * 1024
WORK_TIMEOUT = 90
# Longer than the event-HLS reaper (transcode.HLS_IDLE_SECONDS): Safari plays this finite playlist natively and
# fetches nothing once its own buffer is full, also in Picture in Picture when the page cannot run. A closed tab
# ends its session at once instead (the player sends DELETE on pagehide).
# Day 9 (docs/STREAMING.md "Day 9: closing without saying goodbye"): a session nobody asked anything of for
# IDLE_SECONDS is parked, not ended: its encoder, its GPU session and its places (the account's screens, the server's
# sessions) are freed, and its playlist, fragment or /stats request later revives it under the same id (``revive``),
# when that needs no other screen's place. Before, it ended after 180 s: a phone that left the app without closing
# held a GPU ``low`` that long, and coming back got 404s (Apple's player asked for 24 fragments of the gone session in
# 1 s). 75 s, as event HLS: a paused web player asks every 30 s, and a playing one (or its heartbeat) every 10 s.
IDLE_SECONDS = 75
# A parked session can be revived while its playback token lasts (``expires``), at most PARKED_MAX of them, and at
# most PARKED_PER_ACCOUNT per account (its oldest goes first), so one member's many leaves can't push out another's.
PARKED_MAX = 64
PARKED_PER_ACCOUNT = 8
# Day 3 (user team U3): a session whose player asked for no fragment this long is idle (paused, or a tab left open), and
# is replaced before one being watched (transcode.choose_victim). Longer than event HLS's 30 s: Safari asks for 6 s
# fragments in bursts and may sit on a full buffer for a minute while it plays.
PLAYING_SECONDS = 90.0
# Encoded fragments come from one continuous encoder per session (see _Run): it may run this many
# fragments ahead of the player before it is paused.
RUN_AHEAD = 8
# Day 11 (docs/STREAMING.md "Day 11: native-VOD runs by size"): the live encoders are bounded by what their files may
# take on the /hls RAM disk, not by a count (MAX_RUNS = 3 before: a fourth converting screen in the house made the
# runs evict each other on every request, and simultaneous starts all passed the count). Event HLS may use
# transcode.HLS_BUDGET_SHARE of that disk; native VOD's runs share the rest (1.2 GB of production's 3 GB), or
# RUN_BUDGET_BYTES (tests), or CLEARSTREAM_VOD_RUN_BUDGET_MB. A run counts at its estimate (``_run_bytes``) from the
# moment its start is decided until it stops: RUN_FRAGMENTS fragments at its plan's rate and the pacer's overshoot,
# about 80 MB converted and 590 MB for a 60 Mbit/s 4K copy (day 11 review; 55 and 400 MB before). Sixteen converting
# screens keep their encoders; two 60 Mbit/s copies fit, three fit up to about 42 Mbit/s.
RUN_BUDGET_BYTES: int | None = None
RUN_BUDGET_FALLBACK = 1_200_000_000  # /hls unreadable (statvfs failed)
CONVERTED_RATE = 8_000_000 + 192_000  # bit/s: the mobile VOD ceiling (-maxrate 8M) and its AAC (transcode.AAC_OUTPUT)
COPY_RATE = 60_000_000  # a copy run whose film size isn't known: rated as a 4K remux
# A run younger than this whose player still waits for it (a fragment not made yet, or a request in flight) is not
# stopped for another's: two screens over the budget then took turns, each fragment one encoder start, where each
# start stopped the other's before its first fragment and neither played (the share team's probe, 4 screens for 3).
RUN_KEEP_SECONDS = 10.0
# Day-14 review: a revived session's first run uses none of the account's encoder starts, once per this many seconds a
# session (the start budget's window, ``media.HLS_START_WINDOW``); a run ``_run_victim`` took restarts free each time.
REVIVED_FREE_SECONDS = 10.0
# Day 6: Apple's player, starting at a resume point (EXT-X-START), asks for the fragment it starts in and then the two
# before it (the day-5 Quiet Lodger log: 00057, then 00055, 00056, 00057, 00058). An encoder started at the requested
# fragment could not go back for those (``_from_run``: anything before a run's start is a seek), so every Apple start
# cost two encoder starts. A session's first encoder, asked first for its start fragment, starts this many fragments
# earlier and keeps them (``_Run.keep``) until they are served. 12-28: Safari (iOS 18) asks for three back (production
# 12:32: 34, then 31, 32, 33, 34), and with two the third one back was a seek: a second encoder from there, ~19 s to
# the picture on a CPU AV1 resume instead of ~8 (docs/STREAMING.md "12-28: Safari goes three back"). Three covers
# both Apple orders (the day-5 two-back one measured the same time to the picture). Only for Apple's media engine
# (``VodSession.apple``, ``transcode.apple_client``): the TVs, Android and Roku ask native VOD too and only go forward,
# so they keep OTHER_BACK, as before 12-28 (#1211 review: three would make each of their resumes wait one more).
START_BACK = 3
OTHER_BACK = 2
_FILE = re.compile(r"^(init|seg)(\d{5})\.(mp4|m4s)$")
# PR A (docs/notes/security/link-ends.md, F5): the only names a playback token opens (``token_name``). The session's
# playlist and fragments, and the subtitle files Playback's per-session master playlist will name (agreed 12-28).
_TOKEN_NAME = re.compile(r"^(?:index\.m3u8|master\.m3u8|(?:init|seg)\d{5}\.(?:mp4|m4s)"
                         r"|subs/[A-Za-z0-9_-]{1,32}\.m3u8|subs/[A-Za-z0-9_-]{1,32}/\d{1,5}\.vtt)$")
# Copying video needs every keyframe's time before the playlist exists: one ffprobe read per 6 s of film. On the
# library disk that took 1.7-7 s for a 2.5 h film when warm and over 20 s cold. Play waits at most PLAY_INDEX_SECONDS,
# then converts that session instead (about 2.5 s to a first fragment on the GPU); the background pass
# (``index_ahead``, run by app/warmup.py while nobody watches) builds and stores every library film's index.
PLAY_INDEX_SECONDS = 3.0
AHEAD_INDEX_SECONDS = 300.0
# #91 (2026-12-24): a film whose background read ran out of all AHEAD_INDEX_SECONDS (an MKV without a keyframe list read
# by ffprobe) rests before the next try instead of costing a 100% core every pass for ever. Short at first, so a slow
# disk does not brand a good film; after the last step it still gets a rare retry. A changed file (size, mtime) starts
# clean. Play only reads the rest: a resting film converts at once instead of waiting PLAY_INDEX_SECONDS for nothing.
INDEX_REST_SECONDS = (6 * 3600.0, 24 * 3600.0, 72 * 3600.0)
INDEX_REST_MAX = 7 * 86400.0
VOD_INDEX_REST_ENTRIES = 1000
_NO_COPY = ((), ())  # stored for a film whose keyframes cannot be copied as native fragments


class _Indexed(tuple):
    """A copied film's index ``(boundaries, seeks)``, which it still equals and unpacks as, plus ``lead``: when its
    first video keyframe is shown (0 to 0.1 s; ``boundaries[0]`` stays 0.0, the playlist's start). December 24
    (docs/STREAMING.md "December 24: the first keyframe"): a run from the film's start places its pieces from there.
    ``lead`` is None only for an index stored before December 24, until ``_index`` reads it."""
    lead: float | None

    def __new__(cls, boundaries, seeks, lead: float | None = 0.0):
        self = super().__new__(cls, (tuple(boundaries), tuple(seeks)))
        self.lead = lead
        return self

_db: Any = None
# Someone pressing Play outranks other viewers' greedy download-ahead (docs/GREEDY-CACHE.md, "Start
# priority"): it holds while a Play request prepares its session, and until the new session has served
# STARTED_FRAGMENTS fragments or is START_PRIORITY_SECONDS old.
START_PRIORITY_SECONDS = 15.0
STARTED_FRAGMENTS = 2
_starting = 0
# Starts under way (not in _sessions yet) -> (their account, the sign-in that asked): they count toward the account's
# share, and a screen whose own start is under way waits for it instead of replacing another screen (day 3).
_starting_by: dict[int, tuple[str, str]] = {}
_start_keys = count()
_run_tokens = count(1)
_index_slots = asyncio.Semaphore(2)
# Background ``index_ahead`` takes at most 1 of the 2 ``_index_slots`` so live Play always has a priority slot
# immediately available and never queues up to 300 s behind background indexing.
_ahead_index_slots = asyncio.Semaphore(1)
VOD_INDEX_STORE_ENTRIES = 10_000
_FFPROBE_INTERVAL_CHUNK = 1000  # <= ~20 KiB per -read_intervals arg, safely below Linux MAX_ARG_STRLEN (128 KiB)
_FAST_INDEX_MAX_MOOV = 64 * 1024 * 1024
_FAST_INDEX_MAX_CUES = 32 * 1024 * 1024
_indexes: OrderedDict[tuple, tuple[tuple[float, ...], tuple[float, ...]]] = OrderedDict()  # _Indexed or _NO_COPY
_sessions: dict[str, VodSession] = {}
_cache: OrderedDict[tuple[str, int], tuple[bytes, bytes]] = OrderedDict()
_cache_size = 0
_reaper: asyncio.Task[None] | None = None
_retiring: set[asyncio.Task[None]] = set()  # in-flight _end() tasks from synchronous revive() and shielded _start()
_loop: asyncio.AbstractEventLoop | None = None  # PR A (F9): the loop sessions run on, for an end from a worker thread
# Sessions with a live or starting encoder -> its estimated bytes on /hls (``_run_bytes``), least recent first.
_runs: OrderedDict[str, int] = OrderedDict()
_parked: OrderedDict[str, VodSession] = OrderedDict()  # day 9: parked sessions (``park``), oldest first


@dataclass
class _Run:
    """One encoder writing consecutive fragments from ``start`` onward.

    Separate encodes per fragment each began with their own AAC priming frame and rounded the
    video to whole frames, so every fragment overlapped the next by 21-27 ms. Apple's native
    player froze at those cuts with data buffered. One continuous encoder produces exactly
    contiguous decode times; it is paused rather than restarted while the player catches up,
    because a restarted encoder places later cuts up to a frame differently.

    Copied video can only be cut at source keyframes, which need not fall where FFmpeg's HLS
    muxer would cut. The run therefore writes one file per keyframe interval and a fragment
    is the concatenation of the intervals between its two index boundaries.
    """
    start: int
    directory: Path
    proc: gpu.Encoder  # one encoder for the whole run: a GPU fallback happens only before any output
    copy: bool = False
    init: bytes | None = None
    high: int = -1  # last complete playlist fragment
    tidied: int = -1  # fragments up to here were served and removed from disk
    paused: bool = False
    pacer: asyncio.Task[None] | None = None
    # Copied video: one file per source keyframe interval ("GOP"), joined at index boundaries.
    # Each piece sits at the movie time its keyframe is shown, the clock the index boundaries use (see _scan_locked).
    gops: list[tuple[float, Path]] = field(default_factory=list)
    # Day 26: movie time where the newest piece ffmpeg has listed ends (``_scan_locked``): that fragment is complete.
    reach: float = -math.inf
    base: float | None = None  # movie time of the encoder's decode time zero
    shift: float = 0.0  # added to the encoder's presentation times: movie time (a fallback, see _scan_locked)
    # The pacer and requests scan from worker threads; without this a piece could be listed twice
    # and joined twice (the fuzzer caught decode timestamps running backwards).
    scan_lock: threading.Lock = field(default_factory=threading.Lock)
    # Fragments it began before the one asked for (START_BACK) and not served yet: serving a later one leaves them on
    # disk, and asking for one later is no seek (``tidied`` is past them).
    keep: set[int] = field(default_factory=set)
    began: float = field(default_factory=time.monotonic)  # day 11: when its encoder started (``_run_victim``)
    pace: transcode.CpuPace | None = None  # day 19: a CPU low run's real speed (``_pace``)
    token: int = field(default_factory=lambda: next(_run_tokens))  # distinguishes runs across seeks for LRU reuse
    ended_ok: bool | None = None  # cached result of transcode.ended_well once returncode is set


@dataclass
class VodSession:
    id: str
    path: Path
    info: dict[str, Any]
    audio: int
    root: Path
    boundaries: tuple[float, ...]
    start: float
    seeks: tuple[float, ...]
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    expires: float = field(default_factory=lambda: time.monotonic() + 6 * 3600)
    owner: str = field(default="", repr=False)  # sha256 hex of the sign-in token that started it (revoke)
    client_id: str = field(default="", repr=False)  # optional X-Clearstream-Client-Id (transient, never logged)
    account: str = ""  # who started it (per-account shares, pentest PT-3: transcode.account_room)
    last_access: float = field(default_factory=time.monotonic)
    pending: dict[int, asyncio.Task[tuple[bytes, bytes]]] = field(default_factory=dict)
    closed: bool = False
    run: _Run | None = None
    wanted: int = 0
    run_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    created: float = field(default_factory=time.monotonic)
    served: int = 0  # media fragments sent
    media_id: int | None = None  # for log lines only
    retried: set[int] = field(default_factory=set)  # fragments that came out empty once: never restarted again
    # When its player last asked for a fragment to play (not the greedy player's download-ahead, which runs while
    # paused too), and the other screens of its account stopped for it as (pool, sign-in): day 3, U3.
    last_fragment: float = field(default_factory=time.monotonic)
    replaced: list[tuple[str, str]] = field(default_factory=list, repr=False)
    began: bool = False  # an encoder ran for it (only its first one starts START_BACK fragments early)
    # Slice 4: forward-only hls.js greedy clients never request START_BACK earlier fragments; native Safari keeps False.
    exact_start: bool = False
    apple: bool = False  # 12-28: Apple's media engine asks (``transcode.apple_client``): START_BACK, else OTHER_BACK
    # Day 9 (docs/STREAMING.md "Day 9: server"): bytes of init sections and fragments sent (the route counts what each
    # answer carried, a range only its part), and seconds of film in the fragments sent, for the players' slow-link
    # words: Apple's own player tells the page nothing about its downloads.
    served_bytes: int = 0
    served_seconds: float = 0.0
    # Day 48 (bugfinder #238): when its player last asked for the init section or a fragment (monotonic; 0: never),
    # /stats' ``asked_ago``: a Play press with no data the player never asked for is rebuilt (app.js watchPress).
    asked_at: float = 0.0
    size: int = 0  # day 11: the film's bytes (its indexed stamp), for a copy run's rate (``_run_bytes``); 0: unknown
    # Day 14 (PT-43): the account's encoder-start budget (``media.encoder_start``), set by the route that started the
    # session and kept by a revival: 0 when one more encoder may start now, else the seconds until one may.
    budget: Callable[[], int] | None = field(default=None, repr=False)
    # Day-14 review: its next run start resumes playback the server itself interrupted, "evicted" (``_run_victim`` took
    # its run) or "revived" (``revive``), and uses none of the budget; and when a revival's run last went free
    # (``_start_run``, at most one per REVIVED_FREE_SECONDS).
    resume: str = ""
    revived_free_at: float = -math.inf
    # Day 25 (docs/STREAMING.md "Day 25: every soundtrack in one session"): every run carries every soundtrack, in the
    # file's order (``transcode.every_audio``); fixed for the session, so its fragments all match.
    all_audio: bool = False
    # Fragment index -> run.token that produced its cached entry, so distant cached fragments survive seeks while
    # sequential playback on a new run never splices onto a stale fragment from an earlier encoder.
    cached_runs: dict[int, int] = field(default_factory=dict, repr=False)
    # December 24: when the copied film's first video keyframe is shown (``_Indexed.lead``); a run from fragment 0
    # begins there, not at boundaries[0] = 0.0. 0.0 for a conversion.
    lead: float = 0.0
    # PR A (F3): started by a sign-in on the plain-HTTP home door (CLEARSTREAM_ALLOW_HTTP_LAN_LOGIN, PT-65). Its link
    # travelled in clear on the home network, so it opens nothing on the internet door (``opens``).
    lan: bool = False

    @property
    def playlist(self) -> str:
        return f"/api/media/hls/{self.id}/index.m3u8?playback_token={self.token}"

    def authorized(self, token: str) -> bool:
        return time.monotonic() < self.expires and hmac.compare_digest(token.encode(), self.token.encode())

    def opens(self, token: str, *, lan: bool) -> bool:
        """PR A (F3): this playback token, asked on the plain-HTTP home door (``lan``) or not. A link born there opens
        only there."""
        return (lan or not self.lan) and self.authorized(token)

    def manifest(self) -> bytes:
        # Its encoder stopped (day 5): 404 with X-Clearstream-Ended, as for event HLS. Day 9: or its low couldn't go on
        # on the GPU: 404 with X-Clearstream-Quality: auto.
        if ended(self) or transcode.low_ended(self.id):
            raise transcode.HlsSessionNotFound(self.id)
        self.last_access = time.monotonic()
        durations = [b - a for a, b in pairwise(self.boundaries)]
        lines = ["#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-PLAYLIST-TYPE:VOD",
                 f"#EXT-X-TARGETDURATION:{math.ceil(max(durations))}", "#EXT-X-MEDIA-SEQUENCE:0",
                 f"#EXT-X-START:TIME-OFFSET={self.start:.6f},PRECISE=YES"]
        for i, duration in enumerate(durations):
            lines += [f'#EXT-X-MAP:URI="init{i:05d}.mp4?playback_token={self.token}"',
                      f"#EXTINF:{duration:.6f},", f"seg{i:05d}.m4s?playback_token={self.token}"]
        return ("\n".join([*lines, "#EXT-X-ENDLIST", ""])).encode()


def token_name(name: str) -> bool:
    """PR A (F5): a file name a playback token may ask for (``_TOKEN_NAME``); nothing else of a session."""
    return bool(_TOKEN_NAME.fullmatch(name))


def one_token(values: list[str]) -> str:
    """PR A (F5): the request's playback token when it names exactly one, else "" (none: two would let the site
    guard read one and the route another)."""
    return values[0] if len(values) == 1 else ""


def _iter_iso_boxes(buf: bytes | memoryview, start: int = 0, end: int | None = None):
    """Walk ISO BMFF boxes in ``buf``; stops cleanly on truncation instead of raising."""
    end = len(buf) if end is None else end
    while start + 8 <= end:
        size = int.from_bytes(buf[start:start + 4], "big")
        kind = bytes(buf[start + 4:start + 8])
        header = 8
        if size == 1:
            if start + 16 > end:
                return
            size = int.from_bytes(buf[start + 8:start + 16], "big")
            header = 16
        elif size == 0:
            size = end - start
        if size < header or start + size > end:
            return
        yield kind, start + header, start + size
        start += size


def _mp4_elst_shift(buf: memoryview, start: int, end: int, movie_scale: int, track_scale: int) -> float | None:
    """Presentation shift (seconds) from a track's ``elst`` box, or None when complex/malformed."""
    if end - start < 8:
        return None
    version = buf[start]
    if version not in (0, 1):
        return None
    count_entries = int.from_bytes(buf[start + 4:start + 8], "big")
    if count_entries == 0:
        return 0.0
    if count_entries > 2:
        return None
    entry_size = 20 if version == 1 else 12
    if start + 8 + count_entries * entry_size > end:
        return None
    fmt = ">Qqhh" if version == 1 else ">Iihh"
    entries = [struct.unpack_from(fmt, buf, start + 8 + i * entry_size) for i in range(count_entries)]
    if count_entries == 1:
        _dur, media_time, rate_int, rate_frac = entries[0]
        if media_time < 0 or (rate_int, rate_frac) != (1, 0):
            return None
        return -media_time / track_scale
    (dur0, media0, _r0i, _r0f), (_dur1, media1, rate1_i, rate1_f) = entries
    if media0 != -1 or media1 < 0 or (rate1_i, rate1_f) != (1, 0) or movie_scale <= 0:
        return None
    return (dur0 / movie_scale) - (media1 / track_scale)


def _mp4_moov(fh: BinaryIO, file_size: int) -> bytes | None:
    """The payload of a standard MP4/M4V/MOV file's top-level ``moov`` box (after an ``ftyp``), or None."""
    fh.seek(0)
    moov_bytes: bytes | None = None
    saw_ftyp = False
    pos = 0
    for _ in range(1024):
        if pos + 8 > file_size:
            break
        fh.seek(pos)
        head = fh.read(8)
        if len(head) < 8:
            break
        size = int.from_bytes(head[:4], "big")
        kind = head[4:8]
        header = 8
        if size == 1:
            ext = fh.read(8)
            if len(ext) < 8:
                return None
            size = int.from_bytes(ext, "big")
            header = 16
        elif size == 0:
            size = file_size - pos
        if size < header or pos + size > file_size:
            return None
        if pos == 0 and kind not in (b"ftyp", b"free", b"skip", b"wide", b"mdat", b"moov"):
            return None
        if kind == b"ftyp":
            saw_ftyp = True
        elif kind == b"moov":
            payload_size = size - header
            if payload_size <= 0 or payload_size > _FAST_INDEX_MAX_MOOV:
                return None
            moov_bytes = fh.read(payload_size)
            if len(moov_bytes) != payload_size:
                return None
            break
        pos += size
    return moov_bytes if saw_ftyp else None


def _mp4_keyframes(fh: BinaryIO, file_size: int) -> list[float] | None:
    """Extract sorted video keyframe presentation times (seconds) directly from an MP4/M4V/MOV ``moov`` box.

    Returns None when the file is not a standard non-fragmented MP4/MOV, lacks ``stss``/``stts``, uses complex
    multi-segment edit lists, or has malformed metadata (caller falls back to chunked ``ffprobe``).
    """
    moov_bytes = _mp4_moov(fh, file_size)
    if moov_bytes is None:
        return None

    mv = memoryview(moov_bytes)
    movie_scale = 0
    video_trak: tuple[int, int] | None = None
    traks: list[tuple[int, int]] = []
    for kind, s, e in _iter_iso_boxes(mv):
        if kind == b"mvex":
            return None  # fragmented MP4: keyframes live across moof boxes, not moov/stss
        if kind == b"mvhd":
            if e - s < 16:
                return None
            ver = mv[s]
            if ver not in (0, 1):
                return None
            off = s + (20 if ver == 1 else 12)
            if off + 4 > e:
                return None
            movie_scale = int.from_bytes(mv[off:off + 4], "big")
        elif kind == b"trak":
            traks.append((s, e))
    if movie_scale <= 0 or not traks:
        return None

    def find_child(parent_s: int, parent_e: int, wanted: bytes) -> tuple[int, int] | None:
        for k, cs, ce in _iter_iso_boxes(mv, parent_s, parent_e):
            if k == wanted:
                return cs, ce
        return None

    for ts, te in traks:
        edts = find_child(ts, te, b"edts")
        if edts is not None:
            elst = find_child(edts[0], edts[1], b"elst")
            if elst is not None and elst[1] - elst[0] >= 8:
                ver = mv[elst[0]]
                if ver not in (0, 1):
                    return None
                n_elst = int.from_bytes(mv[elst[0] + 4:elst[0] + 8], "big")
                esize = 20 if ver == 1 else 12
                if n_elst >= 1 and elst[0] + 8 + esize <= elst[1]:
                    dur0, media0 = struct.unpack_from(">Qq" if ver == 1 else ">Ii", mv, elst[0] + 8)
                    if media0 == -1 and dur0 / movie_scale > 0.1:
                        return None  # non-zero track delay: let ffprobe verify format.start_time
        if video_trak is None:
            mdia = find_child(ts, te, b"mdia")
            if mdia is not None:
                hdlr = find_child(mdia[0], mdia[1], b"hdlr")
                if hdlr is not None and hdlr[1] - hdlr[0] >= 12 and bytes(mv[hdlr[0] + 8:hdlr[0] + 12]) == b"vide":
                    video_trak = (ts, te)
    if video_trak is None:
        return None

    ts, te = video_trak
    mdia = find_child(ts, te, b"mdia")
    if mdia is None:
        return None
    mdhd = find_child(mdia[0], mdia[1], b"mdhd")
    minf = find_child(mdia[0], mdia[1], b"minf")
    if mdhd is None or minf is None or mdhd[1] - mdhd[0] < 16:
        return None
    mdhd_ver = mv[mdhd[0]]
    if mdhd_ver not in (0, 1):
        return None
    scale_off = mdhd[0] + (20 if mdhd_ver == 1 else 12)
    if scale_off + 4 > mdhd[1]:
        return None
    timescale = int.from_bytes(mv[scale_off:scale_off + 4], "big")
    if timescale <= 0:
        return None

    elst_shift = 0.0
    edts = find_child(ts, te, b"edts")
    if edts is not None:
        elst = find_child(edts[0], edts[1], b"elst")
        if elst is not None:
            parsed_shift = _mp4_elst_shift(mv, elst[0], elst[1], movie_scale, timescale)
            if parsed_shift is None:
                return None
            elst_shift = parsed_shift

    stbl = find_child(minf[0], minf[1], b"stbl")
    if stbl is None:
        return None
    stts = find_child(stbl[0], stbl[1], b"stts")
    stss = find_child(stbl[0], stbl[1], b"stss")
    ctts = find_child(stbl[0], stbl[1], b"ctts")
    if stts is None or stss is None:
        return None
    if stss[1] - stss[0] < 8 or stts[1] - stts[0] < 8:
        return None
    if mv[stss[0]] != 0 or mv[stts[0]] != 0:
        return None

    sync_n = int.from_bytes(mv[stss[0] + 4:stss[0] + 8], "big")
    if sync_n <= 0 or stss[0] + 8 + sync_n * 4 > stss[1]:
        return None
    sync_samples = struct.unpack_from(f">{sync_n}I", mv, stss[0] + 8)
    if any(b < a for a, b in pairwise(sync_samples)):
        sync_samples = tuple(sorted(set(sync_samples)))
    if sync_samples[0] < 1:
        return None

    stts_n = int.from_bytes(mv[stts[0] + 4:stts[0] + 8], "big")
    if stts_n <= 0 or stts[0] + 8 + stts_n * 8 > stts[1]:
        return None
    stts_vals = struct.unpack_from(f">{2 * stts_n}I", mv, stts[0] + 8)
    total_samples = sum(stts_vals[0::2])
    if sync_samples[-1] > total_samples:
        return None

    ctts_ends: list[int] | None = None
    ctts_offs: tuple[int, ...] | None = None
    if ctts is not None:
        if ctts[1] - ctts[0] < 8 or mv[ctts[0]] not in (0, 1):
            return None
        ctts_n = int.from_bytes(mv[ctts[0] + 4:ctts[0] + 8], "big")
        if ctts_n < 0 or ctts[0] + 8 + ctts_n * 8 > ctts[1]:
            return None
        if ctts_n > 0:
            raw_ctts = struct.unpack_from(f">{2 * ctts_n}I", mv, ctts[0] + 8)
            ctts_ends = list(accumulate(raw_ctts[0::2]))
            ctts_offs = raw_ctts[1::2]
            if ctts_ends[-1] < sync_samples[-1]:
                return None

    stts_idx = 0
    stts_cnt, stts_delta = stts_vals[0], stts_vals[1]
    stts_pos = 0
    stts_dts = 0

    def _signed_ctts(raw_off: int) -> int:
        return raw_off - 0x100000000 if raw_off >= 0x80000000 else raw_off

    first_ctts = _signed_ctts(ctts_offs[0]) if ctts_offs is not None else 0
    first_pts = first_ctts / timescale + elst_shift
    if abs(first_pts) > 0.1:
        return None

    keyframes: list[float] = []
    inv_scale = 1.0 / timescale
    bisect_right = bisect.bisect_right
    ctts_lo = 0
    for sample_num in sync_samples:
        target = sample_num - 1
        while stts_pos + stts_cnt <= target:
            stts_dts += stts_cnt * stts_delta
            stts_pos += stts_cnt
            stts_idx += 2
            if stts_idx >= len(stts_vals):
                return None
            stts_cnt, stts_delta = stts_vals[stts_idx], stts_vals[stts_idx + 1]
        dts = stts_dts + (target - stts_pos) * stts_delta
        comp = 0
        if ctts_ends is not None and ctts_offs is not None:
            ctts_lo = bisect_right(ctts_ends, target, ctts_lo)
            if ctts_lo >= len(ctts_offs):
                return None
            raw_off = ctts_offs[ctts_lo]
            comp = raw_off - 0x100000000 if raw_off >= 0x80000000 else raw_off
        keyframes.append((dts + comp) * inv_scale + elst_shift)
    return keyframes


# Batch 8 (docs/CHANNELS.md "A black opening"): where a channel starts a title that opens on black. Read from the
# sample sizes the MP4's own index already lists, never from the pictures: a black or still-black frame costs the
# encoder almost nothing, a real picture does not (measured on the free films: black keyframes 0.2-1.5 kB, black
# in-between frames under 100 B). Silence is cheap the same way: long sound over black (a voice, a score) is kept.
OPENING_MAX_S = 60.0
_BLACK_KEY_BYTES = 1500     # a keyframe under max(this, _BLACK_KEY_BPP * pixels) is a flat (black) picture
_BLACK_KEY_BPP = 0.001
_STILL_BYTES = 120          # a frame between keyframes under max(this, _STILL_BPP * pixels) changes nothing visible
_STILL_BPP = 0.00005
_SURE_SHARE = 4             # a title whose typical keyframe is not this many times "black": too dim to tell
_QUIET_SHARE = 0.15         # a sound packet this small next to the typical one is silence
_SOUND_KEPT_S = 3.0         # sound this long before the first picture is kept: start with the sound
_EDIT_SLACK_S = 0.25        # an edit list may shift a track this much (priming, frame reordering); more: unsure


class _FixedSizes(Sequence):
    """A ``stsz`` with one size for every sample (LPCM: millions of them), indexed without a list of them all."""

    def __init__(self, size: int, total: int) -> None:
        self.size, self.total = size, total

    def __len__(self) -> int:
        return self.total

    def __getitem__(self, i):  # type: ignore[override]
        if isinstance(i, slice):
            return [self.size] * len(range(*i.indices(self.total)))
        if not -self.total <= i < self.total:
            raise IndexError(i)
        return self.size


def _trak_samples(mv: memoryview, ts: int, te: int, find_child,
                  until: float) -> tuple[int, int, Sequence[int], list[float], set[int] | None, int] | None:
    """One track's (handler, area, sample sizes, start seconds of the samples up to ``until``, keyframe numbers,
    timescale), or None."""
    mdia = find_child(ts, te, b"mdia")
    if mdia is None:
        return None
    hdlr = find_child(mdia[0], mdia[1], b"hdlr")
    mdhd = find_child(mdia[0], mdia[1], b"mdhd")
    minf = find_child(mdia[0], mdia[1], b"minf")
    if hdlr is None or mdhd is None or minf is None or hdlr[1] - hdlr[0] < 12 or mdhd[1] - mdhd[0] < 24:
        return None
    handler = int.from_bytes(mv[hdlr[0] + 8:hdlr[0] + 12], "big")
    ver = mv[mdhd[0]]
    scale = int.from_bytes(mv[mdhd[0] + (20 if ver == 1 else 12):mdhd[0] + (24 if ver == 1 else 16)], "big")
    area = 0
    tkhd = find_child(ts, te, b"tkhd")
    if tkhd is not None and tkhd[1] - tkhd[0] >= 84:
        width, height = struct.unpack_from(">II", mv, tkhd[1] - 8)
        area = (width >> 16) * (height >> 16)
    stbl = find_child(minf[0], minf[1], b"stbl")
    if stbl is None or scale <= 0:
        return None
    stsz = find_child(stbl[0], stbl[1], b"stsz")
    stts = find_child(stbl[0], stbl[1], b"stts")
    if stsz is None or stts is None or stsz[1] - stsz[0] < 12 or stts[1] - stts[0] < 8:
        return None
    fixed, total = struct.unpack_from(">II", mv, stsz[0] + 4)
    sizes: Sequence[int]
    if fixed:
        sizes = _FixedSizes(fixed, total)
    else:
        if stsz[0] + 12 + 4 * total > stsz[1]:
            return None
        sizes = list(struct.unpack_from(f">{total}I", mv, stsz[0] + 12))
    if fixed:  # one size for every sample: sizes tell nothing, and their times are not worth listing (millions)
        return handler, 0, sizes, [], None, scale
    stts_n = int.from_bytes(mv[stts[0] + 4:stts[0] + 8], "big")
    if stts[0] + 8 + 8 * stts_n > stts[1]:
        return None
    vals = struct.unpack_from(f">{2 * stts_n}I", mv, stts[0] + 8)
    starts: list[float] = []
    clock, last, limit = 0, min(total, len(sizes)), until * scale
    for n, delta in zip(vals[0::2], vals[1::2], strict=True):
        for _ in range(n):
            if len(starts) >= last or clock > limit:
                break
            starts.append(clock / scale)
            clock += delta
        if len(starts) >= last or clock > limit:
            break
    stss = find_child(stbl[0], stbl[1], b"stss")
    keys: set[int] | None = None
    if stss is not None and stss[1] - stss[0] >= 8:
        key_n = int.from_bytes(mv[stss[0] + 4:stss[0] + 8], "big")
        if stss[0] + 8 + 4 * key_n > stss[1]:
            return None
        keys = {k - 1 for k in struct.unpack_from(f">{key_n}I", mv, stss[0] + 8)}
    return handler, area, sizes, starts, keys, scale


def _edits_plain(mv: memoryview, elst: tuple[int, int], movie_scale: int, track_scale: int) -> bool:
    """Whether a track's edit list leaves its samples' clock as the film's, give or take ``_EDIT_SLACK_S``: an encoder's
    priming or frame-reordering offset. False for a late start (an empty first edit), a cut-in (a first edit's
    media_time past the slack: a copy-trimmed file starts its picture inside the samples), or more than two edits."""
    s, e = elst
    if e - s < 8 or mv[s] not in (0, 1) or movie_scale <= 0 or track_scale <= 0:
        return False
    size = 20 if mv[s] == 1 else 12
    count = int.from_bytes(mv[s + 4:s + 8], "big")
    if count > 2 or s + 8 + count * size > e:
        return False
    for i in range(count):
        dur, media = struct.unpack_from(">Qq" if mv[s] == 1 else ">Ii", mv, s + 8 + i * size)
        media = media - (1 << 32) if mv[s] == 0 and media >= 1 << 31 else media  # v0 media_time is signed
        if media == -1:
            if i or dur / movie_scale > 0.1:  # a late start: its clock is not the film's
                return False
        elif media / track_scale > _EDIT_SLACK_S:
            return False
    return True


def _mp4_opening(fh: BinaryIO, file_size: int, duration: float) -> float:
    """Seconds of black (and silent) opening a channel may skip, from the MP4 index alone; 0.0 when unsure."""
    moov = _mp4_moov(fh, file_size)
    if moov is None:
        return 0.0
    mv = memoryview(moov)

    def find_child(parent_s: int, parent_e: int, wanted: bytes) -> tuple[int, int] | None:
        for k, cs, ce in _iter_iso_boxes(mv, parent_s, parent_e):
            if k == wanted:
                return cs, ce
        return None

    tracks = []
    movie_scale = 0
    for kind, ts, te in _iter_iso_boxes(mv):
        if kind == b"mvex":
            return 0.0
        if kind == b"mvhd" and te - ts >= 16:
            movie_scale = int.from_bytes(mv[ts + (20 if mv[ts] == 1 else 12):ts + (24 if mv[ts] == 1 else 16)], "big")
        if kind == b"trak":
            track = _trak_samples(mv, ts, te, find_child, min(OPENING_MAX_S, duration * 0.1) + 1)
            if track is None:
                continue
            edts = find_child(ts, te, b"edts")
            elst = find_child(edts[0], edts[1], b"elst") if edts is not None else None
            if elst is not None and not _edits_plain(mv, elst, movie_scale, track[5]):
                return 0.0  # the track's clock is not the samples' (round-1 review): not worth being wrong for
            tracks.append(track)
    video = [t for t in tracks if t[0] == int.from_bytes(b"vide", "big")]
    sound = [t for t in tracks if t[0] == int.from_bytes(b"soun", "big")]
    if len(video) != 1 or len(sound) > 1 or any(isinstance(t[2], _FixedSizes) for t in video + sound):
        return 0.0  # one size for every sample (LPCM): silence and words look the same, so unsure
    _, area, sizes, starts, keys, _ = video[0]
    if area <= 0 or not keys or 0 not in keys:
        return 0.0
    cap = min(OPENING_MAX_S, duration * 0.1)
    key_sizes = sorted(sizes[k] for k in keys)
    flat = max(_BLACK_KEY_BYTES, area * _BLACK_KEY_BPP)
    still = max(_STILL_BYTES, area * _STILL_BPP)
    if key_sizes[len(key_sizes) // 2] < flat * _SURE_SHARE:
        return 0.0
    first = None
    for i, at in enumerate(starts):
        if at > cap:
            return 0.0
        if sizes[i] > (flat if i in keys else still):
            first = at
            break
    if first is None:
        return 0.0
    if sound:
        loud, at_s = sound[0][2], sound[0][3]
        some = sorted(loud[:20000])  # some minutes of sound tell its typical packet
        typical = some[len(some) // 2] if some else 0
        # the first packet is the encoder's own priming, never the film's sound
        heard = next((at for i, at in enumerate(at_s) if i and loud[i] > typical * _QUIET_SHARE), None)
        if heard is not None and heard < first - _SOUND_KEPT_S:
            first = heard
    first -= 0.5  # a breath before the picture, and any frame reordering
    return round(first, 2) if 1.0 <= first <= cap else 0.0


@functools.lru_cache(maxsize=256)
def _opening_cached(path: str, size: int, mtime: int, duration: float) -> float:
    try:
        with open(path, "rb") as fh:  # path already confined by the caller
            return _mp4_opening(fh, size, duration)
    except (OSError, ValueError, struct.error, OverflowError, IndexError, MemoryError):
        return 0.0


def opening(path: Path, duration: float) -> float:
    """Seconds a channel may skip at the start of this title because it opens on black (MP4 only, else 0.0)."""
    if path.suffix.lower() not in (".mp4", ".m4v", ".mov") or not duration or duration <= 0:
        return 0.0
    try:
        st = path.stat()
    except OSError:
        return 0.0
    return _opening_cached(str(path), st.st_size, st.st_mtime_ns, float(duration))


def _ebml_id_buf(buf: memoryview, pos: int, end: int) -> tuple[int, int] | None:
    if pos >= end:
        return None
    first = buf[pos]
    if first == 0:
        return None
    length = 1
    mask = 0x80
    while length <= 4 and not (first & mask):
        length += 1
        mask >>= 1
    if length > 4 or pos + length > end:
        return None
    val = int.from_bytes(buf[pos:pos + length], "big")
    return val, pos + length


def _ebml_size_buf(buf: memoryview, pos: int, end: int) -> tuple[int | None, int] | None:
    if pos >= end:
        return None
    first = buf[pos]
    if first == 0:
        return None
    length = 1
    mask = 0x80
    while length <= 8 and not (first & mask):
        length += 1
        mask >>= 1
    if length > 8 or pos + length > end:
        return None
    val = first & (mask - 1)
    all_ones = mask - 1
    for i in range(1, length):
        val = (val << 8) | buf[pos + i]
        all_ones = (all_ones << 8) | 0xFF
    return (None if val == all_ones else val), pos + length


def _ebml_read_header(fh: BinaryIO, file_size: int) -> tuple[int, int | None, int] | None:
    """Read one EBML element header (id, size_or_None, data_offset) at current file position."""
    pos = fh.tell()
    if pos >= file_size:
        return None
    chunk = fh.read(12)
    if not chunk:
        return None
    mv = memoryview(chunk)
    parsed_id = _ebml_id_buf(mv, 0, len(mv))
    if parsed_id is None:
        return None
    elem_id, after_id = parsed_id
    parsed_size = _ebml_size_buf(mv, after_id, len(mv))
    if parsed_size is None:
        return None
    elem_size, after_size = parsed_size
    data_off = pos + after_size
    fh.seek(data_off)
    return elem_id, elem_size, data_off


def _iter_ebml(buf: memoryview, start: int = 0, end: int | None = None):
    end = len(buf) if end is None else end
    pos = start
    while pos < end:
        parsed_id = _ebml_id_buf(buf, pos, end)
        if parsed_id is None:
            return
        elem_id, pos = parsed_id
        parsed_size = _ebml_size_buf(buf, pos, end)
        if parsed_size is None:
            return
        elem_size, pos = parsed_size
        if elem_size is None or pos + elem_size > end:
            return
        yield elem_id, pos, pos + elem_size
        pos += elem_size


def _mkv_parse_seekhead(buf: memoryview, seg_start: int, targets: dict[int, int],
                        seen_seekheads: set[int]) -> None:
    for elem_id, s, e in _iter_ebml(buf):
        if elem_id != 0x4DBB:  # Seek
            continue
        seek_id: int | None = None
        seek_pos: int | None = None
        for cid, cs, ce in _iter_ebml(buf, s, e):
            if cid == 0x53AB and 1 <= ce - cs <= 4:  # SeekID
                seek_id = int.from_bytes(buf[cs:ce], "big")
            elif cid == 0x53AC and ce - cs <= 8:  # SeekPosition
                seek_pos = int.from_bytes(buf[cs:ce], "big")
        if seek_id is not None and seek_pos is not None:
            target_pos = seg_start + seek_pos
            if seek_id == 0x114D9B74 and target_pos in seen_seekheads:
                continue  # skip self-reference so a chained trailing SeekHead is still discovered
            targets.setdefault(seek_id, target_pos)


def _mkv_read_element_at(fh: BinaryIO, file_size: int, offset: int, expected_id: int, max_bytes: int) -> bytes | None:
    if offset < 0 or offset >= file_size:
        return None
    fh.seek(offset)
    hdr = _ebml_read_header(fh, file_size)
    if hdr is None:
        return None
    elem_id, elem_size, data_off = hdr
    if elem_id != expected_id or elem_size is None or elem_size < 0 or elem_size > max_bytes:
        return None
    if data_off + elem_size > file_size:
        return None
    data = fh.read(elem_size)
    return data if len(data) == elem_size else None


def _mkv_keyframes(fh: BinaryIO, file_size: int) -> list[float] | None:
    """Extract sorted video keyframe presentation times (seconds) directly from a Matroska/WebM ``Cues`` element.

    Returns None when ``Cues`` or ``Tracks`` is absent/malformed or the first cluster has a non-zero start time
    (caller falls back to chunked ``ffprobe``).
    """
    fh.seek(0)
    if fh.read(4) != b"\x1a\x45\xdf\xa3":
        return None
    fh.seek(0)
    ebml_hdr = _ebml_read_header(fh, file_size)
    if ebml_hdr is None or ebml_hdr[0] != 0x1A45DFA3 or ebml_hdr[1] is None:
        return None
    seg_pos = ebml_hdr[2] + ebml_hdr[1]
    if seg_pos >= file_size:
        return None
    fh.seek(seg_pos)
    seg_hdr = _ebml_read_header(fh, file_size)
    if seg_hdr is None or seg_hdr[0] != 0x18538067:  # Segment
        return None
    seg_start = seg_hdr[2]
    seg_end = min(file_size, seg_start + seg_hdr[1]) if seg_hdr[1] is not None else file_size

    seek_targets: dict[int, int] = {}
    info_buf: bytes | None = None
    tracks_buf: bytes | None = None
    cues_buf: bytes | None = None
    first_cluster_ts: int | None = None
    seen_seekheads: set[int] = set()

    pos = seg_start
    for _ in range(64):
        if pos >= seg_end:
            break
        fh.seek(pos)
        hdr = _ebml_read_header(fh, seg_end)
        if hdr is None:
            break
        elem_id, elem_size, data_off = hdr
        if elem_id == 0x1F43B675:  # Cluster: peek first Timestamp child (0xE7) then stop scanning
            peek = fh.read(64)
            mv_peek = memoryview(peek)
            for cid, cs, ce in _iter_ebml(mv_peek):
                if cid == 0xE7 and ce - cs <= 8:
                    first_cluster_ts = int.from_bytes(mv_peek[cs:ce], "big")
                    break
            break
        if elem_size is None or data_off + elem_size > seg_end:
            break
        if elem_id == 0x114D9B74 and elem_size <= 1024 * 1024:  # SeekHead
            seen_seekheads.add(pos)
            data = fh.read(elem_size)
            if len(data) == elem_size:
                _mkv_parse_seekhead(memoryview(data), seg_start, seek_targets, seen_seekheads)
        elif elem_id == 0x1549A966 and elem_size <= 1024 * 1024 and info_buf is None:  # Info
            data = fh.read(elem_size)
            if len(data) == elem_size:
                info_buf = data
        elif elem_id == 0x1654AE6B and elem_size <= 4 * 1024 * 1024 and tracks_buf is None:  # Tracks
            data = fh.read(elem_size)
            if len(data) == elem_size:
                tracks_buf = data
        elif elem_id == 0x1C53BB6B and elem_size <= _FAST_INDEX_MAX_CUES and cues_buf is None:  # Cues
            data = fh.read(elem_size)
            if len(data) == elem_size:
                cues_buf = data
        pos = data_off + elem_size

    # Follow at most one chained SeekHead (some muxers put Cues in a trailing SeekHead).
    if cues_buf is None and 0x114D9B74 in seek_targets and seek_targets[0x114D9B74] not in seen_seekheads:
        sh2_pos = seek_targets[0x114D9B74]
        seen_seekheads.add(sh2_pos)
        sh2 = _mkv_read_element_at(fh, file_size, sh2_pos, 0x114D9B74, 1024 * 1024)
        if sh2 is not None:
            _mkv_parse_seekhead(memoryview(sh2), seg_start, seek_targets, seen_seekheads)

    if info_buf is None and 0x1549A966 in seek_targets:
        info_buf = _mkv_read_element_at(fh, file_size, seek_targets[0x1549A966], 0x1549A966, 1024 * 1024)
    if tracks_buf is None and 0x1654AE6B in seek_targets:
        tracks_buf = _mkv_read_element_at(fh, file_size, seek_targets[0x1654AE6B], 0x1654AE6B, 4 * 1024 * 1024)
    if cues_buf is None and 0x1C53BB6B in seek_targets:
        cues_buf = _mkv_read_element_at(fh, file_size, seek_targets[0x1C53BB6B], 0x1C53BB6B, _FAST_INDEX_MAX_CUES)
    if tracks_buf is None or cues_buf is None:
        return None

    ts_scale = 1_000_000
    if info_buf is not None:
        mv_info = memoryview(info_buf)
        for cid, cs, ce in _iter_ebml(mv_info):
            if cid == 0x2AD7B1 and 1 <= ce - cs <= 8:  # TimestampScale
                ts_scale = int.from_bytes(mv_info[cs:ce], "big")
                break
    if ts_scale <= 0:
        return None
    tick = ts_scale / 1_000_000_000.0
    if first_cluster_ts is not None and first_cluster_ts * tick > 0.1:
        return None

    video_track: int | None = None
    mv_tracks = memoryview(tracks_buf)
    for eid, s, e in _iter_ebml(mv_tracks):
        if eid != 0xAE:  # TrackEntry
            continue
        t_num: int | None = None
        t_type: int | None = None
        codec_delay = 0
        for cid, cs, ce in _iter_ebml(mv_tracks, s, e):
            if cid == 0xD7 and 1 <= ce - cs <= 8:  # TrackNumber
                t_num = int.from_bytes(mv_tracks[cs:ce], "big")
            elif cid == 0x83 and 1 <= ce - cs <= 8:  # TrackType
                t_type = int.from_bytes(mv_tracks[cs:ce], "big")
            elif cid == 0x56AA and 1 <= ce - cs <= 8:  # CodecDelay
                codec_delay = int.from_bytes(mv_tracks[cs:ce], "big")
        if t_type == 1 and t_num is not None:
            if codec_delay > 0:
                return None  # rare video codec delay: let ffprobe resolve exact PTS
            video_track = t_num
            break
    if video_track is None:
        return None

    keyframes: list[float] = []
    # Fast inline walk over Cues (CuePoint=0xBB, CueTime=0xB3, CueTrackPositions=0xB7, CueTrack=0xF7 are all 1-byte
    # EBML IDs, and their payload sizes are almost always 1-byte VINTs with bit 7 set).
    cb = cues_buf
    c_len = len(cb)
    c_pos = 0
    from_bytes = int.from_bytes
    while c_pos < c_len:
        b0 = cb[c_pos]
        if b0 & 0x80:
            eid = b0
            c_pos += 1
        else:
            parsed_id = _ebml_id_buf(memoryview(cb), c_pos, c_len)
            if parsed_id is None:
                return None
            eid, c_pos = parsed_id
        if c_pos >= c_len:
            return None
        sb = cb[c_pos]
        if sb & 0x80 and sb != 0xFF:
            esize = sb & 0x7F
            c_pos += 1
        else:
            parsed_sz = _ebml_size_buf(memoryview(cb), c_pos, c_len)
            if parsed_sz is None or parsed_sz[0] is None:
                return None
            esize, c_pos = parsed_sz
        e_end = c_pos + esize
        if e_end > c_len:
            return None
        if eid == 0xBB:  # CuePoint
            cue_time: int | None = None
            matches_video = False
            p = c_pos
            while p < e_end:
                cb0 = cb[p]
                if cb0 & 0x80:
                    cid = cb0
                    p += 1
                else:
                    parsed_id = _ebml_id_buf(memoryview(cb), p, e_end)
                    if parsed_id is None:
                        return None
                    cid, p = parsed_id
                if p >= e_end:
                    return None
                csb = cb[p]
                if csb & 0x80 and csb != 0xFF:
                    csz = csb & 0x7F
                    p += 1
                else:
                    parsed_sz = _ebml_size_buf(memoryview(cb), p, e_end)
                    if parsed_sz is None or parsed_sz[0] is None:
                        return None
                    csz, p = parsed_sz
                ce = p + csz
                if ce > e_end:
                    return None
                if cid == 0xB3 and csz <= 8:  # CueTime
                    cue_time = from_bytes(cb[p:ce], "big")
                elif cid == 0xB7:  # CueTrackPositions
                    q = p
                    while q < ce:
                        qb0 = cb[q]
                        if qb0 & 0x80:
                            pid = qb0
                            q += 1
                        else:
                            parsed_id = _ebml_id_buf(memoryview(cb), q, ce)
                            if parsed_id is None:
                                return None
                            pid, q = parsed_id
                        if q >= ce:
                            return None
                        qsb = cb[q]
                        if qsb & 0x80 and qsb != 0xFF:
                            qsz = qsb & 0x7F
                            q += 1
                        else:
                            parsed_sz = _ebml_size_buf(memoryview(cb), q, ce)
                            if parsed_sz is None or parsed_sz[0] is None:
                                return None
                            qsz, q = parsed_sz
                        qe = q + qsz
                        if qe > ce:
                            return None
                        if pid == 0xF7 and 1 <= qsz <= 8 and from_bytes(cb[q:qe], "big") == video_track:
                            matches_video = True
                        q = qe
                p = ce
            if matches_video and cue_time is not None:
                keyframes.append(cue_time * tick)
        c_pos = e_end
    return keyframes or None


def _keyframes_to_index(keyframes: list[float], duration: float) -> _Indexed | None:
    """Turn sorted video keyframe presentation times into guarded ``(boundaries, seeks)`` and the first one's time."""
    if not keyframes:
        return None
    cleaned: list[float] = []
    for t in sorted(keyframes):
        if not math.isfinite(t) or t < -0.1 or t >= duration:
            return None
        t = max(0.0, t)
        if not cleaned or t > cleaned[-1] + 1e-6:
            cleaned.append(t)
    if not cleaned or cleaned[0] > 0.1:
        return None
    requests = [float(t + 1) for t in range(SEGMENT_SECONDS, math.ceil(duration), SEGMENT_SECONDS)
                if t + 3 < duration]
    if not requests:
        return _Indexed((0.0, duration), (0.0,), cleaned[0])
    if duration > SEGMENT_SECONDS * 3 and len(cleaned) < 2:
        return None

    boundaries, seeks = [0.0], [0.0]
    for req in requests:
        r = req
        idx = -1
        for _ in range(4):
            i_lo = bisect.bisect_right(cleaned, r - 0.5) - 1
            i_hi = bisect.bisect_right(cleaned, r) - 1
            if i_lo >= 0 and i_lo == i_hi:
                idx = i_hi
                break
            r += 0.5
        else:
            return None  # ambiguous keyframe/preroll boundary: fall back to ffprobe
        kf = cleaned[idx]
        nxt = cleaned[idx + 1] if idx + 1 < len(cleaned) else duration
        if nxt <= r + 0.01:
            return None
        if kf > boundaries[-1] + 0.25:
            boundaries.append(kf)
            seeks.append(r)
    boundaries.append(duration)
    if any(b - a > 60 for a, b in pairwise(boundaries)):
        return None
    if any(boundaries[i + 1] <= value for i, value in enumerate(seeks)):
        return None
    return _Indexed(boundaries, seeks, cleaned[0])


def _fast_copy_index(path: Path, duration: float) -> _Indexed | None:
    """Fast (<20 ms) Python keyframe index from MP4 ``moov/stss`` or MKV ``Cues``; None to fall back to ffprobe."""
    try:
        file_size = path.stat().st_size
        if file_size < 16:
            return None
        with path.open("rb") as fh:
            magic = fh.read(4)
            if len(magic) < 4:
                return None
            keyframes = (_mkv_keyframes(fh, file_size) if magic == b"\x1a\x45\xdf\xa3"
                         else _mp4_keyframes(fh, file_size))
    except (OSError, ValueError, struct.error, OverflowError):
        return None
    if not keyframes:
        return None
    return _keyframes_to_index(keyframes, duration)


def _probe_lead(path: Path, timeout: float, prefix: tuple[str, ...] = ()) -> float:
    """ffprobe's display time of the film's first video packet (its first keyframe) when 0 to 0.1 s, else 0.0 (the
    index's own clock, as before December 24). Raises ``subprocess.TimeoutExpired`` only: a slow disk is no verdict."""
    if timeout <= 0:
        raise subprocess.TimeoutExpired("ffprobe", timeout)
    try:
        out = subprocess.run(  # noqa: S603 - fixed argv, already confined media path
            [*prefix, shutil.which("ffprobe") or "ffprobe", "-v", "error", *transcode.input_protocols(path),
             "-select_streams", "v:0", "-read_intervals", "%+#1", "-show_packets",
             "-show_entries", "packet=pts_time,flags", "-of", "json", str(path)], capture_output=True,
            timeout=timeout, check=True)
        packet = json.loads(out.stdout)["packets"][0]
        value = float(packet["pts_time"])
    except subprocess.TimeoutExpired:
        raise
    except (subprocess.SubprocessError, OSError, ValueError, TypeError, KeyError, IndexError):
        return 0.0
    return value if "K" in packet.get("flags", "") and 0.0 < value <= 0.1 else 0.0


def _film_lead(path: Path, duration: float, timeout: float, prefix: tuple[str, ...] = ()) -> float:
    """The first video keyframe's time for an index stored before December 24: from the container's own keyframe list
    when it has one (<20 ms), else one ffprobe packet."""
    fast = _fast_copy_index(path, duration)
    if fast is not None:
        return fast.lead or 0.0
    return _probe_lead(path, timeout, prefix)


def _copy_index(path: Path, duration: float, budget: float = PLAY_INDEX_SECONDS,
                prefix: tuple[str, ...] = ()) -> _Indexed:
    """Resolve copied GOP boundaries without scanning/decoding the whole movie.

    Fast path: parse MP4/M4V/MOV ``moov`` (``stss``/``stts``/``ctts``/``elst``) or Matroska/MKV ``Cues`` directly in
    Python (<20 ms, 1-2 disk seeks). Falls back to chunked ``ffprobe`` (bounded below Linux ``MAX_ARG_STRLEN`` so
    long >7 h media never trips ``E2BIG``) only when container keyframe metadata is absent or malformed.
    """
    requests = [float(t + 1) for t in range(SEGMENT_SECONDS, math.ceil(duration), SEGMENT_SECONDS)
                if t + 3 < duration]
    fast = _fast_copy_index(path, duration)
    if fast is not None:
        return fast
    if not requests:
        return _Indexed((0.0, duration), (0.0,))
    deadline = time.monotonic() + budget

    def read(points):
        values: list[float] = []
        for start_i in range(0, len(points), _FFPROBE_INTERVAL_CHUNK):
            remaining_s = deadline - time.monotonic()
            if remaining_s <= 0:
                raise subprocess.TimeoutExpired("ffprobe", budget)
            chunk = points[start_i:start_i + _FFPROBE_INTERVAL_CHUNK]
            intervals = ",".join(f"{t:.6f}%+#1" for t in chunk)
            out = subprocess.run(  # noqa: S603 - fixed argv, already confined media path
                [*prefix, shutil.which("ffprobe") or "ffprobe", "-v", "error", *transcode.input_protocols(path),
                 "-select_streams", "v:0", "-read_intervals", intervals, "-show_packets", "-show_format",
                 "-show_entries", "format=start_time:packet=pts_time,flags",
                 "-of", "json", str(path)], capture_output=True,
                timeout=remaining_s, check=True)
            payload = json.loads(out.stdout)
            source_start = float(payload.get("format", {}).get("start_time", "nan"))
            if not math.isfinite(source_start) or abs(source_start) > 0.1:
                raise ValueError("Nonzero source timeline needs exact interval encoding")
            packets = payload["packets"]
            if len(packets) != len(chunk):
                raise ValueError("Incomplete keyframe index")
            chunk_values = [float(p["pts_time"]) for p in packets]
            if any("K" not in p.get("flags", "") for p in packets) or any(
                    not math.isfinite(t) or t < 0 or t >= duration for t in chunk_values):
                raise ValueError("Invalid keyframes")
            values.extend(chunk_values)
        return values

    packets = read([t for value in requests for t in (value - 0.5, value)])
    starts = packets[1::2]
    ambiguous = [i for i in range(len(requests)) if abs(packets[2 * i] - starts[i]) > 0.001]
    for _ in range(3):
        if not ambiguous:
            break
        values = read([requests[i] + 0.5 for i in ambiguous])
        remaining = []
        for i, value in zip(ambiguous, values, strict=True):
            requests[i] += 0.5
            if abs(value - starts[i]) > 0.001:
                remaining.append(i)
            starts[i] = value
        ambiguous = remaining
    if ambiguous:
        raise ValueError("Ambiguous keyframe/preroll boundary")
    boundaries, seeks = [0.0], [0.0]
    for i, requested in enumerate(requests):
        at = starts[i]
        if at > boundaries[-1] + 0.25:
            boundaries.append(at)
            seeks.append(requested)
    boundaries.append(duration)
    if any(b - a > 60 for a, b in pairwise(boundaries)):
        raise ValueError("GOPs too long for bounded native fragments")
    if any(boundaries[i + 1] <= value for i, value in enumerate(seeks)):
        raise ValueError("Invalid copied-fragment endpoint")
    try:
        lead = _probe_lead(path, deadline - time.monotonic(), prefix)
    except subprocess.TimeoutExpired:
        lead = None  # the index is good; the first keyframe's time is read again on a later Play or by warmup
    return _Indexed(boundaries, seeks, lead)


def use_db(db: Any) -> None:
    """Keep keyframe indexes in SQLite (the probe_cache table), so a restart does not index a film again."""
    global _db
    _db = db


def _index_key(key: tuple) -> str:
    return json.dumps(["vod-index", *key])


def _keep(key: tuple, indexed: tuple[tuple[float, ...], tuple[float, ...]]) -> None:
    _indexes[key] = indexed
    _indexes.move_to_end(key)
    while len(_indexes) > 64:
        _indexes.popitem(last=False)


def _load_index(key: tuple) -> tuple[tuple[float, ...], tuple[float, ...]] | None:
    if _db is None:
        return None
    with contextlib.suppress(Exception), _db.connect() as conn:
        row = conn.execute("SELECT plan FROM probe_cache WHERE cache_key=?", (_index_key(key),)).fetchone()
        if row is not None:
            stored = json.loads(row["plan"])
            boundaries, seeks = tuple(map(float, stored["boundaries"])), tuple(map(float, stored["seeks"]))
            if not boundaries:  # #160: a verdict stored without its reason may be a passing failure: one new look
                return _NO_COPY if stored.get("reason") else None
            lead = stored.get("lead")  # absent: stored before December 24, ``_index`` reads it once
            return _Indexed(boundaries, seeks, None if lead is None else float(lead))
    return None


def _index_plan(indexed: tuple[tuple[float, ...], tuple[float, ...]], reason: str | None = None) -> dict[str, Any]:
    plan: dict[str, Any] = {"boundaries": indexed[0], "seeks": indexed[1]}
    if reason:
        plan["reason"] = reason  # a stored "no copy" keeps why, so ``_load_index`` trusts it (#160)
    lead = getattr(indexed, "lead", 0.0)
    if lead is not None:  # unknown (slow disk): no key, so ``_index``/warmup read it again later
        plan["lead"] = lead
    return plan


def _store_index(key: tuple, indexed: tuple[tuple[float, ...], tuple[float, ...]], reason: str | None = None) -> None:
    if _db is not None:  # a cache: never fail playback over it
        with contextlib.suppress(Exception), _db.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO probe_cache(cache_key, plan, created_at) VALUES(?,?,?)",
                         (_index_key(key), json.dumps(_index_plan(indexed, reason)), time.time()))
            conn.execute("DELETE FROM probe_cache WHERE cache_key LIKE '[\"vod-index\",%' AND cache_key NOT IN "
                         "(SELECT cache_key FROM probe_cache WHERE cache_key LIKE '[\"vod-index\",%' "
                         "ORDER BY created_at DESC LIMIT ?)", (VOD_INDEX_STORE_ENTRIES,))


def _rest_key(key: tuple) -> str:
    return json.dumps(["vod-index-rest", *key])  # not matched by the vod-index prune's '["vod-index",%'


def _resting(key: tuple) -> dict[str, float] | None:
    """The film's stored rest (``tries``, ``until``) after background reads that ran out of time, or None."""
    if _db is None:
        return None
    with contextlib.suppress(Exception), _db.connect() as conn:
        row = conn.execute("SELECT plan FROM probe_cache WHERE cache_key=?", (_rest_key(key),)).fetchone()
        if row is not None:
            stored = json.loads(row["plan"])
            return {"tries": int(stored["tries"]), "until": float(stored["until"])}
    return None


def _rest(key: tuple, before: dict[str, float] | None) -> None:
    """One more background read ran out of its whole budget: rest the film for the next step (cache, never fails)."""
    if _db is None:
        return
    tries = (before["tries"] if before else 0) + 1
    now = time.time()
    wait = INDEX_REST_SECONDS[tries - 1] if tries <= len(INDEX_REST_SECONDS) else INDEX_REST_MAX
    with contextlib.suppress(Exception), _db.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO probe_cache(cache_key, plan, created_at) VALUES(?,?,?)",
                     (_rest_key(key), json.dumps({"tries": tries, "until": now + wait, "at": now}), now))
        conn.execute("DELETE FROM probe_cache WHERE cache_key LIKE '[\"vod-index-rest\",%' AND cache_key NOT IN "
                     "(SELECT cache_key FROM probe_cache WHERE cache_key LIKE '[\"vod-index-rest\",%' "
                     "ORDER BY created_at DESC LIMIT ?)", (VOD_INDEX_REST_ENTRIES,))


def _why(exc: BaseException) -> str:
    """A log reason without the file's path (an OSError's and ffprobe's own messages carry it)."""
    if isinstance(exc, OSError):
        return f"{type(exc).__name__} errno {exc.errno}"
    if isinstance(exc, subprocess.CalledProcessError):
        return f"ffprobe exit {exc.returncode}"
    return f"{type(exc).__name__}: {str(exc)[:160]}"


async def _index(path: Path, duration: float, stamp: tuple[int, float] | None, budget: float,
                 prefix: tuple[str, ...] = (), media_id: int | None = None,
                 ) -> tuple[tuple[float, ...], tuple[float, ...]] | None:
    """The film's copied-fragment index (``_NO_COPY`` when it has none), or None when not known in ``budget``.

    Only a verdict on the film's own keyframes (a ValueError, or ffprobe output without the fields) is stored as
    ``_NO_COPY``. A read that failed (an OSError, ffprobe exiting nonzero) says nothing about the film: like a
    timeout it returns None, stores nothing, and the background pass rests the film and reads it again (#160).
    A "no copy" stored before that, without its reason, reads as unknown: the film gets one new look."""
    if stamp is None:
        st = await asyncio.to_thread(path.stat)
        stamp = (st.st_size, st.st_mtime)
    key = (str(path), int(stamp[0]), float(stamp[1]), duration)
    indexed = _indexes.get(key) or await asyncio.to_thread(_load_index, key)
    reason = None
    if indexed is None:
        if budget < AHEAD_INDEX_SECONDS and await asyncio.to_thread(_resting, key) is not None:
            return None  # #91: the background pass ran out of 300 s on this film; 3 s at Play cannot do better
        try:
            async with _index_slots:
                indexed = await asyncio.to_thread(_copy_index, path, duration, budget, prefix)
        except subprocess.TimeoutExpired:
            return None  # a slow disk, not a verdict: the background pass tries again with more time
        except (subprocess.SubprocessError, OSError) as exc:
            log.warning("Native VOD copy index unreadable this time; using exact interval encoding, read again later",
                        extra={"media": media_id, "reason": _why(exc)})
            return None  # #160: a passing read or ffprobe failure, not a verdict: never stored for good
        except (ValueError, TypeError, KeyError) as exc:
            reason = _why(exc)
            log.warning("Ambiguous native VOD copy index; using exact interval encoding",
                        extra={"media": media_id, "reason": reason})
            indexed = _NO_COPY
        await asyncio.to_thread(_store_index, key, indexed, reason)
    elif getattr(indexed, "lead", 0.0) is None:
        # December 24: stored before the first keyframe's time was. Read just that (the container's keyframe list, else
        # one ffprobe packet) and store it; a slow disk plays this session on the old clock and leaves it for later.
        try:
            async with _index_slots:
                indexed = _Indexed(*indexed, await asyncio.to_thread(_film_lead, path, duration, budget, prefix))
            await asyncio.to_thread(_store_index, key, indexed)
        except subprocess.TimeoutExpired:
            return _Indexed(*indexed, 0.0)
        except Exception:  # noqa: BLE001 - never fail Play over the first keyframe's time: old clock, store nothing
            log.warning("First keyframe time unreadable; playing this session from 0.0", exc_info=True)
            return _Indexed(*indexed, 0.0)
    _keep(key, indexed)
    return indexed


async def index_ahead(path: Path, info: dict[str, Any], stamp: tuple[int, float],
                      prefix: tuple[str, ...] = (), media_id: int | None = None) -> bool:
    """Build and store a copyable film's keyframe index before anyone presses Play. True: an index was read.

    Bounded to 1 concurrent background job via ``_ahead_index_slots`` so live Play always has a free slot on
    ``_index_slots`` (cap 2) and never queues behind background indexing.
    """
    duration = transcode._float(info.get("duration"))
    if not info.get("copy_video") or duration is None or duration > MAX_DURATION:
        return False
    key = (str(path), int(stamp[0]), float(stamp[1]), duration)
    stored = _indexes.get(key) or await asyncio.to_thread(_load_index, key)
    if stored is not None and getattr(stored, "lead", 0.0) is not None:
        return False  # December 24: an index stored without its first keyframe's time is read again (``_index``)
    rest = await asyncio.to_thread(_resting, key)
    if rest is not None and rest["until"] > time.time():
        return False  # #91: resting after a read that ran out of time; no ffprobe until the rest is over
    async with _ahead_index_slots:
        indexed = await _index(path, duration, stamp, AHEAD_INDEX_SECONDS, prefix, media_id)
    if indexed is None:  # a timeout of the whole AHEAD_INDEX_SECONDS, or a failed read (#160): rest, then again
        await asyncio.to_thread(_rest, key, rest)
    return indexed is not None


async def keyframe_before(path: Path, stamp: tuple[int, float], duration: float | None,
                          at: float) -> tuple[float, float] | None:
    """From a stored keyframe index only (never probing): ``(seek, keyframe)``, where reading a copy from ``seek``
    starts it at ``keyframe``, the last indexed keyframe at or before ``at``. None when the film has no index yet.
    The event-HLS path uses it instead of an ffprobe lookup before every copied-video session."""
    if duration is None or at <= 0:
        return None
    key = (str(path), int(stamp[0]), float(stamp[1]), duration)
    indexed = _indexes.get(key) or await asyncio.to_thread(_load_index, key)
    if not indexed or indexed == _NO_COPY:
        return None
    _keep(key, indexed)
    boundaries, seeks = indexed
    i = max(0, bisect.bisect_right(boundaries, at, hi=len(seeks)) - 1)
    return seeks[i], boundaries[i]


def _ghost_sessions(account: str, owner: str, media_id: int | None, client_id: str,
                    keep: Collection[str] = (), number: int = 0) -> set[str]:
    """Running native-VOD sessions owned by this same caller to supersede on a non-warm start. Raises
    ``transcode.StaleStart`` when a newer start from this same screen came in (#185 r2, ``transcode.fence_start``)."""
    transcode.fence_start(account, owner, client_id, number)
    if channels.ahead():
        return set()  # batch 8: a channel's next title supersedes nothing (docs/CHANNELS.md)
    return {
        s.id for s in _sessions.values()
        if s.id not in keep and transcode.is_ghost(
            account=account, signin=owner, media_id=media_id, client_id=client_id,
            session_account=s.account, session_signin=s.owner,
            session_media_id=s.media_id, session_client_id=s.client_id,
        )
    }


def _grid(duration: float) -> tuple[float, ...]:
    """A conversion's fragment boundaries: every SEGMENT_SECONDS, the last fragment running to the end. Bugfinder
    #250/#251 (docs/STREAMING.md "December 27: the empty last piece"): a cut within TAIL_SECONDS of the end is
    dropped, as the copy index drops it, so no fragment is a sliver. Media 89 (3702.144 s) listed a 0.144 s
    fragment 617; a run started there wrote a 24-byte piece with no frame, and the phone got 422 every 4-8 s."""
    cuts = [float(t) for t in range(SEGMENT_SECONDS, math.ceil(duration), SEGMENT_SECONDS)
            if t + TAIL_SECONDS < duration]
    return (0.0, *cuts, duration)


def _grid_keyframes(boundaries: tuple[float, ...], begin: float) -> str:
    """A conversion run's ``-force_key_frames`` from ``begin`` (run time 0): the grid's keyframes up to the last
    listed boundary and none after it (#250/#251), so the muxer makes no unlisted piece of a joined tail and the last
    listed fragment keeps the film's final frames."""
    last = boundaries[-2] - begin + TAIL_SECONDS
    return f"expr:if(lt(t,{last:.3f}),gte(t,n_forced*{SEGMENT_SECONDS}),0)"


# #250/#251: only the grid's forced keyframes may start a piece. The muxer cuts at any keyframe 6 s or more into a
# piece, and the joined last piece runs up to 9 s: a scene change (libx264 veryfast) or the default 250-frame GOP
# (8.3 s at 30 and 60 fps) there wrote an unlisted piece and cut the listed one short (measured on local clips).
GRID_ONLY_KEYFRAMES = ("-sc_threshold", "0", "-g", "9999")
# h264_nvenc ignores -sc_threshold and keeps its own scene-change keyframes (IDR, which the muxer cuts at): an unlisted
# piece again on 6 of 8 local nvenc runs. -no-scenecut 1 stops them (measured: keyframes only on the grid, same size).
NVENC_GRID_ONLY = ("-no-scenecut", "1")


async def start(path: Path, info: dict[str, Any], start_at: float, audio: int, root: Path,
                stamp: tuple[int, float] | None = None, owner: str = "", media_id: int | None = None,
                account: str = "", warm: bool = False, all_audio: bool = False,
                client_id: str = "", exact_start: bool = False, number: int = 0, apple: bool = False,
                lan: bool = False) -> VodSession:
    """``account``: who asks; past its share (``transcode.account_room``) one of its sessions is stopped for this
    one, or AccountLimit is raised. ``all_audio`` (day 25): every soundtrack, when ``transcode.every_audio`` allows.

    ``warm`` (day 14, ``transcode.WARM_KEEP_SECONDS``): a seamless quality switch; this screen's own session of this
    film plays on while this one starts, outside the account's count, and ends at the switch or after the bound."""
    global _starting
    counted = not channels.ahead()  # batch 8: a channel's next title holds no one's download-ahead (``starting``)
    _starting += counted
    key = next(_start_keys)
    # Day-14 review P2: at most one, the one this screen fetched from last (``transcode.warm_pick``).
    keep = frozenset(transcode.warm_pick(account, owner, {
        s.id: _heard(s) for s in _sessions.values() if s.owner == owner and s.account == account
        and s.media_id == media_id})) if warm else frozenset()
    try:
        vod_ghosts = frozenset() if warm else frozenset(_ghost_sessions(account, owner, media_id, client_id, keep,
                                                                        number))
        _victim_kept(account, owner, None, keep, vod_ghosts)  # refused before the index work, when it would be anyway
        _starting_by[key] = (account, owner)
        if keep:
            transcode._warm_starting[key] = (owner, keep)  # day 16 (PT-53): one place of this screen meanwhile
        if _start is _START_DEFAULT:
            session = await _start(path, info, start_at, audio, root, stamp, owner, account, key, keep, all_audio,
                                   media_id=media_id, client_id=client_id, warm=warm,
                                   **({"exact_start": True} if exact_start else {}),
                                   **({"number": number} if number else {}))
        else:
            session = await _start(path, info, start_at, audio, root, stamp, owner, account, key, keep, all_audio)
        session.media_id = media_id
        if client_id and not session.client_id:
            session.client_id = client_id
        if exact_start and not session.exact_start:
            session.exact_start = True
        session.lan = lan  # PR A (F3): before anyone has its link
        if apple:
            session.apple = True  # 12-28: how far its first resumed encoder goes back (``_start_back``)
        return session
    finally:
        _starting -= counted
        _starting_by.pop(key, None)
        transcode._warm_starting.pop(key, None)


def _held(account: str, keep: Collection[str] = (), gone: Collection[str] = ()) -> list[transcode.Held]:
    """This account's sessions but ``keep`` and ``gone`` as ``transcode.account_room``'s ``held``."""
    return [(s.id, s.owner, s.last_fragment, s.created) for s in _sessions.values()
            if s.account == account and s.id not in keep and s.id not in gone]


def _account_victim(account: str, owner: str, key: int | None = None,
                    keep: Collection[str] = (), gone: Collection[str] = ()) -> VodSession | None:
    """The session this account gives up for one more (``transcode.account_room``), or None. Its other starts under
    way (all but ``key``, this one) hold places too: a phone's second tap while its first film is still starting
    (the keyframe index takes up to PLAY_INDEX_SECONDS) is refused with 503 rather than started alongside it. Before,
    whichever finished last replaced the other, so the film tapped first could stop the one tapped second. ``keep``:
    this screen's sessions a warm switch plays on (day 14), neither counted nor stopped."""
    starting = [by for k, (who, by) in _starting_by.items() if who == account and k != key]
    victim = transcode.account_room("vod", account, owner, _held(account, keep, gone),
                                    transcode.ACCOUNT_STREAMS, len(starting), starting, PLAYING_SECONDS,
                                    keeping=any(sid in _sessions and sid not in gone for sid in keep))  # day 16 (PT-53)
    return _sessions[victim] if victim is not None else None


def _heard(session: VodSession) -> float:
    """When this session's player last asked for a fragment to play, or -inf when it was sent none since it began or
    was revived (day-14 review: ``transcode.warm_pick`` and ``transcode.end_kept``)."""
    return session.last_fragment if session.served else -math.inf


def heard(session_id: str) -> float | None:
    """``transcode.end_kept``'s ``heard`` for native VOD: None when the session is gone (stopped or parked)."""
    session = _sessions.get(session_id)
    return None if session is None else _heard(session)


def _victim_kept(account: str, owner: str, key: int | None,
                 keep: frozenset[str], gone: Collection[str] = ()) -> tuple[VodSession | None, frozenset[str]]:
    """``_account_victim`` with a warm switch's ``keep`` (day 14), and the ``keep`` that holds: none when the account
    or the server can't make room beside it (the start then goes on as without ``warm``: its own session goes).

    Day 16 (PT-53): and none when beside it the account would stop another screen's session (a TV mid-switch: its new
    one) that the same start without ``warm`` leaves alone: a warm switch never stops another screen."""
    live_count = sum(1 for sid in _sessions if sid not in gone)
    if keep:
        try:
            victim = _account_victim(account, owner, key, keep, gone)
            if victim is not None and victim.owner != owner and _plain_spares(account, owner, key, gone):
                pass  # without warm only this screen's own goes
            elif live_count - (victim is not None) < transcode.MAX_HLS_SESSIONS:
                return victim, keep
        except (transcode.TranscodeBusy, transcode.AccountLimit):
            pass
    return _account_victim(account, owner, key, gone=gone), frozenset()


def _plain_spares(account: str, owner: str, key: int | None, gone: Collection[str] = ()) -> bool:
    """Day 16 (PT-53): would this screen's start without ``warm`` stop none of its account's other screens' sessions
    (its own goes instead)? False when that start would be refused."""
    try:
        plain = _account_victim(account, owner, key, gone=gone)
    except (transcode.TranscodeBusy, transcode.AccountLimit):
        return False
    return plain is None or plain.owner == owner


def starting(other_than: str) -> bool:
    """Is someone other than this session starting a film? Its first fragments go before download-ahead."""
    if _starting:
        return True
    now = time.monotonic()
    # Day 26: a revival no fragment has been asked of yet (``resume``: a /stats poll or a playlist woke it) starts
    # nothing: it held every other member's download-ahead for 15 s (production, 2026-11-27 02:41:57).
    return any(s.id != other_than and s.served < STARTED_FRAGMENTS and now - s.created < START_PRIORITY_SECONDS
               and s.resume != "revived" and not channels.is_ahead(s.id) for s in _sessions.values())


def _cap_ahead(owner: str, taken: Collection[str] = ()) -> VodSession | None:
    """Batch 8 (docs/CHANNELS.md "The next title, ready"): at MAX_HLS_SESSIONS, a channel's next title made ahead for
    another screen (no player has asked it for a fragment yet) gives its place before anyone's start is refused; the
    oldest first. None for a start that is itself ahead, and never the caller's own screen's (it lets its own go)."""
    if channels.ahead():
        return None
    return next((s for s in _sessions.values()
                 if channels.is_ahead(s.id) and s.owner != owner and s.id not in taken), None)


def _spare_or_busy(owner: str, ghosts: Collection[str], victim: VodSession | None) -> VodSession | None:
    """The cap check taken with the table update (no await between): None when there is room; at the cap, the ahead
    session that gives its place (``_cap_ahead``), or TranscodeBusy when there is none."""
    if len(_sessions) - len(ghosts) - (victim is not None) < transcode.MAX_HLS_SESSIONS:
        return None
    spare = _cap_ahead(owner, {*ghosts, *([victim.id] if victim is not None else [])})
    if spare is None:
        raise transcode.TranscodeBusy("All native playback sessions are in use; try again shortly")
    return spare


async def _start(path: Path, info: dict[str, Any], start_at: float, audio: int, root: Path,
                 stamp: tuple[int, float] | None, owner: str = "", account: str = "",
                 key: int | None = None, keep: frozenset[str] = frozenset(), all_audio: bool = False,
                 *, media_id: int | None = None, client_id: str = "", warm: bool = False,
                 exact_start: bool = False, number: int = 0) -> VodSession:
    duration = transcode._float(info.get("duration"))
    if duration is None or duration > MAX_DURATION:
        raise transcode.TranscodeUnavailable("The movie has no reliable full duration")
    # Account for this caller's own ghost(s) before checking MAX_HLS_SESSIONS so a force-quit + reopen at cap
    # supersedes its own ghost instead of returning 503.
    vod_ghosts = set() if warm else _ghost_sessions(account, owner, media_id, client_id, keep, number)
    if len(_sessions) - len(vod_ghosts) >= transcode.MAX_HLS_SESSIONS and (spare := _cap_ahead(owner)) is not None:
        log.info("a channel's next title gave its place to a start", extra={"session": spare.id})
        channels.ahead_ended(spare.id)
        await stop(spare.id)
        vod_ghosts = set() if warm else _ghost_sessions(account, owner, media_id, client_id, keep, number)
    if len(_sessions) - len(vod_ghosts) >= transcode.MAX_HLS_SESSIONS:
        raise transcode.TranscodeBusy("All native playback sessions are in use; try again shortly")
    indexed = None
    if info["copy_video"]:
        indexed = await _index(path, duration, stamp, PLAY_INDEX_SECONDS, media_id=media_id)
        if indexed is None:
            log.info("keyframe index not ready in time; converting this session", extra={"path": path.name})
        if not indexed or indexed == _NO_COPY:
            indexed = None
            info = info | {"copy_video": False}
    lead = 0.0
    if indexed is not None:
        boundaries, seeks = indexed
        lead = getattr(indexed, "lead", 0.0) or 0.0
    else:
        boundaries = _grid(duration)
        seeks = boundaries[:-1]
    # Re-evaluate ghosts after the await (atomic with slot check and table update below).
    vod_ghosts = set() if warm else _ghost_sessions(account, owner, media_id, client_id, keep, number)
    hls_ghosts = set() if warm or not client_id else transcode._ghost_hls(account, owner, media_id, client_id, keep)
    # The account's share, checked and taken with the server's in one step (no await between them): its replaced
    # session leaves the table here and is stopped once this one is in. Day 14: a warm switch's own session stays.
    victim, keep = _victim_kept(account, owner, key, keep, vod_ghosts)
    spare = _spare_or_busy(owner, vod_ghosts, victim)
    session = VodSession(secrets.token_hex(12), path, info, audio, root, boundaries,
                         max(0.0, min(start_at, duration - 0.1)), seeks, owner=owner, client_id=client_id,
                         account=account, media_id=media_id, size=int(stamp[0]) if stamp else 0,
                         all_audio=transcode.every_audio(info, all_audio),
                         exact_start=exact_start, lead=lead)  # after a missing index made it convert
    stepped: VodSession | None = None
    ghost_sessions = [_sessions[gid] for gid in vod_ghosts if gid in _sessions]
    if transcode.optional_low(info):
        # Day 9: low of a film auto copies holds one GPU session for the session's life, in this same step (nothing
        # awaited since the checks above). The superseded ghost's or replaced session's hold passes on (the same
        # screen's next low); with none free, NoFreeGpu, and the route plays the copy. Day 19: a CPU low (a NAS
        # without a GPU) holds its slot (``transcode.CpuHold``) the same way.
        cpu = bool(info.get(transcode.CPU_LOW))
        held = None
        awaited_hls = False
        for g in ghost_sessions:
            existing = transcode._gpu_holds.get(g.id)
            if existing is not None and existing.live and isinstance(existing, transcode.CpuHold) == cpu:
                held = transcode.move_hold(g.id, session.id)
                if held is not None:
                    break
        if held is None and victim is not None:
            held = transcode.move_hold(victim.id, session.id)
        if held is None:
            held = transcode.hold_cpu(session.id) if cpu else transcode.hold_encode(session.id)
        if held is None:
            # Stop this caller's own encoding Event-HLS ghost(s) before refusing when doing so can free a slot.
            enc_hls_ghosts = {
                gid for gid in hls_ghosts
                if (s := transcode._hls.get(gid)) is not None and s.encoding
            }
            if enc_hls_ghosts:
                gpu_hls_ghosts = {
                    gid for gid in enc_hls_ghosts
                    if (s := transcode._hls.get(gid)) is not None and s.process is not None
                    and s.process.returncode is None
                    and getattr(s.process, "encoder", gpu.CPU) in gpu.GPU_ENCODERS
                }
                gstat = gpu.status()
                gpu_can_fit = cpu or (
                    gstat["encode"] and gstat["active"] - len(gpu_hls_ghosts) < gstat["max_sessions"]
                )
                if (gpu_can_fit and transcode.encodes_in_use(enc_hls_ghosts) < transcode.max_hls_encodes()
                        and transcode.leaves_encode_slot(enc_hls_ghosts)):
                    for gid in list(enc_hls_ghosts):
                        if gid in transcode._hls:
                            log.info("hls ghost session superseded by same caller", extra={"session": gid})
                            await transcode.stop_hls(gid)
                            awaited_hls = True
                        hls_ghosts.discard(gid)
                    held = transcode.hold_cpu(session.id) if cpu else transcode.hold_encode(session.id)
        if held is None:
            # Dry-run feasibility before reclaiming any other user's parked Event-HLS encode so a refusal (NVENC
            # still full or leaves_encode_slot() still False) never destroys parked sessions for nothing.
            parked_all = transcode._parked_event_encodes()
            parked_gpu = transcode._parked_gpu_encodes()
            parked_gpu_ids = {s.id for s in parked_gpu}
            parked_all_ids = {s.id for s in parked_all}
            if parked_all:
                gstat = gpu.status()
                nvenc_full = not cpu and gstat["encode"] and gstat["active"] >= gstat["max_sessions"]
                gpu_can_fit = cpu or (
                    gstat["encode"] and gstat["active"] - len(parked_gpu_ids) < gstat["max_sessions"]
                )
                can_reclaim = (
                    gpu_can_fit
                    and transcode.encodes_in_use(parked_all_ids) < transcode.max_hls_encodes()
                    and transcode.leaves_encode_slot(parked_all_ids)
                )
                if can_reclaim:
                    candidates = (
                        sorted(parked_gpu, key=lambda s: s.last_access)
                        if nvenc_full
                        else sorted(parked_all, key=lambda s: (s.id not in parked_gpu_ids, s.last_access))
                    )
                    for parked_hls in candidates:
                        if parked_hls.id in transcode._hls:
                            log.info("parked hls encode reclaimed for native low", extra={"session": parked_hls.id})
                            await transcode.stop_hls(parked_hls.id)
                            awaited_hls = True
                        held = transcode.hold_cpu(session.id) if cpu else transcode.hold_encode(session.id)
                        if held is not None:
                            break
        if held is None:
            taken = _take_own_hold(account, owner, keep, session.id, cpu)
            if taken is None:
                # day 10: LOW_KEPT when only the last slot was left
                raise transcode.NoFreeGpu(transcode.cpu_hold_refusal() if cpu else transcode.hold_refusal())
            stepped, held = taken
        if awaited_hls:
            try:
                vod_ghosts = set() if warm else _ghost_sessions(account, owner, media_id, client_id, keep, number)
                victim, keep = _victim_kept(account, owner, key, keep, vod_ghosts)
                spare = _spare_or_busy(owner, vod_ghosts, victim)
                ghost_sessions = [_sessions[gid] for gid in vod_ghosts if gid in _sessions]
            except BaseException:
                transcode.drop_hold(session.id)
                raise
    unretired: list[VodSession] = []
    try:
        for g in ghost_sessions:
            if _sessions.pop(g.id, None) is not None:
                unretired.append(g)
            log.info("native ghost session superseded by same caller", extra={"session": g.id})
        if spare is not None and _sessions.pop(spare.id, None) is not None:
            channels.ahead_ended(spare.id)  # batch 8: a channel's next title gave its place (``_cap_ahead``)
            unretired.append(spare)
            log.info("a channel's next title gave its place to a start", extra={"session": spare.id})
        if victim is not None:
            # Day 16: that screen's film plays on; only when ``_spares`` gave it up (day-16 review: not any pair's).
            spare = victim.owner != owner and transcode.warm_spare(victim.id, _held(account, keep, vod_ghosts), owner,
                                                                   PLAYING_SECONDS)
            spare = spare or transcode.plays_elsewhere(victim.owner, victim.id)  # day 50: that screen plays on
            if not spare:
                transcode.replaced("vod", victim.owner, owner)
            if victim.owner != owner:  # another screen: its player is told why, and this one what it stopped (day 3)
                transcode.stopped(victim.id, "account")
                if not spare:
                    session.replaced.append(("vod", victim.owner))
            if _sessions.pop(victim.id, None) is not None:
                unretired.append(victim)
            log.info("native session replaced by another of its account's", extra={"session": victim.id})
        _sessions[session.id] = session
        if keep:
            transcode.end_kept(keep, session.id, heard, stop)  # day 14: at the switch or the bound
            transcode.warm_paired(keep, session.id)  # day 16 (PT-53): one place of its screen for the others' starts
        global _reaper, _loop
        _loop = asyncio.get_running_loop()
        if _reaper is None or _reaper.done():
            _reaper = asyncio.create_task(_reap())
        while unretired:
            old_session = unretired.pop(0)
            task = asyncio.create_task(_end(old_session))
            _retiring.add(task)
            task.add_done_callback(_retiring.discard)
            await asyncio.shield(task)
        for gid in list(hls_ghosts):
            if gid in transcode._hls:
                log.info("hls ghost session superseded by same caller", extra={"session": gid})
                await transcode.stop_hls(gid)
        if stepped is not None:
            await _stop_run(stepped)
    except BaseException:
        for rest in unretired:
            _retire_sync(rest)
        unretired.clear()
        _sessions.pop(session.id, None)
        transcode.drop_hold(session.id)
        raise
    return session


_START_DEFAULT = _start


def _take_own_hold(account: str, owner: str, keep: Collection[str], new_id: str,
                   cpu: bool) -> tuple[VodSession, gpu.Hold] | None:
    """Day 19 (server 2, docs/STREAMING.md "Day 19: server 2"): this screen's own held ``low`` (not one a warm switch
    plays on) gives its encode slot to the screen's next ``low`` when no other slot may be taken, as an event start
    replaces the screen's own sessions (``transcode.low_refused``'s dry run leaves it out the same way). The old
    session's ``low`` ends there (``step_down``): if its player still plays, it goes on with the copy. None when the
    screen holds no slot of that kind (a GPU session, or a CPU one: ``cpu``)."""
    for old in list(_sessions.values()):
        held = transcode._gpu_holds.get(old.id)
        if (owner and old.owner == owner and old.account == account and old.id not in keep and held is not None
                and held.live and isinstance(held, transcode.CpuHold) == cpu):
            moved = transcode.move_hold(old.id, new_id)
            step_down(old.id)
            log.info("native low handed its slot to the same screen's next low", extra={"session": old.id})
            return (old, moved) if moved is not None else None
    return None


def step_down(session_id: str) -> None:
    """Day 19 (PT-64): end this native session's ``low`` where it is, as ``_pace`` does for a CPU ``low`` that fell
    behind: its slot is freed (``transcode.mark_low_ended``), its run stopped, and its player's next fragment says
    X-Clearstream-Quality: auto, so it goes on with the copy at the same spot. Fragments already cached are still
    served. ``transcode._make_room`` (a required re-encode) and ``_take_own_hold`` (its screen's next ``low``)."""
    transcode.mark_low_ended(session_id)
    session = _sessions.get(session_id)
    run = session.run if session is not None else None
    if run is not None and run.proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            run.proc.kill()


def get(session_id: str) -> VodSession | None:
    return _sessions.get(session_id)


def revoke(digests: set[str] | None) -> None:
    """These sign-ins ended (security's AuthService.revoke_listeners) or were parked by a switch of account
    (park_listeners, PR A F8): their playback tokens stop now, not 6 h on. ``None``: every sign-in ended."""
    _end_now(lambda s: digests is None or s.owner in digests)


def revoke_account(username: str) -> None:
    """PR A (F1): this account was deleted, disabled, given a new password or signed out everywhere: every one of its
    films ends, by name, whatever sign-in started it (one that expired and was purged too)."""
    if username:
        _end_now(lambda s: s.account == username)


def of_account(username: str) -> list[VodSession]:
    """PR A (F2): this account's films, live and parked (``ratings`` ends the ones its new level forbids)."""
    return [s for s in [*_sessions.values(), *_parked.values()] if username and s.account == username]


def end(ids: Collection[str]) -> None:
    """PR A (F2): end these films now (``_end_now``)."""
    _end_now(lambda s: s.id in ids)


def _end_now(which: Callable[[VodSession], bool]) -> None:
    """PR A (F9): a revoked session is gone at once: out of both tables (never revived), its token spent, and its
    encoder, waiting fragments and files ended (``_retire_sync``). Was: only ``expires = 0.0``, and the encoder ran on
    to the idle limit while a fragment already asked for was still served. Round 2 (desk should-fix 1): the sign-out
    and administrator routes are plain ``def``s in a worker thread, and loop code walks both tables without a copy, so
    from a worker thread this only marks the sessions ended (``expires = 0.0``, ``closed``: refused from this moment)
    and leaves the removal from the tables and ``_retire_sync`` to the loop."""
    try:
        asyncio.get_running_loop()
        on_loop = True
    except RuntimeError:
        on_loop = False
    ended = [s for table in (_sessions, _parked) for s in list(table.values()) if which(s)]
    for session in ended:
        session.expires = 0.0
        session.closed = True
    if not ended:
        return
    if on_loop or _loop is None or _loop.is_closed():
        _remove_ended(ended)
    else:
        _loop.call_soon_threadsafe(_remove_ended, ended)
    log.info("native sessions ended with their sign-in", extra={"sessions": len(ended)})


def _remove_ended(ended: list[VodSession]) -> None:
    """``_end_now``'s second half, on the loop: out of both tables (only the very session, never a newer one under
    its id) and retired."""
    for session in ended:
        for table in (_sessions, _parked):
            if table.get(session.id) is session:
                del table[session.id]
        _retire_sync(session)


def session_count() -> tuple[int, int]:
    """Open native VOD sessions, and how many of their running encoders re-encode video."""
    return len(_sessions), sum(1 for s in _sessions.values() if s.run is not None and not s.run.copy)


def _record_ended(session: VodSession, run: _Run, ok: bool) -> bool:
    run.ended_ok = ok
    if ok:
        return False
    transcode.stopped(session.id, "encoder")
    log.warning("VOD encoder stopped after writing part of the film; the session ends there", extra={
        "code": run.proc.returncode, "media": session.media_id, "fragments": run.high + 1 - run.start})
    return True


def ended(session: VodSession) -> bool:
    """Did this session's encoder stop with an error after writing fragments (day 5, as ``transcode.encoder_ended``)?
    The fragments it wrote are still served; its /stats and anything that needs a new run answer 404 with
    X-Clearstream-Ended: encoder. Recorded once (``_from_run`` records it when the player asks past the end)."""
    if transcode._stopped.get(session.id) == "encoder":
        return True
    run = session.run
    if run is None or run.proc.returncode is None or run.high < run.start or session.closed:
        return False
    if run.ended_ok is not None:
        return not run.ended_ok
    return _record_ended(session, run, transcode.ended_well(run.proc, run.directory))


async def ended_async(session: VodSession) -> bool:
    """Async counterpart to :func:`ended`: offloads ``transcode.ended_well`` disk I/O off the event loop."""
    if transcode._stopped.get(session.id) == "encoder":
        return True
    run = session.run
    if run is None or run.proc.returncode is None or run.high < run.start or session.closed:
        return False
    if run.ended_ok is not None:
        return not run.ended_ok
    if run.proc.returncode == 0:
        return _record_ended(session, run, True)
    if not transcode.status_lost(run.proc):
        return _record_ended(session, run, False)
    ok = await asyncio.to_thread(transcode.ended_well, run.proc, run.directory)
    if session.closed or session.run is not run:
        return False
    return _record_ended(session, run, ok)


async def manifest_checked(session: VodSession) -> bytes:
    """Async wrapper for ``session.manifest()`` that checks :func:`ended_async` off the event loop first."""
    if await ended_async(session) or transcode.low_ended(session.id):
        raise transcode.HlsSessionNotFound(session.id)
    return session.manifest()


async def conversion(session: VodSession) -> str:
    """#334 (docs/IOS-PLAYBACK.md "12-28: one store per conversion"): the conversion this session's fragments come
    from, for the iPhone app's fragment store name. "copy" for a copied picture, else the encoder its runs start on,
    the quality step and a short hash of that encoder's arguments (profile, level, preset, ceiling, box, tone map), so
    a deploy that changes them names another store too. Two conversions of one film on the same piece grid never
    share a store. An encoder changed mid-session (a GPU run lost, ``transcode.mark_gpu_lost``) is not in it."""
    info = session.info
    if info.get("copy_video"):
        return "copy"
    chain = await transcode.encoders(info, session.path)
    encoder = chain[0] if chain else gpu.CPU
    # Without init_seconds: the keyframes of the first run differ per run, the rest are the same for every run.
    args = transcode._video_args(info, encoder, SEGMENT_SECONDS, True)
    return f"{encoder}{transcode.quality(info)}{hashlib.blake2s(' '.join(args).encode(), digest_size=3).hexdigest()}"


async def stats_checked(session_id: str) -> dict[str, Any] | None:
    """Async wrapper for :func:`stats` that checks :func:`ended_async` off the event loop first."""
    movie = _sessions.get(session_id)
    if movie is None or await ended_async(movie) or transcode.low_ended(session_id):
        return None
    return stats(session_id)


def stats(session_id: str) -> dict[str, Any] | None:
    """The server's side of the player's stats overlay (docs/PLAYBACK-STATS.md)."""
    movie = _sessions.get(session_id)
    # The route's 404 then says X-Clearstream-Ended (day 5), or X-Clearstream-Quality: auto (day 9).
    if movie is None or ended(movie) or transcode.low_ended(session_id):
        return None
    run = movie.run
    return {
        "timeline": "vod",
        "encoder": None if run is None else "copy" if run.copy else run.proc.encoder,
        "running": run is not None and run.proc.returncode is None,
        "exit": run.proc.returncode if run else None,
        "paused": bool(run and run.paused),
        "segment_seconds": SEGMENT_SECONDS,
        "fragments": len(movie.boundaries) - 1,
        "produced": run.high + 1 if run else 0,
        "requested": movie.wanted,
        "ahead": max(0, run.high - movie.wanted) if run else 0,
        "served": movie.served,
        # "other"/"silent" when this run's conversion plays another soundtrack or a silent one (transcode.AUDIO_STAGES),
        # else None, as event HLS's /stats (day 6): the VOD playlist is static and Apple's player reads no headers, so
        # the players' 10 s ask is how they hear it.
        "audio": transcode.audio_note(run.proc) if run else None,
        "quality": transcode.quality(movie.info),  # "auto", "low" (day 8), "720" or "1080" (#256)
        "served_bytes": movie.served_bytes,  # day 9: what the player's 10 s asks turn into a speed
        "served_seconds": round(movie.served_seconds, 3),
        "asked_ago": round(time.monotonic() - movie.asked_at, 1) if movie.asked_at else None,  # day 48 (#238)
    }


def _remember(key: tuple[str, int], fragment: tuple[bytes, bytes]) -> bool:
    global _cache_size
    size = sum(map(len, fragment))
    if size > CACHE_BYTES:
        return False
    prev = _cache.pop(key, None)
    if prev is not None:
        _cache_size -= sum(map(len, prev))
    _cache[key] = fragment
    _cache_size += size
    while _cache_size > CACHE_BYTES:
        old_key, old = _cache.popitem(last=False)
        _cache_size -= sum(map(len, old))
        owner = _sessions.get(old_key[0])
        if owner is not None:
            owner.cached_runs.pop(old_key[1], None)
    return True


def _stream_copies(session: VodSession) -> bool:
    """True when this session copies both video and audio without re-encoding (deterministic cuts across runs)."""
    if not session.info.get("copy_video"):
        return False
    tracks = session.info.get("audio") or ()
    if session.all_audio:
        return all(transcode._audio_copies(a, session.info) and a.get("codec") != "mp3" for a in tracks)
    audio = tracks[session.audio] if session.audio < len(tracks) else None
    return audio is None or (transcode._audio_copies(audio, session.info) and audio.get("codec") != "mp3")


def _boxes(data: bytes | bytearray, start: int = 0, end: int | None = None):
    """Walk ISO BMFF boxes, validating lengths before reading fields."""
    end = len(data) if end is None else end
    while start < end:
        if end - start < 8:
            raise vod_diagnostics.unavailable("Truncated movie fragment", Reason.FRAGMENT_TRUNCATED)
        size = int.from_bytes(data[start:start + 4], "big")
        header = 8
        if size == 1:
            if end - start < 16:
                raise vod_diagnostics.unavailable("Truncated movie fragment", Reason.FRAGMENT_TRUNCATED)
            size = int.from_bytes(data[start + 8:start + 16], "big")
            header = 16
        elif size == 0:
            size = end - start
        if size < header or start + size > end:
            raise vod_diagnostics.unavailable("Invalid movie fragment", Reason.FRAGMENT_INVALID)
        yield bytes(data[start + 4:start + 8]), start + header, start + size
        start += size


def _movie_timestamps(init: bytes, media: bytes, offset: float) -> bytes:
    """Place independent fMP4 decode times on one continuous movie clock.

    FFmpeg's nested HLS muxer normalizes each fragment and can apply output
    offsets twice through edit lists. Keep edit lists off and adjust only the
    spec-defined tfdt decode time and sidx presentation time in their timescales. No box
    lengths or sample offsets change (default-base-is-moof fragments).
    """
    def child(data, parent, kind):
        return next((box for box in _boxes(data, parent[1], parent[2]) if box[0] == kind), None)

    moov = next((box for box in _boxes(init) if box[0] == b"moov"), None)
    if moov is None:
        raise vod_diagnostics.unavailable("Missing movie initialization", Reason.INIT_MISSING)
    scales = {}
    try:
        for trak in _boxes(init, moov[1], moov[2]):
            if trak[0] != b"trak":
                continue
            tkhd = child(init, trak, b"tkhd")
            mdhd = child(init, child(init, trak, b"mdia"), b"mdhd")
            track = tkhd[1] + (20 if init[tkhd[1]] == 1 else 12)
            scale = mdhd[1] + (20 if init[mdhd[1]] == 1 else 12)
            scales[int.from_bytes(init[track:track + 4], "big")] = int.from_bytes(init[scale:scale + 4], "big")
        result = bytearray(media)
        found = False
        for moof in _boxes(result):
            if moof[0] == b"sidx":
                at = moof[1]
                scale = int.from_bytes(result[at + 8:at + 12], "big")
                width = 8 if result[at] == 1 else 4
                begin = at + 12
                if not scale or begin + width > moof[2]:
                    raise ValueError("Invalid segment index")
                value = int.from_bytes(result[begin:begin + width], "big") + round(offset * scale)
                result[begin:begin + width] = value.to_bytes(width, "big")
            if moof[0] != b"moof":
                continue
            for traf in _boxes(result, moof[1], moof[2]):
                if traf[0] != b"traf":
                    continue
                tfhd, tfdt = child(result, traf, b"tfhd"), child(result, traf, b"tfdt")
                track = int.from_bytes(result[tfhd[1] + 4:tfhd[1] + 8], "big")
                width = 8 if result[tfdt[1]] == 1 else 4
                at = tfdt[1] + 4
                if at + width > tfdt[2] or not scales[track]:
                    raise ValueError("Invalid decode-time box")
                value = int.from_bytes(result[at:at + width], "big") + round(offset * scales[track])
                result[at:at + width] = value.to_bytes(width, "big")
                found = True
        if not found:
            raise ValueError("No decode-time boxes")
        return bytes(result)
    except (TypeError, IndexError, KeyError, OverflowError, ValueError) as exc:
        raise vod_diagnostics.unavailable("Invalid movie timing metadata", Reason.TIMING_INVALID) from exc


async def _generate(session: VodSession, index: int) -> tuple[bytes, bytes]:
    return await asyncio.wait_for(_from_run(session, index), WORK_TIMEOUT)


def _fragment_name(index: int) -> str:
    return f"seg{index:05d}.m4s"


async def _stop_run(session: VodSession) -> None:
    run, session.run = session.run, None
    _runs.pop(session.id, None)
    if run is None:
        return
    if run.pacer is not None:
        run.pacer.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await run.pacer
    if run.pace is not None:
        run.pace.close()
    if run.proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            if run.paused:
                run.proc.send_signal(signal.SIGCONT)
            run.proc.kill()
        await run.proc.wait()
    elif callable(getattr(run.proc, "wait", None)):
        with contextlib.suppress(ProcessLookupError):
            await run.proc.wait()
    await asyncio.to_thread(shutil.rmtree, run.directory, True)


# Day 11 review: the fragments a run keeps on /hls at most. The one its player asked for (``wanted``, on disk until it
# is served) and RUN_AHEAD + 1 after it (``_pace`` pauses the encoder once ``high - wanted > RUN_AHEAD``), and the
# START_BACK ones a run started early keeps until they are served (``_Run.keep``; RUN_KEPT of them counted for every
# run: the estimate is taken before anyone knows whether its player asks for them). 12-28: START_BACK went to 3 for
# Safari; every run's estimate stays as it was, and a run that keeps more than RUN_KEPT (only a resumed session's first
# one) counts its extra (``_run_bytes``'s ``kept``), so no screen's place on /hls shrinks for it.
RUN_KEPT = 2
RUN_FRAGMENTS = 1 + RUN_AHEAD + 1 + RUN_KEPT
# And what the encoder writes past that before the pacer's next look (it looks every 0.25 s, ``_pace``): a copy runs at
# the speed the film disk reads (an HDD: about 200 MB/s, so 50 MB a look); a conversion makes about one fragment.
FILM_READ_RATE = 200_000_000  # bytes/s
PACE_LOOK_SECONDS = 0.25


def _run_bytes(session: VodSession, kept: int = 0) -> int:
    """What a run of this session's plan keeps on /hls at most (day 11): RUN_FRAGMENTS fragments at its rate, and what
    its encoder writes between two of the pacer's looks. A copy carries the film's own rate (its size over its
    duration, every track counted, so a little high); a conversion its bitrate ceiling. Day 11 review: RUN_AHEAD + 1
    fragments before (the asked one and START_BACK's left out, and the pacer's overshoot): three 60 Mbit/s copies
    were counted at 1.22 GB against the 1.29 GB budget and could keep about 1.75 GB."""
    info, bounds = session.info, session.boundaries
    duration = bounds[-1] - bounds[0] if len(bounds) > 1 else 0.0
    copy = bool(info.get("copy_video"))
    if copy:
        rate = session.size * 8 / duration if session.size and duration > 0 else COPY_RATE
    else:
        step = transcode.STEPS.get(transcode.quality(info))  # low, 720, 1080: the step's ceiling and its AAC
        rate = step.ceiling + step.audio if step else CONVERTED_RATE
    fragment = duration / (len(bounds) - 1) if duration > 0 else SEGMENT_SECONDS  # copy cuts: keyframe intervals
    each = rate / 8 * fragment
    fragments = RUN_FRAGMENTS - RUN_KEPT if session.exact_start else RUN_FRAGMENTS + max(0, kept - RUN_KEPT)
    return int(each * fragments + (FILM_READ_RATE * PACE_LOOK_SECONDS if copy else each))


def _run_budget(root: Path) -> int:
    """Bytes native VOD's runs may take on /hls together (blocking: statvfs)."""
    if RUN_BUDGET_BYTES is not None:
        return RUN_BUDGET_BYTES
    configured = os.environ.get("CLEARSTREAM_VOD_RUN_BUDGET_MB", "").strip()
    if configured:
        with contextlib.suppress(ValueError):
            return max(1, int(configured)) * 1_000_000
    try:
        return int(shutil.disk_usage(root).total * (1 - transcode.HLS_BUDGET_SHARE))
    except OSError:
        return RUN_BUDGET_FALLBACK


def _run_victim(session: VodSession, need: int) -> VodSession | None:
    """The live run to stop so this session's run fits (day 11), or None while only starts under way hold the rest.

    One of the account holding the most bytes of runs, this session's new run counted for its own account (most runs on
    a tie), and of those its least recently used. Before, plain least-recently-used across accounts: the account whose
    screens asked most often (a greedy download-ahead, a 3x pace) kept its encoders, and another account's screen paid
    with restarts. A run still starting is never taken: it has only its reservation yet. Nor, while it is younger than
    RUN_KEEP_SECONDS, one whose player still waits for it: this then waits (None) until it has delivered.

    Day 12 (pentest PT-38, docs/SECURITY.md "Day 12: PT-38 to PT-40"): the account holding most is chosen over every
    account's reservations, starting ones included. Only accounts with a live run were compared, so while a heavy
    account's first run was starting (``run`` None, about the encoder's spawn), its second start found it holding
    nothing and stopped another account's run. When the account holding most has nothing live to give up yet (its
    surplus is a run still starting), this waits (None) for that run to start; it is then the one taken. Only a start
    whose own estimate alone makes its account the heaviest (no other run of it, live or starting) still takes the
    largest live account's run, as before: waiting would never free room for it."""
    held: dict[str, list[int]] = {session.account: [need, 1]}
    live: list[VodSession] = []
    starting: set[str] = set()  # accounts with a reservation whose run is still starting
    for sid, size in _runs.items():  # least recent first
        other = _sessions.get(sid)
        if other is None or other is session:
            continue
        mine = held.setdefault(other.account, [0, 0])
        mine[0] += size
        mine[1] += 1
        if other.run is not None:
            live.append(other)
        else:
            starting.add(other.account)
    if not live:
        return None
    ahead = next((s for s in live if channels.is_ahead(s.id)), None)
    if ahead is not None:
        return ahead  # batch 8: a channel's next title nobody plays yet is the first run stopped (docs/CHANNELS.md)
    now = time.monotonic()

    def waited_for(s: VodSession) -> bool:
        run = s.run
        return (run is not None and run.proc.returncode is None and now - run.began < RUN_KEEP_SECONDS
                and (run.high < s.wanted or bool(s.pending)))

    most = max(held.values())
    heaviest = {account for account, h in held.items() if h == most}
    if not heaviest & ({s.account for s in live} | starting):
        most = max(held[s.account] for s in live)  # only this start's own estimate: the largest live account gives
        heaviest = {s.account for s in live if held[s.account] == most}
    # The account holding most (a tie: the least recently used first); its least recently used run it can give up. A
    # heaviest account with only a starting run to give: wait for it (None), never another account's run instead.
    return next((s for s in live if s.account in heaviest and not waited_for(s)), None)


async def _reserve_run(session: VodSession, kept: int = 0) -> None:
    """Make room on /hls for this session's next run and take it (``_runs``) in the same step as the check (day 11).

    The count (MAX_RUNS) was checked before ``Conversion.start`` and taken after it, so screens starting together all
    passed it (five simultaneous starts kept five runs for three). Now a start's estimate (``_run_bytes``) counts from
    here; ``_start_run`` gives it back if the start fails. Past the budget, live runs are stopped (``_run_victim``);
    when only starts under way hold the rest, this waits for them to become runs. A run alone always starts, even one
    larger than the budget, as one did under MAX_RUNS."""
    need = _run_bytes(session, kept)  # ``kept``: the fragments before the asked one this run starts with (START_BACK)
    budget = await asyncio.to_thread(_run_budget, session.root)
    while True:
        if session.closed:
            raise transcode.HlsSessionNotFound(session.id)
        for sid in [sid for sid in _runs if sid not in _sessions and sid != session.id]:
            del _runs[sid]  # a session leaving the table: its ``_end`` stops the encoder
        if not _runs or sum(_runs.values()) + need <= budget:
            break
        if channels.is_ahead(session.id):
            # Batch 8 (docs/CHANNELS.md): a channel's next title takes no run's room; its player starts it as usual
            raise transcode.TranscodePending("No room on the server to prepare the next title ahead")
        victim = _run_victim(session, need)
        if victim is None:
            await asyncio.sleep(0.05)
        else:
            log.info("native VOD run stopped to make room on /hls", extra={
                "session": victim.id, "for": session.id, "need": need, "budget": budget})
            victim.resume = "evicted"  # day-14 review: its player's next fragment restarts it without the budget
            await _stop_run(victim)
    _runs[session.id] = need


class StartLimited(transcode.TranscodePending):
    """Day 14 (PT-43): the account used its encoder starts (``VodSession.budget``); ``retry``: seconds until one is
    free. The route answers 503 with that Retry-After, as for a fragment still preparing."""

    def __init__(self, retry: int) -> None:
        super().__init__(f"This account's screens started films too often in a few seconds; retry in {retry} seconds")
        self.retry = retry


class AheadYield(transcode.TranscodePending):
    """Day 26: download-ahead gives way while someone starts a film (``starting``); named apart from a fragment still
    preparing on the 503's access line (``middleware``'s ``refusal``)."""


async def _start_run(session: VodSession, index: int, asked: int | None = None) -> _Run:
    """An encoder from fragment ``index``; ``asked`` (later): the fragment requested, those before it are kept.

    Day 14 (pentest PT-43, docs/SECURITY.md "Day 14: PT-43 to PT-46"): each run start uses one of the account's
    encoder starts (``budget``), the budget event HLS and ``/transcode`` use too. Native VOD wasn't counted: one
    sign-in's seeks in one session spawned 212 encoders in 10 s, and starts with a probe each 113. Past the budget the
    request gets StartLimited (503, Retry-After) and the session's running encoder plays on: nothing is stopped.

    Day-14 review P3: a restart of playback the server itself interrupted uses none of it (``resume``): a playing film
    whose run ``_run_victim`` took for another screen's, or a parked film revived. Charged, the playing film waited up
    to 10 s on Retry-After when another screen of the account had just used the 40. A revival's goes free at most once
    per REVIVED_FREE_SECONDS a session (a park and revive loop would otherwise start encoders without a bound)."""
    resume, session.resume = session.resume, ""
    now = time.monotonic()
    free = resume == "evicted" or (resume == "revived" and now - session.revived_free_at >= REVIVED_FREE_SECONDS)
    if free and resume == "revived":
        session.revived_free_at = now
    if not free and session.budget is not None and (retry := session.budget()):
        session.resume = resume  # refused: the next try may still go free
        raise StartLimited(retry)
    await _stop_run(session)
    session.began = True
    # Pure stream-copy runs (copied video + copied audio) keep distant cached fragments in LRU across seeks for
    # instant scrub-back. Runs that re-encode video or AAC audio place frame/priming boundaries differently per
    # encoder start, so drop earlier runs' cached fragments to prevent 21-27 ms AVPlayer splice seams.
    if not _stream_copies(session):
        global _cache_size
        for key in [key for key in _cache if key[0] == session.id]:
            _cache_size -= sum(map(len, _cache.pop(key)))
        session.cached_runs.clear()
    directory = session.root / session.id / f"run{index:05d}"
    # Day 11: its bytes on /hls, taken before its encoder starts (with the fragments it keeps before ``asked``).
    await _reserve_run(session, asked - index if asked is not None else 0)
    # Day 11 review: the folder after the reservation, which raises for a session ``_end`` closed while this waited
    # (on ``_stop_run`` or for room): made first, it outlived that ``_end``'s rmtree, empty on the RAM disk.
    try:
        await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=True)
    except BaseException:
        _runs.pop(session.id, None)
        raise
    if session.closed:  # ``_end`` ran during the mkdir: its rmtree may have come first
        _runs.pop(session.id, None)

        def tidy() -> None:  # empty folders only: a revived session (same id, same folder) may be writing there
            for folder in (directory, directory.parent):
                with contextlib.suppress(OSError):
                    folder.rmdir()
        await asyncio.to_thread(tidy)
        raise transcode.HlsSessionNotFound(session.id)
    copy = bool(session.info["copy_video"])
    begin = session.seeks[index] if copy else session.boundaries[index]
    await transcode.ensure_segment_options_flag()

    def build(encoder: str, stage: str = transcode.AUDIO_STAGES[0]) -> list[str]:
        # Keyframes on the fragment grid make each cut independently decodable where the playlist says,
        # for libx264 and NVENC alike; faster encoding and a bitrate ceiling suit mobile playback.
        # Day 5: a run that re-encodes gets day 4's damage tolerance and audio stages (transcode.tolerant).
        args = transcode.hls_args(session.path, session.info, begin, session.audio, directory,
                                  encoder=encoder, keyframes=SEGMENT_SECONDS, mobile=True, audio_stage=stage,
                                  all_audio=session.all_audio)
        # The muxer options are one dictionary: a second -hls_ts_options would replace hls_args' skip_sidx (day 13).
        # Day-13 review: under this FFmpeg's name for it (transcode.segment_options_flag).
        flag = transcode.segment_options_flag()
        if flag in args:
            args[args.index(flag) + 1] += ":use_editlist=0"
        else:
            out = len(args) - 1 - args[::-1].index("-f")  # the output's "-f hls" (the silent stage has an "-f lavfi")
            args[out:out] = [flag, "use_editlist=0"]
        if copy:
            # Keep both tracks on source time (encoded audio must cover copied-video preroll) and
            # cut at every source keyframe; fragments are joined at the indexed keyframes.
            args[1:1] = ["-copyts", "-start_at_zero"]
            args[args.index("-hls_time") + 1] = "0.1"
            args[args.index("-hls_segment_filename") + 1] = str(directory / "gop%06d.m4s")
        else:
            args[args.index("-hls_time") + 1] = str(SEGMENT_SECONDS)
            if "-force_key_frames" in args:
                at = args.index("-force_key_frames") + 1
                args[at:at + 1] = [_grid_keyframes(session.boundaries, begin), *GRID_ONLY_KEYFRAMES,
                                   *(NVENC_GRID_ONLY if "h264_nvenc" in args else ())]
            at = args.index("-hls_segment_filename")
            args[at:at] = ["-start_number", str(index)]  # files are named by their playlist index
        return args

    def produced() -> bool:
        return any(directory.glob("*.m4s"))

    # transcode.Conversion: an audio failure before any output tries the next stage on the same encoder (day 4's
    # decode → coerce → other → silent) before another encoder, and is never counted against the GPU. A copy run
    # has one stage, so it runs exactly as gpu.Encoder did.
    # Day 9: a GPU-only low (``transcode.low_plan``) runs on the session's held GPU session, never on the CPU, and the
    # film keeps the copy for a while when the GPU couldn't convert it (``gpu_out``), as on event HLS.
    gpu_only = {"held": transcode._gpu_holds.get(session.id),
                "gpu_out": lambda: transcode.low_failed(session.path)} if session.info.get(transcode.GPU_ONLY) else {}
    try:
        # Day 11: a film whose cuda run lost its picture skips cuda from then on (``transcode.mark_cuda_lost``).
        chain = await transcode.encoders(session.info, session.path)
        if session.closed:
            await asyncio.to_thread(shutil.rmtree, directory, True)
            raise transcode.HlsSessionNotFound(session.id)
        marks = {"picture_out": lambda: transcode.mark_cuda_lost(session.path)} if gpu.CUDA in chain else {}
        # a GPU run died mid-film: the CPU next (named), or after a second death (transcode.mark_gpu_lost)
        marks["gpu_lost_out"] = lambda named: transcode.mark_gpu_lost(session.path, named)
        proc = await transcode.Conversion(chain, build, produced, label=session.path.name,
                                          stages=transcode.audio_stages(session.info), **gpu_only, **marks).start()
    except transcode.NoFreeGpu as exc:  # its hold is gone (the GPU was switched off): the session's low ends here
        _runs.pop(session.id, None)  # day 11: a start that failed gives its reservation back
        transcode.mark_low_ended(session.id)
        await asyncio.to_thread(shutil.rmtree, directory, True)
        log.warning("native VOD low run found no GPU session; the player is told to play auto",
                    extra={"media": session.media_id, "fragment": index})
        raise vod_diagnostics.unavailable("The graphics card couldn't go on with the lower quality",
                                          Reason.LOW_UNAVAILABLE) from exc
    except BaseException:
        _runs.pop(session.id, None)
        raise
    run = _Run(index, directory, proc, copy, high=index - 1, tidied=index - 1,
               keep=set(range(index, asked)) if asked is not None else set())
    if session.info.get(transcode.CPU_LOW) and not copy:
        # Day 19: timed by ``_pace``. Day-19 review: keyed by the run, not the session: a seek's new run registered
        # under the session's key, and the old run's late pacer ``finally`` popped it (``cpu_spare`` then missed it).
        run.pace = transcode.CpuPace(f"vod:{session.id}:{id(run):x}", session.info, proc)
    session.run = run
    if session.closed or session.id not in _runs or transcode.low_ended(session.id):
        await _stop_run(session)
        if transcode.low_ended(session.id) and not session.closed:
            raise vod_diagnostics.unavailable(
                "The NAS couldn't keep up with the lower quality"
                if session.info.get(transcode.CPU_LOW) else
                "The graphics card couldn't go on with the lower quality",
                Reason.LOW_UNAVAILABLE,
            )
        raise transcode.HlsSessionNotFound(session.id)
    run.pacer = asyncio.create_task(_pace(session, run))
    _runs.move_to_end(session.id)
    return run


def _read_init(directory: Path) -> bytes:
    """A run's initialization section as served: copied HEVC gets its parameter sets marked complete, as ``hvc1``
    requires (``transcode.complete_hvcc``; a ``hev1`` MP4 source left them incomplete and Apple never played it)."""
    return transcode.complete_hvcc((directory / "init.mp4").read_bytes())


def _first_times(init: bytes, media: bytes) -> tuple[float, float]:
    """Seconds on the encoder's clock: the video track's first decode time (tfdt), and when that sample is shown
    (tfdt plus its composition offset from the trun)."""
    def child(data, parent, kind):
        return next(box for box in _boxes(data, parent[1], parent[2]) if box[0] == kind)
    moov = next(box for box in _boxes(init) if box[0] == b"moov")
    video = {}
    for trak in _boxes(init, moov[1], moov[2]):
        if trak[0] == b"trak":
            mdia = child(init, trak, b"mdia")
            if init[child(init, mdia, b"hdlr")[1] + 8:][:4] == b"vide":
                tkhd, mdhd = child(init, trak, b"tkhd"), child(init, mdia, b"mdhd")
                track = int.from_bytes(init[tkhd[1] + (20 if init[tkhd[1]] == 1 else 12):][:4], "big")
                video[track] = int.from_bytes(init[mdhd[1] + (20 if init[mdhd[1]] == 1 else 12):][:4], "big")
    for moof in _boxes(media):
        if moof[0] == b"moof":
            for traf in _boxes(media, moof[1], moof[2]):
                if traf[0] == b"traf":
                    tfhd, tfdt = child(media, traf, b"tfhd"), child(media, traf, b"tfdt")
                    track = int.from_bytes(media[tfhd[1] + 4:tfhd[1] + 8], "big")
                    if track in video:
                        width = 8 if media[tfdt[1]] == 1 else 4
                        decode = int.from_bytes(media[tfdt[1] + 4:tfdt[1] + 4 + width], "big")
                        return decode / video[track], (decode + _first_offset(media, traf)) / video[track]
    raise ValueError("No video in fragment")


def _piece_starts(directory: Path) -> dict[str, tuple[float, float]]:
    """ffmpeg's own playlist of a copy run: each piece's start and end relative to the run's first piece (summed
    EXTINF).

    The HLS muxer measures those from the source packets' display times, the clock the keyframe index uses, so
    they match the index exactly. Nothing inside a piece does reliably: the source's reorder delay varies at
    keyframes (open GOPs with leading pictures), and FFmpeg's HLS fMP4 muxer rewrote each piece's first
    composition offset (media 78401: the keyframe ffprobe shows at 1043.000 s was written 0.209 s early, at the
    decode time plus the usual 0.083 s, while a plain fragmented MP4 remux keeps it). Day 13: ``skip_sidx``
    (``transcode.HLS_SEGMENT_OPTIONS``) stops that rewrite; a piece's first decode time can still sit up to the
    source's packet-duration error early (FFmpeg ends a piece by its last packet's duration).
    """
    starts, total, duration = {}, 0.0, None
    for line in (directory / "index.m3u8").read_text(errors="replace").splitlines():
        if line.startswith("#EXTINF:"):
            duration = float(line[8:].split(",", 1)[0])
        elif line and not line.startswith("#") and duration is not None:
            starts[line.strip()] = (total, total + duration)
            total += duration
            duration = None
    return starts


def _first_offset(media: bytes, traf: tuple[bytes, int, int]) -> int:
    """The first sample's composition offset (timescale units) in this track fragment's first trun; 0 without one."""
    trun = next((box for box in _boxes(media, traf[1], traf[2]) if box[0] == b"trun"), None)
    if trun is None or trun[2] - trun[1] < 8:
        return 0
    version, flags = media[trun[1]], int.from_bytes(media[trun[1] + 1:trun[1] + 4], "big")
    if not flags & 0x800 or not int.from_bytes(media[trun[1] + 4:trun[1] + 8], "big"):
        return 0
    # Optional data offset and first-sample flags, then per sample: duration, size, flags, composition offset.
    at = trun[1] + 8 + (4 if flags & 0x1 else 0) + (4 if flags & 0x4 else 0)
    at += 4 * sum(bool(flags & bit) for bit in (0x100, 0x200, 0x400))
    if at + 4 > trun[2]:
        raise ValueError("Truncated track run")
    return int.from_bytes(media[at:at + 4], "big", signed=version == 1)  # version 1: signed offsets


def _without_index(media: bytes) -> bytes:
    """Drop optional segment-index boxes: each covers only its own keyframe interval, and a
    joined fragment with several of them reads as only the first (ffprobe did exactly that)."""
    kept, start = [], 0
    for kind, _payload, end in _boxes(media):
        if kind != b"sidx":
            kept.append(media[start:end])
        start = end
    return b"".join(kept)


def _scan(session: VodSession, run: _Run) -> None:
    """Note complete output (temp_file: a visible file is complete) and the last whole fragment."""
    with run.scan_lock:
        _scan_locked(session, run)


def _first_times_file(init: bytes, path: Path) -> tuple[float, float]:
    """Read only up to the first ``moof`` box from ``path`` (typically a few KB) instead of the whole 5-50 MB GOP."""
    try:
        with path.open("rb") as fh:
            for _ in range(32):
                head = fh.read(8)
                if len(head) < 8:
                    break
                size = int.from_bytes(head[:4], "big")
                kind = head[4:8]
                header = 8
                if size == 1:
                    ext = fh.read(8)
                    if len(ext) < 8:
                        break
                    size = int.from_bytes(ext, "big")
                    head += ext
                    header = 16
                elif size == 0:
                    break
                if size < header:
                    break
                payload_size = size - header
                if kind == b"moof" and payload_size <= 4 * 1024 * 1024:
                    payload = fh.read(payload_size)
                    if len(payload) == payload_size:
                        return _first_times(init, head + payload)
                    break
                fh.seek(payload_size, os.SEEK_CUR)
    except (OSError, ValueError):
        pass
    return _first_times(init, path.read_bytes())


def _scan_locked(session: VodSession, run: _Run) -> None:
    boundaries = session.boundaries
    if not run.copy:
        for item in run.directory.glob("seg*.m4s"):
            with contextlib.suppress(ValueError):
                run.high = max(run.high, int(item.name[3:8]))
        return
    known = {path for _, path in run.gops}
    # docs/STREAMING.md "December 24: the first keyframe": a run from fragment 0 begins at the film's first
    # keyframe, which may be shown up to 0.1 s after boundaries[0] = 0.0. Placed from 0.0, a film starting at 0.021 s
    # had every piece 21 ms early: past the 20 ms tolerance, so each fragment took the next one's first GOP and the
    # iPhone showed words and picture 2 s apart.
    origin = session.lead if run.start == 0 else boundaries[run.start]
    listed: dict[str, tuple[float, float]] | None = None
    for item in sorted(run.directory.glob("gop*.m4s")):
        if item in known:
            continue
        if run.init is None:
            run.init = _read_init(run.directory)
        if listed is None:
            with contextlib.suppress(OSError, ValueError):
                listed = _piece_starts(run.directory)
        span = (listed or {}).get(item.name)
        offset = span[0] if span else None
        if offset is None and listed is not None and run.proc.returncode is None:
            break  # visible a moment before ffmpeg lists it: the next scan places it, keeping the pieces in order
        # Only parse the GOP header when calibrating run.base/run.shift (first GOP) or falling back without a playlist;
        # once offset is known on >99% of GOPs, skip reading the 5-50 MB GOP file completely.
        shown = 0.0
        if run.base is None or offset is None:
            decode, shown = _first_times_file(run.init, item)
            if run.base is None:  # the run begins at its indexed keyframe
                run.base = origin - decode
                run.shift = origin - shown
        # Pieces are placed by keyframe display time, as the index is. Decode time put the piece of media 78401's
        # keyframe at 1043.000 s 0.209 s early, beyond the 20 ms tolerance: it joined the fragment before (7.9 MB,
        # 16.8 s instead of 10.4 s) and its own fragment had nothing, a silent 422 the iPhone played over.
        run.gops.append((origin + offset if offset is not None else shown + run.shift, item))
        if span:
            run.reach = max(run.reach, origin + span[1])
    done = transcode.ended_well(run.proc, run.directory)
    # Day 26 (docs/STREAMING.md "Day 26: the first fragment and the 503s"): a fragment is complete once ffmpeg lists the
    # piece that ends at its boundary, not once the piece after it is written too: that waited one more source GOP
    # (media 78429: 7.3 s, 3.8 MB of the 9.1 MB read from the film drive before its first fragment).
    newest = max(run.gops[-1][0], run.reach) if run.gops else -math.inf
    while run.high + 1 < len(boundaries) - 1 and (done or newest >= boundaries[run.high + 2] - 0.02):
        run.high += 1


async def _pace(session: VodSession, run: _Run) -> None:
    """Pause the encoder while it is far enough ahead of the player; resume as playback nears. Day 19: a CPU low run
    that can't keep real time (``run.pace``, ``transcode.CpuPace``) ends there: the session's low is over
    (``transcode.low_ended``), and its player's next fragment says X-Clearstream-Quality: auto."""
    try:
        with contextlib.suppress(ProcessLookupError):
            while run.proc.returncode is None and session.run is run:
                await asyncio.to_thread(_scan, session, run)
                pause = run.high - session.wanted > RUN_AHEAD
                if pause != run.paused:
                    run.proc.send_signal(signal.SIGSTOP if pause else signal.SIGCONT)
                    run.paused = pause
                if run.pace is not None and run.pace.tick((run.high - run.start + 1) * SEGMENT_SECONDS, run.paused):
                    transcode.mark_low_ended(session.id)
                    log.warning("native VOD cpu low fell behind real time; stepped down", extra={
                        "media": session.media_id, "speed": round(run.pace.speed or 0.0, 2)})
                    run.proc.kill()
                await asyncio.sleep(0.25)
    finally:
        if run.pace is not None:
            run.pace.close()


def _wake_run(session: VodSession, run: _Run) -> None:
    """Send immediate SIGCONT when a paused VOD encoder needs to resume ahead of ``session.wanted``."""
    if run.paused and run.proc.returncode is None and run.high - session.wanted <= RUN_AHEAD:
        send = getattr(run.proc, "send_signal", None)
        if callable(send):
            with contextlib.suppress(ProcessLookupError):
                send(signal.SIGCONT)
        run.paused = False


def _read_fragment_media(session: VodSession, run: _Run, index: int, end: float) -> tuple[bytes, bytes, float]:
    """Blocking worker: read init (if needed) and assemble raw fragment media off the event loop."""
    if run.init is None:
        run.init = _read_init(run.directory)
    if run.copy:
        with run.scan_lock:
            parts = [path for at, path in run.gops if session.boundaries[index] - 0.02 <= at < end]
        media = b"".join(_without_index(path.read_bytes()) for path in parts)
        offset = run.base if run.base is not None else 0.0
    else:
        media = (run.directory / _fragment_name(index)).read_bytes()
        offset = session.boundaries[run.start]
    return run.init, media, offset


async def _from_run(session: VodSession, index: int, again: bool = True) -> tuple[bytes, bytes]:
    async with session.run_lock:
        run = session.run
        if run is not None:
            if session.id in _runs:
                _runs.move_to_end(session.id)
            await asyncio.to_thread(_scan, session, run)
            # Reuse the running encoder for anything it will reach soon; anything else is a seek.
            if (index < run.start or (index <= run.tidied and index not in run.keep)
                    or index > max(run.high, run.start) + 3):
                run = None
        if run is None:
            if await ended_async(session):  # encoder stopped after writing part of the film (day 5): no new run
                raise transcode.HlsSessionNotFound(session.id)
            if transcode.low_ended(session.id):  # day 9: its low ended for want of the GPU: no new run either
                # Day 19: or its CPU low couldn't keep real time
                raise vod_diagnostics.unavailable("The NAS couldn't keep up with the lower quality"
                                                  if session.info.get(transcode.CPU_LOW) else
                                                  "The graphics card couldn't go on with the lower quality",
                                                  Reason.LOW_UNAVAILABLE)
            session.wanted = index
            back = _start_back(session, index)
            run = await _start_run(session, back, index if back < index else None)
        else:
            session.wanted = max(session.wanted, index)
            _wake_run(session, run)
    deadline = time.monotonic() + WORK_TIMEOUT
    while True:
        if session.closed:
            raise transcode.HlsSessionNotFound(session.id)
        if session.run is not run:
            raise transcode.TranscodePending("Playback moved to another part; retry shortly")
        await asyncio.to_thread(_scan, session, run)
        if run.high >= index:
            break
        _wake_run(session, run)
        # Day 37 audit (docs/STREAMING.md): a seek's ``_stop_run`` can kill this run during either await here. Its -9
        # is no encoder failure, so the run's identity is asked again after each await before an exit counts as one.
        if run.proc.returncode is not None and session.run is run and not await asyncio.to_thread(
                transcode.ended_well, run.proc, run.directory):
            if session.closed or session.run is not run:
                continue  # the loop's top says why: the session closed, or playback moved
            log.warning("VOD encoder stopped before a fragment", extra={
                "code": run.proc.returncode, "media": session.media_id, "path": session.path.name,
                "fragment": index, "stderr": run.proc.stderr_tail.strip()[-300:]})
            if getattr(run.proc, "gpu_ended", False):  # day 9: a low the GPU couldn't convert: the player plays auto
                transcode.mark_low_ended(session.id)
            if run.high >= run.start:
                # It wrote fragments, then stopped (day 5, as transcode.encoder_ended): the session ended here. Its
                # fragments, playlist and /stats answer 404 with X-Clearstream-Ended: encoder; the player starts again.
                transcode.stopped(session.id, "encoder")
                raise transcode.HlsSessionNotFound(session.id)
            raise vod_diagnostics.unavailable("This part of the movie could not be converted", Reason.ENCODER_FAILED)
        if time.monotonic() > deadline:
            raise transcode.TranscodePending("This part is still preparing; retry shortly")
        await asyncio.sleep(0.05)
    end = session.boundaries[index + 1] - 0.02
    try:
        init, media, offset = await asyncio.to_thread(_read_fragment_media, session, run, index, end)
    except OSError as exc:
        raise transcode.TranscodePending("This part is still preparing; retry shortly") from exc
    if session.run is not run:  # #507 review m5: a seek during the read; its retry would start over the seek's run
        raise transcode.TranscodePending("Playback moved to another part; retry shortly")
    if not media:
        # Never expected (pieces sit at their keyframe's display time, and the index boundaries are those times),
        # but said out loud: this was a silent 422 that made the iPhone start a second encoder over the gap. A run
        # started here puts its first piece on this fragment's boundary by construction, so try that once.
        # Once per fragment, and not when the run already began on it: that restart could only repeat itself, and
        # each one cost an encoder start on every request the player retried.
        retry = again and run.copy and run.start != index and index not in session.retried
        log.warning("VOD fragment had no media", extra={
            "media": session.media_id, "path": session.path.name, "fragment": index, "run": run.start,
            "pieces": [round(at, 3) for at, _path in run.gops[:8]], "retry": retry})
        if retry:
            session.retried.add(index)
            async with session.run_lock:
                if session.run is run:
                    await _start_run(session, index)
            return await _from_run(session, index, again=False)
        raise vod_diagnostics.unavailable("This part of the movie could not be converted", Reason.MEDIA_EMPTY,
                                          init_bytes=len(init), media_bytes=0)
    if len(media) >= MAX_FRAGMENT_BYTES:
        raise vod_diagnostics.unavailable("This movie's bitrate exceeds the fragment limit", Reason.FRAGMENT_LIMIT,
                                          init_bytes=len(init), media_bytes=len(media))
    try:
        rewritten = await asyncio.to_thread(_movie_timestamps, init, media, offset)
        fragment = (init, rewritten)
    except transcode.TranscodeUnavailable as exc:
        vod_diagnostics.sizes(exc, len(init), len(media))
        raise

    pending = {k for k in session.pending if k != index}
    run.keep.discard(index)
    safe_index = min([index, *(k - 1 for k in pending)])
    kept_indices = frozenset(run.keep | pending)
    bounds = session.boundaries
    kept = tuple((bounds[k] - 0.02, bounds[k + 1] - 0.02) for k in kept_indices)
    safe_end = bounds[safe_index + 1] - 0.02 if safe_index >= 0 else -math.inf
    if safe_index >= 0:
        run.tidied = max(run.tidied, safe_index)

    def tidy():  # served and skipped output leaves RAM; the LRU keeps recent fragments
        def gone(at: float) -> bool:
            return at < safe_end and not any(lo <= at < hi for lo, hi in kept)

        if run.copy:
            with run.scan_lock:
                for _at, path in [g for g in run.gops if gone(g[0])]:
                    path.unlink(missing_ok=True)
                run.gops[:] = [g for g in run.gops if not gone(g[0])]
        else:
            for item in run.directory.glob("seg*.m4s"):
                with contextlib.suppress(ValueError, OSError):
                    number = int(item.name[3:8])
                    if number <= safe_index and number not in kept_indices:
                        item.unlink()
    await asyncio.to_thread(tidy)
    if not session.closed and session.run is run and _remember((session.id, index), fragment):
        session.cached_runs[index] = run.token
    return fragment


def _start_back(session: VodSession, index: int) -> int:
    """Where a new encoder for ``index`` starts: START_BACK fragments earlier for the session's first encoder when it
    is asked first for the fragment its resume point (``start``, EXT-X-START) falls in (day 6: Apple's player then
    asks for the two before it; 12-28: Safari for three; OTHER_BACK for a player that isn't Apple's); else ``index``,
    as before. A session from the beginning, an ``exact_start`` forward-only client (Slice 4: hls.js greedy), a seek,
    a restart after an eviction and a retry start where they are asked."""
    if session.exact_start or session.began or session.start <= 0:
        return index
    first = max(0, bisect.bisect_right(session.boundaries, session.start) - 1)
    return max(0, index - (START_BACK if session.apple else OTHER_BACK)) if index == first else index


def _queue(session: VodSession, index: int) -> asyncio.Task[tuple[bytes, bytes]]:
    task = session.pending.get(index)
    if task is None or task.cancelled():
        if len(session.pending) >= 4:
            raise transcode.TranscodePending("Other parts are still preparing; retry shortly")
        task = asyncio.create_task(_generate(session, index))
        session.pending[index] = task

        def finished(done: asyncio.Task[tuple[bytes, bytes]]) -> None:
            # Day 9 review: the fragment's answer is the session being heard (``last_access`` was set when it was asked
            # for, maybe 90 s ago), in the same step it leaves ``pending``, so ``_reap`` never parks it in between.
            session.last_access = time.monotonic()
            if session.pending.get(index) is done:
                session.pending.pop(index, None)
            if not done.cancelled():
                done.exception()  # HTTP requester may have disconnected

        task.add_done_callback(finished)
    return task


def _cancelling() -> bool:
    """Is this request's own task being cancelled (Python 3.11+ counts it; 3.10 can't tell, and says no)?"""
    task = asyncio.current_task()
    return bool(task is not None and getattr(task, "cancelling", lambda: 0)())


async def file(session: VodSession, name: str, ahead: bool = False, probe: bool = False) -> bytes:
    """A fragment's init section or media. ``ahead``: a greedy client downloading ahead of playback, which
    waits (TranscodePending) while someone else starts a film, unless the fragment is ready already.

    ``probe`` (day 15, docs/STREAMING.md "Day 15: server", item 2): the web player's warm-switch check that the new
    session holds a fragment (app.js ``holds``: one byte, ``Range: bytes=0-0``; ``media.warm_probe``). It waits for the
    fragment like any ask and keeps the session from going quiet (``last_access``), but nobody watched it: it is no
    ``served`` fragment, no ``served_seconds`` and no ``last_fragment`` ("heard": ``transcode.end_kept``,
    ``warm_pick``, the account's shares). It was counted, so a dropped switch's new session read as having played."""
    session.last_access = time.monotonic()
    if not ahead and not probe:
        session.last_fragment = session.last_access
        channels.ahead_ended(session.id)  # batch 8: a channel's next title is playing now
    match = _FILE.fullmatch(name)
    if match is None or (match[1], match[3]) not in {("init", "mp4"), ("seg", "m4s")}:
        raise transcode.HlsSessionNotFound(name)
    index = int(match[2])
    if index >= len(session.boundaries) - 1 or session.closed:
        raise transcode.HlsSessionNotFound(name)
    key = (session.id, index)
    fragment = _cache.get(key)
    # Never splice a stale cached fragment from an earlier run onto an active run's forward stream (any index >=
    # active.start, even prefetches far ahead) or across re-encoded runs on scrub-back.
    active = session.run
    if (fragment is not None and active is not None and index in session.cached_runs
            and session.cached_runs[index] != active.token
            and (index >= active.start or not _stream_copies(session))):
        fragment = None
    if fragment is not None:
        _cache.move_to_end(key)
        # Do not regress session.wanted on cache hits or out-of-order init requests.
        if match[1] == "seg" and index > session.wanted:
            session.wanted = index
    else:
        if match[1] == "seg" or index > session.wanted:
            session.wanted = max(session.wanted, index) if active is not None else index
        if ahead and starting(session.id):
            raise AheadYield("Someone is starting a film; downloading ahead resumes shortly")
        task = _queue(session, index)
        began = time.monotonic()
        try:
            fragment = await asyncio.shield(task)
            if not ahead and not probe:
                health.note_wait("remux", time.monotonic() - began)  # bug #3: the fit watchdog
        except transcode.TranscodeUnavailable as exc:
            # Diagnostics must never replace the original rejection (including if a log handler fails).
            with contextlib.suppress(Exception):
                vod_diagnostics.rejected(session, index, match[1], exc)
            raise
        except asyncio.TimeoutError as exc:
            raise transcode.TranscodePending("This part is still preparing; retry shortly") from exc
        except asyncio.CancelledError:
            # Day 9: the session ended under this request (a DELETE, a park, a replacement: ``_end`` cancels its
            # pending fragments). That is the session's 404. Raised on as a cancellation, the request answered nothing
            # and the log said 500 with a traceback ("No response returned"; an iPhone, 2026-11-21, when its player
            # stopped a session while asking for init00001). The request's own cancellation goes on.
            if task.cancelled() and session.closed and not _cancelling():
                raise transcode.HlsSessionNotFound(name) from None
            raise
    if match[1] == "seg" and not probe:
        session.served += 1
        session.served_seconds += session.boundaries[index + 1] - session.boundaries[index]
    return fragment[0 if match[1] == "init" else 1]


async def stop(session_id: str) -> None:
    _parked.pop(session_id, None)  # stopped for good (DELETE): never revived
    session = _sessions.pop(session_id, None)
    if session is not None:
        await _end(session)


_PARKING = -1.0  # a parking session's ``expires`` while park ends its work (revoke sets 0.0: it lost)


async def park(session_id: str) -> bool:
    """Day 9: end this session's work and free its places, keeping what reviving it needs (``revive``). Its player
    went quiet (``_reap``) or said it left (``POST …/park``, app.js on leaving the page). A session whose encoder
    stopped (``ended``), whose ``low`` ended, or whose token is spent is stopped instead. True when it was parked."""
    session = _sessions.pop(session_id, None)
    if session is None:
        return False
    expires = session.expires
    keep = not await ended_async(session) and not transcode.low_ended(session_id) and time.monotonic() < expires
    if keep:
        # Day 10, PT-32 (docs/SECURITY.md "Day 10: PT-28 to PT-32"): filed before the await, so a stop (DELETE) or a
        # revoke (sign-out, account change) while its encoder and files go finds it here and wins. Not revivable, and
        # its token answers nothing, until then (_PARKING): its files go before a revived session writes new ones.
        session.expires = _PARKING
        _parked[session_id] = session
    try:
        await _end(session)
    except BaseException:
        if _parked.get(session_id) is session:
            del _parked[session_id]
        raise
    filed = _parked.get(session_id) is session
    # Still filed and still _PARKING: no stop, no revoke, no stop_all came meanwhile.
    if not (keep and filed and session.expires == _PARKING and session_id not in transcode._stopped
            and time.monotonic() < expires):
        if filed:
            del _parked[session_id]
        return False
    session.expires = expires
    _parked.move_to_end(session_id)
    mine = [k for k, s in _parked.items() if s.account == session.account]
    for old in mine[:-PARKED_PER_ACCOUNT]:
        del _parked[old]
    while len(_parked) > PARKED_MAX:
        _parked.popitem(last=False)
    log.info("native session parked", extra={"session": session_id, "media": session.media_id})
    return True


def parked(session_id: str) -> VodSession | None:
    """A parked session (its record: no encoder, no places), for the playback-token check of ``_hls_access``.

    Returns None while a session is still mid-``park()`` teardown (``_PARKING``) so callers never observe a
    half-parked record before ``_end()`` finishes removing its files.
    """
    session = _parked.get(session_id)
    return session if session is not None and session.expires != _PARKING else None


def _same_revive_owner(old: VodSession, victim: VodSession) -> bool:
    """Whether ``victim`` is this same caller's own slot blocker that ``revive`` may supersede. Day 37 audit: never one
    its player has fetched from since the parked session was last asked for: that is the session the window plays
    now, and the request reviving the old one is stale (an old player's late fragment, a probe from before)."""
    if victim.served and victim.last_fragment > old.last_access:
        return False
    return transcode.is_ghost(
        account=old.account,
        signin=old.owner,
        media_id=old.media_id,
        client_id=old.client_id,
        session_account=victim.account,
        session_signin=victim.owner,
        session_media_id=victim.media_id,
        session_client_id=victim.client_id,
    )


def _retire_sync(session: VodSession) -> None:
    """Tear down a session already popped from ``_sessions`` from synchronous ``revive``."""
    session.closed = True
    transcode.remember_ended(session.id, session.account)
    run = session.run
    if run is not None and run.proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            run.proc.kill()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None:
        task = loop.create_task(_end(session))
        _retiring.add(task)
        task.add_done_callback(_retiring.discard)
        return
    transcode.drop_hold(session.id)
    for task in list(session.pending.values()):
        task.cancel()
    session.cached_runs.clear()
    global _cache_size
    for key in list(_cache):
        if key[0] == session.id:
            _cache_size -= sum(map(len, _cache.pop(key)))
    shutil.rmtree(session.root / session.id, ignore_errors=True)


def revive(session_id: str, *, token: str = "", account: str = "") -> VodSession | None:
    """Day 9: a parked session back under its own id, as it was (film, timeline, soundtrack, quality, token), for a
    request with its playback token or from its account. None when it isn't parked, the request isn't its own, or it
    would need a place someone else holds: the server's sessions are full, its account plays on as many other screens
    as it may (it never stops another screen: only its own owner's ghost slot blocker may be superseded), or its
    ``low`` finds no GPU session free. The request then gets the 404 of an ended session, and the player starts a new
    one, as before. Nothing is awaited, so the checks and the revival are one step."""
    old = _parked.get(session_id)
    now = time.monotonic()
    if old is None or now >= old.expires:
        return None
    if not ((token and old.authorized(token)) or (account and account == old.account)):
        return None
    self_ghosts: list[VodSession] = []
    gone: set[str] = set()
    try:
        while (victim := _account_victim(old.account, old.owner, gone=gone)) is not None:
            if not _same_revive_owner(old, victim):
                return None
            gone.add(victim.id)
            self_ghosts.append(victim)
    except (transcode.TranscodeBusy, transcode.AccountLimit):
        return None
    if len(_sessions) - len(gone) >= transcode.MAX_HLS_SESSIONS:
        own_live = [s for s in _sessions.values() if s.id not in gone and _same_revive_owner(old, s)]
        if not own_live:
            return None
        chosen = min(own_live, key=lambda s: (s.last_fragment, s.created))
        gone.add(chosen.id)
        self_ghosts.append(chosen)
    session = replace(old, last_access=now, pending={}, closed=False, run=None, run_lock=asyncio.Lock(), created=now,
                      served=0, retried=set(), replaced=[], served_bytes=0, served_seconds=0.0,
                      resume="revived", cached_runs={})  # last_fragment kept; day-14 review: first run is no new start
    if transcode.optional_low(session.info):
        cpu = bool(session.info.get(transcode.CPU_LOW))
        held = None
        for g in self_ghosts:
            existing = transcode._gpu_holds.get(g.id)
            running = (
                (g.run is not None and g.run.proc.returncode is None)
                or bool(g.pending)
                or g.run_lock.locked()
                or g.id in _runs
            )
            if (existing is not None and existing.live and not existing.busy and not running
                    and isinstance(existing, transcode.CpuHold) == cpu):
                held = transcode.move_hold(g.id, session.id)
                if held is not None:
                    break
        if held is None:
            hold = transcode.hold_cpu if cpu else transcode.hold_encode  # day 19: a CPU low's
            if hold(session.id) is None:
                return None
    del _parked[session_id]
    for g in self_ghosts:
        _sessions.pop(g.id, None)
        log.info("native ghost session superseded by revival of same owner", extra={"session": g.id})
        _retire_sync(g)
    _sessions[session.id] = session
    if transcode.optional_low(session.info):
        transcode.forget_parked(session.owner)  # day 11: its low plays again; nothing to explain
    global _reaper
    if _reaper is None or _reaper.done():
        _reaper = asyncio.create_task(_reap())
    log.info("native session revived", extra={"session": session_id, "media": session.media_id})
    return session


async def _end(session: VodSession) -> None:
    """Stop a session already taken out of the table: its encoder, pending fragments, cache and files."""
    session_id = session.id
    session.closed = True
    transcode.remember_ended(session_id, session.account)  # day 10: its own player's late DELETE still answers 204
    await _stop_run(session)
    transcode.drop_hold(session_id)  # day 9: its GPU session is free once its run has stopped
    tasks = list(session.pending.values())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    session.cached_runs.clear()
    global _cache_size
    for key in list(_cache):
        if key[0] == session_id:
            _cache_size -= sum(map(len, _cache.pop(key)))
    await asyncio.to_thread(shutil.rmtree, session.root / session.id, True)


async def stop_all() -> None:
    if _reaper:
        _reaper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _reaper
    for session_id in list(_sessions):
        await stop(session_id)
    if _retiring:
        await asyncio.gather(*list(_retiring), return_exceptions=True)
    _parked.clear()


REAP_MAX_SLEEP = 15.0


async def _reap() -> None:
    """Park every session nobody asked anything of for IDLE_SECONDS (day 9: parked, not ended; see there), checked
    when the next one falls due (at most REAP_MAX_SLEEP apart), so it goes within a second of that, not 15 s on."""
    while _sessions:
        # A session with a fragment pending isn't due (day 9 review): counted, its stale last_access woke the reaper
        # every 50 ms until the fragment came. Its answer refreshes last_access (``_queue``).
        now = time.monotonic()
        due = min((s.last_access + IDLE_SECONDS for s in list(_sessions.values()) if not s.pending),
                  default=now + REAP_MAX_SLEEP)
        await asyncio.sleep(min(REAP_MAX_SLEEP, max(0.05, due - now + 0.01)))
        for session in list(_sessions.values()):
            # A request still waiting for its fragment (a slow encoder start, a disk stall) is not silence: parking
            # then would free the GPU hold under it (day 9 review, the lead). Day 9 review: a done one too, until its
            # callback has taken it out of ``pending`` and refreshed last_access.
            if session.pending:
                continue
            if time.monotonic() - session.last_access > IDLE_SECONDS:
                await park(session.id)
