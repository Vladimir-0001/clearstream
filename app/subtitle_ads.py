"""Advertisements inside subtitles: drop whole cues that are a site's or release group's credit, never dialogue.

Day 28 (owner: "sometimes there are advertisements in the included subtitles"; docs/PLAY-NOW.md "Day 28: subtitles").
Subtitle sites and release groups add their own cues ("Downloaded from YTS.MX", "Support us and become VIP member … www.
OpenSubtitles.org", "Subtitles by explosiveskull"). :func:`clean` runs on every WebVTT answer (embedded, sidecar,
cached, found) and drops a cue only when EVERY line of it is an ad line. A mixed cue (an ad line and a line of
dialogue) is kept whole. A line is an ad line when:

- it names a subtitle site or its web address (``_SITE``) together with an ad phrase ("Official YIFY
  movies site: YTS.BZ", "Downloaded from YTS.MX");
- it has an ad phrase together with a web address ("Sottotitoli di Movieteam www.movieteam.forumfree.it");
- near the start (``EDGE_START``), among a whole track's last ``EDGE_LAST`` cues, or alone in ``GAP_SECONDS`` of silence
  in a whole track: it is only a credit ending in a handle ("Subtitles by explosiveskull", "Resync by n17t01", no
  sentence), or only a web address.

So "Ripped apart by wolves.", "Would you like to become a VIP member?", "I found it on Subscene, the old site." and
"- Edited by whom." are dialogue and stay (round 2, the desk's review). Every pattern is linear (bounded runs) and runs
only on a cue of at most ``MAX_AD_CHARS``; answers are cached by their digest (round 2: a 160 KB cue took 99 s).
Only counts are logged, never the text.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from collections import OrderedDict

log = logging.getLogger(__name__)

EDGE_START = 90.0  # seconds: the opening, where sites put their banner (round 2: 600 s caught dialogue)
EDGE_LAST = 3  # cues: the closing credits of a whole track
GAP_SECONDS = 60.0  # a cue alone in this much silence either side, in a whole track
MAX_AD_CHARS = 200  # a longer cue is dialogue or a song, never a banner: no pattern runs on it
CACHE_ENTRIES = 64
CACHE_BYTES = 32 * 1024 * 1024  # round 3: the cleaned answers kept, in all (least recently used out first)

_SITE = re.compile(
    r"open\s?subtitles|opensubs|addic7ed|subscene|podnapisi|\bsubdl\b|\byify\b|\byts\b|tvsubtitles|subsmax|"
    r"subtitlecat|isubtitles|moviesubtitles|\bosdb\b|titlovi|yify-torrents", re.IGNORECASE)
_ADDRESS = re.compile(r"(?:https?://|www\.)[^\s]{1,100}|\b[\w-]{1,63}\.(?:com|org|net|mx|bz|lt|am|to|tv|io|info|cc|it)\b",
                      re.IGNORECASE)
# Round 3: phrases a film's dialogue says too ("You can watch it on netflix.com for free.") count only with a subtitle
# site's name AND a web address in the cue ("Download more movies for free from YTS.MX").
_WEAK = re.compile(r"provided\s+by|brought\s+to\s+you|support\s+us|movies?\s+site|for\s+free", re.IGNORECASE)
_PHRASE = re.compile(
    r"downloaded\s+from|advertise\s+your|vip\s+member|remove\s+all\s+ads|rate\s+this\s+subtitle|"
    r"\b(?:subtitles?|subs|captions?|sync\w{0,10}|corrections?|corrected|ripped|encoded|created|edited|translated|"
    r"sottotitoli|untertitel|sous-titres?|subt[ií]tulos|legendas|ondertiteling|napisy|tekstitys|undertekster|"
    r"undertexter)\s+(?:by|from|di|von|par|por|door|de|av|af)\b", re.IGNORECASE)
# The whole line is a credit and a handle: "Subtitles by explosiveskull", "Sync & corrections by n17t01".
_CREDIT = re.compile(
    r"(?:(?:english\s)?(?:subtitles?|subs|captions?|captioning)(?:\s(?:synced|ripped|edited))?|"
    r"(?:re-?)?sync(?:ed|hronized)?(?:\s(?:and|&)\scorrect(?:ed|ions))?|corrected|corrections|ripped|encoded|"
    r"transcribed|timed|timing|(?:sottotitoli|untertitel|sous-titres?|subt[ií]tulos|legendas|ondertiteling|napisy)"
    r"(?:\sa\scura)?)\s(?:by|di|von|par|por|door|de|av|af):?\s[\w@.-]{2,40}", re.IGNORECASE)
_TAGS = re.compile(r"<[^<>]{0,200}>|\{[^{}]{0,200}\}")
_STAMP = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{3})[ \t]+-->[ \t]+(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{3})",
                    re.M)

# Round 12 (UX pass 2 area 18: the plain "English" track read "RAY: …"): a speaker's name in capitals at the start of
# a line, which only a track for the hard of hearing should carry. Two or more characters, then ": " ("10:30" starts
# with a digit, "I: …" is one letter); a dialogue dash before it stays. Only when the rest of the line has a small
# letter: a line all in capitals is a sign or a title ("WARNING: HIGH VOLTAGE", "CHAPTER ONE: THE BEGINNING").
SPEAKER = re.compile(rb"(?m)^(?:- ?)?[A-Z][A-Z0-9'. -]{0,24}[A-Z0-9.]: (?=[^\n]*[a-z])")
_SPEAKER = re.compile(r"(?m)^(- ?)?[A-Z][A-Z0-9'. -]{0,24}[A-Z0-9.]: (?=[^\n]*[a-z])")

_cache: OrderedDict[bytes, bytes] = OrderedDict()
_cache_lock = threading.Lock()


def _lines(block: str, stamp: re.Match[str]) -> list[str]:
    out = []
    for line in block[stamp.end():].split("\n")[1:]:
        if len(line) > MAX_AD_CHARS:
            return []  # a long line: dialogue or a song; no pattern runs on it
        text = " ".join(_TAGS.sub("", line).split())
        if text:
            out.append(text)
    return out


def _handle_credit(line: str) -> bool:
    return bool(_CREDIT.fullmatch(line)) and not line.endswith((".", "!", "?", ","))


def _bare_address(line: str) -> bool:
    return bool(_ADDRESS.fullmatch(line.strip(" -[]()=")))


def anchored(lines: list[str]) -> bool:
    """The cue names a web address or subtitle site together with ad intent.

    A spoken site mention alone is not enough.
    """
    named = any(_SITE.search(line) for line in lines)
    address = any(_ADDRESS.search(line) for line in lines)
    intent = any(_PHRASE.search(line) or _handle_credit(line) or (named and _WEAK.search(line)) for line in lines)
    return bool(intent and (named or address))


def ad_line(line: str, edge: bool, anchor: bool = False, named: bool = False) -> bool:
    """Is this one line an advertisement? ``anchor``: its cue is :func:`anchored`; ``named``: its cue names a subtitle
    site and a web address (what a weak phrase needs); ``edge``: the cue is near the start, the end or alone. A line
    that merely mentions an address ("Go to www.example.com, she said.") is not one."""
    if not line or len(line) > MAX_AD_CHARS:
        return False
    weak = named and bool(_WEAK.search(line))
    if anchor and (
        _SITE.fullmatch(line) or _bare_address(line) or _PHRASE.search(line) or _handle_credit(line) or weak
    ):
        return True  # a bare address alone (an on-screen sign, translated) counts only near an edge, below
    return edge and (_handle_credit(line) or _bare_address(line))


def ad(lines: list[str], edge: bool) -> bool:
    """A cue is an ad only when every line of it is (a mixed cue is kept whole). Near an edge, a credit over two lines
    ("Subtitles by" / "explosiveskull") is read as one."""
    if not lines:
        return False
    if edge and len(lines) == 2 and _handle_credit(" ".join(lines)):
        return True
    anchor = anchored(lines)
    named = any(_SITE.search(line) for line in lines) and any(_ADDRESS.search(line) for line in lines)
    return all(ad_line(line, edge, anchor, named) for line in lines)


def _seconds(groups: tuple[str | None, ...]) -> float:
    hours, minutes, seconds, millis = (int(v or 0) for v in groups)
    return hours * 3600 + minutes * 60 + seconds + millis / 1000


def clean(body: bytes, whole: bool = True, unnamed: bool = False) -> bytes:
    """``body`` without its advertisement cues (WebVTT; notes and the header untouched). ``whole``: the body is the
    complete track, so its last cues are its end and a silence is a silence (a window or a partial answer has neither).
    ``unnamed``: also without speakers' names (``SPEAKER``) in its cues, for a track not meant for the hard of hearing.
    Cached by the answer's digest."""
    key = hashlib.blake2b(body, digest_size=16).digest() + (b"w" if whole else b"p") + (b"u" if unnamed else b"")
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    out = _clean(body, whole)
    if unnamed:
        out = _unnamed(out)
    with _cache_lock:
        _cache[key] = out
        # Round 3: bounded by bytes as well as entries (64 answers of up to 8 MB were half a gigabyte).
        while len(_cache) > CACHE_ENTRIES or (len(_cache) > 1 and sum(map(len, _cache.values())) > CACHE_BYTES):
            _cache.popitem(last=False)
    return out


def _unnamed(body: bytes) -> bytes:
    """The cues' lines without a leading speaker's name: only the lines after a cue's timing line (never the header,
    a note or the timing itself). Only counts are logged."""
    parts = body.decode("utf-8", "replace").replace("\r\n", "\n").split("\n\n")
    names = 0
    for i, part in enumerate(parts):
        if (found := _STAMP.search(part, 0, 120)) and _SPEAKER.search(part, found.end()):
            head, _, cue = part[found.end():].partition("\n")
            cue, n = _SPEAKER.subn(r"\1", cue)
            parts[i], names = f"{part[:found.end()]}{head}\n{cue}", names + n
    if not names:
        return body
    log.info("subtitle speaker names dropped", extra={"lines": names})
    return "\n\n".join(parts).encode()


def _clean(body: bytes, whole: bool) -> bytes:
    text = body.decode("utf-8", "replace").replace("\r\n", "\n")
    parts = text.split("\n\n")
    cues = []  # (index in parts, start, end, lines)
    for i, part in enumerate(parts):
        if found := _STAMP.search(part, 0, 120):  # a long cue still counts as a neighbour, but is never read
            lines = _lines(part, found) if len(part) <= MAX_AD_CHARS + 120 else []
            cues.append((i, _seconds(found.groups()[:4]), _seconds(found.groups()[4:]), lines))
    dropped: set[int] = set()
    for n, (i, start, end, lines) in enumerate(cues):
        before = cues[n - 1][2] if n else 0.0
        after = cues[n + 1][1] if n + 1 < len(cues) else None
        alone = whole and start - before >= GAP_SECONDS and (after is None or after - end >= GAP_SECONDS)
        edge = start < EDGE_START or (whole and n >= len(cues) - EDGE_LAST) or alone
        if ad(lines, edge):
            dropped.add(i)
    if not dropped:
        return body
    log.info("subtitle advertisements dropped", extra={"cues": len(dropped)})
    return "\n\n".join(p for i, p in enumerate(parts) if i not in dropped).encode()
