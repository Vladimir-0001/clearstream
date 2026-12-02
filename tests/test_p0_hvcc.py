"""P0 2026-11-21 (docs/IOS-PLAYBACK.md, "Resume that never started"): copied HEVC from a ``hev1`` MP4 never played on
the owner's iPhone. FFmpeg copies such a source's ``hvcC`` verbatim when it retags it ``hvc1``, keeping
``array_completeness = 0``, which ``hvc1`` forbids; copied HEVC from MKV (``hvcC`` built by FFmpeg, flag 1) played."""

import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest

from app import transcode, vod


def box(kind: bytes, payload: bytes) -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


def hvcc(arrays) -> bytes:
    """An hvcC record (22 profile/level bytes as in the owner's film) with (header byte, [NAL units]) arrays."""
    head = bytes.fromhex("01022000000090000000000078f000fcfdfafa00000f")
    body = bytes([len(arrays)])
    for header, units in arrays:
        body += bytes([header]) + len(units).to_bytes(2, "big") + b"".join(len(u).to_bytes(2, "big") + u for u in units)
    return head + body


def init_with(entry: bytes, record: bytes) -> bytes:
    sample_entry = box(entry, bytes(78) + box(b"hvcC", record) + box(b"pasp", bytes(8)))
    stsd = box(b"stsd", bytes(4) + (1).to_bytes(4, "big") + sample_entry)
    trak = box(b"trak", box(b"mdia", box(b"minf", box(b"stbl", stsd))))
    return box(b"ftyp", b"iso5\x00\x00\x02\x00") + box(b"moov", box(b"mvhd", bytes(100)) + trak)


def first_vps(init: bytes) -> bytes:
    at = init.index(b"hvcC") + 4 + 23  # the first array: VPS
    length = int.from_bytes(init[at + 3:at + 5], "big")
    return init[at + 5:at + 5 + length]


def completeness(init: bytes) -> list[int]:
    at = init.index(b"hvcC") + 4
    out, p = [], at + 23
    for _ in range(init[at + 22]):
        out.append(init[p])
        count, p = int.from_bytes(init[p + 1:p + 3], "big"), p + 3
        for _ in range(count):
            p += 2 + int.from_bytes(init[p:p + 2], "big")
    return out


# The owner's film: VPS, SPS and PPS arrays with array_completeness 0 (0x20, 0x21, 0x22). Plus an SEI array.
FILM = hvcc([(0x20, [b"\x40\x01\x0c"]), (0x21, [b"\x42\x01\x01\x02"]), (0x22, [b"\x44\x01\xc1"]), (0x27, [b"\x4e\x01"])])


def test_hvc1_parameter_sets_are_marked_complete_and_nothing_else_changes():
    before = init_with(b"hvc1", FILM)
    after = transcode.complete_hvcc(before)
    assert completeness(before) == [0x20, 0x21, 0x22, 0x27]
    assert completeness(after) == [0xA0, 0xA1, 0xA2, 0x27], "VPS/SPS/PPS complete; an SEI array is not a parameter set"
    assert len(after) == len(before) and sum(a != b for a, b in zip(before, after, strict=True)) == 3
    assert transcode.complete_hvcc(after) == after


@pytest.mark.parametrize("data", [
    init_with(b"hev1", FILM),  # hev1 allows in-band parameter sets: left alone
    init_with(b"hvc1", FILM)[:-20],  # truncated
    init_with(b"hvc1", FILM[:30]),  # an array that runs past its box
    b"", b"\x00\x00\x00\x01moov", b"not an mp4 at all",
], ids=["hev1", "truncated", "overrun", "empty", "tiny", "text"])
def test_anything_else_is_returned_unchanged(data):
    assert transcode.complete_hvcc(data) == data


def test_hevc_copy_of_an_mp4_rebuilds_the_hvcc_for_every_output():
    info = {"copy_video": True, "video": {"codec": "hevc"}, "audio": [], "duration": 60.0}
    gate = "http://127.0.0.1:9/token.mp4"  # a downloading file read through the partial-file gate keeps its suffix
    for source in ("in.mp4", "In.MOV", gate):
        for args in (transcode.ffmpeg_args(source, info, 0, 0), transcode.hls_args(source, info, 30, 0, Path("out"))):
            assert args[args.index("-tag:v") + 1] == "hvc1"
            assert args[args.index("-bsf:v") + 1] == "hevc_mp4toannexb"
    # MKV HEVC (iPhones play its copies) already carries the parameter sets in band: unchanged.
    mkv = transcode.hls_args("in.mkv", info, 30, 0, Path("out"))
    assert mkv[mkv.index("-tag:v") + 1] == "hvc1" and "-bsf:v" not in mkv
    assert "-bsf:v" not in transcode.ffmpeg_args("in.mp4", info | {"video": {"codec": "h264"}}, 0, 0)


def _hev1_mp4(path):
    # FFmpeg's default MP4 tag for HEVC is hev1 with array_completeness 0, as in the YTS release the owner played.
    argv = [shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x176:rate=24000/1001",
            "-f", "lavfi", "-i", "sine=sample_rate=48000", "-t", "20", "-c:v", "libx265", "-pix_fmt", "yuv420p10le",
            "-x265-params", "pools=1:frame-threads=1:log-level=error:keyint=48", "-c:a", "aac", "-ac", "6", str(path)]
    subprocess.run(argv, check=True, capture_output=True)  # noqa: S603 - fixed argv, test fixture
    data = path.read_bytes()
    assert b"hev1" in data and completeness(data[data.index(b"hvcC") - 4:])[:3] == [0x20, 0x21, 0x22]


@pytest.mark.anyio
@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
async def test_native_vod_copy_of_a_hev1_mp4_serves_complete_parameter_sets(tmp_path):
    src = tmp_path / "Quiet.Lodger.mp4"
    await asyncio.to_thread(_hev1_mp4, src)
    info = await transcode.probe(src, "video/mp4", hevc=True)
    assert info["copy_video"]
    session = await vod.start(src, info, 9, 0, tmp_path / "hls")
    try:
        assert session.info["copy_video"], "the stored-index budget allowed a copy"
        index = next(i for i, b in enumerate(session.boundaries) if b > 9) - 1
        init = await vod.file(session, f"init{index:05d}.mp4")
        media = await vod.file(session, f"seg{index:05d}.m4s")
        assert b"hvc1" in init
        assert completeness(init)[:3] == [0xA0, 0xA1, 0xA2], "before the fix: [0x20, 0x21, 0x22] copied from the hev1 source"
        # hevc_mp4toannexb: the parameter sets also precede the keyframe in the samples, as in copied MKV HEVC.
        assert first_vps(init) in media, "before the fix the samples carried no VPS/SPS/PPS"
        joined = tmp_path / "fragment.mp4"
        joined.write_bytes(init + media)
        decoded = await asyncio.to_thread(subprocess.run, [shutil.which("ffmpeg"), "-v", "error", "-i", str(joined),
                                                           "-f", "null", "-"], capture_output=True, text=True)
        assert decoded.returncode == 0 and not decoded.stderr.strip()
    finally:
        await vod.stop(session.id)


@pytest.mark.anyio
@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
async def test_event_hls_copy_of_a_hev1_mp4_serves_complete_parameter_sets(tmp_path):
    # The same file while it is still downloading plays as event HLS (13:32 UTC on 2026-11-21: copied, refused
    # within a second by the iPhone's own player, then re-encoded).
    src = tmp_path / "Quiet.Lodger.mp4"
    await asyncio.to_thread(_hev1_mp4, src)
    info = await transcode.probe(src, "video/mp4", hevc=True)
    session = await transcode.start_hls(src, info, 0, 0, tmp_path / "hls", 1)
    try:
        await transcode.hls_file(session.id, "index.m3u8")  # a player asks for the init once the playlist lists media
        _session, path = await transcode.hls_file(session.id, "init.mp4")
        assert completeness(path.read_bytes())[:3] == [0xA0, 0xA1, 0xA2]
    finally:
        await transcode.stop_hls(session.id)


def test_the_completed_init_is_written_under_a_name_of_its_own(tmp_path):
    # Day-1 review: every writer used "init.mp4.hvcc", so two racing requests could move each other's half-written
    # file into place. A leftover (or another writer's) file of that name no longer stands in the way.
    init = tmp_path / "init.mp4"
    init.write_bytes(init_with(b"hvc1", FILM))
    (tmp_path / "init.mp4.hvcc").mkdir()  # the shared name, taken
    transcode._complete_init_file(init)
    assert completeness(init.read_bytes()) == [0xA0, 0xA1, 0xA2, 0x27], "before the fix: left incomplete"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["init.mp4", "init.mp4.hvcc"]  # no temporary left behind
