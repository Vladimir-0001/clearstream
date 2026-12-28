"""Day 47: a download the opening engine stops listing never reads as finished (docs/STREAMING.md "Day 47: a download
the engine stops listing").

One engine answer without the hash (a short or empty list while it shuts down or restarts, a 404 on a per-hash read,
the gap of a hand-over to qBittorrent) dropped the download from the router's list. The file then had no download
holding it, so the checks marked it finished: in memory for 5 minutes and in ``media_finished`` for 30 days. Playback
info answered "finished" mid-film and the web player stopped asking. After an app restart with the engine down or slow,
the same happened with no list at all. #194: a slow qBittorrent (no list) dropped a downloading card from Continue
watching."""
from __future__ import annotations

import asyncio
import os
import time
import types
from pathlib import Path
from typing import Any

import pytest

from app import partial
from app.db import Database
from app.indexer import MediaIndexer
from app.qbit import QbitError
from app.routers import media, playback
from tests.test_engine_router import QB_HASH, FakeOpening, NotingQbit, _fresh, _magnet, _router

D = "e" * 40
REL = "engine film/film.mkv"


def _media_row() -> dict[str, Any]:
    return {"id": 7, "root_index": 0, "kind": "video", "rel_path": REL, "size": 10, "mtime": 1.0}


def _state(qbit: Any = None, root: Path | None = None) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        settings=types.SimpleNamespace(qbit_save_path="/downloads", media_roots=[root or Path("/nonexistent")]),
        db=None, qbit=qbit)


async def _held(qbit: NotingQbit, opening: FakeOpening) -> Any:
    """A router whose engine holds D (a Play add it listed), past the shared reads' second."""
    router = _router(qbit, opening)
    await router.add_magnet(_magnet(D), save_path="/downloads", category="clearstream", top=True)
    opening.row(D, content_path="/downloads/engine film")
    await router.torrents()
    _fresh(router)
    return router


def _fakes() -> tuple[NotingQbit, FakeOpening]:
    qbit, opening = NotingQbit(), FakeOpening()
    qbit.torrents[QB_HASH] = {"hash": QB_HASH, "name": "library", "progress": 0.5, "state": "downloading"}
    return qbit, opening


def _by_hash(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(r["hash"]).lower(): r for r in rows}


def _holds(rows: list[dict[str, Any]]) -> bool:
    """Whether a download in ``rows`` holds REL (``media._hidden_by``'s holders; none: the file is marked finished)."""
    return any(rel == REL or REL.startswith(rel.rstrip("/") + "/") for _d, rel in media._coming(_state(), rows))


def test_a_list_without_the_download_keeps_its_row_with_no_speed_until_a_client_lists_it() -> None:
    async def run() -> None:
        qbit, opening = _fakes()
        router = await _held(qbit, opening)
        saved = opening.torrents.pop(D)  # the engine, shutting down, answers a list without it
        rows = await router.torrents()
        assert D in _by_hash(rows) and _by_hash(rows)[D]["dlspeed"] == 0
        assert _holds(rows)
        _fresh(router)
        opening.down = True  # then doesn't answer at all: the stand-in still holds the file
        rows = await router.torrents()
        assert D in _by_hash(rows) and _holds(rows)
        _fresh(router)
        opening.down, router.opening._down_until = False, 0.0
        opening.torrents[D] = saved  # the engine is back with it: its own row, held again
        rows = await router.torrents()
        assert _by_hash(rows)[D]["dlspeed"] == saved["dlspeed"] and not router._lost
        assert router.engine_for(D) is router.opening
        await router.aclose()

    asyncio.run(run())


def test_a_404_on_a_read_keeps_the_row_and_the_read_reads_as_unanswered() -> None:
    async def run() -> None:
        qbit, opening = _fakes()
        router = await _held(qbit, opening)
        saved = opening.torrents.pop(D)
        with pytest.raises(QbitError):  # (qBittorrent doesn't hold it either)
            await router.piece_states(D)
        opening.torrents[D] = saved
        opening.down = True
        rows = await router.torrents()
        assert D in _by_hash(rows) and _holds(rows)
        await router.aclose()

    asyncio.run(run())


def test_a_hand_over_gap_keeps_the_row_until_qbittorrent_lists_it() -> None:
    async def run() -> None:
        qbit, opening = _fakes()
        router = await _held(qbit, opening)
        opening.torrents.pop(D)  # the engine let go; qBittorrent has not listed it yet
        rows = await router.torrents()
        assert _holds(rows)
        _fresh(router)
        qbit.torrents[D] = {"hash": D, "name": "engine film", "progress": 0.99, "state": "checkingDL",
                            "content_path": "/downloads/engine film", "category": "clearstream"}
        rows = await router.torrents()
        assert [r["state"] for r in rows if str(r["hash"]).lower() == D] == ["checkingDL"]
        assert not router._lost
        await router.aclose()

    asyncio.run(run())


def test_a_stand_in_goes_after_lost_keep_and_when_a_member_removes_it() -> None:
    async def run() -> None:
        qbit, opening = _fakes()
        router = await _held(qbit, opening)
        opening.torrents.pop(D)
        await router.torrents()
        _fresh(router)
        until, row = router._lost[D]
        router._lost[D] = (time.monotonic() - 1, row)  # LOST_KEEP passed
        assert D not in _by_hash(await router.torrents())
        _fresh(router)
        router._lost[D] = (until, row)
        await router.delete([D], delete_files=False)
        assert D not in _by_hash(await router.torrents())
        await router.aclose()

    asyncio.run(run())


def _sparse(root: Path) -> Path:
    path = root / REL
    path.parent.mkdir(parents=True)
    with path.open("wb") as f:
        f.truncate(64 * 1024 * 1024)  # 64 MB, nothing written: a download that just began
    if not partial_sparse(path):
        pytest.skip("this filesystem doesn't keep sparse files")
    return path


def partial_sparse(path: Path) -> bool:
    from app import health

    return health.not_downloaded(path)


def _whole(root: Path) -> Path:
    path = root / REL
    path.parent.mkdir(parents=True)
    path.write_bytes(os.urandom(1024 * 1024))
    return path


@pytest.mark.parametrize("engine", ["down", "slow"])
def test_after_an_app_restart_an_unanswered_engine_never_marks_a_half_written_file_finished(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: str) -> None:
    monkeypatch.setattr("app.engine.HEALTH_WAIT", 1.0)
    _sparse(tmp_path)

    async def run() -> None:
        qbit, opening = _fakes()
        opening.row(D, content_path="/downloads/engine film")
        router = _router(qbit, opening)  # the app restarted: a router that never had an answer
        if engine == "down":
            opening.down = True
        else:
            async def slow(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
                await asyncio.sleep(60)  # far past HEALTH_WAIT: the router stops waiting
                return []
            router.opening.torrents = slow  # type: ignore[method-assign]
        rows = await router.torrents()
        assert not _holds(rows) and getattr(router, "engine_answered", False) is False
        st = _state(router, tmp_path)
        assert await media._hidden_by(st, "m", 7, _media_row(), rows) is False
        assert 7 not in (getattr(st, "_finished_media", None) or {})
        assert 7 not in (getattr(st, "_finished_pending", None) or {})
        await router.aclose()

    asyncio.run(run())


def test_a_whole_file_marks_finished_and_a_proven_half_written_one_never_does_whatever_the_engine_says(
        tmp_path: Path) -> None:
    """Round 2: the disk guard holds with the engine answered too, and with no engine at all. Round 3: few blocks plus
    health's proof (a real read came back unreadable or bad); with the engine silent few blocks alone hold it back."""
    async def run() -> None:
        whole, sparse_root = tmp_path / "whole", tmp_path / "sparse"
        _whole(whole)
        _sparse(sparse_root)
        quiet, answered = types.SimpleNamespace(engine_answered=False), types.SimpleNamespace(engine_answered=True)
        for n, qb in enumerate((quiet, answered, None)):
            st = _state(qb, whole)
            assert await media._hidden_by(st, "m", 7, _media_row(), []) is False
            assert 7 in st._finished_media
            st = _db_state(tmp_path / f"db{n}", sparse_root, qb, proof="unreadable")
            assert await media._hidden_by(st, "m", 7, _media_row(), []) is False
            await _drain(st)
            assert 7 not in (getattr(st, "_finished_media", None) or {})
            assert 7 not in (getattr(st, "_finished_pending", None) or {})
            assert _marked(st) == {8}  # its own kept row went too

    asyncio.run(run())


def test_playback_info_reads_unanswered_not_finished_while_the_engine_is_quiet(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _sparse(tmp_path)

    async def no_download(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(partial, "find", no_download)

    async def run() -> None:
        st = _state(types.SimpleNamespace(engine_answered=False), tmp_path)
        assert await media._partial_source(st, path, _media_row()) == (None, None, None)
        assert partial.unanswered(st, path)  # playback-info: download_unknown, and the player keeps asking
        st = _state(types.SimpleNamespace(engine_answered=True), tmp_path)
        assert await media._partial_source(st, path, _media_row()) == (None, None, None)
        assert not partial.unanswered(st, path)

    asyncio.run(run())


def test_continue_watching_with_an_engine_quiet_never_marks_a_half_written_file(tmp_path: Path) -> None:
    _sparse(tmp_path)

    async def nothing() -> list[dict[str, Any]]:
        return []

    async def run() -> None:
        st = _state(types.SimpleNamespace(engine_answered=False), tmp_path)
        await playback._downloading(st, [_media_row()], nothing)
        assert 7 not in (getattr(st, "_finished_media", None) or {})

    asyncio.run(run())


@pytest.mark.parametrize(("coming", "kept"), [([REL], {7}), ("error", {7}), ([], set())])
def test_194_a_slow_qbittorrent_keeps_a_downloading_card_by_the_stalls_rule(
        monkeypatch: pytest.MonkeyPatch, coming: Any, kept: set[int]) -> None:
    def stall(_state: Any) -> list[str]:
        if coming == "error":
            raise OSError("database locked")
        return coming

    monkeypatch.setattr(media, "_coming_in_stall", stall)

    async def unanswered() -> None:
        return None

    async def run() -> set[int]:
        return await playback._downloading(_state(), [_media_row()], unanswered)

    assert asyncio.run(run()) == kept


# ----- round 2 (lead): a mark never wins over a live "still downloading" answer or an unwritten file

OTHER = "other film/film.mkv"


def _db_state(tmp_path: Path, root: Path, qbit: Any = None, proof: str | None = "unreadable") -> types.SimpleNamespace:
    """A real database with library rows 7 (REL) and 8 (OTHER, whose file isn't there), both marked finished. Round
    3: ``proof``, row 7's health verdict (a real read of it: "unreadable" or "bad" is health's never-downloaded
    proof; None: never checked)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    with db.connect() as conn:
        for media_id, rel in ((7, REL), (8, OTHER)):
            conn.execute("INSERT INTO media(id, root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                         "VALUES (?, 0, ?, 'x', 'video', 'video/x-matroska', 10, 1.0, 1.0)", (media_id, rel))
            conn.execute("INSERT INTO media_finished VALUES (?, ?, 10, 1.0, ?)", (media_id, rel, time.time()))
        if proof is not None:
            conn.execute("INSERT INTO media_health VALUES (7, ?, 10, 1.0, 1, ?, '{}', ?)", (REL, proof, time.time()))
    st = _state(qbit, root)
    st.db = db
    return st


def _marked(st: Any) -> set[int]:
    with st.db.connect() as conn:
        return {int(r[0]) for r in conn.execute("SELECT media_id FROM media_finished")}


async def _drain(st: Any) -> None:
    """Until the background writer (and any run it started for what came in meanwhile) is done."""
    while (writer := getattr(st, "_finished_writer", None)) is not None and not writer.done():
        await writer


def test_a_mark_already_kept_on_a_half_written_file_never_reads_finished_and_only_its_row_goes(
        tmp_path: Path) -> None:
    """Q1: a 30-day mark written before this change, on a file still mostly unwritten (after an app restart: no
    memory, no engine answer yet). The stall reads it as not finished, and that one row is deleted; the others stay."""
    _sparse(tmp_path / "root")
    st = _db_state(tmp_path, tmp_path / "root")
    other = {"id": 8, "root_index": 0, "rel_path": OTHER, "size": 10, "mtime": 1.0}
    assert media._finished_kept(st, [_media_row(), other]) == {8}
    assert _marked(st) == {8}
    assert media._finished_kept(st, [_media_row(), other], any_age=True) == {8}


def test_a_live_still_downloading_answer_drops_the_memory_mark_and_the_kept_row(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Q1: the engine (or qBittorrent) lists the download again as unfinished: the old mark goes, memory and row."""
    _whole(tmp_path / "root")  # whole on disk: only the live answer says otherwise
    st = _db_state(tmp_path, tmp_path / "root")
    st._finished_media = {7: ((10, 1.0), time.monotonic() + 300)}

    async def none_finished(*_a: Any, **_k: Any) -> set[str]:
        return set()

    async def owning(*_a: Any, **_k: Any) -> list[str]:
        return [D]

    monkeypatch.setattr("app.watch.finished_files", none_finished)
    monkeypatch.setattr(media, "_owning", owning)
    monkeypatch.setattr(media, "_member_of", lambda *_a: True)
    rows = [{"hash": D, "name": "engine film", "progress": 0.4, "state": "downloading",
             "content_path": "/downloads/engine film", "category": "clearstream"}]

    async def run() -> None:
        assert _holds(rows)
        assert await media._hidden_by(st, "m", 7, _media_row(), rows) is False
        await _drain(st)
        assert 7 not in st._finished_media
        assert _marked(st) == {8}
        assert not media._known_finished(st, _media_row())

    asyncio.run(run())


def test_every_writer_refuses_a_half_written_file_and_deletes_its_row(tmp_path: Path) -> None:
    """Q3: ``_keep_finished`` is the one writer of ``media_finished`` (playback's later check, the Library's
    whole-folder record, ``_hidden_by``): a mostly unwritten file is never written, and its old row goes."""
    _sparse(tmp_path / "root")
    st = _db_state(tmp_path, tmp_path / "root")
    other = {"id": 8, "root_index": 0, "rel_path": OTHER, "size": 10, "mtime": 2.0}
    media._keep_finished(st, [_media_row(), other])  # outside the event loop: written at once
    assert _marked(st) == {8}
    with st.db.connect() as conn:
        assert conn.execute("SELECT mtime FROM media_finished WHERE media_id = 8").fetchone()[0] == 2.0

    async def run() -> None:  # in the event loop: the background writer
        with st.db.connect() as conn:
            conn.execute("INSERT INTO media_finished VALUES (7, ?, 10, 1.0, ?)", (REL, time.time()))
        st._finished_written.pop(7, None)
        media._keep_finished(st, [_media_row()])
        await _drain(st)
        assert _marked(st) == {8}

    asyncio.run(run())


def test_an_engine_gone_past_lost_keep_reads_unknown_never_finished(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Q4: the engine away longer than the 10-minute stand-in: still "unknown"; and when it answers without the
    download, the half-written file with health's proof (round 3) is still not finished."""
    monkeypatch.setattr("app.engine.HEALTH_WAIT", 1.0)
    path = _sparse(tmp_path)

    async def no_download(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(partial, "find", no_download)

    async def run() -> None:
        qbit, opening = _fakes()
        router = await _held(qbit, opening)
        saved = opening.torrents.pop(D)  # its last list without it (shutting down): the stand-in
        await router.torrents()
        _fresh(router)
        opening.torrents[D] = saved
        opening.down = True  # then away
        until, row = router._lost[D]
        router._lost[D] = (time.monotonic() - 1, row)  # LOST_KEEP passed with the engine still away
        rows = await router.torrents()
        assert D not in _by_hash(rows) and router.engine_answered is False
        st = _state(router, tmp_path)
        assert await media._hidden_by(st, "m", 7, _media_row(), rows) is False
        assert await media._partial_source(st, path, _media_row()) == (None, None, None)
        assert partial.unanswered(st, path)
        assert 7 not in (getattr(st, "_finished_media", None) or {})
        _fresh(router)
        opening.down, router.opening._down_until = False, 0.0
        opening.torrents.pop(D)  # back, but without it (it lost the download)
        rows = await router.torrents()
        assert router.engine_answered is True and not _holds(rows)
        st = _db_state(tmp_path / "db", tmp_path, router, proof="unreadable")  # round 3: health's proof
        assert await media._hidden_by(st, "m", 7, _media_row(), rows) is False
        await _drain(st)
        assert 7 not in (getattr(st, "_finished_media", None) or {})
        assert _marked(st) == {8}
        await router.aclose()

    asyncio.run(run())


def test_a_moved_half_written_file_never_carries_its_mark_and_a_whole_one_does(tmp_path: Path) -> None:
    """Q3, the indexer: a file found again under another name carries its checks and finished mark. A mostly
    unwritten one is never found again (``moved.fingerprint`` gives none, by the same sparse rule as
    ``health.not_downloaded``): its old row goes, and its mark with it (ON DELETE CASCADE)."""
    root = tmp_path / "drive"
    old = time.time() - 86400
    sparse = _sparse(root)
    whole = root / OTHER
    whole.parent.mkdir(parents=True)
    whole.write_bytes(os.urandom(5000))
    for p in (sparse, whole):
        os.utime(p, (old, old))
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    idx = MediaIndexer(db, [root])
    idx.scan()
    idx.take_prints()
    with db.connect() as conn:
        ids = {str(r[1]): int(r[0]) for r in conn.execute("SELECT id, rel_path FROM media")}
        for rel, media_id in ids.items():
            size, mtime = conn.execute("SELECT size, mtime FROM media WHERE id=?", (media_id,)).fetchone()
            conn.execute("INSERT INTO media_finished VALUES (?, ?, ?, ?, ?)", (media_id, rel, size, mtime, time.time()))
    for p, rel in ((sparse, "moved film/film.mkv"), (whole, "moved other/film.mkv")):
        (root / rel).parent.mkdir(parents=True)
        p.rename(root / rel)
    idx.scan()
    with db.connect() as conn:
        now = {str(r[1]): int(r[0]) for r in conn.execute("SELECT id, rel_path FROM media")}
        kept = {int(r[0]): str(r[1]) for r in conn.execute("SELECT media_id, rel_path FROM media_finished")}
    assert now["moved other/film.mkv"] == ids[OTHER] and now["moved film/film.mkv"] != ids[REL]
    assert kept == {ids[OTHER]: "moved other/film.mkv"}


# Round 3 (lead): few blocks is only a suspicion. A network share (SMB/NFS), FUSE/mergerfs or a compressing or
# deduplicating disk can report few or 0 blocks for a whole file; on a stranger's NAS that would refuse every mark.


def _reports_few_blocks(monkeypatch: pytest.MonkeyPatch, share: float) -> None:
    """The disk answers ``st_blocks`` for ``share`` of each file's size, whatever was written."""
    from app import health

    def not_downloaded(path: Path) -> bool:
        try:
            st = os.stat(path)
        except OSError:
            return False
        return health.sparse(types.SimpleNamespace(st_mode=st.st_mode, st_size=st.st_size,
                                                   st_blocks=int(st.st_size * share) // 512))
    monkeypatch.setattr(health, "not_downloaded", not_downloaded)


def _whole_big(root: Path) -> Path:
    path = root / REL
    path.parent.mkdir(parents=True)
    path.write_bytes(os.urandom(9 * 1024 * 1024))  # over NOT_DOWNLOADED_MIN, every byte written
    return path


@pytest.mark.parametrize("share", [0.0, 0.05])
@pytest.mark.parametrize("verdict", [None, "ok"])
def test_a_finished_file_whose_disk_reports_few_blocks_keeps_its_mark_and_streams_in_a_stall(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, share: float, verdict: str | None) -> None:
    """No second proof (never checked, or a read found it fine): the file counts as whole, as before day 47. Its
    kept row stays, every writer keeps it, a list without it marks it finished, and its stream answers during a
    qBittorrent stall (was 409 "This file is still downloading" in round 2)."""
    root = tmp_path / "root"
    path = _whole_big(root)
    _reports_few_blocks(monkeypatch, share)
    from app import health
    assert health.not_downloaded(path)  # the disk says few blocks
    st = _db_state(tmp_path, root, types.SimpleNamespace(engine_answered=True), proof=verdict)
    assert media._finished_kept(st, [_media_row()]) == {7}
    media._keep_finished(st, [_media_row()])  # outside the event loop: written at once
    assert _marked(st) == {7, 8}

    async def run() -> None:
        assert await media._hidden_by(st, "m", 7, _media_row(), []) is False
        await _drain(st)
        assert media._known_finished(st, _media_row())
        assert _marked(st) == {7, 8}
        monkeypatch.setattr(media, "_resolve", lambda _s, _i, **_kw: (path, {**_media_row(), "mime": "video/x-matroska"}))
        monkeypatch.setattr(media.health, "service", lambda _s: types.SimpleNamespace(captions=None))
        request = types.SimpleNamespace(method="HEAD", headers={})
        answer = await media.stream(7, request, st, types.SimpleNamespace(username="m"), False, False)  # a stall
        assert answer.status_code == 200

    asyncio.run(run())


@pytest.mark.parametrize("verdict", ["unreadable", "bad"])
def test_few_blocks_with_a_failed_read_is_proof_and_its_mark_goes(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verdict: str) -> None:
    """The second proof: a real read of this same file came back unreadable or bad (health's never-downloaded rule;
    the 16 half-written marks on live had one each). Any other path's verdict proves nothing."""
    root = tmp_path / "root"
    _whole_big(root)
    _reports_few_blocks(monkeypatch, 0.02)
    st = _db_state(tmp_path, root, proof=verdict)
    assert media._unwritten(st, _media_row())
    assert not media._unwritten(st, {**_media_row(), "rel_path": OTHER})  # no file, and no verdict of its own
    assert not media._unwritten(st, {**_media_row(), "id": None})
    with st.db.connect() as conn:
        conn.execute("UPDATE media_health SET rel_path = 'an older path.mkv' WHERE media_id = 7")
    assert not media._unwritten(st, _media_row())  # a verdict for another file at this id: no proof
    with st.db.connect() as conn:
        conn.execute("UPDATE media_health SET rel_path = ? WHERE media_id = 7", (REL,))
    assert media._finished_kept(st, [_media_row()]) == set()
    assert _marked(st) == {8}


def test_a_silent_engine_holds_back_a_new_mark_on_few_blocks_but_never_drops_a_kept_one(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With the engine silent, few blocks without proof is a suspicion: no new mark (round 1's half-written download
    after an app restart), and playback-info keeps asking; a kept row stays and reads finished in a stall."""
    root = tmp_path / "root"
    _whole_big(root)
    _reports_few_blocks(monkeypatch, 0.0)
    st = _db_state(tmp_path, root, types.SimpleNamespace(engine_answered=False), proof=None)

    async def run() -> None:
        assert await media._hidden_by(st, "m", 7, _media_row(), []) is False
        await _drain(st)
        assert not media._known_finished(st, _media_row())
        st._finished_written = {}
        media._keep_finished(st, [_media_row()])
        await _drain(st)
        assert _marked(st) == {7, 8}  # the kept row is untouched (rewritten later, once the engine answers)
        assert media._finished_kept(st, [_media_row()]) == {7}
        st.qbit.engine_answered = True
        assert await media._hidden_by(st, "m", 7, _media_row(), []) is False
        assert media._known_finished(st, _media_row())

    asyncio.run(run())
