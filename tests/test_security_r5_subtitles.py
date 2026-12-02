"""Round-5 security review (docs/SECURITY.md, "Round 5"): whole-file subtitle reads and the track list's ffprobes are
capped. A member asking for ``e0.vtt`` (no ``at``) of one media id after another started one full read of a film per
file, all at once (each may run for size / EXTRACT_RATE seconds, about 67 min for a 60 GB remux)."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from app import subtitles


@pytest.fixture
def films(tmp_path, monkeypatch):
    monkeypatch.setattr(subtitles, "tracks", lambda path: [{"id": "e0"}])
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    monkeypatch.setattr(subtitles, "_inflight", {})
    monkeypatch.setattr(subtitles, "_started_by", {})
    monkeypatch.setattr(subtitles, "_failed", {})
    monkeypatch.setattr(subtitles, "PARTIAL_AFTER", 0.05)
    out = []
    for i in range(5):
        src = tmp_path / f"film{i}.mkv"
        src.write_bytes(b"\0" * (1024 + i))
        out.append(src)
    return out


def _counting(monkeypatch, hold: asyncio.Event | None = None, seconds: float = 0.05):
    running, peak, runs = [0], [0], []

    async def extract_all(exe, path, st, cache_root, numbers):
        runs.append(path.name)
        running[0] += 1
        peak[0] = max(peak[0], running[0])
        try:
            if hold is not None:
                await hold.wait()
            else:
                await asyncio.sleep(seconds)
        finally:
            running[0] -= 1
        cache_root.mkdir(parents=True, exist_ok=True)
        (cache_root / subtitles._cache_name(path, st, "e0")).write_bytes(b"WEBVTT\n\n")

    monkeypatch.setattr(subtitles, "_extract_all", extract_all)
    return peak, runs


def test_whole_file_reads_run_at_most_whole_reads_at_once_for_everyone(films, tmp_path, monkeypatch):
    peak, runs = _counting(monkeypatch)

    async def run():
        tasks = [subtitles._extraction("/usr/bin/ffmpeg", f, f.stat(), tmp_path / "cache", [0]) for f in films]
        await asyncio.gather(*tasks)

    asyncio.run(run())
    assert len(runs) == len(films), "every file is still read, one after another"
    assert peak[0] == subtitles.WHOLE_READS == 2  # was 5: one ffmpeg per file, all at once


def test_an_account_may_have_two_new_whole_reads_unfinished_then_gets_a_busy_answer(films, tmp_path, monkeypatch):
    hold = asyncio.Event()
    _peak, runs = _counting(monkeypatch, hold)
    cache = tmp_path / "cache"

    async def run():
        first = await subtitles.vtt(films[0], "e0", cache, owner="rowan")
        await subtitles.vtt(films[1], "e0", cache, owner="rowan")
        with pytest.raises(subtitles.Busy) as busy:
            await subtitles.vtt(films[2], "e0", cache, owner="rowan")
        again = await subtitles.vtt(films[0], "e0", cache, owner="rowan")  # joining its own read is free
        other = await subtitles.vtt(films[2], "e0", cache, owner="sister")  # another account is not held up
        hold.set()
        await asyncio.gather(*subtitles._inflight.values())
        after = await subtitles.vtt(films[3], "e0", cache, owner="rowan")  # its reads finished: it may again
        return first, again, other, after, busy.value

    first, again, other, after, busy = asyncio.run(run())
    assert all(subtitles.PARTIAL_NOTE in body for body in (first, again, other))
    assert after == b"WEBVTT\n\n"
    assert busy.retry_after == subtitles.BUSY_RETRY_AFTER
    assert sorted(runs) == ["film0.mkv", "film1.mkv", "film2.mkv", "film3.mkv"]
    assert subtitles._started_by == {}, "finished reads are forgotten"


def test_instant_windows_still_answer_for_an_account_at_its_limit(films, tmp_path, monkeypatch):
    hold = asyncio.Event()
    _peak, runs = _counting(monkeypatch, hold)

    async def read_window(exe, path, number, window, low):
        window.raw += b"WEBVTT\n\n00:01:45.000 --> 00:01:46.000\nNear the playhead\n\n"
        window.read_to = window.end
        window.done = True
        window.notify()

    monkeypatch.setattr(subtitles, "_read_window", read_window)
    cache = tmp_path / "cache"

    async def run():
        await subtitles.vtt(films[0], "e0", cache, owner="rowan")
        await subtitles.vtt(films[1], "e0", cache, owner="rowan")
        body = await subtitles.vtt(films[2], "e0", cache, at=100.0, owner="rowan")
        await asyncio.sleep(0.05)  # start_whole runs once the window is read
        whole_of_third = subtitles._cache_name(films[2], films[2].stat(), "all") in subtitles._inflight
        hold.set()
        await asyncio.gather(*subtitles._inflight.values())
        return body, whole_of_third

    body, whole_of_third = asyncio.run(run())
    assert b"Near the playhead" in body, "the at= window answers whatever the account's whole reads"
    assert not whole_of_third and "film2.mkv" not in runs, "no third whole read for that account"


def test_the_route_answers_503_with_retry_after_past_the_limit(authed, monkeypatch):
    authed.app.state.cs.indexer.scan()
    item = next(i for i in authed.get("/api/media").json()["items"] if i["kind"] == "video")

    async def busy(*args, **kwargs):
        raise subtitles.Busy()

    monkeypatch.setattr(subtitles, "vtt", busy)
    res = authed.get(f"/api/media/{item['id']}/subtitles/e0.vtt")
    assert res.status_code == 503 and res.headers["retry-after"] == str(subtitles.BUSY_RETRY_AFTER)
    assert "busy" in res.json()["detail"]


def test_the_track_list_runs_at_most_probe_runs_ffprobes_at_once(tmp_path, monkeypatch):
    files = []
    for i in range(6):
        f = tmp_path / f"f{i}.mkv"
        f.write_bytes(b"\0" * 64)
        files.append(f)
    running, peak, lock = [0], [0], threading.Lock()

    def ffprobe(path):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.05)
        with lock:
            running[0] -= 1
        return {"streams": [{"index": 2, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "eng"}}]}

    monkeypatch.setattr(subtitles.transcode, "_run_ffprobe", ffprobe)
    threads = [threading.Thread(target=subtitles.tracks, args=(f,)) for f in files]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert peak[0] == subtitles.PROBE_RUNS == 2  # was 6

    # One that waits longer than PROBE_QUEUE_WAIT is refused (the route says 503), never queued for good.
    monkeypatch.setattr(subtitles, "PROBE_QUEUE_WAIT", 0.01)
    for _ in range(subtitles.PROBE_RUNS):
        subtitles._probe_runs.acquire()
    try:
        with pytest.raises(subtitles.Busy):
            subtitles.tracks(files[0])
    finally:
        for _ in range(subtitles.PROBE_RUNS):
            subtitles._probe_runs.release()
