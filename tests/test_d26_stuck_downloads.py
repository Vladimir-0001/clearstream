"""Day 26 feature (docs/DOWNLOADS.md "Day 26: a download nobody is sharing"): a partly downloaded copy nobody is
sharing says so, and a ready-ahead opening Clearstream paused itself says "Ready to play", not "Paused".

Before: ``is_stuck`` called a download stuck only while it had nothing at all, so a copy at 73% with no source for
hours read "Waiting for sources" forever; and a primed opening's chip read "Paused", a press nobody made."""

from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.routers import torrents
from app.routers.torrents import NO_SOURCE_AFTER, READY_LABEL, STUCK_AFTER, STUCK_LABEL, is_stuck
from tests.conftest import FakeQbit
from tests.test_accounts import create, member
from tests.test_watch_member_view import AVAILABILITY, MINE, RELEASE, THEIRS, _put, family  # noqa: F401 - fixture

NOW = 2_000_000_000.0
A_HASH = "a1" * 20  # member A's download
OTHER = "b2" * 20


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app started long ago, and nothing was resumed: each test sets what it needs."""
    monkeypatch.setattr(torrents, "STARTED", 0.0)
    monkeypatch.setattr(torrents, "_resumed", {})


def raw(**extra: Any) -> dict[str, Any]:
    """The production download of the triage, unpaused: 73% here, qBittorrent stalled, nobody connected or counted."""
    return {"hash": A_HASH, "state": "stalledDL", "progress": 0.7326, "downloaded": 3_546_000_000, "num_seeds": 0,
            "num_leechs": 0, "num_complete": 0, "added_on": NOW - 86400, "last_activity": NOW - 9 * 3600, **extra}


def test_a_part_downloaded_copy_nobody_shares_is_stuck_after_one_announce_round() -> None:
    assert is_stuck(raw(), NOW)  # before: False ("Waiting for sources" for 9 hours)
    # The edge: nothing moved for exactly NO_SOURCE_AFTER is still waiting; a second more is stuck.
    assert not is_stuck(raw(last_activity=NOW - NO_SOURCE_AFTER), NOW)
    assert is_stuck(raw(last_activity=NOW - NO_SOURCE_AFTER - 1), NOW)
    # Added minutes ago with an old last_activity (a re-added copy): the add starts the clock.
    assert not is_stuck(raw(added_on=NOW - 600), NOW)


@pytest.mark.parametrize("extra", [{"num_seeds": 1}, {"num_leechs": 1}, {"num_complete": 4}, {"state": "downloading"},
                                   {"state": "queuedDL"}, {"state": "checkingDL"}, {"progress": 1.0}])
def test_never_stuck_while_someone_is_there_or_it_is_not_qbittorrents_stall(extra: dict[str, Any]) -> None:
    """A connected peer, a seed a tracker counts (unreachable is the network's problem, not "nobody sharing"),
    a download moving, waiting its turn, being checked or finished: none of them is "nobody is sharing this"."""
    assert not is_stuck(raw(**extra), NOW)


@pytest.mark.parametrize("state", ["stoppedDL", "pausedDL"])
def test_a_paused_copy_is_never_stuck(state: str) -> None:
    """Production's row on 2026-11-27 (docs/DOWNLOADS.md): stoppedDL at 73% with 0 peers for 9 hours. Its peers
    are 0 because it is paused: "No one is sharing this copy" would be untrue."""
    assert not is_stuck(raw(state=state), NOW)


def test_a_restart_or_a_resume_starts_the_clock_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """last_activity is from before the NAS's reboot (or before the viewer paused it): qBittorrent has only just
    started asking again, so it gets the full NO_SOURCE_AFTER."""
    monkeypatch.setattr(torrents, "STARTED", NOW - 60)
    assert not is_stuck(raw(), NOW)
    assert is_stuck(raw(), NOW + NO_SOURCE_AFTER)
    monkeypatch.setattr(torrents, "STARTED", 0.0)
    torrents._resumed[A_HASH] = NOW - 60
    assert not is_stuck(raw(hash=A_HASH.upper()), NOW)
    assert is_stuck(raw(), NOW + NO_SOURCE_AFTER)


def test_every_resume_path_restarts_the_clock_through_note_resumed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review: Follow's claim of a primed opening resumed it without /resume, so a copy paused for days read "Not
    available" on its first quiet poll. Both now call note_resumed; an entry past NO_SOURCE_AFTER is pruned."""
    monkeypatch.setattr(torrents, "STARTED", 0.0)
    monkeypatch.setattr(torrents, "_resumed", {"old": NOW - NO_SOURCE_AFTER - 10})
    assert is_stuck(raw(), NOW)
    torrents.note_resumed(A_HASH.upper(), NOW)
    assert not is_stuck(raw(), NOW) and "old" not in torrents._resumed
    assert is_stuck(raw(), NOW + NO_SOURCE_AFTER + 1)


def test_a_copy_with_nothing_downloaded_keeps_the_three_minute_rule() -> None:
    nothing = raw(downloaded=0, progress=0.0, added_on=NOW - STUCK_AFTER - 1)
    assert is_stuck(nothing, NOW) and is_stuck({**nothing, "state": "metaDL"}, NOW)
    assert not is_stuck({**nothing, "added_on": NOW - STUCK_AFTER + 5}, NOW)


# ---------------------------------------------------------------- the API, and what member B can learn about A


def _two_members(authed: TestClient) -> tuple[TestClient, TestClient]:
    create(authed, "ana")
    create(authed, "ben")
    return member(authed, "ana"), member(authed, "ben")


def _download(fake: FakeQbit, digest: str, **extra: Any) -> None:
    now = time.time()
    fake.torrents[digest] = {"hash": digest, "name": "Nosferatu.1922.1080p.BluRay.x264-GRP", "size": 2**30,
                             "save_path": "/downloads", "content_path": "/downloads/Nosferatu.1922.mkv",
                             **raw(added_on=int(now) - 86400, last_activity=int(now) - 9 * 3600), **extra}


def _submit(authed: TestClient, username: str, digest: str, kind: str = "magnet") -> None:
    with authed.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(?, ?, 'x', ?, 'Nosferatu', ?)", (time.time(), kind, digest, username))
    torrents.invalidate_downloads_view()


def _rows(client: TestClient) -> list[dict[str, Any]]:
    client.app.state.cs.qbit._read_cache.clear()  # type: ignore[attr-defined]  # its one-second read cache
    torrents.invalidate_downloads_view()
    resp = client.get("/api/torrents")
    assert resp.status_code == 200, resp.text
    return resp.json()["torrents"]


def test_member_a_sees_their_stuck_download_and_member_b_learns_nothing(authed: TestClient, fake_qbit) -> None:
    ana, ben = _two_members(authed)
    _download(fake_qbit, A_HASH)
    _submit(authed, "ana", A_HASH)
    [row] = _rows(ana)
    assert (row["stuck"], row["label"], row["progress"]) == (True, STUCK_LABEL, 0.7326)
    # Rule 13: Downloads is per account. B never sees A's download in progress, so not its status either.
    assert _rows(ben) == []
    # B joined it through Play: B already sees the row today, and the same truth about it.
    _submit(authed, "ben", A_HASH, kind="joined")
    [seen] = _rows(ben)
    assert (seen["stuck"], seen["label"]) == (True, STUCK_LABEL)
    assert seen["hash"] != A_HASH and seen["added_by"] is None  # as before: the opaque id, nobody's name
    # Moving again: no longer stuck, for either of them.
    fake_qbit.torrents[A_HASH].update(state="downloading", num_seeds=3, dlspeed=400_000)
    assert [(r["stuck"], r["label"]) for r in _rows(ana) + _rows(ben)] == [(False, None), (False, None)]


def test_a_ready_ahead_opening_says_ready_to_play_to_its_own_account_only(authed: TestClient, fake_qbit) -> None:
    ana, ben = _two_members(authed)
    _download(fake_qbit, A_HASH, state="stoppedDL")  # ready-ahead paused it at its opening
    _submit(authed, "ana", A_HASH, kind="ready-ahead")
    with authed.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        conn.execute("INSERT INTO ready_ahead(username, kind, title_id, season, episode, info_hash, state, created_at)"
                     " VALUES('ana', 'series', 'tt0000001', 1, 1, ?, 'primed', ?)", (A_HASH, time.time()))
    [row] = _rows(ana)
    assert (row["paused"], row["stuck"], row["label"]) == (True, False, READY_LABEL)  # before: no label ("Paused")
    assert _rows(authed)[0]["label"] == READY_LABEL  # the administrator sees what the house's openings are
    # B joined A's copy once: B sees the paused row as before, never that it is A's ready-ahead opening.
    _submit(authed, "ben", A_HASH, kind="joined")
    [seen] = _rows(ben)
    assert seen["paused"] is True and seen["label"] is None
    # Resumed (Play or the row's own button): an ordinary download, "Ready to play" no longer applies.
    fake_qbit.torrents[A_HASH].update(state="downloading", num_seeds=3, dlspeed=400_000)
    assert _rows(ana)[0]["label"] is None


def test_resume_gives_a_part_downloaded_copy_its_full_wait_again(authed: TestClient, fake_qbit) -> None:
    """Resumed after days paused, its last_activity is days old: without the resume's clock it read "Not available"
    in the second before anyone could connect."""
    ana, _ben = _two_members(authed)
    _download(fake_qbit, A_HASH, state="stoppedDL")
    _submit(authed, "ana", A_HASH)
    assert ana.post(f"/api/torrents/{A_HASH}/resume").status_code == 204
    fake_qbit.torrents[A_HASH]["state"] = "stalledDL"  # qBittorrent asks around, nobody yet
    assert _rows(ana)[0]["stuck"] is False
    torrents._resumed[A_HASH] -= NO_SOURCE_AFTER + 1  # half an hour later, still nobody
    assert _rows(ana)[0]["stuck"] is True


def test_the_title_sheet_says_stuck_only_on_the_viewers_own_download(authed, family, fake_qbit) -> None:  # noqa: F811
    """The sheet's wait facts carry ``stuck`` for a download the member added or joined (as ``age``); on someone
    else's it would say when that account's download last moved (rule 13)."""
    stale = {"state": "stalledDL", "num_seeds": 0, "num_leechs": 0, "num_complete": 0, "downloaded": 400_000_000,
             "dlspeed": 0, "last_activity": int(time.time()) - 9 * 3600, "added_on": int(time.time()) - 86400}
    fake_qbit.torrents[THEIRS].update(stale)  # the administrator's download
    admin = authed.get(AVAILABILITY).json()["downloads"][0]
    assert admin["wait"]["stuck"] is True
    theirs = family.get(AVAILABILITY).json()["downloads"][0]
    assert theirs["phase"] == "stalled" and "stuck" not in theirs["wait"]
    magnet = f"magnet:?xt=urn:btih:{MINE}&dn=Inception.2010.720p.WEB-DL-OTHER"
    assert family.post("/api/torrents/magnet", json={"magnet": magnet, "attest_rights": True}).status_code == 201
    _put(fake_qbit, MINE, "Inception.2010.720p.WEB-DL-OTHER")
    fake_qbit.torrents[MINE].update(stale)
    authed.app.state.cs.qbit._read_cache.clear()  # type: ignore[attr-defined]
    mine = next(d for d in family.get(AVAILABILITY).json()["downloads"] if d["hash"] == MINE)
    assert mine["wait"]["stuck"] is True
    assert RELEASE not in str(theirs)


def test_stuck_episode_recovery_uses_only_an_unambiguous_visible_series(authed, fake_qbit, monkeypatch):
    from app.entertainment import Title
    from app.releases import normalize

    ana, ben = _two_members(authed)
    title = Title(id="tt0000001", kind="series", title="Sandbox Show")
    catalog = {normalize(title.title): [title]}
    monkeypatch.setattr(torrents, "catalog_names", lambda state, username: catalog)
    _download(fake_qbit, A_HASH, name="Sandbox.Show.S05E10.1080p", state="metaDL", progress=0, downloaded=0)
    _submit(authed, "ana", A_HASH)
    assert _rows(ana)[0]["retry"] == {"id": title.id, "kind": "series", "title": title.title, "season": 5, "episode": 10}
    assert _rows(ben) == []
    catalog[normalize(title.title)].append(title.model_copy(update={"id": "tt0000002"}))
    assert _rows(ana)[0]["retry"] is None
    catalog[normalize(title.title)].pop()
    for name in ("Sandbox.Show.S05E09E10.1080p", "Sandbox.Show.S05.1080p"):
        fake_qbit.torrents[A_HASH]["name"] = name
        assert _rows(ana)[0]["retry"] is None
