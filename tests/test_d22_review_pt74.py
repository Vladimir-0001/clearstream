"""Day-22 review SHOULD-2 (docs/SECURITY.md "Day 22: security", review fixes): PT-74 kept a dead magnet another member
joined for good (every wait's end started another, and it held one of the adder's GUARD_CAP places until 429). Now
the claim lasts one METADATA_WAIT of seeking from the newest join; then the magnet is removed for everyone and each
claimant's Downloads says NEVER_FOUND. The administrator's claim still keeps it (test_d22_pt73's probe A)."""

from __future__ import annotations

import time

from app.routers import torrents
from tests import test_local_index, test_watch_pack_episode
from tests.test_accounts import create, member
from tests.test_d18_security import _magnet, _until, pack  # noqa: F401 - fixture
from tests.test_d20_pt68 import _digest, _waiting
from tests.test_d22_pt73 import _dead, _expired, _short

net, show, fake_qbit = test_local_index.net, test_watch_pack_episode.show, test_watch_pack_episode.fake_qbit


def _told(client) -> list[str]:
    torrents.invalidate_downloads_view()
    return [r["message"] for r in client.get("/api/torrents").json()["removed"]]


def test_a_late_join_keeps_a_dead_magnet_one_wait_from_it_then_it_goes_for_everyone(pack, fake_qbit, monkeypatch,  # noqa: F811
                                                                                    authed) -> None:
    rowan, state = pack["member"], pack["state"]
    create(authed, "sister")
    sister = member(authed, "sister")
    _short(monkeypatch, 1.0)
    h = _digest(0x7420)
    started = time.monotonic()
    assert _magnet(rowan, h, "Nobody.Shares.It").status_code == 201
    _dead(fake_qbit, h, "Nobody.Shares.It")
    state.qbit._read_cache.clear()
    time.sleep(0.6)
    assert _magnet(sister, h, "Nobody.Shares.It").json()["joined"] is True
    joined = time.monotonic()
    time.sleep(max(0.0, started + 1.3 - time.monotonic()))  # past member B's own wait
    assert h in fake_qbit.torrents and _expired(state) == [], "her claim lasts a wait from her join"
    assert _waiting(state, "rowan") == 1, "still in rowan's cap meanwhile"
    # The hard end: was never (every wait's end started another, sought = 0, for good).
    assert _until(lambda: h not in fake_qbit.torrents, 3.0), "kept past a wait from the newest join"
    assert time.monotonic() - joined >= 0.9, "removed before her wait was out"
    assert _until(lambda: sorted(_expired(state)) == [("rowan", h), ("sister", h)], 5)
    assert _until(lambda: _waiting(state, "rowan") == 0 and not torrents._guard_rows(state), 5), "the cap is free"
    assert _told(rowan) == [torrents.NEVER_FOUND]
    assert _told(sister) == [torrents.NEVER_FOUND]
