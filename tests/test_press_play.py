"""Press Play: resolve the chosen release ahead of time, start converted playback sooner."""

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app import transcode
from tests.conftest import make_torrent

FEED = ('<rss><channel><item><title>Example Linux</title>'
        '<enclosure url="http://index.example/download"/></item></channel></rss>')


def _search(authed, upstream, download):
    upstream.routes["index.example/api"] = lambda request: httpx.Response(200, text=FEED)
    upstream.routes["index.example/download"] = download
    authed.put("/api/catalogs", json={"id": "catalog_index", "name": "Index", "url": "http://index.example/api"})
    return authed.get("/api/search", params={"provider": "catalog_index"}).json()["results"][0]


def test_warm_resolves_link_once_and_adds_nothing(authed, upstream, fake_qbit):
    fetched = []

    def download(request):
        fetched.append(request.url.path)
        return httpx.Response(200, content=make_torrent())

    result = _search(authed, upstream, download)
    warm = {"provider": "catalog_index", "torrent_url": result["torrent_url"]}
    assert authed.post("/api/torrents/warm", json=warm).status_code == 202
    assert fetched == ["/download"]
    assert fake_qbit.added == []  # warming never starts a download
    added = authed.post("/api/torrents/from-result", json={**warm, "attest_rights": True})
    assert added.status_code == 201
    assert fetched == ["/download"]  # Play reused the resolved link
    assert len(fake_qbit.added) == 1
    assert fake_qbit.calls[-1] == "/api/v2/torrents/topPrio"  # never queued behind fetch-ahead


def test_warm_failure_is_retried_by_play(authed, upstream, fake_qbit):
    answers = [httpx.Response(502), httpx.Response(200, content=make_torrent())]
    result = _search(authed, upstream, lambda request: answers.pop(0))
    warm = {"provider": "catalog_index", "torrent_url": result["torrent_url"]}
    assert authed.post("/api/torrents/warm", json=warm).status_code == 202
    assert authed.post("/api/torrents/from-result", json={**warm, "attest_rights": True}).status_code == 201
    assert answers == []


def test_warm_requires_csrf_and_ignores_unknown_sources(authed, upstream):
    result = _search(authed, upstream, lambda request: httpx.Response(200, content=make_torrent()))
    assert authed.post("/api/torrents/warm", json={"provider": "nope", "torrent_url": "x"}).status_code == 202
    assert authed.post("/api/torrents/warm", json={"provider": "catalog_index", "torrent_url": "expired"}).status_code == 202
    authed.headers.pop("X-CSRF-Token")
    assert authed.post("/api/torrents/warm", json={"provider": "catalog_index", "torrent_url": result["torrent_url"]}).status_code == 403


def _session(tmp_path: Path, start: float, segments: int) -> transcode.HlsSession:
    (tmp_path / "index.m3u8").write_text("#EXTM3U\n")
    for i in range(segments):
        (tmp_path / f"seg{i:05d}.m4s").write_bytes(b"x")
    process = SimpleNamespace(returncode=None)
    return transcode.HlsSession("s1", 1, tmp_path, process, start=start)  # type: ignore[arg-type]


@pytest.mark.parametrize(("start", "segments", "timeout", "ready"), [
    (0.0, 3, 0.3, True), (80.5, 3, 0.3, True),  # day 13: three whole segments start at once
    (0.0, 2, 0.3, True), (80.5, 2, 0.3, True),  # two: the hold can't end before this wait's deadline, so at once
    (0.0, 2, 8.0, True),  # two, time to spare: after HLS_STARTUP_HOLD
    (0.0, 1, 0.3, False), (80.5, 1, 0.3, False)])  # one: never
def test_first_playlist_from_the_beginning_needs_two_segments(tmp_path, monkeypatch, start, segments, timeout, ready):
    # docs/PLAYBACK-LATENCY.md: two whole segments start a resume too (it used to wait for three). Day 13
    # (docs/STREAMING.md "Day 13: smooth fragment joins"): three start at once; two after HLS_STARTUP_HOLD, or at once
    # when the hold would run into the request's HLS_START_TIMEOUT (day-13 review). One segment is never served.
    monkeypatch.setattr(transcode, "HLS_START_TIMEOUT", timeout)
    session = _session(tmp_path, start, segments=segments)
    monkeypatch.setitem(transcode._hls, "s1", session)

    async def run():
        return await transcode.hls_file("s1", "index.m3u8")

    asked = time.monotonic()
    if ready:
        assert asyncio.run(run())[1] == tmp_path / "index.m3u8"
        waited = time.monotonic() - asked
        assert waited >= transcode.HLS_STARTUP_HOLD if segments == 2 and timeout > 2 else waited < 1.0, waited
    else:
        with pytest.raises(transcode.TranscodePending):
            asyncio.run(run())  # one segment waits for more


def test_play_joins_a_download_that_already_exists(authed, upstream, fake_qbit):
    from tests.conftest import info_hash_of

    torrent = make_torrent()
    result = _search(authed, upstream, lambda request: httpx.Response(200, content=torrent))
    digest = info_hash_of(torrent)
    fake_qbit.torrents[digest] = {"hash": digest, "name": "fetched ahead", "progress": 1.0, "state": "stoppedUP"}
    added = authed.post("/api/torrents/from-result", json={
        "provider": "catalog_index", "torrent_url": result["torrent_url"], "attest_rights": True})
    assert added.status_code == 201 and added.json()["info_hash"] == digest
    assert fake_qbit.added == []  # joined, not refused as a duplicate
