"""Exercise the idle queue, including the real aligner's decision and publication."""
import asyncio
import json
import os
import time
from types import SimpleNamespace

import pytest

from app import caretaker, health, subfinder, subsync, subtitle_recheck
from app.db import Database
from app.indexer import MediaIndexer
from tests.test_d30_subs_r3 import FPS, _cues, _srt

SOURCE = _cues(12, 1400)
RAW = _srt(SOURCE)
SPOKEN = [(a + shift, b + shift) for a, b in SOURCE for shift in [1 if a < 780 else 2.4]]
EXACT = {"status": "exact", "exact": True, "fps": FPS}
OLD = {"status": "aligned", "a": 1, "b": 2.3, "fitted_at": 1, "exact": False}
DECLINED = {"status": "unverified", "fitted_at": 1, "fit_version": 2, "exact": False}
UNDONE = DECLINED | {"chosen_at": 1}  # put back with Undo (#910): not verify-only, so a refit installs


@pytest.fixture
def library(tmp_path, monkeypatch):
    db = Database(tmp_path / "library.db")
    db.initialize()
    state = SimpleNamespace(db=db, settings=SimpleNamespace(media_roots=[tmp_path]),
                            indexer=SimpleNamespace(running=False))
    monkeypatch.setattr(subfinder, "_ROOT", tmp_path / "subtitles")
    monkeypatch.setattr(health, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(subsync, "probe", lambda path: {"fps": FPS, "audio": [{"language": "eng"}]})
    calls = []

    def speech(path, audio, stop=None):
        calls.append(path)
        return subsync._bits(SPOKEN), 1.0

    monkeypatch.setattr(subsync, "speech", speech)

    def add(record, key=1):
        path = tmp_path / f"{key}.mkv"
        path.write_bytes(b"movie")
        with db.connect() as conn:
            conn.execute("INSERT INTO media(id, root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                         "VALUES(?, 0, ?, 'test', 'video', 'video/x-matroska', 5, ?, 1)",
                         (key, path.name, path.stat().st_mtime))
        srt = subfinder.folder(path) / "en.srt"
        subfinder._keep(srt, RAW, 5, record)
        (srt.parent / health.MEDIA_MARK).write_text(str(key))
        return srt

    yield subtitle_recheck.attach(health.HealthMonitor(state)), add, calls
    db.close()


def test_app_wires_idle_rechecks_to_its_health_monitor(client, monkeypatch):
    monitor = health.service(client.app.state.cs)
    calls = []

    def busy(state=None):
        calls.append(state)
        return "someone is watching"

    monkeypatch.setattr(health, "busy", busy)
    assert client.portal.call(monitor.recheck_pass) == 0
    assert calls == [monitor.state]


def snapshot(srt):
    return {f.name: f.read_bytes() for f in srt.parent.iterdir()}


@pytest.mark.parametrize("record", [EXACT, OLD, DECLINED, UNDONE], ids=["exact", "old", "declined", "undone"])
def test_only_the_v2_playable_is_installed(library, record):
    """#853 R2: the installed refit keeps the Undo marker ("chosen_at"), so a later "wrong" never withholds the
    subtitle the person chose."""
    monitor, add, calls = library
    srt = add(record)
    original = srt.with_suffix(".orig.srt")
    if record == OLD:
        original.write_bytes(RAW)
        srt.write_bytes(subsync.shifted(RAW, 1, 2.3))
    assert not subsync.needs_fit(srt)
    assert asyncio.run(monitor.recheck_pass()) == 1
    assert len(calls) == 1
    assert original.read_bytes() == RAW
    saved = subsync.record(srt)
    assert saved["status"] == "aligned" and saved["fit_version"] == subsync.version()
    assert saved["exact"] == record["exact"]
    assert saved.get("chosen_at") == record.get("chosen_at")
    assert saved["b"] == 1 and saved["after"] == 2.4 and saved["cut"]
    assert srt.read_bytes() == _srt(SPOKEN)
    assert asyncio.run(monitor.recheck_pass()) == 0 and len(calls) == 1


@pytest.mark.parametrize("record", [EXACT, OLD, DECLINED])
@pytest.mark.parametrize("silent", [False, True])
def test_abstention_and_in_time_leave_every_byte_and_do_not_repeat(library, monkeypatch, record, silent):
    monitor, add, calls = library
    srt = add(record)
    subsync.record_path(srt).write_text(json.dumps(record, indent=2) + "\n")
    before = snapshot(srt)

    def speech(path, audio, stop=None):
        calls.append(path)
        return (0 if silent else subsync._bits(SOURCE)), 1.0

    monkeypatch.setattr(subsync, "speech", speech)
    assert asyncio.run(monitor.recheck_pass()) == 0
    assert snapshot(srt) == before
    assert asyncio.run(subtitle_recheck.attach(health.HealthMonitor(monitor.state)).recheck_pass()) == 0
    assert len(calls) == 1
    subfinder._keep(srt, RAW, 5, record)
    assert asyncio.run(monitor.recheck_pass()) == 0 and len(calls) == 2


def test_new_find_during_analysis_wins(library, monkeypatch):
    monitor, add, _ = library
    srt = add(EXACT)

    def speech(path, audio, stop=None):
        subfinder._keep(srt, b"replacement", 5, EXACT)
        return subsync._bits(SPOKEN), 1.0

    monkeypatch.setattr(subsync, "speech", speech)
    assert asyncio.run(monitor.recheck_pass()) == 0
    assert srt.read_bytes() == b"replacement" and subsync.record(srt) == EXACT
    assert not srt.with_suffix(".orig.srt").exists()


def test_yield_before_and_during_a_read_then_resume(library, monkeypatch):
    monitor, add, calls = library
    srt = add(OLD)
    before = snapshot(srt)
    state = monitor.state
    state._play_waits = {"viewer": {"copy": time.monotonic() + 60}}
    assert asyncio.run(monitor.recheck_pass()) == 0 and not calls
    state._play_waits.clear()
    state._races = {"copy": SimpleNamespace(ended=False)}
    assert asyncio.run(monitor.recheck_pass()) == 0 and not calls
    state._races.clear()
    with monkeypatch.context() as patch:
        patch.setattr(health, "busy", lambda state=None: "someone is watching")
        assert asyncio.run(monitor.recheck_pass()) == 0 and not calls

    def speech(path, audio, stop=None):
        state._play_waits = {"viewer": {"copy": time.monotonic() + 60}}
        assert stop()
        return subsync._bits(SPOKEN), 1.0

    with monkeypatch.context() as patch:
        patch.setattr(subsync, "speech", speech)
        assert asyncio.run(monitor.recheck_pass()) == 0
        assert snapshot(srt) == before
    state._play_waits.clear()
    assert asyncio.run(monitor.recheck_pass()) == 1 and len(calls) == 1


def test_limit_the_batch_and_verify_versioned_files_without_rewriting(library, monkeypatch):
    monitor, add, calls = library
    monkeypatch.setattr(subtitle_recheck, "V3_PER_SWEEP", caretaker.ACTIONS_PER_TICK)  # day 41's batch: test_d41
    add({"status": "unverified", "exact": False})
    versioned = add(OLD | {"fit_version": subsync.version()}, 2)  # day 41: a version-2 fit is refitted once (test_d41)
    before = snapshot(versioned)
    stale = add(EXACT, 3)
    (stale.parent / subfinder.SIZE).write_text("4")
    for key in range(4, 5 + caretaker.ACTIONS_PER_TICK):
        add(EXACT, key)
    assert asyncio.run(monitor.recheck_pass()) == caretaker.ACTIONS_PER_TICK
    assert asyncio.run(monitor.recheck_pass()) == 1
    assert snapshot(versioned) == before
    assert asyncio.run(monitor.recheck_pass()) == 0
    assert len(calls) == caretaker.ACTIONS_PER_TICK + 2
    assert all(p.name not in ("1.mkv", "3.mkv") for p in calls)


def test_failed_read_retains_record_and_backs_off(library, monkeypatch):
    monitor, add, calls = library
    srt = add(EXACT)
    before = snapshot(srt)

    def speech(path, audio, stop=None):
        calls.append(path)
        raise health.CheckFailed("read failed")

    monkeypatch.setattr(subsync, "speech", speech)
    for _ in range(2):
        assert asyncio.run(monitor.recheck_pass()) == 0
    assert snapshot(srt) == before and len(calls) == 1


@pytest.mark.parametrize("replace", ["record", "media"])
def test_replaced_input_during_analysis_discards_the_proposal(library, monkeypatch, replace):
    monitor, add, _ = library
    srt = add(OLD)
    before = snapshot(srt)

    def speech(path, audio, stop=None):
        if replace == "record":
            subsync.note(srt, **(OLD | {"fit_version": 2}))
        else:
            path.write_bytes(b"a different copy")
        return subsync._bits(SPOKEN), 1.0

    monkeypatch.setattr(subsync, "speech", speech)
    assert asyncio.run(monitor.recheck_pass()) == 0
    if replace == "record":
        assert subsync.record(srt) == OLD | {"fit_version": subsync.version()}
        before["en.sync.json"] = subsync.record_path(srt).read_bytes()
    assert snapshot(srt) == before


def test_commit_interruption_uses_normal_recovery_without_refitting(library, monkeypatch):
    monitor, add, calls = library
    srt = add(EXACT)
    replace = os.replace

    def interrupt(src, dst, **kwargs):
        if dst == "en.sync.json" and kwargs.get("dst_dir_fd") is not None:
            raise OSError("interrupted commit")
        return replace(src, dst, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", interrupt)
        assert asyncio.run(monitor.recheck_pass()) == 0
    assert subsync.needs_fit(srt)
    assert srt.read_bytes() == _srt(SPOKEN)
    assert srt.with_suffix(".orig.srt").read_bytes() == RAW
    assert subsync.record(srt)["after"] == 2.4
    restarted = subtitle_recheck.attach(health.HealthMonitor(monitor.state))
    assert asyncio.run(restarted.fit_pass()) == 1
    assert not subsync.needs_fit(srt)
    assert len(calls) == 1  # recovery finished the install without decoding
    playable = snapshot(srt)
    for _ in range(2):  # no cache receipt survived the crash, so verify the playable once
        assert asyncio.run(restarted.recheck_pass()) == 0
        assert snapshot(srt) == playable and len(calls) == 2


def test_health_runs_rechecks_only_after_the_normal_queue(library, monkeypatch):
    monitor, add, calls = library
    old = add(OLD)
    new = add({"status": "unverified", "exact": False}, 2)
    monkeypatch.setattr(health, "subtitle_candidates", lambda *args: [])
    monkeypatch.setattr(subfinder, "provider_from", lambda settings, store=None: None)
    assert asyncio.run(monitor.subtitle_pass()) == 0
    assert len(calls) == 1 and new.read_bytes() == _srt(SPOKEN)
    assert old.read_bytes() == RAW
    assert asyncio.run(monitor.subtitle_pass()) == 0
    assert sorted(p.name for p in calls) == ["1.mkv", "2.mkv", "2.mkv"]
    assert old.read_bytes() == _srt(SPOKEN)
    assert asyncio.run(monitor.subtitle_pass()) == 0 and len(calls) == 3


@pytest.mark.parametrize("record", [EXACT, DECLINED])
def test_incomplete_original_defers_without_losing_the_source(library, record):
    monitor, add, calls = library
    srt = add(record)
    srt.with_suffix(".orig.srt").write_bytes(RAW[:20])
    before = snapshot(srt)
    assert asyncio.run(monitor.recheck_pass()) == 0
    assert snapshot(srt) == before and not calls
    with monitor.state.db.connect() as conn:
        assert not conn.execute("SELECT 1 FROM probe_cache").fetchone()


def test_same_size_media_replacement_before_decode_defers(library, tmp_path):
    monitor, add, calls = library
    srt = add(OLD)
    before = snapshot(srt)
    path = tmp_path / "1.mkv"
    newer = path.stat().st_mtime + 10
    path.write_bytes(b"other")
    os.utime(path, (newer, newer))
    assert asyncio.run(monitor.recheck_pass()) == 0
    assert not calls and snapshot(srt) == before


def test_index_refresh_between_snapshot_and_resolve_defers(library, tmp_path):
    monitor, add, calls = library
    srt = add(EXACT)
    before = snapshot(srt)
    path = tmp_path / "1.mkv"
    initial = path.stat()
    state = monitor.state
    indexer = MediaIndexer(state.db, state.settings.media_roots)
    refreshed = False

    def refresh_once():
        nonlocal refreshed
        if not refreshed:
            refreshed = True
            path.write_bytes(b"other")
            os.utime(path, ns=(initial.st_atime_ns, initial.st_mtime_ns + 10_000_000_000))
            assert indexer.index_file(0, path)
            os.utime(path, ns=(initial.st_atime_ns, initial.st_mtime_ns))
        return False

    result = subtitle_recheck.attempt(state, 1, srt, subsync.identity(srt), refresh_once)
    assert refreshed and path.stat().st_mtime_ns == initial.st_mtime_ns
    with state.db.connect() as conn:
        current = conn.execute("SELECT size, mtime FROM media WHERE id=1").fetchone()
        assert current["size"] == initial.st_size and current["mtime"] != initial.st_mtime
        assert not conn.execute("SELECT 1 FROM probe_cache").fetchone()
    assert (result, calls, snapshot(srt) == before) == (None, [], True)


@pytest.mark.parametrize("marked", [False, True])
def test_skip_linked_folder_even_during_mark_backfill(library, tmp_path, marked):
    monitor, add, calls = library
    srt = add(EXACT)
    if not marked:
        (srt.parent / health.MEDIA_MARK).unlink()
    before = snapshot(srt)
    outside = tmp_path / "outside"
    srt.parent.rename(outside)
    srt.parent.symlink_to(outside, target_is_directory=True)
    assert asyncio.run(monitor.recheck_pass()) == 0
    assert snapshot(outside / srt.name) == before and not calls


@pytest.mark.parametrize("name", ["en.sync.staging", "en.sync.part", "en.orig.srt", ".media"])
def test_linked_entry_is_never_a_publish_or_backfill_target(library, tmp_path, name):
    monitor, add, calls = library
    srt = add(EXACT)
    linked = srt.parent / name
    if name == ".media":
        linked.unlink()
    outside = tmp_path / "outside"
    linked.symlink_to(outside)
    assert asyncio.run(monitor.recheck_pass()) == 0
    assert not calls and not outside.exists() and linked.is_symlink()
    assert srt.read_bytes() == RAW


def test_restart_between_original_and_playable_renames(library, monkeypatch):
    monitor, add, calls = library
    srt = add(EXACT)
    record = subsync.record_path(srt).read_bytes()
    replace = os.replace

    def interrupt(src, dst, **kwargs):
        if dst == srt.name and kwargs.get("dst_dir_fd") is not None:
            assert kwargs["src_dir_fd"] == kwargs["dst_dir_fd"]
            raise OSError("interrupted before playable rename")
        return replace(src, dst, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", interrupt)
        assert asyncio.run(monitor.recheck_pass()) == 0
    assert srt.read_bytes() == srt.with_suffix(".orig.srt").read_bytes() == RAW
    assert subsync.record_path(srt).read_bytes() == record
    restarted = subtitle_recheck.attach(health.HealthMonitor(monitor.state))
    assert asyncio.run(restarted.recheck_pass()) == 1
    assert srt.read_bytes() == _srt(SPOKEN) and srt.with_suffix(".orig.srt").read_bytes() == RAW
    assert not srt.with_suffix(".sync.pending").exists()
    assert asyncio.run(restarted.recheck_pass()) == 0 and len(calls) == 2


def test_directory_swapped_during_decode_is_deferred(library, tmp_path, monkeypatch):
    monitor, add, _ = library
    srt = add(EXACT)
    before = snapshot(srt)
    moved = tmp_path / "moved"
    outside = tmp_path / "outside"
    outside.mkdir()

    def speech(path, audio, stop=None):
        srt.parent.rename(moved)
        srt.parent.symlink_to(outside, target_is_directory=True)
        return subsync._bits(SPOKEN), 1.0

    monkeypatch.setattr(subsync, "speech", speech)
    assert asyncio.run(monitor.recheck_pass()) == 0
    assert not list(outside.iterdir()) and snapshot(moved / srt.name) == before


@pytest.mark.parametrize("record", [EXACT, OLD, DECLINED])
@pytest.mark.parametrize("speech", ["absent", "in_time", "cut"])
def test_listing_requires_positive_timing_evidence_for_the_current_copy(library, monkeypatch, record, speech):
    from app.routers import media

    monitor, add, calls = library
    srt = add(record)
    before = snapshot(srt)
    state = monitor.state
    path, row = media._resolve(state, 1)
    monkeypatch.setattr(media.transcode, "subtitle_streams", lambda *args, **kwargs: [])

    def warned():
        track, = media._subtitle_listing(state, path, row, [])
        assert track["id"] == "fen"
        warning = bool(track.get("timing_unverified"))
        assert (media.subtitles.OUT_OF_SYNC in track["label"]) == warning
        return warning

    holds = []

    def detect(path, audio, stop=None, hold=None):
        calls.append(path)
        holds.append(hold)
        return subsync._bits({"cut": SPOKEN, "in_time": SOURCE, "absent": []}[speech]), 1.0

    monkeypatch.setattr(subsync, "speech", detect)
    # #660 cached the generation alone for both outcomes. A hit there says
    # nothing about confidence and must not suppress the one idle check.
    with state.db.connect() as conn:
        conn.execute("INSERT INTO probe_cache(cache_key, plan, created_at) VALUES(?,?,1)",
                     (json.dumps(["sub-recheck-v2", 1, "en"]),
                      json.dumps([subsync.identity(srt), subsync.identity(subsync.record_path(srt)),
                                  row["size"], row["mtime"]])))
    assert warned() and not calls  # provider provenance and an old alignment aren't proof
    assert asyncio.run(media._subtitle_list(1, state))[0]["timing_unverified"]
    assert asyncio.run(monitor.recheck_pass()) == int(speech == "cut")
    assert warned() == (speech == "absent")
    assert asyncio.run(media._subtitle_list(1, state))[0]["timing_unverified"] == (speech == "absent")
    assert asyncio.run(monitor.recheck_pass()) == 0 and len(calls) == 1
    if speech != "cut":
        assert snapshot(srt) == before
    if speech == "in_time":
        row["mtime"] += 1
        assert warned()
        row["mtime"] -= 1
        assert not warned()
    subfinder._keep(srt, RAW, 5, EXACT)
    assert warned() and len(calls) == 1
    assert holds == [None], "the recheck reads while nobody watches: never paced"


@pytest.mark.parametrize(("codec", "language", "forced", "eligible"), [
    ("subrip", "eng", False, True),
    ("subrip", "ita", False, False),
    ("subrip", "eng", True, False),
    ("dvd_subtitle", "eng", False, False),
])
def test_only_full_text_in_the_same_language_can_replace_a_doubtful_pick(library, codec, language, forced, eligible):
    from app import subtitles, transcode

    monitor, add, _ = library
    add(EXACT)
    path = monitor.state.settings.media_roots[0] / "1.mkv"
    path.with_suffix(".en.srt").write_bytes(RAW)  # unrelated timing, not a confirmed alternative
    streams = [{"codec_type": "subtitle", "codec_name": codec, "tags": {"language": language},
                "disposition": {"forced": int(forced)}}]
    tracks = subtitles.tracks(path, stored=transcode._subtitle_streams(streams), stamp=(5, path.stat().st_mtime),
                              db=monitor.state.db, media_id=1)
    found, = [t for t in tracks if t["id"] == "fen"]
    assert found["timing_unverified"]
    assert found.get("prefer") == ("e0" if eligible else None)
    assert found.get("warning") == (None if eligible else "Subtitles may appear too early or too late.")


@pytest.mark.parametrize("title, flags", [
    ("Signs & Songs", {"hearing_impaired": 1}), ("Signs", {}), ("English (SDH)", {}),
    ("English", {"hearing_impaired": 1}), ("Director commentary", {}), ("English", {"comment": 1}),
])
def test_partial_stream_never_displaces_dialogue(library, title, flags):
    from app import subtitles

    monitor, add, _ = library
    add(EXACT)
    path = monitor.state.settings.media_roots[0] / "1.mkv"

    def stream(name, disposition):
        return {"codec_type": "subtitle", "codec_name": "subrip", "tags": {"title": name, "language": "eng"},
                "disposition": disposition}

    from app import transcode

    partial = stream(title, flags)
    for streams, preferred in [
        ([partial], None),
        ([partial, stream("Full", {"default": 1})], "e1"),
        ([partial, stream("English", {}), stream("Full", {"default": 1})], "e2"),
    ]:
        stored = transcode._subtitle_streams(streams)
        listed = subtitles.tracks(path, stored=stored, stamp=(5, path.stat().st_mtime))
        found, = [t for t in listed if t["id"] == "fen"]
        assert found.get("prefer") == preferred
        assert bool(found.get("warning")) == (preferred is None)


@pytest.mark.parametrize("soundtrack", [False, True])
def test_inconclusive_normal_migration_never_confirms_prior_alignment(library, monkeypatch, soundtrack):
    from app import subtitles

    monitor, add, _ = library
    srt = add(OLD | {"a": 1.001})
    srt.with_suffix(".orig.srt").write_bytes(RAW)
    srt.write_bytes(subsync.shifted(RAW, 1.001, OLD["b"]))
    path = monitor.state.settings.media_roots[0] / "1.mkv"
    if not soundtrack:
        monkeypatch.setattr(subsync, "probe", lambda path: {"fps": FPS, "audio": []})
    reads = []
    monkeypatch.setattr(subsync, "speech",
                        lambda path, audio, stop=None, hold=None: (reads.append((stop, hold)), (0, 1.0))[1])
    assert asyncio.run(monitor.fit_pass()) == 1
    # The sweep's read is stopped when someone starts watching, never paced (``hold`` is fit_soon's alone)
    assert [(callable(stop), hold) for stop, hold in reads] == ([(True, None)] if soundtrack else [])
    assert subsync.record(srt)["status"] == "aligned"
    for _ in range(2):
        track, = subtitles.tracks(path, stored=[], stamp=(5, path.stat().st_mtime), db=monitor.state.db, media_id=1)
        assert track["timing_unverified"], subsync.record(srt)
        assert track.get("warning")
        assert asyncio.run(monitor.recheck_pass()) == 0


@pytest.mark.parametrize("advance", [0, 10_000_000_000])
def test_same_size_reindex_expires_rewrite_confirmation(library, advance):
    from app import subtitles

    monitor, add, calls = library
    add(EXACT)
    state = monitor.state
    path = state.settings.media_roots[0] / "1.mkv"

    def warned():
        track, = subtitles.tracks(path, stored=[], stamp=(5, path.stat().st_mtime), db=state.db, media_id=1)
        return track["timing_unverified"]

    assert asyncio.run(monitor.recheck_pass()) == 1
    assert not warned()
    stat = path.stat()
    replacement = path.with_suffix(".new")
    replacement.write_bytes(b"other")
    os.utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns + advance))
    replacement.replace(path)
    assert MediaIndexer(state.db, state.settings.media_roots).index_file(0, path)
    subfinder.forget_replaced(path, 5)
    assert warned()
    assert asyncio.run(monitor.recheck_pass()) == 0
    assert len(calls) == 2 and not warned()


def test_uncertain_timing_in_family_words(library):
    from app import subtitles

    monitor, add, _ = library
    add(EXACT)
    path = monitor.state.settings.media_roots[0] / "1.mkv"
    track, = subtitles.tracks(path, stored=[])
    assert track["warning"] == "Subtitles may appear too early or too late."
    assert track["label"] == "English (may appear too early or too late)"


@pytest.mark.parametrize("flag", ["lyrics", "karaoke"])
@pytest.mark.parametrize("stored", [False, True])
def test_neutral_partial_disposition_never_replaces_dialogue(library, monkeypatch, flag, stored):
    from app import subtitles, transcode

    monitor, add, _ = library
    add(EXACT)
    path = monitor.state.settings.media_roots[0] / "1.mkv"
    streams = [{"codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "eng", "title": "English"},
                "disposition": {"default": 1, flag: 1}}]
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda path, *a, **kw: {"streams": streams})
    summary = transcode._subtitle_streams(streams) if stored else None
    tracks = subtitles.tracks(path, stored=summary, stamp=(5, path.stat().st_mtime))
    assert tracks[0]["id"] == "e0"  # still available for manual selection
    assert tracks[1].get("prefer") is None and tracks[1].get("warning")


@pytest.mark.parametrize("memory", [False, True])
def test_old_commentary_summary_is_refreshed_once_before_preference(library, monkeypatch, memory):
    from app import transcode
    from app.routers import media

    monitor, add, _ = library
    add(EXACT)
    state = monitor.state
    path, row = media._resolve(state, 1)
    stamp, mime = (5, path.stat().st_mtime), row["mime"]
    key = transcode._stored_keys(path, stamp, mime)[0]
    old = {"index": 2, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "eng"},
           "disposition": {"default": 1, "forced": 0, "hearing_impaired": 0}}
    plan = {"subtitle_streams": [old], "mode": "direct"}
    transcode._put_plan(state.db, key, plan)
    monkeypatch.setattr(transcode, "_probe_cache", {key: plan} if memory else {})
    calls = []

    def probe(path, *args, **kwargs):
        calls.append(path)
        return {"streams": [old | {"disposition": old["disposition"] | {"comment": 1}}]}

    monkeypatch.setattr(transcode, "_run_ffprobe", probe)
    for _ in range(2):
        kept = []
        cached = transcode.cached_subtitle_streams(path, stamp, mime)
        _, found = media._subtitle_listing(state, path, row, kept, cached)
        assert found.get("prefer") is None and found.get("warning")
        for streams in kept:
            transcode.remember_subtitle_streams(path, stamp, mime, streams)
    assert calls == [path]
    assert transcode._load_plan(state.db, key)["subtitle_streams"][0]["disposition"]["comment"] == 1
    if memory:
        assert transcode.cached_subtitle_streams(path, stamp, mime)[0]["disposition"]["comment"] == 1


def test_read_only_listing_does_not_trust_a_legacy_summary(library, monkeypatch):
    from app import subtitles, transcode

    monitor, add, _ = library
    add(EXACT)
    path = monitor.state.settings.media_roots[0] / "1.mkv"
    old = {"index": 2, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "eng"},
           "disposition": {"default": 1, "forced": 0, "hearing_impaired": 0}}
    raw = old | {"disposition": {"default": 1, "lyrics": 1}}
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda path, *a, **kw: {"streams": [raw]})
    _, found = subtitles.tracks(path, stored=[old], stamp=(5, path.stat().st_mtime))
    assert found.get("prefer") is None and found.get("warning")
