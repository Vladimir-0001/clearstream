"""Minimal bencode validation for .torrent uploads and magnet URI validation.

We never speak the BitTorrent protocol ourselves; this only sanity-checks user input before it is
handed to qBittorrent, and extracts a display name and v1 info-hash for the audit log.
"""

from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass
from urllib.parse import quote, unquote, unquote_plus, urlsplit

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


# Day 32 (the user team's badmagnet findings): a refused magnet is told in plain words, never the server's own ("magnet
# URI has no valid BitTorrent info-hash (xt=urn:btih:...)"); the routes show ``str(exc)`` to the person as it is.
NOT_A_MAGNET = "That isn't a magnet link."
NO_DOWNLOAD_CODE = "That magnet link is missing its download code."
MORE_THAN_ONE_MAGNET = "That magnet link names more than one download. Paste one link for each download."
V2_ONLY_MAGNET = ("That magnet link only has the newer kind of download code (BitTorrent v2), which this server can't "
                  "use. Try a link with the standard one.")


@dataclass(frozen=True)
class MagnetMeta:
    info_hash: str
    name: str | None


MAGNET_MAX = 8192  # what a person may paste, and what ``canonical_magnet`` may send
_MAGNET_READ_MAX = 65536  # what ``canonical_magnet`` reads: ``with_trackers`` adds ~420 characters to a pasted link


def validate_magnet(uri: str, *, max_length: int = MAGNET_MAX) -> MagnetMeta:
    uri = uri.strip()
    if len(uri) > max_length:
        raise InvalidTorrentError("That magnet link is too long.")
    try:
        parts = urlsplit(uri)
    except ValueError as exc:  # day 26, PT-87: "magnet://[" was a 500 with two tracebacks; now the route's 422
        raise InvalidTorrentError(NOT_A_MAGNET) from exc
    if parts.scheme.lower() != "magnet":
        raise InvalidTorrentError(NOT_A_MAGNET)
    params = magnet_params(uri)
    v1, v2 = set(), set()
    for key, value in params:
        # Cycle 32, PT-96: libtorrent (qBittorrent 5.1.0's 1.2.20, the engine's 2.0.11) also reads numbered ``xt.1``,
        # ``xt.2``..., which this never did, so ``xt=urn:btih:A&xt.1=urn:btih:B`` was checked, recorded and guarded as A
        # while B was the download. No numbered xt is ever accepted.
        if key.startswith("xt."):
            raise InvalidTorrentError(MORE_THAN_ONE_MAGNET)
        xt = unquote(value)
        if key == "xt" and _BTIH_RE.match(xt):
            digest = xt.split(":")[-1]
            try:
                v1.add(digest.lower() if len(digest) == 40 else base64.b32decode(digest.upper()).hex())
            except ValueError as exc:  # binascii.Error: never past this function, whatever the regex lets through
                raise InvalidTorrentError(NO_DOWNLOAD_CODE) from exc
        elif key == "xt" and _BTMH_RE.match(xt):
            v2.add(xt.split(":")[-1].lower())
    if not v1 and not v2:
        # no ``xt`` at all ("magnet:?dn=nohash") is not a magnet link; one with a bad code ("xt=urn:btih:zzzz") is
        # missing its download code
        raise InvalidTorrentError(NO_DOWNLOAD_CODE if any(k == "xt" for k, _ in params) else NOT_A_MAGNET)
    # libtorrent keeps the last of each kind, this reads the first: two different ones would make what is checked
    # and recorded (who added it, ``guard_metadata``'s watch) a different download from the one qBittorrent adds.
    if len(v1) > 1 or len(v2) > 1:  # the same hash spelt twice is one download, and ``canonical_magnet`` sends it once
        raise InvalidTorrentError(MORE_THAN_ONE_MAGNET)
    # Pentest PT-61 (day 19, docs/SECURITY.md "Day 19: security"): the hash is qBittorrent's own id for the download,
    # the v1 one in hex (a base32 btih decoded; the btih, never a btmh before it), since every check and record keyed
    # by it (``guard_metadata``'s watch, joins, who added it, topPrio) looks it up in qBittorrent's list. A v2-only
    # magnet is refused: production's qBittorrent 5.1.0 (libtorrent 1.2.20) answers "Fails." to every one anyway.
    if not v1:
        raise InvalidTorrentError(V2_ONLY_MAGNET)
    name = next((unquote_plus(v) for k, v in params if k == "dn" and v), None)
    return MagnetMeta(v1.pop(), name)


_TRACKER_KEY = re.compile(r"^tr(\.\d+)?$")
_TRACKER_SCHEMES = {"http", "https", "udp"}
MAX_CANONICAL_TRACKERS = 50  # index magnets list 30-50; the old code sent them all
MAX_CANONICAL_NAME = 200  # day 32: a 3000-character name ran off the phone's Downloads row and its toast
_EPISODE_MARK = re.compile(r"^[Ss](\d{1,3})[Ee](\d{1,4})\Z")  # Get & play's marker, ``x.ep=S02E03``; clients ignore it


def _plain(text: str) -> bool:
    """No control character (an embedded newline would split qBittorrent's ``urls`` field into a second link) and no
    surrogate or other character a strict UTF-8 encode refuses."""
    return not any(ord(c) < 0x20 or ord(c) == 0x7F or 0xD800 <= ord(c) <= 0xDFFF for c in text)


def vetted_trackers(uri: str) -> list[str]:
    """The trackers of a magnet (``tr``, ``tr.N``) that ``canonical_magnet`` would send: an http, https or udp URL with
    a host and a valid port, no control character or space, at most 1024 characters, no repeat, at most
    MAX_CANONICAL_TRACKERS. A ``wss``/``ws`` one (WebTorrent) is not one: qBittorrent can't announce to it."""
    seen: list[str] = []
    for key, value in magnet_params(uri):
        if not _TRACKER_KEY.match(key):
            continue
        tracker = unquote_plus(value)
        try:
            parts = urlsplit(tracker)
            parts.port  # noqa: B018 - a bad port is a ValueError here, not later in libtorrent
        except ValueError:
            continue
        if (parts.scheme.lower() in _TRACKER_SCHEMES and parts.hostname and len(tracker) <= 1024
                and _plain(tracker) and " " not in tracker and tracker not in seen):
            seen.append(tracker)
        if len(seen) >= MAX_CANONICAL_TRACKERS:
            break
    return seen


def canonical_magnet(uri: str) -> str:
    """The magnet this app sends to qBittorrent and the engine, rebuilt from what ``validate_magnet`` checked, never the
    caller's own text (pentest PT-96, cycle 32, docs/SECURITY.md "Day 32 cycle 32"): ``magnet:?xt=urn:btih:<40 hex>``
    with the first ``dn`` (cut to MAX_CANONICAL_NAME characters), Get & play's episode marker when it is exactly
    ``S<n>E<n>`` (a client ignores it; the sandbox's fake qBittorrent reads it) and the vetted trackers
    (``vetted_trackers``), each percent-encoded again. Every other key goes: ``xt.N`` (refused by ``validate_magnet``),
    a second ``xt``, and the rest, so what libtorrent adds is exactly the hash that was checked, recorded and guarded,
    whatever else its parser reads. A ``dn`` with a control character is dropped (a line break would split ``urls``
    into a second add; ``routers/torrents._magnet_names`` then sees no name and the metadata guard watches it).

    The length cap (MAGNET_MAX) applies to the result, not to the text read: ``with_trackers`` adds about 420 characters
    to a link a person could paste at the cap. Trackers past it are left off, last first.

    Raises ``InvalidTorrentError`` for what ``validate_magnet`` refuses."""
    meta = validate_magnet(uri, max_length=_MAGNET_READ_MAX)
    out = f"magnet:?xt=urn:btih:{meta.info_hash}"
    if meta.name and _plain(meta.name):
        out += "&dn=" + quote(meta.name[:MAX_CANONICAL_NAME].rstrip(), safe="")
    mark = next((v for k, v in magnet_params(uri) if k == "x.ep" and _EPISODE_MARK.match(v)), None)
    if mark:
        out += f"&x.ep={mark}"
    parts = ["&tr=" + quote(t, safe="") for t in vetted_trackers(uri)]
    while parts and len(out) + sum(map(len, parts)) > MAGNET_MAX:
        parts.pop()
    return out + "".join(parts)
