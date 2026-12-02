"""Day 4, player team: two small security items (docs/SECURITY.md "Day 4: resume by hash, the piece-map accessor").

- ``POST /api/torrents/{id}/resume`` by raw info hash let any member resume anyone's unfinished download, and 204
  against 404 said whether a given hash was downloading here and whether it had finished (day 3's note). PT-9's
  membership rule now applies, as for ``/front``: an account that added or joined it, or the administrator. Play is
  unaffected: a member's availability answer gives the real hash only of downloads they added or joined, and the
  opaque id otherwise, which stays open to anyone for an unfinished download.
- ``watch._look`` read ``partial.Pieces._cache`` directly; it now asks ``Pieces.landed``.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

from app import partial, watch
from tests.test_watch_member_view import AVAILABILITY, RELEASE, THEIRS, _put, family  # noqa: F401 - fixture

START = "/api/v2/torrents/start"


def _fresh(client) -> None:
    client.app.state.cs.qbit._read_cache.clear()


def test_a_member_cannot_resume_someone_elses_download_by_hash(authed, family, fake_qbit) -> None:  # noqa: F811
    _put(fake_qbit, THEIRS, RELEASE, state="stoppedDL")
    before = len(fake_qbit.calls)
    by_hash = family.post(f"/api/torrents/{THEIRS}/resume")
    absent = family.post(f"/api/torrents/{'9' * 40}/resume")
    assert by_hash.status_code == absent.status_code == 404  # was 204 and 404
    assert by_hash.json()["detail"] == absent.json()["detail"], "one answer: no oracle"
    assert START not in fake_qbit.calls[before:], "someone else's download was not resumed"
    assert fake_qbit.torrents[THEIRS]["state"] == "stoppedDL"


def test_play_resumes_by_the_id_its_answer_gave_before_and_after_joining(authed, family, fake_qbit) -> None:  # noqa: F811
    _put(fake_qbit, THEIRS, RELEASE, state="stoppedDL")
    # What pressPlay sends (`d.hash`): the opaque id for a download this member didn't add or join.
    sent = family.get(AVAILABILITY, params={"plan": "true"}).json()["downloads"][0]["hash"]
    assert sent.startswith("r")
    assert family.post(f"/api/torrents/{sent}/resume").status_code == 204
    assert fake_qbit.torrents[THEIRS]["state"] == "downloading"
    # Once joined (Play's add of someone's download), the answer carries the real hash, and resume takes it.
    magnet = f"magnet:?xt=urn:btih:{THEIRS}&dn={RELEASE}"
    assert family.post("/api/torrents/magnet", json={"magnet": magnet, "attest_rights": True}).json()["joined"]
    _put(fake_qbit, THEIRS, RELEASE, state="stoppedDL")
    _fresh(family)
    sent = family.get(AVAILABILITY, params={"plan": "true", "hashes": THEIRS}).json()["downloads"][0]["hash"]
    assert sent == THEIRS
    assert family.post(f"/api/torrents/{sent}/resume").status_code == 204
    assert fake_qbit.torrents[THEIRS]["state"] == "downloading"
    fake_qbit.torrents[THEIRS]["progress"] = 1.0
    _fresh(family)
    assert family.post(f"/api/torrents/{THEIRS}/resume").status_code == 404  # finished: sharing it stays the owner's


def test_the_owner_and_the_administrator_resume_by_hash_as_before(authed, family, fake_qbit) -> None:  # noqa: F811
    _put(fake_qbit, THEIRS, RELEASE, state="stoppedDL")
    assert authed.post(f"/api/torrents/{THEIRS}/resume").status_code == 204  # the administrator added it
    mine = "c" * 40
    magnet = f"magnet:?xt=urn:btih:{mine}&dn=Other.Film.2011.1080p"
    assert family.post("/api/torrents/magnet", json={"magnet": magnet, "attest_rights": True}).status_code == 201
    _put(fake_qbit, mine, "Other.Film.2011.1080p", state="stoppedDL")
    fake_qbit.torrents[mine]["progress"] = 1.0
    _fresh(family)
    assert family.post(f"/api/torrents/{mine}/resume").status_code == 204  # their own, finished included


def test_pieces_landed_reads_the_shared_map_without_asking() -> None:
    class Qbit:
        async def piece_states(self, _digest: str) -> list[int]:
            raise AssertionError("landed never asks qBittorrent")

    pieces = partial.Pieces(Qbit())
    assert pieces.landed("a" * 40) is None
    pieces._cache["a" * 40] = (time.monotonic(), [partial.HAVE, 0, partial.HAVE, 1])
    assert pieces.landed("a" * 40) == 2


def test_the_held_asks_look_uses_the_accessor() -> None:
    class Landed:  # no ``_cache``: _look must not reach into Pieces' internals
        def landed(self, digest: str) -> int | None:
            return {"a" * 40: 3}.get(digest)

    class Qbit:
        async def torrents(self) -> list[dict[str, Any]]:
            return []

    seen = asyncio.run(watch._look(SimpleNamespace(qbit=Qbit()), Landed(), {"a" * 40, "b" * 40}, set()))
    assert seen[0] == (3, None)
