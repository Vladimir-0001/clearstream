"""Media harnesses (day 31; docs/FUZZING.md "Harnesses"): a torrent's file is a stranger's file.

``media-container``: the partial-file gate reads a half-downloaded file's header in pure Python to know what ffmpeg
will need (``app/partial.py``: the MP4 box walk, the Matroska SeekHead, the AVI ``idx1``). The input is laid out as a
large virtual file, the input repeated up to a size the first bytes choose (up to 64 GiB), so a walk that is
cheap on a 64 KB input but costs a read per 8 bytes of a real film shows up as a count. Invariants: every range lies
inside the file, one call reads at most ``READS_MAX`` times and ``BYTES_MAX`` bytes whatever the file's size, and
nothing raises.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from tests.fuzz.engine import Violation, feature, harness

READS_MAX = 20_000  # preads per call: a real header walk takes a few dozen
BYTES_MAX = 80 * 1024 * 1024  # bytes per call: MOOV_READ_MAX (64 MiB) plus headers
SUFFIXES = [".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v"]
SIZES = [0, 1, 7, 8, 16, 4096, 10 << 20, 1 << 30, 64 << 30]

_DIR: Path | None = None


def _setup() -> None:
    global _DIR
    _DIR = Path(tempfile.mkdtemp(prefix="cs-fuzz-media-"))
    for s in SUFFIXES:
        (_DIR / f"f{s}").write_bytes(b"")


def _teardown() -> None:
    import shutil

    if _DIR is not None:
        shutil.rmtree(_DIR, ignore_errors=True)


class _Virtual:
    """``partial._read_at`` over the input repeated to ``size`` bytes, counting what is read."""

    def __init__(self, body: bytes, size: int, head: bytes = b"") -> None:
        self.body, self.size, self.reads, self.bytes = body or b"\x00", size, 0, 0
        self.head = head

    def read_at(self, fh: object, position: int, length: int) -> bytes:
        self.reads += 1
        if self.reads > READS_MAX:
            raise Violation("unbounded-walk", f"partial.{sys._getframe(1).f_code.co_name}: over {READS_MAX} reads in "
                                              f"one call (file {self.size} B)")
        if length < 0 or position < 0:
            raise Violation("bad-read", f"partial: read({position}, {length})")
        end = min(self.size, position + length)
        n = max(0, end - position)
        self.bytes += n
        if self.bytes > BYTES_MAX:
            raise Violation("unbounded-read", f"partial.{sys._getframe(1).f_code.co_name}: over {BYTES_MAX >> 20} "
                                              f"MiB read in one call (file {self.size} B)")
        if n == 0:
            return b""
        if position < len(self.head):
            first = self.head[position: position + n]
            return first + (self.read_at(fh, len(self.head), n - len(first)) if n > len(first) else b"")
        position -= len(self.head)
        b, start = self.body, position % len(self.body)
        reps = (start + n) // len(b) + 1
        return (b * reps)[start: start + n] if reps < 4096 else (b * 4096)[start: start + min(n, 4096 * len(b) - start)]


@harness("media-container", targets=["app/partial.py"], max_len=65536, ci_runs=600, setup=_setup,
         teardown=_teardown, deadline=20.0,
         tokens=(b"ftyp", b"moov", b"mdat", b"free", b"moof", b"trak", b"mdia", b"minf", b"stbl", b"stss", b"stsz",
                 b"stco", b"co64", b"stts", b"stsc", b"mdhd", b"hdlr", b"vide", b"soun", b"\x00\x00\x00\x01",
                 b"\x00\x00\x00\x00", b"\x00\x00\x00\x08", b"\xff\xff\xff\xff", b"\x1a\x45\xdf\xa3", b"\x18\x53\x80\x67",
                 b"\x11\x4d\x9b\x74", b"\x1c\x53\xbb\x6b", b"\x1f\x43\xb6\x75", b"\x4d\xbb", b"\x53\xab", b"\x53\xac",
                 b"\x01\xff\xff\xff\xff\xff\xff\xff", b"RIFF", b"AVI ", b"LIST", b"idx1", b"movi", b"hdrl"))
def media_container(data: bytes) -> None:
    from app import partial

    assert _DIR is not None
    # byte 0: the suffix; byte 1: high bit set, a virtual size from SIZES (low bits), else the input's own length;
    # bit 6 set, byte 2 is a header's length: the file is that header once, then the rest repeated
    suffix = SUFFIXES[data[0] % len(SUFFIXES)] if data else ".mp4"
    body, head = data[2:], b""
    if len(data) > 2 and data[1] & 0x40:
        head, body = data[3: 3 + data[2]], data[3 + data[2]:]
    size = SIZES[(data[1] & 0x7F) % len(SIZES)] if len(data) > 1 and data[1] & 0x80 else max(len(body), 1)
    piece = 1 << 14 if size < (1 << 30) else 1 << 24
    count = max(1, -(-size // piece))
    pieces = [partial.HAVE] * count
    if data and data[-1] & 1:  # a gap in the middle: what a download in progress looks like
        pieces[count // 2] = 0
    pf = partial.PartialFile("f" * 40, 0, _DIR / f"f{suffix}", size, 0, piece)
    v = _Virtual(body, size, head)
    real = partial._read_at
    partial._read_at = v.read_at
    partial._ranges.clear()
    partial._segments.clear()
    def measured(name: str, call, *args):
        v.reads = v.bytes = 0
        try:
            return call(*args)
        finally:
            feature(f"{name}:reads", v.reads)
            feature(f"{name}:bytes", v.bytes >> 12)

    try:
        for call in (partial.index_ranges, partial.focus_ranges, partial.moov_hint):
            got = measured(call.__name__, call, pf, pieces)
            if call is partial.moov_hint:  # one (start, end) or None, not a list (day 32: the harness's own TypeError)
                got = [got] if got else []
            for a, b in got or []:
                if not (0 <= a <= b <= size):
                    raise Violation("range", f"partial.{call.__name__}: ({a}, {b}) outside 0..{size}")
        if suffix in partial.MP4_SUFFIXES:
            measured("moov_range", partial.moov_range, pf, pieces)
            need = measured("first_segment_bytes", partial.first_segment_bytes, pf, pieces)
            if not (0 <= need <= size):
                raise Violation("range", f"partial.first_segment_bytes: {need} outside 0..{size}")
        partial._ranges.clear()
        partial._segments.clear()
        r = measured("readiness", partial.readiness, pf, pieces)
        share = r.get("opening")
        if share is not None and not (0 <= share <= 100):
            raise Violation("range", f"partial.readiness: opening {share}")
    finally:
        partial._read_at = real
        partial._ranges.clear()
        partial._segments.clear()


def _no_ffmpeg() -> str | None:
    import shutil

    if os.environ.get("CLEARSTREAM_FUZZ_MEDIA") != "1":
        return "deep mode only (CLEARSTREAM_FUZZ_MEDIA=1)"
    for tool in ("ffmpeg", "ffprobe"):
        path = shutil.which(tool)
        if not path or not os.access(path, os.X_OK) or os.path.getsize(path) == 0:
            return f"no {tool}"
    return None
