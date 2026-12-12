"""Day 27 (docs/GET-AND-PLAY.md "Day 27: Get & play speed"): the causes production's real presses measured
(~/.local/state/clearstream/getplay-d27/REPORT.md), each confirmed on a real qBittorrent 5.1.0 in a private swarm
before it was fixed. Fakes model what that qBittorrent did; nothing is downloaded."""

from __future__ import annotations

import time
from typing import Any

import httpx
import pytest

from app import partial, transcode, watch
from tests.helpers import wait_until
from tests.test_local_index import net  # noqa: F401 - the local-index fixture
from tests.test_watch_pack_episode import (  # noqa: F401 - the imported fixtures
    AVAILABILITY,
    PACK,
    RELEASES,
    PackQbit,
    _fresh,
    _pack_choice,
    show,
)

PIECE = 64 * 1024
EPISODE_PIECES = 40


@pytest.fixture(autouse=True)
def _small(monkeypatch):
    monkeypatch.setattr(partial, "READY_BYTES", 24 * PIECE)
    monkeypatch.setattr(partial, "MIN_START_BYTES", 8 * PIECE)
    monkeypatch.setattr(partial, "PROBE_START_BYTES", 6 * PIECE)
    monkeypatch.setattr(transcode, "_partial_raw", transcode.OrderedDict())
    monkeypatch.setattr(partial, "_ranges", {})
    monkeypatch.setattr(watch, "FIRST_LAST_AGAIN", (0.05, 0.1), raising=False)


class LandingQbit(PackQbit):
    """A season pack downloading as qBittorrent 5.1.0 did on the Jetson's private swarm (2026-11-27): sequential,
    ``per_read`` pieces between two piece-map reads, and "first and last pieces first" puts each wanted file's ends
    ahead of that order, until a filePrio change lands (LAND after the call, on libtorrent's disk thread). From then
    on the ends wait their turn, though torrents/info still says ``f_l_piece_prio`` true, unless it was switched on
    again after the change had landed."""

    LAND = 0.03

    def __init__(self) -> None:
        super().__init__()
        self.have: set[int] = set()
        self.per_read = 2
        self.prio_at: float | None = None
        self.on_at: float | None = None
        self.forced: list[tuple[str, str]] = []  # torrents/setForceStart calls: (hashes, value)

    def ends_first(self, digest: str) -> bool:
        if not self.torrents[digest].get("f_l_piece_prio"):
            return False
        return self.prio_at is None or (self.on_at is not None and self.on_at >= self.prio_at + self.LAND)

    def order(self, digest: str) -> list[int]:
        wanted = [f for f in self.files[digest] if f["priority"] > 0]
        spans = [range(f["index"] * EPISODE_PIECES, (f["index"] + 1) * EPISODE_PIECES) for f in wanted]
        ends = [p for s in spans for p in (s[0], s[-1])] if self.ends_first(digest) else []
        return [p for p in [*ends, *(p for s in spans for p in s)] if p not in self.have]

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        form = dict(httpx.QueryParams(request.content.decode())) if request.method == "POST" else {}
        torrent = self.torrents.get(form.get("hashes", ""), {})
        if path.endswith("/setForceStart"):
            # As qBittorrent 5.1.0 does (the Jetson's test instance): either way, a stopped torrent starts.
            self.forced.append((form["hashes"], form["value"]))
            torrent.update(force_start=form["value"] == "true",
                           state="forcedDL" if form["value"] == "true" else "downloading")
            return httpx.Response(200)
        if path.endswith(("/addTags", "/removeTags")):
            tags = {t for t in str(torrent.get("tags") or "").split(", ") if t}
            tags = tags | {form["tags"]} if path.endswith("/addTags") else tags - {form["tags"]}
            torrent["tags"] = ", ".join(sorted(tags))
            return httpx.Response(200)
        if path.endswith("/stop"):
            torrent["force_start"] = False  # a stopped torrent reads not forced
        if path.endswith("/properties"):
            return httpx.Response(200, json={"piece_size": PIECE})
        if path.endswith("/pieceStates"):
            digest = request.url.params["hash"]
            self.have.update(list(dict.fromkeys(self.order(digest)))[: self.per_read])
            count = len(self.files[digest]) * EPISODE_PIECES
            return httpx.Response(200, json=[2 if p in self.have else 0 for p in range(count)])
        answer = super().handler(request)
        if path.endswith("/filePrio"):
            self.prio_at = time.monotonic()
        elif path.endswith("/toggleFirstLastPiecePrio"):
            digest = dict(httpx.QueryParams(request.content.decode()))["hashes"]
            if self.torrents.get(digest, {}).get("f_l_piece_prio"):
                self.on_at = time.monotonic()
        return answer


@pytest.fixture
def fake_qbit() -> LandingQbit:
    return LandingQbit()


def _mp4(path, size: int) -> None:
    """An MP4 laid out as most releases are: ftyp, the mdat, then the moov (its index) in the file's last piece."""
    path.parent.mkdir(parents=True, exist_ok=True)
    moov = 2048
    with path.open("wb") as fh:
        fh.write((24).to_bytes(4, "big") + b"ftypisom" + b"\x00" * 12)
        fh.write((size - 24 - moov).to_bytes(4, "big") + b"mdat")
        fh.seek(size - moov)
        fh.write(moov.to_bytes(4, "big") + b"moov" + b"\x00" * (moov - 8))


def _get_and_play_pack(client, fake_qbit, media_root) -> str:
    """Get & play of episode 3 out of a 3-episode MP4 pack, qBittorrent downloading it at once."""
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    assert client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "attest_rights": True}).status_code == 201
    size = EPISODE_PIECES * PIECE
    names = ["Crown.of.Embers.S02E01.mp4", "Crown.of.Embers.S02E02.mp4", "Crown.of.Embers.S02E03.mp4"]
    fake_qbit.files[digest] = [{"index": i, "name": f"{PACK}/{n}", "size": size, "progress": 0.0, "priority": 1}
                               for i, n in enumerate(names)]
    fake_qbit.torrents[digest] = {
        "hash": digest, "name": PACK, "state": "downloading", "progress": 0.0, "added_on": int(time.time()),
        "save_path": "/downloads", "content_path": f"/downloads/{PACK}", "size": 3 * size, "dlspeed": 4_000_000,
        "f_l_piece_prio": True, "num_seeds": 5, "num_leechs": 0,
    }
    _mp4(media_root / PACK / names[2], size)
    partial.gate_for(client.app.state.cs).warm = lambda pf: None  # no ffprobe: the bytes decide here
    return digest


def _wait(client, digest: str, **params: Any) -> dict[str, Any] | None:
    """Play's wait: an availability ask every 30 ms until the stream is ready (its row), a fresh piece map each."""
    def ask() -> dict[str, Any] | None:
        _fresh(client)
        partial.gate_for(client.app.state.cs).pieces._cache.clear()  # a fresh piece map each ask
        row = client.get(AVAILABILITY, params=params).json()["downloads"][0]
        return row if (row.get("stream") or {}).get("ready") else None

    return wait_until(ask, step=0.03) or None  # desk: the timing lint (a poll with a deadline, not a counted sleep)


def test_a_pack_episode_gets_its_index_first_so_it_is_ready_with_its_opening(show, fake_qbit, media_root) -> None:  # noqa: F811
    """Production (REPORT.md presses 32-36): the episode's opening was in by 51-91 s, but its last pieces, its index,
    arrived only with the whole file, so "ready" took 119-200 s or never came in 5 minutes. The real qBittorrent showed
    why: the file selection's filePrio, landing after "first and last pieces first", undid it (above)."""
    client = show.client
    digest = _get_and_play_pack(client, fake_qbit, media_root)
    ready = _wait(client, digest, hashes=digest)
    assert fake_qbit.priorities[0] == (digest, [0, 1], 0)  # only episode 3 is fetched
    episode = {p - 2 * EPISODE_PIECES for p in fake_qbit.have if p >= 2 * EPISODE_PIECES}
    assert ready is not None and EPISODE_PIECES - 1 in episode, "ready, with the index in"
    assert len(episode) <= 24 + 4, f"ready with its opening and its index, not the whole file ({len(episode)} pieces)"


def test_plays_own_copy_is_force_started_while_it_waits_and_back_in_the_queue_once_ready(
        show, fake_qbit, media_root) -> None:  # noqa: F811
    """Cause 4 (REPORT.md): every Play add sat "queued" first, and on the private swarm a Play add at the front of a
    full queue took a slot from one of the family's 3 active downloads. Force-started (per torrent), it took none.
    Only Play's own wait (its ask names the copy) forces it, once; a title sheet's look does not."""
    client = show.client
    digest = _get_and_play_pack(client, fake_qbit, media_root)
    _fresh(client)
    client.get(AVAILABILITY)  # a look that doesn't name the copy (a title sheet)
    # Review M2: a title sheet's ask names the downloads it tracks (a chooser Download, "Get missing episodes") too;
    # only Play's wait asks with plan=true.
    client.get(AVAILABILITY, params={"hashes": digest})
    assert _wait(client, digest, hashes=digest, plan="true") is not None
    # The calls run in the background; exactly one force and one release, so the looks above forced nothing.
    forced = [(digest, "true"), (digest, "false")]
    assert wait_until(lambda: fake_qbit.forced == forced), "forced once while waiting, released when ready"
    assert fake_qbit.forced == forced
    assert wait_until(lambda: fake_qbit.torrents[digest].get("tags") == ""), "tagged while forced, untagged after"


def _forced_wait(client, fake_qbit, media_root) -> str:
    """A Play wait whose copy has nothing yet (no pieces arrive): force-started and tagged by its first plan ask."""
    fake_qbit.per_read = 0
    digest = _get_and_play_pack(client, fake_qbit, media_root)
    _fresh(client)
    client.get(AVAILABILITY, params={"hashes": digest, "plan": "true"})
    assert wait_until(lambda: fake_qbit.torrents[digest].get("force_start") is True)
    assert fake_qbit.torrents[digest]["tags"] == watch.FORCED_TAG
    return digest


def test_a_copy_play_kept_paused_is_never_restarted_by_its_force_start(show, fake_qbit, media_root,  # noqa: F811
                                                                      monkeypatch) -> None:
    """Review M1: qBittorrent 5.1.0's setForceStart(false) starts a stopped torrent (checked on a real one). Back keeps
    the copy paused (/keep); 600 s later the wait's end switched force start off and resumed it, and the kept copy then
    downloaded whole (sweep_kept deletes only paused ones). Now nothing touches a stopped copy. Day 29: Back's keep no
    longer pauses (tests/test_d29_leave_keeps_downloading.py), so the copy is stopped here as one kept paused before
    day 29, or paused since in Downloads, is."""
    client = show.client
    digest = _forced_wait(client, fake_qbit, media_root)
    assert client.post(f"/api/torrents/{digest}/keep").status_code == 204
    fake_qbit.torrents[digest]["state"] = "stoppedDL"
    kept_at = len(fake_qbit.calls)
    monkeypatch.setattr(watch, "PLAY_STAGES_SECONDS", 0.0)  # the wait runs out at the next answer
    _fresh(client)
    client.get(AVAILABILITY, params={"hashes": digest, "plan": "true"})
    client.portal.call(watch.sweep_forced, client.app.state.cs)
    assert wait_until(lambda: fake_qbit.torrents[digest].get("tags") == ""), "its tag goes"
    assert fake_qbit.forced == [(digest, "true")], "never switched off, which would have started it"
    assert fake_qbit.torrents[digest]["state"] == "stoppedDL"
    assert not [p for p in fake_qbit.calls[kept_at:] if p.endswith(("/start", "/resume"))], "the kept copy: no start"


def _stopped(fake_qbit, digest: str) -> bool:
    return fake_qbit.torrents[digest]["state"] == "stoppedDL"


def test_back_then_a_play_wait_poll_leaves_the_kept_copy_stopped_and_let_go(show, fake_qbit, media_root) -> None:  # noqa: F811
    """Review B1 of #574 (day 38): Play's wait now starts its own stopped copy. A poll of the wait Back left (one in
    flight at Back) must not: the kept copy stays stopped, and Back's release stands (no force-on, no wake)."""
    client = show.client
    state = client.app.state.cs
    digest = _forced_wait(client, fake_qbit, media_root)
    assert client.post(f"/api/torrents/{digest}/keep").status_code == 204
    fake_qbit.torrents[digest]["state"] = "stoppedDL"
    kept_at = len(fake_qbit.calls)
    for _ in range(2):
        _fresh(client)
        client.get(AVAILABILITY, params={"hashes": digest, "plan": "true"})
        client.portal.call(watch.drain_background)
    assert _stopped(fake_qbit, digest)
    assert watch._play_stages(state)[digest]["released"] is True
    assert not [p for p in fake_qbit.calls[kept_at:] if p.endswith(("/start", "/resume"))], "the kept copy: no start"


def test_a_new_play_press_on_the_kept_copy_starts_it_and_ends_the_keep(show, fake_qbit, media_root) -> None:  # noqa: F811
    """The lead's round-2 rule: a new Play press is a fresh ask. Its /resume starts the copy Back kept and ends the
    keep, so when qBittorrent stops it again, that press's wait starts it again itself."""
    client = show.client
    state = client.app.state.cs
    digest = _forced_wait(client, fake_qbit, media_root)
    assert client.post(f"/api/torrents/{digest}/keep").status_code == 204
    fake_qbit.torrents[digest]["state"] = "stoppedDL"
    assert digest in watch.kept_held(state, {digest})
    assert client.post(f"/api/torrents/{digest}/resume").status_code == 204  # the new press
    assert not _stopped(fake_qbit, digest)
    assert watch.kept_held(state, {digest}) == set(), "the keep has ended"
    state._kept_asked = None
    assert watch.kept_held(state, {digest}) == set(), "and a restart remembers it"
    fake_qbit.torrents[digest]["state"] = "stoppedDL"
    _fresh(client)
    client.get(AVAILABILITY, params={"hashes": digest, "plan": "true"})
    assert wait_until(lambda: not _stopped(fake_qbit, digest)), "the new press's wait starts it again"


def test_a_restart_switches_off_force_start_left_on_by_a_wait_it_forgot(
        show, fake_qbit, media_root) -> None:  # noqa: F811
    """Review M3: the waits live in memory and qBittorrent keeps forcedDL across a restart, so a copy stayed outside the
    queue for good. The tag tells: ``sweep_forced`` (at start-up and each keep_sweeper round) releases a tagged copy no
    wait here holds, and leaves one a wait still holds."""
    client = show.client
    digest = _forced_wait(client, fake_qbit, media_root)
    state = client.app.state.cs
    assert client.portal.call(watch.sweep_forced, state) == [], "its wait still holds it"
    assert fake_qbit.torrents[digest]["force_start"] is True
    state._play_stages.clear()  # what a restart forgets
    _fresh(client)
    assert client.portal.call(watch.sweep_forced, state) == [digest]
    assert fake_qbit.forced[-1] == (digest, "false") and fake_qbit.torrents[digest]["tags"] == ""


def test_switching_force_start_off_runs_as_no_account(monkeypatch) -> None:
    """Review m1: the switch-off ran in the context of whichever request's answer ended the wait (another member's, or
    on beta a ``beta-`` agent's, which qBittorrent's guard refuses). It runs as no account; switching on stays the
    asking Play's own."""
    import asyncio
    import types

    from app.qbit import ACCOUNT

    seen: list[tuple[bool, str | None]] = []

    class Qbit:
        async def torrents(self) -> list[dict[str, Any]]:
            # A copy Play forced carries the tag (only those are switched off: never one forced by hand)
            return [{"hash": "e" * 40, "state": "forcedDL", "force_start": True, "progress": 0.1,
                     "tags": watch.FORCED_TAG}]

        async def force_start(self, hashes: list[str], value: bool = True) -> None:
            seen.append((value, ACCOUNT.get()))

        async def remove_tags(self, hashes: list[str], tag: str) -> None:
            pass

    state = types.SimpleNamespace(qbit=Qbit(), settings=None)

    async def run() -> None:
        ACCOUNT.set("beta-agent")
        watch._force(state, "e" * 40, False)
        await watch.drain_background()

    asyncio.run(run())
    assert seen == [(False, None)]


def test_the_ends_are_raised_again_when_a_cut_down_pack_still_reads_finished_at_1_s(monkeypatch) -> None:
    """Review m3: at 1 s qBittorrent may still say 100 % (the filePrio change wanting another episode hasn't landed);
    that try waits for the next instead of giving up."""
    import asyncio
    import types

    progress = iter([1.0, 0.2])
    toggles: list[str] = []

    class Qbit:
        async def torrents(self) -> list[dict[str, Any]]:
            return [{"hash": "f" * 40, "progress": next(progress), "f_l_piece_prio": True}]

        async def toggle_first_last_piece_prio(self, hashes: list[str]) -> None:
            toggles.append(hashes[0])

    asyncio.run(watch._first_last_again(types.SimpleNamespace(qbit=Qbit()), "f" * 40))
    assert toggles == ["f" * 40, "f" * 40], "off and on at the second try"


def test_someone_elses_whole_pack_never_gets_its_ends_switched(show, fake_qbit, media_root,  # noqa: F811
                                                              monkeypatch) -> None:
    """Review m4: joining a pack someone downloads whole raises the asked file (round 4), but its first/last-piece
    setting is theirs: never toggled, now or later."""
    from tests.test_accounts import create, member
    from tests.test_watch_pack_episode import _files, _torrent

    later: list[str] = []
    monkeypatch.setattr(watch, "_first_last_later", lambda state, digest: later.append(digest))
    client = show.client
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    plain = release["magnet_url"].split("&x.ep=")[0]
    assert client.post("/api/torrents/magnet", json={"magnet": plain, "attest_rights": True}).status_code == 201
    _torrent(fake_qbit, digest, state="downloading", added=time.time() - 60)
    fake_qbit.files[digest] = _files(["Crown.of.Embers.S02E01.mkv", "Crown.of.Embers.S02E02.mkv",
                                      "Crown.of.Embers.S02E03.mkv"])
    create(client)
    rowan = member(client)
    assert rowan.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "attest_rights": True}).json()["joined"]
    _fresh(client)
    rowan.get(AVAILABILITY, params={"hashes": digest, "plan": "true"})
    assert fake_qbit.priorities == [(digest, [2], 7)], "joined: the asked file raised"
    assert later == [] and fake_qbit.toggled == []


# ------------------------------------------------------------------ cause 2: a piece held by a slow peer

HELD = "d7" * 20
PIECES = 100
START = 1000.0  # the simulated monotonic clock at the add


class HeldSwarm:
    """One download whose pieces arrive in order, ``per_second`` a second from 1 s, its last piece (the index) at 1 s,
    but ``held`` sits with a slow peer until ``release`` while the rest races past (REPORT.md presses 9, 18, 19, 21,
    31, 37, 39, 40). Records any restart (stop, start): the private swarm showed one drops every peer for ~60 s."""

    def __init__(self, clock: Any, *, release: float = 200.0, per_second: float = 8) -> None:
        self.clock, self.release, self.per_second = clock, release, per_second
        self.held, self.calls = 5, []

    def arrives(self, p: int) -> float:
        if p == PIECES - 1:
            return 1.0
        return self.release if p == self.held else 1.0 + p // self.per_second

    async def piece_states(self, info_hash: str) -> list[int]:
        now = self.clock.t - START
        return [2 if self.arrives(p) <= now else 1 if p == self.held else 0 for p in range(PIECES)]

    async def torrents(self) -> list[dict[str, Any]]:
        return [{"hash": HELD, "num_seeds": 3, "num_leechs": 0, "dlspeed": 4_000_000, "total_size": PIECES * PIECE}]

    async def pause(self, hashes: list[str]) -> None:
        self.calls.append("stop")

    async def resume(self, hashes: list[str]) -> None:
        self.calls.append("start")


def _held_press(tmp_path, monkeypatch, swarm: HeldSwarm, clock: Any, *, seconds: int, speed: float = 4_000_000,
                ) -> tuple[float | None, float | None]:
    """A Get & play's wait, one availability ask a simulated second through the real ``partial.opening``: the second
    its stream first said ``held``, and the second it was ready (None: not within ``seconds``)."""
    import asyncio
    import types

    monkeypatch.setattr(partial, "time", types.SimpleNamespace(**{**vars(time), "monotonic": lambda: clock.t}))
    path = tmp_path / "film.mp4"
    _mp4(path, PIECES * PIECE)
    state = types.SimpleNamespace(qbit=swarm, settings=None)
    gate = partial.gate_for(state)
    gate.warm = lambda pf: None
    pf = partial.PartialFile(HELD, 0, path, PIECES * PIECE, 0, PIECE)
    watch.note_play_add(state, HELD)

    async def run() -> tuple[float | None, float | None]:
        held = None
        for second in range(seconds + 1):
            clock.t = START + second
            gate.pieces._cache.clear()
            found = await partial.opening(state, pf, speed)
            if found["held"] and held is None:
                held = float(second)
            if found["ready"]:
                return held, float(second)
        return held, None

    return asyncio.run(run())


def test_an_opening_one_piece_holds_is_called_held_after_30_s_and_nothing_restarts_it(tmp_path, monkeypatch) -> None:
    """Never strand a press: production's press 37 waited past 300 s on one piece while 70 % of the file came at 4 MB/s,
    and the page never started another copy, because the copy was fast. The stream now says ``held`` once its opening
    hasn't grown for 30 s while the download moves, and Play starts a copy alongside (app.js). The piece itself is left
    alone: restarting the torrent, the private swarm showed, dropped every peer for about a minute (94-98 s to ready,
    against 47 s without)."""
    clock = types_ns(t=START)
    swarm = HeldSwarm(clock)
    held, ready = _held_press(tmp_path, monkeypatch, swarm, clock, seconds=60)
    assert (held, ready) == (31.0, None), "the head stopped at piece 5 at 1 s: held from 31 s"
    assert swarm.calls == [], "no restart during the wait"


@pytest.mark.parametrize("case", ["slow but growing", "nothing arriving", "ready"])
def test_an_opening_that_grows_or_a_copy_that_is_still_is_not_held(tmp_path, monkeypatch, case) -> None:
    """A slow swarm whose opening still grows is the existing slow rule's (under 400 KB/s at 45 s); a copy with nothing
    arriving is the stalled rule's; a ready one is played."""
    clock = types_ns(t=START)
    swarm = HeldSwarm(clock, release=0.0 if case == "ready" else 200.0, per_second=1 / 10 if case != "ready" else 8)
    swarm.held = PIECES + 1 if case != "nothing arriving" else 5  # no held piece but the one asked
    held, ready = _held_press(tmp_path, monkeypatch, swarm, clock, seconds=50,
                              speed=0.0 if case == "nothing arriving" else 4_000_000)
    assert held is None
    if case == "ready":
        assert ready is not None


def types_ns(**kw: Any) -> Any:
    import types

    return types.SimpleNamespace(**kw)


# ------------------------------------------------------------------ cause 3: a weak Recommended copy


def _rel(name: str, tier: str, gb: float, seeders: int | None) -> dict[str, Any]:
    return {"title": name, "tier": tier, "size_bytes": int(gb * 2**30), "seeders": seeders, "languages": [],
            "english": True}


def _recommended(choices: list[dict[str, Any]]) -> str:
    return next(c["release"]["title"] for c in choices if c.get("recommended"))


def test_a_weak_recommended_copy_gives_way_to_a_far_healthier_one_at_most_a_tier_lower() -> None:
    """Production (REPORT.md presses 4 and 19): the Recommended copy had 5-7 seeders and died, over a copy with 72-143
    that then started in 22-24 s. Lead decision (ROADMAP): under 10 seeders, a copy in the same tier or one lower with
    5 times the seeders and at least 20 is recommended instead."""
    from app.releases import group

    # One tier lower.
    assert _recommended(group([_rel("a 1080p", "1080", 2, 7), _rel("b 720p", "720", 1.5, 143)])) == "b 720p"
    # The same tier: the small 6-seeder file led its tier (smallest first); the 60-seeder one leads now.
    choices = group([_rel("a 1080p small", "1080", 1.6, 6), _rel("b 1080p big", "1080", 2.4, 60)])
    assert _recommended(choices) == "b 1080p big"
    assert [r["title"] for r in choices[0]["alternates"]] == ["a 1080p small"], "the weak one is still offered"


def test_a_good_enough_recommended_copy_keeps_its_place() -> None:
    from app.releases import group

    assert _recommended(group([_rel("a 1080p", "1080", 2, 12), _rel("b 720p", "720", 1, 500)])) == "a 1080p"
    # < 5x on a file more than 60 % of the size (day 29: a much smaller file with 3x is "far healthier", see below)
    assert _recommended(group([_rel("a 1080p", "1080", 2, 5), _rel("b 720p", "720", 1.5, 24)])) == "a 1080p"
    assert _recommended(group([_rel("a 1080p", "1080", 2, 3), _rel("b 720p", "720", 1, 4)])) == "a 1080p"  # < 20
    # Two tiers lower, a cam, or a higher tier never take its place.
    assert _recommended(group([_rel("a 1080p", "1080", 2, 6), _rel("b sd", "sd", 1, 900)])) == "a 1080p"
    assert _recommended(group([_rel("a 1080p", "1080", 2, 6), _rel("cam", "cam", 1, 900)])) == "a 1080p"
    # Lead decision (day 27): unknown quality is never swapped in: not one tier below an sd lead, nor within its tier.
    assert _recommended(group([_rel("a sd", "sd", 1, 6), _rel("b unknown", "unknown", 1, 900)])) == "a sd"
    weak = group([_rel("a unknown small", "unknown", 1, 6), _rel("b unknown big", "unknown", 2, 900)])
    assert _recommended(weak) == "a unknown small"
    assert _recommended(group([_rel("a 1080p", "1080", 2, 6), _rel("b 2160p", "2160", 30, 900)])) == "a 1080p"


def test_a_weak_bigger_recommended_copy_gives_way_to_a_lighter_healthy_one() -> None:
    """Day 29, the owner: Riptide "picks bigger files with less seeders sometimes". The real-download measures
    (copy-rank-d29/analyse.py) had a 2.0 GB 1080p with 6 seeders lead over a 0.83 GB 720p with 25 (4x, under the 5x
    bar): 61-162 s to ready. A copy with 3x the seeders and at least 20 on a file at most 60 % of the size now leads,
    as one with 5x does."""
    from app.releases import group

    assert _recommended(group([_rel("a 1080p", "1080", 2.01, 6), _rel("b 720p", "720", 0.83, 25)])) == "b 720p"
    assert _recommended(group([_rel("a 1080p", "1080", 2, 5), _rel("b 720p", "720", 1, 24)])) == "b 720p"


def test_a_lighter_copy_needs_the_seeders_too() -> None:
    """Guard (passes before): the size clause never reaches past the day-27 rule's other bars."""
    from app.releases import group

    # The lead is not weak (10+), even for a much smaller file with far more.
    assert _recommended(group([_rel("a 1080p", "1080", 2, 10), _rel("b 720p", "720", 0.5, 29)])) == "a 1080p"
    # Under 3x, under 20, or a size the lookup didn't give.
    assert _recommended(group([_rel("a 1080p", "1080", 2, 8), _rel("b 720p", "720", 0.5, 23)])) == "a 1080p"
    assert _recommended(group([_rel("a 1080p", "1080", 2, 6), _rel("b 720p", "720", 0.5, 19)])) == "a 1080p"
    no_size = {**_rel("b 720p", "720", 1, 25), "size_bytes": None}
    assert _recommended(group([_rel("a 1080p", "1080", 2, 6), no_size])) == "a 1080p"
    # Two tiers lower stays out.
    assert _recommended(group([_rel("a 1080p", "1080", 2, 6), _rel("b sd", "sd", 0.5, 60)])) == "a 1080p"


# ------------------------------------------------------------------ a member's own finished pack episode

CUT = "c7" * 20
CUT_PACK = "Show.Name.S01.1080p.WEB-GRP"


def _cut_pack(authed, fake_qbit, media_root, adder) -> Any:
    """``adder``'s Get & play cut a season pack down to episode 2, which is now in: qBittorrent reads it 100 %."""
    magnet = f"magnet:?xt=urn:btih:{CUT}&dn={CUT_PACK}"
    assert adder.post("/api/torrents/magnet", json={"magnet": magnet, "attest_rights": True}).status_code == 201
    names = ["Show.Name.S01E01.mkv", "Show.Name.S01E02.mkv"]
    fake_qbit.torrents[CUT] = {"hash": CUT, "name": CUT_PACK, "state": "uploading", "progress": 1.0, "size": 3000,
                               "added_on": int(time.time()) - 60, "save_path": "/downloads",
                               "content_path": f"/downloads/{CUT_PACK}"}
    fake_qbit.files[CUT] = [{"index": i, "name": f"{CUT_PACK}/{n}", "size": 3000, "progress": float(i),
                             "priority": i} for i, n in enumerate(names)]
    episode = media_root / CUT_PACK / names[1]
    episode.parent.mkdir(parents=True, exist_ok=True)
    episode.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 2996)
    authed.app.state.cs.indexer.scan()
    _fresh(authed)
    return episode


def _members(authed) -> tuple[Any, Any]:
    from tests.test_accounts import create, member

    create(authed, "member-a")
    create(authed, "member-b")
    return member(authed, "member-a"), member(authed, "member-b")


def _removal(authed) -> tuple[str, str]:
    """Who removed the pack, and how: the cancel route's own audit row (cancel-download: with its files)."""
    with authed.app.state.cs.db.connect() as conn:
        row = conn.execute("SELECT username, action FROM audit WHERE action IN ('cancel-download', 'remove-download') "
                           "ORDER BY id DESC LIMIT 1").fetchone()
    return (row["username"], row["action"])


def _media_rows(authed) -> int:
    with authed.app.state.cs.db.connect() as conn:
        return conn.execute("SELECT count(*) FROM media WHERE rel_path LIKE ?", (f"{CUT_PACK}/%",)).fetchone()[0]


def test_a_member_cancels_their_own_finished_pack_episode(authed, fake_qbit, media_root) -> None:
    """The measurement team (REPORT.md, "Anything that looked wrong" 2): a cut-down pack reads 100 % once its episode is
    in, so its own member's cancel answered 409. Now it goes, with its files, like an unfinished copy of theirs."""
    a, b = _members(authed)
    episode = _cut_pack(authed, fake_qbit, media_root, a)
    assert _media_rows(authed) == 1
    assert b.post(f"/api/torrents/{CUT}/cancel").status_code == 409, "someone else's: never"
    assert CUT in fake_qbit.torrents
    assert a.post(f"/api/torrents/{CUT}/cancel").status_code == 204
    assert CUT not in fake_qbit.torrents and _removal(authed) == ("member-a", "cancel-download")  # with its files
    assert _media_rows(authed) == 0, "the library row went with the file"
    del episode


@pytest.mark.parametrize("other", ["joined", "played"])
def test_a_finished_pack_episode_someone_else_used_keeps_its_files_with_the_same_answer(
        authed, fake_qbit, media_root, other) -> None:
    """Member A/B: if B joined A's pack or has a position in its episode, A's cancel leaves it all as it is (review m5:
    removing the download stopped B's seeding and took B's entry), and answers A exactly as when nobody did (rule 9)."""
    a, b = _members(authed)
    _cut_pack(authed, fake_qbit, media_root, a)
    if other == "joined":  # B's Play on the same copy joins it
        magnet = f"magnet:?xt=urn:btih:{CUT}&dn={CUT_PACK}"
        assert b.post("/api/torrents/magnet", json={"magnet": magnet, "attest_rights": True}).status_code == 201
    else:
        with authed.app.state.cs.db.connect() as conn:
            media_id = conn.execute("SELECT id FROM media WHERE rel_path LIKE ?", (f"{CUT_PACK}/%",)).fetchone()[0]
            conn.execute("INSERT INTO user_playback (username, media_id, position, duration, updated_at) "
                         "VALUES ('member-b', ?, 300, 2400, ?)", (media_id, time.time()))
    _fresh(authed)
    answer = a.post(f"/api/torrents/{CUT}/cancel")
    assert (answer.status_code, answer.content) == (204, b"")
    assert CUT in fake_qbit.torrents, "the download stays, still seeding"
    with authed.app.state.cs.db.connect() as conn:
        assert not conn.execute("SELECT 1 FROM audit WHERE action IN ('cancel-download', 'remove-download')").fetchone()
    assert _media_rows(authed) == 1, "B's episode stays in the library"


def test_a_finished_film_is_still_not_a_members_to_cancel(authed, fake_qbit, media_root) -> None:
    a, _ = _members(authed)
    _cut_pack(authed, fake_qbit, media_root, a)
    for f in fake_qbit.files[CUT]:
        f.update(priority=1, progress=1.0)  # every file wanted and in: a whole download, the library's now
    _fresh(authed)
    assert a.post(f"/api/torrents/{CUT}/cancel").status_code == 409
    assert CUT in fake_qbit.torrents


def test_back_during_a_force_on_in_flight_undoes_the_force() -> None:
    """Review of the fixes (m-A): Play's first plan ask reads the copy running and sends force start on; Back's /keep
    lands between the read and the call. The force-on now sees the release and undoes itself: force start off, and its
    tag goes. Day 29 (owner P0): never paused again, as Back's keep no longer pauses (the copy goes on downloading)."""
    import asyncio
    import types

    digest = "ab" * 20
    calls: list[tuple[str, Any]] = []
    state = types.SimpleNamespace(settings=types.SimpleNamespace(qbit_automation=True))

    class Qbit:
        async def torrents(self) -> list[dict[str, Any]]:
            return [{"hash": digest, "state": "downloading", "progress": 0.1, "force_start": False, "tags": ""}]

        async def add_tags(self, hashes: list[str], tag: str) -> None:
            calls.append(("tag", tag))

        async def force_start(self, hashes: list[str], value: bool) -> None:
            calls.append(("force", value))
            if value:
                watch.play_released(state, digest)  # Back's /keep lands while the force-on is in flight

        async def pause(self, hashes: list[str]) -> None:
            calls.append(("pause", None))

        async def remove_tags(self, hashes: list[str], tag: str) -> None:
            calls.append(("untag", tag))

    state.qbit = Qbit()
    watch._play_stages(state)[digest] = {"added": time.monotonic(), "forced": True}
    asyncio.run(watch.force_now(state, digest, True))
    assert calls == [("tag", watch.FORCED_TAG), ("force", True), ("force", False), ("untag", watch.FORCED_TAG)], calls


def test_the_sweep_s_release_never_pauses_a_copy_whose_wait_ran_out() -> None:
    """The sweep releases a stale wait's copy (``back=False``): only Back's release makes a force-on pause it again."""
    import types

    digest = "cd" * 20
    state = types.SimpleNamespace()
    watch._play_stages(state)[digest] = {"added": 0.0, "forced": True}
    watch.play_released(state, digest, back=False)
    assert watch._play_stages(state)[digest] == {"added": 0.0, "forced": False, "released": False}
    watch.play_released(state, digest)
    assert watch._play_stages(state)[digest]["released"] is True


def test_a_copy_forced_by_hand_is_never_switched_off_at_a_wait_s_end() -> None:
    """Review of the fixes (n-A): an admin who forced a Play copy by hand in qBittorrent's UI keeps it forced: only a
    copy carrying FORCED_TAG is switched off."""
    import asyncio
    import types

    calls: list[Any] = []

    class Qbit:
        async def torrents(self) -> list[dict[str, Any]]:
            return [{"hash": "f" * 40, "state": "forcedDL", "force_start": True, "progress": 0.1, "tags": "mine"}]

        async def force_start(self, hashes: list[str], value: bool = True) -> None:
            calls.append(value)

    asyncio.run(watch.force_now(types.SimpleNamespace(qbit=Qbit()), "f" * 40, False))
    assert calls == []
