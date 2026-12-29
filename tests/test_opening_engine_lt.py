"""The real opening engine (libtorrent 2.0.11) on a loopback swarm (tests/engine_swarm.py; docs/OPENING-ENGINE.md
"Testing the engine"): downloads, the curated trackers, the deadlines, a restart's adopt and the hand-over, end to end.
qBittorrent here is a recording stand-in of the few calls the hand-over makes (``Qbit``); the hand-over against a
real qBittorrent 5.1 is the Jetson's ``prototypes/opening-engine/skeleton.sh``."""

from __future__ import annotations

import json
import struct
import time
from pathlib import Path
from typing import Any

import pytest

from tests.engine_swarm import KiB, MiB, Running, Seeder, Tracker, copy_facts, make, needs_libtorrent, swarm, until
from tests.same_bytes import same_bytes

pytestmark = needs_libtorrent


def _have(run: Running, key: str) -> list[bool]:
    try:
        return [s == 2 for s in run.engine.piece_states(key)]
    except KeyError:
        return []


def _done(run: Running, key: str) -> bool:
    have = _have(run, key)
    return bool(have) and all(have)


class Qbit:
    """The hand-over's qBittorrent calls (``opening_engine.handover.Qbit``'s signatures), recorded. ``rows`` is what
    ``torrents/info`` answers; an add lists the torrent as the add's fields say (skip_checking: seeding at once)."""

    def __init__(self) -> None:
        from opening_engine import handover

        self.rows: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.added: list[bytes] = []
        self.handover = handover

    def login(self) -> None:
        self.calls.append(("login", {}))

    def info(self, key: str) -> dict[str, Any] | None:
        row = self.rows.get(key)
        if row and row["state"] == "checkingDL":
            row["state"] = "stoppedDL"
        return row

    def add(self, torrent: bytes, fields: dict[str, str]) -> None:
        self.calls.append(("add", fields))
        self.added.append(torrent)
        key = self.handover.info_hash(torrent[torrent.index(b"4:info") + 6:-1])
        self.rows[key] = {"state": "stalledUP" if fields["skip_checking"] == "true" else "stoppedDL",
                          "progress": 1.0 if fields["skip_checking"] == "true" else 0.0}

    def form(self, path: str, fields: dict[str, str]) -> bytes:
        self.calls.append((path, fields))
        key = fields.get("hashes") or fields.get("hash") or ""
        if path.endswith("recheck") and key in self.rows:
            self.rows[key]["state"] = "checkingDL"
        elif path.endswith("start") and key in self.rows:
            self.rows[key].update(state="stalledUP", progress=1.0)
        return b""


# --- downloads and trackers ---


def test_a_play_magnet_downloads_through_the_curated_tracker_and_keeps_its_torrent(tmp_path):
    """A tracker-less magnet (Bitmagnet's) finds the seeder only through the curated list, and the engine keeps the
    .torrent from the metadata for a later hand-over or adopt (before the fix, libtorrent 2.0's dict-shaped
    ``trackers()`` broke that write on every magnet)."""
    with swarm(tmp_path, [3 * MiB]) as (run, made, _seeder, tracker):
        key = run.engine.add(torrent=None, magnet=made.magnet(), save_path="", category="clearstream", play=True)
        assert key == made.key
        until(lambda: _done(run, key), 60, what="the film downloaded")
        same_bytes(run.downloads / made.name, made.files[0], within=5.0)
        saved = run.state / "torrents" / f"{key}.torrent"
        until(saved.exists, 10, what="the .torrent kept from the metadata")
        assert run.engine.metainfo(key) == saved.read_bytes()
        assert tracker.heard(key, run)


def test_a_torrent_file_gets_the_curated_trackers_and_a_private_one_never_does(tmp_path):
    tracker, seeds = Tracker(), tmp_path / "seeds"
    public = make(seeds, "Public.Film.mkv", [512 * KiB])
    private = make(seeds, "Private.Film.mkv", [512 * KiB], private=True, seed=2)
    seeder = Seeder(seeds, public, private, announce=[tracker.url])  # the private one too: a peer is there to find
    run = Running(tmp_path / "engine", tracker)
    try:
        for m in (public, private):
            run.engine.add(torrent=m.torrent, magnet=None, save_path="", category="clearstream", play=True)
        until(lambda: _done(run, public.key), 60, what="the public film downloaded via the curated tracker")
        time.sleep(2.0)  # the private one had as long to announce: it may only go to its own trackers (none)
        assert tracker.heard(public.key, run) and not tracker.heard(private.key, run)
        assert not any(_have(run, private.key))
        trackers = {t["url"] for t in run.engine.entry(private.key).handle.trackers()}
        assert trackers == set()
    finally:
        run.close()
        seeder.close()
        tracker.close()


def test_a_magnet_naming_trackers_gets_the_curated_ones_only_after_its_metadata_says_public(tmp_path):
    """Its own tracker may be a private tracker's: the info hash reaches the curated list only once the metadata says
    the torrent isn't private, and a private one's never does."""
    own, curated, seeds = Tracker(), Tracker(), tmp_path / "seeds"
    public = make(seeds, "Named.Public.mkv", [512 * KiB], trackers=[own.url])
    private = make(seeds, "Named.Private.mkv", [512 * KiB], trackers=[own.url], private=True, seed=3)
    seeder = Seeder(seeds, public, private)
    for h in seeder.handles:
        h.force_reannounce()
    run = Running(tmp_path / "engine", curated)
    try:
        for m in (public, private):
            run.engine.add(torrent=None, magnet=m.magnet([own.url]), save_path="", category="", play=True)
        entry = run.engine.entry(public.key)
        assert entry.trackers_pending and not curated.heard(public.key, run)
        until(lambda: _done(run, public.key), 60, what="the public film via its own tracker")
        until(lambda: curated.heard(public.key, run), 20, what="the public one announced to the curated list")
        # The private one's metadata never comes (libtorrent serves no private torrent's metadata to a magnet), and
        # all that wait its info hash went to its own tracker only.
        until(lambda: own.heard(private.key, run), 20, what="the private magnet announced to its own tracker")
        assert not curated.heard(private.key, run) and run.engine.entry(private.key).trackers_pending
        meta = json.loads((run.state / "meta" / f"{public.key}.json").read_text())
        assert meta["trackers_pending"] is False
    finally:
        run.close()
        seeder.close()
        own.close()
        curated.close()


def test_a_magnet_naming_only_curated_trackers_gets_the_rest_at_once(tmp_path):
    """The app's add puts its PUBLIC_TRACKERS (the curated list) on a tracker-less magnet: that is no private
    tracker's, so the rest of the list goes on at once (in the kit, the swarm's tracker; day 27, a Get & play found
    nobody for 21 s while the list waited for metadata only the swarm could give)."""
    curated, other = Tracker(), Tracker()
    seeds = tmp_path / "seeds"
    made = make(seeds, "Curated.Named.mkv", [512 * KiB])
    seeder = Seeder(seeds, made, announce=[curated.url])
    from opening_engine.engine import Config

    run = Running(tmp_path / "engine", curated)
    run.engine.cfg = Config(**{**run.engine.cfg.__dict__, "trackers": [other.url, curated.url]})
    try:
        key = run.engine.add(torrent=None, magnet=made.magnet([other.url]), save_path="", category="", play=True)
        assert not run.engine.entry(key).trackers_pending
        until(lambda: _done(run, key), 60, what="the film via the curated tracker the magnet didn't name")
    finally:
        run.close()
        seeder.close()
        curated.close()
        other.close()


def test_the_announce_port_is_the_forwarded_one_when_set(tmp_path):
    from opening_engine.engine import Config, Engine

    engine = Engine(Config(downloads=str(tmp_path), state=tmp_path / "s", torrent_interface="lo", torrent_port=0,
                           dht=False, announce_port=51413))
    try:
        assert engine.ses.get_settings()["announce_port"] == 51413
    finally:
        engine.close()
    engine = Engine(Config(downloads=str(tmp_path), state=tmp_path / "s2", torrent_interface="lo", torrent_port=0,
                           dht=False))
    try:
        assert engine.ses.get_settings()["announce_port"] == 0  # libtorrent's: the listen port itself
    finally:
        engine.close()


# --- deadlines ---


def test_a_play_adds_opening_and_index_come_before_the_middle(tmp_path):
    """On metadata the engine gives the largest file's head and its last pieces deadlines by itself (no focus from the
    app yet): the index at the end is in while the middle of the film is not. (24 MiB: since round 4 the guess is the
    last 8 MiB, so an 8 MiB film would be all "index".)"""
    with swarm(tmp_path, [24 * MiB], rate=2 * MiB, piece=32 * KiB) as (run, made, _s, _t):
        key = run.engine.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
        have = until(lambda: (h := _have(run, key)) and h[-1] and h[-2] and h, 60, what="the index pieces")
        middle = have[len(have) // 2: len(have) // 2 + 16]
        assert not all(middle), "the index came only once the middle was in: no deadline at work"
        assert run.engine.infos({key}, None)[0]["deadlines"] >= 0


@pytest.mark.parametrize("rebind", [False, True])
def test_two_members_on_two_episodes_of_one_pack_both_keep_deadlines_and_neither_is_starved(tmp_path, rebind):
    """Round 2 (one window per file). A pack of three episodes, Play's sequential order behind the deadlines; member
    A waits on E2 and member B on E3, their calls interleaved as A's poll and B's are. Before, each focus naming
    the other file cleared every deadline, so whichever spoke last held them all. Now both windows stay, and both
    openings are in before E1 (first in the sequential order) is whole.

    Day 29 round 10 (CI 3615, parallel run on arm64: "both openings waited for E1", passed alone): the test read the
    pieces once a second and the seeder was there before the first focus. Under load, the poll that saw both openings
    came seconds late, E1 whole by then; and libtorrent had queued E1's blocks before a late focus. Now the seeder
    joins after both focuses, and the order libtorrent finished the pieces in (its piece alerts) decides, not when the
    test looked. "Neither starved": each opening is whole before E1 is.

    Day 29 follow-up (CI 3986, both attempts: "an opening never came: 0 pieces in", passed alone): the test's own
    race. ``Running`` returns once ``kill.up`` is true, but the kill switch sets it before the tick applies its
    "rebind", which sets the engine's settings again (``_settings``) and with them the engine's own alert mask. On
    a loaded runner the test's piece-alert mask could come first and be undone, and then no piece alert ever came,
    whatever was downloaded. Now the mask is part of ``_settings``, so a rebind keeps it. ``rebind=True`` applies
    the kill switch's rebind after the mask, as the race did. (The "unreachable" lines in that log are the engine's
    ``::1`` listen socket, which can't reach a v4 tracker: one per announce, in every run.) The engine also dials
    the seeder itself once it joins: finding peers isn't what this test is about.

    Day 28 (#1262's CI 6857, parallel run, passed alone in 11 s): "an opening never came: 22 pieces in" after 60 s.
    Both files' missing pieces held their deadlines every second, so neither member was starved. The copy's only
    peer stopped sending after 22 pieces; the same run's other swarm tests took 10-21 s. The test doesn't dial again:
    the engine gets a lone seed back by itself after a drop (data again 17 s after a 1 s cut, probed in the CI
    image), and a seed that stays connected but sends nothing is never dropped, so a dial would change nothing. Now
    a timeout says each opening's pieces and ``copy_facts`` (its peers and rates), so a next red tells the two apart."""
    import libtorrent as lt

    ep = 3 * MiB
    piece = 64 * KiB
    tracker = Tracker()
    seeds = tmp_path / "seeds"
    made = make(seeds, "Pack.S01", [ep, ep, ep], piece=piece)
    run = Running(tmp_path / "engine", tracker)
    seeder = None
    try:
        e = run.engine
        finished: list[int] = []  # piece indices in the order libtorrent finished them
        real_alert = e._alert

        def alert(a: Any) -> None:
            if isinstance(a, lt.piece_finished_alert):
                finished.append(int(a.piece_index))
            real_alert(a)

        e._alert = alert
        engine_settings = e._settings

        def settings() -> dict[str, Any]:  # (any later rebind keeps the piece alerts)
            out = engine_settings()
            return {**out, "alert_mask": out["alert_mask"] | lt.alert_category.piece_progress}

        e._settings = settings
        e.ses.apply_settings(e._settings())
        if rebind:  # the kill switch's rebind, landing after the mask (``_tick``'s "rebind")
            e.ses.apply_settings({"listen_interfaces": "", "outgoing_interfaces": ""})
            e.ses.apply_settings(e._settings())
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
        need = MiB
        span = {f: (f * ep // piece, (f * ep + need) // piece) for f in (1, 2)}  # each opening's pieces

        def ask(file: int) -> None:
            e.focus(key, {"hash": key, "file": file, "index": [[ep - piece, ep]], "need": need, "position": 0,
                          "bitrate": 256 * KiB, "playing": False})

        ask(1)
        ask(2)
        seeder = Seeder(seeds, made, rate=MiB, announce=[tracker.url])  # (after both focuses: nothing queued before)
        e.entry(key).handle.connect_peer(("127.0.0.1", seeder.port))  # (never dialled before: at once)

        def opened() -> bool:
            got = set(finished)
            return all(set(range(a, b)) <= got for a, b in span.values())

        deadline = time.monotonic() + 60
        while not opened() and time.monotonic() < deadline:
            ask(1)
            ask(2)
            have = _have(run, key)
            dead = set(e.entry(key).deadlines.set)
            for f, (a, b) in span.items():  # both files' missing opening pieces hold deadlines, not just the last
                missing = {p for p in range(a, b) if have and not have[p]}
                assert missing <= dead, f"E{f + 1}'s opening lost its deadlines: {sorted(missing - dead)[:5]}"
            time.sleep(1)  # Play's wait asks every second or two (the timing ratchet: no sub-second sleeps)
        got = set(finished)
        each = {f"E{f + 1}": len(set(range(a, b)) & got) for f, (a, b) in span.items()}
        assert opened(), f"an opening never came: {len(finished)} pieces in, openings {each}; {copy_facts(e, key)}"
        e1 = set(range(ep // piece))
        for f, (a, b) in span.items():
            whole_at = max(finished.index(p) for p in range(a, b))
            assert not e1 <= set(finished[:whole_at]), f"E{f + 1}'s opening waited for E1: the windows weren't kept"
    finally:
        run.close()
        if seeder is not None:
            seeder.close()
        tracker.close()


def test_an_mp4_moov_starting_3_pieces_before_the_end_is_fetched_before_the_middle(tmp_path):
    """Round 4 (the re-measure's press 15, never ready): the app sends ``index: []`` until it can read the moov's
    header, and the engine guessed only the last 2 pieces. Its moov started in the 4th piece from the end, which no
    deadline asked for: it came last, in Play's sequential order. Now the app sends the tail past mdat
    (``partial.moov_hint``, merge desk review: the engine's own guess stays 2 pieces): the moov's first piece arrives
    while the middle of the film hasn't. (64 MiB: past the 60 s window after the opening,
    which in a smaller file would reach the moov anyway.)"""
    piece = 256 * KiB
    with swarm(tmp_path, [64 * MiB], rate=4 * MiB, piece=piece, name="Late.Moov.mp4") as (run, made, _s, _t):
        e = run.engine
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
        until(lambda: e.files(key), 30, what="the metadata")
        n = made.num_pieces
        size = 64 * MiB
        # what the app's focus_ranges sends for it: the tail from mdat's end (the last 4 pieces here)
        e.focus(key, {"hash": key, "file": 0, "index": [[size - 4 * piece, size]], "need": MiB, "position": 0,
                      "playing": False})
        moov_first = n - 4  # the 4th piece from the end
        have = until(lambda: (h := _have(run, key)) and h[moov_first] and h, 60, what="the moov's first piece")
        middle = have[n // 2 - 8: n // 2 + 8]
        assert not all(middle), "the moov's first piece came only after the middle: no deadline asked for it"


def test_an_mp4_moov_past_the_tail_guess_is_found_from_the_mdat_header_with_no_index_from_the_app(tmp_path):
    """Owner bug #168 (Dec 25): no index came from the app (``index: None``), the engine guessed 2 pieces, and the
    6.3 MB moov started before them: the TV waited 60 s. Now the engine reads the mdat's header once the first piece
    is proved and asks for the moov from its real start: its first piece arrives while the middle hasn't."""
    piece, size = 256 * KiB, 64 * MiB
    moov = 4 * piece + 1000  # starts in the 5th piece from the end; the guess is the last 2
    ftyp = struct.pack(">I4s4sI16s", 32, b"ftyp", b"isom", 0x200, b"isomiso2avc1mp41")
    patch = {0: ftyp + struct.pack(">I4s", size - 32 - moov, b"mdat"), size - moov: struct.pack(">I4s", moov, b"moov")}
    with swarm(tmp_path, [size], rate=4 * MiB, piece=piece, name="End.Moov.mp4", patch=patch) as (run, made, _s, _t):
        e = run.engine
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
        n = made.num_pieces
        moov_first = (size - moov) // piece
        assert moov_first == n - 5
        have = until(lambda: (h := _have(run, key)) and h[moov_first] and h, 60, what="the moov's first piece")
        middle = have[n // 2 - 8: n // 2 + 8]
        assert not all(middle), "the moov's first piece came only after the middle: the mdat's header was not read"


def test_an_mdat_size_that_lies_goes_back_to_the_tail_guess_and_the_opening_still_comes(tmp_path):
    """Lead review of #168: a header that lies must never stall a press or fetch the whole file first. The mdat's size
    names an end 5 pieces from the file's end, but no box starts there. The engine asks for that tail, reads the
    bytes once they're proved, finds no box, and goes back to today's 2-piece guess: the guess and the opening arrive
    while the middle hasn't."""
    piece, size = 256 * KiB, 64 * MiB
    lie = size - 4 * piece - 1000
    ftyp = struct.pack(">I4s4sI16s", 32, b"ftyp", b"isom", 0x200, b"isomiso2avc1mp41")
    patch = {0: ftyp + struct.pack(">I4s", lie - 32, b"mdat"), lie: b"\x00\xff\x01\xfe" * 4}
    with swarm(tmp_path, [size], rate=4 * MiB, piece=piece, name="Lying.Mdat.mp4", patch=patch) as (run, made, _s, _t):
        e = run.engine
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
        n = made.num_pieces
        until(lambda: (x := e.entries.get(key)) and 0 in x.located and x.located[0] is None, 60,
              what="the lie found")
        assert e.entries[key].windows[0].index is None, "the lying tail stayed asked for"
        have = until(lambda: (h := _have(run, key)) and h[0] and h[n - 1] and h[n - 2] and h, 60,
                     what="the opening and the tail guess")
        middle = have[n // 2 - 8: n // 2 + 8]
        assert not all(middle), "the whole file came first"


# --- a restart: adopt from the state folder and qBittorrent's row ---


def _half(run: Running, key: str) -> int:
    return until(lambda: (n := sum(_have(run, key))) >= len(_have(run, key)) // 3 and n, 60, what="a third in")


def test_a_restart_resumes_from_resume_data_and_downloads_nothing_twice(tmp_path):
    """Day 28 round 4 (CI 3584, PR #202's run: "not within 20 s: the resumed pieces" on the loaded arm64 runner,
    passed alone): the resumed pieces get a generous 60 s, and what would make a resume really slow, a full re-hash
    of the data (libtorrent's ``checking_files``) instead of trusting the resume data, fails on its own."""
    import libtorrent as lt

    with swarm(tmp_path, [3 * MiB], rate=1 * MiB) as (run, made, _seeder, tracker):
        key = run.engine.add(torrent=made.torrent, magnet=None, save_path="", category="clearstream", play=True)
        _half(run, key)
        run.close()  # SIGTERM's path: resume data for every torrent
        before = sum(_have_from_resume(run.state, key))
        assert before > 0
        again = Running(tmp_path / "engine", tracker, state=run.state)
        try:
            assert key in again.engine.entries
            seen: set[str] = set()

            def resumed() -> bool:
                seen.add(str(again.engine.entry(key).handle.status().state))
                return sum(_have(again, key)) >= before  # none re-verified away

            until(resumed, 60, what=f"the resumed pieces ({before}; states seen {sorted(seen)})")
            assert str(lt.torrent_status.states.checking_files) not in seen, f"re-hashed, not resumed: {seen}"
            until(lambda: _done(again, key), 60, what="the rest downloaded")
            got = again.engine.entry(key).handle.status().total_payload_download
            assert got <= 3 * MiB * (1 - before / made.num_pieces) + 4 * 64 * KiB  # the missing part, a few blocks
            same_bytes(again.downloads / made.name, made.files[0], within=5.0)
        finally:
            again.close()


def _have_from_resume(state: Path, key: str) -> list[bool]:
    from opening_engine import adopt

    pieces = adopt.read_local(state, key).resume.get(b"pieces", b"")
    return [bool(b & 1) for b in pieces]


def test_a_restart_without_resume_data_verifies_the_disk_from_the_torrent(tmp_path):
    """Day 47 (KNOWN-FLAKES.md, CI 5480; again CI 6580): the disk check passed, then "not within 60 s: the rest
    downloaded" in the parallel run. About 4 MiB at 1 MiB/s is some 4 s of work, so the copy had no peer, not a slow
    one: a restarted engine's announces can be "unreachable" with libtorrent backing off for longer than the wait
    (the r7 row, CI 4061). The test is about the disk check, so the restarted copy dials the seeder itself and waits
    for that peer; a timeout says what the copy looked like."""
    with swarm(tmp_path, [6 * MiB], rate=1 * MiB) as (run, made, seeder, tracker):
        key = run.engine.add(torrent=made.torrent, magnet=None, save_path="", category="clearstream", play=True)
        _half(run, key)
        run.close()
        before = sum(_have_from_resume(run.state, key))
        (run.state / "resume" / f"{key}.resume").unlink()  # a crash before the first save
        again = Running(tmp_path / "engine", tracker, state=run.state)
        try:
            until(lambda: sum(_have(again, key)) >= before, 30, what="the pieces on disk verified again")
            again.connected(key, seeder)
            try:
                until(lambda: _done(again, key), 60, what="the rest downloaded")
            except AssertionError as exc:
                raise AssertionError(f"{exc}; {copy_facts(again.engine, key)}") from None
            same_bytes(again.downloads / made.name, made.files[0], within=5.0)
            assert (again.state / "resume" / f"{key}.resume").exists()
        finally:
            again.close()


def test_a_restart_forgets_a_torrent_qbittorrent_holds_complete_and_keeps_its_files(tmp_path):
    q = Qbit()
    with swarm(tmp_path, [1 * MiB]) as (run, made, _seeder, tracker):
        key = run.engine.add(torrent=made.torrent, magnet=None, save_path="", category="clearstream", play=True)
        until(lambda: _done(run, key), 60, what="the film downloaded")
        run.close()
        q.rows[key] = {"state": "stalledUP", "progress": 1.0}  # the hand-over finished, the engine died before it let go
        again = Running(tmp_path / "engine", tracker, state=run.state, qbit=q)
        try:
            assert key not in again.engine.entries
            assert [p.name for sub in ("torrents", "resume", "meta") for p in (again.state / sub).iterdir()] == []
            same_bytes(again.downloads / made.name, made.files[0], within=5.0)
            assert not any(c[0] == "add" for c in q.calls)
        finally:
            again.close()


def test_a_restart_mid_hand_over_finishes_it_in_qbittorrent_and_never_loads_it_beside_qbittorrents(tmp_path):
    q = Qbit()
    with swarm(tmp_path, [1 * MiB]) as (run, made, _seeder, tracker):
        key = run.engine.add(torrent=made.torrent, magnet=None, save_path="", category="clearstream", play=True)
        until(lambda: _done(run, key), 60, what="the film downloaded")
        run.close()
        meta = run.state / "meta" / f"{key}.json"
        meta.write_text(json.dumps({**json.loads(meta.read_text()), "handover": "recheck"}))
        q.rows[key] = {"state": "stoppedDL", "progress": 0.0}  # added stopped; the engine died before the recheck
        again = Running(tmp_path / "engine", tracker, state=run.state, qbit=q)
        try:
            assert key not in again.engine.entries
            until(lambda: not meta.exists(), 20, what="the engine let go once qBittorrent had it")
            assert [c[0].rsplit("/", 1)[-1] for c in q.calls if c[0] != "login"] == ["recheck", "start"]
        finally:
            again.close()


def test_a_removal_while_the_hand_over_releases_is_never_handed_to_qbittorrent(tmp_path, monkeypatch):
    """Round 4 (the desk's review): the member deletes the film just as its hand-over is under way (here: held while
    its Job is made, after release()). Before, remove() saw no Job yet, so the thread went on and qBittorrent took
    the copy the member had removed. Now: no qBittorrent add, the files are gone, and the thread ends quietly."""
    import threading

    crashed: list[str] = []
    monkeypatch.setattr(threading, "excepthook", lambda a: crashed.append(f"{a.exc_type.__name__}: {a.exc_value}"))
    from opening_engine import handover

    q = Qbit()
    held, go = threading.Event(), threading.Event()

    class HeldJob(handover.Job):
        """The thread's Job, held as it is made: after release() and metainfo(), before the thread can attach it.
        (A removal earlier than metainfo() was never handed over before either: metainfo() found no .torrent.)"""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            held.set()
            go.wait(20)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(handover, "Job", HeldJob)
    with swarm(tmp_path, [MiB], qbit=q) as (run, made, _seeder, _tracker):
        e = run.engine
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="clearstream", play=True)
        until(held.is_set, 60, what="the hand-over claimed and released")
        e.remove(key, delete_files=True)  # the member's delete, mid hand-over
        go.set()
        until(lambda: not any(t.name.endswith("(_hand_over)") for t in threading.enumerate()), 15,
              what="the hand-over thread ended")
        assert "add" not in [name for name, _f in q.calls]
        assert not (run.downloads / made.name).exists() and key not in e.entries
        assert [p.name for sub in ("torrents", "resume", "meta") for p in (run.state / sub).iterdir()] == []
        assert crashed == []


def test_a_tunnel_change_keeps_a_torrent_mid_hand_over_paused(tmp_path):
    """Round 4 (the desk's review): a tunnel change re-adds every torrent unpaused (``_readd_all``). One whose
    hand-over has it paused while qBittorrent rechecks the same files would have two clients on one file. It stays
    paused, on its own handle; the others are re-added as before."""
    import libtorrent as lt

    with swarm(tmp_path, [MiB]) as (run, made, _seeder, _tracker):
        e = run.engine
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
        until(lambda: _done(run, key), 60, what="the film downloaded")
        until(lambda: (run.state / "resume" / f"{key}.resume").exists(), 20, what="its resume data")
        entry = e.entry(key)
        assert entry.claim.take()  # the hand-over's claim, as _tick takes it
        entry.handle.pause()  # release() has stopped it for qBittorrent
        until(lambda: entry.handle.status().flags & lt.torrent_flags.paused, 10, what="paused")
        before = entry.handle
        e._readd_all()  # the tunnel came back on a new interface
        assert e.entry(key).handle == before
        assert e.entry(key).handle.status().flags & lt.torrent_flags.paused


# --- day 28: the engine's log names no torrent ---


def test_no_engine_log_line_names_the_torrent_with_every_alert_logged(tmp_path, monkeypatch, caplog):
    """Guard (day 28, production's engine log named what the family was getting): a magnet's whole life with every
    alert logged (CLEARSTREAM_ENGINE_DEBUG): metadata, a tracker that never answers, the download, the hand-over.
    Not one engine log line holds the torrent's name; each carries its hash prefix instead."""
    import logging
    import socket
    import threading

    monkeypatch.setenv("CLEARSTREAM_ENGINE_DEBUG", "1")
    caplog.set_level(logging.DEBUG, logger="opening_engine")
    hole = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)  # a UDP tracker that swallows every packet
    hole.bind(("127.0.0.1", 0))
    threading.Thread(target=lambda: [hole.recvfrom(2048) for _ in iter(int, 1)], daemon=True).start()
    silent = f"udp://127.0.0.1:{hole.getsockname()[1]}/announce"
    name = "Private.Family.Title.2026.mkv"
    q = Qbit()
    with swarm(tmp_path, [MiB], name=name, qbit=q) as (run, made, _seeder, tracker):
        from opening_engine.engine import Config

        # no qBittorrent until the silent tracker has timed out (10 s): the hand-over would end the announces first
        run.engine.cfg = Config(**{**run.engine.cfg.__dict__, "trackers": [tracker.url, silent], "qbit": None})
        key = run.engine.add(torrent=None, magnet=made.magnet(), save_path="", category="", play=True)
        until(lambda: any("timed out" in r.getMessage() for r in caplog.records), 30, what="the silent tracker's timeout")
        run.engine.cfg = Config(**{**run.engine.cfg.__dict__, "qbit": q})
        until(lambda: key not in run.engine.entries, 60, what="handed over")
    lines = [r.getMessage() for r in caplog.records if r.name.startswith("opening_engine")]
    assert lines and not [line for line in lines if "Family" in line or "Private.Family" in line]
    assert any(f"metadata {key[:8]} after" in line for line in lines)  # the name-free metadata line
    host_only = silent.rsplit("/announce", 1)[0]  # (desk review: scheme, host and port only, never the path's passkey)
    assert any(f"libtorrent {key[:8]}: tracker_error_alert tracker={host_only} " in line for line in lines)
    assert not [line for line in lines if "/announce" in line]


# --- the hand-over ---


def test_a_finished_film_is_handed_over_once_with_the_same_torrent_and_its_files_stay(tmp_path, monkeypatch):
    """Day 28: exactly one hand-over thread, one qBittorrent add and no traceback (production's first hand-over
    raised "invalid torrent handle" in a second thread the next tick had started)."""
    import threading

    crashed: list[str] = []
    monkeypatch.setattr(threading, "excepthook", lambda a: crashed.append(f"{a.exc_type.__name__}: {a.exc_value}"))
    q = Qbit()
    with swarm(tmp_path, [2 * MiB], qbit=q) as (run, made, _seeder, _tracker):
        tries: list[str] = []
        once = run.engine._hand_over_once

        def counted(key: str, entry: Any) -> None:
            tries.append(key)
            once(key, entry)

        run.engine._hand_over_once = counted  # each hand-over thread's work, counted
        key = run.engine.add(torrent=None, magnet=made.magnet(), save_path="", category="clearstream", play=True)
        until(lambda: key not in run.engine.entries, 90, what="handed over and let go")
        until(lambda: not any(t.name.endswith("(_hand_over)") for t in threading.enumerate()), 15,
              what="every hand-over thread ended")
        assert tries == [key]  # one thread; before the claim, the next tick started a second during release()
        assert crashed == []
        assert [name for name, _f in q.calls].count("add") == 1
        add = next(fields for name, fields in q.calls if name == "add")
        assert add["skip_checking"] == "true" and add["category"] == "clearstream"
        assert add["savepath"] == str(run.downloads)
        torrent = q.added[0]
        assert q.handover.info_hash(torrent[torrent.index(b"4:info") + 6:-1]) == key  # the same info hash
        same_bytes(run.downloads / made.name, made.files[0], within=5.0)
        assert [p.name for sub in ("torrents", "resume", "meta") for p in (run.state / sub).iterdir()] == []
