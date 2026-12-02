"""Day 28: a hold ends (docs/SECURITY.md "Day 28: a hold ends"; the lead's decision on the desk's review of #191).

Round 2 made a member's Downloads pause or removal of a copy another account held hide it from them instead. A join
held the copy for ever: B's one Play of A's pack weeks ago, and A's removal never happened. Now a hold lasts HOLD (7
days) after the others' last add, join or watch position since A's add, to the next UTC midnight. A's pending removal
is carried out then, with its files if A asked, by ``torrents.sweep_hidden`` (``watch.keep_sweeper``). A pending
pause just ends. Hide rows that hide nothing any more go after 30 days. Every time here is injected: rows are written
in the past and the sweep is given its ``now``; nothing waits.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from app.routers import torrents
from tests.test_accounts import create, member

DAY = 86400.0


def _magnet(digest: str, name: str) -> str:
    return f"magnet:?xt=urn:btih:{digest}&dn={name}"


def _members(authed) -> tuple[Any, Any]:
    create(authed, "member-a")
    create(authed, "member-b")
    return member(authed, "member-a"), member(authed, "member-b")


def _fresh(client) -> None:
    client.app.state.cs.qbit._read_cache.clear()
    torrents.invalidate_downloads_view()


def _copy(authed, fake_qbit, a, b, digest: str, name: str, *, added: float, joined: float | None) -> None:
    """A's download of ``name`` (A's add at ``added``), unfinished; B joined it at ``joined`` (None: never)."""
    assert a.post("/api/torrents/magnet", json={"magnet": _magnet(digest, name), "attest_rights": True}
                  ).status_code == 201
    fake_qbit.torrents[digest] = {"hash": digest, "name": name, "state": "downloading", "progress": 0.3,
                                  "added_on": int(added), "save_path": "/downloads",
                                  "content_path": f"/downloads/{name}", "size": 4000}
    _fresh(authed)
    if joined is not None:
        assert b.post("/api/torrents/magnet", json={"magnet": _magnet(digest, name), "attest_rights": True}
                      ).json()["joined"] is True
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE submissions SET created_at = ? WHERE info_hash = ? AND username = 'member-a'",
                     (added, digest))
        conn.execute("UPDATE submissions SET created_at = ? WHERE info_hash = ? AND username = 'member-b'",
                     (joined, digest))
    _fresh(authed)


def _rows(authed, action: str) -> list[tuple[str, str]]:
    with authed.app.state.cs.db.connect() as conn:
        return [(r[0], r[1]) for r in conn.execute("SELECT username, detail FROM audit WHERE action = ? ORDER BY id",
                                                     (action,))]


def _sweep(authed, now: float) -> list[str]:
    _fresh(authed)
    return authed.portal.call(torrents.sweep_hidden, authed.app.state.cs, now)


def _midnight_after(t: float) -> float:
    return -(-t // DAY) * DAY


DIGEST, NAME = "a7" * 20, "Some.Show.S01.1080p.WEB-DL-GRP"


def test_a_removal_of_a_copy_nobody_has_held_for_7_days_happens_at_once(authed, fake_qbit) -> None:
    """The desk's case: B pressed Play on A's copy once, 9 days ago. A's removal now happens (it waited for ever)."""
    a, b = _members(authed)
    now = time.time()
    _copy(authed, fake_qbit, a, b, DIGEST, NAME, added=now - 10 * DAY, joined=now - 9 * DAY)
    assert a.delete(f"/api/torrents/{DIGEST}", params={"delete_files": True}).status_code == 204
    assert DIGEST not in fake_qbit.torrents
    assert _rows(authed, "delete-download") == [("member-a", DIGEST)]


@pytest.mark.parametrize(("delete_files", "action", "removal"), [
    (False, "hide-remove-download", "remove-download"), (True, "hide-delete-download", "delete-download")])
def test_a_pending_removal_is_carried_out_at_the_first_midnight_after_the_hold(
        authed, fake_qbit, delete_files, action, removal) -> None:
    a, b = _members(authed)
    now = time.time()
    joined = now - 2 * DAY
    _copy(authed, fake_qbit, a, b, DIGEST, NAME, added=now - 3 * DAY, joined=joined)
    assert a.delete(f"/api/torrents/{DIGEST}", params={"delete_files": delete_files}).status_code == 204
    assert DIGEST in fake_qbit.torrents and _rows(authed, action) == [("member-a", DIGEST)], "pending"
    ends = _midnight_after(joined + torrents.HOLD)
    assert _sweep(authed, now) == [] and _sweep(authed, ends - 1) == [], "still held"
    assert DIGEST in fake_qbit.torrents
    assert _sweep(authed, ends) == [DIGEST]
    assert DIGEST not in fake_qbit.torrents
    assert _rows(authed, removal) == [("member-a", DIGEST)], "A's own removal, as the route records it"
    assert _sweep(authed, ends + 60) == [], "once"


def test_a_pending_removal_of_a_copy_that_finished_keeps_the_librarys_files(authed, fake_qbit) -> None:
    """A asked for the files too, but the copy finished while it was held: its files are the library's now."""
    a, b = _members(authed)
    now = time.time()
    _copy(authed, fake_qbit, a, b, DIGEST, NAME, added=now - 3 * DAY, joined=now - 2 * DAY)
    assert a.delete(f"/api/torrents/{DIGEST}", params={"delete_files": True}).status_code == 204
    fake_qbit.torrents[DIGEST].update(progress=1.0, state="uploading")
    assert _sweep(authed, now + 9 * DAY) == [DIGEST]
    assert _rows(authed, "remove-download") == [("member-a", DIGEST)] and _rows(authed, "delete-download") == []


def test_a_pending_pause_just_ends_and_the_copy_is_back_on_the_members_downloads(authed, fake_qbit) -> None:
    a, b = _members(authed)
    now = time.time()
    _copy(authed, fake_qbit, a, b, DIGEST, NAME, added=now - 3 * DAY, joined=now - 2 * DAY)
    assert a.post(f"/api/torrents/{DIGEST}/pause").status_code == 204
    _fresh(authed)
    assert a.get("/api/torrents").json()["torrents"] == []
    assert _sweep(authed, now + 9 * DAY) == [DIGEST]
    assert fake_qbit.torrents[DIGEST]["state"] == "downloading", "never paused: it goes on"
    assert _rows(authed, torrents.HIDE_ENDED) == [("member-a", DIGEST)]
    _fresh(authed)
    assert [t["hash"] for t in a.get("/api/torrents").json()["torrents"]] == [DIGEST]


def test_a_watch_position_saved_since_renews_the_hold(authed, fake_qbit) -> None:
    a, b = _members(authed)
    now = time.time()
    _copy(authed, fake_qbit, a, b, DIGEST, NAME, added=now - 3 * DAY, joined=now - 2 * DAY)
    assert a.delete(f"/api/torrents/{DIGEST}").status_code == 204
    state = authed.app.state.cs
    with state.db.connect() as conn:
        conn.execute("INSERT INTO media (root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                     "VALUES (0, ?, 'Film', 'video', 'video/mp4', 1, ?, ?)", (f"{NAME}/e1.mp4", now, now))
        media_id = conn.execute("SELECT id FROM media WHERE rel_path = ?", (f"{NAME}/e1.mp4",)).fetchone()[0]
        conn.execute("INSERT INTO user_playback (username, media_id, position, duration, updated_at) "
                     "VALUES ('member-b', ?, 60, 3000, ?)", (media_id, now + 4 * DAY))  # B watched it on day 4
    first = _midnight_after(now - 2 * DAY + torrents.HOLD)
    assert _sweep(authed, first) == [], "B's watching holds it on"
    assert _sweep(authed, _midnight_after(now + 4 * DAY + torrents.HOLD)) == [DIGEST]


@pytest.mark.parametrize("hour", [0, 10, 23])
def test_holds_end_at_a_utc_midnight(monkeypatch, hour) -> None:
    import types

    last = 1_795_046_400 + hour * 3600 + 17  # 2026-11-18 00:00 UTC, plus the hour
    monkeypatch.setattr(torrents, "ownership", lambda *a: types.SimpleNamespace(others_last=float(last)))
    monkeypatch.setattr(torrents, "_others_watched", lambda *a, **k: 0.0)
    ends = int(torrents.held_until(types.SimpleNamespace(), "a", {"hash": DIGEST}))
    assert ends % 86400 == 0 and ends - (last + 7 * 86400) in range(1, 86400)
    assert ends == 1_795_046_400 + 8 * 86400, "the midnight after day 7"


def test_member_a_b_the_sweep_does_the_same_work_whatever_b_did(authed, fake_qbit) -> None:
    """Rule 9, member A/B, counting work: three copies of A's, held by B in three ways with the same last moment (one
    join; ten joins; a join and a watch position). Each sweep round reads qBittorrent once and changes nothing while
    they are held, and all three end together, at the same midnight, with the same removal. What A can see change
    says which day B's last part was at least 7 days before, never which part or how much (the permitted presence
    bit, day-quantised)."""
    a, b = _members(authed)
    state, now = authed.app.state.cs, time.time()
    last = now - 2 * DAY
    copies = {"b1" * 20: "One.Film.2020.1080p-GRP", "b2" * 20: "Two.Film.2021.1080p-GRP",
              "b3" * 20: "Three.Film.2022.1080p-GRP"}
    digests = list(copies)
    for digest, name in copies.items():
        _copy(authed, fake_qbit, a, b, digest, name, added=now - 3 * DAY, joined=last)
    with state.db.connect() as conn:
        for _ in range(9):  # ten joins in all, all at or before the last moment
            conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                         "VALUES(?, 'joined', 'x', ?, 'Film', 'member-b')", (last - 3600, digests[1]))
        conn.execute("INSERT INTO media (root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                     "VALUES (0, ?, 'Film', 'video', 'video/mp4', 1, ?, ?)", (f"{copies[digests[2]]}/f.mp4", now, now))
        media_id = conn.execute("SELECT max(id) FROM media").fetchone()[0]
        conn.execute("INSERT INTO user_playback (username, media_id, position, duration, updated_at) "
                     "VALUES ('member-b', ?, 60, 3000, ?)", (media_id, last))
    for digest in digests:
        assert a.delete(f"/api/torrents/{digest}").status_code == 204
    ends = _midnight_after(last + torrents.HOLD)
    for at in (now, ends - 3600, ends - 1):
        since = len(fake_qbit.calls)
        assert _sweep(authed, at) == []
        assert [c.rsplit("/", 1)[-1] for c in fake_qbit.calls[since:]] == ["info"], "one read, no change"
    since = len(fake_qbit.calls)
    assert sorted(_sweep(authed, ends)) == sorted(digests), "all three end together"
    assert sorted(c.rsplit("/", 1)[-1] for c in fake_qbit.calls[since:]) == ["delete"] * 3 + ["info"]
    assert sorted(_rows(authed, "remove-download")) == sorted(("member-a", d) for d in digests)


def test_hide_rows_that_hide_nothing_go_after_30_days_and_a_live_hold_keeps_its_row(authed, fake_qbit) -> None:
    a, b = _members(authed)
    now = time.time()
    gone, held = "c1" * 20, "c2" * 20
    _copy(authed, fake_qbit, a, b, gone, "Gone.Film-GRP", added=now - 3 * DAY, joined=now - 2 * DAY)
    _copy(authed, fake_qbit, a, b, held, "Held.Film-GRP", added=now - 3 * DAY, joined=now - 2 * DAY)
    assert a.post(f"/api/torrents/{gone}/pause").status_code == 204
    assert a.post(f"/api/torrents/{held}/pause").status_code == 204
    assert a.post(f"/api/torrents/{held}/pause").status_code == 204  # a second hide row of the same copy
    del fake_qbit.torrents[gone]  # removed elsewhere (the administrator): its hide hides nothing now
    with authed.app.state.cs.db.connect() as conn:  # all of it 40 days older
        conn.execute("UPDATE submissions SET created_at = created_at - ?", (40 * DAY,))
        conn.execute("UPDATE audit SET created_at = created_at - ? WHERE action = ?", (40 * DAY, torrents.HIDDEN))
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(?, 'joined', 'x', ?, 'Film', 'member-b')", (now, held))  # B still on it
    assert _sweep(authed, now) == []
    assert _rows(authed, torrents.HIDDEN) == [("member-a", held)], "the gone copy's row and the older duplicate went"
    _fresh(authed)
    assert a.get("/api/torrents").json()["torrents"] == [], "the live hold still hides it"


def test_day_27s_hide_rows_stay_hidden_and_are_never_carried_out(authed, fake_qbit) -> None:
    """Desk review: day 27 (#191) wrote one `hide-download` row for a pause and a removal alike. Read as a pause, a
    removal a member asked for would come back on their Downloads at the first sweep. Its intent is unknown: it stays
    hidden as on day 27, nothing is ended or carried out."""
    a, b = _members(authed)
    now = time.time()
    _copy(authed, fake_qbit, a, b, DIGEST, NAME, added=now - 30 * DAY, joined=now - 21 * DAY)
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("INSERT INTO audit(created_at, username, action, target, detail) VALUES(?,?,?,?,?)",
                     (now - 20 * DAY, "member-a", torrents.HIDE_LEGACY, NAME, DIGEST))
    assert _sweep(authed, now) == []
    assert DIGEST in fake_qbit.torrents and _rows(authed, torrents.HIDE_ENDED) == []
    _fresh(authed)
    assert a.get("/api/torrents").json()["torrents"] == [], "still off A's Downloads"


def test_beta_never_carries_out_a_pending_removal(authed, fake_qbit) -> None:
    """Beta (qBittorrent automation off): Clearstream removes nothing on its own; the pending row stays."""
    a, b = _members(authed)
    now = time.time()
    joined = now - 2 * DAY
    _copy(authed, fake_qbit, a, b, DIGEST, NAME, added=now - 3 * DAY, joined=joined)
    assert a.delete(f"/api/torrents/{DIGEST}", params={"delete_files": True}).status_code == 204
    authed.app.state.cs.settings.qbit_automation = False
    since = len(fake_qbit.calls)
    assert _sweep(authed, _midnight_after(joined + torrents.HOLD)) == []
    assert DIGEST in fake_qbit.torrents and not [c for c in fake_qbit.calls[since:] if c.endswith("/delete")]
    assert _rows(authed, "hide-delete-download") == [("member-a", DIGEST)]
