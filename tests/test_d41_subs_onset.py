"""Day 41: found subtitles are checked against the episode's own speech (docs/PLAY-NOW.md).

An "exact" or day-30 fitted track is no longer trusted blindly: the idle recheck refits a day-30 fit from its
original, a track from another episode or language is withheld (never served), and Find skips that download
next time. ``subtitle_onset_fit`` off keeps day 30's behaviour byte for byte.
"""
import asyncio
import hashlib
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import health, subfinder, subsync, subtitle_recheck
from tests.test_d30_subs_r3 import FPS, Downloads, _cues, _speech, _srt, _wanted
from tests.test_subtitle_recheck import OLD, RAW, SPOKEN, library  # noqa: F401 - the recheck fixture

# Another episode: a 43-minute track against a 43-minute soundtrack whose lines fall elsewhere.
ELSEWHERE = _cues(8, 2600)
HEARD = _speech(_cues(77, 2600))


def _hear(monkeypatch: pytest.MonkeyPatch, steps: int, calls: list | None = None) -> None:
    def speech(path, audio, stop=None, hold=None):
        if calls is not None:
            calls.append(path)
        return steps, 1.0

    monkeypatch.setattr(subsync, "speech", speech)


@pytest.mark.parametrize("onset", [True, False])
def test_a_day30_fit_is_refitted_from_its_original_once(library, monkeypatch, onset):  # noqa: F811
    """Fail-before: a day-30 alignment (fit_version 2) was only verified, never refitted, so a wrong day-30 fit
    (81217, 81222, 81220) stayed wrong for good."""
    monkeypatch.setattr(subsync, "ONSET", onset, raising=False)
    monitor, add, calls = library
    srt = add(OLD | {"fit_version": 2})
    srt.with_suffix(".orig.srt").write_bytes(RAW)
    wrong = subsync.shifted(RAW, 1, 2.3)  # one shift where the speech moves by 1 s, then 2.4 s after a cut
    srt.write_bytes(wrong)
    changed = asyncio.run(monitor.recheck_pass())
    if not onset:
        assert changed == 0 and srt.read_bytes() == wrong
        return
    assert changed == 1 and srt.read_bytes() == _srt(SPOKEN)
    saved = subsync.record(srt)
    assert saved["status"] == "aligned" and saved["fit_version"] == 3 and saved["b"] == 1 and saved["after"] == 2.4
    assert srt.with_suffix(".orig.srt").read_bytes() == RAW
    assert asyncio.run(monitor.recheck_pass()) == 0 and len(calls) == 1  # once


@pytest.mark.parametrize("onset", [True, False])
def test_an_exact_track_from_another_episode_is_withheld(library, monkeypatch, onset):  # noqa: F811
    """Fail-before: an "exact" find was served whatever its words; 80466, 80772, 80781 and 80785 showed another
    episode's lines."""
    monkeypatch.setattr(subsync, "ONSET", onset, raising=False)
    monitor, add, calls = library
    srt = add({"status": "exact", "exact": True, "fps": FPS, "ref": "41"})
    body = _srt(ELSEWHERE)
    srt.write_bytes(body)
    _hear(monkeypatch, HEARD, calls)
    changed = asyncio.run(monitor.recheck_pass())
    if not onset:
        assert changed == 0 and srt.read_bytes() == body
        return
    assert changed == 1 and not srt.exists()
    _withheld(srt.parent, body, ["41"])
    assert subsync.record(srt)["status"] == "wrong"
    assert subfinder.fetched(monitor.state.settings.media_roots[0] / "1.mkv") == []  # a gap Find fills again
    assert asyncio.run(monitor.recheck_pass()) == 0 and len(calls) == 1


def test_a_new_find_from_another_episode_is_withheld_by_the_first_fit(tmp_path: Path, monkeypatch):
    """Fail-before: the first fit left an unrelated non-exact find in place as "unverified"."""
    srt = tmp_path / "en.srt"
    body = _srt(ELSEWHERE)
    srt.write_bytes(body)
    subsync.record_path(srt).write_text(json.dumps({"status": "unverified", "exact": False, "ref": "9"}))
    _hear(monkeypatch, HEARD)
    kept = subsync.align(tmp_path / "film.mkv", srt, {"fps": FPS, "audio": [{"language": "eng"}]})
    assert kept["status"] == "wrong" and not srt.exists()
    _withheld(tmp_path, body, ["9"])


def _withheld(where: Path, body: bytes, refs: list[str], times: int = 1) -> None:
    sha = hashlib.sha256(body).hexdigest()
    assert (where / f"en.wrong.{sha[:8]}.srt").read_bytes() == body
    listed = json.loads((where / "en.rejected.json").read_text())
    assert listed.pop("at") > time.time() - 60 and sha in listed.pop("sha256")
    assert listed == {"refs": refs, "fit_version": 3, "withheld": times}


def _find_with(tmp_path: Path, authed: TestClient, rejected: dict) -> tuple[Path, Downloads]:
    db, video, provider = _finder(tmp_path, authed, rejected)
    assert asyncio.run(subfinder.find(db, provider, video, _wanted())) == ["en"]
    return video, provider


def _finder(tmp_path: Path, authed: TestClient, rejected: dict) -> tuple:
    db = authed.app.state.cs.db  # type: ignore[attr-defined]
    subfinder.configure(tmp_path / "data")
    video = tmp_path / "x.mkv"
    video.write_bytes(b"\0" * 1024)
    where = subfinder.folder(video)
    where.mkdir(parents=True)
    (where / subfinder.SIZE).write_text(str(_wanted().size))
    (where / "en.rejected.json").write_text(json.dumps({"fit_version": subsync.version()} | rejected))
    found = [subfinder.Found("en", "wrong", True, 2.0, fps=FPS), subfinder.Found("en", "next", False, 1.0, fps=FPS)]
    provider = Downloads(found, {"wrong": _srt([(10, 12), (20, 22)]), "next": _srt([(10, 12), (30, 32)])})
    return db, video, provider


def test_find_never_downloads_a_withheld_subtitle_again(authed: TestClient, tmp_path: Path) -> None:
    """Fail-before: Find took the best-ranked download again, the very one just withheld."""
    video, provider = _find_with(tmp_path, authed, {"refs": ["wrong"], "sha256": []})
    assert [f.ref for f in provider.downloads] == ["next"]
    assert subsync.record(subfinder.fetched(video)[0]).get("ref") == "next"


def test_find_passes_over_the_same_words_under_a_new_id(authed: TestClient, tmp_path: Path) -> None:
    """Fail-before: a re-upload of the withheld file (same bytes, new id) was kept."""
    seen = hashlib.sha256(_srt([(10, 12), (20, 22)])).hexdigest()
    video, provider = _find_with(tmp_path, authed, {"refs": [], "sha256": [seen]})
    assert [f.ref for f in provider.downloads] == ["wrong", "next"]
    assert subsync.record(subfinder.fetched(video)[0]).get("ref") == "next"


def test_nothing_that_fits_says_so(authed: TestClient, tmp_path: Path) -> None:
    """Every candidate withheld: no download is spent, and the answer says none fits this copy."""
    db = authed.app.state.cs.db  # type: ignore[attr-defined]
    subfinder.configure(tmp_path / "data")
    video = tmp_path / "x.mkv"
    video.write_bytes(b"\0" * 1024)
    where = subfinder.folder(video)
    where.mkdir(parents=True)
    (where / subfinder.SIZE).write_text(str(_wanted().size))
    (where / "en.rejected.json").write_text(json.dumps({"refs": ["wrong"], "sha256": [], "fit_version": 3}))
    provider = Downloads([subfinder.Found("en", "wrong", True, fps=FPS)], {"wrong": _srt([(10, 12)])})
    with pytest.raises(subfinder.NothingFound) as caught:
        asyncio.run(subfinder.find(db, provider, video, _wanted()))
    assert caught.value.fitting and provider.downloads == []


def test_the_off_switch_reaches_the_aligner(make_client, settings) -> None:
    """``subtitle_onset_fit: false`` puts the app back on day 30's fit at startup."""
    try:
        with make_client(settings.model_copy(update={"subtitle_onset_fit": False})):
            assert getattr(subsync, "ONSET", None) is False and subsync.version() == 2
    finally:
        subsync.ONSET = True
    assert health  # the recheck fixture's module, kept imported for its monkeypatches


def _stored(db, key: int, languages: list[str]) -> None:
    with db.connect() as conn:
        row = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id=?", (key,)).fetchone()
        conn.execute("INSERT INTO media_health VALUES(?, ?, ?, ?, 1, 'ok', ?, 1)",
                     (key, row[0], row[1], row[2], json.dumps({"subtitles": {"languages": languages}})))


@pytest.mark.parametrize("embedded", [False, True])
def test_a_withheld_language_becomes_a_gap_find_fills_by_itself(library, monkeypatch, embedded):  # noqa: F811
    """Fail-before: the stored facts still listed the withheld language, so the sweep's Find never looked for another
    until someone opened the title. An embedded track in that language still covers it."""
    monkeypatch.setattr(subsync, "ONSET", True, raising=False)
    streams = [{"index": 2, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "eng"}}] if embedded else []
    monkeypatch.setattr(health, "_subtitle_streams", lambda path: streams)
    monitor, add, _calls = library
    srt = add({"status": "exact", "exact": True, "fps": FPS, "ref": "41"})
    srt.write_bytes(_srt(ELSEWHERE))
    _stored(monitor.state.db, 1, ["en"])
    _hear(monkeypatch, HEARD)
    pokes = []
    monkeypatch.setattr(monitor, "poke", lambda: pokes.append(1))
    assert asyncio.run(monitor.recheck_pass()) == 1 and not srt.exists() and pokes
    gaps = health.subtitle_gaps(monitor.state.db, ["en"])
    assert gaps["missing"] == (0 if embedded else 1)


def test_version3_checks_take_a_bigger_quiet_batch_and_come_back_soon(library, monkeypatch):  # noqa: F811
    """Fail-before: 3 tracks per hourly sweep left the 16 affected files for a night or two."""
    monkeypatch.setattr(subsync, "ONSET", True, raising=False)
    monitor, add, calls = library
    for key in range(1, 31):
        srt = add(OLD | {"fit_version": 2}, key)
        srt.with_suffix(".orig.srt").write_bytes(RAW)
    assert asyncio.run(monitor.recheck_pass()) == 25 and monitor.recheck_again
    assert asyncio.run(monitor.recheck_pass()) == 5 and not monitor.recheck_again
    monkeypatch.setattr(subsync, "ONSET", False, raising=False)
    assert asyncio.run(monitor.recheck_pass()) == 0 and not monitor.recheck_again


def test_a_version3_batch_stops_the_moment_someone_plays(library, monkeypatch):  # noqa: F811
    monkeypatch.setattr(subsync, "ONSET", True, raising=False)
    monitor, add, calls = library
    for key in range(1, 6):
        add(OLD | {"fit_version": 2}, key).with_suffix(".orig.srt").write_bytes(RAW)
    from app import readyahead

    tried = []
    monkeypatch.setattr(subtitle_recheck, "attempt", lambda state, mid, *a, **k: tried.append(mid) or True)
    monkeypatch.setattr(readyahead.ReadyAhead, "_playback_active", lambda self: bool(tried))
    assert asyncio.run(monitor.recheck_pass()) == 1 and tried == [5] and monitor.recheck_again


def test_shows_being_watched_and_their_next_episodes_go_first(library, monkeypatch):  # noqa: F811
    """Fail-before: the newest media id went first, whoever was in the middle of a season."""
    monkeypatch.setattr(subsync, "ONSET", True, raising=False)
    monitor, add, calls = library
    for key in range(1, 8):
        add(OLD | {"fit_version": 2}, key).with_suffix(".orig.srt").write_bytes(RAW)
    db = monitor.state.db
    with db.connect() as conn:
        for key in range(1, 8):  # 2..4 one season folder, the rest loose files
            conn.execute("UPDATE media SET rel_path=? WHERE id=?", (f"s1/e{key}.mkv" if 2 <= key <= 4 else
                                                                      f"{key}.mkv", key))
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES('someone', 3, 60, 1400, ?)", (time.time() - 3600,))  # an hour ago: not playing now
    assert subtitle_recheck._watching(db) == {3, 4}
    monkeypatch.setattr(subtitle_recheck, "V3_PER_SWEEP", 2)
    order = []
    monkeypatch.setattr(subtitle_recheck, "attempt", lambda state, mid, *a, **k: order.append(mid) or True)
    asyncio.run(monitor.recheck_pass())
    assert order == [4, 3]


def test_a_fit_ends_unchanged_the_moment_someone_plays(tmp_path: Path, monkeypatch):
    """The desk's M1, fail-before: ``judged`` took no ``stop`` and ran its 10-19 s of rates after Play was pressed
    (holding the API process's GIL); now it ends between rates with Deferred and changes nothing."""
    spans, asked = subsync.cues(_srt(ELSEWHERE)), []

    def stop() -> bool:
        asked.append(1)
        return len(asked) > 2

    with pytest.raises(subsync.Deferred):
        subsync.judged(spans, HEARD, FPS, stop)
    assert len(asked) == 3
    assert subsync.judged(spans, HEARD, FPS, lambda: False)[0] == "wrong"
    srt = tmp_path / "en.srt"
    srt.write_bytes(body := _srt(ELSEWHERE))
    record = json.dumps({"status": "unverified", "exact": False, "ref": "9"})
    subsync.record_path(srt).write_text(record)
    _hear(monkeypatch, HEARD)
    for stopped, hold in ((lambda: True, None), (None, lambda: True)):  # the sweep's stop; a fit while people watch
        with pytest.raises(subsync.Deferred):
            subsync.align(tmp_path / "film.mkv", srt, {"fps": FPS, "audio": [{"language": "eng"}]}, stopped, hold=hold)
    assert srt.read_bytes() == body and subsync.record_path(srt).read_text() == record
    assert sorted(f.name for f in tmp_path.iterdir()) == ["en.srt", "en.sync.json"]


def test_a_second_withheld_track_keeps_the_first_and_an_old_list_starts_clean(tmp_path: Path, monkeypatch):
    """The desk's M2, fail-before: a second withhold in a language overwrote ``en.wrong.srt``, and the list never
    expired; a list from another ``fit_version`` (a new judge) now starts clean."""
    (tmp_path / "en.rejected.json").write_text(json.dumps({"refs": ["1"], "sha256": [], "fit_version": 2,
                                                           "withheld": 5, "at": time.time()}))
    _hear(monkeypatch, HEARD)
    bodies = [_srt(ELSEWHERE), _srt(_cues(5, 2600))]  # two other episodes
    for n, (ref, body) in enumerate(zip(("9", "10"), bodies, strict=True), 1):
        srt = tmp_path / "en.srt"
        srt.write_bytes(body)
        subsync.record_path(srt).write_text(json.dumps({"status": "unverified", "exact": False, "ref": ref}))
        assert subsync.align(tmp_path / "film.mkv", srt, {"fps": FPS, "audio": [{"language": "eng"}]})["status"] == "wrong"
        _withheld(tmp_path, body, sorted(["9", "10"][:n]), n)
    assert all((tmp_path / f"en.wrong.{hashlib.sha256(b).hexdigest()[:8]}.srt").read_bytes() == b for b in bodies)
    assert subfinder.fetched(tmp_path / "film.mkv") == []


@pytest.mark.parametrize("withheld, days, fetches", [(2, 0, True), (3, 0, False), (3, 8, True)])
def test_withhold_and_refill_stop_after_two_replacements(authed: TestClient, tmp_path: Path, withheld, days, fetches):
    """The desk's round 1: withhold, refill, withhold could spend a download every sweep. At most REFILLS
    replacements, then the language rests for REST (no download, "none fits") before Find tries again."""
    at = time.time() - days * 86400
    db, video, provider = _finder(tmp_path, authed, {"refs": [], "sha256": [], "withheld": withheld, "at": at})
    if fetches:
        assert asyncio.run(subfinder.find(db, provider, video, _wanted())) == ["en"]
        assert [f.ref for f in provider.downloads] == ["wrong"]
        return
    with pytest.raises(subfinder.NothingFound) as caught:
        asyncio.run(subfinder.find(db, provider, video, _wanted()))
    assert caught.value.fitting and provider.downloads == []
