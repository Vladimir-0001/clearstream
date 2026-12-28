"""Bug #51: an unsure recheck never relabels a fit it already confirmed as doubtful (``_stood``); a fresh fit that
disagrees still does."""
import asyncio
import json

import pytest

from app import subsync
from tests.test_d30_subs_r3 import _speech
from tests.test_subtitle_recheck import EXACT, library  # noqa: F401 - the recheck fixture


def test_an_unsure_recheck_never_relabels_a_confirmed_fit_as_doubtful(library, monkeypatch) -> None:  # noqa: F811
    from app import subtitles

    monitor, add, calls = library
    srt = add(EXACT)
    state = monitor.state
    path = state.settings.media_roots[0] / "1.mkv"

    def warned() -> bool:
        track, = subtitles.tracks(path, stored=[], stamp=(5, path.stat().st_mtime), db=state.db, media_id=1)
        return bool(track["timing_unverified"])

    assert asyncio.run(monitor.recheck_pass()) == 1 and not warned()
    fitted = srt.read_bytes()
    # Only the record changes (a metadata note); the next check hears nothing it can use.
    record = subsync.record_path(srt)
    record.write_text(json.dumps(subsync.record(srt) | {"note": 1}))
    monkeypatch.setattr(subsync, "speech", lambda path, audio, stop=None, hold=None: (calls.append(path), (0, 1.0))[1])
    assert asyncio.run(monitor.recheck_pass()) == 0
    assert len(calls) == 2 and srt.read_bytes() == fitted
    assert not warned()


def test_a_fresh_fit_that_disagrees_still_downgrades_a_confirmed_fit(library, monkeypatch) -> None:  # noqa: F811
    """Only abstention keeps an earlier confirmation (``_stood``); a fresh fit that differs is a real doubt."""
    from app import subtitles
    from tests.test_subtitle_recheck import SOURCE

    monitor, add, calls = library
    srt = add(EXACT)
    state = monitor.state
    path = state.settings.media_roots[0] / "1.mkv"

    def warned() -> bool:
        track, = subtitles.tracks(path, stored=[], stamp=(5, path.stat().st_mtime), db=state.db, media_id=1)
        return bool(track["timing_unverified"])

    assert asyncio.run(monitor.recheck_pass()) == 1 and not warned()
    fitted = srt.read_bytes()
    record = subsync.record_path(srt)
    record.write_text(json.dumps(subsync.record(srt) | {"note": 1}))
    late = [(s + 5, e + 5) for s, e in SOURCE]  # the soundtrack now says 5 s everywhere: not the installed fit
    monkeypatch.setattr(subsync, "speech", lambda path, audio, stop=None, hold=None: (calls.append(path),
                                                                                      (_speech(late), 1.0))[1])
    assert asyncio.run(monitor.recheck_pass()) == 0
    assert len(calls) == 2 and srt.read_bytes() == fitted
    assert warned()



@pytest.mark.parametrize("undo", [False, True], ids=["fit", "undo"])
def test_a_speech_check_that_disagrees_still_downgrades_a_confirmed_fit(library, monkeypatch, undo) -> None:  # noqa: F811
    """Day 41: the speech check saying the words belong elsewhere ("wrong") on a fit it may not withdraw (verify-only)
    is a real doubt, not abstention: ``_stood`` never keeps that fit confirmed, and the file stays in place. #853 R2
    (M1): the same for a subtitle put back with Undo ("chosen_at"), which align itself never calls "wrong"."""
    from app import subtitles
    from tests.test_d30_subs_r3 import FPS, _srt
    from tests.test_d41_subs_onset import ELSEWHERE, HEARD

    monkeypatch.setattr(subsync, "ONSET", True, raising=False)
    monitor, add, calls = library
    srt = add({"status": "aligned", "fit_version": 3, "a": 1, "b": 0, "fitted_at": 1, "exact": False, "fps": FPS}
              | ({"chosen_at": 1} if undo else {}))
    body = _srt(ELSEWHERE)
    srt.write_bytes(body)
    state = monitor.state
    path = state.settings.media_roots[0] / "1.mkv"

    def warned() -> bool:
        track, = subtitles.tracks(path, stored=[], stamp=(5, path.stat().st_mtime), db=state.db, media_id=1)
        return bool(track["timing_unverified"])

    def hear(steps):
        monkeypatch.setattr(subsync, "speech", lambda path, audio, stop=None, hold=None: (calls.append(path),
                                                                                        (steps, 1.0))[1])

    hear(_speech(ELSEWHERE))
    assert asyncio.run(monitor.recheck_pass()) == 0 and not warned()  # confirmed as it stands
    record = subsync.record_path(srt)
    record.write_text(json.dumps(subsync.record(srt) | {"note": 1}))
    hear(HEARD)  # now the soundtrack is another episode's
    assert asyncio.run(monitor.recheck_pass()) == 0
    assert len(calls) == 2 and srt.read_bytes() == body  # never withdrawn on a second look
    assert warned()
