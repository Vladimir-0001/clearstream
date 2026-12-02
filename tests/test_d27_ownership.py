"""Day 27 round 2: one ownership rule (docs/SECURITY.md "Day 27: one ownership rule").

The lead's decision: the Downloads page's pause and DELETE follow the rule Back follows (the day-27 P0,
tests/test_d27_shared_back.py). A member's pause or removal of their own add that another account added, joined or
plays since never pauses or removes it; it leaves that member's own Downloads and the activity log says so.
``cancellable``, ``_others_took_part``, ``_wanted_by_others``, ``race._ours`` and ``may_manage`` read one helper,
``torrents.ownership``, each with its own meaning kept (the tests below, one per caller).
"""

from __future__ import annotations

import time
import types
from typing import Any

import httpx
import pytest

from app import race
from app.routers import torrents
from tests.conftest import FakeQbit
from tests.test_accounts import create, member

DIGEST = "e5" * 20
NAME = "Some.Film.2024.1080p.WEB-DL-GRP"
MAGNET = f"magnet:?xt=urn:btih:{DIGEST}&dn={NAME}"
MUTATIONS = {"stop", "pause", "delete", "setForceStart"}


# ------------------------------------------------------------------ the helper and each caller's meaning


def _row(state: Any, username: str | None, kind: str, at: float, digest: str = DIGEST) -> None:
    with state.db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(?, ?, 'x', ?, 'Film', ?)", (at, kind, digest, username))


def test_ownership_reads_the_latest_add_and_the_others_since_it(authed) -> None:
    state, now = authed.app.state.cs, time.time()
    _row(state, "old", "magnet", now - 900)  # an earlier copy, removed since: superseded by a's add
    _row(state, "early", "joined", now - 900)  # joined that earlier copy
    _row(state, None, "ready-ahead", now - 800)  # no account: never one of the others
    _row(state, "a", "magnet", now - 600)  # a's add: the owner
    _row(state, "racer", "joined", now - 600 - torrents.CLAIM_WINDOW / 2)  # joined a moment before a's row was written
    _row(state, "b", "joined", now - 300)
    _row(state, "b", "joined", now - 10)  # a re-paste: b's claim still dates from its first row since
    held = torrents.ownership(state, "a", DIGEST.upper())
    assert (held.owner, round(held.owner_at * 1000)) == ("a", round((now - 600) * 1000))
    assert held.others == {"racer": now - 600 - torrents.CLAIM_WINDOW / 2, "b": now - 300}
    assert held.shared
    # Seen by b, who never added it: everyone else's rows, from each one's first.
    assert set(torrents.ownership(state, "b", DIGEST).others) == {"old", "early", "a", "racer"}
    # Nobody's download (from before accounts were recorded) is nobody's to manage.
    assert torrents.ownership(state, "a", "f" * 40) == torrents.Ownership(None, 0.0, {})


def test_each_caller_keeps_its_meaning(authed) -> None:
    state, now = authed.app.state.cs, time.time()
    _row(state, "a", "magnet", now - 60)
    unfinished = {"hash": DIGEST, "progress": 0.2}
    assert torrents.may_manage(state, "a", DIGEST) and not torrents.may_manage(state, "b", DIGEST)
    assert torrents.cancellable(state, "a", DIGEST, unfinished)
    assert not torrents.cancellable(state, "b", DIGEST, unfinished)  # not b's add
    assert not torrents.cancellable(state, "a", DIGEST, {"hash": DIGEST, "progress": 1.0})  # a library file now
    a_race = types.SimpleNamespace(account="a")
    assert race._ours(state, a_race, DIGEST)
    assert torrents._wanted_by_others(state, DIGEST, "a") == (set(), 0.0)
    assert not torrents._others_took_part(state, "a", unfinished)
    _row(state, "b", "joined", now - 30)
    _row(state, "b", "joined", now - 5)
    assert torrents.may_manage(state, "a", DIGEST) and not torrents.may_manage(state, "b", DIGEST)  # a join: never b's
    assert torrents.cancellable(state, "a", DIGEST, unfinished)  # still a's own add (Back asks who else, below)
    assert not race._ours(state, a_race, DIGEST)
    others, newest = torrents._wanted_by_others(state, DIGEST, "a")
    assert (others, round(newest * 1000)) == ({"b"}, round((now - 30) * 1000))  # PT-81: from b's first join
    assert torrents._others_took_part(state, "a", unfinished)
    with state.db.connect() as conn:
        conn.execute("UPDATE submissions SET created_at = ? WHERE username = 'a'", (now - torrents.CANCEL_WINDOW - 1,))
    assert not torrents.cancellable(state, "a", DIGEST, unfinished), "an old add isn't Play's to cancel"


def test_the_race_no_longer_counts_a_row_from_an_earlier_copy(authed) -> None:
    """``race._ours`` counted any other account's row ever, so a copy b had joined last week, removed, and then added
    again by a's race read as b's too: the race could neither park nor drop its own partner. Now it reads the rows
    since a's add, as Back does."""
    state, now = authed.app.state.cs, time.time()
    _row(state, "b", "joined", now - 7 * 86400)
    _row(state, "a", "magnet", now - 60)
    assert race._ours(state, types.SimpleNamespace(account="a"), DIGEST)


# ------------------------------------------------------------------ the Downloads page's pause and DELETE


def _members(authed) -> tuple[Any, Any]:
    create(authed, "member-a")
    create(authed, "member-b")
    return member(authed, "member-a"), member(authed, "member-b")


def _fresh(client) -> None:
    client.app.state.cs.qbit._read_cache.clear()
    torrents.invalidate_downloads_view()


def _a_adds(authed, fake_qbit, a, b=None) -> None:
    """a's download of the film, downloading; b (if given) then pastes the same magnet, which joins it."""
    assert a.post("/api/torrents/magnet", json={"magnet": MAGNET, "attest_rights": True}).status_code == 201
    fake_qbit.torrents[DIGEST] = {"hash": DIGEST, "name": NAME, "state": "downloading", "progress": 0.3,
                                  "added_on": int(time.time()), "save_path": "/downloads",
                                  "content_path": f"/downloads/{NAME}", "size": 4000}
    _fresh(authed)
    if b is not None:
        answer = b.post("/api/torrents/magnet", json={"magnet": MAGNET, "attest_rights": True})
        assert answer.status_code == 201 and answer.json()["joined"] is True


def _listed(client) -> list[dict[str, Any]]:
    _fresh(client)
    return client.get("/api/torrents").json()["torrents"]


def _hides(authed) -> list[tuple[str, str]]:
    with authed.app.state.cs.db.connect() as conn:
        return [(r[0], r[1]) for r in conn.execute(  # day 28: a pause's, a removal's or a removal with files'
            f"SELECT username, detail FROM audit WHERE action IN ({','.join('?' * len(torrents.HIDE_ACTIONS))})",  # noqa: S608
            torrents.HIDE_ACTIONS)]


def _work(fake_qbit, since: int) -> list[str]:
    return [c.rsplit("/", 1)[-1] for c in fake_qbit.calls[since:] if c.rsplit("/", 1)[-1] in MUTATIONS]


@pytest.mark.parametrize("how", ["pause", "remove", "delete-files"])
def test_a_members_pause_or_delete_hides_a_copy_another_member_joined_and_never_stops_it(
        authed, fake_qbit, how) -> None:
    """Member A/B: B joined A's download (B's Play waits on it). A's pause or removal in Downloads answers 204 as ever,
    takes the row off A's own Downloads and records A's row in the activity log, and never pauses or removes the copy:
    B still sees it downloading."""
    a, b = _members(authed)
    _a_adds(authed, fake_qbit, a, b)
    assert [t["can_manage"] for t in _listed(a)] == [True]
    since = len(fake_qbit.calls)
    answer = (a.post(f"/api/torrents/{DIGEST}/pause") if how == "pause"
              else a.delete(f"/api/torrents/{DIGEST}", params={"delete_files": how == "delete-files"}))
    assert (answer.status_code, answer.content) == (204, b"")
    assert _work(fake_qbit, since) == [], "nothing paused or removed"
    assert fake_qbit.torrents[DIGEST]["state"] == "downloading"
    assert _listed(a) == [], "off A's own Downloads"
    assert [t["state"] for t in _listed(b)] == ["downloading"], "B's copy goes on"
    assert _hides(authed) == [("member-a", DIGEST)]


def test_a_hidden_copy_comes_back_when_its_member_takes_part_again_or_someone_adds_it_anew(authed, fake_qbit) -> None:
    a, b = _members(authed)
    _a_adds(authed, fake_qbit, a, b)
    assert a.post(f"/api/torrents/{DIGEST}/pause").status_code == 204
    assert _listed(a) == []
    # A's Play (or a paste) of it again joins it: A takes part again, so A sees it again.
    assert a.post("/api/torrents/magnet", json={"magnet": MAGNET, "attest_rights": True}).json()["joined"] is True
    assert len(_listed(a)) == 1
    # Hidden again; then the copy is removed and B adds it anew: a new copy, so A's old hide doesn't apply to it.
    assert a.post(f"/api/torrents/{DIGEST}/pause").status_code == 204
    assert _listed(a) == []
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(?, 'magnet', 'x', ?, 'Film', 'member-b')", (time.time() + 1, DIGEST))
    fake_qbit.torrents[DIGEST]["progress"] = 1.0  # finished: every member sees a library download
    assert len(_listed(a)) == 1


def test_a_members_own_copy_nobody_else_holds_still_pauses_and_deletes(authed, fake_qbit) -> None:
    a, _ = _members(authed)
    _a_adds(authed, fake_qbit, a)
    assert a.post(f"/api/torrents/{DIGEST}/pause").status_code == 204
    assert fake_qbit.torrents[DIGEST]["state"] == "stoppedDL"
    assert a.delete(f"/api/torrents/{DIGEST}").status_code == 204
    assert DIGEST not in fake_qbit.torrents and _hides(authed) == []


def test_the_administrators_pause_and_delete_still_act(authed, fake_qbit) -> None:
    """The administrator manages every download (their Downloads lists them all): the rule is for members."""
    a, b = _members(authed)
    _a_adds(authed, fake_qbit, a, b)
    assert authed.post(f"/api/torrents/{DIGEST}/pause").status_code == 204
    assert fake_qbit.torrents[DIGEST]["state"] == "stoppedDL"
    assert authed.delete(f"/api/torrents/{DIGEST}").status_code == 204
    assert DIGEST not in fake_qbit.torrents and _hides(authed) == []


def test_member_a_b_pause_counts_the_same_for_a_and_does_nothing_to_b_with_caps_at_1(
        authed, fake_qbit, monkeypatch) -> None:
    """Rule 9, member A/B, counting work, with the caps shrunk to 1 (A's magnet guard, the race's copies, the shared
    Downloads view kept for 1 s). A's pause of a copy B joined answers A as A's pause of a copy nobody joined, reads
    qBittorrent the same number of times, and changes nothing B's Downloads shows."""
    monkeypatch.setattr(torrents, "GUARD_CAP", 1)
    monkeypatch.setattr(race, "RACE_COPIES", 1)
    monkeypatch.setattr(torrents, "VIEW_TTL", 1.0)
    a, b = _members(authed)
    _a_adds(authed, fake_qbit, a, b)

    def pause() -> tuple[int, bytes, list[str], int]:
        _fresh(a)
        since = len(fake_qbit.calls)
        answer = a.post(f"/api/torrents/{DIGEST}/pause")
        reads = fake_qbit.calls[since:].count("/api/v2/torrents/info")
        return answer.status_code, answer.content, _work(fake_qbit, since), reads

    before = [{k: t[k] for k in ("hash", "state", "progress", "can_manage")} for t in _listed(b)]
    shared = pause()
    assert [{k: t[k] for k in ("hash", "state", "progress", "can_manage")} for t in _listed(b)] == before
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("DELETE FROM submissions WHERE username = 'member-b'")
    alone = pause()
    assert shared[2] == [] and alone[2] == ["stop"]
    assert (shared[0], shared[1], shared[3]) == (alone[0], alone[1], alone[3]) == (204, b"", 1)


# ------------------------------------------------------------------ the kit: FakeQbit records every request


def test_fake_qbit_records_a_call_a_subclass_answers_itself_once() -> None:
    class Answering(FakeQbit):
        def handler(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/setForceStart"):
                return httpx.Response(200)  # answered here, never reaching FakeQbit.handler
            return super().handler(request)

    class Deeper(Answering):
        def handler(self, request: httpx.Request) -> httpx.Response:
            return super().handler(request)

    for fake in (Answering(), Deeper()):
        transport = httpx.MockTransport(fake.handler)
        with httpx.Client(transport=transport, base_url="http://qbit") as http:
            http.post("/api/v2/torrents/setForceStart", data={"hashes": DIGEST, "value": "true"})
            http.get("/api/v2/app/version")
        assert fake.calls == ["/api/v2/torrents/setForceStart", "/api/v2/app/version"], fake.calls


def test_an_old_watch_position_of_another_member_never_hides_a_members_own_pause_or_delete(authed, fake_qbit) -> None:
    """Desk review: the Downloads pause and removal read every other position under the copy's folder, from any time.
    B's position from before A's add made A's own pause vanish from A's Downloads (B's viewing history, to A) and
    skipped A's delete. As for Back, only a position saved since A's add counts for a pause or a removal."""
    a, _ = _members(authed)
    _a_adds(authed, fake_qbit, a)
    state, now = authed.app.state.cs, time.time()
    with state.db.connect() as conn:
        conn.execute("INSERT INTO media (root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                     "VALUES (0, ?, 'Film', 'video', 'video/mp4', 1, ?, ?)", (f"{NAME}/film.mp4", now, now))
        media_id = conn.execute("SELECT id FROM media WHERE rel_path = ?", (f"{NAME}/film.mp4",)).fetchone()[0]
        conn.execute("INSERT INTO user_playback (username, media_id, position, duration, updated_at) "
                     "VALUES ('member-b', ?, 60, 3000, ?)", (media_id, now - 30 * 86400))
    assert a.post(f"/api/torrents/{DIGEST}/pause").status_code == 204
    assert fake_qbit.torrents[DIGEST]["state"] == "stoppedDL" and _hides(authed) == []


def test_a_name_made_again_never_inherits_the_old_accounts_hidden_downloads(authed, fake_qbit) -> None:
    """Desk review: a deleted account's hidden Downloads rows went to a new account of the same name."""
    from app.attribution import RETIRED_PREFIX, retire_owner

    a, b = _members(authed)
    _a_adds(authed, fake_qbit, a, b)
    assert a.post(f"/api/torrents/{DIGEST}/pause").status_code == 204
    state = authed.app.state.cs
    with state.db.connect() as conn:
        conn.execute("DELETE FROM users WHERE username = 'member-a'")
    retire_owner(state.db, "member-a")
    assert _hides(authed) == [(RETIRED_PREFIX + "member-a", DIGEST)]


def test_a_removal_during_a_hand_over_is_claimed_by_anyone_who_took_the_copy_after_it(authed) -> None:
    """Desk review of engine round 3: ``claimed_since`` asks whether anyone wanted the copy after a removal. The
    remover's own fresh press (a join, which no add pops) and an account with a row before and a new one after both
    count; ``ownership()``'s first-row-since rule would have missed both."""
    state, now = authed.app.state.cs, time.time()
    _row(state, "a", "magnet", now - 600)
    _row(state, "b", "joined", now - 300)  # b held it before a's removal ...
    assert not torrents.claimed_since(state, DIGEST, "a", now - 100)
    _row(state, "b", "joined", now - 10)  # ... and took it again after
    assert torrents.claimed_since(state, DIGEST, "a", now - 100)
    _row(state, "a", "joined", now - 5, digest="ab" * 20)  # a's own press of another copy: not this one
    assert not torrents.claimed_since(state, "ab" * 20, "a", now)
    _row(state, "a", "joined", now + 1, digest="ab" * 20)  # a's own new press after the removal counts
    assert torrents.claimed_since(state, "ab" * 20, "a", now)
