"""Day 22 security: pentest 22's PT-73, PT-74 and PT-78 (docs/SECURITY.md "Day 22: security").

PT-71's removal of a member's dead magnet (day 21) across accounts. PT-73: the adder's own re-paste (recorded
``joined``, newer than the others' joins) erased their claim, and a magnet the administrator and another member had
joined was removed with nobody told. PT-74: a second account's join kept each dead magnet and ended its guard, freeing
the cap, so two accounts held dead magnets without bound. PT-78: the removed line was named by another account's old
name for the hash. The pentest's probes (pt22 ``pytest_probe/test_pt22_dead_magnets.py``), now asserting the fix. A
fake qBittorrent; nothing is downloaded."""

from __future__ import annotations

import time

from app.routers import torrents
from tests import test_local_index, test_watch_pack_episode
from tests.test_accounts import create, member
from tests.test_d18_security import _magnet, _until, pack  # noqa: F401 - fixture
from tests.test_d20_pt68 import _digest, _waiting
from tests.test_watch_member_view import _put

# the shared fixtures of the day-21 PT-71 tests (a pack-aware fake qBittorrent)
net, show, fake_qbit = test_local_index.net, test_watch_pack_episode.show, test_watch_pack_episode.fake_qbit


def _short(monkeypatch, wait: float = 0.8) -> None:
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.05)
    monkeypatch.setattr(torrents, "METADATA_WAIT", wait)  # production: 1800 s


def _dead(fake_qbit, h: str, name: str) -> None:
    _put(fake_qbit, h, name, state="metaDL")
    fake_qbit.torrents[h]["has_metadata"] = False


def _expired(state) -> list[tuple[str, str]]:
    with state.db.connect() as conn:
        return [tuple(r) for r in conn.execute("SELECT username, target FROM audit WHERE action=?",
                                               (torrents.EXPIRED_MAGNET,))]


def _waits(seconds: float) -> None:
    time.sleep(seconds)


def test_pt73_the_adders_own_repaste_keeps_a_magnet_others_joined(pack, fake_qbit, monkeypatch, authed) -> None:  # noqa: F811
    """Probe A: member B adds X (dead); the administrator and member S join X; member B pastes X again. Was: removed
    at the wait's end, an expire-magnet row for member B, nobody else told. Now kept."""
    rowan, admin, state = pack["member"], pack["admin"], pack["state"]
    create(authed, "sister")
    sister = member(authed, "sister")
    _short(monkeypatch, 0.6)
    h = _digest(0x7301)
    assert _magnet(rowan, h, "Shared.Wanted").status_code == 201
    _dead(fake_qbit, h, "Shared.Wanted")
    state.qbit._read_cache.clear()
    assert _magnet(admin, h, "Shared.Wanted").json()["joined"] is True
    assert _magnet(sister, h, "Shared.Wanted").json()["joined"] is True
    time.sleep(0.05)
    assert _magnet(rowan, h, "Shared.Wanted").json()["joined"] is True  # the adder's re-paste: a newer join
    assert _until(lambda: not torrents._guard_rows(state), 10), "the guard ends: kept for the administrator"
    assert h in fake_qbit.torrents, "was removed (pt22 probe A)"
    assert _expired(state) == []
    assert any("Shared" in str(t.get("title")) for t in sister.get("/api/torrents").json()["torrents"]), "still hers"


def test_pt73_a_members_join_alone_keeps_it_too(pack, fake_qbit, monkeypatch, authed) -> None:  # noqa: F811
    """The same with only member S's join and member B's re-paste: her claim counts (in member B's cap, PT-74). Day-22
    review: it lasts one wait from her join, which here is the wait's end: then removed, and both are told."""
    rowan, state = pack["member"], pack["state"]
    create(authed, "sister")
    sister = member(authed, "sister")
    _short(monkeypatch, 0.4)
    h = _digest(0x7302)
    assert _magnet(rowan, h, "Sister.Wants.It").status_code == 201
    _dead(fake_qbit, h, "Sister.Wants.It")
    state.qbit._read_cache.clear()
    assert _magnet(sister, h, "Sister.Wants.It").json()["joined"] is True
    time.sleep(0.05)
    assert _magnet(rowan, h, "Sister.Wants.It").json()["joined"] is True
    _waits(2.0)  # five whole waits
    assert h not in fake_qbit.torrents, "day-22 review: was kept forever, in rowan's cap"
    assert _until(lambda: sorted(_expired(state)) == [("rowan", h), ("sister", h)], 5), "sister's claim counted"
    assert _waiting(state, "rowan") == 0


def test_pt71_still_removes_the_adders_own_dead_magnet_after_their_own_repaste(pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """PT-73's fix doesn't keep a magnet only the adder wants: the re-paste is their own join, not someone else's."""
    rowan, state = pack["member"], pack["state"]
    _short(monkeypatch, 0.4)
    h = _digest(0x7303)
    assert _magnet(rowan, h, "Only.Mine").status_code == 201
    _dead(fake_qbit, h, "Only.Mine")
    state.qbit._read_cache.clear()
    assert _magnet(rowan, h, "Only.Mine").json()["joined"] is True
    assert _until(lambda: h not in fake_qbit.torrents, 10)
    assert _until(lambda: _expired(state) == [("rowan", h)], 5), "logged a moment after the removal"


def test_pt74_a_second_accounts_joins_never_free_the_cap(pack, fake_qbit, monkeypatch, authed) -> None:  # noqa: F811
    """Probe B: cap 3; member B adds 3 dead magnets and member S joins each. Was: at the wait's end each was kept, its
    guard ended and left the cap: 12 dead held after 4 rounds. Now the guards watch on, so the cap holds: a 4th add is
    refused, and at most the cap is held. Day-22 review: member S's claims last one wait from her joins, here at once,
    so a wait later all three are removed for both and leave the cap."""
    rowan, state = pack["member"], pack["state"]
    create(authed, "sister")
    sister = member(authed, "sister")
    _short(monkeypatch, 0.4)
    monkeypatch.setattr(torrents, "GUARD_CAP", 3)
    held = []
    for i in range(3):
        h = _digest(0x7400 + i)
        assert _magnet(rowan, h, f"Dead.{i}").status_code == 201
        _dead(fake_qbit, h, f"Dead.{i}")
        state.qbit._read_cache.clear()
        assert _magnet(sister, h, f"Dead.{i}").json()["joined"] is True
        held.append(h)
    assert _magnet(rowan, _digest(0x74FF), "Over.Cap").status_code == 429
    _waits(1.5)  # more than three whole waits
    assert not any(h in fake_qbit.torrents for h in held), "never held past the wait from the newest join"
    assert _until(lambda: len(_expired(state)) == 6, 5)
    assert sorted(_expired(state)) == sorted((who, h) for h in held for who in ("rowan", "sister"))
    assert _until(lambda: _waiting(state, "rowan") == 0 and not torrents._guard_rows(state), 5)


def test_pt74_a_kept_magnet_whose_details_arrive_ends_its_guard(pack, fake_qbit, monkeypatch, authed) -> None:  # noqa: F811
    """A magnet kept for another member that does find its details is an ordinary download: its guard ends."""
    rowan, state = pack["member"], pack["state"]
    create(authed, "sister")
    sister = member(authed, "sister")
    _short(monkeypatch, 1.0)
    h = _digest(0x7410)
    assert _magnet(rowan, h, "Late.Details").status_code == 201
    _dead(fake_qbit, h, "Late.Details")
    state.qbit._read_cache.clear()
    _waits(0.7)  # day-22 review: a late join, so her claim outlasts member B's wait
    assert _magnet(sister, h, "Late.Details").json()["joined"] is True
    _waits(0.6)  # past member B's wait (1.0 s), inside hers (to 1.7 s)
    assert _waiting(state, "rowan") == 1 and h in fake_qbit.torrents
    _put(fake_qbit, h, "Late.Details")  # details in: downloading
    fake_qbit.torrents[h]["has_metadata"] = True
    state.qbit._read_cache.clear()  # day-22 review: seen before her wait ends (the list is cached for a second)
    assert _until(lambda: _waiting(state, "rowan") == 0, 10)
    assert h in fake_qbit.torrents


def test_pt78_the_removed_line_is_named_by_the_adders_own_name(pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Probe C: another account once named hash X a private title; member B pastes X with no name. Was: the removed
    line showed that title. Now the fallback, as for a hash nobody named."""
    rowan, state = pack["member"], pack["state"]
    _short(monkeypatch)
    h = _digest(0x7501)
    with state.db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(?, 'magnet', 'x', ?, 'Sister.Private.Title', 'admin')", (time.time() - 3600, h))
    torrents.invalidate_downloads_view()
    r = rowan.post("/api/torrents/magnet", json={"magnet": f"magnet:?xt=urn:btih:{h}", "attest_rights": True})
    assert r.status_code == 201, r.text
    _dead(fake_qbit, h, h)
    assert _until(lambda: h not in fake_qbit.torrents, 10)
    torrents.invalidate_downloads_view()
    titles = [x["title"] for x in rowan.get("/api/torrents").json()["removed"]]
    assert titles and all("Sister" not in t for t in titles), titles
    # The adder's own name still names it (day 21's line).
    h2 = _digest(0x7502)
    assert _magnet(rowan, h2, "Brothers.Own.Name").status_code == 201
    _dead(fake_qbit, h2, "Brothers.Own.Name")
    assert _until(lambda: h2 not in fake_qbit.torrents, 10)
    torrents.invalidate_downloads_view()
    titles = [x["title"] for x in rowan.get("/api/torrents").json()["removed"]]
    assert any("Brothers" in t for t in titles), titles
