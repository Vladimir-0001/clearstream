"""Get & play's stuck, queued, slow and closed copies on the server (docs/PLAY-NOW.md "Stuck, queued and slow copies").

The user team found on 2026-11-21: Play on a queued download did nothing; closing the player deleted a copy's data,
so Play again started from zero; and ``partial.Pieces._unstick`` restarted a one-seed 40 KB/s copy about 25 s in, and
someone else's S03 pack because a title sheet read its pieces."""

from __future__ import annotations

import asyncio
import time

import pytest

from app import partial, watch
from app.partial import HAVE, Pieces
from app.routers import torrents
from tests.test_watch_member_view import AVAILABILITY, MINE, RELEASE, THEIRS, _put, family  # noqa: F401 - fixture


def _audit(client, action: str) -> list[dict]:
    with client.app.state.cs.db.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM audit WHERE action=? ORDER BY id", (action,))]


def _fresh(client) -> None:
    client.app.state.cs.qbit._read_cache.clear()  # qbit.py's one-second read cache


def test_keep_keeps_your_own_copy_downloading_and_refuses_anyone_elses(authed, family, fake_qbit) -> None:  # noqa: F811
    # The administrator's own fresh add (THEIRS): kept and recorded. Day 29 (owner P0): it goes on downloading.
    assert authed.post(f"/api/torrents/{THEIRS}/keep").status_code == 204
    assert fake_qbit.torrents[THEIRS]["state"] == "downloading" and THEIRS in fake_qbit.torrents
    assert [(r["username"], r["detail"]) for r in _audit(authed, torrents.KEPT)] == [("admin", THEIRS)]
    # A member may not keep someone else's download, joined or not, nor a finished one.
    _fresh(authed)
    assert family.post(f"/api/torrents/{THEIRS}/keep").status_code == 409
    assert fake_qbit.torrents[THEIRS]["state"] == "downloading"
    fake_qbit.torrents[THEIRS].update(progress=1.0, state="uploading")
    _fresh(authed)
    assert authed.post(f"/api/torrents/{THEIRS}/keep").status_code == 409


def test_front_moves_a_queued_download_up_for_anyone_waiting_on_it(authed, family, fake_qbit) -> None:  # noqa: F811
    _put(fake_qbit, THEIRS, RELEASE, state="queuedDL")
    # A member's Play sees the opaque id of someone else's download; /front takes it, as /resume does (only for a
    # download that member's Play ask listed: day 3, PT-12, tests/test_security_d3_front.py).
    row = family.get(AVAILABILITY, params={"plan": "true"}).json()["downloads"][0]
    assert row["hash"].startswith("r") and row["wait"]["stage"] == "queued"
    # By that id without joining it: Play waits on someone else's download without a join (day-2 review fix; PT-9
    # still refuses the raw hash of a download the member never added or joined, tests/test_security_d2_front.py).
    before = len(fake_qbit.calls)
    assert family.post(f"/api/torrents/{row['hash']}/front").status_code == 204
    assert "/api/v2/torrents/topPrio" in fake_qbit.calls[before:]
    assert authed.post(f"/api/torrents/{THEIRS}/front").status_code == 204
    # Nothing else changed, and a finished or absent download is not there to move.
    assert fake_qbit.torrents[THEIRS]["state"] == "queuedDL"
    fake_qbit.torrents[THEIRS]["progress"] = 1.0
    _fresh(authed)
    assert authed.post(f"/api/torrents/{THEIRS}/front").status_code == 404
    assert authed.post(f"/api/torrents/{'9' * 40}/front").status_code == 404


def _kept_copy(authed, fake_qbit, *, ago: float) -> float:
    """THEIRS kept by its adder (the administrator) ``ago`` seconds ago, and paused at once (day 29: the keep no longer
    pauses; a copy kept paused before day 29, or paused since); returns that moment."""
    assert authed.post(f"/api/torrents/{THEIRS}/keep").status_code == 204
    fake_qbit.torrents[THEIRS]["state"] = "stoppedDL"
    at = time.time() - ago
    with authed.app.state.cs.db.connect() as conn:  # the add came a minute before the keep
        conn.execute("UPDATE audit SET created_at=? WHERE action=?", (at, torrents.KEPT))
        conn.execute("UPDATE submissions SET created_at=? WHERE info_hash=?", (at - 60, THEIRS))
    fake_qbit.torrents[THEIRS]["last_activity"] = int(at)
    _fresh(authed)
    return at


def test_the_sweep_removes_a_kept_copy_nobody_played_after_30_min(authed, family, fake_qbit) -> None:  # noqa: F811
    state = authed.app.state.cs
    _kept_copy(authed, fake_qbit, ago=torrents.KEEP_SECONDS - 60)
    assert asyncio.run(watch.sweep_kept(state)) == []  # 29 minutes: still waiting for Play again
    with state.db.connect() as conn:
        conn.execute("UPDATE audit SET created_at=created_at-120 WHERE action=?", (torrents.KEPT,))
        conn.execute("UPDATE submissions SET created_at=created_at-120 WHERE info_hash=?", (THEIRS,))
    fake_qbit.torrents[THEIRS]["last_activity"] -= 120
    _fresh(authed)
    assert asyncio.run(watch.sweep_kept(state)) == [THEIRS]
    assert THEIRS not in fake_qbit.torrents  # deleted, with its partial data (nothing else shares its folder)
    assert [r["detail"] for r in _audit(authed, torrents.KEEP_EXPIRED)] == [THEIRS]
    assert asyncio.run(watch.sweep_kept(state)) == []  # once


def test_the_sweep_leaves_a_kept_copy_someone_played_or_moved(authed, family, fake_qbit) -> None:  # noqa: F811
    state = authed.app.state.cs
    _kept_copy(authed, fake_qbit, ago=torrents.KEEP_SECONDS + 60)
    assert watch.kept_hashes(state.db, {THEIRS}) == {THEIRS}  # due: only what follows keeps it
    # Play again resumed it: no longer paused.
    fake_qbit.torrents[THEIRS]["state"] = "downloading"
    _fresh(authed)
    assert asyncio.run(watch.sweep_kept(state)) == []
    # Resumed and paused again after it downloaded more: qBittorrent's last_activity is after the keep.
    fake_qbit.torrents[THEIRS].update(state="stoppedDL", last_activity=int(time.time()))
    _fresh(authed)
    assert asyncio.run(watch.sweep_kept(state)) == []
    # Someone pressed Play on it since (a join): theirs to watch now.
    fake_qbit.torrents[THEIRS]["last_activity"] = 0
    with state.db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(?, 'joined', 'x', ?, 'Film', 'rowan')", (time.time(), THEIRS))
    _fresh(authed)
    assert asyncio.run(watch.sweep_kept(state)) == []
    assert THEIRS in fake_qbit.torrents
    # Without that join it would have gone (the checks above are what kept it).
    with state.db.connect() as conn:
        conn.execute("DELETE FROM submissions WHERE kind='joined'")
    assert asyncio.run(watch.sweep_kept(state)) == [THEIRS]


def test_availability_marks_your_own_kept_copy_so_play_again_takes_it_back(authed, family, fake_qbit) -> None:  # noqa: F811
    magnet = f"magnet:?xt=urn:btih:{MINE}&dn=Inception.2010.720p.WEB-DL-OTHER"
    assert family.post("/api/torrents/magnet", json={"magnet": magnet, "attest_rights": True}).status_code == 201
    _put(fake_qbit, MINE, "Inception.2010.720p.WEB-DL-OTHER")
    assert family.post(f"/api/torrents/{MINE}/keep").status_code == 204
    _fresh(authed)
    rows = {r["hash"]: r for r in family.get(AVAILABILITY).json()["downloads"]}
    assert rows[MINE].get("kept") is True and rows[MINE]["phase"] == "downloading"  # day 29: never paused by Back
    assert not any(r.get("kept") for h, r in rows.items() if h != MINE)  # someone else's never
    # The administrator sees it downloading for that member, but it isn't the administrator's own keep.
    assert not any(r.get("kept") for r in authed.get(AVAILABILITY).json()["downloads"])
    # Resumed by Play and then cancelled: no longer a kept copy.
    assert family.post(f"/api/torrents/{MINE}/cancel").status_code == 204
    assert watch.kept_hashes(authed.app.state.cs.db, {MINE}) == set()


# ------------------------------------------------------------------ Pieces._unstick


class _Qbit:
    """Piece states stuck at piece 1, and a torrent listing with the swarm and speed given."""

    def __init__(self, peers: int, speed: float, size: int = 400 * 2**20) -> None:
        self.calls: list[str] = []
        self.torrent = {"hash": "h" * 40, "num_seeds": peers, "num_leechs": 0, "dlspeed": speed, "total_size": size}

    async def piece_states(self, _hash: str) -> list[int]:
        return [HAVE, 1, 0, 0] + [0] * 96  # 100 pieces of 4 MiB

    async def torrents(self) -> list[dict]:
        return [self.torrent]

    async def pause(self, _hashes: list[str]) -> None:
        self.calls.append("stop")

    async def resume(self, _hashes: list[str]) -> None:
        self.calls.append("start")


def _stuck_for(seconds: float, qbit: _Qbit, *, playing: bool | None = True) -> list[str]:
    async def run() -> list[str]:
        pieces = Pieces(qbit)
        if playing is not None:
            pieces.playing = lambda _h: playing
        pieces._first_gap["h" * 40] = (1, time.monotonic() - seconds)
        await pieces.get("h" * 40)
        return qbit.calls

    return asyncio.run(run())


def test_unstick_restarts_only_a_played_torrent_with_peers_whose_piece_is_really_stuck(monkeypatch) -> None:
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    # 8 peers at 3 MiB/s: one 4 MiB piece takes ~1.3 s; 30 s on it is stuck. Someone is playing it.
    assert _stuck_for(30, _Qbit(peers=8, speed=3 * 2**20)) == ["stop", "start"]
    # The same, read only by a title sheet's availability (nobody playing it): left alone.
    assert _stuck_for(30, _Qbit(peers=8, speed=3 * 2**20), playing=False) == []
    # One seed (the user team's one-seed swarm): a restart would drop its only peer.
    assert _stuck_for(30, _Qbit(peers=1, speed=3 * 2**20)) == []
    # 40 KB/s: one 4 MiB piece takes ~100 s at the torrent's own speed. 25 s on it is slow, not stuck.
    assert _stuck_for(25, _Qbit(peers=3, speed=40 * 1024)) == []
    assert _stuck_for(25 * 60, _Qbit(peers=3, speed=40 * 1024)) == ["stop", "start"]  # 25 min is stuck


def test_unstick_restarts_a_torrent_at_most_once_in_ten_minutes(monkeypatch) -> None:
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    qbit = _Qbit(peers=8, speed=3 * 2**20)

    async def stuck_again(pieces: Pieces) -> None:
        pieces._cache.clear()
        pieces._first_gap["h" * 40] = (1, time.monotonic() - 30)
        await pieces.get("h" * 40)

    async def run() -> None:
        pieces = Pieces(qbit)
        pieces.playing = lambda _h: True
        for _ in range(4):  # the same piece stuck again and again, within minutes
            await stuck_again(pieces)
        assert qbit.calls == ["stop", "start"]
        pieces._nudged["h" * 40] -= 9 * 60  # nine minutes after the restart: still not again
        await stuck_again(pieces)
        assert qbit.calls == ["stop", "start"]
        pieces._nudged["h" * 40] -= 2 * 60  # eleven minutes after it
        await stuck_again(pieces)
        assert qbit.calls == ["stop", "start", "stop", "start"]

    asyncio.run(run())
    assert partial.NUDGE_INTERVAL == 600.0


def test_the_gate_tells_pieces_who_is_playing() -> None:
    gate = partial.Gate(Pieces(_Qbit(peers=8, speed=1)))
    assert gate.pieces.playing is not None and gate.pieces.playing("h" * 40) is False
    gate._reading[f"{'h' * 40}:0"] = 1
    assert gate.pieces.playing("h" * 40) is True


async def _no_sleep(_seconds: float) -> None:
    return None


class _Clock:
    """``time`` as ``partial`` sees it, with ``monotonic`` pinned: a host booted ``booted`` s ago (monotonic starts at
    boot; a fresh CI runner or a family server after a power cut has a small one)."""

    def __init__(self, booted: float) -> None:
        self.now = booted

    def __getattr__(self, name: str):
        return getattr(time, name)

    def monotonic(self) -> float:
        return self.now


@pytest.mark.parametrize("booted", [45.0, 599.0, 601.0, 100000.0])
def test_unstick_nudges_a_stuck_torrent_on_a_host_booted_less_than_the_interval_ago(monkeypatch, booted) -> None:
    """Day 31: ``_nudged.get(hash, 0.0)`` meant "never nudged" as monotonic 0, so ``now - 0.0 < NUDGE_INTERVAL`` held on
    any host up for under ten minutes and a stuck torrent was never restarted (six public-CI failures on fresh
    runners; a family server after a reboot). The torrent has never been nudged: it is, whatever the uptime. The
    second ask a minute later (the guard) is still held off by NUDGE_INTERVAL."""
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    clock = _Clock(booted)
    monkeypatch.setattr(partial, "time", clock)
    qbit = _Qbit(peers=8, speed=3 * 2**20)

    async def run() -> None:
        pieces = Pieces(qbit)
        pieces.playing = lambda _h: True
        pieces._first_gap["h" * 40] = (1, clock.now - 30)  # on piece 1 for 30 s
        await pieces.get("h" * 40)
        assert qbit.calls == ["stop", "start"], f"booted {booted} s ago: never nudged, yet not restarted"
        assert pieces._nudged["h" * 40] == booted  # remembered, so a second ask is held off
        clock.now += 60
        pieces._cache.clear()
        pieces._first_gap["h" * 40] = (1, clock.now - 30)
        await pieces.get("h" * 40)

    asyncio.run(run())
    assert qbit.calls == ["stop", "start"], f"booted {booted} s ago: {qbit.calls}"
