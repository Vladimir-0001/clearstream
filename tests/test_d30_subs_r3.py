"""Day 30, subtitles round 3 (docs/PLAY-NOW.md "Day 30: found subtitles in time").

2026-12-03: a found subtitle was out of step on production media 78753 (23.976 fps). The kept subtitle was a 25 fps
DVD's, chosen because it was trusted and downloaded most; each line came 52 s early at 15 min and 263 s at 101 min.
And the Chrome debug agent: a picture-only film's subtitle menu had no way to find any.
"""

from __future__ import annotations

import asyncio
import json
import math
import random
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import health, subfinder, subsync, subtitles, transcode
from tests.test_accounts import create, member
from tests.test_d29_subs_p0 import VOBSUB, Provider, _films

FPS = 24000 / 1001
FILE_NAME = "Film (1998) RM4K (1080p BluRay x265 10bit Reelsmith).mkv"

# The answers OpenSubtitles gave for 78753 on 2026-12-03 (~/.local/state/clearstream/subs-r3/cands-78753.json), the
# film's name replaced: the kept one was the trusted 25 fps DVD's.
ANSWERS = [
    {"language": "en", "fps": 23.976, "release": "Film Commentary by the Director", "from_trusted": False,
     "download_count": 163, "files": [{"file_id": 12512026}]},
    {"language": "en", "fps": 0.0, "release": "Film.1998.REMASTERED.REPACK.1080p.BluRay.x264.AAC5.1-[YTS.MX]",
     "from_trusted": False, "download_count": 19432, "files": [{"file_id": 10426223}]},
    {"language": "en", "fps": 23.976, "release": "Film.1998.REMASTERED.720p.BluRay.X264-AMIABLE",
     "from_trusted": True, "download_count": 23674, "files": [{"file_id": 5289755}]},
    {"language": "en", "fps": 24.0, "release": "1080p DTS Eng Fre [mkvonly]", "from_trusted": False,
     "download_count": 1376, "files": [{"file_id": 4646567}]},
    {"language": "en", "fps": 25.0, "release": "DVDRip.Xvid.AC3-SB", "from_trusted": True, "download_count": 28016,
     "files": [{"file_id": 4640542}]},
]


def _search(answers: list[dict[str, Any]], wanted: subfinder.Wanted) -> list[subfinder.Found]:
    provider = subfinder.OpenSubtitles("k", "u", "p")

    async def client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"data": [{"attributes": a} for a in answers]})))

    provider._client = client  # type: ignore[method-assign]
    return asyncio.run(provider.search(wanted))


def _wanted() -> subfinder.Wanted:
    # pragma: allowlist nextline secret
    return subfinder.Wanted("5f3c1a9e7b2d4c60", 5_811_223_344, "tt0017136", None, None, ("en",), fps=FPS,
                            duration=7083.6, name=FILE_NAME)


def test_a_commentary_s_subtitles_are_never_answers() -> None:
    """Fail-before: 78753's list had three commentary tracks' subtitles among the film's."""
    assert "12512026" not in [f.ref for f in _search(ANSWERS, _wanted())]


def test_the_frame_rate_and_edition_win_over_trust_and_downloads() -> None:
    """Fail-before: the 25 fps DVD's (trusted, 28,016 downloads) was kept for a 23.976 fps remaster."""
    found = _search(ANSWERS, _wanted())
    assert subfinder._best(found, "en", _wanted()).ref == "5289755", "23.976 fps, REMASTERED, BluRay"
    assert [f.fps for f in sorted(found, key=lambda f: subfinder.rank(f, _wanted()), reverse=True)][:2] == [23.976, 0.0]
    # the hash match beats everything (guard)
    exact = [*found, subfinder.Found("en", "hash", True, 0.0, fps=25.0)]
    assert subfinder._best(exact, "en", _wanted()).ref == "hash"


def test_editions_read_uploaders_words() -> None:
    assert subfinder.editions(FILE_NAME) == {"remaster", "bluray"}
    assert subfinder.editions("Film.1998.REMASTERED.720p.BluRay.X264") == {"remaster", "bluray"}
    assert subfinder.editions("Film.1998.DVDRip.XviD") == {"dvd"}
    assert subfinder.fps_fit(25.0, FPS) == 0 and subfinder.fps_fit(23.98, FPS) == 3 and subfinder.fps_fit(0, FPS) == 2


def _srt(spans: list[tuple[float, float]]) -> bytes:
    def stamp(t: float) -> str:
        ms = round(t * 1000)
        return f"{ms // 3_600_000:02d}:{ms // 60_000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    return "".join(f"{i}\n{stamp(s)} --> {stamp(e)}\nLine {i}.\n\n" for i, (s, e) in enumerate(spans, 1)).encode()


class Downloads(Provider):
    """Answers with ``found`` and downloads ``bodies`` by ref (the real signatures)."""

    def __init__(self, found: list[subfinder.Found], bodies: dict[str, bytes]) -> None:
        super().__init__()
        self.found, self.bodies = found, bodies

    async def search(self, wanted: subfinder.Wanted) -> list[subfinder.Found]:
        self.searched.append(wanted)
        return self.found

    async def download(self, found: subfinder.Found) -> bytes:
        self.downloads.append(found)
        return self.bodies[found.ref]


def test_a_subtitle_longer_than_the_film_is_passed_over_for_the_next(authed: TestClient, tmp_path: Path) -> None:
    """Fail-before: kept whatever came first. A last line past the film's end (by more than 1 %) is another cut."""
    db = authed.app.state.cs.db  # type: ignore[attr-defined]
    subfinder.configure(tmp_path / "data")
    found = [subfinder.Found("en", "long", False, 2.0, fps=FPS), subfinder.Found("en", "fits", False, 1.0, fps=FPS)]
    provider = Downloads(found, {"long": _srt([(10, 12), (7300, 7302)]), "fits": _srt([(10, 12), (6900, 6902)])})
    video = tmp_path / "x.mkv"
    video.write_bytes(b"\0" * 1024)
    assert asyncio.run(subfinder.find(db, provider, video, _wanted())) == ["en"]
    assert [f.ref for f in provider.downloads] == ["long", "fits"]
    srt = subfinder.fetched(video)[0]
    assert b"6900" not in srt.read_bytes() and subsync.record(srt) == {"exact": False, "fps": FPS, "fps_fit": 3,
                                                                       "status": "unverified", "ref": "fits",
                                                                       "tried": ["fits", "long"], "releases": []}


# ----- the fit (app/subsync.py)


def _cues(seed: int, end: float) -> list[tuple[float, float]]:
    rng, t, out = random.Random(seed), 20.0, []  # noqa: S311 - a fixture, not a secret
    while t < end:
        length = rng.uniform(1.0, 4.5)
        out.append((round(t, 3), round(t + length, 3)))
        t += length + rng.uniform(0.4, 9.0)
    return out


def _speech(film: list[tuple[float, float]], seed: int = 1, noise: float = 0.15) -> int:
    """Speech steps like ffmpeg's: the film's lines, some missed, some music heard as speech."""
    rng = random.Random(seed)  # noqa: S311 - a fixture, not a secret
    heard = [(s, e) for s, e in film if rng.random() > noise]
    music = [(t, t + rng.uniform(0.5, 3)) for t in (rng.uniform(0, film[-1][1]) for _ in range(len(film) // 4))]
    return subsync._bits(heard + music)


def test_a_25_fps_subtitle_is_fitted_to_a_23_976_film() -> None:
    """78753's case on synthetic speech: the subtitle runs 4.3 % fast and starts 15.8 s apart."""
    film = _cues(7, 7000)
    a, b = 25 / FPS, 15.8
    sub = [((s - b) / a, (e - b) / a) for s, e in film]
    found = subsync.fit(sub, _speech(film), FPS)
    assert found is not None and abs(found.a - a) < 0.0005 and abs(found.b - b) < 0.3
    for t in (900, 3480, 6060):
        assert abs(found.a * ((t - b) / a) + found.b - t) < 0.3, t


def test_a_subtitle_for_other_speech_is_left_alone() -> None:
    """Guard: when nothing stands out (another film's subtitle), no fit."""
    assert subsync.fit(_cues(1, 7000), _speech(_cues(2, 7000)), FPS) is None


def test_shifted_rewrites_every_time() -> None:
    body = _srt([(1.0, 2.5), (3600.0, 3602.0)])
    out = subsync.shifted(body, 2.0, -1.0)
    assert subsync.cues(out) == [(1.0, 4.0), (7199.0, 7203.0)] and b"Line 2." in out


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_align_reads_the_centre_channel_and_rewrites_the_subtitle(tmp_path: Path) -> None:
    """End to end with ffmpeg: a 5.1 soundtrack whose centre speaks only during the film's lines (the fronts carry a
    steady noise), and a subtitle timed for 25 fps; align rewrites it to within 0.3 s and keeps the original."""
    film = _cues(3, 900)
    # The centre: a 400 Hz tone during the lines, silence between (ffmpeg 5.1 refuses a gate expression this long)
    period = b"".join(int(8000 * math.sin(2 * math.pi * i / 20)).to_bytes(2, "little", signed=True) for i in range(20))
    pcm, at = bytearray(), 0
    for s, e in film:
        pcm += b"\0\0" * (int(s * 8000) - at) + period * ((int(e * 8000) - int(s * 8000)) // 20)
        at = int(s * 8000) + (int(e * 8000) - int(s * 8000)) // 20 * 20
    pcm += b"\0\0" * (930 * 8000 - at)
    (tmp_path / "fc.raw").write_bytes(pcm)
    audio = tmp_path / "film.mka"
    subprocess.run([shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-y",  # noqa: S603 - fixed arguments
                    "-f", "s16le", "-ar", "8000", "-ac", "1", "-i", str(tmp_path / "fc.raw"),
                    "-f", "lavfi", "-i", "anoisesrc=color=pink:amplitude=0.02:sample_rate=8000:duration=930",
                    "-filter_complex", "[1]asplit=5[fl][fr][lfe][bl][br];[fl][fr][0][lfe][bl][br]amerge=inputs=6,"
                    "pan=5.1|c0=c0|c1=c1|c2=c2|c3=c3|c4=c4|c5=c5[a]", "-map", "[a]",
                    "-c:a", "flac", str(audio)], check=True, timeout=300)
    a, b = 25 / FPS, 12.0
    srt = tmp_path / "subs" / "en.srt"
    srt.parent.mkdir()
    srt.write_bytes(_srt([((s - b) / a, (e - b) / a) for s, e in film]))
    kept = subsync.align(audio, srt, {"fps": FPS, "duration": 930.0,
                                      "audio": [{"index": 0, "channels": 6, "language": "eng"}]})
    assert kept["status"] == "aligned" and abs(kept["a"] - a) < 0.001, kept
    fitted = subsync.cues(srt.read_bytes())
    worst = max(abs(fs - s) for (fs, _), (s, _) in zip(fitted, film, strict=True))
    assert worst < 0.3, worst
    assert srt.with_name("en.orig.srt").exists() and not subsync.needs_fit(srt)
    assert kept["cpu_s"] >= 0


# ----- the sweep fits found files, including those found before today


def test_the_sweep_fits_a_found_subtitle_once_even_one_found_before_today(
        authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Fail-before: nothing fitted 78753's found file. A folder from day 29 has no record and no media mark."""
    state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, Provider())
    from app.routers import media

    path, _row = media._resolve(state, ids["Film.mkv"])
    where = subfinder.folder(path)
    where.mkdir(parents=True)
    (where / "en.srt").write_bytes(_srt([(1, 2)]))
    fitted: list[Path] = []

    def align(path_: Path, srt: Path, facts: Any = None, stop: Any = None,
              expected: Any = None) -> dict[str, Any]:
        fitted.append(srt)
        return subsync.note(srt, status="aligned", a=1.0, b=0.0, fitted_at=time.time())

    monkeypatch.setattr(subsync, "align", align)
    monitor = health.HealthMonitor(state)
    assert asyncio.run(monitor.fit_pass()) == 1 and fitted == [where / "en.srt"]
    assert (where / health.MEDIA_MARK).read_text() == str(ids["Film.mkv"])
    assert asyncio.run(monitor.fit_pass()) == 0, "once"


def test_a_file_whose_fit_stood_out_nowhere_says_it_may_be_out_of_sync(
        authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, Provider())
    from app.routers import media

    path, row = media._resolve(state, ids["Film.mkv"])
    where = subfinder.folder(path)
    where.mkdir(parents=True)
    (where / "en.srt").write_bytes(_srt([(1, 2)]))
    subsync.note(where / "en.srt", status="unverified", fitted_at=time.time())
    labels = [t["label"] for t in subtitles.tracks(path, stored=[], stamp=(row["size"], row["mtime"]))]
    assert labels == [f"English ({subtitles.OUT_OF_SYNC})"]


# ----- the menu: finding them from the player, clean names, the account's language first


def test_the_administrator_s_menu_finds_subtitles_and_plays_them(authed: TestClient, media_root: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before: the picture-only film's menu had only Off and the greyed picture track."""
    state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, Provider())
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda path, *a, **k: {"streams": VOBSUB})
    monkeypatch.setattr(subsync, "probe", lambda path: {"fps": FPS, "duration": 7000.0, "audio": []})
    served: list[str] = []

    async def vtt(path: Path, track: str, cache_root: Path, at: float | None = None, ahead: bool = False,
                  stored: Any = None, owner: str | None = None, media_root: Path | None = None,
                  source: str | None = None, reach: Any = None) -> bytes:
        served.append(track)  # the conversion itself needs ffmpeg (CI has none; test_d28_subtitles covers it)
        side = subtitles._source(path, track, media_root)
        return b"WEBVTT\n\n" + side.read_bytes().replace(b",", b".")

    monkeypatch.setattr(subtitles, "vtt", vtt)
    media_id = ids["Film.mkv"]
    listed = authed.get(f"/api/media/{media_id}/subtitles").json()
    find = [t for t in listed if t["id"] == "find"]
    # round 4: an action with no language, so no player rule takes it for an English track
    assert find == [{"id": "find", "language": "", "forced": False, "default": False, "action": "find",
                     "label": "Get English subtitles"}]
    answer = authed.get(f"/api/media/{media_id}/subtitles/find.vtt?at=0", headers={"Sec-Fetch-Site": "same-origin"})
    assert answer.status_code == 200 and b"A found line." in answer.content, answer.text
    assert served == ["fen"] and answer.headers["cache-control"] == "no-store"
    after = authed.get(f"/api/media/{media_id}/subtitles").json()
    # #50: a found subtitle that is not an exact match also offers "Try another subtitle" (an action, never picked)
    assert [t["id"] for t in after if not t.get("unavailable")] == ["fen", "another"], "found: the entry is gone"
    # round 4: the found track is the account's pick for the file, so the next open picks it by its id
    assert authed.get(f"/api/playback/{media_id}").json()["tracks"]["subtitle"] == {"id": "fen", "language": "en",
                                                                                   "forced": False}


# Day 38 (owner P0): a member's menu has the press too: tests/test_d38_get_subtitles.py (was a greyed
# "No English subtitles yet", SECURITY.md "Day 38: a member's Get subtitles").


def test_another_site_can_t_find_through_the_administrator_s_browser(authed: TestClient, media_root: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, Provider())
    answer = authed.get(f"/api/media/{ids['Film.mkv']}/subtitles/find.vtt", headers={"Sec-Fetch-Site": "cross-site"})
    assert answer.status_code == 403 and subfinder.remaining(state.db) == subfinder.DAILY_DOWNLOADS


def test_a_find_from_the_menu_that_finds_none_says_so(authed: TestClient, media_root: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """The player shows a refused track's words as they are (subFailed): 422 with Library health's sentence."""
    state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, Provider(languages=()))
    monkeypatch.setattr(subsync, "probe", lambda path: {})
    answer = authed.get(f"/api/media/{ids['Film.mkv']}/subtitles/find.vtt?at=0")
    assert answer.status_code == 422
    assert answer.json()["detail"].startswith("No English subtitles found for this file.")


def test_format_tags_are_dropped_and_the_account_s_language_comes_first(authed: TestClient, media_root: Path,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before: "English [SRT]" and "French [PGS]" as named, French and Russian listed before English."""
    state, ids = _films(authed, media_root, {"Film.mkv": 0}, monkeypatch, Provider())
    streams = [{"codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": lang, "title": title}}
               for lang, title in (("fre", "French [SRT]"), ("rus", "Russian (SRT)"), ("eng", "English [SRT]"))]
    streams.append({"codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle",
                    "tags": {"language": "eng", "title": "English [PGS]"}})
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda path, *a, **k: {"streams": streams})
    listed = authed.get(f"/api/media/{ids['Film.mkv']}/subtitles").json()
    assert [t["label"] for t in listed] == ["English", "French", "Russian",
                                            f"English – {subtitles.PICTURE_NOTE}"]
    assert [t["id"] for t in listed][:3] == ["e2", "e0", "e1"], "ids keep their stream's place"


def test_the_kept_record_never_names_the_account(authed: TestClient, tmp_path: Path) -> None:
    """Privacy guard: what is kept beside a found file says how it was chosen and fitted, never who asked."""
    db = authed.app.state.cs.db  # type: ignore[attr-defined]
    subfinder.configure(tmp_path / "data")
    video = tmp_path / "x.mkv"
    video.write_bytes(b"\0" * 1024)
    provider = Downloads([subfinder.Found("en", "a", False, fps=FPS)], {"a": _srt([(10, 12)])})
    asyncio.run(subfinder.find(db, provider, video, _wanted()))
    kept = json.loads(subsync.record_path(subfinder.fetched(video)[0]).read_text())
    # #50: ``ref``/``tried`` are the provider's file ids and ``releases`` hashed release names (subfinder.release_key)
    assert set(kept) == {"exact", "fps", "fps_fit", "status", "ref", "tried", "releases"}
    assert kept["ref"] == "a" and kept["tried"] == ["a"]


def test_the_nudge_is_kept_for_this_file_and_this_account_only(make_client: Any, settings: Any,
                                                                media_root: Path) -> None:
    """Fail-before: the pick had no room for it (an unknown field, dropped)."""
    from tests.conftest import login

    admin = make_client(settings)
    login(admin)
    (media_root / "Film.mkv").write_bytes(b"\0" * 4096)
    admin.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    media_id = admin.get("/api/media").json()["items"][0]["id"]
    create(admin, "kid")
    kid = member(admin, "kid")
    nudged = {"id": "fen", "language": "en", "forced": False, "shift": 1.5}
    assert admin.put(f"/api/playback/{media_id}/tracks", json={"subtitle": nudged}).status_code == 204
    assert admin.get(f"/api/playback/{media_id}").json()["tracks"]["subtitle"] == nudged
    assert "tracks" not in kid.get(f"/api/playback/{media_id}").json(), "A's nudge is A's"
    for wrong in (0.3, 31, -40):
        assert admin.put(f"/api/playback/{media_id}/tracks",
                         json={"subtitle": {**nudged, "shift": wrong}}).status_code == 422, wrong


def test_a_subtitle_already_in_time_is_left_as_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """78753's right copy fitted at 1.0 and -0.1 s: inside IN_TIME, the file is never rewritten by the fit's noise."""
    film = _cues(5, 7000)
    holds: list[Any] = []
    monkeypatch.setattr(subsync, "speech",
                        lambda path, audio, stop=None, hold=None: (holds.append(hold), (_speech(film), 1.0))[1])
    srt = tmp_path / "en.srt"
    srt.write_bytes(_srt(film))
    before = srt.read_bytes()
    kept = subsync.align(tmp_path / "film.mkv", srt, {"fps": FPS, "audio": [{"index": 0, "channels": 6,
                                                                            "language": "eng"}]})
    assert kept["status"] == "aligned" and kept["in_time"] and srt.read_bytes() == before
    assert holds == [None], "the soundtrack was read once, unpaced: align without hold is the sweep's read"
    assert not srt.with_name("en.orig.srt").exists()


# ----- round 4: the desk's review of #346


def test_find_is_never_run_by_a_warm_ahead_or_a_bare_fetch(authed: TestClient, media_root: Path,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """BLOCKER: the player's warm-ahead (``ahead=1``) and any fetch without a playhead downloaded with no press."""
    state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, Provider())
    monkeypatch.setattr(subsync, "probe", lambda path: {})
    for query in ("?at=12&ahead=1", ""):
        answer = authed.get(f"/api/media/{ids['Film.mkv']}/subtitles/find.vtt{query}",
                            headers={"Sec-Fetch-Site": "same-origin"})
        assert answer.status_code == 409, (query, answer.status_code)
    assert subfinder.remaining(state.db) == subfinder.DAILY_DOWNLOADS, "no download spent"


def test_a_find_that_can_t_read_the_file_says_so(authed: TestClient, media_root: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """MINOR 5: a 500 the player hides became a 422 with words."""
    state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, Provider())

    def unreadable(path: Path) -> str:
        raise OSError("gone")

    monkeypatch.setattr(subfinder, "moviehash", unreadable)
    monkeypatch.setattr(subsync, "probe", lambda path: {})
    answer = authed.get(f"/api/media/{ids['Film.mkv']}/subtitles/find.vtt?at=3")
    assert answer.status_code == 422 and "couldn’t be read" in answer.json()["detail"]


def test_a_short_episode_already_in_time_is_left_alone_and_not_doubted() -> None:
    """MAJOR: over 25 minutes a near rate (24 against 23.976) scores almost as well as rate 1, so a good file was
    either doubted ("may be out of sync") or could be tilted by its windows and rewritten."""
    for seed in range(3, 9):
        film = _cues(seed, 1500)
        found = subsync.fit(film, _speech(film, seed + 50), FPS)
        assert found is not None, seed
        assert (found.a, found.windows) == (1.0, 0) and abs(found.b) < subsync.IN_TIME, (seed, found)


def test_a_25_fps_subtitle_still_fits_on_a_short_episode() -> None:
    """Guard for the MAJOR's fix: a clearly different rate still wins on 25 minutes."""
    film = _cues(11, 1500)
    a, b = 25 / FPS, 4.0
    found = subsync.fit([((s - b) / a, (e - b) / a) for s, e in film], _speech(film, 7), FPS)
    assert found is not None and abs(found.a - a) < 0.001 and abs(found.b - b) < 0.3


def test_a_failing_fit_is_recorded_and_the_pass_goes_on(authed: TestClient, media_root: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """MINOR 1: an unexpected error (a ValueError) escaped fit_pass unrecorded: re-read every pass, files after it
    never reached."""
    state, ids = _films(authed, media_root, {"A.mkv": 1, "B.mkv": 1}, monkeypatch, Provider())
    from app.routers import media

    folders = []
    for name in ("A.mkv", "B.mkv"):
        path, _row = media._resolve(state, ids[name])
        where = subfinder.folder(path)
        where.mkdir(parents=True)
        (where / "en.srt").write_bytes(_srt([(1, 2)]))
        (where / health.MEDIA_MARK).write_text(str(ids[name]))
        folders.append(where)
    tried: list[Path] = []

    def align(path: Path, srt: Path, facts: Any = None, stop: Any = None,
              expected: Any = None) -> dict[str, Any]:
        tried.append(srt)
        if len(tried) == 1:
            raise ValueError("negative shift count")
        return subsync.note(srt, status="aligned", a=1.0, b=0.0, fitted_at=time.time())

    monkeypatch.setattr(subsync, "align", align)
    assert asyncio.run(health.HealthMonitor(state).fit_pass()) == 1 and len(tried) == 2
    assert all(not subsync.needs_fit(where / "en.srt") for where in folders), "both recorded"


@pytest.mark.parametrize("paced", [False, True])
def test_a_file_replaced_during_its_fit_is_never_overwritten(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                              paced: bool) -> None:
    """MINOR 2: a new Find mid-fit must not be replaced by a fit of the file it replaced. Bug #3: nor by a paced read
    made while someone watches (``hold``), which lasts longer and so is likelier to see a Find land."""
    film = _cues(9, 3000)
    a, b = 25 / FPS, 10.0
    srt = tmp_path / "en.srt"
    srt.write_bytes(_srt([((s - b) / a, (e - b) / a) for s, e in film]))
    fresh = b"1\n00:00:01,000 --> 00:00:02,000\nFresh find.\n"

    hold = (lambda: False) if paced else None
    holds: list[Any] = []

    def speech(path: Path, audio: Any, stop: Any = None, hold: Any = None) -> tuple[int, float]:
        holds.append(hold)
        srt.write_bytes(fresh)  # the Find lands while the soundtrack is read
        return _speech(film), 1.0

    monkeypatch.setattr(subsync, "speech", speech)
    with pytest.raises(subsync.Changed):
        subsync.align(tmp_path / "film.mkv", srt, {"fps": FPS, "audio": [{"index": 0, "channels": 6,
                                                                         "language": "eng"}]}, hold=hold)
    assert holds == [hold], "the read was made, paced exactly when align was given a hold"
    assert srt.read_bytes() == fresh and not srt.with_name("en.orig.srt").exists()


@pytest.mark.skipif(shutil.which("sleep") is None, reason="needs sleep")
def test_a_read_stops_when_someone_starts_watching(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MINOR 3: the soundtrack read is stopped (and the fit deferred) when playback starts, as health checks wait."""
    monkeypatch.setattr(subsync, "speech_command", lambda path, audio: ["sleep", "30"])
    monkeypatch.setattr(subsync, "POLL", 0.2)
    # Deferred is the proof (desk, the CI timing lint): ignoring stop, `sleep 30` would end normally and return instead.
    with pytest.raises(subsync.Deferred):
        subsync.speech(tmp_path / "film.mkv", {"index": 0, "channels": 6}, stop=lambda: True)
