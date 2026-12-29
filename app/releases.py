"""Deterministic release matching: which indexer results really are this movie or this episode.

Indexers answer free-text queries loosely (EZTV ignores season numbers and IDs; "Breaking Bad" returns
"The Bad Guys Breaking In"). Every result is therefore verified locally against catalog identity:

* the release name must *start* with the catalog title (normalized), followed only by a year, a
  country tag, an episode/season marker or a quality tag — never by extra title words;
* a year in the name must match the catalog year (±1); a country tag must match the catalog country;
* an IMDb ID published by the indexer overrides name checks when it matches and rejects when it differs;
* movies need a year or a matching IMDb ID (remakes share names); titles that the catalog itself lists
  more than once need a year, country or ID;
* episodes must name the exact season and episode. Season packs and multi-episode files are reported
  as such, never as the single episode.

Matching never uses fuzzy similarity or learned models; every decision has an inspectable reason.
"""

from __future__ import annotations

import math
import re
import unicodedata
from bisect import bisect_left
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any, Literal, NamedTuple

from app import cinema

ReleaseKind = Literal["movie", "episode", "multi", "season", "series"]

COUNTRIES = {
    "us": "united states",
    "usa": "united states",
    "uk": "united kingdom",
    "gb": "united kingdom",
    "au": "australia",
    "nz": "new zealand",
    "ca": "canada",
    "ie": "ireland",
}
LANGUAGES = {
    "french": "French", "truefrench": "French", "vff": "French", "vfq": "French", "vostfr": "French",
    "german": "German", "deutsch": "German", "ger": "German",
    "ita": "Italian", "italian": "Italian",
    "spanish": "Spanish", "spa": "Spanish", "esp": "Spanish", "castellano": "Spanish", "latino": "Spanish",
    "hindi": "Hindi", "tamil": "Tamil", "telugu": "Telugu", "malayalam": "Malayalam", "kannada": "Kannada",
    "rus": "Russian", "russian": "Russian",
    "japanese": "Japanese", "jpn": "Japanese",
    "korean": "Korean", "kor": "Korean",
    "polish": "Polish", "pol": "Polish", "pl": "Polish",
    "portuguese": "Portuguese", "ptbr": "Portuguese",
    "turkish": "Turkish", "nordic": "Nordic", "swedish": "Swedish", "danish": "Danish",
    "chinese": "Chinese", "mandarin": "Chinese", "arabic": "Arabic", "dutch": "Dutch",
}
QUALITY_TOKENS = {
    "2160p", "1080p", "1080i", "720p", "576p", "480p", "360p", "4k", "uhd", "hdr", "hdr10", "dv",
    "bluray", "bdrip", "brrip", "remux", "webdl", "webrip", "web", "hdtv", "dvdrip", "dvd", "xvid", "divx",
    "x264", "x265", "h264", "h265", "hevc", "av1", "amzn", "nf", "dsnp", "hmax", "atvp", "hulu", "pcok",
    "proper", "repack", "internal", "extended", "remastered", "imax", "unrated", "multi", "dual", "complete",
    "hdcam", "cam", "hdts", "telesync", "ts", "tc", "dvdscr", "screener", "10bit", "aac", "dts", "ddp5", "dd5",
}
JUNK = {"sample", "trailer", "teaser", "featurette", "extras", "bonus", "soundtrack", "ost", "behind"}
CAM = {"cam", "hdcam", "camrip", "ts", "hdts", "telesync", "tc", "telecine", "dvdscr", "screener", "scr"}
TIERS = {
    "2160": "4K Ultra HD",
    "1080": "Full HD 1080p",
    "720": "HD 720p",
    "sd": "Standard definition",
    "unknown": "Quality not stated",
    "cam": "Camera recording",
}
TIER_ORDER = ["2160", "1080", "720", "sd", "unknown", "cam"]
_YEAR = re.compile(r"^(19[2-9]\d|20[0-4]\d)$")
# Release separators include underscores, which Python's word boundaries miss.
_GAP = r"[\s.·•,;|:/_+-]*"
# Only fold field punctuation here. NFKC of the whole filename can
# change the spelling and offsets of a catalog title or group credit.
_FIELD_PUNCTUATION = str.maketrans("（）［］｛｝＜＞，／：；｜", "()[]{}<>,/:;|")
_YEAR_DASH = re.compile(r"[^\x00-\x7f](?=(?:19|20)\d{2})|(?<=(?:19|20)\d{2})[^\x00-\x7f]")
_FOLLOWING_YEAR = re.compile(rf"{_GAP}(?:and{_GAP})?[\[(]?(\d{{4}})(?![^\W_])")
_SXXEYY = re.compile(r"^s(\d{1,2})e(\d{1,3})((?:e\d{1,3})*)$")
_EYY = re.compile(r"^e(\d{1,3})$")
_SXX = re.compile(r"^s(\d{1,2})$")
_NXNN = re.compile(r"^(\d{1,2})x(\d{2,3})$")
# Title normalization can collapse Unicode dashes. Accept both joined and
# separated subtitle words, requiring one for "burnt in" (also a title phrase).
_HARD_SUBS = re.compile(
    r"\b(?:(?:hc|hard ?(?:sub(?:title)?s?|subbed|coded)|korsubs?|burned ?in)"
    r"(?: ?sub(?:title)?s?)?|burnt ?in ?sub(?:title)?s?|(?:burnt ?in|hard) ?captions?)\b"
)
_HANDLE = re.compile(r"(?<![^\W_])@(?:(?:team|group)\.)?(?!\d)[^\W_]+(?:[-_](?!\d)[^\W_]+)*")
_ATTACHED_AUDIO = re.compile(r"(?:@|#[.-])(?:eng|english|dual|multi)(?![^\W_])")
# Match the innermost label so a credit cannot consume a separate, nested warning.
_PAIRS = dict(zip("[(【「『<{", "])】」』>}", strict=True))
_TRACK_PART = re.compile(
    r"[\[(【「『<{]([^\[\]()【】「」『』<>{}]{1,80})[\])】」』>}]"
)
_TRANSLATORS = re.compile(r"(?:字幕|翻[译譯])[组組]")
_ENGLISH = {"eng", "english"}
_OTHER_AUDIO = _ENGLISH | {"multi", "dual"}
_AUDIO_COMPOUND = re.compile(r"(?<![^\W_])(eng|english|multi|dual)[-_]([^\W_]+)", re.I)
_GROUP_SUFFIX = re.compile(r"-(?:eng|english|multi|dual)(?=[\s._#-]*(?:$|by(?![^\W_])|[\[\]()【】「」『』<>{}]))", re.I)
_SUB_LABEL = {"sub", "subs", "subtitle", "subtitles", "caption", "captions"}
_SUBTITLES = _SUB_LABEL | {"subbed", "subtitled", "srt", "cc", "napisy", "hi", "sdh", "softsubs"}
_AUDIO_CODECS = {"aac", "ac3", "eac3", "dd", "ddp", "dts", "flac", "truehd", "opus", "mp3", "atmos"}
# Normalization splits AAC2.0 into "aac2" and "0". Use the same vocabulary
# for the title/year boundary, bracket validation and soundtrack context.
_AUDIO_CODECS |= {f"{codec}{channels}" for codec in _AUDIO_CODECS for channels in range(1, 9)}
_AUDIO_MARKERS = _AUDIO_CODECS | {"dub", "dubbed", "audio"}
_TECHNICAL = (QUALITY_TOKENS | _AUDIO_CODECS) - _OTHER_AUDIO
_TRACK_LANGUAGES = LANGUAGES.keys() | _OTHER_AUDIO
_TRACK_WORD = "(?:" + "|".join(map(re.escape, sorted(_TRACK_LANGUAGES))) + ")"
_QUESTIONED_LANGUAGE = re.compile(rf"(?<![^\W_]){_TRACK_WORD}(?=\s*\?)")
_AUDIO_CONTEXT = _TECHNICAL | _TRACK_LANGUAGES | _AUDIO_MARKERS | {"kbps", "mbps", "dl"}
_CAPTION_MODIFIERS = {"soft", "closed", "forced", "only"}
# A region qualifies its adjacent language. A country elsewhere in
# the title still belongs to the identity reader. Never consume a second
# language code (e.g. PL) as an arbitrary two-letter country.
_LOCALE = r"(?:us|usa|uk|gb|ca|au|nz|ie|de|br|mx|es|fr|it|jp|kr|united\s+states|united\s+kingdom)"
_TRACK_LOCALE = re.compile(
    rf"(?<![^\W_])({_TRACK_WORD}[\])】」』>}}]?)"
    rf"\s*(?:\(\s*{_LOCALE}\s*\)|\[\s*{_LOCALE}\s*\]|【\s*{_LOCALE}\s*】|[-_]{_LOCALE}(?![^\W_]))",
    re.I,
)


def _without_locales(text: str) -> str:
    # Keep original offsets for matching a year after a nested field.
    return _TRACK_LOCALE.sub(lambda m: m[1].ljust(len(m[0])), text)


_CAPTION_ITEMS = _TRACK_LANGUAGES | _CAPTION_MODIFIERS | {"|", "and"}
# Field boundaries, defined once. After the title, year and episode marker
# a release name is a row of fields: soundtrack descriptions, caption lists,
# format tags and credits. A bracket already closes a field, and an explicit
# heading with a colon closes one just as well: ``Audio: ENG, ITA`` and
# ``Subs: ENG HI``. The field pass finds those headings once and gives each
# unambiguous field the same closing brackets, so ``_track_field`` reads it
# as self-contained. A caption list can then never lend a language to the
# soundtrack, and a codec-only ``Audio:`` field can never claim one.
#
# The pass is conservative. One unclear end leaves the whole name to the
# reader it had before: a heading inside a bracket or after a permanent
# caption warning (``Hard Subs: ENG``) is skipped, and a list is unclear when
# it runs into a bracket that names a language (``Subtitles: ENG [GER]``),
# into a bare heading (``ENG Subs: GER Subs``), past any separator into
# another caption item (``Subs: GER • ENG``, ``GER (Forced), ENG``), or, for
# a soundtrack, into a caption word or another language (``Audio: ITA /
# ENG.SDH``, ``Audio: ENG and ITA``). Each item it accepts is one the bracket
# reader accepts too (``_CAPTION_ITEMS``, ``_audio_word``), so a closed field
# never loses a word the old reading kept.
#
# Every match runs at a position in the one string; nothing copies a suffix,
# and each joiner check covers only the gap since the previous word (a run of
# "and" is never rescanned), so the pass is linear in the name and inserts two
# characters per field.
_CLOSERS = frozenset(_PAIRS.values())
_MAX_FIELD = 80  # the bracket reader isolates brackets of at most 80 characters
_FIELD_CAPTIONS = (_TRACK_LANGUAGES - {"multi", "dual"}) | _CAPTION_MODIFIERS | {"hi", "sdh", "cc", "srt"}
_FIELD_CAPTION_WORDS = _SUBTITLES | _CAPTION_MODIFIERS
_FIELD_SOUNDTRACK = {"audio", "dual", "multi", "dub", "dubbed", "dubbing"}
_FIELD_WORD = re.compile(r"[^\W_]+")
_FIELD_COLON = re.compile(r"\s*:")
# Joiners inside one list. "and" joins captions only: the bracket reader
# keeps it in a caption field (_CAPTION_ITEMS) but not in a soundtrack.
_CAPTION_JOINER = re.compile(r"(?:[\s,/+&._\-]|and(?![^\W_]))*")
_AUDIO_JOINER = re.compile(r"[\s,/+&._\-]*")
_CONTINUES = re.compile(r"[\s,/+&._\-]*[\[(【「『<{]")  # through joiners into a bracket
_PUNCTUATED = re.compile(r"[^\w\[(【「『<{]*[\[(【「『<{]")  # through any punctuation into a bracket
_BRACKETED = re.compile(r"\s*([\[(【「『<{])([^\[\]()【】「」『』<>{}]{1,80})([\])】」』>}])")
_NEXT_WORD = re.compile(r"[\W_]*([^\W_]+)(\s*:)?")  # past any separator; group 2 marks a heading
_SPACED_WORD = re.compile(r"\s+([^\W_]+)")
_PERMANENT = re.compile(r"(?:hard|hardcoded|burn[te]d?[\W_]*in|burntin)(?:[\W_]+[^\W_]+){0,3}[\W_]*$")


class _Field(NamedTuple):
    role: str  # "audio" or "captions"
    start: int  # heading start
    end: int  # end of the last list item
    languages: tuple[str, ...]
    body: str  # the field as one closed bracket holds it


def _depths(text: str) -> list[int]:
    depth, out = 0, []
    for char in text:
        if char in _PAIRS:
            depth += 1
        out.append(depth)
        if char in _CLOSERS and depth:
            depth -= 1
    return out


def _field_item(word: str, role: str) -> bool:
    if role == "captions":
        return word in _FIELD_CAPTIONS
    return word in _TRACK_LANGUAGES or word in _AUDIO_CODECS or bool(re.fullmatch(r"\d+(?:ch|kbps)?", word))


def _explicit_fields(text: str) -> list[_Field]:
    """The colon-headed fields in ``text`` when every boundary is clear, else none."""
    words = list(_FIELD_WORD.finditer(text))
    depth = _depths(text)
    fields: list[_Field] = []
    k = 0
    while k < len(words):
        head = words[k]
        role = "audio" if head[0] == "audio" else "captions" if head[0] in _SUB_LABEL else ""
        colon = _FIELD_COLON.match(text, head.end()) if role else None
        if not colon or depth[head.start()] or (
            role == "captions" and _PERMANENT.search(text, max(0, head.start() - 40), head.start())
        ):
            k += 1
            continue
        joiner = _CAPTION_JOINER if role == "captions" else _AUDIO_JOINER
        langs: list[str] = []
        items = 0
        end = pos = colon.end()
        gap = pos  # the joiner covers only the stretch since the last word
        j = k + 1
        while j < len(words):
            word = words[j]
            if depth[word.start()] or joiner.fullmatch(text, gap, word.start()) is None:
                break
            gap = word.end()
            if role == "captions" and word[0] == "and":
                j += 1
                continue
            if not _field_item(word[0], role):
                break
            if word.end() - head.start() > _MAX_FIELD:
                return []
            if word[0] in _TRACK_LANGUAGES:
                langs.append(word[0])
            items += 1
            end = word.end()
            j += 1
        k = j
        body = text[head.start():end]
        if not items and role == "captions" and _CONTINUES.match(text, pos):
            # Subtitles: [GER] holds its list in one bracket of caption items.
            inner = _BRACKETED.match(text, pos)
            listed = _FIELD_WORD.findall(inner[2]) if inner and _PAIRS[inner[1]] == inner[3] else []
            if listed and all(w in _FIELD_CAPTIONS for w in listed):
                langs = [w for w in listed if w in _TRACK_LANGUAGES]
                items, end = len(listed), inner.end()
                body = f"{text[head.start():pos].rstrip()} {inner[2].strip()}"
                while k < len(words) and words[k].start() < end:
                    k += 1
            elif _names_language(text, pos):
                return []  # Subtitles: [GER] Forced [ENG] is not one closed list
        if not items or (role == "captions" and not langs):
            continue
        if end - head.start() > _MAX_FIELD or _unclear_end(text, end, role):
            return []
        fields.append(_Field(role, head.start(), end, tuple(langs), body))
    return fields


def _names_language(text: str, pos: int, gap: re.Pattern[str] = _CONTINUES) -> bool:
    """Whether the bracket reached through ``gap`` after ``pos`` names a language."""
    opener = gap.match(text, pos)
    if not opener:
        return False
    start = opener.end() - 1
    close = text.find(_PAIRS[text[start]], start, start + _MAX_FIELD + 2)
    inner = text[start + 1:close if close > 0 else start + 1 + _MAX_FIELD]
    return any(w in _TRACK_LANGUAGES for w in _FIELD_WORD.findall(inner))


def _unclear_end(text: str, end: int, role: str) -> bool:
    """Whether the list that ends at ``end`` could continue past it."""
    if _names_language(text, end):
        return True  # Subtitles: ENG [GER] Forced, Subs: GER, [ENG] (US)
    if role == "captions" and _names_language(text, end, _PUNCTUATED):
        return True  # Subs: SPA — [ITA] [ENG] may still list captions
    follow = _NEXT_WORD.match(text, end)
    word, heading = (follow[1], bool(follow[2])) if follow else ("", False)
    if word in _SUB_LABEL and not heading:
        return True  # postfix chain: ENG Subs: GER Subs
    if role == "audio":
        # Audio: ITA / ENG.SDH, Audio: ITA ENG (Subs), Audio: ENG and ITA
        return not heading and (word in _FIELD_CAPTION_WORDS or word in _TRACK_LANGUAGES or word == "and")
    if word in _FIELD_SOUNDTRACK and not heading:
        return True  # Subtitles: ENG / ENG ITA Dual Audio
    if word in _FIELD_CAPTIONS:
        return True  # Subs: GER • ENG, Subs: GER (Forced), ENG, Subtitles: [GER] SDH, [ENG]
    spaced = _SPACED_WORD.match(text, end)
    return bool(spaced) and not heading and spaced[1] in _AUDIO_CODECS  # Subs: ENG ITA AAC; [AAC 2.0] is its own field


def _close_fields(text: str) -> str:
    """Close each explicit field in one bracket when every boundary is clear."""
    out, last = [], 0
    for f in _explicit_fields(text):
        out += [text[last:f.start], "[", f.body, "]"]
        last = f.end
    out.append(text[last:])
    return "".join(out)
_RES = re.compile(r"^(\d{3,4})[pi]$")


def normalize(text: str) -> str:
    text = text.replace("&", " and ").replace("’", "").replace("'", "").replace("`", "")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _strip_article(tokens: list[str]) -> list[str]:
    return tokens[1:] if len(tokens) > 1 and tokens[0] == "the" else tokens


def _fold_tracks(text: str) -> str:
    """Normalize punctuation before looking for handles or a trailing release group."""
    if text.isascii():
        return text
    return "".join("-" if c == "−" or unicodedata.category(c) == "Pd" else c for c in text)


def _credit(text: str) -> bool:
    """Only a complete, recognizable credit can suppress a warning."""
    text = text.strip().casefold()
    if _TRANSLATORS.search(text) and text.isalnum():
        return True
    if re.fullmatch(r"hardsubbed\s+" + _TRANSLATORS.pattern, text):
        return True
    if re.fullmatch(r"(?:hard[. _-]?subbed|eng|english|multi|dual)[. _-]+(?:team|group)", text):
        return True
    match = re.fullmatch(r"(?:team|group)[. _-]+(.+)", text)
    if not match:
        return False
    name = match[1]
    return name.isalnum() or bool(_HARD_SUBS.fullmatch(re.sub(r"[. _-]+", " ", name)))


def _audio_word(word: str) -> bool:
    return word in _AUDIO_CONTEXT or bool(re.fullmatch(r"\d+(?:kbps|mbps|ch)?", word))


def _mask_handle(match: re.Match[str]) -> str:
    # A hyphenated username ends where technical tags begin. Keep offsets
    # stable for the literal reading, including Unicode dashes.
    name = match[0]
    for part in re.finditer(r"[-_]([^\W_]+)", name):
        if part[1] in _TECHNICAL:
            return "#" * part.start() + name[part.start():]
    return "#" * len(name)


def _permanent_field(words: list[str]) -> bool:
    """A format or language between the warning and its heading belongs to the warning."""
    if words[:2] == ["burnt", "in"]:
        start = 2
    elif words and words[0] in {"hard", "burntin"}:
        start = 1
    else:
        return False
    for token in words[start:]:
        if token in _SUB_LABEL:
            return True
        if token not in _CAPTION_ITEMS and token not in _SUBTITLES:
            break
    return False


def _track_field(match: re.Match[str]) -> str:
    """Isolate self-contained fields before binding free-standing caption headings."""
    if _PAIRS[match[0][0]] != match[0][-1]:
        return match[0]
    words = re.findall(r"[^\W_]+", match[1])
    if _permanent_field(words):
        return " hc " + match[0]
    if not any(w in _TRACK_LANGUAGES for w in words):
        return match[0]
    if any(w in _SUBTITLES for w in words) and all(
        w in _CAPTION_ITEMS or w in _SUBTITLES for w in words
    ):
        # A caption field cannot take a language from another bracket.
        # Keep the heading in a split permanent warning like Hard (Subs ENG).
        before = _fold_tracks(match.string[max(0, match.start() - 32):match.start()])
        if re.search(r"(?:hard|burnt[._ -]*in)[\W_]*$", before):
            return " subs # "
        # Keep the item in the list for an outer heading, e.g.
        # Subtitles: [GER SDH], [ENG]. No language from it is audio.
        # Record English on a closed caption field so it can be
        # distinguished from a preceding bilingual soundtrack.
        return " ~| " if _ENGLISH.intersection(words) else " | "
    if any(w in _AUDIO_MARKERS for w in words) and all(map(_audio_word, words)):
        return "#" + match[0] + "#"
    return match[0]


def _mask_caption_languages(text: str) -> tuple[str, bool, bool]:
    """Assign each caption heading to a list before flattening any punctuation."""
    tokens = list(re.finditer(r"[^\W_]+|[#@|;]", text))
    masked = list(text)
    uncertain = permanent = False

    def word(i: int) -> str:
        return tokens[i][0] if 0 <= i < len(tokens) else ""

    def gap(i: int, j: int) -> str:
        return text[tokens[i].end():tokens[j].start()]

    def hide(i: int) -> None:
        token = tokens[i]
        masked[token.start():token.end()] = "#" * len(token[0])

    # Store each contiguous language run once. A heading can own
    # the list before or after it. Consecutive headings may share a
    # boundary, but must never claim each other's lists.
    boundaries = [-1, *(i for i, t in enumerate(tokens) if t[0] not in _CAPTION_ITEMS), len(tokens)]
    runs = [[j for j in range(a + 1, b) if word(j) in _TRACK_LANGUAGES]
            for a, b in pairwise(boundaries)]
    # A caption list may precede the soundtrack. Look for independent
    # evidence on either side before splitting a list into multiple roles.
    # A run between two caption headings cannot displace the initial
    # soundtrack, no matter how many more caption lists follow.
    last_foreign = -1
    for k, names in enumerate(runs):
        if word(boundaries[k]) in _SUBTITLES and word(boundaries[k + 1]) in _SUBTITLES:
            continue
        for j in names:
            if word(j) in LANGUAGES:
                last_foreign = j
    prior_audio = False
    for k, i in enumerate(boundaries[1:-1]):
        lo, hi = boundaries[k], boundaries[k + 2]
        left, right = runs[k], runs[k + 1]
        if word(i) not in _SUBTITLES:
            # A language field followed by a technical tag or delimiter
            # stands on its own. Keep it across source/codec tags, in
            # either dub order. Already masked captions do not count.
            prior_audio |= any(word(j) in LANGUAGES and masked[tokens[j].start()] != "#" for j in left)
            continue
        next_list = word(hi) in _SUBTITLES
        if word(lo) in {"hard", "burntin"} or (word(lo) == "in" and word(lo - 1) == "burnt"):
            permanent |= i > lo + 1 or word(hi) in _SUB_LABEL
        if not left and not right:
            continue

        # A codec can introduce a soundtrack (AAC ITA) or finish one
        # (ITA AAC 2.0). Only the latter rules out a separate leading label.
        prev = lo
        while word(prev).isdigit():
            prev -= 1
        audio_before = word(prev) == "#" or (
            word(prev) in _AUDIO_MARKERS and word(prev - 1) in _TRACK_LANGUAGES | _AUDIO_MARKERS
        )
        # "Dubbed ITA" starts a soundtrack even after a codec.
        # "ITA Dubbed" ends one. An explicit Audio: starts another.
        audio_heading = word(prev) == "audio" and (
            (word(prev - 1) in {"dual", "multi"} and word(prev - 2) not in _TRACK_LANGUAGES)
            or ":" in gap(prev, prev + 1)
        )
        explicit_audio = audio_heading or (
            word(prev) in {"audio", "dub", "dubbed"} and word(prev - 1) not in _TRACK_LANGUAGES
        )
        if explicit_audio:
            audio_before = False
        # A complete SDH or SRT field stands for a caption item. Do
        # not reach back through it and claim a preceding soundtrack.
        if (word(i - 1) == "|" and len(left) == 1 and word(left[0]) in LANGUAGES
                and not prior_audio and not audio_before and last_foreign < i):
            hide(i)
            continue
        # Assign a heading between two runs. A labelled soundtrack
        # before it stays audio. In "ENG Subs: GER Subs" each heading
        # belongs to the preceding list, regardless of the colon.
        closed = any(word(j) == "|" for j in range(i + 1, hi))
        has_list = bool(right) or closed
        single_track = (len(left) == 1 and word(left[0]) in LANGUAGES
                        and not prior_audio and not audio_before and word(lo) not in _SUBTITLES and last_foreign < hi)
        starts_list = has_list and ":" in gap(i, i + 1) and word(hi) not in _AUDIO_MARKERS
        # Once a leading heading has claimed its list, the next heading
        # can only bind to the right. This includes a format in the middle
        # of a list, as in "Subtitles: [GER] SDH, [ENG]".
        claimed = bool(left) and has_list and (
            word(i) not in _SUB_LABEL or ":" in gap(i, i + 1)
        ) and all(masked[tokens[j].start()] == "#" for j in left)
        # A second colon makes "Subs: ENG, Subs: GER" two prefix
        # fields. Neither owns the audio list before the first heading.
        repeated = (next_list and hi + 1 < len(tokens) and ":" in gap(hi, hi + 1)
                    and word(boundaries[k + 3]) not in _SUBTITLES) and (
            explicit_audio or (not prior_audio and left and word(left[0]) in LANGUAGES)
        )
        leading = not left or claimed or (single_track and has_list) or (
            starts_list and (not next_list or repeated or (explicit_audio and len(left) == 1))
        )
        if (len(left) == 1 and len(right) == 2 and word(right[0]) in LANGUAGES
                and word(right[1]) in _ENGLISH and ":" not in gap(i, i + 1) and not next_list
                and any(c in _PAIRS.values() for c in gap(left[0], i))):
            # A postfix caption field followed by a separate language pair.
            leading = False
        if leading:
            names = right
            if right and word(hi) in _AUDIO_MARKERS:
                # A detached [AAC] after a list is not part of its last
                # language, nor is a marker that introduces the next name.
                separate = any(c in _PAIRS or c in _PAIRS.values() for c in gap(right[-1], hi))
                # A codec after a caption list describes the file. It
                # cannot turn the last caption into an extra soundtrack.
                # Keep an independently labelled dub after a subtitle
                # description, e.g. English.Subs.PL.AC3.
                new_track = word(right[-1]) in LANGUAGES and (
                    word(hi) in {"dub", "dubbed"} or (
                        not prior_audio and (not left or claimed) and last_foreign < hi
                        and not any(c in ",/-" for c in gap(right[-1], hi))
                    )
                )
                # An unbracketed codec-labelled track may follow a
                # completed bracketed caption list.
                if (not prior_audio and not left and len(right) > 1
                        and word(right[-1]) in _ENGLISH and word(hi) in _AUDIO_CODECS):
                    new_track = any(c in _PAIRS.values() for c in gap(right[-2], right[-1]))
                if (word(hi) == "audio" and word(hi - 1) == "dual" and len(right) >= 3
                        and word(hi - 2) in _TRACK_LANGUAGES and word(hi - 3) in _TRACK_LANGUAGES
                        and all(gap(j, j + 1).isspace() for j in (hi - 3, hi - 2))):
                    # A trailing Dual Audio can close a two-language field.
                    names = right[:-3]
                elif new_track and not separate and word(hi + 1) not in _TRACK_LANGUAGES:
                    names = right[:-1]
            # A bare final bracket after a caption list can be another
            # caption or a new track. It cannot confirm either language.
            if names and word(names[-1]) in LANGUAGES:
                other_caption = len(names) > 1 or closed or word(i - 1) == "|" or word(lo) in _SUBTITLES
                if other_caption:
                    start = names[-2] if len(names) > 1 else names[-1] - 1
                    uncertain |= any(c in _PAIRS for c in gap(start, names[-1]))
            if left and audio_before:
                hide(left[-1])
        else:
            names = left
            audio_after = word(hi) == "#" or (word(hi) in _AUDIO_MARKERS and word(hi + 1) in _TRACK_LANGUAGES)
            # An explicit audio heading owns the first item even between
            # repeated caption lists. A preceding codec may instead close
            # a compound audio description like ITA Dubbed AAC 2.0.
            own_first = word(prev) in _AUDIO_MARKERS or next_list or (not right and not audio_after)
            own_first &= explicit_audio or (
                bool(left) and word(left[0]) in LANGUAGES and last_foreign < (hi if next_list else i)
            )
            if len(left) > 1 and not audio_before and own_first:
                # Keep a distinct first field in PL [ENG/GER] Subs or
                # AAC ITA [ENG] Subs, but not in a single joined list.
                between = gap(left[0], left[1])
                # A comma or slash joins languages even across brackets.
                # Preserve a separately labelled soundtrack or an initial
                # foreign-language warning if its meaning is ambiguous.
                separate = (not prior_audio and word(left[0]) in LANGUAGES
                            and any(c in _PAIRS.values() for c in between))
                joined = any(c in between for c in "/,;")
                # A prior dub owns the soundtrack even when quality tags
                # intervene. Do not split off an English caption just
                # because a codec happens to precede the bracketed list.
                if separate or explicit_audio or (not prior_audio and (
                    not joined or word(prev) in _AUDIO_MARKERS
                )):
                    # Preserve both tracks before an independent caption
                    # list, including a repeated English label for subtitles.
                    # "Audio: ITA / ENG, [GER] Subs" ends the audio
                    # field at the first independent bracket. For bare
                    # brackets require a distinct separator after the pair.
                    end_pair = gap(left[1], left[2]) if len(left) > 2 else ""
                    literal_pair = audio_heading and not any(c in _PAIRS for c in between)
                    pair_boundary = any(c in _PAIRS for c in end_pair) and (
                        literal_pair or (separate and not joined and any(c in ",/-·" for c in end_pair))
                    )
                    # A closed caption field such as [GER SDH] is a bracket
                    # too, even after it collapses to a placeholder. It ends
                    # a literal pair like "Audio: ITA / ENG, [GER SDH] Subs"
                    # exactly as [GER Forced] does.
                    pair_boundary |= literal_pair and len(left) == 2 and "|" in gap(left[1], i)
                    english_second = (literal_pair or separate) and word(left[1]) in _ENGLISH and (
                        pair_boundary or any(word(j) in _ENGLISH for j in left[2:]) or "~|" in gap(left[1], i)
                    )
                    english_first = audio_heading and word(left[0]) in _ENGLISH and word(left[1]) in LANGUAGES and (
                        len(left) > 2 or word(i - 1) == "|"
                    )
                    names = left[2:] if english_first or english_second else left[1:]
            if right and not next_list and word(right[0]) in _OTHER_AUDIO and word(hi) not in _AUDIO_MARKERS:
                hide(right[0])
        for j in names:
            hide(j)
        # A resolved heading must not be applied again by the flat reader
        # to the other side. Preserve the words in permanent-caption tags.
        if word(lo) not in {"hard", "in", "burntin"}:
            hide(i)
    return "".join(masked), uncertain, permanent


def _track_views(text: str) -> tuple[list[str], list[str]]:
    """Read the same punctuation twice. Only the second reading interprets bracket context."""
    original = unicodedata.normalize("NFKC", text).casefold().replace("#", " ").replace("~", " ").replace("|", ";")
    original = _without_locales(original)
    original = _close_fields(original)
    original = _TRACK_PART.sub(_track_field, original)
    folded = _fold_tracks(original)

    def label(match: re.Match[str]) -> str:
        words = re.findall(r"[^\W_]+|#+", match[1])
        if "?" in match[1] or _PAIRS[match[0][0]] != match[0][-1] or not all(
            w.startswith("#") or _audio_word(w) for w in words
        ):
            words = ["#" if w in _OTHER_AUDIO else w for w in words]
        # Bare caption headings still qualify a language outside the bracket.
        if words and all(w in _CAPTION_MODIFIERS or w in _SUBTITLES for w in words):
            return " " + " ".join(words) + " "
        return " | " + " ".join(words or ["#"]) + " ~ "

    # Ignore only positively identified names. Preserve a label after a
    # technical word (AAC@KORSUB), even when a handle would look similar.
    uncertain = False

    def mask(match: re.Match[str]) -> str:
        nonlocal uncertain
        if _PAIRS[match[0][0]] != match[0][-1]:
            return match[0]
        if _credit(match[1]):
            return "#" * len(match[0])
        words = re.findall(r"[^\W_]+", match[1])
        if "?" in match[1] and any(w in LANGUAGES for w in words):
            # Retain a caution without offering unconfirmed audio or
            # suppressing permanent caption labels in this bracket.
            uncertain = True
            return re.sub(r"[^\W_]+", lambda m: "#" * len(m[0]) if m[0] in LANGUAGES else m[0], match[0])
        return match[0]

    masked = folded
    permanent = False
    if any(w in _SUBTITLES for w in re.findall(r"[^\W_]+", folded)):
        masked, uncertain, permanent = _mask_caption_languages(folded)
    masked = _TRACK_PART.sub(mask, masked.replace("~", "#").replace("|", "#").replace(";", "#"))
    masked = _HANDLE.sub(_mask_handle, masked)
    if "?" in masked:
        def questioned(match: re.Match[str]) -> str:
            nonlocal uncertain
            uncertain |= match[0] in LANGUAGES
            return "#" * len(match[0])

        masked = _QUESTIONED_LANGUAGE.sub(questioned, masked)
    # Folding dashes preserves offsets. Restore the original spelling outside
    # credits. A credit breaks a phrase and retains the separator before it.
    literal = re.sub(r"#+|[^#]+", lambda m: " credit" if m[0][0] == "#" else original[m.start():m.end()], masked)

    def flat_label(match: re.Match[str]) -> str:
        # Keep explicit bracketed audio such as ENG paired with AAC even
        # when title normalization would join the two words.
        words = re.findall(r"[^\W_]+", match[1])
        if words and words[0] in _OTHER_AUDIO and all(map(_audio_word, words)):
            return " " + " ".join(words) + " "
        return match[0]

    def language_pair(match: re.Match[str]) -> str:
        a, dash, b = match.groups()
        if _fold_tracks(dash) == "-" and ((a in LANGUAGES and b in _ENGLISH) or (a in _ENGLISH and b in LANGUAGES)):
            return f"{a} {b}"
        return match[0]

    plain = _TRACK_PART.sub(flat_label, literal)
    plain = re.sub(r"\b([a-z]+)([^\x00-\x7f])([a-z]+)\b", language_pair, plain)
    flat = normalize(plain).split()
    strict = _ATTACHED_AUDIO.sub(" # ", _GROUP_SUFFIX.sub("", masked))
    strict = _AUDIO_COMPOUND.sub(lambda m: m[0] if _audio_word(m[2]) else "# " + m[2], strict)
    structured = _TRACK_PART.sub(label, strict)
    # A leftover bracket means nested or incomplete metadata. Its outer
    # description is unknown, so it cannot establish additional audio.
    tokens = re.findall(r"[^\W_]+|[|#~]", structured)
    if any(c in structured for c in "[]()【】「」『』<>{}?"):
        tokens = ["#" if word in _OTHER_AUDIO else word for word in tokens]
    if permanent:
        tokens.append("hc")
    # A trailing caption language can be uncertain even when a separate
    # English soundtrack has been positively identified.
    if uncertain:
        english_track = any(
            w in _ENGLISH and (
                (j > 0 and tokens[j - 1] == "audio")
                or (j + 1 < len(tokens) and tokens[j + 1] in _AUDIO_MARKERS)
            )
            for j, w in enumerate(tokens)
        )
        if not english_track:
            tokens.append("?")
    return flat, tokens


def _track_tag(text: str) -> bool:
    """Recognize compound labels before the year without reading words from film aliases."""
    folded = _fold_tracks(unicodedata.normalize("NFKC", text).casefold())
    words = normalize(_HANDLE.sub(_mask_handle, folded))
    if _HARD_SUBS.search(words):
        return True
    tokens = words.split()
    if not any(w in _TRACK_LANGUAGES for w in tokens):
        return False
    # A contributor beside an explicit dub cannot erase that warning.
    # Keep ordinary alias words such as "The Polish Bride" out of audio.
    return all(map(_audio_word, tokens)) or (
        tokens[0] in LANGUAGES and len(tokens) > 1 and tokens[1] in _AUDIO_MARKERS | {"group", "by"}
    )


_LEADING_LABEL = re.compile(
    r"\s*(?:(\[[^\]]{0,80}\]|【[^】]{0,80}】)\s*[-_.]?|(?:www\.)?[a-z0-9-]+\.(?:com|org|net|to|io|me|cc|ws)\s*[-_.]+)\s*",
    re.I,
)


def _track_metadata(words: list[str]) -> bool:
    """Only a complete language, codec or caption field can sit before the year."""
    if _permanent_field(words):
        return True
    # A standalone codec block is also metadata. A year or bitrate
    # alone does not mark a block as audio.
    return any(w in _TRACK_LANGUAGES or w in _AUDIO_CODECS for w in words) and all(
        _audio_word(w) or w in _SUBTITLES or w in _CAPTION_ITEMS for w in words
    )


def _clean_name(name: str, *, labels: list[str] | None = None) -> tuple[str, str | None]:
    """Drop leading [group]/(site) tags and website prefixes; return the name and its file extension."""
    if not name.isascii():
        name = name.translate(_FIELD_PUNCTUATION)
    container = None
    if m := re.search(r"\.(mkv|mp4|m4v|avi|webm|mov|ts|wmv)$", name, re.I):
        container = m.group(1).lower()
        name = name[: m.start()]

    def remember_label(text: str) -> None:
        if labels is not None:
            labels.append(text)

    def remove_alternate(match: re.Match[str]) -> str:
        if _PAIRS[match[0][0]] == match[0].rstrip()[-1] and _track_metadata(normalize(match[1]).split()):
            return match[0]
        if _track_tag(match[1]):
            # Keep the original pair. Repairing a malformed bracket here
            # would turn [Team KORSUB) into a trusted contributor credit.
            remember_label(match[0].strip())
        return " "

    # Walk the original string instead of slicing the remaining name once per tag.
    pos = 0
    while prefix := _LEADING_LABEL.match(name, pos):
        if prefix[1]:
            remember_label(prefix[1])
        pos = prefix.end()
    name = name[pos:]
    # An original/alternate title between the title and the year ("Lantern [Torou] 1977") is not part
    # of the name. Language tags in that spot ("[RUS]") stay: they say which audio it has.
    name = re.sub(
        r"[\[(]([A-Za-z][^\[\]()\d]{0,60})[\])]\s*(?=[\[(]?(?:19|20)\d{2}(?![^\W_]))",
        remove_alternate,
        name,
        count=1,
    )
    return name, container


@dataclass
class Quality:
    resolution: int | None = None
    source: str | None = None
    codec: str | None = None
    audio: str | None = None
    hdr: str | None = None
    bit10: bool = False
    container: str | None = None
    group: str | None = None
    languages: list[str] = field(default_factory=list)
    multi_audio: bool = False
    cam: bool = False
    flags: list[str] = field(default_factory=list)
    uncertain_audio: bool = False
    hdr10: bool = False  # an HDR/HDR10/HDR10+ word in the name: the picture has a base any screen can show

    @property
    def dv_only(self) -> bool:
        """Dolby Vision named without HDR/HDR10/HDR10+ (docs/PICTURE.md "Dolby Vision without HDR10"): most likely
        profile 5, whose picture only a Dolby Vision decoder shows in the right colours; ours scales it green and
        purple. Such a copy is only ever picked by hand (``_manual_reason``)."""
        return self.hdr == "Dolby Vision" and not self.hdr10

    @property
    def tier(self) -> str:
        if self.cam:
            return "cam"
        if self.resolution is None:
            return "sd" if self.source in {"dvd", "xvid"} or self.codec == "xvid" else "unknown"
        if self.resolution >= 2000:
            return "2160"
        if self.resolution >= 1000:
            return "1080"
        if self.resolution >= 700:
            return "720"
        return "sd"


def _prefix_end(raw: str, prefix: list[str]) -> int:
    """Locate the matched title in the source before changing punctuation."""
    return bisect_left(range(len(raw) + 1), len(" ".join(prefix)), key=lambda i: len(normalize(raw[:i])))


def _metadata_start(raw: str, prefix: list[str]) -> int:
    """Skip trailing punctuation on the matched title, country or year only."""
    end = _prefix_end(raw, prefix)
    # Normalization ends at the last letter. Walk the punctuation left
    # behind, stopping before a real metadata field or uploader handle.
    while prefix and end < len(raw):
        char = raw[end]
        if char in _PAIRS:
            close = end + 1
            while close < len(raw) and raw[close].isspace():
                close += 1
            if close == len(raw) or raw[close] != _PAIRS[char]:
                break
            end = close + 1
        elif char != "@" and (char.isspace() or unicodedata.category(char)[0] in "PS"):
            end += 1
        else:
            break
    return end


def _track_suffix(raw: str, after: list[str], prefix: list[str], labels: list[str]) -> tuple[list[str], list[str]]:
    """Read only the suffix, using the original title, year and country boundary."""
    if (
        not labels and raw.isascii() and not any(c in raw for c in "[(@<{?/,")
        and not any(w in _SUBTITLES for w in after)
        and not _GROUP_SUFFIX.search(raw) and not _AUDIO_COMPOUND.search(raw)
    ):
        return after, after
    # The Unicode track reader and title matcher count words differently
    # (e.g. & becomes "and" only in the title). Find the end before folding.
    suffix = raw[_metadata_start(raw, prefix):] if after else ""
    # The title matcher keeps numbered aliases for identity. Ignore their
    # words only in the soundtrack view, leaving codecs and labels intact.
    alias = re.match(r"\s*[\[(]([a-zA-Z][^\[\]()]{0,60})[\])]\s*(?=[\[(]?(?:19|20)\d{2}(?![^\W_]))", suffix)
    if alias and not _track_metadata(normalize(alias[1]).split()) and not _track_tag(alias[1]):
        suffix = suffix[alias.end():]
    flat, strict = _track_views(suffix)
    if labels:
        # Never join a phrase from opposite ends of the name.
        front, structured = _track_views(" ".join(labels))
        return [*front, "#", *flat], [*structured, "#", *strict]
    return flat, strict


def _episode_audio(words: list[str]) -> list[str]:
    """A prose episode title between an episode marker and quality cannot confirm extra audio."""
    start = next((i + 1 for i, w in enumerate(words) if _SXXEYY.match(w) or _NXNN.match(w)), None)
    if start is None:
        return words
    end = next((i for i in range(start, len(words)) if words[i] in _TECHNICAL), len(words))
    if any(not _audio_word(w) and w not in {"|", "~", "#"} for w in words[start:end]):
        words = words.copy()
        for i in range(start, end):
            if words[i] in _OTHER_AUDIO and (i == start or words[i - 1] != "|"):
                words[i] = "#"
    return words


def _read_tracks(q: Quality, tokens: list[str]) -> bool:
    # An opening | and closing ~ delimit audio labels ([PL] [Sub ENG]), but they do not break
    # subtitle phrases (Hard (Subs), [ENG] subtitles). A credit (#) breaks both.
    context = []
    for i, tok in enumerate(tokens):
        if tok in {"|", "~"}:
            continue
        if not tok.isascii():
            # Keep an explicit warning in HC中字. Never infer ENG from a name
            # with non-Latin letters, or a track from a translator credit.
            plain = normalize(tok)
            if not _TRANSLATORS.search(tok) and (plain in LANGUAGES or _HARD_SUBS.fullmatch(plain)):
                tok = plain
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        prev = tokens[i - 1] if i else ""
        if tok == "?":
            q.uncertain_audio = True
        if tok in LANGUAGES:
            if nxt in _CAPTION_MODIFIERS and i + 2 < len(tokens):
                nxt = tokens[i + 2]
            # In "English Subs PL AC3", the codec starts a new audio description.
            # An explicit audio heading owns its language even when a
            # subtitle heading starts immediately after it.
            audio = prev == "audio" or nxt in _AUDIO_MARKERS or (prev not in _SUBTITLES and nxt not in _SUBTITLES)
            if audio and LANGUAGES[tok] not in q.languages:
                q.languages.append(LANGUAGES[tok])
        context.append(tok)

    other_audio = False
    for i, tok in enumerate(context):
        if tok not in _OTHER_AUDIO:
            continue
        prev = context[i - 1] if i else ""
        nxt = context[i + 1] if i + 1 < len(context) else ""
        if nxt in _CAPTION_MODIFIERS and i + 2 < len(context):
            nxt = context[i + 2]
        if prev in _SUBTITLES or nxt in _SUBTITLES or nxt in {"team", "group"}:
            continue
        if tok not in _ENGLISH or q.languages:
            other_audio = True
    if _HARD_SUBS.search(" ".join(context)) and "Hardcoded subtitles" not in q.flags:
        q.flags.append("Hardcoded subtitles")
    return other_audio


def parse_quality(
    tokens: list[str], container: str | None, raw: str, *, tracks: tuple[list[str], list[str]] | None = None
) -> Quality:
    q = Quality(container=container)
    joined = " " + " ".join(tokens) + " "
    for i, tok in enumerate(tokens):
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if m := _RES.match(tok):
            q.resolution = q.resolution or int(m.group(1))
        elif tok in {"4k", "uhd"}:
            q.resolution = q.resolution or 2160
        if tok == "remux":
            q.source = "remux"
        elif tok in {"bluray", "bdrip", "brrip", "bdremux"} or (tok == "blu" and nxt == "ray"):
            q.source = q.source or "bluray"
        elif tok == "webdl" or (tok == "web" and nxt == "dl"):
            q.source = q.source if q.source == "remux" else "webdl"
        elif tok == "webrip":
            q.source = q.source or "webrip"
        elif tok == "web":
            q.source = q.source or "web"
        elif tok in {"hdtv", "pdtv", "hdtvrip"}:
            q.source = q.source or "hdtv"
        elif tok in {"dvdrip", "dvd", "dvd5", "dvd9"}:
            q.source = q.source or "dvd"
        if tok in {"x265", "h265", "hevc"} or (tok == "h" and nxt == "265"):
            q.codec = "hevc"
        elif tok in {"x264", "h264", "avc"} or (tok == "h" and nxt == "264"):
            q.codec = q.codec or "h264"
        elif tok == "av1":
            q.codec = "av1"
        elif tok in {"xvid", "divx"}:
            q.codec = "xvid"
        elif tok == "vp9":
            q.codec = "vp9"
        if tok in {"dv", "dovi"} or (tok == "dolby" and nxt == "vision"):
            q.hdr = "Dolby Vision"
        elif tok.startswith("hdr") and tok in {"hdr", "hdr10", "hdr10plus", "hdr10p"}:
            q.hdr = q.hdr or "HDR"
            q.hdr10 = True
        if tok in {"10bit", "hi10p"} or (tok == "10" and nxt == "bit"):
            q.bit10 = True
        if tok == "truehd" or tok == "atmos":
            q.audio = "truehd" if tok == "truehd" else q.audio or "atmos"
        elif tok.startswith("dts"):
            q.audio = q.audio if q.audio == "truehd" else "dts"
        elif tok.startswith(("ddp", "eac3")) or tok == "dd+":
            q.audio = q.audio or "eac3"
        elif re.fullmatch(r"(?:dd\d?|ac3)", tok):
            q.audio = q.audio or "ac3"
        elif tok.startswith("aac"):
            q.audio = q.audio or "aac"
        elif tok in {"opus", "flac", "mp3"}:
            q.audio = q.audio or tok
        if tok in CAM:
            q.cam = True
        if tok in {"proper", "repack"}:
            q.flags.append(tok.upper())
    # Warnings from either reading survive. Both must support extra audio.
    flat, strict = tracks or (tokens, tokens)
    flat_audio = _read_tracks(q, flat)
    strict_audio = flat_audio if strict is flat else _read_tracks(q, strict)
    q.multi_audio = flat_audio and strict_audio
    if q.container is None and " mp4 " in joined:
        q.container = "mp4"
    if q.codec == "xvid" and q.container is None:
        q.container = "avi"
    m = re.search(r"-([A-Za-z0-9][A-Za-z0-9_]{1,24})\)?\s*$", raw) or re.search(
        r"\(([A-Za-z][A-Za-z0-9]{2,24})\)\s*$", raw
    )
    if m:
        q.group = m.group(1)
    return q


def compatibility(q: Quality) -> dict[str, Any]:
    """Browser playback estimate. Files the browser can't decode are converted on the fly (app/transcode.py)."""
    issues = []
    if q.codec == "hevc":
        issues.append("HEVC video")
    # AV1 and VP9 decode in Chrome, but only H.264 (and HEVC for Safari) is copied into the HLS stream, and these
    # releases come in MKV: the server re-encodes them. They were described as "Common H.264 video" (round-2 audit).
    if q.codec in {"av1", "vp9"} and q.container != "webm":
        issues.append({"av1": "AV1 video", "vp9": "VP9 video"}[q.codec])
    if q.codec == "xvid" or q.container == "avi":
        issues.append("older AVI/XviD format")
    if q.bit10 and q.codec != "hevc":
        issues.append("10-bit video")
    if q.audio in {"dts", "truehd", "atmos"}:
        issues.append({"dts": "DTS", "truehd": "Dolby TrueHD", "atmos": "Dolby Atmos"}[q.audio] + " audio")
    if q.source == "remux":
        issues.append("disc remux")
    if q.hdr == "Dolby Vision":
        issues.append("Dolby Vision video")
    partial = q.audio in {"eac3", "ac3"}
    if issues:
        apple = (
            " iPhone and Safari often can't play AV1 directly either."
            if q.codec == "av1"
            else " Safari and iPhone can play HEVC directly; other browsers get the re-encoded stream."
            if q.codec == "hevc" and len(issues) == 1
            else ""
        )
        return {
            "level": "external",
            "label": "Converted for browser",
            "reason": "Uses " + ", ".join(issues) + ", so the server re-encodes it while you watch (uses more CPU)."
            + apple,
        }
    if q.codec in {"av1", "vp9"}:  # WebM: plays directly in Chrome and Firefox, not reliably on Apple devices
        return {
            "level": "likely",
            "label": "Plays in most browsers",
            "reason": f"{q.codec.upper()} video in WebM plays directly in Chrome and Firefox; "
            "iPhone and Safari often need it re-encoded.",
        }
    if q.container == "mp4" and q.codec in {"h264", None} and q.audio in {"aac", "mp3", None}:
        return {"level": "browser", "label": "Plays in your browser", "reason": "Standard MP4 with H.264 video."}
    if partial:
        return {
            "level": "likely",
            "label": "Plays in most browsers",
            "reason": "Dolby Digital audio is converted to AAC on the fly so every browser has sound.",
        }
    if q.codec is None:
        return {
            "level": "likely",
            "label": "Plays in most browsers",
            "reason": "The video format isn't stated; most releases like this are H.264 and are repackaged for your "
            "browser with no quality loss.",
        }
    return {
        "level": "likely",
        "label": "Plays in most browsers",
        "reason": "Common H.264 video, repackaged for your browser on the fly with no quality loss.",
    }


def availability(seeders: int | None) -> dict[str, str]:
    if seeders is None:
        return {"level": "unknown", "label": "Availability unknown"}
    if seeders == 0:
        return {"level": "none", "label": "No one sharing right now"}
    if seeders < 5:
        return {"level": "slow", "label": "Few sources · may be slow"}
    if seeders < 20:
        return {"level": "good", "label": "Good availability"}
    return {"level": "fast", "label": "Widely available"}


@dataclass
class Target:
    kind: Literal["movie", "series"]
    imdb_id: str
    title: str
    year: str = ""
    country: str = ""
    aliases: list[str] = field(default_factory=list)
    ambiguous: bool = False  # the catalog lists another title with the same name
    season: int | None = None
    episode: int | None = None

    @property
    def years(self) -> tuple[int, int] | None:
        found = [int(y) for y in re.findall(r"(?:19|20)\d\d", self.year)]
        if not found:
            return None
        return found[0], found[-1] if len(found) > 1 else found[0]

    def variants(self) -> list[tuple[list[str], bool]]:
        """Title token variants and whether the variant alone is too generic to confirm identity."""
        seen: dict[tuple[str, ...], bool] = {}
        for name in [self.title, *self.aliases]:
            base = re.sub(r"\s*\((?:19|20)\d\d\)\s*$", "", name)
            base = re.sub(r"\s*\((?:us|uk|au|nz|ca)\)\s*$", "", base, flags=re.I)
            tokens = _strip_article(normalize(base).split())
            if tokens:
                seen.setdefault(tuple(tokens), False)
            if ":" in base and self.kind == "movie":
                head = _strip_article(normalize(base.split(":", 1)[0]).split())
                if len(head) >= 2:
                    seen.setdefault(tuple(head), True)  # e.g. "Star Wars" for "Star Wars: A New Hope"
        return sorted(((list(k), v) for k, v in seen.items()), key=lambda kv: -len(kv[0]))


@dataclass
class Match:
    kind: ReleaseKind
    seasons: list[int]
    episodes: list[int]
    confidence: Literal["id", "strong", "title"]
    reason: str
    quality: Quality
    year_differs: bool = False  # the release names a different year: never picked without the viewer choosing


@dataclass
class Rejection:
    category: Literal["wrong_title", "wrong_episode", "wrong_kind", "ambiguous", "junk"]
    reason: str


def _markers(tokens: list[str]) -> tuple[list[int], list[int], bool, int | None]:
    """(seasons, episodes, complete_series, first_marker_index)."""
    seasons: list[int] = []
    episodes: list[int] = []
    saw_complete = False
    first: int | None = None
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        m = _SXXEYY.match(tok)
        if m and not episodes:
            first = i if first is None else first
            seasons = [int(m.group(1))]
            eps = [int(m.group(2)), *(int(e) for e in re.findall(r"\d+", m.group(3)))]
            j = i + 1
            while j < len(tokens) and (e := _EYY.match(tokens[j])):
                eps.append(int(e.group(1)))
                j += 1
            episodes = list(range(min(eps), max(eps) + 1)) if len(eps) > 1 else eps
            i = j
            continue
        if (m := _NXNN.match(tok)) and not episodes and not seasons:
            first = i if first is None else first
            seasons, episodes = [int(m.group(1))], [int(m.group(2))]
        elif tok in {"season", "seasons", "series"} and nxt.isdigit() and int(nxt) < 60 and not episodes:
            first = i if first is None else first
            start = int(nxt)
            end = start
            k = i + 2
            if k < len(tokens) and tokens[k] in {"to", "and"}:
                k += 1
            if k < len(tokens) and tokens[k].isdigit() and start < int(tokens[k]) < 60:
                end = int(tokens[k])
            seasons = sorted({*seasons, *range(start, end + 1)})
            if k + 1 < len(tokens) and tokens[k] == "episode" and tokens[k + 1].isdigit():
                episodes = [int(tokens[k + 1])]
            elif i + 3 < len(tokens) and tokens[i + 2] == "episode" and tokens[i + 3].isdigit():
                episodes = [int(tokens[i + 3])]
        elif (m := _SXX.match(tok)) and not episodes:
            first = i if first is None else first
            start = int(m.group(1))
            end = start
            if (r := _SXX.match(nxt)) and int(r.group(1)) > start:
                end = int(r.group(1))
            elif nxt.isdigit() and start < int(nxt) < 60 and len(nxt) <= 2:
                end = int(nxt)
            seasons = sorted({*seasons, *range(start, end + 1)})
        elif tok == "complete":
            first = i if first is None else first
            saw_complete = True
        i += 1
    # "Complete" without any season number means the whole series; with one it is just that season.
    complete = saw_complete and not seasons and not episodes
    return seasons, episodes, complete, first


def _boundary(tok: str) -> bool:
    return bool(
        _YEAR.match(tok) or _SXXEYY.match(tok) or _SXX.match(tok) or _NXNN.match(tok) or _RES.match(tok)
        or tok in QUALITY_TOKENS or tok in COUNTRIES or tok in LANGUAGES
        or tok in {"season", "seasons", "series", "complete", "aka", "collection"}
    )


def normalize_imdb(value: str | None) -> str | None:
    if not value:
        return None
    digits = re.sub(r"\D", "", value)
    return f"tt{int(digits):07d}" if digits and int(digits) > 0 else None


def _pre_year_audio_length(name: str, prefix: list[str]) -> int:
    """Consume a contiguous run of audio labels between the matched title and year."""
    # Find the title boundary once. Re-normalizing the growing prefix for
    # every bracket was quadratic for long names with many unrelated tags.
    end = _metadata_start(name, prefix)
    folded = _without_locales(_fold_tracks(name))
    for part in _TRACK_PART.finditer(folded, end):
        if not re.fullmatch(_GAP, folded[end:part.start()]):
            break
        if _PAIRS[part[0][0]] != part[0][-1]:
            break
        words = normalize(part[1]).split()
        if not _track_metadata(words):
            break
        end = part.end()
        year = _FOLLOWING_YEAR.match(folded, end)
        if year and _YEAR.fullmatch(year[1]):
            return len(normalize(name[:year.start(1)]).split()) - len(prefix)
    return 0


def match_release(
    name: str, target: Target, *, imdb_id: str | None = None, strict: bool = True
) -> Match | Rejection:
    """Decide whether ``name`` is the target title (and episode). ``strict=False`` is for local files."""
    labels: list[str] = []
    cleaned, container = _clean_name(name, labels=labels)
    # Preserve separators on either side of a year before the title
    # normalizer can join it to a title, source or resolution.
    if not cleaned.isascii():
        cleaned = _YEAR_DASH.sub(lambda m: _fold_tracks(m[0]), cleaned)
    tokens = normalize(cleaned).split()
    if not tokens:
        return Rejection("wrong_title", "Empty release name")
    reported = normalize_imdb(imdb_id)
    if reported and reported != target.imdb_id:
        return Rejection("wrong_title", f"Indexer identifies it as a different title ({reported})")
    id_backed = reported == target.imdb_id
    body = _strip_article(tokens)
    rest: list[str] | None = None
    generic = False
    for variant, needs_year in target.variants():
        if body[: len(variant)] == variant:
            rest, generic = body[len(variant) :], needs_year
            break
    if rest is None and not id_backed:
        return Rejection("wrong_title", "Name doesn’t start with the title")
    rest = rest if rest is not None else body
    year: int | None = None
    year_differs: int | None = None
    country: str | None = None
    # Start the normal year and country checks after the track tag, without
    # deleting its language, codec or bitrate from the quality reader.
    offset = 0
    if rest and any(c in cleaned for c in _PAIRS):
        # A country before the metadata belongs to the title boundary.
        region = int(rest[0] in COUNTRIES)
        offset = _pre_year_audio_length(cleaned, tokens[:len(tokens) - len(rest) + region])
        if region and offset:
            country, rest = rest[0], rest[1:]
    i = offset
    while i < len(rest) and i < offset + 3:
        tok = rest[i]
        if _YEAR.match(tok) and year is None:
            year = int(tok)
        elif tok in COUNTRIES and country is None:
            country = tok
        else:
            break
        i += 1
    # A year right after the title ends it: words after it are tags ("1962 (Horror) 1080p"), not more title.
    if rest[i:] and not _boundary(rest[i]) and not id_backed and year is None:
        return Rejection("wrong_title", "Name continues with other title words")
    after = rest if offset else rest[i:]
    if any(tok in JUNK for tok in rest[i:i + 8]):
        return Rejection("junk", "Sample, trailer or extras")
    span = target.years
    if year is not None and span and not id_backed:
        # A year beside the title names the film's release or the show's first season. Local files may
        # also carry a later air year, so they accept any year within the show's run.
        low, high = span
        upper = high if target.kind == "series" and not strict else low
        if not low - 1 <= year <= upper + 1:
            if target.ambiguous or target.kind != "movie" or abs(year - low) > YEAR_SLACK:
                return Rejection("wrong_title", f"Year {year} doesn’t match {target.year}")
            # No other notable film has this name and the years are close: the catalog probably
            # lists a re-release or festival year.
            year_differs = year
    if country and not id_backed:
        expected = target.country.lower()
        if expected and COUNTRIES[country] not in expected:
            return Rejection("wrong_title", f"{country.upper()} version of a different show")
    tracks = _track_suffix(cleaned, after, tokens[:len(tokens) - len(after)], labels)
    if target.kind == "series":
        tracks = tracks[0], _episode_audio(tracks[1])
    quality = parse_quality(after, container, cleaned, tracks=tracks)
    seasons, episodes, complete, _first = _markers(after)
    # Indexers can tag a remake with the original's IMDb ID (seen live: "D O A 1988" for D.O.A., 1949), so a
    # film year far from the catalog's is flagged even when ID-backed. Play never picks such a copy by itself.
    far_year = bool(target.kind == "movie" and year is not None and span and abs(year - span[0]) > YEAR_SLACK)
    odd_year = bool(year_differs) or far_year
    confidence: Literal["id", "strong", "title"] = (
        "id" if id_backed else "strong" if (year is not None or country is not None) and not year_differs else "title"
    )
    if target.kind == "movie" and (episodes or seasons or complete):
        return Rejection("wrong_kind", "TV episode or season, not the film")
    if strict and not id_backed:
        if target.kind == "movie" and year is None:
            return Rejection("ambiguous", "No year to tell it apart from other films with this name")
        if generic and year is None:
            return Rejection("ambiguous", "Shortened title without a year")
        if target.ambiguous and confidence == "title":
            return Rejection("ambiguous", "Several shows share this name; release doesn’t say which")
    reason = {
        "id": "IMDb ID confirmed by the indexer",
        "strong": "Title" + (f", year {year}" if year else "") + (f", {country.upper()}" if country else ""),
        "title": f"Exact title; year {year_differs} differs from the catalog's"
        if year_differs
        else "Exact title match",
    }[confidence]
    if target.kind == "movie":
        return Match("movie", [], [], confidence, reason, quality, year_differs=odd_year)
    if target.season is None:
        if episodes:
            kind: ReleaseKind = "episode" if len(episodes) == 1 else "multi"
        else:
            kind = "series" if complete or len(seasons) > 1 else "season" if seasons else "series"
        if not seasons and not complete and strict:
            return Rejection("wrong_episode", "No season or episode in the name")
        return Match(kind, seasons, episodes, confidence, reason, quality, year_differs=odd_year)
    if target.episode is None and episodes:
        return Rejection("wrong_episode", "Individual episode, not a season pack")
    if episodes:
        if seasons != [target.season] or target.episode not in episodes:
            label = f"S{seasons[0]} E{episodes[0]}" if seasons else "another episode"  # round 13: one form
            return Rejection("wrong_episode", f"Different episode ({label})")
        return Match("episode" if len(episodes) == 1 else "multi", seasons, episodes, confidence, reason, quality,
                     year_differs=odd_year)
    if seasons:
        if target.season not in seasons:
            return Rejection("wrong_episode", "Different season")
        return Match("season" if len(seasons) == 1 else "series", seasons, [], confidence, reason, quality,
                     year_differs=odd_year)
    if complete:
        return Match("series", [], [], confidence, reason, quality, year_differs=odd_year)
    return Rejection("wrong_episode", "No season or episode in the name")


# --------------------------------------------------------------------------- ranking and grouping

YEAR_SLACK = 8  # years a unique film title's release year may differ from the catalog's
RES_POINTS = {"1080": 100, "2160": 82, "720": 80, "sd": 45, "unknown": 35, "cam": -250}
SOURCE_POINTS = {"bluray": 10, "webdl": 10, "webrip": 6, "web": 6, "hdtv": 0, "dvd": -5, "remux": -12}


def info_hash(magnet: str | None) -> str | None:
    if magnet and (m := re.search(r"xt=urn:btih:([0-9A-Za-z]{32,40})", magnet)):
        return m.group(1).lower()
    return None


def describe(q: Quality) -> str:
    parts = [
        {"remux": "Blu-ray remux", "bluray": "Blu-ray", "webdl": "Web download (WEB-DL)", "webrip": "Web rip",
         "web": "Web release", "hdtv": "TV broadcast", "dvd": "DVD"}.get(q.source or "", ""),
        q.hdr or "",
        {"hevc": "HEVC", "h264": "H.264", "av1": "AV1", "xvid": "XviD", "vp9": "VP9"}.get(q.codec or "", ""),
        {"truehd": "TrueHD", "atmos": "Atmos", "dts": "DTS", "eac3": "Dolby Digital+", "ac3": "Dolby Digital",
         "aac": "AAC", "opus": "Opus", "flac": "FLAC", "mp3": "MP3"}.get(q.audio or "", ""),
    ]
    return " · ".join(p for p in parts if p)


# "Web release", not "Streaming" (user team day 2): on the rights question and Play's wait line, "Full HD 1080p ·
# Streaming" read as "it is streaming now". The source is where the copy was made: a streaming service's web release.
PLAIN_SOURCE = {"remux": "Blu-ray", "bluray": "Blu-ray", "webdl": "Web release", "webrip": "Web release",
                "web": "Web release", "hdtv": "TV broadcast", "dvd": "DVD"}


def member_label(q: Quality, match: Match) -> str:
    """Plain words for members (contract "Member-safe release label"): quality, source and scope, built from the
    parsed quality and the match, never from the release name, group, indexer or codec jargon."""
    scope = ""
    if match.kind == "series":
        scope = "Every season"
    elif match.kind == "season" and match.seasons:
        seasons = sorted(set(match.seasons))
        scope = (f"Whole season {seasons[0]}" if len(seasons) == 1
                 else f"Seasons {seasons[0]}–{seasons[-1]}")
    elif match.kind == "multi" and match.episodes:
        scope = f"{len(match.episodes)} episodes"
    return " · ".join(p for p in [TIERS[q.tier], PLAIN_SOURCE.get(q.source or "", ""), scope] if p)


def score(match: Match, seeders: int | None, english: bool) -> float:
    """The quality ranking "Get missing episodes" breaks its last tie by (``routers.library``). Day 29: no size term;
    size is weighed once, by bitrate, where Get & play picks (``_lighter``)."""
    q = match.quality
    points = RES_POINTS[q.tier] + SOURCE_POINTS.get(q.source or "", 0)
    points += {"browser": 40, "likely": 25, "external": 0}[compatibility(q)["level"]]
    if seeders == 0:
        points -= 400
    elif seeders:
        # One or two sources often never finish; a well-seeded lower tier is the better "watch soon" pick.
        points += min(40.0, 12 * math.log2(1 + seeders)) - (30 if seeders < 3 else 10 if seeders < 5 else 0)
    if not english:
        points -= 80
    points += {"id": 10, "strong": 4, "title": 0}[match.confidence]
    points += 2 if "PROPER" in q.flags or "REPACK" in q.flags else 0
    points -= 6 if "Hardcoded subtitles" in q.flags else 0
    points -= 8 if match.kind == "multi" else 0
    return round(points, 2)


def language_label(q: Quality) -> tuple[str, bool]:
    """Human language note and whether the release is usable for an English-speaking viewer."""
    foreign = list(q.languages)
    if q.multi_audio:
        return ("Multiple audio languages" + (f" incl. {', '.join(foreign)}" if foreign else "")), True
    if foreign:
        return f"{', '.join(foreign)} audio", False
    if q.uncertain_audio:
        return "Check audio language", False
    return "", True


def build_release(result: Any, match: Match) -> dict[str, Any]:
    q = match.quality
    language, english = language_label(q)
    seeders = result.seeders
    return {
        "key": info_hash(result.magnet_url) or f"{normalize(result.title)}:{(result.size_bytes or 0) >> 20}",
        "title": result.title,
        "provider": result.provider,
        "provider_name": result.provider_name,
        "indexer": getattr(result, "indexer", None),
        "torrent_url": result.torrent_url,
        "magnet_url": result.magnet_url,
        "size_bytes": result.size_bytes,
        "seeders": seeders,
        "leechers": result.leechers,
        "published": result.published,
        "kind": match.kind,
        "seasons": match.seasons,
        "episodes": match.episodes,
        "tier": q.tier,
        "tier_label": TIERS[q.tier],
        "member_label": member_label(q, match),
        "summary": describe(q),
        "language": language,
        "languages": list(q.languages),
        "english": english,
        "compat": compatibility(q),
        "availability": availability(seeders),
        "confidence": {"level": match.confidence, "reason": match.reason, "year_differs": match.year_differs},
        "quality": {
            "resolution": q.resolution, "source": q.source, "codec": q.codec, "audio": q.audio, "hdr": q.hdr,
            "bit10": q.bit10, "container": q.container, "group": q.group, "flags": q.flags, "dv_only": q.dv_only,
        },
        "score": score(match, seeders, english),
    }


def dedupe(releases: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for r in releases:
        current = merged.get(r["key"])
        if current is None:
            merged[r["key"]] = {**r, "sources": [r["indexer"] or r["provider_name"]]}
            continue
        source = r["indexer"] or r["provider_name"]
        if source not in current["sources"]:
            current["sources"].append(source)
        if (r["seeders"] or 0) > (current["seeders"] or 0):
            merged[r["key"]] = {**r, "sources": current["sources"]}
        # The same bytes may have different names in two indexes. Keep the best source,
        # but never let a less informative name erase a warning for the same copy.
        best = merged[r["key"]]
        other = r if best is current else current
        if not best.get("language") and other.get("language"):
            best.update({k: other[k] for k in ("language", "languages", "english")})
        if "Hardcoded subtitles" in other.get("quality", {}).get("flags", []):
            quality = best.get("quality", {})
            flags = quality.get("flags", [])
            if "Hardcoded subtitles" not in flags:
                best["quality"] = {**quality, "flags": [*flags, "Hardcoded subtitles"]}
    return list(merged.values())


# The language a film was made in, by its first production country. Anything not listed (the
# US, the UK, unknown) means English is the only audio we look for.
COUNTRY_LANGUAGE = {
    "Soviet Union": "Russian", "Russia": "Russian", "France": "French", "Germany": "German",
    "West Germany": "German", "Austria": "German", "Italy": "Italian", "Spain": "Spanish",
    "Mexico": "Spanish", "Argentina": "Spanish", "Japan": "Japanese", "South Korea": "Korean",
    "Korea": "Korean", "China": "Chinese", "Hong Kong": "Chinese", "Taiwan": "Chinese", "India": "Hindi",
    "Poland": "Polish", "Brazil": "Portuguese", "Portugal": "Portuguese", "Turkey": "Turkish",
    "Sweden": "Swedish", "Denmark": "Danish", "Netherlands": "Dutch",
}
GOOD_SEEDERS = 5
RESOLUTION_PREFERENCE = ["1080", "720", "2160", "sd", "unknown"]  # 4K is huge; only when nothing else


def original_language(country: str) -> str | None:
    return COUNTRY_LANGUAGE.get(country.split(",")[0].strip()) if country else None


# Day 32, round 2 of the stranger walkthrough: "Recommended" for Night of the Living Dead (1968) was "[colorised, 4k,
# 60FPS]" (its "4k" the only resolution among the Internet Archive's plain copies), and a 58 GB copy waited behind it.
# A copy tagged as made into something else (colourised, upscaled, frame-interpolated, "AI enhanced") goes after the
# film as made, from any source. A frame rate alone is no tag (#412 review N2: Gemini Man, The Hobbit and Billy Lynn
# were made at 60, 48 and 120 fps).
ALTERED = re.compile(r"(?<![a-z])(colou?ri[sz](ed|ation)|upscal\w*|interpolat\w*|ai[ ._-]?(enhanced|upscaled?))"
                     r"(?![a-z])", re.IGNORECASE)
# The size rule is the bundled public-domain sources' only (#412 review S1, the lead): an archive.org item is every
# format of the film in one torrent, so its size says little about its picture. An indexer's 60-95 GB UHD remux is a
# real disc and keeps its place. Never when the runtime is unknown (a guess makes any remux look huge).
HUGE_MBPS = 80.0


def altered(r: dict[str, Any], prefer: str = "balanced", runtime: str = "") -> bool:
    """A copy tagged colourised, upscaled or interpolated; or, from a bundled public-domain source with a known runtime
    and except for "Prefer best quality", one above HUGE_MBPS."""
    if ALTERED.search(str(r.get("title") or "")):
        return True
    if prefer == "quality" or runtime_minutes(runtime, r.get("kind") or "") is None:
        return False
    from app.grab import bundled_ids  # here: app.grab reads the sources at its import

    rate = bitrate(r, runtime) if r.get("provider") in bundled_ids() else None
    return rate is not None and rate > HUGE_MBPS


_MIB = 1024 * 1024
_GIB = 1024 * _MIB
# Standard BitTorrent creator piece-size thresholds (total torrent bytes -> power-of-2 piece length).
_PIECE_THRESHOLDS: tuple[tuple[int, int], ...] = (
    (512 * _MIB, 512 * 1024),
    (1 * _GIB, 1 * _MIB),
    (4 * _GIB, 2 * _MIB),
    (8 * _GIB, 4 * _MIB),
    (16 * _GIB, 8 * _MIB),
    (32 * _GIB, 16 * _MIB),
)
_MAX_ESTIMATED_PIECE = 32 * _MIB
GIANT_PIECE_BYTES = 16 * _MIB  # >= 16 MiB pieces force 48-96 MiB minimum opening + tail downloads
PIECE_CACHE_MAX = 512  # strictly bounded in-memory LRU: info_hash -> observed piece_length (bytes)
_HASH_RE = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_piece_sizes: OrderedDict[str, int] = OrderedDict()


def note_piece_size(digest: str | None, piece_bytes: int | None) -> None:
    """Record an observed real torrent piece_length (bytes) for ``digest`` in a bounded in-memory LRU.
    Only called from real household torrent metadata (never private browsing warms)."""
    if not isinstance(digest, str) or isinstance(piece_bytes, bool) or not isinstance(piece_bytes, int):
        return
    if piece_bytes <= 0:
        return
    key = digest.strip().lower()
    if not _HASH_RE.fullmatch(key):
        return
    _piece_sizes[key] = piece_bytes
    _piece_sizes.move_to_end(key)
    while len(_piece_sizes) > PIECE_CACHE_MAX:
        _piece_sizes.popitem(last=False)


def learned_piece_bytes(digest: str | None) -> int | None:
    """Previously observed real piece_length (bytes) for ``digest``, or None."""
    if not isinstance(digest, str):
        return None
    key = digest.strip().lower()
    value = _piece_sizes.get(key)
    if value is not None:
        _piece_sizes.move_to_end(key)
    return value


def _release_hash(r: dict[str, Any]) -> str | None:
    """Validated lowercase hex info_hash for ``r``, if any (never titles or paths)."""
    for candidate in (r.get("info_hash"), info_hash(r.get("magnet_url")), r.get("key")):
        if isinstance(candidate, str):
            key = candidate.strip().lower()
            if _HASH_RE.fullmatch(key):
                return key
    return None


def _explicit_piece_bytes(r: dict[str, Any]) -> int | None:
    """Explicit positive integer piece length on ``r``, if any (ignoring booleans and non-integers)."""
    for key in ("piece_length", "piece_size"):
        value = r.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return None


def _known_piece_bytes(r: dict[str, Any]) -> int | None:
    """Explicit piece length on ``r``, else a previously observed real piece length for its info_hash."""
    if (explicit := _explicit_piece_bytes(r)) is not None:
        return explicit
    return learned_piece_bytes(_release_hash(r))


def torrent_size_bytes(r: dict[str, Any]) -> int | None:
    """Total torrent byte size (whole season/series pack size when derived from a pack, else ``size_bytes``)."""
    pack = r.get("pack")
    if isinstance(pack, dict):
        psize = pack.get("size_bytes")
        if isinstance(psize, int) and not isinstance(psize, bool) and psize > 0:
            return psize
    size = r.get("size_bytes")
    if isinstance(size, int) and not isinstance(size, bool) and size > 0:
        return size
    return None


def estimated_piece_bytes(r: dict[str, Any]) -> int | None:
    """Explicit or learned torrent piece length when known, else the standard BitTorrent creator estimate."""
    if (known := _known_piece_bytes(r)) is not None:
        return known
    total = torrent_size_bytes(r)
    if total is None or total <= 0:
        return None
    for ceiling, piece in _PIECE_THRESHOLDS:
        if total <= ceiling:
            return piece
    return _MAX_ESTIMATED_PIECE


def _is_pack(r: dict[str, Any]) -> bool:
    return bool(r.get("pack")) or r.get("kind") in {"season", "series"}


def _is_multi_season(r: dict[str, Any]) -> bool:
    return r.get("kind") == "series" or len(r.get("seasons") or ()) > 1


def _pack_tier(r: dict[str, Any]) -> int:
    """Opening-overhead tier: 0 for single files (<16 MiB pieces), 1 for compact single-season packs (<=8 MiB pieces),
    2 for giant (>=16 MiB pieces) or multi-season packs."""
    if not _is_pack(r):
        known = _known_piece_bytes(r)
        return 2 if (known is not None and known >= GIANT_PIECE_BYTES) else 0
    piece = estimated_piece_bytes(r)
    if _is_multi_season(r) or (piece is not None and piece >= GIANT_PIECE_BYTES):
        return 2
    return 1


def _pack_overhead_bytes(r: dict[str, Any]) -> int:
    """Size-equivalent opening penalty for packs and giant-piece torrents. Single movies/episodes without known
    >=16 MiB piece metadata get 0 (preserving ``test_balanced_is_todays_ranking``)."""
    known_piece = _known_piece_bytes(r)
    if not _is_pack(r):
        if known_piece is None or known_piece < GIANT_PIECE_BYTES:
            return 0
        return int((16.0 if known_piece >= 32 * _MIB else 6.0) * _GIB)
    piece = estimated_piece_bytes(r)
    if piece is None:
        overhead = 3.0 * _GIB
    elif piece <= 2 * _MIB:
        overhead = 1.0 * _GIB
    elif piece <= 4 * _MIB:
        overhead = 1.5 * _GIB
    elif piece <= 8 * _MIB:
        overhead = 3.0 * _GIB
    elif piece <= 16 * _MIB:
        overhead = 6.5 * _GIB
    else:
        overhead = 16.5 * _GIB
    if _is_multi_season(r):
        overhead += 8.0 * _GIB
    return int(overhead)


def effective_start_size(r: dict[str, Any]) -> int | None:
    """File size plus pack/piece-overhead penalty for fast-opening copy ranking (None when size is unknown)."""
    size = r.get("size_bytes")
    if size is None or size <= 0:
        return None
    return int(size) + _pack_overhead_bytes(r)


DV_ONLY_WARNING = "Colours may look wrong (Dolby Vision only)"


def _manual_reason(r: dict[str, Any], original: str | None, ours: str | None, film_rule: bool = True) -> str:
    """A manual choice stays available even when automatic playback must pass it over. Dolby Vision without HDR10
    (``Quality.dv_only``) too: below every copy shown in the right colours, in every pick path, with its warning.
    A WEB/BluRay-labelled copy of a film still only in cinemas (``cinema.mark``: ``r["cinema"]``) too, unless
    ``film_rule`` is False (is it held back by that rule alone?)."""
    quality = r.get("quality") or {}
    languages = r.get("languages") or []
    parts: list[str | None] = []
    if "Hardcoded subtitles" in quality.get("flags", []):
        parts = [r.get("language"), "Subtitles can’t be turned off"]
    elif not r["english"] and original not in languages and ours not in languages:
        parts = [r.get("language") or "Check audio language"]
    if quality.get("dv_only"):
        parts.append(DV_ONLY_WARNING)
    if film_rule and r.get("cinema"):
        parts.append(f"{cinema.WORDS}. {cinema.SENTENCE}")
    return " · ".join(filter(None, parts))


def _pick_order(r: dict[str, Any], original: str | None, prefer: str = "balanced",
                ours: str | None = None) -> tuple[bool, bool, bool, int]:
    """Watchable language first, then someone sharing it, then 5+ sharing, then the smallest opening-weighted file.
    Day 31 (``prefer``, ``ours``: Settings' Get & play preferences, ``preferences``): the last place is the most
    shared, or the biggest file (best quality), instead; a copy tagged with the household's language (``ours``) is
    watchable too. Slice 2: giant multi-season/16-32 MiB-piece packs are penalized against comparable single-episode
    and compact-pack releases in balanced/smaller modes."""
    seeds = r["seeders"]
    understood = not _manual_reason(r, original, ours)
    size = effective_start_size(r) or 1 << 62
    last = -(seeds or 0) if prefer == "seeders" else -(r["size_bytes"] or 0) if prefer == "quality" else size
    return (not understood, seeds == 0, not (seeds or 0) >= GOOD_SEEDERS, last)


# Day 31 (docs/LIBRARY-CARETAKER.md "Get & play preferences"): the administrator's one choice for the household, kept
# in the settings table by app/caretaker.py and set here at start and on each change. "balanced" is the rule above,
# unchanged (tests/test_d31_caretaker.py's guard). ``language``: the household's language, or None (English, or the
# choice off); English adds nothing, as an untagged copy already counts as English.
PREFERENCES = ("balanced", "smaller", "seeders", "quality")
_RESOLUTION_BY = {"smaller": ["720", "1080", "sd", "2160", "unknown"],
                  "quality": ["2160", "1080", "720", "sd", "unknown"]}
LANGUAGE_NAMES = {"fr": "French", "de": "German", "it": "Italian", "es": "Spanish", "hi": "Hindi", "ru": "Russian",
                  "ja": "Japanese", "ko": "Korean", "pl": "Polish", "pt": "Portuguese", "tr": "Turkish",
                  "sv": "Swedish", "da": "Danish", "zh": "Chinese", "ar": "Arabic", "nl": "Dutch"}
preferences: dict[str, str | None] = {"prefer": "balanced", "language": None}


def prefer(choice: str, language: str | None) -> None:
    """Set the household's Get & play preference (``PREFERENCES``) and language code (None: none)."""
    preferences.update(prefer=choice if choice in PREFERENCES else "balanced",
                       language=LANGUAGE_NAMES.get(language or ""))


# Day 27 lead decision: a Recommended copy with fewer sharing it than this is weak. Day 29 P0: exactly 10 is not weak
# (films whose first copy had 10-19 seeders were ready in a median 30.2 s, as with 20+; 5-9 took 50.1 s).
WEAK_SEEDERS = 10
# #1262 r1: a copy of the Recommended one's tier goes ahead of the lower tiers under "Prefer best quality" only with
# this many sharing: the race's own line for a partner worth starting first (race.RACE_MIN_SEEDERS)
LEAD_TIER_SEEDERS = 5
HEALTHY_TIMES, HEALTHY_SEEDERS = 5, 20  # a weak lead gives way to one with 5 times as many and at least 20 ...
LIGHTER_TIMES, LIGHTER_SHARE = 3, 0.6  # day 29: or 3 times as many (and 20) on a file at most 60 % of its size ...
SAME_SIZE = 1.1  # ... day 29 P0: or of its own tier at most 10 % bigger (smallest-first led by a few MB)


def _far_healthier(r: dict[str, Any], lead: dict[str, Any], same_tier: bool) -> bool:
    """Day 29 (docs/GET-AND-PLAY.md "Day 29: the lighter healthy copy"): Riptide sometimes picked bigger files with
    fewer seeders. The real-download measures show it: a 2.0 GB 1080p with 6 seeders led over a 0.83 GB 720p with 25,
    and took 61-162 s. A smaller file needs fewer bytes for the same seconds of film, so it counts as seeders do. Day
    29 P0: a copy of the lead's tier and about its size is the same bytes at the same quality, so 3 times the seeders
    do (a 1.85 GB 1080p with 7 led a 1.86 GB one with 26)."""
    seeds, weak = r["seeders"] or 0, lead["seeders"] or 0
    if seeds < HEALTHY_SEEDERS:
        return False
    size, heavy = r["size_bytes"], lead["size_bytes"]
    return seeds >= HEALTHY_TIMES * weak or (
        bool(size and heavy) and seeds >= LIGHTER_TIMES * weak
        and size <= (SAME_SIZE if same_tier else LIGHTER_SHARE) * heavy)


def _promote(choice: dict[str, Any], r: dict[str, Any]) -> dict[str, Any]:
    """``choice`` with ``r`` as its release; the one it replaces stays listed as an alternate."""
    if r is not choice["release"]:
        rest = [a for a in choice["alternates"] if a is not r]
        choice["alternates"], choice["release"] = [choice["release"], *rest], r
    return choice


# Day 29 lead decision (ROADMAP; docs/GET-AND-PLAY.md "Day 29: the lighter healthy copy"): in Get & play, starting fast
# beats the last bit of file size within good quality. The real-download measures' films were ready in a median 29-30 s
# up to 4 Mbit/s and 47-69 s above it, at any tier and seeder count; their 1080p copies ran a median 2.24 Mbit/s.
HEAVY_MBPS = 4.5  # a lead above this (2x the typical 1080p) ...
LIGHT_SHARE = 0.5  # ... gives way to an HD copy at most this share of its bitrate (and not heavy itself)
LIGHT_FLOOR_MBPS = 0.6  # review: nor below this (a 0.15 GB "720p" film with 500 seeders is a fake or a cut rip)
WEAK_CONVERTED_MBPS = 2 * HEAVY_MBPS  # day 30: a weak, converted lead's far healthier as-is copy may be this heavy
HD = ("1080", "720")  # good quality: never sd, unknown or a cam (day 27), nor 4K (start cost; 0 of 3 measured wins)
FALLBACK_MINUTES = {"movie": 103, "episode": 49}  # production's catalog medians (470 films, 134 shows), runtime unknown


_ISO_RUNTIME = re.compile(r"P(?:\d+D)?T(?:(\d+)H)?(?:(\d+)M)?(?:\d+(?:\.\d+)?S)?$", re.I)
_CLOCK_RUNTIME = re.compile(r"(\d+):([0-5]\d)(?::[0-5]\d)?$")
_UNIT_RUNTIME = re.compile(r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m)(?![a-z])", re.I)
_HOURS_THEN_BARE = re.compile(r"(\d+)\s*(?:hours?|hrs?|h)\s*(\d{1,2})$", re.I)  # "1h50": its minutes unmarked


# Day 30 (Riptide round 4): a runtime outside this range for its kind is the catalog's mistake, not the film's. A series
# read "1 min" in production (getplay-d12528f BUG-runtime-1min.md): every copy then looked 49 times heavier.
PLAUSIBLE_MINUTES = {"movie": (10, 600), "episode": (3, 300)}


def runtime_minutes(runtime: str, kind: str = "") -> int | None:
    """The catalog's runtime in whole minutes, or None when it gives none, or (``kind`` "movie" or "episode", day 30)
    a number outside PLAUSIBLE_MINUTES. Production's catalog writes "154 min" (603 of
    623 cached titles on 2026-12-02; 2 series write "16S min"), but a source may write "1h 50min", "2h", "1:50" or ISO
    "PT1H50M". Day 29 P0 round 2: only the first number was read, so "1h 50min" was 1 minute, and every copy of that
    title looked 110 times heavier to ``_lead`` and to the race's bitrate (``watch``). Seconds are dropped. Only the
    first of several runtimes ("90 min / 1h 30min", "100 min, 110 min") is read (the desk's NIT: they were added up)."""
    text = re.split(r"[/,;|(]", runtime or "", maxsplit=1)[0].strip()
    if m := _ISO_RUNTIME.match(text):
        minutes = int(m.group(1) or 0) * 60 + int(m.group(2) or 0)
    elif m := _HOURS_THEN_BARE.match(text) or _CLOCK_RUNTIME.match(text):
        minutes = int(m.group(1)) * 60 + int(m.group(2))
    elif units := _UNIT_RUNTIME.findall(text):
        minutes = round(sum(float(n) * (60 if u[0].lower() == "h" else 1) for n, u in units))
    else:
        minutes = int(m.group(1)) if (m := re.match(r"(\d+)", text)) else 0
    low, high = PLAUSIBLE_MINUTES.get(kind, (1, 1 << 30))
    return minutes if low <= minutes <= high else None


def bitrate(r: dict[str, Any], runtime: str = "") -> float | None:
    """A film's or one episode's Mbit/s: its size over the catalog's runtime (``runtime_minutes``, a plausible one), or
    FALLBACK_MINUTES. None for a pack, several episodes in one file, or no size."""
    minutes = FALLBACK_MINUTES.get(r.get("kind") or "")
    if not r.get("size_bytes") or minutes is None:
        return None
    minutes = runtime_minutes(runtime, r.get("kind") or "") or minutes
    return r["size_bytes"] * 8 / (minutes * 60) / 1e6


def _slow(r: dict[str, Any], runtime: str) -> list[str]:
    """What makes a copy start slowly: ``weak`` (fewer than WEAK_SEEDERS sharing it), ``heavy`` (above HEAVY_MBPS) and
    ``converted`` (``start_cost``: converted at play, or above 1080p)."""
    rate = bitrate(r, runtime)
    return [why for why, yes in (("weak", (r["seeders"] or 0) < WEAK_SEEDERS),
                                 ("heavy", rate is not None and rate > HEAVY_MBPS),
                                 ("converted", start_cost(r) > 0)) if yes]


def _sooner(r: dict[str, Any], tier: str, lead: dict[str, Any], lead_tier: str, slow: list[str],
            runtime: str) -> list[str]:
    """Why ``r`` (of ``tier``) starts sooner than the slow tier lead, or [] when it doesn't. It must be no slower in any
    way: as well shared (5 at least, 10 at most needed), no costlier to start, and neither heavy nor below
    LIGHT_FLOOR_MBPS (a fake or a cut rip). And it must cure one of the lead's slownesses: ``healthier`` than a weak
    lead (``_far_healthier``), ``lighter`` than a heavy one (LIGHT_SHARE of its bitrate at most), or ``direct``: it
    plays as it is where the lead must be converted, and is well shared itself (WEAK_SEEDERS). Only ``healthier``
    reaches below HD (a weak 720p's SD copy, as on day 27)."""
    seeds, rate = r["seeders"] or 0, bitrate(r, runtime)
    # Day 30: at most WEAK_SEEDERS needed (was 20): films were ready in a median 30.2 s with 10-19 seeders and 33-35 s
    # with 20+, so a 12-seeder episode that plays as it is starts as soon as a 21-seeder one that must be converted
    # (getplay-d12528f: 3 of 11 pack episodes kept such a converted lead).
    if seeds < max(GOOD_SEEDERS, min(lead["seeders"] or 0, WEAK_SEEDERS)) or start_cost(r) > start_cost(lead):
        return []
    healthier = "weak" in slow and _far_healthier(r, lead, tier == lead_tier)
    # Day 30 (the lead): a lead both weak and converted is the slowest start; a far healthier copy that plays as it is
    # may replace it though heavy, up to WEAK_CONVERTED_MBPS (3064: 2.39 GB, 6 seeders, converted, against 7.75 GB,
    # 57 seeders, 8.1 Mbit/s, as it is). A remux-sized copy stays out.
    ceiling = (WEAK_CONVERTED_MBPS if healthier and {"weak", "converted"} <= set(slow) and start_cost(r) == 0
               else HEAVY_MBPS)
    if rate is not None and not LIGHT_FLOOR_MBPS <= rate <= ceiling:
        return []
    gains = ["healthier"] if healthier else []
    if tier in HD and rate is not None:  # desk review: no size or a pack: nothing says it isn't heavy or a fake
        heavy = bitrate(lead, runtime)
        if "heavy" in slow and heavy is not None and rate <= LIGHT_SHARE * heavy:
            gains.append("lighter")
        if start_cost(r) < start_cost(lead) and seeds >= WEAK_SEEDERS:
            gains.append("direct")
    return gains


# #297 (docs/GET-AND-PLAY.md "Day 51: a big opening gives way within best quality"). The private swarm at production's
# slow 2.45 MB/s (an 8 MiB head plus the index guess's 2 tail pieces): 1 MiB pieces 5.4 s, 4 MiB 9.0 s, 16 MiB 23.6 s.
QUICK_PIECE_BYTES = 4 * _MIB  # a quick copy's pieces, and a pack's that truly starts as fast, at most this


def _big_opening(r: dict[str, Any]) -> bool:
    """A copy whose opening is big: a season or series pack, or 16 MiB pieces (GIANT_PIECE_BYTES; the real piece size
    when known, else the estimate: over 16 GiB). ``_as_fast`` keeps a compact pack that starts as fast."""
    return _is_pack(r) or (estimated_piece_bytes(r) or 0) >= GIANT_PIECE_BYTES


def picture_rank(r: dict[str, Any]) -> int:
    """HDR as part of the tier: 0 none (or Dolby Vision only, which ours shows in the wrong colours), 1 HDR, 2 Dolby
    Vision with an HDR base."""
    q = r.get("quality") or {}
    return 0 if not q.get("hdr") or q.get("dv_only") else 2 if q["hdr"] == "Dolby Vision" else 1


def _quick(r: dict[str, Any], lead: dict[str, Any], runtime: str, picture: bool = True) -> bool:
    """A copy that starts quickly: one file (not a pack), well shared (WEAK_SEEDERS), no costlier to start than the
    lead, pieces of QUICK_PIECE_BYTES at most, not below LIGHT_FLOOR_MBPS (a fake or a cut rip), and (``picture``)
    the lead's HDR or better (``picture_rank``)."""
    piece, rate = estimated_piece_bytes(r), bitrate(r, runtime)
    return (not _is_pack(r) and (r["seeders"] or 0) >= WEAK_SEEDERS and start_cost(r) <= start_cost(lead)
            and piece is not None and piece <= QUICK_PIECE_BYTES and (rate is None or rate >= LIGHT_FLOOR_MBPS)
            and (not picture or picture_rank(r) >= picture_rank(lead)))


def _as_fast(lead: dict[str, Any], r: dict[str, Any]) -> bool:
    """The pack ``lead`` truly starts as fast as ``r``: one season, pieces of QUICK_PIECE_BYTES at most, as well shared
    (up to HEALTHY_SEEDERS) and no costlier to start."""
    piece = estimated_piece_bytes(lead)
    return (_is_pack(lead) and not _is_multi_season(lead) and piece is not None and piece <= QUICK_PIECE_BYTES
            and min(lead["seeders"] or 0, HEALTHY_SEEDERS) >= min(r["seeders"] or 0, HEALTHY_SEEDERS)
            and start_cost(lead) <= start_cost(r))


def _lead(choices: list[dict[str, Any]], best: dict[str, Any], original: str | None, runtime: str,
          prefer: str = "balanced", ours: str | None = None) -> dict[str, Any]:
    """The copy-rank rule (docs/GET-AND-PLAY.md "Day 29 P0: one copy-rank rule"): fast start first, within good
    quality. The tier lead (``best``) stays Recommended unless it starts slowly (``_slow``: weak, heavy or converted)
    and a copy of acceptable quality starts sooner (``_sooner``): its tier or the one just below (never unknown or a
    cam: day 27), watchable audio, not another year. Of those, the first enough shared (HEALTHY_SEEDERS: above it the
    swarm isn't the bottleneck), then the least start cost, the better tier, the most shared. One pass from the tier
    lead, so no swap is counted from another swap's pick (a heavy 1080p never ends as SD). The choice records ``why``
    (``tier``, or the swap's gains joined by "+") and, when the tier lead was slow, ``slow``, for the press's stages
    line (``watch.note_play_candidates``). Returns the choice to recommend, with that copy as its release. Day 31:
    "Prefer best quality" (``prefer``) never gives way to a lower tier. #297: a lead whose opening is big
    (``_big_opening``) is slow ("opening"), and a ``_quick`` copy of its own tier leads (why "quick"), unless the lead
    is a compact pack that truly starts as fast (``_as_fast``). With no such copy the big one stays, and the best
    quick copy of the tier below is named in ``quick_other`` (its title): Play's "Taking a while — try another version"
    starts that one in one tap."""
    lead = best["release"]
    slow = _slow(lead, runtime)
    # #297: under best quality, a big opening is a slow start too; the lead gives way only within its own tier
    opening = prefer == "quality" and _big_opening(lead)
    if opening:
        slow.append("opening")
    below = None if prefer == "quality" else TIER_ORDER[TIER_ORDER.index(best["tier"]) + 1] if best[
        "tier"] in TIER_ORDER[:-3] else None

    def gains_of(r: dict[str, Any], tier: str) -> list[str]:
        sooner = _sooner(r, tier, lead, best["tier"], slow, runtime)
        return ["quick", *sooner] if opening and _quick(r, lead, runtime) else sooner

    pool = [(c, r, gains) for c in choices if slow and c["tier"] in (best["tier"], below)
            and c["tier"] not in ("unknown", "cam") for r in (c["release"], *c["alternates"])
            if r is not lead and not _pick_order(r, original, prefer, ours)[0]
            and not (r.get("confidence") or {}).get("year_differs") and not altered(r, prefer, runtime)
            and (gains := gains_of(r, c["tier"]))]
    choice, why = best, "tier"
    if pool:
        if opening:  # best quality, one tier: a quick copy first, then well shared, the bigger file
            key = lambda p: (p[2][0] == "quick", picture_rank(p[1]),  # noqa: E731
                             min(p[1]["seeders"] or 0, HEALTHY_SEEDERS), -start_cost(p[1]), -_pack_tier(p[1]),
                             p[1]["seeders"] or 0, p[1]["size_bytes"] or 0)
        else:
            key = lambda p: (min(p[1]["seeders"] or 0, HEALTHY_SEEDERS), -start_cost(p[1]),  # noqa: E731
                             -RESOLUTION_PREFERENCE.index(p[0]["tier"]), -_pack_tier(p[1]),
                             p[1]["seeders"] or 0, p[0] is best)
        c, r, gains = max(pool, key=key)
        if not (opening and gains == ["quick"] and _as_fast(lead, r)):  # a compact pack that truly starts as fast
            choice, why = _promote(c, r), "+".join(gains)
    choice["why"] = why
    if opening and why == "tier" and best["tier"] in TIER_ORDER[:-3]:
        # #297: the big one stays Recommended; the quick copy of the tier below is offered openly, one tap away
        lower = TIER_ORDER[TIER_ORDER.index(best["tier"]) + 1]
        quick = [r for c in choices if c["tier"] == lower for r in (c["release"], *c["alternates"])
                 if not _pick_order(r, original, prefer, ours)[0] and not altered(r, prefer, runtime)
                 and not (r.get("confidence") or {}).get("year_differs") and _quick(r, lead, runtime, picture=False)]
        if quick:
            choice["quick_other"] = max(quick, key=lambda r: (min(r["seeders"] or 0, HEALTHY_SEEDERS),
                                                              r["seeders"] or 0))["title"]
    if slow:
        choice["slow"] = "+".join(slow)
    # Day 30: the Recommended copy's Mbit/s (a heavy pick shows), and a catalog runtime set aside as implausible
    if (rate := bitrate(choice["release"], runtime)) is not None:
        choice["mbps"] = round(rate, 2)
    kind = lead.get("kind") or ""
    if runtime_minutes(runtime) is not None and runtime_minutes(runtime, kind) is None and kind in PLAUSIBLE_MINUTES:
        choice["runtime_ignored"] = True
    return choice


def start_cost(r: dict[str, Any]) -> int:
    """How soon a copy starts (app.js ``startCost``): 2 when it plays only after converting, 1 above 1080p."""
    return (2 if (r.get("compat") or {}).get("level") == "external" else 0) + (
        1 if ((r.get("quality") or {}).get("resolution") or 0) > 1080 else 0)


def _play_key(r: dict[str, Any], original: str | None, prefer: str = "balanced",
              ours: str | None = None) -> tuple[bool, bool, int, int, int, float]:
    """Day 27b (docs/GET-AND-PLAY.md "Day 27: the partner copy, held state and the add's force start"): the order Get
    & play tries the copies after the Recommended one in, its partner (the copy started alongside a held or slow one)
    first. Production's re-measure (getplay-d27b, 23 partners): picked by start cost and size alone, 6 had one listed
    seeder, and one sent nothing in 245 s. So the healthy-copy rule's line (``WEAK_SEEDERS``, as ``_healthier``):
    watchable audio, not a cam, then a copy at least that well shared before a weak one; then, as before, the one that
    starts soonest and the smaller file. Weak copies go best shared first. A copy whose source lists no seeder count
    (desk review) is neither: it goes after the well shared and before the weak, as nothing says it is weak. Day 31
    (``prefer``): "Prefer more sources" tries the most shared first after that line, "Prefer best quality" the
    bigger file first."""
    seeds = r["seeders"]
    weak = seeds is not None and seeds < WEAK_SEEDERS
    share = 2 if weak else 1 if seeds is None else 0
    size = r["size_bytes"] if prefer == "quality" else effective_start_size(r)
    cost, more = start_cost(r), -seeds if weak else 0
    if prefer == "seeders":
        cost, more = -(seeds or 0), cost
    last = float("inf") if size is None else -size if prefer == "quality" else size
    return (_pick_order(r, original, prefer, ours)[0], r["tier"] == "cam", share, cost, more, last)


def group(releases: list[dict[str, Any]], max_alternates: int = 25, country: str = "",
          runtime: str = "", prefer: str | None = None, language: str | None = None,
          film: str | None = None, title: Any = None) -> list[dict[str, Any]]:
    """One choice per quality tier, each led by its easiest-to-watch release. The recommendation:

    1. skip cams, releases nobody is sharing, and audio in neither English nor the film's language;
    2. if some have 5+ seeders, only consider those;
    3. take the best resolution up to 1080p (4K only when nothing else is left);
    4. of those, the smallest file, because it starts soonest;
    5. a lead that starts slowly (weak, heavy by the catalog's ``runtime``, or converted) gives way to a copy of
       acceptable quality that starts sooner (``_lead``).

    Day 31: ``prefer`` and ``language`` (a language's name, ``LANGUAGE_NAMES``), the household's Get & play preferences
    when None (``preferences``): "smaller" takes 720p before 1080p; "seeders" the most shared of a tier; "quality" the
    best resolution and the biggest file of it; a copy tagged with ``language`` goes first among copies as watchable,
    alive and well shared (round 2, the desk's S3: never ahead of a difference in those, so a dead copy in the
    household's language can't lead a tier).

    ``film`` (an IMDb id, films only) and its ``title``: a film still only in cinemas (``cinema``) has its WEB/BluRay
    labelled copies pushed down as manual choices with the words; ``anyway`` marks those held back by that rule alone.
    """
    cinema.mark(releases, film, title)
    prefer = prefer or preferences["prefer"] or "balanced"
    ours = language if language is not None else preferences["language"]
    original = original_language(country)
    ranks = _RESOLUTION_BY.get(prefer, RESOLUTION_PREFERENCE)

    def mine(r: dict[str, Any]) -> bool:
        return ours is not None and ours not in r.get("languages", [])

    tiers: dict[str, list[dict[str, Any]]] = {}
    def pick(r: dict[str, Any]) -> tuple[Any, ...]:
        order = _pick_order(r, original, prefer, ours)
        return (*order[:2], altered(r, prefer, runtime), order[2], mine(r), order[3])

    for r in sorted(releases, key=pick):
        tiers.setdefault(r["tier"], []).append(r)
    choices = []
    for tier in TIER_ORDER:
        items = tiers.get(tier)
        if not items:
            continue
        choices.append({
            "tier": tier,
            "label": TIERS[tier],
            "release": items[0],
            "alternates": items[1 : 1 + max_alternates],
            "count": len(items),
        })
    # Each tier's lead is its best candidate, so ranking the leads ranks everything.
    order = {c["tier"]: _pick_order(c["release"], original, prefer, ours) for c in choices}
    candidates = [c for c in choices if c["tier"] != "cam" and order[c["tier"]][:2] == (False, False)]
    candidates = [c for c in candidates if not altered(c["release"], prefer, runtime)] or candidates  # day 32
    healthy = [c for c in candidates if not order[c["tier"]][2]] or candidates
    if healthy:
        best = _lead(choices, min(healthy, key=lambda c: ranks.index(c["tier"])), original, runtime, prefer, ours)
        best["recommended"] = True
        # The chooser lists choices in this order: 4K sat above the Recommended one (round-2 audit).
        choices.sort(key=lambda c: not c.get("recommended"))
    # Day 27b: each copy's place in Get & play's order: the Recommended copy, then ``_play_key``. The web
    # (``playCandidates``) and the TV (``entertainment.play_order``) sort by it, so the rule lives here once.
    lead = next((c["release"] for c in choices if c.get("recommended")), None)
    listed = [r for c in choices for r in (c["release"], *c["alternates"])]
    # Getplay lead 1 (docs/notes/get-and-play/quality-partners.md): under "Prefer best quality" the copies of the
    # Recommended one's tier come next, ahead of the start cost that ranked every 1080p copy above them. The race's
    # partners (``race.partners``) and Get & play's next tries both read this order. A lower tier still comes after,
    # by the paths and timing it has today. #1262 r1 (the desk's blocker): only a lead-tier copy shared by
    # LEAD_TIER_SEEDERS or more; one with fewer or no count goes by 27b's rule, as a lower tier does, or a stalled
    # lead spent the web's next two tries on dead or unlisted 4K copies ahead of well shared 1080p ones.
    def other_tier(r: dict[str, Any]) -> bool:
        if prefer != "quality" or lead is None:
            return False
        return r.get("tier") != lead.get("tier") or (r.get("seeders") or 0) < LEAD_TIER_SEEDERS

    def play(r: dict[str, Any]) -> tuple[Any, ...]:
        key = _play_key(r, original, prefer, ours)
        # watchable, not a cam, the film as made (day 32: ``altered``), the lead's tier (best quality), well shared;
        # then the language
        return (r is not lead, *key[:2], altered(r, prefer, runtime), other_tier(r), key[2], mine(r), *key[3:])

    for rank, r in enumerate(sorted(listed, key=play)):
        r["play_rank"] = rank
        # Ranking alone is insufficient. Once the first copy fails clients try every alternate.
        if reason := _manual_reason(r, original, ours):
            r["manual_only"] = reason
        else:
            r.pop("manual_only", None)
        if r.get("cinema") and not _manual_reason(r, original, ours, film_rule=False):
            r["anyway"] = True  # "Get & play anyway" may take it (``entertainment.play_order``)
        else:
            r.pop("anyway", None)
    return choices
