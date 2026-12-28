"""#910 round 2 (the desk's review of #867 on #900): "Try another subtitle" and the walk against the audio check.

The audio check (#900, ``subsync.withhold``) withholds a subtitle whose lines fall where nobody speaks. Round 1 found
the press re-downloading a subtitle that check had already withheld, moving the good one aside, and the check then
withholding the new one too: the person was left with no subtitle and no "Use the earlier subtitle". These tests run
the real judged ``subsync.align`` (only the soundtrack's speech is faked), not a stub.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import health, subfinder, subsync
from app.routers import media
from tests.test_d29_subs_p0 import _films
from tests.test_d30_subs_r3 import FPS, Downloads, _cues, _srt
from tests.test_d38_get_subtitles import SAME_SITE, _fresh, _serve_sidecars  # noqa: F401 - _fresh is autouse
from tests.test_d41_subs_onset import ELSEWHERE, HEARD, _hear
from tests.test_d43_another_subtitle import SLIGHT, Speech, _body, _found, _kept

GOOD = _srt(_cues(77, 2600))  # the lines HEARD speaks: the real fit keeps it
WRONG = _srt(ELSEWHERE)  # another episode's lines: the real fit withholds it
OTHER = _srt(_cues(5, 2600))  # another wrong one
FACTS = {"fps": FPS, "audio": [{"language": "eng"}]}  # as test_d41 judges


def _real_fit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real ``align`` on a faked soundtrack: only the speech read (``subsync.speech``) and the probe are fakes."""
    assert subsync.ONSET
    _hear(monkeypatch, HEARD)
    monkeypatch.setattr(subsync, "probe", lambda path: FACTS)
    monkeypatch.setattr(health, "busy", lambda state=None: None)


def _menu(who: TestClient, film: int) -> list[dict[str, Any]]:
    media._subtitle_tracks.clear()
    return who.get(f"/api/media/{film}/subtitles").json()


def _actions(who: TestClient, film: int) -> dict[str, str]:
    return {str(t["action"]): str(t["id"]) for t in _menu(who, film) if t.get("action")}


def _left(srt: Path) -> list[str]:
    return sorted(p.name for p in srt.parent.iterdir() if p.name.startswith(f"{srt.stem}."))


def test_try_another_never_brings_back_a_withheld_subtitle_and_a_wrong_one_gives_the_good_one_back(
        authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's M1 on the real judged fit. Find took A, the audio check withheld it, Find kept B (fitted, but only
    on two windows, so the menu offers "Try another subtitle"). The press must skip A (and A2, the same words under a
    new id), and when the one it takes (C) is withheld too, B comes back in its place. Fail-before: the press
    downloaded A again, its fit withheld it, B sat unseen in ``en.prev.srt`` and the menu offered no English track
    and no "Use the earlier subtitle"."""
    found = [_found("A", "Release.A", 9.0), _found("A2", "Release.A2", 8.5), _found("B", "Release.B", 8.0),
             _found("C", "Release.C", 7.0)]
    provider = Downloads(found, {"A": WRONG, "A2": WRONG, "B": GOOD, "C": OTHER})
    state, ids = _films(authed, media_root, {"Film.mkv": 0}, monkeypatch, provider)
    _serve_sidecars(monkeypatch)
    _real_fit(monkeypatch)
    film = ids["Film.mkv"]
    path, _row = media._resolve(state, film)

    srt = _kept(state, film, {"status": "aligned"}, body=WRONG)  # the folder, then Find's own record (never fitted)
    subsync.record_path(srt).write_text(json.dumps({"status": "unverified", "exact": False, "ref": "A",
                                                    "tried": ["A"]}))
    assert subsync.align(path, srt, FACTS)["status"] == "wrong" and not srt.exists()
    assert subsync.rejected(srt)["refs"] == ["A"]
    srt = _kept(state, film, {"status": "aligned", "a": 1.0, "b": 43.8, "windows": 2, "ref": "B", "tried": ["B"],
                              "releases": [subfinder.release_key("Release.B")]}, body=GOOD)
    assert _actions(authed, film) == {"another": "another"}

    pressed = authed.get(f"/api/media/{film}/subtitles/another.vtt?at=0", headers=SAME_SITE)
    assert pressed.status_code == 200, pressed.text
    assert [f.ref for f in provider.downloads] == ["A2", "C"], "A is never downloaded again, A2's words are skipped"
    assert srt.read_bytes() == OTHER and subsync.previous(srt).read_bytes() == GOOD

    # what the press's fit_soon runs: the real judged fit, as a Find's (``hold``)
    assert asyncio.run(health.HealthMonitor(state)._fit_one(film, srt, None, hold=lambda: False)) != "skipped"
    assert srt.read_bytes() == GOOD, "the good subtitle is served again"
    assert not subsync.previous(srt).exists()
    listed = subsync.rejected(srt)
    assert listed["refs"] == ["A", "C"] and listed["withheld"] == 2
    kept = subsync.record(srt)
    assert kept["ref"] == "B" and {"A", "A2", "B", "C"} <= set(kept["tried"]) and kept["another_at"]
    assert [t["id"] for t in _menu(authed, film) if t.get("id") == "fen"] == ["fen"]
    assert "undo" not in _actions(authed, film)
    assert not subsync.resting(listed)


def test_the_walk_gives_back_the_kept_subtitle_when_the_audio_check_withholds_its_pick(
        authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's S1: the sweep's walk swapped in an answer that stood out, and its real fit judged it "wrong".
    Fail-before: the walk's pick was withheld and the kept subtitle stayed in ``en.prev.srt``: no English at all."""
    provider = Downloads([_found("k", "Release.One", 9.0), _found("x", "Release.Two", 8.0)], {"x": WRONG})
    state, ids = _films(authed, media_root, {"Film.mkv": 0}, monkeypatch, provider)
    _real_fit(monkeypatch)
    monkeypatch.setattr(subsync, "stands_out", lambda body, steps, fps, kept=None: body == WRONG)
    film = ids["Film.mkv"]
    srt = _kept(state, film, SLIGHT | {"ref": "k", "tried": ["k"]}, body=GOOD)

    asyncio.run(health.HealthMonitor(state)._fit_one(film, srt, None))
    assert [f.ref for f in provider.downloads] == ["x"]
    assert srt.read_bytes() == GOOD and not subsync.previous(srt).exists()
    assert subsync.rejected(srt)["refs"] == ["x"]
    assert subsync.record(srt)["another_at"], "the walk had its turn"
    assert asyncio.run(health.HealthMonitor(state)._fit_one(film, srt, None)) == "skipped"
    assert len(provider.downloads) == 1


def _pair(tmp_path: Path) -> Path:
    """A swapped subtitle (two) with the one it replaced (one) kept as the earlier one, each with backup and record."""
    srt = tmp_path / "en.srt"
    srt.write_bytes(_body(2))
    srt.with_name("en.orig.srt").write_bytes(b"backup two")
    subsync.note(srt, status="aligned", a=1.0, b=0.2, windows=9, ref="two", tried=["one", "two"])
    prev = subsync.previous(srt)
    prev.write_bytes(_body(1))
    prev.with_name("en.prev.orig.srt").write_bytes(b"backup one")
    subsync.note(prev, status="aligned", a=1.0, b=0.1, windows=9, ref="one", tried=["one"])
    return srt


def _undone(srt: Path) -> None:
    assert srt.read_bytes() == _body(1) and srt.with_name("en.orig.srt").read_bytes() == b"backup one"
    assert subsync.record(srt)["ref"] == "one"
    prev = subsync.previous(srt)
    assert prev.read_bytes() == _body(2) and prev.with_name("en.prev.orig.srt").read_bytes() == b"backup two"
    assert json.loads(subsync.record_path(prev).read_text())["ref"] == "two"
    assert not any(".held." in name for name in _left(srt))


def test_undo_interrupted_before_the_earlier_subtitle_is_served_keeps_both(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's S2, a crash before the swap back: both sets stand as they were and the next undo works.
    Fail-before: the earlier set was already gone (``en.prev.srt`` unlinked before the earlier one was served)."""
    srt = _pair(tmp_path)

    def crash(*args: Any, **kwargs: Any) -> Any:
        raise OSError("power cut")

    with monkeypatch.context() as patch:
        patch.setattr(subsync, "install", crash)
        with pytest.raises(OSError, match="power cut"):
            subsync.undo(srt)
    assert srt.read_bytes() == _body(2) and subsync.previous(srt).read_bytes() == _body(1)
    assert subsync.undo_stamp(srt) is not None  # settles: the staging is dropped
    assert not any(".held." in name for name in _left(srt))
    subsync.undo(srt)
    _undone(srt)


def test_undo_interrupted_after_the_earlier_subtitle_is_served_finishes_on_the_next_read(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's S2, a crash after the earlier one is served: the replaced one becomes the earlier one on the next
    read, so "Use the earlier subtitle" still brings it back. Fail-before: no staging, so a crash here lost it."""
    srt = _pair(tmp_path)
    settle, calls = subsync._settle, []

    def crash_second(path: Path) -> None:
        calls.append(path)
        if len(calls) == 2:
            raise OSError("power cut")
        settle(path)

    with monkeypatch.context() as patch:
        patch.setattr(subsync, "_settle", crash_second, raising=False)
        with pytest.raises(OSError, match="power cut"):
            subsync.undo(srt)
    assert srt.read_bytes() == _body(1)
    assert subsync.undo_stamp(srt) is not None
    _undone(srt)
    subsync.undo(srt)  # a second undo redoes
    assert srt.read_bytes() == _body(2) and subsync.previous(srt).read_bytes() == _body(1)


def test_use_the_earlier_subtitle_from_a_stale_menu_changes_nothing(
        authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's S3: the undo id names the pair of files the menu was read for. A press from a menu shown before
    another undo is refused (422, try again) and changes nothing; a fresh menu's works. Fail-before: the stale press
    swapped the files back again."""
    found = [_found("k", "Release.One", 9.0), _found("n", "Release.Two", 8.0)]
    provider = Downloads(found, {"n": _body(5)})
    state, ids = _films(authed, media_root, {"Film.mkv": 0}, monkeypatch, provider)
    _serve_sidecars(monkeypatch)
    Speech(monkeypatch, set())
    film = ids["Film.mkv"]
    srt = _kept(state, film, {"status": "aligned", "a": 1.0, "b": 43.8, "windows": 2, "ref": "k"})
    kept = srt.read_bytes()
    assert authed.get(f"/api/media/{film}/subtitles/another.vtt?at=0", headers=SAME_SITE).status_code == 200
    stale = _actions(authed, film)["undo"]
    assert stale.startswith("undo-") and len(stale) == len("undo-") + 12

    back = authed.get(f"/api/media/{film}/subtitles/{stale}.vtt?at=0", headers=SAME_SITE)
    assert back.status_code == 200 and back.headers["x-subtitle-track"] == "fen", back.text
    assert srt.read_bytes() == kept

    before = {p.name: p.read_bytes() for p in srt.parent.iterdir() if p.is_file()}
    again = authed.get(f"/api/media/{film}/subtitles/{stale}.vtt?at=0", headers=SAME_SITE)
    assert again.status_code == 422 and "just changed" in again.json()["detail"], again.text
    assert {p.name: p.read_bytes() for p in srt.parent.iterdir() if p.is_file()} == before

    fresh = _actions(authed, film)["undo"]
    assert fresh != stale
    redo = authed.get(f"/api/media/{film}/subtitles/{fresh}.vtt?at=0", headers=SAME_SITE)
    assert redo.status_code == 200 and srt.read_bytes() == _body(5)
