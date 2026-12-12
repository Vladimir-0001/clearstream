"""Regression tests for the delete-with-files phantom library-file (local_win -> 503) race and #488/#489 nits.

1. Deleting an unfinished multi-file download (e.g. an orphaned race partner in ``race._remove``) while libtorrent or
   qBittorrent still unlinks its files asynchronously on disk must never expose its indexed ``media`` row as a finished
   library file in ``watch.availability`` or ``entertainment.availability_library``:
   - ``torrents.deleting_files`` reads ``own_files`` BEFORE ``qbit.delete`` so ``forget_files`` drops the torrent's own
     rows even while ``os.lstat`` still sees the file on disk;
   - ``state._deleting_files`` shields the target paths across the entire ``qbit.delete`` -> ``forget_files`` window
     (and ``availability`` reads ``torrents`` and snapshots ``deleting_snapshot`` BEFORE ``local_matches``);
   - ``forget_files`` evicts ``media._resolved``; if a file still vanishes on a live root between ``_resolve`` and
     ``transcode.probe``, ``_hls_start`` answers 404 instead of a misleading transient 503.
2. ``subtitles._choosing_lock`` eviction never drops a lock while callers are probing off-lock or reacquiring.
3. ``transcode.hls_stats`` emits ``floor`` so Event-HLS ``reattach()`` detects ``trim_account()`` pruning even below
   ``HLS_KEEP_BEHIND``.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

from app import race, subtitles, transcode, watch
from app.entertainment import Title
from app.qbit import QbitUnavailable
from app.routers import entertainment, media, torrents

RELEASE = "Signal.Horizon.2024.1080p.WEB-DL-GRP"
FILE_REL = f"{RELEASE}/{RELEASE}.mkv"
DIGEST = "a" * 40
TITLE = Title(kind="movie", id="tt9991111", title="Signal Horizon", year="2024")


def _seed_partner(state: Any, fake_qbit: Any, media_root: Any, *, files_map: dict[str, list[dict[str, Any]]]) -> int:
    # Record the submission BEFORE creating the torrent's file on disk (just like real Get & play), so
    # ``torrents.ownership`` sees admin as owner and ``cleanup_keeps_files`` knows the file belongs to this download.
    added_at = time.time() - 10.0
    with state.db.connect() as conn:
        conn.execute(
            "INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
            "VALUES (?, 'magnet', 'test', ?, ?, 'admin')",
            (added_at, DIGEST, RELEASE),
        )
    fake_qbit.torrents[DIGEST] = {
        "hash": DIGEST,
        "name": RELEASE,
        "state": "downloading",
        "progress": 0.02,
        "size": 700_000_000,
        "total_size": 700_000_000,
        "dlspeed": 100_000,
        "save_path": "/downloads",
        "content_path": f"/downloads/{RELEASE}",
        "added_on": int(added_at),
        "category": "clearstream",
    }
    files_map[DIGEST] = [{"index": 0, "name": FILE_REL, "size": 700_000_000, "progress": 0.02}]
    (media_root / RELEASE).mkdir(parents=True, exist_ok=True)
    video = media_root / FILE_REL
    video.write_bytes(b"\x1aE\xdf\xa3" + b"\0" * 4096)
    state.indexer.scan()
    with state.db.connect() as conn:
        row = conn.execute("SELECT id FROM media WHERE root_index=0 AND rel_path=?", (FILE_REL,)).fetchone()
    assert row is not None
    return int(row["id"])


def test_race_remove_drops_multifile_media_row_before_async_disk_unlink(authed, fake_qbit, media_root, monkeypatch):
    """Exact Dwell #5 reproducer: ``race._remove`` deletes a multi-file partner whose file is still on disk while
    libtorrent unlinks asynchronously. ``availability()`` must never return it as a finished library file, and
    ``media._resolved`` must be evicted."""
    state = authed.app.state.cs
    files_map: dict[str, list[dict[str, Any]]] = {}
    monkeypatch.setattr(state.qbit, "files", lambda h: asyncio.sleep(0, result=files_map.get(h.lower(), [])))

    async def delete_without_unlinking(hashes: list[str], *, delete_files: bool = False) -> None:
        # Simulates libtorrent removing the torrent from torrents() immediately while disk unlink runs asynchronously.
        for h in hashes:
            fake_qbit.torrents.pop(h.lower(), None)

    monkeypatch.setattr(state.qbit, "delete", delete_without_unlinking)
    media_id = _seed_partner(state, fake_qbit, media_root, files_map=files_map)

    # Populate _resolved cache as a prior request would.
    resolved_path, _row = media._resolve(state, media_id)
    assert resolved_path == media_root / FILE_REL
    assert (str(media_root), FILE_REL) in media._resolved

    r = race.Race(account="admin", kind="movie", identity=TITLE.id, handle="b" * 40)
    r.copies[DIGEST] = race.Copy(digest=DIGEST, partner=True)

    asyncio.run(race._remove(state, r, DIGEST))

    # File is still on disk (async unlink not finished yet), yet the media row and _resolved cache MUST be gone.
    assert (media_root / FILE_REL).is_file()
    assert (str(media_root), FILE_REL) not in media._resolved
    with state.db.connect() as conn:
        assert conn.execute("SELECT 1 FROM media WHERE id=?", (media_id,)).fetchone() is None

    avail = asyncio.run(watch.availability(state, TITLE, set(), "admin"))
    assert avail["local"] == [], f"deleted race partner leaked as finished library file: {avail['local']}"


def test_concurrent_availability_never_sees_local_win_between_qbit_delete_and_forget_files(
    authed, fake_qbit, media_root, monkeypatch
):
    """While ``qbit.delete(..., delete_files=True)`` has already removed the torrent from ``torrents()`` and
    ``forget_files`` has not committed yet, concurrent ``watch.availability()`` and ``entertainment.availability_library()``
    must NOT classify the doomed file as a finished library file."""
    state = authed.app.state.cs
    files_map: dict[str, list[dict[str, Any]]] = {}
    monkeypatch.setattr(state.qbit, "files", lambda h: asyncio.sleep(0, result=files_map.get(h.lower(), [])))

    async def delete_without_unlinking(hashes: list[str], *, delete_files: bool = False) -> None:
        for h in hashes:
            fake_qbit.torrents.pop(h.lower(), None)

    monkeypatch.setattr(state.qbit, "delete", delete_without_unlinking)
    _seed_partner(state, fake_qbit, media_root, files_map=files_map)

    async def scenario() -> None:
        entered = asyncio.Event()
        release = asyncio.Event()
        real_forget = torrents.forget_files

        def blocking_forget(st: Any, torrent: dict[str, Any], files: list[str] | None = None) -> None:
            loop.call_soon_threadsafe(entered.set)
            # Wait for the concurrent availability checks to finish before committing DELETE FROM media.
            fut = asyncio.run_coroutine_threadsafe(release.wait(), loop)
            fut.result(timeout=5)
            real_forget(st, torrent, files)

        loop = asyncio.get_running_loop()
        monkeypatch.setattr(torrents, "forget_files", blocking_forget)
        r = race.Race(account="admin", kind="movie", identity=TITLE.id, handle="b" * 40)
        r.copies[DIGEST] = race.Copy(digest=DIGEST, partner=True)

        remover = asyncio.create_task(race._remove(state, r, DIGEST))
        await asyncio.wait_for(entered.wait(), timeout=5)
        try:
            # Right here: DIGEST is GONE from torrents(), media row is STILL in SQLite!
            assert DIGEST not in fake_qbit.torrents
            avail = await watch.availability(state, TITLE, set(), "admin")
            lib = await entertainment.library_answer(state, TITLE, "admin")
            assert avail["local"] == [], f"availability leaked in-flight deleting file: {avail['local']}"
            assert lib["local"] == [], f"availability_library leaked in-flight deleting file: {lib['local']}"
        finally:
            release.set()
            await remover

    asyncio.run(scenario())
    assert not getattr(state, "_deleting_files", None), "deleting guard must clean up after forget_files"


def test_failed_qbit_delete_preserves_media_rows_and_clears_deleting_guard(authed, fake_qbit, media_root, monkeypatch):
    """If ``qbit.delete`` raises ``QbitError``, ``deleting_files`` releases its guard without dropping DB rows."""
    state = authed.app.state.cs
    files_map: dict[str, list[dict[str, Any]]] = {}
    monkeypatch.setattr(state.qbit, "files", lambda h: asyncio.sleep(0, result=files_map.get(h.lower(), [])))

    delete_called = False

    async def failing_delete(hashes: list[str], *, delete_files: bool = False) -> None:
        nonlocal delete_called
        delete_called = True
        raise QbitUnavailable("qBittorrent unreachable")

    monkeypatch.setattr(state.qbit, "delete", failing_delete)
    media_id = _seed_partner(state, fake_qbit, media_root, files_map=files_map)

    r = race.Race(account="admin", kind="movie", identity=TITLE.id, handle="b" * 40)
    r.copies[DIGEST] = race.Copy(digest=DIGEST, partner=True)
    asyncio.run(race._remove(state, r, DIGEST))

    assert delete_called, "test must reach state.qbit.delete inside deleting_files"
    assert not getattr(state, "_deleting_files", None)
    with state.db.connect() as conn:
        assert conn.execute("SELECT 1 FROM media WHERE id=?", (media_id,)).fetchone() is not None


def test_hls_start_returns_404_when_file_vanished_on_live_root_and_503_on_dead_root(
    authed, media_root, monkeypatch
):
    """Defense-in-depth in ``_hls_start``: if a file vanishes between ``_resolve`` (stale cache or concurrent unlink)
    and ``transcode.probe``, return 404 on a live root and evict ``_resolved``, while keeping 503 on a dead root."""
    state = authed.app.state.cs
    keeper = media_root / "Keep.Alive.2024.mkv"
    keeper.write_bytes(b"\x1aE\xdf\xa3" + b"\0" * 1024)
    vanishing = media_root / "Vanish.2024.mkv"
    vanishing.write_bytes(b"\x1aE\xdf\xa3" + b"\0" * 1024)
    state.indexer.scan()
    with state.db.connect() as conn:
        media_id = int(conn.execute("SELECT id FROM media WHERE rel_path='Vanish.2024.mkv'").fetchone()["id"])

    # Warm _resolved cache, then remove the file on disk (simulating async unlink right before ffprobe).
    media._resolve(state, media_id)
    assert (str(media_root), "Vanish.2024.mkv") in media._resolved
    vanishing.unlink()

    async def transient_probe(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise transcode.TranscodeUnavailable(transcode.UNREADABLE, detail="No such file or directory", transient=True)

    monkeypatch.setattr(transcode, "available", lambda: True)
    monkeypatch.setattr(transcode, "probe", transient_probe)

    resp = authed.get(f"/api/media/{media_id}/hls?start=0")
    assert resp.status_code == 404, resp.text
    assert (str(media_root), "Vanish.2024.mkv") not in media._resolved

    # Now verify a dead/unmounted root STILL returns 503 (never 404).
    media._resolved[(str(media_root), "Vanish.2024.mkv")] = (time.monotonic() + 60.0, vanishing)
    monkeypatch.setattr(media, "_root_answers", lambda _root: False)
    resp_dead = authed.get(f"/api/media/{media_id}/hls?start=0")
    assert resp_dead.status_code == 503, resp_dead.text
    media._resolved.pop((str(media_root), "Vanish.2024.mkv"), None)


def test_hls_stats_reports_floor_for_event_hls_reattach(tmp_path, monkeypatch):
    """#489 follow-up: ``transcode.hls_stats`` exposes ``floor`` so Event-HLS ``reattach()`` catches ``trim_account()``
    pruning even when ``requested < HLS_KEEP_BEHIND``."""
    proc = SimpleNamespace(returncode=None, encoder="copy", stderr_tail="")
    sess = transcode.HlsSession("evtfloor1", 1, tmp_path, proc, start=0.0)  # type: ignore[arg-type]
    monkeypatch.setitem(transcode._hls, "evtfloor1", sess)
    assert transcode.hls_stats("evtfloor1")["floor"] == 0
    sess.prune_below(7)
    stats = transcode.hls_stats("evtfloor1")
    assert stats is not None and stats["floor"] == 7 and stats["requested"] == -1


def test_subtitles_choosing_lock_eviction_keeps_probing_and_reacquiring_locks():
    """#488 follow-up: ``_choosing_lock`` eviction must never drop a lock while ``probing > 0`` or ``reacquiring > 0``."""
    async def run() -> None:
        subtitles._choosing = None
        probing_lock = subtitles._choosing_lock("/media/probing.mkv")
        reacquiring_lock = subtitles._choosing_lock("/media/reacquiring.mkv")
        idle_lock = subtitles._choosing_lock("/media/idle.mkv")
        probing_lock.probing = 1
        reacquiring_lock.reacquiring = 1
        assert not probing_lock.idle()
        assert not reacquiring_lock.idle()
        assert idle_lock.idle()

        # Exceed MAX_WINDOW_TRACKS * 4 to trigger eviction.
        for i in range(subtitles.MAX_WINDOW_TRACKS * 4 + 5):
            subtitles._choosing_lock(f"/media/other-{i}.mkv")

        assert subtitles._choosing_lock("/media/probing.mkv") is probing_lock
        assert subtitles._choosing_lock("/media/reacquiring.mkv") is reacquiring_lock
        assert subtitles._choosing_lock("/media/idle.mkv") is not idle_lock

        # Once neither probing nor reacquiring, eviction reclaims them cleanly.
        probing_lock.probing = 0
        reacquiring_lock.reacquiring = 0
        for i in range(subtitles.MAX_WINDOW_TRACKS * 4 + 5):
            subtitles._choosing_lock(f"/media/more-{i}.mkv")
        assert subtitles._choosing_lock("/media/probing.mkv") is not probing_lock
        assert subtitles._choosing_lock("/media/reacquiring.mkv") is not reacquiring_lock

    asyncio.run(run())
