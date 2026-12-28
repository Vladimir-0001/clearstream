"""A copy nobody is sharing is said to be one (round 5b, docs/PLAY-NOW.md).

Play replaces a copy that is still "Getting file details" only after PLAY_SWAP_AFTER (45 s), but in production the
family gave up after 12-45 s (11 cancelled copies, 2026-11-10 to 11-21). A copy still without its file details
DEAD_START_SECONDS after the add, with not one peer connected, now reads ``phase: "error"``, which Play replaces at
its next look: the next copy starts about 20 s after the first instead of 45 s."""

from __future__ import annotations

import time

import pytest

from app.watch import DEAD_START_SECONDS, dead_start
from tests.playnow_qbit import TimedQbit
from tests.test_local_index import URL, net  # noqa: F401 - the local-index fixture

AVAILABILITY = "/api/entertainment/availability/movie/tt1375666"


@pytest.fixture
def fake_qbit() -> TimedQbit:
    return TimedQbit(list_delay=0.0, dht_meta=None)


def test_dead_start_needs_both_the_time_and_no_peer_at_all() -> None:
    now = 1_000_000.0
    old = {"added_on": now - DEAD_START_SECONDS - 1, "num_seeds": 0, "num_leechs": 0}
    assert dead_start(old, now)
    assert not dead_start({**old, "num_seeds": 1}, now)  # someone is there: its file details may just be slow
    assert not dead_start({**old, "num_leechs": 2}, now)
    assert not dead_start({**old, "added_on": now - 5}, now)  # just added
    assert not dead_start({**old, "added_on": 0}, now)  # unknown age


def test_play_reads_a_copy_nobody_shares_as_an_error_once_its_time_is_up(net, fake_qbit) -> None:  # noqa: F811
    # The test sets the copy's age instead of waiting it out (12-28: with DEAD_START_SECONDS patched to 0.6 s, the
    # first read at load 29 came after 0.6 s and already said "error"). DEAD_START_SECONDS keeps its real value.
    release = net.client.get(URL, params={"wait": 5}).json()["choices"][0]["release"]
    added = net.client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "title": release["title"],
        "attest_rights": True}).json()
    digest = added["info_hash"]
    fake_qbit.meta_at[digest] = float("inf")  # its swarm is unreachable, trackers or not

    def row() -> dict:
        net.client.app.state.cs.qbit._read_cache.clear()
        return next(d for d in net.client.get(AVAILABILITY, params={"hashes": digest}).json()["downloads"]
                    if d["hash"] == digest)

    fake_qbit._settle()
    fake_qbit.torrents[digest]["added_on"] = time.time() + 3600  # just added, however slow this read is
    assert row()["phase"] == "preparing"  # just added: getting its file details
    fake_qbit.torrents[digest]["added_on"] = time.time() - DEAD_START_SECONDS - 1  # its time is up
    late = row()
    assert late["phase"] == "error" and late["label"] == "Nobody is sharing this copy right now"
    fake_qbit.torrents[digest]["num_seeds"] = 3  # a peer arrived: it is only slow
    assert row()["phase"] == "preparing"
