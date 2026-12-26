"""Pentest cycle 1, PT-3 and the rest of PT-4 (docs/SECURITY.md "Day 2: PT-3, PT-4 and PT-9").

PT-3: native VOD sessions (12), event-HLS sessions and their re-encodes, the 4 progressive conversions and the 3 GB
``/hls`` RAM disk were shared by the house with no per-account cap, so one member could keep everyone else on 503.
PT-4: a subtitle file another download brought into a shared folder (the downloads root) showed on this film.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import subtitles, transcode, vod
from tests.test_accounts import create, member
from tests.test_transcode import MKV, _probe, mkv_client  # noqa: F401 - fixture

INFO = transcode.plan(_probe(MKV), "video/x-matroska") | {"copy_video": False}
# Every test starts and ends with no session or record (a route test's sessions belong to its client's closed loop).
pytestmark = pytest.mark.usefixtures("fresh_playback")


@pytest.fixture
async def stopped(anyio_backend):
    yield
    await vod.stop_all()
    await transcode.stop_all_hls()


def _mine(account: str) -> list[vod.VodSession]:
    return [s for s in vod._sessions.values() if s.account == account]


async def _vod(tmp_path: Path, account: str, screen: str, film: str = "a") -> vod.VodSession:
    return await vod.start(tmp_path / f"{film}.mkv", INFO, 0, 0, tmp_path / "hls", owner=screen, account=account)


# ----- PT-3: native VOD


@pytest.mark.anyio
async def test_a_phone_and_a_tv_play_and_switching_episodes_replaces_only_the_phones_own(tmp_path, stopped):
    tv = await _vod(tmp_path, "rowan", "tv")
    phone = await _vod(tmp_path, "rowan", "phone")
    for episode in "bcde":  # the phone moves on four times, its old sessions never DELETEd (a crash, a lost request)
        phone = await _vod(tmp_path, "rowan", "phone", episode)
    assert {s.id for s in _mine("rowan")} == {tv.id, phone.id}, "the TV kept playing"
    assert not transcode._replaced, "a screen replacing its own session is not a refusal waiting to happen"


@pytest.mark.anyio
async def test_a_third_screen_replaces_the_least_used_and_that_screen_is_told_why(tmp_path, stopped):
    tv = await _vod(tmp_path, "rowan", "tv")
    phone = await _vod(tmp_path, "rowan", "phone")
    tv.last_fragment -= vod.PLAYING_SECONDS + 1  # its player asked for nothing for a while (day 3: idle goes first)
    laptop = await _vod(tmp_path, "rowan", "laptop")
    assert {s.id for s in _mine("rowan")} == {phone.id, laptop.id}
    with pytest.raises(transcode.AccountLimit) as refused:  # the TV's player reconnects: not a war of replacements
        await _vod(tmp_path, "rowan", "tv")
    assert str(refused.value) == ("Your account is already playing on 2 other screens, as many as one account can "
                                  "at once. Playback here stopped when one of them started; stop one to watch here. "
                                  "A screen closed without stopping frees its place within about 1–3 minutes.")  # day-2 review fix; day 3 says what happened here
    assert {s.id for s in _mine("rowan")} == {phone.id, laptop.id}
    await vod.stop(laptop.id)  # the laptop closes: the TV plays again
    assert (await _vod(tmp_path, "rowan", "tv")).account == "rowan"


@pytest.mark.anyio
async def test_one_member_can_no_longer_take_every_native_session(tmp_path, stopped):
    for n in range(transcode.MAX_HLS_SESSIONS):  # the pentest: 12 Plays, here from 12 sign-ins of one account
        await _vod(tmp_path, "rowan", f"signin{n}", f"f{n}")
    assert len(_mine("rowan")) == transcode.ACCOUNT_STREAMS  # was 12, and the next Play anyone made was 503
    for account in ("marlo", "admin"):  # the others still play, the administrator under the same caps
        assert (await _vod(tmp_path, account, "phone")).account == account
        await _vod(tmp_path, account, "tv")
        await _vod(tmp_path, account, "phone", "z")
        assert len(_mine(account)) == 2


# ----- PT-3: event HLS


def _sleeper(monkeypatch):
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, **_k: [sys.executable, "-c", "import time; time.sleep(30)"])


@pytest.mark.anyio
async def test_event_sessions_and_re_encodes_are_shared_per_account(tmp_path, monkeypatch, stopped):
    _sleeper(monkeypatch)
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)  # the CPU: a share of one re-encode per account
    root = tmp_path / "hls"

    async def play(account: str, screen: str, encode: bool = True) -> transcode.HlsSession:
        return await transcode.start_hls(tmp_path / "a.mkv", INFO | {"copy_video": not encode}, 0, 0, root, 1,
                                         account=account, signin=screen)

    phone = await play("rowan", "phone")
    tv = await play("rowan", "tv")  # day 3 (U1): with both slots free, member B's phone and TV both convert...
    assert {phone.id, tv.id} <= set(transcode._hls)
    other = await play("marlo", "tv")  # ...and marlo still gets one: member B's past its share of one goes
    assert transcode.hls_count() == (2, 2)  # day 1: member B held both, and marlo's Play was 503
    assert phone.id not in transcode._hls and {tv.id, other.id} <= set(transcode._hls)
    with pytest.raises(transcode.AccountLimit, match="another account needed one"):
        await play("rowan", "phone")
    copied = await play("rowan", "phone", encode=False)  # copying is no re-encode: phone and TV both play
    assert {tv.id, other.id, copied.id} <= set(transcode._hls)


# ----- PT-3: progressive conversions


@pytest.mark.anyio
async def test_a_seek_replaces_its_own_conversion_and_a_third_screen_is_refused_after_replacing(monkeypatch):
    phone = transcode.claim_stream("rowan", "phone")
    tv = transcode.claim_stream("rowan", "tv")
    seek = transcode.claim_stream("rowan", "phone")  # the browser's next request overlaps the old one
    assert phone.replaced and not tv.replaced and transcode._seats == [tv, seek]
    laptop = transcode.claim_stream("rowan", "laptop")
    assert tv.replaced and transcode._seats == [seek, laptop]
    with pytest.raises(transcode.AccountLimit):
        transcode.claim_stream("rowan", "tv")
    assert transcode.claim_stream("marlo", "tv") in transcode._seats


@pytest.mark.anyio
async def test_a_replaced_conversion_stops_its_ffmpeg_and_frees_its_seat(tmp_path, monkeypatch):
    endless = "import sys, time\nwhile True:\n    sys.stdout.buffer.write(b'x' * 1024); sys.stdout.flush(); time.sleep(0.05)"
    monkeypatch.setattr(transcode, "ffmpeg_args", lambda *_a, **_k: [sys.executable, "-c", endless])
    seat = transcode.claim_stream("rowan", "phone")

    async def watch() -> int:
        chunks = 0
        async for _chunk in transcode.stream(tmp_path / "a.mkv", INFO, 0, 0, None, seat):
            chunks += 1
            if chunks == 1:
                transcode.claim_stream("rowan", "tv")
                transcode.claim_stream("rowan", "phone")  # the same screen seeks: its old conversion goes
        return chunks

    chunks = await asyncio.wait_for(watch(), 15)  # endless before: it ran until the client went away
    assert seat.replaced and seat.proc.returncode is not None and seat not in transcode._seats
    assert chunks < 50, "the stream ended when it was replaced"


def test_the_routes_answer_409_with_the_reason_and_members_play_on_two_screens(mkv_client):  # noqa: F811
    authed, mid = mkv_client
    create(authed)
    phone, tv, laptop = member(authed), member(authed), member(authed)
    url = f"/api/media/{mid}/hls?native_vod=true&force=true"
    try:
        first = phone.get(url).json()["session"]
        tv_session = tv.get(url).json()["session"]
        for _ in range(3):
            assert phone.get(url).status_code == 200  # the phone switches episodes
        assert first not in vod._sessions and tv_session in vod._sessions
        vod._sessions[tv_session].last_access -= 60
        assert laptop.get(url).status_code == 200
        again = tv.get(url)
        assert again.status_code == 409 and "already playing on 2 other screens" in again.json()["detail"]
        assert authed.get(url).status_code == 200, "another account is not affected"
    finally:  # each client runs its own event loop: shutting the app down must not wait on another loop's reaper
        vod._sessions.clear()
        vod._reaper = None


def test_the_player_shows_the_reason_instead_of_converting_or_retrying():
    source = (Path(__file__).parents[1] / "app" / "static" / "app.js").read_text()
    # Day 11: a lower-quality answer asked for ahead (`pre`) is used instead of a second ask.
    # Day 19: the ask gives up after 20 s and asks again (askInTime, tests/d19_player.cjs).
    start = source.index("session = pre ?? await askInTime(`/api/media/${item.id}/hls?${query}`")
    handler = source[start:source.index("fallback();", start)]
    assert "ex?.status === 409" in handler and "text: ex.message })" in handler  # day 7: d7_screens.cjs for the card
    assert '"Playing on too many screens"' in handler  # day 3: or "The NAS is converting other films" (d3_sessions.cjs)


# ----- PT-3: the /hls budget


def _session(root: Path, name: str, account: str, segments: int, requested: int, size: int, age: float):
    directory = root / name
    directory.mkdir(parents=True)
    for i in range(segments):
        f = directory / f"seg{i:05d}.m4s"
        f.write_bytes(b"x" * size)
        os.utime(f, (1_000_000 + age + i, 1_000_000 + age + i))
    session = transcode.HlsSession(name, 1, directory, SimpleNamespace(returncode=None), account=account)  # type: ignore[arg-type]
    session.requested = requested
    transcode._hls[name] = session
    return session


def test_an_account_over_its_share_of_hls_loses_its_own_oldest_segments_behind_its_players(tmp_path, monkeypatch):
    monkeypatch.setattr(transcode, "HLS_BUDGET_BYTES", 400_000)
    try:
        old = _session(tmp_path, "old", "rowan", 110, 89, 1000, age=0)  # 90 behind + 20 ahead, as HLS keeps them
        new = _session(tmp_path, "new", "rowan", 110, 89, 1000, age=5000)
        theirs = _session(tmp_path, "theirs", "marlo", 110, 89, 1000, age=-5000)  # older still, but someone else's
        share = transcode.account_share(tmp_path)
        assert share == 200_000  # two accounts with sessions: half each
        removed = transcode.trim_account("rowan", share)
        assert removed == 20
        assert old.floor == 20 and new.floor == 0, "the oldest segments first, here all from the older session"
        assert len(list(theirs.directory.glob("*.m4s"))) == 110, "another account's segments are never touched"
        assert transcode.trim_account("rowan", 0) > 0
        kept = sorted(int(f.stem[3:]) for f in new.directory.glob("*.m4s"))
        assert kept[0] == 89 - transcode.HLS_MIN_BEHIND, "the newest 15 behind and every one ahead are kept"
        with pytest.raises(transcode.HlsSegmentGone):  # a pruned one answers 410 as before: a new session there
            asyncio.run(transcode.hls_file("old", "seg00000.m4s"))
    finally:
        transcode._hls.clear()


def test_one_family_film_on_the_ram_disk_is_never_trimmed(tmp_path, monkeypatch):
    monkeypatch.setattr(transcode, "HLS_BUDGET_BYTES", int(3 * 2**30 * transcode.HLS_BUDGET_SHARE))
    try:
        _session(tmp_path, "film", "rowan", 110, 89, 2048, age=0)  # stands for 110 x 2.5 MB of 1080p
        assert transcode.trim_account("rowan", transcode.account_share(tmp_path)) == 0
    finally:
        transcode._hls.clear()


# ----- PT-4: cross-film sidecars


def _files(root: Path, names: list[str]) -> None:
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n")


def test_a_video_straight_in_the_downloads_root_gets_only_files_named_after_it(tmp_path):
    root = tmp_path / "downloads"
    video = root / "Film.2020.mkv"
    _files(root, ["Film.2020.mkv", "Film.2020.Extended.mkv", "Film.2020.en.srt", "Film.2020.Extended.en.srt",
                  "Other.Film.en.srt", "Subs/English.srt", "Subs/Film.2020.fr.srt", "Subs/Film.2020/2_Spanish.srt"])
    before = [p.relative_to(root).as_posix() for p in subtitles._sidecars(video)]
    assert "Subs/English.srt" in before and "Film.2020.Extended.en.srt" not in before
    found = [p.relative_to(root).as_posix() for p in subtitles._sidecars(video, root)]
    assert found == ["Film.2020.en.srt", "Subs/Film.2020.fr.srt", "Subs/Film.2020/2_Spanish.srt"]


def test_a_film_in_its_own_folder_keeps_its_tracks_ids_and_labels(tmp_path):
    root = tmp_path / "downloads"
    folder = root / "Film (2020)"
    video = folder / "Film.2020.mkv"
    _files(folder, ["Film.2020.mkv", "Film.2020.en.srt", "Film.2020-alt.srt", "Subs/2_English.srt",
                    "Subs/French.srt"])
    st = video.stat()
    listed = [(t["id"], t["label"]) for t in subtitles.tracks(video, [], (st.st_size, st.st_mtime), media_root=root)]
    assert listed == [("s0", "Subtitles"), ("s1", "English"), ("s2", "English 2"), ("s3", "French")]
    assert listed == [(t["id"], t["label"]) for t in subtitles.tracks(video, [], (st.st_size, st.st_mtime))]


def test_a_name_that_only_starts_like_the_video_is_another_films(tmp_path):
    _files(tmp_path, ["Up.mkv", "Up.en.srt", "Upgrade.en.srt", "Up (2009).srt"])
    assert [p.name for p in subtitles._sidecars(tmp_path / "Up.mkv", tmp_path)] == ["Up (2009).srt", "Up.en.srt"]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_the_subtitle_routes_leave_out_another_downloads_file(authed, media_root):
    _files(media_root, ["Film.2020.en.srt", "Subs/English.srt"])
    (media_root / "Film.2020.mp4").write_bytes(b"\0" * 64)
    authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    media = next(m for m in authed.get("/api/media", params={"page_size": 100}).json()["items"]
                 if m["rel_path"] == "Film.2020.mp4")
    listed = authed.get(f"/api/media/{media['id']}/subtitles").json()
    assert [(t["id"], t["label"]) for t in listed] == [("s0", "English")]  # was also "s1", the root's Subs/English
    assert authed.get(f"/api/media/{media['id']}/subtitles/s1.vtt").status_code == 404
    assert "Hi" in authed.get(f"/api/media/{media['id']}/subtitles/s0.vtt").text
