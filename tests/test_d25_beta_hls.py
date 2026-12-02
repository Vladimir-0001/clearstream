"""Day 25, release channels: ``hls_file`` acts for the account that reads (review of PR #133; docs/OPERATIONS.md
"Release channels", the agents' refusal).

``hls_file`` has no session dependency, so nothing set ``qbit.ACCOUNT`` for it: the work an HLS read starts (a parked
session's revival, a seek's restart, a pack's priorities) ran as no account, and beta's ``beta-*`` refusal let it
through to production's qBittorrent. Day 24 made it set the account itself: a sign-in's own, or for a playback-token
caller (AirPlay, Apple's player) the session's. This reads one fragment of each kind and makes the qBittorrent change a
read's work could make. A fake qBittorrent.
"""

from __future__ import annotations

import secrets
from pathlib import Path

import pytest

from app import vod
from app.qbit import ACCOUNT, ACCOUNT_REFUSAL, QbitReadOnly
from tests.conftest import login
from tests.helpers import screen
from tests.test_accounts import create, member

pytestmark = pytest.mark.usefixtures("fresh_playback")
AGENT = "beta-user1"
HASH = "c" * 40


def _session(account: str) -> vod.VodSession:
    root = Path("/nonexistent")
    session = vod.VodSession(secrets.token_hex(12), root / "film.mkv", {"copy_video": False, "duration": 18.0}, 0,
                             root, (0.0, 6.0, 12.0, 18.0), 0.0, (0.0, 6.0, 12.0), owner="phone", account=account)
    vod._sessions[session.id] = session
    return session


def test_an_hls_read_acts_for_its_account_so_an_agents_is_refused(make_client, settings, fake_qbit,
                                                                  monkeypatch) -> None:
    owner = make_client(settings.model_copy(update={"qbit_readonly_accounts": "beta-"}))
    login(owner)
    create(owner, AGENT)
    agent = member(owner, AGENT)
    airplay = screen(owner)  # no sign-in: the playback token only
    qbit = owner.app.state.cs.qbit
    fake_qbit.torrents[HASH] = {"hash": HASH, "name": "Pack", "state": "downloading", "progress": 0.5}
    seen: list[tuple[str | None, str]] = []

    async def file(session: vod.VodSession, name: str, ahead: bool = False, probe: bool = False) -> bytes:
        try:  # a change the read's own work makes in qBittorrent (vod.file's signature)
            await qbit.pause([HASH])
            seen.append((ACCOUNT.get(), "through"))
        except QbitReadOnly as exc:
            seen.append((ACCOUNT.get(), str(exc)))
        return b"\0" * 64

    monkeypatch.setattr(vod, "file", file)
    try:
        mine, owners = _session(AGENT), _session("admin")
        reads = [agent.get(f"/api/media/hls/{mine.id}/seg00001.m4s"),
                 airplay.get(f"/api/media/hls/{mine.id}/seg00001.m4s?playback_token={mine.token}"),
                 owner.get(f"/api/media/hls/{owners.id}/seg00001.m4s")]
    finally:
        vod._sessions.clear()
    assert [r.status_code for r in reads] == [200, 200, 200], [r.text for r in reads]
    assert seen == [(AGENT, ACCOUNT_REFUSAL), (AGENT, ACCOUNT_REFUSAL), ("admin", "through")], \
        "without the account: [(None, 'through')] * 3, the agent's reads changed qBittorrent"
    assert fake_qbit.calls.count("/api/v2/torrents/stop") == 1, "only the owner's read reached qBittorrent"
