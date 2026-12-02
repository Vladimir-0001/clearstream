"""Day 26 P0, TV team (docs/DOWNLOADS.md "Day 26: the TV plays a download"): the owner's Hisense showed a film he had
started on his phone as "Downloading" with no Play. The TV now plays the Library's ``downloading`` file (tv-web,
apps/tv-web/tests/p0tv26.test.js) and says what is true of it: each ``downloading`` entry carries ``label``, the
download's words for this viewer, by #153's per-account rules (``library.download_label``).

Rule 13: what can member B learn about member A's download from B's Library? Nothing that Downloads and the title sheet
don't already tell B: A's download is listed for B only when B may play it (PT-13, unchanged), and then never as A's
ready-ahead opening ("Ready to play") nor, when B was only handed it, as stuck."""

from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.routers import torrents
from app.routers.media import hand_media
from app.routers.torrents import READY_LABEL, STUCK_LABEL
from tests.test_accounts import create, member
from tests.test_d15_server import _file, _ids

pytestmark = pytest.mark.usefixtures("fresh_playback")

FILM = "Edge Film (2021)/Edge.Film.2021.1080p.WEB.H264-GRP.mkv"
A_HASH = "a1" * 20


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app started long ago, and nothing was resumed (as tests/test_d26_stuck_downloads.py)."""
    monkeypatch.setattr(torrents, "STARTED", 0.0)
    monkeypatch.setattr(torrents, "_resumed", {})


def _download(client: TestClient, fake_qbit: Any, **extra: Any) -> None:
    """A's download of FILM, 40 % here, moving."""
    save, now = client.app.state.cs.settings.qbit_save_path, int(time.time())
    fake_qbit.torrents[A_HASH] = {"hash": A_HASH, "name": FILM.rsplit("/", 1)[-1], "progress": 0.4, "state": "downloading",
                                  "save_path": save, "content_path": f"{save}/{FILM}", "downloaded": 400_000_000,
                                  "num_seeds": 3, "num_leechs": 0, "num_complete": 5, "added_on": now - 86400,
                                  "last_activity": now, **extra}


def _submit(client: TestClient, username: str, kind: str = "magnet") -> None:
    with client.app.state.cs.db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(?, ?, 'x', ?, 'Edge Film', ?)", (time.time(), kind, A_HASH, username))


def _labels(client: TestClient) -> list[str | None]:
    """The viewer's Library card's ``downloading`` labels (one per file this viewer may play now)."""
    client.app.state.cs.qbit._read_cache.clear()  # its one-second read cache
    torrents.invalidate_downloads_view()
    resp = client.get("/api/library", params={"q": "Edge Film"})
    assert resp.status_code == 200, resp.text
    [card] = resp.json()["items"]
    assert card["files"] == []
    return [d.get("label", "absent") for d in card["downloading"]]


def _members(authed: TestClient) -> tuple[TestClient, TestClient]:
    create(authed, "ana")
    create(authed, "ben")
    return member(authed, "ana"), member(authed, "ben")


def test_a_download_says_its_state_in_the_title_sheet_s_words(authed, media_root, fake_qbit) -> None:
    _file(media_root, FILM)
    _ids(authed)
    _download(authed, fake_qbit)
    assert _labels(authed) == ["Downloading"], "before day 26 there was no label: the TV said \"Downloading\" always"
    fake_qbit.torrents[A_HASH].update(state="stalledDL", num_seeds=0)
    assert _labels(authed) == ["Waiting for sources"]
    fake_qbit.torrents[A_HASH].update(state="stoppedDL")
    assert _labels(authed) == ["Paused"], "paused in Downloads: not \"Downloading to your library now\""


def test_a_ready_ahead_opening_is_ready_to_play_for_its_own_account_only(authed, media_root, fake_qbit) -> None:
    _file(media_root, FILM)
    film = _ids(authed)[FILM]
    ana, ben = _members(authed)
    _download(authed, fake_qbit, state="stoppedDL")  # ready-ahead paused it at its opening
    _submit(authed, "ana", kind="ready-ahead")
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("INSERT INTO ready_ahead(username, kind, title_id, season, episode, info_hash, state, created_at)"
                     " VALUES('ana', 'movie', 'tt0000001', NULL, NULL, ?, 'primed', ?)", (A_HASH, time.time()))
    assert _labels(ana) == [READY_LABEL], "the TV played nothing and said \"Downloading\""
    assert _labels(authed) == [READY_LABEL], "the administrator sees what the house's openings are"
    # B: not B's to play, so not listed (PT-13, as before day 26): B learns nothing of it.
    assert _labels(ben) == []
    # B's phone opened the title and was handed the file (PT-13: Play streams it without joining): listed, as a
    # paused download, never as A's ready-ahead opening.
    hand_media(authed.app.state.cs, "ben", [film])
    assert _labels(ben) == ["Paused"]
    # B joined it through Play: the same, as B's Downloads row says.
    _submit(authed, "ben", kind="joined")
    assert _labels(ben) == ["Paused"]
    fake_qbit.torrents[A_HASH].update(state="downloading")  # resumed: an ordinary download again
    assert _labels(ana) == ["Downloading"]


def _resumes(client: TestClient) -> list[str | None]:
    client.app.state.cs.qbit._read_cache.clear()
    torrents.invalidate_downloads_view()
    [card] = client.get("/api/library", params={"q": "Edge Film"}).json()["items"]
    return [d.get("resume", "absent") for d in card["downloading"]]


def test_the_tv_resumes_only_a_paused_copy_the_viewer_added_joined_or_primed(authed, media_root, fake_qbit) -> None:
    """Review of the P0: a primed opening is paused at its 200 MB, and the TV's Play never resumed it (the phone's
    does, /api/torrents/{id}/resume): it played 8 minutes, then "Still downloading" for good. Now `resume` names the
    hash to resume, for a paused copy this viewer took part in; never for one only handed to them (rule 13)."""
    _file(media_root, FILM)
    film = _ids(authed)[FILM]
    ana, ben = _members(authed)
    _download(authed, fake_qbit, state="stoppedDL")
    _submit(authed, "ana", kind="ready-ahead")
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("INSERT INTO ready_ahead(username, kind, title_id, season, episode, info_hash, state, created_at)"
                     " VALUES('ana', 'movie', 'tt0000001', NULL, NULL, ?, 'primed', ?)", (A_HASH, time.time()))
    assert _resumes(ana) == [A_HASH], "before: no resume, so the TV played a paused copy that never grew"
    hand_media(authed.app.state.cs, "ben", [film])
    assert _resumes(ben) == [None], "handed only: B gets the file to play, never A's hash"
    _submit(authed, "ben", kind="joined")
    assert _resumes(ben) == [A_HASH], "B joined it: B's own Downloads row resumes it too"
    fake_qbit.torrents[A_HASH].update(state="downloading")
    assert _resumes(ana) == [None], "not paused: nothing to resume"


def test_not_available_only_where_downloads_and_the_title_sheet_say_stuck(authed, media_root, fake_qbit) -> None:
    _file(media_root, FILM)
    film = _ids(authed)[FILM]
    ana, ben = _members(authed)
    now = int(time.time())
    _download(authed, fake_qbit, state="stalledDL", num_seeds=0, num_complete=0, last_activity=now - 9 * 3600)
    _submit(authed, "ana")
    assert _labels(ana) == [STUCK_LABEL], "nobody sharing it for 9 hours was \"Downloading to your library now\""
    assert _labels(authed) == [STUCK_LABEL]
    assert _labels(ben) == []
    # Only handed to B: the sheet never says stuck of someone else's download (it says when A's last moved).
    hand_media(authed.app.state.cs, "ben", [film])
    assert _labels(ben) == ["Waiting for sources"]
    _submit(authed, "ben", kind="joined")  # B took part: B's Downloads row and sheet say stuck, so does this
    assert _labels(ben) == [STUCK_LABEL]
