"""#900 follow-up (the desk's Round 1, the reviewer's S-a and the lead): the onset fit's own low-priority thread, a
fit that heard only part of the soundtrack, and a subtitle someone put back with "Use the earlier subtitle".

See docs/PLAY-NOW.md (Day 41, "#900 follow-up") and docs/SUBTITLE-LIVE-FIT.md ("A fit has its own thread").
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from app import jobs, subfinder, subsync
from tests.test_d30_subs_r3 import FPS, _cues, _speech, _srt
from tests.test_d41_subs_onset import ELSEWHERE, HEARD, _hear
from tests.test_subtitle_recheck import EXACT, OLD, RAW, SPOKEN, library  # noqa: F401 - the recheck fixture
from tests.test_subtitle_warm import _indicator_read_untimed, drain, probe, show, status  # noqa: F401 - fixtures

FIT_NICE = 19  # jobs.FIT_NICE; a literal so the test reads the same on a base without it
FACTS = {"fps": FPS, "audio": [{"language": "eng"}]}
WRONG = _srt(ELSEWHERE)  # another episode's lines: the onset fit calls it "wrong"
linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="a thread's own nice value is Linux's")


def _nice(stat: str) -> int:
    """The nice value in a /proc/<pid>/stat line (field 19)."""
    return int(stat.rsplit(")", 1)[1].split()[16])


def _where() -> tuple[str, int, int]:
    """This thread's name and nice value, and the nice value of a decoder it starts (as ``subsync.speech`` does)."""
    child = subprocess.run([sys.executable, "-c", "print(open('/proc/self/stat').read())"],  # noqa: S603
                           capture_output=True, text=True, check=True).stdout
    return threading.current_thread().name, os.getpriority(os.PRIO_PROCESS, 0), _nice(child)


@pytest.fixture
def fresh_fit():
    """A fit thread made in this test, ended after it (``jobs.close_fit``, as the app's lifespan does)."""
    assert asyncio.run(jobs.close_fit()) is True
    yield
    assert asyncio.run(jobs.close_fit()) is True


@linux
def test_the_fit_thread_and_its_decoder_run_at_the_lowest_priority_and_nothing_else_does(fresh_fit):
    """The desk's should-fix and the lead: the fit decodes a film's audio for minutes, so its own thread (and the
    ffmpeg it starts) yields the CPU to playback transcodes and requests. On Linux ``os.nice`` lowers only the calling
    thread, so the event loop, the job threads and the probe threads keep theirs. Fail-before (run at nice 10): the
    fit thread and its decoder ran at 10, the app's own priority. Skipped in a lane already at nice 19."""
    before = os.getpriority(os.PRIO_PROCESS, 0)
    if before >= FIT_NICE:  # a niced test lane: nothing is left to lower, so this would pass on any base
        pytest.skip(f"the test process already runs at nice {before}")

    async def go() -> tuple[tuple[str, int, int], ...]:
        return await jobs.fit(_where), await jobs.run(_where), await jobs.probe(_where), await jobs.fit(_where)

    fit, job, probed, again = asyncio.run(go())
    lowest = max(before, FIT_NICE)
    assert fit[0].startswith("clearstream-fit") and fit[1:] == (lowest, lowest), fit
    assert again == fit  # the same single thread, still lowered
    assert job[0].startswith("clearstream-job") and job[1:] == (before, before), job
    assert probed[0].startswith("clearstream-probe") and probed[1:] == (before, before), probed
    assert os.getpriority(os.PRIO_PROCESS, 0) == before


def test_the_idle_recheck_reads_the_soundtrack_on_the_fit_thread(library, monkeypatch, fresh_fit):  # noqa: F811
    """The day-41 recheck refits a day-30 fit from its original: a full soundtrack read, so it runs on the fit's
    own niced thread, not a job thread Roku previews, warm-ups and credits share. Fail-before: "clearstream-job"."""
    monkeypatch.setattr(subsync, "ONSET", True, raising=False)
    monitor, add, _calls = library
    srt = add(OLD | {"fit_version": 2})
    srt.with_suffix(".orig.srt").write_bytes(RAW)
    srt.write_bytes(subsync.shifted(RAW, 1, 2.3))
    threads: list[str] = []

    def speech(path, audio, stop=None, hold=None):
        threads.append(threading.current_thread().name)
        return subsync._bits(SPOKEN), 1.0

    monkeypatch.setattr(subsync, "speech", speech)
    assert asyncio.run(monitor.recheck_pass()) == 1 and srt.read_bytes() == _srt(SPOKEN)
    assert len(threads) == 1 and threads[0].startswith("clearstream-fit"), threads


def test_the_warm_verify_reads_the_soundtrack_on_the_fit_thread(authed, show, monkeypatch):  # noqa: F811
    """The next episode's warm verify (``subtitle_warm``) is the same full read, on the same thread.
    Fail-before: "clearstream-job"."""
    state, first, _second, path = show
    probe(monkeypatch)
    srt = subfinder.folder(path) / "en.srt"
    subfinder._keep(srt, RAW, path.stat().st_size, EXACT)
    monkeypatch.setattr(subsync, "probe", lambda p: {"audio": [{"language": "eng"}]})
    threads: list[str] = []

    def speech(p, audio, stop):
        threads.append(threading.current_thread().name)
        return subsync._bits(SPOKEN), 0

    monkeypatch.setattr(subsync, "speech", speech)
    status(authed, first)
    drain(authed, state)
    assert srt.read_bytes() != RAW and srt.with_suffix(".orig.srt").read_bytes() == RAW  # it fitted
    assert len(threads) == 1 and threads[0].startswith("clearstream-fit"), threads


@pytest.mark.parametrize("shift", [0.0, 1.4])
@pytest.mark.parametrize("heard", [0.8, 0.5, 0.3, 0.1])
def test_a_correct_subtitle_survives_a_decode_that_stopped_early(tmp_path, monkeypatch, heard, shift):
    """The desk's should-fix: a decode cut short (a damaged file, a read stopped part way) hears speech only in the
    first part of the film. The right subtitle must never be called "wrong" and withheld for that: here it still
    fits (and is moved by its true offset) with as little as a tenth of the soundtrack heard. Measured 12-24 on
    seeds 77, 5 and 11: "supported" down to 0.1, "silent" (left as found) at 0.05, never "wrong". It passes on #910
    too: it keeps that so."""
    monkeypatch.setattr(subsync, "ONSET", True, raising=False)
    film = _cues(77, 2600)
    cut = film[-1][1] * heard
    steps = _speech([c for c in film if c[1] <= cut], seed=1) & ((1 << int(cut / subsync.RES)) - 1)
    _hear(monkeypatch, steps)
    srt = tmp_path / "en.srt"
    srt.write_bytes(_srt([(s - shift, e - shift) for s, e in film]))
    subsync.record_path(srt).write_text(json.dumps({"status": "unverified", "exact": False, "ref": "41"}))
    kept = subsync.align(tmp_path / "film.mkv", srt, FACTS)
    assert kept["status"] == "aligned", kept
    assert srt.exists() and subsync.rejected(srt)["withheld"] == 0
    assert kept["a"] == pytest.approx(1.0) and kept["b"] == pytest.approx(shift, abs=subsync.RES)


EARLIER = {
    "found": {"status": "unverified", "exact": False, "ref": "one"},  # a Find never fitted (needs_fit)
    "unverified": {"status": "unverified", "fitted_at": 1, "fit_version": 3, "exact": False, "ref": "one"},
    "day30-fit": OLD | {"fit_version": 2, "ref": "one"},  # refitted from its original with the onset fit on
    "exact": {"status": "exact", "exact": True, "fps": FPS, "ref": "one"},
}


_JUDGED: dict = {}  # one real onset fit per (cues, soundtrack, fps), shared by the four cases below


def _fit_once(monkeypatch) -> None:
    """The real ``subsync.judged``, run once per input: every sweep below reads the same track against the same
    soundtrack, so a repeat read gets the same verdict without the fit's CPU time again (CI's per-test time limit)."""
    real = subsync.judged

    def judged(spans, speech, fps, stop=None):
        key = (repr(spans), speech, fps)
        if key not in _JUDGED:
            _JUDGED[key] = real(spans, speech, fps, stop)
        return copy.deepcopy(_JUDGED[key])

    monkeypatch.setattr(subsync, "judged", judged)


@pytest.mark.parametrize("earlier", list(EARLIER))
def test_a_subtitle_put_back_with_undo_stays_through_later_sweeps(library, monkeypatch, earlier):  # noqa: F811
    """The reviewer's S-a: someone pressed "Use the earlier subtitle" and got back one the onset fit judges a poor
    match. It is their choice, so it stays, through the idle recheck and the fit sweep, however many times they run:
    at most "unverified", never withheld. Fail-before: the next sweep refitted it, called it "wrong" and withheld it,
    and quietly went back to the subtitle the person had just undone."""
    monkeypatch.setattr(subsync, "ONSET", True, raising=False)
    monitor, add, _calls = library
    srt = add({"status": "aligned", "a": 1.0, "b": 0.0, "fitted_at": time.time(), "fit_version": 3,
               "exact": False, "ref": "two", "tried": ["one", "two"]})
    prev = subsync.previous(srt)
    body = WRONG
    if earlier == "day30-fit":
        body = subsync.shifted(WRONG, 1, 2.3)
        prev.with_name(f"{prev.stem}.orig.srt").write_bytes(WRONG)
    prev.write_bytes(body)
    subsync.record_path(prev).write_text(json.dumps(EARLIER[earlier]))

    restored = subsync.undo(srt)
    assert srt.read_bytes() == body and restored["ref"] == "one"
    calls: list[Path] = []
    _hear(monkeypatch, HEARD, calls)
    _fit_once(monkeypatch)
    for _ in range(3):
        asyncio.run(monitor.recheck_pass())
        asyncio.run(monitor.fit_pass())
        assert srt.exists() and srt.read_bytes() == body
        assert subsync.record(srt)["status"] != "wrong" and subsync.rejected(srt)["withheld"] == 0
    assert calls  # the soundtrack was read: the check ran and kept it
    assert restored.get("chosen_at") and subsync.record(srt)["ref"] == "one"
    assert subsync.record(srt)["chosen_at"] == restored["chosen_at"]
    assert not subsync.needs_fit(srt)  # settled: later sweeps leave it alone
