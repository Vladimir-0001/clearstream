"""What someone pressed Play on starts at the front of qBittorrent's queue (round 5b, docs/PLAY-NOW.md).

Production runs qBittorrent with queueing on and 3 active downloads at most. from-result moved the new download to
the front with topPrio right after torrents/add answered, but qBittorrent adds a magnet asynchronously and topPrio
ignores a hash it doesn't list yet. With every slot taken (fetched-ahead downloads, someone else's), the Play waited
"Waiting to start". The add itself now asks for the front of the queue (``addToTopOfQueue``)."""

from __future__ import annotations

import time

import pytest

from app import qbit
from app.routers import torrents
from tests.playnow_qbit import TimedQbit
from tests.test_local_index import URL, net  # noqa: F401 - the local-index fixture


@pytest.fixture
def fake_qbit() -> TimedQbit:
    q = TimedQbit(list_delay=0.2)  # listed a moment after torrents/add answers, as in production
    q.busy(3)  # every download slot taken
    return q


def _play(net) -> str:  # noqa: F811
    release = net.client.get(URL, params={"wait": 5}).json()["choices"][0]["release"]
    res = net.client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "title": release["title"],
        "attest_rights": True})
    assert res.status_code == 201
    return res.json()["info_hash"]


def _state(fake_qbit: TimedQbit, digest: str) -> str:
    time.sleep(0.3)
    fake_qbit._settle()
    return fake_qbit.torrents[digest]["state"]


def test_before_the_topprio_after_the_add_missed_the_magnet_and_play_waited_in_the_queue(
        net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    real = qbit.QbitClient._add

    async def old_add(self, data, files=None, *, top=False):  # round 5 code: no addToTopOfQueue
        return await real(self, data, files)

    monkeypatch.setattr(qbit.QbitClient, "_add", old_add)
    digest = _play(net)
    assert fake_qbit.top == [(digest, False)]  # topPrio was sent before qBittorrent listed the magnet
    assert _state(fake_qbit, digest) == "queuedDL"


def test_play_starts_at_the_front_of_the_queue_even_when_every_slot_is_taken(net, fake_qbit) -> None:  # noqa: F811
    digest = _play(net)
    assert _state(fake_qbit, digest) == "metaDL"  # getting its file details, not "Waiting to start"


def test_fetch_ahead_keeps_its_place_in_the_queue(net, fake_qbit) -> None:  # noqa: F811
    release = net.client.get(URL, params={"wait": 5}).json()["choices"][0]["release"]
    added = net.client.portal.call(torrents.add_result, net.client.app.state.cs, release["provider"], None,
                                   release["magnet_url"], release["title"])
    assert "addToTopOfQueue" not in fake_qbit.added_links[-1]  # ready-ahead and Follow add through here
    assert fake_qbit.added_links[-1]["urls"][0] != release["magnet_url"]  # but they get the trackers too
    assert _state(fake_qbit, added.info_hash) == "queuedDL"
