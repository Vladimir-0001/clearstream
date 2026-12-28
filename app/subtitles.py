"""Text subtitles for the player: tracks inside the media file and sidecar files, as WebVTT.

Only text formats are offered. Picture subtitles (PGS, VobSub, DVB) would need OCR. A track
is converted once with FFmpeg and cached on disk under a key of path, size, mtime and track,
because pulling a subtitle stream out of a large file reads all of it.

That first read can take minutes on a large file (Hollowmere's default Korean->English track took 102 s on its
first play). A request that has waited PARTIAL_AFTER seconds gets the cues read so far, marked with
PARTIAL_NOTE, and the player asks again until the whole track is cached (docs/IOS-PLAYBACK.md, "Subtitles on
a cold file (2026-11-20)"). ``warm`` extracts a file's tracks ahead, for callers that know a file just arrived.

A request that names the playhead (``at``) no longer waits for that read: a windowed read seeks to just before the
playhead and pulls out only a few minutes of the track, so the cues around it arrive in about a second, while the
whole track still fills in and is cached behind it (docs/IOS-PLAYBACK.md, "Instant subtitles (2026-11-20)").

The track list comes from the subtitle streams the playback probe kept with its plan (``transcode.subtitle_streams``),
so opening the player costs no ffprobe of the film for it (same section, round 4).

One window read pulls every embedded text track of its stretch out at once, so switching language near the playhead
needs no second read of the film (same section, round 5).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import shutil
import signal
import sqlite3
import threading
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from app import health, jobs, subfinder, subsync, subtitle_ads, transcode
from app.formats import SUBTITLE_VIDEO_SUFFIXES

TEXT_CODECS = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text"}
SIDECAR_SUFFIXES = {".srt", ".vtt", ".ass", ".ssa"}
MAX_SIDECARS = 40
MAX_VTT_BYTES = 8 * 1024 * 1024
EXTRACT_TIMEOUT = 180
TRACK_ID = re.compile(r"^(?:[es]\d{1,3}|f[a-z]{2})$")  # day 28: f<code>, a found subtitle
# Reading the file dominates extraction. Allow about 15 MB/s (the ntfs-3g library disk under load), never under
# EXTRACT_TIMEOUT: the former 40 MB/s budget could kill a cold 19 GB file's extraction and lose its subtitles.
EXTRACT_RATE = 15e6
PARTIAL_AFTER = 6.0
PARTIAL_NOTE = b"NOTE clearstream-partial"
# A crafted file must not make ffmpeg open network, concat or subfile inputs (security, round-2 audit).
LOCAL_ONLY = ("-protocol_whitelist", "file")
# Windowed reads ("Instant subtitles"). A window starts WINDOW_LEAD seconds before the playhead, so a line already on
# screen there is included, and reads WINDOW_SECONDS of the film. A request waits until its window has read
# WINDOW_READY seconds past the playhead, or WINDOW_WAIT seconds at most, and answers with what it has.
WINDOW_LEAD = 8.0
WINDOW_SECONDS = 240.0
WINDOW_READY = 30.0
WINDOW_WAIT = 1.0
# An answer that would not hold the playhead itself yet (a cold seek on the library disk) waits on up to this long:
# an empty answer only makes the player ask again 1.5 s later (round 3).
WINDOW_FIRST = 4.0
WINDOW_TIMEOUT = 60.0
WINDOW_DRAIN = 2.0  # grace period for ffmpeg to flush final cues and exit cleanly before SIGKILL
MAX_WINDOWS = 8  # per track; older windows are forgotten first
MAX_WINDOW_TRACKS = 64
# Text tracks one window read pulls out at once (round 5), the asked one included; a file with more reads the rest
# in reads of their own when asked.
WINDOW_TRACKS = 16
WINDOW_READS = 2  # window reads at once, for everyone: scrubbing must not flood the library disk (review of #69)
COVERS_NOTE = "NOTE clearstream-covers"
# Day 21 (docs/STREAMING.md "Day 21: player 2"): a window read through the gate (a file still downloading) waited at
# the download's edge for the next piece, so its last cue never counted (it may be half-written while a read runs)
# and every ask there waited WINDOW_FIRST. Now its ffmpeg gives up a read that brings no byte for EDGE_READ_TIMEOUT
# seconds: the run ends there, writes out every cue it read and says how far it got. The window is cut to that point
# (``_Window.cut``) and the answer says so (``EDGE_NOTE FROM``: nothing past it can be read yet). Asks near a cut
# window's end reuse it for EDGE_AGAIN seconds (the player asks every 5 s there as it plays, none while it waits),
# then read again from the playhead: the edge may have moved. So does an ask within a second of its end: the film
# plays there, so the download has moved on. A fresh read at the edge ends after two read timeouts (ffmpeg's matroska
# reader looks again after the first); an ask whose read has stopped (no cue, no progress for EDGE_STALLED s; its
# progress line comes every 0.2 s while it reads) waits for that end, up to WINDOW_FIRST, so its answer says so.
EDGE_READ_TIMEOUT = 0.5
EDGE_AGAIN = 10.0
EDGE_STALLED = 0.4
EDGE_NOTE = "NOTE clearstream-edge"
# Day 22 (docs/STREAMING.md "Day 22: player", item 4): a read can stop that way short of the download's edge too, when
# a disk read stalls for EDGE_READ_TIMEOUT (ffmpeg says the same "Connection timed out"). The window is told how far
# the download reaches (``reach``: playback-info's ``playable_seconds``, from the gate's last piece map), and a read
# that stopped more than EDGE_ROOM before it is no edge: it ends where it got to, says nothing, and the next ask past it
# reads again. The room is the player's (app.js EDGE_LIST_ROOM_S, EDGE_LIST_ROOM_SHARE): the reach is the downloaded
# share of the file's bytes, which drifts from the film's time on a variable bit rate.
EDGE_ROOM = 30.0
EDGE_ROOM_SHARE = 0.1
Reach = Callable[[], float | None]
# Said in a partial answer: the cues at the playhead could not be read (the text is for the viewer), and the whole
# track will not follow for now (the player stops asking every 15 s and asks only as the playhead moves on).
FAILED_NOTE = "NOTE clearstream-failed"
WINDOWS_ONLY_NOTE = "NOTE clearstream-windows-only"
WINDOW_FAILED = "These subtitles couldn’t be read from this file"
# A whole-track read that failed (too slow, unreadable) is not retried for this long; windows keep working. Each
# further failure of the same file waits FAILED_BACKOFF times longer, up to FAILED_MAX: a whole read that times out
# has read most of a large film off the library disk, and retrying it every 10 min hammered the disk (round 3).
FAILED_TTL = 600.0
FAILED_BACKOFF = 4.0
FAILED_MAX = 86400.0
# Picture subtitles are listed, so the menu can say why they can't be chosen (round 3: a film with only PGS tracks
# showed no Subtitles button at all). Their ids (``i<n>``) are not track ids: asking for one is a 404.
PICTURE_NOTE = "picture subtitles, can’t be shown"
# Whole-file reads at once, for everyone (round-5 security review): each reads a whole film off the library disk, for
# up to size / EXTRACT_RATE seconds (about 67 min for a 60 GB remux), and a member asking for e0.vtt of one file
# after another started one per file. Later ones wait their turn, while windows (WINDOW_READS) keep answering.
WHOLE_READS = 2
# Whole-file reads one account may have started and not finished (waiting for a slot counts). Past that its next
# new file is refused with BUSY_RETRY_AFTER (a 503), or, asked with ``at``, gets its windows without the whole read.
WHOLE_PER_ACCOUNT = 2
BUSY_RETRY_AFTER = 30
# ffprobe runs for the track list at once, for everyone; a list that waited PROBE_QUEUE_WAIT for one is refused,
# asked again after LIST_BUSY_RETRY_AFTER (bugfinder #44: the ask already queued 15 s, and 30 s more without a
# Subtitles menu is too long; the semaphore, not the wait, keeps the probes bounded).
LIST_BUSY_RETRY_AFTER = 5
PROBE_RUNS = 2
PROBE_QUEUE_WAIT = 15.0
log = logging.getLogger(__name__)


class Busy(Exception):
    """Too many subtitle reads are running (see WHOLE_PER_ACCOUNT, PROBE_RUNS): ask again in ``retry_after`` s."""

    def __init__(self, message: str = "Subtitles are busy being read right now. Try again in a moment.",
                 retry_after: int = BUSY_RETRY_AFTER) -> None:
        super().__init__(message)
        self.retry_after = retry_after


_LANGUAGES = {
    "en": "English", "eng": "English", "es": "Spanish", "spa": "Spanish", "fr": "French", "fre": "French",
    "fra": "French", "de": "German", "ger": "German", "deu": "German", "it": "Italian", "ita": "Italian",
    "pt": "Portuguese", "por": "Portuguese", "nl": "Dutch", "dut": "Dutch", "nld": "Dutch", "sv": "Swedish",
    "swe": "Swedish", "da": "Danish", "dan": "Danish", "no": "Norwegian", "nor": "Norwegian", "fi": "Finnish",
    "fin": "Finnish", "pl": "Polish", "pol": "Polish", "ru": "Russian", "rus": "Russian", "ja": "Japanese",
    "jpn": "Japanese", "ko": "Korean", "kor": "Korean", "zh": "Chinese", "chi": "Chinese", "zho": "Chinese",
    "ar": "Arabic", "ara": "Arabic", "tr": "Turkish", "tur": "Turkish", "he": "Hebrew", "heb": "Hebrew",
    "el": "Greek", "gre": "Greek", "ell": "Greek", "hi": "Hindi", "hin": "Hindi", "cs": "Czech", "cze": "Czech",
    "ces": "Czech", "hu": "Hungarian", "hun": "Hungarian", "ro": "Romanian", "rum": "Romanian", "ron": "Romanian",
    "uk": "Ukrainian", "ukr": "Ukrainian", "vi": "Vietnamese", "vie": "Vietnamese", "th": "Thai", "tha": "Thai",
    "id": "Indonesian", "ind": "Indonesian", "ms": "Malay", "may": "Malay", "msa": "Malay", "bg": "Bulgarian",
    "bul": "Bulgarian", "hr": "Croatian", "hrv": "Croatian", "sr": "Serbian", "srp": "Serbian", "sk": "Slovak",
    "slo": "Slovak", "slk": "Slovak", "sl": "Slovenian", "slv": "Slovenian", "et": "Estonian", "est": "Estonian",
    "lv": "Latvian", "lav": "Latvian", "lt": "Lithuanian", "lit": "Lithuanian", "is": "Icelandic", "ice": "Icelandic",
    "isl": "Icelandic", "fil": "Filipino", "tl": "Tagalog", "tgl": "Tagalog", "fa": "Persian", "per": "Persian",
    "fas": "Persian", "ta": "Tamil", "tam": "Tamil", "te": "Telugu", "tel": "Telugu", "bn": "Bengali", "ben": "Bengali",
    "ca": "Catalan", "cat": "Catalan", "eu": "Basque", "baq": "Basque", "gl": "Galician", "glg": "Galician",
    "nb": "Norwegian", "nob": "Norwegian",
}
_NAME_TO_CODE = {name.lower(): code for code, name in _LANGUAGES.items() if len(code) == 2}
# Day 26 (user team F8): each language's name for itself. A track titled just that is named in English like every
# other track and the audio menus ("Spanish", not "Spanish (Español)" beside a plain "French"); docs/BRAND.md "Day 26".
_NATIVE = {
    "es": ("Español",), "fr": ("Français",), "de": ("Deutsch",), "it": ("Italiano",), "pt": ("Português",),
    "nl": ("Nederlands",), "sv": ("Svenska",), "da": ("Dansk",), "no": ("Norsk",), "nb": ("Norsk bokmål", "Norsk"),
    "fi": ("Suomi",), "pl": ("Polski",), "ru": ("Русский",), "ja": ("日本語",), "ko": ("한국어",), "zh": ("中文",),
    "ar": ("العربية",), "tr": ("Türkçe",), "he": ("עברית",), "el": ("Ελληνικά",), "hi": ("हिन्दी",), "cs": ("Čeština",),
    "hu": ("Magyar",), "ro": ("Română",), "uk": ("Українська",), "vi": ("Tiếng Việt",), "th": ("ไทย",),
    "id": ("Bahasa Indonesia",), "ms": ("Bahasa Melayu",), "bg": ("Български",), "hr": ("Hrvatski",),
    "sr": ("Srpski", "Српски"), "sk": ("Slovenčina",), "sl": ("Slovenščina",), "et": ("Eesti",), "lv": ("Latviešu",),
    "lt": ("Lietuvių",), "is": ("Íslenska",), "fa": ("فارسی",), "ta": ("தமிழ்",), "te": ("తెలుగు",), "bn": ("বাংলা",),
    "ca": ("Català",), "eu": ("Euskara",), "gl": ("Galego",),
}


def _code(language: str) -> str:
    """Normalize to a two-letter code where known, so preferences match across sources."""
    value = language.lower()
    if value in _NAME_TO_CODE:
        return _NAME_TO_CODE[value]
    name = _LANGUAGES.get(value)
    return _NAME_TO_CODE.get(name.lower(), value) if name else value


UNKNOWN_TAGS = frozenset({"und", "unk", "mis", "zxx", "mul", "unknown"})
_WORD = re.compile(r"[^\W\d_]+")
# Codes a title may use for its language. Not those that are English words too ("may", "per", "cat", "ice", "est").
_TITLE_CODES = frozenset({"eng", "spa", "fre", "fra", "ger", "deu", "ita", "por", "dut", "nld", "swe", "dan", "nor",
                          "fin", "pol", "rus", "jpn", "kor", "chi", "zho", "ara", "tur", "heb", "gre", "ell", "hin",
                          "cze", "ces", "hun", "rum", "ron", "ukr", "vie", "tha", "bul", "hrv", "srp"})


def from_title(title: object) -> str:
    """Day 28 (owner: "it defaults to another language"): an untagged track's language from its title ("English",
    "ENG 5.1", "Español Latino"), else '' (unknown, which never matches a language). A language's English or own
    name, or a code that is no English word (``_TITLE_CODES``), so "SDH", "Forced" or "Cat" never read as one."""
    for word in _WORD.findall(unicodedata.normalize("NFC", str(title or "")).casefold()):
        if word in _NAME_TO_CODE or word in _TITLE_CODES:
            return _code(word)
        for code, natives in _NATIVE.items():
            if any(word == part.casefold() for native in natives for part in native.split() if len(part) >= 3):
                return code
    return ""


# A release or file name, never a track's name (2026-11-21: a sidecar was listed and announced by its release's file
# name; members never see release names, docs/SECURITY.md). Release words, a web address, or a dotted name without
# spaces. docs/IOS-PLAYBACK.md, "Phone player start (2026-11-21)".
_RELEASE_WORDS = re.compile(r"\b(?:\d{3,4}p|[xh]\.?26[45]|hevc|avc|web-?rip|web-?dl|blu-?ray|brrip|bdrip|hdrip|dvdrip|"
                            r"hdtv|10bit|yify|yts|rarbg)\b|www\.|\.(?:com|org|net|mx|to)\b", re.IGNORECASE)


def _release_like(text: str) -> bool:
    return bool(_RELEASE_WORDS.search(text)) or (" " not in text and len(re.findall(r"[._]", text)) >= 2)


_FORMAT_TAG = re.compile(r"\s*[\[(]\s*(?:srt|subrip|pgs|sup|ass|ssa|vobsub|vob|idx|webvtt|vtt|utf-?8|text)\s*[\])]\s*",
                         re.IGNORECASE)
# Mixed-case ripper/encoder handles (e.g. "GuiVGA", "SubsPlease", "Reelsmith", "RARBG") that are not a language or variant.
_CAMEL_HANDLE = re.compile(r"^[A-Za-z0-9_-]{3,20}$")
_KEEP_VARIANT = frozenset({
    "sdh", "cc", "hi", "forced", "full", "signs", "songs", "commentary", "castellano", "latino", "latin",
    "brazil", "brasil", "portugal", "spain", "france", "canada", "uk", "us", "simplified", "traditional",
    "european", "europe", "mexico", "argentina", "colombia", "brazilian", "cantonese", "mandarin",
    "english", "spanish", "french", "german", "italian", "portuguese", "japanese", "korean", "chinese",
    "russian", "arabic", "dutch", "swedish", "norwegian", "danish", "finnish", "polish", "turkish",
    "czech", "hungarian", "romanian", "greek", "hebrew", "thai", "vietnamese", "hindi", "indonesian",
})


def _looks_like_ripper_tag(text: str) -> bool:
    """Single-token mixed-case or alphanumeric encoder/ripper handle like 'GuiVGA' or 'SubsPlease'."""
    token = text.strip()
    if not token or " " in token or not _CAMEL_HANDLE.match(token):
        return False
    if token.casefold() in _KEEP_VARIANT or token.casefold() in _NAME_TO_CODE:
        return False
    # Mixed inner uppercase (GuiVGA, SubsPlease, xRed) or digits mixed with letters (Group24, v2).
    return bool(re.search(r"[a-z][A-Z]|[A-Z]{2,}[a-z]|[a-zA-Z]\d|\d[a-zA-Z]", token))


OUT_OF_SYNC = "may appear too early or too late"


_UNNAMED = re.compile(r"Subtitles(?: \((?:Forced|SDH|Forced, SDH)\))?")


def _label(language: str, title: str | None, forced: bool, hearing: bool) -> str:
    """"French (SDH)", "English (Forced)", or a short descriptive title such as "Spanish (Latin America)". A title that
    reads like a release name or ripper handle is left out; with no language either, the track is just "Subtitles"."""
    name = _LANGUAGES.get(language, "")
    # Day 30 (the Chrome debug agent): a format tag in the title ("English [SRT]", "Eng (PGS)") is the file's
    # plumbing, not a name: dropped
    title = _FORMAT_TAG.sub(" ", unicodedata.normalize("NFC", (title or "").strip())).strip(" -–")
    # Strip standalone or parenthesized ripper/group handles like "GuiVGA" or "Portuguese (GuiVGA)".
    title = re.sub(
        r"\s*[\[(]([^)\]]+)[\])]",
        lambda m: "" if _looks_like_ripper_tag(m.group(1)) else m.group(0),
        title,
    ).strip(" -–")
    if _looks_like_ripper_tag(title):
        title = ""
    for native in _NATIVE.get(_code(language), ()):
        # "Español" is "Spanish"; "Español (Latinoamérica)" is "Spanish (Latinoamérica)". Castellano or Latino stay,
        # and so do "Español Latino" and "Español - Latino" (review: "Spanish Latino"): only a bracket may follow.
        rest = title[len(native):].lstrip()
        if title.casefold().startswith(native.casefold()) and rest[:1] in ("", "(", "["):
            title = f"{name} {rest}".rstrip()
            break
    if title and len(title) <= 40 and not _release_like(title):
        # The title may already say it all, e.g. "French (France)" or "Bulgarian".
        label = title if not name or title.lower().startswith(name.lower()) else f"{name} ({title})"
    else:
        label = name or (language.upper() if language else "Subtitles")
    lowered = label.lower()
    extras = [word for word, on in (("Forced", forced), ("SDH", hearing)) if on and word.lower() not in lowered
              and not (word == "SDH" and ("cc" in lowered or "hearing" in lowered))]
    return f"{label} ({', '.join(extras)})" if extras else label


def _sidecars(path: Path, media_root: Path | None = None) -> list[Path]:
    """Subtitle files that belong to this video, closest first.

    Release layouts: ``Movie.en.srt`` next to the video, ``Subs/English.srt`` (films) and
    ``Subs/<video name>/2_English.srt`` (episodes). Only files inside the video's own folder.

    ``media_root``: the library folder the video is in. A video straight in it (a single-file download saved into
    the downloads root) has no folder of its own: there only files named after it count, ``Subs/<video name>/``
    included, never a bare ``Subs/English.srt``, which any other download in that folder may have brought (pentest
    PT-4: another member's torrent added a track to this film). Everywhere, a name counts only when the video's name
    is followed by a separator (``Up.en.srt`` is not ``Upgrade.en.srt``'s), and never when another video beside it
    has the longer matching name (``Film.Extended.en.srt`` belongs to ``Film.Extended.mkv``, not ``Film.mkv``).
    """
    parent = path.parent
    found: list[Path] = []
    root = parent.resolve()
    shared = media_root is not None and _same_folder(root, media_root)
    with contextlib.suppress(OSError):
        # One listing of the folder, names checked before the entry type, which the listing itself says (round 4: a
        # stat per entry, twice, went through the ntfs-3g daemon each time and took 0.7-3 s for the 29 entries of the
        # downloads root while the drive was busy; 35 s once on a cold drive). Same files, same order as before.
        entries = _entries(parent)
        others = [s for s in (_video_stem(e.name) for e in entries) if s and s != path.stem
                  and _named_after(s, path.stem)]  # longer names that start like this one's

        def own(name: str) -> bool:
            return _named_after(name, path.stem) and not any(_named_after(name, other) for other in others)

        found += _subtitle_files(entries, own)
        for folder in (e for e in entries if e.name.lower() in {"subs", "subtitles"} and e.is_dir()):
            found += _subtitle_files(_entries(Path(folder.path)), own if shared else None)
            episode = Path(folder.path) / path.stem
            if episode.is_dir():
                found += _subtitle_files(_entries(episode))
    return [p for p in found if p.resolve().is_relative_to(root)][:MAX_SIDECARS]


def _found_id(side: Path) -> str:
    """Day 28 round 2: a found subtitle's id is its language (``f<code>``), so it never shifts when another arrives."""
    return f"f{side.stem}"


def _source(path: Path, track: str, media_root: Path | None) -> Path:
    """The subtitle file behind a sidecar (``s<n>``) or found (``f<code>``) track id. Raises LookupError."""
    if track[0] == "f":
        side = next((p for p in subfinder.shown(path) if _found_id(p) == track), None)
    else:
        sides = _sidecars(path, media_root)
        side = sides[int(track[1:])] if int(track[1:]) < len(sides) else None
    if side is None:
        raise LookupError(track)
    return side


TIMING_NOTE = "NOTE clearstream-timing"  # bug #3: also said in the body, after the cues (no parser reads it as one)


def timing(path: Path, track: str) -> tuple[str, str] | None:
    """Bug #3 (docs/SUBTITLE-LIVE-FIT.md): a found track's timing version (the file's identity, so a fit that replaces
    it changes it) and whether a fit may still replace it ("fitting") or not ("settled"). It never says the timing is
    right: an unverified fit leaves the file, so the version, as it was. None for other tracks or an unreadable file.
    Blocking (stat and the fit record): run it in a worker thread."""
    if track[0] != "f":
        return None
    try:
        side = _source(path, track, None)
        st = side.stat()
        fitting = subsync.needs_fit(side)
    except (LookupError, OSError):
        return None
    version = hashlib.sha256(f"{st.st_dev}:{st.st_ino}:{st.st_mtime_ns}:{st.st_size}".encode()).hexdigest()[:12]
    return ("fitting" if fitting else "settled"), version


_NAME_SEPARATORS = frozenset("._- [(")
VIDEO_SUFFIXES = SUBTITLE_VIDEO_SUFFIXES  # day 38: one list (app/formats.py)


def _named_after(name: str, stem: str) -> bool:
    """``name`` is ``stem`` and a separator: ``Movie.en.srt``, ``Movie-alt.srt``, ``Movie.srt`` for ``Movie``."""
    return name.startswith(stem) and len(name) > len(stem) and name[len(stem)] in _NAME_SEPARATORS


def _video_stem(name: str) -> str | None:
    suffix = Path(name).suffix
    return name[:-len(suffix)] if suffix and suffix.lower() in VIDEO_SUFFIXES else None


def _same_folder(resolved: Path, other: Path) -> bool:
    try:
        return resolved == other.resolve()
    except OSError:
        return True  # unknown: the stricter reading


def _entries(folder: Path) -> list[os.DirEntry[str]]:
    with os.scandir(folder) as found:
        return list(found)


def _subtitle_files(entries: list[os.DirEntry[str]], named: Callable[[str], bool] | None = None) -> list[Path]:
    return sorted(Path(e.path) for e in entries if Path(e.name).suffix.lower() in SIDECAR_SUFFIXES
                  and (named is None or named(e.name)) and e.is_file())


def _sidecar_language(path: Path, video: Path) -> tuple[str, bool, bool]:
    words = re.split(r"[._\s\-\[\]()]+", path.stem.removeprefix(video.stem).lower())
    language = next((_code(w) for w in words if w in _LANGUAGES or w in _NAME_TO_CODE), "")
    return language, "forced" in words, bool({"sdh", "hi", "cc"} & set(words))


def _same_version(st: Any, stamp: tuple[int, float] | None) -> bool:
    """The file on disk is the version the library indexed (``stamp``: its size and mtime), so what a playback probe
    stored under that stamp describes it."""
    return stamp is not None and (st.st_size, st.st_mtime) == (int(stamp[0]), float(stamp[1]))


def _embedded_tracks(streams: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The embedded text tracks (``e<n>``) and picture tracks (``i<n>``) of ffprobe's streams, n being the subtitle
    stream's place among the subtitle streams (``-map 0:s:n``)."""
    out: list[dict[str, Any]] = []
    pictures: list[dict[str, Any]] = []
    subtitle = 0
    for stream in streams:
        if stream.get("codec_type") != "subtitle":
            continue
        index, subtitle = subtitle, subtitle + 1
        tags, disposition = stream.get("tags") or {}, stream.get("disposition") or {}
        title = tags.get("title")
        tag = str(tags.get("language") or "").strip().lower()
        # Day 28: an untagged track's language from its title, else unknown ('').
        language = _code(tag) if tag and tag not in UNKNOWN_TAGS else from_title(title)
        forced = bool(disposition.get("forced")) or "forced" in str(title or "").lower()
        hearing = _hard_of_hearing(stream)
        label = _label(language, title, forced, hearing)
        if stream.get("codec_name") not in TEXT_CODECS:
            pictures.append({"id": f"i{index}", "language": "", "forced": False, "default": False,
                             "label": f"{label} – {PICTURE_NOTE}", "unavailable": PICTURE_NOTE})
            continue
        partial = (hearing or any(disposition.get(k) for k in transcode.PARTIAL_SUBTITLES)
                   or re.search(r"\b(?:signs?|songs?|lyrics|karaoke|commentary|commentaries)\b", str(title), re.I))
        out.append({"id": f"e{index}", "language": language, "forced": forced,
                    "default": bool(disposition.get("default")), "label": label, "_partial": bool(partial)})
    return out, pictures


_probe_runs = threading.BoundedSemaphore(PROBE_RUNS)  # tracks() runs in threads (the route's, the probe pool)


def _confirmed(side: Path, movie: os.stat_result, db: Any, media_id: int | None) -> bool:
    """A provider match identifies a release. Only the speech check can confirm timing."""
    with contextlib.suppress(OSError, sqlite3.Error):
        with subsync.publication:
            if db is None or media_id is None:
                return False
            key, confirmed, _ = subfinder.timing_plans(media_id, side.stem, subsync.identity(side),
                                                       subsync.identity(subsync.record_path(side)),
                                                       movie.st_size, movie.st_mtime,
                                                       (movie.st_dev, movie.st_ino, movie.st_ctime_ns))
        with db.connect() as conn:
            return conn.execute("SELECT 1 FROM probe_cache WHERE cache_key=? AND plan=?",
                                (key, confirmed)).fetchone() is not None
    return False


def tracks(path: Path, stored: list[dict[str, Any]] | None = None, stamp: tuple[int, float] | None = None,
           keep: Callable[[dict[str, Any]], None] | None = None,
           media_root: Path | None = None,
           probe_ok: list[bool] | None = None, *, db: Any = None, media_id: int | None = None) -> list[dict[str, Any]]:
    """Offerable text subtitle tracks: embedded ones (``e<n>``, n = subtitle stream index) and
    sidecar files (``s<n>``). Then embedded picture tracks (``i<n>``), only so the menu can say they can't be
    shown: they carry ``unavailable`` (the reason) and no language, so no player picks one by itself.

    ``stored``: the subtitle streams the playback probe kept for the version ``stamp`` (``transcode.subtitle_streams``),
    used when the file on disk is that version and the summary covers all flags needed for automatic selection.
    Otherwise ffprobe runs as before, and ``keep`` is handed its output when the file is that version (to store).
    Raises Busy when PROBE_RUNS other ffprobes kept it waiting PROBE_QUEUE_WAIT seconds."""
    streams: list[dict[str, Any]] | None = None
    probed = False
    try:
        st = path.stat()
    except OSError:
        st = None
    fetched = subfinder.shown(path)  # 12-24: never one still waiting for its audio check
    # Refresh a legacy playback summary only when a download could be
    # displaced. A fresh probe also updates both variants of the stored plan.
    if fetched and not transcode.current_subtitle_summary(stored):
        stored = None
    if st is not None and stored is not None and _same_version(st, stamp):
        streams = stored
        probed = True
    elif st is not None:
        # Capped for everyone (round-5 security review): a list asked for file after file ran one ffprobe each.
        if not _probe_runs.acquire(timeout=PROBE_QUEUE_WAIT):
            raise Busy(retry_after=LIST_BUSY_RETRY_AFTER)
        try:
            raw = transcode._run_ffprobe(path)
        except transcode.TranscodeUnavailable:
            raw = None
        finally:
            _probe_runs.release()
        if raw is not None:
            probed = True
            streams = raw.get("streams", []) or None  # an empty answer is not remembered, as before
            if keep is not None and _same_version(st, stamp):
                keep(raw)  # transcode's plan store never raises: a cache must not fail the list
    if probe_ok is not None:
        probe_ok.append(probed)
    return menu(path, st, streams, stamp, media_root, db, media_id, fetched)


def menu(path: Path, st: os.stat_result | None, streams: list[dict[str, Any]] | None,
         stamp: tuple[int, float] | None, media_root: Path | None, db: Any, media_id: int | None,
         fetched: list[Path]) -> list[dict[str, Any]]:
    """Build the player menu from an existing probe. No additional probe or foreground slot."""
    out, pictures = _embedded_tracks(streams or [])
    # Keep partial streams on the menu, never promote them as full dialogue.
    full = {t["id"] for t in out if not t.pop("_partial") and not t["forced"]}
    if st is not None and streams is not None:
        # The track list the player fetched first also answers vtt()'s question, so the press that follows runs no
        # second ffprobe (a cold one took 1.6-9.8 s on the loaded library disk, round 3).
        _remember_embedded(path, st, [int(t["id"][1:]) for t in out])
    for i, side in enumerate(_sidecars(path, media_root)):
        language, forced, hearing = _sidecar_language(side, path)
        # Never the file's own name (it is the release name): its language, else "Subtitles".
        out.append({"id": f"s{i}", "language": language, "forced": forced, "default": False,
                    "label": _label(language, None, forced, hearing)})
    for side in fetched:
        label = _label(side.stem, None, False, False)
        uncertain = st is None or not _same_version(st, stamp) or not _confirmed(side, st, db, media_id)
        if uncertain:
            label = f"{label} ({OUT_OF_SYNC})"
        out.append({"id": _found_id(side), "language": side.stem, "forced": False, "default": False,
                    "label": label, "timing_unverified": uncertain})
    for track in out:
        if track.get("timing_unverified"):
            # An embedded text stream shares the movie clock. A loose sidecar,
            # picture or forced translation cannot replace full captions.
            other = max((t for t in out if t["language"] == track["language"]
                         and (t["id"] in full or t.get("timing_unverified") is False)),
                        key=lambda t: t["default"], default=None)
            if other:
                track["prefer"] = other["id"]
            else:
                track["warning"] = f"Subtitles {OUT_OF_SYNC}."
    for track in out:
        # Batch 7 (the real-iPhone walk): a track the file names in no way (no language, no usable title) reads only
        # "Subtitles". Marked, so a menu can put them all behind one line instead of 45 "Subtitles N" (never guessed).
        # Only the bare fallback (and the Forced/SDH tags _label adds): a title such as "Subtitles for commentary"
        # names the track (desk round 1).
        if not track["language"] and _UNNAMED.fullmatch(track["label"]):
            track["unnamed"] = True
    return _distinct(out + pictures)


def _distinct(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """No two menu entries read the same: a repeated label is numbered from its second use ("English", "English 2";
    "Subtitles", "Subtitles 2"). Ids are unchanged."""
    counts: dict[str, int] = {}
    for track in found:
        counts[track["label"]] = counts.get(track["label"], 0) + 1
    seen: dict[str, int] = {}
    for track in found:
        label = track["label"]
        if counts[label] > 1:
            seen[label] = seen.get(label, 0) + 1
            if seen[label] > 1:
                track["label"] = f"{label} {seen[label]}"
    return found


_inflight: dict[str, asyncio.Task[None]] = {}


class _Growing(NamedTuple):
    """Day 20 (docs/STREAMING.md "Day 20: downloading films"): the version of a file still downloading (``vtt``'s
    ``source``), by its size alone. qBittorrent's writes move its mtime on every piece, so every key built from the
    real stat (its windows, the track memo) was new on every ask: each ask read the film again, none was reused."""

    st_size: int
    st_mtime_ns: int = 0
    st_mtime: float = 0.0


def _cache_name(path: Path, st: Any, track: str) -> str:
    return hashlib.sha256(f"{path}\0{st.st_size}\0{st.st_mtime_ns}\0{track}".encode()).hexdigest()[:32] + ".vtt"


def _store(cached: Path, body: bytes) -> None:
    cached.parent.mkdir(parents=True, exist_ok=True)
    partial = cached.with_suffix(".part")
    partial.write_bytes(body)
    partial.replace(cached)


async def _extract_all(exe: str, path: Path, st: Any, cache_root: Path, numbers: list[int]) -> None:
    """Pull every embedded text track out in one read of the file (choosing another language
    afterwards is then instant) and cache each as WebVTT.

    Tracks cached already are left out, and with all of them cached the file is not read at all: a window that ends
    after the whole read has finished asks for it again (round 3: the film was read twice off the library disk).
    A read ffmpeg reports as failed stores nothing (a track cut short there would be cached as whole) and, like a
    track it did not write, raises TranscodeUnavailable, so ``_extraction`` backs off instead of reading again."""
    def missing() -> list[int]:
        return [n for n in numbers if not (cache_root / _cache_name(path, st, f"e{n}")).exists()]

    numbers = await asyncio.to_thread(missing)
    if not numbers:
        return
    work = _work_dir(path, st, cache_root)
    await asyncio.to_thread(work.mkdir, parents=True, exist_ok=True)
    try:
        # Each cue is written out as it is read (-flush_packets), so a partial answer has every cue read so far.
        outputs = [arg for n in numbers for arg in ("-map", f"0:s:{n}", "-flush_packets", "1", "-f", "webvtt",
                                                    str(work / f"{n}.vtt"))]
        timeout = max(EXTRACT_TIMEOUT, st.st_size / EXTRACT_RATE)
        # What ffmpeg says goes to a file, not a pipe: a pipe kept open by a child of a killed run outlives the loop.
        log_path = work / "errors.log"
        errors_out = await asyncio.to_thread(log_path.open, "wb")
        try:
            # Windows now answer the viewer; this read of the whole file yields the disk and CPU to playback.
            proc = await asyncio.create_subprocess_exec(
                *_background(), exe, "-v", "error", "-nostdin", "-y", *LOCAL_ONLY, "-i", str(path), *outputs,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=errors_out)
        finally:
            await asyncio.to_thread(errors_out.close)
        try:
            await asyncio.wait_for(proc.wait(), timeout)
        except asyncio.TimeoutError as exc:  # TimeoutError on 3.11+, distinct on the 3.10 test host
            # Said out loud (422 to the player, a warning here), never a silent 500 that turns subtitles off.
            log.warning("subtitle extraction timed out", extra={"path": path.name, "seconds": round(timeout)})
            raise transcode.TranscodeUnavailable("These subtitles took too long to read") from exc
        finally:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
        # Python 3.10's child watcher can report 255 for a run that ended well, so a failure is a non-zero exit with
        # an error said (a read error, a cut-off file).
        said = b""
        if proc.returncode:
            with contextlib.suppress(OSError):
                said = (await asyncio.to_thread(log_path.read_bytes))[-2048:].strip()
        if said:
            log.warning("subtitle extraction failed", extra={"path": path.name, "code": proc.returncode,
                                                             "error": said.decode("utf-8", "replace")[-300:]})
            raise transcode.TranscodeUnavailable("These subtitles couldn’t be read from this file")
        stored = []
        for n in numbers:
            with contextlib.suppress(OSError):
                body = await asyncio.to_thread((work / f"{n}.vtt").read_bytes)
                if body.lstrip(b"\xef\xbb\xbf").startswith(b"WEBVTT") and len(body) <= MAX_VTT_BYTES:
                    await asyncio.to_thread(_store, cache_root / _cache_name(path, st, f"e{n}"), body)
                    stored.append(n)
        if len(stored) < len(numbers):
            raise transcode.TranscodeUnavailable("These subtitles couldn’t be read from this file")
    finally:
        await asyncio.to_thread(shutil.rmtree, work, True)


def _low_priority() -> list[str]:
    prefix: list[str] = []
    if nice := shutil.which("nice"):
        prefix += [nice, "-n", "19"]
    if ionice := shutil.which("ionice"):
        prefix += [ionice, "-c", "2", "-n", "7"]
    return prefix


# ``nice``/``ionice`` for reads nobody is waiting on (the whole track, a window read ahead), looked up once. Best
# effort at the lowest level, as for health checks: the idle class can starve a read for good on a busy disk. On the
# ntfs-3g library mount the FUSE daemon does the disk reads, so this mostly yields the CPU.
_BACKGROUND = _low_priority()


def _background() -> list[str]:
    return list(_BACKGROUND)


def _work_dir(path: Path, st: Any, cache_root: Path) -> Path:
    return cache_root / f".extract-{_cache_name(path, st, 'all')[:16]}"


# Day 31 (the fuzzer, docs/FUZZING.md): at most 9 digits of hours; a 4,400-digit one raised out of ``_blocks``.
_STAMP = re.compile(rb"^(?:(\d{1,9}):)?(\d{1,2}):(\d{2})[.,](\d{3})[ \t]+-->", re.M)


def _blocks(body: bytes, whole: bool) -> list[tuple[float, bytes]]:
    """The cue blocks of WebVTT text as (start in seconds, block). A last block that no blank line has ended yet may
    be half-written and is left out, unless the text is ``whole``."""
    body = body.lstrip(b"\xef\xbb\xbf").replace(b"\r\n", b"\n")
    if not body.startswith(b"WEBVTT"):
        return []
    parts = body.split(b"\n\n")
    out: list[tuple[float, bytes]] = []
    for part in parts[1:] if whole else parts[1:-1]:  # parts[0] is the header
        block = part.strip(b"\n")
        if found := _STAMP.search(block):
            hours, minutes, seconds, millis = (int(v or 0) for v in found.groups())
            out.append((hours * 3600 + minutes * 60 + seconds + millis / 1000, block))
    return out


def _compose(blocks: list[tuple[float, bytes]], covers: list[tuple[float, float]], notes: list[str] | None = None,
             ) -> bytes:
    """A partial answer: the mark, any ``notes`` (FAILED_NOTE, WINDOWS_ONLY_NOTE), one ``NOTE clearstream-covers FROM
    TO`` per span whose cues are all included (a line still on screen at FROM included), and the cues in time order,
    each once."""
    said = b"".join(f"{note}\n\n".encode() for note in notes or [])
    said += b"".join(f"{COVERS_NOTE} {low:.3f} {high:.3f}\n\n".encode() for low, high in covers)
    seen: set[bytes] = set()
    cues = []
    for _start, block in sorted(blocks, key=lambda item: item[0]):
        if block not in seen:
            seen.add(block)
            cues.append(block + b"\n\n")
    return b"WEBVTT\n\n" + PARTIAL_NOTE + b"\n\n" + said + b"".join(cues)


def _partial_blocks(path: Path, st: Any, cache_root: Path, number: int) -> list[tuple[float, bytes]]:
    """The whole cues of track ``number`` that a running whole-track read has written so far."""
    try:
        body = (_work_dir(path, st, cache_root) / f"{number}.vtt").read_bytes()[:MAX_VTT_BYTES]
    except OSError:
        return []
    return _blocks(body, whole=False)


def _partial(path: Path, st: Any, cache_root: Path, number: int) -> bytes:
    """The cues of track ``number`` written so far by a running extraction, cut after the last whole cue and
    marked as partial. Only the header and the mark when nothing usable is written yet."""
    return _compose(_partial_blocks(path, st, cache_root, number), [])


_gates: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Semaphore]] = {}


def _gate(name: str, size: int) -> asyncio.Semaphore:
    """A limit per event loop, like _slots()."""
    loop = asyncio.get_running_loop()
    known = _gates.get(name)
    if known is None or known[0] is not loop:
        known = _gates[name] = (loop, asyncio.Semaphore(size))
    return known[1]


_started_by: dict[str, set[str]] = {}  # account -> whole-file reads it started that have not finished


async def _whole_read(exe: str, path: Path, st: Any, cache_root: Path, embedded: list[int]) -> None:
    async with _gate("whole", WHOLE_READS):  # waiting here counts as in flight: requests join it meanwhile
        await _extract_all(exe, path, st, cache_root, embedded)


def _extraction(exe: str, path: Path, st: Any, cache_root: Path, embedded: list[int],
                owner: str | None = None) -> asyncio.Task[None]:
    """The whole-file read of ``path``'s embedded text tracks: the one in flight, or a new one. ``owner`` (the account
    asking; None for the server's own warm) may have WHOLE_PER_ACCOUNT new ones unfinished, else Busy is raised."""
    key = _cache_name(path, st, "all")
    task = _inflight.get(key)
    if task is None:  # concurrent requests share one read of the file
        mine = _started_by.setdefault(owner, set()) if owner is not None else None
        if mine is not None and len(mine) >= WHOLE_PER_ACCOUNT:
            raise Busy()
        task = asyncio.ensure_future(_whole_read(exe, path, st, cache_root, embedded))
        _inflight[key] = task
        if mine is not None:
            mine.add(key)

        def finished(done: asyncio.Task[None]) -> None:
            _inflight.pop(key, None)
            if mine is not None:
                mine.discard(key)
                if not mine:
                    _started_by.pop(owner, None)  # type: ignore[arg-type]  # owner is set when mine is
            if done.cancelled():
                return
            if done.exception() is not None:  # too slow, unreadable, or ffmpeg could not start
                if len(_failed) > 256:
                    _failed.clear()
                    _failures.clear()
                # Windows go on answering; no new whole read soon, and each failure waits longer.
                wait = FAILED_TTL * FAILED_BACKOFF ** _failures.get(key, 0)
                _failures[key] = _failures.get(key, 0) + 1
                _failed[key] = time.monotonic() + min(FAILED_MAX, wait)
            else:
                _failures.pop(key, None)

        task.add_done_callback(finished)
    return task


async def warm(path: Path, cache_root: Path, *, state: Any = None) -> None:
    """Extract every embedded text track of ``path`` now (a finished download, a new import), so its first
    play shows subtitles at once. Defers while ``health.busy`` is active so live playback owns the disk."""
    exe = shutil.which("ffmpeg")
    if exe is None:
        return
    if await asyncio.to_thread(health.busy, state):
        return
    st = await asyncio.to_thread(path.stat)
    embedded = await _embedded(path, st)
    cached = [await asyncio.to_thread((cache_root / _cache_name(path, st, f"e{n}")).exists) for n in embedded]
    if embedded and not all(cached):
        if await asyncio.to_thread(health.busy, state):
            return
        with contextlib.suppress(transcode.TranscodeUnavailable):
            await asyncio.shield(_extraction(exe, path, st, cache_root, embedded))


_track_memo: dict[tuple[str, int, int], list[int]] = {}
_embedded_inflight: dict[tuple[str, int, int], tuple[asyncio.Task[list[int]], set[tuple[_ChoiceLock, int]]]] = {}


Stored = Callable[[], tuple[tuple[int, float], list[dict[str, Any]] | None]]


async def _probe_embedded(path: Path) -> list[int]:
    """Run the embedded-track ffprobe in a standalone task so one caller's cancellation never breaks waiters."""
    async with _gate("probe", PROBE_RUNS):
        return [int(t["id"][1:]) for t in await jobs.probe(tracks, path) if t["id"][0] == "e"]


async def _embedded(path: Path, st: Any, stored: Stored | None = None, *,
                    choice_lock: _ChoiceLock | None = None,
                    release: Callable[[], None] | None = None,
                    reacquire: Callable[[], Awaitable[None]] | None = None) -> list[int]:
    """The embedded text tracks' numbers. Remembered per file version: the player asks for a cold track several
    times (a window, then the rest), and each ffprobe of a cold file can take seconds on the library disk.

    ``stored`` (blocking, run in a thread on a miss only) gives the indexed stamp and the subtitle streams the playback
    probe kept for it, which answer without ffprobe when the file is that version (round 4).
    ``release``/``reacquire`` let callers drop ``_choosing_lock`` across an uncached ffprobe (up to 35 s) without
    breaking arrival order for concurrent callers waiting on the same file."""
    memo_key = (str(path), st.st_size, st.st_mtime_ns)
    found = _track_memo.get(memo_key)
    if found is None and stored is not None:
        stamp, streams = await asyncio.to_thread(stored)
        # A download's tracks are in its header, which its later pieces never change (day 20): any stored stamp holds.
        if streams is not None and (_same_version(st, stamp) or isinstance(st, _Growing)):
            found = [int(t["id"][1:]) for t in _embedded_tracks(streams)[0]]
            _remember_embedded(path, st, found)
    if found is not None:
        if choice_lock is not None and choice_lock.reacquiring > 0 and release is not None and reacquire is not None:
            release()
            await asyncio.sleep(0)
            await reacquire()
        return found
    loop = asyncio.get_running_loop()
    entry = _embedded_inflight.get(memo_key)
    if entry is None or entry[0].done() or entry[0].get_loop() is not loop:
        task = loop.create_task(_probe_embedded(path))
        waiters: set[tuple[_ChoiceLock, int]] = set()
        _embedded_inflight[memo_key] = (task, waiters)

        def _done(finished: asyncio.Task[list[int]], key: tuple[str, int, int] = memo_key,
                  pending_waiters: set[tuple[_ChoiceLock, int]] = waiters) -> None:
            if (_embedded_inflight.get(key) or (None,))[0] is finished:
                _embedded_inflight.pop(key, None)
            if not finished.cancelled() and finished.exception() is None:
                _remember_embedded(path, st, finished.result())
            for lock_item, _tid in list(pending_waiters):
                lock_item.probing = max(0, lock_item.probing - 1)
                lock_item.reacquiring += 1
            pending_waiters.clear()

        task.add_done_callback(_done)
    else:
        task, waiters = entry
    waiter_key = (choice_lock, id(asyncio.current_task())) if choice_lock is not None else None
    if waiter_key is not None:
        waiters.add(waiter_key)
        waiter_key[0].probing += 1
    if release is not None:
        release()
    try:
        found = await asyncio.shield(task)
    except BaseException:
        if waiter_key is not None:
            if waiter_key in waiters:
                waiters.discard(waiter_key)
                waiter_key[0].probing = max(0, waiter_key[0].probing - 1)
            else:
                waiter_key[0].reacquiring = max(0, waiter_key[0].reacquiring - 1)
        raise
    if reacquire is not None:
        try:
            await reacquire()
        finally:
            if waiter_key is not None:
                waiter_key[0].reacquiring = max(0, waiter_key[0].reacquiring - 1)
    elif waiter_key is not None:
        waiter_key[0].reacquiring = max(0, waiter_key[0].reacquiring - 1)
    return found


def _remember_embedded(path: Path, st: Any, numbers: list[int]) -> None:
    if len(_track_memo) > 256:
        _track_memo.clear()
    _track_memo[(str(path), st.st_size, st.st_mtime_ns)] = numbers


# ----- windowed reads ("Instant subtitles")


@dataclass(eq=False)
class _Window:
    """One windowed read of a track: its cues from ``start`` to ``end``, in seconds on the whole track's clock.

    One ffmpeg run reads the stretch once for every embedded text track (round 5): the track asked for is this
    window, the others are ``siblings`` (a window each, kept in their own track's list), so a switch of language
    near the playhead finds its cues read already. ``group`` is every window of that run."""

    start: float
    end: float
    raw: bytearray = field(default_factory=bytearray)
    read_to: float = 0.0  # how far into the film the read has got
    done: bool = False
    failed: bool = False
    finished: float = 0.0
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Future[None] | None = None
    siblings: dict[int, _Window] = field(default_factory=dict)
    group: list[_Window] = field(default_factory=list)
    full: bool = False  # more than MAX_VTT_BYTES came: the rest is dropped and the window counts as failed
    forgotten: bool = False  # out of its track's list: nobody can ask for it any more
    alone: bool = False  # the run with the other tracks failed as a whole: ask again, this track is read by itself
    file: str = ""  # the file version's key, for _alone
    cut: bool = False  # its read through the gate ended at the download's edge: ``end`` is where (day 21)
    moved: float = field(default_factory=time.monotonic)  # when its read last brought a cue or a progress line
    ending: bool = False  # ffmpeg said its last progress line: the run ends now
    reach: Reach | None = None  # day 22: how far the download reaches now, in seconds (None: not known)
    stopped: bool = False  # day 22, edge truth: its read stopped at the reach; its last cue is whole (until more comes)

    def __post_init__(self) -> None:
        self.read_to = self.start
        self.group = self.group or [self]

    def take(self, chunk: bytes) -> None:
        if self.full or len(self.raw) + len(chunk) > MAX_VTT_BYTES:
            self.full = True  # still drained, so one long track never stalls the others' pipes
            return
        self.raw += chunk
        self.stopped = False
        self.notify()

    def notify(self) -> None:
        self.moved = time.monotonic()
        self.changed.set()
        self.changed = asyncio.Event()

    def blocks(self) -> list[tuple[float, bytes]]:
        # ffmpeg ends a cue with one newline and puts the blank line before the next: while the read goes on, the
        # last block may still be growing (each cue is flushed whole, so once the read is over it is complete; day 22,
        # edge truth: so too once it stopped at the download's edge, ``stopped``).
        return _blocks(bytes(self.raw), whole=(self.done and not self.failed) or self.stopped)

    def span(self, blocks: list[tuple[float, bytes]]) -> tuple[float, float]:
        """The times whose cues this window holds. From WINDOW_LEAD after its start (a line that began before the
        start is missing); while it reads, to a little short of how far it has got."""
        low = 0.0 if self.start <= 0 else self.start + WINDOW_LEAD
        if self.full or (self.failed and not self.raw):
            return low, low  # this track's output failed: nothing here is known
        high = self.end if self.done and not self.failed else max(self.read_to - 2.0, blocks[-1][0] if blocks else 0.0)
        return low, min(self.end, max(low, high))

    def near_reach(self, read_to: float) -> bool:
        """Day 22, edge truth (U22-2; docs/STREAMING.md "Day 22: edge truth"): the read has got within EDGE_ROOM of how
        far the download reaches (``reach``): a read stopped there is at the download's edge (the run's cut says so
        too, once ffmpeg's read timeouts end it). False while the reach isn't known."""
        try:
            edge = self.reach() if self.reach is not None else None
        except Exception:  # noqa: BLE001 - not known: the day-21 wait for the cut
            return False
        return edge is not None and read_to >= edge - max(EDGE_ROOM, EDGE_ROOM_SHARE * edge)


_windows: OrderedDict[str, list[_Window]] = OrderedDict()  # per track, most recently asked last
_window_tasks: set[asyncio.Task[None]] = set()
_window_slots: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None


def _slots() -> asyncio.Semaphore:
    """One limit per event loop (the app has one; tests start a new loop each time)."""
    global _window_slots
    loop = asyncio.get_running_loop()
    if _window_slots is None or _window_slots[0] is not loop:
        _window_slots = (loop, asyncio.Semaphore(WINDOW_READS))
    return _window_slots[1]


class _ChoiceLock:
    """Wrapper around asyncio.Lock tracking callers probing off-lock or reacquiring after ``_embedded()``."""

    __slots__ = ("_lock", "probing", "reacquiring")

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self.reacquiring = 0
        self.probing = 0

    def locked(self) -> bool:
        return self._lock.locked()

    def idle(self) -> bool:
        return not self._lock.locked() and self.reacquiring == 0 and self.probing == 0

    async def acquire(self) -> bool:
        return await self._lock.acquire()

    def release(self) -> None:
        self._lock.release()


_choosing: tuple[asyncio.AbstractEventLoop, dict[str, _ChoiceLock]] | None = None


def _choosing_lock(key: str) -> _ChoiceLock:
    """Per file and event loop: requests pick (or start) their window in the order they arrived. The partial-file
    read before the pick runs in a thread, and threads finish in any order, so without this a later request at 1210 s
    could start its window first and one at 1200 s would start a second read of the film just behind it."""
    global _choosing
    loop = asyncio.get_running_loop()
    if _choosing is None or _choosing[0] is not loop:
        _choosing = (loop, {})
    locks = _choosing[1]
    if key not in locks:
        if len(locks) > MAX_WINDOW_TRACKS * 4:
            for old in [k for k, lock in locks.items() if lock.idle()]:
                del locks[old]
        locks[key] = _ChoiceLock()
    return locks[key]


def _forget(windows: list[_Window]) -> None:
    """Stop the reads of windows nobody can ask for any more (their ffmpeg is killed by _read_window's cleanup). A
    read shared with other tracks goes on while any of its windows is still in its track's list."""
    for window in windows:
        window.forgotten = True
        task = window.task
        if (task is not None and not task.done() and not task.get_loop().is_closed()
                and all(other.forgotten for other in window.group)):
            task.cancel()
_failed: dict[str, float] = {}  # whole-track reads that failed -> when they may be tried again
_failures: dict[str, int] = {}  # whole-track reads that failed -> how many times in a row
# Files (per version) whose window read of every text track at once failed as a whole (one track ffmpeg cannot write
# stops the run): their windows read the asked track only, as before round 5.
_alone: set[str] = set()


def _settle(windows: list[_Window], failed: bool = True) -> None:
    for window in windows:
        if not window.done:
            window.failed, window.done, window.finished = window.failed or failed, True, time.monotonic()
            window.notify()


async def _read_window(exe: str, path: Path | str, number: int, window: _Window, low: bool) -> None:
    """Seek to ``window.start``, read ``window.end - window.start`` seconds of the film and keep the cues of track
    ``number`` (and of every sibling's track) as they come. ffmpeg counts a seeked input from the seek point;
    ``-output_ts_offset`` puts the cues back on the whole track's clock (the same times the whole-track read gives,
    whatever the file's start time). The copied video goes nowhere: it only makes ``-progress`` say how far the read
    has got, also where nobody speaks, and the read stops there (a subtitle output alone would read on to the next
    line, minutes away on a forced track).

    A run with siblings that fails as a whole is read again for ``number`` alone: the other tracks' windows are
    marked ``alone``, so their asks start their own reads instead of saying the track cannot be read.

    ``path`` may be the partial-file gate's URL of a file still downloading (day 20, ``vtt``'s ``source``)."""
    try:
        async with _slots():
            if await _read_window_now(exe, path, number, window, low) is False:
                if len(_alone) > 256:
                    _alone.clear()
                _alone.add(window.file)
                siblings = list(window.siblings.values())
                window.siblings, window.group = {}, [window]
                for sibling in siblings:
                    sibling.alone, sibling.group = True, [sibling]
                _settle(siblings)
                window.raw.clear()
                window.read_to, window.full, window.failed = window.start, False, False
                await _read_window_now(exe, path, number, window, low)
    finally:
        _settle(window.group)  # cancelled while waiting for a slot, or a stand-in that left one unsettled


async def _read_window_now(exe: str, path: Path | str, number: int, window: _Window, low: bool) -> bool:
    """One ffmpeg run over the window: track ``number`` to stdout, each sibling's track to a pipe of its own. False
    when a run with siblings failed as a whole (nothing settled then: :func:`_read_window` reads again alone)."""
    span = f"{window.end - window.start:.3f}"
    offset = f"{window.start:.3f}"
    seek = ["-ss", offset] if window.start > 0 else []
    group = [window, *window.siblings.values()]

    def output(n: int, target: str) -> list[str]:
        return ["-map", f"0:s:{n}", "-t", span, "-output_ts_offset", offset, "-flush_packets", "1", "-f", "webvtt",
                target]

    pipes = {n: os.pipe() for n in window.siblings}
    files = [os.fdopen(r, "rb", buffering=0) for r, _w in pipes.values()]
    try:
        # The gate's URL (a download, day 20) gets transcode's whitelist for it: http to loopback, video demuxers only.
        protocols = LOCAL_ONLY if isinstance(path, Path) else tuple(transcode.input_protocols(path))
        # Day 21: a read the gate holds at the download's edge ends after EDGE_READ_TIMEOUT (microseconds here).
        edge = [] if isinstance(path, Path) else ["-rw_timeout", str(int(EDGE_READ_TIMEOUT * 1e6))]
        args = [*(_background() if low else []), exe, "-v", "error", "-nostdin", "-nostats", "-progress", "pipe:2",
                "-stats_period", "0.2", *protocols, *edge, *seek, "-i", str(path), *output(number, "pipe:1"),
                *(arg for n, (_r, w) in pipes.items() for arg in output(n, f"pipe:{w}")),
                "-map", "0:v:0?", "-c", "copy", "-t", span, "-f", "null", "-"]
        proc = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                    pass_fds=[w for _r, w in pipes.values()])
    except BaseException:
        for file in files:
            file.close()
        raise
    finally:
        for _r, w in pipes.values():
            os.close(w)  # the child holds its own copies: the pipes end when it does
    assert proc.stdout is not None and proc.stderr is not None
    stdout, stderr = proc.stdout, proc.stderr
    loop = asyncio.get_running_loop()

    async def cues() -> None:
        while chunk := await stdout.read(65536):
            window.take(chunk)

    async def side(sibling: _Window, file: Any) -> None:
        reader = asyncio.StreamReader()
        transport, _protocol = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), file)
        try:
            while chunk := await reader.read(65536):
                sibling.take(chunk)
        finally:
            transport.close()

    # ffmpeg's error lines other than its read timeout's (review fix 3: a gate that failed is not the download's edge)
    errors: list[bytes] = []

    async def progress() -> None:
        while line := await stderr.readline():
            if not re.match(rb"\w+=", line):
                if len(errors) < 8 and not re.search(rb"Connection timed out|Last message repeated", line):
                    errors.append(line.strip())
            elif line.startswith(b"out_time_us="):
                with contextlib.suppress(ValueError):
                    read_to = max(window.read_to, min(window.end, window.start + int(line[12:]) / 1e6))
                    for each in group:
                        each.read_to = read_to
                        each.notify()
                if window.read_to >= window.end:
                    return
            elif line.startswith(b"progress=end"):  # its last line: the run is ending (day 21, ``_around``'s wait)
                for each in group:
                    each.ending = True

    reading = asyncio.ensure_future(asyncio.gather(
        cues(), *(side(sibling, file) for sibling, file in zip(window.siblings.values(), files, strict=True))))
    watching = asyncio.ensure_future(progress())
    proc_wait = asyncio.create_task(proc.wait())
    killed = whole_failure = False
    try:
        finished, pending = await asyncio.wait({reading, watching}, timeout=WINDOW_TIMEOUT,
                                               return_when=asyncio.FIRST_COMPLETED)
        if not finished:
            for each in group:
                each.failed = True
        else:
            # Drain cleanly without cancelling pending tasks so ffmpeg can flush final cues and exit before SIGKILL.
            await asyncio.wait({*pending, proc_wait}, timeout=WINDOW_DRAIN)
    finally:
        if proc.returncode is None:
            killed = True
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        for drain_task, limit in ((reading, 2.0), (watching, 1.0)):
            if not drain_task.done():
                await asyncio.wait({drain_task}, timeout=limit)
                if not drain_task.done():
                    drain_task.cancel()
            with contextlib.suppress(BaseException):
                await drain_task
        for file in files:
            with contextlib.suppress(OSError):
                file.close()
        if not proc_wait.done():
            await proc_wait
        else:
            with contextlib.suppress(BaseException):
                await proc_wait
        # ffmpeg could not open, seek or read this file. (Python 3.10's child watcher can report 255 for a run that
        # ended well and fast, so a run that wrote its header counts as read.) A run with siblings that read nothing
        # at all (no cue, no progress) failed as a whole: one track ffmpeg cannot write stops every output. Judged by
        # how it ended, not by whether it was still running here: its pipes close before it is reaped.
        if proc.returncode and not (killed and proc.returncode == -signal.SIGKILL):
            whole_failure = bool(window.siblings) and window.read_to <= window.start and not any(
                each.blocks() for each in group)
            for each in group:
                each.failed = each.failed or (not each.raw and not whole_failure)
        if not whole_failure:
            for each in group:
                # A track that got nothing at all, not even its header, while another one did: its output failed.
                each.failed = each.failed or each.full or (not each.raw and any(other.raw for other in group))
            # Ended by itself (not our kill: a timeout, a forgotten window), having read (Python 3.10's 255: above).
            ended = proc.returncode != -signal.SIGKILL and (not proc.returncode or any(each.raw for each in group))
            if not isinstance(path, Path) and ended and not window.failed and window.read_to < window.end - 0.5:
                # Day 21: a read through the gate that ended short of its window stopped at the download's edge (no
                # byte for EDGE_READ_TIMEOUT). Every cue up to there is out, its last one whole: cut the window there.
                last = [found[-1][0] for each in group if (found := _blocks(bytes(each.raw), whole=True))]
                reached = max([window.read_to, *last])
                # Day 21 review fix 3 (docs/STREAMING.md "Day 21: review fixes"): only a stop by the read timeout is
                # the edge (the gate waiting for a missing piece; ffmpeg says "Connection timed out", or nothing). A
                # run that stopped for another reason ("Stream ends prematurely" and "Input/output error": the gate
                # failed mid-read; an HTTP error) is not: its window ends where the read got to, with no edge said,
                # and the next ask past it reads again.
                # Day 22 (EDGE_ROOM): nor is a stop well short of how far the download reaches (a disk stall).
                edge = None
                if window.reach is not None:
                    try:
                        edge = window.reach()
                    except Exception:  # noqa: BLE001 - not known is the day-21 rule, never a failed answer
                        edge = None
                stalled = edge is not None and reached < edge - max(EDGE_ROOM, EDGE_ROOM_SHARE * edge)
                for each in group:
                    each.end, each.cut = max(each.start, min(each.end, reached)), not errors and not stalled
                if errors:
                    log.info("subtitle window read through the gate stopped early", extra={
                        "at": round(reached, 1), "error": errors[0].decode("utf-8", "replace")[:200]})
                elif stalled:
                    log.info("subtitle window read through the gate stalled before the download's edge", extra={
                        "at": round(reached, 1), "playable": round(edge, 1)})
            _settle(group, failed=False)
    return not whole_failure


def _window_for(exe: str, path: Path, st: Any, number: int, at: float, low: bool, others: list[int] | None = None,
                source: str | None = None, reach: Reach | None = None) -> _Window:
    """The window holding ``at`` that is read (or being read) already, else a new one starting WINDOW_LEAD before
    it. Concurrent and nearby requests share one read. ``others``: the file's other text tracks, read
    in the same run (round 5: a switch of language near the playhead then needs no read of its own). ``source``: a
    new window reads the download through the partial-file gate (day 20), which waits for a missing piece. ``reach``
    (day 22): how far that download reaches, for the cut (EDGE_ROOM)."""
    key = _cache_name(path, st, f"e{number}")
    held = _windows.pop(key, [])
    _windows[key] = held
    for window in reversed(held):
        if window.alone:
            continue  # its shared run failed: this track is read by itself now
        if window.failed and time.monotonic() - window.finished < 15:
            return window  # a file this read fails on is not read again at once
        low_bound = 0.0 if window.start <= 0 else window.start + WINDOW_LEAD
        if not window.failed and low_bound <= at and at + WINDOW_READY <= window.end:
            return window
        if (window.cut and low_bound <= at < window.end - 1.0
                and time.monotonic() - window.finished < EDGE_AGAIN):
            return window  # day 21: cut at the download's edge just now; nothing past it is readable yet
    start = max(0.0, at - WINDOW_LEAD)
    window = _Window(start, start + WINDOW_SECONDS, file=_cache_name(path, st, "all"), reach=reach)
    if window.file not in _alone:
        for n in [n for n in others or [] if n != number][:WINDOW_TRACKS - 1]:
            sibling = window.siblings[n] = _Window(start, start + WINDOW_SECONDS, group=window.group,
                                                   file=window.file)
            window.group.append(sibling)
    for n, each in [*window.siblings.items(), (number, window)]:  # the asked track last: the most recently asked
        kept = _windows.pop(_cache_name(path, st, f"e{n}"), [])
        _windows[_cache_name(path, st, f"e{n}")] = kept
        kept.append(each)
        _forget(kept[:-MAX_WINDOWS])
        del kept[:-MAX_WINDOWS]
    while len(_windows) > MAX_WINDOW_TRACKS:
        _forget(_windows.popitem(last=False)[1])
    task = asyncio.ensure_future(_read_window(exe, source or path, number, window, low))
    for each in window.group:
        each.task = task
    _window_tasks.add(task)  # a strong reference until it ends

    task.add_done_callback(lambda done: (_window_tasks.discard(done), done.cancelled() or done.exception()))
    return window


async def _around(exe: str, path: Path, st: Any, cache_root: Path, embedded: list[int], number: int, at: float,
                  ahead: bool, chosen: Callable[[], None] = lambda: None, owner: str | None = None,
                  source: str | None = None, reach: Reach | None = None) -> bytes:
    """The cues around ``at`` within about WINDOW_WAIT seconds, with every other cue already read, as a partial
    answer; the whole track once it is cached. ``ahead`` (the player warming a likely track) reads the window only,
    at low priority, and never starts the whole-track read. ``owner``: see :func:`_extraction`; past its limit the
    windows go on answering and the whole read starts on a later ask.

    ``source`` (day 20, a file still downloading: see :func:`vtt`): windows only, read through the gate. No whole-track
    read starts: it would read the whole download off the film drive, again for every new mtime, and keep a track cut
    off at the first missing piece as whole."""
    whole_read = source is None
    so_far = await asyncio.to_thread(_partial_blocks, path, st, cache_root, number) if whole_read else []
    if so_far and so_far[-1][0] >= at + WINDOW_READY:
        # The whole-track read has passed this place already: no window needed.
        snaps = _window_snapshots(path, st, number)
        chosen()
        return await asyncio.to_thread(_compose_held, snaps, so_far, [(0.0, so_far[-1][0])], None)
    # Every text track of the file is read in the same run, also one cached already (it costs a pipe, not a read of
    # the film; checking the cache would cost a stat per track per ask on the library disk, where the cache lives).
    window = _window_for(exe, path, st, number, at, low=ahead, others=embedded, source=source, reach=reach)
    chosen()  # the next request for this file may pick now: it will find this window
    loop = asyncio.get_running_loop()
    begun = loop.time()
    stopped_at: float | None = None  # day 22, edge truth: where a read stopped at the download's reach (left())

    def left() -> float:
        nonlocal stopped_at
        """How much longer to wait: until the window has read WINDOW_READY past the playhead, for at most WINDOW_WAIT
        once the playhead itself is held (``span``), WINDOW_FIRST while it is not."""
        read_to = window.read_to
        if source is not None and (found := window.blocks()):
            # Day 20: through the gate, ffmpeg's progress line can stay at the window's start while its read waits at
            # the download's edge, the cues before the edge already out (4.0 s per ask in the sandbox): its last cue
            # says how far it got too.
            read_to = max(read_to, found[-1][0])
        if window.done or read_to >= at + WINDOW_READY:
            return 0.0
        cap = WINDOW_WAIT if read_to - 2.0 > at else WINDOW_FIRST
        if source is not None and (window.ending or time.monotonic() - window.moved > EDGE_STALLED):
            # Day 21: a read through the gate that has stopped is at the download's edge and ends there within about
            # 2 * EDGE_READ_TIMEOUT: wait for that (up to WINDOW_FIRST), so the answer holds its last line and says so.
            # Day 22, edge truth (U22-2): stopped past the playhead within EDGE_ROOM of how far the download reaches,
            # it is that edge already: the answer goes now, saying so where the read got to. Every fresh ask near a
            # growing edge waited out ffmpeg's two read timeouts (1.8-2.75 s in the sandbox, 1.85 s in the test),
            # under "Loading English subtitles…", and a line just past the playhead came too late to be seen.
            # A stop, not the run's end (`ending`: its cut comes at once). Each cue is flushed whole, so the last one
            # out counts (``stopped``), and how far it got is the later of its progress and that cue.
            if not window.ending and window.reach is not None:
                found = _blocks(bytes(window.raw), whole=True)
                reached = max(read_to, found[-1][0] if found else 0.0)
                if reached > at and window.near_reach(reached):
                    window.stopped, stopped_at = True, reached
                    return 0.0
            cap = WINDOW_FIRST
        return begun + cap - loop.time()

    while (wait := left()) > 0 or window.alone:
        if window.alone:  # the run shared with another track failed as a whole: this track is read by itself now
            window = _window_for(exe, path, st, number, at, low=ahead, source=source, reach=reach)
            continue
        if source is not None and window.reach is not None and not window.ending:
            # Day 22, edge truth: look again once the read has been still for EDGE_STALLED (left(): its stop).
            wait = min(wait, max(0.05, window.moved + EDGE_STALLED + 0.05 - time.monotonic()))
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(window.changed.wait(), wait)
    whole = _cache_name(path, st, "all")
    if not ahead and whole_read:
        # The rest of the track fills in behind the window (one read of the file for everyone, then cached). It
        # starts once the window is read: two reads at different places of a spinning disk slow both, and playback.
        # Defer full-file extraction while live playback is active (``health.busy()``) so spinning disks serve Play.
        def start_whole(_done: object = None) -> None:
            if health.busy(None):
                return
            if _failed.get(whole, 0.0) < time.monotonic():  # asked when it starts: it may have failed meanwhile
                with contextlib.suppress(Busy):  # this account has WHOLE_PER_ACCOUNT reads going already
                    _extraction(exe, path, st, cache_root, embedded, owner)  # joins in flight, if any

        if not window.done and window.task is not None:
            window.task.add_done_callback(start_whole)
        else:
            start_whole()
    so_far = await asyncio.to_thread(_partial_blocks, path, st, cache_root, number) if whole_read else []
    extra_covers = [(0.0, so_far[-1][0])] if so_far else []
    snaps = _window_snapshots(path, st, number)
    notes: list[str] = []
    if _failed.get(whole, 0.0) >= time.monotonic():
        notes.append(WINDOWS_ONLY_NOTE)
    if window.cut:
        notes.append(f"{EDGE_NOTE} {window.end:.3f}")  # day 21: the player says nothing there, and asks as it plays
    elif stopped_at is not None and not window.done:
        notes.append(f"{EDGE_NOTE} {stopped_at:.3f}")  # day 22, edge truth: the run's own cut follows (window.cut)
    return await asyncio.to_thread(
        _compose_held, snaps, so_far, extra_covers, notes,
        failed_at=at if window.done and window.failed else None,
    )


def _window_snapshots(path: Path, st: Any, number: int
                      ) -> list[tuple[bytes, bool, bool, bool, bool, float, float, float]]:
    return [
        (bytes(w.raw), w.done, w.failed, w.stopped, w.full, w.start, w.read_to, w.end)
        for w in _windows.get(_cache_name(path, st, f"e{number}"), [])
    ]


def _compose_held(snaps: list[tuple[bytes, bool, bool, bool, bool, float, float, float]],
                  so_far: list[tuple[float, bytes]],
                  extra_covers: list[tuple[float, float]], notes: list[str] | None, *,
                  failed_at: float | None = None) -> bytes:
    """Off-loop cue parsing and composition for ``_around`` so multi-MB WebVTT regex scans never stall the loop."""
    blocks: list[tuple[float, bytes]] = []
    covers: list[tuple[float, float]] = []
    for raw, done, failed, stopped, full, start, read_to, end in snaps:
        found = _blocks(raw, whole=(done and not failed) or stopped)
        blocks += found
        low = 0.0 if start <= 0 else start + WINDOW_LEAD
        if full or (failed and not raw):
            high = low
        else:
            raw_high = end if done and not failed else max(read_to - 2.0, found[-1][0] if found else 0.0)
            high = min(end, max(low, raw_high))
        if high > low:
            covers.append((low, high))
    if so_far:
        blocks += so_far
        covers += extra_covers
    out_notes = list(notes or [])
    if failed_at is not None and not any(low <= failed_at < high for low, high in covers):
        out_notes.insert(0, f"{FAILED_NOTE} {WINDOW_FAILED}")
    return _compose(blocks, covers, out_notes)


def _held(path: Path, st: Any, number: int) -> tuple[list[tuple[float, bytes]], list[tuple[float, float]]]:
    """Every cue the windows of a track hold, and the spans they cover."""
    blocks: list[tuple[float, bytes]] = []
    covers: list[tuple[float, float]] = []
    for window in _windows.get(_cache_name(path, st, f"e{number}"), []):
        found = window.blocks()
        blocks += found
        low, high = window.span(found)
        if high > low:
            covers.append((low, high))
    return blocks, covers


PIPE_DRAIN_SECONDS = 2.0  # a dead child's pipe holds at most its last ~64 KiB: read away in milliseconds


async def _end_pipe(proc: asyncio.subprocess.Process) -> None:
    """Day 7 (docs/PERFORMANCE.md "Day 7: sign-in during a disk stall", item 2): a child stopped at the size cap or
    the timeout left its stdout paused with the buffer full, so the pipe never saw its end and the transport never
    closed. It held the pipe's descriptor until garbage collection, and raised "Event loop is closed" when that came
    after the loop (tests). Read what is left, discarding it: the child is dead, so the end comes at once and the
    transport closes here, inside the loop. A pipe something else still holds open is closed after the drain time."""
    stdout = proc.stdout
    if stdout is None:
        return

    async def drain() -> None:
        while await stdout.read(65536):
            pass

    try:
        await asyncio.wait_for(drain(), PIPE_DRAIN_SECONDS)
    except asyncio.TimeoutError:
        transport = getattr(proc, "_transport", None)  # asyncio's Process has no public close
        if transport is not None:
            transport.close()


async def _convert(args: list[str]) -> bytes:
    proc = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    chunks: list[bytes] = []

    async def read() -> bool:
        # Read as it comes and stop past MAX_VTT_BYTES: communicate() held all of ffmpeg's output in memory before
        # the size was looked at (pentest PT-4).
        size = 0
        assert proc.stdout is not None  # PIPE above
        while chunk := await proc.stdout.read(65536):
            size += len(chunk)
            if size > MAX_VTT_BYTES:
                return False
            chunks.append(chunk)
        await proc.wait()
        return True

    try:
        whole = await asyncio.wait_for(read(), EXTRACT_TIMEOUT)
    finally:
        # Day 7 review: kill, end the pipe, then wait. On Python 3.12 wait() also waits for the pipes to close, so a
        # wait before _end_pipe sat until whatever the child started (still holding the pipe) exited.
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        await _end_pipe(proc)
        if proc.returncode is None:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(proc.wait(), PIPE_DRAIN_SECONDS)  # the pipe is closed: the exit comes at once
    if not whole:
        raise transcode.TranscodeUnavailable("These subtitles are too large")
    out = b"".join(chunks)
    if proc.returncode or not out.lstrip(b"\xef\xbb\xbf").startswith(b"WEBVTT"):
        raise transcode.TranscodeUnavailable("These subtitles could not be read")
    return out


MAX_SIDECAR_BYTES = MAX_VTT_BYTES  # a subtitle file larger than the WebVTT it may become is refused unread
SIDECAR_FAILED_TTL = 60.0  # a sidecar that failed is said so at once for this long, not converted again per ask
_sidecar_locks: dict[tuple[str | None, int], asyncio.Lock] = {}


def _sidecar_lock(owner: str | None) -> asyncio.Lock:
    """One sidecar conversion at a time per account (pentest PT-4: each held a whole file and ffmpeg's output in
    memory, with no cap at all). Another account's wait on it is never this account's."""
    key = (owner, id(asyncio.get_running_loop()))
    lock = _sidecar_locks.get(key)
    if lock is None:
        if len(_sidecar_locks) > 256:
            for old in [k for k, held in _sidecar_locks.items() if not held.locked()]:
                del _sidecar_locks[old]
        lock = _sidecar_locks[key] = asyncio.Lock()
    return lock


# Day 28 (beta's library: a Greek sidecar read as Windows-1252 came out as Latin gibberish): a sidecar that isn't UTF-8
# is read in its language's Windows code page, Windows-1252 for the rest.
_CODE_PAGES = {**dict.fromkeys(("ru", "uk", "bg", "sr", "mk", "be"), "CP1251"),
               **dict.fromkeys(("pl", "cs", "sk", "hu", "hr", "ro", "sl", "bs", "sq"), "CP1250"),
               "el": "CP1253", "tr": "CP1254", "he": "CP1255", "ar": "CP1256", "fa": "CP1256",
               **dict.fromkeys(("et", "lv", "lt"), "CP1257"), "vi": "CP1258", "th": "CP874"}


async def _sidecar_vtt(exe: str, side: Path, language: str = "", srt: bool = False) -> bytes:
    """``srt``: a found subtitle (app/subfinder.py), read as SubRip only (``-f srt``), never another demuxer."""
    def head() -> bytes:  # at most one byte past the cap: the whole file was read before it was cut (pentest PT-4)
        with side.open("rb") as f:
            return f.read(MAX_SIDECAR_BYTES + 1)

    try:
        data = await asyncio.to_thread(head)
    except OSError as exc:
        raise transcode.TranscodeUnavailable("These subtitles could not be read") from exc
    if len(data) > MAX_SIDECAR_BYTES:
        raise transcode.TranscodeUnavailable("These subtitles are too large")
    # Older .srt files are often Windows-1252; FFmpeg silently drops cues that are not UTF-8.
    try:
        data.decode("utf-8")
        charset: list[str] = []
    except UnicodeDecodeError:
        charset = ["-sub_charenc", _CODE_PAGES.get(language, "CP1252")]
    form = ["-f", "srt"] if srt else []
    return await _convert([exe, "-v", "error", "-nostdin", *charset, *LOCAL_ONLY, *form, "-i", str(side),
                           "-f", "webvtt", "-"])


async def vtt(path: Path, track: str, cache_root: Path, at: float | None = None, ahead: bool = False,
              stored: Stored | None = None, owner: str | None = None, media_root: Path | None = None,
              source: str | None = None, reach: Reach | None = None) -> bytes:
    """WebVTT for one track id from :func:`tracks` (``media_root``: the same one the list was given, see
    :func:`_sidecars`). Raises LookupError for an unknown track.

    ``source`` (day 20, docs/STREAMING.md "Day 20: downloading films"): the partial-file gate's URL of a file still
    downloading (``partial.Gate.url``). Embedded tracks are answered from windows read through the gate (even when
    ``at`` is omitted, starting at 0.0) so raw sparse zeros are never read or cached on disk as whole, keyed by the
    file's size alone (``_Growing``).
    ``reach`` (day 22): how far that download reaches now, in seconds (None: not known), so a read stalled short of it
    isn't its edge.

    ``at`` (the playhead, in seconds): an embedded track not cached yet answers within about a second with the
    cues around it (:func:`_around`). Without it, the earlier behaviour (wait up to PARTIAL_AFTER for the read).
    ``stored``: see :func:`_embedded` (the track numbers without an ffprobe when the list's memo is gone).
    ``owner``: the account asking (see :func:`_extraction`); raises Busy when it may not start another whole read."""
    if not TRACK_ID.fullmatch(track):
        raise LookupError(track)
    exe = shutil.which("ffmpeg")
    if exe is None:
        raise transcode.TranscodeUnavailable("ffmpeg is not installed on the server")
    if track[0] != "e" or (at is None and source is None):
        # Sidecars (or whole-track requests on finished files) do not pick a window; ``_choosing_lock`` is unused.
        body = await _vtt(exe, path, track, cache_root, at, ahead, lambda: None, stored, owner,
                          media_root, source=source if track[0] == "e" else None,
                          reach=reach if track[0] == "e" else None)
        return await _clean(body, _hearing(path, track, stored, media_root))
    # Per file, not per track: one window read serves every text track of the file (round 5).
    # Acquired before the first await on a thread to keep arrival order, but released across any uncached
    # ``_embedded()`` ffprobe (up to 35 s) so other requests for this file are never stalled behind a probe.
    lock, held = _choosing_lock(str(path)), [True]

    def chosen() -> None:
        if held[0]:
            held[0] = False
            lock.release()

    async def reacquire() -> None:
        if not held[0]:
            await lock.acquire()
            held[0] = True

    await lock.acquire()
    try:
        body = await _vtt(exe, path, track, cache_root, at, ahead, chosen, stored, owner,
                          source=source, reach=reach, choice_lock=lock, reacquire=reacquire)
    finally:
        chosen()
    return await _clean(body, _hearing(path, track, stored, media_root))


async def _clean(body: bytes, hearing: Callable[[], Awaitable[bool]] | None = None) -> bytes:
    """Day 28: every answer without its advertisement cues (app/subtitle_ads.py). A partial answer or a window is not
    the whole track, so its last cues are not the film's end. Round 12: and without speakers' names ("RAY: …") unless
    the track is one for the hard of hearing (``hearing``, asked only when a name is there)."""
    has_speaker = hearing is not None and bool(await asyncio.to_thread(subtitle_ads.SPEAKER.search, body))
    unnamed = has_speaker and not await hearing()
    return await asyncio.to_thread(subtitle_ads.clean, body, PARTIAL_NOTE not in body[:64], unnamed)


def _hard_of_hearing(stream: dict[str, Any]) -> bool:
    """The menu's "(SDH)" rule for an embedded stream: its flag, or its title says so the way a sidecar's name does
    ("SDH", "HI", "CC": ``_sidecar_language``), or "hearing" ("English (Hearing Impaired)")."""
    title = str((stream.get("tags") or {}).get("title") or "").lower()
    return (bool((stream.get("disposition") or {}).get("hearing_impaired")) or "hearing" in title
            or bool({"sdh", "hi", "cc"} & set(re.split(r"[^a-z0-9]+", title))))


def _hearing(path: Path, track: str, stored: Stored | None, media_root: Path | None) -> Callable[[], Awaitable[bool]]:
    """Round 12: is ``track`` for the hard of hearing, by the same rules as its "(SDH)" label: an embedded stream's
    flag or title (from the streams the playback probe kept; not known: its names stay, as before round 12), a
    sidecar's name. A found track is not."""

    async def ask() -> bool:
        if track[0] == "e":
            if stored is None:
                return True
            _, streams = await asyncio.to_thread(stored)
            if streams is None:
                return True
            subs = [s for s in streams if s.get("codec_type") == "subtitle"]
            return int(track[1:]) < len(subs) and _hard_of_hearing(subs[int(track[1:])])
        if track[0] == "s":
            try:
                side = await asyncio.to_thread(_source, path, track, media_root)
            except LookupError:  # gone since its cues were read: its names stay, as before
                return True
            return _sidecar_language(side, path)[2]
        return False

    return ask


async def _vtt(exe: str, path: Path, track: str, cache_root: Path, at: float | None, ahead: bool,
               chosen: Callable[[], None], stored: Stored | None = None, owner: str | None = None,
               media_root: Path | None = None, source: str | None = None, reach: Reach | None = None,
               choice_lock: _ChoiceLock | None = None,
               reacquire: Callable[[], Awaitable[None]] | None = None) -> bytes:
    st = await asyncio.to_thread(path.stat)
    if source is not None:  # a download (day 20): nothing of it is cached on disk, and its version is its size
        st = _Growing(st.st_size)
        embedded = await _embedded(path, st, stored, choice_lock=choice_lock, release=chosen, reacquire=reacquire)
        if int(track[1:]) not in embedded:
            raise LookupError(track)
        return await _around(exe, path, st, cache_root, embedded, int(track[1:]), at or 0.0, ahead, chosen, owner,
                             source=source, reach=reach)
    # Sidecars under a new name (PT-4): before, another film's file could hold an id, and its cached WebVTT would
    # have been served for the file that holds that id now. Day 28 round 2 (the desk's review): keyed by the subtitle
    # file itself (its name, size and mtime), never by its place in the list, so a file added beside it or a language
    # found later never serves another's cues; ":cp" also leaves behind what the old code page read.
    side: Path | None = None
    key = track
    if track[0] in "sf":
        side = await asyncio.to_thread(_source, path, track, media_root)
        try:
            side_st = await asyncio.to_thread(side.stat)
        except OSError as exc:  # round 3: removed between the listing and now: no such track (404), never a 500
            raise LookupError(track) from exc
        key = f"{track[0]}:{side.name}:{side_st.st_size}:{side_st.st_mtime_ns}:cp"
    cached = cache_root / _cache_name(path, st, key)
    with contextlib.suppress(OSError):
        body = await asyncio.to_thread(cached.read_bytes)
        _windows.pop(cached.name, None)  # the whole track is here: its windows are no longer needed
        return body
    if track[0] == "e":
        number = int(track[1:])
        embedded = await _embedded(path, st, stored, choice_lock=choice_lock, release=chosen, reacquire=reacquire)
        if number not in embedded:
            raise LookupError(track)
        if at is not None:
            return await _around(exe, path, st, cache_root, embedded, number, at, ahead, chosen, owner)
        if _failed.get(_cache_name(path, st, "all"), 0.0) >= time.monotonic():
            # Failed lately: said at once, never a new read of the whole file per ask.
            raise transcode.TranscodeUnavailable(WINDOW_FAILED)
        task = _extraction(exe, path, st, cache_root, embedded, owner)  # Busy past this account's limit
        # A cold file can take minutes: after PARTIAL_AFTER seconds answer with the cues read so far (the player
        # asks again until the track is whole). The extraction itself carries on for everyone.
        done, _pending = await asyncio.wait({task}, timeout=PARTIAL_AFTER)
        if not done:
            return await asyncio.to_thread(_partial, path, st, cache_root, number)
        try:
            await task  # raises TranscodeUnavailable on a failed or timed-out read
        except transcode.TranscodeUnavailable as exc:
            failure: transcode.TranscodeUnavailable | None = exc
        else:
            failure = None
        try:  # this track may have been stored although another one was not
            return await asyncio.to_thread(cached.read_bytes)
        except OSError as exc:
            raise failure or transcode.TranscodeUnavailable("These subtitles could not be read") from exc
    if side is None:  # not a sidecar or found track: TRACK_ID let only e/s/f through
        raise LookupError(track)
    if _failed.get(cached.name, 0.0) >= time.monotonic():
        raise transcode.TranscodeUnavailable("These subtitles could not be read")  # lately: not re-read per ask
    async with _sidecar_lock(owner):
        try:
            language = side.stem if track[0] == "f" else _sidecar_language(side, path)[0]
            body = await _sidecar_vtt(exe, side, language, srt=track[0] == "f")
        except transcode.TranscodeUnavailable:
            if len(_failed) > 256:
                _failed.clear()
                _failures.clear()
            _failed[cached.name] = time.monotonic() + SIDECAR_FAILED_TTL
            raise
    with contextlib.suppress(OSError):
        await asyncio.to_thread(_store, cached, body)
    return body
