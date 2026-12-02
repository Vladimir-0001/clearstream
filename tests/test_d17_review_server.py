"""Day-17 review fixes, server (docs/SECURITY.md "PT-57", "Day-17 review"; docs/EPISODES.md "Day 17" review notes).

1. During a qBittorrent stall PT-57 kept a member's file listed only while the PT-13 check's 5-minute memory
   (``media._known_finished``) knew it finished: after five quiet minutes one slow answer, or any outage over five
   minutes, dropped every member's "Next: S2 E4" card (and the Library's resume with it) and a provisional point on a
   long-finished film. A finished sighting is now kept in the database (``media_finished``) and read during a stall.
2. A member's own download: their provisional point on it was dropped during a stall.
3. The Library rebuilt Continue watching on every read after a finish: a read finished within
   WATCHING_REUSE_SECONDS now answers it (``GET /api/playback`` itself is still answered afresh).
4. ``_finish_point`` counted credits found up to 600 s before the end: never before FINISH_FLOOR (85 %) now; and the
   Library's resume-to-next carries the finish's ``played_at``, as the Continue watching card.

Each stall here is "10 minutes on": the 5-minute memory is emptied first (``_lapse``).
"""

from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import credits
from app.routers import media, playback
from tests.test_d14_server import _file, named_afresh  # noqa: F401 - shared fixture
from tests.test_d16b_server import ADMIN_PACK, MEMBER_PACK, _episode, _own, two_packs  # noqa: F401 - fixture
from tests.test_d17_finish import _credits
from tests.test_d17_pt57 import EPISODE, _member, _point, _put, _stalled
from tests.test_episodes_library import net  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")
SHOW = "Review Show"


@pytest.fixture(autouse=True)
def own_credits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(credits, "_memory", {})


def _show(client: TestClient, media_root: Any) -> dict[str, int]:
    for episode in (2, 3, 4):
        _file(media_root, f"{SHOW}/Season 02/{SHOW} S02E{episode:02d}.mkv")
    client.app.state.cs.indexer.scan()
    items = client.get("/api/media", params={"q": SHOW, "page_size": 50}).json()["items"]
    return {i["rel_path"].rsplit(" ", 1)[-1].removesuffix(".mkv"): i["id"] for i in items}


def _kept(state: Any, *want: int, wait: float = 3.0) -> dict[int, tuple[Any, ...]]:
    """``media_finished`` once the background writer has written ``want`` (it runs off the event loop; a TestClient
    request outside ``with`` ends its loop before the thread commits), else after a short settle."""
    deadline, settle = time.monotonic() + wait, time.monotonic() + 0.3
    while True:
        with state.db.connect() as conn:
            rows = {int(r[0]): tuple(r[1:]) for r in conn.execute(
                "SELECT media_id, rel_path, size, mtime, seen_at FROM media_finished")}
        now = time.monotonic()
        if (set(want) <= set(rows) and (want or now > settle)) or now > deadline:
            return rows
        time.sleep(0.02)


def _lapse(state: Any) -> None:
    """Ten minutes on: the PT-13 check's 5-minute memory has lapsed (``FINISHED_MEDIA_SECONDS``)."""
    for media_id, (stamp, _until) in list((getattr(state, "_finished_media", None) or {}).items()):
        state._finished_media[media_id] = (stamp, time.monotonic() - 1)


def _cards(client: TestClient) -> list[tuple[int, float, str | None]]:
    r = client.get("/api/playback")
    assert r.status_code == 200, r.text
    return [(c["media"]["id"], c["position"], (c.get("up_next") or {}).get("words")) for c in r.json()]


# ----- 1. a long stall keeps a member's Next card and their points on finished files


@pytest.mark.parametrize("how", ["timeout", "down"])
def test_a_ten_minute_stall_keeps_a_member_s_next_card_and_the_hand_off(authed: TestClient, media_root,
                                                                        named_afresh, how: str) -> None:  # noqa: F811
    from tests.test_accounts import create

    ids = _show(authed, media_root)
    create(authed)
    state = authed.app.state.cs
    with _member(authed) as phone, _member(authed) as laptop:
        assert _put(phone, ids["S02E03"], EPISODE - 0.5, minutes_ago=15) == 204  # S2 E3 watched to the end
        assert _cards(phone) == [(ids["S02E04"], 0, "Next: S2 E4")], "qBittorrent answering"
        kept = _kept(state, ids["S02E04"])
        assert ids["S02E04"] in kept, "the ready next episode is a finished sighting, kept in the database"
        _lapse(state)
        with _stalled(state, how):
            started = time.monotonic()
            stalled = _cards(laptop)
            took = time.monotonic() - started
            print(f"review 1 ({how}): member's Continue watching 10 min into a stall: {stalled} in {took:.2f} s")
            assert stalled == [(ids["S02E04"], 0, "Next: S2 E4")], "was []: the 5-minute memory had lapsed"
            library = laptop.get("/api/library", params={"q": SHOW}).json()["items"]
            assert [(g["resume"] or {}).get("media", {}).get("id") for g in library] == [ids["S02E04"]], (
                "the Library's resume names the same next episode")
            # the hand-off during the stall: the phone plays S2 E4 to 5:00, the laptop resumes there
            assert _put(phone, ids["S02E04"], 300, minutes_ago=1) == 204
            assert _cards(laptop) == [(ids["S02E04"], 300, None)]
            assert laptop.get(f"/api/playback/{ids['S02E04']}").json()["position"] == 300
        assert _point(state, ids["S02E04"]) == (300, EPISODE, 0, 0), "a file cleared as finished: a sure point"
        assert _kept(state, ids["S02E04"])[ids["S02E04"]][3] == kept[ids["S02E04"]][3], "a stall never renews a sighting's age"


def test_a_provisional_point_on_a_finished_film_stays_listed_through_a_long_outage(net, named_afresh) -> None:  # noqa: F811
    """A film first played during an outage (provisional), then qBittorrent answers once (any read clears the file),
    then a second outage ten minutes later: the point stays in Continue watching (the hand-off card)."""
    client = net.client
    state = client.app.state.cs
    from tests.test_accounts import create
    from tests.test_episodes_library import CH_DIR, CH_FILES

    create(client)
    film = {i["rel_path"]: i["id"] for i in client.get("/api/media", params={"page_size": 100}).json()["items"]}[
        f"{CH_DIR}/{CH_FILES[0]}"]
    with _member(client) as phone, _member(client) as laptop:
        with _stalled(state, "down"):
            assert _put(phone, film, 300, minutes_ago=2) == 204
        assert _point(state, film) == (300, EPISODE, 0, 1), "never cleared before: provisional (PT-57)"
        assert [c[0] for c in _cards(laptop)] == [film], "qBittorrent answering: listed, and cleared"
        assert film in _kept(state, film)
        _lapse(state)
        with _stalled(state, "down"):
            cards = _cards(laptop)
            print("review 1: a provisional point on a finished film, 10 min into an outage:", cards)
            assert cards == [(film, 300, None)], "was []: unreachable() dropped it once the memory lapsed"
            assert laptop.get(f"/api/media/{film}/display").status_code == 200


def test_another_account_s_download_never_appears_however_long_the_stall(two_packs) -> None:  # noqa: F811
    """PT-57's property stands: nothing clears a file still downloading, so neither its Next card nor a stall point
    on it is listed, before or after the memory lapses."""
    client, state, ids, third, _member_hash = two_packs
    theirs = {ids[_episode(ADMIN_PACK, 4)], ids[_episode(MEMBER_PACK, 4)]}
    with _member(client) as member:
        assert client.get("/api/library").status_code == 200  # the administrator's Library read clears files
        assert _put(member, third["loose"], EPISODE, minutes_ago=5) == 204  # S1 E3 watched to the end
        assert member.get("/api/playback").json() == []
        assert member.get("/api/library").status_code == 200
        kept = _kept(state, third["loose"])
        assert third["loose"] in kept and not theirs & set(kept), "only finished files are cleared"
        _lapse(state)
        with _stalled(state):
            for media_id in theirs:  # day 22, PT-75: shut during the stall too (was 204, a provisional point)
                assert _put(member, media_id, 200, minutes_ago=1) == 404
            cards = member.get("/api/playback").json()
            upcoming = member.get("/api/playback/next-up").json()
        assert cards == [] and upcoming == [], [(c["media"]["id"], c["media"]["rel_path"]) for c in cards]
        assert all(_point(state, i) is None for i in theirs), "no point at all"
        assert all(member.get(f"/api/media/{i}/display").status_code == 404 for i in theirs)


def test_a_cleared_file_written_again_is_not_cleared(authed: TestClient, media_root, named_afresh) -> None:  # noqa: F811
    """A sighting holds only while the indexed file is the one cleared: a download writing it again changes its size
    and mtime at the next scan, and then the stall rule holds (no card)."""
    from tests.test_accounts import create

    ids = _show(authed, media_root)
    create(authed)
    state = authed.app.state.cs
    with _member(authed) as member:
        assert _put(member, ids["S02E03"], EPISODE - 0.5, minutes_ago=15) == 204
        assert [c[0] for c in _cards(member)] == [ids["S02E04"]]
        assert ids["S02E04"] in _kept(state, ids["S02E04"])
        path = media_root / f"{SHOW}/Season 02/{SHOW} S02E04.mkv"
        path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 256)  # written again
        state.indexer.scan()
        _lapse(state)
        with _stalled(state):
            assert _cards(member) == [], "not the file that was cleared"
    with state.db.connect() as conn:  # removing a download deletes its rows: the sighting goes with it
        conn.execute("DELETE FROM media WHERE id=?", (ids["S02E04"],))
    assert ids["S02E04"] not in _kept(state)


# ----- 2. a member's own download during a stall


def test_a_member_s_own_download_s_stall_point_lists_during_the_stall(two_packs) -> None:  # noqa: F811
    client, state, ids, _third, member_hash = two_packs
    _own(state, member_hash, MEMBER_PACK)
    assert client.get("/api/library").status_code == 200  # attribution records where the member's download landed
    with state.db.connect() as conn:
        assert conn.execute("SELECT rel_path FROM submissions WHERE username='rowan'").fetchone()[0] == MEMBER_PACK
    mine, theirs = ids[_episode(MEMBER_PACK, 4)], ids[_episode(ADMIN_PACK, 4)]
    with _member(client) as phone, _member(client) as laptop:
        with _stalled(state):
            assert _put(phone, mine, 200, minutes_ago=2) == 204
            # Day 22 (PT-75): the administrator's pack, still coming at qBittorrent's last answer, stays shut in a stall.
            assert _put(phone, theirs, 300, minutes_ago=1) == 404
            cards = _cards(laptop)
            print("review 2: own download's stall point during the stall:", cards)
            assert cards == [(mine, 200, None)], "was []: any stall mark hid it, though the download is theirs"
        assert _point(state, mine)[3] == 1, "still provisional: a stall never makes a point sure by a name or path"
        assert _cards(laptop) == [(mine, 200, None)], "qBittorrent back: their own add opens and lists it"


# ----- 3. the Library reuses a Continue watching read that just finished


def test_the_library_reuses_a_just_finished_continue_watching_read(
        authed: TestClient, media_root, named_afresh, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    ids = _show(authed, media_root)
    assert _put(authed, ids["S02E03"], EPISODE - 0.5, minutes_ago=5) == 204
    real, calls = playback._continue_watching, []

    async def continue_watching(state: Any, username: str) -> tuple[list[Any], list[Any]]:  # the real signature
        calls.append(username)
        return await real(state, username)

    monkeypatch.setattr(playback, "_continue_watching", continue_watching)

    def resume() -> tuple[Any, ...]:
        found = authed.get("/api/library", params={"q": SHOW}).json()["items"][0]["resume"]
        return found["media"]["id"], found["played_at"]

    assert [c[0] for c in _cards(authed)] == [ids["S02E04"]] and len(calls) == 1
    finish = authed.get(f"/api/playback/{ids['S02E03']}").json()["updated_at"]
    assert resume() == (ids["S02E04"], pytest.approx(finish)), "played_at: the finish (was the next file's own, 0)"
    assert resume()[0] == ids["S02E04"]
    print("review 3: Continue watching builds for GET /api/playback + 2 Library reads:", len(calls))
    assert len(calls) == 1, "the Library rebuilt Continue watching on every read"
    _cards(authed)
    assert len(calls) == 2, "GET /api/playback is always answered afresh"
    assert _put(authed, ids["S02E02"], 30) == 204  # a save: the next read is afresh
    resume()
    assert len(calls) == 3
    monkeypatch.setattr(playback, "WATCHING_REUSE_SECONDS", 0.0)
    resume()
    assert len(calls) == 4, "past WATCHING_REUSE_SECONDS: afresh"


# ----- 4. no finish before 85 %


def test_early_credits_never_finish_an_episode_at_60_percent(authed: TestClient, media_root, named_afresh) -> None:  # noqa: F811
    ids = _show(authed, media_root)
    _credits(authed, ids["S02E03"], 900.0)  # a long black run at 15:00 of a 25-minute episode (600 s before the end)
    assert _put(authed, ids["S02E03"], 905.0, minutes_ago=2) == 204
    assert authed.get(f"/api/playback/{ids['S02E03']}").json()["position"] == 905.0, "was rewritten to 1425 (95 %)"
    assert _cards(authed) == [(ids["S02E03"], 905.0, None)], "Resume S2 E3, not Next: S2 E4"
    assert _put(authed, ids["S02E03"], 1290.0, minutes_ago=1) == 204  # 86 %, past the credits: the Up next card
    assert authed.get(f"/api/playback/{ids['S02E03']}").json()["position"] >= EPISODE * playback.FINISHED_AT
    assert [c[2] for c in _cards(authed)] == ["Next: S2 E4"]


def test_the_finished_record_is_rollback_safe(authed: TestClient) -> None:
    """Additive: a table of its own that no older build reads; dropping it loses nothing but stall listings."""
    state = authed.app.state.cs
    with state.db.connect() as conn:
        columns = [r[1] for r in conn.execute("PRAGMA table_info(media_finished)")]
        conn.execute("DROP TABLE media_finished")
    assert columns == ["media_id", "rel_path", "size", "mtime", "seen_at"]
    row = {"id": 1, "root_index": 0, "rel_path": "x.mkv", "size": 1, "mtime": 1.0}
    media._write_finished(state)  # nothing queued: nothing to do
    with pytest.raises(Exception):  # noqa: B017 - the table is gone: a stall reads "not known" (``_cleared``)
        media._finished_kept(state, [row])
