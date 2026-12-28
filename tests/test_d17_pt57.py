"""Day 17, pentest PT-57 (Low; docs/SECURITY.md "PT-57"): access rules while qBittorrent stalls.

The PT-13 check (``media._hidden_from``) opens every file while qBittorrent doesn't answer within QBIT_WAIT_SECONDS
(as the media list does: nothing is known to be downloading). The pentest (sandbox pt17, the fake qBittorrent paused)
found that this outlived the stall: Continue watching listed another account's download as a ready "Next: S1 E2" card
with its path, a Hide on it (DELETE) stored a 0:00 point, and a save (PUT) a point; with qBittorrent back, either point
opened the download to the member (``_member_of`` counted any point), at 17.6 % downloaded.

Now a point first saved during a stall is provisional (resumes, opens nothing), Hide's placeholder opens nothing, and
no next card names a file nobody knows is finished. The family's own saves of points they had keep working, and the
owner's next-episode card is unchanged.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import grab
from app.qbit import QbitUnavailable
from app.routers import media
from tests.test_d7_screens import SAFARI, _screen
from tests.test_d14_server import _file, named_afresh  # noqa: F401 - shared fixture
from tests.test_d16b_server import ADMIN_PACK, MEMBER_PACK, _episode, _own, two_packs  # noqa: F401 - fixture
from tests.test_episodes_library import net  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")
EPISODE = 1500.0


@contextmanager
def _stalled(state: Any, how: str = "timeout") -> Iterator[None]:
    """qBittorrent stops answering (the pentest paused its container), or answers an error (down)."""
    real = state.qbit.torrents

    async def torrents(category: str | None = None) -> list[dict[str, Any]]:  # QbitClient.torrents's signature
        if how == "down":
            raise QbitUnavailable("qBittorrent could not be reached")
        await asyncio.sleep(media.QBIT_WAIT_SECONDS + 1.0)
        return await real(category)

    state.qbit.torrents = torrents
    try:
        yield
    finally:
        del state.qbit.torrents
        state.qbit._read_cache.clear()


def _point(state: Any, media_id: int, username: str = "rowan") -> tuple[Any, ...] | None:
    with state.db.connect() as conn:
        row = conn.execute("SELECT position, duration, hidden, provisional FROM user_playback WHERE username=? "
                           "AND media_id=?", (username, media_id)).fetchone()
    return tuple(row) if row else None


def _put(client: TestClient, media_id: int, position: float, duration: float = EPISODE,
         minutes_ago: float = 0.0) -> int:
    at = time.time() - minutes_ago * 60
    return client.put(f"/api/playback/{media_id}",
                      json={"position": position, "duration": duration, "observed_at": at}).status_code


@contextmanager
def _member(client: TestClient) -> Iterator[TestClient]:
    screen = _screen(client, SAFARI)
    try:
        yield screen
    finally:
        screen.__exit__(None, None, None)


# ----- (a) a save or a Hide during a stall doesn't keep another account's download open


@pytest.mark.parametrize("how", ["timeout", "down"])
def test_a_save_during_a_stall_does_not_open_another_account_s_download_afterwards(two_packs, how: str) -> None:  # noqa: F811
    client, state, ids, _third, _member_hash = two_packs
    theirs = ids[_episode(ADMIN_PACK, 4)]  # the administrator's pack, E04 40 % downloaded
    with _member(client) as member:
        assert _put(member, theirs, 200) == 404, "qBittorrent answering: PT-13 hides it"
        with _stalled(state, how):
            started = time.monotonic()
            # day 22, PT-75: the stall decides by qBittorrent's last answer (was 204: the stall opened every file)
            assert _put(member, theirs, 200) == 404, "still another account's download, as at the last answer"
            took = time.monotonic() - started
        assert member.get(f"/api/media/{theirs}/display").status_code == 404, (
            "PT-57: with qBittorrent back the point kept it open (was 200: the pentest's E3 404 -> 200)")
        assert member.get(f"/api/media/{theirs}").status_code == 404
        assert _put(member, theirs, 400) == 404, "nor does a later save pass"
    print(f"PT-57 save during a stall ({how}): 404 in {took:.2f} s, then 404; point", _point(state, theirs))
    assert _point(state, theirs) is None, "day 22: nothing stored (was a provisional point)"


def test_a_hide_during_a_stall_does_not_open_another_account_s_download_afterwards(two_packs) -> None:  # noqa: F811
    client, state, ids, _third, _member_hash = two_packs
    theirs = ids[_episode(ADMIN_PACK, 4)]
    with _member(client) as member:
        with _stalled(state):
            assert member.delete(f"/api/playback/{theirs}").status_code == 204
        assert member.get(f"/api/media/{theirs}/display").status_code == 404, (
            "PT-57: Hide's hidden 0:00 point opened it (the pentest's /api/media/11 and /hls 200 at 17.6 %)")
        # day 22, PT-75: a later stall decides by the answer just read, so a save there is refused (was 204, a new
        # provisional point); the first stall had no answer since the start and nothing recorded for this pack
        with _stalled(state):
            assert _put(member, theirs, 300) == 404
        assert member.get(f"/api/media/{theirs}/display").status_code == 404
    assert _point(state, theirs)[0] == 0, "only Hide's 0:00 placeholder"


def test_a_placeholder_hide_opens_nothing_even_with_qbittorrent_answering(two_packs) -> None:  # noqa: F811
    """Hide's 0:00 placeholder was stored only for a file the account may reach (day 16). It no longer opens anything
    itself: once the member's other way in (here a handed id, as Play on someone else's download) lapses, it's hidden."""
    client, state, ids, _third, _member_hash = two_packs
    theirs = ids[_episode(ADMIN_PACK, 4)]
    with _member(client) as member:
        media.hand_media(state, "rowan", [theirs])
        assert member.delete(f"/api/playback/{theirs}").status_code == 204
        assert _point(state, theirs) == (0, 0, 1, 0)
        state._handed_media["rowan"][theirs] = time.monotonic() - 1
        assert member.get(f"/api/media/{theirs}/display").status_code == 404


def test_a_handed_id_saved_during_a_stall_is_a_real_point(two_packs) -> None:  # noqa: F811
    """Play on a title someone else is fetching hands its id (PT-13): a save during a stall then is sure, and keeps the
    file open once the hand-out lapses, as a save with qBittorrent answering does."""
    client, state, ids, _third, _member_hash = two_packs
    theirs = ids[_episode(ADMIN_PACK, 4)]
    with _member(client) as member:
        media.hand_media(state, "rowan", [theirs])
        with _stalled(state):
            assert _put(member, theirs, 200) == 204
        state._handed_media["rowan"][theirs] = time.monotonic() - 1
        assert member.get(f"/api/media/{theirs}/display").status_code == 200
    assert _point(state, theirs) == (200, EPISODE, 0, 0)


# ----- (b) Continue watching names no file nobody knows is finished during a stall


def test_no_next_card_for_another_account_s_download_during_a_stall(two_packs) -> None:  # noqa: F811
    client, state, ids, third, _member_hash = two_packs
    with _member(client) as member:
        assert _put(member, third["loose"], EPISODE, minutes_ago=5) == 204  # S1 E3 watched to the end
        assert member.get("/api/playback").json() == [], "qBittorrent answering: both E04 copies are others'"
        with _stalled(state):
            cards = member.get("/api/playback").json()
            upcoming = member.get("/api/playback/next-up").json()
        print("PT-57 member's Continue watching during a stall:",
              [(c["media"]["id"], c["media"]["rel_path"], c.get("up_next")) for c in cards], upcoming)
        assert cards == [], ("PT-57: was the administrator's E04 as a ready 'Next: S1 E4' card with its release path "
                             f"(ids {ids[_episode(ADMIN_PACK, 4)]}, {ids[_episode(MEMBER_PACK, 4)]})")
        assert upcoming == []
        member_cards = member.get("/api/playback").json()
    assert member_cards == [], "and nothing after it"


def test_a_stall_save_on_another_account_s_download_is_not_listed_in_continue_watching(two_packs) -> None:  # noqa: F811
    """The PT-57 team's remaining leak: after a save during a stall on another account's download, Continue watching
    listed it with its release path at 3:20 while ``/api/media/{id}`` answered 404."""
    client, state, ids, _third, _member_hash = two_packs
    theirs = ids[_episode(ADMIN_PACK, 4)]
    with _member(client) as member:
        with _stalled(state):
            assert _put(member, theirs, 200, minutes_ago=1) == 204
            stalled = member.get("/api/playback").json()
        assert _point(state, theirs) == (200, EPISODE, 0, 1)
        cards = member.get("/api/playback").json()
        print("PT-57 follow-up: member's Continue watching after a stall save:",
              [(c["media"]["id"], c["media"]["rel_path"], c["position"]) for c in cards], "during the stall:", stalled)
        assert cards == [], f"was [({theirs}, its release path, 200)] while /api/media/{theirs} answered 404"
        assert stalled == [], "qBittorrent not answering: a file not known finished stays out (fail closed)"
        assert member.get(f"/api/media/{theirs}").status_code == 404
        assert member.get(f"/api/playback/{theirs}").json()["position"] == 200, "the point itself is kept"
    owner = client.get("/api/playback").json()
    assert owner == [], "the administrator's own list is untouched (no point of theirs here)"


def test_a_handed_file_s_stall_point_lists_while_the_hand_out_holds(two_packs) -> None:  # noqa: F811
    """Play on someone else's download hands its id: a provisional point on it lists while the hand-out holds, as
    the file opens; once it lapses the point opens nothing, so it isn't listed."""
    client, state, ids, _third, _member_hash = two_packs
    theirs = ids[_episode(ADMIN_PACK, 4)]
    with _member(client) as member:
        with _stalled(state):
            assert _put(member, theirs, 200, minutes_ago=1) == 204
        media.hand_media(state, "rowan", [theirs])
        assert [c["media"]["id"] for c in member.get("/api/playback").json()] == [theirs]
        state._handed_media["rowan"][theirs] = time.monotonic() - 1
        assert member.get("/api/playback").json() == []


def test_the_hand_off_of_a_member_s_own_download_first_saved_during_a_stall(two_packs) -> None:  # noqa: F811
    """The family's path with a provisional point: the phone first saves the member's own download during a stall;
    the laptop, with qBittorrent back, resumes there, opens it and lists it; the next save makes the point real."""
    client, state, ids, _third, member_hash = two_packs
    _own(state, member_hash, MEMBER_PACK)
    mine = ids[_episode(MEMBER_PACK, 4)]
    with _member(client) as phone, _member(client) as laptop:
        with _stalled(state):
            assert _put(phone, mine, 200, minutes_ago=2) == 204
            assert _put(phone, mine, 260, minutes_ago=1) == 204
        assert _point(state, mine) == (260, EPISODE, 0, 1)
        assert laptop.get(f"/api/playback/{mine}").json()["position"] == 260, "the hand-off resumes at 4:20"
        assert laptop.get(f"/api/media/{mine}/display").status_code == 200
        assert [(c["media"]["id"], c["position"]) for c in laptop.get("/api/playback").json()] == [(mine, 260)]
        assert _put(laptop, mine, 290) == 204
        assert _point(state, mine) == (290, EPISODE, 0, 0), "an answered save makes it an ordinary point"
        assert [(c["media"]["id"], c["position"]) for c in phone.get("/api/playback").json()] == [(mine, 290)]


# ----- regressions: the family's own saves, the hand-off, the owner's next card


def test_a_member_s_own_resume_saves_during_a_stall_keep_working(two_packs) -> None:  # noqa: F811
    """The family's path: a point saved with qBittorrent answering, then saves through a stall from the phone, then the
    laptop resumes where the phone was and the file stays open (the point counts: nothing else opens it here)."""
    client, state, ids, _third, _member_hash = two_packs
    theirs = ids[_episode(ADMIN_PACK, 4)]
    media.hand_media(state, "rowan", [theirs])  # Play on the administrator's download handed it
    with _member(client) as phone, _member(client) as laptop:  # one TestClient's exit stops the app's qBittorrent
        assert _put(phone, theirs, 200, minutes_ago=3) == 204
        state._handed_media["rowan"][theirs] = time.monotonic() - 1  # the hand-out lapses; the point holds
        with _stalled(state):
            for at in (260, 320):
                assert _put(phone, theirs, at, minutes_ago=(3 - at / 200)) == 204
            assert phone.get(f"/api/playback/{theirs}").json()["position"] == 320
        assert _point(state, theirs) == (320, EPISODE, 0, 0), "an existing point keeps counting"
        assert laptop.get(f"/api/playback/{theirs}").json()["position"] == 320, "the hand-off resumes at 5:20"
        assert laptop.get(f"/api/media/{theirs}/display").status_code == 200
        cards = laptop.get("/api/playback").json()
        assert [(c["media"]["id"], c["position"]) for c in cards] == [(theirs, 320)], "Continue watching lists it"


def test_a_first_save_during_a_stall_resumes_and_a_later_save_makes_it_real(net, named_afresh) -> None:  # noqa: F811
    """A finished library film first played during a qBittorrent outage: its point resumes and lists as ever; the
    next save with qBittorrent answering makes it an ordinary point."""
    client = net.client
    state = client.app.state.cs
    from tests.test_accounts import create
    from tests.test_episodes_library import CH_DIR, CH_FILES

    create(client)
    film = {i["rel_path"]: i["id"] for i in client.get("/api/media", params={"page_size": 100}).json()["items"]}[
        f"{CH_DIR}/{CH_FILES[0]}"]
    with _member(client) as member:
        with _stalled(state):
            assert _put(member, film, 300, minutes_ago=2) == 204
            assert member.get(f"/api/playback/{film}").json()["position"] == 300
        assert _point(state, film) == (300, EPISODE, 0, 1)
        assert [c["media"]["id"] for c in member.get("/api/playback").json()] == [film]
        assert member.get(f"/api/media/{film}/display").status_code == 200, "a finished file is open to everyone"
        assert _put(member, film, 360) == 204
        assert [(c["media"]["id"], c["position"]) for c in member.get("/api/playback").json()] == [(film, 360)]
    assert _point(state, film) == (360, EPISODE, 0, 0)


def test_a_member_s_own_download_saved_during_a_stall_stays_theirs(two_packs) -> None:  # noqa: F811
    client, state, ids, _third, member_hash = two_packs
    _own(state, member_hash, MEMBER_PACK)
    mine = ids[_episode(MEMBER_PACK, 4)]
    with _member(client) as member:
        with _stalled(state):
            assert _put(member, mine, 200) == 204
        assert member.get(f"/api/media/{mine}/display").status_code == 200, "their own add opens it, as before"


SHOW = "Stall Show"


def _show(client: TestClient, media_root: Any) -> dict[str, int]:
    for episode in (2, 3, 4):
        _file(media_root, f"{SHOW}/Season 02/{SHOW} S02E{episode:02d}.mkv")
    client.app.state.cs.indexer.scan()
    items = client.get("/api/media", params={"q": SHOW, "page_size": 50}).json()["items"]
    return {i["rel_path"].rsplit(" ", 1)[-1].removesuffix(".mkv"): i["id"] for i in items}


def test_the_owner_s_next_episode_card_is_unchanged(authed: TestClient, media_root, named_afresh) -> None:  # noqa: F811
    """Day 16's owner P0: S2 E3 watched to the end lists S2 E4 at 0:00, with qBittorrent answering and during a stall
    (the administrator may play every file)."""
    ids = _show(authed, media_root)
    assert _put(authed, ids["S02E03"], EPISODE - 0.5, minutes_ago=5) == 204
    cards = authed.get("/api/playback").json()
    assert [(c["media"]["id"], c["position"], c["up_next"]["state"]) for c in cards] == [(ids["S02E04"], 0, "ready")]
    with _stalled(authed.app.state.cs):
        stalled = authed.get("/api/playback").json()
    assert [(c["media"]["id"], c["up_next"]["words"]) for c in stalled] == [(ids["S02E04"], "Next: S2 E4")]


def test_a_member_s_next_episode_card_shows_when_qbittorrent_answers_or_the_file_is_known_finished(
        authed: TestClient, media_root, named_afresh) -> None:  # noqa: F811
    from tests.test_accounts import create

    ids = _show(authed, media_root)
    create(authed)
    state = authed.app.state.cs
    with _member(authed) as member:
        assert _put(member, ids["S02E03"], EPISODE - 0.5, minutes_ago=5) == 204
        with _stalled(state):
            assert member.get("/api/playback").json() == [], "nothing says S2 E4 is finished: no card"
        cards = member.get("/api/playback").json()
        assert [(c["media"]["id"], c["up_next"]["words"]) for c in cards] == [(ids["S02E04"], "Next: S2 E4")]
        # Its page was opened with qBittorrent answering (PT-13's check found it finished and kept that 5 minutes):
        assert member.get(f"/api/media/{ids['S02E04']}/display").status_code == 200
        with _stalled(state):
            cards = member.get("/api/playback").json()
        assert [c["media"]["id"] for c in cards] == [ids["S02E04"]], "a file known finished keeps its card"


# ----- a new install without a VPN: its download client never answers, so every read is a "stall"


def _no_vpn_ever(state: Any, *, had_one: bool = False, answered: bool = False) -> None:
    """The last reading says no VPN (app/grab.py); ``had_one``: one was seen before; ``answered``: since the start."""
    state._grab_downloads = (time.monotonic(), "vpn")
    state.db.set_setting(grab.SEEN, "1" if had_one else "")
    state._coming_known = [] if answered else None
    state._finished_media = {}


@pytest.mark.parametrize(("had_one", "answered"), [(False, False), (True, False), (False, True)])
def test_a_member_of_an_install_that_never_had_a_vpn_has_a_continue_watching(
        authed: TestClient, media_root, named_afresh, had_one: bool, answered: bool) -> None:  # noqa: F811
    """The update test of the public version (docs/NEWCOMER-TEST.md, finding 10): positions saved, the row empty,
    because each point is provisional and nothing ever says its file is finished. Only for an install that never had
    a VPN: one whose VPN is out for now keeps PT-57's rule."""
    from tests.test_accounts import create

    ids = _show(authed, media_root)
    _file(media_root, "Quiet Harbour (2019)/Quiet Harbour (2019).mkv")
    authed.app.state.cs.indexer.scan()
    film = authed.get("/api/media", params={"q": "Quiet Harbour"}).json()["items"][0]["id"]
    create(authed)
    state = authed.app.state.cs
    with _member(authed) as member, _stalled(state, "down"):
        _no_vpn_ever(state, had_one=had_one, answered=answered)
        assert _put(member, film, 300, minutes_ago=9) == 204
        assert _put(member, ids["S02E03"], EPISODE - 0.5, minutes_ago=5) == 204
        assert _point(state, film) == (300, EPISODE, 0, 1), "still provisional: it opens nothing by itself (PT-57)"
        cards = [(c["media"]["id"], c["position"]) for c in member.get("/api/playback").json()]
    shown = not had_one and not answered
    assert cards == ([(ids["S02E04"], 0), (film, 300)] if shown else []), "the film at 5:00 and the next episode"


def test_without_a_vpn_but_with_a_recorded_download_the_stall_rules_stay(two_packs) -> None:  # noqa: F811
    """Data moved here from an install that fetched: what somebody's recorded download may hold stays out."""
    client, state, ids, _third, member_hash = two_packs
    theirs = ids[_episode(ADMIN_PACK, 4)]
    with _member(client) as member, _stalled(state, "down"):
        _no_vpn_ever(state)
        assert _put(member, theirs, 200, minutes_ago=1) == 204, "in no recorded download yet: it opens"
        assert [c["media"]["id"] for c in member.get("/api/playback").json()] == [theirs]
        _own(state, member_hash, ADMIN_PACK, "admin")
        state._finished_media = {}
        assert member.get("/api/playback").json() == []
