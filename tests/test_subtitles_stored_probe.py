"""The subtitle track list from the playback probe (docs/IOS-PLAYBACK.md, "Instant subtitles", round 4): no ffprobe of
its own when the plan kept the subtitle streams, one for a plan stored before they were kept (then they are added),
and the same ids as before."""

import asyncio

import pytest

from app import subtitles, transcode
from app.routers import media

RAW = {
    "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "100.0"},
    "streams": [
        {"index": 0, "codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p", "width": 160, "height": 90},
        {"index": 1, "codec_type": "audio", "codec_name": "aac", "profile": "LC", "channels": 2,
         "tags": {"language": "eng"}, "disposition": {"default": 1}},
        {"index": 2, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "eng", "title": "SDH"},
         "disposition": {"default": 1, "forced": 0, "hearing_impaired": 0, "comment": 0}},
        {"index": 3, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle", "tags": {"language": "fre"},
         "disposition": {"default": 0, "forced": 1}},
        {"index": 4, "codec_type": "subtitle", "codec_name": "mov_text",
         "tags": {"language": "spa", "title": "Latin America", "handler_name": "SubtitleHandler"},
         "disposition": {"default": 0, "forced": 1}},
    ],
}
LISTED = [("e0", "en", False, True, "English (SDH)"), ("e2", "es", True, False, "Spanish (Latin America) (Forced)"),
          ("s0", "en", False, False, "English"), ("i1", "", False, False, f"French (Forced) – {subtitles.PICTURE_NOTE}")]
# Day 30: the route lists the account's language (English here) first; ids keep their place in the file
ROUTE = [LISTED[0], LISTED[2], LISTED[1], LISTED[3]]


def _rows(found):
    return [(t["id"], t["language"], t["forced"], t["default"], t["label"]) for t in found]


@pytest.fixture
def probes(monkeypatch):
    """A stand-in ffprobe that counts its runs (every caller goes through ``transcode._run_ffprobe``)."""
    runs = []

    def probe(path):
        runs.append(str(path))
        return RAW | {"_subtitle_generation": list(transcode.subtitle_generation(path))}

    monkeypatch.setattr(transcode, "_run_ffprobe", probe)
    for cache in (transcode._probe_cache, media._subtitle_tracks, subtitles._track_memo, media._resolved):
        cache.clear()
    yield runs
    for cache in (transcode._probe_cache, media._subtitle_tracks, subtitles._track_memo):
        cache.clear()


@pytest.fixture
def film(authed, media_root, monkeypatch):
    monkeypatch.setattr(transcode, "available", lambda: True)
    folder = media_root / "Films" / "Sita Sings the Blues"
    (folder / "Sita.Sings.the.Blues.en.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n")
    state = authed.app.state.cs
    state.indexer.scan()
    item = next(m for m in authed.get("/api/media", params={"page_size": 100}).json()["items"]
                if m["rel_path"].endswith("Sita.Sings.the.Blues.mp4"))
    path = folder / "Sita.Sings.the.Blues.mp4"
    st = path.stat()
    return authed, item["id"], path, (st.st_size, st.st_mtime), state


def test_the_plan_keeps_what_the_menu_needs_and_the_list_from_it_is_the_same_as_from_ffprobe(tmp_path, probes):
    kept = transcode.plan(RAW, "video/mp4")["subtitle_streams"]
    flags = {"comment": 0, "lyrics": 0, "karaoke": 0}
    assert kept == [
        {"index": 2, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "eng", "title": "SDH"},
         "disposition": {**flags, "default": 1, "forced": 0, "hearing_impaired": 0}},
        {"index": 3, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle", "tags": {"language": "fre"},
         "disposition": {**flags, "default": 0, "forced": 1, "hearing_impaired": 0}},
        {"index": 4, "codec_type": "subtitle", "codec_name": "mov_text",
         "tags": {"language": "spa", "title": "Latin America"}, "disposition": {**flags, "default": 0, "forced": 1,
                                                                                 "hearing_impaired": 0}},
    ]
    src = tmp_path / "Film.mp4"
    src.write_bytes(b"\0" * 64)
    (tmp_path / "Film.en.srt").write_text("")
    st = src.stat()
    probed = subtitles.tracks(src)
    assert len(probes) == 1 and _rows(probed) == LISTED
    subtitles._track_memo.clear()
    stored = subtitles.tracks(src, kept, (st.st_size, st.st_mtime))
    assert len(probes) == 1, "no ffprobe"
    assert stored == probed, "ids, labels, picture tracks and sidecars exactly as before"
    assert asyncio.run(subtitles._embedded(src, st)) == [0, 2] and len(probes) == 1, "and the press needs none"


def test_the_list_after_playback_info_runs_no_ffprobe_also_after_a_restart(film, probes):
    client, mid, _path, _stamp, _state = film
    assert client.get(f"/api/media/{mid}/playback-info?hevc=true").status_code == 200
    assert len(probes) == 1
    assert _rows(client.get(f"/api/media/{mid}/subtitles").json()) == ROUTE
    assert len(probes) == 1, "the track list came from the playback probe"
    for cache in (transcode._probe_cache, media._subtitle_tracks, subtitles._track_memo):
        cache.clear()  # a restart: only SQLite remains
    assert _rows(client.get(f"/api/media/{mid}/subtitles").json()) == ROUTE
    assert len(probes) == 1, "from the plan kept in SQLite"


def test_a_plan_stored_before_round_4_runs_ffprobe_once_then_keeps_the_streams(film, probes):
    client, mid, path, stamp, state = film
    info = client.get(f"/api/media/{mid}/playback-info").json()
    assert isinstance(info["subtitle_streams"], list)
    key = (str(path), stamp[0], stamp[1], "video/mp4", False)
    sibling = key[:4] + (True,)
    old = {k: v for k, v in transcode._load_plan(state.db, key).items() if k != "subtitle_streams"}
    transcode._store_plan(state.db, key, old)  # a row from production before this change (only hevc=False stored)
    with state.db.connect() as conn:
        conn.execute("DELETE FROM probe_cache WHERE cache_key=?", (transcode._plan_key(sibling),))
    transcode._probe_cache.clear()
    assert transcode.subtitle_streams(path, stamp, "video/mp4", state.db) is None
    assert _rows(client.get(f"/api/media/{mid}/subtitles").json()) == ROUTE
    assert len(probes) == 2, "the old row fell back to ffprobe once"
    stored = transcode._load_plan(state.db, key)
    assert stored == old | {"subtitle_streams": transcode.plan(RAW, "video/mp4")["subtitle_streams"]}, \
        "the streams were added and nothing else in the plan changed"
    assert transcode._load_plan(state.db, key[:4] + (True,)) is None, "no plan made up for a variant never probed"
    for cache in (transcode._probe_cache, media._subtitle_tracks, subtitles._track_memo):
        cache.clear()
    assert _rows(client.get(f"/api/media/{mid}/subtitles").json()) == ROUTE
    assert len(probes) == 2, "once only"
    assert "subtitle_streams" in client.get(f"/api/media/{mid}/playback-info").json() and len(probes) == 2


def test_an_old_plan_in_memory_gets_the_streams_too(film, probes):
    client, mid, path, stamp, state = film
    client.get(f"/api/media/{mid}/playback-info")
    key = (str(path), stamp[0], stamp[1], "video/mp4", False)
    sibling = key[:4] + (True,)
    old = {k: v for k, v in transcode._probe_cache[key].items() if k != "subtitle_streams"}
    transcode._probe_cache[key] = old
    transcode._probe_cache.pop(sibling, None)
    transcode._store_plan(state.db, key, old)
    with state.db.connect() as conn:
        conn.execute("DELETE FROM probe_cache WHERE cache_key=?", (transcode._plan_key(sibling),))
    client.get(f"/api/media/{mid}/subtitles")
    assert len(probes) == 2 and transcode._probe_cache[key]["subtitle_streams"]
    assert transcode._probe_cache[key]["mode"] == old["mode"]


def test_a_file_changed_since_it_was_indexed_is_probed_afresh_and_nothing_is_kept_under_the_old_stamp(tmp_path, probes):
    src = tmp_path / "Film.mkv"
    src.write_bytes(b"\0" * 64)
    st = src.stat()
    kept = []
    stale = [{"codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "ger"}, "disposition": {}}]
    found = subtitles.tracks(src, stale, (st.st_size + 1, st.st_mtime), kept.append)
    assert len(probes) == 1 and kept == [], "the stored streams describe another version of the file"
    assert [t["id"] for t in found] == ["e0", "e2", "i1"] and found[0]["language"] == "en"
    subtitles.tracks(src, None, (st.st_size, st.st_mtime), kept.append)
    expected = RAW | {"_subtitle_generation": list(transcode.subtitle_generation(src))}
    assert len(probes) == 2 and kept == [expected], "no stored streams: ffprobe, then handed on to be kept"


def test_a_press_after_the_list_memo_is_gone_takes_the_track_numbers_from_the_stored_probe(tmp_path, probes,
                                                                                         monkeypatch):
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")  # CI has no ffmpeg; none runs here
    src = tmp_path / "Film.mkv"
    src.write_bytes(b"\0" * 64)
    st = src.stat()
    kept = transcode.plan(RAW, "video/x-matroska")["subtitle_streams"]
    asked = []

    def stored():
        asked.append(1)
        return (st.st_size, st.st_mtime), kept

    assert asyncio.run(subtitles._embedded(src, st, stored)) == [0, 2]
    assert asyncio.run(subtitles._embedded(src, st, stored)) == [0, 2]
    assert probes == [] and asked == [1], "no ffprobe; the store is asked on a miss only"
    subtitles._track_memo.clear()
    assert asyncio.run(subtitles._embedded(src, st, lambda: ((st.st_size, st.st_mtime + 1), kept))) == [0, 2]
    assert len(probes) == 1, "another version of the file: ffprobe as before"
    with pytest.raises(LookupError):
        asyncio.run(subtitles.vtt(src, "e1", tmp_path / "cache", stored=stored))  # a picture track's number


def test_the_sidecar_listing_reads_each_folder_once_without_a_stat_per_entry(tmp_path, monkeypatch):
    video = tmp_path / "Film.2020.mkv"
    video.write_bytes(b"\0")
    for i in range(40):
        (tmp_path / f"Other.Film.{i}.mkv").write_bytes(b"")  # a downloads root holds many unrelated entries
        (tmp_path / f"Folder {i}").mkdir()
    for name in ("Film.2020.fr.srt", "Film.2020.en.srt", "Film.2020.nfo", "Other.Film.en.srt"):
        (tmp_path / name).write_text("")
    (tmp_path / "Subs" / "Film.2020").mkdir(parents=True)
    (tmp_path / "Subs" / "English.srt").write_text("")
    (tmp_path / "Subs" / "Film.2020" / "2_Spanish.srt").write_text("")
    stats = []
    real = type(video).stat

    def counting(self, *args, **kwargs):
        stats.append(self.name)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(type(video), "stat", counting)
    found = subtitles._sidecars(video)
    assert [p.relative_to(tmp_path).as_posix() for p in found] == [
        "Film.2020.en.srt", "Film.2020.fr.srt", "Subs/English.srt", "Subs/Film.2020/2_Spanish.srt"], "as before"
    # What is left: the episode folder's check and the confinement check (resolve) of the folder and of each match.
    assert len(stats) <= 2 + len(found), f"no stat per folder entry through the library disk's daemon: {stats}"


def test_the_in_memory_plans_change_only_on_the_event_loop(film, probes, monkeypatch):
    """Review of round 4: keep_subtitle_streams wrote ``_probe_cache`` from the worker thread the track list runs
    in, while probe() changes it on the loop. The worker now stores to SQLite only; the loop adds them in memory."""
    client, mid, path, stamp, state = film
    client.get(f"/api/media/{mid}/playback-info")
    key = (str(path), stamp[0], stamp[1], "video/mp4", False)
    sibling = key[:4] + (True,)
    old = {k: v for k, v in transcode._probe_cache[key].items() if k != "subtitle_streams"}
    transcode._probe_cache[key] = old
    transcode._probe_cache.pop(sibling, None)
    transcode._store_plan(state.db, key, old)
    with state.db.connect() as conn:
        conn.execute("DELETE FROM probe_cache WHERE cache_key=?", (transcode._plan_key(sibling),))
    assert transcode.keep_subtitle_streams(path, stamp, "video/mp4", state.db, RAW)  # the thread's half
    assert "subtitle_streams" not in transcode._probe_cache[key]  # memory untouched by it
    transcode._store_plan(state.db, key, old)
    loops = []
    real = transcode.remember_subtitle_streams

    def remember(*args):
        loops.append(asyncio.get_running_loop())  # raises in a worker thread: there is no loop there
        real(*args)

    monkeypatch.setattr(transcode, "remember_subtitle_streams", remember)
    client.get(f"/api/media/{mid}/subtitles")
    assert len(loops) == 1 and transcode._probe_cache[key]["subtitle_streams"]
    assert "subtitle_streams" in transcode._load_plan(state.db, key)
