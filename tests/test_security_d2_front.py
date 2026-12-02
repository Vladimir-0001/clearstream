"""Pentest cycle 2, PT-9 (docs/SECURITY.md "Day 2: PT-3, PT-4 and PT-9").

``POST /api/torrents/{id}/front`` (day 1) let any member move anyone's download to the front of qBittorrent's queue,
by opaque id or raw info hash, and 204 against 404 said whether a given hash was downloading here. Now only an
account that added or joined the download (or the administrator) may by info hash, and everything else is the same
404. By the opaque id an availability answer gives, anyone may, as for ``/resume`` (day-2 review fix).
"""

from __future__ import annotations

from tests.test_watch_member_view import AVAILABILITY, RELEASE, THEIRS, _put, family  # noqa: F401 - fixture

TOP = "/api/v2/torrents/topPrio"


def _fresh(client) -> None:
    client.app.state.cs.qbit._read_cache.clear()


def test_a_member_cannot_front_someone_elses_download_by_hash(authed, family, fake_qbit) -> None:  # noqa: F811
    _put(fake_qbit, THEIRS, RELEASE, state="queuedDL")
    before = len(fake_qbit.calls)
    by_hash = family.post(f"/api/torrents/{THEIRS}/front")
    absent = family.post(f"/api/torrents/{'9' * 40}/front")
    assert by_hash.status_code == absent.status_code == 404  # was 204, 404
    assert by_hash.json()["detail"] == absent.json()["detail"], "one answer: no oracle"
    assert TOP not in fake_qbit.calls[before:], "someone else's download was not moved"


def test_the_opaque_id_from_an_availability_answer_fronts_it_without_a_join(authed, family, fake_qbit) -> None:  # noqa: F811
    # Day-2 review: Play on a title someone else's queued download covers waits on it without joining it, and sends
    # the opaque id its answer gave. Requiring a join there left Play at "Waiting to start" (day 1's rescue undone).
    # Like /resume: that id comes only from an answer listing the download, so it says nothing new.
    _put(fake_qbit, THEIRS, RELEASE, state="queuedDL")
    # Day 3 (PT-12): only from Play's own ask (``plan``/``wait``), for a download qBittorrent has queued.
    opaque = family.get(AVAILABILITY, params={"plan": "true"}).json()["downloads"][0]["hash"]
    assert opaque.startswith("r")
    before = len(fake_qbit.calls)
    assert family.post(f"/api/torrents/{opaque}/front").status_code == 204
    assert TOP in fake_qbit.calls[before:]
    unknown = family.post(f"/api/torrents/r{'0' * (len(opaque) - 1)}/front")
    assert unknown.status_code == 404 and unknown.json()["detail"] == "There’s no download here waiting to start."
    fake_qbit.torrents[THEIRS]["progress"] = 1.0
    _fresh(family)
    assert family.post(f"/api/torrents/{opaque}/front").status_code == 404  # finished: nothing waits to start


def test_joining_it_as_play_does_lets_a_member_front_it(authed, family, fake_qbit) -> None:  # noqa: F811
    _put(fake_qbit, THEIRS, RELEASE, state="queuedDL")
    magnet = f"magnet:?xt=urn:btih:{THEIRS}&dn={RELEASE}"
    assert family.post("/api/torrents/magnet", json={"magnet": magnet, "attest_rights": True}).json()["joined"]
    _fresh(family)
    before = len(fake_qbit.calls)
    assert family.post(f"/api/torrents/{THEIRS}/front").status_code == 204  # Play sends the hash it joined
    assert TOP in fake_qbit.calls[before:]
    assert authed.post(f"/api/torrents/{THEIRS}/front").status_code == 204  # the administrator, as before
    fake_qbit.torrents[THEIRS]["progress"] = 1.0
    _fresh(family)
    assert family.post(f"/api/torrents/{THEIRS}/front").status_code == 404  # finished: nothing waits to start
