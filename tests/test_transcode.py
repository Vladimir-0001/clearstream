"""Playback planning and on-the-fly conversion endpoints (ffmpeg is faked; no binaries required)."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import transcode


def _probe(fmt: str, vcodec: str | None = "h264", pix: str = "yuv420p", audio: list[tuple[str, int]] | None = None,
           height: int = 1080) -> dict[str, Any]:
    streams: list[dict[str, Any]] = []
    if vcodec:
        streams.append({"codec_type": "video", "codec_name": vcodec, "pix_fmt": pix, "width": 1920, "height": height})
    for i, (codec, channels) in enumerate(audio if audio is not None else [("aac", 2)]):
        streams.append({"codec_type": "audio", "codec_name": codec, "channels": channels,
                        "tags": {"language": "eng"}, "disposition": {"default": int(i == 0)}})
    return {"format": {"format_name": fmt, "duration": "1234.5"}, "streams": streams}


MP4 = "mov,mp4,m4a,3gp,3g2,mj2"
MKV = "matroska,webm"


@pytest.mark.parametrize(
    ("raw", "mime", "mode"),
    [
        (_probe(MP4), "video/mp4", "direct"),
        (_probe(MKV), "video/x-matroska", "remux"),  # browsers can't open MKV
        (_probe(MP4, audio=[("eac3", 6)]), "video/mp4", "remux"),  # Dolby audio: convert audio only
        (_probe(MP4, audio=[("aac", 6)]), "video/mp4", "remux"),  # normalize surround for the browser
        (_probe(MP4, audio=[("opus", 2)]), "video/mp4", "remux"),  # MP4 audio differs across Apple releases
        (_probe(MP4, audio=[("aac", 2), ("aac", 2)]), "video/mp4", "remux"),  # track switching needs ffmpeg
        (_probe(MKV, vcodec="hevc"), "video/x-matroska", "transcode"),
        (_probe(MP4, pix="yuv420p10le"), "video/mp4", "transcode"),  # 10-bit H.264
        (_probe("avi", vcodec="mpeg4", audio=[("mp3", 2)]), "video/x-msvideo", "transcode"),
    ],
)
def test_plan_picks_cheapest_mode(raw: dict[str, Any], mime: str, mode: str) -> None:
    info = transcode.plan(raw, mime)
    assert info["mode"] == mode
    assert info["duration"] == 1234.5
    assert info["copy_video"] is (mode != "transcode")


@pytest.mark.parametrize("duration", ["NaN", "Infinity", "-Infinity", "0", "-5", "N/A"])
def test_probe_rejects_nonfinite_and_invalid_durations(duration: str) -> None:
    raw = _probe(MKV)
    raw["format"]["duration"] = duration
    assert transcode.plan(raw, "video/x-matroska")["duration"] is None


def test_probe_uses_video_duration_when_container_duration_is_invalid() -> None:
    raw = _probe(MKV)
    raw["format"]["duration"] = "Infinity"
    raw["streams"][0]["duration"] = "123.5"
    assert transcode.plan(raw, "video/x-matroska")["duration"] == 123.5


def test_ffmpeg_args_copy_and_encode(tmp_path: Path) -> None:
    src = tmp_path / "a.mkv"
    remux = transcode.ffmpeg_args(src, transcode.plan(_probe(MKV, audio=[("ac3", 6)]), "video/x-matroska"), 0, 0)
    assert remux[remux.index("-c:v") + 1] == "copy" and remux[remux.index("-c:a") + 1] == "aac"
    assert "-ss" not in remux and remux[-1] == "pipe:1" and "frag_keyframe+empty_moov+default_base_moof" in remux

    info = transcode.plan(_probe(MKV, vcodec="hevc", height=2160, audio=[("aac", 2), ("dts", 6)]), "video/x-matroska")
    enc = transcode.ffmpeg_args(src, info, 90.5, 1)
    assert enc[enc.index("-ss") + 1] == "90.500" and enc.index("-ss") < enc.index("-i")  # fast input seek
    assert enc[enc.index("-c:v") + 1] == "libx264"
    assert enc[enc.index("-vf") + 1] == "scale=w=1920:h=1080:force_original_aspect_ratio=decrease:force_divisible_by=2"
    assert "0:a:1?" in enc and enc[enc.index("-c:a") + 1] == "aac"


def test_hls_args_write_event_playlist_of_fmp4_segments(tmp_path: Path) -> None:
    info = transcode.plan(_probe(MKV, vcodec="hevc", pix="yuv420p10le", audio=[("truehd", 8)]), "video/x-matroska",
                          hevc=True)
    args = transcode.hls_args(tmp_path / "a.mkv", info, 12, 0, tmp_path / "session")
    assert args[args.index("-ss") + 1] == "12.000" and args[args.index("-c:v") + 1] == "copy"
    assert args[args.index("-tag:v") + 1] == "hvc1" and args[args.index("-c:a") + 1] == "aac"
    assert args[args.index("-f") + 1] == "hls" and args[args.index("-hls_segment_type") + 1] == "fmp4"
    assert args[args.index("-hls_playlist_type") + 1] == "event"
    assert "temp_file" in args[args.index("-hls_flags") + 1]
    assert args[-1] == str(tmp_path / "session" / "index.m3u8")
    assert "pipe:1" not in args and "-movflags" not in args


def test_hls_converts_mp3_audio_that_progressive_copies(tmp_path: Path) -> None:
    # Copied video: a re-encoded picture encodes its audio in both outputs (day 4, test_d4_conversion.py).
    info = transcode.plan(_probe(MKV, vcodec="h264", audio=[("mp3", 2)]), "video/x-msvideo")
    assert transcode.ffmpeg_args(tmp_path / "a.avi", info, 0, 0)[-12:].count("copy") >= 1
    args = transcode.hls_args(tmp_path / "a.avi", info, 0, 0, tmp_path / "session")
    assert args[args.index("-c:a") + 1] == "aac" and args.count("-c:a") == 1


def test_apple_hevc_remux_preserves_video_and_converts_truehd(tmp_path: Path) -> None:
    raw = _probe(MKV, vcodec="hevc", pix="yuv420p10le", height=2160, audio=[("truehd", 8)])
    assert transcode.plan(raw, "video/x-matroska")["mode"] == "transcode"
    info = transcode.plan(raw, "video/x-matroska", hevc=True)
    assert info["mode"] == "remux" and info["copy_video"]
    args = transcode.ffmpeg_args(tmp_path / "hdr.mkv", info, 0, 0)
    assert args[args.index("-c:v") + 1] == "copy"
    assert args[args.index("-tag:v") + 1] == "hvc1"
    assert args[args.index("-c:a") + 1] == "aac"
    assert args[args.index("-profile:a") + 1] == "aac_low"
    assert args[args.index("-ac") + 1] == "2"
    assert args[args.index("-ar") + 1] == "48000"
    assert "-vf" not in args  # preserve 4K/HDR; do not scale or re-encode


@pytest.mark.parametrize(("tag", "mode"), [("hvc1", "direct"), ("hev1", "remux")])
def test_hevc_mp4_sample_entry(tag: str, mode: str) -> None:
    raw = _probe(MP4, vcodec="hevc", pix="yuv420p10le")
    raw["streams"][0]["codec_tag_string"] = tag
    assert transcode.plan(raw, "video/mp4", hevc=True)["mode"] == mode
    assert transcode.plan(raw, "video/mp4")["mode"] == "transcode"


def test_nonstandard_aac_profile_is_normalized(tmp_path: Path) -> None:
    raw = _probe(MP4)
    raw["streams"][1]["profile"] = "Main"
    info = transcode.plan(raw, "video/mp4")
    assert info["mode"] == "remux"
    args = transcode.ffmpeg_args(tmp_path / "a.mp4", info, 0, 0)
    assert args[args.index("-c:a") + 1] == "aac"


@pytest.mark.anyio
async def test_probe_cache_separates_client_capabilities(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "hevc.mkv"
    path.write_bytes(b"test")
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _: _probe(MKV, vcodec="hevc", pix="yuv420p10le"))
    transcode._probe_cache.clear()
    assert (await transcode.probe(path, "video/x-matroska", hevc=True))["mode"] == "remux"
    assert (await transcode.probe(path, "video/x-matroska"))["mode"] == "transcode"


@pytest.fixture
def mkv_client(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, int]:
    root = Path(authed.app.state.cs.settings.downloads_dir)  # type: ignore[attr-defined]
    (root / "Show.S01E01.1080p.WEB.H264-GRP.mkv").write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    monkeypatch.setattr(transcode, "available", lambda: True)
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _probe(MKV, audio=[("eac3", 6), ("aac", 2)]))
    transcode._probe_cache.clear()
    mid = authed.get("/api/media", params={"q": "Show"}).json()["items"][0]["id"]
    return authed, mid


def test_playback_info_reports_conversion(mkv_client: tuple[TestClient, int]) -> None:
    client, mid = mkv_client
    body = client.get(f"/api/media/{mid}/playback-info").json()
    assert body["mode"] == "remux" and body["convertible"] and body["duration"] == 1234.5
    assert [a["codec"] for a in body["audio"]] == ["eac3", "aac"] and "copy_video" not in body


def test_hevc_capability_is_used_by_info_and_stream(mkv_client: tuple[TestClient, int],
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _: _probe(
        MKV, vcodec="hevc", pix="yuv420p10le", height=2160, audio=[("truehd", 8)]
    ))
    transcode._probe_cache.clear()
    assert client.get(f"/api/media/{mid}/playback-info").json()["mode"] == "transcode"
    assert client.get(f"/api/media/{mid}/playback-info?hevc=true").json()["mode"] == "remux"
    copies = []

    def fake_args(path: Path, info: dict[str, Any], start: float, audio: int, **_k: Any) -> list[str]:
        copies.append(info["copy_video"])
        return [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'fmp4')"]

    monkeypatch.setattr(transcode, "ffmpeg_args", fake_args)
    assert client.get(f"/api/media/{mid}/transcode?hevc=true").content == b"fmp4"
    assert client.get(f"/api/media/{mid}/transcode?hevc=true&force=true").content == b"fmp4"
    assert copies == [True, False]


def test_transcode_streams_ffmpeg_output(mkv_client: tuple[TestClient, int], monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client
    seen: dict[str, Any] = {}

    def fake_args(path: Path, info: dict[str, Any], start: float, audio: int, **_k: Any) -> list[str]:
        seen.update(path=path, copy=info["copy_video"], start=start, audio=audio)
        return [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'fmp4-bytes')"]

    monkeypatch.setattr(transcode, "ffmpeg_args", fake_args)
    resp = client.get(f"/api/media/{mid}/transcode", params={"start": 61.5, "audio": 1, "force": "true"})
    assert resp.status_code == 200 and resp.content == b"fmp4-bytes"
    assert resp.headers["content-type"] == "video/mp4" and "content-encoding" not in resp.headers
    assert seen["start"] == 61.5 and seen["audio"] == 1 and seen["copy"] is False
    assert seen["path"].name.endswith(".mkv")
    assert client.get(f"/api/media/{mid}/transcode", params={"start": -1}).status_code == 422


def test_transcode_requires_session_and_ffmpeg(mkv_client: tuple[TestClient, int],
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    authed, mid = mkv_client
    monkeypatch.setattr(transcode, "available", lambda: False)
    assert authed.get(f"/api/media/{mid}/transcode").status_code == 501
    info = authed.get(f"/api/media/{mid}/playback-info").json()
    assert info["mode"] == "direct" and not info["convertible"]
    authed.cookies.clear()
    assert authed.get(f"/api/media/{mid}/transcode").status_code == 401


def test_partial_download_is_reported_unreadable(mkv_client: tuple[TestClient, int],
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client
    transcode._probe_cache.clear()
    # ffprobe guesses a raw audio format for a preallocated, mostly-zero file
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _probe("eac3", vcodec=None, audio=[("eac3", 4)]))
    body = client.get(f"/api/media/{mid}/playback-info").json()
    assert body["mode"] == "unreadable" and not body["convertible"]


_FAKE_HLS = """
import pathlib, sys
d = pathlib.Path(sys.argv[1])
(d / "init.mp4").write_bytes(b"init")
(d / "seg00000.m4s").write_bytes(b"segment-0")
(d / "index.m3u8").write_text("#EXTM3U\\n#EXT-X-MAP:URI=\\"init.mp4\\"\\n#EXTINF:4.0,\\nseg00000.m4s\\n")
"""


def test_hls_session_serves_playlist_and_segments(mkv_client: tuple[TestClient, int],
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client
    seen: dict[str, Any] = {}

    def fake_args(path: Path, info: dict[str, Any], start: float, audio: int, directory: Path, **_k: Any) -> list[str]:
        seen.update(start=start, audio=audio, copy=info["copy_video"], directory=directory)
        return [sys.executable, "-c", _FAKE_HLS, str(directory)]

    monkeypatch.setattr(transcode, "hls_args", fake_args)
    body = client.get(f"/api/media/{mid}/hls", params={"start": 30, "audio": 1, "force": "true"}).json()
    sid = body["session"]
    assert body["playlist"] == f"/api/media/hls/{sid}/index.m3u8"
    assert seen["start"] == 30 and seen["audio"] == 1 and seen["copy"] is False
    assert seen["directory"] == client.app.state.cs.settings.hls_cache_dir / sid  # type: ignore[attr-defined]

    playlist = client.get(body["playlist"])
    assert playlist.status_code == 200 and playlist.headers["content-type"].startswith("application/vnd.apple.mpegurl")
    assert "seg00000.m4s" in playlist.text and playlist.headers["cache-control"] == "no-store"
    assert client.get(f"/api/media/hls/{sid}/init.mp4").content == b"init"
    segment = client.get(f"/api/media/hls/{sid}/seg00000.m4s")
    assert segment.content == b"segment-0" and segment.headers["content-type"] == "video/mp4"
    assert client.get(f"/api/media/hls/{sid}/seg00001.m4s").status_code == 422  # ffmpeg finished without it
    assert client.get(f"/api/media/hls/{sid}/notes.txt").status_code == 404
    assert client.get("/api/media/hls/unknown/index.m3u8").status_code == 404

    csrf = client.headers.pop("X-CSRF-Token")
    assert client.delete(f"/api/media/hls/{sid}").status_code == 403
    client.headers["X-CSRF-Token"] = csrf
    assert client.delete(f"/api/media/hls/{sid}").status_code == 204
    assert client.get(body["playlist"]).status_code == 404
    assert not seen["directory"].exists()


def test_hls_session_limit_keeps_viewers_and_reclaims_idle(mkv_client: tuple[TestClient, int],
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, **_k: [sys.executable, "-c", "import time; time.sleep(30)"])
    monkeypatch.setattr(transcode, "MAX_HLS_SESSIONS", 2)
    monkeypatch.setattr(transcode, "ACCOUNT_STREAMS", 3)  # the server's cap, not one account's (tests/test_security_d2)
    # Distinct client_ids represent distinct viewers (legacy same-media without client_id supersedes its own ghost).
    ids = [
        client.get(
            f"/api/media/{mid}/hls", headers={"X-Clearstream-Client-Id": f"viewer-slot-{i:04d}"}
        ).json()["session"]
        for i in range(2)
    ]
    busy = client.get(f"/api/media/{mid}/hls", headers={"X-Clearstream-Client-Id": "viewer-slot-0002"})
    assert busy.status_code == 503 and busy.headers["retry-after"] == "5"  # both are being watched
    assert set(ids) <= set(transcode._hls)
    transcode._hls[ids[0]].last_access -= transcode.HLS_ACTIVE_SECONDS + 1  # that viewer left
    third = client.get(
        f"/api/media/{mid}/hls", headers={"X-Clearstream-Client-Id": "viewer-slot-0002"}
    ).json()["session"]
    assert ids[0] not in transcode._hls and {ids[1], third} <= set(transcode._hls)
    for sid in (ids[1], third):
        assert client.delete(f"/api/media/hls/{sid}").status_code == 204
    assert not transcode._hls


def test_copied_video_keeps_matching_audio_preroll(tmp_path: Path) -> None:
    info = transcode.plan(_probe(MKV, audio=[("eac3", 6)]), "video/x-matroska")
    args = transcode.ffmpeg_args(tmp_path / "show.mkv", info, 83.82, 0)
    assert args.index("-noaccurate_seek") < args.index("-i")
    # Re-encoded video and audio are both trimmed accurately instead.
    args = transcode.ffmpeg_args(tmp_path / "show.mkv", info | {"copy_video": False}, 83.82, 0)
    assert "-noaccurate_seek" not in args
    assert args[args.index("-tune") + 1] == "zerolatency"


def test_seek_start_uses_preceding_keyframe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    def fake_probe(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        assert args[args.index("-read_intervals") + 1] == "83.820%+#1"
        return subprocess.CompletedProcess(args, 0, b'{"packets":[{"pts_time":"80.539","flags":"K_"}]}')

    monkeypatch.setattr(transcode.subprocess, "run", fake_probe)
    assert transcode._seek_start(tmp_path / "show.mkv", 83.82) == 80.539
    assert transcode._seek_start(tmp_path / "show.mkv", 0) == 0


def test_hls_reports_actual_start(mkv_client: tuple[TestClient, int], monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "_seek_start", lambda *_: 80.539)
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, **_k: [sys.executable, "-c", _FAKE_HLS, str(_a[-1])])
    body = client.get(f"/api/media/{mid}/hls?start=83.82").json()
    assert body["start"] == 80.539
    assert client.delete(f"/api/media/hls/{body['session']}").status_code == 204


def test_initial_playlist_includes_buffer_after_resume(mkv_client: tuple[TestClient, int],
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client
    # A first segment of 1.5 s is less than HLS_STARTUP_SECONDS_FROM_START: the playlist waits for more.
    script = _FAKE_HLS.replace("#EXTINF:4.0", "#EXTINF:1.5") + '''
import time
time.sleep(0.15)
(d / "seg00001.m4s").write_bytes(b"segment-1")
(d / "seg00002.m4s").write_bytes(b"segment-2")
p = d / "index.m3u8"
p.write_text(p.read_text() + "#EXTINF:4.0,\\nseg00001.m4s\\n#EXTINF:4.0,\\nseg00002.m4s\\n")
time.sleep(10)
'''
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, **_k: [sys.executable, "-c", script, str(_a[-1])])
    body = client.get(f"/api/media/{mid}/hls").json()
    try:
        assert "seg00002.m4s" in client.get(body["playlist"]).text
    finally:
        client.delete(f"/api/media/hls/{body['session']}")


def test_slow_encoder_is_retryable_without_replacing_session(mkv_client: tuple[TestClient, int],
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "HLS_START_TIMEOUT", 0.01)
    script = "import time; time.sleep(0.3)\n" + _FAKE_HLS
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, **_k: [sys.executable, "-c", script, str(_a[-1])])
    body = client.get(f"/api/media/{mid}/hls").json()
    try:
        response = client.get(body["playlist"])
        assert response.status_code == 503 and response.headers["retry-after"] == "1"
        assert response.json()["reason"] == "playlist_pending"
        assert body["session"] in transcode._hls
        # The same URL becomes playable after the encoder produces its output. Day 8 (docs/SANDBOX.md "Known flaky
        # tests"): 2 s failed when the encoder's start stalled on the host's disk; the wait ends at the first segments.
        monkeypatch.setattr(transcode, "HLS_START_TIMEOUT", 60)
        response = client.get(body["playlist"])
        assert response.status_code == 200 and "seg00000.m4s" in response.text
    finally:
        client.delete(f"/api/media/hls/{body['session']}")


# ----- start speed (live audit 2026-11-17)


def _session(directory: Path, start: float, target: float) -> transcode.HlsSession:
    return transcode.HlsSession("s", 1, directory, None, start=start, target=target)  # type: ignore[arg-type]


def _segments(directory: Path, *seconds: float) -> None:
    lines = ["#EXTM3U", '#EXT-X-MAP:URI="init.mp4"']
    for i, length in enumerate(seconds):
        (directory / f"seg{i:05d}.m4s").write_bytes(b"x")
        lines += [f"#EXTINF:{length:.6f},", f"seg{i:05d}.m4s"]
    (directory / "index.m3u8").write_text("\n".join(lines) + "\n")


def test_startup_waits_for_seconds_of_media_not_a_segment_count(tmp_path: Path) -> None:
    # Copied video is cut at the source's keyframes: one long segment already holds enough past a resume point,
    # where waiting for three segments meant 30 s of media before the first playlist.
    resumed = _session(tmp_path, start=80.0, target=83.82)
    assert not resumed.startup_ready()
    _segments(tmp_path, 5.0)
    assert not resumed.startup_ready(), "only 1.2 s after the resume point"
    _segments(tmp_path, 8.0)
    # Day 24 (tests/test_d24_stall_server.py): one segment alone is held for the next, as briefly as the day-13 hold.
    assert not resumed.startup_ready(), "4.2 s past it, but in one segment: played out before hls.js reloads"
    _segments(tmp_path, 8.0, 8.0)
    assert resumed.startup_ready()
    # Short encoded segments still start on the segment count (day 13: once held HLS_STARTUP_HOLD, or one more).
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    _segments(fresh, 1.5)
    assert not _session(fresh, 0.0, 0.0).startup_ready()
    _segments(fresh, 1.5, 1.5)
    held = _session(fresh, 0.0, 0.0)
    assert not held.startup_ready()
    held.startup_since = time.monotonic() - transcode.HLS_STARTUP_HOLD
    assert held.startup_ready()
    _segments(fresh, 1.5, 1.5, 1.5)
    assert _session(fresh, 0.0, 0.0).startup_ready()


def test_startup_starts_on_the_first_whole_segment(tmp_path: Path) -> None:
    # docs/PLAYBACK-LATENCY.md: the first playlist used to wait for two segments from the start and three (or 6 s)
    # on a resume. hls.js starts on one segment and the encoder runs far ahead of playback.
    # Day 13 (tests/test_d13_p0_server.py): the player waits for two, so one is enough only HLS_STARTUP_HOLD later.
    fresh = _session(tmp_path, 0.0, 0.0)
    _segments(tmp_path, 2.0)
    assert not fresh.startup_ready()
    fresh.startup_since = time.monotonic() - transcode.HLS_STARTUP_HOLD
    assert fresh.startup_ready()
    resumed = tmp_path / "resumed"
    resumed.mkdir()
    _segments(resumed, 2.0, 2.0)  # a converted resume starts exactly at the target
    assert _session(resumed, 1500.0, 1500.0).startup_ready()


@pytest.mark.anyio
async def test_keyframe_before_reads_only_the_stored_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app import vod

    path, stamp = tmp_path / "film.mkv", (100, 5.0)
    monkeypatch.setattr(vod, "_copy_index", lambda *_a: pytest.fail("Play must not probe for keyframes"))
    monkeypatch.setattr(vod, "_indexes", type(vod._indexes)())
    assert await vod.keyframe_before(path, stamp, 30.0, 14.0) is None, "no index yet"
    vod._keep((str(path), 100, 5.0, 30.0), ((0.0, 5.9, 12.1, 18.0, 30.0), (0.0, 7.0, 13.0, 19.0)))
    assert await vod.keyframe_before(path, stamp, 30.0, 14.0) == (13.0, 12.1)
    assert await vod.keyframe_before(path, stamp, 30.0, 12.1) == (13.0, 12.1)
    assert await vod.keyframe_before(path, stamp, 30.0, 3.0) == (0.0, 0.0)
    assert await vod.keyframe_before(path, stamp, 30.0, 29.0) == (19.0, 18.0)
    assert await vod.keyframe_before(path, stamp, 30.0, 0) is None
    vod._keep((str(path), 100, 5.0, 31.0), vod._NO_COPY)
    assert await vod.keyframe_before(path, stamp, 31.0, 14.0) is None


def test_copied_session_starts_from_the_keyframe_index_without_ffprobe(mkv_client: tuple[TestClient, int],
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    from app import vod

    client, mid = mkv_client
    seen: dict[str, Any] = {}

    def fake_args(path: Path, info: dict[str, Any], start: float, audio: int, directory: Path, **_k: Any) -> list[str]:
        seen["start"] = start
        return [sys.executable, "-c", _FAKE_HLS, str(directory)]

    async def indexed(_path: Path, _stamp: tuple[int, float], duration: float | None, at: float) -> tuple[float, float]:
        assert duration == 1234.5 and at == 83.82
        return 79.0, 78.2

    monkeypatch.setattr(transcode, "hls_args", fake_args)
    monkeypatch.setattr(transcode, "_seek_start", lambda *_: pytest.fail("no ffprobe lookup before Play"))
    monkeypatch.setattr(vod, "keyframe_before", indexed)
    body = client.get(f"/api/media/{mid}/hls?start=83.82").json()
    try:
        assert body["start"] == 78.2 and seen["start"] == 79.0
        assert transcode._hls[body["session"]].target == 83.82
    finally:
        client.delete(f"/api/media/hls/{body['session']}")


def test_keyframe_lookup_without_an_index_runs_alongside_the_encoder(mkv_client: tuple[TestClient, int],
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    client, mid = mkv_client
    started = threading.Event()

    def fake_args(_path: Path, _info: dict[str, Any], _start: float, _audio: int, directory: Path,
                  **_k: Any) -> list[str]:
        started.set()  # the encoder was asked to start while the lookup is still running
        return [sys.executable, "-c", _FAKE_HLS, str(directory)]

    def slow_lookup(_path: Path, _start: float) -> float:
        assert started.wait(5), "the encoder must not wait for the keyframe lookup"
        return 80.539

    monkeypatch.setattr(transcode, "hls_args", fake_args)
    monkeypatch.setattr(transcode, "_seek_start", slow_lookup)
    body = client.get(f"/api/media/{mid}/hls?start=83.82").json()
    try:
        assert body["start"] == 80.539
    finally:
        client.delete(f"/api/media/hls/{body['session']}")


def test_encode_slots_follow_the_gpu(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import gpu

    monkeypatch.delenv("CLEARSTREAM_MAX_HLS_ENCODES", raising=False)
    monkeypatch.setattr(gpu, "status", lambda: {"encode": False})
    assert transcode.max_hls_encodes() == transcode.MAX_HLS_ENCODES == 2
    monkeypatch.setattr(gpu, "status", lambda: {"encode": True})
    monkeypatch.setenv("CLEARSTREAM_GPU_MAX_SESSIONS", "4")
    assert transcode.max_hls_encodes() == 4
    monkeypatch.setenv("CLEARSTREAM_MAX_HLS_ENCODES", "3")
    assert transcode.max_hls_encodes() == 3
    monkeypatch.setenv("CLEARSTREAM_MAX_HLS_ENCODES", "lots")
    assert transcode.max_hls_encodes() == 4


def test_paused_players_probe_well_inside_the_idle_timeout() -> None:
    import re

    source = (Path(__file__).parents[1] / "app/static/app.js").read_text()
    probe = re.search(r"const keepalive = setInterval\(\(\) => \{.*?\}, (\d+)\);", source, re.S)
    assert probe is not None
    assert int(probe.group(1)) / 1000 * 2 <= transcode.HLS_IDLE_SECONDS <= 75


def test_segment_requests_do_not_read_the_sign_in_from_sqlite_each_time(mkv_client: tuple[TestClient, int],
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import media

    client, mid = mkv_client
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, **_k: [sys.executable, "-c", _FAKE_HLS, str(_a[4])])
    monkeypatch.setattr(media, "_hls_authorized", {})
    auth = client.app.state.cs.auth  # type: ignore[attr-defined]
    reads = []
    real = auth.get_session
    monkeypatch.setattr(auth, "get_session", lambda *a, **k: reads.append(1) or real(*a, **k))
    body = client.get(f"/api/media/{mid}/hls").json()
    try:
        before = len(reads)
        for _ in range(5):
            assert client.get(body["playlist"]).status_code == 200
            assert client.get(f"/api/media/hls/{body['session']}/init.mp4").status_code == 200
        assert len(reads) - before == 1, "checked once, then trusted for HLS_AUTH_TTL"
        cookies = dict(client.cookies)
        client.cookies.clear()
        assert client.get(body["playlist"]).status_code == 401, "no sign-in, no stream"
        client.cookies.update(cookies)
        media._hls_authorized.clear()  # the trust expired
        before = len(reads)
        assert client.get(body["playlist"]).status_code == 200
        assert len(reads) - before == 1, "checked again"
    finally:
        client.delete(f"/api/media/hls/{body['session']}")
