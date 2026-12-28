"""Riptide Neon Slices 2 + 4: opening-only sheet-dwell warmup (app/greedy.py) and piece-size/pack-overhead-aware
copy ranking (app/releases.py).

Timing-lint clean: no sub-1s sleeps, no sub-1s timeouts, no float wall-clock assertions.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import greedy, partial, releases, transcode, vod
from app.config import Settings
from opening_engine import lease
from tests import engine_swarm
from tests.engine_double import TOKEN, OpeningDouble
from tests.engine_swarm import MiB, needs_libtorrent, until
from tests.helpers import AppRequests, on_app_loop, wait_until
from tests.test_accounts import create, member
from tests.test_d27_greedy import PLAY, URL, GreedyQbit, _fresh, _on, _press, _tend, _top, fake_qbit, film  # noqa: F401
from tests.test_d28_greedy_engine import _layer, _settle
from tests.test_d28_greedy_round4 import PACK, _offer, _pack_release, _torrent
from tests.test_episodes_library import KESTRELYN
from tests.test_episodes_library import net as episodes_net  # noqa: F401

GIB = 1024 * MiB


# ------------------------------------------------------------------ Slice 4: opening-only sheet-dwell warmup


def test_opening_only_default_cap_and_kill_switch() -> None:
    """Default warm cap matches partial.MIN_START_BYTES (8 MiB), and CLEARSTREAM_GREEDY stays off by default."""
    s = Settings()
    assert s.greedy is False
    assert s.greedy_warm_bytes == partial.MIN_START_BYTES == 8 * MiB


def test_sheet_warm_yields_to_active_hls_vod_playback_and_active_downloads(
    film, fake_qbit, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """Hard invariant: browsing sheet warms never hog bandwidth while anyone in the household is actively playing
    (HLS/VOD session) or an active non-warm download is pulling bytes. Starting yields, and an existing sheet warm is
    dropped promptly on the next tend round."""
    client = film.client
    layer = _on(client)

    # 1. Active HLS session blocks a new sheet warm.
    monkeypatch.setitem(transcode._hls, "active-1", SimpleNamespace(media_id=1, last_access=time.monotonic()))
    client.get(URL, params=PLAY)
    _settle(layer)
    assert not layer._warms and fake_qbit.warms() == [], "sheet warm yields while HLS stream is active"

    # 2. Once playback stops, opening the sheet warms normally.
    transcode._hls.clear()
    client.get(URL, params=PLAY)
    assert wait_until(lambda: "admin" in layer._warms and len(fake_qbit.warms()) == 1, 5)
    _settle(layer)

    # 3. Starting VOD playback drops the running sheet warm promptly on tend().
    monkeypatch.setitem(vod._sessions, "vod-1", SimpleNamespace(media_id=2, last_access=time.monotonic()))
    _tend(client)
    assert not layer._warms and fake_qbit.warms() == [], "running sheet warm yields when VOD playback begins"
    vod._sessions.clear()

    # 4. Active non-warm download pulling bytes (dlspeed > 0) blocks a new sheet warm.
    fake_qbit.torrents["aa" * 20] = {
        "hash": "aa" * 20, "name": "Other.Film.2024.mkv", "state": "downloading",
        "progress": 0.25, "dlspeed": 2 * MiB, "save_path": "/downloads", "tags": "",
    }
    _fresh(client)
    client.get(URL, params=PLAY)
    _settle(layer)
    assert not layer._warms and fake_qbit.warms() == [], "sheet warm yields to active downloading torrent"

    # 5. Once that download finishes (progress == 1.0), warming works again.
    fake_qbit.torrents["aa" * 20]["progress"] = 1.0
    fake_qbit.torrents["aa" * 20]["dlspeed"] = 0
    _fresh(client)
    client.get(URL, params=PLAY)
    assert wait_until(lambda: "admin" in layer._warms and len(fake_qbit.warms()) == 1, 5)


def test_downloads_busy_ignores_paused_stopped_errored_and_seeding_opening_torrents(
    film, fake_qbit,  # noqa: F811
) -> None:
    """Regression: paused/stopped/errored/missing/seeding opening_engine torrents with lingering deadlines never
    block sheet-dwell warming, while active downloading/stalledDL/metaDL/forcedDL opening torrents still yield."""
    # Direct unit matrix on _downloads_busy() for every non-active state (including lingering deadlines or dlspeed).
    for state in (
        "stoppedDL", "pausedDL", "error", "missingFiles", "stoppedUP", "pausedUP",
        "uploading", "stalledUP", "queuedUP", "forcedUP", "checkingUP",
    ):
        row = {
            "hash": "bb" * 20, "state": state, "progress": 0.4,
            "dlspeed": 0, "engine": "opening", "deadlines": 7,
        }
        assert greedy._downloads_busy([row]) is False, f"{state} must not mark downloads busy"
        assert greedy._downloads_busy([{**row, "dlspeed": 512 * 1024}]) is False, (
            f"{state} with stale dlspeed must not mark downloads busy"
        )

    # Active opening_engine torrents with deadlines > 0 (even at 0 B/s stalledDL/metaDL) must still yield.
    for state in ("downloading", "stalledDL", "metaDL", "forcedDL", "forcedMetaDL", "checkingDL"):
        row = {
            "hash": "cc" * 20, "state": state, "progress": 0.1,
            "dlspeed": 0, "engine": "opening", "deadlines": 7,
        }
        assert greedy._downloads_busy([row]) is True, f"active {state} opening torrent with deadlines must yield"

    # End-to-end: pre-existing stoppedDL opening_engine torrents (live production scenario) allow sheet warm to start.
    client = film.client
    layer = _on(client)
    fake_qbit.torrents["bb" * 20] = {
        "hash": "bb" * 20, "name": "Paused.Family.Film.1.mkv", "state": "stoppedDL",
        "progress": 0.35, "dlspeed": 0, "engine": "opening", "deadlines": 7,
        "save_path": "/downloads", "tags": "",
    }
    fake_qbit.torrents["bc" * 20] = {
        "hash": "bc" * 20, "name": "Paused.Family.Film.2.mkv", "state": "pausedDL",
        "progress": 0.20, "dlspeed": 0, "engine": "opening", "deadlines": 5,
        "save_path": "/downloads", "tags": "",
    }
    _fresh(client)
    client.get(URL, params=PLAY)
    assert wait_until(lambda: "admin" in layer._warms and len(fake_qbit.warms()) == 1, 5), (
        "sheet warm must start when only paused/stopped opening_engine torrents exist"
    )
    _settle(layer)

    # End-to-end: an active stalledDL opening_engine torrent with deadlines drops/blocks sheet warms.
    fake_qbit.torrents["cc" * 20] = {
        "hash": "cc" * 20, "name": "Active.Opening.Film.mkv", "state": "stalledDL",
        "progress": 0.05, "dlspeed": 0, "engine": "opening", "deadlines": 7,
        "save_path": "/downloads", "tags": "",
    }
    _fresh(client)
    _tend(client)
    assert not layer._warms and fake_qbit.warms() == [], "running sheet warm yields to active stalledDL opening deadlines"
    client.get(URL, params=PLAY)
    _settle(layer)
    assert not layer._warms and fake_qbit.warms() == [], "new sheet warm yields to active stalledDL opening deadlines"

    # Same for active downloading opening_engine torrent with deadlines.
    fake_qbit.torrents["cc" * 20]["state"] = "downloading"
    _fresh(client)
    client.get(URL, params=PLAY)
    _settle(layer)
    assert not layer._warms and fake_qbit.warms() == [], "new sheet warm yields to active downloading opening deadlines"


def test_next_episode_warm_still_starts_while_active_download_runs(film, fake_qbit) -> None:  # noqa: F811
    """Medium #5: active downloads yield sheet warms, but never kill a viewer's next-episode warm (whose watch.asked
    flag is set once per episode)."""
    client = film.client
    layer = _on(client)
    release = _top(client)
    fake_qbit.torrents["aa" * 20] = {
        "hash": "aa" * 20, "name": "Currently.Playing.S01E03.mkv", "state": "downloading",
        "progress": 0.6, "dlspeed": 2 * MiB, "save_path": "/downloads", "tags": "",
    }
    _fresh(client)
    token = greedy._Token(("series", KESTRELYN, 1, 4), "next")
    layer._starting["admin"] = token
    client.portal.call(layer._start, "admin", ("series", KESTRELYN, 1, 4), "next", release, token)
    assert "admin" in layer._warms and layer._warms["admin"].kind == "next"
    assert len(fake_qbit.warms()) == 1


def test_sheet_warm_starts_immediately_when_inflight_search_settles(film, fake_qbit) -> None:  # noqa: F811
    """When a sheet-open Play lookup returns early (wait=0, complete=False, choices=[]), offering the account's own
    in-flight Search starts the warm the moment search.settled fires instead of waiting for the next client poll."""
    client = film.client
    layer = _on(client)
    release = _top(client)
    ready_snap = {"complete": False, "provisional": False, "choices": [
        {"recommended": True, "release": {**release, "availability": {"level": "fast"}, "compat": {"level": "likely"},
                                          "quality": {"resolution": 1080}}, "alternates": []},
    ]}

    class FakeSearch:
        def __init__(self) -> None:
            self.settled = asyncio.Event()
            self.done = asyncio.Event()
            self.snap: dict[str, Any] = {"complete": False, "choices": []}

        def snapshot(self) -> dict[str, Any]:
            return self.snap

    search = FakeSearch()

    async def start_wait() -> None:
        layer.offer("admin", ("movie", "tt1375666", None, None), search.snapshot())
        layer.offer_inflight("admin", ("movie", "tt1375666", None, None), search)

    client.portal.call(start_wait)
    assert "admin" in layer._starting and not layer._warms

    async def settle() -> None:
        search.snap = ready_snap
        search.settled.set()

    client.portal.call(settle)
    assert wait_until(lambda: "admin" in layer._warms and len(fake_qbit.warms()) == 1, 5)
    _settle(layer)

    # Guard: closing the sheet before the search settles cancels the wait and adds nothing.
    fake_qbit.torrents.clear()
    layer._warms.clear()
    search2 = FakeSearch()

    async def start_and_cancel() -> None:
        layer.offer("admin", ("movie", "tt1375666", None, None), search2.snapshot())
        layer.offer_inflight("admin", ("movie", "tt1375666", None, None), search2)
        layer.cancel("admin")
        search2.snap = ready_snap
        search2.settled.set()
        search2.done.set()

    client.portal.call(start_and_cancel)
    _settle(layer)
    assert not layer._warms and fake_qbit.warms() == []


def test_wait_offer_cleans_up_starting_token_on_timeout_overtake_and_cancel(
    film, fake_qbit, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """High #2: _wait_offer() always releases _starting[account] via try/finally on SEARCH_WAIT expiry, overtake by
    another account's warm (mine()==False), or task cancellation — never stalling household-wide warming."""
    client = film.client
    layer = _on(client)

    class PendingSearch:
        def __init__(self) -> None:
            self.settled = asyncio.Event()
            self.done = asyncio.Event()

        def snapshot(self) -> dict[str, Any]:
            return {"complete": False, "choices": []}

    # 1. SEARCH_WAIT expired (left <= 0)
    monkeypatch.setattr(greedy, "SEARCH_WAIT", 0.0)
    search_timeout = PendingSearch()
    client.portal.call(layer.offer_inflight, "admin", ("movie", "tt1375666", None, None), search_timeout)
    _settle(layer)
    assert "admin" not in layer._starting and not layer._others("kid")

    # 2. Overtaken by another account's warm (mine() == False)
    monkeypatch.setattr(greedy, "SEARCH_WAIT", 15.0)
    layer._warms["kid"] = greedy.Warm(
        account="kid", key=("movie", "tt0000002", None, None), kind="sheet",
        info_hash="bb" * 20, slot=0, started=time.monotonic(), seen=time.monotonic(),
    )
    search_overtaken = PendingSearch()
    client.portal.call(layer.offer_inflight, "admin", ("movie", "tt1375666", None, None), search_overtaken)
    _settle(layer)
    assert "admin" not in layer._starting and not layer._others("kid")
    layer._warms.clear()

    # 3. CancelledError while waiting on event
    search_cancel = PendingSearch()

    async def start_and_cancel_task() -> None:
        token = greedy._Token(("movie", "tt1375666", None, None), "sheet")
        layer._starting["admin"] = token
        task = asyncio.create_task(layer._wait_offer("admin", ("movie", "tt1375666", None, None), search_cancel, token))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    client.portal.call(start_and_cancel_task)
    assert "admin" not in layer._starting and not layer._others("kid")


def test_sheet_close_and_title_switch_cancel_own_sheet_warm_only(film, fake_qbit) -> None:  # noqa: F811
    """Closing a title sheet (DELETE /api/entertainment/warm) or opening a different title cancels only that account's
    own sheet warm promptly, never another account's warm and never a next-episode warm."""
    client = film.client
    layer = _on(client)
    create(client, "kid")
    kid = member(client, "kid")

    # 1. Admin warms a sheet; kid's DELETE never touches admin's warm.
    client.get(URL, params=PLAY)
    assert wait_until(lambda: "admin" in layer._warms and len(fake_qbit.warms()) == 1, 5)
    _settle(layer)

    async def kid_delete(req: AppRequests) -> int:
        return (await req.request("DELETE", "/api/entertainment/warm", as_=kid)).status_code

    assert on_app_loop(client, kid_delete) == 204
    _settle(layer)
    assert "admin" in layer._warms and len(fake_qbit.warms()) == 1, "another account cannot cancel admin's warm"

    # 2. Admin's own DELETE cancels admin's sheet warm promptly with its files.
    assert client.delete("/api/entertainment/warm").status_code == 204
    assert wait_until(lambda: "admin" not in layer._warms and fake_qbit.warms() == [], 5)

    # 3. Opening a different title (browse with a new key) cancels own sheet warm even when the new title offers none.
    client.get(URL, params=PLAY)
    assert wait_until(lambda: "admin" in layer._warms and len(fake_qbit.warms()) == 1, 5)
    _settle(layer)
    client.portal.call(layer.browse, "admin", ("movie", "tt9999999", None, None))
    assert wait_until(lambda: "admin" not in layer._warms and fake_qbit.warms() == [], 5)

    # 4. Closing a sheet never cancels a next-episode warm.
    layer._warms["admin"] = greedy.Warm(
        account="admin", key=("series", KESTRELYN, 1, 4), kind="next",
        info_hash="4e" * 20, slot=0, started=time.monotonic(), seen=time.monotonic(),
    )
    assert client.delete("/api/entertainment/warm").status_code == 204
    _settle(layer)
    assert "admin" in layer._warms and layer._warms["admin"].kind == "next"


def test_fast_pick_pending_names_pack_warm_without_full_tend(settings, upstream, fake_qbit) -> None:  # noqa: F811
    """pick_pending() names a season-pack pick warm's file as soon as metadata arrives, between TEND rounds."""
    import httpx
    from fastapi.testclient import TestClient
    from pydantic import SecretStr

    from app.main import build_state, create_app

    opening = OpeningDouble()
    on = settings.model_copy(update={"deadline_engine": True, "deadline_engine_token": SecretStr(TOKEN),
                                     "greedy": True, "local_index_url": "http://local.test/api"})
    state = build_state(on, qbit_transport=httpx.MockTransport(fake_qbit.handler),
                        http_transport=httpx.MockTransport(upstream.handler),
                        engine_transport=httpx.MockTransport(opening.handler))
    with TestClient(create_app(state=state, start_background=False)) as client:
        layer = _layer(client)
        torrent, digest = _torrent("Kestrelyn.S01.1080p.WEB-DL.x264-GRP", PACK)
        opening.seed(torrent)
        _offer(client, _pack_release(digest))
        assert opening.warms[digest].file is None
        client.portal.call(layer.pick_pending)
        assert opening.warms[digest].file is not None and layer._warms["admin"].file == opening.warms[digest].file


def test_adopting_pack_warm_before_tend_names_episode_file_and_never_enables_whole_pack(
    settings, upstream, fake_qbit,  # noqa: F811
) -> None:
    """P0-6: pressing Play on a season-pack warm after metadata arrived but BEFORE tend() / pick_pending() ran names
    the requested episode's file before adopt_warm, so only that episode is enabled (never all episodes in the pack)."""
    import httpx
    from fastapi.testclient import TestClient
    from pydantic import SecretStr

    from app import watch
    from app.main import build_state, create_app

    opening = OpeningDouble()
    on = settings.model_copy(update={"deadline_engine": True, "deadline_engine_token": SecretStr(TOKEN),
                                     "greedy": True, "local_index_url": "http://local.test/api"})
    state = build_state(on, qbit_transport=httpx.MockTransport(fake_qbit.handler),
                        http_transport=httpx.MockTransport(upstream.handler),
                        engine_transport=httpx.MockTransport(opening.handler))
    with TestClient(create_app(state=state, start_background=False)) as client:
        from tests.conftest import login

        login(client)
        torrent, digest = _torrent("Kestrelyn.S01.1080p.WEB-DL.x264-GRP", PACK)
        opening.seed(torrent)
        release = _pack_release(digest)
        _offer(client, release)
        assert opening.warms[digest].file is None, "tend has not run yet"
        e04 = watch.episode_file(opening.files[digest], 1, 4)
        assert e04 is not None
        # Press Play immediately (without running tend first!).
        res = client.post("/api/torrents/from-result", json={
            "provider": release["provider"], "torrent_url": None,
            "magnet_url": release["magnet_url"], "title": release["title"], "attest_rights": True,
        })
        assert res.status_code == 201, res.text
        assert digest not in opening.warms, "warm adopted"
        wanted = {f["index"] for f in opening.files[digest] if f["priority"]}
        assert wanted == {e04["index"]}, f"only E04 should be wanted, not whole pack: {wanted}"


def test_adopt_engine_refuses_unnamed_pack_warm_on_empty_files_or_engine_errors(
    settings, upstream, fake_qbit, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """High #1: _adopt_engine() never falls through to opening.adopt_warm() with picked=None when a season-pack pick
    warm has empty metadata, or when files() or focus() raises QbitError."""
    import httpx
    from fastapi.testclient import TestClient
    from pydantic import SecretStr

    from app.main import build_state, create_app
    from app.qbit import QbitUnavailable

    opening = OpeningDouble()
    on = settings.model_copy(update={"deadline_engine": True, "deadline_engine_token": SecretStr(TOKEN),
                                     "greedy": True, "local_index_url": "http://local.test/api"})
    state = build_state(on, qbit_transport=httpx.MockTransport(fake_qbit.handler),
                        http_transport=httpx.MockTransport(upstream.handler),
                        engine_transport=httpx.MockTransport(opening.handler))
    with TestClient(create_app(state=state, start_background=False)) as client:
        layer = _layer(client)
        torrent, digest = _torrent("Kestrelyn.S01.1080p.WEB-DL.x264-GRP", PACK)

        # Case A: metadata not yet ready (files() returns []) -> drops warm, never calls adopt
        release = _pack_release(digest)
        _offer(client, release)
        warm = layer._warms["admin"]
        assert warm.file is None
        before_adopt = [p for p, _b, _a in opening.calls].count("adopt")
        assert client.portal.call(layer._adopt_engine, warm) is False
        assert [p for p, _b, _a in opening.calls].count("adopt") == before_adopt
        assert digest not in opening.warms, "unnamed warm dropped so press gets a fresh add"

        # Case B: files() raises QbitError -> aborts adoption, never calls adopt
        opening.seed(torrent)
        _offer(client, release)
        warm_b = layer._warms["admin"]
        orig_files = layer.opening.files

        async def fail_files(info_hash: str) -> list[dict[str, Any]]:
            raise QbitUnavailable("files timeout")

        monkeypatch.setattr(layer.opening, "files", fail_files)
        assert client.portal.call(layer._adopt_engine, warm_b) is False
        assert [p for p, _b, _a in opening.calls].count("adopt") == before_adopt
        monkeypatch.setattr(layer.opening, "files", orig_files)

        # Case C: focus() raises QbitError -> aborts adoption, never calls adopt
        opening._remove(digest, files=True)
        _offer(client, release)
        warm_c = layer._warms["admin"]

        async def fail_focus(*args: Any, **kwargs: Any) -> None:
            raise QbitUnavailable("focus timeout")

        monkeypatch.setattr(layer.opening, "focus", fail_focus)
        assert client.portal.call(layer._adopt_engine, warm_c) is False
        assert [p for p, _b, _a in opening.calls].count("adopt") == before_adopt


def test_index_file_refuses_warm_scratch_folder(tmp_path: Path) -> None:
    """P0-6: if an adopted warm's move_storage is still in flight (>1 s), index_file() never indexes a .cs-warm path."""
    from app.db import Database
    from app.indexer import MediaIndexer

    root = tmp_path / "downloads"
    warm_file = root / ".cs-warm" / "0" / "Film.2026.1080p.mkv"
    warm_file.parent.mkdir(parents=True)
    warm_file.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 128)
    db = Database(tmp_path / "db.sqlite")
    db.initialize()
    indexer = MediaIndexer(db, [root])
    assert indexer.index_file(0, warm_file) is False
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM media").fetchone()[0] == 0


@needs_libtorrent
def test_opening_only_warm_stops_at_opening_cap_and_adopts_zero_loss(tmp_path: Path) -> None:
    """Real libtorrent 2.0.11 proof: an opening-only warm fetches ONLY head + tail (4/12 pieces), stops downloading
    (never fetches the whole film during browsing), and upon adopt_warm hands off with the opening already on disk and
    downloads the remaining pieces cleanly to 100%."""
    piece = 2 * MiB
    size = 24 * MiB  # 12 pieces: warm wants head 4 MiB (pieces 0, 1) + tail 2 pieces (10, 11) = 4 pieces
    with engine_swarm.swarm(tmp_path, [size], rate=8 * MiB, name="WarmCap.2026.mp4", piece=piece) as (
            run, made, _seeder, _tracker):
        warm_dir = run.downloads / ".cs-warm" / "0"
        warm_dir.mkdir(parents=True, exist_ok=True)
        key = run.engine.add(
            torrent=None, magnet=made.magnet(), save_path=str(warm_dir), category="c", play=True,
            warming=lease.Warm(until=time.monotonic() + 120.0, bytes=4 * MiB),
        )
        opening_pcs = (0, 1, 10, 11)
        until(lambda: (p := run.engine.piece_states(key)) and all(p[i] == 2 for i in opening_pcs),
              30, what="opening + tail pieces warmed")
        until(lambda: run.engine.entries[key].handle.status().is_finished, 10, what="warm stops at opening cap")
        states = run.engine.piece_states(key)
        assert [i for i, s in enumerate(states) if s == 2] == list(opening_pcs), (
            f"warm downloaded beyond opening+tail: {states}"
        )
        # Adopt into /downloads: opening is already 100% on disk, and the remaining 8 pieces download cleanly.
        res = run.engine.adopt_warm(key, str(run.downloads))
        assert res["ok"] is True
        after_adopt = run.engine.piece_states(key)
        assert all(after_adopt[i] == 2 for i in opening_pcs), "zero-loss handoff: opening still complete on disk"
        until(lambda: (p := run.engine.piece_states(key)) and all(s == 2 for s in p), 30, what="rest of film completes")


# ------------------------------------------------------------------ Slice 2: piece-size & pack-overhead copy ranking


def _copy(title: str, tier: str, gb: float, seeders: int, *, kind: str = "episode",
          pack_gb: float | None = None, seasons: list[int] | None = None,
          compat: str = "likely", piece_length: int | None = None) -> dict[str, Any]:
    r: dict[str, Any] = {
        "title": title, "tier": tier, "size_bytes": int(gb * GIB), "seeders": seeders,
        "languages": [], "english": True, "kind": kind, "seasons": seasons or [1],
        "compat": {"level": compat}, "quality": {"resolution": {"2160": 2160, "1080": 1080, "720": 720}.get(tier)},
    }
    if pack_gb is not None:
        r["pack"] = {"season": 1, "size_bytes": int(pack_gb * GIB)}
    if piece_length is not None:
        r["piece_length"] = piece_length
    return r


def _recommended(choices: list[dict[str, Any]]) -> dict[str, Any]:
    return next(c["release"] for c in choices if c.get("recommended"))


def _ranked(choices: list[dict[str, Any]]) -> list[str]:
    all_r = [r for c in choices for r in (c["release"], *c["alternates"])]
    return [r["title"] for r in sorted(all_r, key=lambda r: r["play_rank"])]


def test_estimated_piece_bytes_matches_standard_torrent_thresholds() -> None:
    assert releases.estimated_piece_bytes(_copy("ep", "1080", 1.8, 20)) == 2 * MiB
    assert releases.estimated_piece_bytes(_copy("s8", "1080", 0.8, 20, pack_gb=8.0)) == 4 * MiB
    assert releases.estimated_piece_bytes(_copy("s14", "1080", 1.4, 20, pack_gb=14.0)) == 8 * MiB
    assert releases.estimated_piece_bytes(_copy("s24", "1080", 1.2, 20, pack_gb=24.0)) == 16 * MiB
    assert releases.estimated_piece_bytes(_copy("s48", "1080", 1.2, 20, pack_gb=48.0)) == 32 * MiB
    assert releases.estimated_piece_bytes(_copy("explicit", "1080", 2.0, 20, piece_length=32 * MiB)) == 32 * MiB


def test_single_episode_beats_giant_season_packs_of_equal_quality_and_seeds() -> None:
    """When comparable 1080p candidates exist, a single episode (2 MiB pieces) beats giant 16/32 MiB-piece season
    packs even when the pack's per-episode size is slightly smaller."""
    single = _copy("Show.S01E04.1080p.WEB-DL.x264", "1080", 2.0, 30)
    pack_24g = _copy("Show.S01.1080p.WEB-DL.x264", "1080", 1.5, 40, pack_gb=24.0)
    pack_48g = _copy("Show.S01.1080p.BluRay.x264", "1080", 1.2, 50, pack_gb=48.0)
    choices = releases.group([pack_48g, pack_24g, single], runtime="50 min")
    assert _recommended(choices)["title"] == single["title"]
    assert _ranked(choices) == [single["title"], pack_24g["title"], pack_48g["title"]]


def test_compact_season_pack_beats_giant_32mib_and_multi_season_packs() -> None:
    """Among season/series packs alone, a compact 4-8 MiB-piece season pack beats giant 32 MiB-piece and multi-season
    packs (reaching opening bytes 2-4x faster without dropping quality)."""
    compact = _copy("Show.S01.1080p.WEB-DL.x264", "1080", 1.0, 30, pack_gb=8.0)
    medium = _copy("Show.S01.1080p.BluRay.x264", "1080", 1.0, 35, pack_gb=14.0)
    giant = _copy("Show.S01.1080p.REMUX-ish.x264", "1080", 0.9, 45, pack_gb=48.0)
    series = _copy("Show.S01-S05.Complete.1080p.x264", "1080", 0.85, 50, kind="series",
                   pack_gb=60.0, seasons=[1, 2, 3, 4, 5])
    choices = releases.group([series, giant, medium, compact], runtime="50 min")
    assert _recommended(choices)["title"] == compact["title"]
    assert _ranked(choices) == [compact["title"], medium["title"], giant["title"], series["title"]]


def test_pack_overhead_never_hurts_quality_seed_health_or_explicit_preferences() -> None:
    """Guards:
    1. A weak/rare single episode (2 seeders) never beats a well-shared season pack (40 seeders).
    2. A 720p single episode never beats a well-shared 1080p season pack (quality preserved).
    3. Explicit prefer='quality' and prefer='seeders' keep their documented semantics. #297: under best quality a
       giant 48 GiB pack's opening is big, so the quick single episode of its tier now leads
       (tests/test_r297_quick_episode.py)."""
    weak_single = _copy("Show.S01E04.1080p.x264", "1080", 1.2, 2)
    healthy_pack = _copy("Show.S01.1080p.x264", "1080", 1.2, 40, pack_gb=40.0)
    assert _recommended(releases.group([weak_single, healthy_pack], runtime="50 min"))["title"] == healthy_pack["title"]

    single_720 = _copy("Show.S01E04.720p.x264", "720", 0.9, 50)
    assert _recommended(releases.group([single_720, healthy_pack], runtime="50 min"))["title"] == healthy_pack["title"]

    big_1080 = _copy("Show.S01.1080p.Big.x264", "1080", 1.5, 25, pack_gb=48.0)
    small_1080 = _copy("Show.S01E04.1080p.Small.x264", "1080", 1.2, 30)
    popular_1080 = _copy("Show.S01.1080p.Popular.x264", "1080", 1.4, 120, pack_gb=48.0)
    assert _recommended(releases.group([big_1080, small_1080, popular_1080], runtime="50 min",
                                       prefer="quality"))["title"] == small_1080["title"]
    assert _recommended(releases.group([big_1080, small_1080, popular_1080], runtime="50 min",
                                       prefer="seeders"))["title"] == popular_1080["title"]


def test_lead_swap_prefers_single_episode_over_giant_pack_when_both_are_healthy() -> None:
    """When a weak/converted lead swaps in _lead(), two equally healthy (20+ seeders) 1080p candidates pick the single
    episode over a giant 48 GiB pack even if the giant pack lists slightly more seeders."""
    converted_lead = _copy("Show.S01E04.1080p.x265", "1080", 1.0, 15, compat="external")
    single_h264 = _copy("Show.S01E04.1080p.x264", "1080", 1.4, 30, compat="likely")
    giant_pack_h264 = _copy("Show.S01.1080p.x264", "1080", 1.3, 80, pack_gb=48.0, compat="likely")
    choices = releases.group([converted_lead, giant_pack_h264, single_h264], runtime="50 min")
    assert _recommended(choices)["title"] == single_h264["title"]


def test_unknown_and_zero_size_packs_never_outrank_known_size_episodes() -> None:
    """Medium #3 & explicit piece validation nit: size_bytes == 0 or None yields effective_start_size == None so an
    unknown-size pack never outranks a real 4 GiB episode; boolean/invalid piece_length is ignored."""
    zero_pack = _copy("Show.S01.1080p.ZeroSize.x264", "1080", 0.0, 40, pack_gb=0.0)
    none_pack = {**_copy("Show.S01.1080p.NoneSize.x264", "1080", 0.0, 40), "size_bytes": None,
                 "pack": {"season": 1, "size_bytes": None}}
    real_4g = _copy("Show.S01E04.1080p.Real.x264", "1080", 4.0, 25)
    assert releases.torrent_size_bytes(zero_pack) is None
    assert releases.effective_start_size(zero_pack) is None
    assert releases.effective_start_size(none_pack) is None
    choices = releases.group([zero_pack, none_pack, real_4g], runtime="120 min")
    assert _recommended(choices)["title"] == real_4g["title"]
    assert _ranked(choices)[0] == real_4g["title"]
    # Invalid / boolean explicit piece_length is ignored by _pack_tier and estimated_piece_bytes.
    bogus = {**real_4g, "piece_length": True}
    assert releases._pack_tier(bogus) == 0
    assert releases.estimated_piece_bytes(bogus) == 2 * MiB
