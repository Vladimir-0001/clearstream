"""Copied native-VOD fragments are cut where the playlist says, and an encoder's lost exit status is no failure.

Synthetic fMP4 pieces stand in for what FFmpeg's HLS muxer writes during a copy run (one piece per source
keyframe): media 78401 (x265 with open GOPs) has a keyframe shown at 1043.000 s whose reorder delay is 0.292 s
where the rest have 0.083 s, and the muxer writes that piece's first composition offset as 0.083 s anyway.
"""

import itertools
import logging

import pytest

from app import transcode, vod

VIDEO, AUDIO, SCALE = 1, 2, 1000


@pytest.fixture(autouse=True)
async def clean_vod(anyio_backend):
    yield
    await vod.stop_all()
    transcode._stopped.clear()  # these tests reuse session ids; an encoder's stop is recorded per id (day 5)


def box(kind: bytes, payload: bytes) -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


def init_section() -> bytes:
    def trak(track: int, handler: bytes) -> bytes:
        tkhd = box(b"tkhd", bytes(12) + track.to_bytes(4, "big") + bytes(68))
        mdhd = box(b"mdhd", bytes(12) + SCALE.to_bytes(4, "big") + bytes(8))
        hdlr = box(b"hdlr", bytes(8) + handler + bytes(13))
        return box(b"trak", tkhd + box(b"mdia", mdhd + hdlr))
    return box(b"ftyp", b"iso6" + bytes(4)) + box(b"moov", box(b"mvhd", bytes(100)) + trak(VIDEO, b"vide")
                                                  + trak(AUDIO, b"soun"))


def piece(decode: float, offsets: list[float], audio: float, version: int = 0) -> bytes:
    """One copied keyframe interval: video samples 1/24 s apart with these composition offsets, then audio."""
    def traf(track: int, start: float, cts: list[float] | None) -> bytes:
        flags = 0x1 | 0x100 | 0x200 | (0x800 if cts is not None else 0)
        count = len(cts) if cts is not None else 4
        samples = b"".join(round(SCALE / 24).to_bytes(4, "big") + (10).to_bytes(4, "big")
                           + (round(c * SCALE).to_bytes(4, "big", signed=True) if cts is not None else b"")
                           for c in (cts if cts is not None else [0] * count))
        trun = box(b"trun", bytes([version]) + flags.to_bytes(3, "big") + count.to_bytes(4, "big") + bytes(4) + samples)
        tfhd = box(b"tfhd", b"\x00\x02\x00\x00" + track.to_bytes(4, "big"))
        tfdt = box(b"tfdt", b"\x01\x00\x00\x00" + round(start * SCALE).to_bytes(8, "big"))
        return box(b"traf", tfhd + tfdt + trun)
    moof = box(b"moof", box(b"mfhd", bytes(8)) + traf(VIDEO, decode, offsets) + traf(AUDIO, audio, None))
    return moof + box(b"mdat", bytes(40))


class FakeEncoder:
    def __init__(self, pid: int = 4242, returncode: int | None = None) -> None:
        self.encoder, self.returncode, self.stderr_tail = "copy", returncode, ""
        self.pid = pid

    def send_signal(self, sig: int) -> None:
        pass

    def kill(self) -> None:
        self.returncode = self.returncode if self.returncode is not None else -9

    async def wait(self) -> int:
        return self.returncode


# Media 78401 around fragment 153 (index boundaries are keyframe display times) and the copy run that starts there.
BOUNDARIES = (0.0, 1021.729, 1032.573, 1043.0, 1049.382, 1061.811, 1571.533)
# (source keyframe display time, reorder delay at that keyframe); 1055.0 is a keyframe the index skipped. The run's
# encoder clock starts at the first piece's decode time; the muxer writes every piece's first composition offset as
# the stream's usual 0.083 s.
KEYFRAMES = [(1032.573, 0.083), (1043.0, 0.292), (1049.382, 0.083), (1055.0, 0.125), (1061.811, 0.083),
             (1068.693, 0.083)]


def copy_run(tmp_path, *, listed: int | None = None, ended: bool = False, proc: FakeEncoder | None = None,
             muxer_offsets: bool = True):
    session = vod.VodSession("s1", tmp_path / "Mr. Halfway S01E01.mkv", {"copy_video": True}, 0, tmp_path,
                             BOUNDARIES, 0.0, tuple(b + 0.5 for b in BOUNDARIES[:-1]), media_id=78401)
    vod._sessions[session.id] = session
    directory = tmp_path / "run"
    directory.mkdir()
    (directory / "init.mp4").write_bytes(init_section())
    zero = KEYFRAMES[0][0] - KEYFRAMES[0][1]  # source decode time at the encoder's clock zero
    playlist = ["#EXTM3U", "#EXT-X-PLAYLIST-TYPE:EVENT", '#EXT-X-MAP:URI="init.mp4"']
    for n, ((shown, delay), (following, _)) in enumerate(itertools.pairwise([*KEYFRAMES, (1075.0, 0)])):
        decode = shown - delay - zero
        first = 0.083 if muxer_offsets else delay
        (directory / f"gop{n:06d}.m4s").write_bytes(piece(decode, [first, 0.208, 0.125], decode))
        if listed is None or n < listed:
            playlist += [f"#EXTINF:{following - shown:.6f},", f"gop{n:06d}.m4s"]
    if ended:
        playlist.append("#EXT-X-ENDLIST")
    (directory / "index.m3u8").write_text("\n".join([*playlist, ""]))
    run = vod._Run(2, directory, proc or FakeEncoder(), copy=True, high=1, tidied=1)
    session.run = run
    vod._runs[session.id] = None
    return session, run


def video_span(init: bytes, media: bytes) -> tuple[float, float]:
    """First video decode time and the decode time after the fragment's last video sample, in seconds."""
    starts = []
    for kind, start, end in vod._boxes(media):
        if kind == b"moof":
            starts.append(vod._first_times(init, media[start - 8:end])[0])
    return starts[0], starts[-1]


@pytest.mark.anyio
async def test_a_keyframe_with_a_longer_reorder_delay_keeps_its_own_fragment(tmp_path):
    # Decode times alone placed the 1043.000 s piece 0.209 s early: fragment 153 held 16.8 s (7.9 MB) and 154
    # answered 422 in 2 ms, so the iPhone started a second encoder and buffered 6.4 s of overlapping audio.
    session, run = copy_run(tmp_path)
    first = await vod._from_run(session, 2)
    second = await vod._from_run(session, 3)
    third = await vod._from_run(session, 4)
    counts = [sum(kind == b"moof" for kind, *_ in vod._boxes(f[1])) for f in (first, second, third)]
    assert counts == [1, 1, 2], "each playlist fragment holds exactly the pieces between its boundaries"
    assert run.base == pytest.approx(BOUNDARIES[2] - 0.0)  # movie clock unchanged: first decode time on the boundary
    assert video_span(*second)[0] == pytest.approx(1043.0 - 0.292 + 0.083, abs=0.002)


@pytest.mark.anyio
async def test_a_piece_ffmpeg_has_not_listed_yet_waits_for_the_next_scan(tmp_path):
    session, run = copy_run(tmp_path, listed=1)
    vod._scan(session, run)
    assert [path.name for _at, path in run.gops] == ["gop000000.m4s"], "unlisted pieces are not placed by guess"
    assert run.high == 2, "day 26: fragment 2 is that one listed piece: complete, without waiting for the next"
    playlist = run.directory / "index.m3u8"
    playlist.write_text(playlist.read_text() + "".join(
        f"#EXTINF:{b - a:.6f},\ngop{n:06d}.m4s\n" for n, ((a, _), (b, _)) in enumerate(itertools.pairwise(KEYFRAMES))
        if n >= 1))
    vod._scan(session, run)
    assert [round(at, 3) for at, _path in run.gops] == [k for k, _ in KEYFRAMES[:-1]]
    assert run.high == 4  # the piece at 1061.811 s completes fragment 4


@pytest.mark.anyio
@pytest.mark.parametrize("playlist", ["missing", "unparseable"])
async def test_without_a_readable_playlist_pieces_are_placed_by_display_time(tmp_path, playlist):
    # The fallback reads each piece's first composition offset (tfdt + trun), not its decode time, and never waits
    # on a playlist it cannot read (a running encoder would otherwise never complete a fragment).
    session, run = copy_run(tmp_path, muxer_offsets=False)
    if playlist == "missing":
        (run.directory / "index.m3u8").unlink()
    else:
        (run.directory / "index.m3u8").write_text("#EXTM3U\n#EXTINF:abc,\ngop000000.m4s\n")
    vod._scan(session, run)
    assert [round(at, 3) for at, _path in run.gops] == [k for k, _ in KEYFRAMES]


def test_signed_and_unsigned_composition_offsets_are_read():
    init = init_section()
    assert vod._first_times(init, piece(10.0, [0.292], 10.0)) == pytest.approx((10.0, 10.292))
    assert vod._first_times(init, piece(10.0, [-0.042], 10.0, version=1)) == pytest.approx((10.0, 9.958))


@pytest.mark.anyio
async def test_an_empty_fragment_is_logged_and_served_from_a_fresh_run(tmp_path, monkeypatch, caplog):
    session, run = copy_run(tmp_path)
    # A wrong placement (what decode times used to give): the 1043 s piece sits in fragment 2.
    run.gops = [(1032.573, run.directory / "gop000000.m4s"), (1042.791, run.directory / "gop000001.m4s"),
                (1049.381, run.directory / "gop000002.m4s")]
    run.base = BOUNDARIES[2]
    run.init = init_section()
    restarted = []

    async def start_run(s, index):
        restarted.append(index)
        fresh = vod._Run(index, run.directory, FakeEncoder(), copy=True, high=index - 1, tidied=index - 1)
        fresh.init, fresh.base = run.init, BOUNDARIES[index] - (1043.0 - 0.292 - 1032.49)
        fresh.gops = [(1043.0, run.directory / "gop000001.m4s"), (1049.382, run.directory / "gop000002.m4s")]
        s.run = fresh
        return fresh
    monkeypatch.setattr(vod, "_start_run", start_run)
    monkeypatch.setattr(vod, "_scan_locked", lambda s, r: setattr(r, "high", max(r.high, 3)))
    with caplog.at_level(logging.WARNING, logger="app.vod"):
        init, media = await vod._from_run(session, 3)
    assert restarted == [3] and media
    warning = next(r for r in caplog.records if r.getMessage() == "VOD fragment had no media")
    assert warning.media == 78401 and warning.fragment == 3


def lost(pid: int) -> None:
    """What Python's asyncio child watcher logs when another waitpid() reaped the child first."""
    logging.getLogger("asyncio").warning("child process pid %d exit status already read:  will report returncode 255",
                                         pid)


def test_only_a_lost_exit_status_counts_as_lost(tmp_path):
    lost(5150)
    assert transcode.status_lost(FakeEncoder(5150, 255))
    assert not transcode.status_lost(FakeEncoder(5151, 255)), "a real 255 (ffmpeg's own signal exit) is a failure"
    assert not transcode.status_lost(FakeEncoder(5150, 1))
    (tmp_path / "index.m3u8").write_text("#EXTM3U\n#EXTINF:6.0,\nseg00000.m4s\n")
    assert not transcode.ended_well(FakeEncoder(5150, 255), tmp_path), "no ENDLIST: ffmpeg did not finish"
    (tmp_path / "index.m3u8").write_text("#EXTM3U\n#EXTINF:6.0,\nseg00000.m4s\n#EXT-X-ENDLIST\n")
    assert transcode.ended_well(FakeEncoder(5150, 255), tmp_path)
    assert not transcode.ended_well(FakeEncoder(5151, 255), tmp_path)
    assert transcode.ended_well(FakeEncoder(1, 0), tmp_path / "missing")


@pytest.mark.anyio
async def test_a_copy_run_whose_exit_status_was_lost_still_serves_its_last_fragment(tmp_path, caplog):
    # The deployed Python 3.12 image can report 255 for an encoder that finished well; this was a false 422.
    lost(6160)
    session, run = copy_run(tmp_path, ended=True, proc=FakeEncoder(6160, 255))
    with caplog.at_level(logging.WARNING, logger="app.vod"):
        _init, media = await vod._from_run(session, 5)
    assert media and not any(r.getMessage() == "VOD encoder stopped before a fragment" for r in caplog.records)
    assert run.high == len(BOUNDARIES) - 2


@pytest.mark.anyio
async def test_a_copy_run_that_really_failed_still_says_so(tmp_path, caplog):
    session, _run = copy_run(tmp_path, proc=FakeEncoder(7170, 255))  # no watcher warning: a real exit code
    # Day 5: it wrote fragments before it stopped, so the session ended there (404, X-Clearstream-Ended: encoder),
    # no longer a 422 "could not be converted" (docs/IOS-PLAYBACK.md "Day 5").
    with caplog.at_level(logging.WARNING, logger="app.vod"), pytest.raises(transcode.HlsSessionNotFound):
        await vod._from_run(session, 5)
    warning = next(r for r in caplog.records if r.getMessage() == "VOD encoder stopped before a fragment")
    assert warning.code == 255 and warning.media == 78401 and warning.fragment == 5
    assert transcode.stopped_headers(session.id) == {"X-Clearstream-Ended": "encoder"}


@pytest.mark.anyio
async def test_event_hls_does_not_report_a_lost_exit_status_as_an_error(tmp_path, caplog):
    lost(8180)
    (tmp_path / "index.m3u8").write_text("#EXTM3U\n#EXTINF:2.0,\nseg00000.m4s\n#EXT-X-ENDLIST\n")
    finished = transcode.HlsSession("h1", 1, tmp_path, FakeEncoder(8180, 255))
    failed = transcode.HlsSession("h2", 1, tmp_path, FakeEncoder(8181, 255))
    with caplog.at_level(logging.WARNING, logger="app.transcode"):
        await transcode._monitor_hls(finished, "a.mkv")
        assert not [r for r in caplog.records if r.getMessage() == "ffmpeg exited with an error"]
        await transcode._monitor_hls(failed, "b.mkv")
        assert [r.path for r in caplog.records if r.getMessage() == "ffmpeg exited with an error"] == ["b.mkv"]


@pytest.mark.anyio
async def test_an_empty_fragment_restarts_the_encoder_at_most_once(tmp_path, monkeypatch):
    """Pre-deploy review: every request for a fragment that stayed empty started another encoder, including a run
    that had already begun on that fragment (the player retries a 422)."""
    session, run = copy_run(tmp_path)
    run.gops, run.base, run.init = [(1032.573, run.directory / "gop000000.m4s")], BOUNDARIES[2], init_section()
    restarted = []

    async def start_run(s, index):  # a fresh run that still has nothing for the fragment
        restarted.append(index)
        fresh = vod._Run(index, run.directory, FakeEncoder(), copy=True, high=index - 1, tidied=index - 1)
        fresh.init, fresh.base, fresh.gops = run.init, run.base, list(run.gops)
        s.run = fresh
        return fresh
    monkeypatch.setattr(vod, "_start_run", start_run)
    monkeypatch.setattr(vod, "_scan_locked", lambda s, r: setattr(r, "high", max(r.high, 4)))
    for _ in range(3):
        session.run = run  # back on a run that began earlier (say the player went back and came here again)
        with pytest.raises(transcode.TranscodeUnavailable):
            await vod._from_run(session, 3)
    assert restarted == [3]  # the first request tried a fresh run; the player's retries did not
    # A run that began on the fragment is never restarted for it, even the first time.
    session.run = vod._Run(4, run.directory, FakeEncoder(), copy=True, high=4, tidied=3)
    session.run.init, session.run.base, session.run.gops = run.init, run.base, list(run.gops)
    with pytest.raises(transcode.TranscodeUnavailable):
        await vod._from_run(session, 4)
    assert restarted == [3]


@pytest.mark.anyio
async def test_a_seek_during_a_pending_fragments_scan_does_not_end_the_session(tmp_path, monkeypatch):
    """Day 37 audit: ``_from_run``'s wait checked the run's identity before its ``_scan`` await. A seek (``_stop_run``
    from another request's ``_start_run``) that killed the encoder during that await left the old request reading a
    -9 exit, so it recorded "encoder" and raised 404: the whole session ended on a seek. The seek is raced for real:
    the pending request's scan is held in its worker thread while the seek's ``_stop_run`` runs to completion."""
    import asyncio
    import threading

    session, run = copy_run(tmp_path, listed=1)  # fragment 4 not written yet: the request waits on the run
    real, calls, entered, release = vod._scan, [0], threading.Event(), threading.Event()

    def held(s, r):
        calls[0] += 1
        if calls[0] == 2:  # the wait loop's first scan (the first is under run_lock, before the wait)
            entered.set()
            release.wait(5)
        if r.directory.exists():
            real(s, r)

    monkeypatch.setattr(vod, "_scan", held)
    pending = asyncio.ensure_future(vod._from_run(session, 4))
    assert await asyncio.to_thread(entered.wait, 5), "the pending request never reached its wait"
    async with session.run_lock:  # the seek, as _start_run does it
        await vod._stop_run(session)
    assert run.proc.returncode == -9
    release.set()
    with pytest.raises(transcode.TranscodePending):
        await pending
    assert session.id not in transcode._stopped, "a seek ended the session as if its encoder had failed"


@pytest.mark.anyio
async def test_a_seek_during_a_fragment_read_never_restarts_over_the_seeks_run(tmp_path, monkeypatch):
    """#507 review m5: after its wait, ``_from_run`` read the fragment without asking whether the run was still the
    session's. A seek during that read (its ``_stop_run`` removes the old run's pieces, so the read comes back empty)
    sent the stale request into the empty-fragment retry, whose ``_from_run`` saw the seek's run as "elsewhere" and
    started a run of its own over it. The read is held in its worker thread while the seek completes."""
    import asyncio
    import threading

    session, run = copy_run(tmp_path)  # fragment 3 is complete (the run began at 2): straight to the read
    real, entered, release = vod._read_fragment_media, threading.Event(), threading.Event()

    def held(s, r, index, end):
        init, _media, offset = real(s, r, index, end)
        entered.set()
        release.wait(5)
        return init, b"", offset  # the seek's _stop_run took the pieces away mid-read

    starts = []

    async def no_start(s, index, asked=None):
        starts.append(index)
        raise AssertionError("the stale request started a run over the seek's")

    monkeypatch.setattr(vod, "_read_fragment_media", held)
    monkeypatch.setattr(vod, "_start_run", no_start)
    pending = asyncio.ensure_future(vod._from_run(session, 3))
    assert await asyncio.to_thread(entered.wait, 5), "the request never reached its read"
    seek = vod._Run(5, tmp_path / "seek", FakeEncoder(pid=4343), copy=True, high=4, tidied=4)
    async with session.run_lock:  # the seek, as _start_run does it: the old run stopped, the new one in its place
        await vod._stop_run(session)
        session.run = seek
    release.set()
    with pytest.raises(transcode.TranscodePending):
        await pending
    assert starts == [], "a run was started over the seek's"
    assert session.run is seek and 3 not in session.retried
