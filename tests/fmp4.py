"""A shared fMP4 (ISO BMFF) box reader for tests (not a test file; docs/SANDBOX.md "Day 5: the fMP4 reader").

The conversion team wished for it: day-3 and day-4 tests each hand-rolled a box walker and a ``moof``/``traf``/``trun``
reader to check what the server's HLS segments hold (test_d4_conversion's ``_segments``, test_vod's
``_track_spans``, the conversion team's scratch ``frag.py``). This is that reader once, independent of ``app.vod``'s
own walker, so a test never reads the server's output with the code under test.

    import fmp4
    tracks = fmp4.init_tracks(init_bytes)        # {1: Track(kind='vide', codec='hvc1', timescale=…, config={…}), …}
    for frag in fmp4.fragments(segment_bytes, tracks): frag.kind, frag.start, frag.duration, frag.samples
    fmp4.summary(segment_bytes, tracks)          # {"vide": Span(start, duration, samples, longest), "soun": …}
    fmp4.read_dir(path)                          # per seg*.m4s of an HLS folder (its init.mp4), summaries in order
    fmp4.track_spans(init, media)                # {track id: (timescale, first decode time, end decode time)}

Times are seconds on each track's own timeline from ``tfdt`` (decode time), edit lists not applied, which is how
hls.js places fragments. ``Track.media_time`` keeps the edit list's start for tests that want it. Malformed input
raises ``ValueError`` naming the box, never reads past a box's end.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CONTAINERS = {"moov", "trak", "mdia", "minf", "stbl", "mvex", "moof", "traf", "edts", "dinf", "udta"}
SAMPLE_ENTRIES = {"avc1", "avc3", "hvc1", "hev1", "mp4a", "ac-3", "ec-3", "Opus", "fLaC", "tx3g", "wvtt", "stpp"}


@dataclass(frozen=True)
class Box:
    kind: str  # "moof", "trak", ... (latin-1)
    start: int  # the box's first byte (its size field)
    body: int  # the first byte after its header
    end: int  # one past its last byte

    def payload(self, data: bytes) -> bytes:
        return data[self.body:self.end]


@dataclass
class Track:
    id: int
    kind: str  # the handler: "vide", "soun", "subt", "text"
    timescale: int
    codec: str = ""  # the sample entry: "avc1", "hvc1", "hev1", "mp4a", ...
    config: dict[str, Any] | None = None  # avcC / hvcC, parsed (avc_config, hvc_config)
    default_duration: int = 0  # trex default_sample_duration
    media_time: int = 0  # the edit list's first non-empty media_time (ticks), 0 without one
    width: int = 0
    height: int = 0


@dataclass
class Fragment:
    track: int
    kind: str
    base: int  # tfdt baseMediaDecodeTime, ticks
    timescale: int
    durations: list[int] = field(default_factory=list)  # per sample, ticks
    sizes: list[int | None] = field(default_factory=list)  # per sample, bytes (None: the default, not given)
    offsets: list[int] = field(default_factory=list)  # composition time offsets, ticks (0 when not given)

    @property
    def samples(self) -> int:
        return len(self.durations)

    @property
    def start(self) -> float:
        return self.base / self.timescale

    @property
    def duration(self) -> float:
        return sum(self.durations) / self.timescale

    @property
    def end(self) -> int:  # decode time after the last sample, ticks
        return self.base + sum(self.durations)

    @property
    def longest(self) -> float:
        return max(self.durations, default=0) / self.timescale


@dataclass(frozen=True)
class Span:
    """One track's part of a segment: its tfdt start, summed duration and longest sample (seconds), sample count."""
    start: float
    duration: float
    samples: int
    longest: float


def _u(data: bytes, at: int, n: int, end: int, what: str) -> int:
    if at < 0 or at + n > end:
        raise ValueError(f"{what}: field at {at} runs past its box (ends at {end})")
    return int.from_bytes(data[at:at + n], "big")


def boxes(data: bytes, start: int = 0, end: int | None = None) -> Iterator[Box]:
    """The boxes in ``data[start:end]``, in order (64-bit and to-the-end sizes too)."""
    end = len(data) if end is None else end
    while start < end:
        if end - start < 8:
            raise ValueError(f"truncated box header at {start}")
        size, kind = int.from_bytes(data[start:start + 4], "big"), data[start + 4:start + 8].decode("latin-1")
        head = 8
        if size == 1:
            size, head = _u(data, start + 8, 8, end, kind), 16
        elif size == 0:
            size = end - start
        if size < head or start + size > end:
            raise ValueError(f"box {kind!r} at {start} claims {size} bytes, {end - start} left")
        yield Box(kind, start, start + head, start + size)
        start += size


def children(data: bytes, parent: Box | None = None, kind: str | None = None) -> list[Box]:
    found = list(boxes(data, parent.body, parent.end) if parent else boxes(data))
    return [b for b in found if kind is None or b.kind == kind]


def find(data: bytes, *path: str, parent: Box | None = None) -> Box | None:
    """The first box at this path (``find(init, "moov", "trak", "mdia", "mdhd")``), or None."""
    return next(iter(find_all(data, *path, parent=parent)), None)


def find_all(data: bytes, *path: str, parent: Box | None = None) -> list[Box]:
    level = children(data, parent, path[0])
    for kind in path[1:]:
        level = [c for b in level for c in children(data, b, kind)]
    return level


def _full(data: bytes, b: Box) -> tuple[int, int]:  # (version, flags) of a full box
    return data[b.body] if b.body < b.end else 0, _u(data, b.body + 1, 3, b.end, b.kind)


# ----- codec configuration records

def avc_config(record: bytes) -> dict[str, Any]:
    """An avcC record: profile, compatibility, level, NAL length size, SPS and PPS units."""
    end = len(record)
    out = {"profile": _u(record, 1, 1, end, "avcC"), "compat": _u(record, 2, 1, end, "avcC"),
           "level": _u(record, 3, 1, end, "avcC"), "nal_length_size": (_u(record, 4, 1, end, "avcC") & 3) + 1}
    p, units = 5, {}
    for name, mask in (("sps", 0x1F), ("pps", 0xFF)):
        count, p = _u(record, p, 1, end, "avcC") & mask, p + 1
        units[name] = []
        for _ in range(count):
            n = _u(record, p, 2, end, "avcC")
            if p + 2 + n > end:
                raise ValueError("avcC: a parameter set runs past the record")
            units[name].append(record[p + 2:p + 2 + n])
            p += 2 + n
    return out | units


def hvc_config(record: bytes) -> dict[str, Any]:
    """An hvcC record: profile space/tier/idc, level, NAL length size, and each NAL array with its
    ``array_completeness`` flag (``complete``), ``type`` (32 VPS, 33 SPS, 34 PPS, 39/40 SEI) and units."""
    end = len(record)
    first = _u(record, 1, 1, end, "hvcC")
    out: dict[str, Any] = {"profile_space": first >> 6, "tier": (first >> 5) & 1, "profile": first & 0x1F,
                           "level": _u(record, 12, 1, end, "hvcC"),
                           "nal_length_size": (_u(record, 21, 1, end, "hvcC") & 3) + 1, "arrays": []}
    count, p = _u(record, 22, 1, end, "hvcC"), 23
    for _ in range(count):
        head = _u(record, p, 1, end, "hvcC")
        n, p = _u(record, p + 1, 2, end, "hvcC"), p + 3
        units = []
        for _ in range(n):
            size = _u(record, p, 2, end, "hvcC")
            if p + 2 + size > end:
                raise ValueError("hvcC: a NAL unit runs past the record")
            units.append(record[p + 2:p + 2 + size])
            p += 2 + size
        out["arrays"].append({"complete": head >> 7, "type": head & 0x3F, "header": head, "units": units})
    return out


# ----- the init segment

def init_tracks(init: bytes) -> dict[int, Track]:
    """Every track of an init segment (or a whole MP4's moov): id, handler, timescale, codec and its config,
    the trex default duration, the edit list's media time and the visual size."""
    moov = find(init, "moov")
    if moov is None:
        raise ValueError("no moov box")
    defaults = {}
    for trex in find_all(init, "mvex", "trex", parent=moov):
        defaults[_u(init, trex.body + 4, 4, trex.end, "trex")] = _u(init, trex.body + 12, 4, trex.end, "trex")
    tracks = {}
    for trak in children(init, moov, "trak"):
        tkhd, mdhd, hdlr = (find(init, *p, parent=trak) for p in (("tkhd",), ("mdia", "mdhd"), ("mdia", "hdlr")))
        if not (tkhd and mdhd and hdlr):
            raise ValueError("a trak without tkhd, mdhd or hdlr")
        v1 = _full(init, tkhd)[0] == 1
        tid = _u(init, tkhd.body + (20 if v1 else 12), 4, tkhd.end, "tkhd")
        scale = _u(init, mdhd.body + (20 if _full(init, mdhd)[0] == 1 else 12), 4, mdhd.end, "mdhd")
        track = Track(tid, init[hdlr.body + 8:hdlr.body + 12].decode("latin-1"), scale, default_duration=defaults.get(tid, 0))
        for elst in find_all(init, "edts", "elst", parent=trak):
            version = _full(init, elst)[0]
            width, step = (64, 20) if version == 1 else (32, 12)
            for i in range(_u(init, elst.body + 4, 4, elst.end, "elst")):  # the first edit that isn't empty (-1)
                raw = _u(init, elst.body + 8 + i * step + width // 8, width // 8, elst.end, "elst")
                value = raw - (1 << width) if raw >> (width - 1) else raw
                if value != -1:
                    track.media_time = value
                    break
        stsd = find(init, "mdia", "minf", "stbl", "stsd", parent=trak)
        if stsd is not None and _u(init, stsd.body + 4, 4, stsd.end, "stsd"):
            entry = next(boxes(init, stsd.body + 8, stsd.end))
            track.codec = entry.kind
            if track.kind == "vide":
                track.width = _u(init, entry.body + 24, 2, entry.end, entry.kind)
                track.height = _u(init, entry.body + 26, 2, entry.end, entry.kind)
                for inner in boxes(init, entry.body + 78, entry.end):
                    if inner.kind == "avcC":
                        track.config = avc_config(inner.payload(init))
                    elif inner.kind == "hvcC":
                        track.config = hvc_config(inner.payload(init))
        tracks[tid] = track
    return tracks


# ----- media segments

def fragments(media: bytes, tracks: dict[int, Track]) -> list[Fragment]:
    """Every ``traf`` of every ``moof``, in order: its track, tfdt and each sample's duration, size and offset."""
    out = []
    for moof in children(media, None, "moof"):
        for traf in children(media, moof, "traf"):
            tfhd, tfdt = find(media, "tfhd", parent=traf), find(media, "tfdt", parent=traf)
            if tfhd is None or tfdt is None:
                raise ValueError("a traf without tfhd or tfdt")
            flags = _full(media, tfhd)[1]
            tid = _u(media, tfhd.body + 4, 4, tfhd.end, "tfhd")
            if tid not in tracks:
                raise ValueError(f"traf for track {tid}, which the init segment doesn't have")
            at = tfhd.body + 8 + (8 if flags & 1 else 0) + (4 if flags & 2 else 0)
            duration = _u(media, at, 4, tfhd.end, "tfhd") if flags & 8 else tracks[tid].default_duration
            at += 4 if flags & 8 else 0
            size = _u(media, at, 4, tfhd.end, "tfhd") if flags & 0x10 else None
            version = _full(media, tfdt)[0]
            base = _u(media, tfdt.body + 4, 8 if version == 1 else 4, tfdt.end, "tfdt")
            frag = Fragment(tid, tracks[tid].kind, base, tracks[tid].timescale)
            for trun in children(media, traf, "trun"):
                tversion, tflags = _full(media, trun)
                count = _u(media, trun.body + 4, 4, trun.end, "trun")
                q = trun.body + 8 + (4 if tflags & 1 else 0) + (4 if tflags & 4 else 0)
                for _ in range(count):
                    d = _u(media, q, 4, trun.end, "trun") if tflags & 0x100 else duration
                    q += 4 if tflags & 0x100 else 0
                    n = _u(media, q, 4, trun.end, "trun") if tflags & 0x200 else size
                    q += 4 if tflags & 0x200 else 0
                    q += 4 if tflags & 0x400 else 0
                    cto = 0
                    if tflags & 0x800:
                        cto = _u(media, q, 4, trun.end, "trun")
                        if tversion == 1 and cto >> 31:
                            cto -= 1 << 32
                        q += 4
                    frag.durations.append(d)
                    frag.sizes.append(n)
                    frag.offsets.append(cto)
            out.append(frag)
    return out


def summary(media: bytes, tracks: dict[int, Track]) -> dict[str, Span]:
    """Per track kind ("vide", "soun"): where the segment starts, how long it is, how many samples, the longest
    sample (all seconds). Several trafs of one track (several moofs) are added up from the first one's tfdt."""
    spans: dict[str, list[Fragment]] = {}
    for frag in fragments(media, tracks):
        spans.setdefault(frag.kind, []).append(frag)
    return {kind: Span(frags[0].start, sum(f.duration for f in frags), sum(f.samples for f in frags),
                       max(f.longest for f in frags)) for kind, frags in spans.items()}


def read_dir(directory: Path, init: str = "init.mp4", pattern: str = "seg*.m4s") -> list[dict[str, Span]]:
    """``summary`` for each segment of an HLS output folder, in name order, against its init segment."""
    tracks = init_tracks((directory / init).read_bytes())
    return [summary(seg.read_bytes(), tracks) for seg in sorted(directory.glob(pattern))]


def track_spans(init: bytes, media: bytes) -> dict[int, tuple[int, int, int]]:
    """Per track id: (timescale, first decode time, decode time after the last sample), in ticks."""
    tracks = init_tracks(init)
    spans: dict[int, tuple[int, int, int]] = {}
    for frag in fragments(media, tracks):
        scale, first, end = spans.get(frag.track, (frag.timescale, frag.base, frag.end))
        spans[frag.track] = (scale, min(first, frag.base), max(end, frag.end))
    return spans


def samples_per_track(media: bytes, tracks: dict[int, Track]) -> dict[int, int]:
    counts: dict[int, int] = {}
    for frag in fragments(media, tracks):
        counts[frag.track] = counts.get(frag.track, 0) + frag.samples
    return counts
