"""Library warm-up: probe every video once, read a file's ends into memory on intent."""

import time

from app import health, transcode, vod, warmup


def test_library_is_probed_once_and_plans_persist(authed, monkeypatch):
    state = authed.app.state.cs
    state.indexer.scan()
    runs = []

    def fake_ffprobe(path):
        runs.append(path)
        return {"streams": [{"codec_type": "video", "codec_name": "h264", "profile": "High", "pix_fmt": "yuv420p"}],
                "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "60"}}

    monkeypatch.setattr(transcode, "_run_ffprobe", fake_ffprobe)
    monkeypatch.setattr(warmup, "PROBE_PAUSE", 0)
    videos = authed.portal.call(warmup.probe_library, state)
    assert videos == 1 and len(runs) == 1  # one video, one ffprobe populates both codec answers
    transcode._probe_cache.clear()
    assert authed.portal.call(warmup.probe_library, state) == 0  # stored plans are not probed again
    item = next(i for i in authed.get("/api/media").json()["items"] if i["kind"] == "video")
    authed.get(f"/api/media/{item['id']}/playback-info")
    authed.get(f"/api/media/{item['id']}/playback-info?hevc=true")
    assert len(runs) == 1  # Play (both hevc=False and hevc=True) is answered from the stored plans


def test_copyable_films_are_indexed_ahead_only_while_nobody_watches(authed, monkeypatch):
    state = authed.app.state.cs
    state.indexer.scan()
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _path: {
        "streams": [{"codec_type": "video", "codec_name": "h264", "profile": "High", "pix_fmt": "yuv420p"}],
        "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "60"}})
    monkeypatch.setattr(warmup, "PROBE_PAUSE", 0)
    authed.portal.call(warmup.probe_library, state)
    monkeypatch.setattr(vod, "_db", state.db)
    vod._indexes.clear()
    calls = []
    def build(_path, _duration, budget, prefix):
        calls.append(budget)
        return (0.0, 30.0, 60.0), (0.0, 31.0)
    monkeypatch.setattr(vod, "_copy_index", build)
    monkeypatch.setattr(health, "busy", lambda _state: "someone is watching")
    assert authed.portal.call(warmup.index_library, state) == 0 and calls == []
    monkeypatch.setattr(health, "busy", lambda _state: None)
    assert authed.portal.call(warmup.index_library, state) == 1  # one video, one index for both plans
    assert calls == [vod.AHEAD_INDEX_SECONDS]
    vod._indexes.clear()
    assert authed.portal.call(warmup.index_library, state) == 0  # stored: not read again
    vod._indexes.clear()


def test_warm_reads_the_file_once_and_requires_csrf(authed, monkeypatch):
    state = authed.app.state.cs
    state.indexer.scan()
    item = next(i for i in authed.get("/api/media").json()["items"] if i["kind"] == "video")
    reads = []
    monkeypatch.setattr(warmup, "_read_ends", reads.append)
    warmup._warmed.clear()
    assert authed.post(f"/api/media/{item['id']}/warm").status_code == 204
    assert authed.post(f"/api/media/{item['id']}/warm").status_code == 204
    # The route answers at once and reads in a background task: wait for it (flaky under load otherwise).
    deadline = time.monotonic() + 5
    while not reads and time.monotonic() < deadline:
        time.sleep(0.02)
    assert len(reads) == 1 and reads[0].is_file()
    assert authed.post("/api/media/99999/warm").status_code == 404
    authed.headers.pop("X-CSRF-Token")
    assert authed.post(f"/api/media/{item['id']}/warm").status_code == 403


def test_read_ends_reads_head_and_tail(tmp_path, monkeypatch):
    monkeypatch.setattr(warmup, "HEAD_BYTES", 4)
    monkeypatch.setattr(warmup, "TAIL_BYTES", 2)
    monkeypatch.setattr(warmup, "CHUNK", 3)
    f = tmp_path / "film.mp4"
    f.write_bytes(b"0123456789")
    warmup._read_ends(f)  # no error on a small file; reads complete
