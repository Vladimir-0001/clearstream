"""Safe filesystem path handling and HTTP byte-range parsing."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path


class UnsafePathError(ValueError):
    """Raised when a requested path would escape its allowed root."""


def safe_join(root: Path, relative: str) -> Path:
    """Resolve ``relative`` beneath ``root``; reject traversal, absolute paths and symlink escapes.

    Returns the fully resolved path. The target is not required to exist.
    """
    if not relative or "\x00" in relative:
        raise UnsafePathError("empty or NUL-containing path")
    candidate = Path(relative)
    if candidate.is_absolute() or relative.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", relative):
        raise UnsafePathError("absolute paths are not allowed")
    if any(part == ".." for part in re.split(r"[\\/]", relative)):
        raise UnsafePathError("parent directory references are not allowed")
    root_resolved = root.resolve()
    resolved = (root_resolved / candidate).resolve()
    if resolved != root_resolved and not is_within(resolved, root_resolved):
        raise UnsafePathError("path escapes root (symlink?)")
    return resolved


def is_within(path: Path, root: Path) -> bool:
    try:
        return os.path.commonpath([str(path), str(root)]) == str(root)
    except ValueError:
        return False


@dataclass(frozen=True)
class ByteRange:
    start: int
    end: int  # inclusive

    @property
    def length(self) -> int:
        return self.end - self.start + 1


class RangeNotSatisfiable(ValueError):
    pass


# Day 31 (the fuzzer, docs/FUZZING.md): ASCII digits, at most 19 (any file's size fits). ``\d`` took any script's
# digits, and a 5,000-digit number passed Python's int() limit: a 500 and a traceback for one Range header.
_RANGE_RE = re.compile(r"^bytes=([0-9]{0,19})-([0-9]{0,19})$")


def parse_range(header: str | None, size: int) -> ByteRange | None:
    """Parse a single-range ``Range`` header (RFC 9110).

    Returns ``None`` when the header is absent or syntactically unsupported (serve full content),
    raises ``RangeNotSatisfiable`` when the range cannot be satisfied (416).
    Multi-range requests fall back to a full response, which RFC 9110 permits.
    """
    if not header:
        return None
    match = _RANGE_RE.match(header.strip())
    if not match:
        return None
    first, last = match.groups()
    if first == "" and last == "":
        return None
    if size <= 0:
        raise RangeNotSatisfiable("empty resource")
    if first == "":
        suffix = int(last)
        if suffix == 0:
            raise RangeNotSatisfiable("zero-length suffix")
        return ByteRange(max(0, size - suffix), size - 1)
    start = int(first)
    end = size - 1 if last == "" else min(int(last), size - 1)
    if start >= size or (last != "" and int(last) < start):
        raise RangeNotSatisfiable(f"range start {start} beyond size {size}")
    return ByteRange(start, end)
