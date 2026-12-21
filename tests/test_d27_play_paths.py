"""Day 27, play paths (docs/DOWNLOADS.md "Day 27: every Play resumes"): the user team's F1. A phone started a film, its
download was paused, and the title's Continue watching card played it on the TV and on the phone without resuming it.
The picture stopped at the edge under "Still downloading" and nothing ever came. Only the title page's Play resumed
(``/api/torrents/{id}/resume``, #161): each Play decided for itself, and Continue watching, the next episode, the end
card, a link and the Android app never posted it.

Now the server resumes it when a player of an account that took part in the download streams its file: a session
``/hls`` started (the web, the TV, Android's ``native_vod``), a ``/transcode`` with its seat (the web's progressive
start), and a player's playback-info (``play``, review M1) whose start isn't on the NAS yet (a player that can't begin
until it is). Looks never resume: the title page's warm-up, Get & play's hand-off plans and Android's prefetch ask
playback-info without ``play``.

Rule 9 (member A/B): B streams A's download only when handed it (PT-13). B's ask resumes nothing of A's, and does the
same work whether A's download is paused or not."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import partial, transcode
from app.routers import torrents
from app.routers.media import hand_media
from tests.helpers import PATIENT, wait_until
from tests.test_accounts import create, member
from tests.test_d15_server import _file, _ids

pytestmark = pytest.mark.usefixtures("fresh_playback")

FILM = "Edge Film (2021)/Edge.Film.2021.1080p.WEB.H264-GRP.mkv"
A_HASH = "a1" * 20


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(torrents, "STARTED", 0.0)
    monkeypatch.setattr(torrents, "_resumed", {})


INFO = {"mode": "remux", "copy_video": True, "video": {"codec": "h264"}, "audio": [], "duration": 600.0}


@pytest.fixture
def streams(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """FILM is still downloading (``partial.find`` names A_HASH). Its probe answers INFO and a session starts (no
    ffmpeg: ``start_hls`` and ``stream`` are stand-ins), unless ``refuse`` is set: then the probe fails and the ask is
    refused (422). ``asked``: each ``resume_watched`` ask, by account; ``done``: what each answered."""
    seen: dict[str, Any] = {"asked": [], "done": [], "refuse": False}

    async def find(state: Any, path: Path, torrents: list[dict[str, Any]] | None = None) -> partial.PartialFile:
        return partial.PartialFile(A_HASH, 0, path, path.stat().st_size, 0, 1 << 20)

    async def probe(path: Path, container_mime: str, *, hevc: bool = False, source: str | None = None,
                    key: str | None = None, stamp: tuple[int, float] | None = None, db: Any = None,
                    apple: bool = False, account: str | None = None) -> dict[str, Any]:
        if seen["refuse"]:
            raise transcode.TranscodeUnavailable("not a film (test)")
        return dict(INFO)

    async def start_hls(path: Path, info: dict[str, Any], start: float, audio_index: int, root: Path, media_id: int,
                        source: str | None = None, keyframe: tuple[float, float] | None = None, account: str = "",
                        signin: str = "", warm: bool = False) -> Any:  # transcode.start_hls's signature
        return SimpleNamespace(id="s1", playlist="/api/media/hls/s1/index.m3u8", start=start, encoding=False,
                               process=SimpleNamespace(encoder="copy", stage=""), replaced=[])

    async def stream(path: Path, info: dict[str, Any], start: float, audio_index: int, source: str | None = None,
                     seat: Any = None) -> AsyncIterator[bytes]:  # transcode.stream's signature
        yield b"\x00"

    real = torrents.resume_watched

    async def resume_watched(state: Any, username: str, info_hash: str) -> bool:
        seen["asked"].append(username)
        seen["done"].append(answer := await real(state, username, info_hash))
        return answer

    monkeypatch.setattr(partial, "find", find)
    monkeypatch.setattr(transcode, "available", lambda: True)  # (the routes ask before anything else)
    monkeypatch.setattr(transcode, "probe", probe)
    monkeypatch.setattr(transcode, "start_hls", start_hls)
    monkeypatch.setattr(transcode, "stream", stream)
    monkeypatch.setattr(torrents, "resume_watched", resume_watched)
    return seen


def _until(check: Any) -> Any:
    value = wait_until(check)
    assert value, f"not seen within {PATIENT} s"
    return value


def _download(client: TestClient, fake_qbit: Any, state: str = "stoppedDL") -> None:
    """A's download of FILM at 40 %, paused in Downloads."""
    save, now = client.app.state.cs.settings.qbit_save_path, int(time.time())
    fake_qbit.torrents[A_HASH] = {"hash": A_HASH, "name": FILM.rsplit("/", 1)[-1], "progress": 0.4, "state": state,
                                  "save_path": save, "content_path": f"{save}/{FILM}", "downloaded": 400_000_000,
                                  "num_seeds": 0, "num_leechs": 0, "num_complete": 5, "added_on": now - 86400,
                                  "last_activity": now}


def _submit(client: TestClient, username: str, kind: str = "magnet") -> None:
    with client.app.state.cs.db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(?, ?, 'x', ?, 'Edge Film', ?)", (time.time(), kind, A_HASH, username))


def _setup(authed: TestClient, fake_qbit: Any) -> tuple[int, TestClient, TestClient]:
    film = _ids(authed)[FILM]
    create(authed, "ana")
    create(authed, "ben")
    _download(authed, fake_qbit)
    _submit(authed, "ana")
    return film, member(authed, "ana"), member(authed, "ben")


def _state(fake_qbit: Any) -> str:
    return str(fake_qbit.torrents[A_HASH]["state"])


# Each entry point's first stream ask, as its client sends it. Continue watching, the next episode, the end card and a
# link all open the same player, so each client's ask stands for all of its presses.
ASKS = {
    "web, event HLS (Continue watching, Up next, end card, a link)": ("hls", {"start": 165.0, "audio": 0}),
    "TV (/tv/ Continue watching, the next episode)": ("hls", {"start": 165.0, "audio": 0, "hevc": "true"}),
    "Android (native VOD, every soundtrack)": ("hls", {"start": 165.0, "native_vod": "true", "all_audio": "true"}),
    "web, progressive start": ("transcode", {"start": 165.0}),
}


@pytest.mark.parametrize("how", list(ASKS))
def test_a_players_stream_resumes_its_own_paused_download(how, authed, media_root, fake_qbit, streams) -> None:
    _file(media_root, FILM)
    film, ana, _ben = _setup(authed, fake_qbit)
    route, params = ASKS[how]
    with authed.app.state.cs.db.connect() as conn:  # ana's ready-ahead opening of it, paused once in
        conn.execute("INSERT INTO ready_ahead(username, kind, title_id, season, episode, info_hash, state, created_at)"
                     " VALUES('ana', 'movie', 'tt0000001', NULL, NULL, ?, 'primed', ?)", (A_HASH, time.time()))
    resp = ana.get(f"/api/media/{film}/{route}", params=params)
    assert resp.status_code == 200, resp.text  # a session started (review m3: only then)
    _until(lambda: streams["done"])
    assert streams["done"] == [True] and _state(fake_qbit) == "downloading", (
        "before day 27 only the title page's Play resumed: this press played a paused copy to its edge")
    assert A_HASH in torrents._resumed, "the stuck clock starts afresh, as on /resume"
    with authed.app.state.cs.db.connect() as conn:
        left = conn.execute("SELECT count(*) FROM ready_ahead WHERE info_hash=?", (A_HASH,)).fetchone()[0]
    assert left == 0, "ana's opening is now an ordinary download (played(), #159)"


def test_the_claim_comes_before_the_resume(authed, media_root, fake_qbit, streams, monkeypatch) -> None:
    """#159's order: ``played()`` first, so ready-ahead's pause between the two can't stop a Play just started."""
    from app.readyahead import ReadyAhead

    _file(media_root, FILM)
    film, ana, _ben = _setup(authed, fake_qbit)
    order: list[str] = []
    played = ReadyAhead.played

    def claim(self: Any, info_hash: str, username: str | None = None) -> None:  # ReadyAhead.played's signature
        order.append("played:" + _state(fake_qbit))
        played(self, info_hash, username)

    monkeypatch.setattr(ReadyAhead, "played", claim)
    ana.get(f"/api/media/{film}/hls")
    _until(lambda: streams["done"])
    assert order == ["played:stoppedDL"] and _state(fake_qbit) == "downloading"
    # Review m1: an opening ready-ahead is still fetching is claimed too, as /resume always claimed it. Before, the
    # paused check returned first, and ready-ahead paused it under the player at its next look (native VOD and
    # /transcode don't ask again).
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("INSERT INTO ready_ahead(username, kind, title_id, season, episode, info_hash, state, created_at)"
                     " VALUES('ana', 'movie', 'tt0000001', NULL, NULL, ?, 'fetching', ?)", (A_HASH, time.time()))
    starts = sum(c.endswith(("/start", "/resume")) for c in fake_qbit.calls)
    ana.get(f"/api/media/{film}/transcode")
    _until(lambda: len(streams["done"]) == 2)
    with authed.app.state.cs.db.connect() as conn:
        left = conn.execute("SELECT count(*) FROM ready_ahead WHERE info_hash=?", (A_HASH,)).fetchone()[0]
    assert left == 0 and order == ["played:stoppedDL", "played:downloading"], "the fetching opening stayed ready-ahead's"
    assert streams["done"][-1] is False and sum(c.endswith(("/start", "/resume")) for c in fake_qbit.calls) == starts


def test_a_refused_stream_resumes_nothing(authed, media_root, fake_qbit, streams) -> None:
    """Review m3: the resume ran before /hls's 422, 409 and 429 (and /transcode's), so a refused ask still resumed the
    download and moved it to the front. Now only a started session (or a stream with its seat) does."""
    _file(media_root, FILM)
    film, ana, _ben = _setup(authed, fake_qbit)
    streams["refuse"] = True
    assert ana.get(f"/api/media/{film}/hls").status_code == 422
    assert ana.get(f"/api/media/{film}/transcode").status_code == 422
    assert streams["asked"] == [] and _state(fake_qbit) == "stoppedDL", "a refused ask resumed the download"
    assert not any(c.endswith(("/start", "/resume", "/topPrio")) for c in fake_qbit.calls)
    streams["refuse"] = False
    assert ana.get(f"/api/media/{film}/hls").status_code == 200
    _until(lambda: streams["done"])
    assert streams["done"] == [True] and _state(fake_qbit) == "downloading"


def _audits(client: TestClient) -> list[tuple[str, str]]:
    with client.app.state.cs.db.connect() as conn:
        return [(r["username"], r["detail"]) for r in conn.execute(
            "SELECT username, detail FROM audit WHERE action = 'resumed-download' ORDER BY id")]


def test_the_administrators_player_resuming_anothers_download_is_logged_once(authed, media_root, fake_qbit,
                                                                              streams) -> None:
    """Review m2 (the desk's PT-94 audit in ``resume_watched``): the administrator's player resuming a download another
    account added writes one ``resumed-download`` row, as the administrator's /resume press does. A member's own
    download resumed by their player writes none, and so does the administrator's own."""
    _file(media_root, FILM)
    film, ana, _ben = _setup(authed, fake_qbit)
    ana.get(f"/api/media/{film}/hls")
    _until(lambda: streams["done"])
    assert streams["done"] == [True] and _audits(authed) == [], "a member's own download is theirs to resume"
    fake_qbit.torrents[A_HASH]["state"] = "stoppedDL"
    authed.app.state.cs.qbit._read_cache.clear()
    authed.get(f"/api/media/{film}/hls")
    _until(lambda: len(streams["done"]) == 2)
    assert streams["done"][-1] is True and _audits(authed) == [("admin", A_HASH)], "not logged, or logged twice"
    _submit(authed, "admin")  # the administrator adds it again: now theirs
    fake_qbit.torrents[A_HASH]["state"] = "stoppedDL"
    authed.app.state.cs.qbit._read_cache.clear()
    authed.get(f"/api/media/{film}/hls")
    _until(lambda: len(streams["done"]) == 3)
    assert streams["done"][-1] is True and _audits(authed) == [("admin", A_HASH)], "their own download was logged"


def test_playback_info_resumes_only_for_a_player_whose_start_is_not_here(authed, media_root, fake_qbit, streams,
                                                                         monkeypatch) -> None:
    """A playback-info for a file that can start is also the title page's warm-up and Get & play's hand-off plans:
    looking is not Play, so a download someone paused stays paused. Review M1: so is Android's prefetch, which asks it
    of Home's first Continue watching card and of a title page, start here or not. Only a player's ask (``play``,
    after a press) whose start isn't on the NAS resumes it: that player can't begin until the start arrives."""
    _file(media_root, FILM)
    film, ana, _ben = _setup(authed, fake_qbit)
    streams["refuse"] = True  # (its probe answer doesn't matter here: "unreadable" without a picture)
    gate = partial.gate_for(authed.app.state.cs)
    head = {"ready": True}

    async def pieces(info_hash: str, first_piece: int = 0, max_age: float = partial.PIECES_TTL) -> list[int]:
        return [partial.HAVE]

    def readiness(pf: partial.PartialFile, got: list[int], speed: float | None = None, *, engine: bool = False,
                  peers: int | None = None, seeds: int | None = None, warm_grace: bool = False,
                  fast_speed: float | None = partial.SAME_SPEED, full_cache: bool = False) -> dict[str, Any]:
        assert full_cache
        return {"ready": head["ready"], "head_fraction": 0.4}

    monkeypatch.setattr(gate.pieces, "get", pieces)
    monkeypatch.setattr(partial, "readiness", readiness)
    assert ana.get(f"/api/media/{film}/playback-info").status_code == 200
    assert ana.get(f"/api/media/{film}/playback-info", params={"play": 1}).status_code == 200
    assert streams["asked"] == [] and _state(fake_qbit) == "stoppedDL", "a start that is here: the stream resumes it"
    head["ready"] = False
    for hevc in ("false", "true"):  # Android's prefetch, as it asks: no `play`
        answer = ana.get(f"/api/media/{film}/playback-info", params={"hevc": hevc}).json()
        assert answer["mode"] == "unreadable" and answer["still_downloading"]
    assert streams["asked"] == [] and _state(fake_qbit) == "stoppedDL", (
        "review M1: opening the Android app resumed the paused download (its prefetch is a look)")
    answer = ana.get(f"/api/media/{film}/playback-info", params={"play": 1}).json()
    assert answer["mode"] == "unreadable" and answer["still_downloading"]
    _until(lambda: streams["done"])
    assert streams["done"] == [True] and _state(fake_qbit) == "downloading", (
        "before: a paused copy without its start said \"still downloading\" for good")


def test_a_member_handed_someone_elses_paused_download_resumes_nothing(authed, media_root, fake_qbit,
                                                                       streams, monkeypatch) -> None:
    """Rule 9: B was handed A's file (B's phone opened the title: PT-13 lets B stream it). B's player plays what is
    there and resumes nothing of A's; B's ask looks at A's download no more when it is paused than when it isn't."""
    _file(media_root, FILM)
    film, _ana, ben = _setup(authed, fake_qbit)
    hand_media(authed.app.state.cs, "ben", [film])
    looks: list[str] = []
    find = torrents._find

    async def counted(state: Any, info_hash: str) -> dict[str, Any] | None:  # torrents._find's signature
        looks.append(info_hash)
        return await find(state, info_hash)

    monkeypatch.setattr(torrents, "_find", counted)

    def work(client: TestClient, state: str) -> int:
        """How many times this account's player ask looked A's download up in qBittorrent."""
        fake_qbit.torrents[A_HASH]["state"] = state
        before, n = len(looks), len(streams["done"])
        client.get(f"/api/media/{film}/hls")
        _until(lambda: len(streams["done"]) > n)
        return len(looks) - before

    assert work(ben, "stoppedDL") == work(ben, "downloading") == 0, "B's ask looked at A's download"
    assert streams["done"] == [False, False] and _state(fake_qbit) == "downloading"
    fake_qbit.torrents[A_HASH]["state"] = "stoppedDL"
    assert work(ben, "stoppedDL") == 0 and streams["done"][-1] is False and _state(fake_qbit) == "stoppedDL"
    assert not any(c.endswith(("/start", "/resume", "/topPrio")) for c in fake_qbit.calls)
    _submit(authed, "ben", kind="joined")  # B's Play joined it: B's own Downloads row resumes it, and so does B's player
    ben.get(f"/api/media/{film}/hls")
    _until(lambda: len(streams["done"]) == 4)
    assert streams["done"][-1] is True and _state(fake_qbit) == "downloading"


def test_a_download_already_moving_is_left_as_it_is(authed, media_root, fake_qbit, streams) -> None:
    _file(media_root, FILM)
    film, ana, _ben = _setup(authed, fake_qbit)
    fake_qbit.torrents[A_HASH]["state"] = "stalledDL"
    ana.get(f"/api/media/{film}/hls")
    _until(lambda: streams["done"])
    assert streams["done"] == [False] and _state(fake_qbit) == "stalledDL"
    assert not any(c.endswith(("/start", "/resume", "/topPrio")) for c in fake_qbit.calls)


def test_shutdown_lets_a_players_resume_finish_and_cancels_what_is_stuck() -> None:
    """Review n1: ``media._background`` (a player's resume among it) was neither waited for nor cancelled at shutdown,
    so a resume could reach a closed qBittorrent client. ``drain_background`` (``main.lifespan``, before qBittorrent
    closes) lets quick work end and cancels the rest after its wait."""
    import asyncio

    from app.routers import media

    async def scenario() -> tuple[bool, bool, int]:
        quick, stuck = asyncio.Event(), asyncio.Event()

        async def resume() -> None:
            await asyncio.sleep(0)
            quick.set()

        tasks = [asyncio.create_task(resume()), asyncio.create_task(stuck.wait())]
        media._background.update(tasks)
        for task in tasks:
            task.add_done_callback(media._finish)
        await media.drain_background(wait=1.0)
        return quick.is_set(), tasks[1].cancelled(), len(media._background)

    finished, cancelled, left = asyncio.run(scenario())
    assert finished and cancelled and left == 0
