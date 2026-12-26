"""Day 38, the owner's P0 (docs/PLAY-NOW.md "Day 38: Get subtitles for every account"): "put back get subtitles it's
way better", "that shows nothing". Production 80781's menu had nothing to press: the account playing it is a member,
and day 30 gave a member's menu a greyed "No English subtitles yet" where the administrator's had "Find English
subtitles". The episode before it (80775) had English only because the nightly sweep found them.

Now every account's menu has "Get English subtitles" (a member's presses are capped and never logged: SECURITY.md
"Day 38: a member's Get subtitles"), and found subtitles playing in an episode find the next episode's ahead.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import subfinder, subtitle_warm, subtitles, transcode
from app.routers import media
from tests.test_accounts import create, member
from tests.test_d29_subs_p0 import VOBSUB, Provider, _films

PRESS = {"id": "find", "language": "", "forced": False, "default": False, "action": "find",
         "label": "Get English subtitles"}
SAME_SITE = {"Sec-Fetch-Site": "same-origin"}


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(media, "_member_presses", {}, raising=False)
    monkeypatch.setattr(media, "_ahead_tasks", {})
    monkeypatch.setattr(subtitle_warm, "_pressure", lambda: False)
    monkeypatch.setattr(media, "_schedule_find_ahead", lambda *args: None, raising=False)  # its own test below


def _serve_sidecars(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    served: list[str] = []

    async def vtt(path: Path, track: str, cache_root: Path, at: float | None = None, ahead: bool = False,
                  stored: Any = None, owner: str | None = None, media_root: Path | None = None,
                  source: str | None = None, reach: Any = None) -> bytes:
        served.append(track)  # the conversion itself needs ffmpeg (CI has none; test_d28_subtitles covers it)
        return b"WEBVTT\n\n" + subtitles._source(path, track, media_root).read_bytes().replace(b",", b".")

    monkeypatch.setattr(subtitles, "vtt", vtt)
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda path, *a, **k: {"streams": VOBSUB})
    return served


def _audit(state: Any) -> list[str]:
    with state.db.connect() as conn:
        return [r["action"] for r in conn.execute("SELECT action FROM audit WHERE action = 'found-subtitles-for'")]


def test_the_menu_of_a_file_with_no_text_tracks_has_the_press_for_an_administrator_and_a_member(
        authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before: the member's list had {"id": "i-find", "label": "No English subtitles yet", "unavailable": …}:
    a greyed line, nothing to press (production 80781)."""
    _state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, Provider())
    _serve_sidecars(monkeypatch)
    create(authed, "kid")
    kid = member(authed, "kid")
    for who in (authed, kid):
        listed = who.get(f"/api/media/{ids['Film.mkv']}/subtitles").json()
        assert [t for t in listed if not t.get("unavailable")] == [PRESS], listed


def test_a_member_s_press_finds_and_plays_them_unlogged_and_capped(authed: TestClient, media_root: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail-before: a member's press was "403 Administrator access required"."""
    names = {f"Film{n}.mkv": 1 for n in range(media.MEMBER_PRESSES + 1)}
    state, ids = _films(authed, media_root, names, monkeypatch, Provider())
    served = _serve_sidecars(monkeypatch)
    create(authed, "kid")
    kid = member(authed, "kid")
    first = ids["Film0.mkv"]
    answer = kid.get(f"/api/media/{first}/subtitles/find.vtt?at=0", headers=SAME_SITE)
    assert answer.status_code == 200 and b"A found line." in answer.content, answer.text
    assert served == ["fen"] and answer.headers["x-subtitle-track"] == "fen", "the player swaps the press for it"
    assert answer.headers["cache-control"] == "no-store"
    assert answer.headers["x-subtitle-warning"] == "Subtitles may appear too early or too late."
    assert [t["id"] for t in kid.get(f"/api/media/{first}/subtitles").json() if not t.get("unavailable")] == ["fen"]
    assert kid.get(f"/api/playback/{first}").json()["tracks"]["subtitle"]["id"] == "fen", "the next open picks it"
    assert _audit(state) == [], "what a member opened is not written to the activity log"
    for n in range(1, media.MEMBER_PRESSES):
        assert kid.get(f"/api/media/{ids[f'Film{n}.mkv']}/subtitles/find.vtt?at=0", headers=SAME_SITE).status_code \
            == 200
    capped = kid.get(f"/api/media/{ids[f'Film{media.MEMBER_PRESSES}.mkv']}/subtitles/find.vtt?at=0",
                     headers=SAME_SITE)
    assert capped.status_code == 429 and "tomorrow" in capped.json()["detail"]
    # the administrator is not capped, and their press is logged as before (day 27's audit)
    assert authed.get(f"/api/media/{ids[f'Film{media.MEMBER_PRESSES}.mkv']}/subtitles/find.vtt?at=0",
                      headers=SAME_SITE).status_code == 200
    assert _audit(state) == ["found-subtitles-for"]


def test_another_site_can_t_press_through_a_member_s_browser(authed: TestClient, media_root: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, Provider())
    create(authed, "kid")
    kid = member(authed, "kid")
    answer = kid.get(f"/api/media/{ids['Film.mkv']}/subtitles/find.vtt?at=0", headers={"Sec-Fetch-Site": "cross-site"})
    assert answer.status_code == 403 and subfinder.remaining(state.db) == subfinder.DAILY_DOWNLOADS
    assert kid.get(f"/api/media/{ids['Film.mkv']}/subtitles/find.vtt", headers=SAME_SITE).status_code == 409


def test_found_subtitles_playing_in_an_episode_find_the_next_episode_s_ahead(authed: TestClient, media_root: Path,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """Owner, binge-ahead: the next episode opens with English on, as this one played. Fail-before: the next
    episode had no subtitles until someone pressed (or the night's sweep)."""
    fake = Provider()
    state, ids = _films(authed, media_root, {"Show.S01E01.mkv": 1, "Show.S01E02.mkv": 1}, monkeypatch, fake)
    _serve_sidecars(monkeypatch)
    asked: list[tuple[int, str, str]] = []
    monkeypatch.setattr(media, "_schedule_find_ahead", lambda state, mid, who, gen, code: asked.append((mid, who, code)))
    first, second = ids["Show.S01E01.mkv"], ids["Show.S01E02.mkv"]
    assert authed.get(f"/api/media/{first}/subtitles/find.vtt?at=0", headers=SAME_SITE).status_code == 200
    assert authed.get(f"/api/media/{first}/subtitles/fen.vtt?at=12").status_code == 200
    assert authed.get(f"/api/media/{first}/subtitles/fen.vtt?at=12&ahead=1").status_code == 200
    assert asked == [(first, "admin", "en")] * 2, "a found track played (the press, then the track), not a warm-ahead"
    searched = len(fake.searched)
    assert asyncio.run(media._find_ahead(state, first, "admin", 0, "en")) == ["en"]
    assert len(fake.searched) == searched + 1 and fake.searched[-1].name.endswith("S01E02.mkv")
    assert [t["id"] for t in authed.get(f"/api/media/{second}/subtitles").json() if not t.get("unavailable")] == \
        ["fen"], "the next episode opens with English, no press"
    assert asyncio.run(media._find_ahead(state, first, "admin", 0, "en")) == [], "searched lately: not again"
    assert len(fake.searched) == searched + 1


def _spy_reserve(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    from app import health

    reserves: list[int] = []
    real = health.find_for

    async def find_for(state: Any, media_id: int, provider: Any = None, reserve: int = 0, **kwargs) -> list[str]:
        reserves.append(reserve)
        return await real(state, media_id, provider, reserve, **kwargs)

    monkeypatch.setattr(health, "find_for", find_for)
    return reserves


def test_a_find_ahead_leaves_the_day_s_last_downloads_for_presses(authed: TestClient, media_root: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    state, ids = _films(authed, media_root, {"Show.S01E01.mkv": 1, "Show.S01E02.mkv": 1}, monkeypatch, Provider())
    reserves = _spy_reserve(monkeypatch)
    asyncio.run(media._find_ahead(state, ids["Show.S01E01.mkv"], "admin", 0, "en"))
    assert reserves == [subfinder.PRESS_RESERVE]


def test_a_find_ahead_waits_out_the_provider_s_pause_and_never_runs_for_a_film(authed: TestClient, media_root: Path,
                                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Provider()
    state, ids = _films(authed, media_root, {"Show.S01E01.mkv": 1, "Show.S01E02.mkv": 1, "Film.mkv": 1},
                        monkeypatch, fake)
    monkeypatch.setattr(subfinder, "paused_for", lambda db: 600.0)
    assert asyncio.run(media._find_ahead(state, ids["Show.S01E01.mkv"], "admin", 0, "en")) == [] and fake.searched == []
    monkeypatch.setattr(subfinder, "paused_for", lambda db: 0.0)
    assert asyncio.run(media._find_ahead(state, ids["Film.mkv"], "admin", 0, "en")) == [] and fake.searched == []


def test_late_find_cannot_undo_a_newer_off(authed, media_root, monkeypatch):
    from app import health

    _, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, Provider())
    _serve_sidecars(monkeypatch)
    original = health.find_for
    key = ids["Film.mkv"]
    playback = f"/api/playback/{key}"

    async def delayed(state, media_id, provider=None, reserve=0):
        result = await original(state, media_id, provider, reserve)
        response = await asyncio.to_thread(authed.put, playback + "/tracks", json={"subtitle": "off"})
        assert response.status_code == 204
        assert (await asyncio.to_thread(authed.get, playback)).json()["tracks"]["subtitle"] == "off"
        return result

    monkeypatch.setattr(health, "find_for", delayed)
    result = authed.get(f"/api/media/{key}/subtitles/find.vtt?at=0", headers=SAME_SITE)
    assert result.status_code == 200
    assert authed.get(playback).json()["tracks"]["subtitle"] == "off"


def test_busy_warning_lookup_keeps_prepared_find_cues(authed, media_root, monkeypatch):
    import threading

    _, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, Provider())
    served = _serve_sidecars(monkeypatch)
    key = ids["Film.mkv"]
    url = f"/api/media/{key}/subtitles"
    assert PRESS in authed.get(url).json()
    monkeypatch.setattr(subtitles, "_probe_runs", threading.BoundedSemaphore(0))
    monkeypatch.setattr(subtitles, "PROBE_QUEUE_WAIT", 0)
    result = authed.get(url + "/find.vtt?at=0", headers=SAME_SITE)
    assert served == ["fen"]
    assert result.status_code == 200, result.text
    assert b"A found line." in result.content
    assert result.headers["x-subtitle-track"] == "fen"
    assert result.headers["x-subtitle-warning"] == "Subtitles may appear too early or too late."
    assert authed.get(f"/api/playback/{key}").json()["tracks"]["subtitle"]["id"] == "fen"


@pytest.mark.parametrize("previous,new_off", [(False, False), (True, False), (True, True)])
def test_find_ignores_audio_only_saves_but_obeys_a_new_off(authed, media_root, monkeypatch, previous, new_off):
    from app import health

    _, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, Provider())
    _serve_sidecars(monkeypatch)
    original = health.find_for
    key = ids["Film.mkv"]
    playback = f"/api/playback/{key}"
    tracks = playback + "/tracks"
    if previous:
        assert authed.put(tracks, json={"subtitle": "off"}).status_code == 204

    async def delayed(state, media_id, provider=None, reserve=0):
        result = await original(state, media_id, provider, reserve)
        if new_off:
            assert (await asyncio.to_thread(authed.put, tracks, json={"subtitle": "off"})).status_code == 204
        audio = {"audio": {"language": "es"}}
        assert (await asyncio.to_thread(authed.put, tracks, json=audio)).status_code == 204
        return result

    monkeypatch.setattr(health, "find_for", delayed)
    result = authed.get(f"/api/media/{key}/subtitles/find.vtt?at=0", headers=SAME_SITE)
    assert result.status_code == 200
    saved = authed.get(playback).json()["tracks"]
    assert saved["audio"]["language"] == "es"
    assert saved["subtitle"] == ("off" if new_off else {"id": "fen", "language": "en", "forced": False})
