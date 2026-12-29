"""Play files that are still downloading.

ffmpeg cannot read a downloading torrent file directly: pieces that have not arrived read as
zeros (or past the end of a short file), which ffmpeg takes for corrupt data or the end of the
film. So ffmpeg reads such files over HTTP from a small server bound to 127.0.0.1 inside this
process (the "gate"). It serves byte ranges and, when a range reaches a piece qBittorrent does
not have yet, waits for that piece instead of returning zeros. qBittorrent downloads Clearstream
torrents sequentially with the first and last pieces first, so the start of the film (and an MP4
index at the end) arrive early and playback can begin within seconds of the first megabytes.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
import re
import secrets
import struct
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from app import indexer
from app.formats import DOWNLOAD_SUFFIXES

log = logging.getLogger(__name__)

HAVE = 2  # qBittorrent piece state: downloaded and verified
_GATE_RANGE = re.compile(r"\s*bytes=\s*([0-9]{0,19})\s*-\s*([0-9]{0,19})\s*$")  # the gate's first range
CHUNK = 256 * 1024
PIECES_TTL = 1.0  # seconds a piece map is reused
WAIT_POLL = 0.25  # a reader waiting on a missing piece looks again this often, with a piece map this fresh
WAIT_SECONDS = 1800.0  # a reader waits this long for a missing piece before giving up
ENGINE_AWAY_SECONDS = 120.0  # day 47: a playing read waits this long for an engine that stopped answering mid-film
TOKENS_MAX = 64
# Get & play reserves READY_BYTES (or the entire shorter file), plus any larger known first segment and the
# index. The adaptive engine estimate below is for warm-up and diagnostics. See docs/GET-AND-PLAY.md.
# Adaptive estimate (docs/PLAY-NOW.md, "Streaming threshold"; docs/OPENING-ENGINE.md,
# "Riptide Neon v2 Slice 1"). Without a bitrate (neither container header nor ffprobe), or while the download runs
# slower than the film plays, the old fixed cushion: READY_BYTES. On a fast opening-engine swarm (>= FAST_MIN_PEERS
# peers and steady speed >= FAST_SPEED_MARGIN * rate), a tighter adaptive floor (FAST_START_SECONDS, min
# FAST_MIN_START_BYTES and 1 piece, always >= first_segment_bytes). Moderate / thin / qBittorrent swarms keep the
# conservative START_SECONDS cushion (min MIN_START_BYTES). Background ffprobe starts at PROBE_START_BYTES (2 MiB).
READY_BYTES = 24 * 1024 * 1024
MIN_START_BYTES = 8 * 1024 * 1024
FAST_MIN_START_BYTES = 3 * 1024 * 1024
START_SECONDS = 15.0
FAST_START_SECONDS = 6.0
SPEED_MARGIN = 1.15  # "fast enough" as the availability answer's ``smooth`` says it (watch.py)
FAST_SPEED_MARGIN = 2.5  # fast engine swarm: >= 2.5x bitrate on >= FAST_MIN_PEERS peers -> tighter opening
FAST_MIN_PEERS = 2
FAST_KEEP_MARGIN = 2.0  # a fast verdict stands while the swarm keeps >= 2x bitrate (#511 follow-up: no flip back)
FAST_HOLD_SECONDS = 30.0  # how long playback-info (speed=None) honors a recent Tier-1 fast qualification
# Day 27: the opening is judged on this many seconds of readings (``steady_speed``): one low reading (a ramp, a peer's
# pause: 0.0 MB/s once in the kit) no longer turns 8 MiB into 24, and a download that stays slow still gets 24.
STEADY_SECONDS = 5.0
PROBE_START_BYTES = 2 * 1024 * 1024
# Riptide 25 (docs/GET-AND-PLAY.md "Verified head by bitrate"): the full startup cache asks for READY_BYTES only
# while it must. Once the film's bitrate and the verified head's own growth rate are both known and the head grows at
# least as fast as the film plays, it asks for VERIFIED_START_SECONDS of the film plus what the download can't cover
# of VERIFIED_MARGIN x the bitrate over VERIFIED_COVER_SECONDS; never less than the first copied segment or
# FAST_MIN_START_BYTES, never more than READY_BYTES. Unknown bitrate or rate, or a head slower than the film: today's
# READY_BYTES. The rate is the verified head's growth over the last VERIFIED_WINDOW (at least VERIFIED_MIN_SPAN),
# capped by the file's downloaded bytes' own growth over the same span and counted only once those grew by at least
# VERIFIED_MIN_PIECES pieces: a missing piece landing behind pieces already fetched out of order moves the head by many
# pieces at once, and that jump is not download speed (#870 review).
VERIFIED_START_SECONDS = 8.0  # 4 HLS segments: the first copied one plus HLS_STARTUP_AHEAD, with room to spare
VERIFIED_MARGIN = 1.5
VERIFIED_COVER_SECONDS = 30.0
VERIFIED_WINDOW = 20.0
VERIFIED_MIN_SPAN = 2.0
VERIFIED_MIN_PIECES = 2
VERIFIED_EVERY = 0.5  # s between kept head samples (closer ones replace the newest): <= 41 samples per file
# s a "ready" granted under the rule stands, so playback-info agrees with the availability answer that offered Play;
# as long as Tier 1's fast hold, and dropped at once when the verified rate is gone (a stalled window, a recheck)
VERIFIED_HOLD = FAST_HOLD_SECONDS
# The rule's off switch: CLEARSTREAM_HEAD_RULE=0 sizes every full-cache opening as before Riptide 25 (READY_BYTES or
# the first copied segment), and so does any error inside the rule. The start report then says "off" or "error".
HEAD_RULE_ENV = "CLEARSTREAM_HEAD_RULE"
PROBE_WAIT = 1.0  # an availability poll waits this long for a probe it started, so Play is offered in that poll
PROBE_RETRY = 30.0  # a probe that failed (the opening was not readable yet) is tried again after this
PROBE_SLOTS = 2  # background probes at once: the probe pool (4 threads) stays free for someone pressing Play
OPENINGS_KEPT = 64  # downloads whose latest opening look ``last_opening`` remembers (watch.PLAY_STAGES_KEPT)
HELD_SECONDS = 30.0  # day 27: an opening that hasn't grown this long while its download moves is "held"
FOCUS_EVERY = 2.0  # s between the gate's deadline-window updates while reads go on (docs/OPENING-ENGINE.md, "focus")
HEARTBEAT_EVERY = 30.0  # s between keepalive focus refreshes while a playing reader blocks in writer.drain() (SIGSTOP)
PROBE_RANGE_BYTES = 256 * 1024  # short probe/EOF Range requests smaller than this don't displace a sequential cursor
WINDOW_HOLD = 10.0  # s a file Play waits for keeps a per-torrent engine's one window after its last ask (item 9)


@dataclass(frozen=True)
class PartialFile:
    info_hash: str
    index: int  # file index within the torrent
    path: Path  # path inside this container
    size: int
    offset: int  # byte offset of the file within the torrent's data
    piece_size: int

    @property
    def key(self) -> str:
        return f"{self.info_hash}:{self.index}"

    def piece(self, position: int) -> int:
        return (self.offset + position) // self.piece_size


def contiguous(pf: PartialFile, pieces: list[int], start: int, end: int) -> int:
    """How many bytes from ``start`` (up to ``end``, exclusive) are downloaded without a gap."""
    if start >= end:
        return 0
    first = pf.piece(start)
    last = pf.piece(end - 1)
    piece = first
    while piece <= last and piece < len(pieces) and pieces[piece] == HAVE:
        piece += 1
    if piece > last:
        return end - start
    return max(0, piece * pf.piece_size - pf.offset - start)


MP4_SUFFIXES = {".mp4", ".m4v", ".mov"}


def moov_range(pf: PartialFile, pieces: list[int]) -> tuple[int, int] | None:
    """Where an MP4 keeps its index (the ``moov`` box), found by walking the top-level boxes
    through the pieces downloaded so far. None while a box header that leads there is missing."""
    position = 0
    with pf.path.open("rb") as fh:
        # Day 31 (the fuzzer, docs/FUZZING.md): as many boxes as ``_mp4_walk`` reads. A file of 8-byte boxes was a
        # read per 8 bytes here, on every availability poll (134 million for a 1 GiB file).
        for _ in range(MP4_BOXES_WALKED):
            if position + 8 > pf.size:
                break
            if contiguous(pf, pieces, position, min(pf.size, position + 16)) < min(16, pf.size - position):
                return None
            header = _read_at(fh, position, 16)
            size, kind = int.from_bytes(header[:4], "big"), header[4:8]
            if size == 1 and len(header) >= 16:
                size = int.from_bytes(header[8:16], "big")
            elif size == 0:
                size = pf.size - position
            if size < 8:
                return None
            if kind == b"moov":
                return position, min(pf.size, position + size)
            position += size
    return None


MP4_SKIPPED = {b"free", b"skip", b"wide", b"mdat"}  # top-level boxes ffmpeg's mov demuxer passes without reading in
# A film has 3-5 top-level boxes, and a fragmented file's walk stops at its first moof. The desk's review: 4096
# (16 bytes read each), so a QuickTime file with many boxes before a moov at the end is still walked to its moov.
MP4_BOXES_WALKED = 4096


@dataclass(frozen=True)
class _Walk:
    ranges: list[tuple[int, int]]  # what ffmpeg reads at open besides the opening: the moov, and boxes it reads past it
    waiting: int | None  # where a header the walk needs isn't on disk yet (None: the walk is complete)
    past_mdat: bool
    moov: bool


def _mp4_walk(pf: PartialFile, pieces: list[int]) -> _Walk:
    """Day 28 evening (docs/GET-AND-PLAY.md "Day 28: ready, then 422 on a fast-start MP4"): an MP4's top-level boxes as
    ffmpeg's mov demuxer reads them on a seekable input, which the gate is. It reads each box's header until it has
    seen a ``moov`` and an ``mdat`` and the box just read ends at the file's end; a box after that point is read too,
    its header and, unless MP4_SKIPPED, all of it. A fast-start file whose ``mdat`` stops short of the end (a ``free``
    after it) made ffprobe wait at ``mdat``'s end for a piece nothing fetched: 20 s, then "Could not read this file's
    format" (the 422 at "ready" on the greedy re-measure's 0083). A file whose ``mdat`` runs to the end reads [moov]."""
    ranges: list[tuple[int, int]] = []
    position, moov, mdat = 0, False, False
    with pf.path.open("rb") as fh:
        for _ in range(MP4_BOXES_WALKED):
            if position + 8 > pf.size:
                break
            n = min(16, pf.size - position)
            if contiguous(pf, pieces, position, position + n) < n:
                return _Walk(ranges, position, mdat, moov)
            header = _read_at(fh, position, 16)
            size, kind = int.from_bytes(header[:4], "big"), header[4:8]
            if size == 1 and len(header) >= 16:
                size = int.from_bytes(header[8:16], "big")
            elif size == 0:
                size = pf.size - position
            if size < 8:
                break  # malformed: ffmpeg stops reading boxes here too
            end = min(pf.size, position + size)
            if kind == b"moov" and not moov:
                ranges.append((position, end))
            elif moov and mdat:  # ffmpeg could have stopped before this box, and didn't: it reads this one
                ranges.append((position, end if kind not in MP4_SKIPPED and end - position <= MOOV_READ_MAX
                               else position + n))
            moov, mdat = moov or kind == b"moov", mdat or kind == b"mdat"
            if kind == b"moof" or (moov and mdat and end >= pf.size):
                break  # (a fragmented file is read fragment by fragment: as before, only its moov counts)
            position = end
    return _Walk(ranges, None, mdat, moov)


def moov_hint(pf: PartialFile, pieces: list[int]) -> tuple[int, int] | None:
    """Day 28 round 4 (the re-measure's press 15): while the walk can't read a header past ``mdat`` (a ``moov`` there,
    or day 28 evening, the box after a fast-start file's ``mdat``), what it needs lies from there to the file's end.
    That range, for the opening engine's deadlines (``focus_ranges``): the engine's own tail guess missed a ``moov``
    that started 3 pieces before the end, and nothing else ever asked for it. None when the walk stopped before an
    ``mdat`` (the file's first piece), is complete, or the tail is implausibly long for an index."""
    walk = _mp4_walk(pf, pieces)
    if walk.waiting is None or not walk.past_mdat:
        return None
    if walk.moov:
        # The desk's review: the moov is known, so what's missing is one box header after mdat, at a known place.
        # Asking for the tail to the end (and nothing when it was over 64 MiB) fetched a large trailing box ahead of
        # the opening, or never asked for the header at all, and "ready" then waited for the download to reach it.
        return walk.waiting, min(pf.size, walk.waiting + 16)
    if pf.size - walk.waiting > MOOV_READ_MAX:
        return None
    return walk.waiting, pf.size


def focus_ranges(pf: PartialFile, pieces: list[int] | None) -> list[tuple[int, int]] | None:
    """The Tier-1 index ranges the opening engine is told to fetch first (``Gate._send_focus``): the file's index
    once known (``index_ranges``; ``[]`` means known no tail needed — no tail guess), else an MP4's ranges known so
    far and its tail past ``mdat`` (``moov_hint``), else an MKV's SeekHead target hints (``mkv_hint``), else None
    (unknown: the engine guesses its last 2 pieces). Only for deadlines: readiness still waits for the exact index."""
    if pieces is None:
        return None
    known = index_ranges(pf, pieces)
    if known is not None:
        return known[:64]
    suffix = pf.path.suffix.lower()
    if suffix in MP4_SUFFIXES and (hint := moov_hint(pf, pieces)) is not None:
        return [*_mp4_walk(pf, pieces).ranges, hint][:64]
    if suffix in MKV_SUFFIXES and (hints := mkv_hint(pf, pieces)) is not None:
        return hints[:64]
    return None


def seek_ranges(pf: PartialFile, pieces: list[int] | None) -> list[tuple[int, int]]:
    """Tier-2 seek index ranges (currently MKV ``Cues``): never required for initial ``0:00`` Play, sent separately
    as ``seek_index`` so the engine fetches them right after the opening completes (or during mid-file seeks)."""
    if pieces is None or pf.path.suffix.lower() not in MKV_SUFFIXES:
        return []
    return _mkv_walk(pf, pieces).cues[:64]


def _focus_plan(
    pf: PartialFile, pieces: list[int] | None,
) -> tuple[list[tuple[int, int]] | None, list[tuple[int, int]]]:
    """Single-pass (Tier-1 focus_ranges, Tier-2 seek_ranges) for ``Gate._send_focus``, also populating
    ``_container_rates`` off the event loop when ffprobe has not answered yet."""
    if pieces is None:
        return None, []
    from app import transcode

    need_rate = _probed_byte_rate(pf, transcode.partial_raw(pf.key)) is None
    if pf.path.suffix.lower() in MKV_SUFFIXES:
        walk = _mkv_walk(pf, pieces)
        if need_rate and walk.duration is not None:
            _remember_container_rate(pf, walk.duration)
        if walk.required is not None:
            return walk.required[:64], walk.cues[:64]
        return (walk.hints[:64] if walk.hints else None), walk.cues[:64]
    if need_rate:
        container_byte_rate(pf, pieces)
    return focus_ranges(pf, pieces), []


MOOV_READ_MAX = 64 * 1024 * 1024  # the largest MP4 index read to find the first keyframe (real ones: a few MiB)
SEGMENT_MARGIN = 256 * 1024  # what ffmpeg reads past the packet that closes the first segment (its buffers)


def _boxes(buf: bytes, start: int, end: int) -> dict[bytes, list[tuple[int, int]]]:
    """The boxes directly inside ``buf[start:end]``, by type: (payload start, payload end)."""
    found: dict[bytes, list[tuple[int, int]]] = {}
    at = start
    while at + 8 <= end:
        size, kind, head = int.from_bytes(buf[at:at + 4], "big"), buf[at + 4:at + 8], 8
        if size == 1:
            size, head = int.from_bytes(buf[at + 8:at + 16], "big"), 16
        elif size == 0:
            size = end - at
        if size < head or at + size > end:
            break
        found.setdefault(kind, []).append((at + head, at + size))
        at += size
    return found


def _field(buf: bytes, box: tuple[int, int], i: int, width: int = 4, skip: int = 8) -> int | None:
    """Field ``i`` (``width`` bytes each) of a full box's table: after its version and flags and its entry count
    (``skip``). None past the box's end."""
    at = box[0] + skip + width * i
    return int.from_bytes(buf[at:at + width], "big") if at + width <= box[1] else None


def _count(buf: bytes, box: tuple[int, int], skip: int = 4) -> int:
    return int.from_bytes(buf[box[0] + skip:box[0] + skip + 4], "big")


SAMPLES_LOOKED = 200_000  # a track's samples walked at most (an opening needs a few thousand)


def _track_end(buf: bytes, stbl: tuple[int, int], timescale: int, until: float | None,
               after: float) -> tuple[float, int] | None:
    """For one track: (time, end offset in the file) of the sample that closes the first segment, or None. ``until``
    None (the picture): the first keyframe at ``after`` seconds or later, the packet a copied segment ends at. A time
    (the sound): its last sample at or before it, read with the picture up to there. Decode times only: an edit list's
    or a composition offset's fraction of a second is within SEGMENT_MARGIN for an opening."""
    inner = _boxes(buf, *stbl)
    box: Callable[[bytes], tuple[int, int] | None] = lambda kind: (inner.get(kind) or [None])[0]  # noqa: E731
    stts, stss, stsz, stsc = box(b"stts"), box(b"stss"), box(b"stsz"), box(b"stsc")
    chunks, wide = (box(b"co64"), True) if box(b"co64") else (box(b"stco"), False)
    if not (stts and stsz and stsc and chunks) or timescale <= 0:
        return None
    keys = None if stss is None else {_field(buf, stss, i) for i in range(min(_count(buf, stss), 4096))}
    target, number, clock = None, 1, 0
    for row in range(_count(buf, stts)):
        count, delta = _field(buf, stts, 2 * row), _field(buf, stts, 2 * row + 1)
        if count is None or delta is None:
            return None
        for _ in range(count):
            t = clock / timescale
            if (until is None and t >= after and (keys is None or number in keys)) or (
                    until is not None and t <= until):
                target = (t, number)
            if (until is None and target) or (until is not None and t > until) or number > SAMPLES_LOOKED:
                break
            number, clock = number + 1, clock + delta
        else:
            continue
        break
    if target is None:
        return None
    uniform = _field(buf, stsz, 0, skip=4) or 0

    def size(n: int) -> int:
        return uniform or (_field(buf, stsz, n - 1, skip=12) or 0)

    sample, want, rows = 1, target[1], _count(buf, stsc)
    for i in range(rows):
        first, per = _field(buf, stsc, 3 * i), _field(buf, stsc, 3 * i + 1)
        last = (_field(buf, stsc, 3 * (i + 1)) or 0) - 1 if i + 1 < rows else _count(buf, chunks)
        if first is None or not per:
            return None
        for chunk in range(first, last + 1):
            if sample + per > want:
                at = _field(buf, chunks, chunk - 1, 8 if wide else 4)
                if at is None:
                    return None
                return target[0], at + sum(size(n) for n in range(sample, want + 1))
            sample += per
    return None


def first_segment_bytes(pf: PartialFile, pieces: list[int]) -> int:
    """Matroska AVC uses verified block headers below. Day 27b (docs/GET-AND-PLAY.md, item 4): how
    much of an MP4 a copied HLS start reads before its first playlist: through the first video keyframe at
    HLS_SEGMENT_SECONDS or later (the copied segment ends only there) and the sound up to it, from the moov. 0 when not
    known (not an MP4, its moov not on disk yet, an index this can't read). Production press 5 read "ready" with 8 MiB
    on disk and its piece 2 missing; the playlist then answered 503 for 8 s. In the CI image, a 20 s GOP MP4 did the
    same (8 MiB: 503; 12 MiB: the playlist in 1.6 s): "ready" counted 15 s at the average bitrate, not the GOP."""
    if pf.path.suffix.lower() in MKV_SUFFIXES:
        return _mkv_first_segment(pf, pieces)
    if pf.path.suffix.lower() not in MP4_SUFFIXES:
        return 0
    key = (str(pf.path), pf.size)
    if key in _segments:
        return _segments[key]
    from app.transcode import HLS_SEGMENT_SECONDS

    box = moov_range(pf, pieces)
    # Desk review: a moov that claims more than MOOV_READ_MAX (a broken or hostile file) is never read whole into
    # memory; the bytes rule answers instead.
    if box is None or box[1] - box[0] > MOOV_READ_MAX or contiguous(pf, pieces, box[0], box[1]) < box[1] - box[0]:
        return 0
    try:
        with pf.path.open("rb") as fh:
            buf = _read_at(fh, box[0], box[1] - box[0])
    except OSError:
        return 0
    tracks = []
    for trak in _boxes(buf, 16 if buf[:4] == b"\x00\x00\x00\x01" else 8, len(buf)).get(b"trak", []):
        mdia = (_boxes(buf, *trak).get(b"mdia") or [None])[0]
        inside = _boxes(buf, *mdia) if mdia else {}
        hdlr, mdhd, minf = ((inside.get(k) or [None])[0] for k in (b"hdlr", b"mdhd", b"minf"))
        stbl = (_boxes(buf, *minf).get(b"stbl") or [None])[0] if minf else None
        if not (hdlr and mdhd and stbl):
            continue
        kind = buf[hdlr[0] + 8:hdlr[0] + 12]
        version = buf[mdhd[0]]
        timescale = int.from_bytes(buf[mdhd[0] + (20 if version == 1 else 12):][:4], "big")
        if kind in (b"vide", b"soun"):
            tracks.append((kind, stbl, timescale))
    video = next((t for t in tracks if t[0] == b"vide"), None)
    first = _track_end(buf, video[1], video[2], None, HLS_SEGMENT_SECONDS) if video else None
    if first is None:
        need = 0  # no picture, or one read differently: the bytes rule (``start_bytes``) alone, as before
    else:
        ends = [first[1]] + [found[1] for kind, stbl, scale in tracks if kind == b"soun"
                             if (found := _track_end(buf, stbl, scale, first[0], 0.0)) is not None]
        need = min(pf.size, max(ends) + SEGMENT_MARGIN)
    if len(_segments) > 256:
        _segments.clear()
    _segments[key] = need
    return need


_segments: dict[tuple[str, int], int] = {}  # (path, size) -> first_segment_bytes, once its moov was read

# Instant container header bitrate reader (MP4 mvhd + MKV Info): <2 ms, zero subprocess, bounded on malformed files.
_MIN_CONTAINER_DURATION = 1.0  # s
_MAX_CONTAINER_DURATION = 24 * 3600.0  # 24 h (rejects uint32/uint64 sentinels & corrupt values)
_MIN_CONTAINER_RATE = 1_000.0  # 8 kbps
_MAX_CONTAINER_RATE = 250_000_000.0  # 2 Gbps
_MOOV_CHILDREN_WALKED = 256  # direct child boxes inside moov (real files have ~5-15)
_MKV_INFO_READ_MAX = 64 * 1024  # real Matroska Info elements are ~50-500 bytes
_MKV_INFO_CHILDREN_WALKED = 512
_MKV_INFO_CHECKS_MAX = 4  # cap SeekHead _INFO parse attempts per walk against forged multi-Info files
_state_lock = threading.Lock()  # guards _container_rates and _fast_keys across event loop & asyncio.to_thread workers
_container_rates: dict[tuple[str, int], float] = {}  # (path, size) -> bytes/s from container header


def _valid_container_rate(pf: PartialFile, duration: float | None) -> float | None:
    if duration is None or not math.isfinite(duration):
        return None
    if not (_MIN_CONTAINER_DURATION <= duration <= _MAX_CONTAINER_DURATION):
        return None
    if pf.size <= 0:
        return None
    rate = pf.size / duration
    if not math.isfinite(rate) or not (_MIN_CONTAINER_RATE <= rate <= _MAX_CONTAINER_RATE):
        return None
    return rate


def _remember_container_rate(pf: PartialFile, duration: float | None) -> float | None:
    rate = _valid_container_rate(pf, duration)
    if rate is not None:
        with _state_lock:
            if len(_container_rates) > 256:
                _container_rates.clear()
            _container_rates[(str(pf.path), pf.size)] = rate
    return rate


def _mp4_duration(pf: PartialFile, pieces: list[int]) -> float | None:
    """Duration in seconds from an MP4's ``moov`` -> ``mvhd`` box (v0 or v1), walking only box headers (<1 ms,
    no full-moov allocation, never reads unverified pieces). None when not yet on disk or malformed."""
    try:
        box = moov_range(pf, pieces)
    except OSError:
        return None
    if box is None:
        return None
    moov_start, moov_end = box
    if moov_end - moov_start < 16:
        return None
    try:
        with pf.path.open("rb") as fh:
            hdr_len = min(16, moov_end - moov_start)
            if contiguous(pf, pieces, moov_start, moov_start + hdr_len) < hdr_len:
                return None
            moov_hdr = _read_at(fh, moov_start, hdr_len)
            if len(moov_hdr) < 8:
                return None
            head = 16 if int.from_bytes(moov_hdr[:4], "big") == 1 else 8
            pos = moov_start + head
            for _ in range(_MOOV_CHILDREN_WALKED):
                if pos + 8 > moov_end:
                    break
                n = min(16, moov_end - pos)
                if contiguous(pf, pieces, pos, pos + n) < n:
                    return None
                chdr = _read_at(fh, pos, n)
                if len(chdr) < 8:
                    return None
                raw_size = int.from_bytes(chdr[:4], "big")
                ckind = chdr[4:8]
                chead = 8
                if raw_size == 1:
                    if len(chdr) < 16:
                        return None
                    csize = int.from_bytes(chdr[8:16], "big")
                    chead = 16
                elif raw_size == 0:
                    csize = moov_end - pos
                else:
                    csize = raw_size
                if csize < chead or pos + csize > moov_end:
                    break
                if ckind == b"mvhd":
                    pstart = pos + chead
                    plen = csize - chead
                    want = min(32, plen)
                    if want < 20 or contiguous(pf, pieces, pstart, pstart + want) < want:
                        return None
                    mvhd = _read_at(fh, pstart, want)
                    if len(mvhd) < 20:
                        return None
                    version = mvhd[0]
                    if version == 0:
                        timescale = int.from_bytes(mvhd[12:16], "big")
                        duration = int.from_bytes(mvhd[16:20], "big")
                        if timescale <= 0 or duration <= 0 or duration == 0xFFFFFFFF:
                            return None
                        return duration / timescale
                    if version == 1:
                        if len(mvhd) < 32:
                            return None
                        timescale = int.from_bytes(mvhd[20:24], "big")
                        duration = int.from_bytes(mvhd[24:32], "big")
                        if timescale <= 0 or duration <= 0 or duration == 0xFFFFFFFFFFFFFFFF:
                            return None
                        return duration / timescale
                    return None
                pos += csize
    except OSError:
        return None
    return None


def _mkv_info_duration(body: bytes) -> float | None:
    """Duration in seconds from a Matroska ``Info`` element's body (``TimestampScale`` + IEEE float ``Duration``)."""
    scale = 1_000_000  # Matroska default TimestampScale: 1,000,000 ns (1 ms per tick)
    duration: float | None = None
    at = 0
    for _ in range(_MKV_INFO_CHILDREN_WALKED):
        head = _vint(body, at, marker=True)
        size = _vint(body, at + head[1]) if head else None
        if head is None or size is None or size[0] < 0:
            break
        start = at + head[1] + size[1]
        end = start + size[0]
        if end > len(body):
            break
        if head[0] == _TIMESTAMPSCALE and 1 <= size[0] <= 8:
            val = int.from_bytes(body[start:end], "big")
            if val > 0:
                scale = val
        elif head[0] == _DURATION:
            if size[0] == 4:
                duration = struct.unpack(">f", body[start:end])[0]
            elif size[0] == 8:
                duration = struct.unpack(">d", body[start:end])[0]
        at = end
        if at >= len(body):
            break
    if duration is None or not math.isfinite(duration) or duration <= 0:
        return None
    return duration * (scale / 1_000_000_000.0)


def container_byte_rate(pf: PartialFile, pieces: list[int]) -> float | None:
    """Instant (<2 ms, zero-subprocess) container header bitrate estimate from MP4 ``mvhd`` or MKV ``Info``,
    cached by ``(path, size)`` once valid. Call from a worker thread (``readiness`` / ``_focus_plan``)."""
    key = (str(pf.path), pf.size)
    with _state_lock:
        cached = _container_rates.get(key)
    if cached is not None:
        return cached
    suffix = pf.path.suffix.lower()
    duration: float | None = None
    if suffix in MP4_SUFFIXES:
        duration = _mp4_duration(pf, pieces)
    elif suffix in MKV_SUFFIXES:
        duration = _mkv_walk(pf, pieces).duration
    return _remember_container_rate(pf, duration)


MKV_SUFFIXES = {".mkv", ".webm", ".mk3d", ".mka"}
_EBML = 0x1A45DFA3
_SEGMENT = 0x18538067
_SEEKHEAD = 0x114D9B74
_INFO = 0x1549A966
_TIMESTAMPSCALE = 0x2AD7B1
_DURATION = 0x4489
_CUES = 0x1C53BB6B
_CLUSTER = 0x1F43B675
HEADER_SCAN = 64 * 1024  # a Matroska SeekHead sits in the first few KB; never look further than this for it
# The largest second SeekHead read whole (the merge desk's review of the fuzzer's fix): one at the end that lists every
# cluster (mkvmerge --clusters-in-meta-seek) is ~21 bytes an entry, so 100 KB for 5,000 clusters and ~630 KB for
# 30,000; a 64 KiB cap dropped it and the Tags it lists from readiness, so ffprobe stalled at the gate. A SeekHead that
# claims a gigabyte (the fuzzer's reproducer) is still never read.
SEEKHEAD_READ_MAX = 16 * 1024 * 1024


def _vint(buf: bytes, at: int, *, marker: bool = False) -> tuple[int, int] | None:
    """An EBML variable-length integer at ``at``: (value, length), or None when cut off or invalid. ``marker``
    keeps the length bits (element IDs are written that way). An all-ones size ("unknown") reads as -1."""
    if at >= len(buf) or buf[at] == 0:
        return None
    length = 9 - buf[at].bit_length()
    if at + length > len(buf):
        return None
    value = buf[at] if marker else buf[at] & (0xFF >> length)
    for b in buf[at + 1:at + length]:
        value = (value << 8) | b
    if not marker and value == (1 << (7 * length)) - 1:
        return -1, length
    return value, length


_MKV_START_SCAN = 128 * 1024 * 1024
_MKV_START_ELEMENTS = 4096


def _mkv_first_segment(pf: PartialFile, pieces: list[int]) -> int:
    """A copied AVC segment closes on the next video keyframe at least HLS_SEGMENT_SECONDS in.
    Walk SimpleBlock headers in the verified prefix only, skipping payloads. Never require Cues.
    If the prefix ends mid-GOP, focus one more piece and check again. No speculative result is cached.
    Unsupported layouts, malformed elements and exhausted scan budgets keep the ordinary opening floor.
    """
    from app import transcode

    limit = min(pf.size, _MKV_START_SCAN)
    head = contiguous(pf, pieces, 0, limit)
    if head < min(PROBE_START_BYTES, pf.size) or head == pf.size:
        return 0
    raw_probe = transcode.partial_raw(pf.key)
    if raw_probe and not transcode.plan(raw_probe, "video/x-matroska")["copy_video"]:
        return 0  # e.g. High 10 AVC, where the encoder can force a keyframe
    remaining = _MKV_START_ELEMENTS
    clipped = False
    scale = 1_000_000
    video = audio = first_video = first_audio = None

    def elements(at: int, stop: int) -> Iterator[tuple[int, int, int, bytes]]:
        nonlocal remaining, clipped
        while at < stop and remaining:
            remaining -= 1
            if at >= head:
                clipped = True
                return
            raw = _read_at(fh, at, min(32, stop - at, head - at))
            tag = _vint(raw, 0, marker=True)
            size = _vint(raw, tag[1]) if tag else None
            if not tag or not size:
                if at + len(raw) == head and len(raw) < 16:
                    clipped = True  # the verified prefix can split even the next Cluster's header
                return
            start = at + tag[1] + size[1]
            end = stop if size[0] == -1 and tag[0] == _SEGMENT else start + size[0]
            if end < start or end > stop:
                return
            yield tag[0], start, end, raw[start - at:end - at]
            at = end

    try:
        with pf.path.open("rb") as fh:
            top = elements(0, pf.size)
            if (ebml := next(top, None)) is None or ebml[0] != _EBML:
                return 0
            segment = next(top, None)
            if segment is None or segment[0] != _SEGMENT:
                return 0
            for kind, start, stop, _ in elements(segment[1], segment[2]):
                if kind == _INFO:
                    for field, a, b, value in elements(start, stop):
                        if field == _TIMESTAMPSCALE and 0 < b - a == len(value) <= 8:
                            scale = int.from_bytes(value, "big") or scale
                elif kind == 0x1654AE6B:  # Tracks
                    for tag, a, b, _ in elements(start, stop):
                        if tag != 0xAE:  # TrackEntry
                            continue
                        fields = {k: v for k, lo, hi, v in elements(a, b)
                                  if k in (0x83, 0x86, 0xD7) and hi - lo == len(v)}
                        kind_id = int.from_bytes(fields.get(0x83, b""), "big")
                        number = int.from_bytes(fields.get(0xD7, b""), "big")
                        if kind_id == 1:
                            if video or not number or fields.get(0x86) != b"V_MPEG4/ISO/AVC":
                                return 0  # ambiguous selection or a possible transcode
                            video = number
                        elif kind_id == 2:
                            if audio or not number:
                                return 0  # the user's audio selection is unknown here
                            audio = number
                elif kind == _CLUSTER and video:
                    base = None
                    for tag, a, b, value in elements(start, stop):
                        if tag == 0xE7 and 0 < b - a == len(value) <= 8:  # Timestamp
                            base = int.from_bytes(value, "big")
                        elif tag == 0xA0:  # BlockGroup references need a different keyframe check
                            return 0
                        elif tag == 0xA3 and base is not None:
                            track = _vint(value, 0)
                            if not track or len(value) < track[1] + 3:
                                return 0
                            tick, flags = struct.unpack_from(">hB", value, track[1])
                            timestamp = base + tick
                            if track[0] == audio and first_audio is None:
                                first_audio = timestamp
                            if track[0] != video or not flags & 0x80:
                                continue
                            if first_video is None:
                                first_video = timestamp
                                continue
                            # FFmpeg counts from the earlier stream, but cuts only on video keyframes.
                            if audio and first_audio is None and first_video > 0:
                                return 0  # don't demand another piece with unknown audio timing
                            origin = min(first_video, first_audio) if first_audio is not None else first_video
                            if (timestamp - origin) * scale >= transcode.HLS_SEGMENT_SECONDS * 1_000_000_000:
                                return min(pf.size, b + SEGMENT_MARGIN) if b <= limit else 0
            if audio and first_audio is None:
                return 0
            if first_video is not None and clipped and head < limit and remaining:
                return min(limit, (pf.piece(head) + 1) * pf.piece_size - pf.offset)
    except OSError:
        return 0
    return 0


def _seek_entries(body: bytes) -> list[tuple[int, int]]:
    """(element ID, position within the segment) of each Seek in a SeekHead's body."""
    out: list[tuple[int, int]] = []
    at = 0
    while (head := _vint(body, at, marker=True)) and (size := _vint(body, at + head[1])) and size[0] >= 0:
        seek, at = body[at + head[1] + size[1]:at + head[1] + size[1] + size[0]], at + head[1] + size[1] + size[0]
        if head[0] != 0x4DBB:
            continue
        sid = pos = None
        k = 0
        while (h := _vint(seek, k, marker=True)) and (n := _vint(seek, k + h[1])) and n[0] >= 0:
            value = seek[k + h[1] + n[1]:k + h[1] + n[1] + n[0]]
            if h[0] == 0x53AB:
                sid = int.from_bytes(value, "big")
            elif h[0] == 0x53AC:
                pos = int.from_bytes(value, "big")
            k += h[1] + n[1] + n[0]
        if sid is not None and pos is not None:
            out.append((sid, pos))
    return out


@dataclass(frozen=True)
class _MkvWalk:
    required: list[tuple[int, int]] | None  # None while header or any required SeekHead target is missing; [] if none
    hints: list[tuple[int, int]]  # known + missing-target hints when required is None (for focus_ranges)
    cues: list[tuple[int, int]]  # Tier-2 Cues ranges (exact if header on disk, else 16-byte header hint)
    duration: float | None = None  # Duration in seconds from Info (TimestampScale + Duration), if present


def _mkv_walk(pf: PartialFile, pieces: list[int]) -> _MkvWalk:
    """Walk an MKV's EBML + SeekHead(s) for both Tier-1 required elements (Tags, Chapters, Attachments, SeekHead #2),
    Tier-2 ``Cues`` (for post-opening seeking without slowing initial 0:00 Play), and ``Info`` duration for instant
    container bitrate estimation. Returns ``required=None`` on OSError so unreadable/uncreated files never claim false
    ``index_ready=True``."""
    scan = min(pf.size, HEADER_SCAN)
    have = contiguous(pf, pieces, 0, scan)
    try:
        with pf.path.open("rb") as fh:
            buf = _read_at(fh, 0, have)
            if len(buf) < min(4, pf.size):
                return _MkvWalk(None, [], [])
            ebml = _vint(buf, 0, marker=True)
            if ebml is None or ebml[0] != _EBML:
                return _MkvWalk([], [], [])
            size = _vint(buf, ebml[1])
            seg = None if size is None or size[0] < 0 else _vint(buf, ebml[1] + size[1] + size[0], marker=True)
            if seg is None or size is None:
                return _MkvWalk(None if have < scan else [], [], [])
            if seg[0] != _SEGMENT:
                return _MkvWalk([], [], [])
            seg_size = _vint(buf, ebml[1] + size[1] + size[0] + seg[1])
            if seg_size is None:
                return _MkvWalk(None if have < scan else [], [], [])
            origin = ebml[1] + size[1] + size[0] + seg[1] + seg_size[1]  # positions in a SeekHead count from here
            entries: list[tuple[int, int]] = []
            info_duration: float | None = None
            at, front = origin, False
            while True:  # the top-level elements before the first Cluster: the SeekHead and Info are among the first
                head = _vint(buf, at, marker=True)
                length = _vint(buf, at + head[1]) if head else None
                if head is None or length is None:
                    if have < scan:
                        return _MkvWalk(None, [], [], info_duration)
                    break
                if head[0] == _CLUSTER or length[0] < 0:
                    front = True
                    break
                end = at + head[1] + length[1] + length[0]
                if head[0] == _SEEKHEAD:
                    if end > len(buf):
                        return _MkvWalk(None if have < scan else [], [], [], info_duration)
                    entries += _seek_entries(buf[at + head[1] + length[1]:end])
                elif head[0] == _INFO and end <= len(buf) and length[0] <= _MKV_INFO_READ_MAX:
                    info_duration = _mkv_info_duration(buf[at + head[1] + length[1]:end])
                at = end
                if at >= len(buf):
                    break
            if not entries and not front and have < scan:
                return _MkvWalk(None, [], [], info_duration)
            ranges: list[tuple[int, int]] = []
            hints: list[tuple[int, int]] = []
            cues: list[tuple[int, int]] = []
            missing_required = False
            seen: set[int] = set()
            info_checks = 0
            while entries:
                kind, pos = entries.pop(0)
                where = origin + pos
                if kind == _CLUSTER or where in seen or where >= pf.size:
                    continue
                seen.add(where)
                if kind == _CUES:
                    # Tier-2 seek index: never blocks initial 0:00 readiness; exact range if header is on disk, else
                    # a 16-byte header hint so opening_engine fetches Cues right after the opening completes.
                    n = min(16, pf.size - where)
                    if contiguous(pf, pieces, where, where + n) >= n:
                        head_bytes = _read_at(fh, where, 16)
                        head = _vint(head_bytes, 0, marker=True)
                        length = _vint(head_bytes, head[1]) if head else None
                        if head is not None and length is not None and length[0] >= 0:
                            stop = min(pf.size, where + head[1] + length[1] + length[0])
                            if stop > where and stop - where <= SEEKHEAD_READ_MAX and len(cues) < 64:
                                cues.append((where, stop))
                    elif len(cues) < 64:
                        cues.append((where, where + n))
                    continue
                n = min(16, pf.size - where)
                if contiguous(pf, pieces, where, where + n) < n:
                    missing_required = True
                    if len(hints) < 64:
                        hints.append((where, where + n))
                    continue
                head_bytes = _read_at(fh, where, 16)
                head = _vint(head_bytes, 0, marker=True)
                length = _vint(head_bytes, head[1]) if head else None
                if head is None or length is None or length[0] < 0:
                    continue  # not an element (a damaged index): ffmpeg skips it too
                stop = min(pf.size, where + head[1] + length[1] + length[0])
                if head[0] == _SEEKHEAD and stop - where > SEEKHEAD_READ_MAX:
                    # Day 31 (the fuzzer): one that claimed the rest of the file was read whole into memory (a
                    # gigabyte for a 1 GiB file); no real SeekHead is that big (SEEKHEAD_READ_MAX).
                    continue
                ranges.append((where, stop))
                if (info_duration is None and info_checks < _MKV_INFO_CHECKS_MAX
                        and head[0] == _INFO and length[0] <= _MKV_INFO_READ_MAX
                        and contiguous(pf, pieces, where, stop) == stop - where):
                    info_checks += 1
                    body = _read_at(fh, where + head[1] + length[1], stop - where - head[1] - length[1])
                    info_duration = _mkv_info_duration(body)
                if head[0] == _SEEKHEAD:  # a second SeekHead (often at the end) lists more of them
                    if contiguous(pf, pieces, where, stop) < stop - where:
                        missing_required = True
                        if len(hints) < 64:
                            hints.append((where, stop))
                        continue
                    body = _read_at(fh, where + head[1] + length[1], stop - where - head[1] - length[1])
                    entries += _seek_entries(body)
            if info_duration is not None:
                _remember_container_rate(pf, info_duration)
            return _MkvWalk(
                required=None if missing_required else ranges,
                hints=(hints + ranges)[:64] if missing_required else [],
                cues=cues,
                duration=info_duration,
            )
    except OSError:
        return _MkvWalk(None, [], [])


def mkv_ranges(pf: PartialFile, pieces: list[int]) -> list[tuple[int, int]] | None:
    """Byte ranges beyond the opening that ffmpeg reads while it opens a Matroska file: the top-level elements its
    SeekHead points to (Tags, Chapters, Attachments), except Cues, which it reads only on the first seek. mkvmerge
    writes the Tags last, after the Cues, so nearly every release needs the file's last bytes before ffprobe can
    answer (docs/PLAY-NOW.md). None while the bytes saying where those are have not arrived (or on OSError); [] when
    nothing else is needed (or the file is not Matroska after all: ffmpeg then decides)."""
    return _mkv_walk(pf, pieces).required


def mkv_hint(pf: PartialFile, pieces: list[int]) -> list[tuple[int, int]] | None:
    """Known required elements plus missing-target header hints from an MKV's SeekHead while ``mkv_ranges`` is still
    None (e.g. tail ``Tags``/``Attachments``/second ``SeekHead`` more than 2 pieces before EOF)."""
    walk = _mkv_walk(pf, pieces)
    return walk.hints or None


AVI_CHUNKS_WALKED = 4096  # an AVI has a handful of top-level chunks (hdrl, INFO, JUNK, movi, idx1)


def avi_ranges(pf: PartialFile, pieces: list[int]) -> list[tuple[int, int]] | None:
    """An AVI's ``idx1`` index, after the media data: ffmpeg reads it while opening the file. None while a chunk
    header that leads there is missing; [] for an AVI without one."""
    try:
        with pf.path.open("rb") as fh:
            if contiguous(pf, pieces, 0, min(pf.size, 12)) < min(12, pf.size):
                return None
            riff = _read_at(fh, 0, 12)
            if riff[:4] != b"RIFF" or riff[8:12] != b"AVI ":
                return []
            stop = min(pf.size, 8 + int.from_bytes(riff[4:8], "little"))
            position = 12
            for _ in range(AVI_CHUNKS_WALKED):  # day 31 (the fuzzer): never a read per 8 bytes of the file
                if position + 8 > stop:
                    break
                if contiguous(pf, pieces, position, position + 8) < 8:
                    return None
                chunk = _read_at(fh, position, 8)
                size = int.from_bytes(chunk[4:8], "little")
                if chunk[:4] == b"idx1":
                    return [(position, min(pf.size, position + 8 + size))]
                position += 8 + size + (size & 1)
            return []
    except OSError:
        return None


_ranges: dict[tuple[str, int], list[tuple[int, int]]] = {}  # (path, size) -> index_ranges, once known


def index_ranges(pf: PartialFile, pieces: list[int]) -> list[tuple[int, int]] | None:
    """Byte ranges besides the opening that must be on disk before ffmpeg can open the file (None: not known yet).
    Known ranges are kept, so the availability poll reads the file's header from the downloads disk once."""
    known = _ranges.get((str(pf.path), pf.size))
    if known is not None:
        return known
    found = _index_ranges(pf, pieces)
    if found:  # not an empty answer: that may only mean the file was not there yet
        if len(_ranges) > 256:
            _ranges.clear()
        _ranges[(str(pf.path), pf.size)] = found
    return found


def _index_ranges(pf: PartialFile, pieces: list[int]) -> list[tuple[int, int]] | None:
    suffix = pf.path.suffix.lower()
    if suffix in MP4_SUFFIXES:
        # An MP4 is unreadable without its index; unless the file was "fast-started" it sits at the end, among
        # the first pieces qBittorrent fetches. Wait for exactly those bytes, and any box ffmpeg reads past them.
        walk = _mp4_walk(pf, pieces)
        return walk.ranges if walk.waiting is None and walk.moov else None
    if suffix in MKV_SUFFIXES:
        return mkv_ranges(pf, pieces)
    if suffix == ".avi":
        return avi_ranges(pf, pieces)
    return []


def _probed_byte_rate(pf: PartialFile, raw: dict[str, Any] | None) -> float | None:
    """Average bytes/s strictly from ffprobe's answer (``raw``), or None if not yet probed."""
    fmt = (raw or {}).get("format") or {}
    try:
        duration = float(fmt.get("duration") or 0)
        bits = float(fmt.get("bit_rate") or 0)
    except (TypeError, ValueError):
        return None
    if bits > 0:
        return bits / 8
    if duration > 0:
        return pf.size / duration
    return None


def byte_rate(pf: PartialFile, raw: dict[str, Any] | None) -> float | None:
    """The film's average bytes per second: ffprobe's answer once probed, else the cached container header rate
    (MP4 ``mvhd`` / MKV ``Info``, populated off-loop by ``container_byte_rate``). Pure in-memory lookup."""
    probed = _probed_byte_rate(pf, raw)
    if probed is not None:
        return probed
    with _state_lock:
        return _container_rates.get((str(pf.path), pf.size))


# per file: its download speed readings of the last STEADY_SECONDS, each (time, speed, carried): ``carried`` marks an
# engine reading that is a capped warm's old rate (``dlspeed_carried``), not one the swarm sends now
_speeds: dict[str, list[tuple[float, float, bool]]] = {}
_fast_keys: dict[str, float] = {}  # per file: monotonic timestamp of last Tier-1 fast qualification (pruned by time)


def steady_speed(key: str, speed: float | None, now: float | None = None, *, carried: bool = False) -> float | None:
    """``speed`` (a download's reading now) as the opening judges it: the upper median of this file's readings of the
    last STEADY_SECONDS. One low reading among fast ones is ignored; once most of them are slow, ``start_bytes`` asks
    for READY_BYTES again (merge desk review: the team's best-of-5-s reading kept the 8 MiB opening for 5 s after a
    download slowed below the film's bitrate, an early start that could stall). Per file and pruned by time alone,
    with no shared cap: one account's polls never change another file's answer (rule 9); a joined download's readers
    already share its speed. ``carried``: this reading is a capped warm's old rate (``current_speed`` leaves it out)."""
    if speed is None:
        return None
    now = time.monotonic() if now is None else now
    for stale in [k for k, seen in _speeds.items() if seen[-1][0] < now - STEADY_SECONDS]:
        del _speeds[stale]
    seen = [r for r in _speeds.get(key, []) if r[0] >= now - STEADY_SECONDS] + [(now, speed, carried)]
    _speeds[key] = seen
    return sorted(r[1] for r in seen)[len(seen) // 2]


def current_speed(key: str, now: float | None = None) -> float | None:
    """Riptide Neon audit item 1 (docs/GET-AND-PLAY.md "Riptide Neon v2 audit fixes"): ``steady_speed``'s upper median
    over the readings the swarm sent (no ``carried`` one), the evidence the fast tier needs; None when there is none.
    A capped warm adopted over connected but choked peers reported its old peak for a few seconds: one such reading
    passed the fast tier (3 MiB) and Play stalled right after its first picture.

    r5 (docs/GET-AND-PLAY.md "Riptide r5"): a fast hold follows the swarm within a poll. None while the newest reading
    is carried (the swarm's own rate is unproven again), and never above the newest reading: a swarm that falls (or a
    counter that stops, which the engine reads as 0) drops the fast tier on that poll, not after most of 5 s."""
    now = time.monotonic() if now is None else now
    seen = [r for r in _speeds.get(key, []) if r[0] >= now - STEADY_SECONDS]
    sent = sorted(r[1] for r in seen if not r[2])
    if not sent or seen[-1][2]:
        return None
    return min(sent[len(sent) // 2], seen[-1][1])


def row_carried(row: dict[str, Any] | None) -> bool:
    """Whether an engine row's ``dlspeed`` is a capped warm's old rate (``dlspeed_carried``; never on qBittorrent's)."""
    return bool(isinstance(row, dict) and row.get("dlspeed_carried"))


# Riptide 25: per file, (time, verified head, downloaded bytes) samples of the last VERIFIED_WINDOW; and per file,
# (time, need) of the last "ready" the bitrate rule granted. Both pruned by time alone, no shared cap or account
# (rule 9).
_heads: dict[str, list[tuple[float, int, int]]] = {}
_granted: dict[str, tuple[float, int]] = {}


def verified_rate(key: str, head: int, now: float | None = None, *, done: int | None = None,
                  piece: int = 0) -> float | None:
    """Riptide 25: how fast this file's verified contiguous head grew (bytes/s) over the last VERIFIED_WINDOW, from
    the readiness looks themselves, never faster than its downloaded bytes ``done`` grew over the same span (a head
    that jumps as a missing piece lands behind out-of-order ones is not speed). None until VERIFIED_MIN_SPAN of samples,
    while ``done`` grew by under VERIFIED_MIN_PIECES pieces of ``piece`` bytes, or when the head did not grow. Counted
    from the window's oldest sample (often head 0 before the swarm connects), so it errs low, never high. Without
    ``done`` the head is its own download count."""
    now = time.monotonic() if now is None else now
    done = head if done is None else done
    with _state_lock:
        for stale in [k for k, seen in _heads.items() if seen[-1][0] < now - VERIFIED_WINDOW]:
            del _heads[stale]
        seen = [s for s in _heads.get(key, []) if s[0] >= now - VERIFIED_WINDOW]
        if seen and (head < seen[-1][1] or done < seen[-1][2]):
            seen = []  # the file shrank (a recheck, a new copy): its old samples no longer describe it
        if seen and now - seen[-1][0] < VERIFIED_EVERY and len(seen) > 1:
            seen[-1] = (now, head, done)
        else:
            seen.append((now, head, done))
        _heads[key] = seen
        first_at, first_head, first_done = seen[0]
    span = now - first_at
    grew = min(head - first_head, done - first_done)
    if span < VERIFIED_MIN_SPAN or grew <= 0 or done - first_done < VERIFIED_MIN_PIECES * piece:
        return None
    return grew / span


def done_bytes(pf: PartialFile, pieces: list[int]) -> int:
    """The file's downloaded pieces, in bytes (whole pieces; the rule reads only its growth)."""
    if pf.size <= 0:
        return 0
    return pieces[pf.piece(0):pf.piece(pf.size - 1) + 1].count(HAVE) * pf.piece_size


def verified_start_bytes(size: int, rate: float | None, verified: float | None, floor: int = 0) -> tuple[int, str]:
    """Riptide 25: the full startup cache's need for a file of ``size`` bytes playing at ``rate`` bytes/s whose
    verified head grows at ``verified`` bytes/s, never below ``floor`` (its first copied segment). Returns (need, why):
    "cache" is today's READY_BYTES (unknown bitrate or rate, a head slower than the film, or the rule reaching it),
    "rule" the smaller bitrate-sized head."""
    cache = min(size, max(READY_BYTES, floor))
    if not rate or rate <= 0 or not math.isfinite(rate) or verified is None or verified < rate:
        return cache, "cache"
    want = rate * VERIFIED_START_SECONDS + max(0.0, VERIFIED_MARGIN * rate - verified) * VERIFIED_COVER_SECONDS
    need = max(FAST_MIN_START_BYTES, floor, math.ceil(want))
    if need >= cache:
        return cache, "cache"
    return min(size, need), "rule"


def _verified_need(pf: PartialFile, pieces: list[int], head: int, floor: int,
                   now: float | None = None) -> tuple[int, str, float | None]:
    """The full startup cache's need for ``pf`` now, given its first copied segment ``floor``: the bitrate rule, or
    a smaller need it granted "ready" on within VERIFIED_HOLD (so playback-info, asking right after the availability
    answer that offered Play, never takes it back). A grant is dropped once the verified rate or the bitrate is gone."""
    from app import transcode

    now = time.monotonic() if now is None else now
    verified = verified_rate(pf.key, head, now, done=done_bytes(pf, pieces), piece=pf.piece_size)
    raw = transcode.partial_raw(pf.key)
    rate = byte_rate(pf, raw)
    # Only ``copy_video`` is read, and it doesn't depend on the container type (only ``direct`` does), so the empty
    # mime is exact here. A file played direct needs no segment cut at all, so the copy answer is the strict one.
    if not floor and (raw is None or transcode.plan(raw, "", hevc=True)["copy_video"]):
        # Phone check: a copied picture cuts its first HLS segment only at a keyframe 2 s in or later; with a 10 s GOP
        # 8 s of the film held no whole segment. Where that end isn't read (HEVC or BlockGroup Matroska, an unprobed
        # file, a whole file) the full cache stays. A transcode forces its own keyframes, so any head can start it.
        rate = None
    need, why = verified_start_bytes(pf.size, rate, verified, floor)
    usable = verified is not None and bool(rate) and math.isfinite(rate or 0.0)
    with _state_lock:
        for stale in [k for k, (at, _) in _granted.items() if at < now - VERIFIED_HOLD]:
            del _granted[stale]
        if not usable:
            _granted.pop(pf.key, None)
        granted = _granted.get(pf.key)
    if granted is not None and granted[1] < need:
        need, why = granted[1], "rule"
    return need, why, verified


def _grant(key: str, need: int, now: float | None = None) -> None:
    now = time.monotonic() if now is None else now
    with _state_lock:
        held = _granted.get(key)
        _granted[key] = (now, need if held is None else min(held[1], need))


_rule_failed = False  # the first error inside the rule is logged with its trace; later ones only show as "error"


def full_cache_need(pf: PartialFile, pieces: list[int], head: int) -> tuple[int, dict[str, Any]]:
    """The full startup cache's need, and what sized it for the start report. The pre-Riptide-25 need (READY_BYTES or
    the first copied segment) when the rule is switched off (HEAD_RULE_ENV=0) or raises; else ``_verified_need``,
    which itself returns exactly that need unless the rule fires ("rule")."""
    global _rule_failed
    floor = first_segment_bytes(pf, pieces)
    old = min(pf.size, max(READY_BYTES, floor))
    if os.environ.get(HEAD_RULE_ENV, "1").strip() == "0":
        return old, {"need_why": "off", "verified_bps": None}
    try:
        need, why, verified = _verified_need(pf, pieces, head, floor)
    except Exception:  # any failure in the rule falls back to today's need, never fails a start
        if not _rule_failed:
            _rule_failed = True
            log.exception("Riptide 25 head rule failed; full startup cache used")
        return old, {"need_why": "error", "verified_bps": None}
    return need, {"need_why": why, "verified_bps": None if verified is None else round(verified)}


SAME_SPEED = -1.0  # ``start_bytes``'s ``fast_speed`` default: the fast tier judges ``speed`` itself


def start_bytes(
    pf: PartialFile,
    speed: float | None = None,
    *,
    engine: bool = False,
    peers: int | None = None,
    seeds: int | None = None,
    head_bytes: int | None = None,
    warm_grace: bool = False,
    fast_speed: float | None = SAME_SPEED,
) -> int:
    """How much of the opening must be on disk before playback starts (3-tier rate-adaptive rule).

    - Fast engine swarm (``engine=True``, ``peers >= FAST_MIN_PEERS``, ``speed >= rate * FAST_SPEED_MARGIN``):
      ``min(moderate, max(fast_min, int(rate * FAST_START_SECONDS), 1 piece))`` (always <= moderate). Once fast,
      it stays fast while the judged speed holds ``rate * FAST_KEEP_MARGIN`` (2x) on >= FAST_MIN_PEERS peers.
    - Moderate swarm (``rate * SPEED_MARGIN <= speed < rate * FAST_SPEED_MARGIN``, or ``< FAST_MIN_PEERS``, or qBit):
      ``min(pf.size, READY_BYTES, max(MIN_START_BYTES, int(rate * START_SECONDS)))``.
      Also preserved strictly for a freshly-adopted capped engine warm (``warm_grace=True``, ``speed == 0``,
      ``seeds >= 1``, ``peers >= FAST_MIN_PEERS``) whose full moderate cushion is already on disk
      (``head_bytes >= moderate``). Stalled, 0-seed, or previously-degraded copies keep full ``READY_BYTES``.
    - Slow / unknown (``rate is None`` or ``speed < rate * SPEED_MARGIN``): ``min(pf.size, READY_BYTES)``.

    ``fast_speed`` (audit item 1): the speed the fast tier judges, the swarm's current one (``current_speed``), None
    for no current evidence (only a capped warm's carried rate): then never the fast tier. Left out: ``speed``.

    Leaving ``speed`` out of the adaptive estimate never asks for more than the answer
    with it did: it honors a recent Tier-1 fast qualification for ``pf.key``."""
    from app import transcode

    rate = byte_rate(pf, transcode.partial_raw(pf.key))
    if rate is None:
        return min(pf.size, READY_BYTES)
    moderate = min(pf.size, READY_BYTES, max(MIN_START_BYTES, int(rate * START_SECONDS)))
    fast_min = min(MIN_START_BYTES, FAST_MIN_START_BYTES)
    one_piece = min(pf.size, pf.piece_size) if pf.piece_size > 0 else 0
    fast = min(moderate, max(fast_min, int(rate * FAST_START_SECONDS), one_piece))
    now = time.monotonic()
    with _state_lock:
        for stale in [k for k, at in list(_fast_keys.items()) if at < now - FAST_HOLD_SECONDS]:
            _fast_keys.pop(stale, None)
        if speed is None:
            return fast if pf.key in _fast_keys else moderate
        judged = speed if fast_speed is not None and fast_speed < 0 else fast_speed
        # A fast verdict stands until the swarm really slows (under FAST_KEEP_MARGIN): a reading a little under 2.5x
        # (libtorrent's smoothed rate catching up after an in-place adopt) must not put the 8 MiB need back, nor
        # move the wait's percentage and time left (#511 follow-up, docs/GET-AND-PLAY.md).
        margin = FAST_KEEP_MARGIN if pf.key in _fast_keys else FAST_SPEED_MARGIN
        if (engine and peers is not None and peers >= FAST_MIN_PEERS
                and judged is not None and judged >= rate * margin):
            _fast_keys[pf.key] = now
            return fast
        _fast_keys.pop(pf.key, None)
    if (warm_grace and engine and speed == 0
            and peers is not None and peers >= FAST_MIN_PEERS
            and seeds is not None and seeds >= 1
            and head_bytes is not None and head_bytes >= moderate):
        return moderate
    if speed < rate * SPEED_MARGIN:
        return min(pf.size, READY_BYTES)
    return moderate


def opening_bytes(
    pf: PartialFile,
    pieces: list[int],
    speed: float | None = None,
    *,
    engine: bool = False,
    peers: int | None = None,
    seeds: int | None = None,
    head_bytes: int | None = None,
    warm_grace: bool = False,
    fast_speed: float | None = SAME_SPEED,
) -> int:
    """Keep the adaptive floor and any larger verified first-segment requirement for MP4 or Matroska."""
    return max(
        start_bytes(pf, speed, engine=engine, peers=peers, seeds=seeds, head_bytes=head_bytes, warm_grace=warm_grace,
                    fast_speed=fast_speed),
        first_segment_bytes(pf, pieces),
    )


def readiness(
    pf: PartialFile,
    pieces: list[int],
    speed: float | None = None,
    *,
    engine: bool = False,
    peers: int | None = None,
    seeds: int | None = None,
    warm_grace: bool = False,
    fast_speed: float | None = SAME_SPEED,
    full_cache: bool = False,
) -> dict[str, Any]:
    """Playback requires the opening (full cache or adaptive estimate)
    plus whatever else ffmpeg reads while opening the file (``index_ranges``). Reads a few header bytes from disk:
    call it from a worker thread. ``probe_ready``: enough is on disk for ffprobe to read the header without
    waiting (the gate's warm-up probe)."""
    from app import transcode

    head = contiguous(pf, pieces, 0, pf.size)
    ranges = index_ranges(pf, pieces)
    index_ready = ranges is not None and all(contiguous(pf, pieces, a, b) == b - a for a, b in ranges)
    if _probed_byte_rate(pf, transcode.partial_raw(pf.key)) is None:
        container_byte_rate(pf, pieces)
    extra: dict[str, Any] = {}
    if full_cache:
        # Swarm speed, even on a just-adopted warm, cannot stand in for verified contiguous bytes: the rule reads the
        # verified head's own growth (Riptide 25, ``verified_start_bytes``).
        need, extra = full_cache_need(pf, pieces, head)
    else:
        need = opening_bytes(pf, pieces, speed, engine=engine, peers=peers, seeds=seeds, head_bytes=head,
                             warm_grace=warm_grace, fast_speed=fast_speed)
    probe_ready = index_ready and head >= min(pf.size, PROBE_START_BYTES) and _has_data(pf)
    ready = head >= need and index_ready and (not full_cache or probe_ready)
    if ready and extra.get("need_why") == "rule":
        _grant(pf.key, need)
    return {"ready": ready, "head_bytes": head,
            "head_fraction": head / pf.size if pf.size else 0.0, "index_ready": index_ready, "need_bytes": need,
            "probe_ready": probe_ready,
            "opening": 100 if ready else opening_share(pf, pieces, head, need, ranges, settled=full_cache), **extra}


def opening_share(pf: PartialFile, pieces: list[int], head: int, need: int,
                  ranges: list[tuple[int, int]] | None, *, settled: bool = False) -> int | None:
    """Day 28 (docs/GET-AND-PLAY.md "Day 28: the wait's percentage"): how far a download is toward "ready", 0-99 (the
    caller says 100 when it is), the one number every client's Play wait shows. The opening (``need``) and the index
    ranges past it count byte for byte, as ``readiness`` waits for both. None while the need isn't settled: until the
    warm-up probe gives the film's bitrate, ``start_bytes`` holds READY_BYTES (24 MiB) in its place, and the probe
    (from PROBE_START_BYTES, 6 MiB) mostly lowers it to 8-12 MiB. A share of the 24 MiB climbed to about 25%, then
    played: the owner's P0 (day 28). ``settled`` (merge desk review): the probe failed (``Gate._probe_failed``), so
    READY_BYTES is the need for real, not a stand-in, and the share of it is shown."""
    from app import transcode

    probed = pf.size <= MIN_START_BYTES or byte_rate(pf, transcode.partial_raw(pf.key)) or not transcode.available()
    if not settled and not probed:
        return None
    spans = [(max(a, need), b) for a, b in ranges or [] if b > need]
    total = need + sum(b - a for a, b in spans)
    have = min(head, need) + sum(contiguous(pf, pieces, a, b) for a, b in spans)
    return min(99, have * 100 // total) if total > 0 else None


def _has_data(pf: PartialFile) -> bool:
    """The file's first bytes are not zeros (a preallocated file whose first piece qBittorrent has not written)."""
    try:
        with pf.path.open("rb") as fh:
            return any(_read_at(fh, 0, 16))
    except OSError:
        return False


def engine_holds(qbit: Any, info_hash: str) -> bool:
    """The opening engine holds this download (app/engine.py ``EngineRouter.engine_for``): its deadlines place the
    pieces, so the gate sends it the deadline window (``Gate.focus``) and the stuck-piece restart never runs. With
    CLEARSTREAM_DEADLINE_ENGINE off, ``state.qbit`` is qBittorrent's own client and this is always False."""
    engine_for = getattr(qbit, "engine_for", None)
    return engine_for is not None and engine_for(info_hash) is getattr(qbit, "opening", None)


FROZEN_SKIP = 20.0  # seconds after qBittorrent didn't answer during which the gate serves the last map without asking
STUCK_SECONDS = 12.0  # the first missing piece may sit "downloading" this long before a nudge
NUDGE_INTERVAL = 600.0  # at most one nudge per torrent in ten minutes (was a minute: a restart costs its peers)
NUDGE_SLOWER = 4.0  # a piece is stuck once it took this many times as long as a piece takes at the torrent's speed


class _MapLock:
    """One generation covers ordinary map updates until a 404 or a new add revokes it."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.users = 0
        self.generation = 0


class Pieces:
    """qBittorrent piece maps, cached briefly so many readers poll it once.

    Sequential download hands pieces to whichever peers are connected; a slow peer can hold one
    early piece for minutes while the rest of the file races ahead, and nothing after that piece
    can play. qBittorrent's API has no per-piece deadline, so when the first missing piece of a
    torrent someone is waiting on stays "downloading" for STUCK_SECONDS, the torrent is stopped
    and started again: the slow peer's claim is dropped and, the download being sequential, that
    piece is the first one requested again, from the fastest peers.
    """

    def __init__(self, qbit: Any, *, automation: bool = True) -> None:
        self.qbit = qbit
        self.automation = automation  # False (beta, CLEARSTREAM_QBIT_AUTOMATION): never restarts a torrent itself
        self._cache: dict[str, tuple[float, list[int]]] = {}
        self._locks: dict[str, _MapLock] = {}
        self._first_gap: dict[str, tuple[int, float]] = {}
        self._nudged: dict[str, float] = {}
        self._failed: dict[str, tuple[float, Exception]] = {}  # qBittorrent's last unanswered map ask, by torrent
        # Is someone playing this torrent now (the gate's open reads)? Set by Gate; None: unknown (any reader counts).
        self.playing: Callable[[str], bool] | None = None
        self._frozen_at: float | None = None  # day 22: when qBittorrent last didn't answer a look (``frozen``)

    def note_unanswered(self) -> None:
        """qBittorrent didn't answer a look (a timeout, or not within a caller's bound): ``frozen`` from now."""
        self._frozen_at = time.monotonic()

    def frozen(self) -> bool:
        """Day 22 (docs/STREAMING.md "Day 22: server", item 3): qBittorrent didn't answer a look in the last FROZEN_SKIP
        seconds and has answered nothing since (its client's last answer, ``_answered_at``, or a map of ours). The gate
        then serves what the last map shows without asking (a second 10 s wait at every new start, day 21's limit)."""
        at = self._frozen_at
        if at is None or time.monotonic() - at > FROZEN_SKIP:
            return False
        answered = getattr(self.qbit, "_answered_at", None)
        if isinstance(answered, float) and answered > at:
            self._frozen_at = None
            return False
        return True

    def _map_lock(self, info_hash: str) -> _MapLock:
        if info_hash not in self._locks:
            self._locks[info_hash] = _MapLock()
        return self._locks[info_hash]

    @contextlib.asynccontextmanager
    async def _locked(self, info_hash: str) -> AsyncIterator[_MapLock]:
        # Count waiters before acquiring. Lock.locked() is false between release and the next task waking.
        entry = self._map_lock(info_hash)
        entry.users += 1
        try:
            async with entry.lock:
                yield entry
        finally:
            entry.users -= 1
            if not entry.users and info_hash not in self._cache:
                del self._locks[info_hash]

    def invalidate(self, info_hash: str) -> None:
        """Drop stale coverage immediately, including reads that already calculated a contiguous run."""
        self._cache.pop(info_hash, None)
        if entry := self._locks.get(info_hash):
            entry.generation += 1
            if not entry.users:
                del self._locks[info_hash]

    async def _read_map(self, info_hash: str, entry: _MapLock) -> list[int]:
        from app.qbit import QbitTorrentGone

        generation = entry.generation
        try:
            pieces = await self.qbit.piece_states(info_hash)
        except QbitTorrentGone:
            self.invalidate(info_hash)
            raise
        if entry.generation != generation:
            raise QbitTorrentGone("piece map superseded during lookup")
        return pieces

    async def get(self, info_hash: str, first_piece: int = 0, max_age: float = PIECES_TTL) -> list[int]:
        """``first_piece``: where the file being played starts; only gaps from there on can hold
        playback up (another file in the same torrent may be missing pieces nobody waits for).
        ``max_age``: a reader waiting on a missing piece asks for a fresher map (WAIT_POLL)."""
        from app.qbit import QbitError, QbitTorrentGone, QbitUnavailable

        cached = self._cache.get(info_hash)
        if cached and cached[0] > time.monotonic() - max_age:
            pieces = cached[1]
        else:
            asked = time.monotonic()
            async with self._locked(info_hash) as entry:
                cached = self._cache.get(info_hash)
                failed = self._failed.get(info_hash)
                if cached and cached[0] > time.monotonic() - max_age:
                    pieces = cached[1]
                elif failed and failed[0] >= asked:
                    # Day-21 review (docs/STREAMING.md "Day 21: review fixes"): the ask this reader waited behind
                    # went unanswered (a 10 s timeout); it shares that answer, as it would a map, not a 10 s of its own.
                    raise failed[1]
                else:
                    try:
                        pieces = await self._read_map(info_hash, entry)
                    except QbitError as exc:
                        self._failed[info_hash] = (time.monotonic(), exc)
                        if isinstance(exc, QbitUnavailable):  # not answering (not a torrent it doesn't know)
                            self.note_unanswered()
                        raise
                    self._failed.pop(info_hash, None)
                    self._frozen_at = None
                    self._cache[info_hash] = (time.monotonic(), pieces)
        entry = self._map_lock(info_hash)
        generation = entry.generation
        await self._unstick(info_hash, pieces, first_piece)
        if entry.generation != generation:
            raise QbitTorrentGone("piece map revoked during restart")
        return pieces

    def landed(self, info_hash: str) -> int | None:
        """How many pieces of this download the shared map last showed downloaded, or None when there is no map yet.
        No qBittorrent ask and no stuck-piece check: a held availability ask's cheap look between whole answers
        (``watch._look``, PT-11) reads it right after ``fresh``."""
        cached = self._cache.get(info_hash)
        return None if cached is None else cached[1].count(HAVE)

    def last(self, info_hash: str) -> list[int] | None:
        """The shared map as last read, however old, or None: no qBittorrent ask. Pieces only arrive, so an old map
        is short of the download, never past it (day 21: playback-info while qBittorrent doesn't answer)."""
        cached = self._cache.get(info_hash)
        return None if cached is None else cached[1]

    async def fresh(self, info_hash: str, max_age: float = WAIT_POLL) -> None:
        """Bring the shared map to at most ``max_age`` old, so the next ``get`` of any reader sees it. No stuck-piece
        check (``get`` runs it with the reader's own first piece): an availability ask held until the opening is on
        disk (``watch.held_availability``) only wants to notice it within ``max_age``."""
        from app.qbit import QbitTorrentGone

        cached = self._cache.get(info_hash)
        if cached and cached[0] > time.monotonic() - max_age:
            return
        async with self._locked(info_hash) as entry:
            cached = self._cache.get(info_hash)
            if not cached or cached[0] <= time.monotonic() - max_age:
                asked = time.monotonic()
                try:
                    pieces = await self._read_map(info_hash, entry)
                except QbitTorrentGone:
                    log.info("partial-file gate: piece map missing during refresh")
                    raise
                self._cache[info_hash] = (asked, pieces)
                self._frozen_at = None

    async def _unstick(self, info_hash: str, pieces: list[int], first_piece: int = 0) -> None:
        """Restart the torrent only when a restart can help (docs/PLAY-NOW.md "Stuck, queued and slow copies"). The
        user team saw it restart a 40 KB/s one-seed copy about 25 s in, dropping its only peer, and restart
        someone else's S03 pack twice because a title sheet's availability read its pieces. So: someone must be
        playing the torrent (``playing``, the gate's open reads; an availability read is not), at least two peers
        must be connected, the piece must have taken NUDGE_SLOWER times as long as one piece takes at the
        torrent's own speed (a slow copy is slow everywhere, not stuck), and once per NUDGE_INTERVAL. Never for a
        download the opening engine holds (``engine_holds``): its deadlines already ask a second peer for a late
        piece, and a restart would only drop its peers."""
        if not self.automation or engine_holds(self.qbit, info_hash):
            return
        gap = next((i for i in range(first_piece, len(pieces)) if pieces[i] != HAVE), None)
        now = time.monotonic()
        if gap is None or pieces[gap] != 1:  # complete, or the gap is not requested (unwanted file)
            self._first_gap.pop(info_hash, None)
            return
        piece, since = self._first_gap.get(info_hash, (gap, now))
        if piece != gap:
            piece, since = gap, now
        self._first_gap[info_hash] = (piece, since)
        # Never nudged is no entry, not a time of 0: monotonic() counts from boot, so on a host up for under
        # NUDGE_INTERVAL (a fresh CI runner, a family server after a power cut) ``now - 0.0`` would read as a nudge
        # a moment ago and a stuck torrent would never be restarted.
        last_nudge = self._nudged.get(info_hash)
        if now - since < STUCK_SECONDS or (last_nudge is not None and now - last_nudge < NUDGE_INTERVAL):
            return
        if self.playing is not None and not self.playing(info_hash):
            return  # nobody is reading it: an availability poll, a title sheet, someone else's download
        listed = getattr(self.qbit, "torrents", None)  # a bare test double may have no torrent list
        if listed is not None:
            try:
                raw = next((t for t in await listed() if str(t.get("hash", "")).lower() == info_hash.lower()), None)
            except Exception:  # noqa: BLE001 - not knowing is no reason to restart someone's download
                return
            if raw is None:
                return
            if int(raw.get("num_seeds") or 0) + int(raw.get("num_leechs") or 0) < 2:
                return  # its only peer would be dropped, and the same peer is all it can come back to
            speed = float(raw.get("dlspeed") or 0)
            size = float(raw.get("total_size") or raw.get("size") or 0)
            if speed > 0 and size > 0 and now - since < NUDGE_SLOWER * size / len(pieces) / speed:
                return  # one piece takes this long at the speed the whole torrent gets: slow, not stuck
        self._nudged[info_hash] = now
        self._first_gap[info_hash] = (piece, now)
        log.info("piece stuck; restarting torrent", extra={"hash": info_hash, "piece": piece})
        try:
            await self.qbit.pause([info_hash])
            await asyncio.sleep(1.0)
        finally:
            await self.qbit.resume([info_hash])


def _container_path(save_path: str, name: str, save_root: str, downloads: Path) -> Path | None:
    """Map qBittorrent's path for a torrent file onto the downloads folder in this container."""
    if not name:
        return None
    full = PurePosixPath(save_path or save_root) / name
    try:
        rel = full.relative_to(PurePosixPath(save_root))
    except ValueError:
        return None
    if not rel.parts or ".." in rel.parts:
        return None
    return downloads / rel.as_posix()


KNOWN_SECONDS = 300.0  # a file qBittorrent last listed as downloading is taken as such this long while it can't answer


@dataclass(frozen=True)
class _Known:
    at: float  # when qBittorrent last listed the file as downloading (with no file: when its look first failed)
    pf: PartialFile | None
    unanswered: bool  # the latest look at this file failed: qBittorrent didn't answer


def _knowns(state: Any) -> dict[Path, _Known]:
    known: dict[Path, _Known] | None = getattr(state, "_partial_known", None)
    if known is None:
        known = state._partial_known = {}
    return known


async def find(state: Any, path: Path, torrents: list[dict[str, Any]] | None = None) -> PartialFile | None:
    """The unfinished torrent file stored at ``path``, or None when the file is complete/unknown. Day 21
    (docs/STREAMING.md "Day 21: a qBittorrent timeout"): each answer is remembered per file, for ``recall`` and
    ``unanswered``. A host freeze made qBittorrent's list time out (10 s) and playback-info answered as for a finished
    film: the player stopped holding at the edge and called a copy still downloading damaged."""
    from app.qbit import QbitError, QbitUnavailable

    known, now = _knowns(state), time.monotonic()
    for stale in [p for p, k in known.items() if now - k.at > KNOWN_SECONDS]:
        del known[stale]
    try:
        pf = await _find(state, path, torrents)
    except QbitError as exc:
        late(state, path, gate=isinstance(exc, QbitUnavailable))
        raise
    if torrents is None:  # day 22: a list of its own answered
        gate_for(state).pieces._frozen_at = None
    if pf is None:
        known.pop(path, None)  # qBittorrent said: finished, or not a download
    else:
        known[path] = _Known(now, pf, False)
    return pf


def late(state: Any, path: Path, *, gate: bool = True) -> None:
    """The latest look at ``path`` didn't answer: qBittorrent failed (``find``), or didn't answer within a caller's
    bound (day 22: playback-info's PLAYBACK_QBIT_WAIT; its ``find`` goes on, and its answer replaces this).
    ``unanswered`` then says so, and with ``gate`` the gate serves the last map without asking (``Pieces.frozen``)."""
    known, seen = _knowns(state), _knowns(state).get(path)
    known[path] = _Known(seen.at, seen.pf, True) if seen else _Known(time.monotonic(), None, True)
    if gate:
        gate_for(state).pieces.note_unanswered()


def recall(state: Any, path: Path) -> PartialFile | None:
    """The file at ``path`` as qBittorrent last listed it downloading, up to KNOWN_SECONDS ago, else None. For a look
    that failed: pieces only arrive, so the file is still partial (read through the gate) until qBittorrent says not."""
    seen = _knowns(state).get(path)
    return seen.pf if seen and time.monotonic() - seen.at <= KNOWN_SECONDS else None


def unanswered(state: Any, path: Path) -> bool:
    """Whether the latest look at ``path`` (``find``) failed because qBittorrent didn't answer."""
    seen = _knowns(state).get(path)
    return bool(seen and seen.unanswered)


async def _find(state: Any, path: Path, torrents: list[dict[str, Any]] | None = None) -> PartialFile | None:
    """``find``'s look at qBittorrent's lists."""
    from app.watch import parked

    downloads = Path(state.settings.downloads_dir)
    save_root = state.settings.qbit_save_path
    if torrents is None:
        torrents = await state.qbit.torrents()
    for t in torrents:
        if float(t.get("progress", 0) or 0) >= 1 and not parked(t):
            continue
        if t.get("state") in ("metaDL", "forcedMetaDL"):
            continue
        content = _container_path("", str(t.get("content_path") or ""), save_root, downloads)
        if content is None or content == downloads or not (path == content or content in path.parents):
            continue
        info_hash = str(t["hash"]).lower()
        files = sorted(await state.qbit.files(info_hash), key=lambda f: int(f.get("index", 0)))
        piece_size = int((await state.qbit.properties(info_hash)).get("piece_size") or 0)
        if piece_size <= 0:
            continue
        offset = 0
        for f in files:
            size = int(f.get("size") or 0)
            pr = f.get("piece_range")
            if isinstance(pr, list | tuple) and pr:
                try:
                    first = int(pr[0])
                except (TypeError, ValueError):
                    first = -1
                if first >= 0 and offset // piece_size < first:
                    offset = first * piece_size
            where = _container_path(str(t.get("save_path") or ""), str(f.get("name") or ""), save_root, downloads)
            if where == path:
                if float(f.get("progress", 0) or 0) >= 1:
                    break
                return PartialFile(info_hash, int(f.get("index", 0)), path, size, offset, piece_size)
            offset += size
    return None


class Gate:
    """Loopback HTTP byte-range server for ffmpeg/ffprobe that waits for missing pieces."""

    def __init__(self, pieces: Pieces) -> None:
        self.pieces = pieces
        pieces.playing = lambda info_hash: bool(self.reading(info_hash))  # Pieces._unstick restarts only these
        self._server: asyncio.base_events.Server | None = None
        self._port = 0
        self._files: dict[str, tuple[float, PartialFile, bool]] = {}  # token -> (issued, file, a playback read)
        # Release channels (docs/OPERATIONS.md): token -> the account whose request made it. The gate's own server
        # serves the reads in the context of whoever started it, so each read gets its own account back (qbit.ACCOUNT:
        # beta refuses its agents' qBittorrent changes, the open hook's priority lowering included).
        self._accounts: dict[str, str | None] = {}
        self._starting = asyncio.Lock()
        self._handlers: set[asyncio.Task[None]] = set()
        self._reading: dict[str, int] = {}  # PartialFile.key -> open reads: someone is playing that file now
        self._token_reads: dict[str, int] = {}  # token -> open reads: active tokens are never evicted
        self._probing: dict[str, asyncio.Task[None]] = {}  # PartialFile.key -> its warm-up probe, while it runs
        self._probe_failed: dict[str, float] = {}
        self._probe_slots: asyncio.Semaphore | None = None
        # Called (on the loop) when a file's first read opens: watch lowers a queue jump in another file of that
        # torrent, which would share its bandwidth (docs/GET-AND-PLAY.md "Round 4").
        self.opened: Callable[[PartialFile], None] | None = None
        # Day 26: what the latest availability look found of each download's opening (``opening``), by info hash.
        # Only watch's "get and play stages" line reads it; never served.
        self.openings: dict[str, dict[str, Any]] = {}
        # Day 27, the opening engine's deadline window (``focus``), by PartialFile.key: the latest window not yet
        # sent, the one call in flight, and (monotonic time, read offset) of the latest window asked for.
        self._focus_next: dict[str, tuple[PartialFile, int, bool, int | None]] = {}
        self._focusing: dict[str, asyncio.Task[None]] = {}
        # Item 9: by info hash, (file index, monotonic time) of the file holding the engine's one window per torrent.
        self._windows: dict[str, tuple[int, float]] = {}
        self._focused: dict[str, tuple[float, int]] = {}
        # Per-connection active playing readers: PartialFile.key -> {stream_task: [start, end, current_pos]}.
        # Keeps tiny probe/EOF Range requests from overwriting the main sequential cursor and merges multi-viewer reads.
        self._readers: dict[str, dict[asyncio.Task[None], list[int]]] = {}
        # Day 28 evening: by PartialFile.key, (offset, monotonic time) of the latest spot a read waited at for a piece
        # and wasn't served since (``waited_at``: the /hls refusal's log line says where its probe waited).
        self._waits: dict[str, tuple[int, float]] = {}

    def _wait_at(self, pf: PartialFile, position: int) -> None:
        if (self._waits.get(pf.key) or (None,))[0] != position:
            self._waits.pop(pf.key, None)
            self._waits[pf.key] = (position, time.monotonic())
            while len(self._waits) > OPENINGS_KEPT:
                self._waits.pop(next(iter(self._waits)))

    def waited_at(self, pf: PartialFile, within: float) -> float | None:
        """Where in ``pf`` (a share of its size, 4 places) a read waited for a piece in the last ``within`` seconds and
        wasn't served since, or None. Day 28 evening: a probe that timed out says where it waited, never a name."""
        found = self._waits.get(pf.key)
        if found is None or time.monotonic() - found[1] > within or not pf.size:
            return None
        return round(found[0] / pf.size, 4)

    def focus(self, pf: PartialFile, *, position: int, playing: bool, need: int | None = None) -> None:
        """Tell the opening engine what this file needs next (``TorrentEngine.focus``, docs/OPENING-ENGINE.md "The
        Clearstream part"): its index ranges, its opening (``need``; ``start_bytes`` when not given) and the read
        ``position``. In the background, one call per file at a time; a newer window replaces one not yet sent, so the
        last always arrives (``playing: false`` at the last close). Nothing at all, not even a task, for a download
        qBittorrent holds, with the flag off, or on beta (``Pieces.automation``)."""
        pieces = self.pieces  # (a test's bare piece source may have neither part)
        qbit = getattr(pieces, "qbit", None)
        if not getattr(pieces, "automation", True) or not engine_holds(qbit, pf.info_hash):
            return
        now = time.monotonic()
        if not getattr(getattr(qbit, "opening", None), "focus_per_file", False):
            # Item 9 (TORRENT-ENGINES.md): this engine keeps ONE window per torrent, and a focus naming another file
            # clears it. So one file of a torrent holds it: the file being read, else the last one asked for within
            # WINDOW_HOLD. A playing read takes it from a mere wait; nothing takes it from a file being read.
            owner = self._windows.get(pf.info_hash)
            if owner is not None and owner[0] != pf.index and (
                    owner[0] in self.reading(pf.info_hash) or (not playing and now - owner[1] < WINDOW_HOLD)):
                return
            self._windows.pop(pf.info_hash, None)  # (re-inserted: the oldest-used goes first at the cap)
            self._windows[pf.info_hash] = (pf.index, now)
            while len(self._windows) > OPENINGS_KEPT:
                self._windows.pop(next(iter(self._windows)))
        self._focus_next[pf.key] = (pf, position, playing, need)
        if playing:  # (only reads: the last close's ``playing: false`` and the FOCUS_EVERY throttle read it)
            self._focused[pf.key] = (now, position)
        running = self._focusing.get(pf.key)
        if running is not None and not running.done():
            return
        task = asyncio.create_task(self._send_focus(pf.key))
        self._focusing[pf.key] = task

        def done(finished: asyncio.Task[None]) -> None:
            if self._focusing.get(pf.key) is finished:
                self._focusing.pop(pf.key, None)

        task.add_done_callback(done)

    def _is_short_probe(self, key: str, start: int, end: int) -> bool:
        """True when a tiny probe/EOF Range (< PROBE_RANGE_BYTES) runs alongside an active sequential reader."""
        if end - start >= PROBE_RANGE_BYTES:
            return False
        readers = self._readers.get(key)
        return bool(readers and any(r[1] - r[0] >= PROBE_RANGE_BYTES for r in readers.values()))

    def _active_positions(self, key: str) -> list[int]:
        """Sorted active cursor positions for ``key``: sequential readers when any exist, else all active readers."""
        readers = self._readers.get(key)
        if not readers:
            return []
        seq = [r[2] for r in readers.values() if r[1] - r[0] >= PROBE_RANGE_BYTES]
        chosen = seq or [r[2] for r in readers.values()]
        return sorted(set(chosen))

    def _refocus(self, pf: PartialFile, position: int) -> None:
        """A playing read is at ``position``: update its cursor and refresh the window at most every FOCUS_EVERY."""
        readers = self._readers.get(pf.key)
        task = asyncio.current_task()
        if readers is not None and task is not None and task in readers:
            entry = readers[task]
            entry[2] = position
            if self._is_short_probe(pf.key, entry[0], entry[1]):
                return
        at = self._focused.get(pf.key)
        if (at is None or time.monotonic() - at[0] >= FOCUS_EVERY) and engine_holds(
                getattr(self.pieces, "qbit", None), pf.info_hash):  # (desk NIT: qBittorrent's reads stop here)
            positions = self._active_positions(pf.key)
            self.focus(pf, position=positions[0] if positions else position, playing=True)

    async def _send_focus(self, key: str) -> None:
        from app import transcode
        from app.qbit import QbitError

        while (window := self._focus_next.pop(key, None)) is not None:
            pf, position, playing, need = window
            pieces = self.pieces.last(pf.info_hash)
            try:
                # Tier-1 index (known ranges, or MP4/MKV hints, else None so the engine guesses its 2-piece tail)
                # plus Tier-2 seek_index (MKV Cues, scheduled right after opening completes).
                index, seek = await asyncio.to_thread(_focus_plan, pf, pieces)
                rate = byte_rate(pf, transcode.partial_raw(pf.key))
                if need is None:
                    # While unprobed (and probe hasn't failed), focus MIN_START_BYTES (8 MiB) instead of READY_BYTES
                    # (24 MiB) so the opening gate concentrates swarm bandwidth on probe + first frame.
                    focus_need = (min(pf.size, MIN_START_BYTES)
                                  if (rate is None and pf.key not in self._probe_failed)
                                  else start_bytes(pf))
                else:
                    focus_need = need
                extra: dict[str, Any] = {}
                if seek:
                    extra["seek_index"] = seek
                if playing:
                    positions = self._active_positions(pf.key)
                    if len(positions) > 1:
                        extra["positions"] = positions
                        position = positions[0]
                await self.pieces.qbit.focus(pf.info_hash, file=pf.index, index=index, need=focus_need,
                                             position=position, bitrate=int(rate) if rate else None, playing=playing,
                                             **extra)
            except (QbitError, OSError) as exc:  # the engine places the opening itself meanwhile; Play goes on
                log.info("deadline window not sent", extra={"hash": pf.info_hash, "error": str(exc)[:200]})
            except Exception:  # a bug here must not end the window's loop unseen (item 10)
                log.exception("deadline window failed", extra={"hash": pf.info_hash})

    def reading(self, info_hash: str) -> set[int]:
        """Indexes of a torrent's files that ffmpeg is reading through the gate right now (they are being played)."""
        prefix = info_hash.lower() + ":"
        return {int(key[len(prefix):]) for key, count in self._reading.items() if count > 0 and key.startswith(prefix)}

    def _open(self, pf: PartialFile) -> None:
        """Count a read that opened on ``pf``; its first one tells ``opened``."""
        self._reading[pf.key] = self._reading.get(pf.key, 0) + 1
        if self._reading[pf.key] == 1 and self.opened is not None:
            try:
                self.opened(pf)
            except Exception:  # the read goes on whatever the hook does
                log.exception("partial-file gate open hook failed")

    def warm(self, pf: PartialFile) -> asyncio.Task[None] | None:
        """Probe ``pf`` through the gate in the background (``transcode.probe_partial``), once its opening is on
        disk. The answer informs the adaptive estimate. Play can reuse the probe at once
        instead of running ffprobe (2.4 s measured live). Returns the running probe, or None when there is nothing
        to do (already probed, failed a moment ago, or ffprobe missing)."""
        from app import transcode

        if transcode.partial_raw(pf.key) is not None:
            return None
        if (task := self._probing.get(pf.key)) is not None:
            return task
        if time.monotonic() - self._probe_failed.get(pf.key, -PROBE_RETRY) < PROBE_RETRY or not transcode.available():
            return None
        if self._probe_slots is None:
            self._probe_slots = asyncio.Semaphore(PROBE_SLOTS)
        slots = self._probe_slots

        async def run() -> None:
            async with slots:
                try:
                    await transcode.probe_partial(await self.url(pf, playing=False), pf.key)
                except Exception as exc:  # noqa: BLE001 - Play probes again itself; the warm-up only saves it the time
                    # Day 28 evening: why (ffprobe's error, "timed out"), and the hash's prefix, never the file's name
                    log.info("warm-up probe of a downloading file failed", extra={
                        "hash": pf.info_hash[:8], "error": getattr(exc, "detail", None) or type(exc).__name__,
                        "waited_at": self.waited_at(pf, 2 * transcode.PROBE_TIMEOUT)})
                now = time.monotonic()
                # Only failures within PROBE_RETRY still matter: older ones are dropped (day-1 review: the map grew
                # by one entry per downloading file for the life of the process).
                self._probe_failed = {k: t for k, t in self._probe_failed.items() if now - t < PROBE_RETRY}
                if transcode.partial_raw(pf.key) is None:
                    self._probe_failed[pf.key] = now

        task = asyncio.create_task(run())
        self._probing[pf.key] = task
        task.add_done_callback(lambda _t: self._probing.pop(pf.key, None))
        return task

    async def url(self, pf: PartialFile, *, playing: bool = True) -> str:
        """A token URL for ffmpeg to read ``pf`` from. ``playing=False``: the warm-up probe, whose reads do not count
        as someone playing the file (``reading``: watch would lower another episode's queue jump for it)."""
        async with self._starting:
            if self._server is None:
                self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
                self._port = self._server.sockets[0].getsockname()[1]
        # Day 20 review (docs/STREAMING.md "Day 20: review fixes"): one token per file for reads that aren't the
        # picture (``playing=False``), reused and its time renewed. Each subtitle ask on a downloading film made one,
        # so after TOKENS_MAX of them (about 16 min) the oldest dropped was the playing picture's: a seek or restart
        # of its ffmpeg with that URL got 404.
        from app.qbit import ACCOUNT

        account = ACCOUNT.get()
        token = next((t for t, (_, f, p) in self._files.items()
                      if not p and not playing and f.key == pf.key and self._accounts.get(t) == account), None)
        token = token or secrets.token_urlsafe(24)
        self._files[token] = (time.monotonic(), pf, playing)
        self._accounts[token] = account
        while len(self._files) > TOKENS_MAX:
            evictable = [k for k in self._files if self._token_reads.get(k, 0) == 0]
            if not evictable:
                break
            oldest = min(evictable, key=lambda k: self._files[k][0])
            self._files.pop(oldest)
            self._accounts.pop(oldest, None)
        return f"http://127.0.0.1:{self._port}/{token}{pf.path.suffix.lower()}"

    async def close(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
        # Python 3.12 Server.wait_closed waits for accepted connections too.
        # Cancel readers first, or a missing-piece reader prevents shutdown forever.
        loop = asyncio.get_running_loop()
        tasks = [*self._handlers, *(t for t in self._focusing.values() if t.get_loop() is loop)]
        for probe in list(self._probing.values()):  # a warm-up probe started by a request on another loop (tests'
            if probe.get_loop() is loop:            # second client) is cancelled there, not awaited here
                tasks.append(probe)
            elif not probe.get_loop().is_closed():
                probe.get_loop().call_soon_threadsafe(probe.cancel)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if server is not None:
            with contextlib.suppress(Exception):
                await server.wait_closed()
        self._files.clear()
        self._accounts.clear()
        self._readers.clear()
        self._token_reads.clear()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._handlers.add(task)
        try:
            await self._serve(reader, writer)
        except (ConnectionError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        except Exception as exc:  # never let one reader take the server down
            from app.qbit import QbitUnavailable

            if isinstance(exc, QbitUnavailable):
                # qBittorrent timing out or not answering (its pieceStates call under load, day 8 U8-8) is expected,
                # and the viewer saw nothing: a warning without a traceback. Anything else is a bug: ERROR with it.
                log.warning("partial-file gate request failed: qBittorrent didn't answer", extra={"error": str(exc)})
            else:
                log.exception("partial-file gate request failed")
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            if task is not None:
                self._handlers.discard(task)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        request = (await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)).decode("latin-1").split("\r\n")
        method, target, _ = [*request[0].split(" "), "", "", ""][:3]
        headers = {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in request[1:] if line)}
        token = target.lstrip("/").split(".")[0]
        entry = self._files.get(token)
        if method not in {"GET", "HEAD"} or entry is None:
            writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        from app.qbit import ACCOUNT

        ACCOUNT.set(self._accounts.get(token))  # this connection's own task: the account that asked for the URL
        pf = entry[1]
        start, end = 0, pf.size  # end exclusive
        status = "200 OK"
        spec = headers.get("range", "")
        # Day 31 (the fuzzer): only a well-formed first range counts. "bytes=x-" raised (a traceback per request),
        # and "bytes=5-2" answered a negative Content-Length; anything else is read as no range, as RFC 9110 allows.
        wanted = _GATE_RANGE.match(spec.split(",")[0])
        if wanted and (wanted[1] or wanted[2]):
            first, last = wanted[1], wanted[2]
            if first:
                start = int(first)
                end = min(pf.size, int(last) + 1) if last else pf.size
            else:  # suffix range: the last N bytes
                start = max(0, pf.size - int(last))
            if start >= pf.size or end <= start:
                writer.write(f"HTTP/1.1 416 Range Not Satisfiable\r\nContent-Range: bytes */{pf.size}\r\n"
                             "Content-Length: 0\r\nConnection: close\r\n\r\n".encode())
                return
            status = "206 Partial Content"
        head = [f"HTTP/1.1 {status}", "Accept-Ranges: bytes", "Content-Type: application/octet-stream",
                f"Content-Length: {end - start}", "Connection: close"]
        if status.startswith("206"):
            head.append(f"Content-Range: bytes {start}-{end - 1}/{pf.size}")
        writer.write(("\r\n".join(head) + "\r\n\r\n").encode())
        if method == "HEAD":
            return
        # ffmpeg sends no body. Watch EOF concurrently so missing-piece waits end
        # immediately when a probe times out, a seek replaces it, or the player closes.
        playing = entry[2]
        self._files[token] = (time.monotonic(), pf, playing)
        self._token_reads[token] = self._token_reads.get(token, 0) + 1
        stream = asyncio.create_task(self._stream(pf, start, end, writer, playing=playing))
        disconnected = asyncio.create_task(reader.read())
        heartbeat: asyncio.Task[None] | None = None
        short_probe = False
        if playing:
            short_probe = self._is_short_probe(pf.key, start, end)
            self._readers.setdefault(pf.key, {})[stream] = [start, end, start]
            self._open(pf)
            if not short_probe:
                positions = self._active_positions(pf.key)
                self.focus(pf, position=positions[0] if positions else start, playing=True)

            async def _keepalive() -> None:
                # Keep focus alive while _stream blocks in writer.drain() (ffmpeg SIGSTOPped on lead > 20 segments)
                # so lookahead deadlines never drift out and handover.PLAYING_STALE (120 s) never fires mid-session.
                while True:
                    await asyncio.sleep(HEARTBEAT_EVERY)
                    at = self._focused.get(pf.key)
                    if (at is not None and time.monotonic() - at[0] >= HEARTBEAT_EVERY
                            and engine_holds(getattr(self.pieces, "qbit", None), pf.info_hash)):
                        pos = self._active_positions(pf.key)
                        self.focus(pf, position=pos[0] if pos else at[1], playing=True)

            heartbeat = asyncio.create_task(_keepalive())
        try:
            done, _ = await asyncio.wait({stream, disconnected}, return_when=asyncio.FIRST_COMPLETED)
            for finished in done:
                finished.result()
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
            if token in self._files:
                self._files[token] = (time.monotonic(), pf, playing)
            if self._token_reads.get(token, 0) <= 1:
                self._token_reads.pop(token, None)
            else:
                self._token_reads[token] -= 1
            if not playing:
                pass
            else:
                readers = self._readers.get(pf.key)
                if readers is not None:
                    readers.pop(stream, None)
                    if not readers:
                        self._readers.pop(pf.key, None)
                if self._reading.get(pf.key, 0) <= 1:
                    self._reading.pop(pf.key, None)
                    at = self._focused.pop(pf.key, None)
                    if at is not None:  # the last read closed: the engine stops moving the window on its own
                        self.focus(pf, position=at[1], playing=False)
                        self._focused.pop(pf.key, None)
                        if (self._windows.get(pf.info_hash) or (None,))[0] == pf.index:
                            del self._windows[pf.info_hash]  # window free for another file of the torrent at once
                else:
                    self._reading[pf.key] -= 1
                    remaining = self._active_positions(pf.key)
                    if remaining and not short_probe:
                        self.focus(pf, position=remaining[0], playing=True)
            stream.cancel()
            disconnected.cancel()
            tasks = [stream, disconnected, *([heartbeat] if heartbeat is not None else [])]
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _stream(self, pf: PartialFile, position: int, end: int, writer: asyncio.StreamWriter, *,
                      playing: bool = False) -> None:
        """``playing``: a playback read (not the warm-up probe's), whose offset is the opening engine's read position
        (``focus``, every FOCUS_EVERY while it reads or waits)."""
        import httpx

        from app.qbit import QbitAuthError, QbitError, QbitReadOnly, QbitTorrentGone

        fh = await asyncio.to_thread(pf.path.open, "rb")
        try:
            deadline = time.monotonic() + WAIT_SECONDS
            age = PIECES_TTL
            qbit_errors = 0
            first = position  # a playing read that served bytes waits out an engine restart (see below)
            away_since = None  # when the engine stopped answering this read (reset by any answer)
            while position < end:
                if playing:
                    self._refocus(pf, position)
                # Day 22 (docs/STREAMING.md "Day 22: server", item 3): qBittorrent is known not to answer (``frozen``),
                # and the last map covers this read: served from it, with no ask (each one waited out the 10 s timeout:
                # a new start took find's 10 s plus this one's). At the edge of that map, the reader asks as before.
                last = self.pieces.last(pf.info_hash) if self.pieces.frozen() else None
                ready = 0 if last is None else contiguous(pf, last, position, end)
                if ready <= 0:
                    asked_at = time.monotonic()
                    try:
                        ready = contiguous(pf, await self.pieces.get(pf.info_hash, pf.piece(0), age), position, end)
                        qbit_errors = 0
                        away_since = None
                    except QbitTorrentGone:
                        # The holder may have changed during the ask. The old map is already invalid.
                        # Ask through the router again, with the same two retries as other transient misses.
                        qbit_errors += 1
                        # Day 47: a qBittorrent that just came back answers 404 until it has loaded its torrents
                        # again. Mid-film, right after it stopped answering (``away_since``), that is the restart,
                        # not a removal: it waits within the same ENGINE_AWAY_SECONDS. A 404 from an engine that
                        # was answering (the torrent removed) still ends the read after two retries.
                        restarting = (playing and position > first and away_since is not None
                                      and time.monotonic() - away_since <= ENGINE_AWAY_SECONDS)
                        if not restarting and (qbit_errors > 2 or time.monotonic() > deadline):
                            log.info("partial-file gate: torrent removed (pieceStates 404)")
                            return
                        self._wait_at(pf, position)
                        age = WAIT_POLL
                        await asyncio.sleep(min(2.0, WAIT_POLL * 2 ** min(qbit_errors - 1, 3)) if restarting
                                            else WAIT_POLL)
                        continue
                    except QbitError as exc:
                        # Day-21 review (docs/STREAMING.md "Day 21: review fixes"): qBittorrent didn't answer (a host
                        # freeze). Pieces only arrive, so what the last map shows downloaded is on disk: served from
                        # it. Past it there is nothing known to read: retry only fast transient blips (handover / swap),
                        # never timeouts or auth/read-only errors that would turn a freeze into a 30 s hang.
                        last = self.pieces.last(pf.info_hash)
                        ready = 0 if last is None else contiguous(pf, last, position, end)
                        if ready <= 0:
                            timeout_types = (httpx.TimeoutException, asyncio.TimeoutError, TimeoutError)
                            non_retryable = (
                                isinstance(exc, QbitAuthError | QbitReadOnly)
                                or isinstance(exc.__cause__, timeout_types)
                                or time.monotonic() - asked_at >= 2.0
                            )
                            qbit_errors += 1
                            self._wait_at(pf, position)
                            # Day 47 (docs/STREAMING.md "Day 47: engine restart mid-play"): a playing read that has
                            # already served bytes is mid-film. Closing it ended ffmpeg's input early: it wrote
                            # ENDLIST, the browser's MediaSource ended and the player froze on a still picture. The
                            # engine restarting (a release, a crash) is not the film's end: wait for it as for a
                            # missing piece, for at most ENGINE_AWAY_SECONDS (a release's recreate answers again in
                            # 3-4 s). Start and probe reads, and refused logins, keep the fast failure. A person who
                            # closes or seeks away ends the wait at once (``_serve`` cancels this read).
                            mid_play = (playing and position > first
                                        and not isinstance(exc, QbitAuthError | QbitReadOnly))
                            now = time.monotonic()
                            if away_since is None:
                                away_since = now
                            if mid_play and now - away_since > ENGINE_AWAY_SECONDS:
                                log.warning("partial-file gate: qBittorrent still away mid-play; ending the read",
                                            extra={"at": position, "waited": round(now - away_since)})
                                raise
                            if now > deadline or (not mid_play and (non_retryable or qbit_errors > 2)):
                                raise
                            if mid_play and qbit_errors == 3:
                                log.info("partial-file gate: qBittorrent away mid-play; waiting for it",
                                         extra={"at": position})
                            age = WAIT_POLL
                            await asyncio.sleep(min(2.0, WAIT_POLL * 2 ** min(qbit_errors - 1, 3)) if mid_play
                                                else WAIT_POLL)
                            continue
                if ready <= 0:
                    self._wait_at(pf, position)
                    if time.monotonic() > deadline:
                        log.warning("gave up waiting for a piece", extra={"file": pf.path.name, "at": position})
                        return
                    # Look again soon, with a fresh map: the piece is read within WAIT_POLL of qBittorrent having
                    # it (it was up to 1.5 s: a 0.5 s sleep on a map up to 1 s old).
                    age = WAIT_POLL
                    await asyncio.sleep(WAIT_POLL)
                    continue
                age = PIECES_TTL
                deadline = time.monotonic() + WAIT_SECONDS
                stop = position + ready
                if (waited := self._waits.get(pf.key)) is not None and position <= waited[0] < stop:
                    del self._waits[pf.key]  # that spot is served now
                # A 404 in a concurrent reader revokes this entire range, even during disk I/O
                # or writer backpressure. Recheck the current map at the first unsent byte.
                entry = self.pieces._map_lock(pf.info_hash)
                generation = entry.generation
                # A retry may verify a newly added copy at the same path. Its map cannot
                # authorize reads from the unlinked file still open on this response.
                try:
                    if not await asyncio.to_thread(os.path.samefile, fh.fileno(), pf.path):
                        return
                except FileNotFoundError:
                    return
                while position < stop and entry.generation == generation:
                    chunk = await asyncio.to_thread(_read_at, fh, position, min(CHUNK, stop - position))
                    if entry.generation != generation:
                        break
                    if not chunk:
                        return  # file shorter than qBittorrent says: let the reader see the end
                    writer.write(chunk)
                    await writer.drain()  # backpressure: a paused ffmpeg pauses this reader
                    position += len(chunk)
                    if playing:
                        self._refocus(pf, position)
        finally:
            await asyncio.to_thread(fh.close)


VIDEO_SUFFIXES = DOWNLOAD_SUFFIXES  # day 38: one list (app/formats.py)
SAMPLE_BYTES = 80 * 1024 * 1024  # "sample" clips shipped with releases are not the film


def _wanted_video(file: dict[str, Any]) -> bool:
    """Apply the library exclusions before choosing the largest file or computing the sample cutoff."""
    path = PurePosixPath(str(file.get("name", "")))
    if path.suffix.lower() not in VIDEO_SUFFIXES or int(file.get("priority", 1) or 0) <= 0:
        return False
    # Use the torrent's declared size. Never stat an untrusted torrent path.
    return not (indexer.extra_name(path) or (indexer.PROMO_NAME.match(path.stem.strip())
                                            and int(file.get("size") or 0) <= indexer.PROMO_MAX_BYTES))


def pick_file(files: list[dict[str, Any]], *, film: bool) -> dict[str, Any] | None:
    """The torrent file "Play" means: a film's largest video file, or the first unfinished episode."""
    videos = [f for f in files if _wanted_video(f)]
    if film:
        return max(videos, key=lambda f: int(f.get("size") or 0), default=None)
    largest = max((int(f.get("size") or 0) for f in videos), default=0)
    return next(
        (f for f in videos
         if int(f.get("size") or 0) >= min(SAMPLE_BYTES, largest) and float(f.get("progress", 0) or 0) < 1),
        None,
    )


def _weak_warm(state: Any, digest: str, username: str) -> bool:
    """Round 4: this account's press adopted this copy as a weak warm (app/greedy.py ``weak_at_press``); never with
    the greedy layer off (no layer, no answer)."""
    if getattr(state, "_greedy", None) is None:
        return False
    from app import greedy

    return greedy.weak_at_press(state, digest, username)


async def stream_option(
    state: Any, torrent: dict[str, Any], username: str, *, film: bool = True, focus: bool = False
) -> dict[str, Any] | None:
    """What "Play now" would play for a downloading torrent, if the library knows the file yet.
    A film: its largest video file (releases add extras, featurettes and alternate cuts). Episodes:
    the first unfinished video file in torrent order, the one sequential download fetches now, plus
    ``episodes``: what Play on each episode of a season pack plays (``episode_streams``). ``focus``: ``opening``'s."""
    if float(torrent.get("progress", 0) or 0) >= 1:
        return None
    downloads = Path(state.settings.downloads_dir)
    save_root = state.settings.qbit_save_path
    info_hash = str(torrent["hash"]).lower()
    files = sorted(await state.qbit.files(info_hash), key=lambda f: int(f.get("index", 0)))
    choice = pick_file(files, film=film)
    if choice is None or float(choice.get("progress", 0) or 0) >= 1:
        return None
    if choice is None:
        return None
    path = _container_path(str(torrent.get("save_path") or ""), str(choice.get("name") or ""), save_root, downloads)
    if path is None:
        return None
    rel = path.relative_to(downloads).as_posix()

    def lookup() -> Any:
        with state.db.connect() as conn:
            return conn.execute(
                "SELECT media.*, p.position, p.duration FROM media LEFT JOIN user_playback p "
                "ON p.media_id = media.id AND p.username = ? WHERE media.root_index = 0 AND media.rel_path = ?",
                (username, rel),
            ).fetchone()

    row = await asyncio.to_thread(lookup)
    if row is None:
        # The library has not seen this file yet: add just this one (a full scan walks the whole NAS disk and,
        # repeated every 20 s while downloads play, competed with playback for it).
        if await asyncio.to_thread(state.indexer.index_file, 0, path):
            row = await asyncio.to_thread(lookup)
        if row is None:
            return None
    pf = await find(state, path, [torrent])
    if pf is None:
        return None
    from app.routers.media import _item

    peers, seeds = _torrent_peers(torrent)
    ready = await opening(state, pf, float(torrent.get("dlspeed", 0) or 0), focus=focus, username=username,
                          peers=peers, seeds=seeds, carried=row_carried(torrent), full_cache=True)
    stream: dict[str, Any] = {
        "media": _item(row).model_dump(),
        "position": row["position"] or 0,
        "duration": row["duration"] or 0,
        "ready": ready["ready"],
        "fraction": round(ready["head_fraction"], 4),
        "held": ready.get("held", False),  # day 27: Play starts another copy alongside (app.js, "never strand a press")
        "need_bytes": ready["need_bytes"],  # the opening Play waits for ("the rest in about 85 s")
        # day 28: the wait's percentage, 100 when ready (None: "Downloading the start…")
        "opening": ready.get("opening"),
    }
    if not film:
        per = await episode_streams(state, torrent, files, choice, stream, username)
        if per:
            stream["episodes"] = per
    return stream


def _torrent_peers(torrent: dict[str, Any] | None) -> tuple[int | None, int | None]:
    if not isinstance(torrent, dict) or ("num_seeds" not in torrent and "num_leechs" not in torrent):
        return None, None
    seeds = int(torrent.get("num_seeds") or 0)
    leechs = int(torrent.get("num_leechs") or 0)
    return seeds + leechs, seeds


async def opening(state: Any, pf: PartialFile, speed: float | None = None, *, focus: bool = False,
                  username: str | None = None, peers: int | None = None, seeds: int | None = None,
                  carried: bool | None = None, full_cache: bool = False) -> dict[str, Any]:
    """``readiness`` for an availability answer, starting the gate's warm-up probe as soon as the header is on disk
    without holding a full-cache poll. Only the adaptive estimate can change with a probe, so only it waits.
    ``focus``: Play's own wait for this account's copy (``watch.availability`` with ``play``): the opening engine is
    told this file's index ranges and opening (``Gate.focus``) unless the gate is already playing it, whose reads say
    where the window goes. Another account's poll never moves the window of a download it didn't add or join.
    ``username``: the asking account (round 4: its press over a weak warm reads ``held`` at once, ``_weak_warm``).
    ``carried``: ``speed`` is a capped warm's old rate (``row_carried``): it counts for the moderate opening, never
    the fast one (audit item 1). r3: the callers pass it from the same row their ``speed`` came from, so the two
    never come from different listings; None (other callers) reads the engine's cached row, as ``peers`` do."""
    gate = gate_for(state)
    moving = bool(speed)  # (held: the download moves now, by its raw reading, as before)
    had_prior_speeds = pf.key in _speeds
    held = engine_holds(state.qbit, pf.info_hash)
    rows = getattr(state.qbit, "_rows", None) if held else None
    if carried is None:
        carried = isinstance(rows, dict) and row_carried(rows.get(pf.info_hash))
    speed = steady_speed(pf.key, speed, carried=carried)  # day 27: one low reading doesn't grow the opening to 24 MiB
    fast_speed = current_speed(pf.key) if speed is not None else SAME_SPEED
    if (peers is None or seeds is None) and isinstance(rows, dict):
        row_peers, row_seeds = _torrent_peers(rows.get(pf.info_hash))
        if peers is None:
            peers = row_peers
        if seeds is None:
            seeds = row_seeds
    # Freshly-adopted capped-warm grace applies ONLY on the first opening poll with zero prior speed history; a copy
    # that was already polled (e.g. trickled slowly and then stalled to 0 B/s) NEVER drops from 24 MiB to 8 MiB.
    warm_grace = held and pf.info_hash not in gate.openings and not had_prior_speeds
    pieces = await gate.pieces.get(pf.info_hash, pf.piece(0))

    def _check_ready() -> dict[str, Any]:
        if full_cache:
            return readiness(pf, pieces, full_cache=True)
        if held:
            return readiness(pf, pieces, speed, engine=True, peers=peers, seeds=seeds, warm_grace=warm_grace,
                             fast_speed=fast_speed)
        return readiness(pf, pieces, speed)

    found = await asyncio.to_thread(_check_ready)
    # Started even when the opening is already enough (a large file whose first 1 % is in): Play's probe then joins it.
    task = gate.warm(pf) if found["probe_ready"] else None
    if not full_cache and not found["ready"] and task is not None:
        await asyncio.wait({task}, timeout=PROBE_WAIT)
        found = await asyncio.to_thread(_check_ready)  # the probed need (reads the moov: off the loop)
    if found.get("opening") is None and pf.key in gate._probe_failed:
        # Merge desk review: a probe that failed leaves no bitrate, so the need stays READY_BYTES for real (until a
        # retry, PROBE_RETRY later): the wait shows its share of that, never no number for the whole (slowest) wait.
        found["opening"] = opening_share(pf, pieces, found["head_bytes"], found["need_bytes"],
                                         index_ranges(pf, pieces), settled=True)
    head = found["head_bytes"]
    before = gate.openings.pop(pf.info_hash, None)
    now = time.monotonic()
    # By file (review nit): two episodes of one pack looked at in turn each keep their own head and its time.
    grown: dict[int, tuple[int, float]] = dict((before or {}).get("grew") or {})
    last = grown.get(pf.index)
    grew = now if last is None or last[0] != head else last[1]
    grown[pf.index] = (head, grew)
    # Day 27 (docs/GET-AND-PLAY.md "Day 27: Get & play speed", cause 2): the opening hasn't grown for HELD_SECONDS while
    # the download moves, however fast (production press 37: one piece held it past 300 s at 4 MB/s). Play starts
    # another copy alongside such a copy. A restart doesn't free the piece: it drops every peer for about a minute.
    found["held"] = not found["ready"] and now - grew >= HELD_SECONDS and moving
    if not found["held"] and not found["ready"] and username and _weak_warm(state, pf.info_hash, username):
        # Round 4 (app/greedy.py weak_at_press): this account's press adopted this copy as a warm that had its dwell
        # and brought almost nothing: its opening hasn't grown all that time, so it is held now, and Play starts the
        # next copy at the press instead of 30-45 s in. Another account's answer reads the copy's own state.
        found["held"] = True
    if focus and engine_holds(state.qbit, pf.info_hash) and pf.index not in gate.reading(pf.info_hash):
        from app import transcode

        # For Get & play request the whole cache on the first poll. Only adaptive probes start smaller.
        unprobed = byte_rate(pf, transcode.partial_raw(pf.key)) is None and pf.key not in gate._probe_failed
        if not full_cache and unprobed:
            first_seg = await asyncio.to_thread(first_segment_bytes, pf, pieces)
            focus_need = min(found["need_bytes"], max(MIN_START_BYTES, first_seg))
        else:
            focus_need = found["need_bytes"]
        gate.focus(pf, position=0, playing=False, need=focus_need)
    gate.openings[pf.info_hash] = {"head": head, "index": found["index_ready"], "need": found["need_bytes"],
                                   "gap": None if head >= found["need_bytes"] else pf.piece(head) - pf.piece(0),
                                   "grew": grown, "why": found.get("need_why"), "verified": found.get("verified_bps")}
    while len(gate.openings) > OPENINGS_KEPT:
        gate.openings.pop(next(iter(gate.openings)))
    return found


def forget(state: Any, info_hash: str) -> None:
    """Day 27b (docs/GET-AND-PLAY.md "Day 27: the partner copy, held state and the add's force start"): qBittorrent
    took a new add of this hash (``torrents.add_result``, not a join), so what the gate remembers of an earlier copy of
    it no longer holds. Production press 27: a copy cancelled with its files and added again an hour later read
    ``held`` 3.5 s after the new add, because its opening's "grew" time (``opening``) was the old copy's and its head
    was 0 both times; Play then started a needless second copy. The stuck-piece clock, the piece map and the probe
    failures go too. Revoke any outstanding map response or read from the previous add."""
    digest = info_hash.lower()
    prefix = digest + ":"
    with _state_lock:
        for k in [k for k in list(_fast_keys) if k.startswith(prefix)]:
            _fast_keys.pop(k, None)
        for k in [k for k in [*_heads, *_granted] if k.startswith(prefix)]:
            _heads.pop(k, None)
            _granted.pop(k, None)
    for k in [k for k in _speeds if k.startswith(prefix)]:
        _speeds.pop(k, None)
    gate: Gate | None = getattr(state, "_partial_gate", None)
    if gate is None:
        return
    gate.openings.pop(digest, None)
    gate._probe_failed = {k: t for k, t in gate._probe_failed.items() if not k.startswith(prefix)}
    gate.pieces.invalidate(digest)
    for kept in (gate.pieces._first_gap, gate.pieces._nudged, gate.pieces._failed):
        kept.pop(digest, None)


def last_opening(state: Any, info_hash: str) -> dict[str, Any] | None:
    """What the latest ``opening`` found of this download's file: ``head`` (bytes from its start without a gap),
    ``index`` (its index ranges on disk), ``need`` (the opening Play waits for) and ``gap`` (the first missing piece
    of that opening, counted from the file's first piece; None once the head is in). None: no look yet."""
    gate: Gate | None = getattr(state, "_partial_gate", None)  # never made here: a look made one if there was one
    return None if gate is None else gate.openings.get(info_hash.lower())


def _episode_videos(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A pack's episode files: wanted videos, not samples (as ``watch.episode_file`` reads a pack)."""
    videos = [f for f in files if _wanted_video(f)]
    largest = max((int(f.get("size") or 0) for f in videos), default=0)
    return [f for f in videos if int(f.get("size") or 0) >= min(SAMPLE_BYTES, largest)
            and "sample" not in PurePosixPath(str(f.get("name", ""))).stem.lower().replace(".", " ").split()]


async def episode_streams(state: Any, torrent: dict[str, Any], files: list[dict[str, Any]],
                          current: dict[str, Any], stream: dict[str, Any], username: str) -> list[dict[str, Any]]:
    """Per episode of a season pack someone downloads whole, what Play on that episode plays: ``[{season,
    episode, ready, media?, position?, duration?, fraction?}]`` (docs/DOWNLOADS.md "Season packs"). Before this
    a pack's one stream was its first unfinished file, so Play on episode 5 started episode 1 (and a finished
    episode, not yet in the library while the pack downloads, played the file being fetched).

    The file being fetched now has ``stream``; a finished one plays from disk; any other is not ready yet
    (``ready: false``, no media). Only files whose names give season and episode (``watch.file_episodes``), and
    only for a pack of several: an empty list means "no per-episode answer", and the row matches as before."""
    from app.watch import file_episodes, file_stream

    named: list[tuple[dict[str, Any], int, set[int]]] = []
    for f in _episode_videos(files):
        season, numbers = file_episodes(str(f.get("name", "")))
        if season is not None and numbers:
            named.append((f, season, numbers))
    if len(named) < 2:
        return []
    shown = {k: v for k, v in stream.items() if k != "episodes"}
    finished = [f for f, _, _ in named if f is not current and float(f.get("progress", 0) or 0) >= 1]
    # Finished episodes resolve to library rows by path (indexed on first sight, as for the file being fetched).
    found = await asyncio.gather(*(file_stream(state, torrent, f, username) for f in finished))
    done = {id(f): s for f, s in zip(finished, found, strict=True) if s}
    out: list[dict[str, Any]] = []
    for f, season, numbers in named:
        entry = shown if f is current else done.get(id(f), {"ready": False})
        out.extend({"season": season, "episode": e, **entry} for e in sorted(numbers))
    return out


def gate_for(state: Any) -> Gate:
    """The app's gate (created on first use; shares one piece-map cache)."""
    gate: Gate | None = getattr(state, "_partial_gate", None)
    if gate is None:
        settings = getattr(state, "settings", None)  # (a test's bare state may have none)
        gate = Gate(Pieces(state.qbit, automation=getattr(settings, "qbit_automation", True)))
        state._partial_gate = gate
    return gate


def _read_at(fh: Any, position: int, length: int) -> bytes:
    """``length`` bytes at ``position`` as they are on disk now (fewer at the end of the file).

    Day 12 (D11-15, docs/STREAMING.md "Day 12: server"): straight from the file, never through ``fh``'s buffer. A
    buffered read that stopped short of a block boundary (the gate stops at the first missing piece) had read up to a
    block past it, and once that piece landed, a seek back there was served from the buffer: the zeros of a piece not
    yet downloaded. ffmpeg copied them into the conversion (Android: "Invalid NAL length", green blocks)."""
    return os.pread(fh.fileno(), length, position)
