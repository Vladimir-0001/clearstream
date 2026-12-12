"""Day 38 P0: a resting download starts again (docs/SELF-HEALING.md "Day 38: resting downloads").

Production 12-09: auto-play went to the next episode of a TV show, its card sat at 0%, and Play's wait said "This
download is paused" with no reason and no button. qBittorrent stops a download once what it wants is done (share
limits ratio 0, action Stop: no seeding, by design). A season pack cut down to one episode stopped when that episode
finished; ready-ahead's and Follow's later selection of the next episode made it "stoppedDL" and nothing started it,
and a joined Play only put the copy first. A fake qBittorrent; nothing is downloaded.

The lead's sweep test said "completion_on > 0": qBittorrent resets ``completion_on`` once the download is unfinished
again, so the sweep goes by the files (some wanted file finished, every unfinished wanted file not begun) instead.
"""

from __future__ import annotations

import functools
import time

from app import diskguard, watch
from tests.helpers import wait_until
from tests.test_accounts import create, member
from tests.test_local_index import net  # noqa: F401 - the local-index fixture
from tests.test_watch_pack_episode import (  # noqa: F401 - fixtures
    AVAILABILITY,
    PACK,
    RELEASES,
    _files,
    _fresh,
    _pack_choice,
    fake_qbit,
    show,
)

NAMES = ["Crown.of.Embers.S02E01.mkv", "Crown.of.Embers.S02E02.mkv", "Crown.of.Embers.S02E03.mkv"]


def _pack(fake, digest: str, *, next_progress: float = 0.0, state: str = "stoppedDL") -> None:
    """A pack cut down to episode 3, which finished; then episode 2 was selected (``next_progress`` of it here)."""
    files = _files(NAMES)
    for f, (priority, progress) in zip(files, [(0, 0.0), (1, next_progress), (1, 1.0)], strict=True):
        f.update(priority=priority, progress=progress)
    fake.files[digest] = files
    fake.torrents[digest] = {
        "hash": digest, "name": PACK, "state": state, "progress": (1 + next_progress) / 2,
        "added_on": int(time.time()) - 3600, "save_path": "/downloads", "content_path": f"/downloads/{PACK}",
        "size": 6000, "dlspeed": 0, "f_l_piece_prio": False,
    }


def _state(fake, digest: str) -> str:
    return fake.torrents[digest]["state"]


def test_the_restart_sweep_starts_a_resting_pack_and_leaves_what_clearstream_holds(show, fake_qbit) -> None:  # noqa: F811
    """keep_sweeper's first round (at start-up: a deploy heals the packs an earlier release left stopped) starts the
    resting pack, and no download Clearstream or a person stopped on purpose: a primed ready-ahead opening, one the
    disk guard holds, one a person paused in Downloads, and one paused part-way through its file."""
    client = show.client
    state = client.app.state.cs
    resting, primed, disk, person, mid = "a" * 40, "b" * 40, "c" * 40, "d" * 40, "e" * 40
    for digest in (resting, primed, disk, person):
        _pack(fake_qbit, digest)
    _pack(fake_qbit, mid, next_progress=0.4)
    with state.db.connect() as conn:
        conn.execute("INSERT INTO ready_ahead(username, kind, title_id, season, episode, info_hash, state, created_at)"
                     " VALUES ('admin', 'series', 'tt8100006', 2, 2, ?, 'primed', ?)", (primed, time.time()))
    diskguard.service(state).paused.add(disk)
    fake_qbit.torrents[person]["state"] = "downloading"
    assert client.post(f"/api/torrents/{person}/pause").status_code in {200, 204}
    assert _state(fake_qbit, person) == "stoppedDL"
    _fresh(client)

    sweeper = client.portal.start_task_soon(functools.partial(watch.keep_sweeper, state))
    try:
        assert wait_until(lambda: _state(fake_qbit, resting) == "downloading"), "the resting pack starts again"
    finally:
        sweeper.cancel()
    for digest in (primed, disk, person, mid):
        assert _state(fake_qbit, digest) == "stoppedDL", digest
    _fresh(client)
    assert client.portal.call(watch.sweep_resting, state) == []  # the next round has nothing more to start

    # A person's resume in Downloads ends their pause; a restart remembers a pause until then.
    state._person_paused = None
    assert person in watch.person_paused(state)
    assert client.post(f"/api/torrents/{person}/resume").status_code in {200, 204}
    assert person not in watch.person_paused(state)


def test_an_empty_or_partial_listing_never_forgets_a_persons_pause(show, fake_qbit) -> None:  # noqa: F811
    """Review M1 of #574: qBittorrent away or reloading lists nothing (or part of its list). That forgets no pause a
    member made, so the next round leaves their resting pack stopped. Only PAUSE_GONE_ROUNDS real listings in a row
    without the download (it was removed) end the pause."""
    client = show.client
    state = client.app.state.cs
    person, other = "d" * 40, "f" * 40
    _pack(fake_qbit, person, state="downloading")
    _pack(fake_qbit, other, state="downloading")
    assert client.post(f"/api/torrents/{person}/pause").status_code in {200, 204}
    assert _state(fake_qbit, person) == "stoppedDL" and watch.resting(fake_qbit.torrents[person], fake_qbit.files[person])
    everything = dict(fake_qbit.torrents)

    def sweep() -> list[str]:
        _fresh(client)  # each round reads qBittorrent's list anew
        return client.portal.call(watch.sweep_resting, state)

    fake_qbit.torrents.clear()  # qBittorrent away: an empty list
    assert sweep() == []
    fake_qbit.torrents.update(everything)
    assert sweep() == []
    assert person in watch.person_paused(state) and _state(fake_qbit, person) == "stoppedDL", "kept, not resumed"

    for _ in range(watch.PAUSE_GONE_ROUNDS - 1):  # a reload lists part of it for a while
        fake_qbit.torrents.pop(person)
        assert sweep() == []
        fake_qbit.torrents[person] = everything[person]
    assert sweep() == []
    assert person in watch.person_paused(state) and _state(fake_qbit, person) == "stoppedDL"

    fake_qbit.torrents.pop(person)  # removed for good
    for _ in range(watch.PAUSE_GONE_ROUNDS):
        sweep()
    assert person not in watch.person_paused(state)


def test_a_resting_pack_stopped_again_and_again_is_left_for_an_hour(show, fake_qbit) -> None:  # noqa: F811
    """Review m1 of #574: something outside Clearstream (qBittorrent's own page) keeps stopping it. The sweep starts
    it SWEEP_TRIES times an hour, then leaves it, so the two never fight every round."""
    client = show.client
    state = client.app.state.cs
    digest = "a" * 40
    _pack(fake_qbit, digest)
    for _ in range(watch.SWEEP_TRIES):
        _fresh(client)
        assert client.portal.call(watch.sweep_resting, state) == [digest]
        fake_qbit.torrents[digest]["state"] = "stoppedDL"
    _fresh(client)
    assert client.portal.call(watch.sweep_resting, state) == []
    assert _state(fake_qbit, digest) == "stoppedDL"
    state._sweep_tries[digest] = [t - 3601 for t in state._sweep_tries[digest]]  # an hour on
    _fresh(client)
    assert client.portal.call(watch.sweep_resting, state) == [digest]


def test_big_pieces_shared_with_the_finished_episode_still_count_as_not_begun() -> None:
    """Production 12-09's dry run (#574 M2): a Follow pack with 16 MiB pieces. Its next episode held 0.7 of a piece,
    the one it shares with the finished episode, which is 2.1% of 541 MiB, and the flat 2% called it begun."""
    mib = 2**20
    raw = {"state": "stoppedDL"}

    def pack(done: float, piece: int) -> list[dict]:
        sizes = [490 * mib, 541 * mib]
        ends = [sizes[0] // piece, (sizes[0] + sizes[1]) // piece]
        return [{"size": sizes[0], "progress": 1.0, "priority": 1, "piece_range": [0, ends[0]]},
                {"size": sizes[1], "progress": done, "priority": 1, "piece_range": [ends[0], ends[1]]}]

    assert watch.resting(raw, pack(0.71 * 16 * mib / (541 * mib), 16 * mib)), "the shared piece: not begun"
    assert not watch.resting(raw, pack(0.30, 16 * mib)), "30% of it: begun, left to an ask"
    assert not watch.resting(raw, pack(0.03, 4 * mib)), "small pieces: 3% is past both"
    plain = [{k: v for k, v in f.items() if k != "piece_range"} for f in pack(0.021, 16 * mib)]
    assert not watch.resting(raw, plain), "no piece_range: the flat 2%"


def test_the_sweep_waits_while_the_disk_is_low(show, fake_qbit) -> None:  # noqa: F811
    client = show.client
    state = client.app.state.cs
    _pack(fake_qbit, "a" * 40)
    diskguard.service(state).low = True
    assert client.portal.call(watch.sweep_resting, state) == []
    assert _state(fake_qbit, "a" * 40) == "stoppedDL"


def test_selecting_the_next_episode_of_a_finished_cut_down_pack_starts_it(show, fake_qbit) -> None:  # noqa: F811
    """The owner's case: episode 3 finished, qBittorrent stopped the pack (``stoppedUP``), ready-ahead joined it for
    episode 2. Selecting episode 2 now starts the pack, unless the disk guard holds it."""
    from app.routers.torrents import record_submission
    from app.watch import mark_episode, select_when_ready

    client = show.client
    state = client.app.state.cs
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    assert client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": mark_episode(release["magnet_url"], 2, 3),
        "attest_rights": True}).status_code == 201
    _pack(fake_qbit, digest, state="stoppedUP")
    fake_qbit.files[digest][1]["priority"] = 0  # cut down to episode 3, which finished
    fake_qbit.torrents[digest]["progress"] = 1.0
    record_submission(state, "admin", "joined", mark_episode(release["magnet_url"], 2, 2), digest, PACK,
                      release["provider"], None, "ready-ahead")
    _fresh(client)
    assert client.portal.call(functools.partial(select_when_ready, state, digest, timeout=5, interval=0.1))
    assert fake_qbit.priorities[-1] == (digest, [1], 1)
    assert _state(fake_qbit, digest) == "downloading", "episode 2 is fetched, not left stopped at 0%"


def test_a_pack_stopped_part_way_is_left_by_the_sweep_and_started_by_a_selection(show, fake_qbit) -> None:  # noqa: F811
    """The edge of the files rule: episode 2 stopped at 30% (not qBittorrent's finished-then-stopped), so the sweep,
    which has no ask behind it, leaves it. A selection is an ask: choosing episode 1 starts the pack. (Play on a copy
    stopped at 30%: test_play_on_a_stopped_download_another_member_joined_...)"""
    from app.routers.torrents import record_submission
    from app.watch import mark_episode, select_when_ready

    client = show.client
    state = client.app.state.cs
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    assert client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": mark_episode(release["magnet_url"], 2, 3),
        "attest_rights": True}).status_code == 201
    _pack(fake_qbit, digest, next_progress=0.3)
    _fresh(client)
    assert not watch.resting(fake_qbit.torrents[digest], fake_qbit.files[digest])
    assert client.portal.call(watch.sweep_resting, state) == []
    assert _state(fake_qbit, digest) == "stoppedDL"
    for episode in (2, 1):  # episode 2 stays asked for (and at 30%), so the pack is not "resting" after the selection
        record_submission(state, "admin", "joined", mark_episode(release["magnet_url"], 2, episode), digest, PACK,
                          release["provider"], None, "ready-ahead")
    _fresh(client)
    assert client.portal.call(functools.partial(select_when_ready, state, digest, timeout=5, interval=0.1))
    assert fake_qbit.priorities[-1] == (digest, [0], 1)
    assert [f["priority"] for f in fake_qbit.files[digest]] == [1, 1, 1]
    assert not watch.resting(fake_qbit.torrents[digest] | {"state": "stoppedDL"}, fake_qbit.files[digest])
    assert _state(fake_qbit, digest) == "downloading"


def test_a_disk_held_pack_is_not_started_by_its_selection(show, fake_qbit) -> None:  # noqa: F811
    client = show.client
    state = client.app.state.cs
    digest = "a" * 40
    _pack(fake_qbit, digest, state="stoppedUP")
    diskguard.service(state).paused.add(digest)
    raw, files = fake_qbit.torrents[digest], fake_qbit.files[digest]
    assert watch.resting(raw, files)
    assert client.portal.call(watch.start_resting, state, digest, "selection") is False
    assert _state(fake_qbit, digest) == "stoppedUP"


def _joined(env, fake, *, progress: float = 0.3) -> tuple[str, object, object]:
    """member-a's Get & play of episode 3 out of the pack, member-b's Play joined it, then it stopped part-way (a
    restart, a person's pause): Play's wait on it was the dead "paused" screen."""
    create(env.client, "member-a")
    create(env.client, "member-b")
    a, b = member(env.client, "member-a"), member(env.client, "member-b")
    release = _pack_choice(a.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    body = {"provider": release["provider"], "magnet_url": release["magnet_url"], "attest_rights": True}
    assert a.post("/api/torrents/from-result", json=body).json()["joined"] is False
    _pack(fake, digest, next_progress=progress)
    fake.files[digest][0]["priority"] = 1  # the whole pack, as added
    assert b.post("/api/torrents/from-result", json=body).json()["joined"] is True
    _fresh(env.client)
    return digest, a, b


def _ask(client, digest: str, *, plan: bool) -> dict:
    _fresh(client)
    params = {"hashes": digest, **({"plan": "true"} if plan else {})}
    return client.get(AVAILABILITY, params=params).json()["downloads"][0]


def test_play_on_a_stopped_download_another_member_joined_starts_it_and_gives_no_pause_or_removal(
        show, fake_qbit) -> None:  # noqa: F811
    """PT-1 holds: member-b's Play starts the copy member-a added, as a /resume of it does, and member-b still can't
    pause or remove it."""
    digest, _a, b = _joined(show, fake_qbit)
    row = _ask(b, digest, plan=False)
    assert row["wait"]["stage"] == "paused"
    assert _state(fake_qbit, digest) == "stoppedDL", "a look at the title (no Play wait) starts nothing"
    row = _ask(b, digest, plan=True)
    assert not row["wait"].get("held")
    assert wait_until(lambda: _state(fake_qbit, digest) == "downloading"), "Play's wait starts it"
    assert not row.get("may_manage"), "a join gives no pause or removal of the copy"
    for action in ("pause", "cancel"):
        b.post(f"/api/torrents/{digest}/{action}")
    assert digest in fake_qbit.torrents and _state(fake_qbit, digest) == "downloading"


def test_play_on_a_download_the_disk_guard_holds_says_so_and_starts_nothing(show, fake_qbit) -> None:  # noqa: F811
    digest, _a, b = _joined(show, fake_qbit)
    diskguard.service(b.app.state.cs).paused.add(digest)
    row = _ask(b, digest, plan=True)
    assert (row["wait"]["stage"], row["wait"].get("held")) == ("paused", "disk")
    b.portal.call(watch.drain_background)
    assert _state(fake_qbit, digest) == "stoppedDL"
