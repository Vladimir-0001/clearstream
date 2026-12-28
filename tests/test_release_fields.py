"""Field boundaries: a colon heading closes its list, or the name keeps the old reading."""
import re

import pytest

from app.releases import (
    _AUDIO_CODECS,
    _CAPTION_ITEMS,
    _FIELD_CAPTIONS,
    _MAX_FIELD,
    _SUBTITLES,
    _TRACK_LANGUAGES,
    _TRACK_PART,
    _audio_word,
    _close_fields,
    _explicit_fields,
    _track_field,
)


def fields(text):
    return [(f.role, f.languages, f.body) for f in _explicit_fields(text)]


@pytest.mark.parametrize("text,expected", [
    ("ita ger subs: eng, spa / audio: aac 2.0",
     [("captions", ("eng", "spa"), "subs: eng, spa"), ("audio", (), "audio: aac 2.0")]),
    ("[ita] subs: eng hi, subs: spa",
     [("captions", ("eng",), "subs: eng hi"), ("captions", ("spa",), "subs: spa")]),
    ("audio: eng, ita subtitles: [ger] subtitles: [spa]",
     [("audio", ("eng", "ita"), "audio: eng, ita"), ("captions", ("ger",), "subtitles: ger"),
      ("captions", ("spa",), "subtitles: spa")]),
    ("pl dub subtitles: ger,_eng", [("captions", ("ger", "eng"), "subtitles: ger,_eng")]),
    ("audio: ac3 5.1 subs: eng hi", [("audio", (), "audio: ac3 5.1"), ("captions", ("eng",), "subs: eng hi")]),
    ("audio: ita subs: eng and ger", [("audio", ("ita",), "audio: ita"), ("captions", ("eng", "ger"),
                                                                           "subs: eng and ger")]),
    ("subs: ger • subs: eng", [("captions", ("ger",), "subs: ger"), ("captions", ("eng",), "subs: eng")]),
])
def test_clear_fields_are_found_once(text, expected):
    assert fields(text) == expected


def test_closing_wraps_each_field_and_keeps_the_rest():
    text = "ita ger subs: eng, spa / audio: aac 2.0"
    assert _close_fields(text) == "ita ger [subs: eng, spa] / [audio: aac 2.0]"
    assert _close_fields("plain web-dl h264") == "plain web-dl h264"


@pytest.mark.parametrize("text", [
    "subtitles: eng [ger] forced",  # a later bracket names a language
    "subs: ger, [eng] (us)",
    "eng subs: ger subs",  # postfix chain
    "subtitles: eng / eng ita dual audio",  # the list may run into the soundtrack
    "subtitles: [ger] sdh, [eng]",  # the list runs on past its bracket
    "subs: eng ita aac",  # the codec may end a soundtrack
    "audio: ita eng sdh",  # eng may be a caption
    "audio: ita eng (subs)",
    "subs: ger, subs: spa — [ita] [eng]",  # the pair may still be captions
    "audio: eng, ita subs: ger subs",  # one unclear heading: none are closed
    # Round 1 review of #790: a caption list runs on past any separator
    "audio: ita / subs: ger • eng",
    "audio: ita / subs: ger 、 eng",
    "audio: ita / subs: ger — eng",
    "audio: ita / subs: ger (forced), eng",
    # and a soundtrack list touches a caption modifier through punctuation
    "audio: ita / eng.sdh",
    "audio: ita / eng-sdh",
    "audio: ita / eng_cc",
    # "and" is no soundtrack item for the bracket reader
    "audio: eng and ita subs: ger",
])
def test_unclear_boundaries_keep_the_old_reading(text):
    assert _explicit_fields(text) == []
    assert _close_fields(text) == text


@pytest.mark.parametrize("text", ["[subs: eng]", "(audio: ita, eng)", "hard subs: eng", "burnt-in subtitles: eng"])
def test_bracketed_or_permanent_headings_are_left_alone(text):
    assert _explicit_fields(text) == []


def test_a_codec_bracket_is_its_own_field():
    assert fields("[ita] subtitles: eng, spa [aac 2.0]") == [("captions", ("eng", "spa"), "subtitles: eng, spa")]


def test_the_field_pass_accepts_only_what_the_bracket_reader_keeps():
    # One vocabulary: a closed field must still read as a caption or audio field.
    assert _FIELD_CAPTIONS | {"and"} <= _CAPTION_ITEMS | _SUBTITLES
    assert all(map(_audio_word, _TRACK_LANGUAGES | _AUDIO_CODECS | {"2", "51", "6ch", "640kbps"}))
    closed = _close_fields("audio: eng, ita / dts 5.1 subs: ger and eng, sdh / subtitles: [spa forced]")
    found = [_track_field(m) for m in _TRACK_PART.finditer(closed)]
    assert found == ["#[audio: eng, ita / dts 5.1]#", " ~| ", " | "], closed


class _CountedPattern:
    """Counts the characters a compiled pattern is asked to scan: a failed search or any full match covers its whole
    range, a match covers what it matched. A match on a copied rest of the name is charged the whole rest."""

    def __init__(self, pattern):
        self.pattern, self.covered = pattern, 0

    def _range(self, text, pos, endpos):
        return pos, len(text) if endpos is None else min(endpos, len(text))

    def search(self, text, pos=0, endpos=None):
        a, b = self._range(text, pos, endpos)
        m = self.pattern.search(text, a, b)
        self.covered += (m.end() if m else b) - a
        return m

    def match(self, text, pos=0, endpos=None):
        a, b = self._range(text, pos, endpos)
        m = self.pattern.match(text, a, b)
        self.covered += m.end() - a if m else 1
        return m

    def fullmatch(self, text, pos=0, endpos=None):
        a, b = self._range(text, pos, endpos)
        self.covered += b - a
        return self.pattern.fullmatch(text, a, b)

    def finditer(self, text, pos=0, endpos=None):
        a, b = self._range(text, pos, endpos)
        self.covered += b - a
        return self.pattern.finditer(text, a, b)

    def findall(self, text, pos=0, endpos=None):
        a, b = self._range(text, pos, endpos)
        self.covered += b - a
        return self.pattern.findall(text, a, b)

    def __getattr__(self, name):
        return getattr(self.pattern, name)


def test_long_lists_are_not_closed_and_long_names_stay_linear(monkeypatch):
    long_list = "subs: " + ", ".join(["eng"] * (_MAX_FIELD // 4))
    assert _explicit_fields(long_list) == []
    # Each shape below took quadratic time while a match copied the rest of the name. The bound counts the
    # characters every pattern of app.releases scans, not the clock (#289: 3849 ms against 3000 once, under load).
    # Measured 2026-12-28: at most 3.4 characters per character of the name; a pattern that searched back to the
    # start of the name for each field would scan ~200,000 per character of the first shape.
    import app.releases as releases
    counted = {k: _CountedPattern(v) for k, v in vars(releases).items() if isinstance(v, re.Pattern)}
    for k, v in counted.items():
        monkeypatch.setattr(releases, k, v)
    names = ["audio: eng, ita subs: ger / " * 15000, "subs: " + "eng, " * 80000, "subs: eng [" * 40000,
             "audio x " * 50000, "subs: ger, " + "—" * 400000]
    for name in names:
        for c in counted.values():
            c.covered = 0
        _close_fields(name)
        scanned = sum(c.covered for c in counted.values())
        assert scanned <= 5 * len(name), (name[:20], scanned, len(name))


class _CountedJoiner:
    """Counts the characters a joiner is asked to cover, so the bound is work, not time."""

    def __init__(self, pattern):
        self.pattern, self.covered = pattern, 0

    def fullmatch(self, text, pos, endpos):
        self.covered += endpos - pos
        return self.pattern.fullmatch(text, pos, endpos)


@pytest.mark.parametrize("n", [500, 1000, 2000, 4000])
def test_a_run_of_and_is_covered_once(monkeypatch, n):
    # Round 1 desk: "subs: ger " + "and " * n + "eng" rescanned the whole run
    # for every "and" (11.7 ms at 500, 630 ms at 4000 on Python 3.12).
    import app.releases as releases

    captions = _CountedJoiner(releases._CAPTION_JOINER)
    audio = _CountedJoiner(releases._AUDIO_JOINER)
    monkeypatch.setattr(releases, "_CAPTION_JOINER", captions)
    monkeypatch.setattr(releases, "_AUDIO_JOINER", audio)
    for text in ["subs: ger " + "and " * n + "eng", "subs: " + "and " * n + "eng",
                 "audio: eng " + "and " * n + "ita", "subs: ger" + " and" * n + " foo"]:
        captions.covered = audio.covered = 0
        _explicit_fields(text)
        assert captions.covered + audio.covered <= len(text), (text[:20], captions.covered, len(text))


@pytest.mark.parametrize(("text", "expected"), [
    ("subs: ger " + "x" * 200, [("ger",)]),  # a short field, then a long unrelated token
    ("subs: ger and eng", [("ger", "eng")]),
    ("subs: ger " + "and " * 30 + "eng", []),  # the list runs past the cap
    ("subs: " + "and " * 30 + "eng", []),
    ("audio: eng " + "and " * 30 + "ita", []),
    ("subs: ger" + " and" * 30 + " foo", [("ger",)]),  # a run of "and" that names nothing more
    ("subs: ger and " + "y" * 120 + " eng", [("ger",)]),
])
def test_the_and_run_keeps_its_reading(text, expected):
    assert [f.languages for f in _explicit_fields(text)] == expected
