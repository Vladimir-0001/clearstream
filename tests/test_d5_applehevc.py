"""Day 5, apple-hevc team (docs/IOS-PLAYBACK.md "Day 5: Apple and MP4 HEVC"): copied HEVC from an MP4 never played on
the owner's iPhone, through either Apple engine, even with day 1's rebuilt hvcC, while copied HEVC from MKV did.
An Apple client now gets such a file re-encoded from the first session; MKV HEVC and every other client keep the copy.
A file the player reports Apple refused is re-encoded for Apple from then on (``copy_refused``)."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import gpu, transcode, vod
from app.routers import media
from tests.test_p0_hvcc import _hev1_mp4
from tests.test_transcode import MKV, MP4

# The owner's iPhone app (production diagnostic, 2026-11-21): a WKWebView, no "Safari" in it.
IPHONE_APP = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
              "Mobile/15E148")
APPLE = {
    "iphone app": IPHONE_APP,
    "safari ios": IPHONE_APP + " Version/18.7 Mobile/15E148 Safari/604.1",
    "chrome ios": ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
                   "CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1"),
    "ipad": ("Mozilla/5.0 (iPad; CPU OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.7 "
             "Mobile/15E148 Safari/604.1"),
    # Safari on a Mac, and an iPad asking for the desktop site
    "safari mac": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) "
                   "Version/18.1 Safari/605.1.15"),
}
CHROME_MAC = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0.0.0 Safari/537.36")
OTHERS = {
    "chrome mac": CHROME_MAC,
    "edge mac": CHROME_MAC + " Edg/131.0.0.0",
    "electron mac": CHROME_MAC.replace(" Safari/537.36", " Electron/33.2.0 Safari/537.36"),
    "firefox mac": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:133.0) Gecko/20100101 Firefox/133.0",
    "chrome windows": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/131.0.0.0 Safari/537.36"),
    "chrome android": ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/131.0.0.0 Mobile Safari/537.36"),
    "android tv app": "okhttp/4.12.0",
    "roku": "Roku/DVP-14.0 (14.0.4.5234-46)",
    "test client": "testclient",
    "none": None,
}


def _hevc_raw(fmt: str, tag: str) -> dict[str, Any]:
    """ffprobe's answer for the owner's film: HEVC Main10 with 5.1 AAC (so never "direct")."""
    return {"format": {"format_name": fmt, "duration": "5844.2"}, "streams": [
        {"codec_type": "video", "codec_name": "hevc", "codec_tag_string": tag, "pix_fmt": "yuv420p10le",
         "width": 1920, "height": 872, "avg_frame_rate": "24000/1001"},
        {"codec_type": "audio", "codec_name": "aac", "profile": "LC", "channels": 6, "index": 1,
         "tags": {"language": "eng"}, "disposition": {"default": 1}}]}


HEV1_MP4 = _hevc_raw(MP4, "hev1")
HEVC_MKV = _hevc_raw(MKV, "[0][0][0][0]")


@pytest.mark.parametrize("ua", APPLE.values(), ids=APPLE.keys())
def test_apple_engines_are_recognised(ua: str) -> None:
    assert transcode.apple_client(ua)


@pytest.mark.parametrize("ua", OTHERS.values(), ids=OTHERS.keys())
def test_other_engines_are_not(ua: str | None) -> None:
    assert not transcode.apple_client(ua)


@pytest.mark.parametrize("name", ["Quiet.Lodger.2026.mp4", "film.M4V", "clip.mov", "http://127.0.0.1:9/gate/abc.mp4"])
def test_an_apple_client_reencodes_hevc_from_an_mp4(name: str) -> None:
    stored = transcode.plan(HEV1_MP4, "video/mp4", hevc=True)
    assert stored["copy_video"] and stored["mode"] == "remux", "the stored plan copies, for clients that play it"
    info = transcode.for_client(stored, name, apple=True)
    assert not info["copy_video"] and info["mode"] == "transcode" and info["apple_reencode"] == "hevc_mp4"
    assert info["reason"] == transcode.APPLE_HEVC_MP4
    assert stored["copy_video"], "the shared cached plan is not changed"
    # ... so every output re-encodes the picture to H.264 (NVENC on the GPU, as the player's forced re-encode)
    for encoder, codec in ((gpu.CPU, "libx264"), (gpu.CUDA, "h264_nvenc")):
        args = transcode.hls_args(name, info, 264.0, 0, Path("out"), encoder=encoder)
        assert "copy" not in args[args.index("-c:v") + 1] and "-tag:v" not in args and "-bsf:v" not in args
        assert codec in args[args.index("-c:v") + 1] or codec in args, (encoder, args)


def test_an_apple_client_keeps_copying_hevc_from_an_mkv() -> None:
    stored = transcode.plan(HEVC_MKV, "video/x-matroska", hevc=True)
    assert transcode.for_client(stored, "Mr.Halfway.S01E01.mkv", apple=True) is stored
    args = transcode.hls_args("Mr.Halfway.S01E01.mkv", stored, 30, 0, Path("out"))
    assert args[args.index("-c:v") + 1] == "copy" and args[args.index("-tag:v") + 1] == "hvc1"


def test_other_clients_are_unchanged() -> None:
    stored = transcode.plan(HEV1_MP4, "video/mp4", hevc=True)
    assert transcode.for_client(stored, "Quiet.Lodger.2026.mp4", apple=False) is stored
    h264 = transcode.plan({**HEV1_MP4, "streams": [{**HEV1_MP4["streams"][0], "codec_name": "h264",
                                                     "pix_fmt": "yuv420p"}, HEV1_MP4["streams"][1]]}, "video/mp4")
    assert transcode.for_client(h264, "film.mp4", apple=True) is h264, "copied H.264 from MP4 plays on Apple"
    no_hevc = transcode.plan(HEV1_MP4, "video/mp4")  # no hevc=true: converted already
    assert transcode.for_client(no_hevc, "film.mp4", apple=True) is no_hevc


def test_an_hvc1_mp4_safari_opens_as_it_is_stays_direct() -> None:
    # An iPhone's own recording: hvc1 in MP4 with stereo AAC is played as the file itself, as before; only a
    # conversion of it (the greedy cache's fragments) re-encodes.
    raw = _hevc_raw(MP4, "hvc1")
    raw["streams"][1]["channels"] = 2
    stored = transcode.plan(raw, "video/mp4", hevc=True)
    assert stored["mode"] == "direct"
    info = transcode.for_client(stored, "IMG_0001.MOV", apple=True)
    assert info["mode"] == "direct" and not info["copy_video"]


def test_a_refused_file_is_reencoded_for_apple_whatever_it_is() -> None:
    # The mark is when it was made (day-5 review: it expires after 30 days; tests/test_d5_review.py).
    stored = transcode.plan(HEVC_MKV, "video/x-matroska", hevc=True) | {transcode.APPLE_REFUSED: time.time()}
    info = transcode.for_client(stored, "Mr.Halfway.S01E01.mkv", apple=True)
    assert not info["copy_video"] and info["apple_reencode"] == "refused" and info["mode"] == "transcode"
    assert transcode.for_client(stored, "Mr.Halfway.S01E01.mkv", apple=False) is stored


# ----- through the routes, with the plans production has stored (copy_video true, written before this rule)

@pytest.fixture
def films(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, dict[str, int]]:
    root = Path(authed.app.state.cs.settings.downloads_dir)  # type: ignore[attr-defined]
    (root / "Quiet.Lodger.2026.1080p.WEBRip.x265.10bit.AAC5.1.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes(64))
    (root / "Mr.Halfway.S01E01.1080p.x265.mkv").write_bytes(b"\x1a\x45\xdf\xa3" + bytes(64))
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    monkeypatch.setattr(transcode, "available", lambda: True)
    transcode._probe_cache.clear()
    state = authed.app.state.cs  # type: ignore[attr-defined]
    ids = {}
    for name, raw in (("Quiet.Lodger", HEV1_MP4), ("Mr.Halfway", HEVC_MKV)):
        mid = authed.get("/api/media", params={"q": name}).json()["items"][0]["id"]
        path, row = media._resolve(state, mid)
        for hevc in (False, True):  # stored as before day 5; ffprobe is never run again
            key = (str(path), int(row["size"]), float(row["mtime"]), str(row["mime"]), hevc)
            transcode._store_plan(state.db, key, transcode.plan(raw, str(row["mime"]), hevc=hevc))
        ids[name] = mid

    def no_ffprobe(_path: Any) -> dict[str, Any]:
        raise AssertionError("the stored plan should answer")

    monkeypatch.setattr(transcode, "_run_ffprobe", no_ffprobe)
    return authed, ids


def _starts(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    seen: list[tuple[str, bool]] = []

    async def fake_event(path: Path, info: dict[str, Any], *a: Any, **k: Any) -> Any:
        seen.append(("event", info["copy_video"]))
        raise transcode.TranscodeBusy("stop here")

    async def fake_vod(path: Path, info: dict[str, Any], *a: Any, **k: Any) -> Any:
        seen.append(("vod", info["copy_video"]))
        raise transcode.TranscodeBusy("stop here")

    monkeypatch.setattr(transcode, "start_hls", fake_event)
    monkeypatch.setattr(vod, "start", fake_vod)
    return seen


def test_routes_reencode_the_mp4_film_for_apple_only(films, monkeypatch) -> None:
    client, ids = films
    seen = _starts(client, monkeypatch)
    film = ids["Quiet.Lodger"]
    for ua in (IPHONE_APP, CHROME_MAC):
        headers = {"User-Agent": ua}
        for native_vod in ("false", "true"):
            assert client.get(f"/api/media/{film}/hls", headers=headers,
                              params={"start": 264, "hevc": "true", "native_vod": native_vod}).status_code == 503
    assert seen == [("event", False), ("vod", False), ("event", True), ("vod", True)]
    apple = client.get(f"/api/media/{film}/playback-info?hevc=true", headers={"User-Agent": IPHONE_APP}).json()
    other = client.get(f"/api/media/{film}/playback-info?hevc=true", headers={"User-Agent": CHROME_MAC}).json()
    assert (apple["mode"], apple["apple_reencode"], apple["reason"]) == ("transcode", "hevc_mp4", transcode.APPLE_HEVC_MP4)
    assert other["mode"] == "remux" and "apple_reencode" not in other and "copy_video" not in apple
    # the stored plans are untouched: other clients keep copying
    state = client.app.state.cs  # type: ignore[attr-defined]
    path, row = media._resolve(state, film)
    stored = transcode._load_plan(state.db, (str(path), int(row["size"]), float(row["mtime"]), str(row["mime"]), True))
    assert stored and stored["copy_video"]


def test_routes_keep_copying_the_mkv_film_for_apple(films, monkeypatch) -> None:
    client, ids = films
    seen = _starts(client, monkeypatch)
    for native_vod in ("false", "true"):
        assert client.get(f"/api/media/{ids['Mr.Halfway']}/hls", headers={"User-Agent": IPHONE_APP},
                          params={"hevc": "true", "native_vod": native_vod}).status_code == 503
    assert seen == [("event", True), ("vod", True)]


def test_copy_refused_from_apple_marks_the_file_for_apple(films, monkeypatch) -> None:
    client, ids = films
    seen = _starts(client, monkeypatch)
    show = ids["Mr.Halfway"]
    report = {"event": "copy_refused", "mode": "remux", "native": True, "engine": "native", "position": 264}
    # from another engine it is logged only
    assert client.post(f"/api/media/{show}/diagnostic", json=report, headers={"User-Agent": CHROME_MAC}).status_code == 204
    client.get(f"/api/media/{show}/hls", headers={"User-Agent": IPHONE_APP}, params={"hevc": "true", "native_vod": "true"})
    assert client.post(f"/api/media/{show}/diagnostic", json=report, headers={"User-Agent": IPHONE_APP}).status_code == 204
    for ua in (IPHONE_APP, CHROME_MAC):
        client.get(f"/api/media/{show}/hls", headers={"User-Agent": ua}, params={"hevc": "true", "native_vod": "true"})
    assert seen == [("vod", True), ("vod", False), ("vod", True)]
    info = client.get(f"/api/media/{show}/playback-info?hevc=true", headers={"User-Agent": IPHONE_APP}).json()
    assert (info["mode"], info["apple_reencode"]) == ("transcode", "refused")
    # kept across a restart (both stored variants), and forgotten for a changed file
    transcode._probe_cache.clear()
    client.get(f"/api/media/{show}/hls", headers={"User-Agent": IPHONE_APP}, params={"hevc": "true", "native_vod": "true"})
    assert seen[-1] == ("vod", False)
    state = client.app.state.cs  # type: ignore[attr-defined]
    path, row = media._resolve(state, show)
    stamp, mime = (int(row["size"]), float(row["mtime"])), str(row["mime"])
    assert all(transcode._load_plan(state.db, k)[transcode.APPLE_REFUSED] for k in transcode._stored_keys(path, stamp, mime))
    assert not transcode.refuse_copy(path, (stamp[0] + 1, stamp[1]), mime, state.db, account="admin").marks, \
        "a new version is not marked"


def test_copy_refused_is_a_bounded_report(films) -> None:
    client, ids = films
    assert client.post(f"/api/media/{ids['Mr.Halfway']}/diagnostic", json={"event": "copy_refused", "damaged_at": 3},
                       headers={"User-Agent": IPHONE_APP}).status_code == 422
    assert client.post("/api/media/999999/diagnostic", json={"event": "copy_refused"},
                       headers={"User-Agent": IPHONE_APP}).status_code == 404


# ----- real FFmpeg: the Apple plan of a hev1 MP4 serves H.264 from the first native-VOD fragment

@pytest.mark.anyio
@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
async def test_native_vod_for_apple_serves_h264_from_a_hev1_mp4(tmp_path: Path) -> None:
    src = tmp_path / "Quiet.Lodger.mp4"
    await asyncio.to_thread(_hev1_mp4, src)
    assert (await transcode.probe(src, "video/mp4", hevc=True))["copy_video"], "other clients still copy"
    info = await transcode.probe(src, "video/mp4", hevc=True, apple=True)
    assert not info["copy_video"]
    session = await vod.start(src, info, 9, 0, tmp_path / "hls")
    try:
        index = next(i for i, b in enumerate(session.boundaries) if b > 9) - 1
        init = await vod.file(session, f"init{index:05d}.mp4")
        fragment = await vod.file(session, f"seg{index:05d}.m4s")
        assert b"avc1" in init and b"hvc1" not in init and b"hev1" not in init
        joined = tmp_path / "fragment.mp4"
        joined.write_bytes(init + fragment)
        probe = await asyncio.to_thread(subprocess.run, [
            shutil.which("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name",
            "-of", "csv=p=0", str(joined)], capture_output=True, text=True)
        assert probe.stdout.strip() == "h264"
    finally:
        await vod.stop(session.id)
