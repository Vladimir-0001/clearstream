"""Day 16 mid-day, Android + next_status team (docs/PLAY-NOW.md "Day 16: Android follow-ups"), D16b-2.

``/display``'s ``next_status.media_id`` for an episode still downloading took the first copy by path
(``files[0]``) and asked PT-13's rule about that one only. With two copies on their way (an administrator's pack and
a member's own), the member got ``null`` though their own copy plays, and device QA saw different answers for the
same account depending on which S1 E3 file was asked. Now it is the first copy this account may play, the same for
every file of the show; ``null`` when every copy is another account's (PT-13, the day-14 rule, unchanged).
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.test_accounts import create
from tests.test_d7_screens import SAFARI, _screen
from tests.test_d14_server import _downloading, _file, _status, named_afresh  # noqa: F401 - shared fixture
from tests.test_episodes_library import CH_DIR, CH_FILES, KESTRELYN, _local, net  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")
# Two season packs on their way, each with E01-E03 whole and E04 at 40 %. The administrator's sorts first by path.
ADMIN_PACK, MEMBER_PACK = "Kestrelyn.S01.1080p.WEB.H264-GRP", "Kestrelyn.S01.720p.WEB.H264-SBX"


def _episode(pack: str, n: int) -> str:
    return f"{pack}/{pack.replace('S01', f'S01E0{n}')}.mkv"


def _ids(client: Any) -> dict[str, int]:
    return {i["rel_path"]: i["id"] for i in client.get("/api/media", params={"page_size": 100}).json()["items"]}


@pytest.fixture
def two_packs(net, named_afresh, media_root, fake_qbit, monkeypatch):  # noqa: F811
    """The loose E01-E03 (the net fixture's), and both packs downloading; the second is the member's own add."""
    client = net.client
    state = client.app.state.cs
    for pack in (ADMIN_PACK, MEMBER_PACK):
        for n in (3, 4):
            _file(media_root, _episode(pack, n))
    state.indexer.scan()
    _local(client, KESTRELYN)  # the catalog knows the show: E04 is the next one
    for pack in (ADMIN_PACK, MEMBER_PACK):
        _downloading(client, fake_qbit, pack, 0.6, name=pack)
    member_hash = list(fake_qbit.torrents)[-1]

    async def files(info_hash: str) -> list[dict[str, Any]]:  # qbit.QbitClient.files's signature
        pack = fake_qbit.torrents[info_hash]["name"]
        return [{"name": _episode(pack, 3), "progress": 1.0}, {"name": _episode(pack, 4), "progress": 0.4}]

    monkeypatch.setattr(state.qbit, "files", files)
    create(client)
    ids = _ids(client)
    third = {"loose": ids[f"{CH_DIR}/{CH_FILES[2]}"], "admin pack": ids[_episode(ADMIN_PACK, 3)],
             "member pack": ids[_episode(MEMBER_PACK, 3)]}
    return client, state, ids, third, member_hash


def _own(state: Any, digest: str, name: str, username: str = "rowan") -> None:
    with state.db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES (1, 'magnet', 'm', ?, ?, ?)", (digest, name, username))
    # The app's own add paths forget the shared Downloads view (VIEW_TTL 10 s); a row written straight to the database
    # must too, or a read within 10 s still sees the old owner (a CI-only flake on day 20's record PR).
    from app.routers import torrents
    torrents.invalidate_downloads_view()


def _answers(client: Any, third: dict[str, int]) -> dict[str, Any]:
    return {name: _status(client, mid) for name, mid in third.items()}


def test_the_member_s_own_copy_is_next_whichever_s1_e3_is_asked(two_packs) -> None:
    client, state, ids, third, member_hash = two_packs
    _own(state, member_hash, MEMBER_PACK)
    member = _screen(client, SAFARI)
    try:
        answers = _answers(member, third)
    finally:
        member.__exit__(None, None, None)
    print("D16b-2 member, own pack + admin pack:", {k: v and v["media_id"] for k, v in answers.items()})
    for name, coming in answers.items():
        assert coming is not None and (coming["state"], coming["episode"]) == ("downloading", 4), name
        assert coming["media_id"] == ids[_episode(MEMBER_PACK, 4)], (
            f"asked from the {name} S1 E3: before D16b-2 the first copy by path (the administrator's) was asked, so null")
        assert coming["progress"] == 0.4
    # And it plays for them (the same PT-13 rule the route dependency applies).
    member = _screen(client, SAFARI)
    try:
        assert member.get(f"/api/media/{ids[_episode(MEMBER_PACK, 4)]}/display").status_code == 200
    finally:
        member.__exit__(None, None, None)


def test_another_account_s_copies_stay_null_for_every_s1_e3(two_packs) -> None:
    """The pentest note (PT-13; day-14 review P3 #8): another account's download says it is on its way, without an id."""
    client, _state, _ids_, third, _member_hash = two_packs
    member = _screen(client, SAFARI)
    try:
        answers = _answers(member, third)
    finally:
        member.__exit__(None, None, None)
    assert {name: (c["state"], c["media_id"], c["progress"]) for name, c in answers.items()} == dict.fromkeys(
        third, ("downloading", None, 0.4))


def test_the_administrator_gets_the_same_first_copy_from_every_s1_e3(two_packs) -> None:
    client, _state, ids, third, _member_hash = two_packs
    assert {c["media_id"] for c in _answers(client, third).values()} == {ids[_episode(ADMIN_PACK, 4)]}


def test_a_finished_copy_is_still_ready_before_any_download(two_packs, media_root) -> None:
    """The binge path's ready case is unchanged: a finished E04 beside the downloads is the one Next plays."""
    client, state, _ids_, third, _member_hash = two_packs
    _file(media_root, f"{CH_DIR}/Kestrelyn.S01.E04.The.Common.Good.1080p.BluRay.x264-QFX.mkv")
    state.indexer.scan()
    ready = _ids(client)[f"{CH_DIR}/Kestrelyn.S01.E04.The.Common.Good.1080p.BluRay.x264-QFX.mkv"]
    member = _screen(client, SAFARI)
    try:
        answers = _answers(member, third)
    finally:
        member.__exit__(None, None, None)
    assert {name: (c["state"], c["media_id"]) for name, c in answers.items()} == dict.fromkeys(third, ("ready", ready))
