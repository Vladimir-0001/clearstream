"""Day 19, server team 2 (docs/STREAMING.md "Day 19: server 2").

1. PT-64 (pentest 19, ``scratchpad/pt19/test_pt19_cpu_low_room.py``, copied in below): on a NAS without a GPU a
   watched optional low (a film that plays as the copy) kept its encode slot, so a third account's film that needs
   converting was refused (``TranscodeBusy``). Such a start now steps one watched optional low down to the copy first
   (day 9's answer: X-Clearstream-Quality: auto), event or native; another optional low never does. With one encode
   slot an optional low is refused.
2. Native VOD's ``low_refused`` dry run leaves out this screen's own held low, as event HLS does, and its next low
   takes that slot over (``vod._take_own_hold``): a 2-slot NAS said ``kept`` to an iPhone's second low.
3. ``_magnet_lands_on_existing`` compares other downloads' names as libtorrent may write them (``_written_names``).
"""

from __future__ import annotations

import asyncio
import sys
from collections import deque
from pathlib import Path

import pytest

from app import transcode, vod
from tests.test_d8_server import CONVERT, _held
from tests.test_d18_security import MEMBERS, REFUSED, pack  # noqa: F401 - fixture
from tests.test_d18_server import P720, no_gpu  # noqa: F401 - fixture
from tests.test_transcode import mkv_client  # noqa: F401 - fixture
from tests.test_watch_member_view import _put

pytestmark = pytest.mark.usefixtures("fresh_playback")

IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"
ENDED_LOW = {"X-Clearstream-Ended": "encoder", transcode.QUALITY_HEADER: "auto"}  # ``cpu_step_down``'s answer


@pytest.fixture(autouse=True)
def cpu_record(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Item 4: ``tests/helpers.reset_playback`` clears ``_cpu_runs`` but not ``_cpu_scale``, ``_cpu_slow`` or the
    ``_cpu_usage`` deque (listed for the tools team's ``_SCALARS``); no cgroup quota unless a test writes one."""
    for name, value in {"_cpu_scale": 1.0, "_cpu_slow": None, "_cpu_usage": deque(maxlen=64), "_cpu_runs": {},
                        "CPU_MAX_FILE": tmp_path / "no-cpu.max", "CPU_STAT_FILE": tmp_path / "no-cpu.stat"}.items():
        monkeypatch.setattr(transcode, name, value, raising=False)


# ----- 1. PT-64: a watched optional low gives way to a required re-encode


def _low(account: str, signin: str) -> transcode.HlsSession:
    """An event CPU low of a copy (optional: the film plays as the copy), watched."""
    assert transcode.low_refused(P720, account=account, signin=signin) is None  # the CPU low is given
    s = _held(account, signin)
    s.quality, s.optional = "low", True
    return s


class _Proc:
    """A native run's encoder as ``vod.step_down`` sees it."""
    returncode: int | None = None

    def kill(self) -> None:
        self.returncode = -9


def _native_low(account: str, owner: str, *, playing: bool = True) -> vod.VodSession:
    """A native VOD CPU low holding its slot (a ``CpuHold``, as ``hold_cpu`` gives it), with a run."""
    session = vod.VodSession(f"vod-{account}-{owner}", Path("/nonexistent.mkv"), transcode.low_plan(P720), 0,
                             Path("/nonexistent"), (0.0, 6.0, 12.0), 0.0, (0.0, 6.0), owner=owner, account=account)
    if not playing:
        session.last_fragment -= vod.PLAYING_SECONDS + 1
    session.run = vod._Run(0, Path("/nonexistent"), _Proc(), high=0)  # type: ignore[arg-type]
    vod._sessions[session.id] = session
    transcode._gpu_holds[session.id] = transcode.CpuHold()  # held since a slot was free
    return session


def test_pt64_control_two_required_re_encodes_fit(no_gpu) -> None:  # noqa: F811
    assert transcode.max_hls_encodes() == 2
    _held("sbx-b", "tv")
    assert transcode._room_victim(encode=True, account="sbx-c", signin="tv") is None  # C's film starts


def test_pt64_a_watched_optional_low_steps_down_for_a_third_account_s_required_film(no_gpu) -> None:  # noqa: F811
    """The pentest's case: A's optional low, B's required re-encode, C's required re-encode. Was TranscodeBusy."""
    a = _low("sbx-a", "phone")  # A asked for the lower quality of a film that plays as the copy
    _held("sbx-b", "tv")  # B's film needs converting (required)
    assert transcode._room_victim(encode=True, account="sbx-c", signin="tv") == (a, transcode.LOW_STEP)
    asyncio.run(transcode._make_room(encode=True, account="sbx-c", signin="tv"))
    assert set(transcode._hls) == {"sbx-b-tv"} and a.process.returncode == -9, "A's low ended, B's film plays on"
    assert transcode.low_ended(a.id) and transcode.stopped_headers(a.id) == ENDED_LOW, \
        "A's player goes on with the film's own quality at the same spot (day 9)"
    assert transcode._room_victim(encode=True, account="sbx-c", signin="tv") is None, "C's film starts"
    _held("sbx-c", "tv")  # C converts now: A's next low of the film says why
    assert transcode.screen_reason(transcode.LOW_KEPT, "phone", 1) == transcode.LOW_PARKED


def test_pt64_an_optional_low_never_steps_another_down(no_gpu) -> None:  # noqa: F811
    a = _low("sbx-a", "phone")
    _held("sbx-b", "tv")
    assert transcode.low_refused(P720, account="sbx-c", signin="phone") == transcode.LOW_BUSY
    with pytest.raises(transcode.TranscodeBusy):
        transcode._room_check("sbx-c", "phone", encode=True, optional=True)
    with pytest.raises(transcode.TranscodeBusy):
        asyncio.run(transcode._make_room(encode=True, account="sbx-c", signin="phone", optional=True))
    assert a.id in transcode._hls and not transcode.low_ended(a.id), "A's low plays on"


def test_pt64_a_watched_native_low_steps_down_too(no_gpu) -> None:  # noqa: F811
    movie = _native_low("sbx-a", "iphone")
    _held("sbx-b", "tv")
    assert transcode._room_victim(encode=True, account="sbx-c", signin="tv") == (movie, transcode.LOW_STEP)
    asyncio.run(transcode._make_room(encode=True, account="sbx-c", signin="tv"))
    assert transcode.low_ended(movie.id), "its next fragment says X-Clearstream-Quality: auto"
    assert movie.id not in transcode._gpu_holds and movie.run.proc.returncode == -9, "its slot and run are freed"
    assert movie.id in vod._sessions, "the session stays: its cached fragments are still served"
    assert transcode.encodes_in_use() == 1 and transcode._room_victim(encode=True, account="sbx-c", signin="tv") is None


def test_pt64_idle_and_paused_sessions_still_go_before_a_watched_low(no_gpu) -> None:  # noqa: F811
    a = _low("sbx-a", "phone")
    paused = _native_low("sbx-b", "ipad", playing=False)
    victim, share = transcode._room_victim(encode=True, account="sbx-c", signin="tv")
    assert (victim, share) == (paused, False), "a paused native low is parked first, as on day 9"
    assert a.id in transcode._hls


def test_pt64_with_one_slot_an_optional_low_is_refused(no_gpu, monkeypatch) -> None:  # noqa: F811
    """The pentest's third case: the low took the only slot (``leaves_encode_slot``: "always with a single slot")."""
    monkeypatch.setenv("CLEARSTREAM_MAX_HLS_ENCODES", "1")
    assert transcode.low_refused(P720, account="sbx-a", signin="phone") == transcode.LOW_KEPT
    assert transcode.hold_cpu("vod-a") is None and transcode.cpu_hold_refusal() == transcode.LOW_KEPT
    assert transcode._room_victim(encode=True, account="sbx-b", signin="tv") is None, "the required film starts"
    assert transcode.low_refused(CONVERT, account="sbx-a", signin="phone") is None, "a film auto converts: as before"


_WRITING_HLS = """
import pathlib, sys, time
d = pathlib.Path(sys.argv[1])
(d / "init.mp4").write_bytes(b"init")
for i in range(3):
    (d / f"seg{i:05d}.m4s").write_bytes(b"segment")
(d / "index.m3u8").write_text("#EXTM3U\\n#EXT-X-MAP:URI=\\"init.mp4\\"\\n" + "#EXTINF:2.0,\\nseg00000.m4s\\n" * 1)
time.sleep(30)
"""


def test_route_a_required_film_starts_beside_a_watched_low_by_stepping_it_down(mkv_client, no_gpu,  # noqa: F811
                                                                                monkeypatch) -> None:
    """Through ``/hls``: the server's two slots are A's optional low and B's required re-encode; this account's film
    needs converting (``force``). Was 503 "The NAS is busy converting other films"."""
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "hls_args", lambda _p, _i, _s, _a, directory, **_k: [
        sys.executable, "-c", _WRITING_HLS, str(directory)])
    a = _low("sbx-a", "phone")
    _held("sbx-b", "tv")
    r = client.get(f"/api/media/{mid}/hls", params={"force": "true"})
    print("day 19 (PT-64): a required start on a full NAS beside a watched optional low:", r.status_code, r.json())
    assert r.status_code == 200 and r.json()["quality"] == "auto"
    assert a.id not in transcode._hls and transcode.stopped_headers(a.id) == ENDED_LOW
    assert "sbx-b-tv" in transcode._hls, "the other required film plays on"
    assert client.delete(f"/api/media/hls/{r.json()['session']}").status_code in (200, 204)


# ----- 2. native VOD's dry run leaves out this screen's own held low


def test_native_dry_run_leaves_out_this_screen_s_own_held_low(no_gpu) -> None:  # noqa: F811
    _native_low("sbx-a", "iphone")
    assert transcode.low_refused(P720, account="sbx-a", signin="iphone", event=False) is None, "before: kept"
    assert transcode.low_refused(P720, account="sbx-a", signin="ipad", event=False) == transcode.LOW_KEPT
    assert transcode.low_refused(P720, account="sbx-b", signin="iphone", event=False) == transcode.LOW_KEPT
    _held("sbx-b", "tv")  # the other slot is a required film's: the next low would hold the last one (day 10)
    assert transcode.low_refused(P720, account="sbx-a", signin="iphone", event=False) == transcode.LOW_KEPT
    assert transcode.low_refused(P720, account="sbx-a", signin="ipad", event=False) == transcode.LOW_BUSY
    vod._sessions.clear(), transcode._gpu_holds.clear()
    _held("sbx-a", "iphone").optional = True  # an event low of the same screen: the same answer
    assert transcode.low_refused(P720, account="sbx-a", signin="iphone") == transcode.LOW_KEPT


def test_route_an_iphone_s_next_native_low_takes_its_own_slot_over(mkv_client, no_gpu, monkeypatch) -> None:  # noqa: F811
    """A 2-slot NAS: the iPhone's native low, then its next one (the next episode, a reload) before the first ends.
    Was ``auto`` with ``kept``. Since #494 the first (the same viewer id: its ghost) is replaced and its slot taken.
    Day 37 audit: one viewer id, as one iPhone sends; two ids tested ``_take_own_hold`` instead."""
    client, mid = mkv_client
    apple = {"User-Agent": IPHONE}
    params = {"quality": "low", "native_vod": "true"}
    # Day 37 audit (item 5): one iPhone, one viewer id (the app's own), as the phone sends it.
    apple |= {"X-Clearstream-Client-Id": "iphone-app-1111"}
    first = client.get(f"/api/media/{mid}/hls", headers=apple, params=params).json()
    assert first["quality"] == "low" and first["timeline"] == "vod"
    second = client.get(f"/api/media/{mid}/hls", headers=apple, params=params).json()
    print("day 19 (server 2): an iPhone's second native low on a 2-slot NAS:", second)
    assert second["quality"] == "low" and "quality_code" not in second, "before: auto, kept"
    assert isinstance(transcode._gpu_holds.get(second["session"]), transcode.CpuHold)
    # #494: the same viewer's earlier session is its ghost, replaced outright (not stepped down to auto): its slot is
    # the new low's, and nothing of it is left holding one.
    assert first["session"] not in transcode._gpu_holds and vod.get(first["session"]) is None
    assert transcode.encodes_in_use() == 1, "one slot for the one screen"
    for body in (first, second):
        assert client.delete(f"/api/media/hls/{body['session']}").status_code in (200, 204)
    assert transcode.encodes_in_use() == 0



def test_route_two_tabs_on_one_iphone_step_the_first_low_down(mkv_client, no_gpu, monkeypatch) -> None:  # noqa: F811
    """Two windows of one sign-in (two viewer ids): the second low takes the first's slot by stepping it down
    (``_take_own_hold``; its next fragment: X-Clearstream-Quality: auto), not by replacing it."""
    client, mid = mkv_client
    params = {"quality": "low", "native_vod": "true"}
    first = client.get(f"/api/media/{mid}/hls", headers={"User-Agent": IPHONE, "X-Clearstream-Client-Id": "iphone-tab-1111"},
                       params=params).json()
    second = client.get(f"/api/media/{mid}/hls", headers={"User-Agent": IPHONE, "X-Clearstream-Client-Id": "iphone-tab-2222"},
                        params=params).json()
    assert second["quality"] == "low" and "quality_code" not in second
    assert first["session"] not in transcode._gpu_holds and transcode.low_ended(first["session"])
    assert vod.get(first["session"]) is not None, "the other window's film plays on"
    assert transcode.encodes_in_use() == 1
    for body in (first, second):
        assert client.delete(f"/api/media/hls/{body['session']}").status_code in (200, 204)

# ----- 3. a magnet's name against other downloads, as libtorrent writes both


def test_a_members_magnet_named_like_a_waiting_download_but_for_a_mark_is_refused(pack, fake_qbit) -> None:  # noqa: F811
    """Another download still without a folder (metadata pending): only qBittorrent's list knows its name."""
    rowan = pack["member"]
    _put(fake_qbit, "c" * 40, "Waiting.Pack.S02", state="metaDL")
    _put(fake_qbit, "d" * 40, "Waiting.Pack.S03" + chr(0x200E), state="metaDL")  # its own name holds the mark
    for dn in ("Waiting.Pack.S02%E2%80%8E", "Waiting.Pack.S02%EF%BB%BF", "Waiting.Pack.S03"):
        r = rowan.post("/api/torrents/magnet", json={"magnet": f"magnet:?xt=urn:btih:{MEMBERS}&dn={dn}",
                                                       "attest_rights": True})
        assert (r.status_code, r.json()["detail"]) == (409, REFUSED), f"{dn}: before, 201"


def test_a_name_with_a_mark_of_its_own_beside_other_downloads_is_still_added(pack, fake_qbit) -> None:  # noqa: F811
    """Get & play's names (a Hebrew title with U+200F): compared as written, not refused for holding a mark."""
    _put(fake_qbit, "c" * 40, "Other.Film.2024", state="metaDL")
    dn = "%D7%A1%D7%A8%D7%98%20%E2%80%8F2024"
    r = pack["member"].post("/api/torrents/magnet", json={"magnet": f"magnet:?xt=urn:btih:{MEMBERS}&dn={dn}",
                                                          "attest_rights": True})
    assert r.status_code == 201
