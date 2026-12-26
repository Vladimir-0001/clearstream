"""Fetched subtitles from an edit missing a break in the middle of the episode."""

import asyncio
import json
import random
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import health, subfinder, subsync, subtitles
from app.routers import media
from tests.test_d29_subs_p0 import Provider, _films
from tests.test_d30_subs_r3 import FPS, _cues, _speech, _srt
from tests.test_d38_get_subtitles import _serve_sidecars


@pytest.mark.parametrize("first,second", [(1.0, 2.4), (0.0, 1.3)])
def test_a_release_cut_is_not_gradual_drift(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: float, second: float) -> None:
    source = _cues(12, 1400)
    spoken = [(s + delay, e + delay) for s, e in source for delay in [first if s < 780 else second]]
    monkeypatch.setattr(subsync, "speech", lambda *args: (_speech(spoken, noise=0), 1.0))
    srt = tmp_path / "en.srt"
    srt.write_bytes(_srt(source))
    subsync.align(tmp_path / "film.mkv", srt, {"fps": FPS, "audio": [{"language": "eng"}]})
    result = subsync.cues(srt.read_bytes())
    assert len(result) == len(source)
    assert max(abs(s - t) for (s, _), (t, _) in zip(result, spoken, strict=True)) < 0.21
    assert (tmp_path / "en.orig.srt").read_bytes() == _srt(source)
    assert not subsync.needs_fit(srt)


@pytest.mark.parametrize("status", ["unverified", "aligned"])
def test_old_failed_and_stretched_tracks_get_one_retry_from_the_original(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    source = _cues(12, 1400)
    body = _srt(source)
    srt = tmp_path / "en.srt"
    srt.write_bytes(body)
    if status == "aligned":
        (tmp_path / "en.orig.srt").write_bytes(body)
        srt.write_bytes(subsync.shifted(body, 1.001333, 0.601))
    subsync.record_path(srt).write_text(json.dumps({"status": status, "a": 1.001333, "fitted_at": 1}))
    assert subsync.needs_fit(srt)
    spoken = [(s + d, e + d) for s, e in source for d in [1 if s < 780 else 2.4]]
    monkeypatch.setattr(subsync, "speech", lambda *args: (_speech(spoken, noise=0), 1.0))
    subsync.align(tmp_path / "film.mkv", srt, {"fps": FPS, "audio": [{"language": "eng"}]})
    assert not subsync.needs_fit(srt)
    assert subsync.cues(srt.read_bytes()) == subsync.cues(_srt(spoken))


def test_found_track_cannot_be_reused_for_an_hour_after_the_sweep(
        authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, Provider())
    served = _serve_sidecars(monkeypatch)
    monkeypatch.setattr(media, "_schedule_find_ahead", lambda *args: None)
    movie = ids["Film.mkv"]
    path, _ = media._resolve(state, movie)
    where = subfinder.folder(path)
    where.mkdir(parents=True)
    (where / "en.srt").write_bytes(_srt([(1, 2)]))
    for query in ("", "?at=123"):
        answer = authed.get(f"/api/media/{movie}/subtitles/fen.vtt{query}")
        assert answer.status_code == 200
        assert answer.headers["cache-control"] == "no-store"
    assert served == ["fen", "fen"]


def test_dense_episode_recovers_a_rejected_global_fit() -> None:
    """Short gaps and missed speech make the single shift lose to the 1.5x margin on 80816."""
    rng = random.Random(8)  # noqa: S311 - synthetic timing
    spans, spoken = [], []
    start = 2.0
    for i in range(600):
        delay = 1.0 if i < 350 else 2.4
        end = start + rng.uniform(0.8, 3.1)
        spans.append((start, end))
        if rng.random() < 0.6:
            spoken.append((start + delay + rng.uniform(0, 0.2), end + delay - rng.uniform(0, 0.4)))
        start = end + 0.08 + (1.2 if i == 349 else 0)
    steps = subsync._bits(spoken)
    found = subsync.fit(spans, steps, FPS)
    assert found is not None
    assert found.cut == spans[350][0]
    assert (found.b, found.after) == pytest.approx((1.0, 2.4))
    single, _ = subsync._scan(steps, subsync._bits(spans), int(subsync.MAX_SHIFT / subsync.RES))
    assert single < 1.5 * found.runner_up <= found.lift


def test_real_frame_rate_drift_is_not_a_cut() -> None:
    spans = _cues(13, 2200)
    spoken = [(s * 1.001 + 1, e * 1.001 + 1) for s, e in spans]
    found = subsync.fit(spans, _speech(spoken), FPS)
    assert found is not None
    assert abs(found.a - 1.001) < 0.0003


def test_no_second_read_for_exact_or_failed_files_and_no_loss_of_an_old_fit(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    srt = tmp_path / "en.srt"
    source = _srt(_cues(1, 1300))
    prior = subsync.shifted(source, 1.001, 0.5)
    srt.write_bytes(prior)
    (tmp_path / "en.orig.srt").write_bytes(source)
    record = subsync.record_path(srt)
    for fields in ({"exact": True}, {"status": "unverified", "why": "CheckFailed", "fitted_at": 1},
                   {"status": "aligned", "a": 1.043, "fitted_at": 1}):
        record.write_text(json.dumps(fields))
        assert not subsync.needs_fit(srt)
    record.write_text(json.dumps({"status": "aligned", "a": 1.001, "fitted_at": 1}))
    monkeypatch.setattr(subsync, "speech", lambda *args: (0, 1.0))
    subsync.align(tmp_path / "film.mkv", srt, {"fps": FPS, "audio": [{"language": "eng"}]})
    assert srt.read_bytes() == prior and subsync.record(srt)["status"] == "aligned"
    assert not subsync.needs_fit(srt)


FACTS = {"fps": FPS, "audio": [{"language": "eng"}]}


def test_preserve_unsampled_gradual_drift(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spans = _cues(12, 3600)
    spoken = [(s * 1.0005 + 1, e * 1.0005 + 1) for s, e in spans]
    steps = _speech(spoken, noise=0)
    monkeypatch.setattr(subsync, "speech", lambda *args: (steps, 1.0))
    srt = tmp_path / "en.srt"
    original = _srt(spans)
    # The previous fitter's refined line, between two discrete frame rates.
    prior = subsync.shifted(original, 1.000519, 0.968)
    (tmp_path / "en.orig.srt").write_bytes(original)
    srt.write_bytes(prior)
    subsync.record_path(srt).write_text(json.dumps({"status": "aligned", "a": 1.000519, "b": 0.968, "fitted_at": 1}))
    subsync.align(tmp_path / "film.mkv", srt, FACTS)
    result = subsync.cues(srt.read_bytes())
    errors = [abs(s - t) for (s, _), (t, _) in zip(result, spoken, strict=True)]
    assert max(errors) < 0.04, (max(errors), sum(x > 0.3 for x in errors))
    assert srt.read_bytes() == prior
    # Fresh finds also need to compare against the continuous line.
    found = subsync.fit(spans, steps, FPS)
    assert found is not None and abs(found.a - 1.0005) < 0.0001


@pytest.mark.parametrize("seed,real", [(11, 0), (32, 5)])
def test_music_cannot_shift_a_quiet_third(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int, real: int) -> None:
    spans = _cues(12, 1400)
    voice = spans[:len(spans) * 2 // 3]
    rng = random.Random(seed)  # noqa: S311 - synthetic music
    music = [(t, t + rng.uniform(0.5, 3)) for t in (rng.uniform(voice[-1][1], spans[-1][1]) for _ in range(75))]
    steps = subsync._bits(voice + music + rng.sample(spans[len(voice):], real))
    monkeypatch.setattr(subsync, "speech", lambda *args: (steps, 1.0))
    srt = tmp_path / "en.srt"
    srt.write_bytes(_srt(spans))
    kept = subsync.align(tmp_path / "film.mkv", srt, FACTS)
    shifted = [round(s - t, 3) for (s, _), (t, _) in zip(subsync.cues(srt.read_bytes()), spans, strict=True)]
    assert not any(shifted), (sum(bool(x) for x in shifted), shifted[-1], kept)
    assert srt.read_bytes() == _srt(spans)


@pytest.mark.parametrize("fault", ["partial", "legacy", "backup", "live", "record"])
def test_interrupted_publication_preserves_all_cues(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    spans = _cues(12, 1400)
    spoken = [(s + d, e + d) for s, e in spans for d in [1 if s < 780 else 2.4]]
    monkeypatch.setattr(subsync, "speech", lambda *args: (_speech(spoken, noise=0), 1.0))
    srt = tmp_path / "en.srt"
    original = tmp_path / "en.orig.srt"
    path = tmp_path / "film.mkv"
    srt.write_bytes(_srt(spans))
    subsync.record_path(srt).write_text(json.dumps({"status": "unverified", "fitted_at": 1}))
    write, replace = Path.write_bytes, Path.replace

    def interrupt_write(file, data):
        if file.name.startswith("en.orig.") and fault == "partial":
            write(file, _srt(spans[:80]))
            raise OSError("interrupted")
        return write(file, data)

    def interrupt_replace(file, target):
        if target == {"backup": original, "live": srt, "record": subsync.record_path(srt)}.get(fault):
            raise OSError("interrupted")
        return replace(file, target)

    if fault == "legacy":
        original.write_bytes(_srt(spans[:80]))
    else:
        with monkeypatch.context() as patch:
            patch.setattr(Path, "write_bytes", interrupt_write)
            patch.setattr(Path, "replace", interrupt_replace)
            with pytest.raises(OSError, match="interrupted"):
                subsync.align(path, srt, FACTS)
        assert len(subsync.cues(srt.read_bytes())) == len(spans)
    subsync.align(path, srt, FACTS)
    assert len(subsync.cues(srt.read_bytes())) == len(spans)
    assert srt.read_bytes() == _srt(spoken) and original.read_bytes() == _srt(spans)
    assert not subsync.needs_fit(srt)


@pytest.mark.parametrize("failure", ["record", "soundtrack", "read"])
def test_sweep_migration_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    srt = tmp_path / "en.srt"
    srt.write_bytes(_srt(_cues(12, 1400)))
    (tmp_path / "en.orig.srt").write_bytes(srt.read_bytes())
    subsync.record_path(srt).write_text(json.dumps({"status": "aligned", "a": 1.001, "fitted_at": 1}))
    monkeypatch.setattr(health, "fit_candidates", lambda state: [(1, srt)] if subsync.needs_fit(srt) else [])
    monkeypatch.setattr(health, "busy", lambda state: None)
    monkeypatch.setattr(health, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(media, "_resolve", lambda state, media_id, *, poster=False, scan=False: (tmp_path / "film.mkv", {}))
    monkeypatch.setattr(subsync, "probe", lambda path: {"audio": []} if failure == "soundtrack" else FACTS)
    calls = []

    def read(*args):
        calls.append(1)
        if failure == "read":
            raise health.CheckFailed("failed")
        return 0, 1.0

    monkeypatch.setattr(subsync, "speech", read)
    monitor = health.HealthMonitor(object())
    replace = Path.replace

    def fail_record(file, target):
        if file.name == "en.sync.part":
            raise OSError("interrupted")
        return replace(file, target)

    with monkeypatch.context() as patch:
        if failure == "record":
            patch.setattr(Path, "replace", fail_record)
        asyncio.run(monitor.fit_pass())
        asyncio.run(monitor.fit_pass())
    assert len(calls) == (0 if failure == "soundtrack" else 1)
    assert subsync.record(srt)["status"] == "aligned"
    if failure == "record":
        assert asyncio.run(monitor.fit_pass()) == 0
        assert monitor._fit_retry[srt][0] > health.time.monotonic()
        monitor._fit_retry[srt] = (0, monitor._fit_retry[srt][1])
        assert asyncio.run(monitor.fit_pass()) == 1
        assert asyncio.run(monitor.fit_pass()) == 0
    else:
        assert subsync.record(srt).get("migration_error")


def test_cut_must_beat_refined_and_saved_timings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Isolate the comparison from the independent window checks by injecting r1's proposal.
    spans = _cues(12, 3600)
    spoken = [(s * 1.0005 + 1, e * 1.0005 + 1) for s, e in spans]
    steps = _speech(spoken, noise=0)
    proposal = subsync.Fit(1, 1.3, 0.5, 0.03, 4, 1755.577, 2.5)
    monkeypatch.setattr(subsync, "_cut_fit", lambda *args: proposal)
    line = subsync.fit(spans, steps, FPS)
    assert line is not None and line.cut is None and abs(line.a - 1.0005) < 0.0001

    # A strong cut can still be worse than the actual playable file. Its saved record is rounded.
    spans = _cues(12, 1400)
    spoken = [(s + d, e + d) for s, e in spans for d in [1 if s < 780 else 2.4]]
    steps = _speech(spoken, noise=0)
    proposal = subsync.Fit(1, 1.1, 0.5, 0.03, 4, 780, 2.5)
    assert subsync.fit(spans, steps, FPS) == proposal
    srt = tmp_path / "en.srt"
    srt.write_bytes(_srt(spoken))
    (tmp_path / "en.orig.srt").write_bytes(_srt(spans))
    subsync.record_path(srt).write_text(json.dumps({"status": "aligned", "a": 1.001, "fitted_at": 1}))
    monkeypatch.setattr(subsync, "speech", lambda *args: (steps, 1.0))
    subsync.align(tmp_path / "film.mkv", srt, FACTS)
    assert srt.read_bytes() == _srt(spoken)
    assert not subsync.needs_fit(srt)


@pytest.mark.parametrize("index", [55, 129])
def test_outside_cut_is_not_forced_to_the_edge(index: int) -> None:
    spans = _cues(12, 1400)
    spoken = [(s + d, e + d) for i, (s, e) in enumerate(spans) for d in [1 if i < index else 2.4]]
    found = subsync.fit(spans, subsync._bits(spoken), FPS)
    assert found is not None and found.cut == spans[index][0]


def test_backwards_cut_and_silence() -> None:
    spans = _cues(12, 1400)
    index = next(i for i in range(85, 100) if spans[i][0] - spans[i - 1][1] > 2)
    spoken = [(s + d, e + d) for i, (s, e) in enumerate(spans) for d in [2.4 if i < index else 1]]
    found = subsync.fit(spans, subsync._bits(spoken), FPS)
    assert found is not None and found.cut == spans[index][0]
    assert subsync._retime(_srt(spans), found) == _srt(spoken)
    for tail in ([], spans[-5:]):
        quiet = subsync.fit(spans, subsync._bits(spans[:120] + tail), FPS)
        assert quiet is None or quiet.cut is None


def test_idle_retry_keeps_off(authed: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state, ids = _films(authed, media_root, {"Film.mkv": 1}, monkeypatch, Provider())
    movie = ids["Film.mkv"]
    path, _ = media._resolve(state, movie)
    where = subfinder.folder(path)
    where.mkdir(parents=True)
    srt = where / "en.srt"
    spans = _cues(12, 1400)
    spoken = [(s + d, e + d) for s, e in spans for d in [1 if s < 780 else 2.4]]
    srt.write_bytes(_srt(spans))
    subsync.record_path(srt).write_text(json.dumps({"status": "unverified", "fitted_at": 1}))
    monkeypatch.setattr(subsync, "probe", lambda path: FACTS)
    monkeypatch.setattr(subsync, "speech", lambda *args: (_speech(spoken, noise=0), 1.0))
    assert authed.put(f"/api/playback/{movie}/tracks", json={"subtitle": "off"}).status_code == 204
    monitor = health.HealthMonitor(state)
    assert asyncio.run(monitor.fit_pass()) == 1
    assert srt.read_bytes() == _srt(spoken)
    assert authed.get(f"/api/playback/{movie}").json()["tracks"]["subtitle"] == "off"
    assert asyncio.run(monitor.fit_pass()) == 0


@pytest.mark.parametrize("seed,ppm", [(12, 450), (12, -450), (19, -450), (12, 350), (12, -350)])
def test_drift_across_zero_competes_with_a_cut(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                              seed: int, ppm: int) -> None:
    spans = _cues(seed, 3600)
    drift = ppm / 1_000_000
    spoken = [(s * (1 + drift) - 1800 * drift, e * (1 + drift) - 1800 * drift) for s, e in spans]
    monkeypatch.setattr(subsync, "speech", lambda *args: (_speech(spoken, noise=0), 1.0))
    srt = tmp_path / "en.srt"
    srt.write_bytes(_srt(spans))
    kept = subsync.align(tmp_path / "film.mkv", srt, FACTS)
    errors = [abs(s - t) for (s, _), (t, _) in zip(subsync.cues(srt.read_bytes()), spoken, strict=True)]
    assert max(errors) < 0.1, (max(errors), sum(x > 0.3 for x in errors), kept.get("cut"))
    assert kept.get("cut") is None and kept["windows"] >= 3
    assert not subsync.needs_fit(srt)


def _marked_sweep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(subfinder, "_ROOT", tmp_path)
    folder = tmp_path / "movie"
    folder.mkdir()
    (folder / health.MEDIA_MARK).write_text("1")
    monkeypatch.setattr(health, "busy", lambda state: None)
    monkeypatch.setattr(health, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(media, "_resolve", lambda state, media_id, *, poster=False, scan=False: (tmp_path / "film.mkv", {}))
    monkeypatch.setattr(subsync, "probe", lambda path: FACTS)
    spans = _cues(12, 1400)
    spoken = [(s + d, e + d) for s, e in spans for d in [1 if s < 780 else 2.4]]
    calls = []

    def read(*args):
        calls.append(1)
        return _speech(spoken, noise=0), 1.0

    monkeypatch.setattr(subsync, "speech", read)
    srt = folder / "en.srt"
    srt.write_bytes(_srt(spans))
    return health.HealthMonitor(object()), srt, calls, _srt(spoken)


@pytest.mark.parametrize("transient", [True, False])
def test_unreadable_record_defers_only_its_track(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                 transient: bool) -> None:
    monitor, srt, calls, spoken = _marked_sweep(tmp_path, monkeypatch)
    source = srt.read_bytes()
    other = srt.with_name("es.srt")
    other.write_bytes(source)  # a genuinely missing record is eligible
    path = subsync.record_path(srt)
    saved = {"exact": True, "status": "exact"} if transient else {"status": "unverified", "fitted_at": 1}
    path.write_text(json.dumps(saved))
    original = Path.read_text
    attempts = []

    def unreadable(file, *args, **kwargs):
        if file == path and (not transient or not attempts):
            attempts.append(1)
            raise OSError("record temporarily unavailable")
        return original(file, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", unreadable)
        for _ in range(3):
            asyncio.run(monitor.fit_pass())
    assert len(calls) == 1 and other.read_bytes() == spoken
    assert len(attempts) == 1 and monitor._fit_retry[srt][0] > health.time.monotonic()
    assert srt.read_bytes() == source and subsync.record(srt) == saved
    monitor._fit_retry[srt] = (0, monitor._fit_retry[srt][1])
    assert asyncio.run(monitor.fit_pass()) == (0 if transient else 1)
    assert srt.read_bytes() == (source if transient else spoken)


@pytest.mark.parametrize("fields", [{"exact": True, "status": "exact"},
                                    {"fit_version": 2, "status": "aligned", "fitted_at": 1}])
def test_recheck_eligibility_before_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fields: dict) -> None:
    _, srt, calls, _ = _marked_sweep(tmp_path, monkeypatch)
    assert subsync.needs_fit(srt)
    subsync.record_path(srt).write_text(json.dumps(fields))
    subsync.align(tmp_path / "film.mkv", srt, FACTS)
    assert not calls
    assert subsync.record(srt) == fields


def test_retry_finalizes_matching_cut_after_aligned_migration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monitor, srt, calls, spoken = _marked_sweep(tmp_path, monkeypatch)
    original = srt.read_bytes()
    srt.with_name("en.orig.srt").write_bytes(original)
    srt.write_bytes(subsync.shifted(original, 1.001333, 0.601))
    old = {"status": "aligned", "a": 1.001333, "b": 0.601, "fitted_at": 1}
    subsync.record_path(srt).write_text(json.dumps(old))
    replace = Path.replace

    def interrupt(file, target):
        if target == subsync.record_path(srt):
            raise OSError("interrupted after live rename")
        return replace(file, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", interrupt)
        assert asyncio.run(monitor.fit_pass()) == 0
    assert srt.read_bytes() == spoken and json.loads(subsync.record_path(srt).read_text()) == old
    assert subsync.record(srt)["cut"] == 780.501  # matching staged metadata is already readable
    monkeypatch.setattr(subsync, "speech", lambda *args: pytest.fail("recovery must not read audio"))
    inode = srt.stat().st_ino
    assert asyncio.run(monitor.fit_pass()) == 0
    monitor._fit_retry[srt] = (0, monitor._fit_retry[srt][1])
    assert asyncio.run(monitor.fit_pass()) == 1
    kept = subsync.record(srt)
    assert (kept["a"], kept["b"], kept.get("cut"), kept.get("after")) == (1, 1, 780.501, 2.4)
    assert kept["fit_version"] == subsync.version() and kept["status"] == "aligned"
    assert srt.read_bytes() == spoken and srt.stat().st_ino == inode
    assert asyncio.run(monitor.fit_pass()) == 0 and len(calls) == 1


@pytest.mark.parametrize("text", ["{", "[]"])
def test_bad_record_leaves_the_track_available_but_blocks_analysis(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monitor, srt, calls, _ = _marked_sweep(tmp_path, monkeypatch)
    path = subsync.record_path(srt)
    path.write_text(text)
    monkeypatch.setattr(subfinder, "fetched", lambda movie: [srt])
    assert [t["id"] for t in subtitles.tracks(tmp_path / "film.mkv")] == ["fen"]
    assert asyncio.run(monitor.fit_pass()) == 0
    assert srt in monitor._fit_retry and not calls
    assert path.read_text() == text


@pytest.mark.parametrize("saved,fps", [(False, FPS), (True, FPS), (False, 25)])
def test_short_drift_has_a_real_slope_competitor(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, saved: bool, fps: float) -> None:
    spans = [(round(s / 2, 3), round(e / 2, 3)) for s, e in _cues(1, 1200)]
    spoken = [(s * 1.0022 - 0.66, e * 1.0022 - 0.66) for s, e in spans]
    srt = tmp_path / "en.srt"
    body = _srt(spans)
    if saved:
        (tmp_path / "en.orig.srt").write_bytes(body)
        srt.write_bytes(subsync.shifted(body, 1.001, -0.3))
        subsync.record_path(srt).write_text(json.dumps({"status": "aligned", "a": 1.001, "b": -0.3, "fitted_at": 1}))
    else:
        srt.write_bytes(body)
    monkeypatch.setattr(subsync, "speech", lambda *args: (_speech(spoken, noise=0), 1.0))
    kept = subsync.align(tmp_path / "film.mkv", srt, {**FACTS, "fps": fps})
    errors = [abs(s - t) for (s, _), (t, _) in zip(subsync.cues(srt.read_bytes()), spoken, strict=True)]
    assert kept.get("cut") is None, (max(errors), sum(x > 0.3 for x in errors), kept)
    assert max(errors) < 0.1


@pytest.mark.parametrize("scale,cut", [(2, 303.206), (4, 151.603)])
def test_same_short_track_with_a_real_edit(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scale: int, cut: float) -> None:
    # At 4x, music covers the preceding cue at both offsets. Its speech ends on the first clock.
    spans = [(round(s / scale, 3), round(e / scale, 3)) for s, e in _cues(1, 1200)]
    spoken = [(s, e) if s < 600 / scale else (s + 1.3, e + 1.3) for s, e in spans]
    monkeypatch.setattr(subsync, "speech", lambda *args: (_speech(spoken, noise=0), 1.0))
    srt = tmp_path / "en.srt"
    srt.write_bytes(_srt(spans))
    kept = subsync.align(tmp_path / "film.mkv", srt, FACTS)
    assert kept["cut"] == cut
    assert subsync.cues(srt.read_bytes()) == subsync.cues(_srt(spoken))


@pytest.mark.parametrize("facts", [None, {"status": "unverified", "exact": False}])
def test_new_find_does_not_inherit_storage_delay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, facts: dict | None) -> None:
    monitor, srt, calls, spoken = _marked_sweep(tmp_path, monkeypatch)
    original = srt.read_bytes()
    srt.write_bytes(b"old")
    subsync.record_path(srt).write_text("{")
    assert asyncio.run(monitor.fit_pass()) == 0
    assert asyncio.run(monitor.fit_pass()) == 0
    assert not calls
    subfinder._keep(srt, original, 123, facts)
    assert subsync.needs_fit(srt)
    assert asyncio.run(monitor.fit_pass()) == 1
    assert srt.read_bytes() == spoken
    assert asyncio.run(monitor.fit_pass()) == 0 and len(calls) == 1


def test_version_without_timestamp_never_refits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monitor, srt, calls, _ = _marked_sweep(tmp_path, monkeypatch)
    subsync.record_path(srt).write_text(json.dumps({"fit_version": 2, "status": "aligned"}))
    assert asyncio.run(monitor.fit_pass()) == 0
    assert not calls and not subsync.needs_fit(srt)


def _legacy_refine(spans: list[tuple[float, float]], speech: int, a0: float, k: int, lift: float, runner_up: float) -> subsync.Fit:
    b0 = k * subsync.RES
    end = max(e for _, e in spans) * a0 + b0
    points = []
    start = 0.0
    while start < end:
        part = [(s, e) for s, e in spans if start <= a0 * s + b0 < start + 600.0]
        if len(part) >= 15:
            w_lift, w_k = subsync._scan(speech, subsync._bits(part, a0, b0), int(5.0 / subsync.RES))
            if w_lift >= 0.02:
                points.append((start + 600.0 / 2, w_k * subsync.RES))
        start += 600.0 / 2
    slope, offset = 0.0, 0.0
    if len(points) >= 3:
        slopes = sorted((y2 - y1) / (x2 - x1) for i, (x1, y1) in enumerate(points) for x2, y2 in points[i + 1:])
        slope = slopes[len(slopes) // 2]
        offset = sorted(y - slope * x for x, y in points)[len(points) // 2]
    # film = (1 + slope) * (a0 * t + b0) + offset
    return subsync.Fit((1 + slope) * a0, (1 + slope) * b0 + offset, lift, runner_up, len(points))


def _legacy_track(body: bytes, steps: int) -> bytes:
    """Day 30 single-line baseline on this matrix, including the rate-1 in-time shortcut."""
    spans = subsync.cues(body)
    scans = {a: subsync._scan(steps, subsync._bits(spans, a), 1500) for a in subsync.ratios(FPS)}
    rate = max(scans, key=lambda a: scans[a][0])
    if scans[1.0][0] >= 0.9 * scans[rate][0]:
        rate = 1.0
    lift, shift = scans[rate]
    runner = max(v for a, (v, _) in scans.items() if abs(a / rate - 1) > 0.005)
    if lift < max(0.02, 1.5 * runner) or (rate == 1 and abs(shift) < 3):
        return body
    line = _legacy_refine(spans, steps, rate, shift, lift, runner)
    if abs(line.a - 1) < 0.0003 and abs(line.b) < 0.3:
        return body
    return subsync.shifted(body, line.a, line.b)


@pytest.mark.parametrize("seed", [12, 1])
@pytest.mark.parametrize("minutes", [5, 10, 22, 45, 60])
@pytest.mark.parametrize("ppm", [0, 450, -450, 1000, -1000, 2200, -2200])
@pytest.mark.parametrize("centred", [True, False])
@pytest.mark.parametrize("jump", [0, 1.3])
def test_drift_and_edit_matrix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                               minutes: int, ppm: int, centred: bool, jump: float, seed: int) -> None:
    _check_matrix(tmp_path, monkeypatch, minutes, ppm, centred, jump, seed)


def _check_matrix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minutes: int, ppm: int,
                  centred: bool, jump: float, seed: int, section: str | None = None) -> None:
    duration = minutes * 60
    # Repeat on the reviewer's denser short tracks, keeping the same cue count at 5 and 10 minutes.
    source_duration = max(1200, duration) if seed == 1 else duration
    scale = duration / source_duration
    spans = [(round(s * scale, 3), round(e * scale, 3)) for s, e in _cues(seed, source_duration)]
    drift = ppm / 1_000_000
    offset = -duration * drift / 2 if centred else 1.0
    spoken = [(s * (1 + drift) + b, e * (1 + drift) + b)
              for s, e in spans for b in [offset + (jump if s >= duration / 2 else 0)]]
    steps = _speech(spoken, noise=0)
    if section:
        start = ["head", "middle", "tail"].index(section) * duration / 3
        rng = random.Random(seed)  # noqa: S311 - additional music over dialogue in just one third
        music = [(t, t + rng.uniform(0.5, 3)) for t in (rng.uniform(start, start + duration / 3)
                                                        for _ in range(len(spans) // 12))]
        steps |= subsync._bits(music)
    monkeypatch.setattr(subsync, "speech", lambda *args: (steps, 1.0))
    body = _srt(spans)
    saved = _legacy_track(body, steps)
    srt = tmp_path / "en.srt"
    srt.write_bytes(body)
    kept = subsync.align(tmp_path / "film.mkv", srt, FACTS)
    expected = next(s for s, _ in spans if s >= duration / 2) if jump else None
    assert kept.get("cut") == expected, kept

    def errors(data: bytes) -> tuple[float, float, int]:
        err = [abs(s - t) for (s, _), (t, _) in zip(subsync.cues(data), spoken, strict=True)]
        return sum(err) / len(err), max(err), sum(x > 0.3 for x in err)

    before, after = errors(saved), errors(srt.read_bytes())
    assert all(a <= b + 0.000001 for a, b in zip(after, before, strict=True)), (before, after)
    assert after[1] < 0.21, after


MUSIC_SEEDS = [*range(12), 13, 17, 22, 32, 41, 51, 61, 71, 81, 91]


def _publish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spans, steps: int):
    srt = tmp_path / "en.srt"
    srt.write_bytes(_srt(spans))
    monkeypatch.setattr(subsync, "speech", lambda *args: (steps, 1.0))
    kept = subsync.align(tmp_path / "film.mkv", srt, FACTS)
    return kept, subsync.cues(srt.read_bytes())


@pytest.mark.parametrize("gap", [600, 1200])
@pytest.mark.parametrize("seed", MUSIC_SEEDS)
def test_separated_music(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gap: int, seed: int) -> None:
    _check_separated_music(tmp_path, monkeypatch, gap, seed)


def _check_separated_music(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gap: int, seed: int) -> None:
    src = _cues(12, 1400)[:60]
    voice = src[:40]
    spans = voice + [(round(s + gap, 3), round(e + gap, 3)) for s, e in src[40:]]
    rng = random.Random(seed)  # noqa: S311 - synthetic music
    music = [(t, t + rng.uniform(0.5, 3))
             for t in (rng.uniform(voice[-1][1] + gap, spans[-1][1]) for _ in range(24))]
    kept, result = _publish(tmp_path, monkeypatch, spans, subsync._bits(voice + music))
    assert result == spans, kept


@pytest.mark.parametrize("ppm", [-1000, 1000])
def test_separated_dialogue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ppm: int) -> None:
    src = _cues(12, 1400)[:60]
    spans = src[:40] + [(round(s + 1200, 3), round(e + 1200, 3)) for s, e in src[40:]]
    a = 1 + ppm / 1_000_000
    spoken = [(a * s, a * e) for s, e in spans]
    kept, result = _publish(tmp_path, monkeypatch, spans, subsync._bits(spoken))
    assert kept.get("cut") is None
    assert max(abs(s - t) for (s, _), (t, _) in zip(result, spoken, strict=True)) < 0.15


@pytest.mark.parametrize("seed,end", [(37, 1200), (12, 600), (12, 3600)])
@pytest.mark.parametrize("sign", [-1, 1])
def test_accumulated_correction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                seed: int, end: int, sign: int) -> None:
    spans = _cues(seed, end)
    rate, shift = 1 + sign * 0.00025, sign * 0.2
    spoken = [(rate * s + shift, rate * e + shift) for s, e in spans]
    kept, result = _publish(tmp_path, monkeypatch, spans, _speech(spoken, noise=0))
    errors = [abs(s - t) for (s, _), (t, _) in zip(result, spoken, strict=True)]
    assert max(errors) < 0.15, (max(errors), sum(x > 0.3 for x in errors), kept)


@pytest.mark.parametrize("stage", ["record", "speech", "check", "preserve", "in_time", "unverified"])
def test_find_during_analysis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str) -> None:
    monitor, srt, calls, expected = _marked_sweep(tmp_path, monkeypatch)
    newfile = srt.read_bytes()
    spans = _cues(37, 1200)
    srt.write_bytes(_srt(spans))
    facts = {"status": "unverified", "exact": False}

    def replace() -> None:
        subfinder._keep(srt, newfile, 123, facts)

    with monkeypatch.context() as phase:
        if stage == "record":
            real_read = Path.read_text

            def read(path, *args, **kwargs):
                if path == subsync.record_path(srt):
                    phase.setattr(Path, "read_text", real_read)
                    replace()
                    raise OSError("old record")
                return real_read(path, *args, **kwargs)

            phase.setattr(Path, "read_text", read)
        elif stage in {"speech", "check"}:
            def fail(*args):
                replace()
                raise (OSError if stage == "speech" else health.CheckFailed)("old audio")

            phase.setattr(subsync, "speech", fail)
        else:
            if stage == "preserve":
                (srt.parent / "en.orig.srt").write_bytes(srt.read_bytes())
                srt.write_bytes(subsync.shifted(srt.read_bytes(), 1.000333, 0.1))
                subsync.note(srt, status="aligned", a=1.000333, b=0.1)
                spans = [(1.00025 * s + 0.2, 1.00025 * e + 0.2) for s, e in spans]
            steps = 0 if stage == "unverified" else _speech(spans, noise=0)
            phase.setattr(subsync, "speech", lambda *args: (steps, 1.0))
            original = subsync.judged  # align asks judged (day 41) for the verdict and the fit

            def swap(*args):
                replace()
                return original(*args)

            phase.setattr(subsync, "judged", swap)
        first = asyncio.run(monitor.fit_pass())
    assert subsync.record(srt) == facts and first == 0
    assert asyncio.run(monitor.fit_pass()) == 1
    assert srt.read_bytes() == expected and len(calls) == 1
    assert asyncio.run(monitor.fit_pass()) == 0


@pytest.mark.parametrize("window", [0, 1, 2])
@pytest.mark.parametrize("kind", ["line", "drift", "cut"])
@pytest.mark.parametrize("audio", ["already_correct", "music"])
def test_contradiction_and_silence_are_distinct(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, window: int, kind: str, audio: str) -> None:
    spans = _cues(12, 1400)[:180]
    proposal = {
        "line": subsync.Fit(1, 1, 0.5, 0.03, 3),
        "drift": subsync.Fit(1.001, 1, 0.5, 0.03, 3),
        "cut": subsync.Fit(1, 1, 0.5, 0.03, 4, spans[90][0], 2.4),
    }[kind]
    mapped = subsync.cues(subsync._retime(_srt(spans), proposal))
    start, end = window * 60, (window + 1) * 60
    unchanged = spans[start:end]
    if audio == "music":
        rng = random.Random(32)  # noqa: S311 - synthetic music
        unchanged = [(t, t + rng.uniform(0.5, 3)) for t in
                     (rng.uniform(unchanged[0][0], unchanged[-1][1]) for _ in range(75))]
    steps = subsync._bits(mapped[:start] + unchanged + mapped[end:])
    # Use the actual fitter. A forced proposal used to bypass the only component
    # that now evaluates the evidence. An already-correct third must stay in time.
    kept, result = _publish(tmp_path, monkeypatch, spans, steps)
    if audio == "already_correct":
        assert all(abs(s - t) < 0.3 for (s, _), (t, _) in zip(result[start:end], spans[start:end], strict=True))
        if window == 1:
            assert result == spans and kept["status"] == "unverified"
            assert not (tmp_path / "en.orig.srt").exists()
    else:
        # A music-only third has no vote. Check both remaining stretches even if
        # the edit itself falls in the missing dialogue.
        for i, (s, _) in enumerate(result):
            if not start <= i < end:
                assert abs(s - mapped[i][0]) < 0.3, kept


def test_silent_does_not_publish_a_global_pal_peak(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spans = _cues(7, 1400)
    spoken = [(s * 25 / FPS + 15.8, e * 25 / FPS + 15.8) for s, e in spans]
    monkeypatch.setattr(subsync, "_anchors", lambda *args: [])
    monkeypatch.setattr(subsync, "ONSET", False)  # day 30's own rule; the onset fit below never reads _anchors
    kept, result = _publish(tmp_path, monkeypatch, spans, subsync._bits(spoken))
    assert kept["status"] == "unverified" and result == spans


def test_onset_fit_finds_the_pal_rate_without_day30_anchors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spans = _cues(7, 1400)
    spoken = [(s * 25 / FPS + 15.8, e * 25 / FPS + 15.8) for s, e in spans]
    monkeypatch.setattr(subsync, "_anchors", lambda *args: [])
    kept, result = _publish(tmp_path, monkeypatch, spans, subsync._bits(spoken))
    assert kept["status"] == "aligned" and abs(kept["a"] - 25 / FPS) < 1e-3
    assert max(abs(r[0] - p[0]) for r, p in zip(result, spoken, strict=True)) < 0.5


def test_find_during_resolve_cannot_charge_the_wrong_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monitor, srt, calls, _ = _marked_sweep(tmp_path, monkeypatch)
    resolve = media._resolve

    def replace(state, media_id, *, poster=False):
        monkeypatch.setattr(media, "_resolve", resolve)
        subfinder._keep(srt, _srt(_cues(53, 1400)), 123, {"status": "unverified"})
        return resolve(state, media_id, poster=poster)

    def fail(*args):
        calls.append(1)
        raise OSError("soundtrack unavailable")

    monkeypatch.setattr(media, "_resolve", replace)
    monkeypatch.setattr(subsync, "speech", fail)
    for _ in range(4):
        asyncio.run(monitor.fit_pass())
    assert len(calls) == 1
    assert monitor._fit_retry[srt][1] == subsync.identity(srt)


@pytest.mark.parametrize("exact", [True, False])
def test_failed_find_preserves_the_other_generation(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exact: bool) -> None:
    path = tmp_path / "en.srt"
    source = _srt(_cues(53, 1200))
    saved = {"status": "exact" if exact else "aligned", "exact": exact}
    subfinder._keep(path, source, 123, saved)
    backup = tmp_path / "en.orig.srt"
    if not exact:
        backup.write_bytes(subsync.shifted(source, 1, -1))
    rename = Path.replace

    def fail(part, dest):
        if dest == path:
            raise OSError("interrupted Find")
        return rename(part, dest)

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError, match="interrupted Find"):
        subfinder._keep(path, _srt(_cues(117, 1200)), 123, {"exact": not exact})
    assert path.read_bytes() == source and subsync.record(path) == saved
    if exact:
        assert not subsync.needs_fit(path)
    else:
        assert backup.read_bytes() == subsync.shifted(source, 1, -1)


def test_find_metadata_recovery_precedes_the_next_find(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "en.srt"
    old = _srt(_cues(12, 1400))
    source = _srt(_cues(53, 1200))
    subfinder._keep(path, old, 123, {"status": "unverified"})
    exact = {"status": "exact", "exact": True}
    rename = Path.replace

    def fail_record(part, dest):
        if dest == subsync.record_path(path):
            raise OSError("record unavailable")
        return rename(part, dest)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail_record)
        with pytest.raises(subsync.RecordError):
            subfinder._keep(path, source, 123, exact)
        assert subsync.record(path) == exact
        with pytest.raises(OSError, match="record unavailable"):
            subfinder._keep(path, old, 123, {"status": "unverified"})
    assert path.read_bytes() == source
    monkeypatch.setattr(subsync, "speech", lambda *args: pytest.fail("exact file"))
    assert subsync.align(tmp_path / "film.mkv", path, FACTS) == exact
    assert not subsync.needs_fit(path) and subsync.record(path) == exact
