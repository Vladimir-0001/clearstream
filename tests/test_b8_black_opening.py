"""Batch 8 (docs/CHANNELS.md "A black opening"): a channel's title that opens on black begins at its first real
picture. The server knows it from the MP4's own index (sample sizes: a black frame is a tiny one), read once and
cached; no picture is decoded for it. Unsure means 0, and a channel's playback-info carries the answer."""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import vod
from app.routers import media


def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + kind + payload


def _full(kind: bytes, payload: bytes) -> bytes:
    return _box(kind, b"\0\0\0\0" + payload)


def _trak(handler: bytes, scale: int, delta: int, sizes: list[int], keys: list[int] | None,
          size: tuple[int, int] = (0, 0), edit: float | None = None, fixed: tuple[int, int] | None = None) -> bytes:
    """``edit``: an edit list whose one edit starts at that media time (s); ``fixed``: (size, count) for one size for
    every sample (LPCM's ``stsz``), no table."""
    count = fixed[1] if fixed else len(sizes)
    tkhd = _full(b"tkhd", b"\0" * 72 + struct.pack(">II", size[0] << 16, size[1] << 16))
    edts = b"" if edit is None else _box(b"edts", _full(b"elst", struct.pack(">IIihh", 1, 600_000, round(edit * scale), 1, 0)))
    mdhd = _full(b"mdhd", struct.pack(">IIII", 0, 0, scale, delta * count) + b"\0\0\0\0")
    hdlr = _full(b"hdlr", b"\0\0\0\0" + handler + b"\0" * 13)
    stts = _full(b"stts", struct.pack(">III", 1, count, delta))
    stsz = _full(b"stsz", struct.pack(">II", *fixed) if fixed else struct.pack(f">II{len(sizes)}I", 0, len(sizes), *sizes))
    stbl = stts + stsz
    if keys is not None:
        stbl += _full(b"stss", struct.pack(f">I{len(keys)}I", len(keys), *(k + 1 for k in keys)))
    minf = _box(b"minf", _box(b"stbl", stbl))
    return _box(b"trak", tkhd + edts + _box(b"mdia", mdhd + hdlr + minf))


def _film(tmp: Path, *, seconds: int = 600, black: float = 3.0, voice: float | None = None,
          name: str = "film.mp4", edit: float | None = None, lpcm: bool = False) -> Path:
    """A made-up 720p film at 25 fps, a keyframe every 2 s, black (tiny frames) for its first ``black`` seconds;
    ``voice``: when its sound starts (None: a quiet bed under the black, the film's sound with the picture)."""
    frames = seconds * 25
    keys = list(range(0, frames, 50))
    sizes = [(1000 if i % 50 == 0 else 40) if i < black * 25 else (40000 if i % 50 == 0 else 5000)
             for i in range(frames)]
    heard = black if voice is None else voice
    packets = int(seconds * 48000 / 1024)
    sound = [400] + [20 if i * 1024 / 48000 < heard else 300 for i in range(1, packets)]
    moov = (_full(b"mvhd", struct.pack(">IIII", 0, 0, 1000, seconds * 1000) + b"\0" * 80)
            + _trak(b"vide", 25, 1, sizes, keys, (1280, 720), edit)
            + (_trak(b"soun", 48000, 1, [], None, edit=edit, fixed=(4, seconds * 48000)) if lpcm
               else _trak(b"soun", 48000, 1024, sound, None, edit=edit)))
    path = tmp / name
    path.write_bytes(_box(b"ftyp", b"isom\0\0\0\0isom") + _box(b"moov", moov) + _box(b"mdat", b"\0" * 64))
    return path


def test_a_black_opening_is_skipped_to_half_a_second_before_the_first_picture(tmp_path: Path) -> None:
    assert vod.opening(_film(tmp_path, black=3.0), 600.0) == 2.5
    assert vod.opening(_film(tmp_path, black=0.0, name="b.mp4"), 600.0) == 0.0, "opens on a picture: from 0"


def test_words_over_black_are_kept_a_quiet_bed_is_not(tmp_path: Path) -> None:
    assert vod.opening(_film(tmp_path, black=8.0, voice=None), 600.0) == 7.5, "a quiet bed: skipped"
    assert vod.opening(_film(tmp_path, black=8.0, voice=3.0, name="v.mp4"), 600.0) == pytest.approx(2.5, abs=0.03), "the voice starts it"
    assert vod.opening(_film(tmp_path, black=8.0, voice=1.0, name="w.mp4"), 600.0) == 0.0, "words almost at once"


def test_unsure_means_zero(tmp_path: Path) -> None:
    assert vod.opening(_film(tmp_path, seconds=50, black=8.0), 50.0) == 0.0, "longer than a tenth of it"
    mkv = tmp_path / "film.mkv"
    mkv.write_bytes(_film(tmp_path, black=3.0, name="m.mp4").read_bytes())
    assert vod.opening(mkv, 600.0) == 0.0, "MP4 only"
    assert vod.opening(tmp_path / "gone.mp4", 600.0) == 0.0
    # round-1 review: a copy-trimmed file whose edit list starts its tracks 10 s into the samples (the picture shows
    # 2 s into the film): the samples' clock is not the film's, so unsure (it read 11.5 s and skipped 9.5 s of picture)
    assert vod.opening(_film(tmp_path, black=12.0, edit=10.0, name="cut.mp4"), 600.0) == 0.0, "a cut-in edit"
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"\0\0\0\x10ftypisom" + b"\xff" * 64)
    assert vod.opening(junk, 600.0) == 0.0


def test_a_small_priming_edit_is_no_shift(tmp_path: Path) -> None:
    assert vod.opening(_film(tmp_path, black=3.0, edit=0.08), 600.0) == 2.5, "an encoder's reordering offset"


def test_one_size_for_every_sound_sample_is_not_listed(tmp_path: Path) -> None:
    """Round-1 review: LPCM's ``stsz`` gives one size for every sample (here 2 h at 48 kHz: 346 M of them); it was
    expanded into a list of them all (2.6 GB, 2.6 s on the request thread). Its sizes can't tell words from silence
    either, so such a title is unsure: from 0, at once."""
    path = _film(tmp_path, seconds=7200, black=3.0, lpcm=True)
    assert vod.opening(path, 7200.0) == 0.0
    sizes = vod._FixedSizes(4, 7200 * 48000)  # what the track's sizes are now: no list behind them
    assert len(sizes) == 345_600_000 and sizes[345_599_999] == 4 and sizes[:3] == [4, 4, 4]
    with pytest.raises(IndexError):
        sizes[345_600_000]


def test_the_answer_is_kept_until_the_file_changes(tmp_path: Path, monkeypatch) -> None:
    path = _film(tmp_path, black=3.0)
    assert vod.opening(path, 600.0) == 2.5
    reads: list[int] = []
    real = vod._mp4_opening
    monkeypatch.setattr(vod, "_mp4_opening", lambda *a: reads.append(1) or real(*a))
    assert vod.opening(path, 600.0) == 2.5 and not reads, "cached: the file is not read again"
    _film(tmp_path, black=0.0)
    assert vod.opening(path, 600.0) == 0.0 and reads == [1], "a new copy: read once more"


def test_only_a_channels_playback_info_carries_it(authed: TestClient, fake_qbit, monkeypatch) -> None:
    authed.app.state.cs.indexer.scan()
    mid = int(authed.get("/api/media?kind=video").json()["items"][0]["id"])
    asked: list[tuple[Path, float]] = []

    async def info(**_kw: Any) -> dict[str, Any]:
        return {"mode": "transcode", "duration": 600.0, "audio": [], "video": None, "convertible": True}

    monkeypatch.setattr(media, "_playback_info", info)
    monkeypatch.setattr(vod, "opening", lambda path, duration: asked.append((path, duration)) or 2.5)
    assert authed.get(f"/api/media/{mid}/playback-info", params={"channel": 1}).json()["opening"] == 2.5
    assert len(asked) == 1 and asked[0][1] == 600.0 and isinstance(asked[0][0], Path)
    assert "opening" not in authed.get(f"/api/media/{mid}/playback-info").json(), "a press plays from where it is"
    assert len(asked) == 1


@pytest.mark.parametrize("duration", [None, 0, "x"])
def test_no_length_no_skip(authed: TestClient, fake_qbit, monkeypatch, duration: object) -> None:
    authed.app.state.cs.indexer.scan()
    mid = int(authed.get("/api/media?kind=video").json()["items"][0]["id"])

    async def info(**_kw: Any) -> dict[str, Any]:
        return {"mode": "unreadable", "duration": duration}

    monkeypatch.setattr(media, "_playback_info", info)
    assert authed.get(f"/api/media/{mid}/playback-info", params={"channel": 1}).json()["opening"] == 0.0
