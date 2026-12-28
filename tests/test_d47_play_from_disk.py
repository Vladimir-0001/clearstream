"""Day 47 follow-up, the lead's Play rule: Play never opens a copy that can't play, decided from the disk at the press.

Live, 12-26 (read-only): 16 library files were mostly unwritten, held by no client. 15 already sent Play to Get & play
(``health.wont_start``: their verdict carries the day-31 ``not_downloaded`` mark). One (media 34004) was checked before
that mark existed: its verdict is "bad" with gaps only, so ``scan_cant_start`` and ``wont_start`` both pass it and Play
opened a player that stalled. Now ``playback-info`` looks at the file at the press: mostly unwritten (a stat), no
client holding it, and Library health's read of this same file failed. Then it answers "This copy didn't finish
downloading." with ``still_downloading: false``; the web player takes the next good copy or Get & play.

Few blocks alone is only a suspicion (the lead): a network share, FUSE/mergerfs or a compressing or deduplicating disk
can report few or 0 blocks for a whole file. Such a file, never checked or checked ``ok``/``warning``, keeps its Play,
its stream (also while qBittorrent is slow), its place in the library, and is never set back for a recheck. Old failed
verdicts without the mark are checked again once (``recheck_unflagged``), with the safety net: more than 20 files that
are also over 5% of the library's videos set back nothing and log one line.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import health, partial, transcode
from app.qbit import QbitError
from tests.test_transcode import mkv_client  # noqa: F401 - fixture

# Media 34004's verdict as live stores it: checked before day 31, "bad" with gaps only, no not_downloaded mark
OLD_ISSUES = [health._issue("audio_gap", "bad", "The sound drops out at 0:41", 41.0),
              health._issue("video_gap", "bad", "The picture stops at 0:41", 41.0)]
SIZE = 9 << 20  # over NOT_DOWNLOADED_MIN


@pytest.fixture
def finished(mkv_client, monkeypatch):  # noqa: F811
    """The library's ``Show.S01E01`` in the downloads folder: a picture ffprobe can read, no download writing it."""
    client, mid = mkv_client

    async def none(_state: Any, _path: Any, torrents: Any = None) -> None:
        return None

    monkeypatch.setattr(partial, "find", none)
    yield client, mid
    transcode._probe_cache.clear()


def _blocks(monkeypatch: pytest.MonkeyPatch, share: float) -> None:
    """The disk reports ``share`` of the file's bytes as allocated (0.05: 5%), as a share or FUSE disk can."""
    def reported(path: Path) -> bool:
        st = os.stat(path)
        return health.sparse(SimpleNamespace(st_mode=st.st_mode, st_size=SIZE, st_blocks=int(SIZE * share / 512)))
    monkeypatch.setattr(health, "not_downloaded", reported)


def _verdict(client: Any, mid: int, issues: list[dict[str, Any]], *, unreadable: bool = False,
             flagged: bool = False) -> None:
    db = client.app.state.cs.db
    with db.connect() as conn:
        row = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id = ?", (mid,)).fetchone()
    result = health._result(issues, unreadable=unreadable)
    if flagged:
        result = {**result, "not_downloaded": True}
    health.store(db, mid, row["rel_path"], row["size"], row["mtime"], result)


def _stall(monkeypatch: pytest.MonkeyPatch) -> None:
    async def slow(_state: Any, _path: Any, torrents: Any = None) -> None:
        raise QbitError("qBittorrent is slow")
    monkeypatch.setattr(partial, "find", slow)
    monkeypatch.setattr(partial, "recall", lambda *_a: None)


def test_a_press_on_an_unwritten_copy_with_an_old_failed_verdict_takes_another(finished, monkeypatch) -> None:
    """The 34004 class. Before: "remux", and the player stalled on a file that is mostly holes."""
    client, mid = finished
    _verdict(client, mid, OLD_ISSUES)
    _blocks(monkeypatch, 0.01)
    body = client.get(f"/api/media/{mid}/playback-info?play=1").json()
    assert body["mode"] == "unreadable" and body["still_downloading"] is False, body
    assert body["reason"] == "This copy didn’t finish downloading."
    # a passive look (Android's prefetch, warm-ups) gets the same answer
    assert client.get(f"/api/media/{mid}/playback-info").json()["reason"] == health.DIDNT_FINISH_WORDS


@pytest.mark.parametrize("unreadable", [False, True])
def test_a_marked_never_downloaded_copy_says_it_did_not_finish(finished, monkeypatch, unreadable) -> None:
    client, mid = finished
    _verdict(client, mid, [health._issue("not_downloaded", "bad", health.NOT_DOWNLOADED_WORDS), *OLD_ISSUES],
             unreadable=unreadable, flagged=True)
    _blocks(monkeypatch, 0.0)
    body = client.get(f"/api/media/{mid}/playback-info?play=1").json()
    assert body["mode"] == "unreadable" and body["reason"] == health.DIDNT_FINISH_WORDS, body


@pytest.mark.parametrize("share", [0.0, 0.05])
@pytest.mark.parametrize("verdict", [None, "ok", "warning"])
def test_a_whole_file_on_a_disk_that_reports_few_blocks_plays_streams_and_stays(finished, monkeypatch, share,
                                                                                verdict) -> None:
    """The lead's point 2: a finished film whose st_blocks says 0 or 5% stays in the library, plays, and counts."""
    client, mid = finished
    if verdict == "ok":
        _verdict(client, mid, [])
    elif verdict == "warning":
        _verdict(client, mid, [health._issue("decode_errors", "warning", "2 decoding errors", 3)])
    _blocks(monkeypatch, share)
    body = client.get(f"/api/media/{mid}/playback-info?play=1").json()
    assert body["mode"] == "remux", body
    db = client.app.state.cs.db
    with db.connect() as conn:
        assert health.wont_start(conn, [mid]) == set()
    assert health.recheck_unflagged(client.app.state.cs) == 0
    assert any(int(r["id"]) == mid for r in health.candidates(db, 50)) is (verdict is None)
    _stall(monkeypatch)  # the stream while qBittorrent is slow: before, few blocks alone answered 409
    resp = client.get(f"/api/media/{mid}/stream", headers={"Range": "bytes=0-3"})
    assert resp.status_code == 206, resp.text
    assert any(i["id"] == mid for i in client.get("/api/media", params={"q": "Show"}).json()["items"])


def test_the_stream_refuses_only_with_the_second_proof(finished, monkeypatch) -> None:
    client, mid = finished
    _blocks(monkeypatch, 0.01)
    _stall(monkeypatch)
    assert client.get(f"/api/media/{mid}/stream", headers={"Range": "bytes=0-3"}).status_code == 206
    _verdict(client, mid, OLD_ISSUES)
    resp = client.get(f"/api/media/{mid}/stream", headers={"Range": "bytes=0-3"})
    assert resp.status_code == 409 and "still downloading" in resp.json()["detail"]


def test_a_failed_verdict_on_a_whole_file_still_plays(finished, monkeypatch) -> None:
    """A real gap at 0:41 in a whole file is Library health's business, not a refusal at the press."""
    client, mid = finished
    _verdict(client, mid, OLD_ISSUES)
    _blocks(monkeypatch, 1.0)
    assert client.get(f"/api/media/{mid}/playback-info?play=1").json()["mode"] == "remux"


def test_a_download_not_known_or_writing_is_not_refused(finished, monkeypatch) -> None:
    """qBittorrent didn't answer (``download_unknown``): the file may still be arriving. At most one more poll."""
    client, mid = finished
    _verdict(client, mid, OLD_ISSUES)
    _blocks(monkeypatch, 0.01)
    monkeypatch.setattr(partial, "unanswered", lambda *_a: True)
    body = client.get(f"/api/media/{mid}/playback-info?play=1").json()
    assert body["mode"] == "remux" and body.get("download_unknown") is True, body


def test_old_failed_verdicts_without_the_mark_are_checked_again_once(finished, monkeypatch) -> None:
    client, mid = finished
    state = client.app.state.cs
    _verdict(client, mid, OLD_ISSUES)
    _blocks(monkeypatch, 0.01)
    with state.db.connect() as conn:
        assert health.wont_start(conn, [mid]) == set()  # before: the title sheet offered it as playable
    assert all(int(r["id"]) != mid for r in health.candidates(state.db, 50))
    assert health.recheck_unflagged(state) == 1
    assert any(int(r["id"]) == mid for r in health.candidates(state.db, 50))
    assert health.recheck_unflagged(state) == 0, "once: a row set back is not counted again"
    # The recheck reads it again: still bad, now mostly unwritten, so it carries the mark and Play passes it over.
    monkeypatch.setattr(health, "_check", lambda *_a: health._result(OLD_ISSUES))
    with state.db.connect() as conn:
        row = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id = ?", (mid,)).fetchone()
    path = Path(state.settings.downloads_dir) / row["rel_path"]
    health.store(state.db, mid, row["rel_path"], row["size"], row["mtime"], health.check(path, "video"))
    with state.db.connect() as conn:
        assert health.wont_start(conn, [mid]) == {mid}
    assert health.recheck_unflagged(state) == 0


def test_a_marked_or_whole_failed_verdict_is_not_set_back(finished, monkeypatch) -> None:
    client, mid = finished
    _verdict(client, mid, OLD_ISSUES, flagged=True)
    _blocks(monkeypatch, 0.01)
    assert health.recheck_unflagged(client.app.state.cs) == 0
    _verdict(client, mid, OLD_ISSUES)
    _blocks(monkeypatch, 1.0)
    assert health.recheck_unflagged(client.app.state.cs) == 0


def test_the_safety_net_sets_back_nothing_when_too_much_would_go(finished, monkeypatch, caplog) -> None:
    """The lead's point 3: over 5% of the library and more than 20 files at once: nothing, one log line."""
    client, mid = finished
    state = client.app.state.cs
    root = Path(state.settings.downloads_dir)
    for n in range(2, 23):
        (root / f"Show.S01E{n:02d}.1080p.WEB.H264-GRP.mkv").write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    state.indexer.scan()
    with state.db.connect() as conn:
        rows = conn.execute("SELECT id, rel_path, size, mtime FROM media WHERE kind = 'video'").fetchall()
    assert len(rows) > 21  # the fixture's own videos and 21 more: every one of them over 5% and more than 20 at once
    for r in rows:
        health.store(state.db, r["id"], r["rel_path"], r["size"], r["mtime"], health._result(OLD_ISSUES))
    _blocks(monkeypatch, 0.01)
    with caplog.at_level(logging.INFO, logger=health.log.name):
        assert health.recheck_unflagged(state) == 0
    lines = [r for r in caplog.records if r.getMessage().startswith("never-downloaded recheck")]
    assert [r.getMessage() for r in lines] == ["never-downloaded recheck skipped"]
    assert all(int(r["id"]) not in {int(x["id"]) for x in rows} for r in health.candidates(state.db, 50))
    # 20 of them (not more than 20): set back
    for r in rows[20:]:
        health.store(state.db, r["id"], r["rel_path"], r["size"], r["mtime"], health._result([]))
    assert health.recheck_unflagged(state) == 20
