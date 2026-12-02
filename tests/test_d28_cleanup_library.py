"""Day 28, the clean-up-library team: no automatic clean-up deletes a file the library points at, whoever pressed.

qBittorrent 5.1 takes a same-named file already in the save folder as the torrent's own (docs/TORRENT-ENGINES.md
"Day 28: qBittorrent's move keeps same-named files"). The taken-name team stopped new presses landing on a taken name;
a copy that landed before that fix still "owns" the library film, and a removal with files deletes it. On 7b16995:
- the administrator's clean-ups (Play's cancel, the race's two removals, the keep sweep) passed
  ``library=not is_admin(...)`` to ``shares_files``, so for the administrator the film counted as the copy's own;
- Follow's stalled-copy drop and ready-ahead's ``_remove`` deleted with files and asked nothing, for any account,
  then dropped the film's library rows (``forget_files``).

Now every one asks ``torrents.cleanup_keeps_files`` (``shares_files``, the library on). A member's own unfinished
download still goes with its files, and the administrator's own Downloads delete is theirs to choose.
"""

from __future__ import annotations

import inspect
import json
import time
from typing import Any

import pytest

from app import follow, race, readyahead, watch
from app.attribution import record
from app.routers import torrents
from tests.test_d18_security import _spy_deletes
from tests.test_d28_taken_name import FILM, OTHER, home  # noqa: F401 - the library film's fixture

LANDED = "a" * 40  # a copy that landed on the film's name before the press check
OWN = "b" * 40  # a copy of a new name: its files are its own


@pytest.fixture
def film(home) -> dict[str, Any]:  # noqa: F811
    """The taken-name team's library film (indexed, mtime yesterday), administrator and member signed in."""
    return home


def _landed(fake_qbit, digest: str, name: str, state: str = "downloading") -> dict[str, Any]:
    """A download qBittorrent lists at ``/downloads/<name>``, added just now (after the film's mtime), 25 % in."""
    fake_qbit.torrents[digest] = row = {
        "hash": digest, "name": name, "state": state, "progress": 0.25, "size": 2**30, "added_on": int(time.time()),
        "last_activity": 0, "save_path": "/downloads", "content_path": f"/downloads/{name}"}
    return row


def _added_by(state, username: str, digest: str, kind: str = "provider-magnet") -> None:
    torrents.record_submission(state, username, kind, "test", digest, digest)


def _film_rows(state) -> int:
    with state.db.connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM media WHERE root_index=0 AND rel_path LIKE ?",
                            (f"{FILM}/%",)).fetchone()[0]


def _fresh(state) -> None:
    state.qbit._read_cache.clear()  # each step sees the current torrent list


# ---------------------------------------------------------------- the administrator's clean-ups (fail on 7b16995)


def test_the_administrators_cancel_of_a_copy_on_a_library_film_keeps_the_film(film, fake_qbit, monkeypatch) -> None:
    """Play closed early: the cancel removed the copy with "its" files, the film (``library=False`` for the
    administrator)."""
    admin, state = film["admin"], film["state"]
    _landed(fake_qbit, LANDED, FILM)
    _added_by(state, "admin", LANDED)
    deleted = _spy_deletes(state, monkeypatch)
    _fresh(state)
    assert admin.post(f"/api/torrents/{LANDED}/cancel").status_code == 204
    assert deleted == [([LANDED], False)], f"the film's files kept (was delete_files=True): {deleted}"
    assert _film_rows(state) == 1, "the film stays in the library"


def test_the_races_removal_of_an_administrators_copy_on_a_library_film_keeps_the_film(film, fake_qbit,
                                                                                    monkeypatch) -> None:
    """A losing copy (``race._remove``): removed with its data as cancel does, and the film was its data."""
    admin, state = film["admin"], film["state"]
    _landed(fake_qbit, LANDED, FILM)
    _added_by(state, "admin", LANDED)
    deleted = _spy_deletes(state, monkeypatch)
    r = race.Race("admin", "movie", "tt1375666", OWN)
    _fresh(state)
    admin.portal.call(race._remove, state, r, LANDED)
    assert deleted == [([LANDED], False)], f"the film's files kept (was delete_files=True): {deleted}"
    assert _film_rows(state) == 1


def test_the_races_sweep_of_an_administrators_copy_left_behind_keeps_the_film(film, fake_qbit, monkeypatch) -> None:
    """A partner a restart left behind (``race.sweep_left``, the journal's entry)."""
    admin, state = film["admin"], film["state"]
    _landed(fake_qbit, LANDED, FILM)
    _added_by(state, "admin", LANDED)
    folder = state.settings.data_dir / race.JOURNAL
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{LANDED}.json").write_text(json.dumps({"hash": LANDED, "account": "admin", "at": time.time() + 1}))
    deleted = _spy_deletes(state, monkeypatch)
    _fresh(state)
    assert admin.portal.call(race.sweep_left, state) == [LANDED]
    assert deleted == [([LANDED], False)], f"the film's files kept (was delete_files=True): {deleted}"
    assert _film_rows(state) == 1


def test_the_keep_sweep_of_an_administrators_kept_copy_on_a_library_film_keeps_the_film(film, fake_qbit,
                                                                                       monkeypatch) -> None:
    """Back kept the copy paused; KEEP_SECONDS later nobody had played it (``watch.sweep_kept``)."""
    admin, state = film["admin"], film["state"]
    now = time.time()
    _landed(fake_qbit, LANDED, FILM, state="stoppedDL")
    _added_by(state, "admin", LANDED)
    record(state.db, "admin", "kept-download", FILM, LANDED)
    with state.db.connect() as conn:
        conn.execute("UPDATE audit SET created_at=? WHERE action='kept-download'", (now - torrents.KEEP_SECONDS - 5,))
        conn.execute("UPDATE submissions SET created_at=? WHERE info_hash=?", (now - torrents.KEEP_SECONDS - 10, LANDED))
    deleted = _spy_deletes(state, monkeypatch)
    _fresh(state)
    assert admin.portal.call(watch.sweep_kept, state, now) == [LANDED]
    assert deleted == [([LANDED], False)], f"the film's files kept (was delete_files=True): {deleted}"
    assert _film_rows(state) == 1


# ------------------------------------------------- Follow's and ready-ahead's deletes, any account (fail on 7b16995)


def _stalled_follow_grab(state, digest: str, username: str, episode: int = 1) -> None:
    """Follow's grab of ``digest``, queued for longer than STALL_AFTER, and Follow's add of it."""
    _added_by(state, username, digest, kind="follow")
    with state.db.connect() as conn:
        conn.execute("INSERT INTO follow_grabs(title_id, season, episode, state, info_hash, release_key, username, "
                     "created_at, updated_at) VALUES('tt0903747', 1, ?, 'queued', ?, 'dead', ?, ?, ?)",
                     (episode, digest, username, time.time() - follow.STALL_AFTER - 1, time.time()))


def _tend(admin, state, fake_qbit) -> None:
    svc = follow.service(state)
    admin.portal.call(svc._tend, {d: dict(t) for d, t in fake_qbit.torrents.items()})


def test_follows_drop_of_a_stalled_copy_on_a_library_film_keeps_the_film(film, fake_qbit, monkeypatch) -> None:
    """``Follow._drop_stalled`` deleted with files and no library check, then forgot the film's library rows."""
    admin, state = film["admin"], film["state"]
    _landed(fake_qbit, LANDED, FILM)["progress"] = 0.0
    _stalled_follow_grab(state, LANDED, "admin")
    deleted = _spy_deletes(state, monkeypatch)
    _tend(admin, state, fake_qbit)
    assert deleted == [([LANDED], False)], f"the film's files kept (was delete_files=True): {deleted}"
    assert _film_rows(state) == 1, "the film's library rows kept (was forget_files)"
    with state.db.connect() as conn:
        assert conn.execute("SELECT state, skip FROM follow_grabs").fetchone()[:] == ("waiting", "dead"), "requeued"


def test_ready_aheads_removal_of_an_opening_on_a_library_film_keeps_the_film(film, fake_qbit, monkeypatch) -> None:
    """``ReadyAhead._remove`` (an opening nobody played, or switched off) deleted with files, any account's."""
    admin, rowan, state = film["admin"], film["member"], film["state"]
    _landed(fake_qbit, LANDED, FILM)
    _added_by(state, "rowan", LANDED, kind="ready-ahead")
    deleted = _spy_deletes(state, monkeypatch)
    _fresh(state)
    admin.portal.call(readyahead.service(state)._remove, "rowan", LANDED)
    assert deleted == [([LANDED], False)], f"the film's files kept (was delete_files=True): {deleted}"
    assert _film_rows(state) == 1, "the film's library rows kept (was forget_files)"
    assert rowan  # (the member's account exists: the removal is theirs)


def test_one_rule_no_clean_up_decides_the_library_by_who_pressed() -> None:
    """The taken-name team's hate: ``library=not is_admin(...)`` was pasted in 4 clean-ups. Each now asks the one
    helper; none decides by account again."""
    for module in (torrents, race, watch, follow, readyahead):
        assert "library=not" not in inspect.getsource(module), module.__name__
    for fn in (torrents.cancel, torrents.sweep_hidden, race._remove, race.sweep_left, watch.sweep_kept,
               follow.FollowService._drop_stalled, readyahead.ReadyAhead._remove):
        assert "cleanup_keeps_files" in inspect.getsource(fn), fn.__qualname__


# ------------------------------------------------------------------------------- guards (may pass before)


def test_guard_a_members_cancel_of_their_own_download_still_deletes_its_files(film, fake_qbit, monkeypatch) -> None:
    rowan, state = film["member"], film["state"]
    _landed(fake_qbit, OWN, OTHER)
    _added_by(state, "rowan", OWN)
    deleted = _spy_deletes(state, monkeypatch)
    _fresh(state)
    assert rowan.post(f"/api/torrents/{OWN}/cancel").status_code == 204
    assert deleted == [([OWN], True)]


def test_guard_the_administrators_cancel_of_their_own_download_still_deletes_its_files(film, fake_qbit,
                                                                                     monkeypatch) -> None:
    admin, state = film["admin"], film["state"]
    _landed(fake_qbit, OWN, OTHER)
    _added_by(state, "admin", OWN)
    deleted = _spy_deletes(state, monkeypatch)
    _fresh(state)
    assert admin.post(f"/api/torrents/{OWN}/cancel").status_code == 204
    assert deleted == [([OWN], True)]


def test_guard_follow_and_ready_ahead_still_delete_their_own_copys_files(film, fake_qbit, monkeypatch) -> None:
    admin, state = film["admin"], film["state"]
    _landed(fake_qbit, OWN, OTHER)["progress"] = 0.0
    _stalled_follow_grab(state, OWN, "admin")
    deleted = _spy_deletes(state, monkeypatch)
    _tend(admin, state, fake_qbit)
    mine = "c" * 40
    _landed(fake_qbit, mine, "Third.Film.2022.1080p.WEB-DL-GRP")
    _added_by(state, "rowan", mine, kind="ready-ahead")
    _fresh(state)
    admin.portal.call(readyahead.service(state)._remove, "rowan", mine)
    assert deleted == [([OWN], True), ([mine], True)]


def test_guard_the_administrators_own_downloads_delete_is_unchanged(film, fake_qbit, monkeypatch) -> None:
    """Downloads' delete with files is the administrator's own choice (behind step-up): it still deletes, film and
    all. Only the automatic clean-ups ask the library."""
    admin, state = film["admin"], film["state"]
    _landed(fake_qbit, LANDED, FILM)
    _added_by(state, "admin", LANDED)
    deleted = _spy_deletes(state, monkeypatch)
    _fresh(state)
    assert admin.delete(f"/api/torrents/{LANDED}", params={"delete_files": "true"}).status_code == 204
    assert deleted == [([LANDED], True)]
