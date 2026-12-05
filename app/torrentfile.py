"""Minimal bencode validation for .torrent uploads and magnet URI validation.

We never speak the BitTorrent protocol ourselves; this only sanity-checks user input before it is
handed to qBittorrent, and extracts a display name and v1 info-hash for the audit log.
"""

from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass
from urllib.parse import unquote, unquote_plus, urlsplit

MAX_DEPTH = 64


class InvalidTorrentError(ValueError):
    pass


def _decode(data: bytes, idx: int, depth: int) -> tuple[object, int]:
    if depth > MAX_DEPTH:
        raise InvalidTorrentError("nesting too deep")
    if idx >= len(data):
        raise InvalidTorrentError("unexpected end of data")
    token = data[idx : idx + 1]
    if token == b"i":
        end = data.index(b"e", idx)
        raw = data[idx + 1 : end]
        if not re.fullmatch(rb"-?\d+", raw) or (raw.startswith((b"-0", b"0")) and raw != b"0"):
            raise InvalidTorrentError("invalid integer")
        return int(raw), end + 1
    if token == b"l":
        idx += 1
        items: list[object] = []
        while data[idx : idx + 1] != b"e":
            item, idx = _decode(data, idx, depth + 1)
            items.append(item)
        return items, idx + 1
    if token == b"d":
        idx += 1
        result: dict[bytes, object] = {}
        while data[idx : idx + 1] != b"e":
            key, idx = _decode(data, idx, depth + 1)
            if not isinstance(key, bytes):
                raise InvalidTorrentError("dictionary key must be a byte string")
            value, idx = _decode(data, idx, depth + 1)
            result[key] = value
        return result, idx + 1
    if token.isdigit():
        colon = data.index(b":", idx)
        length = int(data[idx:colon])
        start = colon + 1
        if start + length > len(data):
            raise InvalidTorrentError("string overruns data")
        return data[start : start + length], start + length
    raise InvalidTorrentError(f"unexpected token at offset {idx}")


def bdecode(data: bytes) -> object:
    try:
        value, end = _decode(data, 0, 0)
    except (ValueError, IndexError) as exc:
        if isinstance(exc, InvalidTorrentError):
            raise
        raise InvalidTorrentError("malformed bencode") from exc
    if end != len(data):
        raise InvalidTorrentError("trailing data after bencode value")
    return value


def _find_info_slice(data: bytes) -> bytes:
    """Return the raw bencoded bytes of the top-level ``info`` dict (for hashing)."""
    idx = 1
    while data[idx : idx + 1] != b"e":
        key, idx = _decode(data, idx, 1)
        value_start = idx
        _, idx = _decode(data, idx, 1)
        if key == b"info":
            return data[value_start:idx]
    raise InvalidTorrentError("missing info dictionary")


@dataclass(frozen=True)
class TorrentMeta:
    name: str
    info_hash: str
    total_size: int
    file_count: int


def validate_torrent(data: bytes, max_bytes: int) -> TorrentMeta:
    if len(data) == 0:
        raise InvalidTorrentError("empty file")
    if len(data) > max_bytes:
        raise InvalidTorrentError(f"torrent file exceeds {max_bytes} bytes")
    decoded = bdecode(data)
    if not isinstance(decoded, dict):
        raise InvalidTorrentError("top level must be a dictionary")
    info = decoded.get(b"info")
    if not isinstance(info, dict):
        raise InvalidTorrentError("missing info dictionary")
    raw_name = info.get(b"name")
    if not isinstance(raw_name, bytes):
        raise InvalidTorrentError("missing name")
    if b"pieces" not in info and b"file tree" not in info:
        raise InvalidTorrentError("missing piece data")
    files = info.get(b"files")
    if isinstance(files, list):
        # A non-integer length (a list, a string) is malformed: int() on it was an uncaught 500.
        if any(not isinstance(f, dict) or not isinstance(f.get(b"length", 0), int) for f in files):
            raise InvalidTorrentError("invalid file length")
        total = sum(f.get(b"length", 0) for f in files)
        count = len(files)
    else:
        length = info.get(b"length", 0)
        total = int(length) if isinstance(length, int) else 0
        count = 1
    info_hash = hashlib.sha1(_find_info_slice(data)).hexdigest()  # noqa: S324 - protocol identifier
    return TorrentMeta(raw_name.decode("utf-8", "replace"), info_hash, total, count)


# \Z, not $: "$" also matches before a final newline, so "urn:btih:<40 hex>%0A" passed and its 41 characters reached
# the base32 branch, whose "Incorrect padding" was a 500 on the magnet routes and a crashed indexer search (day 32 fuzz)
_BTIH_RE = re.compile(r"^(?i:urn:btih:)([0-9a-fA-F]{40}|[A-Z2-7a-z]{32})\Z")
_BTMH_RE = re.compile(r"^(?i:urn:btmh:)1220[0-9a-fA-F]{64}\Z")


def magnet_params(uri: str) -> list[tuple[str, str]]:
    """A magnet's ``key=value`` pairs as libtorrent (qBittorrent) reads them: everything after the first "?" split
    on "&", a "#" included (it knows no fragment), keys in any case; values still encoded. ``urlsplit``'s query
    stops at a "#", so a ``dn`` or ``xt`` after one reached qBittorrent unseen here (day-18 review)."""
    pairs = []
    for part in uri.strip().partition("?")[2].split("&"):
        key, sep, value = part.partition("=")
        if sep:
            pairs.append((key.lower(), value))
    return pairs


@dataclass(frozen=True)
class MagnetMeta:
    info_hash: str
    name: str | None


def validate_magnet(uri: str) -> MagnetMeta:
    uri = uri.strip()
    if len(uri) > 8192:
        raise InvalidTorrentError("magnet URI too long")
    try:
        parts = urlsplit(uri)
    except ValueError as exc:  # day 26, PT-87: "magnet://[" was a 500 with two tracebacks; now the route's 422
        raise InvalidTorrentError("not a magnet URI") from exc
    if parts.scheme.lower() != "magnet":
        raise InvalidTorrentError("not a magnet URI")
    params = magnet_params(uri)
    v1, v2 = set(), set()
    for key, value in params:
        xt = unquote(value)
        if key == "xt" and _BTIH_RE.match(xt):
            digest = xt.split(":")[-1]
            try:
                v1.add(digest.lower() if len(digest) == 40 else base64.b32decode(digest.upper()).hex())
            except ValueError as exc:  # binascii.Error: never past this function, whatever the regex lets through
                raise InvalidTorrentError("magnet URI has no valid BitTorrent info-hash (xt=urn:btih:...)") from exc
        elif key == "xt" and _BTMH_RE.match(xt):
            v2.add(xt.split(":")[-1].lower())
    if not v1 and not v2:
        raise InvalidTorrentError("magnet URI has no valid BitTorrent info-hash (xt=urn:btih:...)")
    # libtorrent keeps the last of each kind, this reads the first: two different ones would make what is checked
    # and recorded (who added it, ``guard_metadata``'s watch) a different download from the one qBittorrent adds.
    if len(v1) > 1 or len(v2) > 1:
        raise InvalidTorrentError("magnet URI names more than one info-hash")
    # Pentest PT-61 (day 19, docs/SECURITY.md "Day 19: security"): the hash is qBittorrent's own id for the download,
    # the v1 one in hex (a base32 btih decoded; the btih, never a btmh before it), since every check and record keyed
    # by it (``guard_metadata``'s watch, joins, who added it, topPrio) looks it up in qBittorrent's list. A v2-only
    # magnet is refused: production's qBittorrent 5.1.0 (libtorrent 1.2.20) answers "Fails." to every one anyway.
    if not v1:
        raise InvalidTorrentError("magnet URI has only a v2 info-hash (xt=urn:btmh:...); a v1 one (urn:btih) is needed")
    name = next((unquote_plus(v) for k, v in params if k == "dn" and v), None)
    return MagnetMeta(v1.pop(), name)
