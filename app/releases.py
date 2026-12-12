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
from collections.abc import Iterable
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Literal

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
    "polish": "Polish", "pol": "Polish",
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
_SXXEYY = re.compile(r"^s(\d{1,2})e(\d{1,3})((?:e\d{1,3})*)$")
_EYY = re.compile(r"^e(\d{1,3})$")
_SXX = re.compile(r"^s(\d{1,2})$")
_NXNN = re.compile(r"^(\d{1,2})x(\d{2,3})$")
_RES = re.compile(r"^(\d{3,4})[pi]$")


def normalize(text: str) -> str:
    text = text.replace("&", " and ").replace("’", "").replace("'", "").replace("`", "")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _strip_article(tokens: list[str]) -> list[str]:
    return tokens[1:] if len(tokens) > 1 and tokens[0] == "the" else tokens


def _clean_name(name: str) -> tuple[str, str | None]:
    """Drop leading [group]/(site) tags and website prefixes; return the name and its file extension."""
    container = None
    if m := re.search(r"\.(mkv|mp4|m4v|avi|webm|mov|ts|wmv)$", name, re.I):
        container = m.group(1).lower()
        name = name[: m.start()]
    previous = None
    while previous != name:
        previous = name
        name = re.sub(r"^\s*(?:\[[^\]]{0,80}\]|【[^】]{0,80}】)\s*[-_.]?\s*", "", name)
        name = re.sub(r"^\s*(?:www\.)?[a-z0-9-]+\.(?:com|org|net|to|io|me|cc|ws)\s*[-_.]+\s*", "", name, flags=re.I)
    # An original/alternate title between the title and the year ("Lantern [Torou] 1977") is not part
    # of the name. Language tags in that spot ("[RUS]") stay: they say which audio it has.
    name = re.sub(
        r"\s*[\[(]([A-Za-z][^\[\]()\d]{0,60})[\])]\s*(?=[\[(]?(?:19|20)\d{2}\b)",
        lambda m: m.group(0) if all(t in LANGUAGES for t in normalize(m.group(1)).split()) else " ",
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


def parse_quality(tokens: list[str], container: str | None, raw: str) -> Quality:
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
        if tok in LANGUAGES and LANGUAGES[tok] not in q.languages:
            q.languages.append(LANGUAGES[tok])
        if tok in {"multi", "dual"} and nxt not in {"sub", "subs", "subtitles"}:
            q.multi_audio = True
        if tok in CAM:
            q.cam = True
        if tok in {"proper", "repack"}:
            q.flags.append(tok.upper())
        if tok == "hc" or tok == "hardsub" or tok == "hardcoded":
            q.flags.append("Hardcoded subtitles")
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


def match_release(
    name: str, target: Target, *, imdb_id: str | None = None, strict: bool = True
) -> Match | Rejection:
    """Decide whether ``name`` is the target title (and episode). ``strict=False`` is for local files."""
    cleaned, container = _clean_name(name)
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
    i = 0
    while i < len(rest) and i < 3:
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
    after = rest[i:]
    if any(tok in JUNK for tok in after[:8]):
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
    quality = parse_quality(after, container, cleaned)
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
            "bit10": q.bit10, "container": q.container, "group": q.group, "flags": q.flags,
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


def _pick_order(r: dict[str, Any], original: str | None, prefer: str = "balanced",
                ours: str | None = None) -> tuple[bool, bool, bool, int]:
    """Watchable language first, then someone sharing it, then 5+ sharing, then the smallest opening-weighted file.
    Day 31 (``prefer``, ``ours``: Settings' Get & play preferences, ``preferences``): the last place is the most
    shared, or the biggest file (best quality), instead; a copy tagged with the household's language (``ours``) is
    watchable too. Slice 2: giant multi-season/16-32 MiB-piece packs are penalized against comparable single-episode
    and compact-pack releases in balanced/smaller modes."""
    seeds = r["seeders"]
    understood = r["english"] or (original is not None and original in r.get("languages", [])) or (
        ours is not None and ours in r.get("languages", []))
    size = effective_start_size(r) or 1 << 62
    last = -(seeds or 0) if prefer == "seeders" else -(r["size_bytes"] or 0) if prefer == "quality" else size
    return (not understood, seeds == 0, not (seeds or 0) >= GOOD_SEEDERS, last)


# Day 31 (docs/LIBRARY-CARETAKER.md "Get & play preferences"; owner: "maybe even add riptide configuration or quick
# settings like prefer size prefer seeders prefer x"): the administrator's one choice for the household, kept in the
# settings table by app/caretaker.py and set here at start and on each change. "balanced" is the rule above, unchanged
# (tests/test_d31_caretaker.py's guard). ``language``: the household's language, or None (English, or the choice off);
# English adds nothing, as an untagged copy already counts as English.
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
HEALTHY_TIMES, HEALTHY_SEEDERS = 5, 20  # a weak lead gives way to one with 5 times as many and at least 20 ...
LIGHTER_TIMES, LIGHTER_SHARE = 3, 0.6  # day 29: or 3 times as many (and 20) on a file at most 60 % of its size ...
SAME_SIZE = 1.1  # ... day 29 P0: or of its own tier at most 10 % bigger (smallest-first led by a few MB)


def _far_healthier(r: dict[str, Any], lead: dict[str, Any], same_tier: bool) -> bool:
    """Day 29 (docs/GET-AND-PLAY.md "Day 29: the lighter healthy copy"): the owner saw Riptide pick "bigger files with
    less seeders". The real-download measures agree: a 2.0 GB 1080p with 6 seeders led over a 0.83 GB 720p with 25,
    and took 61-162 s. A smaller file needs fewer bytes for the same seconds of film, so it counts as seeders do. Day 29
    P0: a copy of the lead's tier and about its size is the same bytes at the same quality, so 3 times the seeders do
    (a 1.85 GB 1080p with 7 led a 1.86 GB one with 26)."""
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
    "Prefer best quality" (``prefer``) never gives way to a lower tier."""
    lead = best["release"]
    slow = _slow(lead, runtime)
    below = None if prefer == "quality" else TIER_ORDER[TIER_ORDER.index(best["tier"]) + 1] if best[
        "tier"] in TIER_ORDER[:-3] else None
    pool = [(c, r, gains) for c in choices if slow and c["tier"] in (best["tier"], below)
            and c["tier"] not in ("unknown", "cam") for r in (c["release"], *c["alternates"])
            if r is not lead and not _pick_order(r, original, prefer, ours)[0]
            and not (r.get("confidence") or {}).get("year_differs") and not altered(r, prefer, runtime)
            and (gains := _sooner(r, c["tier"], lead, best["tier"], slow, runtime))]
    choice, why = best, "tier"
    if pool:
        c, r, gains = max(pool, key=lambda p: (min(p[1]["seeders"] or 0, HEALTHY_SEEDERS), -start_cost(p[1]),
                                                -RESOLUTION_PREFERENCE.index(p[0]["tier"]), -_pack_tier(p[1]),
                                                p[1]["seeders"] or 0, p[0] is best))
        choice, why = _promote(c, r), "+".join(gains)
    choice["why"] = why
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
          runtime: str = "", prefer: str | None = None, language: str | None = None) -> list[dict[str, Any]]:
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
    """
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
    def play(r: dict[str, Any]) -> tuple[Any, ...]:
        key = _play_key(r, original, prefer, ours)
        # watchable, not a cam, the film as made (day 32: ``altered``), well shared; then the language
        return (r is not lead, *key[:2], altered(r, prefer, runtime), key[2], mine(r), *key[3:])

    for rank, r in enumerate(sorted(listed, key=play)):
        r["play_rank"] = rank
    return choices
