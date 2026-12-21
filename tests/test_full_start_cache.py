"""Get & play admits a complete opening, including for a fast or previously warmed copy."""

import asyncio

import pytest

from app import partial, transcode
from app.partial import HAVE, PartialFile
from tests.test_playnow_stream_threshold import _gate_state, _probed

MIB = 2**20


@pytest.fixture
def movie(tmp_path, monkeypatch):
    monkeypatch.setattr(transcode, "_partial_raw", transcode.OrderedDict())
    pf = PartialFile("b" * 40, 0, tmp_path / "film.ts", 48 * MIB, 0, MIB)
    pf.path.write_bytes(b"synthetic transport stream")
    _probed(pf, 2.2e6)
    return pf


@pytest.mark.parametrize("count", [3, 8, 23, 24])
def test_even_an_extremely_fast_copy_requires_the_full_start_cache(movie, count):
    pieces = [HAVE] * count + [0] * (48 - count)
    for speed in (None, 100 * MIB):
        answer = partial.readiness(movie, pieces, speed, engine=True, peers=20, seeds=10, full_cache=True)
        assert answer["need_bytes"] == 24 * MIB
        assert answer["ready"] == (count == 24)
        assert (answer["opening"] == 100) == answer["ready"]


def test_pack_offset_and_holes_are_measured_from_the_files_own_first_byte(movie):
    pf = PartialFile(movie.info_hash, 1, movie.path, 48 * MIB, MIB + 1, MIB)
    pieces = [0] + [HAVE] * 24
    check = partial.readiness
    assert not check(pf, pieces, full_cache=True)["ready"]  # one byte short
    pieces.append(HAVE)
    assert check(pf, pieces, full_cache=True)["ready"]
    pieces[12] = 1  # in flight
    assert not check(pf, pieces, full_cache=True)["ready"]


def test_cache_includes_the_larger_segment_and_outlying_index(movie, monkeypatch):
    monkeypatch.setattr(partial, "first_segment_bytes", lambda pf, pieces: 30 * MIB)
    monkeypatch.setattr(partial, "index_ranges", lambda pf, pieces: [(47 * MIB, 48 * MIB)])
    pieces = [HAVE] * 24 + [0] * 24
    assert partial.readiness(movie, pieces, full_cache=True)["need_bytes"] == 30 * MIB
    pieces[24:30] = [HAVE] * 6
    assert not partial.readiness(movie, pieces, full_cache=True)["ready"]
    pieces[-1] = HAVE
    assert partial.readiness(movie, pieces, full_cache=True)["ready"]


def test_short_files_stop_at_eof_and_preallocation_is_not_data(movie):
    pf = PartialFile(movie.info_hash, 2, movie.path, 5 * MIB, 0, MIB)
    pieces = [HAVE] * 5
    assert partial.readiness(pf, pieces, full_cache=True)["ready"]
    pf.path.write_bytes(bytes(16))
    found = partial.readiness(pf, pieces, full_cache=True)
    assert not found["ready"] and found["opening"] < 100


def test_full_focus_without_waiting_for_the_bitrate_probe(movie, monkeypatch):
    async def scenario():
        state, pieces = _gate_state()
        pieces.extend([HAVE] * 8 + [0] * 40)
        gate = partial.gate_for(state)
        monkeypatch.setattr(partial, "engine_holds", lambda qbit, info_hash: True)
        monkeypatch.setattr(transcode, "partial_raw", lambda key: None)
        calls = []
        pending = asyncio.get_running_loop().create_future()
        monkeypatch.setattr(gate, "warm", lambda pf: calls.append("probe") or pending)
        monkeypatch.setattr(gate, "focus", lambda pf, **kw: calls.append(kw["need"]))
        async def unexpected_wait(*args, **kwargs):
            pytest.fail("a bitrate probe cannot shrink this cache")
        monkeypatch.setattr(partial.asyncio, "wait", unexpected_wait)
        try:
            found = await partial.opening(state, movie, 100 * MIB, focus=True, full_cache=True)
            assert calls == ["probe", 24 * MIB]
            assert not found["ready"] and 0 < found["opening"] < 100
        finally:
            pending.cancel()

    asyncio.run(scenario())
