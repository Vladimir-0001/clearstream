"""Fake copies: refuse them, remember them, move on (P0, #167; #997 rebuilt on day 50).

Only what is certain refuses a copy (``verdict``), from its raw file list read before any priority is set:

* ``program``: a program (``.exe``, ``.scr``, ...) posing as the film: a program over ``NOTE_MAX`` with a video
  ending of the library's inside its own name (``Film.2160p.mkv.exe``), or one over ``BIG_PROGRAM`` that is bigger
  than all the files that could hold the film together while none of them is over ``TINY`` (it carries the copy's
  bytes beside a short clip at most; a disc image's autorun never does, and the tiny "do not mirror" notes some
  release groups add never condemn a copy).
* ``novideo``: nothing that could hold the film: no video outside a sample, no disc image, no archive (a film packed
  in .rar, one or many), no other file over ``BIG_UNKNOWN``. A sample alone with its notes, a shortcut and a link:
  none of them can ever play. An archive beside a "password" note stays a softer sign (``unplayable``): a real film
  packed in one .rar looks the same from its file list.

* ``program-file`` (2026-12-28): a clean release carries no program, so any program in the list, of any size, a
  99-byte "do not mirror" note too, refuses the copy for everything Static adds or picks itself. It is not part of
  ``verdict`` (a hand add's log keeps the certain answer) and it never touches a copy that was already downloading
  when this app started (``PROGRAM_RULE_SINCE``): finished films and earlier downloads stay
  (docs/notes/get-and-play/program-file-rule.md).

Every softer sign (``signs``: a lone short clip whose name shares no word with the copy, a big program beside a bigger
video, a "2160p" name with a small video, a tiny video) refuses nothing: it is logged once per copy (``fake sign``,
with the copy's hash and the sign, never a name) so the lead decides on them from the counts after the first days
live (docs/notes/get-and-play/997-fakes.md).

What happens to a fake: its hash goes on the household's ``fake_copies`` list; Static's own adds (Play, the race,
Follow, ready-ahead, greedy warm-ups, the caretaker, "Get another copy") refuse a listed hash with 409 and skip to their
next candidate; availability shows an unfinished listed copy as dead (``watch``: no stream, ``wait.dead`` "fake"),
so the race never picks it and a Play wait moves to its next copy at its next poll, and names the caller's listed
copies (``fakes``) for the TV. The sweep removes, with its files, only an unfinished copy Static itself added
(``added_by_static``: one of ``STATIC_KINDS`` in ``submissions``, or greedy's warm tag) that no one is playing or
waiting to play (``diskguard.playing_copies``). A fake Static added but being played, or with automation off, is
listed and logged, never touched; someone's own copy (a pasted magnet, an uploaded .torrent) is only logged. Finished
copies are never removed here: they are library files, and the library has its own rules.

A hand add (a pasted magnet or an uploaded .torrent) is the household's say-so: it is never refused as a fake. A
hand add always writes an override (``fake_overrides``) that keeps the sweep and the lists off the copy, the seeded
hash included; a listed hash added by hand is also un-listed (its row deleted, logged).

The engine (``opening_engine.unsafe``) keeps its own list of program endings and never downloads them; the app image
doesn't carry the engine's package, so the list is repeated here and tests/test_fakes.py fails if they drift.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Iterable
from typing import Any

from app.formats import VIDEO_SUFFIXES

log = logging.getLogger(__name__)

PROGRAM = frozenset(
    ["exe", "scr", "bat", "cmd", "com", "pif", "lnk", "msi", "ps1", "vbs", "js", "jse", "wsf", "hta", "jar", "apk",
     "dll", "reg"]
)
BIG_PROGRAM = 1024 * 1024
# A "do not mirror" program is a few hundred bytes: up to this it is a note, never a decoy's evidence (#997 round 1).
NOTE_MAX = 4096
# Hashes known fakes from the first start: the owner had this one removed from production (#167). A hash is not a
# title, so it may live in Git.
SEEDED = frozenset({"63766fd4091bc46384d4d909e0bafba1bbc8e608",
                    "7d6bc39ae2c5c0b991a8aa56d80c919da30beb66"})  # 12-28: a program named as the copy, a still clip
PROGRAM_FILE = "program-file"
# #378 part 2 (docs/notes/get-and-play/real-copy.md): the owner, 12-28: a film only inside an archive is refused too.
# Static never unpacks one, so such a copy can't play. Refused and swept as a program file is.
ARCHIVE_ONLY = "archive-only"
# The sweep's program rule lists only copies qBittorrent added from here on: a download already under way when this
# app started (a Follow, a ready-ahead) is never listed or removed by it. A row the sweep wrote before a restart keeps
# its copy listed and swept (only the sweep writes program-file rows).
PROGRAM_RULE_SINCE = time.time()
# The ``submissions`` kinds Static's own adds write (Play's add_result: "provider"/"provider-magnet"; the race writes
# the same; Follow, ready-ahead, the caretaker). A pasted magnet ("magnet"), an uploaded .torrent ("file") and a join
# ("joined") are someone's own say-so. Greedy's warms write no row: they carry its tag.
STATIC_KINDS = ("provider", "provider-magnet", "follow", "ready-ahead", "caretaker")
WARM_TAG = "cs-warm"  # app.greedy.TAG (tests/test_fakes.py checks they match)
REFUSED = "That copy was a fake."  # the add's 409; Play adds "Trying the next one." itself
SWEEP_SECONDS = 5.0
_JUDGED_MAX = 4096

# Words that say nothing about which film a name is: articles, quality and release-group noise.
_NOISE = frozenset([
    "the", "and", "of", "a", "an", "1080p", "720p", "2160p", "480p", "x264", "x265", "h264", "h265", "hevc", "web",
    "webrip", "webdl", "dl", "bluray", "brrip", "hdrip", "dvdrip", "aac", "ac3", "dts", "yify", "yts", "rarbg",
    "mkv", "mp4", "avi", "sample", "readme", "video", "movie", "film", "hdr", "4k", "uhd", "proper", "repack",
    "multi", "dual", "sub", "subs"
])
_WORD = re.compile(r"[a-z0-9]+")


def _base(name: str) -> str:
    return name.replace("\\", "/").rsplit("/", 1)[-1].rstrip(". ").lower()


def is_program(name: str) -> bool:
    """The same answer as ``opening_engine.unsafe.is_program``: the last ending of the file's own name."""
    base = _base(name)
    return "." in base and base.rsplit(".", 1)[1] in PROGRAM


def _is_video(name: str) -> bool:
    base = _base(name)
    return "." in base and "." + base.rsplit(".", 1)[1] in VIDEO_SUFFIXES


# Archives and disc images: what a small video's copy may hold beside it for a good reason (a bonus, a scene .rar).
_ARCHIVE = frozenset(["zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz", "zst", "iso", "img", "mdf", "nrg", "cue",
                      "cab", "arj", "ace", "lz", "lzma", "dmg", "wim"])
_PART = re.compile(r"^(?:r\d{2}|s\d{2}|\d{3})$")  # x.r00, x.s01, x.001: a split archive's parts


def _explains(name: str) -> bool:
    base = _base(name)
    end = base.rsplit(".", 1)[1] if "." in base else ""
    return end in _ARCHIVE or bool(_PART.match(end))


SAMPLE_BYTES = 80 * 1024 * 1024  # app.partial.SAMPLE_BYTES: the library's own sample cut-off (a test keeps them equal)


def _sample(path: str, size: int, largest: int) -> bool:
    """A sample clip, by the library's rule (``partial._episode_videos``; #1243 r1): a video under ``SAMPLE_BYTES`` in
    a scene ``Sample/`` folder, or one smaller than the copy's largest video with "sample" as a whole word of its own
    name. "Samples" in a title, a video of 80 MiB or more, or the largest video named "Sample..." is the film."""
    if size >= SAMPLE_BYTES:
        return False
    parts = [p.strip().lower() for p in path.replace("\\", "/").split("/")]
    if "sample" in parts[:-1]:
        return True
    return size < largest and "sample" in _WORD.findall(parts[-1].rsplit(".", 1)[0])


def _largest_video(listed: list[tuple[str, int]]) -> int:
    return max((s for p, s in listed if _any_video(p)), default=0)


def words(text: str) -> set[str]:
    """The words of a name that could tell one film from another."""
    return {w for w in _WORD.findall(text.lower()) if not w.isdigit() and w not in _NOISE}


# Files that could still hold the film though no video ending shows: disc images (a disc's own player reads them).
_DISC = frozenset(["iso", "img", "mdf", "nrg", "bin", "vob", "ifo", "bdmv", "m2v", "evo"])
# Videos the library doesn't play but a real release may carry: never "no video".
_OTHER_VIDEO = frozenset([".wmv", ".mpg", ".mpeg", ".flv", ".divx", ".xvid", ".3gp", ".3g2", ".mpe", ".asf", ".rm",
                          ".rmvb", ".f4v", ".mts", ".wtv", ".ogm", ".ogv", ".dv", ".m2p", ".vob", ".mk3d", ".qt",
                          ".h264", ".264", ".hevc", ".265", ".ivf", ".nsv", ".amv", ".mxf", ".m1v", ".m2v", ".mpv",
                          ".evo", ".bik", ".y4m"])
# Any other file this big may hold the film under an odd name (no ending, ".dat", ...): never "no video" (#997 r1:
# the reviewer's brief, a real film in an odd container).
BIG_UNKNOWN = 100 * 1024 * 1024
_ENDING = re.compile(r"\.([a-z0-9]{2,4})(?=[ ._-]*\.[a-z0-9]+$)")  # every ending before the last one
SMALL_4K = 2 * 1024 ** 3  # a "2160p"/"4K" film under this is odd (log only)
TINY = 100 * 1024 * 1024  # a lone video under this is odd for a film (log only; a short episode can be)
_FOUR_K = re.compile(r"(?<![a-z0-9])(2160p|4k|uhd)(?![a-z0-9])")


def _end(name: str) -> str:
    base = _base(name)
    return base.rsplit(".", 1)[1] if "." in base else ""


def _any_video(name: str) -> bool:
    end = "." + _end(name)
    return end in VIDEO_SUFFIXES or end in _OTHER_VIDEO


def _posing(name: str) -> bool:
    """A program whose own name carries a video ending before its real one: ``Film.mkv.exe``, ``Film.mp4 .scr``. Only
    the library's own endings count (#1243 r1): ``Codec.Pack.v1.264.exe`` or ``Tool.EVO.exe`` beside a film is a tool,
    not a pose."""
    return any("." + e in VIDEO_SUFFIXES for e in _ENDING.findall(_base(name)))


# Endings that are surely not the film: notes, subtitles, pictures, links, checksums, audio. Any other ending (or none)
# may be the film under a name we can't read, so it is never "no video" (#997 r2: one file named like a release).
_NOT_FILM = frozenset([
    "txt", "nfo", "srt", "sub", "idx", "ass", "ssa", "vtt", "sup", "jpg", "jpeg", "png", "gif", "bmp", "webp", "ico",
    "url", "lnk", "desktop", "webloc", "htm", "html", "md", "pdf", "rtf", "doc", "docx", "sfv", "md5", "sha1",
    "sha256", "nzb", "log", "xml", "json", "ini", "db", "torrent", "mp3", "flac", "m4a", "wav", "ogg", "opus", "aac",
    "ac3", "dts", "cue",
])


def _holds(name: str, size: int) -> bool:
    """Could this file hold the film? A video (any, a sample too), a disc image, an archive or a split archive's part
    (a film packed in .rar, one .rar or many), any other file over ``BIG_UNKNOWN`` that is not a program, or any file
    whose ending doesn't say it is something else (``_NOT_FILM``)."""
    end = _end(name)
    return (_any_video(name) or end in _DISC or _explains(name)
            or (size > BIG_UNKNOWN and not is_program(name))
            or (end not in _NOT_FILM and not is_program(name)))


def verdict(files: Iterable[tuple[str, int]], names: Iterable[str | None] = ()) -> str | None:
    """"program", "novideo" or None: only what is certain (see the module's words). ``names`` is unused here (the
    softer ``signs`` read it); kept so every caller passes the same facts to both."""
    listed = [(str(p), int(s or 0)) for p, s in files]
    if not listed:
        return None
    programs = [(p, s) for p, s in listed if is_program(p)]
    if any(s > NOTE_MAX and _posing(p) for p, s in programs):
        return "program"
    # A program bigger than everything that could hold the film together carries the copy (a .iso's 2 MB autorun
    # never; nor a codec installer beside rar parts), but only beside a short clip at most (#1243 r1): a real film of
    # TINY or more beside a bigger game installer is a softer sign ("program"), never certain.
    holders = [s for p, s in listed if _holds(p, s)]
    if max(holders, default=0) < TINY and any(s > BIG_PROGRAM and s > sum(holders) for _p, s in programs):
        return "program"
    largest = _largest_video(listed)
    if any(_holds(p, s) and not (_any_video(p) and _sample(p, s, largest)) for p, s in listed):
        return None  # a film, a disc image, an archive or a big odd file: maybe the film, never certain
    return "novideo"


def program_file(files: Iterable[tuple[str, int]]) -> bool:
    """Any program in the copy's list, whatever its size or name."""
    return any(is_program(str(p)) for p, _s in files)


# What packs a film away from the player: archives and a split archive's parts. Disc images are not here: a .iso
# keeps the softer rules above.
_PACKED = frozenset(["zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz", "zst", "cab", "arj", "ace", "lz", "lzma"])


def archive_only(files: Iterable[tuple[str, int]]) -> bool:
    """#378 part 2: the film is only inside an archive. True for a list that holds an archive (or a split archive's
    part) and no video of ``SAMPLE_BYTES`` or more (a sample clip beside the .rar set is not the film)."""
    listed = [(str(p), int(s or 0)) for p, s in files]
    if not any(_end(p) in _PACKED or _PART.match(_end(p)) for p, _s in listed):
        return False
    return not any(_any_video(p) and s >= SAMPLE_BYTES for p, s in listed)


def unsafe(files: Iterable[tuple[str, int]]) -> str | None:
    """The owner's two whole-copy refusals (12-28): ``PROGRAM_FILE`` (any program, any size), then ``ARCHIVE_ONLY``.
    None for a copy neither refuses. An empty list says nothing (a single-file copy's list is its own name)."""
    listed = [(str(p), int(s or 0)) for p, s in files]
    if program_file(listed):
        return PROGRAM_FILE
    return ARCHIVE_ONLY if archive_only(listed) else None


def signs(files: Iterable[tuple[str, int]], names: Iterable[str | None]) -> list[str]:
    """The softer signs of a fake, log only (#997): "decoy", "program", "small-4k", "tiny", "unplayable". Empty for a
    certain fake (``verdict`` already said it) and for an empty list."""
    listed = [(str(p), int(s or 0)) for p, s in files]
    if not listed or verdict(listed) is not None:
        return []
    out = []
    if any(is_program(p) and s > BIG_PROGRAM for p, s in listed):
        out.append("program")
    largest = _largest_video(listed)
    videos = [(p, s) for p, s in listed if _is_video(p) and not _sample(p, s, largest)]
    if not videos:
        return [*out, "unplayable"]  # a disc image, archive parts or a video the library can't play: none to pick
    path, size = max(videos, key=lambda v: v[1])
    total = sum(s for _p, s in listed)
    if len(videos) == 1 and size * 2 < total:
        reference = set().union(*(words(n) for n in names if n))
        parts = path.replace("\\", "/").split("/")
        own = words(" ".join(parts[1:] if len(parts) > 1 else parts))  # the top folder is the copy's name
        explained = sum(s for p, s in listed if _explains(p))
        if reference and not own & reference and (explained <= size or any(is_program(p) and s > NOTE_MAX
                                                                             for p, s in listed)):
            out.append("decoy")
    if size < SMALL_4K and any(_FOUR_K.search(str(n).lower()) for n in names if n):
        out.append("small-4k")
    if len(videos) == 1 and size < TINY:
        out.append("tiny")
    return out


_SIGNED: OrderedDict[str, None] = OrderedDict()


def note_signs(info_hash: str | None, files: Iterable[tuple[str, int]] | None, names: Iterable[str | None],
               where: str) -> list[str]:
    """Log a copy's softer signs once (hash and signs only: a hash is not a title). Returns them."""
    h = (info_hash or "").lower()
    if not h or files is None or h in _SIGNED:
        return []
    found = signs(files, names)
    _SIGNED[h] = None
    while len(_SIGNED) > _JUDGED_MAX:
        _SIGNED.popitem(last=False)
    if found:
        log.info("fake sign", extra={"hash": h, "signs": ",".join(found), "where": where})
    return found


def torrent_files(content: bytes) -> list[tuple[str, int]] | None:
    """A .torrent's own file list (path inside the copy, bytes); None for a v2-only file tree (not read here)."""
    from app.torrentfile import bdecode

    info = bdecode(content).get(b"info")  # type: ignore[union-attr]  # validated before this
    if not isinstance(info, dict):
        return None
    name = info.get(b"name.utf-8") or info.get(b"name") or b""
    top = name.decode("utf-8", "replace") if isinstance(name, bytes) else ""
    if not info.get(b"files"):
        if isinstance(info.get(b"file tree"), dict):
            return None
        size = info.get(b"length")
        return [(top, size if isinstance(size, int) else 0)]
    out = []
    for f in info.get(b"files") or []:
        if not isinstance(f, dict):
            continue
        path = f.get(b"path.utf-8") or f.get(b"path") or []
        parts = [e.decode("utf-8", "replace") for e in path if isinstance(e, bytes)] if isinstance(path, list) else []
        size = f.get(b"length")
        out.append(("/".join([top, *parts]), size if isinstance(size, int) else 0))
    return out


def qbit_files(rows: Iterable[dict[str, Any]]) -> list[tuple[str, int]]:
    """``qbit.files`` rows as (path, bytes), whatever their priority."""
    return [(str(r.get("name") or ""), int(r.get("size") or 0)) for r in rows]


def _overridden(conn: Any, h: str) -> bool:
    return conn.execute("SELECT 1 FROM fake_overrides WHERE hash=?", (h,)).fetchone() is not None


def _listed_why(conn: Any, h: str) -> str | None:
    if _overridden(conn, h):
        return None  # a hand add said it is wanted: never listed again, the seeded hash included
    if h in SEEDED:
        return "seeded"
    row = conn.execute("SELECT why FROM fake_copies WHERE hash=?", (h,)).fetchone()
    return str(row[0]) if row else None


def _listed(conn: Any, h: str) -> bool:
    return _listed_why(conn, h) is not None


def listed_why(db: Any, info_hash: str) -> str | None:
    """Why a hash is listed ("seeded", a verdict, ``PROGRAM_FILE``, ``ARCHIVE_ONLY``), or None."""
    with db.connect() as conn:
        return _listed_why(conn, info_hash.lower())


def blocked(db: Any, info_hash: str | None) -> bool:
    h = (info_hash or "").lower()
    if not h:
        return False
    with db.connect() as conn:
        return _listed(conn, h)


def overridden(db: Any, info_hash: str) -> bool:
    with db.connect() as conn:
        return _overridden(conn, info_hash.lower())


def listed(db: Any, hashes: Iterable[str]) -> list[str]:
    """Which of these hashes are listed fakes: availability names them for Play's wait (only the hashes its caller
    passed and may track, so no one learns of a copy they don't know)."""
    wanted = sorted({h.lower() for h in hashes if h})
    if not wanted:
        return []
    with db.connect() as conn:  # a press tracks a handful of copies: one lookup each
        return [h for h in wanted if _listed(conn, h)]


def block(db: Any, info_hash: str, why: str) -> None:
    h = info_hash.lower()
    with db.connect() as conn:
        if not _overridden(conn, h):
            conn.execute("INSERT OR IGNORE INTO fake_copies(hash, why, at) VALUES(?,?,?)", (h, why, time.time()))


def hand_added(
    db: Any, info_hash: str | None, files: Iterable[tuple[str, int]] | None, names: Iterable[str | None]
) -> str | None:
    """After a hand add (a pasted magnet, an uploaded .torrent) went through, the copy is overridden, so neither the
    sweep nor Static's own adds ever hold it against the household; that includes a magnet pasted for a copy Static
    added before its file list arrives (#1243 r1). A listed copy is also un-listed. Returns why it was a fake ("listed"
    or the verdict), or None."""
    h = (info_hash or "").lower()
    if not h:
        return None
    with db.connect() as conn:
        if _overridden(conn, h):
            return None
        why = "listed" if _listed(conn, h) else None
    if why is None and files is not None:
        why = verdict(files, names)
    with db.connect() as conn:
        conn.execute("DELETE FROM fake_copies WHERE hash=?", (h,))
        conn.execute("INSERT OR IGNORE INTO fake_overrides(hash, at) VALUES(?,?)", (h, time.time()))
    if why is None:
        return None
    log.warning("fake copy un-listed (added by hand)", extra={"hash": h, "why": why})
    return why


def added_by_static(db: Any, info_hash: str, tags: str | None = None) -> bool:
    """The sweep's limit: a copy Static's own adds put there (one of ``STATIC_KINDS`` in ``submissions``, or greedy's
    warm tag). A pasted magnet, an uploaded .torrent or anything else in qBittorrent is someone's own and stays."""
    if WARM_TAG in {t.strip() for t in str(tags or "").split(",")}:
        return True
    marks = ",".join("?" * len(STATIC_KINDS))
    with db.connect() as conn:
        return conn.execute(
            f"SELECT 1 FROM submissions WHERE lower(info_hash)=? AND kind IN ({marks}) LIMIT 1",  # noqa: S608
            (info_hash.lower(), *STATIC_KINDS),
        ).fetchone() is not None


def refuse(
    db: Any, info_hash: str | None, files: Iterable[tuple[str, int]] | None, names: Iterable[str | None]
) -> str | None:
    """At a Static add: why this copy must not be added (and its hash is now listed), or None."""
    if blocked(db, info_hash):
        return "listed"
    if info_hash and overridden(db, info_hash):
        return None
    why = verdict(files, names) if files is not None else None
    if why is None and files is not None and (whole := unsafe(files)) is not None:
        # Refused, never listed here: the hash may be a download already under way (someone's Follow, another
        # account's press), and a listing would mark it dead for them. The sweep lists Static's own new adds.
        return whole
    if why and info_hash:
        block(db, info_hash, why)
    elif not why:
        note_signs(info_hash, files, names, "add")
    return why


class Sweep:
    """Judges each unfinished copy once its file list is known; removes a fake Static added, lists every fake."""

    def __init__(self) -> None:
        self.judged: OrderedDict[str, None] = OrderedDict()
        self.held: set[str] = set()  # fakes left in place while someone plays or waits on them: logged once

    def _seen(self, h: str) -> None:
        self.judged[h] = None
        while len(self.judged) > _JUDGED_MAX:
            self.judged.popitem(last=False)

    async def once(self, state: Any) -> list[str]:
        from app.diskguard import playing_copies
        from app.routers import torrents as t

        removed: list[str] = []
        playing: set[str] | None = None
        for raw in await state.qbit.torrents():
            h = str(raw.get("hash") or "").lower()
            if not h or h in self.judged or t._finished(raw) or not t._has_metadata(raw):
                continue
            if overridden(state.db, h):
                self._seen(h)  # added by hand after it was listed: the household's say-so
                continue
            reason = listed_why(state.db, h)
            why = "listed" if reason else None
            fresh = False
            if why is None:
                files = qbit_files(await state.qbit.files(h))
                why = verdict(files, [raw.get("name")])
                if why is None and (whole := unsafe(files)) is not None:
                    why, fresh = whole, True
                if why is None:
                    note_signs(h, files, [raw.get("name")], "sweep")
            if why is None:
                self._seen(h)
                continue
            if fresh and float(raw.get("added_on") or 0) < PROGRAM_RULE_SINCE:
                self._seen(h)  # already downloading before the program rule: never listed or removed by it
                continue
            if not added_by_static(state.db, h, raw.get("tags")):
                self._seen(h)  # someone's own copy is never listed (#1243 r1): a hand add is never refused
                log.warning("fake copy left in place (not added by Static)", extra={"hash": h, "why": why})
                continue
            if why != "listed":
                block(state.db, h, why)
            if not getattr(state.settings, "qbit_automation", True):
                self._seen(h)
                log.warning("fake copy left in place (automation off)", extra={"hash": h, "why": why})
                continue
            if playing is None:
                playing = playing_copies(state)
            if h in playing:  # #997 round 1: never pulled from under a player or a Play wait; judged again later
                if h not in self.held:
                    self.held.add(h)
                    log.warning("fake copy left in place (playing)", extra={"hash": h, "why": why})
                continue
            self.held.discard(h)
            self._seen(h)
            if not await remove(state, raw):
                continue
            removed.append(h)
            log.warning("fake copy removed", extra={"hash": h, "why": why})
        return removed


def _pasted_meanwhile(db: Any, h: str) -> bool:
    """A hand add finished while the sweep awaited qBittorrent (#1243 r2): its override wins, the copy stays."""
    if not overridden(db, h):
        return False
    log.warning("fake copy left in place (added by hand meanwhile)", extra={"hash": h})
    return True


async def remove(state: Any, raw: dict[str, Any]) -> bool:
    """Remove an unfinished fake with its files, the way the race drops a losing copy (``race._remove``). The
    household's override is read again after every wait on qBittorrent, last with no wait between it and the delete,
    so a paste that lands meanwhile keeps the copy (False: nothing removed)."""
    from app import watch
    from app.attribution import record
    from app.qbit import QbitError
    from app.routers import torrents as t

    h = str(raw["hash"]).lower()
    try:
        if _pasted_meanwhile(state.db, h):
            return False
        listed = await state.qbit.torrents()
        files = not await t.cleanup_keeps_files(state, raw, listed)
        if _pasted_meanwhile(state.db, h):
            return False
        watch.play_released(state, h)
        async with t.deleting_files(state, raw, files=files) as gone:
            if _pasted_meanwhile(state.db, h):  # deleting_files may wait too; nothing awaits from here to the delete
                return False
            await state.qbit.delete([h], delete_files=files)
            t.unplaced(state, h)
            t.invalidate_downloads_view()
            if files:
                await asyncio.to_thread(t.forget_files, state, raw, gone)
        await asyncio.to_thread(record, state.db, "system", "remove-fake", str(raw.get("name") or h), h)
    except QbitError as exc:
        log.warning("could not remove a fake copy", extra={"hash": h, "reason": str(exc)[:200]})
        return False
    return True


async def run_forever(state: Any) -> None:
    sweep = Sweep()
    while True:
        try:
            await sweep.once(state)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("fake sweep failed")
        await asyncio.sleep(SWEEP_SECONDS)
