"""Day 3, pentest PT-12 (docs/SECURITY.md "Day 3: PT-11 and PT-12"): ``/front`` by opaque id had no ownership check.

Any member could promote any household download whose title they could name: read its opaque id from an ordinary
availability answer, then ``POST /api/torrents/<opaque>/front`` (204, qBittorrent moved it to the top), again and
again. Now a member's opaque-id front works only for a download their own Play ask listed in the last
PLAY_WAIT_SECONDS, only while qBittorrent has it queued, and FRONT_PER_MINUTE times a minute. Play's rescue of a
queued download someone else added (day-2 review) still works."""

from __future__ import annotations

import time

from app import watch
from app.routers import torrents
from tests.test_accounts import create, member
from tests.test_watch_member_view import AVAILABILITY, RELEASE, THEIRS, _put, family  # noqa: F401 - fixture

TOP = "/api/v2/torrents/topPrio"
PLAY = {"plan": "true"}  # what Play's asks carry (refreshAvailability from pressPlay); the sheet's own poll doesn't


def _fresh(client) -> None:
    client.app.state.cs.qbit._read_cache.clear()  # qbit.py's one-second read cache


def _tops(fake_qbit, before: int) -> int:
    return fake_qbit.calls[before:].count(TOP)


def test_the_pentest_sequence_no_longer_moves_someone_elses_download(authed, family, fake_qbit) -> None:  # noqa: F811
    # FINDINGS.md PT-12: another account's in-progress download, its opaque id read from a plain availability ask.
    opaque = family.get(AVAILABILITY).json()["downloads"][0]["hash"]
    assert opaque.startswith("r")
    before = len(fake_qbit.calls)
    refused = family.post(f"/api/torrents/{opaque}/front")
    assert refused.status_code == 404 and refused.json()["detail"] == torrents.NO_FRONT  # was 204
    # Play-shaped asks don't help while it is downloading (active): only a queued download is rescued.
    assert family.get(AVAILABILITY, params=PLAY).status_code == 200
    assert family.post(f"/api/torrents/{opaque}/front").status_code == 404
    # Queued, but this member's Play never asked about it (only the title sheet's poll): still no.
    fake_qbit.torrents[THEIRS]["state"] = "queuedDL"
    _fresh(family)
    family.app.state.cs._play_waits.clear()  # type: ignore[attr-defined]
    assert family.get(AVAILABILITY).status_code == 200
    assert family.post(f"/api/torrents/{opaque}/front").status_code == 404
    assert _tops(fake_qbit, before) == 0, "qBittorrent was never asked to move it"


def test_plays_rescue_of_someone_elses_queued_download_still_works(authed, family, fake_qbit) -> None:  # noqa: F811
    _put(fake_qbit, THEIRS, RELEASE, state="queuedDL")
    row = family.get(AVAILABILITY, params=PLAY).json()["downloads"][0]
    assert row["hash"].startswith("r") and row["wait"]["stage"] == "queued"
    before = len(fake_qbit.calls)
    assert family.post(f"/api/torrents/{row['hash']}/front").status_code == 204
    assert _tops(fake_qbit, before) == 1
    # A held Play ask (``wait``/``since``) notes it too.
    family.app.state.cs._play_waits.clear()  # type: ignore[attr-defined]
    version = family.get(AVAILABILITY).json()["version"]
    assert family.get(AVAILABILITY, params={"wait": 0.3, "since": version}).status_code == 200
    assert family.post(f"/api/torrents/{row['hash']}/front").status_code == 204


def test_another_members_play_wait_is_not_this_members(authed, family, fake_qbit) -> None:  # noqa: F811
    _put(fake_qbit, THEIRS, RELEASE, state="queuedDL")
    create(authed, "sister")
    sister = member(authed, "sister")
    opaque = family.get(AVAILABILITY, params=PLAY).json()["downloads"][0]["hash"]  # member B's Play waits on it
    before = len(fake_qbit.calls)
    assert sister.post(f"/api/torrents/{opaque}/front").status_code == 404  # member S only knows the id
    assert _tops(fake_qbit, before) == 0


def test_a_wait_expires(authed, family, fake_qbit, monkeypatch) -> None:  # noqa: F811
    _put(fake_qbit, THEIRS, RELEASE, state="queuedDL")
    monkeypatch.setattr(watch, "PLAY_WAIT_SECONDS", 0.2)
    opaque = family.get(AVAILABILITY, params=PLAY).json()["downloads"][0]["hash"]
    time.sleep(0.3)
    assert family.post(f"/api/torrents/{opaque}/front").status_code == 404


def test_a_member_fronts_someone_elses_download_at_most_three_times_a_minute(authed, family, fake_qbit) -> None:  # noqa: F811
    _put(fake_qbit, THEIRS, RELEASE, state="queuedDL")
    opaque = family.get(AVAILABILITY, params=PLAY).json()["downloads"][0]["hash"]
    before = len(fake_qbit.calls)
    codes = [family.post(f"/api/torrents/{opaque}/front") for _ in range(5)]
    assert [c.status_code for c in codes] == [204, 204, 204, 429, 429]
    assert int(codes[3].headers["retry-after"]) >= 1
    assert _tops(fake_qbit, before) == torrents.FRONT_PER_MINUTE == 3
    # The administrator is not limited, by hash or by opaque id; a member's own (joined) download by hash neither.
    assert authed.post(f"/api/torrents/{THEIRS}/front").status_code == 204
    assert authed.post(f"/api/torrents/{opaque}/front").status_code == 204
    magnet = f"magnet:?xt=urn:btih:{THEIRS}&dn={RELEASE}"
    assert family.post("/api/torrents/magnet", json={"magnet": magnet, "attest_rights": True}).json()["joined"]
    _fresh(family)
    assert family.post(f"/api/torrents/{THEIRS}/front").status_code == 204


def test_finished_active_and_unknown_read_alike(authed, family, fake_qbit) -> None:  # noqa: F811
    _put(fake_qbit, THEIRS, RELEASE, state="queuedDL")
    opaque = family.get(AVAILABILITY, params=PLAY).json()["downloads"][0]["hash"]
    answers = []
    for change in ({"state": "downloading"}, {"progress": 1.0, "state": "uploading"}):
        fake_qbit.torrents[THEIRS].update(change)
        _fresh(family)
        answers.append(family.post(f"/api/torrents/{opaque}/front"))
    answers.append(family.post(f"/api/torrents/r{'0' * 23}/front"))
    assert {(a.status_code, a.json()["detail"]) for a in answers} == {(404, torrents.NO_FRONT)}
