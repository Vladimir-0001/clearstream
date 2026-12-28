"""12-24 (the lead, after #900 went live): the subtitle Find fetches to replace one the audio check withheld is
checked against the soundtrack too, before anyone is offered it, even when the provider calls it "exact".

"Exact" is the provider's file-hash match. It was wrong for the withheld track, and the replacement for one live track
was again another episode's lines, shown as "exact" and never checked. Synthetic cues only: no real text.

See docs/PLAY-NOW.md (Day 41, "A replacement is checked").
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient

from app import health, subfinder, subsync, subtitle_warm, subtitles
from app.routers import media
from tests.test_accounts import create, member
from tests.test_d29_subs_p0 import Provider, _films
from tests.test_d30_subs_r3 import FPS, Downloads, _cues, _srt, _wanted
from tests.test_d38_get_subtitles import SAME_SITE, _serve_sidecars
from tests.test_d41_subs_onset import ELSEWHERE, HEARD, _hear

FACTS = {"fps": FPS, "audio": [{"language": "eng"}]}
WRONG = _srt(ELSEWHERE)  # another episode's lines: the soundtrack check calls it "wrong"
RIGHT = _srt([(s - 1.0, e - 1.0) for s, e in _cues(77, 2600)])  # this film's lines, a second early
WITHHELD = {"refs": ["before"], "sha256": [], "withheld": 1}


def _find(tmp_path: Path, authed: TestClient, body: bytes, rejected: dict | None) -> tuple[Path, Path]:
    """Find for a film whose English track was (``rejected``) or was not withheld; the provider's one answer is an
    "exact" match carrying ``body``. Returns the video and the kept subtitle."""
    db = authed.app.state.cs.db  # type: ignore[attr-defined]
    subfinder.configure(tmp_path / "data")
    video = tmp_path / "x.mkv"
    video.write_bytes(b"\0" * 1024)
    where = subfinder.folder(video)
    where.mkdir(parents=True)
    (where / subfinder.SIZE).write_text(str(_wanted().size))
    if rejected is not None:
        (where / "en.rejected.json").write_text(json.dumps({"fit_version": subsync.version()} | rejected))
    provider = Downloads([subfinder.Found("en", "exact", True, 2.0, fps=FPS)], {"exact": body})
    assert asyncio.run(subfinder.find(db, provider, video, _wanted())) == ["en"]
    srt = where / "en.srt"
    assert srt.read_bytes() == body
    return video, srt


def _menu(video: Path) -> list[str]:
    return [t["id"] for t in subtitles.tracks(video) if t["id"].startswith("f")]


def test_an_exact_replacement_with_another_episodes_lines_is_never_offered(authed, tmp_path, monkeypatch):
    """The live case: the replacement for a withheld track, "exact" by the provider, carried another episode's lines.
    It waits off the menu until the sweep's fit has checked it, and that check withholds it in turn.
    Fail-before: kept as "exact" (no fit ever runs on an exact find) and offered at once."""
    monkeypatch.setattr(subsync, "ONSET", True, raising=False)
    video, srt = _find(tmp_path, authed, WRONG, WITHHELD)
    kept = subsync.record(srt)
    assert kept["status"] == "unverified" and kept["exact"] is False, kept
    assert kept["provider_exact"] is True and kept["check_first"] is True
    assert subfinder.fetched(video) == [srt]  # Find and the health sweep still see it: no second fetch, no "gap"
    assert subfinder.shown(video) == [] and _menu(video) == []
    assert subsync.needs_fit(srt)  # the fit sweep takes it

    _hear(monkeypatch, HEARD)
    assert subsync.align(video, srt, FACTS)["status"] == "wrong"
    assert not srt.exists() and subsync.rejected(srt)["withheld"] == 2
    assert subfinder.shown(video) == [] and _menu(video) == []


def test_a_right_replacement_is_offered_once_its_check_has_fitted_it(authed, tmp_path, monkeypatch):
    """The other live case: the right words a second early. Off the menu until checked, then fitted and offered."""
    monkeypatch.setattr(subsync, "ONSET", True, raising=False)
    video, srt = _find(tmp_path, authed, RIGHT, WITHHELD)
    assert _menu(video) == [] and subfinder.shown(video) == []
    _hear(monkeypatch, HEARD)
    kept = subsync.align(video, srt, FACTS)
    assert kept["status"] == "aligned" and abs(kept["b"] - 1.0) <= subsync.RES, kept
    assert subfinder.shown(video) == [srt] and _menu(video) == ["fen"]
    assert not subsync.needs_fit(srt)


def test_a_replacement_whose_check_could_not_run_is_still_offered(authed, tmp_path, monkeypatch):
    """A check that cannot read the soundtrack (no audio stream) must not hide the subtitle for good: offered then,
    as "unverified", the same as any other find."""
    monkeypatch.setattr(subsync, "ONSET", True, raising=False)
    video, srt = _find(tmp_path, authed, RIGHT, WITHHELD)
    kept = subsync.align(video, srt, {"fps": FPS, "audio": []})
    assert "fitted_at" in kept and srt.exists(), kept
    assert subfinder.shown(video) == [srt] and _menu(video) == ["fen"]


def test_an_exact_find_with_nothing_withheld_is_offered_at_once_as_before(authed, tmp_path, monkeypatch):
    """Unchanged: with no withheld track behind it, a provider-exact find is shown at once and not fitted."""
    monkeypatch.setattr(subsync, "ONSET", True, raising=False)
    video, srt = _find(tmp_path, authed, RIGHT, None)
    kept = subsync.record(srt)
    assert kept["status"] == "exact" and kept["exact"] is True and "check_first" not in kept, kept
    assert _menu(video) == ["fen"]  # through the player's track list, so this reads the same on a base without it
    assert not subsync.needs_fit(srt)


def test_get_subtitles_on_a_replacement_waiting_for_its_check_says_so_and_spends_no_member_press(
        authed, media_root, tmp_path, monkeypatch):
    """#935 R1 (the desk's must-fix): the menu hides a waiting replacement, so it offers "Get English subtitles". The
    press found it (or found it waiting) and then asked for the hidden track: a 404 "No such subtitle track", the
    player's subtitles off, and each later press counted until a member was locked out for the day.
    Now: words the player shows, the check nudged, and a member's press not counted while nothing is fetched."""
    monkeypatch.setattr(media, "_member_presses", {})
    monkeypatch.setattr(media, "_ahead_tasks", {})
    monkeypatch.setattr(media, "_schedule_find_ahead", lambda *args: None)
    monkeypatch.setattr(subtitle_warm, "_pressure", lambda: False)
    nudged: list[int] = []
    monkeypatch.setattr(health.HealthMonitor, "fit_soon", lambda self, media_id: nudged.append(media_id))
    fake = Provider()
    _state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, fake)
    _serve_sidecars(monkeypatch)
    film = ids["Film.mkv"]
    where = subfinder.folder(media_root / "Film.mkv")
    where.mkdir(parents=True)
    (where / subfinder.SIZE).write_text(str((media_root / "Film.mkv").stat().st_size))
    (where / "en.rejected.json").write_text(json.dumps({"fit_version": subsync.version()} | WITHHELD))
    press = f"/api/media/{film}/subtitles/find.vtt?at=0"

    found = authed.get(press, headers=SAME_SITE)  # the press that fetches the replacement
    assert len(fake.downloads) == 1 and subsync.record(where / "en.srt")["check_first"] is True
    assert found.status_code == 422, (found.status_code, found.text)  # fail-before: 404 "No such subtitle track"
    assert "being checked against the soundtrack" in found.json()["detail"] and "English" in found.json()["detail"]
    assert nudged == [film], "the find's own fit_soon: checked now, not at the next sweep"

    create(authed, "kid")
    kid = member(authed, "kid")
    for _ in range(media.MEMBER_PRESSES + 1):  # fail-before: 404s, then the 429 "Try again tomorrow"
        again = kid.get(press, headers=SAME_SITE)
        assert again.status_code == 422 and "being checked" in again.json()["detail"], again.text
    assert media._member_presses.get("kid", []) == [], "nothing fetched, nothing counted"
    assert len(fake.downloads) == 1 and nudged == [film] * (media.MEMBER_PRESSES + 2)
    assert [t["id"] for t in kid.get(f"/api/media/{film}/subtitles").json() if not t.get("unavailable")] == ["find"]

    # Once checked (here: a check that could not decide), the track is offered and a press plays it.
    subsync.failed(where / "en.srt", "unreadable soundtrack", subsync.identity(where / "en.srt"))
    media._subtitle_tracks.clear()
    played = kid.get(press, headers=SAME_SITE)
    assert played.status_code == 200 and played.headers["x-subtitle-track"] == "fen", played.text
