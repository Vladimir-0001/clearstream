"""Beta's public-domain download list and the guard that holds qBittorrent to it (day 32, docs/BETA-DOWNLOADS.md).

The real-person user team could not test Get & play on beta: beta's accounts are read-only on production's qBittorrent.
The fix is a beta-only qBittorrent behind its own VPN egress (deployment/beta/docker-compose.downloader.yml) that
takes ONLY what is on this list: films that are public domain or openly licensed, each pinned by its info-hash with
the .torrent file bundled next to the list (app/public_domain_list/). ``CLEARSTREAM_PUBLIC_DOMAIN_LIST`` turns it on:

- ``refuse_unless_listed`` runs on every qBittorrent change (``QbitClient._request``) and refuses anything that is not
  a listed info-hash, for every account, whatever the caller asked (a magnet of another film, a URL, a .torrent file of
  another hash, "all" torrents, any setting). A refusal is ``QbitReadOnly``: a 422, and qBittorrent never sees it.
- ``app/providers/public_domain.py`` answers every search and release lookup from this list alone, so Get & play finds
  the listed titles and nothing else.

Pure data and checks, no network; ``scripts/beta/pdlist.py`` is how a human adds an entry.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote_plus

from app.torrentfile import InvalidTorrentError, magnet_params, validate_torrent

REFUSAL = "This beta only downloads its short list of public-domain films. Everything else is refused here."
# The least a listed licence may say: an entry with none of these words in its licence is not "openly licensed".
OPEN_LICENCE = re.compile(r"creativecommons\.org/(licenses/(by|by-sa)/|publicdomain/(zero|mark)/)", re.I)
_CC_LICENCE = re.compile(r"creativecommons\.org/licenses/(by|by-sa)/(\d\.\d)(?:/([a-z]{2}))?/?$", re.I)
_CC_PUBLIC = {"zero": "CC0", "mark": "Public Domain Mark"}
_CC_PUBLIC_URL = re.compile(r"creativecommons\.org/publicdomain/(zero|mark)/(\d\.\d)/?$", re.I)
MAX_BYTES = 1_500_000_000  # no entry is larger than this (a 1.5 GB film on a test disk, never a 30 GB remux)
_HEX = re.compile(r"[0-9a-f]{40}")
_TORRENTS_PATH = re.compile(r"/api/v2/torrents/[A-Za-z]+")


def licence_label(url: str) -> str | None:
    """What a licence link says, stated exactly (``.../licenses/by/3.0/us/`` is "CC BY 3.0 US"), or None. An entry's
    ``license`` must equal this, so no title is ever labelled looser (or stricter) than its link."""
    m = _CC_LICENCE.search(url or "")
    if m:
        region = f" {m.group(3).upper()}" if m.group(3) else ""
        return f"CC {m.group(1).upper()} {m.group(2)}{region}"
    m = _CC_PUBLIC_URL.search(url or "")
    if m:
        return f"{_CC_PUBLIC[m.group(1).lower()]} {m.group(2)}"
    return None


class Refused(Exception):
    """A change the list does not allow. ``QbitClient._request`` turns it into ``QbitReadOnly(REFUSAL)``."""


@dataclass(frozen=True)
class Entry:
    infohash: str
    title: str
    year: int
    imdb: str
    license: str
    license_url: str
    source: str
    size: int
    torrent: str  # file name inside the list's folder
    aliases: tuple[str, ...] = ()
    creator: str = ""

    def magnet(self) -> str:
        from urllib.parse import quote
        return f"magnet:?xt=urn:btih:{self.infohash}&dn={quote(self.title)}"


class PublicDomainList:
    def __init__(self, entries: list[Entry], folder: Path) -> None:
        self.entries = entries
        self.folder = folder
        self.hashes: frozenset[str] = frozenset(e.infohash for e in entries)
        self._by_hash = {e.infohash: e for e in entries}

    @classmethod
    def load(cls, path: Path) -> PublicDomainList:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        entries = []
        for item in raw["items"]:
            entry = Entry(**{**item, "aliases": tuple(item.get("aliases", ()))})
            problem = entry_problem(entry)
            if problem:
                raise ValueError(f"{path}: {entry.title or entry.infohash}: {problem}")
            entries.append(entry)
        if not entries:
            raise ValueError(f"{path}: the list is empty")
        if len({e.infohash for e in entries}) != len(entries):
            raise ValueError(f"{path}: a hash is listed twice")
        return cls(entries, Path(path).parent)

    def entry(self, infohash: str) -> Entry | None:
        return self._by_hash.get(infohash.lower())

    def torrent_bytes(self, infohash: str) -> bytes | None:
        entry = self.entry(infohash)
        return (self.folder / entry.torrent).read_bytes() if entry else None

    def verify_files(self) -> list[str]:
        """Problems with the bundled .torrent files: missing, unreadable, or not the hash the list pins."""
        problems = []
        for e in self.entries:
            try:
                meta = validate_torrent((self.folder / e.torrent).read_bytes(), 8_000_000)
            except (OSError, InvalidTorrentError) as exc:
                problems.append(f"{e.title}: {e.torrent}: {exc}")
                continue
            if meta.info_hash != e.infohash:
                problems.append(f"{e.title}: {e.torrent} is {meta.info_hash}, the list pins {e.infohash}")
            if meta.total_size != e.size:
                problems.append(f"{e.title}: {e.torrent} holds {meta.total_size} bytes, the list says {e.size}")
        return problems


def entry_problem(e: Entry) -> str | None:
    """Why an entry may not be on the list, or None. The same rules ``pdlist.py add`` and ``load`` apply."""
    if not _HEX.fullmatch(e.infohash):
        return "infohash must be 40 lowercase hex characters"
    if not OPEN_LICENCE.search(e.license_url or "") or licence_label(e.license_url) is None:
        return f"licence {e.license_url!r} is not a Creative Commons BY/BY-SA/CC0 or a public-domain mark"
    if e.license != licence_label(e.license_url):
        return f"licence must read exactly {licence_label(e.license_url)!r} (what its link says), not {e.license!r}"
    if not (e.source or "").startswith("https://archive.org/details/"):
        return "source must be an archive.org details page"
    if not 0 < e.size <= MAX_BYTES:
        return f"size {e.size} is outside 1..{MAX_BYTES}"
    if "/" in e.torrent or not e.torrent.endswith(".torrent"):
        return "torrent must be a .torrent file name in the list's folder"
    if not e.title or not e.license:
        return "title and licence are required"
    return None


# ----- the guard (qBittorrent Web API changes)
def _btih(uri: str) -> str | None:
    """A magnet's v1 info-hash as 40 lowercase hex, or None when it is not a plain btih magnet."""
    if not uri.lower().startswith("magnet:"):
        return None
    found = [v for k, v in magnet_params(uri) if k.lower() == "xt"]
    if len(found) != 1 or not found[0].lower().startswith("urn:btih:"):
        return None  # none, several (qBittorrent takes the first; a second one hides a different hash), or a v2 one
    value = found[0][9:]
    if len(value) == 40 and re.fullmatch(r"[0-9a-fA-F]{40}", value):
        return value.lower()
    if len(value) == 32:
        try:
            return base64.b32decode(value.upper()).hex()
        except ValueError:
            return None
    return None


def _field(data: Mapping[str, Any] | None, name: str) -> str:
    value = (data or {}).get(name, "")
    return value if isinstance(value, str) else ""


def refuse_unless_listed(path: str, data: Mapping[str, Any] | None, files: Mapping[str, Any] | None,
                         allowed: frozenset[str]) -> None:
    """Raise ``Refused`` unless this qBittorrent change touches only listed info-hashes. Called for every non-GET."""
    if not _TORRENTS_PATH.fullmatch(path):
        # settings, transfer limits, RSS, search plugins, shutdown... and any ".." or extra segment
        raise Refused(f"{path} is not allowed here")
    action = path.rsplit("/", 1)[1]
    if action == "add":
        urls = [u.strip() for u in _field(data, "urls").splitlines() if u.strip()]
        uploads = list((files or {}).values())
        if not urls and not uploads:
            raise Refused("an add with nothing to add")
        for url in urls:
            h = _btih(url)
            if h is None or h not in allowed:
                # (an http(s) URL is refused here too: qBittorrent would fetch it)
                raise Refused("that link is not on the list")
        for upload in uploads:
            content = upload[1] if isinstance(upload, tuple | list) and len(upload) > 1 else None
            if not isinstance(content, bytes | bytearray):
                raise Refused("an upload that is not a file")
            try:
                meta = validate_torrent(bytes(content), 8_000_000)
            except InvalidTorrentError as exc:
                raise Refused("not a torrent file") from exc
            if meta.info_hash not in allowed:
                raise Refused("that torrent is not on the list")
        return
    raw = _field(data, "hashes") or _field(data, "hash")
    hashes = [h.strip().lower() for h in raw.split("|") if h.strip()]
    if not hashes or "all" in hashes:
        raise Refused("a change must name its torrents, and \"all\" is never allowed")
    if any(h not in allowed for h in hashes):
        raise Refused("that torrent is not on the list")
    if action in {"addTrackers", "editTracker", "removeTrackers", "setSavePath", "renameFile", "renameFolder"}:
        # Anything that points a listed hash at another tracker or path is refused: the app needs only pause, resume,
        # priorities, tags, limits, delete, and setLocation inside the downloads folder (below).
        raise Refused(f"{action} is not allowed here")
    if action == "setLocation":
        parts = _field(data, "location").split("/")
        # a whole path component, not a prefix: "/downloadsX" and "/downloads/../x" are both refused
        if parts[:2] != ["", "downloads"] or any(p in {"..", "."} for p in parts):
            raise Refused("a listed torrent may only move inside the downloads folder")


def pin_uploads(files: Mapping[str, Any], torrent_bytes: Any) -> dict[str, Any]:
    """The listed uploads, with each .torrent file replaced by the list's own bundled copy of it (same info-hash).
    An uploader's file may carry its own trackers, web seeds or ``url-list`` for a listed hash; the downloader never
    uses them (round 2 of #443). ``torrent_bytes``: ``PublicDomainList.torrent_bytes``. Run after the guard passed."""
    pinned: dict[str, Any] = {}
    for key, upload in files.items():
        try:
            meta = validate_torrent(bytes(upload[1]), 8_000_000)
        except (InvalidTorrentError, IndexError, TypeError) as exc:
            raise Refused("not a torrent file") from exc
        bundled = torrent_bytes(meta.info_hash)
        if bundled is None:
            raise Refused("that torrent is not on the list")
        pinned[key] = (upload[0], bundled, *upload[2:])
    return pinned


def pin_magnet_trackers(urls: str, allowed: frozenset[str] | set[str] | tuple[str, ...]) -> str:
    """The listed magnets of an add, each keeping only ``xt``, ``dn``, ``x.ep`` and the trackers in ``allowed`` (the
    app's own vetted public trackers): a caller's ``tr`` for a listed hash is dropped, as an uploader's trackers are
    (``pin_uploads``). Run after the guard passed, so every line is a plain listed magnet."""
    out = []
    for line in urls.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = []
        for key, value in magnet_params(line):
            if key == "xt":
                parts.append(f"xt={value}")  # a hex or base32 hash: the guard accepted exactly this
            elif key in {"dn", "x.ep"} or (key == "tr" and unquote_plus(value) in allowed):
                parts.append(f"{key}={quote(unquote_plus(value), safe='')}")
        out.append("magnet:?" + "&".join(parts))
    return "\n".join(out)
