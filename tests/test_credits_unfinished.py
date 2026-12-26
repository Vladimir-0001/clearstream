"""The background credits pass never samples an episode that is still downloading (docs/CREDITS.md "Unfinished
downloads in the background pass").

Before: ``warmup.credits_library`` sampled every episode that had a stored plan, downloading or not. A plan is stored
for a downloading episode when ``probe_library`` ran while qBittorrent did not answer (it then treats the list of
downloads as empty). The pass then read the end of the half-written file, found no credits in the missing tail, and
kept "no credits" under the file's indexed size and time. Once the download finished, the library keeps that indexed
stamp until its next scan (up to 15 minutes), and ``/credits`` trusts it for a file seen finished
(``_known_finished``): it answered the 78 s guess from the kept verdict, and the player stops asking once it has one.
"""

import os
from pathlib import Path

import httpx
import pytest

from app import credits, health, transcode, vod, warmup
from app.routers import media

NAME = "Show.S01E02.mkv"


def _episode(authed) -> tuple[int, Path]:
    state = authed.app.state.cs
    path = Path(state.settings.downloads_dir) / NAME
    path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\0" * 4000)
    state.indexer.scan()
    mid = next(i["id"] for i in authed.get("/api/media", params={"q": "Show"}).json()["items"])
    return mid, path


def _runs_to_end(fake):
    """A fake ``detect`` as ``detect_ending``: a found start runs to the end of the file (day 51)."""
    def ending(*args):
        start = fake(*args)
        return start, start is not None
    return ending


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
    monkeypatch.setattr(credits, "detect_ending", _runs_to_end(lambda path, _d, _p=(): calls.append(path.name) or None))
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
    monkeypatch.setattr(credits, "detect_ending", _runs_to_end(lambda path, _d, _p=(): calls.append(path.name) or None))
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
    monkeypatch.setattr(credits, "detect_ending", _runs_to_end(lambda _path, d, _p=(): d - 244.0 if tail["written"] else None))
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


async def _done(value):
    return value


def _holey(path: Path) -> None:
    """A move copied without ``--sparse`` and then dug again: the size of a whole episode, mostly holes."""
    path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\0" * 4000)
    os.truncate(path, 16 << 20)


def test_a_holey_episode_the_downloads_list_does_not_know_is_never_sampled(authed, fake_qbit, monkeypatch):
    """Server move, 2026-12-25 (bugfinder #149): files unfinished on the old server reached the new one, whose
    qBittorrent doesn't list them. Every 30-minute pass probed them and sampled their zero-filled end."""
    state = authed.app.state.cs
    path = Path(state.settings.downloads_dir) / NAME
    _holey(path)
    if not health.not_downloaded(path):
        pytest.skip("this filesystem keeps no holes")
    state.indexer.scan()
    mid = next(i["id"] for i in authed.get("/api/media", params={"q": "Show"}).json()["items"])
    _probe(monkeypatch)
    monkeypatch.setattr(warmup, "PROBE_PAUSE", 0)
    credits._memory.clear()
    calls = []
    monkeypatch.setattr(credits, "detect_ending", _runs_to_end(lambda p, _d, _p=(): calls.append(p.name) or None))
    monkeypatch.setattr(health, "busy", lambda _state: None)
    with state.db.connect() as conn:
        size, mtime, mime = conn.execute("SELECT size, mtime, mime FROM media WHERE id=?", (mid,)).fetchone()

    def planned():
        return [transcode._load_plan(state.db, (str(path), int(size), float(mtime), str(mime), hevc))
                for hevc in (False, True)]
    indexed = []
    monkeypatch.setattr(vod, "index_ahead", lambda p, *_a: indexed.append(p.name) or _done(False))
    authed.portal.call(warmup.probe_library, state)
    assert planned() == [None, None], "no plan for a file that is mostly holes"
    authed.portal.call(warmup.index_library, state)
    assert NAME not in indexed
    assert authed.portal.call(warmup.credits_library, state) == 0
    assert authed.get(f"/api/media/{mid}/credits").json() == {"start": None}
    assert calls == [], "the zero-filled end is never read"
    assert not credits.looked_at(state.db, path, (path.stat().st_size, path.stat().st_mtime)), "nothing kept"
    # Whole at last (the same size): the next passes look at it.
    with path.open("r+b") as f:
        os.posix_fallocate(f.fileno(), 0, 16 << 20)
    assert not health.not_downloaded(path)
    authed.portal.call(warmup.probe_library, state)
    assert all(planned()), "the whole file gets its plans"
    assert authed.portal.call(warmup.credits_library, state) == 1 and calls == [NAME]
