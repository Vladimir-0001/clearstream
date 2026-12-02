"""tests/fmp4.py, the shared fMP4 box reader (docs/SANDBOX.md "Day 5: the fMP4 reader"): against FFmpeg's own HLS
output (checked with ffprobe), against hand-built boxes with every optional field, and on broken input."""

from __future__ import annotations

import itertools
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests import fmp4

FFMPEG, FFPROBE = shutil.which("ffmpeg"), shutil.which("ffprobe")
needs_ffmpeg = pytest.mark.skipif(not (FFMPEG and FFPROBE), reason="ffmpeg/ffprobe not installed")


def box(kind: bytes, payload: bytes) -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


def full(kind: bytes, version: int, flags: int, payload: bytes) -> bytes:
    return box(kind, bytes([version]) + flags.to_bytes(3, "big") + payload)


def u32(n: int) -> bytes:
    return (n % (1 << 32)).to_bytes(4, "big")


def hls(tmp_path: Path, codec: list[str], seconds: int = 6) -> Path:
    out = tmp_path / "hls"
    out.mkdir()
    argv = [FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=24:duration={seconds}",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}", *codec,
            "-c:a", "aac", "-b:a", "96k", "-f", "hls", "-hls_time", "2", "-hls_segment_type", "fmp4",
            "-hls_fmp4_init_filename", "init.mp4", "-hls_segment_filename", str(out / "seg%03d.m4s"),
            str(out / "index.m3u8")]
    subprocess.run(argv, check=True, capture_output=True, timeout=120)  # noqa: S603 - fixed argv
    return out


def probe_packets(path: Path) -> dict[str, list[dict]]:
    # Edit lists off: the reader gives tfdt's decode times, as hls.js places fragments.
    argv = [FFPROBE, "-v", "error", "-ignore_editlist", "1", "-show_entries", "packet=codec_type,dts_time,duration_time",
            "-of", "json", str(path)]
    packets = json.loads(subprocess.run(argv, capture_output=True, check=True, timeout=60).stdout)["packets"]  # noqa: S603
    return {k: [p for p in packets if p["codec_type"] == k] for k in ("video", "audio")}


@needs_ffmpeg
def test_ffmpegs_hls_segments_read_as_ffprobe_reads_them(tmp_path):
    out = hls(tmp_path, ["-c:v", "libx264", "-preset", "ultrafast", "-g", "48", "-pix_fmt", "yuv420p"])
    init = (out / "init.mp4").read_bytes()
    tracks = fmp4.init_tracks(init)
    kinds = {t.kind: t for t in tracks.values()}
    assert set(kinds) == {"vide", "soun"}
    video, audio = kinds["vide"], kinds["soun"]
    assert video.codec == "avc1" and (video.width, video.height) == (320, 180)
    assert video.config["nal_length_size"] == 4 and len(video.config["sps"]) == 1 and len(video.config["pps"]) == 1
    assert video.config["sps"][0][0] & 0x1F == 7 and video.config["profile"] == video.config["sps"][0][1]
    assert audio.codec == "mp4a" and audio.timescale == 48000 and audio.config is None
    segments = sorted(out.glob("seg*.m4s"))
    assert len(segments) == 3
    summaries = fmp4.read_dir(out)
    shift = {}  # ffprobe still moves the picture by FFmpeg's empty edit (0.021 s here); the reader gives tfdt as is
    for seg, got in zip(segments, summaries, strict=True):
        joined = tmp_path / "joined.mp4"
        joined.write_bytes(init + seg.read_bytes())
        want = probe_packets(joined)
        for kind, name in (("vide", "video"), ("soun", "audio")):
            assert got[kind].samples == len(want[name]), (seg.name, kind)
            first = float(want[name][0]["dts_time"])
            shift.setdefault(kind, first - got[kind].start)
            assert got[kind].start == pytest.approx(first - shift[kind], abs=0.002)
            if all("duration_time" in p for p in want[name]):  # ffprobe gives no duration for the picture here
                assert got[kind].duration == pytest.approx(sum(float(p["duration_time"]) for p in want[name]),
                                                           abs=0.002)
    assert summaries[0]["vide"].start == summaries[0]["soun"].start == 0 and 0 <= shift["vide"] < 0.05
    assert sum(s["vide"].samples for s in summaries) == 6 * 24
    assert sum(s["vide"].duration for s in summaries) == pytest.approx(6.0, abs=0.01)
    assert all(s["soun"].longest == pytest.approx(1024 / 48000) for s in summaries)
    # Consecutive segments join with no gap (what hls.js needs), on both tracks.
    for a, b in itertools.pairwise(summaries):
        for kind in ("vide", "soun"):
            assert b[kind].start == pytest.approx(a[kind].start + a[kind].duration, abs=1e-6)
    spans = fmp4.track_spans(init, segments[1].read_bytes())
    vid = next(t for t in tracks.values() if t.kind == "vide").id
    assert spans[vid][0] == video.timescale and spans[vid][2] - spans[vid][1] == round(2.0 * video.timescale)
    assert fmp4.samples_per_track(segments[0].read_bytes(), tracks)[vid] == 48


@needs_ffmpeg
def test_hevc_init_reads_its_hvcc_arrays(tmp_path):
    out = hls(tmp_path, ["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le", "-tag:v", "hvc1",
                         "-x265-params", "log-level=error:pools=1:frame-threads=1:keyint=48"], seconds=4)
    video = next(t for t in fmp4.init_tracks((out / "init.mp4").read_bytes()).values() if t.kind == "vide")
    assert video.codec == "hvc1"
    cfg = video.config
    assert cfg["profile"] == 2, "Main 10"
    assert [a["type"] for a in cfg["arrays"]][:3] == [32, 33, 34], "VPS, SPS, PPS"
    assert all(a["units"] and a["units"][0][0] >> 1 & 0x3F == a["type"] for a in cfg["arrays"][:3])
    assert cfg["nal_length_size"] == 4 and cfg["level"] > 0


def init_segment(trex_duration: int = 0) -> bytes:
    def trak(tid: int, handler: bytes, scale: int, entry: bytes) -> bytes:
        tkhd = full(b"tkhd", 0, 3, bytes(8) + u32(tid) + bytes(68))
        mdhd = full(b"mdhd", 1, 0, bytes(16) + u32(scale) + bytes(12))
        hdlr = full(b"hdlr", 0, 0, bytes(4) + handler + bytes(13))
        stsd = full(b"stsd", 0, 0, u32(1) + entry)
        elst = full(b"elst", 1, 0, u32(1) + (1000).to_bytes(8, "big") + (-512 % (1 << 64)).to_bytes(8, "big") + bytes(4))
        return box(b"trak", tkhd + box(b"edts", elst)
                   + box(b"mdia", mdhd + hdlr + box(b"minf", box(b"stbl", stsd))))

    record = bytes([1, 0x64, 0, 0x28, 0xFF, 0xE1]) + (4).to_bytes(2, "big") + b"\x67\x64\x00\x28" + b"\x01" \
        + (2).to_bytes(2, "big") + b"\x68\xee"
    avc1 = box(b"avc1", bytes(24) + (1920).to_bytes(2, "big") + (1080).to_bytes(2, "big") + bytes(50)
               + box(b"avcC", record))
    mp4a = box(b"mp4a", bytes(28))
    trex = full(b"trex", 0, 0, u32(1) + u32(1) + u32(trex_duration) + bytes(8))
    return box(b"ftyp", b"iso6" + bytes(4)) + box(b"moov", full(b"mvhd", 0, 0, bytes(96))
                                                   + trak(1, b"vide", 24000, avc1) + trak(2, b"soun", 48000, mp4a)
                                                   + box(b"mvex", trex))


def test_hand_built_fragments_with_every_optional_field():
    init = init_segment(trex_duration=1001)
    tracks = fmp4.init_tracks(init)
    assert tracks[1].config == {"profile": 0x64, "compat": 0, "level": 0x28, "nal_length_size": 4,
                                "sps": [b"\x67\x64\x00\x28"], "pps": [b"\x68\xee"]}
    assert (tracks[1].width, tracks[1].height, tracks[1].media_time) == (1920, 1080, -512)
    # Video: durations from trex (1001), sizes and signed offsets per sample (trun v1), tfdt v1 (64-bit).
    video_trun = full(b"trun", 1, 0x001 | 0x004 | 0x200 | 0x800, u32(3) + u32(0) + u32(0)
                      + b"".join(u32(size) + u32(cto) for size, cto in ((900, 2002), (300, -1001), (310, 0))))
    video = box(b"traf", full(b"tfhd", 0, 0x020000, u32(1))
                + full(b"tfdt", 1, 0, (10 * 24000 * 3600).to_bytes(8, "big")) + video_trun)
    # Audio: a default duration in tfhd (1024), tfdt v0, two truns.
    audio = box(b"traf", full(b"tfhd", 0, 0x08 | 0x10, u32(2) + u32(1024) + u32(371))
                + full(b"tfdt", 0, 0, u32(96000))
                + full(b"trun", 0, 0, u32(2)) + full(b"trun", 0, 0x100, u32(1) + u32(2048)))
    media = box(b"moof", full(b"mfhd", 0, 0, u32(1)) + video + audio) + box(b"mdat", bytes(64))
    v, a = fmp4.fragments(media, tracks)
    assert (v.track, v.kind, v.base, v.durations, v.sizes, v.offsets) == (
        1, "vide", 10 * 24000 * 3600, [1001] * 3, [900, 300, 310], [2002, -1001, 0])
    assert v.start == 36000.0 and v.duration == pytest.approx(3003 / 24000)
    assert (a.base, a.durations, a.sizes, a.samples) == (96000, [1024, 1024, 2048], [371, 371, 371], 3)
    assert a.start == 2.0 and a.longest == pytest.approx(2048 / 48000)
    s = fmp4.summary(media + media, tracks)  # two moofs of the same tracks add up from the first tfdt
    assert s["soun"] == fmp4.Span(2.0, pytest.approx(8192 / 48000), 6, pytest.approx(2048 / 48000))
    assert fmp4.track_spans(init, media) == {1: (24000, 10 * 24000 * 3600, 10 * 24000 * 3600 + 3003),
                                             2: (48000, 96000, 96000 + 4096)}
    assert fmp4.find(init, "moov", "trak", "mdia", "mdhd") is not None
    assert len(fmp4.find_all(init, "moov", "trak")) == 2 and fmp4.find(init, "moov", "nope") is None


@pytest.mark.parametrize("cut", ["header", "size", "field", "track"])
def test_broken_input_fails_naming_the_box(cut):
    init = init_segment()
    tracks = fmp4.init_tracks(init)
    traf = box(b"traf", full(b"tfhd", 0, 0, u32(1)) + full(b"tfdt", 0, 0, u32(0)) + full(b"trun", 0, 0x100, u32(5)))
    media = box(b"moof", traf)
    if cut == "header":
        media = media + b"\x00\x00"
    elif cut == "size":
        media = (len(media) + 50).to_bytes(4, "big") + media[4:]
    elif cut == "track":
        media = box(b"moof", box(b"traf", full(b"tfhd", 0, 0, u32(9)) + full(b"tfdt", 0, 0, u32(0))))
    with pytest.raises(ValueError, match="box|trun|track|truncated"):
        fmp4.fragments(media, tracks)  # "field": trun says 5 samples with durations, holds none
    with pytest.raises(ValueError):
        fmp4.init_tracks(b"\x00\x00\x00\x08free")
    with pytest.raises(ValueError, match="hvcC"):
        fmp4.hvc_config(bytes(22) + b"\x01\x20\x00\x01\x00\x09ab")  # a 9-byte unit, 2 there
