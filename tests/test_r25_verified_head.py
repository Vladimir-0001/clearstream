"""Riptide 25: the full startup cache sized by the film's bitrate and the verified head's own growth.

docs/GET-AND-PLAY.md "Verified head by bitrate": READY_BYTES stays the ceiling and today's answer whenever the bitrate
or the verified rate is unknown, or the head grows slower than the film plays.
"""

import time
import types

import pytest

from app import partial, transcode
from app.partial import HAVE, PartialFile
from tests.test_playnow_stream_threshold import _probed

MIB = 2**20


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch):
    tick = Clock()
    monkeypatch.setattr(partial, "time", types.SimpleNamespace(monotonic=tick, time=time.time, sleep=time.sleep))
    return tick


@pytest.fixture
def film(tmp_path, monkeypatch):
    monkeypatch.setattr(transcode, "_partial_raw", transcode.OrderedDict())
    pf = PartialFile("d" * 40, 0, tmp_path / "film.ts", 128 * MIB, 0, MIB)
    pf.path.write_bytes(b"synthetic transport stream")
    _probed(pf, 4e6)  # 4 Mbit/s: 0.5 MB/s
    return pf


def _have(count: int, total: int = 128) -> list[int]:
    return [HAVE] * count + [0] * (total - count)


def test_rule_sizes_a_low_bitrate_head_from_its_seconds_and_the_rate_it_cannot_cover():
    rate = 500_000.0
    # The head grows far faster than 1.5x the film: 8 s of the film, floored at FAST_MIN_START_BYTES.
    assert partial.verified_start_bytes(128 * MIB, rate, 10 * MIB) == (4_000_000, "rule")
    # Just faster than the film: 8 s plus 30 s of the shortfall to 1.5x.
    need, why = partial.verified_start_bytes(128 * MIB, rate, rate)
    assert why == "rule" and need == 4_000_000 + 250_000 * 30
    # A tiny bitrate never goes below FAST_MIN_START_BYTES nor below the first copied segment.
    assert partial.verified_start_bytes(128 * MIB, 50_000.0, 10 * MIB) == (3 * MIB, "rule")
    assert partial.verified_start_bytes(128 * MIB, rate, 10 * MIB, floor=6 * MIB) == (6 * MIB, "rule")


@pytest.mark.parametrize("rate,verified", [(None, 10 * MIB), (500_000.0, None), (500_000.0, 400_000.0),
                                           (0.0, 10 * MIB), (float("nan"), 10 * MIB)])
def test_unknown_or_slow_keeps_todays_full_cache(rate, verified):
    assert partial.verified_start_bytes(128 * MIB, rate, verified) == (24 * MIB, "cache")


def test_high_bitrate_reaches_the_ceiling_and_keeps_todays_cache():
    # A 1080p remux at 4 MB/s or a 4K file at 8 MB/s: 8 s of the film is already more than READY_BYTES.
    assert partial.verified_start_bytes(2**33, 4e6, 40e6) == (24 * MIB, "cache")
    assert partial.verified_start_bytes(2**33, 8e6, 80e6) == (24 * MIB, "cache")
    # A first segment larger than READY_BYTES still wins, as today.
    assert partial.verified_start_bytes(2**33, 500_000.0, 40e6, floor=30 * MIB) == (30 * MIB, "cache")
    # A short file stops at its end.
    assert partial.verified_start_bytes(5 * MIB, None, None) == (5 * MIB, "cache")


def test_verified_rate_needs_two_seconds_and_growth(clock):
    assert partial.verified_rate("k:0", 0) is None
    clock.now += 1.0
    assert partial.verified_rate("k:0", 2 * MIB) is None  # under VERIFIED_MIN_SPAN
    clock.now += 1.0
    assert partial.verified_rate("k:0", 4 * MIB) == pytest.approx(2 * MIB)
    clock.now += 2.0
    assert partial.verified_rate("k:0", 4 * MIB) == pytest.approx(MIB)  # a stalled head drags it down
    # A head that shrank (a recheck, a new copy) starts over.
    assert partial.verified_rate("k:0", MIB) is None
    # Samples older than VERIFIED_WINDOW drop out; a file nobody looked at is forgotten.
    clock.now += partial.VERIFIED_WINDOW + 1
    assert partial.verified_rate("k:1", 0) is None
    assert "k:0" not in partial._heads


def test_verified_rate_keeps_at_most_one_sample_per_half_second(clock):
    for step in range(200):
        clock.now += 0.05
        partial.verified_rate("k:0", step * 1000)
    assert len(partial._heads["k:0"]) <= partial.VERIFIED_WINDOW / partial.VERIFIED_EVERY + 2


def test_readiness_offers_play_on_the_smaller_head_once_the_rate_is_measured(film, clock):
    first = partial.readiness(film, _have(0), full_cache=True)
    assert first["need_bytes"] == 24 * MIB and first["need_why"] == "cache" and first["verified_bps"] is None
    clock.now += 1.0
    assert not partial.readiness(film, _have(4), full_cache=True)["ready"]  # rate not measured yet: 24 MiB
    clock.now += 1.0
    found = partial.readiness(film, _have(8), full_cache=True)
    assert found["need_why"] == "rule" and found["verified_bps"] == 4 * MIB
    assert found["need_bytes"] == 4_000_000 and found["ready"] and found["opening"] == 100


def test_a_head_slower_than_the_film_keeps_the_full_cache(film, clock):
    partial.readiness(film, _have(0), full_cache=True)
    clock.now += 20.0
    found = partial.readiness(film, _have(8), full_cache=True)  # 8 MiB in 20 s: 0.42 MB/s under 0.5 MB/s
    assert found["need_why"] == "cache" and found["need_bytes"] == 24 * MIB and not found["ready"]


def test_unknown_bitrate_keeps_the_full_cache(film, clock):
    transcode._partial_raw.clear()
    partial.readiness(film, _have(0), full_cache=True)
    clock.now += 3.0
    found = partial.readiness(film, _have(20), full_cache=True)
    assert found["need_bytes"] == 24 * MIB and found["need_why"] == "cache" and not found["ready"]


def test_a_granted_play_is_not_taken_back_by_a_later_slower_look(film, clock):
    partial.readiness(film, _have(0), full_cache=True)
    clock.now += 2.0
    assert partial.readiness(film, _have(8), full_cache=True)["ready"]
    # Playback-info asks again within the hold, after a slow stretch that alone would ask for more than the grant.
    clock.now += 12.0
    later = partial.readiness(film, _have(9), full_cache=True)
    assert later["ready"] and later["need_bytes"] == 4_000_000 and later["need_why"] == "rule"
    assert partial.VERIFIED_HOLD == partial.FAST_HOLD_SECONDS == 30.0


def test_a_download_that_stalls_after_the_grant_gets_the_full_cache_back(film, clock):
    """#870 review, finding 1: the grant once lasted 30 minutes, so any look at a stalled download in that time was
    told "ready" on 8 s of film. Now it ends with the hold (30 s), and at once when the verified rate is gone."""
    partial.readiness(film, _have(0), full_cache=True)
    clock.now += 2.0
    assert partial.readiness(film, _have(12), full_cache=True)["ready"]
    # The swarm stalls. 25 minutes later another look (another account, a re-press) must not start Play.
    clock.now += 25 * 60
    late = partial.readiness(film, _have(12), full_cache=True)
    assert (late["need_bytes"], late["need_why"], late["verified_bps"], late["ready"]) == (24 * MIB, "cache", None,
                                                                                          False)
    # Within the hold too: a stalled window (no growth over VERIFIED_WINDOW) drops the grant before the 30 s are up.
    partial.forget(types.SimpleNamespace(), film.info_hash)
    partial.readiness(film, _have(0), full_cache=True)
    clock.now += 2.0
    assert partial.readiness(film, _have(12), full_cache=True)["ready"]
    clock.now += 1.0
    pieces = _have(12)
    pieces[5] = 0  # a recheck failed a piece: the head shrank to 5 MiB, the samples start over
    assert partial.readiness(film, pieces, full_cache=True)["verified_bps"] is None
    again = partial.readiness(film, _have(12), full_cache=True)
    assert again["need_bytes"] == 24 * MIB and not again["ready"] and film.key not in partial._granted


def test_a_missing_piece_landing_behind_out_of_order_ones_is_not_speed(film, clock):
    """#870 review, finding 2: a warm copy holds pieces 3-11 but not 2 (head 2 MiB). Piece 2 lands and the head jumps
    to 12 MiB in 2 s; read as head growth that is 5 MB/s, but the download moved 1 MiB. No rule, no early Play."""
    pieces = _have(12)
    pieces[2] = 0
    first = partial.readiness(film, pieces, full_cache=True)
    assert first["head_bytes"] == 2 * MIB
    clock.now += 2.0
    found = partial.readiness(film, _have(12), full_cache=True)
    assert found["head_bytes"] == 12 * MIB
    assert (found["need_bytes"], found["need_why"], found["verified_bps"], found["ready"]) == (24 * MIB, "cache", None,
                                                                                               False)
    # The download then really carries on at 0.3 MB/s for a 0.5 MB/s film: still the full cache.
    for more in range(1, 7):
        clock.now += 3.5
        pieces = _have(12 + more)
        assert partial.readiness(film, pieces, full_cache=True)["need_why"] == "cache"


def test_verified_rate_is_capped_by_the_downloaded_bytes(clock):
    partial.verified_rate("k:0", 0, done=10 * MIB, piece=MIB)
    clock.now += 2.0
    # The head grew 10 MiB but only 1 piece was downloaded: under VERIFIED_MIN_PIECES.
    assert partial.verified_rate("k:0", 10 * MIB, done=11 * MIB, piece=MIB) is None
    clock.now += 2.0
    # 3 pieces in 4 s: the rate is the download's 0.75 MiB/s, not the head's 2.5 MiB/s.
    assert partial.verified_rate("k:0", 10 * MIB, done=13 * MIB, piece=MIB) == pytest.approx(0.75 * MIB)
    # Downloaded bytes that shrank (a recheck) start over like a shrinking head.
    assert partial.verified_rate("k:0", 10 * MIB, done=12 * MIB, piece=MIB) is None


def test_index_and_probe_needs_stay(film, clock, monkeypatch):
    monkeypatch.setattr(partial, "index_ranges", lambda pf, pieces: [(127 * MIB, 128 * MIB)])
    partial.readiness(film, _have(0), full_cache=True)
    clock.now += 2.0
    found = partial.readiness(film, _have(8), full_cache=True)
    assert found["need_why"] == "rule" and not found["ready"]  # the tail index isn't on disk
    pieces = _have(8)
    pieces[-1] = HAVE
    assert partial.readiness(film, pieces, full_cache=True)["ready"]


def test_forget_drops_samples_and_grants(film, clock):
    partial.readiness(film, _have(0), full_cache=True)
    clock.now += 2.0
    assert partial.readiness(film, _have(8), full_cache=True)["ready"]
    partial.forget(types.SimpleNamespace(), film.info_hash)
    assert film.key not in partial._heads and film.key not in partial._granted


def test_the_stages_line_names_what_sized_the_opening(film, clock):
    from app import watch

    state = types.SimpleNamespace(qbit=None, settings=None)
    gate = partial.gate_for(state)
    gate.openings[film.info_hash] = {"head": 8 * MIB, "index": True, "need": 4_000_000, "gap": None, "grew": 0.0,
                                     "why": "rule", "verified": 4 * MIB}
    entry: dict = {}
    watch._note_opening(state, {"hash": film.info_hash, "stream": {"ready": True}, "progress": 0.1,
                                "size": 128 * MIB}, entry, 3.0)
    assert (entry["need_why"], entry["verified_mbps"], entry["head_s"]) == ("rule", 4.19, 3.0)
    gate.openings[film.info_hash] |= {"why": "cache", "verified": None}
    entry = {}
    watch._note_opening(state, {"hash": film.info_hash, "stream": {"ready": False}, "progress": 0.1,
                                "size": 128 * MIB}, entry, 3.0)
    assert (entry["need_why"], entry["verified_mbps"]) == ("cache", None)


@pytest.mark.parametrize("video", [{"codec_type": "video", "codec_name": "hevc", "pix_fmt": "yuv420p10le"},
                                   {"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p"}])
def test_a_copied_picture_whose_first_segment_is_unread_keeps_the_full_cache(film, clock, video):
    # Phone check: a copied picture cuts its first HLS segment at a keyframe; when that end can't be read (here a
    # transport stream, or HEVC) an 8 s head may hold no whole segment, so the rule stays out.
    transcode._partial_raw[film.key]["streams"] = [video]
    partial.readiness(film, _have(0), full_cache=True)
    clock.now += 2.0
    found = partial.readiness(film, _have(8), full_cache=True)
    assert found["need_why"] == "cache" and found["need_bytes"] == 24 * MIB and not found["ready"]


def test_a_copied_h264_matroska_starts_on_its_read_first_segment(tmp_path, clock, monkeypatch):
    """#870 review, nit 5: the firing case on a copied picture. An H.264 MKV whose first segment end is read (the
    keyframe 2.2 s in, ~11 MiB) gets the rule with that segment as its need, not 8 s of the film and not 24 MiB."""
    from tests.test_mkv_playlist_opening import _mkv

    monkeypatch.setattr(transcode, "_partial_raw", transcode.OrderedDict())
    pf = _mkv(tmp_path / "copied.mkv")
    transcode._partial_raw[pf.key] = {"format": {"duration": "3600", "bit_rate": "4000000"},
                                      "streams": [{"codec_type": "video", "codec_name": "h264",
                                                   "pix_fmt": "yuv420p"}]}
    assert transcode.plan(transcode._partial_raw[pf.key], "", hevc=True)["copy_video"]
    total = -(-pf.size // MIB)
    partial.readiness(pf, _have(0, total), full_cache=True)
    clock.now += 2.0
    found = partial.readiness(pf, _have(10, total), full_cache=True)
    floor = partial.first_segment_bytes(pf, _have(10, total))
    assert 10 * MIB < floor <= 11 * MIB < pf.size < 24 * MIB
    assert found["need_why"] == "rule" and found["need_bytes"] == floor and not found["ready"]
    clock.now += 1.0
    assert partial.readiness(pf, _have(11, total), full_cache=True)["ready"]


@pytest.mark.parametrize("inner", ["byte_rate", "plan"])
def test_an_error_inside_a_helper_of_the_rule_falls_back_too(film, clock, monkeypatch, inner):
    """#870 review, nit 6: a raise from a call the rule makes (not only from the rule itself) gives today's need.
    Called on ``full_cache_need``, the guarded entry: the opening share also reads ``byte_rate``, outside the rule."""
    partial.readiness(film, _have(0), full_cache=True)
    clock.now += 2.0

    def broken(*_a, **_k):
        raise ValueError("synthetic")

    monkeypatch.setattr(transcode if inner == "plan" else partial, inner, broken)
    monkeypatch.setattr(partial, "_rule_failed", True)
    assert partial.full_cache_need(film, _have(8), 8 * MIB) == (24 * MIB, {"need_why": "error", "verified_bps": None})


def test_an_unprobed_file_keeps_the_full_cache(film, clock):
    transcode._partial_raw.clear()
    partial.readiness(film, _have(0), full_cache=True)
    clock.now += 2.0
    assert partial.readiness(film, _have(8), full_cache=True)["need_why"] == "cache"


def test_the_off_switch_sizes_every_opening_as_before(film, clock, monkeypatch):
    # CLEARSTREAM_HEAD_RULE=0: the same head that fires the rule above keeps today's 24 MiB, and the rule keeps no state.
    monkeypatch.setenv(partial.HEAD_RULE_ENV, "0")
    partial.readiness(film, _have(0), full_cache=True)
    clock.now += 2.0
    found = partial.readiness(film, _have(8), full_cache=True)
    assert found["need_why"] == "off" and found["need_bytes"] == 24 * MIB and not found["ready"]
    assert not partial._heads and not partial._granted
    # Switched back on, the rule starts measuring afresh: its first look has no rate yet, so it keeps the full cache.
    monkeypatch.setenv(partial.HEAD_RULE_ENV, "1")
    clock.now += 2.0
    assert partial.readiness(film, _have(8), full_cache=True)["need_why"] == "cache"


def test_an_error_in_the_rule_falls_back_to_the_full_cache_and_logs_once(film, clock, monkeypatch, caplog):
    def broken(*_a, **_k):
        raise ZeroDivisionError("synthetic")

    monkeypatch.setattr(partial, "_verified_need", broken)
    monkeypatch.setattr(partial, "_rule_failed", False)
    with caplog.at_level("ERROR", logger=partial.log.name):
        for _ in range(3):
            clock.now += 1.0
            found = partial.readiness(film, _have(8), full_cache=True)
            assert found["need_why"] == "error" and found["need_bytes"] == 24 * MIB and not found["ready"]
    assert [r.message for r in caplog.records] == ["Riptide 25 head rule failed; full startup cache used"]
