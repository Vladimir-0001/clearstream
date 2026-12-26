"""Day 11, encode share team (docs/STREAMING.md "Day 11: one account's share"; pentest PT-37).

1. The share rules (``transcode._encodes_by_account``, ``_share_victim``) count native VOD too: a ``low`` holding a GPU
   session, and a converting session whose run has a GPU session of its own. One account can no longer keep every
   encode slot by mixing kinds (two native-VOD ``low`` holds first, then two forced event re-encodes: 4 of 4 hers,
   2 counted, and another account's required re-encode answered 503 for as long as she kept asking).
2. A required start of another account takes back a *watched* optional ``low`` of an account over its share, before
   any of that account's required re-encodes. It is stopped (``X-Clearstream-Stopped: share``), and its screen's next
   ``low`` is refused with ``LOW_PARKED``: the film plays on as the copy.
3. Guards: one account alone still gets every slot when nobody else needs one, and a ``low`` of an account within its
   share is kept.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app import gpu, transcode, vod
from tests.test_d8_server import COPY, _held, fake_hls, nvenc  # noqa: F401 - shared fixtures
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")


def _low(root: Path, account: str, owner: str, media_id: int = 7) -> vod.VodSession:
    """A watched native VOD ``low``, its GPU session taken the way ``vod._start`` takes it (``hold_encode``)."""
    session = vod.VodSession(f"vod-{account}-{owner}", root / "film.mkv", {"copy_video": True, transcode.GPU_ONLY: True},
                             0, root, (0.0, 6.0, 12.0), 0.0, (0.0, 6.0), owner=owner, account=account)
    session.media_id = media_id
    assert transcode.hold_encode(session.id) is not None, "the kept-slot rule lets it in (day 10)"
    vod._sessions[session.id] = session
    return session


def _converting(root: Path, account: str, owner: str, encoder: str) -> vod.VodSession:
    """A native VOD session converting a film ``auto`` can't copy, its run on ``encoder`` (no hold)."""
    session = vod.VodSession(f"vod-{account}-{owner}", root / "film.mkv", {"copy_video": False}, 0, root,
                             (0.0, 6.0, 12.0), 0.0, (0.0, 6.0), owner=owner, account=account)
    session.run = SimpleNamespace(copy=False, proc=SimpleNamespace(returncode=None, encoder=encoder))  # type: ignore
    vod._sessions[session.id] = session
    return session


def _pentest(root: Path) -> tuple[vod.VodSession, vod.VodSession]:
    """PT-37 on production's caps (4 slots, share 2, 2 per account): mallory's two lows, then two forced re-encodes."""
    assert (transcode.max_hls_encodes(), transcode.encode_share(), transcode.account_encodes()) == (4, 2, 2)
    phone, tablet = _low(root, "mallory", "phone"), _low(root, "mallory", "tablet")
    for screen in ("tv", "laptop"):
        assert transcode._room_check("mallory", screen, encode=True) == set()
        _held("mallory", screen)
    assert transcode.encodes_in_use() == 4
    return phone, tablet


# ----- 1 and 2. the pentest's scenario


@pytest.mark.anyio
async def test_pt37_one_account_can_t_keep_every_slot_by_mixing_kinds(anyio_backend, tmp_path: Path,
                                                                      nvenc) -> None:  # noqa: F811
    phone, tablet = _pentest(tmp_path)
    assert transcode._encodes_by_account()["mallory"] == 4, "before: 2 (only her event re-encodes)"
    # Member M's TV needs a re-encode (HEVC it can't play): one of mallory's lows goes, not a film of hers that needs
    # it.
    gone = transcode._room_check("ellis", "tv", encode=True)  # before: TranscodeBusy (503 "NAS is busy")
    assert gone in ({phone.id}, {tablet.id})
    await transcode._make_room(encode=True, account="ellis", signin="tv")
    lost = phone if phone.id in gone else tablet
    assert lost.id not in vod._sessions and vod.parked(lost.id) is None, "stopped, not parked: its player is playing"
    assert transcode.stopped_headers(lost.id) == {"X-Clearstream-Stopped": "share"}, "its player starts again at once"
    assert transcode.encodes_in_use() == 3 and gpu._active == 1, "its GPU session is free for the TV"
    assert {"mallory-tv", "mallory-laptop"} <= set(transcode._hls), "her required re-encodes play on"
    _held("ellis", "tv")  # the TV's conversion runs
    # The phone's next start asks for low again: refused, and told why; it plays the copy.
    refused = transcode.low_refused(COPY, account="mallory", signin=lost.owner, event=False)
    assert refused == transcode.LOW_BUSY
    assert transcode.screen_reason(refused, lost.owner, 7) == transcode.LOW_PARKED
    # Member D's TV takes her other low the same way; then she is at her share and keeps both re-encodes.
    await transcode._make_room(encode=True, account="dad", signin="tv")
    assert not ({phone.id, tablet.id} & set(vod._sessions))
    _held("dad", "tv")
    assert transcode._encodes_by_account() == {"mallory": 2, "ellis": 1, "dad": 1}
    with pytest.raises(transcode.TranscodeBusy):  # everyone within their share and watching: 503, as before
        transcode._room_check("gran", "tv", encode=True)


@pytest.mark.anyio
async def test_a_low_goes_before_a_required_re_encode_of_the_same_account(anyio_backend, tmp_path: Path,
                                                                          nvenc) -> None:  # noqa: F811
    _held("mallory", "tv"), _held("mallory", "laptop")  # older than her phone's low: choose_victim would pick them
    phone = _low(tmp_path, "mallory", "phone")
    _held("dad", "tv")
    assert transcode.encodes_in_use() == 4 and transcode._encodes_by_account()["mallory"] == 3
    victim = transcode._room_victim(encode=True, account="ellis", signin="tv")
    assert victim is not None and victim[0] is phone and victim[1] is True, "before: TranscodeBusy (2 counted)"
    await transcode._make_room(encode=True, account="ellis", signin="tv")
    assert {"mallory-tv", "mallory-laptop", "dad-tv"} <= set(transcode._hls)
    assert transcode._low_parked[phone.owner][0] == "tv", "recorded for LOW_PARKED"


def test_a_native_vod_run_on_the_gpu_counts_toward_its_account_s_share(tmp_path: Path, nvenc) -> None:  # noqa: F811
    _held("mallory", "tv"), _held("mallory", "laptop"), _held("dad", "tv"), _held("dad", "laptop")
    _converting(tmp_path, "mallory", "phone", gpu.CPU)  # on the CPU: no GPU session of hers
    with pytest.raises(transcode.TranscodeBusy):
        transcode._room_check("ellis", "tv", encode=True)
    _converting(tmp_path, "mallory", "tablet", gpu.CUDA)  # its run's GPU session: mallory uses 3
    assert transcode._encodes_by_account() == {"mallory": 3, "dad": 2}, "before: 2 and 2"
    victim = transcode._room_victim(encode=True, account="ellis", signin="tv")
    assert victim is not None and victim[0].id in {"mallory-tv", "mallory-laptop"} and victim[1], "before: 503"
    assert transcode.encodes_in_use() == 4, "the run itself still never fills the server"


def test_the_low_parked_words_are_true_for_a_watched_low_too() -> None:
    assert "paused" not in transcode.LOW_PARKED and len(transcode.LOW_PARKED) <= transcode.TEXT_MAX
    assert transcode.LOW_CODES[transcode.LOW_PARKED] == "parked"


# ----- 3. guards


def test_one_account_alone_still_gets_every_slot(tmp_path: Path, nvenc) -> None:  # noqa: F811
    phone, tablet = _pentest(tmp_path)  # nobody else needs one: all four slots are hers, nothing stopped
    assert {phone.id, tablet.id} <= set(vod._sessions) and transcode.encodes_in_use() == 4
    # Her own third re-encode replaces her own (account_encodes), never her lows.
    assert transcode._room_check("mallory", "desk", encode=True) == {"mallory-tv"}
    assert transcode._room_victim(encode=False, account="ellis", signin="tv") is None, "another account's copy starts"


def test_a_low_of_an_account_within_its_share_is_kept(tmp_path: Path, nvenc) -> None:  # noqa: F811
    phone = _low(tmp_path, "mallory", "phone")
    _held("mallory", "tv"), _held("dad", "tv"), _held("dad", "laptop")
    # mallory 2 and member D 2: nobody over the share, everyone watching. Not stopped for the share; day 19 (PT-64,
    # tests/test_d19_server2.py): still stepped down to the copy for member M's required re-encode, never for a low.
    assert transcode._room_victim(encode=True, account="ellis", signin="tv") == (phone, transcode.LOW_STEP)
    with pytest.raises(transcode.TranscodeBusy):
        transcode._room_check("ellis", "tv", encode=True, optional=True)
    assert phone.id in vod._sessions and transcode._gpu_holds[phone.id].live


# ----- the route


def test_route_the_pentest_s_forced_re_encode_starts_and_the_low_is_stopped(mkv_client, fake_hls,  # noqa: F811
                                                                           tmp_path: Path, nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    phone, tablet = _pentest(tmp_path)
    forced = client.get(f"/api/media/{mid}/hls", params={"force": "true"})
    assert forced.status_code == 200, f"before: 503 {forced.text}"
    assert fake_hls[-1]["copy_video"] is False and transcode._hls[forced.json()["session"]].encoding
    stopped = [s for s in (phone, tablet) if s.id not in vod._sessions]
    assert len(stopped) == 1 and transcode.stopped_headers(stopped[0].id) == {"X-Clearstream-Stopped": "share"}
    assert {"mallory-tv", "mallory-laptop"} <= set(transcode._hls)
    client.delete(f"/api/media/hls/{forced.json()['session']}")
