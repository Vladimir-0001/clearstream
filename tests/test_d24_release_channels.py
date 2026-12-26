"""Day 24, release channels (docs/OPERATIONS.md "Release channels: main -> beta -> production").

Beta talks to production's real qBittorrent, but its database is a nightly copy: it doesn't know the downloads
production tracked after the copy, and production doesn't know beta's. So beta runs with
``CLEARSTREAM_QBIT_AUTOMATION=false``: no qBittorrent change the app makes on its own (PT-71/73/74's dead-magnet
expiry, PT-60's removal, the kept-copy sweep, ready-ahead, Follow, the stuck-piece restart), while everything a person
does (Get & play, add, pause, resume, Remove) works as on production. ``CLEARSTREAM_QBIT_READONLY=true`` (an option
beta doesn't set) refuses every change in the client itself, reads still working. A fake qBittorrent; nothing is
downloaded.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import pytest

from app import follow, health, main, readyahead, trickplay, warmup, watch
from app.partial import Pieces, gate_for
from app.qbit import READONLY_REFUSAL, QbitClient, QbitReadOnly
from app.routers import media, torrents
from tests.conftest import FAKE_QBIT_PASS, FAKE_QBIT_USER
from tests.test_d18_security import _magnet, _spy_deletes, _until, pack  # noqa: F401 - fixture
from tests.test_d20_pt68 import _digest, _waiting
from tests.test_d21_pt71 import _expired, _no_details, _short_wait, fake_qbit, net, show  # noqa: F401 - fixtures
from tests.test_gp_stuck import _no_sleep, _Qbit, _stuck_for

WRITES = {"/api/v2/torrents/add", "/api/v2/torrents/stop", "/api/v2/torrents/start", "/api/v2/torrents/delete",
          "/api/v2/torrents/filePrio", "/api/v2/torrents/topPrio", "/api/v2/torrents/toggleFirstLastPiecePrio"}


# ----- CLEARSTREAM_QBIT_READONLY: every change refused in the client, reads still work


def test_a_read_only_client_refuses_every_change_and_still_reads(fake_qbit) -> None:  # noqa: F811
    h = "a" * 40
    fake_qbit.torrents[h] = {"hash": h, "name": "On.The.NAS", "state": "uploading", "progress": 1}

    async def run() -> list[str]:
        qbit = QbitClient("http://qbittorrent:8080", FAKE_QBIT_USER, FAKE_QBIT_PASS,
                          transport=httpx.MockTransport(fake_qbit.handler), readonly=True)
        try:
            assert [t["hash"] for t in await qbit.torrents()] == [h], "reads work"
            refused = []
            for change in (lambda: qbit.add_magnet(f"magnet:?xt=urn:btih:{'b' * 40}", save_path="/downloads",
                                                   category="clearstream"),
                           lambda: qbit.add_torrent_file("x.torrent", b"d4:infod4:name1:xee", save_path="/downloads",
                                                         category="clearstream"),
                           lambda: qbit.pause([h]), lambda: qbit.resume([h]),
                           lambda: qbit.delete([h], delete_files=False), lambda: qbit.set_file_priority(h, [0], 0),
                           lambda: qbit.toggle_first_last_piece_prio([h])):
                with pytest.raises(QbitReadOnly) as err:
                    await change()
                refused.append(str(err.value))
            await qbit.top_priority([h])  # best effort by design: refused quietly
            return refused
        finally:
            await qbit.aclose()

    refused = asyncio.run(run())
    assert refused == [READONLY_REFUSAL] * 7
    assert not WRITES & set(fake_qbit.calls), "nothing reached qBittorrent"
    assert h in fake_qbit.torrents and fake_qbit.added == []


def test_get_and_play_on_a_read_only_server_says_downloads_are_off(make_client, settings, fake_qbit) -> None:  # noqa: F811
    from tests.conftest import login

    client = make_client(settings.model_copy(update={"qbit_readonly": True}))
    login(client)
    r = client.post("/api/torrents/magnet", json={"magnet": f"magnet:?xt=urn:btih:{'c' * 40}&dn=Some.Film",
                                                  "attest_rights": True})
    assert (r.status_code, r.json()["detail"]) == (422, READONLY_REFUSAL)
    assert client.get("/api/torrents").status_code == 200, "Downloads still lists what qBittorrent has"
    assert fake_qbit.added == []


# ----- CLEARSTREAM_QBIT_AUTOMATION=false: nothing automatic, everything a person does


def test_with_automation_off_a_dead_magnet_is_never_removed_and_the_members_own_remove_works(
        pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Before: removed at its wait's end (PT-71), from production's qBittorrent, by a server whose database doesn't
    know who else wants it."""
    rowan, state = pack["member"], pack["state"]
    monkeypatch.setattr(state.settings, "qbit_automation", False)
    _short_wait(monkeypatch)
    deleted = _spy_deletes(state, monkeypatch)
    h = _digest(41)
    assert _magnet(rowan, h, "Dead.On.Beta").status_code == 201
    _no_details(fake_qbit, h, "Dead.On.Beta")
    assert _until(lambda: not torrents._guard_rows(state) and _waiting(state, "rowan") == 0, 10)
    time.sleep(0.3)  # several polls past the wait's end
    assert h in fake_qbit.torrents and deleted == [] and _expired(state) == []
    # The member's own Remove still reaches qBittorrent.
    assert rowan.delete(f"/api/torrents/{h}").status_code == 204
    assert deleted == [([h], False)] and h not in fake_qbit.torrents


def test_with_automation_off_pt60_leaves_a_magnet_on_someone_elses_files_to_production(pack, fake_qbit,  # noqa: F811
                                                                                        monkeypatch) -> None:
    from tests.test_d18_security import MEMBERS, PACK, _put

    rowan, state = pack["member"], pack["state"]
    monkeypatch.setattr(state.settings, "qbit_automation", False)
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.02)
    deleted = _spy_deletes(state, monkeypatch)
    assert _magnet(rowan, MEMBERS, "Innocent.Name").status_code == 201
    _put(fake_qbit, MEMBERS, "Innocent.Name", state="metaDL")
    pack["listing"][MEMBERS] = []
    fake_qbit.torrents[MEMBERS].update(name=PACK, content_path=f"/downloads/{PACK}", state="downloading")
    pack["listing"][MEMBERS] = [{"name": f"{PACK}/zz-pad.nfo", "progress": 0.0}]
    assert _until(lambda: not torrents._guard_rows(state), 5), "the guard ended"
    assert deleted == [] and MEMBERS in fake_qbit.torrents  # (it still opens nothing: PT-63's owner rule)


def test_with_automation_off_the_stuck_piece_restart_never_runs(monkeypatch) -> None:
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    assert _stuck_for(30, _Qbit(peers=8, speed=3 * 2**20)) == ["stop", "start"]  # production, as before

    async def run(qbit: _Qbit) -> list[str]:
        pieces = Pieces(qbit, automation=False)
        pieces.playing = lambda _h: True
        pieces._first_gap["h" * 40] = (1, time.monotonic() - 30)
        await pieces.get("h" * 40)
        return qbit.calls

    assert asyncio.run(run(_Qbit(peers=8, speed=3 * 2**20))) == []
    state = type("State", (), {"qbit": _Qbit(1, 0), "settings": type("S", (), {"qbit_automation": False})()})()
    assert gate_for(state).pieces.automation is False, "the app's gate takes the setting"


class _Service:
    def __init__(self, started: list[str], name: str) -> None:
        self.started, self.name = started, name

    async def run_forever(self, interval: float = 0.0) -> None:
        self.started.append(self.name)


@pytest.mark.parametrize(("automation", "warm"), [(True, True), (False, False), (False, True), (True, False)])
def test_with_automation_off_the_background_writers_are_not_started(make_client, settings, monkeypatch,
                                                                     automation: bool, warm: bool) -> None:
    """Ready-ahead and Follow add, pause and remove; the kept-copy sweep removes; the guards' restart removes. Review of
    PR #114: beta's warmup (``CLEARSTREAM_WARMUP_ENABLED=false``) doesn't read the NAS drive while the family streams."""
    from fastapi.testclient import TestClient

    started: list[str] = []

    async def mark(name: str) -> None:
        started.append(name)

    async def keep_sweeper(state: Any) -> None:
        await mark("keep_sweeper")

    async def rewatch_metadata(state: Any) -> None:
        await mark("rewatch_metadata")

    async def warm_forever(state: Any) -> None:
        await mark("warmup")

    monkeypatch.setattr(readyahead, "service", lambda state: _Service(started, "readyahead"))
    monkeypatch.setattr(follow, "service", lambda state: _Service(started, "follow"))
    monkeypatch.setattr(trickplay, "service", lambda state: _Service(started, "trickplay"))
    monkeypatch.setattr(watch, "keep_sweeper", keep_sweeper)
    monkeypatch.setattr(torrents, "rewatch_metadata", rewatch_metadata)
    monkeypatch.setattr(warmup, "run_forever", warm_forever)
    s = settings.model_copy(update={"qbit_automation": automation, "warmup_enabled": warm})
    state = main.build_state(s, qbit_transport=httpx.MockTransport(lambda r: httpx.Response(404)),
                             http_transport=httpx.MockTransport(lambda r: httpx.Response(404)))

    async def no_index(interval: float, run_first: bool) -> None:
        await mark("indexer")

    async def no_warm() -> None:
        return None

    # Exercise real startup wiring and state ownership. Only stub the periodic loop.
    monitor = health.service(state)
    monkeypatch.setattr(monitor, "run_forever", _Service(started, "health").run_forever)
    monkeypatch.setattr(state.indexer, "run_forever", no_index)
    monkeypatch.setattr(state.entertainment, "warm", no_warm)
    writers = {"readyahead", "follow", "keep_sweeper", "rewatch_metadata"}
    others = {"indexer", "health"} | ({"warmup"} if warm else set())
    with TestClient(main.create_app(state=state, start_background=True)) as client:
        assert _until(lambda: others | (writers if automation else set()) <= set(started), 5), started
        assert monitor.recheck_pass is not None
        assert (monitor.captions is not None) is (automation and warm)
        assert (monitor.warm_fit is not None) is (automation and warm)
        assert not hasattr(state, "_subtitle_warm")
        if not (automation and warm):
            assert client.portal is not None
            client.portal.call(media._schedule_find_ahead, state, 1, "reader", 0, "en")
            assert not hasattr(state, "_caption_find_after")
        time.sleep(0.2)
    assert (writers <= set(started)) is automation and (writers & set(started) == set()) is not automation
    assert ("warmup" in started) is warm
