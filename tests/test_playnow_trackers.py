"""Get & play from the local index doesn't hang on qBittorrent's DHT (round 5b, docs/PLAY-NOW.md).

Bitmagnet's magnets carry only xt, dn and xl. qBittorrent then gets the file details and every peer from its own DHT,
which had 0 nodes in production on 2026-11-21: three Plays that day sat in "Getting file details" until the viewer
gave up (12-27 s), although public trackers knew 50 and 922 seeders for those films. Tracker-less magnets from an
index now get public trackers when they are added."""

from __future__ import annotations

import time
from urllib.parse import parse_qs, urlsplit

import pytest

from app import qbit, watch
from app.qbit import PUBLIC_TRACKERS, with_trackers
from tests.playnow_qbit import TimedQbit
from tests.test_local_index import URL, net  # noqa: F401 - the local-index fixture

HASH = "ab" * 20


@pytest.fixture
def fake_qbit() -> TimedQbit:
    return TimedQbit()


def _trackers(link: str) -> list[str]:
    return parse_qs(urlsplit(link).query).get("tr", [])


def test_a_magnet_without_trackers_gets_the_public_ones_and_keeps_everything_else() -> None:
    bare = f"magnet:?xt=urn:btih:{HASH}&dn=Nightdesk.2026.1080p&xl=1658912578"
    link = with_trackers(bare)
    assert link.startswith(bare + "&tr=") and _trackers(link) == list(PUBLIC_TRACKERS)
    # The Get & play episode marker survives, wherever it sits.
    marked = watch.mark_episode(bare, 2, 3)
    assert watch.marked_episode(with_trackers(marked)) == (2, 3)
    # One that names a tracker (it may be a private tracker's, with a passkey) is never touched.
    for named in (bare + "&tr=https%3A%2F%2Fprivate.example%2Fannounce%2Fpasskey", bare + "&tr.1=udp%3A%2F%2Fx%3A1"):
        assert with_trackers(named) == named
    assert with_trackers("https://index.example/file.torrent") == "https://index.example/file.torrent"


def test_play_on_a_local_index_film_adds_trackers_starts_first_in_the_queue_and_records_the_link_as_found(
        net, fake_qbit) -> None:  # noqa: F811
    data = net.client.get(URL, params={"wait": 5}).json()
    release = data["choices"][0]["release"]
    assert release["magnet_url"] and not _trackers(release["magnet_url"])  # what Bitmagnet hands out
    res = net.client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "title": release["title"],
        "attest_rights": True})
    assert res.status_code == 201
    sent = fake_qbit.added_links[-1]
    assert sent["urls"][0].startswith(release["magnet_url"] + "&tr=")
    assert _trackers(sent["urls"][0]) == list(PUBLIC_TRACKERS)
    assert sent["addToTopOfQueue"] == ["true"] and sent["sequentialDownload"] == ["true"]
    with net.client.app.state.cs.db.connect() as conn:
        source = conn.execute("SELECT source FROM submissions ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert source == release["magnet_url"]  # the audit (and the pack episode marker) see the link as found


def test_a_pasted_magnet_is_added_as_it_was_pasted(net, fake_qbit) -> None:  # noqa: F811
    bare = f"magnet:?xt=urn:btih:{HASH}&dn=Something"
    res = net.client.post("/api/torrents/magnet", json={"magnet": bare, "attest_rights": True})
    assert res.status_code == 201
    assert fake_qbit.added_links[-1]["urls"] == [bare] and "addToTopOfQueue" not in fake_qbit.added_links[-1]


def _seconds_to_file_details(net, fake_qbit, limit: float) -> float | None:  # noqa: F811
    """From pressing Play (the from-result add) to the download leaving "Getting file details", polled like the
    page polls availability (scaled: every 0.1 s instead of 2 s)."""
    release = net.client.get(URL, params={"wait": 5}).json()["choices"][0]["release"]
    started = time.monotonic()
    added = net.client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "title": release["title"],
        "attest_rights": True}).json()
    while time.monotonic() - started < limit:
        avail = net.client.get("/api/entertainment/availability/movie/tt1375666",
                               params={"hashes": added["info_hash"]}).json()
        row = next((d for d in avail["downloads"] if d["hash"] == added["info_hash"]), None)
        if row is not None and row["phase"] != "preparing":
            return time.monotonic() - started
        time.sleep(0.1)
    return None


def test_with_the_dht_down_a_local_index_play_gets_its_file_details_from_the_trackers(
        net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    fake_qbit.dht_meta = None  # production on 2026-11-21: 0 DHT nodes, so a tracker-less magnet never starts
    with monkeypatch.context() as before:
        before.setattr(qbit, "with_trackers", lambda uri, *a: uri)  # round 5 code: the magnet as Bitmagnet gave it
        assert _seconds_to_file_details(net, fake_qbit, limit=2.0) is None
    fake_qbit.torrents.clear()
    time.sleep(1.1)  # qBittorrent reads are shared for a second: let the cleared list be read afresh
    # The tracker answer (0.3 s here), plus qBittorrent's one-second shared read and the polls: 1.2-2.5 s on the
    # loaded test host. Before, never.
    assert _seconds_to_file_details(net, fake_qbit, limit=5.0) is not None
