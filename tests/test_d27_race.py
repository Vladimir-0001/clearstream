"""Day 27, the race team (docs/GET-AND-PLAY.md "Day 27: racing copies from the press"; app/race.py): the server
races the press's copy against up to two more from the account's own lookup, plays the first ready copy that looks
sustainable, keeps the runner-up paused as a reserve and removes the rest, watches the winner after the win, and
never touches a copy another account took part in. qBittorrent is a fake swarm: each copy downloads at the speed and
with the peers the test sets; the opening is "ready" once 8 MiB are in. Nothing is downloaded."""

from __future__ import annotations

import time
from typing import Any

import httpx
import pytest

from app import partial
from tests.helpers import screen
from tests.playnow_qbit import TimedQbit
from tests.test_local_index import RICH, URL, net  # noqa: F401 - the local-index fixture

try:
    from app import race
except ImportError:  # before the change: every test below fails on what the press does, not on this import
    race = None

AVAIL = "/api/entertainment/availability/movie/tt1375666"
MB = 1024 * 1024
NEED = 8 * MB
SIZE = 2 * 2**30
GRACE = 4.0  # race.READY_GRACE here
RACE_OFF = {"test_with_the_flag_off_no_race_code_runs_and_qbittorrent_sees_one_add"}  # CLEARSTREAM_RACE's default


class VirtualClock:
    """Monotonic clock proxy for ``app.race`` and ``SwarmQbit``: starts at real monotonic time (so dataclass
    ``default_factory=time.monotonic`` fields agree at creation) and advances deterministically via ``advance()``
    without sleeping."""

    def __init__(self) -> None:
        self._real = time.monotonic
        self.offset = 0.0

    def monotonic(self) -> float:
        return self._real() + self.offset

    def advance(self, seconds: float) -> None:
        self.offset += seconds

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


def install_race_clock(monkeypatch: pytest.MonkeyPatch, fake_qbit: SwarmQbit) -> VirtualClock:
    """Bind ``app.race`` and ``fake_qbit`` to one shared ``VirtualClock`` (zero real-time sleeps)."""
    clock = VirtualClock()
    if race is not None:
        monkeypatch.setattr(race, "time", clock)
    fake_qbit.clock = clock.monotonic
    return clock


class SwarmQbit(TimedQbit):
    """TimedQbit (the add, the queue, the file details) whose downloading copies fetch at ``speed`` bytes/s from
    ``peers`` connected peers, both set per copy by the test: ``downloaded`` and ``progress`` grow between reads."""

    def __init__(self) -> None:
        super().__init__(list_delay=0.02, tracker_meta=0.05)
        self.speed: dict[str, float] = {}
        self.peers: dict[str, int] = {}
        self.read_at: dict[str, float] = {}
        self.touched: list[tuple[str, str]] = []  # (setForceStart | addTags | removeTags, hash)
        self.clock = time.monotonic

    def slot_free(self, digest: str) -> bool:
        """A download slot for ``digest``: forced copies don't count toward ``max_active`` (as in qBittorrent)."""
        running = sum(1 for h, t in self.torrents.items() if h != digest and not t.get("force_start")
                      and t["state"] in {"downloading", "metaDL", "stalledDL"})
        return running < self.max_active

    def handler(self, request: httpx.Request) -> httpx.Response:
        action = request.url.path.rsplit("/", 1)[-1]
        if action in {"setForceStart", "addTags", "removeTags"}:  # the speed fixes' force start (watch.force_now)
            form = dict(httpx.QueryParams(request.content.decode()))
            for digest in form.get("hashes", "").split("|"):
                self.touched.append((action, digest))
                t = self.torrents.get(digest)
                if t is None:
                    continue
                if action == "setForceStart":
                    t["force_start"] = form.get("value") == "true"
                    if t["force_start"]:
                        t["state"] = "forcedDL"  # out of the queue (the speed team's swarm: forcedDL in about 2 s)
                    elif t["state"] == "forcedDL":
                        t["state"] = "downloading" if self.slot_free(digest) else "queuedDL"
                else:
                    tags = {x for x in str(t.get("tags") or "").split(",") if x}
                    tags = tags | {form["tags"]} if action == "addTags" else tags - {form["tags"]}
                    t["tags"] = ",".join(sorted(tags))
            return httpx.Response(200)
        if action in {"start", "stop"}:  # qBittorrent 5.1 on the Jetson: stop clears force start; a start waits
            form = dict(httpx.QueryParams(request.content.decode()))  # queued while the active slots are taken
            answer = super().handler(request)
            for digest in form.get("hashes", "").split("|"):
                t = self.torrents.get(digest)
                if t is not None:
                    t["force_start"] = False
                    if action == "start" and not self.slot_free(digest):
                        t["state"] = "queuedDL"
            return answer
        if request.url.path == "/api/v2/torrents/info":
            self._settle()
            now = self.clock()
            for digest, t in self.torrents.items():
                last = self.read_at.get(digest, now)
                self.read_at[digest] = now
                if t["state"] in {"downloading", "forcedDL"}:
                    got = min(SIZE, float(t.get("downloaded", 0)) + self.speed.get(digest, 0.0) * (now - last))
                    t.update(downloaded=got, progress=got / SIZE, dlspeed=int(self.speed.get(digest, 0.0)),
                             num_seeds=self.peers.get(digest, 0), num_leechs=0, size=SIZE)
        return super().handler(request)


@pytest.fixture
def fake_qbit() -> SwarmQbit:
    return SwarmQbit()


@pytest.fixture(autouse=True)
def _quick(request, monkeypatch, net):  # noqa: F811
    """CLEARSTREAM_RACE on (off, the default, for the tests in RACE_OFF); the race's seconds scaled down; every
    downloading copy's opening is ready once NEED is in (no files). Day 28 round 3: the partners start at the first
    ask, as the race did before it was lazy (``LAZY_BYTES`` never reached); tests/test_d28_race_lazy.py sets the real
    rule."""
    monkeypatch.setattr(net.client.app.state.cs.settings, "race", request.node.name not in RACE_OFF, raising=False)
    if race is not None:
        for name, value in {"RATE_WINDOW": 3.0, "RATE_SPAN": 1.5, "READY_GRACE": GRACE, "TICK": 0.1,
                            "WEAK_SECONDS": 1.5, "DEAD_SECONDS": 1.5, "IDLE_SECONDS": 3.0, "ORPHAN_SECONDS": 0.3,
                            "FALLBACK_RATE": 1_000_000, "LAZY_BYTES_AT": 0.0, "LAZY_BYTES": float("inf")}.items():
            monkeypatch.setattr(race, name, value, raising=False)
    db = net.client.app.state.cs.db

    def media_id(digest: str) -> int:
        with db.connect() as conn:
            conn.execute("INSERT OR IGNORE INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                         "VALUES(0, ?, 'Inception', 'video', 'video/x-matroska', ?, 0, 0)", (f"race/{digest}.mkv", SIZE))
            return int(conn.execute("SELECT id FROM media WHERE rel_path = ?", (f"race/{digest}.mkv",)).fetchone()[0])

    async def stream_option(state: Any, torrent: dict[str, Any], username: str, *, film: bool = True,
                            focus: bool = False) -> dict | None:
        got = float(torrent.get("downloaded") or 0)
        digest = str(torrent["hash"]).lower()
        return {"media": {"id": media_id(digest), "size": SIZE, "rel_path": f"race/{digest}.mkv", "title": "Inception"},
                "position": 0, "duration": 0, "ready": got >= NEED, "fraction": got / SIZE, "need_bytes": NEED}

    monkeypatch.setattr(partial, "stream_option", stream_option)


def _press(client, fake_qbit, release: dict[str, Any]) -> str:
    res = client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "title": release["title"],
        "attest_rights": True})
    assert res.status_code == 201, res.text
    return res.json()["info_hash"].lower()


def _ask(client, digest: str, plan: bool = True) -> dict[str, Any]:
    client.app.state.cs.qbit._read_cache.clear()  # qBittorrent's one-second read cache: each ask sees the swarm now
    params = {"hashes": digest, **({"plan": "true"} if plan else {})}
    return client.get(AVAIL, params=params).json()


def _releases(client) -> list[dict[str, Any]]:
    data = client.get(URL, params={"wait": 5}).json()
    rec = next(c for c in data["choices"] if c.get("recommended"))
    return [rec["release"], *[r for c in data["choices"] if not c.get("recommended") for r in [c["release"]]]]


def _hash(release: dict[str, Any]) -> str:
    return release["magnet_url"].split("btih:")[1][:40].lower()


def _until(check, seconds: float = 12.0, step: float = 0.1, then=None):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if then is not None:
            then()
        found = check()
        if found:
            return found
        time.sleep(step)
    return None


def _start(net, fake_qbit, speeds: dict[str, tuple[float, int]]) -> tuple[str, dict[str, str]]:  # noqa: F811
    """Get & play of the Recommended copy, its page asking as Play does; ``speeds``: by tier, (bytes/s, peers)."""
    releases = _releases(net.client)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    for tier, (speed, peers) in speeds.items():
        fake_qbit.speed[by_tier[tier]], fake_qbit.peers[by_tier[tier]] = speed, peers
    own = _press(net.client, fake_qbit, releases[0])
    assert own == by_tier["1080"]
    _ask(net.client, own)
    return own, by_tier


def test_three_copies_race_from_the_press_and_a_one_peer_burst_loses_to_a_steady_copy(
        net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """One peer sends a good burst, then drops. The press's own copy (1080p) bursts at 8 MB/s from one peer and has
    its opening first; the 720p copy, from 3 peers at 3 MB/s, has it a moment later and wins. The 1080p copy is kept
    paused as the reserve with its opening; the 2160p copy, still far from its opening, is removed with its data at
    once."""
    clock = install_race_clock(monkeypatch, fake_qbit)
    own, tier = _start(net, fake_qbit, {"1080": (8 * MB, 1), "720": (3 * MB, 3), "2160": (0.2 * MB, 3)})
    assert _until(lambda: len(fake_qbit.added_links) == 3, step=0.02, then=lambda: _ask(net.client, own)), \
        "two more copies of the same title join the press's own from the start"
    assert _until(lambda: len(fake_qbit.torrents) == 3 and all(
        t["state"] in {"downloading", "forcedDL"} for t in fake_qbit.torrents.values()),
        step=0.02, then=lambda: _ask(net.client, own))
    partners = [f for f in fake_qbit.added_links[1:]]
    assert all(f.get("addToTopOfQueue") != ["true"] for f in partners), "partners never jump the family's queue"
    assert {h for h, _ in fake_qbit.top} == {own}, "nor are they moved up: only the press's own copy is"
    seen: list[dict[str, Any]] = []

    def played():
        clock.advance(0.4)
        rows = _ask(net.client, own)["downloads"]
        seen.append({d["hash"]: d for d in rows})
        row = seen[-1].get(own)
        return row if (row or {}).get("stream") and row["stream"]["ready"] else None

    row = _until(played, step=0.02)
    assert row is not None, "a copy wins"
    assert all(set(s) <= {own} for s in seen), "the page sees one copy for the press: the partners' rows stay out"
    assert any(own in s and s[own]["progress"] * SIZE >= NEED and not s[own]["stream"] for s in seen), \
        "the bursting copy's opening was in first, and not offered while its one peer couldn't be trusted"
    assert row["stream"]["media"]["rel_path"].endswith(f"{tier['720']}.mkv"), "the steady 720p copy plays"
    assert _until(lambda: tier["2160"] not in fake_qbit.torrents, step=0.02), "the third copy is removed at once"
    assert _until(lambda: fake_qbit.torrents[own]["state"] == "stoppedDL", step=0.02), "the burst copy waits, paused, as reserve"
    assert fake_qbit.torrents[own]["downloaded"] >= NEED, "with its opening on disk"
    def removed() -> list[str]:
        with net.client.app.state.cs.db.connect() as conn:
            return [r[0] for r in conn.execute("SELECT action FROM audit WHERE detail = ?", (tier["2160"],))]

    # Desk (CI 3511): the row is written after the removal, in the background; wait for it, as for every audit row
    assert _until(lambda: removed() == ["cancel-download"], step=0.02), f"the third copy's data went, as Play's cancel does: {removed()}"


def test_a_lone_copy_without_a_steady_rate_still_plays_after_the_grace(net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Never stranded: no copy looks sustainable (each has one peer), so the first ready one plays READY_GRACE
    after its opening, and the others go."""
    clock = install_race_clock(monkeypatch, fake_qbit)
    own, tier = _start(net, fake_qbit, {"1080": (6 * MB, 1), "720": (0.1 * MB, 1), "2160": (0.1 * MB, 1)})
    assert _until(lambda: fake_qbit.torrents.get(own, {}).get("state") in {"downloading", "forcedDL"},
                  then=lambda: _ask(net.client, own))
    started = clock.monotonic()

    def _ready_after_step():
        clock.advance(0.4)
        r = {d["hash"]: d for d in _ask(net.client, own)["downloads"]}.get(own)
        return r if r and (r.get("stream") or {}).get("ready") else None

    row = _until(_ready_after_step, step=0.02)
    assert row and row["stream"]["media"]["rel_path"].endswith(f"{own}.mkv"), "the press's own copy plays"
    waited_ms = round((clock.monotonic() - started) * 1000)  # desk: whole milliseconds (the timing lint)
    assert waited_ms >= round((GRACE - 1.5) * 1000), f"after the grace, not at its opening ({waited_ms} ms)"


def test_copies_all_ready_before_their_rate_is_known_wait_for_it() -> None:
    """Found in the promise gate (sandbox, 4.5 s): all three copies had their opening before RATE_SPAN of samples, and
    the race took the first without knowing whether any keeps up. It waits until each rate is known (or the grace)."""
    r = race.Race("a", "movie", "tt1", "aa" * 20)
    for i, digest in enumerate(["aa" * 20, "bb" * 20, "cc" * 20]):
        c = r.copies[digest] = race.Copy(digest, partner=i > 0)
        c.ready_at, c.peers, c.bitrate = 100.0, 1 if i == 0 else 3, 1_000_000
        c.samples.extend([(99.0, 0.0), (100.0, 4e6 if i == 0 else 2e6)])
    r.filled = True
    assert race.judge(r, 100.5) is None, "no rate known yet: not judged"
    for i, c in enumerate(r.copies.values()):
        c.samples.append((100.0 + race.RATE_SPAN, (4e6 if i == 0 else 2e6) * (1 + race.RATE_SPAN)))
    assert race.judge(r, 100.0 + race.RATE_SPAN) == "bb" * 20, "the first steady one, not the one-peer burst"


def test_after_the_win_a_weak_winner_resumes_the_reserve_and_a_dead_one_hands_the_press_over(
        net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """The post-win watch. The press's own copy wins (steady, 3 peers); the 720p copy fills its opening and waits
    paused. The viewer plays on while the winner slows below the film's bitrate: its lead shrinks, so the reserve is
    resumed. Then the winner loses every peer: the reserve becomes the press's copy at the same film time, with the
    server's words, and the dead one is paused and kept."""
    clock = install_race_clock(monkeypatch, fake_qbit)
    # Drive _look() exclusively via manual _tick_look() so background _watch() ticks never race with it.
    monkeypatch.setattr(race, "TICK", 3600.0)
    own, tier = _start(net, fake_qbit, {"1080": (6 * MB, 3), "720": (2 * MB, 3), "2160": (0.1 * MB, 3)})
    assert _until(lambda: len(fake_qbit.torrents) == 3 and all(
        t["state"] in {"downloading", "forcedDL"} for t in fake_qbit.torrents.values()),
        step=0.02, then=lambda: _ask(net.client, own))

    def _win_step():
        clock.advance(0.4)
        r = {d["hash"]: d for d in _ask(net.client, own)["downloads"]}.get(own)
        return r if r and (r.get("stream") or {}).get("ready") else None

    row = _until(_win_step, step=0.02)
    assert row and row["stream"]["media"]["rel_path"].endswith(f"{own}.mkv")
    reserve = tier["720"]
    cs = net.client.app.state.cs
    active_race = next(r for r in cs._races.values() if r.handle == own)

    def _tick_look() -> None:
        clock.advance(0.4)
        cs.qbit._read_cache.clear()
        net.client.portal.call(race._look, cs, active_race)

    assert _until(lambda: fake_qbit.torrents.get(reserve, {}).get("state") == "stoppedDL",
                  step=0.02, then=_tick_look), "the reserve waits"
    assert fake_qbit.torrents[reserve]["downloaded"] >= NEED, "with its opening"
    db, media = cs.db, row["stream"]["media"]["id"]
    played = {"at": 30.0}

    def playing() -> None:  # the player saves its point as the film plays, faster than the download now arrives
        played["at"] += 3.0
        with db.connect() as conn:
            conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                         "VALUES('admin', ?, ?, 8880, ?) ON CONFLICT(username, media_id) DO UPDATE SET "
                         "position=excluded.position, updated_at=excluded.updated_at", (media, played["at"], time.time()))
        _tick_look()

    fake_qbit.speed[own] = 0.3 * MB  # under FALLBACK_RATE (the bitrate here)
    assert _until(lambda: fake_qbit.torrents[reserve]["state"] == "downloading", step=0.02, then=playing), \
        "a winner slower than the film with a shrinking lead has the reserve resumed"
    fake_qbit.peers[own], fake_qbit.speed[own] = 0, 0.0
    answer = _until(lambda: (r := {d["hash"]: d for d in _ask(net.client, own, plan=False)["downloads"]}.get(own))
                    and r["stream"] and r["stream"]["media"]["rel_path"].endswith(f"{reserve}.mkv") and r,
                    step=0.02, then=playing)
    assert answer, "the reserve stands for the press once the winner died"
    assert answer["label"] == race.SWITCHED, "with the server's own words"
    with db.connect() as conn:
        kept = conn.execute("SELECT position FROM user_playback WHERE username='admin' AND media_id=?",
                            (answer["stream"]["media"]["id"],)).fetchone()
    assert kept and kept[0] >= 30.0, "Play picks up where the viewer was"

    def dead_copy_kept() -> bool:
        # The switched answer precedes the background pause and audit write: read both effects afresh.
        with db.connect() as conn:
            audit = [r[0] for r in conn.execute("SELECT action FROM audit WHERE detail = ?", (own,))]
        return fake_qbit.torrents[own]["state"] == "stoppedDL" and audit == ["kept-download"]

    assert _until(dead_copy_kept, step=0.02), \
        "the dead copy is paused and kept, as Play keeps one on close (the sweep removes it unplayed)"
    assert _until(lambda: fake_qbit.top and fake_qbit.top[-1][0] == reserve, step=0.02), \
        "the press's copy now: at the front of the queue"


@pytest.mark.parametrize("clear", ["keep", "sweep"])
def test_a_hand_over_on_a_full_queue_is_force_started_tagged_and_cleared_as_the_press_s_copy(
        net, fake_qbit, monkeypatch, clear) -> None:  # noqa: F811
    """The lead's call (ROADMAP): the reserve that takes over the press IS the press's copy. On a full queue a resumed
    reserve waits ``queuedDL`` (the Jetson's qBittorrent 5.1.0), so the hand-over force-starts it through the speed
    fixes' own path: tagged ``cs-forced`` and recorded as the press's forced wait. It is cleared as the press's own
    copy is: by ``/keep`` (``play_released``) and ``sweep_forced``, or the sweep once the wait is over. The partner that
    wasn't handed over is never forced."""
    from app import watch

    clock = install_race_clock(monkeypatch, fake_qbit)
    # Drive _look() exclusively via manual _tick_look() so background _watch() ticks never race with it.
    monkeypatch.setattr(race, "TICK", 3600.0)
    own, tier = _start(net, fake_qbit, {"1080": (6 * MB, 3), "720": (2 * MB, 3), "2160": (0.1 * MB, 3)})
    assert _until(lambda: len(fake_qbit.torrents) == 3 and all(
        t["state"] in {"downloading", "forcedDL"} for t in fake_qbit.torrents.values()),
        step=0.02, then=lambda: _ask(net.client, own))

    def _win_step():
        clock.advance(0.4)
        r = {d["hash"]: d for d in _ask(net.client, own)["downloads"]}.get(own)
        return r if r and (r.get("stream") or {}).get("ready") else None

    assert _until(_win_step, step=0.02)
    reserve = tier["720"]
    cs = net.client.app.state.cs
    active_race = next(r for r in cs._races.values() if r.handle == own)

    def _tick_look() -> None:
        clock.advance(0.4)
        cs.qbit._read_cache.clear()
        net.client.portal.call(race._look, cs, active_race)

    assert _until(lambda: fake_qbit.torrents.get(reserve, {}).get("state") == "stoppedDL",
                  step=0.02, then=_tick_look), "the reserve waits"
    fake_qbit.busy(1)  # a family download in the one slot left
    fake_qbit.max_active = 1
    fake_qbit.peers[own], fake_qbit.speed[own] = 0, 0.0  # the winner dies
    assert _until(lambda: fake_qbit.torrents[reserve].get("force_start"), seconds=15, step=0.02, then=_tick_look), \
        "the hand-over is forced"
    assert fake_qbit.torrents[reserve]["state"] == "forcedDL", "out of the full queue"
    assert watch.FORCED_TAG in fake_qbit.torrents[reserve].get("tags", ""), "tagged as Play's forced copy"
    assert watch._play_stages(cs)[reserve].get("forced"), "recorded as the press's forced wait"
    assert fake_qbit.torrents["0" * 40]["state"] == "downloading", "the family's download keeps its slot"
    assert not any(h == tier["2160"] for a, h in fake_qbit.touched), "the other partner is never forced"
    if clear == "keep":
        assert net.client.post(f"/api/torrents/{reserve}/keep").status_code == 204  # Back on the press
        assert not watch._play_stages(cs)[reserve].get("forced"), "play_released: no longer its wait's"
    else:
        monkeypatch.setattr(watch, "PLAY_STAGES_SECONDS", 0.0)  # the wait is over
    net.client.portal.call(watch.sweep_forced, cs)
    net.client.app.state.cs.qbit._read_cache.clear()
    assert watch.FORCED_TAG not in fake_qbit.torrents[reserve].get("tags", ""), "the sweep clears its tag"
    assert not fake_qbit.torrents[reserve].get("force_start"), "and its force start"


def test_closing_the_press_before_a_winner_removes_its_partners(net, fake_qbit) -> None:  # noqa: F811
    own, tier = _start(net, fake_qbit, {"1080": (0.5 * MB, 2), "720": (0.5 * MB, 2), "2160": (0.5 * MB, 2)})
    assert _until(lambda: len(fake_qbit.torrents) == 3, then=lambda: _ask(net.client, own))
    assert net.client.post(f"/api/torrents/{own}/keep").status_code == 204  # Play closed with data: kept
    assert _until(lambda: set(fake_qbit.torrents) == {own}), "the race's own copies go with the press"
    assert not fake_qbit.torrents[own]["state"].startswith("stopped"), "day 29: the page's own copy goes on downloading"


def test_unknown_quality_and_far_tiers_never_race(net, fake_qbit) -> None:  # noqa: F811
    """At most one tier apart; "unknown" only when far better shared (5 times and 20); at least 5 sharing first."""
    net.local = [("Inception.2010.1080p.BluRay.x264-GRP", 40, "2000"),
                 ("Inception.2010.720p.WEB.x264-LOW", 3, "2000"),  # one tier off, but only 3 sharing
                 ("Inception.2010.DVDRip.XviD-SD", 90, "2000"),  # sd: two tiers off
                 ("Inception.2010.BluRay-NOTIER", 150, "2000"),  # quality unknown, under 5 x 40 sharing
                 ("Inception.2010.720p.BluRay.x264-OK", 12, "2000")]
    releases = _releases(net.client)
    own = _press(net.client, fake_qbit, releases[0])
    _ask(net.client, own)
    assert _until(lambda: len(fake_qbit.added_links) == 3, then=lambda: _ask(net.client, own))
    names = {r["title"]: _hash(r) for c in net.client.get(URL).json()["choices"] for r in [c["release"], *c["alternates"]]}
    added = {link["urls"][0].split("btih:")[1][:40].lower() for link in fake_qbit.added_links}
    assert added == {own, names["Inception.2010.720p.BluRay.x264-OK"], names["Inception.2010.720p.WEB.x264-LOW"]}, \
        "the 12-seeder 720p first, the 3-seeder one only as there is no other; never sd or unknown"


@pytest.mark.parametrize("probed", ["720", "1080"])
def test_a_far_better_shared_unknown_copy_races_and_wins_only_once_its_probe_shows_the_quality(
        net, fake_qbit, monkeypatch, probed) -> None:  # noqa: F811
    """The lead's round-2 rule (ROADMAP): production's presses 4 and 19 lost 45 s on a weak 1080p copy while an
    "unknown" one with 72-143 sharing started in 22-24 s. Such a copy races when it is shared 5 times as widely (and by
    20); it wins only once its file's probe shows at least the press's copy's resolution. A 720p probe takes it out."""
    import tests.test_local_index as local_index

    net.local = [("Inception.2010.1080p.BluRay.x264-GRP", 6, "2000"),
                 ("Inception.2010.BluRay-NOTIER", 140, "2000")]
    # The thin local answer is topped up by the public sources: here they offer nothing anyone shares.
    monkeypatch.setattr(local_index, "PUBLIC", ("Inception.2010.1080p.WEB-DL.DDP5.1.H264-PUB", 0, "2000"))
    monkeypatch.setattr(local_index, "MIRROR", ("Inception.2010.1080p.BluRay.x264-MIRROR", 0, "2000"))
    releases = _releases(net.client)
    lead, other = releases[0], next(r for r in releases if r["tier"] == "unknown")
    assert lead["tier"] == "1080"
    fake_qbit.speed.update({_hash(lead): 0.2 * MB, _hash(other): 6 * MB})
    fake_qbit.peers.update({_hash(lead): 1, _hash(other): 3})
    clock = install_race_clock(monkeypatch, fake_qbit)
    monkeypatch.setattr(race, "_probed_tier", lambda state, c: probed)
    own = _press(net.client, fake_qbit, lead)
    _ask(net.client, own)
    assert _until(lambda: _hash(other) in fake_qbit.torrents, step=0.02, then=lambda: _ask(net.client, own)), "the unknown copy races"
    assert len(fake_qbit.added_links) == 2, "nothing else: the public copies nobody shares never race"
    if probed == "720":
        assert _until(lambda: _hash(other) not in fake_qbit.torrents, step=0.02, then=lambda: _ask(net.client, own)), \
            "a lower probe takes it out of the race, with its data"
        row = {d["hash"]: d for d in _ask(net.client, own)["downloads"]}.get(own)
        assert not (row or {}).get("stream") or not row["stream"]["ready"], "and it never plays"
        return
    assert _until(lambda: fake_qbit.torrents.get(_hash(other), {}).get("state") in {"downloading", "forcedDL"},
                  step=0.02, then=lambda: _ask(net.client, own))
    row = _until(lambda: (clock.advance(0.4), (r := {d["hash"]: d for d in _ask(net.client, own)["downloads"]}.get(own)) and
                 (r.get("stream") or {}).get("ready") and r)[1], step=0.02)
    assert row and row["stream"]["media"]["rel_path"].endswith(f"{_hash(other)}.mkv"), "probed 1080p: it wins"


def test_a_fast_first_copy_pays_nothing_for_the_race(net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Round 2 (the lead): the press's own copy has its opening before any partner and 2+ peers: it plays on the very
    ask that sees its opening, with no wait for 5 s of rate samples. The partners stay only as the post-win reserve."""
    clock = install_race_clock(monkeypatch, fake_qbit)
    own, tier = _start(net, fake_qbit, {"1080": (8 * MB, 2), "720": (0.5 * MB, 3), "2160": (0.5 * MB, 3)})
    assert _until(lambda: len(fake_qbit.torrents) == 3 and fake_qbit.torrents[own]["state"] in {"downloading", "forcedDL"},
                  step=0.02, then=lambda: _ask(net.client, own))
    seen: list[dict[str, Any]] = []

    def offered():
        clock.advance(0.4)
        row = {d["hash"]: d for d in _ask(net.client, own)["downloads"]}.get(own)
        if not row:
            return None
        seen.append(row)
        return row if (row.get("stream") or {}).get("ready") else None

    row = _until(offered, step=0.02)
    assert row and row["stream"]["media"]["rel_path"].endswith(f"{own}.mkv")
    assert not any(r["progress"] * SIZE >= NEED and not r["stream"] for r in seen), \
        "never held back once its opening was in: the first ask that saw it offered it"
    assert _until(lambda: len({tier["720"], tier["2160"]} & set(fake_qbit.torrents)) == 1, step=0.02), "one partner stays, as reserve"


def test_with_the_flag_off_no_race_code_runs_and_qbittorrent_sees_one_add(net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """CLEARSTREAM_RACE's default (off): a press is exactly as before the race. No race function is called (each
    raises here), qBittorrent gets one add and nothing the race would do, and no race state is made."""
    clock = VirtualClock()
    fake_qbit.clock = clock.monotonic
    for name in ("note_add", "hand_over", "pressed", "observe", "partner_hashes", "rewrite", "partners", "judge"):
        monkeypatch.setattr(race, name, lambda *a, **k: (_ for _ in ()).throw(AssertionError("race code ran")))
    releases = _releases(net.client)
    for r in releases:
        fake_qbit.speed[_hash(r)], fake_qbit.peers[_hash(r)] = 6 * MB, 1
    own = _press(net.client, fake_qbit, releases[0])
    assert _until(lambda: fake_qbit.torrents.get(own, {}).get("state") in {"downloading", "forcedDL"},
                  step=0.02, then=lambda: _ask(net.client, own))
    row = _until(lambda: (clock.advance(0.5), (r := {d["hash"]: d for d in _ask(net.client, own)["downloads"]}.get(own)) and
                 (r.get("stream") or {}).get("ready") and r)[1], step=0.02)
    assert row and row["stream"]["media"]["rel_path"].endswith(f"{own}.mkv"), "the one copy plays, unmasked"
    assert net.client.post(f"/api/torrents/{own}/cancel").status_code == 204
    assert len(fake_qbit.added_links) == 1, "one add: no partner"
    work = {c.rsplit("/", 1)[-1] for c in fake_qbit.calls} - {"login", "version", "info", "add", "topPrio", "files",
                                                              "properties", "pieceStates", "transferInfo",
                                                              "setForceStart", "addTags", "removeTags", "delete"}
    assert work == set(), f"no other qBittorrent call: {work}"
    assert {a for a, h in fake_qbit.touched if h != own} == set(), "force start and tags only on the press's own copy"
    cs = net.client.app.state.cs
    assert not getattr(cs, "_races", None) and not getattr(cs, "_race_pending", None), "no race state at all"


def test_the_speed_fixes_and_the_race_together_never_force_or_sweep_a_partner(net, fake_qbit) -> None:  # noqa: F811
    """Both run: the speed fixes force-start Play's own copy while it waits (``watch._force``) and ``sweep_forced``
    switches forced copies off later. A partner is never force-started or tagged, and the sweep never touches one."""
    from app import watch

    own, tier = _start(net, fake_qbit, {"1080": (0.4 * MB, 3), "720": (0.4 * MB, 3), "2160": (0.4 * MB, 3)})
    assert _until(lambda: len(fake_qbit.torrents) == 3, then=lambda: _ask(net.client, own))
    assert _until(lambda: ("setForceStart", own) in fake_qbit.touched, then=lambda: _ask(net.client, own)), \
        "the speed fix forces the press's own copy"
    for _ in range(10):
        _ask(net.client, own)
    partners = {tier["720"], tier["2160"]}
    assert not [x for x in fake_qbit.touched if x[1] in partners], "no partner forced or tagged"
    assert not any(fake_qbit.torrents[p].get("force_start") for p in partners)
    before = list(fake_qbit.touched)
    net.client.portal.call(watch.sweep_forced, net.client.app.state.cs)
    assert not [x for x in fake_qbit.touched[len(before):] if x[1] in partners], "the sweep never touches a partner"


def _member(net, name: str):  # noqa: F811
    client = net.client
    assert client.post("/api/admin/accounts", json={"username": name, "password": "member-password-1"}).status_code == 201
    other = screen(client)  # another screen of the same app (docs/SANDBOX.md "Day 22")
    resp = other.post("/api/auth/login", json={"username": name, "password": "member-password-1"})
    assert resp.status_code == 200, resp.text
    other.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    return other


def test_b_never_sees_drives_or_loses_to_a_s_race(net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Rule 9, member A/B. A presses Get & play; B, on the same title, presses Get & play on the very 720p copy A's
    race added (a join). B's answer carries none of A's race (no stand-in row, A's copies by opaque id only), B's asks
    start no race work, and when A's race is decided the copy B joined is neither paused nor removed."""
    clock = install_race_clock(monkeypatch, fake_qbit)
    # Drive _look() exclusively via manual _tick_look() so background _watch() ticks never race with it.
    monkeypatch.setattr(race, "TICK", 3600.0)
    a, b = _member(net, "member-a"), _member(net, "member-b")
    releases = _releases(a)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    fake_qbit.speed.update({by_tier["1080"]: 6 * MB, by_tier["720"]: 0.3 * MB, by_tier["2160"]: 0.3 * MB})
    fake_qbit.peers.update({by_tier["1080"]: 3, by_tier["720"]: 3, by_tier["2160"]: 3})
    own = _press(a, fake_qbit, releases[0])
    _ask(a, own)
    assert _until(lambda: len(fake_qbit.added_links) == 3, step=0.02, then=lambda: _ask(a, own)), "A's race has its copies"
    calls = len(fake_qbit.calls)
    b_answer = _ask(b, "", plan=True)
    work = [c for c in fake_qbit.calls[calls:] if c.rsplit("/", 1)[-1] in {"add", "stop", "pause", "delete", "topPrio"}]
    assert work == [], "B's ask does no race work"
    assert all(d["hash"].startswith("r") for d in b_answer["downloads"]), "A's copies are opaque ids to B"
    joined = next(r for r in _releases(b) if r["tier"] == "720")
    assert _until(lambda: len(fake_qbit.torrents) == 3 and all(
        t["state"] in {"downloading", "forcedDL"} for t in fake_qbit.torrents.values()),
        step=0.02, then=lambda: _ask(a, own)), "listed: B joins it"
    res = b.post("/api/torrents/from-result", json={"provider": joined["provider"], "magnet_url": joined["magnet_url"],
                                                   "title": joined["title"], "attest_rights": True})
    assert res.status_code == 201 and res.json()["joined"] is True
    row = _until(lambda: (clock.advance(0.4), (r := {d["hash"]: d for d in _ask(a, own)["downloads"]}.get(own)) and
                 (r.get("stream") or {}).get("ready") and r)[1], step=0.02)
    assert row, "A's own copy wins"
    assert _until(lambda: by_tier["2160"] not in fake_qbit.torrents, step=0.02), "A's other copy goes"
    cs = net.client.app.state.cs
    active_race = next(r for r in cs._races.values() if r.handle == own)
    for _ in range(3):
        cs.qbit._read_cache.clear()
        net.client.portal.call(race._look, cs, active_race)
    assert fake_qbit.torrents[by_tier["720"]]["state"] == "downloading", "the copy B joined is B's too: left alone"
    assert all(set(d) >= {"hash"} and d["hash"] != own for d in _ask(b, by_tier["720"])["downloads"]), \
        "B never sees A's stand-in row"


@pytest.mark.parametrize("case", [
    "steady", "burst", "tail_slow", "no_bytes", "one_peer", "reset", "missing", "paused", "unknown",
    "no_opening", "unknown_bitrate", "gap", "stale", "already_steady", "grace",
])
def test_ready_partner_after_connect_wait(monkeypatch, case):
    # Restore the real windows scaled by _quick. The press's own copy is still waiting.
    monkeypatch.setattr(race, "RATE_WINDOW", 10.0)
    monkeypatch.setattr(race, "RATE_SPAN", 5.0)
    monkeypatch.setattr(race, "READY_GRACE", 10.0)
    r = race.Race("a", "movie", "tt1", "own", woke=100.0, filled=True)
    r.copies["own"] = race.Copy("own", partner=False)
    p = r.copies["p"] = race.Copy("p", partner=True, peers=3, bitrate=6e6, ready_at=107.0)
    p.row = {"stream": {"ready": True}}
    values = [0] * 5 + [8, 16, 24, 32, 40, 48]
    if case == "burst":
        values[5:] = [32, 48, 48, 48, 48, 48]
    elif case == "tail_slow":
        values[5:] = [8, 24, 40, 41, 42, 43]
    elif case == "no_bytes":
        values = [0] * 11
    elif case == "one_peer":
        p.peers = 1
    elif case == "reset":
        values[6] = 0
    elif case == "missing":
        p.unlisted_since = 109.0
    elif case == "paused":
        p.paused = True
    elif case == "unknown":
        p.unknown = True
    elif case == "no_opening":
        p.row["stream"]["ready"] = False
    elif case == "unknown_bitrate":
        p.bitrate = None
        values = [0] * 5 + [0.6 * i for i in range(1, 7)]
    elif case == "already_steady":
        other = r.copies["other"] = race.Copy("other", partner=True, ready_at=109.0, peers=3, bitrate=1e6)
        other.samples.extend([(100.0, 0), (110.0, 20e6)])
    elif case == "grace":
        p.ready_at = 100.0
        other = r.copies["other"] = race.Copy("other", partner=True, ready_at=109.0, peers=1, bitrate=6e6)
        other.samples.extend([(100.0, 0), (110.0, 55e6)])
    p.samples.extend((100.0 + i, n * 1e6) for i, n in enumerate(values) if case != "gap" or i != 8)
    assert race.judge(r, 110.0, current=set()) != "p"  # an old row is never enough
    if case == "steady":
        last = p.samples.pop()
        assert race.judge(r, 109.0, current={"p"}) is None  # only four seconds since the first positive observation
        p.samples.append(last)
        assert race._rate(p, 110.0) == 4.8e6  # unchanged for the lazy wake and post-win monitor
        assert race.judge(r, 110.0, current={"p"}) == "p"
    elif case in {"already_steady", "grace"}:
        assert race.judge(r, 110.0, current={"p"}) == "other"
    else:
        assert race.judge(r, 110.5 if case == "stale" else 110.0, current={"p"}) is None


def test_observe_checks_current_opening_and_current_transfer_together(monkeypatch):
    monkeypatch.setattr(race, "RATE_WINDOW", 10.0)
    monkeypatch.setattr(race, "RATE_SPAN", 5.0)
    monkeypatch.setattr(race, "READY_GRACE", 10.0)
    r = race.Race("a", "movie", "tt1", "own", woke=100.0, filled=True)
    r.copies["own"] = race.Copy("own", partner=False)
    p = r.copies["p"] = race.Copy("p", partner=True)
    chosen = []
    clock = VirtualClock()
    monkeypatch.setattr(race, "time", clock)
    monkeypatch.setattr(race, "mine", lambda *args: [r])
    monkeypatch.setattr(race, "rewrite", lambda *args: None)
    monkeypatch.setattr(race, "_decide", lambda state, r, winner, now: chosen.append(winner))
    for i in range(11):
        clock.monotonic = lambda i=i: 100.0 + i
        row = {"hash": "p", "phase": "downloading", "stream": {"ready": i >= 8}}
        raw = {"hash": "p", "num_seeds": 3, "downloaded": 8e6 * max(0, i - 4)}
        race.observe(None, "a", "movie", "tt1", {"own"}, [row] if i < 10 else [], [raw], {"p": 6e6})
    assert p.ready_at == 108.0 and not chosen  # a fresh rate alone cannot validate the last opening
    race.observe(None, "a", "movie", "tt1", {"own"}, [row], [raw], {"p": 6e6})
    assert chosen == ["p"]
