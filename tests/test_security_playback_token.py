"""A native VOD playback token ends with the sign-in that started it, and ffmpeg inputs are whitelisted
(docs/SECURITY.md "Playback tokens and sign-out", "ffmpeg inputs")."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from app import transcode, vod
from tests.test_transcode import MKV, _probe, mkv_client  # noqa: F401 - shared fixture


@pytest.fixture(autouse=True)
def forget_vod_sessions() -> Iterator[None]:
    yield
    vod._sessions.clear()  # nothing was encoded (segments are faked), so there is no process to stop


def test_signing_out_ends_the_playback_token(mkv_client, monkeypatch):  # noqa: F811 - pytest fixture
    client, mid = mkv_client

    async def fake_file(_s, _name, ahead=False, probe=False):  # vod.file's signature (day 15: ``probe``)
        return b"0123456789"

    monkeypatch.setattr(vod, "file", fake_file)
    body = client.get(f"/api/media/{mid}/hls?native_vod=true").json()
    fragment = body["playlist"].replace("index.m3u8", "seg00001.m4s")
    receiver_url = fragment  # what an AirPlay receiver holds: the token only, no cookie
    cookies = dict(client.cookies)
    client.cookies.clear()
    assert client.get(receiver_url).status_code == 200
    client.cookies.update(cookies)
    assert client.post("/api/auth/logout").status_code == 204
    client.cookies.clear()
    assert client.get(receiver_url).status_code == 401, "before: the token kept working for 6 h"
    assert vod.get(body["session"]) is None, "PR A F9: the film itself is gone, not just its token"


def test_other_sign_ins_keep_their_tokens(mkv_client, monkeypatch):  # noqa: F811 - pytest fixture
    client, mid = mkv_client
    body = client.get(f"/api/media/{mid}/hls?native_vod=true").json()
    movie = vod.get(body["session"])
    vod.revoke({"someone-elses-digest"})
    assert movie.authorized(movie.token)
    vod.revoke(None)
    assert not movie.authorized(movie.token)


def test_ffmpeg_inputs_are_local_only() -> None:
    assert transcode.input_protocols(Path("/downloads/a.mkv")) == ["-protocol_whitelist", "file,pipe"]
    # The partial-file gate (a still-downloading file) is a loopback URL and needs http, so only container demuxers
    # may open it, never hls (pentest PT-2: tests/test_pentest_ssrf.py).
    assert transcode.input_protocols("http://127.0.0.1:43123/p/abc") == [
        "-protocol_whitelist", "file,pipe,http,tcp", "-format_whitelist", "matroska,mov,avi,mpegts"]
    assert transcode.input_protocols("http://example.com/x.mkv") == ["-protocol_whitelist", "file,pipe"]
    info = transcode.plan(_probe(MKV), "video/x-matroska")
    args = transcode._conversion_args(Path("/downloads/a.mkv"), info, 0.0, 0)
    i = args.index("-i")
    assert args[i - 2:i] == ["-protocol_whitelist", "file,pipe"]
