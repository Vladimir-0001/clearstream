"""Scrub thumbnails (docs/TRICKPLAY.md): layout, BIF, rendering with ffmpeg, the API, budget and the queue."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import health, trickplay

HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg is not installed")


def make_video(path: Path, seconds: int = 65, size: str = "320x240") -> Path:
    """A small 4:3 test film with a keyframe every 2 s."""
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-f", "lavfi", "-i",  # noqa: S603, S607
                    f"testsrc2=s={size}:r=5:d={seconds}", "-c:v", "libx264", "-preset", "ultrafast", "-g", "10",
                    "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def image_size(path: Path) -> tuple[int, int]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",  # noqa: S603, S607
                          "-show_entries", "stream=width,height",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True).stdout
    w, h = out.strip().split(",")
    return int(w), int(h)


# ----- pure helpers


def test_tile_box_keeps_aspect_and_even_sizes() -> None:
    assert trickplay.tile_box(1920, 1080) == (320, 180)
    assert trickplay.tile_box(3840, 1600) == (320, 132)  # 2.40:1 scope film, letterboxed
    assert trickplay.tile_box(640, 480) == (240, 180)  # 4:3, pillarboxed
    assert trickplay.tile_box(None, None) == (320, 180)


def test_frame_position() -> None:
    assert trickplay.frame_position(0) == (0, 0, 0)
    assert trickplay.frame_position(6) == (0, 320, 180)
    assert trickplay.frame_position(24) == (0, 1280, 720)
    assert trickplay.frame_position(25) == (1, 0, 0)


def test_cache_key_follows_the_file() -> None:
    row = {"root_index": 0, "rel_path": "a.mkv", "size": 10, "mtime": 1.5}
    assert trickplay.cache_key(row) == trickplay.cache_key(dict(row))
    assert trickplay.cache_key(row) != trickplay.cache_key(row | {"mtime": 1.6})
    assert trickplay.cache_key(row) != trickplay.cache_key(row | {"size": 11})
    assert len(trickplay.cache_key(row)) == 32


def test_bif_roundtrip_and_layout() -> None:
    frames = [b"\xff\xd8one\xff\xd9", b"\xff\xd8two-two\xff\xd9", b"\xff\xd8three\xff\xd9"]
    data = trickplay.pack_bif(frames, 10)
    assert data[:8] == b"\x89BIF\r\n\x1a\n"
    assert int.from_bytes(data[8:12], "little") == 0  # version
    assert int.from_bytes(data[12:16], "little") == 3  # images
    assert int.from_bytes(data[16:20], "little") == 10_000  # timestamps are in units of 10 s
    assert data[20:64] == b"\0" * 44
    first_offset = int.from_bytes(data[68:72], "little")
    assert first_offset == 64 + 8 * 4 and data[first_offset:first_offset + 2] == b"\xff\xd8"
    assert data[64 + 24:64 + 28] == b"\xff\xff\xff\xff"  # end of index
    multiplier, entries = trickplay.read_bif(data)
    assert multiplier == 10_000
    assert entries == [(0, frames[0]), (1, frames[1]), (2, frames[2])]


def test_split_jpegs() -> None:
    blob = b"\xff\xd8a\xff\xd9\xff\xd8bb\xff\xd9"
    assert trickplay.split_jpegs(blob) == [b"\xff\xd8a\xff\xd9", b"\xff\xd8bb\xff\xd9"]


def fake_render(base: Path, key: str, size: int, age: float) -> Path:
    d = base / key
    d.mkdir(parents=True)
    (d / "0.jpg").write_bytes(b"x" * size)
    (d / "index.json").write_text(json.dumps({"version": trickplay.VERSION}))
    stamp = 1_700_000_000 - age
    os.utime(d / "index.json", (stamp, stamp))
    return d


def test_evict_least_recently_used_first(tmp_path: Path) -> None:
    old = fake_render(tmp_path, "old", 4000, 300)
    mid = fake_render(tmp_path, "mid", 4000, 200)
    new = fake_render(tmp_path, "new", 4000, 100)
    keep = fake_render(tmp_path, "keep", 4000, 400)  # oldest, but in use
    (tmp_path / "x.work").mkdir()  # a partial render is never evicted
    budget = trickplay.usage(tmp_path) - 5000
    freed = trickplay.evict(tmp_path, budget, keep={"keep"})
    assert freed >= 5000
    assert not old.exists() and not mid.exists() and new.exists() and keep.exists()
    assert (tmp_path / "x.work").exists()
    assert trickplay.evict(tmp_path, 10**9) == 0


def test_failed_marks_expire(tmp_path: Path) -> None:
    trickplay.mark_failed(tmp_path, "k", "No video track")
    assert trickplay.failed_reason(tmp_path, "k") == "No video track"
    stamp = 1_000_000
    os.utime(tmp_path / "failed" / "k", (stamp, stamp))
    assert trickplay.failed_reason(tmp_path, "k") is None
    trickplay.clean_stale(tmp_path)
    assert not (tmp_path / "failed" / "k").exists()


def test_chunk_args_cpu_and_gpu(tmp_path: Path) -> None:
    info = {"video": {"width": 3840, "height": 2160, "codec": "hevc", "pix_fmt": "yuv420p10le"}}
    cpu = trickplay.chunk_args(Path("/m/a.mkv"), 300, 30, 30, tmp_path, info, cuda=False)
    assert cpu[cpu.index("-skip_frame") + 1] == "nokey"  # keyframes only: a fraction of the decode work
    assert cpu[cpu.index("-ss") + 1] == "300.000" and cpu[cpu.index("-start_number") + 1] == "30"
    vf = cpu[cpu.index("-vf") + 1]
    assert vf.startswith("fps=fps=1/10:start_time=0:round=up,scale=320:180")
    gpu = trickplay.chunk_args(Path("/m/a.mkv"), 0, 30, 0, tmp_path, info, cuda=True)
    assert "-hwaccel" in gpu and "scale_cuda=320:180,hwdownload,format=p010le" in gpu[gpu.index("-vf") + 1]
    assert gpu.index("-hwaccel") < gpu.index("-i")


# ----- rendering with ffmpeg


@needs_ffmpeg
def test_render_sheets_and_bif(tmp_path: Path) -> None:
    video = make_video(tmp_path / "film.mp4", seconds=65)
    info = {"duration": 65.0, "video": {"width": 320, "height": 240}}
    r = trickplay.Renderer(tmp_path / "tp", "key1", video, info, cuda=False)
    final = asyncio.run(r.render())
    data = trickplay.manifest(final)
    assert data is not None
    assert data["count"] == 7 and data["sheets"] == 1 and data["interval"] == 10
    assert (data["columns"], data["rows"], data["width"], data["height"]) == (5, 5, 320, 180)
    assert image_size(final / "0.jpg") == (1600, 900)
    assert not (tmp_path / "tp" / "key1.work").exists()
    bif = trickplay.build_bif(final)
    multiplier, frames = trickplay.read_bif(bif.read_bytes())
    assert multiplier == 10_000 and [t for t, _ in frames] == list(range(7))
    assert all(f.startswith(b"\xff\xd8") and f.endswith(b"\xff\xd9") for _, f in frames)
    (tmp_path / "one.jpg").write_bytes(frames[3][1])
    assert image_size(tmp_path / "one.jpg") == (320, 180)


@needs_ffmpeg
def test_render_stops_when_someone_watches_and_resumes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trickplay, "CHUNK_FRAMES", 3)
    monkeypatch.setattr(trickplay, "BUSY_CHECK", 0.005)
    video = make_video(tmp_path / "film.mp4", seconds=65)
    info = {"duration": 65.0, "video": {"width": 320, "height": 240}}
    work = tmp_path / "tp" / "key.work"
    # A viewer arrives once the first chunk is done: the second chunk's ffmpeg is stopped at once.
    r = trickplay.Renderer(tmp_path / "tp", "key", video, info, cuda=False,
                           busy=lambda: "someone is watching" if (work / "chunk-0.done").exists() else None)
    with pytest.raises(trickplay.Deferred, match="someone is watching"):
        asyncio.run(r.render())
    assert (work / "chunk-0.done").exists() and not (work / "chunk-1.done").exists()
    assert not (tmp_path / "tp" / "key").exists()
    # The next idle period resumes after the finished chunk.
    resumed = trickplay.Renderer(tmp_path / "tp", "key", video, info, cuda=False)
    rendered: list[int] = []
    original = resumed._chunk

    async def chunk(c: int) -> None:
        rendered.append(c)
        await original(c)

    monkeypatch.setattr(resumed, "_chunk", chunk)
    final = asyncio.run(resumed.render())
    assert rendered == [1, 2]  # 7 frames in chunks of 3; chunk 0 was kept
    assert trickplay.manifest(final)["count"] == 7
    assert not work.exists()


@needs_ffmpeg
def test_gpu_failure_falls_back_to_cpu(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.gpu.cuda_input", lambda: ["-hwaccel", "no-such-hwaccel"])
    video = make_video(tmp_path / "film.mp4", seconds=25)
    info = {"duration": 25.0, "video": {"width": 320, "height": 240, "pix_fmt": "yuv420p"}}
    r = trickplay.Renderer(tmp_path / "tp", "k", video, info, cuda=True)
    final = asyncio.run(r.render())
    data = trickplay.manifest(final)
    assert data["count"] == 3 and data["encoder"] == "cpu"


@needs_ffmpeg
def test_unreadable_file_is_unavailable(tmp_path: Path) -> None:
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video" * 100)
    r = trickplay.Renderer(tmp_path / "tp", "k", bad, {"duration": 30.0, "video": {}}, cuda=False)
    with pytest.raises(trickplay.Unavailable):
        asyncio.run(r.render())


# ----- API and service


@pytest.fixture
def library(authed: TestClient, settings: Any, media_root: Path) -> dict[str, Any]:
    if not HAVE_FFMPEG:
        pytest.skip("ffmpeg is not installed")
    make_video(media_root / "Films" / "Clock (2026)" / "Clock.mp4", seconds=65)
    state = authed.app.state.cs
    state.indexer.scan()
    with state.db.connect() as conn:
        rows = {r["rel_path"]: dict(r) for r in conn.execute("SELECT * FROM media")}
    return {"state": state, "film": rows["Films/Clock (2026)/Clock.mp4"], "audio": rows["Music/track.mp3"]}


def test_trickplay_needs_a_session(client: TestClient) -> None:
    assert client.get("/api/media/1/trickplay.json").status_code == 401
    assert client.get("/api/media/1/trickplay/abc/0.jpg").status_code == 401


def test_trickplay_flow(authed: TestClient, library: dict[str, Any]) -> None:
    state, film = library["state"], library["film"]
    first = authed.get(f"/api/media/{film['id']}/trickplay.json")
    assert first.status_code == 202 and first.json()["status"] == "queued"
    assert first.headers["Retry-After"] == "60"
    svc = trickplay.service(state)
    assert film["id"] in svc.wanted  # opening a film puts it at the front of the queue

    asyncio.run(svc.render(film, opened=True))
    ready = authed.get(f"/api/media/{film['id']}/trickplay.json")
    assert ready.status_code == 200, ready.text
    body = ready.json()
    assert body["count"] == 7 and body["interval"] == 10 and body["columns"] == 5 and body["rows"] == 5
    key = trickplay.cache_key(film)
    assert body["sheets"] == [f"/api/media/{film['id']}/trickplay/{key}/0.jpg"]
    assert body["bif"] == f"/api/media/{film['id']}/trickplay/{key}/hd.bif"
    assert ready.headers["Cache-Control"] == "private, no-cache"

    sheet = authed.get(body["sheets"][0])
    assert sheet.status_code == 200 and sheet.headers["content-type"] == "image/jpeg"
    assert sheet.headers["Cache-Control"] == "private, max-age=31536000, immutable"
    assert "content-encoding" not in sheet.headers
    bif = authed.get(body["bif"])
    assert bif.status_code == 200 and len(trickplay.read_bif(bif.content)[1]) == 7

    assert authed.get(f"/api/media/{film['id']}/trickplay/{'0' * 32}/0.jpg").status_code == 404  # stale key
    assert authed.get(f"/api/media/{film['id']}/trickplay/{key}/1.jpg").status_code == 404
    assert authed.get(f"/api/media/{film['id']}/trickplay/{key}/index.json").status_code == 404
    assert authed.get(f"/api/media/{film['id']}/trickplay/{key}/..%2F..%2Fx.jpg").status_code == 404


def test_audio_and_unknown_media_have_none(authed: TestClient, library: dict[str, Any]) -> None:
    assert authed.get(f"/api/media/{library['audio']['id']}/trickplay.json").status_code == 404
    assert authed.get("/api/media/99999/trickplay.json").status_code == 404


def test_failed_files_answer_404(authed: TestClient, library: dict[str, Any]) -> None:
    state, film = library["state"], library["film"]
    trickplay.mark_failed(trickplay.root(state.settings), trickplay.cache_key(film), "No video track")
    resp = authed.get(f"/api/media/{film['id']}/trickplay.json")
    assert resp.status_code == 404 and "No video track" in resp.json()["detail"]


def test_switched_off(make_client: Any, settings: Any) -> None:
    from tests.conftest import login

    c = make_client(settings.model_copy(update={"trickplay_enabled": False}))
    login(c)
    assert c.get("/api/media/1/trickplay.json").status_code == 404


def test_queue_order_and_sweep(authed: TestClient, library: dict[str, Any], media_root: Path,
                               monkeypatch: pytest.MonkeyPatch) -> None:
    state, film = library["state"], library["film"]
    make_video(media_root / "Films" / "Other.mp4", seconds=15)
    state.indexer.scan()
    svc = trickplay.service(state)
    with state.db.connect() as conn:
        other = dict(conn.execute("SELECT * FROM media WHERE rel_path = 'Films/Other.mp4'").fetchone())
    # The sweep takes the newest file; a file someone opened jumps the queue.
    assert svc._next()[0]["id"] in {film["id"], other["id"]}
    svc.want(film["id"])
    assert svc._next() == (svc._next()[0], True) and svc._next()[0]["id"] == film["id"]

    monkeypatch.setattr(health, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(trickplay, "PAUSE_SECONDS", 0)
    rendered = asyncio.run(svc.run_once())
    assert rendered == 2
    assert svc._next() is None and not svc.wanted


def test_sweep_never_evicts_but_opened_files_do(authed: TestClient, library: dict[str, Any],
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    state, film = library["state"], library["film"]
    base = trickplay.root(state.settings)
    monkeypatch.setattr(state.settings, "trickplay_budget_mb", 16)
    filler = fake_render(base, "someone-elses", 0, 10)
    with open(filler / "0.jpg", "r+b") as fh:
        fh.truncate(16 * 1024**2)  # sparse: the budget counts it, the disk does not
    svc = trickplay.service(state)
    assert asyncio.run(svc.render(film, opened=False)) is None  # the sweep stops at a full budget
    assert filler.exists()
    assert asyncio.run(svc.render(film, opened=True)) is not None  # a viewer's file evicts the oldest
    assert not filler.exists()


def test_busy_defers_the_queue(authed: TestClient, library: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    state, film = library["state"], library["film"]
    svc = trickplay.service(state)
    svc.want(film["id"])
    monkeypatch.setattr(health, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(trickplay, "BUSY_WAIT", 0.01)
    calls = {"n": 0}

    def busy(_state: Any) -> str | None:
        calls["n"] += 1
        return "someone is watching" if calls["n"] < 3 else None

    monkeypatch.setattr(health, "busy", busy)
    monkeypatch.setattr(trickplay, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(state.settings, "trickplay_sweep", False)
    assert asyncio.run(svc.run_once()) == 1
    assert calls["n"] >= 3
