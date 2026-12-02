"""What a download is doing, in qBittorrent's own numbers, for Play's wait (docs/PLAY-NOW.md "Honest status").

The page used to say "Connecting…" for a copy getting its file details with nobody found, for one waiting in the
download queue and for one whose files were being checked. Each availability row now carries ``wait``
(``watch.wait_facts``), and the answer carries ``network`` while a download has nobody connected."""

from __future__ import annotations

import time

from app.watch import DEAD_START_SECONDS, member_wait, wait_facts
from tests.test_watch_member_view import AVAILABILITY, RELEASE, THEIRS, _put, family  # noqa: F401 - fixture

NOW = 1_000_000.0


def raw(**extra) -> dict:
    return {"state": "metaDL", "num_seeds": 0, "num_leechs": 0, "added_on": NOW - 12, **extra}


def test_metadata_pending_with_nobody_found() -> None:
    facts = wait_facts(raw(), NOW)
    assert facts == {"stage": "metadata", "metadata": False, "connected": False, "peers": 0, "seeds": 0, "age": 12,
                     "dead": None, "dead_after": DEAD_START_SECONDS, "stuck": False}


def test_peers_connected_are_counted_and_metadata_is_read_from_qbittorrent() -> None:
    facts = wait_facts(raw(state="downloading", num_seeds=3, num_leechs=5, has_metadata=True), NOW)
    assert (facts["stage"], facts["metadata"], facts["connected"], facts["peers"], facts["seeds"]) == (
        "downloading", True, True, 8, 3)
    # qBittorrent 5 says has_metadata itself; without it, leaving metaDL is the sign.
    assert wait_facts(raw(has_metadata=False, state="stalledDL"), NOW)["metadata"] is False
    assert wait_facts(raw(state="stalledDL"), NOW)["metadata"] is True


def test_queued_checking_and_allocating_are_told_apart() -> None:
    # The row's phase calls all three "queued"; only the first waits for a download slot.
    queued = wait_facts(raw(state="queuedDL", priority=2), NOW)
    assert (queued["stage"], queued["queue"]) == ("queued", 2)
    assert wait_facts(raw(state="checkingDL"), NOW)["stage"] == "checking"
    assert wait_facts(raw(state="allocating"), NOW)["stage"] == "allocating"
    assert "queue" not in wait_facts(raw(state="checkingDL", priority=1), NOW)


def test_dead_start_reason_only_while_getting_file_details() -> None:
    old = NOW - DEAD_START_SECONDS - 1
    assert wait_facts(raw(added_on=old), NOW)["dead"] == "no_peers"
    assert wait_facts(raw(added_on=old, num_leechs=1), NOW)["dead"] is None  # someone is there
    assert wait_facts(raw(added_on=old, state="stalledDL"), NOW)["dead"] is None  # has its details: not this rule
    assert wait_facts(raw(added_on=0), NOW)["age"] is None  # unknown age, never "0 s"


def test_members_get_connected_but_no_counts() -> None:
    d = {"wait": wait_facts(raw(state="downloading", num_seeds=4), NOW)}
    member_wait(d)
    assert d["wait"]["connected"] is True and "peers" not in d["wait"] and "seeds" not in d["wait"]
    member_wait({"wait": None})  # a finished row has none


def test_availability_rows_carry_the_facts_admin_and_member(authed, family, fake_qbit) -> None:  # noqa: F811
    _put(fake_qbit, THEIRS, RELEASE, state="metaDL")
    fake_qbit.torrents[THEIRS].update(num_seeds=0, added_on=int(time.time()) - 5)
    admin = authed.get(AVAILABILITY).json()
    row = admin["downloads"][0]
    assert row["wait"]["stage"] == "metadata" and row["wait"]["peers"] == 0 and row["wait"]["connected"] is False
    assert 4 <= row["wait"]["age"] <= 30
    # Nobody connected: qBittorrent's own connection comes along (the fake reports no DHT count).
    assert admin["network"] == {"status": "connected", "dht_nodes": None}
    member = family.get(AVAILABILITY).json()
    assert "peers" not in member["downloads"][0]["wait"] and member["downloads"][0]["wait"]["stage"] == "metadata"
    assert RELEASE not in str(member["downloads"][0]["wait"])
    # Someone connected and downloading: no network question, the facts follow.
    fake_qbit.torrents[THEIRS].update(state="downloading", num_seeds=6, num_leechs=2)
    authed.app.state.cs.qbit._read_cache.clear()  # type: ignore[attr-defined]  # its one-second read cache
    later = authed.get(AVAILABILITY).json()
    assert later["network"] is None
    assert (later["downloads"][0]["wait"]["stage"], later["downloads"][0]["wait"]["peers"]) == ("downloading", 8)
    # Finished: nothing to wait for.
    fake_qbit.torrents[THEIRS].update(state="uploading", progress=1.0)
    authed.app.state.cs.qbit._read_cache.clear()  # type: ignore[attr-defined]
    assert all(d["wait"] is None for d in authed.get(AVAILABILITY).json()["downloads"])


def test_members_see_queue_place_and_age_only_on_their_own_downloads() -> None:
    # Day-1 review (docs/SECURITY.md "Day 1 review").
    facts = wait_facts(raw(state="queuedDL", priority=3, added_on=NOW - 90), NOW)
    own, theirs = {"wait": dict(facts)}, {"wait": dict(facts)}
    member_wait(own)
    member_wait(theirs, own=False)
    assert (own["wait"]["queue"], own["wait"]["age"]) == (3, 90)
    assert "queue" not in theirs["wait"] and "age" not in theirs["wait"] and theirs["wait"]["stage"] == "queued"


def test_a_member_gets_reachable_not_the_dht_count(authed, family, fake_qbit) -> None:  # noqa: F811
    _put(fake_qbit, THEIRS, RELEASE, state="metaDL")
    fake_qbit.torrents[THEIRS].update(num_seeds=0, added_on=int(time.time()) - 5)
    qbit = authed.app.state.cs.qbit  # type: ignore[attr-defined]
    info = {"connection_status": "disconnected", "dht_nodes": 0}

    async def transfer_info() -> dict[str, object]:
        return info

    qbit.transfer_info = transfer_info
    assert authed.get(AVAILABILITY).json()["network"] == {"status": "disconnected", "dht_nodes": 0}
    member = family.get(AVAILABILITY).json()
    assert member["network"] == {"status": "disconnected", "reachable": False}, "before the fix: dht_nodes 0"
    assert "age" not in member["downloads"][0]["wait"]  # the administrator's download, not the member's
    info.update(dht_nodes=212)
    assert family.get(AVAILABILITY).json()["network"] == {"status": "disconnected", "reachable": True}
