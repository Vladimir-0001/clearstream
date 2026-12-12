"""Day 38 follow-up to #543 (the desk review's Minor): .ts is TypeScript's extension too.

#543 made .ts/.m2ts library videos by extension alone, so a media root holding a code project or a software torrent
would have listed every ``*.ts``/``*.d.ts`` as a film (the nightly health check probing each, the caretaker trying to
replace them). Now the library looks at the bytes: MPEG-TS has the sync byte 0x47 at the start of every packet
(188 bytes; 192 for Blu-ray .m2ts, whose sync sits 4 bytes in), and a film is never tiny.

A download Play is opening may not have its first bytes on disk yet (a sparse or preallocated file is zeros there).
That is "can't tell yet", never "not a video": Play's own add still takes it (#517 (a)'s stream must not come back
null), the scan keeps its row, and a verdict is re-checked whenever the file's size or time changes.

Timing-lint clean: no sleeps, no float wall-clock assertions.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from app import indexer, transcode

needs_ffmpeg = pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
REPO_TS = Path(__file__).resolve().parents[1] / "mobile" / "src" / "media.ts"  # a real TypeScript file of ours


def _packets(count: int, size: int = 188, sync_at: int = 0) -> bytes:
    """Synthetic MPEG-TS: null packets (PID 0x1FFF), the sync byte where each layout keeps it."""
    packet = bytearray(b"\xff" * size)
    packet[sync_at:sync_at + 4] = b"\x47\x1f\xff\x10"
    return bytes(packet) * count


def _put(root: Path, rel: str, data: bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _rows(state: object) -> dict[str, str]:
    """The library's .ts/.m2ts rows (the fixture's own library has an .mp4 and an .mp3 too)."""
    with state.db.connect() as conn:  # type: ignore[attr-defined]
        return {r["rel_path"]: r["mime"] for r in conn.execute("SELECT rel_path, mime FROM media")
                if Path(r["rel_path"]).suffix.lower() in (".ts", ".m2ts")}


def _real_ts(path: Path, seconds: int, *extra: str) -> Path:
    subprocess.run(  # noqa: S603 - fixed arguments and a temporary test file
        [shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s=320x180:r=24:d={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:v", "libx264", "-preset", "ultrafast",
         "-c:a", "aac", "-f", "mpegts", *extra, str(path)], check=True, timeout=120)
    return path


def test_typescript_files_are_not_films(authed) -> None:
    """A real TypeScript file, a declaration file, and one bigger than any size rule: none is a library video."""
    state = authed.app.state.cs
    downloads = Path(state.settings.downloads_dir)
    source = REPO_TS.read_bytes()
    assert source.lstrip().startswith((b"import", b"export", b"//", b"/*"))
    big = source * (1 + (4 << 20) // len(source))  # a 4 MiB bundle: the sync check refuses it, not the size rule
    files = [_put(downloads, "web-app/src/media.ts", source),
             _put(downloads, "web-app/types/index.d.ts", b"export declare function play(id: number): void;\n"),
             _put(downloads, "web-app/dist/bundle.ts", big),
             _put(downloads, "web-app/dist/bundle.m2ts", big)]
    for path in files:
        assert indexer.mpeg_ts(path) is False, path.name
        assert state.indexer.index_file(0, path) is False, path.name
    state.indexer.scan()
    assert _rows(state) == {}


def test_mpeg_ts_and_m2ts_films_are_videos(authed) -> None:
    """Both packet layouts, under either extension (a renamed .m2ts is still a film)."""
    state = authed.app.state.cs
    downloads = Path(state.settings.downloads_dir)
    films = {"A/A.ts": _packets(2000), "B/B.m2ts": _packets(2000, 192, 4), "C/C.ts": _packets(2000, 192, 4),
             "D/D.M2TS": _packets(2000)}
    for rel, data in films.items():
        assert indexer.mpeg_ts(_put(downloads, rel, data)) is True, rel
    state.indexer.scan()
    assert _rows(state) == dict.fromkeys(films, "video/mp2t")


@needs_ffmpeg
def test_real_ts_and_m2ts_samples_are_videos(authed) -> None:
    """Real FFmpeg output: a TS and a Blu-ray-style M2TS (192-byte packets) pass the check and the scan."""
    state = authed.app.state.cs
    downloads = Path(state.settings.downloads_dir)
    (downloads / "Real").mkdir()
    ts = _real_ts(downloads / "Real" / "Real.Film.ts", 6)
    m2ts = _real_ts(downloads / "Real" / "Real.Film.m2ts", 6, "-mpegts_m2ts_mode", "1")
    for path in (ts, m2ts):
        assert path.stat().st_size >= indexer.TS_MIN_BYTES, "the sample must be film-sized for the size rule"
        assert indexer.mpeg_ts(path) is True, path.name
    state.indexer.scan()
    assert _rows(state) == {"Real/Real.Film.ts": "video/mp2t", "Real/Real.Film.m2ts": "video/mp2t"}


@pytest.mark.parametrize("cut", [1, 100, 187, 189, 191, 1000])
def test_a_ts_that_starts_mid_packet_is_still_a_film(tmp_path: Path, cut: int) -> None:
    """The #548 review's Minor 1: a copy cut mid-packet (a trimmed or badly split release) was a film under #543 and
    FFmpeg still reads it; the check finds the packets the way FFmpeg does, by looking for a run of syncs."""
    assert indexer.mpeg_ts(_put(tmp_path, "a.ts", _packets(2000)[cut:])) is True
    assert indexer.mpeg_ts(_put(tmp_path, "b.m2ts", _packets(2000, 192, 4)[cut:])) is True


@needs_ffmpeg
@pytest.mark.parametrize("cut", [1, 100, 187, 189])
def test_a_real_ts_cut_mid_packet_is_still_a_film(tmp_path: Path, cut: int) -> None:
    whole = _real_ts(tmp_path / "whole.ts", 6).read_bytes()
    assert indexer.mpeg_ts(_put(tmp_path, f"cut{cut}.ts", whole[cut:])) is True


def test_an_opening_that_arrived_in_part_is_not_a_no(tmp_path: Path) -> None:
    """The #548 review's Minor 2, round 2: blocks arrive out of order, a 4 KiB block at a time (sparse holes and
    preallocation are block-sized). A run whose missing places all sit in whole zero blocks is "can't tell yet"; once
    the block lands, a film. Zeros inside a block with data are real bytes, so they can say "no"."""
    tail = _packets(2000)[:16_384]
    late = bytearray(4096) + tail[4096:]  # the opening's block not here yet, the next one already is
    assert indexer.mpeg_ts(_put(tmp_path, "late.ts", bytes(late) + bytes(1 << 20))) is None
    lead = bytearray(b"\x01" * 3900) + _packets(100)  # a run starting at 3900 needs places in the second block
    head = bytes(lead[:4096]) + bytes(4096) + bytes(lead[8192:]) + bytes(1 << 20)
    assert indexer.mpeg_ts(_put(tmp_path, "edge.ts", head)) is None
    assert indexer.mpeg_ts(_put(tmp_path, "edge.ts", bytes(lead) + bytes(1 << 20))) is True
    inside = bytearray(_packets(2000))
    inside[300:3000] = bytes(2700)  # zeros inside the block with the opening: real bytes, and they break the run
    inside[3000:] = b"\x01" * (len(inside) - 3000)
    assert indexer.mpeg_ts(_put(tmp_path, "inside.ts", bytes(inside))) is False
    text = REPO_TS.read_bytes()
    assert indexer.mpeg_ts(_put(tmp_path, "code.ts", (text * 200)[:400_000])) is False


@pytest.mark.parametrize("arrived", [300, 500, 700])
def test_a_first_piece_that_ends_a_few_packets_in_is_not_a_no(authed, arrived: int) -> None:
    """#553 review, Minor 1: a .ts that starts near the end of a torrent piece has only that piece's last bytes so far,
    then zeros in the same block (written later) and a zero second block. Round 3 said False (only whole zero blocks
    counted as "not arrived"), so Play's add refused it and the scan remembered "no". It is "can't tell yet"."""
    state = authed.app.state.cs
    downloads = Path(state.settings.downloads_dir)
    path = _put(downloads, "Cut/Cut.ts", _packets(2000)[:arrived] + bytes(4 << 20))
    assert indexer.mpeg_ts(path) is None
    assert state.indexer.index_file(0, path) is True, "Play's add of the download it is opening"
    state.indexer.scan()
    assert _rows(state) == {"Cut/Cut.ts": "video/mp2t"}, "the scan keeps Play's row and remembers no 'no'"


@needs_ffmpeg
def test_a_real_ts_whose_first_piece_ends_early_is_not_a_no(tmp_path: Path) -> None:
    """The same with real FFmpeg TS and M2TS (the reviewer's ts[:b] + zeros)."""
    for name, extra in (("real.ts", ()), ("real.m2ts", ("-mpegts_m2ts_mode", "1"))):
        data = _real_ts(tmp_path / name, 2, *extra).read_bytes()
        for arrived in (300, 500, 700):
            cut = _put(tmp_path, f"cut-{arrived}-{name}", data[:arrived] + bytes(4 << 20))
            assert indexer.mpeg_ts(cut) is None, (name, arrived)


def _timestamps_with_a_sync(data: bytes, packets: int = 40) -> bytes:
    """An M2TS whose arrival timestamps (the 4 bytes before each sync) hold 0x47 at byte 1 in the first ``packets``:
    a false run 3 bytes before the real one, as high-bitrate Blu-ray rips have across dozens of packets."""
    out = bytearray(data)
    first = data.index(0x47) - 4  # the real run's first packet starts 4 bytes before its sync
    for k in range(packets):
        out[first + 192 * k + 1:first + 192 * k + 3] = b"\x47\xff"  # and a next byte no TS header has
    return bytes(out)


def test_a_false_run_in_m2ts_timestamps_does_not_hide_the_real_one(tmp_path: Path) -> None:
    """#553 r4 review, Major: only the first run the search found had its headers checked. An M2TS whose timestamps
    line up 0x47 a packet apart makes that first run a false one (headers that fail), and the real TS read False,
    cached for good (~1 film in 300-450 of a Blu-ray library). Every run is tried until one passes."""
    m2ts = _timestamps_with_a_sync(_packets(2000, 192, 4))
    assert indexer.mpeg_ts(_put(tmp_path, "A.m2ts", m2ts)) is True
    assert indexer.mpeg_ts(_put(tmp_path, "B.m2ts", m2ts[100:])) is True  # cut mid-packet too


@needs_ffmpeg
def test_a_real_m2ts_with_a_sync_in_its_timestamps_is_a_film(tmp_path: Path) -> None:
    """The same on real FFmpeg M2TS output."""
    data = _real_ts(tmp_path / "real.m2ts", 4, "-mpegts_m2ts_mode", "1").read_bytes()
    assert indexer.mpeg_ts(_put(tmp_path, "ats.m2ts", _timestamps_with_a_sync(data))) is True


def test_a_binary_whose_second_block_is_zeros_is_a_no(tmp_path: Path) -> None:
    """#553 review, Minor 2: one 'G' in the last ~192 bytes of block 0 was enough for "can't tell yet" when block 1
    was zeros (1,033 of 2,000 random binaries): never listed, read every scan, and its root counted as arriving."""
    import random

    rng = random.Random(553)  # noqa: S311 - a fixed seed for test bytes, not secrets
    maybes = sum(indexer.mpeg_ts(_put(tmp_path, "r.ts", rng.randbytes(4096) + bytes(1 << 16))) is None
                 for _ in range(400))
    assert maybes <= 2, maybes  # 0 on this seed; round 3 gave ~200
    one = bytearray(b"\x01" * 4096)
    one[4000] = 0x47  # a single 'G' whose next places would all be in the zero block
    assert indexer.mpeg_ts(_put(tmp_path, "one.ts", bytes(one) + bytes(1 << 16))) is False


def test_a_root_whose_ts_reads_fail_or_are_empty_still_says_the_drive_looks_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """#553 review, nit 1: a .ts whose stat works but whose read fails, or an empty .ts, counted as "still arriving",
    so a root of only those never said the drive looked gone. Unreadable is not arriving; empty is not a download."""
    from app.db import Database

    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    downloads, bad, empty = tmp_path / "downloads", tmp_path / "bad", tmp_path / "empty"
    _put(downloads, "A/A.ts", _packets(2000))
    broken = _put(bad, "Film/Film.ts", _packets(2000))
    hollow = _put(empty, "Film/Film.ts", b"")
    scanner = indexer.MediaIndexer(db, [downloads, bad, empty])
    scanner.scan()  # the bad drive's film is listed while it still reads
    assert scanner.index_file(2, hollow) is True  # Play's add of a file it is about to fill
    st = broken.stat()
    os.utime(broken, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))  # changed, so the next scan reads it again
    real_open = Path.open

    def failing(self: Path, *args: object, **kwargs: object) -> object:
        if self == broken:  # stat works, reading the bytes does not (a bad sector, a share half gone)
            raise OSError(5, "Input/output error")
        return real_open(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "open", failing)
    caplog.set_level("WARNING", logger="app.indexer")
    scanner.scan()
    assert scanner.unavailable.get(1) == "empty", scanner.unavailable
    assert scanner.unavailable.get(2) == "empty", scanner.unavailable
    assert 0 not in scanner.unavailable
    assert scanner.index_file(1, broken) is True, "Play's own add still takes it: its stream reports the read error"


def _base64_trie(size: int) -> bytes:
    """The shape of css-line-break's linebreak-trie.d.ts doubled: a base64 table whose records repeat every 192
    characters, so a 'G' in any column lines up 192 bytes apart for the whole file."""
    import base64

    record = base64.b64encode(bytes((i * 7) % 256 for i in range(144)))  # 144 bytes -> 192 characters
    assert len(record) == 192 and b"G" in record
    body = b'export declare const base64 = "' + record * (size // 192) + b'";\n'
    return body[:size]


def test_text_that_lines_up_every_188_or_192_bytes_is_not_a_film(tmp_path: Path) -> None:
    """The ts-resync review's M1: text with a 'G' every 192 bytes (a base64 trie, fixed-width lines dividing 188 or
    192) has a whole run, and the resync found it: such a .ts download was listed as a film. Real TS always has
    control bytes (PIDs, flags); text never does."""
    trie = _base64_trie(120_000)
    lines = b"const GGG = 'GGGGGGGG';\n" * 5000  # 24-byte lines: 8 make 192
    lines188 = (b"G" + b"x" * 45 + b"\n") * 4 * 1000  # 47-byte lines: 4 make 188
    # #553 review, Minor 3: one raw ESC anywhere (ansi colours in a bundle), or UTF-16 Cyrillic (0x04 after each
    # 'G\0'), let aligned text through a gate that looked at the whole head; the run's own headers must look like TS
    escaped = b'const red = "\x1b[31m";\n' + trie
    cyrillic = (("G" + "\u0436" * 92 + "\n") * 2000).encode("utf-16-le")  # 94 characters: 188 bytes a line
    for name, data in (("trie.d.ts", trie), ("lines.ts", lines), ("lines188.ts", lines188),
                       ("utf16.ts", lines.decode().encode("utf-16-le")), ("bundle.m2ts", trie),
                       ("ansi.ts", escaped), ("late-esc.ts", trie[:6000] + b"\x1b" + trie[6000:]),
                       ("cyrillic.ts", cyrillic)):
        assert len(data) >= indexer.TS_MIN_BYTES, name
        assert indexer.mpeg_ts(_put(tmp_path, name, data)) is False, name


def test_binaries_and_short_text_are_a_no_not_a_maybe(tmp_path: Path) -> None:
    """The ts-resync review's m1: a binary with one 'G' and zeros 188 bytes on, or short text with two 'G's, was
    "can't tell yet": never listed, never cached, read again every scan. Now "no"."""
    elf = bytearray(8192)
    elf[:7] = b"\x7fELF\x02\x01\x01"
    elf[64] = 0x47
    elf[2000:2100] = b"\x01" * 100
    sqlite = bytearray(8192)
    sqlite[:16] = b"SQLite format 3\0"
    sqlite[100] = 0x47
    sqlite[1000:1004] = b"\x10\x00\x01\x01"
    short = b"G" + b"x" * 187 + b"G" + b"// short text\n" * 10  # two 'G's 188 apart, then the end of the file
    for name, data in (("elf.ts", bytes(elf) * 20), ("db.ts", bytes(sqlite) * 20), ("short.ts", short)):
        assert indexer.mpeg_ts(_put(tmp_path, name, data)) is False, name


def test_a_root_whose_files_all_fail_to_stat_still_says_the_drive_looks_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """The ts-resync review's m2: Minor 3 must count only .ts files still arriving as found, never files whose stat
    fails (a dying disk), or that true warning goes quiet."""
    from app.db import Database

    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    downloads, extra = tmp_path / "downloads", tmp_path / "extra"
    _put(downloads, "A/A.ts", _packets(2000))
    film = _put(extra, "Film/Film.mkv", b"\x1a\x45\xdf\xa3" + bytes(4096))
    scanner = indexer.MediaIndexer(db, [downloads, extra])
    scanner.scan()
    real_stat = Path.stat

    def failing(self: Path, *args: object, **kwargs: object) -> os.stat_result:
        if self.name == film.name:
            raise OSError(5, "Input/output error")
        return real_stat(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "stat", failing)
    caplog.set_level("WARNING", logger="app.indexer")
    scanner.scan()
    assert scanner.unavailable.get(1) == "empty", scanner.unavailable
    assert "media root empty" in caplog.text


def test_a_folder_whose_only_film_is_still_arriving_is_not_a_disconnected_drive(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    """The #548 review's Minor 3: a library root whose only file is a .ts with its opening still zeros (Play added
    its row) was "empty", so the scan warned the drive looked disconnected and froze the root's removals."""
    from app.db import Database

    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    downloads, extra = tmp_path / "downloads", tmp_path / "extra"
    _put(downloads, "A/A.ts", _packets(2000))
    film = _put(extra, "Film/Film.ts", bytes(1 << 20))
    scanner = indexer.MediaIndexer(db, [downloads, extra])
    assert scanner.index_file(1, film) is True
    caplog.set_level("WARNING", logger="app.indexer")
    scanner.scan()
    assert 1 not in scanner.unavailable, scanner.unavailable
    assert "media root empty" not in caplog.text


def test_a_tiny_ts_shaped_file_is_not_a_film_yet(tmp_path: Path) -> None:
    """Right sync bytes but under the size rule: "can't tell" (a download still growing), never "a film"."""
    assert indexer.mpeg_ts(_put(tmp_path, "x.ts", _packets(5))) is None
    # two packets then the end: a first piece that ends 376 bytes in (#553 review, Minor 1), so "can't tell yet"
    assert indexer.mpeg_ts(_put(tmp_path, "y.ts", _packets(2))) is None
    assert indexer.mpeg_ts(_put(tmp_path, "w.ts", _packets(1))) is False  # one sync: as likely a binary's 'G'
    assert indexer.mpeg_ts(_put(tmp_path, "z.ts", b"G" + b"x" * 400)) is False  # 'G' once, then no sync at 188
    assert indexer.mpeg_ts(_put(tmp_path, "e.ts", b"export const G = 1;\n")) is False  # one 'G' near a short end


def test_a_download_whose_opening_is_not_on_disk_yet_is_never_stuck(authed) -> None:
    """Zeros at the start (sparse or preallocated): Play's add takes it, the scan neither adds nor drops it, and once
    the opening lands the next scan has it as a film. A "not a video" verdict is re-checked when the bytes change."""
    state = authed.app.state.cs
    downloads = Path(state.settings.downloads_dir)
    size = 1 << 20
    path = _put(downloads, "Film.2024/Film.2024.ts", b"\0" * size)
    rel = "Film.2024/Film.2024.ts"
    assert indexer.mpeg_ts(path) is None
    state.indexer.scan()
    assert _rows(state) == {}, "a file whose opening isn't there is not added by the scan"
    assert state.indexer.index_file(0, path) is True, "Play's add of a download it is opening must still work"
    state.indexer.scan()
    assert _rows(state) == {rel: "video/mp2t"}, "the scan must not drop Play's row while it can't tell"

    # The opening arrives (same size, as qBittorrent writes into the file): a film
    with path.open("r+b") as f:
        f.write(_packets(500))
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    assert indexer.mpeg_ts(path) is True
    state.indexer.scan()
    assert _rows(state) == {rel: "video/mp2t"}

    # A "no" is remembered only for those exact bytes: rewritten as a film, the next scan takes it
    other = _put(downloads, "Other/Other.ts", b"not a film yet " * 70_000)
    state.indexer.scan()
    assert "Other/Other.ts" not in _rows(state)
    other.write_bytes(_packets(6000))
    st = other.stat()
    os.utime(other, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    state.indexer.scan()
    assert _rows(state)["Other/Other.ts"] == "video/mp2t"


def test_the_scan_reads_a_ts_file_s_head_once_while_it_is_unchanged(authed, monkeypatch: pytest.MonkeyPatch) -> None:
    """Scans run every minute or so: an unchanged .ts is not re-read each time (a slow share pays for every read)."""
    state = authed.app.state.cs
    _put(Path(state.settings.downloads_dir), "A/A.ts", _packets(2000))
    reads: list[Path] = []
    real = indexer.mpeg_ts
    monkeypatch.setattr(indexer, "mpeg_ts", lambda p: reads.append(p) or real(p))
    for _ in range(3):
        state.indexer.scan()
    assert len(reads) == 1
    assert _rows(state) == {"A/A.ts": "video/mp2t"}


def test_without_ffmpeg_an_mpeg_ts_film_is_unreadable_not_direct(authed, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk review's nit 4: with no FFmpeg, the answer was "direct" for every type, and no browser plays a raw
    MPEG-TS file. Other types keep "direct" (Chrome plays many MKVs as they are)."""
    state = authed.app.state.cs
    downloads = Path(state.settings.downloads_dir)
    _put(downloads, "A/A.ts", _packets(2000))
    _put(downloads, "B/B.mkv", b"\x1a\x45\xdf\xa3" + b"\0" * 4096)
    state.indexer.scan()
    with state.db.connect() as conn:
        ids = {r["rel_path"]: r["id"] for r in conn.execute("SELECT id, rel_path FROM media")}
    monkeypatch.setattr(transcode, "available", lambda: False)
    ts = authed.get(f"/api/media/{ids['A/A.ts']}/playback-info").json()
    # still_downloading None: the player shows these words at once ("Can't play this file"); False would send it off
    # for a fresh copy ("Getting a fresh one…"), and another copy can't help a server without FFmpeg (#548 review nit)
    assert ts["mode"] == "unreadable" and ts["still_downloading"] is None, ts
    assert "FFmpeg" in ts["reason"], ts
    assert authed.get(f"/api/media/{ids['B/B.mkv']}/playback-info").json()["mode"] == "direct"
