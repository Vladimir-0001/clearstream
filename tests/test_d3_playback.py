"""Day 3, playback (docs/PLAY-NOW.md "Day 3: start limits"): the day-2 "own start under way" rule for native VOD.

A native VOD start spends up to ``vod.PLAY_INDEX_SECONDS`` on the film's keyframe index before its session exists.
Starts under way didn't count toward the account's share, so a phone's second tap in that window started alongside
the first, and whichever finished last replaced the other: the film tapped first could stop the one tapped second.
Now a start under way holds its place (with the sign-in that asked), and that screen's second start is answered 503
"This screen is still starting…" (the player retries), never given another screen's film to stop.
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from app import transcode, vod
from tests.helpers import screen
from tests.test_accounts import create, member
from tests.test_transcode import mkv_client  # noqa: F401 - fixture


@pytest.fixture(autouse=True)
def fresh():
    def reset() -> None:
        transcode._replaced.clear()
        vod._sessions.clear()  # a route test's sessions belong to its client's (closed) event loop
        getattr(vod, "_starting_by", {}).clear()  # (getattr: the same tests run on HEAD, on-head.sh)
        vod._reaper = transcode._hls_reaper = None

    reset()
    yield
    reset()


def test_route_tv_plays_native_vod_and_the_phone_taps_two_films_quickly(mkv_client, monkeypatch) -> None:  # noqa: F811
    authed, first = mkv_client
    downloads = Path(authed.app.state.cs.settings.downloads_dir)  # type: ignore[attr-defined]
    (downloads / "Show.S01E02.1080p.WEB.H264-GRP.mkv").write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    second = next(m["id"] for m in authed.get("/api/media", params={"q": "Show"}).json()["items"] if m["id"] != first)

    async def index(path: Path, *_a: Any, **_k: Any) -> None:
        # The first film's keyframe index takes a moment (on the NAS up to PLAY_INDEX_SECONDS); the second's is known.
        if "S01E01" in path.name:
            await asyncio.sleep(1.0)
        return None  # not known in time: the session converts (no encoder runs until a fragment is asked for)

    monkeypatch.setattr(vod, "_index", index)
    create(authed)
    name = authed.app.state.cs.settings.cookie_name  # type: ignore[attr-defined]
    tv_token, phone_token = (member(authed).cookies[name] for _ in range(2))
    screens = screen(authed)  # one client, so one event loop, for both screens' requests (day 22: no app restart)
    screens.cookies.clear()

    def ask(token: str, media_id: int):
        return screens.get(f"/api/media/{media_id}/hls?native_vod=true", headers={"cookie": f"{name}={token}"})

    try:
        tv = ask(tv_token, second)
        assert tv.status_code == 200 and tv.json()["timeline"] == "vod", tv.text
        tv_session = tv.json()["session"]
        out: dict[int, Any] = {}
        taps = [threading.Thread(target=lambda m=m: out.update({m: ask(phone_token, m)})) for m in (first, second)]
        taps[0].start()
        deadline = time.monotonic() + 5
        while not vod._starting and time.monotonic() < deadline:
            time.sleep(0.01)
        assert vod._starting, "the first tap's start is under way"
        taps[1].start()  # the second film while the first one's index is still being read
        for t in taps:
            t.join(10)
        assert tv_session in vod._sessions, "the TV's film was not stopped for the phone"
        assert out[first].status_code == 200
        # Before: 200, and the first film (finishing later) then replaced it, so the phone's player of the film it
        # chose last was stopped and the one it left kept playing.
        busy = out[second]
        assert busy.status_code == 503 and busy.headers["retry-after"] == "5", busy.text  # the player retries
        assert busy.json()["detail"].startswith("This screen is still starting")
        # The retry (the first start is done now) replaces the phone's own first film, never the TV's.
        again = ask(phone_token, second)
        assert again.status_code == 200
        assert tv_session in vod._sessions and out[first].json()["session"] not in vod._sessions
        phone = hashlib.sha256(phone_token.encode()).hexdigest()
        assert [s.path.name for s in vod._sessions.values() if s.owner == phone] == ["Show.S01E02.1080p.WEB.H264-GRP.mkv"]
        assert not vod._starting and not vod._starting_by, "a finished or refused start holds no place"
    finally:  # each client runs its own event loop: shutting the app down must not wait on another loop's reaper
        vod._sessions.clear()
        vod._reaper = None
        screens.__exit__(None, None, None)


@pytest.mark.anyio
async def test_starts_under_way_hold_their_place_and_a_third_screen_still_gets_one(tmp_path, monkeypatch) -> None:
    info = {"copy_video": True, "duration": 1234.5}
    release = asyncio.Event()

    async def index(path: Path, *_a: Any, **_k: Any) -> None:
        if path.name == "slow.mkv":
            await release.wait()
        return None

    monkeypatch.setattr(vod, "_index", index)

    async def play(screen: str, film: str = "fast") -> vod.VodSession:
        return await vod.start(tmp_path / f"{film}.mkv", info, 0, 0, tmp_path / "hls", owner=screen, account="ellis")

    try:
        tv = await play("TV")
        laptop = asyncio.create_task(play("LAPTOP", "slow"))  # starting: holds the account's second place
        await asyncio.sleep(0.05)
        assert vod._starting == 1
        # The phone is a third screen with no start of its own: it takes the least recently used place, as before.
        phone = await play("PHONE")
        assert tv.id not in vod._sessions and phone.id in vod._sessions
        # The laptop's own second start while its first is still under way waits for it.
        with pytest.raises(transcode.TranscodeBusy, match="^This screen is still starting"):
            await play("LAPTOP")
        # Another account is not affected by member M's starts.
        other = await vod.start(tmp_path / "fast.mkv", info, 0, 0, tmp_path / "hls", owner="X", account="dad")
        release.set()
        done = await laptop
        assert {s.owner for s in vod._sessions.values() if s.account == "ellis"} == {"PHONE", "LAPTOP"}
        assert done.id in vod._sessions and other.id in vod._sessions and not vod._starting_by
    finally:
        release.set()
        await vod.stop_all()
