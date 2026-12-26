"""A suitable version can be played automatically. A labelled dub or hard sub needs a choice."""
from itertools import product

import pytest

from app.follow import pick_release
from app.providers.base import SearchResult
from app.readyahead import well_shared
from app.releases import Match, Target, build_release, dedupe, group, match_release
from app.routers.entertainment import play_order
from app.routers.library import release_candidates

FILM = Target("movie", "tt0000001", "Harbor Signal", "2026", "United States")


def copy(tag, seeds=100):
    return named_copy(f"Harbor.Signal.2026.{tag}.1080p.AMZN.WEB-DL.H264.AC3", seeds)


def named_copy(name, seeds=100, *, imdb_id=FILM.imdb_id):
    match = match_release(name, FILM, imdb_id=imdb_id)
    assert isinstance(match, Match)
    return build_release(SearchResult(id="1", provider="test", provider_name="test", title=name,
                                      license_name="test", license_caveat="test", torrent_url="fixture",
                                      seeders=seeds, size_bytes=2**30), match)


@pytest.mark.parametrize("tag", ["PL", "pol", "Polish", "French", "German", "rus", "HC", "HARDSUB",
                                 "hard.subs", "Hardcoded", "KORSUB", "burned.in.subtitles"])
def test_manual_copy_is_never_the_automatic_backup(tag):
    bad, plain = copy(tag), copy("plain", seeds=12)
    found = {"choices": group([bad, plain], country=FILM.country), "packs": []}
    assert found["choices"][0]["release"] is plain
    assert found["choices"][0]["recommended"]
    assert bad in found["choices"][0]["alternates"] and bad["manual_only"]
    assert play_order(found) == well_shared(found) == release_candidates(found) == [plain]
    alone = {"choices": group([bad], country=FILM.country), "packs": []}
    assert not alone["choices"][0].get("recommended")
    assert play_order(alone) == well_shared(alone) == release_candidates(alone) == []
    assert pick_release(alone, "1080", None) is None


def test_polish_is_still_right_for_a_polish_film_or_household():
    r = copy("PL")
    assert r["language"] == "Polish audio" and not r["english"]
    group([r], country=FILM.country)
    assert r["manual_only"] == "Polish audio"
    for options in ({"country": "Poland"}, {"language": "Polish"}):
        choices = group([r], **options)
        assert choices[0]["recommended"] and "manual_only" not in r
        assert play_order({"choices": choices}) == [r]
    assert not group([copy("PL.HC")], language="Polish")[0].get("recommended")


@pytest.mark.parametrize("tag", ["PL.SUBS", "PL.ENG", "ENG.PL", "PL.DUAL.AUDIO", "MULTI.SUBS", "Softsubs", "plain", "CC"])
def test_subtitle_and_multi_audio_labels_are_not_a_dub(tag):
    r = copy(tag)
    assert group([r], country=FILM.country)[0]["recommended"]
    assert not r.get("manual_only")


@pytest.mark.parametrize("tag", ["PL", "HC", "PL.HC"])
@pytest.mark.parametrize("reverse", [True, False])
def test_an_untagged_duplicate_cannot_hide_the_warning(tag, reverse):
    labelled = copy(tag, seeds=20)
    other = dict(copy("plain"), key=labelled["key"])
    releases = dedupe([other, labelled] if reverse else [labelled, other])
    assert len(releases) == 1 and releases[0]["seeders"] == 100
    choices = group(releases, country=FILM.country)
    assert play_order({"choices": choices}) == []
    reason = releases[0]["manual_only"]
    assert ("Polish" in reason) == ("PL" in tag)
    assert ("Subtitles" in reason) == ("HC" in tag)
    assert "manual_only" not in other and not other["quality"]["flags"]


def test_english_subtitles_do_not_turn_a_single_dub_into_a_multi_audio_release():
    dub = copy("PL.ENG.SUBS")
    assert play_order({"choices": group([dub], country=FILM.country)}) == []
    assert dub["manual_only"] == "Polish audio"


@pytest.mark.parametrize("name", [
    "[KORSUB] Harbor Signal 2026 1080p",
    "[Hardcoded Subs] Harbor Signal 2026 1080p",
    "[Team] [Hard Subs] Harbor Signal 2026 1080p",
    "【HC】Harbor.Signal.2026.1080p",
    "www.example.com [HardCoded] Harbor Signal 2026 1080p",
    "Harbor Signal [KORSUB] 2026 1080p",
    "Harbor Signal (Hard Subs) (2026) 1080p",
    "Harbor.Signal.2026.HardSubbed.1080p",
    "Harbor.Signal.2026.Burnt.In.Subs.1080p",
])
def test_permanent_caption_label_survives_title_cleanup(name):
    marked = named_copy(name)
    found = {"choices": group([marked], country=FILM.country), "packs": []}
    assert marked.get("manual_only") == "Subtitles can’t be turned off"
    assert found["choices"][0]["release"] is marked
    assert play_order(found) == well_shared(found) == release_candidates(found) == []
    assert pick_release(found, "1080", None) is None


@pytest.mark.parametrize("prefix", ["[Team HC]", "[Group.PL]", "[字幕组HC]", "[PL SUBS]", "[SoftSubs]", "[SUBS]", "[Multi]"])
def test_a_group_or_soft_caption_is_not_a_track_warning(prefix):
    clean = named_copy(f"{prefix} Harbor Signal 2026 1080p")
    assert play_order({"choices": group([clean], country=FILM.country)}) == [clean]


def test_leading_audio_tag_is_a_preference_not_a_permanent_subtitle():
    dub = named_copy("[Team] [PL] Harbor Signal 2026 1080p")
    assert play_order({"choices": group([dub], country=FILM.country)}) == []
    assert dub["manual_only"] == "Polish audio"
    assert play_order({"choices": group([dub], language="Polish")}) == [dub]
    labelled = named_copy("[PL] Harbor Signal 2026 ENG 1080p")
    assert play_order({"choices": group([labelled], country=FILM.country)}) == [labelled]


def test_removed_label_cannot_change_the_episode_or_hide_the_warning_on_another_index():
    episode = Target("series", "tt0000002", "Harbor Signal", season=5, episode=10)
    name = "[KORSUB] Harbor.Signal.S05E10.1080p"
    match = match_release(name, episode)
    assert isinstance(match, Match)
    assert "Hardcoded subtitles" in match.quality.flags
    assert not isinstance(match_release(name.replace("E10", "E11"), episode), Match)

    marked = named_copy("[HC] Harbor Signal 2026 1080p", seeds=3)
    plain = dict(copy("plain"), key=marked["key"])
    found = {"choices": group(dedupe([marked, plain]), country=FILM.country)}
    assert play_order(found) == []


def test_title_words_are_not_release_labels():
    movie = Target("movie", "tt0000003", "Hard Coded", "2026")
    match = match_release("Hard.Coded.2026.1080p", movie)
    assert isinstance(match, Match)
    assert not match.quality.flags


@pytest.mark.parametrize("tag", ["Hard\u00a0Subs", "Hard\u2011Subs", "Hard\u2014Subs", "Hard\u3000Subs"])
def test_unicode_separators_keep_the_same_caption_warning(tag):
    marked = named_copy(f"[{tag}] Harbor Signal 2026 1080p")
    assert play_order({"choices": group([marked], country=FILM.country)}) == []
    assert marked["manual_only"] == "Subtitles can’t be turned off"


@pytest.mark.parametrize("tags", ["[PL] [ENG]", "[ENG] [PL]", "[PL] [English]", "[English] [PL]"])
def test_separate_audio_labels_keep_both_tracks(tags):
    both = named_copy(f"{tags} Harbor Signal 2026 1080p")
    assert both["english"] and both["languages"] == ["Polish"]
    assert play_order({"choices": group([both], country=FILM.country)}) == [both]


@pytest.mark.parametrize("tags", ["[PL] [English Subs]", "[PL] [Team ENG]", "[PL] [字幕组ENG]"])
def test_only_an_explicit_english_audio_label_can_qualify_a_dub(tags):
    dub = named_copy(f"{tags} Harbor Signal 2026 1080p")
    assert play_order({"choices": group([dub], country=FILM.country)}) == []


@pytest.mark.parametrize("title", ["Burnt.In.The.Fire", "Burnt.In", "Burntin.The.Fire"])
def test_episode_title_alone_is_not_a_burnt_in_subtitle(title):
    episode = Target("series", "tt0000002", "Harbor Signal", season=5, episode=10)
    match = match_release(f"Harbor.Signal.S05E10.{title}.1080p", episode)
    assert isinstance(match, Match)
    assert "Hardcoded subtitles" not in match.quality.flags


def test_a_trailing_team_credit_is_not_a_caption_label_or_an_override():
    name = "Harbor Signal 2026 1080p [Team HC].mkv"
    clean = named_copy(name)
    assert play_order({"choices": group([clean], country=FILM.country)}) == [clean]
    for tag in ("[HC]", "[Hard Subs]"):
        marked = named_copy(f"{tag} {name}")
        assert play_order({"choices": group([marked], country=FILM.country)}) == []


@pytest.mark.parametrize("credit", [
    "[Team HardSubbed]", "[Group.KORSUB]", "[Team Hard Subs]", "[Team‑HC]", "(Group HC)", "[Group PL]",
])
def test_credit_anywhere_in_suffix_does_not_force_a_manual_choice(credit):
    clean = named_copy(f"Harbor Signal 2026 1080p {credit} WEB-DL x264")
    assert play_order({"choices": group([clean], country=FILM.country)}) == [clean]
    assert clean["quality"]["source"] == "webdl" and clean["quality"]["codec"] == "h264"
    marked = named_copy(f"Harbor Signal 2026 1080p [HC] {credit}")
    assert play_order({"choices": group([marked], country=FILM.country)}) == []
    assert marked["manual_only"] == "Subtitles can’t be turned off"


@pytest.mark.parametrize("credit", ["[Team ENG]", "[Group English]", "[Team Dual]", "[Team Multi]", "[字幕组ENG]"])
@pytest.mark.parametrize("before", [False, True])
def test_credit_is_never_evidence_of_a_second_soundtrack(credit, before):
    tags = f"{credit} [PL]" if before else f"[PL] {credit}"
    dub = named_copy(f"Harbor Signal 2026 1080p WEB-DL x264 {tags}")
    assert not dub["english"]
    assert play_order({"choices": group([dub], country=FILM.country)}) == []
    assert dub["manual_only"] == "Polish audio"
    assert play_order({"choices": group([dub], language="Polish")}) == [dub]


@pytest.mark.parametrize("tag", [
    "[Burnt‑In‑Subs]", "[Burnt—In—Subtitles]", "Burnt‑In‑Subs", "【Burnt‑In‑Subs】",
    "[Burned‑In‑Subs]", "[Hard‑Coded‑Subs]", "[KORSUB‑Subtitles]",
])
def test_unicode_caption_label_in_suffix(tag):
    marked = named_copy(f"Harbor Signal 2026 1080p WEB-DL x264 {tag}")
    assert play_order({"choices": group([marked], country=FILM.country)}) == []
    assert marked["manual_only"] == "Subtitles can’t be turned off"


def test_credit_does_not_swallow_adjacent_or_compound_audio_labels():
    for tags in ("[Team HC][PL][ENG]", "[PL] (1080p BluRay AAC 2.0 x264 ENG) [Group Test]"):
        both = named_copy(f"Harbor Signal 2026 1080p {tags}")
        assert both["english"] and both["languages"] == ["Polish"]
        assert play_order({"choices": group([both], country=FILM.country)}) == [both]


def test_ignoring_a_credit_cannot_hide_technical_warnings_or_join_unrelated_words():
    match = match_release("Harbor Signal 2026 1080p Hard [Team ENG CAM] Subs", FILM)
    assert isinstance(match, Match) and match.quality.cam
    assert "Hardcoded subtitles" not in match.quality.flags


def test_a_group_with_its_own_brackets_does_not_absorb_the_next_tag():
    marked = named_copy("Harbor Signal 2026 1080p [Team] [Hard Subs] [Group English]")
    assert play_order({"choices": group([marked], country=FILM.country)}) == []
    assert marked["manual_only"] == "Subtitles can’t be turned off"


@pytest.mark.parametrize("tag,reason", [("[HC]", "Subtitles can’t be turned off"), ("[PL]", "Polish audio")])
@pytest.mark.parametrize("tail", [
    "WEB-DL【Group XYZ】 1080p", "1080p【Team Test】", "1080p【Team ENG】x264【Group Dual】",
    "1080p【Team ENG】【Group English】", "1080p [Team ENG] x264", "1080p【字幕组ENG】",
])
def test_credits_touching_technical_tags_cannot_erase_an_earlier_warning(tag, reason, tail):
    marked = named_copy(f"Harbor Signal 2026 {tag} {tail}")
    found = {"choices": group([marked], country=FILM.country), "packs": []}
    assert play_order(found) == well_shared(found) == release_candidates(found) == []
    assert marked["manual_only"] == reason


@pytest.mark.parametrize("tag", ["Hard Subtitles", "Hard Subtitle", "HardSubtitles", "Hard‑Subtitles"])
@pytest.mark.parametrize("leading", [True, False])
def test_spelled_out_hard_subtitles_are_manual(tag, leading):
    name = "Harbor Signal 2026 1080p"
    marked = named_copy(f"[{tag}] {name}" if leading else f"{name} [{tag}]")
    assert play_order({"choices": group([marked], country=FILM.country)}) == []
    assert marked["manual_only"] == "Subtitles can’t be turned off"


def test_true_english_tag_survives_credit_without_treating_the_credit_as_audio():
    for tags in ("[ENG] WEB-DL【Group XYZ】 [PL]", "[PL] [ENG] 1080p【Team HC】"):
        both = named_copy(f"Harbor Signal 2026 {tags}")
        assert both["english"] and both["languages"] == ["Polish"]
        assert play_order({"choices": group([both], country=FILM.country)}) == [both]


@pytest.mark.parametrize("title", ["Harbor [Team North] Signal", "Harbor (Group North) Signal"])
def test_brackets_in_the_matched_title_cannot_shift_the_first_track_label(title):
    target = Target("movie", "tt0000001", title, "2026", "United States")
    marked = match_release(f"{title} 2026 [HC] WEB-DL【Team ENG】", target)
    assert isinstance(marked, Match)
    assert "Hardcoded subtitles" in marked.quality.flags


@pytest.mark.parametrize("label,reason", [
    ("HC", "Subtitles can’t be turned off"), ("Hard Subtitles", "Subtitles can’t be turned off"),
    ("PL", "Polish audio"), ("rus", "Russian audio"),
])
@pytest.mark.parametrize("pattern", [
    "1080p【{}】 [Team HC]", "1080p【{}】 [Team PL]", "[Team ENG] 1080p【{}】x264",
    "1080p【{}】", "【Team ENG】【{}】1080p",
])
def test_real_corner_bracket_label_is_independent_of_neighboring_credits(label, reason, pattern):
    marked = named_copy("Harbor Signal 2026 " + pattern.format(label))
    found = {"choices": group([marked], country=FILM.country), "packs": []}
    assert play_order(found) == well_shared(found) == release_candidates(found) == []
    assert marked["manual_only"] == reason


@pytest.mark.parametrize("credit", [
    "[@ENG]", "[@HC]", "[＠ENG]", "[HardSubbed字幕组]", "[HardSubbed字幕組]", "[ENG字幕组]",
    "[ENG字幕組]", "【ENG字幕组】", "【字幕组ENG】", "【@ENG】", "[Team HC]", "[Group ENG]",
])
@pytest.mark.parametrize("front", [True, False])
def test_credit_handles_do_not_supply_either_kind_of_track(credit, front):
    base = "Harbor Signal 2026 1080p"
    name = f"{credit} {base}" if front else f"{base} {credit}"
    plain, dub = named_copy(name), named_copy(name + " [PL]")
    assert play_order({"choices": group([plain], country=FILM.country)}) == [plain]
    assert play_order({"choices": group([dub], country=FILM.country)}) == []
    assert dub["manual_only"] == "Polish audio" and not dub["english"]


@pytest.mark.parametrize("label,reason", [("PL", "Polish audio"), ("HC", "Subtitles can’t be turned off")])
@pytest.mark.parametrize("detail", [
    "AAC @ 192kbps", "AAC@192kbps", "AAC ＠ 192kbps", "AAC @MixTeam", "5.1 @ 640 kbps",
    "WEB-DL", "AAC", "AAC [Mix]", "@Group", "＠Team",
])
def test_technical_details_do_not_cancel_a_track_label(label, reason, detail):
    sep = "‑" if detail in {"WEB-DL", "AAC"} else " "
    marked = named_copy(f"Harbor Signal 2026 1080p [{label}{sep}{detail}]")
    found = {"choices": group([marked], country=FILM.country), "packs": []}
    assert play_order(found) == well_shared(found) == release_candidates(found) == []
    assert marked["manual_only"] == reason


@pytest.mark.parametrize("credit", [
    "【ENG翻译组】", "【ENG翻譯組】", "【ENG Team】", "【ENG Group】", "【HardSubbed翻译组】",
    "【HardSubbed字幕組】", "【HardSubbed Team】", "［＠ENG］", "［@HardSubbed］",
    " @HardSubbed", " @ENG", ".@HC", " ＠English", " [ENG Team]", " [ENG翻译组]",
    " [@Team.ENG]", " [@Team-HC]", " ＠Team-ENG", " @Team.HardSubbed",
])
def test_translator_names_and_bare_handles_are_not_track_evidence(credit):
    name = f"Harbor Signal 2026 1080p{credit}"
    plain = named_copy(name)
    assert play_order({"choices": group([plain], country=FILM.country)}) == [plain]
    dub = named_copy(f"Harbor Signal 2026 [PL] 1080p{credit}")
    assert not dub["english"]
    assert play_order({"choices": group([dub], country=FILM.country)}) == []
    assert dub["manual_only"] == "Polish audio"


@pytest.mark.parametrize("detail", ["ENG AAC @ 192kbps", "English 5.1 @ 384 kbps", "ENG‑AAC", "ENG @MixTeam", "ENG @Group"])
def test_real_english_track_with_bitrate_or_credit_is_preserved(detail):
    both = named_copy(f"Harbor Signal 2026 [PL] 1080p [{detail}]")
    assert both["english"] and both["languages"] == ["Polish"]
    assert play_order({"choices": group([both], country=FILM.country)}) == [both]


@pytest.mark.parametrize("suffix", [
    "SUBS.ENG", "ENG.SUBBED", "English Subtitled", "ENG.SRT", "[Sub ENG]", "[English CC]",
    "[ENG Napisy]", "[ENG Amateur]", "[Dual Edition]", "【ENG汉化组】", "ENG翻译组", "by ENG Team",
    "x264-ENG", "[Sub MULTI]", "[PL (Team ENG)]", "[ENG Editor]", "[ENG Notes 1080p]",
])
def test_subtitles_and_uncertain_credits_do_not_clear_a_dub_warning(suffix):
    dub = named_copy(f"Harbor Signal 2026 [PL] 1080p {suffix}")
    assert not dub["english"]
    assert play_order({"choices": group([dub], country=FILM.country)}) == []
    assert dub["manual_only"] == "Polish audio"


@pytest.mark.parametrize("tag,reason", [
    ("PL HC", "Polish audio · Subtitles can’t be turned off"), ("PL Dub", "Polish audio"),
    ("PL AAC @ 192kbps", "Polish audio"), ("HC AAC@192kbps", "Subtitles can’t be turned off"),
    ("PL by Janek", "Polish audio"), ("PL ENG", None), ("PL ENG AAC 5.1", None),
])
@pytest.mark.parametrize("front", [True, False])
def test_audio_evidence_has_the_same_meaning_before_or_after_the_title(tag, reason, front):
    name = "Harbor Signal 2026 1080p"
    marked = named_copy(f"[{tag}] {name}" if front else f"{name} [{tag}]")
    group([marked], country=FILM.country)
    assert marked.get("manual_only") == reason
    if tag.startswith("PL"):
        assert marked["languages"] == ["Polish"]


@pytest.mark.parametrize("suffix", ["(Team Test [HC])", "【Team XYZ [HC]】", "「HC」", "HC‑WEB-DL"])
def test_a_distinct_caption_warning_survives_nested_or_non_ascii_punctuation(suffix):
    marked = named_copy(f"Harbor Signal 2026 1080p {suffix}")
    assert play_order({"choices": group([marked], country=FILM.country)}) == []
    assert marked["manual_only"] == "Subtitles can’t be turned off"


@pytest.mark.parametrize("title", ["Harbor & Signal", "Harbor’s End", "Signal 東京", "Harbor [Team HC] Signal"])
def test_only_the_original_title_match_defines_where_to_start_reading_labels(title):
    target = Target("movie", "tt0000003", title, "2026")
    for label in ("[PL]", "PL", "【PL】"):
        result = match_release(f"{title} 2026 {label} 1080p [Team ENG]", target)
        assert isinstance(result, Match)
        assert result.quality.languages == ["Polish"]
        assert not result.quality.multi_audio and not result.quality.flags


@pytest.mark.parametrize("suffix", [
    "[HC Subs by Orbit Team]", "[HC中字]", "[hc中文字幕]", "Hard (Subs)",
])
def test_permanent_warning_survives_a_split_phrase_or_credit(suffix):
    marked = named_copy(f"Harbor Signal 2026 1080p {suffix}")
    found = {"choices": group([marked], country=FILM.country), "packs": []}
    assert play_order(found) == well_shared(found) == release_candidates(found) == []
    assert marked["manual_only"] == "Subtitles can’t be turned off"


@pytest.mark.parametrize("suffix", [
    "[PL Dub by Orbit Team]", "PL [ENG] subtitles", "PL ENG (Subs)", "PL [MULTi] Subs",
    "PL [DUAL] Subs", "PL [@Team‑ENG]", "PL x264‑ENG",
    "PL ENG?", "PL [ENG] Subtitles中字", "PL [@Orbit‑ENG]", "PL (x264‑ENG)",
    "[PL @Orbit Subs]", "@Orbit.WEB-DL.PL",
])
def test_credit_and_subtitle_modifiers_never_clear_the_polish_warning(suffix):
    marked = named_copy(f"Harbor Signal 2026 1080p {suffix}")
    found = {"choices": group([marked], country=FILM.country), "packs": []}
    assert play_order(found) == well_shared(found) == release_candidates(found) == []
    assert marked["manual_only"] == "Polish audio" and not marked["english"]


@pytest.mark.parametrize("handle", ["[@Team‑HC]", "[@Team‑PL]", "[@Orbit‑HC]", "[@Orbit‑PL]", "[Hard @Orbit Subs]"])
def test_unicode_handle_is_neither_audio_nor_a_caption(handle):
    plain = named_copy(f"Harbor Signal 2026 1080p {handle}")
    assert play_order({"choices": group([plain], country=FILM.country)}) == [plain]
    assert not plain["languages"] and not plain.get("manual_only")


def test_caption_context_is_invariant_across_bracket_and_dash_styles():
    for left, right in ("[]", "()", "【】", "［］", "「」", "『』", "<>", "{}"):
        for sep in (" ", ".", "_", "-", "‑", "—", "−"):
            for template in ("PL {ENG} Subs", "PL ENG {Subtitles}", "PL {Multi} Subs", "{PL} Subs ENG"):
                suffix = template.replace("{", left).replace("}", right).replace(" ", sep)
                match = match_release(f"Harbor Signal 2026 1080p {suffix}", FILM)
                assert isinstance(match, Match)
                assert match.quality.languages == ["Polish"] and not match.quality.multi_audio, suffix
            match = match_release(f"Harbor Signal 2026 1080p Hard{sep}{left}Subs{right}", FILM)
            assert isinstance(match, Match)
            assert "Hardcoded subtitles" in match.quality.flags, (left, sep)


def test_a_dash_variant_does_not_turn_a_contributor_into_a_second_audio_track():
    for dash in "-‐‑‒–—―−﹣－":
        for shape in ("[@Team{}ENG]", "x264{}ENG", "(＠Group{}English)", "[@Team{}Multi]", "x265{}Dual"):
            suffix = shape.format(dash)
            match = match_release(f"Harbor Signal 2026 1080p PL {suffix}", FILM)
            assert isinstance(match, Match)
            assert match.quality.languages == ["Polish"] and not match.quality.multi_audio, suffix


def test_track_phrases_do_not_wrap_around_the_title():
    plain = named_copy("[Subs] Harbor Signal 2026 1080p Hard")
    assert play_order({"choices": group([plain], country=FILM.country)}) == [plain]
    both = named_copy("[ENG] Harbor Signal 2026 1080p PL English Subs")
    assert play_order({"choices": group([both], country=FILM.country)}) == [both]


@pytest.mark.parametrize("suffix,reason", [
    ("AAC@KORSUB", "Subtitles can’t be turned off"), ("[CAM@PL]", "Polish audio"),
    ("[KORSUB @ Team]", "Subtitles can’t be turned off"), ("(ENG.HC_Group)", "Subtitles can’t be turned off"),
    ("[PL Group]", "Polish audio"), ("[PL Dub @ Group]", "Polish audio"),
    ("[Orbit@HC]", "Subtitles can’t be turned off"), ("字幕组rus", "Russian audio"),
    ("[HC @ Group]", "Subtitles can’t be turned off"), ("PL MULTi‑Janek", "Polish audio"),
    ("PL MULTi-Janek", "Polish audio"), ("PL @Team@ENG", "Polish audio"),
    ("@Orbit-English‑PL (5.1-PL)", "Polish audio"), ("PL‑@Orbit @ Subs", "Polish audio"),
])
def test_loose_metadata_needs_an_explicit_credit_to_remove_a_warning(suffix, reason):
    marked = named_copy(f"Harbor Signal 2026 1080p {suffix}")
    found = {"choices": group([marked], country=FILM.country), "packs": []}
    assert play_order(found) == well_shared(found) == release_candidates(found) == []
    assert reason in marked["manual_only"]


@pytest.mark.parametrize("suffix", ["[Team KORSUB)", "(Team HC]", "【Group HC]", "[Hard Subs中字]"])
def test_unbalanced_credit_cannot_discard_a_permanent_caption(suffix):
    marked = named_copy(f"Harbor Signal 2026 1080p {suffix}")
    assert not play_order({"choices": group([marked], country=FILM.country)})
    assert marked["manual_only"] == "Subtitles can’t be turned off"


@pytest.mark.parametrize("prefix", ["[Subs PL]", "[PL SRT]", "[PL SDH]", "[CC PL]"])
def test_a_caption_language_cannot_satisfy_the_audio_preference(prefix):
    marked = named_copy(f"{prefix} Harbor Signal 2026 1080p RUS")
    assert not play_order({"choices": group([marked], language="Polish")})
    assert marked["languages"] == ["Russian"]


@pytest.mark.parametrize("prefix", [
    "[ENG] [Soft Subs]", "[English] [SDH]", "[Multi] [Soft Subs]", "[Dual] [Closed Captions]",
    "[ENG Editor (Orbit)]", "[ENG?]", "[ENG？]", "[Editor [ENG]]",
])
def test_uncertain_or_caption_audio_cannot_override_a_known_dub(prefix):
    marked = named_copy(f"{prefix} Harbor Signal 2026 1080p PL")
    assert marked["languages"] == ["Polish"] and not marked["english"]
    alone = {"choices": group([marked], country=FILM.country), "packs": []}
    assert not play_order(alone) and pick_release(alone, "1080", None) is None
    plain = dict(copy("PL", seeds=1), key=marked["key"])
    releases = dedupe([marked, plain])
    choices = group(releases, country=FILM.country)
    assert not play_order({"choices": choices})
    assert len(releases) == 1 and releases[0]["manual_only"] == "Polish audio"


@pytest.mark.parametrize("name", ["[Hard] Harbor Signal (Subs) 2026 1080p",
                                  "Harbor Signal (The Polish Bride) 2026 1080p"])
def test_aliases_do_not_complete_a_track_label(name):
    marked = named_copy(name)
    assert play_order({"choices": group([marked], country=FILM.country)}) == [marked]
    assert not marked["languages"]


@pytest.mark.parametrize("name,language,expected", [
    ("Harbor Signal [PL HC] 2026 1080p", "Polish", "Subtitles can’t be turned off"),
    ("Harbor Signal [HC @Orbit] 2026 1080p", None, "Subtitles can’t be turned off"),
    ("Harbor Signal 2026 1080p @Orbit-WEB-DL-HardSubbed", None, "Subtitles can’t be turned off"),
    ("Harbor Signal 2026 1080p @Orbit‑WEB‑DL‑KORSUB", None, "Subtitles can’t be turned off"),
    ("Harbor Signal 2026 1080p English.Subs.PL.Dub", None, "Polish audio"),
    ("[PL Forced Subs] Harbor Signal 2026 1080p RUS", "Polish", "Russian audio"),
    ("[PL?] Harbor Signal 2026 1080p RUS", "Polish", "Russian audio"),
    ("Harbor Signal (The Polish Path 2) 2026 1080p RUS", "Polish", "Russian audio"),
    ("Harbor Signal 2026 1080p PL Dub [ENG/GER] Subtitles", None, "Polish audio"),
    ("Harbor Signal 2026 1080p PL Dub [GER/ENG] Subtitles", None, "Polish audio"),
    ("Harbor Signal 2026 1080p PL Dub [ENG/GER] Subtitles", "German", "Polish audio"),
    ("Harbor Signal 2026 1080p PL Dub [ENG/GER] Subtitles", "Polish", None),
    ("Harbor Signal (2026) 1080p [PL] [ENG]", None, None),
    ("Harbor Signal 2026 1080p [HardSubbed 字幕组]", None, None),
    *[(f"Harbor Signal 2026 1080p [PL] [ENG {codec} 5.1]", None, None)
      for codec in ("AC3", "EAC3", "FLAC", "TrueHD")],
])
def test_labels_reach_the_household_picker_and_the_automatic_backups(name, language, expected):
    release = named_copy(name)
    choices = group([release], country=FILM.country, language=language)
    found = {"choices": choices, "packs": []}
    if expected:
        assert not choices[0].get("recommended")
        assert expected in release["manual_only"]
        assert play_order(found) == well_shared(found) == release_candidates(found) == []
        assert pick_release(found, "1080", None, country=FILM.country) is None
    else:
        assert choices[0].get("recommended") and not release.get("manual_only")
        assert play_order(found) == [release]
        if language is None:
            assert pick_release(found, "1080", None, country=FILM.country) == release


@pytest.mark.parametrize("tag", ["PL HC", "HC @Orbit"])
def test_a_caption_tag_before_the_year_survives_a_more_popular_duplicate(tag):
    warning = named_copy(f"Harbor Signal [{tag}] 2026 1080p", seeds=5)
    plain = dict(copy("plain"), key=warning["key"])
    for pair in ([plain, warning], [warning, plain]):
        found = {"choices": group(dedupe(pair), country=FILM.country), "packs": []}
        assert play_order(found) == []
        assert pick_release(found, "1080", None) is None


@pytest.mark.parametrize("label", ["[PL?]", "[PL？]", "[PL? HC]"])
def test_unconfirmed_audio_does_not_imply_english_or_meet_a_polish_preference(label):
    for language in ("English", "Polish"):
        r = named_copy(f"{label} Harbor Signal 2026 1080p")
        found = {"choices": group([r], language=language), "packs": []}
        assert not r["english"] and not r["languages"]
        assert play_order(found) == [] and pick_release(found, "1080", None) is None
        if "HC" in label:
            assert "Subtitles can’t be turned off" in r["manual_only"]


@pytest.mark.parametrize("label", [
    "Subs [ENG/GER]", "[Subs ENG/GER]", "[ENG/GER Forced Subs]", "[GER/ENG] Forced Subs",
    "【GER/ENG】 Subtitles", "[ENG/GER] SDH", "Subtitles [GER/ENG]",
    "[ENG/GER] [Subtitles]", "[ENG/GER] (Subs)", "ENG/GER Subtitles", "GER / ENG Forced Subs",
    "(Subtitles) [GER/ENG]", "Subs ENG/GER",
])
def test_bracketed_lists_of_caption_languages_never_supply_audio(label):
    r = named_copy(f"Harbor Signal 2026 1080p PL Dub {label}")
    found = {"choices": group([r], language="German"), "packs": []}
    assert r["languages"] == ["Polish"] and not r["english"]
    assert play_order(found) == [] and pick_release(found, "1080", None) is None


@pytest.mark.parametrize("label", ["[PL Dub]", "[PL Dub @Orbit]", "[PL AAC @ 192kbps]", "[PL AAC]"])
def test_a_language_before_the_year_with_an_audio_marker_is_preserved(label):
    r = named_copy(f"Harbor Signal {label} 2026 1080p")
    found = {"choices": group([r], country=FILM.country), "packs": []}
    assert play_order(found) == [] and pick_release(found, "1080", None) is None
    assert group([r], language="Polish")[0].get("recommended")


@pytest.mark.parametrize("imdb_id", [FILM.imdb_id, None])
@pytest.mark.parametrize("name,reason", [
    ("Harbor Signal 2026 1080p Hard (Subs ENG/GER)", "Subtitles can’t be turned off"),
    ("Harbor Signal 2026 1080p English.Subs.PL.AC3.5.1", "Polish audio"),
    ("Harbor Signal 2026 1080p PL Dub Subtitles: [GER/ENG]", "Polish audio"),
    ("Harbor Signal 2026 1080p PL_Dub_ENG/GER_Subtitles", "Polish audio"),
    ("Harbor Signal [Team KORSUB) 2026 1080p", "Subtitles can’t be turned off"),
    ("Harbor Signal [PL Dub @ Group] 2026 1080p", "Polish audio"),
    ("Harbor Signal [PL Group] 2026 1080p", "Polish audio"),
    ("Harbor Signal [PL AAC @ 192kbps] 2026 1080p", "Polish audio"),
    ("Harbor Signal [PL] 2026 1080p", "Polish audio"),
])
def test_seeder_preference_never_picks_a_caption_or_dub_over_a_clean_copy(name, reason, imdb_id):
    marked = named_copy(name, imdb_id=imdb_id)
    clean = copy("plain", seeds=12)
    for rows in ([marked], [marked, clean], [clean, marked]):
        choices = group(rows, country=FILM.country, prefer="seeders")
        found = {"choices": choices, "packs": []}
        assert marked.get("manual_only") == reason
        assert play_order(found) == ([clean] if clean in rows else [])
        assert pick_release(found, "1080", None) == (clean if clean in rows else None)
        if clean in rows:
            assert choices[0]["recommended"] and choices[0]["release"] is clean
        else:
            assert not choices[0].get("recommended")


@pytest.mark.parametrize("tag", ["PL", "PL AAC @ 192kbps", "PL AC3 5.1"])
def test_pre_year_track_does_not_mask_a_different_film_or_episode(tag):
    for name in (f"Harbor Signal [{tag}] 1990 1080p", f"Harbor Signal [{tag}] 1080p",
                 f"Harbor Signal [{tag}] 2026 S05E10 1080p", f"Harbor Signal Returns [{tag}] 2026 1080p",
                 f"Harbor Signal [{tag}] 2026 UK 1080p", f"Harbor Signal [{tag}] 2026 Trailer 1080p"):
        assert not isinstance(match_release(name, FILM), Match)


def test_caption_list_order_and_separators_preserve_both_types_of_warning():
    for separator in (" ", ".", "_", ":", "：", "‑", "—", " / "):
        for pair in ("ENG/GER", "GER/ENG"):
            for text in (f"Subtitles{separator}[{pair}]", f"{pair}{separator}Subtitles"):
                r = named_copy(f"Harbor Signal 2026 1080p PL Dub{separator}{text}")
                assert r["languages"] == ["Polish"] and not r["english"], r["title"]
            hard = named_copy(f"Harbor Signal 2026 1080p Hard{separator}(Subs {pair})")
            assert "Hardcoded subtitles" in hard["quality"]["flags"], hard["title"]


@pytest.mark.parametrize("codec", ["AC3", "EAC3", "AAC", "DDP5.1", "DTS", "TrueHD", "FLAC"])
def test_a_codec_after_a_dub_begins_a_new_track_description(codec):
    r = named_copy(f"Harbor Signal 2026 1080p English.Subs.PL.{codec}")
    assert r["languages"] == ["Polish"] and not r["english"]
    assert group([r], language="Polish")[0].get("recommended")


def test_id_free_bitrate_tag_keeps_the_audio_codec_and_requires_a_matching_year():
    result = match_release("Harbor Signal [PL AAC @ 192kbps] (2026) 1080p", FILM)
    assert isinstance(result, Match) and result.confidence == "strong"
    assert result.quality.audio == "aac" and result.quality.languages == ["Polish"]
    assert "2026" in result.reason
    wrong = match_release("Harbor Signal [PL AAC @ 192kbps] (1990) 1080p", FILM)
    assert not isinstance(wrong, Match) and wrong.category == "wrong_title" and "1990" in wrong.reason

@pytest.mark.parametrize("codec", ["AAC2.0", "DDP2.0", "DD5.1", "DTS7.1", "EAC3", "AAC 2.0"])
def test_a_channel_count_cannot_hide_the_year_or_language(codec):
    name = f"Harbor Signal [PL {codec}] 1990 1080p"
    wrong = named_copy(name)
    assert wrong["confidence"]["year_differs"] and wrong["languages"] == ["Polish"]
    assert not isinstance(match_release(name, FILM), Match)
    found = {"choices": group([wrong], country=FILM.country), "packs": []}
    assert not play_order(found) and not pick_release(found, "1080", None)
    right = named_copy(name.replace("1990", "2026"), imdb_id=None)
    assert right["languages"] == ["Polish"] and right["quality"]["audio"]
    assert group([right], language="Polish")[0]["recommended"]


@pytest.mark.parametrize("suffix", [
    "English.Subs.PL.AAC2.0", "English.Subs.PL.DDP2.0", "English.Subs.PL.DTS7.1",
    "PL Dub [GER] Subtitles", "PL Dub 【GER】 Forced Subs", "PL Dub Subtitles: (GER)",
    "PL_Dub_ENG?", "PL_Dub_MULTI?", "PL_Dub_English？", "PL.Dub.ENG?",
    "PL Dub (x264-ENG)", "PL Dub [x264-ENG]", "PL Dub (x264‑ENG)", "PL Dub (x264-ENG) WEB-DL",
    "PL Dub Subtitles: GER, ENG", "PL Dub GER,ENG Subtitles", "PL Dub Subtitles: GER， ENG",
    "PL Dub Subtitles: GER, SPA / ENG", "PL Dub Subtitles: GER / ENG",
    "PL Dub Subtitles: [GER], [ENG]", "PL Dub [GER], [ENG] Subtitles", "PL Dub GER (Subtitles)",
    "PL Dub [GER] Subs ENG", "PL Dub GER?", "PL_Dub_GER？",
])
def test_only_the_real_dub_can_meet_a_household_preference(suffix):
    marked = named_copy(f"Harbor Signal 2026 1080p {suffix}")
    clean = copy("plain", seeds=12)
    assert marked["languages"] == ["Polish"] and not marked["english"]
    for preference in ("English", "German", "Spanish"):
        for rows in ([marked], [marked, clean], [clean, marked]):
            choices = group(rows, country=FILM.country, language=preference, prefer="seeders")
            found = {"choices": choices, "packs": []}
            assert marked["manual_only"] == "Polish audio"
            assert play_order(found) == ([clean] if clean in rows else [])
            assert pick_release(found, "1080", None) == (clean if clean in rows else None)
    assert group([marked], language="Polish")[0]["recommended"]


@pytest.mark.parametrize("label", ["GER, ENG", "[GER AAC2.0] [ENG DDP2.0]", "GER / ENG", "ENG_AAC2.0"])
def test_languages_without_a_caption_heading_can_still_offer_audio(label):
    marked = named_copy(f"Harbor Signal 2026 1080p PL Dub {label}")
    assert marked["english"] and "Polish" in marked["languages"]
    assert play_order({"choices": group([marked], country=FILM.country)}) == [marked]


@pytest.mark.parametrize("tags", [
    "[PL AAC2.0]", "[PL AAC2.0] [ENG DDP2.0]", "[ENG DDP2.0] [PL AAC2.0] [GER DTS5.1]",
    "[PL AAC2.0]_[ENG DDP2.0]", "(PL AAC2.0).(ENG DDP2.0)", "[PL Dubbed]",
])
@pytest.mark.parametrize("year", [" 1990 1080p", " 1990_1080p", ".1990.1080p", "_(1990)_1080p", "-1990-1080p"])
def test_consecutive_track_labels_do_not_override_a_film_year(tags, year):
    name = f"Harbor Signal {tags}{year}"
    wrong = named_copy(name)
    assert wrong["confidence"]["year_differs"]
    assert not isinstance(match_release(name, FILM), Match)
    clean = copy("plain", seeds=12)
    for rows in ([wrong], [wrong, clean], [clean, wrong]):
        found = {"choices": group(rows, language="Polish", prefer="seeders"), "packs": []}
        assert play_order(found) == well_shared(found) == ([clean] if clean in rows else [])
        assert pick_release(found, "1080", None, country="Poland") == (clean if clean in rows else None)
    strong = named_copy(name.replace("1990", "2026"), imdb_id=None)
    assert strong["confidence"]["level"] == "strong" and "Polish" in strong["languages"]


@pytest.mark.parametrize("description", [
    "2026 1080p [PL] [Subtitles: GER, ENG]", "2026 1080p Audio: Polish, Subtitles: English",
    "[PL Dubbed] 2026 1080p", "2026 1080p PL Dub Subtitles: GER,_ENG",
    "2026 1080p PL Dub Subtitles: [GER]_[ENG]", "2026 1080p PL_Dub_ENG-Editor",
    "2026 1080p PL Dub [GER Forced] Subs", "2026 1080p PL Dub x264-ENG [Team Orbit]",
    "2026 1080p [PL] [Subs GER/ENG]", "2026 1080p [PL] Subtitles: GER, ENG",
    "2026 1080p [Audio: Polish] [Subtitles: English]", "2026 1080p PL Dub [GER Soft] Subtitles",
    "2026 1080p PL Dub Subtitles: [GER].[ENG]", "2026 1080p PL Dub Subtitles: GER, ENG, SPA",
    "2026 1080p PL Dub x265-ENG [Group Orbit] [Team Two]", "2026 1080p PL_Dub_Multi-Editor",
    "2026 1080p [PL] [ENG/GER Subtitles]", "2026 1080p PL ENG/GER Subtitles",
    "2026 1080p Audio: Polish, English Subtitles", "2026 1080p [PL] [ENG, GER] Subtitles",
    "2026 1080p PL Dub [GER]_[ENG] Subtitles", "2026 1080p PL Dub Subtitles: GER ENG",
])
def test_track_fields_keep_subtitles_and_credits_out_of_household_choices(description):
    marked = named_copy("Harbor Signal " + description)
    clean = copy("plain", seeds=12)
    for language in ("German", "English", "Spanish"):
        for rows in ([marked], [marked, clean], [clean, marked]):
            choices = group(rows, language=language, prefer="seeders")
            found = {"choices": choices, "packs": []}
            assert play_order(found) == ([clean] if clean in rows else [])
            assert pick_release(found, "1080", None, country="Germany") == (clean if clean in rows else None)
            assert marked["languages"] == ["Polish"] and not marked["english"]
    assert group([marked], language="Polish")[0]["recommended"]


@pytest.mark.parametrize("suffix", [
    "Audio: Polish, English", "PL Dub [GER]_[ENG]", "[PL] [ENG AAC2.0] [Team Orbit]",
    "PL_Dub_ENG-AAC", "PL Dub [GER] [English]",
])
def test_scope_controls_keep_confirmed_english_audio(suffix):
    both = named_copy("Harbor Signal 2026 1080p " + suffix)
    assert both["english"] and "Polish" in both["languages"]
    assert play_order({"choices": group([both], country=FILM.country)}) == [both]


@pytest.mark.parametrize("tag", [
    "[Subtitles: ENG] [ITA AAC]", "ITA Dubbed Subtitles: [GER Forced], [ENG]",
    "[ITA AAC] [ENG]_[GER] Subs", "ITA_Dubbed_AAC@ENG_Editor", "ITA Dubbed x264-ENG by @Moth",
])
def test_an_italian_dub_cannot_win_on_caption_or_credit_evidence(tag):
    marked = named_copy(f"Harbor Signal 2026 1080p {tag}")
    assert marked["languages"] == ["Italian"] and not marked["english"]
    clean = copy("plain", seeds=12)
    for language in ("English", "German"):
        for rows in ([marked], [marked, clean], [clean, marked]):
            found = {"choices": group(rows, language=language, prefer="seeders"), "packs": []}
            assert play_order(found) == ([clean] if clean in rows else [])
            assert pick_release(found, "1080", None) == (clean if clean in rows else None)
    assert group([marked], language="Italian")[0]["recommended"]


@pytest.mark.parametrize("label", ["[Audio: ENG]", "[ENG DDP5.1]", "[Dubbed ENG]"])
@pytest.mark.parametrize("gap", [".", " — ", "‑", "_", " "])
def test_label_order_and_punctuation_cannot_hide_a_conflicting_year(label, gap):
    name = f"Harbor Signal [ITA AAC2.0]{gap}{label}{gap}1990_1080p"
    wrong = named_copy(name)
    assert wrong["confidence"]["year_differs"]
    assert not isinstance(match_release(name, FILM), Match)
    found = {"choices": group([wrong, copy("plain", seeds=12)], prefer="seeders"), "packs": []}
    assert wrong not in play_order(found) and pick_release(found, "1080", None) != wrong
    right = named_copy(name.replace("1990", "2026"), imdb_id=None)
    assert right["confidence"]["level"] == "strong" and right["english"]


@pytest.mark.parametrize("gap", [" ", ".", "_", "‑", " — "])
def test_explicit_audio_and_caption_fields_are_independent_in_both_orders(gap):
    for language, expected in (("PL", "Polish"), ("ITA", "Italian"), ("SPA", "Spanish")):
        for audio, captions, english in (
            (f"[Audio: {language} / ENG]", "[Subtitles: GER / RUS]", True),
            (f"[{language} AAC]", "[Subtitles: ENG]", False),
            (f"[Audio: {language}]", "[ENG / GER Forced Subs]", False),
        ):
            for fields in (audio + gap + captions, captions + gap + audio):
                marked = named_copy(f"Harbor Signal 2026 1080p {fields}")
                assert marked["languages"] == [expected] and marked["english"] is english, fields


@pytest.mark.parametrize("gap", ["_", ".", " "])
def test_year_separator_does_not_turn_aliases_into_tracks_or_reject_audio(gap):
    alias = named_copy(f"Harbor Signal (The Italian Vale 2) 2026{gap}1080p")
    assert not alias["languages"]
    dub = named_copy(f"Harbor Signal [Dubbed ITA] 2026{gap}1080p", imdb_id=None)
    assert dub["languages"] == ["Italian"] and dub["confidence"]["level"] == "strong"


def test_an_episode_title_cannot_supply_english_audio():
    episode = Target("series", "tt0000002", "Harbor Signal", season=2, episode=4)
    for title in ("English.Lesson", "The.English.Patient", "Dual.Identity"):
        m = match_release(f"Harbor.Signal.S02E04.{title}.1080p.ITA.Dubbed", episode)
        assert isinstance(m, Match) and m.quality.languages == ["Italian"] and not m.quality.multi_audio
    m = match_release("Harbor.Signal.S02E04.[ENG AAC].1080p.ITA.Dubbed", episode)
    assert isinstance(m, Match) and m.quality.multi_audio


@pytest.mark.parametrize("gap", [" ", ".", "_", "‑", " — ", "-"])
def test_caption_modifiers_and_channel_counts_do_not_change_the_selected_audio(gap):
    for audio in ("[ITA]", "[ITA AAC]", "ITA AAC2.0", "[Audio: ITA]", "ITA Dubbed", "[ITA DDP 5.1]"):
        for captions in ("[ENG]_[GER] Subs", "[GER Forced] [ENG] Subtitles", "Subtitles: [GER Forced], [ENG]"):
            marked = named_copy(f"Harbor Signal 2026 1080p {audio}{gap}{captions}")
            assert marked["languages"] == ["Italian"] and not marked["english"], marked["title"]


def test_nonbreaking_separator_does_not_join_a_year_to_the_resolution():
    for dash in ("‑", "–", "—", "−"):
        name = f"Harbor Signal [ITA AAC2.0]{dash}[Audio: ENG]{dash}1990{dash}1080p"
        wrong = named_copy(name)
        assert wrong["confidence"]["year_differs"]
        assert not isinstance(match_release(name, FILM), Match)
        assert not play_order({"choices": group([wrong])})


@pytest.mark.parametrize("imdb_id", [FILM.imdb_id, None])
@pytest.mark.parametrize("description", [
    "AAC ITA [ENG] Subs", "ITA Dubbed Subtitles: [GER SDH], [ENG]",
    "[ENG/GER] Subs, ITA Dubbed", "ITA Dubbed Subtitles: [GER], [ENG] [AAC 2.0]",
    "Burnt‑In [Subs: ENG]", "ITA Dubbed by ENG_Editor",
])
def test_independent_audio_fields_survive_before_and_after_captions(description, imdb_id):
    marked = named_copy("Harbor Signal 2026 1080p " + description, imdb_id=imdb_id)
    if description.startswith("Burnt"):
        assert "Hardcoded subtitles" in marked["quality"]["flags"]
    else:
        assert marked["languages"] == ["Italian"] and not marked["english"]
    clean = copy("plain", seeds=12)
    for rows in ([marked], [marked, clean], [clean, marked]):
        found = {"choices": group(rows, country=FILM.country, prefer="seeders"), "packs": []}
        assert play_order(found) == ([clean] if clean in rows else [])
        assert pick_release(found, "1080", None) == (clean if clean in rows else None)


@pytest.mark.parametrize("field", ["[Subtitles: GER]", "[ITA AAC2.0]", "[Audio: ITA]"])
@pytest.mark.parametrize("suffix", ["‑WEB-DL.1080p", "—BluRay.1080p", " 1080p"])
def test_year_survives_every_track_field_and_source_separator(field, suffix):
    name = f"Harbor Signal {field} [Audio: ENG] 1990{suffix}"
    marked = named_copy(name)
    assert marked["confidence"]["year_differs"] and not isinstance(match_release(name, FILM), Match)
    assert not play_order({"choices": group([marked])})
    assert named_copy(name.replace("1990", "2026"), imdb_id=None)["confidence"]["level"] == "strong"


def test_closing_a_title_parenthesis_cannot_open_an_audio_label():
    target = Target("series", "tt0000002", "Harbor Signal", season=2, episode=4)
    for part in ("(Part.2)", "[Act 1]", "(Finale)"):
        result = match_release(f"Harbor.Signal.S02E04.{part}.English.Lesson.1080p.ITA.Dubbed", target)
        assert isinstance(result, Match) and not result.quality.multi_audio
        assert result.quality.languages == ["Italian"]


def test_pre_year_audio_field_retains_the_codec_across_separators():
    for gap in (" ", ".", "_", " — "):
        result = match_release(f"Harbor Signal [ITA AAC]{gap}2026 1080p", FILM)
        assert isinstance(result, Match) and result.quality.audio == "aac"
        assert result.quality.languages == ["Italian"]


def _automatic_choice_probes():
    """Synthetic descriptions independent of the parser's vocabularies."""
    gaps = (" ", ".", "_", " — ", "‑", ", ")
    audio = ("ITA Dubbed", "Dubbed ITA", "AAC ITA", "ITA Audio", "Audio: ITA",
             "[Audio: ITA]", "[ITA AAC]", "[ITA]", "ITA AAC 2.0", "[ITA Dubbed]")
    captions = (
        "[ENG] Subs", "[ENG] [GER] Subs", "[GER] [ENG] Subs", "[ENG/GER] Subs",
        "[ENG Forced] Subs", "[Subtitles: GER, ENG]", "Subtitles: [GER Forced], [ENG]",
        "Subtitles: [GER SDH], [ENG]", "Subtitles: [GER SRT], [ENG]", "Subtitles: [Forced ENG]",
        "Subtitles: ENG, GER", "Subtitles: GER, ENG", "[GER, ENG Subs]", "ENG (Subs)", "[ENG] [Forced Subs]",
    )
    for track, gap, subs in product(audio, gaps, captions):
        yield "dub", f"2026 1080p {track}{gap}{subs}"
        # A final bare [ITA] can be another subtitle. It cannot prove a soundtrack.
        ambiguous = subs.startswith("Subtitles:") and track == "[ITA]"
        yield "unknown" if ambiguous else "dub", f"2026 1080p {subs}{gap}{track}"
    # A detached codec cannot release the last caption from a closed list.
    # Nor can another caption heading claim the preceding soundtrack.
    descriptions = ("Audio: ITA", "ITA Dubbed", "ITA Dubbed AAC 2.0", "[ITA AAC]", "AAC ITA", "ITA AAC", "ITA Audio")
    lists = ("[ENG] Subs, [GER] Subs", "[GER] Subs, [ENG] Subs", "Subtitles: [GER/ENG] AAC 2.0",
             "[ENG/GER] Subs", "[GER/ENG] Subs", "Subtitles: [GER SDH], [ENG] AAC", "Subtitles: [GER Forced], [ENG] AAC")
    for track, gap, subs in product(descriptions, (" ", ".", "_", ", "), lists):
        yield "dub", f"2026 1080p {track}{gap}{subs}"
    tags = ("[Audio: ENG]", "[ITA AAC2.0] [Audio: ENG]", "[Subtitles: GER] [Audio: ENG]",
            "[Audio: ENG] [Subtitles: GER]")
    for tag, gap, dash, source in product(tags, gaps[:-1], "-‑–—−", ("1080p", "WEB-DL", "BluRay", "x264")):
        yield "year", f"{tag}{gap}1990{dash}{source} 1080p"
    burns = ("Burnt-In", "Burnt‑In", "Burnt—In", "Hard", "[Hard]", "[Burnt In]")
    headings = ("[Subs: ENG]", "(Subs ENG/GER)", "[Subs]", "Subs", "Subtitles")
    for burn, gap, heading in product(burns, gaps[:-1], headings):
        yield "permanent", f"2026 1080p {burn}{gap}{heading}"


def test_automatic_choices_across_separators_and_field_order():
    clean = copy("plain", seeds=12)
    for kind, description in _automatic_choice_probes():
        marked = named_copy("Harbor Signal " + description)
        if kind == "year":
            assert marked["confidence"]["year_differs"], description
        elif kind == "permanent":
            assert "Hardcoded subtitles" in marked["quality"]["flags"], description
        elif kind == "unknown":
            assert not marked["languages"] and marked["language"] == "Check audio language", description
        else:
            assert marked["languages"] == ["Italian"] and not marked["english"], description
        for rows in ([marked, clean], [clean, marked]):
            found = {"choices": group(rows, country=FILM.country, language="English", prefer="seeders"), "packs": []}
            assert play_order(found) == [clean], description
            assert pick_release(found, "1080", None, country=FILM.country) == clean, description


@pytest.mark.parametrize("suffix", [
    "2026 1080p Audio: ITA [ENG] Subs, [GER] Subs",
    "2026 1080p ITA Dubbed AAC 2.0 [ENG/GER] Subs",
    "2026 1080p ITA Dubbed Subtitles: [GER/ENG] AAC 2.0",
    "[Audio: ITA, Subtitles: ENG] 2026 1080p",
    "2026 1080p Burnt‑In [English Subtitles]",
    "US [Subtitles: ENG] 1990 1080p",
    "[Hard Subs: ENG] [ITA Dub] 1990 1080p",
    "—1990 1080p",
    "(US) [Subtitles: ENG] 1990 1080p",
    "2026 1080p AAC Audio: ITA [ENG] Subs",
    "2026 1080p ITA Dubbed | Subtitles: GER, ENG | AAC 2.0",
    "2026 ITA Dubbed 1080p WEB-DL [ENG], [GER] Subs",
    "2026 1080p Burnt‑In [English] Subtitles",
    "2026 ITA Dubbed 1080p WEB-DL [GER], [ENG] Subs",
    "2026 ITA Dubbed 1080p WEB-DL [ENG]/[GER] Subs",
    "2026 ITA Dubbed 1080p WEB-DL [GER]/[ENG] Subs",
    "2026 1080p [ITA] [ENG] Subs | AAC 2.0",
    "(US), [Subtitles: ENG] 1990 1080p",
    "(US) | [Subtitles: ENG] 1990 1080p",
    "2026 1080p AAC Audio ITA [ENG] Subs",
    "2026 1080p AAC Audio = ITA [ENG] Subs",
    "2026 1080p AAC Audio - ITA [ENG] Subs",
    "2026 1080p AAC Audio: ITA [ENG SDH] Subs",
    "2026 1080p Burnt‑In [English SDH] Subtitles",
    "2026 1080p ITA Dubbed | Subtitles: GER, ENG; AAC 2.0",
    "2026 1080p ITA Dubbed 1080p WEB-DL AAC 2.0 [ENG/GER] Subs",
    "2026 1080p ITA Dubbed 1080p WEB-DL [ENG] [GER] Subs",
])
def test_automatic_choice_respects_field_boundaries(suffix):
    name = "Harbor Signal" + ("" if suffix.startswith("—") else " ") + suffix
    marked = named_copy(name)
    if "1990" in suffix:
        assert marked["confidence"]["year_differs"]
        current = match_release(name.replace("1990", "2026"), FILM)
        assert isinstance(current, Match) and not current.year_differs
    elif "Burnt" in suffix:
        assert "Hardcoded subtitles" in marked["quality"]["flags"]
    else:
        assert marked["languages"] == ["Italian"] and not marked["english"]
    clean = copy("plain", seeds=12)
    for rows in ([marked, clean], [clean, marked]):
        found = {"choices": group(rows, country=FILM.country, language="English", prefer="seeders"), "packs": []}
        assert play_order(found) == [clean]
        assert pick_release(found, "1080", None, country=FILM.country) == clean


def test_region_and_track_labels_do_not_hide_a_remake():
    fields = ("[Hard Subs: ENG]", "[ITA AAC]", "[Audio: ITA, Subtitles: ENG]", "[Subtitles: ENG]")
    for region, field, gap in product(("US ", "", "UK "), fields, ("—", "–", "_", " ")):
        wrong = f"Harbor Signal {region}{field}{gap}1990{gap}WEB-DL.1080p"
        assert named_copy(wrong)["confidence"]["year_differs"], wrong
        current = match_release(wrong.replace("1990", "2026"), FILM)
        assert isinstance(current, Match) == (region != "UK "), wrong


@pytest.mark.parametrize("region", ["(US)", "[US]", "【US】"])
def test_region_after_year_cannot_hide_a_separate_audio_track(region):
    name = f"Harbor Signal 2026 {region} 1080p [Audio: ITA / ENG]"
    marked = named_copy(name)
    assert marked["languages"] == ["Italian"] and marked["english"]
    assert group([marked], country=FILM.country)[0]["recommended"]


def test_caption_fields_remain_separate_across_quality_tags():
    tracks = ("[ITA]", "ITA Dubbed", "[ITA AAC]", "AAC ITA", "AAC Audio: ITA", "Audio - ITA",
              "ITA Dubbed WEB-DL", "ITA Dubbed WEB-DL AAC 2.0", "ITA AAC 2.0", "ITA Dubbed |")
    captions = ("[ENG] Subs", "[ENG SDH] Subs", "[GER] [ENG] Subs", "[ENG] [GER] Subs", "[ENG/GER] Subs",
                "Subtitles: GER, ENG", "Subtitles: [ENG SDH], [GER]", "[ENG SDH] [GER] Subs",
                "[GER] [ENG SDH] Subs", "[ENG] [GER SDH] Subs")
    for audio, subs, codec in product(tracks, captions, (" | AAC", "; AAC", "", " | AAC 2.0", " [AAC 2.0]")):
        title = f"Harbor Signal 2026 1080p {audio} {subs}{codec}"
        marked = named_copy(title)
        assert marked["languages"] == ["Italian"] and not marked["english"], title


@pytest.mark.parametrize("metadata", [
    "2026 1080p [ITA] [ENG] Subs, [GER] Subs",
    "2026 Dubbed ITA 1080p WEB-DL [ENG] [GER] Subs",
    "2026 Dubbed SPA 1080p WEB-DL [ENG] [GER] Subs",
    "2026 [ITA AAC] 1080p WEB-DL [ENG] [GER] Subs",
    "2026 1080p ITA Dubbed | Subtitles: GER, ENG — AAC 2.0",
    "2026 1080p ITA Dubbed | Subtitles: GER, ENG / AAC 2.0",
    "2026 1080p ITA Dubbed | Subtitles: GER, ENG, AAC 2.0",
    "(US) / [Subtitles: ENG] 1990 1080p",
    "（US） ［Subtitles: ENG］ 1990 1080p",
    "(US) [Subtitles: ENG] [AAC 2.0] 1990 1080p",
    "2026 1080p Burnt‑In [English HI] Subtitles",
    "2026 1080p ITA Dubbed ENG HI Subs",
])
def test_automatic_choices_require_independent_audio_evidence(metadata):
    name = f"Harbor Signal {metadata}"
    marked = named_copy(name)
    clean = copy("plain", seeds=12)
    for rows in ([marked, clean], [clean, marked]):
        found = {"choices": group(rows, country=FILM.country, language="English", prefer="seeders"), "packs": []}
        assert play_order(found) == [clean]
        assert pick_release(found, "1080", None, country=FILM.country) == clean
    if "1990" in metadata:
        assert marked["confidence"]["year_differs"]
        original = Target("movie", FILM.imdb_id, "Harbor Signal", "1990", FILM.country)
        current = match_release(name, original)
        assert isinstance(current, Match) and not current.year_differs
    elif "Burnt" in metadata:
        assert "Hardcoded subtitles" in marked["quality"]["flags"]
    else:
        assert marked["languages"] == ["Spanish" if "SPA" in metadata else "Italian"]
        assert not marked["english"]


def test_caption_formats_preserve_permanent_warnings_without_brackets():
    for label, language, form in product(("Burnt-In", "Hard"), ("ENG", "[English]"), ("HI", "SDH", "CC")):
        marked = named_copy(f"Harbor Signal 2026 1080p {label} {language} {form} Subs")
        assert "Hardcoded subtitles" in marked["quality"]["flags"], marked["title"]


def test_caption_lists_do_not_displace_audio_across_source_fields():
    audio = ("Dubbed ITA", "ITA Dubbed", "[ITA AAC]", "[ITA]", "ITA AAC 2.0", "Audio: ITA")
    quality = ("", "1080p WEB-DL", "1080p WEB-DL AAC 2.0")
    captions = ("[ENG] Subs, [GER] Subs", "[GER] Subs, [ENG] Subs", "[ENG] [GER] Subs",
                "[GER] [ENG] Subs", "Subtitles: GER, ENG", "Subtitles: ENG, GER", "ENG HI Subs")
    for track, source, subs, tail in product(audio, quality, captions, ("", " — AAC", " / AC3", ", DDP5.1")):
        name = f"Harbor Signal 2026 {track} {source} {subs}{tail}"
        marked = named_copy(name)
        assert marked["languages"] == ["Italian"] and not marked["english"], name
    for track in ("[Audio: ENG]", "[ENG AAC]", "ENG AAC", "Audio: ENG"):
        marked = named_copy(f"Harbor Signal 2026 ITA Dubbed 1080p {track} [GER] Subs")
        assert marked["english"] and marked["languages"] == ["Italian"], track


def test_year_after_subtitle_and_codec_fields_with_mixed_separators():
    for country, gap, block in product(("(US)", "（US）", "US"), (" / ", " ／ ", " | ", " — ", "_"),
                                       ("[Subtitles: ENG]", "［Subtitles: ENG］", "[ENG HI] [AAC 2.0]")):
        name = f"Harbor Signal {country}{gap}{block}{gap}1990 1080p"
        assert named_copy(name)["confidence"]["year_differs"], name
        assert isinstance(match_release(name.replace("1990", "2026"), FILM), Match), name


def test_subtitle_and_soundtrack_permutations_cannot_displace_a_clean_copy():
    tracks = ("Dubbed ITA", "ITA Dubbed", "[ITA AAC]", "Audio: ITA", "[ITA]", "AAC Dubbed ITA", "[Audio: ITA]")
    lists = (
        "[ENG] Subs, [GER] Subs", "[ENG] Subs: [GER] Subs", "[ENG] Subs / [GER] Subs",
        "[ENG] SDH, [GER] Subs", "ENG HI Subs", "Subtitles: [ENG SDH]", "Subtitles: [ENG SDH], [GER CC]",
        "Subtitles: GER, ENG", "Subtitles: GER and ENG", "Subtitles: GER/ENG / Audio: AAC 2.0",
        "[ENG] [GER] Subs", "[ENG / GER] Subs", "[ENG] [GER SDH] Subs", "［ENG］ ［GER］ Subs",
        "[Subtitles: ENG]", "[ENG SDH]", "[ENG] HI, [GER] CC", "[ENG] CC, [GER] SDH",
        "[ENG] [GER] Forced Subs", "[GER] Subs, [ENG] Subs", "[GER SDH] [ENG] Subs", "Subtitles: ENG, GER",
        "Subtitles: ENG, GER / AAC 2.0", "Subtitles: ENG, GER [AAC 2.0]",
    )
    clean = copy("plain", seeds=12)
    for track, subs, gap in product(tracks, lists, (" ", " / ", " | ", ", ", " — ", "_")):
        for fields in ((track, subs), (subs, track)):
            name = "Harbor Signal 2026 1080p " + gap.join(fields)
            marked = named_copy(name)
            assert not marked["english"], name
            assert marked["languages"] == ["Italian"] or marked["language"] == "Check audio language", name
            for rows in ([marked, clean], [clean, marked]):
                found = {"choices": group(rows, country=FILM.country, language="English", prefer="seeders"), "packs": []}
                assert play_order(found) == [clean], name
                assert pick_release(found, "1080", None, country=FILM.country) == clean, name


@pytest.mark.parametrize("region", ["( US )", "(US) ·", "[ US ] •", "（ US ）", "(US) /"])
def test_padded_country_before_metadata_preserves_year(region):
    name = f"Harbor Signal {region} [Subtitles: ENG] 1990 1080p"
    assert named_copy(name)["confidence"]["year_differs"]
    original = Target("movie", FILM.imdb_id, "Harbor Signal", "1990", FILM.country)
    assert isinstance(match_release(name, original), Match)


@pytest.mark.parametrize("feature", ["HI", "SDH", "CC", "Forced"])
def test_permanent_caption_intent_survives_a_format_or_language(feature):
    for tag in (f"Burnt‑In [{feature}] Subtitles", f"[Burnt‑In English {feature} Subtitles]"):
        for name in (f"Harbor Signal {tag} 2026 1080p", f"Harbor Signal 2026 1080p {tag}"):
            marked = named_copy(name)
            assert "Hardcoded subtitles" in marked["quality"]["flags"], name
            assert not play_order({"choices": group([marked], country=FILM.country)})


def test_ambiguous_caption_tail_does_not_imply_an_english_soundtrack():
    for tag in ("[English HI] Subs, [ITA]", "Subtitles: [GER SDH] [ITA]", "Subtitles: [GER SDH], [ENG HI] [ITA]"):
        marked = named_copy(f"Harbor Signal 2026 1080p {tag}")
        assert not marked["english"] and marked["language"] == "Check audio language", tag
    for tag in ("Audio: ITA, Subtitles: [ENG HI]", "AAC / Dubbed ITA [ENG] Subs",
                "ITA Dubbed | Subtitles: GER, ENG / Audio: AAC 2.0, AC3 5.1", "ITA Dubbed | Subtitles: GER & ENG"):
        marked = named_copy(f"Harbor Signal 2026 1080p {tag}")
        assert marked["languages"] == ["Italian"] and not marked["english"], tag


def test_repeated_caption_headings_preserve_evidence_in_both_directions():
    for tag in ("[ITA] [ENG] Subs, [GER] Subs, [SPA] Subs", "Dubbed ITA Subtitles = GER, ENG",
                "Dubbed ITA Subs (ENG HI)", "Dubbed ITA Subtitles: ENG (SDH)", "ITA Dubbed Subs: GER + ENG"):
        marked = named_copy(f"Harbor Signal 2026 1080p {tag}")
        assert marked["languages"] == ["Italian"] and not marked["english"], tag
    for tag in ("[Audio: ITA / ENG] Subtitles: GER and SPA", "[ITA AAC] [ENG AAC] [GER SDH]",
                "Audio: ITA / ENG | Subtitles: GER and SPA", "ITA Dubbed [ENG AAC] [GER] Subs"):
        marked = named_copy(f"Harbor Signal 2026 1080p {tag}")
        assert marked["languages"] == ["Italian"] and marked["english"], tag
        assert play_order({"choices": group([marked], country=FILM.country)}) == [marked]


@pytest.mark.parametrize("title", ["Harbor Signal!", "Harbor Signal?", "North (Part One)", "Echo [Side A]"])
def test_title_punctuation_ends_before_metadata(title):
    current = Target("movie", FILM.imdb_id, title, "2026", FILM.country)
    original = Target("movie", FILM.imdb_id, title, "1990", FILM.country)
    for field in ("[Subtitles: ENG]", "[Audio: ENG]", "【Subtitles: GER and ENG】", "[AAC 2.0]"):
        name = f"{title} {field} 1990 1080p"
        m = match_release(name, current, imdb_id=current.imdb_id)
        assert isinstance(m, Match) and m.year_differs, name
        assert isinstance(match_release(name, original), Match), name
    for tag in ("ITA ENG", "Dual Audio", "MULTI"):
        name = f"{title} 1080p WEB-DL H264 AAC 2.0 {tag}.mkv"
        m = match_release(name, current, imdb_id=current.imdb_id)
        assert isinstance(m, Match) and m.quality.multi_audio, name


def test_caption_connectors_are_recognized_before_a_remake_year():
    for field in ("【Subtitles: GER and ENG】", "[Subtitles: GER and ENG] [AAC 2.0]"):
        name = f"Harbor Signal (US) {field} 1990 1080p"
        assert named_copy(name)["confidence"]["year_differs"]
        assert isinstance(match_release(name.replace("1990", "2026"), FILM), Match)


def test_repeated_headings_and_localized_captions_do_not_override_the_dub():
    subs = ("Subs: ENG, Subs: GER", "Subs: GER, Subs: ENG", "Subtitles: [GER] SDH, [ENG]",
            "English (US) Subtitles", "ENG Forced Only Subs", "Subtitles: GER (DE), ENG (US)", "[ENG-US] Subs",
            "[ENG] (US) Subs")
    clean = copy("plain", seeds=12)
    for audio, caption, gap in product(("Audio: ITA", "Dubbed ITA", "ITA Dubbed", "[ITA AAC]"), subs, (" / ", ", ", " ")):
        for pair in ((audio, caption), (caption, audio)):
            name = "Harbor Signal 2026 1080p " + gap.join(pair)
            marked = named_copy(name)
            assert marked["languages"] == ["Italian"] and not marked["english"], name
            for rows in ([marked, clean], [clean, marked]):
                found = {"choices": group(rows, country=FILM.country, language="English", prefer="seeders"), "packs": []}
                assert play_order(found) == [clean], name
                assert pick_release(found, "1080", None, country=FILM.country) == clean, name


def test_localized_permanent_captions_require_a_choice():
    for label, detail, heading in product(("Hard", "Burnt‑In"), ("English (US)", "[ENG-US]", "[HI]"), ("Subs", "Captions")):
        name = f"Harbor Signal 2026 1080p {label} {detail} {heading}"
        marked = named_copy(name)
        assert "Hardcoded subtitles" in marked["quality"]["flags"], name
        assert not play_order({"choices": group([marked], country=FILM.country)})


def test_explicit_audio_survives_an_independent_list_of_caption_languages():
    for track, subs, gap in product(("Audio: ENG", "[Audio: ENG]", "[ENG AAC]", "ENG AC3 5.1"),
                                    ("Subtitles: [ENG], [GER]", "Subtitles: [GER] and [ENG]", "Subtitles: [GER], [SPA]"),
                                    (" | ", " — ", ", ")):
        for pair in ((track, subs), (subs, track)):
            name = "Harbor Signal 2026 1080p " + gap.join(pair)
            marked = named_copy(name)
            assert marked["english"] and not marked["languages"], name
            assert play_order({"choices": group([marked], country=FILM.country)}) == [marked]
    for tracks, subs in product(("Audio: ITA, ENG", "[ITA] [ENG]", "Dual Audio ENG ITA", "Audio: ENG, ITA"),
                                ("[ENG] Subs", "[GER] [ENG] Subs", "ENG HI Subs", "[English HI] Subs, [GER] Subs")):
        marked = named_copy(f"Harbor Signal 2026 1080p {tracks} — {subs}")
        assert marked["languages"] == ["Italian"] and marked["english"], (tracks, subs)

    for tracks in ("ITA ENG AC3 5.1", "ENG ITA Dual Audio", "[ITA] [ENG]"):
        marked = named_copy(f"Harbor Signal 2026 1080p [English HI] Subs, [GER] Subs / {tracks}")
        assert marked["english"] and marked["languages"] == ["Italian"], tracks


def test_a_caption_list_alone_cannot_turn_a_dub_into_a_bilingual_release():
    for tag in ("ITA Dubbed Subtitles: [GER], ENG AAC 2.0", "Dubbed ITA [ENG] [ENG] Subs",
                "ITA Dubbed [ENG] [GER SDH] Subs"):
        marked = named_copy(f"Harbor Signal 2026 1080p {tag}")
        assert not marked["english"] and marked["languages"] == ["Italian"], tag


def test_dual_audio_binds_to_the_adjacent_pair_not_a_caption_list():
    for tag in ("ENG ITA Dual Audio / [GER] [ENG] Subs", "Subtitles: [GER] / ENG ITA Dual Audio"):
        marked = named_copy(f"Harbor Signal 2026 1080p {tag}")
        assert marked["english"] and marked["languages"] == ["Italian"], tag


@pytest.mark.parametrize("audio, expected", [
    ("[ITA]", ["Italian"]), ("Audio: ITA / GER", ["Italian", "German"]),
    ("Audio: GER, ITA", ["German", "Italian"]), ("[Audio: ITA / GER]", ["Italian", "German"]),
])
def test_repeated_prefix_headings_preserve_the_entire_audio_list(audio, expected):
    clean = copy("plain", seeds=12)
    for gap, caption in product((" ", ", ", " / ", " — "), ("Subs: ENG, Subs: SPA", "Subs: SPA, Subs: ENG")):
        name = f"Harbor Signal 2026 1080p {audio}{gap}{caption}"
        marked = named_copy(name)
        assert marked["languages"] == expected and not marked["english"], name
        for rows in ([marked, clean], [clean, marked]):
            result = {"choices": group(rows, country=FILM.country, language="English", prefer="seeders"), "packs": []}
            assert play_order(result) == [clean], name
            assert pick_release(result, "1080", None, country=FILM.country) == clean, name


def test_exact_title_gap_ends_before_a_localized_field():
    for end, tag in product(("…", " ( )", " [ ]", "”", " (Part Two!)", " #", "+"),
                            ("[Subs: ENG]", "[Subtitles: ENG (US)]", "[Subtitles: ENG-US]", "[Subs: ENG] [AAC 2.0]")):
        title = "Harbor Signal" + end
        current = Target("movie", FILM.imdb_id, title, "2026", FILM.country)
        original = Target("movie", FILM.imdb_id, title, "1990", FILM.country)
        name = f"{title} {tag} 1990 1080p"
        m = match_release(name, current, imdb_id=current.imdb_id)
        assert isinstance(m, Match) and m.year_differs, name
        assert isinstance(match_release(name, original), Match), name


def test_locale_qualifiers_preserve_caption_scope_and_permanent_warnings():
    for region, heading in product(("( US )", "(NZ)", "(USA)", "[US]", "【UK】", "(United States)", "-GB"),
                                   ("Subs", "Captions", "Subtitles")):
        label = f"ENG {region} {heading}"
        marked = named_copy(f"Harbor Signal 2026 1080p Audio: ITA, {label}")
        assert marked["languages"] == ["Italian"] and not marked["english"], label
        burnt = named_copy(f"Harbor Signal 2026 1080p Burnt-In {label}")
        assert "Hardcoded subtitles" in burnt["quality"]["flags"], label


def test_bilingual_field_stays_eligible_beside_caption_headings():
    for track, subs, gap in product(("Audio: ITA / ENG", "Audio: ITA, ENG", "[ITA] [ENG]"),
                                    ("[GER] Subs", "Subs: GER, Subs: SPA"), (", ", " / ", " — ")):
        for pair in ((track, subs), (subs, track)):
            name = "Harbor Signal 2026 1080p " + gap.join(pair)
            marked = named_copy(name)
            # A bare pair following a prefix heading can still be
            # part of its caption list. Do not claim Italian audio there.
            ambiguous = pair[0].startswith("Subs:") and track == "[ITA] [ENG]"
            assert marked["languages"] == ([] if ambiguous else ["Italian"]), name
            assert marked["english"], name
            assert play_order({"choices": group([marked], country=FILM.country)}) == [marked]


def test_a_caption_list_and_an_unlabelled_pair_can_have_the_same_spelling():
    from_audio = "[ITA] [ENG]" + " " + "[GER] Subs"
    from_subtitles = "[ITA]" + " " + "[ENG] [GER] Subs"
    assert from_audio == from_subtitles
    for tag in (from_audio, "Audio: ITA, [ENG] [ENG] Subs", "Audio: ITA, [ENG] [GER] [ENG] Subs"):
        marked = named_copy(f"Harbor Signal 2026 1080p {tag}")
        assert not marked["english"] and marked["languages"] == ["Italian"], tag
        assert not play_order({"choices": group([marked], country=FILM.country)})


def test_closed_caption_field_ends_a_literal_bilingual_audio_pair():
    # [GER SDH] collapses to a caption placeholder. Like [GER Forced], it
    # still ends "Audio: ITA / ENG" and cannot claim the explicit English.
    clean = named_copy("Harbor Signal 2026 1080p WEB-DL H264 AC3", seeds=12)
    for gap, feat in product((", ", " ", " / ", " · ", " : ", " — ", " and ", " | "),
                             ("SDH", "HI", "CC", "Forced")):
        name = f"Harbor Signal 2026 1080p Audio: ITA / ENG{gap}[GER {feat}] Subs"
        marked = named_copy(name)
        assert marked["english"] and marked["languages"] == ["Italian"], name
        for pair in ([marked, clean], [clean, marked]):
            found = {"choices": group(pair, country=FILM.country, language="English", prefer="seeders"),
                     "packs": []}
            assert play_order(found)[0] == marked, name
            assert pick_release(found, "1080", None, country=FILM.country) == marked, name
    # A bracketed English item before the closed field may be a caption.
    # Without a literal pair it stays a manual choice.
    for tag in ("Audio: ITA, [ENG] [GER SDH] Subs", "[ITA] [ENG] [GER SDH] Subs"):
        caption = named_copy(f"Harbor Signal 2026 1080p {tag}")
        assert not caption["english"] and caption["languages"] == ["Italian"], tag
        assert not play_order({"choices": group([caption], country=FILM.country)}), tag


# Colon headings close their field (app.releases, field pass). Each name below
# was read wrongly before: a caption list lent its language to the
# soundtrack, or a caption heading's language replaced the explicit one.
@pytest.mark.parametrize("tag,languages", [
    ("ITA GER Subs: ENG, SPA / Audio: AAC 2.0, AC3 5.1", ["Italian", "German"]),
    ("Audio: ITA, GER / Subtitles: ENG, SPA / Audio: AAC 2.0, AC3 5.1", ["Italian", "German"]),
    ("[ITA] [GER] Subtitles: ENG, SPA [AAC 2.0] [AC3 5.1]", ["Italian", "German"]),
    ("ITA GER / Subtitles: ENG / Audio: AAC", ["Italian", "German"]),
    ("ITA GER Subs: ENG / AAC 2.0", ["Italian", "German"]),
    ("[ITA] Subs: ENG HI, Subs: SPA", ["Italian"]),
    ("WEB-DL [ITA] Subs: ENG HI, Subs: SPA", ["Italian"]),
    ("[PL] Subs: ENG HI, Subs: SPA", ["Polish"]),
    ("PL GER Subs: ENG, SPA / Audio: AAC 2.0", ["Polish", "German"]),
])
def test_a_caption_list_never_lends_english_to_a_foreign_soundtrack(tag, languages):
    marked = named_copy(f"Harbor Signal 2026 1080p {tag}")
    assert marked["languages"] == languages and not marked["english"], tag
    clean = copy("plain", seeds=12)
    for rows in ([marked], [marked, clean], [clean, marked]):
        found = {"choices": group(rows, country=FILM.country, language="English", prefer="seeders"), "packs": []}
        assert play_order(found) == ([clean] if clean in rows else []), tag
        assert pick_release(found, "1080", None, country=FILM.country) == (clean if clean in rows else None), tag
    if languages == ["Polish"]:
        assert group([marked], language="Polish")[0]["recommended"]


@pytest.mark.parametrize("tag,other", [
    ("Audio: ENG, ITA Subs: GER Subs: SPA Subs: FRE", "Italian"),
    ("Audio: ENG, ITA / Subtitles: GER / Subtitles: SPA / Subtitles: FRE", "Italian"),
    ("Audio: ENG, ITA Subtitles: [GER] Subtitles: [SPA] Subtitles: [FRE]", "Italian"),
    ("Dual Audio ENG ITA Subs: GER, Subs: SPA, Subs: FRE", "Italian"),
    ("Audio: PL, ENG Subs: GER Subs: SPA Subs: FRE", "Polish"),
])
def test_explicit_bilingual_audio_before_several_caption_headings_stays_automatic(tag, other):
    marked = named_copy(f"Harbor Signal 2026 1080p {tag}")
    assert marked["english"] and marked["languages"] == [other], tag
    assert marked["language"] == f"Multiple audio languages incl. {other}", tag
    clean = copy("plain", seeds=12)
    for rows in ([marked, clean], [clean, marked]):
        found = {"choices": group(rows, country=FILM.country, language="English", prefer="seeders"), "packs": []}
        assert play_order(found)[0] == marked, tag
        assert pick_release(found, "1080", None, country=FILM.country) == marked, tag


@pytest.mark.parametrize("tag", ["Audio: AAC 2.0 / Subtitles: ENG, POL", "Audio: AC3 5.1 Subs: ENG HI",
                                 "Audio: DTS 5.1, Subs: POL"])
def test_a_codec_only_audio_field_claims_no_caption_language(tag):
    marked = named_copy(f"Harbor Signal 2026 1080p {tag}")
    assert marked["languages"] == [] and "Polish" not in marked["language"], tag
    assert play_order({"choices": group([marked], country=FILM.country)}) == [marked], tag


# Round 1 review of #790: an unclear end keeps the old reading. A caption
# list that runs on past a separator the field pass does not join (•, 、,
# —, a bracketed modifier), or an audio list that touches a caption
# modifier through punctuation (ENG.SDH), must not become a bilingual
# soundtrack. Italian audio stays a manual choice in Play and Follow.
@pytest.mark.parametrize("tag", [
    "Audio: ITA / Subs: GER • ENG",
    "Audio: ITA / Subs: GER 、 ENG",
    "Audio: ITA / Subs: GER — ENG",
    "Audio: ITA / Subs: GER (Forced), ENG",
    "Audio: ITA / ENG.SDH",
    "Audio: ITA / ENG-SDH",
    "Audio: ITA / ENG_CC",
    "Audio: ITA",  # control
])
def test_an_unclear_field_end_never_turns_foreign_audio_bilingual(tag):
    marked = named_copy(f"Harbor Signal 2026 1080p {tag}")
    assert marked["languages"] == ["Italian"] and not marked["english"], tag
    clean = copy("plain", seeds=12)
    for rows in ([marked], [marked, clean], [clean, marked]):
        found = {"choices": group(rows, country=FILM.country, language="English", prefer="seeders"), "packs": []}
        assert play_order(found) == ([clean] if clean in rows else []), tag
        assert pick_release(found, "1080", None, country=FILM.country) == (clean if clean in rows else None), tag


# "and" joins an audio list only where the bracket reader also accepts it,
# so ENG and ITA stays the bilingual soundtrack it was before #790.
@pytest.mark.parametrize("tag,other", [
    ("Audio: ENG and ITA Subs: GER", "Italian"),
    ("Audio: ENG and ITA", "Italian"),  # control
    ("Audio: ENG and PL Subs: GER", "Polish"),
])
def test_and_between_audio_languages_keeps_the_bilingual_soundtrack(tag, other):
    marked = named_copy(f"Harbor Signal 2026 1080p {tag}")
    assert marked["english"] and marked["languages"] == [other], tag
    assert marked["language"] == f"Multiple audio languages incl. {other}", tag
    clean = copy("plain", seeds=12)
    for rows in ([marked], [marked, clean], [clean, marked]):
        found = {"choices": group(rows, country=FILM.country, language="English", prefer="seeders"), "packs": []}
        assert play_order(found)[0] == marked, tag
        assert pick_release(found, "1080", None, country=FILM.country) == marked, tag
