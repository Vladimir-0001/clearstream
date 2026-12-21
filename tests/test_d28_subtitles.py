"""Day 28: subtitles found, clean and in your language (docs/PLAY-NOW.md "Day 28: subtitles").

Owner, 2026-11-29: "i need more robust subtitles that don't look as gross"; "subtitles are not available on a number
of films … that should be added to library health"; "it defaults to another language in audio and or subtitles and
sometimes there are advertisements in the included subtitles"; "i should be able to set an account language that
everything attempts to default to". Fixtures only, never a real title.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import health, language, subfinder, subtitle_ads, subtitles, transcode
from app.routers import media
from tests.test_accounts import create, member

pytestmark = pytest.mark.usefixtures("fixture_account_cost")

FFMPEG = pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")


def _vtt(*cues: tuple[float, float, str]) -> bytes:
    def stamp(t: float) -> str:
        return f"{int(t // 3600):02d}:{int(t % 3600 // 60):02d}:{t % 60:06.3f}"

    return ("WEBVTT\n\n" + "".join(f"{stamp(a)} --> {stamp(b)}\n{text}\n\n" for a, b, text in cues)).encode()


def _texts(body: bytes) -> list[str]:
    return [block.split("\n", 1)[1].strip() for block in body.decode().split("\n\n")[1:] if "-->" in block]


# ----- advertisements (owner: "sometimes there are advertisements in the included subtitles")


def test_an_ad_at_the_start_and_one_at_the_end_are_dropped_and_dialogue_is_kept() -> None:
    body = _vtt((1, 4, "Downloaded from YTS.BZ"), (5, 8, "Official YIFY movies site:\nYTS.BZ"),
                (700, 703, "Go to www.example.com, she said."), (1500, 1503, "Directed by the river, we waited."),
                (3000, 3003, "Thanks for watching, sweetheart."), (5400, 5404, "Subtitles by explosiveskull"),
                (5410, 5414, "Support us and become VIP member\nto remove all ads from www.OpenSubtitles.org"))
    kept = _texts(subtitle_ads.clean(body))
    assert kept == ["Go to www.example.com, she said.", "Directed by the river, we waited.",
                    "Thanks for watching, sweetheart."]


def test_a_credit_mid_film_stays_and_a_whole_cue_address_counts_only_near_an_edge() -> None:
    """Guard: the credit rule ("Subtitles by …") and a bare address apply only near the start, the end or in a long
    silence, so a line in the middle of dialogue is never taken for an ad."""
    middle = [(1000 + i * 3, 1002 + i * 3, f"Line {i}") for i in range(10)]
    body = _vtt(*middle[:5], (1016, 1018, "Captions by the fire, then."), (1019, 1021, "example.com"), *middle[5:])
    assert len(_texts(subtitle_ads.clean(body))) == 12
    alone = _vtt(*middle[:5], (1200, 1203, "Resynced by somebody"), (1300, 1303, "Line after"))
    assert "Resynced by somebody" not in _texts(subtitle_ads.clean(alone))


def test_a_window_is_not_the_end_of_the_track() -> None:
    """A partial answer or window (``whole=False``) has no end of its own: its last cue is dialogue, not credits. And
    at a whole track's end a credit must read as one: short, no sentence ("Ripped by the wind, the sail gave.")."""
    body = _vtt((4000, 4003, "Line one"), (4004, 4006, "Ripped by DarkSide"))
    assert len(_texts(subtitle_ads.clean(body, whole=False))) == 2
    assert _texts(subtitle_ads.clean(body, whole=True)) == ["Line one"]
    line = _vtt((4000, 4003, "Line one"), (4004, 4006, "Ripped by the wind, the sail gave."))
    assert len(_texts(subtitle_ads.clean(line, whole=True))) == 2


@FFMPEG
def test_a_sidecar_with_ads_is_served_without_them(tmp_path: Path) -> None:
    video = _clip(tmp_path / "Film (2020)" / "Film.2020.mkv")
    (video.parent / "Film.2020.en.srt").write_text(
        "1\n00:00:01,000 --> 00:00:03,000\nDownloaded from YTS.MX\n\n"
        "2\n00:00:04,000 --> 00:00:05,000\nHello there.\n")
    body = asyncio.run(subtitles.vtt(video, "s0", tmp_path / "cache"))
    assert _texts(body) == ["Hello there."]


# ----- encodings


@FFMPEG
def test_a_greek_sidecar_that_isnt_utf8_reads_as_greek(tmp_path: Path) -> None:
    video = _clip(tmp_path / "Film (2020)" / "Film.2020.mkv")
    (video.parent / "Film.2020.el.srt").write_bytes("1\n00:00:01,000 --> 00:00:02,000\nΚαλημέρα\n".encode("cp1253"))
    body = asyncio.run(subtitles.vtt(video, "s0", tmp_path / "cache")).decode()
    assert "Καλημέρα" in body


# ----- the account's language (owner: "set an account language that everything attempts to default to")


def test_an_untagged_track_takes_its_language_from_its_title_and_never_matches_otherwise() -> None:
    assert subtitles.from_title("English SDH") == "en"
    assert subtitles.from_title("ENG 5.1") == "en"
    assert subtitles.from_title("Español Latino") == "es"
    assert subtitles.from_title("Forced") == "" and subtitles.from_title("Cat commentary") == ""
    found, _pictures = subtitles._embedded_tracks([
        {"codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "und", "title": "English"}},
        {"codec_type": "subtitle", "codec_name": "subrip", "tags": {"title": "Track 2"}}])
    assert [t["language"] for t in found] == ["en", ""]
    # Round 2 (the lead): an untagged FORCED track does come on under audio in another language (it can only be
    # translating that audio's foreign lines); an untagged full track never matches.
    assert language.pick_subtitle([{"id": "e1", "language": "", "forced": True}], "fr", "en") == "e1"
    assert language.pick_subtitle([{"id": "e2", "language": ""}], "fr", "en") is None


AUDIO = [{"index": 0, "language": "rus", "title": "Dub", "default": True},
         {"index": 1, "language": "eng", "title": "", "default": False},
         {"index": 2, "language": "eng", "title": "Director's commentary", "default": False}]


def test_a_foreign_track_first_and_flagged_default_doesnt_win_over_the_account_s_language() -> None:
    assert language.pick_audio(AUDIO, "en") == 1


def test_a_spanish_account_gets_spanish_audio_when_there_with_subtitles_off() -> None:
    audio = [{"language": "eng", "default": True}, {"language": "spa", "default": False}]
    assert language.pick_audio(audio, "es") == 1
    tracks = [{"id": "e0", "language": "es", "forced": False}, {"id": "e1", "language": "en", "forced": False}]
    marked = media._auto(tracks, "es")
    assert [t.get("auto") for t in marked] == ["other", None]  # on only under audio in another language


def test_an_english_account_on_a_spanish_only_file_gets_its_audio_with_english_subtitles_on() -> None:
    audio = [{"language": "spa", "default": True}]
    assert language.pick_audio(audio, "en") == 0
    tracks = [{"id": "e0", "language": "es", "forced": False, "label": "Spanish"},
              {"id": "e1", "language": "en", "forced": True, "label": "English (Forced)"},
              {"id": "e2", "language": "en", "forced": False, "label": "English (SDH)"},
              {"id": "e3", "language": "en", "forced": False, "label": "English"}]
    marked = {t["id"]: t.get("auto") for t in media._auto(tracks, "en")}
    assert marked == {"e0": None, "e1": "same", "e2": None, "e3": "other"}


def test_the_web_player_s_old_cases_hold_on_the_server() -> None:
    """Guard: the cases tests/player_details.cjs held for the web player's rule before it moved here (day 28)."""
    hollowmere = [{"id": "e0", "language": "en", "forced": True, "default": True},
                {"id": "e1", "language": "ko", "forced": False}]
    assert language.pick_subtitle(hollowmere, "ko", "en") == "e0", "flagged default and forced: taken"
    choices = [{"id": "f", "language": "en", "forced": True}, {"id": "s", "language": "en", "label": "English (SDH)"},
               {"id": "n", "language": "en", "label": "English"}]
    assert language.pick_subtitle(choices, "fr", "en") == "n", "a full track before SDH and forced-only ones"
    assert language.pick_subtitle([choices[1]], "fr", "en") == "s", "SDH when it is the only full track"
    assert language.pick_subtitle([choices[0]], "fr", "en") == "f", "else the forced one"
    uk = [{"id": "e0", "language": "uk", "forced": True}, {"id": "e1", "language": "en"}]
    assert language.pick_subtitle(uk, "en", "en") is None, "a forced Ukrainian track stays off"
    assert language.pick_subtitle([{"id": "e", "language": "en", "default": True}], "en", "en") is None
    assert language.pick_subtitle([*uk, {"id": "e2", "language": "en", "forced": True}], "", "en") == "e2"


def test_a_forced_track_alone_shows_under_both() -> None:
    tracks = [{"id": "s0", "language": "en", "forced": True}]
    assert media._auto(tracks, "en")[0]["auto"] == "any"


def test_b_never_sees_or_changes_a_s_language(make_client: Any, settings: Any) -> None:
    """table:user_language and language._known: per account. A's choice round-trips; B still reads the household's,
    sets its own, and leaves A's as it was."""
    admin = make_client(settings)
    from tests.conftest import login

    login(admin)
    create(admin, "kid")
    kid = member(admin, "kid")
    assert admin.get("/api/auth/session").json()["language"] == "en"
    assert admin.put("/api/auth/language", json={"language": "es"}).json()["language"] == "es"
    assert admin.get("/api/auth/session").json()["language"] == "es"
    assert kid.get("/api/auth/session").json()["language"] == "en"
    assert kid.put("/api/auth/language", json={"language": "fr"}).status_code == 200
    assert admin.get("/api/auth/session").json()["language"] == "es"
    assert kid.put("/api/auth/language", json={"language": "xx"}).status_code == 422
    kid.headers.pop("X-CSRF-Token")
    assert kid.put("/api/auth/language", json={"language": "de"}).status_code in (401, 403)


def test_a_new_database_never_reads_a_freed_one_s_language(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Day 32: the remembered choices were keyed by ``id(db)``; a new Database that landed on a freed one's address
    (1 in 300 in a probe) read the old account's language, and public CI's test_d30_subs_r3 flaked on it. Make every
    ``id`` the same, the worst case of that reuse: two live databases must still answer from their own rows."""
    from app.db import Database

    monkeypatch.setattr(language, "id", lambda _obj: 1, raising=False)  # the base keyed on id(): both aliased
    first, second = Database(tmp_path / "first.sqlite"), Database(tmp_path / "second.sqlite")
    first.initialize()
    second.initialize()
    language.choose(first, "ann", "fr", "l-box")
    assert (language.account(first, "ann", "en"), language.look(first, "ann")) == ("fr", "l-box")
    assert (language.account(second, "ann", "en"), language.look(second, "ann")) == ("en", None)
    # and a database that is freed leaves nothing behind for the next one to find
    del first, second
    import gc

    gc.collect()
    assert len(language._known) == 0


# ----- Library health: files without subtitles in a member's language


def test_health_says_which_files_lack_subtitles_in_a_member_s_language(authed: TestClient, media_root: Path) -> None:
    state = authed.app.state.cs  # type: ignore[attr-defined]
    for name in ("None.mkv", "Pictures.mkv", "English.mkv", "Unknown.mkv"):
        (media_root / name).write_bytes(b"\0" * 4096)
    state.indexer.scan()
    with state.db.connect() as conn:
        rows = {r["rel_path"]: r for r in conn.execute("SELECT * FROM media")}
    facts = {"None.mkv": {"languages": [], "forced": [], "unknown": 0, "pictures": 0},
             "Pictures.mkv": {"languages": [], "forced": [], "unknown": 0, "pictures": 2},
             "English.mkv": {"languages": ["en"], "forced": [], "unknown": 0, "pictures": 0},
             "Unknown.mkv": {"languages": [], "forced": [], "unknown": 1, "pictures": 0}}
    for rel, subs in facts.items():
        row = rows[rel]
        health.store(state.db, row["id"], rel, row["size"], row["mtime"],
                     {"status": "ok", "issues": [], "checked_at": time.time(), "version": health.VERSION,
                      "subtitles": subs})
    create(authed, "nina")
    nina = member(authed, "nina")
    assert nina.put("/api/auth/language", json={"language": "es"}).status_code == 200
    got = authed.get("/api/health").json()["subtitles"]
    assert got["missing"] == 4 and got["languages"] == {"en": 3, "es": 4} and got["pictures_only"] == 1
    assert got["looked_at"] == 4 and got["can_find"] is False
    assert {i["id"] for i in got["items"]} == {rows[r]["id"] for r in facts}
    assert all("nina" not in str(i) for i in got["items"])  # languages, never whose
    # a damaged-copy list is untouched: missing subtitles are no damage
    assert authed.get("/api/health").json()["counts"]["warning"] == 0


@FFMPEG
def test_the_check_records_a_file_s_subtitles_and_the_sweep_adds_them_to_older_results(tmp_path: Path) -> None:
    video = _clip(tmp_path / "Film (2020)" / "Film.2020.mkv", subtitle_language="fre")
    (video.parent / "Film.2020.en.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n")
    result = health.check(video, "video", tmp_path)
    assert result["subtitles"] == {"languages": ["en", "fr"], "forced": [], "unknown": 0, "pictures": 0}


# ----- finding subtitles (app/subfinder.py), with a fake provider


class FakeProvider:
    name = "fake"

    def __init__(self, languages: tuple[str, ...] = ("en",)) -> None:
        self.languages = languages
        self.searched: list[subfinder.Wanted] = []
        self.downloads: list[subfinder.Found] = []

    async def search(self, wanted: subfinder.Wanted) -> list[subfinder.Found]:
        self.searched.append(wanted)
        return [subfinder.Found(language=code, ref=f"{code}-1", exact=False) for code in wanted.languages
                if code in self.languages] + [subfinder.Found(language="en", ref="en-exact", exact=True)]

    async def download(self, found: subfinder.Found) -> bytes:
        self.downloads.append(found)
        return b"1\n00:00:01,000 --> 00:00:02,000\nFound line\n"


def test_found_subtitles_are_kept_beside_the_file_and_listed_as_its_own(authed: TestClient, media_root: Path,
                                                                       tmp_path: Path) -> None:
    state = authed.app.state.cs  # type: ignore[attr-defined]
    (media_root / "Film.mkv").write_bytes(b"\1" * 200_000)
    state.indexer.scan()
    with state.db.connect() as conn:
        row = conn.execute("SELECT * FROM media WHERE rel_path = 'Film.mkv'").fetchone()
    health.store(state.db, row["id"], "Film.mkv", row["size"], row["mtime"],
                 {"status": "ok", "issues": [], "checked_at": time.time(), "version": health.VERSION,
                  "subtitles": {"languages": [], "forced": [], "unknown": 0, "pictures": 0}})
    fake = FakeProvider()
    with _no_ffprobe():
        kept = asyncio.run(health.find_for(state, int(row["id"]), fake))
    assert kept == ["en"] and fake.downloads[0].ref == "en-exact", "the hash match first"
    assert fake.searched[0].languages == ("en",) and len(fake.searched[0].moviehash) == 16
    path = media_root / "Film.mkv"
    assert [p.name for p in subfinder.fetched(path)] == ["en.srt"]
    assert not path.with_suffix(".en.srt").exists(), "the library folder is never written"
    assert [(t["id"], t["language"]) for t in subtitles.tracks(path, stored=[], stamp=(row["size"], row["mtime"]))
            ] == [("fen", "en")], "round 2: a found subtitle's id is its language, never a place in the list"
    # Library health now counts it as having English
    assert authed.get("/api/health").json()["subtitles"]["missing"] == 0
    # A second ask fetches nothing again
    with _no_ffprobe():
        assert asyncio.run(health.find_for(state, int(row["id"]), fake)) == []
    assert len(fake.downloads) == 1
    # Another copy at the same path: the ones found for the first are dropped (their timing fitted that copy)
    subfinder.forget_replaced(path, row["size"] + 1)
    assert subfinder.fetched(path) == []


def test_today_s_downloads_are_capped(authed: TestClient) -> None:
    db = authed.app.state.cs.db  # type: ignore[attr-defined]
    for _ in range(subfinder.DAILY_DOWNLOADS):
        subfinder._spend(db)
    assert subfinder.remaining(db) == 0
    wanted = subfinder.Wanted("0" * 16, 1, None, None, None, ("en",))
    with pytest.raises(subfinder.OutOfDownloads):
        asyncio.run(subfinder.find(db, FakeProvider(), Path("/nowhere.mkv"), wanted))


def test_find_subtitles_is_the_administrator_s_and_says_when_it_isn_t_set_up(authed: TestClient,
                                                                           media_root: Path) -> None:
    state = authed.app.state.cs  # type: ignore[attr-defined]
    (media_root / "Film.mkv").write_bytes(b"\1" * 4096)
    state.indexer.scan()
    media_id = authed.get("/api/media").json()["items"][0]["id"]
    with _no_ffprobe():
        refused = authed.post(f"/api/media/{media_id}/subtitles/find")
    assert refused.status_code == 503 and "set up" in refused.json()["detail"]
    create(authed, "kid")
    assert member(authed, "kid").post(f"/api/media/{media_id}/subtitles/find").status_code == 403


def test_the_provider_needs_a_key_and_an_account(settings: Any) -> None:
    assert subfinder.provider_from(settings) is None
    keyed = settings.model_copy(update={"opensubtitles_api_key": _secret("k"), "opensubtitles_username": "u",
                                        "opensubtitles_password": _secret("p")})
    assert isinstance(subfinder.provider_from(keyed), subfinder.OpenSubtitles)
    assert "k" not in repr(keyed.opensubtitles_api_key)


def test_the_provider_s_secrets_can_come_from_files(tmp_path: Path, settings: Any) -> None:
    """As the other secrets (the environment shows in `docker inspect`): CLEARSTREAM_OPENSUBTITLES_*_FILE."""
    from app.config import Settings

    (tmp_path / "key").write_text("the-key\n")
    (tmp_path / "pw").write_text("the-password\n")
    made = Settings(**{**settings.model_dump(), "opensubtitles_api_key_file": tmp_path / "key",
                       "opensubtitles_password_file": tmp_path / "pw", "opensubtitles_username": "u"})
    assert made.opensubtitles_api_key.get_secret_value() == "the-key"
    assert made.opensubtitles_password.get_secret_value() == "the-password"


def test_the_opensubtitles_hash_reads_the_first_and_last_64_kib(tmp_path: Path) -> None:
    f = tmp_path / "x.bin"
    f.write_bytes(b"\0" * 131072)
    assert subfinder.moviehash(f) == f"{131072:016x}"


# ----- round 2: the desk's review (PLAY-NOW.md "Subtitles P0: the merge desk's review")


def test_a_huge_cue_is_cleaned_with_bounded_work() -> None:
    """MAJOR 1: `\\b[\\w-]+\\.com` took 6 s on a 40 KB hyphenated cue and 99 s at 160 KB; unclosed `{` 3.6 s."""
    for size in (40_000, 160_000):
        body = (f"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n{'a-' * (size // 2)}\n\n"
                f"00:00:03.000 --> 00:00:04.000\n{'{' * size}\n\n00:00:05.000 --> 00:00:06.000\nDownloaded from YTS.MX\n"
                ).encode()
        began = time.perf_counter()
        out = subtitle_ads.clean(body)
        ms = round((time.perf_counter() - began) * 1000)  # whole ms, with slack (CI.md "The timing lint")
        assert ms <= 250, f"{size} B cue took {ms} ms (round 1: 5,600 ms at 40 KB, 99,000 ms at 160 KB)"
        assert b"YTS.MX" not in out and b"a-a-" in out


@pytest.mark.parametrize("line", [
    "Ripped apart by wolves.", "Downloaded from his laptop.", "Provided by the state.", "Captions by the door.",
    "Legendas de um povo antigo", "- Edited by whom.\n- The boss.", "Would you like to become a VIP member?",
    "Support us and become heroes!", "I found it on Subscene, the old site.", "Go to www.example.com, she said.",
    "- Edited by whom.\nSubtitles by explosiveskull", "www.example.com",
    # round 3: an address or a site with a phrase dialogue says too
    "You can watch it on netflix.com for free.", "I got it on ebay.com for free!", "Is it on opensubtitles for free?",
    "I found it on opensubtitles.org, the old site.",
])
def test_dialogue_at_the_start_is_kept(line: str) -> None:
    """MAJOR 3: each was dropped in round 1. Near the start (5 s in), where the rule is strictest; a mixed cue (a line
    of dialogue and an ad line) is kept whole. A bare address mid-film (an on-screen sign) is kept too."""
    if line == "www.example.com":  # mid-film, among dialogue
        body = _vtt((290, 293, "Look."), (300, 303, line), (306, 309, "There."), (1000, 1003, "Later."),
                    (1010, 1013, "More."), (1020, 1023, "End."))
        assert _texts(subtitle_ads.clean(body))[1] == line
        return
    body = _vtt((5, 8, line), (1000, 1003, "Later."), (1010, 1013, "More."), (1020, 1023, "End."), (1030, 1033, "."))
    assert _texts(subtitle_ads.clean(body))[0] == line


def test_a_banner_over_two_lines_is_still_dropped() -> None:
    body = _vtt((2, 5, "Support us and become VIP member\nto remove all ads from www.OpenSubtitles.org"),
                (1000, 1003, "Hello."))
    assert _texts(subtitle_ads.clean(body)) == ["Hello."]


def test_a_partial_answer_has_no_silence_of_its_own() -> None:
    """MINOR: in a window, a cue at its edge looked alone (the window ends there, the film doesn't)."""
    body = _vtt((4000, 4003, "Line one"), (4200, 4203, "Resync by somebody"))
    assert len(_texts(subtitle_ads.clean(body, whole=False))) == 2


@FFMPEG
def test_a_found_language_never_serves_another_s_cached_cues(authed: TestClient, media_root: Path,
                                                            tmp_path: Path) -> None:
    """MAJOR 2: found tracks were s<n> after the sidecars, so s<n> moved when a new language arrived, and the disk cache
    had no file in its key: a German s2 served the cached Spanish s2."""
    video = _clip(media_root / "Film (2020)" / "Film.2020.mkv")
    where = subfinder.folder(video)
    assert where is not None
    cache = tmp_path / "cache"

    def found(code: str, line: str) -> None:
        where.mkdir(parents=True, exist_ok=True)
        (where / f"{code}.srt").write_text(f"1\n00:00:01,000 --> 00:00:02,000\n{line}\n")

    found("es", "Hola")
    assert [t["id"] for t in subtitles.tracks(video)] == ["fes"]
    assert "Hola" in asyncio.run(subtitles.vtt(video, "fes", cache)).decode()
    found("de", "Hallo")  # sorts before Spanish
    assert [t["id"] for t in subtitles.tracks(video)] == ["fde", "fes"]
    assert "Hallo" in asyncio.run(subtitles.vtt(video, "fde", cache)).decode()
    assert "Hola" in asyncio.run(subtitles.vtt(video, "fes", cache)).decode()


@FFMPEG
def test_a_sidecar_added_beside_never_serves_the_cached_cues_of_the_one_it_displaced(tmp_path: Path) -> None:
    video = _clip(tmp_path / "Film (2020)" / "Film.2020.mkv")
    (video.parent / "Film.2020.fr.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nBonjour\n")
    cache = tmp_path / "cache"
    assert "Bonjour" in asyncio.run(subtitles.vtt(video, "s0", cache)).decode()
    (video.parent / "Film.2020.de.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHallo\n")  # now s0
    assert "Hallo" in asyncio.run(subtitles.vtt(video, "s0", cache)).decode()


def test_a_locked_database_never_fails_a_start(tmp_path: Path) -> None:
    """MAJOR 7: playback-info's language lookup had no guard; a locked database answered 500."""
    import sqlite3

    class Locked:
        def connect(self) -> Any:
            raise sqlite3.OperationalError("database is locked")

    assert language.account(Locked(), "kid", "fr") == "fr"
    assert language.account(Locked(), "kid", "fr") == "fr", "nothing remembered from a failure"


def test_a_forced_track_in_another_language_never_comes_on() -> None:
    """The lead, round 2: forced tracks only in the account's language, or untagged under audio in another language."""
    uk_forced = [{"id": "e0", "language": "uk", "forced": True}]
    assert language.pick_subtitle(uk_forced, "en", "en") is None
    assert language.pick_subtitle(uk_forced, "fr", "en") is None
    untagged = [{"id": "e1", "language": "", "forced": True}]
    assert language.pick_subtitle(untagged, "fr", "en") == "e1"
    assert language.pick_subtitle(untagged, "en", "en") is None
    assert media._auto(untagged, "en")[0]["auto"] == "other"


def test_audio_pick_is_always_an_index_of_the_list() -> None:
    assert language.pick_audio([], "en") == 0
    assert language.pick_audio([{"language": "eng"}], "en") == 0


def test_b_never_sees_or_changes_a_s_tracks(make_client: Any, settings: Any, media_root: Path) -> None:
    """MAJOR 5 (the lead): what A picked in a film follows A to any screen (a hand-off or resume keeps it), and is A's
    alone: B's resume read of the same film says nothing of it, and B's own pick leaves A's."""
    from tests.conftest import login

    admin = make_client(settings)
    login(admin)
    (media_root / "Film.mkv").write_bytes(b"\0" * 4096)
    admin.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    media_id = admin.get("/api/media").json()["items"][0]["id"]
    create(admin, "kid")
    kid = member(admin, "kid")
    assert "tracks" not in admin.get(f"/api/playback/{media_id}").json()
    jp = {"language": "jpn", "title": "Japanese", "commentary": False}
    assert admin.put(f"/api/playback/{media_id}/tracks", json={"audio": jp}).status_code == 204
    assert admin.put(f"/api/playback/{media_id}/tracks", json={"subtitle": "off"}).status_code == 204
    other_screen = screen_of(admin)
    assert other_screen.get(f"/api/playback/{media_id}").json()["tracks"] == {"audio": jp, "subtitle": "off"}
    assert "tracks" not in kid.get(f"/api/playback/{media_id}").json()
    full = {"id": "e1", "language": "en", "forced": False}
    assert kid.put(f"/api/playback/{media_id}/tracks", json={"subtitle": full}).status_code == 204
    assert kid.get(f"/api/playback/{media_id}").json()["tracks"]["subtitle"] == full, "round 3: the track itself"
    assert admin.get(f"/api/playback/{media_id}").json()["tracks"]["subtitle"] == "off"
    assert kid.put(f"/api/playback/{media_id}/tracks", json={"subtitle": "en"}).status_code == 422, "a language alone"
    assert kid.put(f"/api/playback/{media_id}/tracks",
                   json={"subtitle": {"id": "<b>", "language": "en"}}).status_code == 422
    assert kid.put("/api/playback/999999/tracks", json={"subtitle": full}).status_code == 404
    # round 3: a long track title is kept (80 characters was a 422 the players swallowed)
    long = {"language": "eng", "title": "Director's commentary with the cast and the crew, " * 3, "commentary": True}
    assert len(long["title"]) > 80 and kid.put(f"/api/playback/{media_id}/tracks", json={"audio": long}).status_code == 204
    # round 3 NITs: no CSRF, no write; and an account's picks go with it
    bare = member(admin, "kid")
    bare.headers.pop("X-CSRF-Token")
    assert bare.put(f"/api/playback/{media_id}/tracks", json={"subtitle": "off"}).status_code in (401, 403)
    assert admin.delete("/api/admin/accounts/kid").status_code in (200, 204)
    with admin.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        assert conn.execute("SELECT COUNT(*) FROM user_tracks WHERE username = 'kid'").fetchone()[0] == 0


def test_a_member_gets_none_of_the_household_s_subtitle_languages(authed: TestClient, media_root: Path) -> None:
    """The lead, round 2: /api/health's subtitle section is the administrator's only; in a family of three or four a
    member could read another's language off it."""
    state = authed.app.state.cs  # type: ignore[attr-defined]
    (media_root / "None.mkv").write_bytes(b"\0" * 4096)
    state.indexer.scan()
    with state.db.connect() as conn:
        row = conn.execute("SELECT * FROM media WHERE rel_path = 'None.mkv'").fetchone()
    health.store(state.db, row["id"], "None.mkv", row["size"], row["mtime"],
                 {"status": "ok", "issues": [], "checked_at": time.time(), "version": health.VERSION,
                  "subtitles": {"languages": [], "forced": [], "unknown": 0, "pictures": 0}})
    create(authed, "nina")
    nina = member(authed, "nina")
    assert nina.put("/api/auth/language", json={"language": "pl"}).status_code == 200
    assert authed.get("/api/health").json()["subtitles"]["languages"] == {"en": 1, "pl": 1}
    seen = nina.get("/api/health").json()
    assert "subtitles" not in seen and "pl" not in str(seen)


def test_the_daily_cap_holds_with_finds_at_once(authed: TestClient) -> None:
    import threading

    db = authed.app.state.cs.db  # type: ignore[attr-defined]
    got: list[bool] = []
    threads = [threading.Thread(target=lambda: got.append(subfinder._spend(db))) for _ in range(subfinder.DAILY_DOWNLOADS + 10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert got.count(True) == subfinder.DAILY_DOWNLOADS and subfinder.remaining(db) == 0


def test_a_download_that_isnt_subrip_is_never_kept(authed: TestClient, tmp_path: Path) -> None:
    db = authed.app.state.cs.db  # type: ignore[attr-defined]

    class Page(FakeProvider):
        async def download(self, found: subfinder.Found) -> bytes:
            return b"<html>rate limited</html>"

    video = tmp_path / "x.mkv"
    video.write_bytes(b"\0" * 1024)
    wanted = subfinder.Wanted("0" * 16, 1024, None, None, None, ("en",))
    with pytest.raises(subfinder.NothingFound) as none:  # day 30: said, with the reason (found, none fit)
        asyncio.run(subfinder.find(db, Page(), video, wanted))
    assert none.value.fitting
    assert subfinder.fetched(video) == []


def test_the_login_answer_cannot_send_the_key_elsewhere() -> None:
    class Answer:
        is_redirect, is_success = False, True  # day 29: read by OpenSubtitles._send

        def __init__(self, body: dict[str, Any]) -> None:
            self.body = body

        def json(self) -> dict[str, Any]:
            return self.body

    class Client:
        def __init__(self, body: dict[str, Any]) -> None:
            self.body = body

        async def request(self, method: str, url: str, **kwargs: Any) -> Answer:
            return Answer(self.body)

    for host, kept in (("evil.example.com", subfinder.OpenSubtitles.BASE),
                       ("opensubtitles.com.evil.net", subfinder.OpenSubtitles.BASE),
                       ("vip-api.opensubtitles.com", "https://vip-api.opensubtitles.com/api/v1")):
        p = subfinder.OpenSubtitles("k", "u", "p")
        asyncio.run(p._login(Client({"token": "t", "base_url": host})))
        assert p._base == kept, host


def test_an_unreadable_secret_file_turns_finding_off_without_stopping_the_server(tmp_path: Path, settings: Any) -> None:
    from app.config import Settings

    made = Settings(**{**settings.model_dump(), "opensubtitles_api_key_file": tmp_path / "missing",
                       "opensubtitles_username": "u", "opensubtitles_password": _secret("p")})
    assert made.opensubtitles_api_key is None and subfinder.provider_from(made) is None


# ----- round 3: the desk's review of round 2


def test_a_credit_over_two_lines_at_the_start_is_dropped() -> None:
    body = _vtt((2, 5, "Subtitles by\nexplosiveskull"), (5, 8, "Provided by\nthe state."), (1000, 1003, "Hello."))
    assert _texts(subtitle_ads.clean(body)) == ["Provided by\nthe state.", "Hello."]


def test_the_cleaned_answers_kept_are_bounded_by_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    """MINOR: 64 answers of up to 8 MB were about 512 MB; least recently used out first, past CACHE_BYTES."""
    monkeypatch.setattr(subtitle_ads, "CACHE_BYTES", 3_000_000)
    monkeypatch.setattr(subtitle_ads, "_cache", subtitle_ads.OrderedDict())
    for n in range(5):
        subtitle_ads.clean(_vtt((1000, 1002, f"Line {n} " + "x" * 120)) + b"NOTE " + b"y" * 1_000_000 + b"\n")
    assert sum(map(len, subtitle_ads._cache.values())) <= 3_000_000 and len(subtitle_ads._cache) == 2


def test_a_forced_default_track_never_beats_a_full_one_under_foreign_audio() -> None:
    tracks = [{"id": "e0", "language": "en", "forced": True, "default": True, "label": "English (Forced)"},
              {"id": "e1", "language": "en", "forced": False, "label": "English (SDH)"}]
    assert language.pick_subtitle(tracks, "ja", "en") == "e1"
    assert language.pick_subtitle(tracks[:1], "ja", "en") == "e0", "Hollowmere's case: the forced one when it is all"


def test_a_sidecar_removed_mid_ask_is_no_such_track(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MINOR: a sidecar deleted between the listing and the read answered 500; now LookupError (the route's 404)."""
    video = tmp_path / "Film.mkv"
    video.write_bytes(b"\0" * 1024)
    monkeypatch.setattr(subtitles, "_source", lambda path, track, media_root: tmp_path / "gone.en.srt")
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    with pytest.raises(LookupError):
        asyncio.run(subtitles.vtt(video, "s0", tmp_path / "cache"))


# ----- helpers


def screen_of(client: TestClient) -> TestClient:
    """The same account signed in on another screen (its own session)."""
    from tests.conftest import ADMIN_PASSWORD

    return member(client, "admin", ADMIN_PASSWORD)


def _secret(value: str) -> Any:
    from pydantic import SecretStr

    return SecretStr(value)


class _no_ffprobe:  # a context manager used like a function
    """The fixtures are not real films: the stored facts answer, never ffprobe."""

    def __enter__(self) -> None:
        self._was = health._subtitle_streams
        health._subtitle_streams = lambda path: []  # type: ignore[assignment]

    def __exit__(self, *exc: object) -> None:
        health._subtitle_streams = self._was  # type: ignore[assignment]


def _clip(path: Path, subtitle_language: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    args = [shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"]
    if subtitle_language:
        srt = path.parent / "in.srt"
        srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nBonjour\n")
        args += ["-i", str(srt), "-c:s", "srt", "-metadata:s:s:0", f"language={subtitle_language}"]
    subprocess.run([*args, "-t", "3", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(path)],  # noqa: S603
                   check=True, capture_output=True)
    if subtitle_language:
        (path.parent / "in.srt").unlink()
    return path


@pytest.mark.parametrize("line", [
    "I found it on opensubtitles.org, the old site.",
    "Try opensubtitles.org, she said.",
    "Downloaded from YTS.MX\nI found it on opensubtitles.org, the old site.",
])
def test_a_spoken_subtitle_site_address_is_kept_among_dialogue(line: str) -> None:
    body = _vtt((475, 478, "Look."), (480, 483, line), (485, 488, "Later."),
                (490, 493, "More."), (495, 498, "End."))
    assert _texts(subtitle_ads.clean(body))[1] == line


@pytest.mark.parametrize("field", ["audio", "subtitle"])
@pytest.mark.parametrize("code", ["en", "eng", "en-US", "pt_BR", "und", ""])
def test_track_languages_accept_language_tags(field: str, code: str) -> None:
    from app.routers.playback import TrackChoice
    track = {"language": code, **({"id": "e1"} if field == "subtitle" else {})}
    assert getattr(TrackChoice.model_validate({field: track}), field).language == code


@pytest.mark.parametrize("field", ["audio", "subtitle"])
@pytest.mark.parametrize("code", ["<script>", "en\n", "not a code", "x", "../../en"])
def test_track_languages_reject_malformed_tags(authed: TestClient, media_root: Path, field: str, code: str) -> None:
    f = media_root / "Film.mkv"
    f.write_bytes(b"sample")
    authed.app.state.cs.indexer.scan()
    media_id = authed.get("/api/media").json()["items"][0]["id"]
    track = {"language": code, **({"id": "e1"} if field == "subtitle" else {})}
    assert authed.put(f"/api/playback/{media_id}/tracks", json={field: track}).status_code == 422
