"""Day 26, streaming team (docs/STREAMING.md "Day 26: the first fragment and the 503s").

Production, 2026-11-27 (a00a63a), the owner's family on an iPhone (hls.js on ManagedMediaSource, the greedy feed):
1. A next-episode start of media 78429 played at 4,745 ms. Its first native fragment took 1,526 ms on the NAS: a
   copied fragment counted as complete only once the source piece AFTER its boundary was written too, one more GOP
   (7.3 s, 3.8 MB) read from the film drive. It is complete once ffmpeg lists the piece that ends at the boundary.
2. Ten 503s, one a second, on that iPhone's download-ahead, starting 5 s after another member's TV session was revived
   by a /stats poll and ending 15 s after it: a revival counted as "someone starting a film" (``vod.starting``) for
   START_PRIORITY_SECONDS although nobody asked it for a fragment. The access line said neither the refusal nor its
   Retry-After; now every 503's line does.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import transcode, vod
from tests.test_transcode import mkv_client  # noqa: F401 - fixture
from tests.test_vod_fragments import copy_run

pytestmark = pytest.mark.usefixtures("fresh_playback")


@pytest.fixture(autouse=True)
async def clean_vod(anyio_backend):
    yield
    await vod.stop_all()
    transcode._stopped.clear()


# ----- 1. a copied fragment is complete when ffmpeg lists its last piece


def _unwritten(run: vod._Run, *names: str) -> None:
    """Pieces ffmpeg is still writing: temp files (``temp_file``), not yet visible as ``gop*.m4s``."""
    for name in names:
        path = run.directory / name
        path.rename(path.with_name(name + ".tmp"))


@pytest.mark.anyio
async def test_a_copied_fragment_is_served_once_ffmpeg_lists_the_piece_that_ends_it(tmp_path: Path) -> None:
    # Fails before: fragment 4 ([1049.382, 1061.811)) waited for the piece starting at 1061.811 s to be written whole,
    # one more source GOP read and muxed (on 78429's first fragment 3.8 MB of the 9.1 MB, about 40 % of 1,526 ms).
    session, run = copy_run(tmp_path, listed=4)  # listed: the pieces at 1032.573, 1043.0, 1049.382 and 1055.0 s
    _unwritten(run, "gop000004.m4s", "gop000005.m4s")  # the piece from 1061.811 s is still being written
    vod._scan(session, run)
    assert run.high == 4, "the piece 1055.0-1061.811 s ends fragment 4: it is complete"
    init, media = await asyncio.wait_for(vod._from_run(session, 4), 2)
    assert init == vod._read_init(run.directory)
    assert sum(kind == b"moof" for kind, *_ in vod._boxes(media)) == 2, "both of its pieces, nothing of the next"


@pytest.mark.anyio
async def test_a_fragment_whose_last_piece_is_not_listed_still_waits(tmp_path: Path) -> None:
    session, run = copy_run(tmp_path, listed=3)  # the piece 1055.0-1061.811 s is visible, not listed yet
    _unwritten(run, "gop000004.m4s", "gop000005.m4s")
    vod._scan(session, run)
    assert run.high == 3, "fragment 4's last piece isn't listed: no guess"
    assert run.reach == pytest.approx(1055.0, abs=0.001)


@pytest.mark.anyio
async def test_without_a_playlist_a_fragment_waits_for_the_next_piece_as_before(tmp_path: Path) -> None:
    session, run = copy_run(tmp_path, muxer_offsets=False)
    (run.directory / "index.m3u8").unlink()
    _unwritten(run, "gop000004.m4s", "gop000005.m4s")
    vod._scan(session, run)
    assert run.high == 3 and run.reach == -float("inf"), "a piece's end is known only from ffmpeg's own list"


def test_piece_spans_are_summed_from_ffmpegs_playlist(tmp_path: Path) -> None:
    (tmp_path / "index.m3u8").write_text("#EXTM3U\n#EXTINF:2.5,\ngop000000.m4s\n#EXTINF:4.25,\ngop000001.m4s\n")
    assert vod._piece_starts(tmp_path) == {"gop000000.m4s": (0.0, 2.5), "gop000001.m4s": (2.5, 6.75)}


# ----- 2. a revival is no start until its player asks it for a fragment


def _session(root: Path, account: str) -> vod.VodSession:
    session = vod.VodSession(secrets.token_hex(12), root / f"{account}.mkv", {"copy_video": False}, 0, root,
                             tuple(float(6 * i) for i in range(12)), 0.0, tuple(float(6 * i) for i in range(11)),
                             owner=account, account=account)
    vod._sessions[session.id] = session
    return session


@pytest.mark.anyio
async def test_a_revival_nobody_asked_a_fragment_of_holds_back_no_download_ahead(tmp_path: Path, monkeypatch) -> None:
    # Fails before: the TV's session, revived by its page's /stats poll, refused the iPhone's download-ahead with a
    # 503 a second for START_PRIORITY_SECONDS (production 02:41:57-02:42:12), though the TV asked for no fragment.
    async def convert(session, index):  # vod._generate(session, index)
        result = (b"init", b"media")
        vod._remember((session.id, index), result)
        return result
    phone = _session(tmp_path, "ellis")
    for i in range(3):
        vod._remember((phone.id, i), (b"init", b"media"))
        await vod.file(phone, f"seg{i:05d}.m4s")
    tv = _session(tmp_path, "dad")
    tv.served = vod.STARTED_FRAGMENTS
    assert await vod.park(tv.id)
    revived = vod.revive(tv.id, account="dad")  # what the TV's /stats or playlist ask does (media.py)
    assert revived is not None and revived.served == 0 and revived.resume == "revived"
    assert not vod.starting(phone.id), "a revival with no fragment asked of it starts no film"
    real_generate = vod._generate
    monkeypatch.setattr(vod, "_generate", convert)
    assert await vod.file(phone, "seg00008.m4s", ahead=True) == b"media", "the phone downloads ahead as before"

    # The TV's player asks for its fragment: its run starts (``_start_run`` takes ``resume``), and that is a start.
    monkeypatch.setattr(vod, "_generate", real_generate)
    reserved = asyncio.Event()

    async def reserve_run(session):  # vod._reserve_run(session): held, as a start making room on /hls
        reserved.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(vod, "_reserve_run", reserve_run)
    asking = asyncio.create_task(vod.file(revived, "seg00004.m4s"))
    try:
        await asyncio.wait_for(reserved.wait(), 2)
        assert revived.resume == "" and vod.starting(phone.id), "a revival its player plays is a start"
        monkeypatch.setattr(vod, "_generate", convert)
        with pytest.raises(vod.AheadYield):
            await vod.file(phone, "seg00009.m4s", ahead=True)
        assert await vod.file(phone, "seg00009.m4s") == b"media", "what the phone waits for is never held back"
    finally:
        asking.cancel()
        await asyncio.gather(asking, return_exceptions=True)


# ----- 3. a 503's access line says which refusal and its Retry-After


def _access(caplog: pytest.LogCaptureFixture, path: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "clearstream.access" and r.getMessage() == "request"
            and getattr(r, "path", "") == path]


@pytest.mark.parametrize(("refusal", "retry"), [
    (lambda: vod.AheadYield("Someone is starting a film; downloading ahead resumes shortly"), "1"),
    (lambda: transcode.TranscodePending("This part is still preparing; retry shortly"), "1"),
    (lambda: vod.StartLimited(7), "7"),
])
def test_a_fragments_503_says_its_refusal_and_retry_after_on_the_access_line(
        mkv_client, caplog, monkeypatch, refusal, retry) -> None:  # noqa: F811
    # Fails before: the line had method, path, status, duration and client only (ten such 503s on 2026-11-27).
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger="clearstream.access")
    url = client.get(f"/api/media/{mid}/hls?native_vod=true&force=true").json()["playlist"]
    exc = refusal()

    async def refuse(_s, _name, ahead=False, probe=False):  # vod.file's signature
        raise exc
    monkeypatch.setattr(vod, "file", refuse)
    fragment = url.replace("index.m3u8", "init00066.mp4")
    answer = client.get(fragment, headers={"X-Clearstream-Ahead": "1"})
    assert answer.status_code == 503 and answer.headers["retry-after"] == retry
    line, = _access(caplog, fragment.split("?", 1)[0])
    assert (line.refusal, line.retry_after) == (type(exc).__name__, retry)
    assert "playback_token" not in repr(vars(line)), "the token stays out of the log"


def test_other_answers_carry_no_refusal_fields(mkv_client: tuple[TestClient, int], caplog) -> None:  # noqa: F811
    client, mid = mkv_client
    caplog.set_level(logging.INFO, logger="clearstream.access")
    assert client.get(f"/api/media/{mid}/playback-info").status_code == 200
    line, = _access(caplog, f"/api/media/{mid}/playback-info")
    assert not hasattr(line, "refusal") and not hasattr(line, "retry_after")
