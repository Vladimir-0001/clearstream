"""The opening engine's pure parts (docs/OPENING-ENGINE.md): the deadline plan, the kill switch, the hand-over
choice and the API's shapes and refusals. libtorrent isn't in the CI image; api.py and these modules don't import it."""

from __future__ import annotations

import hashlib
import http.client
import json
import threading
from typing import Any

import pytest

from opening_engine import api, errors, handover, plan, vpn

MiB = 1024 * 1024


def film(size: int = 256 * MiB, piece: int = MiB) -> plan.Span:
    return plan.Span(offset=0, size=size, piece_length=piece, num_pieces=size // piece)


# --- the deadline plan ---


def test_index_pieces_come_first_then_the_opening_then_the_window():
    span = film()
    focus = plan.Focus(file=0, index=[(span.size - 3 * MiB // 2, span.size)], need=8 * MiB, bitrate=512 * 1024)
    have = [False] * span.num_pieces
    wanted = plan.plan(span, focus, have, now=100.0)
    by_time = sorted(wanted, key=wanted.get)
    assert by_time[:2] == [254, 255]  # the moov box's 1.5 MiB straddles the last two pieces
    assert by_time == [254, 255, *range(8)]  # then the 8 MiB opening, in order, and nothing else yet (round 2)
    # once the index and the opening are in, the window: 60 s at 512 KiB/s = 30 MiB from the read position (0),
    # pieces 8..29, each due when reached
    have[:8] = [True] * 8
    have[254:] = [True, True]
    wanted = plan.plan(span, focus, have, now=100.0)
    assert set(range(8, 30)) <= set(wanted)
    assert 31 not in wanted
    assert wanted[20] == pytest.approx(100.0 + 20 * MiB / (512 * 1024))


def test_no_window_competes_with_the_opening_until_it_is_in():
    """Round 2: libtorrent spreads its requests over every deadline piece. A window past the opening took the
    opening's speed (the kit: the 8 MiB head whole at 5.3-5.8 s, 17-18 MB fetched by then)."""
    span = film()
    focus = plan.Focus(file=0, index=[(span.size - MiB, span.size)], need=8 * MiB, bitrate=512 * 1024)
    have = [False] * span.num_pieces
    have[:7] = [True] * 7  # all of the opening but its last piece, and the index
    have[255] = True
    assert set(plan.plan(span, focus, have, now=0.0)) == {7}
    have[7] = True
    assert min(plan.plan(span, focus, have, now=0.0)) == 8  # now the window
    # a read past the opening (a seek) gets its window at once, opening or not
    seek = plan.Focus(file=0, index=[(span.size - MiB, span.size)], need=8 * MiB, position=100 * MiB,
                      bitrate=512 * 1024)
    assert 100 in plan.plan(span, seek, [False] * span.num_pieces, now=0.0)


def test_pieces_already_in_and_behind_the_read_position_get_no_deadline():
    span = film()
    have = [True] * 10 + [False] * (span.num_pieces - 10)
    focus = plan.Focus(file=0, index=[(span.size - MiB, span.size)], need=8 * MiB, position=40 * MiB,
                       bitrate=MiB, playing=False)
    wanted = plan.plan(span, focus, have, now=0.0)
    assert not any(p < 10 for p in wanted)
    assert min(p for p in wanted if p != 255) == 40  # the window starts at the read position, not at 10


def test_a_pack_episode_plans_only_its_own_pieces():
    # The episode starts 2.5 pieces into the torrent and is 64 MiB long; its index is its own last MiB.
    span = plan.Span(offset=5 * MiB // 2, size=64 * MiB, piece_length=MiB, num_pieces=400)
    focus = plan.Focus(file=4, index=[(63 * MiB, 64 * MiB)], need=8 * MiB, bitrate=512 * 1024)
    wanted = plan.plan(span, focus, [False] * 400, now=0.0)
    assert min(wanted) == 2 and max(wanted) == 66  # piece 2 holds the episode's first byte, 66 its last
    first = sorted(wanted, key=wanted.get)[:2]
    assert first == [65, 66]  # the end of the episode, not the end of the pack


def test_re_sending_the_same_focus_never_pushes_a_deadline_later():
    """An overdue piece must stay overdue: that's what makes libtorrent ask a second peer for it."""
    span = film()
    focus = plan.Focus(file=0, index=[(span.size - MiB, span.size)], need=8 * MiB)
    have = [False] * span.num_pieces
    d = plan.Deadlines()
    sets, _ = d.diff(plan.plan(span, focus, have, 0.0), have, 0.0)
    assert (0, 40) in sets  # piece 0: second in line, 40 ms
    before = dict(d.set)
    sets, resets = d.diff(plan.plan(span, focus, have, 30.0), have, 30.0)  # 30 s later, same focus
    assert sets == [] and resets == []
    assert d.set == before  # still due when first set
    assert d.overdue(30.0) == 9  # the index (1) and the opening (8) are overdue now: libtorrent asks other peers


def test_a_seek_moves_deadlines_earlier_and_resets_those_left_behind():
    span = film()
    have = [True] + [False] * (span.num_pieces - 1)  # the opening (piece 0, also the index) is in
    d = plan.Deadlines()
    d.diff(plan.plan(span, plan.Focus(file=0, index=[(0, 1)], need=MiB, position=0, bitrate=MiB), have, 0.0),
           have, 0.0)
    assert 50 in d.set  # in the first 60 s window
    seek = plan.Focus(file=0, index=[(0, 1)], need=MiB, position=100 * MiB, bitrate=MiB)
    sets, resets = d.diff(plan.plan(span, seek, have, 1.0), have, 1.0)
    assert 50 in resets and 50 not in d.set
    assert (100, 0) in sets  # the piece at the new read position is due now


def test_focus_input_is_checked():
    with pytest.raises(ValueError):
        plan.parse_focus({"index": [[5, 1]]}, None)
    with pytest.raises(ValueError):
        plan.parse_focus({"position": -1}, None)
    with pytest.raises(ValueError):
        plan.parse_focus({"index": [[0, 1]] * 65}, None)
    kept = plan.parse_focus({"position": 7}, plan.Focus(file=3, index=[(9, 10)], need=5, bitrate=2.0))
    assert (kept.file, kept.index, kept.need, kept.bitrate, kept.position) == (3, [(9, 10)], 5, 2.0, 7)


# --- the kill switch ---

DOWN = vpn.Link(present=False)


def up(ifindex: int) -> vpn.Link:
    return vpn.Link(present=True, ifindex=ifindex, address="10.99.0.10")


def test_nothing_moves_until_the_tunnel_is_seen_up_twice():
    k = vpn.KillSwitch()
    assert not k.up
    assert k.observe(up(7)) == []
    assert k.observe(up(7)) == ["rebind", "resume"]
    assert k.up


def test_the_tunnel_going_away_pauses_at_once_and_a_new_tunnel_rebinds_before_resuming():
    k = vpn.KillSwitch()
    k.observe(up(7))
    k.observe(up(7))
    assert k.observe(DOWN) == ["pause"]
    assert k.observe(vpn.Link(present=True, ifindex=9, address=None)) == []  # no address yet: still down
    assert k.observe(up(9)) == []
    assert k.observe(up(9)) == ["rebind", "resume"]
    assert k.changes == 1
    assert k.observe(up(11)) == ["rebind"]  # gluetun swapped the tunnel between two looks
    assert k.observe(DOWN) == ["pause"] and k.observe(DOWN) == []


def test_read_link_reads_the_interface_index(tmp_path):
    (tmp_path / "tun0").mkdir()
    (tmp_path / "tun0" / "ifindex").write_text("2072\n")
    link = vpn.read_link("tun0", tmp_path)
    assert link.present and link.ifindex == 2072
    assert not vpn.read_link("wg9", tmp_path).present


# --- the hand-over ---


def test_skip_checking_only_when_every_piece_of_the_torrent_is_in():
    assert handover.mode(all_pieces=True, wanted_done=True) == "skip"
    assert handover.mode(all_pieces=False, wanted_done=True) == "recheck"  # a cut-down pack
    assert handover.mode(all_pieces=False, wanted_done=False) is None
    assert handover.mode(all_pieces=False, wanted_done=False, crashed=True) == "recheck"


def test_a_torrent_rebuilt_from_its_info_bytes_keeps_its_info_hash():
    info = b"d6:lengthi268435456e4:name19:Film.2026.1080p.mp412:piece lengthi1048576e6:pieces20:" + b"x" * 20 + b"e"
    rebuilt = handover.torrent_from_info(info, ["http://tracker.example/announce", "udp://t2.example:1337"])
    start = rebuilt.index(b"4:info") + len(b"4:info")
    assert rebuilt[start:-1] == info
    assert handover.info_hash(rebuilt[start:-1]) == hashlib.sha1(info).hexdigest()  # noqa: S324
    assert rebuilt.startswith(b"d8:announce") and b"13:announce-list" in rebuilt


class FakeQbit(handover.Qbit):
    def __init__(self, checks: int = 2) -> None:
        super().__init__("http://qbit", "u", "p")
        self.rows: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.checks = checks

    def info(self, key: str) -> dict[str, Any] | None:
        row = self.rows.get(key)
        if row and row["state"] == "checkingDL":
            self.checks -= 1
            if self.checks <= 0:
                row["state"] = "stoppedDL"
        return row

    def add(self, torrent: bytes, fields: dict[str, str]) -> None:
        self.calls.append(("add", fields))
        self.rows["ab" * 20] = {"state": "stalledUP" if fields["skip_checking"] == "true" else "stoppedDL",
                                "progress": 1.0}

    def form(self, path: str, fields: dict[str, str]) -> bytes:
        self.calls.append((path, fields))
        if path.endswith("recheck"):
            self.rows["ab" * 20]["state"] = "checkingDL"
        elif path.endswith("start"):
            self.rows["ab" * 20]["state"] = "stalledUP"  # complete and verified: seeding
        return b""


def test_a_cut_down_pack_is_added_stopped_its_other_files_skipped_then_rechecked():
    q = FakeQbit()
    job = handover.Job("ab" * 20, b"t", "/downloads", "clearstream", [0, 1, 2, 3, 5], "recheck")
    result = handover.hand_over(q, job, wait=5.0, sleep=lambda s: None)
    paths = [c[0] for c in q.calls]
    assert paths == ["add", "/api/v2/torrents/filePrio", "/api/v2/torrents/recheck", "/api/v2/torrents/start"]
    assert q.calls[0][1]["skip_checking"] == "false" and q.calls[0][1]["stopped"] == "true"
    assert q.calls[0][1]["savepath"] == "/downloads"  # the same files, where they are
    assert q.calls[1][1] == {"hash": "ab" * 20, "id": "0|1|2|3|5", "priority": "0"}
    assert result["outcome"] == "handed_over"


def test_a_pack_with_pad_files_hands_qbittorrent_its_own_file_ids():
    """Round 5 (the desk's NIT): libtorrent counts a v1 torrent's pad files (BEP 47, ``attr`` "p"), qBittorrent lists
    none, so its ids skip them. A pick warm of E03 of a pack laid out E01, pad, E02, pad, E03 is handed over with E01
    and E02 off: qBittorrent's ids 0 and 1. Before, libtorrent's 0-3 were sent: id 2 is E03 itself in qBittorrent,
    and id 3 is past its 3 files, which qBittorrent's filePrio refuses (409), so the hand-over failed and was tried
    again every minute."""
    def entry(path: bytes, size: int, attr: bytes = b"") -> bytes:
        a = b"4:attr%d:%s" % (len(attr), attr) if attr else b""
        return b"d" + a + b"6:lengthi%de4:pathl%d:%see" % (size, len(path), path)

    files = (entry(b"E01.mkv", 100) + entry(b"0", 28, b"p") + entry(b"E02.mkv", 100) + entry(b"1", 28, b"p")
             + entry(b"E03.mkv", 100))
    torrent = b"d4:infod5:filesl" + files + b"e4:name4:Pack12:piece lengthi128e6:pieces0:ee"
    assert handover.qbit_ids(torrent, [0, 1, 2, 3]) == [0, 1], "E01, E02 (the pads have no qBittorrent id)"
    assert handover.qbit_ids(b"t", [0, 2]) == [0, 2], "a torrent it can't read: unchanged"
    q = FakeQbit()
    job = handover.Job("ab" * 20, torrent, "/downloads", "clearstream", [0, 1, 2, 3], "recheck")
    handover.hand_over(q, job, wait=5.0, sleep=lambda s: None)
    assert q.calls[1] == ("/api/v2/torrents/filePrio", {"hash": "ab" * 20, "id": "0|1", "priority": "0"})


def test_a_torrent_deleted_during_its_hand_over_is_taken_out_of_qbittorrent_too():
    q = FakeQbit()
    job = handover.Job("ab" * 20, b"t", "/downloads", "clearstream", [], "skip", cancelled=True)
    assert handover.hand_over(q, job, wait=5.0, sleep=lambda s: None) == {"outcome": "cancelled"}
    assert q.calls[-1] == ("/api/v2/torrents/delete", {"hashes": "ab" * 20, "deleteFiles": "true"})


def test_dropping_only_the_engines_copy_mid_hand_over_leaves_qbittorrents_and_finishes_its_steps():
    """Round 2 (the adapter's fall-back deletes the engine's copy with deleteFiles=false because qBittorrent has the
    hash): qBittorrent's copy is never deleted, and it isn't left stopped half-way: its filePrio, recheck and start
    still run."""
    q = FakeQbit()
    job = handover.Job("ab" * 20, b"t", "/downloads", "clearstream", [3], "recheck", cancelled=True,
                       delete_files=False)
    result = handover.hand_over(q, job, wait=5.0, sleep=lambda s: None)
    paths = [c[0] for c in q.calls]
    assert "/api/v2/torrents/delete" not in paths
    assert paths == ["add", "/api/v2/torrents/filePrio", "/api/v2/torrents/recheck", "/api/v2/torrents/start"]
    assert result["outcome"] == "handed_over"


# --- one window per file (round 2) ---


def test_two_files_windows_both_keep_their_deadlines_and_their_openings_interleave():
    """Two members on two episodes of one pack: each file's index and opening are staggered from now, merged by
    time, so the first deadlines alternate between the files and neither waits for the other."""
    pack = {1: plan.Span(offset=0, size=16 * MiB, piece_length=MiB, num_pieces=48),
            2: plan.Span(offset=16 * MiB, size=16 * MiB, piece_length=MiB, num_pieces=48)}
    windows = {1: plan.Focus(file=1, index=[(15 * MiB, 16 * MiB)], need=4 * MiB),
               2: plan.Focus(file=2, index=[(15 * MiB, 16 * MiB)], need=4 * MiB)}
    wanted = plan.merged(windows, pack, [False] * 48, now=0.0)
    assert set(wanted) == {15, 0, 1, 2, 3, 31, 16, 17, 18, 19}  # both files' index and opening
    first = sorted(wanted, key=lambda p: (wanted[p], p))[:6]
    assert first == [15, 31, 0, 16, 1, 17]  # interleaved: index, index, then the two openings piece by piece
    # a piece two windows share takes the earlier deadline
    shared = {1: windows[1], 3: plan.Focus(file=3, index=[(0, 1)], need=1)}
    spans = {1: pack[1], 3: plan.Span(offset=15 * MiB, size=MiB, piece_length=MiB, num_pieces=48)}
    both = plan.merged(shared, spans, [False] * 48, now=0.0)
    assert both[15] == 0.0


def test_a_files_window_goes_when_it_is_idle_or_unwanted_never_while_played():
    now = 1000.0
    windows = {0: plan.Focus(file=0, position_at=now - plan.WINDOW_STALE - 1),  # waited on, then left
               1: plan.Focus(file=1, playing=True, position_at=now - 500),  # being played
               2: plan.Focus(file=2, guessed=True, position_at=0.0),  # the engine's own guess
               3: plan.Focus(file=3, position_at=now - 1)}  # Play's wait right now
    assert plan.expire(windows, now) == [0]
    assert sorted(plan.expire(windows, now, unwanted={3})) == [0, 3]  # set to priority 0


def test_the_engine_lets_go_only_once_qbittorrent_calls_it_done():
    """qBittorrent lists a skip_checking add as checking resume data first. The engine's copy stays until
    qBittorrent's row is complete and no longer checking, and a qBittorrent that never gets there is retried."""
    q = FakeQbit()
    states = iter(["checkingResumeData", "checkingResumeData", "stalledUP"])

    def add(torrent: bytes, fields: dict[str, str]) -> None:
        q.calls.append(("add", fields))
        q.rows["ab" * 20] = {"state": "checkingResumeData", "progress": 1.0}

    def info(key: str) -> dict[str, Any] | None:
        row = q.rows.get(key)
        if row is not None:
            row["state"] = next(states, "stalledUP")
        return row

    q.add, q.info = add, info
    job = handover.Job("ab" * 20, b"t", "/downloads", "clearstream", [], "skip")
    assert handover.hand_over(q, job, wait=5.0, sleep=lambda s: None)["qbit_state"] == "stalledUP"

    stuck = FakeQbit()
    stuck.rows["ab" * 20] = {"state": "checkingResumeData", "progress": 1.0}
    stuck.info = lambda key: stuck.rows.get(key)
    with pytest.raises(handover.QbitError):
        handover.hand_over(stuck, job, wait=0.0, sleep=lambda s: None)


def test_ticks_while_a_hand_over_waits_never_start_a_second_one():
    """Day 28 (production 06:01:22, a traceback on the first hand-over): the tick runs every 0.5 s, and the hand-over
    thread's release() waits past the next ticks. An injected clock: the thread holds its claim from 0.0 to 1.2 s,
    so the ticks at 0.5 and 1.0 start nothing, and only once it has given the claim back (a failed try, say) may a
    later tick start the retry."""
    claim = handover.Claim()
    started: list[float] = []
    ends: float | None = None
    for tick in range(5):
        now = tick * 0.5  # the engine's TICK
        if ends is not None and now >= ends:
            claim.give()  # the thread ended
            ends = None
        if handover.start_now(claim, completed=True, playing=False, idle_s=None, retry_ok=True):
            started.append(now)
            ends = now + 1.2  # release(): the save-resume alert comes with a later tick
    assert started == [0.0, 1.5]
    assert not handover.start_now(handover.Claim(), completed=False, playing=False, idle_s=None, retry_ok=True)


def test_a_removal_before_the_hand_overs_job_exists_still_cancels_it():
    """Round 4 (the desk's review): the claim's first stretch, between the claim and the Job (release() waits there),
    used to lose a member's removal. Now the claim carries it: the Job made afterwards is cancelled, with the
    removal's deleteFiles, and attach() says not to hand over."""
    claim = handover.Claim()
    assert claim.take()
    claim.cancel(delete_files=True)  # the member's delete, while release() waits
    job = handover.Job("ab" * 20, b"t", "/downloads", "clearstream", [], "skip")
    assert claim.attach(job) is False and job.cancelled and job.delete_files
    # after the Job: the cancel reaches the Job itself (hand_over then deletes qBittorrent's copy, files and all)
    claim.give()
    assert claim.take() and not claim.cancelled  # a new claim starts clean
    later = handover.Job("ab" * 20, b"t", "/downloads", "clearstream", [], "skip")
    assert claim.attach(later)
    claim.cancel(delete_files=False)
    assert later.cancelled and later.delete_files is False
    claim.give()
    idle = handover.Job("ab" * 20, b"t", "/downloads", "clearstream", [], "skip")
    claim.cancel(delete_files=True)  # no hand-over in flight: nothing to cancel
    assert not claim.cancelled and not idle.cancelled


def test_one_claim_however_many_ask_at_once():
    claim = handover.Claim()
    gate = threading.Barrier(8)
    won: list[bool] = []

    def ask() -> None:
        gate.wait()
        won.append(claim.take())

    threads = [threading.Thread(target=ask) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(won) == [False] * 7 + [True]


def test_no_hand_over_while_the_file_is_being_played():
    """A cut-down pack's recheck reads as a half-checked piece map in qBittorrent: never under someone watching."""
    assert handover.due(completed=True, playing=False, idle_s=None, retry_ok=True)
    assert not handover.due(completed=True, playing=True, idle_s=5.0, retry_ok=True)
    assert not handover.due(completed=True, playing=False, idle_s=30.0, retry_ok=True)  # paused a moment ago
    assert handover.due(completed=True, playing=True, idle_s=handover.PLAYING_STALE + 1, retry_ok=True)
    assert not handover.due(completed=False, playing=False, idle_s=None, retry_ok=True)
    assert not handover.due(completed=True, playing=False, idle_s=None, retry_ok=False)


def test_a_torrent_qbittorrent_already_holds_is_not_added_twice():
    q = FakeQbit()
    q.rows["ab" * 20] = {"state": "stalledUP", "progress": 1.0}
    job = handover.Job("ab" * 20, b"t", "/downloads", "clearstream", [], "skip")
    assert handover.hand_over(q, job, wait=5.0, sleep=lambda s: None)["outcome"] == "handed_over"
    assert not any(c[0] == "add" for c in q.calls)


# --- the API ---

TOKEN = "t" * 40
KEY = "cd" * 20


class FakeEngine:
    def __init__(self) -> None:
        self.vpn_up = True
        self.added: list[dict[str, Any]] = []
        self.focused: list[dict[str, Any]] = []

    def add(self, **kw: Any) -> str:
        if not self.vpn_up:
            raise errors.VpnDown
        self.added.append(kw)
        return KEY

    def infos(self, hashes: set[str], category: str | None) -> list[dict[str, Any]]:
        return [{"hash": KEY, "state": "downloading", "progress": 0.25, "engine": "opening"}]

    def piece_states(self, key: str) -> list[int]:
        if key != KEY:
            raise errors.Unknown(key)
        return [2, 2, 1, 0]

    def focus(self, key: str, body: dict[str, Any]) -> dict[str, Any]:
        self.focused.append(body)
        plan.parse_focus(body, None)
        return {"ok": True, "deadlines": 3}

    def metainfo(self, key: str) -> bytes:
        raise errors.NoMetadata(key)

    def pause(self, key: str, stop: bool) -> None:
        if key != KEY:
            raise errors.Unknown(key)
        self.paused = stop

    def remove(self, key: str, *, delete_files: bool) -> None:
        if key != KEY:
            raise errors.Unknown(key)
        self.removed = delete_files

    def health(self) -> dict[str, Any]:
        return {"vpn": "up" if self.vpn_up else "down", "libtorrent": "2.0.11.0"}


@pytest.fixture
def served():
    engine = FakeEngine()
    server = api.Server(("127.0.0.1", 0), engine, TOKEN)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def call(method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request(method, path, body=body, headers={"X-Engine-Token": TOKEN, **(headers or {})})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data, resp

    yield engine, call
    server.shutdown()
    server.server_close()


def test_every_call_needs_the_token(served):
    _, call = served
    status, _, _ = call("GET", "/api/v2/torrents/info", headers={"X-Engine-Token": "wrong"})
    assert status == 403
    status, body, resp = call("POST", "/api/v2/auth/login", f"username=x&password={TOKEN}".encode(),
                              {"X-Engine-Token": "", "Content-Type": "application/x-www-form-urlencoded"})
    assert (status, body) == (200, b"Ok.")
    cookie = resp.getheader("Set-Cookie").split(";")[0]
    status, _, _ = call("GET", "/api/v2/torrents/info", headers={"X-Engine-Token": "", "Cookie": cookie})
    assert status == 200  # QbitClient's login and cookie work unchanged


def test_the_piece_map_has_qbittorrents_shape(served):
    _, call = served
    status, body, _ = call("GET", f"/api/v2/torrents/pieceStates?hash={KEY}")
    assert status == 200 and json.loads(body) == [2, 2, 1, 0]
    status, _, _ = call("GET", "/api/v2/torrents/pieceStates?hash=" + "ef" * 20)
    assert status == 404


def test_a_play_add_is_refused_while_the_vpn_is_down(served):
    engine, call = served
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    body = b"urls=magnet%3A%3Fxt%3Durn%3Abtih%3A" + KEY.encode() + b"&savepath=%2Fdownloads&clearstream_play=true"
    assert call("POST", "/api/v2/torrents/add", body, form)[:2] == (200, b"Ok.")
    assert engine.added[0]["play"] is True and engine.added[0]["save_path"] == "/downloads"
    engine.vpn_up = False
    status, data, _ = call("POST", "/api/v2/torrents/add", body, form)
    assert status == 503 and json.loads(data) == {"error": "vpn_down"}


def test_focus_takes_json_and_refuses_nonsense(served):
    engine, call = served
    good = json.dumps({"hash": KEY, "file": 0, "index": [[10, 20]], "need": 8, "position": 0}).encode()
    status, data, _ = call("POST", "/api/v2/clearstream/focus", good, {"Content-Type": "application/json"})
    assert status == 200 and json.loads(data)["deadlines"] == 3
    bad = json.dumps({"hash": KEY, "index": [[20, 10]]}).encode()
    status, _, _ = call("POST", "/api/v2/clearstream/focus", bad, {"Content-Type": "application/json"})
    assert status == 400


def test_metainfo_before_the_metadata_is_a_409_and_file_priorities_are_qbittorrents(served):
    _, call = served
    assert call("GET", f"/api/v2/clearstream/metainfo?hash={KEY}")[0] == 409
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    assert call("POST", "/api/v2/torrents/filePrio", f"hash={KEY}&id=1&priority=4".encode(), form)[0] == 400


def test_stop_start_and_delete_ignore_a_hash_the_engine_no_longer_holds(served):
    """As qBittorrent does. QbitClient takes a 404 on torrents/stop for a qBittorrent older than 5 and retries
    /pause; and the adapter deletes in the engine first, where a hash just handed over is gone."""
    engine, call = served
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    gone = "ef" * 20
    assert call("POST", "/api/v2/torrents/stop", f"hashes={gone}|{KEY}".encode(), form)[0] == 200
    assert engine.paused is True  # the held one in the same call still stopped
    assert call("POST", "/api/v2/torrents/start", f"hashes={gone}".encode(), form)[0] == 200
    assert call("POST", "/api/v2/torrents/delete", f"hashes={gone}|{KEY}&deleteFiles=true".encode(), form)[0] == 200
    assert engine.removed is True


def test_health_says_which_api_version_it_speaks():
    from opening_engine import API_VERSION

    assert API_VERSION == 1  # v1 is frozen (docs/OPENING-ENGINE.md): a change is an announced v2


def test_the_server_refuses_to_start_without_a_token():
    with pytest.raises(ValueError):
        api.Server(("127.0.0.1", 0), FakeEngine(), "")
    with pytest.raises(ValueError):
        api.UnixServer("/nonexistent/api.sock", FakeEngine(), "")


def test_the_production_api_is_a_unix_socket_only_its_group_can_open():
    import os
    import shutil
    import tempfile

    # A short folder of its own: a socket path holds at most 107 characters, and pytest's tmp_path under xdist
    # (pytest-NNN/popen-gwN/...) made it 109 on the desktop. Removed again below, that exact folder only.
    folder = tempfile.mkdtemp(prefix="cs-api-", dir="/tmp")
    try:
        _the_unix_socket_only_its_group_can_open(os.path.join(folder, "api.sock"))
    finally:
        shutil.rmtree(folder)


def _the_unix_socket_only_its_group_can_open(path: str) -> None:
    import os
    import socket
    import stat

    with open(path, "w") as f:
        f.write("left by the last run")
    server = api.UnixServer(path, FakeEngine(), TOKEN)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
        assert mode & 0o007 == 0  # no access for others

        def ask(token: str) -> bytes:
            with socket.socket(socket.AF_UNIX) as s:
                s.settimeout(5)
                s.connect(path)
                s.sendall(f"GET /api/v2/torrents/pieceStates?hash={KEY} HTTP/1.1\r\nHost: engine\r\n"
                          f"X-Engine-Token: {token}\r\nConnection: close\r\n\r\n".encode())
                data = b""
                while chunk := s.recv(65536):
                    data += chunk
            return data

        assert ask(TOKEN).startswith(b"HTTP/1.1 200") and ask(TOKEN).endswith(b"[2, 2, 1, 0]")
        assert ask("nope").startswith(b"HTTP/1.1 403")
    finally:
        server.shutdown()
        server.server_close()
