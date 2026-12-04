"""Day 29 owner P0: leaving Get & play's wait keeps the download going (docs/GET-AND-PLAY.md "Day 29: leaving the wait
keeps downloading").

The owner, in person: "people press play it says downloading they exit then go back and it pauses download and doesn't
restart they think it's broken". The mechanism: closing the wait with data on the NAS sends ``/keep`` (app.js
``pressPlay``'s ``letGo``, the TV's ``CS.letGo``), and ``torrents.keep`` paused the copy. Coming back, the title read
"Paused on its way to your library", nothing moved, and ``watch.sweep_kept`` deleted it 30 min later (production: 10
of the 17 family keeps since 11-25). Now the keep leaves the copy downloading, its force start released to the queue.
"""

from __future__ import annotations

import time

from app import watch
from app.routers import torrents
from tests.test_d27_getplay_speed import fake_qbit  # noqa: F401 - fixture
from tests.test_d27_shared_back import _ask, _members, _press, _ready, _settle, _since, _work
from tests.test_local_index import net  # noqa: F401 - the local-index fixture
from tests.test_watch_pack_episode import AVAILABILITY, _fresh, show  # noqa: F401 - fixture


def _row(client, digest: str) -> dict:
    """The title page's own availability ask on the way back (no ``plan``: not a Play wait)."""
    _fresh(client)
    return next(d for d in client.get(AVAILABILITY).json()["downloads"] if d["hash"] == digest)


def test_press_leave_return_the_copy_kept_downloading_and_play_again_plays_it(show, fake_qbit, media_root) -> None:  # noqa: F811
    fake_qbit.per_read = 0
    a, _ = _members(show)
    digest, added = _press(a, fake_qbit, media_root)
    assert added["joined"] is False
    _ask(a, digest)  # the wait force-starts it
    _settle(a)
    assert fake_qbit.torrents[digest]["state"] == "forcedDL"
    since = _since(fake_qbit)
    assert a.post(f"/api/torrents/{digest}/keep").status_code == 204  # leave: the page's letGo, data on the NAS
    _settle(a)
    assert "stop" not in _work(fake_qbit, since), "leaving never pauses the copy"
    assert not fake_qbit.torrents[digest]["state"].startswith(("stopped", "paused"))
    # The wait is over, so its force start goes: an ordinary download in qBittorrent's queue, still downloading.
    state = show.client.app.state.cs
    show.client.portal.call(watch.sweep_forced, state)
    _settle(a)
    assert fake_qbit.forced[-1] == (digest, "false")
    assert fake_qbit.torrents[digest]["state"] == "downloading"
    # Coming back: the title page sees it downloading, as Play's own copy (kept), never "paused".
    row = _row(a, digest)
    assert row["phase"] == "downloading" and row.get("kept") is True
    # Past KEEP_SECONDS, nothing downloaded since the keep (a slow swarm): the kept-copy sweep leaves it.
    at = time.time() - torrents.KEEP_SECONDS - 60
    with state.db.connect() as conn:
        conn.execute("UPDATE audit SET created_at=? WHERE action=?", (at, torrents.KEPT))
        conn.execute("UPDATE submissions SET created_at=? WHERE info_hash=?", (at - 60, digest))
    fake_qbit.torrents[digest]["last_activity"] = int(at)
    _fresh(a)
    assert show.client.portal.call(watch.sweep_kept, state) == []
    assert digest in fake_qbit.torrents
    # Play again: the wait takes it back, force-started again (no /resume: it never paused, so Back's old release
    # must not undo the new wait's force), and reaches its picture.
    since = _since(fake_qbit)
    _ask(a, digest)
    _settle(a)
    assert _work(fake_qbit, since) == ["force on"], "forced for the new wait, never undone"
    assert fake_qbit.torrents[digest].get("force_start") is True
    fake_qbit.per_read = 2
    assert _ready(a, digest) is not None


def test_a_kept_copy_someone_paused_since_is_still_swept_unplayed(show, fake_qbit, media_root) -> None:  # noqa: F811
    """Guard (passes before too): the 30-minute sweep still removes a kept copy that sits paused with nothing since
    (one kept paused before day 29, or paused in Downloads right after), so day 29 leaves no copy stranded for ever."""
    a, _ = _members(show)
    digest, _ = _press(a, fake_qbit, media_root)
    assert a.post(f"/api/torrents/{digest}/keep").status_code == 204
    state = show.client.app.state.cs
    at = time.time() - torrents.KEEP_SECONDS - 60
    with state.db.connect() as conn:
        conn.execute("UPDATE audit SET created_at=? WHERE action=?", (at, torrents.KEPT))
        conn.execute("UPDATE submissions SET created_at=? WHERE info_hash=?", (at - 60, digest))
    fake_qbit.torrents[digest].update(state="stoppedDL", last_activity=int(at))
    _fresh(a)
    assert show.client.portal.call(watch.sweep_kept, state) == [digest]
