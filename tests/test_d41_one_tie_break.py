"""Day 41 round 12 (docs/STREAMING.md "Day 41 round 12: one tie-break"): Home, the Library and the household review
break equal save stamps one way, ``playback.point_rank``. The desk's delta review of r11 found two places that broke
them differently:

- P1: on equal finish stamps Home moved the show on from the HIGHER media id while the household review kept the
  LOWEST, so Home recommended E3 while the review protected E2, and a stale removal pick of E3 was accepted (200).
- P2: ``continue_window`` cut Continue's 50 points before the (stamp, media id) order, so with 49 newer films an
  ordinary save took the last place from a higher-id episode at the download's edge: Home resumed the lower id, the
  Library the higher one."""
from __future__ import annotations

import asyncio
import time

from fastapi.testclient import TestClient

from app.routers import playback
from tests.test_accounts import create
from tests.test_d40_library_use import PRIVATE, URL, read, shelf  # noqa: F401 - fixture

DAY = 86400


def test_r12_p1_equal_finish_stamps_protect_the_episode_home_recommends(authed: TestClient, shelf,  # noqa: F811
                                                                          media_root) -> None:
    """Three episodes, each indexed on its own so E1 < E2 < E3 by media id. E2 and E1 are finished at one moment (E2
    saved first). Home moves the show on from the higher id (E2) and recommends E3; the household review must protect
    the same E3, so a removal pick of it read before those finishes is refused (409)."""
    state, _ = shelf
    create(authed, PRIVATE)
    ids = {}
    for episode in (1, 2, 3):
        (media_root / f"Tide.S01E0{episode}.mkv").write_bytes(b"video" * 500)
        state.indexer.scan()
        with state.db.connect() as conn:
            conn.execute("UPDATE media SET indexed_at=?", (time.time() - 220 * DAY,))
            ids[episode] = conn.execute("SELECT id FROM media WHERE rel_path=?",
                                        (f"Tide.S01E0{episode}.mkv",)).fetchone()[0]
    assert ids[1] < ids[2] < ids[3]
    before = read(authed)["Tide"]["children"][0]["children"]
    stale = before[2]["pick"]
    assert stale, before
    at = time.time() - 2 * DAY
    with state.db.connect() as conn:
        for episode in (2, 1):
            conn.execute("INSERT INTO user_playback(username,media_id,position,duration,updated_at) "
                         "VALUES(?,?,100,100,?)", (PRIVATE, ids[episode], at))
    cards, _ = asyncio.run(playback._continue_watching(state, PRIVATE))
    tide = [c.media.id for c in cards if c.media.id in ids.values()]
    assert tide == [ids[3]], f"Home recommends {tide} (E1={ids[1]}, E2={ids[2]}, E3={ids[3]})"
    episodes = read(authed)["Tide"]["children"][0]["children"]
    protected = [i + 1 for i, e in enumerate(episodes) if e["next"]]
    status = authed.post(URL, json={"pick": stale}).status_code
    assert (protected, status) == ([3], 409), f"the household review protects E{protected}; stale E3 pick: {status}"


def test_r12_p2_the_last_continue_place_goes_to_the_episode_the_library_resumes(authed: TestClient, media_root,
                                                                                   fake_qbit) -> None:
    """49 newer unfinished films and two episodes of one show saved at one moment: the lower id at 500/1500, the higher
    id at the download's edge (1455/1500, still coming). Continue's last of 50 places goes to the higher id, as the
    Library's ``resume_target`` picks it, so Home and the Library resume the same episode. Was: the window kept the
    ordinary save (stable sort by stamp alone) and sorted by media id only after the cut."""
    from tests.test_d10_resume import _show
    from tests.test_d14_followup_server import _downloading

    ids = _show(authed, media_root)
    (_, low), (edge_name, edge) = sorted(((n, ids[n]) for n in ("S02E01", "S02E02")), key=lambda p: p[1])
    seen = time.time() - 600
    for mid, point in ((low, 500), (edge, 1455)):
        assert authed.put(f"/api/playback/{mid}",
                          json={"position": point, "duration": 1500, "observed_at": seen}).status_code == 204
    for i in range(49):
        film = media_root / f"Newer Film {i:02d} (2010)" / f"Newer Film {i:02d} (2010).mkv"
        film.parent.mkdir(parents=True, exist_ok=True)
        film.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    state = authed.app.state.cs
    state.indexer.scan()
    with state.db.connect() as conn:
        conn.execute("INSERT INTO user_playback(username,media_id,position,duration,updated_at) "
                     "SELECT 'admin',id,500,1500,? FROM media WHERE rel_path LIKE 'Newer Film %'", (seen + 60,))
        assert conn.execute("SELECT count(*) FROM user_playback WHERE username='admin' AND updated_at > ?",
                            (seen,)).fetchone()[0] == 49
    _downloading(authed, fake_qbit, f"Resume Show/Season 02/Resume Show {edge_name}.mkv", 0.5)
    playback._forget(state, "admin")
    home = [int(c["media"]["id"]) for c in authed.get("/api/playback").json() if c["media"]["id"] in (low, edge)]
    items = authed.get("/api/library", params={"status": "watching", "page_size": 100}).json()["items"]
    library = [int(g["resume"]["media"]["id"]) for g in items if g["resume"]["media"]["id"] in (low, edge)]
    assert library == [edge], f"the Library resumes {library} (low={low}, edge={edge})"
    assert home == [edge], f"Home resumes {home}, the Library {library} (low={low}, edge={edge})"
