"""#50 step 1: another subtitle when the kept one fits poorly (docs/SUBTITLE-LIVE-FIT.md "Another subtitle").

The timing fit can only stretch and shift the subtitle it was given. Two production files kept a download that no fit
could save: one (a slight stretch, so "poor") had a release a few answers down that matched within 0.1 s, the other
fitted "aligned" by a wrong offset, because its speech detector hears almost nothing. Now the sweep walks down the
provider's answers for a poor fit (at most ``subfinder.ANOTHER`` downloads, never the press reserve), and anyone
watching can press "Try another subtitle", which keeps the replaced one for "Use the earlier subtitle".

A subtitle that already fits is never replaced: the two right fits below come out byte-identical.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import health, subfinder, subsync, subtitles
from app.routers import media
from tests.test_accounts import create, member
from tests.test_d29_subs_p0 import _films
from tests.test_d30_subs_r3 import Downloads, _srt
from tests.test_d38_get_subtitles import SAME_SITE, _fresh, _serve_sidecars  # noqa: F401 - _fresh is autouse

AUDIO = {"index": 0, "channels": 2, "language": "eng"}
KEPT = _srt([(1, 2), (5, 6)])
# Production's right fits (#50 measurement): aligned with a real rate change, many windows agreeing.
RIGHT = ({"status": "aligned", "a": 1.043056, "b": 14.205, "windows": 19},
         {"status": "aligned", "a": 1.042709, "b": -0.2, "windows": 9})
SLIGHT = {"status": "aligned", "a": 1.002315, "b": -0.059, "windows": 7}  # poor: the walk's file


def _body(n: int) -> bytes:
    return _srt([(1 + n / 10, 2 + n / 10), (5, 6)])


def _found(ref: str, release: str, score: float) -> subfinder.Found:
    return subfinder.Found("en", ref, False, score=score, release=release)


def _kept(state: Any, media_id: int, record: dict[str, Any], body: bytes = KEPT) -> Path:
    """A found ``en.srt`` with its fit record, as the sweep leaves it."""
    path, _row = media._resolve(state, media_id)
    where = subfinder.folder(path)
    assert where is not None
    where.mkdir(parents=True, exist_ok=True)
    srt = where / "en.srt"
    srt.write_bytes(body)
    subsync.note(srt, **record, fitted_at=time.time())
    return srt


class Speech:
    """The film's speech, faked: ``good`` bodies stand out (``subsync.stands_out``), every read and fit counted."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, good: set[bytes]) -> None:
        self.good, self.heard, self.fitted, self.against = good, 0, [], []
        monkeypatch.setattr(subsync, "probe", lambda path: {"fps": 23.976, "duration": 7000.0, "audio": [AUDIO]})
        monkeypatch.setattr(subsync, "hear", self.hear, raising=False)
        monkeypatch.setattr(subsync, "stands_out", self.stands_out, raising=False)
        monkeypatch.setattr(subsync, "align", self.align)
        monkeypatch.setattr(health, "busy", lambda state=None: None)

    def hear(self, path: Path, srt: Path, facts: Any = None, stop: Any = None, hold: Any = None) -> Any:
        self.heard += 1
        return facts, "steps", 0.0

    def stands_out(self, body: bytes, steps: Any, fps: Any, kept: bytes | None = None) -> bool:
        self.against.append(kept)
        return body in self.good

    def align(self, path: Path, srt: Path, facts: Any = None, stop: Any = None, expected: Any = None,
              hold: Any = None, *, heard: Any = None) -> dict[str, Any]:
        self.fitted.append(heard)
        return subsync.note(srt, status="aligned", a=1.0, b=0.1, windows=12, fitted_at=time.time())


def _walk(state: Any, media_id: int, srt: Path, stop: Any = None) -> str:
    return asyncio.run(health.HealthMonitor(state)._fit_one(media_id, srt, stop))


def _files(srt: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(srt.parent.iterdir()) if p.is_file()}


def test_a_subtitle_that_fits_is_never_replaced_byte_for_byte(authed: TestClient, media_root: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """The lead's bar: production 78753 and 79979 (right fits) must come out byte-identical. Nor is an exact match,
    a file the speech check could not read, or the aligned-but-wrong kind (80463: that one needs the press)."""
    records = [*RIGHT, {"status": "exact", "exact": True}, {"status": "unverified", "why": "no soundtrack"},
               {"status": "aligned", "a": 1.0, "b": 43.8, "windows": 2}]
    provider = Downloads([_found("x", "other", 9.0)], {"x": _body(1)})
    names = {f"Film{n}.mkv": 0 for n in range(len(records))}
    state, ids = _films(authed, media_root, names, monkeypatch, provider)
    speech = Speech(monkeypatch, {_body(1)})
    for n, record in enumerate(records):
        srt = _kept(state, ids[f"Film{n}.mkv"], record)
        before = _files(srt)
        assert not subsync.poor(subsync.record(srt)) and not subsync.wants_another(srt), record
        assert _walk(state, ids[f"Film{n}.mkv"], srt) == "skipped"
        assert _files(srt) == before, record
    assert provider.searched == [] and provider.downloads == [] and speech.heard == 0


def test_a_poor_fit_walks_past_a_subtitle_that_doesn_t_fit_to_another_release(
        authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Production 81217: the kept answer fitted with only a slight stretch; the next answer gave no fit at all, and
    one of another release lower down fitted within 0.1 s. Fail-before: "skipped" and nothing downloaded (a fit, once
    recorded, was final)."""
    found = [_found("k", "Release.One", 9.0), _found("x", "Release.Two", 8.0), _found("y", "Release.Two", 7.0),
             _found("z", "Release.Three", 1.0)]
    provider = Downloads(found, {"x": _body(1), "y": _body(2), "z": _body(3)})
    state, ids = _films(authed, media_root, {"Film.mkv": 0}, monkeypatch, provider)
    speech = Speech(monkeypatch, {_body(2), _body(3)})
    srt = _kept(state, ids["Film.mkv"], SLIGHT | {"ref": "k", "tried": ["k"]})
    assert subsync.poor(subsync.record(srt)) and subsync.wants_another(srt)

    assert _walk(state, ids["Film.mkv"], srt) == "fitted"
    assert [f.ref for f in provider.downloads] == ["x", "z"], "a release already tried is skipped (y)"
    assert srt.read_bytes() == _body(3) and subsync.previous(srt).read_bytes() == KEPT
    kept = subsync.record(srt)
    assert kept["ref"] == "z" and set(kept["tried"]) == {"k", "x", "z"} and "another_at" in kept
    assert speech.heard == 1 and speech.fitted == [("steps", 0.0)], "one speech read for the whole walk"
    assert subfinder.remaining(state.db) == subfinder.DAILY_DOWNLOADS - 2
    assert not subsync.wants_another(srt) and _walk(state, ids["Film.mkv"], srt) == "skipped", "one walk per file"
    assert len(provider.downloads) == 2


def test_a_walk_with_nothing_better_spends_at_most_its_share_and_keeps_the_subtitle(
        authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    found = [_found(f"r{n}", f"Release.{n}", 9.0 - n) for n in range(7)]
    provider = Downloads(found, {f.ref: _body(n) for n, f in enumerate(found)})
    state, ids = _films(authed, media_root, {"Film.mkv": 0}, monkeypatch, provider)
    Speech(monkeypatch, set())
    srt = _kept(state, ids["Film.mkv"], {"status": "unverified"})  # an old record: its answer is Find's first pick
    before = srt.read_bytes()
    assert _walk(state, ids["Film.mkv"], srt) == "fitted"
    assert [f.ref for f in provider.downloads] == ["r1", "r2", "r3", "r4"][:subfinder.ANOTHER]
    kept = subsync.record(srt)
    assert srt.read_bytes() == before and not subsync.previous(srt).exists()
    assert "another_at" in kept and {"r0", "r1", "r4"} <= set(kept["tried"])
    assert _walk(state, ids["Film.mkv"], srt) == "skipped" and len(provider.downloads) == subfinder.ANOTHER


def test_the_walk_never_spends_the_press_reserve_and_tries_again_tomorrow(
        authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    found = [_found(f"r{n}", f"Release.{n}", 9.0 - n) for n in range(4)]
    provider = Downloads(found, {f.ref: _body(n) for n, f in enumerate(found)})
    state, ids = _films(authed, media_root, {"Film.mkv": 0}, monkeypatch, provider)
    Speech(monkeypatch, set())
    srt = _kept(state, ids["Film.mkv"], SLIGHT | {"ref": "r0"})
    left = subfinder.PRESS_RESERVE + 1
    state.db.set_setting(subfinder.DAY_KEY, json.dumps({"day": subfinder._today(),
                                                        "used": subfinder.DAILY_DOWNLOADS - left}))
    assert _walk(state, ids["Film.mkv"], srt) == "fitted"
    assert [f.ref for f in provider.downloads] == ["r1"] and subfinder.remaining(state.db) == subfinder.PRESS_RESERVE
    kept = subsync.record(srt)
    assert "another_at" not in kept and "r1" in kept["tried"], "out of downloads: the walk is not over"
    assert _walk(state, ids["Film.mkv"], srt) == "skipped", "only the reserve is left: no walk, no busy loop"
    state.db.set_setting(subfinder.DAY_KEY, "{}")  # tomorrow
    assert _walk(state, ids["Film.mkv"], srt) == "fitted"
    assert [f.ref for f in provider.downloads] == ["r1", "r2", "r3"], "nothing downloaded twice"


def test_someone_starting_to_watch_defers_the_walk_and_keeps_what_it_tried(
        authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    found = [_found(f"r{n}", f"Release.{n}", 9.0 - n) for n in range(4)]
    provider = Downloads(found, {f.ref: _body(n) for n, f in enumerate(found)})
    state, ids = _films(authed, media_root, {"Film.mkv": 0}, monkeypatch, provider)
    Speech(monkeypatch, set())
    srt = _kept(state, ids["Film.mkv"], SLIGHT | {"ref": "r0"})
    assert _walk(state, ids["Film.mkv"], srt, stop=lambda: True) == "deferred"
    assert provider.searched == [] and provider.downloads == [], "review N1: a deferred walk asks the provider nothing"
    asks = iter([False, False, True])
    assert _walk(state, ids["Film.mkv"], srt, stop=lambda: next(asks, True)) == "deferred"
    kept = subsync.record(srt)
    assert [f.ref for f in provider.downloads] == ["r1"] and "r1" in kept["tried"] and "another_at" not in kept


def test_a_swap_keeps_the_replaced_subtitle_and_undo_swaps_back_and_forth(tmp_path: Path) -> None:
    srt = tmp_path / "en.srt"
    srt.write_bytes(_body(1))
    srt.with_name("en.orig.srt").write_bytes(b"backup one")
    subsync.note(srt, status="aligned", a=1.002, b=0.0, ref="one", tried=["one"], fitted_at=time.time())
    subsync.swap(srt, _body(2), {"status": "unverified", "ref": "two", "tried": ["one", "two"]}, keep_previous=True)
    prev = subsync.previous(srt)
    assert srt.read_bytes() == _body(2) and prev.read_bytes() == _body(1)
    assert not srt.with_name("en.orig.srt").exists() and prev.with_name("en.prev.orig.srt").read_bytes() == b"backup one"
    assert subsync.record(srt)["ref"] == "two" and subsync.record(prev)["ref"] == "one"

    restored = subsync.undo(srt)
    assert srt.read_bytes() == _body(1) and prev.read_bytes() == _body(2)
    assert srt.with_name("en.orig.srt").read_bytes() == b"backup one"
    assert restored["ref"] == "one" and set(restored["tried"]) == {"one", "two"} and "another_at" in restored
    assert not subsync.wants_another(srt), "the walk never swaps away a subtitle someone chose to bring back"

    subsync.undo(srt)  # a second undo redoes
    assert srt.read_bytes() == _body(2) and prev.read_bytes() == _body(1)
    with pytest.raises(FileNotFoundError):
        subsync.undo(tmp_path / "fr.srt")


def test_the_next_answer_prefers_a_release_not_tried_yet() -> None:
    found = [_found("a", "Same.Release", 9.0), _found("b", "same.release ", 8.0), _found("c", "Other", 1.0),
             subfinder.Found("fr", "d", True)]
    assert subfinder.first_pick(found, "en", None).ref == "a"
    seen = {subfinder.release_key("Same.Release")}
    assert subfinder.pick(found, "en", None, {"a"}, seen).ref == "c", "same release, whatever its case or spacing"
    assert subfinder.pick(found, "en", None, {"a", "c"}, seen).ref == "b"
    assert subfinder.pick(found, "en", None, {"a", "b", "c"}, seen) is None
    assert subfinder.release_key("") is None and len(subfinder.release_key("x") or "") == 16


def test_anyone_watching_can_try_another_subtitle_and_bring_back_the_earlier_one(
        authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Production 80463: the fit says "aligned" (by a wrong offset its near-blind speech detector can't see), so the
    product can't call any answer verified there; the person watching can swap and swap back. A member may (docs/
    SECURITY.md "Day 38"); "Try another" counts as one of their presses, undoing spends nothing and isn't counted.
    Fail-before: the menu had no such entries and the tracks answered 404."""
    found = [_found("k", "Release.One", 9.0), _found("n", "Release.Two", 8.0)]
    provider = Downloads(found, {"n": _body(5)})
    state, ids = _films(authed, media_root, {"Film.mkv": 0}, monkeypatch, provider)
    _serve_sidecars(monkeypatch)
    Speech(monkeypatch, set())
    film = ids["Film.mkv"]
    srt = _kept(state, film, {"status": "aligned", "a": 1.0, "b": 43.8, "windows": 2, "ref": "k"})
    create(authed, "kid")
    kid = member(authed, "kid")

    def actions(who: TestClient) -> list[str]:
        media._subtitle_tracks.clear()
        return [str(t["action"]) for t in who.get(f"/api/media/{film}/subtitles").json() if t.get("action")]

    assert actions(authed) == actions(kid) == ["another"]
    assert kid.get(f"/api/media/{film}/subtitles/another.vtt?at=0", headers={"Sec-Fetch-Site": "cross-site"}
                   ).status_code == 403
    assert kid.get(f"/api/media/{film}/subtitles/another.vtt", headers=SAME_SITE).status_code == 409
    assert provider.downloads == []

    tried = kid.get(f"/api/media/{film}/subtitles/another.vtt?at=0", headers=SAME_SITE)
    assert tried.status_code == 200, tried.text
    assert tried.headers["x-subtitle-track"] == "fen" and tried.headers["cache-control"] == "no-store"
    assert [f.ref for f in provider.downloads] == ["n"] and srt.read_bytes() == _body(5)
    assert actions(kid) == ["another", "undo"]

    media._member_presses["kid"] = [time.monotonic()] * media.MEMBER_PRESSES
    capped = kid.get(f"/api/media/{film}/subtitles/another.vtt?at=0", headers=SAME_SITE)
    assert capped.status_code == 429 and "tomorrow" in capped.json()["detail"]
    back = kid.get(f"/api/media/{film}/subtitles/undo.vtt?at=0", headers=SAME_SITE)
    assert back.status_code == 200 and back.headers["x-subtitle-track"] == "fen", back.text
    assert srt.read_bytes() == KEPT and b"Line 1." in back.content

    none_left = authed.get(f"/api/media/{film}/subtitles/another.vtt?at=0", headers=SAME_SITE)
    assert none_left.status_code == 422 and "No other English subtitles" in none_left.json()["detail"]
    assert srt.read_bytes() == KEPT and len(provider.downloads) == 1, "each answer is downloaded once"


def test_an_exact_match_offers_no_other_subtitle(authed: TestClient, media_root: Path,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    provider = Downloads([_found("n", "Release.Two", 8.0)], {"n": _body(5)})
    state, ids = _films(authed, media_root, {"Film.mkv": 0}, monkeypatch, provider)
    _serve_sidecars(monkeypatch)
    _kept(state, ids["Film.mkv"], {"status": "exact", "exact": True})
    listed = authed.get(f"/api/media/{ids['Film.mkv']}/subtitles").json()
    assert not [t for t in listed if t.get("action") in ("another", "undo")], listed


# ----- #867 round 2: the walk is the sweep's alone, never replaces confirmed timing, and only swaps for clearly better


def _confirm(state: Any, media_id: int, srt: Path) -> None:
    """The speech check (app/subtitle_recheck.py) confirmed this subtitle's timing, as it records it."""
    path, _row = media._resolve(state, media_id)
    st = path.stat()
    key, confirmed, _ = subfinder.timing_plans(media_id, srt.stem, subsync.identity(srt),
                                               subsync.identity(subsync.record_path(srt)), st.st_size, st.st_mtime,
                                               (st.st_dev, st.st_ino, st.st_ctime_ns))
    with state.db.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO probe_cache(cache_key, plan, created_at) VALUES(?,?,?)",
                     (key, confirmed, time.time()))


def test_a_find_or_the_next_episode_never_walks_under_someone_watching(
        authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#867 review M1 (and the lead's must-have 1): only the sweep searches and swaps. A Find's or a warm-ahead's
    fit (``fit_soon``, which passes ``hold``) fits the subtitle and stops there, whether the record was already poor
    or the fit it ran just came out poor. Fail-before: both walked, downloading and swapping the subtitle on screen."""
    found = [_found("k", "Release.One", 9.0), _found("z", "Release.Two", 1.0)]
    provider = Downloads(found, {"z": _body(3)})
    state, ids = _films(authed, media_root, {"Film.mkv": 0, "Next.mkv": 0}, monkeypatch, provider)
    speech = Speech(monkeypatch, {_body(3)})
    watching = health.HealthMonitor(state)

    srt = _kept(state, ids["Film.mkv"], SLIGHT | {"ref": "k", "tried": ["k"]})
    assert subsync.wants_another(srt)
    before = _files(srt)
    assert asyncio.run(watching._fit_one(ids["Film.mkv"], srt, None, hold=lambda: False)) == "skipped"
    assert _files(srt) == before

    def poor_fit(path: Path, srt: Path, facts: Any = None, stop: Any = None, expected: Any = None,
                 hold: Any = None, *, heard: Any = None) -> dict[str, Any]:
        return subsync.note(srt, **SLIGHT, fitted_at=time.time())

    monkeypatch.setattr(subsync, "align", poor_fit)
    path, _row = media._resolve(state, ids["Next.mkv"])
    where = subfinder.folder(path)
    assert where is not None
    where.mkdir(parents=True, exist_ok=True)
    fresh = where / "en.srt"
    fresh.write_bytes(KEPT)  # just found, never fitted
    subsync.note(fresh, ref="k", tried=["k"])
    assert subsync.needs_fit(fresh)
    assert asyncio.run(watching._fit_one(ids["Next.mkv"], fresh, None, hold=lambda: False)) == "fitted"
    assert fresh.read_bytes() == KEPT and not subsync.previous(fresh).exists() and subsync.wants_another(fresh)
    assert provider.searched == [] and provider.downloads == [] and speech.heard == 0

    assert _walk(state, ids["Next.mkv"], fresh) == "fitted", "the sweep still walks it later"
    assert fresh.read_bytes() == _body(3)


def test_confirmed_timing_is_never_walked_or_offered_another(authed: TestClient, media_root: Path,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """The lead's must-have 2: a subtitle the speech check confirmed (the menu shows no "may be out of sync") is never
    replaced, however its own fit was recorded, and the menu offers no "Try another subtitle" for it (review N2). The
    check writes nothing, so the confirmation stands. Fail-before: the walk downloaded and swapped it."""
    provider = Downloads([_found("k", "Release.One", 9.0), _found("z", "Release.Two", 1.0)], {"z": _body(3)})
    state, ids = _films(authed, media_root, {"Film.mkv": 0}, monkeypatch, provider)
    _serve_sidecars(monkeypatch)
    speech = Speech(monkeypatch, {_body(3)})
    film = ids["Film.mkv"]
    srt = _kept(state, film, SLIGHT | {"ref": "k", "tried": ["k"]})

    def actions() -> list[str]:
        media._subtitle_tracks.clear()
        return [str(t["action"]) for t in authed.get(f"/api/media/{film}/subtitles").json() if t.get("action")]

    assert actions() == ["another"], "unconfirmed: offered"
    _confirm(state, film, srt)
    path, _row = media._resolve(state, film)
    assert subtitles._confirmed(srt, path.stat(), state.db, film)
    assert actions() == []
    before = _files(srt)
    assert _walk(state, film, srt) == "skipped"
    assert _files(srt) == before and subtitles._confirmed(srt, path.stat(), state.db, film)
    assert provider.searched == [] and provider.downloads == [] and speech.heard == 0


class _Fits:
    """``subsync.fit`` faked per body, so the real ``stands_out`` is judged on known fits of the same speech."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, fits: dict[bytes, subsync.Fit | None]) -> None:
        self.fits, self.speech = fits, []
        monkeypatch.setattr(subsync, "cues", lambda body: body)
        monkeypatch.setattr(subsync, "fit", self.fit)

    def fit(self, spans: Any, speech: Any, fps: Any) -> subsync.Fit | None:
        self.speech.append(speech)
        return self.fits[spans]


def _fit(lift: float, windows: int, a: float = 1.0) -> subsync.Fit:
    return subsync.Fit(a=a, b=0.5, lift=lift, runner_up=1.0, windows=windows)


def test_a_swap_needs_a_fit_clearly_better_than_the_kept_one_on_the_same_speech(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The lead's must-have 2 (review S1): a downloaded subtitle replaces the kept one only when its fit stands out on
    its own (no slight stretch, at least ``STANDS_WINDOWS`` windows agreeing) and beats the kept one's fit on the
    same speech: as many windows and ``BETTER`` times its lift. Fail-before: an offset found on 2 windows, or one
    no better than the kept fit, was swapped in."""
    kept = b"kept"
    fits = _Fits(monkeypatch, {kept: _fit(10.0, 7), b"two": _fit(30.0, 2), b"slight": _fit(30.0, 9, a=1.003),
                               b"level": _fit(12.0, 9), b"narrow": _fit(13.0, 6), b"clear": _fit(13.0, 7),
                               b"none": None, b"four": _fit(5.0, subsync.STANDS_WINDOWS)})
    for body in (b"two", b"slight", b"level", b"narrow", b"none"):
        assert not subsync.stands_out(body, "steps", 23.976, kept), body
    assert subsync.stands_out(b"clear", "steps", 23.976, kept)
    assert subsync.stands_out(b"four", "steps", 23.976), "nothing kept to beat: standing out is enough"
    assert not subsync.stands_out(b"two", "steps", 23.976)
    fits.fits[kept] = None
    assert subsync.stands_out(b"four", "steps", 23.976, kept), "a kept subtitle with no fit at all is beaten"
    assert set(fits.speech) == {"steps"}, "both judged on the same speech"


SHORT = 900  # seconds of film for the real-fit test: enough agreeing windows, a fraction of the fit's time


def test_an_answer_already_in_time_is_kept_over_a_poor_subtitle_by_the_real_fit(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """#867 r3 (desk round 2): the walk's main win, an answer already timed for this release (File A landed within
    0.1 s), on the real ``fit``. Its ``windows`` is 0 (``align`` keeps it as found), so the agreeing windows are
    counted apart (``Fit.agreed``). Fail-before (781906bf): ``stands_out`` read ``windows`` and threw the in-time
    answer away, alone and against a kept subtitle that fits nowhere. Guard: against a kept copy of the same lines
    2.5 s late (``align`` shifts that one in), neither is clearly better, so nothing is swapped either way.
    The real fit on fifteen minutes of film per seed (``SHORT``), each subtitle fitted once (``stands_out`` fits the
    same three several times): a few seconds, where 90 minutes and every refit took 33 s on CI, over its 25 s limit.
    It still fails on 781906bf."""
    from tests.test_d30_subs_r3 import FPS, _cues, _speech
    real, done = subsync.fit, {}

    def once(cues: Any, steps: Any, fps: Any) -> subsync.Fit | None:
        key = (repr(cues), steps, fps)
        if key not in done:
            done[key] = real(cues, steps, fps)
        return done[key]
    monkeypatch.setattr(subsync, "fit", once)
    for seed in (11, 53, 117):
        film = _cues(seed, SHORT)
        steps = _speech(film, seed + 50)
        timed, poor = _srt(film), _srt(_cues(seed + 1000, SHORT))
        late = _srt([(s + 2.5, e + 2.5) for s, e in film])
        found = subsync.fit(subsync.cues(timed), steps, FPS)
        assert found is not None and (found.a, found.windows) == (1.0, 0), (seed, found)
        assert subsync.stands_out(timed, steps, FPS), f"seed {seed}: an in-time answer stands out on its own"
        assert subsync.stands_out(timed, steps, FPS, poor), f"seed {seed}: and beats a kept subtitle that fits nowhere"
        assert not subsync.stands_out(timed, steps, FPS, late), seed
        assert not subsync.stands_out(late, steps, FPS, timed), seed


def _fits(monkeypatch: pytest.MonkeyPatch, by_body: dict[bytes, dict[str, Any]]) -> None:
    """``fit`` answering set numbers per subtitle body (``agreeing`` only where ``Fit`` has it: the fail-before)."""
    names = {f.name for f in dataclasses.fields(subsync.Fit)}

    def fake(cues: Any, steps: Any, fps: Any) -> subsync.Fit:
        for body, v in by_body.items():
            if subsync.cues(body) == cues:
                v = {k: x for k, x in v.items() if k in names}
                return subsync.Fit(**({"runner_up": 0.0} | v))
        raise AssertionError("an unexpected subtitle")
    monkeypatch.setattr(subsync, "fit", fake)


# File A (81217) on the real speech, as fitted (docs/SUBTITLE-LIVE-FIT.md "#867 r3"): the kept subtitle as downloaded
# is a slight stretch, the answer lands in time, and their lifts are a hair apart.
FILE_A_KEPT = {"a": 1.0023, "b": 0.0, "lift": 0.2765, "windows": 7}
FILE_A_ANSWER = {"a": 1.0, "b": 0.1, "lift": 0.2771, "windows": 0, "agreeing": 7}


def test_an_answer_in_time_beats_a_slight_stretch_at_a_lift_no_lower(monkeypatch: pytest.MonkeyPatch) -> None:
    """#867 r3 (the lead's carve-out): File A's answer lands within 0.1 s, its kept subtitle is a 1.0023 stretch, and
    the lifts are 0.2771 against 0.2765: far under ``BETTER`` (0.346), so the walk never swapped it. An answer in time
    beats a kept slight stretch at a lift no lower, with no margin; at an equal lift too. Fail-before (781906bf): the
    in-time answer's ``windows`` (0) threw it out, and with that fixed ``BETTER`` still did."""
    kept, answer = _body(1), _body(2)
    _fits(monkeypatch, {kept: FILE_A_KEPT, answer: FILE_A_ANSWER})
    assert subsync.stands_out(answer, [], 23.976, kept), "File A: the answer in time replaces the slight stretch"
    _fits(monkeypatch, {kept: FILE_A_KEPT, answer: FILE_A_ANSWER | {"lift": 0.2765}})
    assert subsync.stands_out(answer, [], 23.976, kept), "an equal lift is enough"


def test_a_slight_stretch_that_is_right_is_kept_over_an_answer_in_time_that_fits_less(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """#867 r3, the carve-out's other side: when the kept slight stretch is the right one (it lifts more), an answer in
    time with a lower lift never replaces it, even by a hair. And the carve-out is only for an answer in time against
    a slight stretch: a shifted answer, one with too few agreeing windows, or a kept fit that is no stretch at all
    still need ``BETTER`` times the lift (the margin still applies just under it)."""
    kept, answer = _body(1), _body(2)
    for lift in (0.2764, 0.20):
        _fits(monkeypatch, {kept: FILE_A_KEPT, answer: FILE_A_ANSWER | {"lift": lift}})
        assert not subsync.stands_out(answer, [], 23.976, kept), lift
    near = FILE_A_KEPT["lift"] * subsync.BETTER - 0.001
    for name, mine, theirs in (
            ("shifted 2 s", FILE_A_ANSWER | {"b": 2.0, "windows": 7, "lift": near}, FILE_A_KEPT),
            ("3 windows agree", FILE_A_ANSWER | {"agreeing": 3, "lift": 0.9}, FILE_A_KEPT),
            ("kept not stretched", FILE_A_ANSWER | {"lift": near}, FILE_A_KEPT | {"a": 1.0, "b": 2.0})):
        _fits(monkeypatch, {kept: theirs, answer: mine})
        assert not subsync.stands_out(answer, [], 23.976, kept), name


def test_undo_after_a_walk_brings_back_the_subtitle_it_replaced(authed: TestClient, media_root: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """Review N4 (the lead: undo has to be trustworthy): an earlier swap's ``.prev`` was still there when the walk
    swapped, so undo brought back that older file. Now every swap keeps the one it replaces, and the walk judges
    the newcomer against the kept subtitle as downloaded. Fail-before: undo restored the older body."""
    found = [_found("k", "Release.One", 9.0), _found("z", "Release.Two", 1.0)]
    provider = Downloads(found, {"z": _body(3)})
    state, ids = _films(authed, media_root, {"Film.mkv": 0}, monkeypatch, provider)
    speech = Speech(monkeypatch, {_body(3)})
    srt = _kept(state, ids["Film.mkv"], SLIGHT | {"ref": "k", "tried": ["k"]})
    older = subsync.previous(srt)
    older.write_bytes(_body(9))
    subsync.note(older, status="unverified", ref="o", fitted_at=time.time())

    assert _walk(state, ids["Film.mkv"], srt) == "fitted"
    assert srt.read_bytes() == _body(3) and older.read_bytes() == KEPT
    assert speech.against == [KEPT]
    subsync.undo(srt)
    assert srt.read_bytes() == KEPT, "undo brings back what the walk replaced, never an older file"


def test_the_kept_subtitle_as_downloaded_is_its_backup_when_fitted(tmp_path: Path) -> None:
    srt = tmp_path / "en.srt"
    srt.write_bytes(_body(1))
    assert health._as_downloaded(srt) == _body(1)
    srt.with_name("en.orig.srt").write_bytes(_body(2))
    assert health._as_downloaded(srt) == _body(2)
