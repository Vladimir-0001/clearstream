"""Day 21 review fixes, server (docs/SECURITY.md and docs/STREAMING.md "Day 21: review fixes").

1. PT-71's removal (``torrents._expire``) took any member magnet still without its details at the end of its 30 min
   wait. A magnet merely queued in qBittorrent (``queuedDL``, ``has_metadata: false``: libtorrent fetches nothing for a
   queued torrent) or paused (``stoppedDL``) was removed with the false words "never found its details": Get missing
   episodes adds a season one row after another, each at the front of the queue, so most of a 24-episode season waits
   queued. Now only lists that show the magnet fetching its details (``metaDL``/``forcedMetaDL``) count toward its
   wait; a queued or paused one is kept, and its guard watches on (still counted in GUARD_CAP).
2. During a qBittorrent freeze, a new /hls or /transcode start of a film seen downloading in the last 5 min went
   through the gate, which waited 10 s for a fresh piece map and failed. Now the gate serves the ranges the last map
   (``Pieces.last``) shows downloaded: pieces only arrive.

A fake qBittorrent; nothing is downloaded.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import httpx
import pytest

from app import partial
from app.partial import HAVE, Gate, PartialFile, Pieces
from app.qbit import QbitUnavailable
from app.routers import torrents
from tests.test_d18_security import _from_result, _magnet, _spy_deletes, _until, pack  # noqa: F401 - fixture
from tests.test_d20_pt68 import _waiting
from tests.test_watch_member_view import _put


def _digest(n: int) -> str:
    return f"{n + 21000:040x}"  # never the fixture's, nor the other day-20/21 files'


def _short_wait(monkeypatch: pytest.MonkeyPatch, wait: float = 0.4) -> None:
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.05)
    monkeypatch.setattr(torrents, "METADATA_WAIT", wait)  # production: 1800 s


def _no_details(fake_qbit, digest: str, name: str, state: str) -> None:
    _put(fake_qbit, digest, name, state=state)
    fake_qbit.torrents[digest]["has_metadata"] = False  # as qBittorrent 5.1's list says it


def _expired(state) -> list[str]:
    with state.db.connect() as conn:
        return [r[0] for r in conn.execute("SELECT target FROM audit WHERE action = ?", (torrents.EXPIRED_MAGNET,))]


# ----- 1. a queued or paused magnet is not "never found": only time fetching its details counts


@pytest.mark.parametrize("held", ["queuedDL", "stoppedDL", "pausedDL"])
def test_review_a_members_queued_or_paused_magnet_is_kept_past_its_wait(pack, fake_qbit, monkeypatch,  # noqa: F811
                                                                        held: str) -> None:
    """Before: removed at the wait's end with "This download never found its details and was removed." Now kept, its
    guard still running (and counted), and nothing in the activity log."""
    rowan, state = pack["member"], pack["state"]
    _short_wait(monkeypatch)
    h = _digest(1)
    assert _magnet(rowan, h, "Queued.Behind.Others").status_code == 201
    _no_details(fake_qbit, h, "Queued.Behind.Others", held)
    time.sleep(torrents.METADATA_WAIT * 3)  # three whole waits, queued or paused throughout
    assert h in fake_qbit.torrents, "was removed: queued time counted as time spent finding its details"
    assert _expired(state) == [] and rowan.get("/api/torrents").json()["removed"] == []
    assert _waiting(state, "rowan") == 1 and torrents._guard_rows(state) == {h: "rowan"}, "still guarded, counted"


def test_review_a_magnet_counts_only_its_time_fetching_details_then_dead_is_still_removed(pack, fake_qbit,  # noqa: F811
                                                                                         monkeypatch) -> None:
    """PT-71's dead case still holds: once it starts and fetches for a whole wait without details, it is removed."""
    rowan, state = pack["member"], pack["state"]
    _short_wait(monkeypatch)
    deleted = _spy_deletes(state, monkeypatch)
    h = _digest(2)
    assert _magnet(rowan, h, "Queued.Then.Dead").status_code == 201
    _no_details(fake_qbit, h, "Queued.Then.Dead", "queuedDL")
    time.sleep(torrents.METADATA_WAIT * 1.5)
    assert h in fake_qbit.torrents and deleted == []
    fake_qbit.torrents[h]["state"] = "metaDL"  # its turn came: it now looks for its details, and never finds them
    started = time.monotonic()
    assert _until(lambda: h not in fake_qbit.torrents, 10), "the dead magnet must still be removed (PT-71)"
    assert time.monotonic() - started >= torrents.METADATA_WAIT * 0.8, "its queued time was counted"
    # The audit row is written just after the removal: a slower CI host (the Jetson) reads it a moment later.
    assert deleted == [([h], False)] and _until(lambda: _expired(state) == [h], 5), _expired(state)
    assert _until(lambda: _waiting(state, "rowan") == 0 and not torrents._guard_rows(state))


def test_review_a_24_episode_season_from_get_missing_episodes_is_all_kept_past_the_wait(pack, fake_qbit,  # noqa: F811
                                                                                       monkeypatch) -> None:
    """The family's path: the sheet adds one /from-result magnet per row (each at the queue's front), qBittorrent
    runs 3 and queues the rest without details. Before: the 21 queued were removed after 30 min. Now all 24 stay; the 3
    running get their details and are checked, the queued keep their guards."""
    rowan, admin, state = pack["member"], pack["admin"], pack["state"]
    _short_wait(monkeypatch)
    names = [f"Family.Show.S02E{i + 1:02d}" for i in range(24)]
    episodes = [f"magnet:?xt=urn:btih:{_digest(100 + i)}&dn={n}" for i, n in enumerate(names)]
    assert admin.put("/api/catalogs", json={"id": "catalog_fam", "name": "Family list",
                                            "magnets": episodes}).status_code == 204
    for i, magnet in enumerate(episodes):
        assert _from_result(rowan, magnet).status_code == 201, i + 1
        _no_details(fake_qbit, _digest(100 + i), names[i], "queuedDL")
    for i in range(21, 24):  # the last added are at the front: they run, and their details come
        _put(fake_qbit, _digest(100 + i), names[i], state="downloading")
    time.sleep(torrents.METADATA_WAIT * 3)
    assert [n for i, n in enumerate(names) if _digest(100 + i) not in fake_qbit.torrents] == []
    assert _expired(state) == [] and rowan.get("/api/torrents").json()["removed"] == []
    assert _until(lambda: _waiting(state, "rowan") == 21), "the queued 21 still guarded; the running 3 checked"


# ----- 2. a qBittorrent freeze: the gate serves what the last piece map shows downloaded


class _Freezing:
    """qBittorrent's piece map: the first half of the file in, then (``frozen``) each ask times out after ``wait``."""

    def __init__(self, pieces: list[int], wait: float = 0.3) -> None:
        self.pieces, self.wait, self.frozen, self.asks = pieces, wait, False, 0

    async def piece_states(self, _hash: str) -> list[int]:
        self.asks += 1
        if self.frozen:
            await asyncio.sleep(self.wait)  # production: qBittorrent's 10 s timeout
            raise QbitUnavailable("qBittorrent didn't answer")
        return list(self.pieces)


def _film(tmp_path: Path) -> PartialFile:
    path = tmp_path / "Film.mkv"
    path.write_bytes(bytes(range(256)) * 32)  # 8 pieces of 1 KiB
    return PartialFile("f" * 40, 0, path, 8192, 0, 1024)


def test_review_a_new_read_during_a_qbittorrent_freeze_is_served_from_the_last_piece_map(tmp_path: Path,
                                                                                        monkeypatch) -> None:
    """A film seen downloading (its map read once), then qBittorrent freezes. A new /hls or /transcode start (ffmpeg's
    reads through the gate): before, every read failed on the map ask; now the pieces the last map shows are served,
    and a read past them fails as before (nothing known there)."""
    pf = _film(tmp_path)
    monkeypatch.setattr(partial, "PIECES_TTL", 0.0)  # every read asks qBittorrent, as a read after a second does

    async def scenario() -> None:
        qbit = _Freezing([HAVE] * 4 + [0] * 4)
        gate = Gate(Pieces(qbit))
        assert (await gate.pieces.get(pf.info_hash)).count(HAVE) == 4  # seen downloading: the shared map
        qbit.frozen = True
        url = await gate.url(pf)
        async with httpx.AsyncClient() as client:
            r = await client.get(url, headers={"Range": "bytes=0-4095"})
            assert (r.status_code, r.content) == (206, pf.path.read_bytes()[:4096]), "the downloaded part plays"
            with pytest.raises(httpx.RemoteProtocolError):
                await client.get(url, headers={"Range": "bytes=4096-8191"})  # not known downloaded: no zeros
        await gate.close()

    asyncio.run(scenario())


def test_review_readers_waiting_behind_an_unanswered_map_ask_share_its_answer(tmp_path: Path, monkeypatch) -> None:
    """ffmpeg's probe and the player open several reads at once: each waited behind the lock for the one before, then
    asked again (a 10 s timeout each). Now one ask's failure answers every reader that waited on it.
    Day 25 (docs/CI.md "Day 25"): the ask times out after 1 s, not 0.3, and the time is in whole milliseconds. Four
    readers in turn take 4 waits; sharing takes 1, and the 2.5-wait bound left a loaded CI worker 450 ms for the rest
    (CI run 3380: 874 ms against 750). Now it leaves 1,500 ms."""
    pf = _film(tmp_path)
    monkeypatch.setattr(partial, "PIECES_TTL", 0.0)

    async def scenario() -> None:
        qbit = _Freezing([HAVE] * 8, wait=1.0)
        gate = Gate(Pieces(qbit))
        await gate.pieces.get(pf.info_hash)
        qbit.frozen, qbit.asks = True, 0
        url = await gate.url(pf)
        async with httpx.AsyncClient() as client:
            started = time.monotonic()
            answers = await asyncio.gather(*(client.get(url, headers={"Range": f"bytes={i * 1024}-8191"})
                                             for i in range(4)))
            took_ms = round((time.monotonic() - started) * 1000)
        assert [len(r.content) for r in answers] == [8192 - i * 1024 for i in range(4)]
        assert qbit.asks == 1, f"each reader asked on its own: {qbit.asks} timeouts in a row"
        assert took_ms < round(qbit.wait * 1000) * 5 // 2, took_ms
        qbit.frozen = False
        assert (await gate.pieces.get(pf.info_hash, max_age=0)).count(HAVE) == 8 and qbit.asks == 2, "asked again"
        await gate.close()

    asyncio.run(scenario())
