"""Owner bug #168: the engine reads where a file's index really is from the file's own first bytes
(``opening_engine.headers``). Pure: a reader over bytes in memory, None where a piece isn't proved yet."""

from __future__ import annotations

import struct

from opening_engine import headers
from opening_engine.headers import WAIT, Located, locate
from tests.engine_swarm import MiB, needs_libtorrent

FTYP = struct.pack(">I4s4sI16s", 32, b"ftyp", b"isom", 0x200, b"isomiso2avc1mp41")
FREE = struct.pack(">I4s", 8, b"free")


def _reader(data: bytes, missing: tuple[int, int] | None = None):
    """``read(offset, n)`` over ``data``; None when the span touches ``missing`` (bytes not proved yet)."""

    def read(at: int, n: int) -> bytes | None:
        if missing and at < missing[1] and at + n > missing[0]:
            return None
        return data[at:at + n]

    return read


def _sparse(size: int, parts: dict[int, bytes]):
    """A reader for a big file without making it: zeros except ``parts``."""

    def read(at: int, n: int) -> bytes:
        out = bytearray(n)
        for start, blob in parts.items():
            lo, hi = max(at, start), min(at + n, start + len(blob))
            if lo < hi:
                out[lo - at:hi - at] = blob[lo - start:hi - start]
        return bytes(out)

    return read


def _mp4_end_moov(size: int, moov: int) -> tuple[dict[int, bytes], int]:
    mdat = size - 32 - 8 - moov
    return {0: FTYP + FREE + struct.pack(">I4s", mdat, b"mdat"),
            size - moov: struct.pack(">I4s", moov, b"moov")}, size - moov


# --- MP4 ---------------------------------------------------------------------------------------------------------


def test_the_owners_file_shape_an_mp4_with_its_moov_at_the_end_names_moov_to_the_end():
    """#168's file: 3,172,739,951 B with a 6,308,817 B moov after the mdat. The 2-piece guess covered 6,040,431 B."""
    size, moov = 3_172_739_951, 6_308_817
    parts, start = _mp4_end_moov(size, moov)
    found = locate(_sparse(size, parts), size)
    assert found == Located("mp4", [(start, size)])
    assert found.index_bytes == moov and found.final


def test_a_fast_start_mp4_changes_nothing():
    data = FTYP + struct.pack(">I4s", 1000, b"moov") + bytes(992) + struct.pack(">I4s", 5000, b"mdat") + bytes(4992)
    assert locate(_reader(data), len(data)) is None


def test_a_largesize_mdat_is_read_from_its_64_bit_size():
    size, moov = 5 * 2**32, 3_000_000
    mdat = size - 32 - moov
    parts = {0: FTYP + struct.pack(">I4sQ", 1, b"mdat", mdat), 32 + mdat: struct.pack(">I4sQ", 1, b"moov", moov)}
    assert locate(_sparse(size, parts), size) == Located("mp4", [(32 + mdat, size)])


def test_an_mdat_to_the_end_of_the_file_or_nothing_after_it_changes_nothing():
    size = 10_000_000
    assert locate(_sparse(size, {0: FTYP + struct.pack(">I4s", 0, b"mdat")}), size) is None
    assert locate(_sparse(size, {0: FTYP + struct.pack(">I4s", size - 32, b"mdat")}), size) is None


def test_a_tail_bigger_than_the_index_cap_is_not_fetched_first():
    size = 2_000_000_000
    parts, _ = _mp4_end_moov(size, headers.INDEX_READ_MAX + 1)
    assert locate(_sparse(size, parts), size) is None


def test_zeros_garbage_and_other_formats_change_nothing():
    for data in (bytes(4096), b"\xff" * 4096, b"RIFF" + bytes(4092), FREE + FTYP + bytes(4056)):
        assert locate(_reader(data), len(data)) is None
    bad = FTYP + struct.pack(">I4s", 4, b"mdat") + bytes(100)  # a box shorter than its own header
    assert locate(_reader(bad), len(bad)) is None


def test_bytes_not_proved_yet_mean_wait():
    size = 50_000_000
    parts, _ = _mp4_end_moov(size, 1_000_000)
    data = _sparse(size, parts)
    assert locate(lambda at, n: None, size) is WAIT
    assert locate(lambda at, n: None if at >= 32 else data(at, n), size) is WAIT


# --- MKV ---------------------------------------------------------------------------------------------------------


def _id(value: int) -> bytes:
    return value.to_bytes((value.bit_length() + 7) // 8, "big")


def _size(n: int) -> bytes:
    return bytes([0x01]) + n.to_bytes(7, "big")  # an 8-byte EBML size


def _el(ident: int, body: bytes) -> bytes:
    return _id(ident) + _size(len(body)) + body


def _seek(ident: int, pos: int) -> bytes:
    return _el(0x4DBB, _el(0x53AB, _id(ident)) + _el(0x53AC, pos.to_bytes(4, "big")))


def _mkv(seeks: list[tuple[int, int]], size: int, tails: dict[int, bytes]) -> tuple[bytes, int, dict[int, bytes]]:
    ebml = _el(0x1A45DFA3, _el(0x4282, b"matroska"))
    head = ebml + _id(0x18538067) + _size(size - len(ebml) - 12)
    origin = len(head)
    head += _el(0x114D9B74, b"".join(_seek(i, p) for i, p in seeks)) + _el(0x1F43B675, b"")
    return head, origin, {origin + pos: blob for pos, blob in tails.items()}


def test_an_mkv_seekhead_names_tags_as_index_and_cues_as_seek_hint_first_then_whole():
    size = 900_000_000
    tags_at, cues_at = size - 200_000 - 6_000_000, size - 200_000 - 6_000_000 + 120_000
    head, origin, _ = _mkv([], size, {})
    rel_tags, rel_cues = tags_at - origin, cues_at - origin
    head, origin, tails = _mkv([(0x1254C367, rel_tags), (0x1C53BB6B, rel_cues)], size, {
        rel_tags: _el(0x1254C367, bytes(100_000)), rel_cues: _el(0x1C53BB6B, bytes(5_000_000))})
    parts = {0: head, **tails}
    data = _sparse(size, parts)
    # the tail isn't proved yet: 16-byte hints stand for both, and the walk is asked again
    early = locate(lambda at, n: None if at >= tags_at else data(at, n), size)
    assert early == Located("mkv", [(tags_at, tags_at + 16)], [(cues_at, cues_at + 16)], final=False)
    whole = locate(data, size)
    assert whole == Located("mkv", [(tags_at, tags_at + 12 + 100_000)], [(cues_at, cues_at + 12 + 5_000_000)])


def test_an_mkv_second_seekhead_is_followed():
    size = 400_000_000
    head, origin, _ = _mkv([], size, {})
    second, tags = size - 1_000_000 - origin, size - 500_000 - origin
    head, origin, tails = _mkv([(0x114D9B74, second)], size, {
        second: _el(0x114D9B74, _seek(0x1254C367, tags)), tags: _el(0x1254C367, bytes(1000))})
    found = locate(_sparse(size, {0: head, **tails}), size)
    assert found.final and [a for a, _ in found.index] == [origin + second, origin + tags]


def test_an_mkv_without_a_seekhead_changes_nothing():
    ebml = _el(0x1A45DFA3, _el(0x4282, b"matroska"))
    data = ebml + _id(0x18538067) + _size(5000) + _el(0x1F43B675, bytes(4000))
    assert locate(_reader(data), len(data)) is None


# --- headers that lie (lead review): always today's guess, never a stall, never the whole file first ------------


def test_an_mdat_size_past_the_file_or_inside_a_box_header_changes_nothing():
    size = 50_000_000
    for mdat in (size, size * 3, 2**32 - 1):
        assert locate(_sparse(size, {0: FTYP + struct.pack(">I4s", mdat, b"mdat")}), size) is None
    big = FTYP + struct.pack(">I4sQ", 1, b"mdat", 2**63)
    assert locate(_sparse(size, {0: big}), size) is None


def test_an_mdat_size_that_ends_where_no_box_starts_is_a_lie_once_those_bytes_are_proved():
    size, lie = 50_000_000, 49_000_000
    parts = {0: FTYP + struct.pack(">I4s", lie - 32, b"mdat"), lie: b"\x00\xff\x01\xfe" * 4}
    data = _sparse(size, parts)
    # till the tail's bytes are proved the tail stands, not settled; then the lie sends it back to the guess
    early = locate(lambda at, n: None if at >= lie else data(at, n), size)
    assert early == Located("mp4", [(lie, size)], final=False)
    assert locate(data, size) is None


def test_tail_boxes_that_run_past_the_end_or_stop_short_of_it_are_a_lie():
    size, end = 50_000_000, 49_000_000
    head = FTYP + struct.pack(">I4s", end - 32, b"mdat")
    over = {0: head, end: struct.pack(">I4s", size - end + 1, b"moov")}
    short = {0: head, end: struct.pack(">I4s", 1000, b"moov"), end + 1000: bytes(16)}
    assert locate(_sparse(size, over), size) is None
    assert locate(_sparse(size, short), size) is None
    ok = {0: head, end: struct.pack(">I4s", 1000, b"free"), end + 1000: struct.pack(">I4s", 0, b"moov")}
    assert locate(_sparse(size, ok), size) == Located("mp4", [(end, size)])


def test_a_100_mb_moov_at_the_end_is_not_fetched_first():
    size = 3_000_000_000
    parts, _ = _mp4_end_moov(size, 100 * 1024 * 1024)
    assert locate(_sparse(size, parts), size) is None


def test_an_mkv_whose_seek_targets_point_past_the_end_changes_nothing():
    size = 300_000_000
    head, origin, _ = _mkv([(0x1254C367, size), (0x1C53BB6B, 2**31)], size, {})
    assert locate(_sparse(size, {0: head}), size) is None


def test_an_mkv_target_whose_size_runs_past_the_end_is_cut_at_the_end_and_a_huge_one_stays_a_hint():
    size = 300_000_000
    head, origin, _ = _mkv([], size, {})
    tags, cues = size - 1000 - origin, size - 200_000_000 - origin
    head, origin, tails = _mkv([(0x1254C367, tags), (0x1C53BB6B, cues)], size, {
        tags: _id(0x1254C367) + _size(10**9), cues: _id(0x1C53BB6B) + _size(150_000_000)})
    found = locate(_sparse(size, {0: head, **tails}), size)
    assert found.index == [(origin + tags, size)]
    assert found.seek == [(origin + cues, origin + cues + 16)], "a 150 MB Cues is not fetched first"


def test_an_mkv_naming_more_targets_than_the_app_would_reads_64_at_most():
    size = 900_000_000
    head, origin, _ = _mkv([], size, {})
    at = [size - 10_000 * (i + 1) - origin for i in range(100)]
    head, origin, tails = _mkv([(0x1254C367, a) for a in at], size, {a: _el(0x1254C367, bytes(100)) for a in at})
    found = locate(_sparse(size, {0: head, **tails}), size)
    assert len(found.index) + len(found.seek) == headers.MAX_BOXES


def test_an_mkv_seekhead_whose_header_is_the_files_last_bytes_changes_nothing():
    ebml = _el(0x1A45DFA3, _el(0x4282, b"matroska"))
    head = ebml + _id(0x18538067) + _size(12)
    data = head + _id(0x114D9B74) + _size(100)  # names 100 bytes, has none
    assert locate(_reader(data), len(data)) is None


# --- through the engine's tick (desk review F1): a walk's own hint is replaced by what it reads next -------------


@needs_libtorrent
def test_the_ticks_cues_hint_is_replaced_by_the_whole_cues_once_its_size_is_read_and_an_apps_range_stays() -> None:
    import threading
    from types import SimpleNamespace
    from unittest.mock import Mock

    from opening_engine import plan
    from opening_engine.engine import Engine, Entry

    span = plan.Span(offset=0, size=900 * MiB, piece_length=4 * MiB, num_pieces=225)
    tags, cues = span.size - 8 * MiB, span.size - 6 * MiB
    hint = Located("mkv", [(tags, tags + 16)], [(cues, cues + 16)], final=False)
    whole = Located("mkv", [(tags, tags + 100_012)], [(cues, cues + 5_000_012)])

    def tick(app_seek: list[tuple[int, int]] | None) -> list[plan.Focus]:
        handle = Mock()
        handle.status.return_value = SimpleNamespace(
            pieces=[p == 0 for p in range(225)], has_metadata=True, flags=0, download_rate=0,
            is_seeding=False, is_finished=False, total_payload_download=0, save_path="")
        handle.get_download_queue.return_value = []
        handle.torrent_file.return_value.num_pieces.return_value = 225
        files = handle.torrent_file.return_value.files.return_value
        files.num_files.return_value = 1
        files.file_path.side_effect = lambda i: "synthetic/film.mkv"
        handle.get_piece_priorities.return_value = [4] * 225
        focus = plan.Focus(file=0) if app_seek is None else plan.Focus(file=0, seek_index=app_seek)
        entry = Entry(handle, "", 0, play=True, windows={0: focus}, priority_intent=[4])
        engine = Engine.__new__(Engine)
        engine._pops, engine._wake, engine._written_lock = 0, threading.Event(), threading.Lock()
        engine._span = Mock(return_value=span)
        engine._wanted_pieces = Mock(return_value=set(range(225)))
        walks = iter([hint, whole])

        def located(entry: Entry, *_args: object) -> Located:
            entry.located[0] = next(walks)
            return entry.located[0]

        engine._located = located
        seen = []
        for _ in range(2):
            engine._refresh(entry)
            seen.append(entry.windows[0])
        return seen

    first, second = tick(None)
    assert (first.index, first.seek_index) == (hint.index, hint.seek)
    assert (second.index, second.seek_index) == (whole.index, whole.seek), "the 16-byte Cues hint was kept for good"
    first, second = tick([(1000, 2000)])
    assert second.index == whole.index and second.seek_index == [(1000, 2000)], "the app's seek range stays"


@needs_libtorrent
def test_before_the_files_first_piece_the_walk_asks_the_handle_nothing() -> None:
    """Desk fs5 (fast-start median 3.9 s vs 2.9 s): no status/priority call per tick before piece 0 is here."""
    from unittest.mock import Mock

    from opening_engine import plan
    from opening_engine.engine import Engine, Entry

    span = plan.Span(offset=3 * MiB, size=600 * MiB, piece_length=2 * MiB, num_pieces=302)
    handle, ti = Mock(), Mock()
    entry = Entry(handle, "", 0, play=True, windows={0: plan.Focus(file=0)}, priority_intent=[4])
    engine = Engine.__new__(Engine)
    have = [p != 1 for p in range(302)]  # every piece but the file's first (offset 3 MiB → piece 1)
    assert engine._located(entry, handle, ti, Mock(), 0, span, have, 10.0) is None
    assert handle.mock_calls == [] and ti.mock_calls == [], "the handle was asked before the file's first bytes"
    assert entry.locate_at == {}, "the retry clock started before there was anything to read"
