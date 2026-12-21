"""Day 38 follow-ups to #574's keep (docs/SELF-HEALING.md "Day 38: resting downloads", follow-ups).

Lead's M3 (FINAL): a keep from Back holds until the person plays that title again; then ready-ahead's next-episode
selection in that pack may start it. Review m-a: Back landing between a Play wait's poll and its wake left the wake
starting the copy Back had just kept. Review m-b: a new press's wait meeting a copy Back kept earlier waited on it with
no reason said. A fake qBittorrent; nothing is downloaded.
"""

from __future__ import annotations

import time

from app import watch
from tests.helpers import wait_until
from tests.test_d27_getplay_speed import (  # noqa: F401 - the imported fixtures
    _forced_wait,
    _small,
    fake_qbit,
    net,
    show,
)
from tests.test_watch_pack_episode import AVAILABILITY, PACK, _fresh

EPISODE = "Crown.of.Embers.S02E03.mp4"


def _kept(client, fake_qbit, media_root) -> str:  # noqa: F811
    """Get & play of an episode out of a pack, then Back's keep; qBittorrent stops the copy."""
    digest = _forced_wait(client, fake_qbit, media_root)
    assert client.post(f"/api/torrents/{digest}/keep").status_code == 204
    fake_qbit.torrents[digest]["state"] = "stoppedDL"
    return digest


def _age_keep(state, digest: str, seconds: float) -> None:
    with state.db.connect() as conn:
        conn.execute("UPDATE audit SET created_at=created_at-? WHERE action='kept-download' AND lower(detail)=?",
                     (seconds, digest))


def _media_id(state) -> int:
    with state.db.connect() as conn:
        row = conn.execute("SELECT id FROM media WHERE rel_path=?", (f"{PACK}/{EPISODE}",)).fetchone()
        if row:
            return int(row[0])
        return int(conn.execute(
            "INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
            "VALUES(0, ?, 'Episode', 'video', 'video/mp4', 1, 0, 0)", (f"{PACK}/{EPISODE}",)).lastrowid)


def _starts(fake_qbit, since: int) -> list[str]:  # noqa: F811
    return [p for p in fake_qbit.calls[since:] if p.endswith(("/start", "/resume"))]


def test_playing_the_title_again_ends_backs_keep(show, fake_qbit, media_root) -> None:  # noqa: F811
    client = show.client
    state = client.app.state.cs
    digest = _kept(client, fake_qbit, media_root)
    mid = _media_id(state)
    watch.note_played_again(state, "admin", mid, time.time())
    assert digest in watch.kept_held(state, {digest}), "Back's own last save, at the keep: still kept"
    _age_keep(state, digest, 120)
    watch.note_played_again(state, "someone-else", mid, time.time())
    assert digest in watch.kept_held(state, {digest}), "another account's play is not the keeper's"
    assert client.put(f"/api/playback/{mid}", json={"position": 300, "duration": 3000}).status_code == 204
    assert watch.kept_held(state, {digest}) == set(), "played again: the keep has ended"


def test_a_save_in_another_shows_folder_of_the_same_name_leaves_the_keep(show, fake_qbit, media_root) -> None:  # noqa: F811
    """#581 review: a pack named like a generic "Season 1" was matched at any folder of that name, so a save in
    another show's "Season 1" ended its keep. Only a file at the top of the downloads folder under its name is it."""
    client = show.client
    state = client.app.state.cs
    digest = _kept(client, fake_qbit, media_root)
    _age_keep(state, digest, 120)
    with state.db.connect() as conn:
        conn.execute("UPDATE audit SET target='Season 1' WHERE action='kept-download' AND lower(detail)=?", (digest,))
        ids = [int(conn.execute(
            "INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
            "VALUES(0, ?, 'Episode', 'video', 'video/mp4', 1, 0, 0)", (rel,)).lastrowid)
            for rel in ("Another Show/Season 1/E01.mp4", "Season 1/E01.mp4")]
    watch.note_played_again(state, "admin", ids[0], time.time())
    assert digest in watch.kept_held(state, {digest}), "another show's Season 1: still kept"
    watch.note_played_again(state, "admin", ids[1], time.time())
    assert watch.kept_held(state, {digest}) == set(), "the kept download's own file: the keep has ended"


def test_a_wake_after_back_leaves_the_kept_copy(show, fake_qbit, media_root) -> None:  # noqa: F811
    """Review m-a: the wait's poll read the copy stopped and queued a wake; Back's keep landed before it ran."""
    client = show.client
    state = client.app.state.cs
    digest = _kept(client, fake_qbit, media_root)
    since = len(fake_qbit.calls)
    client.portal.call(watch._play_wake, state, "admin", digest)
    assert fake_qbit.torrents[digest]["state"] == "stoppedDL"
    assert not _starts(fake_qbit, since), "the kept copy: no start"


def test_a_new_presss_wait_on_a_copy_kept_earlier_starts_it(show, fake_qbit, media_root) -> None:  # noqa: F811
    """Review m-b: a poll KEEP_GRACE after Back's keep is a new press's wait: it starts the copy and ends the keep."""
    client = show.client
    state = client.app.state.cs
    digest = _kept(client, fake_qbit, media_root)
    _fresh(client)
    client.get(AVAILABILITY, params={"hashes": digest, "plan": "true"})
    client.portal.call(watch.drain_background)
    assert fake_qbit.torrents[digest]["state"] == "stoppedDL", "within the grace: Back's own poll, left alone"
    _age_keep(state, digest, getattr(watch, "KEEP_GRACE", 30.0) + 30)  # getattr: the fail-before reads why
    _fresh(client)
    client.get(AVAILABILITY, params={"hashes": digest, "plan": "true"})
    assert wait_until(lambda: fake_qbit.torrents[digest]["state"] != "stoppedDL"), "the new press's wait starts it"
    assert wait_until(lambda: watch.kept_held(state, {digest}) == set()), "and the keep has ended"
