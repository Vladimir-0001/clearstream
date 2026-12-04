"""Day 28, the race's safety round (docs/GET-AND-PLAY.md "Day 28: the race's safety round"; app/race.py): the merge
desk's items before CLEARSTREAM_RACE goes on. Rule 9 counts plays (a member streaming a partner without joining it),
the race's copies are kept on disk and swept after a restart or an error, a page's add never wipes another member's
join, a hand-over never takes a reserve someone else holds, a shelved reserve stays paused, race task errors are
logged, and Back after a win reaches the winner.

The fake swarm is tests/test_d27_race.py's, with each copy's file where the race's media rows say (so a playback
position on it is found) and qBittorrent 5.1's setForceStart, which starts a stopped torrent either way (the
Jetson's test instance, docs/GET-AND-PLAY.md "A real qBittorrent 5.1.0"). Nothing is downloaded."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import httpx
import pytest

from app import race, watch
from tests.engine_swarm import MiB, needs_libtorrent, swarm, until
from tests.test_d27_race import (  # noqa: F401 - _quick (autouse): the day-27 race's flag and seconds
    MB,
    NEED,
    SwarmQbit,
    _ask,
    _hash,
    _member,
    _press,
    _quick,
    _releases,
    _until,
)
from tests.test_local_index import net  # noqa: F401 - the local-index fixture


class PathQbit(SwarmQbit):
    """SwarmQbit whose copies lie at ``race/<hash>.mkv`` (the race fixture's media rows), and whose setForceStart
    starts a stopped torrent, on or off, as qBittorrent 5.1.0 does."""

    def __init__(self) -> None:
        super().__init__()
        self.deleted: list[tuple[str, bool]] = []  # (hash, deleteFiles) per delete: ``calls`` records paths only

    def handler(self, request: httpx.Request) -> httpx.Response:
        stopped: set[str] = set()
        if request.url.path.endswith("/delete"):
            form = dict(httpx.QueryParams(request.content.decode()))
            self.deleted += [(d.lower(), form.get("deleteFiles") == "true") for d in form.get("hashes", "").split("|")]
        if request.url.path.endswith("/setForceStart"):
            form = dict(httpx.QueryParams(request.content.decode()))
            stopped = {d for d in form.get("hashes", "").split("|")
                       if str(self.torrents.get(d, {}).get("state", "")).startswith("stopped")}
        answer = super().handler(request)
        for digest in stopped:
            t = self.torrents[digest]
            if not t["force_start"]:
                t["state"] = "downloading" if self.slot_free(digest) else "queuedDL"
        for digest, t in self.torrents.items():
            t["content_path"] = f"/downloads/race/{digest}.mkv"
        return answer

    def work(self, since: int) -> list[str]:
        return [c for c in self.calls[since:] if c.rsplit("/", 1)[-1] in {"add", "stop", "start", "delete",
                                                                           "topPrio", "setForceStart"}]


@pytest.fixture
def fake_qbit() -> PathQbit:
    return PathQbit()


def _cs(net):  # noqa: F811
    return net.client.app.state.cs


def _media_id(net, digest: str) -> int:  # noqa: F811
    with _cs(net).db.connect() as conn:
        conn.execute("INSERT OR IGNORE INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                     "VALUES(0, ?, 'Inception', 'video', 'video/x-matroska', 1, 0, 0)", (f"race/{digest}.mkv",))
        return int(conn.execute("SELECT id FROM media WHERE rel_path = ?", (f"race/{digest}.mkv",)).fetchone()[0])


def _watched(net, username: str, digest: str) -> None:  # noqa: F811
    """``username``'s player saved a position on the copy's file, now."""
    with _cs(net).db.connect() as conn:
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) VALUES(?,?,?,?,?) "
                     "ON CONFLICT(username, media_id) DO UPDATE SET updated_at=excluded.updated_at",
                     (username, _media_id(net, digest), 42.0, 8880.0, time.time()))


def _deletes(fake_qbit: PathQbit, digest: str) -> list[bool]:
    """Each delete qBittorrent got for ``digest``, as its deleteFiles. (Round 3: round 2's read ``calls``, which hold
    the paths only, so it always answered [] and its "never removed" checks proved nothing; the torrents' presence
    checks beside them did.)"""
    return [files for d, files in fake_qbit.deleted if d == digest]


def _journal(net) -> set[str]:  # noqa: F811
    folder = _cs(net).settings.data_dir / "race-copies"
    return {p.stem for p in folder.glob("*.json")} if folder.is_dir() else set()


def _audit(net, digest: str) -> list[str]:  # noqa: F811
    with _cs(net).db.connect() as conn:
        return [r[0] for r in conn.execute("SELECT action FROM audit WHERE detail = ? ORDER BY id", (digest,))]


def _race(net, account: str):  # noqa: F811
    return next((r for r in getattr(_cs(net), "_races", {}).values() if r.account == account), None)


def _offered(client, own: str) -> dict[str, Any] | None:
    row = {d["hash"]: d for d in _ask(client, own)["downloads"]}.get(own)
    return row if (row or {}).get("stream") and row["stream"]["ready"] else None


def _speeds(fake_qbit: PathQbit, by_tier: dict[str, str], speeds: dict[str, tuple[float, int]]) -> None:
    for tier, (speed, peers) in speeds.items():
        fake_qbit.speed[by_tier[tier]], fake_qbit.peers[by_tier[tier]] = speed, peers


# ------------------------------------------------------------------ item 1: rule 9 counts plays


def test_a_partner_b_streams_without_joining_is_never_paused_or_removed(net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Rule 9, member A/B, caps of 1. A's race holds a 720p and a 2160p partner. B, on the same title, streams both
    without joining either (Play on a title someone is fetching, ``hand_media``): B's player saves a position on each.
    A's own copy wins. Before: the 2160p copy was removed with its data at the decision and the 720p one paused as
    the reserve, under B's player. Now both are left as they are, and B's asks did no race work."""
    monkeypatch.setattr(race, "RACES_KEPT", 1)
    monkeypatch.setattr(race, "PENDING_KEPT", 1)
    a, b = _member(net, "member-a"), _member(net, "member-b")
    releases = _releases(a)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    _speeds(fake_qbit, by_tier, {"1080": (0.0, 3), "720": (0.0, 3), "2160": (0.0, 3)})
    own = _press(a, fake_qbit, releases[0])
    _ask(a, own)
    assert _until(lambda: len(fake_qbit.torrents) == 3, then=lambda: _ask(a, own)), "A's race has its partners"
    since = len(fake_qbit.calls)
    _ask(b, "")  # B's Play on the title: its answer hands B the partners' files
    for tier in ("720", "2160"):
        _watched(net, "member-b", by_tier[tier])
    assert fake_qbit.work(since) == [], "B's asks and plays do no race work"
    _speeds(fake_qbit, by_tier, {"1080": (6 * MB, 3), "720": (2 * MB, 3), "2160": (0.1 * MB, 3)})
    assert _until(lambda: _offered(a, own)), "A's own copy wins"
    assert _until(lambda: fake_qbit.torrents[by_tier["720"]]["downloaded"] >= NEED), "the 720p copy has its opening"
    assert _until(lambda: (r := _race(net, "member-a")) is None or r.ended or r.reserve is None), \
        "the race lets the copies B plays go"
    for tier in ("720", "2160"):
        assert fake_qbit.torrents[by_tier[tier]]["state"] == "downloading", f"B's {tier}p stream is left as it is"
        assert _deletes(fake_qbit, by_tier[tier]) == [], f"never removed under B: {tier}p"
    assert _until(lambda: _journal(net) == set()), "and the race no longer keeps them as its own"


# ------------------------------------------------------------------ item 2: copies left behind


def test_partners_left_by_a_restart_are_removed_and_nobody_elses_copy_is_touched(net, fake_qbit) -> None:  # noqa: F811
    """A restart mid-race forgets every race. Its partners stay in qBittorrent, untagged, downloading for nobody.
    They are now kept on disk (``race-copies``) and the kept-copy sweep's round removes each with its data, as Play's
    cancel does. The press's own copy (the page's add) and a partner another member joined since stay."""
    a, b = _member(net, "member-a"), _member(net, "member-b")
    releases = _releases(a)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    _speeds(fake_qbit, by_tier, {"1080": (0.2 * MB, 3), "720": (0.2 * MB, 3), "2160": (0.2 * MB, 3)})
    own = _press(a, fake_qbit, releases[0])
    _ask(a, own)
    assert _until(lambda: len(fake_qbit.torrents) == 3, then=lambda: _ask(a, own))
    joined = next(r for r in _releases(b) if r["tier"] == "2160")
    res = b.post("/api/torrents/from-result", json={"provider": joined["provider"], "magnet_url": joined["magnet_url"],
                                                   "title": joined["title"], "attest_rights": True})
    assert res.status_code == 201 and res.json()["joined"] is True

    async def restart() -> None:  # the process ends: its races and their looks are gone
        for r in _cs(net)._races.values():
            if r.task is not None:
                r.task.cancel()
        _cs(net)._races.clear()
        _cs(net)._race_pending.clear()

    net.client.portal.call(restart)
    # The fixture's media rows (made by whichever asks saw each copy) say mtime 0, older than any add: a library file,
    # whose files the removal rightly keeps (CI 3598: "remove-download" when the 720p's row existed in time). A
    # download's own files are newer than its add, as here.
    with _cs(net).db.connect() as conn:
        conn.execute("UPDATE media SET mtime = ? WHERE rel_path LIKE 'race/%'", (time.time() + 60,))
    sweep = getattr(race, "sweep_left", None)
    if sweep is not None:
        net.client.portal.call(sweep, _cs(net))
    _cs(net).qbit._read_cache.clear()
    assert by_tier["720"] not in fake_qbit.torrents, "the race's partner left behind is removed"
    assert _audit(net, by_tier["720"]) == ["cancel-download"], "with its data, as Play's cancel"
    assert own in fake_qbit.torrents and _deletes(fake_qbit, own) == [], "the press's own copy is the page's"
    assert by_tier["2160"] in fake_qbit.torrents and _deletes(fake_qbit, by_tier["2160"]) == [], \
        "the copy B joined is B's too: never touched"
    assert _journal(net) == set(), "nothing left on disk"


def test_the_sweep_and_the_race_s_own_cleanup_remove_a_partner_once(net, fake_qbit) -> None:  # noqa: F811
    """Round 3 (the desk, on CI 3598): a race that ends (``_end``) spawns its own removals while the sweep may be
    looking at the same partners; with qBittorrent's one-second read cache each could read the copy still listed
    after the other removed it. Both run at once here. Before: two removals and two audit rows per partner. Now one
    owner per removal (``_claim``): one delete, one ``cancel-download`` each."""
    releases = _releases(net.client)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    _speeds(fake_qbit, by_tier, {"1080": (0.1 * MB, 3), "720": (0.1 * MB, 3), "2160": (0.1 * MB, 3)})
    own = _press(net.client, fake_qbit, releases[0])
    _ask(net.client, own)
    assert _until(lambda: len(_journal(net)) == 2 and len(fake_qbit.torrents) == 3, then=lambda: _ask(net.client, own)), \
        "both partners listed and kept on disk"
    with _cs(net).db.connect() as conn:  # their own files, newer than their adds (not library files)
        conn.execute("UPDATE media SET mtime = ? WHERE rel_path LIKE 'race/%'", (time.time() + 60,))
    partners = [by_tier["720"], by_tier["2160"]]

    async def both() -> None:
        cs = _cs(net)
        await cs.qbit.torrents()  # the read the two paths share for a second
        r = _race(net, "admin")
        race._end(cs, r, drop=True)  # its own removals, spawned
        await race.sweep_left(cs)  # the sweep's round, at the same moment
        await asyncio.gather(*[t for t in list(race._tasks) if not t.done()], return_exceptions=True)

    net.client.portal.call(both)
    for digest in partners:
        assert _until(lambda d=digest: d not in fake_qbit.torrents), "removed"
        assert _audit(net, digest) == ["cancel-download"], f"one removal, with its data: {_audit(net, digest)}"
        assert _deletes(fake_qbit, digest) == [True], f"one delete, with its files: {_deletes(fake_qbit, digest)}"
    assert own in fake_qbit.torrents and _journal(net) == set()


def test_a_race_whose_look_fails_removes_its_partners(net, fake_qbit, monkeypatch, caplog) -> None:  # noqa: F811
    """An error in the race's own look ended the race with its partners left downloading. It ends as a left press
    does now: the partners go with their data, the press's own copy stays."""
    releases = _releases(net.client)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    _speeds(fake_qbit, by_tier, {"1080": (0.1 * MB, 3), "720": (0.1 * MB, 3), "2160": (0.1 * MB, 3)})
    own = _press(net.client, fake_qbit, releases[0])
    _ask(net.client, own)
    assert _until(lambda: len(fake_qbit.torrents) == 3, then=lambda: _ask(net.client, own))

    async def broken(state: Any, r: Any) -> None:
        raise RuntimeError("a look that fails")

    monkeypatch.setattr(race, "_look", broken)
    assert _until(lambda: set(fake_qbit.torrents) == {own}, then=lambda: _cs(net).qbit._read_cache.clear()), \
        "the partners go with the failed race"
    assert "race look failed" in caplog.text


# ------------------------------------------------------------------ item 3: hand_over and another member's join


def test_a_page_s_add_of_a_partner_b_joined_stays_a_join_and_never_cancels_b_s_copy(net, fake_qbit) -> None:  # noqa: F811
    """Rule 9. A's race added the 720p copy; B joined it. A's page then adds that copy itself (its next candidate).
    Before: the race handed it over, ``/from-result`` answered "added" and wrote A's row as a fresh add, so
    ``ownership``'s "since" started after B's join, and A's cancel deleted B's copy with its data. Now A's add is a
    join, and A's cancel leaves it."""
    a, b = _member(net, "member-a"), _member(net, "member-b")
    releases = _releases(a)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    _speeds(fake_qbit, by_tier, {"1080": (0.1 * MB, 3), "720": (0.1 * MB, 3), "2160": (0.1 * MB, 3)})
    own = _press(a, fake_qbit, releases[0])
    _ask(a, own)
    assert _until(lambda: len(fake_qbit.torrents) == 3, then=lambda: _ask(a, own))
    partner = next(r for r in releases if r["tier"] == "720")
    body = {"provider": partner["provider"], "magnet_url": partner["magnet_url"], "title": partner["title"],
            "attest_rights": True}
    assert b.post("/api/torrents/from-result", json=body).json()["joined"] is True
    res = a.post("/api/torrents/from-result", json=body)
    assert res.status_code == 201 and res.json()["joined"] is True, "A's add of a copy B joined is a join"
    assert a.post(f"/api/torrents/{by_tier['720']}/cancel").status_code == 204
    assert by_tier["720"] in fake_qbit.torrents and _deletes(fake_qbit, by_tier["720"]) == [], \
        "B's copy is never removed by A's cancel"


def test_guard_a_page_s_add_of_its_own_race_s_partner_is_still_its_own(net, fake_qbit) -> None:  # noqa: F811
    """Guard (passes before too): with nobody else on it, the page's add of a partner is still handed over (answered
    "added", so the page may cancel it), and its cancel removes it."""
    releases = _releases(net.client)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    _speeds(fake_qbit, by_tier, {"1080": (0.1 * MB, 3), "720": (0.1 * MB, 3), "2160": (0.1 * MB, 3)})
    own = _press(net.client, fake_qbit, releases[0])
    _ask(net.client, own)
    assert _until(lambda: len(fake_qbit.torrents) == 3, then=lambda: _ask(net.client, own))
    partner = next(r for r in releases if r["tier"] == "720")
    res = net.client.post("/api/torrents/from-result", json={
        "provider": partner["provider"], "magnet_url": partner["magnet_url"], "title": partner["title"],
        "attest_rights": True})
    assert res.json()["joined"] is False
    assert net.client.post(f"/api/torrents/{by_tier['720']}/cancel").status_code == 204
    assert by_tier["720"] not in fake_qbit.torrents


# ------------------------------------------------------------------ item 4: _switch and a reserve someone else holds


def test_a_dead_winner_never_hands_over_to_a_reserve_b_watched(net, fake_qbit) -> None:  # noqa: F811
    """Rule 9. A's own copy wins, the 720p partner waits paused as the reserve, and B's player saves a position on it.
    Then A's winner dies. Before: the race paused A's winner and pointed A's press at the reserve B holds ("Another
    copy took over"), which it could not resume. Now there is no hand-over: A's copy is left as it is, the reserve
    too, and the race lets it go."""
    releases = _releases(net.client)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    _speeds(fake_qbit, by_tier, {"1080": (6 * MB, 3), "720": (2 * MB, 3), "2160": (0.1 * MB, 3)})
    own = _press(net.client, fake_qbit, releases[0])
    _ask(net.client, own)
    assert _until(lambda: _offered(net.client, own)), "A's own copy wins"
    reserve = by_tier["720"]
    assert _until(lambda: fake_qbit.torrents.get(reserve, {}).get("state") == "stoppedDL"), "the reserve waits"
    _member(net, "member-b")
    _watched(net, "member-b", reserve)
    fake_qbit.peers[own], fake_qbit.speed[own] = 0, 0.0  # the winner dies
    assert _until(lambda: (r := _race(net, "admin")) is None or r.ended or r.switched is not None)
    r = _race(net, "admin")
    assert r is None or r.switched is None, "no hand-over to a copy B holds"
    assert fake_qbit.torrents[own]["state"] != "stoppedDL", "A's copy isn't paused"
    assert fake_qbit.torrents[reserve]["state"] == "stoppedDL" and _deletes(fake_qbit, reserve) == [], \
        "B's reserve is left as it is"
    row = {d["hash"]: d for d in _ask(net.client, own)["downloads"]}.get(own) or {}
    assert row.get("label") != race.SWITCHED


# ------------------------------------------------------------------ item 5: a shelved reserve stays paused


def test_a_force_start_switch_off_in_flight_never_restarts_the_shelved_reserve(net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """The press's own copy, force-started while its page waited, becomes the reserve. Its wait's end switches force
    start off in the background (``watch.force_now``) and had read the copy before the race paused it; its call
    landed after the pause, and qBittorrent 5.1 starts a stopped torrent on setForceStart either way. Before: the
    reserve downloaded on. Now it is paused again once the calls in flight have landed."""
    cs = _cs(net)
    releases = _releases(net.client)
    own = _press(net.client, fake_qbit, releases[0])
    assert _until(lambda: own in fake_qbit.torrents, then=fake_qbit._settle), "listed"
    fake_qbit.speed[own], fake_qbit.peers[own] = 0.5 * MB, 3
    t = fake_qbit.torrents[own]
    t.update(state="forcedDL", force_start=True, tags=watch.FORCED_TAG)
    r = race.Race("admin", "movie", "tt1375666", own)
    r.copies[own] = race.Copy(own, partner=False)
    r.reserve = own
    real_torrents, real_pause = cs.qbit.torrents, cs.qbit.pause

    async def run() -> None:
        stale = [dict(x) for x in await real_torrents()]  # the switch-off's read, before the pause
        gate, paused = asyncio.Event(), asyncio.Event()

        async def torrents(category: str | None = None) -> list[dict[str, Any]]:
            if not gate.is_set():
                gate.set()
                await paused.wait()  # its answer arrives just after the race's pause
                return stale
            return await real_torrents()

        async def pause(hashes: list[str]) -> None:
            await real_pause(hashes)
            paused.set()

        monkeypatch.setattr(cs.qbit, "torrents", torrents)
        monkeypatch.setattr(cs.qbit, "pause", pause)
        watch._force(cs, own, False)  # the wait's end, as Play's switch-off runs it
        await gate.wait()
        monkeypatch.setattr(cs.qbit, "torrents", real_torrents)  # the race's own reads see the swarm now
        await race._shelve(cs, r, own)
        await asyncio.gather(*[x for x in watch._forcing if not x.done()], return_exceptions=True)

    net.client.portal.call(run)
    assert fake_qbit.torrents[own]["state"] == "stoppedDL", f"the reserve stays paused: {fake_qbit.torrents[own]}"


def test_shelving_never_waits_on_another_copy_s_force_call(net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Round 3 (the desk's review of #205): ``_shelve`` waited on every force-start call in flight, a family
    download's included, up to FORCE_SETTLE, inside the race's look. It waits only on its own copy's now: here a
    family copy's call that never ends doesn't hold the shelving up."""
    monkeypatch.setattr(race, "FORCE_SETTLE", 30.0)
    cs = _cs(net)
    own = _press(net.client, fake_qbit, _releases(net.client)[0])
    assert _until(lambda: own in fake_qbit.torrents, then=fake_qbit._settle), "listed"
    r = race.Race("admin", "movie", "tt1375666", own)
    r.copies[own] = race.Copy(own, partner=False)
    r.reserve = own

    async def run() -> None:
        hung = asyncio.Event()
        other = asyncio.get_running_loop().create_task(hung.wait(), name="force:" + "ab" * 20)  # never ends
        watch._forcing.add(other)
        try:
            await asyncio.wait_for(race._shelve(cs, r, own), 5.0)
        finally:
            watch._forcing.discard(other)
            other.cancel()

    net.client.portal.call(run)
    assert fake_qbit.torrents[own]["state"] == "stoppedDL"


@needs_libtorrent
def test_a_tunnel_change_keeps_a_paused_engine_copy_paused(tmp_path) -> None:
    """The engine path (a race partner is an engine copy with the engine on): force start asks nothing there, and the
    race's pause is libtorrent's. But a tunnel change re-added every torrent unpaused (``_readd_all``), so a paused
    reserve fetched on after the VPN changed. It comes back paused now; a running copy comes back running."""
    import libtorrent as lt

    with swarm(tmp_path, [MiB]) as (run, made, _seeder, _tracker):
        e = run.engine
        key = e.add(torrent=made.torrent, magnet=None, save_path="", category="", play=True)
        until(lambda: (run.state / "resume" / f"{key}.resume").exists(), 30, what="its resume data")
        e.pause(key, True)  # the race's reserve, stopped (POST torrents/stop)
        until(lambda: e.entry(key).handle.status().flags & lt.torrent_flags.paused, 10, what="paused")
        before = e.entry(key).handle
        e._readd_all()  # the tunnel came back on a new interface
        assert e.entry(key).handle != before, "re-added from its resume data, as every torrent is"
        assert e.entry(key).handle.status().flags & lt.torrent_flags.paused, "and still paused"
        e.pause(key, False)
        until(lambda: not e.entry(key).handle.status().flags & lt.torrent_flags.paused, 10, what="resumed")
        e._readd_all()
        assert not e.entry(key).handle.status().flags & lt.torrent_flags.paused, "a running copy comes back running"


# ------------------------------------------------------------------ item 6: race task errors


def test_a_race_task_s_error_is_logged(net, caplog) -> None:  # noqa: F811
    """A race task's exception was never retrieved (no log line, asyncio's "never retrieved" at collection at best).
    It goes through the speed fixes' background helper now, which logs it."""
    caplog.set_level(logging.WARNING)

    async def run() -> None:
        async def boom() -> None:
            raise ValueError("a race removal that fails")

        task = race._spawn(boom())
        assert task is not None
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0)  # its done callback

    net.client.portal.call(run)
    assert any("a race removal that fails" in str(getattr(r, "error", "")) for r in caplog.records), caplog.text


def test_shutdown_never_waits_on_a_live_race_look(net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """A live race's look loops until the race ends, so the shutdown's drain always waited its whole ``wait``. It is
    cancelled now, and the drain ends with the work in flight."""
    monkeypatch.setattr(race, "IDLE_SECONDS", 600.0)  # a press still waited on: the race lives on
    releases = _releases(net.client)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    _speeds(fake_qbit, by_tier, {"1080": (0.1 * MB, 3), "720": (0.1 * MB, 3), "2160": (0.1 * MB, 3)})
    own = _press(net.client, fake_qbit, releases[0])
    _ask(net.client, own)
    assert _until(lambda: (r := _race(net, "admin")) is not None and r.task is not None,
                  then=lambda: _ask(net.client, own)), "the race looks"

    async def drain() -> None:
        await asyncio.wait_for(watch.drain_background(wait=30.0), 5.0)

    net.client.portal.call(drain)
    assert _race(net, "admin").task.done()


# ------------------------------------------------------------------ item 7: Back after a win


@pytest.mark.parametrize("case", ["partner-won", "partner-won-own-removed", "own-won"])
def test_back_after_a_win_reaches_the_winner(net, fake_qbit, case) -> None:  # noqa: F811
    """Play's Back (``/keep``: the page's own copy has data) after the race decided.
    - partner-won: the 720p partner won, the page's own copy is the paused reserve. Before: nothing reached the
      winner. Now it is kept (a ``kept-download`` row), as ``/keep`` keeps the page's own copy.
    - partner-won-own-removed: the page's own copy lost and was removed; ``/keep`` answers 409. Before: nothing
      reached the winner. Now it is kept the same way.
    - own-won: the page's own copy won and ``/keep`` kept it. Before: the race read it as dead, handed the press
      over to the reserve and force-started it. Now the reserve goes.
    Day 29 (owner P0, GET-AND-PLAY.md "Day 29: leaving the wait keeps downloading"): a kept copy goes on downloading;
    day 28 paused it, and the family read the paused copy on their return as broken."""
    speeds = {"partner-won": {"1080": (8 * MB, 1), "720": (3 * MB, 3), "2160": (0.1 * MB, 3)},
              "partner-won-own-removed": {"1080": (0.1 * MB, 3), "720": (3 * MB, 3), "2160": (2.5 * MB, 1)},
              "own-won": {"1080": (8 * MB, 2), "720": (2 * MB, 3), "2160": (0.1 * MB, 3)}}[case]
    releases = _releases(net.client)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    _speeds(fake_qbit, by_tier, speeds)
    own = _press(net.client, fake_qbit, releases[0])
    _ask(net.client, own)
    row = _until(lambda: _offered(net.client, own))
    assert row, "a copy wins"
    winner = own if case == "own-won" else by_tier["720"]
    assert row["stream"]["media"]["rel_path"].endswith(f"{winner}.mkv")
    reserve = {"partner-won": own, "partner-won-own-removed": by_tier["2160"], "own-won": by_tier["720"]}[case]
    assert _until(lambda: fake_qbit.torrents.get(reserve, {}).get("state") == "stoppedDL"), "the reserve waits"
    if case == "partner-won-own-removed":
        assert _until(lambda: own not in fake_qbit.torrents), "the page's own copy lost and went"
    answer = net.client.post(f"/api/torrents/{own}/keep")  # Back
    assert answer.status_code == (409 if case == "partner-won-own-removed" else 204)
    if case == "own-won":
        assert _until(lambda: reserve not in fake_qbit.torrents or fake_qbit.torrents[reserve]["state"] != "stoppedDL",
                      then=lambda: _cs(net).qbit._read_cache.clear())
        assert reserve not in fake_qbit.torrents, f"the reserve goes: {fake_qbit.torrents.get(reserve)}"
        assert not fake_qbit.torrents[own]["state"].startswith("stopped"), "the page's kept copy goes on downloading"
        return
    assert _until(lambda: _audit(net, winner) == ["kept-download"]), "the winner is kept, as Back keeps the page's own"
    assert not fake_qbit.torrents[winner]["state"].startswith("stopped"), "and goes on downloading"
    assert not fake_qbit.torrents[winner].get("force_start")
    if case == "partner-won":
        assert fake_qbit.torrents[own]["state"] == "stoppedDL" and _deletes(fake_qbit, own) == [], \
            "the page's own copy, the reserve, stays as the page kept it"
    else:
        assert _until(lambda: reserve not in fake_qbit.torrents), "the reserve goes"
    # CI 3598: a loser removed at the decision before qBittorrent listed it stays on disk for the sweep (its next round
    # in production, 60 s): wait for that effect, the sweep's round included, never for a fixed time.
    cs = _cs(net)
    assert _until(lambda: _journal(net) == set(),
                  then=lambda: (cs.qbit._read_cache.clear(), net.client.portal.call(race.sweep_left, cs))), _journal(net)
    assert all(d in (own, winner) for d in fake_qbit.torrents), "every other copy went"


def test_back_after_a_win_never_releases_a_winner_b_joined(net, fake_qbit) -> None:  # noqa: F811
    """The desk's review of item 7: A's race won with the 720p partner; B joined that copy and B's Play wait is
    forcing it. A presses Back. Before: Back released the winner's Play wait first (``play_released``), so B's own
    force-on undid itself and paused B's copy. Now a winner someone else took part in is neither released, paused nor
    kept by A's Back."""
    a, b = _member(net, "member-a"), _member(net, "member-b")
    releases = _releases(a)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    _speeds(fake_qbit, by_tier, {"1080": (8 * MB, 1), "720": (3 * MB, 3), "2160": (0.1 * MB, 3)})
    own = _press(a, fake_qbit, releases[0])
    _ask(a, own)
    winner = by_tier["720"]
    assert _until(lambda: _offered(a, own)), "a copy wins"
    assert _race(net, "member-a").winner == winner
    partner = next(r for r in releases if r["tier"] == "720")
    assert b.post("/api/torrents/from-result", json={
        "provider": partner["provider"], "magnet_url": partner["magnet_url"], "title": partner["title"],
        "attest_rights": True}).json()["joined"] is True
    stages = watch._play_stages(_cs(net))
    stages.setdefault(winner, {"added": time.monotonic()}).update(forced=True, released=False)  # B's Play wait
    assert a.post(f"/api/torrents/{own}/keep").status_code == 204  # A's Back
    assert _until(lambda: _race(net, "member-a").ended)
    net.client.portal.call(lambda: watch.drain_background(wait=5.0))
    assert not stages[winner].get("released"), "B's Play wait still owns its force-on"
    assert fake_qbit.torrents[winner]["state"] != "stoppedDL" and _deletes(fake_qbit, winner) == [], \
        "the copy B joined is neither paused nor removed"
    assert "kept-download" not in _audit(net, winner)


def test_the_journal_names_only_the_race_s_own_copies(net, fake_qbit) -> None:  # noqa: F811
    """While a race runs, the disk names its two partners only (never the page's own add), each with its account,
    and the files are the server's alone (0600)."""
    releases = _releases(net.client)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    _speeds(fake_qbit, by_tier, {"1080": (0.1 * MB, 3), "720": (0.1 * MB, 3), "2160": (0.1 * MB, 3)})
    own = _press(net.client, fake_qbit, releases[0])
    _ask(net.client, own)
    assert _until(lambda: len(_journal(net)) == 2, then=lambda: _ask(net.client, own))
    assert _journal(net) == {by_tier["720"], by_tier["2160"]}
    folder = _cs(net).settings.data_dir / "race-copies"
    for path in folder.glob("*.json"):
        assert json.loads(path.read_text())["account"] == "admin"
        assert path.stat().st_mode & 0o777 == 0o600
