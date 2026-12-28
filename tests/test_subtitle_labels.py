"""Subtitle menu labels never show a release or file name (P0, 2026-11-21).

An iPhone announced "Loading <the release's file name> subtitles…" and listed that name in the Subtitles menu: a
sidecar with no language in its name fell back to its file name. docs/IOS-PLAYBACK.md, "Phone player start
(2026-11-21)". These run on the stored-probe path, so no ffprobe is needed.
"""

from app import subtitles

RELEASE = "Quiet.Lodger.2026.1080p.WEBRip.x265.10bit.AAC5.1-[YTS.GG - YTS.BZ]"


def _listing(tmp_path, sidecars=(), streams=()):
    folder = tmp_path / "Quiet Lodger (2026) [1080p] [WEBRip]"
    folder.mkdir()
    video = folder / f"{RELEASE}.mp4"
    video.write_bytes(b"\0" * 64)
    for name in sidecars:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n")
    st = video.stat()
    return subtitles.tracks(video, list(streams), (st.st_size, st.st_mtime))


def _stream(language=None, title=None, codec="subrip", **disposition):
    tags = {k: v for k, v in (("language", language), ("title", title)) if v}
    return {"codec_type": "subtitle", "codec_name": codec, "tags": tags, "disposition": disposition}


def test_a_sidecar_without_a_language_is_subtitles_never_its_file_name(tmp_path):
    found = _listing(tmp_path, [f"{RELEASE}.srt", f"{RELEASE}.pt.srt", f"{RELEASE}.fr.srt", f"{RELEASE}.en.srt"])
    labels = [t["label"] for t in found]
    assert labels == ["English", "French", "Portuguese", "Subtitles"], labels  # sidecars in file-name order
    assert not any("WEBRip" in label or "Mommy" in label for label in labels)
    assert [t["id"] for t in found] == ["s0", "s1", "s2", "s3"], "track ids are unchanged"


def test_several_unnamed_sidecars_and_repeated_languages_are_numbered(tmp_path):
    found = _listing(tmp_path, [f"{RELEASE}.srt", f"{RELEASE}-alt.srt", "Subs/2_English.srt", "Subs/3_English.srt"],
                     [_stream("eng")])
    assert [t["label"] for t in found] == ["English", "Subtitles", "Subtitles 2", "English 2", "English 3"]


def test_sidecar_qualifiers_still_read(tmp_path):
    found = _listing(tmp_path, [f"{RELEASE}.en.sdh.srt", f"{RELEASE}.es.forced.srt", f"{RELEASE}.sdh.srt"])
    assert [t["label"] for t in found] == ["English (SDH)", "Spanish (Forced)", "Subtitles (SDH)"]


def test_embedded_titles_that_are_release_names_or_sites_are_left_out(tmp_path):
    found = _listing(tmp_path, streams=[
        _stream("eng", "Quiet.Lodger.2026.1080p.WEBRip"), _stream("spa", "YTS.MX"), _stream(None, "www.example.com"),
        _stream("fre", "French (Canada)"), _stream("eng", "SDH", hearing_impaired=1), _stream("kor", "Forced", forced=1),
        _stream("ger", "Signs.1080p.x265", codec="hdmv_pgs_subtitle"),
    ])
    assert [t["label"] for t in found] == ["English", "Spanish", "Subtitles", "French (Canada)", "English (SDH)",
                                           "Korean (Forced)", f"German – {subtitles.PICTURE_NOTE}"]


def test_release_like_rules():
    for text in (RELEASE, "Movie.2020.720p.BluRay", "YTS.MX", "RARBG", "www.site.org", "x265-group", "a_b_c"):
        assert subtitles._release_like(text), text
    for text in ("English", "English (SDH)", "Spanish (Latin America)", "Brazilian Portuguese", "Full", "Forced",
                 "Commentary by the director", "SDH"):
        assert not subtitles._release_like(text), text


def test_a_title_that_is_the_language_own_name_reads_in_english(tmp_path):
    # Day 26 (user team F8): the sandbox film's menu read "Off · English · Spanish (Español) · French".
    found = _listing(tmp_path, [f"{RELEASE}.fr.srt"], [_stream("eng", "English"), _stream("spa", "Español")])
    assert [t["label"] for t in found] == ["English", "Spanish", "French"]


def test_a_native_name_keeps_what_tells_two_tracks_apart():
    label = subtitles._label
    assert label("es", "Español (Latinoamérica)", False, False) == "Spanish (Latinoamérica)"
    assert label("es", "español", False, False) == "Spanish"
    assert label("es", "Castellano", False, False) == "Spanish (Castellano)"  # a variant's name is kept
    assert label("fr", "Français", True, False) == "French (Forced)"
    assert label("ru", "Русский", False, False) == "Russian"
    assert label("sr", "Српски", False, False) == "Serbian"
    assert label("nb", "Norsk bokmål", False, False) == "Norwegian"
    assert label("de", "Deutscher Kommentar", False, False) == "German (Deutscher Kommentar)"  # not just the name
    assert label("", "Español", False, False) == "Español"  # no language: the title as before
    # Review: a word after the name kept half of each language ("Spanish Latino"); now only a bracket may follow
    assert label("es", "Español Latino", False, False) == "Spanish (Español Latino)"
    assert label("pt", "Português do Brasil", False, False) == "Portuguese (Português do Brasil)"
    assert label("zh", "中文(简体)", False, False) == "Chinese (简体)"
    assert label("es", "Español - Latino", False, False) == "Spanish (Español - Latino)"


def test_tracks_the_file_names_in_no_way_are_marked_unnamed_never_guessed(tmp_path):
    """Batch 7 (the real-iPhone walk): 45 untagged, untitled text tracks read "Subtitles" … "Subtitles 45". They are
    marked ``unnamed`` (the menu folds them behind one line); a language from a tag, a title (even one that starts "Subtitles", desk round 1) or a sidecar's name is not."""
    found = _listing(tmp_path, [f"{RELEASE}.srt", f"{RELEASE}.fr.srt"],
                     [_stream("eng"), _stream("und"), _stream(None), _stream("und", "Commentary"), _stream(None, "Español"),
                      _stream("und", forced=1), _stream("und", codec="hdmv_pgs_subtitle"),
                      _stream(None, "Subtitles for commentary")])
    by_label = {t["label"]: t.get("unnamed", False) for t in found}
    assert by_label == {"English": False, "Subtitles": True, "Subtitles 2": True, "Commentary": False, "Spanish": False,
                        "Subtitles (Forced)": True, "French": False, "Subtitles 3": True,
                        "Subtitles – " + subtitles.PICTURE_NOTE: False,
                        "Subtitles for commentary": False}, by_label  # a title that starts "Subtitles" still names it
