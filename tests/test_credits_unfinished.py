"""The background credits pass never samples an episode that is still downloading (docs/CREDITS.md "Unfinished
downloads in the background pass").

Before: ``warmup.credits_library`` sampled every episode that had a stored plan, downloading or not. A plan is stored
for a downloading episode when ``probe_library`` ran while qBittorrent did not answer (it then treats the list of
downloads as empty). The pass then read the end of the half-written file, found no credits in the missing tail, and
kept "no credits" under the file's indexed size and time. Once the download finished, the library keeps that indexed
stamp until its next scan (up to 15 minutes), and ``/credits`` trusts it for a file seen finished
(``_known_finished``): it answered the 78 s guess from the kept verdict, and the player stops asking once it has one.
"""

from pathlib import Path

import httpx

from app import credits, health, transcode, warmup
from app.routers import media

NAME = "Show.S01E02.mkv"


def _episode(authed) -> tuple[int, Path]:
    state = authed.app.state.cs
    path = Path(state.settings.downloads_dir) / NAME
    path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\0" * 4000)
    state.indexer.scan()
    mid = next(i["id"] for i in authed.get("/api/media", params={"q": "Show"}).json()["items"])
    return mid, path


def _probe(monkeypatch, duration: str = "1800"):
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _path: {
        "streams": [{"codec_type": "video", "codec_name": "h264", "profile": "High", "pix_fmt": "yuv420p"}],
        "format": {"format_name": "matroska,webm", "duration": duration}})


def _downloading(fake_qbit, progress: float = 0.4) -> dict:
    fake_qbit.torrents["a" * 40] = torrent = {
        "hash": "a" * 40, "name": NAME, "content_path": f"/downloads/{NAME}", "save_path": "/downloads",
        "progress": progress, "state": "downloading" if progress < 1 else "uploading", "size": 4004,
        "total_size": 4004, "category": "clearstream"}
    return torrent


def _back(state) -> None:
    """qBittorrent answers again: its breaker closed (BREAKER_SECONDS) and its shared list read again."""
    state.qbit._down_until = 0.0
    state.qbit.forget_reads()


def _planned_while_qbit_was_down(authed, fake_qbit, monkeypatch) -> None:
    """``probe_library`` during a qBittorrent outage: the downloading episode gets a plan under its indexed stamp."""
    state = authed.app.state.cs
    _probe(monkeypatch)
    monkeypatch.setattr(warmup, "PROBE_PAUSE", 0)
    fake_qbit.fail_with = httpx.ConnectError("qBittorrent restarting")
    assert authed.portal.call(warmup.probe_library, state) == 2  # both plans (hevc off and on)
    fake_qbit.fail_with = None
    _back(state)


def test_a_downloading_episode_is_not_sampled_in_the_background(authed, fake_qbit, monkeypatch):
    state = authed.app.state.cs
    _episode(authed)
    _downloading(fake_qbit)
    _planned_while_qbit_was_down(authed, fake_qbit, monkeypatch)
    credits._memory.clear()
    calls = []
    monkeypatch.setattr(credits, "detect", lambda path, _d, _p=(): calls.append(path.name) or None)
    monkeypatch.setattr(health, "busy", lambda _state: None)
    assert authed.portal.call(warmup.credits_library, state) == 0
    assert calls == [], "the end of a half-written file is not read"
    # Finished: the next pass looks at it.
    fake_qbit.torrents["a" * 40].update(progress=1.0, state="uploading")
    _back(state)
    assert authed.portal.call(warmup.credits_library, state) == 1
    assert calls == [NAME]


def test_no_episode_on_the_downloads_drive_is_sampled_while_qbittorrent_does_not_answer(authed, fake_qbit,
                                                                                        monkeypatch):
    state = authed.app.state.cs
    _episode(authed)
    _downloading(fake_qbit)
    _planned_while_qbit_was_down(authed, fake_qbit, monkeypatch)
    credits._memory.clear()
    calls = []
    monkeypatch.setattr(credits, "detect", lambda path, _d, _p=(): calls.append(path.name) or None)
    monkeypatch.setattr(health, "busy", lambda _state: None)
    fake_qbit.fail_with = httpx.ConnectError("qBittorrent restarting")
    assert authed.portal.call(warmup.credits_library, state) == 0
    assert calls == [], "unknown downloads: an episode on the downloads drive may be one of them"
    fake_qbit.fail_with = None
    fake_qbit.torrents.clear()
    _back(state)
    assert authed.portal.call(warmup.credits_library, state) == 1 and calls == [NAME]


def test_a_finished_episode_gets_its_real_credits_not_a_verdict_from_its_missing_tail(authed, fake_qbit,
                                                                                      monkeypatch):
    """The whole chain: a background pass during the download, then the player's ask once it finished, before the
    library's next scan (so the indexed stamp is the half-written one)."""
    state = authed.app.state.cs
    mid, path = _episode(authed)
    _downloading(fake_qbit)
    _planned_while_qbit_was_down(authed, fake_qbit, monkeypatch)
    credits._memory.clear()
    tail = {"written": False}
    monkeypatch.setattr(credits, "detect", lambda _path, d, _p=(): d - 244.0 if tail["written"] else None)
    monkeypatch.setattr(health, "busy", lambda _state: None)
    authed.portal.call(warmup.credits_library, state)  # while downloading: the tail is not there yet
    # It finishes. The library has not scanned it again; Play's own check saw it finished.
    tail["written"] = True
    fake_qbit.torrents.clear()
    row = media._resolve(state, mid)[1]
    media._finished_seen(state, row)
    body = authed.get(f"/api/media/{mid}/credits").json()
    assert body == {"start": 1556.0, "duration": 1800.0}, "the credits, not the 78 s guess from the missing tail"
    assert path.exists()
