"""Day 15, server team (docs/STREAMING.md "Day 15: server").

1. The Library's ``resume`` (its "watching" status, its Continue watching shelf, a show's resume target) follows Continue
   watching: a file still downloading is resumable, past 95 % in it is the download's edge (day-14 follow-up), and a
   show moves on past an episode watched to the end. The Library left downloading files out and never moved a show
   on, so Home, the Library and the title page named different spots.
2. The web player's warm-switch probe (one byte, ``Range: bytes=0-0``, app.js ``holds``) is nobody's viewing: it is left
   out of ``/stats``' ``served``/``served_bytes``/``served_seconds`` and out of ``last_fragment`` ("heard"), so a
   dropped switch's new session never reads as having played (``transcode.end_kept``).
3. One episode-label form: ``describe`` (``/display``, Continue watching's ``display``) says "S1 E3 · Title", as the
   TV and Android apps show it; ``next.subtitle`` keeps the day-8 form for the installed apps' name cut, and
   ``next.episode_title`` says the name alone.
4. The RTX 2080 SUPER's real stderr for the pentest's 8192x8192 HEVC (a quiet-hour capture, docs/GPU-ENCODING.md
   "Day 15") is classified as the modelled phrases were: out of memory, not a broken GPU, ``nvenc`` next.
"""

from __future__ import annotations

import asyncio
import math
import re
import secrets
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import display, gpu, transcode, vod

pytestmark = pytest.mark.usefixtures("fresh_playback")


def _file(root: Path, rel: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)


@pytest.fixture(autouse=True)
def _patient_qbit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Day 32 (CI 6144 flake, #995): these tests check what Home and the Library do with a download's edge, not the
    0.5 s qBittorrent wait (test_d4_review covers that). Under parallel CI load the fake's list could take past 0.5 s;
    Continue watching then knew no download, read E02's 96 % as the end credits and dropped it: ``{} == {3: 1500}``.
    Same stretch as test_d4_review's ``_known_finished`` test."""
    from app.routers import media

    monkeypatch.setattr(media, "QBIT_WAIT_SECONDS", 5.0)


def _ids(client: TestClient) -> dict[str, int]:
    client.app.state.cs.indexer.scan()
    return {i["rel_path"]: i["id"] for i in client.get("/api/media", params={"page_size": 100}).json()["items"]}


# ----- 1. the Library's resume follows Continue watching

FILM = "Edge Film (2021)/Edge.Film.2021.1080p.WEB.H264-GRP.mkv"
PACK = "Edge Show S01"
E01, E02 = f"{PACK}/Edge Show S01E01.mkv", f"{PACK}/Edge Show S01E02.mkv"


def _downloading(client: TestClient, fake_qbit: Any, rel: str, progress: float) -> None:
    """qBittorrent lists a download of this library path (root 0), ``progress`` done."""
    save = client.app.state.cs.settings.qbit_save_path
    fake_qbit.torrents["a" * 40] = {"hash": "a" * 40, "name": rel.rsplit("/", 1)[-1], "progress": progress,
                                    "state": "downloading", "save_path": save, "content_path": f"{save}/{rel}"}
    client.app.state.cs.qbit._read_cache.clear()  # qBittorrent's reads are shared for a second


def _finished(client: TestClient, fake_qbit: Any) -> None:
    fake_qbit.torrents.clear()
    client.app.state.cs.qbit._read_cache.clear()


def _save(client: TestClient, media_id: int, position: float, duration: float, at: float) -> None:
    """A resume point, saved ``at`` (its ``played_at``: Continue watching's and the Library's order)."""
    r = client.put(f"/api/playback/{media_id}", json={"position": position, "duration": duration})
    assert r.status_code == 204, r.text
    with client.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE user_playback SET updated_at=? WHERE media_id=?", (at, media_id))


def _home(client: TestClient) -> dict[int, float]:
    r = client.get("/api/playback")
    assert r.status_code == 200, r.text
    return {c["media"]["id"]: c["position"] for c in r.json()}


def _watching(client: TestClient) -> dict[int, float]:
    """The Library's "watching" cards, as {resume media id: position}."""
    r = client.get("/api/library", params={"status": "watching"})
    assert r.status_code == 200, r.text
    return {g["resume"]["media"]["id"]: g["resume"]["position"] for g in r.json()["items"]}


def test_a_downloading_film_is_watching_in_the_library_as_on_home(authed, media_root, fake_qbit) -> None:
    _file(media_root, FILM)
    film = _ids(authed)[FILM]
    _downloading(authed, fake_qbit, FILM, 0.6)
    now = time.time()
    _save(authed, film, 1500, 5400, now)  # part-watched while the rest comes
    assert _home(authed) == {film: 1500}
    assert _watching(authed) == {film: 1500}, "before: the Library left the downloading file out (no card, no shelf)"
    _save(authed, film, 261.205, 270, now)  # D14-2: the download's edge, 96.7 %
    _downloading(authed, fake_qbit, FILM, 0.97)
    assert _home(authed) == _watching(authed) == {film: 261.205}, "the edge is no finish"
    card = authed.get("/api/library").json()["items"][0]
    assert card["resume"]["media"]["id"] == card["downloading"][0]["media"]["id"] == film
    assert card["resume"]["played_at"] == pytest.approx(now) and card["resume"]["hidden"] is False
    _finished(authed, fake_qbit)
    assert _home(authed) == _watching(authed) == {}, "complete: past 95 % is the end credits again"


def test_a_hidden_downloading_point_stays_out_of_both(authed, media_root, fake_qbit) -> None:
    """Guard: "hidden from Continue watching" holds for a downloading file too."""
    _file(media_root, FILM)
    film = _ids(authed)[FILM]
    _downloading(authed, fake_qbit, FILM, 0.6)
    _save(authed, film, 1500, 5400, time.time())
    assert authed.delete(f"/api/playback/{film}").status_code == 204
    assert _home(authed) == _watching(authed) == {}


def test_a_show_moves_on_past_an_episode_watched_to_the_end(authed, media_root, fake_qbit) -> None:
    _file(media_root, E01)
    _file(media_root, E02)
    ids = _ids(authed)
    now = time.time()
    _save(authed, ids[E01], 600, 1560, now - 100)  # left half-way
    _save(authed, ids[E02], 1540, 1560, now)  # the next one watched to the end since
    assert _home(authed) == {}, "Continue watching: the show moved on (day 10)"
    assert _watching(authed) == {}, "before: the Library still offered E01 (its shelf and the show's Play)"
    _save(authed, ids[E01], 700, 1560, now + 10)  # back to E01 after that
    assert _home(authed) == _watching(authed) == {ids[E01]: 700}


def test_an_episode_at_the_download_s_edge_is_the_show_s_target(authed, media_root, fake_qbit, monkeypatch) -> None:
    _file(media_root, E01)
    _file(media_root, E02)
    ids = _ids(authed)
    state = authed.app.state.cs

    async def files(info_hash: str) -> list[dict[str, Any]]:  # qbit.QbitClient.files's signature
        return [{"name": E01, "progress": 1.0}, {"name": E02, "progress": 0.97}]

    monkeypatch.setattr(state.qbit, "files", files)
    _downloading(authed, fake_qbit, PACK, 0.98)
    now = time.time()
    _save(authed, ids[E01], 600, 1560, now - 100)
    _save(authed, ids[E02], 1500, 1560, now)  # 96.2 % of E02, its file still coming
    assert _home(authed) == {ids[E02]: 1500}, "day-14 follow-up"
    assert _watching(authed) == {ids[E02]: 1500}, "before: E01, an older spot than Home's"
    _save(authed, ids[E01], 1550, 1560, now + 10)  # E01 (complete) watched to the end later: the show moves on
    # Day 16 (docs/EPISODES.md "Day 16: the next episode in Continue watching"): to its next episode, E02, at its
    # download's-edge point (day 14), Home's next-episode card. Day 17: the Library's own resume names the same card
    # (docs/EPISODES.md "Day 17: the Library's resume names the next episode"); it was {} on day 16.
    assert _home(authed) == _watching(authed) == {ids[E02]: 1500}


def test_the_edge_of_a_download_does_not_move_a_show_on(authed, media_root, fake_qbit, monkeypatch) -> None:
    """Guard: the download's edge is no finish (as in Continue watching): E01 left before it stays the target."""
    _file(media_root, E01)
    _file(media_root, E02)
    ids = _ids(authed)

    async def files(info_hash: str) -> list[dict[str, Any]]:  # qbit.QbitClient.files's signature
        return [{"name": E01, "progress": 1.0}, {"name": E02, "progress": 0.5}]

    monkeypatch.setattr(authed.app.state.cs.qbit, "files", files)
    _downloading(authed, fake_qbit, PACK, 0.7)
    now = time.time()
    _save(authed, ids[E01], 600, 1560, now)
    _save(authed, ids[E02], 1560, 1560, now - 100)  # an old point at E02's very end, its file still coming
    assert _home(authed) == _watching(authed) == {ids[E01]: 600}


# ----- 2. the warm switch's one-byte probe is no viewing


def _session(account: str = "admin") -> vod.VodSession:
    root = Path("/nonexistent")
    session = vod.VodSession(secrets.token_hex(12), root / "film.mkv", {"copy_video": False, "duration": 18.0}, 0,
                             root, (0.0, 6.0, 12.0, 18.0), 0.0, (0.0, 6.0, 12.0), owner="phone", account=account)
    session.last_fragment = -1.0  # long ago
    vod._sessions[session.id] = session
    for index in range(3):  # written already: the asks below wait for nothing
        vod._cache[(session.id, index)] = (b"init", bytes(range(200)))
    return session


def _cleanup() -> None:
    for key in [k for k in vod._cache if k[0] in vod._sessions]:
        vod._cache.pop(key, None)
    vod._sessions.clear()
    vod._parked.clear()
    vod._reaper = None


def test_the_warm_probe_is_left_out_of_served_and_heard(authed) -> None:
    session = _session()
    url = f"/api/media/hls/{session.id}/seg00001.m4s"
    try:
        r = authed.get(url, headers={"Range": "bytes=0-0"})
        assert r.status_code == 206 and r.content == b"\x00", r.text
        stats = authed.get(f"/api/media/hls/{session.id}/stats").json()
        assert (stats["served"], stats["served_bytes"], stats["served_seconds"]) == (0, 0, 0), \
            "before: the probe counted as one fragment watched (1, 1, 6.0)"
        assert session.last_fragment == -1.0 and vod.heard(session.id) == -math.inf, "before: heard at the probe"
        assert session.last_access > 0 and session.wanted == 1, "it still keeps the session from going quiet"
        # A real ask (the whole fragment, or a range past its first byte) counts, as before.
        assert authed.get(url).content == bytes(range(200))
        assert authed.get(f"/api/media/hls/{session.id}/seg00002.m4s", headers={"Range": "bytes=0-99"}).status_code \
            == 206
        stats = authed.get(f"/api/media/hls/{session.id}/stats").json()
        assert (stats["served"], stats["served_bytes"], stats["served_seconds"]) == (2, 300, 12.0)
        assert vod.heard(session.id) == session.last_fragment > 0
    finally:
        _cleanup()


def test_only_the_exact_one_byte_range_is_a_probe() -> None:
    from starlette.requests import Request

    from app.routers.media import warm_probe

    def ask(value: str | None) -> bool:
        headers = [] if value is None else [(b"range", value.encode())]
        return warm_probe(Request({"type": "http", "method": "GET", "path": "/", "headers": headers}))

    assert ask("bytes=0-0") and ask("bytes = 0-0") and ask("BYTES=0-0")
    assert not any(ask(v) for v in (None, "", "bytes=0-1", "bytes=1-1", "bytes=0-", "bytes=0-0,5-9", "bytes=10-0"))


@pytest.mark.anyio
async def test_a_dropped_switch_s_probe_leaves_the_old_session_playing(anyio_backend, monkeypatch) -> None:
    """warm_keep's rule (``transcode.end_kept``): the old session is stopped once the new one served a fragment, and
    a probe is none. Before, a switch dropped right after its probe (a seek, the bound) stopped the playing stream."""
    monkeypatch.setattr(transcode, "WARM_KEEP_SECONDS", 0.05)
    old, new = _session(), _session()
    old.served, old.last_fragment = 3, time.monotonic()
    ended: list[str] = []

    async def stop(session_id: str) -> None:  # vod.stop's signature
        ended.append(session_id)

    try:
        await vod.file(new, "seg00001.m4s", probe=True)
        transcode.end_kept([old.id], new.id, vod.heard, stop)
        await asyncio.wait_for(transcode._warm_ends[new.id], 3)
        # The old one plays on; the new one, never played, goes at the bound (PT-47, tests/test_d15_security.py).
        assert ended == [new.id], "the new session only answered the probe: the old one plays on"
        await vod.file(new, "seg00001.m4s")  # the player switched: it plays the new session's fragment
        transcode.end_kept([old.id], new.id, vod.heard, stop)
        await asyncio.wait_for(transcode._warm_ends[new.id], 3)
        assert ended == [new.id, old.id]
    finally:
        _cleanup()


# ----- 3. one episode-label form


@pytest.fixture
def named_afresh():
    """display.describe keeps its answers per (media id, path) for 10 minutes, across tests."""
    display._cache.clear()
    yield
    display._cache.clear()


# The installed apps' parsers, as they are (day 8 and day 14): Android Continuity.kt ``serverNext`` / Roku Api.brs
# ``csNextFromDisplay`` cut the name at the second " · "; Android ``episodeText`` / TV core.js ``episodeText`` rewrite a
# leading "S<n> · E<n>" and leave anything else as it is.
SERVER_EPISODE = re.compile(r"^S(\d+) · E(\d+)(?=$| )")


def _apps_name(subtitle: str) -> str:
    return " · ".join(subtitle.split(" · ")[2:])


def _apps_text(subtitle: str) -> str:
    return SERVER_EPISODE.sub(r"S\1 E\2", subtitle)


def test_display_and_continue_watching_say_s1_e3(authed, media_root, named_afresh) -> None:
    for n in (1, 2, 3):
        _file(media_root, f"Sandbox Show/Season 01/Sandbox Show S01E0{n}.mkv")
    _file(media_root, "Sandbox Show/Season 01/Sandbox Show S01E04E05.mkv")
    ids = _ids(authed)
    first = ids["Sandbox Show/Season 01/Sandbox Show S01E01.mkv"]
    shown = authed.get(f"/api/media/{first}/display").json()
    assert (shown["title"], shown["subtitle"], shown["season"], shown["episode"]) == ("Sandbox Show", "S1 E1", 1, 1), \
        "before: S1 · E1"
    double = authed.get(f"/api/media/{ids['Sandbox Show/Season 01/Sandbox Show S01E04E05.mkv']}/display").json()
    assert double["subtitle"] == "S1 E4–5"
    _save(authed, first, 600, 1560, time.time())
    assert [c["display"]["subtitle"] for c in authed.get("/api/playback").json()] == ["S1 E1"]
    # ``next``: its subtitle keeps the day-8 form for the installed apps' cut; every app shows it in the one form.
    nxt = shown["next"]
    assert nxt["media_id"] == ids["Sandbox Show/Season 01/Sandbox Show S01E02.mkv"]
    assert (nxt["subtitle"], nxt["episode_title"]) == ("S1 · E2", "")
    assert _apps_text(nxt["subtitle"]) == "S1 E2" and _apps_name(nxt["subtitle"]) == ""


def test_the_label_helpers_keep_the_installed_apps_reading() -> None:
    assert display.episode_short(1, 3) == "S1 E3" and display.episode_short(2, 4, 5) == "S2 E4–5"
    assert display.episode_short(1, 3, 3) == "S1 E3"
    for new, old, name in (("S1 E3 · Pilot", "S1 · E3 · Pilot", "Pilot"), ("S12 E10", "S12 · E10", ""),
                           ("S2 E1 · Part 1 · E2", "S2 · E1 · Part 1 · E2", "Part 1 · E2"),
                           ("S1 E4–5 · Two", "S1 · E4–5 · Two", "Two")):
        assert display.day8_label(new) == old
        assert display.episode_name(new) == name
        assert _apps_name(display.day8_label(new)) == name, "Android/Roku Up next names it, as on day 8"
        assert _apps_text(new) == new, "a new-form subtitle passes the apps' rewrite unchanged"
        if "–" not in new:
            assert _apps_text(display.day8_label(new)) == new, "the TV and Android show the one form"
    # Limit (docs/STREAMING.md "Day 15: server", item 3): the apps' rewrite needs a space or the end after "E<n>", so a
    # two-episode file's day-8 form stays as it is there (an apps-team regex: ``(?=$| )`` misses the en dash).
    assert _apps_text("S1 · E4–5 · Two") == "S1 · E4–5 · Two"
    for same in ("Pilot", "2018", "Season 1 · Episode 1", ""):
        assert display.day8_label(same) == same and display.episode_name(same) == ""


# ----- 4. the card's real out-of-memory words (docs/GPU-ENCODING.md "Day 15: a real NVDEC out-of-memory")

# ffmpeg 5.1 in clearstream-nas:release-6124ead on the RTX 2080 SUPER (driver libraries as production's), 2026-11-23
# 21:15 UTC, nothing else on the card (292 MiB used of 8192): pt14/huge/huge8192.mkv (HEVC Main 10, 8192x8192) through
# ``gpu.cuda_input()`` and the ``cuda`` chain's ``_video_args`` (scale_cuda), exit 1 after 1.4 s. Pointer values
# replaced with 0x0. NVDEC names the call through its loader (``decoder->cvdl->``), unlike the modelled line, and the
# software fallback then fails in the filter graph (no "hwaccel" words there).
REAL_CUDA_OOM = (
    "[hevc @ 0x0] decoder->cvdl->cuvidCreateDecoder(&decoder->decoder, params) failed -> CUDA_ERROR_OUT_OF_MEMORY: out "
    "of memory\n"
    "[hevc @ 0x0] Failed setup for format cuda: hwaccel initialisation returned error.\n"
    "Impossible to convert between the formats supported by the filter 'graph 0 input from stream 0:0' and the filter "
    "'auto_scale_0'\n"
    "Error reinitializing filters!\n"
    "Failed to inject frame into filter network: Function not implemented\n"
    "Error while processing the decoded data for stream #0:0\n")


@pytest.fixture
def gpu_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLEARSTREAM_GPU", "auto")
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True, reason="test"))
    monkeypatch.setattr(gpu, "_failures", 0)
    monkeypatch.setattr(gpu, "_active", 0)
    monkeypatch.setattr(gpu, "_recheck_at", 0.0)


def test_the_card_s_real_decode_out_of_memory_is_load_and_tries_nvenc(gpu_on: None) -> None:
    """Guard (passes on HEAD too: the modelled classification holds for the real words). Every forced start of the
    huge file: ``cuda`` fails out of memory and never counts, ``nvenc`` (CPU decoding) plays it (exit 0 after 4.9 s in
    the capture), so NVENC stays on for the house."""
    for _ in range(max(gpu.FAILURE_LIMIT, gpu.MEMORY_FAILURE_LIMIT) + 1):
        assert gpu._GPU_MEMORY.search(REAL_CUDA_OOM) and not gpu._GPU_BROKEN.search(REAL_CUDA_OOM)
        assert not gpu._STREAM_REFUSED.search(REAL_CUDA_OOM) and not gpu._NVENC_NAMED.search(REAL_CUDA_OOM)
        assert gpu.failed(gpu.CUDA, REAL_CUDA_OOM) is False, "the decoder's: nvenc next, not the CPU"
        gpu.succeeded(gpu.NVENC)
    assert gpu._failures == 0 and gpu._status.memory_failures == 0 and gpu.status()["encode"]
