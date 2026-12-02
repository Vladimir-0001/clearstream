"""Text subtitles: tracks inside the file and sidecar files, served as cached WebVTT."""

import asyncio
import shutil
import subprocess

import pytest

from app import subtitles, transcode

SRT = "1\n00:00:01,000 --> 00:00:02,500\nHello <i>there</i>\n\n2\n00:00:03,000 --> 00:00:04,000\nSecond line\n"


@pytest.fixture
def movie(tmp_path):
    folder = tmp_path / "Movie (2020)"
    folder.mkdir()
    embedded = folder / "embedded.srt"
    embedded.write_text(SRT)
    src = folder / "Movie.2020.mkv"
    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24",  # noqa: S603
                    "-i", str(embedded), "-t", "5", "-c:v", "libx264", "-c:s", "srt",
                    "-metadata:s:s:0", "language=spa", "-disposition:s:0", "forced", str(src)],
                   check=True, capture_output=True)
    embedded.unlink()
    (folder / "Movie.2020.en.srt").write_text(SRT.replace("Hello", "Hi"))
    (folder / "Subs").mkdir()
    (folder / "Subs" / "French.srt").write_bytes(SRT.replace("Hello", "Bonjour déjà").encode("cp1252"))
    (folder / "Other.Movie.en.srt").write_text(SRT)  # belongs to a different video
    return src


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
def test_tracks_list_embedded_text_and_sidecars_with_languages(movie):
    found = subtitles.tracks(movie)
    assert [(t["id"], t["language"], t["forced"]) for t in found] == [("e0", "es", True), ("s0", "en", False), ("s1", "fr", False)]
    assert found[0]["label"] == "Spanish (Forced)" and found[1]["label"] == "English"


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
def test_vtt_converts_embedded_and_sidecar_and_caches(movie, tmp_path):
    cache = tmp_path / "cache"
    embedded = asyncio.run(subtitles.vtt(movie, "e0", cache)).decode()
    assert embedded.startswith("WEBVTT") and "00:01.000 --> 00:02.500" in embedded and "Hello" in embedded
    sidecar = asyncio.run(subtitles.vtt(movie, "s0", cache)).decode()
    assert "Hi" in sidecar
    french = asyncio.run(subtitles.vtt(movie, "s1", cache)).decode()
    assert "Bonjour déjà" in french, "Windows-1252 sidecars are decoded"
    assert len(list(cache.glob("*.vtt"))) == 3
    with pytest.raises(LookupError):
        asyncio.run(subtitles.vtt(movie, "s9", cache))
    with pytest.raises(LookupError):
        asyncio.run(subtitles.vtt(movie, "../x", cache))


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
def test_subtitle_routes_require_a_session_and_serve_vtt(authed, media_root, tmp_path):
    folder = media_root / "Clip"
    folder.mkdir()
    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24",  # noqa: S603
                    "-t", "3", "-c:v", "libx264", str(folder / "Clip.mkv")], check=True, capture_output=True)
    (folder / "Clip.en.srt").write_text(SRT)
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    media = next(m for m in authed.get("/api/media", params={"page_size": 100}).json()["items"] if m["rel_path"].endswith("Clip.mkv"))
    listed = authed.get(f"/api/media/{media['id']}/subtitles").json()
    assert [(t["id"], t["label"]) for t in listed] == [("s0", "English")]
    vtt = authed.get(f"/api/media/{media['id']}/subtitles/s0.vtt")
    assert vtt.status_code == 200 and vtt.headers["content-type"].startswith("text/vtt") and "Hello" in vtt.text
    assert authed.get(f"/api/media/{media['id']}/subtitles/e3.vtt").status_code == 404
    authed.cookies.clear()
    assert authed.get(f"/api/media/{media['id']}/subtitles").status_code == 401


@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
def test_one_read_caches_every_embedded_track(tmp_path):
    a, b = tmp_path / "a.srt", tmp_path / "b.srt"
    a.write_text(SRT)
    b.write_text(SRT.replace("Hello", "Hola"))
    src = tmp_path / "two.mkv"
    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24",  # noqa: S603
                    "-i", str(a), "-i", str(b), "-map", "0", "-map", "1", "-map", "2", "-t", "5", "-c:v", "libx264",
                    "-c:s", "srt", "-metadata:s:s:0", "language=eng", "-metadata:s:s:1", "language=spa", str(src)],
                   check=True, capture_output=True)
    cache = tmp_path / "cache"
    first = asyncio.run(subtitles.vtt(src, "e0", cache)).decode()
    assert "Hello" in first and "Hola" not in first
    cached = sorted(p.read_text() for p in cache.glob("*.vtt"))
    assert len(cached) == 2 and any("Hola" in body for body in cached), "both tracks cached from one read"
    assert "Hola" in asyncio.run(subtitles.vtt(src, "e1", cache)).decode()
