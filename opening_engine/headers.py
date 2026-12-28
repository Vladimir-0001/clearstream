"""Owner bug #168 (December 25): where a file's index really is, read by the engine from the file's own first bytes.

Before, a Play copy with no index from the app (``Focus.index is None``: the app's walk had nothing yet, or no focus
came) asked for a 2-piece tail guess. A 3.2 GB MP4 whose 6.3 MB ``moov`` sits at the very end (not "fast start")
starts its ``moov`` before that guess: the piece holding the ``moov``'s start had no deadline, sequential download
left it for last, and the TV waited about 60 s before the owner gave up.

An MP4's ``mdat`` header (16 bytes in, here) says where the ``mdat`` ends, so the index's real start is known as soon
as the file's first piece is in. An MKV's SeekHead (in its first few KB) names its Tags, Chapters, Attachments, a
second SeekHead and Cues. This module walks those headers. It is pure: ``read(offset, n)`` hands it hash-proved bytes
of the file, or None while they aren't on disk yet. ``engine._located`` gives the result to the window as its index.

Results:
  - ``WAIT``: the bytes the walk needs aren't proved yet; ask again on a later tick.
  - ``None``: nothing to change (not MP4/MKV, a fast-start MP4, garbage, an index too large); the guess stays.
  - ``Located``: tier-1 ``index`` ranges (the opening waits for them) and tier-2 ``seek`` ranges (Cues); ``final``
    False while an MKV target's header is still to be read (a 16-byte hint stands for it till then), or while an MP4's
    boxes after the mdat aren't proved yet (a later None means the mdat's size lied: back to the guess).

``app/partial.py`` (``_mp4_walk``, ``_mkv_walk``) walks the same headers for the app; the engine is its own image and
imports nothing from ``app``, so the few rules it needs are restated here.
"""

from __future__ import annotations

import struct
from collections.abc import Callable
from dataclasses import dataclass, field

INDEX_READ_MAX = 64 * 1024 * 1024  # partial.MOOV_READ_MAX: a bigger tail is not an index we fetch first
SEEKHEAD_READ_MAX = 1024 * 1024  # a SeekHead's whole element is read; bigger is not a SeekHead
HEADER_SCAN = 64 * 1024  # an MKV's top-level elements before its first Cluster are looked for this far in
MAX_BOXES = 64
MKV_HINT = 16  # an MKV target's header, before its size is known

Reader = Callable[[int, int], bytes | None]


class _Wait:
    def __repr__(self) -> str:
        return "WAIT"


WAIT = _Wait()


@dataclass(frozen=True)
class Located:
    kind: str  # "mp4" | "mkv"
    index: list[tuple[int, int]]
    seek: list[tuple[int, int]] = field(default_factory=list)
    final: bool = True

    @property
    def index_bytes(self) -> int:
        return sum(b - a for a, b in self.index)


def locate(read: Reader, size: int) -> Located | _Wait | None:
    """The file's index, from its headers (see the module's text)."""
    first = read(0, min(size, 8))
    if first is None:
        return WAIT
    if len(first) >= 8 and first[4:8] == b"ftyp":
        return _mp4(read, size)
    if first[:4] == b"\x1a\x45\xdf\xa3":
        return _mkv(read, size)
    return None


# --- MP4: the top-level boxes up to the mdat -----------------------------------------------------------------------
def _mp4(read: Reader, size: int) -> Located | _Wait | None:
    pos = 0
    for n in range(MAX_BOXES):
        if pos + 8 > size:
            return None
        head = read(pos, min(16, size - pos))
        if head is None:
            return WAIT
        box, kind = struct.unpack(">I4s", head[:8])
        if not all(48 <= c <= 122 or c == 32 for c in kind) or (n == 0 and kind != b"ftyp"):
            return None  # not a box: garbage, or zeros where the bytes should be
        if box == 1:
            if len(head) < 16:
                return None
            box = struct.unpack(">Q", head[8:16])[0]
        elif box == 0:
            box = size - pos  # to the end of the file
        if box < 8:
            return None
        if kind == b"moov":
            return None  # fast start: the index is in the opening already, nothing changes
        if kind == b"mdat":
            end = pos + box
            if end >= size or size - end > INDEX_READ_MAX:
                return None  # nothing after the mdat (a broken file), or no index we fetch first
            return _tail(read, size, end)
        pos += box
    return None


def _tail(read: Reader, size: int, end: int) -> Located | None:
    """The boxes after the mdat must run box by box to the file's end, or the mdat's size lied (a box size counted
    wrong, a remux gone bad) and the tail guess stays. Their bytes are in the range asked for, so till they're proved
    the range stands with ``final`` False; a lie found later gives None and the engine goes back to the guess."""
    pos = end
    for _ in range(MAX_BOXES):
        if pos == size:
            return Located("mp4", [(end, size)])
        if pos + 8 > size:
            return None
        head = read(pos, min(16, size - pos))
        if head is None:
            return Located("mp4", [(end, size)], final=False)
        box, kind = struct.unpack(">I4s", head[:8])
        if not all(48 <= c <= 122 or c == 32 for c in kind):
            return None
        if box == 1:
            if len(head) < 16:
                return None
            box = struct.unpack(">Q", head[8:16])[0]
        elif box == 0:
            box = size - pos
        if box < 8 or pos + box > size:
            return None
        pos += box
    return None


# --- MKV: EBML, Segment, SeekHead(s) ---------------------------------------------------------------------------------
_SEGMENT = 0x18538067
_SEEKHEAD = 0x114D9B74
_SEEK, _SEEKID, _SEEKPOS = 0x4DBB, 0x53AB, 0x53AC
_CLUSTER = 0x1F43B675
_CUES = 0x1C53BB6B
_TIER1 = {0x1254C367, 0x1043A770, 0x1941A469, _SEEKHEAD}  # Tags, Chapters, Attachments, a second SeekHead


def _vint(buf: bytes, at: int, *, marker: bool = False) -> tuple[int, int] | None:
    """An EBML variable-size integer at ``at``: (value, length); an ID keeps its marker bit. Unknown size: -1."""
    if at >= len(buf) or buf[at] == 0:
        return None
    n = 8 - buf[at].bit_length() + 1
    if at + n > len(buf):
        return None
    value = int.from_bytes(buf[at:at + n], "big")
    if marker:
        return value, n
    value &= (1 << (7 * n)) - 1
    return (-1 if value == (1 << (7 * n)) - 1 else value), n


def _element(buf: bytes, at: int) -> tuple[int, int, int] | None:
    """(id, data start, data size) of the element at ``at``; size -1 when unknown."""
    head = _vint(buf, at, marker=True)
    length = _vint(buf, at + head[1]) if head else None
    if head is None or length is None:
        return None
    return head[0], at + head[1] + length[1], length[0]


def _seeks(body: bytes) -> list[tuple[int, int]]:
    out = []
    at = 0
    while (el := _element(body, at)) is not None and el[2] >= 0:
        kind, start, n = el
        if kind == _SEEK:
            ident = pos = None
            sub = start
            while sub < start + n and (child := _element(body, sub)) is not None and child[2] >= 0:
                raw = body[child[1]:child[1] + child[2]]
                if child[0] == _SEEKID:
                    ident = int.from_bytes(raw, "big")
                elif child[0] == _SEEKPOS:
                    pos = int.from_bytes(raw, "big")
                sub = child[1] + child[2]
            if ident is not None and pos is not None:
                out.append((ident, pos))
        at = start + n
    return out


def _mkv(read: Reader, size: int) -> Located | _Wait | None:
    buf = read(0, min(size, 64))
    if buf is None:
        return WAIT
    ebml = _element(buf, 0)
    if ebml is None or ebml[2] < 0:
        return None
    seg = _element(buf, ebml[1] + ebml[2])
    if seg is None or seg[0] != _SEGMENT:
        return None
    origin = seg[1]  # SeekHead positions count from the Segment's data
    entries: list[tuple[int, int]] = []
    at = origin
    while at < min(size, origin + HEADER_SCAN):  # the top-level elements before the first Cluster
        head = read(at, min(12, size - at))
        if head is None:
            return WAIT
        el = _element(head, 0)
        if el is None or el[0] == _CLUSTER or el[2] < 0:
            break
        end = at + el[1] + el[2]
        if el[0] == _SEEKHEAD:
            if el[2] > SEEKHEAD_READ_MAX:
                return None
            n = min(el[2], size - at - el[1])
            if n <= 0:  # a SeekHead header in the file's last bytes: nothing of it to read
                break
            body = read(at + el[1], n)
            if body is None:
                return WAIT
            entries += _seeks(body)
        at = end
    if not entries:
        return None
    index: list[tuple[int, int]] = []
    seek: list[tuple[int, int]] = []
    final = True
    seen: set[int] = set()
    while entries:
        kind, pos = entries.pop(0)
        where = origin + pos
        if (kind not in _TIER1 and kind != _CUES) or where in seen or where >= size:
            continue
        if len(seen) >= MAX_BOXES:  # the app's own cap on an MKV's ranges
            break
        seen.add(where)
        out = seek if kind == _CUES else index
        hint = (where, min(size, where + MKV_HINT))
        head = read(where, hint[1] - where)
        el = _element(head, 0) if head is not None else None
        if el is None or el[0] != kind or el[2] < 0:
            out.append(hint)  # its bytes come first; its size is read on a later tick
            final = final and head is not None  # read, but not the element named: nothing more to learn
            continue
        end = min(size, el[1] + el[2] + where)
        if end - where > INDEX_READ_MAX:
            out.append(hint)
            continue
        out.append((where, end))
        if kind == _SEEKHEAD and el[2] <= SEEKHEAD_READ_MAX and end - where - el[1] > 0:
            body = read(where + el[1], end - where - el[1])
            if body is None:
                final = False
            else:
                entries += _seeks(body)
    if not index and not seek:
        return None
    return Located("mkv", index, seek, final)
