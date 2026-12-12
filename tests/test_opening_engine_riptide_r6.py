"""Day 30 Riptide round 6 (docs/OPENING-ENGINE.md "Day 30: Riptide round 6"): an adopted warm is a Play copy
(sequential behind its deadlines), deadline pieces go back to the top priority after a file-priority change, and the
held opening piece is logged once. The real engine (libtorrent 2.0.11) on a loopback swarm (tests/engine_swarm.py);
the log line's parts are pure (opening_engine/held.py) and tested without libtorrent."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import pytest

from opening_engine import held
from tests.engine_swarm import HAVE_LIBTORRENT, KiB, MiB, Running, Seeder, make, needs_libtorrent, until

PIECE = 64 * KiB
STRADDLE = PIECE // 2  # the episode starts half a piece into its first piece, shared with the episode before it
SIZES = [2 * MiB + STRADDLE, 16 * MiB + 1234, 2 * MiB]  # a pack of three: the press's episode is file 1
TOP = 7


# --- the log line's parts (pure) ---


def test_a_held_piece_is_due_once_after_ten_seconds_of_downloading():
    hold = held.Held()
    assert not hold.note(12, True, 100.0)
    assert not hold.note(12, True, 109.9), "before HELD_LOG_S"
    assert hold.note(12, True, 110.0)
    assert not hold.note(12, True, 130.0), "once per piece"
    assert not hold.note(13, True, 131.0) and not hold.note(13, True, 140.9)  # a new first missing piece: a new clock
    assert hold.note(13, True, 141.0)


def test_a_held_piece_is_not_due_while_the_copy_downloads_nothing_or_once_the_opening_is_in():
    hold = held.Held()
    hold.note(5, False, 0.0)
    assert not hold.note(5, False, 30.0), "a stalled copy: the swarm, not a held piece"
    assert hold.note(5, True, 31.0), "the clock ran meanwhile: due as soon as the copy moves"
    assert not held.Held().note(None, True, 0.0)
    gone = held.Held()
    gone.note(7, True, 0.0)
    assert not gone.note(None, True, 20.0)


def test_the_first_missing_piece_is_the_lowest_of_the_opening_not_the_first_in_deadline_order():
    order = [99, 100, 3, 4, 5]  # plan.opening: the index (tail) first, then the head
    have = [False] * 101
    assert held.first_missing(order, have) == 3
    for p in (3, 4, 5):
        have[p] = True
    assert held.first_missing(order, have) == 99
    assert held.first_missing(order, [True] * 101) is None


def _queue() -> list[dict]:
    """``get_download_queue()``'s shape in libtorrent 2.0.11's binding (only the keys read)."""
    slow, fast = ("203.0.113.9", 6881), ("198.51.100.4", 51413)
    return [{"piece_index": 40, "blocks": [{"state": 3, "peer": fast}]},
            {"piece_index": 12, "blocks": [{"state": 3, "peer": fast}, {"state": 1, "peer": slow},
                                           {"state": 1, "peer": slow}, {"state": 2, "peer": fast},
                                           {"state": 0, "peer": ("", 0)}]}]


def test_the_blocks_are_counted_by_state_and_only_requested_ones_name_their_holder():
    counts, holders = held.blocks(_queue(), 12)
    assert counts == {"none": 1, "requested": 2, "writing": 1, "finished": 1}
    assert holders == {("203.0.113.9", 6881)}
    assert held.blocks(_queue(), 13) == (None, set()), "no block in flight yet"


def test_the_line_has_numbers_and_a_hash_prefix_never_an_address_or_the_whole_hash():
    # pragma: allowlist nextline secret
    key = "0d1e2f3a4b5c6d7e8f9011223344556677889900"
    counts, holders = held.blocks(_queue(), 12)
    peers = [(("203.0.113.9", 6881), 24_576), (("198.51.100.4", 51413), 4_194_304)]
    text = held.line(key, piece=12, file=1, offset=2 * MiB + STRADDLE, piece_length=PIECE, held_s=21.34, priority=4,
                     overdue_s=19.5, counts=counts, holder_kbps=held.rates(holders, peers), copy_bps=6_100_000,
                     peers=2, sequential=False, adopted_warm=True)
    assert text == ("held opening piece 0d1e2f3a: piece=12 file=1 offset_mod=32768 piece_length=65536 held_s=21.3 "
                    "priority=4 deadline=overdue:19.5s blocks=none:1,requested:2,writing:1,finished:1 "
                    "holders_kBps=[24] copy_kBps=6100 peers=2 sequential=false adopted_warm=true")
    assert key not in text and "203.0.113" not in text and "6881" not in text
    no_deadline = held.line(key, piece=3, file=0, offset=0, piece_length=PIECE, held_s=10, priority=7, overdue_s=None,
                            counts=None, holder_kbps=[], copy_bps=0, peers=0, sequential=True, adopted_warm=False)
    assert "offset_mod=0 " in no_deadline and "deadline=none" in no_deadline and "blocks=not-started" in no_deadline


# --- the real engine ---


def _have(run: Running, key: str) -> list[bool]:
    try:
        return [s == 2 for s in run.engine.piece_states(key)]
    except KeyError:
        return []


def _pack(tmp: Path, name: str = "Loopback.Pack.S01"):
    return make(tmp / "seeds", name, SIZES, piece=PIECE)


def _episode(made) -> tuple[int, int, int]:
    """file 1's first and last piece, and its offset."""
    offset = SIZES[0]
    return offset // PIECE, (offset + SIZES[1] - 1) // PIECE, offset


def _focus(e, key: str, need: int = MiB) -> None:
    # bitrate 1 KiB/s: the window past the opening is under one piece, so what comes after the opening is the
    # picker's order alone, not deadlines
    e.focus(key, {"hash": key, "file": 1, "index": [], "need": need, "position": 0, "bitrate": 1024,
                  "playing": False})


def _warm(e, run: Running, made, magnet: bool) -> str:
    from opening_engine import lease

    return e.add(torrent=None if magnet else made.torrent, magnet=made.magnet() if magnet else None,
                 save_path=str(run.downloads / ".cs-warm" / "m1"), category="", play=False,
                 warming=lease.ask("120", str(MiB), time.monotonic(), "pick"))


def _sequential(e, key: str) -> bool:
    import libtorrent as lt

    return bool(e.entry(key).handle.status().flags & lt.torrent_flags.sequential_download)


@needs_libtorrent
@pytest.mark.parametrize("magnet", [False, True], ids=["focused-then-adopted", "adopted-before-its-metadata"])
def test_an_adopted_warm_fills_its_episode_in_order_behind_the_opening(tmp_path, magnet):
    """Round 5's re-measure: 33 of 34 first copies were adopted warms, added with play false and never made
    sequential at the adopt, so behind the opening's deadlines libtorrent fetched the episode by rarest-first. Now the
    adopt makes it a Play copy: with one seed and no deadline past the opening, the episode comes in order (the
    longest buffer for playback), and the copy stays a Play copy over a restart (meta "play"). Two ways in: a warm
    whose episode the app named before the press, and (every press of round 5) a magnet warm adopted before its
    metadata, its episode selected afterwards as the app's select does."""
    made = _pack(tmp_path)
    run = Running(tmp_path / "engine", None)
    seeder = None
    try:
        e = run.engine
        key = _warm(e, run, made, magnet)
        if not magnet:
            _focus(e, key)  # names the pick warm's file (its opening shaped)
        e.adopt_warm(key, str(run.downloads))
        seeder = Seeder(tmp_path / "seeds", made, rate=2 * MiB)
        run.connected(key, seeder)
        until(lambda: e.files(key), 30, what="the metadata")
        if magnet:
            e.set_file_priority(key, [0, 2], 0)  # the app's select: the episode only
            _focus(e, key)
        first, last, _offset = _episode(made)
        tail = {last - 1, last}  # the engine's tail guess, fetched with the opening
        body = [p for p in range(first, last + 1) if p not in tail]

        def landed() -> list[int]:
            have = _have(run, key)
            return [p for p in body if have and have[p]]

        until(lambda: len(landed()) >= len(body) * 0.4, 90, what="40 % of the episode")
        got = set(landed())
        prefix = next((i for i, p in enumerate(body) if p not in got), len(body))
        assert prefix >= 0.75 * len(got), (f"the episode came out of order: {len(got)} pieces in, only the first "
                                           f"{prefix} contiguous (rarest-first, not Play's order)")
        assert _sequential(e, key) and e.entry(key).play
        meta = json.loads((run.state / "meta" / f"{key}.json").read_text())
        assert meta["play"] is True, "a restart would bring it back as a non-Play copy"
    finally:
        run.close()
        if seeder is not None:
            seeder.close()


@needs_libtorrent
def test_a_warm_never_adopted_stays_out_of_plays_order(tmp_path):
    """Guard: only the adopt makes a warm a Play copy. A warm the press never takes (most of them: one per member's
    open sheet) stays non-sequential with play false, so it never fetches past its opening in order."""
    made = _pack(tmp_path)
    run = Running(tmp_path / "engine", None)
    try:
        e = run.engine
        key = _warm(e, run, made, magnet=False)
        _focus(e, key)
        until(lambda: e.entry(key).warm.shaped, 10, what="the warm shaped")
        assert not _sequential(e, key)
        assert not e.entry(key).play
    finally:
        run.close()


@needs_libtorrent
@pytest.mark.parametrize("change", ["select", "adopt"])
def test_the_opening_is_back_at_the_top_priority_after_a_file_priority_change(tmp_path, change):
    """libtorrent applies a file priority on its disk thread, then sets every piece's priority from the files again:
    a deadline piece set before that drops from 7 to 4 (the rig saw it in 2-5 of 8 pack runs), and the engine sends a
    deadline only once. Now the tick raises a missing deadline piece back to 7. ``select``: a Play add whose episode
    is selected after its focus (the app's order can't promise which lands first); ``adopt``: a pick warm focused,
    then adopted (``adopt_warm``'s own ``prioritize_files``). No peer: nothing arrives, the pieces stay missing."""
    made = _pack(tmp_path)
    run = Running(tmp_path / "engine", None)
    try:
        e = run.engine
        if change == "select":
            key = e.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
            _focus(e, key)
            e.set_file_priority(key, [0, 2], 0)
        else:
            key = _warm(e, run, made, magnet=False)
            _focus(e, key)
            e.adopt_warm(key, str(run.downloads))
        first, _last, _offset = _episode(made)
        opening = list(range(first, (SIZES[0] + MiB - 1) // PIECE + 1))
        h = e.entry(key).handle
        time.sleep(1.5)  # the disk thread's file priorities applied, and two ticks since
        until(lambda: e.entry(key).deadlines.set, 15, what="the deadlines")
        prios = until(lambda: (got := [h.piece_priority(p) for p in opening]) and set(got) == {TOP} and got, 15,
                      what=f"the opening at {TOP}: {[h.piece_priority(p) for p in opening]}")
        assert prios[0] == TOP, "the episode's first piece (shared with the episode before it) at the top too"
        assert h.piece_priority(first - 2) == 0, "the unselected episode before it stays unwanted"
    finally:
        run.close()


@needs_libtorrent
def test_a_held_opening_piece_is_logged_once_with_numbers_only(tmp_path, monkeypatch, caplog):
    """Round 5 could not say why a pack episode's first piece stayed missing 21-45 s: the engine's log had no piece
    line. Now one line per held piece (here after 1 s, not 10: a 16 KiB/s seed holds each 64 KiB piece 4 s), with the
    file's offset in its first piece, the priority, the deadline, the blocks and the holders' rates; the hash prefix,
    never the name, the whole hash or a peer's address."""
    monkeypatch.setattr(held, "HELD_LOG_S", 1.0)
    caplog.set_level(logging.INFO, logger="opening_engine")
    made = _pack(tmp_path, "Private.Family.Pack.S01")
    run = Running(tmp_path / "engine", None)
    seeder = None
    try:
        e = run.engine
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
        e.set_file_priority(key, [0, 2], 0)
        _focus(e, key, need=3 * PIECE)
        seeder = Seeder(tmp_path / "seeds", made, rate=16 * KiB)
        run.connected(key, seeder)

        def lines() -> list[str]:
            return [r.getMessage() for r in caplog.records if r.getMessage().startswith("held opening piece")]

        until(lines, 30, what="a held opening piece logged")
        time.sleep(2.0)  # more ticks with the same piece held
        found = lines()
        pieces = [line.split(" piece=")[1].split()[0] for line in found]
        assert len(pieces) == len(set(pieces)), f"a piece logged twice: {found}"
        first = found[0]
        assert first.startswith(f"held opening piece {key[:8]}: ") and key not in first
        assert f" offset_mod={STRADDLE} piece_length={PIECE} " in first and " file=1 " in first
        assert " sequential=true adopted_warm=false" in first and " deadline=" in first and " blocks=" in first
        assert "Family" not in first and "127.0.0.1" not in first and f":{seeder.port}" not in first.split("peers=")[0]
    finally:
        run.close()
        if seeder is not None:
            seeder.close()


@pytest.mark.skipif(not HAVE_LIBTORRENT, reason="needs libtorrent")
def test_the_kit_connects_every_loopback_seeder(tmp_path):
    """Guard for the kit (tests/engine_swarm.py): two seeders on 127.0.0.1 are both the copy's peers. Before, the
    engine's session took one connection per IP, and a two-seeder swarm was quietly one peer."""
    made = _pack(tmp_path)
    run = Running(tmp_path / "engine", None)
    seeders = []
    try:
        key = run.engine.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
        seeders = [Seeder(tmp_path / "seeds", made, rate=64 * KiB) for _ in range(2)]
        run.connected(key, *seeders)
    finally:
        run.close()
        for s in seeders:
            s.close()


@needs_libtorrent
def test_the_kit_s_download_timeout_message_says_what_the_copy_looked_like(tmp_path):
    """Guard for the kit (``engine_swarm.copy_facts``, the contract's ``finish``; KNOWN-FLAKES.md, CI 4125): the
    message only runs when a test already failed, so a broken helper would hide the evidence it was added for."""
    from tests.engine_swarm import copy_facts

    made = _pack(tmp_path)
    run = Running(tmp_path / "engine", None)
    try:
        key = run.engine.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
        text = copy_facts(run.engine, key)
        assert "no copy facts" not in text, text
        for part in ("'missing': ", "'peers': 0", "'sequential_download': True", "'adopted': False", "kill_up"):
            assert part in text, (part, text)
        assert copy_facts(run.engine, "ab" * 20).startswith("(no copy)")
    finally:
        run.close()
